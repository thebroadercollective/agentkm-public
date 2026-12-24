"""C-1 AND C-2 OF DESIGN-CONTRADICT-RETURN r1.2 (owner R-147-283 D1, D2; R-147-287): WHAT THE CONFLICT PLANE HAS CHECKED.

FOUR STATES per subject and plane sha. COMPLETE and PARTIAL are written here, in the contradict stage's own commit
(``km.conflict_coverage``, migration 0096); OWED and NOT CHECKED BY RULE are READ, never stored:

* COMPLETE  every fact of the subject was compared under this sha (a continuation's last slice completes it, and then it
            retires against the union of what its generation raised, never against one window);
* PARTIAL   a cap left work: the cap is named, the cursor stored, and ONE continuation job per subject and generation is
            queued below the chain's jobs (:data:`CONTINUATION_PRIORITY`), so partial ends without an operator;
* OWED      an eligible fact newer than the row, a row of another sha, no row at all, or a contradict job queued for the
            subject (a C-7 change queues one, ``km.graph.conflicts.triggers``);
* NOT CHECKED BY RULE, as fact counts by reason: the hold (by language), a dark ':act' cell, a value in words; and a
            personal store: not checked, by ruling (R-147-287 O-5; the plane guard C-0).
Beside them: the pairs compared and held by the show mask (C-5).

THE READING FOR R-147-279: owed 0 AND partial 0, with not-checked stated by reason; never "owed 0" alone.

Nothing here decides a pair (it is not in the plane's identity, ``plane._DECIDING``); nothing runs while the acts are off.
Ids, counts, shas and closed words only."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, text

from km.common import tension_levers
from km.graph.conflicts import plane
from km.graph.contract.fragments import hide_predicate

if TYPE_CHECKING:  # pragma: no cover
    from km.claims.contradict import _Claim
    from km.claims.strata import ContradictionHold
    from km.graph.conflicts.detect import Run

__all__ = [
    "COMPLETE",
    "CONTINUATION_PRIORITY",
    "PARTIAL",
    "STATES",
    "before_commit",
    "continuation",
    "not_checked",
    "overview",
    "rows",
    "write",
]

COMPLETE = "complete"
PARTIAL = "partial"
#: the two stored states (km.conflict_coverage.state; closed here, A-4)
STATES = (COMPLETE, PARTIAL)
#: km.jobs claims by priority then id: a chain job is queued at 5, a continuation after every chain job
CONTINUATION_PRIORITY = 7
#: a contradict job's payload key that makes it a continuation
CONTINUE_KEY = "continue"

_ROW_SQL = text(
    "SELECT entity_id, generation, state, raised, cursor, mask_held, not_checked FROM km.conflict_coverage"
    " WHERE entity_id = ANY(CAST(:e AS uuid[]))"
)
#: the subjects with a continuation job queued or running (one subject a continuation's payload)
_INFLIGHT_SQL = text(
    "SELECT DISTINCT x.e FROM km.jobs j CROSS JOIN LATERAL jsonb_array_elements_text(j.payload -> 'entity_ids') AS x(e)"
    " WHERE j.stage = 'contradict' AND j.status IN ('queued', 'running') AND j.payload ? 'continue'"
    " AND j.payload -> 'entity_ids' ?| CAST(:e AS text[])"
)
_UPSERT_SQL = text(
    "INSERT INTO km.conflict_coverage (entity_id, config_sha, generation, state, cap, cursor, raised, not_checked,"
    " mask_held, peaks, facts, run_id, updated_at) VALUES (CAST(:e AS uuid), :sha, :gen, :st, :cap,"
    " CAST(:cur AS jsonb), CAST(:raised AS uuid[]), CAST(:nc AS jsonb), :mh, CAST(:pk AS jsonb), :n, :run, now())"
    " ON CONFLICT (entity_id) DO UPDATE SET config_sha = EXCLUDED.config_sha, generation = EXCLUDED.generation,"
    " state = EXCLUDED.state, cap = EXCLUDED.cap, cursor = EXCLUDED.cursor, raised = EXCLUDED.raised,"
    " not_checked = EXCLUDED.not_checked, mask_held = EXCLUDED.mask_held, peaks = EXCLUDED.peaks,"
    " facts = EXCLUDED.facts, run_id = EXCLUDED.run_id, updated_at = now()"
)


# --- prepare: the facts a rule leaves out -------------------------------------------------------------------------------


def not_checked(
    conn: Connection,
    entity_ids: Sequence[uuid.UUID],
    claims: Sequence[_Claim],
    hold: ContradictionHold,
) -> dict[uuid.UUID, Counter]:
    """NOT CHECKED BY RULE, fact counts by reason, per subject: ``hold.<language>`` (INV.05f: facts the hold keeps out of
    the candidates), ``words`` (a value in words: never compared at the return, O-3). The dark-cell count is the
    commit's (:func:`write`): it needs the gates as the commit reads them."""
    out: dict[uuid.UUID, Counter] = {}
    if entity_ids:
        held = conn.execute(
            text(
                "SELECT c.entity_id, c.language, count(*) AS n FROM km.claims c"
                " JOIN km.attributes a ON a.attribute_id = c.attribute_id AND a.status = 'canonical'"
                " JOIN km.documents d ON d.doc_id = c.doc_id AND d.status IN ('active', 'degraded')"
                " WHERE c.entity_id = ANY(CAST(:eids AS uuid[])) AND c.superseded_by IS NULL AND NOT c.advisory"
                " AND c.source_type::text = ANY(CAST(:hold_kinds AS text[]))"
                " AND (c.language = ANY(CAST(:hold_langs AS text[]))"
                " OR (c.source_type::text || '/' || c.language) = ANY(CAST(:hold_cells AS text[])))"
                " GROUP BY 1, 2"
            ),
            {"eids": [str(e) for e in entity_ids], **hold.params()},
        )
        for r in held:
            out.setdefault(r.entity_id, Counter())[f"hold.{r.language}"] += int(r.n)
    for c in claims:
        if c.value_type == "text":
            out.setdefault(c.entity_id, Counter())["words"] += 1
    return out


