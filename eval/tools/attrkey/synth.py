"""A SYNTHETIC world for the dry run and the tests: a made-up population, stub planes, a labeller that knows the
truth. Every name and value here is generated from syllables; nothing comes from the store.

The world is a pure function of its seed and sizes. It holds, for every synthetic row, the key it truly is
(``truth``), the key the stub d3 says yes to (``d3_key``), the stub's confidence, and the key the stub pack judge
calls the same (``pack_key``). The stubs answer from those tables, so a dry run can be made to PASS (few false
links above the bar), to FAIL (many) or to give NO READING (a labeller who misses planted items): BG.16 asks a
rehearsal to show both a pass and a fail.

Rows built on purpose, by ``j % 50`` of the row's number in its language:
  0, 1   two rows on one entity in one document that the stub links to ONE key        -> G5 holds both
  2      a qualifier word on the row that its key does not carry                      -> G4 vetoes; truly different
  3      a numeral on the row that its key does not carry                             -> G3 vetoes; truly different
  4      another value type than its key                                              -> G1 vetoes (truly the same)
  5      values that disagree with the key's on a shared entity                       -> G6 vetoes
  6      another dimension than its key                                               -> G2 vetoes
  7      a shared entity with some other key whose values agree                       -> the shared route, VAL arm
The first six rows of a language all truly are key 0 (an attractor: G8). Key 1 already carries three aliases of
every language (G8 for any row); key 2 has an alias place that row 8 of each language also sits on (G5 by alias).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from d3trials.contract import Plane

from attrkey import rule as R
from attrkey import schema as S
from attrkey.planes import Door, Messages, Planes

DIM = 48
_CONS = {"en": "bdfgklmnprstz", "ru": "бдфгклмнпрстз", "fa": "بدفگکلمنپرستز"}
_VOW = {"en": "aeiou", "ru": "аеиоу", "fa": "اویهع"}
_HAN = "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥金木水火土日月星云风雷电山川河海林田石玉竹兰菊梅松鹤鹿马牛羊鸡犬猫鱼鸟虫花草叶果米麦豆瓜茶"
assert len(set(_HAN)) >= 65 and all(len(set(c)) == 13 for c in _CONS.values())
PREFIX = {"en": "property", "ru": "свойство", "zh": "属性", "fa": "ویژگی"}
_QUALIFIER = {"ru": " максимальное", "zh": "最大", "fa": " حداکثر"}
_NUMERAL = {"ru": " 2", "zh": "２", "fa": " ۲"}
VALUE_TYPES = ("text", "quantity", "number")
#: below this stub confidence a share of the stub d3's links are wrong, in every split
FALSE_LOW_BELOW = 0.62
PIN = {"root": "stub/d3-root", "vllm_version": "0.0.0-stub", "enable_prefix_caching": "False"}


def word(lang: str, n: int) -> str:
    """A made-up word of three syllables in the script of ``lang`` (65 a syllable; Han: three characters)."""
    out = []
    for _ in range(3):
        n, d = divmod(n, 65)
        out.append(_HAN[d] if lang == "zh" else _CONS[lang][d // 5] + _VOW[lang][d % 5])
    return "".join(out)


def _vec(text: str) -> np.ndarray:
    seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
    v = np.random.default_rng(seed).standard_normal(DIM).astype(np.float32)
    return v / np.linalg.norm(v)


class StubDown(RuntimeError):
    """The stub plane did not answer (stands for an outage)."""


class StubIdentityError(RuntimeError):
    """The stub d3 moved during a bracket."""


@dataclass
class World:
    seed: str
    keys: list[dict[str, Any]]
    rows: dict[str, list[dict[str, Any]]]
    truth: dict[str, str | None]
    d3_key: dict[str, str | None]
    pack_key: dict[str, str | None]
    conf: dict[str, float]
    proposal: dict[str, str | None]
    flip: set[str]
    row_of_name: dict[str, str] = field(default_factory=dict)
    key_of_name: dict[str, str] = field(default_factory=dict)
    #: failure switches for the tests: engines whose identity moves at the end; engines that are down
    moves: set[str] = field(default_factory=set)
    down: set[str] = field(default_factory=set)
    unreadable: set[str] = field(default_factory=set)
    calls: Counter[str] = field(default_factory=Counter)
    _seen: Counter[str] = field(default_factory=Counter)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def u(self, *parts: object) -> float:
        return S.unit_interval(self.seed, *map(str, parts))

    def same(self, foreign_name: str, key_name: str) -> bool:
        """The truth a synthetic labeller reads off the two names."""
        row_id, key_id = self.row_of_name.get(foreign_name), self.key_of_name.get(key_name)
        return row_id is not None and key_id is not None and self.truth[row_id] == key_id

    def tick(self, engine: str) -> None:
        with self._lock:
            self.calls[engine] += 1
        if engine in self.down:
            raise StubDown(engine)


def make_world(  # noqa: PLR0912, PLR0915 - one flat recipe
    seed: str,
    *,
    rows_per_lang: int = 400,
    n_keys: int = 900,
    langs: Sequence[str] = S.LANGS,
    false_high: float | Mapping[str, float] = 0.0,
    false_low: float = 0.5,
    pack_false: float = 0.0,
    head_share: float = 0.08,
) -> World:
    """``false_high``: the share of HELD rows the stub d3 answers above 0.8 for a WRONG key, one number or one a
    language (a model that looks clean in tuning and is wrong in the confirmation: what a step must catch).
    ``false_low``: the share of rows it answers below 0.62 for a wrong key, in every split (what the fit must fence
    off; from 0.62 to 0.8 the stub is never wrong, so the operating point lands above every such row). ``pack_false``: the
    share of rows the stub pack judge calls the same as a wrong key."""
    keys = []
    for i in range(n_keys):
        vt = VALUE_TYPES[i % 3]
        keys.append(
            {
                "key_id": f"k{i:06d}",
                "name": f"{PREFIX['en']} {word('en', i)}",
                "value_type": vt,
                "n_facts": 5 + i % 7,
                "dimension": "Pa" if vt == "quantity" else None,
                "examples": [
                    {"entity": f"item {word('en', 7 * i + e)}", "value": _value(vt, i + e)}
                    for e in range(4)
                ],
                "entity_types": ["pump"] if i % 2 else ["valve"],
                "aliases": {},
            }
        )
    keys[1]["aliases"] = {lang: {"n": 3, "incidence": []} for lang in langs}
    keys[2]["aliases"] = {
        lang: {"n": 1, "incidence": [f"e-alias-{lang}|d-alias-{lang}"]} for lang in langs
    }
    w = World(seed, keys, {}, {}, {}, {}, {}, {}, set())
    by_id = {k["key_id"]: k for k in keys}
    w.key_of_name = {k["name"]: k["key_id"] for k in keys}
    for lang in langs:
        recs = []
        for j in range(rows_per_lang):
            rid = f"{lang}{j:06d}"
            kind = j % 50 if j >= 50 else -1
            has_key = j < 9 or kind in range(8) or w.u(lang, j, "has") < 0.75
            ki = (
                0
                if j < 6
                else 1
                if j == 6
                else 2
                if j in (7, 8)
                else 10 + int(w.u(lang, j, "key") * (n_keys - 10))
            )
            if kind in (0, 1):
                ki = 10 + ((j - kind) // 50) % (n_keys - 10)
            if kind == 6:
                ki = 10 + 3 * ((ki - 10) // 3)  # keys 10, 13, 16, ... are the quantity keys
            key = keys[ki] if has_key else None
            conf = 0.55 + 0.44 * w.u(lang, j, "conf")
            if j < 9 or kind in range(8):
                conf = 0.97
            name = (
                f"{PREFIX[lang]} {word(lang, 13 * j + 5)}"
                if lang != "zh"
                else f"{PREFIX[lang]}{word(lang, 13 * j + 5)}"
            )
            truth = key["key_id"] if key else None
            vt, dim = (key["value_type"], key["dimension"]) if key else (VALUE_TYPES[j % 3], None)
            shared: list[dict[str, Any]] = []
            if kind == 2:
                name, truth = name + _QUALIFIER[lang], None
            elif kind == 3:
                name, truth = name + _NUMERAL[lang], None
            elif kind == 4:
                vt = VALUE_TYPES[(VALUE_TYPES.index(vt) + 1) % 3]
            elif kind == 5 and key:
                shared = [_shared(key, 4, 3)]
            elif kind == 6:
                vt, dim = (
                    "quantity",
                    "K",
                )  # its key is a quantity in Pa (below): only the dimension differs
            elif kind == 7:
                shared = [_shared(keys[10 + (j * 31) % (n_keys - 10)], 2, 0)]
            wrong = keys[10 + int(w.u(lang, j, "wrong") * (n_keys - 10))]
            plain = j >= 9 and kind not in range(8)
            high = false_high if isinstance(false_high, float | int) else false_high.get(lang, 0.0)
            is_held = S.split_of(seed, rid) == S.SPLIT_HELD
            rate = (
                (high if is_held else 0.0)
                if conf >= 0.8
                else false_low
                if conf < FALSE_LOW_BELOW
                else 0.0
            )
            d3_key = truth if kind not in (2, 3) else (key["key_id"] if key else None)
            if plain and w.u(lang, j, "false") < rate and wrong["key_id"] != truth:
                d3_key = wrong["key_id"]
            pack_key = d3_key if kind in (2, 3) else truth
            if plain and w.u(lang, j, "pfalse") < pack_false and wrong["key_id"] != truth:
                pack_key = wrong["key_id"]
            if plain and w.u(lang, j, "flip") < 0.05:
                w.flip.add(rid)
            # the stub proposal is never fooled: the true key's name, or nothing the pool holds
            near = by_id.get(truth) if truth else None
            proposal = near["name"] if near and w.u(lang, j, "prop") < 0.9 else None
            if near is None and w.u(lang, j, "prop") < 0.5:
                proposal = f"{PREFIX['en']} {word('en', 200000 + j)}"
            head = w.u(lang, j, "head") < head_share
            place = f"e-{lang}-{j}|d-{lang}-{j // 3}"
            if kind in (0, 1):
                place = f"e-w-{lang}-{j - kind}|d-w-{lang}-{j - kind}"
            if j == 8:
                place = f"e-alias-{lang}|d-alias-{lang}"
            recs.append(
                {
                    "row_id": rid,
                    "lang": lang,
                    "name": name,
                    "value_type": vt,
                    "n_facts": 10 + int(w.u(lang, j, "n") * 50)
                    if head
                    else 1 + int(w.u(lang, j, "n") * 9),
                    "dimension": dim,
                    "incidence": [place],
                    "examples": [
                        {"entity": f"item {word('en', 11 * j + e)}", "value": _value(vt, j + e)}
                        for e in range(3 + j % 4)
                    ],
                    "entity_types": ["pump"] if j % 2 else ["valve"],
                    "shared": shared,
                }
            )
            w.truth[rid], w.d3_key[rid], w.pack_key[rid] = truth, d3_key, pack_key
            w.conf[rid], w.proposal[rid] = conf, proposal
            w.row_of_name[name] = rid
        if len({r["name"] for r in recs}) != len(recs):
            raise ValueError("the synthetic names of a language collide: use fewer rows")
        w.rows[lang] = recs
    return w


def _value(value_type: str, n: int) -> str:
    if value_type == "text":
        return word("en", 3 * n + 1)
    return f"{10 + n % 90} bar" if value_type == "quantity" else str(10 + n % 90)


def _shared(key: Mapping[str, Any], n_comparable: int, n_conflict: int) -> dict[str, Any]:
    return {
        "key_id": key["key_id"],
        "n_comparable": n_comparable,
        "n_conflict": n_conflict,
        "table": [{"entity": "item shared", "row_value": "1 bar", "key_value": "2 bar"}],
    }


# ------------------------------------------------------------------------------------------------ the stub planes
@dataclass(frozen=True)
class _Q:
    text: str

    def body(self) -> dict[str, Any]:
        return {"type": "noul", "instructions": self.text}


@dataclass(frozen=True)
class _A:
    p_yes: float
    label_mass: float
    type: str = "noul"
    probabilities: Mapping[str, float] = field(default_factory=dict)
    confidence: float | None = None
    choice: str | None = None
    argmax_is_label: bool | None = True


@dataclass(frozen=True)
class _Res:
    answers: Mapping[str, _A]
    input_tokens: int | None = 1
    wall_s: float = 0.0


@dataclass(frozen=True)
class _Ident:
    pin: Mapping[str, str | None]

    def pinned(self) -> dict[str, str | None]:
        return dict(self.pin)


@dataclass
class _Reading:
    start: _Ident
    end: _Ident | None = None


@dataclass(frozen=True)
class _Width:
    k: int
    source: str = "stub"
    note: str = "stub"

    def as_dict(self) -> dict[str, Any]:
        return {"k": self.k, "source": self.source}


_KEY_RE = re.compile(r'English property(?: name)? "([^"]+)"')
STUB_CAP = 4


def stub_planes(world: World) -> Planes:
    """Planes that answer from the world's tables. No socket, no model."""
    key_vec = {k["name"]: _vec(k["name"]) for k in world.keys}
    key_name = {k["key_id"]: k["name"] for k in world.keys}

    def embed(texts: list[str]) -> list[list[float]]:
        world.tick("embed")
        out = []
        for t in texts:
            if t in key_vec:
                v = key_vec[t]
            elif t in world.row_of_name:
                rid = world.row_of_name[t]
                near = world.d3_key[rid] or world.truth[rid]
                v = _vec(t) if near is None else 0.85 * key_vec[key_name[near]] + 0.5 * _vec(t)
            else:
                v = _vec(t)
            out.append([float(x) for x in v])
        return out

    def propose(messages: Messages, max_tokens: int) -> str:
        world.tick("propose")
        name = json.loads(messages[-1]["content"])["name"]
        return world.proposal[world.row_of_name[name]] or "unknown"

    def judge(messages: Messages, max_tokens: int) -> str:
        world.tick("judge")
        pack = json.loads(messages[-1]["content"])
        a, b = pack["property_a"]["name"], pack["property_b"]["name"]
        foreign, key = (a, b) if a in world.row_of_name else (b, a)
        rid = world.row_of_name[foreign]
        same = world.pack_key[rid] == world.key_of_name[key]
        with world._lock:
            world._seen[f"{foreign}|{key}"] += 1
            nth = world._seen[f"{foreign}|{key}"]
        if same and rid in world.flip and nth == 2:
            return '{"verdict": "unsure", "confidence": 0.5, "reason": "synthetic flip"}'
        verdict = "same" if same else "different"
        return json.dumps({"verdict": verdict, "confidence": 0.96, "reason": "synthetic"})

    def decide(
        state: Any, questions: Mapping[str, Any], *, read_timeout_s: float | None = None
    ) -> _Res:
        world.tick("decide")
        rid = world.row_of_name[state["property_name"]]
        answers = {}
        for qid, q in questions.items():
            m = _KEY_RE.search(q.body()["instructions"])
            assert m is not None
            yes = world.d3_key[rid] == world.key_of_name[m.group(1)]
            p = world.conf[rid] if yes else 0.02 + 0.2 * world.u(rid, m.group(1), "no")
            answers[qid] = _A(p_yes=round(p, 6), label_mass=0.99)
        return _Res(answers)

    @contextmanager
    def bracket() -> Iterator[_Reading]:
        reading = _Reading(start=_Ident(PIN))
        yield reading
        if "decide" in world.moves:
            raise StubIdentityError("moved")
        reading.end = _Ident(PIN)

    def identity(engine: str) -> dict[str, Any] | None:
        if engine in world.unreadable:
            return None
        moved = engine in world.moves and world.calls[f"identity-{engine}"] > 0
        world.calls[f"identity-{engine}"] += 1
        return {
            "root": f"stub/{engine}-root",
            "vllm_version": "0.0.1-stub" if moved else "0.0.0-stub",
        }

    plane = Plane(
        decide=decide,
        bracket=bracket,
        width=lambda requested: _Width(min(requested or STUB_CAP, STUB_CAP)),
        yesno=_Q,
        choice=lambda text, criteria: _Q(text),
        request_errors=(StubDown,),
        identity_error=StubIdentityError,
        unavailable_error=StubDown,
    )
    return Planes(
        embed=embed,
        propose=propose,
        judge=judge,
        decide=plane,
        identity=identity,
        cap=lambda engine: _Width(STUB_CAP),
        door=lambda: Door(ok="door" not in world.down, shown="stub/judge-root"),
        is_unavailable=lambda exc: isinstance(exc, StubDown),
        alias=lambda engine: f"stub-{engine}",
    )


