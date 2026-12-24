"""M12 KIT doors and staging (B3; CONTRACT-S3A sections 5 and 6): G0 GO, G1 PINS, G2 MATERIAL, the G3 check, G4
READER, G5 SPEND (B2's meter door, read before every wave), G6's hold, G7 SIZE; and the verbs that run them around
B1's and B2's functions: freeze, rubric, stage (canary, main, third, re-issue), collect, meter, consolidate, size.

Every door refuses BEFORE anything is written and names itself (``Refused("G<k> ...")``); a STOP that wrote an owner
question (or met a stop rule) is ``Stop`` (the CLI exits 3). A wave is planned by B1 WITHOUT writing
(``render.plan``), metered by G5, and only then rendered (``render.render``) and recorded in state.json. Counts and
words only on every line (LANE.09).

THE SEAM TO B1 / B2 (``Kit``): the other builders' modules, by the names of CONTRACT-S3A sections 4 and 6, imported
when first used; tests inject stand-ins with the same function names.

Rule IDs: LANE.04 (the reader type: Read, Write; the audit), LANE.05 (prompt files), LANE.09 (local-only), LANE.14
(measured bytes, canaries first), LANE.16 (Opus readers), EVAL.10 (no reading switches anything), OWN.01 (one owner
line).
"""

from __future__ import annotations

import importlib
import math
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from m12kit import common as K
from m12kit import state as ST

#: the controller's KIT TAG: a real stage verb runs only at that commit (G0)
KIT_TAG = "m-xb2-s3a-kit"
#: the PREREG of record (G1): the tag, the file at the tag, its sha256 (PREREG-xc2-r4 R11.7; owner GO R-146-41)
PREREG_TAG = "m-prereg-xc2-r4"
PREREG_PATH = "eval/reports/session-146/xprompt/card/PREREG-xc2-r4.txt"
PREREG_SHA256 = "486112c22640afdaf0109fc9d41f160668ecf94b41b6e5351e273bc93ebfdca9"
MAIN_REPO = Path("/home/user/source/agentkm")
#: the material of record (PREREG-xc2-r4 R8: the Leg R manifest and the M12 draw; S2 of record, word PROCEED)
DRAW_SHA256 = "6fb3afaaa8fa1a6043eb6fba30b4a56b824e4460268fb9ae8e2aa0bf4b4c726f"
MANIFEST_SHA256 = "b8390a3f3053d953c2d96662cab6405fa067f48b37c505e85dc60b3493e37253"
S2_SHA256 = "f94f471267e99adae23ee5f381ee37ff8aabf3302ec9927fb3c31d05fa0d4e9e"
S2_WORD = "PROCEED"
#: the reader type (G4; LANE.04, LANE.16)
READER_TYPE = "m12-rows-labeller-opus"
READER_INSTALLED = MAIN_REPO / ".claude" / "agents" / f"{READER_TYPE}.md"
READER_KIT = K.LANE / "eval" / "tools" / "m12kit" / "agents" / f"{READER_TYPE}.md"
READER_TOOLS = ("Read", "Write")
READER_MODEL = "claude-opus-5-6"
UNITS_SCHEMA = "xp-m12kit-units/1"
KIT_SEED = "xb2-m12kit-1"
FROZEN_FILES = ("units.json", "plants.json", "rubric-m12.txt")
#: a rehearsal root's material (written by rehearse.py; the real root reads common's constants)
REHEARSAL_MATERIAL = "rehearsal-material.json"
REHEARSAL_MATERIAL_SCHEMA = "xp-m12kit-rehearsal-material/1"
#: the meter verb's record of the billed tokens so far (B2's meter.record_wave name; G5 reads it)
SPENT_RECORD = "spent"
#: G7's record (F-M1: n fixed after the canary, bound to canary.json's sha; F-m2: the remaining projection at n)
SIZE_FILE = "size.json"
SIZE_SCHEMA = "xp-m12kit-size/1"
SIZE_FIGURES = ("n", "canary_billed", "projection_remaining", "m12_total", "prior", "staged_total")
#: A-19: the canary's G5 projection before anything is measured: the pinned oi791s1 meter's planning form (billed = m x
#: its text tokens of the shard bytes) with m = the GQ3 ROWS round's MEASURED m (gq3-kit/meter-final.out "METER m ROWS
#: 7.10"; same reader family and rubric)
CANARY_ASSUMED_M = 7.10
CANARY_ASSUMED_WORD = "ASSUMED (GQ3 ROWS measured m 7.10)"
#: A-18: every rehearsal output carries it (G1 and G3 are the real root's)
REHEARSAL_NOTE = "NOT OF RECORD: rehearsal (G1 / G3 not applied)"
D_ROW = re.compile(r"\bD-\d{3,5}\b")


class Stop(K.Refused):
    """A STOP that wrote an owner question or reached a stop rule (the CLI exits 3)."""


# ================================================================================================== probes and seams
@dataclass
class GitProbe:
    """Read-only repository probes (the doors' only git reads; tests inject their own)."""

    head: Callable[[], str]
    tag_commit: Callable[[str], str | None]
    tree_dirty: Callable[[], int]
    show: Callable[[str, str], bytes | None]


def _git(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=False)


def git_probe() -> GitProbe:
    def head() -> str:
        res = _git(["rev-parse", "HEAD"], K.LANE)
        h = res.stdout.decode().strip()
        if res.returncode != 0 or len(h) != 40:
            raise K.Refused("the lane HEAD is not readable (git rev-parse HEAD)")
        return h

    def tag_commit(tag: str) -> str | None:
        res = _git(["rev-parse", "--verify", "-q", f"{tag}^{{commit}}"], K.LANE)
        h = res.stdout.decode().strip()
        return h if res.returncode == 0 and len(h) == 40 else None

    def tree_dirty() -> int:
        res = _git(["status", "--porcelain", "--untracked-files=no"], K.LANE)
        if res.returncode != 0:
            return -1
        return len([ln for ln in res.stdout.decode().splitlines() if ln.strip()])

    def show(rev: str, rel: str) -> bytes | None:
        res = _git(["show", f"{rev}:{rel}"], MAIN_REPO)
        return res.stdout if res.returncode == 0 else None

    return GitProbe(head, tag_commit, tree_dirty, show)


