"""W1 (OI-487): THE shared semantic claim matcher — "are these two rows the same fact?".

Session 108 found the exact-match flaw everywhere a verdict needed an LLM to reproduce free text
exactly (the T1 scorer, the Fable-silver matcher, single-sighting votes, attribute identity …;
``eval/reports/session-108/exactmatch/``). This module is the ONE replacement mechanism those sites
move to (lanes T/R/T0/X move the callers; this module moves none). Plan and evidence:
``eval/reports/session-108/lanes/m/PLAN.txt`` (row M1, findings F-1..F-4, r1 folds).

Three tiers, each producing a RECORDED state; a per-population :class:`Policy` composes them:

* TIER 1 (deterministic, no model)
  - ``anchor``: the two rows' SOURCE spans overlap. Spans are supplied offsets, or the row's quote
    LOCATED in the source text (byte-exact, then whitespace-collapsed with an offset map back).
    Locating a verbatim quote in the source is the legitimate SOURCE-VERBATIM class (invariant 1),
    with a measured miss rate (lane M probe p06); ``unlocatable`` is its own state, never overlap.
  - ``value``: number multisets (thousands separators, decimal comma; an ambiguous ``1,500`` stays a
    literal) plus SI recompute through :func:`km.claims.si_units.si_recompute` when both sides carry
    a unit; text values agree by source-span overlap or by containment with a 3-character floor
    (containment may only AGREE, never disagree-by-absence of a numeral: ``"1"`` is never inside
    ``"17,443"``).
  - ``entity``: resolved ``entity_id`` equality wins; else normalised containment. There is NO
    cross-slot rule (an entity found inside the other row's VALUE): it blinds the matcher to a wrong
    entity (F-3, probes p10b vs p10c).
  - ``veto``: a closed per-language qualifier lexicon (``data/fact_match/qualifiers.toml``) —
    REFUSE-ONLY; a one-sided qualifier caps the attribute at the middle band.
* TIER 2 (one pinned text embedder): entity/attribute cosines classified into bind / middle / split
  by per-population bands. UNPINNED bands (the shipped policy until the owner pins M4) ABSTAIN:
  every cosine reads ``middle``. The embedder passes an ENGINE-ROOT DOOR (the OI-421 pattern) and a
  sentinel-drift check before its first use (a no-op until M4 pins sentinel pairs in policy.toml — none ship yet).
* TIER 3 (interface only): a :class:`Judge` consulted for UNDECIDED pairs, ONLY under a policy with
  ``tier3_allowed`` (the Fable-silver population). Passing a judge with any other policy RAISES
  (R-108-9 (b): tiers 1-2 govern). The only implementation here is :class:`FileJudge`, a reader of
  FROZEN agent verdicts; nothing in ``src`` produces a verdict.

The verdict is THREE-WAY (MATCH / UNDECIDED / NO_MATCH) and UNDECIDED is never folded into either
side: :func:`align` reports ``match_lower`` (MATCH only) and ``match_upper`` (MATCH + UNDECIDED) and
nothing else. The upper bound is arm-blind by construction (r1 m-2) — it is never a recall reading.

OI-390 (a caller's duty): :func:`align` prefetches every label in one batched pass; a driver that loops
:func:`match_pair` itself MUST call ``embedder.prefetch(labels)`` first, or each pair issues its own serial request.

Pure: no DB, no network except through an injected embedder. NFR-1: the gateway embedder goes
through :class:`km.common.llm.LLMClient` (the local LiteLLM gateway), cache busted (OI-57).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import tomllib
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

from km.claims.identity import _parse_quantity_raw
from km.claims.si_units import si_recompute

Verdict = Literal["MATCH", "UNDECIDED", "NO_MATCH"]
AnchorState = Literal["overlap", "disjoint", "unlocatable", "not_required"]
ValueState = Literal["agree", "partial", "disagree", "unknown"]
EntityState = Literal["id_equal", "id_differ", "contain", "differ", "unknown"]
BandState = Literal["bind", "middle", "split"]
Component = Literal["anchor", "value", "entity", "attribute"]

DATA_DIR = Path(__file__).resolve().parent / "data" / "fact_match"
POLICY_PATH = DATA_DIR / "policy.toml"
LEXICON_PATH = DATA_DIR / "qualifiers.toml"

#: The LiteLLM cache buster every embedding request carries (OI-57).
NO_CACHE = {"cache": {"no-cache": True}}
#: Containment may only agree when the shorter normalised side has at least this many characters
#: (eval E1(c): <= 2-character containment accepted wrong pairs).
MIN_CONTAIN_CHARS = 3
JUDGE_VERDICTS = ("SAME", "DIFFERENT", "UNCLEAR")
COMPONENTS: tuple[Component, ...] = ("anchor", "value", "entity", "attribute")


class FactMatchError(ValueError):
    """A contract violation (bad policy, judge misuse, unpinned construct, bad input)."""


class EmbedderRefused(RuntimeError):
    """The embedder door refused: foreign / unreadable / ambiguous served root, or sentinel drift."""


# ------------------------------------------------------------------------------------ inputs


@dataclass(frozen=True)
class Side:
    """One row of a pair: a gold claim, a silver fact or an extractor claim.

    ``span`` = source character offsets when the producer supplied them (gold, stored claims);
    otherwise ``quote`` is located in the source text passed to :func:`match_pair`.
    """

    entity: str
    attribute: str
    value_raw: str
    quote: str | None = None
    span: tuple[int, int] | None = None
    entity_id: str | None = None
    value_type: str | None = None
    language: str | None = None
    producer: str = "extractor"


def _ws(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _norm(s: str | None) -> str:
    return _ws(unicodedata.normalize("NFKC", s or "")).casefold()


# ------------------------------------------------------------------------------ tier 1: anchor


def locate(text: str, needle: str | None) -> list[tuple[int, int]]:
    """Every occurrence of ``needle`` in ``text`` as SOURCE offsets.

    Byte-exact first; when that finds nothing, a whitespace-collapsed match whose offsets are
    mapped back to the original text. NFKC is deliberately NOT applied (it moves offsets).
    """
    if not text or not needle:
        return []
    out: list[tuple[int, int]] = []
    i = text.find(needle)
    while i >= 0:
        out.append((i, i + len(needle)))
        i = text.find(needle, i + 1)
    if out:
        return out
    target = _ws(needle)
    if not target:
        return []
    # collapse the text, keeping for each collapsed char its source index
    chars: list[str] = []
    src: list[int] = []
    prev_space = True
    for idx, ch in enumerate(text):
        if ch.isspace():
            if prev_space:
                continue
            chars.append(" ")
            src.append(idx)
            prev_space = True
        else:
            chars.append(ch)
            src.append(idx)
            prev_space = False
    collapsed = "".join(chars)
    j = collapsed.find(target)
    while j >= 0:
        out.append((src[j], src[j + len(target) - 1] + 1))
        j = collapsed.find(target, j + 1)
    return out


def _spans(s: Side, text: str | None) -> list[tuple[int, int]]:
    if s.span is not None:
        return [s.span]
    return locate(text or "", s.quote)


def _overlaps(a: Iterable[tuple[int, int]], b: Iterable[tuple[int, int]]) -> int:
    best = 0
    bl = list(b)
    for x in a:
        for y in bl:
            best = max(best, min(x[1], y[1]) - max(x[0], y[0]))
    return best


def anchor_state(a: Side, b: Side, text: str | None) -> AnchorState:
    sa, sb = _spans(a, text), _spans(b, text)
    if not sa or not sb:
        return "unlocatable"
    return "overlap" if _overlaps(sa, sb) > 0 else "disjoint"


def anchor_overlap(a: Side, b: Side, text: str | None) -> int:
    """The largest character overlap of the two rows' source spans (0 when none / unlocatable)."""
    return _overlaps(_spans(a, text), _spans(b, text))


