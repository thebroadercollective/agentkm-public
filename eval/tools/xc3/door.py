"""XC3-DOOR: THE SCORECARD'S OWN CHECK (B-CARD; DESIGN-XC3 r1 4.8 with RV-XC3D-R1 n1 / n3; EVAL.05 C3 and EVAL.06 C4 for
the new arithmetic). Zero calls; on material of record only; it reads the arithmetic, never a prompt. It must read
OPEN on THIS scorecard code and THIS weights file before any candidate figure ENTERS the scorecard (the scorecard
refuses otherwise).

  (i)   FIGURE LEVEL: today's prompt's POOLED rows fed in as an arm (X = a copy of T) give D = 0 in every cell under
        every reading, and S = S4 = 0: on the door's material, and on the Leg R runs of record (``--legr-detail``).
  (ii)  the regression doors of 2.7 and 3.3: every names / legs_w door file given reads EQUAL (and the scorecard
        refuses any input whose own door is not EQUAL). An EMPTY set REFUSES (exit 2, nothing written; RV-XC3CARD m3):
        the line never reads OK on doors it did not read; a kind not given is named "not read here".
  (iii) KNOWN-WORSE ARMS SYNTHESIZED (R-139-13) by the pinned builders of the tagged S3 door and of the S2 window
        (xprompt.synth, c3c4, legs_labels at the r4 tag's code), on their own material and plan of record (the S3 door's
        plan: S0 runs A / B and [P] with its verdict cache). Each known-bad is read against ITS OWN BASE (n1): KG1 for
        KB4 (NC), KB6 (NK alone), KB11 (NK); KG1's Leg R half with KG0's [P] pair for KB1 (FR) and KB2 (FS); the
        arm-T rows (run A as an arm) for KB10 (FK). A line holds when, in en and ru (the languages of S) wherever the
        plant planted: the target cell lies STRICTLY below the base's; for the exact forms (KB4, KB6) and the plants
        drawn uniformly over the cell's population (KB10, KB11, KB2) by at least the drop its planted share implies on
        that cell's own form less two standard errors of the plant's draw (computed and printed; KB1's plant is not
        uniform over FR's numerator, so its implied figure is printed beside "strictly below"); and S and S4 of the
        known-bad lie below the base's (KB6: no named entry, so NC has no denominator: its S is not read, NK alone,
        and NC must read missing). KG1 reads S > 0. zh and fa lines are printed.
  (iv)  C4: two scoring runs of every door card byte-identical.
  (v)   THE NAMES KIT'S BLOCKS (controller, B-NAMES 792b52ac3): the names kit holds its blocks as constants, not read
        from xc3-weights.json (S = the record's n, read from the record's m12.json; H = m12kit/xc3.py's BLOCK_H,
        0-based [start, end)); both must equal the weights' declaration (S [0, 37), H [40, 77)) or the door REFUSES
        (exit 2). The scorecard checks the round's REALIZED blocks (names.json inputs.blocks) the same way.

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -m xc3.door run --plan P --out DIR --names-kit-root K
        [--record-m12 F] [--legr-detail F] {--names-door F | --legs-w DIR ...: at least one, (ii)}

Outputs (DIR written once): door.json + door.txt (words, counts, figures; no id, no text); synthesized runs and
measures under DIR/local-only/ (LANE.09). Exit codes: 0 OPEN, 2 refused, 3 CLOSED (an EVAL.32 stop to the design's
author: the scorecard is not read until it is fixed).
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from xc3 import scorecard as SC

SCHEMA = "xc3-door/1"
OF_RECORD_LANGS = ("en", "ru")
#: the S3 door's material of record (DESIGN-S3DOOR; the r4 run of record: s3door-r4/s3-door.txt STAMP)
S3_DOOR_MATERIAL_SHA256 = "7629c3c82338b91f9ce0edb9d0b77be4a79036b6e8854bf080ae87bc4e4ef380"
TOL = 1e-9
#: the M12 round of record's m12.json (its "n" is the names kit's block S)
RECORD_M12 = Path("/home/user/km-runs/s146/xb2/m12kit/run/local-only/score/m12.json")


class DoorRefused(RuntimeError):
    pass


# ================================================================================================== (v) names blocks
def names_kit_blocks(kit_root: Path, record_m12: Path, wt: SC.Weights) -> dict[str, Any]:
    """(v): the names kit's block constants against the weights' declaration; refuses on a mismatch. BLOCK_H is read
    from the kit's source as a literal (ast; the kit lane is not imported: its xc3 package would shadow this one)."""
    import ast

    src = Path(kit_root) / "eval" / "tools" / "m12kit" / "xc3.py"
    try:
        tree = ast.parse(src.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as e:
        raise DoorRefused(
            f"(v) the names kit's m12kit/xc3.py is unreadable at {src} ({type(e).__name__})"
        ) from e
    bh: Any = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "BLOCK_H" for t in node.targets
        ):
            bh = ast.literal_eval(node.value)
    nb = wt.raw["names_blocks"]
    want_s, want_h = list(nb["S"]["slice"]), list(nb["H"]["slice"])
    if not (isinstance(bh, tuple | list) and list(bh) == want_h):
        raise DoorRefused(f"(v) the names kit's BLOCK_H is {bh!r}, the weights declare {want_h}")
    n = (SC.read_json(record_m12) or {}).get("n") or {}
    if set(n) != set(SC.LANGS) or any([0, int(v)] != want_s for v in n.values()):
        raise DoorRefused(
            f"(v) the record's n is {n!r}: block S is [0, n), the weights declare {want_s}"
        )
    return {
        "line": "(v) the names kit's blocks equal the weights' declaration",
        "ok": True,
        "S": want_s,
        "H": want_h,
        "kit_xc3_sha256": SC.sha256_file(src),
        "record_m12_sha256": SC.sha256_file(record_m12),
    }


