"""The card's KNOWN-GOOD made by the PRODUCT: the removal core of main (src/km/removal/), called through its public
entry on the card's synthetic store (CARD-OI1148 r1 section 5; REVIEW-DEL8-card L-1 "the known-good is a reading").

``km.removal.core.remove_documents`` refuses while a SHARED rule is PENDING (P-2). On main the rules of the tables a
K3 lane writes were not merged (lanes L2, L3a, L3b, L5, L6, L9b). So the plan the proof passes is the registry's whole
SHARED plan in its order with, for a PENDING row ONLY, the card's STAND-IN below: one function a table, written from
that table's line of ``km.graph.contract.removal.K3_RULES`` (and CONTRACT-K3 3.5 for the retirement writer). The
moment a lane's module imports, its own rule is in the plan and the stand-in is not used. A read that only a stand-in
exercises proves the CARD's reading of the contract line, not a product rule: ``standin_tables`` names them and the
proof prints which reads those are. From main 1392d6e19 no SHARED row is PENDING: the plan is the product's own and no
stand-in runs (the stand-ins stay for a tree that has one pending again). The request carries the admin's confirmation,
its two counts and its id-set digest (:func:`confirmation`, OI-1260).

The core COMMITS one transaction a document, so this leg seeds committed rows. It is therefore refused on any database
that is not a lane database (``km_test_...``; never a clone, never production) and on a store that already holds a
document; it removes what it seeded and proves the store is back at its baseline (per-table row counts).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import NullPool

from km.graph.contract.removal import RETIRE_SET_LABEL
from km.removal import census, core, files, preview
from km.removal.contract import (
    AUDIT_ACTION_REMOVE,
    Act,
    AuditRecord,
    BatchResult,
    Policy,
    RemovalScope,
    RuleResult,
    relation_ids,
)
from w11del.expect import Contract
from w11del.snapshot import AUDIT_IGNORED, read_entities, retirement_set
from w11del.sweep import live_schema, pk_expr, qident

LANE_DB = re.compile(r"^km_test_[a-z0-9_]+$")
#: the tables of migrations 0081 .. 0088: no test of the suite commits a row to them, so their planner statistics
#: on a lane database are the proof's to leave as it found them
GRAPH_TABLES = (
    "entity_mentions",
    "admission_ledger",
    "link_candidates",
    "link_decisions",
    "entity_distinct",
    "property_categories",
    "property_map",
    "property_links",
    "conflict_acts",
    "graph_replay_log",
)
ACTOR = "admin:w11del-proof"
#: the levers a shared removal needs, ON (the repository ships them off; km.toml is never edited)
LEVERS_ON: Mapping[str, Any] = {
    "removal": {"enabled": True, "max_batch": 10, "lock_timeout_s": 5, "retire_unevidenced": True},
    "graph": {"pages": {"withdraw_on_nonpublish": True}},
}


# =====================================================================================================================
# THE STAND-IN RULES (SHARED only), one a PENDING table, each from its K3_RULES line
# =====================================================================================================================
def _p(scope: RemovalScope) -> dict[str, Any]:
    return {
        "docs": list(scope.doc_ids),
        "chunks": list(scope.chunk_ids),
        "claims": list(scope.claim_ids),
        "rels": list(relation_ids(scope)),
        "clusters": list(scope.cluster_ids),
        "lost": list(scope.entity_ids),
        "tensions": list(scope.tension_ids),
    }


def _n(conn: Connection, sql: str, p: Mapping[str, Any]) -> int:
    return max(0, int(conn.execute(text(sql), dict(p)).rowcount or 0))


def mentions_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """entity_mentions: rows of the document's chunks deleted (they go with the chunk; R-147-71)."""
    n = _n(
        conn,
        "DELETE FROM km.entity_mentions WHERE chunk_id = ANY(:chunks) OR doc_id = ANY(:docs)",
        _p(scope),
    )
    return RuleResult("entity_mentions", counts={"entity_mentions": n})


