"""The LLM-keyword leg (session 113, owner ruling R-113-3; lane L-KW PLAN rev 1.1 rows 1-2).

Active only when ``[retrieval.redesign] keyword_mode = "llm_terms"`` (``keyword_langs.resolve_keyword_plan``); the default
keyword arm is ``hybrid.fts_arm`` byte for byte. The leg REPLACES today's AND arm in the keyword slot (``arms[ARM_FTS]``)
and feeds the list-merge stage (RRF) under WHICHEVER pool mode is configured (R-112-5: it does not depend on
``pool_mode``); under ``union_quotas`` the existing ``pool_quota_fts`` additionally caps its pool share.

THE OWNER'S DESIGN (R-113-3, verbatim intent): the question goes to km-generate with a prompt asking for UP TO THREE
critical keywords (``prompts/retrieval/keywords-v2.md``, registry role ``retrieval_keywords``); those terms drive an OR
search in Postgres that reports, per row, how often EACH term occurs; rows are grouped by the number of DISTINCT terms
matched (n, n-1, ...) and, within a group, ordered by the total occurrences; the top ``keyword_llm_top_k`` enter.

DEFINITIONS (PLAN P-1, each pinned by an integration test on authored text):
 * a TERM is lexed by ``to_tsvector(<form>, term)`` in its SEARCH FORM (the question language's stemmer config, or zh's
   ``km.han_bigrams`` + 'simple'); its lexemes keep their relative positions, so a multi-word term is a PHRASE and a Han
   term matches only as a CONTIGUOUS substring (controller decision D-KW-1).
 * OCCURRENCES are counted on ``to_tsvector(<form>, text)`` — never on ``c.tsv``, whose und/mixed/es/de/zh rows
   concatenate two configs (migrations 0039/0040) and double a lexeme both produce — over the text with Han runs split
   out (``km.han_bigrams``, the identity on Han-free text) so a Latin term glued to Han counts. For the four STORED
   forms (``STORED_FORMS``) the value is READ from ``km.chunk_kw_tv`` (migration 0051, owner ruling R-114-11), which
   holds exactly that expression per chunk, kept current by trigger ``chunk_kw_tv_trg``; a missing side row and every
   unstored form (german) are RECOMPUTED per candidate — the COALESCE makes the two paths one value. A count saturates
   at 255 (Postgres keeps at most 255 positions per lexeme).
 * FARSI (session 142 lane fa-search; owner ruling R-142-23; ONLY while fa is an enabled keyword language): a term in
   the Farsi fold form is lexed and counted in BOTH stored spellings (``FA_STORED_FORMS``, migration 0071) and its
   count is the GREATER of the two; with fa not enabled every statement is the fork's byte for byte.
 * a CANDIDATE is a row whose ``c.tsv`` matches the OR of the terms' bag tsqueries (the GIN index, the pinned
   eligibility predicate); it is MATCHED when at least one term recounts > 0.
 * CONCEPTS: LLMK+x (``keyword_llm_translate``) adds each keyword's translations into the other enabled keyword
   languages as terms of the SAME concept; the tier counts distinct CONCEPTS.
Order: distinct concepts DESC, total occurrences DESC, chunk_id; LIMIT ``keyword_llm_top_k``.

TWO DARK RULES (session 137 lane PROXZH; owner ruling R-136-82 — OI-528 (ii) + OI-530; both OFF by default, read together
under one TEST CARD before any flip):
 * PROXIMITY (``[retrieval.redesign] keyword_proximity_window`` N > 0): a multi-lexeme NON-Han term counts once per
   position p of its ANCHOR lexeme (the first lexeme that occurs once in the term, else the first) at which every OTHER
   distinct lexeme of the term has a position within [p - N, p + N] (any order; a repeated lexeme is required once, and
   anchoring on a non-repeated lexeme keeps "step by step guide" from counting each 'step'). Positions are Postgres
   token positions (a stopword occupies one; the 255-positions-per-lexeme and 16383-position caps are inherited). A
   single-lexeme term and every Han term (contiguous bigrams) keep today's rule. N = 0 builds today's exact-phrase
   statement byte for byte.
 * CHINESE-PASSAGE UNSTEMMED FORM (``keyword_zh_unstemmed`` true): every NON-Han term's unstemmed bag query
   (``plainto_tsquery('simple', term)``) is OR-ed into the CANDIDATE predicate for HAN-BEARING rows only
   (``c.language = 'zh'`` or the row's text carries Han): a zh/mixed row indexes a Latin word glued to Han only through its
   'simple' bigram arm (migration 0040), so a stem-changing word ('BIOS' -> 'bio') or a Spanish-stemmed translation never
   reached it (OI-530). COUNTING is unchanged (the term's own form over the Han-split text), so an admitted row must still
   carry the term to be MATCHED. ``unstemmed="all"`` (the same OR on every row, option D3) exists only as the reading's
   known-worse; it is never reachable from km.toml.

FAIL-OPEN (R-113-3 "falls back to today's arm, recorded"): an exception, the per-ask budget, an unparseable reply, an
EMPTY keyword list (NIT 9: pre-registered to fall back too, counted apart as ``empty``), or the leg statement failing /
exceeding ``keyword_llm_statement_timeout_ms`` puts TODAY'S ``fts_arm`` in the slot for that ask. The statement runs in
a SAVEPOINT so a timeout never aborts the ask's REPEATABLE READ transaction. Every fallback is on the trace
(``stages.keyword_llm.fallback``); every FAILURE (not ``empty``) also raises the ``retrieval.keyword_llm_failed``
warning. A failed LLMK+x translation keeps the untranslated leg and is recorded (``translate_failure``).

Every model call states ``enable_thinking`` false (OI-407) and busts the gateway cache (OI-57). Keyword strings are
SEARCH INPUT only — never an identity key, a join or a scored match (OI-487).

KNOWN LIMITATION (branch review r1 NIT 8): the prompt registry's identity-unread / ambiguous resolution is recorded on
the leg's trace stage (``stages.keyword_llm.prompt.source``) but the throttled ``retrieval.prompt_identity_unread``
ledger row is written by ``km.retrieval.ask`` for the COMPOSER roles only; a keyword prompt resolved to its default for
that reason is visible on the trace and in the one WARNING line per (role, alias) the registry logs.
"""

