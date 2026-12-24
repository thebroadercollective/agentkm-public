"""The answer-language choice (session 138 lane L-B, B4 / OI-780; plan PLAN-UI-r1 §6 B4 + r2 fold M-4; D-IMPL-394).

The user may pick the language the answer is WRITTEN in; retrieval stays cross-lingual (the choice never changes
which evidence is searched). ONE target — :func:`resolve_answer_language_target` — feeds every consumer that used to
key on the detected query language: the composer's language instruction (both composers, draft and regeneration),
the empty-selection template, the machine-written coverage line and the delivered-language reading
(``post_check.answer_language`` gains ``target`` / ``differs_from_target`` when a language was chosen). ``auto`` (or
no choice) resolves to the query language, so every one of those calls is byte-identical to the pre-B4 path (pinned
by tests/unit/retrieval/test_answer_language.py). The tier-3 map pass keeps the query language: its notes are
composer input, never shown.

The supported set is DERIVED in code — the intersection of the three language tables a chosen language must be in
(composer ``_LANGUAGE_INSTRUCTION``, ``COVERAGE_TEMPLATES``, ``EMPTY_SELECTION_ANSWER``) — never a literal list, so a
language added to all three joins GET /ask/languages and the OI-788 placeholder set by itself.
"""

from __future__ import annotations

__all__ = [
    "AUTO",
    "LANGUAGE_NAMES",
    "AnswerLanguageError",
    "supported_answer_languages",
    "resolve_answer_language_target",
    "answer_languages_payload",
]

AUTO = "auto"

#: Display names (English, endonym) for the codes the tables carry. A supported code missing here falls back to the
#: code itself (pinned: every supported code has a name).
LANGUAGE_NAMES: dict[str, tuple[str, str]] = {
    "en": ("English", "English"),
    "ru": ("Russian", "Русский"),
    "zh": ("Chinese", "中文"),
    "de": ("German", "Deutsch"),
    "es": ("Spanish", "Español"),
    # Farsi FA-1d.3 (session 141b): the endonym. NEEDS NATIVE CHECK (fa).
    "fa": ("Persian", "فارسی"),
}


class AnswerLanguageError(ValueError):
    """A requested answer language outside ``auto`` + the supported set."""


def supported_answer_languages() -> tuple[str, ...]:
    """The codes a user may choose, in the composer table's order."""
    from km.retrieval.ask import EMPTY_SELECTION_ANSWER  # lazy: ask imports this module
    from km.retrieval.composer import _LANGUAGE_INSTRUCTION
    from km.retrieval.coverage import COVERAGE_TEMPLATES

    return tuple(
        code
        for code in _LANGUAGE_INSTRUCTION
        if code in COVERAGE_TEMPLATES and code in EMPTY_SELECTION_ANSWER
    )


def resolve_answer_language_target(requested: str | None, query_language: str) -> str:
    """The language the answer is written in: the query language for ``None`` / ``auto``, else the requested code
    (which must be supported — :class:`AnswerLanguageError` otherwise)."""
    if requested is None or requested == AUTO:
        return query_language
    if requested not in supported_answer_languages():
        raise AnswerLanguageError(
            f"answer_language {requested!r} is not supported; choose 'auto' or one of "
            f"{list(supported_answer_languages())}"
        )
    return requested


def _direction(code: str) -> str:
    """The registry's writing direction (``LanguageSpec.direction``); ``ltr`` for a code the registry does not know."""
    from km.common.lang import KNOWN

    row = KNOWN.get(code)
    return row.direction if row is not None else "ltr"


def answer_languages_payload(*, conversations: bool | None = None) -> dict:
    """GET /ask/languages. Each entry is ``{code, name, native, direction}`` — ``direction`` (Farsi FA-1d.3, DESIGN
    §2.10 item 1, the contract agreed with lane L-UI) is the registry's own ``LanguageSpec.direction``, so the SPA
    keeps no RTL list of its own. ``conversations`` (session 141, API-CONTRACT v1.3 §7): the route passes ``True`` when
    ``[conversation].enabled`` and ``None`` when it is off; ``None`` leaves the key out, so the lever-off payload is the
    pre-lane one byte for byte (the SPA reads an absent key as off)."""
    out: dict = {
        "default": AUTO,
        "languages": [
            {
                "code": code,
                "name": LANGUAGE_NAMES.get(code, (code, code))[0],
                "native": LANGUAGE_NAMES.get(code, (code, code))[1],
                "direction": _direction(code),
            }
            for code in supported_answer_languages()
        ],
    }
    if conversations is not None:
        out["conversations"] = bool(conversations)
    return out
