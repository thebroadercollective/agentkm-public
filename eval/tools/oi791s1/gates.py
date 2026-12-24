"""The FOUR stage-2 gates of the S1 passage read (card section 6, stage 2). Each runs on the frozen sets before any
label; a miss stops the step and returns to the controller.

  item audit       more than 2 failing items in 100 stops (the builder already left each failing item out)
  carry rule       the pinned carry.py on the frozen volumes: T on DOC, B on DOC and B+ on DOC carried at the planned
                   size; T on SUBJ carried at the size its block gives (80), its count at the planned size stated
  volume gate      no more than 1.15 times the planned pairs (the card's 3,341, taken from cost.py on the stand-ins)
  simulation gate  the pinned c4_power.py re-run on the REAL frozen volumes: every "C4 wrong DROP", "C4 wrong STRUCK",
                   "C4 wrong FAIL", "C4 any way" and "C4 wrong PASS, summary" figure at or under 0.05, both
                   "C4 P_same ... registered extension:" lines at or above 0.95.
                   A CARRY-FLOOR row above 0.05 has its own registered consequence: stop before the tag, no label is
                   read, a higher carry floor in s1_rule.py as a new card revision with its own Fable review.
                   A power curve lower than the card's at any line rate is RELAYED to the owner before the first
                   label; it is a flag, not a stop.

A BLOCK is gated on the CUMULATIVE volumes (the planned sets and the block's, merged by style), as the card has it
for a read that holds a block: the item audit on EVERY set directory given, each on its own line, any STOP stops
(the second review's MAJOR-2r: a two-block call once read the last directory's audit only); the carry rule on the merged volumes (T on
SUBJ carried on the volumes themselves once the SUBJ block is in them); the volume gate against cost.py's pairs at the
cumulative sizes (4,123 with the SUBJ block, 5,637 with the DOC block, 6,419 with both) times 1.15; the simulation
re-run on the merged volumes. A block's directory is never gated alone: it holds one style, and the pinned carry.py
and c4_power.py read both.

A LATER BLOCK'S GATE HOLDS EVERY EARLIER ONE (the second review's n3). A block whose gate PASSED is recorded in the
planned directory (gated-<scope>.sha256: its set manifest's sha256). A later gate run refuses unless it is given
every block recorded there (the same manifests), so its carry, volumes and simulation are the ones the read will
score. gates.txt names the blocks gated before.

NO LABEL STEP STAGES A READ WITHOUT A PASSING GATE (the second review's note): `stage-reads` and `stage-owed` refuse
unless one of the directories given holds a gates.txt whose header names exactly the set manifests given and whose
verdict line reads PASS (require_passing).

The simulation output is parsed by one anchored expression per line class with an exact line count; a line of a gated
class that no expression reads, or a missing line, FAILS the gate (never a silent pass)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import pins
from .pins import Refused
from .sets import AUDIT_STOP

WRONG_MAX = 0.05
P_SAME_MIN = 0.95
VOLUME_FACTOR = 1.15
POLICIES = ("planned size", "both blocks read whole", "registered extension")
F = r"(\d\.\d{3})"
_POL = "(" + "|".join(POLICIES) + ")"
GRID = r"per-read error 0, 0\.026, 0\.07\): "

#: line class -> (prefix every gated line of the class starts with, the full anchored expression, expected lines)
SIM_CLASSES: dict[str, tuple[str, str, int]] = {
    "drop by line": (
        "C4 wrong DROP by line, ",
        rf"^C4 wrong DROP by line, {_POL}: a line at or above its bar read DROPPED, worst of the per-style grid "
        rf"\(.*{GRID}{F} at T at .*, line \S+ on (?:DOC|SUBJ)$",
        3,
    ),
    "struck": (
        "C4 wrong STRUCK, ",
        rf"^C4 wrong STRUCK, {_POL}: an arm at or above the bar on a style it is decided on read STRUCK, worst of "
        rf"the same grid: {F} at T at .*, arm \S+$",
        3,
    ),
    "fail every line": (
        "C4 wrong FAIL of kind every line, ",
        rf"^C4 wrong FAIL of kind every line, {_POL}: while a line is at or above its bar, worst of the same grid: "
        rf"{F} at T at .*$",
        3,
    ),
    "fail either kind": (
        "C4 wrong FAIL of either kind, ",
        rf"^C4 wrong FAIL of either kind, {_POL}: while a DOC line is at or above its bar, worst of the same grid: "
        rf"{F} at T at .*$",
        3,
    ),
    "any way": (
        "C4 any way of taking or declining a block ",
        rf"^C4 any way of taking or declining a block \(.*\), worst of the same grid: a line at or above its bar "
        rf"DROPPED {F} at T at .* \| an arm at or above the bar on a style STRUCK {F} at T at .* \| FAIL of kind "
        rf"every line while a line is at or above its bar {F} at T at .*$",
        1,
    ),
    "drop on the bar": (
        "C4 wrong DROP, every line exactly on its bar, ",
        rf"^C4 wrong DROP, every line exactly on its bar, no reader error, {_POL}: a line DROPPED at worst {F} over "
        rf"\d+ assumptions, \d+ seeds and the four lines(?: \| at any of the four scorings {F})?$",
        3,
    ),
    "carry floor": (
        "C4 wrong DROP, carry floor, ",
        rf"^C4 wrong DROP, carry floor, line (\S+ on (?:DOC|SUBJ)) cut to \d+ pairs on \d+ questions \(.*\): exactly "
        rf"on the bar read DROPPED at worst {F} \| at 0\.\d{{3}} read PASS at worst {F}$",
        3,
    ),
    "wrong pass": (
        "C4 wrong PASS, summary",
        rf"^C4 wrong PASS, summary: .*: one line PASS at worst {F}; verdict PASS \(any of four lines\) at worst {F}; "
        rf"verdict PASS at any of the four scorings at worst {F}$",
        1,
    ),
    "p_same better": (
        "C4 P_same known-better, registered extension:",
        rf"^C4 P_same known-better, registered extension: .* \d+ seeds and \d+ assumptions: {F}$",
        1,
    ),
    "p_same worse": (
        "C4 P_same known-worse, registered extension:",
        rf"^C4 P_same known-worse, registered extension: .* \d+ seeds and \d+ assumptions: {F} \| of which, .*$",
        1,
    ),
}
#: every line starting with one of these must belong to exactly one class above (the card names these five families)
GATED_PREFIXES = (
    "C4 wrong DROP",
    "C4 wrong STRUCK",
    "C4 wrong FAIL",
    "C4 any way",
    "C4 wrong PASS, summary",
)
CURVE = re.compile(rf"^C4 curve, {_POL}, every line at {F} \(.*?\): .* \| default: (.*)$")
CURVE_CELL = re.compile(rf"(T|B|B\+) on (DOC|SUBJ) P {F} D {F}")


def _floats(groups: Sequence[str | None]) -> list[float]:
    return [float(g) for g in groups if g is not None and re.fullmatch(F, g)]


def read_sim(text: str) -> dict[str, Any]:
    """Every gated figure of a c4_power output. Returns {figures: [(class, label, value)], problems: [..]}."""
    lines = text.splitlines()
    figures: list[tuple[str, str, float]] = []
    problems: list[str] = []
    claimed: dict[int, str] = {}
    for cls, (prefix, pattern, want) in SIM_CLASSES.items():
        rx = re.compile(pattern)
        got = 0
        for i, ln in enumerate(lines):
            if not ln.startswith(prefix):
                continue
            m = rx.match(ln)
            if m is None:
                problems.append(f"{cls}: a line of this class does not read (line {i + 1})")
                claimed[i] = cls
                continue
            if i in claimed:
                problems.append(f"line {i + 1} is read by two classes")
            claimed[i] = cls
            got += 1
            label = next((g for g in m.groups() if g is not None and not re.fullmatch(F, g)), "")
            for v in _floats(m.groups()):
                figures.append((cls, label, v))
        if got != want:
            problems.append(f"{cls}: {got} lines read, {want} expected")
    for i, ln in enumerate(lines):
        if ln.startswith(GATED_PREFIXES) and i not in claimed:
            problems.append(f"a gated line belongs to no class (line {i + 1})")
    return {"figures": figures, "problems": problems}


def read_curve(text: str) -> dict[tuple[str, str, str], tuple[float, float]]:
    """{(policy, rate, line): (PASS share, DROPPED share)} at the default assumptions."""
    out: dict[tuple[str, str, str], tuple[float, float]] = {}
    for ln in text.splitlines():
        m = CURVE.match(ln)
        if m is None:
            continue
        for arm, style, p, d in CURVE_CELL.findall(m.group(3)):
            out[(m.group(1), m.group(2), f"{arm} on {style}")] = (float(p), float(d))
    return out


def simulation_gate(text: str, card_text: str | None = None) -> dict[str, Any]:
    """The simulation gate on one c4_power output. ``card_text``: the card's own output, for the curve flag."""
    r = read_sim(text)
    out: dict[str, Any] = {
        "problems": list(r["problems"]),
        "trips": [],
        "floor_trips": [],
        "lines": [],
    }
    worst: dict[str, float] = {}
    for cls, label, v in r["figures"]:
        if cls.startswith("p_same"):
            if v < P_SAME_MIN:
                out["trips"].append(f"{cls} {v:.3f} is under {P_SAME_MIN}")
            worst[cls] = min(worst.get(cls, 1.0), v)
            continue
        worst[cls] = max(worst.get(cls, 0.0), v)
        if v > WRONG_MAX:
            (out["floor_trips"] if cls == "carry floor" else out["trips"]).append(
                f"{cls}{' (' + label + ')' if label else ''} {v:.3f} is above {WRONG_MAX}"
            )
    out["worst"] = worst
    out["lines"].append(
        "S1 GATE simulation: "
        + " | ".join(
            f"{cls} {'min' if cls.startswith('p_same') else 'max'} {v:.3f}"
            for cls, v in worst.items()
        )
    )
    out["curve_lower"] = []
    if card_text is not None:
        mine, card = read_curve(text), read_curve(card_text)
        if not card or set(mine) != set(card):
            out["problems"].append("the power curve lines do not match the card's cell for cell")
        else:
            for key, (p, d) in sorted(card.items()):
                # power: PASS above the bar (0.279), DROPPED below it; the bar itself has no power to lose
                rate = float(key[1])
                real, was = (mine[key][0], p) if rate > 0.279 else (mine[key][1], d)
                if rate != 0.279 and real < was:
                    out["curve_lower"].append((key, was, real))
            n = len(out["curve_lower"])
            gap = max((was - real for _k, was, real in out["curve_lower"]), default=0.0)
            out["lines"].append(
                f"S1 GATE simulation, power curve against the card's ({len(card)} cells at the default assumptions): "
                f"lower in {n} cells, by {gap:.3f} at most"
                + (
                    " -> the real curve is RELAYED TO THE OWNER before the first label (a cell is a share of "
                    "4,000 replicates: its Monte Carlo standard error is up to 0.008, so a gap of that size is "
                    "noise, not lost power)"
                    if n
                    else ""
                )
            )
    if out["problems"]:
        verdict = "BROKEN"
    elif out["floor_trips"]:
        verdict = "STOP-CARRY-FLOOR"
    elif out["trips"]:
        verdict = "STOP"
    else:
        verdict = "PASS"
    out["verdict"] = verdict
    for kind in ("problems", "trips", "floor_trips"):
        for p in out[kind]:
            out["lines"].append(f"S1 GATE simulation, {kind.replace('_', ' ')}: {p}")
    if out["floor_trips"]:
        out["lines"].append(
            "S1 GATE simulation: a carry-floor row is above 0.05 -> the step stops BEFORE THE TAG and no label is read; "
            "the one remedy is a higher carry floor in s1_rule.py: a new card revision with its own Fable review, "
            "then this gate again (the authored pack and the frozen sets stand)"
        )
    out["lines"].append(f"S1 GATE simulation: {verdict}")
    return out


