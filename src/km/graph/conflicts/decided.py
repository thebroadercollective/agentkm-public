"""WHAT A PERSON HAS DECIDED ABOUT TWO STATEMENTS (INV.03: "a machine never overwrites a person's act"; REVIEW-L5-code
MAJOR-2). A tension row is keyed by its two value CLUSTERS, and a merge, an unmerge, a split or a re-ingest gives the
same two statements other clusters, so other rows. A decision is therefore looked up BY THE STATEMENTS, never by the row:

* a tension a person has touched (``acts.person_touched_sql``), a revert of a machine act among them: the pair is his.
  The machine asks no model about it, mints no row for it and takes no act on it, whatever row it would rise as;
* a supersession a person has decided (a review item, accepted or refused): the machine never supersedes between those
  two statements; an item about a new VERSION of a document names a property and two documents, and bars those.

HOW A STATEMENT IS KNOWN AGAIN (:class:`Statement`), in this order:
  its fact still stands        its CURRENT cluster, wherever the fact was moved to;
  its fact is gone             (a re-ingest in place gives every fact a new id, and may delete the emptied cluster) the
                               same property, the same value and polarity, in the same DOCUMENT, as the act that judged it
                               recorded them; or, where no act did, as the row's own two clusters still say. Read only
                               among the subjects that are, were or became one by merges, unmerges, designator splits
                               and detaches (:class:`_Family`), and of a property that is, or was until an unmerge, one with his.
A removed document submitted again is a new document: its facts are new, and no decision comes back (DESIGN-KG 1.9).

The shared store only. Nothing here writes but :func:`lock`, which takes the rows' locks."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, text

__all__ = ["Decisions", "Statement", "load", "statements"]


def _value_key(norm_key: str) -> str:
    """A cluster key without its modality (a second reading of one sentence may call a specification an observation),
    hashed: it holds the value, and a record holds no text."""
    head, _, polarity = norm_key.rpartition("|")
    value, _, _modality = head.rpartition("|")
    return hashlib.sha256(f"{value}|{polarity}".encode()).hexdigest()


@dataclass(frozen=True)
class Statement:
    """One statement: the fact that makes it, and what stays the same of it when the fact is read again."""

    claim: str
    doc: str | None
    attribute: str
    key: str | None
    entity: uuid.UUID | None = None
    cluster: uuid.UUID | None = None

    def record(self) -> dict[str, str]:
        """Ids and a hash, never text (``acts._ids_only``)."""
        out = {"claim": self.claim, "doc": self.doc, "attribute": self.attribute, "key": self.key}
        return {k: v for k, v in out.items() if v is not None}


_STATEMENTS_SQL = text(
    "SELECT c.claim_id, c.doc_id, c.entity_id, c.attribute_id, c.cluster_id, k.norm_key FROM km.claims c"
    " LEFT JOIN km.clusters k ON k.cluster_id = c.cluster_id"
    " WHERE c.claim_id = ANY(CAST(:c AS text[]))"
)


def statements(conn: Connection, claims: Iterable[str]) -> dict[str, Statement]:
    """The statements of the facts that stand, by fact id."""
    return {
        r.claim_id: Statement(
            r.claim_id,
            str(r.doc_id),
            str(r.attribute_id),
            None if r.norm_key is None else _value_key(r.norm_key),
            r.entity_id,
            r.cluster_id,
        )
        for r in conn.execute(_STATEMENTS_SQL, {"c": sorted(set(claims))})
    }


# --- the read ---------------------------------------------------------------------------------------------------------

#: A designator split (km.claims.designator_split) mints one subject a family, a detach (km.graph.subjects.detach) one; the
#: act's audit row names them.
_SPLIT = (
    "SELECT CAST(s.ref ->> 'entity_id' AS uuid) AS a, CAST(m ->> 'new_entity_id' AS uuid) AS b FROM km.audit_log s"
    " CROSS JOIN LATERAL jsonb_array_elements(s.ref -> 'families') m WHERE s.action = 'entity.designator_split'"
    " UNION ALL SELECT CAST(ref ->> 'entity_id' AS uuid), CAST(ref ->> 'new_entity_id' AS uuid) FROM km.audit_log"
    " WHERE action = 'entity.detach'"
)
_FAMILY_SQL = text(
    "WITH RECURSIVE undone AS MATERIALIZED (SELECT CAST(ref ->> 'winner' AS uuid) AS a,"
    " CAST(ref ->> 'loser' AS uuid) AS b FROM km.audit_log WHERE action = 'entity.unmerge'"
    f" UNION ALL {_SPLIT}),"
    " f(e) AS (SELECT unnest(CAST(:e AS uuid[])) UNION SELECT x.e FROM f CROSS JOIN LATERAL ("
    "SELECT unnest(w.merged_from) AS e FROM km.entities w WHERE w.entity_id = f.e"
    " UNION ALL SELECT w.merged_into FROM km.entities w WHERE w.entity_id = f.e AND w.merged_into IS NOT NULL"
    " UNION ALL SELECT u.b FROM undone u WHERE u.a = f.e UNION ALL SELECT u.a FROM undone u WHERE u.b = f.e) x)"
    " SELECT e FROM f"
)


_EDGES_SQL = text(
    "SELECT w.entity_id AS a, u.b FROM km.entities w CROSS JOIN LATERAL"
    " (SELECT unnest(w.merged_from) AS b UNION ALL SELECT w.merged_into WHERE w.merged_into IS NOT NULL) u"
    " WHERE w.entity_id = ANY(CAST(:f AS uuid[])) UNION ALL"
    " SELECT CAST(ref ->> 'winner' AS uuid), CAST(ref ->> 'loser' AS uuid) FROM km.audit_log"
    " WHERE action = 'entity.unmerge' AND ref ->> 'winner' = ANY(CAST(:f AS text[]))"
    f" UNION ALL SELECT x.a, x.b FROM ({_SPLIT}) x WHERE x.a = ANY(CAST(:f AS uuid[]))"
)


class _Family:
    """The subjects of a run and every subject they are, were or became one with: merges that stand (the rows), merges that
    were undone (their audit rows, through the partial index audit_log_entity_merge_idx), designator splits and detaches."""

    def __init__(self, conn: Connection, entity_ids: Iterable[uuid.UUID]) -> None:
        ids = sorted({str(e) for e in entity_ids})
        self.members = (
            [str(e) for e in conn.execute(_FAMILY_SQL, {"e": ids}).scalars()] if ids else []
        )
        self._up: dict[str, str] = {}
        for r in conn.execute(_EDGES_SQL, {"f": self.members}) if self.members else ():
            a, b = self.of(r.a), self.of(r.b)
            if a != b:
                self._up[b] = a

    def of(self, entity: object) -> str:
        """The one name of all the subjects that are, were or became one with ``entity``."""
        e = str(entity)
        while e in self._up:
            e = self._up[e]
        return e


#: Two arms. The subjects' own rows through tensions_entity_gin. The rows that name one of the facts: a join, so one read
#: of the table however many facts there are; with the index of migration fragment 0089 and few facts, ``&&`` through it.
_BY_SUBJECT = "SELECT t.tension_id FROM km.tensions t WHERE t.entity_ids && CAST(:e AS uuid[])"
_BY_FACT = (
    "SELECT t.tension_id FROM km.tensions t CROSS JOIN LATERAL unnest(t.pole_claims) AS p(c)"
    " JOIN unnest(CAST(:c AS text[])) AS x(c) ON x.c = p.c"
)
_BY_FACT_INDEXED = (
    "SELECT t.tension_id FROM km.tensions t WHERE t.pole_claims && CAST(:c AS text[])"
)
POLE_INDEX = "km.tensions_pole_claims_gin"
_INDEXED_MAX = 2000


def _candidate_rows(conn: Connection, family: _Family, claims: Collection[str]) -> list[uuid.UUID]:
    by_fact = _BY_FACT
    if len(claims) <= _INDEXED_MAX:
        there = conn.execute(
            text("SELECT to_regclass(:n) IS NOT NULL"), {"n": POLE_INDEX}
        ).scalar_one()
        by_fact = _BY_FACT_INDEXED if there else _BY_FACT
    return sorted(
        set(
            conn.execute(
                text(f"{_BY_SUBJECT} UNION {by_fact}"),
                {"e": family.members, "c": list(claims)},
            ).scalars()
        )
    )


_ROWS_SQL = (
    "SELECT t.tension_id, t.dedupe_key, t.pole_claims, t.entity_ids FROM km.tensions t"
    " WHERE t.tension_id = ANY(CAST(:t AS uuid[])) AND {person} ORDER BY t.tension_id"
)
_ACTS_SQL = text(
    "SELECT a.tension_id, a.evidence -> 'poles' AS poles, a.evidence -> 'facts' AS facts"
    " FROM km.conflict_acts a WHERE a.tension_id = ANY(CAST(:t AS uuid[])) ORDER BY a.act_id"
)
#: What a person's own act recorded of the two statements (km.api.tensions), through audit_log_tension_actor_idx.
_AUDIT_SQL = text(
    "SELECT CAST(a.ref ->> 'tension_id' AS uuid) AS tension_id, a.ref -> 'facts' AS facts"
    " FROM km.audit_log a WHERE a.ref ? 'tension_id' AND a.action LIKE 'tension.%'"
    " AND a.ref ->> 'tension_id' = ANY(CAST(:t AS text[])) AND a.ref ? 'facts' ORDER BY a.id"
)
_ITEMS_SQL = text(
    "SELECT ref, decision ->> 'action' AS action FROM km.review_items"
    " WHERE kind = 'supersession' AND status <> 'open' AND (decided_by IS NULL OR decided_by NOT LIKE 'system:%')"
    " AND (ref ->> 'entity_id' = ANY(CAST(:e AS text[])) OR ref ->> 'winner_claim_id' = ANY(CAST(:c AS text[]))"
    " OR ref ->> 'loser_claim_id' = ANY(CAST(:c AS text[]))"
    " OR (ref ? 'old' AND ref ? 'new' AND ref ->> 'old' = ANY(CAST(:d AS text[]))))"
)
_LINKED_SQL = text(
    "SELECT 1 FROM km.documents WHERE (doc_id = CAST(:a AS uuid) AND version_kept_of = CAST(:b AS uuid))"
    " OR (doc_id = CAST(:b AS uuid) AND version_kept_of = CAST(:a AS uuid))"
)


@dataclass(frozen=True)
class _Side:
    """One statement of a raised pair: its cluster, its subject (``_Family.of``), and the documents that state it."""

    cluster: uuid.UUID
    subject: str
    doc: str | None
    attribute: str
    key: str | None
    docs: frozenset[str]


@dataclass(frozen=True)
class _Known:
    """One statement of a decision, as it is known again: by its cluster; or, its fact gone, among the decision's own
    ``subjects`` by one of ``marks`` (property, value, document or None), or as ANY statement of one ``attribute``."""

    cluster: uuid.UUID | None = None
    subjects: frozenset[str] = frozenset()
    marks: tuple[tuple[str, str, str | None], ...] = ()
    attribute: str | None = None

    def is_(self, s: _Side) -> bool:
        if self.cluster is not None:
            return self.cluster == s.cluster
        if s.subject not in self.subjects:
            return False
        return s.attribute == self.attribute or any(
            a == s.attribute and k == s.key and (d is None or d in s.docs) for a, k, d in self.marks
        )


@dataclass(frozen=True)
class _Version:
    """A decided item about a new version: two documents, and the subject's property (None: the documents as wholes)."""

    docs: frozenset[str]
    attribute: str | None = None
    subject: str | None = None


