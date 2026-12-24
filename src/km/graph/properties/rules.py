"""THE RULE TIER (DESIGN-KG 1.7 BR-OQ12-C; PROPS path C; CARD-PROPLABEL r1.2 7.2 arm R): a deterministic reading of a
property wording by word lists, and nothing else. The port of the labelled check's arm R: the investigators' classifier
(OI-1192, its tuned lexicon) with the kit's two splits (bibliographic record / publication / unsure source; numbering /
annotation). On the check's own frames it gives arm R's answer key by key (tests/unit/graph/properties/
test_rules_parity.py, where those frames are on disk).

THE WORD LISTS ARE NOT IN THE REPOSITORY (DESIGN-KG 6.4 N-6; LANE.09): they were read off the corpus' own wordings. They
are one JSON file on the host, :data:`RESOURCE_ENV` or :data:`DEFAULT_RESOURCE`, built by
scripts/graph/build_property_rules.py from inputs pinned by sha256. No file, no rule tier: the method refuses.

WHAT IT SAYS OF A WORDING. ``named``: a word list names its category (the check's bucket A), and this answer stands under
'rules then model'. Otherwise the value type alone places it (a date, an identifier), or it is a verb phrase, or nothing
places it: the rule tier's own answer is kept when there is no model, and goes to the model when there is one."""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from km.graph.errors import ContractViolation
from km.graph.properties.categories import AMBIGUOUS, CATEGORY_IDS, UNCLASSED

__all__ = [
    "DEFAULT_RESOURCE",
    "RESOURCE_ENV",
    "RESOURCE_VERSION",
    "RuleReading",
    "Rules",
    "load_rules",
    "resource_path",
]

RESOURCE_ENV = "KM_PROPERTY_RULES"
DEFAULT_RESOURCE = Path(__file__).resolve().parents[4] / "models" / "property-rules.json"
RESOURCE_VERSION = 1

_PUNCT = re.compile(r"[^\w\s؀-ۿ一-鿿㐀-䶿%°]+", re.UNICODE)
_PAREN = re.compile(r"[\(\[\{（【][^\)\]\}）】]*[\)\]\}）】]")
_SEPARATOR = re.compile(r"[_\-/\.:,;·•|]+")
_NUMBER_TAIL = re.compile(r"(\s+(\d+|[ivx]+|[a-z]|\d+[a-z]?))+$")
_HARAKAT = re.compile(r"[ً-ٰٟـ]")
_ROMANCE = ("es", "pt", "fr", "it")

_VERBAL = "<verbal>"
_VERB_PHRASE = "VERBAL_PREDICATE"
_CITATION = "CITATION_METADATA"
_NAVIGATION = "DOC_NAVIGATION_EDITORIAL"
_BY_VALUE_TYPE = {"date": "DATE_TIME", "identifier": "IDENTIFIER_CODE"}
_GROUP_OF_VALUE_TYPE = {
    "quantity": "quantity",
    "date": "time-place",
    "identifier": "identity",
    "boolean": "function",
}
_SOURCE_KIND = {
    "RECORD": "CITATION_RECORD",
    "PUBLICATION": "CITATION_PUBLICATION",
    "AMBIGUOUS_SOURCE": AMBIGUOUS,
}
_RENAMED = {"COMPLETENESS_EXHAUSTIVENESS": "COMPLETENESS"}


@dataclass(frozen=True)
class RuleReading:
    """``option``: a category id, AMBIGUOUS, or UNCLASSED. ``named``: a word list named it (the check's bucket A)."""

    option: str
    named: bool


def _script(s: str) -> str:
    for ch in s:
        o = ord(ch)
        if 0x0400 <= o <= 0x04FF:
            return "cyr"
        if 0x0600 <= o <= 0x06FF or 0xFB50 <= o <= 0xFEFF:
            return "arab"
        if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or 0x3040 <= o <= 0x30FF:
            return "han"
    return "latin"


def _lexica(script: str, language: str) -> list[str]:
    """Which languages' head-word lists are tried for a wording of this script, in order."""
    if script == "cyr":
        return ["ru"]
    if script == "arab":
        return ["fa", "ar"]
    if script == "latin":
        return ([language] if language in (*_ROMANCE, "de") else []) + ["en"]
    return []


def _option_of(listed: str) -> str:
    return _RENAMED.get(listed, listed)


