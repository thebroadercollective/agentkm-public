"""Per-campaign selective revert (Package 4 §6.3, Lane B).

Generalizes ``eval/tools/dev_adjudicate.py``'s revert/sweep/verify-clean from ONE hardcoded
actor to a per-campaign one. That generalization is the whole point of the actor convention
(§1, MF-4): because ``merge_entities`` stamps its ``entity.merge`` reversal record with the
CALLER's actor, ``system:llm-adjudication:<campaign_id>`` makes a campaign selectively
revertible with no ref surgery and no extra bookkeeping table.

Three properties carried forward from v1, each of which cost an incident to learn:

* **newest first.** Merges chain (A→B, then B→C); replaying them in forward order unmerges
  into a tombstone.
* **the OI-204 polarity fold is threaded.** ``unmerge_entities`` re-attaches claims, and a
  post-flip unmerge that forgets the fold re-keys them on UNfolded cluster keys.
* **the D-IMPL-134 ordering rule is ENFORCED, not documented.** If a human decision was
  layered on top of a campaign merge, reverting the machine set first corrupts the human
  one. v1 learned this on attributes (175 live rows would have been wedged); the entity
  plane has no attribute tombstone, but the same class exists, so the guard refuses and
  the refusal text names the order to run things in.

Runtime honesty (AD-2): this is a serial per-row loop. At slice scale (~800 merges) budget
15-45 minutes; at full-queue scale (~12k) budget HOURS.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from km.claims.adjudication import actors as _actors
from km.graph.contract.rows import Touched

#: Persisted marker that a revert ran (v1's ``SWEEP_AUDIT_ACTION`` discipline, OI-107).
#: ``verify-clean`` requires one that POSTDATES the newest decision row: "residuals are
#: zero" plus "a revert was recorded" is strictly stronger than residuals alone.
SWEEP_AUDIT_ACTION = "adjudication.sweep"


def revert_actor(campaign_id: str) -> str:
    """The actor the unmerges are written under — distinct from the campaign's own."""
    return f"{_actors.campaign_actor(campaign_id)}-revert"


@dataclass
class RevertResult:
    campaign_id: str
    merges_reverted: int = 0
    items_reopened: int = 0
    dry_run: bool = True
    marker_id: int | None = None
    failures: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# enumeration
# ---------------------------------------------------------------------------
_MERGE_AUDITS_SQL = (
    "SELECT id, ref FROM km.audit_log WHERE actor = :a AND action = 'entity.merge' ORDER BY id DESC"
)


