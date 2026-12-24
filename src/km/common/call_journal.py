"""The per-job CALL JOURNAL (OI-1323 (b), DESIGN-OI1323-r1 section 4 (b); migration 0099; owner R-147-279).

A transient upstream failure must never restart a job's finished work. A JOB-BOUND client of a journaled stage keeps
every raw 2xx answer of its chat calls; when the job attempt fails FREE (outage / timeout / configuration — never a
charge) and is claimed again, the new claim REPLAYS the earlier claim's answers to byte-identical requests and only
the unfinished calls reach the engine.

Rules (each pinned by tests/unit/common/test_call_journal_oi1323.py):

* KEY ``(run_key, body_sha256, ordinal)``. ``body_sha256`` = sha256 of the route + the canonical JSON body (never
  headers). ``ordinal`` = the k-th LOGICAL call with that body in this claim, assigned at issue (:meth:`begin`, once
  per ``_post`` call: a retry or the 428 re-acquire never advances it); identical bodies are distinct samples (OI-57),
  so the k-th occurrence replays only the earlier claim's k-th genuine call. ``run_key`` = ``<job_id>:<nonce>``.
* WHAT REPLAYS: only the rows present WHEN THE JOB WAS CLAIMED (:func:`open_journal` loads them once), never a row
  this claim wrote. Only 2xx are stored. The journal stores ONLY the raw response bytes — never a parsed, located or
  verified artefact — so every claim re-runs quote location and span verification against the CURRENT chunk and
  canonical text (INV.01): a replayed answer whose quote no longer resolves is rejected exactly as a fresh one would be.
* FROZEN INPUTS: the first claim stores the run's store-derived prompt inputs and a digest (:meth:`freeze`); a resumed
  claim with the SAME digest loads them (the document is extracted as it would have been without the blip), and ANY
  digest mismatch DISCARDS the journal (rows deleted at the next flush, every call fresh).
* WRITES: fan-out threads only append to an in-memory buffer; the job's OWNER thread flushes it in its own short
  transaction (:func:`flush`) on the heartbeat tick and once in run_job's failure arm — never inside a stage
  transaction (``allow_flush`` is closed by run_job before its commit block), never from a fan-out thread. Inserts are
  ``ON CONFLICT DO NOTHING``.
* LIFETIME: deleted with the job's done commit (same transaction), on a CHARGED or terminal failure transition (a
  content fault would replay the same failing answers forever), by document removal and by :func:`prune`.
* SCOPE: corpus jobs of the stages ``[llm.call_journal].stages`` names (km.toml-only; CODE DEFAULT none); the chat
  route only (embeddings, OCR and the answer stream are never journaled); a personal job never journals (the tables
  are GLOBAL_EMPTY on km_personal).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, Engine

log = logging.getLogger(__name__)

#: The routes a journal keeps (the ledger's route spelling, km.common.llm.LLMClient._ledger_route).
JOURNAL_ROUTES = frozenset({"/v1/chat/completions"})
#: The ledger outcome a replayed answer books (km.common.gateway_ledger.OUTCOMES).
REPLAYED = "replayed"
_KEYS = ("stages",)
#: review r1 m7 (b): the stages whose requests a journal may replay — CLOSED IN CODE. Extract freezes its store-derived
#: inputs (km.claims.extract.freeze_journal_inputs); link needs its side-state digest joined to the key first (owed),
#: and regen_pages has nothing to resume (design b6). A stage named in km.toml outside this set is refused.
JOURNAL_STAGES = frozenset({"extract"})


def load_stages(toml: dict | None) -> frozenset[str]:
    """``[llm.call_journal].stages`` from a RAW toml dict (CODE DEFAULT: none). Malformed, or a stage outside
    :data:`JOURNAL_STAGES`, raises."""
    if not isinstance(toml, dict):
        return frozenset()
    llm = toml.get("llm") or {}
    sec = llm.get("call_journal") if isinstance(llm, dict) else None
    sec = sec or {}
    if not isinstance(sec, dict):
        raise ValueError(f"[llm.call_journal] must be a table, got {sec!r}")
    unknown = sorted(set(sec) - set(_KEYS))
    if unknown:
        raise ValueError(f"[llm.call_journal] unknown key(s) {unknown}; known: {list(_KEYS)}")
    stages = sec.get("stages", [])
    if not isinstance(stages, list) or not all(isinstance(s, str) for s in stages):
        raise ValueError(f"[llm.call_journal].stages must be a list of stage names, got {stages!r}")
    unknown = sorted(set(stages) - JOURNAL_STAGES)
    if unknown:
        raise ValueError(
            f"[llm.call_journal].stages {unknown} cannot journal; journal-capable: {sorted(JOURNAL_STAGES)}"
        )
    return frozenset(stages)


def body_sha256(route: str, body: Mapping[str, Any]) -> str:
    """sha256 of the route + the canonical JSON request body (sorted keys, no whitespace)."""
    canon = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(f"{route}\n{canon}".encode()).hexdigest()


def digest(value: Any) -> str:
    """sha256 of a canonical JSON value (the frozen-inputs digest)."""
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
        ).encode()
    ).hexdigest()


#: OI-1323 review r1 M1: the fields of a STATED serve identity (km.common.llm.stated_serve_identity) that say WHICH model
#: answers behind an alias. Never ``read_at`` or any other per-read value: the inputs digest must be equal for the same
#: statement in every process and at every time, or every resumed claim discards its journal.
STATED_FIELDS = ("served_id", "root", "max_model_len", "stated_at")


def stated_projection(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The stable projection of a stated serve identity (None when nothing is stated)."""
    if not record:
        return None
    return {k: record.get(k) for k in STATED_FIELDS}


