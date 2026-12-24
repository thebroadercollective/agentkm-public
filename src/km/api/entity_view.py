"""The plain view of an entity WITHOUT a page (lane s147-noview): what the store holds on it, read when asked.

``GET /entities/{entity_id}/view`` lists an entity's other spellings, facts, relations and documents, each with the exact
passage it stands in. No model call, no stored page, nothing written (INV.02 is about pages: this is none). About half of
the entities have too few facts for a page, or facts from too few passages; look-up and the graph list them, and this is
what they open to.

THE RULES ARE THE PAGE'S (km.synth.project), so nothing is shown here that a page may not show:

* a fact: not superseded, not hidden (``hide_predicate``), on a retrievable passage of a live document, and never one the
  safe form recovered and that is in no cluster (W1-7 / OI-1132 S8), except the unconfirmed denials the page's table
  shows (OI-1255); one that IS in a cluster is among the sources a page's marker opens, so it is listed, always marked;
* a relation: its quote locates in its passage (D-IMPL-431), its far end passes the standing predicate;
* a spelling: it stands, letter for letter or up to spaces, in a passage the reader can open;
* an unconfirmed (advisory) fact carries ``advisory``, on every source of it; a negating one always carries the note
  (``negative_note``, in the fact's own language): its value alone can read as the opposite (OI-1318);
* every row carries its passage: quote, chunk and CANONICAL span, opened by ``GET /chunks/{id}/view`` (INV.01).

The entity's stored description and ``claim_count`` are not served: the one is source text with neither citation nor
mark, the other counts facts that are not shown.

THE STORE: ``request_engine()``: the corpus, or in scope ``mine`` the caller's own store by row-level security.

BOUNDS: each section shows at most its limit and says when it was cut. The relation legs stop reading at the limit; the
other three read one entity's own rows by index (facts, relations, mentions) and keep the first of them, so the largest
entity bounds them (about 50 ms in all on the largest hubs of the store: PROBE-noview.txt), and every statement has
``VIEW_TIMEOUT_MS``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.api.auth import UserCtx
from km.api.deps import request_engine, require_scope_user
from km.claims import polarity_display
from km.claims.support import DENIAL_RULE
from km.graph.contract.fragments import hide_predicate, standing_predicate
from km.synth.relation_span import locate_relation_span
from km.titles import overlay

router = APIRouter(tags=["entities"])

FACTS_LIMIT = 200
RELATIONS_LIMIT = 200  # each direction
DOCUMENTS_LIMIT = 50
NAMES_LIMIT = 24
VIEW_TIMEOUT_MS = 5000

_LIVE = "ch.retrievable AND d.status IN ('active', 'degraded')"
_DOC = f"COALESCE(d.title, d.filename) AS doc_title, {overlay.COLUMNS}"


# --------------------------------------------------------------------------- response models
class ViewPassage(BaseModel):
    """Where it stands. ``span_*``: canonical; both None = the passage as a whole."""

    model_config = ConfigDict(
        extra="allow"
    )  # the document's shown title, under km.titles.overlay's own key

    doc_id: str
    doc_title: str
    chunk_id: str
    span_start: int | None
    span_end: int | None


class ViewSource(ViewPassage):
    quote: str


class ViewFactSource(ViewSource):
    claim_id: str
    language: str
    advisory: bool


class ViewFact(BaseModel):
    """One statement (property + value), with every passage that makes it."""

    property: str
    value: str
    language: str
    advisory: bool  # no confirmed source among ``sources``
    negative_note: str | None  # set on EVERY negating fact
    sources: list[ViewFactSource]


class ViewRelation(BaseModel):
    predicate: str
    direction: str  # 'out': this entity is the subject; 'in': the object
    other_id: str
    other_name: str
    sources: list[ViewSource]


class ViewName(ViewPassage):
    name: str


class ViewDocument(ViewPassage):
    passages: int


class EntityView(BaseModel):
    entity_id: str
    canonical_name: str
    entity_class: str
    entity_type: str
    page_id: str | None  # its published page
    past_page_id: str | None  # no published page now, but earlier versions of one are kept
    names: list[ViewName]
    names_truncated: bool
    facts: list[ViewFact]
    facts_truncated: bool
    relations: list[ViewRelation]
    relations_truncated: bool
    documents: list[ViewDocument]
    documents_truncated: bool


# --------------------------------------------------------------------------- statements
_SUBJECT_SQL = text(
    "SELECT e.canonical_name, e.entity_class::text AS entity_class, e.entity_type, e.status, e.merged_into,"
    "       CASE WHEN p.current_rev > 0 THEN p.page_id END AS page_id,"
    "       CASE WHEN p.current_rev = 0 AND EXISTS (SELECT 1 FROM km.page_revisions r WHERE r.page_id = p.page_id)"
    "            THEN p.page_id END AS past_page_id"
    "  FROM km.entities e LEFT JOIN km.pages p ON p.entity_id = e.entity_id AND p.kind = 'entity'"
    " WHERE e.entity_id = :e"
)

#: Confirmed first, so that a cut never keeps an unconfirmed fact in the place of a confirmed one.
_FACTS_SQL = text(
    "SELECT c.claim_id, at.canonical_name AS property, c.value_raw, c.polarity, c.value_raw_extractor, c.language, c.scope,"
    f"      c.advisory, c.quote, c.char_start AS span_start, c.char_end AS span_end, c.chunk_id, c.doc_id, {_DOC}"
    "  FROM km.claims c"
    "  JOIN km.chunks ch ON ch.chunk_id = c.chunk_id"
    "  JOIN km.documents d ON d.doc_id = c.doc_id"
    "  JOIN km.attributes at ON at.attribute_id = c.attribute_id"
    f" WHERE c.entity_id = :e AND c.superseded_by IS NULL AND {hide_predicate('c')} AND {_LIVE}"
    "   AND (c.cluster_id IS NOT NULL OR c.support -> 'boundary' IS NULL"
    "        OR c.support #>> '{boundary,rule}' = :denial)"
    " ORDER BY c.advisory, c.authority_tier, at.canonical_name, c.claim_id"
    " LIMIT :lim"
)

#: ``frame``: the stored text is the canonical slice, so an offset in it is a canonical one.
_FRAME = "ch.kind IN ('text', 'table') AND ch.char_end - ch.char_start = length(ch.text)"
_NAMES_SQL = text(
    "SELECT n.* FROM (SELECT s.name, s.chunk_id, s.doc_id, s.span_start, s.span_end,"
    f"  {_DOC}, count(*) OVER (PARTITION BY s.name) AS seen,"
    "   row_number() OVER (PARTITION BY s.name ORDER BY d.ingested_at, s.doc_id, s.span_start) AS rn"
    "  FROM ("
    "   SELECT c.entity_surface AS name, c.chunk_id, c.doc_id,"
    "          ch.char_start + strpos(ch.text, c.entity_surface) - 1 AS span_start,"
    "          ch.char_start + strpos(ch.text, c.entity_surface) - 1 + length(c.entity_surface) AS span_end"
    "     FROM km.claims c JOIN km.chunks ch ON ch.chunk_id = c.chunk_id"
    f"    WHERE c.entity_id = :e AND c.superseded_by IS NULL AND {hide_predicate('c')} AND {_FRAME}"
    "      AND c.support -> 'boundary' IS NULL"  # as the page's "written as" line: it cites no recovered fact
    "      AND c.entity_surface <> '' AND strpos(ch.text, c.entity_surface) > 0"
    "   UNION ALL"
    "   SELECT m.surface, m.chunk_id, m.doc_id, ch.char_start + m.char_start, ch.char_start + m.char_end"
    "     FROM km.entity_mentions m JOIN km.chunks ch ON ch.chunk_id = m.chunk_id"
    f"    WHERE m.entity_id = :e AND m.listed_attach_id IS NULL AND m.char_start IS NOT NULL AND {_FRAME}"
    "  ) s"
    "  JOIN km.chunks ch ON ch.chunk_id = s.chunk_id"
    "  JOIN km.documents d ON d.doc_id = s.doc_id"
    f" WHERE {_LIVE} AND btrim(s.name) <> btrim(:name)) n"
    " WHERE n.rn = 1 ORDER BY n.seen DESC, n.name LIMIT :lim"
)


def _relation_leg(here: str, there: str, direction: str, more: str = "") -> str:
    """One direction, by its own index, streamed to its limit: no ORDER BY, so a hub is never sorted
    (km.api.entities, "Graph OOM bounding")."""
    return (
        f"(SELECT '{direction}' AS direction, r.predicate, r.relation_id, r.quote, r.chunk_id, r.doc_id,"
        "        oe.entity_id AS other_id, oe.canonical_name AS other_name,"
        f"       ch.text AS chunk_text, ch.char_start, ch.char_end, {_DOC}"
        "   FROM km.relations r"
        "   JOIN km.chunks ch ON ch.chunk_id = r.chunk_id AND ch.kind IN ('text', 'table')"
        "   JOIN km.documents d ON d.doc_id = r.doc_id"
        f"  JOIN km.entities oe ON oe.entity_id = r.{there} AND oe.merged_into IS NULL"
        f"       AND {standing_predicate('oe')}"
        f" WHERE r.{here} = :e AND {_LIVE}{more} LIMIT :lim)"
    )


_RELATIONS_SQL = text(
    _relation_leg("subj_id", "obj_id", "out")
    + " UNION ALL "
    + _relation_leg("obj_id", "subj_id", "in", " AND r.subj_id <> r.obj_id")
)

#: Each document with visible evidence on the entity, and one passage to open: a located one first.
_DOCUMENTS_SQL = text(
    f"SELECT x.*, {_DOC} FROM ("
    " SELECT v.doc_id, count(DISTINCT v.chunk_id) AS passages,"
    "        (array_agg(v.chunk_id ORDER BY v.a IS NULL, ch.seq, v.a, v.b))[1] AS chunk_id,"
    "        (array_agg(v.a ORDER BY v.a IS NULL, ch.seq, v.a, v.b))[1] AS span_start,"
    "        (array_agg(v.b ORDER BY v.a IS NULL, ch.seq, v.a, v.b))[1] AS span_end"
    "  FROM ("
    "   SELECT c.doc_id, c.chunk_id, c.char_start AS a, c.char_end AS b FROM km.claims c"
    f"   WHERE c.entity_id = :e AND c.superseded_by IS NULL AND {hide_predicate('c')}"
    "   UNION ALL"
    "   SELECT r.doc_id, r.chunk_id, NULL, NULL FROM km.relations r WHERE r.subj_id = :e OR r.obj_id = :e"
    "   UNION ALL"
    "   SELECT m.doc_id, m.chunk_id, ch.char_start + m.char_start, ch.char_start + m.char_end"
    "     FROM km.entity_mentions m"
    f"    LEFT JOIN km.chunks ch ON ch.chunk_id = m.chunk_id AND {_FRAME}"
    "    WHERE m.entity_id = :e AND m.listed_attach_id IS NULL"
    "  ) v"
    "  JOIN km.chunks ch ON ch.chunk_id = v.chunk_id"
    "  JOIN km.documents d ON d.doc_id = v.doc_id"
    f" WHERE {_LIVE}"
    "  GROUP BY v.doc_id"
    " ) x JOIN km.documents d ON d.doc_id = x.doc_id"
    " ORDER BY doc_title, x.doc_id LIMIT :lim"
)


# --------------------------------------------------------------------------- sections
def _passage(r: Mapping[Any, Any], shown: frozenset[str]) -> dict[str, Any]:
    return {
        "doc_id": str(r["doc_id"]),
        "doc_title": r["doc_title"],
        "chunk_id": str(r["chunk_id"]),
        "span_start": r["span_start"],
        "span_end": r["span_end"],
        **overlay.field(r, shown),
    }


def _facts(conn: Connection, entity_id: uuid.UUID, shown: frozenset[str]):
    """The same statement read in several places is ONE fact with every source, as the page's table has it. One read under
    other conditions (``scope``, not shown) is another: joined, a confirmed one would take an unconfirmed one's mark."""
    rows = (
        conn.execute(_FACTS_SQL, {"e": entity_id, "denial": DENIAL_RULE, "lim": FACTS_LIMIT + 1})
        .mappings()
        .all()
    )
    facts: dict[tuple, ViewFact] = {}
    for r in rows[:FACTS_LIMIT]:
        s = polarity_display.shown(
            r["value_raw"],
            polarity=r["polarity"],
            value_raw_extractor=r["value_raw_extractor"],
            language=r["language"],
        )
        value = polarity_display.collapse(s.text)
        fact = facts.setdefault(
            (r["property"], value, s.negates, json.dumps(r["scope"] or {}, sort_keys=True)),
            ViewFact(
                property=r["property"],
                value=value,
                language=r["language"],
                advisory=True,
                negative_note=polarity_display.marker_for(r["language"]) if s.negates else None,
                sources=[],
            ),
        )
        fact.advisory = fact.advisory and bool(r["advisory"])
        fact.sources.append(
            ViewFactSource(
                **_passage(r, shown),
                quote=r["quote"],
                claim_id=r["claim_id"],
                language=r["language"],
                advisory=bool(r["advisory"]),
            )
        )
    return list(facts.values()), len(rows) > FACTS_LIMIT