# ================================================================================================== names rows
def names_rows(
    rules: Mapping[str, Any],
    units: Mapping[str, Sequence[Mapping[str, Any]]],
    sides: Mapping[str, Mapping[str, Mapping[str, Sequence[Mapping[str, Any]]]]],
    today: set[str],
    labels: Mapping[str, Any],
) -> dict[str, Any]:
    """rows[variant][fig][lang][arm] = {doc: [k1, k3, n1, n3]} with variant R0 (concept clause, any record), R3
    (strict), R4 (every record) and fig FH / HR / NN (2.6's per-reader weight; 2.7's figures). The door's own names
    route on its synthesized material (names.py's arithmetic is door (ii)'s)."""
    from xprompt import m12

    lab: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in labels.get("units") or []:
        lab[(str(row["chunk_id"]), str(row["surface"]))] = list(row.get("reads") or [])
    out: dict[str, Any] = {}
    maps = {"R0": "final", "R3": "strict", "R4": "final"}
    for lang, us in sorted(units.items()):
        for u in us:
            cid, doc = str(u["chunk_id"]), str(u["doc_id"])
            for var in maps:
                for fig in ("FH", "HR", "NN"):
                    for a in sides:
                        out.setdefault(var, {}).setdefault(fig, {}).setdefault(lang, {}).setdefault(
                            a, {}
                        ).setdefault(doc, [0.0, 0.0, 0.0, 0.0])
            for s in u["surfaces"]:
                reads = lab.get((cid, str(s)))
                if reads is None:
                    raise DoorRefused("door names: a surface of a drawn unit carries no label")
                fl = m12.final_label(rules, reads)
                own = [m12.final_label(rules, [r, r]) for r in reads[:2]]
                for var, key in maps.items():
                    v = fl[key]
                    if v in (m12.UNSURE, m12.UNRESOLVED):
                        continue
                    one = all(o[key] == v for o in own)
                    is_name = v == m12.NAME
                    for a, side in sides.items():
                        recs = side.get(cid, {}).get(str(s))
                        listed = recs is not None
                        kind = "named" if a in today else (m12.x_kind(recs) if listed else None)
                        handle = listed and (
                            kind in ("named", "mixed") if var != "R4" else kind == "named"
                        )
                        cells = out[var]
                        _add(cells["NN"][lang][a][doc], one, listed, listed and not is_name)
                        _add(cells["FH"][lang][a][doc], one, handle, handle and not is_name)
                        _add(cells["HR"][lang][a][doc], one, is_name, is_name and handle)
    return out


def _add(cell: list[float], one: bool, in_n: bool, in_k: bool) -> None:
    if not in_n:
        return
    i = 0 if one else 1
    cell[2 + i] += 1.0
    cell[i] += float(in_k)


