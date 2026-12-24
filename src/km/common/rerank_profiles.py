"""The reranker PROFILE registry — code-CLOSED, keyed by the STATED weights root (R-147-264).

Session 111 lane rr (RR PLAN rev 3 rows 1-3; owner rulings R-110-7 / R-110-14; D-IMPL-318).
``km-rerank`` can be served by more than one reranker, and each needs different CLIENT-side
handling:

* ``BAAI/bge-reranker-v2-m3`` (the FALLBACK — which weights serve ``km-rerank`` is an owner ruling, R-110-7;
  read it from docs/CURRENT-STATE.md or the stated root, never from this docstring): the raw query and
  document go on the wire; the input bound counts with the BGE-M3 tokenizer plus 4 XLM-R pair
  specials against the architectural 8192 window.
* ``Qwen/Qwen3-Reranker-4B`` (R-110-7): vLLM's ``/rerank`` does NOT apply the model's instruction
  template, and scoring the raw pair is the known-worse arm (lane XL bake-off: raw recall@10
  0.20-0.33 against ~0.9 templated), so the CODE wraps every query and document in the pinned
  template ``qwen3-rr-v1`` (``prompts/rerank/qwen3-rr-v1.toml``); the bound counts the pair AS
  SENT with the Qwen3 tokenizer (0 extra specials — the template carries them; RR P4: 56/56
  exact against the engine), against the stated ``max_model_len``.

DELIBERATE DEVIATION from the ``[prompts.*].by_model`` convention (CLAUDE.md "Prompts are PER
SERVED MODEL"): there an unlisted model falls back to a default prompt; here the fallback would be
the known-worse raw arm, so the registry is closed in CODE and an unknown root REFUSES
(``km.common.llm.RerankIdentityError``). A root joins only with a demonstrated effect
(D-IMPL-191). Qwen3-Reranker-8B shares the card's format but is NOT listed unmeasured.

The per-root RETRIEVAL settings (``tau``, ``query_mode``) are km.toml-only
(``[retrieval.rerank_by_model."<root>"]``, excluded from admin edits by the
``retrieval.rerank_by_model.`` prefix) and are read here too, so ONE module answers "what does the
point path do for the reranker that is serving right now". They replace the retired keys
``retrieval.tau`` and ``retrieval.rerank_translate_query``.

This module is PURE (no network, no ``km.common.llm`` import): the identity read and its cache
live in ``km.common.llm`` beside ``LLMError``.
"""

from __future__ import annotations

import hashlib
import math
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from km.common.config import REPO_ROOT, Config, ConfigError, cfg_value

BGE_RERANKER_ROOT = "BAAI/bge-reranker-v2-m3"
QWEN3_RERANKER_4B_ROOT = "Qwen/Qwen3-Reranker-4B"

#: Tokenizer kinds a profile can name. ``bge-m3`` is ``[chunk].tokenizer_path`` (the chunker's
#: own tokenizer); ``qwen3-reranker`` is ``[rerank].qwen3_tokenizer_path`` (fetched pinned by
#: ``deploy/fetch-models.sh``, sha256 ``QWEN3_TOKENIZER_SHA256``).
TOKENIZER_BGE_M3 = "bge-m3"
TOKENIZER_QWEN3_RERANKER = "qwen3-reranker"

#: The HF revision + bytes the Qwen3 tokenizer is pinned to (RR P10; the P4 agreement bytes).
QWEN3_TOKENIZER_SHA256 = "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4"
QWEN3_TOKENIZER_DEFAULT_PATH = "models/qwen3-reranker-tokenizer.json"

#: Where the template files live (one TOML per template id: prefix / suffix / instruct).
TEMPLATE_DIR = REPO_ROOT / "prompts" / "rerank"


