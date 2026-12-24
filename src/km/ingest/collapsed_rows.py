"""OI-1226 — a passage printed as COLLAPSED NUMBERED TABLE ROWS lands SEARCH-ONLY (owner ruling R-147-122, option (a)).

Design: DESIGN-OI1226-r0 (R1 - R4, rule T-ROW r1.1 of its section 1.4), FULL review REVIEW-DESIGN-OI1226-r0 (PASS; its
m-10, m-11 and m-12 are folded in here and in the chunk stage). Run root /home/user/km-runs/s147/oi1226/.

THE CLASS. A web page printed to PDF by a browser can print a table with NOTHING between the cells of a row: the digits
of two number columns stand glued to each other and to the row's name, in one text object, and nothing in the file says
where one cell ends (the design's H1 / H2). The boundary cannot be recovered, so no fact may be taken from such a
passage; it stays findable and quotable as text. That is the whole rule: the chunk lands ``extract_eligible = false``
(the existing "searchable only" landing of the S76 figure-recovery flip), ``retrievable`` untouched.

THE DETECTOR (T-ROW, :data:`DETECTOR_VERSION`), a pure function of a chunk's text:

* input: the text of a ``text`` chunk; the bidi / zero-width marks U+061C, U+200B - U+200F, U+202A - U+202E,
  U+2060, U+2066 - U+2069, U+FEFF are removed first (review m-11 (e), code review c-4: a mark beside a number
  must not read as a separator; production canon keeps U+200E / U+200F / U+061C), Persian and Arabic-Indic digits read
  as ASCII, CR LF / CR read as LF, each line's trailing white space dropped, blank lines dropped;
* ROW-LINE: a line of at most :data:`MAX_ROW_LINE_CHARS` characters that starts with a digit run and ends with a
  DIFFERENT digit run, with at least :data:`MIN_LETTER_WORDS` white-space words holding a letter between them, where at
  least one of the two end runs TOUCHES a letter (no space, no punctuation) of a script that writes spaces between words
  (:func:`spaced_script_letter`: not Han, kana, Hangul, Thai);
* RUN: at least :data:`MIN_RUN_ROWS` consecutive ROW-LINEs in which the number at one fixed end (at most
  :data:`MAX_COUNTER_DIGITS` digits) rises by exactly 1 at every step (the row counter);
* TRIGGER: the chunk holds at least one RUN (:func:`has_run`).

It never reads the SHAPE of a value (no equal-halves test, no year band, no digit count beyond the counter's): years,
codes and legitimately repeated numbers are outside its reach by construction. It is an exact guard for the known shape
and a WEAK census (the design measured its reach at about 1 mechanically collapsed real table in 20); other shapes rest
on the report-only census (:mod:`km.ingest.collapsed_rows_census`).

THE LEVER: ``[chunk] collapsed_rows_searchable_only`` (km.toml-only: ``chunk.`` is not an admin-editable prefix), read
by :func:`collapsed_rows_enabled` at the chunk stage's start; absent = False = today's chunker byte for byte; a non-bool
value fails the stage loudly. So does an exception inside the detector (controller ruling D-2175 on code review c-6: no
fail-open): the chunk job fails, is retried, then stays FAILED in plain sight, and nothing of that run is stored.
Switching it on is a separate value change after review (REV.15; EVAL.10: no reading switches a lever).

WHERE THE FLIP LANDS (review m-11 (a)): ``prepare_chunks`` marks the drafts (``ChunkDraft.collapsed_rows``, derived,
never stored) AFTER ``apply_frontmatter_guard``, and ``insert_params`` clears ``extract_eligible`` beside the S76 flip.
Never a draft mutation of ``extract_eligible`` before the guard: the guard counts every ineligible draft as front matter
and, below 4 eligible chunks or above 80 % ineligible, makes EVERY draft eligible again (fail-open), which would undo
this rule without a trace on a short document.

DISCLOSURE (OI-29; review m-11 (b), (d), m-10): two carriers, both written by :func:`record_collapsed_rows` in the chunk
stage's commit transaction, REPLACE semantics (the stage has just re-derived every chunk):

* ``documents.meta.collapsed_rows_searchable_only`` (its OWN key, never ``figure_recovery_searchable_only``): the
  reason, the detector version, ``chunk_count``, ``pages``, ``seqs`` (the exact REVERSAL list: only chunks this rule
  flipped, never one that was already ineligible) and, per flagged chunk, its counts ``row_lines`` / ``run_rows`` /
  ``other_lines`` (other non-blank lines: the prose a mixed chunk loses with its table, m-10). Counts only, no text;
* one ``ingest.collapsed_rows_searchable_only`` ledger row per flipping document (severity ``info``: the rule working,
  a designed outcome; UNTHROTTLED: rare by construction), rendered on ``km status``'s instrumented-events line.

WHERE THE TWO ROLLUPS MEET (code review c-9): a chunk the S76 figure-recovery flip ALSO holds (a collapsed figure text on
an OCR-failure page) is listed by the figure rollup only; ``km ingest region-accept`` then lifts it and it is extracted,
and the census names it (``still_eligible``).

REVERSAL (review m-11 (c); the authoritative copy, the registry note points here). For ONE document while the lever
stays on, two manual steps in this order, then the rollup removed so it cannot name eligible chunks::

    UPDATE km.chunks SET extract_eligible = true
     WHERE doc_id = :doc_id AND seq = ANY(:seqs) AND NOT graphic_dropped;   -- :seqs = the rollup's seqs
    UPDATE km.documents SET meta = meta - 'collapsed_rows_searchable_only' WHERE doc_id = :doc_id;
    km reextract --doc <doc_id>                                               -- AFTER the UPDATEs (ING.09's order)

After it the census names that document at every later run (a run of collapsed rows on an extract-eligible chunk): that is
right, and it is the record that the reversal stands (code review c-11 (d)).

A RE-CHUNK of the document (``rerun('chunk')`` or any earlier stage, a re-ingest, a relabel whose spans differ) RE-APPLIES
the flip while the lever is on — re-derivation is not a reversal. An in-place relabel (spans equal) and ``km reextract``
never re-chunk: they neither apply nor undo it. To reverse the rule everywhere: the lever off (a km.toml value
change + the worker restart, DEP.02 / DEP.07); every later re-chunk then lands the document's chunks eligible and
removes its rollup; documents not re-chunked keep their flipped chunks until the per-document steps above are run on
each document that carries the rollup key.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

#: The rule's identity, written into every rollup: T-ROW r1.1 (DESIGN-OI1226-r0 1.4) plus the review's m-11 (e) mark
#: strip (r1.2), its class widened by U+061C and U+2060 (r1.3, code review c-4). Neither step changes a verdict on either
#: store measured.
DETECTOR_VERSION = "t-row-r1.3"
#: ``[chunk]`` key of the lever (km.toml-only).
LEVER_SECTION = "chunk"
LEVER_KEY = "collapsed_rows_searchable_only"
#: ``documents.meta`` key AND the rollup's ``reason``: one literal, so the key and the reason cannot drift apart.
META_KEY = "collapsed_rows_searchable_only"
REASON = META_KEY
#: The degradation class the flip writes (registered in ``km.common.degradations.registry``).
DEGRADATION_CLASS = "ingest.collapsed_rows_searchable_only"

MAX_ROW_LINE_CHARS = 400
MIN_LETTER_WORDS = 2
MIN_RUN_ROWS = 3
MAX_COUNTER_DIGITS = 4

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
#: Review m-11 (e): marks a writer puts beside a number in bidi text. Removed BEFORE any test, so a mark between a
#: number and a name never reads as a separator (and a mark inside a word changes no word count).
#: U+061C and U+2060 since r1.3. The invisible MATH operators U+2061 - U+2064 stay: each states a boundary (a function and
#: its argument, two factors, two indices), and 36 stored text chunks hold U+2061, 7 of them on a line of its own.
_MARKS_RE = re.compile("[\u061c\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]")
_LEAD_RE = re.compile(r"^\s*(\d+)(.?)")
_TRAIL_RE = re.compile(r"(.?)(\d+)\s*$")
#: Scripts that do NOT write spaces between words (the design's "not Han, kana, Hangul, Thai"): a digit touching one of
#: these letters is ordinary writing, not a lost cell boundary (the design's disclosed false-positive class (ii)).
_NO_SPACE_RANGES: tuple[tuple[str, str], ...] = (
    ("฀", "๿"),  # Thai
    ("ᄀ", "ᇿ"),  # Hangul Jamo
    ("⺀", "鿿"),  # CJK radicals, kana, Hangul compatibility jamo, CJK unified ideographs
    ("가", "힯"),  # Hangul syllables
    ("豈", "﫿"),  # CJK compatibility ideographs
    ("ｦ", "ﾟ"),  # half-width katakana
    ("\U00020000", "\U0003ffff"),  # CJK extensions B and later
)


def spaced_script_letter(ch: str) -> bool:
    """Is ``ch`` one letter of a script that writes spaces between words (not Han, kana, Hangul, Thai)?"""
    if len(ch) != 1 or not ch.isalpha():
        return False
    return not any(lo <= ch <= hi for lo, hi in _NO_SPACE_RANGES)


@dataclass(frozen=True)
class RowLine:
    """One ROW-LINE: its index among the chunk's non-blank lines and its two end runs (ASCII digits)."""

    index: int
    lead: str
    trail: str


