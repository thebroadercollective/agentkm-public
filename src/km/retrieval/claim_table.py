"""The claim-table tier — pure part (session 111 lane r4; redesign row 4, RD REDESIGN-PLAN rev 3 C.6 / D.4 tier 2).

DARK: nothing builds a claim row unless ``[retrieval.redesign] claim_table_mode = "rows"`` (km.toml-only). R-110-12:
the knowledge graph's fact tables sit on top of the raw-evidence floor, each row citing an EXACT raw span via its
cluster's primary claim (invariant 1), with the advisory flag shown (invariant 5).

This module holds the pieces that need no DB and no other lane's interface: the lever readers and the row GROUNDING
helper. A row is shown only if its primary claim's quote equals its chunk's text at the claim's offsets, checked with
the write path's own predicate :func:`km.claims.grounding.ground_claim` — never a re-implementation. Lane r4 probe p04
(eval/reports/session-111/lanes/r4/probes/p04_claim_row_spans.log): chunk_form_grounded 1643 of 1643 sampled
primaries on today's store, shifted-offset control 0.

:func:`build_claim_rows` is the DB half: it takes the clusters the synthesis path ALREADY projected (one
``build_entity_page_input`` per entity — never a second projection read) and reads, in two keyed queries, each
primary claim's span + chunk text and each cluster's member documents, with the projection's own M15 predicate
(retrievable chunk, active/degraded document, not superseded).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text

from km.claims.grounding import ground_claim
from km.common.config import ConfigError, cfg_value
from km.graph.contract.fragments import hide_predicate
from km.synth.types import ClusterView

_PREFIX = "retrieval.redesign."
CLAIM_TABLE_MODE_KEY = _PREFIX + "claim_table_mode"
CLAIM_TABLE_MAX_ROWS_KEY = _PREFIX + "claim_table_max_rows"

MODE_OFF = "off"
MODE_ROWS = "rows"
CLAIM_TABLE_MODES = frozenset({MODE_OFF, MODE_ROWS})

#: A pre-registered constant (lane r4 PLAN row 3): RD D.3 prices a row at 30-60 tokens, so 60 rows stay under ~8 % of
#: the 50,304-token v5-lite context budget. Not measured; tuned at Wave 9.
DEFAULT_MAX_ROWS = 60


def claim_table_mode(cfg: dict) -> str:
    """ABSENT == ``off``. An unknown value fails loud."""
    mode = cfg_value(cfg, CLAIM_TABLE_MODE_KEY, MODE_OFF)
    if not isinstance(mode, str) or mode not in CLAIM_TABLE_MODES:
        raise ConfigError(
            f"{CLAIM_TABLE_MODE_KEY}={mode!r} — must be one of {sorted(CLAIM_TABLE_MODES)}"
        )
    return mode


def claim_table_max_rows(cfg: dict) -> int:
    raw = cfg_value(cfg, CLAIM_TABLE_MAX_ROWS_KEY, DEFAULT_MAX_ROWS)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ConfigError(f"{CLAIM_TABLE_MAX_ROWS_KEY}={raw!r} — must be an integer >= 1")
    return raw


@dataclass(frozen=True)
class ClaimRowSpan:
    """A row's reference: its primary claim's canonical span and the chunk that holds it (both offset frames are
    canonical-text offsets — ``km.claims.char_start`` and ``km.chunks.char_start``)."""

    claim_id: str
    chunk_id: UUID
    doc_id: UUID
    char_start: int
    char_end: int
    quote: str
    chunk_char_start: int
    chunk_text: str


def row_grounds(span: ClaimRowSpan) -> bool:
    """True iff the claim's quote IS its chunk's text at the claim's offsets (``ground_claim`` on the chunk frame)."""
    return ground_claim(
        span.chunk_text,
        span.char_start - span.chunk_char_start,
        span.char_end - span.chunk_char_start,
        span.quote,
    )


def ground_rows(spans: Iterable[ClaimRowSpan]) -> tuple[list[ClaimRowSpan], list[str]]:
    """Split ``spans`` into the rows that may be shown (in input order) and the claim ids EXCLUDED because they do
    not ground — counted by the caller in ``post_check.claim_table``, never shown."""
    kept: list[ClaimRowSpan] = []
    excluded: list[str] = []
    for s in spans:
        if row_grounds(s):
            kept.append(s)
        else:
            excluded.append(s.claim_id)
    return kept, excluded


#: The M15 document statuses — identical to km.synth.project._ACTIVE_STATUSES (pinned by test).
_ACTIVE_STATUSES = ("active", "degraded")

_SPANS_SQL = text(
    f"""
SELECT pc.claim_id, pc.chunk_id, pc.doc_id, pc.char_start, pc.char_end, pc.quote,
       ch.char_start AS chunk_char_start, ch.text AS chunk_text,
       COALESCE(pd.title, pd.filename) AS doc_title
  FROM km.claims pc
  JOIN km.chunks ch ON ch.chunk_id = pc.chunk_id AND ch.retrievable
  JOIN km.documents pd ON pd.doc_id = pc.doc_id AND pd.status = ANY(:statuses)
 WHERE pc.claim_id = ANY(:ids) AND pc.superseded_by IS NULL AND {hide_predicate("pc")}
"""
)

