#!/usr/bin/env python3
"""OI-435 — `ocr-silver-canon-v2`, the emitter-neutral OCR-silver canonicaliser.

WHY (the mechanism record, not an assumption)
---------------------------------------------
`eval/reports/session-98/w8-4/step3/reviews/lane-A-round2-verify.md` (and its
``probes-d.txt``) read, off the FROZEN W8-4 step-3 logs, why page ``3839fe12162f-0005``
moved from CER 0.0034 to 0.0101 between the incumbent and the dots-guided hybrid: char
distance 5 -> 15 over 1,482 scored silver chars, with **zero recognition errors**. The ten
characters are

* four ``•`` list glyphs the pinned v1 canonicaliser KEEPS (its clause-3b bullet strip
  matches ``-``/``*``/``+``/``1.``/``1)`` only) — 2 chars each with the space after it;
* one straight ``'`` where the silver carries ``’``;
* one inserted space, which is a REAL emission difference and is NOT forgiven here.

That is a markdown-dialect x canonicaliser interaction: the scorer's reading moved more
with the emitter's list/quote CONVENTION than with what the engine recognised, which is
exactly the property the construct-validity rule refuses in a criterion.

WHAT THIS IS, AND IS NOT
------------------------
`eval/tools/ocr_silver_score.py` is a PINNED scorer file of PREREG-oi11 (tag
``oi11-pin-bakeoff``; ``eval/packs/ocr-bakeoff/pin/``). It is **not touched**: this module
imports it and overrides only the canonicalisation, so the pinned readings stand exactly as
pinned. Every number produced through here is for the NEXT pre-registration and is
report-only until that PREREG names :data:`RULE_ID` and pins :func:`rule_sha256`.

THE CLOSED MAPPING (this is the whole rule)
-------------------------------------------
**(i) List markers — SYMMETRIC, both sides.** A member of :data:`BULLET_GLYPHS` that stands
in MARKER position — at the start of the string or preceded by whitespace, AND followed by a
space or tab — is removed together with that one space, from the OCR markdown (before v1's
own pipeline runs) and from the silver (:func:`prepare_silver`, which remaps the uncertainty
mask's offsets through the deletion).

Symmetry is the whole point and round-1 MAJOR F1 is why: v1's clause 3b strips ``- ``/``* ``
/``1. `` at LINE START only, so a silver resolved from a transcription whose lists used ``•``
keeps every ``• `` inside its one collapsed line — ``eval/silver/ocr-fable-ru`` has two such
silvers, ``e3b8d244699c-0011`` (30 markers, one of the frozen 17) and ``46a34c747281-0007``
(43). A one-sided, line-anchored strip charged 2 characters per bullet to the arm that
transcribed those bullets CORRECTLY (executed: perfect OCR of ``-0011`` scored v1 distance 0
and 60 under the one-sided rule). Both sides, at any marker position, is the fix.

**What that means, said plainly: under v2 the PRESENCE of any whitespace-delimited bullet
glyph — a LIST marker or a running-text SEPARATOR — is not scored.** The rule cannot tell them
apart: ``Москва • Казань`` is "preceded by whitespace, followed by a space" exactly like a list
bullet, so an OCR that DROPS that separator is forgiven (v1 distance 2, v2 0) and one that reads
it as ``·`` is over-charged (v1 1, v2 2, because ``·`` is kept as content while the silver's
``• `` is gone) — round-2 MINOR G4. There is no instance on this pack: all 73 glyphs in the 58
silvers are in marker position and all 73 sit in the two LIST silvers
(``scripts/oi435/census_glyphs.py``). A next pre-registration on a pack where separator bullets
occur must weigh this. That
is not new — v1 already does not score one: against a silver whose markers its own
canonicalisation removed, an OCR that emits ``- alpha`` and an OCR that drops the marker both
score distance 0 (executed, ``eval/reports/session-100/oi435/lane-c/report.md`` §3). v2 makes
the glyph dialect behave the same way instead of ranking a DROP better than a correct
transcription. The list item's TEXT is fully scored, so a dropped or hallucinated ITEM is
visible (pinned by test).

*Not* markers, and why (:data:`NOT_BULLET_GLYPHS`): ``—``/``–`` (a line-initial em dash is
ordinary RU running text — the frozen 17-page set carries exactly ONE, the same one in each of
the three arms, so it is not an emitter divergence and a strip could only hide a hallucinated
or dropped dash) and ``·`` (a running-text separator). A glyph NOT in marker position — no
whitespace before it, or no space after it — is content and is kept.

**(ii) Quote and apostrophe forms.** :data:`QUOTE_FOLD` maps the directional single family to
ASCII ``'`` and the directional double family to ASCII ``"`` — a strictly
one-character-for-one-character substitution, applied to both sides.

*Not* folded (:data:`NOT_FOLDED_QUOTES`): ``«»``/``‹›``. Census over the frozen
``rep-p2-light`` legs: the silver and all three arms carry 25 ``«`` and 26 ``»`` each —
identical, nothing to equalise — while guillemets are a real RU orthographic quote form, so
folding them could only ever HIDE a ``«`` read as ``“``. ``′``/``″``/``´`` are not folded
either: a prime is a unit symbol (minutes, feet) and folding it would hide a units error.
⚠ Only ``’`` (silver + both incumbents) and ``'`` (the hybrid) are OBSERVED on this pack;
``′ ″ ʼ ‹ ›`` read zero everywhere, so those members are closed by REASONING, not by census.
The backtick is out of scope in the other direction — v1's clause-3c emphasis strip already
removes every ``` ` ``` unconditionally, from both sides, before quotes are ever compared.

KNOWN-WORSE (each equivalence must still score a real error)
------------------------------------------------------------
Pinned by `tests/unit/eval_tools/test_ocr_silver_canon_v2.py`: a word dropped beside a bullet
glyph, a whole list ITEM dropped, a line hallucinated after a marker, a letter substituted
inside a quoted run, and a ``«`` read as ``“`` all still score their full distance; a glyph
with no whitespace before it or no space after it is kept as content; and the real-data case
round-1 F1 found — perfect OCR of ``e3b8d244699c-0011``'s 30 bullets — scores 0.

THREADING
---------
:func:`canonicaliser_override` rebinds a module global of the PINNED scorer. It is scoped and
exception-safe but **not thread-safe**: a v1 ``score_page`` running on another thread while
the override is active would be scored under v2. Serial use only — no caller in this repo
threads (``ocr_bakeoff/derive.py``, ``model_validator/ocr_arm.py``, ``ocr_silver_score.py``
carry no threading), and a threaded harness must not interleave v1 and v2.

No DB, no endpoints, no network.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT / "src", REPO_ROOT / "eval" / "tools"):
    if str(_p) not in sys.path:  # pragma: no cover - import bootstrap
        sys.path.insert(0, str(_p))

import ocr_silver_score as _score_v1  # noqa: E402
from ocr_silver_align import canonical_text as _canonical_text_v1  # noqa: E402

__all__ = [
    "BULLET_GLYPHS",
    "NOT_BULLET_GLYPHS",
    "NOT_FOLDED_QUOTES",
    "QUOTE_FOLD",
    "RULE_ID",
    "bullet_marker_count",
    "canonical_text_v2",
    "canonicaliser_override",
    "fold_quotes",
    "prepare_silver",
    "remap_spans",
    "rule_sha256",
    "rule_spec",
    "strip_bullet_markers",
]

#: The rule id the next pre-registration names. Changing ANY constant below changes
#: :func:`rule_sha256`, so a moved mapping cannot pass as the pinned one.
RULE_ID = "ocr-silver-canon-v2"

#: (i) The closed bullet-glyph set — typographic glyphs that are USUALLY list markers. ``•`` at
#: least also occurs as a running-text separator, which this rule cannot distinguish from a
#: marker (round-2 MINOR G4; see the module docstring).
BULLET_GLYPHS = ("•", "‣", "∙", "▪", "▫", "○", "●", "◦")

#: Deliberately EXCLUDED from the bullet set (see the module docstring for each reason).
NOT_BULLET_GLYPHS = ("—", "–", "·")

#: (ii) The closed quote/apostrophe map — one character for one character, both sides.
QUOTE_FOLD = {
    "‘": "'",  # ' LEFT SINGLE QUOTATION MARK
    "’": "'",  # ' RIGHT SINGLE QUOTATION MARK (the apostrophe of the mechanism record)
    "‚": "'",  # ‚ SINGLE LOW-9
    "‛": "'",  # ‛ SINGLE HIGH-REVERSED-9
    "ʼ": "'",  # ʼ MODIFIER LETTER APOSTROPHE
    "“": '"',  # " LEFT DOUBLE QUOTATION MARK
    "”": '"',  # " RIGHT DOUBLE QUOTATION MARK
    "„": '"',  # „ DOUBLE LOW-9
    "‟": '"',  # ‟ DOUBLE HIGH-REVERSED-9
}

#: Deliberately NOT folded (see the module docstring).
NOT_FOLDED_QUOTES = ("«", "»", "‹", "›")

#: MARKER position: string start or preceded by whitespace, and followed by one space/tab.
#: Deliberately NOT ``re.MULTILINE``-line-anchored — ``\n`` is whitespace, so a line-start
#: marker matches anyway, and a v1-canonical SILVER (one collapsed line) is covered too, which
#: is what round-1 MAJOR F1 required.
_BULLET_MARKER_RE = re.compile(rf"(?:^|(?<=\s))[{''.join(BULLET_GLYPHS)}][ \t]")
_QUOTE_TRANSLATION = {ord(k): v for k, v in QUOTE_FOLD.items()}

#: The pinned files this rule is layered on. Their shas go into :func:`rule_spec`, so the
#: content sha the next PREREG pins binds the BASE as well as the delta.
BASE_FILES = ("eval/tools/ocr_silver_align.py", "eval/tools/ocr_silver_score.py")


def _strip_bullet_markers_indexed(text: str) -> tuple[str, list[int]]:
    """``(text without its bullet markers, the SOURCE index of each surviving character)``."""
    out: list[str] = []
    kept: list[int] = []
    pos = 0
    for match in _BULLET_MARKER_RE.finditer(text):
        start, end = match.span()
        out.append(text[pos:start])
        kept.extend(range(pos, start))
        pos = end
    out.append(text[pos:])
    kept.extend(range(pos, len(text)))
    return "".join(out), kept


def strip_bullet_markers(text: str) -> str:
    """Remove every bullet GLYPH in marker position, with the one space that follows it."""
    return _strip_bullet_markers_indexed(text)[0]


def bullet_marker_count(text: str) -> int:
    """How many bullet-glyph markers this text carries (recorded on every v2 record)."""
    return len(_BULLET_MARKER_RE.findall(text))


def fold_quotes(text: str) -> str:
    """Apply :data:`QUOTE_FOLD`. Strictly length-preserving (one char for one char)."""
    return text.translate(_QUOTE_TRANSLATION)


def canonical_text_v2(raw: str) -> str:
    """The v2 canonical string: v1's pipeline, with (i) applied before and (ii) after.

    (i) must run BEFORE v1: it has to see the markdown's own whitespace (v1's clause 5
    collapses it), and removing a marker before v1 is what lets a line that held nothing but
    a marker behave like v1's own ``- `` line. (ii) may run after because it is a 1:1
    substitution over characters none of v1's clauses match on.
    """
    return fold_quotes(_canonical_text_v1(strip_bullet_markers(raw)))


def remap_spans(spans: Iterable[Sequence[int]], kept: Sequence[int]) -> list[tuple[int, int]]:
    """Move ``[start, end)`` spans of the SOURCE onto the stripped string.

    ``kept`` is the source index of each surviving character (ascending), so the new index of
    source position ``i`` is the number of kept indices below it. A span whose whole content
    was a marker collapses to zero length and is then ignored by the pinned scorer's own
    ``_normalize_spans``.
    """
    return [(bisect.bisect_left(kept, int(s)), bisect.bisect_left(kept, int(e))) for s, e in spans]


def prepare_silver(
    silver: str, uncertain_spans: Iterable[Sequence[int]] = ()
) -> tuple[str, list[tuple[int, int]], int]:
    """The silver side of the equivalence: ``(folded silver, remapped spans, markers removed)``.

    BOTH clauses apply here — round-1 MAJOR F1: a silver resolved from a ``•``-list page keeps
    every ``• `` inside its one collapsed line, so a one-sided strip charged the arm that
    transcribed them correctly. (i) is not length-preserving, which is why the uncertainty
    mask is remapped through the deletion's own offset table rather than assumed unchanged;
    (ii) is 1:1 and moves nothing.
    """
    markers = bullet_marker_count(silver)
    stripped, kept = _strip_bullet_markers_indexed(silver)
    return fold_quotes(stripped), remap_spans(uncertain_spans, kept), markers


@contextmanager
def canonicaliser_override() -> Iterator[None]:
    """Bind the PINNED scorer's ``canonical_text`` to :func:`canonical_text_v2`, then restore.

    The pinned file stays byte-identical; this is the whole of the override, it is scoped to
    the call, and it is restored on an exception (pinned by test).

    ⚠ It is a PROCESS-GLOBAL rebind: scoped and exception-safe, **not thread-safe** (round-1
    MINOR F2). Serial use only — see the module docstring's THREADING note.
    """
    previous = _score_v1.canonical_text
    _score_v1.canonical_text = canonical_text_v2  # type: ignore[assignment]
    try:
        yield
    finally:
        _score_v1.canonical_text = previous  # type: ignore[assignment]


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rule_spec() -> dict[str, object]:
    """The rule, as the object its content sha is taken over."""
    return {
        "rule_id": RULE_ID,
        "bullet_glyphs": list(BULLET_GLYPHS),
        "not_bullet_glyphs": list(NOT_BULLET_GLYPHS),
        "quote_fold": dict(QUOTE_FOLD),
        "not_folded_quotes": list(NOT_FOLDED_QUOTES),
        "marker_position": "string start or preceded by whitespace, followed by one space/tab",
        "silver_side": "SYMMETRIC: both clauses, with uncertain_spans remapped through the "
        "marker deletion's offset table",
        "base": {rel: _sha256_file(REPO_ROOT / rel) for rel in BASE_FILES},
    }


def rule_sha256() -> str:
    """The content sha the next pre-registration pins (mapping + the pinned base's shas)."""
    payload = json.dumps(rule_spec(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


if __name__ == "__main__":  # pragma: no cover - a one-line "what am I" print
    print(json.dumps({"rule_sha256": rule_sha256(), **rule_spec()}, ensure_ascii=False, indent=2))
