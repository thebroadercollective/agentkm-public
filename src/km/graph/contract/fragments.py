"""The SHARED SQL FRAGMENTS (DESIGN-KG r1.5 5.2 head: "the standing predicate, the hide predicate, the shown-tension
predicate and the waits-on-a-person predicate (1.8.2)"; LANE.06: written ONCE, here), the clause an index asks of its
readers (:func:`hidden_facts_predicate`), and the contract STATEMENTS more than one lane goes through, or whose
meaning a rule of the contract rests on.

Each predicate is a function of the table ALIAS the caller's statement uses (a plain SQL identifier, checked), so
one text serves every reader and the reader censuses (lane L2's for subject rows, lane L4's for the hide, lane L5's
for tensions) can match it literally. No predicate reads a lever: the CALLER decides whether a lever applies
(the [graph] levers are km.toml-only, read through :mod:`km.graph.contract.levers`).

WITH EVERY GRAPH LEVER OFF THREE OF THE FOUR ARE TODAY'S BEHAVIOUR on a store the graph has not written:
entities.standing is NULL on every row (the standing predicate passes it), claims.hidden_by is '{}' on every row
(the hide predicate passes it), tensions.machine_state is NULL (the shown-tension predicate reduces to today's
``visibility = 'user' AND status = 'open' AND NOT dismissed_spurious``). THE FOURTH, waits-on-a-person, adds
``retracted_at IS NULL`` (and ``NOT dismissed_spurious``), which today's readers do not all carry: lane L5's census
shows PER READER that its result set does not move before the reader takes the predicate, or records the change. The
ONE behaviour that holds with the levers
off is RETIREMENT (PLAN-W11DEL r1 AL-2.4; controller D-2133): a 'retired' row fails the standing predicate whatever
[graph].enabled says, so removal can go live before the test switch (CONTRACT-K3 section 6).
"""

from __future__ import annotations

import re

from km.graph.contract.vocab import STANDINGS_SCANNABLE

__all__ = [
    "ANCHOR_CARRIERS_SQL",
    "DECISION_PAIR_SQL",
    "DISTINCT_BLOCKS_MANY_SQL",
    "DISTINCT_BLOCKS_SQL",
    "INSERT_CANDIDATE_SQL",
    "MEMBER_KEYS_MANY_SQL",
    "MEMBER_KEYS_SQL",
    "MENTION_UNITS_SQL",
    "PERSON_DECISIONS_SQL",
    "PERSON_RECORDS_SQL",
    "UPSERT_MENTION_SQL",
    "hidden_facts_predicate",
    "hide_predicate",
    "key_holders_sql",
    "poles_exist_predicate",
    "shown_tension_predicate",
    "standing_predicate",
    "waits_on_a_person_predicate",
]

_ALIAS = re.compile(r"[a-z_][a-z0-9_]{0,30}")


def _alias(alias: str) -> str:
    if _ALIAS.fullmatch(alias) is None:
        raise ValueError("a predicate alias is a lower-case SQL identifier")
    return alias


def standing_predicate(alias: str = "e", *, include_terms: bool = True) -> str:
    """THE STANDING PREDICATE (DESIGN-KG 1.2 THE ONE ENFORCEMENT POINT): the subject rows a SCAN reader may list, and
    the far end a TRAVERSAL reader may reach. Passes 'entity' (and 'term' unless ``include_terms`` is False: the
    [graph].terms = "holder" treatment) and NULL (a row no rule has read yet: every row of today's store); fails
    'holder' and 'retired'. FOUND-BY-ID readers are exempt (they hold an id already)."""
    a = _alias(alias)
    allowed = (
        STANDINGS_SCANNABLE
        if include_terms
        else tuple(s for s in STANDINGS_SCANNABLE if s != "term")
    )
    listed = ", ".join(f"'{s}'" for s in allowed)
    return f"({a}.standing IS NULL OR {a}.standing IN ({listed}))"


def retired_predicate(alias: str = "e") -> str:
    """A row that was RETIRED (R-147-79): its id and row stay, no reader lists it, and nothing new may be bound to it."""
    return f"{_alias(alias)}.standing = 'retired'"


