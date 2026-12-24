"""``python -m sensproof <verb>`` (PYTHONPATH=$PWD/src:$PWD/eval/tools). Zero model calls, no database.

run --spec S.toml [--workers N] [--out DIR]
      run the proof the spec declares; print every SENSPROOF-VARIANT line, the parameter split, the inputs' hashes and
      the proof line (and, only for a PROVEN line, the interim SENSPROOF-WORLD lines, SENS.12); ``--out`` (a new
      directory) also keeps proof.out and proof.json. Exit 0 PROVEN, 1 NOT-PROVEN / SIZING-ONLY, 2 refused.
verify --spec S.toml --line PATH#KEY [--workers N]
      the reviewer's re-run (SENS.10): re-run the spec and compare the new proof line with the cited one, field by
      field (the tool hash is reported, not compared). Exit 0 agrees, 1 differs, 2 refused.
check-line --line PATH#KEY | --text "SENSPROOF ..."
      re-derive the PROVEN rule from a printed line (the lint's view). Exit 0 stands, 1 does not, 2 unparsable.
size-rate --good G --bad B (--bar X [--direction low|high] | --rule PATH.py:FUNCTION) [--n N] [--n-max M]
          [--deff D] [--case C] [--words PASS/FAIL]
      SIZING by exact binomial: P per world at n and the n floor (stage=sizing; never a proof).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from sensproof import engine, exact
from sensproof.line import LineError, parse_line, recheck
from sensproof.spec import SpecError, load


def _key_line(ref: str) -> str:
    path, sep, key = ref.partition("#")
    if not sep or not key:
        raise SpecError(f"--line wants PATH#KEY, got {ref!r}")
    lines = [
        ln
        for ln in Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
        if key in ln
    ]
    if len(lines) != 1:
        raise SpecError(f"key {key!r} matches {len(lines)} lines of {path} (exactly one)")
    return lines[0]


def cmd_run(a: argparse.Namespace) -> int:
    spec = load(a.spec)
    out = Path(a.out) if a.out else None
    if out is not None and (out / "proof.out").exists():
        raise SpecError(f"{out}/proof.out exists: a fresh --out only")
    res = engine.run(spec, a.workers)
    text = "\n".join(res.lines) + "\n"
    sys.stdout.write(text)
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        (out / "proof.out").write_text(text, encoding="utf-8")
        (out / "proof.json").write_text(
            json.dumps(res.record, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
    return 0 if res.verdict == "PROVEN" else 1


def cmd_verify(a: argparse.Namespace) -> int:
    cited = parse_line(_key_line(a.line))
    spec = load(a.spec)
    res = engine.run(spec, a.workers)
    new = parse_line(res.proof_line)
    keys = sorted((set(cited.fields) | set(new.fields)) - {"tool"})
    diffs = [k for k in keys if cited.fields.get(k) != new.fields.get(k)]
    tool_note = (
        "same"
        if cited.fields.get("tool") == new.fields.get("tool")
        else (f"{cited.fields.get('tool')}->{new.fields.get('tool')}")
    )
    agrees = not diffs
    print(res.proof_line)
    print(
        f"SENSPROOF-VERIFY case={spec.case} cited={a.line} agrees={'yes' if agrees else 'no'} "
        f"diffs=[{','.join(diffs)}] tool={tool_note} verdict={new.fields.get('verdict')}"
    )
    return 0 if agrees else 1


def cmd_check_line(a: argparse.Namespace) -> int:
    text = a.text if a.text else _key_line(a.line)
    try:
        pl = parse_line(text)
    except LineError as e:
        print(f"SENSPROOF-CHECK unparsable: {e}")
        return 2
    probs = recheck(pl)
    print(
        f"SENSPROOF-CHECK case={pl.fields.get('case')} stands={'yes' if not probs else 'no'} problems={len(probs)}"
    )
    for p in probs:
        print(f"  - {p}")
    return 0 if not probs else 1


def cmd_size_rate(a: argparse.Namespace) -> int:
    wg, _, wb = a.words.partition("/")
    if not wg or not wb:
        raise SpecError("--words wants GOODWORD/BADWORD")
    if a.rule:
        path, _, fn = a.rule.rpartition(":")
        rule = engine.load_rule_function(Path(path), fn)
        rule_text = f"{Path(path).name}:{fn}:{engine.sha16_file(Path(path))}"
        bar_text = "in-rule" if a.bar is None else f"{a.bar:g}"
    else:
        if a.bar is None:
            raise SpecError(
                "size-rate needs --bar (the built-in bar rule) or --rule PATH.py:FUNCTION"
            )
        rule = exact.bar_rule(a.bar, a.direction)
        rule_text = f"builtin-bar-{a.direction}"
        bar_text = f"{a.bar:g}"
    if a.bar is not None and not (min(a.good, a.bad) < a.bar < max(a.good, a.bad)):
        print(
            f"SENSPROOF-SIZING WARNING bar {a.bar:g} is not strictly between good {a.good:g} and bad {a.bad:g} "
            "(SENS.02, SENS.05)"
        )
    print(
        exact.sizing_line(
            a.case, a.good, a.bad, bar_text, rule_text, a.n, a.n_max, a.deff, rule, wg, wb
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="sensproof", description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--spec", required=True)
    r.add_argument("--workers", type=int, default=None)
    r.add_argument("--out", default=None)
    v = sub.add_parser("verify")
    v.add_argument("--spec", required=True)
    v.add_argument("--line", required=True)
    v.add_argument("--workers", type=int, default=None)
    c = sub.add_parser("check-line")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--line")
    g.add_argument("--text")
    s = sub.add_parser("size-rate")
    s.add_argument("--good", type=float, required=True)
    s.add_argument("--bad", type=float, required=True)
    s.add_argument("--bar", type=float, default=None)
    s.add_argument("--direction", choices=("low", "high"), default="low")
    s.add_argument("--rule", default=None)
    s.add_argument("--n", type=int, default=None)
    s.add_argument("--n-max", type=int, default=1000)
    s.add_argument("--deff", type=float, default=1.0)
    s.add_argument("--case", default="sizing")
    s.add_argument("--words", default="PASS/FAIL")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        if a.cmd == "run":
            return cmd_run(a)
        if a.cmd == "verify":
            return cmd_verify(a)
        if a.cmd == "check-line":
            return cmd_check_line(a)
        return cmd_size_rate(a)
    except (SpecError, LineError, OSError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
