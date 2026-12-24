"""`km models sync | state | show | check` — the endpoint -> model map's commands (session 146 lane L1; owner R-146-14,
R-146-16; design DESIGN-MODELMAP 2.1 "WHO WRITES IT", 2.9 "THE TWO REPORTS"; plan TASKPLAN-L1-MAP M-5, M-6).

* ``sync [--alias E ...]`` — OI-1320 (R-147-264): a READ-ONLY DIAGNOSTIC, refused unless [models].engine_reads =
  "allowed" (off by default). It reads every endpoint (or the named ones) by its family reader and prints each engine's
  reported model beside the owner's statement; it WRITES NOTHING (the record's only model writer is ``state``), then
  prints the check report.
* ``state --alias E --model M [--served-name S] [--max-model-len N] [--prefix-caching on|off]
  [--reasoning-default on|off] --source "<owner words / ruling id>"`` — the owner's statement (R-147-264), written by
  ``km.dispatch.statements.state_model``, the function the web app's admin page calls too (OI-1346). Where [models].engine_reads = "allowed" it makes ONE live read first, as a DIAGNOSTIC
  (OI-1320: a different reported model is printed as a NOTE, never a refusal; T-M1d's rc 4 is retired); it writes
  verify "none" where engine reads are forbidden (the code default since OI-1320, T-M1c).
* ``show [--json]`` — the record and each endpoint's status, basis, age, knowledge-row state and window.
* ``check [--phase P] [--json]`` — "what does this re-serve touch": seven lines; rc 0 clean, 3 attention. Lines 1-3
  of the phase's endpoints are COUNTED; lines 4-7 are report-only; an unread endpoint of the OTHER phase is printed
  and not counted; a stated entry is clean, an engine-read (recorded) entry of the phase is COUNTED (R-147-285 Q2,
  OI-1320); the C1 hold line is printed in every case and counted in none (D-1292 (1)). ``--json`` names, per item, whether it was counted and why.

``show`` and ``check`` are REPORT commands: they never write a ledger row (they resolve with emit off and print a
malformed record's fault themselves) and never write the record. ``check`` makes ONE store read (the C1 line: the
binding row by the design's action literal, READ ONLY, 2 s); ``show`` and the ``km status`` block make none.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import click

from km.common import modelmap as mm
from km.common.config import Config, load_config
from km.dispatch import statements

#: The design-fixed action of the C1 legacy-root binding row (DESIGN-MODELMAP 2.3 (iv)); lane L12's test asserts it
#: equals ``km.claims.adjudication.qa.LEGACY_ROOT_BINDING_AUDIT_ACTION`` (its C-8). Rendered into the SQL as a LITERAL
#: (never a bound parameter): a partial index is provable only for a literal (the house rule of migration 0034).
C1_BINDING_AUDIT_ACTION = "adjudication.legacy_root_binding"
#: The C1 read's statement timeout.
C1_READ_TIMEOUT_MS = 2000
RC_CLEAN = 0
RC_ATTENTION = 3
#: `state` refused: a live read succeeded and names another model.
RC_STATE_REFUSED = 4
#: Line-1 statuses that need attention (counted for the phase's endpoints).
ATTENTION_STATUSES = frozenset({mm.MISMATCH, mm.OBSERVED, mm.UNREAD, mm.AMBIGUOUS, mm.UNBOUND})
#: Report JSON schema.
CHECK_SCHEMA = "km-models-check-v1"
SHOW_SCHEMA = "km-models-show-v1"
#: Concurrent live reads of one report (I/O only; each read is bounded at 2 s per hop).
READ_WIDTH = 8

HAND_EDIT_SENTENCE = (
    "A hand edit of the record leaves no trace: it is seen ONLY through the live read — as `mismatch` wherever the "
    "endpoint's engine answers, and NOT AT ALL while that endpoint cannot be read (no sha ties the file to its last "
    "audit row)."
)
#: OI-1320 (R-147-263 / R-147-264): NOTHING refuses or falls back because engine reads are forbidden — every stage reads
#: the owner's statement (km.common.modelmap.stated). What refuses or falls back is an endpoint with NO ENTRY; printed by
#: `show` under the switch (the name is kept for its readers).
FORBIDDEN_REFUSALS = (
    "machine adjudication, tension detection and the graph-link door (INV.03b: no stated root refuses)",
    "the decision model d3 (no stated root: its identity pin reads unread and the recorder pauses)",
    "the dots OCR path (no stated root: the job runs km-ocr and every page is marked)",
    "the embed canary and re-pin (no stated serve identity: unread)",
    "fact-match's embedder (no stated root refuses)",
    "the reranker (no stated root refuses: no profile is guessed)",
    "the graph rebuild driver (no stated page-writer root refuses)",
)


@dataclass(frozen=True)
class Item:
    """One reported item of `km models check`. ``counted`` items raise the rc; every other item is printed."""

    line: int
    endpoint: str | None
    kind: str
    text: str
    counted: bool
    reason: str
    #: What the item compares and how it came out, for a reader that words it itself (km.api.endpoints): ``door`` names
    #: the comparison, ``state`` is one of ``covers`` / ``differs`` / ``unstated`` / ``no_pin``, ``pinned`` the value
    #: the model or window was compared with.
    door: str | None = None
    state: str | None = None
    pinned: str | None = None


@dataclass(frozen=True)
class C1Reading:
    """The C1 line's store read: ``read`` (n rows, the first id) or ``unread`` (unreachable, or the 2 s timeout)."""

    outcome: str
    n: int | None = None
    first_id: int | None = None
    why: str | None = None


