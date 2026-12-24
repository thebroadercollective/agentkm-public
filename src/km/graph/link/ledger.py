"""THE DECISION LEDGER, km.link_decisions (DESIGN-KG r1.6 1.5.5 EVERY DECISION ROW, THE CACHE; CONTRACT-K3 3.8 WHAT A HIT
WRITES, C-19; lane L3a's table): the candidate rows the stage writes, the decision rows, the cache look-up, and the pairs a
PERSON took apart.

THE KEY OF THE CACHE is the two sides' own name keys, in either order, the cell and the evidence hash: equal on every copy of
the store. Not read: a veto (run again each time), a decision whose evidence was lost, one whose merge a person took apart.
Only a machine answer from the requested scoring plane AND root is a hit (either verdict); a REPLAY asks for no root
(it has none to ask: a recorded row answers under its OWN, which the gate is compared with). This is separate from
standing negatives, checked before lookup, and from :func:`km.graph.link.cells.refusal` at application.

A row names the two sides as they stood when it was decided. No model text is in it: answers, confidences, labels."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import Connection, text

from km.claims.adjudication.actors import HUMAN_ACTOR_SQL
from km.graph.contract.distinct import distinct_params
from km.graph.contract.fragments import DECISION_PAIR_SQL, DISTINCT_BLOCKS_SQL, INSERT_CANDIDATE_SQL
from km.graph.contract.link import LinkPair
from km.graph.contract.rows import CandidateRow, Evidence, NameKey, evidence_hash
from km.graph.contract.vocab import LINK_VERDICTS, MACHINE_DECISION_MODES, require
from km.graph.link.sides import Whole

__all__ = [
    "COMMITTED_SQL",
    "KEPT_THOUGH",
    "NOT_COMMITTED",
    "PERSON_ACT_SQL",
    "REFUSED_AT_COMMIT",
    "REFUSED_ROW_SQL",
    "REPLACED_ROW_SQL",
    "SET_ASIDE_ROW_SQL",
    "UNHEARD_ROW_SQL",
    "WAITS",
    "Answers",
    "Cached",
    "MayBeOne",
    "Saved",
    "SavedKey",
    "Scored",
    "answers_so_far",
    "cached",
    "cached_many",
    "distinct_rows",
    "drop_marks",
    "evidence_from_json",
    "local_row",
    "mark_applied",
    "may_be_one",
    "note_kept",
    "note_waits",
    "pairs_near",
    "standing",
    "standing_veto",
    "stored_candidates",
    "taken_apart",
    "write_candidates",
    "write_decision",
    "clear_refused",
    "commit_answer",
    "refuse_saved",
    "save_answer",
    "saved_answers",
    "saved_key",
]

#: An audit row of a person's decision about the pair: what the row says of itself (``by``, D-2262), and for a row from
#: before that word, its actor (a blank one counts as a person: OI-963).
PERSON_ACT_SQL: Final = f"(ref ->> 'by' = 'person' OR (ref ->> 'by' IS NULL AND {HUMAN_ACTOR_SQL}))"

#: D-3155 (REVIEW-unheard m3, its re-review's m-a): the key in ``replicates`` that notes a FRESH answer the commit did not act
#: on (apply._Commit._log_answer: a veto first firing at the commit, a join not made, a person's act, keyless, not live,
#: stale, one row now), its value the commit's counter. The row is logged so that a replay finds it (D-3075); it is no
#: decided answer. The note is the commit's own: a later commit that takes the row from the log and acts on it
#: (``_decided``) lifts it (:func:`clear_refused`). Rows logged before D-3155 carry no note.
REFUSED_AT_COMMIT: Final = "refused_at_commit"

#: OI-1368: the key in ``replicates`` that marks an answer a re-ask batch has WRITTEN DOWN BETWEEN ITS ROUNDS and not yet
#: committed (km.graph.link.reask), its value the batch's job id. NO DECISION YET: for every reader but that batch's own plan
#: the pair is open, nothing is joined or kept apart on it, and it travels nowhere. The batch's one commit turns the row into
#: the decision it would have written (:func:`commit_answer`), so a mark that stands is work that was stopped.
NOT_COMMITTED: Final = "answered_in_batch"
#: THE ROW IS A DECISION (or a veto, or a person's), NULL-safe; ``{0}`` a table alias with its dot, or nothing
COMMITTED_SQL: Final = f"({{0}}replicates ->> '{NOT_COMMITTED}') IS NULL"

#: The key in ``replicates`` that notes a SAME held for an edition the model was not heard on (OI-1362, D-3735): the pair is
#: open for the census until that edition is answered, and its own answer is taken from the log. Gone with the join, or
#: when another SAME holds it for good.
WAITS: Final = "waits_for_an_edition"

#: The readers' predicates over one km.link_decisions row (no table alias), each NULL-safe (``replicates`` may be NULL). A
#: split MARKED unheard (D-3075, D-3076; plan._unheard: verdict 'unsure' and replicates.unheard true) is open work for
#: recheck-open; it counts as unheard first, so the two kinds never overlap where a marked split was also refused.
UNHEARD_ROW_SQL: Final = "(verdict = 'unsure' AND COALESCE(replicates ->> 'unheard', '') = 'true')"
#: A pair the short first question set aside ([graph.link].short, R-147-341): 'unsure', said on a glance.
SET_ASIDE_ROW_SQL: Final = "(verdict = 'unsure' AND (replicates -> 'short') IS NOT NULL)"
REFUSED_ROW_SQL: Final = (
    f"((replicates ->> '{REFUSED_AT_COMMIT}') IS NOT NULL AND NOT {UNHEARD_ROW_SQL})"
)
#: REVIEW prescreen m1: the row (table alias ``d``) is no longer the newest of its key: a later row stands where the cache
#: (:data:`_CACHED_SQL`) looks it up (the same evidence hash, cell, two names either way round, scoring plane and root;
#: no veto, evidence not lost, not taken apart by a person), so that row, not this one, is what the log now holds for the
#: ask. A marked split so replaced (a pair recheck-open merged or decided, or marked again) is no open work.
REPLACED_ROW_SQL: Final = (
    "EXISTS (SELECT 1 FROM km.link_decisions n WHERE n.evidence_hash = d.evidence_hash AND n.cell = d.cell"
    " AND n.decision_id > d.decision_id AND n.veto IS NULL AND n.evidence_lost_at IS NULL AND n.mode <> 'person'"
    f" AND {COMMITTED_SQL.format('n.')}"
    " AND n.scoring_sha IS NOT DISTINCT FROM d.scoring_sha AND n.engine_root IS NOT DISTINCT FROM d.engine_root"
    " AND ((n.language_a = d.language_a AND n.name_key_a = d.name_key_a AND n.language_b = d.language_b"
    " AND n.name_key_b = d.name_key_b) OR (n.language_a = d.language_b AND n.name_key_a = d.name_key_b"
    " AND n.language_b = d.language_a AND n.name_key_b = d.name_key_a))"
    " AND NOT EXISTS (SELECT 1 FROM km.audit_log WHERE id = n.reverted_audit_id AND "
    + PERSON_ACT_SQL
    + "))"
)


def evidence_from_json(raw: Mapping[str, Any]) -> Evidence:
    return Evidence(
        chunk_ids=tuple(uuid.UUID(c) for c in raw.get("chunk_ids") or ()),
        claim_ids=tuple(raw.get("claim_ids") or ()),
        mention_keys=tuple((uuid.UUID(c), s) for c, s in raw.get("mention_keys") or ()),
        extra=dict(raw.get("extra") or {}),
    )


# ---------------------------------------------------------------------------------------------------------- candidates

_CANDIDATE_ID_SQL = text(
    "SELECT candidate_id FROM km.link_candidates WHERE entity_a = :entity_a AND entity_b = :entity_b"
    " AND generator = :generator"
)
_FAMILY = (
    "fam AS (SELECT CAST(u.id AS uuid) AS root, CAST(u.id AS uuid) AS entity_id"
    " FROM unnest(CAST(:ids AS uuid[])) AS u(id)"
    " UNION SELECT fam.root, e.entity_id FROM km.entities e JOIN fam ON e.merged_into = fam.entity_id)"
)
_STORED = (
    " SELECT x.root AS a, y.root AS b, c.entity_a, c.entity_b, c.generator, c.evidence,"
    " floor(extract(epoch FROM statement_timestamp() - c.created_at)) AS age_seconds"
    " FROM fam x JOIN km.link_candidates c ON c.entity_a = x.entity_id JOIN fam y ON y.entity_id = c.entity_b"
    " WHERE x.root <> y.root ORDER BY c.candidate_id"
)
_STORED_SQL = text(f"WITH RECURSIVE {_FAMILY}{_STORED}")
# Follow each candidate endpoint up once, even when many generators named it. The stored cell is provisional.
_ALL_STORED_SQL = text(
    "WITH RECURSIVE up AS (SELECT id AS entity_id, id AS root FROM ("
    " SELECT entity_a AS id FROM km.link_candidates UNION SELECT entity_b FROM km.link_candidates) endpoints"
    " UNION SELECT up.entity_id, e.merged_into FROM up JOIN km.entities e ON e.entity_id = up.root"
    " WHERE e.merged_into IS NOT NULL), fam AS (SELECT up.* FROM up JOIN km.entities e ON e.entity_id = up.root"
    " WHERE e.merged_into IS NULL)" + _STORED
)


_MEMBERS_SQL = text(f"WITH RECURSIVE {_FAMILY} SELECT DISTINCT entity_id FROM fam")
_ENDS_SQL = text("SELECT DISTINCT entity_a AS a, entity_b AS b FROM km.link_candidates")
#: handed over as a list, not joined to the recursion: the planner takes a recursion for thousands of rows
_ENDS_NEAR_SQL = text(
    "SELECT entity_a AS a, entity_b AS b FROM km.link_candidates WHERE entity_a = ANY(CAST(:ids AS uuid[]))"
    " UNION SELECT entity_a, entity_b FROM km.link_candidates WHERE entity_b = ANY(CAST(:ids AS uuid[]))"
)
_NOW_SQL = text(
    "WITH RECURSIVE up AS (SELECT CAST(u.id AS uuid) AS id, CAST(u.id AS uuid) AS at"
    " FROM unnest(CAST(:ids AS uuid[])) AS u(id) UNION SELECT up.id, e.merged_into FROM up"
    " JOIN km.entities e ON e.entity_id = up.at WHERE e.merged_into IS NOT NULL)"
    " SELECT up.id, up.at FROM up JOIN km.entities e ON e.entity_id = up.at WHERE e.merged_into IS NULL"
)


def pairs_near(conn: Connection, ids: Iterable[uuid.UUID] | None) -> set[frozenset[uuid.UUID]]:
    """The stored pairs of today's rows with a side among ``ids`` (merged rows of theirs included); ``None``: every one."""
    if ids is None:
        ends = conn.execute(_ENDS_SQL).all()
    else:
        members = conn.execute(_MEMBERS_SQL, {"ids": sorted(set(ids), key=str)}).scalars().all()
        ends = conn.execute(_ENDS_NEAR_SQL, {"ids": members}).all()
    now = standing(conn, {e for r in ends for e in (r.a, r.b)})
    pairs = (frozenset((now[r.a], now[r.b])) for r in ends if r.a in now and r.b in now)
    return {p for p in pairs if len(p) == 2}