class Decisions:
    """What persons have decided among the statements of one run (:func:`load`)."""

    def __init__(
        self,
        rows: Mapping[uuid.UUID, list[tuple[_Known, _Known]]],
        barred: list[tuple[_Known, _Known]],
        versions: list[_Version],
        sides: Mapping[str, _Side],
    ) -> None:
        self._rows, self._barred, self._versions, self._sides = rows, barred, versions, sides

    def _pair(self, poles: Collection[str]) -> tuple[_Side, _Side] | None:
        got = [self._sides[p] for p in poles if p in self._sides]
        return (got[0], got[1]) if len(got) == 2 and len(poles) == 2 else None

    def row_of(self, poles: Collection[str]) -> uuid.UUID | None:
        """The tension by which a person has decided these two statements, or None."""
        pair = self._pair(poles)
        if pair is None:
            return None
        return next(
            (t for t, known in self._rows.items() if any(_same(k, pair) for k in known)), None
        )

    def bars(self, poles: Collection[str]) -> bool:
        """Has a person decided a supersession between these two statements, or their documents?"""
        pair = self._pair(poles)
        if pair is None:
            return False
        a, b = pair
        docs = frozenset(d for d in (a.doc, b.doc) if d is not None)
        return any(_same(k, pair) for k in self._barred) or any(
            v.docs == docs
            and (
                v.attribute is None
                or (v.attribute in (a.attribute, b.attribute) and v.subject == a.subject)
            )
            for v in self._versions
        )


