"""Paths, pins, doors and small helpers of the E2f two-read label kit (CARD-E2F r2). No model, no database."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

REPO = Path(__file__).resolve().parents[3]
KIT_DIR = Path(__file__).resolve().parent
CARD_REL = "eval/reports/session-146/research/E2f-floor-reread/CARD-E2F-r2.txt"
RUBRIC_LABEL_REL = "eval/reports/session-112/lanes/cal/kit/rubric-cal-label.txt"
RUBRIC_ADJ_REL = "eval/reports/session-113/lanes/cal/kit/rubric-cal-adjudicate.txt"
RUBRIC_SHA: dict[str, str] = {
    RUBRIC_LABEL_REL: "d0dbbb1e8d8ea40409fa12f260ac633e8cc3a98306ea85454cbaabde27766daa",
    RUBRIC_ADJ_REL: "d109446cf8e59be63ff3876f46285e8f25e109ade83a1ef4c890e00845a831cd",
}
ROUND_AUDIT_REL = "scripts/fa/gold/round_audit.py"
AGENT = "e2f-floor-labeller-opus"
AGENT_MODEL = "claude-opus-5-5"  # LANE.16
AGENT_FORK = KIT_DIR / "agents" / f"{AGENT}.md"
PIN_RE = re.compile(r"^PIN (\S+) sha256 ([0-9a-f]{64})$", re.M)
#: the PIN names the kit computes and the tag door checks (the card may carry other PIN lines, not the kit's)
KIT_PIN_NAMES: tuple[str, ...] = (
    "e2fkit-tools",
    "cal-label-kit",
    "e2f-kit-registry",
    "e2f-kit-shards",
    "e2f-agent-fork",
    "e2f-rubric-label",
    "e2f-rubric-adjudicate",
)


class Refused(RuntimeError):
    """A registered refusal: the step stops and returns to the controller (exit 4)."""


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha_file(p: Path | str) -> str:
    return sha_bytes(Path(p).read_bytes())


def read_jsonl(p: Path) -> list[dict[str, Any]]:
    """Every non-blank row, split on LF only (km.common.jsonl, OI-740: a passage may hold U+2028 / U+0085 raw)."""
    from km.common.jsonl import read_jsonl as _read

    return list(_read(p))


def jsonl_text(rows: Iterable[Mapping[str, Any]]) -> str:
    """The cal_label_kit shard line form (json.dumps, ensure_ascii False), one record a line."""
    return "".join(json.dumps(dict(x), ensure_ascii=False) + "\n" for x in rows)


def local_only(p: Path) -> Path:
    """A text- or id-bearing path must sit under a local-only/ directory (LANE.09)."""
    if "local-only" not in p.parts:
        raise Refused(f"{p} carries text or ids: it must sit under a local-only/ directory")
    return p


def excl_write(p: Path, text: str) -> None:
    """Write once: a staged file is never re-cut."""
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("x", encoding="utf-8") as fh:
        fh.write(text)


def rubric(rel: str) -> Path:
    """A rubric at its tracked path, refused when its bytes are not the pinned ones (the s113 rubrics, unchanged)."""
    p = REPO / rel
    if rel not in RUBRIC_SHA or not p.is_file() or sha_file(p) != RUBRIC_SHA[rel]:
        raise Refused(f"{rel}: not the pinned rubric")
    return p


def kit_sha() -> str:
    """One sha256 over the kit's own files (name and bytes), for the card's PIN line."""
    h = hashlib.sha256()
    for p in sorted(KIT_DIR.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(p.relative_to(KIT_DIR).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def round_audit() -> ModuleType:
    """scripts/fa/gold/round_audit.py (the per-shard transcript audit, LANE.04) loaded from its tracked path."""
    name = "_e2fkit_round_audit"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO / ROUND_AUDIT_REL)
    if spec is None or spec.loader is None:
        raise Refused(f"{ROUND_AUDIT_REL} cannot be loaded")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def kit_paths(run: Path) -> dict[str, Path]:
    """Where the ONE cal_label_kit build of the run root sits (card section 6 step 1)."""
    run = run.resolve()
    return {
        "shards": run / "local-only" / "kit" / "shards",
        "registry": run / "local-only" / "kit-registry" / "registry.json",
        "report": run / "kit" / "kit-report.json",
    }


def shards_sha(shard_dir: Path) -> str:
    files = sorted(shard_dir.glob("shard-*.jsonl"))
    return sha_bytes("".join(f"{p.name} {sha_file(p)}\n" for p in files).encode())


def pin_values(run: Path) -> dict[str, str]:
    """What each kit-owned PIN line of the card must equal, computed from the files."""
    kp = kit_paths(run)
    return {
        "e2fkit-tools": kit_sha(),
        "cal-label-kit": sha_file(REPO / "eval" / "tools" / "cal_label_kit.py"),
        "e2f-kit-registry": sha_file(kp["registry"]),
        "e2f-kit-shards": shards_sha(kp["shards"]),
        "e2f-agent-fork": sha_file(AGENT_FORK),
        "e2f-rubric-label": sha_file(rubric(RUBRIC_LABEL_REL)),
        "e2f-rubric-adjudicate": sha_file(rubric(RUBRIC_ADJ_REL)),
    }


def card_pins(text: str) -> dict[str, str]:
    return dict(PIN_RE.findall(text))


def pin_problems(card_text: str, run: Path) -> list[str]:
    pins = card_pins(card_text)
    want = pin_values(run)
    out = [f"PIN {k}: missing from the card" for k in KIT_PIN_NAMES if k not in pins]
    out += [
        f"PIN {k}: the card's value differs from the files"
        for k in KIT_PIN_NAMES
        if k in pins and pins[k] != want[k]
    ]
    return out


def is_rehearsal(run: Path) -> bool:
    """A rehearsal root (synthesized reader outputs, never dispatched) sits under local-only/rehearsal*/."""
    parts = run.resolve().parts
    return "local-only" in parts and any(p.startswith("rehearsal") for p in parts)


def door(run: Path, tag: str | None) -> None:
    """THE TAG DOOR (EVAL.14; card section 6 step 3): no label shard is staged before the PREREG tag holds the card
    byte-equal to the checkout's, and every kit-owned PIN line equals its file. A rehearsal root skips it."""
    if is_rehearsal(run):
        return
    if not tag:
        raise Refused(
            "a real run root needs --tag (the PREREG tag): no label step before it (EVAL.14)"
        )
    r = subprocess.run(
        ["git", "-C", str(REPO), "show", f"refs/tags/{tag}:{CARD_REL}"],
        capture_output=True,
        check=False,
    )
    if r.returncode != 0:
        raise Refused(f"PREREG tag {tag!r} does not exist or does not hold {CARD_REL}")
    if r.stdout != (REPO / CARD_REL).read_bytes():
        raise Refused("the checkout's card is not the tag's card")
    bad = pin_problems(r.stdout.decode("utf-8"), run)
    if bad:
        raise Refused("; ".join(bad))
