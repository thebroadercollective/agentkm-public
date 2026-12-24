"""Session 112 lane L-RP — B2: the OFFLINE scorer for the out-of-sample readings on the labelled PK pilot.

PLAN: eval/reports/session-112/lanes/rp/PLAN.txt rev 2 (rows 1-3). REPORT-ONLY (LANE-RULES 11, D-IMPL-278 decision 1):
no verdict, no bar, no ``km.strata_gates`` row — every output is a count or a mean with its n.

Pure: no database, no model. Inputs:

* the CAPTURE (``rp_capture.py capture`` output, JSONL, one row per question): per arm the rerank-pool ids in WIRE
  order, the reranked ``[chunk_id, score]`` list, the tau; per question the chunk metadata (``doc`` = manifest path,
  ``doc_id``, ``char_start``, ``char_end``) for every pooled chunk. No text.
* the FOLDED pack (``oi341_gold_fold.py --keep-off-pair --need-groups`` ``queries.jsonl``): per qid the grade >= 2
  judgments (``doc``, ``char_start``, ``char_end``). The pack holds ONLY grade >= 2 judgments (the fold drops 0/1).
* the MERGED labelling pool (``oi341x_topup.py merge-pool`` output, lane L-PKL) + the need groups: the JUDGED set.
  "Judged irrelevant" vs "never judged" is decided HERE, never by the pack (a chunk absent from the pack may be either).

The hit rule is the harness's (``km.evalx.scoring.retrieval._overlaps``): same ``doc`` and overlapping spans.

Selections (computed from ONE frozen capture; the /ask cutoff and the row-4 selection, reproduced from production):
``head12`` score >= tau then the first ``keep_top``; ``head38`` the same at the ceiling; ``docfirst38``
``km.retrieval.selection.select_document_first`` at the ceiling (no reservations — the kg arm is off in every arm);
``ushuf12`` 12 of the >= tau candidates drawn at random (seeded by qid + arm) — the harm-side known-worse, identical to
``head12`` whenever <= 12 candidates clear tau (PLAN FR1-4); ``fused12`` the first 12 of the WIRE order with no tau
(the no-rerank head; meaningful for ``rrf_truncate`` arms, whose wire order is the fused order).

Recall is reported as a BAND: ``lower`` counts an unjudged selected chunk as irrelevant, ``upper`` as hitting a
not-yet-hit relevant unit (min(n, hits + unjudged) / n — the true maximum); ``exact`` is set ONLY when no selected chunk is unjudged (after the top-up round, every capture-1 selection is
judged by construction). A reading built on ``lower`` alone would charge a deeper pool for chunks nobody judged
(PLAN P-F) — ``exact`` refuses to exist then.
"""

from __future__ import annotations

import hashlib
import random
import statistics
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from uuid import UUID

__all__ = [
    "COMPARISONS",
    "POPULATIONS",
    "BUILTIN_COMPARISONS",
    "QUESTION_SETS",
    "READ_SELECTIONS",
    "ReadingsRegistrar",
    "register_comparison",
    "register_question_set",
    "on_pair",
    "SELECTIONS",
    "build_report",
    "question_sets",
    "agreement",
    "compare",
    "judged_pairs",
    "jitter_set_difference",
    "pool_ceiling",
    "recall_band",
    "relevant_units",
    "select",
    "unit_key_map",
]

SELECTIONS = ("head12", "head38", "docfirst38", "ushuf12", "fused12")
KEEP_TOP = 12
CEILING = 38


# ---------------------------------------------------------------------------
# selections
# ---------------------------------------------------------------------------


def _seeded_rng(qid: str, arm: str) -> random.Random:
    return random.Random(int(hashlib.sha256(f"ushuf|{qid}|{arm}".encode()).hexdigest()[:16], 16))


