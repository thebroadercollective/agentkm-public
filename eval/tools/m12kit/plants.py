"""M12 KIT: THE KNOWN ANSWERS (B2; CONTRACT-S3A section 5 N7, OD-3; CARD-XPROMPT 7.1 READS; CARD-GQ3-ROWS section 7).

THE PLANTS ARE THE ROWS KIT'S (no new item, no corpus text): the 48 synthesized items of the GQ3 kit's
plants_data.ROWS_PLANTS (pinned; loaded through pins.module("gq3_plants_data")), each reshaped to the M12 unit: the
marked text becomes the unit's ONE item and the [[ ]] markers are removed from the passage. The truth letter, the
casing-contrary flag, the ROWS type class (C1-C4, A1-A4) and the variant are kept BESIDE the unit (``truth``,
``contrary``, ``class``, ``variant``), never shown: a renderer emits only the reader-input keys uid, language, section,
passage, items (contract 4.3). Ids have the units' form: uid = "u" + 12 hex, sid = "s" + h("m12kit-sid", seed, uid,
surface)[:10] (contract 4.1), so a reader cannot tell a plant from a real unit by its ids.

  build(seed)                       -> the plants document (schema xp-m12kit-plants/1); freeze(lo, doc) writes
                                       local-only/frozen/plants.json ONCE (common.write_once)
  select(plants, language, k=8, *, key) -> the k plants of a shard of that language (OD-3: 8 a shard, the shard's
                                       language), balanced over the language's four ROWS classes (two a class at k
                                       8: four casing-contrary, four aligned, as a ROWS lane), seeded by key
  check(plants, fold)               -> {planted, missed, stop, ...}: THE ROWS KIT'S OWN STOP RULE, the sealed
                                       rows_rule's G2, evaluated THROUGH rows_rule.outcome itself (see check)
"""

from __future__ import annotations

import collections
import functools
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

from m12kit import pins
from m12kit.common import Refused, dumps, h, read_json, write_once

PLANTS_SCHEMA = "xp-m12kit-plants/1"
LANGS = ("en", "ru", "zh", "fa")
VARIANTS = 3
#: the shard kinds whose plants are the ROWS rule's lane-reads (rows_rule.outcome reads slots 1 and 2 of a lane; the
#: GQ3 kit's scorer keys G2 on its canary and main lane-reads); a third or re-issue shard's plants are report-only
LANE_KINDS = ("canary", "main")
#: rows_rule.outcome evaluates G1 and G3 before / after G2 on real units; one agreeing, non-UNSURE unit makes both
#: hold (G1 pooled = worst = 1.0; G3 both-UNSURE share 0.0), so the outcome is FAIL exactly when G2 fails
NEUTRAL_UNITS: tuple[dict[str, str], ...] = ({"lang": "en"},)
NEUTRAL_READS: tuple[tuple[str, str, str], ...] = (("N", "N", "N"),)


@functools.cache
def _data() -> ModuleType:
    return pins.module("gq3_plants_data")


@functools.cache
def _rows_rule() -> ModuleType:
    return pins.module("rows_rule")


def build(seed: str) -> dict[str, Any]:
    """The 48 M12-shaped plant units (deterministic in the seed)."""
    D = _data()
    seen: collections.Counter[tuple[str, str]] = collections.Counter()
    out: list[dict[str, Any]] = []
    for cls, lang, section, passage in D.ROWS_PLANTS:
        truth, contrary, pair = D.ROWS_TYPES[cls]
        a, b = passage.find("[["), passage.find("]]")
        if (
            lang not in pair
            or passage.count("[[") != 1
            or passage.count("]]") != 1
            or not 0 <= a < b
        ):
            raise Refused(f"ROWS plant {cls}/{lang}: malformed (one [[ ]] marked text expected)")
        surface = passage[a + 2 : b]
        if not surface.strip():
            raise Refused(f"ROWS plant {cls}/{lang}: an empty marked text")
        seen[(cls, lang)] += 1
        variant = seen[(cls, lang)]
        uid = "u" + h("m12kit-plant-uid", seed, cls, lang, variant)[:12]
        out.append(
            {
                "uid": uid,
                "language": lang,
                "section": section,
                "passage": passage[:a] + surface + passage[b + 2 :],
                "items": [{"sid": "s" + h("m12kit-sid", seed, uid, surface)[:10], "text": surface}],
                "truth": truth,
                "contrary": bool(contrary),
                "class": cls,
                "variant": variant,
            }
        )
    if len(seen) != 16 or any(v != VARIANTS for v in seen.values()):
        raise Refused("ROWS plants: three variants of every (class, language) expected")
    if len({p["uid"] for p in out}) != len(out):
        raise Refused("ROWS plants: two plants share a uid (kit defect)")
    return {
        "schema": PLANTS_SCHEMA,
        "seed": seed,
        "source": "gq3kit/plants_data.py ROWS_PLANTS / ROWS_TYPES (pins gq3_plants_data)",
        "source_sha256": pins.PINS["gq3_plants_data"][1],
        "counts": {lang: sum(1 for p in out if p["language"] == lang) for lang in LANGS},
        "plants": out,
    }