def item_audit_gate(audit: Mapping[str, Any], name: str = "") -> dict[str, Any]:
    n, bad = int(audit["items"]), int(audit["failing"])
    ok = n > 0 and bad <= AUDIT_STOP * n
    where = f" of {name}" if name else ""
    return {
        "verdict": "PASS" if ok else "STOP",
        "lines": [
            f"S1 GATE item audit{where}: {bad} of {n} items fail (stop above {AUDIT_STOP:.2f}): "
            f"{'PASS' if ok else 'STOP'}"
        ],
    }


def item_audits(audits: Sequence[tuple[str, Mapping[str, Any]]]) -> dict[str, Any]:
    """The item audit of every set directory given, each on its own line: STOP when any one stops."""
    if not audits:
        raise Refused("no set directory to audit")
    parts = [item_audit_gate(a, name) for name, a in audits]
    ok = all(p["verdict"] == "PASS" for p in parts)
    return {
        "verdict": "PASS" if ok else "STOP",
        "lines": [ln for p in parts for ln in p["lines"]],
    }


CARRY_LINE = re.compile(
    r"^CARRY (\S+) on (DOC|SUBJ): questions holding its P1 pairs (\d+) of (\d+) \| its P1 pairs (\d+) \| SEL pairs "
    r"on (?:DOC|SUBJ) (\d+) \| carried on these volumes: (yes|no)"
    r"(?: \| scaled to (?:DOC|SUBJ) (\d+): about (\d+) questions, (\d+) pairs, SEL (\d+) pairs, carried: (yes|no))?"
    r" \| of its questions, \d+ hold a clean leftover \(report-only lift\) \| (deciding line|report-only, never a verdict)$"
)


