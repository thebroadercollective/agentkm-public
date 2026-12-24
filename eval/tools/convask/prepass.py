"""The exposure prepass of B1's capture (CARD-B1-EXT r1 2.2 at r1, m-12; 4.2; D-1909 OD-4 as REVIEW-B1-EXT-r1 X-2 reads
it): exposure is counted on SETS of delivered material ids, never on a request-hash difference alone.

Per question, three prepass turns through :func:`convask.served.served_prepass` (the served path, stopped at the
answer writer's call, so no writer call is paid), in this order: the A/A arm twice (``--aa-arm``, default ON), then the
other arm. EVERY UPSTREAM MODEL DRAW IS FROZEN PER QUESTION (the card's first option): the first turn of a question
takes the live draws and the later two replay them --
  the keyword draw     km.retrieval.keyword_llm.start_keyword_llm (the frozen draw replayed as a finished job, the
                       claimvalue kit's FrozenJob);
  the router fallback  km.retrieval.router._classify (the verdict replayed);
  tier 3's map calls   km.retrieval.ask.tier3_stage (the digests replayed when the input passages are the same ids; a
                       turn whose input differs runs tier 3 live and is recorded ``tier3: unfrozen``).
Embeds and the rerank are not draws but are not shown byte-stable across calls (EVAL.22): that residual is what the A/A
pair measures. The A/A difference rate is printed beside the ON-against-OFF rate.

THE MATERIAL of a turn: the sources the numbering committed for the writer (``km.conversation_sources`` of its new
conversation: passage = chunk, page and claim_row ids) and the tension ids the writer's request carries (the trace's
selected tensions; on the synthesis path only: a point-path tension callout is appended after the draft, not sent to the
writer). The writer's request sha256 is recorded too (report-only) and its messages go to
``local-only/prepass-requests.jsonl``.
"""

from __future__ import annotations

import functools
import importlib
import json
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from convask import driver as D
from convask import graphoff as G
from convask.calls import CallLog, canonical_sha

PREPASS_VERSION = "convask-prepass-v1"

#: m-7 (REVIEW-CAPTURE-code): what the exposure counts do not see, stated on every prepass summary.
PREPASS_LIMITS: tuple[str, ...] = (
    "a point-path tension callout is appended after the writer's draft: delivered to the user but not part of the "
    "writer's request, so it is not counted as exposure here (the capture's unit records carry it as material.tension)",
    "upstream draws outside FREEZE_TARGETS are not frozen (e.g. the rerank query translation under a bge serve, "
    "query_mode per_passage_language): their run-to-run residual falls into the A/A rate",
)

FREEZE_TARGETS: tuple[tuple[str, str], ...] = (
    ("km.retrieval.keyword_llm", "start_keyword_llm"),
    ("km.retrieval.router", "_classify"),
    ("km.retrieval.ask", "tier3_stage"),
)

_CTX = threading.local()


@dataclass
class Frozen:
    """One question's frozen draws."""

    keyword: Any = None
    keyword_set: bool = False
    classify: str | None = None
    tier3_key: tuple[str, ...] | None = None
    tier3: Any = None
    used: dict[str, str] = field(default_factory=dict)


class _FrozenJob:
    def __init__(self, draw: Any) -> None:
        self._draw = draw

    def collect(self) -> Any:
        return self._draw

    def cancel(self) -> None:
        return None


class _CapturingJob:
    """A live keyword job whose collected draw is stored for the question's later turns."""

    def __init__(self, job: Any, fz: Frozen) -> None:
        self._job = job
        self._fz = fz

    def collect(self) -> Any:
        draw = self._job.collect()
        self._fz.keyword, self._fz.keyword_set = draw, True
        return draw

    def cancel(self) -> None:
        return self._job.cancel()


def _ids(blocks: Sequence[Any]) -> tuple[str, ...]:
    return tuple(str(getattr(b, "chunk_id", None) or getattr(b, "ref_id", "")) for b in blocks)


