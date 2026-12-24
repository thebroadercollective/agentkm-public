"""``[search_header]``: the levers of the search header, and which header the stored index was made with (OI-1156).

The header is a passage's document title and section path, put in front of the passage for the embedder
(``embedding``, ruled ON from the Wave 12 reset, R-147-344) and the reranker (``rerank``, a test only, R-147-345). The
TEXT is made in :mod:`km.titles.search_header`; this module holds no title and no passage.

ONE INDEX, ONE HEADER. Vectors made with a header and vectors made without one do not compare fairly, so the embed
stage records the header of a document's vectors in ``documents.meta.embed_stats.search_header`` (:func:`stamp`; no
entry = none) and, before it embeds a document, :func:`refuse_mixed_index` reads that record of every OTHER document.
A difference stops the stage: a configuration fault of ours, never the document's, so its job waits free of charge
with one admin alert (``km.orchestrator.outage``), and ``km status`` says the same (:func:`index_state`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.common.config import ConfigError

#: Moves with ANY change of what ``km.titles.search_header.build_header`` returns: vectors made by another version are
#: another index.
HEADER_VERSION = "hdr-1"
_LEVER_KEYS = ("embedding", "rerank", "max_width")
_MAX_WIDTH_DEFAULT = 240
_MAX_WIDTH_BOUNDS = (40, 1000)

#: The configuration-fault name (``km.orchestrator.outage.CONFIG_FAULTS``; alert key ``orchestrator.config:<this>``).
MIXED_INDEX_FAULT = "search_header_mixed_index"


@dataclass(frozen=True)
class HeaderLevers:
    """The validated ``[search_header]`` levers (km.toml-only)."""

    embedding: bool = False
    rerank: bool = False
    max_width: int = _MAX_WIDTH_DEFAULT


def read_levers(toml: Mapping[str, Any]) -> HeaderLevers:
    """``[search_header]`` of ``toml``; an absent section or key is its default. An unknown key or a wrong type refuses
    (:class:`ConfigError`); km-api and the embed workers read it at start-up, so a typo is a unit that does not start."""
    section = toml.get("search_header")
    if section is None:
        return HeaderLevers()
    if not isinstance(section, Mapping):
        raise ConfigError("[search_header] must be a table")
    unknown = sorted(set(section) - set(_LEVER_KEYS))
    if unknown:
        raise ConfigError(f"[search_header] unknown key(s) {unknown}")
    for k in ("embedding", "rerank"):
        if not isinstance(section.get(k, False), bool):
            raise ConfigError(f"[search_header].{k} must be true or false")
    width = section.get("max_width", _MAX_WIDTH_DEFAULT)
    lo, hi = _MAX_WIDTH_BOUNDS
    if isinstance(width, bool) or not isinstance(width, int) or not lo <= width <= hi:
        raise ConfigError(f"[search_header].max_width must be an integer in {lo}..{hi}")
    return HeaderLevers(
        embedding=section.get("embedding", False),
        rerank=section.get("rerank", False),
        max_width=width,
    )


def stamp(max_width: int) -> str:
    """What identifies a header: its version and length limit."""
    return f"{HEADER_VERSION}/{max_width}"


def index_stamp(levers: HeaderLevers) -> str | None:
    """The stamp the embed stage writes under ``levers`` (``None`` = plain passages)."""
    return stamp(levers.max_width) if levers.embedding else None


def stamp_width(recorded: str) -> int:
    """The length limit of a recorded stamp; refuses one this code cannot make again."""
    version, _, width = recorded.partition("/")
    if version != HEADER_VERSION or not width.isdigit():
        raise ValueError(
            f"vectors made with search header {recorded!r}; this code makes {HEADER_VERSION}"
        )
    return int(width)


#: ``embed_stats`` is written with a document's vectors and with nothing else, so the key means "has vectors". Every
#: status counts: a quarantined document can come back. A scan of km.documents, 32 ms at 1,068 documents (2026-12-22).
_INDEX_SQL = text(
    "SELECT meta->'embed_stats'->>'search_header' AS stamp, count(*) AS n FROM km.documents"
    " WHERE meta ? 'embed_stats' AND (CAST(:skip AS uuid) IS NULL OR doc_id <> CAST(:skip AS uuid))"
    " GROUP BY 1"
)


def index_state(conn: Connection, *, skip: Any = None) -> dict[str | None, int]:
    """Embedded documents by the header their vectors were made with (``None`` = none); ``skip`` leaves one out."""
    return {r.stamp: int(r.n) for r in conn.execute(_INDEX_SQL, {"skip": skip})}


class MixedSearchIndex(RuntimeError):
    """The configured search header is not the one the stored index was made with. ``config_fault`` is what
    ``km.orchestrator.outage`` classifies by: the job waits free, the document is not at fault."""

    config_fault: str = MIXED_INDEX_FAULT


def mismatch(levers: HeaderLevers, state: Mapping[str | None, int]) -> str | None:
    """Why this configuration does not fit the stored index, in words; ``None`` when it does (an empty index fits)."""
    want = index_stamp(levers)
    other = {k: n for k, n in state.items() if k != want}
    if not other:
        return None
    have = ", ".join(f"{n} with {k or 'no header'}" for k, n in sorted(other.items(), key=str))
    return (
        f"[search_header] says {want or 'no header'}, but the index already holds document(s) embedded {have}:"
        " mixing them would make search unfair. Set km.toml back to what the index has and restart, or start from an"
        " empty index (a reset, docs/runbooks/reset-dev.md step 3c)"
    )


def refuse_mixed_index(conn: Connection, levers: HeaderLevers, doc_id: Any) -> None:
    """Raise :class:`MixedSearchIndex` when embedding ``doc_id`` now would mix two headers in one index."""
    why = mismatch(levers, index_state(conn, skip=doc_id))
    if why is not None:
        raise MixedSearchIndex(why)