def _same(known: tuple[_Known, _Known], pair: tuple[_Side, _Side]) -> bool:
    (k, n), (a, b) = known, pair
    return (k.is_(a) and n.is_(b)) or (k.is_(b) and n.is_(a))


def lock(conn: Connection, entity_ids: Iterable[uuid.UUID], claims: Iterable[str]) -> None:
    """Take the row locks of every tension a decision about these statements could stand on, in one order. What a person
    holds is waited for; the read that follows, a statement of its own, then sees it."""
    ids = _candidate_rows(conn, _Family(conn, entity_ids), _facts_beside(conn, set(claims)))
    conn.execute(
        text(
            "SELECT tension_id FROM km.tensions WHERE tension_id = ANY(CAST(:t AS uuid[]))"
            " ORDER BY tension_id FOR UPDATE"
        ),
        {"t": ids},
    ).all()


def _facts_beside(conn: Connection, claims: Collection[str]) -> list[str]:
    """``claims`` and every fact that states one of their values (a decision may name any of them)."""
    got = conn.execute(
        text(
            "SELECT m.claim_id FROM km.claims m WHERE m.cluster_id IN (SELECT c.cluster_id FROM km.claims c"
            " WHERE c.claim_id = ANY(CAST(:c AS text[])) AND c.cluster_id IS NOT NULL)"
        ),
        {"c": sorted(claims)},
    ).scalars()
    return sorted({*claims, *got})