# ------------------------------------------------------------------------------- tier 1: value

_SPACE_CHARS = "   "
_AMBIGUOUS_RE = re.compile(r"\d+,\d{3}|[1-9]\d{0,2}\.\d{3}")
_NUM_RE = re.compile(r"\d{1,3}(?:[ ']\d{3})+(?!\d)|\d+(?:[.,]\d+)?")


def numbers(s: str) -> Counter:
    """The multiset of numerals in ``s``. ``1 250 000`` -> 1250000.0; ``1,6`` -> 1.6. AMBIGUOUS forms stay the
    LITERAL string: ``1,500`` (RU decimal or EN thousands — the identity.py F2 rule) and ``1.500`` (EN decimal or
    DE thousands, M1 review MINOR-2); a literal only ever AGREES with the same literal, and a mismatch it could
    explain reads ``unknown``, never ``disagree`` (:func:`value_state`)."""
    t = unicodedata.normalize("NFKC", s or "")
    for ch in _SPACE_CHARS:
        t = t.replace(ch, " ")
    out: Counter = Counter()
    for tok in _NUM_RE.findall(t):
        if " " in tok or "'" in tok:
            out[float(tok.replace(" ", "").replace("'", ""))] += 1
        elif _AMBIGUOUS_RE.fullmatch(tok):
            out[tok] += 1
        else:
            out[float(tok.replace(",", "."))] += 1
    return out