@dataclass(frozen=True)
class RerankProfile:
    """What the client does for one served reranker (keyed by its weights root)."""

    root: str
    profile_id: str
    #: ``None`` = no template: the raw query/document go on the wire.
    template_id: str | None
    tokenizer: str
    #: Tokens the ENGINE adds around one (query, document) pair beyond what is counted.
    pair_special_tokens: int
    #: The model's own ceiling when the architecture fixes one (XLM-R: 8192); ``None`` = the
    #: window is the SERVING choice and is the stated ``max_model_len``.
    architectural_window: int | None
    #: The window assumed when no ``max_model_len`` is stated (logged loudly by the
    #: caller). For Qwen3 this is the serve RR P3 recorded (``--max-model-len 8192``).
    fallback_window: int
    #: When the profile's tokenizer file is missing: ``True`` = skip the bound with a WARNING
    #: (bge: today's behaviour, unreachable by today's chunks), ``False`` = refuse any pair whose
    #: byte bound reaches the window (Qwen3: its tokenizer counts up to 4.6x BGE's, RR P5).
    fail_open_without_tokenizer: bool
    #: Session 111 lane ppl (Fable r1 F1): the MEASURED evidence that licenses query_mode
    #: ``per_passage_language`` for this profile, or ``None`` (the mode is REFUSED). The evidence
    #: licenses SPLITTING one pool into per-class rerank calls (a passage's score does not depend
    #: on its batch companions); it does NOT measure that a translated-query score and an
    #: original-query score sit on one scale against one tau — that rests on the design mandate
    #: of R-110-1 / R-110-14, not on a reading. A root joins only with its own reading.
    per_passage_licence: str | None = None


REGISTRY: dict[str, RerankProfile] = {
    BGE_RERANKER_ROOT: RerankProfile(
        root=BGE_RERANKER_ROOT,
        profile_id="bge-reranker-v2-m3",
        template_id=None,
        tokenizer=TOKENIZER_BGE_M3,
        pair_special_tokens=4,  # <s> q </s></s> d </s>
        architectural_window=8192,  # XLM-R max_position_embeddings 8194
        fallback_window=8192,
        fail_open_without_tokenizer=True,
        per_passage_licence=(
            "eval/reports/session-110/lanes/xl/p00_serve_probe.json "
            "rerank_batch_independence.max_abs_diff 0.000755; summary.json "
            "G_composition_spotcheck.run1 max_abs_diff 0.000767, tau_membership_flips 0"
        ),
    ),
    QWEN3_RERANKER_4B_ROOT: RerankProfile(
        root=QWEN3_RERANKER_4B_ROOT,
        profile_id="qwen3-reranker-4b",
        template_id="qwen3-rr-v1",
        tokenizer=TOKENIZER_QWEN3_RERANKER,
        pair_special_tokens=0,  # RR P4: engine count == plain count of the templated pair
        architectural_window=None,
        fallback_window=8192,
        fail_open_without_tokenizer=False,
    ),
}


def profile_for(root: str) -> RerankProfile | None:
    """The registered profile for ``root``, or ``None`` (the caller refuses)."""
    return REGISTRY.get(root)


# ------------------------------------------------------------------------------ templates


@dataclass(frozen=True)
class RerankTemplate:
    """A client-side reranker template, loaded from ``prompts/rerank/<id>.toml``."""

    template_id: str
    path: Path
    #: sha256 of the FILE bytes (compare with ``sha256sum``).
    sha256: str
    prefix: str
    suffix: str
    instruct: str

    def query(self, q: str) -> str:
        return f"{self.prefix}<Instruct>: {self.instruct}\n<Query>: {q}\n"

    def document(self, d: str) -> str:
        return f"<Document>: {d}{self.suffix}"


def template_path(template_id: str) -> Path:
    return TEMPLATE_DIR / f"{template_id}.toml"


@cache
def load_template(template_id: str) -> RerankTemplate:
    """Read + validate one template file (once per process)."""
    path = template_path(template_id)
    raw = path.read_bytes()
    data = tomllib.loads(raw.decode("utf-8"))
    missing = [k for k in ("prefix", "suffix", "instruct") if not isinstance(data.get(k), str)]
    if missing:
        raise ConfigError(f"rerank template {path} lacks string key(s) {missing}")
    extra = sorted(set(data) - {"prefix", "suffix", "instruct"})
    if extra:
        raise ConfigError(f"rerank template {path} carries unknown key(s) {extra}")
    return RerankTemplate(
        template_id=template_id,
        path=path,
        sha256=hashlib.sha256(raw).hexdigest(),
        prefix=data["prefix"],
        suffix=data["suffix"],
        instruct=data["instruct"],
    )


def template_for(profile: RerankProfile) -> RerankTemplate | None:
    return None if profile.template_id is None else load_template(profile.template_id)


# ------------------------------------------------------------------ per-root retrieval settings

