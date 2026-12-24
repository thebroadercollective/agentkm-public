"""The WHOLE verdict rule of each conv-ask TEST CARD (lane READING; Card A = TEST-CARD-followup.md §2-§4, Card B =
TEST-CARD-consolidate.md §2-§4), read on one SEAT: an arm and repeat read in the card's real-arm seat against a
baseline arm and repeat. :mod:`convask.score` computes per-arm gates; this module applies the cards' §4 rule to them
(PASS / FAIL / NO READING with the cards' precedence), so C3 known-good / known-bad and the C4 rerun print the whole
verdict, and it simulates P(same whole verdict) by resampling ITEMS (C4 P_SAME).

Every input is counts / scores / labels (no text). A seat is first reduced to a :class:`Seat` table keyed by item, so
an item-cluster resample is a re-draw of items (:func:`resample`).

Card A (per follow-up turn; item-cluster CIs):

* A1a class Q: Δ AQ (seat − baseline); PASS = mean ≥ T_Q (= 2 NF_Q) and CI lower > 0; FAIL = CI upper < T_Q;
* A1b class S sanity: SEPARATES = mean ≥ T_S (= 2 NF_S) and CI lower > 0, else NO READING (never FAIL);
* A8 topic switches: Δ AQ; PASS = CI lower > −NF_TS; FAIL = CI upper < −NF_TS;
* A2 faithfulness (all follow-ups, ×100): PASS = CI lower > −NF_A2; FAIL = CI upper < −NF_A2;
* A3-A7: :data:`convask.score.GATES` Wilson gates on the seat's records (A3 A5 A6 A7) and interpretation units (A4);
* P1 cells (class Q Δ per P1 evidence language): FAIL = CI upper < −NF_P1; HOLDS = mean ≥ −NF_P1; else NO READING;
* faults → NO READING: not-applicable share of drilldown_named turns > 25 %, a floor C4 has not written, and the
  caller's (void leg, judge errors > 2 %, C4 P_same < 0.95).

Card B (per consolidation; item CIs): B1 Δ completeness ×100 and B4 Δ faithfulness ×100 vs the baseline (PASS = CI
lower > −NF, FAIL = CI upper < −NF); B2-dup mean ≤ 0.10 (CI); B2-org Wilson ≥ 0.70 on by-topic; B3 Wilson ≥ 0.60 per
correction (ALL corrections of the seat arm); B5 Wilson ≥ 0.85 on the seat's first-draft pieces; faults: fewer than
40/48 (the same share of the pack) conversations with every turn answered, a missing floor, the caller's.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from convask import arms as AR
from convask import score as S
from convask.judge import kmeval
from convask.pack_schema import PackItem

CLASS_Q: frozenset[str] = frozenset({"clarification", "drilldown", "new_aspect"})
CLASS_S: frozenset[str] = frozenset({"correction", "reshape", "drilldown_named"})
CLASS_TS: frozenset[str] = frozenset({"topic_switch"})
SEP_MULT = 2.0
#: Card A §1: more than this share of drilldown_named turns not-applicable -> NO READING.
NA_MAX_SHARE = 0.25
#: Card B §4: fewer than 40 of 48 conversations with all turns answered -> NO READING (the same share of any pack).
ANSWERED_MIN_SHARE = 40 / 48
#: R-129-13 / the cards' §4: a C4 P_same below this is NO READING.
P_SAME_MIN = 0.95
#: Card B row B2-org.
B2ORG = S.Gate("B2-org", "consolidate", "organised by topic", 0.70)
PASS, FAIL, NO_READING = S.PASS, S.FAIL, S.NO_READING
SEPARATES = "SEPARATES"
HOLDS = "HOLDS"
N_BOOT = 10_000
SEED = 20261108

#: Card A floors (points) and Card B floors the whole rule reads.
A_FLOORS: tuple[str, ...] = ("NF_Q", "NF_S", "NF_TS", "NF_A2")
B_FLOORS: tuple[str, ...] = ("NF_B1", "NF_B4")


@dataclass(frozen=True)
class Seat:
    """One seat's per-item table. ``maps[name] = {item: {unit: value}}``; ``props[gate] = {item: [bool, ...]}``."""

    card: str
    maps: dict[str, dict[str, dict[str, float]]]
    props: dict[str, dict[str, list[bool]]]
    items: tuple[str, ...]
    p1: dict[str, str] = field(default_factory=dict)
    faults: tuple[str, ...] = ()
    meta: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------------------------------------------ building seats