def standing(conn: Connection, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
    """The row each of these is part of now; one the store no longer has is left out."""
    return {r.id: r.at for r in conn.execute(_NOW_SQL, {"ids": sorted(set(ids), key=str)})}


def write_candidates(
    conn: Connection, rows: Iterable[CandidateRow]
) -> dict[tuple[frozenset[uuid.UUID], str], int]:
    """The rows, in the order given, by the contract's one statement; each one's id by its pair and generator."""
    out: dict[tuple[frozenset[uuid.UUID], str], int] = {}
    for row in rows:
        params = row.params()
        conn.execute(text(INSERT_CANDIDATE_SQL), params)
        key = (frozenset((row.entity_a, row.entity_b)), row.generator)
        out[key] = conn.execute(
            _CANDIDATE_ID_SQL, {k: params[k] for k in ("entity_a", "entity_b", "generator")}
        ).scalar_one()
    return out


@dataclass(frozen=True)
class StoredCandidate:
    """A candidate row with each side followed to the one of the asked rows it has become part of."""

    a: uuid.UUID
    b: uuid.UUID
    #: the row's own key
    entities: frozenset[uuid.UUID]
    generator: str
    evidence: Evidence
    age_seconds: int = 0


def stored_candidates(conn: Connection, ids: Iterable[uuid.UUID] | None) -> list[StoredCandidate]:
    """Rows between these wholes, including merged members. None: census of all wholes still apart."""
    rows = (
        conn.execute(_ALL_STORED_SQL)
        if ids is None
        else conn.execute(_STORED_SQL, {"ids": sorted(set(ids), key=str)})
    )
    return [
        StoredCandidate(
            r.a,
            r.b,
            frozenset((r.entity_a, r.entity_b)),
            r.generator,
            evidence_from_json(r.evidence),
            max(0, int(r.age_seconds)),
        )
        for r in rows
    ]


# ----------------------------------------------------------------------------------------------------------- decisions


@dataclass(frozen=True)
class Scored:
    """What a decision was made with; all ``None`` for a veto: code decided."""

    replicates: Mapping[str, Any] | None = None
    config_sha: str | None = None
    scoring_sha: str | None = None
    engine_root: str | None = None


_INSERT_SQL = text(
    "INSERT INTO km.link_decisions (candidate_id, entity_a, entity_b, name_key_a, name_key_b, language_a, language_b,"
    " cell, generators, evidence, evidence_chunk_ids, evidence_hash, verdict, veto, replicates, config_sha, scoring_sha,"
    " engine_root, mode, imported_from) VALUES (:candidate_id, :entity_a, :entity_b, :name_key_a, :name_key_b,"
    " :language_a, :language_b, :cell, CAST(:generators AS text[]), CAST(:evidence AS jsonb),"
    " CAST(:chunks AS uuid[]), :hash, :verdict, :veto, CAST(:replicates AS jsonb), :config_sha, :scoring_sha,"
    " :engine_root, :mode, :imported_from) RETURNING decision_id"
)


def write_decision(
    conn: Connection,
    pair: LinkPair,
    *,
    cell: str,
    verdict: str,
    mode: str,
    veto: str | None = None,
    scored: Scored | None = None,
    candidate_id: int | None = None,
    imported_from: str | None = None,
) -> int:
    require(verdict, LINK_VERDICTS, "link_decisions.verdict")
    # the plane writes the MACHINE's decisions only: a person's record (mode 'person') is its writer's (CF-1d)
    require(mode, MACHINE_DECISION_MODES, "link_decisions.mode")
    s = scored or Scored()
    a, b = pair.ordered()
    return conn.execute(
        _INSERT_SQL,
        {
            "candidate_id": candidate_id,
            "entity_a": a.entity_id,
            "entity_b": b.entity_id,
            "name_key_a": a.key[1],
            "name_key_b": b.key[1],
            "language_a": a.key[0],
            "language_b": b.key[0],
            "cell": cell,
            "generators": sorted(pair.generators),
            "evidence": json.dumps(pair.evidence.as_json(), sort_keys=True, ensure_ascii=False),
            "chunks": list(pair.evidence.all_chunk_ids()),
            "hash": evidence_hash(pair.evidence),
            "verdict": verdict,
            "veto": veto,
            "replicates": None
            if s.replicates is None
            else json.dumps(s.replicates, sort_keys=True),
            "config_sha": s.config_sha,
            "scoring_sha": s.scoring_sha,
            "engine_root": s.engine_root,
            "mode": mode,
            "imported_from": imported_from,
        },
    ).scalar_one()


# ------------------------------------------------------------------------- the answers of a batch that has not committed


@dataclass(frozen=True)
class Saved:
    """An answer marked :data:`NOT_COMMITTED`: ``scored`` without the mark, as the plan had it."""

    decision_id: int
    verdict: str
    scored: Scored
    cell: str


#: What an answer is found again by: the two rows, their names, the cell, the evidence hash and the engine root. The rows
#: too, which :data:`_CACHED_SQL` leaves out: a saved row becomes the decision of its own pair and of no other.
SavedKey = tuple[frozenset[uuid.UUID], frozenset[NameKey], str, str, str]


def saved_key(pair: LinkPair, cell: str, root: str) -> SavedKey:
    a, b = pair.a, pair.b
    ids, names = frozenset((a.entity_id, b.entity_id)), frozenset((a.key, b.key))
    return ids, names, cell, evidence_hash(pair.evidence), root


def save_answer(
    conn: Connection, pair: LinkPair, *, cell: str, verdict: str, scored: Scored, job: int
) -> int:
    """'shadow': whatever the gate says, nothing is applied from it."""
    marked = {**(scored.replicates or {}), NOT_COMMITTED: str(job)}
    return write_decision(
        conn, pair, cell=cell, verdict=verdict, mode="shadow",
        scored=Scored(marked, scored.config_sha, scored.scoring_sha, scored.engine_root),
    )  # fmt: skip


#: No index leads to the marked rows: one pass over the log, asked once a batch, before its plan and under no lock.
_SAVED_SQL = text(
    "SELECT decision_id, entity_a, entity_b, name_key_a, name_key_b, language_a, language_b, cell, evidence_hash, verdict,"
    " replicates, config_sha, scoring_sha, engine_root FROM km.link_decisions d"
    f" WHERE (replicates ->> '{NOT_COMMITTED}') IS NOT NULL AND scoring_sha = :sha AND veto IS NULL"
    f" AND evidence_lost_at IS NULL AND NOT {REPLACED_ROW_SQL} ORDER BY decision_id"
)


def saved_answers(conn: Connection, scoring_sha: str) -> dict[SavedKey, Saved]:
    """Every answer that waits for a commit, this batch's and those of one that failed for good; the newest of a key, and
    none that a later decision of its key has taken the place of."""
    out: dict[SavedKey, Saved] = {}
    for r in conn.execute(_SAVED_SQL, {"sha": scoring_sha}):
        names = frozenset(((r.language_a, r.name_key_a), (r.language_b, r.name_key_b)))
        said = {k: v for k, v in r.replicates.items() if k != NOT_COMMITTED}
        ids = frozenset((r.entity_a, r.entity_b))
        out[ids, names, r.cell, r.evidence_hash, r.engine_root] = Saved(
            r.decision_id,
            r.verdict,
            Scored(said, r.config_sha, r.scoring_sha, r.engine_root),
            r.cell,
        )
    return out


_COMMIT_ANSWER_SQL = text(
    "UPDATE km.link_decisions d SET mode = :mode, replicates = CAST(:replicates AS jsonb), candidate_id = :candidate_id,"
    f" decided_at = now() WHERE decision_id = :d AND (replicates ->> '{NOT_COMMITTED}') IS NOT NULL"
    f" AND NOT {REPLACED_ROW_SQL} RETURNING decision_id"
)


def commit_answer(
    conn: Connection, decision_id: int, scored: Scored, *, mode: str, candidate_id: int | None
) -> bool:
    """The saved row becomes the decision, in the place of a new row: the same answer on the same evidence, now with the mode
    and the notes of this commit. Its evidence is left as it stands (a removal may have reduced it since). False: the
    mark is gone, or another commit has written a later row of the key, which the cache would go on reading: this answer
    needs a row of its own."""
    require(mode, MACHINE_DECISION_MODES, "link_decisions.mode")
    said = json.dumps(scored.replicates or {}, sort_keys=True)
    values = {"d": decision_id, "mode": mode, "replicates": said, "candidate_id": candidate_id}
    return conn.execute(_COMMIT_ANSWER_SQL, values).first() is not None


_REFUSE_SAVED_SQL = text(
    f"UPDATE km.link_decisions SET mode = :mode, replicates = replicates - '{NOT_COMMITTED}'"
    f" || jsonb_build_object('{REFUSED_AT_COMMIT}', CAST(:w AS text)), decided_at = now()"
    f" WHERE decision_id = ANY(CAST(:ids AS bigint[])) AND (replicates ->> '{NOT_COMMITTED}') IS NOT NULL"
)


def refuse_saved(conn: Connection, ids: Iterable[int], why: str, *, mode: str) -> int:
    """Saved answers the batch's plan had no more use for (a side moved while it was stopped): logged as refused, as an
    answer is that the commit finds stale (:data:`REFUSED_AT_COMMIT`), under the ``mode`` it would have been."""
    require(mode, MACHINE_DECISION_MODES, "link_decisions.mode")
    ids = sorted(ids)
    return (
        conn.execute(_REFUSE_SAVED_SQL, {"ids": ids, "w": why, "mode": mode}).rowcount if ids else 0
    )


_DROP_MARKS_SQL = text(
    f"DELETE FROM km.link_decisions WHERE (replicates ->> '{NOT_COMMITTED}') IS NOT NULL"
    " AND decided_at < (SELECT started_at FROM km.jobs WHERE job_id = :job)"
)


def drop_marks(conn: Connection, job: int) -> int:
    """The marked rows that were there when this job began, DELETED: none is a decision, and their questions did not come
    again. Never refused instead: a refused row is found by the cache and would settle its pair. One pass over the log."""
    return conn.execute(_DROP_MARKS_SQL, {"job": job}).rowcount


_STANDING_VETO_SQL = text(
    "SELECT decision_id FROM km.link_decisions WHERE entity_a = :a AND entity_b = :b AND evidence_hash = :h"
    " AND veto = :v AND evidence_lost_at IS NULL ORDER BY decision_id DESC LIMIT 1"
)


def standing_veto(conn: Connection, pair: LinkPair, veto: str) -> int | None:
    """The row of the same veto on the same two rows with the same evidence, if one stands: it is not written twice."""
    a, b = pair.ordered()
    return conn.execute(
        _STANDING_VETO_SQL,
        {"a": a.entity_id, "b": b.entity_id, "h": evidence_hash(pair.evidence), "v": veto},
    ).scalar()


@dataclass(frozen=True)
class Cached:
    """A decision the log holds for this pair and this evidence."""

    decision_id: int
    verdict: str
    scored: Scored
    mode: str
    #: its merge, if it was applied (and, since, taken back by a machine)
    merged: bool


_NOT_A_PERSONS = (
    "NOT EXISTS (SELECT 1 FROM km.audit_log WHERE id = d.reverted_audit_id AND "
    + PERSON_ACT_SQL
    + ")"
)
_CACHED_SQL = text(
    "SELECT d.decision_id, d.verdict, d.replicates, d.config_sha, d.scoring_sha, d.engine_root, d.mode,"
    " d.merge_audit_id FROM km.link_decisions d WHERE d.evidence_hash = :h AND d.cell = :c AND d.veto IS NULL"
    " AND d.scoring_sha = :sha AND d.engine_root = COALESCE(CAST(:root AS text), d.engine_root)"
    f" AND {COMMITTED_SQL.format('d.')}"
    " AND d.evidence_lost_at IS NULL AND ((d.language_a = :la AND d.name_key_a = :ka AND d.language_b = :lb"
    " AND d.name_key_b = :kb) OR (d.language_a = :lb AND d.name_key_a = :kb AND d.language_b = :la"
    f" AND d.name_key_b = :ka)) AND {_NOT_A_PERSONS} ORDER BY d.decision_id DESC LIMIT 1"
)


def cached(
    conn: Connection,
    a: NameKey,
    b: NameKey,
    cell: str,
    evidence: Evidence,
    *,
    scoring_sha: str,
    engine_root: str | None,
) -> Cached | None:
    """Filter BEFORE LIMIT: returning to an older plane can recover its own answer. ``engine_root`` ``None``: a replay,
    the newest row of this scoring plane under the root it records; ``""``: no one root is known, so nothing answers."""
    if not scoring_sha or engine_root == "":
        return None
    r = conn.execute(
        _CACHED_SQL,
        {
            "h": evidence_hash(evidence),
            "c": cell,
            "la": a[0],
            "ka": a[1],
            "lb": b[0],
            "kb": b[1],
            "sha": scoring_sha,
            "root": engine_root,
        },
    ).first()
    if r is None:
        return None
    scored = Scored(r.replicates, r.config_sha, r.scoring_sha, r.engine_root)
    return Cached(r.decision_id, r.verdict, scored, r.mode, r.merge_audit_id is not None)


#: :data:`_CACHED_SQL` for many asks at once (D-IMPL-443, the OPEN census): one row of ``q`` an ask, its index ``i``; the
#: same predicate, read per ask by a lateral sub-select with the same ORDER BY and LIMIT, so each ask's row is the one
#: :func:`cached` would give it. A NULL ``root`` is COALESCEd as ``:root`` is there (a replay or a dev cell's census).
_CACHED_MANY_SQL = text(
    "SELECT q.i, d.decision_id, d.verdict, d.replicates, d.config_sha, d.scoring_sha, d.engine_root, d.mode,"
    " d.merge_audit_id FROM unnest(CAST(:i AS int[]), CAST(:h AS text[]), CAST(:c AS text[]), CAST(:la AS text[]),"
    " CAST(:ka AS text[]), CAST(:lb AS text[]), CAST(:kb AS text[]), CAST(:root AS text[]))"
    " AS q(i, h, c, la, ka, lb, kb, root) CROSS JOIN LATERAL (SELECT d.decision_id, d.verdict, d.replicates,"
    " d.config_sha, d.scoring_sha, d.engine_root, d.mode, d.merge_audit_id FROM km.link_decisions d"
    " WHERE d.evidence_hash = q.h AND d.cell = q.c AND d.veto IS NULL"
    " AND d.scoring_sha = :sha AND d.engine_root = COALESCE(q.root, d.engine_root)"
    f" AND {COMMITTED_SQL.format('d.')}"
    " AND d.evidence_lost_at IS NULL AND ((d.language_a = q.la AND d.name_key_a = q.ka AND d.language_b = q.lb"
    " AND d.name_key_b = q.kb) OR (d.language_a = q.lb AND d.name_key_a = q.kb AND d.language_b = q.la"
    f" AND d.name_key_b = q.ka)) AND {_NOT_A_PERSONS} ORDER BY d.decision_id DESC LIMIT 1) d"
)

#: one ask of :func:`cached_many`: the two keys, the cell, the evidence, the engine root (as :func:`cached` takes them)
Ask = tuple[NameKey, NameKey, str, Evidence, str | None]


def cached_many(
    conn: Connection, asks: Sequence[Ask], *, scoring_sha: str, batch: int = 5000
) -> list[Cached | None]:
    """:func:`cached` for each ask, in order, by one statement a ``batch`` of asks (D-IMPL-443): the same answers."""
    out: list[Cached | None] = [None] * len(asks)
    if not scoring_sha:
        return out
    todo = [i for i, ask in enumerate(asks) if ask[4] != ""]
    for start in range(0, len(todo), batch):
        part = todo[start : start + batch]
        params: dict[str, list[Any]] = {
            k: [] for k in ("i", "h", "c", "la", "ka", "lb", "kb", "root")
        }
        for i in part:
            a, b, cell, evidence, root = asks[i]
            for k, v in zip(
                params,
                (i, evidence_hash(evidence), cell, a[0], a[1], b[0], b[1], root),
                strict=True,
            ):
                params[k].append(v)
        for r in conn.execute(_CACHED_MANY_SQL, {**params, "sha": scoring_sha}):
            scored = Scored(r.replicates, r.config_sha, r.scoring_sha, r.engine_root)
            out[r.i] = Cached(
                r.decision_id, r.verdict, scored, r.mode, r.merge_audit_id is not None
            )
    return out


@dataclass(frozen=True)
class Answers:
    """In how many commits the model's answer on two rows was written, whatever its evidence was. The rounds of one plan are
    one commit, so its own joins do not count against a pair."""

    times: int = 0
    #: of these, a SAME that nothing stood against at its commit and that made no join all the same: a rule holds the pair
    #: (two editions of one undated name, OI-1362), and one more SAME would change nothing; not one that WAITS for an answer
    same_unjoined: int = 0


#: One pass over the decisions a slice of the OPEN census: no index leads by the two rows without a veto.
_ANSWERS_SQL = text(
    "SELECT q.i, count(DISTINCT d.decided_at) AS n, count(DISTINCT d.decided_at) FILTER (WHERE d.verdict = 'same'"
    f" AND d.mode = 'apply' AND d.merge_audit_id IS NULL AND (d.replicates ->> '{REFUSED_AT_COMMIT}') IS NULL"
    f" AND (d.replicates ->> '{WAITS}') IS NULL) AS held"
    " FROM unnest(CAST(:i AS int[]), CAST(:a AS uuid[]), CAST(:b AS uuid[])) AS q(i, a, b)"
    " JOIN km.link_decisions d ON d.entity_a = q.a AND d.entity_b = q.b"
    " WHERE d.veto IS NULL AND d.mode <> 'person' AND d.scoring_sha = :sha"
    f" AND {COMMITTED_SQL.format('d.')} GROUP BY q.i"
)


def answers_so_far(
    conn: Connection, pairs: Sequence[frozenset[uuid.UUID]], scoring_sha: str
) -> list[Answers]:
    """:class:`Answers` of each pair, in order, on exactly these two rows under this scoring sha."""
    out = [Answers()] * len(pairs)
    if not pairs:
        return out
    ask: dict[str, list[Any]] = {"i": [], "a": [], "b": []}
    for i, pair in enumerate(pairs):
        x, y = pair
        for a, b in ((x, y), (y, x)):
            for k, v in (("i", i), ("a", a), ("b", b)):
                ask[k].append(v)
    for r in conn.execute(_ANSWERS_SQL, {**ask, "sha": scoring_sha}):
        out[r.i] = Answers(r.n, r.held)
    return out


#: the newest answer of the model on exactly these two rows, under this sha and root; one whose ground was removed is none
_SET_ASIDE_SQL = text(
    f"SELECT i FROM (SELECT DISTINCT ON (q.i) q.i, q.a, q.b, {SET_ASIDE_ROW_SQL} AS aside"
    " FROM unnest(CAST(:i AS int[]), CAST(:a AS uuid[]), CAST(:b AS uuid[]), CAST(:root AS text[])) AS q(i, a, b, root)"
    " JOIN km.link_decisions d ON d.entity_a = q.a AND d.entity_b = q.b"
    " WHERE d.veto IS NULL AND d.mode <> 'person' AND d.scoring_sha = :sha"
    " AND d.engine_root = COALESCE(q.root, d.engine_root) AND d.evidence_lost_at IS NULL"
    f" AND {COMMITTED_SQL.format('d.')} ORDER BY q.i, d.decision_id DESC) newest WHERE aside"
    # not a mention that a name alone attached: the question may leave such a one out ([graph.link].evidence), and the pair
    # would take the short road again at every read
    " AND NOT EXISTS (SELECT 1 FROM km.entity_mentions x JOIN km.entity_mentions y ON y.chunk_id = x.chunk_id"
    " AND y.entity_id = newest.b AND y.listed_attach_id IS NULL"
    " WHERE x.entity_id = newest.a AND x.listed_attach_id IS NULL)"
)


def set_aside(
    conn: Connection, pairs: Sequence[tuple[frozenset[uuid.UUID], str | None]], scoring_sha: str
) -> set[int]:
    """The places of the pairs (two rows, the root that answers for them) whose newest answer is a set-aside of the short
    question, WHATEVER the evidence was, but for one that a passage names both of: the short road is closed to it
    (:func:`km.graph.link.asking.short_road`), so that passage came since."""
    ask: dict[str, list[Any]] = {"i": [], "a": [], "b": [], "root": []}
    for i, (pair, root) in enumerate(pairs):
        x, y = pair
        for a, b in ((x, y), (y, x)):
            for k, v in (("i", i), ("a", a), ("b", b), ("root", root)):
                ask[k].append(v)
    if not pairs:
        return set()
    return set(conn.execute(_SET_ASIDE_SQL, {**ask, "sha": scoring_sha}).scalars())


def local_row(
    conn: Connection, hit: Cached, pair: LinkPair, *, cell: str, today: frozenset[uuid.UUID]
) -> int:
    """The row that stands for this hit on THESE two rows of this store (``today``: the two as they stand): the hit itself
    where its sides are these two and no merge is on it, else a copy that names the row it was taken from (an imported
    decision after a rebuild; a merge that was reversed and is made again: one row, one merge)."""
    now = conn.execute(text(DECISION_PAIR_SQL), {"decision_ids": [hit.decision_id]}).first()
    if not hit.merged and now is not None and frozenset((now.entity_a, now.entity_b)) == today:
        return hit.decision_id
    return write_decision(
        conn,
        pair,
        cell=cell,
        verdict=hit.verdict,
        mode=hit.mode,
        scored=hit.scored,
        imported_from=f"decision:{hit.decision_id}",
    )


#: Of every pair the store knows with one of the asked wholes: the asked row, the other side's LIVE row of today, and what the
#: model said of the two last, where that is SAME, or NOTHING. Its word is the newest answer of the pair, whatever the commit
#: could do with it (a dark gate, another model, a side that moved: a SAME is one all the same); a refused answer that is no
#: SAME counts for none (its pair is open again), a split marked unheard is none, an answer of a batch that has not committed
#: is none yet, and a pair whose merge a person took apart has HIS. NOTHING: a candidate of the table without a word, whose
#: question was dropped, or not put yet. No index leads here from an entity: one pass over each of the two tables.
_MAY_BE_ONE_SQL = text(
    f"WITH RECURSIVE {_FAMILY}, ids AS MATERIALIZED (SELECT ARRAY(SELECT entity_id FROM fam) AS all_of),"
    " d AS MATERIALIZED (SELECT d.decision_id, d.entity_a, d.entity_b, d.cell, CASE"
    f" WHEN NOT {_NOT_A_PERSONS} OR d.replicates ->> '{REFUSED_AT_COMMIT}' = 'a_person_took_it_apart' THEN 'no'"
    f" WHEN d.verdict = 'same' THEN 'same' WHEN {UNHEARD_ROW_SQL} THEN 'nothing' ELSE 'no' END AS word"
    " FROM km.link_decisions d WHERE (d.entity_a = ANY((SELECT all_of FROM ids)::uuid[])"
    " OR d.entity_b = ANY((SELECT all_of FROM ids)::uuid[])) AND d.veto IS NULL AND d.mode <> 'person'"
    f" AND d.evidence_lost_at IS NULL AND {COMMITTED_SQL.format('d.')}"
    f" AND ((d.replicates ->> '{REFUSED_AT_COMMIT}') IS NULL OR d.verdict = 'same'"
    f" OR d.replicates ->> '{REFUSED_AT_COMMIT}' = 'a_person_took_it_apart')"
    " UNION ALL SELECT 0, c.entity_a, c.entity_b, c.cell, 'nothing' FROM km.link_candidates c"
    " WHERE c.entity_a = ANY((SELECT all_of FROM ids)::uuid[]) OR c.entity_b = ANY((SELECT all_of FROM ids)::uuid[])),"
    " said AS (SELECT fam.root, d.decision_id, d.cell, d.word, d.entity_b AS other FROM d JOIN fam ON fam.entity_id = d.entity_a"
    " UNION ALL SELECT fam.root, d.decision_id, d.cell, d.word, d.entity_a FROM d JOIN fam ON fam.entity_id = d.entity_b),"
    " up AS (SELECT DISTINCT other AS id, other AS now FROM said"
    " UNION SELECT up.id, e.merged_into FROM up JOIN km.entities e ON e.entity_id = up.now"
    " WHERE e.merged_into IS NOT NULL)"
    " SELECT root, now, cell, word FROM (SELECT DISTINCT ON (s.root, up.now) s.root, up.now, s.cell, s.word FROM said s"
    " JOIN up ON up.id = s.other JOIN km.entities e ON e.entity_id = up.now AND e.merged_into IS NULL"
    " WHERE up.now <> s.root ORDER BY s.root, up.now, s.decision_id DESC) x WHERE word <> 'no'"
)


@dataclass(frozen=True)
class MayBeOne:
    """``other``, a live row, may be one thing with the asked row and is not joined with it (OI-1362)."""

    asked: uuid.UUID
    other: uuid.UUID
    cell: str
    #: the model called them one; else no answer of it is there
    called_same: bool


def may_be_one(conn: Connection, ids: Iterable[uuid.UUID]) -> list[MayBeOne]:
    """What the store holds that does not say these live rows and another are two. Reads only."""
    asked = sorted(set(ids), key=str)
    if not asked:
        return []
    return [
        MayBeOne(r.root, r.now, r.cell, r.word == "same")
        for r in conn.execute(_MAY_BE_ONE_SQL, {"ids": asked})
    ]


_WAITS_SQL = text(
    "UPDATE km.link_decisions SET replicates = CASE WHEN CAST(:on AS boolean)"
    f" THEN COALESCE(replicates, '{{}}'::jsonb) || jsonb_build_object('{WAITS}', true)"
    f" ELSE replicates - '{WAITS}' END WHERE decision_id = :d"
)


def note_waits(conn: Connection, decision_id: int, waits: bool) -> None:
    conn.execute(_WAITS_SQL, {"d": decision_id, "on": waits})


_APPLIED_SQL = text("UPDATE km.link_decisions SET merge_audit_id = :m WHERE decision_id = :d")


def mark_applied(conn: Connection, decision_id: int, merge_audit_id: int) -> None:
    conn.execute(_APPLIED_SQL, {"m": merge_audit_id, "d": decision_id})


_CLEAR_REFUSED_SQL = text(
    f"UPDATE km.link_decisions SET replicates = replicates - '{REFUSED_AT_COMMIT}' WHERE decision_id = :d"
    f" AND (replicates ->> '{REFUSED_AT_COMMIT}') IS NOT NULL"
)


def clear_refused(conn: Connection, decision_id: int) -> None:
    """A commit acted on a row the log held as refused (:data:`REFUSED_AT_COMMIT`): it is a decided answer from now on."""
    conn.execute(_CLEAR_REFUSED_SQL, {"d": decision_id})


#: The key in ``replicates`` that notes a DIFFERENT the commit recorded though a side had moved since it was given
#: (apply._Commit._holds, OI-1364), its value the move: 'stale' (a side grew) or 'not_live' (merged away).
KEPT_THOUGH: Final = "kept_though"
_NOTE_KEPT_SQL = text(
    "UPDATE km.link_decisions SET replicates = COALESCE(replicates, '{}'::jsonb)"
    f" || jsonb_build_object('{KEPT_THOUGH}', CAST(:w AS text)) WHERE decision_id = :d"
)


def note_kept(conn: Connection, decision_id: int, why: str) -> None:
    conn.execute(_NOTE_KEPT_SQL, {"d": decision_id, "w": why})


def distinct_rows(conn: Connection, a: Whole, b: Whole) -> int:
    """How many recorded DIFFERENTs the read of this pair gives (3.8 NOTES (b)): a name that hundreds of things share costs
    each of its pairs all its rows; counted, so that it is seen before it hurts."""
    sql = text(f"SELECT count(*) FROM ({DISTINCT_BLOCKS_SQL}) x")
    keys = [tuple({k for p in w.parts for k in p.member_keys}) for w in (a, b)]
    return conn.execute(sql, distinct_params(*keys)).scalar_one()


_TAKEN_APART_SQL = text(
    f"WITH RECURSIVE {_FAMILY} SELECT DISTINCT x.root AS a, y.root AS b, l.id FROM km.audit_log l"
    " JOIN fam x ON CAST(x.entity_id AS text) = l.ref ->> 'winner' JOIN fam y ON CAST(y.entity_id AS text) = l.ref ->> 'loser'"
    f" WHERE l.action = 'entity.unmerge' AND x.root <> y.root AND {PERSON_ACT_SQL}"
)

#: Of these acts of a person, those whose record was lifted. A scan of km.link_decisions (no index by act, as
#: PERSON_RECORDS_SQL), asked only where a person took two of the asked rows apart.
_LIFTED_SQL = text(
    "SELECT d.evidence -> 'extra' -> 'person_different' ->> 'act_ref' FROM km.link_decisions d WHERE d.mode = 'person'"
    " AND d.evidence -> 'extra' -> 'person_different' ->> 'act_ref' = ANY(CAST(:refs AS text[]))"
    " GROUP BY 1 HAVING bool_and(d.reverted_audit_id IS NOT NULL)"
)


def taken_apart(conn: Connection, ids: Sequence[uuid.UUID]) -> frozenset[frozenset[uuid.UUID]]:
    """The pairs of these rows that a PERSON took apart, whatever made the merge he undid: no machine decides about them
    again (INV.03; V-HUMAN's second fence). A pair counts by any row merged into its sides.

    HIS LAST WORD WINS (OI-1278): an unmerge whose own record he has lifted since (`km graph distinct revoke`) is no fence
    any more, or the revoke would free nothing in the link stage. One with no record (made while the ledger was not read)
    and one whose record stands stay fences."""
    rows = conn.execute(_TAKEN_APART_SQL, {"ids": sorted(set(ids), key=str)}).all()
    if not rows:
        return frozenset()
    refs = sorted({f"audit:{r.id}" for r in rows})
    lifted = set(conn.execute(_LIFTED_SQL, {"refs": refs}).scalars())
    return frozenset(frozenset((r.a, r.b)) for r in rows if f"audit:{r.id}" not in lifted)
