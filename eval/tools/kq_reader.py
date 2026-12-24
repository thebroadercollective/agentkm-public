"""Session 115 lane L-KQ row KQ-4 — the R-KQ READER (PREREG-kq §7 rule, §7a output contract / blind build / one read).

R-KQ reads the SHIPPED translated LLM-keyword leg (LLMKX@5) on the KEYWORD-NEED question set, P1 FIRST:
 1. REVERT triggers = lane L-RD's own (``oi341x_fliprules._llmk_reading``'s ``revert_triggers``, verbatim) over the governed
    KQ qids -> REVERT-recommended.
 2. Readability: every named arm captured; the ORACLE ceiling C = ORACLE@5 vs T10 on P1 (all_judged) must reach
    mdn(C.non_tied) -> else UNREADABLE -> KEEP-NO-EVIDENCE.
 3. KEEP-with-evidence iff G1 (LLMKX@5 vs T10, P1, non_tied >= kq_min_non_tied_p1 and net >= mdn in EVERY governed
    population) AND G2 (the same vs KWRandX@5 over the P1 questions where NEITHER arm fell open, by the RECORDED flag) AND G2b
    (vs KNear@5 net >= 1 everywhere; printed with non_tied and the exact null, a term, never a trigger) AND G3 (P1 lever-class
    worse <= lever_class_worse_max everywhere) AND NOT G4 (G1 with KNear@5 as the treatment holds).
 4. Otherwise KEEP-NO-EVIDENCE, every failing term named.
EXCLUSION (PREREG-kq §5, fill-check MAJOR 1): a question on which NO arm's head12 selects any chunk (a zero-pool-row unit —
label-free) is EXCLUDED from every contrast, named by qid with its reason. Any OTHER question absent from the pack REFUSES
(exit 2, by qid). The classes come from L-RD's ``_row_classes`` over the PREREG's ``priority_classes`` (kq_authoring.PRIORITY is
pinned equal by a unit test).
The CLI (``read``) verifies the PREREG pin (km.evalx.runner.verify_prereg_pin), the pinned input sha256s (the
``kq-inputs`` block), and writes the §7a output contract with ``reader_git_blob_sha1`` (git's SHA-1 blob id of this file) and the inputs'
sha256. ``combine_two_maps`` applies the two-map agreement rule to the bridged and no-bridge readings.
No database, no model. Reads the pack only inside ``read`` (after the tag, once).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oi341x_fliprules as fr  # noqa: E402

KQ_OPEN, KQ_CLOSE = "<!-- kq-rule-params -->", "<!-- /kq-rule-params -->"
IN_OPEN, IN_CLOSE = "<!-- kq-inputs -->", "<!-- /kq-inputs -->"
TREAT_KEY = "LLMKX@5"
BASE = "T10"
SEL = "head12"
EXCLUDE_EMPTY_SELECTION = (
    "empty_selection: no arm's head12 selected any chunk (zero pool rows; label-free)"
)
LEVER_CLASSES = ("LEFT_POOL", "NEWCOMER")
#: the §7a OUTPUT CONTRACT: every reading carries these keys
OUTPUT_KEYS = (
    "reading",
    "basis",
    "revert_triggers",
    "revert_trigger_detail",
    "revert_pending_alignment_labels",
    "readability",
    "excluded",
    "governed_qids_by_class",
    "cells",
    "g1_llmkx_vs_t10",
    "g2_llmkx_vs_random",
    "g2_excluded_fell_open",
    "g2b",
    "g3",
    "g4_clears_g1_as_treatment",
    "oracle_ceiling_net",
    "oracle_ceiling_readable",
    "report_only",
)


class KQRefused(RuntimeError):
    """A refusal: exit 2, no reading written."""


def kq_params(prereg_text: str) -> dict[str, Any]:
    """PREREG-kq's kq-rule-params block (JSON values; the line grammar of L-RD's parse_params)."""
    return _block(prereg_text, KQ_OPEN, KQ_CLOSE)


def _block(text: str, a: str, b: str) -> dict[str, Any]:
    if a not in text:
        raise KQRefused(f"PREREG lacks the {a} block")
    body = text.split(a, 1)[1].split(b, 1)[0]
    out: dict[str, Any] = {}
    for line in body.splitlines():
        m = re.match(r"^\s*([A-Za-z0-9_.\-]+)\s*:\s*(.+?)\s*$", line)
        if m:
            out[m.group(1)] = json.loads(m.group(2))
    return out


def mdn(k: int) -> int | None:
    """The smallest net t = 2b - k with P(net >= t | k, p = 1/2) <= 0.05 (one-sided); None when none reaches it."""
    for b in range(k + 1):
        t = 2 * b - k
        if sum(math.comb(k, x) for x in range(k + 1) if 2 * x - k >= t) / 2**k <= 0.05:
            return t
    return None


def empty_selection_qids(rows: Sequence[Mapping[str, Any]], sels: Any) -> list[str]:
    """Questions on which NO arm's head12 selects any chunk (label-free: nothing could be pooled)."""
    return [
        str(r["qid"]) for r in rows if all(not sels[str(r["qid"])][arm][SEL] for arm in r["arms"])
    ]


