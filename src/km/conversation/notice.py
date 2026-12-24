"""Turn notices (owner ruling R-141-21; API-CONTRACT 1.4 §8; DARK behind ``[conversation].enabled``).

A notice is advice the turn gives beside its answer, never instead of it. The one kind today is ``topic_switch``: the
interpreter read the follow-up as a subject UNRELATED to the conversation so far (``Interpretation.topic_switch``),
and the full reading measured that carried history costs such answers accuracy against a single-shot ask
(conv-ask/full/READOUT-REVIEW-r1.txt, A8). The owner's words: "when this is detected tell the user to start a new
chat and [that] continuing will result in decreased accuracy".

The message is plain text in the turn's answer language (the server-side pattern of ``EMPTY_SELECTION_ANSWER`` and the
coverage templates: the SPA has no i18n layer). A language without its own text gets English, and ``language`` names
the text actually sent. The payload carries no corpus text.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

__all__ = [
    "DOC_SHARE_THRESHOLD",
    "NOTICE_TOPIC_SWITCH",
    "TOPIC_SWITCH_MESSAGES",
    "doc_key",
    "fresh_doc_share",
    "topic_switch_signal",
    "topic_switch_notice",
]

#: The notice ``kind`` (API-CONTRACT 1.4 §8).
NOTICE_TOPIC_SWITCH = "topic_switch"

#: The ``topic_switch`` message per answer language (en / ru / zh / es / fa; anything else gets ``en``).
TOPIC_SWITCH_MESSAGES: dict[str, str] = {
    "en": (
        "This looks like a new topic. Start a new chat for the best accuracy — continuing here will reduce "
        "answer accuracy."
    ),
    "ru": (
        "Похоже, это новая тема. Начните новый чат для наибольшей точности — продолжение здесь снизит "
        "точность ответов."
    ),
    "zh": "这似乎是一个新话题。请开始新的对话以获得最佳准确性——在此继续将会降低回答的准确性。",
    "es": (
        "Parece un tema nuevo. Inicie un chat nuevo para obtener la mejor precisión: continuar aquí reducirá "
        "la precisión de las respuestas."
    ),
    # Farsi (session 142 lane fa-ui, OI-860). Persian ی/ک; U+200C is the half-space; the Persian semicolon stands
    # where the other languages use a dash. "کاهش خواهد داد" is the definite future: continuing WILL reduce accuracy,
    # never "may" (R-141-21). NEEDS NATIVE CHECK (fa): model-reviewed only (R-142-23).
    "fa": (
        "به نظر می\u200cرسد این موضوع جدیدی است. برای بیشترین دقت، گفت\u200cوگوی جدیدی آغاز کنید؛ "
        "ادامه دادن در همین گفت\u200cوگو دقت پاسخ\u200cها را کاهش خواهد داد."
    ),
}


def topic_switch_notice(language: str | None) -> dict[str, Any]:
    """The ``notice`` payload for a topic switch in ``language`` (the turn's resolved answer language)."""
    lang = language if language in TOPIC_SWITCH_MESSAGES else "en"
    return {"kind": NOTICE_TOPIC_SWITCH, "message": TOPIC_SWITCH_MESSAGES[lang], "language": lang}


# ------------------------------------------------------------------------------------- the document signal (§R1)
#: Lane TOPICSW §R1: a new-aspect turn whose FRESH sources come almost entirely from documents the conversation has
#: not numbered before reads as a topic switch even when the interpreter did not flag it (real users rarely write
#: "Different question:"). The share counts DISTINCT document keys: fewer than one fresh DOCUMENT in five already
#: seen. With one shared document that needs at least 6 distinct fresh documents (1/6 < 0.2, 1/5 is not), so it
#: differs from "no shared document" only on turns with >= 6 distinct fresh documents. Chosen by the lane author
#: before reading the counts (the author's statement; there is no record of the order).
DOC_SHARE_THRESHOLD = 0.2

DocKey = tuple[str, str]


def doc_key(kind: str, ref_id: Any, title: str | None) -> DocKey:
    """The DOCUMENT a source belongs to: a page is its own unit (``("page", page_id)``); a chunk or a claim row is its
    document, keyed by the document title its cite carries (no doc_id travels on a chunk cite). Two documents with one
    title merge, which can only raise the overlap — fewer notices, never more."""
    if kind == "page":
        return ("page", str(ref_id))
    return ("title", (title or "").strip() or f"ref:{ref_id}")


def fresh_doc_share(fresh: Iterable[DocKey], earlier: Iterable[DocKey]) -> float | None:
    """Share of this turn's DISTINCT fresh document keys already numbered earlier in the conversation (offered to a
    composer, delivered or not); None without fresh."""
    f = set(fresh)
    if not f:
        return None
    return len(f & set(earlier)) / len(f)


def topic_switch_signal(
    *, interpreter: bool, kind: str, correction: bool, share: float | None
) -> dict[str, Any]:
    """The deciding rule (§R1 variant (b) + the interpreter flag): ``effective`` = the interpreter's ``topic_switch``
    OR (a non-correction ``new_aspect`` whose fresh-document share is below :data:`DOC_SHARE_THRESHOLD`)."""
    doc_rule = (
        kind == "new_aspect"
        and not correction
        and share is not None
        and share < DOC_SHARE_THRESHOLD
    )
    return {
        "interpreter": bool(interpreter),
        "doc_share": None if share is None else round(share, 4),
        "doc_rule": doc_rule,
        "threshold": DOC_SHARE_THRESHOLD,
        "effective": bool(interpreter) or doc_rule,
    }
