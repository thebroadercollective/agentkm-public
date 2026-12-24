"""The admin page for what each endpoint serves (OI-1346; owner R-147-283 D5, R-147-264, R-147-285).

The administrator STATES which model is behind every endpoint and how it is served; nothing is discovered. This module
shows those statements and takes new ones. It holds no rule of its own about a statement: it calls the functions behind
``km models state`` and ``km serve-arrangement set`` (:mod:`km.dispatch.statements`) and the report behind
``km models check`` (:func:`km.cli.models.build_report`), and puts the outcome in plain words.

Routes, all ``[admin]``:

* ``GET  /admin/endpoints`` — every endpoint of both phases: the stated model and settings, who stated them and when,
  what is not stated and what that stops, the parallel requests in use now, and the host-check permission (read-only).
* ``GET  /admin/endpoints/{endpoint}/history`` — the newest audit rows of its statements.
* ``POST /admin/endpoints/{endpoint}/model`` — state the model (one ``serve.model_map`` audit row).
* ``POST /admin/endpoints/{endpoint}/cap`` — state the parallel requests (one ``serve.arrangement`` audit row).

WHAT A CHANGE OF MODEL STOPS is asked of the stages' own rules, never decided here: a merge cell merges only on the model
its lit gate names (:func:`km.graph.link.cells.refusal`), a conflict cell judges only on its own
(:func:`km.graph.conflicts.plane.read_gates`). One bounded read of those gate rows; when it fails the page says so.

NO ENGINE HOST IS READ, whatever ``[models].engine_reads`` says (R-147-263): the bindings come from
:func:`km.common.modelmap.stated`. The one other process asked is this system's own dispatcher (``/status``), for the
number of parallel requests it applies; an unanswered read is shown as not read.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text

from km.api.auth import UserCtx
from km.api.deps import corpus_engine, require_admin
from km.cli.models import C1_NOT_READ_BY_SHOW, Item, build_report, generation_endpoint
from km.common import modelmap as mm
from km.common.config import Config, load_config, system_phase
from km.dispatch import arrangement as darr
from km.dispatch import statements
from km.graph.conflicts import plane as conflict_plane
from km.graph.link import cells as link_cells
from km.graph.link import decide as link_decide

log = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/endpoints", tags=["endpoints"])

#: How long a statement made from the page waits for another writer of the records.
LOCK_WAIT_S: Final = 5.0
HISTORY_ROWS: Final = 20
HISTORY_TIMEOUT_MS: Final = 5000
GATES_TIMEOUT_MS: Final = 2000

_PURPOSE: Final[Mapping[str, str]] = {
    "extract": "Reads documents: finds facts, names and links",
    "ocr": "Reads scanned pages",
    "ocr_dots": "Reads scanned pages with tables and columns",
    "embed_text": "Turns text into search vectors",
    "embed_visual": "Turns page pictures into search vectors",
    "generate": "Writes answers and pages",
    "rerank": "Puts search results in order of relevance",
    "verify": "Gives a second opinion on an answer",
    "decide": "Makes quick yes / no judgements",
    "adjudicate": "Decides whether two names mean the same thing",
}
#: The merge cells and the conflict cells (km.graph.contract.vocab) as a reader knows them.
_CELL_WORDS: Final[Mapping[str, str]] = {
    "en": "English",
    "ru": "Russian",
    "latn_cyrl": "English with Russian",
    "es": "Spanish",
    "p_latin": "German, French, Italian, Portuguese, Catalan and Basque",
    "zh": "Chinese",
    "fa": "Persian",
    "ar": "Arabic",
    "other": "all other languages",
    "x_latin": "English with other Latin-script languages",
    "x_zh": "English with Chinese",
    "x_fa": "English with Persian",
}
_PHASE_WORDS: Final[Mapping[str, str]] = {
    "ingestion": "loading documents",
    "retrieval": "answering questions",
}


# ---------------------------------------------------------------------------------------------------------------------
# What a statement, or its absence, does — in plain words
# ---------------------------------------------------------------------------------------------------------------------


def _effect(tone: str, words: str) -> dict[str, str]:
    return {"tone": tone, "text": words}


@dataclass(frozen=True)
class Approval:
    """Something the system does by itself in ``cells``, approved for ONE model (``root``)."""

    #: ``merge`` (names) or ``conflicts`` (conflicting facts)
    what: str
    root: str
    cells: tuple[str, ...]

    def as_json(self) -> dict[str, Any]:
        return {
            "what": self.what,
            "model": self.root,
            "languages": [_CELL_WORDS.get(c, c) for c in self.cells],
        }


def _by_root(what: str, roots: Iterable[tuple[str, str]]) -> list[Approval]:
    by: dict[str, list[str]] = {}
    for cell, root in roots:
        by.setdefault(root, []).append(cell)
    return [Approval(what, root, tuple(cells)) for root, cells in sorted(by.items())]


def read_approvals(conn: Connection, toml: Mapping[str, Any]) -> list[Approval]:
    """What goes on now, cell by cell, and the model it is approved for: the lit gates which their stage's own rule
    honours for a decision made on the gate's model. A gate the rule refuses for another reason (its cell is off, the
    stage is off, another scoring) is not here: nothing goes on there for a change of model to stop."""
    # NOTE (re-review N4): every gate lit today is a 'test_switch' one, which holds in dev_mode only, where the
    # [adjudication].certified_root door lets another model through. Before the first 'certificate' gate is lit that door
    # must be asked here too: with dev_mode off a model that is not certified_root decides nothing, whatever its gate says.
    on = link_cells.switches(toml)
    sha = link_decide.configure(toml).scoring_sha
    merging = [
        (cell, gate.engine_root)
        for cell, gate in link_cells.read_gates(conn).items()
        if link_cells.refusal(cell, gate, on, scoring_sha=sha, engine_root=gate.engine_root) is None
    ]
    gates = conflict_plane.read_gates(conn, toml)
    judging = [
        (cell, root)
        for cell in sorted({c for c, _ in gates.lit})
        if (root := gates.engine_root(cell)) is not None
    ]
    return [*_by_root("merge", merging), *_by_root("conflicts", judging)]


def _approvals(toml: Mapping[str, Any]) -> list[Approval] | None:
    """:func:`read_approvals` in one short READ ONLY transaction; None when it could not be read. A TEST SEAM."""
    try:
        with corpus_engine().connect() as conn, conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text(f"SET LOCAL statement_timeout = {GATES_TIMEOUT_MS}"))
            return read_approvals(conn, toml)
    except Exception as exc:  # noqa: BLE001 — the page says it could not be read; it is never read as "nothing"
        log.warning("endpoints: the approvals could not be read (%s)", type(exc).__name__)
        return None


def _listed(words: Iterable[str]) -> str:
    """Language groups in one line; a group that is itself a list keeps its commas apart by semicolons."""
    return "; ".join(words)


def approval_effects(approvals: list[Approval], stated: str | None) -> list[dict[str, str]]:
    """What does not go on because the model stated now is not the approved one. Nothing stated is not said here: the
    step itself then refuses, which :func:`effects` says."""
    out = []
    for a in approvals:
        if stated is None or a.root == stated:
            continue
        where = _listed(_CELL_WORDS.get(c, c) for c in a.cells)
        words = (
            f"Names are still compared, but nothing is merged in: {where}. Merging there was approved for {a.root}."
            if a.what == "merge"
            else f"Conflicting facts are found but not judged in: {where}. Judging there was approved for {a.root}."
        )
        out.append(_effect("blocked", words))
    return out


def _unstated_words(door: str) -> str | None:
    return {
        "adjudication": (
            "The system does not decide whether two names mean the same thing, does not link the graph and does not "
            "decide recorded tensions: these steps refuse to start."
        ),
        "ocr_dots": "This page reader is not used: km-ocr reads every page alone, and each page is marked.",
        "decide": "The decision model is not used: its identity cannot be confirmed.",
        "embed_pin": "The regular check that the search vectors have not drifted cannot be made.",
        "fact_match": "Comparing a new fact with the facts already known refuses to start.",
        "rerank": "The reranker refuses to run, so search results are not put in order by it.",
    }.get(door)


def _differs_words(door: str, pinned: str | None, *, dev_mode: bool) -> str | None:
    if door == "adjudication":
        names = f"The system's own decisions were certified with another model ({pinned}). "
        if dev_mode:
            return names + (
                "Names are compared with this one only because development mode is on, and every answer records it. "
                "The machine does not decide recorded tensions."
            )
        return names + (
            "Deciding on names, linking the graph and deciding recorded tensions refuse to start."
        )
    return {
        "ocr_dots": f"This page reader was certified with another model ({pinned}): km-ocr reads every page alone.",
        "decide": f"The decision model was set up with another model ({pinned}): it refuses to run.",
        "embed_pin": f"The check on the search vectors was made for another model ({pinned}) and will report a change.",
        "fact_match": f"Comparing a new fact with the facts already known needs {pinned}: it refuses to start.",
        "rerank": "The system has no settings for this model: the reranker refuses to run.",
    }.get(door)


def effects(items: list[Item], endpoint: str, *, dev_mode: bool) -> list[dict[str, str]]:
    """What the statement of ``endpoint`` (or its absence) stops, from the same report as ``km models check``. ``tone``:
    ``blocked`` (something refuses or is left out), ``warn`` (it runs, with a caution) or ``info``."""
    mine = [i for i in items if i.endpoint == endpoint and i.door is not None]
    out: list[dict[str, str]] = []
    for i in mine:
        assert i.door is not None
        if i.door in ("prompts", "window"):
            continue
        if i.state == "unstated":
            words = _unstated_words(i.door)
        elif i.state == "differs":
            words = _differs_words(i.door, i.pinned, dev_mode=dev_mode)
        else:
            words = None
        if words is not None:
            soft = i.door == "embed_pin" or (
                i.door == "adjudication" and i.state == "differs" and dev_mode
            )
            row = _effect("warn" if soft else "blocked", words)
            if row not in out:
                out.append(row)
    prompts = [i for i in mine if i.door == "prompts"]
    if any(i.state == "unstated" for i in prompts):
        out.append(
            _effect(
                "blocked",
                "Rebuilding the graph's pages refuses to start, and prompts use their general wording instead of the "
                "one tuned for the model.",
            )
        )
    general = sorted({str(i.pinned) for i in prompts if i.state == "differs"})
    if general:
        out.append(
            _effect(
                "info",
                f"No wording tuned for this model exists for: {', '.join(general)}. The general one is used.",
            )
        )
    for i in mine:
        if i.door == "window" and i.state == "differs":
            row = _effect(
                "warn",
                f"The system plans with another context window (km.toml {i.pinned}). Stating it here does not "
                "change that value.",
            )
            if row not in out:  # both phases' reports carry the line
                out.append(row)
    return out


def model_change_words(items: list[Item], endpoint: str, capability: str | None) -> list[str]:
    """The consequence of stating a model here, shown before the statement is made."""
    out = ["The new statement counts within a minute. Nothing needs a restart."]
    if any(i.endpoint == endpoint and i.door == "adjudication" for i in items):
        out.append("Decisions made after this carry the new model. Earlier ones keep the old one.")
    if capability in ("embed_text", "embed_visual"):
        out.append(
            "This records the name only. If the weights really changed, the stored search vectors no longer match "
            "and must be made again."
        )
    return out


def _cap_rule(capability: str | None) -> str:
    """``stated`` (the statement is the limit) / ``lower_of`` (it can only lower km.toml's) / ``fixed`` (km.toml's)."""
    if capability in darr.SEQ_CAPPED_CAPABILITIES:
        return "stated"
    return "lower_of" if capability in darr.MIN_RULED_CAPABILITIES else "fixed"


def _cap_words(rule: str, fixed: int | None, *, active: bool) -> str:
    if rule == "fixed":
        return f"Fixed at {fixed} in km.toml. A number stated here is not used."
    when = (
        "after the dispatcher reads the record again: run the command shown once it is recorded"
        if active
        else "when the system switches to the work this endpoint is for"
    )
    if rule == "lower_of":
        return f"km.toml allows at most {fixed}. A lower number counts {when}. A higher one is not used."
    return f"The new number counts {when}."


# ---------------------------------------------------------------------------------------------------------------------
# The view
# ---------------------------------------------------------------------------------------------------------------------


def _dispatcher_engines(cfg: Config) -> dict[str, Any] | None:
    """The dispatcher's ``/status`` engines, or None when it did not answer (or none is configured). A TEST SEAM."""
    from km.dispatch.client import control_root
    from km.dispatch.status import fetch_status

    if not cfg.dispatch_url:
        return None
    snap = fetch_status(control_root(cfg.dispatch_url))
    engines = snap.get("engines") if snap is not None else None
    return engines if isinstance(engines, dict) else None


