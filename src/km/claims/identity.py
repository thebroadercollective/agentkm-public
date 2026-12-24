"""Claim identity + norm_key primitives (Task 2 — pure functions, no DB).

These byte formats are cross-task provenance/identity contracts. They MUST match the
Wave-4 plan "Fixed interfaces" exactly:

- ``claim_id`` — addendum #4 extended recipe: ``sha256`` over the ``\\x1f``-joined fields
  (chunk_id.hex, char_start, char_end, entity_surface, attribute_surface, value_raw,
  modality, polarity, canonical_scope(scope)), UTF-8. Including modality/polarity/scope
  fixes the #4 PK-collision (two distinct claims from one span — e.g. a requirement and an
  observation of the same value — no longer collide).
- ``canonical_scope`` — canonical JSON (sorted keys, no spaces, ``ensure_ascii=False``).
- ``norm_key`` — M2/FR-K4 corroboration key: value_type|value_part|modality|polarity, with
  log-bucket / abs-band / date-band quantization at the attribute's tolerance. Text claims
  return ``None`` (no cluster; the semantic-advisory path keys on claim ids instead, #3).

NOTE (bootstrap): the plan pins ``US``/``canonical_scope``/``claim_id`` in the
bootstrap-committed ``src/km/claims/types.py`` too. Until that module lands, this module is
the single source of truth; when it lands, ``types.py`` should re-export from here (or vice
versa) so there is exactly one implementation of the identity recipe.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import unicodedata
from collections.abc import Sequence
from datetime import date
from uuid import UUID

# reuse compare._as_date for date recompute (DRY with the contradiction engine)
from km.claims import compare, jalali
from km.claims.value_shape import (
    is_interval,
    looks_like_range,
    parse_display_range_tail,
    si_endpoints,
)
from km.common import fa_fold

log = logging.getLogger(__name__)

#: unit separator; cannot appear in surfaces/quotes (sanitized to a space with a warning).
US = "\x1f"

#: observability counter — how many times a US byte was scrubbed out of an identity field.
sanitized_us_count = 0


def _scrub(value: str) -> str:
    """Replace any stray US separator in an identity field with a space (see #4 / plan)."""
    if US in value:
        global sanitized_us_count
        sanitized_us_count += 1
        # OI-1188 G2 (D-1696): the field by its LENGTH, never its text (the journal is outside every personal store)
        log.warning(
            "identity: US separator found in a field (%d chars); sanitizing to space", len(value)
        )
        return value.replace(US, " ")
    return value


def canonical_scope(scope: dict | None) -> str:
    """Canonical JSON: sorted keys, no spaces, ``ensure_ascii=False``. ``{}`` -> ``'{}'``."""
    return json.dumps(scope or {}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def claim_id(
    chunk_id: UUID,
    char_start: int,
    char_end: int,
    entity_surface: str,
    attribute_surface: str,
    value_raw: str,
    modality: str,
    polarity: str,
    scope: dict | None,
) -> str:
    """#4 extended recipe: sha256 hex of the US-joined fields, UTF-8."""
    parts = [
        chunk_id.hex,
        str(char_start),
        str(char_end),
        _scrub(entity_surface),
        _scrub(attribute_surface),
        _scrub(value_raw),
        modality,
        polarity,
        canonical_scope(scope),
    ]
    return hashlib.sha256(US.join(parts).encode("utf-8")).hexdigest()


def _bucket_number(value: float, tolerance: dict) -> str:
    """Log-bucket / abs-band a numeric value at the attribute's tolerance.

    Shared by the ``value_norm`` fallback (:func:`_quantity_value_part`) and the recomputed
    ``value_raw`` path in :func:`norm_key`, so both bucket identically.

    Relative tolerance, with ``k = round(log|value| / log(1 + r))`` (N-BUCKET, lane s143-qkey, D-622):
    zero -> ``"z"``; a positive value -> ``str(k)`` (the bytes it always had); a negative value ->
    ``"n" + str(k)``. The three classes can never share a bucket: ``str(k)`` starts with a digit or
    ``-``, never with ``z`` or ``n``. Before this, zero and every value with ``k == 0`` (about 0.976
    to 1.025 at 5 %) both read ``"0"``, and a negative value read ``"-" + str(k)``, which is also what a
    positive fraction reads (0.5 and -2 both gave ``"-14"``). The absolute-tolerance band is linear and
    never had either collision; it is unchanged.
    """
    if "abs" in tolerance:
        return str(round(value / tolerance["abs"]))
    r = tolerance.get("rel", 0.05)
    if value == 0:
        return "z"
    k = round(math.log(abs(value)) / math.log(1 + r))
    return f"n{k}" if value < 0 else str(k)


def _interval_part(value_norm: dict, tolerance: dict) -> str | None:
    """OI-147 §3.2 — the ``{unit}:{b(lo)}..{b(hi)}`` part for an interval-shaped ``value_norm``.

    The ``value_norm`` FALLBACK half of the branch: reached when ``recompute_value`` abstained
    (unparseable raw) or was skipped by the abs-tolerance carve-out. Endpoints are the SI ones
    (``si_endpoints`` recomputes them from ``(endpoint, unit)``, never trusting the stored
    ``si_lo``/``si_hi``), matching :func:`_quantity_part`, which buckets ``si`` — F3's rule that
    abs tolerance is defined in SI units. ``None`` when the shape carries no usable endpoints:
    the caller then degrades to today's BOUND key rather than fabricating an interval.
    """
    endpoints = si_endpoints(value_norm)
    if endpoints is None:
        return None
    lo, hi = endpoints
    return f"{value_norm['unit']}:{_bucket_number(lo, tolerance)}..{_bucket_number(hi, tolerance)}"


def _quantity_part(value_norm: dict, tolerance: dict) -> str:
    """Bucketed ``{unit_si}:{b}`` for a quantity value_norm ``{"unit","si", ...}``.

    DECISION (D-IMPL — resolves the plan's under-specified ``unit_si``, T2-DA-1): the pin
    (Fixed interfaces, ``value_part = f"{unit_si}:{b}"``, ``unit_si`` = "the SI unit token")
    presumes an SI-unit-token field that the extractor's ``value_norm`` shape
    ``{mag, unit, si}`` does not carry. We use ``value_norm["unit"]`` — the extractor's
    normalized display unit (e.g. ``"Gbit/s"``, ``"kPa"``, ``"us"``). This is the only
    deterministic option available from the schema.

    Consequence (recorded, not hidden): two claims of the SAME quantity quoted with different
    unit prefixes (``10 Gbps`` unit=``Gbit/s`` si=1e10 vs ``10000 Mbit/s`` unit=``Mbit/s``
    si=1e10) get DIFFERENT ``norm_key``s and do NOT corroborate — clusters fragment along
    display-prefix. A prefix-strip mapping was rejected as unsafe for a durable false-merge-
    sensitive key (invariant #4): SI prefixes are ambiguous against unit stems (``m`` metre
    vs milli-, ``min`` vs milli-``in``), so stripping could conflate distinct dimensions.
    Dropping ``unit`` entirely was also rejected (``10 Pa`` and ``10 s`` share si=10 but are
    different quantities — that would be a false merge). The proper long-term fix is for
    Task 1 to emit an explicit ``unit_si`` (SI dimension token) alongside ``{mag,unit,si}``;
    flagged to the orchestrator. Clusters are a corroboration convenience only; conflict
    detection uses true tolerance comparison (Task 5), never these buckets.

    NOTE (Part A): this is now the FALLBACK path — :func:`norm_key` prefers the recomputed
    ``value_raw`` value and only reaches here when :func:`recompute_value` abstains.
    """
    return f"{value_norm['unit']}:{_bucket_number(value_norm['si'], tolerance)}"


def _quantity_value_part(
    value_norm: dict | str | None, tolerance: dict, *, intervals: bool = False
) -> str | None:
    """Guarded ``value_norm`` fallback for a quantity (used only when
    :func:`recompute_value` abstains). Returns ``None`` for a structurally uncomparable
    ``value_norm`` — a non-dict, one missing ``unit``, or a non-numeric ``si`` (``null``, a
    string, or a bool) — i.e. no cluster, exactly as before this change (T2-DA-4 + the
    null-``si`` live-E2E regression). Never raises mid-txn."""
    if not isinstance(value_norm, dict) or "unit" not in value_norm:
        return None
    if intervals and is_interval(value_norm):
        part = _interval_part(value_norm, tolerance)
        if part is not None:
            return part
    si = value_norm.get("si")
    if isinstance(si, bool) or not isinstance(si, int | float):
        return None
    return _quantity_part(value_norm, tolerance)


#: Leading number of a verbatim quantity ``value_raw``: optional sign, digits with embedded
#: thousands spaces, optional ``.``/``,`` decimal. Anchored at the start (number-first;
#: unit trails) so prose like ``"several"`` yields no match -> fall back to ``value_norm``.
_QUANTITY_RAW_RE = re.compile(r"^[-+]?\d[\d ]*(?:[.,]\d+)?")


def _parse_quantity_raw(value_raw: str | None) -> tuple[float, str] | None:
    """RU-aware numeric parse of a quantity's verbatim ``value_raw`` (M5).

    Returns ``(number, unit_token)`` (unit VERBATIM — no casefold, F1) or ``None`` when no
    leading number is found / the comma-thousands form is ambiguous (F2) / the number is
    non-finite (F6) — the caller then falls back to the ``value_norm`` path (NEVER a bare
    ``None`` key, M3). Accepts ``.`` or ``,`` as the decimal mark and ignores thousands spaces
    (``"1 000,5"`` -> ``1000.5``). Deliberately NO SI conversion and NO unit/prefix mapping (M5):
    ``value_raw`` is already the (near-)verbatim, pass-stable source string; the jitter we
    neutralise lives in the model's ``value_norm``, not here. The cross-phrasing residual
    (``10 Gbit/s`` vs ``10000 Mbit/s``) is the pre-existing D-IMPL prefix limitation."""
    if not value_raw:
        return None
    text = value_raw.strip()
    m = _QUANTITY_RAW_RE.match(text)
    if not m:
        return None
    raw_num = m.group(0).replace(" ", "")  # strip thousands spaces
    # F2 (Fable-5 review): a comma followed by EXACTLY three digits is genuinely ambiguous in a
    # bilingual RU/EN corpus — RU decimal "1,500" (== 1.5) vs EN thousands "1,500" (== 1500).
    # Abstain -> value_norm fallback rather than risk a 1000x false merge ("1,500 MW" vs "1.5 MW").
    # 1- or 2-place RU decimals ("1,5") stay parseable and keep converging.
    if re.search(r",\d{3}$", raw_num):
        return None
    try:
        number = float(raw_num.replace(",", "."))
    except ValueError:
        return None
    # F6 (review): guard digit-run garbage ("9"*400) -> inf -> OverflowError in the log bucket,
    # which would otherwise roll back the whole resolve/repair transaction mid-stage.
    if not math.isfinite(number):
        return None
    remainder = text[m.end() :].strip()
    # F1 (review): unit token kept VERBATIM (no casefold). Casefolding conflated case-distinct
    # units — "10 mW"/"10 MW" (1e9 apart), "10 Gb"/"10 GB" (bit vs byte, 8x) — into one cluster,
    # durably SUPPRESSING the tension between them (contradict compares only cluster primaries).
    # value_raw is verbatim-stable incl. case, so casefold bought zero cross-pass convergence.
    unit_token = remainder.split()[0] if remainder else ""
    return (number, unit_token)


#: OI-742: zero-width codepoints DELETED by :func:`_fold_quantity_whitespace` (ZWSP, WORD JOINER,
#: BOM / zero-width no-break space). They are not ``str.isspace()`` and carry no width, so a value
#: that hides one inside a digit group reads as the group without it.
_QUANTITY_ZERO_WIDTH = frozenset("\u200b\u2060\ufeff")


def _fold_quantity_whitespace(value_raw: str | None) -> str | None:
    """OI-742 (owner R-136-77; the whitespace-codepoint class of R-136-37): the KEY-ONLY reading
    of a quantity's ``value_raw`` -- every codepoint with ``str.isspace()`` or Unicode category
    ``Zs`` becomes U+0020 (one for one: nothing is collapsed or trimmed), and U+200B / U+2060 /
    U+FEFF are deleted. Everything else is returned unchanged, so the fold is the identity on a
    value whose only whitespace is U+0020.

    Why: ``_QUANTITY_RAW_RE`` admits U+0020 alone as a thousands separator, so ``17<NBSP>800 h``
    keyed as the number 17 with the unit ``800`` and never clustered with ``17 800 h`` (a split,
    never a false merge). The fold adds no join semantics of its own: it only makes the other
    whitespace codepoints behave as the ASCII space already does. The stored ``value_raw``, the
    ``claim_id`` recipe and the date branch never see the folded string.
    """
    if value_raw is None:
        return None
    if value_raw.isascii() and not any(ch.isspace() and ch != " " for ch in value_raw):
        return value_raw
    # The ``Zs`` arm is redundant today: CPython's str.isspace() already covers every Zs codepoint
    # (29 codepoints by either test; review r1 of lane h-mint). It is kept so the code states the
    # docstring's contract in its own terms; it changes no output.
    return "".join(
        " " if (ch.isspace() or unicodedata.category(ch) == "Zs") else ch
        for ch in value_raw
        if ch not in _QUANTITY_ZERO_WIDTH
    )


#: OI-1038 (D-608 (4), R-143-39; Farsi review F12): the Arabic-script numeral marks of the quantity key.
#: U+066B ARABIC DECIMAL SEPARATOR, U+066C ARABIC THOUSANDS SEPARATOR, U+060C ARABIC COMMA.
_AR_DECIMAL = "\u066b"
_AR_THOUSANDS = "\u066c"
_AR_COMMA = "\u060c"
#: Arabic-Indic (U+0660..U+0669) and Extended Arabic-Indic / Persian (U+06F0..U+06F9) digits.
_AR_DIGIT_RE = re.compile(r"[\u0660-\u0669\u06f0-\u06f9]")
#: OI-1038 F1 (review r1, D-612): the invisible marks a model may copy between the number and its unit --
#: the bidi marks LRM / RLM / ALM and the ZWNJ half-space (km.common.fa_fold's sets, not re-listed here).
_GAP_MARKS = fa_fold.BIDI_MARKS | {fa_fold.ZWNJ}
#: The gate: a value with none of these characters is returned UNCHANGED by the fold (the byte contract
#: of every key of a value without them, so every en / ru / zh gold key).
_AR_NUMERAL_TRIGGER_RE = re.compile(
    "[\u0660-\u0669\u06f0-\u06f9\u066b\u066c\u060c" + "".join(sorted(_GAP_MARKS)) + "]"
)
#: U+066B between two decimal digits reads as the decimal point.
_AR_DECIMAL_BETWEEN_DIGITS_RE = re.compile(r"(?<=\d)\u066b(?=\d)")
#: OI-1038 r3 M1 (D-621): a gap mark standing between two digits, with only whitespace, marks or one of
#: ``.`` / ``,`` around it ("12<RLM>5", "1<RLM> 5", "1.<RLM>5", "1<ZWNJ>,2"): the mark-free range re-run
#: abstains on such a value rather than join the digits (in EITHER endpoint).
_MARK_BETWEEN_DIGITS_RE = re.compile(
    "\\d[\\s.,]*[" + "".join(sorted(_GAP_MARKS)) + "][\\s.," + "".join(sorted(_GAP_MARKS)) + "]*\\d"
)
#: A unit token may never start with one of these: it is a mark, not a unit.
_AR_UNIT_REFUSE = frozenset((_AR_DECIMAL, _AR_THOUSANDS, _AR_COMMA))


def _mark_free(value: str | None) -> str | None:
    """OI-1038 r2 R2 / r3 M1: ``value`` with every LRM / RLM / ALM, and every ZWNJ that does not stand
    between two letters (a ZWNJ inside a Persian word is part of the word and is kept), REPLACED BY A
    SPACE -- a mark is a separator, never deleted, so "12<RLM>to" reads "12 to". A mark between digits
    is refused before this is read (:data:`_MARK_BETWEEN_DIGITS_RE`), because bounds reads a space
    between digits as a thousands separator."""
    if value is None or not any(ch in _GAP_MARKS for ch in value):
        return value
    out = []
    for i, ch in enumerate(value):
        if ch in fa_fold.BIDI_MARKS or (
            ch == fa_fold.ZWNJ
            and not (0 < i < len(value) - 1 and value[i - 1].isalpha() and value[i + 1].isalpha())
        ):
            out.append(" ")
            continue
        out.append(ch)
    return "".join(out)


#: OI-1041 (lane s143-qkey, D-622): leading characters of a CLEAN unit token -- one that may stand alone as
#: the key's unit when more text follows it. Degree-like signs (U+00B0, and U+00BA / U+02DA, often typed for
#: it; U+00BA is a LETTER, so it is tested first) are clean only when a letter follows in the same token.
_DEGREE_SIGNS = frozenset("\u00b0\u00ba\u02da")
#: Percent and its Arabic / fullwidth forms, per mille, per ten thousand, the one-codepoint Celsius and
#: Fahrenheit signs. Currency signs are taken by category (``Sc``).
_SYMBOL_UNIT_HEADS = frozenset("%\u066a\uff05\u2030\u2031\u2103\u2109")
#: A hyphen (U+002D, U+2010, U+2011) or a slash glued before a letter writes a unit word ("-year", "/day").
_UNIT_JOINERS = frozenset("-\u2010\u2011/")
#: E5: the longest unit token the key carries verbatim (UTF-8 bytes). ``km.clusters`` has a unique btree
#: index over (entity_id, attribute_id, norm_key); an index row is limited to about 2,700 bytes, and an
#: over-long key would fail the document's whole resolve transaction.
_UNIT_TOKEN_MAX_BYTES = 240
#: E5: joins the kept head and the digest of an over-long unit token. TWO spaces: a unit token built from
#: whitespace-split tokens never holds two adjacent spaces, so no verbatim token can equal a digest form.
_UNIT_DIGEST_SEP = "  "


def _unit_token_is_clean(token: str) -> bool:
    """OI-1041: may ``token`` (non-empty) stand ALONE as the key's unit when more text follows it?

    Decided by its leading character (see the constants above): a letter; a percent-family,
    one-codepoint temperature or currency sign; a degree-like sign followed by a letter; a hyphen or
    slash followed by a letter. Anything else -- punctuation, a bracket, a digit fragment, a lone degree
    sign, a sign such as U+00D7 or U+00B1 -- is not a unit by itself.
    """
    head = token[0]
    if head in _DEGREE_SIGNS:
        return token[1:2].isalpha()
    if head.isalpha():
        return True
    if head in _SYMBOL_UNIT_HEADS or unicodedata.category(head) == "Sc":
        return True
    return head in _UNIT_JOINERS and token[1:2].isalpha()


def _key_unit_token(first: str, tail: Sequence[str]) -> str:
    """The key's unit token: ``first`` (the token the key always used) and, when it is not a clean unit,
    the rest of the value text (OI-1041 / O-1041a, lane s143-qkey, D-622).

    ``first`` is the first whitespace token after the number (or after a range); ``tail`` the tokens that
    follow it. The result ALWAYS starts with ``first``, so two values that share the new token shared the
    old one: the change can only split a key, never join two (a refinement). A clean ``first``, or one
    with nothing after it, is returned as before. Otherwise the token is ``first`` and every tail token,
    joined by one space ("/2 inch", ", 15 kg", "(approx.) kg"): before this "1/2 inch" and "1/2 mile"
    both keyed on "/2". No row moves to the ``value_norm`` fallback for it.

    The tail is read through :func:`_mark_free` (a bidi mark or a ZWNJ outside a word is a separator; a
    token made only of marks disappears), so an invisible mark in the added text does not make a new key.
    ``first`` itself is never rewritten (F1: verbatim).

    E5: a token over ``_UNIT_TOKEN_MAX_BYTES`` becomes its first 32 characters, two spaces, and the first
    32 hex digits of its sha256 -- still a function of the whole token, and never equal to a verbatim one.
    """
    token = first
    if first and tail and not _unit_token_is_clean(first):
        token = " ".join([first, *(_mark_free(" ".join(tail)) or "").split()])
    if len(token.encode("utf-8")) > _UNIT_TOKEN_MAX_BYTES:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]
        token = first[:32] + _UNIT_DIGEST_SEP + digest
    return token


def _point_unit_tail(point_raw: str) -> list[str]:
    """The whitespace tokens that follow the unit token :func:`_parse_quantity_raw` reads from
    ``point_raw`` (same strip, same leading-number pattern, same split). Empty when there is none."""
    text = point_raw.strip()
    m = _QUANTITY_RAW_RE.match(text)
    if m is None:
        return []
    return text[m.end() :].split()[1:]


def _fold_quantity_arabic_marks(value_raw: str | None) -> tuple[str | None, str | None]:
    """OI-1038: the KEY-ONLY reading of the Arabic-script numeral marks in a quantity's ``value_raw``.

    Returns ``(text, point)``: ``text`` is what the range check reads, ``point`` what the point parse
    reads, or ``None`` when the leading number cannot be read safely -- the point parse then abstains
    (``recompute_value`` returns ``None`` -> the ``value_norm`` fallback), split over merge.

    Gate: a value with no Arabic-Indic or Persian digit, none of U+066B / U+066C / U+060C and no bidi
    mark or ZWNJ comes back UNCHANGED as both halves, so every en / ru / zh key keeps its bytes.
    Otherwise:

    * U+066B between two digits -> ``.`` (never ``,``: a ``,`` before three digits would hit the F2
      abstention);
    * U+066C is DELETED where it joins well-formed thousands groups (OI-940's rule,
      :func:`km.claims.support_folds.fa_thousands_join_at`, reused, not re-derived); any other U+066C
      stays;
    * the GAP after the leading number (``_QUANTITY_RAW_RE``) up to the unit token -- whitespace, bidi
      marks, ZWNJ -- loses its marks in the point text (review F1: ``12.5<RLM> kg`` keyed the mark as
      its unit, one key for kg and m). A ZWNJ inside a unit word is never touched (F1 verbatim units);
    * the point parse is REFUSED when the first character after the gap is U+066B / U+066C / U+060C
      (an unread mark: a malformed thousands group, a trailing mark, or the Arabic comma, which no
      reader in the repo treats as numeric -- a mark is never a unit), when a mark in the gap stands
      between two digits, or on ``/`` followed by a digit when the number or that digit is
      Arabic-script (``/`` is not a decimal mark: bounds.py's FA-B4 ruling; a Persian ``12/5`` may be a
      decimal, a fraction or a date part). ASCII ``12/5 kg`` is outside the gate and keys as before.

    The range check reads ``text`` (the two digit-mark folds only), as bounds.py reads the marks itself.

    Before this, ``12<U+066B>5 kg`` in Persian digits keyed as the number 12 with the "unit"
    ``<U+066B>5`` -- it clustered with the same digits in metres (a false merge across units) and never
    with ``12.5 kg``. ``_parse_quantity_raw`` itself is untouched (``km.claims.fact_match`` imports it;
    the K5 instrument's reading does not move). Digits are not rewritten: ``float`` already reads every
    decimal digit, and the unit token stays verbatim (F1).
    """
    if value_raw is None or _AR_NUMERAL_TRIGGER_RE.search(value_raw) is None:
        return value_raw, value_raw
    # Lazy import (as norm_key's scope_vote import): support_folds owns the OI-940 thousands rule.
    from km.claims.support_folds import fa_thousands_join_at

    text = _AR_DECIMAL_BETWEEN_DIGITS_RE.sub(".", value_raw)
    if _AR_THOUSANDS in text:
        text = "".join(
            ch
            for i, ch in enumerate(text)
            if not (ch == _AR_THOUSANDS and fa_thousands_join_at(text, i))
        )
    lead = text.strip()
    m = _QUANTITY_RAW_RE.match(lead)
    if m is None:
        return text, text
    end = j = m.end()
    gap_mark = False
    while j < len(lead) and (lead[j].isspace() or lead[j] in _GAP_MARKS):
        gap_mark = gap_mark or lead[j] in _GAP_MARKS
        j += 1
    nxt = lead[j : j + 2]
    if nxt[:1] in _AR_UNIT_REFUSE:
        return text, None
    if gap_mark and nxt[:1].isdecimal():
        return text, None
    if gap_mark and nxt[:1] in ".," and nxt[1:].isdecimal():
        # Review r2 R1: never join a decimal across a mark (12<RLM>.5): split over merge.
        return text, None
    if (
        nxt[:1] == "/"
        and nxt[1:].isdecimal()
        and (_AR_DIGIT_RE.search(m.group(0)) or _AR_DIGIT_RE.match(nxt[1:]))
    ):
        return text, None
    if gap_mark:
        gap = "".join(ch for ch in lead[end:j] if ch not in _GAP_MARKS)
        return text, lead[:end] + gap + lead[j:]
    return text, text


def _range_key(value_raw: str | None) -> tuple[float, float, str] | None:
    """``parse_display_range`` with the range's unit token read through :func:`_key_unit_token`."""
    rng = parse_display_range_tail(value_raw)
    if rng is None:
        return None
    lo, hi, unit_token, tail = rng
    return lo, hi, _key_unit_token(unit_token, tail)


def recompute_value(
    value_type: str,
    value_raw: str | None,
    *,
    intervals: bool = False,
    language: str | None = None,
) -> tuple[float, str] | tuple[float, float, str] | str | None:
    """Deterministically re-derive a pass-stable key part from ``value_raw`` (Part A / E1).

    - ``quantity`` -> ``(number, unit_token)`` (unit verbatim, F1) via :func:`_parse_quantity_raw`,
      or ``None`` when unparseable/ambiguous. OI-742: ``value_raw`` is first read through
      :func:`_fold_quantity_whitespace` (every whitespace codepoint as U+0020), for the range
      check and the point parse alike; OI-1038: then through :func:`_fold_quantity_arabic_marks`
      (U+066B as the decimal point, U+066C deleted in well-formed thousands groups, bidi marks / ZWNJ
      dropped between the number and its unit; an unread mark, a mark-led unit token or an
      Arabic-script slash after the leading number abstains). OI-1041: the unit token of the point
      reading AND of the range reading is :func:`_key_unit_token` -- the parser's own token, plus
      the rest of the value text when that token is not a clean unit (the number is the parser's).
    - ``quantity`` with ``intervals=True`` (OI-147 §3.2, DEFAULT OFF) -> a 3-tuple
      ``(lo, hi, unit_token)`` when ``value_raw`` matches one of ``bounds._RANGE_RES``. This
      check runs **BEFORE** the leading-number parse, because that parse is ANCHORED and reads
      a number-first range happily and wrongly (``5 to 10 MHz`` -> ``(5.0, "to")``, keying on
      the first endpoint with a connective standing in as the unit token — Fable F1). With the
      flag off the behaviour is byte-identical to pre-OI-147.
    - ``date`` -> ISO ``str`` via :func:`km.claims.compare._as_date` (ISO-only, DRY with the
      contradiction engine), or ``None`` (incl. natural-language dates the ISO parser can't
      read — caller then falls back to the model's ``value_norm``). FA-27 (lane H-VERSION, fa-pkg INDEX P6): when
      the ISO parse abstains and ``language`` is ``fa``, a recognised Jalali date (:func:`km.claims.jalali.
      comparison_iso`) gives the converter's ISO date, so a Farsi Jalali date keys on deterministic arithmetic, not
      on the model's conversion. ``language`` None (the default) or any other code is byte-identical to before.
    - **every other type -> ``None``**, meaning "not handled here; use ``value_norm``". M4:
      enum/boolean/identifier/text STAY on the model's English/SI-normalized ``value_norm`` so
      RU "да" still corroborates EN "true"; re-keying them onto verbatim ``value_raw`` would
      fragment every cross-language cluster. M5: no SI conversion, no unit/prefix vocabulary.
    """
    if value_type == "quantity":
        # OI-742: the ONE fold site -- before the range check AND the point parse, so both read a
        # non-ASCII whitespace separator as they read U+0020. Local to this branch: the caller's
        # value_raw (claim_id, the stored row, the polarity fold) is never rewritten.
        value_raw = _fold_quantity_whitespace(value_raw)
        # OI-1038: the Arabic-script numeral marks, at the same site (identity on every value without an
        # Arabic-script digit or mark). The range check reads the folded text as bounds.py reads the marks;
        # the refusal is the POINT parse's only.
        value_raw, point_raw = _fold_quantity_arabic_marks(value_raw)
        if intervals:
            rng = _range_key(value_raw)
            if rng is not None:
                return rng
            if looks_like_range(value_raw):
                # A range we could not parse (a bounds refusal). The anchored point parse would
                # key on the first endpoint with a connective as its unit — the exact F1 defect.
                # Abstain instead and let the value_norm fallback decide.
                return None
            # Review r2 R2 (D-615): a bidi mark beside a range connective (12<RLM>-15 kg) hides the
            # range from both checks above, and the point parse would then key the connective as
            # the unit (kg and m on one key). Re-run both checks on the MARK-FREE string: take
            # its range, or abstain on a range-shaped string. Only a value carrying a mark differs.
            # r3 (D-621): the re-run reads the RANGE text with every mark as a SPACE (never deleted,
            # so "12<RLM>to 15" reads "12 to 15"), and refuses a value with a mark between digits in
            # EITHER endpoint: a range-shaped one abstains, so no endpoint is ever joined across a mark.
            mark_free = _mark_free(value_raw)
            if mark_free != value_raw and _MARK_BETWEEN_DIGITS_RE.search(value_raw or ""):
                if looks_like_range(mark_free):
                    return None
            elif mark_free != value_raw:
                rng = _range_key(mark_free)
                if rng is not None:
                    return rng
                if looks_like_range(mark_free):
                    return None
        if point_raw is None:
            return None
        parsed = _parse_quantity_raw(point_raw)
        if parsed is None:
            return None
        return parsed[0], _key_unit_token(parsed[1], _point_unit_tail(point_raw))
    if value_type == "date":
        d = compare._as_date(value_raw)
        if d:
            return d.isoformat()
        return jalali.comparison_iso(value_raw, language=language)
    return None


def norm_key(
    value_type: str,
    value_norm: dict | str | None,
    tolerance: dict | None,
    modality: str,
    polarity: str,
    *,
    value_raw: str,
    fold: bool = False,
    intervals: bool = False,
    canon: bool = False,
    language: str | None = None,
) -> str | None:
    """M2/FR-K4 corroboration key. Returns ``None`` for text claims (no cluster) and for
    structurally uncomparable claims (missing/malformed ``value_norm`` with no parseable
    ``value_raw``).

    ``norm_key = f"{value_type}|{value_part}|{modality}|{polarity}"``.

    Part A / E1: for ``quantity`` and ``date`` the ``value_part`` is built from a
    deterministically-**recomputed** value (:func:`recompute_value` off the pass-stable
    ``value_raw``), so the SAME assertion gets the SAME key across saturation passes even when
    the model's ``value_norm`` jitters (``si:128`` vs ``si:16``). When recompute abstains
    (unparseable raw) we FALL BACK to the pre-existing ``value_norm`` path — NEVER to a bare
    ``None`` key (that would decluster every quantity claim, M3). ``value_raw`` is a REQUIRED
    keyword-only arg: a caller that forgets it raises ``TypeError`` rather than silently
    producing a ``None`` key (M3). M4/M5: enum/boolean/identifier/text are UNCHANGED — keyed on
    the English/SI-normalized ``value_norm`` (cross-lingual: RU "да" ↔ EN "true"), no recompute,
    no SI conversion.

    Quantization decision (D-IMPL): boundary-adjacent values may land in different buckets
    and therefore not corroborate — clusters are a corroboration *convenience*; conflict
    detection uses true tolerance comparison (Task 5), never these buckets.

    ``fold`` (session 27, design §3 C2 — the ``[resolution].polarity_fold_enabled`` kill
    switch, threaded by callers): substitute :func:`km.claims.scope_vote.eff_polarity`
    (token-carrying ``negates`` folds to ``affirms``) for the raw polarity in the key —
    identity-only; the claim row's polarity is untouched. ``fold=False`` (the default) is
    the BYTE contract: outputs are exactly the pre-session-27 keys (pinned by test).

    ``intervals`` (OI-147 §3.2, threaded from ``[contradiction] interval_compare_enabled``):
    a paired RANGE in ``value_raw`` keys on BOTH endpoints, ``f"{unit}:{b(lo)}..{b(hi)}"``,
    detected BEFORE the anchored leading-number parse (Fable F1); an interval-shaped
    ``value_norm`` gets the same part through the fallback. ``intervals=False`` (the default)
    is the BYTE contract for every point claim — pinned by test in both directions.

    ``canon`` (OI-487 lane Q2, threaded from the km.toml-only ``[claims].value_canon_enabled``,
    default OFF): an ``identifier`` keys on :func:`km.claims.value_canon.canon_identifier` (ISBN
    10/13, ISSN, DOI by their standards; else casefold + whitespace strip). ONLY identifiers move:
    the boolean key is deliberately unchanged (a mixed-polarity boolean pair can mean the same
    fact or its opposite — probe p13). ``canon=False`` is the BYTE contract.

    ``language`` (FA-27 wiring, lane H-VERSION): the CLAIM's language, read only by the date arm
    (:func:`recompute_value`): a Farsi Jalali ``value_raw`` keys on the converter's ISO date. ``None`` (the default)
    and every code other than ``fa`` are the BYTE contract.
    """
    tolerance = tolerance or {}

    if value_type == "quantity":
        # F3 (review): abs-tolerance is defined in SI units (round(si/abs)); the recompute buckets
        # the raw DISPLAY magnitude, so "1 km"/"4 km" under abs=10m would collapse into one bucket
        # (a 3000m false merge). abs-banded attributes keep the SI value_norm path; only rel-
        # tolerance (scale-invariant in log space) uses the deterministically-recomputed value.
        rv = (
            None
            if "abs" in tolerance
            else recompute_value("quantity", value_raw, intervals=intervals)
        )
        if isinstance(rv, tuple) and len(rv) == 3:
            # OI-147 §3.2: a paired RANGE keys on BOTH endpoints, so the two flattenings of one
            # source range (the WIDTH pole and the BOUND pole) land in ONE cluster and
            # corroborate, instead of fragmenting and then contradicting each other.
            lo, hi, unit_token = rv
            value_part = (
                f"{unit_token}:{_bucket_number(lo, tolerance)}..{_bucket_number(hi, tolerance)}"
            )
        elif isinstance(rv, tuple):  # the 'quantity' arm returns (number, unit_token) or None
            number, unit_token = rv
            value_part = f"{unit_token}:{_bucket_number(number, tolerance)}"
        else:
            # Recompute abstained (no parseable number in value_raw): fall back to the model's
            # value_norm. Guarded so a malformed/None value_norm -> None (no cluster), never a
            # KeyError/TypeError mid-txn in resolve (T2-DA-4 + null-si live-E2E regression).
            fallback = _quantity_value_part(value_norm, tolerance, intervals=intervals)
            if fallback is None:
                return None
            value_part = fallback
    elif value_type == "date":
        iso = recompute_value("date", value_raw, language=language)
        base = iso if iso is not None else value_norm
        if base is None:
            return None
        days = tolerance.get("days")
        if days:
            value_part = str(date.fromisoformat(str(base)).toordinal() // days)
        else:
            value_part = str(base)
    elif value_type == "text":
        return None
    elif value_norm is None:
        return None
    elif value_type == "identifier" and canon:
        from km.claims.value_canon import canon_identifier

        value_part = canon_identifier(value_norm)
    elif value_type in ("enum", "boolean", "identifier"):
        value_part = str(value_norm).casefold()
    else:
        # Unknown value_type (not in the pinned enum quantity|enum|boolean|identifier|date|
        # text): conservative extension (T2-DA-4) — a typo'd/unrecognised value_type yields no
        # cluster rather than an accidental collision. Split-over-merge (invariant #4).
        return None

    if fold:
        # Lazy import: scope_vote imports recompute_value from THIS module, so a top-level
        # import here would be circular. The fold path is config-gated (dark by default).
        from km.claims.scope_vote import eff_polarity

        polarity = eff_polarity(polarity, value_raw)
    return f"{value_type}|{value_part}|{modality}|{polarity}"