@dataclass(frozen=True)
class Report:
    phase: str
    engine_reads: str
    record: mm.RecordState
    bindings: Mapping[str, mm.Binding]
    items: tuple[Item, ...]

    @property
    def rc(self) -> int:
        return RC_ATTENTION if any(i.counted for i in self.items) else RC_CLEAN


# ---------------------------------------------------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------------------------------------------------


def resolve_all(
    cfg: Config, endpoints: Iterable[str], *, fresh: bool = False
) -> dict[str, mm.Binding]:
    """Every endpoint's binding, resolved with emit OFF (a report writes no ledger row), the live reads in parallel."""
    names = sorted(set(endpoints))
    if not names:
        return {}
    with ThreadPoolExecutor(max_workers=min(READ_WIDTH, len(names))) as pool:
        got = list(pool.map(lambda e: mm.binding(e, config=cfg, emit=False, fresh=fresh), names))
    return dict(zip(names, got, strict=True))


def c1_binding_sql() -> str:
    """The C1 read with the action rendered as a LITERAL (never a bound parameter)."""
    action = C1_BINDING_AUDIT_ACTION
    if not all(ch.isalnum() or ch in "._" for ch in action):
        raise ValueError("the C1 action literal must be [A-Za-z0-9._]")
    return f"SELECT count(*) AS n, min(id) AS first_id FROM km.audit_log WHERE action = '{action}'"


def _read_c1(cfg: Config) -> C1Reading:
    """ONE read of km.audit_log by the design's action literal, READ ONLY, statement_timeout 2 s. A TEST SEAM.
    Never raises: an unreachable store or a timeout reads ``unread`` (printed as a HOLD, never as silence)."""
    try:
        from sqlalchemy import text

        from km.common.db import make_engine

        eng = make_engine(cfg)
        try:
            with eng.connect() as conn, conn.begin():
                conn.execute(text("SET TRANSACTION READ ONLY"))
                conn.execute(text(f"SET LOCAL statement_timeout = {int(C1_READ_TIMEOUT_MS)}"))
                row = conn.execute(text(c1_binding_sql())).one()
        finally:
            eng.dispose()
        return C1Reading(
            "read", n=int(row.n), first_id=int(row.first_id) if row.first_id is not None else None
        )
    except Exception as exc:  # noqa: BLE001 — a failed read is a HOLD line, never a crash
        orig = getattr(exc, "orig", None)
        state = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        return C1Reading(
            "unread", why=f"{type(exc).__name__}:{state}" if state else type(exc).__name__
        )


def c1_line(reading: C1Reading) -> str:
    """The four forms of the C1 hold line (M-6; [r1 n2]). Printed in every case, counted in none."""
    if reading.outcome != "read" or reading.n is None:
        return "C1 HOLD stands: binding not read"
    if reading.n == 0:
        return "C1 HOLD: certified_root must not be edited — the legacy binding is not installed (OI-1161)"
    if reading.n == 1:
        return f"C1: legacy binding recorded (audit {reading.first_id})"
    return f"C1: {reading.n} binding records — root-less approvals count for no model"


# ---------------------------------------------------------------------------------------------------------------------
# The check report (pure over its inputs)
# ---------------------------------------------------------------------------------------------------------------------


def _toml(cfg: Config) -> Mapping[str, Any]:
    return cfg.toml if isinstance(cfg.toml, Mapping) else {}


def _table(toml: Mapping[str, Any], *keys: str) -> Mapping[str, Any]:
    cur: Any = toml
    for k in keys:
        cur = cur.get(k) if isinstance(cur, Mapping) else None
    return cur if isinstance(cur, Mapping) else {}


def _capabilities(toml: Mapping[str, Any]) -> dict[str, str]:
    engines = _table(toml, "dispatch", "engines")
    return {
        str(n): str(spec.get("capability"))
        for n, spec in engines.items()
        if isinstance(spec, Mapping)
    }


def generation_endpoint(toml: Mapping[str, Any], phase: str) -> str:
    """The endpoint the prompt roles run on in ``phase`` — km.common.config.generate_model's rule for a GIVEN phase
    (that function reads the live phase): km-generate in retrieval, [extraction].endpoint in ingestion."""
    if phase == "retrieval":
        return "km-generate"
    ep = _table(toml, "extraction").get("endpoint")
    return ep if isinstance(ep, str) and ep else "km-extract-1"


def _extraction_endpoints(toml: Mapping[str, Any]) -> list[str]:
    eps = _table(toml, "extraction").get("endpoints")
    if isinstance(eps, list) and eps:
        return [str(e) for e in eps]
    return [generation_endpoint(toml, "ingestion")]


def _model_text(b: mm.Binding) -> str:
    return b.model if b.model is not None else "-"


