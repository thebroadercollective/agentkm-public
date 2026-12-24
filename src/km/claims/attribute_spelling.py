"""D-IMPL-440: release untouched, newly valid property proposals, in one transaction.

Open, pristine control-character proposal + no collision -> canonical solid name.
Same + one compatible canonical solid twin -> normal reversible attribute merge.
Ambiguous names, aliases, suppressions, deferred/closed reviews -> leave waiting.
Undo requires exact post-images and moved bindings; any drift stops the batch.
Only stored registry and review rows are inputs. No document or model reads.
"""

from __future__ import annotations

from collections import defaultdict
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.claims.attribute_lint import lint_attribute_name, property_name
from km.claims.attribute_merge import unmerge_attributes
from km.claims.attribute_suppress import _audit, _live_entity_ids
from km.claims.resolve import MINTED_BY_PROPOSED_LINT_FAIL
from km.pus.guard import is_personal_db
from km.synth.regen_pages import enqueue_regen_pages_when_producer_off

_ACTION = "attribute.release_spelling"
_RULE = "D-IMPL-440:joining-letters-v1"


def _items(conn: Connection, ids: list[str]) -> dict[str, list[dict]]:
    """Include closed/deferred items too: a human may already have refused a merge."""
    result: dict[str, list[dict]] = defaultdict(list)
    wanted = set(ids)
    for (item,) in conn.execute(
        text(
            "SELECT to_jsonb(r) FROM km.review_items r WHERE kind IN ('attribute_proposal','attribute_merge') "
            "AND (ref->>'attribute_id'=ANY(:ids) OR ref->>'winner_attribute_id'=ANY(:ids) "
            "OR ref->>'loser_attribute_id'=ANY(:ids)) ORDER BY item_id"
        ),
        {"ids": ids},
    ):
        ref = item["ref"]
        for key in ("attribute_id", "winner_attribute_id", "loser_attribute_id"):
            if ref.get(key) in wanted:
                result[ref[key]].append(item)
    return result


def _eligible(items: list[dict], name: str, winner: str | None) -> bool:
    proposals = 0
    for item in items:
        if item["status"] != "open" or any(
            item[k] is not None for k in ("decision", "decided_by", "decided_at")
        ):
            return False
        ref = item["ref"]
        if item["kind"] == "attribute_proposal":
            flags = ref.get("lint_flags")
            if (
                ref.get("surface") != name
                or not isinstance(flags, list)
                or "control_chars" not in flags
            ):
                return False
            proposals += 1
        elif not winner or ref.get("winner_attribute_id") != winner:
            # Never strand an unrelated open merge pointing at a tombstone.
            return False
    return proposals == 1


def _plan(conn: Connection) -> tuple[list[dict], int]:
    waiting = []
    candidates: dict[str, list[dict]] = defaultdict(list)
    for (row,) in conn.execute(
        text(
            "SELECT to_jsonb(a) FROM km.attributes a WHERE status='proposed' AND minted_by=:by "
            "AND (strpos(canonical_name, chr(8204))>0 OR strpos(canonical_name, chr(8205))>0) "
            "ORDER BY attribute_id"
        ),
        {"by": MINTED_BY_PROPOSED_LINT_FAIL},
    ):
        waiting.append(row["attribute_id"])
        name = row["canonical_name"]
        solid = property_name(name)
        if (
            solid != name
            and lint_attribute_name(solid, row["value_type"]).ok
            and not row["merged_into"]
        ):
            candidates[solid.casefold()].append(row)
    if not candidates:
        return [], len(waiting)

    # One registry pass, not one scan per miss. Include suppressed rows and tombstones
    # (names are unique even there), other joiner spellings and alias collisions.
    matches: dict[str, list[dict]] = defaultdict(list)
    aliases: dict[str, set[str]] = defaultdict(set)
    for aid, name, status, vt, unit, al in conn.execute(
        text(
            "SELECT attribute_id, canonical_name, status, value_type, canonical_unit, aliases FROM km.attributes"
        )
    ):
        key = property_name(name).casefold()
        if key in candidates:
            matches[key].append(dict(id=str(aid), name=name, status=status, vt=vt, unit=unit))
        for alias in al:
            key = property_name(alias).casefold()
            if key in candidates:
                aliases[key].add(str(aid))

    reviews = _items(conn, waiting)
    steps = []
    for key, rows in candidates.items():
        if len(rows) != 1:
            continue
        row = rows[0]
        aid = row["attribute_id"]
        solid = property_name(row["canonical_name"])
        others = [m for m in matches[key] if m["id"] != aid]
        winner = None
        if others:
            twin = others[0]
            if (
                len(others) != 1
                or twin["name"] != solid
                or twin["status"] != "canonical"
                or twin["vt"] != row["value_type"]
                or (twin["unit"] is not None and row["canonical_unit"] not in (None, twin["unit"]))
            ):
                continue
            winner = twin["id"]
        if aliases[key] - {aid, winner} or not _eligible(
            reviews[aid], row["canonical_name"], winner
        ):
            continue
        steps.append(dict(before=row, solid=solid, winner=winner, items=reviews[aid]))
    return steps, len(waiting) - len(steps)


