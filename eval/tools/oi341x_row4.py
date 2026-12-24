"""OI-512 / PK PLAN rev 3 row 4 — the OFFLINE cross-language scorer over the folded pilot gold.

Report-only (LANE-RULES 11, D-IMPL-278 decision 1): no verdict, no bar, no ``km.strata_gates`` row.
Pure: no database, no model. Reads the FOLDED pack (``oi341_gold_fold.py --keep-off-pair
--need-groups`` output ``queries.jsonl``: need units already expanded, every judgment stamped with
``chunk_language`` / ``doc_language`` / ``chunk_kind``) and one or more candidate RANKINGS.

Rankings are always NAMED (the session-81 trap 15). The offline candidate run that exists for the
pilot is the frozen per-question pool's per-candidate ``sources`` (the p05 approach — a source's
TOP-10 MEMBERSHIP, which is all recall@10 reads): ``fused_before_rerank`` = ``fused_a`` (PREREG-oi341
rule 6), ``after_rerank`` = ``s_rr`` (the point path's own reranked top-10), the pilot-only
KNOWN-WORSE ``known_worse_translate_replace`` = ``s_rr_kw``, and the wiring checks ``fts_only`` /
``dense_text_only``. An external run (``--run``, JSONL ``{qid, ranking, candidates: [{chunk_id, doc,
char_start, char_end}]}``) is scored the same way.

The HIT RULE is the harness's (``km.evalx.scoring.retrieval``): a candidate hits a judgment iff same
``doc`` and ``max(start) < min(end)``; parity with ``recall_at_k`` is pinned by test. A query absent
from a ranking scores as an EMPTY result (the harness rule) — except the PARTIAL rankings
(``s_rr_kw`` exists only for cross-language queries), which are read over the queries they carry.

Readings (definitions: PK PLAN rev 3 row 4, PREREG-oi341x §7):

``cells``   R@k(q, L) = hit relevant units of chunk language L / relevant units of L, macro over
            queries with >= 1 unit of L, per (query language -> chunk language), with the per-query
            CEILING min(1, k / n_L) (the (c) the plan owes: a cell with more than k relevant units
            cannot reach 1). R1 = the en row; R3 = en->{en, ru, zh, es} beside the en->de control.
``r2``      the PAIRED gap G(unit) = R@k(en question) - R@k(L question) over the need unit's SHARED
            relevant set (all languages; an on-pair variant beside it), sign split + mean.
``r7``      D(q) = R_same - R_other within one question: same = relevant units in the query
            language, other = units in another KNOWN language; ``und`` / ``mixed`` / unlabelled and
            ``chunk_kind == visual`` units are excluded from BOTH sides. Read only where both sides
            are non-empty. Every summary carries n, the sign split, the n_same / n_other
            distributions and the share of n_other = 1 (the 1/n granularity). Variants: grade-3-only;
            ``und`` attributed to the judgment's DOCUMENT language (the und-asymmetry sensitivity);
            both collapse rules.
``twins``   ``collapse="none"``: one unit per judgment (the harness's granularity).
            ``collapse="family_language"``: one unit per (acquisition family — or the document when it
            has none — x chunk language), hit if ANY member is in the first k; applied to EVERY
            document so both sides share one granularity, and a second copy of a family in one
            language (the kernel zh-sources + zh-scan-converted twins) cannot double that side.
            ⚠ This is COARSER than the plan's "one unit per aligned passage": no alignment rule
            exists in code (scan twins are OCR text, so text equality fails, and a text-similarity
            aligner would owe its own measured failure rate). It is a named parameter; both rules
            are always reported side by side.
``echo``    for family-seeded queries, D is averaged per SEED SIDE (the seed document's language);
            with two sides the echo-balanced D is the mean of the side means and the echo estimate
            is (query-language side) - (other side). One side only -> null with n by side.
``known_worse``  the translate-and-replace arm vs ``after_rerank``, per query with a target:
            delta R_target and delta R_nontarget; predicted direction = the arm moves recall TOWARD
            its target (delta_target - delta_nontarget > 0). Reported with the paired SD of that
            shift — "moves by more than the pilot's own paired spread" is read off it, not asserted.

Families: ``oi341x_draw.family_keys`` over the corpus manifest (acquisition identity; never
re-spelled here). A report never carries corpus text — per-query rows are keyed by qid only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

__all__ = [
    "COLLAPSE_RULES",
    "DEFAULT_RANKINGS",
    "build_report",
    "cells",
    "echo_balance",
    "main",
    "paired_d_diff",
    "pair_recall",
    "r2_gaps",
    "r7_per_query",
    "r7_summary",
    "rankings_from_pool",
    "target_shift",
]

COLLAPSE_RULES = ("none", "family_language")

#: ranking name -> the pool ``sources`` value whose top-10 membership IS that ranking's first 10.
DEFAULT_RANKINGS = {
    "fused_before_rerank": "fused_a",
    "after_rerank": "s_rr",
    "known_worse_translate_replace": "s_rr_kw",
    "fts_only": "fts_or_relaxed",
    "dense_text_only": "dense_text",
}
#: rankings a pool carries for SOME queries only — read over the queries they carry.
PARTIAL_RANKINGS = frozenset({"known_worse_translate_replace"})

#: chunk languages that cannot be a side of the R7 reading (OI-385's unlabelled class + None).
UNKNOWN_LANGUAGES = frozenset({"", "und", "mixed"})

Candidate = Mapping[str, Any]
Run = Mapping[str, list[Candidate]]


# ---------------------------------------------------------------------------
# units and hits
# ---------------------------------------------------------------------------


def _overlaps(c: Candidate, j: Mapping[str, Any]) -> bool:
    """The harness hit rule (``km.evalx.scoring.retrieval._overlaps``)."""
    return c.get("doc") == j.get("doc") and max(int(c["char_start"]), int(j["char_start"])) < min(
        int(c["char_end"]), int(j["char_end"])
    )


def _language(j: Mapping[str, Any], und_by_document: bool) -> str | None:
    lang = j.get("chunk_language")
    if und_by_document and lang == "und":
        return j.get("doc_language")
    return lang


def _units(
    judgments: Iterable[Mapping[str, Any]],
    *,
    family_of: Mapping[str, str],
    collapse: str,
    min_grade: int = 2,
    und_by_document: bool = False,
) -> list[dict[str, Any]]:
    if collapse not in COLLAPSE_RULES:
        raise ValueError(f"unknown collapse rule {collapse!r}; expected one of {COLLAPSE_RULES}")
    units: dict[Any, dict[str, Any]] = {}
    for i, j in enumerate(judgments):
        if int(j.get("grade", 0)) < min_grade:
            continue
        lang = _language(j, und_by_document)
        visual = j.get("chunk_kind") == "visual"
        if collapse == "none":
            key: Any = i
        else:
            doc = str(j.get("doc"))
            key = (family_of.get(doc, doc), lang, visual)
        unit = units.setdefault(key, {"language": lang, "visual": visual, "members": []})
        unit["members"].append(j)
    return list(units.values())


def _hit(unit: Mapping[str, Any], cands: list[Candidate]) -> bool:
    return any(_overlaps(c, j) for c in cands for j in unit["members"])


def _top(run: Run, qid: str, k: int) -> list[Candidate]:
    return list(run.get(qid) or [])[:k]


def _recall(units: list[dict[str, Any]], cands: list[Candidate]) -> float | None:
    if not units:
        return None
    return sum(_hit(u, cands) for u in units) / len(units)


def pair_recall(item: Mapping[str, Any], cands: list[Candidate], *, k: int) -> float | None:
    """Per-query PAIR recall@k, uncollapsed — the harness's ``recall_at_k`` (parity by test)."""
    _, sep, expected = str(item.get("pair", "")).partition("-")
    relevant = []
    for j in item.get("judgments", []):
        if int(j.get("grade", 0)) < 2:
            continue
        on_pair = (
            not sep
            or not expected
            or j.get("chunk_kind") == "visual"
            or j.get("doc_language") is None
            or j.get("doc_language") == expected
        )
        if on_pair:
            relevant.append(j)
    if not relevant:
        return None
    top = cands[:k]
    return sum(any(_overlaps(c, j) for c in top) for j in relevant) / len(relevant)