def _line1(
    report_phase: str,
    phases: Mapping[str, tuple[str, ...]],
    record: mm.RecordState,
    bindings,
    reads,
):
    items: list[Item] = []
    in_phase = set(phases.get(report_phase, ()))
    if record.state == mm.RECORD_MALFORMED:
        items.append(
            Item(
                1,
                None,
                "record",
                f"record MALFORMED — read as missing: {record.fault}",
                False,
                "its effect is counted per endpoint (observed / unbound)",
            )
        )
    elif record.state == mm.RECORD_ABSENT:
        items.append(
            Item(
                1,
                None,
                "record",
                f"no record at {record.path} (state each endpoint: km models state)",
                False,
                "a normal state before the first statement; each endpoint is counted by its status",
            )
        )
    for e in sorted(bindings):
        b = bindings[e]
        other = [p for p, eps in phases.items() if e in eps and p != report_phase]
        phase_txt = report_phase if e in in_phase else (",".join(other) or "no phase")
        text = f"{e} [{phase_txt}]: {b.status} model={_model_text(b)}"
        if b.stated_model is not None and b.stated_model != b.model:
            text += f" recorded={b.stated_model}"
        if b.roots_read and b.status == mm.AMBIGUOUS:
            text += f" roots_read={list(b.roots_read)}"
        if b.reason:
            text += f" ({b.reason})"
        if b.status == mm.STATED:
            counted, why = False, "stated: the owner's statement (R-147-264)"
        elif b.status == mm.RECORDED and e in in_phase:
            # OI-1320 / R-147-285 Q2: once the fix lands only STATED entries count as clean; an engine-read entry is
            # not a statement (REVIEW-FABLE-r1 m1)
            counted, why = (
                True,
                f"recorded (engine-read, not a statement) on an endpoint of the {report_phase} phase: "
                "restate it with `km models state` (R-147-285 Q2)",
            )
        elif b.status not in ATTENTION_STATUSES and b.status != mm.RECORDED:
            counted, why = False, "clean"
        elif e not in in_phase:
            counted, why = (
                False,
                f"an endpoint of another phase ({phase_txt}): printed, not counted (PLANE.18)",
            )
        else:
            counted, why = True, f"{b.status} on an endpoint of the {report_phase} phase"
        items.append(Item(1, e, "status", text, counted, why))
    if record.record is not None:
        known = set(bindings)
        for e in sorted(set(record.record.entries) - known):
            items.append(
                Item(
                    1,
                    None,
                    "outside-set",
                    f"entry for {e!r}: not an endpoint of either phase — ignored by the reader",
                    False,
                    "report-only",
                )
            )
    if reads == mm.ENGINE_READS_FORBIDDEN:
        items.append(
            Item(
                1,
                None,
                "setting",
                "[models].engine_reads = forbidden: no live check is made; only a stated entry "
                "counts (an engine-read entry is recorded, R-147-285 Q2)",
                False,
                "report-only",
            )
        )
    return items


def _line2(cfg: Config, report_phase: str, phases, bindings) -> list[Item]:
    from km.common import prompts, reasoning, rerank_profiles

    toml = _toml(cfg)
    items: list[Item] = []
    in_phase = set(phases.get(report_phase, ()))
    quiet: list[str] = []
    for phase in sorted(phases):
        gen = generation_endpoint(toml, phase)
        if gen not in bindings:
            continue
        b = bindings[gen]
        for role in sorted(prompts.ROLE_DIRS):
            try:
                default_id, by_model = prompts.role_config(cfg, role)
            except Exception as exc:  # noqa: BLE001 — a mis-configured role is km-api's boot refusal; printed here
                items.append(
                    Item(
                        2,
                        gen,
                        "k-tuned",
                        f"{gen} role {role}: [prompts.{role}] unreadable ({type(exc).__name__})",
                        False,
                        "km-api refuses at boot (validate_prompts_config)",
                    )
                )
                continue
            if not by_model:
                if phase == report_phase:
                    quiet.append(role)
                continue
            if b.model is not None and b.model in by_model:
                items.append(
                    Item(
                        2,
                        gen,
                        "k-tuned",
                        f"{gen} role {role}: row for {b.model} -> {by_model[b.model]}",
                        False,
                        "a row for the mapped model",
                        "prompts",
                        "covers",
                        role,
                    )
                )
                continue
            counted = gen in in_phase and phase == report_phase
            items.append(
                Item(
                    2,
                    gen,
                    "k-tuned",
                    f"{gen} role {role}: DEFAULT {default_id} in force (no row for "
                    f"{_model_text(b)}; rows exist for {len(by_model)} model(s))",
                    counted,
                    "K-TUNED default in force on an endpoint of the phase"
                    if counted
                    else "another phase",
                    "prompts",
                    "unstated" if b.model is None else "differs",
                    role,
                )
            )
    if quiet:
        items.append(
            Item(
                2,
                generation_endpoint(toml, report_phase),
                "k-tuned",
                f"one prompt for every model, basis not recorded: {', '.join(sorted(quiet))}",
                False,
                "a role with no row for any model is listed, not counted (design 2.2)",
            )
        )
    try:
        table = reasoning.load_reasoning_table(toml)
        caps = _capabilities(toml)
        for e in sorted(bindings):
            if caps.get(e) in ("generate", "extract", "adjudicate"):
                items.append(
                    Item(
                        2,
                        e,
                        "k-tuned",
                        f"{e}: one reasoning profile for every model "
                        f"({table.profile_for(e).name}), basis not recorded",
                        False,
                        "the endpoint's profile until the catalogue (design 2.2, M4)",
                    )
                )
    except Exception as exc:  # noqa: BLE001 — a malformed [llm.reasoning] is the client's build refusal
        items.append(
            Item(
                2,
                None,
                "k-tuned",
                f"[llm.reasoning] unreadable ({type(exc).__name__})",
                False,
                "report-only",
            )
        )
    caps = _capabilities(toml)
    by_model_table = _table(toml, "retrieval", "rerank_by_model")
    for e in sorted(bindings):
        if caps.get(e) != "rerank":
            continue
        b = bindings[e]
        if b.model is None:
            items.append(
                Item(
                    2,
                    e,
                    "k-format",
                    f"{e}: the reranker's format knowledge cannot be checked (status {b.status})",
                    False,
                    "see line 1",
                    "rerank",
                    "unstated",
                )
            )
            continue
        missing = []
        if rerank_profiles.profile_for(b.model) is None:
            missing.append(
                "no rerank profile (template, tokenizer, special tokens) — the reranker refuses "
                "(model_unprofiled)"
            )
        if b.model not in by_model_table:
            missing.append(
                "no [retrieval.rerank_by_model] row (tau, query_mode) — the reranker refuses"
            )
        if missing:
            counted = e in in_phase
            for m in missing:
                items.append(
                    Item(
                        2,
                        e,
                        "k-format",
                        f"{e} ({b.model}): {m}",
                        counted,
                        "a K-FORMAT part missing on an endpoint of the phase"
                        if counted
                        else "another phase",
                        "rerank",
                        "differs",
                    )
                )
        else:
            items.append(
                Item(
                    2,
                    e,
                    "k-format",
                    f"{e} ({b.model}): rerank profile and row present",
                    False,
                    "present",
                    "rerank",
                    "covers",
                )
            )
    return items


