"""M12 KIT: THE METER OF RECORD AND THE R-146-18 SPEND DOOR (B2; CONTRACT-S3A section 5 G5; card 4.2 row 24).

THE STAGES (owner R-146-18, "Staged", quoted verbatim in RULING_STAGES): "first 6.2-9.2M for the name / common-noun
check, then only on a gain 16.8-32.8M for the fact and hallucination read; on harm or no gain no labels are bought".
The ceilings are the rules data's spend block (spend.m12_ceiling_billed_tokens, spend.labels_ceiling_billed_tokens,
spend.ruling R-146-18); no figure is typed here.
THE METER OF RECORD: the pinned oi791s1.meter - ``transcript_tokens`` (billed = input + output + cache-creation +
cache-read tokens, each API message once, exactly as that module defines its "billed" field) over every transcript
whose task names one of the round's staged prompt files (``by_prompt``, round_audit's own task reader). Every
transcript of a prompt counts (a re-dispatch was billed twice). NO SILENT GO: a prompt named as dispatched (an output
or an audit record exists) with no matched transcript REFUSES the meter (its tokens were spent and are not in the sum).
THE DOOR (door): a wave is staged only when billed so far + the wave's projection <= the M12 ceiling AND billed so far
in all labels + the projection <= the labels ceiling; else REFUSE with ONE owner line (OWN.01) carrying the billed so
far, the remainder and the computed cost to finish. spend_line() is printed before the canary (D#10.8).
Wave records go under local-only/meter/ (no clock in any of them). No model, no network.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

from m12kit import pins
from m12kit.common import Refused, dumps, write_text

#: R-146-18 (owner, 2026-12-06), the staged label spend, verbatim (eval/reports/owner-rulings.txt; pinned by a test)
RULING_STAGES = (
    "first 6.2-9.2M for the name / common-noun check, then only on a gain 16.8-32.8M for the fact and "
    "hallucination read; on harm or no gain no labels are bought"
)
RULING = "R-146-18"
METER_SCHEMA = "xp-m12kit-meter/1"
_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


@functools.cache
def meter_lib() -> ModuleType:
    """The pinned oi791s1.meter (sha checked once a process)."""
    return pins.module("meter")


def ceilings(rules: Mapping[str, Any]) -> tuple[int, int]:
    """(M12 ceiling, all-labels ceiling) in billed tokens from the rules data's spend block; refuses another ruling."""
    sp = rules.get("spend")
    if not isinstance(sp, Mapping):
        raise Refused("rules data: no spend block")
    if sp.get("ruling") != RULING:
        raise Refused(f"rules data: spend.ruling is not {RULING}")
    vals = []
    for k in ("m12_ceiling_billed_tokens", "labels_ceiling_billed_tokens"):
        v = sp.get(k)
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise Refused(f"rules data: spend.{k} is not a positive integer")
        vals.append(v)
    m12, labels = vals
    if m12 > labels:
        raise Refused("rules data: the M12 ceiling is above the labels ceiling")
    return m12, labels


def spend_line(rules: Mapping[str, Any]) -> list[str]:
    """The spend line and the stop rule, PRINTED before the canary (D#10.8). Words and the rules' figures only."""
    m12, labels = ceilings(rules)
    return [
        f"SPEND LINE ({RULING}, owner, Staged): {RULING_STAGES}.",
        f"SPEND CEILINGS (rules spend): M12 at most {m12:,} billed tokens first; all labels at most {labels:,} billed "
        "tokens in all; the fact labels (Leg S) are bought only on an M12 gain, never by this kit.",
        f"SPEND STOP RULE: a label wave is staged only when billed so far + the wave's projection <= {m12:,} (M12) and "
        f"billed so far in all labels + the projection <= {labels:,}; else nothing is staged and ONE owner line carries "
        "the billed so far, the remainder and the cost to finish (OWN.01).",
        "SPEND METER OF RECORD: oi791s1.meter transcript_tokens (input + output + cache-creation + cache-read tokens, "
        "each API message once) over every transcript whose task names a staged prompt file (meter.by_prompt).",
    ]


def _resolve(paths: Iterable[Path | str]) -> list[str]:
    return sorted({str(Path(p).resolve()) for p in paths})


def spent(
    transcript_dirs: Sequence[Path | str],
    prompt_paths: Iterable[Path | str],
    *,
    dispatched: Iterable[Path | str] = (),
) -> dict[str, Any]:
    """Billed tokens of the round so far: per prompt path its transcripts' ``transcript_tokens`` billed summed.
    ``dispatched``: prompt paths whose shard has an output or an audit record; one of them with no matched transcript
    REFUSES (NO SILENT GO)."""
    MT = meter_lib()
    prompts = _resolve(prompt_paths)
    try:
        idx: dict[str, list[Path]] = (
            MT.by_prompt([Path(d) for d in transcript_dirs]) if transcript_dirs else {}
        )
    except (
        MT.Refused
    ) as exc:  # the pinned module's own Refused class (a refused transcript directory)
        raise Refused(f"meter: {exc}") from exc
    missing = [p for p in _resolve(dispatched) if not idx.get(p)]
    if missing:
        raise Refused(
            f"meter: {len(missing)} dispatched prompts have no matched transcript (NO SILENT GO): their tokens were "
            "spent and are not in the sum (a wrong transcript directory?)"
        )
    per: dict[str, dict[str, int]] = {}
    fields = dict.fromkeys(MT.USAGE_FIELDS, 0)
    total = 0
    n_tx = 0
    for p in prompts:
        ts = sorted(idx.get(p, []))
        rec = {"billed": 0, "transcripts": len(ts), "messages": 0}
        for t in ts:
            tt = MT.transcript_tokens(t)
            rec["billed"] += int(tt["billed"])
            rec["messages"] += int(tt["messages"])
            for f in MT.USAGE_FIELDS:
                fields[f] += int(tt[f])
        per[p] = rec
        total += rec["billed"]
        n_tx += len(ts)
    return {
        "billed": total,
        "fields": fields,
        "transcripts": n_tx,
        "prompts": len(prompts),
        "prompts_without_transcript": sum(1 for v in per.values() if not v["transcripts"]),
        "by_prompt": per,
    }


