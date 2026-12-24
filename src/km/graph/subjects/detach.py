"""THE DETACH ACT (DESIGN-KG r1.6 1.5.2 REVERSIBILITY OF A J-K JOIN; 1.2 DEMOTION AND PROMOTION; CONTRACT-K3 3.8 THE ALIAS RULE,
"L2, A DETACH"; FRAGMENT-P-ANCHOR r1.1 section 6 L2 PERSON PATHS). Lane L2's.

"Undo the join of document D's mentions with key k onto entity E" is a deterministic MOVE: every mention row of D bound to E
under (language, k), every fact of D whose subject surface has that key, and every relation end of E in a passage of D
whose mentions of E all move, go to ONE new row, minted for them; nothing else of E moves. It generalises
km.claims.designator_split and the transliteration unbind. With no mention row of the key nothing moves (a store the graph
has not written, or a part already detached). A detach that would leave E with nothing is refused: that is no detach.

ONLY SOME PASSAGES (``passages``; R-147-196, OI-1285): of those mentions only the ones in the passages named move, with the
facts and the relation ends OF THOSE PASSAGES by the same rules. A fact is one passage's (its id is made of the passage and
the span), so it moves or stays whole, its span untouched; the same statement made in a moved passage and in one that stays
is two facts, each with its own. A passage that is not D's or holds no mention of k on E is refused, before any write. D then
feeds two things of one name: what the person's record holds of that, and what a later reading of D does, is in
D-IMPL-436.

THE ALIAS RULE (C-30): the mentions move first; the new row gets COPIES OF E'S OWN alias rows of the moved (language, key), and
of those E loses, as they stand there (a count of 1), and only where there is none one row made of the first moved surface;
E loses an alias row of that key ONLY when no mention still bound to E has the key. So a split and a join back leave E's
alias rows as they were: resolve keeps ONE row a (language, key) whatever the spellings, and a row of every moved surface
gave E spellings it had not (D-2968, which departs here from CONTRACT-K3 3.8's "an alias row of each moved (surface,
language, key)"). THE NEW ROW: named by its first moved surface, which need not be one of its alias rows; E's class, type and
description, ACTIVE, no vector and no identifier (it is re-embedded by nothing here: the vector arm of the link stage
reads it NULL until a later resolve of a document of it writes one; stated, not hidden), standing NULL (admission reads
it next). Its facts are re-clustered under it and both rows' clusters recomputed (km.claims.cluster_ops, the one entry),
both rows' pages queued (km.synth.regen_pages.enqueue_regen_pages), claim counts kept.

THE RECORD: one 'entity.detach' audit row with ids, counts and digests only (AL-2.8: no surface, no name): the two rows,
the document, the language, the key's sha256, the moved fact and relation ids, the relation ENDS it moved as
(relation id, 'subj' | 'obj') (``relation_ends``, OI-1265: a relation names E at one end or at both, and only those ends
move; the reversal's continuity rule, km.graph.link.moves.taken_out, reads them), the moved mentions as (chunk id, sha256
of the surface), the alias rows removed (sha256), and ``by``. A relation that a merge dropped because it equalled one that
moves now does not move with it: it is made again on E (OI-1267, km.graph.link.folds), or, where the log does not say where
its ends belong, left and named under ``relations_left``. ``reason`` stands there where the caller gives one, ``passages``
(chunk ids) where he chose some, and ``tensions_flagged`` names the conflicts between a moved fact and another: flagged
needs_reeval, as the designator split's, never closed or deleted here; contradict is queued for both rows, as after every unmerge. A re-join is a merge of the new row back into E
(km.claims.merge.merge_entities, lane L3a's), by 'machine' unless a person's command asks for it.

A PERSON'S DETACH writes his record of a DIFFERENT after the move (km.graph.link.distinct.record_person_different, act
'detach', act_ref this act's audit row: CONTRACT-K3 3.7; OI-1278), in the same transaction, with [graph].enabled on and the
corpus plane. With the lever off, or on a personal store, a person's detach is the act alone, as today's splits are. A
machine's detach writes no record, and neither does a detach that moved nothing.

Runs in the CALLER's transaction: no commit; the M31 lock of E first (the new row is unknown to any other transaction). A
PERSON'S detach asks AFTER that lock whether the document is being read (:func:`refuse_while_read`): a re-extraction holds
the same lock until it commits its teardown with the job that reads the passage again, and READ COMMITTED shows that job
only to a statement begun after the wait. A machine's detach is not asked: no product code makes one, and one made inside a
job of the document would be refused by its own job."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import Connection, text

from km.claims.cluster_ops import attach_to_cluster, recompute_cluster
from km.claims.entity_lint import clean_mint_surface
from km.claims.fa_key import fa_alias_columns
from km.claims.translit import bgn_pcgn, gost_779b, han_pinyin, has_cyrillic
from km.common.db import current_plane
from km.graph.contract.levers import GraphLevers, graph_levers
from km.graph.contract.name_key import name_key
from km.graph.contract.rows import NameKey
from km.graph.errors import ContractViolation
from km.graph.link import distinct
from km.graph.link.folds import Settled
from km.graph.link.folds import read as read_folds

__all__ = [
    "AUDIT_ACTION",
    "BY",
    "UNBIND_COMMANDS",
    "Detached",
    "detach",
    "passages_of",
    "refuse_while_read",
    "refuse_unbind_with_the_graph_on",
]

log = logging.getLogger(__name__)

AUDIT_ACTION: Final = "entity.detach"
BY: Final = ("person", "machine")

#: THE TWO PERSON-RUN REPAIRS THAT MOVE FACTS BETWEEN ROWS (km.claims.designator_split, km.claims.translit_bind). Neither
#: names a km.entity_mentions row: with the graph on they would move the facts and leave every mention on the row they
#: left (C-30 THE ALIAS RULE and the entity-to-passage map broken; a person's record written after such an act would read
#: both units on one row). Their GRAPH FORM (move or restore the mentions with the facts, C-30 "L2, A DETACH") is the
#: PERSON PATHS work and is not built; UNTIL IT EXISTS both refuse to WRITE on a corpus store with [graph].enabled on
#: (REVIEW-L2-continuation m-6 (i); controller D-2397: a DP-2 entry condition). Their dry runs read only and stay open.
UNBIND_COMMANDS: Final = ("unbind-designator", "unbind-translit")


def _toml() -> Mapping[str, Any]:
    """The process's km.toml view (a test replaces it)."""
    from km.common.config import load_config

    return load_config().toml