# ================================================================================================== the material
def _leg_s_rows(
    detail: Mapping[str, Any], lang_of: Mapping[str, str]
) -> dict[str, dict[str, dict[str, list[float]]]]:
    """score_view's per-unit detail -> {lang: {FR | FS: {pid: [k, 0, n, 0]}}} (weight 1: the cache's labels)."""
    out: dict[str, dict[str, dict[str, list[float]]]] = {}
    for k, outcome in detail["A"].items():
        pid = k.split("|")[0]
        c = (
            out.setdefault(lang_of[pid], {})
            .setdefault("FR", {})
            .setdefault(pid, [0.0, 0.0, 0.0, 0.0])
        )
        c[0] += float(outcome == "CORRECT")
        c[2] += 1.0
    for pid, v in detail["B"].items():
        c = (
            out.setdefault(lang_of[pid], {})
            .setdefault("FS", {})
            .setdefault(pid, [0.0, 0.0, 0.0, 0.0])
        )
        c[0] += float(v[1])
        c[2] += float(v[0])
    return out


def build_material(plan_path: Path, rules_path: Path, work: Path) -> dict[str, Any]:
    """Every door arm's rows from the S3 door's plan of record: the names (S0 draw, seeded truth, KG1 refilled, KB4,
    KB6, KB11), Leg R's FK / RC (legr_score on T1 = run A, X = the arm, T2 = run B; KB10 on run A's rows), Leg S's FR /
    FS on [P] (T = rep 0; KG0 = rep 1 unplanted; KB1, KB2 planted on rep 1; legs_labels' scorer and the cache)."""
    from xc2 import tiers as T
    from xprompt import c3c4 as C
    from xprompt import census, m12
    from xprompt import legr_score as LS
    from xprompt import legs_bounds as LB
    from xprompt import legs_labels as LL
    from xprompt import margins as MG
    from xprompt import synth as SY

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["_path"] = str(plan_path)
    rules = MG.load_rules(rules_path)
    s0, p, runs, kb11_level, legs = C.s3_door_doors(plan, rules)
    mat = C.material_shas(plan)
    if mat["material_sha256"] != S3_DOOR_MATERIAL_SHA256:
        raise DoorRefused(
            f"the plan's material sha256 {mat['material_sha256'][:12]}... is not the S3 door's of record"
        )
    ws = C.Workspace(work / "ws")
    frames = Path(s0["frames"])
    fr = SY.load_frames(frames)
    p4 = SY.census_p4()
    tools = C.door_tools()
    a_run, b_run = runs["A"], runs["B"]
    # ---- the names (the S3 door's own route, run A)
    draw = tools.s0_draw(rules, frames)
    n = {lg: int(b["available"]) for lg, b in (draw.get("by_language") or {}).items()}
    pref = m12.prefix(draw, n)
    t1 = C.relabel(a_run, "T1", "T", "xc3d-T1")
    t2 = C.relabel(b_run, "T2", "T", "xc3d-T2")
    kg1_raw, _ = SY.synthesize("KG1", a_run, None, C.S3_SEED, frames=fr)

    def xside(rd: Any, tag: str) -> tuple[Any, dict[str, Any]]:
        x = C.relabel(rd, "X", "X", f"xc3d-{tag}")
        return x, m12.side_entities(ws.run(x), "X")

    t1_ents, t2_ents = m12.side_entities(ws.run(t1), "T1"), m12.side_entities(ws.run(t2), "T2")
    units = m12.pooled_units(pref, t1_ents, xside(kg1_raw, "KG1-raw")[1])
    labels = tools.seeded_labels(units, C.S3_TRUTH_SHARES, C.S3_SEED)
    good, _ = SY.kinds_from_labels(kg1_raw, labels, rules, p4)
    kb4, pl4 = SY.kb4_side(good, p4)
    kb6, pl6 = SY.kb6_side(good)
    kb11, pl11 = SY.kb11_side(
        good, kb11_level, SY.default_seed(rules, "KB11"), SY.label_names(labels, rules)
    )
    kb10_level = float(rules["known_bads"]["KB10"]["targets"]["H3"])
    kb10, pl10 = SY.synthesize("KB10", a_run, kb10_level, SY.default_seed(rules, "KB10"), frames=fr)
    side_runs = {"KG1": good, "KB4": kb4, "KB6": kb6, "KB11": kb11, "TB": a_run, "KB10": kb10}
    xs = {name: xside(rd, name) for name, rd in side_runs.items()}
    sides = {
        "T1": t1_ents,
        "T2": t2_ents,
        **{k: v[1] for k, v in xs.items() if k in ("KG1", "KB4", "KB6", "KB11")},
    }
    nrows = names_rows(rules, units, sides, {"T1", "T2"}, labels)
    # ---- Leg R: FK and RC from legr_score on (run A, the arm as X, run B)
    legr: dict[str, Any] = {}
    for name, (x, _e) in xs.items():
        out = work / "measures" / name / "measures.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        rc = LS.cli(
            [
                "measures",
                "--runs",
                str(ws.run(t1)),
                str(ws.run(x)),
                str(ws.run(t2)),
                "--manifest",
                str(frames),
                "--out",
                str(out),
                "--not-a-reading",
            ]
        )
        if rc != 0:
            raise DoorRefused(f"legr_score measures refused on door arm {name} (rc {rc})")
        legr[name] = json.loads((out.parent / "measures-detail.json").read_text(encoding="utf-8"))
    # ---- Leg S on [P]: T = rep 0, KG0 = rep 1 unplanted, KB1 / KB2 planted on rep 1
    comp = LB.computed_namespace()
    ns, _notes = LB.namespace_door(rules, Path(p["cache"]), True, comp)
    _L, M = LB._kit()  # noqa: SLF001 - the kit, imported as legs_labels imports it
    served, _rec = M.load_cache([Path(p["cache"]).resolve()], ns)
    items, _msha = T.load_items()
    lang_of = {it.id: it.language for it in items}
    t_rd, x_rd = SY.split_reps(SY.load_run(Path(p["run"])))
    det_t, und_t, _ = LL._score(items, t_rd.predictions, served, {}, {}, LL.WORST)  # noqa: SLF001
    det_x, und_x, _ = LL._score(items, x_rd.predictions, served, {}, {}, LL.WORST)  # noqa: SLF001
    if any(und_t.values()) or any(und_x.values()):
        raise DoorRefused("door Leg S: the unplanted pair holds undecided labels")
    levels = {kb: lv for kb, _r, lv in legs}
    x1, pl1 = SY.kb1_predictions(x_rd, levels["KB1"], SY.default_seed(rules, "KB1"), census.p4lib())
    det_1, _u1, _ = LL._score(items, x1.predictions, served, {}, {}, LL.BEST)  # noqa: SLF001
    x2, pl2 = SY.kb2_predictions(x_rd, levels["KB2"], SY.default_seed(rules, "KB2"))
    a_over, b_over, _n = LL.kb2_overlay(x_rd.predictions, x2.predictions, items)
    det_2, _u2, _ = LL._score(items, x2.predictions, served, a_over, b_over, LL.BEST)  # noqa: SLF001
    legs_rows = {
        "T": _leg_s_rows(det_t, lang_of),
        "KG0": _leg_s_rows(det_x, lang_of),
        "KB1": _leg_s_rows(det_1, lang_of),
        "KB2": _leg_s_rows(det_2, lang_of),
    }
    plants = {
        "KB4": pl4.by_language,
        "KB6": pl6.by_language,
        "KB11": pl11.by_language,
        "KB10": pl10.by_language,
        "KB1": pl1.by_language,
        "KB2": pl2.by_language,
    }
    return {
        "names": nrows,
        "legr": legr,
        "legs": legs_rows,
        "plants": plants,
        "levels": {"KB10": kb10_level, "KB11": kb11_level, **levels},
        "material": mat,
    }


