"""M12 KIT, THE XC3 NAMES TOP-UP ROUND (B-NAMES; DESIGN-XC3 r1 sections 2.1-2.8; owner R-146-46; controllers D-1516,
D-1525).

THE ROUND. A run root that holds ``XC3-ARMS.json`` (ARMS_FILE) is an xc3 names round: the M12 kit's own units, render,
prompt, collect, trigger, consolidate, plants, meter and audit run it UNCHANGED, on the SAME draw of record (6fb3afaa),
in TWO BLOCKS read in one round (r1 2.2): BLOCK S = the record's prefix (n of record: 37 a language, read from its
m12.json; DESIGN-XC3 2.1) and BLOCK H, held out = the draw order's slice [40, 77) (positions 41..77 a language; 38..40
skipped). Every unit carries its DRAW position and its block in units.json (a private table: a reader's input carries
neither); the canary is the round's largest unit (alone, first) and block S's first 8 positions; main reads every
other unit; the state's n is block H's end.
  units   one unit = one drawn chunk with EVERY distinct surface any present arm listed (T1, T2, X, A, B, C: CD-1 puts
          T2 in), pooled by the PINNED m12.prefix / m12.side_entities / m12.pooled_units (block H: the order's slice,
          the one new line), arm, model, kind, block and old / new never shown (2.3); a new kit seed SEED
          ("xc3-m12kit-1"), so no id of the round of record recurs (uids, sids, plant ids, file tokens);
  arms    XC3-ARMS.json, the CONFIG that maps each arm to its Leg R run directory (written by ``xc3-arms``, or by hand;
          validated at every door): an arm's identity is READ from its run.json (``prompt_variant`` and ``run``), never
          from a directory name (EVAL.29): T1 / T2 today's prompt (variant none, run T1 / T2), X xp1, A xp2a, B xp2b,
          C xp2c (each candidate run X of its own arm file, DESIGN-XC3 1.3). An arm whose legs could not run is
          {"absent": "<why, with a D-row>"} (1.5's "could not be run on real documents"); T1 and X never (the
          regression door's arms). A rehearsal root may map an arm to a STAND-IN (any run, "stand_in": true) and may
          name its own record and material; a real root may not;
  doors   G0 the controller's GO file at the XC3 KIT TAG; G1 the pins, the clean tree and the XC3-FREEZE's NEWEST
          stamp (XC3-FREEZE-2.json if present, else XC3-FREEZE.json; schema xc3-freeze/1), READ: it must pin the names
          lane s146-xc3 at this HEAD and the scorecard lane s146-xc3card at its branch's current head (RV-XC3D-R1 n2;
          D-1531 m3), and its sha256 is bound at freeze; G2 units.json bound to the draw, the manifest, the arms config and every present run (run
          id, side file) and the record (labels, m12.json), the runs' engine identities EQUAL (sidefile
          .identity_problems; never a mix); G3 the kit door re-run at the kit head (door --out <run>/local-only/door);
          G4 the reader type; G5 PRINTS (billed so far and the wave's projection; no ceiling refuses: R-146-46);
          G6 L3-C and G7 SIZE are OFF (2.4: n fixed by the draw of record; no T_nn stop). The canary stays (the first 8
          positions a language, LANE.14) with its KNOWN-ANSWER STOP (A-5, an instrument stop); the transcript audit,
          the meter of record (information) and every refusal of a malformed output stay.
  items   THE PER-UNIT ALLOWANCE (controller D-1530 (c), D-1531 m1): one typed value on the staging verbs
          (``--unit-items N``, default UNIT_ITEMS_DEFAULT 160, refused above UNIT_ITEMS_MAX 256): a unit may hold at
          most N items; a unit over the packed room (160 less the 8 plants' items: 152) is staged ALONE with its 8
          plants; every other shard keeps the kit's 160 (render.ITEMS_CAP and the M12 path unchanged). THE CANARY
          RULE: the round's LARGEST unit (by items, then rendered bytes; any block, any language) is staged alone in
          the FIRST shard of each canary slot, before positions 0-7 (R-136-69 canary-first): a reader truncation or a
          malformed output on it means the unit is split, never a higher allowance (D-1530 (c)); main never re-reads
          it.
  score   ``score --run R`` on an xc3 root runs the names scorer eval/tools/xc3/names.py (2.5-2.8, the regression door).
Counts and words on every printed line; ids, surfaces and paths of text only under local-only/ (LANE.09). No model,
no network, no DB. Rule IDs: EVAL.29 (arm from run.json), LANE.04, LANE.09, LANE.14, LANE.16, PLANE.24 (one identity),
EVAL.10 (no reading switches anything), R-146-46 (no spend cap, no automatic fail).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from m12kit import common as K
from m12kit import gates as G
from m12kit import state as ST

ARMS_FILE = "XC3-ARMS.json"
ARMS_SCHEMA = "xc3-names-arms/1"
#: the round's kit seed (DESIGN-XC3 2.3: "new kit seed xc3-m12kit-1")
SEED = "xc3-m12kit-1"
#: the controller's tag for the names kit at its reviewed head (G0)
KIT_TAG = "m-xc3-names-kit"
#: the arms in their order (DESIGN-XC3 0.3, CD-1); the variant each must carry in run.json; its side-row role (1.3)
ARMS = ("T1", "T2", "X", "A", "B", "C")
VARIANT: dict[str, str | None] = {
    "T1": None,
    "T2": None,
    "X": "xp1",
    "A": "xp2a",
    "B": "xp2b",
    "C": "xp2c",
}
ROLE = {"T1": "T1", "T2": "T2", "X": "X", "A": "X", "B": "X", "C": "X"}
#: the regression door's arms (2.7): never absent
REQUIRED = ("T1", "X")
#: the arms' scorer groups: today's prompt is T1 and T2 pooled (2.7)
GROUPS = ("T", "X", "A", "B", "C")
#: THE M12 ROUND OF RECORD (read only; never written: DESIGN-XC3 2.1): its labels (RV-M12FIG PASS), its m12.json (the
#: regression door's figures and the fixed n), its freeze (the T1 / X runs and side files the labels were read on)
RECORD_RUN = K.RUN
RECORD_LABELS = RECORD_RUN / "local-only" / "labels" / "labels.json"
RECORD_LABELS_SHA256 = "1a92d066329d8cc7988f162531be37b7f58834bcef43550e08dd068167d9b152"
RECORD_M12 = RECORD_RUN / "local-only" / "score" / "m12.json"
RECORD_M12_SHA256 = "e0b8e84091bb70fbccc3d8e89f1176ca3e1263b5c45465cf53113b97d2ee7e6a"
RECORD_FREEZE = RECORD_RUN / "local-only" / "frozen" / "freeze.json"
RECORD_FREEZE_SHA256 = "ee9a006dc20ead81bf63fff6ceec21a69337a23724d503956d2867b3bd723799"
#: the Leg R runs of record (T1 / X: common's; T2 beside them, the same leg)
RUN_T2 = K.RUN_T1.parent.parent / "R-T2" / "20261208T020533Z-4bdb99-T2"
RECORD_DIRS = {"T1": K.RUN_T1, "T2": RUN_T2, "X": K.RUN_X}
#: DESIGN-XC3 4.9 and RV-XC3D-R1 n2: the freeze of the comparison, two stamps of one schema (the controller's): stamp
#: 1 (before the first candidate call) and stamp 2 (after the scorer lanes' review: it pins s146-xc3 and s146-xc3card).
#: G1 reads the NEWEST present (stamp 2, else stamp 1) and binds its sha256 at freeze
XC3_FREEZE = Path("/home/user/km-runs/s146/xc3/XC3-FREEZE.json")
XC3_FREEZE_2 = Path("/home/user/km-runs/s146/xc3/XC3-FREEZE-2.json")
XC3_FREEZE_SCHEMA = "xc3-freeze/1"
#: the lanes G1 needs pinned in the stamp at their current heads (D-1531 m3): the names kit (this lane: its HEAD) and
#: the scorecard (its branch's head)
NAMES_LANE = "s146-xc3"
CARD_LANE = "s146-xc3card"
FREEZE_LANES = (NAMES_LANE, CARD_LANE)
#: where the candidate legs write (``xc3-arms --search``; RUNBOOK-XC3-ARMS: the sitting dir S, Leg R runs at
#: S/R-<variant>/out/local-only/R-X/<leg id>-X/; the S-* Leg S runs and the derive copies are filtered by run.json)
SEARCH_DEFAULT = Path("/home/user/km-runs/s146/xc3/s1")
#: the per-unit item allowance (controller D-1530 (c): "may rise to at most 256 for this round only"; D-1531 m1)
UNIT_ITEMS_DEFAULT = 160
UNIT_ITEMS_MAX = 256
#: the series of record a names round never writes into
FORBIDDEN = (Path("/home/user/km-runs/s146/xb2"),)
FREEZE_SCHEMA = "xp-m12kit-freeze/1"
#: DESIGN-XC3 r1 2.2: BLOCK S = the record's prefix (draw positions 1..37 a language: [0, n of record)); BLOCK H, held
#: out = draw positions 41..77 a language ([40, 77) 0-based: the draw order's slice; positions 38..40 skipped, the
#: candidates' author opened them). Positions as the draw counts them; every unit carries its block (private tables
#: only: units.json and the label files, never a reader's input)
BLOCK_H = (40, 77)
BLOCKS = ("S", "H")
G_DRAW_SCHEMA = "xp-m12-draw/1"
SPEND_WORD = (
    "SPEND (owner R-146-46): the Opus spend cap is WAIVED for this series; the meter of record (the pinned oi791s1 "
    "meter, billed = the four usage fields) prints billed tokens before every wave; NO ceiling refuses a wave"
)


def is_xc3(run_root: Path) -> bool:
    return (Path(run_root) / ARMS_FILE).is_file()


# ================================================================================================== the allowance
def unit_items_of(value: int | None) -> int:
    """The per-unit item allowance of an xc3 staging verb (``--unit-items``; D-1530 (c), D-1531 m1): the typed value,
    else UNIT_ITEMS_DEFAULT; refused unless a whole number from 1 to UNIT_ITEMS_MAX."""
    v = UNIT_ITEMS_DEFAULT if value is None else value
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise K.Refused("--unit-items takes a positive whole number of items")
    if v > UNIT_ITEMS_MAX:
        raise K.Refused(
            f"--unit-items {v} is above {UNIT_ITEMS_MAX} (controller D-1530 (c): at most {UNIT_ITEMS_MAX} for this "
            "round; a larger unit is split, never read whole)"
        )
    return v


def unit_items_line(v: int, typed: bool) -> str:
    from m12kit import render as R

    return (
        f"XC3 UNIT ITEMS: per-unit allowance {int(v)} items ({'typed' if typed else 'the default'}; at most "
        f"{UNIT_ITEMS_MAX}, D-1530 (c)): a unit over the shard room (the kit's {R.ITEMS_CAP} less its "
        f"{R.PLANTS_A_SHARD} plants' items) is staged alone with its plants; every other shard keeps {R.ITEMS_CAP}"
    )


def lead_unit(units_doc: Mapping[str, Any]) -> dict[str, Any] | None:
    """THE CANARY RULE's unit (D-1530 (c)): the round's LARGEST unit with an item, any block and language, by items,
    then rendered bytes (render.nbytes: its INPUT line), then uid (deterministic). None when no unit has an item."""
    from m12kit import render as R

    rows = [
        dict(u) for us in (units_doc.get("by_language") or {}).values() for u in us if u["items"]
    ]
    if not rows:
        return None
    return min(rows, key=lambda u: (-len(u["items"]), -R.nbytes(u), str(u["uid"])))


def lead_line(lead: Mapping[str, Any] | None) -> str:
    from m12kit import render as R

    if lead is None:
        return "XC3 CANARY RULE: no unit holds an item (nothing to stage first)"
    return (
        f"XC3 CANARY RULE (D-1530 (c); R-136-69): the round's largest unit ({lead['language']}, block "
        f"{lead.get('block')}, {len(lead['items'])} items, {R.nbytes(lead)} bytes) is staged ALONE in the first shard "
        "of each canary slot, before positions 0-7: a reader truncation or a malformed output on it means the unit is "
        "split (S6), never a higher allowance"
    )


def seed_of(run_root: Path) -> str:
    return SEED if is_xc3(run_root) else G.KIT_SEED


def _guard_root(run_root: Path) -> None:
    r = Path(run_root).resolve()
    for f in FORBIDDEN:
        if r == f or f in r.parents:
            raise K.Refused(
                "XC3: the run root lies in the series of record (read only to a names round)"
            )


# ================================================================================================== the arms config
@dataclass(frozen=True)
class Arm:
    """One arm of the round: its run (absent: the why), the identity READ from run.json (EVAL.29)."""

    label: str
    dir: Path | None
    run_id: str | None = None
    role: str | None = None
    variant: str | None = None
    side_sha256: str | None = None
    stand_in: bool = False
    absent: str | None = None


@dataclass(frozen=True)
class Round:
    """An xc3 round: its arms, its material and the record it reuses (of record on a real root)."""

    root: Path
    config_sha256: str
    arms: dict[str, Arm]
    draw: Path
    manifest: Path
    record_labels: Path
    record_m12: Path
    record_freeze: Path
    of_record: bool
    notes: tuple[str, ...] = ()
    block_h: tuple[int, int] = BLOCK_H

    def present(self) -> list[str]:
        return [a for a in ARMS if self.arms[a].dir is not None]


def _sf() -> Any:
    from xprompt import sidefile as SF

    return SF


def _load_arm(label: str, spec: Mapping[str, Any], rehearsal: bool) -> tuple[Arm, Any]:
    keys = set(spec)
    if not keys <= {"dir", "absent", "stand_in"} or ("dir" in keys) == ("absent" in keys):
        raise K.Refused(f"XC3 ARMS: arm {label}: exactly one of dir / absent (and stand_in)")
    stand_in = bool(spec.get("stand_in"))
    if stand_in and not rehearsal:
        raise K.Refused(f"XC3 ARMS: arm {label} is a stand-in: a real root reads only real arms")
    if "absent" in spec:
        why = str(spec["absent"])
        if label in REQUIRED:
            raise K.Refused(
                f"XC3 ARMS: arm {label} cannot be absent (the regression door reads it)"
            )
        if not rehearsal and not G.D_ROW.search(why):
            raise K.Refused(f"XC3 ARMS: arm {label} is absent without a D-row")
        return Arm(label, None, absent=why), None
    d = Path(str(spec["dir"]))
    SF = _sf()
    try:
        run = SF.load_run(d)
    except (ValueError, OSError) as exc:
        raise K.Refused(
            f"XC3 ARMS: arm {label}: no readable run.json ({type(exc).__name__})"
        ) from exc
    rj = run.run_json
    role, variant = str(rj.get("run")), rj.get("prompt_variant")
    if not stand_in:
        if role != ROLE[label]:
            raise K.Refused(
                f"XC3 ARMS: arm {label}: run.json names run {role!r}, not {ROLE[label]} (EVAL.29)"
            )
        if variant != VARIANT[label]:
            raise K.Refused(
                f"XC3 ARMS: arm {label}: run.json prompt_variant {variant!r}, not {VARIANT[label]!r} (EVAL.29)"
            )
        if rj.get("leg") != "R":
            raise K.Refused(f"XC3 ARMS: arm {label}: not a Leg R run")
    probs = [] if stand_in else SF.read_door(run, not_a_reading=rehearsal)
    if probs:
        raise K.Refused(f"XC3 ARMS: arm {label}: " + "; ".join(probs))
    side = run.path("side")
    if not side.is_file():
        raise K.Refused(f"XC3 ARMS: arm {label}: the run has no side file")
    arm = Arm(
        label,
        d,
        run_id=run.run_id,
        role=role,
        variant=None if variant is None else str(variant),
        side_sha256=K.sha_file(side),
        stand_in=stand_in,
    )
    return arm, run


def load_round(run_root: Path) -> Round:
    """The round's config, validated: every arm named once (ARMS), each read from its run.json; distinct runs (a
    stand-in excepted); on a real root no stand-in, no own record or material, and the runs' engine identities equal
    (PLANE.24: a rehearsal prints a difference as a note)."""
    run_root = Path(run_root)
    _guard_root(run_root)
    p = run_root / ARMS_FILE
    if not p.is_file():
        raise K.Refused(f"XC3: no {ARMS_FILE} in the run root (not an xc3 round)")
    rehearsal = K.is_rehearsal(run_root)
    try:
        cfg = K.read_json(p)
    except (ValueError, OSError) as exc:
        raise K.Refused(f"XC3 ARMS: {ARMS_FILE} is not JSON") from exc
    if not isinstance(cfg, dict) or cfg.get("schema") != ARMS_SCHEMA:
        raise K.Refused(f"XC3 ARMS: {ARMS_FILE} is not {ARMS_SCHEMA}")
    extra = set(cfg) - {"schema", "arms", "record", "material", "block_h", "note"}
    if extra:
        raise K.Refused(f"XC3 ARMS: unknown keys {sorted(extra)}")
    if not rehearsal and ({"record", "material", "block_h"} & set(cfg)):
        raise K.Refused(
            "XC3 ARMS: a real root reads the record, the material and the blocks of record only"
        )
    arms_cfg = cfg.get("arms")
    if not isinstance(arms_cfg, dict) or sorted(arms_cfg) != sorted(ARMS):
        raise K.Refused(f"XC3 ARMS: arms must name exactly {', '.join(ARMS)}")
    arms: dict[str, Arm] = {}
    runs: list[Any] = []
    for label in ARMS:
        spec = arms_cfg[label]
        if not isinstance(spec, dict):
            raise K.Refused(f"XC3 ARMS: arm {label} is not an object")
        arm, run = _load_arm(label, spec, rehearsal)
        arms[label] = arm
        if run is not None and not arm.stand_in:
            runs.append(run)
    ids = [a.run_id for a in arms.values() if a.run_id is not None and not a.stand_in]
    if len(set(ids)) != len(ids):
        raise K.Refused("XC3 ARMS: two arms name the same run")
    notes: list[str] = []
    probs = _sf().identity_problems(runs)
    if probs:
        if not rehearsal:
            raise K.Refused(
                "G2 MATERIAL: the arms' engine identities differ or are unread (never a mix of identities, "
                "DESIGN-XC3 1.2 R6): " + "; ".join(probs)
            )
        notes.append(f"XC3 rehearsal: identity problems {len(probs)} (printed, not refused)")
    rec = cfg.get("record") or {}
    mat = cfg.get("material") or {}
    bh = cfg.get("block_h", list(BLOCK_H))
    if not (isinstance(bh, list) and len(bh) == 2 and all(isinstance(v, int) for v in bh)):
        raise K.Refused("XC3 ARMS: block_h is not [start, end]")
    return Round(
        root=run_root,
        config_sha256=K.sha_file(p),
        arms=arms,
        draw=Path(mat.get("draw", K.DRAW)),
        manifest=Path(mat.get("manifest", K.MANIFEST)),
        record_labels=Path(rec.get("labels", RECORD_LABELS)),
        record_m12=Path(rec.get("m12", RECORD_M12)),
        record_freeze=Path(rec.get("freeze", RECORD_FREEZE)),
        of_record=not rehearsal,
        notes=tuple(notes),
        block_h=(int(bh[0]), int(bh[1])),
    )


def record_problems(rnd: Round) -> list[str]:
    """The record of a real root is the M12 round of record by sha256 (labels, m12.json, freeze) and the material the
    draw and manifest of record; T1 and X are the record's runs (its freeze's run ids and side files)."""
    out: list[str] = []
    pins_ = (
        (rnd.record_labels, RECORD_LABELS_SHA256, "the record's labels"),
        (rnd.record_m12, RECORD_M12_SHA256, "the record's m12.json"),
        (rnd.record_freeze, RECORD_FREEZE_SHA256, "the record's freeze.json"),
        (rnd.draw, G.DRAW_SHA256, "the draw"),
        (rnd.manifest, G.MANIFEST_SHA256, "the manifest"),
    )
    for p, sha, what in pins_:
        if not p.is_file():
            out.append(f"{what} is absent")
        elif rnd.of_record and K.sha_file(p) != sha:
            out.append(f"{what} is not of record (sha256 differs)")
    if out:
        return out
    fz = K.read_json(rnd.record_freeze).get("inputs") or {}
    for label in REQUIRED:
        a = rnd.arms[label]
        if (fz.get("runs") or {}).get(label) != a.run_id:
            out.append(f"arm {label} is not the record's {label} run")
        if (fz.get("side_sha256") or {}).get(label) != a.side_sha256:
            out.append(f"arm {label}'s side file is not the record's")
    return out


def record_n(rnd: Round) -> dict[str, int]:
    """The record's fixed n (m12.json's "n"; 37 a language of record): the size of the top-up (2.1)."""
    n = K.read_json(rnd.record_m12).get("n")
    if not isinstance(n, dict) or not n or any(int(v) < 1 for v in n.values()):
        raise K.Refused("XC3: the record's m12.json carries no n")
    return {str(k): int(v) for k, v in sorted(n.items())}


def config_doc(arms: Mapping[str, Mapping[str, Any]], note: str | None = None) -> dict[str, Any]:
    doc: dict[str, Any] = {"schema": ARMS_SCHEMA, "arms": {k: dict(arms[k]) for k in ARMS}}
    if note:
        doc["note"] = note
    return doc


def _candidates(search: Path) -> dict[str, list[Path]]:
    """Leg R run directories under ``search`` by run.json: variant, run X, leg R, live, not void, of record, not a
    canary-only, --limit-units or --limit-docs run (EVAL.29: never a directory name)."""
    out: dict[str, list[Path]] = {a: [] for a in ("A", "B", "C")}
    want = {VARIANT[a]: a for a in out}
    for rj in sorted(Path(search).rglob("run.json")):
        try:
            r = json.loads(rj.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if not isinstance(r, dict) or r.get("schema") != "xp-run/1":
            continue
        arm = want.get(r.get("prompt_variant"))
        if arm is None or r.get("leg") != "R" or r.get("run") != "X":
            continue
        if (
            r.get("adapter") != "live"
            or r.get("void")
            or r.get("of_record") is False
            or r.get("canary_only")
            or r.get("limit_units") is not None
            or r.get("limit_docs") is not None
        ):
            continue
        out[arm].append(rj.parent)
    return out


def write_arms(
    run_root: Path,
    *,
    assign: Mapping[str, Path] | None = None,
    absent: Mapping[str, str] | None = None,
    search: Path | None = SEARCH_DEFAULT,
) -> list[str]:
    """``xc3-arms --run R``: XC3-ARMS.json written ONCE: T1 / T2 / X the Leg R runs of record unless assigned; each
    candidate assigned (``--arm A=DIR``), declared absent (``--absent A=<why with a D-row>``), or found under
    ``search`` as exactly ONE run.json of its variant (none or two or more: refused, counts named). Validated by
    ``load_round`` before it stays (a refusal removes it)."""
    run_root = Path(run_root)
    _guard_root(run_root)
    p = run_root / ARMS_FILE
    if p.exists():
        raise K.Refused(f"XC3 ARMS: {ARMS_FILE} exists (written once)")
    assign = dict(assign or {})
    absent = dict(absent or {})
    bad = sorted((set(assign) | set(absent)) - set(ARMS))
    if bad or set(assign) & set(absent):
        raise K.Refused(f"XC3 ARMS: an arm is unknown or both assigned and absent ({bad})")
    found = _candidates(search) if search is not None and Path(search).is_dir() else {}
    arms: dict[str, dict[str, Any]] = {}
    lines: list[str] = []
    for label in ARMS:
        if label in absent:
            arms[label] = {"absent": absent[label]}
        elif label in assign:
            arms[label] = {"dir": str(Path(assign[label]).resolve())}
        elif label in RECORD_DIRS:
            arms[label] = {"dir": str(RECORD_DIRS[label])}
        else:
            hits = found.get(label, [])
            if len(hits) != 1:
                raise K.Refused(
                    f"XC3 ARMS: arm {label} ({VARIANT[label]}): {len(hits)} Leg R runs of record found under the "
                    "search root (exactly one is read; else --arm or --absent)"
                )
            arms[label] = {"dir": str(hits[0].resolve())}
    run_root.mkdir(parents=True, exist_ok=True)
    K.write_text(p, K.dumps(config_doc(arms)))
    try:
        rnd = load_round(run_root)
    except K.Refused:
        p.unlink()
        raise
    for label in ARMS:
        a = rnd.arms[label]
        lines.append(
            f"XC3 ARMS {label}: "
            + (
                "absent (" + str(a.absent) + ")"
                if a.dir is None
                else f"run {a.run_id} variant {a.variant} role {a.role}"
            )
        )
    return [*lines, f"XC3 ARMS written once: {ARMS_FILE} sha256 {rnd.config_sha256}"]


# ================================================================================================== the sides
def sides(rnd: Round) -> dict[str, dict[str, dict[str, list[dict[str, Any]]]]]:
    """arm -> the PINNED m12.side_entities of its run (role read from run.json; checked on every row)."""
    from xprompt import m12

    out: dict[str, dict[str, dict[str, list[dict[str, Any]]]]] = {}
    for label in rnd.present():
        a = rnd.arms[label]
        assert a.dir is not None and a.role is not None
        try:
            out[label] = m12.side_entities(a.dir, a.role)
        except Exception as exc:  # m12's MG.Refused, an unreadable side file
            raise K.Refused(f"XC3: arm {label}'s side file: {type(exc).__name__}: {exc}") from exc
    return out


def merged(
    side_by_arm: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """chunk -> surface -> [] over every arm: the pooled surface set (records dropped; only the keys are pooled)."""
    out: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for _label, side in sorted(side_by_arm.items()):
        for cid, ents in side.items():
            d = out.setdefault(str(cid), {})
            for s in ents:
                d.setdefault(str(s), [])
    return out


def block_slices(
    rnd: Round, draw_doc: Mapping[str, Any], n: Mapping[str, int]
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """block -> lang -> the draw order's rows: S = the PINNED m12.prefix at the record's n; H = the order's slice
    [block_h) (r1 2.8: "the slice is the one new line beside m12.prefix"). Refuses an H that overlaps S or runs past a
    language's order."""
    from xprompt import m12

    try:
        pref = m12.prefix(draw_doc, dict(n))
    except Exception as exc:  # m12's MG.Refused
        raise K.Refused(f"XC3 units: {type(exc).__name__}: {exc}") from exc
    a, b = rnd.block_h
    held: dict[str, list[dict[str, Any]]] = {}
    for lang, blk in sorted((draw_doc.get("by_language") or {}).items()):
        if lang not in pref:
            continue
        order = list(blk["order"])
        if a < len(pref[lang]) or b <= a or b > len(order):
            raise K.Refused(
                f"XC3 units: block H [{a}, {b}) does not fit {lang}'s order after block S"
            )
        held[lang] = order[a:b]
    return {"S": pref, "H": held}


