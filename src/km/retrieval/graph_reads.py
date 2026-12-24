"""The graph's READS on the ask path (DESIGN-KG r1.6 1.10.1 F-5, 1.10.2 H-PAGE and H-NAMES; K3 lane L7). Index lookups only
(1.10's rule: no model call). Each runs in the caller's transaction and takes ids, never text from the question.

  * :func:`entity_pages` (H-PAGE): the PUBLISHED entity page of each given subject row that passes the standing
    predicate, one page per entity (pages_entity_uniq), in the order given. A withdrawn page (current_rev 0, the
    retire idiom of km.synth.regen_pages) has no revision at its current rev and is never returned (PLAN-W11DEL r1 AL-7.3).
  * :func:`f5_entities` (F-5): the subject rows the given passages NAME (the mention map: one index read on chunk_id,
    entity_mentions_pkey), in passage order, kept only when they pass the standing predicate and the specificity rule
    (1 <= df < hub_df, df over facts and mentions, km.retrieval.kg_match's link df). F-5 hands over PAGES ONLY.
  * :func:`name_forms` (H-NAMES, SV-2): the stored name forms of given rows, in given languages.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.graph.contract.fragments import standing_predicate

__all__ = [
    "MAX_NAME_CONCEPTS",
    "MAX_NAME_FORMS",
    "entity_pages",
    "f5_entities",
    "name_concepts",
    "name_forms",
]

#: the published entity page of each given row with standing, in the given order (H-PAGE; a 'holder' / 'retired' / merged
#: row never hands one over)
_ENTITY_PAGES_SQL = text(
    "SELECT p.page_id, p.entity_id FROM unnest(CAST(:ids AS uuid[])) WITH ORDINALITY AS o(entity_id, ord)"
    " JOIN km.entities e ON e.entity_id = o.entity_id AND e.merged_into IS NULL AND e.status <> 'merged'"
    f" AND {standing_predicate('e')}"
    " JOIN km.pages p ON p.entity_id = e.entity_id AND p.kind = 'entity' AND p.current_rev >= 1"
    " JOIN km.page_revisions pr ON pr.page_id = p.page_id AND pr.rev = p.current_rev"
    " ORDER BY o.ord"
    " LIMIT :lim"
)

#: the rows the given passages name, first-named first (F-5's candidates, before the specificity rule)
_NAMED_SQL = text(
    "SELECT m.entity_id, min(o.ord) AS first"
    " FROM unnest(CAST(:chunks AS uuid[])) WITH ORDINALITY AS o(chunk_id, ord)"
    " JOIN km.entity_mentions m ON m.chunk_id = o.chunk_id AND m.entity_id IS NOT NULL"
    " GROUP BY m.entity_id ORDER BY first, m.entity_id LIMIT :lim"
)

#: the stored name forms of given rows in given languages (alias rows only; the caller's ids passed the standing rule)
_NAME_FORMS_SQL = text(
    "SELECT a.entity_id, a.alias, a.language FROM km.entity_aliases a"
    " WHERE a.entity_id = ANY(CAST(:ids AS uuid[])) AND a.language = ANY(CAST(:langs AS text[]))"
    " ORDER BY a.entity_id, a.language, a.seen_count DESC, a.alias"
)

#: F-5 reads at most this many named rows before the specificity rule (a passage set names few things)
F5_MAX_NAMED = 50


def entity_pages(conn: Any, entity_ids: Sequence[UUID], *, limit: int) -> list[tuple[UUID, UUID]]:
    """(page_id, entity_id) of the published entity pages of ``entity_ids`` that stand, in the given order, at most
    ``limit``."""
    ids = [str(e) for e in dict.fromkeys(entity_ids)]
    if not ids or limit <= 0:
        return []
    rows = conn.execute(_ENTITY_PAGES_SQL, {"ids": ids, "lim": int(limit)}).all()
    return [(r.page_id, r.entity_id) for r in rows]


def f5_entities(conn: Any, chunk_ids: Sequence[UUID], *, hub_df: int) -> list[UUID]:
    """F-5: the rows the passages ``chunk_ids`` name that stand and pass the specificity rule, first-named first."""
    if not chunk_ids:
        return []
    from km.retrieval.kg_match import _LINK_DF_SQL

    named = [
        r.entity_id
        for r in conn.execute(
            _NAMED_SQL, {"chunks": [str(c) for c in chunk_ids], "lim": F5_MAX_NAMED}
        ).all()
    ]
    if not named:
        return []
    df = {
        r.entity_id: int(r.df)
        for r in conn.execute(_LINK_DF_SQL, {"ids": [str(e) for e in named]}).all()
    }
    return [e for e in named if 1 <= df.get(e, 0) < hub_df]


def name_forms(
    conn: Any, entity_ids: Sequence[UUID], languages: Sequence[str]
) -> dict[UUID, list[tuple[str, str]]]:
    """entity -> [(form, language)] of its stored name forms in ``languages`` (one row per stored spelling)."""
    if not entity_ids or not languages:
        return {}
    out: dict[UUID, list[tuple[str, str]]] = {}
    for r in conn.execute(
        _NAME_FORMS_SQL,
        {"ids": [str(e) for e in dict.fromkeys(entity_ids)], "langs": list(languages)},
    ).all():
        out.setdefault(r.entity_id, []).append((r.alias, r.language))
    return out


#: H-NAMES / SV-2 bounds: the keyword leg's tiered statement grows with every term (MAX_TERMS keywords and their
#: translations already), so the graph adds at most this many concepts of at most this many forms each.
MAX_NAME_CONCEPTS = 3
MAX_NAME_FORMS = 4


def name_concepts(
    conn: Any,
    entity_ids: Sequence[UUID],
    languages: Sequence[str],
    *,
    skip: Sequence[str] = (),
) -> list[list[tuple[str, str]]]:
    """One CONCEPT per linked row (the first :data:`MAX_NAME_CONCEPTS` in the given order): its name forms in
    ``languages``, at most :data:`MAX_NAME_FORMS` each, a form already in ``skip`` or in an earlier concept left out
    (casefold), so no term is counted under two concepts. A row with no such form gives no concept."""
    ids = list(dict.fromkeys(entity_ids))[:MAX_NAME_CONCEPTS]
    forms = name_forms(conn, ids, languages)
    seen = {s.casefold() for s in skip}
    out: list[list[tuple[str, str]]] = []
    for e in ids:
        group: list[tuple[str, str]] = []
        for form, lang in forms.get(e, []):
            key = form.casefold()
            if key in seen:
                continue
            seen.add(key)
            group.append((form, lang))
            if len(group) >= MAX_NAME_FORMS:
                break
        if group:
            out.append(group)
    return out
