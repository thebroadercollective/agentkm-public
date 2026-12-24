"""The card's known-bad arms planted ON A REAL STORE after the product's own act (CARD-OI1148 section 5.4 P-a).

The lane proof shows the card on its own synthetic end state. Before a leg's verdict is recorded on a clone, these
GENERIC arms (a leftover, a deleted audit row, a page put back, a thing left unretired, and three CHANGES to kept
rows: a page withdrawn, a vector blanked, a fact rewritten) are planted on the PRODUCT's end state: each is built from the leg's snapshot and the rows the store
holds, planted inside a SAVEPOINT of one transaction that is ALWAYS rolled back, read by the same checks, and must
print FAIL on the checks it declares. A real known-good, a planted known-worse output (R-139-13), nothing committed.
Refused on any database that is not a lane or clone database. File arms are not planted here (the lane proof shows
them; a clone's originals are never written, even as a test).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from w11del.expect import Contract
from w11del.model import VERDICT_FAIL, Result, decide
from w11del.snapshot import AUDIT_IGNORED, retirement_column
from w11del.sweep import qident

Plant = Callable[[Connection, Mapping[str, Any], Contract], bool]


@dataclass(frozen=True)
class GenericArm:
    name: str
    must_fail: tuple[str, ...]
    may_fail: tuple[str, ...]
    plant: Plant


def _leftover_row(conn: Connection, snap: Mapping[str, Any], _c: Contract) -> bool:
    if not snap["chunk_ids"]:
        return False
    n = conn.execute(
        text(
            "INSERT INTO km.entity_merge_unfiled (producer, decision_path, surface, language, left_entity_id,"
            " right_entity_id, predicate, ref, chunk_id) SELECT 'resolve', 'w11del-plant', 'w11del-plant', 'en',"
            " e.entity_id, e.entity_id, '{}', '{}', CAST(:c AS uuid) FROM km.entities e ORDER BY e.entity_id LIMIT 1"
        ),
        {"c": snap["chunk_ids"][0]},
    ).rowcount
    return n == 1


def _deleted_audit_row(conn: Connection, snap: Mapping[str, Any], _c: Contract) -> bool:
    # a row AUD.1 reads: never an ignored login row (L-21, m-6), which the read skips by design
    n = conn.execute(
        text(
            "DELETE FROM km.audit_log WHERE id = (SELECT min(id) FROM km.audit_log WHERE id <= :m"
            " AND NOT (action = ANY(CAST(:i AS text[]))))"
        ),
        {"m": int(snap["audit"]["max_id"]), "i": list(AUDIT_IGNORED)},
    ).rowcount
    return n == 1


def _page_still_cites(conn: Connection, snap: Mapping[str, Any], _c: Contract) -> bool:
    for page_id, rev in sorted(snap["pages_touched"].items()):
        n = conn.execute(
            text(
                "UPDATE km.pages SET current_rev = :r WHERE page_id = CAST(:p AS uuid) AND EXISTS"
                " (SELECT 1 FROM km.page_revisions v WHERE v.page_id = km.pages.page_id AND v.rev = :r)"
            ),
            {"p": page_id, "r": int(rev)},
        ).rowcount
        if n == 1:
            return True
    return False


def _not_retired(conn: Connection, snap: Mapping[str, Any], contract: Contract) -> bool:
    col = retirement_column(conn, contract)
    if col is None or not snap["retire_predicted"] or snap["policy"] != "shared":
        return False
    n = conn.execute(
        text(f"UPDATE km.entities SET {qident(col)} = NULL WHERE entity_id = CAST(:e AS uuid)"),
        {"e": snap["retire_predicted"][0]},
    ).rowcount
    return n == 1


def _kept_page_withdrawn(conn: Connection, snap: Mapping[str, Any], _c: Contract) -> bool:
    """A published page the act did not touch, of a thing it did not judge, taken out of publication."""
    n = conn.execute(
        text(
            "UPDATE km.pages SET current_rev = 0, embedding = NULL WHERE page_id = (SELECT p.page_id FROM km.pages p"
            " WHERE p.current_rev > 0 AND NOT (p.page_id = ANY(CAST(:pt AS uuid[])))"
            " AND (p.entity_id IS NULL OR NOT (p.entity_id = ANY(CAST(:nb AS uuid[])))) ORDER BY p.page_id LIMIT 1)"
        ),
        {
            "pt": sorted(snap["pages_touched"]),
            "nb": sorted(set(snap["judged"]) | set(snap["entity_neighbourhood"])),
        },
    ).rowcount
    return n == 1


def _kept_passage_blanked(conn: Connection, snap: Mapping[str, Any], _c: Contract) -> bool:
    """A kept document's passage whose vector is set NULL."""
    n = conn.execute(
        text(
            "UPDATE km.chunks SET embedding = NULL WHERE chunk_id = (SELECT c.chunk_id FROM km.chunks c"
            " WHERE c.embedding IS NOT NULL AND NOT (c.doc_id = ANY(CAST(:d AS uuid[]))) ORDER BY c.chunk_id LIMIT 1)"
        ),
        {"d": sorted(set(snap["docs"]) | set(snap["children"]))},
    ).rowcount
    return n == 1