def _relations(conn: Connection, entity_id: uuid.UUID, shown: frozenset[str]):
    rows = (
        conn.execute(_RELATIONS_SQL, {"e": entity_id, "lim": RELATIONS_LIMIT + 1}).mappings().all()
    )
    seen = {"out": 0, "in": 0}
    found: dict[tuple, ViewRelation] = {}
    for r in rows:
        seen[r["direction"]] += 1
        span = locate_relation_span(
            chunk_text=r["chunk_text"],
            chunk_char_start=r["char_start"],
            chunk_char_end=r["char_end"],
            quote=r["quote"],
        )
        if span is None or seen[r["direction"]] > RELATIONS_LIMIT:
            continue
        rel = found.setdefault(
            (r["direction"], r["predicate"], r["other_id"]),
            ViewRelation(
                predicate=r["predicate"],
                direction=r["direction"],
                other_id=str(r["other_id"]),
                other_name=r["other_name"],
                sources=[],
            ),
        )
        where = _passage({**r, "span_start": span[0], "span_end": span[1]}, shown)
        rel.sources.append(ViewSource(**where, quote=r["quote"]))
    # 'out' before 'in', as the page has them
    order = sorted(
        found.values(), key=lambda v: (v.direction == "in", v.predicate, v.other_name, v.other_id)
    )
    return order, max(seen.values()) > RELATIONS_LIMIT


