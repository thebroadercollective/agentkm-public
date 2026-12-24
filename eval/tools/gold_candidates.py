#!/usr/bin/env python3
"""Gold-authoring candidate finder (Wave 6b Phase 2, T6).

A PRODUCTIVITY tool for humans/agents authoring retrieval gold (Phases 3/5):
a query plus judged spans ``{doc, char_start, char_end, grade}`` into a
reference text. It authors nothing (no queries, no grades) — it finds and
validates candidate PASSAGES so an author can judge them, guarding against
two failure modes that silently wreck the measurement:

1. **Ambiguous spans.** ``locate_span``/``AmbiguousSpanError``
   (``km.evalx.adapters_live_retrieval``) fail loud when a judged span's text
   occurs more than once in the canonical text — the judgment is then
   DROPPED by the live-retrieval adapter (OI-15 lost 7/10 visual queries to
   this on just 2 HTML docs). This module imports and reuses that exact
   uniqueness check rather than reimplementing it, applied self-referentially
   (a candidate is "ambiguous" iff its own text occurs more than once in the
   doc it was drawn from — the same doc a human would judge it against).
2. **Block-straddling spans.** km's canonical text inserts markdown
   structure and ``[[FIGURE ...]]`` / ``[[IMAGE: ...]]`` markers that a flat
   reference extraction does not carry. A span whose extent crosses one of
   these structural boundaries in the reference text (a blank line between
   paragraphs, a markdown heading line, a ``[[...]]`` marker line, or a
   horizontal rule) is a frame artifact waiting to happen, not real content —
   flag it before an author judges it.

It also surfaces **cross-doc equivalents**: near-duplicate passages in OTHER
reference-text docs, found by lexical n-gram (word-shingle) overlap over the
reference-text tree ONLY. This module never imports anything from
``km.retrieval``/``km.common.db``, never opens a database connection, and
never scores against the live system — asking the engine "what else is
relevant?" would make retrieval recall self-fulfilling, which is exactly the
blind-authoring independence this whole design exists to protect.

CLI:

    gold_candidates.py candidates <reference_file> --doc docs/<path>.md \\
        [--unit sentence|paragraph] [--drop-flagged] [--out FILE]

    gold_candidates.py cross-doc <reference_root_dir> \\
        [--glob '**/*.txt'] [--unit sentence|paragraph] \\
        [--shingle-size 6] [--threshold 0.6] [--out FILE]

The ``candidates`` CSV is emitted in the exact column shape ``km-eval gold
convert --suite retrieval`` consumes (``id,query,language,pair,doc,
char_start,char_end,grade`` — see ``km.evalx.goldtool._read_retrieval_csv``
and ``eval/gold/templates/retrieval.template.csv``), plus trailing
``unit,status,occurrence_count`` columns for the human author's review; extra
columns are ignored by the reader. ``query``/``language``/``pair``/``grade``
are left blank — this tool does not author gold, it only finds candidates.

Repo script, not part of the shipped ``km`` package (tests load it via
importlib, matching the ``eval/tools/`` convention). No network access
(NFR-1); pure file I/O plus the one reused function import.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TextIO

from km.evalx.adapters_live_retrieval import AmbiguousSpanError, locate_span

# ---------------------------------------------------------------------------
# block boundaries
# ---------------------------------------------------------------------------

#: A blank line (one or more) between paragraphs.
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n[ \t\n]*")
#: A markdown heading line ("# ...", "## ...", ...).
_HEADING_LINE_RE = re.compile(r"^[ \t]*#{1,6}[ \t]+.*$", re.MULTILINE)
#: A structural marker line, e.g. "[[FIGURE ...]]" / "[[IMAGE: ...]]".
_MARKER_LINE_RE = re.compile(r"^[ \t]*\[\[[A-Za-z][^\]\n]*\]\][ \t]*$", re.MULTILINE)
#: A horizontal rule ("---", "***", "___").
_RULE_LINE_RE = re.compile(r"^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$", re.MULTILINE)

_BOUNDARY_PATTERNS = (_BLANK_LINE_RE, _HEADING_LINE_RE, _MARKER_LINE_RE, _RULE_LINE_RE)


def block_boundaries(text: str) -> list[tuple[int, int]]:
    """Sorted, merged ``(start, end)`` spans in ``text`` treated as block
    separators: blank lines, markdown headings, ``[[...]]`` marker lines, and
    horizontal rules. A candidate span overlapping any of these is at risk of
    crossing structure km's canonicalizer would insert between what a flat
    reference extraction shows as contiguous text.
    """
    spans = [m.span() for pat in _BOUNDARY_PATTERNS for m in pat.finditer(text)]
    spans.sort()
    merged: list[tuple[int, int]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def straddles_block_boundary(text: str, char_start: int, char_end: int) -> bool:
    """True iff ``[char_start, char_end)`` overlaps any block-boundary span."""
    for b_start, b_end in block_boundaries(text):
        if b_start < char_end and char_start < b_end:
            return True
    return False


def content_blocks(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` spans of ``text`` NOT covered by a block boundary —
    the units candidates are generated within, so generated candidates never
    straddle a boundary by construction."""
    blocks: list[tuple[int, int]] = []
    pos = 0
    for s, e in block_boundaries(text):
        if s > pos:
            blocks.append((pos, s))
        pos = max(pos, e)
    if pos < len(text):
        blocks.append((pos, len(text)))
    return blocks


