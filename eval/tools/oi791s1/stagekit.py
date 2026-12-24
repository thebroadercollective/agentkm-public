"""One staging primitive for every dispatch of the S1 round (authors and readers), and the transcript audit.

A SHARD is one agent's work: a render file (what it reads), a prompt file (its whole instruction; the dispatch names
this FILE PATH, LANE.05) and one output path. All three sit under the run root's `local-only/`. Staging refuses a shard
over the byte budget (LANE.14, R-136-69) and writes:

  local-only/<wave>/<shard>.render.txt, <shard>.prompt.txt, out/<shard>.jsonl (the agent's)
  local-only/manifests/<shard>.json     the transcript audit's manifest (scripts/fa/gold/round_audit.py), one pass
                                        per shard, so a re-dispatch re-marks one shard only
  stage/<wave>.json                     counts, bytes and sha256 of every shard (no text): what the spend meter reads

The transcript audit is round_audit's own `mark` (before a dispatch), `audit` (after) and `require_audit` (before any
output is read), imported from its tracked path."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from gradekit import shard_budget as SB

from . import pins
from .pins import Refused

KINDS = ("author", "reader")


def round_audit() -> Any:
    pins.pinned("scripts/oi603/card/rater_kit.py")
    return pins.load("scripts/fa/gold/round_audit.py", "_oi791s1_round_audit")


def text_tokens(n_bytes: int) -> float:
    """The card's text volume: bytes as tokens at bytes / 3 plus 10 % (cost.py's `tok`)."""
    return n_bytes / 3 * 1.10


def stage(
    run: Path,
    wave: str,
    role: str,
    scope: str,
    shards: Sequence[Mapping[str, Any]],
    prompt_of: Callable[[str, int, Path, Path, Path], str],
    rubric_rel: str,
    *,
    budget: int = SB.BYTE_BUDGET,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Stage one wave. ``shards``: [{shard_id, render (text), records (count)}]. ``prompt_of(shard_id, records,
    rubric, render_path, output_path)`` returns the prompt file's text. Written once; returns the stage record."""
    if role not in pins.AGENTS:
        raise Refused(f"unknown role {role!r}")
    agent = pins.AGENTS[role][0]
    kind = "reader" if role == "reader" else "author"
    run = run.resolve()
    lo = run / "local-only"
    rubric = pins.pinned(rubric_rel)
    stage_p = run / "stage" / f"{wave}.json"
    if stage_p.exists():
        raise Refused(f"wave {wave} is already staged: a staged wave is never re-cut")
    if not shards:
        raise Refused(f"wave {wave}: nothing to stage")
    rows: list[dict[str, Any]] = []
    planned: list[tuple[Path, str]] = []
    for s in shards:
        sid = str(s["shard_id"])
        render_p = pins.local_only(lo / wave / f"{sid}.render.txt")
        prompt_p = pins.local_only(lo / wave / f"{sid}.prompt.txt")
        out_p = pins.local_only(lo / wave / "out" / f"{sid}.jsonl")
        render = str(s["render"])
        prompt = prompt_of(sid, int(s["records"]), rubric, render_p, out_p)
        rb, pb, ub = len(render.encode("utf-8")), len(prompt.encode("utf-8")), rubric.stat().st_size
        if rb + pb + ub > budget:
            raise Refused(
                f"shard {sid}: {rb + pb + ub} bytes is over the byte budget {budget} (LANE.14)"
            )
        planned += [(render_p, render), (prompt_p, prompt)]
        man = {
            "shards": [
                {
                    "shard_id": sid,
                    "agent": agent,
                    "prompt_path": str(prompt_p),
                    "render_path": str(render_p),
                    "output_path": str(out_p),
                    "rubric_path": str(rubric),
                }
            ]
        }
        planned.append(
            (pins.local_only(lo / "manifests" / f"{sid}.json"), json.dumps(man, indent=1) + "\n")
        )
        rows.append(
            {
                "shard_id": sid,
                "records": int(s["records"]),
                "prompt_path": str(prompt_p),
                "render_path": str(render_p),
                "output_path": str(out_p),
                "render_bytes": rb,
                "prompt_bytes": pb,
                "rubric_bytes": ub,
                "render_sha256": pins.sha_bytes(render.encode("utf-8")),
                "prompt_sha256": pins.sha_bytes(prompt.encode("utf-8")),
                "text_tokens": round(text_tokens(rb + pb), 1),
            }
        )
    if len({r["shard_id"] for r in rows}) != len(rows):
        raise Refused(f"wave {wave}: a shard id occurs twice")
    for p, text in planned:
        pins.excl_write(p, text)
    (lo / wave / "out").mkdir(parents=True, exist_ok=True)
    rec = {
        "wave": wave,
        "seq": len(list((run / "stage").glob("*.json"))) + 1 if (run / "stage").is_dir() else 1,
        "kind": kind,
        "role": role,
        "scope": scope,
        "agent": agent,
        "model": pins.AGENT_MODEL,
        "rubric": rubric_rel,
        "rubric_sha256": pins.PINS[rubric_rel],
        "kit_sha256": pins.kit_sha(),
        "byte_budget": budget,
        "shards": rows,
        **dict(extra or {}),
    }
    pins.excl_write(stage_p, json.dumps(rec, sort_keys=True, indent=1) + "\n")
    return rec


