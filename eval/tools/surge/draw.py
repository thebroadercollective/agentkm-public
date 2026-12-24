"""The surge subject draw — seeded, bounded, OI-201 posture (plan §2.2/§2.3, W8-1 lane A).

Forked from ``eval/tools/oi341_subject_draw.py``: the same predicates, the same
sort-then-seeded-shuffle determinism (documents by ``sha256``, chunks by ``(seq, chunk_id)``
BEFORE any shuffle, so DB row order never reaches the sample), the same bounded ``READ ONLY``
discipline with ``SET LOCAL statement_timeout`` and a conservative ``work_mem``, **no vector
column is ever selected**, and the same doc cap. It writes NOTHING to the database.

Two deliberate differences from OI-341's draw:

* the cell table is ``language × answerable × evidence_strata`` (plan §2.2), not the retrieval
  ``pair``; ``multi_doc`` and ``visual`` are sub-counts of the answerable cells;
* seeds are OVER-DRAWN ``ceil(1.5 × n)`` (floor ``n + 1``) per cell, because ≈ 19 % of seeds are
  refused at authoring (the OI-341/E5 measurement) and a cell short of its target is a pack
  defect, not a statistic.

Text is fetched ONLY for the chunks actually drawn (a second pkey-keyed read): the chunk index
carries identities and ``length(text)``, never the corpus's text at corpus scale.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/surge/draw.py --pilot --seed 83 \\
        --census --out-dir eval/real/gold/surge/draw
    … --full --budget eval/packs/surge/PREREG-w8-surge.md   # refuses without a filled §10

Exit codes: 0 ok · 2 assertion failure (a marker chunk in the draw) · 3 DB/manifest unavailable ·
4 ``--full`` without a registered authoring budget (plan §2.3, r1 finding T-4).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import sys
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import bindparam, create_engine, text

from surge.models import SURGE_LANGUAGES

__all__ = [
    "FULL_CELLS",
    "PILOT_CELLS",
    "ZH_TRANCHE_CELLS",
    "CellTableError",
    "Slot",
    "allocate_slots",
    "check_cells",
    "over_draw",
]

#: Seed chunk length window (plan §2.3, inherited from OI-341 §1.3).
MIN_SEED_CHARS = 400
MAX_SEED_CHARS = 4000

#: Items per document, applied to SEEDS and GLOBALLY (stricter than OI-341's per-pair cap):
#: with over-draw, capping the seeds is the only way to guarantee the ITEM cap holds whichever
#: seeds the authoring lanes accept.
DEFAULT_DOC_CAP = 2

#: Multi-doc entity candidates read by default. A BOUNDED aggregate over ``km.claims`` ordered by
#: ``entity_id`` — i.e. a fixed, arbitrary subset of the entity universe, not a sample of it — so
#: the census records both the limit and the candidates actually scanned per cell (F-11).
#: Raised 1500 → 3000 for the full set: the `both` cells are ENTITY-bound, not cap-bound (4,586
#: `no_document_pair_for_the_strata` over the 1,500 universe; lane-a2 review's owner note).
DEFAULT_ENTITY_LIMIT = 1500
#: …and 3000 for ``--full``, where the `both` cells are ENTITY-bound (4,586
#: `no_document_pair_for_the_strata` over the 1,500 universe). It is NOT raised for `--pilot`: the
#: entity list and its seeded shuffle decide which multi-doc pair is drawn, so a wider universe
#: re-draws the FROZEN pilot (measured). `--entity-limit` overrides either default.
FULL_ENTITY_LIMIT = 3000

#: **The furniture-section filter** (PREREG §10 re-shape 2, ``--full`` ONLY). Measured on the
#: pilot: 3 of its 6 refusals and 4 of 15 evidence chunks in one lane were bibliographic or
#: navigation furniture, and BOTH chunks of two multi-doc seeds were — a shared-entity join over a
#: corpus whose boilerplate repeats entity names lands on navboxes and citation lists
#: (surge-seed-0002 / 0007 / 0008 / 0018 / 0026).
#:
#: A section name matches on ANY ``section_path`` segment, case-insensitively.
FURNITURE_SECTIONS = frozenset(
    name.casefold()
    for name in (
        "References",
        "Citations",
        "Notes",
        "External links",
        "Bibliography",
        "Further reading",
        "See also",
        "Литература",
        "Примечания",
        "Ссылки",
        "См. также",
        "Источники",
    )
)

#: Furniture names that appear only as a HEADING (never as a section_path segment on this corpus).
HEADING_ONLY_FURNITURE = ("Материалы по теме",)

#: Text-start markers, each PINNED from a named pilot seed — a reference list or a navbox often
#: carries NO ``section_path`` at all (a continuation chunk), so the section name alone missed
#: surge-seed-0002[0] and surge-seed-0006[1].
#: A citation SHAPE somewhere in the head. The two NUMERIC markers below fire only WITH one:
#: ``^\d{1,3}\.\s+\S`` alone matched 145 chunks of which 76 were body text of technical
#: documents — an RFC's "1.  Introduction", a techdoc's "3. Heat-of-Compression Check", a
#: standard's "1. Провода, шнуры, кабели …" — i.e. precisely the chunks a surge question on a
#: `standard` / `techdoc` is authored from (lane-a2 review MAJOR 1; §10's evidence for the marker
#: is Wikipedia-only).
_CITATION_SHAPE = re.compile(
    r"https?://|\bwww\.|\bRetrieved\b|\bArchived\b|Дата обращения|Архивировано"
    r"|\bdoi:|\bISBN\b|\bISSN\b|\bpp?\.\s*\d|\bс\.\s*\d|\(PDF\)|\bvol\.\s*\d",
    re.IGNORECASE,
)

#: Markers that additionally REQUIRE :data:`_CITATION_SHAPE` in the head.
_NEEDS_CITATION_SHAPE = frozenset({"numbered_citation", "citation_continuation"})

FURNITURE_TEXT_MARKERS: tuple[tuple[str, str], ...] = (
    # the ru.wikipedia navbox table header: "| [[IMAGE: Перейти к шаблону «IBM»]] …"
    (r"^\|\s*\[\[IMAGE:[^\]]*(?:шаблон|template)", "navbox_template (surge-seed-0008, 0018)"),
    # a Wikipedia citation bullet
    (r"^-\s*↑\s", "citation_bullet (surge-seed-0006)"),
    # a numbered citation-list continuation ("162. Об отравлении …")
    (r"^\d{1,3}\.\s+\S", "numbered_citation (surge-seed-0002, 0006)"),
    # a citation-list continuation opening mid-entry
    (
        r"^(?:Retrieved|Archived|Дата обращения|Архивировано)\b",
        "citation_continuation (surge-seed-0002, 0006)",
    ),
    # a chunk whose own first line is the furniture heading (section_path may be absent). The
    # alternation is DERIVED from FURNITURE_SECTIONS (+ the heading-only name) so the two lists
    # cannot drift apart (lane-a2 review MINOR 4).
    (
        r"^#{1,6}\s*(?:"
        + "|".join(
            re.escape(name) for name in (*sorted(FURNITURE_SECTIONS), *HEADING_ONLY_FURNITURE)
        )
        + r")\b",
        "furniture_heading (surge-seed-0002, 0007, 0026, 0036, 0042)",
    ),
)
_FURNITURE_TEXT_RE = tuple(
    (re.compile(pattern, re.IGNORECASE | re.MULTILINE), label)
    for pattern, label in FURNITURE_TEXT_MARKERS
)

#: **The visual meta-summary filter** (E10 finding 15, ``--full`` ONLY). A `visual` chunk's text is
#: the VLM transcription, and on this corpus the predicate ``kind = 'visual' AND embedding_v IS NOT
#: NULL`` admits SCANNED TEXT PAGES whose "transcription" is an English meta-summary of the page's
#: prose — not figure content. Both `ru` visual pilot seeds were of that shape (surge-seed-0012
#: refused as `figure_unreadable`; surge-seed-0013 → item surge-0029, which measures text retrieval
#: of a boilerplate footer and calls it visual), so the ru visual cell held no real figure at all.
#: The markers keep a real figure ("This is the official seal of …", surge-seed-0010; "This figure
#: displays a waveform editor …", surge-seed-0011) and drop the meta-summaries.
VISUAL_META_SUMMARY_MARKERS: tuple[tuple[str, str], ...] = (
    (
        r"^This (?:is|appears to be) an? (?:document|fragment|page|scan|excerpt|text|screenshot)",
        "meta_summary_opener (surge-seed-0012, 0013)",
    ),
    (
        r"^(?:The|This) image (?:shows|contains|depicts|is) [^.]{0,60}\b"
        r"(?:page|text|document|excerpt|passage)\b",
        "meta_summary_image_of_text (E10 finding 15)",
    ),
    (
        r"^This (?:document|page|text) (?:excerpt|fragment|section)\b",
        "meta_summary_document (surge-seed-0013)",
    ),
)
_VISUAL_META_RE = tuple(
    (re.compile(pattern, re.IGNORECASE), label) for pattern, label in VISUAL_META_SUMMARY_MARKERS
)


def visual_meta_summary_reason(head: str | None) -> str | None:
    """``None`` when the transcription reads as FIGURE content, else which marker matched."""
    start = (head or "").lstrip()
    for pattern, label in _VISUAL_META_RE:
        if pattern.match(start):
            return label
    return None


#: How much of a chunk the index reads to apply the marker rule (never the whole text: OI-201).
FURNITURE_HEAD_CHARS = 240


def furniture_reason(section_path: str | None, head: str | None) -> str | None:
    """``None`` when the chunk is a usable seed, else WHY it is furniture.

    Two rules, both pinned from named pilot seeds: a ``section_path`` SEGMENT in
    :data:`FURNITURE_SECTIONS`, or a text start in :data:`FURNITURE_TEXT_MARKERS`.
    """
    for segment in (section_path or "").split(">"):
        if segment.strip().casefold() in FURNITURE_SECTIONS:
            return f"section_path:{segment.strip()}"
    start = (head or "").lstrip()
    for pattern, label in _FURNITURE_TEXT_RE:
        if not pattern.match(start):
            continue
        if label.split()[0] in _NEEDS_CITATION_SHAPE and not _CITATION_SHAPE.search(start):
            continue  # a numbered BODY clause ("1. Introduction"), not a citation list
        return f"text_marker:{label}"
    return None


#: Documents status predicate — RECORDED in the census so a later re-draw on a corpus with
#: `degraded` rows is not read as drift (r2 finding N-11).
DOC_STATUS_PREDICATE = "status IN ('active','degraded')"

TEXT_SEED_PREDICATE = (
    "retrievable AND extract_eligible AND NOT graphic_dropped AND kind IN ('text','table')"
    f" AND length(text) BETWEEN {MIN_SEED_CHARS} AND {MAX_SEED_CHARS}"
)
VISUAL_SEED_PREDICATE = (
    "retrievable AND NOT graphic_dropped AND kind = 'visual' AND embedding_v IS NOT NULL"
)

#: The plan §2.2 table, mirrored EXACTLY. Columns: the three answerable strata, the two
#: unanswerable kinds, the row total, and the multi_doc / visual sub-counts of the answerable
#: cells.
PILOT_CELLS: dict[str, dict[str, int]] = {
    "en": {
        "same_language": 10,
        "other_language": 3,
        "both": 2,
        "topic_adjacent": 2,
        "off_topic": 1,
        "total": 18,
        "multi_doc": 3,
        "visual": 1,
    },
    "ru": {
        "same_language": 3,
        "other_language": 1,
        "both": 1,
        "topic_adjacent": 1,
        "off_topic": 0,
        "total": 6,
        "multi_doc": 1,
        "visual": 1,
    },
    "de": {
        "same_language": 1,
        "other_language": 1,
        "both": 0,
        "topic_adjacent": 1,
        "off_topic": 0,
        "total": 3,
        "multi_doc": 0,
        "visual": 0,
    },
    "es": {
        "same_language": 0,
        "other_language": 3,
        "both": 0,
        "topic_adjacent": 0,
        "off_topic": 0,
        "total": 3,
        "multi_doc": 1,
        "visual": 0,
    },
}

#: The FULL table is plan §2.2's, with ONE row CORRECTED BY CITATION: the plan's ``de`` row says
#: ``both 9`` with ``multi_doc 6``, which no item can represent (``both`` ⇒ two languages ⇒ two
#: documents ⇒ ``multi_doc``; ``SurgeItem`` refuses anything else), and the Fable review of this
#: lane ruled option (a) — **``de`` ``multi_doc`` becomes 9**, so the pack's ``multi_doc`` total is
#: **131**, not 128. The plan's arithmetic is fixed at the post-pilot re-pre-registration (E2);
#: ``PLAN_FULL_DE_ROW_AS_WRITTEN`` below keeps the original numbers so the correction stays
#: visible and a test can pin that the row as written is REFUSED.
#: Plan §2.2's ``de`` row VERBATIM — kept only so the correction above is legible and testable.
PLAN_FULL_DE_ROW_AS_WRITTEN: dict[str, int] = {
    "same_language": 4,
    "other_language": 30,
    "both": 9,
    "topic_adjacent": 6,
    "off_topic": 1,
    "total": 50,
    "multi_doc": 6,
    "visual": 2,
}

FULL_CELLS: dict[str, dict[str, int]] = {
    "en": {
        "same_language": 417,
        "other_language": 119,
        "both": 59,
        "topic_adjacent": 84,
        "off_topic": 21,
        "total": 700,
        "multi_doc": 90,
        "visual": 30,
    },
    "ru": {
        "same_language": 102,
        "other_language": 43,
        "both": 25,
        "topic_adjacent": 24,
        "off_topic": 6,
        "total": 200,
        "multi_doc": 26,
        "visual": 9,
    },
    "de": {
        "same_language": 4,
        "other_language": 30,
        "both": 9,
        "topic_adjacent": 6,
        "off_topic": 1,
        "total": 50,
        "multi_doc": 9,  # CORRECTED from the plan's 6 (both ⇒ multi_doc); pack total 131
        "visual": 2,
    },
    "es": {
        "same_language": 0,
        "other_language": 42,
        "both": 0,
        "topic_adjacent": 6,
        "off_topic": 2,
        "total": 50,
        "multi_doc": 6,
        "visual": 2,
    },
}

#: **The ZH TRANCHE table** — W8-4 session 103, row 4d. A SEPARATE, report-only pack
#: (``eval/real/gold/surge-zh/``) with its own pre-registration
#: ``eval/packs/surge/PREREG-w8-surge-zh.md``; it is NEVER unioned with, subtracted from or added to
#: ``PILOT_CELLS``/``FULL_CELLS``, and the committed 992-item pack is untouched by it.
#:
#: 50 items, mirroring the pinned table's ``de``/``es`` row size against the 28 zh documents the draw
#: population holds: answerable ``same 30 / other 8 / both 4`` = 42, unanswerable
#: ``topic_adjacent 6 / off_topic 2`` = 8, ``multi_doc 6`` (>= ``both``), ``visual 0``.
#: ``visual 0`` is DELIBERATE and said rather than silently dropped: the zh draw population carries
#: **2** eligible visual seed chunks in total (both on ``kernel-*-zh.pdf``), so a visual cell would be
#: drawn from a population of two — not a stratum, a coincidence.
ZH_TRANCHE_CELLS: dict[str, dict[str, int]] = {
    "zh": {
        "same_language": 30,
        "other_language": 8,
        "both": 4,
        "topic_adjacent": 6,
        "off_topic": 2,
        "total": 50,
        "multi_doc": 6,
        "visual": 0,
    },
}

#: The zh tranche's multi-doc entity universe. ``fetch_multi_doc_entities`` takes the ``limit``
#: LOWEST ``entity_id``s, so a limit below the universe is an ARBITRARY subset (the census says so).
#: Measured on ``km`` 2026-09-22 (``eval/reports/session-103/lane-s/probes/05-zh-multidoc-entities.txt``):
#: **11,648** entities have claims in >= 2 documents, of which **475** reach a zh AND an en document
#: and **107** reach >= 2 zh documents. 12000 covers the whole universe, so the zh ``both`` cell is
#: drawn from every candidate rather than from the lowest-id quarter of them.
ZH_ENTITY_LIMIT = 12000

STRATA = ("same_language", "other_language", "both")
UNANSWERABLE = ("topic_adjacent", "off_topic")


class CellTableError(ValueError):
    """A cell table that does not sum, or that asks for an item the model cannot represent."""


def check_cells(table: dict[str, dict[str, int]]) -> None:
    """REFUSE a cell table that does not sum (plan §2.2). Raises :class:`CellTableError`.

    Four rules, each of them a refusal the draw would otherwise discover halfway through:

    1. every count is a non-negative int and no key is unknown;
    2. ``same + other + both + topic_adjacent + off_topic == total``;
    3. ``multi_doc >= both`` — a ``both`` item's evidence spans two LANGUAGES, so it spans two
       documents, so it IS multi_doc (``SurgeItem`` enforces exactly this);
    4. ``multi_doc + visual <= answerable`` and ``multi_doc - both <= same + other`` — a visual
       item is one visual chunk (never multi-doc), and the extra multi-doc items have to fit in
       the single-language strata.
    """
    known = {*STRATA, *UNANSWERABLE, "total", "multi_doc", "visual"}
    problems: list[str] = []
    for language, row in table.items():
        if language not in SURGE_LANGUAGES:
            problems.append(f"{language}: not a surge language {SURGE_LANGUAGES}")
            continue
        unknown = set(row) - known
        if unknown:
            problems.append(f"{language}: unknown keys {sorted(unknown)}")
        missing = known - set(row)
        if missing:
            problems.append(f"{language}: missing keys {sorted(missing)}")
            continue
        if any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in row.values()):
            problems.append(f"{language}: every count must be a non-negative int: {row}")
            continue
        answerable = sum(row[s] for s in STRATA)
        summed = answerable + sum(row[k] for k in UNANSWERABLE)
        if summed != row["total"]:
            problems.append(
                f"{language}: cells sum to {summed} but total says {row['total']}"
                f" ({' + '.join(f'{k}={row[k]}' for k in (*STRATA, *UNANSWERABLE))})"
            )
        if row["multi_doc"] < row["both"]:
            problems.append(
                f"{language}: multi_doc {row['multi_doc']} < both {row['both']} — every 'both'"
                " item spans two languages and therefore two documents, so it IS multi_doc"
            )
        if row["multi_doc"] + row["visual"] > answerable:
            problems.append(
                f"{language}: multi_doc {row['multi_doc']} + visual {row['visual']} exceeds the"
                f" {answerable} answerable items (a visual item is one visual chunk)"
            )
        if row["multi_doc"] - row["both"] > row["same_language"] + row["other_language"]:
            problems.append(
                f"{language}: {row['multi_doc'] - row['both']} multi_doc items beyond 'both' do"
                f" not fit in same_language + other_language"
            )
    if problems:
        raise CellTableError("; ".join(problems))


def subtract_cells(
    table: dict[str, dict[str, int]], already: dict[str, dict[str, int]]
) -> dict[str, dict[str, int]]:
    """``table`` minus ``already``, cell by cell — what ``--full`` still owes after the pilot.

    Refuses (``CellTableError``) if any cell would go negative: that means the two tables
    disagree about what was already drawn, which is not something to resolve by clamping.
    """
    out: dict[str, dict[str, int]] = {}
    for language, row in table.items():
        done = already.get(language, {})
        remaining = {key: value - done.get(key, 0) for key, value in row.items()}
        negative = {k: v for k, v in remaining.items() if v < 0}
        if negative:
            raise CellTableError(
                f"{language}: the pilot drew more than the full table asks for: {negative}"
            )
        out[language] = remaining
    return out


#: Over-draw factor by SEED KIND, re-pre-registered on the pilot's MEASURED refusals
#: (PREREG-w8-surge §10, registered 2026-09-13T01:51:58Z): multi_doc refused 3 of 8 (37.5 %) and
#: visual 1 of 4 (25 %), both beyond the 1.5× margin, against single_doc 2 of 33 (6 %) and
#: unanswerable 0 of 6. **Applied to ``--full`` ONLY** — the pilot pack is FROZEN and its draw must
#: stay reproducible bit for bit.
DEFAULT_OVER_DRAW_FACTOR = 1.5
OVER_DRAW_FACTORS: dict[str, float] = {"multi_doc": 2.0, "visual": 2.0}


def over_draw(n: int, factor: float = DEFAULT_OVER_DRAW_FACTOR) -> int:
    """Seeds to draw for a cell of target ``n``: ``ceil(factor n)``, floor ``n + 1`` (r2 N-12)."""
    if n <= 0:
        return 0
    return max(math.ceil(factor * n), n + 1)


def over_draw_for(n: int, seed_kind: str, *, per_kind: bool) -> int:
    """The cell's seed count. ``per_kind`` is the ``--full`` re-shape; the pilot stays at 1.5×."""
    factor = (
        OVER_DRAW_FACTORS.get(seed_kind, DEFAULT_OVER_DRAW_FACTOR)
        if per_kind
        else (DEFAULT_OVER_DRAW_FACTOR)
    )
    return over_draw(n, factor)