def _wrappers(
    orig: Mapping[tuple[str, str], Callable[..., Any]],
) -> dict[tuple[str, str], Callable[..., Any]]:
    k_kw, k_cls, k_t3 = FREEZE_TARGETS

    @functools.wraps(orig[k_kw])
    def start_keyword_llm(*a: Any, **kw: Any) -> Any:
        fz: Frozen | None = getattr(_CTX, "fz", None)
        if fz is None:
            return orig[k_kw](*a, **kw)
        if fz.keyword_set:
            fz.used["keyword"] = "replayed"
            return _FrozenJob(fz.keyword)
        fz.used["keyword"] = "live"
        return _CapturingJob(orig[k_kw](*a, **kw), fz)

    @functools.wraps(orig[k_cls])
    def classify(*a: Any, **kw: Any) -> Any:
        fz: Frozen | None = getattr(_CTX, "fz", None)
        if fz is None:
            return orig[k_cls](*a, **kw)
        if fz.classify is not None:
            fz.used["classify"] = "replayed"
            return fz.classify
        fz.used["classify"] = "live"
        fz.classify = orig[k_cls](*a, **kw)
        return fz.classify

    @functools.wraps(orig[k_t3])
    def tier3_stage(engine: Any, cfg: Any, llm: Any, result: Any, blocks: list[Any]) -> Any:
        fz: Frozen | None = getattr(_CTX, "fz", None)
        if fz is None:
            return orig[k_t3](engine, cfg, llm, result, blocks)
        key = _ids(blocks)
        if fz.tier3_key is not None and fz.tier3_key == key:
            fz.used["tier3"] = "replayed"
            t3 = fz.tier3
            digests = list(getattr(t3, "blocks", None) or ()) if t3 is not None else []
            ids = t3.chunk_ids if t3 is not None else frozenset()
            return t3, [*blocks, *digests], ids
        out = orig[k_t3](engine, cfg, llm, result, blocks)
        if fz.tier3_key is None:
            fz.used["tier3"] = "live"
            fz.tier3_key, fz.tier3 = key, out[0]
        else:
            fz.used["tier3"] = "unfrozen"
        return out

    return {k_kw: start_keyword_llm, k_cls: classify, k_t3: tier3_stage}


@dataclass
class FreezeInstalled:
    restore: dict[tuple[str, str], Callable[..., Any]]


def install_freeze() -> FreezeInstalled:
    orig = {(m, n): getattr(importlib.import_module(m), n) for m, n in FREEZE_TARGETS}
    for (m, n), fn in _wrappers(orig).items():
        setattr(importlib.import_module(m), n, fn)
    return FreezeInstalled(orig)


def uninstall_freeze(inst: FreezeInstalled) -> None:
    for (m, n), fn in inst.restore.items():
        setattr(importlib.import_module(m), n, fn)


class frozen_question:  # noqa: N801
    def __init__(self, fz: Frozen) -> None:
        self.fz = fz

    def __enter__(self) -> Frozen:
        _CTX.fz = self.fz
        return self.fz

    def __exit__(self, *exc: object) -> None:
        _CTX.fz = None


# ------------------------------------------------------------------------------------------------ counting


def material_of(
    sources: Sequence[Mapping[str, Any]],
    selected: Sequence[Mapping[str, Any]] | None,
    path: str | None,
) -> dict[str, list[str]]:
    out: dict[str, set[str]] = {
        "passage": set(),
        "page": set(),
        "claim_row": set(),
        "tension": set(),
    }
    for s in sources:
        kind = str(s.get("kind") or "chunk")
        out["passage" if kind == "chunk" else kind].add(str(s.get("ref_id")))
    if path == "point+synthesis":
        out["tension"].update(
            str(x.get("tension_id")) for x in selected or () if x.get("kind") == "tension"
        )
    return {k: sorted(v) for k, v in out.items()}


