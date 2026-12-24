"""Trial 0's DEV re-read on the pinned d3 serve (card T0 Rev 4 R4-6; review REVIEW-t0-prereg-fable ruling B; review r3
MINOR-9 (iii)): d3's own known-good on the 48 session-141 synthetic questions, and a re-read of the near-tie constant.

This is NOT the trial's reading and never touches its pack: it reads the tracked DEV file
eval/reports/session-141/d3/retrieval/route_synth.jsonl (48 synthetic questions; no corpus text), has its own run
root, and tags every gateway-ledger record ``purpose=d3-t0-dev-reread`` (the reading's latency line reads
``d3-trial-t0`` only).

    python eval/tools/d3trials/t0_dev.py run   --items I --items-sha256 H --repeats 10 --run-root R
    python eval/tools/d3trials/t0_dev.py score --items I --items-sha256 H --run-root R
        --comparator C --comparator-sha256 H --deviations D --deviations-sha256 H
        [--recorded S --recorded-sha256 H] --out R/score.txt --pool-out R/drift-pool-pinned.json

``run``: each of the items sent ``--repeats`` times through the shared client's decide() (the card's two questions in
one request, the state of t0.state), repeat-major, at the resolver's width (the d3 engine cap), inside ONE identity
bracket. Results go to R/local-only/results.jsonl (numbers and ids only); R/run.json records the identity at both
ends, the width, the counts and the UTC times. A run root that already holds results is refused (one run).
Exit: 0 closed; 3 VOID (the serve was not the pin or moved); 4 REFUSED before any call; 5 INTERRUPTED (a run of
plane-unavailable errors, an interrupt).

``score`` (no call): (1) THE KNOWN-GOOD — repeat 0 of every item scored under the whole rule (d3card T0, the Rev 4
bytes; non-strict, so the run's own guards are printed instead: identity EQUAL, every call answered, every row
scorable), km-generate's verdict taken from the comparator file (leg A of lane s143-t0, pinned); its class: SHOWN
(every gate MET, every guard held), STOP (a gate MISSED), FAULT (a guard, identity or request fault), OPEN (a gate
OPEN, every guard held; the counts are printed beside the card's recorded 44 / 2 / 46 with the number of argmaxes
that changed against the session-141 answers when ``--recorded`` is given). (2) THE CONSTANT — per item and question
(96 series) the signed log ratio of the modal option against the best other one, over the repeats: (a) no argmax
change on any series whose median log ratio is >= 0.25; (b) on the series whose median log ratio is below
:data:`BAND_CUT` the largest range is <= 0.25, read only when at least :data:`MIN_BAND_SERIES` such series exist
(NOT SHOWN otherwise, never a pass); saturated series are printed, never gated. HOLDS / STOP / NOT SHOWN. (3) THE
POOL — every repeat's deviation from its series' median, written as a JSON list to ``--pool-out`` (its sha256 is
printed: the pinned-serve pool PREREG-T0 names for the reading's drift guard).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import statistics
import sys
import threading
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from d3trials import t0  # noqa: E402
from d3trials.contract import Plane  # noqa: E402
from d3trials.driver import PLANE_DOWN_STREAK, Call, PlaneDown, _fan_out, answer_dict  # noqa: E402
from d3trials.record import _Answer  # noqa: E402
from d3trials.score import load_deviations, load_rule  # noqa: E402
from d3trials.spec import RULE_PATH, Unscorable, build_questions  # noqa: E402
from km.common.config import decide_same_model  # noqa: E402
from km.common.jsonl import read_jsonl  # noqa: E402

PURPOSE = "d3-t0-dev-reread"
#: the card's near-tie constant (d3card.DELTA) — what part (2) re-reads
DELTA = 0.25
#: a series whose median top-two log ratio is below this is "near the tie band" (part 2 (b))
BAND_CUT = 1.5
#: fewer near-band series than this: part 2 (b) is NOT SHOWN
MIN_BAND_SERIES = 5
#: the card's recorded known-good on these 48 (section 9): A1 44, A2 2, A3 46 of 48 (the Rev-3 rule)
RECORDED = {"A1": 44, "A2": 2, "A3": 46}
EXIT_VOID, EXIT_REFUSED, EXIT_INTERRUPTED = 3, 4, 5


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _jl(p: Path) -> list[dict[str, Any]]:
    return [dict(r) for r in read_jsonl(p)]


def items_of(path: Path, sha256: str) -> list[dict[str, Any]]:
    """The DEV items as T0 items (``question`` = the tracked text), refused unless the file is its pinned bytes."""
    if _sha(path) != sha256:
        raise ValueError(f"{path}: sha256 is not the pinned {sha256}")
    out = []
    for x in _jl(path):
        out.append(
            {
                "id": x["id"],
                "lang": x["lang"],
                "question": x["text"],
                "gold_scope": x["scope"],
                "gold_route": x["route"],
            }
        )
    if len({x["id"] for x in out}) != len(out):
        raise ValueError(f"{path}: ids repeat")
    return out


def _cid(item_id: str, rep: int) -> str:
    return hashlib.sha256(f"t0-dev|{item_id}|{rep}".encode()).hexdigest()[:24]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def run(items: list[dict[str, Any]], plane: Plane, run_root: Path, repeats: int) -> dict[str, Any]:
    """Send every item ``repeats`` times inside one identity bracket; raises ``plane.identity_error`` (VOID) or
    :class:`PlaneDown` (interrupted). Returns the run record (also written to run.json)."""
    if isinstance(repeats, bool) or not isinstance(repeats, int) or repeats < 1:
        raise ValueError(f"t0_dev: repeats {repeats!r}")
    lo = run_root / "local-only"
    res = lo / "results.jsonl"
    if res.exists() or (run_root / "run.json").exists():
        raise FileExistsError(f"{run_root}: the run root already holds a run (one run per root)")
    questions = build_questions(t0.SPEC, plane)
    k = plane.width(None).k
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise ValueError(f"t0_dev: the resolver gave width {k!r}")
    by = {it["id"]: it for it in items}
    calls = [Call(_cid(it["id"], r), it["id"], f"rep{r}") for r in range(repeats) for it in items]
    lo.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    streak = [0]
    counts: Counter[str] = Counter()

    def send(c: Call) -> None:
        line: dict[str, Any] = {"cid": c.cid, "item": c.item_id, "rep": int(c.kind[3:])}
        try:
            got = plane.decide(t0.state(by[c.item_id]), questions)
        except plane.request_errors as exc:
            line["error"] = type(exc).__name__
            down = isinstance(exc, plane.unavailable_error)
        else:
            line["answers"] = {q: answer_dict(a) for q, a in got.answers.items()}
            down = False
        with lock:
            with res.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, sort_keys=True) + "\n")
            counts["error" if "error" in line else "answered"] += 1
            streak[0] = streak[0] + 1 if down else 0
            stop = streak[0] >= PLANE_DOWN_STREAK
        if stop:
            raise PlaneDown(f"t0_dev: {PLANE_DOWN_STREAK} plane-unavailable errors in a row")

    rec: dict[str, Any] = {
        "purpose": PURPOSE,
        "items": len(items),
        "repeats": repeats,
        "calls": len(calls),
        "width": k,
        "started_at": _now(),
        "identity_start": None,
        "identity_end": None,
    }
    try:
        with plane.bracket() as reading:
            rec["identity_start"] = reading.start.pinned()
            _fan_out(calls, k, send)
        end = reading.end
        rec["identity_end"] = end.pinned() if end is not None else None
    finally:
        rec["ended_at"] = _now()
        rec["counts"] = dict(sorted(counts.items()))
        (run_root / "run.json").write_text(
            json.dumps(rec, sort_keys=True, indent=1) + "\n", encoding="utf-8"
        )
    return rec


# --------------------------------------------------------------------------------------------------------- score
def _answers(line: Mapping[str, Any]) -> dict[str, _Answer]:
    return {q: _Answer(**a) for q, a in line["answers"].items()}


def _signed_lr(ans: Mapping[str, Any], modal: str) -> float:
    probs = ans["probabilities"]
    top = float(probs.get(modal, 0.0))
    other = max(float(v) for k, v in probs.items() if k != modal)
    return math.log(max(top, 1e-12) / max(other, 1e-12))


def constant_read(lines: Sequence[Mapping[str, Any]]) -> tuple[str, list[str], list[float]]:
    """Part (2) and (3): the constant's class, its lines, and the pool of deviations."""
    series: dict[tuple[str, str], list[tuple[int, Mapping[str, Any]]]] = {}
    for ln in lines:
        for q, a in (ln.get("answers") or {}).items():
            series.setdefault((ln["item"], q), []).append((ln["rep"], a))
    flips_above = 0
    band: list[float] = []
    sat_max = 0.0
    pool: list[float] = []
    n_above = 0
    for key in sorted(series):
        reps = [a for _, a in sorted(series[key], key=lambda x: x[0])]
        choices = Counter(a["choice"] for a in reps)
        top_n = max(choices.values())
        modal = (
            sorted(c for c, n in choices.items() if n == top_n)[0]
            if len(choices) > 1
            else reps[0]["choice"]
        )
        lrs = [_signed_lr(a, modal) for a in reps]
        med = statistics.median(lrs)
        rng = max(lrs) - min(lrs)
        pool += [x - med for x in lrs]
        if med >= DELTA:
            n_above += 1
            flips_above += sum(1 for a in reps if a["choice"] != modal)
        if med < BAND_CUT:
            band.append(rng)
        else:
            sat_max = max(sat_max, rng)
    a_ok = flips_above == 0
    if not a_ok:
        cls = "STOP"
    elif len(band) < MIN_BAND_SERIES:
        cls = "NOT SHOWN"
    elif max(band) <= DELTA:
        cls = "HOLDS"
    else:
        cls = "STOP"
    out = [
        f"T0-DEV constant series | {len(series)} series (item x question); repeats per series "
        f"{sorted(Counter(len(v) for v in series.values()).items())}",
        f"T0-DEV constant (a) argmax changes on series with median log ratio >= {DELTA} | {flips_above} on "
        f"{n_above} series -> {'ok' if a_ok else 'FAILED'}",
        f"T0-DEV constant (b) near-band series (median log ratio < {BAND_CUT}) | {len(band)} series, largest range "
        f"{max(band) if band else float('nan'):.4f} (bar {DELTA}; read only from {MIN_BAND_SERIES} series)",
        f"T0-DEV constant saturated series (printed, never gated) | largest range {sat_max:.4f}",
        f"T0-DEV constant verdict | {cls}",
    ]
    return cls, out, pool