def build_units(
    rnd: Round, rules: Mapping[str, Any], n: Mapping[str, int], frames: Any, kit: Any
) -> dict[str, Any]:
    """units.json of the round, BOTH blocks (r1 2.2, 2.8): per block the PINNED m12.pooled_units over the arms' merged
    surfaces (the pinned union, sorted) on its rows of the draw, then the kit's units_from_pooled at SEED (2.3); each
    unit's "position" is its DRAW position (block H's from block_h's start) and "block" its block (private: a reader's
    input carries neither). The state's n is block H's end (main reads every unit past the canary)."""
    from xprompt import m12

    m12.check(rules)
    draw_doc = K.read_json(rnd.draw)
    if draw_doc.get("schema") != G_DRAW_SCHEMA:
        raise K.Refused("XC3: the draw is not an M12 draw")
    rows = block_slices(rnd, draw_doc, n)
    sd = merged(sides(rnd))
    by_lang: dict[str, list[dict[str, Any]]] = {}
    for block in BLOCKS:
        off = 0 if block == "S" else rnd.block_h[0]
        units = kit.units.units_from_pooled(m12.pooled_units(rows[block], sd, {}), frames, SEED)
        for lang, us in sorted(units.items()):
            for u in us:
                by_lang.setdefault(lang, []).append(
                    dict(u) | {"position": int(u["position"]) + off, "block": block}
                )
    uids = [u["uid"] for us in by_lang.values() for u in us]
    if len(set(uids)) != len(uids):
        raise K.Refused("XC3 units: two units share a uid (a chunk in both blocks: kit defect)")
    return {
        "schema": G.UNITS_SCHEMA,
        "round": "xc3",
        "draw_sha256": K.sha_file(rnd.draw),
        "frames_sha256": frames.sha256,
        "seed": SEED,
        "n": {lang: rnd.block_h[1] for lang in sorted(by_lang)},
        "blocks": {
            "S": {lang: [0, int(n[lang])] for lang in sorted(by_lang)},
            "H": {lang: list(rnd.block_h) for lang in sorted(by_lang)},
        },
        "runs": {a: rnd.arms[a].run_id for a in rnd.present()},
        "side_sha256": {a: rnd.arms[a].side_sha256 for a in rnd.present()},
        "arms_config_sha256": rnd.config_sha256,
        "by_language": by_lang,
    }


