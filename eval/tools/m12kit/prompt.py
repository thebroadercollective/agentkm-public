"""M12 KIT reader text (B1; CONTRACT-S3A sections 3, 4.3; CARD-XPROMPT 7.1 LABEL / MAP; PREREG-xc2-r4 R7 (i)).

THE RUBRIC FILE local-only/frozen/rubric-m12.txt, written ONCE: the ROWS rubric (rubric-gq3-rows-r0.txt, pinned,
unedited) with its "THE INPUT" and "OUTPUT" paragraphs REPLACED by the addendum's text between its BEGIN / END marker
lines (m12-addendum-r0.txt, pinned), whose one placeholder line is replaced by lines 31-68 of
prompts/extractor/unit-xp1.md byte for byte (``pins.unit_xp1_lines``; sha256 ``pins.UNIT_XP1_LINES_SHA256``). No other
byte of either file changes.

THE PROMPT FILE (LANE.05: the dispatch names this file's path): the GQ3 kit's stage.prompt_text form; it names
exactly the rubric file, the input shard file and the output file, and asks for counts only (units read, items
labelled). The same words for every wave (canary, main, third, re-issue): only the shard's opaque file name, the
counts and the paths differ; it shows no wave and no read slot (OD-8, CONTRACT-S3A 9 A-12: the shard id stays in the
manifest). It holds no unit id, no item id and no text.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from m12kit import pins
from m12kit.common import Refused, local_only, sha_file, sha_text, write_once

RUBRIC_FILE = "rubric-m12.txt"
#: the reader type the dispatches use (B4's agents/m12-rows-labeller-opus.md)
AGENT = "m12-rows-labeller-opus"
#: the ROWS rubric's two replaced paragraphs: "THE INPUT" (its heading line) through the end of the "OUTPUT:" paragraph
INPUT_HEAD = "THE INPUT"
OUTPUT_HEAD = "OUTPUT:"
#: the addendum's marker lines and its one placeholder line
BEGIN = "----- BEGIN M12 ADDENDUM TEXT -----"
END = "----- END M12 ADDENDUM TEXT -----"
PLACEHOLDER = "<<lines 31-68 of prompts/extractor/unit-xp1.md, byte for byte>>"
DEFINITION_LINES = 38


def _index(lines: list[str], pred: Any, what: str) -> int:
    hits = [i for i, ln in enumerate(lines) if pred(ln.rstrip("\n"))]
    if len(hits) != 1:
        raise Refused(f"rubric assembly: {what} found {len(hits)} times, not once")
    return hits[0]


def addendum_body(addendum: str) -> list[str]:
    """The addendum's lines strictly between its BEGIN and END marker lines, each with its newline."""
    lines = addendum.splitlines(keepends=True)
    b = _index(lines, lambda s: s == BEGIN, "the addendum's BEGIN marker")
    e = _index(lines, lambda s: s == END, "the addendum's END marker")
    if e <= b + 1:
        raise Refused("rubric assembly: the addendum's text between its markers is empty")
    return lines[b + 1 : e]


def replaced_span(rubric: str) -> tuple[int, int]:
    """[start, end) line indices of the rubric's THE INPUT and OUTPUT paragraphs: from the "THE INPUT" line to the
    end of the paragraph that starts "OUTPUT:" (its next blank line, or the end of the file)."""
    lines = rubric.splitlines(keepends=True)
    a = _index(lines, lambda s: s == INPUT_HEAD, f"the rubric's {INPUT_HEAD!r} line")
    o = _index(
        lines, lambda s: s.startswith(OUTPUT_HEAD), f"the rubric's {OUTPUT_HEAD!r} paragraph"
    )
    if o <= a:
        raise Refused("rubric assembly: the rubric's OUTPUT paragraph is not after THE INPUT")
    end = next((i for i in range(o + 1, len(lines)) if not lines[i].strip()), len(lines))
    return a, end


