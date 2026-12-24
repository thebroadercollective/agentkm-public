"""XPROMPT — LEG S's LABEL-FREE BOUNDS (TASKPLAN-XB2 r2 XB2-D; DESIGN-XPROMPT 10.4 M1-M3; CARD-XPROMPT 6.1 H4).

At S2 no label of THIS round exists. Each key fact of XC2-DS-1 is scored by PRODUCTION'S OWN READING A rule
(``xc2.score._a_outcome``, imported; tier 1 by ``xc2.tiers``) TWICE: once with every label the verdict cache does not
serve filled PESSIMISTICALLY (READING A "DIFFERENT", READING B "U") and once OPTIMISTICALLY (A "SAME", B "S"). The key
fact is DECIDED CORRECT when the pessimistic pass reads CORRECT (no label still to come can undo it) and POSSIBLY
CORRECT when the optimistic pass does; the rest are decided not correct. So, per arm, language, view and rep:

  LOWER = decided-correct key facts / key facts;  UPPER = possibly-correct / key facts;  UNDECIDED = the difference.

READING B's labels count too: a cached PARTIAL pair whose fact's B label is not cached may still be upgraded by the
supported-qualifier rule, so it is undecided, not wrong. The bound is MONOTONE: a label served later only narrows
it (a decided key fact never moves), and LOWER <= UPPER everywhere (asserted per key fact).

  M1 (H4's figure): the union view, reps POOLED (K-7): LOWER(T-bar) and UPPER(X) per language; the margins block of
     ``S.reading_a_bounds`` from S-T rep 0 against rep 1 on LOWER (per passage [decided correct, key facts]; the
     ONE margins rule of xprompt.margins). ``verdict s2`` reads H4 from it; this tool decides nothing.
  M2: the cache-served share of the labels each arm's facts need (READING A pairs, READING B facts), distinct keys.
  M3: LOWER / UPPER restricted to the key facts whose key subject P4's lowercase rule flags (en 29, ru 21 by the
     design's count), when the census copy (xprompt.census, XB2-C) is importable; else printed NOT COMPUTED.
  RESOLUTION (report-only, deterministic): the smallest uniform READING A loss the comparison is sure to show given
     both arms' undecided shares: margin + undecided(T-bar) + undecided(X).

DOORS. The namespace computed from the lane's own bytes (the rubric files, the dataset door's manifest sha256, the
key version, the rater model and ``xc2_main.rendering_sha()``) must equal the cache directory's namespace.json, the
directory's name and the rules' ``figures/S.reading_a_bounds/namespace`` (until the card files that value, of record
REFUSES and --not-a-reading notes it). The cache is read by ``xc2_main.load_cache`` (servable rows only; never
edited). Of record each run's run.json must say adapter live, of_record true, not void, its arm T / X. A seeded MASK
of the served cache (``--mask-share P --mask-seed N``, in memory only: eval/silver is never written) widens the
bound for the known-good of the bound itself and is NOT A READING.

EVAL.14 (CD-1): before the r3 tag this tool is run only on the r2 round's PUBLISHED cache with the r2 predictions
(KG0) and on synthesized outputs; it is never pointed at S1's predictions joined to the cache before the tag.

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -m xprompt.legs_bounds --t D --x D \\
        --cache eval/silver/xc2-cache/3a3d5a92aa422f31 --rules RULES --out legs-bounds.json \\
        [--mask-share P --mask-seed N] [--not-a-reading]

    python -m xprompt.legs_bounds kg-check --r2-run D --r2-report report.json --cache C --shares 0.3,0.7 \\
        --mask-seed N      (the bound's own known-good; NOT A READING; exit 3 when a labelled count falls outside)

A run dir D holds one ``*.xc2-predictions.jsonl`` (the harness shape, unchanged) and its run.json. Rep selection is in
the function API (``build(..., t_reps=, x_reps=)``) for the known-good on one file (KG0: rep 0 as T, rep 1 as X).
Output: text-free (counts, rates, hashes, run dir names), byte-deterministic. No model, no DB, no network.
Exit codes: 0 done, 2 refused.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from xprompt import margins as MG

BOUNDS_SCHEMA = "xp-legs-bounds/1"
REPO = Path(__file__).resolve().parents[3]
KIT_DIR = REPO / "scripts" / "xc2"
FIGURE = "S.reading_a_bounds"
#: the pessimistic and optimistic fills of a label the cache does not serve (READING A / READING B)
WORST = {"A": "DIFFERENT", "B": "U"}
BEST = {"A": "SAME", "B": "S"}


def _kit() -> tuple[Any, Any]:
    """The XC2 kit's modules (imported, never copied: scripts/xc2 is guarded)."""
    if str(KIT_DIR) not in sys.path:
        sys.path.insert(0, str(KIT_DIR))
    import xc2_lib as L
    import xc2_main as M

    return L, M