def carry_gate(
    carry_out: str, lines_wanted: Sequence[tuple[str, str]], *, subj_block: bool = False
) -> dict[str, Any]:
    """carry.py's output on the frozen volumes, run with the block sizes as its one size pair."""
    seen: dict[tuple[str, str], Any] = {}
    problems: list[str] = []
    for ln in carry_out.splitlines():
        if not ln.startswith("CARRY "):
            continue
        m = CARRY_LINE.match(ln)
        if m is None:
            problems.append("a CARRY line does not read")
            continue
        if m.group(13) == "deciding line":
            seen[(m.group(1), m.group(2))] = m
    out_lines, misses = [], []
    for x, s in lines_wanted:
        m = seen.get((x, s))
        if m is None:
            problems.append(f"no CARRY line for {x} on {s}")
            continue
        here, scaled = m.group(7), m.group(12)
        if s == "SUBJ" and not subj_block:
            # T on SUBJ: carried at the size its block gives; its count at the planned size is stated, not gated
            ok = scaled == "yes"
            out_lines.append(
                f"S1 GATE carry {x} on {s}: at the planned size {m.group(5)} pairs on {m.group(3)} questions, carried "
                f"{here} (stated) | at the size its block gives ({m.group(8)}): about {m.group(10)} pairs on "
                f"{m.group(9)} questions, carried {scaled}: {'PASS' if ok else 'STOP'}"
            )
        else:
            ok = here == "yes"
            out_lines.append(
                f"S1 GATE carry {x} on {s}: {m.group(5)} pairs on {m.group(3)} questions, SEL {m.group(6)} pairs, "
                f"carried on the frozen volumes {here}: {'PASS' if ok else 'STOP'}"
            )
        if not ok:
            misses.append(f"{x} on {s}")
    if set(seen) != set(lines_wanted):
        problems.append("the deciding lines of carry.py are not the rule's four")
    verdict = "BROKEN" if problems else ("STOP" if misses else "PASS")
    return {
        "verdict": verdict,
        "lines": [
            *out_lines,
            *[f"S1 GATE carry, problem: {p}" for p in problems],
            f"S1 GATE carry: {verdict}",
        ],
    }