def evidence_docs(alias: str = "e") -> str:
    """SELECT of the documents with evidence on a row: facts, either relation end, name mentions -- what a demotion to
    'holder' counts (H-1: a holder is one document's; OI-1276). Correlated to ``alias``; duplicates are possible."""
    e = f"{_alias(alias)}.entity_id"
    return (
        f"SELECT c.doc_id FROM km.claims c WHERE c.entity_id = {e}"
        f" UNION ALL SELECT r.doc_id FROM km.relations r WHERE r.subj_id = {e} OR r.obj_id = {e}"
        f" UNION ALL SELECT m.doc_id FROM km.entity_mentions m WHERE m.entity_id = {e} AND m.listed_attach_id IS NULL"
    )


def key_holders_sql(*, include_terms: bool = True) -> str:
    """THE LIVE HOLDERS OF A KEY (DESIGN-KG 1.5.2; D-2184; C-30, D-2237; lane L2's key join): the entities a mention with
    this (language, name key) may join by code. Not a merged row, and none the standing predicate stops: a 'holder' or a
    'retired' row never is one, its alias rows gone or not (AL-2.5, whatever the levers say), nor a 'term' row when
    ``include_terms`` is False (:func:`standing_predicate`: [graph].terms = "holder"). Bind parameters: ``language``,
    ``name_key``. Column: entity_id. Both planes.

    A HOLDER HAS THE KEY AMONG ITS MEMBER KEYS (:data:`MEMBER_KEYS_SQL`), by an alias row or by a bound mention ALONE, and
    the two are holders alike (C-30): the survivor of a merge across two languages that share a spelling has one alias
    row, in one of them. It is found by its alias row of the SAME name key in the other language, so no statement reads
    every bound mention and no index is needed. THE ONE CONDITION: an entity with a bound mention of a name key has an
    alias row of that name key, in whatever language (THE ALIAS RULE, CONTRACT-K3 3.8, which every writer keeps).
    ``tongue`` walks the languages the alias rows carry, one index probe each (PostgreSQL 17 has no skip scan); the
    LIMIT and the OFFSET 0 keep both look-ups probes by entity_aliases_lang_name_key_idx and entity_mentions_entity_idx,
    whatever the statistics say."""
    return (
        "WITH RECURSIVE tongue(language) AS ("
        "(SELECT a.language FROM km.entity_aliases a ORDER BY a.language LIMIT 1)"
        " UNION ALL "
        "SELECT (SELECT a.language FROM km.entity_aliases a WHERE a.language > t.language ORDER BY a.language LIMIT 1)"
        " FROM tongue t WHERE t.language IS NOT NULL),"
        " holder AS ("
        "SELECT a.entity_id FROM km.entity_aliases a WHERE a.language = :language AND a.name_key = :name_key"
        " UNION "
        "SELECT n.entity_id FROM tongue t"
        " CROSS JOIN LATERAL (SELECT a.entity_id FROM km.entity_aliases a"
        " WHERE a.language = t.language AND a.name_key = :name_key OFFSET 0) n"
        " CROSS JOIN LATERAL (SELECT 1 FROM km.entity_mentions m WHERE m.entity_id = n.entity_id"
        # A sweep's attachment must never establish its own cross-language eligibility.
        " AND m.language = :language AND m.name_key = :name_key AND m.listed_attach_id IS NULL LIMIT 1) bound"
        " WHERE t.language <> :language)"
        " SELECT e.entity_id FROM holder h JOIN km.entities e ON e.entity_id = h.entity_id"
        f" WHERE e.merged_into IS NULL AND {standing_predicate('e', include_terms=include_terms)}"
        " ORDER BY e.entity_id"
    )


#: EVERY (language, name key) OF ONE ENTITY, its MEMBER KEYS: the keyed alias rows AND the mentions bound to it. THE ONE
#: READ of them, for both lanes (LinkSide.member_keys, lane L3a; the holder's side of the key join and of the
#: hard-identifier bind, lane L2). THE ALIAS ROWS ALONE ARE NOT ENOUGH (REVIEW-CF1b-FOLD2 MAJOR-A): km.entity_aliases
#: has one row per (entity, SPELLING), and both its writers (km.claims.merge:merge_entities, the alias upserts of
#: resolve and relate) leave that row its first language, so that a spelling two languages share, joined by the link
#: stage or bound by a hard identifier, is an alias of ONE of them, and only the mentions still carry the other; today's
#: unmerge, too, takes back an alias row that a later mention still rests on. A person's 'different' that does not know
#: such a key is undone by the next join by code. A listed-only mention (no subject row) and an alias row with no name
#: key give nothing. Bind parameter: ``entity_id``. Columns: language, name_key; unique, in CODE-POINT order whatever
#: the database's collation, which is the order LinkSide asks. No row: the entity has no name key, and nothing recorded
#: by names can concern it. Served by entity_aliases_pkey and entity_mentions_entity_idx. Both planes.
MEMBER_KEYS_SQL = (
    "SELECT k.language, k.name_key FROM ("
    "SELECT a.language, a.name_key FROM km.entity_aliases a"
    " WHERE a.entity_id = :entity_id AND a.name_key IS NOT NULL"
    " UNION "
    "SELECT m.language, m.name_key FROM km.entity_mentions m WHERE m.entity_id = :entity_id"
    # A swept retrieval address may outlive the borrowed alias until the next sweep.
    " AND m.listed_attach_id IS NULL"
    ') k ORDER BY k.language COLLATE "C", k.name_key COLLATE "C"'
)