def _pin_root(alias: str) -> str | None:
    from km.common import embed_pin
    from km.common.llm import _sentinel_reference_path

    ident = embed_pin.pin_identity(embed_pin.load_pin_doc(_sentinel_reference_path(alias)))
    root = (ident or {}).get("root")
    return str(root) if root else None


def _fact_match_root() -> str | None:
    import tomllib

    import km

    p = Path(km.__file__).parent / "claims" / "data" / "fact_match" / "policy.toml"
    try:
        doc = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    root = (doc.get("embedder") or {}).get("root")
    return str(root) if root else None


def _cert_item(
    e: str,
    b: mm.Binding,
    door: str,
    what: str,
    pinned: str | None,
    consequence: str,
    in_phase: set[str],
) -> Item:
    if pinned is None:
        return Item(
            3,
            e,
            "certificate",
            f"{e}: {what} not stated (the door's own default applies)",
            False,
            "report-only",
            door,
            "no_pin",
        )
    if b.model is None:
        return Item(
            3,
            e,
            "certificate",
            f"{e}: {what} not compared (no model named; status {b.status})",
            False,
            "see line 1",
            door,
            "unstated",
            pinned,
        )
    if b.model == pinned:
        return Item(
            3,
            e,
            "certificate",
            f"{e}: {what} covers the mapped model",
            False,
            "covers",
            door,
            "covers",
            pinned,
        )
    counted = e in in_phase
    return Item(
        3,
        e,
        "certificate",
        f"{e}: {what} does NOT cover the mapped model {b.model} — {consequence}",
        counted,
        "a certificate or pin that does not cover the mapped model" if counted else "another phase",
        door,
        "differs",
        pinned,
    )


def _line3(cfg: Config, report_phase: str, phases, bindings, c1: C1Reading) -> list[Item]:
    toml = _toml(cfg)
    in_phase = set(phases.get(report_phase, ()))
    items: list[Item] = []
    adj = _table(toml, "adjudication")
    certified = adj.get("certified_root") if isinstance(adj.get("certified_root"), str) else None
    adj_eps = [
        str(adj.get("retrieval_endpoint") or "km-adjudication"),
        *_extraction_endpoints(toml),
    ]
    for e in sorted(set(adj_eps)):
        if e in bindings:
            items.append(
                _cert_item(
                    e,
                    bindings[e],
                    "adjudication",
                    "[adjudication].certified_root",
                    certified,
                    "machine adjudication campaigns refuse (INV.03b)",
                    in_phase,
                )
            )
    ocr = _table(toml, "ocr")
    dots = ocr.get("hybrid_dots_model")
    dots_root = (
        ocr.get("hybrid_dots_certified_root")
        if isinstance(ocr.get("hybrid_dots_certified_root"), str)
        else None
    )
    if isinstance(dots, str) and dots in bindings:
        items.append(
            _cert_item(
                dots,
                bindings[dots],
                "ocr_dots",
                "[ocr].hybrid_dots_certified_root",
                dots_root,
                "the hybrid OCR path falls back to km-ocr",
                in_phase,
            )
        )
    pin = _table(toml, "decide", "pin")
    decide_root = pin.get("root") if isinstance(pin.get("root"), str) else None
    if "km-decide" in bindings:
        items.append(
            _cert_item(
                "km-decide",
                bindings["km-decide"],
                "decide",
                "[decide.pin].root",
                decide_root,
                "the decision model refuses (DecideIdentityError)",
                in_phase,
            )
        )
    caps = _capabilities(toml)
    for e in sorted(bindings):
        if caps.get(e) not in ("embed_text", "embed_visual"):
            continue
        try:
            root = _pin_root(e)
        except Exception:  # noqa: BLE001 — an unreadable pin file is printed, never a crash
            root = None
        if root is None:
            items.append(
                Item(3, e, "certificate", f"{e}: no embed sentinel pin read", False, "report-only")
            )
        else:
            items.append(
                _cert_item(
                    e,
                    bindings[e],
                    "embed_pin",
                    "the embed sentinel pin",
                    root,
                    "the embed canary classifies a serve change",
                    in_phase,
                )
            )
    fm_root = _fact_match_root()
    fm_ep = f"km-embed-text-{report_phase}"
    if fm_ep in bindings:
        items.append(
            _cert_item(
                fm_ep,
                bindings[fm_ep],
                "fact_match",
                "fact-match's policy [embedder].root",
                fm_root,
                "fact-match's embedder refuses",
                in_phase,
            )
        )
    items.append(
        Item(
            3,
            None,
            "c1",
            c1_line(c1),
            False,
            "the C1 hold line is printed, never counted (D-1292 (1))",
        )
    )
    return items