# ------------------------------------------------------------------------------------------------ the labeller
def label_draw(  # noqa: PLR0913 - the labeller's faults are the point
    world: World,
    draw_text: str,
    lang: str,
    *,
    planted_different: int = R.PLANTED_DIFFERENT_STEP,
    planted_same: int = R.PLANTED_SAME_STEP,
    missed: int = 0,
    same_counted: int = 0,
    first: int = 0,
    false_alarms: int = 0,
) -> str:
    """The label file a perfect labeller would hand back for a draw (:mod:`attrkey.schema`), from the world's
    truth, with the planted items a label kit adds. ``missed``: planted "different" items it calls the same.
    ``same_counted``: planted "same" items it calls different. ``first``: the number of the first planted item
    (a top-up's planted items are new ones). ``false_alarms``: real pairs that are the same and that it calls
    different (the first ones of the draw)."""
    out = []
    for ln in S.split_lines(draw_text):
        rec = json.loads(ln)
        same = world.same(rec["foreign"]["name"], rec["key"]["name"])
        if same and false_alarms > 0:
            same, false_alarms = False, false_alarms - 1
        out.append(_label(rec["pair_id"], lang, same, None))
    for n in range(planted_different):
        out.append(
            _label(S.planted_id(world.seed, lang, first + n), lang, n < missed, S.PLANTED_DIFFERENT)
        )
    for n in range(planted_same):
        ident = S.planted_id(world.seed, lang, first + planted_different + n)
        out.append(_label(ident, lang, n >= same_counted, S.PLANTED_SAME))
    return S.lines_text(out)


def _label(ident: str, lang: str, same: bool, planted: str | None) -> dict[str, Any]:
    return {
        "pair_id": ident,
        "lang": lang,
        "final": S.FINAL_SAME if same else S.FINAL_DIFFERENT,
        "class": None if same else "unrelated",
        "planted": planted,
        "first_round": S.FINAL_SAME if same else S.FINAL_DIFFERENT,
        "panel": not same,
        "filler": False,
        "reads": 2 if same else 4,
    }


def hand_back(root: Path, name: str, label_text: str) -> dict[str, Any]:
    """Put a label file and its stamp where the label kit would (:mod:`attrkey.schema`)."""
    draw_text = (root / S.draw_path(name)).read_text(encoding="utf-8")
    stamp = S.label_stamp(name, S.sha256_text(draw_text), label_text)
    path = root / S.label_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(label_text, encoding="utf-8")
    stamp_path = root / S.label_stamp_path(name)
    stamp_path.parent.mkdir(parents=True, exist_ok=True)
    stamp_path.write_text(
        json.dumps(stamp, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8"
    )
    return stamp