# ------------------------------------------------------------------------------------------------- doors
def computed_namespace() -> dict[str, Any]:
    """The cache validity set computed from THIS tree's bytes (xc2.score.namespace over the rubric files, the
    dataset door's manifest sha256, the key version, the rater model and the unit rendering's sha)."""
    from xc2 import dataset as ds
    from xc2 import score as S

    L, M = _kit()
    d = ds.load()
    return S.namespace(
        {
            "rubric": {r: {"sha256": L.sha256_file(L.RUBRIC_FILES[r])} for r in ("A", "B")},
            "stamp": {
                "dataset_manifest_sha256": d.manifest_sha256,
                "rendering_sha256": M.rendering_sha(),
            },
            "agent_model": L.AGENT_MODEL,
        }
    )


def namespace_door(
    rules: Mapping[str, Any], cache_dir: Path, not_a_reading: bool, computed: Mapping[str, Any]
) -> tuple[str, list[str]]:
    notes: list[str] = []
    ns = str(computed["namespace"])
    try:
        cache_ns = json.loads((cache_dir / "namespace.json").read_text(encoding="utf-8"))[
            "namespace"
        ]
    except (OSError, ValueError, KeyError) as e:
        raise MG.Refused(f"cache {cache_dir.name}: no readable namespace.json") from e
    if cache_ns != ns or cache_dir.name != ns:
        raise MG.Refused(
            f"namespace door: the lane's bytes give {ns}, the cache says {cache_ns} (directory {cache_dir.name}): "
            "the cache is not of this instrument (N4a)"
        )
    try:
        want = str(MG.get(rules, "figures", FIGURE, "namespace"))
    except MG.Refused:
        if not not_a_reading:
            raise
        notes.append(
            "NOT A READING: the rules data files no namespace for the M1 door (figures/S.reading_a_bounds/namespace)"
        )
        return ns, notes
    if want != ns:
        raise MG.Refused(
            f"namespace door: the rules require {want}, the lane's bytes give {ns} (N4a)"
        )
    return ns, notes


def run_door(
    run_dir: Path, arm: str, not_a_reading: bool
) -> tuple[Path, dict[str, Any], list[str]]:
    """(predictions path, a text-free record of the run, notes). Of record: adapter live, of_record, not void, the
    arm named. A run.json predictions sha that differs from the file refuses always."""
    preds = sorted(run_dir.glob("*.xc2-predictions.jsonl"))
    if len(preds) != 1:
        raise MG.Refused(f"run dir {run_dir.name}: {len(preds)} predictions files (one expected)")
    pred = preds[0]
    sha = MG.sha256_file(pred)
    rj_path = run_dir / "run.json"
    rj: dict[str, Any] = {}
    if rj_path.is_file():
        rj = json.loads(rj_path.read_text(encoding="utf-8"))
    rec = {
        "run_dir": run_dir.name,
        "predictions_sha256": sha,
        "adapter": rj.get("adapter"),
        "of_record": bool(rj.get("of_record")),
        "arm": rj.get("arm"),
        "void": rj.get("void"),
        "limit_units": rj.get("limit_units"),
    }
    if rj.get("predictions_sha256") not in (None, sha):
        raise MG.Refused(
            f"run dir {run_dir.name}: the predictions file is not the one run.json stamped"
        )
    if rj.get("void"):
        raise MG.Refused(f"run dir {run_dir.name}: a VOID run is never read (N1)")
    cause = MG.incomplete_cause(rj)
    if cause:
        # D-1393: the call ceiling cut it: NO READING with the cause, never a reading on its partial data
        return (
            pred,
            rec | {"incomplete": cause},
            [f"{arm} run {run_dir.name}: {cause} (incomplete: NO READING)"],
        )
    problems = []
    if not rj:
        problems.append("no run.json")
    if rj.get("adapter") != "live":
        problems.append(f"adapter {rj.get('adapter')!r}")
    if not rj.get("of_record"):
        problems.append("of_record false")
    if rj.get("limit_units") is not None:
        problems.append("a --limit-units run")
    if rj and rj.get("arm") != arm:
        problems.append(f"arm {rj.get('arm')!r} where {arm} was given")
    notes: list[str] = []
    if problems:
        if not not_a_reading:
            raise MG.Refused(
                f"run dir {run_dir.name} is not of record ({'; '.join(problems)}): pass --not-a-reading (N4a)"
            )
        notes.append(f"NOT A READING: {arm} run {run_dir.name}: {'; '.join(problems)}")
    return pred, rec, notes


