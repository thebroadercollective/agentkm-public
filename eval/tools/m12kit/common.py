"""M12 KIT common helpers (XB2-ORCH; CONTRACT-S3A section 2): the Refused class, the kit's fixed paths, the LANE.09
guard, seeded ids and small I/O. Every builder imports this module; none edits it (the orchestrator owns it)."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines

LANE = Path(__file__).resolve().parents[3]
TOOLS = LANE / "eval" / "tools"
RULES = TOOLS / "xprompt" / "rules" / "xp-rules.json"

XB2 = Path("/home/user/km-runs/s146/xb2")
#: the Leg R manifest of record (b8390a3f) and the M12 draw of record (6fb3afaa): read only, pinned in pins.py
MANIFEST = XB2 / "legr" / "local-only" / "LEGR-MANIFEST.json"
DRAW = XB2 / "m12" / "local-only" / "m12-draw.json"
#: the runs of record M12 pools (card 7.1: T1 and X; T2 is not pooled)
RUN_T1 = (
    XB2 / "s1-20261208T014802Z" / "R" / "out" / "local-only" / "R-T1" / "20261208T020533Z-4bdb99-T1"
)
RUN_X = (
    XB2 / "s1-20261208T014802Z" / "R" / "out" / "local-only" / "R-X" / "20261208T020533Z-4bdb99-X"
)
#: S2 of record (its verdict.json reads PROCEED; the S3 stage reads that word)
S2_VERDICT = XB2 / "s2-20261208T054505Z" / "local-only" / "a" / "verdict.json"
#: the pinned S3 door's material and its tagged output (the kit door re-reads these lines through the kit)
DOOR_PLAN = XB2 / "x4" / "local-only" / "plan.json"
DOOR_TXT = XB2 / "s3door-r4" / "s3-door.txt"
#: the real round's run root (text under RUN/local-only) and where rehearsals go
RUN = XB2 / "m12kit" / "run"
REHEARSALS = Path("/home/user/km-runs/s146/xb2s3a/rehearsal")
#: a file in a run root that marks it a rehearsal (synthesized outputs; the audit is skipped there, nothing else)
REHEARSAL_MARK = "REHEARSAL"
#: the controller's GO for real label waves: a file in the REAL run root naming the D-row (no file: every real stage
#: verb refuses; CONTRACT-S3A section 5 G0)
GO_FILE = "GO-LABELS.txt"


class Refused(RuntimeError):
    """A door refused: nothing was written (the CLI prints it on stderr and exits 2)."""


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha_file(p: Path | str) -> str:
    return sha_bytes(Path(p).read_bytes())


def sha_text(s: str) -> str:
    return sha_bytes(s.encode("utf-8"))


def h(*parts: object) -> str:
    """The kit's seeded key (attrlabel.lib.h's form: sha256 over the parts joined by U+001F)."""
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def is_rehearsal(run_root: Path) -> bool:
    return (Path(run_root) / REHEARSAL_MARK).is_file()


def local_only(run_root: Path) -> Path:
    """<run_root>/local-only, made 0700 if absent; refuses a symlinked or group/other-readable one (LANE.09)."""
    lo = Path(run_root) / "local-only"
    if lo.is_symlink():
        raise Refused(f"{lo} is a symlink (LANE.09)")
    if not lo.exists():
        lo.mkdir(mode=0o700, parents=True)
    if (lo.stat().st_mode & 0o077) != 0:
        raise Refused(f"{lo} is readable by group or other (LANE.09: 0700)")
    return lo


def read_json(p: Path | str) -> Any:
    return json.loads(Path(p).read_text(encoding="utf-8"))


def dumps(obj: Any) -> str:
    """The kit's one JSON form: sorted keys, two-space indent, UTF-8 kept, a final newline (byte-deterministic)."""
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def write_json(p: Path | str, obj: Any) -> str:
    """Write atomically (temp file + rename); returns the file's sha256."""
    return write_text(p, dumps(obj))


def write_text(p: Path | str, text: str) -> str:
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)
    return sha_text(text)


def read_jsonl(p: Path | str) -> list[Any]:
    return [
        json.loads(ln) for ln in jsonl_lines(Path(p).read_text(encoding="utf-8")) if ln.strip()
    ]  # OI-740


def dump_jsonl(rows: Iterable[Any]) -> str:
    return "".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in rows)


def write_jsonl(p: Path | str, rows: Iterable[Any]) -> str:
    return write_text(p, dump_jsonl(rows))


def write_once(p: Path | str, text: str) -> str:
    """Refuses an existing file (a frozen artefact is written once)."""
    p = Path(p)
    if p.exists():
        raise Refused(f"{p.name} exists: written once")
    return write_text(p, text)
