"""THE PAGE LINE OF REMOVAL (K3 lane L6; DESIGN-KG r1.6 1.6 (ii), 1.9 THE PAGE LINE; PLAN-W11DEL r1 AL-6.1 .. AL-6.9 and
P-4; W11-DEL r1 A3.7, A38.3; RC-1 = (a), owner ruling R-147-77; old revisions kept, R-147-73).

THE RULE (km.graph.contract.removal.K3_RULES' page row; the removal core calls it LAST, P-4):
  :func:`pages_rule` runs inside the removal's transaction, after every other rule. It FINDS every page whose CURRENT
  revision cites a removed fact, relation or cluster (:func:`find_citing_pages`, AL-6.3), takes each OFF (the idiom of
  km.synth.regen_pages.retire_page: ``current_rev = 0``, ``embedding = NULL``; every revision KEPT, R-147-73) and
  queues the rebuild of each one whose subject still stands, with the rebuild of every kept subject that lost a fact,
  a relation or a mention (both ends of every removed relation among them, A38.3). The rebuild republishes the page
  from the store (INV.02) or it stays off by its ending (AL-6.1, km.synth.revision.commit_regen). So no page is
  published citing a removed row at any moment (AL-6.2): the facts go and the pages come off in one commit, and a
  draft prepared before the removal and committed after it is dropped by the stale-draft check (AL-6.4).
  THE SAME ENDINGS ON BOTH PLANES (AL-6.7): the SHARED and the PERSONAL policy run the same code; they differ only in
  the store filter and in the queue (a personal store coalesces its jobs within the store:
  km.removal.rules_personal.enqueue_regen, the queue of today's personal delete). A retired personal subject's page is
  already gone with its revisions (km.removal.rules_personal.rule_entities, earlier in the order). The rule deletes no
  page and no revision on either plane (P-5).
  NO LEVER IS READ HERE (CONTRACT-K3 6, AL-6.1): the shared removal itself refuses while
  [graph.pages].withdraw_on_nonpublish is off (km.removal.core), and the personal delete takes cited pages off whatever
  the levers say (A3.7: "a touched page never stays published citing a missing row", whatever RC-1's answer is).

THE FINDER (:func:`find_citing_pages`, AL-6.3): by MG-7's two GIN indexes (contributing_claim_ids,
contributing_relation_ids), never by parsing markdown; a revision written before MG-7 (its relation ids NULL: "not
recorded") is found by the SUBJECT and OBJECT of the dropped relation, which the scope carries. A cited cluster is found
through its facts: a revision's contributing_claim_ids hold every fact of every cluster it rendered, so a cluster that a
removal deleted (all its facts gone) is found by those facts.

THE WITHDRAWAL (:func:`withdraw_pages`): what L2's retirement calls for a retired row's page (AL-2.8) and L9b's rebuild;
it reads no lever (its automatic callers ask [graph.pages].withdraw_on_nonpublish first).

THE COUNT BEFORE THE LEVER (:func:`withdraw_census`, AL-6.9; REV.11): read-only, the pages the RC-1 endings would take
off as the store stands, by class. ``python -m km.synth.removal census`` prints it for the database KM_DATABASE_URL
names, in one READ ONLY transaction (a clone, MIG.12).

Ids and counts only (LANE.09). No model call, no file, no commit.
"""

from __future__ import annotations

import json
import logging
import sys
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from sqlalchemy import Connection, text

from km.common.db import current_plane
from km.graph.contract.fragments import hidden_facts_predicate, standing_predicate
from km.graph.contract.ids import LABEL_RE
from km.graph.contract.levers import GraphLevers
from km.graph.contract.removal import RemovalPolicy, RemovalScope, RuleResult
from km.removal.describe import describe_again
from km.synth.citations import LIVE_DOCUMENT_STATUSES, revision_citations, unresolvable
from km.synth.project import below_off_floor, page_levers, page_standing, slugify

