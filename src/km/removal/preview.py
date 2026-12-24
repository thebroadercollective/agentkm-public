"""What a removal would remove, read before it runs (A45.5's preview; A45.2's confirmation values; CD-3, CD-4).

READ-ONLY: every function takes the caller's connection and issues SELECTs only (the route and the CLI read it in a
``BEGIN READ ONLY`` transaction). Counts and ids only. The attachment closure (:func:`attachment_unit`) is the one
the core removes under its lock, so what the admin is shown and what goes are computed by the same function.

OI-1260: beside the two counts, the confirmation carries an id-set DIGEST of the documents that go
(:func:`confirm_digest`; REVIEW-DEL7-wire F-2: a different set with equal counts), and :func:`confirmed_set` is what the
core reads once before its locks and checks every document's unit against again UNDER them (REVIEW-DEL7-landing X-2).
The preview, the core's check and the stale refusal's values all come from :func:`_confirmed` (one function).
"""

from __future__ import annotations

import hashlib
import importlib
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from sqlalchemy import Connection, text

#: CD-3: the link kind of an attachment child (km.ingest.intake writes it; a document's self-link has parent = child).
ATTACHMENT: Final = "attachment"

#: K3 lane L6's page finder (CONTRACT-K3 3.7, a FROZEN name; PENDING until km.synth.removal imports): the pages the page
#: rule takes off. Imported where it is used, never at module level (3.7).
PAGE_FINDER: Final = "km.synth.removal:find_citing_pages"


def page_finder() -> Callable[..., Sequence[uuid.UUID]] | None:
    """The frozen finder, or None while its module is not merged (a module that fails to import for another reason
    raises: fail closed)."""
    module, _, name = PAGE_FINDER.partition(":")
    try:
        found = importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name != module:
            raise
        return None
    return getattr(found, name)


_CHILDREN_SQL = text(
    "SELECT DISTINCT child_doc_id FROM km.doc_links"
    " WHERE parent_doc_id = ANY(:p) AND child_doc_id <> parent_doc_id AND link_kind = :k"
)
_OTHER_PARENTS_SQL = text(
    "SELECT DISTINCT child_doc_id FROM km.doc_links"
    " WHERE child_doc_id = ANY(:c) AND child_doc_id <> parent_doc_id AND link_kind = :k"
    " AND NOT (parent_doc_id = ANY(:unit))"
)


def attachment_unit(
    conn: Connection, doc_id: uuid.UUID, *, gone: frozenset[uuid.UUID] = frozenset()
) -> tuple[uuid.UUID, ...]:
    """CD-3: ``doc_id`` and, transitively, every attachment child that NO document outside the unit links (a child
    another kept document links stays). Ordered children before parents (deepest first), the requested document
    last, so each is removed after everything that hangs on it. A child may be removed alone: its unit is itself
    and its own children.

    ``gone``: documents an EARLIER part of the same request removes first (:func:`request_units`); their links no
    longer keep a child, and none of them is taken again. Empty (the core's call under its lock): the store as it is."""
    unit: list[uuid.UUID] = [doc_id]
    members = {doc_id}
    frontier = [doc_id]
    while frontier:
        kids = sorted(
            (
                k
                for k in conn.execute(_CHILDREN_SQL, {"p": frontier, "k": ATTACHMENT}).scalars()
                if k not in members and k not in gone
            ),
            key=str,
        )
        # to a fixpoint: a child stays when a document outside the (tentative) unit links it, and a child linked
        # only by such a kept child stays too
        cand = set(kids)
        while cand:
            elsewhere = set(
                conn.execute(
                    _OTHER_PARENTS_SQL,
                    {
                        "c": sorted(cand, key=str),
                        "k": ATTACHMENT,
                        "unit": list(members | cand | gone),
                    },
                ).scalars()
            )
            if not elsewhere & cand:
                break
            cand -= elsewhere
        frontier = [k for k in kids if k in cand]
        unit.extend(frontier)
        members.update(frontier)
    # breadth-first discovery order reversed: the deepest children first, the requested document last
    return tuple(reversed(unit))