# ================================================================================================== door cards
#: each door arm's halves: names from, Leg R from, Leg S from (n1: each known-bad against ITS OWN base)
ARMS = {
    "KG1": ("KG1", "KG1", "KG0"),
    "KB4": ("KB4", "KB4", "KG0"),
    "KB6": ("KB6", "KB6", "KG0"),
    "KB11": ("KB11", "KB11", "KG0"),
    "KB1": ("KG1", "KG1", "KB1"),
    "KB2": ("KG1", "KG1", "KB2"),
    "TB": ("KG1", "TB", "KG0"),
    "KB10": ("KG1", "KB10", "KG0"),
}
#: known-bad -> (its base, its target measure)
LINES = {
    "KB4": ("KG1", "NC"),
    "KB6": ("KG1", "NK"),
    "KB11": ("KG1", "NK"),
    "KB1": ("KG1", "FR"),
    "KB2": ("KG1", "FS"),
    "KB10": ("TB", "FK"),
}
NO_S = frozenset({"KB6"})
#: the known-bads whose drop is read against the drop its plant implies (less two standard errors): the exact forms
#: (KB4, KB6) and the plants drawn uniformly over the cell's own population (KB10: fact units; KB11: names; KB2: model
#: facts). KB1's plant is NOT uniform over FR's numerator (P4's lowercase-subject facts only, rarely a key fact's
#: partner), so its implied figure is printed beside and the line reads "strictly below" alone (RV-XC3D-R1 n1: the
#: door must not stop the author for nothing).
MAGNITUDE = frozenset({"KB4", "KB6", "KB10", "KB11", "KB2"})


