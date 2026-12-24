"""THE IDENTITY READ (DESIGN-KG r1.6 1.11 step (1); CONTRACT-K3 3.6 and section 5 ENTRY CONDITIONS 4 .. 6): what a rebuild's
inputs are, as counts and hashes, so that the live store and C-G's final build can be shown equal before the switch (any
difference stops it), and the person's acts that a rebuild would lose. Reads only; no text leaves (LANE.09).

  documents       (doc id, sha256, status) of every document
  chunks          (chunk id, sha256 of its text)
  payloads        the stored extraction payloads (km.graph.rebuild.digest.payload_digest)
  run_ids         (doc id, recovered extract run id, valid passes) of every live document (the C1 thread)
  code_sha        the checkout's commit, given by the caller
  graph_levers    the [graph] table and [adjudication].dev_mode of the km.toml the run reads, hashed: COMPARED
  switch_levers   [removal], [intake] and [system].phase, hashed: set by ruling at the switch, LISTED
  embed           each embed sentinel pin the caller names: its sha256 and its serve identity (PLANE.19 .. PLANE.21);
                  the LIVE engine root is read at the runbook's step by the existing probe, never here (no model call)
  person_records  a PERSON's recorded DIFFERENTs (km.entity_distinct, source 'person', standing): count and digest of
                  their key pairs (C-27: a record written between a recorded rebuild and its replay turns a join into a
                  mint; the two counts must be equal)
  person_acts     ENTRY CONDITION 4's five counts, and condition 6's: a person's merge still in force"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from km.claims.adjudication.actors import HUMAN_ACTOR_SQL, V1_MACHINE_ACTOR
from km.claims.extract import ELIGIBLE_KINDS, INELIGIBLE_SOURCE_TYPES
from km.graph.link.ledger import PERSON_ACT_SQL
from km.graph.rebuild.digest import payload_digest

__all__ = ["LIVE_STATUSES", "compare", "person_acts", "read_identity", "rebuild_documents"]

#: The documents a rebuild runs over: their content is in the graph (km.graph.link.generators.family.LIVE_DOCUMENT).
LIVE_STATUSES: tuple[str, ...] = ("active", "degraded")
#: A HELD newer version (R-147-74; km.ingest.intake.HELD_META_KEY): it contributes nothing and the driver skips it.
HELD_META_KEY = "held_version"


def _sha(lines: Sequence[str] | Any) -> tuple[int, str]:
    h = hashlib.sha256()
    n = 0
    for line in lines:
        h.update(str(line).encode("utf-8"))
        h.update(b"\n")
        n += 1
    return n, h.hexdigest()


#: A live document the extract stage never reads (D-2586, found by rehearsal P-2): its source type is one that is not
#: extracted, or it has chunks and none passes ``km.claims.extract.load_extract_doc``'s filter. It holds nothing to replay, so it
#: is left out and counted. Any staged payload, extraction pass, fact, relation or mention of it keeps it IN: a document that was
#: extracted and lost its staged input must still be refused (documents.refused_c1), never skipped.
_NOT_EXTRACTABLE_SQL = (
    "((CAST(d.source_type AS text) = ANY(:bad_types)"
    "  OR (EXISTS (SELECT 1 FROM km.chunks c WHERE c.doc_id = d.doc_id)"
    "      AND NOT EXISTS (SELECT 1 FROM km.chunks c WHERE c.doc_id = d.doc_id AND c.kind = ANY(:kinds)"
    "                      AND NOT c.quoted AND c.extract_eligible AND c.retrievable)))"
    " AND NOT EXISTS (SELECT 1 FROM km.chunk_extractions x WHERE x.doc_id = d.doc_id)"
    " AND NOT EXISTS (SELECT 1 FROM km.extraction_passes p WHERE p.doc_id = d.doc_id)"
    " AND NOT EXISTS (SELECT 1 FROM km.claims f WHERE f.doc_id = d.doc_id)"
    " AND NOT EXISTS (SELECT 1 FROM km.relations r WHERE r.doc_id = d.doc_id)"
    " AND NOT EXISTS (SELECT 1 FROM km.entity_mentions m WHERE m.doc_id = d.doc_id))"
)


def rebuild_documents(conn: Connection) -> tuple[list[uuid.UUID], dict[str, int]]:
    """THE ORDER RULE's documents (1.11 (ii)): every live document, by ingest time then id; a held version and a
    document the extract stage never reads skipped. Returns the ordered ids and the counts of what was left out
    (``held``; ``not_extractable``; other statuses by name)."""
    rows = conn.execute(
        text(
            "SELECT d.doc_id, CAST(d.status AS text) AS status, COALESCE(d.meta ? :held, false) AS held,"
            f" {_NOT_EXTRACTABLE_SQL} AS not_extractable"
            " FROM km.documents d ORDER BY d.ingested_at, d.doc_id"
        ),
        {
            "held": HELD_META_KEY,
            "kinds": list(ELIGIBLE_KINDS),
            "bad_types": sorted(INELIGIBLE_SOURCE_TYPES),
        },
    ).all()
    out: list[uuid.UUID] = []
    skipped: dict[str, int] = {}
    for r in rows:
        if r.held:
            skipped["held"] = skipped.get("held", 0) + 1
        elif r.status not in LIVE_STATUSES:
            skipped[f"status.{r.status}"] = skipped.get(f"status.{r.status}", 0) + 1
        elif r.not_extractable:
            skipped["not_extractable"] = skipped.get("not_extractable", 0) + 1
        else:
            out.append(r.doc_id)
    return out, skipped


#: A review item a PERSON decided (``decided_by`` NULL means undecided there, unlike an audit row's actor).
_PERSON_DECIDED = (
    "(decided_by IS NOT NULL AND decided_by NOT LIKE 'system:%' AND decided_by <> '"
    + V1_MACHINE_ACTOR
    + "')"
)

_PERSON_ACTS_SQL = text(
    "SELECT"
    f" (SELECT count(*) FROM km.audit_log WHERE action = 'entity.unmerge' AND {PERSON_ACT_SQL}) AS unmerge,"
    f" (SELECT count(*) FROM km.audit_log WHERE action = 'entity.merge' AND {PERSON_ACT_SQL}) AS merge,"
    " (SELECT count(*) FROM km.review_items WHERE kind = 'entity_merge' AND status <> 'open'"
    f"   AND {_PERSON_DECIDED} AND COALESCE(decision ->> 'action', status) ILIKE 'reject%') AS items_rejected,"
    " (SELECT count(*) FROM km.review_items WHERE kind = 'entity_merge' AND status <> 'open'"
    f"   AND {_PERSON_DECIDED} AND COALESCE(decision ->> 'action', status) NOT ILIKE 'reject%') AS items_accepted,"
    " (SELECT count(*) FROM km.audit_log WHERE action IN ('entity.designator_split', 'entity.designator_rejoin',"
    f"   'resolver.translit_unbind', 'entity.detach') AND {HUMAN_ACTOR_SQL}) AS split_unbind"
)

#: ENTRY CONDITION 6 (D-2262 K-5): a PERSON's 'entity.merge' whose loser is still merged into its winner (followed up
#: merged_into, so a later merge of the winner does not hide it).
_MERGES_IN_FORCE_SQL = text(
    "SELECT m.id FROM km.audit_log m"
    f" WHERE m.action = 'entity.merge' AND {PERSON_ACT_SQL}"
    " AND EXISTS (WITH RECURSIVE up AS ("
    "   SELECT e.entity_id, e.merged_into, 0 AS depth FROM km.entities e"
    "   WHERE CAST(e.entity_id AS text) = m.ref ->> 'loser'"
    "   UNION ALL SELECT e.entity_id, e.merged_into, up.depth + 1 FROM km.entities e JOIN up"
    "   ON e.entity_id = up.merged_into WHERE up.depth < 64)"
    "   SELECT 1 FROM up WHERE CAST(up.merged_into AS text) = m.ref ->> 'winner')"
    " ORDER BY m.id"
)


def person_acts(conn: Connection) -> dict[str, Any]:
    """Condition 4's five counts (a person's merges, unmerges, entity_merge items he decided either way, splits, re-joins
    and unbinds) and condition 6's audit ids of a person's merge still in force. Counts and ids only."""
    r = conn.execute(_PERSON_ACTS_SQL).one()
    in_force = [int(i) for i in conn.execute(_MERGES_IN_FORCE_SQL).scalars()]
    return {
        "entity.unmerge": int(r.unmerge),
        "entity.merge": int(r.merge),
        "entity_merge.rejected": int(r.items_rejected),
        "entity_merge.accepted": int(r.items_accepted),
        "split_rejoin_unbind": int(r.split_unbind),
        "merges_in_force": in_force,
    }


def _person_records(conn: Connection) -> dict[str, Any]:
    rows = conn.execute(
        text(
            "SELECT language_a, name_key_a, language_b, name_key_b, cell FROM km.entity_distinct"
            " WHERE source = 'person' AND evidence_lost_at IS NULL"
            # a record he lifted does not stand (OI-1278), as km.graph.contract.fragments.DISTINCT_BLOCKS_SQL reads it
            " AND NOT EXISTS (SELECT 1 FROM km.link_decisions l WHERE l.decision_id = km.entity_distinct.decision_id"
            " AND l.mode = 'person' AND l.reverted_audit_id IS NOT NULL)"
        )
    ).all()
    lines = sorted(
        json.dumps(
            [sorted([[r.language_a, r.name_key_a], [r.language_b, r.name_key_b]]), r.cell],
            ensure_ascii=False,
        )
        for r in rows
    )
    n, digest = _sha(lines)
    return {"count": n, "sha256": digest}


def read_identity(
    conn: Connection,
    *,
    toml: Mapping[str, Any],
    code_sha: str,
    embed_pins: Sequence[Path] = (),
    recover: Callable[[Connection, uuid.UUID], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """1.11 step (1)'s record. ``recover``: the run-id recovery (eval/tools/remediate_hard_id.py, by path; the driver
    passes it). Only counts, ids of documents and hashes."""
    from km.common.embed_pin import file_sha256, load_pin_doc, pin_identity

    out: dict[str, Any] = {"code_sha": code_sha}
    n, d = _sha(
        f"{r.doc_id}|{r.sha256}|{r.status}"
        for r in conn.execute(
            text(
                "SELECT doc_id::text AS doc_id, sha256, CAST(status AS text) AS status FROM km.documents ORDER BY doc_id::text"
            )
        )
    )
    out["documents"] = {"count": n, "sha256": d}
    n, d = _sha(
        f"{r.chunk}|{r.text_sha}"
        for r in conn.execute(
            text(
                "SELECT chunk_id::text AS chunk, encode(sha256(convert_to(text, 'UTF8')), 'hex') AS text_sha FROM km.chunks"
                " ORDER BY chunk_id::text"
            )
        )
    )
    out["chunks"] = {"count": n, "sha256": d}
    out["payloads"] = payload_digest(conn)
    docs, skipped = rebuild_documents(conn)
    out["rebuild_documents"] = {"count": len(docs), "skipped": skipped}
    if recover is not None:
        lines = []
        for doc in sorted(docs, key=str):
            got = recover(conn, doc)
            lines.append(f"{doc}|{got.get('run_id')}|{got.get('n_passes')}")
        n, d = _sha(lines)
        out["run_ids"] = {"count": n, "sha256": d}
    # Two CLASSES (DRIVER-NOTE-L9b r1a section 2, REVIEW-L9a-r0 m-5): the levers the rebuild reads, COMPARED at step (1);
    # the switch's own levers, set by ruling at the switch and only LISTED (C-G's copied km.toml has
    # [removal].retire_unevidenced on, which the driver requires; the live km.toml has it off until the flips).
    out["graph_levers"] = {
        "sha256": _lever_sha(
            {
                "graph": toml.get("graph"),
                "adjudication.dev_mode": (toml.get("adjudication") or {}).get("dev_mode"),
            }
        )
    }
    out["switch_levers"] = {
        "sha256": _lever_sha(
            {
                "removal": toml.get("removal"),
                "intake": toml.get("intake"),
                "system.phase": (toml.get("system") or {}).get("phase"),
            }
        )
    }
    pins = []
    for p in embed_pins:
        doc = load_pin_doc(Path(p))
        pins.append(
            {"file": Path(p).name, "sha256": file_sha256(Path(p)), "identity": pin_identity(doc)}
        )
    out["embed"] = pins
    out["person_records"] = _person_records(conn)
    out["person_acts"] = person_acts(conn)
    return out


def _lever_sha(levers: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(levers, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()


#: Keys two databases' records differ on by construction: never compared.
NOT_COMPARED: tuple[str, ...] = ("database",)


def compare(a: Mapping[str, Any], b: Mapping[str, Any], *, ignore: Sequence[str] = ()) -> list[str]:
    """The top-level keys on which two identity records differ (``ignore`` and :data:`NOT_COMPARED` left out). Empty:
    equal."""
    keys = sorted((set(a) | set(b)) - set(ignore) - set(NOT_COMPARED))
    return [k for k in keys if a.get(k) != b.get(k)]
