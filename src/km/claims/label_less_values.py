"""OI-1303 — LABEL-LESS VALUES: a value-only claim whose meaning lived in a layout the text lost is not minted.

Session 147 (D-3204; the cause read ``km-runs/s147/oi1303/ANSWER.txt``). A table that a PDF table detector misses
reaches canon one cell per line, a figure transcription prints a table, a nameplate, a legend or an axis as bare
strings, and the extractor answers ``fact`` for each bare cell, inventing a generic attribute ('value', 'range',
'level') and taking the nearest name as subject. Nothing downstream catches it: support checks the VALUE and the
ENTITY, never whether the ATTRIBUTE is printed. This module is the OI-1226 principle (the cell boundary cannot be
recovered, so no fact is taken; the text stays findable) applied per CLAIM at resolve's staging choke point.

REGIONS (label-less text):

* ``R-a`` — a figure-text body: the claim's staged ``figure_text`` FACT (extract, every lever state; no text read);
* ``R-b`` — a CELL RUN of the chunk text (:func:`cell_runs`): >= :data:`CELL_RUN_MIN_LINES` consecutive non-blank
  cell lines, >= :data:`CELL_RUN_MIN_VALUE_LINES` of them value-only.

The CITED UNIT is the support record's ``span`` (canon), or the claim's own span when there is none. It is VALUE-ONLY
(:func:`unit_is_value_only`) when, after removing the value (the support record's value anchor unless it is the whole
unit, every occurrence of ``value_raw``, every number), no letter is left but unit tokens the SI vocabulary resolves
(:mod:`km.claims.si_units`) and range words (``to``, ``bis``, ``до``, ``تا`` ...).

RULES (inside a region, on a value-only unit only). FAIL OPEN (review r1 ruling, as for the reference fix D-3224): a
value is dropped only when it is POSITIVELY label-less; anything else is kept. One rule (the ladder rules V2 were
REMOVED, D-3239: a ladder shape is no evidence against labels printed elsewhere in the table):

* ``V1`` (unbound value): no content token of the claim's attribute surface (nor of its ``attribute_hint``'s
  canonical name or aliases) is printed in the chunk outside the value or in its section path (the support
  validator's fold, the COLUMN BINDING 5-character token prefix; for a script written without spaces a >= 2-character
  substring, or a one-character label as a whole token).

KEEP-CASES by construction: a value printed WITH its label on its line ('Rated current 2 A', 'Low 0-10') is not
value-only; stacked labels, column-wise nameplates and headed tables keep their claims because the label is printed in
the chunk; prose is in no region.

THE LEVER ``[claims].label_less_value_drop`` — km.toml-only (the ``claims.`` prefix is not admin-editable), STRICT
bool, code default FALSE = today's mint byte for byte. The decision is computed in EVERY lever state and one census
row per resolved document (:data:`AUDIT_ACTION`, counts and ids only) says what a dark lever WOULD drop; only with the
lever on is a dropped claim skipped before it is staged (no entity plan from it, no claim row, no cluster). The claim
stays in ``km.chunk_extractions`` and the text stays retrievable. RESOLVE IS INSERT-ONLY: switching on removes nothing
already minted; reversal = lever off + re-resolve (the payload is durable).

ONE VIEW (review r1 B1, M2): with the lever on, resolve AND relate read the same filtered view of the staged payloads
(:func:`view`): the dropped claims and every relation whose exact quote lies only inside dropped units are left out,
so no mention, plan, evidence or relation end is built from them; the stored payloads are never changed.

v2 (OI-1317) binds V1 closer to tables: fenced text, a code listing and prose set one word to a line are no cell run
(:func:`cell_runs`); a label made only of digits ('31-85') and a capital letter standing alone ('(K)') are labels.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from sqlalchemy import text as sqltext

from km.claims import si_units
from km.claims.catch_all_twin import TwinReport
from km.claims.staged_filters import exclude
from km.claims.support_folds import fold_text, rules_for_language
from km.common.config import ConfigError, cfg_value
from km.ingest.collapsed_rows import spaced_script_letter

#: The km.toml key, dotted.
CONFIG_KEY = "claims.label_less_value_drop"
#: Code default: OFF (dark) — today's mint.
DROP_DEFAULT: bool = False
VERSION = "label-less-value-v2"
#: One census row per resolved document, in every lever state.
AUDIT_ACTION = "claim.label_less_value"
#: The instrumented-events class (info, unthrottled): a document whose claims the lever ON did not mint.
DEGRADATION_CLASS = "claims.label_less_value_drop"
#: Claim ids kept in the census row (counts are exact beyond it).
MAX_IDS = 100

REGION_FIGURE = "R-a"
REGION_CELLS = "R-b"
RULE_UNBOUND = "V1"

#: Cell-run constants: provisional, pinned by synthetic tests per kind, never tuned to a store count.
CELL_RUN_MIN_LINES = 6
CELL_RUN_MIN_VALUE_LINES = 3
CELL_LINE_MAX_CHARS = 32
CELL_LINE_MAX_WORDS = 4
#: COLUMN BINDING's prefix (support.validate, Q6).
PREFIX = 5
#: A script written without spaces: a >= 2-character substring of the attribute.
UNSPACED_MIN = 2

#: Words that join or open a range or a bound; letters, so the value-only test must strip them (closed set).
RANGE_WORDS = frozenset(
    {
        "to",
        "from",
        "bis",
        "von",
        "à",
        "a",
        "de",
        "al",
        "del",
        "hasta",
        "desde",
        "até",
        "tot",
        "van",
        "do",
        "od",
        "от",
        "до",
        "по",
        "з",
        "تا",
        "از",
        "الى",
        "إلى",
        "से",
        "तक",
        "至",
        "到",
        "から",
        "まで",
        "부터",
        "까지",
    }
)

# --------------------------------------------------------------------------- config


def enabled(cfg: dict | None) -> bool:
    """Is ``[claims].label_less_value_drop`` on? ABSENT => False. STRICT: a non-boolean raises (a quoted "false" is
    truthy and would silently switch the drop ON)."""
    value = cfg_value(cfg or {}, CONFIG_KEY, DROP_DEFAULT)
    if not isinstance(value, bool):
        raise ConfigError(
            f"{CONFIG_KEY} must be a TOML boolean, got {value!r} ({type(value).__name__}): a quoted 'false' is "
            "truthy and would silently switch the label-less value drop ON"
        )
    return value


# --------------------------------------------------------------------------- text primitives

#: Bidi and zero-width marks a writer puts beside numbers (collapsed_rows' class); removed before any test.
_MARKS_RE = re.compile("[\u061c\u200b\u200e\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]")
_SIGN = "+\\-\u2212"
#: A number AFTER digit folding: an optional sign, digits, then decimal / grouping groups (comma, point, the Arabic
#: decimal and thousands separators). Not glued to a preceding letter ('Q1' is a label, not a number).
_NUM = rf"[{_SIGN}]?\d+(?:[.,\u066b\u066c]\d+)*"
_NUM_RE = re.compile(rf"(?<![^\W\d_]){_NUM}")
_FENCE_RE = re.compile(r"^\s*(?:`{3,}|~{3,})")
_KV_LINE = re.compile(r"^\s*[\"']?[\w.\-]+[\"']?\s*[:=]\s*\S")
_SENTENCE_GOES_ON = re.compile(r"[.!?\u3002\uff01\uff1f](?=\s+\S)")


def fold_digits(s: str) -> str:
    """Marks removed; every decimal digit of any script (Persian, Arabic-Indic, Devanagari, full-width ...) as ASCII."""
    s = _MARKS_RE.sub("", s)
    if s.isascii():
        return s
    out = []
    for ch in s:
        if ch.isdigit() and not ch.isascii():
            d = unicodedata.decimal(ch, None)
            out.append(str(d) if d is not None else ch)
        else:
            out.append(ch)
    return "".join(out)


def _has_letter(s: str) -> bool:
    return any(unicodedata.category(c)[0] == "L" for c in s)


def _word_runs(s: str) -> list[str]:
    """Runs of letters, marks and digits (a Devanagari vowel sign or an Arabic diacritic stays inside its word)."""
    out: list[str] = []
    cur: list[str] = []
    for c in s:
        if unicodedata.category(c)[0] in "LMN":
            cur.append(c)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


def _is_unit_token(tok: str) -> bool:
    try:
        return si_units._parse_unit(tok) is not None
    except Exception:  # noqa: BLE001 — a parser refusal is "not a unit"
        return False


#: The placeholder a removed number leaves, so a unit symbol or a range word can be read by its POSITION.
_NUM_MARK = "\x00"


def _without_numbers(s: str) -> str:
    return _NUM_RE.sub(f" {_NUM_MARK} ", fold_digits(s))


def _residual_letter_free(s: str) -> bool:
    """No letter is left in ``s`` (numbers replaced by :data:`_NUM_MARK`) but SI unit tokens and range words. A unit
    token counts only right after a number ('2 A', '30 mm'; a label in front, 'min 10', 'in 5', 'год 2019', is a word),
    a one-letter range word only between two numbers ('10 a 20'), a longer one beside one ('до 20', '10 to 20'): a row
    label 'A' is a letter, not a unit or a range."""
    pieces = s.split()
    for k, piece in enumerate(pieces):
        if piece == _NUM_MARK:
            continue
        core = piece.strip(".,;:()[]{}\"'«»“”‘’/|*·•")
        if not _has_letter(core):
            continue
        after_num = k > 0 and pieces[k - 1] == _NUM_MARK
        before_num = k + 1 < len(pieces) and pieces[k + 1] == _NUM_MARK
        if (_is_unit_token(core) or _is_unit_token(piece)) and after_num:
            continue
        words = _word_runs(core)
        if words and all(
            not _has_letter(w)
            or (
                w.casefold() in RANGE_WORDS
                and ((after_num and before_num) or (len(w) > 1 and (after_num or before_num)))
            )
            or (_is_unit_token(w) and after_num)
            for w in words
        ):
            continue
        return False
    return True


def line_is_value_only(line: str) -> bool:
    """A line holding at least one number and, besides numbers, only unit tokens, range words and signs."""
    t = fold_digits(line)
    if not _NUM_RE.search(t):
        return False
    return _residual_letter_free(_without_numbers(t))


def strip_value(
    unit_text: str, value_raw: str, anchor: tuple[int, int] | None, *, mark: str = " "
) -> str:
    """The cited unit with its VALUE replaced by ``mark``: the support record's value anchor (unit-local) when it lies
    inside the unit and is SMALLER than it (a judge 'line' anchor equals the whole unit and says nothing about where the
    value is), else every word-bounded occurrence of ``value_raw``."""
    t = unit_text
    if anchor is not None:
        a, b = anchor
        if 0 <= a < b <= len(t) and (b - a) < len(t.strip()):
            return t[:a] + mark + t[b:]
    v = (value_raw or "").strip()
    if v:
        t = re.sub(
            rf"(?<![^\W\d_]){re.escape(v)}(?![^\W\d_])", lambda _m: mark, t, flags=re.IGNORECASE
        )
    return t


def unit_is_value_only(unit_text: str, value_raw: str, anchor: tuple[int, int] | None) -> bool:
    """The cited unit minus its value (:func:`strip_value`) and minus every number holds no letter but SI unit tokens
    and range words."""
    return _residual_letter_free(
        _without_numbers(strip_value(unit_text, value_raw, anchor, mark=f" {_NUM_MARK} "))
    )


# --------------------------------------------------------------------------- R-b: cell runs


@dataclass(frozen=True)
class Line:
    start: int
    end: int
    text: str


def lines_of(text: str) -> list[Line]:
    out: list[Line] = []
    off = 0
    for ln in text.split("\n"):
        out.append(Line(off, off + len(ln), ln))
        off += len(ln) + 1
    return out


def _is_cell_line(ln: str) -> bool:
    s = ln.strip()
    if not s or _FENCE_RE.match(s) or "|" in s or _KV_LINE.match(s):
        return False
    if _SENTENCE_GOES_ON.search(s):
        return False
    return len(s) <= CELL_LINE_MAX_CHARS or len(s.split()) <= CELL_LINE_MAX_WORDS


#: A line only source code has (OI-1317): a block or statement end, an arrow, a comment or a tag.
_CODE_LINE = re.compile(
    r"(?:\{|[)\]}\"']\s*;|=>|\\)\s*$|^\s*(?:[}\])]+[;,)]*\s*$|//|/\*|#include\b|</?[A-Za-z][\w.]*[\s/>])"
)
CODE_LINES_MIN = 2


def _fenced(lines: Sequence[Line]) -> list[bool]:
    """Per line: inside a fenced block (its delimiters included). A chunk may open inside a block: a closing delimiter
    with no opener before it (an odd count whose first is bare) fences everything above it."""
    marks = [k for k, ln in enumerate(lines) if _FENCE_RE.match(ln.text)]
    inside = (
        len(marks) % 2 == 1
        and not lines[marks[0]].text.strip().strip("`~")
        and any(ln.text.strip() for ln in lines[: marks[0]])
    )
    out = []
    for ln in lines:
        if _FENCE_RE.match(ln.text):
            out.append(True)
            inside = not inside
        else:
            out.append(inside)
    return out


def _is_code(run: Sequence[Line]) -> bool:
    return sum(1 for ln in run if _CODE_LINE.search(ln.text)) >= CODE_LINES_MIN


def _is_prose(run: Sequence[Line]) -> bool:
    """Prose set one word (or a few) to a line, as OCR of a narrow column prints it: at least half of the run's lines
    that hold a word begin in lower case or end in a comma or a full stop; a table's cells begin like labels."""
    words = [
        ln.text.strip() for ln in run if _has_letter(ln.text) and not line_is_value_only(ln.text)
    ]
    flowing = sum(1 for w in words if w[0].islower() or w[-1] in ",.;،؛。，；")
    return len(words) >= CELL_RUN_MIN_LINES and 2 * flowing >= len(words)