def put_arm(card: SC.CardInput, slot: str, name: str, mat: Mapping[str, Any]) -> None:
    nm, lr, ls = ARMS[name]
    for var in ("R0", "R3", "R4"):
        for m, fig in (("NC", "FH"), ("NK", "HR")):
            for lg, by in mat["names"][var][fig].items():
                card.put(var, m, lg, slot, by[nm])
    det = mat["legr"][lr]
    for lg in SC.LANGS:
        for m, fg in (("FK", "M9.coverage"), ("RC", "M8.located_share")):
            card.put("R0", m, lg, slot, SC._detail_rows(det, fg, lg, "X"))  # noqa: SLF001
    for lg, by in mat["legs"][ls].items():
        for m in ("FR", "FS"):
            if m in by:
                card.put("R0", m, lg, slot, by[m])


def put_t(card: SC.CardInput, mat: Mapping[str, Any]) -> None:
    for var in ("R0", "R3", "R4"):
        for m, fig in (("NC", "FH"), ("NK", "HR")):
            for lg, by in mat["names"][var][fig].items():
                card.put(var, m, lg, "T", SC.add_rows(by["T1"], by["T2"]))
                if var == "R0":
                    card.halves.setdefault(m, {}).setdefault(lg, {}).update(
                        {"T1h": by["T1"], "T2h": by["T2"]}
                    )
    det = mat["legr"]["KG1"]
    for lg in SC.LANGS:
        for m, fg in (("FK", "M9.coverage"), ("RC", "M8.located_share")):
            r1 = SC._detail_rows(det, fg, lg, "T1")  # noqa: SLF001
            r2 = SC._detail_rows(det, fg, lg, "T2")  # noqa: SLF001
            card.put("R0", m, lg, "T", SC.add_rows(r1, r2))
            h1, h2 = (r2, r1) if m == "FK" else (r1, r2)
            card.halves.setdefault(m, {}).setdefault(lg, {}).update({"T1h": h1, "T2h": h2})
    for lg, by in mat["legs"]["T"].items():
        for m in ("FR", "FS"):
            if m in by:
                card.put("R0", m, lg, "T", by[m])


def door_card(mat: Mapping[str, Any], arms: Sequence[str]) -> SC.CardInput:
    """A card [T, X = arms[0], A = arms[1]] on the door's material."""
    slots = ["X", "A", "B", "C"]
    card = SC.CardInput(arms=["T", *slots[: len(arms)]])
    put_t(card, mat)
    for slot, name in zip(slots, arms, strict=False):
        put_arm(card, slot, name, mat)
    return card


def t_copy_card(card: SC.CardInput) -> SC.CardInput:
    """(i): T's pooled rows as arm X (every variant), nothing else."""
    out = SC.CardInput(arms=["T", "X"])
    for var, by_m in card.rows.items():
        for m, by_l in by_m.items():
            for lg, by_a in by_l.items():
                if "T" in by_a:
                    out.put(var, m, lg, "T", by_a["T"])
                    out.put(var, m, lg, "X", copy.deepcopy(by_a["T"]))
    out.halves = copy.deepcopy(card.halves)
    return out


