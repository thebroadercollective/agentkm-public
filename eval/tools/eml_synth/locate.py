"""The segment locator (DESIGN Rev 6 section 5.3) and the F4/F5 helpers built on it. No km code.

Ported from the design's probes/rev3/locate.py (normalize, covered), probes/rev4/locate4.py (gaps, kept_set,
logical_lines) and probes/rev5/locate5.py (ambiguity over the WHOLE text, the "cell" separator, the F5 mode).

N(s): on each line remove a leading quote prefix ^(?:>[ ]?)+ and drop every whitespace character, keeping a map from
each kept character to its index in s. Segments are searched in order, each from the end of the previous match. A
located segment is "ambiguous" when its normalized text occurs in the whole normalized system text more often than in
the gold's segments (overlapping occurrences counted).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

_QP = re.compile(r"^(?:>[ ]?)+")

Spans = Sequence[tuple[int, int]] | Sequence[list[int]]


def normalize(s: str) -> tuple[str, list[int]]:
    out: list[str] = []
    idx: list[int] = []
    pos = 0
    for line in s.split("\n"):
        m = _QP.match(line)
        start = m.end() if m else 0
        for j in range(start, len(line)):
            ch = line[j]
            if not ch.isspace():
                out.append(ch)
                idx.append(pos + j)
        pos += len(line) + 1
    return "".join(out), idx


def count_overlapping(hay: str, needle: str) -> int:
    n, j = 0, 0
    while True:
        j = hay.find(needle, j)
        if j < 0:
            return n
        n += 1
        j += 1


def locate_amb(segments: Sequence[str], system_text: str) -> list[dict[str, Any]]:
    norm, idx = normalize(system_text)
    nts = [normalize(t)[0] for t in segments]
    cur = 0
    res: list[dict[str, Any]] = []
    for nt in nts:
        if not nt:
            res.append({"status": "empty"})
            continue
        k = norm.find(nt, cur)
        if k < 0:
            res.append({"status": "missing"})
            continue
        pos = [idx[i] for i in range(k, k + len(nt))]
        res.append(
            {
                "status": "located",
                "nk": k,
                "nlen": len(nt),
                "positions": pos,
                "sys_start": pos[0],
                "sys_end": pos[-1] + 1,
            }
        )
        cur = k + len(nt)
    for i, r in enumerate(res):
        if r["status"] != "located":
            continue
        in_sys = count_overlapping(norm, nts[i])
        in_gold = sum(count_overlapping(g, nts[i]) for g in nts if g)
        if in_sys > in_gold:
            r["status"] = "ambiguous"
            r["occurrences"] = {"system": in_sys, "gold": in_gold}
    return res


def gaps(seg: str) -> list[int]:
    """Indices j into the normalized segment where whitespace separated kept char j-1 from kept char j."""
    out: list[int] = []
    prev_ws, n = False, 0
    for line_i, line in enumerate(seg.split("\n")):
        m = _QP.match(line)
        start = m.end() if m else 0
        if line_i > 0:
            prev_ws = True
        for ch in line[start:]:
            if ch.isspace():
                prev_ws = True
                continue
            if prev_ws and n > 0:
                out.append(n)
            prev_ws = False
            n += 1
    return out


def boundaries(
    segments: Sequence[str], seps: Sequence[str], system_text: str, loc: list[dict[str, Any]]
) -> dict[str, Any]:
    fails: list[dict[str, Any]] = []
    break_without_newline = 0
    for i, (seg, r) in enumerate(zip(segments, loc, strict=False)):
        if r["status"] not in ("located", "ambiguous"):
            continue
        pos = r["positions"]
        for j in gaps(seg):
            if not any(c.isspace() for c in system_text[pos[j - 1] + 1 : pos[j]]):
                fails.append({"kind": "word", "segment": i})
        if i + 1 < len(segments) and i < len(seps) and seps[i] in ("break", "space", "cell"):
            nxt = loc[i + 1]
            if nxt["status"] in ("located", "ambiguous"):
                between = system_text[r["sys_end"] : nxt["sys_start"]]
                if not any(c.isspace() for c in between):
                    fails.append({"kind": seps[i], "after_segment": i})
                elif seps[i] == "break" and "\n" not in between:
                    break_without_newline += 1
    return {"fails": fails, "break_rendered_without_newline": break_without_newline}


def f4_html(
    segments: Sequence[str],
    seps: Sequence[str],
    system_text: str,
    must_not_ruled: Sequence[str] = (),
    hidden_unruled: Sequence[str] = (),
) -> dict[str, Any]:
    loc = locate_amb(segments, system_text)
    missing = [i for i, r in enumerate(loc) if r["status"] == "missing"]
    ambiguous = [i for i, r in enumerate(loc) if r["status"] == "ambiguous"]
    b = boundaries(segments, seps, system_text, loc)
    sysn = normalize(system_text)[0]
    ruled_hits = [t for t in must_not_ruled if normalize(t)[0] and normalize(t)[0] in sysn]
    unruled_present = [t for t in hidden_unruled if normalize(t)[0] and normalize(t)[0] in sysn]
    verdict = "PASS" if not missing and not b["fails"] and not ruled_hits else "FAIL"
    return {
        "verdict": verdict,
        "missing": missing,
        "ambiguous": ambiguous,
        "boundary_fails": b["fails"],
        "break_rendered_without_newline": b["break_rendered_without_newline"],
        "ruled_forbidden_hits": len(ruled_hits),
        "hidden_unruled_present": len(unruled_present),
    }


def covered(positions: Sequence[int], spans: Spans) -> str:
    inside = [any(s <= p < e for s, e in spans) for p in positions]
    if all(inside):
        return "covered"
    if not any(inside):
        return "uncovered"
    return "split"


def kept_set(text: str, spans: Spans) -> set[int]:
    _, idx = normalize(text)
    return {p for p in idx if any(s <= p < e for s, e in spans)}


def logical_lines(text: str) -> list[tuple[int, str]]:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    out: list[tuple[int, str]] = []
    for line in lines:
        m = _QP.match(line)
        if m:
            out.append((m.group(0).count(">"), line[m.end() :]))
        else:
            out.append((0, line))
    return out


def f5_mode(content_type: str, canonical_text: str, body_text: str | None) -> str:
    """W-4: EXACT only when the body is text/plain and the canonical text is string-equal to the intended text."""
    if content_type == "text/plain" and body_text is not None and canonical_text == body_text:
        return "exact"
    return "segment"