@dataclass(frozen=True)
class Slot:
    """One ITEM slot of the cell table — what a seed is drawn FOR."""

    language: str
    answerable: bool
    evidence_strata: str | None
    unanswerable_kind: str | None
    multi_doc: bool
    visual: bool
    ordinal: int
    evidence_languages: tuple[str, ...]

    @property
    def cell_key(self) -> str:
        if self.answerable:
            return f"{self.language}:answerable:{self.evidence_strata}:{self.seed_kind}"
        return f"{self.language}:unanswerable:{self.unanswerable_kind}"

    @property
    def seed_kind(self) -> str:
        if not self.answerable:
            return self.unanswerable_kind or "off_topic"
        if self.multi_doc:
            return "multi_doc"
        if self.visual:
            return "visual"
        return "single_doc"

    @property
    def item_slot(self) -> str:
        return f"{self.cell_key}:{self.ordinal:03d}"


#: **The evidence-language pairing rule** (r1 finding F-1 / lane report A-2), PINNED here because
#: the draw executes it and the census only records it. The corpus is two languages — 380 `en` and
#: 236 `ru` eligible documents against 12 `de` and ONE `es` — so:
#:
#: * the other language of an ``en`` item is ``ru``, of a ``ru`` item is ``en``;
#: * a ``de`` / ``es`` item ALTERNATES ``en`` and ``ru`` by slot ordinal.
#:
#: `de`/`es` are never evidence for an `en`/`ru` item: one `html/es` document at doc cap 2 cannot
#: supply a stratum, and it is the posture plan §2.2 already assumes ("a de/es lane is told the
#: corpus is en/ru"). The earlier supply-ordered cycle produced LABELS the draw did not honour.
OTHER_LANGUAGE_RULE = (
    "en -> ru; ru -> en; zh -> en (STATED, never the round-robin); de/es alternate en/ru by slot "
    "ordinal (the corpus is en+ru); de/es/zh are never evidence for an en/ru item"
)
#: The same rule seeds a de/es TOPIC-ADJACENT slot (F-5): 12 `de` and 1 `es` documents cannot seed
#: the full set's topic-adjacent cells under the doc cap, and a de/es question on an en/ru topic is
#: the same posture as those items' `other_language` evidence.
TOPIC_ADJACENT_RULE = (
    "an en/ru/zh topic-adjacent seed is read in the item's OWN language; a de/es one alternates "
    "en/ru documents (12 de / 1 es documents cannot seed those cells under the doc cap)"
)

