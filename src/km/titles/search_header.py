"""The search header's TEXT: a passage's document title and section path, for the SEARCH MODELS only (OI-1156).

A passage such as "The limit is 5 bar" does not say which machine it is about; its document's title and its section
heading do. This module builds that one short line or two WITHOUT a model, from what ingest already stores. The levers
and the record of what the index was made with are in :mod:`km.common.search_header`.

DISPLAY TITLES ARE DISPLAY TEXT (R-145-79, R-147-10), with two exceptions the owner ruled: the embedding model reads
them (R-147-344), and the reranker may in a test (R-147-345). This module is the one door. It gives the embed stage a
:class:`DocumentHeaders` that hides the title, and the reranker's callers the finished texts. The header is never stored
in ``chunks.text``, never shown, never cited and never read by extraction: a span always resolves to the passage alone
(INV.01). tests/unit/titles/test_static_pin.py pins who may take what from here.

THE HEADER is ``title`` on one line and ``section > subsection`` on the next, in the document's own words and language
(no label words: they would be the same foreign words on every passage).

* title: ``documents.display_title`` (taken from the document itself, never generated: ``km.titles``), else the file
  name with its extension cut and ``_``/``.`` read as spaces. Either is dropped when its shape is unusable
  (``km.titles.text.classify``: a hash, "scan 1", OCR debris, too short, too long), so a passage of an unnamed scan
  gets its section alone, or no header.
* section: ``chunks.section_path``; every heading passes the same shape test (an OCR page's garbled heading is
  dropped), and a heading that repeats the title is named once.
* what the passage already says in its opening lines is not said again (the first passage of a document carries its
  title, the first of a section its heading).
* length: at most ``max_width`` columns, a wide (CJK) character counting two, so the token cost is about the same in
  every script. The title may take half when there is a section; of a long path the DEEPEST headings are kept.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.titles.text import classify, filename_candidate, key, norm, strip_cf

SECTION_SEP = " > "
#: How much of the passage's opening counts as "the passage already says it", and the shortest name (in columns) that
#: is looked for there: keys carry no spaces, so a short one ("LED") would be found inside another word ("called").
_HEAD_CHARS = 400
_SAID_MIN_WIDTH = 8
#: Markup a heading or title carries that no reader sees: heading anchors, the pilcrow, emphasis and code marks.
_MARKUP = re.compile(r"\{#[^}]*\}|[¶`]|\*\*")
#: A title field that holds the path of the file it was made from says nothing a reader would ask for.
_PATHLIKE = re.compile(r"^[A-Za-z]:[\\/]|[\\/][^\\/ ]+\.[A-Za-z0-9]{2,5}$")


def _char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _width(s: str) -> int:
    return sum(map(_char_width, s))


def _cut(s: str, limit: int) -> str:
    """``s`` cut to ``limit`` columns, at a space when one is near the end (a CJK title has none: cut where it falls)."""
    used = 0
    for i, ch in enumerate(s):
        used += _char_width(ch)
        if used > limit:
            head = s[:i]
            space = head.rfind(" ")
            return head[:space] if space >= len(head) // 2 else head
    return s


def _usable(raw: str | None) -> str:
    value = norm(_MARKUP.sub("", strip_cf(raw or "")))
    return value if classify(value) is None else ""


def document_title(display_title: str | None, filename: str | None) -> str:
    """The document's name for a header: its own title, else a usable file name, else ''."""
    own = "" if _PATHLIKE.search(display_title or "") else _usable(display_title)
    return own or _usable(filename_candidate(filename or ""))


def build_header(title: str, section_path: str | None, passage: str, *, max_width: int) -> str:
    """The header of one passage ('' = none). ``title`` is :func:`document_title`'s. Pure and deterministic: the same
    document gives the same headers alone or in any batch."""
    said = key(passage[:_HEAD_CHARS])
    seen: set[str] = set()

    def new(value: str) -> bool:
        k = key(value)
        if not k or k in seen or (_width(k) >= _SAID_MIN_WIDTH and k in said):
            return False
        seen.add(k)
        return True

    first = title if title and new(title) else ""
    headings = [h for h in map(_usable, (section_path or "").split(SECTION_SEP)) if h and new(h)]
    if first:
        first = _cut(first, max_width // 2 if headings else max_width)
    left = max_width - _width(first)
    kept: list[str] = []
    for h in reversed(headings):  # the deepest heading says most about the passage
        need = _width(h) + (len(SECTION_SEP) if kept else 0)
        if need > left:
            if not kept:
                kept.append(_cut(h, left))
            break
        kept.append(h)
        left -= need
    section = SECTION_SEP.join(reversed(kept))
    return "\n".join(p for p in (first, section) if p)


def with_header(header: str, body: str) -> str:
    """The search model's input: ``body`` itself when there is no header."""
    return f"{header}\n\n{body}" if header else body


@dataclass(frozen=True)
class DocumentHeaders:
    """One stored document's headers for the embed stage. The title stays inside (never an attribute a caller reads,
    never in a repr): :meth:`put` gives the embedder's input, nothing else."""

    max_width: int
    _title: str = field(repr=False)
    _sections: Mapping[UUID, str | None] = field(repr=False)

    def put(self, chunk_id: UUID, body: str) -> str:
        """``body`` with its passage's header in front (``body`` itself when there is none)."""
        header = build_header(
            self._title, self._sections.get(chunk_id), body, max_width=self.max_width
        )
        return with_header(header, body)


def read_document_headers(conn: Connection, doc_id: Any, *, max_width: int) -> DocumentHeaders:
    """The headers of one stored document, from its own rows only."""
    row = conn.execute(
        text("SELECT display_title, filename FROM km.documents WHERE doc_id = :d"), {"d": doc_id}
    ).one()
    sections = conn.execute(
        text("SELECT chunk_id, section_path FROM km.chunks WHERE doc_id = :d"), {"d": doc_id}
    ).all()
    return DocumentHeaders(
        max_width=max_width,
        _title=document_title(row.display_title, row.filename),
        _sections={r.chunk_id: r.section_path for r in sections},
    )


def with_search_headers(
    conn: Connection, texts_by_id: dict[UUID, str], *, max_width: int
) -> dict[UUID, str]:
    """``[search_header].rerank``: each passage with its header in front, for the reranker's input only (the passage an
    answer reads, shows and cites is ``chunks.text``). PK-bounded by the pool."""
    if not texts_by_id:
        return {}
    rows = conn.execute(
        text(
            "SELECT c.chunk_id, c.section_path, d.display_title, d.filename"
            "  FROM km.chunks c JOIN km.documents d USING (doc_id) WHERE c.chunk_id = ANY(:ids)"
        ),
        {"ids": list(texts_by_id)},
    ).all()
    out = dict(texts_by_id)
    for r in rows:
        title = document_title(r.display_title, r.filename)
        body = texts_by_id[r.chunk_id]
        out[r.chunk_id] = with_header(
            build_header(title, r.section_path, body, max_width=max_width), body
        )
    return out
