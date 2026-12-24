"""M12 KIT rendering (B1; CONTRACT-S3A sections 3, 4.2, 4.3, 9 A-1 / A-8 / A-9 / A-12; OD-3, OD-6, OD-8; LANE.14,
LANE.05, LANE.04, LANE.09).

``render(units, plants, wave, kind, slot, lo)`` stages one wave's shards and returns their manifests (section 4.2):
  local-only/shards/<token>.jsonl        the reader INPUT, one unit a line, the addendum's THE INPUT exactly (4.3):
                                         {"uid", "language", "section", "passage", "items": [{"sid", "text"}]} and
                                         nothing else (no arm, no model, no chunk id, no position)
  local-only/prompts/<token>.txt         the dispatch prompt FILE (prompt.prompt_text)
  local-only/outputs/<token>.jsonl       where the reader writes (never written here)
  local-only/manifests/<shard_id>.json   the manifest (never read by the reader)
  shard_id = "w{wave:03d}-{lang}-{k:02d}-s{slot}" (k counts the language's shards of the wave from 00), kept in the
  manifest only; token = "m" + h("m12kit-file", seed, shard_id)[:12] (OD-8: the reader sees no slot and no wave).
  The manifest ALSO carries round_audit's per-shard form (A-1): "shards": [{"shard_id", "agent", "prompt_path",
  "render_path" (= input_path), "output_path", "rubric_path"}], one manifest a shard, so ``round_audit.py mark
  --waves <shard_id>`` marks one shard and one shard can be re-dispatched alone.

SIZING BY MEASURED BYTES (LANE.14) AND ITEMS (OD-6): a unit's bytes = its INPUT line + newline; a shard's bytes = its
lines (units and plants) + its prompt file + the rubric file, at most ``budget`` (290,000); a shard's items (units'
and plants') at most ``items_cap`` (160: one output line an item). Per language the units are partitioned as the GQ3
kit's stage.fit_lanes does: the SMALLEST k whose deterministic balanced partition (units in position order, each to
the lane with the lowest load, load = the larger of its byte and item fractions) fits every shard with its reserve (an
upper bound of the prompt's bytes + the rubric's bytes + the language's 8 largest plants; the 8 plants with the most
items); every shard is then pre-flighted with the pinned ``gradekit.shard_budget.preflight`` (bytes, canaries at the
front) BEFORE anything is written. A unit that cannot fit alone refuses.
PLANTS (OD-3, A-9): 8 planted units a shard, of the shard's language, from the plant pool ``plants`` (B2's frozen
plant units, INPUT-shaped; any extra key such as the truth letter is never rendered). B2 selects: with ``select``
(B2's plants.select wired as ``select(language, shard_id)``) each shard takes the 8 it returns (checked: 8 distinct
plants of the pool, of the shard's language); without it, shard k of a language takes the language's plants in pool
order from position 8k, cycling. A plant is known by the list it came from, never by its id form.
ORDER: the pinned ``attrlabel.lib.shard_order`` (half the plants in a front block, the other half as one block at a
seeded inner position, the units in a seeded order). A THIRD / REISSUE shard holds each owed unit with ONLY its owed
items (``owed``). A unit with no item owes no read and is not rendered. Deterministic: the same inputs give the same
bytes. Every file is written once (an existing input, prompt or manifest refuses the whole wave before any write).
THE XC3 PER-UNIT ALLOWANCE (m12kit.xc3 only; controller D-1530 (c), D-1531 m1): ``unit_items`` (a unit may hold at most
that many items) and ``alone`` (uids staged each in a shard of its own, FIRST in the wave). A unit over the packed room
(``items_cap`` less the plants' items: 152) and within ``unit_items`` is staged alone with its 8 plants (that shard's
item cap: ``unit_items`` + the plants' items); every other shard keeps ``items_cap``. An ``alone`` uid may be a canary
unit outside positions 0-7 (xc3's largest-unit canary rule). Both absent (None, empty): the M12 path, unchanged.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from m12kit import pins
from m12kit.common import Refused, dumps, h, local_only, write_once
from m12kit.prompt import AGENT, prompt_text, rubric_path
from m12kit.units import KIT_SEED

#: the GQ3 ROWS kit's registered shard budget (gq3kit/stage.py BUDGET), kept by OD-6 (A-8)
BUDGET = 290_000
#: OD-6 (A-8): at most 160 items a shard (the ROWS kit's shards held 152 units of one item, with 8 plants)
ITEMS_CAP = 160
#: OD-3: 8 planted items a shard (the ROWS kit's lane plant count, CARD-GQ3-ROWS section 7)
PLANTS_A_SHARD = 8
#: OD-5 / A-17 (D-1500): the canary is ALWAYS the prefix positions 0-7 of each language
CANARY_POSITIONS = 8
KINDS = ("canary", "main", "third", "reissue")
SLOTS = {"canary": (1, 2), "main": (1, 2), "third": (3,), "reissue": (1, 2, 3)}
#: the INPUT line's keys in the addendum's order (section 4.3), and an item's
INPUT_KEYS = ("uid", "language", "section", "passage", "items")
ITEM_KEYS = ("sid", "text")
#: the per-shard keys round_audit's mark copies (A-1)
AUDIT_KEYS = ("shard_id", "agent", "prompt_path", "render_path", "output_path", "rubric_path")
#: line-break codepoints JSON leaves raw under ensure_ascii=False: escaped so a line is one line under any splitter
_LINE_BREAKS = {"\u0085": "\\u0085", "\u2028": "\\u2028", "\u2029": "\\u2029"}
#: the largest unit / item count a prompt states, for the prompt's byte upper bound
_WIDE_COUNT = 99_999

#: B2's selector of a shard's plants: (language, shard_id) -> the shard's plant units
Select = Callable[[str, str], Sequence[Mapping[str, Any]]]


def input_record(u: Mapping[str, Any]) -> dict[str, Any]:
    """The five INPUT keys of a unit or a plant unit, items reduced to {sid, text} (every other key dropped)."""
    return {
        "uid": str(u["uid"]),
        "language": str(u["language"]),
        "section": str(u["section"]),
        "passage": str(u["passage"]),
        "items": [{"sid": str(it["sid"]), "text": str(it["text"])} for it in u["items"]],
    }


def input_line(u: Mapping[str, Any]) -> str:
    """One INPUT line (no newline): the addendum's keys in its order, UTF-8 kept, U+0085 / U+2028 / U+2029 escaped."""
    s = json.dumps(input_record(u), ensure_ascii=False)
    for c, esc in _LINE_BREAKS.items():
        s = s.replace(c, esc)
    return s


