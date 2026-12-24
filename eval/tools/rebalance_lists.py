"""Readers for the three lists the corpus rebalance adds beside the manifest (session 142, plan step H-M0.7).

* **The held-out list** (R-142-31, R-142-33, R-142-34, R-142-38): a document taken out of the corpus stays ON RECORD
  here, by its sha256, with the reason and the ruling, so that a later copy of it (under any name) is caught. Shape::

      {"kind": "km-held-out-list", "version": 1,
       "entries": [{"sha256": "<64 hex>", "reason": "<why>", "ruling": "<R-142-33 ...>",
                    "path": "<optional: where it was>", "language": "<optional>", "row": {<optional: its manifest row>}}]}

* **The protected list** (R-142-30, R-142-32): the sha256 of every keep-first document, which the 60-pe cap exempts.
  Read from the census file KEEP-FIRST.tsv (a TSV whose header names a `sha256` column), from a plain list (one sha256
  a line, blank lines and `#` lines skipped), or from a JSON list of sha256.

* **The transcript registry** (R-142-39): one row per simulated render that stays in the corpus, naming the render, its
  held-out original (whose text is the exact transcript), the declared language, the tier and the pages. Built at
  step H-M1.5b; until then the manifest tool reads the old pair registry as before and only CHECKS render rows
  against this one when it is given. Shape::

      {"kind": "km-transcript-registry", "version": 1,
       "rows": [{"render_sha256", "render_path", "original_sha256", "original_path",
                 "language_declared", "tier", "pages"}]}

Every reader refuses (ListRefused, naming the entry) rather than guessing. The files themselves are untracked local
files (docs: eval/reports/session-142/lanes/rb-manifest/HELD-OUT-AND-CANDIDATE.txt); nothing here writes.
"""

from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines

HELD_OUT_KIND = "km-held-out-list"
TRANSCRIPT_KIND = "km-transcript-registry"
LIST_VERSION = 1

#: The renderer's tier vocabulary (eval/tools/render_scan_sim.py TIERS; inlined so this reader needs no image
#: library; a test asserts the two are equal). R-142-37's "moderate" is the renderer's "medium".
TIERS: tuple[str, ...] = ("light", "medium", "heavy", "severe")
#: The tiers that count in a group's scan share (R-142-37); heavy and severe pages are reported outside it.
SHARE_TIERS: tuple[str, ...] = ("light", "medium")

_SHA = re.compile(r"^[0-9a-f]{64}$")


class ListRefused(ValueError):
    """A list file is not of the shape this reader accepts."""


def is_sha256(value: object) -> bool:
    return isinstance(value, str) and bool(_SHA.match(value))


def norm_path(value: object) -> str:
    """The form a path is compared in against the held-out list (fold r1 F4): repeated slashes and `.`/`..` parts
    collapsed, letter case folded. A path spelled another way is the same name; a refusal is the safe side."""
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return ""
    return posixpath.normpath(re.sub(r"/{2,}", "/", text)).casefold()


def norm_sha(value: object) -> str:
    """A row's sha256 as it is compared against the lists (fold r1 F4): lower case (the lists hold lower-case hex)."""
    return value.strip().lower() if isinstance(value, str) else ""


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _load_json(path: Path, kind: str) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ListRefused(f"{path}: unreadable or not JSON ({e})") from e
    if not isinstance(data, dict) or data.get("kind") != kind:
        raise ListRefused(f"{path}: kind is not {kind!r}")
    if data.get("version") != LIST_VERSION:
        raise ListRefused(f"{path}: version {data.get('version')!r} is not {LIST_VERSION}")
    return data


# --------------------------------------------------------------------------------------------- held-out list


@dataclass(frozen=True)
class HeldOutEntry:
    sha256: str
    reason: str
    ruling: str
    path: str | None = None
    language: str | None = None
    row: dict[str, Any] | None = None


@dataclass(frozen=True)
class HeldOutList:
    source: str
    entries: tuple[HeldOutEntry, ...]

    def by_sha(self) -> dict[str, HeldOutEntry]:
        return {e.sha256: e for e in self.entries}

    def by_path(self) -> dict[str, HeldOutEntry]:
        """Keyed by :func:`norm_path`: look a row up with ``by_path().get(norm_path(row_path))``."""
        return {norm_path(e.path): e for e in self.entries if e.path}


