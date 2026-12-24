"""Small shared helpers of the trial kit: hashes, the local-only door, write-once files, JSON lines, the script check."""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any


class Refused(RuntimeError):
    """A registered refusal: the step stops and returns to the controller (nothing half-written is read)."""


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha_text(s: str) -> str:
    return sha_bytes(s.encode("utf-8"))


def sha_file(p: Path | str) -> str:
    return sha_bytes(Path(p).read_bytes())


def hkey(*parts: str) -> str:
    """sha256 of the parts joined by ``|`` (the card's order, item, list and sweep keys)."""
    return sha_text("|".join(parts))


def canonical_json(obj: Any) -> str:
    """One canonical serialisation: sorted keys, no whitespace, UTF-8 kept (C1: key order and whitespace irrelevant)."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def dump_jsonl(rows: Iterable[Any]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)


def read_jsonl(p: Path) -> list[Any]:
    """Split on the line feed ONLY (a passage may hold U+2028 / U+0085); a leading byte-order mark is dropped."""
    return [
        json.loads(ln) for ln in Path(p).read_text(encoding="utf-8-sig").split("\n") if ln.strip()
    ]


def local_only(p: Path) -> Path:
    """A text-bearing path: under a ``local-only`` directory and OUTSIDE every git checkout (the run root is
    /home/user/km-runs/...; LANE.09, LANE.17 cannot take it)."""
    p = Path(p).absolute()
    if "local-only" not in p.parts:
        raise Refused(f"{p.name}: a text-bearing file goes under a local-only/ directory (LANE.09)")
    if any((d / ".git").exists() for d in p.parents):
        raise Refused(f"{p}: a text-bearing file of the trial is written outside every checkout")
    return p


def counts_path(p: Path) -> Path:
    """A counts file: never under local-only/ (it is landed by the controller), never inside a checkout."""
    p = Path(p).absolute()
    if "local-only" in p.parts:
        raise Refused(f"{p.name}: a counts file never sits under local-only/")
    return p


def excl_write(p: Path, text: str) -> None:
    """Write once: a staged or frozen file is never re-cut."""
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def write_counts(p: Path, lines: Sequence[str]) -> str:
    """A counts file (overwritten: a printer re-runs); returns its sha256."""
    p = counts_path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(ln + "\n" for ln in lines)
    p.write_text(body, encoding="utf-8")
    return sha_text(body)


_LATIN_LETTER = re.compile(r"[A-Za-zÀ-ɏ]")


def latin_script(text: str, share: float = 0.9) -> bool:
    """Q2's script check (a code check on letters, no language model; review C.3 gives it a number): at least three
    Latin letters and at least ``share`` of all the question's letters Latin, so a quoted foreign name passes and a
    question written in another script does not."""
    letters = [c for c in text if unicodedata.category(c).startswith("L")]
    lat = sum(1 for c in letters if _LATIN_LETTER.match(c))
    return lat >= 3 and lat >= share * len(letters)


def is_han(text: str) -> bool:
    letters = [c for c in text if unicodedata.category(c).startswith("L")]
    return bool(letters) and all("㐀" <= c <= "鿿" or "豈" <= c <= "﫿" for c in letters)