@dataclass(frozen=True)
class Run:
    """A RUN: ``rows`` consecutive ROW-LINEs from non-blank line ``first`` whose ``end`` ('lead' | 'trail') counts."""

    first: int
    rows: int
    end: str


def normalized_lines(chunk_text: str) -> list[str]:
    """The non-blank lines the detector reads (marks removed, digits ASCII, CR LF / CR as LF, trailing space dropped)."""
    t = _MARKS_RE.sub("", chunk_text).translate(_DIGITS).replace("\r\n", "\n").replace("\r", "\n")
    return [ln.rstrip() for ln in t.split("\n") if ln.strip()]


def row_line(
    index: int,
    line: str,
    *,
    min_letter_words: int = MIN_LETTER_WORDS,
    glue: Callable[[str], bool] = spaced_script_letter,
) -> RowLine | None:
    """The ROW-LINE test on one normalized line (``min_letter_words`` and ``glue`` are the test kit's seams for the
    design's two discarded rules; production passes neither)."""
    if len(line) > MAX_ROW_LINE_CHARS:
        return None
    a = _LEAD_RE.match(line)
    b = _TRAIL_RE.search(line)
    if a is None or b is None or a.end(1) > b.start(2):
        return None
    middle = line[a.end(1) : b.start(2)]
    if sum(1 for w in middle.split() if any(ch.isalpha() for ch in w)) < min_letter_words:
        return None
    if not (glue(a.group(2)) or glue(b.group(1))):
        return None
    return RowLine(index, a.group(1), b.group(2))