def stage_records(run: Path) -> list[dict[str, Any]]:
    """Every stage record of a run, in the order the waves were staged."""
    recs = [
        json.loads(p.read_text(encoding="utf-8")) for p in (run.resolve() / "stage").glob("*.json")
    ]
    return sorted(recs, key=lambda r: (r["seq"], r["wave"]))


def dispatch_lines(rec: Mapping[str, Any]) -> list[str]:
    return [
        f"DISPATCH shard={s['shard_id']} subagent_type={rec['agent']} prompt={s['prompt_path']}"
        for s in rec["shards"]
    ] + [
        "DISPATCH-RULE mark each shard first (audit-mark); the dispatch prompt IS the prompt file path (LANE.05); "
        "audit each shard's transcript before its output is read; run `meter` only after EVERY dispatch of the step "
        "has ended (a running agent's text counts as read with part of its billing)"
    ]


def voided(run: Path) -> dict[str, dict[str, Any]]:
    """{shard_id: its void record} of every author shard voided in this run root (``void``). Keyed on the record's
    own shard_id; a record whose shard_id is not its file name refuses (a hand-placed or renamed record)."""
    d = run.resolve() / "void"
    out: dict[str, dict[str, Any]] = {}
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        rec = json.loads(p.read_text(encoding="utf-8"))
        if rec.get("shard_id") != p.stem:
            raise Refused(f"void/{p.name}: its shard_id is not its file name")
        out[str(rec["shard_id"])] = rec
    return out


def _void_plan(run: Path, shard_id: str, ruling: str, reason: str) -> dict[str, Any]:
    """Every refusal of a void, checked before anything moves (``void_check``)."""
    run = run.resolve()
    if not ruling.strip() or not reason.strip():
        raise Refused("a void names its ruling and its reason")
    if (run / "pack-manifest-planned.json").exists():
        raise Refused(
            "the planned pack is frozen: a void now would leave the shard's questions in the pack (a re-cut needs "
            "its own ruling and a new run root)"
        )
    rec = next(
        ((r, s) for r in stage_records(run) for s in r["shards"] if s["shard_id"] == shard_id),
        None,
    )
    if rec is None:
        raise Refused(f"shard {shard_id} is not staged in this run root")
    if rec[0]["kind"] != "author":
        raise Refused(
            f"shard {shard_id} is a reader shard: a read is re-issued (stage-owed), never voided"
        )
    vp = run / "void" / f"{shard_id}.json"
    if vp.exists():
        raise Refused(f"shard {shard_id} is already voided")
    op = Path(rec[1]["output_path"])
    if not op.is_file():
        raise Refused(f"shard {shard_id} has no output to void")
    dest = pins.local_only(run / "local-only" / "voided" / op.name)
    if dest.exists():
        raise Refused(f"{dest.name} already exists under local-only/voided/")
    ap = run / "local-only" / "passes" / f"{shard_id}.audit.json"
    if not ap.is_file():
        raise Refused(
            f"shard {shard_id} has no transcript audit record: only an unclean audit is voided (outcome-blind)"
        )
    aud = json.loads(ap.read_text(encoding="utf-8"))
    out_sha = pins.sha_file(op)
    if aud.get("ok") is not False:
        raise Refused(
            f"shard {shard_id}: its transcript audit is clean: a clean shard is never voided"
        )
    if (aud.get("outputs") or {}).get(shard_id) != out_sha:
        raise Refused(
            f"shard {shard_id}: its audit record was taken on another output than the one to be voided"
        )
    return {"rec": rec, "vp": vp, "op": op, "dest": dest, "audit": aud, "out_sha": out_sha}