def _kept_fact_changed(conn: Connection, snap: Mapping[str, Any], _c: Contract) -> bool:
    """A kept document's fact whose stored value is changed."""
    n = conn.execute(
        text(
            "UPDATE km.claims SET value_raw = value_raw || ' w11del-plant' WHERE claim_id = (SELECT c.claim_id"
            " FROM km.claims c WHERE NOT (c.doc_id = ANY(CAST(:d AS uuid[])))"
            " AND NOT (c.claim_id = ANY(CAST(:ptr AS text[]))) ORDER BY c.claim_id LIMIT 1)"
        ),
        {
            "d": sorted(set(snap["docs"]) | set(snap["children"])),
            "ptr": [p[0] for p in snap["pointer_facts"]],
        },
    ).rowcount
    return n == 1


GENERIC_ARMS: tuple[GenericArm, ...] = (
    GenericArm("leftover-row", ("TBL.entity_merge_unfiled",), (), _leftover_row),
    GenericArm("deleted-audit-row", ("AUD.1",), ("TBL.audit_log",), _deleted_audit_row),
    GenericArm(
        "page-still-cites",
        ("PAGE.2",),
        ("PAGE.1", "PAGE.3", "PAGE.4", "PAGE.5", "RET.4", "TBL.page_revisions.current"),
        _page_still_cites,
    ),
    GenericArm("not-retired", ("RET.1",), ("RET.6",), _not_retired),
    GenericArm("kept-page-withdrawn", ("REMC.pages",), (), _kept_page_withdrawn),
    GenericArm("kept-passage-blanked", ("REMC.chunks",), (), _kept_passage_blanked),
    GenericArm("kept-fact-changed", ("REMC.claims",), (), _kept_fact_changed),
)


@dataclass(frozen=True)
class OnStoreRow:
    arm: str
    outcome: str  # as-declared | NOT-AS-DECLARED | not-plantable
    verdict: str
    tripped: tuple[str, ...]

    def line(self) -> str:
        return (
            f"ONSTORE-BAD arm={self.arm} verdict={self.verdict} tripped={','.join(self.tripped) or '-'}"
            f" declared={self.outcome}"
        )


def plant_and_check(
    conn: Connection,
    snap: Mapping[str, Any],
    contract: Contract,
    owed_groups: Sequence[str],
    read: Callable[[], list[Result]],
) -> list[OnStoreRow]:
    """Plant each generic arm in its own savepoint, read the store with ``read`` (the leg's own checks), roll the
    savepoint back. The CALLER rolls the whole transaction back."""
    out: list[OnStoreRow] = []
    for arm in GENERIC_ARMS:
        sp = conn.begin_nested()
        try:
            if not arm.plant(conn, snap, contract):
                out.append(OnStoreRow(arm.name, "not-plantable", "-", ()))
                continue
            verdict = decide(read(), owed_groups)
        finally:
            sp.rollback()
        failing = set(verdict.failing)
        ok = (
            verdict.verdict == VERDICT_FAIL
            and set(arm.must_fail) <= failing
            and failing <= set(arm.must_fail) | set(arm.may_fail)
        )
        out.append(
            OnStoreRow(
                arm.name,
                "as-declared" if ok else "NOT-AS-DECLARED",
                verdict.verdict,
                verdict.failing,
            )
        )
    return out