from __future__ import annotations

import copy
import json
import re
import time
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.common.config import generate_model
from km.common.lang import Script, script_of_code, script_shares
from km.common.llm import thinking_kwargs
from km.pus.scope import bind_request_scope
from km.retrieval.keyword_langs import (
    FA_FOLD_FORM,
    HAN_BIGRAM_FORM,
    KEYWORD_FENCED,
    KeywordPlan,
    keyword_form,
)
from km.retrieval.types import ArmCandidate

#: The eligibility predicate — MUST equal ``hybrid._ELIGIBLE`` (pinned by test; not imported: hybrid imports this
#: module lazily inside run_point_path).
ELIGIBLE = "c.retrievable AND d.status IN ('active', 'degraded')"
#: The Han class exactly as migration 0040 spells it (ASCII \\U escapes).
HAN_CLASS = (
    "[\\U00003400-\\U00004DBF\\U00004E00-\\U00009FFF\\U0000F900-\\U0000FAFF\\U00020000-\\U0002FA1F]"
)
#: The Arabic-block class exactly as migration 0065's ELSE branch spells it (the five ranges of
#: ``km.common.fa_fold.ARABIC_BLOCKS``, ASCII \\U escapes) — the guard of the Farsi recompute (``_lateral_tv_sql``).
ARABIC_CLASS = (
    "[\\U00000600-\\U000006FF\\U00000750-\\U0000077F\\U000008A0-\\U000008FF\\U0000FB50-\\U0000FDFF"
    "\\U0000FE70-\\U0000FEFF]"
)
#: The search forms whose ``_tv_sql(form, text)`` is STORED per chunk in ``km.chunk_kw_tv`` (migration 0051), form ->
#: column. Every stored value is byte-for-byte ``_tv_sql(form, text)`` (split_han=True); pinned by
#: tests/integration/test_chunk_kw_tv.py against the trigger function body and the migration file. german is NOT stored
#: (session 115 decision D-KP-2): an unstored form keeps the per-candidate recompute.
STORED_FORMS = {
    "english": "tv_english",
    "russian": "tv_russian",
    "spanish": "tv_spanish",
    HAN_BIGRAM_FORM: "tv_han",
}
#: Session 142 lane fa-search (FA-FC-A items 2-3; owner ruling R-142-23): the Farsi keyword form
#: (``keyword_langs.FA_FOLD_FORM``) is TWO spellings, each its own search form and each STORED by migration 0071:
#:   fa_split = to_tsvector('simple', km.fa_fold(km.strip_bidi(text)))        (the half-space as a space)  -> tv_fa
#:   fa_solid = to_tsvector('simple', km.fa_fold_solid(km.strip_bidi(text)))  (the half-space deleted)     -> tv_fa_solid
#: the two fa legs of the index (migration 0065), byte for byte (pinned against 0071 and the live trigger body by
#: tests/integration/test_fa_keyword_leg.py). A Farsi TERM is lexed in both spellings and counted in each; its count is
#: the GREATER of the two, never the sum (a word without a half-space sits in both spellings: a sum would double it —
#: fa-kwmig probe p01). Kept apart from ``STORED_FORMS`` because 0071 stores them for fa-labelled chunks only (NULL =
#: not stored; the COALESCE recomputes), while the four 0051 forms are stored for every chunk.
FA_SPLIT_FORM = "fa_split"
FA_SOLID_FORM = "fa_solid"
FA_STORED_FORMS = {FA_SPLIT_FORM: "tv_fa", FA_SOLID_FORM: "tv_fa_solid"}
_FA_FOLD_FN = {FA_SPLIT_FORM: "km.fa_fold", FA_SOLID_FORM: "km.fa_fold_solid"}
#: The statement MARKER on the leg's record (``stages.keyword_llm.statement``; session 115 branch review r1 MINOR 1): a
#: CONSTANT code-version label naming the statement that RAN — STORED when it read ``km.chunk_kw_tv`` (any stored form on
#: the split-Han path), RECOMPUTE on the recompute-only paths (german-only terms, the split_han=False known-worse). A
#: km-api still running the pre-0051 code writes no key at all, which the post-deploy check reads as a failure.
STATEMENT_STORED = "stored-kw-tv-v1"
STATEMENT_RECOMPUTE = "recompute"
STATEMENT_NONE = (
    "none"  # every term lexed to nothing: no statement ran (the leg falls back "empty")
)
MAX_TERMS = 3
MAX_TOKENS = 160
TRANSLATE_MAX_TOKENS = 400
ROLE_KEYWORDS = "retrieval_keywords"
ROLE_TRANSLATE = "retrieval_keyword_translate"

FALLBACK_EMPTY = "empty"


@dataclass(frozen=True)
class Term:
    """One search term: its concept (keyword index), its search form, and the surface string."""

    concept: int
    form: str
    surface: str
    target: str | None = None  # the translation target code (LLMK+x), None for an original keyword


# ---------------------------------------------------------------------------------------------------------- parsing


def _strip_fence(reply: str) -> str:
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", str(reply).strip()).strip()


def parse_keywords(reply: str) -> list[str] | None:
    """keywords-v2's ``{"keywords": [...]}`` (a bare JSON array is accepted too); None = unparseable. Truncation to
    ``MAX_TERMS`` is the caller's (it records it)."""
    try:
        obj = json.loads(_strip_fence(reply))
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(obj, dict):
        obj = obj.get("keywords")
    if not isinstance(obj, list) or not all(isinstance(x, str) for x in obj):
        return None
    return [x.strip() for x in obj if x.strip()]