def _rises(a: RowLine, b: RowLine, end: str) -> bool:
    if b.index != a.index + 1:
        return False
    x, y = (a.lead, b.lead) if end == "lead" else (a.trail, b.trail)
    return len(x) <= MAX_COUNTER_DIGITS and len(y) <= MAX_COUNTER_DIGITS and int(y) == int(x) + 1


def row_lines(
    chunk_text: str,
    *,
    min_letter_words: int = MIN_LETTER_WORDS,
    glue: Callable[[str], bool] = spaced_script_letter,
) -> tuple[list[RowLine], int]:
    """Every ROW-LINE of the chunk, and the chunk's non-blank line count."""
    lines = normalized_lines(chunk_text)
    found = [
        r
        for i, ln in enumerate(lines)
        if (r := row_line(i, ln, min_letter_words=min_letter_words, glue=glue)) is not None
    ]
    return found, len(lines)


def find_runs(
    chunk_text: str,
    *,
    min_letter_words: int = MIN_LETTER_WORDS,
    glue: Callable[[str], bool] = spaced_script_letter,
) -> list[Run]:
    """Every RUN of the chunk (a counter at the leading end, then at the trailing end)."""
    rows, _n = row_lines(chunk_text, min_letter_words=min_letter_words, glue=glue)
    return _runs_of(rows)