def select(
    arm_record: Mapping[str, Any],
    chunks: Mapping[str, Mapping[str, Any]],
    *,
    qid: str,
    arm: str,
    keep_top: int = KEEP_TOP,
    ceiling: int = CEILING,
    tau: float | None = None,
) -> dict[str, list[str]]:
    """Every named selection of one arm's frozen capture (chunk ids, rerank order unless named otherwise).

    ``tau`` (session 113, owner ruling R-113-9) re-selects the FROZEN reranker scores at another cutoff (e.g. the shipped
    Qwen3 tau 0.50 on a capture taken at 0.10): legitimate offline because the scores are recorded; None = the tau the
    capture recorded (the session-112 behaviour, byte for byte)."""
    from km.retrieval.selection import select_document_first
    from km.retrieval.types import RerankedCandidate

    tau = float(arm_record["tau"]) if tau is None else float(tau)
    reranked = [(str(c), float(s)) for c, s in arm_record["reranked"]]
    eligible = [c for c, s in reranked if s >= tau]
    ushuf = list(eligible)
    if len(ushuf) > keep_top:
        ushuf = _seeded_rng(qid, arm).sample(ushuf, keep_top)
    cands = [RerankedCandidate(chunk_id=UUID(c), rerank_score=s) for c, s in reranked]
    doc_of = {UUID(c): UUID(str(chunks[c]["doc_id"])) for c in eligible}
    docfirst, _adm = select_document_first(cands, tau=tau, ceiling=ceiling, doc_of=doc_of)
    return {
        "head12": eligible[:keep_top],
        "head38": eligible[:ceiling],
        "docfirst38": [str(r.chunk_id) for r in docfirst],
        "ushuf12": ushuf,
        "fused12": [str(c) for c in arm_record["wire"][:keep_top]],
    }


# ---------------------------------------------------------------------------
# judged set and relevance
# ---------------------------------------------------------------------------


def unit_key_map(need_groups: Mapping[str, list[str]]) -> dict[str, str]:
    """qid -> the labelling-pool row key (a paired question's NEED unit; itself otherwise)."""
    return {q: unit for unit, qids in need_groups.items() for q in qids}


def judged_pairs(
    merged_pool: Iterable[Mapping[str, Any]], need_groups: Mapping[str, list[str]]
) -> set[tuple[str, str]]:
    """``(qid, chunk_id)`` pairs some labelling round graded, expanded from need-unit rows to member qids."""
    members: dict[str, list[str]] = {u: list(q) for u, q in need_groups.items()}
    out: set[tuple[str, str]] = set()
    for row in merged_pool:
        key = str(row["qid"])
        qids = members.get(key) or list(row.get("member_qids") or []) or [key]
        for c in row.get("candidates", []):
            for q in qids:
                out.add((str(q), str(c["chunk_id"])))
    return out


POPULATIONS = ("on_pair", "all_judged")


def on_pair(pair: str | None, judgment: Mapping[str, Any]) -> bool:
    """The HARNESS predicate (``km.evalx.scoring.retrieval._on_pair``, the OI-385 fold rule at score time), called on
    the fold's stamps (``doc_language`` / ``chunk_kind``) — never re-spelled here (Fable branch r1 MINOR 1)."""
    from types import SimpleNamespace
    from typing import cast

    from km.evalx.scoring.retrieval import _on_pair

    # _on_pair reads query.pair, judgment.chunk_kind and judgment.doc_language only; the stand-ins carry exactly those
    q = SimpleNamespace(pair=str(pair or ""))
    j = SimpleNamespace(
        doc_language=judgment.get("doc_language"), chunk_kind=judgment.get("chunk_kind")
    )
    return bool(_on_pair(cast(Any, q), cast(Any, j)))