def parse_translations(
    reply: str, keywords: list[str], targets: tuple[str, ...]
) -> dict[int, dict[str, str]] | None:
    """keywords-translate-v1's ``{keyword: {target: translation}}`` -> {keyword index: {target: text}}; None =
    unparseable. A key that differs from the keyword string is matched BY POSITION (never by exact-string identity
    alone, OI-487): the i-th value serves keyword i."""
    try:
        obj = json.loads(_strip_fence(reply))
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    values = list(obj.values())
    out: dict[int, dict[str, str]] = {}
    for i, kw in enumerate(keywords):
        tr = obj.get(kw)
        if not isinstance(tr, dict):
            tr = values[i] if i < len(values) and isinstance(values[i], dict) else None
        if tr is None:
            continue
        got = {
            t: str(tr[t]).strip()
            for t in targets
            if isinstance(tr.get(t), str) and str(tr[t]).strip()
        }
        if got:
            out[i] = got
    return out


def term_form(keyword: str, qlang: str, *, fenced: frozenset[str] = KEYWORD_FENCED) -> str:
    """The keyword's SEARCH FORM: Han-bearing -> han_bigrams; else the question language's own stemmer form when the
    keyword is written in that language's script; else english (Latin) / russian (Cyrillic) / the Farsi fold form
    (Arabic script, ONLY when fa is not fenced — ``fenced`` is the resolved plan's :attr:`KeywordPlan.fenced`; the
    default keeps every output of the fork, where an Arabic-script keyword takes the english form)."""
    shares = {s for s, v in script_shares(keyword).items() if v > 0}
    if Script.HAN in shares:
        return HAN_BIGRAM_FORM
    own = keyword_form(qlang, fenced=fenced) if qlang not in ("mixed", "und") else None
    if own and own != HAN_BIGRAM_FORM and script_of_code(qlang) in shares:
        return own
    if Script.CYRILLIC in shares:
        return "russian"
    if Script.ARABIC in shares and "fa" not in fenced:
        return FA_FOLD_FORM
    return "english"


def translation_targets(enabled: tuple[str, ...], nq: str, qlang: str) -> tuple[str, ...]:
    """LLMK+x's targets: the enabled keyword languages minus the question's own (never X -> X, R-110-1). A mixed/und
    question drops every enabled language whose script it carries."""
    if qlang in ("mixed", "und"):
        present = {s for s, share in script_shares(nq).items() if share > 0.0}
        return tuple(c for c in enabled if script_of_code(c) not in present)
    return tuple(c for c in enabled if c != qlang)


def build_terms(
    keywords: list[str],
    qlang: str,
    translations: dict[int, dict[str, str]] | None = None,
    *,
    fenced: frozenset[str] = KEYWORD_FENCED,
) -> list[Term]:
    """The leg's terms: each keyword (concept i) in its search form, then its translations (same concept). ``fenced``
    = the resolved plan's fence (the live arm passes :attr:`KeywordPlan.fenced`); the default is the fork's."""
    terms = [Term(i, term_form(k, qlang, fenced=fenced), k) for i, k in enumerate(keywords)]
    for i, by_target in sorted((translations or {}).items()):
        for t, surface in sorted(by_target.items()):
            terms.append(Term(i, term_form(surface, t, fenced=fenced), surface, t))
    return terms


# ------------------------------------------------------------------------------------------------------------- SQL


def _check_form(form: str) -> str:
    # a form is interpolated (a regconfig name cannot be bound as to_tsvector's first argument portably): allow-list
    if form != HAN_BIGRAM_FORM and not form.isalpha():
        raise ValueError(f"bad keyword form {form!r}")
    return form


def _split_han(arg: str) -> str:
    return f"(CASE WHEN {arg} ~ '{HAN_CLASS}' THEN km.han_bigrams({arg}) ELSE {arg} END)"


def _tv_sql(form: str, arg: str, *, split_han: bool = True) -> str:
    if form == HAN_BIGRAM_FORM:
        return f"to_tsvector('simple', km.han_bigrams({arg}))"
    # migration 0071's stored expression; Han splitting does not apply to it
    if form in _FA_FOLD_FN:
        return f"to_tsvector('simple', {_FA_FOLD_FN[form]}(km.strip_bidi({arg})))"
    return f"to_tsvector(CAST('{_check_form(form)}' AS regconfig), {_split_han(arg) if split_han else arg})"


def _lateral_tv_sql(form: str, *, split_han: bool = True) -> str:
    """The candidate's tsvector in ``form``: the STORED value (``km.chunk_kw_tv``, one primary-key lookup) with today's
    recompute as the COALESCE fallback, for a stored form on the split-Han path; else today's recompute. The
    ``split_han=False`` known-worse never reads the stored (split) values."""
    col = (STORED_FORMS.get(form) or FA_STORED_FORMS.get(form)) if split_han else None
    tv = _tv_sql(form, "cand.text", split_han=split_han)
    if form in _FA_FOLD_FN:
        # 0071 stores the Farsi forms for fa-labelled chunks only: every other candidate would recompute the fold. An
        # Arabic-free text cannot hold a Farsi term (a fold-form term carries an Arabic letter, term_form), so its
        # recompute is the empty tsvector — the count is the same 0, without the fold (probe p08 times it). ONE
        # EXCEPTION (review r1 m1): tatweel (U+0640) is an Arabic letter the fold DELETES, so a keyword whose only
        # Arabic letter is a tatweel (tatweel + "2020", "pump" + tatweel) folds to an Arabic-free term; guarded it
        # counts 0 on an Arabic-free chunk where unguarded it counts 1. Such a keyword is pathological; accepted.
        tv = f"(CASE WHEN cand.text ~ '{ARABIC_CLASS}' THEN {tv} ELSE ''::tsvector END)"
    if col is None:
        return tv
    return (
        f"COALESCE((SELECT x.{col} FROM km.chunk_kw_tv x WHERE x.chunk_id = cand.chunk_id), {tv})"
    )