def _si(value_raw: str):
    # F-2 (session 136, lane TRACKB): fold the SAME whitespace codepoints numbers() folds before the quantity parse, so a
    # thousands separator written as U+00A0 / U+202F / U+2009 ("17 800 ч") reads as the ASCII form. Local to
    # fact_match: identity._parse_quantity_raw (cluster keys) is not changed. No NFKC here — it would rewrite unit
    # symbols ("m²" -> "m2") the SI table reads.
    t = value_raw or ""
    for ch in _SPACE_CHARS:
        t = t.replace(ch, " ")
    parsed = _parse_quantity_raw(t)
    if parsed is None:
        return None
    number, unit = parsed
    if not unit:
        return None
    return si_recompute(number, unit)


def _si_agree(a, b, rel_tol: float) -> bool:
    if a.dimension != b.dimension:
        return False
    return math.isclose(a.value, b.value, rel_tol=rel_tol, abs_tol=0.0)


def _check_extent_ratio(t: object, where: str) -> float | None:
    if t is None:
        return None
    if isinstance(t, bool) or not isinstance(t, int | float) or not (0.0 < float(t) <= 1.0):
        raise FactMatchError(f"{where}: value_extent_min_ratio = {t!r} must be a number in (0, 1]")
    return float(t)


def value_extent_ratio(a: str, b: str, text: str | None = None) -> float:
    """How much of the longer value the shorter one covers (revision 2, session-117 lane R1 PLAN row R1.1).

    When one normalised value CONTAINS the other: len(shorter) / len(longer) of the normalised strings. Otherwise the
    best intersection-over-union of the two values' LOCATED source spans (0.0 when unlocatable or disjoint). The
    session-117 lane R1 probe p01 demonstration (``p01_dev_extent_sweep_lib._ratio``) computes exactly this."""
    x, y = _norm(a), _norm(b)
    if x and y and (x in y or y in x):
        return min(len(x), len(y)) / max(len(x), len(y))
    best = 0.0
    lb = locate(text or "", b)
    for p in locate(text or "", a):
        for q in lb:
            inter = min(p[1], q[1]) - max(p[0], q[0])
            if inter > 0:
                best = max(best, inter / (max(p[1], q[1]) - min(p[0], q[0])))
    return best


def value_state(
    a: str,
    b: str,
    *,
    text: str | None = None,
    rel_tol: float = 1e-6,
    extent_min_ratio: float | None = None,
) -> ValueState:
    """Do two value strings state the same value? (see the module docstring, tier 1 value).

    ``extent_min_ratio`` (a policy's ``value_extent_min_ratio``; None = revision 1, byte for byte): on the TEXT path a
    containment / source-overlap AGREE between two UNEQUAL normalised values stands only when
    :func:`value_extent_ratio` >= the ratio; otherwise ``partial`` (-> UNDECIDED, never a negative — split over merge).
    It can only move ``agree`` to ``partial``; equal values and the numeral / SI path are untouched."""
    extent_min_ratio = _check_extent_ratio(extent_min_ratio, "value_state")
    if not _norm(a) or not _norm(b):
        return "unknown"
    na, nb = numbers(a), numbers(b)
    if bool(na) != bool(nb):
        # a numeral on ONE side only (a footnote "[2]", a count dropped from a span): at best an
        # extent difference — PARTIAL when the text rules agree; otherwise a NEGATIVE only from the source
        return "partial" if _text_agree(a, b, text) else _source_negative(a, b, text)
    if na and nb:
        ambiguous = any(isinstance(k, str) for k in (*na, *nb))
        sa, sb = (None, None) if ambiguous else (_si(a), _si(b))
        if na == nb:
            if sa is not None and sb is not None and not _si_agree(sa, sb, rel_tol):
                return "disagree"  # "1.6 MPa" vs "1.6 kPa"; "5 kg" vs "5 m"
            return "agree"
        if (
            sa is not None
            and sb is not None
            and sum(na.values()) == 1
            and sum(nb.values()) == 1
            and _si_agree(sa, sb, rel_tol)
        ):
            return "agree"  # "1.6 MPa" vs "1600 kPa"
        if na and nb and (not (na - nb) or not (nb - na)):
            return "partial"  # one side's numerals a sub-multiset of the other's (extent)
        if ambiguous and _readings_meet(na, nb):
            return "unknown"  # "1.500 kW" vs "1500 kW": a DE thousands reading would agree
        return "disagree"
    # no numerals: string INEQUALITY between two LLM values is never a negative (M1 review MAJOR-1,
    # owner rule session 108); only two values LOCATED in the source at disjoint spans disagree
    if not _text_agree(a, b, text):
        return _source_negative(a, b, text)
    if (
        extent_min_ratio is not None
        and _norm(a) != _norm(b)
        and value_extent_ratio(a, b, text) < extent_min_ratio
    ):
        return "partial"  # revision 2: the extents differ — one value is only a piece of the other
    return "agree"


