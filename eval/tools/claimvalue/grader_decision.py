"""PREREG-cv Rev 3.1 — the R-136-21 GRADER DECISION, read mechanically off the registered C4 re-run's output (Fable A1R3 r2
MAJOR-1: no hand transcription between the simulation and ``grader.select_grader``). Pure; no model calls, no DB.

Input: one or two outputs of eval/reports/session-136/lanes/a1r3/c4/a1r3_c4_action.py. From each it takes the two "sigma"
cells at n 80 (``A1R3-C4A label=<L> sigma n=80 case=known-better|known-worse ...``), rebuilds each cell's EXACT
per-verdict table from the line's ``| counts KEEP:k,CUT:c,CUT-HARM:h,INCONCLUSIVE:i`` (count / reps), and hands the two
tables to ``grader.select_grader`` (which builds the ACTION reading itself, R-136-26). It REFUSES (exit 3) an output whose
INPUTS line is not at the Rev 3 alphas with the ACTION floor metric, a missing or duplicated sigma cell, an n other than
80, counts that do not sum to reps, an Opus miss with no --fable output, an --opus output byte-identical to the --fable
output, or (with --expect-opus-label L) an --opus output whose sigma cells carry a label other than L (Fable A1R3 r3
MINOR-1: the Fable-graded STORE-D output fed on the Opus side must not decide).

Prints ONE keyed decision line:
  A1R3-GRADER-DECISION opus=<label>:<MEETS|BELOW> fable=<label>:<MEETS|BELOW>|absent -> <opus-5-5|fable-5-1|OWNER-RE-ASK>
usage: python -m claimvalue.grader_decision --opus <a1r3_c4_action.out> [--fable <a1r3_c4_action.out>]
                                            [--expect-opus-label STORE-W-opus]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from claimvalue import grader as gr

CELL = "sigma"
N_RULED = 80
LINE_RE = re.compile(
    r"^A1R3-C4A label=(?P<label>\S+) (?P<cell>\S+) n=(?P<n>\d+) case=(?P<case>known-better|known-worse) "
    r"reps=(?P<reps>\d+) .* \| counts KEEP:(?P<KEEP>\d+),CUT:(?P<CUT>\d+),CUT-HARM:(?P<HARM>\d+),"
    r"INCONCLUSIVE:(?P<INC>\d+)$"
)
INPUTS_NEEDLES = ("verdict(alpha_keep=0.0125, alpha_harm=0.0125)", "floor metric=ACTION (R-136-26)")


class DecisionRefused(ValueError):
    """The C4 output cannot carry a grader decision (wrong alphas / metric, missing cell, bad counts, ...)."""


def read_tables(text: str) -> tuple[str, gr.Tables]:
    lines = text.splitlines()
    inputs = [ln for ln in lines if ln.startswith("A1R3-C4A-INPUTS ")]
    if len(inputs) != 1 or not all(x in inputs[0] for x in INPUTS_NEEDLES):
        raise DecisionRefused(
            f"need exactly one A1R3-C4A-INPUTS line carrying {INPUTS_NEEDLES}; got {len(inputs)}"
        )
    found: dict[str, tuple[str, dict[str, float]]] = {}
    for ln in lines:
        m = LINE_RE.match(ln)
        if not m or m["cell"] != CELL:
            continue
        if int(m["n"]) != N_RULED:
            raise DecisionRefused(f"sigma cell at n={m['n']}, the ruled n is {N_RULED}")
        if m["case"] in found:
            raise DecisionRefused(f"duplicate sigma {m['case']} line")
        reps = int(m["reps"])
        counts = {
            "KEEP": int(m["KEEP"]),
            "CUT": int(m["CUT"]),
            "CUT-HARM": int(m["HARM"]),
            "INCONCLUSIVE": int(m["INC"]),
        }
        if sum(counts.values()) != reps or reps <= 0:
            raise DecisionRefused(f"counts {counts} do not sum to reps {reps}")
        found[m["case"]] = (m["label"], {v: c / reps for v, c in counts.items()})
    if set(found) != {"known-better", "known-worse"}:
        raise DecisionRefused(f"need both sigma n=80 cells, found {sorted(found)}")
    labels = {found[c][0] for c in found}
    if len(labels) != 1:
        raise DecisionRefused(f"the two sigma cells carry different labels {sorted(labels)}")
    return labels.pop(), (found["known-better"][1], found["known-worse"][1])


def decide(opus_text: str, fable_text: str | None, *, expect_opus_label: str | None = None) -> str:
    if fable_text is not None and opus_text == fable_text:
        raise DecisionRefused(
            "--opus and --fable are the same bytes: one output cannot be both graders' reading"
        )
    o_label, o_tab = read_tables(opus_text)
    if expect_opus_label is not None and o_label != expect_opus_label:
        raise DecisionRefused(
            f"--opus sigma cells carry label {o_label!r}, expected {expect_opus_label!r}"
        )
    o_ok = gr.C4Reading.from_verdict_probs(*o_tab).passes_floor()
    f_part = "absent"
    f_tab = None
    if fable_text is not None:
        f_label, f_tab = read_tables(fable_text)
        f_ok = gr.C4Reading.from_verdict_probs(*f_tab).passes_floor()
        f_part = f"{f_label}:{'MEETS' if f_ok else 'BELOW'}"
    if not o_ok and f_tab is None:
        raise DecisionRefused(
            "Opus BELOW the floor and no --fable output: the fallback needs its own reading"
        )
    decision = gr.select_grader(o_tab, fable=f_tab)
    return f"A1R3-GRADER-DECISION opus={o_label}:{'MEETS' if o_ok else 'BELOW'} fable={f_part} -> {decision}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--opus", type=Path, required=True)
    ap.add_argument("--fable", type=Path, default=None)
    ap.add_argument("--expect-opus-label", default=None)
    a = ap.parse_args(argv)
    try:
        print(
            decide(
                a.opus.read_text(),
                a.fable.read_text() if a.fable else None,
                expect_opus_label=a.expect_opus_label,
            )
        )
    except DecisionRefused as e:
        print(f"A1R3-GRADER-DECISION REFUSED: {e}")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