#: Documents-per-language ordering used only to REPORT supply, never to pair languages.
CORPUS_LANGUAGES = ("en", "ru")


def other_language_for(language: str, ordinal: int) -> str:
    """The evidence language of an ``other_language`` slot — :data:`OTHER_LANGUAGE_RULE`.

    ``zh -> en`` is STATED here, not left to the ``de``/``es`` round-robin: a zh item's
    ``other_language`` and ``both`` evidence is ENGLISH, because the zh set's own topics (Vue,
    ECharts, Dubbo, the Linux kernel docs, the Rust book, the Debian installer) have EN siblings in
    the corpus and no ru ones, and a round-robin would send half the cell to documents that share no
    subject with it. A ``both`` slot therefore pairs a zh document with an EN document.
    """
    if language == "en":
        return "ru"
    if language == "ru":
        return "en"
    if language == "zh":
        return "en"
    return CORPUS_LANGUAGES[ordinal % len(CORPUS_LANGUAGES)]


def topic_adjacent_language_for(language: str, ordinal: int) -> str:
    """The seed language of a topic-adjacent slot — :data:`TOPIC_ADJACENT_RULE`.

    ``zh -> zh`` is STATED, not inherited from ``CORPUS_LANGUAGES`` (which is en+ru and would send a
    zh topic-adjacent seed to an en document): a topic-adjacent UNANSWERABLE item is a question in
    the item's language ABOUT a seed's topic, and the 28-document zh population supplies its own.
    """
    if language in CORPUS_LANGUAGES or language == "zh":
        return language
    return CORPUS_LANGUAGES[ordinal % len(CORPUS_LANGUAGES)]


def allocate_slots(table: dict[str, dict[str, int]], *, doc_counts: dict[str, int]) -> list[Slot]:
    """Expand a cell table into ITEM slots, deterministically (no RNG).

    ``multi_doc`` is allocated to every ``both`` cell first (rule 3 of :func:`check_cells`), then
    to ``same_language``, then ``other_language``; ``visual`` to the remaining single-doc
    ``same_language`` slots first, then ``other_language``. Evidence languages follow
    :data:`OTHER_LANGUAGE_RULE` and :data:`TOPIC_ADJACENT_RULE` — and the DRAW takes each seed from
    the pool its own slot names, so a seed's label is the language of the document drawn (pinned by
    ``test_every_seed_label_matches_the_document_drawn``).

    ``doc_counts`` is checked, not consulted for pairing: a slot whose required evidence language
    has no eligible document is a REFUSAL, never a silent substitution.
    """
    check_cells(table)
    slots: list[Slot] = []

    def _require(language: str, code: str, stratum: str) -> None:
        if doc_counts.get(code, 0) <= 0:
            raise CellTableError(
                f"{language}: stratum {stratum!r} needs {code!r} evidence documents, and the "
                f"corpus supplies none"
            )

    for language in sorted(table):
        row = table[language]
        extra_multi = row["multi_doc"] - row["both"]
        visual_left = row["visual"]
        for stratum in STRATA:
            n = row[stratum]
            take_multi = n if stratum == "both" else min(extra_multi, n)
            if stratum != "both":
                extra_multi -= take_multi
            take_visual = 0
            if stratum != "both":
                take_visual = min(visual_left, n - take_multi)
                visual_left -= take_visual
            for i in range(n):
                multi = i < take_multi
                visual = take_multi <= i < take_multi + take_visual
                if stratum == "same_language":
                    _require(language, language, stratum)
                    langs = (language, language) if multi else (language,)
                else:
                    other = other_language_for(language, i)
                    _require(language, other, stratum)
                    if stratum == "both":
                        _require(language, language, stratum)
                    langs = (
                        (language, other)
                        if stratum == "both"
                        else ((other, other) if multi else (other,))
                    )
                slots.append(
                    Slot(
                        language=language,
                        answerable=True,
                        evidence_strata=stratum,
                        unanswerable_kind=None,
                        multi_doc=multi,
                        visual=visual,
                        ordinal=i + 1,
                        evidence_languages=langs,
                    )
                )
        for kind in UNANSWERABLE:
            for i in range(row[kind]):
                seed_languages: tuple[str, ...] = ()
                if kind == "topic_adjacent":
                    seed_language = topic_adjacent_language_for(language, i)
                    _require(language, seed_language, kind)
                    seed_languages = (seed_language,)
                slots.append(
                    Slot(
                        language=language,
                        answerable=False,
                        evidence_strata=None,
                        unanswerable_kind=kind,
                        multi_doc=False,
                        visual=False,
                        ordinal=i + 1,
                        evidence_languages=seed_languages,
                    )
                )
    return slots


# ---------------------------------------------------------------------------
# database (OI-201 posture) — identical discipline to oi341_subject_draw
# ---------------------------------------------------------------------------


def _engine(dsn: str):
    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(url, pool_pre_ping=True, future=True)


def _read(
    engine,
    sql: str,
    params: dict[str, Any],
    expanding: tuple[str, ...] = (),
    *,
    timeout: str = "60s",
) -> list[dict[str, Any]]:
    stmt = text(sql)
    for name in expanding:
        stmt = stmt.bindparams(bindparam(name, expanding=True))
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text(f"SET LOCAL statement_timeout = '{timeout}'"))
        conn.execute(text("SET LOCAL work_mem = '32MB'"))
        rows = conn.execute(stmt, params).mappings().all()
        conn.rollback()
    return [dict(r) for r in rows]


def fetch_documents(engine) -> list[dict[str, Any]]:
    return _read(
        engine,
        "SELECT doc_id, sha256, filename, language, status FROM km.documents"
        f" WHERE {DOC_STATUS_PREDICATE} ORDER BY sha256",
        {},
    )


def fetch_chunk_index(
    engine, doc_ids: list[str], *, visual: bool, batch: int = 25
) -> dict[str, list[dict[str, Any]]]:
    """Eligible seed-chunk IDENTITIES per document — no ``text``, no vector column.

    The text of the chunks actually drawn is fetched afterwards by
    :func:`fetch_chunk_text` (pkey-keyed), so the corpus's text is never pulled at corpus scale.
    """
    where = VISUAL_SEED_PREDICATE if visual else TEXT_SEED_PREDICATE
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for i in range(0, len(doc_ids), batch):
        window = doc_ids[i : i + batch]
        rows = _read(
            engine,
            "SELECT chunk_id, doc_id, seq, kind, language, section_path, char_start, char_end,"
            f"       length(text) AS text_length, left(text, {FURNITURE_HEAD_CHARS}) AS head"
            "  FROM km.chunks"
            f" WHERE doc_id IN :doc_ids AND {where}"
            " ORDER BY doc_id, seq, chunk_id",
            {"doc_ids": window},
            expanding=("doc_ids",),
        )
        for r in rows:
            out[str(r["doc_id"])].append(r)
    return out