def _readings(c: Counter) -> list[Counter]:
    """Every reading of a numeral multiset with each ambiguous literal read as decimal OR thousands."""
    outs = [Counter()]
    for k, n in c.items():
        if isinstance(k, str):
            alts = (float(k.replace(",", ".")), float(k.replace(",", "").replace(".", "")))
        else:
            alts = (k,)
        outs = [o + Counter({alt: n}) for o in outs for alt in alts]
    return outs


def _readings_meet(na: Counter, nb: Counter) -> bool:
    return any(x == y for x in _readings(na) for y in _readings(nb))


def _source_negative(a: str, b: str, text: str | None) -> ValueState:
    """The ONLY text-value negative: both values LOCATED in the source text at disjoint spans (a
    SOURCE-VERBATIM comparison, invariant 1). Anything else is ``unknown`` (-> UNDECIDED)."""
    if text:
        la, lb = locate(text, a), locate(text, b)
        if la and lb and _overlaps(la, lb) <= 0:
            return "disagree"
    return "unknown"


def _text_agree(a: str, b: str, text: str | None) -> bool:
    x, y = _norm(a), _norm(b)
    short, long_ = (x, y) if len(x) <= len(y) else (y, x)
    if len(short) >= MIN_CONTAIN_CHARS and short in long_:
        return True
    return bool(text) and _overlaps(locate(text or "", a), locate(text or "", b)) > 0


# ------------------------------------------------------------------------------ tier 1: entity


_DETERMINER = re.compile(r"^(?:the|a|an) ")


def _entity_norm(s: str | None) -> str:
    """:func:`_norm` minus ONE leading English determiner — the scorer's own convention
    (``km.evalx.scoring.extraction._norm``): "the pad" is contained in "one-time pad"."""
    return _DETERMINER.sub("", _norm(s), count=1)


def entity_state(a: Side, b: Side) -> EntityState:
    if a.entity_id and b.entity_id:
        return "id_equal" if a.entity_id == b.entity_id else "id_differ"
    x, y = _entity_norm(a.entity), _entity_norm(b.entity)
    if not x or not y:
        return "unknown"
    short, long_ = (x, y) if len(x) <= len(y) else (y, x)
    if short == long_ or (len(short) >= MIN_CONTAIN_CHARS and short in long_):
        return "contain"
    return "differ"  # below the 3-character floor containment is not evidence (M1 review MINOR-3): tier 2 decides


# --------------------------------------------------------------------------- tier 1: qualifier


@dataclass(frozen=True)
class Lexicon:
    classes: dict[str, tuple[re.Pattern[str], ...]]
    year_classes: bool
    sha256: str


_YEAR_RE = re.compile(r"(?<!\d)(1[89]\d\d|20\d\d)(?!\d)")


@cache
def load_lexicon(path: Path = LEXICON_PATH) -> Lexicon:
    raw = path.read_bytes()
    d = tomllib.loads(raw.decode("utf-8"))
    classes = {
        name: tuple(re.compile(p, re.IGNORECASE) for p in pats)
        for name, pats in sorted(d.get("classes", {}).items())
    }
    if not classes:
        raise FactMatchError(f"{path}: no qualifier classes")
    return Lexicon(classes, bool(d.get("year_classes", False)), hashlib.sha256(raw).hexdigest())


def qualifier_classes(label: str, lexicon: Lexicon | None = None) -> frozenset[str]:
    lex = lexicon or load_lexicon()
    s = _norm(label)
    out = {name for name, pats in lex.classes.items() if any(p.search(s) for p in pats)}
    if lex.year_classes:
        out |= {f"Y{y}" for y in _YEAR_RE.findall(s)}
    return frozenset(out)


def qualifier_veto(a: str, b: str, lexicon: Lexicon | None = None) -> bool:
    """REFUSE-ONLY: both labels carry qualifier classes and the class sets differ."""
    qa, qb = qualifier_classes(a, lexicon), qualifier_classes(b, lexicon)
    return bool(qa) and bool(qb) and qa != qb