class _Words:
    """The normaliser and the head-word rules, over the resource's closed word lists."""

    def __init__(self, n: Mapping[str, Any]) -> None:
        self.letters = [(a, b) for a, b in n["arab_letter_map"]]
        self.stop = {
            "latin": frozenset(n["stop_latin"]),
            "cyr": frozenset(n["stop_cyr"]),
            "arab": frozenset(n["stop_arab"]),
            "han": frozenset(),
        }
        self.prepositions = frozenset(n["en_prep"])
        self.copulas = frozenset(n["en_copula"])
        self.articles = frozenset(n["romance_articles"])
        self.ru_stems = tuple(n["ru_stem_suffixes"])
        self.arab_stems = tuple(n["arab_stem_suffixes"])
        self.ru_noun = tuple(n["ru_noun_end"])
        self.ru_adjective = tuple(n["ru_adj_end"])
        self.ru_verb = tuple(n["ru_verb_end"])

    def plain(self, s: str) -> str:
        x = unicodedata.normalize("NFKC", s).casefold().strip()
        for a, b in self.letters:
            x = x.replace(a, b)
        x = x.replace("‌", " ").replace("‏", "").replace("‎", "")
        x = _PAREN.sub(" ", _HARAKAT.sub("", x))
        x = _PUNCT.sub(" ", _SEPARATOR.sub(" ", x))
        x = re.sub(r"\s+", " ", x).strip()
        return _NUMBER_TAIL.sub("", x).strip() or x

    def _stem(self, tok: str, script: str) -> str:
        if script == "latin":
            if len(tok) > 4 and tok.endswith("ies"):
                return tok[:-3] + "y"
            if len(tok) > 4 and tok.endswith("sses"):
                return tok[:-2]
            if len(tok) > 3 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
                return tok[:-1]
            return tok
        for suffix in self.ru_stems if script == "cyr" else self.arab_stems:
            if len(tok) - len(suffix) >= 3 and tok.endswith(suffix):
                return tok[: -len(suffix)]
        return tok

    def head(self, s: str, language: str) -> str:
        """One head word of the wording: a coarse key, which joins more than it should."""
        x = self.plain(s)
        script = _script(x)
        toks = x.split()
        if not toks:
            return x
        if script == "han":
            return x.replace(" ", "")
        kept = [w for w in toks if w not in self.stop[script]]
        if script == "latin":
            if language == "de":
                return self._stem((kept or toks)[-1], script)
            if language in (*_ROMANCE, "ca"):
                kept = [w for w in kept if w not in self.articles]
                return self._stem((kept or toks)[0], script)
            if len(toks) > 1 and (toks[0] in self.copulas or toks[-1] in self.prepositions):
                return _VERBAL
            cut: list[str] = []
            for w in toks:
                if w in self.prepositions and cut:
                    break
                cut.append(w)
            cut = [w for w in cut if w not in self.stop["latin"]] or cut
            return self._stem(cut[-1], script)
        kept = kept or toks
        if script == "cyr":
            for w in kept:
                if not w.endswith(self.ru_adjective) or len(kept) == 1 or w.endswith(self.ru_noun):
                    return self._stem(w, script)
            return self._stem(kept[-1], script)
        return self._stem(kept[0], script)

    def is_ru_verb(self, s: str) -> bool:
        toks = [w for w in self.plain(s).split() if w not in self.stop["cyr"]]
        return bool(toks) and len(toks[0]) > 4 and toks[0].endswith(self.ru_verb)


