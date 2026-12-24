"""BR5 — the four figure-pilot agent-type TEMPLATES and their install check (plan PLAN.txt r4 section 7b BR5; R-123-4: the
live definitions are NOT tracked — the controller installs them UNTRACKED under .claude/agents/<name>.md from the committed
templates at session start, checks them with ``check-installed``, and checks registration; a new type registers at the
next SESSION START).

PINS per template: flat frontmatter with exactly name / description / tools / model; tools = Read, Write (no Bash, Glob,
Grep — no directory listing, no shell); the pinned model (Opus 5.5 / Fable 5.1, the owner's floor); an explicit-only
description (names the controller runline, says "not for any other task", no proactive phrase); the body names its
RUBRIC / BATCH / OUTPUT and the COUNTS-ONLY hand-back; the word "synthetic" appears nowhere in a template or rubric an agent
reads (the SYNTHETIC flag is kept OUT of what labellers and raters see, BR5).

    python -m figpilot.agents check-templates
    python -m figpilot.agents check-installed --name figpilot-rater --installed .claude/agents/figpilot-rater.md
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from oi608.rater_postcheck import frontmatter

from figpilot import common as C

TYPES = {
    "figpilot-truth": C.OPUS,
    "figpilot-labeller": C.FABLE,
    "figpilot-labeller-opus": C.OPUS,
    "figpilot-rater": C.OPUS,
}
RUBRICS = (
    "rubric-j0-datamap.txt",
    "rubric-j1-truth.txt",
    "rubric-j2-check.txt",
    "rubric-label.txt",
    "rubric-rater.txt",
)
PROACTIVE = ("use proactively", "proactive", "whenever", "automatically")
BLIND_WORDS = ("synthetic", "perturb", "planted", "twin")


def template_path(name: str, root: Path = C.AGENTS_DIR) -> Path:
    return root / f"{name}.agent-template.txt"


def definition_problems(name: str, text: str) -> list[str]:
    try:
        fm = frontmatter(text)
    except ValueError as e:
        return [f"frontmatter: {e}"]
    probs: list[str] = []
    if set(fm) != {"name", "description", "tools", "model"}:
        probs.append(f"frontmatter keys {sorted(fm)} != name/description/tools/model")
    if fm.get("name") != name:
        probs.append(f"name is not {name}")
    if {t.strip() for t in fm.get("tools", "").split(",")} != {"Read", "Write"}:
        probs.append("tools are not exactly Read, Write")
    if fm.get("model") != TYPES.get(name):
        probs.append(f"model is not {TYPES.get(name)}")
    d = fm.get("description", "").lower()
    if (
        "dispatched only by an explicit controller runline" not in d
        or "not for any other task" not in d
    ):
        probs.append("description is not explicit-only")
    if any(p in d for p in PROACTIVE):
        probs.append("description carries a proactive phrase")
    body = text.split("---", 2)[2] if text.count("---") >= 2 else ""
    for w in ("RUBRIC", "BATCH", "OUTPUT", "COUNTS ONLY"):
        if w not in body:
            probs.append(f"body does not name {w}")
    if any(w in text.lower() for w in BLIND_WORDS):
        probs.append("template names the synthetic arm (blindness)")
    return probs


def rubric_problems(root: Path = C.AGENTS_DIR) -> list[str]:
    probs = []
    for r in RUBRICS:
        t = (root / r).read_text("utf-8").lower()
        if any(w in t for w in BLIND_WORDS):
            probs.append(f"{r} names the synthetic arm (blindness)")
        if '"batch_id"' not in t or "exactly once" not in t:
            probs.append(f"{r} has no closed output format")
    return probs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="figpilot.agents")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-templates")
    ci = sub.add_parser("check-installed")
    ci.add_argument("--name", required=True, choices=sorted(TYPES))
    ci.add_argument("--installed", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "check-templates":
        probs = rubric_problems()
        for n in TYPES:
            probs += [
                f"{n}: {p}" for p in definition_problems(n, template_path(n).read_text("utf-8"))
            ]
        for p in probs:
            print(f"[agents] {p}")
        print(f"[agents] templates={len(TYPES)} rubrics={len(RUBRICS)} problems={len(probs)}")
        return 1 if probs else 0
    inst = Path(a.installed)
    tpl = template_path(a.name)
    if not inst.is_file():
        print(json.dumps({"installed": str(inst), "ok": False, "why": "absent"}))
        return 1
    same = inst.read_bytes() == tpl.read_bytes()
    probs = definition_problems(a.name, inst.read_text("utf-8"))
    ok = same and not probs
    print(
        json.dumps(
            {
                "name": a.name,
                "template_sha256": C.sha256_file(tpl),
                "installed_sha256": C.sha256_file(inst),
                "byte_equal": same,
                "problems": probs,
                "ok": ok,
            },
            sort_keys=True,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