def _strip_span(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


# ---------------------------------------------------------------------------
# candidate classification (reuses locate_span / AmbiguousSpanError exactly)
# ---------------------------------------------------------------------------


class CandidateStatus(str, Enum):
    OK = "ok"
    AMBIGUOUS = "ambiguous"
    BLOCK_STRADDLE = "block_straddle"
    EMPTY = "empty"


@dataclass(frozen=True)
class Candidate:
    char_start: int
    char_end: int
    text: str
    unit: str
    status: CandidateStatus
    occurrence_count: int | None = None


def classify_span(
    full_text: str, char_start: int, char_end: int
) -> tuple[CandidateStatus, int | None]:
    """Classify one candidate span against its own doc text.

    Uniqueness uses the REAL ``locate_span``/``_count_occurrences`` semantics
    from ``km.evalx.adapters_live_retrieval`` (imported, not reimplemented),
    applied self-referentially: ``locate_span(full_text, span_text)`` is run
    on the SAME text the span was drawn from, so a unique verbatim hit is
    authoritative even if whitespace variants of it exist elsewhere in the
    doc — exactly the rule the live adapter uses when it later locates a
    gold judgment in canonical text.
    """
    span_text = full_text[char_start:char_end]
    if not span_text.strip():
        return CandidateStatus.EMPTY, None
    if straddles_block_boundary(full_text, char_start, char_end):
        return CandidateStatus.BLOCK_STRADDLE, None
    try:
        locate_span(full_text, span_text)
    except AmbiguousSpanError as exc:
        return CandidateStatus.AMBIGUOUS, exc.args[1]
    return CandidateStatus.OK, None


# ---------------------------------------------------------------------------
# candidate generation
# ---------------------------------------------------------------------------

#: Sentence-ish split: punctuation ending a sentence, followed by whitespace.
_SENT_BOUNDARY_RE = re.compile(r"(?<=[.!?…])\s+")

_UNITS = ("sentence", "paragraph")


def _sentence_spans(local_text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    start = 0
    for m in _SENT_BOUNDARY_RE.finditer(local_text):
        end = m.start()
        if end > start:
            spans.append((start, end))
        start = m.end()
    if start < len(local_text):
        spans.append((start, len(local_text)))
    return spans


def iter_candidates(text: str, *, unit: str = "sentence") -> list[Candidate]:
    """Emit candidate passages (with offsets into ``text``) as sentence- or
    paragraph-ish units, generated strictly within content blocks so they
    never straddle a block boundary by construction. Each candidate is
    classified (see :func:`classify_span`) so callers can flag/drop as
    needed — nothing is silently dropped here.
    """
    if unit not in _UNITS:
        raise ValueError(f"unknown unit {unit!r}; expected one of {_UNITS}")
    candidates: list[Candidate] = []
    for b_start, b_end in content_blocks(text):
        local_spans = (
            [(0, b_end - b_start)] if unit == "paragraph" else _sentence_spans(text[b_start:b_end])
        )
        for l_start, l_end in local_spans:
            g_start, g_end = _strip_span(text, b_start + l_start, b_start + l_end)
            if g_start >= g_end:
                continue
            status, occ = classify_span(text, g_start, g_end)
            candidates.append(Candidate(g_start, g_end, text[g_start:g_end], unit, status, occ))
    return candidates


# ---------------------------------------------------------------------------
# cross-doc equivalents (lexical shingle overlap — reference-text tree ONLY)
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"\w+", re.UNICODE)


def shingles(text: str, n: int = 6) -> set[str]:
    """Lowercased word n-grams of ``text``. Short texts (< n words) collapse
    to a single whole-text shingle rather than yielding nothing."""
    words = _WORD_RE.findall(text.lower())
    if not words:
        return set()
    if len(words) < n:
        return {" ".join(words)}
    return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / (len(a) + len(b) - inter)


@dataclass(frozen=True)
class CrossDocMatch:
    doc_a: str
    doc_b: str
    candidate_a: Candidate
    candidate_b: Candidate
    similarity: float


def find_cross_doc_equivalents(
    docs: dict[str, str],
    *,
    unit: str = "sentence",
    shingle_size: int = 6,
    threshold: float = 0.6,
) -> list[CrossDocMatch]:
    """Find near-equivalent candidate passages across DIFFERENT docs.

    ``docs`` is a plain ``{doc_id: text}`` mapping the caller reads straight
    off the reference-text tree — this function never touches
    ``km.retrieval``/``km.common.db``, never opens a DB connection, and never
    scores anything through the live system. Similarity is pure lexical
    word-shingle Jaccard overlap, computed only over candidates that are
    themselves ``OK`` (unique, non-straddling) in their own doc — comparing
    already-flagged candidates would just compound noise.

    An inverted shingle index limits comparisons to candidate pairs sharing
    at least one shingle, so this stays tractable well past the ~125-doc
    corpus scale named in the design rationale.
    """
    per_doc = {doc: iter_candidates(text, unit=unit) for doc, text in docs.items()}
    shingle_sets: dict[tuple[str, int], set[str]] = {}
    index: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for doc, cands in per_doc.items():
        for i, c in enumerate(cands):
            if c.status != CandidateStatus.OK:
                continue
            s = shingles(c.text, shingle_size)
            if not s:
                continue
            shingle_sets[(doc, i)] = s
            for sh in s:
                index[sh].append((doc, i))

    seen: set[frozenset[tuple[str, int]]] = set()
    matches: list[CrossDocMatch] = []
    for (doc, i), s in shingle_sets.items():
        others: set[tuple[str, int]] = set()
        for sh in s:
            for key in index[sh]:
                if key[0] != doc:
                    others.add(key)
        for odoc, oi in others:
            pair = frozenset({(doc, i), (odoc, oi)})
            if pair in seen:
                continue
            seen.add(pair)
            sim = _jaccard(s, shingle_sets[(odoc, oi)])
            if sim >= threshold:
                matches.append(CrossDocMatch(doc, odoc, per_doc[doc][i], per_doc[odoc][oi], sim))
    matches.sort(key=lambda m: -m.similarity)
    return matches


# ---------------------------------------------------------------------------
# CSV emission (round-trips through km.evalx.goldtool._read_retrieval_csv)
# ---------------------------------------------------------------------------

#: Exact column shape consumed by ``km-eval gold convert --suite retrieval``
#: (km.evalx.goldtool._RETRIEVAL_CSV_COLUMNS / retrieval.template.csv).
RETRIEVAL_CSV_COLUMNS = (
    "id",
    "query",
    "language",
    "pair",
    "doc",
    "char_start",
    "char_end",
    "grade",
)
#: Extra columns for the human author's review; the goldtool reader ignores
#: any column beyond the required set, so these round-trip harmlessly.
_EXTRA_COLUMNS = ("unit", "status", "occurrence_count")


def candidate_rows(
    candidates: list[Candidate], *, doc: str, id_prefix: str = "cand"
) -> list[dict[str, object]]:
    """``candidates`` -> CSV-row dicts, one id per candidate, query/language/
    pair/grade left blank for the human author to fill in."""
    rows: list[dict[str, object]] = []
    for idx, c in enumerate(candidates, start=1):
        rows.append(
            {
                "id": f"{id_prefix}-{idx:04d}",
                "query": "",
                "language": "",
                "pair": "",
                "doc": doc,
                "char_start": c.char_start,
                "char_end": c.char_end,
                "grade": "",
                "unit": c.unit,
                "status": c.status.value,
                "occurrence_count": c.occurrence_count if c.occurrence_count is not None else "",
            }
        )
    return rows


def write_candidate_csv(rows: list[dict[str, object]], stream: TextIO) -> None:
    writer = csv.DictWriter(stream, fieldnames=list(RETRIEVAL_CSV_COLUMNS) + list(_EXTRA_COLUMNS))
    writer.writeheader()
    for row in rows:
        writer.writerow(row)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _load_reference_tree(root: Path, pattern: str) -> dict[str, str]:
    docs: dict[str, str] = {}
    for path in sorted(root.glob(pattern)):
        if not path.is_file():
            continue
        try:
            docs[str(path.relative_to(root))] = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
    return docs


def _run_candidates(args: argparse.Namespace) -> int:
    text = args.reference_file.read_text(encoding="utf-8")
    doc = args.doc or args.reference_file.name
    cands = iter_candidates(text, unit=args.unit)
    if args.drop_flagged:
        cands = [c for c in cands if c.status == CandidateStatus.OK]
    rows = candidate_rows(cands, doc=doc, id_prefix=args.id_prefix)
    out_stream = args.out.open("w", encoding="utf-8", newline="") if args.out else sys.stdout
    try:
        write_candidate_csv(rows, out_stream)
    finally:
        if args.out:
            out_stream.close()
    flagged = sum(1 for c in cands if c.status != CandidateStatus.OK)
    print(f"# {len(cands)} candidates, {flagged} flagged", file=sys.stderr)
    return 0


def _run_cross_doc(args: argparse.Namespace) -> int:
    docs = _load_reference_tree(args.root, args.glob)
    matches = find_cross_doc_equivalents(
        docs, unit=args.unit, shingle_size=args.shingle_size, threshold=args.threshold
    )
    payload = [
        {
            "doc_a": m.doc_a,
            "doc_b": m.doc_b,
            "similarity": round(m.similarity, 4),
            "candidate_a": {
                "char_start": m.candidate_a.char_start,
                "char_end": m.candidate_a.char_end,
                "text": m.candidate_a.text,
            },
            "candidate_b": {
                "char_start": m.candidate_b.char_start,
                "char_end": m.candidate_b.char_end,
                "text": m.candidate_b.text,
            },
        }
        for m in matches
    ]
    out_stream = args.out.open("w", encoding="utf-8") if args.out else sys.stdout
    try:
        json.dump(payload, out_stream, indent=2, ensure_ascii=False)
        out_stream.write("\n")
    finally:
        if args.out:
            out_stream.close()
    print(f"# {len(matches)} cross-doc equivalents across {len(docs)} docs", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gold_candidates.py",
        description="Find + validate retrieval-gold candidate spans over a reference-text tree.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    cand = sub.add_parser(
        "candidates", help="Emit candidate gold-worksheet rows for one reference-text file."
    )
    cand.add_argument("reference_file", type=Path)
    cand.add_argument("--doc", default=None, help="doc column value (default: the file name)")
    cand.add_argument("--unit", choices=_UNITS, default="sentence")
    cand.add_argument(
        "--drop-flagged", action="store_true", help="omit ambiguous/straddling/empty candidates"
    )
    cand.add_argument("--id-prefix", default="cand")
    cand.add_argument("--out", type=Path, default=None, help="CSV output path (default: stdout)")
    cand.set_defaults(func=_run_candidates)

    cross = sub.add_parser(
        "cross-doc",
        help="Find near-equivalent candidate passages across a reference-text directory.",
    )
    cross.add_argument("root", type=Path)
    cross.add_argument("--glob", default="**/*.txt")
    cross.add_argument("--unit", choices=_UNITS, default="sentence")
    cross.add_argument("--shingle-size", type=int, default=6)
    cross.add_argument("--threshold", type=float, default=0.6)
    cross.add_argument("--out", type=Path, default=None, help="JSON output path (default: stdout)")
    cross.set_defaults(func=_run_cross_doc)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