def record_keys(rnd: Round) -> set[tuple[str, str]]:
    lab = K.read_json(rnd.record_labels)
    if lab.get("schema") != "xp-m12-labels/1":
        raise K.Refused("XC3: the record's label file is not xp-m12-labels/1")
    return {(str(r["chunk_id"]), str(r["surface"])) for r in lab.get("units") or []}


def freeze(run_root: Path, env: G.Env) -> list[str]:
    """``freeze --run R`` on an xc3 root: plants at SEED (the ROWS kit's 48 known answers, new ids), then units.json
    at the record's n and freeze.json (both ONCE), and n fixed in state.json (G7 off: n is the record's). Refuses when
    the record's surfaces are not all in the pool (a moved T1 / X run), or a door of the record fails."""
    from xprompt import legr_score as LS

    run_root = Path(run_root)
    rnd = load_round(run_root)
    probs = record_problems(rnd)
    if probs:
        raise K.Refused("G2 MATERIAL (xc3 record): " + "; ".join(probs))
    lo = G.lo_of(run_root)
    fz = lo / "frozen"
    for name in ("units.json", "freeze.json"):
        if (fz / name).exists():
            raise K.Refused(f"frozen/{name} exists: written once")
    if not (fz / "rubric-m12.txt").is_file():
        raise K.Refused("frozen/rubric-m12.txt is absent: rubric comes before freeze")
    st = ST.load(run_root)
    if st["waves"] or st.get("n") is not None:
        raise K.Refused("XC3 freeze: the round's state is not empty")
    xf_sha: str | None = None
    xf_name: str | None = None
    if rnd.of_record:
        sprobs = stamp_problems(env.git)
        sp = stamp_path()
        if sprobs or sp is None:
            raise K.Refused("G1 PINS (xc3): " + "; ".join(sprobs or ["no XC3-FREEZE stamp"]))
        xf_sha, xf_name = K.sha_file(sp), sp.name
    rules = G.rules()
    n = record_n(rnd)
    try:
        frames = LS.load_frames(rnd.manifest)
    except Exception as exc:  # legr_score.ScoreRefused, an unreadable manifest
        raise K.Refused(f"XC3 freeze: {type(exc).__name__}: {exc}") from exc
    doc = build_units(rnd, rules, n, frames, env.kit)
    keys = {
        (str(u["chunk_id"]), str(it["text"]))
        for us in doc["by_language"].values()
        for u in us
        if u["block"] == "S"
        for it in u["items"]
    }
    rk = record_keys(rnd)
    missing = rk - keys
    if missing:
        raise K.Refused(
            f"XC3 freeze: {len(missing)} surface(s) of the record are not in block S's pooled units (a moved T1 / X "
            "run)"
        )
    if not (fz / "plants.json").exists():
        env.kit.plants.freeze(lo, env.kit.plants.build(SEED))
    text = K.dumps(doc)
    from m12kit import pins

    counts: dict[str, dict[str, int]] = {}
    for (lang, block), us in sorted(
        ((lang, b), [u for u in us_ if u["block"] == b])
        for lang, us_ in doc["by_language"].items()
        for b in BLOCKS
    ):
        items = [(str(u["chunk_id"]), str(it["text"])) for u in us for it in u["items"]]
        counts[f"{lang} {block}"] = {
            "units": len(us),
            "items": len(items),
            "items_of_record": sum(1 for k in items if k in rk),
            "items_new": sum(1 for k in items if k not in rk),
            "units_without_items": sum(1 for u in us if not u["items"]),
            "documents": len({u["doc_id"] for u in us}),
            "max_items_a_unit": max((len(u["items"]) for u in us), default=0),
        }
    record = {
        "schema": FREEZE_SCHEMA,
        "round": "xc3",
        "seed": SEED,
        "inputs": {
            "draw_sha256": doc["draw_sha256"],
            "manifest_sha256": K.sha_file(rnd.manifest),
            "frames_sha256": doc["frames_sha256"],
            "rules_sha256": K.sha_file(K.RULES),
            "runs": doc["runs"],
            "side_sha256": doc["side_sha256"],
            "arms_config_sha256": rnd.config_sha256,
            "record_labels_sha256": K.sha_file(rnd.record_labels),
            "record_m12_sha256": K.sha_file(rnd.record_m12),
            "record_freeze_sha256": K.sha_file(rnd.record_freeze),
            "xc3_freeze_sha256": xf_sha,
            "xc3_freeze_stamp": xf_name,
            "rubric_rows_sha256": K.sha_file(pins.path("rubric_rows")),
            "addendum_sha256": K.sha_file(pins.path("addendum")),
            "unit_xp1_sha256": K.sha_file(pins.path("unit_xp1")),
            "unit_xp1_lines_sha256": pins.UNIT_XP1_LINES_SHA256,
        },
        "frozen": {
            "rubric-m12.txt": K.sha_file(fz / "rubric-m12.txt"),
            "plants.json": K.sha_file(fz / "plants.json"),
            "units.json": K.sha_text(text),
        },
        "n": doc["n"],
        "blocks": doc["blocks"],
        "counts": counts,
    }
    K.write_once(fz / "units.json", text)
    K.write_once(fz / "freeze.json", K.dumps(record))
    ST.save(run_root, ST.with_n(st, doc["n"]))
    lines_items = _freeze_items_lines(doc, G.plant_pool(run_root))
    arms = " ".join(
        f"{a}={'absent' if rnd.arms[a].dir is None else ('stand-in' if rnd.arms[a].stand_in else 'run')}"
        for a in ARMS
    )
    return (
        [*rnd.notes, f"XC3 FREEZE arms: {arms}"]
        + [
            f"XC3 FREEZE {key} (block): units {c['units']} items {c['items']} (of record {c['items_of_record']}, "
            f"new {c['items_new']}) documents {c['documents']} largest unit {c['max_items_a_unit']} items"
            for key, c in sorted(counts.items())
        ]
        + lines_items
        + [
            f"XC3 FREEZE written once: frozen/units.json, frozen/freeze.json; block S = the record's n "
            f"({' '.join(f'{k} {v}' for k, v in sorted(n.items()))}), block H = draw positions "
            f"{rnd.block_h[0] + 1}..{rnd.block_h[1]} a language; G7 off (DESIGN-XC3 2.4); the state's n is block H's end"
        ]
    )


