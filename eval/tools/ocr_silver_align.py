#!/usr/bin/env python3
"""OCR silver alignment + adjudication (Evolution-2 E5 leg 3, task L3-T2).

Takes the TWO independent blind Fable transcriptions of one scanned page
(``eval/silver/ocr-fable/pass{1,2}/<sha>/NNNN.md``), canonicalizes both, aligns them
character-wise, and produces (a) the per-region adjudication list a third blind Fable
lane reads, and (b) — after those verdicts come back — the final silver text plus its
uncertainty mask.

No DB, no endpoints, no network. Pure functions over text; the CLI only reads/writes files.

Shared canonicalization (BINDING review delta F5 — this module OWNS it)
----------------------------------------------------------------------
:func:`canonicalize` is applied **identically to both transcriptions and to the persisted
km-ocr markdown** (`ocr_silver_score.py` imports it from here — one function, one
definition, so the two sides can never drift). Clause by clause:

1. ``km.ingest.typography.normalize_typography`` (F9 — the entry point the km-ocr text
   itself passed through; ``normalize_pagetext`` is NOT used, it raises on
   quoted_spans-bearing PageText mutation).
2. **Bracketed placeholders are stripped.** Markdown links keep their label and lose
   their target; markdown images vanish entirely; ``[illegible]`` (any case/spacing,
   single or double brackets, with or without a trailing note) becomes the single
   sentinel character U+FFFD, which is what feeds the uncertainty mask; every other
   bracketed run (``[figure: …]``, ``[[FIGURE 1]]``, ``[Page 3]``) is deleted.
3. **Markdown structure is stripped, cell text kept**: heading ``#``s (opening and
   closing), blockquote ``>``, list bullets (``-``/``*``/``+``/``1.``/``1)``), code-fence
   marker lines (``` and ~~~ — the fenced content stays), GFM table separator rows, and
   ``|`` cell delimiters (replaced by a space, so cells become single-space-joined text).
   Emphasis markers ``*``, backtick and ``~`` are removed unconditionally; ``_`` is
   removed only in emphasis position, so ``value_raw`` survives intact.
4. **Hyphenated line-wraps are joined** (``word-\\n  word`` -> ``wordword``), matching what
   km-ocr does.
5. **All whitespace runs collapse to one space** and the result is stripped.

:func:`canonicalize` returns a :class:`Canonical` carrying the canonical string, a
per-character offset map, and the sentinel spans. **Documented limitation:** the offset
map indexes into the *typography-normalized* source (``Canonical.source``), not the raw
file bytes — ``normalize_typography`` is imported wholesale per F9 and is not
index-instrumented. Within a substitution (e.g. a collapsed whitespace run, a joined
hyphenation) every produced character maps to the *start* of the text it replaced, so the
map is monotonic but coarse inside replacements. It is precise enough for its only job:
locating a region back in the transcription for human/lane review.

Alignment
---------
``difflib.SequenceMatcher(autojunk=False)`` over the canonical characters. Raw
character opcodes are then made adjudication-usable by two deterministic passes:

* **merge** — consecutive differing opcodes separated by an agreed run shorter than
  ``--min-gap`` (default 8 chars) become one region, so "brow/gree" plus "n/n" noise does
  not become three questions;
* **word-snap** — each region's boundaries expand outward to the nearest whitespace
  (at most ``--max-snap`` = 40 chars, never past the neighbouring region), symmetrically
  in both passes, so a lane sees whole words. Expansion only ever eats *agreed* text, so
  the segments still partition both canonical strings exactly.

``agreement_ratio`` is ``SequenceMatcher.ratio()`` (2·matched / total chars) on the
canonical texts — the plan's 70 % stop-rule input, reported before any merging.

Resolution
----------
:func:`resolve` walks the segments and applies the third-pass verdicts:
``pass1``/``pass2`` take that variant; ``neither`` — and a *missing* verdict, counted
separately as ``unresolved`` — take the pass-1 variant (pass-2's when pass 1 is empty)
and mark that whole span **uncertain**. Uncertain content is kept in the silver text so
the page stays readable and alignable; the mask is what excludes it from CER/WER.
Additionally **every U+FFFD sentinel in the final silver is uncertain** — including ones
both passes agreed on, which is how a mutually-agreed ``[illegible]`` leaves the
denominator without ever going to adjudication.

CLI
---
    ocr_silver_align.py align --page-id <id> --pass1 a.md --pass2 b.md \\
        --out-record align.json [--out-jsonl regions.jsonl]
    ocr_silver_align.py resolve --record align.json [--verdicts verdicts.jsonl] \\
        --out-silver silver.txt --out-mask mask.json [--out-record page.json]

Verdict JSONL rows: ``{"region_id": …, "verdict": "pass1"|"pass2"|"neither"}``
(``choice`` is accepted as an alias for ``verdict``).
"""