def _reload_command(endpoint: str) -> str:
    return f"km dispatch reload --expect-alias {endpoint}"


def _items(cfg: Config, record: mm.RecordState, bindings: Mapping[str, mm.Binding]) -> list[Item]:
    """The lines of ``km models check`` for BOTH phases: a line about the endpoint of one phase (fact matching's text
    embedder) is in that phase's report only. A line both reports give is there twice; :func:`effects` says it once."""
    return [
        i
        for phase in mm.endpoint_phases(cfg)
        for i in build_report(
            cfg, phase, record=record, bindings=bindings, c1=C1_NOT_READ_BY_SHOW
        ).items
    ]


def _model_json(entry: mm.Entry | None) -> dict[str, Any]:
    stated = entry is not None and entry.basis == mm.BASIS_STATED
    return {
        "model": entry.model if entry is not None and stated else None,
        #: An old entry the system read off an engine: shown, never followed, until it is stated.
        "read_not_stated": entry.model if entry is not None and not stated else None,
        "served_name": entry.served_name if entry else None,
        "max_model_len": entry.max_model_len if entry else None,
        "prefix_caching": entry.prefix_caching if entry else None,
        "reasoning_default": entry.reasoning_default if entry else None,
        "at": entry.at if entry else None,
        "by": entry.written_by if entry else None,
        "source": entry.source if entry else None,
    }


