"""XC3 NAMES SCORER (B-NAMES; DESIGN-XC3 r1 sections 2.2-2.8; owner R-146-46; controllers D-1516, D-1525).

The per-arm names figures of the xc3 comparison, for EVERY arm (T included), on the labels of an xc3 names round (a run
root of the M12 kit with XC3-ARMS.json; m12kit.xc3) and the labels of the M12 round of record. No model, no network, no
DB; byte-deterministic (no clock; sorted keys). Figures, counts and words only in score/names.json and on the console;
surfaces and document ids only under local-only/ (LANE.09).

TWO BLOCKS (2.2): S = the record's 148 chunks (draw positions 1..37 a language), H = held out (positions 41..77 a
language), read in the one top-up round; every figure is printed on S, on H and on the two POOLED, each on its own
universe (2.7 "the three prints"). A unit's block is read from units.json (a private table).
TWO LABEL SETS (2.5, declared): PRIMARY = a surface of the record (the 3,089, block S): its reads of record; any other
surface: its top-up reads. ROUND-2 = every surface by its top-up reads alone. Block H has no label of record: its two
sets are the same top-up set. Written as label files (schema xp-m12-labels/1 + per-row "round": record | topup and
"block": S | H) under local-only/labels/. CONSISTENCY per language and BOTH maps, of the record's surfaces: the top-up
final equal to the final of record (both resolved; unsure / UNRESOLVED on either side counted apart), and the NET SHIFT
(the name share of those surfaces in the round of record against the top-up). Agreement under 0.90 on EITHER map in en
or ru: the pre-declared remedy (ROUND-2 as primary for that language) is named in ``primary_set_by_language`` and a FLAG
line, for the controller before the scorecard is read.
THE WEIGHT (2.6 r1, READER BY READER): for a map M (clause = m12.final_label's "final", strict = its "strict") m_M(r) =
the pinned m12.final_label of the DOUBLED read [r, r] (that reader's own reading); w = 1 when m_M(read 1) = m_M(read 2)
= the final value of M; w = w3 otherwise; OUT (no weight) when the final is unsure or UNRESOLVED. w3 = 0.5
(pre-declared), sensitivities 1 and 0. Type agreement's weight, the same rule on the type (3.3's general form): 1 when
both readers' own types equal the final type, else w3. A rate = SUM w y / SUM w over its population; every rate carries
its raw k / n and its w3 units in k and in n. Counts are kept per document as [k1, k3, n1, n3] (weight-1 and w3 units),
so every w3 is exact arithmetic.
THE FIGURES (2.7), per block, label set, w3, language, map and arm (T = T1 and T2 pooled by sums; T1 and T2 apart), on
the documents complete in EVERY present run (1.5: a document missing, raised or cut in any run is dropped from all; the
common count printed). An entry's records give its KIND: named-only, generic-only or mixed; today's prompt (run.json
prompt_variant none) has no kind: every entry is a handle, counted named-only. HANDLE (R0, r1 m1) = at least one named
record (named-only or mixed); the card's rule (R4) = every record named (mixed in no numerator):
  NN_all  of the arm's entries, not a name            FH / FH_R4  of its handles, not a name
  LH      of its generic-only entries, a name ("none" for today's prompt)
  NR      of the names in U, listed (any kind)        HR / HR_R4  of the names in U, listed as a handle
  GAP_named_only / GAP_mixed / GAP_generic_only / GAP_not_listed   the names in U by how the arm holds them (shares)
  NK_T / NK_T_R4   HR on the names today's prompt lists (T1 or T2)
  ONLY    the names in U only this arm's group listed (a count)
  MIX     its mixed entries and the names among them ("none" for today's prompt)
  TA / TA_R4   type agreement on its handles with a resolved type (a mixed handle's NAMED records' types; "none" for T)
U = the labelled surfaces of the block's drawn chunks pooled over the present arms. xc3's NR is on that pool: it is NOT
xc2's NR (both named apart).
INTERVALS (2.8, information only): the paired document bootstrap of record (xc2.score._boot_ratio_diff, the rules'
seed and n; every document of the language a cluster, a document without entries a zero row) on weighted rows (w3 0.5,
PRIMARY), arm - reference, for X, A, B, C against T, A, B, C against X and T2 against T1, on FH, HR, NR, NN_all (R0),
per block and pooled.
THE REGRESSION DOOR (2.7, 4.8 (ii)): w3 = 1, runs T1 and X only, block S, the universe cut to their surfaces (the pinned
m12.pooled_units at the record's n), the labels of record and R4's rule: THIS scorer's arithmetic must equal the
record's m12.json exactly (T_nn, FH, LH, NR_T, NR_X, type agreement, documents, L3 / L5 intervals; both maps; four
languages). DIFFERS: no figure is written (names-door.json says why) and the score STOPs. The top-up's known answers
(N7) stopping is a STOP too (an instrument stop: NO READING). The scorecard reads score/names.json and, for its own
document resampling, local-only/score/names-rows.json (per document [k1, k3, n1, n3]).

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -m xc3.names score --run R     (also: python -m m12kit score --run R)
    python -m xc3.names door --run R          the regression door alone (names-door.json; XC3-DOOR 4.8 (ii) reads it)
Exit codes: 0 done, 2 refused, 3 a STOP (the door DIFFERS; the known answers stop).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from m12kit import common as K
from m12kit import xc3 as X3

SCHEMA = "xc3-names/2"
DOOR_SCHEMA = "xc3-names-door/1"
ROWS_SCHEMA = "xc3-names-rows/2"
LABELS_SCHEMA = "xp-m12-labels/1"
NAMES_FILE = "names.json"
DOOR_FILE = "names-door.json"
ROWS_FILE = "names-rows.json"
#: 2.6: w3 pre-declared, and its two sensitivities
W3 = 0.5
W3_SENSITIVITIES = (1.0, 0.0)
W3_ALL = (W3, *W3_SENSITIVITIES)
#: fa is printed APART (DESIGN-XC3 2.7, 4.2, 4.5; R-143-38): its console lines come last, in a block of their own
FA = "fa"
#: the two maps: the concept-clause (verdict) map and the strict map, as m12.final_label names them
MAPS = {"clause": "final", "strict": "strict"}
SETS = ("PRIMARY", "ROUND-2")
#: the prints of 2.7: block S, block H (held out), the two pooled
BLOCKS_OUT = ("S", "H", "pooled")
GAPS = ("GAP_named_only", "GAP_mixed", "GAP_generic_only", "GAP_not_listed")
FIGS = (
    "NN_all",
    "FH",
    "FH_R4",
    "LH",
    "NR",
    "HR",
    "HR_R4",
    *GAPS,
    "NK_T",
    "NK_T_R4",
    "ONLY",
    "MIX",
)
#: figures today's prompt does not have (no kind): printed "none"
NO_KIND_FIGS = ("LH", "MIX")
NO_KIND = "none (today's prompt has no kind: every entry is a handle)"
#: 2.5: the consistency line and the languages it reads
CONSISTENCY_MIN = 0.90
CONSISTENCY_LANGS = ("en", "ru")
#: 2.8: the pairs (arm, reference) and the figures of the intervals
PAIRS = (
    ("X", "T"),
    ("A", "T"),
    ("B", "T"),
    ("C", "T"),
    ("A", "X"),
    ("B", "X"),
    ("C", "X"),
    ("T2", "T1"),
)
BOOT_FIGS = ("FH", "HR", "NR", "NN_all")
#: the scorer's arms: today's prompt pooled, its two runs apart, then the other arms (DESIGN-XC3 0.3)
ARMS_OUT = ("T", "T1", "T2", "X", "A", "B", "C")
GROUP = {"T1": "T", "T2": "T", "X": "X", "A": "A", "B": "B", "C": "C"}
NR_NOTE = (
    "xc3's NR is on the pool of every present arm's surfaces: it is NOT xc2's NR (a larger pool, the same labels); "
    "both are printed under their own names"
)


def _m12() -> Any:
    from m12kit import pins

    return pins.module("m12")


def _rnd(x: float | None) -> float | None:
    from xprompt import margins as MG

    return MG.rnd(x)


# ================================================================================================== labels and weights
def label_info(rules: Mapping[str, Any], reads: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Per map (value, class): class "one" when both first readers' OWN readings (m12.final_label on the doubled read)
    equal the final value, "w3" otherwise, None when the final is unsure / UNRESOLVED (OUT); "type": (final type,
    class) by the same rule on the readers' own types (2.6 r1; 3.3)."""
    M = _m12()
    if len(reads) < 2:
        raise K.Refused("names: a label row holds fewer than two reads")
    fl = M.final_label(rules, list(reads))
    own = [M.final_label(rules, [dict(r), dict(r)]) for r in reads[:2]]
    out: dict[str, Any] = {}
    for mp, key in MAPS.items():
        v = fl[key]
        if v in (M.UNSURE, M.UNRESOLVED):
            out[mp] = (str(v), None)
        else:
            out[mp] = (str(v), "one" if own[0][key] == own[1][key] == v else "w3")
    t = fl["type"]
    one = str(reads[0].get("type")) == str(reads[1].get("type")) == str(t)
    out["type"] = (str(t), None if t == M.UNRESOLVED else ("one" if one else "w3"))
    return out


