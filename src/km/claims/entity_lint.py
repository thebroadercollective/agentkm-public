"""Deterministic entity-surface hygiene (session 44, D-IMPL-197 (a)(1)).

The cert-1 nonsignal FM #4 was a canonical name ``'Pervy`j zapusk rakety` s '`` — the
extractor emitted a truncated surface (trailing space, ending on the bare preposition
"с") and nothing validated it. Policy mirrors ``attribute_lint``: never edit a name beyond
whitespace hygiene; fragment detection is a SIGNAL consumed by the adjudication floor
(``verdict.M8_fragment_name``) and by pack disclosure — it does not block a mint.
"""

from __future__ import annotations

import re

from km.common.format_fold import fold_format_separators

_WS = re.compile(r"\s+")
_TERMINAL_PUNCT = ",;:-–—"

#: The EXACT set of code points Python's ``\s`` matches for ``str`` (identical to
#: ``str.isspace()``), as closed ranges. Postgres' own ``\s`` and ``btrim`` are ASCII-ONLY, so
#: a naive SQL mirror silently ignores U+00A0 NBSP — which typography normalization
#: deliberately PRESERVES (``km/ingest/typography.py``) and which is common in Russian text,
#: i.e. exactly the population this hygiene exists for.
#: U+200B ZERO WIDTH SPACE is deliberately ABSENT: Python's ``\s`` does not match it, so the
#: mirror must not either. ``tests/unit/claims/test_entity_lint.py`` pins this table against a
#: live scan of ``re``; ``tests/integration/test_entity_lint_sql_mirror.py`` pins the two
#: implementations byte-for-byte against Postgres.
_PY_WS_RANGES: tuple[tuple[int, int], ...] = (
    (0x0009, 0x000D),
    (0x001C, 0x0020),
    (0x0085, 0x0085),
    (0x00A0, 0x00A0),
    (0x1680, 0x1680),
    (0x2000, 0x200A),
    (0x2028, 0x2029),
    (0x202F, 0x202F),
    (0x205F, 0x205F),
    (0x3000, 0x3000),
)

#: A single backslash, built with ``chr`` so this module contains no escape sequence that a
#: text-processing step could re-interpret. Used only to emit Postgres u-escapes below.
_BACKSLASH = chr(92)


def _u_escape(code_point: int) -> str:
    """One Postgres ARE u-escape (backslash + 'u' + 4 lowercase hex digits)."""
    return f"{_BACKSLASH}u{code_point:04x}"


def _sql_ws_class() -> str:
    """The bracket expression matching one-or-more Python-``\\s`` code points, in Postgres ARE."""
    body = "".join(
        _u_escape(lo) if lo == hi else f"{_u_escape(lo)}-{_u_escape(hi)}"
        for lo, hi in _PY_WS_RANGES
    )
    return f"[{body}]+"


_SQL_WS_CLASS = _sql_ws_class()

FRAGMENT_TAIL_TOKENS: frozenset[str] = frozenset(
    "с со в во на и для от по к ко о об из за под при до у без над через".split()
    + "of the a an and for from in on at to with by or".split()
    # transliterated RU tails (gost_779b / bgn_pcgn of the list above)
    + "s so v vo na i dlya ot po k ko o ob iz za pod pri do u bez nad cherez".split()
)


def clean_surface(surface: str) -> str:
    """Strip + collapse internal whitespace runs to one space.

    Never empties a non-empty input: if the collapse would empty it, the stripped original
    is returned instead. This is the ONLY edit any mint site makes to a surface.
    """
    cleaned = _WS.sub(" ", surface).strip()
    return cleaned if cleaned else surface.strip()


def sql_clean_surface(col: str) -> str:
    """SQL mirror of :func:`clean_surface` for a column stored RAW.

    ``km.claims.entity_surface`` is written by the EXTRACT stage and keeps the verbatim
    extractor spelling, while resolve/relate now key their plans and write their aliases on
    the cleaned surface. The two lookups that join a cleaned surface against that raw column
    (``resolve._fill_translit_ledger``, ``translit_bind._BIND_CLAIMS_SQL``) normalize the
    column with this fragment so both sides of the comparison are cleaned.

    Uses the explicit :data:`_PY_WS_RANGES` class rather than Postgres' ASCII-only ``\\s``.
    Every matched run becomes a single ASCII space first, which is what makes the trailing
    ``btrim(..., ' ')`` equivalent to Python's Unicode-aware :meth:`str.strip` on the result.

    The never-empty clause of :func:`clean_surface` has no mirror and needs none: it can only
    differ for an all-whitespace input, where both implementations return the empty string
    (``''.strip() == ''``).
    """
    return f"btrim(regexp_replace({col}, '{_SQL_WS_CLASS}', ' ', 'g'), ' ')"