def relevant_units(
    item: Mapping[str, Any], min_grade: int = 2, *, population: str = "all_judged"
) -> list[dict[str, Any]]:
    """grade >= ``min_grade`` judgments of one pack item, over a NAMED population: ``all_judged`` (every kept
    judgment of a --keep-off-pair pack) or ``on_pair`` (the harness's per-pair recall population)."""
    if population not in POPULATIONS:
        raise ValueError(f"unknown population {population!r}; expected one of {POPULATIONS}")
    units = [dict(j) for j in item.get("judgments", []) if int(j.get("grade", 0)) >= min_grade]
    if population == "on_pair":
        units = [j for j in units if on_pair(item.get("pair"), j)]
    return units


def _overlaps(c: Mapping[str, Any], j: Mapping[str, Any]) -> bool:
    return (
        c.get("doc") is not None
        and c.get("doc") == j.get("doc")
        and max(int(c["char_start"]), int(j["char_start"]))
        < min(int(c["char_end"]), int(j["char_end"]))
    )


def recall_band(
    qid: str,
    selected: list[str],
    units: list[Mapping[str, Any]],
    chunks: Mapping[str, Mapping[str, Any]],
    judged: set[tuple[str, str]],
) -> dict[str, Any]:
    """Recall of ``selected`` over the relevant units, as a band over the unjudged selected chunks."""
    cands = [chunks[c] for c in selected]
    hits = sum(1 for u in units if any(_overlaps(c, u) for c in cands))
    unjudged = sum(1 for c in selected if (qid, c) not in judged)
    n = len(units)
    lower = hits / n if n else None
    # the true maximum under "every unjudged selected chunk is relevant": at most n units can be hit (MINOR 2)
    upper = min(n, hits + unjudged) / n if n else None
    return {
        "n_relevant": n,
        "hits": hits,
        "n_selected": len(selected),
        "unjudged_selected": unjudged,
        "lower": lower,
        "upper": upper,
        "exact": lower if unjudged == 0 else None,
    }


def pool_ceiling(
    qid: str,
    pool: list[str],
    units: list[Mapping[str, Any]],
    chunks: Mapping[str, Mapping[str, Any]],
    judged: set[tuple[str, str]],
) -> dict[str, Any]:
    """recall@sel <= pool recall; over a partly-judged pool that is a LOWER bound (PLAN FR1-7), so the unjudged
    member count rides beside it."""
    band = recall_band(qid, pool, units, chunks, judged)
    return {
        "pool_recall_lower_bound": band["lower"],
        "unjudged_in_pool": band["unjudged_selected"],
        "pool_size": len(pool),
    }


# ---------------------------------------------------------------------------
# comparisons
# ---------------------------------------------------------------------------


def compare(
    a: Mapping[str, Mapping[str, Any]],
    b: Mapping[str, Mapping[str, Any]],
    qids: Iterable[str],
    *,
    field: str = "exact",
) -> dict[str, Any]:
    """Per-question ``a - b`` on one band field: better / worse / equal counts, mean delta, n, and the questions
    that could not be read (a None on either side — e.g. an unjudged selection under ``exact``)."""
    better = worse = equal = 0
    deltas: list[float] = []
    unreadable: list[str] = []
    better_ids: list[str] = []
    worse_ids: list[str] = []
    for q in qids:
        x, y = a.get(q, {}).get(field), b.get(q, {}).get(field)
        if x is None or y is None:
            unreadable.append(q)
            continue
        d = float(x) - float(y)
        deltas.append(d)
        if d > 0:
            better += 1
            better_ids.append(q)
        elif d < 0:
            worse += 1
            worse_ids.append(q)
        else:
            equal += 1
    return {
        "n": len(deltas),
        "better": better,
        "worse": worse,
        "equal": equal,
        "mean_delta": statistics.fmean(deltas) if deltas else None,
        "better_ids": better_ids,
        "worse_ids": worse_ids,
        "unreadable": unreadable,
        "field": field,
    }


def jitter_set_difference(a: list[str], b: list[str]) -> int:
    """|A symmetric-difference B| of two selected sets (R2-jitter; no labels needed)."""
    return len(set(a) ^ set(b))