# --- commit ---------------------------------------------------------------------------------------------------------------


def rows_of(conn: Connection, entity_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Any]:
    """The subjects' coverage rows (prepare reads them: a new generation starts where the last one stood, W-5)."""
    ids = sorted({str(e) for e in entity_ids})
    if not ids:
        return {}
    return {r.entity_id: r for r in conn.execute(_ROW_SQL, {"e": ids})}


def before_commit(conn: Connection, run: Run, *, skip: Iterable[uuid.UUID] = ()) -> set[uuid.UUID]:
    """Under the subjects' locks, BEFORE the plane's commit reads what it may retire. A continuation is ITS subject's only
    while the row is still the partial row of its generation AT THE CURSOR IT STARTED FROM (F1): a duplicate or overtaken
    continuation writes nothing for the subject (returned, counted). One whose walk this run finished completes the
    subject; its generation's union of raised rows is then this run's too, so nothing an earlier window raised is
    retired."""
    from km.graph.conflicts.detect import Cursor

    gone = set(skip)
    mine = [e for e in run.continuing if e not in gone]
    stale: set[uuid.UUID] = set()
    rows = rows_of(conn, mine)
    for e in mine:
        r = rows.get(e)
        if (
            r is None
            or r.state != PARTIAL
            or r.generation != run.continuing[e]
            or Cursor.of(r.cursor) != run.started.get(e)
        ):
            stale.add(e)
            run.counts["continuation.stale"] += 1
            continue
        if e not in run.next:
            if e not in run.partly_read:
                run.complete.add(e)
            run.raised.update(r.raised or ())
            run.counts["continuation.completed"] += 1
    return stale