def candidates_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """link_candidates: rows whose evidence is all gone deleted; rows with some left re-hashed over what is left."""
    p = _p(scope)
    gone = _n(
        conn,
        "DELETE FROM km.link_candidates WHERE evidence_chunk_ids && :chunks AND evidence_chunk_ids <@ :chunks",
        p,
    )
    left = _n(
        conn,
        "UPDATE km.link_candidates c SET evidence_chunk_ids = ARRAY(SELECT x FROM unnest(c.evidence_chunk_ids) x"
        " WHERE NOT (x = ANY(:chunks))), evidence = jsonb_build_object('chunk_ids', (SELECT coalesce(jsonb_agg(x), '[]')"
        " FROM unnest(c.evidence_chunk_ids) x WHERE NOT (x = ANY(:chunks)))),"
        " evidence_hash = md5(c.evidence_hash), updated_at = now() WHERE c.evidence_chunk_ids && :chunks",
        p,
    )
    return RuleResult(
        "link_candidates", counts={"link_candidates": gone, "link_candidates.rehashed": left}
    )


def replay_log_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """graph_replay_log: the document's rows deleted."""
    n = _n(conn, "DELETE FROM km.graph_replay_log WHERE doc_id = ANY(:docs)", _p(scope))
    return RuleResult("graph_replay_log", counts={"graph_replay_log": n})


def retire_entities(conn: Connection, entity_ids: Sequence[str], *, reason: str) -> list[str]:
    """The retirement writer's stand-in (CONTRACT-K3 3.5 retire_entities; K3_RULES entities.standing and
    admission_ledger): each given row with no fact and no relation left is RETIRED, never deleted; its alias rows, its
    vector and its page go; a new ledger row records it with a before-image of ids and counts; a before-image vector
    of its ledger rows is NULLed (REM-1). Returns the rows it retired."""
    ids = sorted({str(e) for e in entity_ids})
    if not ids:
        return []
    done = [
        str(r[0])
        for r in conn.execute(
            text(
                "UPDATE km.entities e SET standing = 'retired', description_embedding = NULL, identifiers = '{}'::jsonb"
                " WHERE e.entity_id = ANY(CAST(:e AS uuid[])) AND e.standing IS DISTINCT FROM 'retired'"
                " AND NOT EXISTS (SELECT 1 FROM km.claims c WHERE c.entity_id = e.entity_id)"
                " AND NOT EXISTS (SELECT 1 FROM km.relations r WHERE r.subj_id = e.entity_id OR r.obj_id = e.entity_id)"
                " RETURNING e.entity_id"
            ),
            {"e": ids},
        )
    ]
    if not done:
        return []
    b = {"e": done, "reason": reason}
    conn.execute(
        text(
            "INSERT INTO km.admission_ledger (entity_id, name_key, language, verdict, cell, version, before_image)"
            " SELECT e.entity_id, 'retired', 'und', 'retired', 'other', 'w11del-standin', jsonb_build_object("
            " 'aliases', (SELECT count(*) FROM km.entity_aliases a WHERE a.entity_id = e.entity_id))"
            " FROM km.entities e WHERE e.entity_id = ANY(CAST(:e AS uuid[]))"
        ),
        b,
    )
    conn.execute(
        text(
            "UPDATE km.admission_ledger SET before_vector = NULL WHERE entity_id = ANY(CAST(:e AS uuid[]))"
        ),
        b,
    )
    conn.execute(text("DELETE FROM km.entity_aliases WHERE entity_id = ANY(CAST(:e AS uuid[]))"), b)
    conn.execute(
        text(
            "UPDATE km.pages SET current_rev = 0, embedding = NULL WHERE entity_id = ANY(CAST(:e AS uuid[]))"
        ),
        b,
    )
    return sorted(done)


