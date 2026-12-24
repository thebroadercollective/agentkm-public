"""THE METER (trialkit.meter; review B.1, MAJOR-1): a port of the S1 stop rule for this card's roles, run BEFORE EVERY
DISPATCH WAVE of every seat (W-1 .. W-4, every top-up and re-dispatch, the grader canary, every wave of G-a and G-c).

  ROLES        author, second, reconcile (kind author); grader-cited, grader-paired (kind grader), each a stage record's
               ``seat``.
  BILLED       all four usage fields of every API message of every transcript whose task is a staged prompt file
               (oi791s1.meter.transcript_tokens / by_prompt, reused), over EVERY run root and EVERY transcript
               directory given in the one call (the authoring root's bill is counted with the grading root's, never
               carried by hand; a restart or a second session adds a directory). A re-dispatch counts twice.
  TEXT         a shard's render + prompt bytes / 3 x 1.1 (oi791s1.stagekit.text_tokens: the S1 unit, so the recorded
               multiples compare).
  m            per role, the larger of its CANARY multiple (its shards of a wave staged with ``canary``) and its
               multiple over everything read so far.
  NO SILENT GO a staged shard with an output or an audit record and no matched transcript REFUSES.

THE THREE LINES (the approved total and its ruling are REQUIRED arguments; VOID_ALLOWANCE = 1.15 is 7.3's allowance):
  ADMISSION (every wave)       billed + 1.15 x m(role) x (the wave's text) <= approved; a role with nothing read takes
                               the highest multiple on record for its kind (authors 12.75, graders 16.12).
  AUTHORING STOP (W-1 .. W-4)  authoring billed + 1.15 x m x (authoring text still to read) > AUTHORING_SHARE stops
                              (by more than AUTHORING_TIE_TOKENS: with no seat read the two are equal by construction,
                              review r1 L-2, and that tie reads GO)
                               every author dispatch; a seat with nothing read takes the larger multiple of the
                               seats already read (12.75 when none is). Text still to read: the larger of 7.3's plan
                               less what was read and what is staged unread.
  TRIAL STOP (G-2 and after)   billed + 1.15 x m x (ALL text still to read, both ways) > approved: no dispatch, to the
                               owner with the measured multiples. The grading ways' text still to read is G-1's.
The meter is the stop the approval needs, never a ceiling to spend up to."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import const as C
from .util import Refused


def text_tokens(n_bytes: float) -> float:
    return n_bytes / 3 * 1.10


def shard_rows(runs: Sequence[Path]) -> list[dict[str, Any]]:
    """Every staged shard of the run roots (their stage records), with its role, wave and canary mark."""
    out = []
    for run in runs:
        st = Path(run).absolute() / "stage"
        for p in sorted(st.glob("*.json")) if st.is_dir() else []:
            rec = json.loads(p.read_text(encoding="utf-8"))
            role = str(rec["seat"])
            if role not in C.METER_ROLES:
                raise Refused(f"stage record {p.name}: role {role!r} is not a meter role")
            canary = bool(rec.get("canary")) or rec.get("which") == "canary"
            for s in rec["shards"]:
                out.append(
                    {
                        **s,
                        "role": role,
                        "wave": rec["wave"],
                        "canary": canary,
                        "lo": Path(run).absolute() / "local-only",
                    }
                )
    return out


def measure(runs: Sequence[Path], transcript_dirs: Sequence[Path]) -> dict[str, Any]:
    """Billed and read text per role (all and canary), and the staged-unread text per role and per wave."""
    from oi791s1 import meter as M
    from oi791s1.pins import Refused as S1Refused

    try:
        found = M.by_prompt([Path(d) for d in transcript_dirs])
    except S1Refused as exc:
        raise Refused(str(exc)) from exc
    per: dict[str, dict[str, float]] = {}
    waves: dict[str, dict[str, Any]] = {}
    for s in shard_rows(runs):
        ts = found.get(str(Path(s["prompt_path"]).resolve()), [])
        spent = (
            Path(s["output_path"]).is_file()
            or (s["lo"] / "passes" / f"{s['shard_id']}.audit.json").is_file()
        )
        if spent and not ts:
            raise Refused(
                f"shard {s['shard_id']}: spent (an output or an audit) with no transcript: the meter refuses"
            )
        v = text_tokens(int(s["render_bytes"]) + int(s["prompt_bytes"]))
        k = per.setdefault(
            s["role"],
            dict.fromkeys(
                (
                    "billed",
                    "text",
                    "dispatches",
                    "canary_billed",
                    "canary_text",
                    "unread_text",
                    "read_bytes",
                ),
                0.0,
            ),
        )
        w = waves.setdefault(s["wave"], {"role": s["role"], "text": 0.0, "dispatched": 0})
        w["text"] += v
        if not ts:
            k["unread_text"] += v
            continue
        b = float(sum(M.transcript_tokens(t)["billed"] for t in ts))
        k["billed"] += b
        k["text"] += v * len(ts)
        k["dispatches"] += len(ts)
        k["read_bytes"] += int(s["render_bytes"]) + int(s["prompt_bytes"])
        w["dispatched"] += 1
        if s["canary"]:
            k["canary_billed"] += b
            k["canary_text"] += v * len(ts)
    kinds = {
        C.METER_ROLES.get(str(json.loads(p.read_text(encoding="utf-8"))["seat"]))
        for run in runs
        for p in sorted((Path(run).absolute() / "stage").glob("*.json"))
    }
    if "grader" in kinds and "author" not in kinds:
        # m-4 (review B.1: the authoring root is read in the same call): a grading call without it under-counts
        raise Refused(
            "the run roots hold grader shards but no authoring stage record: give the authoring run root too (m-4)"
        )
    return {"per": per, "waves": waves}


def multiple(k: Mapping[str, float]) -> float | None:
    """The larger of the canary multiple and the multiple over everything read; None when nothing is read."""
    got = [k["billed"] / k["text"]] if k.get("text") else []
    if k.get("canary_text"):
        got.append(k["canary_billed"] / k["canary_text"])
    return max(got) if got else None


def lines_for(
    m: Mapping[str, Any],
    *,
    approved: int,
    ruling: str,
    wave: str | None,
    trial: bool,
    grading_still: Mapping[str, float] | None = None,
) -> tuple[list[str], bool]:
    """The meter's lines and whether the governing line(s) STOP. ``wave``: the wave about to be dispatched (its
    ADMISSION, and the AUTHORING STOP when it is an authoring wave). ``trial``: read the TRIAL STOP (from G-2 on)."""
    if not ruling.strip() or approved <= 0:
        raise Refused("the approved total and its ruling id are required")
    if wave is None and not trial:
        # m-1: a meter call reads a governing line or refuses (never a GO that read none)
        raise Refused(
            "neither --wave nor --trial: no governing line read (m-1); name the wave about to be dispatched, or "
            "--trial from G-2 on"
        )
    grader_roles = {r for r, k in C.METER_ROLES.items() if k == "grader"}
    if trial and (grading_still is None or not grader_roles <= set(grading_still)):
        # m-3: the TRIAL STOP reads ALL text still to read; without both grading ways' figure it would under-count
        raise Refused(
            "--trial needs --grading-still-json with the text still to read of both grading ways ("
            + ", ".join(sorted(grader_roles))
            + ") (m-3)"
        )
    per = m["per"]
    billed = sum(v["billed"] for v in per.values())
    ms = {r: multiple(v) for r, v in per.items()}
    lines = [
        f"METER approved total {approved:,} billed tokens ({ruling}) | card {C.CARD_REV} | void allowance "
        f"{C.VOID_ALLOWANCE}"
    ]
    for r in sorted(per):
        v = per[r]
        mm = ms[r]
        lines.append(
            f"METER role {r}: billed {v['billed']:,.0f} | dispatches {v['dispatches']:,.0f} | m "
            + (
                f"{mm:.2f} (canary {v['canary_billed'] / v['canary_text']:.2f}; all {v['billed'] / v['text']:.2f})"
                if mm is not None and v["canary_text"]
                else (f"{mm:.2f}" if mm is not None else "none read")
            )
            + f" | staged unread {v['unread_text']:,.0f} text tokens"
        )
    lines.append(
        f"METER billed so far {billed:,.0f} (every role, every root and transcript directory given)"
    )
    stop = False
    if wave is not None:
        w = m["waves"].get(wave)
        if w is None:
            raise Refused(f"wave {wave} is not staged in the run roots given")
        if w["dispatched"]:
            lines.append(
                f"METER wave {wave}: {w['dispatched']} shard(s) already dispatched (a re-dispatch counts again)"
            )
        role = w["role"]
        kind = C.METER_ROLES[role]
        mm = ms.get(role)
        m_adm = mm if mm is not None else C.UNREAD_MULTIPLE[kind]
        proj = billed + C.VOID_ALLOWANCE * m_adm * w["text"]
        ok = proj <= approved
        stop |= not ok
        lines.append(
            f"METER ADMISSION wave {wave} ({role}): billed {billed:,.0f} + {C.VOID_ALLOWANCE} x m {m_adm:.2f}"
            f" ({'measured' if mm is not None else 'highest on record, nothing read'}) x text {w['text']:,.0f} = "
            f"{proj:,.0f} | approved {approved:,} -> "
            + ("ADMIT" if ok else "STOP: the wave is not dispatched")
        )
        if kind == "author":
            a_lines, a_stop = authoring_stop(per, ms)
            lines += a_lines
            stop |= a_stop
    if trial:
        t_lines, t_stop = trial_stop(per, ms, billed, approved, grading_still or {})
        lines += t_lines
        stop |= t_stop
    lines.append("METER verdict " + ("STOP" if stop else "GO"))
    return lines, stop


def authoring_stop(
    per: Mapping[str, Mapping[str, float]], ms: Mapping[str, float | None]
) -> tuple[list[str], bool]:
    roles = [r for r, k in C.METER_ROLES.items() if k == "author"]
    read = [ms[r] for r in roles if ms.get(r) is not None]
    fallback = max(read) if read else C.UNREAD_MULTIPLE["author"]
    billed = sum(per[r]["billed"] for r in roles if r in per)
    proj = billed
    parts = []
    for r in roles:
        v = per.get(r, {})
        plan = text_tokens(C.AUTHORING_PLAN_BYTES[r])
        still = max(
            plan - text_tokens(float(v.get("read_bytes", 0.0))),
            float(v.get("unread_text", 0.0)),
            0.0,
        )
        mm = ms.get(r) if ms.get(r) is not None else fallback
        proj += C.VOID_ALLOWANCE * float(mm or 0.0) * still
        parts.append(f"{r} m {float(mm or 0.0):.2f} still {still:,.0f}")
    # review r1 L-2: the comparison is strict and computed from the same byte plan as the share; a projection within
    # AUTHORING_TIE_TOKENS of the share (the case before any seat is read: equal by construction) is a tie and GO
    stop = proj - C.AUTHORING_SHARE > C.AUTHORING_TIE_TOKENS
    tie = not stop and abs(proj - C.AUTHORING_SHARE) <= C.AUTHORING_TIE_TOKENS
    return [
        f"METER AUTHORING STOP: authoring billed {billed:,.0f} + {C.VOID_ALLOWANCE} x m x text still to read ("
        + "; ".join(parts)
        + f") = {proj:,.0f} | the authoring share {C.AUTHORING_SHARE:,} (STOP only above it by more than "
        + f"{C.AUTHORING_TIE_TOKENS} token{'s' if C.AUTHORING_TIE_TOKENS != 1 else ''}; L-2) -> "
        + (
            "STOP: no further author dispatch; the controller is told"
            if stop
            else "GO (a tie with the share: with no seat read the projection equals it by construction)"
            if tie
            else "GO"
        )
    ], stop


def trial_stop(
    per: Mapping[str, Mapping[str, float]],
    ms: Mapping[str, float | None],
    billed: float,
    approved: int,
    grading_still: Mapping[str, float],
) -> tuple[list[str], bool]:
    grader_roles = [r for r, k in C.METER_ROLES.items() if k == "grader"]
    unread = [r for r in grader_roles if ms.get(r) is None]
    if unread:
        return [
            f"METER TRIAL STOP not readable: grading way(s) {', '.join(unread)} have no canary multiple yet "
            "(G-1 governs before G-2) -> STOP"
        ], True
    still = 0.0
    proj = billed
    parts = []
    for r in sorted(set(C.METER_ROLES)):
        v = per.get(r, {})
        s = (
            float(grading_still.get(r, 0.0))
            if C.METER_ROLES[r] == "grader"
            else float(v.get("unread_text", 0.0))
        )
        s = max(s, float(v.get("unread_text", 0.0)))
        mm = ms.get(r)
        if mm is None:
            mm = max(x for x in ms.values() if x is not None)
        proj += C.VOID_ALLOWANCE * mm * s
        still += s
        parts.append(f"{r} m {mm:.2f} still {s:,.0f}")
    stop = proj > approved
    return [
        f"METER TRIAL STOP: billed {billed:,.0f} + {C.VOID_ALLOWANCE} x m x all text still to read ("
        + "; ".join(parts)
        + f") = {proj:,.0f} | approved {approved:,} -> "
        + (
            "STOP: no dispatch; to the owner with the measured multiples (section 8's draft)"
            if stop
            else "GO"
        )
    ], stop