def _freeze_items_lines(doc: Mapping[str, Any], pool: Sequence[Mapping[str, Any]]) -> list[str]:
    """Freeze's print of the allowance's inputs (D-1531 m1): the largest unit (the canary's first) and the count of
    units over the shard room (each staged alone). Counts and words only."""
    from m12kit import render as R

    over = 0
    for lang, us in sorted((doc.get("by_language") or {}).items()):
        try:
            room = R.ITEMS_CAP - R.plant_items_reserve(R.plants_of(pool, lang))
        except K.Refused:  # a language without its 8 plants refuses at staging, not here
            room = R.ITEMS_CAP - R.PLANTS_A_SHARD
        over += sum(1 for u in us if len(u["items"]) > room)
    lead = lead_unit(doc)
    if lead is None:
        return ["XC3 FREEZE the largest unit: none (no unit holds an item)"]
    return [
        f"XC3 FREEZE the largest unit: {lead['language']} block {lead.get('block')}, {len(lead['items'])} items, "
        f"{R.nbytes(lead)} bytes (the canary reads it first, alone; the staging verbs' --unit-items must be at least "
        f"{len(lead['items'])} and at most {UNIT_ITEMS_MAX}: D-1530 (c)); units over the shard room (each staged "
        f"alone): {over}"
    ]