from __future__ import annotations

import argparse
import bisect
import difflib
import hashlib
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:  # pragma: no cover - import bootstrap
    sys.path.insert(0, str(REPO_ROOT / "src"))

from km.ingest.typography import normalize_typography  # noqa: E402

__all__ = [
    "TRUST_LABEL",
    "UNCERTAIN_SENTINEL",
    "AlignResult",
    "Canonical",
    "Region",
    "Resolution",
    "align",
    "canonicalize",
    "canonical_text",
    "main",
    "resolve",
]

#: F12 (BINDING) — the ONE leg-3 trust-label string, used identically in manifests,
#: page records, the rollup and the report.
TRUST_LABEL = "Fable-silver (machine, OCR)"

#: Stands in for one `[illegible]` region; every occurrence in the silver is uncertain.
UNCERTAIN_SENTINEL = "�"

DEFAULT_CONTEXT = 60
DEFAULT_MIN_GAP = 8
DEFAULT_MAX_SNAP = 40
METHOD = "difflib.SequenceMatcher(char, autojunk=False) + merge + word-snap"

VALID_VERDICTS = ("pass1", "pass2", "neither")

# --------------------------------------------------------------------------------------
# canonicalization
# --------------------------------------------------------------------------------------

_FENCE_LINE_RE = re.compile(r"^[ \t]{0,3}(?:`{3,}|~{3,})[^\n]*\n?", re.MULTILINE)
_IMAGE_RE = re.compile(r"!\[[^\]\n]*\]\([^)\n]*\)")
_LINK_RE = re.compile(r"\[([^\]\n]*)\]\([^)\n]*\)")
_ILLEGIBLE_RE = re.compile(r"\[{1,2}[ \t]*illegible[^\]\n]*\]{1,2}", re.IGNORECASE)
_BRACKET_RE = re.compile(r"\[{1,2}[^\]\n]*\]{1,2}")
_TABLE_SEP_LINE_RE = re.compile(
    r"^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(?:\|[ \t]*:?-{2,}:?[ \t]*)*\|?[ \t]*\n?",
    re.MULTILINE,
)
_HEADING_OPEN_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]*", re.MULTILINE)
_HEADING_CLOSE_RE = re.compile(r"[ \t]*#+[ \t]*$", re.MULTILINE)
_BLOCKQUOTE_RE = re.compile(r"^[ \t]*>+[ \t]?", re.MULTILINE)
_BULLET_RE = re.compile(r"^[ \t]*(?:[-*+]|\d{1,3}[.)])[ \t]+", re.MULTILINE)
_PIPE_RE = re.compile(r"\|")
_EMPHASIS_RE = re.compile(r"[*`~]+")
_EM_UNDERSCORE_RE = re.compile(r"(?<![^\W_])_{1,2}(?=\S)|(?<=\S)_{1,2}(?![^\W_])")
_HYPHEN_WRAP_RE = re.compile(r"(\w)-[ \t]*\n[ \t]*(\w)")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class Canonical:
    """A canonicalized transcription plus its (coarse) map back to the source."""

    text: str
    offsets: tuple[int, ...]
    source: str
    illegible_spans: tuple[tuple[int, int], ...]

    def original_span(self, start: int, end: int) -> tuple[int, int]:
        """Map a canonical ``[start, end)`` span back to a span of :attr:`source`."""
        if not self.offsets or start >= end:
            return (0, 0)
        start = max(0, min(start, len(self.offsets) - 1))
        end = max(start + 1, min(end, len(self.offsets)))
        return (self.offsets[start], self.offsets[end - 1] + 1)