# ------------------------------------------------------------------------------------------------- the bound
def masked(reading: str, ckey: str, share: float, seed: int) -> bool:
    """A seeded, order-free mask of one served label (in memory only)."""
    h = hashlib.sha256(f"{seed}|{reading}|{ckey}".encode()).hexdigest()
    return int(h[:15], 16) / float(16**15) < share


def make_served(
    served: Mapping[tuple[str, str], Mapping[str, Any]], share: float | None, seed: int | None
) -> Callable[[str, str], Mapping[str, Any] | None]:
    def look(reading: str, ckey: str) -> Mapping[str, Any] | None:
        row = served.get((reading, ckey))
        if row is None:
            return None
        if share and masked(reading, ckey, share, int(seed or 0)):
            return None
        return row

    return look


def decide_key(
    r: Mapping[str, Any],
    k: Mapping[str, Any],
    key_row: Mapping[str, Any],
    look: Callable[[str, str], Mapping[str, Any] | None],
) -> tuple[bool, bool, list[tuple[str, str, bool]]]:
    """(decided correct, possibly correct, the labels it needs as (reading, key, served)) of one key fact, by
    production's READING A rule under the two fills."""
    from xc2 import score as S
    from xc2 import tiers as T

    pairs = T.rated_keys(r, k)
    worst_a: dict[str, Mapping[str, Any]] = {}
    best_a: dict[str, Mapping[str, Any]] = {}
    worst_b: dict[str, Mapping[str, Any]] = {}
    best_b: dict[str, Mapping[str, Any]] = {}
    need: list[tuple[str, str, bool]] = []
    for pi, ck in pairs:
        lab = look("A", ck)
        need.append(("A", ck, lab is not None))
        worst_a[ck] = lab if lab is not None else {"final": WORST["A"]}
        best_a[ck] = lab if lab is not None else {"final": BEST["A"]}
        fk = r["facts"][pi]["key"]
        blab = look("B", fk)
        worst_b[fk] = blab if blab is not None else {"final": WORST["B"]}
        best_b[fk] = blab if blab is not None else {"final": BEST["B"]}
    lo = S._a_outcome(r, k, worst_a, key_row, worst_b, False)[0] == "CORRECT"
    hi = S._a_outcome(r, k, best_a, key_row, best_b, False)[0] == "CORRECT"
    if lo and not hi:
        raise AssertionError(
            "bound: a key fact decided correct under the worst fill but not the best"
        )
    return lo, hi, need


