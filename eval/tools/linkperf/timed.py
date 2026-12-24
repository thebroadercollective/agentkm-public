"""T-2, THE TIMED PROOF (DESIGN-LINKPERF r2.1 8 T-2, 5 Q-3; owner R-147-295 S1-1, S1-2). Two strata, each read on its own:
stratum 1 the documents not link-done at the 03:30Z dump (arm A production's own record of those jobs, every attempt;
arm B the candidate on a scratch copy restored from the dump); stratum 2 an html sample prepared on scratch copies (both
arms there). REPORT-ONLY: the ratio is a reading; "one fifth" is said reached or not; only link's own changes count toward
it (S1-2), an engine setting's gain is reported apart and labelled.

AN ARM'S RECORD (:func:`arm_record`): from first link start to last link commit (the usage rows' attempt ends: a job's
km.jobs.finished_at is its commit transaction's START), every attempt counted; per document its link worker-seconds and,
from the gateway ledger rows of those documents, engine-busy seconds and tokens by kind; fill = busy slot-seconds over
(cap x wall); the largest job's share of the wall (a job's rounds are serial, so wall can be bound by one job). By format
(the document's source type) and by language.

THE RATIO (:func:`ratio`): wall B / wall A, and engine work B / A where engine work is tokens BY KIND weighted by T-1's
measured costs (a share of raw tokens is never the rule; tokens by kind are always listed), with a 95 % interval by
resampling documents (engine work is a sum over documents; the wall is one figure and is shown with worker-seconds' interval).

THE SCRATCH COPY'S OWN ACTS (:func:`light_candidate`, :func:`requeue_running`) REFUSE every database that is not a scratch
copy (km.graph.link.run.fresh_refusals: the working store, every personal store and the switch copies are refused)."""

from __future__ import annotations

import random
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, text

from km.graph.link import cells as link_cells
from km.graph.link.run import fresh_refusals
from linkperf.common import Refused, database

#: A page-equivalent where a document has no page count: its chunk characters over the run's characters a real page
#: (PROFILE-LINKPERF r0, 262 paged documents of this run).
CHARS_PER_PAGE = 2774

_DOCS_SQL = text(
    "SELECT d.doc_id, d.source_type::text AS source_type, d.language, d.page_count,"
    " (SELECT COALESCE(sum(length(c.text)), 0) FROM km.chunks c WHERE c.doc_id = d.doc_id) AS chars"
    " FROM km.documents d WHERE d.doc_id = ANY(CAST(:docs AS uuid[]))"
)
_ATTEMPTS_SQL = text(
    "SELECT u.job_id, u.attempt, u.doc_id, u.started_at, u.finished_at, u.n_calls, u.tokens_in, u.tokens_out,"
    " u.job_outcome FROM km.job_llm_usage u JOIN km.jobs j USING (job_id)"
    " WHERE j.stage = 'link' AND u.doc_id = ANY(CAST(:docs AS uuid[]))"
)
_JOBS_SQL = text(
    "SELECT j.job_id, j.doc_id, j.status, j.attempts, j.started_at, j.finished_at FROM km.jobs j"
    " WHERE j.stage = 'link' AND j.doc_id = ANY(CAST(:docs AS uuid[]))"
)


@dataclass
class DocRecord:
    doc_id: str
    source_type: str
    language: str
    page_eq: float
    worker_s: float = 0.0
    attempts: int = 0
    first_start: datetime | None = None
    last_end: datetime | None = None
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    busy_s: float = 0.0
    done: bool = False