def request_units(
    conn: Connection, doc_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, tuple[uuid.UUID, ...]]:
    """Each distinct requested document's unit AS THE REMOVAL TAKES IT (A45.2, CD-3), in request order: the core removes
    one requested document after the other, each in its own transaction, so a child that two requested documents link
    stays with the first and goes with the second. Each document's :func:`attachment_unit` is therefore read with the
    units before it counted as gone, and the union of the units is what the whole request removes (the confirmation's
    documents). A document not in the store has the empty unit; one an earlier unit already takes keeps its own
    entry (its children that remain), and the union counts it once."""
    units: dict[uuid.UUID, tuple[uuid.UUID, ...]] = {}
    gone: set[uuid.UUID] = set()
    for d in dict.fromkeys(doc_ids):
        here = conn.execute(text("SELECT 1 FROM km.documents WHERE doc_id = :d"), {"d": d}).first()
        if here is None:
            units[d] = ()
            continue
        unit = attachment_unit(conn, d, gone=frozenset(gone - {d}))
        units[d] = unit
        gone.update(unit)
    return units


def attachment_children(conn: Connection, doc_ids: Iterable[uuid.UUID]) -> tuple[uuid.UUID, ...]:
    """Every attachment child of ``doc_ids``, the ones another document links (which stay) included, sorted."""
    p = {"p": sorted(set(doc_ids), key=str), "k": ATTACHMENT}
    return tuple(sorted(conn.execute(_CHILDREN_SQL, p).scalars(), key=str))


@dataclass(frozen=True)
class DocumentPreview:
    """One requested document, with the attachment children that would go with it."""

    doc_id: uuid.UUID
    exists: bool
    #: the documents that would go (children first, the requested one last); empty when it does not exist
    unit: tuple[uuid.UUID, ...] = ()
    #: passages that are not drop markers (ING.06)
    passages: int = 0
    facts: int = 0
    relations: int = 0
    #: published pages whose current revision cites a fact or a relation of the unit: lane L6's finder, the pages its
    #: page rule takes off (a revision written before migration 0086 by the two ends of a relation); while that module
    #: is not merged, the pages citing a fact of the unit (W11-DEL r1 A45.5)
    pages_touched: int = 0
    #: entities that would lose a fact or a relation end
    entities_touched: int = 0
    #: CD-4: a RUNNING job refuses the removal; queued ones go with it
    running_jobs: int = 0
    queued_jobs: int = 0


@dataclass(frozen=True)
class Preview:
    documents: tuple[DocumentPreview, ...]
    #: the confirmation's document count (A45.2): every document that would go, children included, counted once
    total_documents: int = 0
    #: the confirmation's passage count (A45.2) over the same documents (drop markers excluded, ING.06)
    total_passages: int = 0
    #: OI-1260 (F-2): the id-set digest of the same documents (:func:`confirm_digest`), sent back beside the counts
    digest: str | None = None


def _one(conn: Connection, doc_id: uuid.UUID, unit: tuple[uuid.UUID, ...]) -> DocumentPreview:
    """One requested document with ``unit``, its part of the request (:func:`request_units`; empty: not in the store)."""
    if not unit:
        return DocumentPreview(doc_id=doc_id, exists=False)
    p = {"u": list(unit)}
    row = conn.execute(
        text(
            "SELECT"
            " (SELECT count(*) FROM km.chunks c WHERE c.doc_id = ANY(:u) AND NOT c.graphic_dropped),"
            " (SELECT count(*) FROM km.claims k WHERE k.doc_id = ANY(:u)),"
            " (SELECT count(*) FROM km.relations r WHERE r.doc_id = ANY(:u)),"
            " (SELECT count(*) FROM km.jobs j WHERE j.doc_id = ANY(:u) AND j.status = 'running'),"
            " (SELECT count(*) FROM km.jobs j WHERE j.doc_id = ANY(:u) AND j.status = 'queued')"
        ),
        p,
    ).one()
    entities = conn.execute(
        text(
            "SELECT count(*) FROM (SELECT k.entity_id AS e FROM km.claims k WHERE k.doc_id = ANY(:u)"
            " UNION SELECT r.subj_id FROM km.relations r WHERE r.doc_id = ANY(:u)"
            " UNION SELECT r.obj_id FROM km.relations r WHERE r.doc_id = ANY(:u)) x"
        ),
        p,
    ).scalar_one()
    pages = _pages_touched(conn, p)
    return DocumentPreview(
        doc_id=doc_id,
        exists=True,
        unit=unit,
        passages=int(row[0]),
        facts=int(row[1]),
        relations=int(row[2]),
        pages_touched=int(pages or 0),
        entities_touched=int(entities or 0),
        running_jobs=int(row[3]),
        queued_jobs=int(row[4]),
    )