#: ``original``: rerank with the normalized query. ``translate_ru_replace``: OI-217 lever B
#: exactly as it ran under the retired ``retrieval.rerank_translate_query = "ru"`` — a Russian
#: query is translated to English (``km.retrieval.rerank_translate.rerank_query_for``, fail-open)
#: and the translation REPLACES it for the rerank call; every other query language is
#: byte-untouched. The retired value ``"off"`` is ``original``; ``"both"`` is DROPPED (no
#: production reader — session-111 rr probe P7).
QUERY_MODE_ORIGINAL = "original"
QUERY_MODE_TRANSLATE_RU_REPLACE = "translate_ru_replace"
#: Session 111 lane ppl (owner ruling R-110-14: "per-passage-language scoring is BUILT but OFF
#: ... always on under the bge fallback"). The en/ru REALIZATION of R-110-1: a passage in the
#: OTHER of {en, ru} is scored against the lever-B translation of the question
#: (``rerank_query_for``, fail-open); every other passage — the question's own language,
#: ``und``, ``mixed`` and any THIRD language (RD B.2) — against the ORIGINAL. Two rerank calls in
#: parallel, scores merged by pool position. Licensed per PROFILE (``per_passage_licence``).
QUERY_MODE_PER_PASSAGE_LANGUAGE = "per_passage_language"
QUERY_MODES = frozenset(
    {QUERY_MODE_ORIGINAL, QUERY_MODE_TRANSLATE_RU_REPLACE, QUERY_MODE_PER_PASSAGE_LANGUAGE}
)

#: The two passage classes of ``per_passage_language``.
PASSAGE_ORIGINAL = "original"
PASSAGE_TRANSLATED = "translated"


def passage_query_class(passage_lang: str | None, translated_lang: str | None) -> str:
    """Which query a passage is scored against under ``per_passage_language``.

    ``translated_lang`` is the language of the lever-B translation actually obtained (the other
    of {en, ru}), or ``None`` when none exists (question outside {en, ru}, fail-open, or not
    requested). ONE rule, shared by the point path and the probe replay.
    """
    if translated_lang is not None and passage_lang == translated_lang:
        return PASSAGE_TRANSLATED
    return PASSAGE_ORIGINAL


def rerank_slots_per_unit(query_mode: str) -> int:
    """Concurrent km-rerank calls ONE ask can hold under ``query_mode`` (OI-390 width sizing)."""
    return 2 if query_mode == QUERY_MODE_PER_PASSAGE_LANGUAGE else 1


#: The table key and its leaves.
RERANK_BY_MODEL_KEY = "retrieval.rerank_by_model"
_SETTING_KEYS = frozenset({"tau", "query_mode"})

#: Keys the per-root table replaced. Present in km.toml -> the boot check refuses (an operator
#: editing the old key must not be silently ignored).
RETIRED_KEYS = ("retrieval.tau", "retrieval.rerank_translate_query")
_ABSENT = object()


class RerankConfigError(ConfigError):
    """The ``[retrieval.rerank_by_model]`` table is missing, malformed, or lacks a row."""


@dataclass(frozen=True)
class RerankSettings:
    root: str
    tau: float
    query_mode: str


def _toml(cfg: Config | dict) -> dict:
    return cfg.toml if isinstance(cfg, Config) else cfg


def _table(cfg: Config | dict) -> dict[str, Any]:
    # Read the table as a DICT, never a dotted path THROUGH a root: roots carry '/' today and
    # may carry '.' ("Qwen/Qwen3.6-..."), which cfg_value would split on.
    table = cfg_value(_toml(cfg), RERANK_BY_MODEL_KEY, default=None)
    if not isinstance(table, dict):
        raise RerankConfigError(
            f"[{RERANK_BY_MODEL_KEY}] is missing or not a table — km.toml must carry one "
            f'[retrieval.rerank_by_model."<root>"] table (tau, query_mode) per registered root '
            f"{sorted(REGISTRY)}"
        )
    return table