def _sub_indexed(
    pattern: re.Pattern[str],
    replacement: str | Any,
    text: str,
    offsets: list[int],
) -> tuple[str, list[int]]:
    """Regex substitution that keeps a per-character offset map.

    ``replacement`` is either a template string (``\\1`` etc.) or a callable taking the
    match. Every character produced by a replacement maps to the offset of the match's
    first character (see the module docstring's documented limitation).
    """
    out: list[str] = []
    out_offsets: list[int] = []
    pos = 0
    for match in pattern.finditer(text):
        start, end = match.span()
        out.append(text[pos:start])
        out_offsets.extend(offsets[pos:start])
        produced = replacement(match) if callable(replacement) else match.expand(replacement)
        if produced:
            out.append(produced)
            anchor = offsets[start] if start < len(offsets) else (offsets[-1] if offsets else 0)
            out_offsets.extend([anchor] * len(produced))
        pos = end
    out.append(text[pos:])
    out_offsets.extend(offsets[pos:])
    return "".join(out), out_offsets


def _strip_indexed(text: str, offsets: list[int]) -> tuple[str, list[int]]:
    start = 0
    end = len(text)
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return text[start:end], offsets[start:end]


def canonicalize(raw: str) -> Canonical:
    """Apply the pinned F5 canonicalization; see the module docstring for the clauses."""
    source = normalize_typography(raw)
    text = source
    offsets = list(range(len(text)))

    # Clause 3a — code fences (marker lines only; the fenced content survives).
    text, offsets = _sub_indexed(_FENCE_LINE_RE, "", text, offsets)
    # Clause 2 — links/images, then illegible sentinels, then every other bracketed run.
    text, offsets = _sub_indexed(_IMAGE_RE, "", text, offsets)
    text, offsets = _sub_indexed(_LINK_RE, r"\1", text, offsets)
    text, offsets = _sub_indexed(_ILLEGIBLE_RE, UNCERTAIN_SENTINEL, text, offsets)
    text, offsets = _sub_indexed(_BRACKET_RE, "", text, offsets)
    # Clause 3b — line-anchored structure.
    text, offsets = _sub_indexed(_TABLE_SEP_LINE_RE, "", text, offsets)
    text, offsets = _sub_indexed(_HEADING_OPEN_RE, "", text, offsets)
    text, offsets = _sub_indexed(_HEADING_CLOSE_RE, "", text, offsets)
    text, offsets = _sub_indexed(_BLOCKQUOTE_RE, "", text, offsets)
    text, offsets = _sub_indexed(_BULLET_RE, "", text, offsets)
    text, offsets = _sub_indexed(_PIPE_RE, " ", text, offsets)
    # Clause 3c — inline emphasis.
    text, offsets = _sub_indexed(_EMPHASIS_RE, "", text, offsets)
    text, offsets = _sub_indexed(_EM_UNDERSCORE_RE, "", text, offsets)
    # Clause 4 — hyphenated line-wrap join (before whitespace collapse eats the newline).
    text, offsets = _sub_indexed(_HYPHEN_WRAP_RE, r"\1\2", text, offsets)
    # Clause 5 — whitespace collapse + strip.
    text, offsets = _sub_indexed(_WS_RE, " ", text, offsets)
    text, offsets = _strip_indexed(text, offsets)

    spans = tuple((i, i + 1) for i, char in enumerate(text) if char == UNCERTAIN_SENTINEL)
    return Canonical(text=text, offsets=tuple(offsets), source=source, illegible_spans=spans)


def canonical_text(raw: str) -> str:
    """Convenience wrapper: the canonical string only."""
    return canonicalize(raw).text


# --------------------------------------------------------------------------------------
# alignment
# --------------------------------------------------------------------------------------