@dataclass(frozen=True)
class Stored:
    status: int
    response: bytes
    endpoint: str | None
    usage: dict[str, Any]


@dataclass
class CallJournal:
    """One claim's journal. Thread-safe for :meth:`begin` / :meth:`lookup` / :meth:`keep` (fan-out threads)."""

    run_key: str
    job_id: int
    doc_id: str | None
    stage: str
    #: the rows present at CLAIM: (body_sha256, ordinal) -> Stored
    prior: dict[tuple[str, int], Stored] = field(default_factory=dict)
    #: the frozen inputs present at claim: (digest, snapshot) or None
    prior_inputs: tuple[str, dict[str, Any]] | None = None
    #: closed by run_job before its commit block (Trap 5: never a flush inside a stage transaction)
    allow_flush: bool = True
    #: review r1 m7 (a): the claim id this journal's flushes are FENCED on (the job still 'running' and claimed by it),
    #: so a fenced-out worker can never re-insert rows after the owner's CHARGED discard or its done delete. None (a
    #: direct test write) = unfenced.
    worker_id: str | None = None
    #: review r1 m7 (b): set by :meth:`freeze`; nothing replays before the run's inputs are settled.
    frozen: bool = False
    hits: int = 0
    misses: int = 0
    discarded: bool = False
    _ordinals: dict[str, int] = field(default_factory=dict)
    _buffer: list[dict[str, Any]] = field(default_factory=list)
    _inputs: dict[str, Any] | None = None
    _delete_pending: bool = False
    _last_flush: float = field(default_factory=time.monotonic)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # ---- the client side (km.common.llm.LLMClient._post) ---------------------------------------------------------
    def begin(self, route: str, body: Mapping[str, Any]) -> tuple[str, int]:
        """Assign this LOGICAL call its key at issue (once per call; retries reuse it)."""
        sha = body_sha256(route, body)
        with self._lock:
            k = self._ordinals.get(sha, 0)
            self._ordinals[sha] = k + 1
        return sha, k

    def lookup(self, key: tuple[str, int]) -> Stored | None:
        with self._lock:
            hit = self.prior.get(key) if self.frozen else None
            if hit is None:
                self.misses += 1
            else:
                self.hits += 1
            return hit

    def keep(
        self,
        key: tuple[str, int],
        route: str,
        status: int,
        response: bytes,
        endpoint: str | None,
        usage: dict[str, Any],
    ) -> None:
        """Buffer one 2xx answer (a non-2xx is never stored)."""
        if not 200 <= int(status) < 300:
            return
        with self._lock:
            self._buffer.append(
                {
                    "run_key": self.run_key,
                    "sha": key[0],
                    "ord": int(key[1]),
                    "job": int(self.job_id),
                    "doc": self.doc_id,
                    "stage": self.stage,
                    "route": route,
                    "status": int(status),
                    "resp": bytes(response),
                    "endpoint": endpoint,
                    "usage": json.dumps(usage or {}),
                }
            )

    # ---- frozen inputs (the stage's prepare, owner thread) -------------------------------------------------------
    def freeze(self, digest_now: str, snapshot_now: dict[str, Any]) -> dict[str, Any]:
        """The inputs this claim must use: the earlier claim's snapshot when its digest equals ``digest_now`` (a
        resume), else ``snapshot_now`` — recorded for a later claim — and, on a MISMATCH, the journal is discarded
        (every prior answer dropped, the rows deleted at the next flush)."""
        with self._lock:
            self.frozen = True
            if self.prior_inputs is not None:
                prev_digest, prev_snapshot = self.prior_inputs
                if prev_digest == digest_now:
                    return prev_snapshot
                self._discard_locked()
            elif self.prior:
                # review r1 m7 (b): answers with no inputs row cannot be tied to any inputs: never replayed
                self._discard_locked()
            self._inputs = {"digest": digest_now, "snapshot": snapshot_now}
            return snapshot_now

    def discard(self) -> None:
        with self._lock:
            self._discard_locked()

    def _discard_locked(self) -> None:
        self.prior.clear()
        self.prior_inputs = None
        self._delete_pending = True
        self.discarded = True

    # ---- flush (the owner thread) --------------------------------------------------------------------------------
    def pending(self) -> bool:
        with self._lock:
            return bool(self._buffer or self._inputs is not None or self._delete_pending)

    def take(self) -> tuple[list[dict[str, Any]], dict[str, Any] | None, bool]:
        with self._lock:
            rows, self._buffer = self._buffer, []
            inputs, self._inputs = self._inputs, None
            delete, self._delete_pending = self._delete_pending, False
            return rows, inputs, delete

    def requeue(
        self, rows: list[dict[str, Any]], inputs: dict[str, Any] | None, delete: bool
    ) -> None:
        """Put a failed flush back (best effort: the next tick retries)."""
        with self._lock:
            self._buffer[:0] = rows
            if inputs is not None and self._inputs is None:
                self._inputs = inputs
            self._delete_pending = self._delete_pending or delete