def differs(a: Mapping[str, Sequence[str]], b: Mapping[str, Sequence[str]]) -> bool:
    return any(
        sorted(a.get(k) or ()) != sorted(b.get(k) or ())
        for k in ("passage", "page", "claim_row", "tension")
    )


def exposure_summary(rows: Sequence[Mapping[str, Any]], aa_arm: str) -> dict[str, Any]:
    """Per question: the A/A pair (seq 1 and 2, the A/A arm) and ON against OFF (seq 1 of the A/A arm against seq 3).
    Rates over the questions with all three turns; request-hash differences are report-only."""
    by_q: dict[str, dict[int, Mapping[str, Any]]] = {}
    for r in rows:
        if r.get("type") == "prepass":
            by_q.setdefault(str(r["item_id"]), {})[int(r["seq"])] = r
    full = {q: v for q, v in by_q.items() if {1, 2, 3} <= set(v)}
    aa = sum(1 for v in full.values() if differs(v[1]["material"], v[2]["material"]))
    onoff = sum(1 for v in full.values() if differs(v[1]["material"], v[3]["material"]))
    req_aa = sum(
        1
        for v in full.values()
        if v[1].get("writer_request_sha256") != v[2].get("writer_request_sha256")
    )
    req_onoff = sum(
        1
        for v in full.values()
        if v[1].get("writer_request_sha256") != v[3].get("writer_request_sha256")
    )
    n = len(full)
    return {
        "questions": len(by_q),
        "complete": n,
        "aa_arm": aa_arm,
        "aa_differ": aa,
        "aa_rate": None if not n else round(aa / n, 4),
        "on_off_differ": onoff,
        "on_off_rate": None if not n else round(onoff / n, 4),
        "report_only_request_hash_differ": {"aa": req_aa, "on_off": req_onoff},
    }


# ------------------------------------------------------------------------------------------------ the run


@dataclass
class PrepassResult:
    summary: dict[str, Any]
    void: dict[str, Any] | None


def read_sources(engine: Any, conversation_id: Any) -> list[dict[str, Any]]:
    from sqlalchemy import text

    with engine.connect() as c:
        return [
            dict(r)
            for r in c.execute(
                text(
                    "SELECT kind, ref_id, rev FROM km.conversation_sources WHERE conversation_id = :c"
                ),
                {"c": conversation_id},
            ).mappings()
        ]