def fetch_chunk_text(engine, chunk_ids: list[str], *, batch: int = 100) -> dict[str, str]:
    out: dict[str, str] = {}
    for i in range(0, len(chunk_ids), batch):
        rows = _read(
            engine,
            "SELECT chunk_id, text FROM km.chunks WHERE chunk_id IN :ids",
            {"ids": chunk_ids[i : i + batch]},
            expanding=("ids",),
        )
        for r in rows:
            out[str(r["chunk_id"])] = r["text"] or ""
    return out


def assert_no_markers(engine, chunk_ids: list[str]) -> int:
    if not chunk_ids:
        return 0
    rows = _read(
        engine,
        "SELECT count(*) AS n FROM km.chunks WHERE chunk_id IN :ids AND graphic_dropped",
        {"ids": chunk_ids},
        expanding=("ids",),
    )
    return int(rows[0]["n"]) if rows else 0


def fetch_multi_doc_entities(engine, limit: int = DEFAULT_ENTITY_LIMIT) -> list[dict[str, Any]]:
    """Entities whose claims span >= 2 documents (the OI-341 synthesis-subject shape).

    Bounded by ``LIMIT`` and ordered by ``entity_id`` so DB row order never reaches the shuffle.
    """
    return _read(
        engine,
        "WITH e AS ("
        "  SELECT entity_id, count(*) AS n_claims, count(DISTINCT doc_id) AS n_docs"
        "    FROM km.claims WHERE entity_id IS NOT NULL"
        "   GROUP BY entity_id HAVING count(DISTINCT doc_id) >= 2"
        ")"
        " SELECT e.entity_id, e.n_claims, e.n_docs, en.canonical_name"
        "   FROM e JOIN km.entities en USING (entity_id)"
        "  ORDER BY e.entity_id LIMIT :lim",
        {"lim": limit},
        timeout="120s",
    )


def fetch_entity_doc_pairs(
    engine, entity_ids: list[str], *, batch: int = 250
) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for i in range(0, len(entity_ids), batch):
        rows = _read(
            engine,
            "SELECT DISTINCT entity_id, doc_id FROM km.claims WHERE entity_id IN :ids",
            {"ids": entity_ids[i : i + batch]},
            expanding=("ids",),
        )
        for r in rows:
            out[str(r["entity_id"])].append(str(r["doc_id"]))
    return {k: sorted(v) for k, v in out.items()}


def fetch_entity_chunks(engine, entity_id: str, doc_ids: list[str]) -> dict[str, list[str]]:
    """``doc_id -> [chunk_id]`` for the chunks that actually carry a claim of this entity."""
    rows = _read(
        engine,
        "SELECT DISTINCT doc_id, chunk_id FROM km.claims"
        " WHERE entity_id = :eid AND doc_id IN :docs AND chunk_id IS NOT NULL",
        {"eid": entity_id, "docs": doc_ids},
        expanding=("docs",),
    )
    out: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        out[str(r["doc_id"])].append(str(r["chunk_id"]))
    return {k: sorted(v) for k, v in out.items()}


def substrate_fingerprint(engine) -> dict[str, Any]:
    rows = _read(
        engine,
        "SELECT (SELECT max(id) FROM km.audit_log) AS max_audit_id,"
        "       (SELECT count(*) FROM km.documents) AS documents,"
        "       (SELECT count(*) FROM km.documents WHERE"
        f"           {DOC_STATUS_PREDICATE}) AS documents_eligible",
        {},
    )
    return dict(rows[0]) if rows else {}


# ---------------------------------------------------------------------------
# the draw itself (pure once the reads above are done)
# ---------------------------------------------------------------------------


def _rng(seed: int, *parts: str) -> random.Random:
    return random.Random("|".join([str(seed), *parts]))


def load_manifest(path: Path) -> dict[str, dict[str, Any]]:
    """sha256 → manifest entry. RAISES rather than degrading to ``{}`` (the membership rule)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = data.get("files") or data.get("documents") or data.get("entries") or []
    index = {e["sha256"]: e for e in entries if isinstance(e, dict) and e.get("sha256")}
    if not index:
        raise ValueError(f"corpus manifest carries no sha256-keyed entries: {path}")
    return index


@dataclass
class _LangPool:
    """Round-robin seed supply for one language and one chunk kind, under the global doc cap."""

    docs: list[dict[str, Any]]
    chunks: dict[str, list[dict[str, Any]]]
    cursor: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    queue: deque[str] = field(default_factory=deque)
    by_id: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.queue = deque(str(d["doc_id"]) for d in self.docs)
        self.by_id = {str(d["doc_id"]): d for d in self.docs}

    def capacity(self, *, taken: dict[str, int], doc_cap: int) -> int:
        """Seeds this pool can still yield under the GLOBAL doc cap — the quota denominator."""
        total = 0
        for doc_id, chunks in self.chunks.items():
            if doc_id not in self.by_id:
                continue
            left_in_doc = max(0, doc_cap - taken.get(doc_id, 0))
            total += min(left_in_doc, max(0, len(chunks) - self.cursor.get(doc_id, 0)))
        return total

    def take(
        self, *, taken: dict[str, int], doc_cap: int, blocked: frozenset[str] = frozenset()
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Next ``(document, chunk)``, or None when the pool is exhausted."""
        skipped: list[str] = []
        try:
            while self.queue:
                doc_id = self.queue.popleft()
                if taken[doc_id] >= doc_cap:
                    continue  # the document is spent; it never returns to the queue
                if doc_id in blocked:
                    skipped.append(doc_id)
                    continue
                candidates = self.chunks.get(doc_id, [])
                while self.cursor[doc_id] < len(candidates):
                    chunk = candidates[self.cursor[doc_id]]
                    self.cursor[doc_id] += 1
                    if self.cursor[doc_id] < len(candidates):
                        self.queue.append(doc_id)  # more chunks left; back of the rotation
                    return self.by_id[doc_id], chunk
            return None
        finally:
            self.queue.extendleft(reversed(skipped))


