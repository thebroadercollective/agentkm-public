"""M12 KIT command line (B3; CONTRACT-S3A section 6). ``python -m m12kit <verb>``; prints counts and words only;
exit 0 done, 2 refused (a door: nothing written), 3 a STOP (an owner question, a hold, a stop rule, a CLOSED door).

  pins                               the pin table checked (pins.check)
  rubric       --run R               B1: local-only/frozen/rubric-m12.txt, once
  freeze       --run R               B2's plants, then B1's units.json and freeze.json, once
  stage-canary --run R               G0-G5; per language one canary shard, slots 1 and 2 (the spend line printed first)
  collect      --run R               B2's fold (refused line classes, owed re-issues and third reads, EXHAUSTED)
  meter        --run R --transcripts DIR [DIR ...]   the meter of record over every staged prompt (G5's input)
  stage-third  --run R               G0-G5; the third reads the D-1389 trigger owes
  stage-reissue --run R              G0-G5; the re-issues owed per slot
  consolidate  --run R               B2's label file (labels/labels.json) and the known-answer check (N7)
  canary-check --run R               G6 L3-C: the canary's T_nn printed; under 0.10 in en or ru OQ-L3 and the HOLD;
                                     the known answers (A-5); an unreadable T_nn's marker (A-21); G1 on a real root
  size         --run R               G7: n fixed once from the canary's measured values (OQ-M12 under the minimum),
                                     only on the canary's state re-read from its files (F-M1 (a)-(e))
  stage-main   --run R               G0-G7 and F-M1 (a)-(e), n fixed after this canary-check; the main read at n
  score        --run R               m12.json, s3.json (the pinned scorer and decide_s3), headroom.json (L3-H); G1
                                     on a real root (F-m10)
  door         --out D               G3: the kit door into an empty D (KIT-DOOR.txt)
  verify-installed                   G4: the installed reader type equals the kit's copy; Read, Write; Opus 5.6
  rehearse     --root R [--case agree|splits|malformed|plants-miss|tnn-low|spend-stop|xc3-...]
  xc3-arms     --run R [--arm A=DIR ...] [--absent A=WHY ...] [--search DIR]   an xc3 names round's arms config, once
An xc3 names round's root (its XC3-ARMS.json; m12kit.xc3, DESIGN-XC3 2.8) runs the same verbs with its own doors (G5
prints, G6 / G7 off); its ``score`` is the names scorer (eval/tools/xc3/names.py). Its four stage verbs take
``--unit-items N`` (the per-unit item allowance: default 160, refused above 256; controller D-1530 (c), D-1531 m1);
the M12 round's stage verbs refuse it.
The run root R is the real one (common.RUN; every stage verb then needs the controller's GO, G0) or a rehearsal root
(its REHEARSAL mark). Rule IDs: LANE.04, LANE.05, LANE.09, LANE.14, LANE.16, EVAL.10, OWN.01.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from m12kit import common as K
from m12kit import gates as G

VERBS = (
    "pins",
    "rubric",
    "freeze",
    "stage-canary",
    "collect",
    "meter",
    "stage-third",
    "stage-reissue",
    "consolidate",
    "canary-check",
    "size",
    "stage-main",
    "score",
    "door",
    "verify-installed",
    "rehearse",
    "xc3-arms",
)
RUN_VERBS = frozenset(VERBS) - {"pins", "door", "verify-installed", "rehearse"}


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python -m m12kit",
        description=(__doc__ or "").split("\n\n")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("verb", choices=VERBS)
    ap.add_argument("--run", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--root", type=Path)
    ap.add_argument("--transcripts", type=Path, nargs="+", default=[])
    ap.add_argument("--arm", action="append", default=[], metavar="LABEL=DIR")
    ap.add_argument("--absent", action="append", default=[], metavar="LABEL=WHY")
    ap.add_argument("--search", type=Path)
    ap.add_argument("--unit-items", type=int, default=None, metavar="N")
    from m12kit.rehearse import CASES
    from m12kit.rehearse_xc3 import XC3_CASES

    ap.add_argument("--case", choices=sorted([*CASES, *XC3_CASES]))
    return ap


def _say(lines: Sequence[str]) -> None:
    for ln in lines:
        print(ln)


def dispatch(a: argparse.Namespace, env: G.Env) -> int:
    """One verb; returns its exit code (a refusal or a STOP is raised to ``main``)."""
    if a.unit_items is not None and not a.verb.startswith("stage-"):
        raise K.Refused("--unit-items is a stage verb's value (an xc3 round's per-unit allowance)")
    if a.verb == "pins":
        from m12kit import pins

        probs = pins.check()
        if probs:
            raise K.Refused("PINS: " + "; ".join(probs))
        print("PINS OK")
        return 0
    if a.verb == "verify-installed":
        probs = env.installed_check()
        if probs:
            raise K.Refused("G4 READER: " + "; ".join(probs))
        print(
            f"VERIFY-INSTALLED OK: {G.READER_TYPE} installed byte-equal to the kit's copy; tools Read, Write; model "
            f"{G.READER_MODEL}"
        )
        return 0
    if a.verb == "door":
        if a.out is None:
            raise K.Refused("door needs --out D (an empty directory)")
        from m12kit import door

        word, lines = door.run(a.out, kit=env.kit, git=env.git)
        _say(lines)
        return 0 if word == "OPEN" else 3
    if a.verb == "rehearse":
        if a.root is None:
            raise K.Refused("rehearse needs --root R")
        from m12kit import rehearse

        ok, lines = rehearse.run(a.root, [a.case] if a.case else None, env)
        _say(lines)
        return 0 if ok else 3
    if a.run is None:
        raise K.Refused(f"{a.verb} needs --run R")
    run = Path(a.run)
    if a.verb == "xc3-arms":
        from m12kit import xc3

        def pairs(xs: Sequence[str], what: str) -> dict[str, str]:
            out: dict[str, str] = {}
            for x in xs:
                k, sep, v = x.partition("=")
                if not sep or not k or not v:
                    raise K.Refused(f"xc3-arms: --{what} takes LABEL=VALUE")
                out[k] = v
            return out

        _say(
            xc3.write_arms(
                run,
                assign={k: Path(v) for k, v in pairs(a.arm, "arm").items()},
                absent=pairs(a.absent, "absent"),
                search=a.search if a.search is not None else xc3.SEARCH_DEFAULT,
            )
        )
        return 0
    if (
        not a.verb.startswith("stage-") and a.verb != "score"
    ):  # the stage verbs and score print it themselves
        _say(G.rehearsal_note(run))  # A-18
    if a.verb == "rubric":
        _say(G.rubric(run, env))
        return 0
    if a.verb == "freeze":
        _say(G.freeze(run, env))
        return 0
    if a.verb in ("stage-canary", "stage-main", "stage-third", "stage-reissue"):
        if a.verb == "stage-canary":
            lines, out = G.stage_canary(run, env, a.unit_items)
        elif a.verb == "stage-main":
            lines, out = G.stage_main(run, env, a.unit_items)
        else:
            lines, out = G.stage_owed(run, env, a.verb.split("-", 1)[1], a.unit_items)
        _say([*lines, *G.stage_lines(out)])
        return 0
    if a.verb == "collect":
        f, lines = G.collect(run, env)
        _say(lines)
        if f.get("stop"):
            print(
                "STOP: EXHAUSTED items (a re-issue already read): to the controller",
                file=sys.stderr,
            )
            return 3
        return 0
    if a.verb == "meter":
        ok, lines = G.meter(run, env, a.transcripts)
        _say(lines)
        return 0 if ok else 3
    if a.verb == "consolidate":
        _doc, lines = G.consolidate(run, env)
        _say(lines)
        return 0
    if a.verb == "canary-check":
        from m12kit import canary

        _doc, lines, held = canary.check(run, env)
        _say(lines)
        return 3 if held else 0
    if a.verb == "size":
        _say(G.fix_size(run, env))
        return 0
    if a.verb == "score":
        from m12kit import headroom, score, xc3

        if xc3.is_xc3(
            run
        ):  # DESIGN-XC3 2.8: the names scorer (its regression door and the known answers first)
            if not K.is_rehearsal(run):
                xc3.g1_pins(run, env.git, env.pins_check)
            from xc3 import names

            _o, lines, rc = names.score_round(run)
            _say(lines)
            return rc

        if not K.is_rehearsal(
            run
        ):  # F-m10: pins, clean tree and the PREREG tag before a reading of record
            G.g1_pins(env.git, env.pins_check)
        _m, _s3, lines = score.score(run)
        _h, hl = headroom.run(run)
        _say([*lines, *hl])
        return 0
    raise K.Refused(f"unknown verb {a.verb}")  # pragma: no cover - argparse's choices


def main(argv: Sequence[str] | None = None, env: G.Env | None = None) -> int:
    a = _parser().parse_args(list(argv) if argv is not None else None)
    from xprompt import c3c4 as C
    from xprompt import margins as MG
    from xprompt import synth as SY

    try:
        return dispatch(a, env if env is not None else G.Env())
    except G.Stop as exc:
        print(f"STOP: {exc}", file=sys.stderr)
        return 3
    except K.Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    except (MG.Refused, C.C3C4Refused, SY.SynthRefused, OSError, ValueError, KeyError) as exc:
        print(f"REFUSED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
