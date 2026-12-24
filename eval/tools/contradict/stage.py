"""STAGING of the two seats (KIT-PLAN r1 sections 1 stage.py and 3; LANE.04, LANE.05, LANE.14, LANE.16).

* AUTHOR shards render each slot as an ALLOW-LIST projection (slot, languages, kind, class, flags).
* KEYER shards render each case PASSAGES-ONLY, an ALLOW-LIST projection of the author's record (thing, property, each
  passage's side, source kind and text): no class, key, slot id, stratum, box or fact field ever reaches a keyer file.
  Every keyer read gets FRESH opaque item ids (sha256 of the read's salt and the slot), items are shuffled inside a shard
  by a seeded hash, and the item -> slot map is written beside the manifests (never named in a prompt).
* Every shard is written in scripts/fa/gold/round_audit.py's manifest shape (shard_id, agent, prompt_path, render_path,
  output_path, rubric_path) so the controller's steps are round_audit ``mark`` / dispatch by prompt path / ``audit``.
* SIZE (LANE.14): the canary has a fixed composition (author 10, keyer 8 a shard, one language a shard) and is checked
  against gradekit.shard_budget's measured ceiling; every later wave is sized from the canary's METER fit: predicted load
  x 1.25 <= B_max and <= 40 units, B_max = 2 x the largest canary shard's measured total bytes, per seat and language.
  An over-budget shard REFUSES the whole staging (a unit is never trimmed); a seat whose fit is flagged for a refit
  refuses until refitted. Nothing is written before every shard passes."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gradekit import shard_budget as SB

from . import const as K
from .const import Refused
from .manifest import Slot

RUBRICS = Path(__file__).resolve().parent / "rubrics"
RUBRIC = {"author": RUBRICS / "author-r1.txt", "keyer": RUBRICS / "keyer-r1.txt"}
AGENT = {"author": K.AUTHOR_AGENT, "keyer": K.KEYER_AGENT}
KIT_AGENTS = Path(__file__).resolve().parent / "agents"

#: what a keyer file may never carry: the key's and the slot's JSON fields, and every class token
KEYER_FORBIDDEN_FIELDS = (
    "verdict",
    "class",
    "cls",
    "lead",
    "pair",
    "slot",
    "key",
    "flags",
    "box",
    "stratum",
    "part",
    "order",
    "kind",
    "facts",
    "value_raw",
    "norm",
    "modality",
    "polarity",
    "scope",
    "wording",
)
_CLASS_TOKEN = re.compile(
    r"\b(?:" + "|".join(re.escape(c) for c in (*K.GENUINE, *K.LOOK, "T-B3", "T-E")) + r")\b"
)


def jline(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def author_render(s: Slot) -> dict[str, Any]:
    return {
        "slot": s.slot,
        "lang_a": s.lang_a,
        "lang_b": s.lang_b,
        "kind": s.kind,
        "cls": s.cls,
        "flags": list(s.flags),
    }


def keyer_item_id(read_salt: str, slot_id: str) -> str:
    if not read_salt.strip():
        raise Refused("a keyer read needs its own salt (fresh item ids a read)")
    return hashlib.sha256(f"{read_salt}|item|{slot_id}".encode()).hexdigest()[:20]


def keyer_render(case: Mapping[str, Any], item_id: str) -> dict[str, Any]:
    """The allow-list projection of one authored case: passages only, side order kept (a / b / c) so the lead joins."""
    docs = sorted(case["docs"], key=lambda d: d["side"])
    return {
        "item": item_id,
        "thing": case["thing"]["name"],
        **({"thing_b": case["thing"]["name_b"]} if case["thing"].get("name_b") else {}),
        "property": case["property"],
        "passages": [
            {"side": d["side"], "source_kind": d["source_kind"], "text": d["text"]} for d in docs
        ],
    }


def keyer_leaks(lines: Sequence[bytes], slot_ids: Sequence[str]) -> list[str]:
    """Z2's grep: every forbidden JSON field, class token or slot id found in a keyer file's lines (empty = blind)."""
    found: list[str] = []
    ids = set(slot_ids)
    for i, raw in enumerate(lines, 1):
        text = raw.decode("utf-8")
        found += [f"line {i}: field {f}" for f in KEYER_FORBIDDEN_FIELDS if f'"{f}":' in text]
        found += [f"line {i}: class token" for _ in _CLASS_TOKEN.finditer(text)]
        found += [f"line {i}: a slot id" for sid in ids if sid in text]
    return found


def _shuffle(shard_id: str, items: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    return sorted(items, key=lambda x: hashlib.sha256(f"{shard_id}|{x[0]}".encode()).hexdigest())


@dataclass(frozen=True)
class Fit:
    """One seat-and-language fit from the canary meter (meter.fit): output bytes a unit and B_max."""

    o: float
    bmax: int
    refit_stop: bool = False


def load_fit(path: Path) -> dict[tuple[str, str], Fit]:
    body = json.loads(path.read_text(encoding="utf-8"))
    return {
        (r["seat"], r["lang"]): Fit(float(r["o"]), int(r["bmax"]), bool(r.get("refit_stop", False)))
        for r in body["fits"]
    }


def predicted(fixed: int, unit_bytes: Sequence[int], fit: Fit) -> float:
    """KIT-PLAN 3: rubric + prompt + the units' input bytes + units x o."""
    return fixed + sum(unit_bytes) + len(unit_bytes) * fit.o


