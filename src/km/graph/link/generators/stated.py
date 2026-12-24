"""Nearby naming cues propose; only a closed, affirmative frame can support a decision.

Re-locate every surface (including unbound mentions) in the chunk, with the same whitespace
and word boundaries as the passage generators. No stored generator or quoted substring is proof.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise

from sqlalchemy import Connection, text

from km.graph.link import data
from km.graph.link.generators.passages import _alternatives, _glued
from km.graph.link.generators.sides import Proposal

Mark = tuple[uuid.UUID | None, str]


@dataclass(frozen=True)
class Place:
    entity: uuid.UUID | None
    surface: str
    start: int
    end: int
    unique: bool


@dataclass(frozen=True)
class Link:
    a: uuid.UUID
    b: uuid.UUID
    start: int
    end: int
    names: tuple[str, str]
    generator: str
    affirmative: bool


def places(body: str, marks: Iterable[Mark]) -> list[Place]:
    """Keep overlapping and unbound marks: either can invalidate a neighbour or its anchor."""
    out = []
    for entity, surface in marks:
        words = surface.split()
        if not words:
            continue
        pattern = r"\s+".join(map(re.escape, words))
        matches = [
            m
            for m in re.finditer(pattern, body)
            if not _glued(body[max(0, m.start() - 1) : m.start()], words[0][0])
            and not _glued(words[-1][-1], body[m.end() : m.end() + 1])
        ]
        out.extend(Place(entity, surface, m.start(), m.end(), len(matches) == 1) for m in matches)
    return sorted(out, key=lambda p: (p.start, -p.end, p.surface))


# Affirmative middle phrases only. In particular not a predecessor, an active
# transitive 'renamed', or a bare 'former'. Other vocabulary remains proposal-only.
_RENAME = {
    "en": (
        "formerly",
        "formerly known as",
        "previously known as",
        "previously called",
        "previously named",
        "originally named",
        "originally called",
        "now known as",
        "now called",
        "changed its name to",
        "was renamed",
        "was renamed to",
        "is now known as",
    ),
    "ru": (
        "ранее",
        "прежнее название",
        "прежнее наименование",
        "старое название",
        "ныне",
        "переименован в",
        "переименована в",
        "переименовано в",
    ),
    "es": (
        "antes llamado",
        "antes llamada",
        "anteriormente",
        "antiguamente",
        "antiguo nombre",
        "pasó a llamarse",
        "cambió su nombre a",
    ),
    "zh": (
        "原名",
        "曾用名",
        "旧名",
        "旧称",
        "原称",
        "曾称",
        "更名为",
        "改名为",
        "改称",
        "现名",
        "现称",
    ),
    # NEEDS NATIVE CHECK (fa): bracket or comma frames only, never free adjacency.
    "fa": ("نام سابق", "نام پیشین", "نام قدیم", "با نام سابق"),
    "de": ("ehemals", "vormals", "früher", "früher bekannt als"),
}
_END = re.compile(r"[!?。！？؟;；]|[.…](?=\s|$)")
_CLOSE = {"(": ")", "[": "]", "（": "）", "【": "】"}


@lru_cache(maxsize=32)
def _cues(lang: str) -> tuple[tuple[str, re.Pattern[str]], ...]:
    result = []
    for tag, words in (
        ("g_rename", data.RENAME_CUES),
        ("g_acro", data.SHORT_FORM_CUES),
        ("g_gloss", data.GLOSS_TAGS),
    ):
        phrases = words.get(lang, ())
        if tag == "g_rename":
            phrases += _RENAME.get(lang, ())
        if not phrases:
            continue
        alternatives = _alternatives(phrases)
        if lang != "zh":
            alternatives = rf"(?<!\w)(?:{alternatives})(?!\w)"
        result.append((tag, re.compile(alternatives, re.I)))
    return tuple(result)


def _frame(
    body: str, a: Place, b: Place, lang: str, tag: str, gap: str, cue: re.Match[str]
) -> int | None:
    """Both edges closed; do not look past a prefix to find a plausible affirmative substring."""
    if not a.unique or not b.unique or lang not in _RENAME:
        return None
    if tag == "g_rename" and cue[0].casefold() not in _RENAME[lang]:
        return None
    if _END.split(body[: a.start])[-1].strip():
        return None
    before, after = gap[: cue.start()].strip(), gap[cue.end() :].strip()
    bracket = _CLOSE.get(before)
    if not bracket and (before not in ("", ",", "،", "，") or (lang == "fa" and not before)):
        return None
    if after not in ("", ":", "：", "—", "–"):
        return None
    end = b.end
    if bracket:
        closing = re.match(r"\s*" + re.escape(bracket), body[end:])
        if not closing:
            return None
        end += closing.end()
    tail = body[end:].lstrip()
    return end if not tail or re.match(r"(?:\.(?:\s|$)|。)", tail) else None


def links(body: str, lang: str, marks: Iterable[Mark]) -> Iterator[Link]:
    located = places(body, marks)
    for a, b in pairwise(located):
        if a.entity is None or b.entity is None or a.entity == b.entity or a.end > b.start:
            continue
        gap = " ".join(body[a.end : b.start].split())
        if _END.search(gap):
            continue
        for tag, pattern in _cues(lang):
            cue = pattern.search(gap)
            if not cue:
                continue
            end = _frame(body, a, b, lang, tag, gap, cue)
            if end and any(
                p is not a and p is not b and p.start < end and p.end > a.start for p in located
            ):
                end = None
            yield Link(
                a.entity,
                b.entity,
                a.start,
                end or b.end,
                (a.surface, b.surface),
                tag,
                end is not None,
            )


# A listed-only mention can interrupt a pair but cannot create a side. Read all
# surfaces, not just 'named': a third party's extraction type is not a guarantee.
# A swept listing (attach's listed_attach_id, D-3129) is listed-only: its surface is
# read, its entity is not (REVIEW prescreen m2).
_OWNER = "CASE WHEN m.listed_attach_id IS NULL THEN m.entity_id END"
_DOC = text(
    f"SELECT c.chunk_id, c.language, c.text, array_agg({_OWNER} ORDER BY m.surface) AS ids,"
    " array_agg(m.surface ORDER BY m.surface) AS surfaces"
    " FROM km.chunks c JOIN km.entity_mentions m USING (chunk_id)"
    f" WHERE c.doc_id = :doc GROUP BY c.chunk_id HAVING count(DISTINCT {_OWNER}) >= 2"
    " ORDER BY c.chunk_id"
)


def propose(conn: Connection, doc_id: uuid.UUID) -> Iterator[Proposal]:
    for row in conn.execute(_DOC, {"doc": doc_id}):
        chunk = row.chunk_id
        for hit in links(row.text, row.language, zip(row.ids, row.surfaces, strict=True)):
            yield Proposal(
                hit.generator,
                hit.a,
                hit.b,
                1.0 if hit.affirmative else 0.5,
                chunk_ids=frozenset({chunk}),
                mention_keys=frozenset((chunk, s) for s in hit.names),
                spans=frozenset({(str(chunk), hit.start, hit.end)}),
            )