__all__ = [
    "REGEN_LABEL",
    "WITHDRAWN_LABEL",
    "find_citing_pages",
    "pages_read",
    "pages_rule",
    "withdraw_census",
    "withdraw_pages",
]

log = logging.getLogger(__name__)

#: The count and id label of the pages a rule or a call took off.
WITHDRAWN_LABEL = "pages.withdrawn"
#: The id label of the pages, passages and facts that held the removed document's text (km.conversation.store.after_removals).
GONE_LABEL = "sources.gone"
#: The count label of the rebuilds queued: the personal delete's own label (km.removal.rules_personal.REGEN_LABEL), so
#: its result's ``regen_jobs`` keeps its meaning.
REGEN_LABEL = "regen_pages.queued"

#: The finder's arms, each an index-backed condition on the page's CURRENT revision (``r``) or the page (``p``). The
#: clusters arm reads the facts of the named clusters, hidden or not (a page that cited the cluster lists them all).
#: The claims and relations arrays are bound through a scalar subquery (an InitPlan): written as a constant, a document's
#: thousands of ids made the planner price the overlap as nearly free and scan every current revision, comparing the
#: arrays element by element (REVIEW-DEL6 M-2); bound so, each arm is served by migration 0086's GIN index.
_ARMS: Mapping[str, str] = {
    "claims": "r.contributing_claim_ids && (SELECT CAST(:claims AS text[]))",
    "relations": "r.contributing_relation_ids && (SELECT CAST(:rels AS uuid[]))",
    "ends": (
        "r.contributing_relation_ids IS NULL AND p.kind = 'entity'"
        " AND p.entity_id = ANY(CAST(:ends AS uuid[]))"
    ),
    "clusters": (
        "r.contributing_claim_ids && ARRAY(SELECT k.claim_id FROM km.claims k"
        " WHERE k.cluster_id = ANY(CAST(:clusters AS uuid[])))"
    ),
}
_FIND_BASE = (
    "SELECT p.page_id FROM km.pages p"
    " JOIN km.page_revisions r ON r.page_id = p.page_id AND r.rev = p.current_rev"
    " WHERE p.current_rev > 0"
)
#: What held the document's text: its facts, and the pages with ANY stored revision that holds the document's text: it records a fact or relation of the document, of
#: today's reading or of one a teardown deleted (the teardown's audit row lists them), or its relation list was never
#: recorded and its subject is an end of one.
_EVER_SQL = text(
    "WITH torn AS (SELECT ref FROM km.audit_log WHERE ref ->> 'doc_id' = ANY(CAST(:docs AS text[]))"
    " AND action IN ('rerun.teardown', 'reextract.capture', 'reextract.start')),"
    " k AS (SELECT COALESCE(array_agg(x), '{}') AS ids FROM (SELECT unnest(CAST(:claims AS text[])) AS x UNION"
    " SELECT jsonb_array_elements_text(COALESCE(ref -> 'claim_ids', ref -> 'deleted')) FROM torn) c),"
    " e AS (SELECT COALESCE(array_agg(x), '{}') AS ids FROM (SELECT unnest(CAST(:rels AS uuid[])) AS x UNION"
    " SELECT CAST(jsonb_array_elements_text(ref -> 'relation_ids') AS uuid) FROM torn) c)"
    " SELECT page_id::text FROM km.page_revisions WHERE contributing_claim_ids && (SELECT ids FROM k)"
    " UNION SELECT page_id::text FROM km.page_revisions WHERE contributing_relation_ids && (SELECT ids FROM e)"
    " UNION SELECT r.page_id::text FROM km.page_revisions r JOIN km.pages p USING (page_id)"
    " WHERE r.contributing_relation_ids IS NULL AND p.kind = 'entity' AND p.entity_id = ANY(CAST(:ends AS uuid[]))"
    " UNION SELECT jsonb_array_elements_text(ref -> 'pages_withdrawn') FROM torn"
    " UNION SELECT unnest(ids) FROM k"
)