@dataclass
class Region:
    """One disagreement between the two passes, as presented to the adjudication lane."""

    region_id: str
    page_id: str
    index: int
    pass1_span: tuple[int, int]
    pass2_span: tuple[int, int]
    pass1_text: str
    pass2_text: str
    context_before: str
    context_after: str
    has_illegible: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "region_id": self.region_id,
            "page_id": self.page_id,
            "index": self.index,
            "pass1_span": list(self.pass1_span),
            "pass2_span": list(self.pass2_span),
            "pass1_text": self.pass1_text,
            "pass2_text": self.pass2_text,
            "context_before": self.context_before,
            "context_after": self.context_after,
            "has_illegible": self.has_illegible,
            "content_sha1": self.content_sha1,
        }

    @property
    def content_sha1(self) -> str:
        payload = "\x1f".join([self.page_id, str(self.index), self.pass1_text, self.pass2_text])
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]

    def to_adjudication_row(self) -> dict[str, Any]:
        return {
            "region_id": self.region_id,
            "page_id": self.page_id,
            "pass1_variant": self.pass1_text,
            "pass2_variant": self.pass2_text,
            "context_before": self.context_before,
            "context_after": self.context_after,
            "has_illegible": self.has_illegible,
        }


@dataclass
class AlignResult:
    page_id: str
    canon1: str
    canon2: str
    segments: list[dict[str, Any]]
    regions: list[Region] = field(default_factory=list)
    agreement_ratio: float = 0.0
    matched_chars: int = 0
    illegible_region_count: int = 0

    def to_record(self) -> dict[str, Any]:
        return {
            "page_id": self.page_id,
            "trust_label": TRUST_LABEL,
            "method": METHOD,
            "agreement_ratio": self.agreement_ratio,
            "matched_chars": self.matched_chars,
            "pass1_chars": len(self.canon1),
            "pass2_chars": len(self.canon2),
            "region_count": len(self.regions),
            "illegible_region_count": self.illegible_region_count,
            "canonical": {"pass1": self.canon1, "pass2": self.canon2},
            "segments": self.segments,
            "regions": [r.to_dict() for r in self.regions],
        }


def _merge_diff_blocks(
    opcodes: Sequence[tuple[str, int, int, int, int]], min_gap: int
) -> list[list[int]]:
    """Non-equal opcodes, with short agreed gaps swallowed, as ``[a1, a2, b1, b2]``."""
    merged: list[list[int]] = []
    for tag, a1, a2, b1, b2 in opcodes:
        if tag == "equal":
            continue
        if merged and (a1 - merged[-1][1]) < min_gap and (b1 - merged[-1][3]) < min_gap:
            merged[-1][1] = a2
            merged[-1][3] = b2
        else:
            merged.append([a1, a2, b1, b2])
    return merged


def _mid_word_left(text: str, start: int, end: int) -> bool:
    """True when the region's LEFT boundary cuts a word in half."""
    if start <= 0 or start >= len(text) or text[start - 1].isspace():
        return False
    inner = text[start:end]
    return not inner[:1].isspace() if inner else True


def _mid_word_right(text: str, start: int, end: int) -> bool:
    """True when the region's RIGHT boundary cuts a word in half."""
    if end >= len(text) or end <= 0 or text[end].isspace():
        return False
    inner = text[start:end]
    return not inner[-1:].isspace() if inner else True


def _snap_left(text: str, start: int, limit: int, max_snap: int) -> int:
    """Chars to move ``start`` left to reach a whitespace boundary (0 if none in range)."""
    room = min(start - limit, max_snap)
    for k in range(room + 1):
        prev = start - k - 1
        if prev < limit or text[prev].isspace():
            return k
    return 0


def _snap_right(text: str, end: int, limit: int, max_snap: int) -> int:
    room = min(limit - end, max_snap)
    for k in range(room + 1):
        nxt = end + k
        if nxt >= limit or text[nxt].isspace():
            return k
    return 0