@dataclass
class ArmRecord:
    label: str
    docs: dict[str, DocRecord] = field(default_factory=dict)
    cap: int | None = None
    #: arm A: the dump's time. An attempt before it is WORK (its calls and worker-seconds count), never WALL: the wall
    #: from an earlier killed attempt would span hours production spent on other documents and flatter arm B
    wall_from: datetime | None = None
    #: whether any gateway row carried a cached-token count (today's ledger does not: design 1a owes the field)
    cached_recorded: bool = False

    @property
    def wall_s(self) -> float:
        starts = [d.first_start for d in self.docs.values() if d.first_start]
        ends = [d.last_end for d in self.docs.values() if d.last_end]
        if not starts or not ends:
            return 0.0
        start = min(starts) if self.wall_from is None else max(min(starts), self.wall_from)
        return max(0.0, (max(ends) - start).total_seconds())

    def summary(self) -> dict[str, Any]:
        wall = self.wall_s
        docs = list(self.docs.values())
        busy = sum(d.busy_s for d in docs)
        largest = max((d.worker_s for d in docs), default=0.0)
        out: dict[str, Any] = {
            "label": self.label,
            "documents": len(docs),
            "documents_done": sum(d.done for d in docs),
            "page_eq": round(sum(d.page_eq for d in docs), 1),
            "wall_s": round(wall, 1),
            "worker_s": round(sum(d.worker_s for d in docs), 1),
            "attempts": sum(d.attempts for d in docs),
            "largest_job_share_of_wall": None if not wall else largest / wall,
            "calls": sum(d.calls for d in docs),
            "tokens_by_kind": {
                "prompt": sum(d.prompt_tokens for d in docs),
                # NOT RECORDED is not zero: every prompt token is then priced as paid (design 1a owes the field)
                "prompt_cached": sum(d.cached_tokens for d in docs)
                if self.cached_recorded
                else None,
                "reply": sum(d.completion_tokens for d in docs),
            },
            "engine_busy_s": round(busy, 1),
            "fill": None if not (wall and self.cap) else busy / (self.cap * wall),
            "cap": self.cap,
            "wall_from": self.wall_from,
        }
        for key in ("source_type", "language"):
            by: dict[str, Counter[str]] = defaultdict(Counter)
            for d in docs:
                k = by[getattr(d, key)]
                k["documents"] += 1
                k["page_eq_x10"] += round(d.page_eq * 10)
                k["worker_s"] += round(d.worker_s)
                k["busy_s"] += round(d.busy_s)
                k["prompt_tokens"] += d.prompt_tokens
                k["reply_tokens"] += d.completion_tokens
            out[f"by_{key}"] = {
                g: {**dict(c), "page_eq": c["page_eq_x10"] / 10} for g, c in sorted(by.items())
            }
        return out


def arm_to_json(arm: ArmRecord) -> dict[str, Any]:
    """An arm's record as JSON (ids, kinds and figures; no text)."""
    return {
        "label": arm.label,
        "cap": arm.cap,
        "wall_from": arm.wall_from,
        "cached_recorded": arm.cached_recorded,
        "docs": [
            {**d.__dict__, "first_start": d.first_start, "last_end": d.last_end}
            for d in arm.docs.values()
        ],
    }


def arm_from_json(obj: Mapping[str, Any]) -> ArmRecord:
    wf = obj.get("wall_from")
    arm = ArmRecord(
        str(obj["label"]),
        cap=obj.get("cap"),
        wall_from=datetime.fromisoformat(str(wf)) if wf else None,
        cached_recorded=bool(obj.get("cached_recorded")),
    )
    for raw in obj["docs"]:
        d = DocRecord(**{**raw, "first_start": None, "last_end": None})
        for k in ("first_start", "last_end"):
            if raw.get(k):
                setattr(d, k, datetime.fromisoformat(str(raw[k])))
        arm.docs[d.doc_id] = d
    return arm