def _cap_json(
    cfg: Config,
    endpoint: str,
    entry: darr.ArrangementEntry | None,
    rule: str,
    fixed: int | None,
    running: Mapping[str, Any] | None,
    *,
    active: bool,
) -> dict[str, Any]:
    verdict = None
    if entry is not None and rule != "fixed":
        verdict, _ = darr.stated_identity_verdict(
            endpoint, entry, darr.stated_cap_identity(endpoint, cfg)
        )
    now = running.get("cap") if running is not None else None
    # what the dispatcher would apply after reading the record again, by its own resolver's rule
    wanted: int | None = fixed
    if entry is not None and rule == "stated":
        wanted = entry.max_num_seqs
    elif entry is not None and rule == "lower_of" and fixed is not None:
        wanted = min(entry.max_num_seqs, fixed)
    return {
        "rule": rule,
        "fixed": fixed,
        "stated": entry.max_num_seqs if entry else None,
        "at": entry.stated_at if entry else None,
        "by": entry.written_by if entry else None,
        "source": entry.source if entry else None,
        "running": now,
        "reload_needed": now is not None and wanted is not None and now != wanted,
        #: The number was stated for another model, or before this one: state it again.
        "restate": verdict in (darr.VERDICT_STALE, darr.VERDICT_RESTATE),
        "consequence": _cap_words(rule, fixed, active=active),
    }