def sizes_of(scopes: Sequence[str]) -> dict[str, int]:
    """The registered sizes a read holds: the planned 130 + 40, each block taken whole (250, 80)."""
    return {
        "DOC": pins.WITH_BLOCK["DOC"] if "doc-block" in scopes else pins.PLANNED["DOC"],
        "SUBJ": pins.WITH_BLOCK["SUBJ"] if "subj-block" in scopes else pins.PLANNED["SUBJ"],
    }


def planned_pairs(scopes: Sequence[str] = ("planned",)) -> int:
    """The card's pair count at the sizes a read holds: cost.py's own figure on the stand-in volumes (3,341 for the
    planned read; 4,123 with the SUBJ block, 5,637 with the DOC block, 6,419 with both)."""
    n = sizes_of(scopes)
    ns = pins.cost_ns(pins.pinned(f"{pins.CARD_REL}/probes/set-volumes.json"), n["DOC"], n["SUBJ"])
    return round(ns["pairs"])


def merge_volumes(
    parts: Sequence[Mapping[str, Sequence[Mapping[str, Any]]]],
) -> dict[str, list[Mapping[str, Any]]]:
    """Volumes of several set directories, merged by style in the order given (the planned sets first)."""
    out: dict[str, list[Mapping[str, Any]]] = {}
    for vol in parts:
        for style, rows in vol.items():
            out.setdefault(style, []).extend(rows)
    return out