def shard_ok(fixed: int, unit_bytes: Sequence[int], fit: Fit) -> str | None:
    """None when the shard is inside the rule, else why not."""
    if len(unit_bytes) > K.MAX_UNITS:
        return f"{len(unit_bytes)} units > {K.MAX_UNITS}"
    load = predicted(fixed, unit_bytes, fit)
    if load * K.HEADROOM > fit.bmax:
        return f"predicted {load:.0f} x {K.HEADROOM} > B_max {fit.bmax}"
    return None


def pack(unit_bytes: Sequence[int], fixed: int, fit: Fit) -> list[list[int]]:
    """Greedy in the given order: a new shard opens when the next unit would break the rule. A unit that breaks it ALONE
    refuses (never trimmed)."""
    if fit.refit_stop:
        raise Refused(
            "the seat's fit is flagged (a shard read > 1.5 x its prediction): staging stops until refitted"
        )
    shards: list[list[int]] = []
    cur: list[int] = []
    for i, b in enumerate(unit_bytes):
        if shard_ok(fixed, [b], fit) is not None:
            raise Refused(f"unit #{i + 1} alone breaks the budget: {shard_ok(fixed, [b], fit)}")
        if cur and shard_ok(fixed, [unit_bytes[j] for j in cur] + [b], fit) is not None:
            shards.append(cur)
            cur = []
        cur.append(i)
    if cur:
        shards.append(cur)
    return shards


def verify_installed(agents_dir: Path, kit_dir: Path = KIT_AGENTS) -> list[str]:
    """Each installed seat type is byte-equal to the kit's copy and states SEAT_MODEL and SEAT_EFFORT. The kit's own
    agents directory refuses: it would compare the kit with itself."""
    if Path(agents_dir).resolve() == KIT_AGENTS.resolve():
        return [f"{agents_dir} is the kit's own agents directory, not the installed definitions"]
    problems: list[str] = []
    for t in AGENT.values():
        fork, inst = kit_dir / f"{t}.md", Path(agents_dir) / f"{t}.md"
        if not inst.is_file():
            problems.append(f"{t}: not installed")
            continue
        raw = inst.read_bytes()
        if raw != fork.read_bytes():
            problems.append(f"{t}: installed bytes differ from the kit's copy")
        head = raw.decode("utf-8", errors="replace").split("\n---\n", 1)[0]
        fm = {k.strip(): v.strip() for k, _, v in (x.partition(":") for x in head.splitlines())}
        if fm.get("model") != K.SEAT_MODEL:
            problems.append(f"{t}: model {fm.get('model')!r}")
        if fm.get("effort") != K.SEAT_EFFORT:
            problems.append(f"{t}: effort {fm.get('effort')!r}")
    return problems