# ================================================================================================== the freeze stamp
_HEX40 = re.compile(r"\A[0-9a-f]{40}\Z")
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")


def stamp_path() -> Path | None:
    """The NEWEST XC3-FREEZE stamp present: XC3-FREEZE-2.json, else XC3-FREEZE.json, else None."""
    for p in (XC3_FREEZE_2, XC3_FREEZE):
        if p.is_file():
            return p
    return None


def branch_head(name: str) -> str | None:
    """A lane's current head: its branch's commit in this repository (worktrees share refs), or None."""
    res = G._git(["rev-parse", "--verify", "-q", f"refs/heads/{name}^{{commit}}"], K.LANE)  # noqa: SLF001
    h = res.stdout.decode().strip()
    return h if res.returncode == 0 and _HEX40.match(h) else None


def stamp_problems(
    git: G.GitProbe, lane_head: Callable[[str], str | None] | None = None
) -> list[str]:
    """G1's READ of the newest XC3-FREEZE stamp (schema xc3-freeze/1, the controller's; D-1531 m3, RV-XC3D-R1 n2):
    a JSON object of that schema whose "stamp" is the file's (1 or 2), "weights" carries a sha256, "lanes" is a list
    of {"name", "role", "head"} (each name once, each head 40 hex), and the lanes G1 needs (FREEZE_LANES) are pinned
    at their CURRENT heads: s146-xc3 at this checkout's HEAD, s146-xc3card at its branch's head (``lane_head``;
    default ``branch_head``). Stamp 1 pins neither: G1 refuses until stamp 2 is written. Empty = holds."""
    p = stamp_path()
    if p is None:
        return ["XC3-FREEZE.json is absent (DESIGN-XC3 4.9)"]
    want = 2 if p == XC3_FREEZE_2 else 1
    try:
        doc = K.read_json(p)
    except (ValueError, OSError):
        return [f"{p.name} is not JSON"]
    if not isinstance(doc, dict) or doc.get("schema") != XC3_FREEZE_SCHEMA:
        return [f"{p.name} is not {XC3_FREEZE_SCHEMA}"]
    out: list[str] = []
    if doc.get("stamp") != want:
        out.append(f"{p.name} does not say stamp {want}")
    w = doc.get("weights")
    if not isinstance(w, dict) or not _HEX64.match(str(w.get("sha256") or "")):
        out.append(f"{p.name} pins no weights sha256")
    lanes = doc.get("lanes")
    if not isinstance(lanes, list) or not all(
        isinstance(x, dict)
        and isinstance(x.get("name"), str)
        and _HEX40.match(str(x.get("head") or ""))
        and isinstance(x.get("role", ""), str)
        for x in lanes
    ):
        return [*out, f"{p.name}: lanes is not a list of {{name, role, head}} with 40-hex heads"]
    names = [str(x["name"]) for x in lanes]
    if len(set(names)) != len(names):
        out.append(f"{p.name} names a lane twice")
    heads = {str(x["name"]): str(x["head"]) for x in lanes}
    probe = lane_head if lane_head is not None else branch_head
    for name in FREEZE_LANES:
        if name not in heads:
            out.append(
                f"stamp {want} ({p.name}) does not pin lane {name} (stamp 2 pins the scorer lanes: RV-XC3D-R1 n2)"
            )
            continue
        now = git.head() if name == NAMES_LANE else probe(name)
        if now is None:
            out.append(f"lane {name}'s current head is unreadable")
        elif heads[name] != now:
            out.append(f"lane {name} moved: {p.name} pins another head than its current one")
    return out