def statement_kind(sql: str) -> str:
    """The marker for a built statement: ``STATEMENT_STORED`` iff it reads ``km.chunk_kw_tv``."""
    return STATEMENT_STORED if "FROM km.chunk_kw_tv x" in sql else STATEMENT_RECOMPUTE


def _bag_q_sql(form: str, arg: str) -> str:
    if form == HAN_BIGRAM_FORM:
        return f"plainto_tsquery('simple', km.han_bigrams({arg}))"
    if form in _FA_FOLD_FN:
        return f"plainto_tsquery('simple', {_FA_FOLD_FN[form]}(km.strip_bidi({arg})))"
    return f"plainto_tsquery(CAST('{_check_form(form)}' AS regconfig), {arg})"


def term_structure(conn: Any, term: Term) -> list[tuple[str, int]]:
    """[(lexeme, offset from the term's first position)] in position order; [] = the term lexes to nothing."""
    rows = conn.execute(
        text(f"SELECT lexeme, positions FROM unnest({_tv_sql(term.form, ':t')})"),
        {"t": term.surface},
    ).all()
    pairs = sorted((int(p), str(r.lexeme)) for r in rows for p in (r.positions or []))
    if not pairs:
        return []
    p0 = pairs[0][0]
    return [(lex, p - p0) for p, lex in pairs]


#: the ``unstemmed`` scopes of :func:`tiered_sql` (None = off = today)
UNSTEMMED_SCOPES = (None, "han", "all")
#: a Han-bearing row (the ``unstemmed="han"`` gate): zh, or any row whose text carries Han (mixed / und / other)
HAN_BEARING = f"(c.language = 'zh' OR c.text ~ '{HAN_CLASS}')"
RULE_PHRASE = "phrase"
RULE_PROXIMITY = "proximity"
RULE_DROPPED = "none"  # the term lexed to nothing (no rule ran)


def _uses_proximity(form: str, struct: list[tuple[str, int]], window: int) -> bool:
    return window > 0 and form != HAN_BIGRAM_FORM and len({lex for lex, _o in struct}) > 1


def _prox_count_expr(
    tv: str, struct: list[tuple[str, int]], tag: str
) -> tuple[str, dict[str, Any]]:
    """The PROXIMITY count: positions p of the anchor lexeme with every other distinct lexeme within ``:pw`` of p."""
    binds: dict[str, Any] = {}

    def pos(i: int, lex: str) -> str:
        binds[f"{tag}l{i}"] = lex
        return f"coalesce((SELECT u.positions FROM unnest({tv}) u WHERE u.lexeme = :{tag}l{i}), '{{}}')"

    seq = [lex for lex, _o in struct]
    anchor = next((lex for lex in seq if seq.count(lex) == 1), seq[0])
    others = sorted({lex for lex, _o in struct} - {anchor})
    first = pos(0, anchor)
    conds = [
        f"EXISTS (SELECT 1 FROM unnest({pos(i, lex)}) AS q WHERE q BETWEEN p - CAST(:pw AS int) AND p + CAST(:pw AS int))"
        for i, lex in enumerate(others, start=1)
    ]
    return f"(SELECT count(*) FROM unnest({first}) AS p WHERE {' AND '.join(conds)})", binds


def _count_expr(tv: str, struct: list[tuple[str, int]], tag: str) -> tuple[str, dict[str, Any]]:
    binds: dict[str, Any] = {}

    def pos(i: int) -> str:
        binds[f"{tag}l{i}"] = struct[i][0]
        return f"coalesce((SELECT u.positions FROM unnest({tv}) u WHERE u.lexeme = :{tag}l{i}), '{{}}')"

    first = pos(0)
    conds = []
    for i in range(1, len(struct)):
        binds[f"{tag}o{i}"] = struct[i][1]
        conds.append(f"(p + :{tag}o{i}) = ANY({pos(i)})")
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    return f"(SELECT count(*) FROM unnest({first}) AS p{where})", binds