def arm_record(
    conn: Connection,
    doc_ids: Sequence[str],
    *,
    label: str,
    ledger: Iterable[Mapping[str, Any]] = (),
    cap: int | None = None,
    since: datetime | None = None,
    wall_from: datetime | None = None,
) -> ArmRecord:
    """One arm's record of these documents' link jobs on ``conn`` (production's store, or a scratch copy after its run).
    ``ledger``: the gateway rows (production's root for arm A, the arm's own run root for arm B); ``since``: only
    attempts that started at or after it (arm B on a copy restored from a dump that holds arm A's earlier attempts)."""
    arm = ArmRecord(label, cap=cap, wall_from=wall_from)
    docs = [str(d) for d in doc_ids]
    for r in conn.execute(_DOCS_SQL, {"docs": docs}):
        pe = float(r.page_count) if r.page_count else float(r.chars or 0) / CHARS_PER_PAGE
        arm.docs[str(r.doc_id)] = DocRecord(str(r.doc_id), r.source_type, r.language, pe)
    for r in conn.execute(_ATTEMPTS_SQL, {"docs": docs}):
        d = arm.docs.get(str(r.doc_id))
        if d is None or r.started_at is None or (since is not None and r.started_at < since):
            continue
        end = r.finished_at or r.started_at
        d.attempts += 1
        d.worker_s += (end - r.started_at).total_seconds()
        d.first_start = r.started_at if d.first_start is None else min(d.first_start, r.started_at)
        d.last_end = end if d.last_end is None else max(d.last_end, end)
        if r.job_outcome == "done":
            d.done = True
    for r in conn.execute(_JOBS_SQL, {"docs": docs}):
        d = arm.docs.get(str(r.doc_id))
        if d is not None and r.status == "done":
            d.done = True
    for rec in ledger:
        if rec.get("stage") != "link" or not rec.get("final", True):
            continue
        d = arm.docs.get(str(rec.get("doc_id") or ""))
        if d is None:
            continue
        if since is not None and float(rec.get("epoch") or 0) < since.timestamp():
            continue
        d.calls += 1
        d.prompt_tokens += int(rec.get("prompt_tokens") or 0)
        d.completion_tokens += int(rec.get("completion_tokens") or 0)
        if rec.get("cached_tokens") is not None:
            arm.cached_recorded = True
            d.cached_tokens += int(rec["cached_tokens"])
        d.busy_s += float(rec.get("busy_ms") or 0) / 1000
    return arm


def engine_work(d: DocRecord, weights: Mapping[str, float] | None) -> float:
    """Tokens by kind weighted by T-1's measured costs; with no weights, engine-busy seconds."""
    if not weights:
        return d.busy_s
    paid = d.prompt_tokens - d.cached_tokens
    return (
        weights.get("per_prompt_token_s", 0.0) * paid
        + weights.get("per_cached_token_s", weights.get("per_prompt_token_s", 0.0))
        * d.cached_tokens
        + weights.get("per_reply_token_s", 0.0) * d.completion_tokens
        + weights.get("per_call_s", 0.0) * d.calls
    )


def ratio(
    a: ArmRecord,
    b: ArmRecord,
    *,
    weights: Mapping[str, float] | None = None,
    goal: float = 0.20,
    resamples: int = 2000,
    seed: int = 7,
    by: str | None = None,
) -> dict[str, Any]:
    """B against A on the documents both arms hold; ``by`` ('source_type' or 'language') reads each group on its own."""
    common = sorted(set(a.docs) & set(b.docs))
    if by:
        groups: dict[str, list[str]] = defaultdict(list)
        for d in common:
            groups[getattr(a.docs[d], by)].append(d)
        return {
            g: ratio(
                _only(a, ids),
                _only(b, ids),
                weights=weights,
                goal=goal,
                resamples=resamples,
                seed=seed,
            )
            for g, ids in sorted(groups.items())
        }
    if not common:
        return {"documents": 0}
    rng = random.Random(seed)

    def boot(metric: Any) -> list[float] | None:
        vals = []
        for _ in range(resamples):
            pick = [rng.choice(common) for _ in common]
            den = sum(metric(a.docs[d]) for d in pick)
            if den > 0:
                vals.append(sum(metric(b.docs[d]) for d in pick) / den)
        if not vals:
            return None
        vals.sort()
        return [vals[int(0.025 * len(vals))], vals[int(0.975 * len(vals)) - 1]]

    def point(metric: Any) -> float | None:
        den = sum(metric(a.docs[d]) for d in common)
        return None if den <= 0 else sum(metric(b.docs[d]) for d in common) / den

    aa, bb = _only(a, common), _only(b, common)
    wall = None if not aa.wall_s else bb.wall_s / aa.wall_s
    work = point(lambda d: engine_work(d, weights))
    return {
        "documents": len(common),
        "wall_ratio": wall,
        "wall_goal_reached": None if wall is None else wall <= goal,
        "worker_s_ratio": point(lambda d: d.worker_s),
        "worker_s_ratio_95": boot(lambda d: d.worker_s),
        "engine_work_ratio": work,
        "engine_work_ratio_95": boot(lambda d: engine_work(d, weights)),
        "engine_work_basis": "T-1 weights" if weights else "engine-busy seconds",
        "cached_tokens_recorded": aa.cached_recorded and bb.cached_recorded,
        "less_work_goal_reached": None if work is None else work <= goal,
        "fill": {"A": aa.summary()["fill"], "B": bb.summary()["fill"]},
        "largest_job_share": {
            "A": aa.summary()["largest_job_share_of_wall"],
            "B": bb.summary()["largest_job_share_of_wall"],
        },
        "tokens_by_kind": {
            "A": aa.summary()["tokens_by_kind"],
            "B": bb.summary()["tokens_by_kind"],
        },
        "goal": goal,
    }


