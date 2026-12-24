"""THE ONE DISPLAY READ of document titles (owner R-147-197, 2026-12-16: "Build it and turn it on for everyone. If it
doesn't work well, we'll turn it off."; DESIGN-TITLES r3.2, Part 2, in its smallest form; addendum D-IMPL-437).

A screen that names a document by its file name shows the stored title when there is one, the file name still beside it.
Every API module that names documents goes through here, so the lever, the wire key and the failure rule exist once:

* a route that already SELECTs a document's name adds :data:`COLUMNS` to the SAME statement and spreads :func:`field`
  into its row: the title is read by the query, on the plane and under the access rule that read the file name;
* a served answer names its sources by the stored citation snapshot, which is never edited: :func:`answer_titles`
  (a stored answer) and :func:`served_answer_titles` (the ``final`` frame) give ONE separate top-level key,
  ``display_titles`` = {chunk id: title}, read after the answer is persisted, on a connection of its own.

THE LEVER is km.toml ``[titles].shown_sources``: a title is served only when its source is listed, for every user and
every language alike (no role, language or format condition). Empty, or no ``[titles]`` section = no title for anyone.
No title to show = the key is ABSENT, so the response is the one it was before this module.

DISPLAY ONLY: nothing here is written anywhere, and no prompt, model input, embedding, stored answer or stored page
reads it (tests/unit/titles/test_static_pin.py; tests/integration/titles/test_title_sentinel_db.py).

FAIL OPEN, NEVER RAISES: a refused ``[titles]`` value or a failed read means file names only, plus one
``retrieval.title_overlay_degraded`` ledger row on the request's own plane (the exception TYPE only).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.common.degradations.record import record
from km.titles.levers import read_levers

__all__ = [
    "COLUMNS",
    "DEGRADED_CLASS",
    "SEARCH",
    "answer_titles",
    "field",
    "served_answer_titles",
    "shown_sources",
]

log = logging.getLogger(__name__)

DEGRADED_CLASS = "retrieval.title_overlay_degraded"

#: The columns a naming SELECT adds (alias ``d`` = km.documents).
COLUMNS = "d.display_title, d.display_title_source"
#: A name search's extra arm (binds ``:p`` = the search's own pattern, ``:shown``): what the user is shown is what he
#: can search for. With the lever off ``:shown`` is empty and the arm matches nothing.
SEARCH = " OR (d.display_title_source = ANY(CAST(:shown AS text[])) AND d.display_title ILIKE :p ESCAPE '\\')"

#: The answer read's statement budget, and what a ``final`` frame waits for it in all (pool checkout included).
READ_TIMEOUT_S = 2.0

_ANSWER_SQL = (
    f"SELECT c.chunk_id, {COLUMNS}"
    "  FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
    " WHERE c.chunk_id = ANY(:ids) AND d.display_title IS NOT NULL"
)


def _degraded_aside(where: str, exc_type: str, engine: Any) -> bool:
    """:func:`_degraded` on a thread of its own, for a caller that must not wait for the ledger's connection (a stuck pool
    is the one the row needs). False = that thread could not start, nothing is written. Never raises."""
    from km.pus import scope as pus_scope

    try:
        job = pus_scope.bind_request_scope(lambda _none: _degraded(where, exc_type, engine))
        threading.Thread(target=job, args=(None,), name="km-title-row", daemon=True).start()
    except Exception as exc:  # noqa: BLE001 — the alert never costs the response
        log.error("title degradation row not handed over: %s", type(exc).__name__)
        return False
    return True


def _degraded(where: str, exc_type: str, engine: Any = None) -> None:
    """The log line and the ledger row. Never raises."""
    log.error("document titles not shown (%s, %s); the file names are served", where, exc_type)
    try:
        if engine is None:
            from km.api.deps import request_engine

            engine = request_engine()
        record(
            DEGRADED_CLASS,
            subject_type="display",
            detail={"where": where, "exception": exc_type},
            engine=engine,
        )
    except Exception as exc:  # noqa: BLE001 — the alert never costs the response
        log.error("title degradation row not written: %s", type(exc).__name__)


def shown_sources(toml: Mapping[str, Any] | None = None) -> frozenset[str]:
    """The title sources that are shown now (``[titles].shown_sources`` of ``toml``, else of the API's own config, read
    at call time). Empty = titles are off. Never raises: a refused value shows none."""
    try:
        if toml is None:
            from km.api import app as app_module  # call time, so test monkeypatches apply

            toml = app_module.load_config().toml
        levers = read_levers(toml)
    except Exception as exc:  # noqa: BLE001 — a display lever never fails a route
        _degraded("levers", type(exc).__name__)
        return frozenset()
    return frozenset(levers.shown_sources) if levers is not None else frozenset()


def field(row: Mapping[Any, Any], shown: frozenset[str]) -> dict[str, str]:
    """``{"display_title": ...}`` for a row that carries :data:`COLUMNS`, or ``{}`` (no title, or its source is off)."""
    title = row["display_title"]
    return {"display_title": title} if title and row["display_title_source"] in shown else {}


def _chunk_ids(citations: Iterable[Any]) -> list[UUID]:
    """The chunks the document citations resolve through (``chunk_id``, or ``ref_id`` of a chunk / claim-row cite); a
    page cite names no document."""
    out: dict[UUID, None] = {}
    for c in citations:
        if not isinstance(c, Mapping) or c.get("kind") == "page":
            continue
        try:
            out[UUID(str(c.get("chunk_id") or c.get("ref_id")))] = None
        except ValueError:
            continue
    return list(out)


def answer_titles(
    engine: Any, citations: Iterable[Any] | None, *, toml: Mapping[str, Any] | None = None
) -> dict[str, dict[str, str]]:
    """``{"display_titles": {chunk id: title}}`` for the delivered ``citations``, or ``{}`` when none has a title to
    show. A cited passage that left the store has no row, so no title. Never raises."""
    try:
        ids = _chunk_ids(citations or ())
        shown = shown_sources(toml) if ids else frozenset()
        if not shown:
            return {}
        with engine.begin() as conn:
            conn.execute(text(f"SET LOCAL statement_timeout = {int(READ_TIMEOUT_S * 1000)}"))
            rows = conn.execute(text(_ANSWER_SQL), {"ids": ids}).mappings().all()
        titles = {str(r["chunk_id"]): f["display_title"] for r in rows if (f := field(r, shown))}
    except Exception as exc:  # noqa: BLE001 — a title never fails a composed answer
        _degraded("answer", type(exc).__name__, engine)
        return {}
    return {"display_titles": titles} if titles else {}


def served_answer_titles(
    engine: Any, citations: Iterable[Any] | None, *, toml: Mapping[str, Any] | None = None
) -> dict[str, dict[str, str]]:
    """:func:`answer_titles` for a ``final`` frame, waited for at most :data:`READ_TIMEOUT_S` on a helper thread bound
    to the caller's plane and store (as km.api.cited_pictures.served_pictures): a stuck pool checkout costs the frame
    its titles, never the answer. Never raises."""
    from km.pus import scope as pus_scope

    found: list[dict[str, dict[str, str]]] = []
    try:
        helper = threading.Thread(
            target=pus_scope.bind_request_scope(
                lambda _none: found.append(answer_titles(engine, citations, toml=toml))
            ),
            args=(None,),
            name="km-answer-titles",
            daemon=True,
        )
        helper.start()
        helper.join(READ_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 — a title never fails a composed answer
        # The helper did not start: file names only, and the row of a failed read. Written here only when no thread starts.
        if not _degraded_aside("answer", type(exc).__name__, engine):
            _degraded("answer", type(exc).__name__, engine)
        return {}
    if not found:
        _degraded_aside("answer", "TimedOut", engine)
        return {}
    return found[0]