def tiered_sql(
    conn: Any,
    terms: list[Term],
    n: int,
    *,
    flat: bool = False,
    split_han: bool = True,
    doc_scoped: bool = False,
    proximity_window: int = 0,
    unstemmed: str | None = None,
    hit_counts: bool = False,
    personal: bool = False,
) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    """The leg's statement + binds + the per-term structure record ("" when every term lexes to nothing).

    ``personal`` (PUS-P4-H3, lane E-API-2): the ``cand`` CTE's scan is the store's definer
    ``km.personal_kw_candidates(q, qs, han_only)`` (overlay 0003), which carries the same candidate predicate with the
    store literal (pinned by tests/unit/pus/test_sqltext.py); the candidates' text is joined from ``km.chunks`` under
    row-level security. Everything after ``cand`` is the corpus statement. ``personal=False`` builds today's
    statement byte for byte.

    ``flat`` = the KFLAT known-worse (ts_rank_cd(c.tsv, OR) order, no tiers); ``split_han`` False = the plain-text
    recount known-worse (p01 case 9); ``doc_scoped`` binds ``:d`` (the probe's per-document replay). ``counted`` is
    MATERIALIZED (session 115, decision D-KP-4): inlined, Postgres re-evaluated each per-term count at every reference
    (select list, tiers, total, window sum, ORDER BY); materialised, once per candidate — the same rows.

    ``proximity_window`` / ``unstemmed`` = the two R-136-82 rules (module docstring); their OFF values (0 / None) build
    today's statement byte for byte and leave the per-term record without a ``rule`` key.

    ``hit_counts`` = the R-136-81 report-only field (OI-528): one window aggregate per kept term, ``h{i}`` = the candidate
    rows on which term ``i`` counts (``n{i} > 0``), over EVERY candidate (windows evaluate before ``LIMIT``). It adds
    select-list columns only — ``ORDER BY`` / ``LIMIT`` / binds / the record are untouched, so the rows are the same; OFF
    (the default) builds today's statement byte for byte."""
    if unstemmed not in UNSTEMMED_SCOPES:
        raise ValueError(f"bad unstemmed scope {unstemmed!r} (one of {UNSTEMMED_SCOPES})")
    if (
        isinstance(proximity_window, bool)
        or not isinstance(proximity_window, int)
        or proximity_window < 0
    ):
        raise ValueError(f"bad proximity_window {proximity_window!r} (an int >= 0)")
    record: list[dict[str, Any]] = []
    # per kept term: its SPELLINGS [(search form, structure)] — one for every form but the Farsi fold form, which is
    # counted in its two stored spellings (split, solid; the module's FA_STORED_FORMS note), each that lexes to something
    kept: list[tuple[int, Term, list[tuple[str, list[tuple[str, int]]]]]] = []
    for i, t in enumerate(terms):
        if t.form == FA_FOLD_FORM:
            spell = [
                (f, term_structure(conn, Term(t.concept, f, t.surface, t.target)))
                for f in _FA_FOLD_FN
            ]
            struct = max((s for _f, s in spell), key=len)
            spell = [(f, s) for f, s in spell if s]
        else:
            struct = term_structure(conn, t)
            spell = [(t.form, struct)] if struct else []
        record.append(
            {
                "i": i,
                "concept": t.concept,
                "form": t.form,
                "n_lexemes": len(struct),
                "dropped": not spell,
            }
        )
        if t.form == FA_FOLD_FORM:
            record[-1]["spellings"] = {f: len(s) for f, s in spell}
        if proximity_window > 0:
            record[-1]["rule"] = (
                RULE_DROPPED
                if not spell
                else RULE_PROXIMITY
                if any(_uses_proximity(f, s, proximity_window) for f, s in spell)
                else RULE_PHRASE
            )
        if spell:
            kept.append((i, t, spell))
    if not kept:
        return "", {}, record
    binds: dict[str, Any] = {"n": n}
    forms = sorted({f for _i, _t, sp in kept for f, _s in sp})
    lateral = ", ".join(f"{_lateral_tv_sql(f, split_han=split_han)} AS tv_{f}" for f in forms)
    qor = " || ".join(_bag_q_sql(f, f":t{i}") for i, _t, sp in kept for f, _s in sp)
    for i, t, _s in kept:
        binds[f"t{i}"] = t.surface
    # R-136-82 / OI-530: the unstemmed ('simple') bag of every NON-Han term, OR-ed into the candidate predicate
    plain = [i for i, t, _s in kept if t.form != HAN_BIGRAM_FORM] if unstemmed else []
    if plain:
        qs = " || ".join(_bag_q_sql("simple", f":t{i}") for i in plain)
        gate = "" if unstemmed == "all" else f" AND {HAN_BEARING}"
        source = f"(SELECT ({qor}) AS q, ({qs}) AS qs) o"
        match = f"(c.tsv @@ o.q OR (numnode(o.qs) > 0 AND c.tsv @@ o.qs{gate}))"
    else:
        source = f"(SELECT ({qor}) AS q) o"
        match = "c.tsv @@ o.q"
    if personal:
        binds["kw_han_only"] = bool(plain) and unstemmed != "all"
    counts = []
    for i, _t, spell in kept:
        exprs = []
        for j, (form, struct) in enumerate(spell):
            tag = f"k{i}_" if j == 0 else f"k{i}s{j}_"
            if _uses_proximity(form, struct, proximity_window):
                expr, b = _prox_count_expr(f"v.tv_{form}", struct, tag)
                binds["pw"] = proximity_window
            else:
                expr, b = _count_expr(f"v.tv_{form}", struct, tag)
            binds.update(b)
            exprs.append(expr)
        # a Farsi term's spellings: the GREATER count, never the sum (FA_STORED_FORMS note)
        counts.append(
            f"{exprs[0] if len(exprs) == 1 else 'GREATEST(' + ', '.join(exprs) + ')'} AS n{i}"
        )
    concepts = sorted({t.concept for _i, t, _s in kept})
    concept_hit = [
        "(" + " OR ".join(f"n{i} > 0" for i, t, _s in kept if t.concept == c) + ")::int"
        for c in concepts
    ]
    total = " + ".join(f"n{i}" for i, _t, _s in kept)
    ncols = ", ".join(f"n{i}" for i, _t, _s in kept)
    order = "flat_rank DESC, chunk_id" if flat else "distinct_concepts DESC, total DESC, chunk_id"
    scope = " AND c.doc_id = :d" if doc_scoped else ""
    if personal:
        qs_arg = "o.qs" if plain else "NULL::tsquery"
        cand = (
            "  SELECT c.chunk_id, c.text, k.flat_rank"
            f"    FROM {source}"
            f"   CROSS JOIN LATERAL km.personal_kw_candidates(o.q, {qs_arg}, :kw_han_only) k"
            "    JOIN km.chunks c ON c.chunk_id = k.chunk_id"
            f"   WHERE true{scope}"
        )
    else:
        cand = (
            "  SELECT c.chunk_id, c.text, ts_rank_cd(c.tsv, o.q) AS flat_rank"
            "    FROM km.chunks c JOIN km.documents d USING (doc_id),"
            f"         {source}"
            f"   WHERE numnode(o.q) > 0 AND {match} AND {ELIGIBLE}{scope}"
        )
    sql = (
        "WITH cand AS ("
        f"{cand}"
        "), counted AS MATERIALIZED ("
        f"  SELECT cand.chunk_id, cand.flat_rank, {', '.join(counts)}"
        f"    FROM cand, LATERAL (SELECT {lateral}) v"
        ")"
        f" SELECT chunk_id, flat_rank, {ncols}, ({' + '.join(concept_hit)}) AS distinct_concepts, ({total}) AS total,"
        "        count(*) OVER () AS n_candidates,"
        f"        sum((({total}) > 0)::int) OVER () AS n_matched"
        + "".join(f", sum((n{i} > 0)::int) OVER () AS h{i}" for i, _t, _s in kept if hit_counts)
        + "   FROM counted"
        f"  ORDER BY ({total}) > 0 DESC, {order}"
        "  LIMIT :n"
    )
    return sql, binds, record