def score(
    items: list[dict[str, Any]],
    run_root: Path,
    comparator: Mapping[str, str | None],
    deviations: list[float],
    recorded_changes: tuple[int, int] | None,
) -> tuple[list[str], list[float]]:
    rule = load_rule()
    trial = rule.TRIALS["T0"]
    rec = json.loads((run_root / "run.json").read_text(encoding="utf-8"))
    lines = _jl(run_root / "local-only" / "results.jsonl")
    first = {ln["item"]: ln for ln in lines if ln["rep"] == 0}
    errors = sum(1 for ln in lines if "error" in ln)
    rows, unscorable = [], 0
    for it in items:
        ln = first.get(it["id"])
        if ln is None or "answers" not in ln:
            unscorable += 1
            continue
        try:
            rows.append(t0.row({**it, "kmgen_route": comparator.get(it["id"])}, _answers(ln)))
        except Unscorable:
            unscorable += 1
    ident_ok = decide_same_model(rec["identity_start"], rec["identity_end"])  # EVAL.34
    complete = rec["counts"].get("answered", 0) == rec["calls"] and errors == 0 and unscorable == 0
    res = rule.read_stable(trial, rows, {}, deviations, strict=False, reps=200, seed=0)
    states = {g.gid: g.state for g in res.gates if g.kind != "report"}
    guards_ok = all(ok for _, ok in res.guards)
    if not (ident_ok and complete and guards_ok):
        cls = "FAULT"
    elif "MISSED" in states.values():
        cls = "STOP"
    elif all(s == "MET" for s in states.values()):
        cls = "SHOWN"
    else:
        cls = "OPEN"
    out = [
        f"T0-DEV run | purpose {rec['purpose']} items {rec['items']} repeats {rec['repeats']} calls {rec['calls']} "
        f"width {rec['width']} counts {rec['counts']} {rec['started_at']}..{rec.get('ended_at')}",
        f"T0-DEV identity | start {json.dumps(rec['identity_start'], sort_keys=True)} end "
        f"{json.dumps(rec['identity_end'], sort_keys=True)} -> {'EQUAL' if ident_ok else 'NOT EQUAL'}",
        f"T0-DEV completeness | request errors {errors}, unscorable rows {unscorable} -> "
        f"{'ok' if complete else 'FAULT'}",
        *rule.render("T0-DEV known-good repeat 0, Rev 4 rule", res),
    ]
    g = {x.gid: x for x in res.gates}
    out.append(
        f"T0-DEV beside the card's recorded known-good (Rev-3 rule, 48 rows) | A1 {RECORDED['A1']}/48 A2 "
        f"{RECORDED['A2']}/48 A3 {RECORDED['A3']}/48; this run (Rev 4 rule) A1 {g['A1.route_right'].k:g}/"
        f"{g['A1.route_right'].n:g} A2 {g['A2.lost_vs_km_generate'].k:g}/{g['A2.lost_vs_km_generate'].n:g} A3 "
        f"{g['A3.scope_right'].k:g}/{g['A3.scope_right'].n:g}"
        + (
            f"; argmaxes changed against the session-141 answers: route {recorded_changes[0]}, scope "
            f"{recorded_changes[1]} of {len(rows)}"
            if recorded_changes is not None
            else ""
        )
    )
    out.append(f"T0-DEV known-good class | {cls}")
    c_cls, c_lines, pool = constant_read(lines)
    out += c_lines
    return out, pool


