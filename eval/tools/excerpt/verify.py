"""Re-derive an excerpt from its record and its parent, and compare with the excerpt file.

This is what makes a record evidence and not a claim. Nothing the record says about the excerpt's
size or its boundaries is taken on its word (review round 1, finding 2):

BOTH KINDS. The parent file and the excerpt file have the recorded sha256 values and the excerpt
has the recorded size; the recorded cap is not above the ruled one and the recorded pe is within
it; the record's `range` has a readable shape (a malformed record is a problem line, never a
crash); the record's `parent_format` is the suffix of its own `excerpt_filename` (the boundary
rules are chosen by the format, so a record must not be able to name another: fold verification,
finding N3; the gate body `fragment.check_rows` also holds it against the ROW's `format`), and
it is the format the PARENT's file name states, where that name states one: the suffix of the
record's `parent_path` and of the parent file handed in, `htm` read as `html` (second
verification, finding S6; a suffix that is no format of the tool, an `.eml` cut under
`--format txt`, states none); and the record's `range_rule`, its `seed` and, for a byte range,
its `method` agree: an explicit range names no seed, a seeded run names one (finding N5), the
range rule is this tool's rule name or "explicit", and a seed is a non-empty string (S7).

A BYTE-RANGE RECORD (txt, md, html):
  1. the excerpt IS the concatenation of the recorded parent byte segments;
  2. the BOUNDARIES are re-derived from the parent bytes: for txt / md the body is on character
     boundaries, strands no combining mark, joiner or line feed, the segments are the byte-order
     mark plus the body, and a seeded run starts and ends at block starts
     (`textcut.check_record_range`); for html the body starts and ends at cut points (between
     block elements) of the content container or of a section inside it, and the segments are
     exactly the frame, the entered sections' tags and the body (`htmlcut.check_record_range`);
  3. the SIZE is measured again: the excerpt file goes through the project's dry chunker under the
     record's own source type and declared language, and the count must equal the recorded
     `chunk_tokens`, give the recorded `pe`, and be within the recorded cap;
  4. the meter's FINGERPRINT (the `[chunk]` table, the tokenizer files, the source type and the
     declared language) must be the record's. A difference is its own problem line: the record
     was made under another configuration, and its count is not comparable with a fresh one.
  With no `meter` given, the project's own is built from this checkout's km.toml.
  NOT re-derived: WHICH range the seeded rule chose (the start among the candidates, the fill
  floor): the record states the seed and `min_fill`, and a re-cut by the tool reproduces the
  bytes (tested by hash), but `verify` does not re-run the choice. What it does hold a seeded
  record to: the block-boundary rule of a seeded run, which a record cannot leave by calling
  itself an explicit range while it still names a seed.

A PAGE-RANGE RECORD (pdf): the excerpt must reproduce the recorded pages of the parent (text layer
and text blocks, geometry, images, no page object beyond its own), the page count is the pe, and,
when the record was made by this tool version and this PyMuPDF / MuPDF, a fresh cut by the recorded
writer must give the same bytes (under another version the bytes may differ while the pages do
not). A record that names the seeded rule is held to the seeded CHOICE, which for pages is one
line: `cap_pe` consecutive pages from page 1 + (H mod (pages - cap_pe + 1)), H from the parent's
sha256 and the record's seed (`sizing.seeded_index`; finding S7). The seed and the cap are the
record's own statements: WHICH seed and cap a run was to use is the manifest step's to hold.

A manifest gate (plan step M0.7) calls this per row through `fragment.check_rows`."""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import htmlcut, pdfcut, sizing, textcut
from .meter import project_meter
from .model import (
    CAP_PE,
    FORMATS,
    HTML_FORMATS,
    RANGE_RULE,
    TEXT_FORMATS,
    TOKENS_PER_PE,
    TOOL_VERSION,
    ExcerptRefused,
    Meter,
    as_pair,
    range_problems,
)