def load(conn: Connection, entity_ids: Iterable[uuid.UUID], claims: Iterable[str]) -> Decisions:
    """Every decision that could concern a pair of ``claims`` (facts of ``entity_ids``). Reads only."""
    from km.graph.conflicts.acts import person_touched_sql

    facts = sorted(set(claims))
    if not facts:
        return Decisions({}, [], [], {})
    family = _Family(conn, entity_ids)
    beside = _facts_beside(conn, facts)
    here = statements(conn, beside)
    docs: dict[uuid.UUID, set[str]] = {}
    for s in here.values():
        if s.cluster is not None and s.doc is not None:
            docs.setdefault(s.cluster, set()).add(s.doc)

    ids = _candidate_rows(conn, family, beside)
    rows = conn.execute(text(_ROWS_SQL.format(person=person_touched_sql("t"))), {"t": ids}).all()
    items = conn.execute(
        _ITEMS_SQL,
        {
            "e": family.members,
            "c": beside,
            "d": sorted({d for ds in docs.values() for d in ds}),
        },
    ).all()
    named = {str(r.ref.get("tension_id")) for r in items if r.ref.get("tension_id")}
    told = _recorded(conn, {*(r.tension_id for r in rows), *map(uuid.UUID, named)})

    poles = {p for r in rows for p in r.pole_claims}
    poles |= {p for sets, _by in told.values() for pair in sets for p in pair}
    poles |= {
        str(r.ref[k]) for r in items for k in ("winner_claim_id", "loser_claim_id") if r.ref.get(k)
    }
    live = {**here, **statements(conn, poles - set(here))}
    keyed = _keyed(
        conn,
        {r.tension_id: r.dedupe_key for r in rows},
        live,
        {r.tension_id: r for r in rows},
        told,
    )
    root = _attribute_roots(conn)

    def known(tension: uuid.UUID | None, claim: str, subjects: frozenset[str]) -> _Known | None:
        s = live.get(claim)
        if s is not None:
            return None if s.cluster is None else _Known(s.cluster)
        if tension is None:
            return None
        was = told.get(tension, ((), {}))[1].get(claim)
        if was is not None and was.key is not None:
            return _Known(None, subjects, ((root(was.attribute), was.key, was.doc),))
        left = keyed.get(tension, ())
        return _Known(None, subjects, tuple((root(a), k, None) for a, k in left)) if left else None

    decided: dict[uuid.UUID, list[tuple[_Known, _Known]]] = {}
    for r in rows:
        own = frozenset(family.of(e) for e in r.entity_ids)
        for pair in {tuple(sorted(set(r.pole_claims))), *told.get(r.tension_id, ((), {}))[0]}:
            got = [known(r.tension_id, p, own) for p in pair]
            if len(got) == 2 and got[0] is not None and got[1] is not None:
                decided.setdefault(r.tension_id, []).append((got[0], got[1]))

    barred: list[tuple[_Known, _Known]] = []
    versions: list[_Version] = []
    for r in items:
        ref = r.ref
        w, x = ref.get("winner_claim_id"), ref.get("loser_claim_id")
        attribute = root(str(ref["attribute_id"])) if ref.get("attribute_id") else None
        subject = family.of(ref["entity_id"]) if ref.get("entity_id") else None
        if w and x:
            tid = ref.get("tension_id")
            own = frozenset() if subject is None else frozenset({subject})
            # a statement that cannot be known again: any of its property, on the same subjects (the safe side: a pair
            # wrongly barred is shown, never superseded)
            two = [
                known(uuid.UUID(tid) if tid else None, str(p), own)
                or _Known(None, own, (), attribute)
                for p in (w, x)
            ]
            barred.append((two[0], two[1]))
        elif ref.get("old_doc_id") and ref.get("new_doc_id") and attribute is not None:
            pair_of = frozenset((str(ref["old_doc_id"]), str(ref["new_doc_id"])))
            versions.append(_Version(pair_of, attribute, subject))
        elif ref.get("old") and ref.get("new") and r.action == "reject":
            # "this is no new version of that": unless an admin has linked the two since (R-147-70)
            a, b = str(ref["old"]), str(ref["new"])
            if conn.execute(_LINKED_SQL, {"a": a, "b": b}).first() is None:
                versions.append(_Version(frozenset((a, b))))

    sides = {
        c: _Side(
            s.cluster,
            family.of(s.entity),
            s.doc,
            root(s.attribute),
            s.key,
            frozenset(docs.get(s.cluster, ())),
        )
        for c, s in here.items()
        if s.cluster is not None
    }
    return Decisions(decided, barred, versions, sides)