def _pages_touched(conn: Connection, p: Mapping[str, object]) -> int:
    """The pages the page rule would take off for the unit ``p['u']`` (K3 L6's fragment DEL-preview-pages-touched: its
    finder, with the unit's facts and relations, as the rule asks it); the facts' pages alone while it is pending."""
    finder = page_finder()
    if finder is None:
        return int(
            conn.execute(
                text(
                    "SELECT count(DISTINCT pg.page_id) FROM km.pages pg"
                    " JOIN km.page_revisions rv ON rv.page_id = pg.page_id AND rv.rev = pg.current_rev"
                    " WHERE pg.current_rev > 0 AND rv.contributing_claim_ids && ARRAY("
                    "SELECT k.claim_id FROM km.claims k WHERE k.doc_id = ANY(:u))"
                ),
                p,
            ).scalar_one()
            or 0
        )
    facts = list(
        conn.execute(text("SELECT claim_id FROM km.claims WHERE doc_id = ANY(:u)"), p).scalars()
    )
    rels = [
        (r[0], r[1], r[2])
        for r in conn.execute(
            text("SELECT relation_id, subj_id, obj_id FROM km.relations WHERE doc_id = ANY(:u)"), p
        ).all()
    ]
    if not facts and not rels:
        return 0
    return len(set(finder(conn, claim_ids=facts, relations=rels)))


def preview(conn: Connection, doc_ids: Iterable[uuid.UUID]) -> Preview:
    """The preview of a request, one entry per distinct requested id in request order (read-only)."""
    seen: set[uuid.UUID] = set()
    ordered: list[uuid.UUID] = []
    for d in doc_ids:
        if d not in seen:
            seen.add(d)
            ordered.append(d)
    units = request_units(conn, ordered)
    docs = tuple(_one(conn, d, units[d]) for d in ordered)
    now = _confirmed(conn, units).confirmation
    return Preview(
        documents=docs,
        total_documents=now.documents,
        total_passages=now.passages,
        digest=now.digest,
    )


#: OI-1260 (F-2): the first line hashed into a confirmation digest, so that no digest of another kind of set equals one.
CONFIRM_DIGEST_DOMAIN: Final = "km.removal.confirm-set.v1"


def confirm_digest(doc_ids: Iterable[uuid.UUID]) -> str:
    """The id-set digest of the documents a request removes (REVIEW-DEL7-wire F-2): sha256, 64 lowercase hex, of the
    domain line and the distinct ids in their text form, sorted, one a line. Ids only. Two sets with the same two counts
    have different digests, so a confirmation that carries one refuses a different set the counts cannot tell."""
    lines = [CONFIRM_DIGEST_DOMAIN, *sorted({str(d) for d in doc_ids})]
    return hashlib.sha256("\n".join(lines).encode("ascii")).hexdigest()


def unit_passages(conn: Connection, doc_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int]:
    """Each of ``doc_ids`` (distinct) with its passages, drop markers excluded (ING.06); 0 for one that has none."""
    docs = sorted(set(doc_ids), key=str)
    out = dict.fromkeys(docs, 0)
    if docs:
        out.update(
            (r[0], int(r[1]))
            for r in conn.execute(
                text(
                    "SELECT c.doc_id, count(*) FROM km.chunks c WHERE c.doc_id = ANY(:u) AND NOT c.graphic_dropped"
                    " GROUP BY c.doc_id"
                ),
                {"u": docs},
            ).all()
        )
    return out