def _only(arm: ArmRecord, ids: Iterable[str]) -> ArmRecord:
    keep = set(ids)
    return ArmRecord(
        arm.label,
        {k: v for k, v in arm.docs.items() if k in keep},
        arm.cap,
        arm.wall_from,
        arm.cached_recorded,
    )


def aa_check(prod: ArmRecord, rerun: ArmRecord, *, tolerance: float) -> dict[str, Any]:
    """The A/A slice: today's code on the scratch copy reproduces production's tokens, wall and fill within a tolerance
    fixed beforehand (each figure's relative difference, named where it is beyond it)."""
    p, r = prod.summary(), rerun.summary()
    figures = {
        "wall_s": (p["wall_s"], r["wall_s"]),
        "prompt_tokens": (p["tokens_by_kind"]["prompt"], r["tokens_by_kind"]["prompt"]),
        "reply_tokens": (p["tokens_by_kind"]["reply"], r["tokens_by_kind"]["reply"]),
        "calls": (p["calls"], r["calls"]),
        "fill": (p["fill"], r["fill"]),
    }
    out: dict[str, Any] = {"tolerance": tolerance, "figures": {}}
    for k, (x, y) in figures.items():
        rel = None if not x or y is None else (y - x) / x
        out["figures"][k] = {"production": x, "rerun": y, "relative": rel}
        out["figures"][k]["beyond"] = rel is not None and abs(rel) > tolerance
    out["named"] = sorted(k for k, v in out["figures"].items() if v["beyond"])
    return out


# ------------------------------------------------------------------------------------------------------- the store


_MERGES_SQL = text(
    "SELECT a.id, a.ref ->> 'winner' AS winner, a.ref ->> 'loser' AS loser, d.cell FROM km.audit_log a"
    " LEFT JOIN km.link_decisions d ON d.merge_audit_id = a.id"
    " WHERE a.action = 'entity.merge' AND a.ts >= CAST(:since AS timestamptz)"
)
_ROOTS_SQL = text(
    "WITH RECURSIVE up AS (SELECT entity_id AS e, entity_id AS at FROM km.entities"
    " WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
    " UNION SELECT up.e, x.merged_into FROM up JOIN km.entities x ON x.entity_id = up.at"
    " WHERE x.merged_into IS NOT NULL)"
    " SELECT up.e, up.at FROM up JOIN km.entities y ON y.entity_id = up.at WHERE y.merged_into IS NULL"
)
_DIFFERENT_SQL = text(
    "SELECT 1 FROM km.link_decisions WHERE verdict = 'different' AND evidence_lost_at IS NULL"
    " AND ((entity_a = :x AND entity_b = :y) OR (entity_a = :y AND entity_b = :x)) LIMIT 1"
)


def _merges(conn: Connection, since: str) -> list[Any]:
    return list(conn.execute(_MERGES_SQL, {"since": since}))