@dataclass
class LegResult:
    rows: list[dict[str, Any]]
    n_candidates: int
    n_matched: int
    terms: list[dict[str, Any]]
    statement: str = STATEMENT_RECOMPUTE  # statement_kind() of the statement that ran
    #: R-136-81 (OI-528), report-only: {term index: candidate rows on which that term counts} for every KEPT term —
    #: None when the statement ran without ``hit_counts``. A dropped term has no key (no count, never an invented 0).
    term_hits: dict[int, int] | None = None

    @property
    def prefilter_only(self) -> int:
        return self.n_candidates - self.n_matched


def run_tiered(
    conn: Any,
    terms: list[Term],
    n: int,
    *,
    flat: bool = False,
    split_han: bool = True,
    doc_id: UUID | None = None,
    proximity_window: int = 0,
    unstemmed: str | None = None,
    hit_counts: bool = False,
    personal: bool = False,
) -> LegResult:
    """Run the statement: the top-``n`` MATCHED rows with their per-term counts, tier and total (+ ``term_hits`` when
    ``hit_counts``)."""
    sql, binds, record = tiered_sql(
        conn,
        terms,
        n,
        flat=flat,
        split_han=split_han,
        doc_scoped=doc_id is not None,
        proximity_window=proximity_window,
        unstemmed=unstemmed,
        hit_counts=hit_counts,
        personal=personal,
    )
    if not sql:
        return LegResult([], 0, 0, record, STATEMENT_NONE, {} if hit_counts else None)
    if doc_id is not None:
        binds["d"] = doc_id
    rows = conn.execute(text(sql), binds).all()
    kept = [r["i"] for r in record if not r["dropped"]]
    out = []
    for r in rows:
        m = r._mapping
        if int(m["total"]) > 0:
            out.append(
                {
                    "chunk_id": m["chunk_id"],
                    "per_term": {i: int(m[f"n{i}"]) for i in kept},
                    "distinct_concepts": int(m["distinct_concepts"]),
                    "total": int(m["total"]),
                    "flat_rank": float(m["flat_rank"]),
                }
            )
    n_cand = int(rows[0]._mapping["n_candidates"]) if rows else 0
    n_match = int(rows[0]._mapping["n_matched"]) if rows else 0
    term_hits: dict[int, int] | None = None
    if hit_counts:
        # no candidate row at all = a MEASURED zero for every kept term (the statement ran; nothing matched)
        term_hits = {i: int(rows[0]._mapping[f"h{i}"]) if rows else 0 for i in kept}
    return LegResult(out, n_cand, n_match, record, statement_kind(sql), term_hits)


def run_tiered_guarded(
    conn: Any, terms: list[Term], n: int, timeout_ms: int, **kw: Any
) -> tuple[LegResult | None, str | None]:
    """``run_tiered`` inside a SAVEPOINT with its own ``SET LOCAL statement_timeout`` — the ONE guard the live leg, the
    probe's doc-scoped replay and the reading plugin share. Returns ``(result, None)`` or ``(None, reason)``: a failure
    or a timeout rolls back to the savepoint (restoring the transaction AND the timeout) and never aborts the caller's
    transaction; on success the caller's prior timeout is restored explicitly.

    BOUND: the timeout is PER STATEMENT. The leg issues one ``term_structure`` read per term spelling (a Farsi fold-form
    term has two, fa_split and fa_solid; any other term one) plus the tiered statement, so its worst case is (s + 1) x
    ``timeout_ms`` for s spellings (the term reads are tiny; the tiered statement is the cost).
    The reason "StatementTimeout" is classified by the server message's "statement timeout" substring (psycopg's
    QueryCanceled carries it); any other failure is recorded by its exception TYPE name (branch review r2 NIT d)."""
    prev = conn.execute(text("SELECT current_setting('statement_timeout')")).scalar()
    nested = conn.begin_nested()
    try:
        conn.execute(
            text("SELECT set_config('statement_timeout', :v, true)"), {"v": f"{int(timeout_ms)}ms"}
        )
        res = run_tiered(conn, terms, n, **kw)
        conn.execute(text("SELECT set_config('statement_timeout', :v, true)"), {"v": str(prev)})
        nested.commit()
    except Exception as exc:  # noqa: BLE001 - contained by the savepoint; the caller falls back
        nested.rollback()
        return None, ("StatementTimeout" if "statement timeout" in str(exc) else type(exc).__name__)
    return res, None


def as_arm(rows: list[dict[str, Any]]) -> list[ArmCandidate]:
    """The leg's rows as the keyword arm: rank = the tiered order (RRF reads ranks only); score = the total."""
    return [
        ArmCandidate(chunk_id=r["chunk_id"], score=float(r["total"]), rank=i + 1)
        for i, r in enumerate(rows)
    ]


# ------------------------------------------------------------------------------------------------------ the model