def check_zero(card: SC.CardInput, wt: SC.Weights) -> list[str]:
    """(i): every D of arm X is exactly 0 under every reading, S = S4 = 0."""
    bad: list[str] = []
    for rd in wt.readings:
        pr = SC.compute_reading(card, wt, rd)
        for m, by in pr["D"]["X"].items():
            for lg, d in by.items():
                if d is not None and d != 0.0:
                    bad.append(f"{rd.rid} {m} {lg} D {d}")
        for sid in wt.lang_weights:
            s = pr["scores"][sid]["X"].get("score")
            if s is not None and s != 0.0:
                bad.append(f"{rd.rid} {sid} {s}")
    return bad


def implied(
    kb: str,
    lang: str,
    f_base: float,
    plant: Mapping[str, Any],
    base_n: float,
    nn_base: float | None,
) -> tuple[float, float, str]:
    """(the drop in points the plant implies on the target cell's own form, two standard errors in points, how)."""
    pl = plant.get(lang) or {}
    planted, eligible = float(pl.get("planted") or 0), float(pl.get("eligible") or 0)
    if kb == "KB4":
        if nn_base is None:
            return math.nan, 0.0, "no NN_all"
        return (
            100.0 * (f_base - (1.0 - nn_base)),
            0.0,
            "NC(base) - (1 - NN_all(base)): every entry named",
        )
    if kb == "KB6":
        return 100.0 * f_base, 0.0, "NK(base): every entry generic, no handle left"
    if kb in ("KB10", "KB11"):
        q, pop = (planted / eligible if eligible else 0.0), eligible
        how = (
            "planted share of the fact units x FK(base)"
            if kb == "KB10"
            else "planted share of the names x NK(base)"
        )
    else:
        q, pop = (planted / base_n if base_n else 0.0), base_n
        how = f"planted share of the base's model facts x {'FR' if kb == 'KB1' else 'FS'}(base)"
    se = 100.0 * f_base * math.sqrt(q * (1.0 - q) / pop) if pop else 0.0
    return 100.0 * q * f_base, 2.0 * se, how


def read_line(kb: str, mat: Mapping[str, Any], wt: SC.Weights) -> dict[str, Any]:
    base, target = LINES[kb]
    card = door_card(mat, [base, kb])
    doc = SC.score_card(card, wt)
    pt = SC.compute_reading(card, wt, wt.readings[0])
    langs: dict[str, Any] = {}
    ok = True
    planted_any = False
    for lg in SC.LANGS:
        cb = {"value": pt["f"]["X"][target].get(lg), "D": pt["D"]["X"][target].get(lg)}
        ck = {"value": pt["f"]["A"][target].get(lg), "D": pt["D"]["A"][target].get(lg)}
        pl = (mat["plants"][kb].get(lg) or {}).get("planted") or 0
        nn = None
        if kb == "KB4":
            r = (mat["names"]["R0"]["NN"].get(lg) or {}).get(ARMS[base][0]) or {}
            k, n = SC.kn(r, wt.w3)
            nn = k / n if n else None
        base_n = 0.0
        if kb in ("KB1", "KB2"):
            r = (mat["legs"]["KG0"].get(lg) or {}).get("FS") or {}
            base_n = SC.kn(r, wt.w3)[1]
        rec: dict[str, Any] = {
            "planted": pl,
            "base": SC.rnd(cb["value"]),
            "known_bad": SC.rnd(ck["value"]),
        }
        if not pl or cb["value"] is None or ck["value"] is None:
            rec["reads"] = "NOT APPLICABLE (planted 0)" if not pl else "NOT READ (no value)"
            langs[lg] = rec
            if lg in OF_RECORD_LANGS and pl:
                ok = False
            continue
        planted_any = planted_any or lg in OF_RECORD_LANGS
        drop = 100.0 * (cb["value"] - ck["value"])
        imp, two_se, how = implied(kb, lg, float(cb["value"]), mat["plants"][kb], base_n, nn)
        reaches = drop >= imp - two_se - TOL
        holds = drop > 0 and (reaches or kb not in MAGNITUDE)
        rec |= {
            "drop_points": SC.rnd(drop),
            "implied_points": SC.rnd(imp),
            "two_se_points": SC.rnd(two_se),
            "implied_how": how,
            "reaches_implied_less_two_se": reaches,
            "read_on": "the implied drop"
            if kb in MAGNITUDE
            else "strictly below (the plant is not uniform over the cell)",
            "D_known_bad_minus_D_base": SC.rnd((ck["D"] or 0.0) - (cb["D"] or 0.0)),
            "holds": holds,
        }
        if lg in OF_RECORD_LANGS and not holds:
            ok = False
        langs[lg] = rec
    s_line: dict[str, Any] = {}
    for sid in ("S", "S4"):
        sb, sk = pt["scores"][sid]["X"].get("score"), pt["scores"][sid]["A"].get("score")
        s_line[sid] = {"base": SC.rnd(sb), "known_bad": SC.rnd(sk)}
        if kb in NO_S:
            s_line[sid]["reads"] = "not read (no named entry: NC has no denominator)"
            continue
        lower = sb is not None and sk is not None and sk < sb
        s_line[sid]["lower"] = lower
        ok = ok and lower
    if kb in NO_S:
        miss = [k for k in doc["missing_cells"] if k.startswith("NC|")]
        s_line["NC_missing_as_declared"] = bool(miss)
        ok = ok and bool(miss)
    return {
        "line": f"{kb} on {target} against {base}",
        "ok": bool(ok and planted_any),
        "languages": langs,
        "scores": s_line,
        "plant": mat["plants"][kb],
    }