def freeze(lo: Path, doc: Mapping[str, Any]) -> str:
    """local-only/frozen/plants.json, written ONCE; returns its sha256."""
    if doc.get("schema") != PLANTS_SCHEMA:
        raise Refused(f"plants: schema is not {PLANTS_SCHEMA!r}")
    return write_once(Path(lo) / "frozen" / "plants.json", dumps(doc))


def load(lo: Path) -> dict[str, Any]:
    doc = read_json(Path(lo) / "frozen" / "plants.json")
    if not isinstance(doc, dict) or doc.get("schema") != PLANTS_SCHEMA:
        raise Refused(f"plants.json: schema is not {PLANTS_SCHEMA!r}")
    return doc


def select(
    plants: Mapping[str, Any], language: str, k: int = 8, *, key: str
) -> list[dict[str, Any]]:
    """The k plants of one shard (OD-3): the shard's language only; the language's classes taken in turn (class order
    and each class's variants seeded by ``key``, e.g. the shard id), so k = 8 gives two of each of its four classes."""
    if not key:
        raise Refused("plants.select: a key (the shard's) is required")
    seed = str(plants.get("seed") or "")
    pool = [dict(p) for p in plants.get("plants") or [] if p.get("language") == language]
    if k < 1 or k > len(pool):
        raise Refused(f"plants.select: k {k} outside 1..{len(pool)} for {language!r}")
    by: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for p in pool:
        by[str(p["class"])].append(p)
    classes = sorted(by, key=lambda c: (h("m12kit-plant-class", seed, key, c), c))
    for c in classes:
        by[c].sort(key=lambda p: (h("m12kit-plant-pick", seed, key, p["uid"]), p["uid"]))
    picked: list[dict[str, Any]] = []
    i = 0
    while len(picked) < k:
        for c in classes:
            if i < len(by[c]) and len(picked) < k:
                picked.append(by[c][i])
        i += 1
    return sorted(picked, key=lambda p: (h("m12kit-plant-order", seed, key, p["uid"]), p["uid"]))


def _lane(rec: Mapping[str, Any]) -> tuple[str, int]:
    """A lane-read of rows_rule's G2 = (shard, slot) (OD-3)."""
    return str(rec["shard_id"]), int(rec["slot"])


def g2(
    planted: Sequence[Mapping[str, Any]], preads: Sequence[tuple[str | None, str | None]]
) -> tuple[bool, str]:
    """(G2 holds, rows_rule's why) through the SEALED rows_rule.outcome: G1 and G3 are made to hold by one neutral unit
    (NEUTRAL_UNITS / NEUTRAL_READS), so the outcome reads FAIL exactly when G2 fails. Refuses an outcome rows_rule could
    only give through G1 / G3 (a kit defect)."""
    out, why = _rows_rule().outcome(
        list(NEUTRAL_UNITS), list(NEUTRAL_READS), list(planted), list(preads)
    )
    if out == "PASS":
        return True, str(why)
    if out == "FAIL" and str(why).startswith("G2"):
        return False, str(why)
    raise Refused(f"plants: rows_rule read {out!r} outside G2 on the neutral unit (kit defect)")