def cell_runs(text: str) -> list[tuple[int, int]]:
    """``[start, end)`` (chunk-local) of every CELL RUN: >= CELL_RUN_MIN_LINES consecutive cell lines (a blank line,
    a fenced block, a '|' row, a 'label: value' line or a prose line breaks it), >= CELL_RUN_MIN_VALUE_LINES of them
    value-only, and the run is neither a code listing (:func:`_is_code`, of the whole chunk: a blank line ends a run,
    not a listing) nor one-word-a-line prose (:func:`_is_prose`)."""
    lines = lines_of(text)
    fenced = _fenced(lines)
    code = _is_code([ln for ln, f in zip(lines, fenced, strict=True) if not f])
    runs: list[tuple[int, int]] = []
    cur: list[Line] = []

    def close() -> None:
        if len(cur) >= CELL_RUN_MIN_LINES and (
            sum(1 for x in cur if line_is_value_only(x.text)) >= CELL_RUN_MIN_VALUE_LINES
            and not code
            and not _is_prose(cur)
        ):
            runs.append((cur[0].start, cur[-1].end))
        cur.clear()

    for ln, in_fence in zip(lines, fenced, strict=True):
        if not in_fence and _is_cell_line(ln.text):
            cur.append(ln)
        else:
            close()
    close()
    return runs


