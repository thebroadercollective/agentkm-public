"""The conversation title (owner ruling R-141-26; API-CONTRACT 1.5 §9; DARK behind ``[conversation].enabled``).

A new conversation is first titled by its first question (``store.default_title``, DESIGN §5.1). The owner asked for a
short title naming the SUBJECT instead ("The Poisoning of Sergei and Yulia Skripal", never "Tell me about …"), written
by ONE short generation call "submitted in parallel with the primary LLM request": the API starts it beside turn 0
(``km.api.ask._conversation_ask``), so it adds no wait to the answer.

- :func:`generate_title`: one ``generate_verbose`` call on the phase-resolved generation alias (the interpreter's
  alias), thinking OFF, temperature 0, prompt role ``conv_title``. Every client exception PROPAGATES; the caller
  logs it and keeps the default. A reply that is not a usable one-line title gives None.
- :func:`apply_title`: writes it ONLY while the stored title is still the default it was created with, so a manual
  rename (PATCH /conversations/{id}) always wins, whichever lands first.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.common.config import generate_model
from km.common.llm import thinking_kwargs

__all__ = [
    "MAX_TITLE_CHARS",
    "ROLE",
    "apply_title",
    "clean_title",
    "generate_title",
    "render_messages",
]

#: The prompt role (``km.common.prompts.ROLE_DIRS``; file ``prompts/conversation/title-v1.md``).
ROLE = "conv_title"

#: A title longer than this is not a title (the column allows 200; the prompt asks for 3-8 words).
MAX_TITLE_CHARS = 120

#: Output cap: 3-8 words in any of the first-class languages fits easily; a longer reply is cut and refused.
_MAX_TOKENS = 48

_WS = re.compile(r"\s+")
_LABEL = re.compile(r"^(title|заголовок|标题|título)\s*[:：]\s*", re.IGNORECASE)
_QUOTES = "\"'`«»“”„‘’「」『』"


def render_messages(prompt: str, *, question: str, language: str) -> list[dict[str, str]]:
    """The system prompt and one user message carrying the question and its language, in tags."""
    q = question.replace("</question>", "")
    return [
        {"role": "system", "content": prompt},
        {
            "role": "user",
            "content": f"<question>{q}</question>\n<language>{language}</language>",
        },
    ]


def clean_title(raw: str | None) -> str | None:
    """The reply as a stored title: first non-empty line, a ``Title:`` label, wrapping quotes and a trailing full stop
    removed, whitespace collapsed; None when nothing usable (empty, or longer than :data:`MAX_TITLE_CHARS`)."""
    if not raw:
        return None
    line = next((ln for ln in raw.splitlines() if ln.strip()), "")
    t = _WS.sub(" ", _LABEL.sub("", line.strip())).strip()
    while len(t) >= 2 and t[0] in _QUOTES and t[-1] in _QUOTES:
        t = t[1:-1].strip()
    t = t.rstrip(".。").strip()
    if not t or len(t) > MAX_TITLE_CHARS:
        return None
    return t


def generate_title(llm: Any, cfg: Any, *, question: str, language: str) -> str | None:
    """ONE title call (see the module docstring). Client exceptions propagate."""
    from km.common.prompts import resolve_prompt

    alias = generate_model(cfg)
    rp = resolve_prompt(cfg, ROLE, alias)
    messages = render_messages(rp.text, question=question, language=language)
    out, _finish, _stop = llm.generate_verbose(
        messages,
        model=alias,
        max_tokens=_MAX_TOKENS,
        temperature=0.0,
        # the gateway cache is busted as on the interpreter (OI-57: a serving change must never replay a stale reply)
        extra_body={"cache": {"no-cache": True}, **thinking_kwargs(False)},
    )
    return clean_title(out)


def apply_title(engine: Any, conversation_id: UUID, *, expected: str, title: str) -> bool:
    """Write ``title`` iff the stored title is still ``expected`` (the default it was created with); True when written.
    A manual rename in between wins (nothing is written)."""
    with engine.begin() as conn:
        n = conn.execute(
            text(
                "UPDATE km.conversations SET title = :t"
                " WHERE conversation_id = :c AND title = :e AND title <> :t"
            ),
            {"t": title, "c": conversation_id, "e": expected},
        ).rowcount
    return n == 1
