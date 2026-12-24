"""The pack: frozen production batches of real chunks with anchored gold key facts, and its zero-cost audit.

The format read is the published kmeval extract pack's ``items.jsonl`` (one item per line: a document's frozen chunk
set, the document's real KNOWN_ATTRIBUTES head, the canonical text slice, and ``gold`` — key facts, each anchored
verbatim and uniquely in its chunk by chunk-local offsets). Only the fields this instrument needs are modelled; the
rest are ignored. A fact's own wording (entity, attribute, value) is never read: the scorer uses the ANCHOR SPAN only,
so no criterion asks a model to reproduce free text.

The pack carries corpus text. It lives under a ``local-only/`` directory and nothing here copies text into an output:
the audit prints ids, counts and offsets.
"""

from __future__ import annotations

import bisect
import hashlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from km.common.jsonl import jsonl_lines

__all__ = [
    "CHUNK_CLASSES",
    "LINE_LIST_MIN_LINES",
    "Fact",
    "Pack",
    "PackChunk",
    "PackItem",
    "audit_pack",
    "chunk_class",
    "facts_by_chunk",
    "load_pack",
]

#: A text chunk whose gold facts sit on at least this many DISTINCT lines is class ``line-list`` (the shape the
#: OI-793 lead describes: many separate facts, one per line). Report-only stratum, never a gate.
LINE_LIST_MIN_LINES = 5

#: The chunk classes, in report order. ``empty`` = a scored chunk with no gold fact (nothing to recall).
CHUNK_CLASSES: tuple[str, ...] = ("line-list", "table", "prose", "empty")


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class Fact(_Lenient):
    """One gold key fact, reduced to what the scorer reads: its anchor span in its chunk."""

    fact_id: str
    chunk_id: str
    #: the verbatim anchor; read ONLY by the audit (``text[start:end] == anchor``, unique), never written out
    anchor: str = ""
    anchor_start: int
    anchor_end: int
    table_borne: bool = False


class PackChunk(_Lenient):
    """A frozen chunk, field for field what ``km.claims.extract.ExtractChunk`` carries."""

    chunk_id: str
    seq: int
    kind: str
    language: str
    section: str | None = None
    text: str
    char_start: int
    char_end: int
    token_count: int | None = None
    page: int | None = None


class PackItem(_Lenient):
    """One document's frozen chunk set — one production batch — with its gold facts."""

    item_id: str
    doc_id: str
    doc_sha256: str
    source_type: str
    reference_plane: bool = False
    language: str
    canon_text: str
    canon_base: int = 0
    chunks: tuple[PackChunk, ...]
    known_attributes: tuple[dict[str, Any], ...] = ()
    known_concepts: tuple[str, ...] | None = None
    scored_chunk_ids: tuple[str, ...]
    empty_expected: tuple[str, ...] = ()
    facts: tuple[Fact, ...] = Field(default=(), validation_alias=AliasChoices("facts", "gold"))

    def chunk(self, chunk_id: str) -> PackChunk:
        for c in self.chunks:
            if c.chunk_id == chunk_id:
                return c
        raise KeyError(f"{self.item_id}: no chunk {chunk_id}")


@dataclass(frozen=True)
class Pack:
    items: tuple[PackItem, ...]
    #: sha256 of the pack file's bytes — the pin every reading and every calibration records
    sha256: str
    path: str

    def item(self, item_id: str) -> PackItem:
        for it in self.items:
            if it.item_id == item_id:
                return it
        raise KeyError(f"no item {item_id}")


def load_pack(path: str | Path) -> Pack:
    """Read a pack file. Item ids must be unique; a line that does not validate raises (never skipped)."""
    p = Path(path)
    raw = p.read_bytes()
    items = tuple(PackItem.model_validate_json(line) for line in jsonl_lines(raw.decode("utf-8")))
    ids = [it.item_id for it in items]
    dup = sorted(i for i, n in Counter(ids).items() if n > 1)
    if dup:
        raise ValueError(f"{p}: duplicate item ids {dup}")
    if not items:
        raise ValueError(f"{p}: the pack is empty")
    return Pack(items=items, sha256=hashlib.sha256(raw).hexdigest(), path=str(p))


def facts_by_chunk(item: PackItem) -> dict[str, list[Fact]]:
    """``{chunk_id: its facts in anchor order}`` for every chunk of the item (empty list when it has none)."""
    out: dict[str, list[Fact]] = {c.chunk_id: [] for c in item.chunks}
    for f in item.facts:
        out.setdefault(f.chunk_id, []).append(f)
    for facts in out.values():
        facts.sort(key=lambda f: (f.anchor_start, f.anchor_end, f.fact_id))
    return out


def _line_starts(text: str) -> list[int]:
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)
    return starts


def distinct_fact_lines(chunk: PackChunk, facts: list[Fact]) -> int:
    """How many distinct lines of the chunk hold the START of a gold anchor."""
    starts = _line_starts(chunk.text)
    return len({bisect.bisect_right(starts, f.anchor_start) - 1 for f in facts})


