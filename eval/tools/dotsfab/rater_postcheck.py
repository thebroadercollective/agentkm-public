"""dotsfab sitting — the controller's confinement checks (plan dotsfab r2 section 5; owner ruling R-123-4). A SIBLING of
eval/tools/oi608/rater_postcheck.py that IMPORTS its frontmatter reader and its snapshot / compare, and pins the
dotsfab-rater name and template instead of the OI-608 ones.

Why a sibling, not ``--template/--name`` options on the OI-608 tool (the plan's first route): ``eval/tools/oi608`` is an
``instrument_paths`` entry of the TAGGED OI-608 v1.1 PREREG, and ``score_heldout.py`` refuses when any instrument path
differs between the tag and HEAD (``heldout_common.prereg_tag_refusal``) — editing the OI-608 tool would void every
later OI-608 scorer run. So the OI-608 bytes stay untouched and this module reuses them by import.

    # before the sitting: the UNTRACKED definition (R-123-4) is byte-equal to the committed template, Read + Write only
    python eval/tools/dotsfab/rater_postcheck.py check-installed --installed .claude/agents/dotsfab-rater.md
    # around EVERY batch dispatch: snapshot, dispatch the rater, then compare — watching the blind dir, the key dir and
    # the run root (three SEPARATE directories); the record is named <rater>-<batch>.json for the scorer
    python eval/tools/dotsfab/rater_postcheck.py snapshot --watch <blind> --watch <key dir> --watch <run root> \
        --out <scratch>/pre-<rater>-<batch>.json
    python eval/tools/dotsfab/rater_postcheck.py compare --watch <same three> --before <that json> \
        --expect <blind>/<the rater's output dir>/<rater>-<batch>.json > <postcheck dir>/<rater>-<batch>.json
    # a WAVE of concurrent raters (session 127): ONE snapshot before the wave, ONE compare after it naming EVERY output of
    # the wave (repeatable --expect); the changed set must EQUAL the expected set; the record is copied to each
    # <rater>-<batch>.json of the wave. One --expect is the OI-608 single-file rule unchanged (its record is
    # {"problems": [...]} byte for byte). Residual (not detectable by a set check): a rater writing ANOTHER wave
    # member's expected file, whether or not that member also writes it — the serial form catches the member-silent case,
    # the wave form cannot (Fable r4 MAJOR-1). Bounded by the random, unlisted name of every other rater's output dir (Read +
    # Write only: no listing); the controller also checks every member's COUNTS hand-back (rows rated == its batch size).
    # A failed wave compare re-rates EVERY batch of the wave by fresh agents under a NEW snapshot (all counted re-rated);
    # their records overwrite the copied failed ones.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotsfab import common as C  # noqa: E402
from oi608 import rater_postcheck as RP  # noqa: E402

TEMPLATE = C.TEMPLATE_PATH
NAME = C.RATER_NAME


def definition_problems(text: str) -> list[str]:
    """The OI-608 pins (keys, tools, model, explicit-only description) with the dotsfab-rater name; [] = sound."""
    problems = [p for p in RP.definition_problems(text) if p != "name is not oi608-rater"]
    try:
        fm = RP.frontmatter(text)
    except ValueError:
        return problems
    if fm.get("name") != NAME:
        problems.append(f"name is not {NAME}")
    return problems


def check_installed(installed: Path, template: Path = TEMPLATE) -> dict[str, object]:
    problems = (
        definition_problems(installed.read_text(encoding="utf-8"))
        if installed.is_file()
        else ["not installed"]
    )
    if installed.is_file() and C.sha256_file(installed) != C.sha256_file(template):
        problems.append("installed copy is not byte-equal to the committed template")
    return {
        "installed_sha256": C.sha256_file(installed) if installed.is_file() else None,
        "template_sha256": C.sha256_file(template),
        "problems": problems,
    }


def compare_wave(before: dict[str, Any], after: dict[str, Any], expects: list[str]) -> list[str]:
    """RP.compare generalised to a set of expected rating files; with one expect it returns exactly RP.compare's list."""
    if len(expects) == 1:
        return RP.compare(before, after, expects[0])
    problems = []
    if before["git_status"] != after["git_status"]:
        problems.append("main checkout git status changed")
    moved = [k for k, v in after["tracked_mtimes"].items() if before["tracked_mtimes"].get(k) != v]
    if moved or set(before["tracked_mtimes"]) != set(after["tracked_mtimes"]):
        problems.append(f"tracked files touched: {len(moved)}")
    b, a = before["watched_files"], after["watched_files"]
    changed = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    if changed != sorted(str(Path(e).resolve()) for e in expects):
        problems.append(
            f"watched change set != the {len(expects)} expected rating files ({len(changed)} changed)"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dotsfab-rater-postcheck", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ci = sub.add_parser("check-installed")
    ci.add_argument("--installed", required=True)
    sn = sub.add_parser("snapshot")
    sn.add_argument("--watch", action="append", required=True)
    sn.add_argument("--out", required=True)
    cp = sub.add_parser("compare")
    cp.add_argument("--watch", action="append", required=True)
    cp.add_argument("--before", required=True)
    cp.add_argument("--expect", action="append", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "check-installed":
        res = check_installed(Path(args.installed))
        print(json.dumps(res))
        return 1 if res["problems"] else 0
    if args.cmd == "snapshot":
        Path(args.out).write_text(
            json.dumps(RP.snapshot([Path(w) for w in args.watch])), encoding="utf-8"
        )
        return 0
    before = json.loads(Path(args.before).read_text(encoding="utf-8"))
    expects = [str(Path(e).resolve()) for e in args.expect]
    if len(set(expects)) != len(expects):
        ap.error("--expect names a file twice")
    problems = compare_wave(before, RP.snapshot([Path(w) for w in args.watch]), args.expect)
    record: dict[str, Any] = {"problems": problems}
    if len(expects) > 1:
        record["expect_n"] = len(expects)
    print(json.dumps(record))
    return 1 if problems else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