def write(  # noqa: PLR0913 - the run and what the commit raised and read
    conn: Connection,
    run: Run,
    *,
    subjects: Iterable[uuid.UUID] = (),
    raised_by_subject: Mapping[uuid.UUID, set[uuid.UUID]],
    facts: Mapping[uuid.UUID, int],
    not_checked_by_subject: Mapping[uuid.UUID, Counter],
    gates: plane.Gates,
    dark_facts: Mapping[uuid.UUID, Counter],
    skip: Iterable[uuid.UUID] = (),
) -> int:
    """One row per subject the run compared, and ONE continuation job per partial subject and generation. Returns the
    number of continuation jobs inserted. A chain job that finds a subject already partial in the same generation leaves
    the row and its cursor to the continuation in flight (it adds what it raised to the union)."""
    from km.graph.conflicts.detect import CAP_PARTLY_READ, START, generation_of

    # every subject the run compared, and every subject of the job with no comparable fact left (``run.complete`` before
    # any slice: a subject whose facts are all held, hidden or gone is complete, with its not-checked counts; a holder
    # another document's job compares is not among them)
    wanted = set(run.slices) | ({uuid.UUID(str(e)) for e in subjects} & run.complete)
    ordered = sorted(wanted - set(skip), key=str)
    if not ordered:
        return 0
    standing = {r.entity_id: r for r in conn.execute(_ROW_SQL, {"e": [str(e) for e in ordered]})}
    inflight = {
        uuid.UUID(e)
        for e in conn.execute(_INFLIGHT_SQL, {"e": [str(e) for e in ordered]}).scalars()
    }
    queued = 0
    upserts: list[dict[str, Any]] = []
    for e in ordered:
        gen = run.generation.get(e) or generation_of(gates.config_sha, run.layouts.get(e))
        row = standing.get(e)
        same = row is not None and row.state == PARTIAL and row.generation == gen
        mine = set(raised_by_subject.get(e, set()))
        nxt = run.next.get(e)
        if nxt is None and e in run.partly_read:
            # F3 (b): a holder with facts in documents this job did not read is not complete: its entity-scoped
            # continuation reads them all (job_doc NULL) and finishes it
            nxt = (START, CAP_PARTLY_READ)
        if same and nxt is not None and e not in run.continuing and e in inflight:
            # a chain pass of a generation whose continuation is in flight: leave its cursor, add to its union (with
            # none in flight, a failed one, this pass takes the subject over from its own cursor)
            conn.execute(
                text(
                    "UPDATE km.conflict_coverage SET raised = ARRAY(SELECT DISTINCT unnest(raised ||"
                    " CAST(:r AS uuid[]))), updated_at = now() WHERE entity_id = CAST(:e AS uuid)"
                ),
                {"e": str(e), "r": sorted(str(t) for t in mine)},
            )
            continue
        prior = row if row is not None and same and e in run.continuing else None
        union = set((prior.raised or ()) if prior is not None else ()) | mine
        nc = Counter(not_checked_by_subject.get(e, Counter()))
        nc.update(dark_facts.get(e, Counter()))
        if prior is not None:
            # the generation's dark cells, every window's (a pair of two languages is seen only where it is walked)
            for k, v in (prior.not_checked or {}).items():
                if k.startswith("dark.") and k not in nc:
                    nc[k] = int(v)
        upserts.append(
            {
                "e": str(e),
                "sha": gates.config_sha,
                "gen": gen,
                "st": PARTIAL if nxt is not None else COMPLETE,
                "cap": None if nxt is None else nxt[1],
                "cur": None if nxt is None else json.dumps(nxt[0].record()),
                "raised": sorted(str(t) for t in union) if nxt is not None else [],
                "nc": json.dumps(dict(sorted(nc.items()))),
                # F3 (d): the generation's, every window of it summed
                "mh": int(run.mask_held.get(e, 0))
                + (int(prior.mask_held or 0) if prior is not None else 0),
                "pk": json.dumps(dict(sorted(run.peaks.get(e, {}).items()))),
                "n": int(facts.get(e, 0)),
                "run": run.run_id,
            }
        )
        if nxt is not None:
            queued += continuation(conn, e, gen, nxt[0].record(), run.run_id)
    if upserts:
        conn.execute(_UPSERT_SQL, upserts)  # L2: one round trip
    run.counts["continuation.queued"] += queued
    return queued


def continuation(
    conn: Connection, entity_id: uuid.UUID, generation: str, cursor: dict, run_id: str
) -> int:
    """Queue the subject's continuation job (C-2): one subject, its generation and cursor, below every chain job. The
    nonce carries the run that queued it: km.jobs dedupes on the payload whatever a job's status, so a generation that
    recurs (a lever rolled back, a hide undone) must still queue its step."""
    from km.orchestrator.core import enqueue

    step = hashlib.sha256(
        json.dumps([str(entity_id), generation, cursor, run_id], sort_keys=True).encode()
    ).hexdigest()[:24]
    payload = {
        "entity_ids": [str(entity_id)],
        CONTINUE_KEY: {"generation": generation, "cursor": cursor},
        "rerun": f"conflict-continue-{step}",
    }
    return int(bool(enqueue(conn, "contradict", payload=payload, priority=CONTINUATION_PRIORITY)))


def current(conn: Connection, cont: tuple[uuid.UUID, str, dict]) -> bool:
    """F4: does the subject's row still name this continuation (its partial row, of its generation, at its cursor)? One
    row read; no claim."""
    from km.graph.conflicts.detect import Cursor

    subject, generation, cursor = cont
    r = rows_of(conn, [subject]).get(subject)
    return (
        r is not None
        and r.state == PARTIAL
        and r.generation == generation
        and Cursor.of(r.cursor) is not None
        and Cursor.of(r.cursor) == Cursor.of(cursor)
    )


