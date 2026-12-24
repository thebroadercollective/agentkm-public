"""The DUAL templates (construct (1)): two rubric files, the same 0-3 scale, swapped wording / scale order / item order.

Each file has a ``## SYSTEM`` and a ``## USER`` section; the user section holds the ``{question}`` and ``{passage}``
placeholders in that template's order. The template sha is the sha256 of the FILE's bytes, so the wording, the scale
order and the item order are all part of the instrument's identity (a changed file is a new instrument and never
reuses a stored judgement).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from ctxrel.view import ChunkView

RUBRIC_DIR = Path(__file__).resolve().parent / "rubrics"
TEMPLATE_FILES: dict[str, str] = {"A": "ctxrel_a_v1.md", "B": "ctxrel_b_v1.md"}

_SECTION = re.compile(r"^## (SYSTEM|USER)[ \t]*$", re.MULTILINE)
_SLOT = re.compile(r"\{(question|passage)\}")


@dataclass(frozen=True)
class Template:
    template_id: str
    path: str
    sha: str
    system: str
    user: str


def _load(template_id: str, path: Path) -> Template:
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    marks = list(_SECTION.finditer(text))
    if [m.group(1) for m in marks] != ["SYSTEM", "USER"]:
        raise ValueError(f"{path.name}: want exactly one '## SYSTEM' then one '## USER' section")
    system = text[marks[0].end() : marks[1].start()].strip()
    user = text[marks[1].end() :].strip()
    if sorted(_SLOT.findall(user)) != ["passage", "question"]:
        raise ValueError(
            f"{path.name}: the USER section needs {{question}} and {{passage}} once each"
        )
    if _SLOT.search(system):
        raise ValueError(f"{path.name}: the SYSTEM section carries a placeholder")
    return Template(template_id, str(path), hashlib.sha256(raw).hexdigest(), system, user)


@cache
def load_templates() -> tuple[Template, Template]:
    """(A, B). Refuses two byte-identical files (that would be one template judged twice, not a dual template)."""
    a = _load("A", RUBRIC_DIR / TEMPLATE_FILES["A"])
    b = _load("B", RUBRIC_DIR / TEMPLATE_FILES["B"])
    if a.sha == b.sha:
        raise ValueError("templates A and B are the same file")
    return a, b


def render(template: Template, view: ChunkView) -> list[dict[str, str]]:
    """The chat messages of one judgement. Single-pass substitution: a passage that contains ``{question}`` is text,
    never a second placeholder."""
    slots = {"question": view.question, "passage": view.passage}
    user = _SLOT.sub(lambda m: slots[m.group(1)], template.user)
    return [{"role": "system", "content": template.system}, {"role": "user", "content": user}]
