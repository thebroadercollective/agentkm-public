"""OI-364 W8-2 — the ``(arm_weight_fts × FTS candidate depth)`` A/B. READ-ONLY, REPORT-ONLY.

Pre-registration: ``eval/packs/retrieval-silver/PREREG-oi364-w8.md``, committed ALONE before this
tool ran. The run records that commit's hash and committer date and REFUSES unless its own
``started_utc`` is strictly later (refusal 2; the E6 ``registered_utc`` pattern).

**Every number here is report-only** (charter decision 1 / D-IMPL-278 decision 1): no bar, no
PASS/FAIL, no ``km.strata_gates`` row. The one output with consequence is the RECOMMENDATION
paragraph put to the owner as act 9; adopting a cell is the owner's act and then an ordinary fix
(D-IMPL-191), never a re-pin by this tool.

What varies across the grid is the LEXICAL arm and its RRF weight, and nothing else: the two
dense arms are retrieved ONCE per query and reused byte-for-byte in all ten cells. Arm A is
``km.retrieval.hybrid.build_fts_sql`` imported verbatim; arm B is the PINNED relaxation
``oi341_fts_ab.arm_b_sql`` / ``relax_tsquery`` (negated operands stripped, ``&`` → ``|``), with
the grid's depth applied as the statement's own ``LIMIT``. Fusion is the imported
``km.retrieval.fuse.rrf_fuse`` at the cell's ``arm_weight_fts`` and the stack's ``rrf_k``, read
**BEFORE rerank** (PREREG-oi341 rule 6 — an arm-level number may never carry this verdict).

Nothing under ``src/km/`` is changed or written to. All reads are on a NON-``km`` clone, bounded
per OI-201 (read-only txn, ``statement_timeout``, ``work_mem``, ``LIMIT``). Query embeddings are
fanned out to the dispatcher's per-engine width (OI-390: never a serial loop over 1,086 queries)
and are cache-busted (OI-57).

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/oi364_w8_ab.py \\
        --dsn "${KM_DATABASE_URL%/km}/km_surge" \\
        --out-dir eval/reports/session-85/oi364

Exit codes: 0 ok · 3 no DSN / plane · 5 a pre-registered refusal (§8 of the PREREG).
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oi341_fts_ab import arm_b_sql, relax_tsquery  # noqa: E402
from oi341_pool_build import (  # noqa: E402
    _engine,
    _marker_guard,
    dense_arm,
    no_cache_llm,
    pool_predicate,
    substrate_fingerprint,
)

__all__ = [
    "EXPECTED_NEGATED_SURGE_IDS",
    "GRID_DEPTHS",
    "GRID_WEIGHTS",
    "POOLED_CELLS",
    "REF_CELL",
    "Cell",
    "PreregRefusal",
    "apply_rule",
    "assert_dsn",
    "assert_label_sha",
    "assert_prereg_precedence",
    "cell_name",
    "choose",
    "doc_reading",
    "fuse",
    "grid_cells",
    "negated_ids",
    "precision_at_k",
    "prereg_commit",
    "recall_at_k",
    "recall_ceiling",
    "span_reading",
    "unjudged_at_k",
]

# --------------------------------------------------------------------------- pre-registration

#: PREREG §2, closed.
GRID_WEIGHTS: tuple[float, ...] = (0.25, 0.5, 1.0)
GRID_DEPTHS: tuple[int, ...] = (20, 50, 100)
REF_CELL = "arm_a"
#: The two cells whose fused top-10 WAS pooled in session 81 — the unjudged calibration points.
POOLED_CELLS = ("arm_a", "b_w1.0_d100")

#: PREREG §6 tolerances. Differences are rounded before comparison: ``0.776 - 0.756`` is
#: ``0.019999999999999907`` in IEEE 754 and a reading must not flip on that.
UNJUDGED_TOLERANCE = 0.05
RECALL_DROP_TOLERANCE = 0.02
PRECISION_DROP_TOLERANCE = 0.05
_DECIMALS = 12

#: PREREG §4(a)/(b): the pack is read at fused top-10, the surge set at fused top-12.
#:
#: ⚠ **ERRATA (post-run, Fable MAJOR-1; PREREG §11 by citation).** §4(b) justifies the 12-cut as
#: "the pool the composer can ever see". That is WRONG about this stack: ``hybrid.run_point_path``
#: sends fused top-``retrieval.fused_top_k`` (50) to the reranker and only THEN applies
#: ``rerank_keep_top`` (12) / ``tau``, so a chunk at fused rank 13–50 reaches an answer whenever
#: the reranker lifts it. The 12-cut is therefore the **RRF HEAD** reading (position in the fused
#: order, before rerank); the **pre-rerank reachability ceiling** is the same reading at
#: ``fused_top_k``, added here as a second LABELLED column and resolved from config at run time.
#: Neither carries a condition (both are report-only, charter decision 1).
PACK_K = 10
SURGE_K = 12
#: The config key the reach cut is read from (never hard-coded: the stack's own pin decides).
REACH_K_KEY = "retrieval.fused_top_k"

#: PREREG §4(c), VERBATIM. en / ru / de / es negation tokens + the ``-"phrase"`` websearch
#: exclusion syntax. Applied NFC-normalised and case-insensitively.
NEGATION_PATTERN = (
    r"(?<![\w-])(?:not|never|without|no|non|neither|nor)(?![\w-])"
    r"|(?<![\w-])(?:не|нет|без|ни)(?![\w-])"
    r"|(?<![\w-])(?:nicht|kein[a-zäöüß]*|ohne)(?![\w-])"
    r"|(?<![\w-])(?:no|sin|ni|nunca|tampoco)(?![\w-])"
    r"|\B-\""
)
NEGATION_RE = re.compile(NEGATION_PATTERN, re.IGNORECASE | re.UNICODE)

#: PREREG §4(c): the tool refuses if the regex no longer re-derives exactly these.
EXPECTED_NEGATED_SURGE_IDS: tuple[str, ...] = (
    "surge-0091",
    "surge-0144",
    "surge-0279",
    "surge-0322",
    "surge-0398",
    "surge-0406",
    "surge-0590",
    "surge-0752",
    "surge-0790",
    "surge-0875",
    "surge-0935",
)

PREREG_PATH = Path("eval/packs/retrieval-silver/PREREG-oi364-w8.md")


class PreregRefusal(RuntimeError):
    """A pre-registered refusal fired (PREREG §8). Exit 5, nothing measured."""


@dataclass(frozen=True)
class Cell:
    """One grid cell. ``weight``/``depth`` are ``None`` on the reference cell: it carries the
    STACK's own pins (``retrieval.arm_weight_fts`` / ``retrieval.fts_top_k``), read at run time,
    so "today" can never drift from what the config says today."""

    name: str
    arm: str  # "a" (AND, today) | "b" (the pinned OR relaxation)
    weight: float | None
    depth: int | None


def cell_name(weight: float, depth: int) -> str:
    """``b_w0.25_d20`` — the PREREG's spelling (``str(float)``, so 1.0 stays ``1.0``)."""
    return f"b_w{weight}_d{depth}"


def grid_cells() -> list[Cell]:
    """The reference cell first, then the 3×3 in (weight, depth) order."""
    cells = [Cell(REF_CELL, "a", None, None)]
    cells += [Cell(cell_name(w, d), "b", w, d) for w in GRID_WEIGHTS for d in GRID_DEPTHS]
    return cells


# --------------------------------------------------------------------------- refusals


def assert_dsn(dsn: str) -> None:
    """Refusal 1: never production ``km``."""
    name = dsn.rsplit("/", 1)[-1].split("?")[0]
    if name == "km":
        raise PreregRefusal(
            "refusing a DSN naming database `km`: this sweep reads a clone (km_surge) only"
        )


def prereg_commit(path: Path) -> dict[str, str]:
    """``(commit, committer_date)`` of the LAST commit touching the PREREG — read from git."""
    repo = Path(__file__).resolve().parents[2]
    out = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "log", "-1", "--format=%H%x09%cI", "--", str(path)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    line = (out.stdout or "").strip()
    if not line or "\t" not in line:
        raise PreregRefusal(
            f"the pre-registration {path} carries no commit — it must be committed ALONE "
            "before the sweep runs (PREREG §8 refusal 2)"
        )
    commit, date = line.split("\t", 1)
    return {"commit": commit, "committer_date": date, "path": str(path)}


def assert_prereg_precedence(commit_date: str, started_utc: str) -> None:
    """Refusal 2: the run must START strictly after the pre-registration was committed."""
    if datetime.fromisoformat(started_utc) <= datetime.fromisoformat(commit_date):
        raise PreregRefusal(
            f"the run started {started_utc}, at or before the pre-registration's commit "
            f"{commit_date}: a sweep may not precede its own pre-registration"
        )


def assert_label_sha(labels: Path, sha_file: Path) -> str:
    """Refusal 5: the frozen silver labels must hash to their committed sha256."""
    got = hashlib.sha256(labels.read_bytes()).hexdigest()
    want = sha_file.read_text(encoding="utf-8").split()[0]
    if got != want:
        raise PreregRefusal(f"{labels} hashes {got}, the committed sha256 is {want}")
    return got