# --------------------------------------------------------------------------- V1: is the attribute printed?


def _is_unspaced(tok: str) -> bool:
    return any(c.isalpha() and not spaced_script_letter(c) for c in tok)


def _want(surface: str, rules: Any) -> list[str]:
    toks = [
        t
        for t in _word_runs(fold_text(surface.replace("_", " "), rules=rules).text)
        if _has_letter(t)
    ]
    content = [t for t in toks if len(t) >= 3 or _is_unspaced(t)]
    # a symbol attribute ('K', 'n', 'R') is matched as a whole token (its 5-prefix is itself)
    return content or [t for t in toks if len(t) >= 2] or toks


@dataclass(frozen=True)
class Hay:
    text: str
    prefixes: frozenset[str]
    words: frozenset[str]
    #: the text as given
    raw: str = ""

    @cached_property
    def whole(self) -> frozenset[str]:
        """OI-1317: its whole tokens, digits folded, case kept; made only when a label of digits or a capital asks."""
        return frozenset(_word_runs(fold_digits(self.raw)))


def _capitals(s: str) -> set[str]:
    return {t for t in _word_runs(fold_digits(s)) if len(t) == 1 and t.isupper()}


def make_hay(text: str, rules: Any) -> Hay:
    folded = fold_text(text, rules=rules).text
    words = frozenset(t for t in _word_runs(folded) if _has_letter(t))
    return Hay(folded, frozenset(t[:PREFIX] for t in words), words, text)


