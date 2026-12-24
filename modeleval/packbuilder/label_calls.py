"""The label round of ``build_link``, one pair a call through kmeval's own judge client (km-verify; BILLED).

    ... python -m packbuilder.label_calls --out <L3d> --wave a|b|A2                (sends nothing: counts and
    sizes)
    ... python -m packbuilder.label_calls --out <L3d> --wave a --send [--limit 10]

It reads the shards ``build_link stage`` / ``reconcile`` wrote and writes the label files those steps read,
so the round is the same whoever labels. A call holds the rubric and ONE unit: no other unit can colour the
answer, and the two passes never share an answer (each has its own cache scope; pass b gets the two sides
exchanged). Every verdict is stored at once in ``calls/<wave>.sqlite``: a second start pays only for what is
missing.

METERED. ``--send`` stops after ``--limit`` pairs, ten unless told otherwise, and prints the tokens used and
what the rest of the wave would take at that rate. Going on is a second command with a higher ``--limit``. A
pair is one request; the judge client may add one repair turn and one billed re-send, so ten pairs are at
most thirty billed requests of up to 16,512 output tokens each. The run also stops at once when three calls
fail or the model behind the alias changes. The label files of a wave appear only when all of it is there.

After ``build_link recontrol`` a wave holds sixteen new controls beside answers that are all there: only the
controls are sent. If any other answer is missing under today's model or rubric, nothing is sent: the new
controls would vouch for another reader, and the main pairs would be paid for twice.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from kmeval import db
from kmeval.judge.client import JudgeClient, JudgeRequest, JudgeResult, judge_from_env
from packbuilder import build_adjudication as BA
from packbuilder import build_link as BL

FIRST = 10  # calls before the controller looks
MAX_FAILED = 3
ANSWER_TOKENS = 512


class PairLabel(BaseModel):
    """One verdict: ``BA.LabelRecord`` without its unit id, which the caller knows."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    label: Literal["same", "different", "unsure"]
    basis: BA.Basis
    note: str


def system_prompt(wave: str) -> str:
    """The rubric of the wave's prompt file with the shard mechanics taken out; every other word is the
    file's."""
    text = (BL.PROMPTS[1] if wave == "A2" else BL.PROMPTS[0]).read_text(encoding="utf-8")
    title, rest = text.split("\n", 1)
    body = rest[rest.index("## What a unit is") : rest.index("## Output")]
    line = "Each line of the render file is one JSON unit:"
    if body.count(line) != 1:
        raise BA.BuildError("the rubric no longer says how a unit is shown: read label_calls.system_prompt")
    body = body.replace(line, "The user message is one JSON unit:")
    basis = rest[rest.index("`basis` is the ONE main reason") : rest.index("No other keys")]
    who = (
        "You adjudicate one unit on which two independent, blind labellers disagreed."
        if wave == "A2"
        else "You are one of two independent, blind labellers. You get ONE unit."
    )
    return (
        f"{title}\n\n{who}\n\n{body}## Output\n\nONE JSON object with `label` (`same`, `different` or"
        f" `unsure`), `basis` and `note` (at most 25 words), and nothing else.\n\n{basis.strip()}\n"
    )


def shards_of(out: Path, wave: str) -> list[dict[str, Any]]:
    key = json.loads((out / "key" / ("a2-key.json" if wave == "A2" else "a1-key.json")).read_text("utf-8"))
    return key["shards"] if wave == "A2" else key["passes"][wave]


def new_controls(out: Path, wave: str) -> set[str] | None:
    """The controls of a second draw (``build_link recontrol``): all that this wave may still ask. ``None``:
    the controls were drawn once."""
    if wave == "A2":
        return None
    key = json.loads((out / "key" / "a1-key.json").read_text(encoding="utf-8"))
    draw = BL.last_draw(key)
    if draw == 1:
        return None
    return {u for u, c in key["controls"].items() if c["pass"] == wave and c.get("draw", 1) == draw}


def requests_of(out: Path, wave: str) -> list[JudgeRequest]:
    system = system_prompt(wave)
    sha = hashlib.sha256(system.encode("utf-8")).hexdigest()
    reqs = []
    for sh in shards_of(out, wave):
        for line in Path(sh["render"]).read_text(encoding="utf-8").splitlines():
            unit = json.loads(line)
            uid = unit.pop("unit_id")
            if (
                wave == "b"
            ):  # the second reader sees the pair the other way round, so it is no second sample of one text
                unit = {"left": unit["right"], "right": unit["left"]}
            user = json.dumps(unit, ensure_ascii=False, indent=1)
            reqs.append(
                JudgeRequest(
                    item_id=uid,
                    prompt_sha=sha,
                    messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                    candidate_output=unit,
                    max_tokens=ANSWER_TOKENS,
                )
            )
    return reqs


