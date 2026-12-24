"""THE DRIVER'S JOBS AND ITS CLIENT SEAM (DESIGN-KG r1.6 1.11 steps (0) and (4), THE JOBS THE ROUTINE QUEUES).

THE STAGES RUN THROUGH THE ORCHESTRATOR'S OWN PATH: the driver claims ONE named job and hands it to
:func:`km.orchestrator.core.run_job` (prepare, then one transaction: commit, the next jobs, the fenced 'done'), exactly as a
worker does; it never re-implements a handler. A job that does not end 'done' STOPS the run.

THE CLIENT SEAM. ``run_job`` builds one model client per job through ``km.orchestrator.core.make_llm_client``; the driver
wraps what that name builds for the length of a run (:func:`client_seam`), so that every embed call of the routine is
seen whatever code path makes it:
  RECORD   the embed inputs' vectors are rounded to float32 (what a vector column holds; so that the recorded run and its
           replay compute from bit-equal inputs), handed back, and logged by (document, model tag, sha256 of the input);
           every other call goes through.
  REPLAY   an embed call is answered from the log, never sent; any other model call of a stage outside page writing is a
           MISS (ReplayMiss: 1.11 (4) "the expected count is 0 outside page writing"); the page writer runs live.

THE QUEUED-JOB RULE (1.11 (4); the re-review's L-2): what the driver supersedes it closes by ONE recorded act (status
'done' with :data:`SUPERSEDED` as reason code, the form of core's done update; one audit row with the count and the job
ids), and at the end of a run the copy holds NO queued job (asserted)."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import Connection, Engine, text

from km.graph.errors import ContractViolation, ReplayMiss
from km.graph.rebuild.log import LogSource, VectorRow, as_f32, embed_tag, input_sha256

__all__ = [
    "NO_PAGES",
    "PAGE_STAGES",
    "SUPERSEDED",
    "ClientSeam",
    "RecordingClient",
    "ReplayClient",
    "claim_job",
    "client_seam",
    "close_superseded",
    "queued_census",
    "queued_jobs",
]

#: The reason code of a queued job the driver supersedes (closed 'done', never run).
SUPERSEDED: Final = "REBUILD_SUPERSEDED"
#: The reason code of a page job a --no-pages replay closes unrun (DRIVER-NOTE r1a N-8: T-S13 writes no page; the job
#: rule still leaves no queued job).
NO_PAGES: Final = "REBUILD_NO_PAGES"
#: The stages whose model calls run live in a replay: page text is not replayable (1.11 "Pages are written again").
PAGE_STAGES: Final = frozenset({"regen_pages"})
#: Client methods that make no model call (read or bookkeeping); a replay client passes them through.
_NO_CALL: Final = frozenset(
    {
        "abort_inflight",
        "as_record",
        "begin_resend",
        "close",
        "generating_default",
        "generating_default_read_s",
        "inflight_count",
        "require_ready",
        "stamp",
        "valid_model",
    }
)
_EMBED_CALLS: Final = frozenset({"embed_texts", "solo_embed"})


@dataclass
class ClientSeam:
    """What the driver tells the seam before each job, and what the seam gathered."""

    mode: str
    source: LogSource | None = None
    stage: str | None = None
    doc_id: uuid.UUID | None = None
    vectors: list[VectorRow] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    #: one embed request in flight at a time from this run (the embed engines' cap is 1, R-122-24; with the dispatcher
    #: dark nothing else enforces it once page jobs run side by side)
    embed_lock: threading.Lock = field(default_factory=threading.Lock)

    def take_vectors(self) -> list[VectorRow]:
        with self._lock:
            got, self.vectors = self.vectors, []
        return got

    def add(self, rows: Iterable[VectorRow]) -> None:
        with self._lock:
            self.vectors.extend(rows)


class _Wrapped:
    """A model client seen through the seam: attributes are the inner client's."""

    def __init__(self, inner: Any, seam: ClientSeam) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_seam", seam)
        object.__setattr__(self, "_stage", seam.stage)
        object.__setattr__(self, "_doc", seam.doc_id)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_inner"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(object.__getattribute__(self, "_inner"), name, value)


class RecordingClient(_Wrapped):
    """RECORD: embeds go through, rounded to float32 and logged under the job's document."""

    def _log(
        self,
        texts: Sequence[str],
        vectors: Sequence[Sequence[float]],
        model: str | None,
        dimensions: int | None,
    ) -> list[list[float]]:
        rounded = [as_f32(v) for v in vectors]
        doc = object.__getattribute__(self, "_doc")
        if doc is not None:
            tag = embed_tag(model, dimensions)
            object.__getattribute__(self, "_seam").add(
                VectorRow(doc, tag, input_sha256(t), v) for t, v in zip(texts, rounded, strict=True)
            )
        return [list(v) for v in rounded]

    def embed_texts(self, texts: Sequence[str], *args: Any, **kw: Any) -> list[list[float]]:
        with object.__getattribute__(self, "_seam").embed_lock:
            got = object.__getattribute__(self, "_inner").embed_texts(texts, *args, **kw)
        return self._log(list(texts), got, kw.get("model"), kw.get("dimensions"))

    def solo_embed(self, text_: str, *, model: str, dimensions: int | None = None) -> list[float]:
        with object.__getattribute__(self, "_seam").embed_lock:
            got = object.__getattribute__(self, "_inner").solo_embed(
                text_, model=model, dimensions=dimensions
            )
        return self._log([text_], [got], model, dimensions)[0]