@dataclass
class KeywordDraw:
    """One ask's keyword extraction (and LLMK+x translation) outcome — the leg's input, never an identity key."""

    keywords: list[str] = field(default_factory=list)
    truncated_from: int | None = None
    translations: dict[int, dict[str, str]] | None = None
    targets: tuple[str, ...] = ()
    failure: str | None = (
        None  # exception TYPE name / "Timeout" / "Unparseable" — the leg falls back
    )
    translate_failure: str | None = (
        None  # the LLMK+x call failed: the untranslated leg runs, recorded
    )
    prompt: dict[str, Any] | None = None
    translate_prompt: dict[str, Any] | None = None
    wall_ms: float = 0.0


def _no_retry_client(llm: Any) -> Any:
    """A shallow copy with the transport retry ladder disabled (the budget bounds the call); wrappers pass through."""
    inner = vars(llm).get("_inner") if hasattr(llm, "__dict__") else None
    if inner is not None:
        w = object.__new__(type(llm))
        w.__dict__.update(vars(llm))
        w._inner = _no_retry_client(inner)
        return w
    if hasattr(llm, "retry_backoff_s"):
        c = copy.copy(llm)
        c.retry_backoff_s = ()
        return c
    return llm


def _resolve(cfg: Any, role: str) -> Any:
    from km.common.prompts import resolve_prompt

    return resolve_prompt(cfg, role, generate_model(cfg))


def draw_keywords(
    llm: Any, cfg: Any, nq: str, qlang: str, plan: KeywordPlan, budget_s: float
) -> KeywordDraw:
    """The keyword call (+ the LLMK+x translation call when on), SEQUENTIAL, each bounded by the budget left."""
    t0 = time.monotonic()
    draw = KeywordDraw()
    rp = _resolve(cfg, ROLE_KEYWORDS)
    draw.prompt = rp.as_stamp()
    try:
        reply = llm.generate(
            [{"role": "system", "content": rp.text}, {"role": "user", "content": nq}],
            model=generate_model(cfg),
            max_tokens=MAX_TOKENS,
            temperature=0.0,
            extra_body={"cache": {"no-cache": True}, **thinking_kwargs(False)},
            read_timeout_s=budget_s,
            max_retry_tokens=MAX_TOKENS,
        )
    except Exception as exc:  # noqa: BLE001 - fail-open by design; the TYPE name is recorded
        draw.failure = type(exc).__name__
        draw.wall_ms = (time.monotonic() - t0) * 1000.0
        return draw
    kws = parse_keywords(reply)
    if kws is None:
        draw.failure = "Unparseable"
        draw.wall_ms = (time.monotonic() - t0) * 1000.0
        return draw
    if len(kws) > MAX_TERMS:
        draw.truncated_from = len(kws)
    draw.keywords = kws[:MAX_TERMS]
    if plan.llm_translate and draw.keywords:
        draw.targets = translation_targets(plan.enabled, nq, qlang)
        if draw.targets:
            tp = _resolve(cfg, ROLE_TRANSLATE)
            draw.translate_prompt = tp.as_stamp()
            left = max(0.001, budget_s - (time.monotonic() - t0))
            try:
                treply = llm.generate(
                    [
                        {"role": "system", "content": tp.text},
                        {
                            "role": "user",
                            "content": json.dumps(
                                {
                                    "source_language": qlang,
                                    "targets": list(draw.targets),
                                    "keywords": draw.keywords,
                                },
                                ensure_ascii=False,
                            ),
                        },
                    ],
                    model=generate_model(cfg),
                    max_tokens=TRANSLATE_MAX_TOKENS,
                    temperature=0.0,
                    extra_body={"cache": {"no-cache": True}, **thinking_kwargs(False)},
                    read_timeout_s=left,
                    max_retry_tokens=TRANSLATE_MAX_TOKENS,
                )
                draw.translations = parse_translations(treply, draw.keywords, draw.targets)
                if draw.translations is None:
                    draw.translate_failure = "Unparseable"
            except Exception as exc:  # noqa: BLE001 - fail-open: the untranslated leg runs
                draw.translate_failure = type(exc).__name__
    draw.wall_ms = (time.monotonic() - t0) * 1000.0
    return draw


class KeywordLLMJob:
    """The keyword draw in flight for one ask: launched at the ask's start (it overlaps the query embeds), joined
    before the read transaction opens — never across it. ``collect`` honours ONE per-ask deadline.

    At the deadline the executor is shut down with ``wait=False``: the ask proceeds on today's arm and the late result is
    discarded, but the abandoned worker THREAD is not bounded by the budget — it lives until its one HTTP attempt ends
    (the read timeout = the budget left, plus connect time). It holds no DB connection."""

    def __init__(self, llm: Any, cfg: Any, nq: str, qlang: str, plan: KeywordPlan) -> None:
        self._t0 = time.monotonic()
        self._budget_s = plan.llm_budget_ms / 1000.0
        self._ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kw-llm")
        client = _no_retry_client(llm)
        budget_s = self._budget_s

        def draw(_none: None) -> KeywordDraw:
            return draw_keywords(client, cfg, nq, qlang, plan, budget_s)

        # PUS-P4-H1: the one worker runs under the caller's request plane and store (bound HERE, in the request's
        # own context; on the corpus the wrap returns ``draw`` itself).
        self._fut: Future[KeywordDraw] = self._ex.submit(bind_request_scope(draw), None)

    def cancel(self) -> None:
        self._ex.shutdown(wait=False, cancel_futures=True)

    def collect(self) -> KeywordDraw:
        remaining = max(0.0, self._budget_s - (time.monotonic() - self._t0))
        wait([self._fut], timeout=remaining)
        self._ex.shutdown(wait=False, cancel_futures=True)
        if not self._fut.done():
            return KeywordDraw(failure="Timeout", wall_ms=(time.monotonic() - self._t0) * 1000.0)
        exc = self._fut.exception()
        if exc is not None:
            return KeywordDraw(
                failure=type(exc).__name__, wall_ms=(time.monotonic() - self._t0) * 1000.0
            )
        return self._fut.result()