def spent_of_manifests(
    transcript_dirs: Sequence[Path | str], manifests: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """``spent`` over shard manifests (contract 4.2): their prompt paths; a shard whose output file exists is
    dispatched (an audit record without an output is the caller's to name through ``spent``)."""
    return spent(
        transcript_dirs,
        [m["prompt_path"] for m in manifests],
        dispatched=[m["prompt_path"] for m in manifests if Path(m["output_path"]).is_file()],
    )


def billed_per_byte(
    spent_doc: Mapping[str, Any], manifests: Sequence[Mapping[str, Any]]
) -> float | None:
    """Measured billed tokens per shard byte over the given shards that have a transcript (the canary's figure the
    size rule reads; contract 4.2 ``bytes``); None when none was read."""
    per = spent_doc["by_prompt"]
    billed = nbytes = 0
    for m in manifests:
        rec = per.get(str(Path(m["prompt_path"]).resolve()))
        if rec and rec["transcripts"]:
            billed += int(rec["billed"])
            nbytes += int(m["bytes"]) * int(rec["transcripts"])
    return billed / nbytes if nbytes else None


def _count(v: Any, what: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise Refused(f"meter door: {what} is not a non-negative integer of billed tokens")
    return v


def door(
    rules: Mapping[str, Any],
    spent: int,
    projection: int,
    *,
    to_finish: int | None = None,
    spent_all: int | None = None,
) -> tuple[bool, str]:
    """G5: (True, the door line) when spent + projection <= the M12 ceiling and spent_all + projection <= the labels
    ceiling; else (False, ONE owner line, OWN.01). ``projection`` = the wave's projected billed tokens; ``to_finish`` =
    the computed cost to finish M12 (default: the projection); ``spent_all`` = billed so far in all labels of R-146-18
    (default: ``spent``, M12 being the first label spend)."""
    m12, labels = ceilings(rules)
    s = _count(spent, "spent")
    pj = _count(projection, "the projection")
    fin = pj if to_finish is None else _count(to_finish, "the cost to finish")
    sa = s if spent_all is None else _count(spent_all, "spent in all labels")
    if sa < s:
        raise Refused("meter door: billed in all labels is under billed in M12")
    ok = s + pj <= m12 and sa + pj <= labels
    if ok:
        return True, (
            f"SPEND DOOR ok: billed so far {s:,} | this wave's projection {pj:,} | M12 after it {s + pj:,} of {m12:,} | "
            f"all labels after it {sa + pj:,} of {labels:,}"
        )
    return False, (
        f"OQ-SPEND ({RULING}; OWN.01): the M12 label round stops before the next wave: billed so far {s:,} billed "
        f"tokens; remainder {m12 - s:,} under the M12 ceiling of {m12:,} ({labels - sa:,} under all labels' "
        f"{labels:,}); the computed cost to finish M12 {fin:,} billed tokens (projected); nothing more is staged "
        "until the owner rules"
    )


def record_wave(
    lo: Path, name: str, spent_doc: Mapping[str, Any], door_result: tuple[bool, str] | None
) -> str:
    """local-only/meter/<name>.json: the meter figures of one wave and the door's word (no clock). Returns its sha256."""
    if not _SAFE.match(name):
        raise Refused(f"meter record name {name!r}")
    rec = {
        "schema": METER_SCHEMA,
        "ruling": RULING,
        "billed": int(spent_doc["billed"]),
        "fields": dict(spent_doc["fields"]),
        "transcripts": int(spent_doc["transcripts"]),
        "prompts": int(spent_doc["prompts"]),
        "prompts_without_transcript": int(spent_doc["prompts_without_transcript"]),
        "by_prompt": dict(spent_doc["by_prompt"]),
        "door": None
        if door_result is None
        else {"ok": bool(door_result[0]), "line": door_result[1]},
    }
    return write_text(Path(lo) / "meter" / f"{name}.json", dumps(rec))


def summary_lines(spent_doc: Mapping[str, Any]) -> list[str]:
    """Spend figures only."""
    f = spent_doc["fields"]
    return [
        f"METER M12 billed so far {int(spent_doc['billed']):,} (all four usage fields) | transcripts "
        f"{spent_doc['transcripts']} over {spent_doc['prompts']} staged prompts ({spent_doc['prompts_without_transcript']}"
        f" without one) | cache reads {int(f.get('cache_read_input_tokens', 0)):,}",
    ]