# ================================================================================================== the doors
def g0_go(run_root: Path, git: G.GitProbe) -> None:
    """G0 (xc3): the controller's GO file names a D-row and HEAD is the XC3 KIT TAG commit."""
    go = Path(run_root) / K.GO_FILE
    if not go.is_file():
        raise K.Refused(f"G0 GO: no {K.GO_FILE} in the run root (the controller's GO)")
    if not G.D_ROW.search(go.read_text(encoding="utf-8")):
        raise K.Refused(f"G0 GO: {K.GO_FILE} names no D-row")
    tag = git.tag_commit(KIT_TAG)
    if tag is None:
        raise K.Refused(f"G0 GO: the KIT TAG {KIT_TAG} is absent")
    if git.head() != tag:
        raise K.Refused(f"G0 GO: the kit head is not the KIT TAG {KIT_TAG} commit")


def g1_pins(
    run_root: Path,
    git: G.GitProbe,
    pins_check: Any,
    lane_head: Callable[[str], str | None] | None = None,
) -> None:
    """G1 (xc3): pins.check() empty, the lane's tracked tree clean, the newest XC3-FREEZE stamp READ (stamp_problems:
    s146-xc3 and s146-xc3card pinned at their current heads) and (after freeze) its sha256 the one freeze.json
    bound."""
    probs = list(pins_check())
    dirty = git.tree_dirty()
    if dirty != 0:
        probs.append(
            f"the lane's tracked tree is not clean ({'unreadable' if dirty < 0 else dirty} line(s))"
        )
    probs += stamp_problems(git, lane_head)
    sp = stamp_path()
    fp = Path(run_root) / "local-only" / "frozen" / "freeze.json"
    if sp is not None and fp.is_file():
        want = (K.read_json(fp).get("inputs") or {}).get("xc3_freeze_sha256")
        if want != K.sha_file(sp):
            probs.append(f"the XC3-FREEZE stamp ({sp.name}) moved since the round's freeze")
    if probs:
        raise K.Refused("G1 PINS (xc3): " + "; ".join(probs))