def _prompt(
    seat: str, shard_id: str, wave: str, rubric: Path, render: Path, out: Path, n: int
) -> str:
    counts = (
        "lines read, lines written, refusals"
        if seat == "author"
        else "items read, lines written, cannot_tell lines"
    )
    return (
        f"CONTRADICT {seat.upper()} shard {shard_id} (wave {wave}).\n"
        f"1. Read the rubric in full: {rubric}\n"
        f"2. Read the input in full ({n} lines): {render}\n"
        f"3. Write the output once, JSON lines, one line an input line, in input order: {out}\n"
        f"4. Hand back counts only: {counts}.\n"
    )


def stage(
    root: Path,
    *,
    seat: str,
    wave: str,
    shards: Sequence[tuple[str, str, Sequence[tuple[str, bytes]]]],
    canary: bool,
    agents_dir: Path,
    fits: Mapping[tuple[str, str], Fit] | None = None,
    item_map: Mapping[str, str] | None = None,
    slot_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Write one wave: ``shards`` = (shard_id, language, [(unit id, render line)]). Checks first, writes after: the
    installed seat definitions in ``agents_dir`` (:func:`verify_installed`), the
    canary against the measured ceiling, a wave against its fit; a keyer wave's every line through :func:`keyer_leaks`.
    ``root`` is the run's local-only directory (LANE.09)."""
    if seat not in RUBRIC:
        raise Refused(f"seat {seat!r}")
    root = root.absolute()
    if root.name != "local-only":
        raise Refused(
            f"{root}: seat files are text-bearing and go under <run-root>/local-only/ (LANE.09)"
        )
    if why := verify_installed(agents_dir):
        raise Refused("staging refused, nothing written: " + "; ".join(why))
    mpath = root / "manifests" / f"{wave}.json"
    if mpath.exists():
        raise Refused(f"wave {wave} is already staged ({mpath}); a re-issue is a new wave name")
    rubric_src = RUBRIC[seat]
    rubric = root / "rubrics" / rubric_src.name
    rubric_bytes = rubric_src.stat().st_size
    rows: list[dict[str, Any]] = []
    problems: list[str] = []
    planned: list[tuple[dict[str, Any], list[bytes], str]] = []
    for shard_id, lang, units in shards:
        lines = [
            b for _u, b in (_shuffle(shard_id, list(units)) if seat == "keyer" else list(units))
        ]
        render = root / "shards" / f"{shard_id}.render.jsonl"
        out = root / "out" / f"{shard_id}.jsonl"
        prompt_text = _prompt(seat, shard_id, wave, rubric, render, out, len(lines))
        fixed = rubric_bytes + len(prompt_text.encode())
        if canary:
            problems += SB.preflight(
                {shard_id: lines},
                lambda _x: False,
                fixed=fixed,
                budget=K.CANARY_BYTE_BUDGET,
                min_canaries=0,
            )
        else:
            fit = (fits or {}).get((seat, lang))
            if fit is None:
                problems.append(
                    f"shard {shard_id}: no canary fit for {seat}/{lang} (LANE.14: canaries first)"
                )
            elif fit.refit_stop:
                problems.append(f"shard {shard_id}: the {seat}/{lang} fit is flagged for a refit")
            elif why := shard_ok(fixed, [len(x) + 1 for x in lines], fit):
                problems.append(f"shard {shard_id}: {why}")
        if seat == "keyer":
            leaks = keyer_leaks([*lines, prompt_text.encode()], slot_ids)
            problems += [f"shard {shard_id}: keyer leak, {x}" for x in leaks]
        row = {
            "shard_id": shard_id,
            "agent": AGENT[seat],
            "seat": seat,
            "lang": lang,
            "canary": canary,
            "units": len(lines),
            "prompt_path": str(root / "prompts" / f"{shard_id}.prompt.txt"),
            "render_path": str(render),
            "output_path": str(out),
            "rubric_path": str(rubric),
            "render_bytes": sum(len(x) + 1 for x in lines),
            "prompt_bytes": len(prompt_text.encode()),
            "rubric_bytes": rubric_bytes,
        }
        rows.append(row)
        planned.append((row, lines, prompt_text))
    if problems:
        raise Refused("staging refused, nothing written: " + "; ".join(problems))
    for d in ("rubrics", "shards", "prompts", "out", "manifests", "maps"):
        (root / d).mkdir(parents=True, exist_ok=True)
    if not rubric.exists():
        shutil.copyfile(rubric_src, rubric)
    elif rubric.read_bytes() != rubric_src.read_bytes():
        raise Refused(
            f"{rubric}: the run's rubric differs from the kit's (a new rubric is a new run root)"
        )
    for row, lines, prompt_text in planned:
        Path(row["render_path"]).write_bytes(b"".join(x + b"\n" for x in lines))
        Path(row["prompt_path"]).write_text(prompt_text, encoding="utf-8")
    if item_map is not None:
        (root / "maps" / f"{wave}.json").write_text(
            json.dumps(dict(sorted(item_map.items())), indent=0) + "\n"
        )
    body = {
        "wave": wave,
        "seat": seat,
        "canary": canary,
        "rubric_sha256": hashlib.sha256(rubric.read_bytes()).hexdigest(),
        "shards": rows,
    }
    mpath.write_text(json.dumps(body, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {"wave": wave, "seat": seat, "shards": len(rows), "units": sum(r["units"] for r in rows)}


# --- the canary's two seats (CARD 10) -------------------------------------------------------------------------------
def _chunks(xs: Sequence[Slot], n: int) -> list[list[Slot]]:
    return [list(xs[i : i + n]) for i in range(0, len(xs), n)]


def canary_author_shards(slots: Sequence[Slot]) -> list[tuple[str, str, list[tuple[str, bytes]]]]:
    """Four shards of 10, one language a shard (Russian is fitted on its own), slots in slot-hash order."""
    out = []
    for lang in K.WAVE1_LANGS:
        mine = sorted((s for s in slots if s.lang_a == lang), key=lambda s: s.order)
        for j, ch in enumerate(_chunks(mine, K.CANARY_AUTHOR_SHARD), 1):
            out.append(
                (f"ca-author-{lang}-{j}", lang, [(s.slot, jline(author_render(s))) for s in ch])
            )
    return out


def keyer_shards(
    slots: Sequence[Slot],
    cases: Mapping[str, Mapping[str, Any]],
    *,
    read_salt: str,
    prefix: str,
    size: int | Callable[[str], int],
) -> tuple[list[tuple[str, str, list[tuple[str, bytes]]]], dict[str, str]]:
    """Keyer shards of the BOX-type slots that were written (T-B / T-E keys are constructions, CARD 10), one language a
    shard, in slot-hash order, ``size`` units a shard; the item -> slot map beside them."""
    out = []
    imap: dict[str, str] = {}
    for lang in K.WAVE1_LANGS:
        mine = sorted(
            (
                s
                for s in slots
                if s.lang_a == lang and s.part in ("box", "reserve", "census") and s.slot in cases
            ),
            key=lambda s: s.order,
        )
        n = size(lang) if callable(size) else size
        for j, ch in enumerate(_chunks(mine, n), 1):
            units = []
            for s in ch:
                iid = keyer_item_id(read_salt, s.slot)
                imap[iid] = s.slot
                units.append((iid, jline(keyer_render(cases[s.slot], iid))))
            out.append((f"{prefix}-{lang}-{j}", lang, units))
    return out, imap