def _parse_row(root: str, row: Any) -> RerankSettings:
    where = f'[retrieval.rerank_by_model."{root}"]'
    if not isinstance(row, dict):
        raise RerankConfigError(f"{where} is not a table")
    unknown = sorted(set(row) - _SETTING_KEYS)
    missing = sorted(_SETTING_KEYS - set(row))
    if unknown or missing:
        raise RerankConfigError(f"{where}: missing {missing}, unknown {unknown}")
    tau = row["tau"]
    if isinstance(tau, bool) or not isinstance(tau, int | float) or not math.isfinite(tau):
        raise RerankConfigError(f"{where}.tau = {tau!r} is not a finite number")
    if not 0.0 <= float(tau) <= 1.0:
        raise RerankConfigError(f"{where}.tau = {tau!r} is outside [0, 1]")
    mode = row["query_mode"]
    if mode not in QUERY_MODES:
        raise RerankConfigError(
            f"{where}.query_mode = {mode!r} — must be one of {sorted(QUERY_MODES)}"
        )
    if mode == QUERY_MODE_PER_PASSAGE_LANGUAGE:
        profile = REGISTRY.get(root)
        if profile is None or profile.per_passage_licence is None:
            licensed = sorted(r for r, p in REGISTRY.items() if p.per_passage_licence)
            raise RerankConfigError(
                f"{where}.query_mode = {mode!r}: the profile has no per_passage_language licence "
                f"(the split-call score merge is measured for {licensed} only; a root joins with "
                "its own batch-independence reading — Fable r1 F1, session 111 lane ppl)"
            )
    return RerankSettings(root=root, tau=float(tau), query_mode=str(mode))


def rerank_settings(cfg: Config | dict, root: str) -> RerankSettings:
    """``tau`` + ``query_mode`` for the reranker whose STATED root is ``root``.

    Raises ``RerankConfigError`` (a ``ConfigError``) when the table or the root's row is absent
    or malformed — a registered root with no row is a repository fault, never a default.
    """
    table = _table(cfg)
    if root not in table:
        raise RerankConfigError(
            f'no [retrieval.rerank_by_model."{root}"] row in km.toml (rows: {sorted(table)})'
        )
    return _parse_row(root, table[root])


def any_row_uses_per_passage(cfg: Config | dict) -> bool:
    """Config-only: does ANY ``[retrieval.rerank_by_model]`` row carry ``per_passage_language``?

    The fan-out sizer's pre-check (no network): only then is the serving root read to size
    km-rerank at 2 slots per unit. An absent/malformed table answers False (the boot check,
    not this, refuses it).
    """
    table = cfg_value(_toml(cfg), RERANK_BY_MODEL_KEY, default=None)
    if not isinstance(table, dict):
        return False
    return any(
        isinstance(row, dict) and row.get("query_mode") == QUERY_MODE_PER_PASSAGE_LANGUAGE
        for row in table.values()
    )


def validate_rerank_config(cfg: Config | dict) -> dict[str, RerankSettings]:
    """The NETWORK-FREE boot check of the per-root table (km-api start-up).

    Refuses: a retired key still present in km.toml, a missing/malformed table, a row for a root
    the registry does not know (it could never be selected — a typo), and a registered root with
    no row. Reads the RAW km.toml (``Config.toml``), never the km.config-merged view.
    """
    toml = _toml(cfg)
    present = [k for k in RETIRED_KEYS if cfg_value(toml, k, default=_ABSENT) is not _ABSENT]
    if present:
        raise RerankConfigError(
            f"retired key(s) {present} still in km.toml — the per-root table "
            f'[retrieval.rerank_by_model."<root>"] (tau, query_mode) replaced them (session 111)'
        )
    table = _table(toml)
    unknown = sorted(set(table) - set(REGISTRY))
    if unknown:
        raise RerankConfigError(
            f"[{RERANK_BY_MODEL_KEY}] rows for unregistered root(s) {unknown}; the registry "
            f"(km.common.rerank_profiles.REGISTRY) knows {sorted(REGISTRY)}"
        )
    return {root: rerank_settings(toml, root) for root in REGISTRY}


# ------------------------------------------------------------------------------- tokenizers


def tokenizer_path(cfg: Config | dict, kind: str) -> Path | None:
    """The configured file for tokenizer ``kind`` (absolute), or ``None`` when unconfigured."""
    toml = _toml(cfg)
    if kind == TOKENIZER_BGE_M3:
        rel = cfg_value(toml, "chunk.tokenizer_path", default=None)
    elif kind == TOKENIZER_QWEN3_RERANKER:
        rel = cfg_value(toml, "rerank.qwen3_tokenizer_path", default=None)
    else:
        raise ValueError(f"unknown rerank tokenizer kind {kind!r}")
    if not rel:
        return None
    path = Path(str(rel))
    return path if path.is_absolute() else REPO_ROOT / path