def unevidenced(conn: Connection, judged: Sequence[str]) -> list[str]:
    """The judged rows the store leaves with no fact and no relation, AL-2.2's closure applied (the card's own
    function, w11del.snapshot:retirement_set, on the store as it stands)."""
    rows = read_entities(
        conn, [], [str(e) for e in judged], Contract({"retirement": {"column": "standing"}})
    )
    return sorted(retirement_set(rows, [str(e) for e in judged], seed_exempt=True))


def standing_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """entities.standing: recomputed for every row that lost evidence; no fact and no relation left -> RETIRED."""
    done = retire_entities(conn, unevidenced(conn, scope.entity_ids), reason="removal")
    return RuleResult(
        "entities",
        counts={"entities.retired": len(done)},
        ids={RETIRE_SET_LABEL: tuple(done)},
    )


def admission_ledger_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """admission_ledger: kept (a RECORD); the retirement's row is written by the retirement writer above."""
    return RuleResult("admission_ledger")


def decisions_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """link_decisions: kept (REM-1); evidence gone -> EVIDENCE-LOST."""
    n = _n(
        conn,
        "UPDATE km.link_decisions SET evidence_lost_at = now() WHERE evidence_lost_at IS NULL"
        " AND evidence_chunk_ids && :chunks AND evidence_chunk_ids <@ :chunks",
        _p(scope),
    )
    return RuleResult("link_decisions", counts={"link_decisions.evidence_lost": n})


def distinct_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """entity_distinct: kept (REM-1); a MACHINE row grounded only in the document -> EVIDENCE-LOST; a PERSON's
    row keeps blocking (INV.03)."""
    n = _n(
        conn,
        "UPDATE km.entity_distinct SET evidence_lost_at = now() WHERE evidence_lost_at IS NULL"
        " AND source <> 'person' AND evidence_chunk_ids && :chunks AND evidence_chunk_ids <@ :chunks",
        _p(scope),
    )
    return RuleResult("entity_distinct", counts={"entity_distinct.evidence_lost": n})


def property_links_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """property_links: a link whose evidence is all gone is deleted; one with evidence left keeps what is left."""
    p = _p(scope)
    gone = _n(
        conn,
        "DELETE FROM km.property_links WHERE actor = 'machine' AND evidence_chunk_ids && :chunks"
        " AND evidence_chunk_ids <@ :chunks",
        p,
    )
    left = _n(
        conn,
        "UPDATE km.property_links l SET evidence_chunk_ids = ARRAY(SELECT x FROM unnest(l.evidence_chunk_ids) x"
        " WHERE NOT (x = ANY(:chunks))) WHERE l.evidence_chunk_ids && :chunks",
        p,
    )
    return RuleResult(
        "property_links", counts={"property_links": gone, "property_links.narrowed": left}
    )


def conflicts_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """tensions: never deleted; with the conflict acts OFF a removed pole is flagged needs_reeval, as today."""
    n = _n(
        conn,
        "UPDATE km.tensions SET needs_reeval = true WHERE tension_id = ANY(:tensions) AND NOT needs_reeval",
        _p(scope),
    )
    return RuleResult("tensions", counts={"tensions.flagged": n})


def pages_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    """pages: every CURRENT page citing a removed fact, relation or cluster is unpublished and re-queued (R-147-77);
    old revisions kept (R-147-73). The page is found by the markers and the contributing lists of its current
    revision; the rebuild job's payload names no removed id."""
    p = _p(scope)
    ids = [str(x) for x in (*p["rels"], *p["clusters"])]
    off = [
        str(r[0])
        for r in conn.execute(
            text(
                "UPDATE km.pages pg SET current_rev = 0, embedding = NULL FROM km.page_revisions r"
                " WHERE r.page_id = pg.page_id AND r.rev = pg.current_rev AND pg.current_rev > 0 AND ("
                " r.contributing_claim_ids && CAST(:claims AS text[])"
                " OR coalesce(r.contributing_relation_ids, '{}') && CAST(:rels AS uuid[])"
                " OR EXISTS (SELECT 1 FROM regexp_matches(r.markdown, '\\[\\[[a-z]+:([0-9a-f-]{36,64})\\]\\]', 'g') m"
                "   WHERE m[1] = ANY(CAST(:marks AS text[])))) RETURNING pg.page_id"
            ),
            {"claims": p["claims"], "rels": p["rels"], "marks": [*p["claims"], *ids]},
        )
    ]
    for page in off:
        conn.execute(
            text(
                "INSERT INTO km.jobs (stage, status, payload) VALUES ('regen_pages', 'queued', CAST(:pl AS jsonb))"
                " ON CONFLICT DO NOTHING"
            ),
            {"pl": json.dumps({"reason": "removal", "page_id": page})},
        )
    return RuleResult("pages", counts={"pages.withdrawn": len(off), "pages.queued": len(off)})


