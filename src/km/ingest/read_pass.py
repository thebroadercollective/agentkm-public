"""Which pass over a document may write its page text (OI-1284, REVIEW-FONTMAP-r2 M1).

A re-read document keeps the page files of the pass before, and a batch of that pass can still be running. So a page file
takes its place only inside a short transaction that holds the document's row and has checked that (1) no later pass has
begun and (2) the job still owns its claim: the rule DESIGN-REMOVAL-r3.1 section 2b sets for ``files.publish()``, with
names, readers and the page-by-page resume unchanged. Not one byte of a refused write reaches the disk."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.orchestrator.core import Job

#: ``documents.meta`` key: the last parse's pass and the pages it sent to OCR that no batch of it has delivered yet,
#: ``{"rerun": n or null, "pages": [...]}``. It stays, with no page left, so that a later stray is still known as one.
OCR_PENDING_KEY = "ocr_pending"

#: Wraps the write of one page's files (:func:`publisher`); ``contextlib.nullcontext`` outside a job.
Publish = Callable[[], AbstractContextManager[None]]


class PassSupersededError(RuntimeError):
    """The job belongs to an earlier pass, or lost its claim: it writes nothing and queues nothing."""


def set_ocr_pending(
    conn: Connection, doc_id: uuid.UUID, pages: Sequence[int], rerun: int | None
) -> None:
    conn.execute(
        text("UPDATE km.documents SET meta = meta || CAST(:m AS jsonb) WHERE doc_id = :d"),
        {
            "m": json.dumps({OCR_PENDING_KEY: {"rerun": rerun, "pages": sorted(pages)}}),
            "d": doc_id,
        },
    )


def may_write(conn: Connection, job: Job) -> bool:
    """Both checks, under the document row's lock (held to the end of the transaction). Pass numbers only grow
    (``quarantine.rerun``); a first pass has none and is the earliest."""
    row = conn.execute(
        text(
            "SELECT meta->'ocr_pending'->>'rerun' AS rerun,"
            " (SELECT j.status = 'running' AND j.attempts = :a FROM km.jobs j"
            "   WHERE j.job_id = :j AND j.doc_id = d.doc_id) AS owned"
            " FROM km.documents d WHERE doc_id = :d FOR UPDATE"
        ),
        {"d": job.doc_id, "j": job.job_id, "a": job.attempts},
    ).one()
    # owned is NULL when no such job row exists (a direct call, not a worker's)
    return row.owned is not False and int(job.payload.get("rerun") or 0) >= int(row.rerun or 0)


def begin_pass(job: Job, ocr_pages: Sequence[int]) -> None:
    """A parse takes the document over BEFORE its first page file, so no job of an earlier pass can write between that file
    and the parse's commit. A first pass with no page for OCR leaves no key: no earlier pass exists."""
    from km.common.db import get_engine

    assert job.doc_id is not None
    with get_engine().begin() as conn:
        if not may_write(conn, job):
            raise PassSupersededError(
                f"job {job.job_id} ({job.stage}): a later pass owns the document"
            )
        record_pass(conn, job, ocr_pages)


def record_pass(conn: Connection, job: Job, ocr_pages: Sequence[int]) -> None:
    assert job.doc_id is not None
    rerun = job.payload.get("rerun")
    if ocr_pages or rerun is not None:
        set_ocr_pending(conn, job.doc_id, ocr_pages, rerun)


def publisher(job: Job) -> Publish:
    """``with publish(): <write one page's files>``, or :class:`PassSupersededError` before the first byte."""
    from km.common.db import get_engine

    @contextmanager
    def publish() -> Iterator[None]:
        with get_engine().begin() as conn:
            if not may_write(conn, job):
                raise PassSupersededError(
                    f"job {job.job_id} ({job.stage}): a later pass owns the document"
                )
            yield

    return publish