def _wholes(conn: Connection, ids: set[str]) -> dict[str, str]:
    return {str(r.e): str(r.at) for r in conn.execute(_ROOTS_SQL, {"ids": sorted(ids)})}


def _together(roots: Mapping[str, str]) -> set[frozenset[str]]:
    by: dict[str, list[str]] = defaultdict(list)
    for e, r in roots.items():
        by[r].append(e)
    out: set[frozenset[str]] = set()
    for g in by.values():
        g = sorted(g)
        out |= {frozenset((x, y)) for i, x in enumerate(g) for y in g[i + 1 :]}
    return out


def diff_wholes(
    roots_a: Mapping[str, str], roots_b: Mapping[str, str]
) -> tuple[list[frozenset[str]], list[frozenset[str]]]:
    """(pairs of rows together in B and apart in A, pairs together in A and apart in B), from each row's whole."""
    ta, tb = _together(roots_a), _together(roots_b)
    return sorted(tb - ta, key=sorted), sorted(ta - tb, key=sorted)


def store_diff(a: Connection, b: Connection, *, since: str) -> dict[str, Any]:
    """Arm B's wholes against arm A's, BY CODE (Q-3): the rows either arm merged since ``since`` (both copies hold the
    same ids, restored from one dump); every pair together in one store and apart in the other is listed by cell, and a
    pair gained in B between rows A holds a machine DIFFERENT between is flagged (R2's list; stage 2's pruning reads it)."""
    ma, mb = _merges(a, since), _merges(b, since)
    ids = {str(x) for m in (*ma, *mb) for x in (m.winner, m.loser) if x}
    cell_of: dict[str, str] = {}
    for m in (*ma, *mb):
        for x in (m.winner, m.loser):
            if x and m.cell:
                cell_of.setdefault(str(x), str(m.cell))
    gained, lost = diff_wholes(_wholes(a, ids), _wholes(b, ids))

    def rows(pairs: list[frozenset[str]], flag: bool) -> list[dict[str, Any]]:
        out = []
        for p in pairs:
            x, y = sorted(p)
            row: dict[str, Any] = {"a": x, "b": y, "cell": cell_of.get(x) or cell_of.get(y)}
            if flag:
                row["a_holds_different"] = (
                    a.execute(_DIFFERENT_SQL, {"x": uuid.UUID(x), "y": uuid.UUID(y)}).first()
                    is not None
                )
            out.append(row)
        return out

    g, lo = rows(gained, True), rows(lost, False)
    by_cell: dict[str, Counter[str]] = defaultdict(Counter)
    for r in g:
        by_cell[str(r["cell"])]["gained"] += 1
    for r in lo:
        by_cell[str(r["cell"])]["lost"] += 1
    return {
        "merges": {"A": len(ma), "B": len(mb)},
        "rows": len(ids),
        "gained": g,
        "lost": lo,
        "by_cell": {k: dict(v) for k, v in sorted(by_cell.items())},
        "gained_against_a_different": sum(1 for r in g if r.get("a_holds_different")),
    }


# --------------------------------------------------------------------------------------------- the html preparation


_LIVE_DECISIONS_SQL = text(
    "SELECT count(*) FROM km.link_decisions WHERE evidence_lost_at IS NULL AND mode <> 'person'"
    " AND decided_at >= CAST(:t0 AS timestamptz) AND decided_at <= CAST(:t1 AS timestamptz)"
    " AND (entity_a = ANY(CAST(:ids AS uuid[])) OR entity_b = ANY(CAST(:ids AS uuid[])))"
)
_LIVE_VETO_RECORDS_SQL = text(
    "SELECT count(*) FROM km.entity_distinct s WHERE s.evidence_lost_at IS NULL AND s.source IN ('decision', 'veto')"
    " AND s.recorded_at >= CAST(:t0 AS timestamptz) AND s.recorded_at <= CAST(:t1 AS timestamptz)"
    " AND EXISTS (SELECT 1 FROM km.link_decisions d WHERE d.decision_id = s.decision_id"
    " AND (d.entity_a = ANY(CAST(:ids AS uuid[])) OR d.entity_b = ANY(CAST(:ids AS uuid[]))))"
)