def nbytes(u: Mapping[str, Any]) -> int:
    """A unit's measured bytes in a shard: its INPUT line + its newline."""
    return len(input_line(u).encode("utf-8")) + 1


def shard_id(wave: int, lang: str, k: int, slot: int) -> str:
    return f"w{int(wave):03d}-{lang}-{int(k):02d}-s{int(slot)}"


def file_token(seed: str, sid: str) -> str:
    """OD-8: the opaque name of a shard's input, prompt and output files."""
    return "m" + h("m12kit-file", seed, sid)[:12]


def guard_lo(lo: Path) -> Path:
    """``lo`` must be a run root's local-only/ directory, 0700 and no symlink (LANE.09; common.local_only)."""
    lo = Path(lo)
    if lo.name != "local-only":
        raise Refused("staged text goes under a run root's local-only/ only (LANE.09)")
    return local_only(lo.parent)


def shard_paths(lo: Path, sid: str, seed: str = KIT_SEED) -> dict[str, Path]:
    lo = Path(lo)
    tok = file_token(seed, sid)
    return {
        "input": lo / "shards" / f"{tok}.jsonl",
        "prompt": lo / "prompts" / f"{tok}.txt",
        "output": lo / "outputs" / f"{tok}.jsonl",
        "manifest": lo / "manifests" / f"{sid}.json",
    }


def plants_of(plants: Sequence[Mapping[str, Any]], lang: str) -> list[Mapping[str, Any]]:
    """The pool's plant units of one language, in pool order (each checked: a uid, one or more items; at least 8)."""
    out = []
    for p in plants:
        if str(p.get("language")) != lang:
            continue
        if not str(p.get("uid") or "") or not p.get("items"):
            raise Refused("plants: a plant unit needs a uid and at least one item")
        out.append(p)
    if len({str(p["uid"]) for p in out}) != len(out):
        raise Refused(f"plants: two {lang} plant units share a uid")
    if len(out) < PLANTS_A_SHARD:
        raise Refused(
            f"plants: {len(out)} plant units of the shard's language, a shard takes {PLANTS_A_SHARD} (OD-3)"
        )
    return out