def read_view(cfg: Config) -> dict[str, Any]:
    """The whole page: the records, km.toml, the gate rows and the dispatcher's status; no engine host."""
    toml = cfg.toml
    phase = system_phase(cfg)
    phases = mm.endpoint_phases(cfg)
    names = mm.endpoint_set(cfg)
    record = mm.load_record(toml=toml, emit=False)
    items = _items(cfg, record, {e: mm.stated(e, config=cfg) for e in names})
    approvals = _approvals(toml)
    linking = {i.endpoint for i in items if i.door == "adjudication"}
    judging = {generation_endpoint(toml, p) for p in phases}
    try:
        caps, caps_fault = darr.load_arrangement(darr.arrangement_path(toml)), None
    except darr.ArrangementError as exc:
        caps, caps_fault = None, str(exc)
    engines = statements.cap_capabilities(cfg)
    running = _dispatcher_engines(cfg)
    permits = mm.host_check_permits(toml)
    adjudication = toml.get("adjudication")
    dev_mode = isinstance(adjudication, Mapping) and adjudication.get("dev_mode", False) is True
    rows = []
    for e in names:
        capability, fixed = engines.get(e, (None, None))
        entry = record.entry(e)
        model = _model_json(entry)
        mine = [a for a in approvals or () if e in (linking if a.what == "merge" else judging)]
        said = effects(items, e, dev_mode=dev_mode) + approval_effects(mine, model["model"])
        if approvals is None and e in linking | judging:
            said.append(
                _effect(
                    "warn",
                    "Whether merging names goes on with this model could not be read. Load this page again.",
                )
            )
        # what is stopped first
        said.sort(key=lambda x: ("blocked", "warn", "info").index(x["tone"]))
        rows.append(
            {
                "endpoint": e,
                "purpose": _PURPOSE.get(capability or "", ""),
                "active": e in phases.get(phase, ()),
                "phases": [_PHASE_WORDS.get(p, p) for p in sorted(phases) if e in phases[p]],
                "model": model,
                #: The model's name is the one the gateway's route carries, not the name of weights.
                "external": mm.endpoint_family(cfg, e) == mm.VERIFY_GATEWAY_ROUTE,
                "cap": _cap_json(
                    cfg,
                    e,
                    caps.entry(e) if caps is not None else None,
                    _cap_rule(capability),
                    fixed,
                    (running or {}).get(e),
                    active=e in phases.get(phase, ()),
                ),
                "effects": said,
                #: What goes on by itself for one model only; null = it could not be read.
                "approvals": None
                if approvals is None and e in linking | judging
                else [a.as_json() for a in mine],
                "model_consequence": model_change_words(items, e, capability),
                "reload_command": _reload_command(e),
                "host_check": {
                    "allowed": mm.host_reads_allowed(cfg, e),
                    "how": permits.get(e),
                },
            }
        )
    return {
        "phase": _PHASE_WORDS.get(phase, phase),
        "model_record": {"state": record.state, "fault": record.fault},
        "cap_record": {
            "state": "malformed" if caps_fault else ("absent" if caps is None else "ok"),
            "fault": caps_fault,
        },
        "dispatcher_read": running is not None,
        "cap_limit": darr.MAX_NUM_SEQS_SANITY,
        "host_checks_allowed": mm.host_reads_allowed(cfg),
        "endpoints": rows,
    }