def html_zero_counts(
    conn: Connection, *, entity_ids: Sequence[str], t0: str, t1: str
) -> dict[str, Any]:
    """THE NAMED STEP the html preparation must pass before any time is read: no live machine decision and no name-veto
    record written at the sample's first linking (``t0``..``t1``, about the sample's rows as the source store had them)
    remains on the prepared copy. Zero BY COUNT; anything else and html stays unproven (said to the owner)."""
    p = {"ids": list(entity_ids), "t0": t0, "t1": t1}
    decisions = int(conn.execute(_LIVE_DECISIONS_SQL, p).scalar_one())
    records = int(conn.execute(_LIVE_VETO_RECORDS_SQL, p).scalar_one())
    return {
        "live_decisions": decisions,
        "live_veto_records": records,
        "zero": decisions == records == 0,
    }


def pair_mix(
    sample: Mapping[str, int], window: Mapping[str, int], *, bound: float
) -> dict[str, Any]:
    """The sample's pairs by cell x class against the strict window's, as shares; every class whose share moved by more
    than ``bound`` (fixed beforehand) is named."""
    ts, tw = sum(sample.values()) or 1, sum(window.values()) or 1
    rows = {}
    for k in sorted(set(sample) | set(window)):
        s, w = sample.get(k, 0) / ts, window.get(k, 0) / tw
        rows[k] = {"sample": s, "window": w, "beyond": abs(s - w) > bound}
    return {"bound": bound, "classes": rows, "named": [k for k, v in rows.items() if v["beyond"]]}


# ---------------------------------------------------------------------------------------- the scratch copy's own acts


#: The copies arm B's two acts may write (EXPLICIT, beside the driver's own refusals): a clone the reviewed clone runline
#: makes (scripts/store-p/p3-restore.sh names only ^km_clone_p3...; the kept 03:30Z clone km_clone_p3linkperf is arm B),
#: a scratch copy, and a LANE's own test database (km_test_<lane>: this tool's tests). Never km, a personal store, km_e2e,
#: the shared gate database km_test, a gate shard, or a switch copy.
_SCRATCH_RE = re.compile(r"^(km_clone_p3[a-z0-9_]+|km_scratch_[a-z0-9_]+|km_test_[a-z0-9_]+)$")


def _scratch(conn: Connection) -> str:
    name = database(conn)
    refused = list(fresh_refusals(name))
    if not _SCRATCH_RE.match(name) or "__" in name:
        refused.append("linkperf.not_an_arm_b_copy")
    if refused:
        raise Refused(f"{name!r} is not a copy arm B may write: {', '.join(refused)}")
    return name


def light_candidate(
    conn: Connection,
    cells: Sequence[str],
    *,
    scoring_sha: str,
    engine_root: str,
    d_row: str,
    reason: str,
    actor: str = "controller",
) -> dict[str, int]:
    """Arm B's gate rows: the candidate's sha lit on the scratch copy's cells (basis 'test_switch'), else arm B merges
    nothing and looks fast for the wrong reason. Refused on any database that is not a scratch copy."""
    _scratch(conn)
    out = {}
    for cell in cells:
        if cell not in link_cells.TEST_SWITCH_CELLS:
            raise Refused(f"cell {cell!r} is lit only by its own certificate (no test switch)")
        out[cell] = link_cells.light(
            conn,
            cell,
            basis="test_switch",
            scoring_sha=scoring_sha,
            engine_root=engine_root,
            reading_ids=("LINKPERF-T2",),
            d_row=d_row,
            actor=actor,
            reason=reason,
        )
    return out


def requeue_running(conn: Connection, *, max_attempts: int = 8) -> int:
    """Arm B's start: the link jobs that were running at the dump go back to the queue (the orchestrator's own reaper,
    km.orchestrator.core.requeue_stale, with no grace). Refused on any database that is not a scratch copy."""
    from km.orchestrator.core import requeue_stale

    _scratch(conn)
    return requeue_stale(conn, "link", 0, max_attempts)