def arm_cells(
    items: Sequence[Any],
    states: Mapping[tuple[int, str], Sequence[Mapping[str, Any]]],
    look: Callable[[str, str], Mapping[str, Any] | None],
    subset: Callable[[Any, Mapping[str, Any]], bool] | None = None,
) -> tuple[
    dict[tuple[int, str, str], Counter[str]],
    dict[tuple[int, str], dict[str, list[int]]],
    dict[str, Any],
]:
    """Per (rep, view, language) the counts keys / lower / upper; per (rep, view) the per-passage [lower, keys] rows
    (the floor's clusters); the distinct labels needed and served (M2)."""
    from xc2 import tiers as T

    by_id = {it.id: it for it in items}
    cells: dict[tuple[int, str, str], Counter[str]] = {}
    rows_out: dict[tuple[int, str], dict[str, list[int]]] = {}
    need_a: dict[str, dict[str, bool]] = {}
    need_b: dict[str, dict[str, bool]] = {}
    for (rep, view), rows in sorted(states.items()):
        per: dict[str, list[int]] = {}
        for r in rows:
            it = by_id[r["pid"]]
            lang = r["language"]
            c = cells.setdefault((rep, view, lang), Counter())
            acc = per.setdefault(r["pid"], [0, 0])
            for k in r["keys"]:
                key = it.claims[k["gi"]]
                if subset is not None and not subset(key, r):
                    continue
                lo, hi, need = decide_key(r, k, T.key_fact_row(key), look)
                c["keys"] += 1
                c["lower"] += lo
                c["upper"] += hi
                acc[0] += lo
                acc[1] += 1
                for reading, ck, ok in need:
                    if reading == "A":
                        need_a.setdefault(lang, {})[ck] = ok
            if subset is None:
                for f in r["facts"]:
                    if T.needs_b(r, f):
                        need_b.setdefault(lang, {})[f["key"]] = look("B", f["key"]) is not None
        rows_out[(rep, view)] = per
    m2: dict[str, Any] = {}
    for lang in sorted(set(need_a) | set(need_b)):
        a, b = need_a.get(lang, {}), need_b.get(lang, {})
        m2[lang] = {
            "A_pairs_needed": len(a),
            "A_served": sum(a.values()),
            "A_served_share": MG.rnd(sum(a.values()) / len(a)) if a else None,
            "B_facts_needed": len(b),
            "B_served": sum(b.values()),
            "B_served_share": MG.rnd(sum(b.values()) / len(b)) if b else None,
        }
    return cells, rows_out, m2


def _cell(c: Counter[str]) -> dict[str, Any]:
    n, lo, hi = int(c["keys"]), int(c["lower"]), int(c["upper"])
    return {
        "keys": n,
        "lower": lo,
        "upper": hi,
        "undecided": hi - lo,
        "lower_rate": MG.rnd(lo / n) if n else None,
        "upper_rate": MG.rnd(hi / n) if n else None,
        "undecided_share": MG.rnd((hi - lo) / n) if n else None,
    }