def check(plants: Mapping[str, Any], fold: Mapping[str, Any]) -> dict[str, Any]:
    """THE KNOWN-ANSWER CHECK (N7): every planted read of a canary or main lane-read (shard, slot) against its truth
    letter. stop = the ROWS kit's own stop rule = the sealed rows_rule's G2 (planted catch >= 0.625 in every lane-read,
    >= 0.75 pooled over the casing-contrary plants), evaluated through rows_rule.outcome itself: each lane-read plant
    is one planted item whose lane is its (shard, slot) and whose two rows_rule reads are that one read, so rows_rule's
    per-(lane, slot) catches and its contrary pool are exactly the lane-read catches and the contrary catch. A planted
    read without a valid label is NOT the truth (rows_rule compares the read to the truth): it counts as missed and is
    listed (``unlabelled``). A plant of a lane-read still unaudited / pending makes the check not ready (``ready``
    false). No lane-read plant, or no casing-contrary one: refused (a kit defect: OD-3 plants 8 a shard)."""
    truth = {str(p["uid"]): p for p in plants.get("plants") or []}
    planted: list[dict[str, Any]] = []
    preads: list[tuple[str | None, str | None]] = []
    lanes: dict[tuple[str, int], list[bool]] = collections.defaultdict(list)
    contrary: list[bool] = []
    unlabelled = pending = 0
    report: dict[str, list[int]] = {"third": [0, 0], "reissue": [0, 0]}
    for _k, rec in sorted((fold.get("plants") or {}).items()):
        p = truth.get(str(rec["uid"]))
        if p is None:
            raise Refused("plants.check: a planted read of an unknown plant (kit defect)")
        if rec["status"] != "read":
            pending += 1
            continue
        got = (rec.get("read") or {}).get("kind")
        hit = got == p["truth"]
        if rec["shard_kind"] not in LANE_KINDS:
            report[str(rec["shard_kind"])][0] += hit
            report[str(rec["shard_kind"])][1] += 1
            continue
        unlabelled += got is None
        planted.append({"lane": _lane(rec), "truth": p["truth"], "contrary": bool(p["contrary"])})
        preads.append((got, got))
        lanes[_lane(rec)].append(hit)
        if p["contrary"]:
            contrary.append(hit)
    if not planted:
        raise Refused(
            "plants.check: no planted read of a canary or main lane-read (kit defect: OD-3)"
        )
    if not contrary:
        raise Refused("plants.check: no casing-contrary planted read (kit defect: G2 pools them)")
    ok, why = g2(planted, preads)
    return {
        "planted": len(planted),
        "missed": sum(
            1 for (got, _g), pl in zip(preads, planted, strict=True) if got != pl["truth"]
        ),
        "stop": not ok,
        "why": why,
        "rule": "the sealed rows_rule G2 through rows_rule.outcome (lane-read = (shard, slot); OD-3)",
        "lane_reads": [
            {"shard_id": s, "slot": slot, "caught": sum(v), "planted": len(v)}
            for (s, slot), v in sorted(lanes.items())
        ],
        "contrary": {"caught": sum(contrary), "planted": len(contrary)},
        "unlabelled": unlabelled,
        "pending": pending,
        "ready": pending == 0,
        "report_only": {k: {"caught": v[0], "planted": v[1]} for k, v in sorted(report.items())},
    }


def known_answer(result: Mapping[str, Any]) -> dict[str, Any]:
    """The label file's known_answer block (m12 LABELS_SCHEMA): {planted, missed, stop}."""
    if not result.get("ready"):
        raise Refused(
            "plants: the known-answer check is not ready (a planted lane-read is pending)"
        )
    return {
        "planted": int(result["planted"]),
        "missed": int(result["missed"]),
        "stop": bool(result["stop"]),
    }


def summary_lines(result: Mapping[str, Any]) -> list[str]:
    """Counts only."""
    lr = ", ".join(f"{x['caught']} of {x['planted']}" for x in result["lane_reads"])
    c = result["contrary"]
    return [
        f"PLANTS M12 lane-read catch (floor 0.625 each): {lr} | contrary pooled {c['caught']} of {c['planted']} (floor "
        f"0.75) | unlabelled {result['unlabelled']} | pending {result['pending']}",
        "PLANTS M12 known answers -> "
        + (
            "STOP: a miss beyond the ROWS kit's stop rule (N7: NO READING)"
            if result["stop"]
            else "within the ROWS kit's stop rule"
        ),
    ]