def agreement(
    relabels: Iterable[Mapping[str, Any]], original: Mapping[tuple[str, str], int]
) -> dict[str, Any]:
    """The blind re-label sample (PLAN FR1-6) against the grades the pilot already holds: exact-grade and
    relevant/not-relevant (grade >= 2) agreement over the pairs both sides graded."""
    n = exact = binary = 0
    missing = 0
    for r in relabels:
        key = (str(r["qid"]), str(r["chunk_id"]))
        if key not in original:
            missing += 1
            continue
        g0, g1 = int(original[key]), int(r["grade"])
        n += 1
        exact += int(g0 == g1)
        binary += int((g0 >= 2) == (g1 >= 2))
    return {
        "n": n,
        "exact_agreement": exact / n if n else None,
        "relevant_agreement": binary / n if n else None,
        "relabels_without_original_grade": missing,
    }


# ---------------------------------------------------------------------------
# the named readings (PLAN rev 2 rows 1-3) and the CLI
# ---------------------------------------------------------------------------

CROSS_PAIRS = ("en-zh", "zh-en", "en-es", "es-en")
SAME_PAIRS = ("es-es", "zh-zh")
DISPLACE_PAIRS = ("en-de",)

#: (name, arm_a, selection_a, arm_b, selection_b, question set)
COMPARISONS: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("RC1_U12_vs_T", "U", "head12", "T", "head12", "all"),
    ("RC2_UDF_vs_T", "U", "docfirst38", "T", "head12", "all"),
    ("RC2_UDF_vs_TDF", "U", "docfirst38", "T", "docfirst38", "all"),
    ("RC3_U12_vs_d25", "U", "head12", "d25", "head12", "all"),
    ("RC3_U12_vs_Ushuf_gt12", "U", "head12", "U", "ushuf12", "u_gt12"),
    ("RC_U38_vs_T38", "U", "head38", "T", "head38", "all"),
    ("R2gain_K2u_vs_K0u", "K2u", "head12", "U", "head12", "cross"),
    ("R2harm_K2u_vs_K0u", "K2u", "head12", "U", "head12", "same"),
    ("R2displace_K2u_vs_K0u", "K2u", "head12", "U", "head12", "displace"),
    ("R2remedy_K2q5_vs_K0u_cross", "K2q5", "head12", "U", "head12", "cross"),
    ("R2remedy_K2q5_vs_K0u_same", "K2q5", "head12", "U", "head12", "same"),
    ("R2remedy_K2q5_vs_K0u_displace", "K2q5", "head12", "U", "head12", "displace"),
    ("R2remedy_K2q5_vs_K2u_all", "K2q5", "head12", "K2u", "head12", "all"),
    ("R2d_K2u_vs_KNear_cross", "K2u", "head12", "KNear", "head12", "cross"),
    ("R2d_KNear_vs_K0u_gt12", "KNear", "head12", "U", "head12", "u_gt12"),
    ("R2d_KRand_vs_K0u_cross", "KRand", "head12", "U", "head12", "cross"),
    ("R2d_KRand_vs_K0u_gt12", "KRand", "head12", "U", "head12", "u_gt12"),
    ("R7_T_rerank_vs_fused12", "T", "head12", "T", "fused12", "all"),
    ("RC_T10_vs_T", "T10", "head12", "T", "head12", "all"),
    # against the SHIPPED km.toml pool (R-110-8 applied on km.toml: T10 = today's pool on the instrument path) — Fable r1
    # on the merged reading, MAJOR 1 / MINOR 5-6
    ("X_U12_vs_T10", "U", "head12", "T10", "head12", "all"),
    ("X_UDF_vs_T10", "U", "docfirst38", "T10", "head12", "all"),
    ("X_K2u_vs_T10", "K2u", "head12", "T10", "head12", "all"),
    ("X_UDF_vs_U12", "U", "docfirst38", "U", "head12", "all"),
    ("X_UDF_vs_U12_gt12", "U", "docfirst38", "U", "head12", "u_gt12"),
    ("X_TDF_vs_T", "T", "docfirst38", "T", "head12", "all"),
    ("X_UDF_vs_T10DF", "U", "docfirst38", "T10", "docfirst38", "all"),
    ("X_U38_vs_T10_38", "U", "head38", "T10", "head38", "all"),
    # the stacking stages not already named above (T -> T10 is RC_T10_vs_T; T10 -> U12 is X_U12_vs_T10)
    ("X_K2u_vs_U12_all", "K2u", "head12", "U", "head12", "all"),
    ("X_KNear_vs_U12_all", "KNear", "head12", "U", "head12", "all"),
)