def campaign_merges(conn, campaign_id: str) -> list[dict]:
    """Every merge this campaign made, NEWEST FIRST (chained-merge safety)."""
    rows = (
        conn.execute(text(_MERGE_AUDITS_SQL), {"a": _actors.campaign_actor(campaign_id)})
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


#: A later, NON-campaign entity audit row sitting on a row this campaign merged. Reverting
#: underneath one of those rewrites state the later writer owns. ``id >`` is the ordering:
#: audit_log ids are monotonic, so "later" needs no timestamp comparison.
_LATER_FOREIGN_SQL = """
SELECT later.id, later.actor, later.action,
       COALESCE(later.ref->>'loser', later.ref->>'winner') AS entity_id
  FROM km.audit_log later
 WHERE later.action IN ('entity.merge', 'entity.unmerge')
   AND later.actor <> :a
   AND later.id > :since
   AND (later.ref->>'winner' = ANY(:ents) OR later.ref->>'loser' = ANY(:ents))
 ORDER BY later.id
 LIMIT 20
"""


def later_foreign_writes(conn, campaign_id: str) -> list[dict]:
    """Non-campaign entity merges/unmerges layered on top of this campaign's rows."""
    merges = campaign_merges(conn, campaign_id)
    if not merges:
        return []
    ents: list[str] = []
    for m in merges:
        ref = m["ref"] or {}
        ents += [str(ref.get("winner") or ""), str(ref.get("loser") or "")]
    since = min(int(m["id"]) for m in merges)
    rows = (
        conn.execute(
            text(_LATER_FOREIGN_SQL),
            {"a": _actors.campaign_actor(campaign_id), "since": since, "ents": ents},
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def ordering_refusal_message(campaign_id: str, offenders: list[dict]) -> str:
    """The fail-loud refusal text. Names the ORDERING RULE, the count, and sample rows."""
    sample = ", ".join(
        f"audit {o['id']} {o['action']} by {o['actor']} on {o['entity_id']}" for o in offenders[:5]
    )
    return (
        f"REFUSING to revert campaign {campaign_id!r}: {len(offenders)} later "
        f"'entity.merge'/'entity.unmerge' audit row(s) by other actors sit on entities this "
        "campaign merged.\n"
        "Reverting underneath them replays THIS campaign's reversal record over state a "
        "later writer owns, which is not a reversal — it is a second, unrecorded edit.\n"
        "ORDERING RULE (D-IMPL-134): replay the LATER reversals first, newest first, THEN "
        "run this campaign revert. `km adjudicate verify-clean --campaign <id>` reports the "
        "residuals either way.\n"
        f"offending rows (first {min(5, len(offenders))} of {len(offenders)}): {sample}"
    )


def assert_revertible(conn, campaign_id: str) -> None:
    """Raise (``SystemExit``) if the D-IMPL-134 ordering precondition is violated.

    Runs BEFORE the first unmerge on purpose: a revert that undid half the merges and then
    aborted is itself the wedged state.
    """
    offenders = later_foreign_writes(conn, campaign_id)
    if offenders:
        raise SystemExit(ordering_refusal_message(campaign_id, offenders))


# ---------------------------------------------------------------------------
# the reversal
# ---------------------------------------------------------------------------
def _fold_enabled() -> bool:
    """``[resolution].polarity_fold_enabled``, read exactly as resolve reads it (OI-204)."""
    from km.claims.resolve import _polarity_fold_enabled
    from km.common.config import load_config

    return _polarity_fold_enabled(load_config().toml)


def _canon_enabled() -> bool:
    """``[claims].value_canon_enabled`` (OI-487 lane Q2) — the identifier canon identity flag,
    read exactly as resolve reads it; threaded for the same reason as :func:`_intervals_enabled`."""
    from km.claims.value_canon import value_canon_enabled
    from km.common.config import load_config

    return value_canon_enabled(load_config().toml)


def _intervals_enabled() -> bool:
    """``[contradiction].interval_compare_enabled``, read exactly as resolve reads it (OI-147).

    Sibling of :func:`_fold_enabled`, for the same reason: it is an IDENTITY flag, so a
    reversal that does not thread it re-keys moved claims on a stale vintage.
    """
    from km.claims.compare import interval_compare_enabled
    from km.common.config import load_config

    return interval_compare_enabled(load_config().toml)


def unmerge_one(
    conn,
    audit_ref: dict,
    *,
    actor: str,
    by: str,
    fold: bool | None = None,
    intervals: bool | None = None,
    canon: bool | None = None,
    touched: Touched | None = None,
) -> None:
    """Replay ONE merge's reversal record on the caller's connection (no commit of its own).

    ``fold`` (OI-204) and ``intervals`` (OI-147) are threaded rather than defaulted inside
    ``unmerge_entities`` because both flags live in km.toml and the reversal must key claims
    with the SAME identity resolve ships. They travel together. ``touched``: the collector of a
    transaction that reverses several (OI-1349).
    """
    from km.claims.merge import unmerge_entities
    from km.common.config import load_config
    from km.graph.contract.levers import graph_levers

    unmerge_entities(
        conn,
        audit_ref=audit_ref,
        actor=actor,
        by=by,
        graph=graph_levers(load_config().toml),
        fold=_fold_enabled() if fold is None else fold,
        intervals=_intervals_enabled() if intervals is None else intervals,
        canon=_canon_enabled() if canon is None else canon,
        touched=touched,
    )


_REOPEN_SQL = (
    "UPDATE km.review_items SET status = 'open', decided_by = NULL, decided_at = NULL,"
    " decision = NULL WHERE decided_by = :a"
)


def reopen_items(conn, campaign_id: str) -> int:
    """Reopen every item this campaign closed. Per-campaign by construction (the actor)."""
    return int(conn.execute(text(_REOPEN_SQL), {"a": _actors.campaign_actor(campaign_id)}).rowcount)


def revert_campaign_on(conn, campaign_id: str) -> RevertResult:
    """Revert ONE campaign inside the CALLER's transaction (all-or-nothing).

    Used by the revert drill (§8.6) and by tests. ``revert_campaign`` below is the
    production entry point and commits per row instead, matching the apply path's
    per-item isolation — at slice scale an all-or-nothing revert would hold thousands of
    row locks for the length of the loop.
    """
    from km.api.deps import audit
    from km.graph.subjects.listed import reconcile_touched

    assert_revertible(conn, campaign_id)
    res = RevertResult(campaign_id=campaign_id, dry_run=False)
    ractor = revert_actor(campaign_id)
    touched = Touched()
    for m in campaign_merges(conn, campaign_id):
        unmerge_one(conn, m["ref"] or {}, actor=ractor, by="run", touched=touched)
        res.merges_reverted += 1
    reconcile_touched(conn, touched, actor=ractor)  # once, after the last entity lock (OI-1349)
    res.items_reopened = reopen_items(conn, campaign_id)
    audit(
        conn,
        actor=ractor,
        action=SWEEP_AUDIT_ACTION,
        ref={
            "campaign_id": campaign_id,
            "merges_reverted": res.merges_reverted,
            "items_reopened": res.items_reopened,
            "failures": [],
        },
    )
    return res


def revert_campaign(engine, campaign_id: str, *, apply: bool = False) -> RevertResult:
    """Revert ONE campaign: unmerge newest-first, reopen its items, write the marker.

    NOT atomic across the merge loop — it commits per row, matching the per-item isolation
    the apply path uses. A mid-loop failure therefore leaves merges PARTIALLY reverted with
    NO marker written; ``verify_clean`` is the recovery probe. Take the campaign's pg_dump
    (§8.1 item 5) before running this for real.
    """
    from km.api.deps import audit

    res = RevertResult(campaign_id=campaign_id, dry_run=not apply)
    with engine.connect() as conn:
        assert_revertible(conn, campaign_id)
        merges = campaign_merges(conn, campaign_id)
    if not apply:
        res.merges_reverted = len(merges)
        with engine.connect() as conn:
            res.items_reopened = int(
                conn.execute(
                    text("SELECT count(*) FROM km.review_items WHERE decided_by = :a"),
                    {"a": _actors.campaign_actor(campaign_id)},
                ).scalar_one()
            )
        return res

    ractor = revert_actor(campaign_id)
    for m in merges:
        try:
            with engine.begin() as conn:
                unmerge_one(conn, m["ref"] or {}, actor=ractor, by="run")
            res.merges_reverted += 1
        except Exception as exc:  # noqa: BLE001 - every failure is reported, none is hidden
            res.failures.append(f"audit {m['id']}: {exc}")
    with engine.begin() as conn:
        res.items_reopened = reopen_items(conn, campaign_id)
        audit(
            conn,
            actor=ractor,
            action=SWEEP_AUDIT_ACTION,
            ref={
                "campaign_id": campaign_id,
                "merges_reverted": res.merges_reverted,
                "items_reopened": res.items_reopened,
                "failures": res.failures,
            },
        )
        res.marker_id = int(
            conn.execute(
                text("SELECT max(id) FROM km.audit_log WHERE actor = :a AND action = :s"),
                {"a": ractor, "s": SWEEP_AUDIT_ACTION},
            ).scalar_one()
        )
    return res


# ---------------------------------------------------------------------------
# verify-clean
# ---------------------------------------------------------------------------
def verify_clean_on(conn, campaign_id: str) -> tuple[int, list[str]]:
    """``(total_residual, lines)`` for ONE campaign. Read-only; 0 == fully reverted."""
    from km.claims.adjudication.writeback import DECISION_AUDIT_ACTION

    actor = _actors.campaign_actor(campaign_id)
    lines: list[str] = []
    n_items = int(
        conn.execute(
            text("SELECT count(*) FROM km.review_items WHERE decided_by = :a"), {"a": actor}
        ).scalar_one()
    )
    n_merges = int(
        conn.execute(
            text(
                "SELECT count(*) FROM km.entities WHERE status = 'merged' AND entity_id IN ("
                " SELECT (ref->>'loser')::uuid FROM km.audit_log"
                " WHERE actor = :a AND action = 'entity.merge')"
            ),
            {"a": actor},
        ).scalar_one()
    )
    total = 0
    for label, n in (
        ("review_items still closed by this campaign", n_items),
        ("entities still merged by this campaign", n_merges),
    ):
        if n:
            lines.append(f"RESIDUAL: {n} {label}")
        total += n
    newest_decision = conn.execute(
        text("SELECT max(id) FROM km.audit_log WHERE actor = :a AND action = :dec"),
        {"a": actor, "dec": DECISION_AUDIT_ACTION},
    ).scalar_one()
    # A campaign that never decided anything is trivially clean; demanding a revert marker
    # for it would report a campaign that never ran as un-reverted.
    if total == 0 and newest_decision is not None:
        marker_ok = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM km.audit_log m WHERE m.action = :sweep"
                    " AND m.actor = :ra AND m.id > COALESCE((SELECT max(id) FROM km.audit_log"
                    " WHERE actor = :a AND action = :dec), 0)"
                ),
                {
                    "sweep": SWEEP_AUDIT_ACTION,
                    "ra": revert_actor(campaign_id),
                    "a": actor,
                    "dec": DECISION_AUDIT_ACTION,
                },
            ).scalar_one()
        )
        if not marker_ok:
            lines.append(
                f"RESIDUAL: no {SWEEP_AUDIT_ACTION} marker postdates the newest "
                f"{DECISION_AUDIT_ACTION} row — residuals are 0 but no revert was recorded"
            )
            return 1, lines
    return total, lines