def shard_plants(
    pool_lang: Sequence[Mapping[str, Any]],
    k: int,
    sid: str,
    lang: str,
    select: Select | None = None,
) -> list[Mapping[str, Any]]:
    """Shard k's plants: ``select(lang, sid)`` when given (8 distinct plants of the language's pool, else refused),
    else PLANTS_A_SHARD of the language's pool from position PLANTS_A_SHARD x k, cycling."""
    if select is None:
        return [pool_lang[(PLANTS_A_SHARD * k + j) % len(pool_lang)] for j in range(PLANTS_A_SHARD)]
    got = list(select(lang, sid))
    pool = {str(p["uid"]): p for p in pool_lang}
    uids = [str(p.get("uid")) for p in got]
    if (
        len(got) != PLANTS_A_SHARD
        or len(set(uids)) != len(uids)
        or any(u not in pool for u in uids)
    ):
        raise Refused(
            f"plants: the selector gave a shard not {PLANTS_A_SHARD} distinct plants of its language's pool"
        )
    return [pool[u] for u in uids]


def plant_reserve(pool_lang: Sequence[Mapping[str, Any]]) -> int:
    """The bytes of the language's PLANTS_A_SHARD largest plants: an upper bound of any shard's plant set."""
    return sum(sorted((nbytes(p) for p in pool_lang), reverse=True)[:PLANTS_A_SHARD])


def plant_items_reserve(pool_lang: Sequence[Mapping[str, Any]]) -> int:
    """The items of the language's PLANTS_A_SHARD plants with the most items: an upper bound of any plant set's."""
    return sum(sorted((len(p["items"]) for p in pool_lang), reverse=True)[:PLANTS_A_SHARD])


def prompt_bound(lo: Path, lang: str, rubric: Path, seed: str = KIT_SEED) -> int:
    """An upper bound of one shard's prompt-file bytes (this root's paths; the opaque names have one length; counts
    at their widest)."""
    ps = shard_paths(lo, shard_id(0, lang, 0, 1), seed)
    fake = {
        "uids": ["u"] * _WIDE_COUNT,
        "plant_uids": [],
        "items": _WIDE_COUNT,
        "input_path": str(ps["input"]),
        "output_path": str(ps["output"]),
    }
    return len(prompt_text(fake, rubric).encode("utf-8"))


def reserve(
    lo: Path, lang: str, rubric: Path, pool_lang: Sequence[Mapping[str, Any]], seed: str = KIT_SEED
) -> int:
    """A shard's fixed bytes for packing: the prompt bound + the rubric + ``plant_reserve`` of the language."""
    return (
        prompt_bound(lo, lang, rubric, seed)
        + Path(rubric).stat().st_size
        + plant_reserve(pool_lang)
    )


def fit(
    rows: Sequence[Mapping[str, Any]], room_bytes: int, room_items: int
) -> list[list[Mapping[str, Any]]]:
    """The smallest k whose balanced partition fits (the GQ3 kit's stage.fit_lanes pattern, on two caps): the rows in
    their given order, each to the lane with the lowest load (the larger of its byte and item fractions; ties to the
    lowest lane), every lane within ``room_bytes`` and ``room_items``. Refuses a row that cannot fit alone."""
    if room_bytes <= 0 or room_items <= 0:
        raise Refused("render: the reserve leaves no room in a shard (bytes or items)")
    size = [nbytes(u) for u in rows]
    its = [len(u["items"]) for u in rows]
    for b, n in zip(size, its, strict=True):
        if b > room_bytes:
            raise Refused(
                f"render: a unit of {b} bytes exceeds the per-shard room {room_bytes} (LANE.14)"
            )
        if n > room_items:
            raise Refused(
                f"render: a unit of {n} items exceeds the per-shard room {room_items} (OD-6)"
            )
    if not rows:
        return []
    k0 = max(1, math.ceil(sum(size) / room_bytes), math.ceil(sum(its) / room_items))
    for k in range(k0, len(rows) + 1):
        lanes: list[list[Mapping[str, Any]]] = [[] for _ in range(k)]
        tb, ti = [0] * k, [0] * k
        for u, b, n in zip(rows, size, its, strict=True):
            j = min(range(k), key=lambda i: (max(tb[i] / room_bytes, ti[i] / room_items), i))
            lanes[j].append(u)
            tb[j] += b
            ti[j] += n
        if all(tb[i] <= room_bytes and ti[i] <= room_items for i in range(k)):
            return [ln for ln in lanes if ln]
    raise Refused("render: no shard count fits (kit defect)")


