"""B1's capture of today's answers on the served conversation path (DESIGN-OI1165 r1 section 7, lane A; CARD-B1-EXT
r1 sections 2-4, 8; D-1904 OD-1 / OD-3 / OD-4, D-1909, D-1917).

    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m convask.capture plan    --list L.jsonl --out PLAN-COUNTS.out
    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m convask.capture prepass --list L.jsonl --db <clone> --run-root R ...
    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m convask.capture run     --list L.jsonl --db <clone> --run-root R ...

Each question is the FIRST TURN OF A NEW CONVERSATION through :mod:`convask.served` (the route's config, call shape and
callbacks), for EVERY arm (OD-1): ON = today's system as served; OFF = A0, graph-off (:mod:`convask.graphoff`, wrappers
in this process only). Runs: ``--runs`` per arm (the card: 3). ORDER: question-major, the runs of a question interleaved
(ON-1, OFF-1, ON-2, OFF-2, ...), so a drift of the serve inside the window falls on both arms alike. DRAWS: every unit
takes the production path's own draws (OD-4; the floor carries all of production's run-to-run noise). No title call in
single-question mode (7.2). One capture copy for all arms and runs (OD-3); the no-feed proof is the write census (T-A4)
plus freeze rule F6. The exposure prepass (``prepass``, :mod:`convask.prepass`) counts the delivered material ids per
arm with every upstream draw frozen per question, its A/A run first.

WHAT A UNIT WRITES (card 2.3; ``records.jsonl`` holds ids, counts, enums and sha256 only; LANE.09):
  records.jsonl         one ``unit`` row per (question, arm, run): the outcome class (8.2), the executed path and the
                        router's classification, flags (the four EVAL.31 classes, every recorded fall-open /
                        degradation kind), lengths, the sha256 of every text field, the writer's request sha256, the
                        delivered material id sets (passage / page / claim_row / tension), citation numbers, the
                        trace's stage counts and times, the seam's record (time to the first answer token, whole time),
                        the unit's model calls (alias, method, message sha, keyword names) and, on OFF, the A0 record
                        and its postcondition. ``unit_error`` rows for a missing unit (transport, after two re-drives).
  local-only/texts.jsonl  the delivered answer, the first draft, the delivered blocks with their text, the writer's
                        request messages, the trace row (router / stages / selected / turn_context).
  ledger/               the leg's own gateway ledger (KM_GATEWAY_LEDGER_DIR forced here, the refuse-default switch set).
  run.json              the pins (:mod:`convask.pins`), the seam and A0 records, the deviations DV-1..DV-6, the stated
                        limits, every alias's identity at start / checks / end, fan-out k and its peak, the capture
                        list's sha256, the planned unit ids, counts.

THE REHEARSAL (``--rehearse``; REVIEW-CAPTURE-code MAJOR-1, D-1960): the same leg, the same code path (``_live`` ->
``_live_ctx`` -> ``pins.leg_pins`` -> the start gate -> ``run_capture`` -> the census and end readings) on a km_test_*
lane database seeded by ``rehearse-seed`` (``rehearse-unseed`` removes the seed and every row the rehearsal wrote),
the REAL LLMClient over :mod:`convask.rehearse`'s mock gateway, the identity / gateway-settings / F3 (a) readers
stubbed. Its root carries ``adapter: rehearse``: ``freeze rehearse`` reads it for the card's C1 / C3 / RERUN lines and
the freeze rule never takes it as evidence. ``--rehearse-fault`` makes one start reading fail (each must refuse).

THE START GATE (MAJOR-1 (2)): before the first unit (and before the prepass's first question) every start reading must
hold, else the leg REFUSES with exit 3 and run.json ``state: refused`` naming each (:func:`start_refusals`): the pin and
"runs the pin" with the tool's commit clean, km.toml / uv.lock, the host-local files (PR-3), the environment against
uv.lock (F4), the N-1 record, the leg's own ledger on and under the run root, every alias's identity, the gateway
settings, F3 (a) at the start and F3 (b) (n, floor and seed by record, X-3).

DEVIATIONS FROM CARD 2.3 (stated, D-1960): the composer's REASONING field is not captured (the client never returns
the trace text, only a count, recorded as ``seam.reasoning_chars``; no grading reads it; building it means hooking the
SSE consumer). Waived for B1 by D-1960: T-A6's stale-pack refusal (owed before lane B's conversation leg). Deferred to
before grading: the per-citation INV.01 span verdict, the cited passage's document id and span, per-call tokens /
latency of the non-streamed calls (the leg's own ledger, purpose-tagged per unit, is the join).

Refusals before anything runs (T-A6; the m5 binding: by PATTERN): the database (empty, km, km_e2e, km_personal,
km_test and every km_test_* name, the kept K0 clone by name and by its keep comment), a DSN / current_database()
mismatch, the conversation lever off in the EFFECTIVE config, a phase other than retrieval, a tree under the pin's
paths that differs from the pin (m-A), an unreadable identity at the start, a personal plane. A call to an alias
outside the card's section 3.3 list is refused before it is sent (:mod:`convask.calls`) and read again from the ledger
by the freeze rule (F8).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from convask import driver as D
from convask import graphoff as G
from convask.calls import (
    ALLOWED_ALIASES,
    AliasRefused,
    CallLog,
    GuardedClient,
    canonical_sha,
    hook_finish,
)
from convask.identity import IdentityWatch, counter_delta
from convask.served import DEVIATIONS, SEAM_VERSION, ServedPause, served_turn

CAPTURE_VERSION = "convask-capture-v1"
#: class / language_pair / answer_language are labels, never text (they go to records verbatim).
_LABEL = re.compile(r"[a-z0-9][a-z0-9_:>.-]{0,39}")
UNIT_SEP = "|"

#: The outcome classes a unit can end in (card 8.2; EVAL.33: each has its disposition before the drive).
OUTCOME_ANSWERED = "answered"
OUTCOME_FLAGGED = "answered_flagged"
OUTCOME_ABSTAINED = "abstained"
OUTCOME_EMPTY = "empty_answer"
OUTCOME_LENGTH = "ended_by_length"
OUTCOME_MISSING = "missing_transport"
TERMINAL_OUTCOMES: frozenset[str] = frozenset(
    {OUTCOME_ANSWERED, OUTCOME_FLAGGED, OUTCOME_ABSTAINED, OUTCOME_EMPTY, OUTCOME_LENGTH}
)
DISPOSITIONS: dict[str, str] = {
    OUTCOME_ANSWERED: "frozen as it is",
    OUTCOME_FLAGGED: "frozen as it is; counted per arm and run in all four EVAL.31 classes",
    OUTCOME_ABSTAINED: "frozen as it is (today's answer); a comparison's registered rule scores or excludes it",
    OUTCOME_EMPTY: "frozen as it is, counted; three or more in the canary stop the leg",
    OUTCOME_LENGTH: "frozen as it is with its finish reason (the writer's last streamed attempt, read by the hook on "
    "the innermost client's _stream_chat); counted (the WA-5 class)",
    "fall_open_flag": "a FLAG, not a class: frozen with the flag; a comparison excludes on either arm's flag (EVAL.16)",
    OUTCOME_MISSING: "driven again inside the leg at most twice; still failing, MISSING and F1 refuses (FAIL)",
    "empty_streamed_answer": "LLMEmptyAnswer (the writer's stream came back empty after the client's own doubled-budget "
    "retry; production shows an error frame, no answer): an LLMError, so driven again like a transport error at most "
    "twice (each attempt's row names LLMEmptyAnswer); still empty, MISSING and F1 refuses (FAIL); never frozen as an "
    "empty answer (that class is a delivered answer with no text)",
    "tool_fault": "an A0 postcondition, a pause on a first turn, a refused alias or an identity move: NO READING",
    "other_exception": "a unit raising anything but a transport error: the leg stops and is voided (NO READING); the "
    "fault is fixed and re-rehearsed on a lane database, then the leg is driven again on a fresh root",
}

#: Transport-class exceptions a unit is re-driven on (card 8.2: at most twice more).
MAX_DRIVES = 3

LIMITS: tuple[str, ...] = (
    G.CONSEQUENCE,
    "the router embeds the question under A0 too (its vector feeds only the switched-off probes)",
    "m-B: the store-side embed check (F3 (b)) reads the TEXT embedding model only; the stored visual vectors are image "
    "embeddings of files in the unkept pages tree, so the visual model rests on F3 (a)'s reference probe alone",
    "point-path tension callouts are appended after the writer's draft: they are delivered material, not part of the "
    "writer's request",
    "the composer's reasoning field is not captured (a count only, seam.reasoning_chars): a stated deviation from "
    "card 2.3 (D-1960)",
)
#: What a rehearsal does not show (run.json ``rehearse.limits``).
REHEARSE_LIMITS: tuple[str, ...] = (
    "the model replies are the mock gateway's fixed answers: the wiring, the readings and the refusals are shown, "
    "never an answer's content",
    "the prompt registry's identity read goes to the sentinel gateway and fails closed: the rehearsal composes with "
    "each role's DEFAULT prompt (the live leg selects by the served root)",
    "no dispatcher: the client goes straight to the mock gateway (the live leg goes through km-dispatch when "
    "configured)",
    "F3 (a) is a stub record (the reference probe needs the real sentinel pins and models); F3 (b) is the real check "
    "over the seeded documents only",
    "the turn's two gateway-reading prompt roles both point at the sentinel: retrieval_keywords (a bare-toml caller: "
    "KM_LLM_BASE_URL, set to the sentinel) and the composer (the turn's config, built from the plane's client config)",
    "synthesis is rehearsed on the ON arm of each --synthesis-question only: one seeded topic page per question (no "
    "claims, no tensions, no entities); the graph-off arm and every other question compose on the point path",
    "a rehearsal may run its own X-3 values and any --pin / tree (its tree pins are injected in tests and read for "
    "real from the CLI); it is held to the rest of 'executes the pin' (km imported from this checkout's src, its "
    "REPO_ROOT, the km.toml loaded); only a live leg is held to the card's pin, the pin's km.toml and D-1988's values",
)


class ToolFault(RuntimeError):
    """A fault of the leg, never a unit outcome: the leg stops and is voided (C0 NO READING). ``code`` is the only part
    written outside local-only/ (m-2: a message can carry text)."""

    def __init__(self, message: str, *, code: str = "tool_fault") -> None:
        super().__init__(message)
        self.code = code


def fault_record(exc: BaseException) -> dict[str, Any]:
    """An exception as run.json / stdout may carry it: its class and code, never its message (m-2: an LLMError message
    can carry an HTTP body; the message goes to local-only/faults.jsonl)."""
    return {"class": type(exc).__name__, "code": getattr(exc, "code", None)}


def fault_label(exc: BaseException) -> str:
    rec = fault_record(exc)
    return rec["class"] if rec["code"] in (None, "") else f"{rec['class']}:{rec['code']}"


# ------------------------------------------------------------------------------------------------ the list


@dataclass(frozen=True)
class Question:
    item_id: str
    question: str
    answer_language: str | None = None
    klass: str | None = None
    language_pair: str | None = None


def load_list(path: Path) -> list[Question]:
    """The capture list (JSONL: item_id, question, optional answer_language / class / language_pair). Ids unique."""
    out: list[Question] = []
    seen: set[str] = set()
    for n, line in enumerate(path.read_text(encoding="utf-8").split("\n"), start=1):
        if not line.strip():
            continue
        row = json.loads(line)
        iid = str(row.get("item_id") or "")
        q = row.get("question")
        if not iid or UNIT_SEP in iid:
            raise D.Refused(f"line {n}: item_id missing or carries {UNIT_SEP!r}")
        if not isinstance(q, str) or not q.strip():
            raise D.Refused(f"line {n}: question missing")
        if iid in seen:
            raise D.Refused(f"line {n}: duplicate item_id")
        for key in ("class", "language_pair", "answer_language"):
            v = row.get(key)
            if v is not None and not (isinstance(v, str) and _LABEL.fullmatch(v)):
                raise D.Refused(f"line {n}: {key} must be a short label ({_LABEL.pattern})")
        seen.add(iid)
        out.append(
            Question(
                item_id=iid,
                question=q,
                answer_language=row.get("answer_language"),
                klass=row.get("class"),
                language_pair=row.get("language_pair"),
            )
        )
    if not out:
        raise D.Refused("the capture list is empty")
    return out


def list_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class Unit:
    q: Question
    arm: str
    run: int

    @property
    def unit_id(self) -> str:
        return UNIT_SEP.join((self.q.item_id, self.arm, str(self.run)))


def plan_units(qs: Sequence[Question], arms: Sequence[str], runs: int) -> list[Unit]:
    """Question-major, the runs of a question interleaved: ON-1, OFF-1, ON-2, OFF-2, ..."""
    bad = [a for a in arms if a not in G.ARMS]
    if bad or not arms or len(set(arms)) != len(arms):
        raise D.Refused(f"arms must be distinct members of {G.ARMS}: {list(arms)}")
    if runs < 1:
        raise D.Refused("runs must be >= 1")
    return [Unit(q, a, r) for q in qs for r in range(1, runs + 1) for a in arms]


def plan_counts(qs: Sequence[Question], arms: Sequence[str], runs: int) -> str:
    """C2 COUNTS (card: eval/reports/session-147/b1/pack/PLAN-COUNTS.out), counts only."""
    units = plan_units(qs, arms, runs)
    n = len(qs) * len(arms) * runs
    eq = "equal" if len(units) == n else "DIFFER"
    return (
        f"COUNTS planned units {eq} questions x {len(arms)} arms x {runs} runs: "
        f"{len(units)} = {len(qs)} x {len(arms)} x {runs}\n"
    )


# ------------------------------------------------------------------------------------------------ refusals


def refuse_database(name: str, comment: str | None) -> str | None:
    return D.refuse_database(name, comment)


def phase_of(cfg_toml: Mapping[str, Any]) -> str:
    from km.common.config import cfg_value

    return str(
        os.environ.get("KM_SYSTEM_PHASE") or cfg_value(dict(cfg_toml), "system.phase", "ingestion")
    )


def preflight(
    *,
    db: str,
    dsn_db: str,
    current_db: str,
    db_comment: str | None,
    effective_toml: Mapping[str, Any],
    pin_tree: Mapping[str, Any] | None,
    plane: str,
    rehearse: bool = False,
) -> dict[str, Any]:
    """The leg's refusals, pure over their inputs (T-A6). Returns the record; raises :class:`D.Refused`. A rehearsal
    (``rehearse``) inverts the database rule (a km_test_* lane database only) and leaves the pin tree to the start
    gate (:func:`start_refusals`), which refuses it with run.json written."""
    from km.conversation.config import conversation_config

    if rehearse:
        from convask.rehearse import refuse_rehearse_database

        why = refuse_rehearse_database(db)
    else:
        why = refuse_database(db, db_comment)
    if why:
        raise D.Refused(why)
    if dsn_db != db or current_db != db:
        raise D.Refused(f"database mismatch: dsn={dsn_db!r} current={current_db!r} expected={db!r}")
    if plane != "corpus":
        raise D.Refused(f"the capture runs on the corpus plane only (DV-4): plane={plane!r}")

    class _C:  # conversation_config reads .toml
        toml = dict(effective_toml)

    if not conversation_config(_C()).enabled:
        raise D.Refused(
            "[conversation].enabled is false in the EFFECTIVE config (km.toml merged with km.config)"
        )
    phase = phase_of(effective_toml)
    if phase != "retrieval":
        raise D.Refused(f"phase is {phase!r}; the capture needs the retrieval plane (DV-6)")
    if pin_tree is not None and not pin_tree.get("equal"):
        raise D.Refused(
            f"the tree is not the pin's under {pin_tree.get('paths')}: {pin_tree.get('differ')} (m-A: 'runs the pin')"
        )
    return {
        "database": db,
        "phase": phase,
        "conversation_enabled": True,
        "plane": plane,
        "runs_the_pin": None if pin_tree is None else bool(pin_tree.get("equal")),
        "rehearse": rehearse,
    }


# ------------------------------------------------------------------------------------------------ one unit


@dataclass
class Ctx:
    """What a unit needs: the engine, the MERGED config (for the turn), the client factory (built from the UN-merged
    config) and the evaluation user."""

    engine: Any
    cfg: Any
    user: Any
    #: (purpose, log, stop_at_writer) -> the unit's guarded client
    make_client: Callable[..., Any]
    run_tag: str
    writer: D.Writer
    read_trace: Callable[[uuid.UUID], Mapping[str, Any] | None]
    clock: Callable[[], float] = time.perf_counter
    transport_errors: tuple[type[BaseException], ...] = ()


def text_sha(v: Any) -> str:
    """A text's bytes as delivered (UTF-8, no folding); a structured value by canonical JSON."""
    if isinstance(v, str):
        return hashlib.sha256(v.encode("utf-8")).hexdigest()
    return canonical_sha(v)