def surface_printed(surface: str, hay: Hay, rules: Any) -> bool:
    """Any content token of ``surface`` printed in ``hay``: its 5-character prefix equals a hay token's (COLUMN
    BINDING), or, for a token of a script written without spaces, any >= 2-character substring is in the hay text.
    OI-1317: a surface with no letter ('31-85') is printed when each of its numbers is, as a whole token; a
    capital that stands alone in the surface ('(K) crossings') is a label where it stands alone in the hay."""
    if not _has_letter(surface or ""):
        numbers = _word_runs(fold_digits(surface or ""))
        return bool(numbers) and hay.whole.issuperset(numbers)
    capitals = _capitals(surface)
    if capitals and capitals & hay.whole:
        return True
    for tok in _want(surface or "", rules):
        if _is_unspaced(tok):
            if len(tok) < UNSPACED_MIN:
                # a one-character label of such a script binds only as a WHOLE token (a line or label of its own)
                if tok in hay.words:
                    return True
                continue
            if any(
                tok[k : k + UNSPACED_MIN] in hay.text for k in range(len(tok) - UNSPACED_MIN + 1)
            ):
                return True
        elif tok[:PREFIX] in hay.prefixes:
            return True
    return False


# --------------------------------------------------------------------------- the decision


@dataclass(frozen=True)
class ChunkInfo:
    text: str
    char_start: int
    section_path: str = ""


