"""txt and md excerpts: a run of whole structural blocks, or an explicit byte range.

Blocks come from the project's own structural scanner (`km.ingest.mdstruct.scan_markdown`, the one
the chunker uses), so a cut never opens a fence or a table and a "heading" here is what the chunker
will call a heading (for a `.txt`, the restricted plain-text rule). Every cut is at the first
character of a block, which is the start of a line.

The excerpt is a concatenation of PARENT BYTE RANGES (`range.segments`): a byte-order mark where
the parent has one, then the content range. The bytes are never re-encoded."""

from __future__ import annotations

import codecs
import hashlib
import unicodedata
from dataclasses import dataclass

from . import sizing
from .meter import lines_subsequence
from .model import (
    CAP_PE,
    RANGE_RULE,
    Excerpt,
    ExcerptRecord,
    ExcerptRefused,
    Measurement,
    Meter,
    Run,
    Unit,
    as_pair,
)

_JOINERS = ("‌", "‍")  # zero-width non-joiner (Persian), zero-width joiner


@dataclass(frozen=True)
class Decoded:
    """The parent read exactly: `text` is `data[bom:]` in `codec`, strictly, byte for byte."""

    text: str
    codec: str
    bom: int
    reported: str  # the name the production detector gives (documents.meta.encoding)


def decode_exact(data: bytes) -> Decoded:
    """Decode with the PRODUCTION detector's choice, and refuse unless that decode is exact.

    An inexact decode (undecodable bytes, read with replacement characters in production) leaves no
    safe mapping from a character boundary back to a byte offset."""
    from km.ingest.parse import detect_text_encoding

    produced, reported = detect_text_encoding(data)
    bom, codec = 0, reported
    if reported == "utf-8-sig":
        bom, codec = len(codecs.BOM_UTF8), "utf-8"
    elif reported == "utf-16":
        bom = 2
        codec = "utf-16-le" if data.startswith(codecs.BOM_UTF16_LE) else "utf-16-be"
    elif reported == "utf-32":
        raise ExcerptRefused("encoding-not-exact", "UTF-32 text is not cut by this tool")
    try:
        codecs.lookup(codec)
    except LookupError:
        # the detector's name is a label, not a codec ("utf-8-replace": no encoding fitted, and
        # production reads the file as UTF-8 with replacement characters)
        raise ExcerptRefused(
            "encoding-not-exact",
            "the parent is not valid text in any encoding the production detector accepts "
            f"(it reports {reported!r}: read with replacement characters), so no character "
            "boundary maps back to a byte offset",
        ) from None
    try:
        text = data[bom:].decode(codec, "strict")
    except UnicodeDecodeError:
        raise ExcerptRefused(
            "encoding-not-exact",
            f"the parent has bytes that are not valid {reported}: production reads them as "
            "replacement characters, so no character boundary maps back to a byte offset",
        ) from None
    if text != produced or text.encode(codec) != data[bom:]:
        raise ExcerptRefused(
            "encoding-not-exact", f"the {reported} decode does not round-trip to the parent bytes"
        )
    return Decoded(text=text, codec=codec, bom=bom, reported=reported)


def byte_offsets(dec: Decoded, chars: list[int]) -> dict[int, int]:
    """Parent byte offset of each character offset (one incremental pass)."""
    out: dict[int, int] = {}
    pos, at = 0, dec.bom
    for c in sorted(set(chars)):
        at += len(dec.text[pos:c].encode(dec.codec))
        pos = c
        out[c] = at
    return out


def _block_units(dec: Decoded, fmt: str, meter: Meter | None) -> list[Unit]:
    from km.ingest.mdstruct import scan_markdown

    blocks = scan_markdown(dec.text, plain_text=(fmt == "txt"))
    starts = sorted({b.start for b in blocks})
    if not starts or starts[0] != 0:
        starts = [0, *starts]
    heads = {b.start for b in blocks if b.kind == "heading"}
    edges = [*starts, len(dec.text)]
    at = byte_offsets(dec, edges)
    units = []
    for a, b in zip(edges, edges[1:], strict=False):
        if b <= a:
            continue
        est = meter.estimate(dec.text[a:b]) if meter is not None else 0
        units.append(Unit(start=at[a], end=at[b], est_tokens=est, section_start=a in heads))
    return units


def cut_points(data: bytes, fmt: str) -> list[int]:
    """Every parent byte offset a block starts at, plus the end of the file."""
    dec = decode_exact(data)
    units = _block_units(dec, fmt, None)
    return [u.start for u in units] + [len(data)]


