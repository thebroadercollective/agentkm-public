"""Send one leg of a trial: the planned calls of one split (or one shard of it), inside the identity bracket, at the
width the resolver gives.

THE CALLS (deterministic, content-derived). One call per item of the split ("main"). On the HELD-OUT split only,
two slices of the card's section 4: 10 % of the items, rounded up, sent a second time ("second"), and 10 % sent
again with the trial's irrelevant change ("variant"); each slice is the items with the smallest seeded hash of
(slice, card stamp, pack name, item id). The DEV split sends no slice (no verdict is read on it). A call's id is a
hash of (trial, pack name, split, kind, item id, item digest): bound to the item, never to the whole manifest, so
a staged trial's DEV calls keep their ids when the held-out split is added (pack.py, "What a reading is bound to").
A variant call's result line says whether its wire bytes (state and questions, order-sensitive) differ from its
main call's; the record counts those that do (a T1 sentence that cites one passage has no other order).

THE ONE TOP-UP (each card, section 4: after a NO READING for an open gate or low reader agreement, "one
pre-registered top-up of new held-out items frozen before any answer, verdict on the enlarged set, no third read").
``top_up=True`` on the held-out leg of a run root that already holds a plan: every item already planned must be in
the enlarged pack with its digest unchanged (its answers are kept, never asked again); the new items get their main
calls, and each slice grows to 10 % of the enlarged split, rounded up, drawn from the new items only. The plan file
records the two stages; a second top-up is refused.

SHARD AND RESUME. A shard i of n takes the calls whose id falls in it. A leg sends only the calls of its shard that
have no result line yet: a call with an answer OR AN ERROR is never sent again (an error stands; a second read of
the pack is a new run root, card section 4 "One read"). Every leg is bracketed on its own and logs its identity at
both ends; the record compares them across legs. A result line torn by a kill during its write refuses the run
root (:class:`ResultsTorn`): no evidence file is edited by hand.

THE LEG LOG. legs.jsonl gets an OPEN line (leg id, identity at the start) before the first call and a CLOSE line
when the leg returns or raises; every result line names its leg. A leg killed hard (SIGKILL, out of memory, the
10-minute kill of a background command) writes no close line, so its answers have no end identity: the record then
reads no end identity at all (record.py), and the run root gives NO READING.

THE BRACKET. A serve that does not equal the pin at the start, or moved by the end, raises the injected identity
error: the leg is logged VOID and :class:`LegVoid` is raised — the run stops (CLAUDE.md, recurring mistake 5:
"void + stop on a change"). A leg void at the bracket's START (0 calls) still leaves its close line, so that run
root reads NO READING for good: a fresh run root follows such a refusal. A request error (the injected
``request_errors``) is logged on its call and counted; :data:`PLANE_DOWN_STREAK` plane-unavailable errors in a row
(``unavailable_error``: not configured, not admitted, transport, 5xx, 408, 429) stop the leg with
:class:`PlaneDown`, logged as interrupted (a dead engine is a pause, never a fault of the items: CLAUDE.md recurring
mistake 13). Anything else (a caller bug, a job teardown, an interrupt) propagates after the leg is logged.

THE WIDTH. ``plane.width(requested)`` — the resolver, which refuses a request above the engine's cap — gives k, and
at most k calls are in flight. The harness never chooses a width of its own. ONE LEG AT A TIME ON THE ENGINE: the cap
holds per leg, so two legs (two shards, two trials) run at once would put 2k in flight while the dispatcher does
not count (DECIDE-SIGNATURE section 7). Shards are for resuming and splitting work over time, never for
running in parallel; the GO packet says so.

THE HELD-OUT LEG of a trial with a DEV split needs the frozen DEV fit of THIS pack's DEV split (pack name and DEV
digest), made under this card stamp and this rule, on the grid; a futility stop or an off-grid fit refuses it before
any call. The fit is never re-run here.
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from d3trials.contract import Answer, Plane, Question
from d3trials.pack import Pack, item_sha256
from d3trials.spec import RULE_SHA256, Item, TrialSpec, build_questions, fit_sha256, wire_sha256
from km.common.config import decide_same_model
from km.common.jsonl import jsonl_lines

#: the card's second-call and variant slice share (section 4: "10 % of the held-out calls")
SLICE_SHARE = 0.10
KINDS = ("main", "second", "variant")
SLICES = ("second", "variant")
#: plane-unavailable errors in a row that stop a leg (twice the d3 engine's cap of 4 in flight)
PLANE_DOWN_STREAK = 8


class LegRefused(ValueError):
    """The leg may not be sent (a split the trial lacks, no usable frozen fit, another plan in the run root)."""


class LegVoid(RuntimeError):
    """The serve was not the pinned serve, or moved during the leg: the reading is void and the run stops."""


class PlaneDown(RuntimeError):
    """A run of plane-unavailable errors: the leg stopped, logged as interrupted. The plane is down, not the items."""


class ResultsTorn(ValueError):
    """A result or leg line is not whole JSON (a kill during a write): the run root cannot give a reading."""


@dataclass(frozen=True)
class Call:
    cid: str
    item_id: str
    kind: str


def _h(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def slice_size(n_items: int) -> int:
    return math.ceil(SLICE_SHARE * n_items)


def plan_calls(
    spec: TrialSpec, pack: Pack, split: str, stages: list[list[str]] | None = None
) -> list[Call]:
    """The calls of a split. ``stages`` (from a run root's plan file) is the item ids of the first plan and, after
    the one top-up, of the items it added; None plans the whole split as one stage."""
    if split not in spec.splits:
        raise LegRefused(f"{spec.trial}: no split {split!r}; the trial has {spec.splits}")
    items = {it["id"]: it for it in pack.split(split)}

    def call(kind: str, iid: str) -> Call:
        return Call(
            _h(spec.trial, pack.name, split, kind, iid, item_sha256(items[iid]))[:24], iid, kind
        )

    def seeded(kind: str, ids: list[str], n: int) -> list[str]:
        return sorted(ids, key=lambda i: _h(kind, spec.card_stamp, pack.name, i))[:n]

    if stages is None:
        stages = [sorted(items)]
    if (
        not 1 <= len(stages) <= 2
        or set().union(*stages) != set(items)
        or sum(map(len, stages)) != len(items)
    ):
        raise LegRefused(f"{spec.trial} {split}: the plan's stages are not this pack's split")
    calls: list[Call] = []
    done = 0
    for ids in stages:
        ids = sorted(ids)
        calls += [call("main", i) for i in ids]
        if split == spec.scored_split:
            have = slice_size(done)
            need = slice_size(done + len(ids)) - have
            for kind in SLICES:
                calls += [call(kind, i) for i in seeded(kind, ids, need)]
        done += len(ids)
    return sorted(calls, key=lambda c: c.cid)


def shard_of(cid: str, n: int) -> int:
    return int(cid[:8], 16) % n


def leg_dir(run_root: Path, spec: TrialSpec, split: str) -> Path:
    return Path(run_root) / "local-only" / f"{spec.trial}-{split}"


#: the digest of a split with no item (Pack.split_sha256 of an empty split)
EMPTY_SPLIT_SHA256 = hashlib.sha256(b"").hexdigest()


def recorded_fit(spec: TrialSpec, fit_record: dict[str, Any] | None) -> bool:
    """True when ``fit_record`` is a fit on RECORDED answers that this trial's card allows (TrialSpec.recorded_dev):
    its held-out leg may then be read on another serve than the fit's (cross-serve, stated in the leg and score)."""
    return bool(
        spec.recorded_dev and fit_record is not None and fit_record.get("dev_source") == "recorded"
    )


def fit_binding_problem(
    spec: TrialSpec, fit_record: dict[str, Any], pack_name: str, dev_sha256: str | None
) -> str | None:
    """Why a frozen DEV fit does not belong to this trial, pack, DEV split, card stamp and rule — or None. Read by
    the held-out leg (before any call) and by the scorer. A recorded-DEV fit (``recorded_fit``) is bound to its
    recorded rows instead of to the pack's DEV split, so the pack must carry NO DEV item (two DEV splits would be
    ambiguous)."""
    if fit_record.get("trial") != spec.trial:
        return f"the fit is of trial {fit_record.get('trial')!r}"
    if fit_record.get("pack") != pack_name:
        return f"the fit was made on another pack ({fit_record.get('pack')!r}, not {pack_name!r})"
    if fit_record.get("dev_source") is not None and not recorded_fit(spec, fit_record):
        return f"the fit's DEV source {fit_record.get('dev_source')!r} is not one this card allows"
    if recorded_fit(spec, fit_record):
        if dev_sha256 != EMPTY_SPLIT_SHA256:
            return (
                "the fit was made on recorded DEV answers, but this pack carries a DEV split of its own: a pack "
                "read under a recorded fit carries held-out items only"
            )
    elif fit_record.get("dev_sha256") != dev_sha256:
        return (
            "the fit was made on another DEV split (its DEV sha256 is not this pack's: a changed DEV item needs a "
            "new DEV fit)"
        )
    if fit_record.get("card_stamp") != spec.card_stamp:
        return (
            f"the fit was made under card stamp {fit_record.get('card_stamp')!r}, not {spec.card_stamp!r} "
            "(a wording change is a new DEV fit and a new card revision)"
        )
    if fit_record.get("rule_sha256") != RULE_SHA256:
        return (
            f"the fit was made under another rule (rule_sha256 {fit_record.get('rule_sha256')!r})"
        )
    return None


def check_fit(spec: TrialSpec, pack: Pack, fit_record: dict[str, Any] | None) -> None:
    if fit_record is None:
        raise LegRefused(
            f"{spec.trial}: the held-out leg needs the frozen DEV fit of this pack (none given)"
        )
    why = fit_binding_problem(spec, fit_record, pack.name, pack.split_sha256("dev"))
    if why:
        raise LegRefused(f"{spec.trial}: {why}")
    if fit_record.get("futile"):
        raise LegRefused(
            f"{spec.trial}: the DEV fit is a futility stop — FAIL on the DEV rows alone, no held-out call: "
            f"{fit_record['futile']}"
        )
    if fit_record.get("usable") is not True:
        raise LegRefused(
            f"{spec.trial}: the DEV fit is not usable (off the grid {fit_record.get('off_grid')} or a DEV row guard "
            "tripped): NO READING, no held-out call"
        )


def answer_dict(a: Answer) -> dict[str, Any]:
    """What a result line keeps of an answer: its numbers and diagnostics. Never the raw engine JSON, never the
    state: no corpus text reaches a result line."""
    return {
        "type": a.type,
        "probabilities": dict(a.probabilities),
        "confidence": a.confidence,
        "p_yes": a.p_yes,
        "choice": a.choice,
        "label_mass": a.label_mass,
        "argmax_is_label": a.argmax_is_label,
    }


def read_lines(path: Path) -> list[dict[str, Any]]:
    """Every line of one of the run root's JSONL files (results, legs), read through the shared JSONL splitter; a
    line that is not whole JSON refuses with its file and line number."""
    out: list[dict[str, Any]] = []
    for n, text in enumerate(jsonl_lines(Path(path).read_text(encoding="utf-8")), 1):
        if not text.strip():
            continue
        try:
            out.append(json.loads(text))
        except json.JSONDecodeError as exc:
            raise ResultsTorn(
                f"{path} line {n} is not whole JSON ({exc.msg}): a leg died during a write. This run root cannot "
                "give a reading (the leg's end identity was never read); start a fresh run root. Never edit the "
                "file by hand."
            ) from exc
    return out


def result_lines(out: Path) -> list[dict[str, Any]]:
    return [ln for f in sorted(out.glob("results-*.jsonl")) for ln in read_lines(f)]


def done_cids(out: Path) -> set[str]:
    return {ln["cid"] for ln in result_lines(out)}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def plan_blob(
    spec: TrialSpec, pack: Pack, split: str, stages: list[list[str]], calls: list[Call]
) -> str:
    plan = {
        "trial": spec.trial,
        "split": split,
        "pack": pack.name,
        "stages": [sorted(ids) for ids in stages],
        "calls": [[c.cid, c.item_id, c.kind] for c in calls],
    }
    return json.dumps(plan, sort_keys=True, indent=1) + "\n"


def read_stages(out: Path) -> list[list[str]] | None:
    p = out / "plan.json"
    if not p.exists():
        return None
    st = json.loads(p.read_text(encoding="utf-8")).get("stages")
    if not isinstance(st, list) or not all(isinstance(x, list) for x in st):
        raise LegRefused(f"{p}: the run root's plan carries no stages")
    return st


def _settle_plan(out: Path, spec: TrialSpec, pack: Pack, split: str, top_up: bool) -> list[Call]:
    """The plan of this leg, written to the run root on the first leg and compared on every later one."""
    p = out / "plan.json"
    whole = [sorted(it["id"] for it in pack.split(split))]
    if top_up and split != spec.scored_split:
        raise LegRefused(f"{spec.trial}: a top-up adds held-out items only, never {split!r} items")
    if not p.exists():
        if top_up:
            raise LegRefused(
                f"{spec.trial}: a top-up needs the run root of the first held-out read"
            )
        calls = plan_calls(spec, pack, split)
        p.write_text(plan_blob(spec, pack, split, whole, calls), encoding="utf-8")
        return calls
    stored = json.loads(p.read_text(encoding="utf-8"))
    stages = read_stages(out) or whole
    try:
        kept: list[Call] | None = plan_calls(spec, pack, split, stages)
    except LegRefused:
        kept = None
    if kept is not None and p.read_text(encoding="utf-8") == plan_blob(
        spec, pack, split, stages, kept
    ):
        return kept
    if not top_up:
        raise LegRefused(
            f"{spec.trial}: the run root holds the plan of another pack or split (the one pre-registered top-up "
            "of held-out items is sent with top_up=True)"
        )
    if len(stages) != 1:
        raise LegRefused(f"{spec.trial}: the card allows one top-up; this run root already had it")
    if stored.get("pack") != pack.name:
        raise LegRefused(
            f"{spec.trial}: the run root holds the plan of pack {stored.get('pack')!r}"
        )
    old = {c[0] for c in stored.get("calls", [])}
    have = {it["id"] for it in pack.split(split)}
    first = stages[0]
    if not set(first) <= have:
        raise LegRefused(f"{spec.trial}: the top-up pack lacks items already planned")
    base = [c for c in plan_calls(spec, _subset(pack, split, first), split) if c.cid in old]
    if len(base) != len(old):
        raise LegRefused(
            f"{spec.trial}: an item already planned (and answered) changed in the top-up pack; its answers "
            "would no longer be its own"
        )
    added = sorted(have - set(first))
    if not added:
        raise LegRefused(f"{spec.trial}: the top-up adds no held-out item")
    stages = [first, added]
    calls = plan_calls(spec, pack, split, stages)
    p.write_text(plan_blob(spec, pack, split, stages, calls), encoding="utf-8")
    return calls


def _subset(pack: Pack, split: str, ids: list[str]) -> Pack:
    keep = set(ids)
    items = tuple(it for it in pack.items if it["split"] != split or it["id"] in keep)
    return Pack(
        pack.name,
        pack.trial,
        pack.manifest_sha256,
        pack.items_sha256,
        pack.reader_agreement,
        items,
    )


def _wire(st: Any, qs: Any) -> str:
    """The bytes a call puts on the wire, order-sensitive (never sorted): the state and every question body."""
    return json.dumps([st, {q: v.body() for q, v in qs.items()}], ensure_ascii=False)


def run_leg(
    spec: TrialSpec,
    pack: Pack,
    split: str,
    plane: Plane,
    run_root: Path,
    *,
    shard: tuple[int, int] = (0, 1),
    requested_width: int | None = None,
    fit_record: dict[str, Any] | None = None,
    read_timeout_s: float | None = None,
    top_up: bool = False,
) -> dict[str, Any]:
    """Send the calls of one leg; return the leg's close line (also appended to legs.jsonl)."""
    if pack.trial != spec.trial:
        raise LegRefused(f"{spec.trial}: the pack is for trial {pack.trial}")
    plan_calls(spec, pack, split)  # refuses a split the trial lacks before anything is written
    if split == spec.scored_split and spec.needs_fit:
        check_fit(spec, pack, fit_record)
    i, n = shard
    if (
        isinstance(i, bool)
        or isinstance(n, bool)
        or not (isinstance(i, int) and isinstance(n, int) and n >= 1 and 0 <= i < n)
    ):
        raise LegRefused(f"{spec.trial}: shard {shard} is not i of n with 0 <= i < n")
    out = leg_dir(run_root, spec, split)
    out.mkdir(parents=True, exist_ok=True)
    all_calls = _settle_plan(out, spec, pack, split, top_up)
    mine = [c for c in all_calls if shard_of(c.cid, n) == i]
    done = done_cids(out)
    todo = [c for c in mine if c.cid not in done]
    questions = build_questions(spec, plane)
    items: dict[str, Item] = {it["id"]: it for it in pack.split(split)}
    width = plane.width(requested_width)
    k = width.k
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise LegRefused(f"{spec.trial}: the resolver gave width {k!r}")
    results = out / f"results-{i}-of-{n}.jsonl"
    lock = threading.Lock()
    wall: list[float] = []
    leg_id = uuid.uuid4().hex[:16]
    streak = [0]

    def send(c: Call) -> None:
        st = spec.state(items[c.item_id])
        qs: dict[str, Question] | Any = questions
        line: dict[str, Any] = {"cid": c.cid, "item": c.item_id, "kind": c.kind, "leg": leg_id}
        if c.kind == "variant":
            main_wire = _wire(st, questions)
            st, qs = spec.variant(st, questions, plane)
            line["variant_differs"] = _wire(st, qs) != main_wire
        try:
            res = plane.decide(st, qs, read_timeout_s=read_timeout_s)
        except plane.request_errors as exc:
            line.update(
                error=type(exc).__name__,
                reason=getattr(exc, "reason", None),
                status=getattr(exc, "status", None),
            )
            down = isinstance(exc, plane.unavailable_error)
        else:
            line["answers"] = {qid: answer_dict(a) for qid, a in res.answers.items()}
            line["input_tokens"] = res.input_tokens
            down = False
            with lock:
                wall.append(float(res.wall_s))
        with lock:
            with results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
                fh.flush()
            streak[0] = streak[0] + 1 if down else 0
            stop = streak[0] >= PLANE_DOWN_STREAK
        if stop:
            raise PlaneDown(
                f"{spec.trial}: {PLANE_DOWN_STREAK} plane-unavailable errors in a row: the leg stopped (the plane "
                "is down, not the items); resume once the plane answers"
            )

    leg: dict[str, Any] = {
        "event": "close",
        "leg": leg_id,
        "shard": f"{i}/{n}",
        "calls_in_shard": len(mine),
        "to_send": len(todo),
        "width": width.as_dict(),
        "identity_start": None,
        "identity_end": None,
        "void": False,
        "interrupted": False,
        "stop_reason": None,
        "question_sha256": {qid: wire_sha256(q.body()) for qid, q in questions.items()},
        "fit_sha256": fit_sha256(fit_record) if fit_record is not None else None,
        "started_at": _now(),
    }
    holder: list[Any] = []
    try:
        with plane.bracket() as reading:
            holder.append(reading)
            leg["identity_start"] = reading.start.pinned()
            if recorded_fit(spec, fit_record):
                # only a recorded-DEV fit adds this key, so every other trial's leg lines keep their bytes
                assert fit_record is not None
                leg["fit_cross_serve"] = not decide_same_model(
                    fit_record.get("identity"), leg["identity_start"]
                )
            # EVAL.34 (owner R-146-32): the fit binds the MODEL (root and settings); an engine-build move between the
            # DEV fit and the held-out leg is report-only — both legs record their whole identity, build included
            if (
                fit_record is not None
                and not decide_same_model(fit_record.get("identity"), leg["identity_start"])
                and not recorded_fit(spec, fit_record)
            ):
                raise LegRefused(
                    f"{spec.trial}: the serve is not the one the DEV fit was made under "
                    f"({leg['identity_start']} vs {fit_record.get('identity')}): no held-out call"
                )
            _log_open(out, leg)
            _fan_out(todo, k, send)
        end = holder[0].end
        leg["identity_end"] = end.pinned() if end is not None else None
    except plane.identity_error as exc:
        leg["void"] = True
        leg["void_reason"] = getattr(exc, "reason", type(exc).__name__)
        _log_close(out, leg, wall)
        raise LegVoid(
            f"{spec.trial}: the serve is not the pinned serve or moved during the leg (VOID)"
        ) from exc
    except BaseException as exc:
        leg["interrupted"] = True
        leg["stop_reason"] = "plane_down" if isinstance(exc, PlaneDown) else type(exc).__name__
        if holder and holder[0].end is not None:
            leg["identity_end"] = holder[0].end.pinned()
        _log_close(out, leg, wall)
        raise
    _log_close(out, leg, wall)
    return leg


def _fan_out(calls: list[Call], k: int, send: Callable[[Call], None]) -> None:
    """At most k calls in flight. The first exception cancels every call not yet started and is re-raised."""
    if not calls:
        return
    ex = ThreadPoolExecutor(max_workers=k, thread_name_prefix="d3trial")
    try:
        futs = [ex.submit(send, c) for c in calls]
        finished, _pending = wait(futs, return_when=FIRST_EXCEPTION)
        failed = [f for f in finished if not f.cancelled() and f.exception() is not None]
        if failed:
            exc = failed[0].exception()
            assert exc is not None
            raise exc
    finally:
        # an exception here, an interrupt in THIS thread included, cancels every call not yet started; the calls
        # in flight finish and are logged (a context-managed pool would instead run the whole queue on exit)
        ex.shutdown(wait=True, cancel_futures=True)


def _append(out: Path, line: dict[str, Any]) -> None:
    with (out / "legs.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
        fh.flush()


def _log_open(out: Path, leg: dict[str, Any]) -> None:
    """The open line, written before the first call: a leg that never closes is then visible to the record."""
    keys = ("leg", "shard", "identity_start", "question_sha256", "fit_sha256", "started_at")
    _append(out, {"event": "open", **{k: leg[k] for k in keys}})


def _log_close(out: Path, leg: dict[str, Any], wall: list[float]) -> None:
    leg["ended_at"] = _now()
    leg["answered"] = len(wall)
    # client wall seconds only, for orientation: latency of record comes from the gateway ledger (CLAUDE.md 11)
    leg["client_wall_s_sum"] = round(sum(wall), 3)
    _append(out, leg)
