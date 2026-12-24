"""Planted items and the C3 lists: SYNTHESIZED PASS OUTPUTS (R-139-13), never altered inputs.

Each item is a PairRecord in exactly the shape the pass emits (schema.py): a foreign-named row and an English key,
each with its value type, dimension and TWENTY example facts (so the panel's fuller form exists for every planted
item, and a planted unit cannot be told from a real one by its shape). Names, things and values are synthetic
(planted_data.py).

  known-same       the foreign rendering of a key against that key (every key, the general keys included)
  known-different  near misses (plan B1 "synthetic near misses"; the guard of 34 of 40 is sized for them): two
                   names of one family (class qualifier when listed, dimension_or_type when the two sides' value type
                   or dimension differ, else sibling), and a specific name against its general key in both directions
                   (broader_narrower). Never planted: a pair across families, a pair of a topic-only family or key
                   (planted_data.EASY_FAMILIES / EASY_KEYS), an arguable pair (ARGUABLE_PAIRS). dimension_or_type,
                   the one class whose unit and dimension give it away, is capped at DIMENSION_SHARE of a block.

A draw never yields a pair whose (language, folded row name, folded key name) equals a pair already in the shard set
(``exclude``) or another planted item: the comparison is lib.name_key (C1: ZWNJ, ZWSP, BOM, digit shapes, full-width
forms and spacing fold away), so a planted item can never duplicate a real pair a labeller is also shown.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, cast

from attrkey import schema as AS

from attrlabel import planted_data as D
from attrlabel.lib import KitRefused, h, name_key
from attrlabel.schema import FIRST_ROUND_EXAMPLES, PANEL_EXAMPLES, Example, PairRecord, Side
from km.claims.si_units import si_recompute

LANG_INDEX = {"en": 0, "ru": 1, "zh": 2, "fa": 3}
_PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_PERSIAN_DECIMAL = "٫"


@dataclass(frozen=True)
class Key:
    family: str
    names: tuple[str, str, str, str]  # en, ru, zh, fa
    vspec: str

    def name(self, lang: str) -> str:
        return self.names[LANG_INDEX[lang]]


@dataclass(frozen=True)
class Candidate:
    kind: str  # "same" | "different"
    cls: str | None  # the intended class of a known-different item (reporting only; never rendered)
    row: Key  # its foreign name is shown as PROPERTY A
    key: Key  # its English name is shown as PROPERTY B
    general_row: bool = False

    def ident(self) -> str:
        return f"{self.kind}|{self.row.names[0]}|{self.key.names[0]}"


def keys() -> list[Key]:
    out = [Key(f, (en, ru, zh, fa), v) for f, en, ru, zh, fa, v in D.NAMES]
    out += [Key(f"general:{en}", (en, ru, zh, fa), v) for en, ru, zh, fa, v, _ in D.GENERAL]
    names = [k.names[0] for k in out]
    if len(set(names)) != len(names):
        raise KitRefused("planted data: an English key name is repeated")
    for k in out:
        if k.vspec not in D.VSPECS:
            raise KitRefused(f"planted data: unknown value spec {k.vspec}")
    return out


def _type_dim(k: Key) -> tuple[str, str | None]:
    vt, dim, _, _ = D.VSPECS[k.vspec]
    return vt, dim


def _differ_in_kind(a: Key, b: Key) -> bool:
    (ta, da), (tb, db) = _type_dim(a), _type_dim(b)
    return ta != tb or (da is not None and db is not None and da != db)


def planted_different_ok(a: Key, b: Key) -> bool:
    """Whether (a, b) may be planted as known-different: not an arguable pair, not a free catch (D-926)."""
    if frozenset((a.names[0], b.names[0])) in D.ARGUABLE_PAIRS | D.EASY_PAIRS:
        return False
    if a.family in D.EASY_FAMILIES or b.family in D.EASY_FAMILIES:
        return False
    return not (a.names[0] in D.EASY_KEYS or b.names[0] in D.EASY_KEYS)


def candidates() -> list[Candidate]:
    ks = keys()
    by_en = {k.names[0]: k for k in ks}
    out: list[Candidate] = [
        Candidate("same", None, k, k, k.family.startswith("general:")) for k in ks
    ]
    fams: dict[str, list[Key]] = {}
    for k in ks:
        if not k.family.startswith("general:"):
            fams.setdefault(k.family, []).append(k)
    for members in fams.values():
        for a in members:
            for b in members:
                if a is b:
                    continue
                if not planted_different_ok(a, b):
                    continue
                if _differ_in_kind(a, b):
                    cls = "dimension_or_type"
                elif frozenset((a.names[0], b.names[0])) in D.QUALIFIER_PAIRS:
                    cls = "qualifier"
                else:
                    cls = "sibling"
                out.append(Candidate("different", cls, a, b))
    for en, _ru, _zh, _fa, _v, specific in D.GENERAL:
        g = by_en[en]
        for s in specific:
            sk = by_en[s]
            if not planted_different_ok(sk, g):
                continue
            out.append(Candidate("different", "broader_narrower", sk, g))
            out.append(Candidate("different", "broader_narrower", g, sk, True))
    return out


# ------------------------------------------------------------------------------------------------ values
def _num(x: float, dp: int, lang: str) -> str:
    s = f"{x:.{dp}f}"
    if lang == "ru":
        s = s.replace(".", ",")
    elif lang == "fa":
        s = s.replace(".", _PERSIAN_DECIMAL).translate(_PERSIAN_DIGITS)
    return s


def _with_unit(num: str, spec: dict[str, Any], lang: str) -> str:
    li = LANG_INDEX[lang]
    unit = str(spec["u"][li])
    glue = str(spec.get("glue", (" ", " ", " ", " "))[li])
    if not unit:
        return num
    if spec.get("pre"):
        return f"{unit} {num}"
    return f"{num}{glue}{unit}"


def make_value(vspec: str, lang: str, rnd: random.Random) -> str:
    _vt, _dim, maker, a = D.VSPECS[vspec]
    li = LANG_INDEX[lang]
    if maker == "num":
        lo, hi, dp = float(a["lo"]), float(a["hi"]), int(a["dp"])
        return _with_unit(_num(rnd.uniform(lo, hi), dp, lang), a, lang)
    if maker == "pick":
        v = rnd.choice(a["vals"])
        s = v if isinstance(v, str) else (_num(float(v), 0, lang) if lang == "fa" else str(v))
        return _with_unit(s, a, lang)
    if maker == "date":
        if lang == "fa":
            y, m, d = rnd.randint(1401, 1404), rnd.randint(1, 12), rnd.randint(1, 29)
            return f"{y}/{m:02d}/{d:02d}".translate(_PERSIAN_DIGITS)
        y, m, d = rnd.randint(2022, 2026), rnd.randint(1, 12), rnd.randint(1, 28)
        return {
            "en": f"{y}-{m:02d}-{d:02d}",
            "ru": f"{d:02d}.{m:02d}.{y}",
            "zh": f"{y}年{m}月{d}日",
        }[lang]
    if maker == "money":
        n = rnd.randint(2, 900) * 1000
        return {
            "en": f"USD {n:,}",
            "ru": f"{n:,} руб.".replace(",", " "),
            "zh": f"{n}元",
            "fa": f"{n * 100} ریال".translate(_PERSIAN_DIGITS),
        }[lang]
    if maker == "pool":
        return rnd.choice(D.POOLS[str(a["pool"])])[li]
    if maker == "docno":
        n = rnd.randint(1, 499)
        return {"en": f"No. {n}/24", "ru": f"№ {n}/24", "zh": f"第{n}/24号", "fa": f"شماره {n}/24"}[
            lang
        ]
    if maker == "model":
        return f"KX-{rnd.randint(10, 990)}"
    if maker == "serial":
        return f"SN{rnd.randint(0, 9_999_999):07d}"
    raise KitRefused(f"unknown value maker {maker}")


def make_thing(vspec: str, lang: str, rnd: random.Random) -> str:
    li = LANG_INDEX[lang]
    n = rnd.randint(1, 499)
    if vspec in D.DOC_SPECS:
        noun = rnd.choice(D.DOCS)[li]
        return {
            "en": f"{noun} No. {n}",
            "ru": f"{noun} № {n}",
            "zh": f"{noun}{n}号",
            "fa": f"{noun} شماره {n}",
        }[lang]
    e = rnd.choice(D.EQUIP)
    tag = f"{e[4]}-{n}"
    return f"{e[li]}{tag}" if lang == "zh" else f"{e[li]} {tag}"


_MONEY_UNIT = {"en": "USD", "ru": "руб.", "zh": "元", "fa": "ریال"}


def shown_dimension(vspec: str, lang: str) -> str | None:
    """The dimension a side shows: what km.claims.si_units.si_recompute (the function behind CLM.05's
    value_shape.si_dimension) gives for the side's OWN unit token in its language, so a planted side carries a
    dimension exactly when a real side with that unit would (most Persian and Chinese unit words resolve to none).
    A value with no unit shows none."""
    _vt, _dim, maker, a = D.VSPECS[vspec]
    if maker == "money":
        unit = _MONEY_UNIT[lang]
    elif maker in ("num", "pick"):
        unit = str(a["u"][LANG_INDEX[lang]])
    else:
        return None
    if not unit:
        return None
    rec = si_recompute(1.0, unit)
    return None if rec is None else rec.dimension


def make_side(k: Key, lang: str, seed: str, n: int = PANEL_EXAMPLES) -> Side:
    rnd = random.Random(h(seed, "side", k.names[0], lang))
    vt = _type_dim(k)[0]
    dim = shown_dimension(k.vspec, lang)
    ex: list[Example] = []
    seen: set[str] = set()
    while len(ex) < n:
        thing = make_thing(k.vspec, lang, rnd)
        if thing in seen:
            continue
        seen.add(thing)
        ex.append(Example(entity=thing, value=make_value(k.vspec, lang, rnd)))
    return Side(
        name=k.name(lang),
        language=AS.LANGUAGE_NAMES[lang],
        value_type=vt,
        dimension=dim,
        examples=tuple(ex),
    )


def _short(side: Side) -> Side:
    """The round-1 side: the first FIRST_ROUND_EXAMPLES of the full side's facts (a prefix, as a draw may give)."""
    return side.model_copy(update={"examples": side.examples[:FIRST_ROUND_EXAMPLES]})


