"""The legs of TC-FA-4 and their zero-cost audit.

* ``fa``       the REAL Farsi key-fact pack (lane fa-gold, FA-GOLD.2; 96 units, 561 facts; local-only, passed by path,
               refused unless its sha256 is the pinned one). Each unit is one passage with key facts anchored verbatim
               and uniquely in it. Scored by the anchor cover rule (``score``): the pack is NOT exhaustive claim gold,
               so precision and the suite scorer's claim f1 do not exist on it.
* ``fa_slice`` the synthetic Farsi slice (C7 round 3, STAGED: a gold root written by
               ``scripts/fa/gold/land_synth_slice.py stage-root``), scored by the suite scorer; report-only.
* ``en`` / ``ru`` / ``zh`` the pinned extraction suite's rows of that language (``SUITE_GOLD_ROOT``), suite scorer.
* ``mixed``    the four mixed-language suite rows; report-only.

Only ids, counts and offsets leave this module; the fa unit ids are label ids and never reach a tracked output.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines
from km.evalx.goldset import ExtractionPassage, load_suite

__all__ = [
    "FA_PACK_FACTS",
    "FA_PACK_SHA256",
    "FA_PACK_UNITS",
    "GATED_LEGS",
    "LEGS",
    "REPORT_ONLY_LEGS",
    "SUITE_CONTENT_HASH",
    "SUITE_GOLD_ROOT",
    "SUITE_LEG_COUNTS",
    "FaFact",
    "LegSet",
    "Unit",
    "audit",
    "fa_units_from_rows",
    "fa_vector",
    "fa_vector_problem",
    "load_fa_pack",
    "load_legs",
    "load_slice",
    "load_suite_legs",
]

#: Report order. Gated legs carry a bar; report-only legs are scored and printed, never gated.
LEGS: tuple[str, ...] = ("fa", "fa_slice", "en", "ru", "zh", "mixed")
GATED_LEGS: tuple[str, ...] = ("fa", "en", "ru", "zh")
REPORT_ONLY_LEGS: tuple[str, ...] = ("fa_slice", "mixed")

#: The extraction suite the en/ru/zh legs read (<gold root>/extraction/manifest.json content_hash); another hash refuses.
SUITE_CONTENT_HASH = "9720f0256bc4e9cc61ac029a2fe0bb3725f5afa2b70f7f015f41799de2be75f7"
#: The gold root (repo-relative) that holds that suite on the candidate: the byte-identical frozen copy of the 9720f025
#: suite (D-117 P3 / D-147 / D-153: pre-store-p 6c4e0a6c5 promoted the live ``eval/gold`` to the fa-carrying d1f3297c
#: suite and froze 9720f025 here). The default of every ``--gold-root``; the ing2-inst candidate-tree rehearsal ran on it.
SUITE_GOLD_ROOT = "eval/gold/frozen/extraction-9720f025"
#: (items, gold claims) per suite leg as the card states them (TEST-CARD-TC-FA-4.md section 2); the audit re-counts.
SUITE_LEG_COUNTS: dict[str, tuple[int, int]] = {
    "en": (217, 215),
    "ru": (171, 171),
    "zh": (84, 84),
    "mixed": (4, 8),
}
#: The real fa pack: sha256 of pack-fa.jsonl (eval/reports/session-141b/lanes/fa-gold/counts/extract-final.json
#: "pack_sha256"), its units and facts.
FA_PACK_SHA256 = "e390cb4786a5e0a07c5abe4ee164b9b7f6cea4c41cfcef5104997ff1aba0740c"
FA_PACK_UNITS = 96
FA_PACK_FACTS = 561


@dataclass(frozen=True)
class FaFact:
    """One gold key fact reduced to what the scorer reads: its anchor span in the unit text and its polarity."""

    index: int
    anchor_start: int
    anchor_end: int
    polarity: str  # "affirms" | "negates"


@dataclass(frozen=True)
class Unit:
    """One item of one leg: the passage the extractor sees, plus the fa facts (fa leg only)."""

    leg: str
    item_id: str
    passage: ExtractionPassage
    facts: tuple[FaFact, ...] = ()

    @property
    def n_gold(self) -> int:
        return len(self.facts) if self.leg == "fa" else len(self.passage.claims)


@dataclass(frozen=True)
class LegSet:
    """The loaded legs: ``units[leg]`` in item-id order, plus the identity of every input."""

    units: Mapping[str, tuple[Unit, ...]]
    sources: Mapping[str, Mapping[str, Any]]

    def all_units(self) -> list[Unit]:
        return [u for leg in LEGS for u in self.units.get(leg, ())]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_suite_legs(gold_root: Path) -> tuple[dict[str, tuple[Unit, ...]], dict[str, Any]]:
    """The en / ru / zh / mixed legs from the committed extraction suite (loader checks: hash, spans, recounts)."""
    suite = load_suite(Path(gold_root), "extraction")
    if suite.manifest.content_hash != SUITE_CONTENT_HASH:
        raise ValueError(
            f"extraction suite content_hash {suite.manifest.content_hash} is not the pinned {SUITE_CONTENT_HASH}"
        )
    by_leg: dict[str, list[Unit]] = {leg: [] for leg in SUITE_LEG_COUNTS}
    for p in suite.items:
        if p.language in by_leg:
            by_leg[p.language].append(Unit(leg=p.language, item_id=p.id, passage=p))
    legs = {leg: tuple(sorted(us, key=lambda u: u.item_id)) for leg, us in by_leg.items()}
    return legs, {"gold_root": str(gold_root), "content_hash": suite.manifest.content_hash}


def fa_units_from_rows(rows: Iterable[Mapping[str, Any]]) -> tuple[Unit, ...]:
    """fa units from pack rows (the pack-fa.jsonl shape). Refuses an anchor that is not verbatim and unique."""
    units: list[Unit] = []
    for row in rows:
        text = str(row["text"])
        facts: list[FaFact] = []
        for i, f in enumerate(row.get("facts") or []):
            s, e = int(f["anchor_start"]), int(f["anchor_end"])
            anchor = str(f.get("anchor", ""))
            if not (0 <= s < e <= len(text)) or text[s:e] != anchor or text.count(anchor) != 1:
                raise ValueError(
                    f"fa unit #{len(units)} fact #{i}: anchor not verbatim+unique at its offsets"
                )
            pol = str(f.get("polarity", "affirms"))
            if pol not in ("affirms", "negates"):
                raise ValueError(f"fa unit #{len(units)} fact #{i}: polarity {pol!r}")
            facts.append(FaFact(index=i, anchor_start=s, anchor_end=e, polarity=pol))
        uid = str(row["unit_id"])
        passage = ExtractionPassage(
            id=uid,
            text=text,
            doc=str(row.get("doc_id", "")),
            doc_char_start=int(row.get("char_start", 0)),
            source_type="techdoc",
            language="fa",
            entities=[],
            relations=[],
            claims=[],
        )
        units.append(Unit(leg="fa", item_id=uid, passage=passage, facts=tuple(facts)))
    ids = [u.item_id for u in units]
    if len(set(ids)) != len(ids):
        raise ValueError("fa pack: duplicate unit ids")
    return tuple(sorted(units, key=lambda u: u.item_id))


def load_fa_pack(
    path: Path, *, expect_sha256: str = FA_PACK_SHA256
) -> tuple[tuple[Unit, ...], dict[str, Any]]:
    """The real fa pack (local-only, by path). Refused unless its bytes are the pinned pack."""
    path = Path(path)
    got = _sha256(path)
    if got != expect_sha256:
        raise ValueError(f"fa pack sha256 {got} is not the pinned {expect_sha256}")
    rows = [
        json.loads(line) for line in jsonl_lines(path.read_text(encoding="utf-8")) if line.strip()
    ]
    return fa_units_from_rows(rows), {"path_sha256": got}


def load_slice(gold_root: Path) -> tuple[tuple[Unit, ...], dict[str, Any]]:
    """The staged synthetic fa slice: the fa rows of the extraction suite under a STAGED gold root (report-only)."""
    suite = load_suite(Path(gold_root), "extraction")
    units = tuple(
        sorted(
            (
                Unit(leg="fa_slice", item_id=p.id, passage=p)
                for p in suite.items
                if p.language == "fa"
            ),
            key=lambda u: u.item_id,
        )
    )
    return units, {"gold_root": str(gold_root), "content_hash": suite.manifest.content_hash}


def load_legs(
    *,
    gold_root: Path,
    fa_pack: Path | None,
    slice_root: Path | None,
    expect_fa_sha256: str = FA_PACK_SHA256,
) -> LegSet:
    """Every leg the run reads. A missing fa pack is refused (the fa leg is the A/B); the slice is optional."""
    units, sources = {}, {}
    suite_legs, src = load_suite_legs(gold_root)
    units.update(suite_legs)
    sources["suite"] = src
    if fa_pack is None:
        raise ValueError("the fa leg needs --fa-pack (the real pack, local-only)")
    units["fa"], sources["fa"] = load_fa_pack(fa_pack, expect_sha256=expect_fa_sha256)
    if slice_root is not None:
        units["fa_slice"], sources["fa_slice"] = load_slice(slice_root)
    return LegSet(units=units, sources=sources)


FA_COUNTS_PATH = Path(__file__).with_name("fa_counts.json")


def fa_vector(units: Iterable[Unit]) -> list[list[int]]:
    """The fa pack's per-unit [facts, negated facts], sorted descending (counts only, no ids)."""
    return sorted(
        ([len(u.facts), sum(1 for f in u.facts if f.polarity == "negates")] for u in units),
        reverse=True,
    )