def verify_clean(engine, campaign_id: str) -> tuple[int, list[str]]:
    with engine.connect() as conn:
        return verify_clean_on(conn, campaign_id)


# ---------------------------------------------------------------------------
# QA remediation seam (interface doc §3 / §6, plan §9.2)
# ---------------------------------------------------------------------------
#: Answers of :func:`merge_state`. UNKNOWN is not an error — it is "this reader cannot say",
#: and every caller must take it as the conservative direction (the merge stands).
MERGE_STATE_MERGED = "merged"
MERGE_STATE_UNMERGED = "unmerged"
MERGE_STATE_UNKNOWN = "unknown"

#: The item's newest machine MERGE decision. Not actor-scoped, unlike
#: ``remediate_merge``'s: this reader runs precisely when a HUMAN owns ``decided_by``, so a
#: campaign-actor lookup would find nothing and report UNKNOWN on every item it exists for.
#: The action is a literal so 0034's ``audit_log_decision_item_idx`` is provable.
_ITEM_MERGE_DECISION_SQL = (
    "SELECT ref FROM km.audit_log WHERE action = '{a}' AND ref->>'item_id' = :i"
    " AND ref->>'action' = 'merge' ORDER BY id DESC LIMIT 1"
)


def merge_state(conn, item: dict) -> str:
    """Is the machine's merge for this item STILL STANDING? (owner ruling 2026-08-23.)

    The QA sitting's disagree on an item a human had already re-decided means one of two
    OPPOSITE things, and this is the reader that tells them apart:

    * ``merged`` — the pair is still folded, so the prior human UPHELD the machine's merge
      and it is the QA sitter they disagree with. Human-vs-human: no machine-plane evidence
      (``qa_gate.EFFECT_REFUSED_HUMAN``).
    * ``unmerged`` — the pair is apart, so the prior human had already reached the QA
      sitter's conclusion and undid it. That is a CONFIRMED machine false merge, counted
      everywhere a false merge counts, with nothing left to reverse
      (``qa_gate.EFFECT_CONFIRMED_ALREADY_UNMERGED``).
    * ``unknown`` — no merge decision row, no ``prior_state``, or the loser row is gone. The
      caller takes the conservative direction (as if ``merged``); this is a distinct answer
      only so the caller can say WHY when it has to.

    **The LIVE registry decides, not the audit trail.** "Is it merged now" is a fact about
    ``km.entities``, and reading it there costs one point lookup and cannot be fooled by an
    unmerge someone recorded without an audit row, or by a chain of merge/unmerge rows whose
    net effect a reader would have to replay. Who undid it is deliberately NOT part of the
    answer: a merge that no longer stands is not evidence that the machine was right,
    whoever pulled it apart.

    ⚠ A loser that is ``status='merged'`` into some OTHER winner reads ``merged``. The pair
    is not what the machine made it, but the entity is still folded away and the
    conservative direction is the one that counts nothing.
    """
    from km.claims.adjudication.writeback import DECISION_AUDIT_ACTION

    dec = conn.execute(
        text(_ITEM_MERGE_DECISION_SQL.format(a=DECISION_AUDIT_ACTION)),
        {"i": str(item.get("item_id"))},
    ).scalar_one_or_none()
    prior = (dec or {}).get("prior_state") or {}
    loser = prior.get("loser")
    if not (prior.get("winner") and loser):
        return MERGE_STATE_UNKNOWN
    status = conn.execute(
        text("SELECT status::text FROM km.entities WHERE entity_id = :e"), {"e": str(loser)}
    ).scalar_one_or_none()
    if status is None:
        return MERGE_STATE_UNKNOWN
    return MERGE_STATE_MERGED if status == "merged" else MERGE_STATE_UNMERGED


