"""WHAT ONE PASSAGE SAYS OF TWO NAMES IT PUTS SIDE BY SIDE (lane L3b; DESIGN-KG r1.6 1.5.3): G-GLOSS (a name and its form
in another script, adjacent or in brackets), G-ACRO's DEFINITION pattern ("long form (short form)" or the reverse) and
G-RENAME (a rename cue between two names). The document itself states the link; code only finds where.

THE NAMES are the passage's NAMED mentions that have a subject row (km.entity_mentions: kinds, char_start, char_end). A
mention stores its FIRST place in the passage only, and the first place is often not the one in the bracket, so every place
of a located surface is looked for in the passage's own text, whitespace as INV.01's verifier reads it (any run of it
equals one space, C1 codepoints included). Pure functions over what :func:`load` read; no model."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise
from typing import Final

from sqlalchemy import Connection, text

from km.common.lang import Script
from km.graph.link import data
from km.graph.link.generators.names import is_short_form_of, name_script
from km.graph.link.generators.sides import Proposal

__all__ = ["MentionAt", "Passage", "load", "propose"]


@dataclass(frozen=True)
class MentionAt:
    entity_id: uuid.UUID
    surface: str


@dataclass(frozen=True)
class Passage:
    chunk_id: uuid.UUID
    language: str
    text: str
    mentions: tuple[MentionAt, ...]


@dataclass(frozen=True)
class _Place:
    start: int
    end: int
    mention: MentionAt


_PASSAGES_SQL = text(
    "SELECT c.chunk_id, c.language, c.text,"
    ' array_agg(m.entity_id ORDER BY m.surface COLLATE "C") AS entity_ids,'
    ' array_agg(m.surface ORDER BY m.surface COLLATE "C") AS surfaces'
    " FROM km.chunks c JOIN km.entity_mentions m ON m.chunk_id = c.chunk_id"
    " WHERE c.doc_id = :doc AND m.entity_id IS NOT NULL AND 'named' = ANY(m.kinds) AND m.match_count > 0"
    ' GROUP BY c.chunk_id HAVING count(*) >= 2 ORDER BY c.chunk_id::text COLLATE "C"'
)


def load(conn: Connection, doc_id: uuid.UUID) -> list[Passage]:
    """The document's passages that name two things or more."""
    return [
        Passage(
            r.chunk_id,
            r.language,
            r.text,
            tuple(MentionAt(e, s) for e, s in zip(r.entity_ids, r.surfaces, strict=True)),
        )
        for r in conn.execute(_PASSAGES_SQL, {"doc": doc_id})
    ]


def _places(p: Passage) -> list[_Place]:
    """Every place of every mention, whole words only, a place inside a longer name's left out; in reading order."""
    found: list[_Place] = []
    for m in p.mentions:
        words = m.surface.split()
        if not words:
            continue
        pattern = r"\s+".join(map(re.escape, words))
        for hit in re.finditer(pattern, p.text):
            before, after = p.text[: hit.start()][-1:], p.text[hit.end() :][:1]
            if not (_glued(before, m.surface[0]) or _glued(m.surface[-1], after)):
                found.append(_Place(hit.start(), hit.end(), m))
    found.sort(key=lambda x: (x.start, -x.end, str(x.mention.entity_id)))
    out: list[_Place] = []
    for x in found:
        if out and x.start < out[-1].end:
            continue
        out.append(x)
    return out


def _glued(left: str, right: str) -> bool:
    """Two characters of one word. A change between Han and another script is a word's edge: Han is written unspaced."""
    if not (left and right and left.isalnum() and right.isalnum()):
        return False
    han = [name_script(c) is Script.HAN for c in (left, right)]
    return not any(han)


_OPEN: Final = r"[(\[（【]"
_QUOTE: Final = r"[\"'«»“”„‘’「」『』]?"
_SEPARATOR = re.compile(r"\s*[,;/،，；、]\s*")
#: Two names with nothing between them but a space or a slash.
_ADJACENT = re.compile(r"\s*(?:[/|]\s*)?")
_SENTENCE_END = re.compile(r"[!?。！？؟]|[.…](?=\s|$)")
#: The longest text a rename cue may stand in between the two names.
_RENAME_GAP: Final = 60


def _alternatives(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(set(words), key=lambda w: (-len(w), w)))


