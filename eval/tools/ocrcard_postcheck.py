"""OCRCARD rater confinement checks (plan OCRCARD r4 section 8, row B2; owner rulings R-123-4, R-130-15). A SIBLING of
eval/tools/dotsfab/rater_postcheck.py: it IMPORTS the OI-608 frontmatter reader / pins and snapshot / compare and the
dotsfab wave compare (both tools stay byte-untouched — each is an instrument path of its own tagged PREREG) and pins the
two OCRCARD definitions (``ocrcard-judge`` for roles A / B, ``ocrcard-adjudicator`` for role C) instead.

    # before a leg: the UNTRACKED definition (R-123-4) is byte-equal to its committed template; Read + Write only;
    # model claude-opus-5-5 (R-130-15: the RATERS are Opus 5.5; reviews of the instrument stay Fable 5.1)
    python eval/tools/ocrcard_postcheck.py check-installed --name ocrcard-judge --installed .claude/agents/ocrcard-judge.md
    # around every WAVE of concurrent raters: one snapshot before, one compare after naming EVERY expected output
    python eval/tools/ocrcard_postcheck.py snapshot --watch <blind> --watch <key> --out <scratch>/pre-<wave>.json
    python eval/tools/ocrcard_postcheck.py compare --watch <same> --before <that json> --expect <output> [--expect ...]

CONTROLLER-OWNED PREFIXES (r6, lane OCRREFOLD; FOLLOWUPS F-s130-7): ``compare`` drops, from the MAIN-CHECKOUT half of the
comparison only (``git status --porcelain`` lines and tracked-file mtimes), the entries whose EVERY path lies under one of the
registered ``CONTROLLER_PREFIXES`` — directories the CONTROLLER writes while a confined wave is in flight (codesplit Row 3's
run root, the merge / gate records). Nothing else moves: the BLIND / KEY watched-dir check is unchanged; a porcelain line that
names any path outside the prefixes (a rename out of the checkout into a prefix included) or a quoted / unparseable path
fails closed; every excluded entry is COUNTED in the output (``controller_excluded``, report-only). The registry is a code
constant (no CLI widening; each entry is checked narrow by ``prefix_problems``); ``--strict-checkout`` compares with no
exclusion. Residual (named, not removed): a rater write INTO an excluded prefix is invisible to this belt, so the controller
commits only NAMED files there while a sitting runs (never ``git add <dir>``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

if str(Path(__file__).resolve().parent) not in sys.path:  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotsfab import rater_postcheck as DP  # noqa: E402
from oi608 import rater_postcheck as RP  # noqa: E402

PACK_DIR = Path(__file__).resolve().parents[1] / "packs" / "ocrcard"
TEMPLATES = {
    "ocrcard-judge": PACK_DIR / "ocrcard-judge.agent-template.md",
    "ocrcard-adjudicator": PACK_DIR / "ocrcard-adjudicator.agent-template.md",
}

#: F-s130-7: the registered controller-owned prefixes of the MAIN CHECKOUT — repo-relative directories strictly under
#: eval/reports/session-N/, each ending "/". A change here is a reviewed commit and a PREREG re-pin (this file is pinned).
CONTROLLER_PREFIXES: tuple[str, ...] = (
    "eval/reports/session-130/csrow3/",
    "eval/reports/session-130/merges/",
)
_PREFIX = re.compile(r"^eval/reports/session-\d+/(?:[A-Za-z0-9][A-Za-z0-9._-]*/)+$")


def prefix_problems(prefixes: tuple[str, ...]) -> list[str]:
    """[] when every entry is NARROW: a repo-relative directory strictly under eval/reports/session-N/, ending '/'."""
    return [
        f"not a narrow controller prefix: {p!r}"
        for p in prefixes
        if not _PREFIX.match(p) or ".." in p.split("/")
    ]


def porcelain_paths(line: str) -> list[str] | None:
    """The repo-relative path(s) a ``git status --porcelain`` (v1) line names, or None when the line is not parseable or a
    path is quoted (non-ASCII / special characters) — such a line is never excluded (fail closed)."""
    if len(line) < 4 or line[2] != " ":
        return None
    rest = line[3:]
    if '"' in rest:
        return None
    parts = rest.split(" -> ")
    if len(parts) > 2 or not all(parts):
        return None
    return parts


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path.startswith(p) for p in prefixes)


def _split_status(status: str, prefixes: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """(kept, dropped) porcelain lines: a line is dropped only when EVERY path it names is under a prefix."""
    kept: list[str] = []
    dropped: list[str] = []
    for ln in status.splitlines():
        ps = porcelain_paths(ln)
        if ps is not None and all(_under(x, prefixes) for x in ps):
            dropped.append(ln)
        else:
            kept.append(ln)
    return kept, dropped


def controller_view(snap: dict[str, Any], prefixes: tuple[str, ...]) -> dict[str, Any]:
    """The snapshot with the controller-owned main-checkout entries removed; the watched files are untouched."""
    kept, _dropped = _split_status(snap["git_status"], prefixes)
    return {
        **snap,
        "git_status": "\n".join(kept),
        "tracked_mtimes": {
            k: v for k, v in snap["tracked_mtimes"].items() if not _under(k, prefixes)
        },
    }


def compare_snapshots(
    before: dict[str, Any], after: dict[str, Any], expects: list[str], prefixes: tuple[str, ...]
) -> tuple[list[str], int]:
    """dotsfab ``compare_wave`` on the controller view of both snapshots -> (problems, number of distinct controller-owned
    PATHS whose status line or tracked mtime moved — report-only). With ``prefixes`` empty it is ``compare_wave`` on the
    raw snapshots."""
    bad = prefix_problems(prefixes)
    if bad:
        return bad, 0
    _kb, drop_b = _split_status(before["git_status"], prefixes)
    _ka, drop_a = _split_status(after["git_status"], prefixes)
    bt, at = before["tracked_mtimes"], after["tracked_mtimes"]
    moved = {p for ln in set(drop_b) ^ set(drop_a) for p in porcelain_paths(ln) or []}
    moved |= {k for k in set(bt) | set(at) if _under(k, prefixes) and bt.get(k) != at.get(k)}
    excluded = len(moved)
    problems = DP.compare_wave(
        controller_view(before, prefixes), controller_view(after, prefixes), expects
    )
    return problems, excluded


def snapshot(watch: list[Path], repo: Path = RP.REPO) -> dict[str, Any]:
    """The OI-608 snapshot (main-checkout git status + tracked mtimes + every watched file), unfiltered."""
    return RP.snapshot(watch, repo=repo)


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def definition_problems(text: str, name: str) -> list[str]:
    """The OI-608 pins (exactly name / description / tools / model; tools Read + Write; model claude-opus-5-5; explicit-only
    description) under the OCRCARD name; [] = sound."""
    if name not in TEMPLATES:
        return [f"unknown definition name {name!r}"]
    problems = [p for p in RP.definition_problems(text) if p != "name is not oi608-rater"]
    try:
        fm = RP.frontmatter(text)
    except ValueError:
        return problems
    if fm.get("name") != name:
        problems.append(f"name is not {name}")
    return problems


def check_installed(installed: Path, name: str) -> dict[str, Any]:
    tpl = TEMPLATES[name]
    problems = (
        definition_problems(installed.read_text(encoding="utf-8"), name)
        if installed.is_file()
        else ["not installed"]
    )
    if installed.is_file() and _sha(installed) != _sha(tpl):
        problems.append("installed copy is not byte-equal to the committed template")
    return {
        "name": name,
        "installed_sha256": _sha(installed) if installed.is_file() else None,
        "template_sha256": _sha(tpl),
        "problems": problems,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ocrcard-postcheck", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ci = sub.add_parser("check-installed")
    ci.add_argument("--installed", required=True)
    ci.add_argument("--name", required=True, choices=sorted(TEMPLATES))
    sn = sub.add_parser("snapshot")
    sn.add_argument("--watch", action="append", required=True)
    sn.add_argument("--out", required=True)
    cp = sub.add_parser("compare")
    cp.add_argument("--watch", action="append", required=True)
    cp.add_argument("--before", required=True)
    cp.add_argument("--expect", action="append", required=True)
    cp.add_argument(
        "--strict-checkout",
        action="store_true",
        help="compare the main checkout with NO controller-prefix exclusion",
    )
    a = ap.parse_args(argv)
    if a.cmd == "check-installed":
        res = check_installed(Path(a.installed), a.name)
        print(json.dumps(res, sort_keys=True))
        return 1 if res["problems"] else 0
    if a.cmd == "snapshot":
        Path(a.out).write_text(json.dumps(snapshot([Path(w) for w in a.watch])), encoding="utf-8")
        return 0
    before = json.loads(Path(a.before).read_text(encoding="utf-8"))
    expects = [str(Path(e).resolve()) for e in a.expect]
    if len(set(expects)) != len(expects):
        ap.error("--expect names a file twice")
    prefixes = () if a.strict_checkout else CONTROLLER_PREFIXES
    problems, excluded = compare_snapshots(
        before, snapshot([Path(w) for w in a.watch]), expects, prefixes
    )
    print(
        json.dumps(
            {
                "problems": problems,
                "expect_n": len(expects),
                "controller_excluded": excluded,
                "controller_prefixes": len(prefixes),
            },
            sort_keys=True,
        )
    )
    return 1 if problems else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
