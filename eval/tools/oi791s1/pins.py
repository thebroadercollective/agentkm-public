"""Pins and doors of the S1 run kit.

The card's files are loaded from their tracked path and refused when their bytes moved: a change to one of them is a
new revision of the card with its own review (card section 6), never something a run picks up by accident."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import runpy
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

REPO = Path(__file__).resolve().parents[3]
KIT_DIR = Path(__file__).resolve().parent
LANE_REL = "eval/reports/session-145/lanes/s145-oi791"
CARD_REL = f"{LANE_REL}/card-s1"
CARD = f"{LANE_REL}/CARD-OI791A-S1.txt"
RUBRIC_READ = "eval/packs/retrieval-silver/rubric-pass1-oi341x.md"
RUBRIC_DOC = "prompts/eval/claimvalue-authoring-v1.md"
RUBRIC_SUBJ = "scripts/d3/round12/rubric-author-v1.txt"

#: sha256 of every file the kit takes from outside itself. The card's sha is the one the six review lines stand on.
PINS: dict[str, str] = {
    CARD: "47505fbd3d2d8e7e48ef95235dd2115af29f5c0767fb776bd66b0ca7c7727204",
    f"{CARD_REL}/s1_rule.py": "868498dcd9de85f8e29dd17e357fb30529c8788aa38f8df6135cc4e35e006ca8",
    f"{CARD_REL}/s1_quote.py": "829049ce1d79158c5321dc135b1e13a59c5043b4f3eb6d35652b9a8f11eeea41",
    f"{CARD_REL}/c2_items.py": "7cd8d1fa56ed077c1e582403012b23c9892126e458872a4b836c83f7a05fb0b5",
    f"{CARD_REL}/carry.py": "a589decdad05898a77076d3eae7ac241baa816f6b261edceda0d87a8920a9c53",
    f"{CARD_REL}/c4_model.py": "65c4d8c36002e0d3f5fe8f28b556b2c96e7549d682081ce70a95144f67917bec",
    f"{CARD_REL}/c4_power.py": "f3e5d2886b9d800a304d8ba610d0d82d7b4fd715d6e5209d17fa4cf2a7a9741f",
    f"{CARD_REL}/cost.py": "d1ef475e9b6d9756c6e38b5451340d806eed1e9b934d778ff9882e4edac1709d",
    f"{CARD_REL}/probes/c4-sim.out": "1610ba6a27a7d563a5c72e31b6d4ea925c6a24fecb624d311e6ad4d61fb55c06",
    f"{CARD_REL}/probes/set-volumes.json": "f1b030fe3ef286215022d40e5181ddd2e93829dda964f7744d31fea2e6a78005",
    RUBRIC_READ: "e2a964d10adebb4d416ec261a0fca9a2c21709322abb0df708053689f2176f12",
    RUBRIC_DOC: "58714a86262b0140c10c8f7bdd68daa2562481e786bb2e29409b0b652962ffbb",
    RUBRIC_SUBJ: "651201d2952d41430908002bbb7c7499bc5b56139a482b1359619c4f55129510",
    "scripts/d3/r12_lib.py": "09493729f37be3b8a0ca7ca1f53495b9b1e8411a0cf45f6fa27e0c2158e07c97",
    "scripts/d3/r12_kit.py": "af40f904a7a32e775c43bd60811004f667ee28dd41c0cbf137a0626ac70935ee",
    # re-pinned for R-147-300 (the model allowlist only)
    "scripts/fa/gold/round_audit.py": "d7a3ad6b9ec89e00a6d9b7ebe828e06df0c80672953f17e65178a8154aaeabaa",
    "scripts/oi603/card/rater_kit.py": "91a18d2ee3032612286bf39ba5f21e4cbdd9c156f31052eda8292d8bfffb59f2",
    "eval/reports/session-136/a1main/kit/a1mn_kit.py": "323ddd0eefdc2e4a892a8155dae0b5e9c1e88872cd8509d1438a6d0f90330aca",
    "eval/reports/session-136/a1refresh/kit/a1rf_kit.py": "83fe1df8b9a9fc109d377dc559a6cfe6b51ddb37446f9648693ab0b44215acc0",
    "eval/reports/session-136/lanes/g3l1/kit/l1_kit.py": "fd6d0c3f1caabd51da780faac1735b76c70a3a316959ac19760434fbb3dae25c",
}

#: the three agent types the round uses (forks installed by the controller, LANE.05), their source type and its sha256
AGENTS: dict[str, tuple[str, str, str]] = {
    "doc-author": (
        "oi791-doc-author-opus",
        "a3-author-opus",
        "9575474761cc4fc5495ec3f127895015e12521a256638ab0f05744d14b87a92a",
    ),
    "subj-author": (
        "oi791-broad-author-opus",
        "r12-broad-author-opus",
        "aca1325d4a544e1e505abf264759a82181a3f036ed59c243db1cd62af97feb9e",
    ),
    "reader": (
        "oi791-s1-rater-opus",
        "oi744-rater-opus",
        "c26742165644cc703e18ccca5ef1f43373ae8b604dfbd0684a405d7f91c78f87",
    ),
}
AGENT_MODEL = "claude-opus-5-5"  # LANE.16

PLANNED = {"DOC": 130, "SUBJ": 40}
WITH_BLOCK = {"DOC": 250, "SUBJ": 80}
N_NC = 6


class Refused(RuntimeError):
    """A registered refusal: the step stops and returns to the controller."""


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha_file(p: Path | str) -> str:
    return sha_bytes(Path(p).read_bytes())


def pinned(rel: str) -> Path:
    """The tracked file at ``rel``, refused when its bytes are not the pinned ones."""
    p = REPO / rel
    if rel not in PINS:
        raise Refused(f"{rel} is not a pinned file of the kit")
    if not p.is_file() or sha_file(p) != PINS[rel]:
        raise Refused(
            f"{rel}: bytes differ from the pinned sha256 (a change is a new card revision)"
        )
    return p


def check_pins() -> list[str]:
    out = []
    for rel, want in sorted(PINS.items()):
        p = REPO / rel
        if not p.is_file():
            out.append(f"{rel}: missing")
        elif sha_file(p) != want:
            out.append(f"{rel}: sha256 differs")
    return out


def kit_sha() -> str:
    """One sha256 over the kit's own tracked files (name and bytes), for the PREREG tag."""
    h = hashlib.sha256()
    for p in sorted(KIT_DIR.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(p.relative_to(KIT_DIR).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def _import_roots() -> None:
    for d in (REPO / "src", REPO / "eval" / "tools"):
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))