async def _ask(
    client: JudgeClient, reqs: Sequence[JudgeRequest]
) -> tuple[list[JudgeResult[PairLabel]], str | None]:
    """The answers in order, a few at a time; stops early on failures or another model."""
    done: list[JudgeResult[PairLabel]] = []
    for i in range(0, len(reqs), client.concurrency):
        done += await client.ajudge_many(reqs[i : i + client.concurrency], PairLabel)
        if sum(not r.ok for r in done) >= MAX_FAILED:
            return done, "calls failed: " + "; ".join(sorted({str(r.error) for r in done if not r.ok}))
        if client.identity_drift:
            return done, f"the model behind {client.alias} changed: {client.identity_drift}"
    return done, None


def _write_labels(out: Path, wave: str, verdicts: Mapping[str, PairLabel]) -> None:
    for sh in shards_of(out, wave):
        lines = [
            json.dumps(
                {**verdicts[u].model_dump(), "unit_id": u, "note": verdicts[u].note[: BA.NOTE_MAX]},
                ensure_ascii=False,
            )
            for u in sh["unit_ids"]
        ]
        Path(sh["output"]).write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(out: Path, wave: str, *, client: JudgeClient | None, limit: int = FIRST) -> dict[str, Any]:
    """``client`` None = send nothing."""
    out = BA.require_local_only(out)
    reqs = requests_of(out, wave)
    chars = [sum(len(m["content"]) for m in r.messages) for r in reqs]
    report: dict[str, Any] = {"wave": wave, "units": len(reqs), "characters": sum(chars), "sent": 0}
    fresh = new_controls(out, wave)
    if fresh is not None:
        report["new_controls"] = len(fresh)
    if client is None:
        return {**report, "note": "nothing was sent"}
    (out / "calls").mkdir(exist_ok=True)
    client.conn = db.connect(out / "calls" / f"{wave}.sqlite")
    client.cache_scope = f"link-labels|{wave}"
    try:
        asyncio.run(client.read_identity())
        if client.judge_id is None:
            raise BA.BuildError(f"no model could be read behind {client.alias}: nothing was sent")
        verdicts: dict[str, PairLabel] = {}
        missing = []
        for r in reqs:
            hit = client.cached(r, PairLabel)
            if hit is None:
                missing.append(r)
            else:
                verdicts[r.item_id] = hit
        if fresh is not None and (again := sum(r.item_id not in fresh for r in missing)):
            raise BA.BuildError(
                f"{again} answers of the round are not stored for {client.judge_id} and this rubric:"
                " nothing was sent. New controls count only for the reader who gave the other answers"
            )
        results, stopped = asyncio.run(_ask(client, missing[:limit]))
    finally:
        client.conn.close()
    verdicts |= {r.item_id: r.verdict for r in results if r.ok and r.verdict is not None}
    used = {
        k: sum(int((r.usage or {}).get(k) or 0) for r in results)
        for k in ("prompt_tokens", "completion_tokens")
    }
    left = len(reqs) - len(verdicts)
    ok = sum(r.ok for r in results)
    report |= {
        "judge": client.judge_id,
        "sent": len(results),
        "http_attempts": sum(r.attempts for r in results),
        "failed": len(results) - ok,
        "tokens": used,
        "labelled": len(verdicts),
        "left": left,
        "tokens_for_the_rest": {k: round(v / ok * left) for k, v in used.items()} if ok else None,
        "stopped": stopped or (f"--limit {limit}" if left else None),
    }
    if not left:
        _write_labels(out, wave, verdicts)
        report["written"] = len(shards_of(out, wave))
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="packbuilder.label_calls")
    ap.add_argument("--out", type=Path, required=True, help="the build_link directory")
    ap.add_argument("--wave", choices=("a", "b", "A2"), required=True)
    ap.add_argument("--send", action="store_true", help="BILLED: call km-verify")
    ap.add_argument("--limit", type=int, default=FIRST, help="calls this start may make")
    a = ap.parse_args(argv)
    client = None
    if a.send:
        client = judge_from_env()
        if client is None:
            raise SystemExit("KMEVAL_JUDGE_BASE_URL is not set")
    print(json.dumps(run(a.out, a.wave, client=client, limit=a.limit), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