#: :data:`MEMBER_KEYS_SQL` FOR MANY ENTITIES AT ONCE (D-IMPL-443, the OPEN census): the same two arms and the same
#: per-entity order, one statement for an array of ids instead of one statement a row. Rows of one entity are exactly
#: MEMBER_KEYS_SQL's rows for it, in its order (the UNION's duplicates are per entity since the id is a column).
#: Bind parameter: ``ids`` (uuid[]). Columns: entity_id, language, name_key. Both planes.
MEMBER_KEYS_MANY_SQL = (
    "SELECT k.entity_id, k.language, k.name_key FROM ("
    "SELECT a.entity_id, a.language, a.name_key FROM km.entity_aliases a"
    " WHERE a.entity_id = ANY(CAST(:ids AS uuid[])) AND a.name_key IS NOT NULL"
    " UNION "
    "SELECT m.entity_id, m.language, m.name_key FROM km.entity_mentions m"
    " WHERE m.entity_id = ANY(CAST(:ids AS uuid[]))"
    # s147-attach (D-3129) as in MEMBER_KEYS_SQL: a swept listing is no member key
    " AND m.listed_attach_id IS NULL"
    ') k ORDER BY k.entity_id, k.language COLLATE "C", k.name_key COLLATE "C"'
)


def hide_predicate(alias: str = "c") -> str:
    """THE HIDE PREDICATE (DESIGN-KG 1.7 THE HIDE): a fact is on the graph's surfaces iff it carries no hide reason.
    Every reader of facts on a graph surface takes it (lane L4's reader census). A hidden fact's PASSAGE stays
    retrievable as text: the predicate never filters chunks."""
    return f"{_alias(alias)}.hidden_by = '{{}}'::text[]"


def hidden_facts_predicate(alias: str = "c") -> str:
    """THE HIDDEN FACTS (lane L4's fill, restore and counts): the complement of :func:`hide_predicate`, and the LITERAL
    clause of the partial GIN index claims_hidden_by_idx. A statement that looks facts up by reason carries it beside
    its own test (``... AND c.hidden_by @> ARRAY[:reason]``): without it the planner reads the whole of km.claims."""
    return f"{_alias(alias)}.hidden_by <> '{{}}'::text[]"


def shown_tension_predicate(alias: str = "t", *, machine_show_param: str = "machine_show") -> str:
    """THE SHOWN-TENSION PREDICATE (DESIGN-KG 1.8.2 WHAT A USER SEES): a tension is shown when a PERSON made it
    visible (today's rule, unchanged) OR when the MACHINE disclosed or preferred it and the caller's boolean bind
    ``:<machine_show_param>`` is true.

    The caller computes that bind as: the owner's user-visibility lever on ([contradiction].user_visible) AND
    [graph.conflict].acts on AND at least one cell's 'conflict:<cell>:show' gate lit. The PER-CELL show gate is
    enforced at WRITE time (lane L5): an M-2 / M-3 act sets machine_state only while its cell's ':show' gate is lit,
    and a gate that goes dark re-evaluates (M-6) and clears the machine columns. The fragment reads no act row, so it
    runs unchanged on a personal store, where km.conflict_acts has no grant (GLOBAL_EMPTY) and machine_state is
    never set (R-147-80). Callers keep today's early return when user visibility is off. NULL-SAFE: it is true or
    false on every row (a NULL machine_state reads false, never NULL), so it may be negated or composed."""
    a = _alias(alias)
    p = _alias(machine_show_param)
    return (
        f"(NOT {a}.dismissed_spurious AND ("
        f"({a}.visibility = 'user' AND {a}.status = 'open')"
        f" OR (COALESCE({a}.machine_state IN ('disclosed', 'preferred'), false) AND {a}.retracted_at IS NULL"
        f" AND :{p})))"
    )


