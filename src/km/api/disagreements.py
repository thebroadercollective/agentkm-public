"""E7 / OI-241 — the human-vs-human disagreement surface (design §2, §5 deltas 6 and 10).

WHAT A ROW IS. A ``adjudication_qa.verdict`` audit row whose ``ref.effect`` is
``refused:human_decided`` (D-IMPL-208): the machine plane merged two entities, a human had
ALREADY decided that pair and upheld the merge, and the QA sitter then disagreed. Because the
prior decision was a human's, the machine-plane evaluators exclude the row from every count
(owner ruling 2026-08-23) — which is correct for measuring the machine and leaves the
disagreement itself with nowhere to go. This surface is that somewhere.

═══════════════════════════════════════════════════════════════════════════════════════════
WHAT THIS MODULE MAY NOT DO
═══════════════════════════════════════════════════════════════════════════════════════════
**It mutates nothing.** ``POST .../settle`` writes ONE ``qa.disagreement_settled`` audit row
and returns; it moves no entities, closes no review item, touches no claim. The acting
direction for a ``refused:human_decided`` row is an UNMERGE, and that runs through the
existing audited, reversible path — ``km entities unmerge --audit-id <entity.merge id>``,
which enforces D-IMPL-134 chain order — rendered by the UI as a documented command
(design §5 delta 6). Building a settle-and-unmerge button here would be a NEW mutation path
on the human-only adjudication plane (invariant 3), created by the work that exists to hand
humans the decision back.

Consequence for the payload: ``machine_decision.audit_ids[0]`` **is the ``entity.merge`` row's
id**, because that is the id the frontend pastes into the command. The ``adjudication.decision``
row's id travels too (and in ``decision_audit_id``), but never first — ``km entities unmerge``
refuses any audit row that is not an ``entity.merge``, so a wrong id in slot 0 would ship a
command that always fails. When the anchor cannot be found, ``audit_ids`` is EMPTY: the UI then
renders a ``<audit-id>`` placeholder, which is better than a plausible command built on the
wrong row.

═══════════════════════════════════════════════════════════════════════════════════════════
COST (OI-201) AND ONE KNOWN BOUND
═══════════════════════════════════════════════════════════════════════════════════════════
Every read is index-backed and bounded, with ``SET LOCAL statement_timeout``:

* the verdict scan and the settled-marker read ride 0033's and 0038's partial indexes (the
  action literals are spelled INLINE, not bound as parameters, so the planner can prove the
  partial predicate — the 0034 precedent);
* the machine decision is a point lookup on ``audit_log_decision_item_idx``;
* the ``entity.merge`` anchor is found by a **primary-key range scan** in a small id window
  after the decision row: the two rows are written by the same actor in the same transaction,
  so the anchor is a handful of ids later. There is no index on that row's ``ref``, and adding
  one for a page that renders a handful of rows is not the trade.

⚠ **The human side carries no audit ids** (and says so with an empty list). ``review.decide``
is not indexed by ``ref->>'item_id'``, so fetching them would be a seq scan of an append-only
210 MB table per rendered row — the exact class that took the cluster down for nine minutes on
2026-08-04. The human's provenance comes from ``km.review_items`` (``decided_by`` /
``decided_at`` / ``decision``), which is a primary-key point lookup and is the durable record
of that decision anyway.

⚠ **Design §5 delta 10 — known bound, recorded not fixed:** verdict rows written BEFORE
D-IMPL-208 carry ``effect = ''`` and are therefore invisible to this list. The marker did not
exist when they were written, so nothing distinguishes a human-vs-human refusal among them.
Currently vacuous on corpus A (the relight's verdicts all post-date the ruling).
"""

from __future__ import annotations

import datetime as _dt
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.deps import audit, request_engine, require_admin
from km.review import qa_gate

router = APIRouter(prefix="/api/adjudication/disagreements")

#: The audit action a settle writes. THE ONLY WRITE IN THIS MODULE. 0038's partial index
#: ``audit_log_disagreement_settled_idx`` is keyed on this literal — keep them in step.
SETTLED_AUDIT_ACTION = "qa.disagreement_settled"

#: The one verdict effect this surface is about (D-IMPL-208 / ``qa_gate``). Spelled once,
#: imported from the module that owns the vocabulary, never re-typed.
DISAGREEMENT_EFFECT = qa_gate.EFFECT_REFUSED_HUMAN

#: Hard ceiling on rendered rows. Human QA sittings produce a few hundred verdicts per relight
#: and only a fraction refuse, so this is a fence rather than a paging scheme; it exists so the
#: read stays bounded no matter how the log grows.
MAX_ROWS = 200