def fa_vector_problem(units: Iterable[Unit], path: Path = FA_COUNTS_PATH) -> str | None:
    """EVAL.14 deviation guard (D-164): the pack read at the sitting must have the per-unit vector the C4 simulation
    used (fa_counts.json); otherwise C4 is void and the card reads NO READING."""
    want = json.loads(Path(path).read_text(encoding="utf-8"))["facts_negates_per_unit"]
    got = fa_vector(units)
    return (
        None
        if got == want
        else "the fa pack's per-unit vector differs from fa_counts.json: C4 is void"
    )


def audit(legs: LegSet) -> dict[str, Any]:
    """Counts only: items and gold per leg, empty items, fa polarity mix, against the card's figures."""
    out: dict[str, Any] = {"legs": {}, "problems": []}
    for leg in LEGS:
        us = legs.units.get(leg)
        if us is None:
            continue
        row = {
            "items": len(us),
            "gold": sum(u.n_gold for u in us),
            "items_without_gold": sum(1 for u in us if u.n_gold == 0),
        }
        if leg == "fa":
            row["polarity"] = dict(sorted(Counter(f.polarity for u in us for f in u.facts).items()))
        else:
            row["relations"] = sum(len(u.passage.relations) for u in us)
        out["legs"][leg] = row
        want = SUITE_LEG_COUNTS.get(leg) or (
            (FA_PACK_UNITS, FA_PACK_FACTS) if leg == "fa" else None
        )
        if leg == "fa" and len(us) == FA_PACK_UNITS:
            vp = fa_vector_problem(us)
            if vp:
                out["problems"].append(vp)
        if want is not None and (row["items"], row["gold"]) != want:
            out["problems"].append(
                f"{leg}: items/gold {row['items']}/{row['gold']} != card {want[0]}/{want[1]}"
            )
    return out