def _check_range(data: bytes, dec: Decoded, a: int, b: int) -> None:
    """An explicit range must be well-formed, on character boundaries, and must not strand a
    combining mark or a joiner, or part a CR from its LF."""
    if isinstance(a, bool) or isinstance(b, bool) or not (dec.bom <= a < b <= len(data)):
        raise ExcerptRefused(
            "bad-range", f"byte range {a}:{b} is not inside the content ({dec.bom}:{len(data)})"
        )
    try:
        parts = [data[lo:hi].decode(dec.codec, "strict") for lo, hi in ((dec.bom, a), (a, b))]
        parts.append(data[b:].decode(dec.codec, "strict"))
    except UnicodeDecodeError:
        parts = None
    if parts is None or "".join(parts) != dec.text:
        raise ExcerptRefused(
            "splits-character", f"byte range {a}:{b} cuts through a multi-byte character"
        )
    before, body, after = parts
    for left, right in ((before, body), (body, after)):
        if not left or not right:
            continue
        prev, nxt = left[-1], right[0]
        if (
            unicodedata.category(nxt) in ("Mn", "Mc", "Me")
            or nxt in _JOINERS
            or prev in _JOINERS
            or (prev == "\r" and nxt == "\n")
        ):
            raise ExcerptRefused(
                "splits-grapheme",
                f"byte range {a}:{b} parts a base character from a combining mark or a joiner, "
                "or a carriage return from its line feed",
            )


def _segments(dec: Decoded, a: int, b: int) -> list[list[int]]:
    if dec.bom and a > dec.bom:
        return [[0, dec.bom], [a, b]]
    return [[0 if dec.bom and a == dec.bom else a, b]]


def _join(data: bytes, segments: list[list[int]]) -> bytes:
    return b"".join(data[lo:hi] for lo, hi in segments)


TEXT_METHODS = ("text-sections", "byte-range")


def check_record_range(data: bytes, fmt: str, rng: dict[str, object], method: str) -> list[str]:
    """Problems with a txt / md record's byte range, re-derived from the PARENT bytes (`verify`):
    the body is on character boundaries and strands no combining mark, joiner or line feed; the
    segments are the byte-order mark (where the parent has one) plus the body; and a seeded run
    (`text-sections`) starts and ends at the start of a structural block. Empty = none."""
    body, segments = rng.get("body"), rng.get("segments")
    try:
        dec = decode_exact(data)
    except ExcerptRefused as exc:
        return [f"the parent cannot be cut ({exc.code})"]
    pair = as_pair(body)
    if pair is None:
        return ["the record's range has no body [start, end]"]
    a, b = pair
    try:
        _check_range(data, dec, a, b)
    except ExcerptRefused as exc:
        return [f"the recorded body {a}:{b} is not a legal range of the parent: {exc.detail}"]
    problems: list[str] = []
    if segments != _segments(dec, a, b):
        problems.append(
            "the recorded segments are not the parent's byte-order mark (if any) plus the body"
        )
    if method == "text-sections":
        cuts = set(cut_points(data, fmt))
        if a not in cuts or b not in cuts:
            problems.append(
                f"the recorded body {a}:{b} does not start and end at the start of a block "
                "(a seeded run is whole structural blocks)"
            )
    elif method != "byte-range":
        problems.append(f"method {method!r} is not one of {TEXT_METHODS} for a {fmt} excerpt")
    return problems


def filename(parent_sha256: str, body: tuple[int, int], fmt: str) -> str:
    return f"{parent_sha256[:16]}-b{body[0]}-{body[1]}.{fmt}"