def poles_exist_predicate(alias: str = "t") -> str:
    """Every pole of a tension is still a row of km.claims (a superseded one is). Answers and pages pass over a conflict
    that lost a fact, whatever is left of it: its stored sentence was written from the fact that is gone (R-147-193)."""
    return (
        f"NOT EXISTS (SELECT 1 FROM unnest({_alias(alias)}.pole_claims) AS gone(id)"
        " WHERE NOT EXISTS (SELECT 1 FROM km.claims held WHERE held.claim_id = gone.id))"
    )


def waits_on_a_person_predicate(alias: str = "t") -> str:
    """THE WAITS-ON-A-PERSON PREDICATE (DESIGN-KG 1.8.2; the review's m-9): open tension work. Every reader that
    counts or lists open tension work takes it (the admin queue, the precision report, `km status`'s open counts:
    lane L5's census). A row the machine set aside, held, showed, superseded or retracted never reads as open work."""
    a = _alias(alias)
    return (
        f"({a}.status = 'open' AND {a}.machine_state IS NULL AND {a}.retracted_at IS NULL"
        f" AND NOT {a}.dismissed_spurious)"
    )


#: THE MENTION WRITE (DESIGN-KG 1.3; lane L2's resolve / relate, in the same transaction as the facts). The key is
#: (chunk_id, surface); a second write of the same key (a later pass, a replay) MERGES the marks and keeps the
#: stronger source and a bound subject row. Bind parameters: :meth:`km.graph.contract.rows.MentionRow.params`.
#: IT NEVER WEAKENS A ROW: a bound row stays bound, the stronger source stays. So it cannot UNBIND one: a detach
#: (DESIGN-KG 1.5.2), a demotion's re-pointing, and the row a personal hard delete leaves behind (ON DELETE SET NULL:
#: source 'claim_subject' or 'relation_end' with no subject row, a shape MentionRow refuses) each need lane L2's own
#: UPDATE, which sets entity_id and source together.
UPSERT_MENTION_SQL = (
    "INSERT INTO km.entity_mentions (chunk_id, surface, entity_id, doc_id, language, name_key, kinds, coarse_types,"
    " passes, n_records, char_start, char_end, match_count, source)"
    " VALUES (:chunk_id, :surface, :entity_id, :doc_id, :language, :name_key, CAST(:kinds AS text[]),"
    " CAST(:coarse_types AS text[]), CAST(:passes AS integer[]), :n_records, :char_start, :char_end, :match_count,"
    " :source)"
    " ON CONFLICT (chunk_id, surface) DO UPDATE SET"
    " entity_id = COALESCE(EXCLUDED.entity_id, km.entity_mentions.entity_id),"
    # A later fact or relation takes ownership, even when it confirms the same subject.
    " listed_attach_id = CASE WHEN EXCLUDED.entity_id IS NULL THEN km.entity_mentions.listed_attach_id END,"
    " kinds = ARRAY(SELECT DISTINCT x FROM unnest(km.entity_mentions.kinds || EXCLUDED.kinds) x ORDER BY x),"
    " coarse_types = ARRAY(SELECT DISTINCT x FROM unnest(km.entity_mentions.coarse_types || EXCLUDED.coarse_types) x"
    " ORDER BY x),"
    " passes = ARRAY(SELECT DISTINCT x FROM unnest(km.entity_mentions.passes || EXCLUDED.passes) x ORDER BY x),"
    " n_records = GREATEST(km.entity_mentions.n_records, EXCLUDED.n_records),"
    " source = CASE WHEN 'claim_subject' IN (km.entity_mentions.source, EXCLUDED.source) THEN 'claim_subject'"
    " WHEN 'relation_end' IN (km.entity_mentions.source, EXCLUDED.source) THEN 'relation_end'"
    " ELSE 'listed_only' END"
)