def refuse_unbind_with_the_graph_on(command: str, toml: Mapping[str, Any] | None = None) -> None:
    """Raise ContractViolation BEFORE ANY WRITE when ``command`` (one of :data:`UNBIND_COMMANDS`) would write on the corpus
    store while [graph].enabled is on (``toml``: the caller's configuration; the process's km.toml when None). With the
    lever off, or on a personal store, it returns: the repair is today's act."""
    if command not in UNBIND_COMMANDS:
        raise ValueError(f"not a repair this guard covers: {command!r}")
    if current_plane() != "corpus":
        return
    if graph_levers(_toml() if toml is None else toml).enabled:
        raise ContractViolation(
            f"`km entities {command}` --apply refuses while [graph].enabled is on: it moves facts and leaves the"
            " mentions on the row they left (REVIEW-L2-continuation m-6 (i)); its graph form is the person paths' work"
        )


@dataclass(frozen=True)
class Detached:
    """What one detach moved: the new row (None: nothing moved), the facts, the relations, the mention count."""

    entity_id: uuid.UUID
    new_id: uuid.UUID | None
    claim_ids: tuple[str, ...] = ()
    relation_ids: tuple[uuid.UUID, ...] = ()
    mentions: int = 0
    audit_id: int | None = None


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


_UNDER_WAY_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.jobs WHERE doc_id = :d AND status = 'running') AS busy,"
    " EXISTS (SELECT 1 FROM km.jobs WHERE doc_id = :d AND status = 'queued' AND stage = ANY(:stages)) AS waits"
)
_ROW_SQL = text(
    "SELECT entity_id, entity_class::text AS cls, entity_type, description, standing, merged_into, resolver_version"
    " FROM km.entities WHERE entity_id = :e"
)
_MENTIONS_SQL = text(
    "SELECT chunk_id, surface, language, name_key FROM km.entity_mentions WHERE entity_id = :e AND doc_id = :d"
)
_CLAIMS_SQL = text(
    "SELECT claim_id, chunk_id, entity_surface, language FROM km.claims WHERE entity_id = :e AND doc_id = :d"
    " ORDER BY claim_id"
)
_CHUNKS_SQL = text(
    "SELECT chunk_id, seq, page FROM km.chunks WHERE chunk_id = ANY(CAST(:c AS uuid[])) ORDER BY seq"
)
_RELATIONS_SQL = text(
    "SELECT relation_id, chunk_id FROM km.relations WHERE doc_id = :d AND (subj_id = :e OR obj_id = :e)"
    " ORDER BY relation_id"
)
_LEFT_SQL = text(
    "SELECT (SELECT count(*) FROM km.claims WHERE entity_id = :e AND NOT (claim_id = ANY(CAST(:c AS text[]))))"
    " + (SELECT count(*) FROM km.relations WHERE (subj_id = :e OR obj_id = :e)"
    "    AND NOT (relation_id = ANY(CAST(:r AS uuid[]))))"
)
_MINT_SQL = text(
    "INSERT INTO km.entities (entity_id, canonical_name, entity_class, entity_type, description, identifiers, status,"
    " claim_count, resolver_version) VALUES (:n, :name, CAST(:cls AS km.plane), :t, :desc, '{}'::jsonb, 'active', 0, :rv)"
)
_MOVE_CLAIMS_SQL = text(
    "UPDATE km.claims SET entity_id = :n WHERE claim_id = ANY(CAST(:c AS text[]))"
)
_MOVE_SUBJ_SQL = text(
    "UPDATE km.relations SET subj_id = :n WHERE relation_id = ANY(CAST(:r AS uuid[])) AND subj_id = :e"
    " RETURNING relation_id"
)
_MOVE_OBJ_SQL = text(
    "UPDATE km.relations SET obj_id = :n WHERE relation_id = ANY(CAST(:r AS uuid[])) AND obj_id = :e"
    " RETURNING relation_id"
)
_MOVE_MENTION_SQL = text(
    "UPDATE km.entity_mentions SET entity_id = :n, listed_attach_id = NULL"
    " WHERE chunk_id = :c AND surface = :s AND entity_id = :e"
)
_COUNTS_SQL = text(
    "UPDATE km.entities SET claim_count = (SELECT count(*) FROM km.claims WHERE entity_id = km.entities.entity_id)"
    " WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
)
_ALIAS_SQL = text(
    "INSERT INTO km.entity_aliases (entity_id, alias, language, alias_translit, alias_translit_en, alias_translit_pinyin,"
    " alias_key_fa, alias_translit_fa, name_key) VALUES (:e, :a, :l, :t, :te, :p, :kfa, :tfa, :k)"
    " ON CONFLICT (entity_id, alias) DO UPDATE SET name_key = COALESCE(km.entity_aliases.name_key, EXCLUDED.name_key)"
)
#: E's alias rows of the moved key that no mention still bound to E rests on (THE ALIAS RULE)
_STALE_ALIASES_SQL = text(
    "SELECT a.alias FROM km.entity_aliases a WHERE a.entity_id = :e AND a.name_key = :k"
    " AND NOT EXISTS (SELECT 1 FROM km.entity_mentions m WHERE m.entity_id = :e AND m.name_key = :k"
    " AND m.listed_attach_id IS NULL)"
    ' ORDER BY a.alias COLLATE "C"'
)
#: E's own rows of the moved (language, key), and those it is about to lose
_COPY_ALIASES_SQL = text(
    "INSERT INTO km.entity_aliases (entity_id, alias, language, alias_translit, resolver_version, alias_translit_en,"
    " alias_translit_pinyin, alias_key_fa, alias_translit_fa, name_key) SELECT :n, a.alias, a.language, a.alias_translit,"
    " a.resolver_version, a.alias_translit_en, a.alias_translit_pinyin, a.alias_key_fa, a.alias_translit_fa, a.name_key"
    " FROM km.entity_aliases a WHERE a.entity_id = :e AND a.name_key = :k"
    " AND (a.language = :l OR a.alias = ANY(CAST(:lost AS text[])))"
)
_DROP_ALIAS_SQL = text("DELETE FROM km.entity_aliases WHERE entity_id = :e AND alias = :a")
_CLUSTER_ROWS_SQL = text(
    "SELECT claim_id, entity_id, attribute_id, value_type, value_raw, value_norm, modality, polarity, authority_tier,"
    " asserted_at, value_raw_extractor, language, cluster_id FROM km.claims WHERE claim_id = ANY(CAST(:c AS text[]))"
)
_TOLERANCE_SQL = text(
    "SELECT attribute_id, tolerance FROM km.attributes WHERE attribute_id = ANY(CAST(:a AS uuid[]))"
)
#: km.claims.designator_split's flag, for the same reason: a pole of the conflict went to another row
_FLAG_TENSIONS_SQL = text(
    "UPDATE km.tensions SET needs_reeval = true WHERE pole_claims && CAST(:c AS text[]) RETURNING tension_id"
)
#: both ends of the moved relations: the far one's page names the row that had them
_ENDS_SQL = text(
    "SELECT subj_id, obj_id FROM km.relations WHERE relation_id = ANY(CAST(:r AS uuid[]))"
)
_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
)