def _read_selections() -> frozenset[tuple[str, str]]:
    return frozenset(
        {(a, sa) for _n, a, sa, _b, _sb, _q in COMPARISONS}
        | {(b, sb) for _n, _a, _sa, b, sb, _q in COMPARISONS}
        | {("T", "head12"), ("T", "fused12")}
    )


#: every (arm, selection) SOME named reading consumes: the comparisons above + the zh/es descriptive T lines. The top-up
#: requests are restricted to these (Fable branch r1 NIT 11): a union arm's fused12 or a K2 arm's head38 feeds no reading,
#: and labelling it would only inflate the round. RECOMPUTED by every ``register_comparison`` (rebinding, never mutating;
#: ``rp_topup_requests`` imports the name at call time, after the plugins registered).
READ_SELECTIONS: frozenset[tuple[str, str]] = _read_selections()

#: extra named question sets (session 113 fold 6): name -> predicate(capture row) -> bool; the built-in five
#: (all / cross / same / displace / u_gt12) are computed exactly as before and can never be shadowed
QUESTION_SETS: dict[str, Callable[[Mapping[str, Any]], bool]] = {}
_BUILTIN_SETS = ("all", "cross", "same", "displace", "u_gt12")


def register_comparison(name: str, a: str, sa: str, b: str, sb: str, qset: str) -> None:
    """Append one named reading (a plugin's; the s112 tuple's order and entries are untouched). Duplicate name refuses;
    an unknown selection refuses."""
    global COMPARISONS, READ_SELECTIONS
    if any(n == name for n, *_ in COMPARISONS):
        raise ValueError(f"comparison {name!r} is already registered")
    for sel in (sa, sb):
        if sel not in SELECTIONS:
            raise ValueError(f"selection {sel!r} not in {SELECTIONS}")
    if qset not in _BUILTIN_SETS and qset not in QUESTION_SETS:
        # seam review r1 NIT 6: an unknown set would only fail later, inside build_report (register the set FIRST)
        raise ValueError(
            f"question set {qset!r} is neither built in {_BUILTIN_SETS} nor registered"
        )
    COMPARISONS = (*COMPARISONS, (name, a, sa, b, sb, qset))
    READ_SELECTIONS = _read_selections()


def register_question_set(name: str, predicate: Callable[[Mapping[str, Any]], bool]) -> None:
    if name in _BUILTIN_SETS or name in QUESTION_SETS:
        raise ValueError(f"question set {name!r} is already defined")
    QUESTION_SETS[name] = predicate


class ReadingsRegistrar:
    """What a plugin's ``register_readings(reg)`` receives (the plugin never imports this module)."""

    register_comparison = staticmethod(register_comparison)
    register_question_set = staticmethod(register_question_set)
    SELECTIONS = SELECTIONS
    CROSS_PAIRS = CROSS_PAIRS
    SAME_PAIRS = SAME_PAIRS
    DISPLACE_PAIRS = DISPLACE_PAIRS