def verify_record(
    record: Mapping[str, Any], parent: Path, excerpt: Path, *, meter: Meter | None = None
) -> list[str]:
    """Problems found (empty = the record, the parent and the excerpt agree). `meter` is the size
    measure for a byte-range record; None builds the project's own from this checkout's km.toml."""
    if not isinstance(record, Mapping):
        return ["the record is not an object"]
    problems: list[str] = []
    try:
        parent_bytes = Path(parent).read_bytes()
        excerpt_bytes = Path(excerpt).read_bytes()
    except OSError as exc:
        return [f"unreadable file: {exc}"]
    if hashlib.sha256(parent_bytes).hexdigest() != record.get("parent_sha256"):
        problems.append("the parent file's sha256 is not the record's parent_sha256")
    if hashlib.sha256(excerpt_bytes).hexdigest() != record.get("excerpt_sha256"):
        problems.append("the excerpt file's sha256 is not the record's excerpt_sha256")
    if len(excerpt_bytes) != record.get("excerpt_bytes"):
        problems.append("the excerpt file's size is not the record's excerpt_bytes")
    pe, cap = record.get("pe"), record.get("cap_pe")
    within = (
        isinstance(pe, int | float)
        and not isinstance(pe, bool)
        and isinstance(cap, int)
        and not isinstance(cap, bool)
        and 1 <= cap <= CAP_PE
        and pe <= cap
    )
    if not within:
        problems.append(f"pe {pe!r} is not within the cap {cap!r} (ruled cap {CAP_PE})")
    problems += _labels(record)
    # the same question of the parent file handed in, where it is not the record's own path
    fmt, stated = record.get("parent_format"), _format_stated_by(parent)
    another_path = str(parent) != record.get("parent_path")
    if another_path and stated is not None and isinstance(fmt, str):
        if _SAME_FORMAT.get(fmt, fmt) != stated:
            problems.append(
                f"parent_format {fmt!r} is not the format the parent file's name states "
                f"({stated!r})"
            )
    rng = record.get("range")
    shape = range_problems(rng)
    if shape:
        return problems + shape
    assert isinstance(rng, Mapping)
    if rng["unit"] == "bytes":
        problems += _verify_bytes(record, rng, parent_bytes, excerpt_bytes, meter)
    else:
        parent_sha = hashlib.sha256(parent_bytes).hexdigest()
        problems += _verify_pages(
            record, rng, Path(parent), Path(excerpt), excerpt_bytes, parent_sha
        )
    return problems


#: `htm` and `html` are one format (the row scheme writes `html` for both)
_SAME_FORMAT = {"htm": "html"}


def _format_stated_by(path: object) -> str | None:
    """The format a file NAME states: its suffix when that is a format of this tool (`htm` as
    `html`), else None (no suffix, or one the tool does not cut by: the operator named the
    format with `--format`)."""
    if not isinstance(path, str | Path):
        return None
    suffix = Path(path).suffix.lstrip(".").lower()
    return _SAME_FORMAT.get(suffix, suffix) if suffix in FORMATS else None