def recorded_changes(
    items: list[dict[str, Any]], run_root: Path, recorded: Path, recorded_sha256: str
) -> tuple[int, int]:
    """Argmax changes of repeat 0 against the session-141 recorded answers (the card's probes' cache key)."""
    if _sha(recorded) != recorded_sha256:
        raise ValueError(f"{recorded}: sha256 is not the pinned {recorded_sha256}")
    spec = importlib.util.spec_from_file_location("_d3card_probes", RULE_PATH.parent / "probes.py")
    assert spec is not None and spec.loader is not None
    probes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probes)
    q1 = rule_questions()
    r3 = {
        "point": "asks for one specific fact",
        "synthesis": "asks for an overview, comparison or summary across sources",
    }
    qs = {
        "route_R1": probes.choice(q1["route"]["instructions"], q1["route"]["criteria"]),
        "route_R3": probes.choice(q1["route"]["instructions"], r3),
        "scope": probes.choice(q1["scope"]["instructions"], q1["scope"]["criteria"]),
    }
    cache = {r["key"]: r for r in _jl(recorded)}
    first = {
        ln["item"]: ln for ln in _jl(run_root / "local-only" / "results.jsonl") if ln["rep"] == 0
    }
    route = scope = 0
    for it in items:
        hit = cache.get(probes.cache_key(it["question"], qs))
        ln = first.get(it["id"])
        if hit is None or ln is None or "answers" not in ln:
            continue
        route += hit["answers"]["route_R1"]["choice"] != ln["answers"]["route"]["choice"]
        scope += hit["answers"]["scope"]["choice"] != ln["answers"]["scope"]["choice"]
    return route, scope


