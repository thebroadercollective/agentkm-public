"""The convask driver: scripted conversations through ``run_turn`` (conv) and ``run_ask`` (isolation) on a clone
(session 141 P3 lane DRIVER; plan §5 "Lane DRIVER" row 1; DESIGN §11).

One JOB = one (item, repeat): the ``conv`` arm runs every scripted turn in ONE conversation (then a Consolidate turn
when the item has ``consolidate``), and the ``isolation`` arm sends each turn's user text through ``run_ask``
single-shot. Jobs fan out across items on a thread pool of ``--width`` (never serial on a live engine: a width below
2 is refused unless the leg has a single job). Turns inside a conversation are sequential by nature.

Gold sources (DESIGN §11, R1-F5). A pack never names a run-time number. A ``drilldown_named`` turn's
``{focus_n}`` is replaced by ``[n]``, the live global number of its ``focus_gold_source`` among the numbers an
EARLIER answer of this conversation cited; when that source was never cited the item is NOT-APPLICABLE from that turn
on (recorded with the reason; the conversation stops there, its later turns depend on it). Every turn records its gold
chunk ids resolved to the numbers its delivered blocks carry (a ``claim_row`` block counts for its provenance chunk).
The isolation arm sends the SAME substituted text (today's single-shot behaviour with a literal ``[n]``), so it is
not-applicable exactly where the conv arm is.

Records (``<run-root>/``): ``records.jsonl`` — ids, counts, enums, timings, the attempt records' scalars, the turn
record (``turn_context``) with every text-bearing value replaced by its length; ``local-only/texts.jsonl`` — the user
texts, standalone queries, answers and the delivered blocks' text (the judge's input); ``run.json`` — the manifest
(pack / driver / toml / rubric shas, arms, width, repeats, engine identity start / checks / end, void, counts).

Calls: each (job, arm) gets its OWN LLM client whose gateway-ledger ``purpose`` is unique to it
(``convask.<run>.<job>.<arm>``); the client attribute reaches every thread the turn fans out to (Consolidate's
sections), so the gateway ledger (``KM_GATEWAY_LEDGER_DIR`` = ``<run-root>/ledger`` unless set) joins every call
attempt to its turn by (purpose, epoch window) — :mod:`convask.score` / :mod:`convask.cost` read it. The live client
is wrapped in ``km.evalx.adapters_live_claims._NoCacheLLM`` (LiteLLM cache busted).

Identity: :class:`convask.identity.IdentityWatch` at start, every ``--identity-every-s`` while submitting, and at
the end; a change VOIDS the leg (``run.json`` ``void``), stops submitting and exits 3.

Driver v2 (DESIGN-OI1165 r1 lane A, session 147): the conv arm's turns go through :mod:`convask.served` (the route's
merged config, call shape and five callbacks; a paused follow-up re-sent once with "continue", a second pause an error
row; the title call as a secondary after a first turn); each conv turn row gains ``served`` {streamed, paused,
continued, sends} and ``title`` {ok, length}; a turn with no answer is an error row (F21); the ledger directory is
FORCED under the run root with the refuse-default switch set (F22); the database is refused by PATTERN and by the kept
clone's keep comment (r1 m5). The isolation arm is unchanged (single-shot ``run_ask``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from convask import arms as AR
from convask.identity import DEFAULT_ALIASES, IdentityWatch, Reader, counter_delta
from convask.pack_schema import FOCUS_PLACEHOLDER, PackItem, Turn, load_pack, pack_sha
from km.common.jsonl import read_jsonl

DRIVER_VERSION = "convask-driver-v2"
#: The aliases one conversational turn holds a slot on (the width is capped by the tightest of them).
GENERATING_ALIASES: tuple[str, ...] = (
    "km-generate",
    "km-embed-text-retrieval",
    "km-embed-visual-retrieval",
    "km-rerank",
)
CONSOLIDATE_TURN = "consolidate"

#: DSN databases the driver refuses (run_turn / run_ask persist traces and answers). DESIGN-OI1165 r1 6.2 {r1 m5}
#: BINDING: the refusal is by PATTERN (:func:`refuse_database`), never this list alone: km_personal, every km_test_*
#: name and the kept K0 baseline clone (by name and by its keep comment) are refused too.
REFUSED_DATABASES = frozenset({"", "km", "km_test", "km_e2e", "km_personal"})
REFUSED_PREFIXES: tuple[str, ...] = ("km_test_", "km_personal_", "km_e2e_")
#: The kept K0 baseline clone (R-147-59) by name, and the clause its restore tool writes into COMMENT ON DATABASE
#: (/home/user/km-runs/s147/k0/tools/k0_clone_restore.sh:65), so a renamed or later kept clone is refused too.
KEPT_CLONES = frozenset({"km_clone_s147_k0"})
KEEP_CLAUSE = "the kept K0 baseline"


def refuse_database(name: str, comment: str | None = None) -> str | None:
    """Why a database may not carry a leg (None = it may): by pattern, by the kept clone's name and by its keep
    comment (a pure check over the name and the comment as read; DESIGN-OI1165 6.2 r1 m5, T-A6)."""
    if name in REFUSED_DATABASES or any(name.startswith(p) for p in REFUSED_PREFIXES):
        return f"refusing database {name!r}: run_turn/run_ask persist traces (use a capture copy of km, never km / km_test*)"
    if name in KEPT_CLONES:
        return f"refusing database {name!r}: the kept K0 baseline clone is never written (R-147-59)"
    if comment and KEEP_CLAUSE in comment:
        return f"refusing database {name!r}: its COMMENT carries the keep clause {KEEP_CLAUSE!r}"
    return None


def force_ledger_env(run_root: Path, environ: Any = None) -> dict[str, str]:
    """DESIGN-OI1165 F22 / 7.3: the leg's gateway-ledger directory is FORCED under the run root (a value already in the
    process environment never wins, unlike v1's setdefault) and the ledger's refuse-default switch is set."""
    from km.common import gateway_ledger

    env = os.environ if environ is None else environ
    env["KM_GATEWAY_LEDGER_DIR"] = str((Path(run_root) / "ledger").resolve())
    env[gateway_ledger.REFUSE_DEFAULT_ENV] = "1"
    # the ledger ON (F8 reads the leg's own ledger; an inherited KM_GATEWAY_LEDGER=0 would leave it empty)
    env["KM_GATEWAY_LEDGER"] = "1"
    # the WA-5 runaway copy (km.common.llm) holds model text: under local-only/ (LANE.09), never beside the ledger
    env["KM_RUNAWAY_CAPTURE_DIR"] = str(
        (Path(run_root) / "local-only" / "runaway-capture").resolve()
    )
    return {
        "KM_GATEWAY_LEDGER_DIR": env["KM_GATEWAY_LEDGER_DIR"],
        gateway_ledger.REFUSE_DEFAULT_ENV: env[gateway_ledger.REFUSE_DEFAULT_ENV],
        "KM_GATEWAY_LEDGER": env["KM_GATEWAY_LEDGER"],
        "KM_RUNAWAY_CAPTURE_DIR": env["KM_RUNAWAY_CAPTURE_DIR"],
    }


#: Keys of a turn record whose values are text (or may carry text): replaced by their length in records.jsonl.
TEXT_KEYS = frozenset(
    {
        "standalone_query",
        "user_text",
        "reshape_instruction",
        "title",
        "query",
        "markdown",
        "text",
        "uncited_sentences",
        "sentence",
        "excerpt",
        "statement",
        "heading",
        "label",
    }
)
#: Keys of ``turn_context`` (and the records built from it) whose string values are enums / ids / stamps, kept verbatim.
#: Every OTHER string becomes ``"<str len N>"`` unless it parses as a uuid, a hex digest, a number, a bool or a UTC
#: timestamp (Fable r1 F5: the turn record is open and growing, so an allowlist of TEXT keys alone let any short
#: single-token value under an unknown key — corpus-derived or model-written — through verbatim).
KNOWN_ENUM_KEYS = frozenset(
    {
        "action",
        "answer_language",
        "degraded",
        "expected",
        "finish_reason",
        "id",
        "kind",
        "language",
        "mode",
        "model",
        "outcome",
        "path",
        "phase",
        "piece",
        "query_language",
        "role",
        "router",
        "source",
        "sources",
        "stage",
        "standalone",
        "state",
        "status",
        "treatment",
        "turn_kind",
        "version",
    }
)
_ENUM = re.compile(r"^[A-Za-z0-9_.:\-/+=@]{0,80}$")
_SAFE_VALUE = re.compile(
    r"^(?:[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"  # uuid
    r"|(?:sha256:)?[0-9a-f]{12,64}"  # hex digest / prompt stamp
    r"|-?\d+(?:\.\d+)?"  # number
    r"|true|false|True|False|null|None"
    r"|\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?)$"  # UTC timestamp
)
_PIECE = re.compile(r"^(?:single|section-\d{1,3})$")
_PURPOSE_OK = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")


def sanitize(v: Any, key: str = "") -> Any:
    """Counts / ids / enums only: a text key's value or any free-text string becomes ``"<str len N>"``."""
    if isinstance(v, Mapping):
        return {str(k): sanitize(x, str(k)) for k, x in v.items()}
    if isinstance(v, list | tuple):
        if key in TEXT_KEYS:
            return f"<list len {len(v)}>"
        return [sanitize(x, key) for x in v]
    if isinstance(v, str):
        if key in TEXT_KEYS:
            return f"<str len {len(v)}>"
        if (key in KNOWN_ENUM_KEYS and _ENUM.match(v)) or _SAFE_VALUE.match(v):
            return v
        return f"<str len {len(v)}>"
    if isinstance(v, uuid.UUID):
        return str(v)
    return v