#: The text-side fields of a unit (local-only/texts.jsonl); records carry each one's sha256 and length.
TEXT_FIELDS: tuple[str, ...] = ("answer", "draft", "blocks", "writer_request", "trace")


def flag_classes(pc: Mapping[str, Any]) -> dict[str, bool]:
    """EVAL.31's four classes (uncited-stripped / unresolved-refs / zero-assertion / dialect-markers)."""
    return {
        "uncited_stripped": bool(pc.get("uncited_sentences")),
        "unresolved_refs": bool(pc.get("unresolved_refs")),
        "zero_assertion": bool(pc.get("zero_assertion")),
        "dialect_markers": bool(pc.get("dialect_markers")),
    }


def outcome_class(answer: Any, writer_finish: str | None) -> str:
    pc = dict(answer.post_check or {})
    md = answer.markdown or ""
    if pc.get("empty_selection"):
        return OUTCOME_ABSTAINED
    if not md.strip():
        return OUTCOME_EMPTY
    if writer_finish in ("length", "repetition"):
        return OUTCOME_LENGTH
    if any(flag_classes(pc).values()) or answer.status == "flagged":
        return OUTCOME_FLAGGED
    return OUTCOME_ANSWERED


def material_ids(
    blocks: Sequence[Mapping[str, Any]], tensions: Iterable[Any]
) -> dict[str, list[str]]:
    """The delivered material id sets (card 2.2, 2.3): passage, page, claim-row and tension ids."""
    out: dict[str, set[str]] = {
        "passage": set(),
        "page": set(),
        "claim_row": set(),
        "tension": set(),
    }
    for b in blocks:
        kind = str(b.get("kind") or "chunk")
        ref = b.get("ref_id")
        if ref is None:
            continue
        out["passage" if kind == "chunk" else kind].add(str(ref))
    out["tension"].update(str(t) for t in tensions)
    return {k: sorted(v) for k, v in out.items()}


