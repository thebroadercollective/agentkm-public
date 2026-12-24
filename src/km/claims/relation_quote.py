"""THE STORED QUOTE OF A RELATION IS THE SOURCE'S OWN TEXT (D-IMPL-431; INV.01).

The extractor stages a relation with the quote the model wrote. A fact's quote is replaced by the exact slice of its chunk
before it is stored; a relation's was stored as it came, so a quote that differed from the source by a line break, a quote
mark or a Farsi letter form could never be found again by the read-time gate
(:func:`km.synth.relation_span.locate_relation_span`: exact text, exactly once).

:func:`ground` locates the staged quote with the facts' own locate ladder (``km.claims.extract._locate_quote``; the Farsi
tier by ``_fa_tier_applies``, as for a fact) and returns the chunk's OWN text there. No tier is added and none is loosened:
a quote that is absent, or that stands in the chunk more than once, is not grounded. The repeat is counted on the STAGED
spelling, before any recovery: the ladder's folds take text out of the chunk (a web address in brackets, a mark), so a quote
that stands there twice could otherwise become the one other spelling that is left. The slice is returned only when the
read-time gate accepts it, so what is stored here and what may be cited there cannot differ.

A relation whose quote does not ground is STILL STORED, with its staged quote, and stays in the graph; no page cites it
(``km.synth.project.build_entity_page_input`` asks the same gate).

Every writer of a NEW relation quote calls :func:`stored_quote`: ``km.claims.relate`` and ``km.claims.designator_split``.
``km.graph.link.folds`` restores a row from its before-image and writes the quote that row had.

relate logs how many rows it stored that way. ``relations_quote_unlocated`` of the extraction is NOT that number: it
counts the staged quotes before any recovery.

Pure but for the one read of :func:`load_frames`; deterministic: one payload on one chunk gives one quote.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import text as sqltext

from km.claims.extract import ELIGIBLE_KINDS, _fa_tier_applies, _locate_quote
from km.synth.relation_span import relation_is_citable

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.engine import Connection

__all__ = ["ChunkFrame", "ground", "load_frames", "stored_quote"]


@dataclass(frozen=True)
class ChunkFrame:
    """What grounding reads of a chunk."""

    kind: str
    language: str
    text: str
    char_start: int
    char_end: int


_FRAMES_SQL = sqltext(
    "SELECT c.chunk_id, c.kind::text AS kind, c.language, c.text, c.char_start, c.char_end"
    " FROM unnest(CAST(:ids AS uuid[])) AS x(id) JOIN km.chunks c ON c.chunk_id = x.id"
)


def load_frames(conn: Connection, chunk_ids: Iterable[UUID | str]) -> dict[str, ChunkFrame]:
    """``{chunk id as text: its frame}``; a chunk that is gone is absent. One read, none without ids."""
    ids = sorted({str(c) for c in chunk_ids})
    if not ids:
        return {}
    return {
        str(r.chunk_id): ChunkFrame(r.kind, r.language, r.text, r.char_start, r.char_end)
        for r in conn.execute(_FRAMES_SQL, {"ids": ids}).all()
    }


def ground(frame: ChunkFrame, quote: str) -> str | None:
    """The chunk's own text under ``quote``, or None when it does not ground (module docstring)."""
    if frame.kind not in ELIGIBLE_KINDS:
        return None
    first = frame.text.find(quote)
    if first >= 0 and frame.text.find(quote, first + 1) >= 0:  # overlapping repeats count
        return None
    span = _locate_quote(frame.text, quote, fa_tier=_fa_tier_applies({"language": frame.language}))
    if span is None:
        return None
    source = frame.text[span[0] : span[1]]
    citable = relation_is_citable(
        chunk_text=frame.text,
        chunk_char_start=frame.char_start,
        chunk_char_end=frame.char_end,
        quote=source,
    )
    return source if citable else None


def stored_quote(frame: ChunkFrame | None, quote: str) -> tuple[str, bool]:
    """What ``km.relations.quote`` holds, and whether it is grounded: the source's own text, or the staged quote when it
    does not ground."""
    source = ground(frame, quote) if frame is not None else None
    return (quote, False) if source is None else (source, True)