def _line4(cfg: Config, bindings) -> list[Item]:
    toml = _toml(cfg)
    items: list[Item] = []
    keys = [
        ("composer", "context_window_tokens", ["km-generate"]),
        ("extraction", "context_window_tokens", _extraction_endpoints(toml)),
        ("synth", "overview_context_window_tokens", ["km-generate"]),
    ]
    for table, key, eps in keys:
        value = _table(toml, table).get(key)
        for e in eps:
            if e not in bindings:
                continue
            served = bindings[e].max_model_len
            note = (
                " (km.toml value; the km.config overlay is not read here)"
                if table == "synth"
                else ""
            )
            if not isinstance(value, int) or served is None:
                state = "unstated" if served is None else "no_pin"
                text = f"{e}: [{table}].{key} = {value!r}, served window {served!r} — not compared{note}"
            elif value == served:
                state = "covers"
                text = f"{e}: [{table}].{key} = {value} equals the served window{note}"
            else:
                state = "differs"
                text = (
                    f"{e}: [{table}].{key} = {value} DIFFERS from the served window {served}{note}"
                )
            items.append(
                Item(
                    4,
                    e,
                    "window",
                    text,
                    False,
                    "report-only (design 2.9: lines 4-7)",
                    "window",
                    state,
                    f"[{table}].{key} = {value}",
                )
            )
    return items


def _line5(cfg: Config, bindings) -> list[Item]:
    from km.common import rerank_profiles

    toml = _toml(cfg)
    items: list[Item] = []
    chunk = _table(toml, "chunk")
    rr = bindings.get("km-rerank")
    prof = rerank_profiles.profile_for(rr.model) if rr is not None and rr.model else None
    items.append(
        Item(
            5,
            "km-rerank" if rr is not None else None,
            "consistency",
            f"[chunk].cap_tokenizer = {chunk.get('cap_tokenizer')!r}; the mapped reranker's profile "
            f"tokenizer = {prof.tokenizer if prof else 'unknown'!r}",
            False,
            "report-only",
        )
    )
    emb = _table(toml, "embeddings")
    items.append(
        Item(
            5,
            None,
            "consistency",
            f"[embeddings] text_dim = {emb.get('text_dim')!r}, visual_dim = "
            f"{emb.get('visual_dim')!r}: no dimension knowledge rows before the catalogue (L9)",
            False,
            "report-only",
        )
    )
    return items


def _line7(bindings, items: list[Item]) -> list[Item]:
    touched = {i.endpoint for i in items if i.line in (2, 3) and i.endpoint is not None}
    bare = sorted(e for e in bindings if e not in touched)
    if not bare:
        return []
    return [
        Item(
            7,
            e,
            "no-knowledge",
            f"{e}: no model-specific knowledge recorded and no knowledge kind",
            False,
            "listed, not counted (design 2.9 line 7)",
        )
        for e in bare
    ]


def _dispatch_fault_items(cfg: Config) -> list[Item]:
    """RV-L1 m7: the trace of the endpoint set's fallback — a phase whose dispatch configuration does not load reads
    every [dispatch.engines] name (so line 1 lists MORE endpoints, never fewer). Pure: load_dispatch makes no read."""
    from km.common.config import SYSTEM_PHASES
    from km.dispatch.config import load_dispatch

    items: list[Item] = []
    for phase in SYSTEM_PHASES:
        try:
            load_dispatch(cfg, phase=phase, arrangement=None)
        except Exception as exc:  # noqa: BLE001 — reported, never raised
            items.append(
                Item(
                    1,
                    None,
                    "setting",
                    f"the dispatch configuration of phase {phase} does not load ({type(exc).__name__}): the endpoint "
                    "set falls back to every [dispatch.engines] name",
                    False,
                    "report-only (km-dispatch refuses that configuration itself)",
                )
            )
    return items


def build_report(
    cfg: Config,
    phase: str,
    *,
    record: mm.RecordState,
    bindings: Mapping[str, mm.Binding],
    c1: C1Reading,
) -> Report:
    """The seven lines over their inputs (no read of its own but the pin files and km.toml)."""
    phases = mm.endpoint_phases(cfg)
    reads = mm.engine_reads_setting(_toml(cfg))
    items: list[Item] = []
    items += _line1(phase, phases, record, bindings, reads)
    items += _dispatch_fault_items(cfg)
    items += _line2(cfg, phase, phases, bindings)
    items += _line3(cfg, phase, phases, bindings, c1)
    items += _line4(cfg, bindings)
    items += _line5(cfg, bindings)
    items.append(
        Item(
            6,
            None,
            "quality",
            "quality rows measured on another model: not available before the stamp lane (L5)",
            False,
            "report-only",
        )
    )
    items += _line7(bindings, items)
    return Report(
        phase=phase, engine_reads=reads, record=record, bindings=dict(bindings), items=tuple(items)
    )