def _word_snap(blocks: list[list[int]], canon1: str, canon2: str, max_snap: int) -> list[list[int]]:
    """Expand each block outward to whole words, symmetrically in both passes."""
    for i, block in enumerate(blocks):
        prev_a = blocks[i - 1][1] if i else 0
        prev_b = blocks[i - 1][3] if i else 0
        if _mid_word_left(canon1, block[0], block[1]) and _mid_word_left(
            canon2, block[2], block[3]
        ):
            k = min(
                _snap_left(canon1, block[0], prev_a, max_snap),
                _snap_left(canon2, block[2], prev_b, max_snap),
            )
            block[0] -= k
            block[2] -= k
        next_a = blocks[i + 1][0] if i + 1 < len(blocks) else len(canon1)
        next_b = blocks[i + 1][2] if i + 1 < len(blocks) else len(canon2)
        if _mid_word_right(canon1, block[0], block[1]) and _mid_word_right(
            canon2, block[2], block[3]
        ):
            k = min(
                _snap_right(canon1, block[1], next_a, max_snap),
                _snap_right(canon2, block[3], next_b, max_snap),
            )
            block[1] += k
            block[3] += k
    return blocks


def align(
    pass1_raw: str,
    pass2_raw: str,
    *,
    page_id: str,
    context: int = DEFAULT_CONTEXT,
    min_gap: int = DEFAULT_MIN_GAP,
    max_snap: int = DEFAULT_MAX_SNAP,
) -> AlignResult:
    """Canonicalize both passes and align them; see the module docstring."""
    canon1 = canonical_text(pass1_raw)
    canon2 = canonical_text(pass2_raw)

    matcher = difflib.SequenceMatcher(None, canon1, canon2, autojunk=False)
    opcodes = matcher.get_opcodes()
    matched = sum(size for _, _, size in matcher.get_matching_blocks())
    ratio = matcher.ratio()

    blocks = _word_snap(_merge_diff_blocks(opcodes, min_gap), canon1, canon2, max_snap)

    segments: list[dict[str, Any]] = []
    regions: list[Region] = []
    illegible = 0
    cursor_a = cursor_b = 0
    for index, (a1, a2, b1, b2) in enumerate(blocks):
        if a1 > cursor_a or b1 > cursor_b:
            agreed = canon1[cursor_a:a1]
            illegible += agreed.count(UNCERTAIN_SENTINEL)
            segments.append({"kind": "agree", "a": [cursor_a, a1], "b": [cursor_b, b1]})
        region = Region(
            region_id=f"{page_id}#{index:04d}",
            page_id=page_id,
            index=index,
            pass1_span=(a1, a2),
            pass2_span=(b1, b2),
            pass1_text=canon1[a1:a2],
            pass2_text=canon2[b1:b2],
            context_before=canon1[max(0, a1 - context) : a1],
            context_after=canon1[a2 : a2 + context],
            has_illegible=UNCERTAIN_SENTINEL in canon1[a1:a2] + canon2[b1:b2],
        )
        regions.append(region)
        segments.append(
            {"kind": "region", "region_id": region.region_id, "a": [a1, a2], "b": [b1, b2]}
        )
        cursor_a, cursor_b = a2, b2
    if cursor_a < len(canon1) or cursor_b < len(canon2):
        illegible += canon1[cursor_a:].count(UNCERTAIN_SENTINEL)
        segments.append(
            {"kind": "agree", "a": [cursor_a, len(canon1)], "b": [cursor_b, len(canon2)]}
        )

    return AlignResult(
        page_id=page_id,
        canon1=canon1,
        canon2=canon2,
        segments=segments,
        regions=regions,
        agreement_ratio=ratio,
        matched_chars=matched,
        illegible_region_count=illegible,
    )


# --------------------------------------------------------------------------------------
# resolution
# --------------------------------------------------------------------------------------


