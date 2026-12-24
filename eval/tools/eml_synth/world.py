"""The email world (DESIGN Rev 6 3.9): its own small model and loader, beside worldspec.py (which admits en and ru
only and is not widened, 4.2).

An entity has an id, its GROUP (en, ru, zh, es, fa, other: no entity is shared between groups), a kind, a canonical
name, aliases per language, identifiers, and per language its COINED CORE: the invented part of its name, the part
every written form contains (3.9 (I2) arm C). A fact is (entity, attribute, value) with the sentinel that carries it.

The loader rules (check_world_shape) are the gate's preconditions: every entity has a core; every surface and core
passes the minimum key length (3 when all Han/Kana/Hangul, else 5); a Russian core is a stem (refused when it ends in
a vowel, й or ь, X-3) and is refused when it ends in -ец, -ок or -ек (-ёк folds to -ек under key()), the fleeting-vowel
stems whose oblique cases arm C cannot see (VERIFY-fold-r5 D-5). A world file that fails any rule is refused whole.
"""

from __future__ import annotations

import json
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

import w2_domain_isolation as iso
from pydantic import BaseModel, ConfigDict, Field

GROUPS = ("en", "ru", "zh", "es", "fa", "other")

#: Arabic and Farsi letter variants folded, Arabic-Indic and Persian digits to ASCII (3.9 (I2) arm B).
_FOLD = str.maketrans(
    {
        "ى": "ي",
        "ی": "ي",
        "ک": "ك",
        "ة": "ه",
        "ـ": "",
        **{chr(0x0660 + i): str(i) for i in range(10)},
        **{chr(0x06F0 + i): str(i) for i in range(10)},
    }
)
RU_BAD_CORE_END = frozenset("аеёиоуыэюяйь")
#: D-5: fleeting-vowel stems (key() folds ё to е, so -ёк is -ек here).
RU_BAD_CORE_SUFFIX = ("ец", "ок", "ек")


class WorldRefused(ValueError):
    """The world file breaks a loader rule; args[0] lists (entity id, reason)."""


class Alias(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alias: str
    language: str


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    group: str
    kind: str
    canonical_name: str
    aliases: list[Alias] = Field(default_factory=list)
    identifiers: dict[str, str] = Field(default_factory=dict)
    cores: dict[str, str] = Field(default_factory=dict)
    attributes: dict[str, str] = Field(default_factory=dict)


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: str
    entity_id: str
    attribute: str
    value: str
    sentinel: str


class World(BaseModel):
    model_config = ConfigDict(extra="forbid")
    world_id: str
    version: str
    note: str = ""
    entities: list[Entity]
    facts: list[Fact] = Field(default_factory=list)

    def entity(self, eid: str) -> Entity:
        for e in self.entities:
            if e.id == eid:
                return e
        raise KeyError(eid)

    def fact(self, fid: str) -> Fact:
        for f in self.facts:
            if f.fact_id == fid:
                return f
        raise KeyError(fid)


def key(s: str) -> str:
    """NFKC, casefold, Arabic/Farsi variant fold, combining marks removed, then letters and digits only."""
    s = unicodedata.normalize("NFKC", s).casefold().translate(_FOLD)
    s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    s = unicodedata.normalize("NFC", s)
    return "".join(c for c in s if unicodedata.category(c)[0] in ("L", "N"))


def _cjk(c: str) -> bool:
    o = ord(c)
    return (
        (0x3040 <= o <= 0x30FF)
        or (0x3400 <= o <= 0x9FFF)
        or (0xAC00 <= o <= 0xD7AF)
        or (0xF900 <= o <= 0xFAFF)
        or (0x20000 <= o <= 0x2FA1F)
    )


def min_len_ok(k: str) -> bool:
    return len(k) >= (3 if k and all(_cjk(c) for c in k) else 5)


def surfaces(world: World) -> list[iso.Surface]:
    """The existing tool's own surface collection (canonical, aliases, identifier values), unchanged."""
    return iso.collect_surfaces(world)


def cores(world: World) -> list[tuple[str, str, str]]:
    """(entity id, language, core) for every declared core."""
    return [(e.id, lang, c) for e in world.entities for lang, c in e.cores.items()]


def check_world_shape(world: World) -> None:
    bad: list[tuple[str, str]] = []
    seen: set[str] = set()
    for e in world.entities:
        if e.id in seen:
            bad.append((e.id, "duplicate id"))
        seen.add(e.id)
        if e.group not in GROUPS:
            bad.append((e.id, f"unknown group {e.group!r}"))
        if not e.cores:
            bad.append((e.id, "no core"))
        for lang, c in e.cores.items():
            k = key(c)
            if not min_len_ok(k):
                bad.append((e.id, f"core too short ({lang})"))
            if lang == "ru" and k and k[-1] in RU_BAD_CORE_END:
                bad.append((e.id, "ru core ends in a vowel, й or ь"))
            if lang == "ru" and k.endswith(RU_BAD_CORE_SUFFIX):
                bad.append((e.id, "ru core ends in -ец, -ок or -ек (fleeting vowel, D-5)"))
    for s in surfaces(world):
        if not min_len_ok(key(s.text)):
            bad.append((s.entity, f"surface too short ({s.kind})"))
    ids = {e.id for e in world.entities}
    for f in world.facts:
        if f.entity_id not in ids:
            bad.append((f.fact_id, f"fact names unknown entity {f.entity_id}"))
    if bad:
        raise WorldRefused(bad)


def one_value_conflicts(
    triples: Iterable[tuple[str, str, str]],
) -> list[tuple[str, str, list[str]]]:
    """3.9 (b): every (entity, attribute) has ONE value across the promoted set; list each pair with more."""
    vals: dict[tuple[str, str], set[str]] = defaultdict(set)
    for e, a, v in triples:
        vals[(e, a)].add(v)
    return [(e, a, sorted(v)) for (e, a), v in sorted(vals.items()) if len(v) > 1]


def cross_group_hits(
    world: World, texts_by_group: dict[str, list[str]]
) -> list[tuple[str, str, str]]:
    """3.9: no group's surface or core occurs (by key) in another group's generated messages.
    Returns (entity id, its group, the group whose text holds it)."""
    keyed = {g: [key(t) for t in ts] for g, ts in texts_by_group.items()}
    out: list[tuple[str, str, str]] = []
    for e in world.entities:
        ks = {key(s.text) for s in surfaces(world) if s.entity == e.id} | {
            key(c) for c in e.cores.values()
        }
        for g, kts in keyed.items():
            if g == e.group:
                continue
            if any(k and k in kt for k in ks for kt in kts):
                out.append((e.id, e.group, g))
    return out


def load_world(path: Path) -> World:
    w = World.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))
    check_world_shape(w)
    return w