def report_json(r: Report) -> dict[str, Any]:
    return {
        "schema": CHECK_SCHEMA,
        "phase": r.phase,
        "rc": r.rc,
        "engine_reads": r.engine_reads,
        "record": {
            "path": r.record.path,
            "state": r.record.state,
            "fault": r.record.fault,
            "updated_at": r.record.record.updated_at if r.record.record else None,
        },
        "bindings": {e: asdict(b) for e, b in sorted(r.bindings.items())},
        "items": [asdict(i) for i in r.items],
        "counted": [[i.line, i.endpoint, i.kind] for i in r.items if i.counted],
    }


def print_report(r: Report) -> None:
    click.echo(
        f"km models check — phase {r.phase} (lines 1-3 of the phase's endpoints counted; 4-7 report-only)"
    )
    for n in range(1, 8):
        rows = [i for i in r.items if i.line == n]
        if not rows:
            continue
        click.echo(f"line {n}:")
        for i in rows:
            click.echo(f"  [{'!' if i.counted else ' '}] {i.text}")
    click.echo(f"rc {r.rc} ({'attention' if r.rc else 'clean'})")


#: What `show` puts in the C1 slot: `show` makes no store read (the C1 line is `check`'s).
C1_NOT_READ_BY_SHOW = C1Reading("unread", why="show makes no store read")


def check_report(
    cfg: Config, phase: str | None = None, *, fresh: bool = False, read_c1: bool = True
) -> Report:
    """Resolve every endpoint (emit off), read the record (emit off) and — for ``check`` (``read_c1``) — the C1 row,
    then build the report."""
    from km.common.config import system_phase

    ph = phase or system_phase(cfg)
    state = mm.load_record(toml=_toml(cfg), emit=False)
    bindings = resolve_all(cfg, mm.endpoint_set(cfg), fresh=fresh)
    c1 = _read_c1(cfg) if read_c1 else C1_NOT_READ_BY_SHOW
    return build_report(cfg, ph, record=state, bindings=bindings, c1=c1)


# ---------------------------------------------------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------------------------------------------------


def _age(at: str | None) -> str:
    if not at:
        return "-"
    try:
        then = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return "-"
    if then.tzinfo is None:
        return "-"
    secs = int((datetime.now(UTC) - then).total_seconds())
    if secs < 120:
        return f"{secs}s"
    if secs < 7200:
        return f"{secs // 60}m"
    if secs < 172800:
        return f"{secs // 3600}h"
    return f"{secs // 86400}d"


def knowledge_state(r: Report, endpoint: str) -> str:
    """refusing / defaults in force / not checked / present / none recorded — from the report's line 2-3 items for
    ``endpoint`` (not checked: no model could be named, so the knowledge rows were not compared)."""
    mine = [
        i
        for i in r.items
        if i.endpoint == endpoint
        and i.line in (2, 3)
        and "not stated" not in i.text  # a door with no statement holds no knowledge of this model
        and "no embed sentinel pin read" not in i.text
    ]
    if any(
        i.kind in ("k-format", "certificate") and ("NOT cover" in i.text or "refuses" in i.text)
        for i in mine
    ):
        return "refusing"
    if any(i.kind == "k-tuned" and "DEFAULT" in i.text for i in mine):
        return "defaults in force"
    if any("not compared" in i.text or "cannot be checked" in i.text for i in mine):
        return "not checked"
    if mine:
        return "present"
    return "none recorded"


def show_json(r: Report) -> dict[str, Any]:
    rec = r.record
    out: dict[str, Any] = {
        "schema": SHOW_SCHEMA,
        "record": {
            "path": rec.path,
            "state": rec.state,
            "fault": rec.fault,
            "updated_at": rec.record.updated_at if rec.record else None,
        },
        "engine_reads": r.engine_reads,
        "endpoints": {},
        "hand_edit": HAND_EDIT_SENTENCE,
    }
    for e, b in sorted(r.bindings.items()):
        entry = rec.entry(e)
        out["endpoints"][e] = {
            **asdict(b),
            "basis": entry.basis if entry else None,
            "verify": entry.verify if entry else None,
            "entry_at": entry.at if entry else None,
            "source": entry.source if entry else None,
            "prefix_caching": entry.prefix_caching if entry else None,
            "reasoning_default": entry.reasoning_default if entry else None,
            "knowledge": knowledge_state(r, e),
        }
    if r.engine_reads == mm.ENGINE_READS_FORBIDDEN:
        out["refuses_where_reads_are_forbidden"] = list(FORBIDDEN_REFUSALS)
    return out