def check_scopes(scope_sets: Sequence[Sequence[str]]) -> list[str]:
    """The scopes of the set directories a gate run was given: the planned sets first, then each block once."""
    flat = [sc for one in scope_sets for sc in sorted(set(one))]
    if not scope_sets or sorted(set(scope_sets[0])) != ["planned"]:
        raise Refused(
            "the gates read the planned sets first: a block's directory holds one style and is gated on the "
            "cumulative volumes (--sets <planned> <block> ...)"
        )
    if any(len(set(one)) != 1 for one in scope_sets) or len(set(flat)) != len(flat):
        raise Refused("each set directory holds one scope, and each scope is given once")
    return flat


GATED = "gated-{scope}.sha256"
GATES_HEAD = "S1 STAGE-2 GATES on set manifests "
GATES_VERDICT = "S1 STAGE-2 GATES: "


def earlier_blocks(planned_dir: Path, blocks: Mapping[str, str]) -> list[str]:
    """Refuse unless ``blocks`` ({scope: set-manifest sha256} of the block directories given) holds every block whose
    gate passed before on this planned directory, with the same manifest. Returns the lines naming them."""
    out = []
    for p in sorted(planned_dir.glob(GATED.format(scope="*"))):
        scope = p.name[len("gated-") : -len(".sha256")]
        sha = p.read_text(encoding="utf-8").strip()
        if blocks.get(scope) != sha:
            raise Refused(
                f"the {scope} block was gated before on these planned sets (manifest sha256 {sha[:12]}): a later "
                "block's gate is given every block gated before it, the same directories (--sets <planned> "
                "<every earlier block> <the new block>)"
            )
        out.append(f"{scope} sha256 {sha}")
    return out


def record_gated(planned_dir: Path, blocks: Mapping[str, str]) -> None:
    """After a PASS: record each block of the run in the planned directory (once; a recorded one is left)."""
    for scope, sha in sorted(blocks.items()):
        p = planned_dir / GATED.format(scope=scope)
        if not p.exists():
            pins.excl_write(p, sha + "\n")


def require_passing(set_dirs: Sequence[Path]) -> Path:
    """The gates.txt that lets a label step stage reads from ``set_dirs``: in one of them, its header names exactly
    their set manifests and its verdict line reads PASS. Refuses when there is none."""
    dirs = [Path(d).resolve() for d in set_dirs]
    want = {pins.sha_file(d / "set-manifest.json") for d in dirs}
    for d in dirs:
        g = d / "gates.txt"
        if not g.is_file():
            continue
        lines = g.read_text(encoding="utf-8").splitlines()
        named = (
            set(re.findall(r"sha256 ([0-9a-f]{64})", lines[0]))
            if lines and lines[0].startswith(GATES_HEAD)
            else set()
        )
        verdict = [ln for ln in lines if ln.startswith(GATES_VERDICT)]
        if named == want and len(verdict) == 1 and verdict[0].endswith("-> PASS"):
            return g
    raise Refused(
        "no passing gates.txt for these set directories: the four stage-2 gates pass on exactly the sets given "
        "(`gates --sets ...`) before any read of them is staged"
    )


def parse_accept_volume(spec: str) -> tuple[str, int]:
    """``RULING:PAIRS``, e.g. ``D-1020:3947``: the controller's acceptance of a volume over the gate (card section 3:
    the step "returns to the controller"), bound to the exact pair count it ruled on."""
    ruling, _, n = spec.partition(":")
    if not ruling.strip() or not n.isdigit():
        raise Refused(f"--accept-volume {spec!r}: give RULING:PAIRS, e.g. D-1020:3947")
    return ruling.strip(), int(n)


def volume_gate(
    volumes: Mapping[str, Sequence[Mapping[str, Any]]],
    planned: int,
    accepted: tuple[str, int] | None = None,
) -> dict[str, Any]:
    """PASS at or under VOLUME_FACTOR x planned; else STOP, unless ``accepted`` = (ruling, pairs) names a controller
    ruling on EXACTLY these pairs: then the STOP is printed and the gate reads PASS by that ruling. An acceptance on
    another count, or with nothing to accept, refuses."""
    pairs = sum(q["pairs"] for rows in volumes.values() for q in rows)
    ok = pairs <= VOLUME_FACTOR * planned
    line = (
        f"S1 GATE volume: {pairs} distinct pairs on the frozen sets against {VOLUME_FACTOR} x {planned} = "
        f"{VOLUME_FACTOR * planned:.0f}: {'PASS' if ok else 'STOP'}"
    )
    if accepted is not None:
        ruling, n = accepted
        if ok:
            raise Refused(
                f"--accept-volume {ruling}: the volume gate passes on its own; nothing to accept"
            )
        if n != pairs:
            raise Refused(
                f"--accept-volume {ruling}:{n}: the frozen sets hold {pairs} pairs; the ruling accepted another volume"
            )
        line += f" -> ACCEPTED by controller ruling {ruling} on exactly {pairs} pairs: PASS"
        ok = True
    return {"verdict": "PASS" if ok else "STOP", "pairs": pairs, "lines": [line]}