def question_sets(
    capture: list[Mapping[str, Any]], *, tau: float | None = None
) -> dict[str, list[str]]:
    """The named question sets, from the capture itself (pair labels; U's own >= tau count for the Ushuf rule)."""
    by: dict[str, list[str]] = {"all": [], "cross": [], "same": [], "displace": [], "u_gt12": []}
    for row in capture:
        q, pair = str(row["qid"]), str(row.get("pair"))
        by["all"].append(q)
        if pair in CROSS_PAIRS:
            by["cross"].append(q)
        elif pair in SAME_PAIRS:
            by["same"].append(q)
        elif pair in DISPLACE_PAIRS:
            by["displace"].append(q)
        u = row["arms"].get("U")
        if (
            u is not None
            and sum(
                1 for _c, s in u["reranked"] if float(s) >= float(u["tau"] if tau is None else tau)
            )
            > KEEP_TOP
        ):
            by["u_gt12"].append(q)
    for name, pred in QUESTION_SETS.items():
        by[name] = [str(row["qid"]) for row in capture if pred(row)]
    return by


def build_report(
    capture: list[Mapping[str, Any]],
    pack: list[Mapping[str, Any]],
    merged_pool: list[Mapping[str, Any]],
    need_groups: Mapping[str, list[str]],
    *,
    field: str = "exact",
    population: str = "all_judged",
    pilot_pool: list[Mapping[str, Any]] | None = None,
    tau: float | None = None,
) -> dict[str, Any]:
    """Every named reading of PLAN rev 2 as counts with their n, over ONE named population — no verdict word.

    ``pilot_pool`` (the per-question pool.jsonl) supplies the translate-and-replace known-worse ``s_rr_kw`` as a
    MEMBERSHIP ranking (the chunks whose pool ``sources`` carry the slot; its top-10 as pooled — no rerank capture),
    read beside T.head12 / T.fused12 in the zh/es descriptive lines (PLAN row 3 comparator (ii); MINOR 4)."""
    judged = judged_pairs(merged_pool, need_groups)
    items = {str(i["id"]): i for i in pack}
    pair_of = {str(r["qid"]): str(r.get("pair")) for r in capture}
    bands: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    ceilings: dict[str, list[dict[str, Any]]] = {}
    sizes: dict[str, dict[str, list[int]]] = {}
    docs_in_context: dict[str, list[int]] = {}
    jitter: dict[str, int] = {}
    unscored: list[str] = []
    #: (qid, arm) -> the tau the capture RECORDED for that arm (the cross-tau guard below)
    arm_tau: dict[tuple[str, str], float] = {}
    for row in capture:
        q = str(row["qid"])
        item = items.get(q)
        if item is None:
            unscored.append(
                q
            )  # unanchored in the fold (no grade >= 2 judgment) — listed, never scored
            continue
        units = relevant_units(item, population=population)
        sels_by_arm = {}
        for arm, rec in row["arms"].items():
            arm_tau[(q, arm)] = float(rec["tau"])
            sels = select(rec, row["chunks"], qid=q, arm=arm, tau=tau)
            sels_by_arm[arm] = sels
            for name, ids in sels.items():
                bands.setdefault((arm, name), {})[q] = recall_band(
                    q, ids, units, row["chunks"], judged
                )
                sizes.setdefault(f"{arm}.{name}", {}).setdefault("n", []).append(len(ids))
            ceilings.setdefault(arm, []).append(
                pool_ceiling(q, list(rec["wire"]), units, row["chunks"], judged)
            )
            for name in ("head12", "docfirst38"):
                docs_in_context.setdefault(f"{arm}.{name}", []).append(
                    len({row["chunks"][c]["doc_id"] for c in sels[name]})
                )
        if "K2u" in sels_by_arm and "K2u-w0" in sels_by_arm:
            jitter[q] = jitter_set_difference(
                sels_by_arm["K2u"]["head12"], sels_by_arm["K2u-w0"]["head12"]
            )
    for prow in pilot_pool or []:
        q = str(prow["qid"])
        if q not in items or q not in pair_of:
            continue
        kw = [c for c in prow.get("candidates", []) if "s_rr_kw" in (c.get("sources") or [])]
        if not kw:
            continue  # a PARTIAL ranking: read over the questions that carry it
        meta = {str(c["chunk_id"]): c for c in kw}
        bands.setdefault(("pilot", "s_rr_kw10"), {})[q] = recall_band(
            q, list(meta), relevant_units(items[q], population=population), meta, judged
        )
    qsets = question_sets([r for r in capture if str(r["qid"]) in items], tau=tau)
    comparisons: dict[str, Any] = {}
    for name, a, sa, b, sb, qset in COMPARISONS:
        if (a, sa) not in bands or (b, sb) not in bands:
            comparisons[name] = {"absent": "arm not captured"}
            continue
        qids = qsets[qset]
        if tau is None:
            # session 113 (lane L-KW branch review r1 MAJOR 1): each arm selects at its OWN recorded tau, so a
            # contrast between arms captured at DIFFERENT taus compares two cutoffs, not two arms — UNREADABLE, never
            # scored. Pass ``tau`` to re-select both sides of the frozen scores at one cutoff instead.
            cross = sorted(
                q
                for q in qids
                if (q, a) in arm_tau and (q, b) in arm_tau and arm_tau[(q, a)] != arm_tau[(q, b)]
            )
            if cross:
                comparisons[name] = {
                    "question_set": qset,
                    "unreadable": "cross-tau",
                    "cross_tau_questions": cross,
                    "taus": sorted(
                        {arm_tau[(q, a)] for q in cross} | {arm_tau[(q, b)] for q in cross}
                    ),
                }
                continue
        entry = {
            "question_set": qset,
            "pooled": compare(bands[(a, sa)], bands[(b, sb)], qids, field=field),
        }
        entry["by_pair"] = {
            p: compare(
                bands[(a, sa)], bands[(b, sb)], [q for q in qids if pair_of[q] == p], field=field
            )
            for p in sorted({pair_of[q] for q in qids})
        }
        comparisons[name] = entry
    per_pair_mean: dict[str, dict[str, Any]] = {}
    for (arm, name), by_q in sorted(bands.items()):
        if (arm, name) not in (("T", "head12"), ("T", "fused12"), ("pilot", "s_rr_kw10")):
            continue
        for p in sorted(set(pair_of.values())):
            vals = [by_q[q][field] for q in by_q if pair_of[q] == p and by_q[q][field] is not None]
            per_pair_mean.setdefault(f"{arm}.{name}", {})[p] = {
                "n": len(vals),
                "mean": statistics.fmean(vals) if vals else None,
            }
    return {
        "report_only": True,
        "field": field,
        "population": population,
        **({"tau_override": tau} if tau is not None else {}),
        "question_sets": {k: len(v) for k, v in qsets.items()},
        "unscored_unanchored": unscored,
        "flagged_questions": {str(r["qid"]): r.get("flags") for r in capture if r.get("flags")},
        "comparisons": comparisons,
        "unjudged_selected": {
            f"{arm}.{name}": sum(b["unjudged_selected"] for b in by_q.values())
            for (arm, name), by_q in sorted(bands.items())
        },
        "pool_ceilings_lower_bound": {
            arm: {
                "mean_pool_recall_lower_bound": statistics.fmean(
                    [
                        c["pool_recall_lower_bound"]
                        for c in cs
                        if c["pool_recall_lower_bound"] is not None
                    ]
                )
                if any(c["pool_recall_lower_bound"] is not None for c in cs)
                else None,
                "unjudged_in_pool_sum": sum(c["unjudged_in_pool"] for c in cs),
                "pool_size_sum": sum(c["pool_size"] for c in cs),
            }
            for arm, cs in sorted(ceilings.items())
        },
        "selection_sizes": {
            k: {"sum": sum(v["n"]), "max": max(v["n"]), "mean": statistics.fmean(v["n"])}
            for k, v in sorted(sizes.items())
        },
        "docs_in_context_mean": {
            k: statistics.fmean(v) for k, v in sorted(docs_in_context.items())
        },
        "r2_jitter_head12_set_difference": {"per_question": jitter, "sum": sum(jitter.values())},
        "zh_es_descriptive_T": per_pair_mean,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    from pathlib import Path

    def _jl(p: Path) -> list[dict[str, Any]]:
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]

    ap = argparse.ArgumentParser(description="L-RP offline readings (report-only)")
    ap.add_argument("--capture", type=Path, required=True)
    ap.add_argument("--pack", type=Path, required=True, help="the folded queries.jsonl")
    ap.add_argument(
        "--merged-pool", type=Path, required=True, help="oi341x_topup.py merge-pool output"
    )
    ap.add_argument("--need-groups", type=Path, required=True)
    ap.add_argument("--field", choices=("exact", "lower", "upper"), default="exact")
    ap.add_argument("--relabel-records", type=Path, help="rp_topup_requests.py split --relabel-out")
    ap.add_argument(
        "--silver",
        type=Path,
        help="the pilot's graded silver (original grades for the relabel sample)",
    )
    ap.add_argument(
        "--reference-agreement", type=float, help="the pilot's own pass-1/pass-2 agreement, by key"
    )
    ap.add_argument(
        "--reference-key", default=None, help="where --reference-agreement was read (file:key)"
    )
    ap.add_argument(
        "--pilot-pool", type=Path, help="the per-question pool.jsonl (s_rr_kw membership)"
    )
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    inputs = (
        _jl(args.capture),
        _jl(args.pack),
        _jl(args.merged_pool),
        json.loads(args.need_groups.read_text(encoding="utf-8")),
    )
    pilot = _jl(args.pilot_pool) if args.pilot_pool else None
    by_pop = {
        pop: build_report(*inputs, field=args.field, population=pop, pilot_pool=pilot)
        for pop in POPULATIONS
    }
    report: dict[str, Any] = {"report_only": True, "populations": by_pop}
    report["question_sets"] = by_pop["all_judged"]["question_sets"]
    report["unscored_unanchored"] = by_pop["all_judged"]["unscored_unanchored"]
    if args.relabel_records and args.silver:
        original = {(str(r["qid"]), str(r["chunk_id"])): int(r["grade"]) for r in _jl(args.silver)}
        report["relabel_agreement"] = agreement(_jl(args.relabel_records), original)
        report["relabel_agreement"]["reference"] = {
            "value": args.reference_agreement,
            "key": args.reference_key,
        }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {"questions": report["question_sets"], "unscored": len(report["unscored_unanchored"])}
        )
    )
    return 0