def owed_units(
    units: Sequence[Mapping[str, Any]], owed: Mapping[str, Collection[str]]
) -> list[dict[str, Any]]:
    """Each owed unit with ONLY its owed items, in the frozen item order (refuses an owed uid or sid that is absent)."""
    by = {str(u["uid"]): u for u in units}
    missing = [uid for uid in owed if uid not in by]
    if missing:
        raise Refused(f"render: {len(missing)} owed unit(s) not among the units given")
    out = []
    for u in units:
        want = owed.get(str(u["uid"]))
        if not want:
            continue
        want = {str(s) for s in want}
        items = [it for it in u["items"] if str(it["sid"]) in want]
        if len(items) != len(want):
            raise Refused("render: an owed item is not an item of its unit")
        out.append({**u, "items": items})
    return out


def lone_and_packed(
    rows: Sequence[Mapping[str, Any]],
    room_bytes: int,
    room_items: int,
    unit_items: int | None,
    alone: Collection[str],
) -> tuple[
    list[list[Mapping[str, Any]]], list[list[Mapping[str, Any]]], list[list[Mapping[str, Any]]]
]:
    """The xc3 allowance's lanes of one language (D-1530 (c)): (the ``alone`` units, one a lane, in the rows' order;
    the other units over ``room_items`` and within ``unit_items``, one a lane; ``fit`` of every other unit). Refuses
    a unit over ``unit_items`` (``room_items`` when None) and a unit whose bytes exceed ``room_bytes``."""
    cap = int(room_items if unit_items is None else unit_items)
    if cap <= 0 or room_bytes <= 0 or room_items <= 0:
        raise Refused("render: the per-unit allowance or a shard's room is not positive")
    for u in rows:
        if len(u["items"]) > cap:
            raise Refused(
                f"render: a unit of {len(u['items'])} items exceeds the per-unit allowance {cap} (D-1530 (c))"
            )
        if nbytes(u) > room_bytes:
            raise Refused(
                f"render: a unit of {nbytes(u)} bytes exceeds the per-shard room {room_bytes} (LANE.14)"
            )
    lead = [[u] for u in rows if str(u["uid"]) in alone]
    big = [[u] for u in rows if str(u["uid"]) not in alone and len(u["items"]) > room_items]
    rest = [u for u in rows if str(u["uid"]) not in alone and len(u["items"]) <= room_items]
    return lead, big, fit(rest, room_bytes, room_items)


@dataclass(frozen=True)
class Staged:
    """One shard before it is written: its manifest and the texts of its input and prompt files."""

    manifest: dict[str, Any]
    input_text: str
    prompt_text: str


