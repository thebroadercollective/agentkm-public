"""THE MENTION WRITER (DESIGN-KG r1.6 1.3 MENTIONS AND THE ENTITY-TO-PASSAGE MAP; CONTRACT-K3 3.2 THE MENTION ROW, 3.8 THE
ALIAS RULE; INV.01). Lane L2's: resolve writes the claim subjects and the listed-only surfaces of a document, relate its
relation ends, each in its own stage transaction with the facts, and only while [graph].enabled is on (with the lever off
no mention row is written: today's behaviour).

ONE ROW PER (chunk, surface). The surface is the CLEANED surface (km.claims.entity_lint.clean_mint_surface), the spelling
every mint site, plan key and alias row of resolve and relate already uses, so the mention, its alias row and its
replay address (km.graph.contract.replay: the founding mention key) name one string. Its marks (kinds, coarse types,
passes) are the UNION over every staged entity record of that surface in that chunk (two records survive for one surface
when the xp2a passes disagree on kind or type); ``n_records`` counts them (1 where only a fact or a relation names it).

THE SPAN (1.3 THE SPAN; INV.01). Extraction lists a surface without offsets. :func:`locate` finds it in the chunk's text
(km.chunks.text, so the offsets are CHUNK-LOCAL, as every reader of the table takes them): the exact string first; else
the same match with every whitespace run collapsed to one space on both sides, where whitespace is EVERY code point Python
reads as such (``str.isspace``: the C1 control NEL U+0085, the C0 separators U+001C .. U+001F, NBSP, U+1680, U+2000 ..
U+200A, U+2028, U+2029, U+202F, U+205F, U+3000), which is the class clean_mint_surface collapses and the quote locator of
extract uses (km.claims.extract._ws_insensitive_locate): one class on both sides, so a surface the cleaner collapsed is
found where the text keeps its own run. The FIRST match and the COUNT of matches are stored; an unlocated surface keeps
NULL offsets and a count of 0. Deterministic: no locale, no model, no clock.

LISTED-ONLY (1.3 THE LISTED-ONLY CASE; BR-M (a)): a surface the chunk's entity list names that is no fact's subject and no
relation's end in that chunk gets a row with NO subject row (entity_id NULL) and its name key. Who it belongs to is
decided in ONE place, km.graph.subjects.listed (OI-1349): it goes to the ONLY live holder of its key, by a token, and is
given back when the key has another ("it gains standing when a document states a fact about it" keeps its earlier
passages). It keeps its source 'listed_only' (it still carries no fact in its own passage).

THE NAMED OUTCOMES (CONTRACT-K3 3.2): a surface or key over the keyed-text bound (vocab.SURFACE_TOO_LONG) and a surface
whose key is empty (vocab.EMPTY_NAME_KEY) get NO mention row; they are COUNTED. Their alias row (resolve / relate) keeps
name_key NULL.

Ids, keys and counts only leave this module (LANE.09); no text is logged.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import Connection, text

from km.claims.entity_lint import clean_mint_surface
from km.graph.contract.fragments import UPSERT_MENTION_SQL
from km.graph.contract.name_key import name_key
from km.graph.contract.rows import MentionRow, fits_index
from km.graph.contract.vocab import EMPTY_NAME_KEY, SURFACE_TOO_LONG

__all__ = [
    "CLAIM_SUBJECT",
    "LISTED_ONLY",
    "RELATION_END",
    "Found",
    "collect",
    "key_of",
    "locate",
    "write_mentions",
]

CLAIM_SUBJECT: Final = "claim_subject"
RELATION_END: Final = "relation_end"
LISTED_ONLY: Final = "listed_only"


# ------------------------------------------------------------------------------------------------------------ the span


def _collapsed(s: str) -> tuple[str, list[int]]:
    """``s`` with every whitespace run (str.isspace, C1 included) as ONE space and leading / trailing runs dropped, and,
    for each character kept, its index in ``s``."""
    out: list[str] = []
    index: list[int] = []
    pending = False
    for i, ch in enumerate(s):
        if ch.isspace():
            pending = bool(out)
            continue
        if pending:
            out.append(" ")
            index.append(i)
            pending = False
        out.append(ch)
        index.append(i)
    return "".join(out), index


def locate(chunk_text: str, surface: str) -> tuple[int | None, int | None, int]:
    """(char_start, char_end, match count) of ``surface`` in ``chunk_text``, chunk-local (see the module text). The exact
    string first; else the whitespace-collapsed match, its first hit mapped back to the text (the span then starts and
    ends on a non-space character of the text). (None, None, 0) when neither finds it."""
    if not surface or not chunk_text:
        return None, None, 0
    n = chunk_text.count(surface)
    if n:
        start = chunk_text.find(surface)
        return start, start + len(surface), n
    needle = " ".join(surface.split())
    if not needle:
        return None, None, 0
    norm, index = _collapsed(chunk_text)
    n = norm.count(needle)
    if not n:
        return None, None, 0
    first = norm.find(needle)
    return index[first], index[first + len(needle) - 1] + 1, n


# ------------------------------------------------------------------------------------------------- what a chunk names


def key_of(surface: str) -> tuple[str, str | None]:
    """(the cleaned surface, its name key) or (cleaned, None) for a NAMED OUTCOME (the key empty, or either over the
    keyed-text bound): such a surface gets no mention row, and its alias row keeps name_key NULL."""
    s = clean_mint_surface(surface or "")
    k = name_key(s) if s else ""
    if not k or not fits_index(s, k):
        return s, None
    return s, k


def outcome_of(surface: str) -> str | None:
    """The NAMED OUTCOME label of a surface (vocab.EMPTY_NAME_KEY / vocab.SURFACE_TOO_LONG), or None."""
    s = clean_mint_surface(surface or "")
    k = name_key(s) if s else ""
    if not k:
        return EMPTY_NAME_KEY
    if not fits_index(s, k):
        return SURFACE_TOO_LONG
    return None


@dataclass
class _Marks:
    kinds: set[str] = field(default_factory=set)
    coarse_types: set[str] = field(default_factory=set)
    passes: set[int] = field(default_factory=set)
    n_records: int = 0


def _marks(payload: Mapping[str, Any]) -> dict[str, _Marks]:
    """cleaned surface -> the union of the chunk's entity records' marks (kind, coarse type, passes)."""
    out: dict[str, _Marks] = {}
    for e in payload.get("entities") or []:
        s = clean_mint_surface(e.get("surface") or "")
        if not s:
            continue
        m = out.setdefault(s, _Marks())
        m.n_records += 1
        kind = e.get("kind")
        if isinstance(kind, str) and kind:
            m.kinds.add(kind)
        ct = e.get("coarse_type")
        if isinstance(ct, str) and ct:
            m.coarse_types.add(ct)
        for p in e.get("passes") or []:
            if isinstance(p, int) and not isinstance(p, bool):
                m.passes.add(p)
    return out


def _relation_ends(payload: Mapping[str, Any]) -> set[str]:
    """The cleaned ends of the chunk's relations that relate keeps (a valid predicate, two different keys): the
    surfaces relate writes as relation ends."""
    from km.claims.relate import VALID_PREDICATES, same_key_self_loop  # relate imports this package

    out: set[str] = set()
    for r in payload.get("relations") or []:
        if r.get("predicate") not in VALID_PREDICATES:
            continue
        a = clean_mint_surface(r.get("subj_surface") or "")
        b = clean_mint_surface(r.get("obj_surface") or "")
        if not a or not b or same_key_self_loop(a, b):
            continue
        out.update((a, b))
    return out


@dataclass(frozen=True)
class Found:
    """One surface of one chunk, before its subject row is known: the row :func:`write_mentions` writes once it is.
    ``plan_key`` is the (cleaned surface casefold, language) key resolve and relate plan by, with the part of a split
    name third (``part``, set by the caller)."""

    chunk_id: uuid.UUID
    surface: str
    language: str
    name_key: str
    source: str
    kinds: tuple[str, ...]
    coarse_types: tuple[str, ...]
    passes: tuple[int, ...]
    n_records: int
    #: OI-1301: the part of a name the document types on two sides (km.graph.subjects.road THE TYPE SPLIT); '' otherwise
    part: str = ""

    @property
    def plan_key(self) -> tuple[str, ...]:
        pk = (self.surface.casefold(), self.language)
        return (*pk, self.part) if self.part else pk


def collect(
    staged: Iterable[tuple[uuid.UUID, Mapping[str, Any]]],
    *,
    chunk_language: Mapping[uuid.UUID, str],
    source: str,
    counts: Counter[str] | None = None,
) -> list[Found]:
    """The surfaces of ``staged`` (chunk id, payload) of ONE source, in chunk then surface order:

    * CLAIM_SUBJECT (resolve): every fact's subject, in the FACT's language (the plan key resolve binds it by);
    * LISTED_ONLY (resolve): every surface of the entity list that is no fact's subject and no relation's end in its
      chunk, in the chunk's language;
    * RELATION_END (relate): every end of a relation relate keeps that is no fact's subject in its chunk (that row is
      resolve's, the stronger source), in the chunk's language (the plan key relate binds it by).

    A surface whose key is empty or over the bound is left out and counted in ``counts`` under its outcome label."""
    if source not in (CLAIM_SUBJECT, LISTED_ONLY, RELATION_END):
        raise ValueError("collect: one of the three mention sources")
    out: list[Found] = []
    for chunk_id, payload in staged:
        lang_c = chunk_language.get(chunk_id) or "und"
        marks = _marks(payload)
        subjects: dict[str, str] = {}
        for c in payload.get("claims") or []:
            s = clean_mint_surface(c.get("entity_surface") or "")
            if s:
                subjects.setdefault(s, c.get("language") or lang_c)
        if source == CLAIM_SUBJECT:
            wanted = sorted(subjects.items())
        elif source == RELATION_END:
            wanted = sorted((s, lang_c) for s in _relation_ends(payload) if s not in subjects)
        else:
            ends = _relation_ends(payload)
            wanted = sorted((s, lang_c) for s in marks if s not in subjects and s not in ends)
        for s, lang in wanted:
            label = outcome_of(s)
            if label is not None:
                if counts is not None:
                    counts[label] += 1
                continue
            m = marks.get(s, _Marks())
            out.append(
                Found(
                    chunk_id=chunk_id,
                    surface=s,
                    language=lang,
                    name_key=name_key(s),
                    source=source,
                    kinds=tuple(sorted(m.kinds)),
                    coarse_types=tuple(sorted(m.coarse_types)),
                    passes=tuple(sorted(m.passes)),
                    n_records=max(1, m.n_records),
                )
            )
    return out


# ------------------------------------------------------------------------------------------------------------ writing

_CHUNK_TEXT_SQL = text(
    "SELECT chunk_id, text FROM km.chunks WHERE chunk_id = ANY(CAST(:ids AS uuid[]))"
)


def write_mentions(
    conn: Connection,
    doc_id: uuid.UUID,
    found: Iterable[Found],
    entity_of: Mapping[tuple[str, ...], uuid.UUID | None],
) -> int:
    """Write the rows of ``found`` through the contract's upsert (UPSERT_MENTION_SQL, CONTRACT-K3 3.2), in the caller's
    transaction, in (chunk id, surface) order. ``entity_of``: plan key -> the subject row it was bound to (None for a
    listed-only surface). A bound source with no subject row in ``entity_of`` is a defect: KeyError. Returns the rows
    written."""
    rows = sorted(found, key=lambda f: (str(f.chunk_id), f.surface))
    if not rows:
        return 0
    texts = {
        r.chunk_id: r.text or ""
        for r in conn.execute(_CHUNK_TEXT_SQL, {"ids": sorted({f.chunk_id for f in rows}, key=str)})
    }
    for f in rows:
        entity_id = None if f.source == LISTED_ONLY else entity_of[f.plan_key]
        start, end, n = locate(texts.get(f.chunk_id, ""), f.surface)
        row = MentionRow(
            chunk_id=f.chunk_id,
            surface=f.surface,
            doc_id=doc_id,
            language=f.language,
            name_key=f.name_key,
            source=f.source,
            entity_id=entity_id,
            kinds=f.kinds,
            coarse_types=f.coarse_types,
            passes=f.passes,
            n_records=f.n_records,
            char_start=start,
            char_end=end,
            match_count=n,
        )
        conn.execute(text(UPSERT_MENTION_SQL), row.params())
    return len(rows)