# ---------------------------------------------------------------------------
# readings
# ---------------------------------------------------------------------------


def _mean(xs: list[float]) -> float | None:
    return round(statistics.fmean(xs), 4) if xs else None


def cells(
    pack: list[Mapping[str, Any]],
    run: Run,
    *,
    family_of: Mapping[str, str],
    k: int = 10,
    collapse: str = "none",
    min_grade: int = 2,
) -> dict[str, dict[str, Any]]:
    """Per (query language -> chunk language) cell recall@k with its per-query ceiling."""
    acc: dict[str, dict[str, Any]] = {}
    for item in pack:
        qid = str(item["id"])
        units = _units(
            item.get("judgments", []), family_of=family_of, collapse=collapse, min_grade=min_grade
        )
        top = _top(run, qid, k)
        by_lang: dict[str, list[dict[str, Any]]] = {}
        for u in units:
            by_lang.setdefault(str(u["language"]), []).append(u)
        for lang, us in by_lang.items():
            cell = acc.setdefault(f"{item['language']}->{lang}", {"per_query": {}, "ceil": []})
            cell["per_query"][qid] = _recall(us, top)
            cell["ceil"].append(min(1.0, k / len(us)))
    out: dict[str, dict[str, Any]] = {}
    for name in sorted(acc):
        per_query = acc[name]["per_query"]
        out[name] = {
            "queries": len(per_query),
            "mean_recall": _mean([v for v in per_query.values() if v is not None]),
            "ceiling": _mean(acc[name]["ceil"]),
            "per_query": {
                q: (round(v, 4) if v is not None else None) for q, v in per_query.items()
            },
        }
    return out


