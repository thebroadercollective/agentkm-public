"""Deterministic grounding gate + canonical-span helpers (Task 2 — pure, no DB).

Invariant 1 (provenance is sacred): a claim's ``(char_start, char_end, quote)`` must
satisfy ``canon[char_start:char_end] == quote`` EXACTLY — no normalization, no strip.
Offsets are canonical-text-frame Python ``str`` indices (the frame the chunker/spanmap use
everywhere; #11), NOT byte offsets — so multi-byte Cyrillic characters count as one index.
Never insert a claim that fails ``ground_claim``.
"""

from __future__ import annotations


def ground_claim(canon_text: str, char_start: int, char_end: int, quote: str) -> bool:
    """True iff ``canon_text[char_start:char_end] == quote`` exactly, with bounds checks.

    An empty ``quote`` is always rejected (a claim must quote a real span).
    """
    if not quote:
        return False
    if char_start < 0 or char_end > len(canon_text) or char_start > char_end:
        return False
    return canon_text[char_start:char_end] == quote


def to_canonical_span(chunk_char_start: int, local_start: int, local_end: int) -> tuple[int, int]:
    """Add the chunk's canonical base offset to extractor-local offsets."""
    return (chunk_char_start + local_start, chunk_char_start + local_end)


def owned_by_previous(prev_chunk_end: int | None, char_start: int, char_end: int) -> bool:
    """#11 overlap-ownership containment rule.

    True iff ``prev_chunk_end`` is not None and ``char_end <= prev_chunk_end`` — i.e. the
    claim's span is fully contained in the previous (overlapping) chunk, which owns it.
    Straddling claims (``char_start < prev_chunk_end < char_end``) are KEPT (return False).
    """
    return prev_chunk_end is not None and char_end <= prev_chunk_end