def load_plugins(registrar: Any = ReadingsRegistrar, directory: Any = None) -> list[str]:
    """Every ``rp_arms_*.py`` in ``directory`` (default: beside this file; sorted) that defines
    ``register_readings(reg)`` registers here — the same plugin files rp_capture loads for ``register_arms`` (a plugin
    never imports either host)."""
    import importlib
    import sys
    from pathlib import Path

    here = Path(directory) if directory is not None else Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    loaded: list[str] = []
    for f in sorted(here.glob("rp_arms_*.py")):
        fn = getattr(importlib.import_module(f.stem), "register_readings", None)
        if fn is not None:
            fn(registrar)
            loaded.append(f.stem)
    return loaded


#: the BUILT-IN comparison / question-set registries, snapshotted BEFORE any plugin loads (seam review r1 MINOR 4)
BUILTIN_COMPARISONS: tuple[tuple[str, str, str, str, str, str], ...] = COMPARISONS
BUILTIN_QUESTION_SETS: dict[str, Callable[[Mapping[str, Any]], bool]] = dict(QUESTION_SETS)
PLUGINS_LOADED: list[str] = load_plugins()


if __name__ == "__main__":
    import sys

    # seam review r1 NIT 5: a plugin that imported the host created a SECOND module copy and registered into it
    if "rp_readings" in sys.modules:
        raise SystemExit(
            "REFUSED: a plugin imported rp_readings (the host); plugins receive a registrar and never import it"
        )
    raise SystemExit(main())