def one_sided_qualifier(a: str, b: str, lexicon: Lexicon | None = None) -> bool:
    qa, qb = qualifier_classes(a, lexicon), qualifier_classes(b, lexicon)
    return bool(qa) != bool(qb)


# ------------------------------------------------------------------------------- tier 2: bands


@dataclass(frozen=True)
class Band:
    """bind >= hi, split < lo, middle otherwise. Unpinned (either None) = ALWAYS middle."""

    hi: float | None = None
    lo: float | None = None

    def __post_init__(self) -> None:
        if self.hi is not None and self.lo is not None and self.hi < self.lo:
            raise FactMatchError(f"band hi {self.hi} < lo {self.lo}")

    @property
    def pinned(self) -> bool:
        return self.hi is not None and self.lo is not None

    def classify(self, cos: float | None) -> BandState:
        if cos is None or not self.pinned:
            return "middle"
        assert self.hi is not None and self.lo is not None
        if cos >= self.hi:
            return "bind"
        if cos < self.lo:
            return "split"
        return "middle"


@dataclass(frozen=True)
class Policy:
    id: str
    required: frozenset[Component]
    tier3_allowed: bool
    attribute_band: Band = field(default_factory=Band)
    entity_band: Band = field(default_factory=Band)
    value_rel_tol: float = 1e-6
    sha256: str = ""
    description: str = ""
    #: revision 2 (session-117 lane R1 PLAN row R1.1): the TEXT-path extent floor of :func:`value_state`;
    #: None (key absent in policy.toml) = revision 1's value rule, byte for byte
    value_extent_min_ratio: float | None = None


def _band(d: dict | None) -> Band:
    d = d or {}
    return Band(hi=d.get("hi"), lo=d.get("lo"))


@cache
def load_policies(path: Path = POLICY_PATH) -> dict[str, Policy]:
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    d = tomllib.loads(raw.decode("utf-8"))
    out: dict[str, Policy] = {}
    for pid, p in sorted(d.get("policy", {}).items()):
        req = frozenset(p.get("required", []))
        bad = req - set(COMPONENTS)
        if bad or not req:
            raise FactMatchError(f"{path}: policy {pid} required={sorted(req)} invalid")
        out[pid] = Policy(
            id=pid,
            required=frozenset(c for c in COMPONENTS if c in req),
            tier3_allowed=bool(p.get("tier3_allowed", False)),
            attribute_band=_band(p.get("attribute_band")),
            entity_band=_band(p.get("entity_band")),
            value_rel_tol=float(p.get("value_rel_tol", 1e-6)),
            sha256=sha,
            description=str(p.get("description", "")),
            value_extent_min_ratio=_check_extent_ratio(
                p.get("value_extent_min_ratio"), f"{path}: policy {pid}"
            ),
        )
    if not out:
        raise FactMatchError(f"{path}: no policies")
    return out


@cache
def embedder_settings(path: Path = POLICY_PATH) -> dict[str, Any]:
    d = tomllib.loads(path.read_text(encoding="utf-8"))
    emb = d.get("embedder") or {}
    sentinels = {(str(s["a"]), str(s["b"])): float(s["cos"]) for s in emb.get("sentinel", []) or []}
    return {
        "root": str(emb.get("root") or ""),
        "sentinel_tolerance": float(emb.get("sentinel_tolerance", 1e-3)),
        "sentinels": sentinels,
    }


# ----------------------------------------------------------------------------- tier 2: embedder


class Embedder(Protocol):
    root: str

    def cosine(self, a: str, b: str) -> float: ...


RootReader = Callable[[str, str | None, str | None], list[str]]


def _default_root_reader(alias: str, base_url: str | None, api_key: str | None) -> list[str]:
    from km.common.serving import served_model_roots

    return served_model_roots(alias, base_url=base_url, api_key=api_key)