@dataclass(frozen=True)
class Decision:
    """``drop`` = not minted under the lever; ``region`` None = outside every region; ``reason`` names the path."""

    drop: bool
    region: str | None
    rule: str | None
    reason: str
    #: the cited unit, chunk-local (None when not evaluable): a relation quoted only inside dropped units goes too
    span: tuple[int, int] | None = None


def _unit_span(claim: Mapping[str, Any]) -> tuple[int, int] | None:
    sup = claim.get("support")
    span = sup.get("span") if isinstance(sup, Mapping) else None
    if isinstance(span, list | tuple) and len(span) == 2 and all(isinstance(x, int) for x in span):
        return int(span[0]), int(span[1])
    try:
        return int(claim["char_start"]), int(claim["char_end"])
    except (KeyError, TypeError, ValueError):
        return None


def _anchor(claim: Mapping[str, Any]) -> tuple[int, int] | None:
    sup = claim.get("support")
    if not isinstance(sup, Mapping) or sup.get("anchor_by") == "judge_line":
        return None
    va = sup.get("value_anchor")
    if isinstance(va, list | tuple) and len(va) == 2 and all(isinstance(x, int) for x in va):
        return int(va[0]), int(va[1])
    return None


def decide_chunk(
    claims: Sequence[Mapping[str, Any]],
    chunk: ChunkInfo | None,
    aliases: Mapping[str, Sequence[str]],
) -> list[Decision]:
    """One :class:`Decision` per claim of ONE chunk's payload, in order. Pure; never raises on a malformed claim (it is
    'not_evaluable' and kept). Depends only on the chunk text and the claims of the same chunk, so a partial resolve
    (``only_chunks``) decides exactly as a whole-document one. FAIL OPEN (review r1 ruling): a claim is dropped only
    when it is positively label-less (V1)."""
    if chunk is None:
        return [Decision(False, None, None, "not_evaluable") for _ in claims]
    text = chunk.text
    runs = cell_runs(text)
    hays: dict[tuple, Hay] = {}  # the last one read
    out: list[Decision] = []
    for c in claims:
        span = _unit_span(c)
        if span is None:
            out.append(Decision(False, None, None, "not_evaluable"))
            continue
        us, ue = span[0] - chunk.char_start, span[1] - chunk.char_start
        if not (0 <= us < ue <= len(text)):
            out.append(Decision(False, None, None, "not_evaluable"))
            continue
        region = None
        if c.get("figure_text"):
            region = REGION_FIGURE
        elif any(s <= us and ue <= e for s, e in runs):
            region = REGION_CELLS
        if region is None:
            out.append(Decision(False, None, None, "outside_region", (us, ue)))
            continue
        a = _anchor(c)
        local_anchor = (a[0] - span[0], a[1] - span[0]) if a is not None else None
        unit_text = text[us:ue]
        value_raw = str(c.get("value_raw") or "")
        if not unit_is_value_only(unit_text, value_raw, local_anchor):
            out.append(Decision(False, region, None, "labelled_unit", (us, ue)))
            continue
        rules = rules_for_language(c.get("language"))
        rest = strip_value(unit_text, value_raw, local_anchor)
        # one reading of the chunk for the facts filed twice from one cell
        at = (us, ue, rest, str(c.get("language")))
        if at not in hays:
            around = text[:us] + rest + text[ue:] + "\n" + (chunk.section_path or "")
            hays = {at: make_hay(around, rules)}
        hay = hays[at]
        names = [str(c.get("attribute_surface") or "")]
        hint = c.get("attribute_hint")
        if isinstance(hint, str) and hint and hint != "new":
            names.append(hint)
            names.extend(str(x) for x in aliases.get(hint, ()))
        printed = any(surface_printed(nm, hay, rules) for nm in names if nm)
        out.append(
            Decision(False, region, None, "attribute_printed", (us, ue))
            if printed
            else Decision(True, region, RULE_UNBOUND, "attribute_not_printed", (us, ue))
        )
    return out