def rule_questions() -> dict[str, Any]:
    return load_rule().T0_QUESTIONS


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="t0_dev")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--items", required=True)
    p.add_argument("--items-sha256", required=True)
    p.add_argument("--repeats", type=int, required=True)
    p.add_argument("--run-root", required=True)
    p = sub.add_parser("score")
    for k in ("--items", "--items-sha256", "--run-root", "--comparator", "--comparator-sha256", "--deviations",
              "--deviations-sha256", "--out", "--pool-out"):  # fmt: skip
        p.add_argument(k, required=True)
    p.add_argument("--recorded", default=None)
    p.add_argument("--recorded-sha256", default=None)
    a = ap.parse_args(argv)
    try:
        items = items_of(Path(a.items), a.items_sha256)
    except ValueError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    root = Path(a.run_root).resolve()
    if a.cmd == "run":
        from d3trials import bind

        plane = bind.real_plane(purpose=PURPOSE)
        try:
            rec = run(items, plane, root, a.repeats)
        except (FileExistsError, ValueError) as exc:
            print(f"REFUSED: {exc}. No call was made.", file=sys.stderr)
            return EXIT_REFUSED
        except plane.identity_error as exc:
            print(f"VOID: the serve is not the pin or moved ({exc}).", file=sys.stderr)
            return EXIT_VOID
        except (PlaneDown, KeyboardInterrupt) as exc:
            print(f"INTERRUPTED: {type(exc).__name__}: {exc}", file=sys.stderr)
            return EXIT_INTERRUPTED
        print(json.dumps({k: rec[k] for k in ("calls", "counts", "width")}, sort_keys=True))
        return 0
    cpath = Path(a.comparator)
    if _sha(cpath) != a.comparator_sha256:
        print("REFUSED: the comparator file is not its pinned bytes", file=sys.stderr)
        return EXIT_REFUSED
    comp = {r["id"]: r.get("kmgen_route") for r in _jl(cpath)}
    devs = load_deviations(Path(a.deviations), a.deviations_sha256)
    changes = (
        recorded_changes(items, root, Path(a.recorded), a.recorded_sha256)
        if a.recorded and a.recorded_sha256
        else None
    )
    lines, pool = score(items, root, comp, devs, changes)
    pool_bytes = (json.dumps([round(x, 6) for x in pool]) + "\n").encode("utf-8")
    Path(a.pool_out).write_bytes(pool_bytes)
    lines.append(
        f"T0-DEV pool | {len(pool)} deviations, max abs {max(abs(x) for x in pool):.4f}, sha256 "
        f"{hashlib.sha256(pool_bytes).hexdigest()} ({a.pool_out})"
    )
    Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
