"""Pre-canonical typography normalization (OI-70 family) — string-only LEAF module.

Zero km imports by design: `pagetext.py`, `parse.py`, `ocr.py`, `identify.py` and
`eml.py` all import from here, so a dependency in the other direction would create a
cycle. The ONE exception is `km.common.fa_fold`, itself a stdlib-only leaf (no km imports),
so the import creates no cycle: the ZWNJ KEEP predicate must read the SAME letter / mark sets
as the fold views (Farsi DESIGN §2.1.1, the E9 R-9 two-copies lesson). The PageText-shaped wrapper lives in `km.ingest.pagetext.normalize_pagetext`,
which is where the single write choke point (`write_pagetext`) applies it.

WHY (measured, not assumed). The extractor's model quotes what it can SEE. Invisible
codepoints (U+00AD, the zero-width family) are omitted from its quotes, and the
grounding tiers in claims/extract.py cannot recover them because
`_ws_insensitive_locate` / `_ws_stripped_locate` both key on `ch.isspace()` — and
`"\xad".isspace()`, `"​".isspace()`, `"﻿".isspace()` are all False (whereas
`"\xa0".isspace()` is True, which is why NBSP is already harmless and is deliberately
left alone here). Visible-but-distinct hyphens (U+2010, U+2011) render identically to
U+002D and are quoted as U+002D, so a byte-exact ground fails. Either way the claim is
SILENTLY dropped. Normalizing pre-canonically keeps the stored pagetext markdown, the
canonical text, the spanmap and grounding all in agreement.

History: measured ~44% of GOST-70177's claims lost to U+00AD in a born-digital PDF text
layer (session 8 re-ingest took its citation-fail rate 0.445 -> 0.070); U+2011 measured
in 6 corpus HTML docs / 18 occurrences (OI-78). Session 12 added U+2010 and the
zero-width family INCLUDING U+FEFF (9 occurrences across the corpus reference texts, and
unhandled on the paths that were already believed fixed).
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass

from km.common.fa_fold import ARABIC_LETTER, BIDI_CONTROLS, SKIPPABLE, ZWNJ

#: Discretionary soft hyphen (U+00AD): an INVISIBLE line-wrap hint, not rendered content.
#: Professionally typeset PDFs (GOST standards et al.) place one at every hyphenation
#: point; PyMuPDF preserves it in the text layer. `\xad\s*` also consumes the following
#: line-wrap whitespace so the split word REJOINS ("обрабаты\xad\nвает" -> "обрабатывает");
#: a mid-line soft hyphen ("co\xadoperate") just drops. Hard hyphens (U+002D) are untouched.
#: SHARP EDGE (recorded, deliberately NOT changed): `\s*` is greedy across blank lines, so a
#: soft hyphen immediately before a paragraph/table boundary would glue the blocks together.
#: This is the exact expression validated by the session-8 GOST re-ingest; re-deriving it is
#: a separate measured exercise.
_SOFT_HYPHEN_RE = re.compile(r"\xad\s*")

#: INVISIBLE zero-width codepoints — same hazard class as U+00AD, none of them
#: `isspace()`. STRIPPED (they carry no wrap-whitespace to rejoin, so removal simply
#: shifts positions the way the soft-hyphen strip does). An EXPLICIT set, deliberately NOT
#: category-wide `Cf`: category-wide would also remove the three bidi MARKS (U+200E, U+200F,
#: U+061C), which stay in canon under both bidi rules (Farsi DESIGN 2.1.7), and whatever a later
#: Unicode version files under Cf - unpredictable and unreviewable. The nine bidi embedding /
#: override / isolate controls ARE stripped since OI-851 Rule S, by their own explicit table
#: (:data:`_BIDI_CTL_DELETE` below), not by this tuple.
#: U+200C (ZWNJ) is CONDITIONAL since Farsi FA-1a.1 (DESIGN §2.1.1): it is
#: orthographic in Persian/Urdu/Pashto/Sorani, so a ZWNJ whose nearest non-SKIPPABLE neighbours
#: are both Arabic letters is KEPT (:func:`_zwnj_keep_indices`); every other ZWNJ is stripped
#: as before. U+200D (ZWJ) stays unconditionally stripped.
_STRIP_CHARS = ("​", "‌", "‍", "⁠", "﻿")

#: VISIBLE hyphens that render identically to U+002D but are distinct codepoints; the model
#: quotes them as a plain "-". Mapped 1-for-1 — never stripped: they are rendered content,
#: and a 1-char-for-1-char substitution PRESERVES character offsets (canon offsets are
#: Python str character indices).
_HYPHEN_MAP = {"‐": "-", "‑": "-"}

#: PG-hostile / invisible C0 control chars. U+0000 is PG-FATAL — Postgres text columns reject
#: NUL (the Probability_Review.pdf chunk-INSERT `DataError`, 2026-07-22); the rest are
#: unmapped-glyph debris: PyMuPDF emits the original glyph code when a PDF font lacks a
#: ToUnicode entry (math-font parentheses et al.), in the same silent-grounding hazard class as
#: U+00AD — invisible, never quoted by the model, and NOT `isspace()`, so the ws-locate tiers
#: cannot bridge them. Mapped 1-for-1 to U+0020 — NEVER stripped: a strip would glue adjacent
#: tokens ("\x00n\x01pk" -> "npk", fabricating a token) and shift offsets, whereas a space
#: preserves word segmentation AND character offsets (the _HYPHEN_MAP precedent). C0 codepoints
#: that ARE `isspace()` (tab, LF, CR, VT, FF, U+001C-U+001F) are deliberately left alone: PG
#: accepts them and grounding already treats them as whitespace (the NBSP rationale above). DEL
#: (0x7F) / C1 (0x80-0x9F) are PG-valid and unobserved in the corpus — out of scope.
_CONTROL_TO_SPACE = {c: " " for c in range(0x20) if not chr(c).isspace()}

#: PUBLIC alias of the map above (OI-135). `km.claims.extract._scrub_payload` sanitizes
#: MODEL-emitted strings with the SAME table canon went through, so a claim whose only
#: defect is a stray control char canonicalizes exactly the way the canon text did and
#: stays groundable. Imported, never hand-copied — a second copy would silently drift.
#: This module stays a zero-km-import leaf, so the import direction creates no cycle.
CONTROL_TO_SPACE = _CONTROL_TO_SPACE

#: The translate table runs AFTER the KEEP pass has already deleted every non-kept ZWNJ, so
#: U+200C is deliberately ABSENT here: the table never touches a kept one (DESIGN §2.1.1, r3 F1:
#: no sentinel, nothing raises).
_TRANSLATION = (
    {ord(c): None for c in _STRIP_CHARS if c != ZWNJ}
    | {ord(k): v for k, v in _HYPHEN_MAP.items()}
    | _CONTROL_TO_SPACE
)

#: OI-851 RULE S (recorded 2026-11-11): the nine bidi embedding / override / isolate controls
#: (U+202A-U+202E, U+2066-U+2069) are DELETED before text becomes canon. The rule was adopted by
#: the pre-registered census (iii) of Farsi DESIGN 2.1.7: 0 of 1,224 stored documents carried
#: one. The set is the fold module's (``km.common.fa_fold.BIDI_CONTROLS``, the ONE definition -
#: never a second copy). The three bidi MARKS (U+200E, U+200F, U+061C) are NOT in it: they stay
#: in canon and stay handled by the consumers. A strip, never a space: the controls have no
#: width, so two words with only a control between them read joined, as they render.
#:
#: ORDER A (the amendment of DESIGN 2.1.1, addendum row with this change): the controls are
#: deleted FIRST; the ZWNJ KEEP pass, the translate table and the soft-hyphen rejoin then run
#: unchanged on the control-free string. Left in place, a control would be a ZWNJ's nearest
#: non-SKIPPABLE neighbour, it is not a letter, and the ZWNJ between two Persian word halves
#: would be dropped (the halves fuse). On every text without a control the two orders agree.
_BIDI_CTL_DELETE: dict[int, None] = {ord(c): None for c in BIDI_CONTROLS}

#: Stable stat keys — persisted into `documents.meta.typography_ocr`, so DO NOT rename. The ONE
#: ruled rename (Farsi DESIGN §2.1.1, addendum row with the change): the former ``zwnj`` key
#: ("ZWNJs stripped") is split into ``zwnj_stripped`` and ``zwnj_kept`` (counted by
#: :func:`typography_stats` from the KEEP predicate, not from this table), so a reader of an old
#: snapshot cannot misread a kept count as a strip count. ``bidi_ctl`` (OI-851 Rule S: the number
#: of the nine bidi controls stripped) is a stable key too, but it is NOT in this table: the loop
#: over it assigns one count per character, so nine characters sharing a key would overwrite
#: one another. :func:`typography_stats` sums it apart, like ``ctrl``.
_STAT_KEYS = {
    "\xad": "shy",
    "​": "zwsp",
    "‍": "zwj",
    "⁠": "wj",
    "﻿": "bom",
    "‐": "hyphen",
    "‑": "nbhyphen",
}


def _strip_soft_hyphens(text: str) -> str:
    """Remove discretionary soft hyphens (U+00AD) + any trailing wrap-whitespace (OI-70)."""
    return _SOFT_HYPHEN_RE.sub("", text)


def _zwnj_keep_indices(text: str) -> frozenset[int]:
    """The indices of the U+200C characters KEEP retains (Farsi DESIGN §2.1.1).

    Evaluated in ONE pass on the string it is given - since OI-851 Rule S the input AFTER the
    deletion of the nine bidi controls (order A), no longer the original input string - so the
    outcome cannot depend on scan order.
    For ``text[i] == ZWNJ``: L = the nearest j < i with ``text[j] not in SKIPPABLE``, R = the
    nearest k > i likewise; KEEP(i) iff both exist and are in ``ARABIC_LETTER``. Every ZWNJ of
    one maximal run (ZWNJs possibly interleaved with other SKIPPABLE members) sees the same L
    and R, and at most ONE survives: the first of the run. Digits, punctuation, whitespace and
    line ends are not letters, so a ZWNJ beside them is stripped (the conservative outcome).
    """
    if ZWNJ not in text:
        return frozenset()
    n = len(text)
    # next_ns[i] = the index of the nearest non-SKIPPABLE character at or after i, else n.
    next_ns = [n] * (n + 1)
    for i in range(n - 1, -1, -1):
        next_ns[i] = i if text[i] not in SKIPPABLE else next_ns[i + 1]
    keep: set[int] = set()
    left: int | None = None  # the nearest non-SKIPPABLE index seen so far
    kept_in_run = False
    for i, ch in enumerate(text):
        if ch not in SKIPPABLE:
            left = i
            kept_in_run = False
            continue
        if ch != ZWNJ or kept_in_run or left is None:
            continue
        right = next_ns[i + 1]
        if right < n and text[left] in ARABIC_LETTER and text[right] in ARABIC_LETTER:
            keep.add(i)
            kept_in_run = True
    return frozenset(keep)


def _strip_unkept_zwnj(text: str) -> str:
    if ZWNJ not in text:
        return text
    keep = _zwnj_keep_indices(text)
    return "".join(ch for i, ch in enumerate(text) if ch != ZWNJ or i in keep)


@dataclass
class BidiStripTally:
    """The count one :func:`bidi_strip_tally` block collects: how many of the nine bidi controls
    :func:`normalize_typography` DELETED while the block was the active one."""

    stripped: int = 0


#: The active tally of this context (thread / task), or ``None``. Context-local, so two documents
#: parsed by two workers of one process never share a count.
_BIDI_TALLY: ContextVar[BidiStripTally | None] = ContextVar(
    "km_typography_bidi_strip_tally", default=None
)


@contextlib.contextmanager
def bidi_strip_tally() -> Iterator[BidiStripTally]:
    """Count the bidi controls typography deletes inside the block (OI-851 hunk H4).

    The Rule S strip is silent by itself, and only the OCR path persists a typography counter. A
    stage that parses NATIVE text wraps one document's work in this block and logs
    ``tally.stripped``, so a canon change stays discoverable in the worker journal. Only a
    DELETION is counted: a second pass over already-normalised text adds nothing, which is why a
    control that reaches the per-part normaliser and then two choke-point passes is counted once.

    A nested block SHADOWS the outer one until it exits (its count is its own; nothing is added
    to the outer block). With no block active the normaliser counts nothing. The normaliser's
    OUTPUT never depends on a tally.
    """
    tally = BidiStripTally()
    token = _BIDI_TALLY.set(tally)
    try:
        yield tally
    finally:
        _BIDI_TALLY.reset(token)


def strip_bidi_controls(text: str) -> str:
    """Delete the nine bidi controls of Rule S and NOTHING else - no other typography rule, and
    no tally. For a reader that must judge text the way canon will hold it with respect to these
    controls without otherwise changing its input (the PDF route's text-layer check, OI-851 check
    C-a). Equal to its input on every text that carries none of the nine."""
    return text.translate(_BIDI_CTL_DELETE)


def normalize_typography(text: str) -> str:
    """Strip the nine bidi embedding / override / isolate controls (OI-851 Rule S), map
    U+2010/U+2011 -> U+002D, strip the zero-width family (incl. U+FEFF), strip U+00AD
    (+ its wrap-whitespace), and map non-whitespace C0 controls (incl. PG-fatal U+0000)
    1-for-1 to U+0020. Applied before text becomes stored markdown so canon, spanmap
    and grounding stay consistent; idempotent (a second pass is a no-op), which is what
    makes it safe at the write choke point even for already-normalized callers.

    Order matters. The bidi controls go FIRST (order A, :data:`_BIDI_CTL_DELETE`): everything
    below runs on the control-free string, exactly as it ran before Rule S on a text that never
    held one. Then the zero-width strip, before the soft-hyphen rejoin, so a ZWSP sitting between
    a soft hyphen and its line break cannot block the wrap-rejoin. Within it, the ZWNJ KEEP pass
    (:func:`_zwnj_keep_indices`, Farsi DESIGN 2.1.1) runs BEFORE the translate table, on the
    control-free string; a kept ZWNJ is flanked by Arabic letters through SKIPPABLE characters
    only, so the second pass keeps exactly the same characters (T-F1i).

    The number of controls deleted is added to the active :func:`bidi_strip_tally`, if any.
    """
    bare = text.translate(_BIDI_CTL_DELETE)
    stripped = len(text) - len(bare)
    if stripped:
        tally = _BIDI_TALLY.get()
        if tally is not None:
            tally.stripped += stripped
    return _strip_soft_hyphens(_strip_unkept_zwnj(bare).translate(_TRANSLATION))


def typography_stats(text: str) -> dict[str, int]:
    """Per-codepoint occurrence counts for the handled hazard set; zero-valued keys are
    OMITTED so a clean page produces `{}`. Must be called BEFORE normalization to be
    meaningful - this is the instrumentation that converts OI-70's long-standing
    'prevalence unverified' note into a persisted number (documents.meta.typography_ocr).

    ``bidi_ctl`` (OI-851 Rule S) is the number of the nine bidi controls in ``text``, i.e. what
    the normaliser strips. Every other count is read from the control-free string, the one the
    normaliser decides on - which matters for the ZWNJ split alone: a ZWNJ whose neighbour is a
    control is KEPT or stripped by what stands behind the control.
    """
    bare = text.translate(_BIDI_CTL_DELETE)
    stats: dict[str, int] = {}
    for ch, key in _STAT_KEYS.items():
        n = bare.count(ch)
        if n:
            stats[key] = n
    zwnj_total = bare.count(ZWNJ)
    if zwnj_total:
        kept = len(_zwnj_keep_indices(bare))
        if zwnj_total - kept:
            stats["zwnj_stripped"] = zwnj_total - kept
        if kept:
            stats["zwnj_kept"] = kept
    ctrl = sum(1 for ch in bare if ord(ch) in _CONTROL_TO_SPACE)
    if ctrl:
        stats["ctrl"] = ctrl
    bidi_ctl = len(text) - len(bare)
    if bidi_ctl:
        stats["bidi_ctl"] = bidi_ctl
    return stats