def _recorded(
    conn: Connection, tensions: Collection[uuid.UUID]
) -> dict[uuid.UUID, tuple[tuple[tuple[str, ...], ...], dict[str, Statement]]]:
    """Per tension: every pair of facts an act or a person's own act named, and what was recorded of each fact."""
    out: dict[uuid.UUID, tuple[set[tuple[str, ...]], dict[str, Statement]]] = {}
    ids = sorted(str(t) for t in tensions)
    if not ids:
        return {}
    for r in [*conn.execute(_ACTS_SQL, {"t": ids}), *conn.execute(_AUDIT_SQL, {"t": ids})]:
        sets, by = out.setdefault(r.tension_id, (set(), {}))
        was = [
            Statement(x["claim"], x.get("doc"), x["attribute"], x.get("key"))
            for x in (r.facts or [])
            if x.get("claim") and x.get("attribute")
        ]
        by.update({s.claim: s for s in was})
        pair = tuple(sorted(set(getattr(r, "poles", None) or [s.claim for s in was])))
        if len(pair) == 2:
            sets.add(pair)
    return {t: (tuple(sorted(sets)), by) for t, (sets, by) in out.items()}


def _keyed(
    conn: Connection,
    keys: Mapping[uuid.UUID, str],
    live: Mapping[str, Statement],
    rows: Mapping[uuid.UUID, Any],
    told: Mapping[uuid.UUID, Any],
) -> dict[uuid.UUID, tuple[tuple[str, str], ...]]:
    """For the rows with a gone fact that no act described: what the row's own two clusters say, less the one its standing
    fact is in."""
    want: dict[uuid.UUID, list[str]] = {}
    for t, key in keys.items():
        gone = [
            p for p in rows[t].pole_claims if p not in live and p not in told.get(t, ((), {}))[1]
        ]
        if gone and key.startswith("c:"):
            want[t] = [h for h in key[2:].split(",") if len(h) == 32]
    if not want:
        return {}
    got = {
        r.cluster_id.hex: (str(r.attribute_id), _value_key(r.norm_key))
        for r in conn.execute(
            text(
                "SELECT cluster_id, attribute_id, norm_key FROM km.clusters WHERE cluster_id = ANY(CAST(:c AS uuid[]))"
            ),
            {"c": sorted({h for hs in want.values() for h in hs})},
        )
    }
    out = {}
    for t, hs in want.items():
        stands = {(live[p].attribute, live[p].key) for p in rows[t].pole_claims if p in live}
        out[t] = tuple(m for m in (got[h] for h in hs if h in got) if m not in stands)
    return out


def _attribute_roots(conn: Connection) -> Callable[[str], str]:
    """``attribute id -> the one name of the attributes it is, or was until an unmerge, one with``. Two properties a person
    has parted share no fact: a decision reaches the other one for the same value in the same document, and a refused
    supersession whose facts are gone reaches all of it (the safe side: shown, never superseded)."""
    into = {
        str(r.attribute_id): str(r.merged_into)
        for r in conn.execute(
            text(
                "SELECT attribute_id, merged_into FROM km.attributes WHERE merged_into IS NOT NULL"
            )
        )
    }
    for r in conn.execute(
        text(
            "SELECT ref ->> 'winner' AS w, ref ->> 'loser' AS l FROM km.audit_log WHERE action = 'attribute.unmerge'"
            " ORDER BY id"
        )
    ):
        a, b = _last(into, r.l), _last(into, r.w)
        if a != b:
            into[a] = b

    return lambda a: _last(into, a)


def _last(into: Mapping[str, str], a: str) -> str:
    seen = set()
    while a in into and a not in seen:
        seen.add(a)
        a = into[a]
    return a