def stage_summary(stages: Mapping[str, Any] | None) -> dict[str, Any]:
    """Stage counts and times from the stored trace (no text)."""
    s = dict(stages or {})
    arms = s.get("arms") or {}
    return {
        "arms": {str(k): len(v or ()) for k, v in sorted(arms.items())}
        if isinstance(arms, Mapping)
        else {},
        "fused": len(s.get("fusion") or ()),
        "reranked": len(s.get("rerank") or ()),
        "kept": (s.get("cutoff") or {}).get("kept"),
        "timings_ms": {str(k): v for k, v in sorted((s.get("timings_ms") or {}).items())},
        "kg_arm": "kg_arm" in s,
    }


def _answer_language(detail: Any) -> dict[str, Any] | None:
    """The post-check's delivered-language reading (``delivered_answer_language``): enums and booleans only."""
    if not isinstance(detail, Mapping):
        return None
    keep = ("method", "value", "target", "differs_from_query", "differs_from_target")
    return {k: detail.get(k) for k in keep if k in detail}


def _unit_rows(
    ctx: Ctx,
    unit: Unit,
    *,
    turn: Any,
    log: CallLog,
    off: G.OffRecord | None,
    drives: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    out = turn.outcome
    a = out.answer
    blocks = [D.block_record(b) for b in (a.citations or ())]
    trace = dict(ctx.read_trace(out.trace_id) or {})
    router = trace.get("router") if isinstance(trace.get("router"), Mapping) else {}
    signals = router.get("signals") if isinstance(router.get("signals"), Mapping) else {}
    pc = dict(a.post_check or {})
    writer_calls = [c for c in log.calls if c.writer]
    # G-4a / m-R3: the finish reason of what ships (the regeneration's when the draft was regenerated), read by the
    # class hook on the innermost client's _stream_chat / _chat (calls.hook_finish)
    writer_finish = log.writer_finish()
    texts = {
        "answer": a.markdown or "",
        "draft": turn.draft,
        "blocks": blocks,
        "writer_request": log.writer_messages,
        "trace": {k: trace.get(k) for k in ("router", "stages", "selected", "turn_context")},
    }
    rec: dict[str, Any] = {
        "type": "unit",
        "unit_id": unit.unit_id,
        "item_id": unit.q.item_id,
        "class": unit.q.klass,
        "language_pair": unit.q.language_pair,
        "arm": unit.arm,
        "run": unit.run,
        "drives": drives,
        "conversation_id": str(out.conversation_id),
        "trace_id": str(out.trace_id),
        "turn_index": out.turn_index,
        "turn_kind": out.turn_kind,
        "status": a.status,
        "outcome": outcome_class(a, writer_finish),
        "executed_path": router.get("path"),
        "classified_mode": router.get("classified_mode"),
        "router": {
            "matched_by": list(signals.get("matched_by") or ()),
            "probe_hits": dict(signals.get("probe_hits") or {}),
            "degraded": D._warn_kinds(router.get("degraded")),
        },
        "query_language": a.query_language,
        "answer_language": _answer_language(pc.get("answer_language")),
        "flags": flag_classes(pc),
        "warnings": D._warn_kinds(a.warnings),
        "post_check": D.post_check_record(pc),
        "tier3": D.sanitize(pc.get("tier3")) if pc.get("tier3") is not None else None,
        "lengths": {
            "answer": len(a.markdown or ""),
            "draft": len(turn.draft),
            "blocks_text": sum(len(b["text"]) for b in blocks),
        },
        "text_sha256": {k: (None if v is None else text_sha(v)) for k, v in texts.items()},
        "writer_request_sha256": None
        if log.writer_messages is None
        else canonical_sha(log.writer_messages),
        "writer_calls": len(writer_calls),
        "writer_finish_reason": writer_finish,
        "writer_finish_source": log.writer_finish_source(),
        "writer_attempts": log.writer_attempts(),
        "model_attempts": len(log.attempts),
        # m-8: the writer's wire-shaping keyword arguments (max_tokens, temperature, extra_body scalars), as ids/enums
        "writer_kwargs": None if log.writer_kwargs is None else D.sanitize(log.writer_kwargs),
        "delivered": D._ids(blocks),
        "material": material_ids(blocks, a.tensions_rendered or ()),
        "cited": D.cited_numbers(a.markdown),
        "citations": len(blocks),
        "stages": stage_summary(trace.get("stages")),
        "seam": dict(turn.record),
        "calls": log.as_record(),
        "graph_off": None if off is None else off.as_record(),
    }
    if off is not None:
        problems = G.off_postcondition(
            router=router,
            stages=trace.get("stages"),
            selected=trace.get("selected"),
            delivered_kinds=[str(b["kind"]) for b in blocks],
            tensions_rendered=list(a.tensions_rendered or ()),
            rec=off,
        )
        rec["off_postcondition"] = problems
        if problems:
            raise ToolFault(
                f"A0 postcondition failed on {unit.unit_id}: {problems}", code="a0_postcondition"
            )
    txt = {"unit_id": unit.unit_id, "trace_id": str(out.trace_id), **texts}
    return rec, txt


def capture_unit(ctx: Ctx, unit: Unit, unit_no: int) -> dict[str, Any]:
    """Drive one unit (re-driven at most twice on a transport-class error). Returns the record written."""
    purpose = D.purpose_tag(f"b1cap.{ctx.run_tag}", unit_no, unit.arm)
    last: BaseException | None = None
    for drive in range(1, MAX_DRIVES + 1):
        log = CallLog()
        llm = ctx.make_client(purpose, log)
        t0 = ctx.clock()
        try:
            if unit.arm == G.ARM_OFF:
                with G.graph_off() as off:
                    turn = served_turn(
                        ctx.engine,
                        ctx.cfg,
                        llm,
                        user=ctx.user,
                        conversation_id=None,
                        user_text=unit.q.question,
                        answer_language_choice=unit.q.answer_language,
                        clock=ctx.clock,
                    )
            else:
                off = None
                turn = served_turn(
                    ctx.engine,
                    ctx.cfg,
                    llm,
                    user=ctx.user,
                    conversation_id=None,
                    user_text=unit.q.question,
                    answer_language_choice=unit.q.answer_language,
                    clock=ctx.clock,
                )
        except (AliasRefused, G.GraphOffBreach, ServedPause) as exc:
            code = {
                "AliasRefused": "alias_refused",
                "GraphOffBreach": "graph_off_breach",
                "ServedPause": "served_pause",
            }[type(exc).__name__]
            raise ToolFault(f"{unit.unit_id}: {type(exc).__name__}: {exc}", code=code) from exc
        except ctx.transport_errors as exc:
            last = exc
            ctx.writer.record(
                {
                    "type": "unit_attempt_error",
                    "unit_id": unit.unit_id,
                    "drive": drive,
                    "error_class": type(exc).__name__,
                    "wall_ms": round((ctx.clock() - t0) * 1000.0, 1),
                }
            )
            continue
        rec, txt = _unit_rows(ctx, unit, turn=turn, log=log, off=off, drives=drive)
        if turn.start.fixed_kind != "initial" or turn.outcome.turn_index != 0:
            raise ToolFault(
                f"{unit.unit_id}: not the first turn of a new conversation", code="not_first_turn"
            )
        ctx.writer.record(rec)
        ctx.writer.text(txt)
        return rec
    row = {
        "type": "unit_error",
        "unit_id": unit.unit_id,
        "item_id": unit.q.item_id,
        "arm": unit.arm,
        "run": unit.run,
        "outcome": OUTCOME_MISSING,
        "drives": MAX_DRIVES,
        "error_class": type(last).__name__ if last is not None else None,
    }
    ctx.writer.record(row)
    return row


# ------------------------------------------------------------------------------------------------ the leg


@dataclass
class LegResult:
    planned: int
    written: int
    missing: int
    void: dict[str, Any] | None
    fault: str | None
    peak_in_flight: int
    manifest: dict[str, Any] = field(default_factory=dict)


def done_units(writer: D.Writer) -> set[str]:
    if not writer.records_path.exists():
        return set()
    from km.common.jsonl import read_jsonl

    return {
        str(r["unit_id"])
        for r in read_jsonl(writer.records_path)
        if r.get("type") in ("unit", "unit_error")
    }


def run_capture(
    units: Sequence[Unit],
    ctx: Ctx,
    *,
    width: int,
    watch: IdentityWatch,
    identity_every_s: float,
    manifest: Mapping[str, Any],
    cache_counters: Callable[[], Mapping[str, float] | None] | None = None,
) -> LegResult:
    """Fan the units out on ``width`` threads (the tightest engine cap; refused below 2 on more than one unit, PLANE.13)
    with identity checks at the start, every ``identity_every_s`` and the end; a moved compared field or a tool fault
    stops submitting and voids the leg. ``run.json`` is written at the start and the end."""
    if not G.installed() and any(u.arm == G.ARM_OFF for u in units):
        raise D.Refused("the OFF arm needs the graph-off wrappers installed (graphoff.install())")
    if width < 2 and len(units) > 1:
        raise D.Refused(
            "width < 2 on more than one unit is a serial driver on a live engine (PLANE.13, OI-390)"
        )
    refused = watch.begin()
    if refused:
        raise D.Refused(f"engine identity unreadable at the start for {refused}")
    done = done_units(ctx.writer)
    todo = [(n, u) for n, u in enumerate(units) if u.unit_id not in done]
    cache_start = dict(cache_counters() or {}) if cache_counters is not None else None
    base = {
        **manifest,
        "capture_version": CAPTURE_VERSION,
        "seam_version": SEAM_VERSION,
        "graphoff_version": G.GRAPHOFF_VERSION,
        "run_tag": ctx.run_tag,
        "run_root": str(Path(ctx.writer.root).resolve()),
        "width": width,
        "planned_units": [u.unit_id for u in units],
        "resumed_done": len(done),
        "deviations": dict(DEVIATIONS),
        "limits": list(LIMITS),
        "dispositions": dict(DISPOSITIONS),
        "adapter": manifest.get("adapter", "live"),
        "cache_bypass": "every call through km.evalx.adapters_live_claims._NoCacheLLM (EVAL.18)",
        "allowed_aliases": list(ALLOWED_ALIASES),
        "started_at": time.time(),
    }
    D._write_manifest(ctx.writer.root, {**base, "identity": watch.record(), "state": "running"})
    lock = threading.Lock()
    infl = {"now": 0, "peak": 0}
    fault: list[dict[str, Any]] = []

    def one(n: int, u: Unit) -> dict[str, Any]:
        with lock:
            infl["now"] += 1
            infl["peak"] = max(infl["peak"], infl["now"])
        try:
            return capture_unit(ctx, u, n)
        finally:
            with lock:
                infl["now"] -= 1

    written = missing = 0
    last_check = time.monotonic()
    stopped = False
    with ThreadPoolExecutor(max_workers=max(1, width)) as ex:
        pending: set[Future[dict[str, Any]]] = set()
        queue = list(todo)
        while queue or pending:
            while queue and len(pending) < width and not stopped:
                if time.monotonic() - last_check >= identity_every_s:
                    last_check = time.monotonic()
                    if not watch.check(f"interval@{written}"):
                        stopped = True
                        break
                n, u = queue.pop(0)
                pending.add(ex.submit(one, n, u))
            if stopped:
                queue.clear()
            if not pending:
                break
            finished, pending = wait(pending, return_when=FIRST_COMPLETED)
            for f in finished:
                exc = f.exception()
                if exc is not None:
                    fault.append(fault_record(exc))
                    write_fault_text(ctx.writer.root, "unit", exc)
                    stopped = True
                    continue
                row = f.result()
                if row.get("type") == "unit":
                    written += 1
                else:
                    missing += 1
    watch.check("end")
    cache_end = dict(cache_counters() or {}) if cache_counters is not None else None
    void = watch.void or ({"label": "tool_fault", "faults": fault} if fault else None)
    final = {
        **base,
        "identity": watch.record(),
        "state": "void" if void else "done",
        "void": void,
        "finished_at": time.time(),
        "written": written,
        "missing": missing,
        "peak_in_flight": infl["peak"],
        "prefix_cache_report_only": {
            "start": cache_start,
            "end": cache_end,
            "delta": counter_delta(cache_start, cache_end),
        },
    }
    D._write_manifest(ctx.writer.root, final)
    first = (
        None
        if not fault
        else (
            fault[0]["class"] if not fault[0]["code"] else f"{fault[0]['class']}:{fault[0]['code']}"
        )
    )
    return LegResult(len(units), written, missing, void, first, infl["peak"], final)


def write_fault_text(root: Path, where: str, exc: BaseException) -> None:
    """m-2: an exception's message is kept under local-only/ only."""
    path = Path(root) / "local-only" / "faults.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"where": where, **fault_record(exc), "message": str(exc), "at": time.time()}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False, default=str) + "\n")


# ------------------------------------------------------------------------------------------------ the canary


#: card 8.2: three or more empty answers in the canary stop the leg.
CANARY_EMPTY_STOP = 3


def canary_stops(records: Sequence[Mapping[str, Any]]) -> list[str]:
    """The canary's CONTENT check by code (card STAGING; EVAL.10, EVAL.32): it can only STOP the leg, never pass it.
    Stops on: a missing unit, an answered unit with no citation, an answer language other than the question's (when
    the post-check records both), a recorded A0 postcondition problem, three or more empty answers, an arm absent."""
    stops: list[str] = []
    units = [r for r in records if r.get("type") == "unit"]
    for r in records:
        if r.get("type") == "unit_error":
            stops.append(f"{r.get('unit_id')} missing ({r.get('error_class')})")
    empty = 0
    for r in units:
        uid = r.get("unit_id")
        if r.get("outcome") == OUTCOME_EMPTY:
            empty += 1
        if r.get("outcome") in (OUTCOME_ANSWERED, OUTCOME_FLAGGED) and not r.get("cited"):
            stops.append(f"{uid} answered with no citation")
        if r.get("off_postcondition"):
            stops.append(f"{uid} A0 postcondition {r['off_postcondition']}")
        al = r.get("answer_language") or {}
        if (
            al.get("method") == "lid176"
        ):  # a READ language (an assumed one is no evidence either way)
            off = al.get("differs_from_target") if "target" in al else al.get("differs_from_query")
            if off:
                want = al.get("target") or r.get("query_language")
                stops.append(f"{uid} answer read as {al.get('value')} for a {want} answer")
    if empty >= CANARY_EMPTY_STOP:
        stops.append(f"{empty} empty answers (>= {CANARY_EMPTY_STOP})")
    if {r.get("arm") for r in units} != set(G.ARMS):
        stops.append(f"arms present {sorted({str(r.get('arm')) for r in units})}, not both")
    return stops


def canary_rule_problems(root: Path) -> list[str]:
    """MAJOR-1 (3): the freeze rules F3-F6 and F8 on the canary's own run root (F1 / F7 exempt: the canary is a subset
    under its own list), so an identity, pin, write-outside-root, census or alias fault stops the leg after the canary,
    not after the whole capture."""
    from convask import freeze as F

    root = Path(root)
    if not (root / "run.json").exists():
        return ["F4 the canary root has no run.json"]
    run = json.loads((root / "run.json").read_text(encoding="utf-8"))
    recs = F._read_jsonl(root / "records.jsonl")
    out: list[str] = []
    out.extend(F._f3([run]))
    out.extend(F._f4([run]))
    out.extend(F._f5([root], [run]))
    out.extend(F._f6([run]))
    out.extend(F._f8([root], [run], recs))
    return out


# ------------------------------------------------------------------------------------------------ the start gate


#: The start readings, read in this order before the first unit (and before the prepass's first question).
START_READINGS: tuple[str, ...] = (
    "executes_pin",
    "pin",
    "pin_tree",
    "km_toml_sha256",
    "uv_lock_sha256",
    "host_local",
    "environment",
    "pgvector",
    "ledger",
    "identity_start",
    "serve_start",
    "embed_reference",
    "embed_store",
)


def executes_pin_refusals(ex: Any, *, live: bool, pin: Mapping[str, Any] | None) -> list[str]:
    """REVIEW-CAPTURE-fold MAJOR-2's clauses over the ``executes_pin`` reading (and, live, the pin record's km.toml
    sha256). Pure; run FIRST, before any connection (m-F1), and again inside the start gate."""
    from convask import pins as P

    out: list[str] = []
    ex = ex or {}
    if _raised(ex):
        return out
    if not ex.get("km_under_repo_src"):
        out.append(
            f"F4 executes_pin: km is imported from {ex.get('km_file')}, not this checkout's src "
            "(PYTHONPATH must lead with <worktree>/src)"
        )
    if not ex.get("repo_root_is_repo"):
        out.append(f"F4 executes_pin: km's REPO_ROOT is {ex.get('repo_root')}, not this checkout")
    if not ex.get("toml_is_repo"):
        out.append(
            f"F4 executes_pin: the km.toml loaded is {ex.get('toml_loaded')}, not this checkout's"
        )
    if not ex.get("km_toml_env_ok"):
        out.append("F4 executes_pin: KM_TOML names another km.toml")
    if not ex.get("toml_sha_equal"):
        out.append("F4 executes_pin: the km.toml loaded differs from this checkout's by sha256")
    if live:
        if not ex.get("pin_is_card_pin"):
            out.append(
                f"F4 executes_pin: --pin {ex.get('pin_arg')} is not the card's pin {P.CARD_PIN[:9]}"
            )
        want = (pin or {}).get("km.toml_sha256")
        if not want or ex.get("toml_loaded_sha256") != want:
            out.append("F4 executes_pin: the km.toml loaded is not the pin's by sha256")
    return out


def _raised(v: Any) -> str | None:
    """A start reading whose reader RAISED is recorded as ``{"raised": <class>}`` (m-R2)."""
    return str(v["raised"]) if isinstance(v, Mapping) and v.get("raised") else None


def start_refusals(
    m: Mapping[str, Any],
    *,
    allowed: Sequence[str] = ALLOWED_ALIASES,
    embed: bool = True,
    live: bool = True,
) -> list[str]:
    """MAJOR-1 (2): every start reading that does not hold, as ``<rule> <reading>: <why>`` (ids and names only). The leg
    refuses (exit 3, run.json written with these, nothing driven) on any. Pure over the manifest. ``live`` adds what
    only a live leg is held to (REVIEW-CAPTURE-fold MAJOR-2 and m-R1): the pin argument is the card's pin, the km.toml
    loaded is the pin's, and F3's values are D-1988's."""
    from convask import pins as P

    out: list[str] = []
    for name in START_READINGS:
        cls = _raised(m.get(name))
        if cls:
            out.append(f"START {name}: the reader raised {cls}")
    if _raised(m.get("pins")):
        out.append(f"START pins: the reader raised {_raised(m.get('pins'))}")
    out.extend(executes_pin_refusals(m.get("executes_pin"), live=live, pin=m.get("pin")))
    pin = m.get("pin") or {}
    if not pin.get("resolves"):
        out.append("F4 pin: the card's pin does not resolve")
    tree = m.get("pin_tree") or {}
    if not tree.get("equal"):
        out.append(
            f"F4 pin_tree: the tree is not the pin's ({len(tree.get('differ') or [])} path(s) differ)"
        )
    if not tree.get("tool_commit") or tree.get("tool_dirty"):
        out.append("F4 pin_tree: the tool's commit is not recorded clean")
    for k in ("km_toml_sha256", "uv_lock_sha256"):
        if not m.get(k):
            out.append(f"F4 {k}: not read")
    if not (m.get("host_local") or {}).get("ok"):
        out.append("F4 host_local: a host-local file is missing or differs from PR-3's sha256")
    if not (m.get("environment") or {}).get("equal"):
        out.append("F4 environment: the installed environment differs from the pin's uv.lock")
    pgv = m.get("pgvector") or {}
    if not pgv.get("extversion") or not pgv.get("iterative_scan_library_default"):
        out.append("F4 pgvector: the N-1 record is missing")
    led = m.get("ledger") or {}
    if not led.get("enabled") or not led.get("under_run_root"):
        out.append(
            "F5 ledger: the leg's gateway ledger is off or its directory is outside the run root"
        )
    ident = m.get("identity_start") or {}
    if not _raised(ident):
        unread = sorted(a for a in allowed if not (ident.get(a) or {}).get("root"))
        if unread:
            out.append(f"F3 identity: unreadable at the start for {unread}")
    serve = m.get("serve_start") or {}
    if not _raised(serve):
        gw = serve.get("gateway_settings") or {}
        empty = sorted(a for a in allowed if not ((gw.get(a) or {}).get("rows")))
        if empty:
            out.append(f"F3 gateway_settings: unreadable or empty for {empty}")
    if embed:
        ref = (m.get("embed_reference") or {}).get("start")
        if _raised(ref):
            out.append(f"F3 (a) embed_reference: the reference probe raised {_raised(ref)}")
        else:
            ref = ref or []
            if not ref:
                out.append("F3 (a) embed_reference: no reference probe at the start")
            for c in ref:
                if not c.get("ok"):
                    out.append(f"F3 (a) embed_reference: {c.get('alias')} missed at the start")
                if live and c.get("floor") != P.REFERENCE_FLOOR:
                    out.append(
                        f"F3 (a) embed_reference: floor {c.get('floor')} is not D-1988's {P.REFERENCE_FLOOR}"
                    )
        store = m.get("embed_store") or {}
        if not _raised(store):
            if not store.get("ok"):
                out.append(
                    f"F3 (b) embed_store: read {store.get('read')} of {store.get('n')}, min cosine "
                    f"{store.get('min_cos')} against the floor {store.get('floor')}"
                )
            if live and (store.get("n"), store.get("floor"), store.get("seed")) != (
                P.STORE_CHECK_N,
                P.STORE_CHECK_FLOOR,
                P.STORE_CHECK_SEED,
            ):
                out.append(
                    f"F3 (b) embed_store: n / floor / seed {store.get('n')} / {store.get('floor')} / "
                    f"{store.get('seed')} are not D-1988's"
                )
    return out


# ------------------------------------------------------------------------------------------------ the plane


@dataclass
class Plane:
    """What a leg reads and calls the model plane through: ``live`` (the gateway) or ``rehearse`` (the mock gateway and
    stubbed identity / serve / F3 (a) readers of :mod:`convask.rehearse`). Everything else is one code path."""

    adapter: str
    #: the config the clients are built from (UN-merged, as request_llm; a rehearsal's carries sentinel endpoints)
    client_cfg: Any
    #: purpose -> the innermost client (an LLMClient)
    make_inner: Callable[[str], Any]
    identity_reader: Callable[[str], Mapping[str, Any] | None]
    serve: Callable[[], dict[str, Any]]
    embed_reference: Callable[[float], list[dict[str, Any]]]
    prefix_cache: Callable[[], Mapping[str, float] | None] | None = None
    #: F3 (b)'s draw narrowed to these documents (a rehearsal's seeded rows); None = the whole copy
    store_docs: list[Any] | None = None
    #: the client F3 (b)'s re-embeds go through (None = make_inner); a rehearsal's ``unreachable`` fault points it at
    #: the sentinel host with no mock behind it (a connect error, as a live probe of a down endpoint raises)
    make_probe_inner: Callable[[str], Any] | None = None
    fault: str | None = None
    gateway: Any = None


def _live_plane(
    base_cfg: Any,
) -> Plane:  # pragma: no cover - live only (a rehearsal stubs every reader below)
    from convask import pins as P
    from convask.identity import live_prefix_cache_reader, live_reader
    from km.common.llm import LLMClient

    aliases = list(ALLOWED_ALIASES)
    return Plane(
        adapter="live",
        client_cfg=base_cfg,
        make_inner=lambda purpose: LLMClient(base_cfg, purpose=purpose),
        identity_reader=live_reader(base_cfg.llm_base_url, base_cfg.llm_api_key),
        serve=lambda: P.serve_identity(
            aliases, base_url=base_cfg.llm_base_url, api_key=base_cfg.llm_api_key
        ),
        embed_reference=lambda floor: _embed_checks_reference(base_cfg, floor),
        prefix_cache=live_prefix_cache_reader(
            "km-generate", base_cfg.llm_base_url, base_cfg.llm_api_key
        ),
    )


def rehearse_plane(
    base_cfg: Any, *, fault: str | None = None, store_docs: list[Any] | None = None
) -> Plane:
    """The rehearsal's plane (MAJOR-1 (1)): the REAL LLMClient over the mock gateway's transport, the identity /
    serve / F3 (a) readers stubbed; an injected ``fault`` makes exactly one start reading fail."""
    from convask import pins as P
    from convask import rehearse as R
    from km.common.llm import LLMClient
    from km.retrieval import router

    if fault is not None and fault not in R.REHEARSE_FAULTS:
        raise D.Refused(f"unknown rehearsal fault {fault!r}; one of {list(R.REHEARSE_FAULTS)}")
    aliases = list(ALLOWED_ALIASES)
    gw = R.MockGateway(aliases, fault=fault, router_prompt=router._system_prompt)
    transport = gw.transport()
    ccfg = R.rehearse_cfg(base_cfg)

    def make_inner(purpose: str) -> Any:
        return LLMClient(
            ccfg, transport=transport, purpose=purpose, rerank_identity_reader=R.rerank_rows
        )

    def unreachable(purpose: str) -> Any:
        # m-R2's test: no transport, the .invalid sentinel host: a ConnectError, never a request that leaves the host
        c = LLMClient(ccfg, purpose=purpose, rerank_identity_reader=R.rerank_rows)
        c.retry_backoff_s = (0.0, 0.0)
        return c

    def reader(alias: str) -> dict[str, Any] | None:
        if fault == "identity" and alias == "km-rerank":
            return None
        return R.stub_identity(alias)

    def model_info() -> dict[str, Any]:
        return {"data": []} if fault == "gateway" else R.model_info_body(aliases)

    return Plane(
        adapter=R.REHEARSE_ADAPTER,
        client_cfg=ccfg,
        make_inner=make_inner,
        identity_reader=reader,
        serve=lambda: P.serve_identity(
            aliases,
            base_url=ccfg.llm_base_url,
            api_key=ccfg.llm_api_key,
            reader=reader,
            model_info=model_info,
        ),
        embed_reference=lambda floor: R.embed_reference_stub(
            ["km-embed-text-retrieval", "km-embed-visual-retrieval"], floor=floor, fault=fault
        ),
        prefix_cache=None,
        store_docs=store_docs,
        fault=fault,
        gateway=gw,
        make_probe_inner=unreachable if fault == "unreachable" else None,
    )


def _inject_pin_fault(m: dict[str, Any], fault: str | None) -> None:
    """A rehearsal's injected pin fault: the named reading is recorded as failing (its reader is unit-tested apart)."""
    if fault == "host_local":
        m["host_local"] = {**(m.get("host_local") or {}), "ok": False, "injected_fault": fault}
    elif fault == "environment":
        m["environment"] = {**(m.get("environment") or {}), "equal": False, "injected_fault": fault}
    elif fault == "pin_tree":
        m["pin_tree"] = {**(m.get("pin_tree") or {}), "equal": False, "injected_fault": fault}
    elif fault == "pgvector":
        m["pgvector"] = {"injected_fault": fault}


# ------------------------------------------------------------------------------------------------ live wiring


def _live_ctx(
    a: argparse.Namespace, run_tag: str, base_cfg: Any, plane: Plane
) -> tuple[Ctx, dict[str, Any]]:
    import httpx
    from sqlalchemy import text

    from convask import pins as P
    from convask.served import served_cfg
    from km.api.auth import UserCtx
    from km.common.config import driver_dsn
    from km.common.db import current_plane, make_engine
    from km.common.llm import LLMError
    from km.evalx.adapters_live_claims import _NoCacheLLM

    rehearse = plane.adapter != "live"
    # OI-570: the DSN comes from the process environment only (never /etc/km/env's production fallback); the database
    # was refused by pattern before this point and is asserted again by preflight after connecting
    driver_dsn()
    engine = make_engine(base_cfg, role="api")
    with engine.connect() as c:
        current = str(c.execute(text("SELECT current_database()")).scalar())
        comment = P.database_comment(c, a.db)
    # the turn's config carries the plane's gateway coordinates (live: base_cfg itself): a rehearsal's turn never reads
    # the real gateway (the prompt registry's identity read goes to the sentinel host, fails closed, default prompt)
    cfg, cfg_rec = served_cfg(engine, plane.client_cfg)
    repo = Path(__file__).resolve().parents[3]
    pin_tree = P.pin_tree(repo, a.pin)
    pre = preflight(
        db=a.db,
        dsn_db=D.database_of(os.environ["KM_DATABASE_URL"]),
        current_db=current,
        db_comment=comment,
        effective_toml=cfg.toml,
        pin_tree=None,  # the pin tree is refused by the start gate in both modes (run.json written, exit 3)
        plane=str(current_plane()),
        rehearse=rehearse,
    )

    def make_client(purpose: str, log: CallLog, stop_at_writer: bool = False) -> Any:
        inner = plane.make_inner(purpose)
        hook_finish(inner, log)  # G-4a / m-R3: what ships, draft or regeneration (no wire change)
        return GuardedClient(_NoCacheLLM(inner), log=log, stop_at_writer=stop_at_writer)

    user = UserCtx(user_id=a.user_id, display=a.user_id, role="user", can_adjudicate=False)
    ctx = Ctx(
        engine=engine,
        cfg=cfg,
        user=user,
        make_client=make_client,
        run_tag=run_tag,
        writer=D.Writer(a.run_root),
        read_trace=lambda t: P.read_trace_row(engine, t),
        transport_errors=(LLMError, httpx.HTTPError),
    )
    return ctx, {
        "preflight": pre,
        "served_cfg": cfg_rec,
        "pin_tree_preflight": pin_tree,
        "paths": dict(base_cfg.paths),
    }


def _db_engine(db: str) -> Any:
    """An engine on ``db`` (a km_test_* lane database: the rehearsal seed / unseed), DSN from the process environment
    only (OI-570), the database asserted after connecting (TST.01)."""
    from sqlalchemy import text

    from convask import rehearse as R
    from km.common.config import driver_dsn, load_config
    from km.common.db import make_engine

    why = R.refuse_rehearse_database(db)
    if why:
        raise D.Refused(why)
    os.environ["KM_DATABASE_URL"] = D.clone_dsn(os.environ.get("KM_DATABASE_URL") or "", db)
    driver_dsn()
    eng = make_engine(load_config(), role="api")
    with eng.connect() as c:
        got = str(c.execute(text("SELECT current_database()")).scalar())
    if got != db:
        raise D.Refused(f"database mismatch: connected to {got!r}, expected {db!r}")
    return eng


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="B1's capture on the served conversation path (DESIGN-OI1165 lane A)"
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("plan", help="C2 COUNTS at zero cost")
    pl.add_argument("--list", type=Path, required=True)
    pl.add_argument("--arms", default="on,off")
    pl.add_argument("--runs", type=int, default=3)
    pl.add_argument("--out", type=Path)
    cc = sub.add_parser(
        "canary-check",
        help="the canary's CONTENT check and the freeze rules F3-F6 / F8 on its root (it can only STOP, never pass)",
    )
    cc.add_argument("--run-root", type=Path, required=True)
    for name in ("rehearse-seed", "rehearse-unseed"):
        sp = sub.add_parser(
            name, help="a rehearsal's synthetic corpus on a km_test_* lane database"
        )
        sp.add_argument("--db", required=True)
        sp.add_argument("--seed-record", type=Path, required=True)
        if name == "rehearse-seed":
            sp.add_argument("--tag", default="b1cap-rehearse")
            sp.add_argument("--docs", type=int, default=8)
            sp.add_argument("--chunks-per-doc", type=int, default=5)
            sp.add_argument("--user-id", default="b1rehearse")
            sp.add_argument(
                "--synthesis-question",
                action="append",
                default=[],
                help="a question the seed gives a matching topic page (the ON arm then composes on synthesis)",
            )
    for name in ("run", "prepass"):
        p = sub.add_parser(name)
        p.add_argument("--list", type=Path, required=True)
        p.add_argument(
            "--db", required=True, help="the capture copy's database name (never km / km_test*)"
        )
        p.add_argument("--run-root", type=Path, required=True)
        p.add_argument(
            "--toml", type=Path, default=None, help="default: the checkout's km.toml (the pin's)"
        )
        p.add_argument(
            "--pin", required=True, help="the card's pin commit (m-A: the tree must equal it)"
        )
        p.add_argument("--width", type=int, required=True)
        p.add_argument("--identity-every-s", type=float, default=600.0)
        p.add_argument("--user-id", default="b1capture")
        p.add_argument(
            "--keep-manifest",
            action="append",
            default=[],
            help="name=path of a kept manifest to pin",
        )
        # m-9: the copy's identity record (RUNBOOK-K0 L1.4) is pinned by every leg
        p.add_argument(
            "--clone-identity",
            type=Path,
            required=name == "run",
            help="the copy's identity record",
        )
        # X-3 (D-1988): F3's n / floor / seed and the reference floor are BOUND in a live leg (pins.STORE_CHECK_* and
        # pins.REFERENCE_FLOOR); these arguments are a rehearsal's only (REVIEW-CAPTURE-fold m-R1)
        p.add_argument("--store-check-n", type=int, default=None, help="a rehearsal only")
        p.add_argument("--store-check-floor", type=float, default=None, help="a rehearsal only")
        p.add_argument("--store-check-seed", default=None, help="a rehearsal only")
        p.add_argument("--reference-floor", type=float, default=None, help="a rehearsal only")
        p.add_argument(
            "--rehearse",
            action="store_true",
            help="MAJOR-1: the same leg on a km_test_* lane database, the model plane stubbed (convask.rehearse)",
        )
        p.add_argument(
            "--rehearse-fault",
            default=None,
            help="a rehearsal only: one start reading made to fail",
        )
        p.add_argument(
            "--seed-record",
            type=Path,
            default=None,
            help="a rehearsal only: rehearse-seed's record",
        )
        if name == "run":
            p.add_argument("--arms", default="on,off")
            p.add_argument("--runs", type=int, default=3)
            p.add_argument("--items", default="")
        else:
            p.add_argument("--aa-arm", default=G.ARM_ON, choices=G.ARMS)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "canary-check":
            from km.common.jsonl import read_jsonl

            stops = canary_stops(list(read_jsonl(a.run_root / "records.jsonl")))
            stops += canary_rule_problems(a.run_root)
            sys.stdout.write(
                ("CANARY STOP " + "; ".join(stops)) if stops else "CANARY no stop found"
            )
            sys.stdout.write("\n")
            return 4 if stops else 0
        if a.cmd == "plan":
            qs = load_list(a.list)
            out = plan_counts(qs, [x for x in a.arms.split(",") if x], a.runs)
            if a.out:
                a.out.write_text(out, encoding="utf-8")
            sys.stdout.write(out)
            return 0
        if a.cmd in ("rehearse-seed", "rehearse-unseed"):
            return _seed_cmd(a)
        return _live(a)
    except D.Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


def _seed_cmd(a: argparse.Namespace) -> int:
    from convask import rehearse as R

    eng = _db_engine(a.db)
    if a.cmd == "rehearse-seed":
        if a.seed_record.exists():
            raise D.Refused(f"the seed record exists already: {a.seed_record}")
        with eng.connect() as c:
            before = R.row_counts(c)
        R.vacuum_chunks(eng)
        with eng.begin() as c:
            rec = R.seed(
                c,
                tag=a.tag,
                docs=a.docs,
                chunks_per_doc=a.chunks_per_doc,
                user_id=a.user_id,
                synthesis_questions=a.synthesis_question,
            )
        rec = {**rec, "database": a.db, "row_counts_before": before}
        a.seed_record.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(
            json.dumps(
                {
                    "seeded_docs": len(rec["doc_ids"]),
                    "seeded_chunks": len(rec["chunk_ids"]),
                    "seeded_pages": len(rec["page_ids"]),
                }
            )
        )
        return 0
    rec = json.loads(a.seed_record.read_text(encoding="utf-8"))
    if rec.get("database") != a.db:
        raise D.Refused(f"the seed record names {rec.get('database')!r}, not {a.db!r}")
    with eng.begin() as c:
        deleted = R.unseed(c, rec)
    with eng.connect() as c:
        after = R.row_counts(c)
    same = after == rec.get("row_counts_before")
    print(json.dumps({"deleted": deleted, "row_counts_restored": same}, sort_keys=True))
    return 0 if same else 1


def _embed_checks_reference(
    base_cfg: Any, floor: float
) -> list[dict[str, Any]]:  # pragma: no cover - live only (a rehearsal stubs F3 (a))
    from convask import pins as P
    from km.common.llm import LLMClient
    from km.ingest.embed import visual_dim

    repo = Path(__file__).resolve().parents[3]
    # D-2018: the MRL width each pin was written at, as `km embed-probe` passes it (cli/main.py _model_and_dims):
    # None for the text family, visual_dim(cfg) for the visual one. Without it the visual alias answers at its
    # full width and the check reads 'dimension_changed' against a 1024-wide pin.
    widths = {
        "km-embed-text-retrieval": None,
        "km-embed-visual-retrieval": visual_dim(base_cfg.toml),
    }
    out = []
    for alias in ("km-embed-text-retrieval", "km-embed-visual-retrieval"):
        rel = f"src/km/common/data/embed_sentinel_{alias}.json"
        out.append(
            P.embed_reference_check(
                LLMClient(base_cfg, purpose="b1cap.f3a"),
                alias,
                pin_file=repo / rel,
                expected_sha=P.HOST_LOCAL_FILES[rel],
                floor=floor,
                dimensions=widths[alias],
            )
        )
    return out


#: The X-3 argument names (a rehearsal's only) and the bound value each takes in a live leg (D-1988).
X3_ARGS: tuple[tuple[str, str], ...] = (
    ("store_check_n", "STORE_CHECK_N"),
    ("store_check_floor", "STORE_CHECK_FLOOR"),
    ("store_check_seed", "STORE_CHECK_SEED"),
    ("reference_floor", "REFERENCE_FLOOR"),
)


def x3_values(a: argparse.Namespace, *, rehearse: bool) -> dict[str, Any]:
    """REVIEW-CAPTURE-fold m-R1: a LIVE leg runs D-1988's values and refuses any X-3 argument (before any connection);
    a rehearsal may pass its own (else the bound values), recorded and printed as rehearsal values."""
    from convask import pins as P

    given = {k: getattr(a, k) for k, _c in X3_ARGS if getattr(a, k) is not None}
    if given and not rehearse:
        raise D.Refused(
            f"the X-3 values are bound by record in a live leg (D-1988: n {P.STORE_CHECK_N}, floor "
            f"{P.STORE_CHECK_FLOOR}, seed {P.STORE_CHECK_SEED}, reference floor {P.REFERENCE_FLOOR}); "
            f"{sorted('--' + k.replace('_', '-') for k in given)} belong to a rehearsal"
        )
    out = {k: given.get(k, getattr(P, c)) for k, c in X3_ARGS}
    out["source"] = "rehearsal arguments" if given else "D-1988 (pins constants)"
    return out


def _read(root: Path, name: str, fn: Callable[[], Any]) -> Any:
    """m-R2: a start (or end) reader that RAISES becomes the reading ``{"raised": <class>}``, refused by name by the
    start gate (or by the freeze rule); its message goes under local-only/ only (m-2)."""
    try:
        return fn()
    except D.Refused:
        raise
    except Exception as exc:
        write_fault_text(root, f"reading:{name}", exc)
        return {"raised": type(exc).__name__}


def _start_readings(
    a: argparse.Namespace,
    ctx: Ctx,
    plane: Plane,
    live: Mapping[str, Any],
    x3: Mapping[str, Any],
    executes_pin: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The start readings in :data:`START_READINGS` order: whether the leg executes the pin, the zero-cost pins, the
    ledger, the identity and gateway settings, then F3 (a) and F3 (b). A reader that raises is a named reading."""
    from convask import pins as P
    from convask.identity import read_all
    from km.common import gateway_ledger
    from km.evalx.adapters_live_claims import _NoCacheLLM

    root = Path(a.run_root)
    repo = Path(__file__).resolve().parents[3]
    m: dict[str, Any] = {}
    m["executes_pin"] = (
        dict(executes_pin)
        if executes_pin is not None
        else _read(
            root,
            "executes_pin",
            lambda: P.executes_the_pin_reading(repo, pin=a.pin, toml_arg=a.toml),
        )
    )
    pins = _read(
        root, "pins", lambda: P.leg_pins(repo, a.pin, ctx.engine, ctx.cfg, keep=a.keep_manifest)
    )
    if _raised(pins):
        m["pins"] = pins
    else:
        m.update(pins)
    _inject_pin_fault(m, plane.fault)

    def ledger() -> dict[str, Any]:
        led = gateway_ledger.ledger_dir().resolve()
        try:
            led.relative_to(root.resolve())
            under = True
        except ValueError:
            under = False
        return {"dir": str(led), "enabled": gateway_ledger.enabled(), "under_run_root": under}

    m["ledger"] = _read(root, "ledger", ledger)
    m["identity_start"] = _read(
        root, "identity_start", lambda: read_all(list(ALLOWED_ALIASES), plane.identity_reader)
    )
    m["serve_start"] = _read(root, "serve_start", plane.serve)
    m["embed_reference"] = {
        "start": _read(
            root, "embed_reference", lambda: plane.embed_reference(x3["reference_floor"])
        )
    }

    def store() -> dict[str, Any]:
        text_llm = _NoCacheLLM((plane.make_probe_inner or plane.make_inner)("b1cap.f3b"))
        with ctx.engine.connect() as c:
            return P.embed_store_check(
                c,
                lambda texts: text_llm.embed_texts(texts, model="km-embed-text-retrieval"),
                n=x3["store_check_n"],
                floor=x3["store_check_floor"],
                seed=x3["store_check_seed"],
                alias="km-embed-text-retrieval",
                docs=plane.store_docs,
            )

    m["embed_store"] = _read(root, "embed_store", store)
    return m


def _live(a: argparse.Namespace) -> int:
    from convask import pins as P
    from convask import prepass as PP
    from convask import rehearse as R
    from convask.identity import IdentityWatch
    from convask.pathswatch import PathsWatch
    from km.common import gateway_ledger
    from km.common.config import load_config

    rehearse = bool(a.rehearse)
    if (a.rehearse_fault or a.seed_record) and not rehearse:
        raise D.Refused("--rehearse-fault and --seed-record belong to a rehearsal (--rehearse)")
    # by pattern BEFORE any connection (the comment is read after, in preflight)
    why = R.refuse_rehearse_database(a.db) if rehearse else refuse_database(a.db, None)
    if why:
        raise D.Refused(why)
    x3 = x3_values(a, rehearse=rehearse)  # m-R1: refused here, before any connection, in a live leg
    if rehearse:
        print(
            "REHEARSAL VALUES (X-3: a rehearsal's own unless equal to D-1988's): "
            + " ".join(f"{k}={x3[k]}" for k, _c in X3_ARGS),
            file=sys.stderr,
        )
    a.run_root = a.run_root.resolve()
    if a.run_root.exists() and any(a.run_root.iterdir()):
        # every leg starts from an empty root: a second invocation would take a fresh identity start, embed checks and
        # census "before" and overwrite run.json (F3 / F6 would read the second leg only). A re-capture runs under its
        # own run root (card 4.3 FAIL); the prepass has its own root too (its run.json carries the exposure summary).
        raise D.Refused(f"the {a.cmd} needs a fresh, empty run root: {a.run_root}")
    a.run_root.mkdir(parents=True, exist_ok=True)
    # m-F1 (REVIEW-CAPTURE-fold2): "executes the pin" is read right after x3_values and refused HERE, before any
    # database or gateway read (only the run root's creation comes between, so the refusal is in run.json): km is
    # already imported; the reading is git rev-parse / show and file hashes
    repo = Path(__file__).resolve().parents[3]
    early_ex = _read(
        a.run_root,
        "executes_pin",
        lambda: P.executes_the_pin_reading(repo, pin=a.pin, toml_arg=a.toml),
    )
    early_pin = _read(a.run_root, "pin", lambda: P.pin_record(repo, a.pin))
    early = [
        *(
            [f"START executes_pin: the reader raised {_raised(early_ex)}"]
            if _raised(early_ex)
            else []
        ),
        *executes_pin_refusals(early_ex, live=not rehearse, pin=early_pin),
    ]
    if early:
        D._write_manifest(
            a.run_root,
            {
                "state": "refused",
                "refused": early,
                "planned_units": [],
                "adapter": R.REHEARSE_ADAPTER if rehearse else "live",
                "executes_pin": early_ex,
                "pin": early_pin,
                "x3": x3,
                "refused_before": "any database or gateway read (m-F1)",
            },
        )
        print(json.dumps({"refused": early}, sort_keys=True))
        return 3
    store_docs = None
    if rehearse:
        if a.seed_record is None:
            raise D.Refused("a rehearsal needs --seed-record (rehearse-seed's record)")
        seed_rec = json.loads(a.seed_record.read_text(encoding="utf-8"))
        if seed_rec.get("database") != a.db:
            raise D.Refused(f"the seed record names {seed_rec.get('database')!r}, not {a.db!r}")
        store_docs = list(seed_rec.get("doc_ids") or ())
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["KM_SYSTEM_PHASE"] = "retrieval"  # DV-6: this process only
    os.environ["KM_DATABASE_URL"] = D.clone_dsn(os.environ.get("KM_DATABASE_URL") or "", a.db)
    if rehearse:
        # a bare-toml caller (run_point_path's keyword draw -> the prompt registry) reads the gateway from the process
        # environment: a rehearsal points it at the sentinel too, so no read of the turn reaches the real gateway
        os.environ["KM_LLM_BASE_URL"] = R.MOCK_BASE_URL
        os.environ["KM_LLM_API_KEY"] = R.MOCK_API_KEY
    ledger_env = D.force_ledger_env(a.run_root)
    gateway_ledger.reset()  # re-read the forced environment (a fresh process does this at start)
    qs = load_list(a.list)
    run_tag = uuid.uuid4().hex[:8]
    try:
        base_cfg = load_config(toml_path=a.toml)
        plane = (
            rehearse_plane(base_cfg, fault=a.rehearse_fault, store_docs=store_docs)
            if rehearse
            else _live_plane(base_cfg)
        )
        ctx, live = _live_ctx(a, run_tag, base_cfg, plane)
    except D.Refused:
        raise
    except Exception as exc:  # m-R2: opening the leg raised: a named refusal, never a traceback
        write_fault_text(a.run_root, "open", exc)
        refused = [
            f"START open: {type(exc).__name__} while opening the leg (message under local-only/)"
        ]
        D._write_manifest(
            a.run_root,
            {
                "state": "refused",
                "refused": refused,
                "planned_units": [],
                "adapter": R.REHEARSE_ADAPTER if rehearse else "live",
            },
        )
        print(json.dumps({"refused": refused}, sort_keys=True))
        return 3
    inst = G.install()
    res: Any = None
    try:
        width, caps, mode = D.fanout_width(dict(ctx.cfg.toml), a.width, ALLOWED_ALIASES)
        watch = IdentityWatch(ALLOWED_ALIASES, plane.identity_reader)
        manifest: dict[str, Any] = {
            **live,
            "ledger_env": ledger_env,
            "adapter": plane.adapter,
            "rehearse": None
            if not rehearse
            else {
                "fault": plane.fault,
                "seed_record_sha256": P.sha256_file(a.seed_record),
                "gateway": R.MOCK_BASE_URL,
                "stubbed": [
                    "gateway transport",
                    "engine identity",
                    "gateway /model/info",
                    "F3 (a)",
                ],
                "limits": list(REHEARSE_LIMITS),
            },
            "x3": dict(x3),
            "clone_identity_sha256": None
            if a.clone_identity is None
            else P.sha256_file(a.clone_identity),
            "capture_list": str(a.list),
            "capture_list_sha256": list_sha(a.list),
            "fanout": {"requested": a.width, "width": width, "caps": caps, "dispatch_mode": mode},
            "graphoff_surfaces": {k: [".".join(t) for t in v] for k, v in G.SURFACES.items()},
        }
        manifest.update(_start_readings(a, ctx, plane, live, x3, early_ex))
        refused = start_refusals(manifest, live=not rehearse)
        if refused:
            # MAJOR-1 (2): nothing is driven; run.json names every reading that did not hold
            D._write_manifest(
                a.run_root,
                {**manifest, "state": "refused", "refused": refused, "planned_units": []},
            )
            print(json.dumps({"refused": refused}, sort_keys=True))
            return 3
        if a.cmd == "prepass":
            pres = PP.run_prepass(
                qs, ctx, aa_arm=a.aa_arm, width=width, watch=watch, manifest=manifest
            )
            print(json.dumps(pres.summary, sort_keys=True))
            return 3 if pres.void else 0
        before = P.stable_table_counters(ctx.engine)
        with ctx.engine.connect() as c:
            digest_before = P.retrieval_digest(c)
        arms = [x for x in a.arms.split(",") if x]
        if a.items:
            want = set(a.items.split(","))
            qs = [q for q in qs if q.item_id in want]
        units = plan_units(qs, arms, a.runs)
        watched = [Path(v) for k, v in sorted(live["paths"].items()) if k != "intake"]
        with PathsWatch(a.run_root, watched=watched) as pw:
            res = run_capture(
                units,
                ctx,
                width=width,
                watch=watch,
                identity_every_s=a.identity_every_s,
                manifest=manifest,
                cache_counters=plane.prefix_cache,
            )
        gateway_ledger.flush()
        after = P.stable_table_counters(ctx.engine)
        with ctx.engine.connect() as c:
            digest_after = P.retrieval_digest(c)
        final = {
            **res.manifest,
            "paths_canary": pw.record(),
            "census": {
                "before": before,
                "after": after,
                "digest_before": digest_before,
                "digest_after": digest_after,
                "registered": list(P.REGISTERED_WRITES),
            },
            "embed_reference": {
                **manifest["embed_reference"],
                "end": _read(
                    a.run_root,
                    "embed_reference_end",
                    lambda: plane.embed_reference(x3["reference_floor"]),
                ),
            },
            "serve_end": _read(a.run_root, "serve_end", plane.serve),
        }
        if plane.gateway is not None:
            sent = plane.gateway.requests()
            final["rehearse"] = {
                **(final.get("rehearse") or {}),
                "gateway_requests": {
                    suffix: sum(1 for x in sent if x.path.endswith(suffix))
                    for suffix in ("/chat/completions", "/embeddings", "/rerank", "/model/info")
                },
            }
        D._write_manifest(a.run_root, final)
    except BaseException as exc:
        write_fault_text(a.run_root, "leg", exc)
        raise
    finally:
        G.uninstall(inst)
        gateway_ledger.flush()
        ctx.engine.dispose()
    print(
        json.dumps(
            {
                "planned": res.planned,
                "written": res.written,
                "missing": res.missing,
                "void": bool(res.void),
                "fault": res.fault,
                "peak_in_flight": res.peak_in_flight,
                "adapter": plane.adapter,
            },
            sort_keys=True,
        )
    )
    return 3 if res.void else (1 if res.missing else 0)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