@dataclass
class Resolution:
    page_id: str
    silver: str
    uncertain_spans: list[tuple[int, int]]
    agreement_ratio: float
    region_count: int
    regions_pass1: int
    regions_pass2: int
    regions_neither: int
    regions_unresolved: int
    illegible_region_count: int

    @property
    def silver_chars(self) -> int:
        return len(self.silver)

    @property
    def uncertain_chars(self) -> int:
        return sum(end - start for start, end in self.uncertain_spans)

    def mask(self) -> dict[str, Any]:
        return {
            "page_id": self.page_id,
            "trust_label": TRUST_LABEL,
            "method": METHOD,
            "silver_chars": self.silver_chars,
            "uncertain_spans": [[s, e] for s, e in self.uncertain_spans],
            "uncertain_chars": self.uncertain_chars,
        }

    def page_record(self) -> dict[str, Any]:
        chars = self.silver_chars
        return {
            "page_id": self.page_id,
            "trust_label": TRUST_LABEL,
            "method": METHOD,
            "agreement_ratio": self.agreement_ratio,
            "region_count": self.region_count,
            "regions_pass1": self.regions_pass1,
            "regions_pass2": self.regions_pass2,
            "regions_neither": self.regions_neither,
            "regions_unresolved": self.regions_unresolved,
            "illegible_region_count": self.illegible_region_count,
            "silver_chars": chars,
            "uncertain_chars": self.uncertain_chars,
            "uncertain_span_count": len(self.uncertain_spans),
            "uncertain_fraction": (self.uncertain_chars / chars) if chars else 0.0,
        }


def _remap_spans(spans: list[tuple[int, int]], offsets: Sequence[int]) -> list[tuple[int, int]]:
    """Remap assembled-text spans through the final whitespace-collapse offset map."""
    out: list[tuple[int, int]] = []
    for start, end in spans:
        new_start = bisect.bisect_left(offsets, start)
        new_end = bisect.bisect_left(offsets, end)
        if new_end > new_start:
            out.append((new_start, new_end))
    return out


def resolve(record: Mapping[str, Any], verdicts: Mapping[str, str]) -> Resolution:
    """Materialize the silver text + uncertainty mask from an align record + verdicts."""
    canon1 = str(record["canonical"]["pass1"])
    canon2 = str(record["canonical"]["pass2"])
    segments = list(record["segments"])
    known = {str(seg["region_id"]) for seg in segments if seg["kind"] == "region"}
    for region_id, verdict in verdicts.items():
        if region_id not in known:
            raise ValueError(f"verdict for unknown region {region_id!r}")
        if verdict not in VALID_VERDICTS:
            raise ValueError(
                f"invalid verdict {verdict!r} for region {region_id!r}; "
                f"expected one of {VALID_VERDICTS}"
            )

    pieces: list[str] = []
    spans: list[tuple[int, int]] = []
    counts = {"pass1": 0, "pass2": 0, "neither": 0, "unresolved": 0}
    cursor = 0
    for seg in segments:
        if seg["kind"] == "agree":
            text = canon1[seg["a"][0] : seg["a"][1]]
            pieces.append(text)
            cursor += len(text)
            continue
        region_id = str(seg["region_id"])
        variant1 = canon1[seg["a"][0] : seg["a"][1]]
        variant2 = canon2[seg["b"][0] : seg["b"][1]]
        verdict = verdicts.get(region_id)
        if verdict == "pass1":
            counts["pass1"] += 1
            chosen, uncertain = variant1, False
        elif verdict == "pass2":
            counts["pass2"] += 1
            chosen, uncertain = variant2, False
        else:
            counts["neither" if verdict == "neither" else "unresolved"] += 1
            chosen, uncertain = (variant1 or variant2), True
        pieces.append(chosen)
        if uncertain and chosen:
            spans.append((cursor, cursor + len(chosen)))
        cursor += len(chosen)

    assembled = "".join(pieces)
    collapsed, offsets = _sub_indexed(_WS_RE, " ", assembled, list(range(len(assembled))))
    collapsed, offsets = _strip_indexed(collapsed, offsets)
    spans = _remap_spans(spans, offsets)
    # Every sentinel that survives into the silver is uncertain, agreed or not.
    spans.extend((i, i + 1) for i, char in enumerate(collapsed) if char == UNCERTAIN_SENTINEL)
    spans = _merge_spans(spans)

    return Resolution(
        page_id=str(record.get("page_id", "")),
        silver=collapsed,
        uncertain_spans=spans,
        agreement_ratio=float(record.get("agreement_ratio", 0.0)),
        region_count=len(known),
        regions_pass1=counts["pass1"],
        regions_pass2=counts["pass2"],
        regions_neither=counts["neither"],
        regions_unresolved=counts["unresolved"],
        illegible_region_count=int(record.get("illegible_region_count", 0)),
    )