def finish(
    *,
    data: bytes,
    fmt: str,
    parent_path: str,
    parent_sha: str,
    parent: Measurement,
    out: bytes,
    measured: Measurement,
    segments: list[list[int]],
    body: tuple[int, int],
    method: str,
    seed: str | None,
    boundaries: dict[str, str],
    cap_pe: int,
    meter: Meter,
    checks: dict[str, object],
    reported_encoding: str | None,
    min_fill: float | None,
) -> Excerpt:
    """The shared tail of every unpaged cut: enforce the cap on the measured count, run the build
    checks, and write the record."""
    sizing.require_within_cap(measured.chunk_tokens, cap_pe)
    if measured.chunk_tokens <= 0:
        raise ExcerptRefused(
            "empty-excerpt", "the range measures 0 chunk tokens: it holds no text to ingest"
        )
    if out != _join(data, segments):
        raise ExcerptRefused("build-check-failed", "the excerpt is not its recorded byte segments")
    encoding_kept = measured.encoding == parent.encoding
    if not encoding_kept:
        raise ExcerptRefused(
            "encoding-drift",
            f"the production detector reads the parent as {parent.encoding} and the excerpt as "
            f"{measured.encoding}",
        )
    subsequence = lines_subsequence(measured.lines, parent.lines)
    if not subsequence:
        raise ExcerptRefused(
            "build-check-failed",
            "the production parser does not read the excerpt as whole lines of the parent, in order",
        )
    record = ExcerptRecord(
        parent_sha256=parent_sha,
        parent_path=parent_path,
        parent_bytes=len(data),
        parent_format=fmt,
        parent_pe=sizing.pe_of_tokens(parent.chunk_tokens),
        range={"unit": "bytes", "segments": segments, "body": [body[0], body[1]]},
        method=method,
        range_rule=RANGE_RULE if seed is not None else "explicit",
        seed=seed,
        boundaries=boundaries,
        cap_pe=cap_pe,
        pe=sizing.pe_of_tokens(measured.chunk_tokens),
        pe_basis="chunk-tokens/800",
        chunk_tokens=measured.chunk_tokens,
        meter=meter.name,
        meter_fingerprint=meter.fingerprint,
        measure_source_type=meter.source_type,
        measure_language=meter.language,
        min_fill=min_fill,
        encoding=reported_encoding,
        engine=None,
        excerpt_sha256=hashlib.sha256(out).hexdigest(),
        excerpt_bytes=len(out),
        excerpt_filename=filename(parent_sha, body, fmt),
        checks={
            **checks,
            "parent_chunk_tokens": parent.chunk_tokens,
            "encoding_kept": encoding_kept,
            "lines_subsequence": subsequence,
        },
    )
    return Excerpt(data=out, record=record)


def excerpt_text(
    data: bytes,
    fmt: str,
    *,
    parent_path: str,
    meter: Meter,
    seed: str = "0",
    cap_pe: int = CAP_PE,
    byte_range: tuple[int, int] | None = None,
    min_fill: float = sizing.MIN_FILL,
) -> Excerpt:
    """One excerpt of a txt / md parent. `byte_range` (parent bytes, end exclusive) replaces the
    seeded section run with an explicit range."""
    if fmt not in ("txt", "md"):
        raise ExcerptRefused("bad-format", f"{fmt!r} is not txt or md")
    limit = sizing.cap_tokens(cap_pe)
    min_fill = sizing.check_min_fill(min_fill)
    parent_sha = hashlib.sha256(data).hexdigest()
    dec = decode_exact(data)
    if byte_range is not None:
        a, b = byte_range
        _check_range(data, dec, a, b)
        segments = _segments(dec, a, b)
        out = _join(data, segments)
        measured = meter.measure(out, fmt)
        sizing.require_within_cap(measured.chunk_tokens, cap_pe)
        return finish(
            data=data,
            fmt=fmt,
            parent_path=parent_path,
            parent_sha=parent_sha,
            cap_pe=cap_pe,
            meter=meter,
            reported_encoding=dec.reported,
            parent=meter.measure(data, fmt),
            out=out,
            measured=measured,
            segments=segments,
            body=(a, b),
            method="byte-range",
            seed=None,
            boundaries={"start": "byte", "end": "byte"},
            checks={"character_boundaries": True},
            min_fill=None,
        )
    parent = meter.measure(data, fmt)
    if parent.chunk_tokens <= limit:
        raise ExcerptRefused(
            "parent-within-cap",
            f"the parent measures {sizing.pe_of_tokens(parent.chunk_tokens)} pe, within the cap of "
            f"{cap_pe} pe: it enters whole",
        )
    units = _block_units(dec, fmt, meter)

    def build(run: Run) -> bytes:
        return _join(data, _segments(dec, units[run.start].start, units[run.end - 1].end))

    run, out, measured, rounds = sizing.fit_run(
        units,
        overhead_tokens=0,
        cap_pe=cap_pe,
        parent_sha256=parent_sha,
        seed=seed,
        build=build,
        measure=lambda b: meter.measure(b, fmt),
        min_fill=min_fill,
    )
    a, b = units[run.start].start, units[run.end - 1].end
    return finish(
        data=data,
        fmt=fmt,
        parent_path=parent_path,
        parent_sha=parent_sha,
        cap_pe=cap_pe,
        meter=meter,
        reported_encoding=dec.reported,
        min_fill=min_fill,
        parent=parent,
        out=out,
        measured=measured,
        segments=_segments(dec, a, b),
        body=(a, b),
        method="text-sections",
        seed=seed,
        boundaries={"start": run.start_boundary, "end": run.end_boundary},
        checks={
            "units": len(units),
            "run_units": [run.start, run.end],
            "estimate_tokens": run.est_tokens,
            "fit_rounds": rounds,
        },
    )
