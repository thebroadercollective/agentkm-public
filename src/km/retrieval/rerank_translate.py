"""OI-217 lever B: translate the normalized query for the km-rerank call ONLY.

The prompt, params and post-processing are VERBATIM the measured campaign's
(eval/tools/oi217_rerank_levers.py:242-262, session 34, D-IMPL-178) — any change
invalidates the T1 evidence. Fail-open is the contract: this function NEVER raises
(run_ask deliberately does not degrade on point-path failures, ask.py:186-195, so an
escaping exception here would 500 the ask). Failure detail is type-name-only (T10-DA-1).

Pinned contract:

- ``qlang`` outside {'ru', 'en'} is a no-op — the original ``nq`` is returned WITHOUT a
  model call (the campaign's ``_TRANSLATE_TARGET.get`` early return).
- E9 B1: ``zh`` is a documented no-op — the lever is RU-only by contract (D4 option L-1);
  generalising it is gold-blocked (OI-268: the deferred OI row filed at the B1 records
  step, trigger = a zh retrieval gold set).
- The generate call is phase-resolved via ``generate_model(cfg)`` (invariant 6 / OI-122):
  never a literal endpoint name.
- ``extra_body={"cache": {"no-cache": True}}`` is mandatory — the production ``LLMClient``
  does not add it for ``generate`` (OI-57/OI-118), and a cached translation would silently
  invalidate any measurement taken through this path.
- ``chat_template_kwargs {enable_thinking: false}`` is mandatory (owner ruling 2026-09-14).
  This is a one-line TRANSLATION with a 192-token cap: a reasoning trace consumes the budget
  and the reply comes back empty. MEASURED, not hypothetical — surge run 3 recorded
  ``rerank_translation_failed`` with ``exception: LLMEmptyAnswer`` on 147 of 147 RU items
  (144/147 in the repeat, 0 in run 2 on the pre-parser serve), i.e. lever B was fail-open
  for EVERY RU query in the run that was frozen. The campaign's prompt, params and
  post-processing are unchanged; this key is a serve-compatibility switch, not a param.
- A whitespace-only reply is a FAILURE (``EmptyTranslation``), not an empty rerank query.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from km.common.config import cfg_value, generate_model
from km.common.llm import thinking_kwargs

#: qlang -> target language name used in the measured prompt.
_TRANSLATE_TARGET = {"ru": "English", "en": "Russian"}
#: qlang -> the label recorded as the translated query's language.
_TARGET_LANG = {"ru": "en", "en": "ru"}
#: Output cap from the measured campaign.
_MAX_TOKENS = 192


@dataclass(frozen=True)
class RerankQueryOutcome:
    """What to rerank with, plus why it is not the normalized query."""

    #: The string to pass to ``llm.rerank`` (translated, or ``nq`` on no-op/failure).
    query: str
    #: 'en'|'ru' target when translated, else None (no-op or fail-open).
    language: str | None
    #: ``{"exception": <TypeName>}`` when fail-open fired, else None.
    fail_detail: dict[str, str] | None


class EmptyTranslation(Exception):
    """The model returned only whitespace — treated as a translation failure."""


def translation_language_for(qlang: str) -> str | None:
    """The language ``rerank_query_for`` translates a ``qlang`` question INTO, or ``None``
    (no-op). Session 111 lane ppl: the per_passage_language mode routes the passages in this
    language to the translation (``km.common.rerank_profiles.passage_query_class``)."""
    return _TARGET_LANG.get(qlang)


def rerank_query_for(llm: Any, cfg: dict, nq: str, qlang: str) -> RerankQueryOutcome:
    """Translated rerank query for a {ru, en} query; nq unchanged otherwise/on failure."""
    target = _TRANSLATE_TARGET.get(qlang)
    if target is None:
        return RerankQueryOutcome(nq, None, None)
    msgs = [
        {
            "role": "user",
            "content": (
                f"Translate the following search query into {target}. "
                "Reply with the translation ONLY — no quotes, no explanation, "
                "no alternatives.\n\n" + nq
            ),
        }
    ]
    try:
        out = llm.generate(
            msgs,
            model=generate_model(cfg),
            max_tokens=_MAX_TOKENS,
            temperature=0.0,
            extra_body={"cache": {"no-cache": True}, **thinking_kwargs(False)},
            read_timeout_s=float(cfg_value(cfg, "retrieval.rerank_translate_read_timeout_s", 10)),
        )
        translated = " ".join(str(out).strip().splitlines()).strip()
        if not translated:
            raise EmptyTranslation
    except Exception as exc:  # fail-open: NEVER raise out of the point path
        return RerankQueryOutcome(nq, None, {"exception": type(exc).__name__})
    return RerankQueryOutcome(translated, _TARGET_LANG[qlang], None)