def _labels(record: Mapping[str, Any]) -> list[str]:
    """What the record says of ITSELF must agree: its format with its file name and with its
    parent's file name, and its range rule and method with its seed. Reads no file."""
    problems: list[str] = []
    fmt, name = record.get("parent_format"), record.get("excerpt_filename")
    suffix = Path(name).suffix.lstrip(".") if isinstance(name, str) else None
    if not isinstance(fmt, str) or not fmt or suffix != fmt:
        problems.append(
            f"parent_format {fmt!r} is not the suffix of the record's excerpt_filename "
            f"({suffix!r}): the format decides which boundary rules the excerpt is held to"
        )
    # ... nor another format than its PARENT's file name states (second verification, S6)
    parent_path = record.get("parent_path")
    stated = _format_stated_by(parent_path)
    if not isinstance(parent_path, str) or not parent_path:
        problems.append(f"parent_path {parent_path!r} names no file")
    elif stated is not None and isinstance(fmt, str) and _SAME_FORMAT.get(fmt, fmt) != stated:
        problems.append(
            f"parent_format {fmt!r} is not the format the record's parent_path states "
            f"({stated!r}): the format decides which boundary rules the excerpt is held to"
        )
    rule, seed, method = record.get("range_rule"), record.get("seed"), record.get("method")
    # the VALUES, before their agreement (S7): 0, "", False or [] for both agreed with each other
    if not isinstance(rule, str) or rule not in (RANGE_RULE, "explicit"):
        problems.append(
            f"range_rule {rule!r} is neither this tool's rule {RANGE_RULE!r} nor 'explicit'"
        )
    if seed is not None and (not isinstance(seed, str) or not seed):
        problems.append(f"seed {seed!r} is not a non-empty string (or null for an explicit range)")
    if (rule == "explicit") != (seed is None):
        problems.append(
            f"range_rule {rule!r} and seed {seed!r} disagree: an explicit range names no seed, "
            "a seeded run names one"
        )
    rng = record.get("range")
    by_bytes = isinstance(rng, Mapping) and rng.get("unit") == "bytes"
    if by_bytes and (method == "byte-range") != (seed is None):
        problems.append(
            f"method {method!r} and seed {seed!r} disagree: an explicit range (method "
            "'byte-range') names no seed, a seeded run names one"
        )
    return problems


def _verify_bytes(
    record: Mapping[str, Any],
    rng: Mapping[str, Any],
    parent_bytes: bytes,
    excerpt_bytes: bytes,
    meter: Meter | None,
) -> list[str]:
    fmt = record.get("parent_format")
    if fmt not in TEXT_FORMATS + HTML_FORMATS:
        return [f"parent_format {fmt!r} is not a format cut by bytes"]
    spans = [p for p in (as_pair(s) for s in rng["segments"]) if p is not None]
    if any(b > len(parent_bytes) for _a, b in spans):
        return ["the recorded byte segments are not ordered ranges inside the parent"]
    problems: list[str] = []
    if b"".join(parent_bytes[a:b] for a, b in spans) != excerpt_bytes:
        problems.append("the excerpt is not the concatenation of the recorded parent segments")
    # 2. the boundaries, from the parent bytes
    method = str(record.get("method"))
    plain = {"unit": "bytes", "segments": [list(p) for p in spans], "body": list(rng["body"])}
    if fmt in HTML_FORMATS:
        if method not in ("html-sections", "byte-range"):
            problems.append(f"method {method!r} is not one an html excerpt is made by")
        problems += htmlcut.check_record_range(parent_bytes, plain)
    else:
        problems += textcut.check_record_range(parent_bytes, str(fmt), plain, method)
    # 3 and 4. the size, measured again under the record's own inputs, and the fingerprint
    if meter is None:
        with project_meter() as own:
            return problems + _remeasure(record, str(fmt), excerpt_bytes, own)
    return problems + _remeasure(record, str(fmt), excerpt_bytes, meter)


def _remeasure(
    record: Mapping[str, Any], fmt: str, excerpt_bytes: bytes, meter: Meter
) -> list[str]:
    problems: list[str] = []
    st, lang = record.get("measure_source_type"), record.get("measure_language")
    stated = isinstance(st, str) and bool(st) and isinstance(lang, str) and bool(lang)
    if not stated:
        problems.append(
            "the record does not state the source type and the declared language its count ran "
            "under (measure_source_type, measure_language)"
        )
    as_recorded = meter.with_document(
        source_type=st if isinstance(st, str) and st else None,
        language=lang if isinstance(lang, str) and lang else None,
    )
    if as_recorded.fingerprint != record.get("meter_fingerprint"):
        problems.append(
            "the record's meter_fingerprint is not this configuration's (the [chunk] table, a "
            "tokenizer file, the source type or the declared language differs): the record was "
            "made under another configuration and its count is not comparable"
        )
    try:
        measured = as_recorded.measure(excerpt_bytes, fmt).chunk_tokens
    except ExcerptRefused as exc:
        return [*problems, f"the excerpt cannot be measured ({exc.code})"]
    tokens, pe, cap = record.get("chunk_tokens"), record.get("pe"), record.get("cap_pe")
    if measured != tokens or isinstance(tokens, bool):
        problems.append(f"the excerpt measures {measured} chunk tokens, the record says {tokens!r}")
    if pe != sizing.pe_of_tokens(measured):
        problems.append(
            f"pe {pe!r} is not the measured chunk tokens / {TOKENS_PER_PE} "
            f"({sizing.pe_of_tokens(measured)})"
        )
    limit = cap if isinstance(cap, int) and not isinstance(cap, bool) else CAP_PE
    if measured > min(limit, CAP_PE) * TOKENS_PER_PE:
        problems.append(
            f"the excerpt measures {measured} chunk tokens = {sizing.pe_of_tokens(measured)} pe, "
            f"over the cap of {min(limit, CAP_PE)} pe"
        )
    return problems


