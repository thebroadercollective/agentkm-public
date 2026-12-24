"""The BEFORE reading of the OI-1148 card: the scope of an act, read from the store before the act runs.

A snapshot holds ids, counts and hashes only (never text, never a vector): the documents of the act with their
attachment children (CD-3), the passages, facts and relations they hold, the things that lose evidence with them,
the pages that cite them, the kept history that quotes them, and the "remainder" (the rows that must still be there
afterwards). It is written to the run root; nothing of it is printed but counts (LANE.09).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.synth.project import passage_identity_sql
from w11del.expect import RESIDUE_ALLOWED, Contract, Expectations, Leg
from w11del.filescan import file_exposure, take_file_snapshot
from w11del.sweep import (
    TableShape,
    content_rows,
    dangling_key,
    live_schema,
    pk_expr,
    qident,
    row_keys,
    store_predicate,
    sweep,
    table_predicate,
)

#: 3 = since 6529ad69a .. the per-act class: the hashes of retired rows and the kept rows of leg B changed meaning, so a
#: snapshot of an earlier card is refused (PRE), never read as if it agreed (REVIEW-W11PROOF-3)
#: 4 = the entities classes let `description` move (km.removal.describe.describe_again, 9494ce6b5) and the unmerge
#: columns `status`, `merged_into`, `merged_from` move (K3 link_decisions: an applied merge whose evidence is lost is
#: unmerged by its own record); the class sets enter REMC's hashes, so a format-3 snapshot is refused (DIAG-T0-1 (3))
FORMAT = 4

#: entities columns a removal moves on the judged things and their neighbourhood whether or not they are retired
#: (REMC, both entities classes; a retired row matches the first class, so it carries them too):
#:   description   km.removal.describe.describe_again, run by the pages rule (km.synth.removal) in each document's
#:                 removal transaction: a row a removed document's mint described is cleared and re-described from a
#:                 remaining fact (R-147-193: the description is read when answering);
#:   status, merged_into, merged_from   the K3 link_decisions rule (km.graph.link.removal.decisions_rule ->
#:                 km.claims.merge): a machine merge whose only evidence was a removed passage is taken back, the loser
#:                 'merged' -> 'active' with merged_into NULL, the survivor's merged_from losing it (DIAG-T0-1 (3)).
ENTITY_ACT_MOVES: tuple[str, ...] = ("description", "status", "merged_into", "merged_from")

#: tables whose rows outside the act's scope must all still exist afterwards (the over-delete read), per policy
REM_TABLES = {
    "shared": (
        "documents",
        "chunks",
        "claims",
        "relations",
        "doc_regions",
        "entities",
        "pages",
        "page_revisions",
        "tensions",
        "review_items",
        "answers",
        "retrieval_traces",
        "conversations",
        "conversation_sources",
        "saved_answers",
        "answer_verifications",
        "job_llm_usage",
        "entity_aliases",
        "clusters",
        "doc_links",
        "entity_mentions",
        "decide_records",
    ),
    "personal": (
        "documents",
        "chunks",
        "claims",
        "relations",
        "entities",
        "answers",
        "retrieval_traces",
        "conversations",
        "conversation_sources",
        "saved_answers",
        "entity_mentions",
    ),
}
#: tables whose KEPT rows a later ingest rightly moves (new facts bind to kept things, clusters and pages follow):
#: their content is read only while nothing was ingested after the act (REMC at commit and drained of a removal)
INGEST_MOVED = frozenset(
    {
        "claims",
        "entities",
        "entity_aliases",
        "clusters",
        "pages",
        "tensions",
        "review_items",
        "conversations",
        "entity_mentions",
        # resolve's merges re-point a kept relation's ends (src/km/claims/merge.py), and intake's version handling
        # may supersede a kept document's row (src/km/ingest/intake.py)
        "relations",
        "documents",
    }
)
#: REMC: a page's content is its identity and WHETHER it is published with a vector, never WHICH revision is current
#: (a new revision of an untouched page is an irrelevant difference, C1)
PAGE_TRANSFORMS = {
    "current_rev": "CASE WHEN {q} > 0 THEN 'on' ELSE 'off' END",
    "embedding": "CASE WHEN {q} IS NULL THEN 'v0' ELSE 'v1' END",
}
#: REMC: a tension's dismissal is content only when it is NOT the machine's own set-aside (INV.03: the machine acts
#: through its state columns and dismissed_spurious; the removal undoes a set-aside whose pole went, DK 1.9 M-6, and
#: the row's machine_state says whose it was); a person's dismissal, or one a machine makes without its state, is read
TENSION_TRANSFORMS = {
    "dismissed_spurious": "CASE WHEN {q} AND t.machine_state IS DISTINCT FROM 'set_aside' THEN 'd1' ELSE 'd0' END",
}


@dataclass(frozen=True)
class EntityRow:
    entity_id: str
    status: str
    parent_id: str | None
    merged_into: str | None
    claims: int
    claims_removed: int
    rels: int
    rels_removed: int
    retired: bool = False
    #: an ADMIN's seed (entity_class 'reference' with a concepts.seed audit row naming it): the SHARED closure never
    #: retires one (K-12 (b), D-2527; km.graph.subjects.retire:_NOT_A_SEED, written out below as the card's own SQL)
    seed: bool = False

    @property
    def unreferenced_after(self) -> bool:
        return self.claims - self.claims_removed == 0 and self.rels - self.rels_removed == 0


def retirement_set(
    rows: Mapping[str, EntityRow], judged: Iterable[str], *, seed_exempt: bool = False
) -> set[str]:
    """Which entities an act leaves with no evidence AND free to go (W-r1 A3.4; AL-2.2): the closure of
    src/km/pus/delete.py:_retirement_set, as a pure function over the rows the snapshot read.

    1. Candidates: the judged entities with no fact and no relation left, plus, transitively, the unreferenced
       merged entities that point at a candidate. An entity already retired is never a candidate; with
       ``seed_exempt`` (the SHARED policy: km.graph.subjects.retire:retire_set's _NOT_A_SEED) an admin's seed is never
       one either (K-12 (b), D-2527). The personal closure (km.removal.rules_personal) has no such exemption.
    2. The kept set is closed first: a candidate that a row outside the candidates points at (parent_id or
       merged_into; an already retired row keeps nothing alive) is kept; whatever a kept candidate points at is kept; a merged candidate whose survivor is kept
       or is not a candidate is kept (a merged row goes only with its survivor). The rest go.
    """

    def free(r: EntityRow) -> bool:
        return r.unreferenced_after and not r.retired and not (seed_exempt and r.seed)

    cand = {e for e in judged if e in rows and free(rows[e])}
    grew = True
    while grew:
        grew = False
        for r in rows.values():
            if r.entity_id not in cand and r.merged_into in cand and free(r):
                cand.add(r.entity_id)
                grew = True
    kept: set[str] = set()
    for r in rows.values():
        if r.entity_id in cand or r.retired:
            # a row ALREADY retired keeps nothing alive (km.graph.subjects.retire:_POINTERS_INTO_SQL)
            continue
        for target in (r.parent_id, r.merged_into):
            if target is not None and target in cand:
                kept.add(target)
    changed = True
    while changed:
        changed = False
        for e in sorted(cand - kept):
            survivor = rows[e].merged_into
            if survivor is not None and (survivor not in cand or survivor in kept):
                kept.add(e)
                changed = True
        for e in sorted(kept):
            for target in (rows[e].parent_id, rows[e].merged_into):
                if target is not None and target in cand and target not in kept:
                    kept.add(target)
                    changed = True
    return cand - kept


def _ids(conn: Connection, sql: str, binds: Mapping[str, Any]) -> list[str]:
    return sorted(str(r[0]) for r in conn.execute(text(sql), dict(binds)))


def scope_documents(
    conn: Connection, doc_ids: Sequence[str], store_id: str | None
) -> tuple[list[str], list[str]]:
    """The documents the act covers: those given, and (CD-3) every attachment child no kept document links."""
    given = sorted(set(doc_ids))
    scope = set(given)
    while True:
        more = _ids(
            conn,
            "SELECT CAST(l.child_doc_id AS text) FROM km.doc_links l"
            " WHERE l.parent_doc_id = ANY(CAST(:d AS uuid[])) AND l.child_doc_id <> l.parent_doc_id"
            " AND NOT (l.child_doc_id = ANY(CAST(:d AS uuid[])))"
            " AND NOT EXISTS (SELECT 1 FROM km.doc_links o WHERE o.child_doc_id = l.child_doc_id"
            " AND NOT (o.parent_doc_id = ANY(CAST(:d AS uuid[]))))",
            {"d": sorted(scope)},
        )
        if not more:
            break
        scope.update(more)
    return given, sorted(scope - set(given))


def retirement_column(conn: Connection, contract: Contract) -> str | None:
    """The entities column that carries retirement, when the store has it (MG-1; else None)."""
    col = str(contract.section("retirement").get("column", ""))
    if not col:
        return None
    shape = live_schema(conn).get("entities")
    return col if shape is not None and shape.has(col) else None


def scan_standing_sql(col: str | None) -> str:
    """The entity scan route's standing predicate as a WHERE conjunct (src/km/graph/contract/fragments.py: no standing
    yet, 'entity' or 'term' is listed; 'holder' and 'retired' are not), or "" when the store has no such column."""
    if not col:
        return ""
    return f" AND ({qident(col)} IS NULL OR {qident(col)} IN ('entity', 'term'))"


def pick_control_entities(
    conn: Connection, judged_kept: Sequence[str], retire: Sequence[str], standing_ok: str
) -> list[str]:
    """RET.6's control: up to three things the scan route lists now. First the act's kept judged things (in order) that
    pass the route's filter (``standing_ok`` = scan_standing_sql); when none does (every judged thing goes, none was
    judged, or none is listable), any listable thing of the store outside the predicted retirements proves the route
    as well. Both paths apply the same filter as scan_listable (DIAG-T0-1 (4): a 'holder' control is never listed)."""
    if judged_kept:
        listable = set(
            _ids(
                conn,
                "SELECT CAST(entity_id AS text) FROM km.entities WHERE entity_id = ANY(CAST(:e AS uuid[]))"
                f" AND status = 'active' AND merged_into IS NULL{standing_ok}",
                {"e": list(judged_kept)},
            )
        )
        picked = [e for e in judged_kept if e in listable][:3]
        if picked:
            return picked
    return _ids(
        conn,
        "SELECT CAST(entity_id AS text) FROM km.entities WHERE status = 'active' AND merged_into IS NULL"
        f" AND NOT (entity_id = ANY(CAST(:r AS uuid[]))){standing_ok} ORDER BY entity_id LIMIT 3",
        {"r": list(retire)},
    )


#: Audit actions no AUD read counts: a person's LOGIN (m-6, D-2531; scripts/records/gate.sh's row read skips it too).
AUDIT_IGNORED = ("auth.login",)

#: The actor of relate's OWN concepts.seed rows (km.claims.relate:_ACTOR): they mark a DOCUMENT's mint (M22), which is
#: judged as any other row (R-147-79; km.graph.subjects.retire's docstring), never an admin's seed.
RELATE_SEED_ACTOR = "relate-stage"

#: An ADMIN's seed: a row of the reference plane that a concepts.seed audit row by any actor but relate's names: the
#: exact negation of km.graph.subjects.retire:_NOT_A_SEED (main 0ca500074), pinned to it conjunct by conjunct by
#: tests/unit/w11del_tools/test_registries.py. Read, never called.
SEED_SQL = (
    "(e.entity_class = 'reference' AND EXISTS (SELECT 1 FROM km.audit_log sa WHERE sa.action = 'concepts.seed'"
    f" AND sa.actor <> '{RELATE_SEED_ACTOR}' AND sa.ref ->> 'entity_id' = CAST(e.entity_id AS text)))"
)


def read_entities(
    conn: Connection, docs: Sequence[str], judged: Sequence[str], contract: Contract
) -> dict[str, EntityRow]:
    """The judged entities and every row that points at them, transitively (bounded), with their evidence counts."""
    rcol = retirement_column(conn, contract)
    rval = str(contract.section("retirement").get("value", "retired"))
    retired_expr = f"coalesce(e.{qident(rcol)} = :rv, false)" if rcol else "false"
    known: dict[str, EntityRow] = {}
    frontier = sorted(set(judged))
    for _ in range(12):
        if not frontier:
            break
        rows = conn.execute(
            text(
                "SELECT CAST(e.entity_id AS text), e.status, CAST(e.parent_id AS text),"
                " CAST(e.merged_into AS text),"
                " (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id),"
                " (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id"
                "   AND c.doc_id = ANY(CAST(:d AS uuid[]))),"
                " (SELECT count(*) FROM km.relations r WHERE r.subj_id = e.entity_id"
                "   OR r.obj_id = e.entity_id),"
                " (SELECT count(*) FROM km.relations r WHERE (r.subj_id = e.entity_id"
                "   OR r.obj_id = e.entity_id) AND r.doc_id = ANY(CAST(:d AS uuid[]))),"
                f" {retired_expr},"
                f" {SEED_SQL}"
                " FROM km.entities e WHERE e.entity_id = ANY(CAST(:e AS uuid[]))"
            ),
            {"d": list(docs), "e": frontier, "rv": rval},
        ).all()
        for r in rows:
            known[str(r[0])] = EntityRow(
                str(r[0]),
                str(r[1]),
                r[2],
                r[3],
                int(r[4]),
                int(r[5]),
                int(r[6]),
                int(r[7]),
                bool(r[8]),
                bool(r[9]),
            )
        frontier = [
            e
            for e in _ids(
                conn,
                "SELECT CAST(entity_id AS text) FROM km.entities"
                " WHERE parent_id = ANY(CAST(:e AS uuid[])) OR merged_into = ANY(CAST(:e AS uuid[]))",
                {"e": sorted(known)},
            )
            if e not in known
        ]
    return known


def _under_floor_sql(without: str = "") -> str:
    """The thing ``e`` is under the floor: fewer than :minfacts live facts or, where :minpassages is over 1, facts on
    fewer passages than that (R-147-354; the product's passage identity). ``without``: a further condition on ``c``."""
    return (
        "(SELECT count(*) < :minfacts OR (CAST(:minpassages AS int) > 1 AND"
        f" count(DISTINCT {passage_identity_sql('h.text')}) < CAST(:minpassages AS int))"
        "   FROM km.claims c JOIN km.documents dd ON dd.doc_id = c.doc_id"
        "   LEFT JOIN km.chunks h ON h.chunk_id = c.chunk_id AND h.retrievable"
        "   WHERE c.entity_id = e.entity_id AND c.superseded_by IS NULL"
        f"   AND CAST(dd.status AS text) IN ('active', 'degraded'){without})"
    )


def floor_breach_pages(
    conn: Connection, entities: Sequence[str], floor: Mapping[str, Any], store_id: str | None = None
) -> list[str]:
    """Published pages of the given things that sit BELOW the fact or passage floor on the store as it stands
    (R-147-77, R-147-354)."""
    binds: dict[str, Any] = {
        "e": list(entities),
        "allrows": str(floor.get("applies_to", "provisional")) == "all",
        "minfacts": int(floor.get("min_visible_facts", 3)),
        "minpassages": int(floor.get("min_passages", 1)),
    }
    store = ""
    if store_id is not None and live_schema(conn)["pages"].has("store_id"):
        store, binds["s"] = " AND t.store_id = :s", store_id
    return _ids(
        conn,
        "SELECT CAST(t.page_id AS text) FROM km.pages t JOIN km.entities e ON e.entity_id = t.entity_id"
        " WHERE t.current_rev > 0 AND e.entity_id = ANY(CAST(:e AS uuid[]))"
        " AND (:allrows OR e.status = 'provisional')"
        f" AND {_under_floor_sql()}" + store,
        binds,
    )


def count_drift(conn: Connection, entities: Sequence[str], clusters: Sequence[str]) -> int:
    """Things whose stored fact count differs from their live facts, plus clusters that are empty, miscounted or
    led by a missing fact (W-r1 A3.2, A3.3), among the given ids."""
    n = conn.execute(
        text(
            "SELECT (SELECT count(*) FROM km.entities e WHERE e.entity_id = ANY(CAST(:e AS uuid[]))"
            "   AND e.claim_count <> (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id))"
            " + (SELECT count(*) FROM km.clusters k WHERE k.cluster_id = ANY(CAST(:k AS uuid[])) AND ("
            "   k.member_count = 0 OR k.member_count <> (SELECT count(*) FROM km.claims c"
            "     WHERE c.cluster_id = k.cluster_id)"
            "   OR (k.primary_claim_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM km.claims c"
            "     WHERE c.claim_id = k.primary_claim_id))))"
        ),
        {"e": list(entities), "k": list(clusters)},
    ).scalar_one()
    return int(n)


def pk_keys(
    conn: Connection, shape: TableShape, where: str, binds: Mapping[str, Any], store_id: str | None
) -> list[str]:
    """md5 of each row's primary key (never the key itself), for the rows matching ``where``."""
    key = "concat_ws('|', " + ", ".join(f"CAST(t.{qident(c)} AS text)" for c in shape.pk) + ")"
    b = dict(binds)
    if store_id is not None and shape.has("store_id"):
        b["s"] = store_id
    return _ids(
        conn,
        f"SELECT md5({key}) FROM km.{qident(shape.table)} t WHERE {where}"
        f"{store_predicate(shape, store_id)}",
        b,
    )


def remainder_where(shape: TableShape, act: str, policy: str = "shared") -> str:
    """The rows OUTSIDE the act's scope. A re-ingest in place keeps the documents row itself; a held version and a
    keep-beside remove nothing, so every row is in the remainder."""
    if act in ("hold", "beside"):
        return "true"
    if shape.table == "documents" and act != "remove":
        return "true"
    if shape.table == "doc_links":
        return "NOT (t.parent_doc_id = ANY(CAST(:d AS uuid[])) OR t.child_doc_id = ANY(CAST(:d AS uuid[])))"
    if shape.table == "entity_aliases" or (policy == "personal" and shape.table == "entities"):
        return "NOT (t.entity_id = ANY(CAST(:r AS uuid[])))"  # a retired thing's alias rows may go (RET.7)
    if shape.table == "clusters":
        return "NOT (t.cluster_id = ANY(CAST(:ke AS uuid[])))"
    if shape.table == "job_llm_usage" and policy == "shared":
        return "true"  # the usage ledger row of a removed document stays (REM-3)
    if shape.has("doc_id"):
        return "(t.doc_id IS NULL OR NOT (t.doc_id = ANY(CAST(:d AS uuid[]))))"
    return "true"


def remc_binds(snap: Mapping[str, Any]) -> dict[str, Any]:
    """The id lists REMC's row classes are written over (all from the snapshot, so a read uses the same classes)."""
    docs = sorted(set(snap["docs"]) | set(snap["children"]))
    return {
        "d": docs,
        "r": list(snap["retire_predicted"]),
        "ke": list(snap["clusters_emptied"]),
        "ptr": list(snap["pointers_in"]),
        "ptrf": [p[0] for p in snap["pointer_facts"]],
        "nb": sorted(set(snap["judged"]) | set(snap["entity_neighbourhood"])),
        "pt": sorted(snap["pages_touched"]),
        "kt": list(snap["clusters_touched"]),
        "tm": sorted(set(snap["tensions_removed_pole"]) - set(snap["tensions_person_touched"])),
        "tp": list(snap["tensions_person_touched"]),
        "ri": sorted(
            set(snap["review_open_naming"])
            | set(snap["review_pagediff_open"])
            | set(snap["held_items"])
        ),
        "jobs": [int(j) for j in snap["job_ids"]],
        "held": list(snap["held_docs"]),
        "dpend": [int(j) for j in snap["decide_pending"]],
        "shas": sorted({str(r[1]) for r in snap["doc_rows"]}),
    }


def remc_classes(table: str, act: str, policy: str) -> list[tuple[str, tuple[str, ...] | None]]:
    """REMC's ALLOWED-CHANGE SETS: for one table, (which rows, which of their columns may move), each by the line
    that lets it move. Everything else must be byte-equal to its snapshot row. ``None`` = the whole row is free.

    documents       a pointer that named a removed document goes NULL (rules_shared.rule_documents; DK 1.9 POINTERS);
                    a re-ingest in place rewrites its own row; a released held version's row moves by its release.
    claims          a kept fact's human pointer to a removed fact goes NULL (rule_claims step 1; A3.6).
    entities        claim_count on the judged things and the rows that point at them (rule_claims step 3; A3.3),
                    with ENTITY_ACT_MOVES on the same rows (describe_again's description; link_decisions' unmerge);
                    standing, the vector and the identifiers (km.graph.subjects.retire clears them with the
                    standing, before-image kept) ONLY on the rows the act is predicted to retire (K3_RULES
                    entities.standing: "no fact and no relation left -> RETIRED ..., its ... vector ... going"): a
                    kept judged thing keeps its vector.
    pages           a page the act touched, or of a judged thing, may come off or be rebuilt (K3_RULES pages); every
                    other page that was published with its vector still is.
    clusters        a cluster that held a removed fact is recomputed (rule_clusters; A3.2).
    tensions        a removed pole AND no person: the flag, the retraction and the machine columns (K3_RULES tensions);
                    a removed pole AND a person: the flag only (INV.03; R-147-82); every other row: nothing.
    review_items    the items open and naming a removed row or a retired thing, and the open page-diff items of a
                    touched page or of a judged thing's page: their status and decision columns (rule_review_items; A3.10;
                    src/km/synth/revision.py:auto_resolve_page_diffs); a held version's item: closed by its release.
    job_llm_usage   the rows of the act's documents and of their jobs: the stored bodies (REM-3).
    personal        the same sets where the table is in the personal remainder; a retired thing's row is gone there.
    """
    held: list[tuple[str, tuple[str, ...] | None]] = [
        ("t.doc_id = ANY(CAST(:held AS uuid[]))", None)
    ]
    if table == "documents":
        out: list[tuple[str, tuple[str, ...] | None]] = [] if act == "hold" else held
        if act == "reingest":
            out.append(("t.doc_id = ANY(CAST(:d AS uuid[]))", None))
        out.append(("t.doc_id = ANY(CAST(:ptr AS uuid[]))", ("supersedes", "version_kept_of")))
        return out
    if table == "claims":
        return [("t.claim_id = ANY(CAST(:ptrf AS text[]))", ("superseded_by",))]
    if table == "entities":
        return [
            (
                "t.entity_id = ANY(CAST(:r AS uuid[]))",
                (
                    "claim_count",
                    "standing",
                    "description_embedding",
                    "identifiers",
                    *ENTITY_ACT_MOVES,
                ),
            ),
            ("t.entity_id = ANY(CAST(:nb AS uuid[]))", ("claim_count", *ENTITY_ACT_MOVES)),
        ]
    if table == "pages":
        return [
            (
                "t.page_id = ANY(CAST(:pt AS uuid[])) OR t.entity_id = ANY(CAST(:nb AS uuid[]))",
                ("current_rev", "embedding"),
            )
        ]
    if table == "clusters":
        return [("t.cluster_id = ANY(CAST(:kt AS uuid[]))", ("member_count", "primary_claim_id"))]
    if table == "tensions":
        return [
            ("t.tension_id = ANY(CAST(:tp AS uuid[]))", ("needs_reeval",)),
            (
                "t.tension_id = ANY(CAST(:tm AS uuid[]))",
                (
                    "needs_reeval",
                    "retracted_at",
                    "retracted_reason",
                    "machine_state",
                    "machine_class",
                    "machine_act_id",
                    "updated_at",
                ),
            ),
        ]
    if table == "review_items":
        return [
            (
                "t.item_id = ANY(CAST(:ri AS uuid[]))",
                ("status", "decided_by", "decided_at", "decision"),
            )
        ]
    if table == "job_llm_usage" and policy == "shared":
        return [
            (
                "t.doc_id = ANY(CAST(:d AS uuid[])) OR t.job_id = ANY(CAST(:jobs AS bigint[]))",
                ("bodies",),
            )
        ]
    if table == "decide_records":
        # a record that was still pending at the snapshot drains by its own worker (its state then goes by the
        # table's CHECK): free; a removed document's record loses what the model was shown (REM-3; m-8)
        return [
            ("t.record_id = ANY(CAST(:dpend AS bigint[]))", None),
            ("t.doc_sha256 = ANY(CAST(:shas AS text[]))", ("state",)),
        ]
    return []


#: a tension a PERSON has acted on (TEN.2; REMC's person class): the reading L5 merged with main 051d6231d
#: (km.graph.conflicts.acts:person_touched_sql: a status a person set, a tension shown to users, a dismissal that is
#: not the machine's own set-aside, a person's tension.* audit row), plus the card's own "a decider is recorded".
#: Written out here, never called: the card reads the store by its own SQL. A machine set-aside (dismissed_spurious
#: with machine_state 'set_aside') is the MACHINE's: the removal undoes it (DK 1.9, M-6), so it is not frozen.
PERSON_TOUCHED = (
    "(t.resolved_by IS NOT NULL OR CAST(t.status AS text) <> 'open' OR t.visibility = 'user'"
    " OR (t.dismissed_spurious AND t.machine_state IS DISTINCT FROM 'set_aside')"
    " OR EXISTS (SELECT 1 FROM km.audit_log pa WHERE pa.ref ? 'tension_id'"
    " AND pa.ref ->> 'tension_id' = t.tension_id::text AND pa.action LIKE 'tension.%'"
    " AND (pa.actor IS NULL OR pa.actor NOT LIKE 'system:%')))"
)
#: a row whose CURRENT state carries a person's decision: on the live store that change is not the act's (REMC)
PERSON_NOW = {
    "review_items": "t.decided_by IS NOT NULL AND t.decided_by NOT LIKE 'system:%'",
    "tensions": "t.resolved_by IS NOT NULL AND t.resolved_by NOT LIKE 'system:%'",
}


def read_content(
    conn: Connection, snap: Mapping[str, Any], exp: Expectations, schema: Mapping[str, TableShape]
) -> dict[str, dict[str, list[str]]]:
    """Key hash and content hash of every remainder row, a table (REM reads the keys, REMC the content)."""
    out: dict[str, dict[str, list[str]]] = {}
    act, policy, store_id = snap["act"], snap["policy"], snap.get("store_id")
    binds = remc_binds(snap)
    for t in REM_TABLES[policy]:
        shape = schema.get(t)
        if shape is None or not shape.pk:
            continue
        out[t] = content_rows(
            conn,
            shape,
            remainder_where(shape, act, policy),
            binds,
            remc_classes(t, act, policy),
            exp.get(t).volatile,
            {"pages": PAGE_TRANSFORMS, "tensions": TENSION_TRANSFORMS}.get(t),
            store_id,
        )
    return out


def removed_ids(snap: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """(uuids, every id as text) that must be nowhere after the act, for the snapshot's act and policy."""
    if snap["act"] == "defect":
        # leg B: only the facts and relations went (with the clusters they emptied); rows and passages stay
        uuids = set(snap["relation_ids"]) | set(snap["clusters_emptied"])
        return sorted(uuids), sorted(uuids | set(snap["claim_ids"]))
    uuids = set(snap["chunk_ids"]) | set(snap["relation_ids"])
    if snap["act"] == "remove":
        # a re-ingest in place keeps the documents row, and may fill a cluster again under its old id
        uuids |= set(snap["docs"]) | set(snap["children"]) | set(snap["clusters_emptied"])
    if snap["policy"] == "personal":
        uuids |= set(snap["retire_predicted"]) | set(snap["tensions_removed_pole"])
    texts = set(uuids) | set(snap["claim_ids"])
    return sorted(uuids), sorted(texts)


def floor_values(leg_floor: tuple[str, str], contract: Contract, toml: Mapping[str, Any]) -> dict:
    """The page floor of a leg: the VALUE is a lever read from the store's km.toml (never typed into the card)."""
    lever, applies = leg_floor
    path = contract.section("floor").get("graph_lever" if lever == "graph" else "synth_lever", [])
    node: Any = toml
    for key in path:
        node = node.get(key) if isinstance(node, Mapping) else None
    passages: Any = None  # today's floor has no passage condition
    if lever == "graph":
        passages = toml
        for key in contract.section("floor").get("graph_passages_lever", []):
            passages = passages.get(key) if isinstance(passages, Mapping) else None
    return {
        "min_visible_facts": int(node)
        if isinstance(node, int) and not isinstance(node, bool)
        else -1,
        "min_passages": passages if type(passages) is int else 1,
        "applies_to": applies,
        "lever": lever,
    }


def take_snapshot(
    conn: Connection,
    doc_ids: Sequence[str],
    *,
    act: str,
    policy: str,
    store_id: str | None,
    exp: Expectations,
    contract: Contract,
    floor: Mapping[str, Any] | None = None,
    held_doc_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Read the scope of the act. Every statement is a SELECT. ``floor`` = :func:`floor_values` of the leg."""
    floor = dict(floor or {"min_visible_facts": 3, "applies_to": "provisional", "lever": "synth"})
    db, now = conn.execute(text("SELECT current_database(), CAST(now() AS text)")).one()
    schema = live_schema(conn)
    given, children = (
        scope_documents(conn, doc_ids, store_id)
        if act == "remove"
        else (
            sorted(set(doc_ids)),
            [],
        )
    )
    docs = sorted(set(given) | set(children))
    d = {"d": docs}
    doc_rows = conn.execute(
        text(
            "SELECT CAST(doc_id AS text), sha256, ext, CAST(status AS text) FROM km.documents"
            " WHERE doc_id = ANY(CAST(:d AS uuid[])) ORDER BY 1"
        ),
        d,
    ).all()
    chunk_docs = {
        str(r[0]): str(r[1])
        for r in conn.execute(
            text(
                "SELECT CAST(chunk_id AS text), CAST(doc_id AS text) FROM km.chunks"
                " WHERE doc_id = ANY(CAST(:d AS uuid[]))"
            ),
            d,
        )
    }
    chunk_ids = sorted(chunk_docs)
    claim_ids = _ids(
        conn, "SELECT claim_id FROM km.claims WHERE doc_id = ANY(CAST(:d AS uuid[]))", d
    )
    rel_rows = conn.execute(
        text(
            "SELECT CAST(relation_id AS text), CAST(subj_id AS text), CAST(obj_id AS text)"
            " FROM km.relations WHERE doc_id = ANY(CAST(:d AS uuid[]))"
            " OR chunk_id = ANY(CAST(:c AS uuid[])) ORDER BY 1"
        ),
        {**d, "c": chunk_ids},
    ).all()
    if act in ("hold", "beside"):
        # nothing of these documents is removed: the scope is empty, the documents are only named
        chunk_ids, claim_ids, rel_rows = [], [], []
    scope_d = {"d": [] if act in ("hold", "beside") else docs}
    cluster_rows = conn.execute(
        text(
            "SELECT CAST(c.cluster_id AS text), count(*),"
            " count(*) FILTER (WHERE c.doc_id = ANY(CAST(:d AS uuid[])))"
            " FROM km.claims c WHERE c.cluster_id IN (SELECT cluster_id FROM km.claims"
            " WHERE doc_id = ANY(CAST(:d AS uuid[])) AND cluster_id IS NOT NULL) GROUP BY 1 ORDER BY 1"
        ),
        scope_d,
    ).all()
    clusters_touched = [str(r[0]) for r in cluster_rows]
    clusters_emptied = [str(r[0]) for r in cluster_rows if int(r[1]) == int(r[2])]
    judged = sorted(
        set(
            _ids(
                conn,
                "SELECT DISTINCT CAST(entity_id AS text) FROM km.claims"
                " WHERE doc_id = ANY(CAST(:d AS uuid[]))",
                scope_d,
            )
        )
        | {str(r[1]) for r in rel_rows}
        | {str(r[2]) for r in rel_rows}
    )
    ents = read_entities(conn, scope_d["d"], judged, contract)
    retire = (
        sorted(retirement_set(ents, judged, seed_exempt=policy == "shared"))
        if act in ("remove", "defect")
        else []
    )
    retired_before = sorted(e for e, r in ents.items() if r.retired)
    snap: dict[str, Any] = {
        "format": FORMAT,
        "db": str(db),
        "db_now": str(now),
        "act": act,
        "policy": policy,
        "store_id": store_id,
        "docs": given,
        "children": children,
        "doc_rows": [[str(r[0]), str(r[1]), str(r[2] or ""), str(r[3])] for r in doc_rows],
        "floor": floor,
        "held_docs": sorted(set(held_doc_ids)),
        "relations": [[str(r[0]), str(r[1]), str(r[2])] for r in rel_rows],
        "chunk_ids": chunk_ids,
        # each passage's document: SRC.1 asks the passage route WITH it (src/km/api/ask.py: doc_id), ids only
        "chunk_docs": chunk_docs,
        "claim_ids": claim_ids,
        "relation_ids": [str(r[0]) for r in rel_rows],
        "relation_ends": sorted({str(r[1]) for r in rel_rows} | {str(r[2]) for r in rel_rows}),
        "clusters_touched": clusters_touched,
        "clusters_emptied": clusters_emptied,
        "judged": judged,
        "entity_neighbourhood": sorted(ents),
        "retire_predicted": retire,
        "retired_before": retired_before,
        "tensions_removed_pole": [],
    }
    if claim_ids:
        t_rows = conn.execute(
            text(
                f"SELECT CAST(t.tension_id AS text), {PERSON_TOUCHED}, t.retracted_at IS NOT NULL"
                " FROM km.tensions t WHERE t.pole_claims && CAST(:c AS text[]) ORDER BY 1"
            ),
            {"c": claim_ids},
        ).all()
        snap["tensions_removed_pole"] = [str(r[0]) for r in t_rows]
        snap["tensions_person_touched"] = [str(r[0]) for r in t_rows if bool(r[1])]
        snap["tensions_retracted_before"] = [str(r[0]) for r in t_rows if bool(r[2])]
    else:
        snap["tensions_person_touched"] = []
        snap["tensions_retracted_before"] = []
    # The scan route's own filter (src/km/api/entities.py:search_entities: status = 'active', then the standing
    # predicate of src/km/graph/contract/fragments.py, which a 'holder' or a 'retired' row fails): RET.6's control and
    # the rows it reads are both drawn through it (DIAG-T0-1 (4): a 'holder' control can never be listed).
    standing_ok = scan_standing_sql(retirement_column(conn, contract))
    # kept, listable things of the act: the route read's control (RET.6 reads one of them first)
    judged_kept = [
        e
        for e in judged
        if e in ents
        and not ents[e].unreferenced_after
        and not ents[e].retired
        and ents[e].status == "active"
        and ents[e].merged_into is None
    ]
    snap["control_entities"] = pick_control_entities(conn, judged_kept, retire, standing_ok)
    # RET.6 reads only what the scan route COULD list at the snapshot: a predicted-retired thing that is 'active' and
    # not merged (src/km/api/entities.py:search_entities filters status = 'active' before the standing predicate); a
    # provisional or merged thing is not listed whatever its standing, so reading it would print the good word for a
    # read never made (D-2531 RET.6). Empty: RET.6 reads scope 0, "reads neither".
    # A 'holder' row is hidden by the standing predicate BEFORE the act: not listable either.
    snap["scan_listable"] = _ids(
        conn,
        "SELECT CAST(entity_id AS text) FROM km.entities WHERE entity_id = ANY(CAST(:e AS uuid[]))"
        f" AND status = 'active' AND merged_into IS NULL{standing_ok} ORDER BY 1",
        {"e": list(snap["retire_predicted"])},
    )
    uuids, texts = removed_ids(snap)
    b = {"u": uuids, "t": texts}
    # pages whose CURRENT revision cites a removed row (the page line's exposure)
    prs = schema["page_revisions"]
    ppred = table_predicate(prs) or "false"
    page_rows = (
        conn.execute(
            text(
                "SELECT CAST(p.page_id AS text), p.current_rev FROM km.pages p"
                " JOIN km.page_revisions t ON t.page_id = p.page_id AND t.rev = p.current_rev"
                f" WHERE p.current_rev > 0 AND {ppred} ORDER BY 1"
            ),
            b,
        ).all()
        if texts
        else []
    )
    snap["pages_touched"] = {str(r[0]): int(r[1]) for r in page_rows}
    snap["pages_floor_predicted"] = _ids(
        conn,
        "SELECT CAST(p.page_id AS text) FROM km.pages p JOIN km.entities e ON e.entity_id = p.entity_id"
        " WHERE p.page_id = ANY(CAST(:p AS uuid[])) AND (:allrows OR e.status = 'provisional')"
        " AND NOT (e.entity_id = ANY(CAST(:r AS uuid[])))"
        f" AND {_under_floor_sql(' AND NOT (c.doc_id = ANY(CAST(:d AS uuid[])))')}",
        {
            "p": sorted(snap["pages_touched"]),
            "allrows": str(floor.get("applies_to", "provisional")) == "all",
            "r": retire,
            "d": scope_d["d"],
            "minfacts": int(floor.get("min_visible_facts", 3)),
            "minpassages": int(floor.get("min_passages", 1)),
        },
    )
    snap["floor_breach_before"] = floor_breach_pages(conn, sorted(ents), floor, store_id)
    snap["count_drift_before"] = count_drift(conn, judged, clusters_touched)
    rshape = schema["review_items"]
    rpred = table_predicate(rshape) or "false"
    named = sorted(set(texts) | set(retire))
    snap["review_open_naming"] = (
        _ids(
            conn,
            f"SELECT CAST(t.item_id AS text) FROM km.review_items t WHERE t.status = 'open' AND {rpred}",
            {"u": sorted(set(uuids) | set(retire)), "t": named},
        )
        if named
        else []
    )
    kept_of = (
        " OR version_kept_of = ANY(CAST(:d AS uuid[]))"
        if schema["documents"].has("version_kept_of")
        else ""
    )
    snap["pointers_in"] = _ids(
        conn,
        f"SELECT CAST(doc_id AS text) FROM km.documents WHERE (supersedes = ANY(CAST(:d AS uuid[])){kept_of})"
        " AND NOT (doc_id = ANY(CAST(:d AS uuid[])))",
        scope_d,
    )
    # A3.6: kept facts whose human supersession pointer names a removed fact: [kept fact, removed fact]
    snap["pointer_facts"] = (
        [
            [str(r[0]), str(r[1])]
            for r in conn.execute(
                text(
                    "SELECT claim_id, superseded_by FROM km.claims WHERE superseded_by = ANY(CAST(:c AS text[]))"
                    " AND NOT (claim_id = ANY(CAST(:c AS text[]))) ORDER BY 1"
                ),
                {"c": claim_ids},
            )
        ]
        if claim_ids
        else []
    )
    # the open page-diff items of a touched page, AND of a page of a JUDGED thing (never of a row that only points at
    # one: the product rebuilds no such page, so an item closed there is an over-reach; A-3, D-2549): a publishing rebuild machine-closes every one of them, and lane L6's page rule queues the
    # rebuild of EVERY standing judged subject, not only of the withdrawn pages (km.synth.removal:pages_rule ->
    # _queue_rebuilds(..., scope.entity_ids, ...); L-18's gap, D-2527)
    snap["review_pagediff_open"] = _ids(
        conn,
        "SELECT CAST(item_id AS text) FROM km.review_items WHERE status = 'open'"
        " AND CAST(kind AS text) = 'page_diff' AND (ref ->> 'page_id' = ANY(CAST(:p AS text[]))"
        " OR ref ->> 'page_id' IN (SELECT CAST(pg.page_id AS text) FROM km.pages pg"
        " WHERE pg.entity_id = ANY(CAST(:nb AS uuid[]))))",
        {
            "p": sorted(snap["pages_touched"]),
            "nb": sorted(snap["judged"]),
        },
    )
    hold_kind = str(contract.section("hold").get("item_kind", "supersession"))
    snap["held_items"] = (
        _ids(
            conn,
            "SELECT CAST(t.item_id AS text) FROM km.review_items t WHERE t.status = 'open'"
            " AND CAST(t.kind AS text) = :k AND EXISTS (SELECT 1 FROM unnest(CAST(:h AS text[])) x"
            " WHERE position(x IN CAST(t.ref AS text)) > 0)",
            {"h": snap["held_docs"], "k": hold_kind},
        )
        if snap["held_docs"]
        else []
    )
    snap["decide_pending"] = (
        [
            int(r[0])
            for r in conn.execute(
                text(
                    "SELECT record_id FROM km.decide_records WHERE outcome IN ('pending', 'running')"
                    " AND NOT (doc_sha256 = ANY(CAST(:h AS text[]))) ORDER BY 1"
                ),
                {"h": sorted({str(r[1]) for r in doc_rows})},
            )
        ]
        if "decide_records" in schema
        else []
    )
    job_rows = conn.execute(
        text("SELECT job_id FROM km.jobs WHERE doc_id = ANY(CAST(:d AS uuid[])) ORDER BY 1"),
        scope_d,
    ).all()
    snap["job_ids"] = [int(r[0]) for r in job_rows]
    # per document: passages, facts, relations (what its one audit row counts; A45.3)
    snap["doc_counts"] = {
        str(r[0]): [int(r[1]), int(r[2]), int(r[3])]
        for r in conn.execute(
            text(
                "SELECT CAST(dd.doc_id AS text),"
                " (SELECT count(*) FROM km.chunks c WHERE c.doc_id = dd.doc_id),"
                " (SELECT count(*) FROM km.claims c WHERE c.doc_id = dd.doc_id),"
                " (SELECT count(*) FROM km.relations r WHERE r.doc_id = dd.doc_id OR r.chunk_id IN"
                "   (SELECT chunk_id FROM km.chunks c WHERE c.doc_id = dd.doc_id))"
                " FROM km.documents dd WHERE dd.doc_id = ANY(CAST(:d AS uuid[])) ORDER BY 1"
            ),
            scope_d,
        )
    }
    # the removed passages a past answer, a trace or a conversation source cites (SRC reads these first)
    cited: list[str] = []
    if chunk_ids:
        cited = _ids(
            conn,
            "SELECT x FROM unnest(CAST(:c AS text[])) x WHERE EXISTS (SELECT 1 FROM km.conversation_sources s"
            " WHERE s.ref_id = x) OR EXISTS (SELECT 1 FROM km.answers a WHERE position(x IN CAST(a.citations AS text)) > 0)",
            {"c": chunk_ids},
        )
    snap["cited_chunks"] = cited
    snap["claim_row_ids"] = (
        _ids(
            conn,
            "SELECT DISTINCT ref_id FROM km.conversation_sources WHERE kind = 'claim_row'"
            " AND ref_id = ANY(CAST(:f AS text[]))",
            {"f": claim_ids},
        )
        if claim_ids
        else []
    )
    snap["claim_row_sources"] = (
        int(
            conn.execute(
                text(
                    "SELECT count(*) FROM km.conversation_sources WHERE kind = 'claim_row'"
                    " AND ref_id = ANY(CAST(:f AS text[]))"
                ),
                {"f": claim_ids},
            ).scalar_one()
        )
        if claim_ids
        else 0
    )
    # AUD.1's rows: every audit row but a LOGIN's (AUDIT_IGNORED; m-6, D-2531: a login row is not document-derived, a
    # test suite leaves them on a lane database, and gate.sh's row read skips them the same way); the boundary max(id)
    # is over every row
    amax, acount, amd5 = conn.execute(
        text(
            "SELECT (SELECT coalesce(max(id), 0) FROM km.audit_log), count(*),"
            " coalesce(md5(string_agg(h, '' ORDER BY id)), '')"
            " FROM (SELECT id, md5(concat_ws('|', CAST(id AS text), action, actor,"
            " CAST(ref AS text), CAST(ts AS text))) AS h FROM km.audit_log"
            " WHERE NOT (action = ANY(CAST(:ign AS text[])))) a"
        ),
        {"ign": list(AUDIT_IGNORED)},
    ).one()
    snap["audit"] = {"max_id": int(amax), "count": int(acount), "md5": str(amd5)}
    scrub = {t: exp.get(t).scrub for t in schema}
    res = sweep(conn, schema, uuids, texts, scrub, store_id)
    snap["residue"] = {
        t: [r.rows, r.content_md5, r.pk_md5, r.scrub_nonnull, r.current] for t, r in res.items()
    }
    snap["content"] = read_content(conn, snap, exp, schema)
    # the rows a PERSON had already decided at the snapshot: on a live leg only a row that BECAME person-decided
    # since is "a person's change" (a machine that rewrites an old decision is still read)
    snap["person_before"] = {
        t: _ids(conn, f"SELECT md5({pk_expr(schema[t])}) FROM km.{qident(t)} t WHERE {pred}", {})
        for t, pred in sorted(PERSON_NOW.items())
        if t in schema and schema[t].pk
    }
    # the rows a RECORD table must scrub, by its scrub scope (D-2133 REM-1 / REM-3)
    shas = sorted({str(r[1]) for r in doc_rows})
    scrub_keys: dict[str, list[str]] = {}
    scrub_set: dict[str, int] = {}
    for t in sorted(schema):
        row = exp.get(t)
        if row.cls(policy) != "RECORD" or not row.scrub or not schema[t].pk or act != "remove":
            continue
        where, b2 = scrub_where(row.scrub_scope, schema[t], snap, shas)
        if where is None:
            continue
        scrub_keys[t] = pk_keys(conn, schema[t], where, b2, store_id)
        cols = [c for c in row.scrub if schema[t].has(c)]
        scrub_set[t] = (
            int(
                conn.execute(
                    text(
                        f"SELECT count(*) FROM km.{qident(t)} t WHERE ({where}) AND ("
                        + " OR ".join(f"t.{qident(c)} IS NOT NULL" for c in cols)
                        + ")"
                    ),
                    b2,
                ).scalar_one()
            )
            if cols
            else 0
        )
    snap["scrub_keys"] = scrub_keys
    snap["scrub_set"] = scrub_set
    rcol0 = retirement_column(conn, contract)
    sec = contract.section("retirement")
    ledger = str(sec.get("ledger_table", ""))
    snap["ledger_max_id"] = (
        int(
            conn.execute(
                text(f"SELECT coalesce(max(ledger_id), 0) FROM km.{qident(ledger)}")
            ).scalar_one()
        )
        if ledger in schema
        else -1
    )
    alias_t = str(sec.get("alias_table", ""))
    snap["aliases_retire"] = (
        int(
            conn.execute(
                text(
                    f"SELECT count(*) FROM km.{qident(alias_t)} WHERE entity_id = ANY(CAST(:r AS uuid[]))"
                ),
                {"r": retire},
            ).scalar_one()
        )
        if alias_t in schema and rcol0
        else 0
    )
    snap["record_keys"] = {
        t: pk_keys(conn, schema[t], table_predicate(schema[t]) or "false", b, store_id)
        for t in sorted(schema)
        if exp.get(t).cls(policy) == "RECORD" and schema[t].pk and res[t].rows
    }
    snap["kept_rows"] = {
        t: row_keys(conn, schema[t], uuids, texts, exp.get(t).scrub, store_id)
        for t in sorted(schema)
        if exp.get(t).cls(policy, act) in ("KEEP", "KEEP-OLD", "EITHER") and res[t].rows
    }
    snap["dangling_before"] = dangling_key(conn, schema, store_id)["dangling_key_pages"]
    rcol = retirement_column(conn, contract)
    snap["retired_before_all"] = (
        _ids(
            conn,
            f"SELECT CAST(entity_id AS text) FROM km.entities WHERE {qident(rcol)} = :rv",
            {"rv": str(contract.section("retirement").get("value", "retired"))},
        )
        if rcol
        else []
    )
    snap["other_stores"] = other_stores(conn, schema, store_id)
    snap["exposure"] = exposure(snap, ents, exp)
    snap["exposure"]["scan_listable"] = len(snap["scan_listable"])
    return snap


def scrub_where(
    scope: str, shape: TableShape, snap: Mapping[str, Any], shas: Sequence[str]
) -> tuple[str | None, dict[str, Any]]:
    """The rows of a RECORD table whose scrub columns must be NULL after the act, by the table's scrub scope."""
    docs = sorted(set(snap["docs"]) | set(snap["children"]))
    if scope == "doc":
        parts = []
        if shape.has("doc_id"):
            parts.append("t.doc_id = ANY(CAST(:d AS uuid[]))")
        if shape.has("job_id"):
            parts.append("t.job_id = ANY(CAST(:jobs AS bigint[]))")
        return (" OR ".join(parts) or None, {"d": docs, "jobs": [int(j) for j in snap["job_ids"]]})
    if scope.startswith("sha:"):
        col = scope.split(":", 1)[1]
        return (
            (f"t.{qident(col)} = ANY(CAST(:h AS text[]))", {"h": list(shas)})
            if shape.has(col)
            else (None, {})
        )
    if scope == "entity":
        return (
            ("t.entity_id = ANY(CAST(:r AS uuid[]))", {"r": list(snap["retire_predicted"])})
            if shape.has("entity_id")
            else (None, {})
        )
    pred = table_predicate(shape)
    uuids, texts = removed_ids(snap)
    return (pred, {"u": uuids, "t": texts})


def other_stores(
    conn: Connection, schema: Mapping[str, TableShape], store_id: str | None
) -> dict[str, list[Any]]:
    """Count and key hash of the rows of EVERY OTHER store (personal schema only): they must not move."""
    out: dict[str, list[Any]] = {}
    if store_id is None:
        return out
    for t in ("documents", "chunks", "claims", "relations", "entities", "pages"):
        shape = schema.get(t)
        if shape is None or not shape.has("store_id") or not shape.pk:
            continue
        key = "concat_ws('|', " + ", ".join(f"CAST(t.{qident(c)} AS text)" for c in shape.pk) + ")"
        n, h = conn.execute(
            text(
                f"SELECT count(*), coalesce(md5(string_agg(k, '' ORDER BY k)), '') FROM"
                f" (SELECT md5({key}) AS k FROM km.{qident(t)} t WHERE t.store_id <> :s) x"
            ),
            {"s": store_id},
        ).one()
        out[t] = [int(n), str(h)]
    return out


def exposure(
    snap: Mapping[str, Any], ents: Mapping[str, EntityRow], exp: Expectations
) -> dict[str, int]:
    """The counts that say whether the store can show each rule at all (C2; a leg's required exposures)."""
    residue = snap["residue"]
    policy = snap["policy"]

    def rows(table: str) -> int:
        return int(residue.get(table, [0])[0])

    judged = [ents[e] for e in snap["judged"] if e in ents]
    person = set(snap["tensions_person_touched"])
    return {
        "docs": len(snap["doc_rows"]),
        "docs_given": len(snap["docs"]),
        "held_docs": len(snap["held_docs"]),
        "tensions_person_touched": len(person),
        "tensions_machine": len(set(snap["tensions_removed_pole"]) - person),
        "pointer_facts": len(snap["pointer_facts"]),
        "decide_states": int(snap["scrub_set"].get("decide_records", 0)),
        "aliases_retire": int(snap["aliases_retire"]),
        "cited_passages": len(snap["cited_chunks"]),
        "claim_row_sources": int(snap["claim_row_sources"]),
        "children": len(snap["children"]),
        "chunks": len(snap["chunk_ids"]),
        "claims": len(snap["claim_ids"]),
        "relations": len(snap["relation_ids"]),
        "clusters_emptied": len(snap["clusters_emptied"]),
        "judged_entities": len(judged),
        "retire_predicted": len(snap["retire_predicted"]),
        "entities_keep_evidence": sum(1 for r in judged if not r.unreferenced_after),
        "relation_only_evidence": sum(
            1 for r in judged if r.claims == 0 and r.rels > 0 and r.rels == r.rels_removed
        ),
        "pages_touched": len(snap["pages_touched"]),
        "pages_floor_predicted": len(snap["pages_floor_predicted"]),
        "past_answers": rows("answers"),
        "conversation_sources": rows("conversation_sources"),
        "old_revisions": rows("page_revisions") - int(residue.get("page_revisions", [0] * 5)[4]),
        "audit_rows": rows("audit_log"),
        "tensions_removed_pole": len(snap["tensions_removed_pole"]),
        "review_open_naming": len(snap["review_open_naming"]),
        "usage_bodies": int(snap["scrub_set"].get("job_llm_usage", 0)),
        "pointers_in": len(snap["pointers_in"]),
        "floor_breach_before": len(snap.get("floor_breach_before", [])),
        "count_drift_before": int(snap.get("count_drift_before", 0)),
        "kept_tables_with_residue": sum(
            1
            for t, r in residue.items()
            if r[0] and exp.get(t).cls(policy, snap["act"]) in RESIDUE_ALLOWED
        ),
    }


def take_full_snapshot(
    conn: Connection,
    doc_ids: Sequence[str],
    *,
    leg: Leg,
    exp: Expectations,
    contract: Contract,
    toml: Mapping[str, Any],
    store_id: str | None = None,
    held_doc_ids: Sequence[str] = (),
    source_roots: Sequence[Any] = (),
    raw_root: Any = None,
    derived_root: Any = None,
    n_vectors: int = 5,
    hash_sources: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], list[list[str]]]:
    """The whole BEFORE reading of one leg: the store's snapshot, the three trees (with each scope document's
    recorded original and the per-record captures) and the vector sample. The file-side exposure counts are added to
    the snapshot's. Returns (snapshot, file snapshot, vectors); the last two are local-only artefacts (the file snapshot
    also carries `entity_names`, the names RET.6's scan read asks by)."""
    snap = take_snapshot(
        conn,
        doc_ids,
        act=leg.act,
        policy=leg.policy,
        store_id=store_id,
        exp=exp,
        contract=contract,
        floor=floor_values((leg.floor_lever, leg.floor_applies_to), contract, toml),
        held_doc_ids=held_doc_ids,
    )
    fsec = contract.section("files")
    keys = [str(k) for k in fsec.get("recorded_path_keys", ["submit_path", "intake_relpath"])]
    docs = sorted(set(snap["docs"]) | set(snap["children"]))
    recorded = {
        str(r[0]): [str(r[1]), r[2], r[3]]
        for r in conn.execute(
            text(
                "SELECT CAST(doc_id AS text), sha256, meta ->> :a, meta ->> :b FROM km.documents"
                " WHERE doc_id = ANY(CAST(:d AS uuid[]))"
            ),
            {"d": docs, "a": keys[0], "b": keys[1] if len(keys) > 1 else keys[0]},
        )
    }
    files = take_file_snapshot(
        source_roots=list(source_roots),
        raw_root=raw_root,
        derived_root=derived_root,
        recorded=recorded,
        record_subtrees=list(fsec.get("per_document_by_record", [])),
        record_key=str(fsec.get("record_doc_key", "doc_id")),
        hash_sources=hash_sources,
    )
    vectors = [
        [str(r[0]), str(r[1])]
        for r in conn.execute(
            text(
                "SELECT CAST(chunk_id AS text), CAST(embedding AS text) FROM km.chunks"
                " WHERE chunk_id = ANY(CAST(:c AS uuid[])) AND embedding IS NOT NULL ORDER BY 1 LIMIT :k"
            ),
            {"c": snap["chunk_ids"], "k": int(n_vectors)},
        )
    ]
    # RET.6's scan reads ask the route by NAME (store text): the predicted-retired and the control things' canonical names
    # at the snapshot go into this LOCAL-ONLY artefact (LANE.09: never into snapshot.json, never printed), keyed by id
    named = sorted(set(snap.get("scan_listable", [])) | set(snap["control_entities"]))
    files["entity_names"] = (
        {
            str(r[0]): str(r[1])
            for r in conn.execute(
                text(
                    "SELECT CAST(entity_id AS text), canonical_name FROM km.entities"
                    " WHERE entity_id = ANY(CAST(:e AS uuid[]))"
                ),
                {"e": named},
            )
        }
        if named
        else {}
    )
    snap["exposure"].update(file_exposure(files, snap["doc_rows"]))
    snap["exposure"]["vectors"] = len(vectors)
    return snap, files, vectors