def assemble(rubric: str, addendum: str, definitions: str) -> str:
    """The pure assembly: rubric lines before THE INPUT + the addendum body with its placeholder line replaced by
    ``definitions`` (verbatim) + the rubric lines after the OUTPUT paragraph (verbatim)."""
    if not rubric.endswith("\n") or not definitions.endswith("\n"):
        raise Refused("rubric assembly: the rubric and the definitions end with a newline")
    lines = rubric.splitlines(keepends=True)
    a, end = replaced_span(rubric)
    body = addendum_body(addendum)
    p = _index(body, lambda s: s == PLACEHOLDER, "the addendum's placeholder line")
    if not body[p].endswith("\n"):
        raise Refused("rubric assembly: the placeholder line has no newline")
    return "".join([*lines[:a], *body[:p], definitions, *body[p + 1 :], *lines[end:]])


def rubric_path(lo: Path) -> Path:
    return Path(lo) / "frozen" / RUBRIC_FILE


def assemble_rubric(lo: Path) -> Path:
    """Write local-only/frozen/rubric-m12.txt ONCE from the pinned rubric, addendum and unit-xp1 lines (each read
    through ``pins``, sha256 checked first); returns its path. Refuses an existing file and definitions whose sha256
    is not ``pins.UNIT_XP1_LINES_SHA256`` or that are not 38 lines."""
    lo = Path(lo)
    if lo.name != "local-only":
        raise Refused("the rubric goes under a run root's local-only/ only (LANE.09)")
    p = rubric_path(local_only(lo.parent))
    if p.exists():
        raise Refused(f"frozen/{RUBRIC_FILE} exists: written once")
    defs = pins.unit_xp1_lines()
    if sha_text(defs) != pins.UNIT_XP1_LINES_SHA256 or len(defs.splitlines()) != DEFINITION_LINES:
        raise Refused("rubric assembly: unit-xp1 lines 31-68 are not the pinned 38 lines")
    text = assemble(pins.text("rubric_rows"), pins.text("addendum"), defs)
    write_once(p, text)
    return p


def prompt_text(manifest: Mapping[str, Any], rubric: Path) -> str:
    """The reader's whole task for one shard (the GQ3 kit's stage.prompt_text form): the rubric file with its
    sha256, the input shard file and the output file, the counts to write and to hand back. ``manifest`` is a shard
    manifest of section 4.2 (its uids, plant_uids, items, input_path, output_path); the shard is named by its input
    file's opaque name, never by its shard id (OD-8)."""
    units = len(manifest["uids"]) + len(manifest["plant_uids"])
    items = int(manifest["items"])
    name = Path(str(manifest["input_path"])).stem
    rubric = Path(rubric)
    return (
        f"Kind and type labels, shard {name} ({units} units, {items} items). Agent type {AGENT}.\n"
        "Every path below is absolute. This file is your whole task; the rubric file it names is your whole "
        "instrument.\n\n"
        f"RUBRIC FILE: {rubric} sha256 {sha_file(rubric)}\n"
        f"INPUT FILE (Read it, all of it, in parts if it is long): {manifest['input_path']}\n"
        f"OUTPUT FILE (Write exactly this path, {items} lines): {manifest['output_path']}\n\n"
        "1. Read the RUBRIC file and follow it exactly.\n"
        f"2. Read the INPUT file, your ONE input: {units} units, one JSON object a line, each with a uid, the "
        "language, the section path, the passage and its items (each item a sid and a text).\n"
        f"3. Write the OUTPUT file once, with the Write tool: exactly {items} lines, one JSON object per ITEM, in any "
        "order, as the rubric's OUTPUT section says, and nothing else.\n"
        "4. Read no other path and write no other file. Never search, list a directory or run a command.\n"
        "5. Hand back COUNTS ONLY: units read and items labelled. Never a unit id, an item id, a label, a quote or "
        "any text from the input.\n"
    )