def decide_document(
    staged: Iterable[tuple[Any, Mapping[str, Any]]],
    chunks: Mapping[str, ChunkInfo],
    aliases: Mapping[str, Sequence[str]],
) -> dict[tuple[str, int], Decision]:
    """``(str(chunk_id), index in the payload's claims) -> Decision`` over every staged payload row of a document."""
    res: dict[tuple[str, int], Decision] = {}
    for chunk_id, payload in staged:
        claims = list(payload.get("claims") or [])
        if not claims:
            continue
        cid = str(chunk_id)
        for k, d in enumerate(decide_chunk(claims, chunks.get(cid), aliases)):
            res[(cid, k)] = d
    return res


def attribute_hints(staged: Iterable[tuple[Any, Mapping[str, Any]]]) -> list[str]:
    hints = {
        str(c.get("attribute_hint"))
        for _, p in staged
        for c in (p.get("claims") or [])
        if isinstance(c.get("attribute_hint"), str) and c.get("attribute_hint") not in ("", "new")
    }
    return sorted(hints)


def _occurrences(text: str, needle: str) -> list[int]:
    out: list[int] = []
    i = text.find(needle)
    while i != -1:
        out.append(i)
        i = text.find(needle, i + 1)
    return out


def relation_drops(
    staged: Iterable[tuple[Any, Mapping[str, Any]]],
    decisions: Mapping[tuple[str, int], Decision],
    chunks: Mapping[str, ChunkInfo],
) -> set[tuple[str, int]]:
    """``(str(chunk_id), index in the payload's relations)`` of every relation whose quote is found EXACTLY in its
    chunk and every exact occurrence lies inside a unit whose claim is dropped. FAIL OPEN: a quote found nowhere
    exactly (whitespace, a tolerant grounding) or once outside a dropped unit keeps its relation."""
    out: set[tuple[str, int]] = set()
    for chunk_id, payload in staged:
        cid = str(chunk_id)
        rels = list(payload.get("relations") or [])
        info = chunks.get(cid)
        if not rels or info is None:
            continue
        spans = [
            d.span
            for k in range(len(payload.get("claims") or []))
            if (d := decisions.get((cid, k))) is not None and d.drop and d.span is not None
        ]
        if not spans:
            continue
        for k, r in enumerate(rels):
            q = r.get("quote") if isinstance(r, Mapping) else None
            if not isinstance(q, str) or not q:
                continue
            occ = _occurrences(info.text, q)
            if occ and all(any(s <= o and o + len(q) <= e for s, e in spans) for o in occ):
                out.add((cid, k))
    return out