def _ids(values: Iterable[object]) -> list[str]:
    return sorted({str(v) for v in values})


#: The explicit store filter of a PERSONAL statement, bound as ``:s`` (row-level security applies as well under the app
#: role; the personal rules name the store in every statement, km.removal.rules_personal). Not on the corpus plane,
#: whose pages carry no store column.
_IN_SCOPE: Mapping[str, str] = {a: f" AND {a}.store_id = :s" for a in ("p", "e")}


def _scoped(alias: str, personal: bool) -> str:
    return _IN_SCOPE[alias] if personal else ""


def _find(
    conn: Connection,
    *,
    claim_ids: Iterable[str],
    relations: Iterable[tuple[object, object, object]],
    cluster_ids: Iterable[object],
    store: str | None,
) -> tuple[uuid.UUID, ...]:
    claims = _ids(claim_ids)
    rels = list(relations)
    rel_ids = _ids(r[0] for r in rels)
    ends = _ids(e for r in rels for e in (r[1], r[2]))
    clusters = _ids(cluster_ids)
    arms = [
        arm
        for arm, on in (
            ("claims", claims),
            ("relations", rel_ids),
            ("ends", ends),
            ("clusters", clusters),
        )
        if on
    ]
    if not arms:
        return ()
    personal = store is not None
    base = _FIND_BASE + _scoped("p", personal)
    sql = " UNION ".join(f"{base} AND {_ARMS[a]}" for a in arms) + " ORDER BY 1"
    params = {"claims": claims, "rels": rel_ids, "ends": ends, "clusters": clusters, "s": store}
    return tuple(conn.execute(text(sql), params).scalars())


def find_citing_pages(
    conn: Connection,
    *,
    claim_ids: Iterable[str] = (),
    relations: Iterable[tuple[object, object, object]] = (),
    cluster_ids: Iterable[object] = (),
) -> tuple[uuid.UUID, ...]:
    """THE FINDER (AL-6.3; CONTRACT-K3 3.7): the PUBLISHED pages whose CURRENT revision cites one of these facts,
    relations or clusters, sorted. ``relations`` are ``(relation_id, subj_id, obj_id)``, as RemovalScope.relations: a
    revision written before MG-7 is found by the two ends. No markdown parse; reads only. On a personal store row-level
    security confines it to the store in scope (the ids are unique there too)."""
    return _find(
        conn, claim_ids=claim_ids, relations=relations, cluster_ids=cluster_ids, store=None
    )


#: The page subjects among a set that still STAND: not merged away and not stopped by the standing predicate (a
#: 'retired' or 'holder' row gets no rebuild; DESIGN-KG 1.6, 1.2).
_STANDING_SUBJECTS_SQL = (
    "SELECT e.entity_id FROM km.entities e WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
    f" AND e.status <> 'merged' AND e.merged_into IS NULL AND {standing_predicate('e')}"
)

_WITHDRAW_SQL = (
    "UPDATE km.pages p SET current_rev = 0, embedding = NULL"
    " WHERE p.page_id = ANY(CAST(:pages AS uuid[])) AND (p.current_rev <> 0 OR p.embedding IS NOT NULL)"
)