_MEMBER_DOCS_SQL = text(
    f"""
SELECT DISTINCT c.cluster_id, c.doc_id
  FROM km.claims c
  JOIN km.chunks ch ON ch.chunk_id = c.chunk_id AND ch.retrievable
  JOIN km.documents d ON d.doc_id = c.doc_id AND d.status = ANY(:statuses)
 WHERE c.cluster_id = ANY(:cids) AND c.superseded_by IS NULL AND {hide_predicate("c")}
 LIMIT :lim
"""
)

#: Global 14: bound the member read (a wide cluster set must never be an unbounded scan).
_MAX_MEMBER_ROWS = 20000


@dataclass(frozen=True)
class ClaimRow:
    """One citable fact-table row: a cluster of a matched entity, cited through its primary claim's exact span."""

    entity_id: UUID
    entity_name: str
    cluster_id: UUID
    attribute_name: str
    value_display: str
    authority_tier: int
    advisory: bool
    supporting_documents: (
        int  # distinct documents among the retrievable members (ClusterView.distinct_doc_count)
    )
    member_doc_ids: tuple[UUID, ...]
    span: ClaimRowSpan
    doc_title: str
    #: N2 (s147-n2): the primary claim's polarity, R1's pre-strip value and language (ClusterView's), so the row is
    #: shown negated where it negates. Defaulted: an affirming row is as before.
    polarity: str = "affirms"
    value_raw_extractor: str | None = None
    claim_language: str | None = None


@dataclass(frozen=True)
class ClaimTable:
    """The build record: what was offered, and what was withheld and why (counts + ids, never text)."""

    rows: tuple[ClaimRow, ...]
    candidates: int  # clusters handed in (after the per-attribute authority cap)
    excluded_ungrounded: tuple[
        str, ...
    ]  # primary claim ids whose span did NOT ground — never shown
    excluded_unavailable: int  # primary claim no longer live / retrievable at read time
    truncated: int  # grounded rows beyond claim_table_max_rows

    def trace_record(self) -> dict:
        """``stages.claim_table`` — ids and counts only."""
        return {
            "candidates": self.candidates,
            "rows": [
                {
                    "cluster_id": str(r.cluster_id),
                    "entity_id": str(r.entity_id),
                    "claim_id": r.span.claim_id,
                    "advisory": r.advisory,
                    "supporting_documents": r.supporting_documents,
                }
                for r in self.rows
            ],
            "excluded_ungrounded": list(self.excluded_ungrounded),
            "excluded_unavailable": self.excluded_unavailable,
            "truncated": self.truncated,
        }


def build_claim_rows(
    conn,
    entity_clusters: Sequence[tuple[UUID, str, Sequence[ClusterView]]],
    *,
    max_rows: int,
) -> ClaimTable:
    """Rows for ``entity_clusters`` = ``[(entity_id, entity_name, clusters)]`` in the router's entity order, each
    entity's clusters in the projection's authority order. Every row is GROUNDED before it may be shown; the first
    ``max_rows`` grounded rows are kept. Two keyed, LIMIT-bounded reads; nothing is written."""
    flat = [(eid, name, c) for eid, name, cs in entity_clusters for c in cs]
    if not flat:
        return ClaimTable(
            rows=(), candidates=0, excluded_ungrounded=(), excluded_unavailable=0, truncated=0
        )
    claim_ids = sorted({c.primary_claim_id for _, _, c in flat})
    spans = {
        r.claim_id: r
        for r in conn.execute(
            _SPANS_SQL, {"ids": claim_ids, "statuses": list(_ACTIVE_STATUSES)}
        ).all()
    }
    members: dict[UUID, list[UUID]] = {}
    for r in conn.execute(
        _MEMBER_DOCS_SQL,
        {
            "cids": sorted({c.cluster_id for _, _, c in flat}),
            "statuses": list(_ACTIVE_STATUSES),
            "lim": _MAX_MEMBER_ROWS,
        },
    ).all():
        members.setdefault(r.cluster_id, []).append(r.doc_id)
    rows: list[ClaimRow] = []
    ungrounded: list[str] = []
    unavailable = truncated = 0
    for eid, name, c in flat:
        sp = spans.get(c.primary_claim_id)
        if sp is None:
            unavailable += 1
            continue
        span = ClaimRowSpan(
            claim_id=sp.claim_id,
            chunk_id=sp.chunk_id,
            doc_id=sp.doc_id,
            char_start=int(sp.char_start),
            char_end=int(sp.char_end),
            quote=sp.quote,
            chunk_char_start=int(sp.chunk_char_start),
            chunk_text=sp.chunk_text,
        )
        if not row_grounds(span):
            ungrounded.append(span.claim_id)
            continue
        if len(rows) >= max_rows:
            truncated += 1
            continue
        docs = tuple(sorted(set(members.get(c.cluster_id, [])), key=str))
        rows.append(
            ClaimRow(
                entity_id=eid,
                entity_name=name,
                cluster_id=c.cluster_id,
                attribute_name=c.attribute_name,
                value_display=c.value_display,
                authority_tier=c.authority_tier,
                advisory=c.advisory,
                supporting_documents=c.distinct_doc_count,
                member_doc_ids=docs,
                span=span,
                doc_title=sp.doc_title,
                polarity=c.polarity,
                value_raw_extractor=c.value_raw_extractor,
                claim_language=c.claim_language,
            )
        )
    return ClaimTable(
        rows=tuple(rows),
        candidates=len(flat),
        excluded_ungrounded=tuple(ungrounded),
        excluded_unavailable=unavailable,
        truncated=truncated,
    )