def reads_of(doc: Mapping[str, Any], what: str) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """(chunk, surface) -> reads of a label file (schema xp-m12-labels/1; a key twice refuses)."""
    if doc.get("schema") != LABELS_SCHEMA:
        raise K.Refused(f"names: {what} is not a {LABELS_SCHEMA} label file")
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in doc.get("units") or []:
        k = (str(r["chunk_id"]), str(r["surface"]))
        if k in out:
            raise K.Refused(f"names: {what} labels a (chunk, surface) twice")
        out[k] = [{"kind": x["kind"], "type": x["type"]} for x in r.get("reads") or []]
    return out


def label_sets(
    record: Mapping[tuple[str, str], list[dict[str, Any]]],
    topup: Mapping[tuple[str, str], list[dict[str, Any]]],
    universe: set[tuple[str, str]],
    block_s: set[tuple[str, str]],
) -> dict[str, dict[tuple[str, str], tuple[str, list[dict[str, Any]]]]]:
    """PRIMARY and ROUND-2 over the universe (both blocks): key -> (round, reads). Refuses a universe key with no
    top-up label (the round re-reads everything, 2.3) or a record key outside block S's universe (a moved run)."""
    miss = universe - set(topup)
    if miss:
        raise K.Refused(
            f"names: {len(miss)} surface(s) of the round carry no top-up label (consolidate after the main read)"
        )
    stray = set(record) - block_s
    if stray:
        raise K.Refused(f"names: {len(stray)} surface(s) of record are not in block S's units")
    prim = {
        k: (("record", list(record[k])) if k in record else ("topup", list(topup[k])))
        for k in universe
    }
    r2 = {k: ("topup", list(topup[k])) for k in universe}
    return {"PRIMARY": prim, "ROUND-2": r2}


def label_file(
    set_name: str,
    rows: Mapping[tuple[str, str], tuple[str, list[dict[str, Any]]]],
    block_of: Mapping[tuple[str, str], str],
    addendum: Any,
) -> dict[str, Any]:
    """A merged label file: the pinned schema plus per-row round and block fields (2.8 "labels")."""
    return {
        "schema": LABELS_SCHEMA,
        "set": set_name,
        "addendum_sha256": addendum,
        "units": [
            {
                "chunk_id": c,
                "surface": s,
                "round": rows[(c, s)][0],
                "block": block_of[(c, s)],
                "reads": rows[(c, s)][1],
            }
            for c, s in sorted(rows)
        ],
    }