_LOAD_ROWS_SQL = text(
    "SELECT body_sha256, ordinal, status, response, endpoint, usage FROM km.llm_call_journal WHERE run_key = :rk"
)
_LOAD_INPUTS_SQL = text(
    "SELECT digest, snapshot FROM km.llm_call_journal_inputs WHERE run_key = :rk"
)
#: review r1 m7 (a): the fence every write of a claimed journal carries (:attr:`CallJournal.worker_id`).
_FENCE = (
    " WHERE EXISTS (SELECT 1 FROM km.jobs f WHERE f.job_id = :job AND f.status = 'running'"
    " AND f.claimed_by = :worker)"
)
_INSERT_SQL = text(
    "INSERT INTO km.llm_call_journal (run_key, body_sha256, ordinal, job_id, doc_id, stage, route, status, response,"
    " endpoint, usage) VALUES (:run_key, :sha, :ord, :job, CAST(:doc AS uuid), :stage, :route, :status, :resp,"
    " :endpoint, CAST(:usage AS jsonb)) ON CONFLICT DO NOTHING"
)
_INSERT_FENCED_SQL = text(
    "INSERT INTO km.llm_call_journal (run_key, body_sha256, ordinal, job_id, doc_id, stage, route, status, response,"
    " endpoint, usage) SELECT :run_key, :sha, :ord, :job, CAST(:doc AS uuid), :stage, :route, :status, :resp,"
    " :endpoint, CAST(:usage AS jsonb)" + _FENCE + " ON CONFLICT DO NOTHING"
)
_INSERT_INPUTS_SQL = text(
    "INSERT INTO km.llm_call_journal_inputs (run_key, job_id, doc_id, stage, digest, snapshot)"
    " VALUES (:rk, :job, CAST(:doc AS uuid), :stage, :digest, CAST(:snapshot AS jsonb))"
    " ON CONFLICT (run_key) DO UPDATE SET digest = EXCLUDED.digest, snapshot = EXCLUDED.snapshot,"
    " created_at = now()"
)
_INSERT_INPUTS_FENCED_SQL = text(
    "INSERT INTO km.llm_call_journal_inputs (run_key, job_id, doc_id, stage, digest, snapshot)"
    " SELECT :rk, :job, CAST(:doc AS uuid), :stage, :digest, CAST(:snapshot AS jsonb)"
    + _FENCE
    + " ON CONFLICT (run_key) DO UPDATE SET digest = EXCLUDED.digest, snapshot = EXCLUDED.snapshot,"
    " created_at = now()"
)
#: The job's rows (both tables): the done commit, a CHARGED / terminal failure transition, a discard.
DELETE_JOB_SQL = (
    text("DELETE FROM km.llm_call_journal WHERE job_id = :job"),
    text("DELETE FROM km.llm_call_journal_inputs WHERE job_id = :job"),
)
_DELETE_RUN_SQL = (
    text("DELETE FROM km.llm_call_journal WHERE run_key = :rk"),
    text("DELETE FROM km.llm_call_journal_inputs WHERE run_key = :rk"),
)
_DELETE_RUN_FENCED_SQL = (
    text(
        "DELETE FROM km.llm_call_journal WHERE run_key = :rk AND EXISTS (SELECT 1 FROM km.jobs f"
        " WHERE f.job_id = :job AND f.status = 'running' AND f.claimed_by = :worker)"
    ),
    text(
        "DELETE FROM km.llm_call_journal_inputs WHERE run_key = :rk AND EXISTS (SELECT 1 FROM km.jobs f"
        " WHERE f.job_id = :job AND f.status = 'running' AND f.claimed_by = :worker)"
    ),
)
#: The prune: rows whose job is neither queued nor running (or gone) and older than the horizon (each table spelled
#: literally: the C-7 writer census reads statements, never a run-time table name).
_PRUNE_LIVE = (
    " j WHERE j.created_at < now() - make_interval(secs => :older_s)"
    " AND NOT EXISTS (SELECT 1 FROM km.jobs x WHERE x.job_id = j.job_id AND x.status IN ('queued', 'running'))"
)
_PRUNE_SQL = (
    text("DELETE FROM km.llm_call_journal" + _PRUNE_LIVE),
    text("DELETE FROM km.llm_call_journal_inputs" + _PRUNE_LIVE),
)


