"""The STRICT SPAN CONDITION for relation citations (OI-181 P1, S54 owner ruling 1).

``km.relations`` carries real provenance — ``doc_id``, ``chunk_id``, ``quote`` — but, unlike
``km.claims``, **no ``char_start``/``char_end``**. Invariant 1 says every citation resolves to an
exact raw span, verified deterministically, so a relation may become a citation target ONLY when
that missing span can be RECOVERED, deterministically, from what is stored:

    a relation is citable iff its verbatim ``quote`` occurs EXACTLY ONCE, as an exact string,
    inside its source chunk's canonical text — and the chunk's stored text is the canonical
    slice its ``char_start``/``char_end`` claim it is.

The recovered ``(start, end)`` is in CANONICAL-TEXT coordinates (the same coordinate system as
``claims.char_start``/``char_end``), so it satisfies ``km.claims.grounding.ground_claim`` —
``canon[start:end] == quote`` — exactly as a claim's own span does. That equivalence is pinned by
a test.

Three deliberate refusals, all fail-CLOSED (an uncitable relation is simply not on the page,
``km.synth.project.build_entity_page_input``; nothing is degraded, nothing is guessed):

* **No fuzz.** Exact string match only. No case folding, no whitespace normalization, no
  punctuation trimming, no nearest-match. A quote that differs from the stored text by one
  character is not locatable, full stop. (Contrast the claim path's OI-77/OI-161 recovery tiers:
  those repair an EXTRACTOR's quote before the grounding gate; there is no such gate here to
  catch a mistake, so this module does not repair anything. A relation's quote is repaired once, at
  the WRITE, with those same tiers: ``km.claims.relation_quote``, D-IMPL-431.)
* **Ambiguity is refusal.** Two or more occurrences mean no single exact span can be recovered;
  picking the first would be a guess dressed as determinism. Precedent:
  ``km.evalx.adapters_live_retrieval`` treats a multiply-occurring gold span as AMBIGUOUS.
* **Coordinate mismatch is refusal.** ``chunk_char_end - chunk_char_start != len(chunk_text)``
  means the stored text is not the canonical slice, so an offset computed inside it would name
  the wrong canonical characters.

⚠ **This length check is a backstop, NOT the visual-chunk guard.** ``km.ingest.embed`` rewrites a
visual chunk's ``text`` to the VLM caption and leaves ``char_start``/``char_end`` untouched
(``_SET_VISUAL_SQL``), so a caption that happens to be the same length as its canonical span
would pass the check and yield a plausible-looking but WRONG span. The real contract is
``km.claims.extract.ELIGIBLE_KINDS = ("text", "table")`` — a visual caption is a derived,
non-verbatim span whose grounding gate is unsatisfiable, which is why no CLAIM is ever extracted
from one. ``km.synth.project._relations`` enforces the same kind filter before a relation reaches
this module (pinned by ``tests/integration/synth/test_project_relation_citability.py::
test_a_visual_chunk_never_yields_a_citable_relation``). If that filter is ever removed, this
module alone will NOT save you.

Pure and deterministic: no DB, no LLM, no config, no I/O.
"""

from __future__ import annotations


def locate_relation_span(
    *, chunk_text: str, chunk_char_start: int, chunk_char_end: int, quote: str
) -> tuple[int, int] | None:
    """The canonical-text span of ``quote`` inside its chunk, or ``None`` when uncitable.

    Returns ``(start, end)`` in canonical-text coordinates iff ``quote`` is non-empty, the
    chunk's stored text is its canonical slice, and ``quote`` occurs EXACTLY ONCE in it.
    """
    if not quote:
        return None
    if chunk_char_start < 0:
        return None
    if chunk_char_end - chunk_char_start != len(chunk_text):
        return None
    first = chunk_text.find(quote)
    if first < 0:
        return None
    if chunk_text.find(quote, first + 1) >= 0:
        return None  # ambiguous — refuse rather than guess which occurrence is meant
    return (chunk_char_start + first, chunk_char_start + first + len(quote))


def relation_is_citable(
    *, chunk_text: str, chunk_char_start: int, chunk_char_end: int, quote: str
) -> bool:
    """``True`` iff :func:`locate_relation_span` recovers a span for this relation."""
    return (
        locate_relation_span(
            chunk_text=chunk_text,
            chunk_char_start=chunk_char_start,
            chunk_char_end=chunk_char_end,
            quote=quote,
        )
        is not None
    )