def load_held_out(path: Path) -> HeldOutList:
    data = _load_json(path, HELD_OUT_KIND)
    raw = data.get("entries")
    if not isinstance(raw, list):
        raise ListRefused(f"{path}: entries is not a list")
    out: list[HeldOutEntry] = []
    seen: set[str] = set()
    for i, e in enumerate(raw):
        where = f"{path}: entries[{i}]"
        if not isinstance(e, dict):
            raise ListRefused(f"{where} is not an object")
        sha = e.get("sha256")
        if not is_sha256(sha):
            raise ListRefused(f"{where}: sha256 {sha!r} is not 64 lower-case hex")
        assert isinstance(sha, str)
        if sha in seen:
            raise ListRefused(f"{where}: sha256 {sha[:16]} is on the list twice")
        seen.add(sha)
        for key in ("reason", "ruling"):
            if not _text(e.get(key)):
                raise ListRefused(f"{where} ({sha[:16]}): {key} is missing or blank")
        row = e.get("row")
        if row is not None and not isinstance(row, dict):
            raise ListRefused(f"{where} ({sha[:16]}): row is not an object")
        out.append(
            HeldOutEntry(
                sha256=sha,
                reason=_text(e["reason"]),
                ruling=_text(e["ruling"]),
                path=_text(e.get("path")) or None,
                language=_text(e.get("language")) or None,
                row=row,
            )
        )
    return HeldOutList(source=str(path), entries=tuple(out))


# --------------------------------------------------------------------------------------------- protected list


def load_protected(path: Path) -> frozenset[str]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise ListRefused(f"{path}: unreadable ({e})") from e
    stripped = text.lstrip()
    if stripped.startswith("["):
        try:
            items = json.loads(text)
        except ValueError as e:
            raise ListRefused(f"{path}: not JSON ({e})") from e
        bad = [x for x in items if not is_sha256(x)]
        if bad:
            raise ListRefused(
                f"{path}: {len(bad)} item(s) are not a sha256, first {str(bad[0])[:40]!r}"
            )
        return frozenset(items)
    lines = jsonl_lines(
        text
    )  # split on "\n" only (the OI-740 pin; a TSV, not JSONL, read the same way)
    col = 0
    start = 0
    if lines and ("\t" in lines[0] or lines[0].strip() == "sha256"):
        header = lines[0].split("\t")
        if "sha256" not in header:
            raise ListRefused(f"{path}: the header line names no sha256 column")
        col = header.index("sha256")
        start = 1
    out: set[str] = set()
    for n, line in enumerate(lines[start:], start=start + 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cells = line.split("\t")
        value = cells[col].strip() if col < len(cells) else ""
        if not is_sha256(value):
            raise ListRefused(f"{path}: line {n} carries no sha256 in column {col + 1}")
        out.add(value)
    return frozenset(out)


# --------------------------------------------------------------------------------------------- transcript registry


@dataclass(frozen=True)
class TranscriptRow:
    render_sha256: str
    render_path: str
    original_sha256: str
    original_path: str
    language_declared: str
    tier: str
    pages: int


def load_transcript_registry(path: Path) -> tuple[TranscriptRow, ...]:
    data = _load_json(path, TRANSCRIPT_KIND)
    raw = data.get("rows")
    if not isinstance(raw, list):
        raise ListRefused(f"{path}: rows is not a list")
    out: list[TranscriptRow] = []
    seen: set[str] = set()
    for i, r in enumerate(raw):
        where = f"{path}: rows[{i}]"
        if not isinstance(r, dict):
            raise ListRefused(f"{where} is not an object")
        for key in ("render_sha256", "original_sha256"):
            if not is_sha256(r.get(key)):
                raise ListRefused(f"{where}: {key} is not 64 lower-case hex")
        for key in ("render_path", "original_path", "language_declared"):
            if not _text(r.get(key)):
                raise ListRefused(f"{where}: {key} is missing or blank")
        if r["render_sha256"] == r["original_sha256"]:
            raise ListRefused(f"{where}: the render is its own original")
        if r["render_sha256"] in seen:
            raise ListRefused(f"{where}: render {r['render_sha256'][:16]} is registered twice")
        seen.add(r["render_sha256"])
        if r.get("tier") not in TIERS:
            raise ListRefused(
                f"{where}: tier {r.get('tier')!r} is not one of the renderer's {TIERS}"
            )
        pages = r.get("pages")
        if not isinstance(pages, int) or isinstance(pages, bool) or pages < 1:
            raise ListRefused(f"{where}: pages {pages!r} is not a positive whole number")
        out.append(
            TranscriptRow(
                render_sha256=r["render_sha256"],
                render_path=_text(r["render_path"]),
                original_sha256=r["original_sha256"],
                original_path=_text(r["original_path"]),
                language_declared=_text(r["language_declared"]),
                tier=r["tier"],
                pages=pages,
            )
        )
    return tuple(out)