@dataclass(frozen=True)
class Confirmation:
    """A45.2: the values the admin saw; the removal refuses when :func:`confirmation_now` reads others
    (:meth:`holds`).

    ``digest`` (OI-1260, F-2) is OPTIONAL: a client that sends none (an old one, a CLI run without
    ``--expect-digest``) gets the count check alone, as before. It is left out of ``==`` (``compare=False``), so two
    confirmations with the same counts compare as they always did: a removal compares through :meth:`holds`, never
    ``==``."""

    documents: int
    passages: int
    digest: str | None = field(default=None, compare=False)

    def holds(self, now: Confirmation) -> bool:
        """Whether these values, the admin's, still hold against ``now`` (the store's): both counts, and the digest
        when the admin's carries one."""
        return (
            self.documents == now.documents
            and self.passages == now.passages
            and (self.digest is None or self.digest == now.digest)
        )


def confirmation_of(seen: Preview) -> Confirmation:
    return Confirmation(
        documents=seen.total_documents, passages=seen.total_passages, digest=seen.digest
    )


@dataclass(frozen=True)
class ConfirmedSet:
    """What a request removes as the store stands (OI-1260): the confirmation's values, and EVERY document of the union
    with its passages. The core reads it once, before its locks, compares :attr:`confirmation` with the admin's
    (:meth:`Confirmation.holds`), and then checks each requested document's unit, read again UNDER that document's
    locks, against it (:meth:`admits`): what the admin confirmed is what goes, never more."""

    confirmation: Confirmation
    #: each distinct requested document's part of the request (:func:`request_units`), in request order
    units: Mapping[uuid.UUID, tuple[uuid.UUID, ...]]
    #: every document of the union with its passages (drop markers excluded): the set the digest is of
    passages: Mapping[uuid.UUID, int]

    def admits(self, locked: Mapping[uuid.UUID, int]) -> bool:
        """Whether a unit read under its locks, ``{doc_id: passages}``, is inside what was confirmed: every document of
        it in the union, with the passages it had then. A unit that keeps MORE than was confirmed (a child kept by a
        parent that went meanwhile, X-2) or a document whose passages moved is not; one that keeps fewer (a busy or
        locked earlier document, a child another document came to link) is, since less goes than was confirmed."""
        return all(self.passages.get(d) == n for d, n in locked.items())


def _confirmed(conn: Connection, units: Mapping[uuid.UUID, tuple[uuid.UUID, ...]]) -> ConfirmedSet:
    """THE one computation of the confirmation's values from a request's units (the preview, the core's check, the
    stale refusal's values): the union's size, its passages and its digest."""
    per = unit_passages(conn, (d for u in units.values() for d in u))
    return ConfirmedSet(
        confirmation=Confirmation(
            documents=len(per), passages=sum(per.values()), digest=confirm_digest(per)
        ),
        units=dict(units),
        passages=per,
    )


def confirmed_set(conn: Connection, doc_ids: Iterable[uuid.UUID]) -> ConfirmedSet:
    """The request ``doc_ids`` as the store stands (read-only): its units, the confirmation's values and the union's
    passages a document. Documents and passages ONLY: the preview's page and entity figures cost seconds on a large
    document (its array overlap has no index before migration 0086) and the confirmation does not use them."""
    return _confirmed(conn, request_units(conn, doc_ids))


def confirmation_now(conn: Connection, doc_ids: Iterable[uuid.UUID]) -> Confirmation:
    """The confirmation values as the store stands (read-only): the two counts and the digest
    (:func:`confirmed_set`)."""
    return confirmed_set(conn, doc_ids).confirmation


__all__: Sequence[str] = [
    "ATTACHMENT",
    "CONFIRM_DIGEST_DOMAIN",
    "PAGE_FINDER",
    "Confirmation",
    "ConfirmedSet",
    "DocumentPreview",
    "Preview",
    "attachment_children",
    "attachment_unit",
    "confirm_digest",
    "confirmation_now",
    "confirmation_of",
    "confirmed_set",
    "page_finder",
    "preview",
    "request_units",
    "unit_passages",
]
