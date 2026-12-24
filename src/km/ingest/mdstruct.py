"""Markdown structure scanner — headings / GFM tables / code fences / figure
placeholders with EXACT char spans (Wave 3a Task 11; consumed by km.ingest.chunk).

The chunker derives canonical-offset chunk spans from these blocks, so span
exactness here is load-bearing for the provenance invariant
(canonical[char_start:char_end] == chunk.text, addendum #11).

Blocks cover the non-blank content of the text in order; blank lines belong to
no block. Block spans never include a trailing newline.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from km.ingest import fences

BlockKind = Literal["heading", "table", "fence", "figure", "graphic_dropped", "para"]

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_PIPE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
# Fences come from the ONE shared scanner (km.ingest.fences, R-122-33 / CL-1): an
# opener at ANY indentation (the mkdocs 4-space-indented fence under an admonition
# or a tab is code), a bare CommonMark closer at any indentation, a backtick info
# free of backticks (review T11-R3). `info` is the first whitespace-delimited word.
# Pinned placeholder token (wave plan "PageText artifact"): a line of exactly
# [[FIGURE pages/<sha>/<NNNN>-fNN.png]]. The grammar is shared with
# km.ingest.normalize's _FIGURE_TOKEN_RE — the two scanners must agree
# (review T11-R2): matched against the full line content, so padded lines
# are rejected, and the path may contain anything but ']' or a newline.
_FIGURE_RE = re.compile(r"^\[\[FIGURE ([^\]\n]+)\]\]$")
# A8 (OI-252): the DROP marker for a graphic the pipeline did not recover. Its own
# block kind, so the chunker can make it a non-eligible chunk (design §3 build item 1):
# the marker line is inert bracketed content, but as an ordinary paragraph it is a text
# chunk and therefore extractor INPUT — noise in the window for no claim. Recognised
# here (never in `_FIGURE_RE`) because it points at NO file on disk: treating it as a
# figure would mint a visual chunk whose image_path does not exist.
_GRAPHIC_DROPPED_RE = re.compile(r"^\[\[GRAPHIC-DROPPED ([^\]\n]+)\]\]$")

# --- plain-text ATX guard (OI-272 / session-66 F4) ---------------------------------
# A `.txt` is NOT Markdown: `# apt install ssh` in a Debian installation guide is a
# ROOT SHELL PROMPT, not an H1. Promoting it made the chunker emit one 20-token
# fragment per prompt line (it.txt 514 chunks, pt.txt 484) and handed three of them
# an off-target `de` label. In `plain_text=True` mode an ATX line is a heading only
# when BOTH hold:
#   (1) it is isolated — a blank line (or the document edge) before AND after; a
#       prompt/comment line inside a verbatim listing never is;
#   (2) it is not shell-command-shaped (below);
#   (3) it does not END IN SENTENCE PUNCTUATION (fold F2-1). The three lines that
#       survived (1)+(2) across the two guides are all capitalised comment SENTENCES
#       inside a config listing (`# Grub è il boot loader predefinito (per x86).`),
#       and each was the ONLY heading in its document — so it owned `section_path`
#       for every chunk to EOF and reached the extractor as the section title.
# Markdown mode is UNCHANGED: real `.md` and every parser-generated markdown
# (pdf/docx/html/OCR) keeps today's CommonMark-ish behaviour.
#: First token of a command line: a lowercase program name, a path, or VAR=value.
_CMD_FIRST_RE = re.compile(r"^(?:[a-z][a-z0-9._+-]*|\.{0,2}/[^\s]*|[A-Za-z_][A-Za-z0-9_]*=\S*)$")
#: A token that is unmistakably shell: a flag, a path, an assignment, a redirect.
_CMD_STRONG_RE = re.compile(r"^-|/|=|^[<>|]")
#: A token that is at least command-COMPATIBLE (no capitalised prose word, no
#: sentence punctuation).
_CMD_TOKEN_RE = re.compile(
    r"^(?:[-/~.$<>|&;][^\s]*|[a-z0-9][a-z0-9._+/@:=-]*|[A-Za-z_][A-Za-z0-9_]*=\S*)$"
)


#: Program names that are PLAIN LOWERCASE WORDS, so nothing in the token itself says
#: "command" (fold F2-2). Anything with a ``-``, ``.``, ``/`` or a digit in it
#: (``dpkg-reconfigure``, ``mkfs.ext4``, ``./configure``, ``python3``) is program-like
#: on its own and needs no list. Kept short and admin-shaped on purpose: this list is
#: only consulted by the WEAK branch of ``looks_like_shell_command`` (every token
#: merely command-COMPATIBLE, no flag/path/assignment anywhere), which without it
#: swallows any all-lowercase multi-word line — ``# see also``, ``# installing
#: debian``, ``# usage with transformers`` were all losing heading status.
_CMD_PROGRAMS = frozenset(
    """apt aptitude cat cd chmod chown chroot cp curl dd debootstrap dpkg echo editor export
    fdisk grep ip less ln ls make mkdir mount mv nano parted passwd pip python reboot rm sed
    service ssh su sudo swapon sync systemctl tar tasksel umount vi vim wget""".split()
)

#: A first token that is program-like WITHOUT being in the list: it carries a
#: separator or a version digit, which prose words do not.
_CMD_PROGRAM_SHAPE_RE = re.compile(r"[-./0-9]")


def _is_program_like(token: str) -> bool:
    """First token of the WEAK branch names a program rather than a prose word."""
    return token in _CMD_PROGRAMS or bool(_CMD_PROGRAM_SHAPE_RE.search(token))


#: Trailing punctuation a heading does not have and a sentence does. `?` and `!` are
#: NOT here on purpose — an FAQ heading legitimately ends in one.
_SENTENCE_END = ".:;,"


def ends_like_a_sentence(text: str) -> bool:
    """Heading text that is really a prose sentence (fold F2-1, plain text only).

    Measured over every `.txt`/`.md` in /srv/km/raw: 0 of the 25 real ATX headings
    ends in one of these characters, while all 3 of the it/pt survivors do.
    """
    stripped = text.rstrip()
    return bool(stripped) and stripped[-1] in _SENTENCE_END


def looks_like_shell_command(text: str) -> bool:
    """Heading text that is really a shell command line (``apt install ssh``,
    ``mount -t proc proc /proc``, ``LANG=C.UTF-8 chroot /mnt/x /bin/bash``).

    Deliberately conservative: a single word is never enough (``# sync`` stays a
    candidate heading), and a capitalised first word is never a command, so an
    Italian comment line (``# Grub è il boot loader…``) is left to rules (1)/(3).

    Two branches. STRONG: some later token is unmistakably shell (a flag, a path, an
    assignment, a redirect) — that alone settles it. WEAK: no such token, every token
    is merely command-COMPATIBLE, so the first token must ALSO be program-like
    (``_is_program_like``, fold F2-2). Without that extra condition the weak branch
    demoted every all-lowercase multi-word line; measured on both Debian guides, it
    still catches all 7 of the weak-only prompt lines per guide (``apt clean``,
    ``tasksel install standard``, ``dpkg-reconfigure tzdata``, …) while ``see also``
    and ``installing debian`` survive as headings. Residual: a line whose first word
    happens to carry a separator or digit — ``x86_64 notes``, ``/etc/fstab layout`` —
    is still read as a command."""
    tokens = text.split()
    if len(tokens) < 2 or not _CMD_FIRST_RE.match(tokens[0]):
        return False
    if any(_CMD_STRONG_RE.search(t) for t in tokens[1:]):
        return True
    return _is_program_like(tokens[0]) and all(_CMD_TOKEN_RE.match(t) for t in tokens)


@dataclass(frozen=True)
class Block:
    kind: BlockKind
    start: int  # char offset into the scanned text
    end: int  # exclusive; never includes the trailing newline
    level: int = 0  # headings only (1..6)
    info: str = ""  # heading text / fence info string / figure path


def _lines_with_offsets(text: str) -> list[tuple[int, int, str]]:
    """(start, end_excl_newline, content) per line — the shared scanner's split."""
    return fences.split_lines(text)


def scan_markdown(text: str, *, plain_text: bool = False) -> list[Block]:
    """Segment GFM markdown into structural blocks with exact char spans.

    ``plain_text=True`` scans VERBATIM plain text (a ``.txt``): ATX lines are
    promoted to headings only when isolated by blank lines, not shell-command shaped
    and not sentence-punctuated (see the plain-text ATX guard above). Everything
    else — spans, fences, tables, figures, paragraphs — is identical in both modes.
    """
    lines = _lines_with_offsets(text)
    fence_at = {f.start: f for f in fences.scan_fences(text)}
    blocks: list[Block] = []
    para_start: int | None = None
    para_end = 0

    def flush_para() -> None:
        nonlocal para_start
        if para_start is not None:
            blocks.append(Block(kind="para", start=para_start, end=para_end))
            para_start = None

    i = 0
    n = len(lines)
    while i < n:
        start, end, content = lines[i]
        stripped = content.strip()

        if not stripped:
            flush_para()
            i += 1
            continue

        fence = fence_at.get(start)
        if fence is not None:
            flush_para()
            blocks.append(Block(kind="fence", start=fence.start, end=fence.end, info=fence.lang))
            while i < n and lines[i][0] <= fence.end:
                i += 1
            continue

        heading_m = _HEADING_RE.match(content)
        if heading_m and plain_text:
            isolated = (i == 0 or not lines[i - 1][2].strip()) and (
                i == n - 1 or not lines[i + 1][2].strip()
            )
            candidate = heading_m.group(2)
            if (
                not isolated
                or looks_like_shell_command(candidate)
                or ends_like_a_sentence(candidate)
            ):
                heading_m = None
        if heading_m:
            flush_para()
            blocks.append(
                Block(
                    kind="heading",
                    start=start,
                    end=end,
                    level=len(heading_m.group(1)),
                    info=heading_m.group(2),
                )
            )
            i += 1
            continue

        # Matched against the RAW line content: a padded/indented token line is
        # NOT a figure (the pinned grammar is "a line of exactly [[FIGURE …]]",
        # and normalize's MULTILINE scan rejects it too — review T11-R2).
        figure_m = _FIGURE_RE.match(content)
        if figure_m:
            flush_para()
            blocks.append(Block(kind="figure", start=start, end=end, info=figure_m.group(1)))
            i += 1
            continue

        dropped_m = _GRAPHIC_DROPPED_RE.match(content)
        if dropped_m:
            flush_para()
            blocks.append(
                Block(kind="graphic_dropped", start=start, end=end, info=dropped_m.group(1))
            )
            i += 1
            continue

        if _PIPE_ROW_RE.match(content):
            j = i
            while j < n and _PIPE_ROW_RE.match(lines[j][2]):
                j += 1
            if j - i >= 2:  # a single pipe line is not a GFM table
                flush_para()
                blocks.append(Block(kind="table", start=start, end=lines[j - 1][1]))
                i = j
                continue

        if para_start is None:
            para_start = start
        para_end = end
        i += 1

    flush_para()
    return blocks