def summarise(
    cells: Mapping[tuple[int, str, str], Counter[str]], reps: Sequence[int]
) -> dict[str, dict[str, dict[str, Any]]]:
    """lang -> view -> {per_rep: {rep: cell}, pooled: cell over the selected reps}."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for (rep, view, lang), c in sorted(cells.items()):
        if rep not in reps:
            continue
        blk = out.setdefault(lang, {}).setdefault(view, {"per_rep": {}, "_pool": Counter()})
        blk["per_rep"][str(rep)] = _cell(c)
        blk["_pool"].update(c)
    for lang in out:
        for view in out[lang]:
            out[lang][view]["pooled"] = _cell(out[lang][view].pop("_pool"))
    return out


def select(
    states: Mapping[tuple[int, str], Any], reps: Iterable[int] | None
) -> dict[tuple[int, str], Any]:
    want = None if reps is None else {int(x) for x in reps}
    out = {rv: v for rv, v in states.items() if want is None or rv[0] in want}
    if want is not None and {rv[0] for rv in out} != want:
        raise MG.Refused(
            f"rep selection {sorted(want)}: the predictions hold reps {sorted({rv[0] for rv in states})}"
        )
    return out


def m3_subset() -> tuple[Callable[[Any, Mapping[str, Any]], bool] | None, str]:
    """The key facts whose key SUBJECT P4's lowercase rule flags, through XB2-C's census copy (by import only). An
    absent copy is NOT COMPUTED (said); a census sha-door refusal REFUSES (never hidden as "not computed")."""
    try:
        from xprompt import census
    except ImportError as e:
        return (
            None,
            f"NOT COMPUTED: the census copy (xprompt.census, XB2-C) is not importable ({type(e).__name__})",
        )
    try:
        t_lower = census.p4lib().t_lower
    except census.CensusDoorError as e:
        raise MG.Refused(f"the census copy's sha door refused: {e}") from e

    def sub(key: Any, _r: Mapping[str, Any]) -> bool:
        return bool(t_lower(str(getattr(key, "entity_surface", "") or "")))

    return sub, "computed with xprompt.census p4lib.t_lower on the key subject"


def build(
    rules: Mapping[str, Any],
    t_dir: Path,
    x_dir: Path,
    cache_dir: Path,
    *,
    not_a_reading: bool = False,
    mask_share: float | None = None,
    mask_seed: int | None = None,
    t_reps: Sequence[int] | None = None,
    x_reps: Sequence[int] | None = None,
    floor_reps: tuple[int, int] = (0, 1),
) -> dict[str, Any]:
    from xc2 import tiers as T

    notes = MG.door(rules, not_a_reading)
    if mask_share is not None:
        if not not_a_reading:
            raise MG.Refused(
                "a masked cache is the bound's own known-good: NOT A READING (pass --not-a-reading)"
            )
        if not (0.0 < mask_share < 1.0) or mask_seed is None:
            raise MG.Refused("--mask-share needs 0 < P < 1 and --mask-seed")
        notes.append(
            f"NOT A READING: the served cache masked at share {mask_share} seed {mask_seed} (in memory)"
        )
    if t_reps is not None or x_reps is not None:
        if not not_a_reading:
            raise MG.Refused(
                "a rep selection is a known-good construction: NOT A READING (pass --not-a-reading)"
            )
        notes.append(f"NOT A READING: reps selected T {t_reps} X {x_reps}")
    comp = computed_namespace()
    ns, ns_notes = namespace_door(rules, cache_dir, not_a_reading, comp)
    notes += ns_notes
    t_pred, t_rec, t_notes = run_door(t_dir, "T", not_a_reading)
    x_pred, x_rec, x_notes = run_door(x_dir, "X", not_a_reading)
    notes += t_notes + x_notes
    cut = [
        f"{arm} run {rec['run_dir']}: {rec['incomplete']}"
        for arm, rec in (("T", t_rec), ("X", x_rec))
        if rec.get("incomplete")
    ]
    if cut:
        return {
            "of_record": not not_a_reading,
            "word": "NO READING",
            "incomplete": cut,
            "notes": notes,
            "namespace": {"computed": comp, "door": "PASS"},
            "arms": {"T": t_rec, "X": x_rec},
            "by_language": {},
            "m1_h4": {},
            "stamp": "NOT A READING" if not_a_reading else "of record",
        }
    _L, M = _kit()
    served, records = M.load_cache([cache_dir.resolve()], ns)
    look = make_served(served, mask_share, mask_seed)
    items, man_sha = T.load_items()
    t_all = T.tier_states(items, T.load_harness(t_pred))
    x_all = t_all if x_pred == t_pred else T.tier_states(items, T.load_harness(x_pred))
    t_states, x_states = select(t_all, t_reps), select(x_all, x_reps)
    t_cells, _t_rows, t_m2 = arm_cells(items, t_states, look)
    x_cells, _x_rows, x_m2 = arm_cells(items, x_states, look)
    t_reps_used = sorted({rv[0] for rv in t_states})
    x_reps_used = sorted({rv[0] for rv in x_states})
    by_lang: dict[str, Any] = {}
    for arm, cells, reps in (("T", t_cells, t_reps_used), ("X", x_cells, x_reps_used)):
        for lang, views in summarise(cells, reps).items():
            for view, blk in views.items():
                by_lang.setdefault(lang, {}).setdefault(view, {})[arm] = blk
    # the floor: S-T rep 0 against rep 1 on LOWER, union view, per passage (whatever reps were selected for T)
    f_states = select(t_all, floor_reps)
    _fc, f_rows, _fm = arm_cells(items, f_states, look)
    r0, r1 = (f_rows[(floor_reps[0], "union")], f_rows[(floor_reps[1], "union")])
    seed = MG.boot_seed(rules)
    h4: dict[str, Any] = {}
    lang_of = {it.id: it.language for it in items}
    for lang in sorted({lang_of[p] for p in r0} | {lang_of[p] for p in r1}):
        a = {p: v for p, v in r0.items() if lang_of[p] == lang and v[1] > 0}
        b = {p: v for p, v in r1.items() if lang_of[p] == lang and v[1] > 0}
        blk = MG.figure_margin(rules, FIGURE, a, b, seed)
        tc = (by_lang.get(lang, {}).get("union", {}).get("T") or {}).get("pooled") or {}
        xc = (by_lang.get(lang, {}).get("union", {}).get("X") or {}).get("pooled") or {}
        blk |= {
            "lower_t": tc.get("lower_rate"),
            "upper_t": tc.get("upper_rate"),
            "lower_x": xc.get("lower_rate"),
            "upper_x": xc.get("upper_rate"),
            "undecided_share_t": tc.get("undecided_share"),
            "undecided_share_x": xc.get("undecided_share"),
            "f_tbar_floor_reps": blk.get("f_tbar"),
        }
        # the room of H4 is LOWER(T-bar) of the arm as read (the floor's T-bar is reps 0 + 1; equal when T = both)
        if blk.get("margin") is not None and tc.get("lower_rate") is not None:
            mult = MG.number(rules, "margin", "floor_multiple")
            blk["room_below"] = tc["lower_rate"]
            blk["blind_below"] = mult * float(blk["floor"]) >= float(tc["lower_rate"])
            blk["resolution_smallest_uniform_loss"] = MG.rnd(
                float(blk["margin"])
                + float(tc["undecided_share"] or 0)
                + float(xc.get("undecided_share") or 0)
            )
        h4[lang] = blk
    m3_sub, m3_how = m3_subset()
    m3: dict[str, Any] = {"how": m3_how}
    if m3_sub is not None:
        for arm, states, reps in (("T", t_states, t_reps_used), ("X", x_states, x_reps_used)):
            cells, _r, _m = arm_cells(items, states, look, m3_sub)
            for lang, views in summarise(cells, reps).items():
                if "union" in views:
                    m3.setdefault(lang, {})[arm] = views["union"]["pooled"]
    return {
        "of_record": not not_a_reading,
        "notes": notes,
        "namespace": {"computed": comp, "door": "PASS"},
        "cache": records,
        "dataset_manifest_sha256": man_sha,
        "mask": None if mask_share is None else {"share": mask_share, "seed": mask_seed},
        "arms": {"T": t_rec | {"reps": t_reps_used}, "X": x_rec | {"reps": x_reps_used}},
        "floor_reps": list(floor_reps),
        "by_language": by_lang,
        "m1_h4": h4,
        "m2": {"T": t_m2, "X": x_m2},
        "m3": m3,
        "stamp": "NOT A READING" if not_a_reading else "of record",
    }


def kg_check(
    rules: Mapping[str, Any],
    r2_dir: Path,
    r2_report: Path,
    cache_dir: Path,
    shares: Sequence[float],
    mask_seed: int,
) -> tuple[bool, list[str]]:
    """THE BOUND'S OWN KNOWN-GOOD (TASKPLAN-XB2 XB2-D KG, m10; CD-1: the r2 round's PUBLISHED cache and figures):
    the r2 baseline's rep 0 read as T and rep 1 as X; unmasked the bound must equal the r2 round's LABELLED count of
    every (language, rep) or differ from it only by the undecided count, with the served cache masked at each share
    the labelled count must lie inside [lower, upper], and unmasked H4 (rep 0 as T, rep 1 as X; KG0) must read
    clear in every language it reads: "NO DIFFERENCE". NOT A READING. Returns (all of it holds, lines)."""
    rep = json.loads(r2_report.read_text(encoding="utf-8"))
    labelled = rep["figures"]["languages"]
    lines: list[str] = []
    ok = True
    for share in (None, *shares):
        out = build(
            rules,
            r2_dir,
            r2_dir,
            cache_dir,
            not_a_reading=True,
            mask_share=share,
            mask_seed=None if share is None else mask_seed,
            t_reps=[0],
            x_reps=[1],
        )
        tag = "unmasked" if share is None else f"masked {share:g} seed {mask_seed}"
        if share is None:
            from xprompt import verdict as V

            for key, rec in sorted(V.h4_readings(rules, out).items()):
                word = "NO DIFFERENCE" if rec["state"] == V.CLEAR else str(rec["state"]).upper()
                ok &= rec["state"] == V.CLEAR
                lines.append(
                    f"XP-BOUNDS-KG H4 {key} (rep 0 as T, rep 1 as X): LOWER(T) - UPPER(X) "
                    f"{rec.get('lower_t_minus_upper_x')} margin {rec.get('margin')}: {word}"
                )
        for lang in sorted(out["by_language"]):
            union = out["by_language"][lang].get("union") or {}
            for arm, r in (("T", "0"), ("X", "1")):
                cell = ((union.get(arm) or {}).get("per_rep") or {}).get(r)
                lab = (
                    (((labelled.get(lang) or {}).get("union") or {}).get("A") or {})
                    .get("per_rep", {})
                    .get(r)
                )
                if cell is None or lab is None:
                    continue
                k = int(lab["headline_accuracy"]["k"])
                inside = cell["lower"] <= k <= cell["upper"]
                ok &= inside
                lines.append(
                    f"XP-BOUNDS-KG {tag} {lang} rep {r} (as {arm}): labelled {k} of {cell['keys']} bound "
                    f"[{cell['lower']}, {cell['upper']}] undecided {cell['undecided']} inside {'yes' if inside else 'NO'}"
                )
    lines.append(f"XP-BOUNDS-KG ALL: inside and H4 clear {'yes' if ok else 'NO'} (NOT A READING)")
    return ok, lines


def report_lines(out: Mapping[str, Any]) -> list[str]:
    lines = []
    for lang, blk in sorted(out["m1_h4"].items()):
        lines.append(
            f"XP-BOUNDS {lang} union pooled: T [{blk.get('lower_t')}, {blk.get('upper_t')}] X [{blk.get('lower_x')}, "
            f"{blk.get('upper_x')}] floor {blk.get('floor')} margin {blk.get('margin')} blind_below "
            f"{blk.get('blind_below')} resolution {blk.get('resolution_smallest_uniform_loss')} (report-only)"
        )
    return lines


def main_kg(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="xprompt.legs_bounds kg-check")
    ap.add_argument("--r2-run", required=True, type=Path)
    ap.add_argument("--r2-report", required=True, type=Path)
    ap.add_argument("--cache", required=True, type=Path)
    ap.add_argument("--rules", type=Path, default=MG.RULES_DEFAULT)
    ap.add_argument("--shares", required=True, help="comma-separated mask shares, e.g. 0.3,0.7")
    ap.add_argument("--mask-seed", required=True, type=int)
    a = ap.parse_args(argv)
    try:
        rules = MG.load_rules(a.rules)
        shares = [float(x) for x in a.shares.split(",") if x.strip()]
        ok, lines = kg_check(
            rules, a.r2_run.resolve(), a.r2_report, a.cache.resolve(), shares, a.mask_seed
        )
    except (MG.Refused, OSError, ValueError, KeyError) as e:
        print(f"XP-BOUNDS-KG REFUSED: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    for ln in lines:
        print(ln)
    return 0 if ok else 3


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["kg-check"]:
        return main_kg(argv[1:])
    ap = argparse.ArgumentParser(prog="xprompt.legs_bounds", description=__doc__.split("\n\n")[0])
    ap.add_argument("--t", required=True, type=Path)
    ap.add_argument("--x", required=True, type=Path)
    ap.add_argument("--cache", required=True, type=Path)
    ap.add_argument("--rules", type=Path, default=MG.RULES_DEFAULT)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--mask-share", type=float, default=None)
    ap.add_argument("--mask-seed", type=int, default=None)
    ap.add_argument("--not-a-reading", action="store_true")
    a = ap.parse_args(argv)
    try:
        rules = MG.load_rules(a.rules)
        out = build(
            rules,
            a.t.resolve(),
            a.x.resolve(),
            a.cache.resolve(),
            not_a_reading=a.not_a_reading,
            mask_share=a.mask_share,
            mask_seed=a.mask_seed,
        )
    except (MG.Refused, OSError, ValueError) as e:
        print(f"XP-BOUNDS REFUSED: {e}", file=sys.stderr)
        return 2
    out |= {"schema": BOUNDS_SCHEMA, "rules_sha256": MG.rules_sha256(a.rules)}
    MG.write_json(a.out, out)
    for ln in report_lines(out):
        print(ln)
    for cause in out.get("incomplete") or []:
        print(f"XP-BOUNDS NO READING: {cause} (incomplete run, D-1393)")
    print(f"XP-BOUNDS-OK out={a.out} of_record={out['of_record']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