@lru_cache(maxsize=64)
def _opening(words: tuple[str, ...], *, bracket: bool) -> re.Pattern[str]:
    """The text between a name and what the passage introduces after it: an opening bracket, then one of ``words`` or
    nothing; without a bracket the word is required."""
    cue = _alternatives(words) or r"(?!)"
    tail = rf"\s*{_QUOTE}\s*"
    if bracket:
        return re.compile(
            rf"{_QUOTE}\s*{_OPEN}\s*(?P<cue>(?:{cue})\s*[.:：—–-]*)?{tail}", re.IGNORECASE
        )
    return re.compile(
        rf"{_QUOTE}\s*[,，،:：—–-]?\s*(?P<cue>(?:{cue}))\s*[.:：—–-]*{tail}", re.IGNORECASE
    )


def _introduced(
    p: Passage, places: list[_Place], i: int, words: tuple[str, ...]
) -> Iterator[tuple[_Place, bool]]:
    """What the passage introduces right after place ``i`` in a bracket: the first name in it, and a second one after a
    separator ("X (Y, Z)"). Yields (place, was it introduced by one of ``words``)."""
    here = places[i]
    if i + 1 == len(places):
        return
    first = places[i + 1]
    m = _opening(words, bracket=True).fullmatch(p.text[here.end : first.start])
    if m is None:
        return
    cued = bool(m.group("cue"))
    yield first, cued
    if i + 2 < len(places):
        second = places[i + 2]
        if _SEPARATOR.fullmatch(p.text[first.end : second.start]):
            yield second, False


def _renamed(gap: str, language: str) -> bool:
    cues = data.RENAME_CUES.get(language, ())
    if not cues or len(gap) > _RENAME_GAP:
        return False
    cue = _alternatives(cues)
    if language != "zh":  # whole words; an abbreviated cue keeps its stop ("бывш.")
        cue = rf"(?<![^\W_])(?:{cue})(?![^\W_])\.?"
    rest, n = re.subn(cue, " ", gap, flags=re.IGNORECASE)
    return n > 0 and _SENTENCE_END.search(rest) is None


def _proposal(generator: str, p: Passage, a: _Place, b: _Place, score: float) -> Proposal:
    return Proposal(
        generator=generator,
        query=a.mention.entity_id,
        other=b.mention.entity_id,
        score=score,
        chunk_ids=frozenset({p.chunk_id}),
        mention_keys=frozenset({(p.chunk_id, a.mention.surface), (p.chunk_id, b.mention.surface)}),
        spans=frozenset({(str(p.chunk_id), min(a.start, b.start), max(a.end, b.end))}),
    )


def propose(p: Passage) -> Iterator[Proposal]:
    """Every pair this passage itself puts together, by its generator. A pair of one subject row is none."""
    places = _places(p)
    tags, short_cues = data.GLOSS_TAGS.get(p.language, ()), data.SHORT_FORM_CUES.get(p.language, ())
    for i, a in enumerate(places):
        sa = a.mention.surface
        for b, _cued in _introduced(p, places, i, tags):
            if _other_script(sa, b.mention.surface) and a.mention.entity_id != b.mention.entity_id:
                yield _proposal("g_gloss", p, a, b, 1.0)
        for b, cued in _introduced(p, places, i, short_cues):
            yield from _definition(p, a, b, cued=cued)
    for a, b in pairwise(places):
        if a.mention.entity_id == b.mention.entity_id:
            continue
        gap = p.text[a.end : b.start]
        if _ADJACENT.fullmatch(gap) and _other_script(a.mention.surface, b.mention.surface):
            yield _proposal("g_gloss", p, a, b, 0.5)
        if _opening(short_cues, bracket=False).fullmatch(gap):
            yield from _definition(p, a, b, cued=True)
        if _renamed(gap, p.language):
            yield _proposal("g_rename", p, a, b, 1.0)


def _other_script(x: str, y: str) -> bool:
    sx, sy = name_script(x), name_script(y)
    return sx is not sy and Script.OTHER not in (sx, sy)


def _definition(p: Passage, a: _Place, b: _Place, *, cued: bool) -> Iterator[Proposal]:
    if a.mention.entity_id == b.mention.entity_id or _other_script(
        a.mention.surface, b.mention.surface
    ):
        return
    x, y = a.mention.surface, b.mention.surface
    if is_short_form_of(y, x, p.language, cued=cued) or is_short_form_of(
        x, y, p.language, cued=False
    ):
        yield _proposal("g_acro", p, a, b, 1.0)
