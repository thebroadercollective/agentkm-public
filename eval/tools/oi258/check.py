"""Non-model checks on the authored reference (PREREG-oi258 §3). These are the MECHANISMS that make the reference's
characters exact (R-A) and keep it independent of the OCR output (R-B) — never a prompt.

R-A output contract (an agent's segmentation of an exact transcript, line ids only — NO free text):
    {"page_id": str, "entries": [{"entry_id": int, "kind": "reference"|"toc"|"nav"|"list", "line_ids": [int, ...]}],
     "prose_line_ids": [int, ...]}
R-B output contract (blind transcription from the raster; the packet id is OPAQUE):
    {"packet_id": str, "entries": [{"entry_id": int, "kind": ..., "text": str}], "prose": [str, ...]}
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence

KINDS = ("reference", "toc", "nav", "list")
RA_KEYS = {"page_id", "entries", "prose_line_ids"}
RA_ENTRY_KEYS = {"entry_id", "kind", "line_ids"}
RB_KEYS = {"packet_id", "entries", "prose"}
RB_ENTRY_KEYS = {"entry_id", "kind", "text"}
#: structure check: a page whose ref-side list block is >= STRUCT_BLOCK_MIN must carry >= STRUCT_SHARE x block entries
STRUCT_BLOCK_MIN = 8
STRUCT_SHARE = 0.5


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_ra(out: dict, transcript_lines: Sequence[str], page_id: str) -> list[str]:
    """Errors for an R-A segmentation; [] = valid. Line ids index transcript_lines (0-based)."""
    errs: list[str] = []
    if set(out) != RA_KEYS:
        errs.append(f"keys {sorted(out)} != {sorted(RA_KEYS)}")
        return errs
    if out["page_id"] != page_id:
        errs.append("page_id mismatch")
    seen: set[int] = set()
    ids: list[int] = []
    for e in out["entries"]:
        if not isinstance(e, dict) or set(e) != RA_ENTRY_KEYS:
            errs.append("entry keys (free text is forbidden)")
            continue
        if e["kind"] not in KINDS:
            errs.append(f"entry {e.get('entry_id')}: kind")
        if not e["line_ids"]:
            errs.append(f"entry {e['entry_id']}: no line ids")
        ids.extend(e["line_ids"])
    ids.extend(out["prose_line_ids"])
    for i in ids:
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(transcript_lines):
            errs.append(f"line id {i!r} out of range")
        elif i in seen:
            errs.append(f"line id {i} referenced twice")
        elif not transcript_lines[i].strip():
            errs.append(f"line id {i} is blank")
        else:
            seen.add(i)
    return errs


def ra_entries(
    out: dict, transcript_lines: Sequence[str]
) -> tuple[list[tuple[str, str]], list[str]]:
    """(kind, text) per entry and the prose lines, rebuilt BYTE-EQUAL from the transcript (the agent supplies ids only)."""
    ents = [
        (e["kind"], "\n".join(transcript_lines[i] for i in e["line_ids"])) for e in out["entries"]
    ]
    prose = [transcript_lines[i] for i in out["prose_line_ids"]]
    return ents, prose


def check_rb(out: dict, packet_id: str) -> list[str]:
    errs: list[str] = []
    if set(out) != RB_KEYS:
        return [f"keys {sorted(out)} != {sorted(RB_KEYS)}"]
    if out["packet_id"] != packet_id:
        errs.append("packet_id mismatch")
    for e in out["entries"]:
        if not isinstance(e, dict) or set(e) != RB_ENTRY_KEYS:
            errs.append("entry keys")
        elif e["kind"] not in KINDS or not str(e["text"]).strip():
            errs.append(f"entry {e.get('entry_id')}: kind/text")
    return errs


def structure_ok(n_entries: int, ref_block: int) -> bool:
    """The known-worse-reference check: a page whose ref-side block is >= 8 needs >= ceil(0.5 x block) entries."""
    if ref_block < STRUCT_BLOCK_MIN:
        return True
    return n_entries >= math.ceil(STRUCT_SHARE * ref_block)


# ---- the ref-side list-block count the structure check reads (the same rule as the selection probe p02, pinned here)

_ENTRY = re.compile(
    r"^\s{0,3}(?:[-*+•·▪●◦–—]\s+|\d{1,3}[.)]\s+|\[\d{1,3}\]\s*|\(\d{1,3}\)\s+|↑\s*|\^\s*|[a-zа-я][.)]\s+)\S"
)
_TOC = re.compile(
    r"(?:\.{3,}|…+|(?:\.\s){3,})\s*\d{1,4}\s*$|^\s{0,3}\d+(?:\.\d+)+\.?\s+\S.{0,90}\s\d{1,4}\s*$"
)
_NONLIST = re.compile(r"^\s*(?:\||#)")
MAX_GAP = 2


def block_count(text: str) -> int:
    """Longest run of entry/TOC lines with <= MAX_GAP non-entry lines between them (p02's LIST BLOCK)."""
    best = run = gap = 0
    for ln in (x for x in text.splitlines() if x.strip()):
        if not _NONLIST.match(ln) and (_ENTRY.match(ln) or _TOC.search(ln)):
            run, gap = run + 1, 0
        else:
            gap += 1
            if gap > MAX_GAP:
                run = gap = 0
        best = max(best, run)
    return best