def filter_furniture(
    index: dict[str, list[dict[str, Any]]],
    counts: dict[str, int],
    *,
    source_type_counts: dict[str, int] | None = None,
    docs: list[dict[str, Any]] | None = None,
    manifest: dict[str, dict[str, Any]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Drop furniture chunks from a chunk index, counting them by reason.

    Applied to the INDEX, not to the pools, so the multi-doc entity join sees the same universe:
    the PREREG's evidence is precisely that BOTH chunks of two multi-doc seeds were furniture (a
    shared-entity join lands on navboxes and citation lists because boilerplate repeats entity
    names), and a pool-only filter would have left that path untouched.
    """
    source_type_by_doc: dict[str, str] = {}
    if docs and manifest:
        for doc in docs:
            entry = manifest.get(doc["sha256"]) or {}
            source_type_by_doc[str(doc["doc_id"])] = str(entry.get("source_type") or "unknown")
    out: dict[str, list[dict[str, Any]]] = {}
    for doc_id, chunks in index.items():
        kept = []
        for chunk in chunks:
            reason = furniture_reason(chunk.get("section_path"), chunk.get("head"))
            if reason is not None:
                counts[reason] += 1
                if source_type_counts is not None:
                    # the filter's STRATUM footprint: a rule that eats `standard` / `techdoc`
                    # chunks is eating body text, not furniture (review MAJOR 1).
                    source_type_counts[source_type_by_doc.get(doc_id, "unknown")] += 1
                continue
            kept.append(chunk)
        out[doc_id] = kept
    return out


def filter_visual_meta_summaries(
    index: dict[str, list[dict[str, Any]]], counts: dict[str, int]
) -> dict[str, list[dict[str, Any]]]:
    """Drop visual chunks whose transcription is a META-SUMMARY of a text page (E10 finding 15)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for doc_id, chunks in index.items():
        kept = []
        for chunk in chunks:
            reason = visual_meta_summary_reason(chunk.get("head"))
            if reason is not None:
                counts[reason] += 1
                continue
            kept.append(chunk)
        out[doc_id] = kept
    return out


def build_pools(
    docs: list[dict[str, Any]],
    index: dict[str, list[dict[str, Any]]],
    *,
    seed: int,
    visual: bool,
    refusals: dict[str, int],
) -> dict[str, _LangPool]:
    """One seeded pool per language. Documents by ``sha256`` then a seeded shuffle; chunks by
    ``(seq, chunk_id)`` then a seeded shuffle keyed on the document's CONTENT address."""
    kind = "visual" if visual else "text"
    by_language: dict[str, list[dict[str, Any]]] = defaultdict(list)
    chunks: dict[str, list[dict[str, Any]]] = {}
    for doc in sorted(docs, key=lambda d: d["sha256"]):
        doc_id = str(doc["doc_id"])
        candidates = sorted(index.get(doc_id, []), key=lambda c: (c["seq"], str(c["chunk_id"])))
        if not visual:
            kept = []
            for chunk in candidates:
                if chunk.get("language") != doc.get("language"):
                    refusals["language_mismatch"] += 1
                    continue
                kept.append(chunk)
            candidates = kept
        if not candidates:
            continue
        _rng(seed, kind, doc["sha256"]).shuffle(candidates)
        chunks[doc_id] = candidates
        by_language[str(doc["language"])].append(doc)
    pools: dict[str, _LangPool] = {}
    for language, language_docs in by_language.items():
        ordered = list(language_docs)  # already sha256-sorted
        _rng(seed, kind, "docs", language).shuffle(ordered)
        pools[language] = _LangPool(docs=ordered, chunks=chunks)
    return pools


def _chunk_record(
    doc: dict[str, Any],
    chunk: dict[str, Any],
    manifest_entry: dict[str, Any],
    text_body: str,
) -> dict[str, Any]:
    record = {
        "chunk_id": str(chunk["chunk_id"]),
        "doc_id": str(doc["doc_id"]),
        "doc_sha256": doc["sha256"],
        # PINNED (OI-341 §2.1.1): the gold `doc` string is the manifest PATH — never a sha,
        # never a filename. That identity is what §G.10 got wrong.
        "doc": manifest_entry["path"],
        "doc_language": doc.get("language"),
        "source_type": manifest_entry.get("source_type"),
        "kind": chunk.get("kind"),
        "seq": chunk.get("seq"),
        "section_path": chunk.get("section_path"),
        "chunk_language": chunk.get("language"),
        "char_start": chunk.get("char_start"),
        "char_end": chunk.get("char_end"),
        "text": text_body,
    }
    if chunk.get("kind") == "visual":
        # The visual identity (plan §2.1): a visual chunk's text is the VLM transcription, which
        # does not occur in canon — the item keys on the chunk and sha256(chunks.text).
        record["chunk_text_sha256"] = hashlib.sha256(text_body.encode("utf-8")).hexdigest()
    return record


# ---------------------------------------------------------------------------
# the authoring-budget gate for --full (plan §2.3, r1 T-4)
# ---------------------------------------------------------------------------

_SECTION_10 = re.compile(r"^(#{1,6})\s*10[.)\s]", re.MULTILINE)
#: A DATED ISO stamp, never a bare token: the old class-only pattern accepted "T" out of
#: ``**registered_utc**: TBD`` and only failed later, inside ``fromisoformat`` (review MAJOR 2).
_REGISTERED = re.compile(r"registered_utc[^\n:=]{0,4}[:=]\s*`?(\d{4}-\d{2}-\d{2}T[0-9:.+\-]+Z?)")


def budget_section(prereg_text: str) -> str | None:
    """The PREREG's §10 body, ending only at a heading of the SAME OR HIGHER level (F-9).

    Ending at ANY heading let a ``### 10.1`` sub-heading truncate the section, so a ``TBD`` below
    it passed the gate.
    """
    match = _SECTION_10.search(prereg_text)
    if match is None:
        return None
    level = len(match.group(1))
    lines = prereg_text[match.start() :].splitlines()
    body = [lines[0]]
    for line in lines[1:]:
        heading = re.match(r"^(#{1,6})\s", line)
        if heading and len(heading.group(1)) <= level:
            break
        body.append(line)
    return "\n".join(body)


_TBD = re.compile(r"\b(?:tbd|to be determined)\b", re.IGNORECASE)


def unfilled_fields(section: str) -> list[str]:
    """The §10 FIELD VALUES still reading TBD — never its prose.

    The section's own text says "Until every field below is non-`TBD`, `draw.py --full` REFUSES",
    so a plain substring check refuses a fully registered budget because of the sentence that
    describes the refusal (measured: the registered PREREG failed its own gate). Only table VALUE
    cells and ``key: value`` lines are read.
    """
    unfilled: list[str] = []
    for line in section.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue  # a heading is never a field
        # strip list / quote / emphasis markers rather than SKIPPING the line: "- wall time: TBD",
        # "> wall time: TBD" and "**wall time**: TBD" are fields, and skipping them was the only
        # reader of PREREG rule 7 going blind (review MAJOR 2).
        stripped = re.sub(r"^[-*>\s]+", "", stripped)
        if stripped.startswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if len(cells) < 2 or set("".join(cells)) <= set("-: "):
                continue  # a header rule row
            for cell in cells[1:]:
                if _TBD.search(cell):
                    unfilled.append(f"{cells[0]!r} = {cell!r}")
        elif ":" in stripped:
            key, _, value = stripped.partition(":")
            key = key.strip().strip("*_`")
            if _TBD.search(value):
                unfilled.append(f"{key!r} = {value.strip()!r}")
    return unfilled


def budget_refusal(prereg_path: Path, pilot_created: str | None) -> str | None:
    """``None`` when ``--full`` may proceed, else the reason it is refused (exit 4).

    The gate is mechanical on purpose: §10 must exist, carry no ``TBD``, and carry a
    ``registered_utc:`` that POST-DATES the pilot pack's ``created`` — i.e. the volume/cost was
    re-pre-registered ON the pilot's measurement, not before it.
    """
    try:
        body = prereg_path.read_text(encoding="utf-8")
    except OSError as exc:
        return f"authoring budget unreadable ({prereg_path}): {exc}"
    section = budget_section(body)
    if section is None:
        return f"{prereg_path}: no §10 (the authoring budget) — nothing is registered"
    unfilled = unfilled_fields(section)
    if unfilled:
        return (
            f"{prereg_path}: §10 still carries unfilled fields — the budget is not registered: "
            + "; ".join(unfilled[:5])
        )
    found = _REGISTERED.search(section)
    if found is None:
        return f"{prereg_path}: §10 carries no registered_utc:"
    stamp = found.group(1).rstrip(".")
    try:
        registered = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return f"{prereg_path}: §10 registered_utc {stamp!r} is not an ISO timestamp"
    if registered.tzinfo is None:
        registered = registered.replace(tzinfo=UTC)
    if not pilot_created:
        return (
            "the pilot pack manifest carries no 'created' date — the full draw may not run "
            "before the pilot it is re-pre-registered on"
        )
    try:
        created = datetime.fromisoformat(pilot_created.replace("Z", "+00:00"))
    except ValueError:
        return f"the pilot pack's created {pilot_created!r} is not an ISO date"
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    if registered <= created:
        return (
            f"§10 registered_utc {registered.isoformat()} does not post-date the pilot pack's "
            f"created {created.isoformat()} — the budget was not registered ON the pilot's "
            f"measurement"
        )
    return None


_SEED_ID_NUMBER = re.compile(r"^surge-seed-(\d+)$")


def seed_id_offset(pilot_seeds: list[dict[str, Any]]) -> int:
    """The highest ``surge-seed-NNNN`` number already minted, so ``--full`` starts after it.

    An id this reader cannot parse is IGNORED rather than guessed at: the offset only has to be a
    lower bound that no pilot id reaches, and every id the draw mints matches this shape.
    """
    numbers = [
        int(match.group(1))
        for record in pilot_seeds
        if (match := _SEED_ID_NUMBER.match(str(record.get("seed_id", ""))))
    ]
    return max(numbers, default=0)


def _pilot_created(pack_manifest: Path) -> str | None:
    try:
        return json.loads(pack_manifest.read_text(encoding="utf-8")).get("created")
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def zh_tranche_supply(
    entity_rows: list[dict[str, Any]] | None,
    entity_docs: dict[str, list[str]],
    docs_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """The zh tranche's MULTI-DOC supply, derived from the entity universe the draw actually walked.

    Not a new database read: ``entity_rows`` / ``entity_docs`` are already in memory from phase 1,
    and they are exactly the population the pairing walks — so a SHORT ``both`` or
    ``same_language:multi_doc`` cell is read against the supply that cell was drawn from, rather
    than against a corpus-wide figure taken somewhere else (r1 point 4). Documents outside the
    draw's eligible set are ignored, which is the same filter ``_draw_multi_doc`` applies.
    """
    if entity_rows is None:
        return {"computed": False, "reason": "no multi-doc cell in this table"}
    zh_and_en = 0
    two_plus_zh = 0
    touching_zh = 0
    for row in entity_rows:
        docs = [d for d in entity_docs.get(str(row["entity_id"]), []) if d in docs_by_id]
        zh = sum(1 for d in docs if str(docs_by_id[d].get("language")) == "zh")
        en = sum(1 for d in docs if str(docs_by_id[d].get("language")) == "en")
        if zh:
            touching_zh += 1
        if zh and en:
            zh_and_en += 1
        if zh >= 2:
            two_plus_zh += 1
    return {
        "computed": True,
        "population": (
            "the multi-doc entity universe this draw read (entity_limit), restricted to documents "
            "eligible for the draw — the population _draw_multi_doc itself walks"
        ),
        "multi_doc_entities_read": len(entity_rows),
        "entities_touching_a_zh_document": touching_zh,
        "entities_with_a_zh_AND_an_en_document": zh_and_en,
        "entities_spanning_2_or_more_zh_documents": two_plus_zh,
        "reads": {
            "zh:answerable:both:multi_doc": "entities_with_a_zh_AND_an_en_document",
            "zh:answerable:same_language:multi_doc": "entities_spanning_2_or_more_zh_documents",
        },
    }


def _census(
    docs: list[dict[str, Any]],
    manifest: dict[str, dict[str, Any]],
    text_index: dict[str, list[dict[str, Any]]],
    visual_index: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    cells: dict[tuple[str | None, str | None], dict[str, Any]] = {}
    excluded: dict[str, dict[str, int]] = {
        "no_manifest_row": defaultdict(int),
        "language_not_first_class": defaultdict(int),
    }
    for doc in docs:
        doc_id = str(doc["doc_id"])
        entry = manifest.get(doc["sha256"])
        language = doc.get("language")
        if entry is None:
            excluded["no_manifest_row"][str(language)] += 1
        if language not in SURGE_LANGUAGES:
            excluded["language_not_first_class"][str(language)] += 1
        key = (entry.get("source_type") if entry else None, language)
        cell = cells.setdefault(
            key,
            {
                "source_type": key[0],
                "language": key[1],
                "documents": 0,
                "eligible_for_the_draw": 0,
                "text_seed_chunks": 0,
                "visual_seed_chunks": 0,
            },
        )
        cell["documents"] += 1
        if entry is not None and language in SURGE_LANGUAGES:
            cell["eligible_for_the_draw"] += 1
            cell["text_seed_chunks"] += len(text_index.get(doc_id, []))
            cell["visual_seed_chunks"] += len(visual_index.get(doc_id, []))
    return {
        "documents_by_status_predicate": len(docs),
        "status_predicate": DOC_STATUS_PREDICATE,
        "text_seed_predicate": TEXT_SEED_PREDICATE,
        "visual_seed_predicate": VISUAL_SEED_PREDICATE,
        "language_source": "km.documents.language (DETECTED); source_type from the manifest",
        "excluded_documents": {k: dict(v) for k, v in excluded.items()},
        # ⚠ NOT "cells": the census payload's `cells` is the DRAW's per-cell table, and a second
        # key of that name silently replaced it (found while verifying the F-1 fold).
        "corpus_cells": sorted(
            cells.values(),
            key=lambda c: (-c["documents"], str(c["source_type"]), str(c["language"])),
        ),
    }


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0911, PLR0912, PLR0915
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--pilot", action="store_true", help="draw the 30-item pilot column")
    mode.add_argument("--full", action="store_true", help="draw the full set (needs --budget)")
    mode.add_argument(
        "--zh-tranche",
        action="store_true",
        help=(
            "draw the 50-item ZH TRANCHE (W8-4 row 4d) into a SEPARATE pack. It is not a slice of "
            "the pinned pack, so it needs NEITHER --budget (PREREG-w8-surge §10 registers the "
            "en/ru/de/es authoring volume; the tranche's own budget is PREREG-w8-surge-zh §10) NOR "
            "--pilot-seeds (it draws no remainder)"
        ),
    )
    ap.add_argument("--seed", type=int, default=83, help="83 = the surge draw (84 = lane F)")
    ap.add_argument("--doc-cap", type=int, default=DEFAULT_DOC_CAP)
    ap.add_argument("--manifest", type=Path, default=Path("eval/real/corpus/manifest.json"))
    ap.add_argument("--out-dir", type=Path, default=Path("eval/real/gold/surge/draw"))
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    ap.add_argument("--census", action="store_true", help="also write census.json and stop")
    ap.add_argument("--budget", type=Path, help="PREREG whose §10 registers the authoring budget")
    ap.add_argument(
        "--pack-manifest",
        type=Path,
        default=Path("eval/real/gold/surge/manifest.json"),
        help="the PILOT pack manifest whose `created` the budget must post-date",
    )
    ap.add_argument(
        "--pilot-seeds",
        type=Path,
        help="the pilot draw's seeds.jsonl — REQUIRED by --full, which draws the REMAINDER",
    )
    ap.add_argument(
        "--entity-limit",
        type=int,
        default=None,
        help=(
            f"multi-doc entity candidates read (bounded aggregate; recorded in the census). "
            f"Default {FULL_ENTITY_LIMIT} for --full, {DEFAULT_ENTITY_LIMIT} for --pilot (the "
            f"frozen pilot's multi-doc draw depends on the universe)"
        ),
    )
    args = ap.parse_args(argv)
    if args.entity_limit is None:
        if args.zh_tranche:
            args.entity_limit = ZH_ENTITY_LIMIT
        else:
            args.entity_limit = FULL_ENTITY_LIMIT if args.full else DEFAULT_ENTITY_LIMIT

    # The three RE-SHAPES (per-kind over-draw, the furniture / visual-meta filters, the proportional
    # round-robin text allocation) were gated on ``--full`` for ONE reason: applying them to
    # ``--pilot`` would re-draw the FROZEN pilot pack. The zh tranche is a NEW pack, so it takes the
    # re-shaped behaviour — the improvements, not the frozen-pack compatibility path — and
    # ``--pilot`` keeps its legacy path byte for byte (pinned by test).
    reshaped = bool(args.full or args.zh_tranche)

    if args.full:
        if args.budget is None:
            print(
                "--full needs --budget <PREREG path>: the authoring volume is re-pre-registered "
                "on the pilot's measurement before any further authoring (plan §2.3)",
                file=sys.stderr,
            )
            return 4
        refusal = budget_refusal(args.budget, _pilot_created(args.pack_manifest))
        if refusal is not None:
            print(f"--full REFUSED: {refusal}", file=sys.stderr)
            return 4
        if args.pilot_seeds is None:
            print(
                "--full needs --pilot-seeds <pilot seeds.jsonl>: it draws the REMAINDER "
                "(plan §2.3), and without the pilot's seeds it would re-draw and re-author the "
                "pilot's own 30 items under the same seed",
                file=sys.stderr,
            )
            return 4

    # --full draws the REMAINDER (F-3): the table is FULL minus PILOT cell by cell, the pilot's
    # documents are pre-charged against the doc cap, and its chunks are skipped outright.
    pilot_seed_records: list[dict[str, Any]] = []
    if args.full:
        try:
            pilot_seed_records = [
                json.loads(line)
                for line in Path(args.pilot_seeds).read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        except (OSError, ValueError) as exc:
            print(f"pilot seeds unavailable: {exc}", file=sys.stderr)
            return 3
    if args.zh_tranche:
        table = ZH_TRANCHE_CELLS
    elif args.full:
        table = subtract_cells(FULL_CELLS, PILOT_CELLS)
    else:
        table = PILOT_CELLS
    try:
        check_cells(table)
    except CellTableError as exc:
        print(f"cell table refused: {exc}", file=sys.stderr)
        return 4

    if not args.dsn:
        print("no DSN (set KM_DATABASE_URL or pass --dsn)", file=sys.stderr)
        return 3
    try:
        manifest = load_manifest(args.manifest)
    except (OSError, ValueError) as exc:
        print(f"manifest unavailable: {exc}", file=sys.stderr)
        return 3
    manifest_sha = hashlib.sha256(Path(args.manifest).read_bytes()).hexdigest()

    engine = _engine(args.dsn)
    fingerprint = substrate_fingerprint(engine)
    docs = fetch_documents(engine)
    doc_ids = [str(d["doc_id"]) for d in docs]
    text_index = fetch_chunk_index(engine, doc_ids, visual=False)
    visual_index = fetch_chunk_index(engine, doc_ids, visual=True)

    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    census = _census(docs, manifest, text_index, visual_index)

    eligible = [d for d in docs if d["sha256"] in manifest and d.get("language") in SURGE_LANGUAGES]
    doc_counts: dict[str, int] = defaultdict(int)
    for d in eligible:
        doc_counts[str(d["language"])] += 1

    refusals: dict[str, int] = defaultdict(int)
    refusals["no_manifest_row"] = sum(census["excluded_documents"]["no_manifest_row"].values())
    skip_chunk_ids = frozenset(
        str(c["chunk_id"]) for r in pilot_seed_records for c in r.get("chunks", [])
    )
    # BOTH re-shapes are --full ONLY: the pilot pack is FROZEN and `--pilot --seed 83` must keep
    # reproducing eval/silver/surge-pilot/draw/seeds.jsonl byte for byte (pinned by test).
    furniture_counts: dict[str, int] = defaultdict(int)
    furniture_by_source: dict[str, int] = defaultdict(int)
    visual_meta_counts: dict[str, int] = defaultdict(int)
    if reshaped:
        text_index = filter_furniture(
            text_index,
            furniture_counts,
            source_type_counts=furniture_by_source,
            docs=eligible,
            manifest=manifest,
        )
        visual_index = filter_visual_meta_summaries(visual_index, visual_meta_counts)
    text_pools = build_pools(eligible, text_index, seed=args.seed, visual=False, refusals=refusals)
    visual_pools = build_pools(
        eligible, visual_index, seed=args.seed, visual=True, refusals=refusals
    )

    taken_from_pilot: dict[str, int] = defaultdict(int)
    for record in pilot_seed_records:
        for chunk in record.get("chunks", []):
            taken_from_pilot[str(chunk["doc_id"])] += 1

    slots = allocate_slots(table, doc_counts=dict(doc_counts))
    by_cell: dict[str, list[Slot]] = defaultdict(list)
    for slot in slots:
        by_cell[slot.cell_key].append(slot)

    taken: dict[str, int] = defaultdict(int, taken_from_pilot)
    seeds: list[dict[str, Any]] = []
    per_cell: list[dict[str, Any]] = []
    entity_rows: list[dict[str, Any]] | None = None
    entity_docs: dict[str, list[str]] = {}

    # ── allocation order ────────────────────────────────────────────────────────────────
    # (1) `multi_doc` cells first: they are ENTITY-bound, not cap-bound, and run short anyway.
    # (2) `visual` cells next: a separate pool, no contention with the text cells.
    # (3) every TEXT-pool cell (single_doc + topic_adjacent) together, PROPORTIONALLY quoted
    #     against its evidence language's remaining capacity and then drawn ROUND-ROBIN, so a
    #     supply-bound language spreads its shortfall instead of starving whatever sorts last.
    #     The old rule was a fixed kind priority, alphabetical inside a kind, which is why
    #     `ru:answerable:other_language:single_doc` (evidence = en documents) drew 0 of 63 while
    #     `en:…:single_doc` filled: alphabetical order, not scarcity (review MINOR 7).
    # (4) `off_topic` last: seedless slot records, no pool at all.
    _phase = {"multi_doc": 0, "visual": 1, "single_doc": 2, "topic_adjacent": 2, "off_topic": 3}
    cell_state: dict[str, dict[str, Any]] = {}
    for cell_key, cell_slots in by_cell.items():
        target = len(cell_slots)
        template = cell_slots[0]
        want = over_draw_for(target, template.seed_kind, per_kind=reshaped)
        cell_state[cell_key] = {
            "slots": cell_slots,
            "target": target,
            "want": want,
            # ⚠ EVERY seed is drawn from the pool ITS OWN SLOT names (F-1): a cell's slots do not
            # all share an evidence language (a de/es cell alternates en/ru). Over-drawn spares
            # reuse the slots cyclically.
            "ranked_slots": [cell_slots[(rank - 1) % target] for rank in range(1, want + 1)],
            "template": template,
            "drawn": [],
            "refusals": defaultdict(int),
            "phase": _phase.get(template.seed_kind, 3),
        }

    def _take_one(state: dict[str, Any], rank: int) -> bool:
        """Draw the seed for one rank of one cell from the pool ITS slot names."""
        slot = state["ranked_slots"][rank]
        pools = visual_pools if state["template"].seed_kind == "visual" else text_pools
        language = slot.evidence_languages[0] if slot.evidence_languages else "en"
        pool = pools.get(language)
        if pool is None:
            state["refusals"]["no_pool_for_evidence_language"] += 1
            return False
        while True:
            got = pool.take(taken=taken, doc_cap=args.doc_cap)
            if got is None:
                state["refusals"]["supply_exhausted"] += 1
                return False
            doc, chunk = got
            if str(chunk["chunk_id"]) in skip_chunk_ids:
                state["refusals"]["already_drawn_for_the_pilot"] += 1
                continue
            taken[str(doc["doc_id"])] += 1
            state["drawn"].append({"chunks": [(doc, chunk)], "slot": slot})
            return True

    # phase 1 — multi-doc
    for cell_key in sorted(k for k, st in cell_state.items() if st["phase"] == 0):
        state = cell_state[cell_key]
        if entity_rows is None:
            entity_rows = fetch_multi_doc_entities(engine, limit=args.entity_limit)
            entity_docs = fetch_entity_doc_pairs(engine, [str(r["entity_id"]) for r in entity_rows])
        drawn, cell_refusals = _draw_multi_doc(
            engine,
            cell_key,
            state["ranked_slots"],
            entity_rows=entity_rows,
            entity_docs=entity_docs,
            docs_by_id={str(d["doc_id"]): d for d in eligible},
            text_index=text_index,
            taken=taken,
            doc_cap=args.doc_cap,
            seed=args.seed,
            skip_chunk_ids=skip_chunk_ids,
        )
        state["drawn"] = drawn
        state["refusals"] = defaultdict(int, cell_refusals)

    # phase 2 — visual (own pool)
    for cell_key in sorted(k for k, st in cell_state.items() if st["phase"] == 1):
        state = cell_state[cell_key]
        for rank in range(state["want"]):
            _take_one(state, rank)

    # phase 3 — the text pools.
    #
    # ⚠ Like the other two re-shapes, the PROPORTIONAL + ROUND-ROBIN allocation is --full ONLY:
    # it changes the ORDER documents are consumed in, so applying it to `--pilot` would re-draw
    # the FROZEN pilot pack (measured: a different seeds.jsonl sha). `--pilot` keeps the legacy
    # order — single_doc cells alphabetically, then topic_adjacent — each taking its whole want.
    text_cells = sorted(k for k, st in cell_state.items() if st["phase"] == 2)
    if not reshaped:
        legacy = sorted(
            text_cells,
            key=lambda k: (0 if cell_state[k]["template"].seed_kind == "single_doc" else 1, k),
        )
        for cell_key in legacy:
            state = cell_state[cell_key]
            state["quota"] = state["want"]
            state["cell_ratio"] = None
            for rank in range(state["want"]):
                _take_one(state, rank)
        text_cells = []
    demand: dict[str, int] = defaultdict(int)
    for cell_key in text_cells:
        for slot in cell_state[cell_key]["ranked_slots"]:
            demand[slot.evidence_languages[0] if slot.evidence_languages else "en"] += 1
    supply = {
        language: pool.capacity(taken=taken, doc_cap=args.doc_cap)
        for language, pool in text_pools.items()
    }
    ratio = {
        language: (
            1.0 if demand[language] == 0 else min(1.0, supply.get(language, 0) / demand[language])
        )
        for language in demand
    }
    for cell_key in text_cells:
        state = cell_state[cell_key]
        languages = {
            slot.evidence_languages[0] if slot.evidence_languages else "en"
            for slot in state["ranked_slots"]
        }
        cell_ratio = min((ratio.get(language, 1.0) for language in languages), default=1.0)
        # every cell keeps at least one seed while any supply remains: a zero stratum silently
        # removes a reading from the surge (the unanswerable one, in the measured case)
        state["quota"] = max(1, math.floor(state["want"] * cell_ratio)) if state["want"] else 0
        state["cell_ratio"] = round(cell_ratio, 4)
    progressed = True
    rank_cursor: dict[str, int] = defaultdict(int)
    while progressed:
        progressed = False
        for cell_key in text_cells:
            state = cell_state[cell_key]
            if len(state["drawn"]) >= state["quota"] or rank_cursor[cell_key] >= state["want"]:
                continue
            rank = rank_cursor[cell_key]
            rank_cursor[cell_key] += 1
            if _take_one(state, rank):
                progressed = True
    # a second sweep spends whatever the quotas left unclaimed (a cell that refused its way out of
    # its quota must not fence off capacity another cell can use)
    progressed = True
    while progressed:
        progressed = False
        for cell_key in text_cells:
            state = cell_state[cell_key]
            if len(state["drawn"]) >= state["want"] or rank_cursor[cell_key] >= state["want"]:
                continue
            rank = rank_cursor[cell_key]
            rank_cursor[cell_key] += 1
            if _take_one(state, rank):
                progressed = True

    # phase 4 — off-topic slot records (no seed exists; plan §2.3)
    for cell_key in sorted(k for k, st in cell_state.items() if st["phase"] == 3):
        state = cell_state[cell_key]
        state["drawn"] = [{"chunks": [], "domain_index": rank} for rank in range(state["want"])]

    # Emission order is INDEPENDENT of draw order and is pinned to the legacy one (multi_doc,
    # visual, single_doc, then the rest, alphabetical inside each): it decides seed_id assignment,
    # and the frozen pilot's ids must not move.
    _emit_priority = {"multi_doc": 0, "visual": 1, "single_doc": 2}
    for cell_key in sorted(
        cell_state,
        key=lambda k: (_emit_priority.get(cell_state[k]["template"].seed_kind, 3), k),
    ):
        state = cell_state[cell_key]
        drawn = state["drawn"]
        cell_refusals = state["refusals"]
        target = state["target"]
        want = state["want"]
        template = state["template"]
        ranked_slots = state["ranked_slots"]
        scanned = cell_refusals.pop("_entity_candidates_scanned", None)
        per_cell.append(
            {
                "cell": cell_key,
                "target_items": target,
                "seeds_wanted": want,
                "over_draw_factor": (
                    OVER_DRAW_FACTORS.get(template.seed_kind, DEFAULT_OVER_DRAW_FACTOR)
                    if reshaped
                    else DEFAULT_OVER_DRAW_FACTOR
                ),
                "quota": state.get("quota"),
                "supply_ratio": state.get("cell_ratio"),
                "seeds_drawn": len(drawn),
                "short_of_target": max(0, target - len(drawn)),
                "evidence_languages_by_rank": [
                    list(slot.evidence_languages) for slot in ranked_slots
                ],
                "seed_kind": template.seed_kind,
                "refusals": dict(cell_refusals),
                "entity_candidates_scanned": scanned,
            }
        )
        for rank, record in enumerate(drawn, start=1):
            # the slot the seed was DRAWN for (never a positional guess)
            slot = record.get("slot") or ranked_slots[rank - 1]
            seeds.append(
                {
                    "_cell_key": cell_key,
                    "_slot": slot,
                    "_rank": rank,
                    "_over_draw": rank > target,
                    "_pairs": record.get("chunks", []),
                    "_domain_index": record.get("domain_index"),
                    "_entity": record.get("entity"),
                }
            )
        for key, n in cell_refusals.items():
            if not key.startswith("_"):
                refusals[key] += n

    # ---- second pass: the text of the chunks actually drawn, then the JSONL --------------
    wanted_chunk_ids = [str(chunk["chunk_id"]) for s in seeds for (_doc, chunk) in s["_pairs"]]
    markers = assert_no_markers(engine, wanted_chunk_ids)
    if markers:
        print(f"ASSERTION FAILED: {markers} graphic_dropped row(s) in the draw", file=sys.stderr)
        return 2
    bodies = fetch_chunk_text(engine, wanted_chunk_ids)

    records: list[dict[str, Any]] = []
    # N-1: the remainder draw must not re-mint the pilot's seed ids — the pilot pack's items
    # already carry them in `seed_ids`, and a collision would join a full-set seed to a pilot item.
    # The pilot seeds file is a REQUIRED input to --full, so the offset is exact.
    index = seed_id_offset(pilot_seed_records)
    for s in seeds:
        slot: Slot = s["_slot"]
        chunk_records = []
        empty = False
        for doc, chunk in s["_pairs"]:
            body = bodies.get(str(chunk["chunk_id"]), "")
            if not body.strip():
                empty = True
            if "[[GRAPHIC-DROPPED" in body:
                empty = True
            chunk_records.append(_chunk_record(doc, chunk, manifest[doc["sha256"]], body))
        if empty:
            refusals["empty_text"] += 1
            continue
        index += 1
        record: dict[str, Any] = {
            "seed_id": f"surge-seed-{index:04d}",
            # the slot label carries the RANK, so an over-drawn spare is not confusable
            # with the item it stands in for
            "item_slot": f"{s['_cell_key']}:{s['_rank']:03d}",
            "cell": {
                "key": s["_cell_key"],
                "language": slot.language,
                "answerable": slot.answerable,
                "evidence_strata": slot.evidence_strata,
                "unanswerable_kind": slot.unanswerable_kind,
                "multi_doc": slot.multi_doc,
                "visual": slot.visual,
                "seed_kind": slot.seed_kind,
                "evidence_languages": list(slot.evidence_languages),
            },
            "over_draw": s["_over_draw"],
            "rank": s["_rank"],
            "chunks": chunk_records,
        }
        if s.get("_entity"):
            record["entity"] = s["_entity"]
        if s.get("_domain_index") is not None:
            record["domain_index"] = s["_domain_index"]
        if len(chunk_records) == 1:
            # convenience mirrors for the single-chunk lanes; `chunks` stays authoritative
            record.update(
                {
                    k: chunk_records[0][k]
                    for k in (
                        "chunk_id",
                        "doc_id",
                        "doc_sha256",
                        "doc",
                        "doc_language",
                        "source_type",
                        "kind",
                        "char_start",
                        "char_end",
                        "text",
                    )
                }
            )
            if "chunk_text_sha256" in chunk_records[0]:
                record["chunk_text_sha256"] = chunk_records[0]["chunk_text_sha256"]
        records.append(record)

    (out / "seeds.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8"
    )
    census_payload = {
        "tool": "eval/tools/surge/draw.py",
        "generated_utc": datetime.now(UTC).isoformat(),
        "mode": "zh-tranche" if args.zh_tranche else ("full" if args.full else "pilot"),
        "cell_table": (
            "ZH_TRANCHE_CELLS"
            if args.zh_tranche
            else ("FULL_CELLS - PILOT_CELLS" if args.full else "PILOT_CELLS")
        ),
        "reshapes_applied": reshaped,
        "seed": args.seed,
        "doc_cap": args.doc_cap,
        "doc_cap_scope": "SEEDS, globally across the draw (stricter than OI-341's per-pair cap)",
        "corpus_manifest": str(args.manifest),
        "corpus_manifest_sha256": manifest_sha,
        "other_language_rule": OTHER_LANGUAGE_RULE,
        "topic_adjacent_rule": TOPIC_ADJACENT_RULE,
        "multi_doc_other_language_pairing": (
            "an other_language MULTI-doc slot pairs two documents of the SAME other language"
        ),
        "entity_universe": (
            f"the {args.entity_limit} lowest entity_ids with claims in >= 2 documents — a bounded, "
            f"arbitrary subset of the entity universe, not a sample of it; the candidates scanned "
            f"per multi-doc cell are recorded beside each cell"
            + (
                " (the zh tranche sets the limit ABOVE the measured universe, so it is the whole "
                "multi-doc entity set rather than a subset — see ZH_ENTITY_LIMIT)"
                if args.zh_tranche
                else ""
            )
        ),
        "pilot_seeds_excluded": {
            "seeds": len(pilot_seed_records),
            "seed_id_offset": seed_id_offset(pilot_seed_records),
            "chunk_ids": len(skip_chunk_ids),
            "documents_pre_charged_against_the_doc_cap": len(taken_from_pilot),
            "source": str(args.pilot_seeds) if args.pilot_seeds else None,
        },
        "over_draw_rule": (
            "ceil(factor * n), floor n + 1, per cell; factor 1.5 everywhere for --pilot (the "
            "pilot pack is frozen), and for the re-shaped modes (--full, --zh-tranche) the "
            "PREREG §10 re-shape: 2.0 for multi_doc and visual cells (measured pilot refusals "
            "37.5 % / 25 %), 1.5 elsewhere"
        ),
        "over_draw_factors_applied": (
            {
                **{
                    k: DEFAULT_OVER_DRAW_FACTOR
                    for k in ("single_doc", "topic_adjacent", "off_topic")
                },
                **OVER_DRAW_FACTORS,
            }
            if reshaped
            else {"all": DEFAULT_OVER_DRAW_FACTOR}
        ),
        "furniture_filter": {
            "applied": bool(reshaped),
            "scope": (
                "text seeds (single_doc, multi_doc and topic_adjacent draw from the same text "
                "pool); the RE-SHAPED modes (--full, --zh-tranche) only, so the frozen pilot "
                "draw is unchanged"
            ),
            "sections": sorted(FURNITURE_SECTIONS),
            "text_markers": [label for _pattern, label in FURNITURE_TEXT_MARKERS],
            "chunks_excluded": sum(furniture_counts.values()),
            "by_reason": dict(sorted(furniture_counts.items())),
            "by_source_type": dict(sorted(furniture_by_source.items())),
            "numeric_markers_require_a_citation_shape": True,
        },
        "visual_meta_summary_filter": {
            "applied": bool(reshaped),
            "rule": (
                "a `visual` chunk whose VLM transcription opens as a META-SUMMARY of a text page "
                "is not a figure (E10 finding 15); a real figure or seal is kept"
            ),
            "markers": [label for _pattern, label in VISUAL_META_SUMMARY_MARKERS],
            "chunks_excluded": sum(visual_meta_counts.values()),
            "by_reason": dict(sorted(visual_meta_counts.items())),
        },
        "entity_limit": args.entity_limit,
        "substrate_fingerprint": fingerprint,
        "documents_eligible_for_the_draw": len(eligible),
        "documents_by_language": dict(sorted(doc_counts.items())),
        "refusals": dict(refusals),
        "cells": per_cell,
        "seeds_written": len(records),
        "seeds_wanted": sum(row["seeds_wanted"] for row in per_cell),
        "items_targeted": sum(row["target_items"] for row in per_cell),
        # TWO different shortfalls, and only the first is an owner decision (review MINOR 3):
        # short of TARGET = items that cannot exist even at a 0 % authoring refusal rate; short of
        # OVER-DRAW = the cell can still fill but has lost its refusal margin.
        "cells_short_of_target": [
            {
                "cell": row["cell"],
                "drawn": row["seeds_drawn"],
                "target": row["target_items"],
                "wanted": row["seeds_wanted"],
            }
            for row in per_cell
            if row["seeds_drawn"] < row["target_items"]
        ],
        "items_unfillable_at_zero_refusal": sum(row["short_of_target"] for row in per_cell),
        "cells_short_of_overdraw": [
            {"cell": row["cell"], "drawn": row["seeds_drawn"], "wanted": row["seeds_wanted"]}
            for row in per_cell
            if row["target_items"] <= row["seeds_drawn"] < row["seeds_wanted"]
        ],
        "zh_tranche_supply": (
            zh_tranche_supply(entity_rows, entity_docs, {str(d["doc_id"]): d for d in eligible})
            if args.zh_tranche
            else None
        ),
        "allocation_order": (
            "1 multi_doc (entity-bound) → 2 visual (own pool) → 3 every text-pool cell together, "
            "PROPORTIONALLY quoted against its evidence language's remaining capacity and drawn "
            "ROUND-ROBIN (no cell reads zero while another fills), then a second sweep for the "
            "capacity the quotas left → 4 off_topic (seedless). Replaces the fixed kind priority "
            "+ alphabetical order that starved ru:answerable:other_language:single_doc"
        ),
        "doc_cap_ceiling": {
            "eligible_documents": len(eligible),
            "max_seed_chunks_at_the_cap": args.doc_cap * len(eligible),
            "note": (
                "a HARD ceiling: the draw cannot exceed doc_cap x eligible documents, and cells "
                "worked late (unanswerable last) are starved first"
            ),
        },
        **census,
    }
    (out / "census.json").write_text(
        json.dumps(census_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    for row in per_cell:
        print(
            f"{row['cell']}: {row['seeds_drawn']}/{row['seeds_wanted']} seeds "
            f"(target {row['target_items']} items), refusals {row['refusals']}"
        )
    short_target = [row for row in per_cell if row["seeds_drawn"] < row["target_items"]]
    short_margin = [
        row for row in per_cell if row["target_items"] <= row["seeds_drawn"] < row["seeds_wanted"]
    ]
    print(f"wrote {len(records)} seeds + census -> {out}")
    if short_target or short_margin:
        # Never let a supply-bound draw read as a complete one — and say WHICH shortfall it is:
        # only the TARGET one costs items (review MINOR 3).
        wanted = sum(row["seeds_wanted"] for row in per_cell)
        unfillable = sum(row["short_of_target"] for row in per_cell)
        demand_slots = sum(
            len(langs) for row in per_cell for langs in row["evidence_languages_by_rank"]
        )
        print(
            f"⚠ SUPPLY-BOUND: {len(short_target)} of {len(per_cell)} cells short of TARGET "
            f"({unfillable} items unfillable at a 0 % authoring refusal rate); "
            f"{len(short_margin)} more short of their over-draw margin only. "
            f"{len(records)} seeds of {wanted} wanted.",
            file=sys.stderr,
        )
        print(
            f"  supply: {len(eligible)} eligible documents → cap 2 = {2 * len(eligible)} chunk "
            f"slots, cap 3 = {3 * len(eligible)} (demand ≈ {demand_slots} over-drawn slots; this "
            f"draw ran at --doc-cap {args.doc_cap}). The cap is the OWNER's call at W8-2 step 2.",
            file=sys.stderr,
        )
        if short_target:
            print(
                "  short of target: "
                + ", ".join(
                    f"{row['cell']} {row['seeds_drawn']}/{row['target_items']}"
                    for row in short_target
                ),
                file=sys.stderr,
            )
    return 0


def _draw_multi_doc(
    engine,
    cell_key: str,
    slots: list[Slot],
    *,
    entity_rows: list[dict[str, Any]],
    entity_docs: dict[str, list[str]],
    docs_by_id: dict[str, dict[str, Any]],
    text_index: dict[str, list[dict[str, Any]]],
    taken: dict[str, int],
    doc_cap: int,
    seed: int,
    skip_chunk_ids: frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Multi-doc seeds: two chunks from two documents sharing an ENTITY with claims in both.

    ``slots`` carries ONE slot per requested seed, in rank order (F-1: a cell's slots need not
    share a language pair, and the seed records the slot it was drawn FOR), and the entity list is
    walked ONCE with a persistent cursor,
    so the candidates scanned are counted rather than re-scanned per seed (F-11).

    The two chunks each carry a claim of that entity — a pair joined only by the document gives no
    question that genuinely needs both spans.
    """
    ordered = sorted(entity_rows, key=lambda r: str(r["entity_id"]))
    _rng(seed, "multi_doc", cell_key).shuffle(ordered)
    eligible_chunks = {
        doc_id: {str(c["chunk_id"]) for c in chunks} for doc_id, chunks in text_index.items()
    }
    drawn: list[dict[str, Any]] = []
    refusals: dict[str, int] = defaultdict(int)
    cursor = 0
    scanned = 0
    for slot in slots:
        lang_a, lang_b = slot.evidence_languages[0], slot.evidence_languages[-1]
        chosen: list[tuple[dict[str, Any], dict[str, Any]]] = []
        entity: dict[str, Any] | None = None
        while cursor < len(ordered) and not chosen:
            row = ordered[cursor]
            cursor += 1
            scanned += 1
            entity_id = str(row["entity_id"])
            docs = [d for d in entity_docs.get(entity_id, []) if d in docs_by_id]
            pick_a = [
                d for d in docs if str(docs_by_id[d]["language"]) == lang_a and taken[d] < doc_cap
            ]
            pick_b = [
                d for d in docs if str(docs_by_id[d]["language"]) == lang_b and taken[d] < doc_cap
            ]
            doc_pair: tuple[str, str] | None = None
            for a in pick_a:
                for b in pick_b:
                    if a != b:
                        doc_pair = (a, b)
                        break
                if doc_pair:
                    break
            if doc_pair is None:
                refusals["no_document_pair_for_the_strata"] += 1
                continue
            chunk_map = fetch_entity_chunks(engine, entity_id, list(doc_pair))
            candidate: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for doc_id in doc_pair:
                options = sorted(
                    cid
                    for cid in chunk_map.get(doc_id, [])
                    if cid in eligible_chunks.get(doc_id, ()) and cid not in skip_chunk_ids
                )
                if not options:
                    break
                _rng(seed, "multi_doc", entity_id, doc_id).shuffle(options)
                chunk = next(c for c in text_index[doc_id] if str(c["chunk_id"]) == options[0])
                candidate.append((docs_by_id[doc_id], chunk))
            if len(candidate) != 2:
                refusals["no_eligible_chunk_carrying_the_entity"] += 1
                continue
            chosen = candidate
            entity = {
                "entity_id": entity_id,
                "canonical_name": row.get("canonical_name"),
                "n_claims": row.get("n_claims"),
                "n_docs": row.get("n_docs"),
            }
        if not chosen:
            refusals["supply_exhausted"] += 1
            continue
        for doc, _chunk in chosen:
            taken[str(doc["doc_id"])] += 1
        drawn.append({"chunks": chosen, "entity": entity, "slot": slot})
    refusals["_entity_candidates_scanned"] = scanned
    return drawn, dict(refusals)


if __name__ == "__main__":
    raise SystemExit(main())