class _Lazy:
    """A B1 / B2 module of the kit, imported on first use (a module that is not built: a named refusal)."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attr: str) -> Any:
        try:
            mod = importlib.import_module(f"m12kit.{self._name}")
        except ImportError as exc:
            raise K.Refused(f"kit wiring: m12kit.{self._name} is not built ({exc})") from exc
        try:
            return getattr(mod, attr)
        except AttributeError as exc:
            raise K.Refused(f"kit wiring: m12kit.{self._name}.{attr} is not built") from exc


@dataclass
class Kit:
    """B1's units / render / size / prompt and B2's collect / consolidate / plants / meter (CONTRACT-S3A 2)."""

    units: Any = field(default_factory=lambda: _Lazy("units"))
    render: Any = field(default_factory=lambda: _Lazy("render"))
    size: Any = field(default_factory=lambda: _Lazy("size"))
    prompt: Any = field(default_factory=lambda: _Lazy("prompt"))
    collect: Any = field(default_factory=lambda: _Lazy("collect"))
    consolidate: Any = field(default_factory=lambda: _Lazy("consolidate"))
    plants: Any = field(default_factory=lambda: _Lazy("plants"))
    meter: Any = field(default_factory=lambda: _Lazy("meter"))


def _pins_check() -> list[str]:
    from m12kit import pins

    return pins.check()


def _door_check(run_root: Path) -> list[str]:
    from m12kit import door

    return door.check_for(run_root)


@dataclass
class Env:
    """What the doors read beside the run root (the real host's by default; tests inject).
    ``canary_m``: the m of the canary's G5 projection before anything is measured (A-19: 7.10; tests may move it)."""

    git: GitProbe = field(default_factory=git_probe)
    pins_check: Callable[[], list[str]] = field(default_factory=lambda: _pins_check)
    door_check: Callable[[Path], list[str]] = field(default_factory=lambda: _door_check)
    installed_check: Callable[[], list[str]] = field(default_factory=lambda: verify_installed)
    kit: Kit = field(default_factory=Kit)
    canary_m: float = CANARY_ASSUMED_M


# ================================================================================================== the round
def _xc3(run_root: Path) -> bool:
    """An xc3 names round's root (m12kit.xc3: its XC3-ARMS.json); every other root is the M12 round's, unchanged."""
    from m12kit import xc3

    return xc3.is_xc3(run_root)


def _seed_kw(run_root: Path) -> dict[str, str]:
    """B1's render seed: the M12 round's default, or the xc3 round's own kit seed (DESIGN-XC3 2.3)."""
    from m12kit import xc3

    return {"seed": xc3.SEED} if xc3.is_xc3(run_root) else {}


def _unit_items_kw(run_root: Path, unit_items: int | None) -> dict[str, Any]:
    """B1's per-unit item allowance (``--unit-items``): an xc3 round's own typed value (m12kit.xc3.unit_items_of:
    default 160, refused above 256; controller D-1530 (c), D-1531 m1); the M12 round takes none (its OD-6 cap is
    fixed: a typed value refuses) and renders exactly as before."""
    from m12kit import xc3

    if not xc3.is_xc3(run_root):
        if unit_items is not None:
            raise K.Refused(
                "--unit-items is the xc3 names round's per-unit allowance (D-1530 (c)); the M12 round's item cap "
                "is fixed (OD-6)"
            )
        return {}
    return {"unit_items": xc3.unit_items_of(unit_items)}


# ================================================================================================== material
@dataclass(frozen=True)
class Material:
    """The files a run root is bound to: the real root's are common's constants with their pinned shas; a
    rehearsal root's are its own (rehearsal-material.json), bound by their own shas only."""

    draw: Path
    frames: Path
    t1: Path
    x: Path
    s2: Path
    of_record: bool
    draw_sha256: str | None = None
    frames_sha256: str | None = None
    s2_sha256: str | None = None


def material(run_root: Path) -> Material:
    if not K.is_rehearsal(run_root):
        return Material(
            K.DRAW,
            K.MANIFEST,
            K.RUN_T1,
            K.RUN_X,
            K.S2_VERDICT,
            True,
            DRAW_SHA256,
            MANIFEST_SHA256,
            S2_SHA256,
        )
    p = Path(run_root) / "local-only" / REHEARSAL_MATERIAL
    if not p.is_file():
        raise K.Refused(f"G2 MATERIAL: a rehearsal root without its {REHEARSAL_MATERIAL}")
    m = K.read_json(p)
    if m.get("schema") != REHEARSAL_MATERIAL_SCHEMA:
        raise K.Refused(f"G2 MATERIAL: {REHEARSAL_MATERIAL} is not {REHEARSAL_MATERIAL_SCHEMA}")
    return Material(
        Path(m["draw"]), Path(m["frames"]), Path(m["t1"]), Path(m["x"]), Path(m["s2"]), False
    )


def run_id(run_dir: Path) -> str:
    rj = Path(run_dir) / "run.json"
    if not rj.is_file():
        raise K.Refused(f"G2 MATERIAL: {Path(run_dir).name} has no run.json")
    return str(K.read_json(rj)["run_id"])


def side_sha(run_dir: Path) -> str:
    p = Path(run_dir) / f"{run_id(run_dir)}.side.jsonl"
    if not p.is_file():
        raise K.Refused(f"G2 MATERIAL: {Path(run_dir).name} has no side file")
    return K.sha_file(p)


def s2_word(mat: Material) -> str:
    """S2's word of record (its sha, schema, stage and of_record checked)."""
    if not mat.s2.is_file():
        raise K.Refused("G2 MATERIAL: S2's verdict of record is absent")
    if mat.s2_sha256 is not None and K.sha_file(mat.s2) != mat.s2_sha256:
        raise K.Refused("G2 MATERIAL: S2's verdict is not the verdict of record (sha256 differs)")
    v = K.read_json(mat.s2)
    if v.get("schema") != "xp-verdict/1" or v.get("stage") != "S2":
        raise K.Refused("G2 MATERIAL: S2's verdict is not an xp-verdict/1 S2 document")
    if mat.of_record and v.get("of_record") is not True:
        raise K.Refused("G2 MATERIAL: S2's verdict is not of record")
    return str(v.get("word"))


def rules() -> dict[str, Any]:
    from xprompt import margins as MG

    return MG.load_rules(K.RULES)


# ================================================================================================== the doors
def g0_go(run_root: Path, git: GitProbe) -> None:
    """G0: a REAL stage verb refuses unless GO-LABELS.txt names a D-row and HEAD is the KIT TAG commit."""
    if K.is_rehearsal(run_root):
        return
    go = Path(run_root) / K.GO_FILE
    if not go.is_file():
        raise K.Refused(f"G0 GO: no {K.GO_FILE} in the run root (the controller's GO)")
    if not D_ROW.search(go.read_text(encoding="utf-8")):
        raise K.Refused(f"G0 GO: {K.GO_FILE} names no D-row")
    tag = git.tag_commit(KIT_TAG)
    if tag is None:
        raise K.Refused(f"G0 GO: the KIT TAG {KIT_TAG} is absent")
    if git.head() != tag:
        raise K.Refused(f"G0 GO: the kit head is not the KIT TAG {KIT_TAG} commit")


def g1_pins(git: GitProbe, pins_check: Callable[[], list[str]]) -> None:
    """G1: pins.check() empty, the lane's tracked tree clean, the PREREG tag present with its sha256, and the rules'
    m12.addendum_sha256 equal to the addendum pin."""
    from xprompt import margins as MG

    from m12kit import pins

    probs = list(pins_check())
    dirty = git.tree_dirty()
    if dirty != 0:
        probs.append(
            f"the lane's tracked tree is not clean ({'unreadable' if dirty < 0 else dirty} line(s))"
        )
    body = git.show(PREREG_TAG, PREREG_PATH)
    if body is None:
        probs.append(f"the PREREG tag {PREREG_TAG} (or its file) is absent")
    elif K.sha_bytes(body) != PREREG_SHA256:
        probs.append(f"the PREREG at {PREREG_TAG} is not sha256 {PREREG_SHA256[:8]}")
    try:
        if MG.get(rules(), "m12", "addendum_sha256") != pins.PINS["addendum"][1]:
            probs.append("the rules' m12.addendum_sha256 is not the addendum pin")
    except MG.Refused as exc:
        probs.append(str(exc))
    if probs:
        raise K.Refused("G1 PINS: " + "; ".join(probs))


def g2_material(run_root: Path, mat: Material | None = None) -> dict[str, Any]:
    """G2: units.json bound to the draw, the frames (the Leg R manifest), the T1 / X run ids and side shas;
    freeze.json's frozen shas equal the frozen files; S2's word PROCEED, of record. Returns units.json."""
    mat = mat or material(run_root)
    lo = Path(run_root) / "local-only"
    up = lo / "frozen" / "units.json"
    if not up.is_file():
        raise K.Refused("G2 MATERIAL: frozen/units.json is absent (freeze first)")
    u = K.read_json(up)
    probs: list[str] = []
    if u.get("schema") != UNITS_SCHEMA:
        probs.append(f"units.json schema is not {UNITS_SCHEMA}")
    draw_sha, frames_sha = K.sha_file(mat.draw), K.sha_file(mat.frames)
    if mat.draw_sha256 is not None and draw_sha != mat.draw_sha256:
        probs.append("the draw is not the draw of record")
    if mat.frames_sha256 is not None and frames_sha != mat.frames_sha256:
        probs.append("the manifest is not the manifest of record")
    if u.get("draw_sha256") != draw_sha:
        probs.append("units.json is not bound to the draw")
    if u.get("frames_sha256") != frames_sha:
        probs.append("units.json is not bound to the manifest (frames)")
    if (u.get("runs") or {}) != {"T1": run_id(mat.t1), "X": run_id(mat.x)}:
        probs.append("units.json is not bound to the T1 / X runs")
    if (u.get("side_sha256") or {}) != {"T1": side_sha(mat.t1), "X": side_sha(mat.x)}:
        probs.append("units.json is not bound to the T1 / X side files")
    probs += _freeze_problems(lo)
    try:
        word = s2_word(mat)
        if word != S2_WORD:
            probs.append(f"S2 reads {word}, not {S2_WORD}")
    except K.Refused as exc:
        probs.append(str(exc).removeprefix("G2 MATERIAL: "))
    if probs:
        raise K.Refused("G2 MATERIAL: " + "; ".join(probs))
    return u


def _freeze_problems(lo: Path) -> list[str]:
    """freeze.json (B1): its "frozen" block names the three frozen files, each equal to its recorded sha256."""
    fp = lo / "frozen" / "freeze.json"
    if not fp.is_file():
        return ["frozen/freeze.json is absent"]
    files = K.read_json(fp).get("frozen")
    if not isinstance(files, Mapping):
        return ["freeze.json names no frozen file"]
    out = [f"freeze.json does not name {n}" for n in FROZEN_FILES if n not in files]
    for name, sha in sorted(files.items()):
        p = lo / "frozen" / str(name)
        if not p.is_file() or K.sha_file(p) != sha:
            out.append(f"frozen {name}: absent or not the sha256 freeze.json names")
    return out


def verify_installed(installed: Path = READER_INSTALLED, kit_copy: Path = READER_KIT) -> list[str]:
    """G4: the installed reader type is byte-equal to the lane's agents/ copy; its tools exactly Read, Write; model
    claude-opus-5-6 (the installing is the controller's records act, LANE.05). Problems (empty = OK)."""
    if not kit_copy.is_file():
        return [f"the kit's {READER_TYPE}.md is absent"]
    if not installed.is_file():
        return [f"{READER_TYPE} is not installed"]
    a, b = installed.read_bytes(), kit_copy.read_bytes()
    probs: list[str] = []
    if a != b:
        probs.append("the installed type is not byte-equal to the kit's copy")
    fm = _frontmatter(a.decode("utf-8"))
    if fm.get("name") != READER_TYPE:
        probs.append("its name line is not the type's name")
    if tuple(x.strip() for x in fm.get("tools", "").split(",")) != READER_TOOLS:
        probs.append("its tools are not exactly Read, Write")
    if fm.get("model") != READER_MODEL:
        probs.append(f"its model is not {READER_MODEL}")
    return probs


def _frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---\n"):
        return {}
    out: dict[str, str] = {}
    for line in text.split("\n---\n", 1)[0].splitlines()[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def g4_reader(run_root: Path, installed_check: Callable[[], list[str]]) -> None:
    """G4 on a real root (a rehearsal is never dispatched)."""
    if K.is_rehearsal(run_root):
        return
    probs = installed_check()
    if probs:
        raise K.Refused("G4 READER: " + "; ".join(probs))


def g6_canary(run_root: Path, env: Env, st: Mapping[str, Any], verb: str) -> dict[str, Any]:
    """G6 at size and stage-main (F-M1): the canary's state re-derived from its files (canary.verify: (a) a complete
    canary fold consolidated, (b) canary.json bound to it and to the rules with the known-answer check, (e) an
    unreadable T_nn released, (d) a known-answer stop resumed, (c) an OQ-L3 answered option 1). Returns the state
    after the answers (a "stop" or option 2 stops the round: Stop)."""
    from m12kit import canary

    return canary.verify(run_root, env, st, verb)


def rehearsal_note(run_root: Path) -> list[str]:
    """A-18: a rehearsal root's outputs say it is not of record."""
    return [REHEARSAL_NOTE] if K.is_rehearsal(run_root) else []


def common_doors(run_root: Path, env: Env, st: Mapping[str, Any]) -> list[str]:
    """The doors every stage verb passes, in order: stopped, G0, G1, G2, G3, G4 (A-18: G0, G1, G3 and G4 on the REAL
    root only; a rehearsal root passes the stop and G2 and says it is not of record). Returns notes. An xc3 names
    round's root (m12kit.xc3) reads its own doors (DESIGN-XC3 2.8)."""
    ST.refuse_if_stopped(st)
    if _xc3(run_root):
        from m12kit import xc3

        return xc3.common_doors(run_root, env, st)
    if K.is_rehearsal(run_root):
        g2_material(run_root)
        return rehearsal_note(run_root)
    g0_go(run_root, env.git)
    g1_pins(env.git, env.pins_check)
    g2_material(run_root)
    notes = list(env.door_check(run_root))
    g4_reader(run_root, env.installed_check)
    return notes


# ================================================================================================== frozen inputs
def lo_of(run_root: Path) -> Path:
    return K.local_only(Path(run_root))


def units_doc(run_root: Path) -> dict[str, Any]:
    p = Path(run_root) / "local-only" / "frozen" / "units.json"
    if not p.is_file():
        raise K.Refused("frozen/units.json is absent (freeze first)")
    return K.read_json(p)


def plants_doc(run_root: Path) -> dict[str, Any]:
    p = Path(run_root) / "local-only" / "frozen" / "plants.json"
    if not p.is_file():
        raise K.Refused("frozen/plants.json is absent (freeze first)")
    return K.read_json(p)


def plant_pool(run_root: Path) -> list[dict[str, Any]]:
    """The plant units B1's renderer places (B2's plants.json "plants")."""
    return list(plants_doc(run_root).get("plants") or [])


def selector(run_root: Path, env: Env) -> Callable[[str, str], Any]:
    """A-9: B2's plants.select keyed by the shard id (each lane-read its own 8 plants), as B1's renderer takes it."""
    pdoc = plants_doc(run_root)

    def select(language: str, shard_id: str) -> Any:
        return env.kit.plants.select(pdoc, language, key=shard_id)

    return select


def manifest(run_root: Path, shard_id: str) -> dict[str, Any]:
    p = Path(run_root) / "local-only" / "manifests" / f"{shard_id}.json"
    if not p.is_file():
        raise K.Refused("a staged shard has no manifest")
    return K.read_json(p)


def manifests_of(
    run_root: Path, st: Mapping[str, Any], kind: str | None = None
) -> list[dict[str, Any]]:
    return [manifest(run_root, s) for s in ST.shards(st, kind)]


def uids_of(mans: Sequence[Mapping[str, Any]]) -> set[str]:
    return {str(u) for m in mans for u in m.get("uids") or []}


def by_uid(udoc: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(u["uid"]): dict(u) for us in (udoc.get("by_language") or {}).values() for u in us}


# ================================================================================================== freeze, rubric
def rubric(run_root: Path, env: Env) -> list[str]:
    """``rubric --run R``: B1 assembles local-only/frozen/rubric-m12.txt ONCE (the pinned rubric, addendum, lines)."""
    p = env.kit.prompt.assemble_rubric(lo_of(run_root))
    return [f"RUBRIC written once: frozen/rubric-m12.txt sha256 {K.sha_file(p)}"]


def freeze(run_root: Path, env: Env) -> list[str]:
    """``freeze --run R``: B2's plants (frozen/plants.json, once) then B1's units and freeze.json (once), on the run
    root's material (the real root: the material of record). An xc3 names round freezes its own (m12kit.xc3)."""
    if _xc3(run_root):
        from m12kit import xc3

        return xc3.freeze(run_root, env)
    lo = lo_of(run_root)
    mat = material(run_root)
    pp = lo / "frozen" / "plants.json"
    if not pp.exists():
        env.kit.plants.freeze(lo, env.kit.plants.build(KIT_SEED))
    rec = env.kit.units.freeze(
        Path(run_root),
        rules(),
        rules_path=K.RULES,
        draw=mat.draw,
        manifest=mat.frames,
        t1_dir=mat.t1,
        x_dir=mat.x,
    )
    counts = rec.get("counts") or {}
    return [
        f"FREEZE {lang}: units {c.get('units')} items {c.get('items')} documents {c.get('documents')}"
        for lang, c in sorted(counts.items())
    ] + [f"FREEZE written once: frozen/units.json, frozen/freeze.json (n {rec.get('n')})"]


# ================================================================================================== G5 SPEND
def spent_record(run_root: Path) -> dict[str, Any] | None:
    p = Path(run_root) / "local-only" / "meter" / f"{SPENT_RECORD}.json"
    return K.read_json(p) if p.is_file() else None


def billed_so_far(run_root: Path, st: Mapping[str, Any]) -> tuple[int, dict[str, Any] | None]:
    """The billed tokens of the round so far from the meter verb's LAST record, which must cover exactly the staged
    prompt files (none staged: 0) and hold a transcript for every staged shard dispatched by now (F-m1). G5 refuses a
    stale or absent record once anything is staged."""
    staged = sorted(str(Path(m["prompt_path"]).resolve()) for m in manifests_of(run_root, st))
    rec = spent_record(run_root)
    if not staged:
        return 0, rec
    if rec is None:
        raise K.Refused(
            "G5 SPEND: no meter record: run meter on the current staging before the next wave"
        )
    if sorted(rec.get("by_prompt") or {}) != staged:
        raise K.Refused(
            "G5 SPEND: the last meter record is not of the current staging: run meter again"
        )
    lo = Path(run_root) / "local-only"
    by = rec.get("by_prompt") or {}
    stale = [
        m
        for m in manifests_of(run_root, st)
        if dispatched(lo, m)
        and not int((by.get(str(Path(m["prompt_path"]).resolve())) or {}).get("transcripts") or 0)
    ]
    if stale:
        raise K.Refused(
            f"G5 SPEND: the last meter record was taken before {len(stale)} shard(s) were dispatched (an output or an "
            "audit record exists now, the record holds no transcript for it): run meter again"
        )
    return int(rec["billed"]), rec


def dispatched(lo: Path, manifest: Mapping[str, Any]) -> bool:
    """F-m1: a staged shard was dispatched when its output file exists or a round_audit record found a transcript for
    it (by_shard clean or out of bounds)."""
    if Path(manifest["output_path"]).is_file():
        return True
    sid = str(manifest["shard_id"])
    for p in sorted((Path(lo) / "passes").glob("*.audit.json")):
        if (K.read_json(p).get("by_shard") or {}).get(sid) in ("clean", "out_of_bounds"):
            return True
    return False


def measured_per_byte(
    run_root: Path, st: Mapping[str, Any], env: Env, rec: Mapping[str, Any] | None
) -> float | None:
    """The canary's measured billed tokens a shard byte (B2's billed_per_byte over the canary's slot 1 and 2
    shards), None before the canary was read and metered."""
    if rec is None:
        return None
    canary = [m for m in manifests_of(run_root, st, "canary") if int(m["slot"]) in (1, 2)]
    if not canary:
        return None
    v = env.kit.meter.billed_per_byte(rec, canary)
    return None if v is None else float(v)


def text_tokens(nbytes: int) -> float:
    """The pinned oi791s1 meter's text-token unit (its stagekit.text_tokens, cost.py's tok: bytes / 3 plus 10 %)."""
    from m12kit import pins

    pins.module("meter")  # the meter pin first; then its text-token reader, pinned on its own
    return float(pins.module("meter_stagekit").text_tokens(int(nbytes)))


def wave_projection(
    mans: Sequence[Mapping[str, Any]], per_byte: float | None, env: Env, kind: str
) -> tuple[int, str]:
    """The wave's projected billed tokens. From the canary on: its shard bytes x the kit's MEASURED billed tokens a
    shard byte. The canary itself (nothing measured yet; A-19): the pinned meter's planning form, m x text tokens of
    its shard bytes, m = 7.10 (GQ3 ROWS measured), printed ASSUMED. Any other unmeasured wave refuses."""
    nbytes = sum(int(m.get("bytes") or 0) for m in mans)
    if per_byte is not None:
        return math.ceil(nbytes * per_byte), f"measured {per_byte:.6f} billed tokens a shard byte"
    if kind == "canary":
        m = float(env.canary_m)
        word = CANARY_ASSUMED_WORD if m == CANARY_ASSUMED_M else f"ASSUMED (m {m:g})"
        return math.ceil(
            m * text_tokens(nbytes)
        ), f"{word}: m x text tokens of {nbytes:,} shard bytes"
    raise K.Refused(
        f"G5 SPEND: no measured billed tokens a shard byte for this {kind} wave (meter the canary first)"
    )


def g5_spend(
    run_root: Path, env: Env, st: Mapping[str, Any], mans: Sequence[Mapping[str, Any]], kind: str
) -> list[str]:
    """G5 (B2's meter.door, R-146-18): billed so far + the wave's projection within both ceilings, else a STOP with
    B2's one owner line (OWN.01) whose cost to finish is the size rule's remaining projection at the fixed n, or,
    before n is fixed, named "this wave's projected cost" (F-m2). On an xc3 root it PRINTS only (R-146-46)."""
    if _xc3(run_root):
        from m12kit import xc3

        return xc3.g5_print(run_root, env, st, mans, kind)
    spent, rec = billed_so_far(run_root, st)
    proj, how = wave_projection(mans, measured_per_byte(run_root, st, env, rec), env, kind)
    sz = size_record(run_root) if st.get("n") is not None else None
    if sz is not None:
        # F-m2: the cost to finish = the size rule's remaining projection at the fixed n, less what was billed since
        # n was fixed (never under this wave's own projection)
        fin = max(proj, int(sz["projection_remaining"]) - max(0, spent - int(sz["canary_billed"])))
        ok, line = env.kit.meter.door(rules(), spent, proj, to_finish=fin)
    else:
        ok, line = env.kit.meter.door(rules(), spent, proj)
        phrase = "the computed cost to finish M12"
        line = (
            line.replace(phrase, "this wave's projected cost")
            if phrase in line or ok
            else f"{line} (the cost given is this wave's projected cost: n is not fixed)"
        )
    if not ok:
        raise Stop(f"G5 SPEND: {line}")
    return [f"{line} ({how})"]


# ================================================================================================== staging
@dataclass(frozen=True)
class WaveSpec:
    """One wave a stage verb stages: its kind, its read slot, the UNITs it reads and (third / re-issue) the owed
    items {uid: [sid]}."""

    kind: str
    slot: int
    units: Sequence[Mapping[str, Any]]
    owed: Mapping[str, Sequence[str]] | None = None


def stage_waves(
    run_root: Path,
    env: Env,
    st: Mapping[str, Any],
    specs: Sequence[WaveSpec],
    check: Callable[[list[list[dict[str, Any]]]], None] | None = None,
    render_kw: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """The waves of one stage verb: B1 PLANS each (nothing written), ``check`` reads the planned manifests, G5 meters
    them TOGETHER (one door for the verb), then B1 renders each (every file once) and the state records them.
    ``render_kw``: the xc3 round's per-unit allowance for B1 (``unit_items``, ``alone``; m12kit.xc3); the M12 round
    passes none. Returns (the new state, [{"wave", "kind", "slot", "manifests"}], the door's lines)."""
    lo = lo_of(run_root)
    pool = plant_pool(run_root)
    sel = selector(run_root, env)
    w0 = ST.next_wave(st)
    kw: dict[str, Any] = {**_seed_kw(run_root), **dict(render_kw or {})}
    planned: list[list[dict[str, Any]]] = []
    for i, sp in enumerate(specs):
        ms = [
            dict(s.manifest)
            for s in env.kit.render.plan(
                sp.units, pool, w0 + i, sp.kind, sp.slot, lo, select=sel, owed=sp.owed, **kw
            )
        ]
        if not ms:
            raise K.Refused(f"{sp.kind}: B1 planned no shard")
        planned.append(ms)
    if check is not None:
        check(planned)
    lines = g5_spend(run_root, env, st, [m for ms in planned for m in ms], specs[0].kind)
    new: dict[str, Any] = dict(st)
    for i, (sp, ms) in enumerate(zip(specs, planned, strict=True)):
        new = ST.with_wave(
            new, wave=w0 + i, kind=sp.kind, slot=sp.slot, shard_ids=[m["shard_id"] for m in ms]
        )
    out: list[dict[str, Any]] = []
    for i, (sp, ms) in enumerate(zip(specs, planned, strict=True)):
        mans = list(
            env.kit.render.render(
                sp.units, pool, w0 + i, sp.kind, sp.slot, lo, select=sel, owed=sp.owed, **kw
            )
        )
        if [m["shard_id"] for m in mans] != [m["shard_id"] for m in ms]:
            raise K.Refused(f"{sp.kind}: B1 rendered other shards than it planned (kit defect)")
        out.append({"wave": w0 + i, "kind": sp.kind, "slot": sp.slot, "manifests": mans})
    ST.save(run_root, new)
    return new, out, lines


def stage_canary(
    run_root: Path, env: Env, unit_items: int | None = None
) -> tuple[list[str], list[dict[str, Any]]]:
    """OD-4 / OD-5 / A-17: the prefix positions 0-7 of each language (B1's size.canary_plan; one shard a language
    when they fit the caps, else as many as the caps need), read in slots 1 and 2, before any main shard. The spend
    line and stop rule are printed first (D#10.8). An xc3 names round stages its own canary (m12kit.xc3: the per-unit
    allowance ``unit_items`` and the largest unit first); the M12 round takes no ``unit_items``."""
    if _xc3(run_root):
        from m12kit import xc3

        return xc3.stage_canary(run_root, env, unit_items)
    _unit_items_kw(run_root, unit_items)
    st = ST.load(run_root)
    notes = common_doors(run_root, env, st)
    if st["waves"]:
        raise K.Refused(
            "stage-canary: this run root already holds a staged wave (the canary is the first)"
        )
    lines = [*notes, *list(env.kit.meter.spend_line(rules()))]
    plan = env.kit.size.canary_plan(units_doc(run_root), plant_pool(run_root), lo_of(run_root))
    units = [u for lang in sorted(plan) for u in plan[lang]]

    def same_units(planned: list[list[dict[str, Any]]]) -> None:
        if len({frozenset(uids_of(ms)) for ms in planned}) != 1:
            raise K.Refused("stage-canary: slots 1 and 2 hold different units (kit defect)")

    _st, out, ml = stage_waves(
        run_root,
        env,
        st,
        [WaveSpec("canary", 1, units), WaveSpec("canary", 2, units)],
        check=same_units,
    )
    return lines + ml, out


def stage_main(
    run_root: Path, env: Env, unit_items: int | None = None
) -> tuple[list[str], list[dict[str, Any]]]:
    """The main read at the fixed n (G7), slots 1 and 2: the prefix positions from the canary's end up to n (OD-2,
    B1's size.main_units). Refuses a second time; unless the canary's state, re-read from its files, holds (F-M1,
    g6_canary); before n is fixed; and unless n was fixed AFTER this canary-check (score/size.json bound to
    score/canary.json's sha). An xc3 root stages at the record's n, G6 L3-C and G7 off, with its per-unit allowance
    ``unit_items`` (m12kit.xc3); the M12 round takes no ``unit_items``."""
    if _xc3(run_root):
        from m12kit import xc3

        return xc3.stage_main(run_root, env, unit_items)
    _unit_items_kw(run_root, unit_items)
    st = ST.load(run_root)
    notes = common_doors(run_root, env, st)
    if ST.waves(st, "main"):
        raise K.Refused("stage-main: the main waves are already staged")
    st = g6_canary(run_root, env, st, "stage-main")
    if st.get("n") is None:
        raise K.Refused(
            "G7 SIZE: n is not fixed (run size after the canary); main is staged only at that n"
        )
    size_binding(run_root, st)
    canary_uids = sorted(uids_of(manifests_of(run_root, st, "canary")))
    units = [
        u for u in env.kit.size.main_units(units_doc(run_root), canary_uids, st["n"]) if u["items"]
    ]
    if not units:
        raise K.Refused("stage-main: no unit under n is left after the canary")
    _st, out, ml = stage_waves(
        run_root, env, st, [WaveSpec("main", 1, units), WaveSpec("main", 2, units)]
    )
    return notes + ml, out


def fold(run_root: Path, env: Env, st: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """B2's fold over every staged shard (the audit on a real root; skipped on a rehearsal)."""
    st = ST.load(run_root) if st is None else st
    mans = manifests_of(run_root, st)
    if not mans:
        raise K.Refused("collect: nothing is staged")
    return env.kit.collect.fold(
        lo_of(run_root), units_doc(run_root), plants_doc(run_root), mans, rules=rules()
    )


def _owed_map(keys: Sequence[str], env: Env) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k in keys:
        uid, sid = env.kit.collect.unkey(str(k))
        out.setdefault(uid, []).append(sid)
    return out


def stage_owed(
    run_root: Path, env: Env, kind: str, unit_items: int | None = None
) -> tuple[list[str], list[dict[str, Any]]]:
    """stage-third (slot 3: the items B2's fold owes a third read by the D-1389 trigger) or stage-reissue (per slot:
    the items without a valid label there); one wave per slot that owes anything; "NOTHING OWED" stages nothing. An
    xc3 round renders with its per-unit allowance ``unit_items`` (m12kit.xc3); the M12 round takes none."""
    if kind not in ("third", "reissue"):
        raise K.Refused(f"stage-owed: {kind!r}")
    rkw = _unit_items_kw(run_root, unit_items)
    st = ST.load(run_root)
    notes = common_doors(run_root, env, st)
    if not st["waves"]:
        raise K.Refused(f"stage-{kind}: nothing is staged yet")
    f = fold(run_root, env, st)
    if f.get("stop"):
        raise Stop(
            f"stage-{kind}: EXHAUSTED items (a re-issue already read): STOP to the controller"
        )
    if kind == "third":
        owed = {3: list(f.get("owed_third") or [])}
    else:
        owed = {int(s): list(v) for s, v in sorted((f.get("owed_reissue") or {}).items())}
    owners = by_uid(units_doc(run_root))
    specs: list[WaveSpec] = []
    for slot, keys in sorted(owed.items()):
        if not keys:
            continue
        om = _owed_map(keys, env)
        missing = [u for u in om if u not in owners]
        if missing:
            raise K.Refused(
                f"stage-{kind}: {len(missing)} owed unit(s) in no frozen unit (kit defect)"
            )
        units = [
            owners[u]
            for u in sorted(om, key=lambda u: (owners[u]["language"], int(owners[u]["position"])))
        ]
        specs.append(WaveSpec(kind, slot, units, om))
    if not specs:
        return [*notes, f"NOTHING OWED ({kind})"], []
    if rkw:
        from m12kit import xc3

        notes = [*notes, xc3.unit_items_line(int(rkw["unit_items"]), unit_items is not None)]
    _st, out, ml = stage_waves(run_root, env, st, specs, render_kw=rkw)
    return notes + ml, out


def stage_lines(out: Sequence[Mapping[str, Any]]) -> list[str]:
    """Counts only: one line a wave (its number, kind, slot, shards, items, bytes) and where its prompts are."""
    lines = []
    for w in out:
        mans = w["manifests"]
        lines.append(
            f"STAGED wave {int(w['wave']):03d} {w['kind']} slot {w['slot']}: shards {len(mans)} items "
            f"{sum(int(m.get('items') or 0) for m in mans)} bytes {sum(int(m.get('bytes') or 0) for m in mans)} | "
            f"dispatch each shard's prompt FILE (its manifest's prompt_path, local-only/manifests/"
            f"w{int(w['wave']):03d}-*.json; LANE.05) after the audit mark (LANE.04)"
        )
    return lines


# ================================================================================================== collect, meter
def collect(run_root: Path, env: Env) -> tuple[dict[str, Any], list[str]]:
    """``collect --run R``: B2's fold over every staged shard, written to local-only/fold/fold.json; its counts."""
    f = fold(run_root, env)
    env.kit.collect.write_fold(lo_of(run_root), f)
    return f, list(env.kit.collect.summary_lines(f))


def meter(run_root: Path, env: Env, transcript_dirs: Sequence[Path]) -> tuple[bool, list[str]]:
    """``meter --run R --transcripts DIR...``: the meter of record over every staged prompt file (B2's
    spent_of_manifests: NO SILENT GO), recorded as local-only/meter/spent.json; the R-146-18 door read on what is
    spent (projection 0). Returns (within the ceilings, lines)."""
    st = ST.load(run_root)
    mans = manifests_of(run_root, st)
    if not mans:
        raise K.Refused("meter: nothing is staged")
    if not transcript_dirs:
        raise K.Refused(
            "meter: --transcripts is required (the meter of record reads the round's transcripts)"
        )
    doc = env.kit.meter.spent_of_manifests([Path(d) for d in transcript_dirs], mans)
    if _xc3(run_root):  # R-146-46: the meter is information only on an xc3 round
        from m12kit import xc3

        res = xc3.meter_door(int(doc["billed"]))
    else:
        res = env.kit.meter.door(rules(), int(doc["billed"]), 0)
    env.kit.meter.record_wave(lo_of(run_root), SPENT_RECORD, doc, res)
    lines = list(env.kit.meter.summary_lines(doc))
    canary = [m for m in mans if m["kind"] == "canary" and int(m["slot"]) in (1, 2)]
    if canary:
        v = env.kit.meter.billed_per_byte(doc, canary)
        lines.append(
            "METER M12 the canary's billed tokens a shard byte: "
            + ("not measured yet" if v is None else f"{float(v):.6f}")
        )
    lines.append(str(res[1]))
    return bool(res[0]), lines


# ================================================================================================== consolidate
def consolidate(run_root: Path, env: Env) -> tuple[dict[str, Any], list[str]]:
    """``consolidate --run R``: B2's label file from the fold over every staged shard and the known-answer check
    (N7), written to local-only/labels/labels.json. Refuses an incomplete fold (nothing written)."""
    f = fold(run_root, env)
    pres = env.kit.plants.check(plants_doc(run_root), f)
    doc = env.kit.consolidate.label_file(rules(), units_doc(run_root), f, pres)
    env.kit.consolidate.write(lo_of(run_root), doc)
    return doc, [
        *env.kit.plants.summary_lines(pres),
        *env.kit.consolidate.summary_lines(doc),
    ]


# ================================================================================================== G7
def canary_measured(run_root: Path, env: Env, st: Mapping[str, Any]) -> dict[str, Any]:
    """B1's size.measure from the canary's MEASURED values: the meter record's billed tokens by prompt path and the
    canary fold's split share (items the trigger sends to a third read over the items read twice)."""
    canary = manifests_of(run_root, st, "canary")
    _spent, rec = billed_so_far(run_root, st)
    if rec is None:
        raise K.Refused("G7 SIZE: no meter record (run meter after the canary's reads)")
    billed = {p: float(v["billed"]) for p, v in (rec.get("by_prompt") or {}).items()}
    cf = env.kit.collect.fold(
        lo_of(run_root), units_doc(run_root), plants_doc(run_root), canary, rules=rules()
    )
    items = int(cf["agree"]) + int(cf["third_triggered"]) + int(cf["disagreement"])
    return dict(
        env.kit.size.measure(canary, billed, split_items=int(cf["third_triggered"]), items=items)
    )


def size_result(run_root: Path, env: Env, st: Mapping[str, Any]) -> dict[str, Any]:
    """B1's size.fix_n on the canary's measured values (raises B1's SizeRefused under the minimum): spent = the
    canary's ACTUAL billed tokens (the meter of record over the staged canary waves and their third reads and
    re-issues: all that is staged before n is fixed), prior = 0 (A-11, D-1500)."""
    spent, _rec = billed_so_far(run_root, st)
    return dict(
        env.kit.size.fix_n(
            rules(),
            units_doc(run_root),
            canary_measured(run_root, env, st),
            spent,
            prior=0.0,
            canary=manifests_of(run_root, st, "canary"),
            plants=plant_pool(run_root),
            lo=lo_of(run_root),
            select=selector(run_root, env),
        )
    )


def fix_size(run_root: Path, env: Env) -> list[str]:
    """G7: n fixed ONCE after the canary by B1's size.fix_n from MEASURED values, only when the canary's state,
    re-read from its files, holds (F-M1, g6_canary); the result is bound to canary.json's sha (score/size.json). An n
    under chunks_min_per_language writes OQ-M12.txt, ONE owner line (B1's: the pinned m12.small_n_notes and the
    computed cost), and STOPs; n stays unfixed and main refuses. Refused on an xc3 root (G7 off: the record's n)."""
    if _xc3(run_root):
        raise K.Refused(
            "G7 SIZE is off on an xc3 round (DESIGN-XC3 2.4): n is fixed at freeze by the draw of record"
        )
    st = ST.load(run_root)
    ST.refuse_if_stopped(st)
    if st.get("n") is not None:
        raise K.Refused("G7 SIZE: n is already fixed (fixed once, after the canary)")
    if not ST.waves(st, "canary"):
        raise K.Refused("G7 SIZE: no canary staged (n is fixed from the canary's measured values)")
    st = g6_canary(run_root, env, st, "size")
    try:
        res = size_result(run_root, env, st)
    except K.Refused as exc:
        owner = getattr(exc, "owner_line", None)
        if owner is None:
            raise
        line = str(owner) if str(owner).startswith("OQ-M12") else f"OQ-M12: {owner}"
        K.write_text(
            Path(run_root) / "OQ-M12.txt", line + "\n"
        )  # ONE owner line (card 7.1 SIZE; OWN.01)
        raise Stop(
            "G7 SIZE: n under the minimum: OQ-M12.txt written (one owner line); main is not staged"
        ) from exc
    nb = {str(k): int(v) for k, v in dict(res["n_by_language"]).items()}
    sd = Path(run_root) / "local-only" / "score"
    K.write_json(
        sd / SIZE_FILE,
        {
            "schema": SIZE_SCHEMA,
            "n_by_language": nb,
            "canary_sha256": K.sha_file(sd / "canary.json"),
            "labels_sha256": K.sha_file(Path(run_root) / "local-only" / "labels" / "labels.json"),
        }
        | {k: res.get(k) for k in SIZE_FIGURES},
    )
    ST.save(run_root, ST.with_n(st, nb))
    return [str(x) for x in res.get("lines") or []] + [
        "G7 SIZE: n fixed once: " + " ".join(f"{k} {v}" for k, v in sorted(nb.items()))
    ]


def size_record(run_root: Path) -> dict[str, Any] | None:
    p = Path(run_root) / "local-only" / "score" / SIZE_FILE
    return K.read_json(p) if p.is_file() else None


def size_binding(run_root: Path, st: Mapping[str, Any]) -> dict[str, Any]:
    """F-M1: n was fixed AFTER the canary's check: score/size.json's canary sha256 is the current canary.json's and its
    n the state's."""
    rec = size_record(run_root)
    cp = Path(run_root) / "local-only" / "score" / "canary.json"
    if rec is None or not cp.is_file():
        raise K.Refused(
            "G7 SIZE: score/size.json is absent: n was not fixed after a canary-check (run size)"
        )
    if rec.get("canary_sha256") != K.sha_file(cp) or rec.get("n_by_language") != st.get("n"):
        raise K.Refused(
            "G7 SIZE: score/size.json is not bound to the current score/canary.json and n (n was fixed before this "
            "canary-check)"
        )
    return rec


def remaining_cost(run_root: Path, env: Env, st: Mapping[str, Any]) -> str:
    """OQ-L3's "cost of the remaining shards": B1's size rule on the canary's measured values (computed, nothing
    fixed), the projection of the reads not yet made (A-11 / OD-7: the canary counted once, by its actual billed
    tokens); a size under the minimum gives its M12 total at the minimum less the canary's actual."""
    try:
        res = size_result(run_root, env, st)
        rem, at = int(res["projection_remaining"]), f"n {res['n']}"
        total = int(res["m12_total"])
    except K.Refused as exc:
        r = getattr(exc, "result", None)
        if not isinstance(r, Mapping) or "cost_at_minimum" not in r:
            raise
        total = int(r["cost_at_minimum"])
        rem = max(0, total - int(r.get("canary_billed") or 0))
        at = f"the minimum n {r.get('chunks_min_per_language')}"
    return (
        f"{rem:,} billed tokens (the size rule's projection of the reads not yet made at {at}; M12 total "
        f"{total:,} with the canary's actual)"
    )