def _runs_of(rows: list[RowLine]) -> list[Run]:
    out: list[Run] = []
    for end in ("lead", "trail"):
        i = 0
        while i < len(rows):
            j = i
            while j + 1 < len(rows) and _rises(rows[j], rows[j + 1], end):
                j += 1
            if j - i + 1 >= MIN_RUN_ROWS:
                out.append(Run(rows[i].index, j - i + 1, end))
            i = j + 1
    return out


def has_run(chunk_text: str) -> bool:
    """THE TRIGGER (T-ROW): does the chunk hold at least one RUN of collapsed numbered rows?"""
    return bool(find_runs(chunk_text))


def chunk_stats(chunk_text: str) -> dict[str, int]:
    """Review m-10: a flagged chunk's ``row_lines`` (ROW-LINEs), ``run_rows`` (lines inside a RUN) and
    ``other_lines`` (its other non-blank lines: what a mixed chunk loses beside its table). Counts only."""
    rows, n = row_lines(chunk_text)
    in_run: set[int] = set()
    for run in _runs_of(rows):
        in_run.update(range(run.first, run.first + run.rows))
    return {"row_lines": len(rows), "run_rows": len(in_run), "other_lines": n - len(rows)}


def collapsed_rows_enabled(cfg: dict) -> bool:
    """``[chunk] collapsed_rows_searchable_only`` (km.toml-only): absent => False (today's chunker byte for byte); a
    non-bool value raises ``ValueError`` (the stage fails loudly: the ``region_span_boundary`` posture)."""
    section = cfg.get(LEVER_SECTION)
    if not isinstance(section, dict) or LEVER_KEY not in section:
        return False
    value = section[LEVER_KEY]
    if not isinstance(value, bool):
        raise ValueError(f"{LEVER_SECTION}.{LEVER_KEY} must be a bool, got {value!r}")
    return value


def record_collapsed_rows(
    conn: Connection, doc_id: uuid.UUID, flipped: Iterable[tuple[int, int | None, str]]
) -> None:
    """Write the flip's two disclosure carriers in the CALLER's (the chunk stage's) transaction, REPLACE semantics.

    ``flipped`` is ``(seq, page, chunk text)`` for exactly the chunks this rule made ineligible (the chunk stage's
    ``collapsed_rows_drafts``). Empty: the rollup key is REMOVED (an empty re-derivation is the whole truth for the
    document — a stale key would be a lying reversal list) and no ledger row is written. The text is read for the
    per-chunk counts only; nothing of it is stored."""
    entries = sorted(flipped, key=lambda e: e[0])
    if not entries:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - CAST(:k AS text)"
                " WHERE doc_id = :d AND meta ? CAST(:k AS text)"
            ),
            {"d": doc_id, "k": META_KEY},
        )
        return
    chunks = [{"seq": seq, "page": page, **chunk_stats(body)} for seq, page, body in entries]
    rollup: dict[str, Any] = {
        "reason": REASON,
        "detector_version": DETECTOR_VERSION,
        "chunk_count": len(entries),
        "pages": sorted({page for _s, page, _t in entries if page is not None}),
        "seqs": [seq for seq, _p, _t in entries],
        "chunks": chunks,
    }
    conn.execute(
        sqltext(
            "UPDATE km.documents SET meta ="
            " meta || jsonb_build_object(CAST(:k AS text), CAST(:v AS jsonb))"
            " WHERE doc_id = :d"
        ),
        {"d": doc_id, "k": META_KEY, "v": json.dumps(rollup)},
    )
    from km.common.degradations.record import record as record_degradation

    record_degradation(
        DEGRADATION_CLASS,
        severity="info",
        subject_type="document",
        subject_id=doc_id,
        detail=rollup,
        conn=conn,
        throttle=False,
    )
