"""OI-608 V608 — the two agent-type TEMPLATES and their install check (plan eval/reports/session-128/v608/PLAN.txt r1 s6 row
V3; the figpilot pattern, eval/tools/figpilot/agents.py; owner R-123-4: live definitions are NOT tracked — the controller
installs them UNTRACKED under .claude/agents/<name>.md from the committed templates, checks them with ``check-installed``
before the first dispatch, and a NEW type registers at the next SESSION START).

  oi608-rater        eval/packs/oi608/oi608-rater.agent-template.md        claude-opus-5-5   raters A, B and C (C = a FRESH
                     dispatch of the same type on the C list; the template is the v1.1 one, byte-unchanged)
  oi608-adjudicator  eval/packs/oi608/oi608-adjudicator.agent-template.md  claude-fable-5-1  the final adjudicator (NEW)

PINS per template: flat frontmatter with exactly name / description / tools / model; tools = Read, Write (no Bash / Glob /
Grep: no directory listing, no shell); the pinned model (the owner's floor, full id); an explicit-only description (names
the controller runline, "not for any other task", no proactive phrase); the body names its RUBRIC / BATCH / OUTPUT and the
COUNTS ONLY hand-back; BLINDNESS: no template names the analyzer, a verdict, an approval, a disagreement or the controls.

    python eval/tools/oi608/v608_agents.py check-templates
    python eval/tools/oi608/v608_agents.py check-installed --name oi608-adjudicator \
        --installed .claude/agents/oi608-adjudicator.md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi608 import v608_common as vc  # noqa: E402
from oi608.rater_postcheck import frontmatter  # noqa: E402

TYPES = {"oi608-rater": "claude-opus-5-5", "oi608-adjudicator": "claude-fable-5-1"}
TEMPLATES = {"oi608-rater": vc.RATER_TEMPLATE, "oi608-adjudicator": vc.ADJUDICATOR_TEMPLATE}
PROACTIVE = ("use proactively", "proactive", "whenever", "automatically")
#: whole words only ("controller runline" is required wording; "controls" is not)
BLIND_WORDS = re.compile(
    r"\b(analy[sz]er|verdicts?|approv\w*|block\w*|disagree\w*|controls?|synthetic|k1|k2)\b", re.I
)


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
    leaked = sorted({m.group(1).lower() for m in BLIND_WORDS.finditer(text)})
    if leaked:
        probs.append(f"template names {leaked} (blindness)")
    return probs


def check_templates() -> list[str]:
    probs: list[str] = []
    for n, p in TEMPLATES.items():
        probs += [f"{n}: {x}" for x in definition_problems(n, p.read_text(encoding="utf-8"))]
    return probs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-v608-agents", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-templates")
    ci = sub.add_parser("check-installed")
    ci.add_argument("--name", required=True, choices=sorted(TYPES))
    ci.add_argument("--installed", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "check-templates":
        probs = check_templates()
        for p in probs:
            print(f"[v608-agents] {p}")
        shas = {n: vc.sha256_file(p) for n, p in TEMPLATES.items()}
        print(
            f"[v608-agents] templates={len(TEMPLATES)} problems={len(probs)} sha256={json.dumps(shas, sort_keys=True)}"
        )
        return 1 if probs else 0
    inst, tpl = Path(a.installed), TEMPLATES[a.name]
    if not inst.is_file():
        print(json.dumps({"installed": str(inst), "ok": False, "why": "absent"}))
        return 1
    same = inst.read_bytes() == tpl.read_bytes()
    probs = definition_problems(a.name, inst.read_text(encoding="utf-8"))
    ok = same and not probs
    print(
        json.dumps(
            {
                "name": a.name,
                "template_sha256": vc.sha256_file(tpl),
                "installed_sha256": vc.sha256_file(inst),
                "byte_equal": same,
                "problems": probs,
                "ok": ok,
            },
            sort_keys=True,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