def _images(conn: Connection, steps: list[dict]) -> dict:
    ids = [s["before"]["attribute_id"] for s in steps]
    attrs = [UUID(i) for i in ids] + [UUID(s["winner"]) for s in steps if s["winner"]]
    rows = (
        conn.execute(
            text(
                "SELECT to_jsonb(a) FROM km.attributes a WHERE attribute_id=ANY(:ids) ORDER BY attribute_id"
            ),
            {"ids": attrs},
        )
        .scalars()
        .all()
    )
    return {"attributes": list(rows), "reviews": dict(_items(conn, ids))}


def _undo_plan(conn: Connection, audit: int, apply: bool) -> list[dict]:
    ref = conn.execute(
        text("SELECT ref FROM km.audit_log WHERE id=:id AND action=:action"),
        {"id": audit, "action": _ACTION},
    ).scalar_one_or_none()
    if not ref or ref.get("rule") != _RULE:
        raise ValueError("not a spelling release audit id")
    steps = ref["steps"]
    if _images(conn, steps) != ref["after"]:
        raise ValueError("attributes or reviews changed since release (or already undone)")
    for step in steps:
        if not step["winner"]:
            continue
        moved = step["merge"]["moved_claim_ids"]
        if moved:
            rows = (
                conn.execute(
                    text(
                        "SELECT attribute_id FROM km.claims WHERE claim_id=ANY(:ids)"
                        + (" FOR UPDATE" if apply else "")
                    ),
                    {"ids": moved},
                )
                .scalars()
                .all()
            )
            if len(rows) != len(moved) or any(str(a) != step["winner"] for a in rows):
                raise ValueError("moved claim bindings changed since release")
    return steps


def _change(conn: Connection, step: dict, actor: str, nonce: str, *, reverse: bool) -> None:
    from km.api.review import DecideBody, _effect_attribute_proposal, _finalize, _merge_attributes
    from km.orchestrator.core import enqueue_contradict_for_entities

    row = step["before"]
    aid = UUID(row["attribute_id"])
    if step["winner"]:
        if reverse:
            unmerge_attributes(conn, audit_ref=step["merge"], actor=actor)
        else:
            # Same operator-only, no-force path as a reviewer accepting a merge.
            step["merge"] = _merge_attributes(
                conn, winner=UUID(step["winner"]), loser=aid, actor=actor
            )
    else:
        rerun = f"{nonce}:{aid}"
        if reverse:
            conn.execute(
                text(
                    "UPDATE km.attributes SET status=:st, canonical_name=:name WHERE attribute_id=:id"
                ),
                {"id": aid, "st": row["status"], "name": row["canonical_name"]},
            )
        else:
            _effect_attribute_proposal(
                conn,
                row,
                "accept",
                extra=DecideBody(action="accept", canonical_name=step["solid"]),
                nonce=rerun,
            )
        entities = _live_entity_ids(conn, aid)
        if reverse and entities:
            enqueue_contradict_for_entities(conn, entities, nonce=rerun)
        enqueue_regen_pages_when_producer_off(conn, entities)
    for item in step["items"]:
        if reverse:
            conn.execute(
                text(
                    "UPDATE km.review_items SET status='open', decided_by=NULL, decided_at=NULL, decision=NULL WHERE item_id=:id"
                ),
                {"id": UUID(item["item_id"])},
            )
        else:
            _finalize(
                conn,
                item,
                "merge" if step["winner"] else "accept",
                _RULE,
                actor=f"system:release-spelling:{nonce}",
                close_status="auto_resolved",
                decision_extra={"winner_attribute_id": step["winner"]},
            )


def repair(
    conn: Connection,
    *,
    apply: bool = False,
    actor: str = "",
    expect: int | None = None,
    undo: int | None = None,
) -> dict[str, int]:
    """Caller owns one transaction. Dry runs take no write locks; apply re-plans under lock."""
    if is_personal_db(conn):
        raise ValueError("spelling release is corpus-only")
    if apply:
        if not actor.strip() or expect is None:
            raise ValueError("--apply requires --actor and --expect")
        conn.execute(
            text("LOCK TABLE km.review_items, km.attributes IN SHARE ROW EXCLUSIVE MODE NOWAIT")
        )
    steps, held = _plan(conn) if undo is None else (_undo_plan(conn, undo, apply), 0)
    merges = sum(bool(s["winner"]) for s in steps)
    result = dict(total=len(steps), merge=merges, accept=len(steps) - merges, held=held)
    if not apply:
        return result
    if expect != len(steps):
        raise ValueError(f"--expect does not match current total {len(steps)}")
    if not steps:
        return result
    nonce = uuid4().hex
    for step in steps:
        _change(conn, step, actor, nonce, reverse=undo is not None)
    if undo is None:
        record = dict(rule=_RULE, nonce=nonce, steps=steps, after=_images(conn, steps))
        result["audit_id"] = _audit(conn, actor, _ACTION, record)
    else:
        result["audit_id"] = _audit(
            conn, actor, _ACTION + ".undo", dict(rule=_RULE, release_id=undo)
        )
    return result
