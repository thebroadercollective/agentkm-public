"""OI-608 (d) rating sitting — the controller's confinement checks (plan OI608WIRE 3d; r4 review MINOR-3 (c)/(d); owner
ruling R-123-4). Counts and shas only; reads no rating content.

    # before the sitting: the UNTRACKED definition (R-123-4) is byte-equal to the committed template, Read + Write only
    python eval/tools/oi608/rater_postcheck.py check-installed --installed .claude/agents/oi608-rater.md
    # around EVERY batch dispatch (MINOR-3 (c)): snapshot, dispatch the rater, then compare. --watch the blind dir, the
    # key dir and the run root (session-125 r1 review MAJOR-2: all three are separate directories now)
    python eval/tools/oi608/rater_postcheck.py snapshot --watch <blind dir> --watch <key dir> --watch <run root> \
        --out <scratch>/pre-<rater>-<batch>.json
    python eval/tools/oi608/rater_postcheck.py compare  --watch <same three> --before <that json> \
        --expect <blind dir>/<the rater's output dir>/<rater>-<batch>.json

``snapshot`` records (i) ``git status --porcelain --untracked-files=all`` of the main checkout, (ii) every TRACKED file's
mtime there, (iii) every file under every watched directory with its size and mtime (keyed by absolute path).
``compare`` re-reads all three and exits 1 unless the ONLY change anywhere is the one expected rating file appearing
(or changing) — a miss means that batch is re-rated by a fresh agent and counted (the plan's rule). It sees WRITES
only; a READ is bounded by the tool list (Read + Write — no Bash / Glob, so no directory listing) and by the random,
unlisted names of the key dir and of the other rater's output dir (MAJOR-2). The Write tool cannot be path-limited by an
agent definition, so this post-check is the enforcement of the output path; the tool LIST is enforced by the harness,
and ``check-installed`` re-reads it from the installed file before the first dispatch.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
TEMPLATE = REPO / "eval" / "packs" / "oi608" / "oi608-rater.agent-template.md"
ALLOWED_KEYS = frozenset({"name", "description", "tools", "model"})
REQUIRED_TOOLS = frozenset({"Read", "Write"})
MODEL = "claude-opus-5-5"
PROACTIVE_PHRASES = ("use proactively", "proactive", "whenever", "automatically")


def frontmatter(text: str) -> dict[str, str]:
    """The YAML frontmatter of an agent definition as a flat mapping (the harness reads YAML; this parser accepts only
    flat `key: value` lines and REFUSES anything else, so a nested or list-valued key cannot slip past the pins)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("no frontmatter")
    out: dict[str, str] = {}
    for ln in lines[1:]:
        if ln.strip() == "---":
            return out
        if not ln.strip():
            continue
        key, sep, value = ln.partition(":")
        if not sep or ln[:1].isspace() or not key.strip():
            raise ValueError("frontmatter line is not a flat 'key: value'")
        if key.strip() in out:
            raise ValueError(f"duplicate key {key.strip()!r}")
        out[key.strip()] = value.strip()
    raise ValueError("unterminated frontmatter")


def definition_problems(text: str) -> list[str]:
    """Every pin the rater definition must meet (3d + MINOR-3 (b) and its appendix); [] = sound."""
    try:
        fm = frontmatter(text)
    except ValueError as exc:
        return [str(exc)]
    problems = []
    if frozenset(fm) != ALLOWED_KEYS:
        problems.append(
            f"keys {sorted(fm)} != {sorted(ALLOWED_KEYS)} (tools absent grants ALL tools; no other key)"
        )
    if fm.get("name") != "oi608-rater":
        problems.append("name is not oi608-rater")
    tools = frozenset(t.strip() for t in fm.get("tools", "").split(",") if t.strip())
    if tools != REQUIRED_TOOLS:
        problems.append(f"tools {sorted(tools)} != {sorted(REQUIRED_TOOLS)}")
    if fm.get("model") != MODEL:
        problems.append(f"model {fm.get('model')!r} != {MODEL!r} (the owner's floor, full id)")
    desc = fm.get("description", "").lower()
    if "only" not in desc or "explicit" not in desc:
        problems.append("description does not say it is dispatched only explicitly")
    if any(p in desc for p in PROACTIVE_PHRASES):
        problems.append("description carries proactive-trigger phrasing")
    return problems


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(watch: Path | list[Path], repo: Path = REPO) -> dict[str, Any]:
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    tracked = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, text=True, check=True
    ).stdout.split("\0")
    mtimes = {}
    for rel in tracked:
        if rel and (repo / rel).is_file():
            mtimes[rel] = (repo / rel).stat().st_mtime_ns
    dirs = [watch] if isinstance(watch, Path) else list(watch)
    files = {
        str(p.resolve()): [p.stat().st_size, p.stat().st_mtime_ns]
        for d in dirs
        for p in sorted(Path(d).rglob("*"))
        if p.is_file()
    }
    return {"git_status": status, "tracked_mtimes": mtimes, "watched_files": files}


def compare(before: dict[str, Any], after: dict[str, Any], expect: str) -> list[str]:
    problems = []
    if before["git_status"] != after["git_status"]:
        problems.append("main checkout git status changed")
    moved = [k for k, v in after["tracked_mtimes"].items() if before["tracked_mtimes"].get(k) != v]
    if moved or set(before["tracked_mtimes"]) != set(after["tracked_mtimes"]):
        problems.append(f"tracked files touched: {len(moved)}")
    b, a = before["watched_files"], after["watched_files"]
    changed = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    if changed != [str(Path(expect).resolve())]:
        problems.append(f"watched changes {len(changed)} != exactly the expected rating file")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-rater-postcheck", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ci = sub.add_parser("check-installed")
    ci.add_argument("--installed", required=True)
    sn = sub.add_parser("snapshot")
    sn.add_argument("--watch", action="append", required=True)
    sn.add_argument("--out", required=True)
    cp = sub.add_parser("compare")
    cp.add_argument("--watch", action="append", required=True)
    cp.add_argument("--before", required=True)
    cp.add_argument("--expect", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "check-installed":
        inst = Path(args.installed)
        problems = (
            definition_problems(inst.read_text(encoding="utf-8"))
            if inst.is_file()
            else ["not installed"]
        )
        if inst.is_file() and _sha(inst) != _sha(TEMPLATE):
            problems.append("installed copy is not byte-equal to the committed template")
        print(
            json.dumps(
                {
                    "installed_sha256": _sha(inst) if inst.is_file() else None,
                    "template_sha256": _sha(TEMPLATE),
                    "problems": problems,
                }
            )
        )
        return 1 if problems else 0
    if args.cmd == "snapshot":
        Path(args.out).write_text(
            json.dumps(snapshot([Path(w) for w in args.watch])), encoding="utf-8"
        )
        return 0
    before = json.loads(Path(args.before).read_text(encoding="utf-8"))
    problems = compare(before, snapshot([Path(w) for w in args.watch]), args.expect)
    print(json.dumps({"problems": problems}))
    return 1 if problems else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