#: THE CANDIDATE WRITE (PLAN-K3 r0 PC-2; review of r1.5 text 5.6): resolve and relate (lane L2) hand a G-NAMESAKE or
#: G-HARDID pair to the link stage through THIS statement only; every other generator's rows (lane L3b's
#: propose_candidates) are written through it by the `link` handler's commit (lane L3a). One row
#: per (pair, generator): a second hand-over of the same pair and generator RE-HASHES the row's evidence (a changed
#: evidence hash is what re-opens an UNSURE pair, DESIGN-KG 1.5.5). Bind parameters:
#: :meth:`km.graph.contract.rows.CandidateRow.params`. NEVER ON A PERSONAL STORE (no grant: CONTRACT-K3 2.2).
INSERT_CANDIDATE_SQL = (
    "INSERT INTO km.link_candidates (entity_a, entity_b, name_key_a, name_key_b, language_a, language_b, cell,"
    " generator, evidence, evidence_chunk_ids, evidence_hash, score)"
    " VALUES (:entity_a, :entity_b, :name_key_a, :name_key_b, :language_a, :language_b, :cell, :generator,"
    " CAST(:evidence AS jsonb), CAST(:evidence_chunk_ids AS uuid[]), :evidence_hash, :score)"
    " ON CONFLICT (entity_a, entity_b, generator) DO UPDATE SET"
    " evidence = EXCLUDED.evidence, evidence_chunk_ids = EXCLUDED.evidence_chunk_ids,"
    " evidence_hash = EXCLUDED.evidence_hash, score = EXCLUDED.score, cell = EXCLUDED.cell, updated_at = now()"
    " WHERE km.link_candidates.evidence_hash IS DISTINCT FROM EXCLUDED.evidence_hash"
)

#: THE ONE READ OF km.entity_distinct (interface I-f; DESIGN-KG 1.5.4 V-DIFF, V-HUMAN; 1.9 r1.4): the recorded
#: DIFFERENTs that stand between ANY member of one side and ANY member of the other, a person's first. A MACHINE row
#: is live while its evidence is (evidence_lost_at IS NULL); a PERSON's row while its RECORD is not REVOKED (its
#: decision_id's km.link_decisions row has reverted_audit_id NULL; one probe of link_decisions_pkey a person's hit),
#: whatever evidence_lost_at says (CF-1d, P-2). The stored pair is ordered, the two sides are not, so both orientations
#: are read; each arm is served by entity_distinct_key_pair_idx. Bind parameters:
#: :func:`km.graph.contract.distinct.distinct_params` (parallel arrays a side; a mention is one key). Columns:
#: distinct_id, source, decision_id, same_key = :class:`km.graph.contract.distinct.DistinctHit`.
#: A ROW READ HERE IS NOT YET A BLOCK. ``same_key`` (the row's own two keys are EQUAL) says that two things share the
#: name, not which two. A PERSON's row is read THROUGH ITS RECORD (THE ANCHOR, CONTRACT-K3 3.8: its units and carriers,
#: :data:`PERSON_DECISIONS_SQL`, :data:`ANCHOR_CARRIERS_SQL`); what each row binds, in the link stage, the key join and
#: the hard-identifier bind, a person's and a machine's, is km.graph.contract.distinct's rule, as is which key pairs a
#: decision is stored under. NEVER ON A PERSONAL STORE (no grant: CONTRACT-K3 2.2).
DISTINCT_BLOCKS_SQL = (
    "WITH a AS (SELECT DISTINCT * FROM unnest(CAST(:languages_a AS text[]), CAST(:name_keys_a AS text[]))"
    " AS u(language, name_key)),"
    " b AS (SELECT DISTINCT * FROM unnest(CAST(:languages_b AS text[]), CAST(:name_keys_b AS text[]))"
    " AS u(language, name_key)),"
    " hit AS ("
    "SELECT d.distinct_id, d.source, d.decision_id, d.evidence_lost_at,"
    " (d.language_a = d.language_b AND d.name_key_a = d.name_key_b) AS same_key FROM a"
    " JOIN km.entity_distinct d ON d.language_a = a.language AND d.name_key_a = a.name_key"
    " JOIN b ON d.language_b = b.language AND d.name_key_b = b.name_key"
    " UNION "
    "SELECT d.distinct_id, d.source, d.decision_id, d.evidence_lost_at,"
    " (d.language_a = d.language_b AND d.name_key_a = d.name_key_b) AS same_key FROM b"
    " JOIN km.entity_distinct d ON d.language_a = b.language AND d.name_key_a = b.name_key"
    " JOIN a ON d.language_b = a.language AND d.name_key_b = a.name_key)"
    " SELECT h.distinct_id, h.source, h.decision_id, h.same_key FROM hit h"
    " WHERE (h.source = 'person' AND NOT EXISTS (SELECT 1 FROM km.link_decisions l"
    " WHERE l.decision_id = h.decision_id AND l.mode = 'person' AND l.reverted_audit_id IS NOT NULL))"
    " OR (h.source <> 'person' AND h.evidence_lost_at IS NULL)"
    " ORDER BY (h.source = 'person') DESC, h.distinct_id"
)