def is_fragment_name(name: str) -> bool:
    """True when ``name`` ends on a bare function word (a truncated-extraction signal).

    A single-token name is never a fragment. The last whitespace-delimited token is
    compared casefolded against :data:`FRAGMENT_TAIL_TOKENS` after stripping terminal
    punctuation — but only if the RAW tail token is already lowercase (amendment A3), so
    regnal numerals and series letters ("Henry V", "Витамин С", "Appendix A") and
    title-cased words ("Carry On", "The The") are never called fragments.
    """
    tokens = clean_surface(name).split(" ")
    if len(tokens) < 2:
        return False
    raw = tokens[-1].rstrip(_TERMINAL_PUNCT)
    if not raw.islower():
        return False
    return raw.casefold() in FRAGMENT_TAIL_TOKENS


# ---------------------------------------------------------------------------
# OI-426 — the mint-surface trailing-punctuation trim (W8-3 lane G)
# ---------------------------------------------------------------------------

#: The CLOSED trailing set, ruled by the owner at the OI-423 sitting (item 10): a comma, a
#: semicolon or a colon the model left on the span becomes the registry name, the page title and
#: the blocking key, so ``X,`` forks an entity from its clean twin ``X``. NEVER a quote (``“BCM”``
#: is a name), never a full stop (``No.``, ``U.S.``), never a full-width or Arabic tail (``，``
#: U+FF0C, ``；``, ``：``, ``،`` — ruled OUT and counted report-only for lane Z), and NEVER a
#: leading character (``«Северный поток — 1»``, ``/etc/passwd``, ``≥80``, ``.gov`` are names).
MINT_TRIM_TAIL: tuple[str, ...] = (",", ";", ":")

#: An HTML character-entity reference, anchored at the END of the residual. The live store holds
#: a name ending ``…&quot;`` (an html-sourced PDF whose printed text carries the literal entity):
#: a blind ``;`` trim turns it into ``…&quot``, which MANGLES the name rather than cleaning it.
#: The bound {1,31}/{1,7} keep the scan linear — there is no lookaround here and none in the SQL
#: mirror, which Postgres' ARE could not compile.
_ENTITY_TAIL_RE = re.compile(r"(?:&[A-Za-z][A-Za-z0-9]{1,31}|&#[0-9]{1,7}|&#[xX][0-9A-Fa-f]{1,6})$")

#: The Postgres ARE twin of :data:`_ENTITY_TAIL_RE` (same alternation, same anchors).
_SQL_ENTITY_TAIL = "(&[A-Za-z][A-Za-z0-9]{1,31}|&#[0-9]{1,7}|&#[xX][0-9A-Fa-f]{1,6})$"


def _sql_trim_class() -> str:
    """The bracket expression matching one trailing-run character: the closed set ∪ Python ``\\s``."""
    body = "".join(
        _u_escape(lo) if lo == hi else f"{_u_escape(lo)}-{_u_escape(hi)}"
        for lo, hi in _PY_WS_RANGES
    )
    # ``,;:`` are literal inside a bracket expression; ``:`` needs no escape outside [: :].
    return f"[,;:{body}]+"


_SQL_TRIM_CLASS = _sql_trim_class()


def _split_trailing_run(s: str) -> tuple[str, str]:
    """``(prefix, T)`` where T is the MAXIMAL trailing run over the closed set ∪ whitespace."""
    i = len(s)
    while i > 0 and (s[i - 1] in MINT_TRIM_TAIL or s[i - 1].isspace()):
        i -= 1
    return s[:i], s[i:]


def _alnum_count(s: str) -> int:
    return sum(1 for ch in s if ch.isalnum())


def trim_reason(surface: str) -> str:
    """Why :func:`clean_mint_surface` declined, or ``""`` when it trimmed (or had nothing to do).

    The vocabulary is CLOSED and its PRECEDENCE is pinned:
    ``would_empty`` > ``punctuation_only`` > ``short_residual``; ``entity_reference`` is a
    different branch — it keeps ONE ``;`` rather than returning the input untouched.
    """
    s = clean_surface(surface)
    prefix, tail = _split_trailing_run(s)
    if not tail:
        return ""
    if tail[0] == ";" and _ENTITY_TAIL_RE.search(prefix):
        return "entity_reference"
    if not prefix:
        return "would_empty"
    if _alnum_count(prefix) == 0:
        return "punctuation_only"
    if _alnum_count(prefix) <= 1:
        return "short_residual"
    return ""