class GatewayEmbedder:
    """Unit vectors for short labels through the local gateway, behind an ENGINE-ROOT DOOR.

    Before any use: the served root(s) behind ``alias`` must be exactly ``[pinned_root]`` — an empty
    reading (unreadable / not served), an ambiguous one (> 1 root) or a foreign root REFUSES, with
    no bypass (the OI-421 certified-root pattern). Then every pinned sentinel pair is re-embedded
    and a cosine drift beyond ``sentinel_tolerance`` refuses. Every request carries the cache
    buster; vectors are cached in-process keyed by text (one root per instance).
    """

    def __init__(
        self,
        llm: Any,
        *,
        alias: str,
        pinned_root: str,
        root_reader: RootReader | None = None,
        sentinels: dict[tuple[str, str], float] | None = None,
        sentinel_tolerance: float = 1e-3,
        batch: int = 62,
    ) -> None:
        if not pinned_root:
            raise EmbedderRefused("no pinned embedder root")
        reader = root_reader or _default_root_reader
        roots = list(reader(alias, getattr(llm, "base_url", None), getattr(llm, "api_key", None)))
        if not roots:
            raise EmbedderRefused(f"{alias}: served root unreadable (empty reading)")
        if len(roots) > 1:
            raise EmbedderRefused(f"{alias}: served root ambiguous {roots}")
        if roots[0] != pinned_root:
            raise EmbedderRefused(f"{alias}: foreign served root {roots[0]!r} != {pinned_root!r}")
        self.llm = llm
        self.alias = alias
        self.root = pinned_root
        self.batch = max(1, batch)
        self._vec: dict[str, list[float]] = {}
        for (a, b), want in (sentinels or {}).items():
            got = self.cosine(a, b)
            if abs(got - want) > sentinel_tolerance:
                raise EmbedderRefused(
                    f"{alias}: sentinel drift on ({a!r}, {b!r}): {got:.6f} vs pinned {want:.6f}"
                )

    def prefetch(self, texts: Iterable[str]) -> None:
        todo = sorted({t for t in texts if t and t not in self._vec})
        for i in range(0, len(todo), self.batch):
            chunk = todo[i : i + self.batch]
            vecs = self.llm.embed_texts(chunk, model=self.alias, extra_body=NO_CACHE)
            if len(vecs) != len(chunk):
                raise EmbedderRefused(f"{self.alias}: {len(vecs)} vectors for {len(chunk)} texts")
            for t, v in zip(chunk, vecs, strict=True):
                n = math.sqrt(sum(x * x for x in v))
                if n == 0:
                    raise EmbedderRefused(f"{self.alias}: zero vector for {t!r}")
                self._vec[t] = [x / n for x in v]

    def cosine(self, a: str, b: str) -> float:
        self.prefetch((a, b))
        return sum(x * y for x, y in zip(self._vec[a], self._vec[b], strict=True))


# ------------------------------------------------------------------------------ tier 3: judge


class JudgeVerdict(NamedTuple):
    verdict: str  # one of JUDGE_VERDICTS
    rationale: str = ""


class Judge(Protocol):
    def verdict(self, pair_id: str) -> JudgeVerdict | None: ...


class FileJudge:
    """FROZEN agent verdicts (jsonl: pair_id, verdict, rationale), pinned by sha256 of the file."""

    def __init__(self, path: Path, expected_sha256: str) -> None:
        raw = Path(path).read_bytes()
        got = hashlib.sha256(raw).hexdigest()
        if got != expected_sha256:
            raise FactMatchError(f"{path}: sha256 {got} != pinned {expected_sha256}")
        self._v: dict[str, JudgeVerdict] = {}
        for n, line in enumerate(raw.decode("utf-8").splitlines(), 1):
            if not line.strip():
                continue
            row = json.loads(line)
            v = row.get("verdict")
            if v not in JUDGE_VERDICTS:
                raise FactMatchError(f"{path}:{n}: verdict {v!r} not in {JUDGE_VERDICTS}")
            pid = str(row["pair_id"])
            if pid in self._v:
                raise FactMatchError(f"{path}:{n}: duplicate pair_id {pid}")
            self._v[pid] = JudgeVerdict(v, str(row.get("rationale", "")))

    def verdict(self, pair_id: str) -> JudgeVerdict | None:
        return self._v.get(pair_id)


# ------------------------------------------------------------------------------------ verdicts


@dataclass(frozen=True)
class PairVerdict:
    verdict: Verdict
    decided_by: str  # tier1 | tier2 | tier3
    anchor: AnchorState
    value: ValueState
    entity: EntityState
    entity_cos: float | None
    entity_band: BandState
    attribute_cos: float | None
    attribute_band: BandState
    veto: bool
    one_sided_qualifier: bool
    policy_id: str
    policy_sha: str
    lexicon_sha: str
    embedder_root: str | None
    judge: str | None = None
    #: M1 review MINOR-1: an abstaining (unpinned) band and a fitted one are told apart in every record
    attribute_band_pinned: bool = False
    entity_band_pinned: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _cos(embedder: Embedder | None, a: str, b: str) -> float | None:
    if embedder is None or not a or not b:
        return None
    if _norm(a) == _norm(b):
        return 1.0
    return float(embedder.cosine(a, b))