#: Every read runs under this. A page that renders a handful of rows has no business holding a
#: backend for longer, and an unbounded ad-hoc read on this box is a documented outage.
_TIMEOUT_MS = 10_000

#: The id window searched for the ``entity.merge`` anchor after the decision row. The two are
#: written in ONE transaction, so in practice the gap is single digits; concurrent writers can
#: interleave, which is what the slack is for.
_ANCHOR_WINDOW = 500

#: OI-461: ``:any_script`` / ``:script`` scope the listing by the verdict's ``pair_script``
#: (lane Z writes it on every verdict; a pre-lane-Z row carries none and matches ``''``). The
#: filter is in the SQL, never a Python post-filter, so ``LIMIT`` counts rows of the scope asked
#: for rather than returning fewer than it could.
_VERDICT_SQL = f"""
SELECT id, ts, actor, ref FROM km.audit_log
 WHERE action = '{qa_gate.QA_VERDICT_AUDIT_ACTION}'
   AND ref ->> 'effect' = '{DISAGREEMENT_EFFECT}'
   AND (:any_script OR COALESCE(ref ->> 'pair_script', '') = :script)
 ORDER BY id DESC LIMIT :lim
"""

_VERDICT_BY_ID_SQL = f"""
SELECT id, ts, actor, ref FROM km.audit_log
 WHERE id = :i AND action = '{qa_gate.QA_VERDICT_AUDIT_ACTION}'
   AND ref ->> 'effect' = '{DISAGREEMENT_EFFECT}'
"""

_SETTLED_SQL = f"""
SELECT DISTINCT ref ->> 'verdict_id' AS verdict_id FROM km.audit_log
 WHERE action = '{SETTLED_AUDIT_ACTION}' AND ref ->> 'verdict_id' IS NOT NULL
"""

_SETTLED_ONE_SQL = f"""
SELECT 1 FROM km.audit_log
 WHERE action = '{SETTLED_AUDIT_ACTION}' AND ref ->> 'verdict_id' = :v LIMIT 1
"""

_ITEM_SQL = """
SELECT item_id, ref, status, decided_by, decided_at, decision
  FROM km.review_items WHERE item_id = :i
"""

_DECISION_SQL = """
SELECT id, ts, actor, ref FROM km.audit_log
 WHERE action = 'adjudication.decision' AND ref ->> 'item_id' = :i
   AND ref ->> 'action' = 'merge'
 ORDER BY id DESC LIMIT 1
"""

_ANCHOR_SQL = """
SELECT id FROM km.audit_log
 WHERE id > :d AND id <= :hi AND action = 'entity.merge' AND ref ->> 'loser' = :loser
 ORDER BY id LIMIT 1
"""

_NAMES_SQL = "SELECT entity_id, canonical_name FROM km.entities WHERE entity_id = ANY(:ids)"


class SettleBody(BaseModel):
    """The settle POST's body. ``note`` is the only field — there is nothing to act on."""

    note: str = Field(default="", max_length=2000)


# ---------------------------------------------------------------------------------------
# query layer — one function per question, each index-backed and bounded
# ---------------------------------------------------------------------------------------
def _bound(conn: Any) -> None:
    conn.execute(text(f"SET LOCAL statement_timeout = {_TIMEOUT_MS}"))


def _rows(result: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in result.mappings()]


def _verdict_rows(conn: Any, limit: int, script: str | None = None) -> list[dict[str, Any]]:
    """Newest-first disagreement verdicts; ``script`` (OI-461) keeps one ``pair_script`` only
    (``""`` = rows that recorded none), ``None`` keeps every script."""
    params = {"lim": limit, "any_script": script is None, "script": script or ""}
    return _rows(conn.execute(text(_VERDICT_SQL), params))


def _verdict_by_id(conn: Any, verdict_id: int) -> dict[str, Any] | None:
    row = conn.execute(text(_VERDICT_BY_ID_SQL), {"i": verdict_id}).mappings().first()
    return dict(row) if row is not None else None


def _settled_ids(conn: Any) -> set[str]:
    return {str(r["verdict_id"]) for r in _rows(conn.execute(text(_SETTLED_SQL)))}


def _is_settled(conn: Any, verdict_id: int) -> bool:
    return conn.execute(text(_SETTLED_ONE_SQL), {"v": str(verdict_id)}).first() is not None


def _review_item(conn: Any, item_id: str) -> dict[str, Any] | None:
    row = conn.execute(text(_ITEM_SQL), {"i": item_id}).mappings().first()
    return dict(row) if row is not None else None