# ---------------------------------------------------------------------------------------------------------------------
# The routes
# ---------------------------------------------------------------------------------------------------------------------


class _Statement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: The administrator's words, or where the statement comes from (kept in the record and the audit row).
    source: str = Field(max_length=2000)
    #: The time of the statement the page showed; null = it showed none. A newer statement refuses this one.
    seen_at: str | None


class ModelBody(_Statement):
    model: str = Field(max_length=300)
    served_name: str | None = Field(default=None, max_length=300)
    max_model_len: int | None = None
    prefix_caching: bool | None = None
    reasoning_default: bool | None = None


class CapBody(_Statement):
    max_num_seqs: int
    #: The time of the MODEL statement the page showed: the number is recorded for the model stated now.
    seen_model_at: str | None
    #: Needed only above the usual limit: the ruling that allows it.
    ruling: str | None = Field(default=None, max_length=100)


_STATUS: Final[Mapping[str, int]] = {
    statements.UNKNOWN_ENDPOINT: 404,
    statements.REFUSED_INPUT: 422,
    statements.CHANGED_SINCE_SEEN: 409,
    mm.LOCK_HELD: 409,
    mm.WRITE_REFUSED: 409,
    mm.ModelMapMalformed.reason: 409,
    mm.WRITE_FAILED: 503,
    mm.COMMIT_FAILED_RESTORED: 503,
}
_PLAIN: Final[Mapping[str, str]] = {
    statements.UNKNOWN_ENDPOINT: "This endpoint is not in km.toml. Nothing was recorded.",
    statements.CHANGED_SINCE_SEEN: "Somebody stated this endpoint again while you had it open. Nothing was recorded; "
    "read the new statement and try again.",
    mm.LOCK_HELD: "Another statement is being written at this moment. Nothing was recorded; try again.",
    mm.WRITE_FAILED: "The record could not be written, so nothing was recorded. The old record stands.",
    mm.COMMIT_FAILED_RESTORED: "The audit log could not be written, so nothing was recorded. The old record stands.",
    mm.ModelMapMalformed.reason: "The record file cannot be read, so it is not overwritten. Nothing was recorded.",
}


def _refused(exc: mm.ModelMapError) -> HTTPException:
    plain = _PLAIN.get(exc.reason)
    return HTTPException(
        status_code=_STATUS.get(exc.reason, 500), detail=f"{plain} ({exc})" if plain else str(exc)
    )


def _source(raw: str) -> str:
    if not raw.strip():
        raise HTTPException(
            422, detail="Say where this statement comes from. Nothing was recorded."
        )
    return raw.strip()


@router.get("")
def endpoints_list(user: Annotated[UserCtx, Depends(require_admin)]) -> dict[str, Any]:
    """Every endpoint with its statements, what is missing and what that stops."""
    return read_view(load_config())