def plan(
    units: Sequence[Mapping[str, Any]],
    plants: Sequence[Mapping[str, Any]],
    wave: int,
    kind: str,
    slot: int,
    lo: Path,
    *,
    select: Select | None = None,
    owed: Mapping[str, Collection[str]] | None = None,
    budget: int = BUDGET,
    items_cap: int = ITEMS_CAP,
    rubric: Path | None = None,
    seed: str = KIT_SEED,
    unit_items: int | None = None,
    alone: Collection[str] = (),
) -> list[Staged]:
    """The wave's shards, sized, ordered and pre-flighted, WITHOUT writing anything (``render`` writes them;
    ``size`` measures with it). Refuses an unknown kind, a slot the kind does not read, ``owed`` given for a canary /
    main wave or missing for a third / re-issue wave, a uid given twice, a canary unit outside positions 0-7 (A-17:
    the canary takes as many shards of a language as the caps need; an ``alone`` uid excepted, xc3 only), an ``alone``
    uid that is no unit with an item here, and a shard the pre-flight refuses. ``unit_items`` / ``alone``: the xc3
    per-unit allowance (module docstring); both absent: the M12 path, unchanged."""
    if kind not in KINDS:
        raise Refused(f"render: kind {kind!r} is not one of {KINDS}")
    if int(slot) not in SLOTS[kind]:
        raise Refused(f"render: a {kind} shard is read in slot {SLOTS[kind]}, not {slot}")
    if (owed is None) != (kind in ("canary", "main")):
        raise Refused(
            f"render: a {kind} wave {'takes no' if owed is not None else 'needs its'} owed items"
        )
    uids = [str(u["uid"]) for u in units]
    if len(set(uids)) != len(uids):
        raise Refused("render: a unit is given twice")
    lone = {str(x) for x in alone}
    if kind == "canary" and any(
        int(u.get("position", -1)) not in range(CANARY_POSITIONS)
        for u in units
        if str(u["uid"]) not in lone
    ):
        raise Refused(
            f"render: a canary unit outside positions 0-{CANARY_POSITIONS - 1} (OD-5, A-17)"
        )
    lo = Path(lo)
    rub = Path(rubric) if rubric is not None else rubric_path(lo)
    if not rub.is_file():
        raise Refused("render: frozen/rubric-m12.txt is absent (prompt.assemble_rubric first)")
    rub_bytes = rub.stat().st_size
    todo = owed_units(units, owed) if owed is not None else [dict(u) for u in units]
    todo = [u for u in todo if u["items"]]
    if lone - {str(u["uid"]) for u in todo}:
        raise Refused("render: a unit to stage alone is not a unit with an item in this wave")
    xc3_allowance = unit_items is not None or bool(lone)
    SB = pins.module("shard_budget")
    AL = pins.module("attrlabel_lib")
    by_lang: dict[str, list[dict[str, Any]]] = {}
    for u in todo:
        by_lang.setdefault(str(u["language"]), []).append(u)
    # the ``alone`` shards come first in the wave (xc3's largest-unit canary rule)
    first: list[Staged] = []
    staged: list[Staged] = []
    for lang in sorted(by_lang):
        rows = sorted(by_lang[lang], key=lambda u: (int(u.get("position", 0)), str(u["uid"])))
        pool = plants_of(plants, lang)
        if not xc3_allowance:  # the M12 path, unchanged
            lanes = fit(
                rows,
                budget - reserve(lo, lang, rub, pool, seed),
                int(items_cap) - plant_items_reserve(pool),
            )
            caps = [int(items_cap)] * len(lanes)
            n_first = 0
        else:
            room_i = int(items_cap) - plant_items_reserve(pool)
            lead, big, packed = lone_and_packed(
                rows, budget - reserve(lo, lang, rub, pool, seed), room_i, unit_items, lone
            )
            lone_cap = max(
                int(items_cap),
                int(room_i if unit_items is None else unit_items) + plant_items_reserve(pool),
            )
            lanes = [*lead, *big, *packed]
            caps = [lone_cap] * (len(lead) + len(big)) + [int(items_cap)] * len(packed)
            n_first = len(lead)
        for k, lane in enumerate(lanes):
            sid = shard_id(wave, lang, k, slot)
            (first if k < n_first else staged).append(
                _shard(
                    lane,
                    shard_plants(pool, k, sid, lang, select),
                    sid,
                    int(wave),
                    kind,
                    int(slot),
                    lang,
                    lo,
                    rub,
                    rub_bytes,
                    budget,
                    caps[k],
                    seed,
                    SB,
                    AL,
                )
            )
    staged = [*first, *staged]
    if not staged:
        raise Refused("render: nothing to stage (no unit with an owed item)")
    toks = [s.manifest["input_path"] for s in staged]
    if len(set(toks)) != len(toks):
        raise Refused("render: two shards share a file name (kit defect)")
    return staged