def match_pair(
    a: Side,
    b: Side,
    *,
    policy: Policy,
    text: str | None = None,
    embedder: Embedder | None = None,
    judge: Judge | None = None,
    pair_id: str | None = None,
    lexicon: Lexicon | None = None,
) -> PairVerdict:
    """The three-way verdict for ONE pair under ``policy`` (see the module docstring)."""
    if judge is not None and not policy.tier3_allowed:
        raise FactMatchError(
            f"policy {policy.id}: tier 3 (a judge) is not allowed — tiers 1-2 govern (R-108-9 (b))"
        )
    lex = lexicon or load_lexicon()
    req = policy.required
    anchor: AnchorState = anchor_state(a, b, text) if "anchor" in req else "not_required"
    value: ValueState = (
        value_state(
            a.value_raw,
            b.value_raw,
            text=text,
            rel_tol=policy.value_rel_tol,
            extent_min_ratio=policy.value_extent_min_ratio,
        )
        if "value" in req
        else "unknown"
    )
    ent = entity_state(a, b)
    ent_cos = _cos(embedder, a.entity, b.entity) if ent in ("differ", "unknown") else None
    ent_band = policy.entity_band.classify(ent_cos) if ent_cos is not None else "middle"
    veto = qualifier_veto(a.attribute, b.attribute, lex)
    one_sided = one_sided_qualifier(a.attribute, b.attribute, lex)
    attr_cos: float | None = None
    attr_band: BandState = "middle"
    if "attribute" in req:
        if _norm(a.attribute) and _norm(a.attribute) == _norm(b.attribute):
            # identical labels AGREE at tier 1 (an equality used only to agree can never mint the
            # exact-match flaw: a differently worded label falls through to tier 2, never to NO_MATCH)
            attr_cos, attr_band = 1.0, "bind"
        else:
            attr_cos = _cos(embedder, a.attribute, b.attribute)
            attr_band = policy.attribute_band.classify(attr_cos)
    if attr_band == "bind" and one_sided and _norm(a.attribute) != _norm(b.attribute):
        attr_band = "middle"  # a one-sided qualifier may not BIND (lane M plan M1 veto)

    entity_ok = ent in ("id_equal", "contain") or ent_band == "bind"
    entity_no = ent == "id_differ" or ent_band == "split"
    decided_by = "tier1"
    verdict: Verdict
    if (
        ("anchor" in req and anchor == "disjoint")
        or ("value" in req and value == "disagree")
        or veto
    ):
        verdict = "NO_MATCH"
    elif "entity" in req and ent == "id_differ":
        verdict = "NO_MATCH"  # resolved entity ids differ: a tier-1 fact (M1 review NIT-1)
    elif ("entity" in req and entity_no) or ("attribute" in req and attr_band == "split"):
        verdict, decided_by = "NO_MATCH", "tier2"
    else:
        ok = (
            ("anchor" not in req or anchor == "overlap")
            and ("value" not in req or value == "agree")
            and ("entity" not in req or entity_ok)
            and ("attribute" not in req or attr_band == "bind")
        )
        verdict = "MATCH" if ok else "UNDECIDED"
        used_t2 = ("entity" in req and ent not in ("id_equal", "contain")) or (
            "attribute" in req and attr_cos != 1.0
        )
        decided_by = "tier2" if (used_t2 or verdict == "UNDECIDED") else "tier1"
    judged: str | None = None
    if verdict == "UNDECIDED" and judge is not None and pair_id is not None:
        jv = judge.verdict(pair_id)
        if jv is not None and jv.verdict in ("SAME", "DIFFERENT"):
            verdict = "MATCH" if jv.verdict == "SAME" else "NO_MATCH"
            decided_by = "tier3"
            judged = jv.verdict
    return PairVerdict(
        verdict=verdict,
        decided_by=decided_by,
        anchor=anchor,
        value=value,
        entity=ent,
        entity_cos=ent_cos,
        entity_band=ent_band,
        attribute_cos=attr_cos,
        attribute_band=attr_band,
        veto=veto,
        one_sided_qualifier=one_sided,
        policy_id=policy.id,
        policy_sha=policy.sha256,
        lexicon_sha=lex.sha256,
        embedder_root=getattr(embedder, "root", None),
        attribute_band_pinned=policy.attribute_band.pinned,
        entity_band_pinned=policy.entity_band.pinned,
        judge=judged,
    )


# ------------------------------------------------------------------------------------- align

_RANK = {"MATCH": 2, "UNDECIDED": 1, "NO_MATCH": 0}