# ================================================================================================== the counts
class Acc:
    """Per document [k1, k3, n1, n3]: weight-1 and w3 units in the numerator and the denominator."""

    def __init__(self) -> None:
        self.docs: dict[str, list[int]] = {}

    def touch(self, doc: str) -> None:
        self.docs.setdefault(doc, [0, 0, 0, 0])

    def add(self, doc: str, cls: str, y: bool) -> None:
        r = self.docs.setdefault(doc, [0, 0, 0, 0])
        if cls == "one":
            r[2] += 1
            r[0] += int(bool(y))
        else:
            r[3] += 1
            r[1] += int(bool(y))

    def __add__(self, other: Acc) -> Acc:
        out = Acc()
        for d in sorted(set(self.docs) | set(other.docs)):
            a, b = self.docs.get(d, [0, 0, 0, 0]), other.docs.get(d, [0, 0, 0, 0])
            out.docs[d] = [x + y for x, y in zip(a, b, strict=True)]
        return out

    def totals(self) -> list[int]:
        t = [0, 0, 0, 0]
        for r in self.docs.values():
            for i in range(4):
                t[i] += r[i]
        return t

    def rate(self, w3: float) -> dict[str, Any]:
        k1, k3, n1, n3 = self.totals()
        k, n = k1 + w3 * k3, n1 + w3 * n3
        return {
            "k": k,
            "n": n,
            "rate": _rnd(k / n) if n else None,
            "raw_k": k1 + k3,
            "raw_n": n1 + n3,
            "w3_in_k": k3,
            "w3_in_n": n3,
        }

    def rows(self, w3: float) -> dict[str, list[float]]:
        return {d: [r[0] + w3 * r[1], r[2] + w3 * r[3]] for d, r in sorted(self.docs.items())}


def kind_of(records: Sequence[Mapping[str, Any]]) -> str:
    """named | generic | mixed: the pinned m12.x_kind (every record named / every one generic / else)."""
    return str(_m12().x_kind(records))


def compute(
    units: Mapping[str, Sequence[Mapping[str, Any]]],
    side: Mapping[str, Mapping[str, Mapping[str, Any]]],
    today: set[str],
    info: Mapping[tuple[str, str], Mapping[str, Any]],
    keep: Mapping[str, set[str]] | None,
) -> dict[str, Any]:
    """The counts of every arm in ``side`` over the units (lang -> [{chunk_id, doc_id, surfaces}]) whose document is
    kept (``keep`` None: every document). ``today``: the arms of today's prompt (every entry a handle, named-only).
    Returns {lang: {"docs": [...], "acc": {arm: {map: {fig: Acc}}}, "ta": {arm: {"TA"|"TA_R4": Acc}}, "surfaces": n}}
    (ONLY is each arm's group's: T1 / T2 carry T's)."""
    arms = sorted(side)
    groups = sorted({GROUP.get(a, a) for a in arms})
    out: dict[str, Any] = {}
    for lang in sorted(units):
        acc = {a: {mp: {f: Acc() for f in FIGS} for mp in MAPS} for a in arms}
        ta = {a: {"TA": Acc(), "TA_R4": Acc()} for a in arms}
        only = {g: {mp: Acc() for mp in MAPS} for g in groups}
        docs: list[str] = []
        nsurf = 0
        for u in units[lang]:
            cid, doc = str(u["chunk_id"]), str(u["doc_id"])
            if keep is not None and doc not in keep.get(lang, set()):
                continue
            if doc not in docs:
                docs.append(doc)
            for a in arms:
                for mp in MAPS:
                    for f in FIGS:
                        acc[a][mp][f].touch(doc)
                ta[a]["TA"].touch(doc)
                ta[a]["TA_R4"].touch(doc)
            for g in groups:
                for mp in MAPS:
                    only[g][mp].touch(doc)
            for s in u["surfaces"]:
                key = (cid, str(s))
                if key not in info:
                    raise K.Refused(f"names: a surface of a drawn unit ({lang}) carries no label")
                li = info[key]
                nsurf += 1
                listed = {a: str(s) in side[a].get(cid, {}) for a in arms}
                kind = {
                    a: ("named" if a in today else kind_of(side[a][cid][str(s)]))
                    for a in arms
                    if listed[a]
                }
                in_t = any(listed[a] for a in arms if a in today)
                for mp in MAPS:
                    v, cls = li[mp]
                    if cls is None:
                        continue
                    is_name = v == "name"
                    for a in arms:
                        A = acc[a][mp]
                        k = kind.get(a)
                        handle, handle_r4 = k in ("named", "mixed"), k == "named"
                        if listed[a]:
                            A["NN_all"].add(doc, cls, not is_name)
                            if handle:
                                A["FH"].add(doc, cls, not is_name)
                            if handle_r4:
                                A["FH_R4"].add(doc, cls, not is_name)
                            if k == "generic":
                                A["LH"].add(doc, cls, is_name)
                            if k == "mixed":
                                A["MIX"].add(doc, cls, is_name)
                        if not is_name:
                            continue
                        A["NR"].add(doc, cls, listed[a])
                        A["HR"].add(doc, cls, handle)
                        A["HR_R4"].add(doc, cls, handle_r4)
                        A["GAP_named_only"].add(doc, cls, k == "named")
                        A["GAP_mixed"].add(doc, cls, k == "mixed")
                        A["GAP_generic_only"].add(doc, cls, k == "generic")
                        A["GAP_not_listed"].add(doc, cls, not listed[a])
                        if in_t:
                            A["NK_T"].add(doc, cls, handle)
                            A["NK_T_R4"].add(doc, cls, handle_r4)
                    if is_name:
                        by = {GROUP.get(a, a) for a in arms if listed[a]}
                        if len(by) == 1:
                            only[next(iter(by))][mp].add(doc, cls, True)
                # TA (2.7; m12.score's reading): a handle of an arm with a kind, the clause final resolved, the type
                # resolved; y = the coarse types of its NAMED records are exactly the final type (R0: named-only or
                # mixed; R4: named-only, as the card and the record read it)
                t, tcls = li["type"]
                if li["clause"][1] is None or tcls is None:
                    continue
                for a in arms:
                    k = kind.get(a)
                    if a in today or k not in ("named", "mixed"):
                        continue
                    recs = [r for r in side[a][cid][str(s)] if str(r.get("kind")) == "named"]
                    y = {str(r.get("coarse_type")) for r in recs} == {t}
                    ta[a]["TA"].add(doc, tcls, y)
                    if k == "named":
                        ta[a]["TA_R4"].add(doc, tcls, y)
        for a in arms:
            for mp in MAPS:
                acc[a][mp]["ONLY"] = only[GROUP.get(a, a)][mp]
        out[lang] = {"docs": docs, "acc": acc, "ta": ta, "surfaces": nsurf}
    return out