def g2_material(run_root: Path, rnd: Round | None = None) -> dict[str, Any]:
    """G2 (xc3): units.json bound to the draw, the manifest, the arms config and every present run (run id, side file),
    freeze.json bound to the frozen files and to the record; returns units.json."""
    rnd = rnd or load_round(run_root)
    lo = Path(run_root) / "local-only"
    up = lo / "frozen" / "units.json"
    if not up.is_file():
        raise K.Refused("G2 MATERIAL: frozen/units.json is absent (freeze first)")
    u = K.read_json(up)
    probs = record_problems(rnd)
    if u.get("schema") != G.UNITS_SCHEMA or u.get("round") != "xc3" or u.get("seed") != SEED:
        probs.append("units.json is not an xc3 round's")
    if u.get("draw_sha256") != K.sha_file(rnd.draw):
        probs.append("units.json is not bound to the draw")
    if u.get("arms_config_sha256") != rnd.config_sha256:
        probs.append(f"units.json is not bound to the current {ARMS_FILE}")
    if (u.get("runs") or {}) != {a: rnd.arms[a].run_id for a in rnd.present()}:
        probs.append("units.json is not bound to the arms' runs")
    if (u.get("side_sha256") or {}) != {a: rnd.arms[a].side_sha256 for a in rnd.present()}:
        probs.append("units.json is not bound to the arms' side files")
    if any(
        list(v) != list(rnd.block_h)
        for v in ((u.get("blocks") or {}).get("H") or {"-": []}).values()
    ):
        probs.append("units.json's block H is not the round's")
    probs += G._freeze_problems(lo)  # noqa: SLF001 - the kit's own freeze check, reused
    fp = lo / "frozen" / "freeze.json"
    if fp.is_file():
        inp = K.read_json(fp).get("inputs") or {}
        for key, p in (
            ("record_labels_sha256", rnd.record_labels),
            ("record_m12_sha256", rnd.record_m12),
            ("manifest_sha256", rnd.manifest),
        ):
            if p.is_file() and inp.get(key) != K.sha_file(p):
                probs.append(f"freeze.json is not bound to the current {key[:-7]}")
    if probs:
        raise K.Refused("G2 MATERIAL (xc3): " + "; ".join(probs))
    return u


def common_doors(run_root: Path, env: G.Env, st: Mapping[str, Any]) -> list[str]:
    """Every stage verb's doors on an xc3 root, in order: stopped, G0, G1, G2, G3, G4 (a rehearsal root: the stop and
    G2 only, and it says it is not of record)."""
    ST.refuse_if_stopped(st)
    rnd = load_round(run_root)
    if rnd.of_record:
        g0_go(run_root, env.git)
        g1_pins(run_root, env.git, env.pins_check)
    g2_material(run_root, rnd)
    if not rnd.of_record:
        return [*G.rehearsal_note(run_root), *rnd.notes]
    notes = list(env.door_check(run_root))
    G.g4_reader(run_root, env.installed_check)
    return notes


def spend_line() -> list[str]:
    return [SPEND_WORD]


def g5_print(
    run_root: Path, env: G.Env, st: Mapping[str, Any], mans: Sequence[Mapping[str, Any]], kind: str
) -> list[str]:
    """G5 on an xc3 root: INFORMATION ONLY (R-146-46). The meter record must be current (the kit's own read: a
    figure printed before every wave), the wave's projection is printed (measured from the canary on; the canary's
    ASSUMED m before), and nothing refuses on a ceiling."""
    spent, rec = G.billed_so_far(run_root, st)
    per = G.measured_per_byte(run_root, st, env, rec)
    try:
        proj, how = G.wave_projection(mans, per, env, kind)
        pj = f"{proj:,}"
    except K.Refused:
        pj, how = "not measured", "no canary rate measured yet"
    return [
        f"G5 SPEND (information only, R-146-46: no ceiling refuses): billed so far {spent:,} | this {kind} wave's "
        f"projection {pj} ({how})"
    ]


def meter_door(billed: int) -> tuple[bool, str]:
    return True, (
        f"METER XC3 billed so far {int(billed):,} by the meter of record (R-146-46: the spend cap is waived; no "
        "ceiling refuses)"
    )