STANDINS = {
    "entity_mentions": mentions_rule,
    "link_candidates": candidates_rule,
    "graph_replay_log": replay_log_rule,
    "entities": standing_rule,
    "admission_ledger": admission_ledger_rule,
    "link_decisions": decisions_rule,
    "entity_distinct": distinct_rule,
    "property_links": property_links_rule,
    "tensions": conflicts_rule,
    "pages": pages_rule,
}
#: the reads that only a stand-in rule exercises on the proof's store (the card's reading of a contract line)
STANDIN_READS = {
    "entity_mentions": ("TBL.entity_mentions", "REM.entity_mentions", "REMC.entity_mentions"),
    "link_candidates": ("TBL.link_candidates",),
    "graph_replay_log": ("TBL.graph_replay_log",),
    "entities": (
        "RET.1",
        "RET.2",
        "RET.3",
        "RET.4",
        "RET.5",
        "RET.7",
        "REMC.entities",
        "REM.entity_aliases",
    ),
    "admission_ledger": ("RET.8", "TBL.admission_ledger", "TBL.admission_ledger.scrub"),
    "link_decisions": ("TBL.link_decisions",),
    "entity_distinct": ("TBL.entity_distinct",),
    "property_links": ("TBL.property_links",),
    "tensions": ("TEN.1", "TEN.2", "REMC.tensions", "TBL.conflict_acts"),
    "pages": ("PAGE.1", "PAGE.2", "PAGE.3", "PAGE.4", "REMC.pages", "TBL.page_revisions.current"),
}


def standin_plan() -> tuple[tuple[census.PlannedRule, ...], tuple[str, ...]]:
    """The registry's SHARED plan with the card's stand-in on every PENDING row, and the tables that got one. A
    PENDING row the card has no stand-in for is left PENDING: the core then refuses, naming it."""
    plan: list[census.PlannedRule] = []
    stood: list[str] = []
    for p in census.plan(Policy.SHARED):
        if p.fn is None and p.table in STANDINS:
            plan.append(replace(p, fn=STANDINS[p.table]))
            stood.append(p.table)
        else:
            plan.append(p)
    return tuple(plan), tuple(sorted(stood))


# =====================================================================================================================
# THE REMOVAL, through the product's public entry (committed), and inside a caller's transaction
# =====================================================================================================================
def confirmation(engine: Engine, doc_ids: Sequence[uuid.UUID]) -> preview.Confirmation:
    """What an admin confirms (OI-1260, main 1392d6e19): the preview's two counts AND its id-set digest, read in one
    READ ONLY transaction exactly as the route and `km documents remove --expect-digest` send them back. The core then
    checks the request against them before its locks and each document's unit again under them
    (Outcome.CHANGED_SINCE_CONFIRMED otherwise), so the known-good passes through that check."""
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        seen = preview.confirmation_of(preview.preview(conn, doc_ids))
    if seen.digest is None or not re.fullmatch(r"[0-9a-f]{64}", seen.digest):
        raise RuntimeError("the preview carried no id-set digest (OI-1260)")
    return seen