# --------------------------------------------------------------------------- pure scorers


def negated_ids(rows: list[dict[str, Any]], *, id_key: str, text_key: str) -> list[str]:
    """The ids whose text carries a negation token (PREREG §4(c)), in file order."""
    out: list[str] = []
    for row in rows:
        value = row.get(text_key)
        if not isinstance(value, str):
            continue
        if NEGATION_RE.search(unicodedata.normalize("NFC", value)):
            out.append(str(row[id_key]))
    return out


def recall_at_k(ranked: list[str], relevant: set[str], k: int) -> float | None:
    """Pooled recall@k. ``None`` when the query has no relevant judgment (excluded, not zero)."""
    if not relevant:
        return None
    return len(set(ranked[:k]) & relevant) / len(relevant)


def precision_at_k(ranked: list[str], relevant: set[str], k: int) -> float | None:
    """Precision@k with the CONSTANT denominator ``k`` (session 81's scorer).

    A short candidate list is a real precision cost of that cell; dividing by the realised length
    would hand the zero-candidate arm the better number — the artefact OI-364 filed.
    """
    if not relevant:
        return None
    return len(set(ranked[:k]) & relevant) / k


def unjudged_at_k(ranked: list[str], judged: set[str], k: int) -> float | None:
    """The fraction of the realised top-k carrying NO silver label (MAJOR-7's disclosure).

    ⚠ The denominator is the REALISED length, not ``k``: an empty rank slot is not an unjudged
    candidate, and inflating the denominator would understate exactly the bias this reports.
    """
    head = ranked[:k]
    if not head:
        return None
    return len([c for c in head if c not in judged]) / len(head)


def recall_ceiling(
    rows: list[dict[str, Any]], relevant: dict[str, set[str]], *, k: int
) -> float | None:
    """Construct validity (c): the recall the UNION of all cells' top-k reaches on this pool."""
    values: list[float] = []
    for row in rows:
        rel = relevant.get(str(row["qid"]), set())
        if not rel:
            continue
        union: set[str] = set()
        for ranked in row["fused"].values():
            union |= set(ranked[:k])
        values.append(len(union & rel) / len(rel))
    return sum(values) / len(values) if values else None


def paired_se(
    rows: list[dict[str, Any]], cell: str, ref: str, *, metric: str = "recall"
) -> float | None:
    """Fable MAJOR-2: the PAIRED standard error, COMPUTED from this run's own per-query rows.

    ``sd(metric_ref - metric_cell) / sqrt(n)`` over the queries where BOTH cells are scored — the
    quantity a per-``pair`` breach must be read against. The previous text cited "≈ 0.06 (session
    81 §1.4)"; no session-81 record carries such a figure, and the construct-validity rule (c)
    requires the number be computed from the frozen logs, never assumed.
    """
    import math

    diffs: list[float] = []
    for row in rows:
        m = row.get("metrics") or {}
        a, b = (m.get(ref) or {}).get(metric), (m.get(cell) or {}).get(metric)
        if a is None or b is None:
            continue
        diffs.append(float(a) - float(b))
    n = len(diffs)
    if n < 2:
        return None
    mean = sum(diffs) / n
    var = sum((d - mean) ** 2 for d in diffs) / (n - 1)
    return math.sqrt(var) / math.sqrt(n)


def precision_ceiling(rows: list[dict[str, Any]], *, k: int) -> float | None:
    """PREREG §7 precision (c), now COMPUTED (Fable MINOR-1(b)): ``mean(min(1, n_relevant/k))``.

    The highest precision@k any ranking could reach on this pool: a query with 3 judged relevants
    cannot exceed 0.3 at k = 10, so a precision column is read against this, never against 1.0.
    Queries with no relevant are not scored at all and are excluded here too.
    """
    vals = [min(1.0, float(r["n_relevant"]) / k) for r in rows if r.get("n_relevant")]
    return sum(vals) / len(vals) if vals else None


def fuse(
    dense_text: list[str],
    dense_visual: list[str],
    fts: list[str],
    *,
    rrf_k: int,
    weight_fts: float,
    weight_text: float = 1.0,
    weight_visual: float = 1.0,
    depth: int,
) -> list[str]:
    """``km.retrieval.fuse.rrf_fuse`` (imported, deterministic), truncated to ``depth``."""
    from uuid import NAMESPACE_URL, UUID, uuid5

    from km.retrieval.fuse import rrf_fuse
    from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS, ArmCandidate

    mapping: dict[Any, str] = {}

    def _uuid(cid: str) -> Any:
        try:
            key = UUID(cid)
        except ValueError:  # the unit tests use plain labels
            key = uuid5(NAMESPACE_URL, cid)
        mapping[key] = cid
        return key

    def _arm(ids: list[str]) -> list[ArmCandidate]:
        return [
            ArmCandidate(chunk_id=_uuid(cid), score=0.0, rank=i + 1) for i, cid in enumerate(ids)
        ]

    fused = rrf_fuse(
        {
            ARM_DENSE_TEXT: _arm(dense_text),
            ARM_DENSE_VISUAL: _arm(dense_visual),
            ARM_FTS: _arm(fts),
        },
        k=rrf_k,
        weights={
            ARM_DENSE_TEXT: weight_text,
            ARM_DENSE_VISUAL: weight_visual,
            ARM_FTS: weight_fts,
        },
    )
    return [mapping[f.chunk_id] for f in fused[:depth]]


# --------------------------------------------------------------------------- surge readings