def _withdraw(
    conn: Connection, page_ids: Iterable[object], store: str | None
) -> list[tuple[uuid.UUID, str, uuid.UUID | None, str | None]]:
    """Take the pages off, history kept: ``(page_id, kind, entity_id, topic_slug)`` of each page that WAS on (a page
    already off is left and not reported: idempotent, P-6). The entity pages' M31 locks first, sorted (the lock
    commit_regen takes; a topic page's concept is the scope's own subject, locked by the core)."""
    pages = _ids(page_ids)
    if not pages:
        return []
    personal = store is not None
    p = {"pages": pages, "s": store}
    subjects = conn.execute(
        text(
            "SELECT p.entity_id FROM km.pages p WHERE p.page_id = ANY(CAST(:pages AS uuid[]))"
            " AND p.kind = 'entity' AND p.entity_id IS NOT NULL" + _scoped("p", personal)
        ),
        p,
    ).scalars()
    for e in sorted({str(x) for x in subjects}):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": e})
    rows = conn.execute(
        text(
            _WITHDRAW_SQL
            + _scoped("p", personal)
            + " RETURNING p.page_id, p.kind, p.entity_id, p.topic_slug"
        ),
        p,
    ).all()
    return sorted(((r[0], r[1], r[2], r[3]) for r in rows), key=lambda t: str(t[0]))


def _standing_subjects(
    conn: Connection, entity_ids: Iterable[object], store: str | None
) -> list[str]:
    ids = _ids(entity_ids)
    if not ids:
        return []
    personal = store is not None
    sql = _STANDING_SUBJECTS_SQL + _scoped("e", personal)
    return _ids(conn.execute(text(sql), {"ids": ids, "s": store}).scalars())


def _queue_rebuilds(
    conn: Connection,
    withdrawn: Sequence[tuple[uuid.UUID, str, uuid.UUID | None, str | None]],
    lost: Iterable[object],
    store: str | None,
) -> int:
    """Queue the rebuild of every withdrawn page whose subject stands and of every standing subject in ``lost``: an
    entity page per subject (with the topic page of a concept subject, as every regeneration trigger does) and the
    topic page of every withdrawn topic page. Coalesced against the jobs already queued (in the store, on a personal
    store). Returns the jobs inserted."""
    subjects = _standing_subjects(
        conn, [w[2] for w in withdrawn if w[1] == "entity" and w[2] is not None] + list(lost), store
    )
    slugs = sorted({w[3] for w in withdrawn if w[1] == "topic" and w[3]})
    if store is not None:
        from km.removal.rules_personal import enqueue_regen  # lazy: the personal store's own queue

        nonce = int(conn.execute(text("SELECT nextval('km.regen_rerun_seq')")).scalar_one())
        citing = [(None, "topic", None, s) for s in slugs]
        return enqueue_regen(conn, store, subjects, citing, nonce)
    from km.synth.regen_pages import enqueue_regen_pages, enqueue_topic_regen

    return enqueue_regen_pages(conn, subjects) + enqueue_topic_regen(conn, slugs)


def _plane_store(conn: Connection) -> str | None:
    """The store in scope on a personal-plane connection (the caller's scoped transaction), None on the corpus."""
    if current_plane() != "personal":
        return None
    return str(conn.execute(text("SELECT km.current_store()")).scalar_one())


def _result(
    withdrawn: Sequence[tuple[uuid.UUID, str, uuid.UUID | None, str | None]], queued: int
) -> RuleResult:
    return RuleResult(
        "pages",
        counts={WITHDRAWN_LABEL: len(withdrawn), REGEN_LABEL: queued},
        ids={WITHDRAWN_LABEL: tuple(str(w[0]) for w in withdrawn)},
    )


def withdraw_pages(
    conn: Connection, page_ids: Iterable[object], *, actor: str, reason: str
) -> RuleResult:
    """Take these pages OFF (history kept: the idiom of km.synth.regen_pages.retire_page) and queue the rebuild of each
    whose subject still stands (AL-6.2, AL-2.8; CONTRACT-K3 3.7). Reads NO lever: its automatic callers ask
    [graph.pages].withdraw_on_nonpublish first. Runs in the CALLER's transaction (no commit); idempotent (a page
    already off is not reported). ``actor``: who asks (a printable name, at most 200 characters); ``reason``: a label
    (a table name or ``table.what``, km.graph.contract.ids.LABEL_RE). Neither is written anywhere but the log line;
    the caller's own audit row carries the ids (``ids['pages.withdrawn']``)."""
    if not actor or len(actor) > 200 or not actor.isprintable():
        raise ValueError("actor: a non-empty printable name of at most 200 characters")
    if not LABEL_RE.fullmatch(reason):
        raise ValueError("reason: a label (a table name, or table.what)")
    store = _plane_store(conn)
    withdrawn = _withdraw(conn, page_ids, store)
    queued = _queue_rebuilds(conn, withdrawn, (), store)
    log.info(
        "pages withdrawn: %d (rebuilds queued %d; actor %s, reason %s)",
        len(withdrawn),
        queued,
        actor,
        reason,
    )
    return _result(withdrawn, queued)