def _contrast(ctx: Mapping[str, Any], a: str, b: str, qids: list[str], p: str) -> dict[str, Any]:
    return fr._contrast(ctx["rows"], ctx["sels"], ctx["pack"], ctx["judged"], (a, SEL), (b, SEL),
                        population=p, qids=qids, groupings=ctx["groupings"])  # fmt: skip


def _signflip(
    ctx: Mapping[str, Any], a: str, b: str, qids: list[str], min_k: int
) -> tuple[dict, dict]:
    """G1's convention for a vs b over qids in every governed population: (compact term, full cells)."""
    term, cells = {}, {}
    for p in ctx["pops"]:
        c = _contrast(ctx, a, b, qids, p)
        k = int(c["non_tied"])
        need = mdn(k)
        term[p] = {
            "better": c["better"],
            "worse": c["worse"],
            "net": c["net"],
            "non_tied": k,
            "mdn": need,
            "holds": k >= min_k and need is not None and not c["unreadable"] and c["net"] >= need,
        }
        cells[p] = fr._pack_view(c)
    return term, cells


def refuse_unreadable(
    cells: Mapping[str, Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    sels: Any,
    judged: set[tuple[str, str]],
    arms: set[str],
) -> None:
    """REFUSE (KQRefused) naming every question UNREADABLE in any governed cell, with its cause: ``cell_refused`` (the
    CELL itself was refused — cross-tau / cross-identity ``refused``, ``no_grouping_map`` or ``missing_arms`` — which lists
    every question; the cell's own keys are carried, fill-check r3 NIT 1), else ``unjudged_selected`` (a chunk in a governed
    arm's head12 with no judged pool row — label-free), else ``no_relevant_unit`` (no relevant unit in that population), and
    the cells it silences."""
    cell_keys = ("refused", "no_grouping_map", "missing_arms")
    where: dict[str, list[str]] = {}
    refused_cells: dict[str, dict[str, dict[str, Any]]] = {}
    for label, c in cells.items():
        why = {k: c[k] for k in cell_keys if c.get(k)}
        for q in c.get("unreadable") or []:
            where.setdefault(str(q), []).append(label)
            if why:
                refused_cells.setdefault(str(q), {})[label] = why
    if not where:
        return
    by_q = {str(r["qid"]): r for r in rows}
    detail = {}
    for q, labels in sorted(where.items()):
        unj = sorted(
            {
                c
                for a in arms
                if a in by_q[q]["arms"]
                for c in sels[q][a][SEL]
                if (q, str(c)) not in judged
            }
        )
        cause = (
            "cell_refused"
            if q in refused_cells
            else "unjudged_selected"
            if unj
            else "no_relevant_unit"
        )
        detail[q] = {
            "cause": cause,
            "unjudged_selected_n": len(unj),
            "cells": sorted(labels),
            **({"cell_keys": refused_cells[q]} if q in refused_cells else {}),
        }
    raise KQRefused(
        f"governed-contrast cell(s) unreadable — a trigger or term would be silenced: {detail}"
    )


def kq_reading(
    rows_in: Sequence[Mapping[str, Any]],
    pack: Mapping[str, Any],
    judged: set[tuple[str, str]],
    params: Mapping[str, Any],
    kq: Mapping[str, Any],
    groupings: Mapping[str, Any],
    *,
    exclude_empty: bool = True,
    exclude_fell_open: bool = True,
) -> dict[str, Any]:
    """R-KQ over one capture's rows (PREREG-kq §7). ``exclude_empty`` / ``exclude_fell_open`` False are the KNOWN-WORSE
    switches the tests exercise; the CLI never exposes them."""
    treat = str(params["r_llmk_arm_template"]).format(N=params["r_llmk_fixed_n"])
    base = str(params["r_llmk_base_arm"])
    oracle, rand, depth = (
        str(kq["kq_oracle_arm"]),
        str(kq["kq_random_control"]),
        str(kq["kq_depth_control"]),
    )
    g4_arms = [str(a) for a in kq["kq_g4_arms"]]
    min_k = int(kq["kq_min_non_tied_p1"])
    rows: list[Mapping[str, Any]] = list(rows_in)
    sels = fr._sels(rows)
    qclass = fr._row_classes(params, rows)
    excluded = (
        dict.fromkeys(empty_selection_qids(rows, sels), EXCLUDE_EMPTY_SELECTION)
        if exclude_empty
        else {}
    )
    qids = [str(r["qid"]) for r in rows if str(r["qid"]) not in excluded]
    residual = [q for q in qids if q not in pack]
    if residual:
        raise KQRefused(
            f"unreadable question(s) outside the exclusion class (a selection that is not pooled): {residual}"
        )
    pops = ("all_judged", "on_pair", fr.FAMILY_COLLAPSED)
    ctx = {
        "rows": rows,
        "sels": sels,
        "pack": pack,
        "judged": judged,
        "groupings": groupings,
        "pops": pops,
    }
    gov_rows = [r for r in rows if str(r["qid"]) in set(qids)]
    lrd = fr._llmk_reading(gov_rows, sels, pack, judged, params, enru=qids, qclass=qclass, n_read=int(params["r_llmk_fixed_n"]),
                           pilot_argmax=None, groupings=groupings)  # fmt: skip
    p1 = [q for q in qids if qclass[q] == "P1"]
    by_q = {str(r["qid"]): r for r in rows}
    readability: list[str] = []
    named = {treat, base, oracle, rand, depth, *g4_arms}
    missing = sorted({a for q in qids for a in named if a not in by_q[q]["arms"]})
    if missing:
        readability.append(f"arm(s) absent from the capture: {missing}")
    # G1
    g1, g1_cells = _signflip(ctx, treat, base, p1, min_k)
    # the ORACLE ceiling
    oc = _contrast(ctx, oracle, base, p1, "all_judged")
    ceiling_ok = (
        (m := mdn(int(oc["non_tied"]))) is not None and oc["net"] >= m and not oc["unreadable"]
    )
    if not ceiling_ok and not oc["unreadable"]:
        # r2 MAJOR 1: the two causes are split (an unreadable ceiling REFUSES below, never reaches this line)
        readability.append(
            f"ORACLE ceiling: {oracle} vs {base} on P1 (all_judged): no exact-null threshold at non_tied {oc['non_tied']}"
            if m is None
            else f"ORACLE ceiling: {oracle} vs {base} on P1 (all_judged) net {oc['net']} < mdn({oc['non_tied']}) = {m}"
        )
    # G2 over the P1 questions where NEITHER arm fell open (the recorded flag, either side)
    fo_lever = [q for q in p1 if fr.fell_open(by_q[q], treat)]
    fo_ctrl = [q for q in p1 if fr.fell_open(by_q[q], rand)]
    g2_q = [q for q in p1 if not exclude_fell_open or (q not in fo_lever and q not in fo_ctrl)]
    g2, g2_cells = _signflip(ctx, treat, rand, g2_q, min_k)
    # G2b: net >= 1 everywhere, printed with non_tied + the exact null
    g2b_cells = {p: fr._pack_view(_contrast(ctx, treat, depth, p1, p)) for p in pops}
    g2b = {
        p: {
            "net": c["net"],
            "non_tied": c["non_tied"],
            "null_p_net_ge_1": fr.sign_flip_null(int(c["non_tied"]), 1),
        }
        for p, c in g2b_cells.items()
    }
    g2b_ok = all(g2b_cells[p]["net"] >= 1 and not g2b_cells[p]["unreadable"] for p in pops)
    # G3: P1 lever-class worse <= lever_class_worse_max, every population
    lever_max = int(params["lever_class_worse_max"])
    lw = {
        p: sum(1 for c in g1_cells[p]["worse_classes"].values() if set(c) & set(LEVER_CLASSES))
        for p in pops
    }
    g3_ok = all(v <= lever_max for v in lw.values())
    # G4
    g4, g4_cells = {}, {}
    for a in g4_arms:
        t, c = _signflip(ctx, a, base, p1, min_k)
        g4[a] = all(v["holds"] for v in t.values())
        g4_cells[a] = c
    if not missing:
        # r2 MAJOR 1: a question UNREADABLE in any governed-contrast cell (G1 / G2 / G2b / G4 / the ORACLE ceiling, and the
        # P1 / P2 trigger cells of L-RD's reading) in any governed population would SILENCE a trigger or a term -> REFUSE by qid
        cells_all: dict[str, Mapping[str, Any]] = {
            **{f"G1:{p}": c for p, c in g1_cells.items()},
            **{f"G2:{p}": c for p, c in g2_cells.items()},
            **{f"G2b:{p}": c for p, c in g2b_cells.items()},
            **{f"G4:{a}:{p}": c for a, cs in g4_cells.items() for p, c in cs.items()},
            "ORACLE_ceiling:all_judged": oc,
            **{
                f"trigger:{cls}:{p}": c
                for cls, by_p in (lrd.get("by_class") or {}).items()
                if cls in ("P1", "P2")
                for p, c in by_p.items()
            },
        }
        refuse_unreadable(cells_all, rows, sels, judged, named)
    g1_ok = all(v["holds"] for v in g1.values())
    g2_ok = all(v["holds"] for v in g2.values())
    basis: list[str] = []
    if lrd["revert_triggers"]:
        reading = "REVERT-recommended"
        basis = list(lrd["revert_triggers"])
    elif readability:
        reading = "KEEP-NO-EVIDENCE"
        basis = [f"UNREADABLE: {r}" for r in readability]
    else:
        if not g1_ok:
            basis.append(f"G1 fails: {treat} vs {base} on P1 {g1}")
        if not g2_ok:
            basis.append(f"G2 fails: {treat} vs {rand} on P1 (fell-open excluded) {g2}")
        if not g2b_ok:
            basis.append(f"G2b fails: {treat} vs {depth} net < 1 somewhere {g2b}")
        if not g3_ok:
            basis.append(f"G3 fails: P1 lever-class worse {lw} > {lever_max}")
        if any(g4.values()):
            basis.append(
                f"G4 fails (non-discriminating): {[a for a, v in g4.items() if v]} clear G1 as the treatment"
            )
        reading = "KEEP-NO-EVIDENCE" if basis else "KEEP-with-evidence"
    # REPORT-ONLY: P2 / P3 cells of the treatment, the report-only arms on P1
    report: dict[str, Any] = {"by_class": {}, "report_only_arms_p1": {}}
    for cls in fr.PRIORITY_CLASSES:
        qs = [q for q in qids if qclass[q] == cls]
        if qs:
            report["by_class"][cls] = {
                p: fr._pack_view(_contrast(ctx, treat, base, qs, p)) for p in pops
            }
    for a in kq.get("kq_report_only_arms", []):
        if all(a in by_q[q]["arms"] for q in p1):
            report["report_only_arms_p1"][a] = {
                p: fr._pack_view(_contrast(ctx, a, base, p1, p)) for p in pops
            }
    return {
        # the p04 keys (probe p04 re-pointed here reproduces its S1..S8 output byte-equal)
        "lrd_llmk_reading_on_kq_qids": lrd["reading"],
        "lrd_revert_triggers": lrd["revert_triggers"],
        "g1_llmkx_vs_t10": g1,
        "g2_llmkx_vs_random": g2,
        "g2b_beats_knear_net_ge1": g2b_ok,
        "g4_clears_g1_as_treatment": g4,
        "oracle_ceiling_net": oc["net"],
        "oracle_ceiling_readable": ceiling_ok,
        "kq_reading_folded": reading,
        # the §7a contract
        "reading": reading,
        "basis": basis,
        "revert_triggers": lrd["revert_triggers"],
        "revert_trigger_detail": lrd["revert_trigger_detail"],
        "readability": readability,
        "excluded": excluded,
        "governed_qids_by_class": dict(Counter(qclass[q] for q in qids)),
        "cells": {
            "G1": g1_cells,
            "G2": g2_cells,
            "G2b": g2b_cells,
            "G4": g4_cells,
            "ORACLE_ceiling": fr._pack_view(oc),
        },
        "g2_excluded_fell_open": {"lever": fo_lever, "control": fo_ctrl},
        "g2b": g2b,
        "g3": {"lever_class_worse": lw, "max": lever_max, "holds": g3_ok},
        # r2 MINOR 1: L-RD's pending flag (a one-question family_collapsed-only REVERT) carried per map
        "revert_pending_alignment_labels": lrd.get("revert_pending_alignment_labels"),
        "report_only": report,
    }


def combine_two_maps(bridged: Mapping[str, Any], nobridge: Mapping[str, Any]) -> dict[str, Any]:
    """The two-map agreement rule (PREREG-kq §6/§7a; MINOR 2, as the en/ru round): a trigger in a population the map does
    not touch (on_pair / all_judged) STANDS; a REVERT resting on family_collapsed ALONE stands only when BOTH maps carry it
    with the same worse questions, else it reads REVERT-recommended pending the alignment labels of those questions;
    KEEP-with-evidence only when BOTH maps read it; anything else KEEP-NO-EVIDENCE."""
    fc = fr.FAMILY_COLLAPSED
    det = {
        n: list(r.get("revert_trigger_detail") or [])
        for n, r in (("bridged", bridged), ("nobridge", nobridge))
    }
    agree = bridged["reading"] == nobridge["reading"]
    out: dict[str, Any] = {
        "maps_agree": agree,
        "by_map": {"bridged": bridged["reading"], "nobridge": nobridge["reading"]},
    }
    if any(d["population"] != fc for ds in det.values() for d in ds):
        out["reading"] = "REVERT-recommended"
        return out
    carried: list[Mapping[str, Any]] = [
        flag for r in (bridged, nobridge) if (flag := r.get("revert_pending_alignment_labels"))
    ]
    if carried:
        # r2 MINOR 1 (the en/ru behaviour): a one-question family_collapsed-only REVERT pends on its alignment labels even
        # when BOTH maps agree
        out["reading"] = "REVERT-recommended"
        out["revert_pending_alignment_labels"] = {
            "qids": sorted({str(q) for f in carried for q in f.get("qids", [])}),
            "condition": "L-RD's pending flag carried from the per-map reading(s): the REVERT stands only after these "
            "questions' moved units' alignments are labelled",
        }
        return out
    fc_worse = {n: sorted({q for d in ds for q in d["worse_ids"]}) for n, ds in det.items()}
    if any(fc_worse.values()):
        out["reading"] = "REVERT-recommended"
        if fc_worse["bridged"] != fc_worse["nobridge"]:
            out["revert_pending_alignment_labels"] = {
                "qids": sorted(set(fc_worse["bridged"]) | set(fc_worse["nobridge"])),
                "condition": "a family_collapsed-only REVERT the two maps do not share: it stands only after these "
                "questions' moved units' alignments are labelled",
            }
        return out
    both_keep = bridged["reading"] == nobridge["reading"] == "KEEP-with-evidence"
    out["reading"] = "KEEP-with-evidence" if both_keep else "KEEP-NO-EVIDENCE"
    if not both_keep and not agree:
        out["basis"] = [
            "the bridged and no-bridge maps disagree: an alignment-sensitive reading never supports KEEP"
        ]
    return out


# ---------------------------------------------------------------------------------------------------- report-only lines


def legs_by_marker(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    out: dict[str, Counter] = {}
    for r in rows:
        rec = (r.get("plugin_records") or {}).get("kq_oracle") or {}
        for leg in ("oracle", "llmkx", "kwrandx"):
            x = rec.get(leg) or {}
            key = (
                "absent"
                if not x or x.get("absent")
                else f"fell_open:{x['fallback']}"
                if x.get("fallback")
                else f"statement:{x.get('statement')}"
            )
            out.setdefault(leg, Counter())[key] += 1
    return {k: dict(v) for k, v in out.items()}


def anchor_and_leg_lines(
    rows: Sequence[Mapping[str, Any]],
    sels: Any,
    seeds: Mapping[str, str],
    qclass: Mapping[str, str],
) -> dict[str, Any]:
    """REPORT-ONLY, label-free: per class, the seed chunk in each arm's head12 (ANCHOR) and in each leg's own top 5 before
    the reranker (LEG-LEVEL, plugin records); ``reranker_term`` = ORACLE leg top 5 holds the seed but ORACLE@5's head12 does
    not (fill-check NIT 6)."""
    anchor: dict[str, dict[str, int]] = {}
    leg: dict[str, dict[str, int]] = {}
    rer: dict[str, int] = {}
    for r in rows:
        q = str(r["qid"])
        cls = qclass[q]
        seed = seeds.get(q)
        for arm in r["arms"]:
            a = anchor.setdefault(arm, {})
            a[cls] = a.get(cls, 0) + int(seed in {str(c) for c in sels[q][arm][SEL]})
        rec = (r.get("plugin_records") or {}).get("kq_oracle") or {}
        for name in ("oracle", "llmkx", "kwrandx"):
            lg = leg.setdefault(name, {})
            lg[cls] = lg.get(cls, 0) + int(bool((rec.get(name) or {}).get("seed_in_leg_top5")))
        if (rec.get("oracle") or {}).get("seed_in_leg_top5") and seed not in {
            str(c) for c in sels[q].get("ORACLE@5", {}).get(SEL, [])
        }:
            rer[cls] = rer.get(cls, 0) + 1
    return {"anchor_seed_in_head12": anchor, "leg_seed_in_top5": leg, "reranker_term_oracle": rer}


# ------------------------------------------------------------------------------------------------------------------ CLI


def blob_sha(path: Path) -> str:
    """git's blob sha of a file (``git hash-object``): the reader's identity in every output."""
    data = path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _jl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def read(args: argparse.Namespace) -> dict[str, Any]:
    from km.evalx.runner import PreregPinError, verify_prereg_pin

    text = args.prereg.read_text(encoding="utf-8")
    try:
        pin = dict(verify_prereg_pin(args.prereg))
    except PreregPinError as exc:
        raise KQRefused(f"PREREG-kq is not pinned: {exc}") from exc
    want = _block(text, IN_OPEN, IN_CLOSE)
    got = {
        "capture": args.capture,
        "pool": args.pool,
        "pack": args.pack,
        "queries": args.queries,
        "need_groups": args.need_groups,
    }
    shas = {k: _sha256(p) for k, p in got.items()}
    bad = {k: (want.get(k), shas[k]) for k in got if want.get(k) != shas[k]}
    if bad:
        raise KQRefused(
            f"input sha256 differs from the PREREG's kq-inputs block (pinned, got): {bad}"
        )
    params = fr.parse_params(text, alignment_map_given=True)
    kq = kq_params(text)
    loaded = fr.load_capture([args.capture])
    for r in loaded:
        r["stratum"] = str(kq["kq_stratum_tag"])
    rows: list[Mapping[str, Any]] = list(loaded)
    pack = {r["id"]: r for r in _jl(args.pack)}
    judged = fr.judged_pairs(_jl(args.pool), json.loads(args.need_groups.read_text()))
    shas_m = fr.load_manifest_shas(args.manifest)
    readings: dict[str, Any] = {}
    maps: dict[str, Any] = {}
    for name, path in (("bridged", args.alignment_map), ("nobridge", args.alignment_map_nobridge)):
        aln_rows, aln_rec = fr.load_alignment_map(path)
        maps[name] = aln_rec
        by_sha: dict[str, list[Mapping[str, Any]]] = {k: list(v) for k, v in aln_rows.items()}
        groupings = {fr.FAMILY_COLLAPSED: fr.alignment_group_fn(by_sha, shas_m)}
        readings[name] = kq_reading(rows, pack, judged, params, kq, groupings)
    seeds = {str(q["qid"]): str(q["seed_chunk_id"]) for q in _jl(args.queries)}
    qclass = fr._row_classes(params, rows)
    return {
        "tool": "eval/tools/kq_reader.py read",
        # r2 NIT 1: git's blob id — a SHA-1 over "blob <len>\0<bytes>", NOT a sha256
        "reader_git_blob_sha1": blob_sha(Path(__file__)),
        "prereg": str(args.prereg),
        "prereg_pin": pin,
        "inputs": {k: {"path": str(p), "sha256": shas[k]} for k, p in got.items()},
        "alignment_maps": maps,
        "reading": combine_two_maps(readings["bridged"], readings["nobridge"]),
        "readings_by_map": readings,
        "legs_by_marker": legs_by_marker(rows),
        "report_only_lines": anchor_and_leg_lines(rows, fr._sels(rows), seeds, qclass),
        "translation_family_treatment": "seeds family-free (E2) and K6-free (E3); pooled copies collapsed by the "
        "per-passage alignment map (bridged and no-bridge, two-map rule)",
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("read", help="the ONE read (after the PREREG-kq tag)")
    r.add_argument("--prereg", type=Path, required=True)
    r.add_argument("--capture", type=Path, required=True)
    r.add_argument("--pool", type=Path, required=True)
    r.add_argument("--pack", type=Path, required=True)
    r.add_argument(
        "--queries",
        type=Path,
        required=True,
        help="the merged KQ queries (seed_chunk_id, local-only)",
    )
    r.add_argument("--need-groups", type=Path, required=True)
    r.add_argument(
        "--alignment-map", type=Path, required=True, help="the BRIDGED per-passage alignment map"
    )
    r.add_argument("--alignment-map-nobridge", type=Path, required=True)
    r.add_argument(
        "--manifest",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "eval" / "real" / "corpus" / "manifest.json",
    )
    r.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        out = read(args)
    except (KQRefused, fr.FlipRefused) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "reading": out["reading"]["reading"],
                "reader_git_blob_sha1": out["reader_git_blob_sha1"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "EXCLUDE_EMPTY_SELECTION",
    "KQRefused",
    "OUTPUT_KEYS",
    "anchor_and_leg_lines",
    "blob_sha",
    "combine_two_maps",
    "kq_params",
    "kq_reading",
    "legs_by_marker",
    "mdn",
    "refuse_unreadable",
]