def r7_per_query(
    pack: list[Mapping[str, Any]],
    run: Run,
    *,
    family_of: Mapping[str, str],
    k: int = 10,
    collapse: str = "none",
    min_grade: int = 2,
    und_by_document: bool = False,
) -> dict[str, dict[str, Any]]:
    """D(q) = R_same - R_other per question (only where both sides exist)."""
    out: dict[str, dict[str, Any]] = {}
    for item in pack:
        qid, qlang = str(item["id"]), str(item["language"])
        units = _units(
            item.get("judgments", []),
            family_of=family_of,
            collapse=collapse,
            min_grade=min_grade,
            und_by_document=und_by_document,
        )
        usable = [
            u
            for u in units
            if not u["visual"]
            and u["language"] not in UNKNOWN_LANGUAGES
            and u["language"] is not None
        ]
        same = [u for u in usable if u["language"] == qlang]
        other = [u for u in usable if u["language"] != qlang]
        if not same or not other:
            continue
        top = _top(run, qid, k)
        r_same = _recall(same, top) or 0.0
        r_other = _recall(other, top) or 0.0
        out[qid] = {
            "pair": item.get("pair"),
            "query_language": qlang,
            "n_same": len(same),
            "n_other": len(other),
            "other_languages": sorted({str(u["language"]) for u in other}),
            "R_same": round(r_same, 4),
            "R_other": round(r_other, 4),
            "D": round(r_same - r_other, 4),
            # (c) per query: the reachable range at this k and these unit counts
            "D_max": round(min(1.0, k / len(same)), 4),
            "D_min": round(-min(1.0, k / len(other)), 4),
        }
    return out