def print_show(r: Report) -> None:
    rec = r.record
    head = {
        mm.RECORD_OK: "",
        mm.RECORD_ABSENT: " (no record: state each endpoint with km models state)",
    }.get(rec.state, f" MALFORMED (read as missing): {rec.fault}")
    updated = rec.record.updated_at if rec.record else "-"
    click.echo(f"record: {rec.path}{head} updated_at={updated}")
    click.echo(f"  {HAND_EDIT_SENTENCE}")
    for e, b in sorted(r.bindings.items()):
        entry = rec.entry(e)
        basis = entry.basis if entry else "-"
        note = (
            " (stated, not machine-checked)"
            if b.status == mm.STATED
            else (" (recorded, not machine-checked now)" if b.status == mm.RECORDED else "")
        )
        click.echo(
            f"  {e}: model={_model_text(b)} status={b.status}{note} basis={basis} age={_age(entry.at if entry else b.at)} "
            f"knowledge={knowledge_state(r, e)} window={b.max_model_len if b.max_model_len is not None else '-'}"
            + "".join(
                f" {k}={'on' if v else 'off'}"
                for k, v in (entry.as_json() if entry else {}).items()
                if k in ("prefix_caching", "reasoning_default")
            )
            + (f" ({b.reason})" if b.reason else "")
        )
    if r.engine_reads == mm.ENGINE_READS_FORBIDDEN:
        click.echo(
            "engine reads are FORBIDDEN on this installation; these refuse or fall back here:"
        )
        for x in FORBIDDEN_REFUSALS:
            click.echo(f"  - {x}")


# ---------------------------------------------------------------------------------------------------------------------
# The `km status` block (DEP.15: no engine read, no store read of its own)
# ---------------------------------------------------------------------------------------------------------------------


def status_block_lines(
    snapshot: Mapping[str, Any] | None, *, toml: Mapping[str, Any] | None = None
) -> list[str]:
    """`km status`'s model-map block: the RECORD as parsed (path, updated_at; per endpoint model, basis, at) and the
    model.* rows of the newest PERSISTED health snapshot `km status` already loaded (``snapshot``). No engine read, no
    store read, no ledger row (a malformed record's fault is printed). Never raises."""
    lines = ["Model map (the serve record; `km models check` reads it live):"]
    try:
        if toml is None:
            toml = load_config().toml
        state = mm.load_record(toml=toml, emit=False)
    except Exception as exc:  # noqa: BLE001 — status never crashes
        return [*lines, f"  [!] record unreadable ({type(exc).__name__})"]
    if state.state == mm.RECORD_ABSENT:
        lines.append(f"  [!] no record (state each endpoint: km models state) — {state.path}")
    elif state.state == mm.RECORD_MALFORMED:
        lines.append(f"  [!] record MALFORMED (read as missing): {state.fault}")
    else:
        rec = state.record
        assert rec is not None
        lines.append(
            f"  record {state.path} updated_at={rec.updated_at or '-'} ({len(rec.entries)} entries)"
        )
        for e, entry in sorted(rec.entries.items()):
            lines.append(f"    {e}: {entry.model} basis={entry.basis} at={entry.at}")
    checks = ((snapshot or {}).get("payload") or {}).get("checks") if snapshot else None
    rows = [
        c
        for c in (checks or [])
        if isinstance(c, Mapping) and str(c.get("check_id", "")).startswith("model.")
    ]
    if not rows:
        lines.append("  no model.* health rows recorded")
    for c in rows:
        lines.append(
            f"  health {c.get('check_id')}: {c.get('status')} {c.get('detail') or ''}".rstrip()
        )
    return lines


# ---------------------------------------------------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------------------------------------------------


def _phase_choice() -> click.Choice:
    from km.common.config import SYSTEM_PHASES

    return click.Choice(list(SYSTEM_PHASES))


@click.group("models")
def models() -> None:
    """The endpoint -> model map: the host record (/srv/km/serve/model-map.json) and its live check (R-146-14/16)."""


@models.command("show")
@click.option(
    "--json", "as_json", is_flag=True, help="Print the record and every endpoint's status as JSON."
)
def show_cmd(as_json: bool) -> None:
    """The record and each endpoint's model, status, basis, age, knowledge-row state and window (no ledger row)."""
    cfg = load_config()
    r = check_report(cfg, read_c1=False)
    if as_json:
        click.echo(json.dumps(show_json(r), indent=1, sort_keys=True, default=str))
        return
    print_show(r)


@models.command("check")
@click.option(
    "--phase",
    type=_phase_choice(),
    default=None,
    help="The phase whose endpoints are counted (default: the live [system].phase).",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Print the report as JSON (every item says whether it counted).",
)
def check_cmd(phase: str | None, as_json: bool) -> None:
    """What this serve touches: seven lines; rc 0 clean, 3 attention (lines 1-3 of the phase's endpoints)."""
    cfg = load_config()
    r = check_report(cfg, phase)
    if as_json:
        click.echo(json.dumps(report_json(r), indent=1, sort_keys=True, default=str))
    else:
        print_report(r)
    raise SystemExit(r.rc)


def _actor() -> str:
    return f"cli:{os.environ.get('USER', 'admin')}"


def _on_off(value: str | None) -> bool | None:
    return None if value is None else value == "on"


