"""PREREG-oi341x Rev 3 DRAFT (session 116, lane L-PR3) — the PIN-TIME READABILITY + REACHABILITY CHECK (handoff §7 trap 9;
OI-534, OI-536 and the PREREG-kq floor-vs-ceiling class).

LABEL-FREE BY CONSTRUCTION: it reads the PREREG's flip-rule params, the frozen CAPTURES, the judged POOLS (which chunks a
labelling round was shown — never how they were graded) and the need-groups. It takes NO pack argument (grades live in the
packs), so it can run before a tag without reading a label. For every rule x governed stratum x priority class it computes,
per contrast (selection A vs selection B over the governed questions):

  n              questions
  struct_unread  questions whose contrast is unreadable WHATEVER the grades say: an arm missing, a cross-tau / cross-identity
                 pair, or a selected chunk of either side that was never pooled (rp_readings' exact band is then None)
  movable        questions whose two selections differ as chunk sets — the label-free CEILING on better + worse (a question
                 whose selections are equal is tied under every grading)

and then, per rule, whether its POSITIVE disposition (R-POOL / R-COUNT "flip-recommended", R-LLMK "KEEP-with-evidence") is
STRUCTURALLY REACHABLE: every contrast it reads has struct_unread 0; the en/ru cell holds a P1 question; each direction
threshold (net_min_* of every governed population) is <= its movable ceiling (headroom = ceiling - floor; "tight" at <= 1 —
the PREREG-kq class: a floor of 10 under a ceiling of 11); R-LLMK's every known-worse contrast has a kept question and
movable >= 1 (net >= 1 needs a non-tied question); every harm line (cell, class) has a probe — or, under the Rev 3 option
``r_llmk_harm_sensitivity``, a sensitivity contrast — with movable >= 1 and struct_unread 0 on its kept questions (a probe
whose head12 equals the base's everywhere can never register worse: OI-536). R-SEL is REPORT-ONLY (R-114-1): printed, never
refusing; so is the production-shaped R-POOL row.

REACHABLE is necessary, not sufficient: whether a reachable disposition is REACHED depends on the grades, read only after the
tag. Exit 0 = every gated rule reachable (``tag_admissible`` true); exit 2 = a gated rule is structurally UNREACHABLE, or a
refusal (a capture pair with no priority class, a malformed key) — the controller does not tag on exit 2. Text-free output
(counts only; no qid — except the seeded refill coverage class, which names its unpooled slots by qid / arm / rank /
chunk id: label-free membership facts, no text, no grade, so a pool top-up can act on them).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oi341x_fliprules as fr  # noqa: E402
from rp_readings import judged_pairs  # noqa: E402

GATED_RULES = fr.R32_GATED_RULES
Sel = tuple[str, str]


def load_stratum(captures: list[Path], pool: Path, need_groups: Path, tag: str):
    """Rows stamped with the stratum + the (qid, chunk) pairs some round POOLED — the pool is read for membership only."""
    rows = fr.load_capture(captures)
    for r in rows:
        r["stratum"] = tag
    return rows, judged_pairs(fr._jl(pool), json.loads(need_groups.read_text(encoding="utf-8")))


def _state(
    by_q: Mapping[str, Any], sels: Any, judged: set[tuple[str, str]], q: str, a: Sel, b: Sel
) -> str:
    arms = by_q[q]["arms"]
    if a[0] not in arms or b[0] not in arms:
        return "missing"
    if fr.cross_config(by_q, a[0], b[0], [q]):
        return "cross"
    sa, sb = sels[q][a[0]][a[1]], sels[q][b[0]][b[1]]
    if any((q, c) not in judged for c in (*sa, *sb)):
        return "unjudged"
    return "movable" if set(sa) != set(sb) else "tied"


def structure(
    by_q: Mapping[str, Any],
    sels: Any,
    judged: set[tuple[str, str]],
    a: Sel,
    b: Sel,
    qids: list[str],
):
    st = [_state(by_q, sels, judged, q, a, b) for q in qids]
    return {
        "n": len(qids),
        "struct_unread": sum(s in ("missing", "cross", "unjudged") for s in st),
        "missing": st.count("missing"),
        "cross": st.count("cross"),
        "unjudged": st.count("unjudged"),
        "movable": st.count("movable"),
    }


def _by_class(
    by_q, sels, judged, a: Sel, b: Sel, qids: list[str], qclass: Mapping[str, str]
) -> dict[str, Any]:
    out = {"all": structure(by_q, sels, judged, a, b, qids)}
    for cls in fr.PRIORITY_CLASSES:
        cq = [q for q in qids if qclass[q] == cls]
        if cq:
            out[cls] = structure(by_q, sels, judged, a, b, cq)
    return out


def _floors(params: Mapping[str, Any], populations: tuple[str, ...]) -> dict[str, int]:
    thr = fr._thresholds(params)
    return {p: thr[p] for p in populations}


def _direction(movable: int, floors: Mapping[str, int]) -> dict[str, Any]:
    head = {p: movable - f for p, f in floors.items()}
    return {
        "movable_ceiling": movable,
        "floors": dict(floors),
        "headroom": head,
        "reachable": all(h >= 0 for h in head.values()),
        "tight": any(0 <= h <= 1 for h in head.values()),
    }


def _flip_rule(
    by_q, sels, judged, params, qclass, *, name: str, qids: list[str], primary: Mapping[str, tuple[Sel, Sel]],
    known_worse: Mapping[str, tuple[Sel, Sel]], populations: tuple[str, ...], vacuous_worse: tuple[str, ...] = (),
) -> dict[str, Any]:  # fmt: skip
    enru = [q for q in qids if fr._is_enru(by_q[q])]
    cells = {
        c: _by_class(by_q, sels, judged, a, b, qids, qclass)
        for c, (a, b) in {**primary, **known_worse}.items()
    }
    enru_cells = {
        c: _by_class(by_q, sels, judged, a, b, enru, qclass) for c, (a, b) in primary.items()
    }
    blockers: list[str] = []
    for c, v in cells.items():
        if v["all"]["struct_unread"]:
            s = v["all"]
            blockers.append(
                f"{c}: {s['struct_unread']} structurally unreadable question(s) (unjudged {s['unjudged']}, missing "
                f"{s['missing']}, cross {s['cross']})"
            )
    for c in (
        known_worse
    ):  # Rev 3 fill check r1 MINOR 3: a control that cannot move fails the rule VACUOUSLY
        s = cells[c]["all"]
        if not s["struct_unread"] and s["movable"] < 1:
            blockers.append(
                f"{c}: known-worse movable 0 — it selects what its base selects on every governed question, so it "
                "fails the rule vacuously (non-discriminating)"
            )
    if not enru:
        blockers.append(
            "no en/ru question among the governed questions (the en/ru cell term cannot be read)"
        )
    elif not any(qclass[q] == "P1" for q in enru):
        blockers.append("no P1 question in the en/ru cell")
    direction = {
        c: _direction(cells[c]["all"]["movable"], _floors(params, populations)) for c in primary
    }
    for c, d in direction.items():
        if not d["reachable"]:
            blockers.append(
                f"direction ({c}): movable ceiling {d['movable_ceiling']} below a floor {d['floors']}"
            )
    return {
        "rule": name,
        "governed_questions": len(qids),
        "governed_by_stratum": _count_strata(by_q, qids),
        "populations": list(populations),
        "contrasts": cells,
        "enru_cell": enru_cells,
        "direction": direction,
        "worse_set_note": (
            f"worse-set VACUOUS on {list(vacuous_worse)} (a superset selection cannot lose)"
            if vacuous_worse
            else None
        ),
        "label_dependent": [
            "each known-worse must FAIL the rule (a grade reading)",
            "the direction and worse-set values themselves",
            "a question with no relevant unit reads unreadable (a grade reading)",
        ],
        "positive_disposition": "flip-recommended",
        "reachable": not blockers,
        "blockers": blockers,
    }


def _count_strata(by_q: Mapping[str, Any], qids: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for q in qids:
        st = str(by_q[q].get("stratum"))
        out[st] = out.get(st, 0) + 1
    return dict(sorted(out.items()))


def _llmk(by_q, sels, judged, params, qclass, *, enru: list[str]) -> dict[str, Any]:
    n = int(params["r_llmk_fixed_n"])
    arm = str(params["r_llmk_arm_template"]).format(N=n)
    base = str(params["r_llmk_base_arm"])
    fc = params.get("r_llmk_family_collapsed", "required") == "required"
    pops = (*fr.POPULATIONS, fr.FAMILY_COLLAPSED) if fc else fr.POPULATIONS
    floors = _floors(params, pops)
    prim = ((arm, "head12"), (base, "head12"))

    def is_same(q: str) -> bool:
        a, _, b = str(by_q[q].get("pair")).partition("-")
        return a == b

    same = [q for q in enru if is_same(q)]
    cross = [q for q in enru if not is_same(q)]
    blockers: list[str] = []
    if not enru:
        blockers.append("no en/ru stratum")
    elif not any(qclass[q] == "P1" for q in enru):
        blockers.append("no P1 question in the en/ru stratum")
    primary = _by_class(by_q, sels, judged, *prim, enru, qclass)
    if primary["all"]["struct_unread"]:
        blockers.append(
            f"primary: {primary['all']['struct_unread']} structurally unreadable question(s)"
        )
    same_s = structure(by_q, sels, judged, *prim, same)
    direction = _direction(same_s["movable"], floors)
    if not direction["reachable"]:
        blockers.append(
            f"same-cell direction: movable ceiling {same_s['movable']} below a floor {floors}"
        )

    def kept(ctrl: str, lever: str | None, qs: list[str]) -> list[str]:
        return [
            q for q in qs
            if ctrl in by_q[q]["arms"] and not fr.fell_open(by_q[q], ctrl)
            and not (lever is not None and fr.fell_open(by_q[q], lever))
        ]  # fmt: skip

    beats: dict[str, Any] = {}
    for t in params["r_llmk_known_worse_templates"]:
        ctrl = str(t).format(N=n)
        kq = kept(ctrl, arm, enru)
        s = structure(by_q, sels, judged, (arm, "head12"), (ctrl, "head12"), kq)
        beats[f"KW_{ctrl}"] = {**s, "kept": len(kq), "excluded": len(enru) - len(kq)}
        if not kq:
            blockers.append(
                f"known-worse {ctrl}: no kept question (every question fell open or is absent)"
            )
        elif s["struct_unread"]:
            blockers.append(
                f"known-worse {ctrl}: {s['struct_unread']} structurally unreadable kept question(s)"
            )
        elif s["movable"] < 1:
            blockers.append(f"known-worse {ctrl}: movable 0 — `beats` (net >= 1) can never hold")
    probe = str(params["r_llmk_harm_probe_template"]).format(N=n)
    sens_spec = params.get("r_llmk_harm_sensitivity") or []
    harm: dict[str, Any] = {}
    for cell, qs_cell in (("same", same), ("cross", cross)):
        for cls in fr.PRIORITY_CLASSES:
            qs = [q for q in qs_cell if qclass[q] == cls]
            if not qs:
                continue
            lines = []
            for a in [(probe, "head12"), *[(str(t).format(N=n), s) for t, s in sens_spec]]:
                kq = kept(a[0], None, qs)
                s = structure(by_q, sels, judged, a, (base, "head12"), kq)
                lines.append({"contrast": f"{a[0]}.{a[1]}", "kept": len(kq), **s,
                              "can_register_worse": bool(kq) and not s["struct_unread"] and s["movable"] >= 1})  # fmt: skip
            ok = any(x["can_register_worse"] for x in lines)
            harm[f"{cell}:{cls}"] = {"lines": lines, "demonstrable_reachable": ok}
            ro = params.get("r_llmk_harm_sensitivity_report_only") or []
            if ro:  # printed beside, never counted (R-116-12)
                harm[f"{cell}:{cls}"]["report_only_lines"] = [
                    {
                        "contrast": f"{a[0]}.{a[1]}",
                        "kept": len(kq),
                        **structure(by_q, sels, judged, a, (base, "head12"), kq),
                    }
                    for a in [(str(t).format(N=n), s_) for t, s_ in ro]
                    for kq in [kept(a[0], None, qs)]
                ]
            if not ok:
                blockers.append(
                    f"harm line {cell}:{cls}: no probe / sensitivity contrast can register worse (movable 0 or "
                    f"unreadable on its kept questions) -> 'not demonstrated' under every grading (OI-536)"
                )
    p1 = primary.get("P1", {"movable": 0})
    return {
        "rule": "R-LLMK",
        "n": n,
        "arm": arm,
        "base": base,
        "governed_questions": len(enru),
        "populations": list(pops),
        "primary": primary,
        "same_cell": {**same_s, "direction": direction},
        "beats_known_worse": beats,
        "harm_lines": harm,
        "sensitivity_option": [list(x) for x in sens_spec] or None,
        "revert_reachable": p1["movable"] >= 1,
        "label_dependent": [
            "whether a reachable harm line REGISTERS worse (a grade reading)",
            "the direction / beats / trigger values themselves",
        ],
        "positive_disposition": "KEEP-with-evidence",
        "reachable": not blockers,
        "blockers": blockers,
    }


def _movable_min(
    rows: list[dict[str, Any]], params: Mapping[str, Any], count_strata: list[str] | None
) -> dict[str, Any]:
    """PLAN-W9F43 S1 (c) / (d): R-COUNT's MOVABLE count — its OWN predicate ``oi341x_fliprules.is_movable`` (arm U's >= tau
    count above the 12-passage head) over the governed strata of this LABEL-FREE capture, through the reader's own
    ``n_movable_capture`` (never this tool's per-contrast "movable" line: two selections that differ as chunk sets, a
    different class) — COMPARED with the REGISTERED ``r_count_n_movable_min`` read from the params block. Absent key: printed,
    never compared (Rev 2 / the session-116 draft)."""
    n_cap = fr.n_movable_capture(rows, count_strata)
    need = params.get(fr.R39_MOVABLE_MIN_KEY)
    return {
        "n_movable_capture": n_cap,
        "n_movable_predicate": "oi341x_fliprules.is_movable (arm U >= tau count > 12) over r_count_strata",
        "r_count_n_movable_min": None if need is None else int(need),
        "n_movable_min_met": None if need is None else n_cap >= int(need),
    }


#: the seeded refill sizes reported (k = chunks of the picked unit inside a head; the round-133 capture moved 1 or 2)
REFILL_K = (1, 2, 3)


def seeded_refill_coverage(
    by_q: Mapping[str, Any],
    judged: set[tuple[str, str]],
    count_q: list[str],
    params: Mapping[str, Any],
) -> dict[str, Any]:
    """Session 133 (lane SEEDFIX; Fable rcount-reading r1 MAJOR-1): the LABEL-FREE "seeded refill coverage" class. The R-132-12
    (2) seed moves k chunks of one relevant unit out of the 12-passage head in every arm; each head then refills from just
    below it — arm U's head12 from U ranks 12..12+k-1 (and its headN, when 12+k > N, from U ranks N..12+k-1 — a subset), arm
    T10's head12 from T10 ranks e..e+k-1 (e = min(T10's >= tau count, 12)). Which unit is picked needs a label, so this is
    an UPPER bound: a movable governed question is EXPOSED at k when any of those slots was never POOLED (membership only).

    Refuse or report: with ``r_count_seeded_known_good`` and NO ``r_count_seeded_unjudged`` (the pinned Rev 3 rule) a single
    unjudged refill reads the seeded copy UNREADABLE and the whole reading NO READING — a pool-depth failure no grade can
    repair, so k = 1 exposure REFUSES the tag (the CLAUDE.md rule: a rehearsal driver's pass criterion IS a criterion; the
    remedy is label-free, a pool top-up of the slots ``exposed_slots_by_k["1"]`` names). k = 2, 3 are printed only (they need a
    multi-chunk unit, a label property). Under "miss" an unjudged refill can no longer void the check, so the class is
    REPORT-ONLY."""
    policy = params.get(fr.SEEDED_UNJUDGED_KEY)
    by_k: dict[str, dict[str, int]] = {}
    slots_by_k: dict[str, list[dict[str, Any]]] = {}
    movable = [q for q in count_q if "U" in by_q[q]["arms"] and fr.is_movable(by_q[q]["arms"]["U"])]
    for k in REFILL_K:
        cell = {"questions_exposed": 0, "U_head12_or_headN": 0, "T10_head12": 0}
        slots: list[dict[str, Any]] = []
        for q in movable:
            arms = by_q[q]["arms"]
            windows = [("U", fr.KEEP_TOP)]
            if "T10" in arms:
                t = arms["T10"]
                e = min(
                    sum(1 for _c, s in t["reranked"] if float(s) >= float(t["tau"])), fr.KEEP_TOP
                )
                windows.append(("T10", e))
            hit = {"U": False, "T10": False}
            for arm, start in windows:
                ids = [str(c) for c, _s in arms[arm]["reranked"]]
                for i in range(start, start + k):
                    if i < len(ids) and (q, ids[i]) not in judged:
                        hit[arm] = True
                        slots.append({"qid": q, "arm": arm, "rank": i + 1, "chunk": ids[i]})
            cell["U_head12_or_headN"] += int(hit["U"])
            cell["T10_head12"] += int(hit["T10"])
            cell["questions_exposed"] += int(hit["U"] or hit["T10"])
        by_k[str(k)] = cell
        slots_by_k[str(k)] = slots
    return {
        "class": "seeded refill coverage (label-free upper bound; pool membership only)",
        "n_movable_governed": len(movable),
        "by_k": by_k,
        # the UNPOOLED refill slots by k (rank = 1-based position in the arm's rerank order): what a pool top-up must add
        # before the tag. Label-free membership facts (qid / arm / rank / chunk id; no text, no grade) — Fable seedfix r1 MAJOR-4
        "exposed_slots_by_k": slots_by_k,
        "unjudged_policy": policy,
        "refuses": policy is None and by_k["1"]["questions_exposed"] > 0,
        "mode": "REFUSES at k=1"
        if policy is None
        else f"REPORT-ONLY ({fr.SEEDED_UNJUDGED_KEY}={policy})",
    }


def gated_rules(strata: set[str]) -> tuple[tuple[str, ...], str]:
    """Which rules gate the tag: ``oi341x_fliprules.gated_rules`` (lane RCF moved it there so the reader stamps the same
    scope). A W9-F load gates R-COUNT ONLY — owner ruling R-132-8 (PREREG-oi341x card C0 scope): R-POOL, R-LLMK and R-SEL
    print REPORT-ONLY there and the capture carries only the 2 arms R-COUNT reads (U, T10). Every other load: R3.2's three
    gated rules, unchanged. A MIXED load never reaches here (``check_loaded_strata`` refuses it in ``main``)."""
    return fr.gated_rules(strata)


def check(
    rows: list[dict[str, Any]],
    judged: set[tuple[str, str]],
    params: Mapping[str, Any],
    *,
    sel_arm: str = "U",
):
    """Every rule's structural reachability (see the module docstring). Raises FlipRefused on a pair with no class."""
    qclass = fr._row_classes(params, rows)
    sels = fr._sels(rows)
    by_q = {str(r["qid"]): r for r in rows}
    allq = sorted(by_q)
    enru = [q for q in allq if fr._is_enru(by_q[q])]
    rep = (*fr.POPULATIONS,)
    out: dict[str, Any] = {}
    out["R-POOL"] = _flip_rule(
        by_q, sels, judged, params, qclass, name="R-POOL", qids=allq,
        primary={"U12_vs_T10": (("U", "head12"), ("T10", "head12"))},
        known_worse={"KW_Ushuf12_vs_T10": (("U", "ushuf12"), ("T10", "head12")),
                     "KW_d25_vs_T10": (("d25", "head12"), ("T10", "head12"))},
        populations=rep,
    )  # fmt: skip
    count_strata = params.get("r_count_strata")
    count_q = (
        allq
        if count_strata is None
        else [q for q in allq if by_q[q].get("stratum") in count_strata]
    )
    # session 133 (lane RCB, PLAN-W9F43 S1 (c)): R-COUNT's direction floors are A3's (R3.9, ``_count_floor_params``) over the
    # MOVABLE governed questions of this LABEL-FREE capture; absent ``r_count_floor_frac`` they are the plain net_min_* (Rev 2)
    count_params, a3_floors = fr._count_floor_params(params, rows, count_q)
    out["R-COUNT"] = _flip_rule(
        by_q, sels, judged, count_params, qclass, name="R-COUNT", qids=count_q,
        primary={"UheadN_vs_U12": (("U", "headN"), ("U", "head12")),
                 "UheadN_vs_T10": (("U", "headN"), ("T10", "head12"))},
        known_worse={"KW_UfusedN_vs_U12": (("U", "fusedN"), ("U", "head12"))},
        populations=rep, vacuous_worse=("UheadN_vs_U12",),
    )  # fmt: skip
    out["R-COUNT"]["r_count_strata"] = count_strata
    out["R-COUNT"]["a3_floors"] = a3_floors
    out["R-COUNT"]["a3_floors_bound"] = (
        "label-free upper bound on the reader's floors: A3's form over the PRE-A2 capture; the reader's post-A2 movable "
        "count can only be smaller, so its floors are never stricter than these (lane RCF, Fable RCB r1 NIT-1)"
    )
    out["R-COUNT"].update(_movable_min(rows, params, count_strata))
    if params.get("r_count_seeded_known_good") is True:
        cov = seeded_refill_coverage(by_q, judged, count_q, params)
        out["R-COUNT"]["seeded_refill_coverage"] = cov
        if cov["refuses"]:
            out["R-COUNT"]["blockers"].append(
                f"seeded refill coverage: {cov['by_k']['1']['questions_exposed']} movable governed question(s) whose "
                "one-chunk seeded refill (R-132-12 (2)) lands on an UNPOOLED slot — under the pinned rule (no "
                f"{fr.SEEDED_UNJUDGED_KEY}) one such refill reads the seeded copy UNREADABLE -> NO READING whatever the "
                'lever does: top up the slots seeded_refill_coverage.exposed_slots_by_k["1"] names (label-free) or '
                "register the key, before the tag"
            )
            out["R-COUNT"]["reachable"] = False
    if out["R-COUNT"]["n_movable_min_met"] is False:
        out["R-COUNT"]["blockers"].append(
            f"n_movable_capture {out['R-COUNT']['n_movable_capture']} < r_count_n_movable_min "
            f"{out['R-COUNT']['r_count_n_movable_min']} (R3.9: the round is under-powered — the reader reads UNREADABLE; "
            "top up with deeper-pool questions or re-pool, never read)"
        )
        out["R-COUNT"]["reachable"] = False
    active = [
        q for q in allq if sel_arm in by_q[q]["arms"] and fr.is_active(by_q[q]["arms"][sel_arm])
    ]
    need = int(params["r_sel_n_active_min"])
    out["R-SEL"] = {
        "rule": "R-SEL",
        "report_only": "R-114-1",
        "n_active": len(active),
        "n_active_by_stratum": _count_strata(by_q, active),
        "r_sel_n_active_min": need,
        "headroom": len(active) - need,
        "reachable": len(active) >= need,
        "blockers": []
        if len(active) >= need
        else [f"n_active {len(active)} < r_sel_n_active_min {need}"],
    }
    out["R-LLMK"] = _llmk(by_q, sels, judged, params, qclass, enru=enru)
    if params.get(fr.PRODUCTION_KEYS[0]) is not None:
        n = int(params["r_llmk_fixed_n"])
        pa = str(params[fr.PRODUCTION_KEYS[0]]).format(N=n)
        pb = str(params[fr.PRODUCTION_KEYS[1]]).format(N=n)
        out["R-POOL-production-row"] = {
            "report_only": True,
            "PROD_vs_base": _by_class(
                by_q, sels, judged, (pa, "head12"), (pb, "head12"), enru, qclass
            ),
            "KW_prod_ushuf12_vs_base": _by_class(
                by_q, sels, judged, (pa, "ushuf12"), (pb, "head12"), enru, qclass
            ),
        }
    gated, scope = gated_rules({str(r.get("stratum")) for r in rows})
    unreachable = [r for r in gated if not out[r]["reachable"]]
    tight_all = [
        f"{r}:{c}"
        for r in ("R-POOL", "R-COUNT")
        for c, d in out[r]["direction"].items()
        if d["tight"]
    ] + (["R-LLMK:same_cell"] if out["R-LLMK"]["same_cell"]["direction"]["tight"] else [])
    # lane RCF (Fable RCB r1 NIT-3): ``tight`` lists GATED rules only; a non-gated rule's tight line is report-only
    tight = [t for t in tight_all if t.split(":", 1)[0] in gated]
    return {
        "rules": out,
        "gated_rules": list(gated),
        "gated_scope": scope,
        "gated_unreachable": unreachable,
        "r_count_movable": {
            "n_movable_capture": out["R-COUNT"]["n_movable_capture"],
            "r_count_n_movable_min": out["R-COUNT"]["r_count_n_movable_min"],
            "met": out["R-COUNT"]["n_movable_min_met"],
        },
        "tight": tight,
        "tight_report_only": [t for t in tight_all if t not in tight],
        "tag_admissible": not unreachable,
    }  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--prereg", type=Path, required=True)
    ap.add_argument("--pilot-capture", type=Path, nargs="+")
    ap.add_argument("--pilot-pool", type=Path)
    ap.add_argument("--pilot-need-groups", type=Path)
    ap.add_argument("--enru-capture", type=Path, nargs="+")
    ap.add_argument("--enru-pool", type=Path)
    ap.add_argument("--enru-need-groups", type=Path)
    # session 133 (PLAN-W9F43 S1 (a)): the W9-F strata, label-free (no pack argument)
    fr.add_w9f_stratum_args(ap, with_pack=False)
    ap.add_argument("--sel-arm", default="U")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    text = args.prereg.read_text(encoding="utf-8")
    try:
        params = fr.parse_params(text)
        strata: list[tuple[str, list[Path], Path, Path]] = []
        if args.pilot_capture:
            if not (args.pilot_pool and args.pilot_need_groups):
                raise fr.FlipRefused("--pilot-capture needs --pilot-pool --pilot-need-groups")
            strata.append(("pilot", args.pilot_capture, args.pilot_pool, args.pilot_need_groups))
        if args.enru_capture:
            if not (args.enru_pool and args.enru_need_groups):
                raise fr.FlipRefused("--enru-capture needs --enru-pool --enru-need-groups")
            strata.append(("enru", args.enru_capture, args.enru_pool, args.enru_need_groups))
        strata.extend(
            (t, c, pl, ng) for t, c, pl, ng, _pk in fr.w9f_stratum_inputs(args, with_pack=False)
        )
        if not strata:
            raise fr.FlipRefused(
                "no stratum given: pass --pilot-*, --enru-*, or a W9-F stratum (--w9f-enru-* / --w9f-oi341-*)"
            )
        rows: list[dict[str, Any]] = []
        judged: set[tuple[str, str]] = set()
        for tag, cap, pool, ng in strata:
            s_rows, s_judged = load_stratum(cap, pool, ng, tag)
            if tag in fr.W9F_STRATA:
                fr.check_w9f_pairs(s_rows, tag)
            clash = {str(r["qid"]) for r in rows} & {str(r["qid"]) for r in s_rows}
            if clash:
                raise fr.FlipRefused(f"qid collision between the strata ({len(clash)} qid(s))")
            rows, judged = rows + s_rows, judged | s_judged
        # lane RCF (Fable RCB r1 MINOR-1 / MINOR-2): every governed stratum loaded, and no W9-F / pilot-or-enru mix
        fr.check_loaded_strata({str(r["stratum"]) for r in rows}, params)
        res = check(rows, judged, params, sel_arm=args.sel_arm)
    except fr.FlipRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    report = {
        "tool": "eval/tools/oi341x_pincheck.py",
        "label_free": "reads captures + pools (membership) + need-groups only; no pack is an input",
        "prereg": str(args.prereg),
        "prereg_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "rev3_keys_present": sorted(
            k for k in ("r_count_strata", *fr.SENSITIVITY_KEYS, *fr.PRODUCTION_KEYS) if k in params
        ),
        "questions_by_stratum": _count_strata(
            {str(r["qid"]): r for r in rows}, [str(r["qid"]) for r in rows]
        ),
        **res,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"tag_admissible": res["tag_admissible"], "gated_rules": res["gated_rules"],
                      "gated_unreachable": res["gated_unreachable"], "tight": res["tight"],
                      "r_count_movable": res["r_count_movable"]}))  # fmt: skip
    return 0 if res["tag_admissible"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
