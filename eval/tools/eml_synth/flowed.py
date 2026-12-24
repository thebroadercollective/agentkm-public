"""RFC 3676 (format=flowed) reference writer and reader (DESIGN Rev 6 sections 2.4 and 3.2; gate SC-FLOW).

Ported from the design's probes/rev3/flowed.py (reader, render_intended) and probes/rev4/flowed4.py (writer). No km
code. A logical body is a list of (depth, content) lines; content never ends in whitespace (3.3). The INTENDED
canonical text renders each logical line as (">" * depth + " " if depth else "") + content, joined by LF, final LF.

Writer: the wrap width is counted in display columns (East Asian Wide/Fullwidth count 2); DelSp=no cuts only after a
space and REFUSES text with no space to cut at; DelSp=yes cuts at a word boundary when one lies in the second half of
the line, otherwise by character, and appends the one deletable space; atomic tokens (sentinels, addresses) are never
cut. Reader: depth = count of leading ">"; one stuffing space removed; "-- " is a hard line; a line ending in a space
is flowed (DelSp=yes: that one space is deleted) and joins the next line of the SAME depth.
"""

from __future__ import annotations

import re
import unicodedata

Lines = list[tuple[int, str]]

ATOMIC = re.compile(r"[A-Z]{1,6}-[0-9A-Z-]{2,}|<[^>\s]+@[^>\s]+>|[\w.+-]+@[\w.-]+")


class FlowedRefused(ValueError):
    """The generator refuses a flowed row it cannot write by the rule (3.3)."""


def cols(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)


def render_intended(lines: Lines) -> str:
    return "".join((">" * d + " " if d else "") + c + "\n" for d, c in lines)


def _cut_index(text: str, room: int, delsp: bool) -> int:
    w, i = 0, 0
    while i < len(text) and w + cols(text[i]) <= room:
        w += cols(text[i])
        i += 1
    if i >= len(text):
        return len(text)
    k = text.rfind(" ", 0, i)
    if not delsp:
        if k <= 0:
            return -1
        i = k + 1
    elif k > 0 and cols(text[: k + 1]) >= room // 2:
        i = k + 1
    for m in ATOMIC.finditer(text):
        if m.start() < i < m.end():
            i = m.start() if m.start() > 0 else m.end()
    return i


def write_flowed(lines: Lines, width: int = 72, delsp: bool = False) -> str:
    wire: list[str] = []
    for d, c in lines:
        if c in ("-- ", "--"):
            wire.append((">" * d + " " if d else "") + "-- ")
            continue
        if c == "":
            wire.append(">" * d)
            continue
        if c != c.rstrip():
            raise FlowedRefused("a logical line ends in whitespace (3.3)")
        prefix = ">" * d + " " if d else ""
        stuff = " " if (not d and (c.startswith((" ", ">")) or c.startswith("From "))) else ""
        room = max(8, width - cols(prefix) - len(stuff) - (1 if delsp else 0))
        text, first = c, True
        while True:
            i = _cut_index(text, room, delsp)
            if i == -1:
                raise FlowedRefused("DelSp=no flowed row with no space to soft-break at")
            if i >= len(text):
                wire.append(prefix + (stuff if first else "") + text)
                break
            chunk = text[:i] + (" " if delsp else "")
            wire.append(prefix + (stuff if first else "") + chunk)
            text, first = text[i:], False
    return "\n".join(wire) + "\n"


def read_flowed(wire: str, delsp: bool = False) -> Lines:
    out: Lines = []
    buf: str | None = None
    bufd = 0
    raw_lines = wire.split("\n")[:-1] if wire.endswith("\n") else wire.split("\n")
    for raw in raw_lines:
        d = len(raw) - len(raw.lstrip(">"))
        line = raw[d:]
        if line.startswith(" "):
            line = line[1:]
        sig = line == "-- "
        is_flowed = line.endswith(" ") and not sig
        if is_flowed and delsp:
            line = line[:-1]
        if buf is not None and bufd == d and not sig:
            buf += line
        else:
            if buf is not None:
                out.append((bufd, buf))
            buf, bufd = line, d
        if not is_flowed:
            out.append((bufd, buf))
            buf = None
    if buf is not None:
        out.append((bufd, buf))
    return out


def soft_breaks(wire: str) -> int:
    """Wire lines that end in a space and are not the signature separator (the self-check floor is 2)."""
    n = 0
    for raw in wire.split("\n"):
        body = raw.lstrip(">")
        if body.startswith(" "):
            body = body[1:]
        if raw.endswith(" ") and body != "-- ":
            n += 1
    return n