class ReplayClient(_Wrapped):
    """REPLAY: embeds from the log; any other model call outside page writing is a miss."""

    def _source(self) -> LogSource:
        src = object.__getattribute__(self, "_seam").source
        if src is None:
            raise ContractViolation("a replay client needs the run's replay source")
        return src

    def _live(self) -> bool:
        return object.__getattribute__(self, "_stage") in PAGE_STAGES

    def embed_texts(self, texts: Sequence[str], *args: Any, **kw: Any) -> list[list[float]]:
        if self._live():
            with object.__getattribute__(self, "_seam").embed_lock:
                return object.__getattribute__(self, "_inner").embed_texts(texts, *args, **kw)
        tag = embed_tag(kw.get("model"), kw.get("dimensions"))
        return [list(self._source().vector_by_input(tag, input_sha256(t))) for t in texts]

    def solo_embed(self, text_: str, *, model: str, dimensions: int | None = None) -> list[float]:
        if self._live():
            with object.__getattribute__(self, "_seam").embed_lock:
                return object.__getattribute__(self, "_inner").solo_embed(
                    text_, model=model, dimensions=dimensions
                )
        return list(
            self._source().vector_by_input(embed_tag(model, dimensions), input_sha256(text_))
        )

    def __getattr__(self, name: str) -> Any:
        value = getattr(object.__getattribute__(self, "_inner"), name)
        if self._live() or not callable(value) or name in _NO_CALL or name.startswith("__"):
            return value
        stage = object.__getattribute__(self, "_stage") or "-"

        def refused(*_a: Any, **_k: Any) -> Any:
            src = object.__getattribute__(self, "_seam").source
            miss = ReplayMiss("model", f"{stage}.{name}")
            if src is not None:
                with src._lock:  # noqa: SLF001 - the source's own miss list
                    src.misses.append(miss)
            raise miss

        return refused


@contextmanager
def client_seam(seam: ClientSeam) -> Iterator[ClientSeam]:
    """Wrap every client ``run_job`` builds for the block (``km.orchestrator.core.make_llm_client``, the orchestrator's
    own seam), and restore the name after. The wrapped builder is whatever the name held (a test's stub included)."""
    from km.orchestrator import core

    inner: Callable[..., Any] = core.make_llm_client
    wrap = RecordingClient if seam.mode == "record" else ReplayClient

    def build(*args: Any, **kw: Any) -> Any:
        return wrap(inner(*args, **kw), seam)

    setattr(core, "make_llm_client", build)  # noqa: B010 - the orchestrator's own seam, rebound for the run
    try:
        yield seam
    finally:
        setattr(core, "make_llm_client", inner)  # noqa: B010


# ------------------------------------------------------------------------------------------------------------ the jobs

_CLAIM_SQL = text(
    "UPDATE km.jobs SET status = 'running', claimed_by = :w, claimed_at = now(),"
    " started_at = COALESCE(started_at, now()), attempts = attempts + 1, model_width = NULL"
    " WHERE job_id = :id AND status = 'queued'"
    " RETURNING job_id, stage, doc_id, payload, attempts, priority, outage_requeues"
)


def claim_job(engine: Engine, job_id: int, worker: str) -> Any:
    """Claim ONE named queued job (the driver's fixed order, never the queue's). ``None``: it is not queued."""
    from km.orchestrator.core import Job

    with engine.begin() as conn:
        row = conn.execute(_CLAIM_SQL, {"w": worker, "id": job_id}).mappings().first()
    return None if row is None else Job(**row)


def queued_jobs(
    conn: Connection, stages: Sequence[str], order: dict[uuid.UUID, int]
) -> list[tuple[int, str, uuid.UUID | None]]:
    """The queued jobs of ``stages`` in the run's FIXED ORDER: by the document's place in the run's document order, then
    by job id; jobs without a document after, by job id. A job of a document outside the order comes last but one."""
    rows = conn.execute(
        text(
            "SELECT job_id, stage, doc_id FROM km.jobs WHERE status = 'queued'"
            " AND stage = ANY(CAST(:s AS text[])) ORDER BY job_id"
        ),
        {"s": list(stages)},
    ).all()
    big = len(order) + 1

    def key(r: Any) -> tuple[int, int]:
        if r.doc_id is None:
            return (big + 1, r.job_id)
        return (order.get(r.doc_id, big), r.job_id)

    return [(r.job_id, r.stage, r.doc_id) for r in sorted(rows, key=key)]


def queued_census(conn: Connection) -> dict[str, int]:
    """Queued jobs by stage (the end-of-run assertion reads it)."""
    return {
        r.stage: int(r.n)
        for r in conn.execute(
            text("SELECT stage, count(*) AS n FROM km.jobs WHERE status = 'queued' GROUP BY stage")
        )
    }


def close_superseded(
    conn: Connection,
    job_ids: Sequence[int],
    *,
    actor: str,
    run_id: str,
    why: str,
    reason: str = SUPERSEDED,
) -> list[int]:
    """THE ONE RECORDED ACT: close these queued jobs 'done' with ``reason`` (:data:`SUPERSEDED`, or :data:`NO_PAGES`),
    and write one audit row (ids, the count, the reason code). Returns the ids closed. In the caller's transaction."""
    if not job_ids:
        return []
    closed = sorted(
        conn.execute(
            text(
                "UPDATE km.jobs SET status = 'done', reason_code = :rc, finished_at = now()"
                " WHERE job_id = ANY(CAST(:ids AS bigint[])) AND status = 'queued' RETURNING job_id"
            ),
            {"rc": reason, "ids": list(job_ids)},
        ).scalars()
    )
    if closed:
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, 'graph.replay', CAST(:r AS jsonb))"
            ),
            {
                "a": actor,
                "r": json.dumps(
                    {
                        "act": "jobs.superseded",
                        "run_id": run_id,
                        "why": why,
                        "reason_code": reason,
                        "count": len(closed),
                        "job_ids": closed,
                    }
                ),
            },
        )
    return closed