def load(rel: str, name: str | None = None) -> Any:
    """A pinned Python file loaded from its tracked path under ``name`` (once)."""
    name = name or ("oi791s1_pin_" + Path(rel).stem)
    if name in sys.modules:
        return sys.modules[name]
    path = pinned(rel)
    _import_roots()
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise Refused(f"{rel} cannot be loaded")
    mod: ModuleType = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return mod


def rule() -> Any:
    return load(f"{CARD_REL}/s1_rule.py", "s1_rule")


def quote() -> Any:
    return load(f"{CARD_REL}/s1_quote.py")


def c2() -> Any:
    """The set builder's first form. It reads the checkout root from the environment (LANE) at import: the name is
    set to THIS checkout for the import only and then put back."""
    name = "oi791s1_pin_c2_items"
    if name in sys.modules:
        return sys.modules[name]
    before = os.environ.get("LANE")
    os.environ["LANE"] = str(REPO)
    try:
        return load(f"{CARD_REL}/c2_items.py", name)
    finally:
        if before is None:
            os.environ.pop("LANE", None)
        else:
            os.environ["LANE"] = before


def run_pinned(rel: str, args: Sequence[str], *, cwd: Path | None = None) -> str:
    """A pinned script run as its own process (never imported); its stdout. A non-zero exit refuses."""
    path = pinned(rel)
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(REPO / "src"), str(REPO / "eval/tools")]),
    }
    r = subprocess.run(
        [sys.executable, str(path), *args],
        cwd=str(cwd or path.parent),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        raise Refused(f"{Path(rel).name} exited {r.returncode}: {r.stderr.strip()[-300:]}")
    return r.stdout


def cost_ns(volumes: Path, n_doc: int, n_subj: int) -> dict[str, Any]:
    """cost.py's own names (plan, tok, UNIT, M0 ...) on a volumes file: the card's arithmetic, never a retyped copy."""
    path = pinned(f"{CARD_REL}/cost.py")
    argv = sys.argv
    sys.argv = [str(path), str(volumes), str(REPO / LANE_REL), str(n_doc), str(n_subj)]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return runpy.run_path(str(path))
    finally:
        sys.argv = argv


def local_only(p: Path) -> Path:
    """A text-bearing path: it must sit under a ``local-only`` directory, and git must ignore it inside a checkout."""
    p = p.resolve()
    if "local-only" not in p.parts:
        raise Refused(f"{p.name}: a text-bearing file goes under a local-only/ directory (LANE.09)")
    top = next((d for d in p.parents if (d / ".git").exists()), None)
    if top is not None:
        r = subprocess.run(
            ["git", "-C", str(top), "check-ignore", "-q", str(p)], capture_output=True, check=False
        )
        if r.returncode != 0:
            raise Refused(f"{p}: git does not ignore this local-only path")
    return p


def run_root(p: Path) -> Path:
    """A round's run root: inside a checkout, where git ignores its local-only/ (the round-12 seeds step, which the
    SUBJ authoring runs unchanged, refuses anywhere else)."""
    p = p.resolve()
    if not any((d / ".git").exists() for d in (p, *p.parents)):
        raise Refused(
            f"{p}: the run root must sit inside a checkout, under eval/reports/ (git-ignored local-only/)"
        )
    local_only(p / "local-only" / "probe")
    return p


def excl_write(p: Path, text: str) -> None:
    """Write once: a staged or frozen file is never re-cut."""
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def read_jsonl(p: Path) -> list[Any]:
    # split on the line feed ONLY: a passage may hold U+2028, U+0085 or a form feed, which str.splitlines() cuts at
    # utf-8-sig: an agent's output that leads with a byte-order mark keeps its first record
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8-sig").split("\n") if ln.strip()]


def dump_jsonl(rows: Sequence[Any]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)


def write_json(p: Path, obj: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8"
    )