def _seeded_pages(
    record: Mapping[str, Any], first: int, last: int, pages: int, parent_sha256: str
) -> list[str]:
    """A PDF record that names the seeded rule: are its pages the ones the rule chooses for this
    parent, the record's seed and the record's cap? (`pdfcut.excerpt_pdf` makes the same choice.)
    A record whose rule, seed or cap is not readable has its own problem line already."""
    seed, cap = record.get("seed"), record.get("cap_pe")
    if record.get("range_rule") != RANGE_RULE or not isinstance(seed, str) or not seed:
        return []
    if isinstance(cap, bool) or not isinstance(cap, int) or not (1 <= cap <= CAP_PE):
        return []
    if pages <= cap:
        return [
            f"the record names the seeded run, but the parent has {pages} pages, within the cap "
            f"of {cap} pe: the rule cuts no such parent"
        ]
    start = 1 + sizing.seeded_index(parent_sha256, seed, pages - cap + 1)
    if (first, last) != (start, start + cap - 1):
        return [
            f"the record names the seeded run (seed {seed!r}, cap {cap} pe), which is pages "
            f"{start}-{start + cap - 1} of this parent; the record says {first}-{last}"
        ]
    return []


def _verify_pages(
    record: Mapping[str, Any],
    rng: Mapping[str, Any],
    parent: Path,
    excerpt: Path,
    excerpt_bytes: bytes,
    parent_sha256: str,
) -> list[str]:
    problems: list[str] = []
    first, last = int(rng["first"]), int(rng["last"])
    if record.get("parent_format") != "pdf":
        problems.append(f"parent_format {record.get('parent_format')!r} is not cut by pages")
    if last - first + 1 != record.get("pe"):
        problems.append("the recorded page range does not count to pe")
        return problems
    kind, _sep, writer = str(record.get("method", "")).rpartition("/")
    if kind != "pdf-pages" or writer not in pdfcut.WRITERS:
        problems.append(f"method {record.get('method')!r} names no PDF writer of this tool")
    try:
        problems += _seeded_pages(record, first, last, pdfcut.page_count(parent), parent_sha256)
        checks = pdfcut.build_check(parent, excerpt, first, last)
        if not pdfcut.passed(checks):
            problems.append(f"the excerpt does not reproduce pages {first}-{last}: {checks}")
        same_writer = (
            record.get("tool_version") == TOOL_VERSION
            and record.get("engine") == pdfcut.engine()
            and writer in pdfcut.WRITERS
        )
        if same_writer:
            # byte reproduction is a claim about ONE tool version and ONE library version
            with tempfile.TemporaryDirectory(prefix="excerpt-verify-") as tmp:
                again = Path(tmp) / "again.pdf"
                pdfcut.write_pages(writer, parent, first, last, again)
                if again.read_bytes() != excerpt_bytes:
                    problems.append("a fresh cut by the recorded method gives different bytes")
    except ExcerptRefused as exc:
        problems.append(f"the cut cannot be repeated: {exc.code}")
    except Exception as exc:  # pymupdf's own error family
        problems.append(f"the files do not open as PDFs: {type(exc).__name__}")
    return problems