def _shard(
    rows: Sequence[Mapping[str, Any]],
    pl: Sequence[Mapping[str, Any]],
    sid: str,
    wave: int,
    kind: str,
    slot: int,
    lang: str,
    lo: Path,
    rub: Path,
    rub_bytes: int,
    budget: int,
    items_cap: int,
    seed: str,
    SB: Any,
    AL: Any,
) -> Staged:
    members = [{"base": str(u["uid"]), "kind": AL.KIND_REAL} for u in rows] + [
        {"base": str(p["uid"]), "kind": AL.KIND_PLANTED_SAME} for p in pl
    ]
    if len({m["base"] for m in members}) != len(members):
        raise Refused(f"render: shard {sid}: two units share a uid")
    ordered, front = AL.shard_order(seed, sid, members)
    rec = {str(u["uid"]): u for u in rows} | {str(p["uid"]): p for p in pl}
    lines = [input_line(rec[m["base"]]) for m in ordered]
    enc = [x.encode("utf-8") for x in lines]
    ps = shard_paths(lo, sid, seed)
    plant_set = {str(p["uid"]) for p in pl}
    manifest: dict[str, Any] = {
        "shard_id": sid,
        "wave": wave,
        "kind": kind,
        "slot": slot,
        "language": lang,
        "uids": [m["base"] for m in ordered if m["base"] not in plant_set],
        "plant_uids": [m["base"] for m in ordered if m["base"] in plant_set],
        "items": sum(len(rec[m["base"]]["items"]) for m in ordered),
        "bytes": 0,
        "input_path": str(ps["input"]),
        "prompt_path": str(ps["prompt"]),
        "output_path": str(ps["output"]),
    }
    if manifest["items"] > items_cap:
        raise Refused(
            f"render: shard {sid}: {manifest['items']} items > the cap {items_cap} (OD-6)"
        )
    prompt = prompt_text(manifest, rub)
    pbytes = len(prompt.encode("utf-8"))
    at_front = set(enc[:front])
    probs = SB.preflight(
        {sid: enc},
        lambda x, f=at_front: x in f,
        fixed=pbytes + rub_bytes,
        budget=budget,
        unit_cap=budget,
        min_canaries=1 if pl else 0,
    )
    if probs:
        raise Refused("render: " + "; ".join(probs))
    manifest["bytes"] = sum(len(x) + 1 for x in enc) + pbytes + rub_bytes
    manifest["shards"] = [
        {
            "shard_id": sid,
            "agent": AGENT,
            "prompt_path": manifest["prompt_path"],
            "render_path": manifest["input_path"],
            "output_path": manifest["output_path"],
            "rubric_path": str(rub),
        }
    ]
    return Staged(manifest, "".join(x + "\n" for x in lines), prompt)


def render(
    units: Sequence[Mapping[str, Any]],
    plants: Sequence[Mapping[str, Any]],
    wave: int,
    kind: str,
    slot: int,
    lo: Path,
    *,
    select: Select | None = None,
    owed: Mapping[str, Collection[str]] | None = None,
    budget: int = BUDGET,
    items_cap: int = ITEMS_CAP,
    rubric: Path | None = None,
    seed: str = KIT_SEED,
    unit_items: int | None = None,
    alone: Collection[str] = (),
) -> list[dict[str, Any]]:
    """Stage one wave: ``plan`` it, refuse if any input, prompt or manifest file of it exists, then write each once.
    Returns the manifests (section 4.2 with A-1's "shards"). ``units`` are UNITs of units.json (the caller passes only
    the prefix positions the wave reads); ``plants`` is the plant pool (B2's frozen plant units in the INPUT shape) and
    ``select`` B2's selector (``select(language, shard_id)``; absent: the pool is cycled)."""
    lo = guard_lo(lo)
    staged = plan(
        units,
        plants,
        wave,
        kind,
        slot,
        lo,
        select=select,
        owed=owed,
        budget=budget,
        items_cap=items_cap,
        rubric=rubric,
        seed=seed,
        unit_items=unit_items,
        alone=alone,
    )
    clash = [
        p
        for s in staged
        for key, p in shard_paths(lo, s.manifest["shard_id"], seed).items()
        if key != "output" and p.exists()
    ]
    if clash:
        raise Refused(
            f"render: {len(clash)} file(s) of this wave exist: a staged shard is written once"
        )
    (lo / "outputs").mkdir(parents=True, exist_ok=True)
    for s in staged:
        ps = shard_paths(lo, s.manifest["shard_id"], seed)
        write_once(ps["input"], s.input_text)
        write_once(ps["prompt"], s.prompt_text)
        write_once(ps["manifest"], dumps(s.manifest))
    return [s.manifest for s in staged]


def wave_bytes(staged: Sequence[Staged]) -> int:
    """The shard bytes of one read of a planned wave (the size rule's unit)."""
    return sum(int(s.manifest["bytes"]) for s in staged)