@models.command("sync")
@click.option(
    "--alias", "aliases", multiple=True, help="Limit the act to these endpoints (repeatable)."
)
def sync_cmd(aliases: tuple[str, ...]) -> None:
    """DIAGNOSTIC (host reads allowed only): each engine's reported model beside the statement; writes nothing."""
    cfg = load_config()
    toml = _toml(cfg)
    path = mm.record_path(toml)
    known = mm.endpoint_set(cfg)
    unknown = sorted(set(aliases) - set(known))
    if unknown:
        raise click.ClickException(
            f"REFUSED: {unknown} is not an endpoint of either phase ({list(known)})"
        )
    if mm.engine_reads_setting(toml) == mm.ENGINE_READS_FORBIDDEN:
        raise click.ClickException(
            "REFUSED: [models].engine_reads = forbidden — nothing can be read here; state each entry with "
            "`km models state --alias E --model M --source ...`"
        )
    state = mm.load_record(path, emit=True)
    if state.state == mm.RECORD_MALFORMED:
        raise click.ClickException(
            f"REFUSED: the record is malformed ({state.fault}); move it aside — nothing written"
        )
    targets = sorted(aliases) if aliases else list(known)
    # OI-1320 (R-147-264; REVIEW-STATED-MODEL-WORDING-r0 M2): sync is a READ-ONLY DIAGNOSTIC. It compares each engine's
    # reported model with the owner's statement and WRITES NOTHING: the model is written only by `km models state`.
    differ = 0
    for e in targets:
        entry = state.entry(e)
        if not mm.host_reads_allowed(cfg, e):
            click.echo(
                f"{e}: no host check permitted ([models.host_checks] names it not; R-147-285)"
            )
            continue
        read = mm.live_read(
            e, config=cfg, served_name=entry.served_name if entry else None, fresh=True
        )
        stated_model = mm.stated(e, config=cfg).model
        if read.outcome == mm.READ_AMBIGUOUS:
            click.echo(f"{e}: AMBIGUOUS — roots read {list(read.roots)} ({read.reason})")
            continue
        if read.outcome != mm.READ_OK or read.model is None:
            click.echo(f"{e}: unread ({read.reason})")
            continue
        if stated_model is None:
            click.echo(
                f"{e}: engine reports {read.model}; NOTHING STATED (state it: km models state --alias {e} ...)"
            )
            differ += 1
        elif read.model != stated_model:
            click.echo(
                f"{e}: engine reports {read.model}, the owner states {stated_model} — DIFFERS (report only)"
            )
            differ += 1
        else:
            click.echo(f"{e}: engine reports the stated {stated_model}")
    click.echo(
        f"diagnostic only: the record is unchanged ({differ} endpoint(s) differ or are unstated); "
        "the model is written only by `km models state` (R-147-264)"
    )
    click.echo("")
    print_report(check_report(cfg))


@models.command("state")
@click.option(
    "--alias", "aliases", multiple=True, required=True, help="The endpoint(s) the statement is for."
)
@click.option(
    "--model", "model", required=True, help="The model id the owner states for the endpoint."
)
@click.option(
    "--served-name",
    default=None,
    help="The engine-side served name (km-decide's identity read needs it).",
)
@click.option("--max-model-len", type=int, default=None, help="The served window, when stated.")
@click.option(
    "--prefix-caching",
    type=click.Choice(["on", "off"]),
    default=None,
    help="Whether the serve reuses a shared prompt beginning, when stated (kept on record only).",
)
@click.option(
    "--reasoning-default",
    type=click.Choice(["on", "off"]),
    default=None,
    help="Whether the serve reasons unless told not to, when stated (kept on record only).",
)
@click.option("--source", required=True, help="The owner's words or the ruling id, AS GIVEN.")
def state_cmd(
    aliases: tuple[str, ...],
    model: str,
    served_name: str | None,
    max_model_len: int | None,
    prefix_caching: str | None,
    reasoning_default: str | None,
    source: str,
) -> None:
    """State an endpoint's model (the owner's statement, R-147-264): the record's ONLY model writer; never refused by a read."""
    cfg = load_config()

    def host_diagnostic(e: str, name: str | None) -> None:
        # OI-1320 (R-147-264: the model is the owner's statement): an engine read made because host reads are
        # ALLOWED is a diagnostic only — a different reported model is printed, never a refusal of the statement.
        if not mm.host_reads_allowed(cfg, e):
            return
        read = mm.live_read(e, config=cfg, served_name=name, fresh=True)
        if read.outcome == mm.READ_OK and read.model is not None and read.model != model.strip():
            click.echo(
                f"NOTE {e}: the engine reports {read.model}, not the stated {model} (diagnostic only: the "
                "statement is written; `km models check` shows the mismatch)"
            )
        elif read.outcome != mm.READ_OK:
            click.echo(
                f"{e}: live read {read.outcome} ({read.reason}) — the statement is accepted and checked at "
                "the next successful read"
            )

    try:
        done = statements.state_model(
            cfg,
            aliases,
            model=model,
            served_name=served_name,
            max_model_len=max_model_len,
            prefix_caching=_on_off(prefix_caching),
            reasoning_default=_on_off(reasoning_default),
            source=source,
            actor=_actor(),
            before_write=host_diagnostic,
        )
    except mm.ModelMapError as exc:
        if exc.reason in statements.REFUSALS:
            raise click.ClickException(f"REFUSED: {exc}") from exc
        raise click.ClickException(f"NOT WRITTEN ({exc.reason}): {exc}") from exc
    res = done.result
    for e in sorted(res.new):
        old = res.old.get(e)
        click.echo(f"{e}: {(old or {}).get('model') or '-'} -> {res.new[e]['model']} (stated)")
    for e, keys in sorted(done.dropped.items()):
        click.echo(f"NOTE {e}: no longer stated (left out of this statement): {', '.join(keys)}")
    click.echo(
        f"written {res.path} (archived {res.archived or 'none'}); audit_id={res.audit_id} db={res.database}"
    )
    if done.restate_caps:
        # OI-1320: the cap record's identity is taken from the statement; a new statement makes it stale until restated.
        click.echo(
            "restate caps: the cap record was stated for another model on "
            + ", ".join(done.restate_caps)
            + " — `km serve-arrangement set` (its identity is taken from this statement)"
        )
