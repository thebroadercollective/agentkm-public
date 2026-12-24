"""The blind per-chunk view (construct (1), C1: chunk order, whitespace and numbering must not move the score).

A view is ONE question and ONE passage. It carries no rank, rerank score, document, chunk id, citation number, arm or
repeat, so nothing but the two texts can reach the judge. Both texts are NFC-normalised and every run of whitespace,
control characters (C0 and C1) and zero-width marks becomes one space; the view id hashes the normalised pair, so a
passage that differs only in whitespace is the SAME view (one judgement, one cache key), and the same (question,
passage) pair in the real arm and in the planted arm is judged once per cache namespace.

KNOWN LIMIT (review r1, finding 11): because every newline becomes a space, a table, a list or a display formula
reaches the judge as ONE line, which is not what the composer is given. The kit does not hide this: it counts the
passages with line structure (:func:`has_line_structure`) at plan time and attributes the judge's ladder
disagreements by it in the judge-side C1 file, so a judge that under-grades flattened tables shows up as a count.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

#: A changed view is a new instrument: the version is part of every view id.
VIEW_VERSION = "ctxrel-view-v1"

#: Unicode whitespace (``\s`` covers NBSP, U+0085, U+2028/9), the C0 and C1 control blocks, and the zero-width marks.
_WS = re.compile(r"[\s\x00-\x1f\x7f-\x9f​⁠﻿]+")


def canonical_json(obj: Any) -> str:
    """Key-sorted, compact, UTF-8 JSON."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


#: a line that is a table row (a leading pipe, a cell separator between two cells, a tab) or a list item
_STRUCT_LINE = re.compile(r"^\s*(?:\||[-*\u2022\u2013]\s+\S|\d+[.)]\s+\S)|\S[ ]*\|[ ]*\S|\S\t+\S")
_LINE_BREAK = re.compile(r"\r\n|[\n\r\u0085\u2028\u2029]")


def has_line_structure(text: str) -> bool:
    """True when the RAW passage has at least two lines that are table rows or list items — structure that
    :func:`normalise` flattens into one line before the judge sees it. Counted, never used to change a view."""
    lines = [ln for ln in _LINE_BREAK.split(text or "") if ln.strip()]
    return sum(1 for ln in lines if _STRUCT_LINE.search(ln)) >= 2


def normalise(text: str) -> str:
    """NFC, then every whitespace / control / zero-width run to one space, stripped."""
    return _WS.sub(" ", unicodedata.normalize("NFC", text or "")).strip()


@dataclass(frozen=True)
class ChunkView:
    """What the judge sees of one kept chunk: the question and the passage, nothing else."""

    view_id: str
    question: str
    passage: str


def chunk_view(question: str, passage: str) -> ChunkView:
    """The view of one (question, passage) pair. An empty passage is a POOL defect (the OI-341 rubric: reported,
    never silently graded 0), so it is refused here and counted by the scorer."""
    q, p = normalise(question), normalise(passage)
    if not q:
        raise ValueError("empty question")
    if not p:
        raise ValueError("empty passage")
    return ChunkView(
        view_id=sha256_text(canonical_json([VIEW_VERSION, q, p])), question=q, passage=p
    )