def remove(engine: Engine, doc_ids: Sequence[str], roots: Mapping[str, Path]) -> BatchResult:
    """``km.removal.core.remove_documents`` on the proof's store: explicit file roots of its own (a database that is
    not production's never removes in production's trees), the levers ON, the runaway captures' root named as the
    proof's own derived tree (the core refuses a capture writer that writes elsewhere)."""
    fr = files.FileRoots.checked(roots["raw"], roots["derived"], roots["intake"])
    plan, _stood = standin_plan()
    ids = [uuid.UUID(d) for d in doc_ids]
    key = "KM_RUNAWAY_CAPTURE_DIR"
    old = os.environ.get(key)
    os.environ[key] = str(fr.derived / files.RUNAWAY_TREE)
    try:
        return core.remove_documents(
            engine,
            ids,
            actor=ACTOR,
            toml=LEVERS_ON,
            roots=fr,
            confirm=confirmation(engine, ids),
            rules=plan,
        )
    finally:
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old


def problems_of(res: BatchResult, want_docs: int) -> list[str]:
    """What kept the core's own removal from being the known-good (class words and counts only)."""
    out: list[str] = []
    if res.refused is not None:
        return [
            f"the core refused the request: {res.refused.value} ({len(res.refused_detail)} named)"
        ]
    by = dict(res.by_outcome())
    done = by.get("removed", 0) + by.get("removed_with_parent", 0)
    if done != want_docs or len(res.documents) != want_docs:
        why = sorted({d.reason for d in res.documents if d.reason})
        out.append(
            f"the core removed {done} of {want_docs} documents: outcomes {sorted(by.items())} reasons {why}"
        )
    unfinished = sum(1 for d in res.documents if d.files is None or not d.files.finished)
    if unfinished:
        out.append(f"the core left {unfinished} file steps unfinished")
    return out


def inline_removal(conn: Connection, doc_ids: Sequence[str], *, act: Act = Act.REMOVAL) -> None:
    """The product's RULES on the caller's connection, uncommitted (the proof's rolled-back worlds): for each given
    document and the attachment children that go with it (children first), ``core.build_scope`` and
    ``core.apply_rules`` over the same plan, then the one audit row a document in the core's own record shape. The
    file step is not run here (it needs a committed removal): those worlds remove their files by the card's hand."""
    plan, _stood = standin_plan()
    for d in doc_ids:
        root = uuid.UUID(d)
        unit = preview.attachment_unit(conn, root)
        shas = {
            r[0]: str(r[1])
            for r in conn.execute(
                text("SELECT doc_id, sha256 FROM km.documents WHERE doc_id = ANY(:u)"),
                {"u": list(unit)},
            )
        }
        for one in unit:
            scope = core.build_scope(
                conn, act=act, policy=Policy.SHARED, store=None, doc_ids=[one], actor=ACTOR
            )
            run = core.apply_rules(conn, scope, plan)
            record = AuditRecord(
                actor=ACTOR,
                doc_id=one,
                sha256=shas[one],
                act=act,
                counts=run.total.counts,
                ids=run.total.ids,
                parent=root if one != root else None,
                files_pending=False,
            )
            conn.execute(
                text(
                    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"
                ),
                {
                    "a": ACTOR,
                    "ac": AUDIT_ACTION_REMOVE,
                    "r": json.dumps(record.ref(), sort_keys=True),
                },
            )


def true_clusters_and_counts(
    conn: Connection, judged: Sequence[str], touched_clusters: Sequence[str]
) -> None:
    """The touched clusters and the judged things' stored fact counts made true again (an emptied cluster goes)."""
    conn.execute(
        text(
            "DELETE FROM km.clusters k WHERE k.cluster_id = ANY(CAST(:k AS uuid[]))"
            " AND NOT EXISTS (SELECT 1 FROM km.claims c WHERE c.cluster_id = k.cluster_id)"
        ),
        {"k": list(touched_clusters)},
    )
    conn.execute(
        text(
            "UPDATE km.clusters k SET member_count = (SELECT count(*) FROM km.claims c WHERE c.cluster_id = k.cluster_id),"
            " primary_claim_id = (SELECT min(c.claim_id) FROM km.claims c WHERE c.cluster_id = k.cluster_id)"
            " WHERE k.cluster_id = ANY(CAST(:k AS uuid[]))"
        ),
        {"k": list(touched_clusters)},
    )
    conn.execute(
        text(
            "UPDATE km.entities e SET claim_count = (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id)"
            " WHERE e.entity_id = ANY(CAST(:e AS uuid[]))"
        ),
        {"e": list(judged)},
    )