def void_check(run: Path, shard_ids: Sequence[str], ruling: str, reason: str) -> None:
    """All-or-nothing: every shard of one void command passes every refusal before any is voided."""
    if len(set(shard_ids)) != len(shard_ids):
        raise Refused("a shard is named twice")
    for sid in shard_ids:
        _void_plan(run, sid, ruling, reason)


def void(run: Path, shard_id: str, ruling: str, reason: str) -> dict[str, Any]:
    """VOID one author shard's output by a controller ruling (e.g. an unclean transcript audit, D-1014): the output
    moves to local-only/voided/ and a counts-only record goes to void/<shard>.json (reason, ruling, the output's
    sha256, the time). The accept steps and the pack freeze then skip the shard (its seeds are neither read nor
    pending, and are never staged again: replacements come from the next seeds in order); the meter still bills its
    transcript (matched by its prompt path) and counts the shard as dispatched. A reader shard is never voided
    (stage-owed re-issues it). Only a shard whose transcript audit record says ok=false ON THE SAME OUTPUT is voided
    (the void is outcome-blind), and never once the planned pack is frozen.
    The record is written BEFORE the rename: if the rename fails, the shard is skipped (fail-closed) and cannot be
    voided again while its output stays in place; move it by hand under local-only/voided/."""
    import datetime

    plan = _void_plan(run, shard_id, ruling, reason)
    rec, vp, op, dest = plan["rec"], plan["vp"], plan["op"], plan["dest"]
    record = {
        "shard_id": shard_id,
        "wave": rec[0]["wave"],
        "role": rec[0]["role"],
        "records": rec[1]["records"],
        "ruling": ruling,
        "reason": reason,
        "output_sha256": plan["out_sha"],
        "audit_ok": plan["audit"]["ok"],
        "audit_outputs_sha256": plan["audit"]["outputs"][shard_id],
        "voided_utc": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    pins.excl_write(vp, json.dumps(record, sort_keys=True, indent=1) + "\n")
    op.rename(dest)
    return record


def mark(run: Path, shard_id: str) -> dict[str, Any]:
    ra = round_audit()
    try:
        return ra.mark(run.resolve() / "local-only", shard_id, [shard_id])
    except ra.AuditError as exc:
        raise Refused(str(exc)) from exc


def audit(run: Path, shard_id: str, transcripts: Sequence[Path]) -> tuple[int, dict[str, Any]]:
    ra = round_audit()
    try:
        return ra.audit(run.resolve() / "local-only", shard_id, [Path(t) for t in transcripts])
    except ra.AuditError as exc:
        raise Refused(str(exc)) from exc


def require_audit(run: Path, shard_id: str) -> None:
    ra = round_audit()
    try:
        ra.require_audit(run.resolve() / "local-only", shard_id)
    except ra.AuditError as exc:
        raise Refused(str(exc)) from exc


def verify_installed(agents_dir: Path, run: Path) -> list[str]:
    """Each installed type is byte-equal to the kit's fork file, Read/Write only, on the pinned model."""
    ra = round_audit()
    problems: list[str] = []
    types = [v[0] for v in pins.AGENTS.values()]
    for t in types:
        fork, inst = pins.KIT_DIR / "agents" / f"{t}.md", agents_dir / f"{t}.md"
        if not inst.is_file():
            problems.append(f"{t}: not installed")
        elif pins.sha_file(inst) != pins.sha_file(fork):
            problems.append(f"{t}: installed bytes differ from the kit's fork file")
    if not problems:
        try:
            rec = ra.check_installed(agents_dir, types, run.resolve() / "local-only")
        except ra.AuditError as exc:
            return [str(exc)]
        problems += [
            f"{t}: model {r['model']}" for t, r in rec.items() if r["model"] != pins.AGENT_MODEL
        ]
    return problems