def to_record(c: Candidate, lang: str, seed: str, tag: str, pair_id: str = "") -> PairRecord:
    """The candidate as a synthesized pass output in the draw's shape: short sides for round 1, twenty example facts
    a side for the check panel. ``pair_id`` (an attrkey.schema.planted_id, given by the kit) is private: it is never
    rendered."""
    row = make_side(c.row, lang, h(seed, tag, "row"))
    key = make_side(c.key, "en", h(seed, tag, "key"))
    return PairRecord(
        pair_id=pair_id or "x" + h(seed, tag, c.ident())[:20],
        lang=cast(Literal["fa", "ru", "zh"], lang),
        row=_short(row),
        key=_short(key),
        row_full=row,
        key_full=key,
    )


# ------------------------------------------------------------------------------------------------ draws
def _cand_key(c: Candidate, lang: str) -> tuple[str, str, str]:
    return (lang, name_key(c.row.name(lang)), name_key(c.key.names[0]))


def draw(
    lang: str,
    kind: str,
    n: int,
    seed: str,
    tag: str,
    exclude: Iterable[tuple[str, str, str]] = (),
) -> list[tuple[PairRecord, Candidate]]:
    """``n`` planted items of one kind for one language in a seeded order, none colliding (lib.name_key) with
    ``exclude`` or with each other. Known-different items: at most DIMENSION_SHARE of the block (4 of 40) are
    dimension_or_type; the rest are taken round-robin over qualifier, broader_narrower and sibling, so the near-miss
    classes carry the block (D-926). Refuses when the supply is short (never a partial block)."""
    if lang not in ("ru", "zh", "fa") or kind not in ("same", "different"):
        raise KitRefused("planted: lang is ru / zh / fa and kind is same / different")
    banned = set(exclude)
    pool = [c for c in candidates() if c.kind == kind]
    pool.sort(key=lambda c: h(seed, "draw", tag, lang, c.ident()))
    picked: list[Candidate] = []

    def take(c: Candidate) -> bool:
        ck = _cand_key(c, lang)
        if ck in banned:
            return False
        banned.add(ck)
        picked.append(c)
        return True

    if kind == "same":
        for c in pool:
            if len(picked) == n:
                break
            take(c)
    else:
        dim_cap = math.floor(n * D.DIMENSION_SHARE + 0.5)
        for c in (c for c in pool if c.cls == "dimension_or_type"):
            if len(picked) == dim_cap:
                break
            take(c)
        by_cls: dict[str, list[Candidate]] = {}
        for c in pool:
            if c.cls != "dimension_or_type":
                by_cls.setdefault(str(c.cls), []).append(c)
        order = sorted(by_cls)
        while len(picked) < n and any(by_cls.values()):
            for cl in order:
                while by_cls[cl] and len(picked) < n:
                    if take(by_cls[cl].pop(0)):
                        break
    if len(picked) < n:
        raise KitRefused(
            f"planted supply short: {lang} has {len(picked)} unused synthetic {kind} items for this block, {n} asked "
            "(planted items are never shown twice in a run root). Give real substitutes "
            "(--planted-diff-from / --planted-same-from: the tuning round's unanimous pairs), add synthetic families "
            "to planted_data, or start a new run root; nothing was staged"
        )
    return [(to_record(c, lang, seed, f"{tag}:{k}"), c) for k, c in enumerate(picked)]


def supply(lang: str) -> dict[str, int]:
    """Distinct candidates per kind and class for one language (after the fold): the planted supply."""
    seen: set[tuple[str, str, str]] = set()
    out: dict[str, int] = {}
    for c in candidates():
        ck = _cand_key(c, lang)
        if ck in seen:
            continue
        seen.add(ck)
        k = c.kind if c.kind == "same" else f"different:{c.cls}"
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items()))