def chunk_class(chunk: PackChunk, facts: list[Fact]) -> str:
    """The chunk's report stratum, from the pack alone (never from a model output).

    ``empty`` no gold fact; ``table`` a table chunk; ``line-list`` a text chunk whose facts start on at least
    :data:`LINE_LIST_MIN_LINES` distinct lines; ``prose`` every other text chunk.
    """
    if not facts:
        return "empty"
    if chunk.kind == "table":
        return "table"
    if distinct_fact_lines(chunk, facts) >= LINE_LIST_MIN_LINES:
        return "line-list"
    return "prose"


def audit_pack(pack: Pack) -> dict[str, Any]:
    """The zero-cost item audit (card field C2). Text-free: ids, counts, offsets.

    A PROBLEM is anything that would make a fact unscoreable or a count wrong: an anchor outside its chunk, an anchor
    whose stored text is not the chunk text at its offsets, an anchor text that occurs more than once in the chunk, a
    fact on a chunk that is not scored, a scored chunk listed as empty-expected that carries facts, a chunk whose
    canonical span lies outside the item's canonical slice, a duplicate chunk or fact id.
    """
    problems: list[str] = []
    per_class_chunks: Counter[str] = Counter()
    per_class_facts: Counter[str] = Counter()
    per_language_chunks: Counter[str] = Counter()
    per_language_facts: Counter[str] = Counter()
    n_scored = n_facts = n_chunks = 0
    anchor_lengths: list[int] = []
    fact_ids: Counter[str] = Counter()
    chunk_ids: Counter[str] = Counter()
    for it in pack.items:
        by_chunk = facts_by_chunk(it)
        scored = set(it.scored_chunk_ids)
        known = {c.chunk_id for c in it.chunks}
        for cid in sorted(scored - known):
            problems.append(f"{it.item_id}: scored chunk {cid} is not among the item's chunks")
        for cid in sorted(set(by_chunk) - known):
            problems.append(f"{it.item_id}: facts on unknown chunk {cid}")
        lo, hi = it.canon_base, it.canon_base + len(it.canon_text)
        for c in it.chunks:
            n_chunks += 1
            chunk_ids[c.chunk_id] += 1
            facts = by_chunk.get(c.chunk_id, [])
            if not (lo <= c.char_start <= c.char_end <= hi):
                problems.append(
                    f"{it.item_id}:{c.chunk_id}: chunk span outside the canonical slice"
                )
            elif it.canon_text[c.char_start - lo : c.char_end - lo] != c.text:
                problems.append(
                    f"{it.item_id}:{c.chunk_id}: chunk text is not the canonical slice at its span"
                )
            if c.chunk_id not in scored:
                if facts:
                    problems.append(
                        f"{it.item_id}:{c.chunk_id}: {len(facts)} fact(s) on an unscored chunk"
                    )
                continue
            n_scored += 1
            cls = chunk_class(c, facts)
            per_class_chunks[cls] += 1
            per_class_facts[cls] += len(facts)
            per_language_chunks[it.language] += 1
            per_language_facts[it.language] += len(facts)
            if c.chunk_id in it.empty_expected and facts:
                problems.append(
                    f"{it.item_id}:{c.chunk_id}: empty-expected chunk carries {len(facts)} fact(s)"
                )
            for f in facts:
                n_facts += 1
                fact_ids[f.fact_id] += 1
                where = f"{it.item_id}:{c.chunk_id}:{f.fact_id}"
                if not (0 <= f.anchor_start < f.anchor_end <= len(c.text)):
                    problems.append(f"{where}: anchor span outside the chunk")
                    continue
                anchor_lengths.append(f.anchor_end - f.anchor_start)
                span_text = c.text[f.anchor_start : f.anchor_end]
                if f.anchor and span_text != f.anchor:
                    problems.append(f"{where}: stored anchor is not the chunk text at its offsets")
                if c.text.count(span_text) != 1:
                    problems.append(
                        f"{where}: anchor text occurs {c.text.count(span_text)} times in the chunk"
                    )
    for fid, n in sorted(fact_ids.items()):
        if n > 1:
            problems.append(f"fact id {fid} occurs {n} times")
    for cid, n in sorted(chunk_ids.items()):
        if n > 1:
            problems.append(f"chunk id {cid} occurs {n} times")
    anchor_lengths.sort()

    def _q(q: float) -> int:
        return (
            anchor_lengths[min(len(anchor_lengths) - 1, int(q * len(anchor_lengths)))]
            if anchor_lengths
            else 0
        )

    return {
        "pack_sha256": pack.sha256,
        "items": len(pack.items),
        "chunks": n_chunks,
        "scored_chunks": n_scored,
        "facts": n_facts,
        "chunks_by_class": {k: per_class_chunks.get(k, 0) for k in CHUNK_CLASSES},
        "facts_by_class": {k: per_class_facts.get(k, 0) for k in CHUNK_CLASSES},
        "scored_chunks_by_language": dict(sorted(per_language_chunks.items())),
        "facts_by_language": dict(sorted(per_language_facts.items())),
        "anchor_chars": {"min": _q(0.0), "median": _q(0.5), "p90": _q(0.9), "max": _q(1.0)},
        "line_list_min_lines": LINE_LIST_MIN_LINES,
        "problems": problems,
        "audit_pass": not problems,
    }