#: :data:`DISTINCT_BLOCKS_SQL` FOR MANY PAIRS AT ONCE (D-IMPL-443, the OPEN census): every side's keys carry the index
#: ``i`` of its pair, and a side meets only the other side of its own pair; the same two arms, the same filter of a
#: person's revoked record and of a machine's lost evidence, the same order within a pair. Rows of pair ``i`` are exactly
#: DISTINCT_BLOCKS_SQL's rows for that pair's two key sets (an empty side gives none, as distinct_params refuses to ask).
#: Bind parameters: ``ia``, ``languages_a``, ``name_keys_a``, ``ib``, ``languages_b``, ``name_keys_b`` (parallel
#: arrays, one element a key). Columns: i, distinct_id, source, decision_id, same_key. NEVER ON A PERSONAL STORE.
DISTINCT_BLOCKS_MANY_SQL = (
    "WITH a AS (SELECT DISTINCT * FROM unnest(CAST(:ia AS int[]), CAST(:languages_a AS text[]),"
    " CAST(:name_keys_a AS text[])) AS u(i, language, name_key)),"
    " b AS (SELECT DISTINCT * FROM unnest(CAST(:ib AS int[]), CAST(:languages_b AS text[]),"
    " CAST(:name_keys_b AS text[])) AS u(i, language, name_key)),"
    " hit AS ("
    "SELECT a.i, d.distinct_id, d.source, d.decision_id, d.evidence_lost_at,"
    " (d.language_a = d.language_b AND d.name_key_a = d.name_key_b) AS same_key FROM a"
    " JOIN km.entity_distinct d ON d.language_a = a.language AND d.name_key_a = a.name_key"
    " JOIN b ON b.i = a.i AND d.language_b = b.language AND d.name_key_b = b.name_key"
    " UNION "
    "SELECT b.i, d.distinct_id, d.source, d.decision_id, d.evidence_lost_at,"
    " (d.language_a = d.language_b AND d.name_key_a = d.name_key_b) AS same_key FROM b"
    " JOIN km.entity_distinct d ON d.language_a = b.language AND d.name_key_a = b.name_key"
    " JOIN a ON a.i = b.i AND d.language_b = a.language AND d.name_key_b = a.name_key)"
    " SELECT h.i, h.distinct_id, h.source, h.decision_id, h.same_key FROM hit h"
    " WHERE (h.source = 'person' AND NOT EXISTS (SELECT 1 FROM km.link_decisions l"
    " WHERE l.decision_id = h.decision_id AND l.mode = 'person' AND l.reverted_audit_id IS NOT NULL))"
    " OR (h.source <> 'person' AND h.evidence_lost_at IS NULL)"
    " ORDER BY h.i, (h.source = 'person') DESC, h.distinct_id"
)

#: THE UNITS OF ONE ENTITY (THE ANCHOR, CONTRACT-K3 3.8; FRAGMENT-P-ANCHOR r1.1 S-1): the (document sha256, language, name
#: key) of every mention bound to it, unique, in CODE-POINT order whatever the database's collation (the order a person's
#: record stores them in). Read by the writer of a person's record (lane L3a) AFTER the two rows' locks, after the act has
#: restored or moved the mentions. Bind parameter: ``entity_id``. Columns: sha256, language, name_key. Served by
#: entity_mentions_entity_idx and documents_pkey. (DISTINCT with ORDER BY ... COLLATE in one SELECT is refused by
#: PostgreSQL: hence the subquery, as MEMBER_KEYS_SQL has it.) NEVER ON A PERSONAL STORE: no code of a person's record
#: runs there (its key join reads no record).
MENTION_UNITS_SQL = (
    "SELECT u.sha256, u.language, u.name_key FROM (SELECT DISTINCT doc.sha256, m.language, m.name_key"
    " FROM km.entity_mentions m JOIN km.documents doc ON doc.doc_id = m.doc_id WHERE m.entity_id = :entity_id) u"
    ' ORDER BY u.sha256 COLLATE "C", u.language COLLATE "C", u.name_key COLLATE "C"'
)