def reference_sweep(
    conn: Connection, judged: Sequence[str], touched_clusters: Sequence[str]
) -> None:
    """LEG B's REMEDY, the stand-in of the repair sweep (CONTRACT-K3 3.5 sweep_unevidenced; the page rule): clusters
    and counts made true, the unevidenced things retired by the same writer, every page that cites a missing row
    taken off, the open items naming a gone row machine-closed."""
    true_clusters_and_counts(conn, judged, touched_clusters)
    retired = retire_entities(conn, unevidenced(conn, judged), reason="sweep")
    conn.execute(
        text(
            "UPDATE km.pages pg SET current_rev = 0, embedding = NULL FROM km.page_revisions r"
            " WHERE r.page_id = pg.page_id AND r.rev = pg.current_rev AND pg.current_rev > 0 AND ("
            " EXISTS (SELECT 1 FROM unnest(r.contributing_claim_ids) u(c) WHERE NOT EXISTS"
            "   (SELECT 1 FROM km.claims k WHERE k.claim_id = u.c))"
            " OR EXISTS (SELECT 1 FROM regexp_matches(r.markdown, '\\[\\[rel:([0-9a-f-]{36})\\]\\]', 'g') m"
            "   WHERE NOT EXISTS (SELECT 1 FROM km.relations k WHERE CAST(k.relation_id AS text) = m[1]))"
            " OR EXISTS (SELECT 1 FROM regexp_matches(r.markdown, '\\[\\[c:([0-9a-f-]{36})\\]\\]', 'g') m"
            "   WHERE NOT EXISTS (SELECT 1 FROM km.clusters k WHERE CAST(k.cluster_id AS text) = m[1])))"
        )
    )
    conn.execute(
        text(
            "UPDATE km.review_items ri SET status = 'auto_resolved', decided_by = 'system:sweep', decided_at = now()"
            " WHERE ri.status = 'open' AND EXISTS (SELECT 1 FROM jsonb_path_query(ri.ref, 'strict $.**') v"
            " WHERE jsonb_typeof(v) = 'string' AND ((v #>> '{}') = ANY(CAST(:e AS text[]))"
            "   OR ((v #>> '{}') ~ '^[0-9a-f]{64}$' AND NOT EXISTS (SELECT 1 FROM km.claims c WHERE c.claim_id = (v #>> '{}')))))"
        ),
        {"e": retired},
    )


# =====================================================================================================================
# the store's baseline, and the way back to it
# =====================================================================================================================
def guard(conn: Connection) -> str:
    """The committed leg's database: a lane database that holds no document. Returns its name; raises SystemExit."""
    db = str(conn.execute(text("SELECT current_database()")).scalar_one())
    if not LANE_DB.match(db):
        raise SystemExit(
            f"w11del proof: refused on {db!r}: the proof commits its synthetic store (a lane database only)"
        )
    if int(conn.execute(text("SELECT count(*) FROM km.documents")).scalar_one()):
        raise SystemExit(
            "w11del proof: refused: the lane database holds documents (the proof needs an empty store)"
        )
    if int(
        conn.execute(
            text(
                "SELECT count(*) FROM km.audit_log WHERE NOT (action = ANY(CAST(:ign AS text[])))"
            ),
            {"ign": list(AUDIT_IGNORED)},
        ).scalar_one()
    ):
        # the audit read counts every row of the log but a login's (AUDIT_IGNORED, m-6: a gate's suite leaves login rows,
        # and the purge keeps the rows a table held at the baseline): any other row would move the printed counts
        raise SystemExit(
            "w11del proof: refused: the lane database holds audit rows other than logins (the proof's counts are"
            " byte-identical only from a log that holds none: remove them first)"
        )
    return db


