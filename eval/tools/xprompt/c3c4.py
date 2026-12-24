"""XPROMPT B5 — THE C3 / C4 HARNESS and THE WINDOW CHECK (session 146; TASKPLAN-XB2 r2 XB2-E; K-1, K-3, K-7, K-8, K-9;
CARD-XPROMPT sections 8-10; EVAL.05, EVAL.06, EVAL.09, EVAL.32).

Two commands, both at ZERO model cost, both NOT A READING of the card's question (the window is a check of record):

``window`` (AFTER S1; XB2-S2 step 5). Reads Leg R's live T1 and T2 ONLY (a door refuses an arm X run and any Leg S
run: the S2 fact route H4 has no window entry, r2) and S1's FIXED margins.json. For every (rule, language) pair the
rules data's ``kb_map`` marks WINDOWED (G1 / X1 excepted, below), each known-bad it maps (the PRIMARY and the "also"
ones) is synthesized ON T1 at every level of its ladder (``xprompt.synth``) and scored AGAINST T2 ALONE as the
reference, then THE OTHER WAY (on T2 against T1), through the scorer (``legr_score``) and the verdict (``verdict s2``)
exactly as S2 scores X, under the margins S1 really gave (T-bar from S1's margins.json, never from the case's rows;
never margins re-computed from the known-bad pair: that would absorb the damage into the floor; N2 of RR-XB2PLAN).
The coordinator's ruling on E's CI-1 restored this form (a known-bad scored with both real T runs as roles shares its
base with a T role and reads f(X) = (1-s)(1+c)/2 against c: blind). On byte-identical T1 / T2 side
files or equal side rows the window WRITES window.json with the top-level word NO READING (reason identical_runs; no
pair row, no claimed level: a zero-floor pair, K-9; controller D-1385) and exits 2. The known-good is T2 scored as if it were X
against T1 (harm rules only; G1's known-good is the kgq null). H3 is read by ``figures.M9.coverage.two_run``: H3
fires when tt - x > S1's margin, x = the planted run's coverage of the reference's units, tt = the UNPLANTED run's.
H2'S WINDOW ENTRY IS ARITHMETIC (rules window.h2_arithmetic, D-1381, D-1387): at the T-T pair's pooled e_T, n_T
and n_X = n_T / 2, the smallest e_X that fires rules.H2.test; SIGHTED iff it is at or under ceil(claimed_by_group x
n_X) calls; nothing is planted and kb_map.arithmetic_exemption keeps plants_zero / caught / K1_not_caught / N5b off
it. kb_map.plants_zero_primary: a BLOCKING pair whose primary plants 0 reads blind. G1'S WINDOW ENTRY (DESIGN-G1 section 4, D-1374; rules ``kgq``) is
window.json's ``kgq``: the null over the four languages (two labels a document, 2^D exact up to 24 documents, else
100,000 seeded draws) and the KG-Q ladder (200 seeded splits a rung; a seeded coin picks each document's base run;
the planted run read as X against the other by ``margins.exchange``), on census rows that must equal the scorer's
M8.located_share rows of T1 and T2. Per pair and known-bad it records
requested / planted per language, the word of the rule at each level and direction, the smallest level caught both
ways (the rule's resolution), and ONE word at the claimed level: ``caught`` (fired both ways with something planted
both ways) | ``blind`` (planted and missed) | ``not applicable`` (planted 0 both ways). ONLY the primary decides the
pair (kb_map.caught); the "also" known-bads print. It decides nothing itself: ``verdict s2`` applies K-1.

``all`` (BEFORE the tag; X3 + X4 + X5 in one command, R4). On the plan file's NAMED floors (K-3; never one file
against itself, K-9): (X3) XB2-C's C1 probes on this module's C1 pairs and XB2-C's attribution line on the S0 pair;
(X4) the window computation itself on the S0 run A / run B pair in arm T (margins by the pinned rule from THAT pair),
which is X4's per-(rule, language) check with planted beside requested and the EVAL.32 stop for a WINDOWED pair whose
primary plants 0 or misses at its claimed level; the WHOLE-RULE cases of the card's section 8 table (KG0 on [P],
KG0-live T-T and X-X, KG1 (its quote half KG-Q at 1.00), every known-bad at its claimed level, each Leg R known-bad
built ON KG1's output; G1 / X1 read on S0's arm-T rows as ONE cell, rules kgq.c3_cell), KB8 /
KB9 on the stub pair (absolute bars only: a zero floor, K-9); (X5) C4: the document-cluster bootstrap of the whole
S2 rule (P(same verdict) for the known-better and the known-worse worlds, P(correct decisive), EVAL.06 / EVAL.09) in
a pool of at most 8, the RERUN (S0 run A's X-against-T sub-verdict against run B's, on the rules that material
reaches) and byte-determinism (the scoring run twice, every output compared). Outputs: text-free evidence lines in
``<out>/*.txt`` (the card's section 10 keys; one verdict word a line, the CARD's word beside the stage word, 3.5)
and ``<out>/c3c4.json``; every run directory it builds goes under ``<out>/local-only/`` (LANE.09).

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -m xprompt.c3c4 window --t1 D --t2 D --manifest M \\
        --margins margins.json --rules RULES --out window.json [--work DIR] [--not-a-reading]
    PYTHONPATH=... systemd-run --user --scope -p MemoryMax=8G python -m xprompt.c3c4 all --plan P --rules RULES \\
        --out DIR

Exit codes: 0 done, 2 refused (a door, a missing input; nothing written) or, for `window`, a NO READING window written
(identical_runs), 3 an EVAL.32 STOP found (``all``: a known-good that does not
pass, a known-bad that does not fail, a WINDOWED pair blind or with nothing to plant on the S0 pair, a C4 figure under
0.95). No model call, no database, no network.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import math
import random
import shutil
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from xprompt import synth as SY

WINDOW_SCHEMA = "xp-window/1"
PLAN_SCHEMA = "xp-c3c4-plan/1"
ALL_SCHEMA = "xp-c3c4/1"
#: EVAL.06 / EVAL.09: P(same verdict) both ways and P(correct decisive) at or above this (the rule card's figure)
#: BG.19: pools of at most 8 in the capped scope
POOL_MAX = 8
STAGE_FAIL = ("HARM", "NO GAIN", "MIXED")
HARM_RULES = ("H1", "H2", "H3", "H4")
#: report-only since card r1 (rules.<id>.enabled false, D-1381): printed beside a case, never an act (no window pair,
#: no known-good firing, no known-bad target)
REPORT_ONLY_RULES = ("H3d", "G2")
#: a rule word that means the rule FIRED (verdict.json's per-rule vocabulary; ABOVE / holds for the gain rule G1)
FIRED_WORDS = ("fired", "FIRED", "ABOVE", "holds", "HOLDS", "GAIN")
#: the rules the RERUN compares (CARD section 9: what s0_adapter material reaches; H3 only with the unit mapping)
RERUN_RULES = (
    "G1",
    "X1",
    "H3",
)  # H2 is not read on S0 material (card 6.1, D-1390); G2 struck (D-1381)
#: a known-bad passes C3 only when its TARGET reads in the failing direction (review M4, D-1390): fired for an H
#: rule, BELOW for the gain rule's quote half (G1 on the one cell) and X1
FAIL_DIRECTION: dict[str, tuple[str, ...]] = {"G1": ("BELOW",), "X1": ("BELOW",)}
#: H2 on S0 material (S0 run A's recorded calls carry no unit tag; card r1 reads H2 by arithmetic): NOT READ
S0_H2_WHY = "not read on S0: H2 by arithmetic, card 6.1"
#: two-run material (rules window.two_runs, DESIGN-S6 section 4, D-1411 item 4): H3 has no known-good reading there
TWO_RUNS_WORD = "not read (two runs)"
TWO_RUNS_WHY = (
    "two runs"  # verdict.TWO_RUNS_WHY: the verdict maps a NOT READ with this why to TWO_RUNS_WORD
)
#: H1 on material without a raw (derive) layer (DESIGN-S6 section 3, D-1411): NOT APPLICABLE, in the window and in X4
NO_RAW_WHY = "NOT APPLICABLE: no raw layer (H1 reads the derive layer; DESIGN-S6 3)"
#: the rules read by the exchange key and G1's kgq window entry, not by a known-bad's pairs entry (margins.EXCHANGE_RULES)
EXCHANGE_RULES = ("G1", "X1")


class C3C4Refused(RuntimeError):
    """A door refused (exit 2)."""


def sha256_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def write_json(p: Path, obj: Any) -> str:
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True) + "\n"
    p.write_text(data, encoding="ascii")
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def local_only(p: Path) -> bool:
    return "local-only" in Path(p).resolve().parts


def make_local(p: Path) -> Path:
    p = Path(p)
    p.mkdir(parents=True, exist_ok=True)
    for q in [p, *p.parents]:
        if q.name == "local-only":
            q.chmod(0o700)
            break
    return p


# ================================================================================================== the verdict read


@dataclass
class VerdictRead:
    """What the harness needs of one verdict.json: the stage word, the card's word, and per (rule, language) the
    rule's word (``fired`` | ``clear`` | ``NO READING`` | ...)."""

    stage: str | None
    card: str | None
    words: dict[tuple[str, str], str] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    def fired(self, rule: str, lang: str) -> bool:
        return self.words.get((rule, lang)) in FIRED_WORDS

    def fired_any(self, rule: str) -> list[str]:
        return sorted(lg for (r, lg), w in self.words.items() if r == rule and w in FIRED_WORDS)


def read_verdict(obj: Mapping[str, Any]) -> VerdictRead:
    """CONTRACT POINT (XB2-E -> XB2-D; TASKPLAN-XB2 3.4 "verdict.json: ... per harm rule and language, fired | clear
    | NO READING"): the stage word at ``stage_word`` (or ``word``), the card's word at ``card_word``, and the rule words
    at ``rules.<rule id>.<language>`` (a string, or an object with ``word``); H2's language is ``pooled`` (or the call
    group). A verdict.json without a stage word refuses."""
    stage = obj.get("stage_word", obj.get("word"))
    if not isinstance(stage, str):
        raise C3C4Refused(
            "verdict.json carries no stage word (stage_word / word): contract point XB2-D"
        )
    words: dict[tuple[str, str], str] = {}
    for rid, per in (obj.get("rules") or {}).items():
        if not isinstance(per, Mapping):
            continue
        for lang, w in per.items():
            if isinstance(w, Mapping):
                w = w.get("word")
            if isinstance(w, str):
                words[(str(rid), str(lang))] = w
    card = obj.get("card_word")
    return VerdictRead(
        stage=stage, card=card if isinstance(card, str) else None, words=words, raw=dict(obj)
    )


# ================================================================================================== ports (the tools)


class Ports:
    """THE SIBLING TOOLS, by import (TASKPLAN-XB2 3.5): XB2-C's ``legr_score`` through its CLI function ``cli(argv)``
    (the contracted command lines), XB2-D's ``margins.main(argv)``, ``legs_bounds.build`` and the verdict's PURE
    functions (``verdict.legr_readings``, ``h4_readings``, ``legs_readings``, ``decide_s2``, ``card_word``): the same
    reading and decision code ``verdict s2`` runs, called on the harness's own run triple. Every call is NOT A
    READING. The harness touches the tools only through these methods (tests inject fakes)."""

    def measures(self, runs: Sequence[Path], frames: Path, out: Path) -> Path:
        from xprompt import legr_score as LS

        argv = ["measures", "--runs", *[str(r) for r in runs], "--manifest", str(frames)]
        rc = LS.cli([*argv, "--out", str(out), "--not-a-reading"])
        if rc != 0 or not Path(out).is_file():
            raise C3C4Refused(
                f"legr_score measures refused (rc {rc}) on {[Path(r).name for r in runs]}"
            )
        return Path(out)

    def tt_counts(self, runs: Sequence[Path], frames: Path, out: Path) -> dict[str, Any]:
        """The T-T pair's own counts from ONE ``legr_score measures`` on (T1, T2): ``m8`` (the M8.located_share
        rows per role, for the KG-Q census door) and ``m10`` ({group: {e_t, n_t}}, T1 and T2 pooled, for H2's
        window arithmetic, rules window.h2_arithmetic)."""
        m = self.measures(runs, frames, out)
        doc = json.loads(Path(m).read_text(encoding="utf-8"))
        d = json.loads(Path(m).with_name("measures-detail.json").read_text(encoding="utf-8"))
        m10 = doc.get("M10") or {}
        per = m10.get("per_run") or {}
        groups: dict[str, dict[str, int]] = {}
        for role in ("T1", "T2"):
            for g, v in (per.get(role) or {}).items():
                if isinstance(v, Mapping) and "calls" in v:
                    c = groups.setdefault(str(g), {"e_t": 0, "n_t": 0})
                    c["e_t"] += int(v.get("window_ended") or 0)
                    c["n_t"] += int(v.get("calls") or 0)
        return {
            "m8": {role: detail_m8(d, role) for role in ("T1", "T2")},
            "m10": groups,
            "m10_readable": bool(m10.get("readable")),
            "detail": d,  # the pair's two-run rows (window.two_runs: its two coverages are printed)
        }

    def h3_two_run(
        self,
        case_measures: Path,
        base_measures: Path,
        margins: Path,
        rules: Path,
        languages: Sequence[str],
    ) -> dict[str, dict[str, Any]] | None:
        """H3 in the window by ``figures.M9.coverage.two_run`` (window.h3_roles) from the two cases' detail files."""
        from xprompt import margins as MG

        dc = json.loads(
            Path(case_measures).with_name("measures-detail.json").read_text(encoding="utf-8")
        )
        db = json.loads(
            Path(base_measures).with_name("measures-detail.json").read_text(encoding="utf-8")
        )
        mg = json.loads(Path(margins).read_text(encoding="utf-8"))
        return two_run_h3(MG.load_rules(rules), dc, db, mg, languages)

    def margins(self, measures: Path, rules: Path, out: Path) -> Path:
        from xprompt import margins as MG

        rc = MG.main(
            [
                "--measures",
                str(measures),
                "--rules",
                str(rules),
                "--out",
                str(out),
                "--not-a-reading",
            ]
        )
        if rc != 0:
            raise C3C4Refused(f"margins refused (rc {rc}) on {Path(measures).name}")
        return Path(out)

    def readings(
        self,
        *,
        measures: Path,
        margins: Path,
        rules: Path,
        bounds: Path | None = None,
        cell: Mapping[str, Any] | None = None,
        s0_material: bool = False,
        two_runs: bool = False,
        kgq: Mapping[str, Any] | None = None,
    ) -> VerdictRead:
        """The verdict's per-rule readings and its K-1 decision on (measures, S1-or-floor margins, bounds), with no
        run-level guard and no window (the harness's cases are NOT A READING by construction). ``cell`` (C3 on S0
        material only; rules kgq.c3_cell): G1 in its languages and X1 in its languages read on the ONE cell (every
        language pooled; X against the reference role T1 by two labels a document) instead of per language.
        ``two_runs`` (DESIGN-S6B B9 m5; window.two_runs): the measures hold TWO runs (a reference in both T roles and
        an X), so H3 is NOT READ ("two runs"), never through this path. ``kgq``: the window's kgq entry (null and
        ladder power) for G1's word (the RERUN, B9 m9)."""
        from xprompt import margins as MG
        from xprompt import verdict as V

        r = MG.load_rules(rules)
        m = json.loads(Path(measures).read_text(encoding="utf-8"))
        d = json.loads(Path(measures).with_name("measures-detail.json").read_text(encoding="utf-8"))
        mg = json.loads(Path(margins).read_text(encoding="utf-8"))
        harm, gain, _notes = V.legr_readings(r, m, d, mg, kgq)
        if two_runs:
            for key in [k for k in harm if k.startswith("H3|R|")]:
                harm[key] = dict(harm[key]) | {"state": V.NOT_READ, "why": TWO_RUNS_WHY}
        cw = None
        if cell is not None:
            ref_role = str(cell.get("ref_role") or "T2")
            cw = cell_word(
                r, pooled_rows(detail_m8(d, "X")), pooled_rows(detail_m8(d, ref_role)), cell
            )
            for lang in V.rule_languages(r, "G1"):
                gain.setdefault("G1", {})[lang] = cw["g1"]
            for lang in V.rule_languages(r, "X1"):
                gain.setdefault("X1", {})[lang] = cw["x1"]
        if s0_material:  # D-1390 (review M2): H2 is NOT READ on S0 material, never blocking; D-1411 item 5: H1 is
            # NOT APPLICABLE there (no raw layer), and so is N4b (X's missing derive layer is the material's, by design)
            for key in [k for k in harm if k.startswith("H2|R|")]:
                harm[key] = dict(harm[key]) | {"state": V.NOT_READ, "why": S0_H2_WHY}
            for key in [k for k in harm if k.startswith("H1|R|")]:
                harm[key] = dict(harm[key]) | {"state": V.NOT_READ, "why": NO_RAW_WHY}
        harm.update(V.legs_readings(r, None))
        if bounds is not None:
            harm.update(V.h4_readings(r, json.loads(Path(bounds).read_text(encoding="utf-8"))))
        n4b = (
            [] if s0_material or (((m.get("runs") or {}).get("X") or {}).get("derived")) else ["R"]
        )
        docs = m.get("documents") or {}
        n10 = (
            None  # N10 by the verdict's own binomial (``n10_reading``), as ``verdict s2`` builds it
        )
        if "x_only_raised" in docs:
            n10 = V.n10_reading(r, int(docs["x_only_raised"]), int(docs.get("t_only_raised") or 0))
        dec = V.decide_s2(r, harm, gain, {}, {}, n4b, n10)
        words = harm_words(harm)
        for rid, per in gain.items():
            for lang, w in per.items():
                words[(rid, lang)] = str(w)
        raw = {"word": dec["word"], "step": dec["step"], "firing": dec["firing"], "n4b": n4b}
        if cw is not None:
            raw["g1_cell"] = {k: v for k, v in cw.items() if k != "exchange"} | {
                "d": cw["exchange"].get("d")
            }
        return VerdictRead(
            stage=dec["word"], card=V.card_word(r, "S2", dec["word"]), words=words, raw=raw
        )

    def two_runs(
        self, *, measures: Path, margins: Path, rules: Path, cell: Mapping[str, Any]
    ) -> VerdictRead:
        """A TWO-RUN pair (rules window.two_runs) scored as T1, T2 with no X: :func:`two_run_read` on its detail."""
        from xprompt import margins as MG

        d = json.loads(Path(measures).with_name("measures-detail.json").read_text(encoding="utf-8"))
        mg = json.loads(Path(margins).read_text(encoding="utf-8"))
        return two_run_read(MG.load_rules(rules), d, mg, cell)

    def bounds(
        self,
        *,
        t_dir: Path,
        x_dir: Path,
        cache: Path,
        rules: Path,
        out: Path,
        t_reps: Sequence[int] | None = None,
        x_reps: Sequence[int] | None = None,
        mask: tuple[float, int] | None = None,
    ) -> Path:
        from xprompt import legs_bounds as LB
        from xprompt import margins as MG

        r = MG.load_rules(rules)
        out_doc = LB.build(
            r,
            Path(t_dir).resolve(),
            Path(x_dir).resolve(),
            Path(cache).resolve(),
            not_a_reading=True,
            mask_share=mask[0] if mask else None,
            mask_seed=mask[1] if mask else None,
            t_reps=t_reps,
            x_reps=x_reps,
        )
        out_doc |= {"schema": LB.BOUNDS_SCHEMA, "rules_sha256": MG.rules_sha256(rules)}
        MG.write_json(Path(out), out_doc)
        return Path(out)

    def c1(self, pairs_dir: Path, out: Path) -> dict[str, Any]:
        from xprompt import legr_score as LS

        rc = LS.cli(["c1", "--pairs", str(pairs_dir), "--out", str(out), "--not-a-reading"])
        if rc not in (0, 3) or not Path(out).is_file():
            raise C3C4Refused(f"legr_score c1 refused (rc {rc})")
        return json.loads(Path(out).read_text(encoding="utf-8"))

    def attribution(self, runs: Sequence[Path], frames: Path, out: Path) -> dict[str, Any]:
        from xprompt import legr_score as LS

        argv = ["attribution", "--runs", *[str(r) for r in runs], "--manifest", str(frames)]
        rc = LS.cli([*argv, "--out", str(out), "--not-a-reading"])
        if rc != 0 or not Path(out).is_file():
            raise C3C4Refused(f"legr_score attribution refused (rc {rc})")
        return json.loads(Path(out).read_text(encoding="utf-8"))


def harm_words(harm: Mapping[str, Mapping[str, Any]]) -> dict[tuple[str, str], str]:
    """(rule, language) -> state from the verdict's readings keyed ``rule|leg|lang[|group]``. Leg R's readings and
    H4 (Leg S's only rule with a language of its own) take the plain language; every other Leg S reading is filed
    under ``S:<language>`` so that it never shadows Leg R's (the window and X4 read Leg R). H2: the group, and the
    ``pooled`` axis, which reads fired when any group fired."""
    words: dict[tuple[str, str], str] = {}
    for key, rec in sorted(harm.items()):
        parts = key.split("|")
        rule, leg, lang = parts[0], parts[1], parts[2]
        state = str(rec.get("state"))
        pre = "" if leg == "R" or rule == "H4" else f"{leg}:"
        if len(parts) > 3:
            words[(rule, pre + parts[3])] = state
            pk = (rule, pre + lang)
            if words.get(pk) != "fired":
                words[pk] = state
        else:
            words[(rule, pre + lang)] = state
    return words


# ================================================================================================== rules access


def load_rules(path: Path) -> dict[str, Any]:
    from xprompt import margins as MG

    return MG.load_rules(path)


def kb_pairs(rules: Mapping[str, Any], *, windowed_only: bool = True) -> list[dict[str, Any]]:
    """kb_map.pairs (K-8), WINDOWED ones by default."""
    try:
        pairs = rules["kb_map"]["pairs"]
    except (KeyError, TypeError) as exc:
        raise C3C4Refused("rules data: no kb_map.pairs (K-8)") from exc
    return [dict(p) for p in pairs if (p.get("windowed") or not windowed_only)]


def ladder(rules: Mapping[str, Any], kb: str) -> list[float]:
    try:
        lad = rules["known_bads"][kb]["ladder"]
    except (KeyError, TypeError) as exc:
        raise C3C4Refused(f"rules data: known_bads.{kb}.ladder missing") from exc
    return [float(x) for x in lad]