#: THE STANDING RECORDS OF A PERSON behind the hits of :data:`DISTINCT_BLOCKS_SQL` (R-1): mode 'person', not revoked.
#: Bind parameter: ``decision_ids`` (the person's hits' decision ids). Columns: decision_id, entity_a, entity_b, evidence
#: (:meth:`km.graph.contract.distinct.PersonRecord.from_row`). A hit whose record is not here reads WIDE (fail safe). Served
#: by link_decisions_pkey. NEVER ON A PERSONAL STORE (no grant).
PERSON_DECISIONS_SQL = (
    "SELECT l.decision_id, l.entity_a, l.entity_b, l.evidence FROM km.link_decisions l"
    " WHERE l.decision_id = ANY(CAST(:decision_ids AS bigint[])) AND l.mode = 'person'"
    " AND l.reverted_audit_id IS NULL ORDER BY l.decision_id"
)

#: The statuses of a km.documents row whose mentions are bound, or will be before its pass or re-ingest ends: a side
#: with a unit of such a document is PRESENT (FRAGMENT-P-ANCHOR r1.1 S-2; 'quarantined', 'rejected' and 'superseded'
#: documents are never bound again).
_IN_STORE = "('intake', 'processing', 'active', 'degraded')"

#: WHO CARRIES EACH SIDE OF A PERSON's RECORD NOW (THE ANCHOR, CONTRACT-K3 3.8; FRAGMENT-P-ANCHOR r1.1 section 3). Bind
#: parameter: ``decision_ids``. Columns: decision_id, side ('a' | 'b'), unit_no, entity_id, doc_in_store. TWO ARMS:
#:   BY UNIT   each unit of units_a / units_b, unit_no = its place in the list (from 1): ONE ROW A LIVE ROW THAT HOLDS A
#:             BOUND MENTION OF IT (the mention's document has the unit's sha256, its language and name key are the
#:             unit's), and ONE row with entity_id NULL for a unit no live row holds; doc_in_store = a km.documents row
#:             with that sha256 is in the store (_IN_STORE). The mentions are looked up WITH their live rows in one lateral
#:             probe, so that a unit held only by a merged-away row still gives its row (with entity_id NULL).
#:   BY ROW    (unit_no NULL, doc_in_store NULL) for each side named in the record's "arms": entity_a / entity_b followed
#:             through merged_into one side at a time (a side whose row is gone still gives the other), when the row it
#:             ends in is live.
#: LIVE = merged_into IS NULL and standing IS DISTINCT FROM 'retired': a 'holder' or a 'term' row carries (a wider carrier
#: set only blocks more). Indexes: link_decisions_pkey, documents_sha256_key, entity_mentions_doc_lang_key_idx,
#: entities_pkey, a unit at a time: both look-ups are LATERAL probes (the document by its unique sha256, LIMIT 1), so that
#: no statistic turns them into a scan of km.documents (pinned at store size, test_contract_indexes.py). :func:`km.graph.contract.distinct.record_views` builds the views from these rows. NEVER ON
#: A PERSONAL STORE (no grant).
ANCHOR_CARRIERS_SQL = (
    "WITH RECURSIVE rec AS ("
    "SELECT l.decision_id, l.entity_a, l.entity_b, l.evidence -> 'extra' -> 'person_different' AS p"
    " FROM km.link_decisions l WHERE l.decision_id = ANY(CAST(:decision_ids AS bigint[])) AND l.mode = 'person'),"
    " unit AS ("
    "SELECT r.decision_id, s.side, u.n AS unit_no, u.elem ->> 0 AS sha256, u.elem ->> 1 AS language,"
    " u.elem ->> 2 AS name_key FROM rec r"
    " CROSS JOIN LATERAL (VALUES ('a', r.p -> 'units_a'), ('b', r.p -> 'units_b')) AS s(side, units)"
    " CROSS JOIN LATERAL jsonb_array_elements(COALESCE(s.units, CAST('[]' AS jsonb))) WITH ORDINALITY AS u(elem, n)),"
    " by_unit AS ("
    "SELECT u.decision_id, u.side, u.unit_no, h.entity_id,"
    f" COALESCE(CAST(doc.status AS text) IN {_IN_STORE}, false) AS doc_in_store FROM unit u"
    " LEFT JOIN LATERAL (SELECT d.doc_id, d.status FROM km.documents d WHERE d.sha256 = u.sha256 LIMIT 1) doc ON true"
    " LEFT JOIN LATERAL (SELECT DISTINCT m.entity_id FROM km.entity_mentions m"
    " JOIN km.entities e ON e.entity_id = m.entity_id"
    " WHERE m.doc_id = doc.doc_id AND m.language = u.language AND m.name_key = u.name_key"
    " AND e.merged_into IS NULL AND e.standing IS DISTINCT FROM 'retired') h ON true),"
    " arm AS ("
    "SELECT r.decision_id, s.side, s.entity_id FROM rec r"
    " CROSS JOIN LATERAL (VALUES ('a', r.entity_a), ('b', r.entity_b)) AS s(side, entity_id)"
    " WHERE EXISTS (SELECT 1 FROM jsonb_array_elements_text(COALESCE(r.p -> 'arms', CAST('[]' AS jsonb))) x"
    " WHERE x = s.side)"
    " UNION "
    "SELECT arm.decision_id, arm.side, e.merged_into FROM arm JOIN km.entities e ON e.entity_id = arm.entity_id"
    " WHERE e.merged_into IS NOT NULL),"
    " by_row AS ("
    "SELECT arm.decision_id, arm.side, CAST(NULL AS bigint) AS unit_no, arm.entity_id,"
    " CAST(NULL AS boolean) AS doc_in_store FROM arm JOIN km.entities e ON e.entity_id = arm.entity_id"
    " WHERE e.merged_into IS NULL AND e.standing IS DISTINCT FROM 'retired')"
    " SELECT decision_id, side, unit_no, entity_id, doc_in_store FROM by_unit"
    " UNION ALL "
    "SELECT decision_id, side, unit_no, entity_id, doc_in_store FROM by_row"
    " ORDER BY 1, 2, 3 NULLS LAST, 4 NULLS FIRST"
)