def run_carry(volumes: Path) -> str:
    return pins.run_pinned(
        f"{pins.CARD_REL}/carry.py",
        [str(volumes.resolve()), str(pins.WITH_BLOCK["DOC"]), str(pins.WITH_BLOCK["SUBJ"])],
    )


SIM_SIDECAR = "c4-sim.volumes.sha256"


def run_simulation(volumes: Path, out_dir: Path, reps: int = 4000, processes: int = 14) -> Path:
    """c4_power.py on a volumes file, as its own process (10 to 15 minutes). Writes, beside its c4-sim.out, the
    sha256 of the volumes it ran on. Returns the output's path."""
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if (out_dir / "c4-sim.out").exists():
        raise Refused(f"{out_dir}/c4-sim.out exists: a gate run goes to a fresh directory")
    pins.run_pinned(
        f"{pins.CARD_REL}/c4_power.py",
        [str(volumes.resolve()), str(out_dir), str(reps), str(processes)],
    )
    pins.excl_write(out_dir / SIM_SIDECAR, f"{pins.sha_file(volumes)}  reps={reps}\n")
    return out_dir / "c4-sim.out"


def read_simulation(sim: Path, volumes: Path) -> str:
    """A simulation output, refused unless the record beside it names THESE volumes at the registered replicates."""
    side = sim.with_name(SIM_SIDECAR)
    if not side.is_file():
        raise Refused(
            f"{sim.name} has no {SIM_SIDECAR} beside it: which volumes it ran on is not recorded"
        )
    want = f"{pins.sha_file(volumes)}  reps=4000"
    if side.read_text(encoding="utf-8").strip() != want:
        raise Refused(f"{sim.name} was not run on these volumes at 4,000 replicates")
    return sim.read_text(encoding="utf-8")


def all_gates(
    audit: Mapping[str, Any] | Sequence[tuple[str, Mapping[str, Any]]],
    volumes: Mapping[str, Sequence[Mapping[str, Any]]],
    carry_out: str,
    sim_out: str,
    card_sim: str,
    scopes: Sequence[str] = ("planned",),
    accept_volume: tuple[str, int] | None = None,
) -> dict[str, Any]:
    """The four gates together, for the planned read or for a read that holds blocks (``scopes``; ``volumes`` are
    then the cumulative ones and ``audit`` a list of (directory name, its audit), one per set directory given).
    Verdict: PASS only when all four pass."""
    audits = [("", audit)] if isinstance(audit, Mapping) else list(audit)
    rule = pins.rule()
    n = sizes_of(scopes)
    held = {style: len(volumes.get(style, ())) for style in ("DOC", "SUBJ")}
    parts = {
        "item audit": item_audits(audits),
        "carry": carry_gate(carry_out, list(rule.LINES), subj_block="subj-block" in scopes),
        "volume": volume_gate(volumes, planned_pairs(scopes), accept_volume),
        "simulation": simulation_gate(sim_out, card_sim),
    }
    verdicts = {k: v["verdict"] for k, v in parts.items()}
    stop = next(
        (v for v in ("BROKEN", "STOP-CARRY-FLOOR", "STOP") if v in verdicts.values()), "PASS"
    )
    lines = [
        f"S1 GATES scopes {', '.join(scopes)} | registered sizes DOC {n['DOC']} SUBJ {n['SUBJ']} | questions on the "
        f"volumes DOC {held['DOC']} SUBJ {held['SUBJ']}"
    ]
    lines += [ln for v in parts.values() for ln in v["lines"]]
    lines.append(
        "S1 STAGE-2 GATES: " + " | ".join(f"{k} {v}" for k, v in verdicts.items()) + f" -> {stop}"
    )
    return {"verdict": stop, "verdicts": verdicts, "lines": lines, "parts": parts}