def cited_numbers(markdown: str | None) -> list[int]:
    """The ``[n]`` an answer cites — THE production reader (``post_checks.cited_ids``: code fences and the ``[[…]]``
    dialect masked), the same one the judge view and ``citation_check`` use (Fable r1 F3)."""
    from km.retrieval.post_checks import cited_ids

    return sorted(cited_ids(markdown or ""))


def _piece_label(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v)
    return s if _PIECE.match(s) else f"<str len {len(s)}>"


def block_record(b: Any) -> dict[str, Any]:
    """A delivered block (``CiteBlock`` v1 or ``CiteBlockV2``) as ids + its text (the text part goes local-only)."""
    kind = str(getattr(b, "kind", None) or "chunk")
    ref = getattr(b, "ref_id", None) or getattr(b, "chunk_id", None)
    return {
        "n": int(b.cite_id),
        "kind": kind,
        "ref_id": None if ref is None else str(ref),
        "rev": getattr(b, "rev", None),
        "title": str(getattr(b, "title", None) or getattr(b, "doc_title", None) or ""),
        "text": str(getattr(b, "text", "") or ""),
    }


def _ids(blocks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{k: b[k] for k in ("n", "kind", "ref_id", "rev")} for b in blocks]


def gold_numbers(gold: Sequence[str], blocks: Sequence[Mapping[str, Any]]) -> dict[str, list[int]]:
    """Each gold chunk id -> the numbers of the delivered blocks that carry it (chunk blocks and claim rows, whose
    ref is the provenance chunk). Page blocks never match a chunk gold."""
    want = {str(uuid.UUID(g)) for g in gold}
    out: dict[str, list[int]] = {g: [] for g in sorted(want)}
    for b in blocks:
        ref = b.get("ref_id")
        if b.get("kind") in ("chunk", "claim_row") and ref is not None:
            try:
                key = str(uuid.UUID(str(ref)))
            except ValueError:
                continue
            if key in out:
                out[key].append(int(b["n"]))
    return {g: sorted(set(v)) for g, v in out.items()}