@dataclass(frozen=True)
class Bounds:
    """How many gold rows found a partner. ONLY named bounds — never a bare recall/f1 (r1 m-2):
    ``match_upper`` counts UNDECIDED pairs and is arm-blind, so it is never a recall reading."""

    match_lower: int
    match_upper: int
    n_gold: int
    n_pred: int
    #: MINOR-1: False while the policy's bands are unpinned — match_lower is then an identical-label lower bound
    bands_pinned: bool = False

    def as_dict(self) -> dict[str, int | bool]:
        return {
            "match_lower": self.match_lower,
            "match_upper": self.match_upper,
            "n_gold": self.n_gold,
            "n_pred": self.n_pred,
            "bands_pinned": self.bands_pinned,
        }


@dataclass(frozen=True)
class AlignResult:
    pairs: list[tuple[int, int, Any]]
    bounds: Bounds


def greedy_align(
    golds: Sequence[Any],
    preds: Sequence[Any],
    verdict_of: Callable[[Any, Any], str],
    overlap_of: Callable[[Any, Any], int],
    start_of: Callable[[Any], tuple[int, int]],
    *,
    pred_start_of: Callable[[Any], tuple[int, int]] | None = None,
) -> list[tuple[int, int, str]]:
    """The scorer's greedy alignment (``km.evalx.scoring.extraction._align_claims``) generalised:
    gold rows in (start, index) order; each takes the unused pred with the best
    (verdict rank, overlap, pred start, pred end, pred index); NO_MATCH and non-overlapping preds
    are never taken. With a two-valued verdict this IS the scorer's rule (pinned by test)."""
    used: set[int] = set()
    out: list[tuple[int, int, str]] = []
    order = sorted(range(len(golds)), key=lambda i: (start_of(golds[i])[0], i))
    for gi in order:
        g = golds[gi]
        best: tuple | None = None
        best_v = "NO_MATCH"
        for pi, p in enumerate(preds):
            if pi in used:
                continue
            ov = overlap_of(g, p)
            if ov <= 0:
                continue
            v = verdict_of(g, p)
            if v == "NO_MATCH":
                continue
            ps, pe = (pred_start_of or start_of)(p)
            cand = (-_RANK[v], -ov, ps, pe, pi)
            if best is None or cand < best:
                best, best_v = cand, v
        if best is not None:
            used.add(best[4])
            out.append((gi, best[4], best_v))
    return out


def align(
    golds: Sequence[Side],
    preds: Sequence[Side],
    *,
    policy: Policy,
    text: str | None = None,
    embedder: Embedder | None = None,
) -> AlignResult:
    """Align gold/silver rows to predicted rows under ``policy`` and report both bounds.

    No judge parameter: a consumer that uses tier 3 resolves UNDECIDED pairs itself through
    :func:`match_pair`, so the bounds here are always the tiers-1-2 reading.
    """
    verdicts: dict[tuple[int, int], PairVerdict] = {}
    prefetch = getattr(embedder, "prefetch", None)
    if callable(prefetch):
        prefetch({s.attribute for s in [*golds, *preds]} | {s.entity for s in [*golds, *preds]})

    # keyed by INDEX, never by object identity (M1 review NIT-2: one Side object twice would collide)
    def verdict_of(gi: int, pi: int) -> str:
        v = match_pair(golds[gi], preds[pi], policy=policy, text=text, embedder=embedder)
        verdicts[(gi, pi)] = v
        return v.verdict

    def start_of(s: Side) -> tuple[int, int]:
        sp = _spans(s, text)
        return sp[0] if sp else (10**9, 10**9)

    raw = greedy_align(
        list(range(len(golds))),
        list(range(len(preds))),
        verdict_of,
        lambda gi, pi: anchor_overlap(golds[gi], preds[pi], text),
        lambda gi: start_of(golds[gi]),
        pred_start_of=lambda pi: start_of(preds[pi]),
    )
    pairs = [(gi, pi, verdicts[(gi, pi)]) for gi, pi, _v in raw]
    lower = sum(1 for _g, _p, v in pairs if v.verdict == "MATCH")
    pinned = policy.attribute_band.pinned and policy.entity_band.pinned
    return AlignResult(
        pairs, Bounds(lower, len(pairs), len(golds), len(preds), bands_pinned=pinned)
    )


# ------------------------------------------------------------------------------------- split


def split_side(unit_id: str) -> Literal["dev", "heldout"]:
    """The C0 dev/held-out split (r1 M-1/n-2): sha256 parity of the SPLIT UNIT (passage / chunk /
    entity group id), never of a pair id — so no unit sits on both sides. ONE definition shared by
    the draw and the fit/read scripts."""
    if not unit_id:
        raise FactMatchError("split_side: empty unit id")
    return "heldout" if hashlib.sha256(unit_id.encode("utf-8")).digest()[-1] & 1 else "dev"