def pooled_t(block: Mapping[str, Any]) -> None:
    """Adds arm "T" = T1 + T2 (sums, per document) to a compute() language block when both are present (ONLY is the
    group's own count, not summed)."""
    acc, ta = block["acc"], block["ta"]
    if "T1" in acc and "T2" in acc:
        acc["T"] = {
            mp: {
                f: (acc["T1"][mp][f] if f == "ONLY" else acc["T1"][mp][f] + acc["T2"][mp][f])
                for f in FIGS
            }
            for mp in MAPS
        }
        ta["T"] = {x: ta["T1"][x] + ta["T2"][x] for x in ("TA", "TA_R4")}
    elif "T1" in acc:
        acc["T"] = acc["T1"]
        ta["T"] = ta["T1"]


# ================================================================================================== documents
def dropped_docs(rnd: X3.Round) -> dict[str, tuple[set[str], dict[str, str]]]:
    """arm -> (the documents its side file holds, {document: why} for one raised or cut there): legr_score's reading
    of a dropped cluster (1.5: a document missing, raised or cut in any present arm is dropped from every arm)."""
    from xprompt import legr_score as LS
    from xprompt import sidefile as SF

    out: dict[str, tuple[set[str], dict[str, str]]] = {}
    for a in rnd.present():
        d = rnd.arms[a].dir
        assert d is not None
        by: dict[str, list[dict[str, Any]]] = {}
        for row in SF.load_run(d).rows("side"):
            by.setdefault(str(row.get("unit_id")), []).append(
                {"error": row.get("error"), "cut": row.get("cut")}
            )
        why = {u: LS._dropped(rows) for u, rows in by.items()}  # noqa: SLF001 - legr_score's own reading
        out[a] = (set(by), {u: str(w) for u, w in why.items() if w})
    return out


def common_docs(
    units: Mapping[str, Sequence[Mapping[str, Any]]],
    dropped: Mapping[str, tuple[set[str], Mapping[str, str]]],
) -> tuple[dict[str, set[str]], dict[str, Any]]:
    """lang -> the drawn documents complete in every present arm; and the counts (drawn, common, dropped by arm and
    reason)."""
    keep: dict[str, set[str]] = {}
    counts: dict[str, Any] = {}
    for lang, us in sorted(units.items()):
        drawn = sorted({str(u["doc_id"]) for u in us})
        by_arm: dict[str, dict[str, int]] = {}
        ok = set(drawn)
        for a, (held, dd) in sorted(dropped.items()):
            c: dict[str, int] = {}
            for d in drawn:
                w = "missing" if d not in held else dd.get(d)
                if w:
                    ok.discard(d)
                    c[w] = c.get(w, 0) + 1
            by_arm[a] = c
        keep[lang] = ok
        counts[lang] = {"drawn": len(drawn), "common_complete": len(ok), "dropped_by_arm": by_arm}
    return keep, counts


