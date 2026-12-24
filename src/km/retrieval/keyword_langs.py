"""The keyword arm's language plan (session 111, redesign ROW 2 — lane r2; RD REDESIGN-PLAN rev 3 A.3).

Owner rulings: R-110-2 (first-class optimisation is permitted in the KEYWORD arm only), R-110-4 (the first-class retrieval
set is a NEW retrieval-side key, here ``[retrieval.redesign] keyword_languages``), R-110-14 (a translation only ever ADDS
to the original question), R-110-17 (b') (the deployment's enabled set = the first-class set plus the ADMIN-APPROVED
corpus-driven additions, ``keyword_languages_extra``; start-up refuses a set the query detector cannot recognise).

Every key lives under the km.toml-only subtree ``retrieval.redesign.`` (``ADMIN_EDITABLE_EXCLUDE_PREFIXES`` since session
111 step 0). ABSENT keys == today: ``keyword_mode = "today"`` runs the unchanged AND arm (``hybrid.build_fts_sql``) and no
translation is made. ``resolve_keyword_plan`` validates EVERY key in every mode, so a typo fails km-api at boot
(``km.api.app._keyword_lever_boot_check``) rather than on the day the lever is flipped.

The CAPABILITY table is DERIVED from the registries, never enumerated here (R-110-17 item 2):
  tier 1  CAPABLE: a keyword form (a Postgres stemmer in ``REGCONFIG_BY_CODE`` — migration 0039's map — or zh through
          ``km.han_bigrams``, migration 0040, or — only while ENABLED, see ``KEYWORD_FENCED`` — fa through the Farsi
          fold, migrations 0065 / 0071) AND a ``km.common.lang.KNOWN`` row (query detection can NAME it) AND rows in
          both answer maps (``composer._LANGUAGE_INSTRUCTION``, ``ask.EMPTY_SELECTION_ANSWER``) AND a translation-target name.
  tier 2  a stemmer exists, recognition is not built (no registry/answer/name row) — development work.
  tier 3  no keyword form at all (no stemmer, not Han) — development work.
Only tier-1 codes may be enabled; an enabled code must ALSO be recognisable under the live config
(``first_class() | query_detect_extra()``), or a question in it would read 'und' and be translated INTO itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from km.common.config import ConfigError, cfg_value
from km.common.lang import KNOWN, REGCONFIG_BY_CODE, first_class, query_detect_extra

_PREFIX = "retrieval.redesign."

KEYWORD_MODE_TODAY = "today"
#: Session 113 (owner ruling R-113-3, lane L-KW): the LLM-keyword leg (``km.retrieval.keyword_llm``) — <= 3 LLM-extracted
#: critical keywords, an OR search tiered by distinct terms matched then total occurrences, top ``keyword_llm_top_k``. It
#: REPLACES today's AND arm in the keyword slot, under EITHER pool mode (R-112-5: no dependency on pool_mode).
#: The OR-of-every-lexeme "or_legs" mode was REJECTED by the owner and REMOVED (fold 11 ii).
KEYWORD_MODE_LLM_TERMS = "llm_terms"
KEYWORD_MODES = frozenset({KEYWORD_MODE_TODAY, KEYWORD_MODE_LLM_TERMS})

DEFAULT_LLM_TOP_K = 20
DEFAULT_LLM_BUDGET_MS = 10000
DEFAULT_LLM_STATEMENT_TIMEOUT_MS = 30000
#: Session 137 lane PROXZH (owner ruling R-136-82; OI-528 (ii)): the multi-word count rule's window. 0 = OFF = today's
#: exact phrase (controller decision D-KW-1); N > 0 = every word within N positions of an occurrence of the first word.
DEFAULT_PROXIMITY_WINDOW = 0

#: The keyword form of zh: overlapping Han bigrams through 'simple' (migration 0040), not a stemmer.
HAN_BIGRAM_FORM = "han_bigrams"
#: Session 142 lane fa-search (FA-FC-A item 2; owner ruling R-142-23): the keyword form of fa — the Farsi FTS fold of
#: migration 0065 through 'simple', in BOTH of its spellings (``km.fa_fold`` = the half-space as a space,
#: ``km.fa_fold_solid`` = the half-space deleted), each STORED by migration 0071 (``tv_fa`` / ``tv_fa_solid``). Never
#: the bare registry regconfig 'simple' (no fold). ``keyword_llm`` expands it into its two spellings.
FA_FOLD_FORM = "fa_fold"

#: Translation-target NAMES used in the prompt (lever B's measured template, the name substituted — probe q03).
TARGET_NAMES: dict[str, str] = {
    "en": "English",
    "ru": "Russian",
    "zh": "Chinese",
    "es": "Spanish",
    "de": "German",
    "fa": "Persian",  # session 142 lane fa-search, FA-FC-A item 4 (R-142-23)
}

LEVER_KEYS: tuple[str, ...] = tuple(
    _PREFIX + k
    for k in (
        "keyword_mode",
        "keyword_languages",
        "keyword_languages_extra",
        "keyword_extra_min_documents",
        "keyword_llm_top_k",
        "keyword_llm_translate",
        "keyword_llm_budget_ms",
        "keyword_llm_statement_timeout_ms",
        "keyword_proximity_window",
        "keyword_zh_unstemmed",
    )
)


#: Codes whose keyword form stays FENCED (None, capability tier 3) unless the deployment ENABLES them. History: Farsi
#: DESIGN §2.3(f), owner ruling F-O10 (b) (R-141b-16) fenced fa because ``REGCONFIG_BY_CODE["fa"] = "simple"`` would make
#: it keyword-capable by itself. Owner ruling R-142-23 re-ruled F-O10: the Farsi keyword arm is built (form
#: :data:`FA_FOLD_FORM`, migration 0071's stored columns, a translation-target name) and goes ON with the first-class
#: change. THE LEVER (session 142 lane fa-search, decision D-FASEARCH-1) is ``"fa"`` in ``keyword_languages`` (or
#: ``keyword_languages_extra``): the fence is lifted for exactly the codes the resolved plan enables
#: (:attr:`KeywordPlan.fenced`), so with fa not enabled every keyword-arm output is today's byte for byte — including a
#: Persian question's keywords, which keep today's english form. Enabling fa needs it recognisable
#: (``first_class() | query_detect_extra()``, unchanged), i.e. the first-class change (R-142-23's record note).
KEYWORD_FENCED: frozenset[str] = frozenset({"fa"})


def keyword_form(code: str, *, fenced: frozenset[str] = KEYWORD_FENCED) -> str | None:
    """The keyword SQL form of a language code: a regconfig name, :data:`HAN_BIGRAM_FORM`, :data:`FA_FOLD_FORM`, or
    None (no form, or fenced — by default :data:`KEYWORD_FENCED`; a resolved plan passes :attr:`KeywordPlan.fenced`)."""
    if code == "zh":
        return HAN_BIGRAM_FORM
    if code in fenced:
        return None
    if code == "fa":
        return FA_FOLD_FORM
    return REGCONFIG_BY_CODE.get(code)


def fenced_for(enabled: tuple[str, ...] | list[str]) -> frozenset[str]:
    """The fence under an enabled set: :data:`KEYWORD_FENCED` minus the enabled codes (D-FASEARCH-1)."""
    return KEYWORD_FENCED - frozenset(enabled)


def _answer_map_codes() -> tuple[frozenset[str], frozenset[str]]:
    # Lazy: ask/composer import the retrieval stack, which imports this module.
    from km.retrieval.ask import EMPTY_SELECTION_ANSWER
    from km.retrieval.composer import _LANGUAGE_INSTRUCTION

    return frozenset(_LANGUAGE_INSTRUCTION), frozenset(EMPTY_SELECTION_ANSWER)


def capability_table(cfg: dict | None = None) -> dict[str, dict[str, Any]]:
    """Every code with a keyword form or a registry row -> its capability facts and tier (module docstring). A fenced
    code (:data:`KEYWORD_FENCED`) has no form unless ``cfg`` enables it (:func:`fenced_for`)."""
    instruction, abstain = _answer_map_codes()
    recognisable = first_class(cfg) | set(query_detect_extra(cfg))
    fenced = (
        fenced_for(
            _code_list(cfg, "keyword_languages") + _code_list(cfg, "keyword_languages_extra")
        )
        if cfg is not None
        else KEYWORD_FENCED
    )
    out: dict[str, dict[str, Any]] = {}
    for code in sorted(set(REGCONFIG_BY_CODE) | set(KNOWN)):
        form = keyword_form(code, fenced=fenced)
        facts = {
            "keyword_form": form,
            "known_row": code in KNOWN,
            "instruction_row": code in instruction,
            "abstain_row": code in abstain,
            "target_name": code in TARGET_NAMES,
        }
        if form is None:
            tier = 3
        elif all(facts[k] for k in ("known_row", "instruction_row", "abstain_row", "target_name")):
            tier = 1
        else:
            tier = 2
        out[code] = {**facts, "tier": tier, "recognisable": code in recognisable}
    return out


@dataclass(frozen=True)
class KeywordPlan:
    """The resolved keyword-arm configuration (see the module docstring)."""

    mode: str
    languages: tuple[str, ...]
    extra: tuple[str, ...]
    llm_top_k: int = DEFAULT_LLM_TOP_K
    llm_translate: bool = False
    llm_budget_ms: int = DEFAULT_LLM_BUDGET_MS
    llm_statement_timeout_ms: int = DEFAULT_LLM_STATEMENT_TIMEOUT_MS
    #: R-136-82 (lane PROXZH), both DARK by default: the proximity window (0 = exact phrase, today) and the Chinese-passage
    #: unstemmed candidate form (OI-530). Read only by the llm_terms leg (``keyword_llm.run_keyword_llm_arm``).
    proximity_window: int = DEFAULT_PROXIMITY_WINDOW
    zh_unstemmed: bool = False

    @property
    def llm_terms(self) -> bool:
        return self.mode == KEYWORD_MODE_LLM_TERMS

    @property
    def enabled(self) -> tuple[str, ...]:
        """keyword_languages then keyword_languages_extra, in declared order (the interleave order)."""
        return self.languages + self.extra

    @property
    def fenced(self) -> frozenset[str]:
        """The keyword-form fence under this plan: :data:`KEYWORD_FENCED` minus the enabled codes (D-FASEARCH-1)."""
        return fenced_for(self.enabled)


def _code_list(cfg: dict, key: str) -> tuple[str, ...]:
    raw = cfg_value(cfg, _PREFIX + key, default=None)
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, list | tuple):
        raise ConfigError(
            f"{_PREFIX}{key} must be a list of language codes, not {raw!r} (a bare string would iterate as characters)"
        )
    codes = tuple(str(c) for c in raw)
    dupes = sorted({c for c in codes if codes.count(c) > 1})
    if dupes:
        raise ConfigError(f"{_PREFIX}{key} names a duplicate code: {dupes}")
    return codes


def _positive_int(cfg: dict, key: str, default: int, *, minimum: int) -> int:
    v = cfg_value(cfg, _PREFIX + key, default=default)
    if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
        raise ConfigError(f"{_PREFIX}{key}={v!r} — must be an int >= {minimum}")
    return v


def resolve_keyword_plan(cfg: dict) -> KeywordPlan:
    """Validate and resolve every keyword-arm key; refuses (ConfigError) rather than running dark."""

    mode = cfg_value(cfg, _PREFIX + "keyword_mode", default=KEYWORD_MODE_TODAY)
    if mode not in KEYWORD_MODES:
        raise ConfigError(
            f"{_PREFIX}keyword_mode={mode!r} — must be one of {sorted(KEYWORD_MODES)}"
        )
    languages = _code_list(cfg, "keyword_languages")
    extra = _code_list(cfg, "keyword_languages_extra")
    both = sorted(set(languages) & set(extra))
    if both:
        raise ConfigError(
            f"{_PREFIX}keyword_languages and keyword_languages_extra both name {both} — the extra set is the "
            "deployment's ADDITIONS to the first-class set (R-110-17 (b'))"
        )
    table = capability_table(cfg)
    for code in languages + extra:
        row = table.get(code)
        if row is None or row["tier"] != 1:
            tier = None if row is None else row["tier"]
            raise ConfigError(
                f"{_PREFIX}: {code!r} is not keyword-capable (capability tier {tier}; tier 1 needs a keyword form, a "
                "registry row, both answer-map rows and a target name — R-110-17 item 2)"
            )
        if not row["recognisable"]:
            raise ConfigError(
                f"{_PREFIX}: {code!r} is not recognisable by query detection (not in [languages].first_class or "
                "query_detect_extra): a question in it would read 'und' and be translated INTO itself (RD A.3)"
            )
    translate = cfg_value(cfg, _PREFIX + "keyword_llm_translate", default=False)
    if not isinstance(translate, bool):
        raise ConfigError(
            f"{_PREFIX}keyword_llm_translate={translate!r} — must be a boolean (a string 'false' would read as on)"
        )
    if translate and not (languages + extra):
        raise ConfigError(
            f"{_PREFIX}keyword_llm_translate=true with an EMPTY keyword_languages set: the keywords would be translated "
            "into nothing and the leg would silently equal the untranslated one — set keyword_languages first"
        )
    zh_unstemmed = cfg_value(cfg, _PREFIX + "keyword_zh_unstemmed", default=False)
    if not isinstance(zh_unstemmed, bool):
        raise ConfigError(
            f"{_PREFIX}keyword_zh_unstemmed={zh_unstemmed!r} — must be a boolean (a string 'false' would read as on)"
        )
    return KeywordPlan(
        mode=str(mode),
        languages=languages,
        extra=extra,
        llm_top_k=_positive_int(cfg, "keyword_llm_top_k", DEFAULT_LLM_TOP_K, minimum=1),
        llm_translate=translate,
        llm_budget_ms=_positive_int(cfg, "keyword_llm_budget_ms", DEFAULT_LLM_BUDGET_MS, minimum=1),
        llm_statement_timeout_ms=_positive_int(
            cfg, "keyword_llm_statement_timeout_ms", DEFAULT_LLM_STATEMENT_TIMEOUT_MS, minimum=1
        ),
        proximity_window=_positive_int(
            cfg, "keyword_proximity_window", DEFAULT_PROXIMITY_WINDOW, minimum=0
        ),
        zh_unstemmed=zh_unstemmed,
    )