# --------------------------------------------------------------------------- GET /entities/{entity_id}/view
@router.get("/entities/{entity_id}/view")
def entity_view(
    entity_id: uuid.UUID, user: Annotated[UserCtx, Depends(require_scope_user)]
) -> EntityView:
    shown = overlay.shown_sources()
    with (
        request_engine().begin() as conn
    ):  # begin(): SET LOCAL needs a transaction; nothing is written
        conn.execute(text(f"SET LOCAL statement_timeout = {int(VIEW_TIMEOUT_MS)}"))
        e = conn.execute(_SUBJECT_SQL, {"e": entity_id}).mappings().one_or_none()
        if e is None:
            raise HTTPException(status_code=404, detail=f"unknown entity {entity_id}")
        if e["status"] == "merged" or e["merged_into"] is not None:  # as km.api.pages._fetch_page
            into = f" (merged into {e['merged_into']})" if e["merged_into"] else ""
            raise HTTPException(status_code=410, detail=f"entity {entity_id} was merged{into}")
        facts, facts_cut = _facts(conn, entity_id, shown)
        relations, relations_cut = _relations(conn, entity_id, shown)
        names = (
            conn.execute(
                _NAMES_SQL, {"e": entity_id, "name": e["canonical_name"], "lim": NAMES_LIMIT + 1}
            )
            .mappings()
            .all()
        )
        documents = (
            conn.execute(_DOCUMENTS_SQL, {"e": entity_id, "lim": DOCUMENTS_LIMIT + 1})
            .mappings()
            .all()
        )
    return EntityView(
        entity_id=str(entity_id),
        canonical_name=e["canonical_name"],
        entity_class=e["entity_class"],
        entity_type=e["entity_type"],
        page_id=None if e["page_id"] is None else str(e["page_id"]),
        past_page_id=None if e["past_page_id"] is None else str(e["past_page_id"]),
        names=[ViewName(**_passage(r, shown), name=r["name"]) for r in names[:NAMES_LIMIT]],
        names_truncated=len(names) > NAMES_LIMIT,
        facts=facts,
        facts_truncated=facts_cut,
        relations=relations,
        relations_truncated=relations_cut,
        documents=[
            ViewDocument(**_passage(r, shown), passages=int(r["passages"]))
            for r in documents[:DOCUMENTS_LIMIT]
        ],
        documents_truncated=len(documents) > DOCUMENTS_LIMIT,
    )