# ================================================================================================== the figures
def figures_block(
    comp: Mapping[str, Any], w3: float, arms_present: Sequence[str], today: set[str]
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for a in ARMS_OUT:
        if a not in arms_present:
            continue
        per: dict[str, Any] = {}
        for lang, blk in sorted(comp.items()):
            acc = blk["acc"][a]
            is_t = a == "T" or a in today
            mp_out: dict[str, Any] = {}
            for mp in MAPS:
                mp_out[mp] = {
                    f: (NO_KIND if is_t and f in NO_KIND_FIGS else acc[mp][f].rate(w3))
                    for f in FIGS
                }
            for x in ("TA", "TA_R4"):
                mp_out[x] = NO_KIND if is_t else blk["ta"][a][x].rate(w3)
            per[lang] = mp_out
        out[a] = per
    return out


def intervals(
    comp: Mapping[str, Any], rules: Mapping[str, Any], arms_present: Sequence[str]
) -> dict[str, Any]:
    """2.8: the paired document bootstrap of record on weighted rows at w3 0.5 (arm - reference)."""
    from xc2 import score as S
    from xprompt import margins as MG

    seed = MG.boot_seed(rules)
    out: dict[str, Any] = {}
    for lang, blk in sorted(comp.items()):
        out[lang] = {}
        for mp in MAPS:
            per: dict[str, Any] = {}
            for a, b in PAIRS:
                if a not in arms_present or b not in arms_present:
                    continue
                per[f"{a}-{b}"] = {
                    f: S._boot_ratio_diff(  # noqa: SLF001 - the resampler of record, imported (rules bootstrap)
                        blk["acc"][a][mp][f].rows(W3),
                        blk["acc"][b][mp][f].rows(W3),
                        0,
                        1,
                        seed=seed,
                    )
                    for f in BOOT_FIGS
                }
            out[lang][mp] = per
    return out


def consistency(
    rules: Mapping[str, Any],
    record: Mapping[tuple[str, str], list[dict[str, Any]]],
    topup: Mapping[tuple[str, str], list[dict[str, Any]]],
    lang_of: Mapping[tuple[str, str], str],
) -> dict[str, Any]:
    """2.5 r1: per language and map, of the record's surfaces: top-up final == final of record (both resolved), the
    unsure / UNRESOLVED counted apart, and the NET SHIFT (each round's name share over its own resolved finals)."""
    out: dict[str, Any] = {}
    for k in sorted(record):
        lang = lang_of[k]
        a, b = label_info(rules, record[k]), label_info(rules, topup[k])
        for mp in MAPS:
            c = out.setdefault(lang, {}).setdefault(
                mp,
                {
                    "equal": 0,
                    "both_resolved": 0,
                    "record_out": 0,
                    "topup_out": 0,
                    "both_out": 0,
                    "record_names": 0,
                    "record_resolved": 0,
                    "topup_names": 0,
                    "topup_resolved": 0,
                },
            )
            ra, rb = a[mp][1] is not None, b[mp][1] is not None
            if ra:
                c["record_resolved"] += 1
                c["record_names"] += a[mp][0] == "name"
            if rb:
                c["topup_resolved"] += 1
                c["topup_names"] += b[mp][0] == "name"
            if ra and rb:
                c["both_resolved"] += 1
                c["equal"] += a[mp][0] == b[mp][0]
            elif not ra and not rb:
                c["both_out"] += 1
            elif not ra:
                c["record_out"] += 1
            else:
                c["topup_out"] += 1
    for per in out.values():
        for c in per.values():
            c["rate"] = _rnd(c["equal"] / c["both_resolved"]) if c["both_resolved"] else None
            rs = c["record_names"] / c["record_resolved"] if c["record_resolved"] else None
            ts = c["topup_names"] / c["topup_resolved"] if c["topup_resolved"] else None
            c["record_name_share"], c["topup_name_share"] = _rnd(rs), _rnd(ts)
            c["net_shift"] = _rnd(ts - rs) if rs is not None and ts is not None else None
    return out


def remedy(cons: Mapping[str, Any], langs: Sequence[str]) -> dict[str, str]:
    """2.5's pre-declared remedy: ROUND-2 as primary for a language of CONSISTENCY_LANGS whose agreement is under
    CONSISTENCY_MIN on EITHER map (an unreadable agreement there is named too)."""
    out = {}
    for lang in langs:
        rates = [((cons.get(lang) or {}).get(mp) or {}).get("rate") for mp in MAPS]
        flag = lang in CONSISTENCY_LANGS and any(
            r is None or float(r) < CONSISTENCY_MIN for r in rates
        )
        out[lang] = "ROUND-2" if flag else "PRIMARY"
    return out


def label_counts(
    sets: Mapping[str, Mapping[tuple[str, str], tuple[str, list[dict[str, Any]]]]],
    infos: Mapping[str, Mapping[tuple[str, str], Mapping[str, Any]]],
    lang_of: Mapping[tuple[str, str], str],
    block_of: Mapping[tuple[str, str], str],
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for sname, rows in sets.items():
        per: dict[str, Any] = {}
        for k, (rnd_, _reads) in sorted(rows.items()):
            c = per.setdefault(
                f"{lang_of[k]} {block_of[k]}",
                {"surfaces": 0, "from_record": 0, "from_topup": 0}
                | {f"{mp}_{x}": 0 for mp in MAPS for x in ("w3", "out")},
            )
            c["surfaces"] += 1
            c["from_record" if rnd_ == "record" else "from_topup"] += 1
            for mp in MAPS:
                cls = infos[sname][k][mp][1]
                c[f"{mp}_w3"] += cls == "w3"
                c[f"{mp}_out"] += cls is None
        out[sname] = per
    return out


# ================================================================================================== the regression door
def regression_door(
    rules: Mapping[str, Any],
    draw_doc: Mapping[str, Any],
    t1: Mapping[str, Mapping[str, Any]],
    x: Mapping[str, Mapping[str, Any]],
    record_labels: Mapping[str, Any],
    record_m12: Mapping[str, Any],
) -> dict[str, Any]:
    """2.7's door: this scorer's arithmetic at w3 = 1 on T1 and X only, their surfaces only (the pinned
    m12.pooled_units at the record's n: block S), the labels of record and R4's rule, against the record's m12.json:
    every compared value equal. Returns {"word": EQUAL | DIFFERS, "compared", "differ": [paths]}."""
    from xc2 import score as S
    from xprompt import margins as MG

    M = _m12()
    n = {str(k): int(v) for k, v in (record_m12.get("n") or {}).items()}
    pooled = M.pooled_units(M.prefix(draw_doc, n), t1, x)
    rec = reads_of(record_labels, "the record's label file")
    info = {k: label_info(rules, v) for k, v in rec.items()}
    comp = compute(pooled, {"T1": t1, "X": x}, {"T1"}, info, None)
    seed = MG.boot_seed(rules)
    compared = 0
    differ: list[str] = []

    def eq_rate(path: str, mine: Mapping[str, Any], want: Mapping[str, Any]) -> None:
        nonlocal compared
        for f in ("k", "n", "rate"):
            compared += 1
            a, b = mine.get(f), want.get(f)
            same = (a is None and b is None) or (
                a is not None and b is not None and float(a) == float(b)
            )
            if not same:
                differ.append(f"{path}.{f}")

    def eq_diff(path: str, mine: Mapping[str, Any], want: Mapping[str, Any]) -> None:
        nonlocal compared
        for f in ("delta", "lo", "hi", "n_passages"):
            compared += 1
            if mine.get(f) != want.get(f):
                differ.append(f"{path}.{f}")

    by = record_m12.get("by_language") or {}
    if sorted(by) != sorted(comp):
        differ.append("languages")
    for lang, blk in sorted(comp.items()):
        rl = by.get(lang) or {}
        compared += 1
        if rl.get("documents") != len(blk["docs"]):
            differ.append(f"{lang}.documents")
        for mp in MAPS:
            want = rl if mp == "clause" else (rl.get("strict") or {})
            a_t, a_x = blk["acc"]["T1"][mp], blk["acc"]["X"][mp]
            eq_rate(f"{lang}.{mp}.T_nn", a_t["NN_all"].rate(1.0), want.get("T_nn") or {})
            eq_rate(f"{lang}.{mp}.FH", a_x["FH_R4"].rate(1.0), want.get("FH") or {})
            eq_rate(f"{lang}.{mp}.LH", a_x["LH"].rate(1.0), want.get("LH") or {})
            eq_rate(f"{lang}.{mp}.NR_T", a_t["NR"].rate(1.0), want.get("NR_T") or {})
            eq_rate(f"{lang}.{mp}.NR_X", a_x["NR"].rate(1.0), want.get("NR_X") or {})
            l3 = S._boot_ratio_diff(  # noqa: SLF001
                a_t["NN_all"].rows(1.0), a_x["FH_R4"].rows(1.0), 0, 1, seed=seed
            )
            l5 = S._boot_ratio_diff(a_t["NR"].rows(1.0), a_x["NR"].rows(1.0), 0, 1, seed=seed)  # noqa: SLF001
            eq_diff(f"{lang}.{mp}.L3_diff", l3, want.get("L3_diff") or {})
            eq_diff(f"{lang}.{mp}.L5_diff", l5, want.get("L5_diff") or {})
        eq_rate(
            f"{lang}.clause.type_agreement",
            blk["ta"]["X"]["TA_R4"].rate(1.0),
            rl.get("type_agreement") or {},
        )
    return {
        "schema": DOOR_SCHEMA,
        "word": "DIFFERS" if differ else "EQUAL",
        "compared": compared,
        "differ": differ,
        "rule": (
            "w3 = 1, runs T1 and X only, block S, the universe cut to their surfaces, the labels of record, R4's "
            "handle rule: this scorer's figures equal the record's m12.json (DESIGN-XC3 2.7)"
        ),
    }


def door_for(
    rnd: X3.Round, rules: Mapping[str, Any], side: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The regression door on a round's record and T1 / X runs (the record checked first: X3.record_problems)."""
    probs = X3.record_problems(rnd)
    if probs:
        raise K.Refused("names door: " + "; ".join(probs))
    sd = side if side is not None else X3.sides(rnd)
    doc = regression_door(
        rules,
        K.read_json(rnd.draw),
        sd["T1"],
        sd["X"],
        K.read_json(rnd.record_labels),
        K.read_json(rnd.record_m12),
    )
    doc["inputs"] = {
        "record_labels_sha256": K.sha_file(rnd.record_labels),
        "record_m12_sha256": K.sha_file(rnd.record_m12),
        "draw_sha256": K.sha_file(rnd.draw),
        "t1_run": rnd.arms["T1"].run_id,
        "x_run": rnd.arms["X"].run_id,
        "rules_sha256": K.sha_file(K.RULES),
    }
    doc["of_record"] = rnd.of_record
    doc["stamp"] = "of record" if rnd.of_record else "NOT OF RECORD: rehearsal"
    return doc


# ================================================================================================== the round
def block_units(
    udoc: Mapping[str, Any],
) -> tuple[dict[str, dict[str, list[dict[str, Any]]]], dict[tuple[str, str], str]]:
    """block (S, H, pooled) -> lang -> [{chunk_id, doc_id, surfaces sorted}] in position order; and each key's block."""
    out: dict[str, dict[str, list[dict[str, Any]]]] = {b: {} for b in BLOCKS_OUT}
    block_of: dict[tuple[str, str], str] = {}
    for lang, us in sorted((udoc.get("by_language") or {}).items()):
        for u in sorted(us, key=lambda u: int(u["position"])):
            b = str(u.get("block") or "")
            if b not in ("S", "H"):
                raise K.Refused(
                    "names: a unit of units.json carries no block (not an xc3 r1 round)"
                )
            row = {
                "chunk_id": str(u["chunk_id"]),
                "doc_id": str(u["doc_id"]),
                "surfaces": sorted(str(it["text"]) for it in u["items"]),
            }
            for s in row["surfaces"]:
                block_of[(row["chunk_id"], s)] = b
            out[b].setdefault(lang, []).append(row)
            out["pooled"].setdefault(lang, []).append(row)
    return out, block_of


def score_round(run_root: Path) -> tuple[dict[str, Any] | None, list[str], int]:
    """``score --run R`` on an xc3 root: the doors (G2 of the round, the record), the regression door, the top-up's
    known answers and its label file complete, then the label sets, the figures on S, H and pooled, the consistency
    and the intervals. Writes local-only/score/names-door.json always; names.json, names-rows.json and
    labels/primary.json, labels/round2.json only when the door is EQUAL and the known answers hold. Returns
    (names.json or None, lines, exit code)."""
    from m12kit import gates as G
    from xprompt import margins as MG

    run_root = Path(run_root)
    rnd = X3.load_round(run_root)
    udoc = X3.g2_material(run_root, rnd)
    rules = MG.load_rules(K.RULES)
    lo = K.local_only(run_root)
    sd_dir = lo / "score"
    lines = [*G.rehearsal_note(run_root), *rnd.notes]
    tp = lo / "labels" / "labels.json"
    if not tp.is_file():
        raise K.Refused("names: labels/labels.json is absent (consolidate the round first)")
    topup_doc = K.read_json(tp)
    if topup_doc.get("addendum_sha256") != MG.get(rules, "m12", "addendum_sha256"):
        raise K.Refused("names: the top-up's label file is not bound to m12.addendum_sha256")
    side = X3.sides(rnd)
    door = door_for(rnd, rules, side)
    K.write_json(sd_dir / DOOR_FILE, door)
    lines.append(
        f"XC3 NAMES REGRESSION DOOR: {door['word']} ({door['compared']} values compared, {len(door['differ'])} "
        "differ; w3 1, T1 and X only, block S, R4's rule, the record's universe and labels, against the record's "
        "m12.json)"
    )
    if door["word"] != "EQUAL":
        lines.append(
            "XC3 NAMES: STOP: the scorer does not reproduce the figures of record: no figure is written"
        )
        return None, lines, 3
    ka = topup_doc.get("known_answer") or {}
    lines.append(
        f"XC3 NAMES known answers (top-up, N7): planted {ka.get('planted')} missed {ka.get('missed')} stop "
        f"{'yes' if ka.get('stop') else 'no'} (limit m7: plants are told by their shape)"
    )
    if ka.get("stop") or ka.get("stop") is None:
        lines.append(
            "XC3 NAMES: STOP: the top-up's known answers missed beyond the ROWS kit's stop rule (or were not "
            "checked): NO READING, an instrument stop to the controller"
        )
        return None, lines, 3
    blocks, block_of = block_units(udoc)
    lang_of = {
        (u["chunk_id"], s): lang
        for lang, us in blocks["pooled"].items()
        for u in us
        for s in u["surfaces"]
    }
    universe = set(lang_of)
    block_s = {k for k, b in block_of.items() if b == "S"}
    record = reads_of(K.read_json(rnd.record_labels), "the record's label file")
    topup = reads_of(topup_doc, "the top-up's label file")
    sets = label_sets(record, topup, universe, block_s)
    infos = {s: {k: label_info(rules, v[1]) for k, v in rows.items()} for s, rows in sets.items()}
    keep, doc_counts = common_docs(blocks["pooled"], dropped_docs(rnd))
    today = {
        a for a in rnd.present() if rnd.arms[a].role in ("T1", "T2") and rnd.arms[a].variant is None
    }
    present = [*(["T"] if "T1" in side else []), *rnd.present()]
    comps: dict[str, dict[str, Any]] = {}
    for b in BLOCKS_OUT:
        for sname in SETS:
            comp = compute(blocks[b], side, today, infos[sname], keep)
            for blk in comp.values():
                pooled_t(blk)
            comps[f"{b}|{sname}"] = comp
    figs = {
        b: {
            sname: {
                _w3key(w3): figures_block(comps[f"{b}|{sname}"], w3, present, today)
                for w3 in W3_ALL
            }
            for sname in SETS
        }
        for b in BLOCKS_OUT
    }
    cons = consistency(rules, record, topup, lang_of)
    prim_by = remedy(cons, sorted(blocks["pooled"]))
    ivs = {b: intervals(comps[f"{b}|PRIMARY"], rules, present) for b in BLOCKS_OUT}
    rows = {
        b: {
            sname: {
                lang: {
                    a: {mp: {f: blk["acc"][a][mp][f].docs for f in FIGS} for mp in MAPS}
                    | {x: blk["ta"][a][x].docs for x in ("TA", "TA_R4")}
                    for a in present
                }
                for lang, blk in sorted(comps[f"{b}|{sname}"].items())
            }
            for sname in SETS
        }
        for b in BLOCKS_OUT
    }
    held_docs = {
        lang: {b: len({u["doc_id"] for u in blocks[b].get(lang, [])}) for b in ("S", "H")}
        for lang in sorted(blocks["pooled"])
    }
    out = {
        "schema": SCHEMA,
        "of_record": rnd.of_record,
        "stamp": "of record" if rnd.of_record else "NOT OF RECORD: rehearsal",
        "w3": W3,
        "w3_sensitivities": list(W3_SENSITIVITIES),
        "maps": {"clause": "the concept-clause (verdict) map", "strict": "the strict map (N only)"},
        "handle_rules": {
            "R0": "a handle = at least one named record (FH, HR, NK_T, TA); today's prompt: every entry",
            "R4": "the card's rule: every record named (FH_R4, HR_R4, NK_T_R4, TA_R4); the regression door's rule",
        },
        "blocks": {
            "S": "the record's chunks (draw positions 1..n of record a language)",
            "H": f"held out: draw positions {rnd.block_h[0] + 1}..{rnd.block_h[1]} a language",
            "pooled": "S and H together",
        },
        "documents_by_block": held_docs,
        "label_sets": list(SETS),
        "label_sets_note": "block H has no label of record: its PRIMARY and ROUND-2 are the same top-up set",
        "primary_set_by_language": prim_by,
        "arms": {
            a: {
                "run_id": rnd.arms[a].run_id,
                "variant": rnd.arms[a].variant,
                "role": rnd.arms[a].role,
                "stand_in": rnd.arms[a].stand_in,
                "absent": rnd.arms[a].absent,
            }
            for a in X3.ARMS
        },
        "inputs": {
            "units_sha256": K.sha_file(lo / "frozen" / "units.json"),
            "topup_labels_sha256": K.sha_file(tp),
            "record_labels_sha256": K.sha_file(rnd.record_labels),
            "record_m12_sha256": K.sha_file(rnd.record_m12),
            "arms_config_sha256": rnd.config_sha256,
            "rules_sha256": K.sha_file(K.RULES),
            "draw_sha256": K.sha_file(rnd.draw),
            "blocks": udoc.get("blocks"),
        },
        "documents": doc_counts,
        "label_counts": label_counts(sets, infos, lang_of, block_of),
        "known_answer": {k: ka.get(k) for k in ("planted", "missed", "stop")},
        "consistency": cons,
        "figures": figs,
        "intervals": {
            "set": "PRIMARY",
            "w3": W3,
            "pairs": [f"{a}-{b}" for a, b in PAIRS],
            "by_block": ivs,
        },
        "regression_door": {k: door[k] for k in ("word", "compared", "differ")},
        "notes": [NR_NOTE],
    }
    addendum = topup_doc.get("addendum_sha256")
    K.write_json(
        lo / "labels" / "primary.json",
        label_file("PRIMARY", sets["PRIMARY"], block_of, addendum),
    )
    K.write_json(
        lo / "labels" / "round2.json",
        label_file("ROUND-2", sets["ROUND-2"], block_of, addendum),
    )
    K.write_json(
        sd_dir / ROWS_FILE,
        {"schema": ROWS_SCHEMA, "rows": rows, "cells": "[k1, k3, n1, n3] a document"},
    )
    K.write_json(sd_dir / NAMES_FILE, out)
    lines += report_lines(out)
    return out, lines, 0


def _w3key(w3: float) -> str:
    return f"w3={w3:g}"


def _r(rate: Any) -> str:
    if not isinstance(rate, Mapping):
        return "none"
    return (
        f"{rate['k']:g}/{rate['n']:g} ({rate['rate']}; raw {rate['raw_k']}/{rate['raw_n']}, w3 units "
        f"{rate['w3_in_k']}/{rate['w3_in_n']})"
    )


def _p(rate: Any) -> str:
    return "none" if not isinstance(rate, Mapping) else str(rate.get("rate"))


def lang_groups(langs: Sequence[str]) -> tuple[list[str], list[str]]:
    """The console's language order (DESIGN-XC3 2.7 "fa printed apart", 4.2 / 4.5; R-143-38): every language but fa
    in sorted order (en, ru, zh), then fa in a block of its own, never beside another language's figures."""
    rest = sorted(lang for lang in set(langs) if lang != FA)
    return rest, [FA] if FA in set(langs) else []


def report_lines(out: Mapping[str, Any]) -> list[str]:
    """Counts, rates and words only (no id, no surface). The languages other than fa first (en, ru, zh), then fa's
    block APART under its own heading line (``lang_groups``); the consistency flag (en and ru) between them."""
    lines = [f"XC3 NAMES {out['stamp']}: w3 {out['w3']} (sensitivities 1 and 0); {NR_NOTE}"]
    rest, fa = lang_groups([*out["documents"], *out["consistency"]])
    lines += _lang_lines(out, rest)
    flagged = [lang for lang, s in sorted(out["primary_set_by_language"].items()) if s == "ROUND-2"]
    lines.append(
        "XC3 NAMES CONSISTENCY FLAG: "
        + (
            f"agreement under {CONSISTENCY_MIN} on a map in {' and '.join(flagged)}: the pre-declared remedy is "
            "ROUND-2 as primary there (tell the controller before the scorecard is read)"
            if flagged
            else f"none (agreement at or over {CONSISTENCY_MIN} on both maps in en and ru)"
        )
    )
    if fa:
        lines.append(
            f"XC3 NAMES {FA} APART (DESIGN-XC3 2.7, 4.2; R-143-38): {FA}'s lines below, in a block of their own; no "
            f"{FA} figure is read beside another language's"
        )
        lines += _lang_lines(out, fa)
    return lines


def _lang_lines(out: Mapping[str, Any], langs: Sequence[str]) -> list[str]:
    """``report_lines``' per-language lines for ``langs`` only, in their order: documents, consistency, label counts,
    the figures of every block, the intervals."""
    want = list(langs)
    lines: list[str] = []
    for lang in want:
        if lang not in out["documents"]:
            continue
        c = out["documents"][lang]
        lines.append(
            f"XC3 NAMES {lang} documents: drawn {c['drawn']} complete in every present arm {c['common_complete']} "
            f"(by block {out['documents_by_block'].get(lang)}; dropped by arm {c['dropped_by_arm']})"
        )
    for lang in want:
        per = out["consistency"].get(lang)
        if per is None:
            continue
        lines.append(
            f"XC3 NAMES {lang} CONSISTENCY (block S, top-up = record, of the record's surfaces): "
            + "; ".join(
                f"{mp} {c['equal']}/{c['both_resolved']} ({c['rate']}) out record {c['record_out']} topup "
                f"{c['topup_out']} both {c['both_out']}; name share record {c['record_name_share']} top-up "
                f"{c['topup_name_share']} (net shift {c['net_shift']})"
                for mp, c in sorted(per.items())
            )
        )
    for sname in out["label_sets"]:
        for lang in want:
            for key, c in sorted(out["label_counts"][sname].items()):
                if key.split(" ", 1)[0] == lang:
                    lines.append(f"XC3 NAMES {sname} {key} labels: {c}")
    for b in BLOCKS_OUT:
        prim = out["figures"][b]["PRIMARY"][_w3key(W3)]
        s1 = out["figures"][b]["PRIMARY"][_w3key(1.0)]
        s0 = out["figures"][b]["PRIMARY"][_w3key(0.0)]
        for lang in want:
            if lang not in out["documents"]:
                continue
            for mp in MAPS:
                for a in ARMS_OUT:
                    if a not in prim or lang not in prim[a]:
                        continue
                    f = prim[a][lang][mp]
                    lines.append(
                        f"XC3 NAMES {b} PRIMARY {lang} {mp} {a}: NN_all {_r(f['NN_all'])} | FH {_r(f['FH'])} "
                        f"(R4 {_p(f['FH_R4'])}) | LH {_r(f['LH'])} | NR {_r(f['NR'])} | HR {_r(f['HR'])} (R4 "
                        f"{_p(f['HR_R4'])}) | GAP named-only {_p(f['GAP_named_only'])} mixed {_p(f['GAP_mixed'])} "
                        f"generic-only {_p(f['GAP_generic_only'])} not listed {_p(f['GAP_not_listed'])} | NK_T "
                        f"{_p(f['NK_T'])} (R4 {_p(f['NK_T_R4'])}) | ONLY {f['ONLY']['raw_k']} | MIX {_r(f['MIX'])}"
                        + (
                            f" | TA {_r(prim[a][lang]['TA'])} (R4 {_p(prim[a][lang]['TA_R4'])})"
                            if mp == "clause"
                            else ""
                        )
                    )
                    lines.append(
                        f"XC3 NAMES {b} PRIMARY {lang} {mp} {a} sensitivity w3 1 / 0: "
                        + " ".join(
                            f"{x} {_p(s1[a][lang][mp][x])}/{_p(s0[a][lang][mp][x])}"
                            for x in ("NN_all", "FH", "LH", "NR", "HR")
                        )
                    )
    for b, by_lang in sorted(out["intervals"]["by_block"].items()):
        for lang in want:
            per = by_lang.get(lang)
            if per is None:
                continue
            for mp, pairs in sorted(per.items()):
                for pair, figs in sorted(pairs.items()):
                    lines.append(
                        f"XC3 NAMES INTERVAL {b} {lang} {mp} {pair} (w3 {W3}, PRIMARY, information): "
                        + " ".join(
                            f"{f} {d['delta']} ({d['lo']} .. {d['hi']})"
                            for f, d in sorted(figs.items())
                        )
                    )
    return lines


def door_round(run_root: Path) -> tuple[dict[str, Any], list[str], int]:
    """``door --run R``: the regression door alone, written to local-only/score/names-door.json."""
    from xprompt import margins as MG

    rnd = X3.load_round(Path(run_root))
    doc = door_for(rnd, MG.load_rules(K.RULES))
    K.write_json(K.local_only(Path(run_root)) / "score" / DOOR_FILE, doc)
    line = (
        f"XC3 NAMES REGRESSION DOOR: {doc['word']} ({doc['compared']} values compared, {len(doc['differ'])} "
        "differ)"
    )
    return doc, [line], 0 if doc["word"] == "EQUAL" else 3


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m xc3.names", description=(__doc__ or "").split("\n\n")[0]
    )
    ap.add_argument("verb", choices=("score", "door"))
    ap.add_argument("--run", type=Path, required=True)
    a = ap.parse_args(list(argv) if argv is not None else None)
    from xprompt import margins as MG

    try:
        if a.verb == "door":
            _d, lines, rc = door_round(a.run)
        else:
            _o, lines, rc = score_round(a.run)
    except (K.Refused, MG.Refused, OSError, ValueError, KeyError) as exc:
        print(f"REFUSED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    for ln in lines:
        print(ln)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