def continuing(payload: Mapping[str, Any]) -> tuple[uuid.UUID, str, dict] | None:
    """``(subject, generation, cursor record)`` of a continuation job's payload, or None."""
    rec = payload.get(CONTINUE_KEY)
    eids = payload.get("entity_ids")
    if not isinstance(rec, Mapping) or not isinstance(eids, list) or len(eids) != 1:
        return None
    try:
        e = uuid.UUID(str(eids[0]))
    except ValueError:
        return None
    gen, cur = rec.get("generation"), rec.get("cursor")
    if not isinstance(gen, str) or not isinstance(cur, Mapping):
        return None
    return e, gen, dict(cur)


# --- read ---------------------------------------------------------------------------------------------------------------

#: OWED: a subject with an eligible fact (the candidate predicate, the hold applied) and no row of this sha, or a fact
#: newer than its row, or (F3 (a)) a row whose facts left out by rule are no longer left out: it names a language the
#: hold no longer holds, or a cell whose ':act' gate is lit now (neither moves the sha, and neither fact is new).
_OWED_SQL = (
    "SELECT count(DISTINCT c.entity_id) FROM km.claims c"
    " JOIN km.attributes a ON a.attribute_id = c.attribute_id AND a.status = 'canonical'"
    " JOIN km.documents d ON d.doc_id = c.doc_id AND d.status IN ('active', 'degraded')"
    " LEFT JOIN km.conflict_coverage v ON v.entity_id = c.entity_id"
    " WHERE c.superseded_by IS NULL AND NOT c.advisory AND c.value_type <> 'text' AND c.cluster_id IS NOT NULL"
    f" AND {hide_predicate('c')}"
    " AND NOT (c.source_type::text = ANY(CAST(:hold_kinds AS text[]))"
    " AND (c.language = ANY(CAST(:hold_langs AS text[]))"
    " OR (c.source_type::text || '/' || c.language) = ANY(CAST(:hold_cells AS text[]))))"
    " AND (v.entity_id IS NULL OR v.config_sha <> :sha OR c.created_at > v.updated_at"
    " OR EXISTS (SELECT 1 FROM jsonb_object_keys(v.not_checked) k(k)"
    " WHERE (k.k LIKE 'hold.%' AND NOT (substr(k.k, 6) = ANY(CAST(:still_held AS text[]))))"
    " OR (k.k LIKE 'dark.%' AND substr(k.k, 6) = ANY(CAST(:lit AS text[])))))"
)
#: OWED by a change: a contradict job queued or running for the subject
_QUEUED_SQL = (
    "SELECT count(DISTINCT x.e) FROM km.jobs j CROSS JOIN LATERAL jsonb_array_elements_text("
    " CASE WHEN jsonb_typeof(j.payload -> 'entity_ids') = 'array' THEN j.payload -> 'entity_ids' ELSE '[]'::jsonb END)"
    " AS x(e) WHERE j.stage = 'contradict' AND j.status IN ('queued', 'running')"
)
#: F3 (c): a merged-away or removed subject counts nowhere, and one with no compared fact left is not counted complete
_LIVE = " JOIN km.entities e ON e.entity_id = v.entity_id AND e.merged_into IS NULL"
_STATES_SQL = text(
    "SELECT v.state, v.cap, count(*) AS n, sum(v.mask_held) AS mh FROM km.conflict_coverage v"
    + _LIVE
    + " WHERE v.config_sha = :sha AND (v.state <> 'complete' OR v.facts > 0) GROUP BY 1, 2"
)
_NOT_CHECKED_SQL = text(
    "SELECT k.key, sum(CAST(k.value AS bigint)) AS n FROM km.conflict_coverage v"
    + _LIVE
    + " CROSS JOIN LATERAL jsonb_each_text(v.not_checked) k WHERE v.config_sha = :sha GROUP BY 1 ORDER BY 1"
)
_PEAKS_SQL = text(
    "SELECT k.key, max(CAST(k.value AS bigint)) AS n FROM km.conflict_coverage v"
    " CROSS JOIN LATERAL jsonb_each_text(v.peaks) k WHERE v.config_sha = :sha GROUP BY 1"
)
#: the job caps' nearest reading over the newest detection runs (the contradict.run record carries both)
_JOB_PEAKS_SQL = text(
    "SELECT max(CAST(ref ->> 'entity_count_pre_truncation' AS bigint)) AS entities,"
    " max(CAST(ref ->> 'candidate_rows_pre_guard' AS bigint)) AS rows FROM (SELECT ref FROM km.audit_log"
    " WHERE action = 'contradict.run' ORDER BY id DESC LIMIT :n) r"
)
RECENT_RUNS = 200