def table_counts(conn: Connection) -> dict[str, int]:
    return {
        t: int(conn.execute(text(f"SELECT count(*) FROM km.{qident(t)}")).scalar_one())
        for t in sorted(live_schema(conn))
    }


def hold_statistics(engine: Engine) -> Connection:
    """A connection that holds SHARE UPDATE EXCLUSIVE on every table of the schema until :func:`purge` ends it.

    WHY: while the synthetic store is COMMITTED, autovacuum may ANALYZE a table and leave planner statistics of the
    synthetic rows behind; TRUNCATE does not remove them, and a later plan on the empty table is then made from them
    (found by the lane gate: an index test of another lane read another plan). The lock conflicts with ANALYZE and
    VACUUM and with nothing the removal core or the card's reads take; autovacuum skips a table it cannot lock."""
    # its own engine: the product's pool is small, and this connection is held for the whole committed world
    conn = create_engine(engine.url, poolclass=NullPool).connect()
    conn.begin()
    names = sorted(live_schema(conn))
    conn.execute(
        text(
            "LOCK TABLE "
            + ", ".join(f"km.{qident(t)}" for t in names)
            + " IN SHARE UPDATE EXCLUSIVE MODE"
        )
    )
    return conn


def table_keys(conn: Connection, counts: Mapping[str, int]) -> dict[str, list[str]]:
    """The key hash of every row of the tables that are NOT empty at the baseline (a lane database a gate has run on
    keeps a few rows of the suite's own: an audit row, health events): the purge leaves exactly these."""
    schema = live_schema(conn)
    return {
        t: [
            str(r[0])
            for r in conn.execute(text(f"SELECT md5({pk_expr(schema[t])}) FROM km.{qident(t)} t"))
        ]
        for t, n in sorted(counts.items())
        if n and schema[t].pk and t not in ("config", "schema_migrations")
    }


def purge(
    engine: Engine,
    baseline: Mapping[str, int],
    hold: Connection | None = None,
    keys: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """Remove the synthetic store: every table that was EMPTY at the baseline and holds rows now is truncated (one
    statement); a table that held rows at the baseline loses the rows that were not there (``keys``: the baseline's
    key hashes). On the connection that holds the statistics lock when one is given (no window between its release
    and the truncation). Returns the tables whose row count still differs from the baseline (none = the store is
    back)."""
    conn = hold if hold is not None else engine.connect()
    try:
        now = table_counts(conn)
        grown = [t for t, n in now.items() if n and baseline.get(t, 0) == 0]
        if grown:
            # every table that was empty goes into the one statement (a foreign key needs its referrers beside it)
            empty = [t for t in now if baseline.get(t, 0) == 0]
            conn.execute(text("TRUNCATE " + ", ".join(f"km.{qident(t)}" for t in empty)))
        schema = live_schema(conn)
        for t, kept in sorted((keys or {}).items()):
            if now.get(t, 0) > baseline.get(t, 0):
                conn.execute(
                    text(
                        f"DELETE FROM km.{qident(t)} t WHERE NOT (md5({pk_expr(schema[t])}) = ANY(CAST(:k AS text[])))"
                    ),
                    {"k": list(kept)},
                )
        conn.commit()
    finally:
        conn.close()
    with engine.connect() as check:
        after = table_counts(check)
        check.rollback()
    return sorted(t for t in after if after[t] != baseline.get(t, 0))


def statistics_of(conn: Connection, tables: Sequence[str]) -> int:
    """How many column statistics the planner holds for the given tables (a state a row count does not show)."""
    return int(
        conn.execute(
            text(
                "SELECT count(*) FROM pg_stats WHERE schemaname = 'km' AND tablename = ANY(CAST(:t AS text[]))"
            ),
            {"t": list(tables)},
        ).scalar_one()
    )