def _merge_spans(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def load_verdicts(path: Path) -> dict[str, str]:
    """Read a verdict JSONL (``region_id`` + ``verdict``/``choice``)."""
    verdicts: dict[str, str] = {}
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        row = json.loads(line)
        region_id = row.get("region_id")
        verdict = row.get("verdict", row.get("choice"))
        if not region_id or not verdict:
            raise ValueError(f"{path}:{lineno}: row needs region_id and verdict")
        verdicts[str(region_id)] = str(verdict)
    return verdicts


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _cmd_align(args: argparse.Namespace) -> int:
    result = align(
        Path(args.pass1).read_text(encoding="utf-8"),
        Path(args.pass2).read_text(encoding="utf-8"),
        page_id=args.page_id,
        context=args.context,
        min_gap=args.min_gap,
        max_snap=args.max_snap,
    )
    _write_json(Path(args.out_record), result.to_record())
    if args.out_jsonl:
        out = Path(args.out_jsonl)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            for region in result.regions:
                fh.write(json.dumps(region.to_adjudication_row(), ensure_ascii=False) + "\n")
    print(
        f"{args.page_id}: agreement_ratio={result.agreement_ratio:.4f} "
        f"matched_chars={result.matched_chars} regions={len(result.regions)} "
        f"illegible_agreed={result.illegible_region_count} "
        f"pass1_chars={len(result.canon1)} pass2_chars={len(result.canon2)}"
    )
    if result.agreement_ratio < 0.70:
        print(
            "  WARNING: agreement below the plan's 70% stop rule — "
            "tighten the rubric and re-run this batch before mass transcription."
        )
    return 0


def _cmd_resolve(args: argparse.Namespace) -> int:
    record = json.loads(Path(args.record).read_text(encoding="utf-8"))
    verdicts = load_verdicts(Path(args.verdicts)) if args.verdicts else {}
    resolution = resolve(record, verdicts)
    silver_path = Path(args.out_silver)
    silver_path.parent.mkdir(parents=True, exist_ok=True)
    silver_path.write_text(resolution.silver, encoding="utf-8")
    _write_json(Path(args.out_mask), resolution.mask())
    if args.out_record:
        _write_json(Path(args.out_record), resolution.page_record())
    print(
        f"{resolution.page_id}: silver_chars={resolution.silver_chars} "
        f"uncertain_chars={resolution.uncertain_chars} "
        f"regions={resolution.region_count} "
        f"(pass1={resolution.regions_pass1} pass2={resolution.regions_pass2} "
        f"neither={resolution.regions_neither} unresolved={resolution.regions_unresolved})"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_align = subparsers.add_parser("align", help="align two blind passes for one page")
    p_align.add_argument("--page-id", required=True)
    p_align.add_argument("--pass1", required=True)
    p_align.add_argument("--pass2", required=True)
    p_align.add_argument("--out-record", required=True)
    p_align.add_argument("--out-jsonl", default=None, help="adjudication list for pass 3")
    p_align.add_argument("--context", type=int, default=DEFAULT_CONTEXT)
    p_align.add_argument("--min-gap", type=int, default=DEFAULT_MIN_GAP)
    p_align.add_argument("--max-snap", type=int, default=DEFAULT_MAX_SNAP)
    p_align.set_defaults(func=_cmd_align)

    p_resolve = subparsers.add_parser("resolve", help="apply pass-3 verdicts -> silver + mask")
    p_resolve.add_argument("--record", required=True)
    p_resolve.add_argument("--verdicts", default=None)
    p_resolve.add_argument("--out-silver", required=True)
    p_resolve.add_argument("--out-mask", required=True)
    p_resolve.add_argument("--out-record", default=None)
    p_resolve.set_defaults(func=_cmd_resolve)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