def _overlaps(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def doc_reading(evidence: list[dict[str, Any]], chunks: list[dict[str, Any]]) -> dict[str, Any]:
    """Is each evidence DOCUMENT present among the fused chunks' documents?

    The pack's measured byte-identical twins (``alternate_doc_sha256``, E10 finding 3) credit at
    DOCUMENT level, mirroring ``citecheck``'s twin rule, and the credit is sub-counted so it is
    never invisible. ``None`` on an item with no evidence (the 150 unanswerable) — excluded,
    never scored zero.
    """
    if not evidence:
        return {"any": None, "all": None, "twin_credit": False, "n_evidence": 0, "n_hit": 0}
    shas = {str(c["doc_sha256"]) for c in chunks if c.get("doc_sha256")}
    hits = 0
    twin = False
    for ev in evidence:
        if str(ev["doc_sha256"]) in shas:
            hits += 1
            continue
        alts = {str(s) for s in (ev.get("alternate_doc_sha256") or [])}
        if alts & shas:
            hits += 1
            twin = True
    return {
        "any": hits > 0,
        "all": hits == len(evidence),
        "twin_credit": twin,
        "n_evidence": len(evidence),
        "n_hit": hits,
    }


def span_reading(evidence: list[dict[str, Any]], chunks: list[dict[str, Any]]) -> dict[str, Any]:
    """Does a fused chunk OVERLAP an authored evidence span, in the evidence document?

    ⚠ Twin credit is deliberately NOT extended here (PREREG §4(b)): the authored offsets index
    the evidence document, so a twin's span reading would be measured in the wrong frame. A
    ``frame = "chunk"`` (visual) evidence row reads ``chunk_id`` membership instead.
    """
    if not evidence:
        return {"any": None, "all": None, "n_evidence": 0, "n_hit": 0}
    ids = {str(c["chunk_id"]) for c in chunks}
    hits = 0
    for ev in evidence:
        if ev.get("frame") == "chunk":
            if ev.get("chunk_id") and str(ev["chunk_id"]) in ids:
                hits += 1
            continue
        sha = str(ev["doc_sha256"])
        start, end = int(ev["char_start"]), int(ev["char_end"])
        for c in chunks:
            if str(c.get("doc_sha256")) != sha:
                continue
            if c.get("char_start") is None or c.get("char_end") is None:
                continue
            if _overlaps(int(c["char_start"]), int(c["char_end"]), start, end):
                hits += 1
                break
    return {
        "any": hits > 0,
        "all": hits == len(evidence),
        "n_evidence": len(evidence),
        "n_hit": hits,
    }


# --------------------------------------------------------------------------- the rule


def _within(drop: float | None, tolerance: float) -> bool:
    return drop is not None and round(drop, _DECIMALS) <= tolerance


def _drop(ref: float | None, cell: float | None) -> float | None:
    if ref is None or cell is None:
        return None
    return round(ref - cell, _DECIMALS)


def apply_rule(
    cell: dict[str, Any], ref: dict[str, Any], *, pooled_unjudged_max: float | None
) -> dict[str, Any]:
    """PREREG §6 conditions (0), (i), (ii) overall AND per pair, (iii). A RECOMMENDATION only."""
    unjudged_excess = _drop(cell.get("unjudged_at_10"), pooled_unjudged_max)
    cond0 = _within(unjudged_excess, UNJUDGED_TOLERANCE) if unjudged_excess is not None else False
    zc_cell, zc_ref = cell.get("zero_candidate_rate"), ref.get("zero_candidate_rate")
    cond_i = zc_cell is not None and zc_ref is not None and zc_cell < zc_ref
    recall_drop = _drop(ref.get("recall_at_10"), cell.get("recall_at_10"))
    cond_ii_overall = _within(recall_drop, RECALL_DROP_TOLERANCE)
    pair_drops: dict[str, float] = {}
    for pair, ref_agg in (ref.get("by_pair") or {}).items():
        cell_agg = (cell.get("by_pair") or {}).get(pair)
        if not cell_agg:
            continue
        d = _drop(ref_agg.get("recall_at_10"), cell_agg.get("recall_at_10"))
        if d is not None:
            pair_drops[pair] = d
    cond_ii_pair = bool(pair_drops) and all(
        _within(d, RECALL_DROP_TOLERANCE) for d in pair_drops.values()
    )
    prec_drop = _drop(ref.get("precision_at_10"), cell.get("precision_at_10"))
    cond_iii = _within(prec_drop, PRECISION_DROP_TOLERANCE)
    return {
        "condition_0_unjudged": cond0,
        "condition_0_excess_over_pooled_cells": unjudged_excess,
        "condition_i_zero_candidate_lower": cond_i,
        "condition_i_values": {"cell": zc_cell, "arm_a": zc_ref},
        "condition_ii_recall_overall": cond_ii_overall,
        "condition_ii_recall_drop_overall": recall_drop,
        "condition_ii_recall_by_pair": cond_ii_pair,
        "condition_ii_pair_drops": pair_drops,
        "condition_iii_precision": cond_iii,
        "condition_iii_precision_drop": prec_drop,
        "recommended": bool(cond0 and cond_i and cond_ii_overall and cond_ii_pair and cond_iii),
    }


def _depth_of(name: str) -> int:
    m = re.search(r"_d(\d+)$", name)
    return int(m.group(1)) if m else 10**6


def _or_last(value: Any) -> float:
    """Fable NOTE-2: a ``None`` aggregate (an empty row set) sorts LAST, never raises.

    ⚠ ``float(v or 1.0)`` would map a genuine 0.0 to 1.0 — the exact rate every arm-B cell reads.
    """
    return 1.0 if value is None else float(value)


def choose(rules: dict[str, dict[str, Any]], summary: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """PREREG §6: the qualifying cell with the lowest zero-candidate rate, then the higher
    recall, then the cheaper (shallower) statement. No qualifier ⇒ NO-ADOPT."""
    qualifying = [name for name, r in rules.items() if r.get("recommended")]
    if not qualifying:
        return {"verdict": "NO-ADOPT", "cell": None, "qualifying_cells": []}
    ranked = sorted(
        qualifying,
        key=lambda n: (
            # Fable NOTE-2: an empty row set aggregates to None; None must not meet a float
            # in the sort key. A missing rate sorts LAST (1.0), never first.
            _or_last(summary.get(n, {}).get("zero_candidate_rate")),
            -(summary.get(n, {}).get("recall_at_10") or 0.0),
            _depth_of(n),
        ),
    )
    return {"verdict": "ADOPT", "cell": ranked[0], "qualifying_cells": ranked}


# --------------------------------------------------------------------------- aggregation


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _rate(flags: list[bool]) -> float | None:
    return len([f for f in flags if f]) / len(flags) if flags else None


def _pack_agg(rows: list[dict[str, Any]], cell: str) -> dict[str, Any]:
    scored = [r for r in rows if r["n_relevant"] > 0]
    return {
        "n": len(rows),
        "n_scored": len(scored),
        "zero_candidate_rate": _rate([r["lexical"][cell] == 0 for r in rows]),
        "lexical_candidates_mean": _mean([float(r["lexical"][cell]) for r in rows]),
        "recall_at_10": _mean([r["metrics"][cell]["recall"] for r in scored]),
        "precision_at_10": _mean([r["metrics"][cell]["precision"] for r in scored]),
        "unjudged_at_10": _mean(
            [
                r["metrics"][cell]["unjudged"]
                for r in rows
                if r["metrics"][cell]["unjudged"] is not None
            ]
        ),
        "precision_ceiling_at_10": precision_ceiling(scored, k=10),
        "n_queries_with_an_unjudged_candidate": len(
            [r for r in rows if (r["metrics"][cell]["unjudged"] or 0.0) > 0.0]
        ),
        # Fable MINOR-1(a): the PREREG §5 column is CONDITIONED — queries whose recall differs
        # from the reference cell AND whose top-10 carries an unjudged candidate. The
        # unconditioned count above is kept beside it, named for what it is.
        "n_queries_differing_from_ref_with_an_unjudged_candidate": len(
            [
                r
                for r in rows
                if (r["metrics"][cell]["unjudged"] or 0.0) > 0.0
                and cell != REF_CELL
                and (r["metrics"].get(REF_CELL) or {}).get("recall") != r["metrics"][cell]["recall"]
            ]
        ),
        "paired_se_vs_ref": paired_se(rows, cell, REF_CELL),
    }


def summarize_pack(rows: list[dict[str, Any]], cells: list[Cell]) -> dict[str, Any]:
    """Per cell: the overall aggregate and the per-``pair`` aggregate."""
    pairs = sorted({str(r.get("pair")) for r in rows if r.get("pair")})
    out: dict[str, Any] = {}
    for cell in cells:
        agg = _pack_agg(rows, cell.name)
        agg["by_pair"] = {
            p: _pack_agg([r for r in rows if r.get("pair") == p], cell.name) for p in pairs
        }
        out[cell.name] = agg
    return out


def _surge_agg(rows: list[dict[str, Any]], cell: str) -> dict[str, Any]:
    scored = [r for r in rows if r["n_evidence"] > 0]
    return {
        "n": len(rows),
        "n_scored": len(scored),
        "zero_candidate_rate": _rate([r["lexical"][cell] == 0 for r in rows]),
        "lexical_candidates_mean": _mean([float(r["lexical"][cell]) for r in rows]),
        # The RRF HEAD reading (rank <= rerank_keep_top, BEFORE rerank) — a position reading,
        # NOT reachability (Fable MAJOR-1). Kept under its original key for continuity and
        # aliased to the honest name.
        "evidence_doc_in_top12": _rate([bool(r["readings"][cell]["doc"]["any"]) for r in scored]),
        "evidence_doc_in_head": _rate([bool(r["readings"][cell]["doc"]["any"]) for r in scored]),
        "evidence_doc_in_top12_all": _rate(
            [bool(r["readings"][cell]["doc"]["all"]) for r in scored]
        ),
        "twin_credited_items": len(
            [r for r in scored if r["readings"][cell]["doc"]["twin_credit"]]
        ),
        "span_in_top12": _rate([bool(r["readings"][cell]["span"]["any"]) for r in scored]),
        "span_in_head": _rate([bool(r["readings"][cell]["span"]["any"]) for r in scored]),
        "span_in_top12_all": _rate([bool(r["readings"][cell]["span"]["all"]) for r in scored]),
        # The PRE-RERANK REACHABILITY reading at k = retrieval.fused_top_k: the pool the
        # reranker actually sees, so the true ceiling on what a composer could cite.
        "evidence_doc_in_reach": _rate(
            [bool((r["readings"][cell].get("doc_reach") or {}).get("any")) for r in scored]
        ),
        "evidence_doc_in_reach_all": _rate(
            [bool((r["readings"][cell].get("doc_reach") or {}).get("all")) for r in scored]
        ),
        "span_in_reach": _rate(
            [bool((r["readings"][cell].get("span_reach") or {}).get("any")) for r in scored]
        ),
        "span_in_reach_all": _rate(
            [bool((r["readings"][cell].get("span_reach") or {}).get("all")) for r in scored]
        ),
    }


def summarize_surge(rows: list[dict[str, Any]], cells: list[Cell]) -> dict[str, Any]:
    """Per cell: overall, per item ``language`` and per ``evidence_strata`` (report-only)."""
    langs = sorted({str(r.get("language")) for r in rows if r.get("language")})
    strata = sorted({str(r.get("evidence_strata")) for r in rows if r.get("evidence_strata")})
    out: dict[str, Any] = {}
    for cell in cells:
        agg = _surge_agg(rows, cell.name)
        agg["by_language"] = {
            lang: _surge_agg([r for r in rows if r.get("language") == lang], cell.name)
            for lang in langs
        }
        agg["by_strata"] = {
            s: _surge_agg([r for r in rows if r.get("evidence_strata") == s], cell.name)
            for s in strata
        }
        out[cell.name] = agg
    return out


def surge_reach_ceiling(rows: list[dict[str, Any]]) -> dict[str, float | None]:
    """Construct validity (c) for the surge readings: the union over all ten cells."""
    scored = [r for r in rows if r["n_evidence"] > 0]
    return {
        "evidence_doc_in_top12_union": _rate(
            [any(bool(v["doc"]["any"]) for v in r["readings"].values()) for r in scored]
        ),
        "evidence_doc_in_head_union": _rate(
            [any(bool(v["doc"]["any"]) for v in r["readings"].values()) for r in scored]
        ),
        "span_in_top12_union": _rate(
            [any(bool(v["span"]["any"]) for v in r["readings"].values()) for r in scored]
        ),
        "span_in_head_union": _rate(
            [any(bool(v["span"]["any"]) for v in r["readings"].values()) for r in scored]
        ),
        "evidence_doc_in_reach_union": _rate(
            [
                any(bool((v.get("doc_reach") or {}).get("any")) for v in r["readings"].values())
                for r in scored
            ]
        ),
        "span_in_reach_union": _rate(
            [
                any(bool((v.get("span_reach") or {}).get("any")) for v in r["readings"].values())
                for r in scored
            ]
        ),
    }


# --------------------------------------------------------------------------- the live sweep


def embed_all(llm: Any, cfg: dict, queries: list[str], *, width: int) -> dict[str, Any]:
    """Both query embeddings for every query, FANNED OUT (OI-390) and cached per query.

    The grid varies only the lexical arm, so each query is embedded EXACTLY ONCE for the whole
    sweep. Embeds are dispatcher-exempt, so the width here is the fan-out; a serial loop over
    1,086 queries on a live engine would be a defect, not a posture.
    """
    from km.common.config import embed_visual_model
    from km.ingest.embed import visual_dim

    vmodel, vdim = embed_visual_model(cfg), visual_dim(cfg)
    uniq = list(dict.fromkeys(queries))

    def _one(nq: str) -> tuple[str, list[list[float]]]:
        return nq, [
            llm.embed_texts([nq])[0],
            llm.embed_texts([nq], model=vmodel, dimensions=vdim)[0],
        ]

    out: dict[str, Any] = {}
    with cf.ThreadPoolExecutor(max_workers=width) as pool:
        futures = [pool.submit(_one, nq) for nq in uniq]
        print(f"embed fan-out: {len(uniq)} queries in flight at width {width}", flush=True)
        for i, fut in enumerate(cf.as_completed(futures), start=1):
            nq, vecs = fut.result()
            out[nq] = vecs
            if i % 200 == 0:
                print(f"  embedded {i}/{len(uniq)}", flush=True)
    return out


def _fts_arm_a(conn: Any, nq: str, k: int) -> list[str]:
    from km.retrieval.hybrid import build_fts_sql

    rows = conn.execute(text(_marker_guard(build_fts_sql(nq))), {"q": nq, "k": k}).all()
    return [str(r.chunk_id) for r in rows]


def _fts_arm_b(conn: Any, nq: str, k: int) -> tuple[list[str], dict[str, int]]:
    """Arm B at ``LIMIT k`` — the depth is the STATEMENT's limit, not a Python truncation."""
    from km.retrieval.hybrid import query_carries_han

    forms = conn.execute(
        text(
            "SELECT websearch_to_tsquery('english', :q)::text AS en,"
            "       websearch_to_tsquery('russian', :q)::text AS ru"
        ),
        {"q": nq},
    ).one()
    tq_en, n_en = relax_tsquery(forms.en)
    tq_ru, n_ru = relax_tsquery(forms.ru)
    params: dict[str, Any] = {"q": nq, "k": k, "tq_en": tq_en, "tq_ru": tq_ru}
    stripped = {"english": n_en, "russian": n_ru}
    if query_carries_han(nq):
        han = conn.execute(
            text("SELECT websearch_to_tsquery('simple', km.han_bigrams(:q))::text AS z"),
            {"q": nq},
        ).one()
        params["tq_zh"], stripped["simple"] = relax_tsquery(han.z)
    rows = conn.execute(text(_marker_guard(arm_b_sql(nq))), params).all()
    return [str(r.chunk_id) for r in rows], stripped


def chunk_meta(conn: Any, limit: int = 200_000) -> dict[str, dict[str, Any]]:
    """One bounded read of every pool-eligible chunk's document sha and canonical span."""
    rows = conn.execute(
        text(
            "SELECT c.chunk_id, d.sha256, c.char_start, c.char_end"
            "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
            f" WHERE {pool_predicate()} ORDER BY c.chunk_id LIMIT :lim"
        ),
        {"lim": limit},
    ).all()
    return {
        str(r.chunk_id): {
            "chunk_id": str(r.chunk_id),
            "doc_sha256": str(r.sha256),
            "char_start": r.char_start,
            "char_end": r.char_end,
        }
        for r in rows
    }


def _cells_for_query(
    conn: Any,
    cfg: dict,
    nq: str,
    vecs: list[list[float]],
    cells: list[Cell],
    *,
    depth: int,
) -> tuple[dict[str, int], dict[str, list[str]], dict[str, int], dict[str, int]]:
    """The two dense arms ONCE, both lexical arms at every grid depth, then every cell fused."""
    from km.common.config import cfg_value

    dense_text = dense_arm(
        conn, "embedding", vecs[0], int(cfg_value(cfg, "retrieval.dense_top_k_text"))
    )
    dense_visual = dense_arm(
        conn, "embedding_v", vecs[1], int(cfg_value(cfg, "retrieval.dense_top_k_visual"))
    )
    rrf_k = int(cfg_value(cfg, "retrieval.rrf_k"))
    w_text = float(cfg_value(cfg, "retrieval.arm_weight_dense_text"))
    w_vis = float(cfg_value(cfg, "retrieval.arm_weight_dense_visual"))
    fts_top_k = int(cfg_value(cfg, "retrieval.fts_top_k"))
    ref_weight = float(cfg_value(cfg, "retrieval.arm_weight_fts"))

    arm_a = _fts_arm_a(conn, nq, fts_top_k)
    arm_b: dict[int, list[str]] = {}
    stripped: dict[str, int] = {}
    for d in GRID_DEPTHS:
        ids, stripped = _fts_arm_b(conn, nq, d)
        arm_b[d] = ids

    lexical: dict[str, int] = {}
    fused: dict[str, list[str]] = {}
    for cell in cells:
        if cell.arm == "a":
            ids, weight = arm_a, ref_weight
        else:
            assert cell.depth is not None and cell.weight is not None
            ids, weight = arm_b[cell.depth], cell.weight
        lexical[cell.name] = len(ids)
        fused[cell.name] = fuse(
            dense_text,
            dense_visual,
            ids,
            rrf_k=rrf_k,
            weight_fts=weight,
            weight_text=w_text,
            weight_visual=w_vis,
            depth=depth,
        )
    arms = {"dense_text": len(dense_text), "dense_visual": len(dense_visual)}
    return lexical, fused, stripped, arms


def _open(conn: Any, cfg: dict) -> None:
    from km.retrieval.hybrid import set_retrieval_session

    conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text("SET LOCAL statement_timeout = '30s'"))
    conn.execute(text("SET LOCAL work_mem = '32MB'"))
    set_retrieval_session(conn, cfg)


def run_pack(
    engine: Any,
    cfg: dict,
    embeds: dict[str, Any],
    queries: list[dict[str, Any]],
    relevant: dict[str, set[str]],
    judged: dict[str, set[str]],
    cells: list[Cell],
) -> list[dict[str, Any]]:
    from km.retrieval.qlang import normalize_query

    out: list[dict[str, Any]] = []
    with engine.connect() as conn:
        _open(conn, cfg)
        for item in queries:
            qid = str(item.get("qid") or item["id"])
            nq = normalize_query(str(item["query"]))
            lexical, fused, stripped, arms = _cells_for_query(
                conn, cfg, nq, embeds[nq], cells, depth=PACK_K
            )
            rel, jud = relevant.get(qid, set()), judged.get(qid, set())
            out.append(
                {
                    "set": "pack",
                    "qid": qid,
                    "query": item["query"],
                    "normalized_query": nq,
                    "pair": item.get("pair"),
                    "language": item.get("language"),
                    "n_relevant": len(rel),
                    "n_judged": len(jud),
                    "dense_arms": arms,
                    "n_negations_stripped_by_leg": stripped,
                    "n_negations_stripped": max(stripped.values(), default=0),
                    "lexical": lexical,
                    "fused": fused,
                    "metrics": {
                        name: {
                            "recall": recall_at_k(ids, rel, PACK_K),
                            "precision": precision_at_k(ids, rel, PACK_K),
                            "unjudged": unjudged_at_k(ids, jud, PACK_K),
                        }
                        for name, ids in fused.items()
                    },
                }
            )
        conn.rollback()
    return out


def run_surge(
    engine: Any,
    cfg: dict,
    embeds: dict[str, Any],
    items: list[dict[str, Any]],
    cells: list[Cell],
    *,
    reach_k: int,
) -> tuple[list[dict[str, Any]], int]:
    """Both surge cuts in one pass (Fable MAJOR-1).

    ``doc``/``span`` are the RRF-HEAD reading at ``SURGE_K`` (= ``rerank_keep_top``);
    ``doc_reach``/``span_reach`` are the PRE-RERANK REACHABILITY reading at ``reach_k``
    (= ``retrieval.fused_top_k``, the pool the reranker is actually handed). Only the top-
    ``SURGE_K`` ids are persisted per row — the deeper ids are read and scored, never stored
    (a 50-deep × 10-cell × 992-item dump would be an 18 MB artefact for no reading).
    """
    from km.retrieval.qlang import normalize_query

    depth = max(SURGE_K, reach_k)
    out: list[dict[str, Any]] = []
    with engine.connect() as conn:
        _open(conn, cfg)
        meta = chunk_meta(conn)
        for item in items:
            nq = normalize_query(str(item["question"]))
            lexical, fused, stripped, arms = _cells_for_query(
                conn, cfg, nq, embeds[nq], cells, depth=depth
            )
            evidence = item.get("evidence") or []
            readings = {}
            for name, ids in fused.items():
                head = [meta[c] for c in ids[:SURGE_K] if c in meta]
                reach = [meta[c] for c in ids[:reach_k] if c in meta]
                readings[name] = {
                    "doc": doc_reading(evidence, head),
                    "span": span_reading(evidence, head),
                    "doc_reach": doc_reading(evidence, reach),
                    "span_reach": span_reading(evidence, reach),
                }
            fused = {name: ids[:SURGE_K] for name, ids in fused.items()}
            out.append(
                {
                    "set": "surge",
                    "qid": str(item["id"]),
                    "query": item["question"],
                    "normalized_query": nq,
                    "language": item.get("language"),
                    "answerable": item.get("answerable"),
                    "evidence_strata": item.get("evidence_strata"),
                    "multi_doc": item.get("multi_doc"),
                    "visual": item.get("visual"),
                    "n_evidence": len(evidence),
                    "dense_arms": arms,
                    "n_negations_stripped_by_leg": stripped,
                    "n_negations_stripped": max(stripped.values(), default=0),
                    "lexical": lexical,
                    "fused": fused,
                    "readings": readings,
                }
            )
        conn.rollback()
    return out, len(meta)


# --------------------------------------------------------------------------- rendering


def _f(v: Any, nd: int = 4) -> str:
    return "—" if v is None else f"{v:.{nd}f}"


def _report_md(payload: dict[str, Any]) -> str:  # noqa: PLR0915 - one long literal report
    cells = [c["name"] for c in payload["grid"]]
    pack, surge = payload["pack"]["by_cell"], payload["surge"]["by_cell"]
    rules, rec = payload["rule"], payload["recommendation"]
    ref = pack[REF_CELL]
    L: list[str] = []
    A = L.append

    A("# OI-364 W8-2 A/B — `arm_weight_fts` × FTS candidate depth under the OR relaxation")
    A("")
    A("> **REPORT-ONLY.** No bar, no PASS/FAIL, no `km.strata_gates` row (charter decision 1 /")
    A("> D-IMPL-278 decision 1). The only output with consequence is the RECOMMENDATION in §6,")
    A("> which is put to the owner as **act 9**; adoption is the owner's act.")
    A("")
    A(
        f"* pre-registration: `{payload['prereg']['path']}` @ `{payload['prereg']['commit'][:12]}`"
        f" (committed {payload['prereg']['committer_date']})"
    )
    A(f"* started `{payload['started_utc']}` · finished `{payload['finished_utc']}`")
    A(f"* database `{payload['database']}` (a clone; production `km` is never read)")
    A(
        f"* silver labels `{payload['labels']['path']}` sha256 `{payload['labels']['sha256'][:16]}…`,"
        f" relevance = grade ≥ 2, {payload['labels']['n_rows']} graded rows on the 94 queries"
    )
    A(f"* substrate at run: `{json.dumps(payload['substrate_at_run'])}`")
    A(
        f"* substrate at the session-81 pool freeze: `{json.dumps(payload['substrate_at_freeze'])}`"
        f" — **match: {payload['substrate_match']}**"
    )
    A(f"* config pin: `{json.dumps(payload['config_pin'])}`")
    A(f"* serve pin: `{json.dumps(payload['serve_pin'])}`")
    A(
        f"* code: `{payload['code_provenance']['code_sha']}`"
        f" · worktree clean: **{payload['code_provenance']['worktree_clean']}**"
        + (
            ""
            if payload["code_provenance"]["worktree_clean"]
            else f" — uncommitted: `{json.dumps(payload['code_provenance']['worktree_dirty_paths'])}`"
        )
    )
    A(
        f"* embed fan-out width {payload['embed_width']} over {payload['n_unique_queries']}"
        " unique queries (OI-390); `_NoCacheLLM` asserted (OI-57)"
    )
    A("")
    if not payload["substrate_match"]:
        A("> ⚠ **The substrate differs from the pool's freeze fingerprint.** The pack labels were")
        A("> graded on the frozen substrate; every pack number below inherits that difference.")
        A("")

    A("## 1. The 94-query OI-341 pack, per cell (fused-BEFORE-rerank top-10)")
    A("")
    A(
        "⚠ Session-81 POOL labels. Legal here because this runs BEFORE the step-5 re-pool, and"
        " **NOT comparable with surge run 2 or any post-re-pool OI-341 run** (different pool)."
    )
    A("")
    A(
        "| cell | lexical cands (mean) | zero-cand rate | recall@10 | precision@10 | unjudged@10 |"
        " queries w/ an unjudged cand | of those, recall ≠ `arm_a` | paired SE vs `arm_a` |"
    )
    A("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for name in cells:
        a = pack[name]
        A(
            f"| `{name}`{' **(reference = today)**' if name == REF_CELL else ''} |"
            f" {_f(a['lexical_candidates_mean'], 1)} | {_f(a['zero_candidate_rate'])} |"
            f" {_f(a['recall_at_10'])} | {_f(a['precision_at_10'])} | {_f(a['unjudged_at_10'])} |"
            f" {a['n_queries_with_an_unjudged_candidate']} |"
            f" {a['n_queries_differing_from_ref_with_an_unjudged_candidate']} |"
            f" {_f(a.get('paired_se_vs_ref'))} |"
        )
    A("")
    A(
        f"Recall ceiling on this pool (the union of all ten cells' top-10):"
        f" **{_f(payload['pack']['recall_ceiling_at_10'])}**. Precision ceiling"
        f" (`mean(min(1, n_relevant/10))`, PREREG §7(c), now computed):"
        f" **{_f(payload['pack']['precision_ceiling_at_10'])}** — read every precision column"
        " against THAT, never against 1.0. Pooled-cell unjudged floor"
        f" (max over `arm_a` / `b_w1.0_d100`): **{_f(payload['pack']['pooled_unjudged_max'])}**."
    )
    A("")
    ses = [pack[n].get("paired_se_vs_ref") for n in cells if n != REF_CELL]
    ses_ok = [v for v in ses if v is not None]
    A(
        "**Power (COMPUTED, Fable MAJOR-2).** The overall paired standard error of"
        " `recall@10(arm_a) − recall@10(cell)` over the 94 queries runs"
        f" **{_f(min(ses_ok)) if ses_ok else '—'}–{_f(max(ses_ok)) if ses_ok else '—'}** across the"
        " nine arm-B cells; the per-`pair` SEs are in the §2 table (n ≈ 20 per pair, so they are"
        ' several times larger). Earlier drafts cited "≈ 0.06 (session 81 §1.4)" — **no session-81'
        " record carries such a figure**; that citation is withdrawn and replaced by these numbers."
        " The per-pair reading remains a BREACH DETECTOR, not a ranking. **The 0.02 tolerance sits"
        ' at or inside the overall SE** — passing condition (ii) means "no large drop was'
        ' detected", never "recall is equal".'
    )
    A("")

    A("## 2. The pack per `pair` — fused recall@10 (with the COMPUTED paired SE)")
    A("")
    A(
        "⚠ Session-81 POOL labels — **NOT comparable with surge run 2 or any post-re-pool OI-341"
        " run** (Fable MINOR-3)."
    )
    A("")
    pairs = sorted(ref["by_pair"])
    A("| cell | " + " | ".join(f"{p} (n {ref['by_pair'][p]['n']})" for p in pairs) + " |")
    A("|---" * (len(pairs) + 1) + "|")
    for name in cells:
        A(
            f"| `{name}` | "
            + " | ".join(
                _f(pack[name]["by_pair"][p]["recall_at_10"])
                + (
                    ""
                    if name == REF_CELL
                    else f" (SE {_f(pack[name]['by_pair'][p].get('paired_se_vs_ref'), 3)})"
                )
                for p in pairs
            )
            + " |"
        )
    A("")
    A(
        "The SE in each cell is the PAIRED standard error of that pair's"
        " `recall@10(arm_a) − recall@10(cell)` differences, computed from `per-query.jsonl`"
        " (Fable MAJOR-2). A breach is read against its OWN pair's SE, never a global figure."
    )
    A("")
    A(
        "⚠ `pair` is the gold set's own axis (query language × intended answering-document"
        " language), NOT a measured cross-language reading: session 81 found 43 of 244 non-visual"
        " relevant judgments sitting off their pair's nominal answering language."
    )
    A("")

    A("## 3. The pre-registered recommendation rule, per cell")
    A("")
    A(
        "⚠ Every condition below is evaluated on the session-81 POOL labels — **NOT comparable"
        " with surge run 2 or any post-re-pool OI-341 run** (Fable MINOR-3)."
    )
    A("")
    A(
        "| cell | (0) unjudged | (i) zero-cand ↓ | (ii) recall overall | (ii) recall per pair |"
        " (iii) precision | **qualifies** |"
    )
    A("|---|---|---|---|---|---|---|")
    for name in cells:
        if name == REF_CELL:
            continue
        r = rules[name]
        A(
            f"| `{name}` | {r['condition_0_unjudged']}"
            f" (+{_f(r['condition_0_excess_over_pooled_cells'])}) |"
            f" {r['condition_i_zero_candidate_lower']} |"
            f" {r['condition_ii_recall_overall']} (drop {_f(r['condition_ii_recall_drop_overall'])})"
            f" | {r['condition_ii_recall_by_pair']} |"
            f" {r['condition_iii_precision']} (drop {_f(r['condition_iii_precision_drop'])}) |"
            f" **{r['recommended']}** |"
        )
    A("")

    head_k, reach_k = payload["surge"]["head_k"], payload["surge"]["reach_k"]
    A("## 4. The surge set — two LABELLED cuts of the fused (pre-rerank) order — REPORT-ONLY")
    A("")
    A(
        f"⚠ **Errata by citation (Fable MAJOR-1; PREREG §11).** PREREG §4(b) justifies the"
        f' {head_k}-cut as "the pool the composer can ever see". It is not:'
        f" `hybrid.run_point_path` sends fused top-`retrieval.fused_top_k` = **{reach_k}** to the"
        f" reranker and {_post_rerank_cut_phrase(payload['surge'], head_k)}, so a chunk at fused"
        f" rank {head_k + 1}–{reach_k} reaches an answer whenever the reranker lifts it. Both cuts"
        " are therefore reported, each under its honest name:"
    )
    A("")
    A(
        f"* **RRF head** (rank ≤ {head_k} in the fused order, before rerank) — a POSITION reading"
        " of the RRF ordering; this is what §4(b) pre-registered;"
    )
    A(
        f"* **pre-rerank reachability** (rank ≤ {reach_k}) — the pool the reranker is handed, so"
        " the true pre-rerank ceiling on what a composer could cite. Added AFTER registration and"
        " carrying no condition (report-only, charter decision 1)."
    )
    A("")
    A(
        "Neither cut sees the PAGE route: `router.py` and `synth_select.py` can put a page text in"
        " front of the composer without any chunk of it reaching the fused head, so an item whose"
        " evidence arrives that way is invisible to both columns (Fable NOTE-1)."
    )
    A("")
    A(
        f"{payload['surge']['n_items']} items; **{payload['surge']['n_scored']} answerable with"
        f" authored evidence** are scored, the {payload['surge']['n_unanswerable']} unanswerable"
        " carry no evidence and are EXCLUDED (never scored zero)."
    )
    A("")
    A(
        f"| cell | zero-cand rate | doc, head ≤{head_k} | span, head ≤{head_k} |"
        f" **doc, reach ≤{reach_k}** | **span, reach ≤{reach_k}** | all docs (head) |"
        " all spans (head) | twin-credited items |"
    )
    A("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for name in cells:
        a = surge[name]
        A(
            f"| `{name}`{' **(reference)**' if name == REF_CELL else ''} |"
            f" {_f(a['zero_candidate_rate'])} | {_f(a['evidence_doc_in_head'])} |"
            f" {_f(a['span_in_head'])} | **{_f(a['evidence_doc_in_reach'])}** |"
            f" **{_f(a['span_in_reach'])}** | {_f(a['evidence_doc_in_top12_all'])} |"
            f" {_f(a['span_in_top12_all'])} | {a['twin_credited_items']} |"
        )
    A("")
    A(
        f"Union over all ten cells — RRF head: doc"
        f" **{_f(payload['surge']['ceiling']['evidence_doc_in_head_union'])}**, span"
        f" **{_f(payload['surge']['ceiling']['span_in_head_union'])}**; pre-rerank reachability:"
        f" doc **{_f(payload['surge']['ceiling']['evidence_doc_in_reach_union'])}**, span"
        f" **{_f(payload['surge']['ceiling']['span_in_reach_union'])}**."
    )
    A("")
    for axis, title in (
        ("by_language", "per item language"),
        ("by_strata", "per `evidence_strata`"),
    ):
        keys = sorted(surge[REF_CELL][axis])
        A(
            f"### 4.{1 if axis == 'by_language' else 2} evidence doc / span, RRF head"
            f" (≤{head_k}) then reach (≤{reach_k}), {title}"
        )
        A("")
        A(
            "| cell | "
            + " | ".join(f"{k} (n {surge[REF_CELL][axis][k]['n_scored']})" for k in keys)
            + " |"
        )
        A("|---" * (len(keys) + 1) + "|")
        for name in cells:
            A(
                f"| `{name}` | "
                + " | ".join(
                    f"{_f(surge[name][axis][k]['evidence_doc_in_head'], 3)} /"
                    f" {_f(surge[name][axis][k]['span_in_head'], 3)}"
                    f" · {_f(surge[name][axis][k]['evidence_doc_in_reach'], 3)} /"
                    f" {_f(surge[name][axis][k]['span_in_reach'], 3)}"
                    for k in keys
                )
                + " |"
            )
        A("")

    A(
        "## 5. The negated subset (M = "
        f"{len(payload['negated']['surge_ids']) + len(payload['negated']['pack_ids'])})"
    )
    A("")
    A(
        "Re-derived by the PREREG §4(c) regex at run time: "
        f"**{len(payload['negated']['surge_ids'])} surge** + "
        f"**{len(payload['negated']['pack_ids'])} pack** queries."
    )
    A("")
    A(
        "| query | set | lang | n_negations_stripped (per leg) | arm A doc/recall |"
        " `b_w1.0_d100` doc/recall |"
    )
    A("|---|---|---|---|---:|---:|")
    for row in payload["negated"]["rows"]:
        A(
            f"| `{row['qid']}` | {row['set']} | {row['language']} |"
            f" {json.dumps(row['n_negations_stripped_by_leg'])} |"
            f" {row['arm_a']} | {row['b_w1.0_d100']} |"
        )
    A("")
    A(
        f"**Total tsquery negations stripped across all 1,086 queries:"
        f" {payload['negated']['total_stripped_all_queries']}.**"
    )
    A("")
    A(
        "A natural-language negation is **not** a tsquery negation: `websearch_to_tsquery` mints"
        ' `!` only from the `-term` / `-"phrase"` syntax. A question containing "without" or'
        ' "не" therefore strips NOTHING, and arm B\'s exclusion cost on this corpus is whatever'
        " this line says it is — read it before attributing any precision difference to the"
        " relaxation's negation handling."
    )
    A("")

    A("## 6. RECOMMENDATION for owner act 9")
    A("")
    A(payload["recommendation_paragraph"])
    A("")
    A(f"Machine-readable: `{json.dumps(rec)}`")
    A("")
    A("## 7. What this reading does not say")
    A("")
    A("* It is not a gate and it pins nothing. An ADOPT is a recommendation to the owner; the")
    A("  adopted cell would then enter the fix loop as an ordinary fix (D-IMPL-191 offline")
    A("  effect evidence first, then deploy, then a paired re-run) — never a direct re-pin.")
    A("* The pack numbers are POOLED against session 81's frozen pool, whose two fused sources")
    A("  were `arm_a` and `b_w1.0_d100` only; every other cell's top-10 may contain candidates")
    A("  the pool never judged, scored as not relevant. `unjudged@10` is that disclosure and")
    A("  condition (0) is its guard (Fable MAJOR-7).")
    A("* The surge readings are DIAGNOSTIC (charter decision 1): they carry no condition, and")
    A("  they are moved by pack authorship, chunking and the cut itself as well as by retrieval.")
    A("  The RRF-head column is a POSITION reading, not a reachability one (Fable MAJOR-1); the")
    A("  reach column is the pre-rerank ceiling and was added AFTER registration.")
    A("* Timing refusal (§6.2b): no verdict by freeze time ⇒ NO-ADOPT by default; an adoption")
    A("  after the freeze may never happen.")
    return "\n".join(L) + "\n"


def _closest_cell(rules: dict[str, dict[str, Any]]) -> str:
    """The cell failing the FEWEST conditions, ties broken by the smaller overall recall drop.

    Reported so a NO-ADOPT names what it refused rather than only that it refused; it selects
    nothing and changes no condition.
    """
    keys = (
        "condition_0_unjudged",
        "condition_i_zero_candidate_lower",
        "condition_ii_recall_overall",
        "condition_ii_recall_by_pair",
        "condition_iii_precision",
    )
    return sorted(
        rules,
        key=lambda n: (
            len([k for k in keys if not rules[n][k]]),
            rules[n]["condition_ii_recall_drop_overall"]
            if rules[n]["condition_ii_recall_drop_overall"] is not None
            else 1.0,
        ),
    )[0]


def _recommendation_paragraph(payload: dict[str, Any]) -> str:
    pack, rec, rules = payload["pack"]["by_cell"], payload["recommendation"], payload["rule"]
    ref = pack[REF_CELL]
    head = (
        f"**{rec['verdict']}.** The reference cell `arm_a` (today's stack: AND tsquery, depth "
        f"{payload['config_pin']['retrieval.fts_top_k']}, `arm_weight_fts` "
        f"{payload['config_pin']['retrieval.arm_weight_fts']}) reads zero-candidate rate "
        f"{_f(ref['zero_candidate_rate'])}, fused-before-rerank recall@10 "
        f"{_f(ref['recall_at_10'])}, precision@10 {_f(ref['precision_at_10'])}, unjudged@10 "
        f"{_f(ref['unjudged_at_10'])} on the 94-query pack."
    )
    if rec["verdict"] == "ADOPT":
        c = rec["cell"]
        a, r = pack[c], rules[c]
        body = (
            f" The recommended cell is **`{c}`**: zero-candidate rate {_f(a['zero_candidate_rate'])}"
            f" (condition (i) {r['condition_i_zero_candidate_lower']}), recall@10 "
            f"{_f(a['recall_at_10'])} — a drop of {_f(r['condition_ii_recall_drop_overall'])} "
            f"against the 0.02 tolerance overall and no `pair` breach "
            f"({r['condition_ii_recall_by_pair']}) — precision@10 {_f(a['precision_at_10'])} "
            f"(drop {_f(r['condition_iii_precision_drop'])} against 0.05), and unjudged@10 "
            f"{_f(a['unjudged_at_10'])}, only "
            f"{_f(r['condition_0_excess_over_pooled_cells'])} above the pooled cells' own floor "
            f"(condition (0) {r['condition_0_unjudged']}). Qualifying cells, in the "
            f"pre-registered order: {', '.join('`' + q + '`' for q in rec['qualifying_cells'])}."
        )
    else:
        closest = _closest_cell(rules)
        r, a = rules[closest], pack[closest]
        failed = [
            label
            for key, label in (
                ("condition_0_unjudged", "(0) unjudged"),
                ("condition_i_zero_candidate_lower", "(i) zero-candidate rate"),
                ("condition_ii_recall_overall", "(ii) recall overall"),
                ("condition_ii_recall_by_pair", "(ii) recall per pair"),
                ("condition_iii_precision", "(iii) precision"),
            )
            if not r[key]
        ]

        def _pair_se(pair: str) -> float | None:
            return (pack[closest].get("by_pair") or {}).get(pair, {}).get("paired_se_vs_ref")

        breaches_with_se = ", ".join(
            f"`{p}` −{_f(d)} (paired SE {_f(_pair_se(p), 3)}"
            + (f", {d / _pair_se(p):.1f}× SE)" if _pair_se(p) else ")")
            for p, d in sorted(r["condition_ii_pair_drops"].items(), key=lambda kv: -kv[1])
            if round(d, _DECIMALS) > RECALL_DROP_TOLERANCE
        )
        surge = payload["surge"]["by_cell"]
        body = (
            " **No cell of the 3×3 satisfies the pre-registered rule**, so the recommendation is"
            " NO-ADOPT: `retrieval.arm_weight_fts` and `retrieval.fts_top_k` stay as they are,"
            " and OI-364 carries this reading into the FREEZE. The zero-candidate hole OI-364"
            " filed is real and EVERY arm-B cell closes it completely"
            f" ({_f(ref['zero_candidate_rate'])} → 0.0000); what the rule refuses is paying fused"
            " recall for it on THIS pool."
            f" **The closest cell is `{closest}`**: it fails only on "
            f"{' and '.join(failed)}. It reads recall@10 {_f(a['recall_at_10'])} (overall drop"
            f" {_f(r['condition_ii_recall_drop_overall'])} against the 0.02 tolerance),"
            f" precision@10 {_f(a['precision_at_10'])} (drop"
            f" {_f(r['condition_iii_precision_drop'])} against 0.05), unjudged@10"
            f" {_f(a['unjudged_at_10'])} (+{_f(r['condition_0_excess_over_pooled_cells'])} over"
            f" the pooled floor), and on the surge set (report-only) evidence-doc in the RRF"
            f" head ≤{payload['surge']['head_k']}"
            f" {_f(surge[closest]['evidence_doc_in_head'])} vs the reference's"
            f" {_f(surge[REF_CELL]['evidence_doc_in_head'])}, and at the pre-rerank reach"
            f" ≤{payload['surge']['reach_k']}"
            f" {_f(surge[closest]['evidence_doc_in_reach'])} vs"
            f" {_f(surge[REF_CELL]['evidence_doc_in_reach'])}."
            f" The `pair` breaches that hold it out: {breaches_with_se or 'none'}."
            + (
                " Each breach is printed beside its OWN pair's COMPUTED paired SE (Fable"
                ' MAJOR-2 — the earlier "SE ≈ 0.06 (session 81 §1.4)" citation is withdrawn:'
                " no session-81 record carries it). Read the ratio, not a global figure: a"
                " breach of about one SE is what this pack cannot separate from noise, and a"
                " breach of two or more SE is the size such a detector is built to flag."
            )
            + " *(Post-registration commentary, added after run 1 was read: the closest-cell"
            " selection and this paragraph's narrative are not part of the pre-registered rule;"
            " they select nothing and change no condition.)*"
        )
    ref_ses = [
        v for v in (pack[n].get("paired_se_vs_ref") for n in pack if n != REF_CELL) if v is not None
    ]
    tail = (
        " Read these three beside the verdict: (1) the pack's 0.02 tolerance sits at or inside"
        f" the overall paired SE this pack resolves ({_f(min(ref_ses)) if ref_ses else '—'}–"
        f"{_f(max(ref_ses)) if ref_ses else '—'}, COMPUTED from this run's own per-query rows),"
        " so condition (ii) fails loudly or not at all; (2) the frozen pool judged only `arm_a`'s"
        " and `b_w1.0_d100`'s fused top-10, so every other cell is scored partly on unjudged"
        " candidates (the `unjudged@10` column); (3) the surge readings in §4 are report-only"
        " context and decide nothing — and their RRF-head column is a POSITION reading, not"
        " reachability (the reachability cut is the reach column, at `retrieval.fused_top_k`)."
    )
    return head + body + tail


# --------------------------------------------------------------------------- main


def _selection_pin(cfg: dict) -> dict[str, Any]:
    """Session 112 lane KT: ``{"selection": {mode, ceiling}}`` when redesign row 4's document-first selection is
    configured, ``{}`` otherwise (so a lever-off payload is unchanged byte for byte).

    The surge head cut (``SURGE_K``) is a PRE-REGISTERED position reading of the fused order and does not move; what
    moves is the stack's post-rerank cut the report's prose names — under document-first it is NOT
    ``rerank_keep_top`` but the document-first ceiling, admitted one passage per document first."""
    from selection_cut import MODE_DOCUMENT_FIRST, config_selection_mode

    from km.retrieval.selection import selection_max_passages

    mode = config_selection_mode(cfg)
    if mode != MODE_DOCUMENT_FIRST:
        return {}
    return {"selection": {"mode": mode, "ceiling": selection_max_passages(cfg)}}


def _post_rerank_cut_phrase(surge: dict[str, Any], head_k: int) -> str:
    """The errata sentence's name for the stack's post-rerank cut — mode-aware (session 112 lane KT)."""
    selection = surge.get("selection")
    if selection:
        return (
            f"applies document-first selection (ceiling {selection['ceiling']}, one passage per document"
            f" before any second — `rerank_keep_top` no longer caps it) / `tau` AFTER it"
        )
    return f"applies `rerank_keep_top` = {head_k} / `tau` AFTER it"


def _serve_pin(cfg: dict) -> dict[str, Any]:
    """The embed aliases the current phase resolved (imported, never re-derived)."""
    from oi341_pool_build import serve_pin

    return dict(serve_pin(cfg))


def code_provenance() -> dict[str, Any]:
    """Fable MINOR-2: tie the committed report to the code that wrote it.

    ``code_sha`` is ``git rev-parse HEAD``; ``worktree_clean`` is an empty
    ``git status --porcelain``. A report produced from uncommitted code now says so on its own
    header line instead of leaving the reader to diff commit timestamps against run logs.
    """
    import subprocess

    def _git(*args: str) -> str | None:
        try:
            return subprocess.run(
                ["git", *args], capture_output=True, text=True, check=True, timeout=30
            ).stdout.strip()
        except Exception:  # noqa: BLE001 - provenance is best-effort, never a run failure
            return None

    sha = _git("rev-parse", "HEAD")
    porcelain = _git("status", "--porcelain")
    dirty = [line for line in (porcelain or "").splitlines() if line.strip()]
    return {
        "code_sha": sha,
        "worktree_clean": porcelain is not None and not dirty,
        "worktree_dirty_paths": dirty[:20],
    }


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0915 - one linear run record
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    ap.add_argument("--out-dir", type=Path, default=Path("eval/reports/session-85/oi364"))
    ap.add_argument("--queries", type=Path, default=Path("eval/real/gold/retrieval/queries.jsonl"))
    ap.add_argument(
        "--silver", type=Path, default=Path("eval/silver/retrieval-oi341/silver/silver-final.jsonl")
    )
    ap.add_argument("--surge-items", type=Path, default=Path("eval/real/gold/surge/items.jsonl"))
    ap.add_argument(
        "--pool-manifest",
        type=Path,
        default=Path("eval/silver/retrieval-oi341/pool/pool-manifest.json"),
    )
    ap.add_argument("--embed-width", type=int, default=16)
    ap.add_argument("--limit-surge", type=int, default=0, help="dry-run only: first N items")
    ap.add_argument("--limit-pack", type=int, default=0, help="dry-run only: first N queries")
    args = ap.parse_args(argv)

    if not args.dsn:
        print("no DSN (set KM_DATABASE_URL or pass --dsn)", file=sys.stderr)
        return 3
    started = datetime.now(UTC)
    try:
        assert_dsn(args.dsn)
        prereg = prereg_commit(PREREG_PATH)
        assert_prereg_precedence(prereg["committer_date"], started.isoformat())
        label_sha = assert_label_sha(args.silver, args.silver.with_suffix(".sha256"))
    except PreregRefusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 5

    from km.common.config import cfg_value, load_config

    cfg = load_config().toml
    cells = grid_cells()

    queries = _load_jsonl(args.queries)
    items = _load_jsonl(args.surge_items)
    negated_surge = negated_ids(items, id_key="id", text_key="question")
    negated_pack = negated_ids(queries, id_key="id", text_key="query")
    if not args.limit_surge and tuple(negated_surge) != EXPECTED_NEGATED_SURGE_IDS:
        print(
            f"REFUSED: the negated subset re-derived as {negated_surge}, not the pre-registered "
            f"{list(EXPECTED_NEGATED_SURGE_IDS)} (PREREG §8 refusal 6)",
            file=sys.stderr,
        )
        return 5
    if args.limit_pack:
        queries = queries[: args.limit_pack]
    if args.limit_surge:
        items = items[: args.limit_surge]

    silver = _load_jsonl(args.silver)
    pack_qids = {str(q["id"]) for q in queries}
    relevant: dict[str, set[str]] = {}
    judged: dict[str, set[str]] = {}
    n_label_rows = 0
    for row in silver:
        qid = str(row["qid"])
        if qid not in pack_qids:
            continue
        n_label_rows += 1
        judged.setdefault(qid, set()).add(str(row["chunk_id"]))
        if int(row["grade"]) >= 2:
            relevant.setdefault(qid, set()).add(str(row["chunk_id"]))

    engine = _engine(args.dsn)
    with engine.connect() as conn:
        database = conn.execute(text("SELECT current_database()")).scalar_one()
    if database == "km":
        print("REFUSED: current_database() is `km`", file=sys.stderr)
        return 5

    llm = no_cache_llm()
    from km.retrieval.qlang import normalize_query

    all_nq = [normalize_query(str(q["query"])) for q in queries] + [
        normalize_query(str(i["question"])) for i in items
    ]
    embeds = embed_all(llm, cfg, all_nq, width=args.embed_width)

    reach_k = int(cfg_value(cfg, REACH_K_KEY))
    pack_rows = run_pack(engine, cfg, embeds, queries, relevant, judged, cells)
    surge_rows, n_meta = run_surge(engine, cfg, embeds, items, cells, reach_k=reach_k)
    finished = datetime.now(UTC)

    pack_summary = summarize_pack(pack_rows, cells)
    surge_summary = summarize_surge(surge_rows, cells)
    pooled_unjudged_max = max(
        (pack_summary[c]["unjudged_at_10"] or 0.0) for c in POOLED_CELLS if c in pack_summary
    )
    rules = {
        c.name: apply_rule(
            pack_summary[c.name], pack_summary[REF_CELL], pooled_unjudged_max=pooled_unjudged_max
        )
        for c in cells
        if c.name != REF_CELL
    }
    rec = choose(rules, pack_summary)

    by_id = {r["qid"]: r for r in pack_rows + surge_rows}
    neg_rows = []
    for qid in list(negated_surge) + list(negated_pack):
        row = by_id.get(qid)
        if row is None:
            continue

        def _cellread(r: dict[str, Any], name: str) -> str:
            if r["set"] == "surge":
                d = r["readings"][name]
                return f"{d['doc']['any']}/{d['span']['any']}"
            m = r["metrics"][name]
            return f"{_f(m['recall'], 3)}/{_f(m['precision'], 3)}"

        neg_rows.append(
            {
                "qid": qid,
                "set": row["set"],
                "language": row.get("language"),
                "query": row["query"],
                "n_negations_stripped_by_leg": row["n_negations_stripped_by_leg"],
                "n_negations_stripped": row["n_negations_stripped"],
                "arm_a": _cellread(row, REF_CELL),
                "b_w1.0_d100": _cellread(row, "b_w1.0_d100"),
            }
        )

    pool_manifest = json.loads(args.pool_manifest.read_text(encoding="utf-8"))
    freeze = pool_manifest.get("substrate_fingerprint_at_freeze", {})
    at_run = substrate_fingerprint(engine)
    match = all(
        at_run.get(k) == freeze.get(k) for k in ("documents", "doc_regions", "eligible_chunks")
    )

    payload: dict[str, Any] = {
        "tool": "eval/tools/oi364_w8_ab.py",
        "report_only": (
            "Every number here is report-only (charter decision 1 / D-IMPL-278 decision 1): no "
            "bar, no PASS/FAIL, no km.strata_gates row. The recommendation is owner act 9's input."
        ),
        "prereg": prereg,
        "started_utc": started.isoformat(),
        "finished_utc": finished.isoformat(),
        "database": database,
        "embed_width": args.embed_width,
        "n_unique_queries": len(embeds),
        "grid": [
            {"name": c.name, "arm": c.arm, "weight": c.weight, "depth": c.depth} for c in cells
        ],
        "config_pin": {
            k: cfg_value(cfg, k)
            for k in (
                "retrieval.dense_top_k_text",
                "retrieval.dense_top_k_visual",
                "retrieval.fts_top_k",
                "retrieval.rrf_k",
                "retrieval.arm_weight_dense_text",
                "retrieval.arm_weight_dense_visual",
                "retrieval.arm_weight_fts",
                "retrieval.hnsw_ef_search",
                "retrieval.rerank_keep_top",
                "retrieval.fused_top_k",
                "eval.recall_k",
            )
        },
        # Fable NOTE-4: PREREG §7(b) names the embedder serve as a mover of these readings —
        # record which aliases the phase resolved, not only the retrieval knobs.
        "serve_pin": _serve_pin(cfg),
        "code_provenance": code_provenance(),
        "labels": {"path": str(args.silver), "sha256": label_sha, "n_rows": n_label_rows},
        "substrate_at_run": at_run,
        "substrate_at_freeze": freeze,
        "substrate_match": match,
        "eligible_chunks_read": n_meta,
        "pack": {
            "k": PACK_K,
            "n_queries": len(pack_rows),
            "by_cell": pack_summary,
            "recall_ceiling_at_10": recall_ceiling(pack_rows, relevant, k=PACK_K),
            "precision_ceiling_at_10": precision_ceiling(
                [r for r in pack_rows if r["n_relevant"] > 0], k=PACK_K
            ),
            "pooled_unjudged_max": pooled_unjudged_max,
            "pool_construction": (
                "session-81 POOL: per query the union of the TOP-10 of dense_text, dense_visual, "
                "fts_and, fts_or_relaxed, fused_a and fused_b (arm B at weight 1.0 / depth 100), "
                "plus 1 subject seed and 10 random negatives — pool_depths = 10 for every arm. "
                "See PREREG-oi364-w8 §5."
            ),
        },
        "surge": {
            "k": SURGE_K,
            "head_k": SURGE_K,
            "reach_k": reach_k,
            "cut_note": (
                "head_k = retrieval.rerank_keep_top: position in the fused order BEFORE rerank "
                "(an RRF-head reading, not reachability). reach_k = retrieval.fused_top_k: the "
                "pool hybrid.run_point_path hands the reranker, so the pre-rerank reachability "
                "ceiling. PREREG §4(b)'s 'the pool the composer can ever see' names the wrong "
                "one — errata by citation, Fable MAJOR-1."
            ),
            "n_items": len(surge_rows),
            "n_scored": len([r for r in surge_rows if r["n_evidence"] > 0]),
            "n_unanswerable": len([r for r in surge_rows if r["n_evidence"] == 0]),
            "by_cell": surge_summary,
            "ceiling": surge_reach_ceiling(surge_rows),
            **_selection_pin(cfg),
        },
        "negated": {
            "regex": NEGATION_PATTERN,
            "surge_ids": negated_surge,
            "pack_ids": negated_pack,
            "rows": neg_rows,
            "total_stripped_all_queries": sum(
                int(r["n_negations_stripped"]) for r in pack_rows + surge_rows
            ),
        },
        "rule": rules,
        "recommendation": rec,
    }
    payload["recommendation_paragraph"] = _recommendation_paragraph(payload)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "report.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    with (args.out_dir / "per-query.jsonl").open("w", encoding="utf-8") as fh:
        for row in pack_rows + surge_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    md = _report_md(payload)
    (args.out_dir / "report.md").write_text(md, encoding="utf-8")
    print(md)
    print(f"wrote {args.out_dir}/report.md, report.json, per-query.jsonl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