def remediate_merge(conn, item: dict, verdict: Any = None) -> bool:
    """``remediate_fn`` for ``km.review.qa_gate.record_verdicts``: undo a rejected merge.

    A human QA verdict of DISAGREE on a merge is a confirmed false merge, and reopening
    the item alone would leave the wrong entity folded — the item would be re-decidable
    while the damage stayed. This finds the ``entity.merge`` reversal record for the item's
    pair and replays it, on the CALLER's connection so the reopen and the reversal are ONE
    transaction (§9.2).

    Returns True when a merge was actually reversed. A disagree on a reject-close or a
    residue close has nothing to reverse and returns False — that is not an error, it is
    the 2c-shaped case where a reopen is the whole remedy.

    Permitted while the gate is DARK (plan §14 AD-C): darkening the plane must not disable
    the machinery that cleans up after it.
    """
    from km.claims.adjudication.writeback import DECISION_AUDIT_ACTION

    decided_by = item.get("decided_by") or ""
    campaign_id = _actors.campaign_id_from_actor(decided_by)
    if not campaign_id:
        return False
    dec = (
        conn.execute(
            text(
                "SELECT ref FROM km.audit_log WHERE actor = :a AND action = :d"
                " AND ref->>'item_id' = :i AND ref->>'action' = 'merge'"
                " ORDER BY id DESC LIMIT 1"
            ),
            {"a": decided_by, "d": DECISION_AUDIT_ACTION, "i": str(item["item_id"])},
        )
        .mappings()
        .one_or_none()
    )
    if dec is None:
        return False
    prior = (dec["ref"] or {}).get("prior_state") or {}
    winner, loser = prior.get("winner"), prior.get("loser")
    if not (winner and loser):
        return False
    merge_row = (
        conn.execute(
            text(
                "SELECT ref FROM km.audit_log WHERE actor = :a AND action = 'entity.merge'"
                " AND ref->>'winner' = :w AND ref->>'loser' = :l ORDER BY id DESC LIMIT 1"
            ),
            {"a": decided_by, "w": str(winner), "l": str(loser)},
        )
        .mappings()
        .one_or_none()
    )
    if merge_row is None:
        return False
    unmerge_one(conn, merge_row["ref"] or {}, actor=revert_actor(campaign_id), by="person")
    return True