def check_doors_given(names_door: Path | None, legs_w_dirs: Sequence[Path]) -> None:
    """(ii) refuses an EMPTY set (RV-XC3CARD m3): it never reads OK on doors it did not read."""
    if names_door is None and not legs_w_dirs:
        raise DoorRefused(
            "(ii) reads no regression door: give --names-door (2.7) and / or --legs-w (3.3); the D1 of record "
            "runs after L1 / L2 and N1 with their door files"
        )


def doors_line(names_door: Path | None, legs_w_dirs: Sequence[Path]) -> dict[str, Any]:
    """(ii): the word of every door file given; a kind not given is named "not read here" (the scorecard still refuses
    any names / legs_w input whose own door is not EQUAL)."""
    check_doors_given(names_door, legs_w_dirs)
    seen: list[tuple[str, Any]] = []
    if names_door is not None:
        seen.append(("names", SC.read_json(names_door).get("word")))
    for d in legs_w_dirs:
        w = (SC.read_json(Path(d) / "legs-w.json").get("door") or {}).get("word")
        seen.append((f"legs_w {Path(d).name}", w))
    not_here = [
        *(["names (2.7)"] if names_door is None else []),
        *(["legs_w (3.3)"] if not legs_w_dirs else []),
    ]
    return {
        "line": "(ii) the regression doors of 2.7 and 3.3",
        "ok": bool(seen) and all(w == "EQUAL" for _n, w in seen),
        "read": {n: w for n, w in seen},
        "not_read_here": [f"{k}: bound at score time" for k in not_here],
        "bound": "the scorecard refuses any names / legs_w input whose own regression door is not EQUAL",
    }