def filtered(
    staged: list[tuple[Any, dict]],
    decisions: Mapping[tuple[str, int], Decision],
    rel_drops: set[tuple[str, int]],
) -> list[tuple[Any, dict]]:
    """THE ONE VIEW resolve and relate read with the lever on: each payload without its dropped claims and relations,
    as a NEW dict (the stored payload, and the list handed in, are never changed); an untouched row keeps its object."""
    return exclude(staged, {k for k, d in decisions.items() if d.drop}, rel_drops)


_CHUNKS_SQL = sqltext(
    "SELECT chunk_id, text, char_start, section_path FROM km.chunks WHERE chunk_id = ANY(CAST(:ids AS uuid[]))"
)
_ALIASES_SQL = sqltext(
    "SELECT canonical_name, aliases FROM km.attributes WHERE canonical_name = ANY(:h)"
)


def load_chunks(conn: Any, staged: Iterable[tuple[Any, Mapping[str, Any]]]) -> dict[str, ChunkInfo]:
    """The text, canonical base and section path of every chunk whose payload holds a claim (one read by primary
    key, on the caller's read connection)."""
    ids = sorted({str(cid) for cid, p in staged if p.get("claims")})
    if not ids:
        return {}
    return {
        str(r.chunk_id): ChunkInfo(r.text, int(r.char_start), r.section_path or "")
        for r in conn.execute(_CHUNKS_SQL, {"ids": ids}).all()
    }


def load_aliases(
    conn: Any, staged: Iterable[tuple[Any, Mapping[str, Any]]]
) -> dict[str, list[str]]:
    """The aliases of every KNOWN attribute a staged claim names by ``attribute_hint`` (read only when one does)."""
    hints = attribute_hints(staged)
    if not hints:
        return {}
    out: dict[str, list[str]] = {}
    for r in conn.execute(_ALIASES_SQL, {"h": hints}).all():
        al = r.aliases if isinstance(r.aliases, list) else []
        out.setdefault(r.canonical_name, []).extend(str(a) for a in al if isinstance(a, str))
    return out


@dataclass(frozen=True)
class View:
    staged: list[tuple[Any, dict]]
    decisions: dict[tuple[str, int], Decision]
    rel_drops: set[tuple[str, int]]


def view(conn: Any, staged: list[tuple[Any, dict]], *, enabled: bool) -> View:
    """Decide every staged claim and relation of a document; ``staged`` is the filtered view when ``enabled``, else
    the list handed in (the same object: the lever off changes nothing downstream)."""
    staged = list(staged)
    chunks = load_chunks(conn, staged)
    decisions = decide_document(staged, chunks, load_aliases(conn, staged))
    rel = relation_drops(staged, decisions, chunks)
    return View(filtered(staged, decisions, rel) if enabled else staged, decisions, rel)