def stage_canary(
    run_root: Path, env: G.Env, unit_items: int | None = None
) -> tuple[list[str], list[dict[str, Any]]]:
    """The canary on an xc3 root (D-1530 (c), D-1531 m1): the round's LARGEST unit (``lead_unit``) ALONE in the first
    shard of each slot, then block S's positions 0-7 of each language (B1's size.canary_plan at the per-unit
    allowance), slots 1 and 2, before any main shard. The spend line (R-146-46), the allowance and the canary rule are
    printed first. ``unit_items``: the typed allowance (``unit_items_of``)."""
    ui = unit_items_of(unit_items)
    st = ST.load(run_root)
    notes = common_doors(run_root, env, st)
    if st["waves"]:
        raise K.Refused(
            "stage-canary: this run root already holds a staged wave (the canary is the first)"
        )
    ud = G.units_doc(run_root)
    plan = env.kit.size.canary_plan(ud, G.plant_pool(run_root), G.lo_of(run_root), unit_items=ui)
    lead = lead_unit(ud)
    lead_uid = None if lead is None else str(lead["uid"])
    units = [u for lang in sorted(plan) for u in plan[lang] if str(u["uid"]) != lead_uid]
    if lead is not None:
        units.append(dict(lead))

    def lead_first(planned: list[list[dict[str, Any]]]) -> None:
        if len({frozenset(G.uids_of(ms)) for ms in planned}) != 1:
            raise K.Refused("stage-canary: slots 1 and 2 hold different units (kit defect)")
        if lead_uid is not None and any(
            not ms or [str(x) for x in ms[0]["uids"]] != [lead_uid] for ms in planned
        ):
            raise K.Refused(
                "stage-canary: the largest unit is not alone in each slot's first shard (kit defect)"
            )

    _st, out, ml = G.stage_waves(
        run_root,
        env,
        st,
        [G.WaveSpec("canary", 1, units), G.WaveSpec("canary", 2, units)],
        check=lead_first,
        render_kw={"unit_items": ui, "alone": [] if lead_uid is None else [lead_uid]},
    )
    lines = [*notes, *spend_line(), unit_items_line(ui, unit_items is not None), lead_line(lead)]
    return lines + ml, out


def main_units_xc3(
    env: G.Env, units_doc: Mapping[str, Any], canary_uids: set[str], n: Mapping[str, int]
) -> list[dict[str, Any]]:
    """The units main reads on an xc3 root: B1's size.main_units over the canary's units of positions 0-7, less the
    round's largest unit (read in the canary: the canary rule). Refuses a canary unit outside positions 0-7 that is
    not the largest unit, and a largest unit the canary did not read."""
    from m12kit import render as R

    head = {
        str(u["uid"])
        for us in (units_doc.get("by_language") or {}).values()
        for u in us
        if int(u["position"]) < R.CANARY_POSITIONS
    }
    lead = lead_unit(units_doc)
    lead_uid = None if lead is None else str(lead["uid"])
    extra = set(canary_uids) - head
    if extra - {lead_uid}:
        raise K.Refused(
            "XC3 stage-main: a canary unit outside positions 0-7 is not the round's largest unit (the canary rule)"
        )
    if lead_uid is not None and lead_uid not in canary_uids:
        raise K.Refused(
            "XC3 stage-main: the round's largest unit was not read in the canary (the canary rule, D-1530 (c))"
        )
    return [
        u
        for u in env.kit.size.main_units(units_doc, sorted(set(canary_uids) - extra), n)
        if u["items"] and str(u["uid"]) != lead_uid
    ]


def stage_main(
    run_root: Path, env: G.Env, unit_items: int | None = None
) -> tuple[list[str], list[dict[str, Any]]]:
    """The main read on an xc3 root: the prefix positions from the canary's end up to the record's n (fixed at
    freeze), slots 1 and 2, less the largest unit the canary read (``main_units_xc3``), at the per-unit allowance
    ``unit_items``; only once the canary's state, re-read from its files, holds (F-M1 (a), (b), (d): a complete
    canary fold consolidated, canary.json bound with the known-answer check, a known-answer stop resumed by the
    controller). G6 L3-C and G7 SIZE are off (DESIGN-XC3 2.4)."""
    ui = unit_items_of(unit_items)
    st = ST.load(run_root)
    notes = common_doors(run_root, env, st)
    if ST.waves(st, "main"):
        raise K.Refused("stage-main: the main waves are already staged")
    st = G.g6_canary(run_root, env, st, "stage-main")
    if st.get("n") is None:
        raise K.Refused("XC3 stage-main: n is not fixed (freeze fixes it at the record's n)")
    canary_uids = G.uids_of(G.manifests_of(run_root, st, "canary"))
    units = main_units_xc3(env, G.units_doc(run_root), canary_uids, st["n"])
    if not units:
        raise K.Refused("stage-main: no unit under n is left after the canary")
    _st, out, ml = G.stage_waves(
        run_root,
        env,
        st,
        [G.WaveSpec("main", 1, units), G.WaveSpec("main", 2, units)],
        render_kw={"unit_items": ui},
    )
    return [*notes, unit_items_line(ui, unit_items is not None)] + ml, out


# ================================================================================================== the canary
def canary_check(run_root: Path, env: G.Env) -> tuple[dict[str, Any], list[str], bool]:
    """canary-check on an xc3 root: the canary's KNOWN ANSWERS against the ROWS kit's own stop rule (A-5: an
    instrument stop, an EVAL.32 STOP before any main wave until KNOWN-ANSWERS-ANSWER.txt names a D-row and resume or
    stop); G6's T_nn question is OFF (DESIGN-XC3 2.4: no prompt-quality stop). Writes score/canary.json (under and
    unreadable empty). Returns (canary.json, lines, held)."""
    from xprompt import margins as MG

    from m12kit import canary as C

    run_root = Path(run_root)
    st = ST.load(run_root)
    ST.refuse_if_stopped(st)
    rnd = load_round(run_root)
    if rnd.of_record:
        g1_pins(run_root, env.git, env.pins_check)
    if not ST.waves(st, "canary"):
        raise K.Refused("canary-check: no canary staged")
    lp = Path(run_root) / "local-only" / "labels" / "labels.json"
    if not lp.is_file():
        raise K.Refused("canary-check: the canary is not consolidated (labels/labels.json absent)")
    pres = env.kit.plants.check(G.plants_doc(run_root), G.fold(run_root, env, st))
    doc = {
        "schema": C.SCHEMA,
        "round": "xc3",
        "bar": None,
        "by_language": {},
        "under": [],
        "unreadable": [],
        "hold": bool(pres.get("stop")),
        "labels_sha256": K.sha_file(lp),
        "known_answer": K.read_json(lp).get("known_answer"),
        "known_answer_check": {k: pres.get(k) for k in ("planted", "missed", "stop")},
        "rules_sha256": MG.rules_sha256(K.RULES),
        "of_record": rnd.of_record,
        "note": "xc3: G6 L3-C is off (DESIGN-XC3 2.4); the canary's known answers only (A-5)",
    }
    lines = [str(x) for x in env.kit.plants.summary_lines(pres)]
    K.write_json(K.local_only(run_root) / "score" / C.FILE, doc)
    if pres.get("stop"):
        st = ST.with_hold(st, ST.HOLD_KNOWN_ANSWERS)
        lines.append(
            "XC3 CANARY: STOP (EVAL.32): the canary's known answers miss beyond the ROWS kit's stop rule (A-5); no "
            f"main wave is staged on a broken instrument until {C.KNOWN_ANSWER_FILE} names a D-row and resume or stop"
        )
    else:
        lines.append(
            "XC3 CANARY: known answers within the ROWS kit's stop rule; G6 L3-C off (DESIGN-XC3 2.4): stage-main next"
        )
    ST.save(run_root, st)
    return doc, lines, bool(doc["hold"])