def resolve_focus(focus: str, earlier: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The live number of ``focus`` (a gold chunk id) among the numbers EARLIER answers cited (R1-F5).

    ``earlier`` = the conv arm's earlier turn records (``delivered`` ids + ``cited``). Returns
    ``{"n": int|None, "turn": int|None, "reason": str|None}``; the smallest cited number wins, the latest turn that
    cited it is recorded.
    """
    key = str(uuid.UUID(focus))
    best: tuple[int, int] | None = None
    delivered_somewhere = False
    for rec in earlier:
        cited: set[int] = {int(x) for x in rec.get("cited") or ()}
        for b in rec.get("delivered") or ():
            if b.get("kind") not in ("chunk", "claim_row") or b.get("ref_id") is None:
                continue
            try:
                if str(uuid.UUID(str(b["ref_id"]))) != key:
                    continue
            except ValueError:
                continue
            delivered_somewhere = True
            n = int(b["n"])
            if n in cited and (
                best is None or n < best[0] or (n == best[0] and rec["turn"] > best[1])
            ):
                best = (n, int(rec["turn"]))
    if best is not None:
        return {"n": best[0], "turn": best[1], "reason": None}
    return {
        "n": None,
        "turn": None,
        "reason": "focus source delivered but not cited earlier"
        if delivered_somewhere
        else "focus source never delivered",
    }


def post_check_record(pc: Mapping[str, Any] | None) -> dict[str, Any]:
    """The post_check's scalars + the per-attempt records (OI-212 shape) WITHOUT sentence text."""
    pc = dict(pc or {})
    keep = {
        k: pc[k]
        for k in (
            "empty_selection",
            "ok",
            "citation_ok",
            "synthesis",
            "consolidated",
            "reshape",
            "zero_assertion",
            "page_only",
            "tension_ok",
            "attempts",
            "unresolved_refs",
        )
        if k in pc
    }
    keep["uncited_sentences_n"] = len(pc.get("uncited_sentences") or ())
    keep["attempt_details"] = [
        {
            "attempt": d.get("attempt"),
            "citation_ok": d.get("citation_ok"),
            "unresolved_refs": [int(x) for x in d.get("unresolved_refs") or ()],
            "uncited_sentences_total": d.get("uncited_sentences_total"),
            "zero_assertion": d.get("zero_assertion"),
            "page_only": d.get("page_only"),
            "regenerated": d.get("regenerated"),
            # the generated piece (consolidate's ``single`` / ``section-<k>``: an enum label, never a heading)
            "piece": _piece_label(d.get("piece")),
        }
        for d in pc.get("attempt_details") or ()
        if isinstance(d, Mapping)
    ]
    if isinstance(pc.get("carried_only"), Mapping):
        keep["carried_only"] = {
            "ok": pc["carried_only"].get("ok"),
            "outside": [int(x) for x in pc["carried_only"].get("outside") or ()],
        }
    if isinstance(pc.get("consolidation"), Mapping):
        c = pc["consolidation"]
        keep["consolidation"] = {"mode": c.get("mode"), "sections": c.get("sections")}
    return keep


# ------------------------------------------------------------------------------------------------ seams


@dataclass
class Seams:
    """Everything the driver reaches outside itself. Tests pass fakes; :func:`live_seams` builds the real ones."""

    engine: Any
    cfg: Any
    user: Any
    #: ``km.conversation.turn.run_turn`` signature
    run_turn: Callable[..., Any]
    #: ``km.retrieval.ask.run_ask`` signature
    run_ask: Callable[..., Any]
    #: purpose tag -> an LLM client whose every gateway-ledger record carries that purpose
    make_llm: Callable[[str], Any]
    #: trace_id -> the stored ``turn_context`` (or None)
    read_turn_context: Callable[[uuid.UUID], Mapping[str, Any] | None] = lambda _t: None
    clock: Callable[[], float] = time.time


@dataclass
class Writer:
    """Thread-safe JSONL appends: ids-only records and local-only texts (resume reads ``job_done`` rows)."""

    root: Path
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        (self.root / "local-only").mkdir(parents=True, exist_ok=True)

    @property
    def records_path(self) -> Path:
        return self.root / "records.jsonl"

    @property
    def texts_path(self) -> Path:
        return self.root / "local-only" / "texts.jsonl"

    def _append(self, path: Path, row: Mapping[str, Any]) -> None:
        line = json.dumps(row, sort_keys=True, ensure_ascii=False, default=str) + "\n"
        with self._lock, path.open("a", encoding="utf-8") as fh:
            fh.write(line)

    def record(self, row: Mapping[str, Any]) -> None:
        self._append(self.records_path, row)

    def text(self, row: Mapping[str, Any]) -> None:
        self._append(self.texts_path, row)

    def done_jobs(self) -> set[tuple[str, int, str]]:
        if not self.records_path.exists():
            return set()
        out: set[tuple[str, int, str]] = set()
        for r in read_jsonl(self.records_path):  # "\n" only (OI-740)
            if r.get("type") == "job_done":
                out.add((str(r["item_id"]), int(r["repeat"]), str(r["arm"])))
        return out


def purpose_tag(run_tag: str, job_no: int, arm: str) -> str:
    tag = f"convask.{run_tag}.{job_no}.{arm}"
    if not _PURPOSE_OK.fullmatch(tag):
        raise ValueError(f"purpose tag {tag!r} is not a valid gateway-ledger purpose")
    return tag


# ------------------------------------------------------------------------------------------------ one job


@dataclass
class TurnPlan:
    """What one scripted turn sends, after the focus substitution (or why it cannot run)."""

    index: int
    turn: Turn
    text: str | None
    focus: dict[str, Any] | None
    na_reason: str | None


def plan_text(t: Turn, index: int, earlier: Sequence[Mapping[str, Any]]) -> TurnPlan:
    if t.follow_up_type == "drilldown_named":
        assert t.focus_gold_source is not None  # pack_schema guarantees it
        f = resolve_focus(t.focus_gold_source, earlier)
        if f["n"] is None:
            return TurnPlan(index, t, None, f, f"turn {index}: {f['reason']}")
        return TurnPlan(index, t, t.user_text.replace(FOCUS_PLACEHOLDER, f"[{f['n']}]"), f, None)
    focus = resolve_focus(t.focus_gold_source, earlier) if t.focus_gold_source else None
    return TurnPlan(index, t, t.user_text, focus, None)


def _interp_record(interp: Any) -> dict[str, Any] | None:
    if interp is None:
        return None
    return {
        "kind": interp.kind,
        "focus_cites": [int(x) for x in interp.focus_cites],
        "focus_turn": interp.focus_turn,
        "correction": bool(interp.correction),
        "degraded": bool(interp.degraded),
        "has_reshape_instruction": interp.reshape_instruction is not None,
    }


def _warn_kinds(ws: Iterable[Mapping[str, Any]] | None) -> list[str]:
    return [str(w.get("kind") or w.get("class") or "?") for w in ws or ()]


@dataclass
class JobContext:
    item: PackItem
    repeat: int
    job_no: int
    run_tag: str
    seams: Seams
    writer: Writer


def _base(ctx: JobContext, arm: str, turn: int | str) -> dict[str, Any]:
    return {
        "item_id": ctx.item.item_id,
        "language": ctx.item.language,
        "repeat": ctx.repeat,
        "arm": arm,
        "turn": turn,
    }


def _turn_rows(
    ctx: JobContext,
    arm: str,
    plan: TurnPlan | None,
    turn_label: int | str,
    *,
    answer: Any,
    t0: float,
    t1: float,
    purpose: str,
    conv_numbers_before: Sequence[int],
    extra: Mapping[str, Any],
    texts_extra: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    blocks = [block_record(b) for b in (answer.citations or ())]
    cited = cited_numbers(answer.markdown)
    t = plan.turn if plan is not None else None
    rec: dict[str, Any] = {
        "type": "turn",
        **_base(ctx, arm, turn_label),
        "follow_up_type": t.follow_up_type if t else CONSOLIDATE_TURN,
        "expect_kind": t.expect_kind if t else "consolidated",
        "ok": True,
        "purpose": purpose,
        "t0": round(t0, 3),
        "t1": round(t1, 3),
        "wall_ms": round((t1 - t0) * 1000.0, 1),
        "trace_id": str(answer.trace_id),
        "status": answer.status,
        "delivered": _ids(blocks),
        "cited": cited,
        "conv_numbers_before": sorted({int(n) for n in conv_numbers_before}),
        "post_check": post_check_record(answer.post_check),
        "answer_warnings": _warn_kinds(answer.warnings),
        "gold": gold_numbers(t.gold_sources, blocks) if t else {},
        "focus": plan.focus if plan else None,
        "checklist_ids": [f.fact_id for f in t.checklist] if t else [],
        **extra,
    }
    txt: dict[str, Any] = {
        **_base(ctx, arm, turn_label),
        "trace_id": str(answer.trace_id),
        "user_text": plan.text if plan else "",
        "markdown": answer.markdown,
        "blocks": blocks,
        **texts_extra,
    }
    return rec, txt


def _error_row(
    ctx: JobContext, arm: str, turn: int | str, exc: BaseException, t0: float, t1: float
) -> dict[str, Any]:
    return {
        "type": "turn",
        **_base(ctx, arm, turn),
        "ok": False,
        "error_class": type(exc).__name__,
        "t0": round(t0, 3),
        "t1": round(t1, 3),
        "wall_ms": round((t1 - t0) * 1000.0, 1),
    }


def run_conv_arm(ctx: JobContext) -> list[dict[str, Any]]:
    """The conv arm of one job: scripted turns in one conversation, then Consolidate. Returns the turn records."""
    s = ctx.seams
    purpose = purpose_tag(ctx.run_tag, ctx.job_no, AR.ARM_CONV)
    llm = s.make_llm(purpose)
    conversation_id: uuid.UUID | None = None
    done: list[dict[str, Any]] = []
    numbers: set[int] = set()
    na: str | None = None
    failed = False
    for i, t in enumerate(ctx.item.turns):
        plan = plan_text(t, i, done)
        if plan.text is None:
            na = plan.na_reason
            ctx.writer.record(
                {
                    "type": "not_applicable",
                    **_base(ctx, AR.ARM_CONV, i),
                    "reason": na,
                    "focus": plan.focus,
                }
            )
            break
        t0 = s.clock()
        try:
            out = s.run_turn(
                s.engine,
                s.cfg,
                llm,
                user=s.user,
                conversation_id=conversation_id,
                user_text=plan.text,
                action="ask",
                retry_of=None,
                answer_language_choice=None,
            )
        except Exception as exc:  # noqa: BLE001 — a failed turn is a finding; the conversation stops (later turns depend)
            ctx.writer.record(_error_row(ctx, AR.ARM_CONV, i, exc, t0, s.clock()))
            failed = True
            break
        t1 = s.clock()
        if getattr(out, "awaiting_choice", False) or getattr(out, "answer", None) is None:
            # F21: a paused (or answerless) turn is an error row, never an AttributeError in the row builder
            ctx.writer.record(
                {
                    **_error_row(ctx, AR.ARM_CONV, i, RuntimeError("no answer"), t0, t1),
                    "error_class": "awaiting_choice"
                    if getattr(out, "awaiting_choice", False)
                    else "no_answer",
                }
            )
            failed = True
            break
        conversation_id = out.conversation_id
        tc = s.read_turn_context(out.trace_id)
        interp = out.interpretation
        rec, txt = _turn_rows(
            ctx,
            AR.ARM_CONV,
            plan,
            i,
            answer=out.answer,
            t0=t0,
            t1=t1,
            purpose=purpose,
            conv_numbers_before=numbers,
            extra={
                "conversation_id": str(out.conversation_id),
                "turn_index": out.turn_index,
                "attempt": out.attempt,
                "turn_kind": out.turn_kind,
                "interpretation": _interp_record(interp),
                "sources_added": sorted(int(x["cite_n"]) for x in out.sources_added),
                "warnings": _warn_kinds(out.warnings),
                "turn_context": sanitize(tc) if tc is not None else None,
                "served": getattr(out, "served", None),
                "title": getattr(out, "title", None),
            },
            texts_extra={
                "standalone_query": None if interp is None else interp.standalone_query,
                "reshape_instruction": None if interp is None else interp.reshape_instruction,
            },
        )
        ctx.writer.record(rec)
        ctx.writer.text(txt)
        done.append(rec)
        numbers.update(b["n"] for b in rec["delivered"])
        numbers.update(rec["sources_added"])
    if (
        ctx.item.consolidate is not None
        and na is None
        and not failed
        and conversation_id is not None
    ):
        label = CONSOLIDATE_TURN
        t0 = s.clock()
        try:
            out = s.run_turn(
                s.engine,
                s.cfg,
                llm,
                user=s.user,
                conversation_id=conversation_id,
                user_text="",
                action="consolidate",
                retry_of=None,
                answer_language_choice=None,
            )
        except Exception as exc:  # noqa: BLE001
            ctx.writer.record(_error_row(ctx, AR.ARM_CONV, label, exc, t0, s.clock()))
        else:
            if getattr(out, "answer", None) is None:
                ctx.writer.record(
                    {
                        **_error_row(
                            ctx, AR.ARM_CONV, label, RuntimeError("no answer"), t0, s.clock()
                        ),
                        "error_class": "no_answer",
                    }
                )
                return done
            t1 = s.clock()
            tc = s.read_turn_context(out.trace_id)
            rec, txt = _turn_rows(
                ctx,
                AR.ARM_CONV,
                None,
                label,
                answer=out.answer,
                t0=t0,
                t1=t1,
                purpose=purpose,
                conv_numbers_before=numbers,
                extra={
                    "conversation_id": str(out.conversation_id),
                    "turn_index": out.turn_index,
                    "attempt": out.attempt,
                    "turn_kind": out.turn_kind,
                    "interpretation": None,
                    "sources_added": sorted(int(x["cite_n"]) for x in out.sources_added),
                    "warnings": _warn_kinds(out.warnings),
                    "turn_context": sanitize(tc) if tc is not None else None,
                    "served": getattr(out, "served", None),
                    "title": getattr(out, "title", None),
                },
                texts_extra={},
            )
            ctx.writer.record(rec)
            ctx.writer.text(txt)
            done.append(rec)
    return done


def run_isolation_arm(
    ctx: JobContext, conv_rows: Sequence[Mapping[str, Any]] | None
) -> list[dict[str, Any]]:
    """The isolation arm: each turn's user text through ``run_ask`` single-shot. A ``drilldown_named`` turn sends the
    conv arm's substituted text; without a conv run of this job (or where conv was not-applicable) it is
    not-applicable here too."""
    s = ctx.seams
    purpose = purpose_tag(ctx.run_tag, ctx.job_no, AR.ARM_ISOLATION)
    llm = s.make_llm(purpose)
    conv_by_turn = {int(r["turn"]): r for r in conv_rows or () if isinstance(r.get("turn"), int)}
    out_rows: list[dict[str, Any]] = []
    for i, t in enumerate(ctx.item.turns):
        if t.follow_up_type == "drilldown_named":
            cr = conv_by_turn.get(i)
            if cr is None or not cr.get("focus") or cr["focus"].get("n") is None:
                ctx.writer.record(
                    {
                        "type": "not_applicable",
                        **_base(ctx, AR.ARM_ISOLATION, i),
                        "reason": f"turn {i}: no conv-arm number for the focus source",
                    }
                )
                break
            plan = TurnPlan(
                i,
                t,
                t.user_text.replace(FOCUS_PLACEHOLDER, f"[{cr['focus']['n']}]"),
                cr["focus"],
                None,
            )
        else:
            plan = TurnPlan(i, t, t.user_text, None, None)
        t0 = s.clock()
        try:
            ans = s.run_ask(s.engine, s.cfg, llm, query=plan.text, user_id=str(s.user.user_id))
        except Exception as exc:  # noqa: BLE001 — recorded; isolation turns are independent, so the arm continues
            ctx.writer.record(_error_row(ctx, AR.ARM_ISOLATION, i, exc, t0, s.clock()))
            continue
        t1 = s.clock()
        rec, txt = _turn_rows(
            ctx,
            AR.ARM_ISOLATION,
            plan,
            i,
            answer=ans,
            t0=t0,
            t1=t1,
            purpose=purpose,
            conv_numbers_before=(),
            extra={"turn_kind": "single_shot", "interpretation": None},
            texts_extra={},
        )
        ctx.writer.record(rec)
        ctx.writer.text(txt)
        out_rows.append(rec)
    return out_rows


def run_job(
    ctx: JobContext, live_arms: Sequence[str], done: set[tuple[str, int, str]]
) -> dict[str, Any]:
    """Run one job's live arms (conv first: isolation reuses its focus numbers). A done arm is skipped (resume)."""
    s = ctx.seams
    summary: dict[str, Any] = {"item_id": ctx.item.item_id, "repeat": ctx.repeat, "arms": {}}
    conv_rows: list[dict[str, Any]] | None = None
    if AR.ARM_CONV in live_arms and (ctx.item.item_id, ctx.repeat, AR.ARM_CONV) not in done:
        t0 = s.clock()
        conv_rows = run_conv_arm(ctx)
        _job_done(ctx, AR.ARM_CONV, conv_rows, t0)
        summary["arms"][AR.ARM_CONV] = len(conv_rows)
    elif AR.ARM_CONV in live_arms:
        conv_rows = _read_arm_rows(ctx.writer, ctx.item.item_id, ctx.repeat, AR.ARM_CONV)
    if (
        AR.ARM_ISOLATION in live_arms
        and (ctx.item.item_id, ctx.repeat, AR.ARM_ISOLATION) not in done
    ):
        t0 = s.clock()
        rows = run_isolation_arm(ctx, conv_rows)
        _job_done(ctx, AR.ARM_ISOLATION, rows, t0)
        summary["arms"][AR.ARM_ISOLATION] = len(rows)
    return summary


def _job_done(ctx: JobContext, arm: str, rows: Sequence[Mapping[str, Any]], t0: float) -> None:
    ctx.writer.record(
        {
            "type": "job_done",
            "item_id": ctx.item.item_id,
            "repeat": ctx.repeat,
            "arm": arm,
            "turns_ok": len(rows),
            "wall_ms": round((ctx.seams.clock() - t0) * 1000.0, 1),
        }
    )


def _read_arm_rows(writer: Writer, item_id: str, repeat: int, arm: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not writer.records_path.exists():
        return rows
    for r in read_jsonl(writer.records_path):  # "\n" only (OI-740)
        if (
            r.get("type") == "turn"
            and r.get("ok")
            and (r["item_id"], r["repeat"], r["arm"]) == (item_id, repeat, arm)
        ):
            rows.append(r)
    return rows


# ------------------------------------------------------------------------------------------------ the leg


class Refused(RuntimeError):
    """A precondition of the leg does not hold; nothing ran."""


def fanout_width(
    toml: Mapping[str, Any], requested: int, aliases: Sequence[str] = GENERATING_ALIASES
) -> tuple[int, dict[str, int], str]:
    """``resolve_fanout_width`` over the generating aliases; a width above the tightest cap is :class:`Refused` with
    both numbers (the ceiling and each alias's cap) instead of a traceback (Fable r1 F6)."""
    from km.evalx.adapters_live_retrieval import FanoutWidthError, resolve_fanout_width

    try:
        return resolve_fanout_width(aliases, dict(toml), requested)
    except FanoutWidthError as exc:
        ceiling, caps, _mode = resolve_fanout_width(aliases, dict(toml), None)
        raise Refused(
            f"--width {requested} exceeds the tightest engine cap {ceiling} "
            f"({', '.join(f'{k}:{v}' for k, v in sorted(caps.items()))}): {exc}"
        ) from exc


@dataclass
class LegResult:
    jobs: int
    completed: int
    errors: int
    void: dict[str, Any] | None
    peak_in_flight: int
    manifest: dict[str, Any]


def run_leg(
    items: Sequence[PackItem],
    seams: Seams,
    writer: Writer,
    *,
    live_arms: Sequence[str],
    width: int,
    repeats: int,
    watch: IdentityWatch,
    identity_every_s: float,
    manifest: dict[str, Any],
    run_tag: str | None = None,
    cache_counters: Callable[[], Mapping[str, float] | None] | None = None,
) -> LegResult:
    """Fan the jobs out on ``width`` threads with identity checks; writes ``run.json`` at the start and the end."""
    bad = [a for a in live_arms if a not in AR.LIVE_ARMS]
    if bad or not live_arms:
        raise Refused(f"live arms must be a non-empty subset of {AR.LIVE_ARMS}: {list(live_arms)}")
    if repeats < 1:
        raise Refused("repeats must be >= 1")
    jobs = [(it, r) for r in range(repeats) for it in items]
    if width < 2 and len(jobs) > 1:
        raise Refused(
            "width < 2 on more than one job is a serial driver on a live engine (never-idle-GPU rule)"
        )
    refused = watch.begin()
    if refused:
        raise Refused(f"engine identity unreadable at the start for {refused}")
    run_tag = run_tag or uuid.uuid4().hex[:8]
    done = writer.done_jobs()
    cache_start = dict(cache_counters() or {}) if cache_counters is not None else None
    manifest = {
        **manifest,
        "driver_version": DRIVER_VERSION,
        "run_tag": run_tag,
        "live_arms": list(live_arms),
        "width": width,
        "repeats": repeats,
        "jobs": len(jobs),
        "resumed_done": len(done),
        "started_at": seams.clock(),
        "job_purposes": {f"{it.item_id}#r{r}": n for n, (it, r) in enumerate(jobs)},
    }
    _write_manifest(writer.root, {**manifest, "identity": watch.record(), "state": "running"})
    lock = threading.Lock()
    infl = {"now": 0, "peak": 0}
    errors: list[dict[str, Any]] = []

    def one(n: int, it: PackItem, r: int) -> dict[str, Any]:
        with lock:
            infl["now"] += 1
            infl["peak"] = max(infl["peak"], infl["now"])
        try:
            return run_job(JobContext(it, r, n, run_tag, seams, writer), live_arms, done)
        finally:
            with lock:
                infl["now"] -= 1

    completed = 0
    last_check = seams.clock()
    stopped = False
    with ThreadPoolExecutor(max_workers=max(1, width)) as ex:
        pending: set[Future[dict[str, Any]]] = set()
        queue = list(enumerate(jobs))
        while queue or pending:
            while queue and len(pending) < width and not stopped:
                if seams.clock() - last_check >= identity_every_s:
                    last_check = seams.clock()
                    if not watch.check(f"interval@{completed}"):
                        stopped = True
                        break
                n, (it, r) = queue.pop(0)
                pending.add(ex.submit(one, n, it, r))
            if stopped:
                queue.clear()
            if not pending:
                break
            finished, pending = wait(pending, return_when=FIRST_COMPLETED)
            for f in finished:
                exc = f.exception()
                if exc is not None:
                    errors.append({"error_class": type(exc).__name__})
                else:
                    completed += 1
    watch.check("end")
    cache_end = dict(cache_counters() or {}) if cache_counters is not None else None
    final = {
        **manifest,
        "identity": watch.record(),
        "state": "void" if watch.void else "done",
        "finished_at": seams.clock(),
        "completed": completed,
        "job_errors": errors,
        "peak_in_flight": infl["peak"],
        "prefix_cache_report_only": {
            "start": cache_start,
            "end": cache_end,
            "delta": counter_delta(cache_start, cache_end),
        },
    }
    _write_manifest(writer.root, final)
    return LegResult(len(jobs), completed, len(errors), watch.void, infl["peak"], final)


def _write_manifest(root: Path, m: Mapping[str, Any]) -> None:
    tmp = root / "run.json.tmp"
    tmp.write_text(json.dumps(m, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
    tmp.replace(root / "run.json")


# ------------------------------------------------------------------------------------------------ live wiring


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def instrument_shas() -> dict[str, str]:
    """sha256 of every convask source file + both rubrics (the driver/rubric manifest keys)."""
    here = Path(__file__).resolve().parent
    files = sorted([*here.glob("*.py"), *(here / "rubrics").glob("*.md")])
    return {str(p.relative_to(here)): file_sha(p) for p in files}


def git_head(repo: Path) -> str | None:  # pragma: no cover - environment
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return out.stdout.strip() or None


def clone_dsn(base: str, db: str) -> str:
    """``base`` (the env's DSN) with its database replaced by ``db`` (query string kept)."""
    if not base or "/" not in base:
        raise Refused("KM_DATABASE_URL is not set (load /etc/km/env first)")
    head, _, tail = base.rpartition("/")
    query = tail.split("?", 1)[1] if "?" in tail else ""
    return f"{head}/{db}" + (f"?{query}" if query else "")


def database_of(dsn: str) -> str:
    return dsn.rstrip("/").rsplit("/", 1)[-1].split("?")[0]


def read_turn_context(engine: Any, trace_id: uuid.UUID) -> Mapping[str, Any] | None:
    """The stored ``turn_context`` of one trace (DESIGN §6.7), read back after the turn committed."""
    from sqlalchemy import text

    with engine.connect() as c:
        return c.execute(
            text("SELECT turn_context FROM km.retrieval_traces WHERE trace_id = :t"),
            {"t": trace_id},
        ).scalar_one_or_none()


class ServedOutcome:
    """A served turn's ``TurnOutcome`` with the seam's record (``served``) and the title secondary (``title``);
    every other attribute reads through to the outcome."""

    def __init__(
        self, outcome: Any, served: Mapping[str, Any], title: Mapping[str, Any] | None
    ) -> None:
        self._outcome = outcome
        self.served = {
            k: served[k] for k in ("streamed", "paused", "continued", "sends") if k in served
        }
        self.title = None if title is None else dict(title)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._outcome, name)


def served_run_turn(
    engine: Any,
    cfg: Any,
    llm: Any,
    *,
    user: Any,
    conversation_id: uuid.UUID | None,
    user_text: str,
    action: str,
    retry_of: uuid.UUID | None,
    answer_language_choice: str | None,
) -> ServedOutcome:
    """The conv arm's turn through :mod:`convask.served` (driver v2; DESIGN-OI1165 4.1): the route's call shape, the
    pause disposition (re-sent once with "continue"), then the title secondary for a turn the route would title."""
    from convask.served import served_title, served_turn

    t = served_turn(
        engine,
        cfg,
        llm,
        user=user,
        conversation_id=conversation_id,
        user_text=user_text,
        action=action,
        retry_of=retry_of,
        answer_language_choice=answer_language_choice,
    )
    return ServedOutcome(t.outcome, t.record, served_title(llm, cfg, t.start))


def real_seams(
    engine: Any, cfg: Any, user: Any, make_llm: Callable[[str], Any], *, served: bool = True
) -> Seams:
    """The REAL turn / ask entry points on ``engine`` (the integration probe passes a fake LLM factory). The conv arm
    goes through the served seam (driver v2); ``served=False`` is v1's bare ``run_turn`` (kept only as the known-bad
    of the route-parity test)."""
    from km.conversation.turn import run_turn
    from km.retrieval.ask import run_ask

    return Seams(
        engine=engine,
        cfg=cfg,
        user=user,
        run_turn=served_run_turn if served else run_turn,
        run_ask=run_ask,
        make_llm=make_llm,
        read_turn_context=lambda t: read_turn_context(engine, t),
    )


def live_seams(
    cfg: Any, user_id: str, *, client_cfg: Any = None
) -> Seams:  # pragma: no cover - live (the canary is its execution)
    """``cfg`` is the turn's (merged) config; the clients are built from ``client_cfg`` (the un-merged run config,
    as the route's ``request_llm`` builds its client from ``load_config()``; DESIGN-OI1165 F2 r1 m4)."""
    from convask.calls import GuardedClient
    from km.api.auth import UserCtx
    from km.common.db import make_engine
    from km.common.llm import LLMClient
    from km.evalx.adapters_live_claims import _NoCacheLLM

    ccfg = cfg if client_cfg is None else client_cfg

    def make_llm(purpose: str) -> Any:
        # the alias guard (convask.calls): a km-decide / km-verify or any unlisted alias is refused before it is sent
        return GuardedClient(_NoCacheLLM(LLMClient(ccfg, purpose=purpose)))

    user = UserCtx(user_id=user_id, display=user_id, role="user", can_adjudicate=False)
    return real_seams(make_engine(ccfg, role="api"), cfg, user, make_llm)


def preflight(
    cfg: Any, *, dsn: str, expect_db: str, current_db: str, db_comment: str | None = None
) -> dict[str, Any]:
    """The leg's refusals (pure over its inputs): the database by PATTERN and by the keep comment (r1 m5), the names
    agreeing, the lever on, the retrieval phase. ``cfg`` is the EFFECTIVE config the turns receive."""
    from km.common.config import cfg_value
    from km.conversation.config import conversation_config

    db = database_of(dsn)
    for name in {db, expect_db, current_db}:
        why = refuse_database(name, db_comment)
        if why:
            raise Refused(why)
    if db != expect_db or current_db != expect_db:
        raise Refused(
            f"database mismatch: dsn={db!r} current={current_db!r} expected={expect_db!r}"
        )
    conv = conversation_config(cfg)
    if not conv.enabled:
        raise Refused(
            "[conversation].enabled is false in the effective config (the conv arm needs the lever on)"
        )
    phase = str(
        os.environ.get("KM_SYSTEM_PHASE") or cfg_value(cfg.toml, "system.phase", "ingestion")
    )
    if phase != "retrieval":
        raise Refused(
            f"[system].phase is {phase!r}; a conversational reading needs the retrieval plane"
        )
    return {"database": db, "phase": phase, "conversation_enabled": True}


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - live
    ap = argparse.ArgumentParser(
        description="convask driver (lane DRIVER): scripted conversations on a clone"
    )
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument(
        "--toml", type=Path, required=True, help="run-local km.toml ([conversation].enabled = true)"
    )
    ap.add_argument(
        "--db",
        required=True,
        help="the CLONE's database name (never km / km_test); the DSN is KM_DATABASE_URL with its database replaced, "
        "so no credential ever sits on the command line",
    )
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--arms", default="conv,isolation")
    ap.add_argument("--width", type=int, required=True)
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--items", default="", help="comma-separated item ids (default: all)")
    ap.add_argument("--aliases", default=",".join(DEFAULT_ALIASES))
    ap.add_argument("--identity-every-s", type=float, default=600.0)
    ap.add_argument("--user-id", default="convask")
    a = ap.parse_args(argv)
    try:
        return _main(a)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


def _main(a: argparse.Namespace) -> int:  # pragma: no cover - live
    from sqlalchemy import text

    from convask.identity import live_prefix_cache_reader, live_reader
    from convask.served import served_cfg
    from km.common import gateway_ledger
    from km.common.config import load_config

    a.run_root.mkdir(parents=True, exist_ok=True)
    why = refuse_database(a.db)
    if why:
        raise Refused(why)
    dsn = clone_dsn(os.environ.get("KM_DATABASE_URL") or "", a.db)
    os.environ["KM_DATABASE_URL"] = dsn
    ledger_env = force_ledger_env(a.run_root)  # F22: forced, never setdefault
    client_cfg = load_config(toml_path=a.toml)
    items = load_pack(a.pack)
    if a.items:
        want = set(a.items.split(","))
        items = [i for i in items if i.item_id in want]
    seams = live_seams(client_cfg, a.user_id)
    cfg, cfg_rec = served_cfg(
        seams.engine, client_cfg
    )  # the route's merged config (F2) for the turns only
    seams.cfg = cfg
    with seams.engine.connect() as c:
        current = str(c.execute(text("SELECT current_database()")).scalar())
        comment = c.execute(
            text(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = :d"
            ),
            {"d": a.db},
        ).scalar()
    pre = preflight(cfg, dsn=dsn, expect_db=a.db, current_db=current, db_comment=comment)
    # Every turn holds a slot on each alias in turn: the width may not exceed the tightest engine's dispatcher cap
    # (a width above it is REFUSED, naming the caps). Consolidate's section fan-out runs inside one job, on top.
    width, caps, dispatch_mode = fanout_width(dict(cfg.toml), a.width)
    reader: Reader = live_reader(cfg.llm_base_url, cfg.llm_api_key)
    watch = IdentityWatch(tuple(x for x in a.aliases.split(",") if x), reader)
    repo = Path(__file__).resolve().parents[3]
    from convask import pins as P

    manifest = {
        # DESIGN-OI1165 6.1 / lane B's READS: the pin block (tree hashes, km.toml / uv.lock, each conversation role's
        # resolved prompt, host-local files, the environment, pgvector)
        **P.leg_pins(repo, git_head(repo) or "HEAD", seams.engine, cfg),
        "pack": str(a.pack),
        "pack_sha256": pack_sha(a.pack),
        "toml_sha256": file_sha(a.toml),
        "instrument_sha256": instrument_shas(),
        "git_head": git_head(repo),
        "preflight": pre,
        "served_cfg": cfg_rec,
        "adapter": "live",
        "fanout": {
            "requested": a.width,
            "width": width,
            "caps": caps,
            "dispatch_mode": dispatch_mode,
        },
        "ledger_dir": ledger_env["KM_GATEWAY_LEDGER_DIR"],
        "items": [i.item_id for i in items],
    }
    try:
        res = run_leg(
            items,
            seams,
            Writer(a.run_root),
            live_arms=[x for x in a.arms.split(",") if x],
            width=width,
            repeats=a.repeats,
            watch=watch,
            identity_every_s=a.identity_every_s,
            manifest=manifest,
            cache_counters=live_prefix_cache_reader(
                "km-generate", cfg.llm_base_url, cfg.llm_api_key
            ),
        )
    finally:
        gateway_ledger.flush()
    print(
        json.dumps(
            {
                "jobs": res.jobs,
                "completed": res.completed,
                "errors": res.errors,
                "void": bool(res.void),
                "peak_in_flight": res.peak_in_flight,
            },
            sort_keys=True,
        )
    )
    return 3 if res.void else (1 if res.errors else 0)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