def _alias(conn: Connection, e: uuid.UUID, surface: str, language: str, key: str) -> None:
    cyr = has_cyrillic(surface)
    fa = fa_alias_columns(surface, language)
    conn.execute(
        _ALIAS_SQL,
        {
            "e": e,
            "a": surface,
            "l": language,
            "t": gost_779b(surface) if cyr else None,
            "te": bgn_pcgn(surface) if cyr else None,
            "p": han_pinyin(surface),
            "kfa": fa["key_fa"],
            "tfa": fa["translit_fa"],
            "k": key,
        },
    )


def _recluster(
    conn: Connection, claim_ids: Iterable[str], *, fold: bool, intervals: bool, canon: bool
) -> None:
    from km.claims import polarity_norm  # a claim's pre-strip string, as every relink folds it

    rows = [dict(r) for r in conn.execute(_CLUSTER_ROWS_SQL, {"c": list(claim_ids)}).mappings()]
    if not rows:
        return
    tol = {
        r.attribute_id: (r.tolerance or {})
        for r in conn.execute(_TOLERANCE_SQL, {"a": sorted({str(r["attribute_id"]) for r in rows})})
    }
    touched = {r["cluster_id"] for r in rows if r["cluster_id"] is not None}
    for row in sorted(rows, key=lambda r: r["claim_id"]):
        row["value_raw"] = polarity_norm.fold_source_for_row(row)
        cid = attach_to_cluster(
            conn,
            claim_row=row,
            tolerance=tol.get(row["attribute_id"], {}),
            fold=fold,
            intervals=intervals,
            canon=canon,
        )
        conn.execute(
            text("UPDATE km.claims SET cluster_id = :cl WHERE claim_id = :c"),
            {"cl": cid, "c": row["claim_id"]},
        )
        if cid is not None:
            touched.add(cid)
    for cluster_id in sorted(touched, key=str):
        recompute_cluster(conn, cluster_id)