# --------------------------------------------------------------------------- the census


@dataclass
class LabelLessReport:
    """Per-document tally -> the :data:`AUDIT_ACTION` audit ref (counts and ids only). Pure and DB-free."""

    seen: int = 0
    in_region: dict[str, int] = field(default_factory=dict)
    value_only: int = 0
    would_drop: int = 0
    dropped: int = 0
    by_rule: dict[str, int] = field(default_factory=dict)
    by_region_rule: dict[str, int] = field(default_factory=dict)
    by_language: dict[str, int] = field(default_factory=dict)
    by_reason: dict[str, int] = field(default_factory=dict)
    claim_ids: list[str] = field(default_factory=list)
    flags: dict[str, bool] = field(default_factory=dict)
    relations_would_drop: int = 0
    relations_dropped: int = 0
    #: the twin rule's block (km.claims.catch_all_twin, its own lever), decided beside this rule
    twin: TwinReport = field(default_factory=TwinReport)
    #: a defect of this rule in a dark state: its class (the claims are kept, the counts are absent)
    detector_error: str | None = None

    def configure(self, *, drop: bool) -> None:
        self.flags = {"drop": bool(drop)}

    def record(self, claim: Mapping[str, Any], d: Decision, *, applied: bool) -> None:
        self.seen += 1
        self.by_reason[d.reason] = self.by_reason.get(d.reason, 0) + 1
        if d.region is not None:
            self.in_region[d.region] = self.in_region.get(d.region, 0) + 1
            if d.reason != "labelled_unit":
                self.value_only += 1
        if not d.drop:
            return
        self.would_drop += 1
        if applied:
            self.dropped += 1
        rule = d.rule or "?"
        self.by_rule[rule] = self.by_rule.get(rule, 0) + 1
        key = f"{d.region}/{rule}"
        self.by_region_rule[key] = self.by_region_rule.get(key, 0) + 1
        lang = str(claim.get("language") or "und")
        self.by_language[lang] = self.by_language.get(lang, 0) + 1
        if len(self.claim_ids) < MAX_IDS:
            self.claim_ids.append(str(claim.get("claim_id")))

    def record_document(
        self, staged: Iterable[tuple[Any, Mapping[str, Any]]], v: View, *, applied: bool
    ) -> None:
        """Every claim of the UNFILTERED rows (the census reads what the rule decided, in both lever states)."""
        for chunk_id, payload in staged:
            for k, c in enumerate(payload.get("claims") or []):
                d = v.decisions.get((str(chunk_id), k))
                if d is not None:
                    self.record(c, d, applied=applied and d.drop)
        self.relations_would_drop = len(v.rel_drops)
        self.relations_dropped = len(v.rel_drops) if applied else 0

    def audit_ref(self, *, doc_id: Any, run_id: Any, rv: str) -> dict:
        return {
            "doc_id": str(doc_id),
            "run_id": str(run_id) if run_id else None,
            "resolver_version": rv,
            "label_less_value_version": VERSION,
            "flags": dict(self.flags),
            "seen": self.seen,
            "in_region": dict(sorted(self.in_region.items())),
            "value_only": self.value_only,
            "would_drop": self.would_drop,
            "dropped": self.dropped,
            "by_rule": dict(sorted(self.by_rule.items())),
            "by_region_rule": dict(sorted(self.by_region_rule.items())),
            "by_language": dict(sorted(self.by_language.items())),
            "by_reason": dict(sorted(self.by_reason.items())),
            "claim_ids": list(self.claim_ids),
            "claim_ids_truncated": self.would_drop > len(self.claim_ids),
            "relations_would_drop": self.relations_would_drop,
            "relations_dropped": self.relations_dropped,
            "catch_all_twin": self.twin.block(),
            "detector_error": self.detector_error,
        }