def run_key(job_id: int, nonce: str) -> str:
    return f"{int(job_id)}:{nonce}"


def open_journal(
    engine: Engine,
    *,
    job_id: int,
    doc_id: str | None,
    stage: str,
    nonce: str,
    worker_id: str | None = None,
) -> CallJournal:
    """Load the rows present at CLAIM (one short read on its own connection) into a new journal, fenced on
    ``worker_id`` (the claim id) when given."""
    rk = run_key(job_id, nonce)
    journal = CallJournal(
        run_key=rk, job_id=int(job_id), doc_id=doc_id, stage=stage, worker_id=worker_id
    )
    with engine.connect() as conn:
        for r in conn.execute(_LOAD_ROWS_SQL, {"rk": rk}).mappings():
            journal.prior[(str(r["body_sha256"]), int(r["ordinal"]))] = Stored(
                status=int(r["status"]),
                response=bytes(r["response"]),
                endpoint=r["endpoint"],
                usage=dict(r["usage"] or {}),
            )
        inp = conn.execute(_LOAD_INPUTS_SQL, {"rk": rk}).mappings().one_or_none()
        if inp is not None:
            journal.prior_inputs = (str(inp["digest"]), dict(inp["snapshot"] or {}))
    return journal


def write(conn: Connection, journal: CallJournal) -> int:
    """Write what the journal buffered, in the CALLER's transaction. Returns the rows inserted."""
    rows, inputs, delete = journal.take()
    fenced = journal.worker_id is not None
    fence = {"job": journal.job_id, "worker": journal.worker_id}
    try:
        if delete:
            for stmt in _DELETE_RUN_FENCED_SQL if fenced else _DELETE_RUN_SQL:
                conn.execute(stmt, {"rk": journal.run_key, **(fence if fenced else {})})
        if inputs is not None:
            conn.execute(
                _INSERT_INPUTS_FENCED_SQL if fenced else _INSERT_INPUTS_SQL,
                {
                    **(fence if fenced else {}),
                    "rk": journal.run_key,
                    "job": journal.job_id,
                    "doc": journal.doc_id,
                    "stage": journal.stage,
                    "digest": inputs["digest"],
                    "snapshot": json.dumps(inputs["snapshot"], ensure_ascii=False, default=str),
                },
            )
        n = 0
        for row in rows:
            stmt = _INSERT_FENCED_SQL if fenced else _INSERT_SQL
            params = {**row, "worker": journal.worker_id} if fenced else row
            n += int(getattr(conn.execute(stmt, params), "rowcount", 0) or 0)
        return n
    except Exception:
        journal.requeue(rows, inputs, delete)
        raise


def flush(engine: Engine, journal: CallJournal | None, *, min_interval_s: float = 0.0) -> int:
    """The OWNER thread's flush, in its OWN short transaction (never a stage transaction: refused while
    ``allow_flush`` is closed). Throttled by ``min_interval_s``. Never raises (a failed flush is retried later)."""
    if journal is None or not journal.allow_flush or not journal.pending():
        return 0
    now = time.monotonic()
    if min_interval_s > 0 and now - journal._last_flush < min_interval_s:
        return 0
    journal._last_flush = now
    try:
        with engine.begin() as conn:
            return write(conn, journal)
    except Exception as exc:  # noqa: BLE001 — the journal is an optimisation; it must never fail the job
        log.warning(
            "call journal: flush for job %s failed (retried later): %s",
            journal.job_id,
            type(exc).__name__,
        )
        return 0


def delete_for_job(conn: Connection, job_id: int) -> None:
    """Delete the job's journal (both tables) in the CALLER's transaction."""
    for stmt in DELETE_JOB_SQL:
        conn.execute(stmt, {"job": int(job_id)})


def prune(conn: Connection, *, older_than_s: float) -> int:
    """The housekeeper prune: rows of jobs neither queued nor running, older than ``older_than_s``."""
    n = 0
    for stmt in _PRUNE_SQL:
        n += int(getattr(conn.execute(stmt, {"older_s": float(older_than_s)}), "rowcount", 0) or 0)
    return n