def _part(
    conn: Connection, entity_id: uuid.UUID, doc_id: uuid.UUID, key: NameKey
) -> tuple[list[Any], list[Any]]:
    """The mentions and the facts of ``entity_id`` in ``doc_id`` under ``key``: what a detach of the document's part moves."""
    language, k = key
    ids = {"e": entity_id, "d": doc_id}
    mentions = [
        m for m in conn.execute(_MENTIONS_SQL, ids) if (m.language, m.name_key) == (language, k)
    ]
    facts = [
        c
        for c in conn.execute(_CLAIMS_SQL, ids)
        if c.language == language and name_key(clean_mint_surface(c.entity_surface or "")) == k
    ]
    return mentions, facts


def passages_of(
    conn: Connection, entity_id: uuid.UUID, doc_id: uuid.UUID, key: NameKey
) -> list[dict[str, Any]]:
    """The passages of ``doc_id`` a person can choose from, in the document's order: each one's id, its place (``seq``; ``page``
    where the document has pages) and how many mentions and facts of ``entity_id`` under ``key`` it holds. No text."""
    mentions, facts = _part(conn, entity_id, doc_id, key)
    n, f = Counter(m.chunk_id for m in mentions), Counter(c.chunk_id for c in facts)
    return [
        {
            "chunk_id": r.chunk_id,
            "seq": r.seq,
            "page": r.page,
            "mentions": n[r.chunk_id],
            "facts": f[r.chunk_id],
        }
        for r in conn.execute(_CHUNKS_SQL, {"c": list(n)})
    ]


