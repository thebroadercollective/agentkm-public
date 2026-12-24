"""Canonical-text spanmap — the provenance backbone (addendum majors #2, #11).

The normalize stage writes, per document, a canonical UTF-8 text file plus a spanmap that
ties every canonical-text offset back to its (page, raw source offset). All chunk/claim
char_start/char_end are CANONICAL-text offsets; the spanmap is what lets a canonical span be
resolved to the exact raw span for deterministic provenance verification.

Storage (major #2): /srv/km/derived/canon/<sha256>.txt and <sha256>.spanmap.json, written
atomically, integrity-stamped by documents.canon_sha256. This module is the read/write
helper; the normalize stage (Wave 3) produces the segments.
"""

from __future__ import annotations

import json
import os
import tempfile
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Segment:
    """A contiguous canonical range [canon_start, canon_end) mapped to a raw source range.

    The mapping is affine within a segment: raw_offset = raw_start + (canon_pos - canon_start).
    """

    canon_start: int
    canon_end: int
    page: int
    raw_start: int


@dataclass(frozen=True)
class SpanMap:
    """Immutable, validated map. Accepts any iterable of segments; stores them sorted as a
    tuple. Construction REJECTS empty/inverted segments and any overlap (including duplicate
    starts): a silently-accepted overlap would resolve to wrong raw spans — provenance
    corruption, not an error the caller could notice (invariant: provenance is verified
    deterministically). Gaps between segments are legal (resolve() raises inside them)."""

    sha256: str
    segments: tuple[Segment, ...]
    #: bisect index over `segments` canon_start, rebuilt by __post_init__ on every
    #: construction. Derived state, so it is out of init/repr/eq/hash entirely — two
    #: SpanMaps with equal segments must stay equal (and hashable).
    _starts: tuple[int, ...] = field(init=False, repr=False, compare=False, default=())

    def __post_init__(self) -> None:
        segs = tuple(sorted(self.segments, key=lambda s: s.canon_start))
        for s in segs:
            if s.canon_end <= s.canon_start:
                raise ValueError(f"empty or inverted segment [{s.canon_start},{s.canon_end})")
        for prev, cur in zip(segs, segs[1:], strict=False):
            if cur.canon_start < prev.canon_end:
                raise ValueError(
                    f"segments overlap: [{prev.canon_start},{prev.canon_end}) and "
                    f"[{cur.canon_start},{cur.canon_end})"
                )
        object.__setattr__(self, "segments", segs)
        object.__setattr__(self, "_starts", tuple(s.canon_start for s in segs))

    def resolve(self, canon_pos: int) -> tuple[int, int]:
        """Map a canonical offset to (page, raw_offset). Raises if outside all segments."""
        idx = bisect_right(self._starts, canon_pos) - 1
        if idx < 0:
            raise ValueError(f"canon_pos {canon_pos} precedes the first segment")
        seg = self.segments[idx]
        if not (seg.canon_start <= canon_pos < seg.canon_end):
            raise ValueError(f"canon_pos {canon_pos} falls in a gap between segments")
        return seg.page, seg.raw_start + (canon_pos - seg.canon_start)

    def to_json(self) -> str:
        return json.dumps(
            {
                "sha256": self.sha256,
                "segments": [
                    {
                        "canon_start": s.canon_start,
                        "canon_end": s.canon_end,
                        "page": s.page,
                        "raw_start": s.raw_start,
                    }
                    for s in self.segments
                ],
            },
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, data: str) -> SpanMap:
        obj = json.loads(data)
        return cls(
            sha256=obj["sha256"],
            segments=tuple(Segment(**s) for s in obj["segments"]),
        )


def _atomic_write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        # mkstemp creates 0600; give the artifact the normal umask-derived mode so a future
        # service-user split (api vs workers) can still read canon artifacts.
        umask = os.umask(0)
        os.umask(umask)
        os.fchmod(fd, 0o666 & ~umask)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def canon_paths(derived_dir: Path, sha256: str) -> tuple[Path, Path]:
    base = Path(derived_dir) / "canon"
    return base / f"{sha256}.txt", base / f"{sha256}.spanmap.json"


def write_canon(derived_dir: Path, sha256: str, text: str, spanmap: SpanMap) -> None:
    txt_path, map_path = canon_paths(derived_dir, sha256)
    _atomic_write(txt_path, text)
    _atomic_write(map_path, spanmap.to_json())


def read_canon_text(derived_dir: Path, sha256: str) -> str:
    """The canonical text EXACTLY as :func:`write_canon` wrote it — the frame every spanmap,
    chunk and claim offset indexes.

    Never ``Path.read_text``: it opens in universal-newline mode, folding ``\\r\\n`` to ``\\n``
    and a lone ``\\r`` to ``\\n``, so after the first ``\\r\\n`` every offset slides left by one
    against the spanmap (F-s128-3: a chunk boundary landed in a page-separator gap)."""
    txt_path, _ = canon_paths(derived_dir, sha256)
    return read_canon_file(txt_path)


def read_canon_file(txt_path: Path) -> str:
    """:func:`read_canon_text` for a caller that already holds the canon ``.txt`` path."""
    return Path(txt_path).read_bytes().decode("utf-8")


def read_spanmap(derived_dir: Path, sha256: str) -> SpanMap:
    _, map_path = canon_paths(derived_dir, sha256)
    return SpanMap.from_json(map_path.read_text(encoding="utf-8"))