def clean_mint_surface(surface: str) -> str:
    """:func:`clean_surface`, then the OI-426 closed trailing-set trim.

    THE LEMMA (stated so the SQL mirror below can be byte-identical without lookaround):
    let ``s = clean_surface(surface)`` and let **T** be the maximal trailing run of characters over
    ``MINT_TRIM_TAIL ∪`` Python-``\\s`` (spelled from :data:`_PY_WS_RANGES`, never Postgres' ASCII
    ``\\s``), with ``p = s`` minus ``T``. An HTML entity terminator can only be **T's leftmost
    character** — an entity name contains no member of the set — so:

    * ``T`` starts with ``;`` and ``p`` ends in an entity name ⇒ ``p + ";"`` (``entity_reference``);
    * ``p`` empty ⇒ ``s`` (``would_empty``);
    * ``p`` has no alphanumeric ⇒ ``s`` (``punctuation_only``);
    * ``p`` has ≤ 1 alphanumeric ⇒ ``s`` (``short_residual``: ``C:`` is a volume and ``C`` is a
      letter, a language and a vitamin — invariant 4 tunes for false-merge ≈ 0);
    * else ``p``.

    Idempotent by construction: the result carries no trailing member of the set except the single
    ``;`` an entity reference keeps, which the same branch returns unchanged next time.

    This is applied where the KEY is derived (``resolve._surface_key`` / ``_plan_entity`` and the
    other two mint paths), never as a name-only edit: trimming the NAME alone would leave ``X`` and
    ``X,`` as two plans that both mint, giving two ACTIVE entities with one canonical name.
    ``clean_surface`` itself is UNCHANGED — its whitespace-only contract still governs descriptions
    and every other caller.
    """
    s = clean_surface(surface)
    prefix, tail = _split_trailing_run(s)
    if not tail:
        return s
    if tail[0] == ";" and _ENTITY_TAIL_RE.search(prefix):
        return prefix + ";"
    if not prefix or _alnum_count(prefix) <= 1:
        return s
    return prefix


def sql_clean_mint_surface(col: str) -> str:
    """SQL mirror of :func:`clean_mint_surface` for a column stored RAW.

    Used where a cleaned+trimmed plan surface is compared against the verbatim
    ``km.claims.entity_surface`` (``resolve._fill_translit_ledger``, ``translit_bind._BIND_CLAIMS_SQL``)
    — without it those lookups silently count 0 for a comma-bearing raw surface.
    ``tests/integration/test_entity_lint_sql_mirror.py`` pins the two implementations byte-for-byte
    on real Postgres, including the Cyrillic / Han / Arabic-digit cases where ``[[:alnum:]]`` and
    :meth:`str.isalnum` could in principle disagree.
    """
    s = sql_clean_surface(col)
    prefix = f"regexp_replace({s}, '{_SQL_TRIM_CLASS}$', '')"
    return (
        "(CASE"
        # entity_reference: T starts with ';' AND the prefix ends in an entity name
        f" WHEN substring({s} from char_length({prefix}) + 1 for 1) = ';'"
        f"      AND {prefix} ~ '{_SQL_ENTITY_TAIL}'"
        f" THEN {prefix} || ';'"
        # would_empty / punctuation_only / short_residual
        f" WHEN char_length(regexp_replace({prefix}, '[^[:alnum:]]', '', 'g')) <= 1 THEN {s}"
        f" ELSE {prefix}"
        " END)"
    )


# ---------------------------------------------------------------------------
# OI-1087 — the format-variant MINT-COLLISION key (session 143)
# ---------------------------------------------------------------------------


def mint_twin_key(surface: str) -> str:
    """The key on which two would-be MINTS are one name written two ways (OI-1087).

    :func:`clean_mint_surface`, then :func:`km.common.format_fold.fold_format_separators` (a bidi
    mark anywhere, and a Persian ZWNJ, read as the word separator it stands for), then casefold.

    It is used ONLY where the resolver already knows a surface would MINT (the in-batch coalesce
    of resolve and relate) or has already decided to mint and is choosing which prior provisional
    receives it (AC-5 / divert dedup). It is never a plan key (``resolve._surface_key`` keeps
    ``clean_mint_surface(...).casefold()``), never a name, an alias or a span: every spelling is
    stored verbatim, so exact-span grounding (invariant 1) is untouched.
    """
    return fold_format_separators(clean_mint_surface(surface)).casefold()
