"""Codesplit Row 3-4a (session 130, lane CSAUTHOR): the STUB AUTHOR — a deterministic, zero-call stand-in for the Fable
authoring agents, used ONLY by the kit's dry run and its tests. For every lane of a minted wave it reads the lane's SHARD
(never the render) and writes the lane's declared OUTPUT in the closed schema of the step (cs3_author's NEED_FIELDS /
QUESTION_FIELDS / VERIFY_FIELDS). No model, no database, no network.

  need      answer_quote = the first pair of consecutive window lines (>= 30 stripped chars) that occurs EXACTLY once in
            the window (else the whole window when <= 1,500 chars, else a refusal "other"); a gloss of placeholder words
            that occur in no seed (no copied run); answer_type "behaviour".
  question  a fixed per-language template inside the length rule, with no code identifier and no code punctuation (so a
            prose-intent role passes), numbered by the record's position.
  verify    grade 3, reason "answers".
``--break <rule>`` corrupts the FIRST QUALIFYING record of lane 01 (need: of a PRIMARY unit; question: of a prose role):
  quote_paraphrase  one letter of the need's quote case-flipped (not verbatim in the window -> check refuses it; a
                    whitespace-only change would NOT break it, R-136-37);
  identifier   the question of a prose-intent role names the window's first code identifier;
  grade_low    the verify grade 1 (the unit is dropped and replaced by a spare).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cs3_author as A  # noqa: E402

TEMPLATES = {
    "en": "How does this shown snippet cope with that described situation {n}",
    "zh": "这个示例是如何处理第{n}种情况的",
    "es": "Cómo maneja este ejemplo el caso descrito número {n}",
    "ru": "Как этот пример обрабатывает описанный случай номер {n}",
}
GLOSS = "placeholder subject qzx {n}"
PROPERTY = "placeholder property qzx"


def stub_quote(text: str) -> str | None:
    lines = text.split("\n")
    for i in range(len(lines) - 1):
        q = "\n".join(lines[i : i + 2])
        if len(q.strip()) >= A.QUOTE_CHARS[0] and len(q) <= A.QUOTE_CHARS[1] and text.count(q) == 1:
            return q
    if len(text) <= A.QUOTE_CHARS[1] and len(text.strip()) >= A.QUOTE_CHARS[0]:
        return text
    return None


def author(step: str, rec: dict[str, Any], n: int) -> dict[str, Any]:
    if step == "need":
        q = stub_quote(str(rec["text"]))
        if q is None:
            return {"need_id": rec["need_id"], "refused": True, "reason": "other"}
        return {
            "need_id": rec["need_id"],
            "subject_gloss": GLOSS.format(n=n),
            "property_asked": PROPERTY,
            "answer_type": "behaviour",
            "answer_quote": q,
        }
    if step == "question":
        return {
            "qid": rec["qid"],
            "query": TEMPLATES[str(rec["language"])].format(n=n),
            "language": rec["language"],
        }
    return {"qid": rec["qid"], "grade": 3, "reason": "answers"}


def run_wave(
    run_root: Path, step: str, wave: str, brk: str = "", units: dict[str, Any] | None = None
) -> dict[str, Any]:
    run = A.Run(run_root)
    reg = A.registry(run, step, wave)
    primary = (
        {k for k, u in run.units().items() if u.get("primary")}
        if brk == "quote_paraphrase"
        else set()
    )
    n_out = 0
    broken = False
    for lane, lr in sorted(reg["lanes"].items()):
        rows = []
        for i, rec in enumerate(A.read_jsonl(Path(lr["shard"]))):
            out = author(step, rec, i + 1)
            if lane == "01" and brk and not broken:  # the FIRST qualifying record of lane 01
                if (
                    brk == "quote_paraphrase"
                    and step == "need"
                    and "answer_quote" in out
                    and rec["need_id"] in primary
                ):
                    # an agent "tidying" the code it copies: one letter's case flipped -> no longer verbatim in the
                    # window. (Lane FOLLOWUPS, session 136: this break used to DOUBLE A SPACE — a whitespace-only change
                    # the screen now treats as irrelevant under R-136-37 / TEST CARD C1, so it no longer breaks anything.)
                    q = str(out["answer_quote"])
                    k = next((j for j, ch in enumerate(q) if ch.isalpha()), None)
                    out["answer_quote"] = (
                        q + "x" if k is None else q[:k] + q[k].swapcase() + q[k + 1 :]
                    )
                    broken = True
                elif brk == "identifier" and step == "question" and rec.get("intent") == "prose":
                    u = (units or {}).get(str(rec["qid"]))
                    ident = sorted(A.code_identifiers(str(u or "")))[:1]
                    out["query"] = out["query"] + " " + (ident[0] if ident else "snake_case_name")
                    broken = True
                elif brk == "grade_low" and step == "verify":
                    out["grade"] = 1
                    broken = True
            rows.append(out)
        A.write_jsonl(Path(lr["output"]), rows)
        n_out += len(rows)
    return {
        "step": step,
        "wave": wave,
        "lanes": len(reg["lanes"]),
        "records_written": n_out,
        "break": brk or None,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--step", choices=A.STEPS, required=True)
    ap.add_argument("--wave", required=True)
    ap.add_argument(
        "--break",
        dest="brk",
        choices=("", "quote_paraphrase", "identifier", "grade_low"),
        default="",
    )
    a = ap.parse_args(argv)
    units = None
    if a.brk == "identifier":
        run = A.Run(a.run_root)
        texts = {k: v["text"] for k, v in run.units().items()}
        units = {
            r["qid"]: texts[nid] for nid, v in run.state()["selection"].items() for r in v["roles"]
        }
    print(json.dumps(run_wave(a.run_root, a.step, a.wave, a.brk, units), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