def _machine_decision(conn: Any, item_id: str) -> dict[str, Any] | None:
    row = conn.execute(text(_DECISION_SQL), {"i": item_id}).mappings().first()
    return dict(row) if row is not None else None


def _unmerge_anchor(conn: Any, decision_id: int, loser: str) -> int | None:
    """The ``entity.merge`` audit id the merge is undone by — see the module docstring."""
    if not loser:
        return None
    row = conn.execute(
        text(_ANCHOR_SQL),
        {"d": decision_id, "hi": decision_id + _ANCHOR_WINDOW, "loser": str(loser)},
    ).first()
    return int(row[0]) if row is not None else None


def _entity_names(conn: Any, ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    rows = _rows(conn.execute(text(_NAMES_SQL), {"ids": ids}))
    return {str(r["entity_id"]): str(r["canonical_name"]) for r in rows}


# ---------------------------------------------------------------------------------------
# shaping
# ---------------------------------------------------------------------------------------
def _iso(value: Any) -> str:
    """ISO-8601 for a timestamp, ``""`` for a missing one. Never ``None``: the frontend types
    every timestamp on this payload as ``string`` and would render a null as the word "null"."""
    if value is None:
        return ""
    if isinstance(value, _dt.datetime | _dt.date):
        return value.isoformat()
    return str(value)


def _human_action(item: dict[str, Any] | None) -> str:
    if item is None:
        return ""
    decision = item.get("decision") or {}
    if isinstance(decision, dict) and decision.get("action"):
        return str(decision["action"])
    return str(item.get("status") or "")


def _machine_block(
    verdict_ref: dict[str, Any], decision: dict[str, Any] | None, anchor: int | None
) -> dict[str, Any]:
    if decision is None:
        # No merge decision row: the campaign/actor are unknown and there is nothing to
        # unmerge by id. Rendered as blanks rather than omitted — an absent machine side is
        # itself something the adjudicator needs to see.
        return {
            "campaign": "",
            "actor": "",
            "decided_at": "",
            "effect": str(verdict_ref.get("effect") or ""),
            "audit_ids": [],
            "decision_audit_id": None,
        }
    ref = decision.get("ref") or {}
    decision_id = int(decision["id"])
    return {
        "campaign": str(ref.get("campaign_id") or ""),
        "actor": str(decision.get("actor") or ""),
        "decided_at": _iso(decision.get("ts")),
        "effect": str(verdict_ref.get("effect") or ""),
        # ANCHOR FIRST — the frontend pastes audit_ids[0] into `km entities unmerge`.
        "audit_ids": [anchor, decision_id] if anchor is not None else [],
        "decision_audit_id": decision_id,
    }


def _scope_block(verdict_ref: dict[str, Any], decision: dict[str, Any] | None) -> dict[str, Any]:
    """OI-461: WHICH plane a disagreement belongs to — its script and configuration.

    The verdict's own ``pair_script`` / ``config_sha`` (the sitting that recorded it) govern;
    the machine decision's fill in for a verdict that carries none. ``certified_scope`` answers
    the CERTIFIED question (:func:`km.claims.adjudication.qa.in_certified_scope`: an
    adjudication-ready or unrecorded script under ``CERTIFIED_CONFIG_SHA`` or none recorded),
    so a lifted Han sitting's disagreement is labelled as such rather than read as an en/ru one.

    ⚠ NOT the same sha as ``km status``'s QA-sitting line, which counts the LIVE configuration's
    scope (``in_live_scope`` against ``CampaignConfig.scoring_sha()``). The two agree while the
    live km.toml is the certified one; in dev mode they differ on purpose (Fable r1 MAJOR).
    """
    from km.claims.adjudication.qa import in_certified_scope, scope_label

    dref = (decision or {}).get("ref") or {}
    script = str(verdict_ref.get("pair_script") or dref.get("pair_script") or "")
    sha = str(verdict_ref.get("config_sha") or dref.get("config_sha") or "")
    return {
        "pair_script": script,
        "config_sha": sha,
        "label": scope_label(script, sha),
        "certified_scope": in_certified_scope(script, sha),
    }


def _assemble(
    verdict: dict[str, Any],
    item: dict[str, Any] | None,
    decision: dict[str, Any] | None,
    anchor: int | None,
    names: dict[str, str],
    *,
    settled: bool,
) -> dict[str, Any]:
    ref = dict(verdict.get("ref") or {})
    item_ref = (item or {}).get("ref") or {}
    left = str(item_ref.get("left_entity_id") or "")
    right = str(item_ref.get("right_entity_id") or "")
    return {
        "verdict_id": str(verdict["id"]),
        "item_id": str(ref.get("item_id") or ""),
        "entity_a": {"id": left, "name": names.get(left, "")},
        "entity_b": {"id": right, "name": names.get(right, "")},
        "machine_decision": _machine_block(ref, decision, anchor),
        "human_decision": {
            "actor": str(ref.get("closed_by") or (item or {}).get("decided_by") or ""),
            "decided_at": _iso((item or {}).get("decided_at")),
            "action": _human_action(item),
            # Deliberately empty — see the module docstring's cost note. review.decide is not
            # indexed by item_id, and km.review_items IS the durable record of this decision.
            "audit_ids": [],
        },
        "qa": {"sitter": str(verdict.get("actor") or ""), "ts": _iso(verdict.get("ts"))},
        "scope": _scope_block(ref, decision),
        "settled": settled,
    }


@router.get("")
def list_disagreements(
    user: Annotated[UserCtx, Depends(require_admin)],
    include_settled: Annotated[bool, Query()] = False,
    pair_script: Annotated[str | None, Query(max_length=32)] = None,
) -> dict:
    """Every ``refused:human_decided`` verdict, newest first; settled rows filtered by default.

    Filtered, never deleted (design §2): the toggle re-requests with ``include_settled=true``
    and the same rows come back marked.

    OI-461: every row carries its ``scope`` (script + config sha), and ``pair_script`` narrows
    the list to one script (``pair_script=`` = rows that recorded none). The DEFAULT still lists
    every script: a disagreement hidden by a default filter would be a disagreement nobody
    sees; the scope field is what stops a Han one reading as en/ru.
    """
    items: list[dict[str, Any]] = []
    with request_engine().connect() as conn:
        _bound(conn)
        verdicts = _verdict_rows(conn, MAX_ROWS, pair_script)
        settled_ids = _settled_ids(conn)
        for verdict in verdicts:
            settled = str(verdict["id"]) in settled_ids
            if settled and not include_settled:
                continue
            item_id = str((verdict.get("ref") or {}).get("item_id") or "")
            item = _review_item(conn, item_id) if item_id else None
            decision = _machine_decision(conn, item_id) if item_id else None
            anchor = (
                _unmerge_anchor(
                    conn,
                    int(decision["id"]),
                    str(((decision.get("ref") or {}).get("prior_state") or {}).get("loser") or ""),
                )
                if decision is not None
                else None
            )
            item_ref = (item or {}).get("ref") or {}
            names = _entity_names(
                conn,
                [
                    e
                    for e in (
                        str(item_ref.get("left_entity_id") or ""),
                        str(item_ref.get("right_entity_id") or ""),
                    )
                    if e
                ],
            )
            items.append(_assemble(verdict, item, decision, anchor, names, settled=settled))
    return {"items": items}


@router.post("/{verdict_id}/settle")
def settle_disagreement(
    verdict_id: str,
    body: SettleBody,
    user: Annotated[UserCtx, Depends(require_admin)],
) -> dict:
    """Record that an admin has settled this disagreement. WRITES ONE AUDIT ROW, NOTHING ELSE.

    404 for an unknown (or non-``refused:human_decided``) verdict id — a marker referencing a
    row that is not a disagreement would put a settled flag where no reader could ever explain
    it. 409 when one already stands: the log is append-only, and a second marker would make
    "who settled this, and when" ambiguous for no gain.

    The actual act — ``km entities unmerge --audit-id`` — happened (or did not) in a terminal
    before this call. The endpoint deliberately cannot verify it: verifying would mean this
    route reading the entity registry to decide whether a human's bookkeeping is allowed, and
    an admin who marks a row settled without acting has changed nothing but the filter.
    """
    try:
        numeric = int(verdict_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404, detail=f"unknown verdict {verdict_id!r}") from None

    with request_engine().begin() as conn:
        _bound(conn)
        verdict = _verdict_by_id(conn, numeric)
        if verdict is None:
            raise HTTPException(
                status_code=404,
                detail=f"no {DISAGREEMENT_EFFECT} QA verdict with audit id {numeric}",
            )
        if _is_settled(conn, numeric):
            raise HTTPException(status_code=409, detail=f"verdict {numeric} is already settled")
        ref = dict(verdict.get("ref") or {})
        audit(
            conn,
            actor=user.user_id,
            action=SETTLED_AUDIT_ACTION,
            ref={
                "verdict_id": str(numeric),
                "item_id": str(ref.get("item_id") or ""),
                "note": body.note,
            },
        )
    return {"verdict_id": str(numeric), "settled": True, "note": body.note}