def refuse_while_read(conn: Connection, doc_id: uuid.UUID, *, chosen: bool) -> None:
    """Raise ValueError while a job of the document is running and, for a detach of ``chosen`` passages, while one is queued at
    or before relate: a stage that gives the document's names their things is still to come and would undo the choice."""
    from km.orchestrator.stages import ALL_STAGES

    stages = list(ALL_STAGES[: ALL_STAGES.index("relate") + 1])
    now = conn.execute(_UNDER_WAY_SQL, {"d": doc_id, "stages": stages}).one()
    if now.busy:
        raise ValueError("a job of the document is running: try again after it")
    if chosen and now.waits:
        raise ValueError(
            "the document waits to be read again, which would undo a choice of passages: try again after it"
        )


def detach(
    conn: Connection,
    entity_id: uuid.UUID,
    doc_id: uuid.UUID,
    key: NameKey,
    *,
    actor: str,
    by: str,
    graph: GraphLevers | None,
    fold: bool = False,
    intervals: bool = False,
    canon: bool = False,
    reason: str | None = None,
    passages: Collection[uuid.UUID] | None = None,
) -> Detached:
    """Move document ``doc_id``'s part of ``entity_id`` under ``key`` = (language, name key) to a new row (the module text).
    ``by``: 'person' | 'machine'. ``graph``: the caller's [graph] levers (None on a personal store). ``passages``: only the
    mentions in these passages, with what belongs to them (None: all of the document's). Raises ValueError for a row that
    cannot be detached from (gone, merged, a holder or retired, or the whole row), for a passage with nothing to move and, a
    person's, while the document is read (:func:`refuse_while_read`): all of it read under the lock, before any write."""
    if by not in BY:
        raise ValueError("detach: by is 'person' or 'machine'")
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": str(entity_id)})
    if by == "person":
        refuse_while_read(conn, doc_id, chosen=passages is not None)
    row = conn.execute(_ROW_SQL, {"e": entity_id}).first()
    if row is None or row.merged_into is not None or row.standing in ("holder", "retired"):
        raise ValueError("detach: the row is gone, merged away, a holder or retired")
    language, k = key
    moved, facts = _part(conn, entity_id, doc_id, key)
    chosen = None if passages is None else set(passages)
    if chosen is not None:
        empty = sorted(map(str, chosen - {m.chunk_id for m in moved}))
        if empty or not chosen:
            raise ValueError(
                "detach: no mention of the name on this thing in this document's passage: "
                + (", ".join(empty) or "none given")
            )
        moved = [m for m in moved if m.chunk_id in chosen]
        facts = [c for c in facts if c.chunk_id in chosen]
    if not moved:
        return Detached(entity_id, None)
    all_by_chunk: dict[uuid.UUID, set[str]] = {}
    for m in conn.execute(_MENTIONS_SQL, {"e": entity_id, "d": doc_id}):
        all_by_chunk.setdefault(m.chunk_id, set()).add(m.surface)
    moved_by_chunk: dict[uuid.UUID, set[str]] = {}
    for m in moved:
        moved_by_chunk.setdefault(m.chunk_id, set()).add(m.surface)
    claims = tuple(c.claim_id for c in facts)
    relations = tuple(
        r.relation_id
        for r in conn.execute(_RELATIONS_SQL, {"e": entity_id, "d": doc_id})
        if r.chunk_id in moved_by_chunk
        and all_by_chunk.get(r.chunk_id, set()) <= moved_by_chunk[r.chunk_id]
    )
    left = conn.execute(
        _LEFT_SQL, {"e": entity_id, "c": list(claims), "r": list(relations)}
    ).scalar_one()
    if left == 0:
        raise ValueError("detach: the part is the whole row (nothing would be left to detach from)")
    new_id = uuid.uuid4()
    moved.sort(key=lambda m: (str(m.chunk_id), m.surface))
    first = moved[0].surface
    conn.execute(
        _MINT_SQL,
        {
            "n": new_id,
            "name": first,
            "cls": row.cls,
            "t": row.entity_type,
            "desc": row.description,
            "rv": row.resolver_version,
        },
    )
    for m in moved:
        conn.execute(
            _MOVE_MENTION_SQL, {"n": new_id, "c": m.chunk_id, "s": m.surface, "e": entity_id}
        )
    lost = conn.execute(_STALE_ALIASES_SQL, {"e": entity_id, "k": k}).scalars().all()
    own = {"n": new_id, "e": entity_id, "l": language, "k": k, "lost": list(lost)}
    if not conn.execute(_COPY_ALIASES_SQL, own).rowcount:
        _alias(conn, new_id, first, language, k)
    if claims:
        conn.execute(_MOVE_CLAIMS_SQL, {"n": new_id, "c": list(claims)})
    # the relations a merge dropped for one that moves now: they stay, and need a row of their own (OI-1267)
    folds = read_folds(conn, holder=entity_id) if relations else None
    # the ENDS that moved, read from what each UPDATE did (OI-1265): one relation may name E at both ends
    ends: list[list[str]] = []
    if relations:
        for side, sql in (("subj", _MOVE_SUBJ_SQL), ("obj", _MOVE_OBJ_SQL)):
            ps = {"n": new_id, "r": list(relations), "e": entity_id}
            ends += [[str(r), side] for r in conn.execute(sql, ps).scalars()]
    settled = folds.detached(new=new_id, ends=ends) if folds is not None else Settled()
    if settled.left:
        log.warning(
            "entity.detach %s: %d relation(s) left as they are, the record does not say where they belong (OI-1267)",
            entity_id,
            len(settled.left),
        )
    removed: list[str] = []
    for a in lost:
        conn.execute(_DROP_ALIAS_SQL, {"e": entity_id, "a": a})
        removed.append(_sha(a))
    conn.execute(_COUNTS_SQL, {"ids": [str(entity_id), str(new_id)]})
    _recluster(conn, claims, fold=fold, intervals=intervals, canon=canon)
    flagged = conn.execute(_FLAG_TENSIONS_SQL, {"c": list(claims)}).scalars().all()
    ref: dict[str, Any] = {
        "entity_id": str(entity_id),
        "new_entity_id": str(new_id),
        "doc_id": str(doc_id),
        "language": language,
        "key_sha256": _sha(k),
        "claim_ids": list(claims),
        "relation_ids": [str(r) for r in relations],
        "relation_ends": sorted(ends),
        "mentions": sorted([str(m.chunk_id), _sha(m.surface)] for m in moved),
        "aliases_removed": sorted(removed),
        "by": by,
        **({"relations_left": list(settled.left)} if settled.left else {}),
        **({"tensions_flagged": sorted(map(str, flagged))} if flagged else {}),
        **({"reason": reason} if reason else {}),
        **({"passages": sorted(map(str, chosen))} if chosen is not None else {}),
    }
    audit_id = conn.execute(
        _AUDIT_SQL, {"actor": actor, "action": AUDIT_ACTION, "ref": json.dumps(ref, sort_keys=True)}
    ).scalar_one()
    if by == "person" and distinct.ledger_read(graph):
        distinct.record_person_different(
            conn,
            entity_id,
            new_id,
            actor=actor,
            act="detach",
            act_ref=f"audit:{audit_id}",
            graph=graph,
        )
    from km.claims.merge import _requeue_contradict  # as every unmerge
    from km.synth.regen_pages import enqueue_regen_pages  # lane L6's frozen entry (CONTRACT-K3 3.7)

    _requeue_contradict(conn, [entity_id, new_id], audit_id)
    ends_now = conn.execute(_ENDS_SQL, {"r": list(relations)})
    touched = settled.touched | {str(e) for pair in ends_now for e in pair}
    far = sorted(touched - {str(entity_id), str(new_id)})
    enqueue_regen_pages(conn, [entity_id, new_id, *(uuid.UUID(e) for e in far)])
    from km.graph.subjects.listed import reconcile_rows

    # OI-1349: the name has two holders now: the listed-only mentions nobody chose are given back
    reconcile_rows(conn, [entity_id, new_id], levers=graph, actor=actor)
    return Detached(entity_id, new_id, claims, relations, len(moved), audit_id)