def _by_item(m: Mapping[str, float]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = defaultdict(dict)
    for k, v in m.items():
        out[k.split("#")[0]][k] = float(v)
    return dict(out)


def _pu(
    scored: Sequence[Mapping[str, Any]],
    arm: str,
    rep: int,
    task: str,
    metric: str,
    types: frozenset[str] | None = None,
    pts: float = 1.0,
) -> dict[str, dict[str, float]]:
    m = S.per_unit(
        scored,
        arm,
        task=task,
        metric=metric,
        followups_only=task == "answer",
        repeat=rep,
        follow_up_types=types,
    )
    return _by_item({k: pts * v for k, v in m.items()})


def _records(records: Sequence[Mapping[str, Any]], arm: str, rep: int) -> list[Mapping[str, Any]]:
    return [
        r
        for r in records
        if r.get("type") == "turn"
        and r.get("ok")
        and r.get("arm") == arm
        and r.get("repeat") == rep
    ]


def _det_props(
    recs: Sequence[Mapping[str, Any]], gids: Sequence[str]
) -> dict[str, dict[str, list[bool]]]:
    out: dict[str, dict[str, list[bool]]] = {g: defaultdict(list) for g in gids}
    for r in recs:
        vals = S.deterministic_gate_values([r])
        for g in gids:
            if vals.get(g):
                out[g][str(r["item_id"])].extend(vals[g])
    return {g: dict(v) for g, v in out.items()}


def p1_cells(meta: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """item -> evidence language for the P1 cells (pack meta ``pclass`` P1: English conversation over ru/zh/es)."""
    return {
        i: str(m.get("evidence_language"))
        for i, m in meta.items()
        if m.get("pclass") == "P1" and m.get("evidence_language")
    }


def build_a(
    pack: Sequence[PackItem],
    scored: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    *,
    seat: tuple[str, int],
    base: tuple[str, int],
    meta: Mapping[str, Mapping[str, Any]] | None = None,
    faults: Sequence[str] = (),
) -> Seat:
    """Card A's seat table: ``seat`` (arm, repeat) read in the CONV seat against ``base`` (arm, repeat)."""
    (xa, xr), (ya, yr) = seat, base
    maps = {
        "q_x": _pu(scored, xa, xr, "answer", "score", CLASS_Q),
        "q_y": _pu(scored, ya, yr, "answer", "score", CLASS_Q),
        "s_x": _pu(scored, xa, xr, "answer", "score", CLASS_S),
        "s_y": _pu(scored, ya, yr, "answer", "score", CLASS_S),
        "ts_x": _pu(scored, xa, xr, "answer", "score", CLASS_TS),
        "ts_y": _pu(scored, ya, yr, "answer", "score", CLASS_TS),
        "f_x": _pu(scored, xa, xr, "answer", "faithfulness", None, 100.0),
        "f_y": _pu(scored, ya, yr, "answer", "faithfulness", None, 100.0),
    }
    props = _det_props(_records(records, xa, xr), ("A3", "A5", "A6", "A7"))
    a4: dict[str, list[bool]] = defaultdict(list)
    for r in scored:
        if (
            r["arm"] == xa
            and r["repeat"] == xr
            and r["task"] == "interpretation"
            and r.get("scored")
            and r.get("follow_up_type") in AR.DERIVED_TYPES[AR.ARM_RAW_USER_TEXT]
        ):
            a4[str(r["item_id"])].append(bool(r["standalone_adequate"]))
    props["A4"] = dict(a4)
    # Card A §1 not-applicable share of the drilldown_named turns (the conv arm's records of the seat repeat)
    named = sum(1 for it in pack for t in it.turns if t.follow_up_type == "drilldown_named")
    na = 0
    types = {it.item_id: [t.follow_up_type for t in it.turns] for it in pack}
    for r in records:
        if (
            r.get("type") == "not_applicable"
            and r.get("arm") == AR.ARM_CONV
            and r.get("repeat") == xr
        ):
            ft = types.get(str(r.get("item_id")), [])
            k = int(r.get("turn") or 0)
            na += int(k < len(ft) and ft[k] == "drilldown_named")
    f = list(faults)
    share = na / named if named else 0.0
    if share > NA_MAX_SHARE:
        f.append(f"not-applicable share {share:.3f} of drilldown_named turns > {NA_MAX_SHARE}")
    items = sorted({i for m in maps.values() for i in m} | {i for p in props.values() for i in p})
    return Seat(
        "A",
        maps,
        props,
        tuple(items),
        p1_cells(meta or {}),
        tuple(f),
        {"seat": list(seat), "base": list(base), "not_applicable": na, "drilldown_named": named},
    )


def answered_items(
    pack: Sequence[PackItem],
    records: Sequence[Mapping[str, Any]],
    texts: Mapping[tuple[str, int, str, str], Mapping[str, Any]],
    rep: int,
    arm: str = AR.ARM_CONV,
) -> list[str]:
    """Items whose every scripted turn of ``arm`` / ``rep`` is answered (ok, status not error, non-empty answer)."""
    ok: dict[str, set[int]] = defaultdict(set)
    for r in records:
        if (
            r.get("type") == "turn"
            and r.get("ok")
            and r.get("arm") == arm
            and r.get("repeat") == rep
            and r.get("turn") != S.CONSOLIDATE
            and r.get("status") != "error"
        ):
            t = texts.get((str(r["item_id"]), rep, arm, str(r["turn"]))) or {}
            if str(t.get("markdown") or "").strip():
                ok[str(r["item_id"])].add(int(r["turn"]))
    return sorted(
        it.item_id for it in pack if ok.get(it.item_id, set()) >= set(range(len(it.turns)))
    )


def build_b(
    pack: Sequence[PackItem],
    scored: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    texts: Mapping[tuple[str, int, str, str], Mapping[str, Any]],
    *,
    seat: tuple[str, int],
    base: tuple[str, int],
    faults: Sequence[str] = (),
    b3_cannot_certify: bool = False,
) -> Seat:
    """Card B's seat table: ``seat`` (arm, repeat) read in the CONSOLIDATED seat against ``base`` (arm, repeat).
    ``b3_cannot_certify``: the R-141-17 clean subset cannot FAIL the B3 known-bad, so B3 reads NO READING here."""
    (xa, xr), (ya, yr) = seat, base
    maps = {
        "c_x": _pu(scored, xa, xr, "consolidate", "completeness", None, 100.0),
        "c_y": _pu(scored, ya, yr, "consolidate", "completeness", None, 100.0),
        "f_x": _pu(scored, xa, xr, "consolidate", "faithfulness", None, 100.0),
        "f_y": _pu(scored, ya, yr, "consolidate", "faithfulness", None, 100.0),
        "dup_x": _pu(scored, xa, xr, "consolidate", "duplicate_rate"),
    }
    org: dict[str, list[bool]] = defaultdict(list)
    b3: dict[str, list[bool]] = defaultdict(list)
    for r in scored:
        if r["arm"] != xa or r["repeat"] != xr or r["task"] != "consolidate" or not r.get("scored"):
            continue
        org[str(r["item_id"])].append(r.get("organisation") == "by-topic")
        n = int(r.get("corrections") or 0)
        if n:
            h = round(float(r.get("corrections_honoured") or 0.0) * n)
            b3[str(r["item_id"])].extend([True] * h + [False] * (n - h))
    props = {"B2-org": dict(org), "B3": dict(b3)}
    props.update(_det_props(_records(records, xa, xr), ("B5",)))
    answered = answered_items(pack, records, texts, xr)
    f = list(faults)
    need = math.ceil(ANSWERED_MIN_SHARE * len(pack))
    if len(answered) < need:
        f.append(
            f"{len(answered)} of {len(pack)} conversations with every turn answered (< {need})"
        )
    items = sorted({i for m in maps.values() for i in m} | {i for p in props.values() for i in p})
    return Seat(
        "B",
        maps,
        props,
        tuple(items),
        {},
        tuple(f),
        {
            "seat": list(seat),
            "base": list(base),
            "answered_items": len(answered),
            "b3_cannot_certify": b3_cannot_certify,
        },
    )


# ------------------------------------------------------------------------------------------------ the rule


def _flat(m: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    return {u: v for d in m.values() for u, v in d.items()}


def _delta(
    a: Mapping[str, Mapping[str, float]],
    b: Mapping[str, Mapping[str, float]],
    n_boot: int,
    seed: int,
    items: frozenset[str] | None = None,
) -> dict[str, Any]:
    fa, fb = _flat(a), _flat(b)
    if items is not None:
        fa = {k: v for k, v in fa.items() if k.split("#")[0] in items}
        fb = {k: v for k, v in fb.items() if k.split("#")[0] in items}
    shared = sorted(set(fa) & set(fb))
    if not shared:
        return {"n": 0, "items": 0, "mean": None, "lo": None, "hi": None}
    st = kmeval("kmeval.stats")
    clusters = {k: k.split("#")[0] for k in shared}
    pd = st.paired_bootstrap_delta(
        {k: fa[k] for k in shared},
        {k: fb[k] for k in shared},
        n=n_boot,
        seed=seed,
        tolerance=1.0,
        clusters=clusters,
    )
    return {
        "n": pd.n,
        "items": len(set(clusters.values())),
        "mean": pd.delta,
        "lo": pd.lo,
        "hi": pd.hi,
    }


def _no_harm(d: dict[str, Any], nf: float | None) -> str:
    if d["n"] == 0 or nf is None:
        return NO_READING
    return PASS if d["lo"] > -nf else (FAIL if d["hi"] < -nf else NO_READING)


def _prop(props: Mapping[str, Sequence[bool]], g: S.Gate) -> dict[str, Any]:
    return S.proportion_gate([x for v in props.values() for x in v], g)


def _floor_faults(floors: Mapping[str, Any], names: Sequence[str]) -> list[str]:
    return [f"floor {n} not written by C4" for n in names if floors.get(n) is None]


def _whole(gates: Mapping[str, Mapping[str, Any]], faults: Sequence[str]) -> str:
    """The cards' §4 precedence: an instrument fault -> NO READING; else any FAIL -> FAIL; else any NO READING ->
    NO READING; else PASS. A gate marked ``sanity`` reads SEPARATES or NO READING; ``holds`` cells read HOLDS."""
    if faults:
        return NO_READING
    vs = [g["verdict"] for g in gates.values()]
    if FAIL in vs:
        return FAIL
    if any(v == NO_READING for v in vs):
        return NO_READING
    return PASS


def verdict_a(
    seat: Seat, floors: Mapping[str, Any], *, n_boot: int = N_BOOT, seed: int = SEED
) -> dict[str, Any]:
    """Card A §4 on one seat."""
    nf_q, nf_s, nf_ts, nf_a2 = (floors.get(k) for k in A_FLOORS)
    m = seat.maps
    g: dict[str, dict[str, Any]] = {}
    d = _delta(m["q_x"], m["q_y"], n_boot, seed)
    t_q = None if nf_q is None else SEP_MULT * float(nf_q)
    if d["n"] == 0 or t_q is None:
        v = NO_READING
    else:
        v = PASS if (d["mean"] >= t_q and d["lo"] > 0) else (FAIL if d["hi"] < t_q else NO_READING)
    g["A1a"] = {**d, "bar": t_q, "verdict": v}
    d = _delta(m["s_x"], m["s_y"], n_boot, seed)
    t_s = None if nf_s is None else SEP_MULT * float(nf_s)
    sep = d["n"] > 0 and t_s is not None and d["mean"] >= t_s and d["lo"] > 0
    g["A1b"] = {**d, "bar": t_s, "sanity": True, "verdict": SEPARATES if sep else NO_READING}
    d = _delta(m["ts_x"], m["ts_y"], n_boot, seed)
    g["A8"] = {**d, "bar": None if nf_ts is None else -float(nf_ts), "verdict": _no_harm(d, nf_ts)}
    d = _delta(m["f_x"], m["f_y"], n_boot, seed)
    g["A2"] = {**d, "bar": None if nf_a2 is None else -float(nf_a2), "verdict": _no_harm(d, nf_a2)}
    for gid in ("A3", "A4", "A5", "A6", "A7"):
        g[gid] = _prop(seat.props.get(gid, {}), S.GATES[gid])
    cells: dict[str, dict[str, Any]] = {}
    nf_p1 = dict(floors.get("NF_P1") or {})
    for lang in sorted(set(seat.p1.values())):
        its = frozenset(i for i, lg in seat.p1.items() if lg == lang)
        d = _delta(m["q_x"], m["q_y"], n_boot, seed, its)
        nf = nf_p1.get(lang)
        if d["n"] == 0 or nf is None:
            v = NO_READING
        elif d["hi"] < -float(nf):
            v = FAIL
        else:
            v = HOLDS if d["mean"] >= -float(nf) else NO_READING
        cells[f"P1 {lang}"] = {**d, "bar": None if nf is None else -float(nf), "verdict": v}
    faults = list(seat.faults) + _floor_faults(floors, A_FLOORS)
    faults += [
        f"floor NF_P1 {lg} not written by C4"
        for lg in sorted(set(seat.p1.values()))
        if nf_p1.get(lg) is None
    ]
    rule_gates = {k: v for k, v in g.items() if k != "A1b"}
    rule_gates.update(
        {
            k: {**v, "verdict": PASS if v["verdict"] == HOLDS else v["verdict"]}
            for k, v in cells.items()
        }
    )
    if g["A1b"]["verdict"] != SEPARATES:
        rule_gates["A1b"] = {"verdict": NO_READING}
    return {
        "card": "A",
        "seat": seat.meta,
        "gates": g,
        "p1_cells": cells,
        "faults": faults,
        "verdict": _whole(rule_gates, faults),
    }


def verdict_b(
    seat: Seat, floors: Mapping[str, Any], *, n_boot: int = N_BOOT, seed: int = SEED
) -> dict[str, Any]:
    """Card B §4 on one seat."""
    nf_b1, nf_b4 = (floors.get(k) for k in B_FLOORS)
    m = seat.maps
    g: dict[str, dict[str, Any]] = {}
    d = _delta(m["c_x"], m["c_y"], n_boot, seed)
    g["B1"] = {**d, "bar": None if nf_b1 is None else -float(nf_b1), "verdict": _no_harm(d, nf_b1)}
    d = _delta(m["f_x"], m["f_y"], n_boot, seed)
    g["B4"] = {**d, "bar": None if nf_b4 is None else -float(nf_b4), "verdict": _no_harm(d, nf_b4)}
    dup = _flat(m["dup_x"])
    if dup:
        mean, lo, hi = kmeval("kmeval.stats").bootstrap_mean(dict(dup), n=n_boot, seed=seed)
        gd = S.GATES["B2-dup"]
        g["B2-dup"] = {
            "n": len(dup),
            "mean": mean,
            "lo": lo,
            "hi": hi,
            "bar": gd.bar,
            "verdict": S._three_way(lo, hi, gd),
        }
    else:
        g["B2-dup"] = {
            "n": 0,
            "mean": None,
            "lo": None,
            "hi": None,
            "bar": 0.10,
            "verdict": NO_READING,
        }
    g["B2-org"] = _prop(seat.props.get("B2-org", {}), B2ORG)
    g["B3"] = _prop(seat.props.get("B3", {}), S.GATES["B3"])
    if seat.meta.get("b3_cannot_certify"):
        # R-141-17 / lane READING r1: the (d) arm cannot fail on this pack's clean subset, so B3 is not certified
        g["B3"] = {
            **g["B3"],
            "verdict": NO_READING,
            "cannot_certify": "owner design question (R-141-17)",
        }
    g["B5"] = _prop(seat.props.get("B5", {}), S.GATES["B5"])
    faults = list(seat.faults) + _floor_faults(floors, B_FLOORS)
    return {
        "card": "B",
        "seat": seat.meta,
        "gates": g,
        "faults": faults,
        "verdict": _whole(g, faults),
    }


def verdict(seat: Seat, floors: Mapping[str, Any], **kw: Any) -> dict[str, Any]:
    return (verdict_a if seat.card == "A" else verdict_b)(seat, floors, **kw)


# ------------------------------------------------------------------------------------------------ P_same


def resample(seat: Seat, rng: np.random.Generator) -> Seat:
    """One item-cluster resample: items drawn with replacement, each copy renamed ``<item>~<k>`` (its units too)."""
    items = list(seat.items)
    pick = [items[int(i)] for i in rng.integers(0, len(items), size=len(items))] if items else []
    maps: dict[str, dict[str, dict[str, float]]] = {}
    for name, m in seat.maps.items():
        out: dict[str, dict[str, float]] = {}
        for k, it in enumerate(pick):
            if it in m:
                new = f"{it}~{k}"
                out[new] = {new + u[len(it) :]: v for u, v in m[it].items()}
        maps[name] = out
    props = {
        gid: {f"{it}~{k}": p[it] for k, it in enumerate(pick) if it in p}
        for gid, p in seat.props.items()
    }
    p1 = {f"{it}~{k}": seat.p1[it] for k, it in enumerate(pick) if it in seat.p1}
    return Seat(
        seat.card,
        maps,
        props,
        tuple(f"{it}~{k}" for k, it in enumerate(pick)),
        p1,
        seat.faults,
        seat.meta,
    )


def p_same(
    seat: Seat,
    floors: Mapping[str, Any],
    observed: str,
    *,
    n_outer: int = 2000,
    n_inner: int = 1000,
    seed: int = SEED,
) -> dict[str, Any]:
    """P(same WHOLE verdict) over ``n_outer`` item-cluster resampled reruns (each read under the whole rule with
    ``n_inner`` bootstrap resamples; a different or inconclusive verdict counts as different)."""
    rng = np.random.default_rng(seed + 31)
    same = 0
    tally: dict[str, int] = defaultdict(int)
    for i in range(n_outer):
        v = verdict(resample(seat, rng), floors, n_boot=n_inner, seed=seed + 101 + i)["verdict"]
        tally[v] += 1
        same += int(v == observed)
    return {
        "observed": observed,
        "n_outer": n_outer,
        "n_inner": n_inner,
        "p_same": same / n_outer if n_outer else None,
        "verdicts": dict(sorted(tally.items())),
    }


def digest(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