@dataclass
class Rules:
    """The loaded rule tier. Built from a resource's dict; pure from then on."""

    resource: Mapping[str, Any]
    sha256: str = ""
    _w: _Words = field(init=False, repr=False)

    def __post_init__(self) -> None:
        r = self.resource
        if r.get("version") != RESOURCE_VERSION:
            raise ContractViolation("property rules: not a resource of this version")
        w = self._w = _Words(r["norm"])
        self._class = {c: (str(v), str(g)) for c, (v, g) in r["classes"].items()}
        self._order = {c: i for i, c in enumerate(self._class)}
        self._phrases: dict[str, list[str]] = {}
        self._prefixes: list[tuple[str, str]] = []
        for cls, words in r["phrases"].items():
            for p in words:
                k = w.plain(p)
                if not k:
                    continue
                self._phrases.setdefault(k, []).append(cls)
                if len(k.split()) >= 2:
                    self._prefixes.append((k, cls))
        self._prefixes.sort(key=lambda kc: -len(kc[0]))
        self._heads: dict[str, dict[str, list[str]]] = {}
        #: (lexicon, head) -> the navigation entries behind it, for the numbering split
        self._nav_heads: dict[tuple[str, str], list[str]] = {}
        for lang, by_class in r["heads"].items():
            hm = self._heads.setdefault(lang, {})
            for cls, words in by_class.items():
                for word in words:
                    k = w.head(word, lang)
                    if cls not in hm.setdefault(k, []):
                        hm[k].append(cls)
                    if cls == _NAVIGATION:
                        self._nav_heads.setdefault((lang, k), []).append(w.plain(word))
        self._suffixes = [(x, cls) for cls, words in r["han_suffixes"].items() for x in words]
        self._suffixes.sort(key=lambda wc: -len(wc[0]))
        numbering = r["numbering"]
        self._numbering = frozenset(w.plain(x) for x in numbering)
        self._numbering_verbatim = frozenset(numbering)
        cit = r["citation"]
        kinds = ("RECORD", "PUBLICATION", "AMBIGUOUS_SOURCE")
        self._source = {w.plain(e): b for b in kinds for e in cit[b]}
        self._source_heads = {
            (lang, w.head(x, lang)): b for b, pairs in cit["heads"].items() for lang, x in pairs
        }
        self._source_prefixes = sorted(
            ((k, b) for k, b in self._source.items() if len(k.split()) >= 2),
            key=lambda kb: -len(kb[0]),
        )
        stray = {_option_of(c) for c in self._class if c not in (_CITATION, _NAVIGATION)}
        if stray - set(CATEGORY_IDS):
            raise ContractViolation("property rules: the resource names a class outside the list")

    def _pick(self, classes: list[str], value_type: str) -> str | None:
        found = list(dict.fromkeys(classes))
        if value_type == "quantity":  # a quantity is never one of the low kinds, numbering apart
            found = [c for c in found if self._class[c][0] != "LOW" or c == _NAVIGATION]
        if len(found) < 2:
            return found[0] if found else None
        high = [c for c in found if self._class[c][0] == "HIGH"] or found
        group = _GROUP_OF_VALUE_TYPE.get(value_type)
        pool = [c for c in high if self._class[c][1] == group] if group else []
        return min(pool or high, key=lambda c: self._order[c])

    def _source_option(self, wording: str, language: str) -> str:
        x = self._w.plain(wording)
        if x in self._source:
            return _SOURCE_KIND[self._source[x]]
        for k, b in self._source_prefixes:
            if x.startswith(k + " "):
                return _SOURCE_KIND[b]
        for lang in _lexica(_script(x), language):
            b = self._source_heads.get((lang, self._w.head(wording, lang)))
            if b:
                return _SOURCE_KIND[b]
        return AMBIGUOUS  # a bibliographic word the split does not name: never a hide kind

    def read(self, wording: str, language: str, value_type: str) -> RuleReading:
        """Phrase, then a phrase as a prefix, then the head word, then a Han ending, then the value type alone."""
        w = self._w
        x = w.plain(wording)

        def named(cls: str, numbering: bool) -> RuleReading:
            if cls == _CITATION:
                return RuleReading(self._source_option(wording, language), True)
            if cls == _NAVIGATION:
                return RuleReading("DOC_NUMBERING" if numbering else "DOC_ANNOTATION", True)
            return RuleReading(_option_of(cls), cls != _VERB_PHRASE)

        if x in self._phrases:
            cls = self._pick(self._phrases[x], value_type)
            if cls:
                return named(cls, x in self._numbering)
        for p, pcls in self._prefixes:
            if x.startswith(p + " "):
                cls = self._pick([pcls], value_type)
                if cls:
                    return named(cls, p in self._numbering)
                break
        script = _script(x)
        for lang in _lexica(script, language):
            hk = w.head(wording, lang)
            if hk == _VERBAL:
                return RuleReading(_VERB_PHRASE, False)
            if hk in self._heads.get(lang, {}):
                cls = self._pick(self._heads[lang][hk], value_type)
                if cls:
                    entries = self._nav_heads.get((lang, hk), [])
                    return named(cls, any(e in self._numbering for e in entries))
        if script == "cyr" and w.is_ru_verb(wording):
            return RuleReading(_VERB_PHRASE, False)
        if script == "han":
            joined = x.replace(" ", "")
            for word, scls in self._suffixes:
                if joined.endswith(word):
                    cls = self._pick([scls], value_type)
                    if cls:
                        # the split reads the LONGEST navigation ending, as the check's kit does
                        return named(cls, self._han_numbering(joined, len(word) >= 2))
        return RuleReading(_BY_VALUE_TYPE.get(value_type, UNCLASSED), False)

    def _han_numbering(self, joined: str, several: bool) -> bool:
        for word, cls in self._suffixes:
            if (len(word) >= 2) == several and joined.endswith(word) and cls == _NAVIGATION:
                return self._w.plain(word) in self._numbering or word in self._numbering_verbatim
        return False


def resource_path() -> Path:
    return Path(os.environ.get(RESOURCE_ENV) or DEFAULT_RESOURCE)


@cache
def _load(path: Path, _stamp: tuple[int, int]) -> Rules:
    raw = path.read_bytes()
    try:
        doc = json.loads(raw)
    except ValueError:
        raise ContractViolation("property rules: the resource is not JSON") from None
    return Rules(doc, hashlib.sha256(raw).hexdigest())


def load_rules() -> Rules:
    """The host's rule tier, read once a process and file state."""
    path = resource_path()
    try:
        st = path.stat()
    except OSError:
        raise ContractViolation(
            f"property rules: no resource on this host ({RESOURCE_ENV}, or the default under models/); "
            "build it with scripts/graph/build_property_rules.py"
        ) from None
    return _load(path, (st.st_mtime_ns, st.st_size))