def prepass_turn(
    ctx: Any,
    q: Any,
    arm: str,
    seq: int,
    fz: Frozen,
    *,
    read_sources_fn: Callable[..., Any] = read_sources,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One prepass turn (served path, stopped at the writer). Returns (record, local-only request row)."""
    from convask.served import served_prepass

    log = CallLog()
    purpose = D.purpose_tag(f"b1pre.{ctx.run_tag}", seq, arm)
    llm = ctx.make_client(purpose, log, True)
    fz.used = {}
    off: G.OffRecord | None = None
    with frozen_question(fz):
        if arm == G.ARM_OFF:
            with G.graph_off() as off:
                start, reached = served_prepass(
                    ctx.engine,
                    ctx.cfg,
                    llm,
                    user=ctx.user,
                    user_text=q.question,
                    answer_language_choice=q.answer_language,
                )
        else:
            start, reached = served_prepass(
                ctx.engine,
                ctx.cfg,
                llm,
                user=ctx.user,
                user_text=q.question,
                answer_language_choice=q.answer_language,
            )
    trace = dict(ctx.read_trace(start.trace_id) or {})
    router = trace.get("router") if isinstance(trace.get("router"), Mapping) else {}
    sources = read_sources_fn(ctx.engine, start.conversation_id)
    rec = {
        "type": "prepass",
        "item_id": q.item_id,
        "arm": arm,
        "seq": seq,
        "conversation_id": str(start.conversation_id),
        "trace_id": str(start.trace_id),
        "reached_writer": reached,
        "executed_path": router.get("path"),
        "classified_mode": router.get("classified_mode"),
        "material": material_of(sources, trace.get("selected"), router.get("path")),
        "writer_request_sha256": None
        if log.writer_messages is None
        else canonical_sha(log.writer_messages),
        "frozen": dict(fz.used),
        "calls": log.as_record(),
        "graph_off": None if off is None else off.as_record(),
    }
    if off is not None:
        # a missed A0 context would read as "no exposure": every OFF prepass turn is held to the trace-side checks
        problems = G.off_postcondition(
            router=router,
            stages=trace.get("stages"),
            selected=trace.get("selected"),
            delivered_kinds=[
                "chunk" if s.get("kind") in (None, "chunk") else str(s.get("kind")) for s in sources
            ],
            tensions_rendered=[],
            rec=off,
        )
        rec["off_postcondition"] = problems
        if problems:
            raise G.GraphOffBreach(
                f"A0 postcondition failed on the prepass of {q.item_id}: {problems}"
            )
    req = {"item_id": q.item_id, "arm": arm, "seq": seq, "writer_request": log.writer_messages}
    return rec, req


def run_prepass(
    qs: Sequence[Any],
    ctx: Any,
    *,
    aa_arm: str,
    width: int,
    watch: Any,
    manifest: Mapping[str, Any],
    turn: Callable[..., tuple[dict[str, Any], dict[str, Any]]] = prepass_turn,
) -> PrepassResult:
    """Questions fan out on ``width`` threads; inside a question its three turns are sequential (the A/A arm twice,
    then the other arm: the first takes the live draws). Identity read at the start and the end."""
    from concurrent.futures import ThreadPoolExecutor

    other = G.ARM_OFF if aa_arm == G.ARM_ON else G.ARM_ON
    order = (aa_arm, aa_arm, other)
    if width < 2 and len(qs) > 1:
        raise D.Refused("width < 2 on more than one question is a serial driver (PLANE.13)")
    refused = watch.begin()
    if refused:
        raise D.Refused(f"engine identity unreadable at the start for {refused}")
    root = ctx.writer.root
    req_path = root / "local-only" / "prepass-requests.jsonl"
    lock = threading.Lock()
    rows: list[dict[str, Any]] = []
    D._write_manifest(
        root,
        {
            **manifest,
            "prepass_version": PREPASS_VERSION,
            "order": list(order),
            "identity": watch.record(),
            "state": "running",
        },
    )
    inst = install_freeze()

    def one(q: Any) -> None:
        fz = Frozen()
        for seq, arm in enumerate(order, start=1):
            rec, req = turn(ctx, q, arm, seq, fz)
            with lock:
                rows.append(rec)
                with (root / "prepass.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, sort_keys=True) + "\n")
                with req_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(req, sort_keys=True, ensure_ascii=False) + "\n")

    faults: list[dict[str, Any]] = []
    try:
        with ThreadPoolExecutor(max_workers=max(1, width)) as ex:
            for f in [ex.submit(one, q) for q in qs]:
                exc = f.exception()
                if exc is not None:
                    from convask.capture import fault_record, write_fault_text

                    # m-2: class and code only outside local-only/; the message is kept under local-only/
                    faults.append(fault_record(exc))
                    write_fault_text(root, "prepass", exc)
    finally:
        uninstall_freeze(inst)
    watch.check("end")
    summary = {**exposure_summary(rows, aa_arm), "limits": list(PREPASS_LIMITS)}
    void = watch.void or ({"label": "fault", "faults": faults} if faults else None)
    D._write_manifest(
        root,
        {
            **manifest,
            "prepass_version": PREPASS_VERSION,
            "order": list(order),
            "identity": watch.record(),
            "state": "void" if void else "done",
            "void": void,
            "summary": summary,
            "limits": list(PREPASS_LIMITS),
        },
    )
    return PrepassResult(summary, void)
