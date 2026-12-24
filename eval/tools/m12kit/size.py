"""M12 KIT size (B1; CONTRACT-S3A section 5 G7, OD-1, OD-2, OD-4, 9 A-7 / A-8 / A-11 (OD-5, OD-6, OD-7); CARD-XPROMPT
7.1 SIZE; rules m12.size_rule, spend).

THE CANARY (OD-4, OD-5, A-17; controller D-1500): ALWAYS the prefix positions 0-7 of each language (``canary_plan``),
read in slots 1 AND 2 (and its third reads) before any main shard; one shard a language when they fit the caps (the
byte budget and the 160-item cap), else as many shards of that language as the caps need (``render`` sizes them); a
unit that cannot fit a shard alone refuses. Main reads the positions from 8 (or a shorter language's end) up to the
fixed n (OD-2).

THE SIZE (``fix_n``), fixed ONCE after the canary from MEASURED values (``measure``); the canary is counted ONCE (OD-7):
  m           the canary's billed tokens a shard byte: the meter of record's billed tokens of the canary's slot-1
              and slot-2 shards (by prompt path) over those shards' bytes (manifest "bytes": lines + prompt + rubric)
  s           the canary's split share (items sent to a third read over the canary's items), at least 0.10
  projection  the card's projection applied to the reads NOT YET MADE: the shard bytes of two reads of the main
              shards of positions [canary end, n) as ``render.plan`` would stage them x m x (1 + max(s, 0.10)),
              summed over the languages (OD-1)
  M12 total   = the canary's ACTUAL billed tokens (meter of record, ``spent``) + that projection
  n           ONE common n for every language, capped by each language's own prefix length (OD-1): the largest
              n <= m12.chunks_max_per_language whose M12 total <= spend.m12_ceiling_billed_tokens and
              (the label spend of this test before M12, ``prior``, 0 today) + M12 total
              <= spend.labels_ceiling_billed_tokens
  an n (or a language's capped n) under m12.chunks_min_per_language: the OQ-M12 owner line (the pinned
  m12.small_n_notes and the computed M12 total at the minimum) and a refusal (``SizeRefused``; B3 writes OQ-M12.txt).
Every line it returns is counts and words only (no id, no text, no label figure).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from m12kit import pins
from m12kit.common import Refused
from m12kit.prompt import rubric_path
from m12kit.render import (
    BUDGET,
    CANARY_POSITIONS,
    ITEMS_CAP,
    Select,
    nbytes,
    plan,
    plant_items_reserve,
    plants_of,
    reserve,
    wave_bytes,
)

#: card 7.1 SIZE: "(1 + the canary's split share, at least 0.10)"
SPLIT_FLOOR = 0.10
#: CANARY_POSITIONS (imported from render, also size.CANARY_POSITIONS): the canary is positions 0-7 (OD-5, A-17)
#: the placeholder wave of a measured (never written) main plan
_PLAN_WAVE = 999


class SizeRefused(Refused):
    """The size rule refused (n under the minimum): ``owner_line`` is the OQ-M12 line, ``notes`` the pinned
    m12.small_n_notes, ``result`` the computed figures (counts only)."""

    def __init__(self, owner_line: str, notes: list[str], result: dict[str, Any]) -> None:
        super().__init__(owner_line)
        self.owner_line = owner_line
        self.notes = notes
        self.result = result


def canary_plan(
    units_doc: Mapping[str, Any],
    plants: Sequence[Mapping[str, Any]],
    lo: Path,
    *,
    budget: int = BUDGET,
    items_cap: int = ITEMS_CAP,
    rubric: Path | None = None,
    unit_items: int | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """OD-5 / A-17: lang -> the prefix units of positions 0-7 (CANARY_POSITIONS), in position order, always (a
    language with fewer units gives them all). ``render(..., "canary", ...)`` stages them in one shard a language when
    they fit the caps, else in as many shards as the caps need. A unit without an item owes no read (render skips
    it). Refuses a unit with an item that cannot fit a shard alone (its bytes over the budget less the shard's reserve,
    ``render.reserve``, or its items over the item cap less ``render.plant_items_reserve``; on an xc3 round over its
    per-unit allowance ``unit_items`` instead, D-1530 (c); None: the M12 path, unchanged)."""
    rub = Path(rubric) if rubric is not None else rubric_path(lo)
    if not rub.is_file():
        raise Refused("size: frozen/rubric-m12.txt is absent (prompt.assemble_rubric first)")
    out: dict[str, list[dict[str, Any]]] = {}
    for lang, rows in sorted((units_doc.get("by_language") or {}).items()):
        pool = plants_of(plants, lang)
        room_b = budget - reserve(Path(lo), lang, rub, pool)
        room_i = int(items_cap) - plant_items_reserve(pool)
        if unit_items is not None:
            room_i = int(unit_items)
        head = sorted(
            (dict(u) for u in rows if int(u["position"]) < CANARY_POSITIONS),
            key=lambda u: int(u["position"]),
        )
        for u in head:
            if u["items"] and (nbytes(u) > room_b or len(u["items"]) > room_i):
                raise Refused(
                    f"size: a {lang} canary unit cannot fit a shard alone (LANE.14, OD-6)"
                )
        out[lang] = head
    return out


def canary_end(units_doc: Mapping[str, Any], canary_uids: Sequence[str]) -> dict[str, int]:
    """lang -> the position after the canary: 8, or the language's unit count when shorter (A-17: the canary is
    always positions 0-7). ``canary_uids`` (the canary's staged real uids) is checked against that rule: a uid outside
    positions 0-7, or a unit with an item at positions 0-7 missing from it, refuses (the canary was not staged as
    A-17 says)."""
    want = {str(x) for x in canary_uids}
    out: dict[str, int] = {}
    seen: set[str] = set()
    for lang, rows in sorted((units_doc.get("by_language") or {}).items()):
        head = {str(u["uid"]) for u in rows if int(u["position"]) < CANARY_POSITIONS and u["items"]}
        tail = {str(u["uid"]) for u in rows if int(u["position"]) >= CANARY_POSITIONS}
        if want & tail:
            raise Refused(
                f"size: a staged {lang} canary unit is outside positions 0-{CANARY_POSITIONS - 1} (A-17)"
            )
        if head - want:
            raise Refused(
                f"size: {len(head - want)} {lang} unit(s) of positions 0-7 are not in the canary (A-17)"
            )
        seen |= head
        out[lang] = min(CANARY_POSITIONS, len(rows))
    if want - seen:
        raise Refused("size: a staged canary uid is not a unit of positions 0-7 (A-17)")
    return out


def main_units(
    units_doc: Mapping[str, Any], canary_uids: Sequence[str], n_by_language: Mapping[str, int]
) -> list[dict[str, Any]]:
    """The units main reads (OD-2): per language the positions from the canary's end up to n (exclusive)."""
    end = canary_end(units_doc, canary_uids)
    return [
        dict(u)
        for lang, rows in sorted((units_doc.get("by_language") or {}).items())
        for u in rows
        if end[lang] <= int(u["position"]) < int(n_by_language[lang])
    ]


def _canary_reads(canary: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [m for m in canary if m.get("kind") == "canary" and int(m.get("slot", 0)) in (1, 2)]


def measure(
    canary: Sequence[Mapping[str, Any]],
    billed_by_prompt: Mapping[str, float],
    *,
    split_items: int,
    items: int,
) -> dict[str, Any]:
    """The canary's MEASURED values: ``canary`` = its shard manifests (slot-1 and slot-2 shards are read; others are
    ignored), ``billed_by_prompt`` = the meter of record's billed tokens by prompt path, ``split_items`` / ``items`` =
    the canary items sent to a third read / the canary's items (B2's trigger counts). Refuses a canary shard without a
    billed figure (no silent go), a zero billed total and counts out of range."""
    reads = _canary_reads(canary)
    if not reads:
        raise Refused("size: no canary shard of slot 1 or 2")
    billed_of = {str(Path(k).resolve()): float(v) for k, v in billed_by_prompt.items()}
    missing = [m for m in reads if str(Path(m["prompt_path"]).resolve()) not in billed_of]
    if missing:
        raise Refused(
            f"size: {len(missing)} canary shard(s) without a billed figure from the meter"
        )
    billed = sum(billed_of[str(Path(m["prompt_path"]).resolve())] for m in reads)
    nbytes_ = sum(int(m["bytes"]) for m in reads)
    if billed <= 0 or nbytes_ <= 0:
        raise Refused("size: the canary's billed tokens or bytes are zero")
    if items <= 0 or not 0 <= split_items <= items:
        raise Refused("size: the canary's split count is out of range")
    return {
        "shards": len(reads),
        "billed": billed,
        "bytes": nbytes_,
        "billed_per_byte": billed / nbytes_,
        "split_items": int(split_items),
        "items": int(items),
        "split_share": split_items / items,
    }


def remaining_bytes(
    units_doc: Mapping[str, Any],
    n_by_language: Mapping[str, int],
    canary: Sequence[Mapping[str, Any]],
    plants: Sequence[Mapping[str, Any]],
    lo: Path,
    *,
    select: Select | None = None,
    budget: int = BUDGET,
    items_cap: int = ITEMS_CAP,
    rubric: Path | None = None,
) -> dict[str, int]:
    """lang -> the shard bytes of two reads of the reads NOT YET MADE: twice the bytes of the main shards
    ``render.plan`` would stage for positions [canary end, n) (OD-7: the canary itself is counted by its actual
    billed tokens, never here). Refuses a language whose canary is not read in slots 1 and 2."""
    reads = _canary_reads(canary)
    langs = sorted(units_doc.get("by_language") or {})
    for lang, rows in sorted((units_doc.get("by_language") or {}).items()):
        head = {str(u["uid"]) for u in rows if int(u["position"]) < CANARY_POSITIONS and u["items"]}
        for slot in (1, 2):
            got = {
                str(x)
                for m in reads
                if m["language"] == lang and int(m["slot"]) == slot
                for x in m["uids"]
            }
            if got != head:
                raise Refused(
                    f"size: the {lang} canary is not read whole in slots 1 and 2 (OD-4, A-17)"
                )
    out = dict.fromkeys(langs, 0)
    cuids = [str(u) for m in reads for u in m["uids"]]
    mu = [u for u in main_units(units_doc, cuids, n_by_language) if u["items"]]
    if mu:
        staged = plan(
            mu,
            plants,
            _PLAN_WAVE,
            "main",
            1,
            Path(lo),
            select=select,
            budget=budget,
            items_cap=items_cap,
            rubric=rubric,
        )
        for s in staged:
            out[str(s.manifest["language"])] += 2 * wave_bytes([s])
    return out


def projection(bytes_two_reads: Mapping[str, int], measured: Mapping[str, Any]) -> float:
    """shard bytes of two reads x billed tokens a shard byte x (1 + max(split share, 0.10)), summed (OD-1)."""
    used = max(float(measured["split_share"]), SPLIT_FLOOR)
    return sum(bytes_two_reads.values()) * float(measured["billed_per_byte"]) * (1.0 + used)


def fix_n(
    rules: Mapping[str, Any],
    units_doc: Mapping[str, Any],
    measured: Mapping[str, Any],
    spent: float,
    *,
    prior: float = 0.0,
    canary: Sequence[Mapping[str, Any]],
    plants: Sequence[Mapping[str, Any]],
    lo: Path,
    select: Select | None = None,
    budget: int = BUDGET,
    items_cap: int = ITEMS_CAP,
    rubric: Path | None = None,
) -> dict[str, Any]:
    """Fix ONE common n (OD-1) by m12.size_rule, card 7.1 SIZE and OD-7 from the canary's MEASURED values
    (``measure``'s dict): ``spent`` = the canary's ACTUAL billed tokens (meter of record: every canary dispatch, its
    third reads and re-dispatches included), ``prior`` = the label spend of this test before M12 (0 today). Returns
    the figures and their printable lines (counts only). Raises ``SizeRefused`` with the OQ-M12 owner line when the n
    (or a language's capped n) is under the minimum."""
    m12c = float(rules["spend"]["m12_ceiling_billed_tokens"])
    labc = float(rules["spend"]["labels_ceiling_billed_tokens"])
    cap = int(rules["m12"]["chunks_max_per_language"])
    lo_min = int(rules["m12"]["chunks_min_per_language"])
    lens = {lang: len(rows) for lang, rows in sorted((units_doc.get("by_language") or {}).items())}
    if not lens:
        raise Refused("size: the units document holds no language")
    spent, prior = float(spent), float(prior)
    if spent < float(measured["billed"]):
        raise Refused(
            "size: the canary's actual billed tokens are below its measured slot-1 and slot-2 reads"
        )
    if prior < 0:
        raise Refused("size: the label spend before M12 is negative")

    def at(n: int) -> tuple[dict[str, int], dict[str, int], float]:
        nb = {lang: min(n, k) for lang, k in lens.items()}
        rb = remaining_bytes(
            units_doc,
            nb,
            canary,
            plants,
            lo,
            select=select,
            budget=budget,
            items_cap=items_cap,
            rubric=rubric,
        )
        return nb, rb, projection(rb, measured)

    chosen: tuple[int, dict[str, int], dict[str, int], float] | None = None
    for n in range(cap, 0, -1):
        nb, rb, pr = at(n)
        if spent + pr <= m12c and prior + spent + pr <= labc:
            chosen = (n, nb, rb, pr)
            break
    if chosen is None:
        chosen = (0, dict.fromkeys(lens, 0), dict.fromkeys(lens, 0), 0.0)
    n, nb, rb, pr = chosen
    used = max(float(measured["split_share"]), SPLIT_FLOOR)
    total = spent + pr
    result: dict[str, Any] = {
        "n": n,
        "n_by_language": nb,
        "remaining_bytes_two_reads": rb,
        "canary_billed": math.ceil(spent),
        "projection_remaining": math.ceil(pr),
        "m12_total": math.ceil(total),
        "prior": math.ceil(prior),
        "staged_total": math.ceil(prior + total),
        "billed_per_byte": float(measured["billed_per_byte"]),
        "split_share": float(measured["split_share"]),
        "split_share_used": used,
        "m12_ceiling": int(m12c),
        "labels_ceiling": int(labc),
        "chunks_min_per_language": lo_min,
        "chunks_max_per_language": cap,
    }
    notes = list(pins.module("m12").small_n_notes(rules, nb))
    if notes:
        _nb_min, _rb_min, pr_min = at(lo_min)
        cost = math.ceil(spent + pr_min)
        result["cost_at_minimum"] = cost
        line = (
            "; ".join(notes)
            + f"; the size rule's largest n is {n}; the computed M12 total at n {lo_min} is {cost:,} billed tokens "
            f"(canary actual {math.ceil(spent):,} + projection {math.ceil(pr_min):,}) against the M12 ceiling "
            f"{int(m12c):,}"
        )
        result["lines"] = [line]
        raise SizeRefused(line, notes, result)
    result["lines"] = [
        f"M12 SIZE: n {n} (" + ", ".join(f"{lang} {k}" for lang, k in sorted(nb.items())) + ")",
        f"M12 SIZE: canary actual {math.ceil(spent):,} billed tokens + projection of the reads not yet made "
        f"{math.ceil(pr):,} ({sum(rb.values()):,} shard bytes of two reads x {float(measured['billed_per_byte']):.6f} "
        f"billed tokens a shard byte x (1 + {used:.4f}; split share {float(measured['split_share']):.4f}, at least "
        f"{SPLIT_FLOOR:.2f})) = M12 total {math.ceil(total):,} <= M12 ceiling {int(m12c):,}",
        f"M12 SIZE: label spend before M12 {math.ceil(prior):,} + M12 total {math.ceil(total):,} = "
        f"{math.ceil(prior + total):,} <= labels ceiling {int(labc):,}",
    ]
    return result