def pair_kbs(pair: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(known-bad, role) of a pair: the primary first, then the 'also' ones (any language), sorted."""
    out = [(str(pair["primary"]), "primary")]
    also = sorted(
        {str(k) for kbs in (pair.get("also") or {}).values() for k in kbs} - {str(pair["primary"])}
    )
    out += [(k, "also") for k in also]
    return out


def pair_languages(pair: Mapping[str, Any]) -> list[str]:
    """The language axis of a pair: its languages; H2's ``pooled`` axis expands to its call groups when given."""
    langs = [str(x) for x in pair.get("languages") or []]
    if langs == ["pooled"] and pair.get("groups"):
        return ["pooled", *[str(g) for g in pair["groups"]]]
    return langs


def pair_claims(pair: Mapping[str, Any]) -> dict[str, float | None]:
    """The claimed level per language of a kb_map pair (CN-8, R-146-37): an H3 pair carries "claimed_by_language"
    {language: rung} over EXACTLY its languages (with claimed_fixed), never beside "claimed"; a pair holding both keys
    or neither REFUSES. CN-12 (DESIGN-S6B B9 m7): a value may be null (no rung certified) in a NON-blocking pair only;
    a null in a blocking pair REFUSES. Every other pair (and an H3 pair still in the one-level form) gives its
    "claimed" to each of its languages and call groups."""
    rule = str(pair.get("rule"))
    langs = pair_languages(pair)
    by = pair.get("claimed_by_language")
    one = pair.get("claimed")
    if rule == "H3" and (by is not None) == (one is not None):
        raise C3C4Refused(
            f"rules data: kb_map H3 pair {pair.get('languages')} holds "
            f"{'both claimed and claimed_by_language' if by is not None else 'neither claimed nor claimed_by_language'}"
            " (CN-8)"
        )
    if by is not None:
        if rule != "H3":
            raise C3C4Refused(
                f"rules data: claimed_by_language on a {rule} pair (CN-8: H3 pairs only)"
            )
        if not isinstance(by, Mapping) or sorted(map(str, by)) != sorted(langs):
            raise C3C4Refused(
                f"rules data: kb_map H3 claimed_by_language {sorted(map(str, by or {}))} is not over exactly the "
                f"pair's languages {sorted(langs)} (CN-8)"
            )
        nulls = sorted(str(lg) for lg, v in by.items() if v is None)
        if nulls and pair.get("blocking") is True:
            raise C3C4Refused(
                f"rules data: the BLOCKING kb_map H3 pair {sorted(langs)} certifies no rung for {nulls} (CN-12: a "
                "null is allowed in a non-blocking pair only)"
            )
        bad = sorted(
            str(lg)
            for lg, v in by.items()
            if v is not None and (isinstance(v, bool) or not isinstance(v, int | float))
        )
        if bad:
            raise C3C4Refused(
                f"rules data: kb_map H3 claimed_by_language {bad} is not a rung (CN-8)"
            )
        return {str(lg): None if v is None else float(v) for lg, v in by.items()}
    if one is None:
        raise C3C4Refused(f"rules data: kb_map {rule} pair has no claimed level")
    return {lg: float(one) for lg in langs}


# ================================================================================================== run material


def relabel(rd: SY.RunData, role: str, arm: str, tag: str) -> SY.RunData:
    """A copy of a run under another role / arm (the S0 halves' X-X pair; the window's T scored as X). Adapter
    ``synth:<tag>``: a relabelled run is NOT A READING."""
    out = rd.copy(f"{rd.run_id}~{tag}")
    out.run_json.update(
        run=role, arm=arm, adapter=f"synth:{tag}", of_record=False, not_a_reading=True
    )
    for kind in ("side", "derived", "calls", "raw"):
        for row in getattr(out, kind):
            if kind == "side" or "run" in row:
                row["run"] = role
            if kind == "side" or "arm" in row:
                row["arm"] = arm
            if kind == "side":
                row["adapter"] = f"synth:{tag}"
    return out


def as_x(rd: SY.RunData, tag: str) -> SY.RunData:
    return relabel(rd, "X", "X", tag)


def run_door(rd: SY.RunData, role: str, *, not_a_reading: bool) -> list[str]:
    """The window's input door: Leg R, arm T, the role given, never arm X, never Leg S; of record unless the flag."""
    out: list[str] = []
    legs = {str(r.get("leg")) for r in rd.side}
    arms = {str(r.get("arm")) for r in rd.side} | {str(rd.run_json.get("arm", "T"))}
    roles = {str(r.get("run")) for r in rd.side}
    if not rd.side:
        out.append(f"{rd.run_id}: no side rows")
    if legs != {"R"}:
        out.append(
            f"{rd.run_id}: leg {sorted(legs)} (the window reads Leg R only; H4 has no window entry, r2)"
        )
    if arms != {"T"}:
        out.append(
            f"{rd.run_id}: arm {sorted(arms)} (the window reads arm T only: an arm X input refuses)"
        )
    if roles != {role}:
        out.append(f"{rd.run_id}: role {sorted(roles)}, expected {role}")
    if not not_a_reading:
        adapters = {str(r.get("adapter")) for r in rd.side} | {
            str(rd.run_json.get("adapter", "live"))
        }
        if (
            adapters != {"live"}
            or rd.run_json.get("void")
            or rd.run_json.get("limit_units") is not None
        ):
            out.append(f"{rd.run_id}: not a live run of record (adapters {sorted(adapters)})")
    return out


class Workspace:
    """Where the harness writes its run directories and per-case reads (under a local-only directory)."""

    def __init__(self, root: Path) -> None:
        if not local_only(root):
            raise C3C4Refused(
                f"{root}: the work directory must be under a local-only directory (LANE.09)"
            )
        self.root = make_local(Path(root))
        self._n = 0

    def run(self, rd: SY.RunData) -> Path:
        d = self.root / "runs" / rd.run_id
        if d.exists():
            return d
        return SY.write_run(rd, d)

    def case(self, name: str) -> Path:
        d = self.root / "cases" / name
        d.mkdir(parents=True, exist_ok=True)
        return d


@dataclass
class ScoreOut:
    measures: Path
    verdict: VerdictRead


def same_content(a: SY.RunData, b: SY.RunData) -> bool:
    """Two runs whose side rows are equal once the run / arm / adapter labels are set aside (one run twice)."""

    def strip(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        return [{k: v for k, v in r.items() if k not in ("run", "arm", "adapter")} for r in rows]

    return strip(a.side) == strip(b.side)


def reference_pair(ref: SY.RunData) -> list[SY.RunData]:
    """THE REFERENCE: the OTHER T run as BOTH T roles (T1 and T2 relabelled copies), so that a known-bad built on one
    T run is scored against the other alone (K0 section 3; K-3: "scored against the other"; the coordinator's
    ruling on CI-1) while the verdict's code, which reads roles T1, T2 and X, runs unchanged: f(X) on the X rows
    (M9's X row = |U(X) & U(ref)| / |U(ref)|), compared with T-bar from the GIVEN margins.json (S1's, or the named
    floor's), never from these rows (``margins.side_reading``). The T-T pair itself must be two independent runs:
    the window and the floor refuse one run twice (K-9)."""
    return [
        relabel(ref, "T1", "T", f"ref-{ref.run_id}-T1"),
        relabel(ref, "T2", "T", f"ref-{ref.run_id}-T2"),
    ]


def score_case(
    ports: Ports,
    ws: Workspace,
    name: str,
    ref: SY.RunData,
    x: SY.RunData,
    frames: Path,
    margins: Path,
    rules: Path,
    *,
    bounds: Path | None = None,
    cell: Mapping[str, Any] | None = None,
    s0_material: bool = False,
) -> ScoreOut:
    """measures of (the reference, the OTHER T run, as T1 and T2; the case's X) -> the verdict's readings and K-1
    decision under the GIVEN margins (S1's for the window, the named floor's for X4: never re-computed from the
    case); ``cell``: G1 / X1 on the one cell (C3 on S0 material only). This is TWO-RUN material (one run in both T
    roles): H3 is never read here (DESIGN-S6B B9 m5: "two runs"); the window reads it by ``two_run_h3``."""
    dirs = [ws.run(rd) for rd in [*reference_pair(ref), x]]
    cdir = ws.case(name)
    m = ports.measures(dirs, frames, cdir / "measures.json")
    extra: dict[str, Any] = {"two_runs": True}
    if cell is not None:
        extra["cell"] = cell
    if s0_material:
        extra["s0_material"] = True
    v = ports.readings(measures=m, margins=margins, rules=rules, bounds=bounds, **extra)
    write_json(
        cdir / "readings.json",
        {
            "stage": v.stage,
            "card": v.card,
            "raw": v.raw,
            "words": {f"{r}|{lg}": w for (r, lg), w in sorted(v.words.items())},
        },
    )
    return ScoreOut(measures=m, verdict=v)


# ================================================================================================== the window


def direction_word(planted: int, fired: bool) -> str:
    if planted <= 0:
        return "not applicable"
    return "caught" if fired else "missed"


def kb_word(dirs: Sequence[tuple[int, bool]]) -> str:
    """ONE word of a known-bad at one level in one language from its directions' (planted, fired): caught = fired in
    EVERY direction with something planted in every direction (K-7: "caught" needs both); not applicable = planted 0
    in every direction (K-8 (b): never "blind"); otherwise blind."""
    if all(p <= 0 for p, _f in dirs):
        return "not applicable"
    if all(p > 0 and f for p, f in dirs):
        return "caught"
    return "blind"


def smallest_caught(levels: Mapping[float, str]) -> float | None:
    hits = sorted(lv for lv, w in levels.items() if w == "caught")
    return hits[0] if hits else None


# ================================================================================================== KG-Q, G1's window entry
#: the gain figure G1 and X1 read (rules G1.figure; DESIGN-G1)
KGQ_FIGURE = "M8.located_share"
#: two labels a document are enumerated exactly up to this many documents (rules kgq.null.assignments)
KGQ_ENUM_MAX = 24
KGQ_DRAWS = 100_000
KGQ_DRAW_SEED = 20261130
#: the rung in the seed string (rules kgq.ladder.seed_string "kgq:<language>:<s>:<k>"): two decimals, as written
KGQ_SEED_FORMAT = "kgq:{lang}:{s:.2f}:{k}"
#: the language slot of the seed string for the one-cell reading (rules kgq.c3_cell; never a reading)
KGQ_CELL = "cell"

#: the kgq texts this code implements, compared VERBATIM (review m6): a reworded text refuses until the code
#: follows (the KGQ_* constants above are these texts' numbers)
KGQ_PROSE: dict[tuple[str, ...], str] = {
    ("kgq", "pins", "seed_string_format"): (
        "kgq:<language>:<s with two decimals>:<k>, for example kgq:en:0.50:3; the one-cell reading writes "
        "cell in the language slot"
    ),
    ("kgq", "pins", "coin"): (
        "the integer of the sha256 hex digest of the UTF-8 bytes <seed string> U+001F <document id> "
        "U+001F coin, AND 1: 0 = T1 is the base run, 1 = T2"
    ),
    ("kgq", "pins", "ladder_draw"): (
        "ONE seeded draw a split over the language's POOLED open relations (the base runs' stored "
        "relations not located exactly once): the share s of them, chosen by rank of sha256 under the "
        "split's seed string, ties by key; a relation whose chunk holds no run of characters that occurs "
        "once stays as it is and is counted, never forced"
    ),
    ("kgq", "pins", "null_draws"): (
        "when D > 24: 100,000 draws, each random.Random(20261130).getrandbits(D) taken in sequence from "
        "ONE generator, plus the observed assignment"
    ),
    ("kgq", "pins", "c4_reuse"): (
        "a C4 replicate re-reads X's HOLDS / BELOW on its resampled documents and REUSES the observed "
        "pair's one-cell null and power (they are properties of the observed T pair, which is C3's "
        "KG0-live line and not a C4 world); so only a silent G1's word (NO GAIN against NO READING) is "
        "held fixed across replicates: a stated limit"
    ),
    ("kgq", "null", "assignments"): (
        "two labels a document: all 2^D when D <= 24, else 100,000 draws from seed 20261130 plus the "
        "observed one"
    ),
    ("kgq", "ladder", "seed_string"): ("kgq:<language>:<s>:<k>, k = 0..199"),
}


def kgq_pin_problems(rules: Mapping[str, Any]) -> list[str]:
    """Every kgq text of :data:`KGQ_PROSE` that the rules data states otherwise (or not at all)."""
    probs = []
    for path, want in KGQ_PROSE.items():
        cur: Any = rules
        for k in path:
            cur = cur.get(k) if isinstance(cur, Mapping) else None
        if cur != want:
            probs.append(".".join(path) + (": absent" if cur is None else ": reworded"))
    return probs


def kgq_coin(seed_string: str, doc: str) -> int:
    """The seeded coin of a document (rules kgq.ladder: "per document a seeded coin picks T1 or T2 as the base"):
    0 -> T1 is the base, 1 -> T2."""
    return int(hashlib.sha256(f"{seed_string}\x1f{doc}\x1fcoin".encode()).hexdigest(), 16) & 1


def detail_m8(
    detail: Mapping[str, Any], role: str, figure: str = KGQ_FIGURE
) -> dict[str, dict[str, list[float]]]:
    """{language: {document: [num, den]}} of one role from XB2-C's measures-detail.json. Reads XB2-C's written
    nesting ``by_language.<lang>.<figure>.clusters.<cluster>.<role>`` and the flat one XB2-D's ``detail_rows`` reads
    (``<figure>.<cluster>.<role>``): see E-STATUS CI-3."""
    out: dict[str, dict[str, list[float]]] = {}
    for lang, blk in sorted((detail.get("by_language") or {}).items()):
        rows = (blk or {}).get(figure)
        if not isinstance(rows, Mapping):
            continue
        if isinstance(rows.get("clusters"), Mapping):
            rows = rows["clusters"]
        for cl in sorted(rows):
            v = rows[cl].get(role) if isinstance(rows[cl], Mapping) else None
            if v is not None:
                out.setdefault(lang, {})[str(cl)] = [float(v[0]), float(v[1])]
    return out


def pooled_rows(rows: Mapping[str, Mapping[str, Sequence[float]]]) -> dict[str, list[float]]:
    """The one-cell rows (rules kgq.c3_cell): a document's rows summed over its chunk languages."""
    out: dict[str, list[float]] = {}
    for per in rows.values():
        for doc, (n, d) in per.items():
            r = out.setdefault(doc, [0.0, 0.0])
            r[0] += float(n)
            r[1] += float(d)
    return out


def kgq_null(
    r1: Mapping[str, Mapping[str, Sequence[float]]],
    r2: Mapping[str, Mapping[str, Sequence[float]]],
    *,
    level: float,
    languages: Sequence[str] | None = None,
) -> dict[str, Any]:
    """THE NULL of G1's window entry (rules kgq.null): Q = the sum over the languages of (f(T1) - f(T2)) squared, f a
    ratio of sums over the complete documents (a document in both runs); two labels a document (an assignment swaps
    a document's T1 and T2 rows in every language it has); all 2^D assignments when D <= 24, else 100,000 draws
    (``random.Random(20261130).getrandbits(D)``) plus the observed one; p = the share with Q* >= Q (the observed
    one included; a relative tolerance of 1e-12 for ties). A language with no relation in either run is left out;
    an assignment with a zero denominator on either side of a language is dropped and counted."""
    import numpy as np

    langs = [
        lg
        for lg in (languages or sorted(set(r1) | set(r2)))
        if sum(float(v[1]) for v in (r1.get(lg) or {}).values())
        + sum(float(v[1]) for v in (r2.get(lg) or {}).values())
        > 0
    ]
    docs = sorted(
        {d for lg in langs for d in (r1.get(lg) or {})}
        & {d for lg in langs for d in (r2.get(lg) or {})}
    )
    if not docs or not langs:
        return {
            "readable": False,
            "why": "no complete document with a relation",
            "p": None,
            "documents": len(docs),
        }
    D, L = len(docs), len(langs)
    a = np.zeros((D, L, 2))
    b = np.zeros((D, L, 2))
    for j, lg in enumerate(langs):
        for i, d in enumerate(docs):
            a[i, j] = (r1.get(lg) or {}).get(d) or (0, 0)
            b[i, j] = (r2.get(lg) or {}).get(d) or (0, 0)
    base = a.sum(axis=0)  # T1-side sums when nothing is swapped, (L, 2)
    tot = base + b.sum(axis=0)
    delta = (b - a).reshape(D, 2 * L)

    def q_of(z: Any) -> tuple[Any, Any]:
        s1 = base.reshape(1, 2 * L) + z @ delta
        n1, d1 = s1[:, 0::2], s1[:, 1::2]
        n2, d2 = tot[:, 0][None, :] - n1, tot[:, 1][None, :] - d1
        ok = (d1 > 0).all(axis=1) & (d2 > 0).all(axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            q = (((n1 / np.where(d1 > 0, d1, 1)) - (n2 / np.where(d2 > 0, d2, 1))) ** 2).sum(axis=1)
        return q, ok

    q_obs_arr, ok_obs = q_of(np.zeros((1, D)))
    if not bool(ok_obs[0]):
        return {
            "readable": False,
            "why": "the observed assignment has a zero denominator",
            "p": None,
            "documents": D,
        }
    q_obs = float(q_obs_arr[0])
    thr = q_obs * (1 - 1e-12) - 1e-15
    ge = valid = dropped = 0
    if D <= KGQ_ENUM_MAX:
        mode, total = "exact", 1 << D
        step = 1 << 16
        shifts = np.arange(D, dtype=np.int64)
        for st in range(0, total, step):
            idx = np.arange(st, min(st + step, total), dtype=np.int64)
            z = ((idx[:, None] >> shifts[None, :]) & 1).astype(np.float64)
            q, ok = q_of(z)
            valid += int(ok.sum())
            dropped += int((~ok).sum())
            ge += int((ok & (q >= thr)).sum())
    else:
        mode, total = "draws", KGQ_DRAWS + 1
        rng = random.Random(KGQ_DRAW_SEED)
        shifts = np.arange(D, dtype=object)
        draws = [rng.getrandbits(D) for _ in range(KGQ_DRAWS)]
        for st in range(0, KGQ_DRAWS, 1 << 14):
            chunk = np.array(draws[st : st + (1 << 14)], dtype=object)
            z = ((chunk[:, None] >> shifts[None, :]) & 1).astype(np.float64)
            q, ok = q_of(z)
            valid += int(ok.sum())
            dropped += int((~ok).sum())
            ge += int((ok & (q >= thr)).sum())
        valid += 1  # the observed one
        ge += 1
    p = ge / valid if valid else None
    return {
        "readable": p is not None,
        "statistic": "Q",
        "q": round(q_obs, 6),
        "p": None if p is None else round(p, 6),
        "level": level,
        "fires": None if p is None else p <= level,
        "documents": D,
        "languages": langs,
        "mode": mode,
        "assignments": total,
        "valid": valid,
        "dropped_zero_denominator": dropped,
    }


def kgq_split(
    c1: Mapping[str, Any],
    c2: Mapping[str, Any],
    language: str | None,
    share: float,
    k: int,
    docs: Sequence[str],
) -> tuple[dict[str, list[float]], dict[str, list[float]], int]:
    """ONE split of the KG-Q ladder (rules kgq.ladder): per document the coin picks the base run; ONE seeded draw of
    ``share`` over the base runs' relations NOT located exactly once (``synth.choose``, tag "kgq-pick", the pool in
    document order); X = the base's rows with the replaced quotes located, T = the other run's rows (the planted
    run read as X against the reference). ``language`` None: the one-cell reading (rows pooled per document)."""
    lang_slot = KGQ_CELL if language is None else language
    seed_string = KGQ_SEED_FORMAT.format(lang=lang_slot, s=share, k=k)
    cens = (c1, c2)

    def rows_of(cen: Mapping[str, Any]) -> dict[str, list[float]]:
        if language is None:
            return pooled_rows(cen["rows"])
        return {d: [float(v[0]), float(v[1])] for d, v in (cen["rows"].get(language) or {}).items()}

    rows = (rows_of(c1), rows_of(c2))
    base_of = {d: kgq_coin(seed_string, d) for d in docs}
    pool: list[tuple[str, str, bool]] = []
    for d in docs:
        cen = cens[base_of[d]]
        for lg in sorted(cen["open"]):
            if language is not None and lg != language:
                continue
            pool += [(d, key, ok) for key, ok in (cen["open"][lg].get(d) or [])]
    picked = set(SY.choose([key for _d, key, _o in pool], share, seed_string, "kgq-pick"))
    planted: dict[str, int] = {}
    for d, key, ok in pool:
        if ok and key in picked:
            planted[d] = planted.get(d, 0) + 1
    x_rows = {d: [rows[base_of[d]][d][0] + planted.get(d, 0), rows[base_of[d]][d][1]] for d in docs}
    t_rows = {d: list(rows[1 - base_of[d]][d]) for d in docs}
    return x_rows, t_rows, sum(planted.values())


def gain_holds_exchange(rules: Mapping[str, Any], ex: Mapping[str, Any]) -> bool:
    """rules exchange.holds: d > abs_min AND p <= alpha_one_sided (G1's figure)."""
    from xprompt import margins as MG

    if not ex.get("readable"):
        return False
    alpha = MG.number(rules, "exchange", "alpha_one_sided")
    abs_min = MG.number(rules, "figures", KGQ_FIGURE, "abs_min")
    return float(ex["d"]) > abs_min and float(ex["p_above"]) <= alpha


def kgq_ladder(
    rules: Mapping[str, Any],
    c1: Mapping[str, Any],
    c2: Mapping[str, Any],
    languages: Sequence[str | None],
    *,
    docs: Sequence[str] | None = None,
) -> dict[str, Any]:
    """THE LADDER KG-Q (rules kgq.ladder): per language (None = the one cell) and rung, ``splits`` seeded splits;
    POWER = the share of the splits whose planted run HOLDS by the exchange (``margins.exchange_two`` +
    ``margins.exchange``: two labels a document, 2^D exact); RESOLUTION = the smallest rung with power >= power_min."""
    from xprompt import margins as MG

    rungs = [float(x) for x in MG.get(rules, "kgq", "ladder", "rungs")]
    splits = int(MG.number(rules, "kgq", "ladder", "splits"))
    power_min = MG.number(rules, "kgq", "ladder", "power_min")
    out: dict[str, Any] = {
        "power": {},
        "holds": {},
        "planted": {},
        "resolution": {},
        "documents": {},
    }
    for language in languages:
        slot = KGQ_CELL if language is None else language
        if language is None:
            d1, d2 = set(pooled_rows(c1["rows"])), set(pooled_rows(c2["rows"]))
        else:
            d1, d2 = set(c1["rows"].get(language) or {}), set(c2["rows"].get(language) or {})
        ds = sorted((d1 & d2) if docs is None else (d1 & d2 & {str(x) for x in docs}))
        out["documents"][slot] = len(ds)
        out["power"][slot], out["holds"][slot], out["planted"][slot] = {}, {}, {}
        for s in rungs:
            n_hold = 0
            n_planted = 0
            for k in range(splits):
                x_rows, t_rows, n_pl = kgq_split(c1, c2, language, s, k, ds)
                n_planted += n_pl
                if ds and gain_holds_exchange(rules, MG.exchange(*MG.exchange_two(x_rows, t_rows))):
                    n_hold += 1
            key = f"{s:.2f}"
            out["holds"][slot][key] = n_hold
            out["power"][slot][key] = round(n_hold / splits, 6) if splits else None
            out["planted"][slot][key] = n_planted
        ok = [s for s in rungs if (out["power"][slot][f"{s:.2f}"] or 0) >= power_min]
        out["resolution"][slot] = min(ok) if ok else None
    return out | {
        "rungs": rungs,
        "splits": splits,
        "power_min": power_min,
        "seed_string": KGQ_SEED_FORMAT.replace("{s:.2f}", "{s, two decimals}"),
    }


def kgq_rows_door(
    cen: Mapping[str, Any], scorer: Mapping[str, Mapping[str, Sequence[float]]]
) -> list[str]:
    """KG-Q's census rows against the scorer's own M8.located_share rows of the same run (same documents, same
    [located, relations]): any difference refuses (the ladder must be scored as the scorer scores)."""
    probs: list[str] = []
    for lg in sorted(set(scorer) | set(cen["rows"])):
        a = {
            d: [float(x) for x in v]
            for d, v in (cen["rows"].get(lg) or {}).items()
            if d in (scorer.get(lg) or {})
        }
        b = {d: [float(x) for x in v] for d, v in (scorer.get(lg) or {}).items()}
        if a != b:
            probs.append(
                f"{lg}: {sum(1 for d in b if a.get(d) != b[d])} document rows differ from the scorer's"
            )
    return probs


def kgq_entry(
    rules: Mapping[str, Any],
    c1: Mapping[str, Any],
    c2: Mapping[str, Any],
    *,
    languages: Sequence[str],
    docs_by_language: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """window.json's ``kgq`` (what ``verdict s2`` reads: ``null.p`` and ``power.<lang>.<rung>``): the null over all
    four languages, its per-language two-sided p (printed, no act) and the ladder in G1's languages."""
    probs = kgq_pin_problems(rules)
    if probs:
        raise C3C4Refused(
            "rules kgq texts moved (the code follows them first): " + "; ".join(probs)
        )
    from xprompt import margins as MG

    level = MG.number(rules, "kgq", "null", "level")
    r1 = {lg: v for lg, v in c1["rows"].items()}
    r2 = {lg: v for lg, v in c2["rows"].items()}
    if docs_by_language is not None:
        r1 = {
            lg: {d: v for d, v in per.items() if d in set(docs_by_language.get(lg) or [])}
            for lg, per in r1.items()
        }
        r2 = {
            lg: {d: v for d, v in per.items() if d in set(docs_by_language.get(lg) or [])}
            for lg, per in r2.items()
        }
    null = kgq_null(r1, r2, level=level)
    null["per_language_p_two_sided"] = {
        lg: kgq_null(r1, r2, level=level, languages=[lg]).get("p")
        for lg in sorted(set(r1) | set(r2))
    }
    c1f, c2f = dict(c1) | {"rows": r1}, dict(c2) | {"rows": r2}
    lad = kgq_ladder(rules, c1f, c2f, list(languages))
    return {
        "null": null,
        "power": lad["power"],
        "holds": lad["holds"],
        "resolution": lad["resolution"],
        "planted": lad["planted"],
        "documents": lad["documents"],
        "rungs": lad["rungs"],
        "splits": lad["splits"],
        "power_min": lad["power_min"],
        "claimed_rung": MG.number(rules, "kgq", "claimed_rung"),
        "seed_string": lad["seed_string"],
        "coin": "sha256('<seed string>\\x1f<document>\\x1fcoin') & 1: 0 = T1 is the base, 1 = T2",
    }


def cell_word(
    rules: Mapping[str, Any],
    x_rows: Mapping[str, Sequence[float]],
    t_rows: Mapping[str, Sequence[float]],
    cell: Mapping[str, Any],
) -> dict[str, Any]:
    """G1's and X1's word on the one cell (rules kgq.c3_cell: S0's arm-T rows as ONE cell, pre-tag only, never a
    reading): X against its reference by two labels a document, then kgq.word_per_language in the order
    ``verdict.exchange_words`` applies it, with the cell's own null p and power at the claimed rung."""
    from xprompt import margins as MG

    alpha = MG.number(rules, "exchange", "alpha_one_sided")
    abs_min = MG.number(rules, "figures", KGQ_FIGURE, "abs_min")
    power_min = MG.number(rules, "kgq", "ladder", "power_min")
    ex = MG.exchange(*MG.exchange_two(x_rows, t_rows))
    null_fires = bool((cell.get("null") or {}).get("fires"))
    pw = cell.get("power_at_claimed")
    if not ex.get("readable"):
        g1, why = "UNREADABLE", ex.get("why")
    elif null_fires:
        g1, why = "BLIND", "the kgq null fires"
    elif float(ex["p_min_above"]) > alpha:
        g1, why = "BLIND", "blind by size"
    elif float(ex["d"]) > abs_min and float(ex["p_above"]) <= alpha:
        g1, why = "ABOVE", "holds"
    elif float(ex["d"]) < -abs_min and float(ex["p_below"]) <= alpha:
        g1, why = "BELOW", "the mirrored test"
    elif 1.0 - float(ex["f_t"]) <= abs_min:
        g1, why = "CEILING", "no headroom"
    elif pw is not None and float(pw) >= power_min:
        g1, why = "WITHIN", "silent, powered"
    else:
        g1, why = "BLIND", "silent and under-powered at the claimed rung (N6)"
    if not ex.get("readable"):
        x1 = "UNREADABLE"
    elif null_fires or float(ex["p_min_below"]) > alpha:
        x1 = "BLIND"
    elif float(ex["d"]) < -abs_min and float(ex["p_below"]) <= alpha:
        x1 = "BELOW"
    else:
        x1 = "WITHIN"
    return {
        "g1": g1,
        "x1": x1,
        "why": why,
        "exchange": ex,
        "null_fires": null_fires,
        "power_at_claimed": pw,
    }


def kgq_cell(
    rules: Mapping[str, Any], c1: Mapping[str, Any], c2: Mapping[str, Any]
) -> dict[str, Any]:
    """The one cell's figures (rules kgq.c3_cell, pre-tag, never a reading): the null over the four languages on
    the pair, and the KG-Q ladder with every language pooled; ``power_at_claimed`` feeds :func:`cell_word`."""
    probs = kgq_pin_problems(rules)
    if probs:
        raise C3C4Refused(
            "rules kgq texts moved (the code follows them first): " + "; ".join(probs)
        )
    from xprompt import margins as MG

    level = MG.number(rules, "kgq", "null", "level")
    null = kgq_null(c1["rows"], c2["rows"], level=level)
    lad = kgq_ladder(rules, c1, c2, [None])
    rung = MG.number(rules, "kgq", "claimed_rung")
    return {
        "null": null,
        "power": lad["power"][KGQ_CELL],
        "holds": lad["holds"][KGQ_CELL],
        "resolution": lad["resolution"][KGQ_CELL],
        "documents": lad["documents"][KGQ_CELL],
        "claimed_rung": rung,
        "power_at_claimed": lad["power"][KGQ_CELL].get(f"{rung:.2f}"),
        "splits": lad["splits"],
    }


def kgq_cell_line(cell: Mapping[str, Any]) -> str:
    n = cell.get("null") or {}
    pw = " ".join(f"{k}:{v}/{cell['splits']}" for k, v in sorted((cell.get("holds") or {}).items()))
    return (
        f"XP-C3 KG-Q ONE CELL (kgq.c3_cell, never a reading): documents {cell.get('documents')} null p {n.get('p')} "
        f"({n.get('mode')}, fires {n.get('fires')}) holds {pw} resolution {cell.get('resolution')}"
    )


def _ratio(rows: Mapping[str, Sequence[float]] | None) -> float | None:
    if not rows:
        return None
    den = sum(float(v[1]) for v in rows.values())
    return None if den <= 0 else sum(float(v[0]) for v in rows.values()) / den


def two_runs_h3_lines(
    rules: Mapping[str, Any], detail: Mapping[str, Any], margins_doc: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """Per H3 language, what two runs print instead of an H3 reading (rules window.two_runs): the pair's two coverages
    from the scorer's two-run rows (T1 = |U(T2) & U(T1)| / |U(T1)|, T2 the reverse) and the floor's T-bar, margin
    and blindness from ``margins_doc``."""
    from xprompt import margins as MG
    from xprompt import verdict as V

    fig = str(MG.get(rules, "rules", "H3", "figure"))
    t1, t2 = detail_m8(detail, "T1", figure=fig), detail_m8(detail, "T2", figure=fig)
    out: dict[str, dict[str, Any]] = {}
    for lg in V.rule_languages(rules, "H3"):
        blk = ((margins_doc.get("by_language") or {}).get(lg) or {}).get(fig) or {}
        c12, c21 = _ratio(t1.get(lg)), _ratio(t2.get(lg))
        out[lg] = {
            "word": TWO_RUNS_WORD,
            "coverage_T1": None if c12 is None else MG.rnd(c12),
            "coverage_T2": None if c21 is None else MG.rnd(c21),
            "documents": len(set(t1.get(lg) or {}) & set(t2.get(lg) or {})),
            "floor_f_tbar": blk.get("f_tbar"),
            "floor_margin": blk.get("margin"),
            "floor_blind_below": blk.get("blind_below"),
        }
    return out


def two_run_read(
    rules: Mapping[str, Any],
    detail: Mapping[str, Any],
    margins_doc: Mapping[str, Any],
    cell: Mapping[str, Any],
) -> VerdictRead:
    """KG0-live on TWO runs (rules window.two_runs; DESIGN-S6 section 4; D-1411 item 4): no run is ever a pair with
    itself, so the pair is scored as T1, T2 with NO X. H3 (and the report-only H3d) read ``not read (two runs)``,
    never clear and never fired; beside it the pair's two coverages (the scorer's two-run rows: T1 = |U(T2) & U(T1)|
    / |U(T1)|, T2 the reverse) and the floor (``margins_doc``: f_tbar, margin, blind_below) are printed. G1 and X1
    read by the two-label exchange (T1 as the candidate, T2 as the reference) and the pair's own kgq null
    (:func:`cell_word`). H1 and H2 are not applicable on S0 material (no raw layer; S0 calls untagged)."""
    from xprompt import verdict as V

    words: dict[tuple[str, str], str] = {}
    for rid in ("H3", "H3d"):
        for lg in V.rule_languages(rules, rid):
            words[(rid, lg)] = V.NOT_READ
    cov = two_runs_h3_lines(rules, detail, margins_doc)
    for rid in ("H1", "H2"):
        for lg in V.rule_languages(rules, rid):
            words[(rid, lg)] = V.NOT_READ
    cw = cell_word(
        rules, pooled_rows(detail_m8(detail, "T1")), pooled_rows(detail_m8(detail, "T2")), cell
    )
    for lg in V.rule_languages(rules, "G1"):
        words[("G1", lg)] = cw["g1"]
    for lg in V.rule_languages(rules, "X1"):
        words[("X1", lg)] = cw["x1"]
    raw = {
        "word": TWO_RUNS_WORD,
        "two_runs": cov,
        "null_fires": cw["null_fires"],
        "g1_cell": {k: v for k, v in cw.items() if k != "exchange"}
        | {"d": cw["exchange"].get("d")},
        "why": {"H3": TWO_RUNS_WHY, "H1": NO_RAW_WHY, "H2": S0_H2_WHY},
    }
    return VerdictRead(stage=f"NOT A STAGE ({TWO_RUNS_WHY})", card=None, words=words, raw=raw)


def two_run_h3(
    rules: Mapping[str, Any],
    detail_case: Mapping[str, Any],
    detail_base: Mapping[str, Any],
    margins_doc: Mapping[str, Any],
    languages: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """H3 of a window pair by ``figures.M9.coverage.two_run``: reference T (the other run), candidate C (a known-bad
    planted on one run); x = |U(C) & U(T)| / |U(T)| (the case's X rows: the reference sits in both T roles, so the
    X row is that ratio doubled per document), tt = |U(other, UNPLANTED) & U(T)| / |U(T)| (the X rows of the
    unplanted run scored against the same reference); H3 fires when tt - x > margin, the margin and its blindness
    from the GIVEN margins.json (S1's, or the named floor's)."""
    from xprompt import margins as MG

    fig = str(MG.get(rules, "rules", "H3", "figure"))
    xs, ts = detail_m8(detail_case, "X", figure=fig), detail_m8(detail_base, "X", figure=fig)
    out: dict[str, dict[str, Any]] = {}
    for lg in languages:
        blk = ((margins_doc.get("by_language") or {}).get(lg) or {}).get(fig) or {
            "unreadable": True
        }
        docs = sorted(set(xs.get(lg) or {}) & set(ts.get(lg) or {}))
        x = _ratio({d: xs[lg][d] for d in docs}) if docs else None
        tt = _ratio({d: ts[lg][d] for d in docs}) if docs else None
        rec: dict[str, Any] = {
            "x": None if x is None else MG.rnd(x),
            "tt": None if tt is None else MG.rnd(tt),
            "margin": blk.get("margin"),
            "documents": len(docs),
        }
        if blk.get("unreadable") or x is None or tt is None or blk.get("margin") is None:
            out[lg] = rec | {"state": "unreadable"}
        elif blk.get("blind_below"):
            out[lg] = rec | {"state": "blind"}
        else:
            out[lg] = rec | {
                "state": "fired" if tt - x > float(blk["margin"]) else "clear",
                "d": MG.rnd(tt - x),
            }
    return out


def h2_arithmetic(rules: Mapping[str, Any], e_t: int, n_t: int, claimed: float) -> dict[str, Any]:
    """H2's window entry (rules window.h2_arithmetic, D-1381; D-1387 n2): at the pooled T counts e_T, n_T and n_X =
    n_T / 2 (half up), the smallest e_X that fires rules.H2.test (``verdict.h2_reading``) is the rule's resolution
    (printed also as a share of n_X); SIGHTED (window word ``caught``) iff that smallest firing e_X is at or under
    ceil(claimed x n_X) calls (integer counts, exact decimal arithmetic: a plant at the claimed level would fire).
    Nothing is planted; kb_map.arithmetic_exemption: plants_zero, plants_zero_primary, caught, K1_not_caught and N5b
    never apply to this pair."""
    from fractions import Fraction

    from xprompt import verdict as V

    n_x = SY.requested_count(0.5, n_t)
    limit = math.ceil(Fraction(str(claimed)) * n_x)
    e_min = None
    for e in range(0, n_x + 1):
        if V.h2_reading(rules, e, n_x, e_t, n_t)["state"] == V.FIRED:
            e_min = e
            break
    share = None if e_min is None or n_x <= 0 else e_min / n_x
    sighted = e_min is not None and e_min <= limit
    return {
        "e_t": e_t,
        "n_t": n_t,
        "n_x": n_x,
        "e_x_min": e_min,
        "share": None if share is None else round(share, 6),
        "claimed": claimed,
        "limit_calls": limit,
        "sighted": sighted,
        "word": "caught" if sighted else "blind",
    }


def window_check(
    *,
    t1: Path,
    t2: Path,
    frames: Path,
    margins: Path,
    rules_path: Path,
    work: Path,
    ports: Ports | None = None,
    not_a_reading: bool = False,
) -> dict[str, Any]:
    """The window (3.4 WINDOW; K-1, K-7, K-8); returns window.json's document. Refuses (C3C4Refused) on a door.

    window.json carries the keys ``verdict s2`` reads (XB2-D's ``verdict.window_words``): ``schema``,
    ``margins_sha256``, ``runs`` {T1, T2: run id}, ``pairs`` [{rule, leg, language, word}] (H2: one entry a call
    group, language ``pooled``), ``known_good`` {fired: [rule ids]}; and, beside them, the detail per pair and
    known-bad (``pair_detail``) and per synthesized case (``cases``)."""
    from xprompt import margins as MG

    ports = ports or Ports()
    rules = load_rules(rules_path)
    if not not_a_reading and MG.unpinned(rules):
        raise C3C4Refused(
            f"rules data unpinned ({MG.unpinned(rules)}): of record the window refuses"
        )
    rd1, rd2 = SY.load_run(Path(t1)), SY.load_run(Path(t2))
    problems = run_door(rd1, "T1", not_a_reading=not_a_reading) + run_door(
        rd2, "T2", not_a_reading=not_a_reading
    )
    mg = json.loads(Path(margins).read_text(encoding="utf-8"))
    if mg.get("schema") != "xp-margins/1":
        problems.append(f"{Path(margins).name}: schema {mg.get('schema')!r}, not xp-margins/1")
    if not not_a_reading and not mg.get("of_record"):
        problems.append(f"{Path(margins).name}: margins not of record")
    # REVIEW-XB2F M1 (controller D-1422): a T run's derive layer. OF RECORD every document needs its derive row: a run
    # without one is a derive refusal (card 4.2 row 17), so the window REFUSES (no window.json: the verdict refuses,
    # N5a, NO READING); H1 is never "not applicable" there. Not a reading (S0 / pre-tag material) a run with NO derive
    # layer at all is material without a raw layer (H1 not applicable, window.no_raw_layer); a PARTIAL layer refuses
    for role, rd in (("T1", rd1), ("T2", rd2)):
        have = {str(d.get("unit_id")) for d in rd.derived}
        missing = sorted({str(r.get("unit_id")) for r in rd.side} - have)
        if missing and (not not_a_reading or rd.derived):
            problems.append(
                f"{role}: {len(missing)} document(s) without a derive row: a derive refusal (card 4.2 row 17; the "
                "stage cannot read PROCEED): the window refuses, H1 is never read 'not applicable' of record"
            )
    if problems:
        raise C3C4Refused("; ".join(problems))
    s1, s2 = _side_sha(Path(t1)), _side_sha(Path(t2))
    if (s1 is not None and s1 == s2) or same_content(rd1, rd2):
        # controller D-1385 (rules window.identical_runs; K-9): a zero-floor pair gives no claimed level; the window
        # is WRITTEN with the NO READING word (no pair row, no kgq), never a refusal with no output
        return {
            "schema": WINDOW_SCHEMA,
            "word": "NO READING",
            "reason": "identical_runs",
            "why": "T1 and T2 are one run twice (byte-identical side files or equal side rows): a zero-floor pair "
            "gives no claimed level (K-9; rules window.identical_runs; controller D-1385)",
            "of_record": not not_a_reading,
            "stamp": None if not not_a_reading else "NOT A READING",
            "rules_sha256": MG.rules_sha256(rules_path),
            "margins_sha256": sha256_file(margins),
            "runs": {"T1": rd1.run_id, "T2": rd2.run_id},
            "runs_side_sha256": {"T1": s1, "T2": s2},
            "frames_sha256": sha256_file(frames),
            "known_good": {"fired": [], "word": "NOT READ (identical_runs)"},
            "kgq": None,
            "pairs": [],
            "pair_detail": [],
            "cases": {},
            "decides": "nothing: verdict s2 applies K-1 (no pair row: every WINDOWED pair is uncovered)",
        }
    ws = Workspace(work)
    fr = SY.load_frames(Path(frames))
    pairs = kb_pairs(rules)
    all_langs = [str(x) for x in (rules.get("languages") or {}).get("all") or []]
    # S0 / pre-tag material only (REVIEW-XB2F M1): no raw / derive layer, H1 not applicable (KB8 refuses there)
    no_raw = not_a_reading and (not rd1.derived or not rd2.derived)
    cache: dict[tuple[str, float, str], dict[str, Any]] = {}

    def run_case(kb: str, level: float, direction: str) -> dict[str, Any]:
        key = (kb, level, direction)
        if key in cache:
            return cache[key]
        base, ref = (rd1, rd2) if direction == "T1>T2" else (rd2, rd1)
        damaged, plant = SY.synthesize(kb, base, level, SY.default_seed(rules, kb), frames=fr)
        damaged.run_id = f"{base.run_id}~{kb}@{level}"
        SY.mark_synth(damaged, kb, plant, as_x=True)
        name = f"{kb}@{level}~{direction.replace('>', '-')}"
        sc = score_case(
            ports, ws, name, ref, damaged, Path(frames), Path(margins), Path(rules_path)
        )
        verdict = sc.verdict
        h3 = ports.h3_two_run(
            sc.measures, base_case(direction), Path(margins), Path(rules_path), all_langs
        )
        if (
            h3 is not None
        ):  # figures.M9.coverage.two_run (window.h3_roles): replaces the pooled H3 reading
            words = dict(verdict.words)
            for lg, r in h3.items():
                words[("H3", lg)] = r["state"]
            verdict = VerdictRead(
                stage=verdict.stage, card=verdict.card, words=words, raw=verdict.raw
            )
        cache[key] = {
            "plant": plant,
            "verdict": verdict,
            "h3_two_run": h3,
            "measures_sha256": sha256_file(sc.measures),
        }
        return cache[key]

    base_cache: dict[str, Path] = {}

    def base_case(direction: str) -> Path:
        """The UNPLANTED base scored against the same reference (two_run's tt): T1 vs T2 alone, or T2 vs T1 alone."""
        if direction not in base_cache:
            base, ref = (rd1, rd2) if direction == "T1>T2" else (rd2, rd1)
            name = f"base~{direction.replace('>', '-')}"
            base_cache[direction] = score_case(
                ports,
                ws,
                name,
                ref,
                as_x(base, name),
                Path(frames),
                Path(margins),
                Path(rules_path),
            ).measures
        return base_cache[direction]

    # the known-good: T2 scored as if it were X, against T1 alone (3.4). window.K1_known_good / window.two_runs
    # (DESIGN-S6 section 4, D-1411): it reaches only the harm rules two runs can carry (H1 and H2 on real raw output);
    # its H3 line reads "not read (two runs)", never clear and never fired, with the pair's two coverages and the
    # floor printed; on material without a raw layer H1 and H2 are not applicable (window.no_raw_layer)
    kg = score_case(
        ports,
        ws,
        "KG-window",
        rd1,
        as_x(rd2, "KG-window"),
        Path(frames),
        Path(margins),
        Path(rules_path),
        s0_material=no_raw,
    )
    kg_fired = sorted(
        {r for r in HARM_RULES if r != "H3" and kg.verdict.fired_any(r)}
    )  # window.K1_known_good: harm rules two runs can carry
    known_good = {
        "fired": kg_fired,
        "word": "HARM" if kg_fired else "NO DIFFERENCE",
        "h3": TWO_RUNS_WORD,
        "not_applicable": ["H1", "H2"] if no_raw else [],
        "g1": "read by the kgq null (window.K1_known_good: its reach is the RULE, D-1374)",
        "stage": kg.verdict.stage,
    }
    entries: list[dict[str, Any]] = []
    detail = []
    # G1's window entry (DESIGN-G1, D-1374): the kgq null and the KG-Q ladder, by the scorer's own locator; the
    # census rows must equal the scorer's M8 rows of T1 and T2 (refused otherwise; skipped only by a fake port)
    c1, c2 = SY.kgq_census(rd1, fr), SY.kgq_census(rd2, fr)
    tt = ports.tt_counts([Path(t1), Path(t2)], Path(frames), ws.case("tt") / "measures.json")
    if tt.get("detail") is not None:
        mg_doc = json.loads(Path(margins).read_text(encoding="utf-8"))
        known_good["h3_two_runs"] = two_runs_h3_lines(rules, tt["detail"], mg_doc)
    scorer = tt.get("m8")
    docs_by_language = None
    rows_door = "not checked (the port gives no scorer rows: a harness fake)"
    if scorer is not None:
        probs = kgq_rows_door(c1, scorer["T1"]) + kgq_rows_door(c2, scorer["T2"])
        if probs:
            raise C3C4Refused(
                "KG-Q census rows differ from the scorer's M8.located_share rows: "
                + "; ".join(probs)
            )
        docs_by_language = {
            lg: sorted(set(scorer["T1"].get(lg) or {}) & set(scorer["T2"].get(lg) or {}))
            for lg in sorted(set(scorer["T1"]) | set(scorer["T2"]))
        }
        rows_door = (
            "equal to the scorer's M8.located_share rows of T1 and T2 (complete documents only)"
        )
    gain_pairs = [p for p in pairs if str(p["rule"]) in EXCHANGE_RULES]
    g1_langs = sorted(
        {str(lg) for p in gain_pairs if str(p["rule"]) == "G1" for lg in p.get("languages") or []}
    )
    kgq = (
        kgq_entry(rules, c1, c2, languages=g1_langs, docs_by_language=docs_by_language)
        if gain_pairs
        else None
    )
    if kgq is not None:
        kgq["rows_door"] = rows_door
    for pair in gain_pairs:
        rule = str(pair["rule"])
        langs = [str(x) for x in pair.get("languages") or []]
        detail.append(
            {
                "rule": rule,
                "leg": str(pair.get("leg") or "R"),
                "languages": langs,
                "windowed": bool(pair.get("windowed")),
                "blocking": bool(pair.get("blocking")),
                "primary": str(pair.get("primary")),
                "claimed": pair.get("claimed"),
                "read_by": "kgq",
                "word": {
                    lg: (
                        "null fires"
                        if (kgq or {}).get("null", {}).get("fires")
                        else (
                            f"power {kgq['power'].get(lg, {}).get(f'{float(pair["claimed"]):.2f}')}"
                            if rule == "G1" and kgq and pair.get("claimed") is not None
                            else "null only"
                        )
                    )
                    for lg in langs
                },
                "resolution": {lg: (kgq or {}).get("resolution", {}).get(lg) for lg in langs},
                "known_bads": [],
            }
        )
    for (
        pair
    ) in pairs:  # H2's window entry is ARITHMETIC (window.h2_arithmetic, D-1381): nothing planted
        if not str(pair.get("window_form") or "").startswith("arithmetic"):
            continue
        rule, leg = str(pair["rule"]), str(pair.get("leg") or "R")
        by_g = {str(g): float(v) for g, v in (pair.get("claimed_by_group") or {}).items()}
        recs = {}
        for g in [str(x) for x in pair.get("groups") or []]:
            c = (tt.get("m10") or {}).get(g)
            if c is None or not tt.get("m10_readable", True):
                recs[g] = {
                    "word": "blind",
                    "why": "M10 of the T-T pair unreadable or the group absent",
                }
            else:
                recs[g] = h2_arithmetic(
                    rules, int(c["e_t"]), int(c["n_t"]), by_g.get(g, float(pair["claimed"]))
                )
            entries.append(
                {
                    "rule": rule,
                    "leg": leg,
                    "language": "pooled",
                    "group": g,
                    "word": recs[g]["word"],
                }
            )
        detail.append(
            {
                "rule": rule,
                "leg": leg,
                "languages": ["pooled"],
                "windowed": bool(pair.get("windowed")),
                "blocking": bool(pair.get("blocking")),
                "primary": str(pair.get("primary")),
                "claimed": by_g,
                "read_by": "h2_arithmetic",
                "word": {g: r["word"] for g, r in recs.items()},
                "resolution": {g: r.get("share") for g, r in recs.items()},
                "groups": recs,
                "known_bads": [],
            }
        )
    for pair in pairs:
        if str(pair["rule"]) in EXCHANGE_RULES or str(pair.get("window_form") or "").startswith(
            "arithmetic"
        ):
            continue
        langs = pair_languages(pair)
        rule = str(pair["rule"])
        claims = pair_claims(
            pair
        )  # CN-8: one claimed level per language (H3), else the pair's one level
        leg = str(pair.get("leg") or "R")
        if (
            rule == "H1" and no_raw
        ):  # D-1411 item 5: no raw layer: H1 NOT APPLICABLE, as H2 is (nothing planted)
            for lg in [str(x) for x in pair.get("languages") or []]:
                entries.append({"rule": rule, "leg": leg, "language": lg, "word": "not applicable"})
            detail.append(
                {
                    "rule": rule,
                    "leg": leg,
                    "languages": langs,
                    "windowed": bool(pair.get("windowed")),
                    "blocking": bool(pair.get("blocking")),
                    "primary": str(pair.get("primary")),
                    "claimed": claims,
                    "read_by": "not_applicable",
                    "why": NO_RAW_WHY,
                    "word": {lg: "not applicable" for lg in langs},
                    "resolution": {lg: None for lg in langs},
                    "known_bads": [],
                }
            )
            continue
        kb_rows = []
        for kb, role in pair_kbs(pair):
            levels = ladder(rules, kb)
            if role == "primary":
                levels = sorted({*levels, *(v for v in claims.values() if v is not None)})
            per_level = []
            words_by_lang: dict[str, dict[float, str]] = {lg: {} for lg in langs}
            for lv in levels:
                lv_cells: dict[str, Any] = {}
                for lg in langs:
                    dirs = []
                    reqs = []
                    for d in ("T1>T2", "T2>T1"):
                        c = run_case(kb, lv, d)
                        pkey = None if lg == "pooled" or lg in (pair.get("groups") or []) else lg
                        if lg in (pair.get("groups") or []):
                            pkey = lg
                        dirs.append((c["plant"].planted(pkey), c["verdict"].fired(rule, lg)))
                        reqs.append(c["plant"].requested(pkey))
                    w = kb_word(dirs)
                    words_by_lang[lg][lv] = w
                    lv_cells[lg] = {
                        "requested": reqs,
                        "planted": [p for p, _f in dirs],
                        "directions": [direction_word(p, f) for p, f in dirs],
                        "word": w,
                    }
                per_level.append({"level": lv, "by_language": lv_cells})
            row: dict[str, Any] = {"kb": kb, "role": role, "levels": per_level}
            row["smallest_caught"] = {lg: smallest_caught(words_by_lang[lg]) for lg in langs}
            if role == "primary":
                row["claimed"] = claims
                row["at_claimed"] = {
                    lg: None if claims[lg] is None else words_by_lang[lg].get(claims[lg])
                    for lg in langs
                }
            kb_rows.append(row)
        prim = kb_rows[0]
        # kb_map.plants_zero_primary: a WINDOWED, BLOCKING pair whose PRIMARY plants 0 is BLIND; a pair that does
        # not block prints "nothing to plant"
        zero_word = "blind" if pair.get("blocking") else "nothing to plant"
        # CN-12 / DESIGN-S6B B9 m7: a language whose claim is null (no rung certified; a non-blocking pair only) has
        # no claimed level to plant at: its entry is "not applicable", its detail and lines "not read (no rung
        # certified)"; the ladder above still prints its resolution
        words = {
            lg: (
                "not applicable"
                if claims[lg] is None
                else zero_word
                if prim["at_claimed"][lg] == "not applicable"
                else prim["at_claimed"][lg]
            )
            for lg in langs
        }
        groups = [str(g) for g in pair.get("groups") or []]
        if (
            groups
        ):  # H2: one entry a call group, language pooled (verdict: blind in any group is blind)
            for g in groups:
                entries.append(
                    {"rule": rule, "leg": leg, "language": "pooled", "group": g, "word": words[g]}
                )
        else:
            for lg in [str(x) for x in pair.get("languages") or []]:
                entries.append({"rule": rule, "leg": leg, "language": lg, "word": words[lg]})
        detail.append(
            {
                "rule": rule,
                "leg": leg,
                "languages": langs,
                "windowed": bool(pair.get("windowed")),
                "blocking": bool(pair.get("blocking")),
                "primary": prim["kb"],
                "claimed": claims,
                "word": words,
                "no_rung_certified": sorted(lg for lg in langs if claims[lg] is None),
                "resolution": prim["smallest_caught"],
                "known_bads": kb_rows,
            }
        )
    of_record = not not_a_reading
    return {
        "schema": WINDOW_SCHEMA,
        "of_record": of_record,
        "stamp": None if of_record else "NOT A READING",
        "rules_sha256": MG.rules_sha256(rules_path),
        "margins_sha256": sha256_file(margins),
        "margins": {
            "measures_sha256": mg.get("measures_sha256"),
            "tt_rows_sha256": mg.get("tt_rows_sha256"),
        },
        "runs": {"T1": rd1.run_id, "T2": rd2.run_id},
        "runs_side_sha256": {"T1": _side_sha(Path(t1)), "T2": _side_sha(Path(t2))},
        "frames_sha256": sha256_file(frames),
        "known_good": known_good,
        "kgq": kgq,
        "pairs": entries,
        "pair_detail": detail,
        "cases": {
            f"{kb}@{lv}~{d}": {
                "plant": c["plant"].to_json(),
                "stage": c["verdict"].stage,
                "rule_words": {f"{r}|{lg}": w for (r, lg), w in sorted(c["verdict"].words.items())},
                "measures_sha256": c["measures_sha256"],
                "h3_two_run": c.get("h3_two_run"),
            }
            for (kb, lv, d), c in sorted(cache.items())
        },
        "decides": "nothing: verdict s2 applies K-1 (a WINDOWED, BLOCKING pair blind blocks PROCEED only)",
    }


def _side_sha(run_dir: Path) -> str | None:
    hits = sorted(Path(run_dir).glob("*.side.jsonl"))
    return sha256_file(hits[0]) if hits else None


def claim_of(pair_detail: Mapping[str, Any], lang: str) -> Any:
    """A pair detail's claimed level in one language (CN-8: a {language: rung} map, else the pair's one level)."""
    c = pair_detail.get("claimed")
    return c.get(lang) if isinstance(c, Mapping) else c


def window_lines(doc: Mapping[str, Any], *, s0_size: bool = False) -> list[str]:
    """The window's evidence lines. ``s0_size`` (c3c4 all on S0's own rows, kb_map.x4): H3's per-language lines carry
    "S0 size: not a claim" (H3's claims are set on the composites, DESIGN-S6B B5)."""
    if doc.get("word") == "NO READING":
        return [
            f"XP-WINDOW NO READING: reason {doc.get('reason')} (no pair row, no claimed level from this pair)"
        ]
    kgd = doc["known_good"]
    lines = [
        f"XP-WINDOW KNOWN-GOOD: {kgd['word']} fired={','.join(kgd['fired']) or '-'} H3 {kgd.get('h3', '-')}"
        + (
            f"; {', '.join(kgd['not_applicable'])} not applicable (no raw layer)"
            if kgd.get("not_applicable")
            else ""
        )
    ]
    for lg, r in sorted((kgd.get("h3_two_runs") or {}).items()):
        lines.append(
            f"XP-WINDOW KNOWN-GOOD H3 {lg}: {r['word']}: coverages {r['coverage_T1']} / {r['coverage_T2']} "
            f"floor T-bar {r['floor_f_tbar']} margin {r['floor_margin']} blind_below {r['floor_blind_below']}"
        )
    kq = doc.get("kgq")
    if kq:
        n = kq.get("null") or {}
        lines.append(
            f"XP-WINDOW KGQ NULL: p {n.get('p')} level {n.get('level')} fires {n.get('fires')} "
            f"documents {n.get('documents')} ({n.get('mode')})"
        )
        for lg in sorted(kq.get("power") or {}):
            hs = " ".join(f"{k}:{v}/{kq['splits']}" for k, v in sorted(kq["holds"][lg].items()))
            lines.append(
                f"XP-WINDOW KGQ LADDER {lg}: holds {hs} resolution {kq['resolution'].get(lg)} "
                f"claimed {kq.get('claimed_rung')}"
            )
    for p in doc["pair_detail"]:
        if p.get("read_by") == "h2_arithmetic":
            for g, r in sorted(p["groups"].items()):
                lines.append(
                    f"XP-WINDOW H2 {g} ARITHMETIC: e_T {r.get('e_t')} n_T {r.get('n_t')} n_X {r.get('n_x')} "
                    f"smallest e_X {r.get('e_x_min')} share {r.get('share')} claimed {r.get('claimed')} "
                    f"limit {r.get('limit_calls')} word={r['word']}"
                )
            continue
        if p.get("read_by") == "kgq":
            continue
        if p.get("read_by") == "not_applicable":
            for lg in sorted(p["word"]):
                lines.append(f"XP-WINDOW {p['rule']} {lg} word=not applicable ({p.get('why')})")
            continue
        for lg, w in sorted(p["word"].items()):
            planted = None
            cl = claim_of(p, lg)
            tail = "; S0 size: not a claim" if s0_size and p["rule"] == "H3" else ""
            if lg in (p.get("no_rung_certified") or []):
                lines.append(
                    f"XP-WINDOW {p['rule']} {lg} primary={p['primary']}: not read (no rung certified) "
                    f"resolution={p['resolution'].get(lg)} blocking={p['blocking']}{tail}"
                )
                continue
            for lv in p["known_bads"][0]["levels"]:
                if lv["level"] == cl:
                    planted = lv["by_language"].get(lg, {}).get("planted")
            lines.append(
                f"XP-WINDOW {p['rule']} {lg} primary={p['primary']}@{cl} planted={planted} word={w} "
                f"resolution={p['resolution'].get(lg)} blocking={p['blocking']}{tail}"
            )
    return lines


# ================================================================================================== C1 attribution

#: card 9 C1 ATTRIBUTION: the figure each floor-relative rule reads, attributed by document (legr_score attribution)
ATTR_RULES = ("G1", "X1", "H3", "H3d")
#: S0 material cannot attribute these (no raw layer; S0 run A's call rows carry no unit tag, S0-DIAG (1))
ATTR_NOT_ON_S0 = {
    "H1": "not attributable on S0: no raw layer (H1 reads the derive layer; window.no_raw_layer)",
    "H2": (
        "not attributable on S0: H2 is not read on S0 material (D-1390): no raw layer, and run A's call rows carry "
        "no unit tag"
    ),
}
#: legr_score._pass_split's key n = how many DISTINCT passes sighted a fact of the unit (capped at 3), never a pass id
ATTR_PASS_WORDS = {"0": "no pass named", "1": "one pass", "2": "two passes", "3": "three passes"}


def attribution_lines(
    rules: Mapping[str, Any],
    att: Mapping[str, Any],
    floor_margins: Mapping[str, Any],
    run_jsons: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """C1 ATTRIBUTION's per-rule lines (card section 9; controller D-1433), TEXT-FREE (counts, shares, words; no id),
    computed from ``legr_score attribution`` on the S0 pair (``att``) and the S0 floor's margins (the same pair):
      XP-C1 ATTR-RULE <rule> <language>  the rule's figure (rules.<rule>.figure), its T-T difference (attribution's
                                         ``diff``, else the floor's delta_t1_t2), the documents, the documents
                                         carrying half the difference, the largest document's share of the T-T
                                         difference (legr_score.decompose: its |part| over the sum of |parts|; for
                                         H3 of the disagreeing units);
                                         a figure with nothing to attribute, or absent, says so in words (no zero)
      XP-C1 ATTR-RULE H1 / H2            words: not attributable on S0
      XP-C1 ATTR-PASS <language>         units one run stores and the other not, by how many of the three passes
                                         sighted them (legr_score._pass_split's n, capped at 3)
      XP-C1 ATTR-CALLS <run> <class>     M10 per run and call class; a run whose classes read no call because its
                                         call rows carry no unit tag says so in words (S0-DIAG (1))
    No line carries the key "XP-C1 ATTRIBUTION" (the card lint matches keys by substring)."""
    from xprompt import margins as MG
    from xprompt import verdict as V

    bl = att.get("by_language") or {}
    mbl = floor_margins.get("by_language") or {}
    out: list[str] = []
    for rid in ATTR_RULES:
        fig = str(MG.get(rules, "rules", rid, "figure"))
        for lg in V.rule_languages(rules, rid):
            head = f"XP-C1 ATTR-RULE {rid} {lg}: figure {fig}"
            a = (bl.get(lg) or {}).get(fig)
            blk = (mbl.get(lg) or {}).get(fig) or {}
            if not isinstance(a, Mapping):
                out.append(
                    f"{head}: not attributed (the attribution output holds no such figure here)"
                )
                continue
            diff = a.get("diff") if a.get("diff") is not None else blk.get("delta_t1_t2")
            src = "" if a.get("diff") is not None else " (from the S0 floor's margins)"
            docs = a.get("clusters") if a.get("clusters") is not None else blk.get("n_clusters")
            units = (
                f"; T-T disagreeing units {a['disagreeing_units']}"
                if "disagreeing_units" in a
                else ""
            )
            diff_txt = (
                "not stated (no units on this figure)"
                if diff is None or not math.isfinite(float(diff))
                else f"{MG.rnd(float(diff))}{src}"
            )
            if a.get("largest_cluster_share") is None:
                out.append(
                    f"{head}: T-T difference {diff_txt}, documents {docs}{units}: no T-T disagreement on this "
                    "figure, nothing to attribute"
                )
                continue
            out.append(
                f"{head}: T-T difference {diff_txt}, documents {docs}, documents carrying half "
                f"{a.get('clusters_carrying_half')}, the largest document's share of the T-T difference "
                f"{MG.rnd(float(a['largest_cluster_share']))}{units}"
            )
    for rid, words in ATTR_NOT_ON_S0.items():
        for lg in V.rule_languages(rules, rid):
            out.append(f"XP-C1 ATTR-RULE {rid} {lg}: {words}")
    for lg in sorted(bl):
        bp = (bl.get(lg) or {}).get("M9.units_one_run_only_by_passes")
        if not isinstance(bp, Mapping):
            out.append(
                f"XP-C1 ATTR-PASS {lg}: not attributed (no pass split in the attribution output)"
            )
            continue
        parts = [
            f"{role} "
            + (
                ", ".join(
                    f"{ATTR_PASS_WORDS.get(str(k), f'{k} passes')} {v}"
                    for k, v in sorted((bp.get(role) or {}).items(), key=lambda kv: int(kv[0]))
                )
                or "none"
            )
            for role in ("T1", "T2")
        ]
        out.append(
            f"XP-C1 ATTR-PASS {lg}: units one run stores and the other does not, by how many of the three passes "
            "sighted them: " + "; ".join(parts)
        )
    m10 = att.get("M10") or {}
    for role in ("T1", "T2"):
        per = m10.get(role)
        if not isinstance(per, Mapping) or not per:
            out.append(
                f"XP-C1 ATTR-CALLS {role}: not attributed (no M10 rows in the attribution output)"
            )
            continue
        if not any(int((v or {}).get("calls") or 0) for v in per.values()):
            unt = (run_jsons.get(role) or {}).get("calls_untagged") or {}
            if unt.get("count"):
                out.append(
                    f"XP-C1 ATTR-CALLS {role}: not attributable on S0: the run's call rows carry no unit tag "
                    f"({unt.get('count')} of {unt.get('of')} calls untagged; S0-DIAG (1)), so no call class reads "
                    "a call"
                )
            else:
                out.append(
                    f"XP-C1 ATTR-CALLS {role}: no call of any class in the attribution output"
                )
            continue
        for cls, v in sorted(per.items()):
            v = v or {}
            out.append(
                f"XP-C1 ATTR-CALLS {role} {cls}: " + " ".join(f"{k} {v[k]}" for k in sorted(v))
            )
    return out


# ================================================================================================== the plan file


def load_plan(path: Path) -> dict[str, Any]:
    """The pre-tag harness's inputs (schema ``xp-c3c4-plan/1``; this module's own file, local-only paths):

    s0.T1 / s0.T2      S0 run A / run B arm T adapted (s0_adapter, roles T1 / T2): the side-layer floor (K-3)
    s0.XA / s0.XB      S0 run A / run B arm X adapted (role X): KG0-live X-X and the RERUN
    s0.frames          the S0 chunk frames (s0_adapter frames; xp-frames/1)
    p.run / p.cache    [P]: the r2 baseline predictions run dir and its verdict cache (KG0, KB1 / KB2 / KB7 on [P])
    p.masks            optional [[share, seed], ...]: legs_bounds' masked-cache known-good (m10), printed
    stub.late / stub.runaway   {T1, T2, X, frames}: XB2-B's stub runs in mode late / runaway (KB8, KB9)
    h2_n_t             {claims_top: n, relstep_top: n}: the frozen manifest's pooled T call counts per group, for
                       X4's H2 arithmetic at 0 to 6 pooled T events (kb_map.x4, x4_stop_h2)
    manifest           the frozen Leg R manifest (legr_dataset LEGR-MANIFEST.json, xp-legr/1): the composites' shape
                       (DESIGN-S6B B5 decision 1: pseudo-document j holds ceil(n_j / 4) slots)
    composite_slots    instead of a manifest, before one exists: {language: [slots, ...]}; every composite line it
                       gives carries "not a claim". C4's resamples and seeds come from the rules (composite, c4).
    pool               worker processes (at most 8, BG.19)
    """
    plan = json.loads(Path(path).read_text(encoding="utf-8"))
    if plan.get("schema") != PLAN_SCHEMA:
        raise C3C4Refused(f"{path}: schema {plan.get('schema')!r}, not {PLAN_SCHEMA}")
    for key in ("T1", "T2", "frames"):
        if not (plan.get("s0") or {}).get(key):
            raise C3C4Refused(f"{path}: s0.{key} missing (the side-layer floor, K-3)")
    if plan.get("manifest") and plan.get("composite_slots"):
        raise C3C4Refused(
            f"{path}: manifest and composite_slots both given (the composites take one shape)"
        )
    if int(plan.get("pool") or 1) > POOL_MAX:
        raise C3C4Refused(f"{path}: pool {plan.get('pool')} over {POOL_MAX} (BG.19)")
    return plan


# ================================================================================================== whole-rule cases


@dataclass
class Case:
    """One whole-rule C3 case: its Leg R material (a reference T run and an X, or the stub's own three runs), the
    margins of its named floor, its Leg S material (bounds) and what it must read."""

    name: str
    kb: str
    level: float | None
    expect: str  # "PROCEED" | "FAIL" | "rules" (a rule-level expectation only) | "print"
    target: str  # the rule it targets (or "-")
    material: str
    x: SY.RunData
    frames: Path
    margins: Path
    bounds: Path | None
    ref: SY.RunData | None = None  # the OTHER T run: the reference, as both T roles
    triple: list[SY.RunData] | None = None  # the stub's T1, T2, X (its own zero floor)
    plant: SY.Plant | None = None
    no_fire: tuple[str, ...] = ()  # rule-level known-goods: none of these may fire
    cell: dict[str, Any] | None = None  # G1 / X1 on the one cell (rules kgq.c3_cell; S0 material)
    s0: bool = (
        False  # S0 material in the Leg R half: H2 NOT READ (D-1390), H1 NOT APPLICABLE (D-1411)
    )
    pair: tuple[SY.RunData, SY.RunData] | None = (
        None  # two-run material (window.two_runs): T1, T2, no X
    )


def outcome(case: Case, v: VerdictRead) -> dict[str, Any]:
    """The case's reading against its expectation: ``ok`` and the CARD's word printed on its C3 line. A rule-level
    known-good (KG0, KG0-live) is judged by its rules alone (none of ``no_fire`` fires), whatever the stage word (S0
    material has no raw layer, so H1 cannot be read there and the stage cannot read PROCEED: N4b)."""
    stage = v.stage or "NO READING"
    card = "FAIL" if stage in STAGE_FAIL else ("NO READING" if stage == "NO READING" else "PASS")
    fired = {r: v.fired_any(r) for r in (*HARM_RULES, "G1", "X1") if v.fired_any(r)}
    printed = {r: v.fired_any(r) for r in REPORT_ONLY_RULES if v.fired_any(r)}
    target_words = {lg: str(w) for (r, lg), w in sorted(v.words.items()) if r == case.target}
    direction = FAIL_DIRECTION.get(case.target, FIRED_WORDS)
    target_hit = sorted(lg for lg, w in target_words.items() if w in direction)
    if case.expect == "PROCEED":
        ok = stage == "PROCEED"
    elif case.expect == "FAIL":
        # review M4 (D-1390): a known-bad fails C3 only BY ITS TARGET, read in its failing direction
        ok = stage in STAGE_FAIL and bool(target_hit)
    elif case.expect == "rules":
        # "G1 does not HOLD either way" (CARD section 8, KG0-live): BELOW is a hold too; X1 fires as BELOW
        # (REVIEW-XB2F m3): a rule-level known-good counts an X1 BELOW as it counts G1's
        for rid in ("G1", "X1"):
            if rid in case.no_fire:
                below = sorted(lg for (r, lg), w in v.words.items() if r == rid and w == "BELOW")
                if below:
                    fired[rid] = sorted({*fired.get(rid, []), *below})
        if case.pair is not None and v.raw.get("null_fires"):
            fired["kgq-null"] = ["cell"]  # window.two_runs: "no gain rule holds, null quiet"
        ok = not any(r in fired for r in case.no_fire)
        card = "PASS" if ok else "FAIL"
    else:
        ok = True
    return {
        "case": case.name,
        "kb": case.kb,
        "level": case.level,
        "material": case.material,
        "expect": case.expect,
        "target": case.target,
        "stage": stage,
        "card_word": card,
        "fired": fired,
        "target_fired": target_hit,
        "target_words": target_words,
        "report_only_fired": printed,
        "plant": case.plant.to_json() if case.plant else None,
        "ok": ok,
        **(
            {"two_runs": v.raw.get("two_runs"), "g1_cell": v.raw.get("g1_cell")}
            if case.pair is not None
            else {}
        ),
    }


def score_whole(ports: Ports, ws: Workspace, c: Case, rules_path: Path) -> ScoreOut:
    """One case through the scorer and the verdict's readings: the stub's own triple; a TWO-RUN pair (KG0-live:
    T1, T2, no X, never a run paired with itself); else (reference, X)."""
    if c.pair is not None:
        assert c.cell is not None
        cdir = ws.case(c.name)
        t1 = relabel(c.pair[0], "T1", "T", f"{c.name}-T1")
        t2 = relabel(c.pair[1], "T2", "T", f"{c.name}-T2")
        m = ports.measures([ws.run(t1), ws.run(t2)], c.frames, cdir / "measures.json")
        return ScoreOut(
            measures=m,
            verdict=ports.two_runs(measures=m, margins=c.margins, rules=rules_path, cell=c.cell),
        )
    if c.triple is not None:
        dirs = [ws.run(rd) for rd in c.triple]
        cdir = ws.case(c.name)
        m = ports.measures(dirs, c.frames, cdir / "measures.json")
        return ScoreOut(
            measures=m,
            verdict=ports.readings(
                measures=m, margins=c.margins, rules=rules_path, bounds=c.bounds
            ),
        )
    assert c.ref is not None
    return score_case(
        ports,
        ws,
        c.name,
        c.ref,
        c.x,
        c.frames,
        c.margins,
        rules_path,
        bounds=c.bounds,
        cell=c.cell,
        s0_material=c.s0,
    )


def c3_line(o: Mapping[str, Any]) -> str:
    planted = ""
    if o.get("plant"):
        planted = " planted=" + ",".join(
            f"{lg}:{c['planted']}/{c['requested']}"
            for lg, c in sorted(o["plant"]["by_language"].items())
        )
    lvl = "" if o["level"] is None else f"@{o['level']}"
    tail = "" if o["ok"] else "  EVAL.32 STOP: not the reading the card claims"
    if (
        o.get("two_runs") is not None
    ):  # window.two_runs: H3 not read; the pair's coverages and the floor printed
        cw = o.get("g1_cell") or {}
        h3 = " ".join(
            f"{lg}:cov {r.get('coverage_T1')}/{r.get('coverage_T2')} floor {r.get('floor_f_tbar')}"
            f" margin {r.get('floor_margin')}"
            for lg, r in sorted(o["two_runs"].items())
        )
        return (
            f"XP-C3 {o['kb']} [{o['material']}]: {o['card_word']} G1 {cw.get('g1')} X1 {cw.get('x1')} "
            f"(exchange d {cw.get('d')}; kgq null {'FIRES' if cw.get('null_fires') else 'quiet'}) "
            f"H3 {TWO_RUNS_WORD}: {h3 or '-'}; H1 / H2 not applicable (no raw layer){tail}"
        )
    comp = o.get("composite")
    if comp is not None:  # DESIGN-S6B B9 m8: "KB10@<claim> H3|<language>", H3 from the composites
        if comp.get("no_rung_certified"):
            return f"XP-C3 {o['case']} [{o['material']}]: {NO_RUNG_WORD} (printed; never blocks)"
        others = " ".join(f"{lg}:{v}" for lg, v in sorted((comp.get("others") or {}).items()))
        unlike = " ".join(f"{m} {v}" for m, v in sorted((comp.get("unlike") or {}).items()))
        nac = f" ({comp['not_a_claim']})" if comp.get("not_a_claim") else ""
        printed = "" if o["expect"] == "FAIL" else " (report cell: printed)"
        return (
            f"XP-C3 {o['case']} [{o['material']}]: {o['card_word']} stage={o['stage']} caught both ways in "
            f"{comp.get('share')} of the composites ({unlike} printed); other languages at this rung, not "
            f"counted: {others or '-'}; S0 size: not a claim: {comp.get('s0_size')}{printed}{nac}{tail}"
        )
    return (
        f"XP-C3 {o['kb']}{lvl} {o['target']} [{o['material']}]: {o['card_word']} stage={o['stage']} "
        f"target {o['target']} reads "
        f"{','.join(f'{lg}:{w}' for lg, w in sorted((o.get('target_words') or {}).items())) or 'not read'}"
        f"{' (report-only: printed)' if o['target'] in REPORT_ONLY_RULES else ''}{planted}{tail}"
    )


# ================================================================================================== the composite


#: DESIGN-S6B B5 decision 1: one S0 draw row is one request batch (4 chunks); pseudo-document j of a manifest document
#: of n_j chunks holds ceil(n_j / 4) slots. REVIEW-XB2F m14: no typed 4: the batch is the S0 rows' own chunk count
#: (``s0_batch_chunks``), cross-checked against the manifest's n_batches (production's batch_chunks_max)
#: DESIGN-S6B B6: an exchange cell of the manifest-size composites whose box exceeds a QUARTER of margins'
#: EXCHANGE_STATE_CAP (250,000,000 cells) is an EVAL.32 stop to XB2-D
COMPOSITE_BOX_STOP = 62_500_000
#: rules composite.seed_string "s6:<language>:<alike|unlike>:<k>, k = 0..199"
COMPOSITE_SEED_FORMAT = "s6:{lang}:{model}:{k}"
COMPOSITE_SEED_PIN = "s6:<language>:<alike|unlike>:<k>"
#: the S0 arm-T runs: run A (plan s0.T1) and run B (plan s0.T2); a slot's coin 0 makes run A its T1
S0_RUNS = ("A", "B")
S0_OTHER = {"A": "B", "B": "A"}
COMPOSITE_WAYS = ("T1", "T2")
NOT_A_CLAIM = "not a claim: an explicit slot list, no frozen manifest (DESIGN-S6B B5 decision 1)"
NO_RUNG_WORD = "not read (no rung certified)"
#: a word that names no reading (the RERUN's "absent" cells)
ABSENT_WORDS = ("BLIND", "UNREADABLE", "blind", "unreadable", "not read", "NOT READ", "NO READING")
#: per rule, further words that are not a reading: a silent X1 reads "not read: power not shown" (card 6.3;
#: REVIEW-XB2F m4), so an X1 WITHIN is absent in the RERUN, never sighted
ABSENT_BY_RULE: dict[str, tuple[str, ...]] = {"X1": ("WITHIN",)}


def _posint(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _number(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def composite_block(rules: Mapping[str, Any]) -> dict[str, Any]:
    """The rules' ``composite`` and ``c4`` blocks (CN-9 / CN-12; DESIGN-S6B B5, B9 m5), read and checked: every value
    the composite code uses, or a refusal naming the key. The prose keys (rows, slots_rule, draws, caught, claim,
    stop_rule, c4.h3_reading, c4.frames) are printed, never parsed."""
    comp, c4 = rules.get("composite"), rules.get("c4")
    if not isinstance(comp, Mapping) or not isinstance(c4, Mapping):
        raise C3C4Refused("rules data: no composite / c4 block (CN-9)")
    langs = [str(x) for x in (rules.get("languages") or {}).get("all") or []]

    def need(ok: bool, key: str, what: str) -> None:
        if not ok:
            raise C3C4Refused(f"rules data: {key} {what} (CN-9 / CN-12; DESIGN-S6B B5, B9 m5)")

    dbl = comp.get("documents_by_language")
    need(
        isinstance(dbl, Mapping)
        and sorted(map(str, dbl)) == sorted(langs)
        and all(_posint(v) for v in dbl.values()),
        "composite.documents_by_language",
        "is not a positive count over exactly languages.all",
    )
    need(comp.get("slots") == "manifest", "composite.slots", 'is not "manifest"')
    models = [str(m) for m in comp.get("models") or []]
    need(sorted(models) == ["alike", "unlike"], "composite.models", 'is not ["alike", "unlike"]')
    gov = str(comp.get("governing"))
    need(gov in models, "composite.governing", "is not one of the models")
    need(_posint(comp.get("resamples")), "composite.resamples", "is not a positive integer")
    need(
        str(comp.get("seed_string") or "").startswith(COMPOSITE_SEED_PIN),
        "composite.seed_string",
        f"does not start with {COMPOSITE_SEED_PIN}",
    )
    need(
        _posint(comp.get("plant_variants")), "composite.plant_variants", "is not a positive integer"
    )
    rungs = comp.get("rungs")
    need(
        isinstance(rungs, list)
        and bool(rungs)
        and all(_number(v) and 0 < float(v) <= 1 for v in rungs)
        and [float(v) for v in rungs] == sorted({float(v) for v in rungs}),
        "composite.rungs",
        "is not an ascending list of shares",
    )
    need(
        _number(comp.get("bar")) and 0 < float(comp["bar"]) <= 1, "composite.bar", "is not a share"
    )
    stop = comp.get("stop")
    need(
        isinstance(stop, Mapping) and all(str(k) in langs and _number(v) for k, v in stop.items()),
        "composite.stop",
        "is not {language: rung} over languages.all",
    )
    need(
        c4.get("resamples") == comp.get("resamples"),
        "c4.resamples",
        "differs from composite.resamples",
    )
    need(_number(c4.get("bar")) and 0 < float(c4["bar"]) <= 1, "c4.bar", "is not a share")
    need(
        str(c4.get("printed")) in models and str(c4.get("printed")) != gov,
        "c4.printed",
        "is not the other model",
    )
    need(c4.get("material") == f"composite/{gov}", "c4.material", f"is not composite/{gov}")
    return {
        "languages": langs,
        "documents_by_language": {str(k): int(v) for k, v in dbl.items()},
        "models": [gov] + [m for m in models if m != gov],
        "governing": gov,
        "printed": str(c4["printed"]),
        "resamples": int(comp["resamples"]),
        "plant_variants": int(comp["plant_variants"]),
        "rungs": [float(v) for v in rungs],
        "bar": float(comp["bar"]),
        "stop": {str(k): float(v) for k, v in stop.items()},
        "c4_bar": float(c4["bar"]),
        "h3_reading": c4.get("h3_reading"),
    }


def s0_batch_chunks(frames: Path) -> int:
    """The chunks of one S0 draw row (one request batch, DESIGN-S6B B5): every S0 document holds the same count, or
    the composite refuses (a slot would not be one batch)."""
    docs = json.loads(Path(frames).read_text(encoding="utf-8")).get("documents") or {}
    counts = {len(d.get("chunks") or []) for d in docs.values()}
    if len(counts) != 1 or min(counts) < 1:
        raise C3C4Refused(
            f"S0 frames: the draw rows hold {sorted(counts)} chunks, not one batch size (DESIGN-S6B B5 decision 1)"
        )
    return counts.pop()


def composite_slots(
    cb: Mapping[str, Any], plan: Mapping[str, Any], s0_batch: int
) -> tuple[dict[str, list[int]], str | None]:
    """Per language the slot count of each pseudo-document, and the reason the lines are NOT A CLAIM (None: the
    frozen manifest's shape). DESIGN-S6B B5 decision 1: plan ``manifest`` (legr_dataset's LEGR-MANIFEST.json, schema
    xp-legr/1): per language its documents in pick order, slots ceil(n_chunks / ``s0_batch``) (the S0 rows' chunks);
    the counts must equal composite.documents_by_language, and each document's n_batches (production's
    batch_chunks_max) must equal that slot count, or it refuses (REVIEW-XB2F m14: an S0 row would no longer be one
    request batch). Else plan ``composite_slots`` {language: [slots, ...]}: every line printed from it carries "not a
    claim"."""
    if plan.get("manifest"):
        man = json.loads(Path(plan["manifest"]).read_text(encoding="utf-8"))
        if man.get("schema") != "xp-legr/1":
            raise C3C4Refused(f"{plan['manifest']}: schema {man.get('schema')!r}, not xp-legr/1")
        docs = list(man.get("documents") or [])
        out: dict[str, list[int]] = {}
        for lg in cb["languages"]:
            mine = sorted(
                (e for e in docs if e.get("language") == lg), key=lambda e: int(e["pick_rank"])
            )
            if len(mine) != cb["documents_by_language"][lg]:
                raise C3C4Refused(
                    f"the manifest holds {len(mine)} {lg} documents; composite.documents_by_language says "
                    f"{cb['documents_by_language'][lg]} (rules composite.slots_rule)"
                )
            want = [math.ceil(int(e["n_chunks"]) / s0_batch) for e in mine]
            got = [e.get("n_batches") for e in mine]
            if got != want:
                raise C3C4Refused(
                    f"the manifest's {lg} n_batches {got} differ from ceil(n_chunks / {s0_batch}) {want} (the S0 rows' "
                    "batch): production's batch_chunks_max moved from S0's (REVIEW-XB2F m14)"
                )
            out[lg] = want
        return out, None
    explicit = plan.get("composite_slots")
    if isinstance(explicit, Mapping):
        out = {}
        for lg in cb["languages"]:
            v = explicit.get(lg)
            if not isinstance(v, list) or not v or not all(_posint(n) for n in v):
                raise C3C4Refused(f"plan composite_slots.{lg}: not a list of positive slot counts")
            out[lg] = [int(n) for n in v]
        return out, NOT_A_CLAIM
    raise C3C4Refused(
        "plan: neither manifest (the frozen Leg R manifest) nor composite_slots (DESIGN-S6B B5)"
    )


def composite_draw(seed_string: str, doc: int, slot: int, what: str, mod: int) -> int:
    """rules composite.draws: the integer of the sha256 hex digest of the UTF-8 bytes <seed string> U+001F
    <pseudo-document index> U+001F <slot index> U+001F <row|coin|variant>, modulo ``mod``."""
    h = hashlib.sha256(f"{seed_string}\x1f{doc}\x1f{slot}\x1f{what}".encode()).hexdigest()
    return int(h, 16) % mod


def composite_layout(
    lang: str, model: str, k: int, slots: Sequence[int], n_rows: int, variants: int
) -> list[list[tuple[int, int, int]]]:
    """One composite's slots: per pseudo-document a list of (S0 row index, coin, plant variant). alike: each slot
    draws its row; unlike: the row of slot 0 fills every slot. coin 0 = run A is the slot's T1."""
    seed = COMPOSITE_SEED_FORMAT.format(lang=lang, model=model, k=k)
    out = []
    for j, n in enumerate(slots):
        out.append(
            [
                (
                    composite_draw(seed, j, 0 if model == "unlike" else i, "row", n_rows),
                    composite_draw(seed, j, i, "coin", 2),
                    composite_draw(seed, j, i, "variant", variants),
                )
                for i in range(n)
            ]
        )
    return out


def slot_run(coin: int, way: str) -> str:
    """The S0 run (A or B) that plays ``way`` (T1 or T2) in a slot with this coin."""
    t1 = "A" if coin == 0 else "B"
    return t1 if way == "T1" else S0_OTHER[t1]


def composite_rows(
    ports: Ports,
    ws: Workspace,
    runs: Mapping[str, SY.RunData],
    frames: Path,
    rules: Mapping[str, Any],
    *,
    levels: Sequence[float],
    seeds: Sequence[str],
    kb3_level: float | None,
    xarm: Mapping[str, SY.RunData] | None = None,
) -> dict[str, Any]:
    """At S0 SIZE, the scorer's per-cluster rows that every composite sums (DESIGN-S6B B5 decision 2): legr_score runs
    on the REAL S0 rows only (each S0 draw row a cluster); synth plants on the real runs; no composite side file, no
    composite frames, no suffixed chunk ids. Each store is language -> cluster -> {"A": [num, den], "B": ...}:
      floor   M9 coverage of the T-T pair (run A as T1, run B as T2): [|U(A) & U(B)|, |U(run)|]
      tt      the unplanted run as X against the other run alone: [|U(run) & U(other)|, |U(other)|]
      x       per "KB10@<rung>:v<j>": KB10 at the rung with seed variant j on the run, as X against the other run
      kg1     KG1 on the run as X against the other run (H3's two-run rows of the known-better)
      m8      M8.located_share of each run (G1's figure); kgq_ok: the run's open relations KG-Q at 1.00 locates
      kb3     M8.located_share of KB3's quote half on the run at its G1 level
      xarm    M8.located_share of S0's arm-X run of the same run (the three-label box print, B6; optional)
    Doors: every cluster of a language's rows is in every store (the scorer dropped none), the census rows equal the
    scorer's M8 rows (KG-Q), and the scorer's identity tt[run] = floor[other run] holds."""
    from xprompt import margins as MG

    fig = str(MG.get(rules, "rules", "H3", "figure"))
    g1_fig = str(MG.get(rules, "rules", "G1", "figure"))
    fr = SY.load_frames(frames)
    fdoc = json.loads(Path(frames).read_text(encoding="utf-8"))
    by_lang: dict[str, list[str]] = {}
    for cl, d in sorted(fdoc["documents"].items()):
        by_lang.setdefault(str(d.get("language")), []).append(str(cl))
    out: dict[str, Any] = {
        "languages": by_lang,
        "floor": {},
        "m8": {},
        "tt": {},
        "x": {},
        "kg1": {},
        "kgq_ok": {},
        "kb3": {},
        "xarm": {},
        "plants": {},
    }

    def score(name: str, ref: SY.RunData, x: SY.RunData) -> dict[str, Any]:
        m = ports.measures(
            [ws.run(relabel(ref, "T1", "T", f"{name}-ref")), ws.run(as_x(x, name))],
            frames,
            ws.case(name) / "measures.json",
        )
        return json.loads(Path(m).with_name("measures-detail.json").read_text(encoding="utf-8"))

    def put(
        store: dict[str, Any], detail: Mapping[str, Any], role: str, figure: str, run: str
    ) -> None:
        rows = detail_m8(detail, role, figure=figure)
        for lg, cls in by_lang.items():
            for cl in cls:
                v = (rows.get(lg) or {}).get(cl)
                if v is None:
                    raise C3C4Refused(
                        f"composite rows: the scorer holds no {figure} row of a {lg} S0 row (role {role}): a dropped "
                        "cluster cannot fill a slot"
                    )
                store.setdefault(lg, {}).setdefault(cl, {})[run] = [int(v[0]), int(v[1])]

    fm = ports.measures(
        [
            ws.run(relabel(runs["A"], "T1", "T", "cmp-A")),
            ws.run(relabel(runs["B"], "T2", "T", "cmp-B")),
        ],
        frames,
        ws.case("composite-floor") / "measures.json",
    )
    fd = json.loads(Path(fm).with_name("measures-detail.json").read_text(encoding="utf-8"))
    for run, role in (("A", "T1"), ("B", "T2")):
        put(out["floor"], fd, role, fig, run)
        put(out["m8"], fd, role, g1_fig, run)
    for run in S0_RUNS:
        ref = runs[S0_OTHER[run]]
        put(out["tt"], score(f"tt-{run}", ref, runs[run]), "X", fig, run)
        cen = SY.kgq_census(runs[run], fr)
        probs = kgq_rows_door(
            cen, {lg: {cl: v[run] for cl, v in per.items()} for lg, per in out["m8"].items()}
        )
        if probs:
            raise C3C4Refused(
                "composite rows: KG-Q census rows differ from the scorer's: " + "; ".join(probs)
            )
        for lg, cls in by_lang.items():
            for cl in cls:
                n_ok = sum(1 for _k, ok in ((cen["open"].get(lg) or {}).get(cl) or []) if ok)
                out["kgq_ok"].setdefault(lg, {}).setdefault(cl, {})[run] = n_ok
        kg1, _pl = SY.synthesize("KG1", runs[run], None, SY.default_seed(rules, "KG1"), frames=fr)
        put(out["kg1"], score(f"kg1-{run}", ref, kg1), "X", fig, run)
        if kb3_level is not None:
            kb3, _pl = SY.synthesize(
                "KB3", runs[run], kb3_level, SY.default_seed(rules, "KB3"), frames=fr, dropped=0.0
            )
            put(out["kb3"], score(f"kb3-{run}", ref, kb3), "X", g1_fig, run)
        if xarm:
            put(out["xarm"], score(f"xarm-{run}", runs[run], xarm[run]), "X", g1_fig, run)
        for s in levels:
            for j, seed in enumerate(seeds):
                key = f"KB10@{s:.2f}:v{j}"
                planted, pl = SY.synthesize("KB10", runs[run], s, seed, frames=fr)
                put(
                    out["x"].setdefault(key, {}),
                    score(f"kb10-{s:.2f}-v{j}-{run}", ref, planted),
                    "X",
                    fig,
                    run,
                )
                out["plants"].setdefault(key, {})[run] = {
                    lg: c["planted"] for lg, c in sorted(pl.to_json()["by_language"].items())
                }
    for lg, per in out["tt"].items():
        for cl, v in per.items():
            if v["A"] != out["floor"][lg][cl]["B"] or v["B"] != out["floor"][lg][cl]["A"]:
                raise C3C4Refused(
                    f"composite rows: the scorer's two-run rows of a {lg} S0 row break tt[run] = floor[other run]"
                )
    return out


def exchange_box(options: Sequence[Sequence[Sequence[int]]]) -> dict[str, Any]:
    """DESIGN-S6B B6's box of an exchange cell: (sum of numerator widths + 1) x (sum of denominator widths + 1) over
    the documents' options (margins.exchange_two / exchange_three), the X side's reachable sums."""
    w_n = sum(max(o[0] for o in d) - min(o[0] for o in d) for d in options) + 1
    w_d = sum(max(o[1] for o in d) - min(o[1] for o in d) for d in options) + 1
    return {"documents": len(options), "box": [w_n, w_d], "cells": w_n * w_d}


def g1_two_label_word(rules: Mapping[str, Any], ex: Mapping[str, Any]) -> str:
    """G1's word on a two-label exchange in the verdict's order (``verdict.exchange_words`` without the window's null
    and power, which composites do not carry): UNREADABLE, BLIND (blind by size above), ABOVE, BELOW, CEILING,
    WITHIN, decided on the exact counts (``verdict.exchange_tests``)."""
    from xprompt import margins as MG
    from xprompt import verdict as V

    if not ex.get("readable"):
        return "UNREADABLE"
    t = V.exchange_tests(
        ex,
        MG.number(rules, "exchange", "alpha_one_sided"),
        MG.number(rules, "figures", str(MG.get(rules, "rules", "G1", "figure")), "abs_min"),
    )
    if t["blind_above"]:
        return "BLIND"
    if t["holds"]:
        return "ABOVE"
    if t["below"]:
        return "BELOW"
    if t["ceiling"]:
        return "CEILING"
    return "WITHIN"


def composite_read(
    rules: Mapping[str, Any],
    rows: Mapping[str, Any],
    lang: str,
    model: str,
    k: int,
    slots: Sequence[int],
    *,
    levels: Sequence[float],
    variants: int,
    kb3_level: float | None,
    g1: bool,
    three: bool,
) -> dict[str, Any]:
    """ONE composite of one language (DESIGN-S6B B5): its pseudo-documents' rows are the SUMS of their slots' S0 rows;
    the floor pair's margin by ``margins.figure_margin``; KB10 at every level read by ``two_run_h3`` each way (P = T1,
    then P = T2, R the other) under that margin: caught = fired both ways; KG1's two-run H3 (no readable harm rule
    fires); for G1's languages KG-Q at 1.00 by the two-label exchange with kgq's coin (holds) and KB3's quote half by
    the same exchange (its word), each with its box and read time (B6)."""
    import time

    from xprompt import margins as MG

    fig = str(MG.get(rules, "rules", "H3", "figure"))
    cls = rows["languages"][lang]
    lay = composite_layout(lang, model, k, slots, len(cls), variants)
    pids = [f"s6-{lang}-{j:03d}" for j in range(len(lay))]

    def summed(fn: Any) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {}
        for pid, doc in zip(pids, lay, strict=True):
            n = d = 0
            for r, coin, v in doc:
                a, b = fn(cls[r], coin, v)
                n, d = n + a, d + b
            out[pid] = [n, d]
        return out

    floor, tt = rows["floor"][lang], rows["tt"][lang]
    t1 = summed(lambda cl, coin, v: floor[cl][slot_run(coin, "T1")])
    t2 = summed(lambda cl, coin, v: floor[cl][slot_run(coin, "T2")])
    blk = MG.figure_margin(rules, fig, t1, t2)
    mgd = {"by_language": {lang: {fig: blk}}}

    def h3(store: Any, way: str) -> dict[str, Any]:
        base = summed(lambda cl, coin, v: tt[cl][slot_run(coin, way)])
        cand = summed(lambda cl, coin, v: store(cl, v)[slot_run(coin, way)])
        dc = {"by_language": {lang: {fig: {p: {"X": cand[p]} for p in pids}}}}
        db = {"by_language": {lang: {fig: {p: {"X": base[p]} for p in pids}}}}
        return two_run_h3(rules, dc, db, mgd, [lang])[lang]

    caught: dict[str, bool] = {}
    d_by: dict[str, list[Any]] = {}
    for s in levels:
        xk = {v: rows["x"][f"KB10@{s:.2f}:v{v}"][lang] for v in range(variants)}
        sts = [h3(lambda cl, v, xk=xk: xk[v][cl], w) for w in COMPOSITE_WAYS]
        caught[f"{s:.2f}"] = all(st["state"] == "fired" for st in sts)
        d_by[f"{s:.2f}"] = [st.get("d") for st in sts]
    kg1 = rows["kg1"][lang]
    kg1_sts = [h3(lambda cl, v: kg1[cl], w) for w in COMPOSITE_WAYS]
    rec: dict[str, Any] = {
        "k": k,
        "documents": len(pids),
        "slots": sum(len(d) for d in lay),
        "margin": blk.get("margin"),
        "f_tbar": blk.get("f_tbar"),
        "blind": bool(blk.get("blind_below")),
        "unreadable": bool(blk.get("unreadable")),
        "caught": caught,
        "d": d_by,
        "kg1_h3": [st["state"] for st in kg1_sts],
    }
    m8 = rows["m8"][lang]
    boxes: dict[str, Any] = {}

    def two_label(seed_string: str, x_store: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        xr: dict[str, list[int]] = {}
        tr: dict[str, list[int]] = {}
        for pid, doc in zip(pids, lay, strict=True):
            bw = "T1" if kgq_coin(seed_string, pid) == 0 else "T2"
            ow = "T2" if bw == "T1" else "T1"
            xn = xd = tn = td = 0
            for r, coin, _v in doc:
                cl = cls[r]
                a, b = x_store(cl, slot_run(coin, bw))
                xn, xd = xn + a, xd + b
                c, d = m8[cl][slot_run(coin, ow)]
                tn, td = tn + c, td + d
            xr[pid], tr[pid] = [xn, xd], [tn, td]
        opts = MG.exchange_two(xr, tr)
        t0 = time.perf_counter()
        ex = MG.exchange(*opts)
        return ex, exchange_box(opts[0]) | {"seconds": round(time.perf_counter() - t0, 3)}

    if g1:
        ok = rows["kgq_ok"][lang]
        ex, boxes["kgq"] = two_label(
            KGQ_SEED_FORMAT.format(lang=lang, s=1.0, k=k),
            lambda cl, run: (m8[cl][run][0] + ok[cl][run], m8[cl][run][1]),
        )
        rec["kgq_holds"] = gain_holds_exchange(rules, ex)
        rec["kgq_d"] = ex.get("d")
        if kb3_level is not None:
            kb3 = rows["kb3"][lang]
            ex3, boxes["kb3"] = two_label(
                KGQ_SEED_FORMAT.format(lang=lang, s=kb3_level, k=k),
                lambda cl, run: tuple(kb3[cl][run]),
            )
            rec["kb3"] = g1_two_label_word(rules, ex3)
            rec["kb3_d"] = ex3.get("d")
    if three and rows.get("xarm") and lang in rows["xarm"]:
        xa = rows["xarm"][lang]
        tri: dict[str, dict[str, list[int]]] = {}
        for pid, doc in zip(pids, lay, strict=True):
            acc = {"T1": [0, 0], "T2": [0, 0], "X": [0, 0]}
            for r, coin, _v in doc:
                cl = cls[r]
                for role, row in (
                    ("T1", m8[cl][slot_run(coin, "T1")]),
                    ("T2", m8[cl][slot_run(coin, "T2")]),
                    ("X", xa[cl][slot_run(coin, "T1")]),
                ):
                    acc[role] = [acc[role][0] + row[0], acc[role][1] + row[1]]
            tri[pid] = acc
        opts3 = MG.exchange_three(tri)
        t0 = time.perf_counter()
        MG.exchange(*opts3)
        boxes["three"] = exchange_box(opts3[0]) | {"seconds": round(time.perf_counter() - t0, 3)}
    rec["boxes"] = boxes
    return rec


def _composite_task(args: tuple[Any, ...]) -> list[dict[str, Any]]:
    """A worker's share of the composites: one (language, model), every k."""
    rules, rows, lang, model, ks, slots, levels, variants, kb3_level, g1, three = args
    return [
        composite_read(
            rules,
            rows,
            lang,
            model,
            k,
            slots,
            levels=levels,
            variants=variants,
            kb3_level=kb3_level,
            g1=g1,
            three=three,
        )
        for k in ks
    ]


def run_composites(
    rules: Mapping[str, Any],
    rows: Mapping[str, Any],
    cb: Mapping[str, Any],
    slots: Mapping[str, Sequence[int]],
    *,
    levels: Sequence[float],
    kb3_level: float | None,
    pool: int,
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Every composite: language x model x k = 0 .. resamples - 1, one worker task per (language, model) in a process
    pool of at most ``pool`` (BG.19: run inside a MemoryMax scope). Returns lang -> model -> the reads in k order."""
    from xprompt import margins as MG

    g1 = set(MG.languages(rules, str(MG.get(rules, "rules", "G1", "languages"))))
    x1 = set(MG.languages(rules, str(MG.get(rules, "rules", "X1", "languages"))))
    tasks = []
    for lang in cb["languages"]:
        sub = {
            "languages": rows["languages"],
            "floor": {lang: rows["floor"][lang]},
            "tt": {lang: rows["tt"][lang]},
            "kg1": {lang: rows["kg1"][lang]},
            "m8": {lang: rows["m8"][lang]},
            "kgq_ok": {lang: rows["kgq_ok"][lang]},
            "kb3": {lang: rows["kb3"][lang]} if lang in (rows.get("kb3") or {}) else {},
            "xarm": {lang: rows["xarm"][lang]} if lang in (rows.get("xarm") or {}) else {},
            "x": {key: {lang: per[lang]} for key, per in rows["x"].items()},
        }
        for model in cb["models"]:
            tasks.append(
                (
                    dict(rules),
                    sub,
                    lang,
                    model,
                    list(range(cb["resamples"])),
                    list(slots[lang]),
                    list(levels),
                    cb["plant_variants"],
                    kb3_level,
                    lang in g1,
                    lang in g1 | x1,
                )
            )
    out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    if pool <= 1:
        results = [_composite_task(t) for t in tasks]
    else:
        with cf.ProcessPoolExecutor(max_workers=min(pool, POOL_MAX)) as ex:
            results = list(ex.map(_composite_task, tasks))
    for t, res in zip(tasks, results, strict=True):
        out.setdefault(t[2], {})[t[3]] = res
    return out


def composite_summary(
    rules: Mapping[str, Any],
    cb: Mapping[str, Any],
    reads: Mapping[str, Mapping[str, Sequence[Mapping[str, Any]]]],
    *,
    levels: Sequence[float],
    not_a_claim: str | None,
) -> dict[str, Any]:
    """X4's H3 claims and C4 on the composites (DESIGN-S6B B5, B9 m5, m7, m8; B6's box print).
    CLAIM per language: the smallest rung of composite.rungs caught in at least bar of the GOVERNING model's
    composites; the other model's shares printed. A claim coarser than composite.stop, or none where stop names the
    language: EVAL.32 STOP (exit 3); zh / fa without a rung: null, "not read (no rung certified)", never a stop (m7).
    C4 (m5), on the claims OF RECORD (the rules' claimed_by_language): P_SAME_KNOWN_WORSE = the smallest, over the
    of-record lines (KB10 in each BLOCKING H3 language by H3 two_run both ways; KB3-quotes by G1 reading BELOW under
    the two-label exchange with kgq's coin, in any of G1's languages, as C3 reads a target), of the share failing
    through its target; P_SAME_KNOWN_BETTER = the share where KB10 is caught at the claim in every blocking H3
    language, KG-Q at 1.00 HOLDS in every G1 language, and KG1's two-run H3 fires nowhere. Both COMPUTED; the bar on
    the governing model, the other printed."""
    from xprompt import margins as MG

    gov, bar = cb["governing"], cb["bar"]
    claims_of_record: dict[str, float | None] = {}
    blocking: list[str] = []
    for p in kb_pairs(rules, windowed_only=False):
        if str(p["rule"]) == "H3":
            claims_of_record |= pair_claims(p)
            if p.get("blocking"):
                blocking += [str(x) for x in p.get("languages") or []]
    g1_langs = list(MG.languages(rules, str(MG.get(rules, "rules", "G1", "languages"))))
    missing = sorted(
        {f"{v:.2f}" for v in claims_of_record.values() if v is not None}
        - {f"{s:.2f}" for s in levels}
    )
    if missing:
        raise C3C4Refused(
            f"composite: the claims of record {missing} are not among the levels read (C4 reads them)"
        )
    tag = f" ({not_a_claim})" if not_a_claim else ""
    out: dict[str, Any] = {
        "not_a_claim": not_a_claim,
        "governing": gov,
        "bar": bar,
        "rungs": cb["rungs"],
        "claims": {},
        "shares": {},
        "margins": {},
        "stops": [],
        "notes": [],
        "boxes": {},
    }
    for lang in cb["languages"]:
        out["shares"][lang] = {}
        out["margins"][lang] = {}
        for model in cb["models"]:
            rs = list(reads[lang][model])
            n = len(rs)
            out["shares"][lang][model] = {
                f"{s:.2f}": round(sum(1 for r in rs if r["caught"][f"{s:.2f}"]) / n, 6)
                for s in levels
            }
            ms = sorted(float(r["margin"]) for r in rs if r.get("margin") is not None)
            out["margins"][lang][model] = {
                "median": ms[len(ms) // 2] if ms else None,
                "blind": sum(1 for r in rs if r["blind"]),
                "unreadable": sum(1 for r in rs if r["unreadable"]),
                "documents": rs[0]["documents"] if rs else None,
                "slots": rs[0]["slots"] if rs else None,
            }
            for r in rs:
                for kind, b in (r.get("boxes") or {}).items():
                    cur = out["boxes"].setdefault(f"{lang}|{kind}", {"cells": 0, "seconds": 0.0})
                    if b["cells"] > cur["cells"]:
                        cur.update(documents=b["documents"], box=b["box"], cells=b["cells"])
                    cur["seconds"] = max(cur["seconds"], float(b["seconds"]))
        sh = out["shares"][lang][gov]
        ok = [s for s in cb["rungs"] if sh.get(f"{s:.2f}", 0.0) >= bar]
        claim = min(ok) if ok else None
        out["claims"][lang] = claim
        stop = cb["stop"].get(lang)
        problem = None
        if claim is None and (lang in cb["stop"] or lang in blocking):
            problem = (
                f"X4 H3 {lang}: no rung of {cb['rungs']} is caught in {bar} of the {gov} composites"
            )
        elif claim is not None and stop is not None and claim > stop:
            problem = f"X4 H3 {lang}: claim {claim} is coarser than composite.stop {stop}"
        if problem:
            text = f"{problem} (rules composite.stop_rule, kb_map.x4_stop; EVAL.32, to the design seat){tag}"
            (out["notes"] if not_a_claim else out["stops"]).append(text)
        if claim != claims_of_record.get(lang):
            out["notes"].append(
                f"X4 H3 {lang}: the composites give {claim if claim is not None else 'null'}, the rules hold "
                f"{claims_of_record.get(lang)}: the card author writes X4's rung (kb_map.h3_claims_status){tag}"
            )
    for key, b in sorted(out["boxes"].items()):
        if b["cells"] > COMPOSITE_BOX_STOP:
            text = (
                f"X4 exchange box {key}: {b['cells']} cells over a quarter of the guard ({COMPOSITE_BOX_STOP}): "
                f"EVAL.32 STOP to XB2-D (DESIGN-S6B B6){tag}"
            )
            (out["notes"] if not_a_claim else out["stops"]).append(text)
    # C4 (B9 m5) on the claims of record
    c4: dict[str, Any] = {
        "lines": {},
        "better": {},
        "worse": {},
        "of_record_claims": claims_of_record,
    }
    n_k = len(reads[cb["languages"][0]][gov])
    for model in cb["models"]:
        lines: dict[str, float] = {}
        for lang in blocking:
            cl = claims_of_record.get(lang)
            if cl is None:
                continue
            rs = reads[lang][model]
            lines[f"KB10@{cl} H3|{lang}"] = round(
                sum(1 for r in rs if r["caught"][f"{cl:.2f}"]) / len(rs), 6
            )
        if any("kb3" in r for lang in g1_langs for r in reads[lang][model]):
            kb3_fail = [
                any(reads[lang][model][k].get("kb3") == "BELOW" for lang in g1_langs)
                for k in range(n_k)
            ]
            lines["KB3-quotes G1"] = round(sum(kb3_fail) / n_k, 6)
            # reading 4b (REVIEW-XB2F): the line fails when G1 reads BELOW in en OR ru (the verdict's step 3;
            # blind-above is read before BELOW, ``g1_two_label_word``); the per-language shares print beside it
            c4.setdefault("kb3_by_language", {})[model] = {
                lang: round(sum(1 for r in reads[lang][model] if r.get("kb3") == "BELOW") / n_k, 6)
                for lang in g1_langs
            }
        better = 0
        for k in range(n_k):
            ok_k = all(
                reads[lang][model][k]["caught"][f"{claims_of_record[lang]:.2f}"]
                for lang in blocking
                if claims_of_record.get(lang) is not None
            )
            ok_k = ok_k and all(reads[lang][model][k].get("kgq_holds") is True for lang in g1_langs)
            ok_k = ok_k and not any(
                "fired" in reads[lang][model][k]["kg1_h3"] for lang in cb["languages"]
            )
            better += ok_k
        c4["lines"][model] = lines
        c4["better"][model] = round(better / n_k, 6)
        c4["worse"][model] = min(lines.values()) if lines else None
    out["c4"] = c4
    pb, pw = c4["better"][gov], c4["worse"][gov]
    if pb is None or pb < cb["c4_bar"]:
        text = (
            f"C4 P_SAME_KNOWN_BETTER {pb} under c4.bar {cb['c4_bar']} on the {gov} composites (kb_map.x4_stop; "
            f"EVAL.06 / EVAL.09){tag}"
        )
        (out["notes"] if not_a_claim else out["stops"]).append(text)
    if (
        pw is None or pw < cb["c4_bar"]
    ):  # REVIEW-XB2F m1: an X4 STOP (exit 3), as the known-better's is
        text = (
            f"C4 P_SAME_KNOWN_WORSE {pw} under c4.bar {cb['c4_bar']} on the {gov} composites (c4.known_worse; "
            f"EVAL.06 / EVAL.09){tag}"
        )
        (out["notes"] if not_a_claim else out["stops"]).append(text)
    return out


def composite_c3_stops(c3k: Sequence[Mapping[str, Any]], summary: Mapping[str, Any]) -> list[str]:
    """The C3 stops of the composite KB10 lines (reading 4a): an of-record line (en / ru) under bar reads NO READING
    (window.K1_not_caught's word), not the FAIL the card claims: EVAL.32."""
    tag = f" ({summary['not_a_claim']})" if summary.get("not_a_claim") else ""
    return [
        f"C3 {o['case']}: KB10 at the claim of record caught in {o['composite'].get('share')} of the "
        f"{summary['governing']} composites, under bar {summary['bar']}: NO READING, not FAIL (EVAL.32){tag}"
        for o in c3k
        if not o["ok"]
    ]


def composite_claim_lines(summary: Mapping[str, Any]) -> list[str]:
    """The per-language claim table for the card author (text-free: rungs and shares only)."""
    tag = f" ({summary['not_a_claim']})" if summary.get("not_a_claim") else ""
    gov = summary["governing"]
    lines = []
    for lang, claim in summary["claims"].items():
        sh = summary["shares"][lang]
        cells = " ".join(
            f"{m}[{' '.join(f'{s}:{v}' for s, v in sorted(sh[m].items()))}]"
            for m in sorted(sh, key=lambda m: m != gov)
        )
        mg = summary["margins"][lang][gov]
        lines.append(
            f"XP-X4 H3 CLAIM {lang}: {claim if claim is not None else NO_RUNG_WORD} "
            f"(bar {summary['bar']} on {gov}; {cells}; documents {mg['documents']} slots {mg['slots']} margin "
            f"median {mg['median']} blind {mg['blind']}){tag}"
        )
    for key, b in sorted((summary.get("boxes") or {}).items()):
        lines.append(
            f"XP-X4 EXCHANGE BOX {key}: documents {b.get('documents')} box {b.get('box')} cells {b['cells']} read "
            f"{b['seconds']} s at most (stop over {COMPOSITE_BOX_STOP}){tag}"
        )
    return lines


def composite_c3_lines(
    rules: Mapping[str, Any], summary: Mapping[str, Any], win: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    """C3's KB10 whole-rule lines (DESIGN-S6B B9 m8; kb_map.x4: the pre-tag whole-rule lines take H3 from the
    composites): one line a language "KB10@<its claim> H3|<language>", FAIL when KB10 at that rung is caught (H3 two_run
    both ways) in at least bar of the governing composites; the target is (H3, that language) ALONE, the other
    languages' shares at that rung printed and not counted; BLOCKING languages are of record (expect FAIL), the others
    print; a null claim prints "not read (no rung certified)". S0's own window word at that rung prints beside it,
    "S0 size: not a claim"."""
    gov, bar = summary["governing"], summary["bar"]
    out = []
    s0_words: dict[tuple[str, float], str] = {}
    for p in (win or {}).get("pair_detail") or []:
        if p.get("rule") == "H3" and p.get("known_bads"):
            for lv in p["known_bads"][0]["levels"]:
                for lg, c in (lv.get("by_language") or {}).items():
                    s0_words[(lg, float(lv["level"]))] = str(c.get("word"))
    for p in kb_pairs(rules, windowed_only=False):
        if str(p["rule"]) != "H3":
            continue
        for lang, claim in sorted(pair_claims(p).items()):
            expect = "FAIL" if p.get("blocking") else "print"
            if claim is None:
                out.append(
                    {
                        "case": f"KB10 H3|{lang}",
                        "kb": "KB10",
                        "level": None,
                        "material": f"composite/{gov}",
                        "expect": "print",
                        "target": "H3",
                        "stage": "NO READING",
                        "card_word": "NO READING",
                        "target_words": {lang: NO_RUNG_WORD},
                        "ok": True,
                        "composite": {"no_rung_certified": True},
                    }
                )
                continue
            share = summary["shares"][lang][gov].get(f"{claim:.2f}")
            fail = share is not None and share >= bar
            others = {
                lg: summary["shares"][lg][gov].get(f"{claim:.2f}")
                for lg in summary["shares"]
                if lg != lang
            }
            out.append(
                {
                    "case": f"KB10@{claim} H3|{lang}",
                    "kb": "KB10",
                    "level": claim,
                    "material": f"composite/{gov}",
                    "expect": expect,
                    "target": "H3",
                    "stage": "HARM" if fail else "NO READING",
                    "card_word": "FAIL" if fail else "NO READING",
                    "target_words": {lang: "caught" if fail else "not caught"},
                    "ok": fail or expect == "print",
                    "composite": {
                        "share": share,
                        "unlike": {
                            m: summary["shares"][lang][m].get(f"{claim:.2f}")
                            for m in summary["shares"][lang]
                            if m != gov
                        },
                        "others": others,
                        "s0_size": s0_words.get((lang, float(claim))),
                        "not_a_claim": summary.get("not_a_claim"),
                    },
                }
            )
    return out


# ================================================================================================== the RERUN


#: DESIGN-S6B B9 m9: the RERUN's expected words and its two limits, written into its output as the design states them
RERUN_EXPECTED = (
    "G1 en d +0.159 and +0.134, p 0.165 and 0.259: readable (p_min 0.004-0.008), SILENT twice; G1 ru d +0.019 and "
    "+0.032, p 0.218 and 0.198: readable (p_min 0.004-0.012), SILENT twice; X1 zh d +0.097 and +0.120: NOT BELOW twice "
    "(readable, p_min 0.001-0.003); X1 fa d +0.083 and +0.132: NOT BELOW twice (readable, p_min 0.003-0.006); H3 d "
    '-0.034 to +0.025 in every language: clear twice. So the same word in every cell: G1 "NO READING (silent, power '
    'under 0.95 at the claimed rung)" twice, X1 "not read: power not shown" twice, H3 clear twice (DESIGN-S6B B9 m9)'
)
RERUN_LIMITS = (
    "the rerun no longer exercises a change of T run (that variation is the kgq null's and the window's to read), "
    "and on six rows a language its G1 words are the same silent word, so it shows the stability of a silence, not "
    "of a gain (DESIGN-S6B B9 m9)"
)
#: B9 m9's words as the readings print them: G1 silent and under-powered = BLIND (N6), X1 silent = WITHIN, H3 clear
RERUN_EXPECTED_WORDS = {"G1": "BLIND", "X1": "WITHIN", "H3": "clear"}


def rerun_compare(
    a: VerdictRead,
    b: VerdictRead,
    rules: Sequence[str],
    expected: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The RERUN's comparison (card 9, DESIGN-S6 section 6): "same word" on every cell READABLE in both readings; a
    cell blind, unreadable or not read in either (a silent X1 included: card 6.3) is named ABSENT. ``sighted`` = the rules with a compared cell,
    ``blind`` = the rules with cells but none compared; ``unexpected`` = the cells whose two words are not B9 m9's."""
    keys = sorted(
        {k for k in (*a.words, *b.words) if k[0] in rules and not str(k[1]).startswith("S:")}
    )
    compared: list[tuple[str, str]] = []
    differ: list[str] = []
    absent: list[str] = []
    for r, lg in keys:
        wa, wb = a.words.get((r, lg)), b.words.get((r, lg))
        gone = (*ABSENT_WORDS, *ABSENT_BY_RULE.get(r, ()))
        if wa is None or wb is None or wa in gone or wb in gone:
            absent.append(f"{r}|{lg}:{wa}/{wb}")
            continue
        compared.append((r, lg))
        if wa != wb:
            differ.append(f"{r}|{lg}:{wa}/{wb}")
    sighted = sorted({r for r, _lg in compared})
    out: dict[str, Any] = {
        "compared": len(compared),
        "same": not differ,
        "differ": differ,
        "absent": absent,
        "sighted": sighted,
        "blind": sorted({r for r, _lg in keys} - set(sighted)),
        "rules": list(rules),
    }
    if expected is not None:
        out["unexpected"] = [
            f"{r}|{lg}:{a.words.get((r, lg))}/{b.words.get((r, lg))}"
            for r, lg in keys
            if r in expected and not (a.words.get((r, lg)) == expected[r] == b.words.get((r, lg)))
        ]
    return out


def rerun_recut(
    ports: Ports,
    ws: Workspace,
    t_runs: Mapping[str, SY.RunData],
    x_runs: Mapping[str, SY.RunData],
    frames: Path,
    margins: Path,
    rules_path: Path,
    kgq: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """THE RERUN, RE-CUT (card 9; DESIGN-S6 section 6; DESIGN-S6B B9 m9): X of S0 run A and X of S0 run B are each
    read against the SAME T pair (T1 = T run A, T2 = T run B, pooled, K-7: three labels for G1 and X1; H3 by the
    card's rows) under the S0 floor's margins and the S0 window's kgq entry (the null and the ladder power G1's word
    needs), so that the two readings differ by the X run only. S0 material: H1 and H2 not read (no raw layer)."""
    t1 = relabel(t_runs["A"], "T1", "T", "rr-T1")
    t2 = relabel(t_runs["B"], "T2", "T", "rr-T2")
    reads: dict[str, VerdictRead] = {}
    for tag in S0_RUNS:
        cdir = ws.case(f"RERUN-{tag}")
        m = ports.measures(
            [ws.run(t1), ws.run(t2), ws.run(as_x(x_runs[tag], f"RERUN-{tag}"))],
            frames,
            cdir / "measures.json",
        )
        v = ports.readings(measures=m, margins=margins, rules=rules_path, s0_material=True, kgq=kgq)
        write_json(
            cdir / "readings.json",
            {"stage": v.stage, "words": {f"{r}|{lg}": w for (r, lg), w in sorted(v.words.items())}},
        )
        reads[tag] = v
    out = rerun_compare(reads["A"], reads["B"], RERUN_RULES, RERUN_EXPECTED_WORDS)
    out["words"] = {
        tag: {f"{r}|{lg}": w for (r, lg), w in sorted(v.words.items()) if r in RERUN_RULES}
        for tag, v in reads.items()
    }
    out["expected"] = RERUN_EXPECTED
    out["limits"] = RERUN_LIMITS
    out["absent_rules"] = (
        "H1 and the unit verdicts: no raw layer in S0 material (NO READING by construction)"
    )
    return out


# ================================================================================================== determinism


def tree_digest(
    root: Path,
    names: Sequence[str] = (
        "measures.json",
        "margins.json",
        "verdict.json",
        "window.json",
        "legs-bounds.json",
        "readings.json",
    ),
) -> dict[str, str]:
    """relative path -> sha256 of every scoring output under ``root`` (the per-document detail included)."""
    out: dict[str, str] = {}
    for p in sorted(Path(root).rglob("*.json")):
        if p.name in names or p.name == "measures-detail.json":
            out[str(p.relative_to(root))] = sha256_file(p)
    return out


def compare_digests(a: Mapping[str, str], b: Mapping[str, str]) -> tuple[int, int]:
    keys = sorted(set(a) | set(b))
    return len(keys), sum(1 for k in keys if a.get(k) is not None and a.get(k) == b.get(k))


# ================================================================================================== all


def zero_floor_door(a: SY.RunData, b: SY.RunData) -> None:
    """K-9 (R2): the stub pair is a ZERO floor (the stub answers as a pure function of the request, so two stub runs
    are equal): no floor-relative rule takes its smallest claimed level from it. The side-layer floor of the pre-tag
    C3 (the S0 pair) refuses stub material and refuses one file against itself."""
    adapters = {str(r.get("adapter")) for rd in (a, b) for r in rd.side} | {
        str(rd.run_json.get("adapter")) for rd in (a, b)
    }
    if "stub" in adapters:
        raise C3C4Refused(
            "K-9: the stub pair is a zero floor; no floor-relative rule takes its claimed level from it"
        )

    def strip(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        return [{k: v for k, v in r.items() if k not in ("run", "arm", "adapter")} for r in rows]

    if strip(a.side) == strip(b.side):
        raise C3C4Refused("K-3: the floor is one run against itself (T1 = T2 = one file)")


#: the [P] known-bads of C3's S2 half: KB1 fails by H4 there; KB7 and KB2 print (their acting rule is Leg S at S3)
P_PRINT_KBS = ("KB7", "KB2")


def p_cases(rules: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """C3's [P] lines at S2: (KB1, H4, FAIL), then per printed known-bad the Leg S rule (L1 or L2) its
    ``known_bads.<kb>.targets`` names with a level (D-1448: KB2 by L2), "print"; a known-bad naming none has no line
    (KB7: H3d only)."""
    out = [("KB1", "H4", "FAIL")]
    for kb in P_PRINT_KBS:
        targets = ((rules.get("known_bads") or {}).get(kb) or {}).get("targets") or {}
        rule = next((r for r in ("L1", "L2") if _number(targets.get(r))), None)
        if rule is not None:
            out.append((kb, rule, "print"))
    return out


def plant_p_run(p_run: SY.RunData, kb: str, level: float, seed: str) -> tuple[SY.RunData, SY.Plant]:
    """A known-bad planted on [P]'s predictions as ITS OWN run: a new run id, adapter synth:<kb>, and a run.json that
    never carries the original's stamped predictions sha256 (legs_bounds refuses a stamp that is not the file's,
    always): ``synth.write_run`` stamps the PLANTED file's sha256; ``planted_from`` names the original run and its
    stamped sha, beside ``kb`` and ``level`` (smoke X3-X5-S0, D-1399)."""
    xp, pl = SY.synthesize(kb, p_run, level, seed, frames=None)
    xp.run_id = f"{p_run.run_id}~{kb}@{level}"
    SY.mark_synth(xp, kb, pl)
    orig_sha = xp.run_json.pop("predictions_sha256", None)
    xp.run_json.update(
        synthetic=True,
        kb=kb,
        level=level,
        planted_from={"run_id": p_run.run_id, "predictions_sha256": orig_sha},
    )
    return xp, pl


def build_cases(
    plan: Mapping[str, Any], rules: Mapping[str, Any], ports: Ports, ws: Workspace, rules_path: Path
) -> tuple[list[Case], dict[str, Any]]:
    """The whole-rule cases of CARD section 8 on the plan's named floors (K-3, K-9), and the floors' own files.
    Every Leg R known-bad is built ON KG1's output (so the same material without the damage reads PROCEED) and read
    against the OTHER member of the S0 pair (B) under the S0 pair's margins."""
    s0 = plan["s0"]
    frames = Path(s0["frames"])
    fr = SY.load_frames(frames)
    a_t, b_t = SY.load_run(Path(s0["T1"])), SY.load_run(Path(s0["T2"]))
    zero_floor_door(a_t, b_t)
    floors: dict[str, Any] = {}
    fdir = ws.case("floor-s0")
    m = ports.measures([ws.run(a_t), ws.run(b_t)], frames, fdir / "measures.json")
    mg_s0 = ports.margins(m, rules_path, fdir / "margins.json")
    floors["s0"] = {"measures": str(m), "margins": str(mg_s0)}
    # G1 / X1 on S0's arm-T rows as ONE cell (rules kgq.c3_cell; DESIGN-G1 section 5): the null over the four
    # languages and the KG-Q ladder with every language pooled; the S0 cases read G1 / X1 on that cell
    cell = kgq_cell(rules, SY.kgq_census(a_t, fr), SY.kgq_census(b_t, fr))
    floors["s0"]["kgq_cell"] = cell
    # Leg S halves on [P] (KG0: rep 0 as T, rep 1 as X); none when the plan has no [P]
    p = plan.get("p") or {}
    kg0_bounds: Path | None = None
    p_run: SY.RunData | None = None
    if p.get("run") and p.get("cache"):
        p_run = SY.load_run(Path(p["run"]))
        kg0_bounds = ports.bounds(
            t_dir=Path(p["run"]),
            x_dir=Path(p["run"]),
            cache=Path(p["cache"]),
            rules=rules_path,
            out=ws.case("KG0-P") / "legs-bounds.json",
            t_reps=[0],
            x_reps=[1],
        )
        for share, mseed in p.get("masks") or []:
            ports.bounds(
                t_dir=Path(p["run"]),
                x_dir=Path(p["run"]),
                cache=Path(p["cache"]),
                rules=rules_path,
                out=ws.case(f"KG0-P-mask-{share}") / "legs-bounds.json",
                t_reps=[0],
                x_reps=[1],
                mask=(float(share), int(mseed)),
            )
    cases: list[Case] = []
    kbs = rules.get("known_bads") or {}

    def target_level(kb: str, rule: str) -> float | None:
        v = ((kbs.get(kb) or {}).get("targets") or {}).get(rule)
        return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None

    # KG1 on S0 A (the base of every Leg R known-bad's whole-rule line), read against B
    kg1, kg1_plant = SY.synthesize("KG1", a_t, None, SY.default_seed(rules, "KG1"), frames=fr)
    # (no invented derive layer: on S0 material H1 is NOT APPLICABLE and N4b with it, D-1411 item 5)
    kg1.run_id = f"{a_t.run_id}~KG1"
    SY.mark_synth(kg1, "KG1", kg1_plant, as_x=True)
    if kg0_bounds is not None:
        cases.append(
            Case(
                "KG0-P",
                "KG0",
                None,
                "rules",
                "H4",
                "[P] rep 0 / 1",
                kg1,
                frames,
                mg_s0,
                kg0_bounds,
                ref=b_t,
                no_fire=("H4",),
                s0=True,
            )
        )
    cases.append(
        Case(
            "KG1",
            "KG1",
            None,
            "PROCEED",
            "G1",
            "S0 A synth",
            kg1,
            frames,
            mg_s0,
            kg0_bounds,
            ref=b_t,
            plant=kg1_plant,
            cell=cell,
            s0=True,
        )
    )
    # KG0-live: T-T and X-X on TWO runs (rules window.two_runs; DESIGN-S6 section 4; D-1411 item 4): each pair scored
    # as T1, T2 with no X (no run is a pair with itself); H3 "not read (two runs)" with the pair's two coverages and
    # the S0 floor printed; G1 / X1 by the two-label exchange and the PAIR's own kgq null: "no gain rule holds, null
    # quiet"; H1 / H2 not applicable on S0 material
    kg0_live = [("KG0-live-TT", "S0 A/B arm T", a_t, b_t, cell)]
    if s0.get("XA") and s0.get("XB"):
        xa, xb = SY.load_run(Path(s0["XA"])), SY.load_run(Path(s0["XB"]))
        xx_cell = kgq_cell(rules, SY.kgq_census(xa, fr), SY.kgq_census(xb, fr))
        floors["s0"]["kgq_cell_xx"] = xx_cell
        kg0_live.append(("KG0-live-XX", "S0 A/B arm X", xa, xb, xx_cell))
    for name, material, r1, r2, pair_cell in kg0_live:
        cases.append(
            Case(
                name,
                "KG0-live",
                None,
                "rules",
                "-",
                material,
                r1,
                frames,
                mg_s0,
                None,
                no_fire=("G1", "X1", "kgq-null"),
                cell=pair_cell,
                s0=True,
                pair=(r1, r2),
            )
        )

    def acting(rule: str) -> bool:
        """A rule in the verdict (G2 struck and H3d report-only since D-1381: ``enabled`` false): its known-bad's
        line is then PRINTED (a stated resolution limit), never a FAIL the card claims."""
        return ((rules.get("rules") or {}).get(rule) or {}).get("enabled") is not False

    # Leg R known-bads ON KG1's output at their claimed levels. H3's KB10 lines are NOT S0 cases: DESIGN-S6B B9 m8 /
    # m5 (kb_map.x4): the whole-rule line "KB10@<claim> H3|<language>" takes H3 from the run-size COMPOSITES, read
    # two_run both ways (``composite_c3_lines``); S0's own window lines print "S0 size: not a claim". KB1 for H3 is
    # "resolution only" (kb_map also). KB7 (H3d, report-only) prints.
    for kb, rule in (("KB7", "H3d"),):
        pair = next(
            (
                p
                for p in kb_pairs(rules, windowed_only=False)
                if str(p.get("primary")) == kb and str(p["rule"]) == rule
            ),
            None,
        )
        lv = (
            float(pair["claimed"])
            if pair is not None and pair.get("claimed") is not None
            else target_level(kb, rule)
        )
        if lv is None:
            continue
        x, pl = SY.synthesize(kb, kg1, lv, SY.default_seed(rules, kb), frames=fr)
        x.run_id = f"{kg1.run_id}~{kb}@{lv}"
        SY.mark_synth(x, kb, pl, as_x=True)
        cases.append(
            Case(
                f"{kb}@{lv}-S0",
                kb,
                lv,
                "FAIL" if acting(rule) else "print",
                rule,
                "S0 A KG1+synth",
                x,
                frames,
                mg_s0,
                kg0_bounds,
                ref=b_t,
                plant=pl,
                cell=cell,
                s0=True,
            )
        )
    # KB3: the quote half (G1 / X1) and the dropped half (G2; struck since D-1381: printed beside G1 at the top of
    # its ladder, known_bads.KB3.dropped_half)
    for half, rule in (("quotes", "G1"), ("dropped", "G2")):
        lv = target_level("KB3", rule)
        if lv is None and half == "dropped" and not acting(rule):
            lad = [float(v) for v in (kbs.get("KB3") or {}).get("ladder_dropped") or []]
            lv = max(lad) if lad else None
        if lv is None:
            continue
        x, pl = SY.synthesize(
            "KB3",
            kg1,
            lv if half == "quotes" else 0.0,
            SY.default_seed(rules, "KB3"),
            frames=fr,
            dropped=lv if half == "dropped" else 0.0,
        )
        x.run_id = f"{kg1.run_id}~KB3{half[0]}@{lv}"
        SY.mark_synth(x, "KB3", pl, as_x=True)
        cases.append(
            Case(
                f"KB3{half[0]}@{lv}-S0",
                f"KB3-{half}",
                lv,
                "FAIL" if acting(rule) else "print",
                rule,
                "S0 A KG1+synth",
                x,
                frames,
                mg_s0,
                kg0_bounds,
                ref=b_t,
                plant=pl,
                cell=cell,
                s0=True,
            )
        )
    # Leg S known-bads on [P] (the Leg R half is KG1's): KB1 -> H4 at S2; the others print at S2 under the Leg S rule
    # their known_bads.<kb>.targets name (an S3 rule: D-1448 KB2 by L2), never a typed rule (``p_cases``)
    if p_run is not None:
        for kb, rule, expect in p_cases(rules):
            lv = target_level(kb, rule)
            if lv is None:
                continue
            xp, pl = plant_p_run(p_run, kb, lv, SY.default_seed(rules, kb))
            b = ports.bounds(
                t_dir=Path(p["run"]),
                x_dir=ws.run(xp),
                cache=Path(p["cache"]),
                rules=rules_path,
                out=ws.case(f"{kb}@{lv}-P") / "legs-bounds.json",
                t_reps=[0],
                x_reps=[1],
            )
            cases.append(
                Case(
                    f"{kb}@{lv}-P",
                    kb,
                    lv,
                    expect,
                    rule,
                    "[P] synth",
                    kg1,
                    frames,
                    mg_s0,
                    b,
                    ref=b_t,
                    plant=pl,
                    s0=True,
                )
            )
    # KB8 / KB9 on the stub pair (absolute bars only; the stub's own T1-T2 margins, a zero floor: K-9)
    for kb, mode, rule in (("KB8", "late", "H1"), ("KB9", "runaway", "H2")):
        st = (plan.get("stub") or {}).get(mode)
        if not st:
            continue
        sruns = [SY.load_run(Path(st[r])) for r in ("T1", "T2", "X")]
        sframes = Path(st["frames"])
        sdir = ws.case(f"floor-stub-{mode}")
        sm = ports.measures([ws.run(sruns[0]), ws.run(sruns[1])], sframes, sdir / "measures.json")
        smg = ports.margins(sm, rules_path, sdir / "margins.json")
        floors[f"stub-{mode}"] = {"measures": str(sm), "margins": str(smg), "zero_floor": True}
        cases.append(
            Case(
                f"{kb}-stub",
                kb,
                None,
                "FAIL",
                rule,
                f"stub {mode}",
                sruns[2],
                sframes,
                smg,
                kg0_bounds,
                triple=sruns,
            )
        )
    return cases, floors


def run_all(
    plan_path: Path,
    rules_path: Path,
    out: Path,
    *,
    ports: Ports | None = None,
    composite_runner: Any = None,
) -> tuple[int, dict[str, Any]]:
    """``c3c4 all`` (X3 + X4 + X5): returns (exit code, the c3c4.json document) and writes the evidence lines."""
    from xprompt import margins as MG

    ports = ports or Ports()
    plan = load_plan(plan_path)
    rules = load_rules(rules_path)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    stops: list[str] = []
    notes: list[str] = []
    doc: dict[str, Any] = {
        "schema": ALL_SCHEMA,
        "stamp": "NOT A READING",
        "plan_sha256": sha256_file(plan_path),
    }
    doc["rules_sha256"] = MG.rules_sha256(rules_path)
    s0 = plan["s0"]
    frames = Path(s0["frames"])

    def scoring_pass(
        tag: str,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], list[Case], Workspace]:
        root = out / "local-only" / tag
        if root.exists():
            shutil.rmtree(root)
        ws = Workspace(root)
        cases, floors = build_cases(plan, rules, ports, ws, rules_path)
        results = [outcome(c, score_whole(ports, ws, c, rules_path).verdict) for c in cases]
        win = window_check(
            t1=Path(s0["T1"]),
            t2=Path(s0["T2"]),
            frames=frames,
            margins=Path(floors["s0"]["margins"]),
            rules_path=rules_path,
            work=ws.root / "window",
            ports=ports,
            not_a_reading=True,
        )
        write_json(ws.root / "window" / "window.json", win)
        return results, floors, win, cases, ws

    # X3: C1 probes on the S0 pair and the attribution line
    c1_dir = out / "local-only" / "c1-pairs"
    if c1_dir.exists():
        shutil.rmtree(c1_dir)
    make_local(out / "local-only")
    idx = SY.c1_pairs([SY.load_run(Path(s0["T1"])), SY.load_run(Path(s0["T2"]))], frames, c1_dir)
    c1 = ports.c1(c1_dir, out / "local-only" / "c1.json")
    att = ports.attribution(
        [Path(s0["T1"]), Path(s0["T2"])], frames, out / "local-only" / "attribution.json"
    )
    doc["c1"] = {
        "pairs": idx["pairs"],
        "line": c1.get("line"),
        "moved": c1.get("moved"),
        "ws_pairs": c1.get("ws_pairs"),
        "ws_mismatch": c1.get("ws_mismatch"),
    }
    if c1.get("moved"):
        stops.append(f"C1: {c1.get('moved')} irrelevant pairs moved a score (EVAL.03)")
    if c1.get(
        "ws_mismatch"
    ):  # D-1394: a whitespace pair where the scorer's delta differs from production's
        stops.append(
            f"C1: {c1.get('ws_mismatch')} whitespace-codepoint pairs where the scorer's delta differs from "
            "production's (review RV2 M3, EVAL.03)"
        )
    # X4 (+ the scoring of every case), twice for byte-determinism
    results, floors, win, cases, ws1 = scoring_pass("score-1")
    results2, _f2, _w2, _c2, ws2 = scoring_pass("score-2")
    n_files, n_same = compare_digests(tree_digest(ws1.root), tree_digest(ws2.root))
    doc["determinism"] = {
        "files": n_files,
        "byte_identical": n_same,
        "verdicts_equal": results == results2,
    }
    if n_same != n_files or results != results2:
        stops.append("C4 byte-determinism: two scoring runs differ")
    doc["cases"] = results
    doc["floors"] = floors
    # card 9 C1 ATTRIBUTION (controller D-1433): per-rule lines computed from legr_score's attribution of the S0 pair
    # and the S0 floor's margins (text-free: counts, shares and words)
    doc["c1_attribution"] = attribution_lines(
        rules,
        att,
        json.loads(Path(floors["s0"]["margins"]).read_text(encoding="utf-8")),
        {
            "T1": SY.load_run(Path(s0["T1"])).run_json,
            "T2": SY.load_run(Path(s0["T2"])).run_json,
        },
    )
    doc["window_s0"] = {
        "pairs": win["pairs"],
        "pair_detail": win["pair_detail"],
        "known_good": win["known_good"],
    }
    for o in results:
        if not o["ok"]:
            stops.append(
                f"C3 {o['case']}: stage {o['stage']}, target {o['target']} reads "
                f"{o.get('target_words') or 'not read'}, expected {o['expect']}"
                f"{' by its target' if o['expect'] == 'FAIL' else ''} (EVAL.32)"
            )
    for pr in win["pair_detail"]:
        # kb_map.x4 / x4_stop: H3's S0 window lines are "S0 size: not a claim", never a stop (its claims are set on
        # the composites, below); the one S0 stop left is a WINDOWED pair whose mapped known-bads plant 0 at every
        # level on material where they are applicable (H1 / H2 without a raw layer are not applicable)
        if pr["rule"] != "H3" or pr.get("read_by"):
            continue
        for lg in pr["word"]:
            planted_any = any(
                p_ > 0
                for k in pr["known_bads"]
                for lv in k["levels"]
                for p_ in (lv["by_language"].get(lg) or {}).get("planted") or []
            )
            if pr["windowed"] and not planted_any:
                stops.append(
                    f"X4 {pr['rule']} {lg}: mapped known-bads plant 0 at every level on the S0 pair "
                    "(kb_map.x4_stop; EVAL.32)"
                )
    if win["known_good"]["fired"]:
        stops.append(
            f"X4 window known-good on the S0 pair fired {win['known_good']['fired']} (K-1)"
        )
    # kb_map.x4 / x4_stop_h2: H2 by window.h2_arithmetic at the frozen manifest's call counts (plan h2_n_t), for
    # 0 to 6 pooled T events; not sighted at claimed_by_group for some count: exit 3
    h2p = next(
        (p for p in kb_pairs(rules) if str(p.get("window_form") or "").startswith("arithmetic")),
        None,
    )
    h2x: dict[str, Any] = {}
    if h2p is not None:
        n_t_plan = plan.get("h2_n_t") or {}
        for g in [str(x) for x in h2p.get("groups") or []]:
            claimed_g = float((h2p.get("claimed_by_group") or {}).get(g, h2p["claimed"]))
            if g not in n_t_plan:
                stops.append(
                    f"X4 H2 {g}: no manifest call count in the plan (h2_n_t): the arithmetic is not shown"
                )
                continue
            rows = [h2_arithmetic(rules, e_t, int(n_t_plan[g]), claimed_g) for e_t in range(0, 7)]
            h2x[g] = rows
            blind = [r["e_t"] for r in rows if not r["sighted"]]
            if blind:
                stops.append(
                    f"X4 H2 {g}: not sighted at claimed {claimed_g} for pooled T events {blind} at n_T "
                    f"{n_t_plan[g]} (kb_map.x4_stop_h2, EVAL.32)"
                )
    doc["h2_arithmetic"] = h2x
    cell = floors["s0"].get("kgq_cell") or {}
    top = f"{max(cell.get('power') or {0: 0}, key=float) if cell.get('power') else '1.00'}"
    if (cell.get("power") or {}).get(top) is None or float(cell["power"][top]) < float(
        MG.number(rules, "kgq", "ladder", "power_min")
    ):
        stops.append(
            f"X4 KG-Q at {top} on S0's one cell holds in {(cell.get('holds') or {}).get(top)} of "
            f"{cell.get('splits')} splits, under power_min: KG1's quote half does not pass (EVAL.32)"
        )
    a_t, b_t = SY.load_run(Path(s0["T1"])), SY.load_run(Path(s0["T2"]))
    xarm: dict[str, SY.RunData] | None = None
    if s0.get("XA") and s0.get("XB"):
        xarm = {"A": SY.load_run(Path(s0["XA"])), "B": SY.load_run(Path(s0["XB"]))}
    # THE RERUN, RE-CUT (DESIGN-S6B B9 m9): X(A) and X(B) each against the SAME T pair, three labels
    rerun: dict[str, Any] = {"absent": "s0.XA / s0.XB not in the plan"}
    if xarm is not None:
        rerun = rerun_recut(
            ports,
            ws1,
            {"A": a_t, "B": b_t},
            xarm,
            frames,
            Path(floors["s0"]["margins"]),
            rules_path,
            win.get("kgq"),
        )
    doc["rerun"] = rerun
    if rerun.get("same") is False:
        stops.append(f"C4 RERUN: run A's and run B's sub-verdicts differ {rerun.get('differ')}")
    # X4's H3 claims and C4 on run-size COMPOSITES of S0's rows (DESIGN-S6B B5, B6, B9 m5 / m7 / m8): the scorer's
    # per-cluster rows at S0 size, summed per pseudo-document; heavy: one capped scope, pool <= 8 (BG.19)
    summary: dict[str, Any] | None = None
    if plan.get("manifest") or plan.get("composite_slots"):
        cb = composite_block(rules)
        slots, not_a_claim = composite_slots(cb, plan, s0_batch_chunks(frames))
        kb3_level = ((rules.get("known_bads") or {}).get("KB3") or {}).get("targets", {}).get("G1")
        kb3_level = float(kb3_level) if _number(kb3_level) else None
        claims_rules = [
            v
            for p in kb_pairs(rules, windowed_only=False)
            if str(p["rule"]) == "H3"
            for v in pair_claims(p).values()
            if v is not None
        ]
        levels = sorted({*cb["rungs"], *claims_rules})
        cws = Workspace(out / "local-only" / "composite")
        rows = composite_rows(
            ports,
            cws,
            {"A": a_t, "B": b_t},
            frames,
            rules,
            levels=levels,
            seeds=SY.kb10_variant_seeds(rules),
            kb3_level=kb3_level,
            xarm=xarm,
        )
        write_json(cws.root / "rows.json", rows)
        reads = (composite_runner or run_composites)(
            rules,
            rows,
            cb,
            slots,
            levels=levels,
            kb3_level=kb3_level,
            pool=int(plan.get("pool") or 1),
        )
        write_json(cws.root / "reads.json", reads)
        summary = composite_summary(rules, cb, reads, levels=levels, not_a_claim=not_a_claim)
        stops += summary["stops"]
        notes += summary["notes"]
        c3k = composite_c3_lines(rules, summary, win)
        doc["cases"] = results + c3k
        (notes if not_a_claim else stops).extend(composite_c3_stops(c3k, summary))
        write_json(out / "x4-h3-claims.json", {k: v for k, v in summary.items() if k != "boxes"})
    else:
        stops.append(
            "X4 H3 claims and C4 NOT COMPUTED: the plan names neither the frozen manifest nor composite_slots "
            "(DESIGN-S6B B5)"
        )
    doc["composite"] = summary
    doc["stops"] = stops
    doc["notes"] = notes
    write_json(out / "c3c4.json", doc)
    write_evidence(out, doc, win, summary, att)
    return (3 if stops else 0), doc


def write_evidence(
    out: Path,
    doc: Mapping[str, Any],
    win: Mapping[str, Any],
    summary: Mapping[str, Any] | None,
    att: Mapping[str, Any],
) -> None:
    """The card's section 10 evidence files (text-free; each key on exactly one line), and X4's claim table for the
    card author (x4-h3-claims.txt, DESIGN-S6B B5; B6's box print)."""
    kg1 = next((o for o in doc["cases"] if o["kb"] == "KG1"), None)
    kbs = [o for o in doc["cases"] if o["expect"] == "FAIL"]
    n_fail = sum(
        1 for o in kbs if o["ok"]
    )  # failing BY ITS TARGET (review M4); report-only lines are "print"
    lines_good = []
    if kg1 is not None:
        word = "PASS" if kg1["ok"] else ("NO READING" if kg1["stage"] == "NO READING" else "FAIL")
        lines_good.append(
            f"XP-C3 KNOWN-GOOD KG1 WHOLE RULE S2 HALF: {word} (S2 {kg1['stage']}; S3 half NOT COMPUTED here)"
        )
    cell = ((doc.get("floors") or {}).get("s0") or {}).get("kgq_cell")
    if cell:
        lines_good.append(kgq_cell_line(cell))
    lines_good += [c3_line(o) for o in doc["cases"] if o["expect"] in ("rules", "PROCEED")]
    (out / "c3-known-good.txt").write_text("\n".join(lines_good) + "\n", encoding="utf-8")
    all_word = "FAIL" if kbs and n_fail == len(kbs) else "NO READING"
    lines_bad = [
        f"XP-C3 KNOWN-BAD ALL WHOLE RULE: {all_word} ({n_fail} of {len(kbs)} known-bads at their claimed levels)"
    ]
    lines_bad += [c3_line(o) for o in doc["cases"] if o["expect"] in ("FAIL", "print")]
    lines_bad += window_lines(win, s0_size=True)
    for g, rows in sorted((doc.get("h2_arithmetic") or {}).items()):
        lines_bad.append(
            f"XP-X4 H2 {g} ARITHMETIC n_T {rows[0]['n_t']} n_X {rows[0]['n_x']} claimed {rows[0]['claimed']}: "
            + f" limit {rows[0]['limit_calls']}: "
            + " ".join(f"eT{r['e_t']}:eX>={r['e_x_min']}({r['share']})" for r in rows)
            + f" sighted {'all' if all(r['sighted'] for r in rows) else 'NOT all'}"
        )
    (out / "c3-known-bad.txt").write_text("\n".join(lines_bad) + "\n", encoding="utf-8")
    if summary is not None:
        c4 = summary["c4"]
        gov = summary["governing"]
        tag = f" ({summary['not_a_claim']})" if summary.get("not_a_claim") else ""
        other = [m for m in c4["better"] if m != gov]
        worse_lines = " ".join(f"{k} {v}" for k, v in sorted(c4["lines"][gov].items()))
        kb3_by = (c4.get("kb3_by_language") or {}).get(gov) or {}
        kb3_txt = (
            f"; KB3-quotes BELOW by language {' '.join(f'{lg} {v}' for lg, v in sorted(kb3_by.items()))} (the line: "
            "en OR ru)"
            if kb3_by
            else ""
        )
        # REVIEW-XB2F m2: composites not shaped by the frozen manifest print NOT OF RECORD where the number would
        # stand, so the lines can never pass as X6 evidence
        nor = "NOT OF RECORD " if summary.get("not_a_claim") else ""
        c4_lines = [
            f"XP-C4 P_SAME_KNOWN_BETTER {nor}{c4['better'][gov]} (on {gov} composites, bar {summary['bar']}; "
            + " ".join(f"{m} {c4['better'][m]} printed" for m in other)
            + f"){tag}",
            f"XP-C4 P_SAME_KNOWN_WORSE {nor}{c4['worse'][gov]} (the smallest over {worse_lines}{kb3_txt}; "
            + " ".join(f"{m} {c4['worse'][m]} printed" for m in other)
            + f"){tag}",
            f"XP-C4 COMPOSITES: seed {COMPOSITE_SEED_PIN}; claims of record {c4['of_record_claims']}; H3 by "
            f"two_run both ways; KB3 / KG-Q by the two-label exchange with kgq's coin; computed, never asserted{tag}",
        ]
    else:
        c4_lines = [
            "XP-C4 P_SAME_KNOWN_BETTER NOT COMPUTED (no manifest, no composite_slots)",
            "XP-C4 P_SAME_KNOWN_WORSE NOT COMPUTED (no manifest, no composite_slots)",
        ]
    (out / "c4-repeat.txt").write_text("\n".join(c4_lines) + "\n", encoding="utf-8")
    if summary is not None:
        (out / "x4-h3-claims.txt").write_text(
            "\n".join(composite_claim_lines(summary)) + "\n", encoding="utf-8"
        )
    rr = doc["rerun"]
    if "same" in rr:
        rlines = [
            f"XP-C4 RERUN: same word {'yes' if rr.get('same') else 'no'}; sighted rules "
            f"{','.join(rr.get('sighted') or []) or '-'}; blind rules {','.join(rr.get('blind') or []) or '-'} "
            f"(compared {rr.get('compared')}, absent {len(rr.get('absent') or [])}, differ "
            f"{len(rr.get('differ') or [])})",
            f"XP-C4 RERUN AS EXPECTED: {'yes' if not rr.get('unexpected') else 'no ' + ','.join(rr['unexpected'])}",
            f"XP-C4 RERUN EXPECTED WORDS: {rr.get('expected')}",
            f"XP-C4 RERUN LIMITS: {rr.get('limits')}",
        ]
    else:
        rlines = [f"XP-C4 RERUN: NOT COMPUTED ({rr.get('absent')})"]
    (out / "c4-rerun.txt").write_text("\n".join(rlines) + "\n", encoding="utf-8")
    det = doc["determinism"]
    (out / "c4-determinism.txt").write_text(
        f"XP-C4 DETERMINISTIC SCORING: files {det['files']} byte-identical {det['byte_identical']}\n",
        encoding="utf-8",
    )
    (out / "c1-irrelevance.txt").write_text(f"{doc['c1'].get('line')}\n", encoding="utf-8")
    att_langs = sorted(att.get("by_language") or {})
    (out / "c1-attribution.txt").write_text(
        f"XP-C1 ATTRIBUTION: pair {att.get('pair')} languages {','.join(att_langs)} (detail: local-only attribution.json)\n"
        + "".join(f"{ln}\n" for ln in doc.get("c1_attribution") or []),
        encoding="utf-8",
    )
    stops = doc.get("stops") or []
    (out / "c3c4-stops.txt").write_text(
        ("".join(f"XP-C3C4 STOP: {s}\n" for s in stops) or "XP-C3C4 STOPS: none\n")
        + "".join(f"XP-C3C4 NOTE: {n}\n" for n in doc.get("notes") or []),
        encoding="utf-8",
    )


# ================================================================================================== the S3 door

S3_DOOR_SCHEMA = "xp-s3-door/1"
#: DESIGN-S3DOOR section 2 (the FINAL rules carry none of these; TASKPLAN-XB2 3.9 CN-13): the label truth's share per
#: language with its source (P4 3.4 for en / ru, GQ3 ROWS R2 for zh / fa), its seed and tag
S3_TRUTH_SHARES = {"en": 0.28, "ru": 0.45, "zh": 0.60, "fa": 0.70}
S3_SEED = "xb2-kg1-1"
#: the two lines ON L3's bar (DESIGN-S3DOOR change (ii)), in en and ru, each read on L3's own word
S3_BAR_LINES = {0.15: "gain", 0.05: "no gain"}
S3_BAR_LANGUAGES = ("en", "ru")
S3_NOT_A_CLAIM = "S0 size: not a claim"


@dataclass
class DoorTools:
    """XB2-D's three pieces of the door (CN-13 (a), (b), (d)), injected in tests."""

    s0_draw: Any  # (rules, frames) -> xp-m12-draw/1 over S0's rows
    seeded_labels: Any  # (units, shares, seed) -> xp-m12-labels/1
    labels_s: Any  # (rules, p_run, cache, *, kb2_level=None, kb2_seed=...) -> the `verdict s3 --labels-s` document


#: where XB2-D's (d) lives (CN-13 (d): the D-owned module legs_labels.py, relayed by XB2-ORCH)
LABELS_S_HOMES = (("xprompt.legs_labels", "labels_s"),)


def door_tools() -> DoorTools:
    """The lane's (a), (b), (d); an absent one refuses, naming it (the door is not run half-built)."""
    import importlib

    from xprompt import m12

    missing = [f"m12.{n}" for n in ("s0_draw", "seeded_labels") if not hasattr(m12, n)]
    ls = None
    for mod, name in LABELS_S_HOMES:
        try:
            ls = getattr(importlib.import_module(mod), name, None)
        except ImportError:
            ls = None
        if ls is not None:
            break
    if ls is None:
        missing.append("labels_s (CN-13 (d))")
    if missing:
        raise C3C4Refused(f"the S3 door's XB2-D pieces are not in the lane: {', '.join(missing)}")
    return DoorTools(m12.s0_draw, m12.seeded_labels, ls)


def lane_head() -> str:
    """The lane's HEAD (read only: ``git rev-parse HEAD`` in this file's repository), for the door's STAMP."""
    import subprocess

    root = Path(__file__).resolve().parents[3]
    res = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=False
    )
    head = res.stdout.strip()
    if res.returncode != 0 or len(head) != 40:
        raise C3C4Refused(
            "the lane head is not readable (git rev-parse HEAD): the door's STAMP needs it"
        )
    return head


def kg1_s2_word(
    ports: Ports,
    ws: Workspace,
    rules: Mapping[str, Any],
    rules_path: Path,
    a: SY.RunData,
    b: SY.RunData,
    frames: Path,
) -> str:
    """KG1's S2 input to ``verdict.decide_s3`` (card 18 O1: "verdict.decide_s3 on KG1's S2 inputs"): C3's own KG1
    path on S0 (the floor of the pair, the one kgq cell, KG1 on run A read against run B, S0 material)."""
    fr = SY.load_frames(frames)
    fdir = ws.case("s2-floor")
    m = ports.measures([ws.run(a), ws.run(b)], frames, fdir / "measures.json")
    mg = ports.margins(m, rules_path, fdir / "margins.json")
    cell = kgq_cell(rules, SY.kgq_census(a, fr), SY.kgq_census(b, fr))
    kg1, pl = SY.synthesize("KG1", a, None, SY.default_seed(rules, "KG1"), frames=fr)
    kg1.run_id = f"{a.run_id}~KG1"
    SY.mark_synth(kg1, "KG1", pl, as_x=True)
    sc = score_case(
        ports, ws, "s2-KG1", b, kg1, frames, mg, rules_path, cell=cell, s0_material=True
    )
    return str(sc.verdict.stage or "NO READING")


def _cells(dm: Mapping[str, Any], langs: Sequence[str]) -> str:
    per = dm.get("per_language") or {}
    out = []
    for lg in langs:
        p = per.get(lg) or {}
        if "state" in p:
            out.append(f"{lg} {p['state']}")
        else:
            out.append(f"{lg} L3 {p.get('L3')} L4 {p.get('L4')} L5 {p.get('L5')}")
    return "; ".join(out)


def s3_line(
    rules: Mapping[str, Any],
    name: str,
    target: str,
    s2_word: str,
    m12doc: Mapping[str, Any],
    labels_s: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """One door line, READ ON ITS TARGET's OWN WORD (DESIGN-S3DOOR section 2; card 18 O1), never on the stage word
    alone: "PASS" (the known-good: S3 PASS, so its Leg S half reads clear on L1 and L2 in en and ru), "L3 <lang>
    <word>" (a bar line: L3's word in that language alone), "L3"/"L4"/"L5" (a known-bad: stage FAIL with that rule's
    failing word in en AND ru), "L1"/"L2" (a Leg S known-bad, D-1448: stage FAIL with that rule fired in en and
    ru)."""
    from xprompt import margins as MG
    from xprompt import verdict as V

    cells = list(MG.languages(rules, "cells"))
    try:
        s3 = V.decide_s3(rules, {"word": s2_word}, m12doc, labels_s)
    except MG.Refused as exc:
        return {"line": name, "target": target, "ok": False, "stage": "NOT READ", "why": str(exc)}
    dm = s3.get("m12") or {}
    per = dm.get("per_language") or {}
    ls = s3.get("leg_s") or {}
    fail_word = {"L3": "no gain", "L4": "over the ceiling", "L5": "harm"}
    if target == "PASS":
        ok = s3["word"] == "PASS"
        reads = f"stage {s3['word']}"
    elif target.startswith("L3 "):
        _r, lang, want = target.split(" ", 2)
        got = (per.get(lang) or {}).get("L3")
        ok = got == want
        l3 = ((m12doc.get("by_language") or {}).get(lang) or {}).get("L3_diff") or {}
        real = " ".join(
            f"{k} {MG.rnd(float(l3[k])) if l3.get(k) is not None else None}"
            for k in ("delta", "lo")
        )
        reads = f"L3 {lang} {got} (wanted {want}; realized L3 {real}; L4 not read on this line)"
    elif target in fail_word:
        got = {lg: (per.get(lg) or {}).get(target) for lg in cells}
        ok = s3["word"] == "FAIL" and all(w == fail_word[target] for w in got.values())
        reads = f"{target} " + " ".join(f"{lg} {w}" for lg, w in got.items())
    elif target in ("L1", "L2"):
        got = {lg: ((ls.get(lg) or {}).get(target) or {}).get("state") for lg in cells}
        ok = s3["word"] == "FAIL" and all(w == V.FIRED for w in got.values())
        reads = f"{target} " + " ".join(f"{lg} {w}" for lg, w in got.items())
    elif target == "PRINT":  # a printed ladder line: no target, never of record
        ok = True
        reads = "printed (Leg S words below)"
    else:
        raise C3C4Refused(f"S3 door: no reading for target {target!r}")
    leg = " ".join(
        f"{lg} L1 {((ls.get(lg) or {}).get('L1') or {}).get('state')} L2 "
        f"{((ls.get(lg) or {}).get('L2') or {}).get('state')}"
        for lg in [*cells, *MG.languages(rules, "printed")]
        if lg in ls
    )
    return {
        "line": name,
        "target": target,
        "ok": ok,
        "stage": s3["word"],
        "m12": dm.get("word"),
        "reads": reads,
        "cells": _cells(dm, [*cells, *MG.languages(rules, "printed")]),
        "leg_s": leg or "not read (M12 ended the line first)",
    }


#: the plan keys whose files the door reads: material_sha256 binds them (CN-14)
MATERIAL_KEYS = (("s0", "T1"), ("s0", "T2"), ("s0", "frames"), ("p", "run"), ("p", "cache"))


def _sha_lines(lines: Sequence[str]) -> str:
    return hashlib.sha256("".join(f"{ln}\n" for ln in sorted(lines)).encode("utf-8")).hexdigest()


def material_shas(plan: Mapping[str, Any]) -> dict[str, Any]:
    """CN-14 (RV-S3DOOR M2): plan_sha256 = sha256 of the plan file's bytes (``plan["_path"]``, set by the CLI; else
    of its canonical JSON); per key of MATERIAL_KEYS the sorted lines "<file sha256> <plan key> <path relative to
    that key's root>" over every file under it (a file key: its own name), each line ending in a newline, hashed;
    material_sha256 = the same over every key's lines. Relative paths are hashed, never printed."""
    pp = plan.get("_path")
    canon = json.dumps({k: v for k, v in plan.items() if k != "_path"}, sort_keys=True).encode()
    plan_sha = sha256_file(Path(pp)) if pp else hashlib.sha256(canon).hexdigest()
    by_key: dict[str, Any] = {}
    every: list[str] = []
    for sect, k in MATERIAL_KEYS:
        key = f"{sect}.{k}"
        raw = (plan.get(sect) or {}).get(k)
        root = Path(str(raw)) if raw else None
        if root is not None and root.is_file():
            files = [(root, root.name)]
        elif root is not None and root.is_dir():
            files = sorted(
                (f, f.relative_to(root).as_posix()) for f in root.rglob("*") if f.is_file()
            )
        else:
            raise C3C4Refused(f"plan {key}: no file or directory there (the door's material)")
        lines = [f"{sha256_file(f)} {key} {rel}" for f, rel in files]
        by_key[key] = {"files": len(lines), "sha256": _sha_lines(lines)}
        every += lines
    return {"plan_sha256": plan_sha, "material_sha256": _sha_lines(every), "by_key": by_key}


def tree_dirty() -> int:
    """CN-14: the number of lines of ``git status --porcelain --untracked-files=no`` in this file's repository (read
    only); an unreadable status is -1 (refused as dirty)."""
    import subprocess

    root = Path(__file__).resolve().parents[3]
    res = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return -1
    return len([ln for ln in res.stdout.splitlines() if ln.strip()])


def s3_door_doors(
    plan: Mapping[str, Any], rules: Mapping[str, Any]
) -> tuple[
    dict[str, Any], dict[str, Any], dict[str, SY.RunData], float, list[tuple[str, str, float]]
]:
    """The door's input doors, before anything is written: the plan keys, the rules' levels (KB11's L5 level, the
    Leg S lines), and the S0 runs: Leg R, arm T, roles T1 / T2 (``run_door``, not a reading) and adapter s0-adapted
    (RV-S3DOOR m3: an arm-X or a live run refuses)."""
    s0 = dict(plan.get("s0") or {})
    p = dict(plan.get("p") or {})
    for key in ("T1", "T2", "frames"):
        if not s0.get(key):
            raise C3C4Refused(f"plan s0.{key} missing (the door's Leg R material)")
    if not (p.get("run") and p.get("cache")):
        raise C3C4Refused(
            "plan p.run / p.cache missing (the door's Leg S half on [P]: its known-bads by the rules' targets, "
            "KB1 by L1 and KB2 by L2)"
        )
    v = (((rules.get("known_bads") or {}).get("KB11") or {}).get("targets") or {}).get("L5")
    if not _number(v):
        raise C3C4Refused("rules known_bads.KB11.targets.L5 is not a level")
    legs = s3_leg_s_lines(rules)
    runs = {"A": SY.load_run(Path(s0["T1"])), "B": SY.load_run(Path(s0["T2"]))}
    probs: list[str] = []
    for tag, role in (("A", "T1"), ("B", "T2")):
        rd = runs[tag]
        probs += run_door(rd, role, not_a_reading=True)
        adapters = {str(r.get("adapter")) for r in rd.side} | {str(rd.run_json.get("adapter"))}
        if adapters != {"s0-adapted"}:
            probs.append(
                f"s0.{role}: adapter {sorted(adapters)}, not s0-adapted (the door reads S0's rows only)"
            )
    if probs:
        raise C3C4Refused("; ".join(probs))
    return s0, p, runs, float(v), legs


#: the Leg S known-bads of the door (DESIGN-S3DOOR-KB2, controller D-1448): their rule and level are the rules'
S3_LEG_S_KBS = ("KB1", "KB2")


def s3_leg_s_lines(rules: Mapping[str, Any]) -> list[tuple[str, str, float]]:
    """The door's OF-RECORD Leg S lines (D-1448): per known-bad of S3_LEG_S_KBS, the Leg S rule (L1 or L2) its
    ``known_bads.<kb>.targets`` names with a level, and that level (never typed: KB1 at its L1 level, KB2 at its L2
    level as the rules carry them)."""
    out: list[tuple[str, str, float]] = []
    for kb in S3_LEG_S_KBS:
        targets = ((rules.get("known_bads") or {}).get(kb) or {}).get("targets") or {}
        for rule in ("L1", "L2"):
            if _number(targets.get(rule)):
                out.append((kb, rule, float(targets[rule])))
    if not out:
        raise C3C4Refused(
            "rules known_bads: no Leg S known-bad names L1 or L2 with a level (the door's Leg S half)"
        )
    return out


def leg_s_doc(
    tools: DoorTools,
    rules: Mapping[str, Any],
    p_run: Path,
    cache: Path,
    kb: str | None,
    level: float | None,
) -> dict[str, Any]:
    """XB2-D's labelled Leg S document (CN-13 (d), legs_labels.labels_s) for the unplanted pair (kb None) or a Leg S
    known-bad at a level: KB2 by kb2_level / kb2_seed, KB1 by kb1_level / kb1_seed (the rules' seeds). labels_s's
    own refusal is passed through named (C3C4Refused: the CLI exits 2)."""
    from xprompt import margins as MG

    try:
        if kb is None:
            return dict(tools.labels_s(rules, p_run, cache))
        if kb == "KB2":
            return dict(
                tools.labels_s(
                    rules, p_run, cache, kb2_level=level, kb2_seed=SY.default_seed(rules, "KB2")
                )
            )
        if kb == "KB1":
            return dict(
                tools.labels_s(
                    rules, p_run, cache, kb1_level=level, kb1_seed=SY.default_seed(rules, "KB1")
                )
            )
    except (
        TypeError
    ) as exc:  # XB2-D's labels_s without this known-bad's path: refused, never a crash
        raise C3C4Refused(f"XB2-D's labels_s has no {kb} path ({exc})") from exc
    except (
        MG.Refused
    ) as exc:  # labels_s's own refusal (e.g. an undecided label on the unplanted pair): named
        side = "the unplanted pair" if kb is None else f"{kb}@{float(level or 0):.2f}"
        raise C3C4Refused(f"Leg S labels ({side}) refused: {exc}") from exc
    raise C3C4Refused(f"S3 door: no Leg S path for {kb}")


def s3_door(
    plan: Mapping[str, Any],
    rules: Mapping[str, Any],
    rules_path: Path,
    out: Path,
    *,
    ports: Ports | None = None,
    tools: DoorTools | None = None,
    head: str | None = None,
    s2_word: str | None = None,
) -> dict[str, Any]:
    """THE S3 DOOR (card 18 O1; DESIGN-S3DOOR; TASKPLAN-XB2 3.9 CN-13 (e)): on S0's 24 rows (run A of record, run B
    printed "S0 size: not a claim") and [P]: the label truth (XB2-D's seeded file, DESIGN-S3DOOR's shares), the
    known-good KG1 (kg1_side on the run, then its kinds RE-FILLED to the truth), the bar lines KG1-L3@0.15 / @0.05
    in en and ru, KB4 (L3), KB6 (L4), KB11 at its L5 level (L5), all scored by ``m12.score`` against ONE label file
    and read by ``verdict.decide_s3`` on KG1's S2 input; on [P]'s Leg S (XB2-D's labelled document) with the
    known-good's M12 half, each Leg S known-bad at the rule and level its rules targets name (D-1448: KB1 by L1 at
    1.00, KB2 by L2 at 0.10), the other ladder levels printed. OPEN only when every line of record reads its target's
    own word.
    NOT A READING; it asks the owner nothing."""
    from xprompt import m12

    # every door BEFORE anything is written (RV-S3DOOR m3 / m4): the plan keys, the levels, the S0 runs, --out
    s0, p, runs, kb11_level, legs = s3_door_doors(plan, rules)
    ports = ports or Ports()
    tools = tools or door_tools()
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise C3C4Refused(f"--out {out.name} is not empty: the door writes once (RV-S3DOOR m4)")
    mat = material_shas(plan)
    # XB2-D's Leg S documents (they read [P] and its cache, write nothing) also before any write: labels_s's own
    # refusal (an undecided label on the unplanted pair, RV-S3DOOR M1) leaves no --out behind
    p_run, cache = Path(p["run"]), Path(p["cache"])
    ls_kg = leg_s_doc(
        tools, rules, p_run, cache, None, None
    )  # the unplanted pair: KG1's Leg S half
    ls_of_record = {(kb, lv): leg_s_doc(tools, rules, p_run, cache, kb, lv) for kb, _r, lv in legs}
    ls_ladder = {
        (kb, lv): leg_s_doc(tools, rules, p_run, cache, kb, lv)
        for kb, _r, lv_rec in legs
        for lv in [
            float(x) for x in ((rules.get("known_bads") or {}).get(kb) or {}).get("ladder") or []
        ]
        if lv != lv_rec
    }
    lo = make_local(out / "local-only")
    ws = Workspace(lo / "s3door")
    frames = Path(s0["frames"])
    fr = SY.load_frames(frames)
    kbs = rules.get("known_bads") or {}
    p4 = SY.census_p4()
    if s2_word is None:  # tests pass KG1's S2 word; the door computes it (C3's own KG1 path)
        s2_word = kg1_s2_word(ports, ws, rules, rules_path, runs["A"], runs["B"], frames)
    draw = tools.s0_draw(rules, frames)
    n = {lg: int(b["available"]) for lg, b in (draw.get("by_language") or {}).items()}
    pref = m12.prefix(draw, n)
    lines: list[dict[str, Any]] = []
    notes = [*m12.small_n_notes(rules, n)]
    for tag, base in (("A", runs["A"]), ("B", runs["B"])):
        material = "run A" if tag == "A" else f"run B, {S3_NOT_A_CLAIM}"
        t1 = relabel(base, "T1", "T", f"s3-{tag}-T1")
        t1_ents = m12.side_entities(ws.run(t1), "T1")
        kg1, _pl = SY.synthesize("KG1", base, None, S3_SEED, frames=fr)

        def x_ents(rd: SY.RunData, name: str, tag: str = tag) -> dict[str, Any]:
            return m12.side_entities(ws.run(relabel(rd, "X", "X", f"s3-{tag}-{name}")), "X")

        units = m12.pooled_units(pref, t1_ents, x_ents(kg1, "KG1-raw"))
        labels = tools.seeded_labels(units, S3_TRUTH_SHARES, S3_SEED)
        write_json(ws.root / f"labels-{tag}.json", labels)
        notes += [f"run {tag}: {x}" for x in m12.addendum_door(rules, labels, True)]
        good, _g = SY.kinds_from_labels(kg1, labels, rules, p4)
        cases: list[tuple[str, SY.RunData, str, Mapping[str, Any] | None]] = [
            ("KG1", good, "PASS", ls_kg)
        ]
        for d_, want in S3_BAR_LINES.items():
            for lg in S3_BAR_LANGUAGES:
                bar, _b = SY.remark_named(
                    good, labels, rules, p4, language=lg, d=d_, s=S3_TRUTH_SHARES[lg], seed=S3_SEED
                )
                cases.append((f"KG1-L3@{d_:.2f} {lg}", bar, f"L3 {lg} {want}", ls_kg))
        cases.append(("KB4", SY.kb4_side(good, p4)[0], "L3", ls_kg))
        cases.append(("KB6", SY.kb6_side(good)[0], "L4", ls_kg))
        kb11, _k = SY.kb11_side(
            good, kb11_level, SY.default_seed(rules, "KB11"), SY.label_names(labels, rules)
        )
        cases.append((f"KB11@{kb11_level:.2f}", kb11, "L5", ls_kg))
        if (
            tag == "A"
        ):  # the Leg S known-bads (D-1448): target and level from known_bads.<kb>.targets
            for kb, rule, lv in legs:
                cases.append((f"{kb}@{lv:.2f}", good, rule, ls_of_record[(kb, lv)]))
        for name, x, target, lsd in cases:
            doc = m12.score(rules, units, t1_ents, x_ents(x, name.replace(" ", "-")), labels)
            write_json(ws.root / f"m12-{tag}-{name.replace(' ', '-')}.json", doc)
            rec = s3_line(rules, name, target, s2_word, doc, lsd)
            rec["material"] = material
            rec["of_record"] = tag == "A"
            lines.append(rec)
        if (
            tag == "A"
        ):  # PRINTED, never of record (D-1448): each Leg S known-bad's other ladder levels on L1 and L2
            for kb, _rule, lv_rec in legs:
                for lv in [float(x) for x in (kbs.get(kb) or {}).get("ladder") or []]:
                    if lv == lv_rec:
                        continue
                    doc = m12.score(
                        rules, units, t1_ents, x_ents(good, f"{kb}-{lv}-ladder"), labels
                    )
                    rec = s3_line(
                        rules,
                        f"{kb}@{lv:.2f}",
                        "PRINT",
                        s2_word,
                        doc,
                        ls_ladder[(kb, lv)],
                    )
                    rec["material"] = f"run A, {kb}'s ladder: printed, not of record"
                    rec["of_record"] = False
                    lines.append(rec)
    failed = [r["line"] for r in lines if r["of_record"] and not r["ok"]]
    return {
        "schema": S3_DOOR_SCHEMA,
        "stamp": "NOT A READING",
        "word": "OPEN" if not failed else "CLOSED",
        "failed": failed,
        "s2_word": s2_word,
        "lines": lines,
        "notes": notes,
        "lane_head": head if head is not None else lane_head(),
        "rules_sha256": sha256_file(rules_path),
        "plan_sha256": mat["plan_sha256"],
        "material_sha256": mat["material_sha256"],
        "material": mat["by_key"],
        "constants": {
            "truth_shares": S3_TRUTH_SHARES,
            "seed": S3_SEED,
            "bar_lines": {f"{k:.2f}": v for k, v in S3_BAR_LINES.items()},
            "kb11_level": kb11_level,
            "leg_s_lines": [{"kb": kb, "rule": r, "level": lv} for kb, r, lv in legs],
        },
    }


def s3_door_lines(doc: Mapping[str, Any]) -> list[str]:
    """s3-door.txt (CN-13 (e)): exactly ONE key line "XP-S3-DOOR: OPEN" | "XP-S3-DOOR: CLOSED (<failed lines>)", one
    "XP-S3 <line> [<material>]: ..." line a line, and the STAMP line. Counts and words only."""
    key = (
        "XP-S3-DOOR: OPEN"
        if doc["word"] == "OPEN"
        else f"XP-S3-DOOR: CLOSED ({', '.join(doc['failed'])})"
    )
    out = [key]
    for r in doc["lines"]:
        word = ("OK" if r["ok"] else "NOT OK") if r["of_record"] else "printed"
        body = (
            f"{word}: target {r['target']} reads {r.get('reads', '-')}; stage {r.get('stage')}; M12 "
            f"{r.get('m12', '-')}; {r.get('cells', '-')}; Leg S {r.get('leg_s', '-')}"
        )
        if "why" in r:
            body = f"{word}: {r['why']}"
        out.append(f"XP-S3 {r['line']} [{r['material']}]: {body}")
    for key, m in (doc.get("material") or {}).items():
        out.append(f"XP-S3-DOOR MATERIAL {key}: files {m['files']} sha256 {m['sha256']}")
    out.append(
        f"XP-S3-DOOR STAMP: lane_head {doc['lane_head']} rules_sha256 {doc['rules_sha256']} plan_sha256 "
        f"{doc['plan_sha256']} material_sha256 {doc['material_sha256']}"
    )
    return out


# ================================================================================================== CLI


def cmd_window(a: argparse.Namespace) -> int:
    work = Path(a.work) if a.work else Path(a.out).resolve().parent / "local-only" / "window-work"
    try:
        doc = window_check(
            t1=Path(a.t1),
            t2=Path(a.t2),
            frames=Path(a.manifest),
            margins=Path(a.margins),
            rules_path=Path(a.rules),
            work=work,
            not_a_reading=a.not_a_reading,
        )
    except (C3C4Refused, SY.SynthRefused, OSError, ValueError) as exc:
        print(f"XP-WINDOW REFUSED: {exc}", file=sys.stderr)
        return 2
    sha = write_json(Path(a.out), doc)
    for ln in window_lines(doc):
        print(ln)
    if (
        doc.get("word") == "NO READING"
    ):  # written, then exit 2 (controller D-1385; the launcher reads NO-READING)
        print(
            f"XP-WINDOW-NO-READING out={a.out} sha256={sha} reason={doc.get('reason')}", flush=True
        )
        return 2
    print(f"XP-WINDOW-OK out={a.out} sha256={sha} of_record={doc['of_record']}", flush=True)
    return 0


def cmd_all(a: argparse.Namespace) -> int:
    try:
        rc, doc = run_all(Path(a.plan), Path(a.rules), Path(a.out))
    except (C3C4Refused, SY.SynthRefused, OSError, ValueError) as exc:
        print(f"XP-C3C4 REFUSED: {exc}", file=sys.stderr)
        return 2
    for name in (
        "c1-irrelevance",
        "c1-attribution",
        "c3-known-good",
        "c3-known-bad",
        "c4-repeat",
        "c4-rerun",
        "c4-determinism",
        "c3c4-stops",
    ):
        sys.stdout.write((Path(a.out) / f"{name}.txt").read_text(encoding="utf-8"))
    print(f"XP-C3C4-DONE rc={rc} stops={len(doc.get('stops') or [])}", flush=True)
    return rc


def _door_clean_tree(when: str) -> None:
    """CN-14: the repository's tracked tree is clean (``tree_dirty`` 0), else a named refusal."""
    dirty = tree_dirty()
    if dirty != 0:
        raise C3C4Refused(
            f"the repository's tracked tree is not clean {when} ({'unreadable' if dirty < 0 else dirty} line(s) of "
            "git status --porcelain --untracked-files=no): the STAMP would name code that did not run"
        )


def _discard_door_out(out: Path, made: bool) -> None:
    """A door refused after its computation began: --out was empty (or absent) at the start, so everything under it
    is this run's own work; remove it, and --out itself when this run made it (RV-S3DOOR r1: nothing written)."""
    if not out.is_dir():
        return
    for child in out.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    if made:
        out.rmdir()


def cmd_s3door(a: argparse.Namespace) -> int:
    """``c3c4 s3door`` (CN-13 (e), CN-14): writes s3-door.txt (deterministic) and s3-door.json into an EMPTY --out;
    exit 0 OPEN, 3 CLOSED, 2 refused (a refusal writes nothing): a tracked tree that is not clean, a non-empty --out,
    a plan, level or S0 run door, or any read error, named. The clean tree and HEAD are read before the computation
    AND again just before the two files are written (RV-S3DOOR r1, D-1451): a tree gone dirty or a HEAD that moved
    during the run refuses, and the run's own work files under --out (empty at the start) are removed."""
    from xprompt import margins as MG

    out = Path(a.out)
    started = (
        False  # True once the computation may have written under --out (then a refusal removes it)
    )
    made = not out.exists()
    try:
        plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
        if plan.get("schema") != PLAN_SCHEMA:
            raise C3C4Refused(f"{a.plan}: schema {plan.get('schema')!r}, not {PLAN_SCHEMA}")
        plan["_path"] = str(Path(a.plan))
        rules = load_rules(Path(a.rules))
        s3_door_doors(plan, rules)  # the levels and the runs before anything else (m4)
        if out.exists() and any(out.iterdir()):
            raise C3C4Refused(f"--out {out.name} is not empty: the door writes once (RV-S3DOOR m4)")
        _door_clean_tree("before the computation")  # CN-14 (RV-S3DOOR M2)
        head = lane_head()
        started = True
        doc = s3_door(plan, rules, Path(a.rules), out, head=head)
        # r1 (D-1451): the tree and HEAD are what they were when the computation began, or no door
        _door_clean_tree("just before the door files are written")
        now = lane_head()
        if now != head or doc.get("lane_head") != head:
            raise C3C4Refused(
                f"HEAD moved during the run ({head[:9]} at the start, {now[:9]} now): the STAMP would name code "
                "that did not run"
            )
    except (
        C3C4Refused,
        SY.SynthRefused,
        MG.Refused,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        if started:
            _discard_door_out(out, made)
        print(f"XP-S3-DOOR REFUSED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    write_json(out / "s3-door.json", {k: v for k, v in doc.items()})
    lines = s3_door_lines(doc)
    (out / "s3-door.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for ln in lines:
        print(ln)
    return 0 if doc["word"] == "OPEN" else 3


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m xprompt.c3c4", description=__doc__.split("\n")[0] if __doc__ else None
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser(
        "window", help="the window check (after S1): known-bads on T1 / T2 under S1's margins"
    )
    w.add_argument("--t1", required=True)
    w.add_argument("--t2", required=True)
    w.add_argument(
        "--manifest", required=True, help="the chunk frames: Leg R's manifest (or xp-frames/1)"
    )
    w.add_argument("--margins", required=True)
    w.add_argument("--rules", required=True)
    w.add_argument("--out", required=True)
    w.add_argument(
        "--work", default=None, help="the synthesized runs' directory (under local-only)"
    )
    w.add_argument("--not-a-reading", action="store_true")
    w.set_defaults(func=cmd_window)
    p = sub.add_parser(
        "all", help="the pre-tag C1 probes, C3 and C4 in one command (not a reading)"
    )
    p.add_argument("--plan", required=True)
    p.add_argument("--rules", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_all)
    d = sub.add_parser(
        "s3door",
        help="the S3 door (card 18 O1, CN-13): KG1 and the known-bads through S3 on synthesized labels",
    )
    d.add_argument("--plan", required=True)
    d.add_argument("--rules", required=True)
    d.add_argument("--out", required=True)
    d.set_defaults(func=cmd_s3door)
    a = ap.parse_args(argv)
    return int(a.func(a))


if __name__ == "__main__":
    sys.exit(main())