@router.get("/{endpoint}/history")
def endpoint_history(
    endpoint: str, user: Annotated[UserCtx, Depends(require_admin)]
) -> list[dict[str, Any]]:
    """The newest statements of one endpoint, from the audit log (bounded: the newest rows, under a time limit)."""
    if endpoint not in mm.endpoint_set(load_config()):
        raise HTTPException(404, detail=_PLAIN[statements.UNKNOWN_ENDPOINT])
    with corpus_engine().connect() as conn, conn.begin():
        conn.execute(text(f"SET LOCAL statement_timeout = {HISTORY_TIMEOUT_MS}"))
        rows = conn.execute(
            text(
                "SELECT id, ts, actor, action, ref -> 'old' -> CAST(:e AS text) AS old,"
                " ref -> 'new' -> CAST(:e AS text) AS new,"
                " COALESCE(ref ->> 'source', ref -> 'context' ->> 'source') AS source"
                "  FROM km.audit_log WHERE action IN (:model, :cap)"
                "   AND jsonb_exists(ref -> 'new', CAST(:e AS text))"
                " ORDER BY id DESC LIMIT :n"
            ),
            {
                "e": endpoint,
                "model": mm.AUDIT_ACTION,
                "cap": statements.CAP_AUDIT_ACTION,
                "n": HISTORY_ROWS,
            },
        ).all()

    def shown(kind: str, value: Any) -> dict[str, Any] | None:
        if value is None:
            return None
        if kind == "cap":
            return {"parallel_requests": value}
        keys = ("model", "served_name", "max_model_len", "prefix_caching", "reasoning_default")
        return {k: value.get(k) for k in keys} if isinstance(value, dict) else None

    out = []
    for r in rows:
        kind = "model" if r.action == mm.AUDIT_ACTION else "cap"
        out.append(
            {
                "audit_id": int(r.id),
                "at": r.ts.isoformat(),
                "by": r.actor,
                "kind": kind,
                "old": shown(kind, r.old),
                "new": shown(kind, r.new),
                "source": r.source,
            }
        )
    return out


@router.post("/{endpoint}/model")
def state_endpoint_model(
    endpoint: str, body: ModelBody, user: Annotated[UserCtx, Depends(require_admin)]
) -> dict[str, Any]:
    """State the model behind ``endpoint`` (``km models state``; no engine is read). Returns the page as it now is."""
    source = _source(body.source)
    if not body.model.strip():
        raise HTTPException(422, detail="Name the model. Nothing was recorded.")
    if body.max_model_len is not None and body.max_model_len < 1:
        raise HTTPException(
            422, detail="The context window is a number of tokens above 0. Nothing was recorded."
        )
    cfg = load_config()
    try:
        done = statements.state_model(
            cfg,
            [endpoint],
            model=body.model,
            served_name=body.served_name,
            max_model_len=body.max_model_len,
            prefix_caching=body.prefix_caching,
            reasoning_default=body.reasoning_default,
            source=source,
            actor=user.user_id,
            seen=body.seen_at,
            lock_timeout_s=LOCK_WAIT_S,
        )
    except mm.ModelMapError as exc:
        raise _refused(exc) from exc
    return {"audit_id": done.result.audit_id, "view": read_view(cfg)}


@router.post("/{endpoint}/cap")
def state_endpoint_cap(
    endpoint: str, body: CapBody, user: Annotated[UserCtx, Depends(require_admin)]
) -> dict[str, Any]:
    """State the parallel requests of ``endpoint`` (``km serve-arrangement set``). Returns the page as it now is."""
    source = _source(body.source)
    if body.max_num_seqs < 1:
        raise HTTPException(
            422, detail="Parallel requests is a number above 0. Nothing was recorded."
        )
    ruling = (body.ruling or "").strip() or None
    cfg = load_config()
    try:
        darr.validate_max_num_seqs(body.max_num_seqs, owner_ruling=ruling)
    except darr.ArrangementError as exc:
        raise HTTPException(
            422,
            detail=f"{body.max_num_seqs} is above the usual limit of {darr.MAX_NUM_SEQS_SANITY}. If it is right, give "
            "the number of the ruling that allows it (for example R-142-98). Nothing was recorded.",
        ) from exc
    try:
        done = statements.state_cap(
            cfg,
            [endpoint],
            max_num_seqs=body.max_num_seqs,
            source=source,
            reason="stated on the admin page",
            actor=user.user_id,
            owner_ruling=ruling,
            seen=body.seen_at,
            seen_model=body.seen_model_at,
            lock_timeout_s=LOCK_WAIT_S,
        )
    except mm.ModelMapError as exc:
        raise _refused(exc) from exc
    return {"audit_id": done.audit_id, "view": read_view(cfg)}