def run_door(
    mat: Mapping[str, Any],
    wt: SC.Weights,
    legr_detail: Path | None,
    names_door: Path | None,
    legs_w_dirs: Sequence[Path],
    blocks_line: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    lines: list[dict[str, Any]] = []
    # (i)
    kg_card = door_card(mat, ["KG1"])
    bad = check_zero(t_copy_card(kg_card), wt)
    lines.append(
        {"line": "(i) T pooled as an arm, door material", "ok": not bad, "differ": bad[:20]}
    )
    if legr_detail is not None:
        det = SC.read_json(legr_detail)
        c = SC.CardInput(arms=["T"])
        for lg in SC.LANGS:
            for m, fg in (("FK", "M9.coverage"), ("RC", "M8.located_share")):
                r1 = SC._detail_rows(det, fg, lg, "T1")  # noqa: SLF001
                r2 = SC._detail_rows(det, fg, lg, "T2")  # noqa: SLF001
                if r1 and r2:
                    c.put("R0", m, lg, "T", SC.add_rows(r1, r2))
        bad = check_zero(t_copy_card(c), wt)
        lines.append(
            {
                "line": "(i) T pooled as an arm, Leg R runs of record (FK, RC)",
                "ok": not bad,
                "differ": bad[:20],
                "detail_sha256": SC.sha256_file(legr_detail),
            }
        )
    # (ii)
    lines.append(doors_line(names_door, legs_w_dirs))
    # (iii)
    kg = SC.score_card(kg_card, wt)
    lines.append(
        {
            "line": "(iii) KG1 reads S > 0",
            "ok": (kg["scores"]["S"]["X"]["score"] or 0) > 0,
            "S": kg["scores"]["S"]["X"]["score"],
            "S4": kg["scores"]["S4"]["X"]["score"],
        }
    )
    for kb in LINES:
        lines.append(
            {**read_line(kb, mat, wt), "line": f"(iii) {LINES[kb][1]}: {kb} against {LINES[kb][0]}"}
        )
    # (iv)
    cards = [kg_card, *[door_card(mat, [LINES[kb][0], kb]) for kb in LINES]]
    same = all(SC.dump(SC.score_card(c, wt)) == SC.dump(SC.score_card(c, wt)) for c in cards)
    lines.append(
        {
            "line": "(iv) two scoring runs byte-identical (every door card)",
            "ok": same,
            "cards": len(cards),
        }
    )
    lines.append(
        dict(blocks_line)
        if blocks_line is not None
        else {
            "line": "(v) the names kit's blocks equal the weights' declaration",
            "ok": False,
            "why": "not read",
        }
    )
    failed = [ln["line"] for ln in lines if not ln["ok"]]
    return {
        "schema": SCHEMA,
        "word": "OPEN" if not failed else "CLOSED",
        "failed": failed,
        "lines": lines,
        "scorecard_sha256": SC.code_sha256(),
        "door_sha256": SC.sha256_file(Path(__file__)),
        "weights_sha256": wt.sha256,
        "material": {k: v for k, v in mat["material"].items()},
        "levels": mat["levels"],
        "stamp": "NOT A READING: the door reads the arithmetic, never a prompt",
    }


def door_lines(doc: Mapping[str, Any]) -> list[str]:
    out = [f"XC3-DOOR: {doc['word']}" + (f" ({'; '.join(doc['failed'])})" if doc["failed"] else "")]
    for ln in doc["lines"]:
        body = {k: v for k, v in ln.items() if k not in ("line", "ok")}
        out.append(
            f"XC3-DOOR {ln['line']}: {'OK' if ln['ok'] else 'NOT OK'} {json.dumps(body, sort_keys=True)}"
        )
    out.append(
        f"XC3-DOOR STAMP scorecard_sha256 {doc['scorecard_sha256']} door_sha256 {doc['door_sha256']} weights_sha256 "
        f"{doc['weights_sha256']} material_sha256 {doc['material']['material_sha256']}"
    )
    return out


def cmd_run(a: argparse.Namespace) -> int:
    out = Path(a.out).resolve()
    try:
        if out.exists() and any(out.iterdir()):
            raise DoorRefused(f"--out {out} is not empty (written once)")
        check_doors_given(a.names_door, a.legs_w or [])
        wt = SC.load_weights(a.weights)
        blocks = names_kit_blocks(a.names_kit_root, a.record_m12, wt)
        mat = build_material(Path(a.plan).resolve(), Path(a.rules).resolve(), out / "local-only")
        doc = run_door(mat, wt, a.legr_detail, a.names_door, a.legs_w or [], blocks)
    except (DoorRefused, SC.CardRefused, OSError, ValueError, KeyError) as e:
        print(f"XC3-DOOR REFUSED: {type(e).__name__}: {e}", flush=True)
        return 2
    except Exception as e:  # noqa: BLE001 - a refusal of a sibling tool (C3C4Refused, SynthRefused, MG.Refused)
        print(f"XC3-DOOR REFUSED: {type(e).__name__}: {e}", flush=True)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    (out / "door.json").write_text(SC.dump(doc), encoding="ascii")
    lines = door_lines(doc)
    (out / "door.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for ln in lines:
        print(ln[:400], flush=True)
    return 0 if doc["word"] == "OPEN" else 3


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xc3.door", description=(__doc__ or "").split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument(
        "--rules",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "xprompt" / "rules" / "xp-rules.json",
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--weights", type=Path, default=SC.WEIGHTS_DEFAULT)
    p.add_argument("--names-kit-root", type=Path, required=True)
    p.add_argument("--record-m12", type=Path, default=RECORD_M12)
    p.add_argument("--legr-detail", type=Path, default=None)
    p.add_argument("--names-door", type=Path, default=None)
    p.add_argument("--legs-w", type=Path, action="append", default=None)
    p.set_defaults(fn=cmd_run)
    a = ap.parse_args(list(argv) if argv is not None else None)
    return int(a.fn(a))


if __name__ == "__main__":
    sys.exit(main())