def start_keyword_llm(llm: Any, cfg: Any, nq: str, qlang: str, plan: KeywordPlan) -> KeywordLLMJob:
    return KeywordLLMJob(llm, cfg, nq, qlang, plan)


# ------------------------------------------------------------------------------------------------ the arm, in-txn


def rules_from_record(record: dict[str, Any]) -> dict[str, Any]:
    """The R-136-82 statement rules a ``stages.keyword_llm`` record says the leg ran with, as ``tiered_sql`` kwargs —
    {} for a record without the keys (every OFF record, and every trace written before the levers existed). The live arm
    builds its rules THROUGH this function, so the probe's doc-scoped replay (``km.retrieval.probe``) cannot drift from it."""
    rules: dict[str, Any] = {}
    w = record.get("proximity_window")
    if isinstance(w, int) and not isinstance(w, bool) and w > 0:
        rules["proximity_window"] = w
    if record.get("zh_unstemmed") is True:
        rules["unstemmed"] = "han"
    return rules


def name_terms(
    concepts: Sequence[Sequence[tuple[str, str]]], first_concept: int, plan: KeywordPlan
) -> list[Term]:
    """K3 lane L7 (DESIGN-KG 1.10.2 H-NAMES; 1.10.5 SV-2): a linked entity's stored name forms as terms of ONE concept
    each, numbered after the draw's keywords; a form's search form is its own language's (:func:`term_form`), its
    ``target`` that language. Search input only (OI-487), like every term."""
    out: list[Term] = []
    for i, forms in enumerate(concepts):
        for surface, lang in forms:
            out.append(
                Term(first_concept + i, term_form(surface, lang, fenced=plan.fenced), surface, lang)
            )
    return out


def run_keyword_llm_arm(
    conn: Any,
    draw: KeywordDraw,
    qlang: str,
    plan: KeywordPlan,
    today: Any,
    *,
    personal: bool = False,
    name_concepts: Sequence[Sequence[tuple[str, str]]] = (),
    from_link: bool = False,
) -> tuple[list[ArmCandidate], dict[str, Any]]:
    """The keyword slot for one ask, inside the caller's read transaction: the tiered leg, or — on any fallback —
    ``today()`` (today's fts_arm). Returns (arm, the ``stages.keyword_llm`` record). ``personal``: the caller's
    decision (``km.retrieval.hybrid.personal_request``) that the leg's candidate scan is the store's definer.

    K3 lane L7, both absent = today's call and record byte for byte: ``name_concepts`` (H-NAMES) adds the linked
    entities' name forms as concepts of their own (:func:`name_terms`); ``from_link`` (SV-2) says the draw is no model's:
    the keyword call was skipped because the link made an exact, specific name hit, and the concepts ARE its names."""
    record: dict[str, Any] = {
        "prompt": draw.prompt,
        "translate_prompt": draw.translate_prompt,
        "llm_ms": round(draw.wall_ms, 1),
        "n_keywords": len(draw.keywords),
        "truncated_from": draw.truncated_from,
        "targets": list(draw.targets),
        "translate_failure": draw.translate_failure,
        "top_k": plan.llm_top_k,
        "fallback": None,
    }
    if from_link:
        record["from_link"] = True
    if draw.failure is not None:
        record["fallback"] = draw.failure
        return today(), record
    terms = build_terms(draw.keywords, qlang, draw.translations, fenced=plan.fenced)
    if name_concepts:
        terms.extend(name_terms(name_concepts, len(draw.keywords), plan))
        record["name_concepts"] = len(name_concepts)
    record["terms"] = [
        {"concept": t.concept, "form": t.form, "surface": t.surface, "target": t.target}
        for t in terms
    ]
    if not terms:
        record["fallback"] = FALLBACK_EMPTY
        return today(), record
    t0 = time.perf_counter()
    if plan.proximity_window > 0:
        record["proximity_window"] = plan.proximity_window
    if plan.zh_unstemmed:
        record["zh_unstemmed"] = True
    rules = rules_from_record(record)
    # R-136-81 (OI-528): the report-only per-keyword hit counts ride on the live leg only — NOT through
    # rules_from_record, so the probe's doc-scoped replay keeps today's statement
    if personal:
        rules["personal"] = True
    res, failure = run_tiered_guarded(
        conn, terms, plan.llm_top_k, plan.llm_statement_timeout_ms, hit_counts=True, **rules
    )
    if res is None:
        record["fallback"] = failure
        record["statement_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        return today(), record
    record.update(
        {
            "statement_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "terms_dropped": sum(1 for r in res.terms if r["dropped"]),
            "rows": len(res.rows),
            "candidates": res.n_candidates,
            "prefilter_only": res.prefilter_only,
            "statement": res.statement,
            # R-136-81 (OI-528), report-only: aligned with record["terms"]; None for a dropped term. The ceiling value is
            # picked later from these (owner: "Record hit counts first").
            "term_hits": [(res.term_hits or {}).get(i) for i in range(len(terms))],
        }
    )
    if all(r["dropped"] for r in res.terms):
        record["fallback"] = FALLBACK_EMPTY
        return today(), record
    return as_arm(res.rows), record


def fail_detail(record: dict[str, Any] | None) -> dict[str, Any] | None:
    """The ``retrieval.keyword_llm_failed`` warning detail — codes and TYPE names only — or None (no failure; an
    EMPTY keyword list is a recorded fallback but not a failure)."""
    if not record:
        return None
    fb = record.get("fallback")
    tf = record.get("translate_failure")
    if (fb is None or fb == FALLBACK_EMPTY) and tf is None:
        return None
    out: dict[str, Any] = {}
    if fb is not None and fb != FALLBACK_EMPTY:
        out["fallback"] = fb
    if tf is not None:
        out["translate_failure"] = tf
    return out