def r7_summary(per_query: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    ds = [float(r["D"]) for r in per_query.values()]
    by_pair: dict[str, list[float]] = {}
    for r in per_query.values():
        by_pair.setdefault(str(r["pair"]), []).append(float(r["D"]))
    return {
        "n_queries": len(ds),
        "mean_D": _mean(ds),
        "median_D": round(statistics.median(ds), 4) if ds else None,
        "min_D": min(ds) if ds else None,
        "max_D": max(ds) if ds else None,
        "sign_split": {
            "positive": sum(d > 0 for d in ds),
            "zero": sum(d == 0 for d in ds),
            "negative": sum(d < 0 for d in ds),
        },
        "share_n_other_eq_1": (
            round(sum(r["n_other"] == 1 for r in per_query.values()) / len(ds), 4) if ds else None
        ),
        "n_same_distribution": dict(
            sorted(Counter(r["n_same"] for r in per_query.values()).items())
        ),
        "n_other_distribution": dict(
            sorted(Counter(r["n_other"] for r in per_query.values()).items())
        ),
        "by_pair": {p: {"n": len(v), "mean_D": _mean(v)} for p, v in sorted(by_pair.items())},
    }


def paired_d_diff(
    a: Mapping[str, Mapping[str, Any]], b: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """Per query D(b) - D(a) over the queries both readings carry."""
    common = sorted(set(a) & set(b))
    diffs = [float(b[q]["D"]) - float(a[q]["D"]) for q in common]
    return {
        "n": len(diffs),
        "mean_diff_D": _mean(diffs),
        "paired_sd": round(statistics.stdev(diffs), 4) if len(diffs) > 1 else None,
        "higher": sum(d > 0 for d in diffs),
        "equal": sum(d == 0 for d in diffs),
        "lower": sum(d < 0 for d in diffs),
    }


def r2_gaps(
    pack: list[Mapping[str, Any]],
    run: Run,
    need_groups: Mapping[str, list[str]],
    *,
    family_of: Mapping[str, str],
    k: int = 10,
    collapse: str = "none",
) -> dict[str, Any]:
    """The PAIRED gap G = R(en question) - R(L question) over each need unit's shared set."""
    items = {str(i["id"]): i for i in pack}
    units_out: dict[str, dict[str, Any]] = {}
    skipped: dict[str, str] = {}
    for unit_id, qids in sorted(need_groups.items()):
        members = [items[q] for q in qids if q in items]
        langs = sorted(str(m["language"]) for m in members)
        en = [m for m in members if m["language"] == "en"]
        other = [m for m in members if m["language"] != "en"]
        if len(en) != 1 or len(other) != 1:
            skipped[unit_id] = f"members {langs}: needs one en and one non-en question in the pack"
            continue
        e, o = en[0], other[0]
        judg = e.get("judgments", [])
        us = _units(judg, family_of=family_of, collapse=collapse)
        r_en = _recall(us, _top(run, str(e["id"]), k))
        r_o = _recall(us, _top(run, str(o["id"]), k))
        if r_en is None or r_o is None:
            skipped[unit_id] = "no relevant unit"
            continue
        on_pair_en = pair_recall(e, _top(run, str(e["id"]), k), k=k)
        on_pair_o = pair_recall(o, _top(run, str(o["id"]), k), k=k)
        units_out[unit_id] = {
            "en_qid": str(e["id"]),
            "other_qid": str(o["id"]),
            "stratum": f"{e['pair']}|{o['pair']}",
            "relevant_sets_equal": judg == o.get("judgments", []),
            "n_units": len(us),
            "R_en": round(r_en, 4),
            "R_other": round(r_o, 4),
            "G": round(r_en - r_o, 4),
            "G_on_pair": (
                round(on_pair_en - on_pair_o, 4)
                if on_pair_en is not None and on_pair_o is not None
                else None
            ),
        }
    by_stratum: dict[str, dict[str, Any]] = {}
    for row in units_out.values():
        by_stratum.setdefault(row["stratum"], {"G": []})["G"].append(float(row["G"]))
    for s, row in by_stratum.items():
        gs = row.pop("G")
        row.update(
            n=len(gs),
            mean_G=_mean(gs),
            sign_split={
                "en_better": sum(g > 0 for g in gs),
                "equal": sum(g == 0 for g in gs),
                "other_better": sum(g < 0 for g in gs),
            },
        )
        by_stratum[s] = row
    return {"units": units_out, "by_stratum": dict(sorted(by_stratum.items())), "skipped": skipped}


def target_shift(
    pack: list[Mapping[str, Any]],
    base: Run,
    arm: Run,
    targets: Mapping[str, str],
    *,
    family_of: Mapping[str, str],
    k: int = 10,
    collapse: str = "none",
) -> dict[str, Any]:
    """The translate-and-replace KNOWN-WORSE arm: does it move recall toward its target?"""
    per_query: dict[str, dict[str, Any]] = {}
    for item in pack:
        qid = str(item["id"])
        target = targets.get(qid)
        if not target or qid not in arm:
            continue
        units = [
            u
            for u in _units(item.get("judgments", []), family_of=family_of, collapse=collapse)
            if not u["visual"] and u["language"] not in UNKNOWN_LANGUAGES and u["language"]
        ]
        tgt = [u for u in units if u["language"] == target]
        non = [u for u in units if u["language"] != target]
        if not tgt or not non:
            continue
        b_top, a_top = _top(base, qid, k), _top(arm, qid, k)
        dt = (_recall(tgt, a_top) or 0.0) - (_recall(tgt, b_top) or 0.0)
        dn = (_recall(non, a_top) or 0.0) - (_recall(non, b_top) or 0.0)
        per_query[qid] = {
            "target": target,
            "n_target": len(tgt),
            "n_nontarget": len(non),
            "delta_R_target": round(dt, 4),
            "delta_R_nontarget": round(dn, 4),
            "shift": round(dt - dn, 4),
        }
    shifts = [float(r["shift"]) for r in per_query.values()]
    sd = statistics.stdev(shifts) if len(shifts) > 1 else None
    return {
        "n": len(shifts),
        "mean_shift": _mean(shifts),
        "paired_sd": round(sd, 4) if sd is not None else None,
        "mean_shift_over_sd": (
            round(statistics.fmean(shifts) / sd, 4) if sd not in (None, 0.0) and shifts else None
        ),
        "predicted_direction": sum(s > 0 for s in shifts),
        "tie": sum(s == 0 for s in shifts),
        "against_direction": sum(s < 0 for s in shifts),
        "per_query": per_query,
    }


def echo_balance(
    per_query: Mapping[str, Mapping[str, Any]], seed_sides: Mapping[str, str]
) -> dict[str, dict[str, Any]]:
    """Echo balancing over FAMILY-seeded queries, per query language."""
    groups: dict[str, dict[str, list[float]]] = {}
    for qid, row in per_query.items():
        side = seed_sides.get(qid)
        if side is None:
            continue
        groups.setdefault(str(row["query_language"]), {}).setdefault(side, []).append(
            float(row["D"])
        )
    out: dict[str, dict[str, Any]] = {}
    for qlang, sides in sorted(groups.items()):
        means = {s: statistics.fmean(v) for s, v in sides.items()}
        balanced = round(statistics.fmean(means.values()), 4) if len(means) >= 2 else None
        estimate = None
        if len(means) == 2 and qlang in means:
            (other,) = [s for s in means if s != qlang]
            estimate = round(means[qlang] - means[other], 4)
        out[qlang] = {
            "n_by_side": {s: len(v) for s, v in sorted(sides.items())},
            "mean_D_by_side": {s: round(m, 4) for s, m in sorted(means.items())},
            "echo_balanced_D": balanced,
            "echo_estimate": estimate,
        }
    return out


# ---------------------------------------------------------------------------
# assembly
# ---------------------------------------------------------------------------


def rankings_from_pool(
    pool: list[Mapping[str, Any]], mapping: Mapping[str, str] = DEFAULT_RANKINGS
) -> dict[str, dict[str, list[Candidate]]]:
    """Named rankings from a frozen per-question pool's ``sources`` (top-10 membership)."""
    out: dict[str, dict[str, list[Candidate]]] = {name: {} for name in mapping}
    for entry in pool:
        qid = str(entry["qid"])
        for cand in entry.get("candidates", []):
            sources = set(cand.get("sources") or [])
            view = {
                "chunk_id": cand.get("chunk_id"),
                "doc": cand.get("doc"),
                "char_start": cand.get("char_start"),
                "char_end": cand.get("char_end"),
            }
            for name, source in mapping.items():
                if source in sources:
                    out[name].setdefault(qid, []).append(view)
    return out


def _restrict(pack: list[Mapping[str, Any]], run: Run, partial: bool) -> list[Mapping[str, Any]]:
    return [i for i in pack if str(i["id"]) in run] if partial else pack


def build_report(
    pack: list[Mapping[str, Any]],
    runs: Mapping[str, Run],
    *,
    family_of: Mapping[str, str],
    need_groups: Mapping[str, list[str]],
    seed_sides: Mapping[str, str],
    kw_targets: Mapping[str, str],
    k: int = 10,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "k": k,
        "rankings": sorted(runs),
        "collapse_rules": list(COLLAPSE_RULES),
        "queries_in_pack": len(pack),
        "cells": {},
        "r1_en_row": {},
        "r3_first_class_vs_control": {},
        "r2": {},
        "r7": {},
        "echo": {},
    }
    for name, run in sorted(runs.items()):
        sub = _restrict(pack, run, name in PARTIAL_RANKINGS)
        report["cells"][name] = {}
        report["r2"][name] = {}
        report["r7"][name] = {"queries_read": len(sub)}
        for collapse in COLLAPSE_RULES:
            c = cells(sub, run, family_of=family_of, k=k, collapse=collapse)
            report["cells"][name][f"collapse={collapse}"] = c
            if collapse == "none":
                report["r1_en_row"][name] = {
                    cell: {"queries": v["queries"], "mean_recall": v["mean_recall"]}
                    for cell, v in c.items()
                    if cell.startswith("en->")
                }
                report["r3_first_class_vs_control"][name] = {
                    cell: (
                        {"queries": c[cell]["queries"], "mean_recall": c[cell]["mean_recall"]}
                        if cell in c
                        else None
                    )
                    for cell in ("en->en", "en->ru", "en->zh", "en->es", "en->de")
                }
            report["r2"][name][f"collapse={collapse}"] = r2_gaps(
                sub, run, need_groups, family_of=family_of, k=k, collapse=collapse
            )
            pq = r7_per_query(sub, run, family_of=family_of, k=k, collapse=collapse)
            report["r7"][name][f"collapse={collapse}"] = {
                "summary": r7_summary(pq),
                "per_query": pq,
            }
            if collapse == "none":
                report["echo"][name] = echo_balance(pq, seed_sides)
        g3 = r7_per_query(sub, run, family_of=family_of, k=k, min_grade=3)
        report["r7"][name]["grade3_only"] = r7_summary(g3)
        und = r7_per_query(sub, run, family_of=family_of, k=k, und_by_document=True)
        report["r7"][name]["und_by_document"] = r7_summary(und)
    if "fused_before_rerank" in runs and "after_rerank" in runs:
        report["r7_paired"] = {
            "after_rerank_minus_fused_before_rerank": paired_d_diff(
                report["r7"]["fused_before_rerank"]["collapse=none"]["per_query"],
                report["r7"]["after_rerank"]["collapse=none"]["per_query"],
            )
        }
    if "after_rerank" in runs and "known_worse_translate_replace" in runs:
        report["known_worse"] = {
            "translate_replace_vs_after_rerank": target_shift(
                pack,
                runs["after_rerank"],
                runs["known_worse_translate_replace"],
                kw_targets,
                family_of=family_of,
                k=k,
            )
        }
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def path_families(manifest: Mapping[str, Any]) -> dict[str, str]:
    """manifest path -> acquisition family (``oi341x_draw.family_keys``, never re-spelled)."""
    from oi341x_draw import family_keys

    entries = manifest.get("files") or []
    by_sha = family_keys(entries)
    return {e["path"]: by_sha[e["sha256"]] for e in entries if e.get("sha256") in by_sha}


def seed_sides_from_pool(
    queries: list[Mapping[str, Any]],
    run_pool: list[Mapping[str, Any]],
    family_by_path: Mapping[str, str],
) -> dict[str, str]:
    """qid -> the seed document's language, for FAMILY-seeded queries only."""
    cand = {
        (str(e["qid"]), str(c["chunk_id"])): c for e in run_pool for c in e.get("candidates", [])
    }
    out: dict[str, str] = {}
    for q in queries:
        c = cand.get((str(q.get("qid")), str(q.get("seed_chunk_id"))))
        if c is None or str(c.get("doc")) not in family_by_path:
            continue
        side = c.get("doc_language") or c.get("language")
        if side:
            out[str(q["qid"])] = str(side)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pack", type=Path, required=True, help="the folded pack dir (queries.jsonl)")
    ap.add_argument("--run-pool", type=Path, required=True, help="the per-question pool.jsonl")
    ap.add_argument("--queries", type=Path, required=True, help="the authored queries JSONL")
    ap.add_argument("--need-groups", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, required=True, help="the corpus manifest")
    ap.add_argument("--run", type=Path, help="optional external run JSONL (adds rankings)")
    ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    pack_file = args.pack / "queries.jsonl"
    try:
        pack = _read_jsonl(pack_file)
        run_pool = _read_jsonl(args.run_pool)
        queries = _read_jsonl(args.queries)
        need_groups = json.loads(args.need_groups.read_text(encoding="utf-8"))
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 3
    runs: dict[str, dict[str, list[Candidate]]] = dict(rankings_from_pool(run_pool))
    if args.run:
        for rec in _read_jsonl(args.run):
            runs.setdefault(str(rec["ranking"]), {})[str(rec["qid"])] = list(rec["candidates"])
    family_by_path = path_families(manifest)
    kw_targets = {
        str(e["qid"]): str((e.get("plane_meta") or {}).get("s_rr_kw_target"))
        for e in run_pool
        if (e.get("plane_meta") or {}).get("s_rr_kw_target")
    }
    report = build_report(
        pack,
        runs,
        family_of=family_by_path,
        need_groups=need_groups,
        seed_sides=seed_sides_from_pool(queries, run_pool, family_by_path),
        kw_targets=kw_targets,
        k=args.k,
    )
    report = {
        "tool": "eval/tools/oi341x_row4.py",
        "report_only": "no verdict, no bar, no km.strata_gates row (LANE-RULES 11)",
        "inputs_sha256": {
            "pack_queries": _sha(pack_file),
            "run_pool": _sha(args.run_pool),
            "queries": _sha(args.queries),
            "need_groups": _sha(args.need_groups),
            "manifest": _sha(args.manifest),
            **({"run": _sha(args.run)} if args.run else {}),
        },
        "ranking_sources": DEFAULT_RANKINGS,
        **report,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for name in sorted(runs):
        s = report["r7"][name]["collapse=none"]["summary"]
        print(f"{name}: R7 n={s['n_queries']} mean_D={s['mean_D']} sign={s['sign_split']}")
    print(f"row-4 readings -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