#: EVERY RECORD OF A PERSON, standing and revoked (the list: `km graph distinct list`, `km status`, the health check
#: graph.person_distinct, the rebuild's digest; NEVER a join or a merge). Columns: decision_id, entity_a, entity_b,
#: decided_at, reverted_audit_id, evidence. THE ONE READ WITH NO INDEX (FRAGMENT-P-ANCHOR r1.1 m-8 (b)): a scan of
#: km.link_decisions, pinned cheap at store size by tests/integration/graph/test_contract_indexes.py. NEVER ON A PERSONAL
#: STORE (no grant).
PERSON_RECORDS_SQL = (
    "SELECT l.decision_id, l.entity_a, l.entity_b, l.decided_at, l.reverted_audit_id, l.evidence"
    " FROM km.link_decisions l WHERE l.mode = 'person' ORDER BY l.decision_id"
)

#: THE TWO ENTITIES OF A DECISION AS THEY STAND NOW (D-2184; the link stage, for a MACHINE's DIFFERENT of two equal
#: keys): each side of km.link_decisions followed through merged_into to the row that stands today. Bind parameter:
#: ``decision_ids``. Columns: decision_id, entity_a, entity_b. A decision with a side that no longer exists gives no
#: row. Cycle-safe (UNION). NEVER ON A PERSONAL STORE (no grant).
DECISION_PAIR_SQL = (
    "WITH RECURSIVE side AS ("
    "SELECT l.decision_id, s.side, s.entity_id FROM km.link_decisions l"
    " CROSS JOIN LATERAL (VALUES ('a', l.entity_a), ('b', l.entity_b)) AS s(side, entity_id)"
    " WHERE l.decision_id = ANY(CAST(:decision_ids AS bigint[]))"
    " UNION "
    "SELECT side.decision_id, side.side, e.merged_into FROM side"
    " JOIN km.entities e ON e.entity_id = side.entity_id WHERE e.merged_into IS NOT NULL),"
    " now AS (SELECT side.* FROM side JOIN km.entities e ON e.entity_id = side.entity_id"
    " WHERE e.merged_into IS NULL)"
    " SELECT a.decision_id, a.entity_id AS entity_a, b.entity_id AS entity_b FROM now a"
    " JOIN now b ON b.decision_id = a.decision_id AND b.side = 'b' WHERE a.side = 'a'"
    " ORDER BY a.decision_id"
)