def limits(toml: Any) -> dict[str, int]:
    """Each cap's value in force (km.toml; the same readers the stage uses)."""
    from km.claims import contradict as C
    from km.graph.conflicts import detect

    return {
        detect.CAP_CLASS: C._max_group(toml),
        detect.CAP_NEIGHBOURS: detect.neighbour_comparisons(toml),
        detect.CAP_PAIRS: C._max_group_pairs(toml),
        detect.CAP_ASK: detect.ask_pairs(toml),
        detect.CAP_ENTITIES: C._entity_set_limit(toml),
        "max_candidate_rows": C._max_candidate_rows(toml),
    }


def overview(conn: Connection, toml: Mapping[str, Any]) -> dict[str, Any]:
    """The four states, the not-checked reasons, the mask's held pairs and every cap with its partial subjects and its
    nearest reading. Reads only; one bounded statement each (``km status`` runs it under a statement timeout)."""
    from km.claims.strata import contradiction_hold

    gates = plane.read_gates(conn)
    sha = gates.config_sha
    hold = contradiction_hold(conn).params()
    still = sorted(
        {*hold["hold_langs"], *(c.split("/", 1)[1] for c in hold["hold_cells"] if "/" in c)}
    )
    lit = sorted({c for c, k in gates.lit if k == "act"})
    owed = int(
        conn.execute(
            text(_OWED_SQL), {"sha": sha, "still_held": still, "lit": lit, **hold}
        ).scalar_one()
    )
    queued = int(conn.execute(text(_QUEUED_SQL)).scalar_one())
    states: Counter = Counter()
    partial: Counter = Counter()
    held = 0
    for r in conn.execute(_STATES_SQL, {"sha": sha}):
        states[r.state] += int(r.n)
        held += int(r.mh or 0)
        if r.state == PARTIAL:
            partial[r.cap or "?"] += int(r.n)
    peaks = {r.key: int(r.n) for r in conn.execute(_PEAKS_SQL, {"sha": sha})}
    jobs = conn.execute(_JOB_PEAKS_SQL, {"n": RECENT_RUNS}).one()
    peaks["entity_set_limit"] = int(jobs.entities or 0)
    peaks["max_candidate_rows"] = int(jobs.rows or 0)
    caps = {
        cap: {"limit": limit, "partial": int(partial.get(cap, 0)), "nearest": peaks.get(cap, 0)}
        for cap, limit in limits(toml).items()
    }
    return {
        "config_sha": sha,
        "complete": int(states.get(COMPLETE, 0)),
        "partial": int(sum(partial.values())),
        "owed": owed,
        "owed_by_a_queued_job": queued,
        "not_checked": {
            **{r.key: int(r.n) for r in conn.execute(_NOT_CHECKED_SQL, {"sha": sha})},
            "personal_stores": f"not checked, by ruling ({tension_levers.PERSONAL_RULING})",
        },
        "held_by_the_show_mask": held,
        "caps": caps,
    }


def rows(conn: Connection, toml: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """``km status``'s two coverage rows (the conflict block, only while the acts are on): the reading, and the caps."""
    from km.graph.conflicts import sweep

    o = overview(conn, toml)
    owed, partial = o["owed"] + o["owed_by_a_queued_job"], o["partial"]
    newest = sweep.status(conn, toml, limit=1, reading=o)["sweeps"]
    swept = (
        f"; sweep {newest[0]['sweep']} {newest[0]['state']} ({newest[0]['jobs_left']} jobs left)"
        if newest
        else ""
    )
    # C-1 (OI-29's rule): owed or partial subjects older than one sweep visit are a NAMED degradation
    stale = bool(newest) and newest[0]["state"] == "stale"
    nc = ", ".join(f"{k} {v}" for k, v in o["not_checked"].items())
    caps = "; ".join(
        f"{cap} {c['limit']} (partial {c['partial']}, nearest {c['nearest']})"
        for cap, c in o["caps"].items()
    )
    return [
        (
            "WARN" if owed or partial else "OK",
            "conflict coverage",
            ("STALE after a sweep visit: " if stale else "")
            + f"complete {o['complete']}, partial {partial}, owed {o['owed']} (+{o['owed_by_a_queued_job']} queued);"
            f" not checked by rule: {nc}; held by the show mask {o['held_by_the_show_mask']}"
            + ("" if owed or partial else " — owed 0 AND partial 0")
            + swept,
        ),
        ("WARN" if partial else "OK", "conflict caps", caps),
    ]


def subjects_of(claims: Iterable[_Claim]) -> dict[uuid.UUID, int]:
    """The compared (structured) facts per subject."""
    out: Counter = Counter()
    for c in claims:
        if c.value_type != "text" and c.cluster_id is not None:
            out[c.entity_id] += 1
    return dict(out)