def _scope_store(scope: RemovalScope) -> str | None:
    return scope.store if scope.policy is RemovalPolicy.PERSONAL else None


def _pages_of(conn: Connection, entity_ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    """The pages whose subject is one of these: its entity page, and a concept's topic page."""
    if not entity_ids:
        return []
    names = conn.execute(
        text("SELECT canonical_name FROM km.entities WHERE entity_id = ANY(:ids)"),
        {"ids": list(entity_ids)},
    ).scalars()
    return list(
        conn.execute(
            text(
                "SELECT page_id FROM km.pages WHERE entity_id = ANY(:ids)"
                " OR (kind = 'topic' AND topic_slug = ANY(:slugs))"
            ),
            {"ids": list(entity_ids), "slugs": sorted({slugify(n) for n in names})},
        ).scalars()
    )


def pages_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """THE PAGE RULE (K3_RULES; module docstring): every page whose current revision cites a removed fact, relation or
    cluster comes off, and the rebuilds are queued. LAST in the removal's order (P-4). Both policies.

    The scope's ``cluster_ids`` are the clusters the removal TOUCHED, most of them recomputed and kept (a page that cites
    one of those cites a row that is still there, and its subject's rebuild is queued as a kept subject's). A cluster
    the removal DELETED had every fact removed (the clusters rule deletes only an empty cluster), and a revision that
    rendered it lists those facts: the facts' arm finds it. So the touched clusters are not asked of the finder."""
    store = _scope_store(scope)
    found = _find(
        conn, claim_ids=scope.claim_ids, relations=scope.relations, cluster_ids=(), store=store
    )
    # R-147-193: the descriptions the documents gave go too, and the pages that were written from them
    described = describe_again(conn, scope.doc_ids, actor=scope.actor)
    theirs = _pages_of(conn, described)
    withdrawn = _withdraw(conn, (*found, *theirs), store)
    queued = _queue_rebuilds(conn, withdrawn, (*scope.entity_ids, *described), store)
    ever = conn.execute(
        _EVER_SQL,
        {
            "docs": _ids(scope.doc_ids),
            "claims": _ids(scope.claim_ids),
            "rels": _ids(r[0] for r in scope.relations),
            "ends": _ids(e for r in scope.relations for e in r[1:]),
        },
    ).scalars()
    res = _result(withdrawn, queued)
    return replace(
        res, ids={**res.ids, GONE_LABEL: tuple(_ids((*ever, *theirs, *scope.chunk_ids)))}
    )


def pages_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """P-8, the proof of the rule for ``scope`` (read only; 0 everywhere after the rule):
    pages.citing     published pages whose current revision still cites a removed fact, relation or cluster;
    pages.dangling   published entity pages of the scope's subjects whose current revision cites a row that does not
                     resolve (W11-DEL A3.7's DANGLING KEY; km.synth.citations);
    regen_pages.missing  standing subjects of the scope with no regeneration job in the store (queued, or run since)."""
    store = _scope_store(scope)
    personal = store is not None
    citing = _find(
        conn, claim_ids=scope.claim_ids, relations=scope.relations, cluster_ids=(), store=store
    )
    subjects = _standing_subjects(conn, scope.entity_ids, store)
    dangling = 0
    if scope.entity_ids:
        pages = conn.execute(
            text(
                "SELECT p.page_id, p.current_rev FROM km.pages p WHERE p.kind = 'entity' AND p.current_rev > 0"
                " AND p.entity_id = ANY(CAST(:ids AS uuid[]))" + _scoped("p", personal)
            ),
            {"ids": _ids(scope.entity_ids), "s": store},
        ).all()
        dangling = sum(
            1 for pg, rev in pages if unresolvable(conn, revision_citations(conn, pg, rev))
        )
    missing = 0
    if subjects:
        jobs_in_scope = " AND j.store_id = :s" if personal else ""
        missing = int(
            conn.execute(
                text(
                    "SELECT count(*) FROM unnest(CAST(:t AS text[])) AS t(e) WHERE NOT EXISTS (SELECT 1 FROM km.jobs j"
                    " WHERE j.stage = 'regen_pages' AND j.payload ->> 'entity_id' = t.e"
                    + jobs_in_scope
                    + ")"
                ),
                {"t": subjects, "s": store},
            ).scalar_one()
        )
    return {"pages.citing": len(citing), "pages.dangling": dangling, "regen_pages.missing": missing}


# =====================================================================================================================
# AL-6.9: the count before the lever goes on (REV.11), read-only
# =====================================================================================================================

_PUBLISHED_SQL = "SELECT p.page_id, p.kind, p.entity_id FROM km.pages p WHERE p.current_rev > 0 ORDER BY p.page_id"
#: A published page whose CURRENT revision cites a row that does not resolve (km.synth.citations' rule, set-based):
#: its recorded facts and relations, and (``:markers``) the cluster, claim and relation markers of its markdown.
_DANGLING_SQL = (
    "SELECT p.page_id FROM km.pages p JOIN km.page_revisions r ON r.page_id = p.page_id AND r.rev = p.current_rev"
    " WHERE p.current_rev > 0 AND ("
    " EXISTS (SELECT 1 FROM unnest(r.contributing_claim_ids) AS x(id) LEFT JOIN km.claims c ON c.claim_id = x.id"
    " LEFT JOIN km.documents d ON d.doc_id = c.doc_id"
    f" WHERE c.claim_id IS NULL OR {hidden_facts_predicate('c')} OR NOT (d.status::text = ANY(CAST(:live AS text[]))))"
    " OR EXISTS (SELECT 1 FROM unnest(COALESCE(r.contributing_relation_ids, '{}')) AS y(id)"
    " LEFT JOIN km.relations rl ON rl.relation_id = y.id LEFT JOIN km.documents d ON d.doc_id = rl.doc_id"
    " WHERE rl.relation_id IS NULL OR NOT (d.status::text = ANY(CAST(:live AS text[]))))"
    " OR (:markers AND EXISTS (SELECT 1 FROM regexp_matches(r.markdown,"
    " '\\[\\[(c|rel):([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\\]\\]', 'g') AS m(g)"
    " WHERE (m.g[1] = 'c' AND NOT EXISTS (SELECT 1 FROM km.clusters k WHERE k.cluster_id = CAST(m.g[2] AS uuid)))"
    " OR (m.g[1] = 'rel' AND NOT EXISTS (SELECT 1 FROM km.relations q WHERE q.relation_id = CAST(m.g[2] AS uuid)))))"
    " OR (:markers AND EXISTS (SELECT 1 FROM regexp_matches(r.markdown, '\\[\\[claim:([0-9a-f]{8,64})\\]\\]', 'g')"
    " AS n(g) WHERE NOT EXISTS (SELECT 1 FROM km.claims kc WHERE kc.claim_id = n.g[1]))))"
    " ORDER BY 1"
)
_BATCH = 1000


def withdraw_census(
    conn: Connection, toml: Mapping[str, Any], *, markers: bool = True
) -> dict[str, int]:
    """AL-6.9 (REV.11, before [graph.pages].withdraw_on_nonpublish goes on, on a CLONE): the published pages the RC-1
    endings would take off as the store stands, under ``toml``'s levers. READ ONLY; counts only.

      pages.published     published pages (current_rev > 0);
      pages.dangling      their current revision cites a row that does not resolve: a removal that touches the page
                          takes it off at once, and its next non-publishing ending does (``markers``: the markdown's
                          cluster, claim and relation markers are read too, a regular-expression scan of every
                          published revision);
      pages.below_floor   entity pages under the floor that applies (``floor``: 1 = today's provisional floor, while
                          [graph].enabled is off; 2 = the minimum-fact and
                          minimum-passage floor; 3 = page standing): their next regeneration takes them off;
      pages.no_subject    entity pages whose subject is merged away, gone, 'retired' or 'holder' (their regeneration
                          ends page_input_missing, which retires them today already);
      pages.would_withdraw  the union of the three."""
    levers: GraphLevers = page_levers(toml)
    published = conn.execute(text(_PUBLISHED_SQL)).all()
    entity_pages = {r[2]: r[0] for r in published if r[1] == "entity" and r[2] is not None}
    dangling = set(
        conn.execute(
            text(_DANGLING_SQL), {"live": list(LIVE_DOCUMENT_STATUSES), "markers": markers}
        ).scalars()
    )
    below: set[uuid.UUID] = set()
    no_subject: set[uuid.UUID] = set()
    ids = sorted(entity_pages, key=str)
    floor_kind = 1 if not levers.enabled else (3 if levers.pages_standing == "on" else 2)
    synth = toml.get("synth") if isinstance(toml.get("synth"), Mapping) else {}
    provisional_floor = int((synth or {}).get("provisional_page_min_claims", 3))
    for i in range(0, len(ids), _BATCH):
        chunk = ids[i : i + _BATCH]
        rows = conn.execute(
            text(
                "SELECT e.entity_id, e.status, e.claim_count, e.merged_into, e.standing FROM km.entities e"
                " WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": [str(e) for e in chunk]},
        ).all()
        seen = {r[0]: r for r in rows}
        standing_ok = set(_standing_subjects(conn, chunk, None))
        live = []
        for e in chunk:
            r = seen.get(e)
            if r is None or r[1] == "merged" or r[3] is not None or str(e) not in standing_ok:
                no_subject.add(entity_pages[e])
            else:
                live.append(e)
        if floor_kind == 1:
            if provisional_floor > 0:
                below.update(
                    entity_pages[e]
                    for e in live
                    if seen[e][1] == "provisional" and int(seen[e][2]) < provisional_floor
                )
        elif floor_kind == 2:
            floored = below_off_floor(conn, live, levers=levers)
            below.update(entity_pages[e] for e in live if e in floored)
        else:
            standing = page_standing(conn, live, levers=levers, show_machine=False)
            below.update(entity_pages[e] for e in live if not standing.get(e))
    return {
        "pages.published": len(published),
        "pages.dangling": len(dangling),
        "pages.below_floor": len(below),
        "pages.no_subject": len(no_subject),
        "pages.would_withdraw": len(dangling | below | no_subject),
        "floor": floor_kind,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m km.synth.removal census [--no-markers]``: :func:`withdraw_census` for the database KM_DATABASE_URL
    names and the km.toml the process loads, in ONE READ ONLY transaction; prints one JSON line (counts and the
    database's name only). Exit 0, or 2 on a usage error."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "census" or set(args[1:]) - {"--no-markers"}:
        print("usage: python -m km.synth.removal census [--no-markers]", file=sys.stderr)
        return 2
    from km.common.config import load_config
    from km.common.db import get_engine

    cfg = load_config()
    with get_engine().connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        db = conn.execute(text("SELECT current_database()")).scalar_one()
        counts = withdraw_census(conn, cfg.toml, markers="--no-markers" not in args)
    print(json.dumps({"database": db, **counts}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
