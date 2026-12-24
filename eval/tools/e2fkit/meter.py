"""THE TRANSCRIPT METER of the E2f label round (CARD-E2F r2 section 6). Billing is the S1 meter's own
(oi791s1.meter.by_prompt and transcript_tokens: all four usage fields, each API message once by id, matched to a
staged prompt file by the transcript audit's reading of the task); the projection is E2f's (the byte gate's units).

  text      a shard's render + prompt + rubric bytes as tokens at bytes / 3 + 10 % (the byte gate's unit: every
            shard's bytes and the rubric once a shard); a shard dispatched twice counts twice (both were billed).
  m         billed / text read, over the canary wave and over everything read; the larger; 16.12 (the S1 round's
            final) until any shard is read, and never less than 16.12 in the projection (card section 6 step 4).
  planned   two reads of every lane of the build + the rubric once a lane + a prompt a lane, + the EXPECTED
            contingencies (a 22-record adjudication at the s113 size, third reads at 10 % of one read's target text).
  still     planned minus the text of every shard read (each once), never less than the text staged and unread.
  projection billed + max(m, 16.12) x still.
INFORMATION ONLY (owner R-146-48 waived the spend cap of R-146-9 for this work): the projection is printed against
R-146-9's 16.1M and NEVER stops the round (exit 0). The meter REFUSES (exit 4) when a staged shard has an output or an
audit record and no matched transcript: its spend would be missing from the record."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .common import RUBRIC_LABEL_REL, Refused, jsonl_text, rubric
from .stage import Kit, stage_records

M_PLAN = 16.12
APPROVED_R146_9 = 16_100_000
ADJ_BYTES_PER_RECORD = 51712 / 22  # the s113 adjudication read (card section 6 step 2)
PROMPT_BYTES_EST = (
    1_400  # the kit's label prompt, measured on a staged lane (stage.PROMPT_LABEL + PROMPT_TAIL)
)


def tok(n_bytes: float) -> float:
    return n_bytes / 3 * 1.10


def shard_text(row: dict[str, Any]) -> float:
    return tok(int(row["render_bytes"]) + int(row["prompt_bytes"]) + int(row["rubric_bytes"]))


def planned_text(kit: Kit) -> dict[str, float]:
    rub = rubric(RUBRIC_LABEL_REL).stat().st_size
    lane_b = {k: len(jsonl_text(recs).encode()) for k, recs in kit.lanes.items()}
    tgt_b = sum(
        len(jsonl_text([r]).encode())
        for recs in kit.lanes.values()
        for r in recs
        if kit.registry[r["rid"]]["kind"] == "target"
    )
    base = 2 * sum(tok(b + PROMPT_BYTES_EST + rub) for b in lane_b.values())
    expected = tok(22 * ADJ_BYTES_PER_RECORD) + 0.10 * tok(tgt_b)
    worst_lane = tok(max(lane_b.values()) + PROMPT_BYTES_EST + rub)
    return {
        "base": base,
        "expected": expected,
        "planned": base + expected,
        "worst_lane": worst_lane,
    }


def read_state(run: Path, transcript_dirs: Sequence[Path]) -> dict[str, Any]:
    from oi791s1 import meter as s1meter

    tx = s1meter.by_prompt(list(transcript_dirs)) if transcript_dirs else {}
    st: dict[str, Any] = dict.fromkeys(
        ("billed", "text_read", "read_once", "staged_unread", "canary_billed", "canary_text"), 0.0
    )
    st.update(shards=0, read=0)
    orphans: list[str] = []
    for rec in stage_records(run):
        for s in rec["shards"]:
            st["shards"] += 1
            ts = tx.get(str(Path(s["prompt_path"]).resolve()), [])
            text = shard_text(s)
            audited = (
                run.resolve() / "local-only" / "passes" / f"{s['shard_id']}.audit.json"
            ).is_file()
            if not ts:
                if Path(s["output_path"]).is_file() or audited:
                    orphans.append(s["shard_id"])
                st["staged_unread"] += text
                continue
            st["read"] += 1
            b = float(sum(s1meter.transcript_tokens(t)["billed"] for t in ts))
            st["billed"] += b
            st["text_read"] += text * len(ts)
            st["read_once"] += text
            if int(rec["seq"]) == 1:
                st["canary_billed"] += b
                st["canary_text"] += text * len(ts)
    if orphans:
        raise Refused(
            f"{len(orphans)} staged shards have an output or an audit record and no transcript: their spend would be "
            "missing from the record (give the transcript directories)"
        )
    return st


def report(
    run: Path,
    kit: Kit,
    transcript_dirs: Sequence[Path],
    *,
    approved: int,
    ruling: str,
    waived_by: str,
) -> list[str]:
    if approved <= 0 or not ruling.strip() or not waived_by.strip():
        raise Refused(
            "the approved total, its ruling and the waiving ruling are arguments, never defaults"
        )
    st = read_state(run, transcript_dirs)
    plan = planned_text(kit)
    if st["text_read"] > 0:
        m_all = st["billed"] / st["text_read"]
        m_can = st["canary_billed"] / st["canary_text"] if st["canary_text"] else 0.0
        m_meas, how = (
            max(m_all, m_can),
            f"MEASURED (canary {m_can:.2f}, all read {m_all:.2f}; the larger)",
        )
    else:
        m_meas, how = M_PLAN, f"ASSUMED {M_PLAN} (no shard read yet)"
    m = max(m_meas, M_PLAN)
    still = max(plan["planned"] - st["read_once"], st["staged_unread"])
    proj = st["billed"] + m * still
    within = proj <= approved
    return [
        f"E2F METER shards staged {st['shards']}, read {st['read']} | text read {st['text_read'] / 1e6:.3f}M tokens "
        f"(canary {st['canary_text'] / 1e6:.3f}M) | billed {int(st['billed']):,} (canary {int(st['canary_billed']):,})",
        f"E2F METER m {m_meas:.2f} {how}; m used {m:.2f} (never under {M_PLAN})",
        f"E2F METER planned text {plan['planned'] / 1e6:.3f}M (base {plan['base'] / 1e6:.3f}M + expected "
        f"{plan['expected'] / 1e6:.3f}M) | still to read {still / 1e6:.3f}M",
        f"E2F METER projection {int(proj):,} = billed + m x still | {ruling} approved {approved:,}: "
        f"{'within' if within else 'OVER'} by {abs(int(approved - proj)):,}",
        f"E2F METER INFORMATION ONLY: the spend cap is waived ({waived_by}); this line never stops the round; "
        f"one lane re-read would add about {int(m * plan['worst_lane']):,}",
    ]
