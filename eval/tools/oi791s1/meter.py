"""THE SPEND STOP RULE of the S1 passage read (card section 6; OD-2's named quantity), as code.

  text volume   = the bytes of the rendered prompt files of a step (each shard's render file and prompt file), as
                  tokens at bytes / 3 plus 10 % (cost.py's `tok`). A shard read twice (a re-dispatch) counts twice.
  billed tokens = input plus output tokens of the step's agent transcripts as their usage fields record them, cache
                  reads and cache writes counted at their token counts: the sum of input_tokens, output_tokens,
                  cache_creation_input_tokens and cache_read_input_tokens over every API message of every transcript
                  whose task names a staged prompt file, superseded and quarantined transcripts included. A transcript
                  repeats one message on several lines with the same usage, so messages are counted once by id.
                  The billed figure is PRINTED three ways (D-973): all four usage fields (the figure above;
                  the STOP rule reads this one and no other), cache reads excluded, and cache reads weighted 0.1.
  m             = billed tokens / text volume, for authors and for readers apart. The readers' m is read ONLY on
                  shards cut at the main read's budget (the kit's 580,000 bytes; D-1011): a canary at another
                  budget (--budget-kb) is billed and counted as read, its m printed report-only; reader shards read
                  with no canary at the main budget read REFUSE the projection. Until a kind has been dispatched
                  its m is the planning figure (cost.py M0 = 3), printed as ASSUMED. Once measured, the rule uses the
                  larger of the canary waves' m and the m over everything read so far.
  STOP, and return to the owner with m, when: billed so far + m x (text volume still to read) is above the approved
  total.

ONE UNIT. m divides by the kit's own rendered bytes, so the text still to read is counted in the kit's own rendered
bytes too, never in cost.py's planning bytes (the kit's records are larger):
  readers  from the FROZEN SETS, with the kit's own renderer: the rendered bytes of every item's reader record, times
           (2 reads + the plan's third reads) x (1 + the planted share), plus one prompt file a shard. Before the
           sets exist (the author canary) the card's stand-in plan stands in, and the line says so: for the planned
           scope cost.py's label_t, for a block cost.py's with-block stand-in (label_t at the with-block sizes minus
           the planned label_t; the third review's r3-n2: a block's author waves get a reading before its sets
           freeze). Once a reader shard of a metered scope is staged the sets MUST be given.
  authors  a role's planned seeds (its questions over the planning acceptance) times the rendered bytes a seed of
           that role measured on what is staged; the card's stand-in plan for a role with nothing staged, and the
           line says so. The measured acceptance is not used: when it runs under the plan, more seeds are staged,
           and the next meter run counts them.
  The text still to read of a kind is the larger of (that plan minus what was read, each shard's text subtracted
  ONCE however often it was dispatched) and (what is staged and unread). m still counts a re-dispatch twice: both
  were billed.

THE SETS ARE THIS RUN'S (the second review's MAJOR-1r). Every reader stage record names the sha256 of the set
manifests it was cut from (stage-reads and stage-owed record the --sets they were given). With --sets the meter
REFUSES:
  - a reader stage record of a metered scope that names no set manifest, or names one that --sets does not hold
    (a foreign or a stand-in set directory, or a block's directory without the planned one: never a GO on them);
    --sets may hold MORE directories than a record names (the planned meter may be given the blocks' too);
  - a staged reader pair of a metered scope (planted passages excluded) that the sets given do not hold;
  - a metered scope (planned, doc-block, subj-block; never "repair", whose pairs are the planned and the blocks')
    with no item in the sets given, and two set directories of one scope;
  - a metered BLOCK scope whose given directory's set manifest is not the one its passing gate recorded in the
    planned directory given (<planned>/gated-<scope>.sha256; the third review's r3-n1). A block is gated before its
    reads, so this holds before the block's first reader wave too; no planned directory, no record, or another
    manifest refuses.

NO SILENT GO. A staged shard that has an output file or an audit record and no matched transcript REFUSES the meter: its tokens were
spent and are not in the sum (a wrong transcript directory, or a run before the transcripts were written).

The approved total is an ARGUMENT with its ruling id, never a default. It covers the planned read only: a shard of a
block or of a repair (a rescue and what follows from it) is never counted inside it; such shards are listed apart with
what they billed, and metered by a call that names their scope with its own approval.

THE CARRY (R-145-23, D-1007). The card's one METER-CARRY line names billed tokens spent in an EARLIER run root of this
read (r4: the r3 author canary, 296,277, in the r3 root) and that root. `meter` reads that line from the pinned card on
every call (never an argument, so it cannot be left out) and, when the metered scopes include "planned" and the run
root is not the carried root, adds it to the billed figure, so the STOP rule's projection holds it; its cache reads go
into the two report-only billed figures. It never enters an m (those transcripts read another root's text). On the
carried root itself it is not added (its transcripts are counted there) and nothing is printed for it. A run root with
a staged shard whose prompt file sits under the carried root REFUSES: those transcripts would be counted twice."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from gradekit import shard_budget as SB

from . import gates, pins, stagekit
from .pins import Refused

USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)
#: REPORT-ONLY reader multiples printed beside the STOP rule's projection while the readers' m is still ASSUMED (card
#: r4, D-998; review-seedq MAJOR-1). The STOP rule never reads them.
#:   6.10  OI-1108's held-out label round on THIS meter's unit: 24,915,594 billed tokens (all four usage fields) over
#:         (11,710,324 staged bytes - 90 shards x 6,372 rubric bytes) / 3 x 1.1. OI-1108 printed 5.80 on its own unit,
#:         which also counts the rubric (s145-oi779 card/probes/cost.out#COST measured multiple). A LOWER anchor: its
#:         shards were staged at 160,000 bytes (median about 129 KB) for another task; S1's reader shards are packed
#:         to 580,000 bytes, a shape no round on this host has been read at.
#:   8, 10, 12  MODEL-BASED (the reviewer's turn model at 580 KB shards; it missed LOW on the one measured shard above
#:         300 KB); not measurements.
ALT_READER_M = (
    ("OI-1108 measured on this meter's unit, a LOWER anchor", 6.10),
    ("OI-1108 as it printed it, on its own unit", 5.80),
    ("model-based, 580 KB shards", 8.0),
    ("model-based, 580 KB shards, high", 10.0),
    ("model-based, 580 KB shards, higher", 12.0),
)
#: REPORT-ONLY: the readers' text volume if reader shards were staged at this budget (OI-1108's) instead of the
#: kit's 580,000: more lanes, so more prompt files and, at MIN_PLANTED a lane, more planted reads. The plan is not
#: changed; this only makes the alternative computable.
ALT_SHARD_BYTES = 160_000
AUTHOR_ROLES = {"doc-author": "DOC", "subj-author": "SUBJ"}
BLOCK_OF = {"DOC": "doc-block", "SUBJ": "subj-block"}
STYLE_OF = {b: s for s, b in BLOCK_OF.items()}
#: The card's carry line (section 6, r4): exactly one in the pinned card.
CARRY_RE = re.compile(
    r"^[ ]*METER-CARRY: billed ([0-9]+) cache_read ([0-9]+) from (\S+) stages (\S+) \(([^)]*)\)[ ]*$",
    re.M,
)


def card_carry() -> dict[str, Any]:
    """The pinned card's METER-CARRY line: {billed, cache_read, root (repo-relative), stages, ruling}. ``stages``:
    {stage record name: its sha256's first 12 hex}, every stage record the carried root holds (the root is FROZEN)."""
    found = CARRY_RE.findall(pins.pinned(pins.CARD).read_text(encoding="utf-8"))
    if len(found) != 1:
        raise Refused(f"the card holds {len(found)} METER-CARRY lines, exactly one is registered")
    billed, cache, root, stages_s, ruling = found[0]
    if int(cache) > int(billed):
        raise Refused("METER-CARRY: its cache reads exceed its billed tokens")
    stages: dict[str, str] = {}
    for part in stages_s.split(","):
        name, _, sha = part.partition("=")
        if not name or len(sha) != 12 or name in stages:
            raise Refused(f"METER-CARRY: malformed stages entry {part!r}")
        stages[name] = sha
    return {
        "billed": int(billed),
        "cache_read": int(cache),
        "root": root,
        "stages": stages,
        "ruling": ruling,
    }


def _under(path: Path, rel: str) -> bool:
    """Whether ``path`` (resolved) is the repo-relative directory ``rel`` of some checkout, or sits under it."""
    want = Path(rel).parts
    parts = path.resolve().parts
    return any(parts[i : i + len(want)] == want for i in range(len(parts) - len(want) + 1))


def carried(
    run: Path,
    stages: Sequence[Mapping[str, Any]],
    scopes: Sequence[str],
    carry: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """The carry this meter adds, or None (no carry given, no planned scope, or the run IS the carried root).

    The carried root is recognised by its path AND its contents: a run whose path ends in the carried root's must
    hold exactly the stage records the METER-CARRY line pins (names and sha256), else it refuses. So a fresh root at
    that relative path in another checkout cannot drop the carry (review REVIEW-S1R4-CARRY m1), and a stage added to
    the frozen r3 root, whose spend the fixed figure would miss, refuses too (m2). A root nested UNDER the carried
    root refuses below as a double count (fail-closed; n1)."""
    if not carry or "planned" not in scopes:
        return None
    want = Path(str(carry["root"])).parts
    if run.resolve().parts[-len(want) :] == want:
        d = run.resolve() / "stage"
        have = (
            {f.stem: pins.sha_file(f)[:12] for f in sorted(d.glob("*.json"))} if d.is_dir() else {}
        )
        if have != dict(carry.get("stages") or {}):
            raise Refused(
                f"this run root sits at the carried root's path {carry['root']} but its stage records "
                f"({', '.join(f'{k}={v}' for k, v in have.items()) or 'none'}) are not the ones the METER-CARRY line "
                "pins: not the carried (frozen) r3 root; a new root takes a new path"
            )
        return None
    for rec in stages:
        for s in rec["shards"]:
            if _under(Path(s["prompt_path"]), str(carry["root"])):
                raise Refused(
                    f"shard {s['shard_id']} of this run root has its prompt under the carried root {carry['root']}: "
                    "its transcripts would be counted twice (once here, once in the carry)"
                )
    return dict(carry)


def transcript_tokens(path: Path) -> dict[str, int]:
    """Billed tokens of one agent transcript, each API message counted once."""
    per: dict[str, dict[str, int]] = {}
    anon = 0
    for ln in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        if not ln.strip():
            continue
        try:
            row = json.loads(ln)
        except json.JSONDecodeError:
            continue
        msg = row.get("message") if isinstance(row, dict) else None
        if (
            row.get("type") != "assistant"
            or not isinstance(msg, dict)
            or not isinstance(msg.get("usage"), dict)
        ):
            continue
        mid = msg.get("id")
        if not isinstance(mid, str):
            anon += 1
            mid = f"\0line{anon}"
        cur = per.setdefault(mid, dict.fromkeys(USAGE_FIELDS, 0))
        for f in USAGE_FIELDS:
            v = msg["usage"].get(f)
            if isinstance(v, int) and not isinstance(v, bool):
                cur[f] = max(cur[f], v)
    out = {f: sum(m[f] for m in per.values()) for f in USAGE_FIELDS}
    out["messages"] = len(per)
    out["billed"] = sum(out[f] for f in USAGE_FIELDS)
    return out


def by_prompt(transcript_dirs: Sequence[Path]) -> dict[str, list[Path]]:
    """{prompt path: its transcripts}, by the transcript audit's own reading of a transcript's task."""
    ra = stagekit.round_audit()
    out: dict[str, list[Path]] = {}
    try:
        found = ra._transcripts([Path(d) for d in transcript_dirs])
    except ra.AuditError as exc:
        raise Refused(str(exc)) from exc
    for f, _rows, task, _ts in found:
        if task:
            out.setdefault(str(Path(task).resolve()), []).append(f)
    return out


def card_cost() -> dict[str, Any]:
    """cost.py's own names on the card's stand-in volumes at the planned sizes."""
    return pins.cost_ns(
        pins.pinned(f"{pins.CARD_REL}/probes/set-volumes.json"),
        pins.PLANNED["DOC"],
        pins.PLANNED["SUBJ"],
    )


def reader_plan(items: Sequence[Mapping[str, Any]], ns: Mapping[str, Any]) -> float:
    """The readers' text volume for ``items`` in the kit's own rendered bytes: every item's reader record as the
    kit renders it, times (reads + planned third reads) x (1 + planted share), plus one prompt file a shard."""
    from oi341x_labelkit import render

    from . import labels

    if not items:
        return 0.0
    body = 0
    for it in items:
        rec = labels.reader_record(
            {"qid": it["qid"], "pid": it["pid"], "host": it, "item": it}, "0" * 32, "meter"
        )
        body += len(render([rec], "pass1").encode("utf-8")) + 1
    total = body * (ns["READS"] + ns["THIRD"]) * (1 + ns["PLANTED"])
    rubric = pins.pinned(pins.RUBRIC_READ)
    usable = SB.BYTE_BUDGET - rubric.stat().st_size - labels.PROMPT_RESERVE
    prompt = len(
        labels.prompt_text("r00000000-00", 1, rubric, Path("/x" * 70), Path("/y" * 70)).encode(
            "utf-8"
        )
    )
    return stagekit.text_tokens(total + math.ceil(total / usable) * prompt)


def text_at_budget(
    body_bytes: float, units: float, budget: int, rubric_bytes: int, prompt_bytes: int
) -> tuple[float, int]:
    """(text tokens, lanes) of a reader read whose rendered records total ``body_bytes`` over ``units`` reads (the
    planted share included), staged at ``budget`` bytes a shard: one prompt file a lane, and planted reads raised to
    MIN_PLANTED a lane when the planted share falls short (labels.stage_wave's rule)."""
    from . import labels

    usable = budget - rubric_bytes - labels.PROMPT_RESERVE
    if usable <= 0 or units <= 0:
        raise Refused("a shard budget under the rubric and the prompt reserve")
    unit_b = body_bytes / units
    planted = units * labels.PLANTED_SHARE / (1 + labels.PLANTED_SHARE)
    body = body_bytes
    lanes = math.ceil(body / usable)
    for _ in range(5):
        body = body_bytes + max(0.0, labels.MIN_PLANTED * lanes - planted) * unit_b
        lanes = math.ceil(body / usable)
    return stagekit.text_tokens(body + lanes * prompt_bytes), lanes


def _reader_fixed() -> tuple[int, int]:
    from . import labels

    rubric = pins.pinned(pins.RUBRIC_READ)
    prompt = len(
        labels.prompt_text("r00000000-00", 1, rubric, Path("/x" * 70), Path("/y" * 70)).encode(
            "utf-8"
        )
    )
    return rubric.stat().st_size, prompt


def reader_body(items: Sequence[Mapping[str, Any]], ns: Mapping[str, Any]) -> tuple[float, float]:
    """(rendered bytes, reads) of the readers' records for ``items``: (2 reads + third reads) x (1 + planted)."""
    from oi341x_labelkit import render

    from . import labels

    body = 0
    for it in items:
        rec = labels.reader_record(
            {"qid": it["qid"], "pid": it["pid"], "host": it, "item": it}, "0" * 32, "meter"
        )
        body += len(render([rec], "pass1").encode("utf-8")) + 1
    k = (ns["READS"] + ns["THIRD"]) * (1 + ns["PLANTED"])
    return body * k, len(items) * k


def read_state(
    stages: Sequence[Mapping[str, Any]],
    transcripts: Mapping[str, Sequence[Path]],
    scopes: Sequence[str],
) -> dict[str, Any]:
    """Per role of the scopes metered: what is staged, what was read, what it billed. Refuses a shard that has an
    output and no transcript, whatever its scope."""
    out: dict[str, Any] = {"outside": {}, "roles": {}}
    orphans: list[str] = []
    for rec in sorted(stages, key=lambda r: r["seq"]):
        inside = rec["scope"] in scopes
        role = rec["role"]
        st = out["roles"].setdefault(
            role,
            {
                "kind": rec["kind"], "shards": 0, "read_shards": 0, "transcripts": 0, "billed": 0, "units": 0,
                "text": 0.0, "text_read": 0.0, "text_read_once": 0.0, "text_unread": 0.0, "canary_billed": 0,
                "canary_text": 0.0, "cache_read": 0, "m_billed": 0, "m_text": 0.0,
            },
        )  # fmt: skip
        for s in rec["shards"]:
            ts = transcripts.get(str(Path(s["prompt_path"]).resolve()), [])
            counted = [transcript_tokens(t) for t in ts]
            billed = sum(c["billed"] for c in counted)
            lo = Path(s["output_path"]).parents[2]  # <run>/local-only
            audited = lo / "passes" / f"{s['shard_id']}.audit.json"
            was_voided = (
                lo.parent / "void" / f"{s['shard_id']}.json"
            )  # a void moved the output: still dispatched
            if not ts and (
                Path(s["output_path"]).is_file() or audited.is_file() or was_voided.is_file()
            ):
                orphans.append(s["shard_id"])
            if not inside:
                o = out["outside"].setdefault(rec["scope"], {"shards": 0, "billed": 0})
                o["shards"] += 1
                o["billed"] += billed
                continue
            st["shards"] += 1
            st["units"] += s["records"]
            st["text"] += s["text_tokens"]
            st["transcripts"] += len(ts)
            st["billed"] += billed
            st["cache_read"] += sum(c["cache_read_input_tokens"] for c in counted)
            # D-1011: the STOP rule's m reads only shards cut at the budget the main read uses (a reader canary at
            # another budget is billed and counted as read, but its m is report-only)
            at_main = (rec.get("budget") or SB.BYTE_BUDGET) == SB.BYTE_BUDGET
            if ts:
                st["read_shards"] += 1
                st["text_read"] += s["text_tokens"] * len(ts)  # a re-dispatch was billed twice
                st["text_read_once"] += s[
                    "text_tokens"
                ]  # for the text still to read: read once is read
                if at_main:
                    st["m_billed"] += billed
                    st["m_text"] += s["text_tokens"] * len(ts)
                if rec.get("canary") and at_main:
                    st["canary_billed"] += billed
                    st["canary_text"] += s["text_tokens"] * len(ts)
            else:
                st["text_unread"] += s["text_tokens"]
    if orphans:
        raise Refused(
            f"{len(orphans)} staged shards have an output file or an audit record and NO matched transcript (first: "
            f"{orphans[0]}): their "
            "tokens are spent and not counted. Give the directories that hold this round's transcripts; no figure "
            "is printed without them"
        )
    return out


def reader_canary_by_budget(
    stages: Sequence[Mapping[str, Any]],
    transcripts: Mapping[str, Sequence[Path]],
    scopes: Sequence[str],
) -> dict[int, dict[str, float]]:
    """REPORT-ONLY (D-1011): the reader-canary waves' billed tokens and text read, by the byte budget their shards
    were cut at (the kit's, or a --budget-kb canary's), so each shape's m is printed apart. The STOP rule's canary m
    pools them."""
    out: dict[int, dict[str, float]] = {}
    for rec in stages:
        if rec["role"] != "reader" or not rec.get("canary") or rec["scope"] not in scopes:
            continue
        b = out.setdefault(
            int(rec.get("budget") or SB.BYTE_BUDGET), {"billed": 0.0, "text": 0.0, "shards": 0.0}
        )
        for sh in rec["shards"]:
            ts = transcripts.get(str(Path(sh["prompt_path"]).resolve()), [])
            if ts:
                b["billed"] += sum(transcript_tokens(t)["billed"] for t in ts)
                b["text"] += sh["text_tokens"] * len(ts)
                b["shards"] += 1
    return out


def canary_style_mix(
    run: Path, stages: Sequence[Mapping[str, Any]], set_items: Sequence[Mapping[str, Any]]
) -> dict[str, dict[str, int]]:
    """REPORT-ONLY (review REVIEW-S1-RCANARY m2): the reader canary's pairs by question style beside the planned
    read's. The canary's m is not separable by style (every shard mixes the styles), so its mix is printed instead."""
    from . import labels

    style = {(str(i["qid"]), str(i["pid"])): str(i["stratum"]) for i in set_items}
    waves = {r["wave"] for r in stages if r["role"] == "reader" and r.get("canary")}
    canary: dict[str, int] = {}
    for reg in labels.registries(run):
        if reg["wave"] not in waves:
            continue
        for rows in reg["shards"].values():
            for row in rows:
                if not row["planted"]:
                    k = style.get((str(row["qid"]), str(row["pid"])), "?")
                    canary[k] = canary.get(k, 0) + 1
    planned: dict[str, int] = {}
    for i in set_items:
        if i["scope"] == "planned":
            planned[str(i["stratum"])] = planned.get(str(i["stratum"]), 0) + 1
    return {"canary": canary, "planned": planned}


def still_to_read(
    state: Mapping[str, Any],
    scopes: Sequence[str],
    ns: Mapping[str, Any],
    set_items: Sequence[Mapping[str, Any]] | None,
) -> dict[str, dict[str, Any]]:
    """{role: {still, source}}: the text volume each role still has to read, in the kit's rendered bytes."""
    out: dict[str, dict[str, Any]] = {}
    for role, style in AUTHOR_ROLES.items():
        st = state["roles"].get(role)
        questions = (pins.PLANNED[style] if "planned" in scopes else 0) + (
            pins.WITH_BLOCK[style] - pins.PLANNED[style] if BLOCK_OF[style] in scopes else 0
        )
        seeds = questions / ns["ACCEPT"]  # cost.py's own planned seeds (a share, not rounded up)
        if st and st["units"]:
            per_seed, source = (
                st["text"] / st["units"],
                f"{seeds:.0f} planned seeds x the staged bytes a seed",
            )
        else:
            # cost.py's own author arithmetic for one style alone, per planned seed
            alone = ns["plan"](
                *((pins.PLANNED["DOC"], 0) if style == "DOC" else (0, pins.PLANNED["SUBJ"]))
            )[3]
            per_seed = alone / (pins.PLANNED[style] / ns["ACCEPT"])
            source = (
                f"{seeds:.0f} planned seeds x the card's stand-in bytes a seed (nothing staged)"
            )
        read = st["text_read_once"] if st else 0.0
        unread = st["text_unread"] if st else 0.0
        out[role] = {"still": max(seeds * per_seed - read, unread, 0.0), "source": source}
    st = state["roles"].get("reader")
    read = st["text_read_once"] if st else 0.0
    unread = st["text_unread"] if st else 0.0
    if set_items is not None:
        mine = [i for i in set_items if i["scope"] in scopes]
        plan, source = (
            reader_plan(mine, ns),
            f"the frozen sets ({len(mine)} pairs), the kit's renderer",
        )
    elif st and st["shards"]:
        raise Refused(
            "reader shards are staged: the readers' remaining text is taken from the FROZEN SETS (--sets), never "
            "from the card's stand-in plan"
        )
    elif "planned" in scopes or any(b in scopes for b in STYLE_OF):
        plan, parts = 0.0, []
        if "planned" in scopes:
            plan += float(ns["label_t"])
            parts.append("the card's stand-in plan (no frozen sets yet)")
        for block, style in STYLE_OF.items():
            if block in scopes:
                sizes = dict(pins.PLANNED, **{style: pins.WITH_BLOCK[style]})
                plan += ns["plan"](sizes["DOC"], sizes["SUBJ"])[2] - float(ns["label_t"])
                parts.append(
                    f"cost.py's with-block stand-in for {block} (label_t at the with-block sizes minus the "
                    "planned label_t; no frozen sets yet, no reader shard of it staged)"
                )
        source = " + ".join(parts)
    else:
        raise Refused("a repair's readers are metered from the frozen sets (--sets)")
    out["reader"] = {"still": max(plan - read, unread, 0.0), "source": source}
    # report-only: the same readers staged at ALT_SHARD_BYTES (planned scope or frozen sets only)
    alt_body: tuple[float, float] | None = None
    if set_items is not None:
        mine = [i for i in set_items if i["scope"] in scopes]
        if mine:
            alt_body = reader_body(mine, ns)
    elif "planned" in scopes:
        reads = float(ns["plan"](pins.PLANNED["DOC"], pins.PLANNED["SUBJ"])[1])
        alt_body = (reads * float(ns["UNIT"]), reads)
    if alt_body is not None:
        rub, prm = _reader_fixed()
        t_alt, lanes_alt = text_at_budget(alt_body[0], alt_body[1], ALT_SHARD_BYTES, rub, prm)
        t_kit, lanes_kit = text_at_budget(alt_body[0], alt_body[1], SB.BYTE_BUDGET, rub, prm)
        out["reader"]["alt_shards"] = {
            "budget": ALT_SHARD_BYTES,
            "lanes": lanes_alt,
            "lanes_kit": lanes_kit,
            "text_kit_formula": t_kit,
            "still": max(out["reader"]["still"] + (t_alt - t_kit), 0.0),
        }
    return out


def check_sets(
    run: Path,
    stages: Sequence[Mapping[str, Any]],
    scopes: Sequence[str],
    set_items: Sequence[Mapping[str, Any]],
    set_manifests: Sequence[str],
    set_scopes: Sequence[Sequence[str]] = (),
    block_gates: Mapping[str, tuple[str, str | None]] | None = None,
) -> None:
    """Refuse unless the sets given are the ones this run's reader shards of the metered scopes were cut from (the
    module doc, THE SETS ARE THIS RUN'S). ``set_manifests``: the sha256 of each set-manifest.json given;
    ``set_scopes``: the scopes each given directory holds; ``block_gates``: {block scope: (the sha256 of the given
    directory's set manifest, the sha256 its passing gate recorded in the planned directory given, or None)}, from
    ``gate_records`` (None or a missing scope refuses a metered block: fails closed)."""
    from . import labels

    flat = [sc for one in set_scopes for sc in set(one)]
    if len(set(flat)) != len(flat):
        raise Refused(
            "two set directories given hold the same scope: give each scope's directory once"
        )
    for scope in scopes:
        if scope != "repair" and not any(i["scope"] == scope for i in set_items):
            raise Refused(
                f"the sets given hold no {scope} item: give the set directories this scope was frozen in (the "
                "planned one first)"
            )
    for scope in scopes:
        if scope not in STYLE_OF:
            continue
        have_sha, recorded = (block_gates or {}).get(scope, ("", None))
        if recorded is None:
            raise Refused(
                f"no passing gate of the {scope} block is recorded in the planned directory given "
                f"({gates.GATED.format(scope=scope)}): give the planned directory and the block's, after its gate "
                "passed (`gates --sets <planned> ... <block>`)"
            )
        if have_sha != recorded:
            raise Refused(
                f"the {scope} directory given (manifest sha256 {have_sha[:12]}) is not the one whose gate passed "
                f"on these planned sets (sha256 {recorded[:12]}): give this run's {scope} directory"
            )
    given = set(set_manifests)
    mine = [r for r in stages if r["role"] == "reader" and r["scope"] in scopes]
    for rec in mine:
        named = set(rec.get("set_manifests") or ())
        if not named:
            raise Refused(
                f"reader wave {rec['wave']} names no set manifest: it was not staged from frozen set directories "
                "by stage-reads or stage-owed, and the meter cannot tell which sets it was cut from"
            )
        if not named <= given:
            raise Refused(
                f"reader wave {rec['wave']} was cut from {len(named - given)} set manifest(s) that --sets does not "
                "hold: give this run's set directories (never a stand-in's or another run's)"
            )
    waves = {r["wave"] for r in mine}
    have = {(i["qid"], i["pid"]) for i in set_items}
    staged = {
        (row["qid"], row["pid"])
        for reg in labels.registries(run)
        if reg["wave"] in waves
        for rows in reg["shards"].values()
        for row in rows
        if not row["planted"]
    }
    if staged - have:
        raise Refused(
            f"{len(staged - have)} staged reader pairs of the metered scopes are not in the sets given: give this "
            "run's set directories"
        )


def gate_records(set_dirs: Sequence[Path]) -> dict[str, tuple[str, str | None]]:
    """{block scope given: (its directory's set-manifest sha256, the sha256 recorded for it by a passing gate in the
    planned directory given, or None when there is no planned directory or no record)}."""
    planned: Path | None = None
    held: dict[str, str] = {}
    for d in (Path(x).resolve() for x in set_dirs):
        man = d / "set-manifest.json"
        found = {p["scope"] for p in json.loads(man.read_text(encoding="utf-8"))["pairs"]}
        if found == {"planned"}:
            planned = d
        for sc in found & set(STYLE_OF):
            held[sc] = pins.sha_file(man)
    out: dict[str, tuple[str, str | None]] = {}
    for sc, sha in held.items():
        rec = planned / gates.GATED.format(scope=sc) if planned is not None else None
        out[sc] = (
            sha,
            rec.read_text(encoding="utf-8").strip() if rec is not None and rec.is_file() else None,
        )
    return out


def project(
    state: Mapping[str, Any],
    still: Mapping[str, Mapping[str, Any]],
    approved: int,
    m0: float,
    carry: Mapping[str, Any] | None = None,
    need_canary: bool = True,
) -> dict[str, Any]:
    """``carry``: billed tokens of an earlier run root (THE CARRY): in billed and the projection, never in an m.
    ``need_canary`` (the planned scope): once a reader shard is read, the readers' m needs a reader canary read at
    the main read's budget; a block's or a repair's meter (no canary of its own) needs a shard read at that budget."""
    c_billed = int(carry["billed"]) if carry else 0
    billed = sum(st["billed"] for st in state["roles"].values()) + c_billed
    proj = float(billed)
    per: dict[str, Any] = {}
    for kind in stagekit.KINDS:
        roles = [st for st in state["roles"].values() if st["kind"] == kind]
        text_read = sum(st.get("m_text", st["text_read"]) for st in roles)
        c_text = sum(st["canary_text"] for st in roles)
        if (
            kind == "reader"
            and sum(st["text_read"] for st in roles) > 0
            and not (c_text if need_canary else text_read)
        ):
            raise Refused(
                f"reader shards were read but no reader canary at the main read's budget ({SB.BYTE_BUDGET:,} bytes) "
                "has been: the STOP rule reads the readers' m at that budget only (D-1011); no projection"
            )
        if text_read > 0:
            m_all = sum(st.get("m_billed", st["billed"]) for st in roles) / text_read
            m_first = sum(st["canary_billed"] for st in roles) / c_text if c_text else m_all
            m, measured = max(m_all, m_first), True
        else:
            m_all = m_first = m = m0
            measured = False
        mine = [v for role, v in still.items() if (role == "reader") == (kind == "reader")]
        vol = sum(v["still"] for v in mine)
        per[kind] = {"m": m, "m_first": m_first, "m_all": m_all, "measured": measured, "still": vol}
        proj += m * vol
    cache_read = sum(st["cache_read"] for st in state["roles"].values()) + (
        int(carry["cache_read"]) if carry else 0
    )
    alt: dict[str, float] = {}
    alt_shards: dict[str, float] = {}
    if not per["reader"]["measured"]:
        for name, m_alt in ALT_READER_M:
            alt[name] = proj + (m_alt - per["reader"]["m"]) * per["reader"]["still"]
        sh = still.get("reader", {}).get("alt_shards")
        if sh:
            base = proj - per["reader"]["m"] * per["reader"]["still"]
            for name, m_alt in ALT_READER_M[:1]:
                alt_shards[name] = base + m_alt * sh["still"]
    return {
        "billed": billed,
        "carried": c_billed,
        # card r4: printed beside the STOP rule's figure, never read by it
        "alt_reader": alt,
        "alt_reader_shards": alt_shards,
        # D-973: printed beside the STOP rule's figure, never read by it
        "billed_no_cache_read": billed - cache_read,
        "billed_cache_read_0_1": billed - 0.9 * cache_read,
        "projection": proj,
        "approved": approved,
        "stop": proj > approved,
        "per": per,
    }


def report(
    run: Path,
    transcript_dirs: Sequence[Path],
    approved: int,
    ruling: str,
    scopes: Sequence[str] = ("planned",),
    set_items: Sequence[Mapping[str, Any]] | None = None,
    set_manifests: Sequence[str] = (),
    set_scopes: Sequence[Sequence[str]] = (),
    block_gates: Mapping[str, tuple[str, str | None]] | None = None,
    carry: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """``set_items``, ``set_manifests``, ``set_scopes``: the items of the --sets directories, each directory's
    set-manifest.json sha256 and the scopes each holds (None, (), () when no --sets was given); ``block_gates``:
    ``gate_records`` of the --sets directories; ``carry``: ``card_carry()`` (the CLI always passes it)."""
    ns = card_cost()
    stages = stagekit.stage_records(run)
    tmap = by_prompt(transcript_dirs)
    state = read_state(stages, tmap, scopes)
    if set_items is not None:
        check_sets(run, stages, scopes, set_items, set_manifests, set_scopes, block_gates)
    still = still_to_read(state, scopes, ns, set_items)
    c = carried(run, stages, scopes, carry)
    p = project(state, still, approved, float(ns["M0"]), c, need_canary="planned" in scopes)
    lines = [
        f"S1 METER approved total {approved:,} billed tokens ({ruling}); scope {', '.join(scopes)}"
    ]
    for kind in stagekit.KINDS:
        roles = {r: st for r, st in state["roles"].items() if st["kind"] == kind}
        pk = p["per"][kind]
        how = (
            f"m MEASURED {pk['m']:.2f} (canary waves {pk['m_first']:.2f}; everything read {pk['m_all']:.2f}; the "
            "larger is used)"
            if pk["measured"]
            else f"m ASSUMED {pk['m']:.1f}, the planning figure: no shard of this kind was dispatched"
        )
        lines.append(
            f"S1 METER {kind}s: shards staged {sum(st['shards'] for st in roles.values())}, read "
            f"{sum(st['read_shards'] for st in roles.values())} ({sum(st['transcripts'] for st in roles.values())} "
            f"transcripts) | text volume read {sum(st['text_read'] for st in roles.values()) / 1e6:.3f}M tokens | "
            f"billed {sum(st['billed'] for st in roles.values()):,} | {how} | text volume still to read "
            f"{pk['still'] / 1e6:.3f}M"
        )
        for role, v in still.items():
            if (role == "reader") == (kind == "reader"):
                lines.append(
                    f"S1 METER   {role}: still {v['still'] / 1e6:.3f}M tokens, from {v['source']}"
                )
    for scope, o in sorted(state["outside"].items()):
        lines.append(
            f"S1 METER NOT inside this approval: scope {scope}, {o['shards']} shards staged, billed {o['billed']:,} "
            "(a block or a repair is metered with its own --scope, --approved and --ruling)"
        )
    by_budget = reader_canary_by_budget(stages, tmap, scopes)
    for budget, b in sorted(by_budget.items()):
        if b["text"]:
            lines.append(
                f"S1 METER report-only, never read by the STOP rule: reader canary at {budget:,}-byte shards: "
                f"{int(b['shards'])} shards read, text {b['text'] / 1e6:.3f}M, billed {int(b['billed']):,} -> m "
                f"{b['billed'] / b['text']:.2f}"
            )
    if set_items is not None and any(b["text"] for b in by_budget.values()):
        mix = canary_style_mix(run, stages, set_items)

        def shares(d: Mapping[str, int]) -> str:
            n = sum(d.values()) or 1
            return ", ".join(f"{k} {v} ({v / n:.2f})" for k, v in sorted(d.items()))

        lines.append(
            f"S1 METER report-only, never read by the STOP rule: reader canary pairs by style {shares(mix['canary'])} "
            f"| the planned read's {shares(mix['planned'])}; the canary's m is not separable by style (each shard "
            "mixes the styles)"
        )
    if c:
        lines.append(
            f"S1 METER carried into billed so far ({c['ruling']}; the card's METER-CARRY line): {c['billed']:,} "
            f"billed tokens (cache reads {c['cache_read']:,}) spent in the run root {c['root']}; never in an m"
        )
    lines.append(
        f"S1 METER billed so far, three ways (D-973): all four usage fields {p['billed']:,} (the STOP rule reads "
        f"this one) | cache reads excluded {p['billed_no_cache_read']:,} | cache reads weighted 0.1 "
        f"{p['billed_cache_read_0_1']:,.0f}"
    )
    lines.append(
        f"S1 METER billed so far {p['billed']:,} | projection {p['projection']:,.0f} = billed + m x text still to read | "
        f"approved {approved:,} | margin {approved - p['projection']:,.0f} -> "
        + ("STOP: return to the owner with m" if p["stop"] else "GO")
    )
    for name, m_alt in ALT_READER_M:
        if name in p["alt_reader"]:
            v = p["alt_reader"][name]
            lines.append(
                f"S1 METER report-only, never read by the STOP rule: readers at m {m_alt:.2f} ({name}; not "
                f"{p['per']['reader']['m']:.1f}) -> projection {v:,.0f} | margin {approved - v:,.0f}"
            )
    sh = still.get("reader", {}).get("alt_shards")
    if sh and p["alt_reader_shards"]:
        name, m_alt = ALT_READER_M[0]
        v = p["alt_reader_shards"][name]
        lines.append(
            f"S1 METER report-only, never read by the STOP rule: reader shards staged at {sh['budget']:,} bytes "
            f"instead of {SB.BYTE_BUDGET:,} -> {sh['lanes']} lanes (not {sh['lanes_kit']}), readers' text still "
            f"{sh['still'] / 1e6:.3f}M (not {still['reader']['still'] / 1e6:.3f}M); at m {m_alt:.2f} -> projection "
            f"{v:,.0f} | margin {approved - v:,.0f}. A direction only: a reader canary at that shape measures it"
        )
    return {**p, "lines": lines, "state": state, "still": still, "canary_by_budget": by_budget}
