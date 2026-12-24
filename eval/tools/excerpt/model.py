"""The excerpt tool's constants, refusal type and record (session 142, plan step M0.8).

Rulings: R-142-25 D1 (1 page-equivalent = 800 chunk tokens for an unpaged document; a page is a
page), R-142-30 (the per-document cap is 60 pe; a longer document enters as an excerpt that records
its parent), R-142-31 (each of the 332 dense PDFs may supply one excerpt of at most 60 pe)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

TOOL = "eval/tools/excerpt"
#: 1.1.0 (review round 1): the record states what the count ran under (`measure_source_type`,
#: `measure_language`) and the END rule's `min_fill`; the meter fingerprint covers the document
#: kind and the cap tokenizer file; PDF checks carry the text count, the structure elements left
#: for removed pages, the repair flag and the parent's encryption; a PDF writer `select-unstripped`.
#: 1.2.0 (fold verification): the PDF writer `select` also removes the structure text of an element
#: whose page is named only below it (the BYTES of such a parent's excerpt change; the pages do
#: not), and the checks gain `structure_text_unplaced`; `verify` ties a record's format to its file
#: name and, in the gate body, to its row, and its method and range rule to its seed.
#: 1.3.0 (second verification): the PDF writer `select` also removes a removed page's element's
#: title /T, and the three structure-text counts include it (the BYTES of the excerpt of a parent
#: with such titles change; the pages do not); the checks gain `parent_permissions` (an encrypted
#: parent's permission flags, a recorded fact: R-142-46 item 3); `verify` holds a record's format
#: to its parent's file name, its range rule and seed to their values, and a seeded PDF record to
#: the seeded choice; `--format` cannot name another format than the parent's suffix does.
TOOL_VERSION = "1.3.0"
#: The name of the rule that picks WHICH range. It is part of the seeded hash, so a change to the
#: rule must change this name (and with it every seeded choice).
RANGE_RULE = "seeded-run-v1"
#: R-142-30. `--cap-pe` may lower it for a run; nothing raises it.
CAP_PE = 60
#: R-142-25 D1.
TOKENS_PER_PE = 800
#: The key the excerpt record sits under in a manifest fragment row.
EXCERPT_KEY = "excerpt"

TEXT_FORMATS = ("txt", "md")
HTML_FORMATS = ("html", "htm")
PDF_FORMATS = ("pdf",)
FORMATS = TEXT_FORMATS + HTML_FORMATS + PDF_FORMATS


class ExcerptRefused(Exception):
    """The tool will not make this excerpt. `code` is stable (tests and callers branch on it);
    `detail` is for a person and never carries document text; `blocked_unit` names the unit that
    was too large to take, where one was (the html cutter descends into it when it can)."""

    def __init__(self, code: str, detail: str, *, blocked_unit: int | None = None) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.blocked_unit = blocked_unit


@dataclass(frozen=True)
class Unit:
    """One indivisible block of an unpaged parent: `[start, end)` in PARENT BYTES."""

    start: int
    end: int
    est_tokens: int
    section_start: bool


@dataclass(frozen=True)
class Run:
    """A chosen run of units `[start, end)` (unit indexes) and what bounds it."""

    start: int
    end: int
    est_tokens: int
    start_boundary: str
    end_boundary: str


@dataclass(frozen=True)
class Measurement:
    """What the dry parse-and-chunk of one file yields. `lines` is held in memory for the build
    check only and is never written anywhere."""

    chunk_tokens: int
    chunks: int
    encoding: str | None
    lines: tuple[str, ...]


class Meter(Protocol):
    """The size measure for unpaged text. `estimate` is the cheap per-block count the range is
    chosen with; `measure` is the count of record (the cap is enforced on it)."""

    name: str
    #: what the dry parse-and-chunk is told about the document (the chunker branches on both)
    source_type: str
    language: str

    @property
    def fingerprint(self) -> str:
        """Identifies everything the count depends on besides the bytes measured (the chunk
        configuration, the tokenizer files, the source type and the declared language)."""
        ...

    def with_document(self, *, source_type: str | None, language: str | None) -> Meter:
        """The same meter for a document of another source type / declared language."""
        ...

    def estimate(self, text: str) -> int: ...

    def measure(self, data: bytes, fmt: str) -> Measurement: ...


@dataclass(frozen=True)
class ExcerptRecord:
    """Everything a manifest row must say about an excerpt. No document text."""

    parent_sha256: str
    parent_path: str
    parent_bytes: int
    parent_format: str
    parent_pe: float
    #: `range.unit` is "pages" (first / last, 1-based inclusive) or "bytes" (`segments`: the
    #: parent byte ranges whose concatenation IS the excerpt; `body`: the content range among them)
    range: dict[str, Any]
    method: str
    range_rule: str
    seed: str | None
    boundaries: dict[str, str]
    cap_pe: int
    pe: float
    pe_basis: str
    chunk_tokens: int | None
    meter: str | None
    meter_fingerprint: str | None
    #: the source type and the declared language the count ran under (unpaged only; both are
    #: inputs of the chunker, and source type "code" changes the count of the same bytes)
    measure_source_type: str | None
    measure_language: str | None
    #: the END rule's fill floor the seeded run was chosen with (None: a PDF or an explicit range)
    min_fill: float | None
    encoding: str | None
    #: what wrote the bytes, where a library did (a PDF: the PyMuPDF / MuPDF versions). A fresh cut
    #: reproduces the excerpt byte for byte only under the same tool version and engine.
    engine: str | None
    excerpt_sha256: str
    excerpt_bytes: int
    excerpt_filename: str
    checks: dict[str, Any] = field(default_factory=dict)
    tool: str = TOOL
    tool_version: str = TOOL_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Excerpt:
    data: bytes
    record: ExcerptRecord


def as_pair(x: object) -> tuple[int, int] | None:
    """`x` as two whole numbers, or None when it is not a pair of them."""
    if not isinstance(x, list | tuple) or len(x) != 2:
        return None
    lo, hi = x
    if isinstance(lo, bool) or isinstance(hi, bool):
        return None
    if not isinstance(lo, int) or not isinstance(hi, int):
        return None
    return lo, hi


def range_problems(rng: object) -> list[str]:
    """Problems with the SHAPE of a record's `range` (empty = it can be read). A record is data
    from a file: nothing about it is assumed before this has passed."""
    if not isinstance(rng, Mapping):
        return ["the record's `range` is not an object"]
    unit = rng.get("unit")
    if unit == "pages":
        pages = as_pair([rng.get("first"), rng.get("last")])
        if pages is None or not (1 <= pages[0] <= pages[1]):
            return ["the recorded page range is not `first` <= `last` in whole pages from 1"]
        return []
    if unit == "bytes":
        segments = rng.get("segments")
        pairs = [as_pair(s) for s in segments] if isinstance(segments, list) else []
        if not pairs or any(p is None for p in pairs):
            return ["the recorded byte segments are not a list of [start, end] pairs"]
        spans = [p for p in pairs if p is not None]
        ordered = all(0 <= a < b for a, b in spans) and all(
            spans[i][1] <= spans[i + 1][0] for i in range(len(spans) - 1)
        )
        if not ordered:
            return ["the recorded byte segments are not ordered, non-empty ranges"]
        body = as_pair(rng.get("body"))
        if body is None or not (0 <= body[0] < body[1]):
            return ["the recorded `body` is not a [start, end] byte range"]
        return []
    return [f"unknown range unit {unit!r}"]
