"""The KNOWN-BAD ARMS of the OI-1148 card's sensitivity proof (R-147-13; R-139-13: a known-worse is a SYNTHESIZED
OUTPUT, never a manipulated input).

Each arm takes the known-good END STATE (a store after a correct removal) and plants ONE defect a wrong removal
would leave. The card must print FAIL on every arm, on the checks the arm names (``must_fail``), and on no check
outside ``may_fail`` (attribution: an arm that trips unrelated checks would hide a blind check behind a loud one).

A database arm runs inside a SAVEPOINT the proof rolls back; a file arm returns an ``undo`` the proof calls.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from w11del.fixture import Fx, add_revision

Undo = Callable[[], None]


@dataclass
class World:
    """What an arm may change: the open connection, the fixture ids, the file roots, and the proof's stand-ins for
    the route reads and the product registry."""

    conn: Connection
    fx: Fx
    roots: dict[str, Path]
    route_state: dict[str, Any] = field(default_factory=dict)
    registry: dict[str, str] = field(default_factory=dict)
    pending: set[str] = field(default_factory=set)

    def x(self, sql: str, **binds: Any) -> None:
        self.conn.execute(text(sql), binds)


@dataclass(frozen=True)
class Arm:
    name: str
    what: str
    must_fail: tuple[str, ...]
    may_fail: tuple[str, ...] = ()
    phase: str = "drained"
    policy: str = "shared"
    apply: Callable[[World], Undo | None] = lambda w: None
    headline: bool = False


def _noop() -> None:
    return None


def _rewrite(path: Path, data: bytes) -> Undo:
    """Change a file's bytes; the undo restores bytes, mode and times exactly."""
    st = path.stat()
    old = path.read_bytes()

    def undo() -> None:
        path.write_bytes(old)
        os.chmod(path, st.st_mode)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))

    path.write_bytes(data)
    return undo


def _leftover_row(w: World) -> None:
    w.x(
        "INSERT INTO km.entity_merge_unfiled (producer, decision_path, surface, language, left_entity_id, right_entity_id, predicate, ref, chunk_id)"
        " VALUES ('resolve', 'synthetic', 'synthetic', 'en', :l, :r, '{}', '{}', :c)",
        l=w.fx.thing["keep"],
        r=w.fx.thing["other"],
        c=w.fx.chunk["c1a"],
    )


def _leftover_jsonb(w: World) -> None:
    # a leftover in a column nobody registered as a key: an id inside a json value of a kept document's job row
    w.x(
        "INSERT INTO km.jobs (stage, doc_id, status, payload) VALUES ('regen_pages', NULL, 'done', CAST(:p AS jsonb))",
        p=json.dumps({"synthetic": {"claims": [w.fx.fact["g1"]]}}),
    )


def _deleted_audit_row(w: World) -> None:
    w.x(
        "DELETE FROM km.audit_log WHERE id = (SELECT min(id) FROM km.audit_log WHERE action = 'w11del.fixture.other')"
    )


def _edited_audit_row(w: World) -> None:
    w.x(
        "UPDATE km.audit_log SET ref = '{}' WHERE id = (SELECT min(id) FROM km.audit_log WHERE action = 'w11del.fixture.merge')"
    )


def _touched_original(w: World) -> Undo:
    p = w.roots["source"] / "inbox" / "w11del-fixture-D1.txt"
    return _rewrite(p, p.read_bytes()[:-2] + b"X\n")


def _touched_original_time(w: World) -> Undo:
    p = w.roots["source"] / "inbox" / "w11del-fixture-D3.txt"
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    return lambda: os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))


def _deleted_original(w: World) -> Undo:
    p = w.roots["source"] / "inbox" / "w11del-fixture-D2.txt"
    st, old = p.stat(), p.read_bytes()
    p.unlink()

    def undo() -> None:
        p.write_bytes(old)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))

    return undo


def _page_still_cites(w: World) -> None:
    # the rebuild did not publish and the old revision stayed: today's keep-last-projection ending
    w.x(
        "UPDATE km.pages SET current_rev = 2, embedding = CAST(:v AS vector) WHERE page_id = :p",
        p=w.fx.page["P_keep"],
        v="[" + ",".join(["0.5"] * 1024) + "]",
    )


VEC_HALF = "[" + ",".join(["0.5"] * 1024) + "]"


# ---- what must STAY, changed instead of deleted (REVIEW-DEL8-card MAJOR-1: P1 .. P8b) ----
def _untouched_page_withdrawn(w: World) -> None:
    w.x(
        "UPDATE km.pages SET current_rev = 0, embedding = NULL WHERE page_id = :p",
        p=w.fx.page["P_other"],
    )


def _kept_passage_vector_blanked(w: World) -> None:
    w.x("UPDATE km.chunks SET embedding = NULL WHERE chunk_id = :c", c=w.fx.chunk["c4b"])


def _kept_passage_text_changed(w: World) -> None:
    w.x(
        "UPDATE km.chunks SET text = 'synthetic passage rewritten' WHERE chunk_id = :c",
        c=w.fx.chunk["c4b"],
    )


def _kept_document_bodies_scrubbed(w: World) -> None:
    w.x("UPDATE km.job_llm_usage SET bodies = NULL WHERE doc_id = :d", d=w.fx.doc["D3"])


def _unrelated_tension_retracted(w: World) -> None:
    w.x(
        "UPDATE km.tensions SET retracted_at = now(), retracted_reason = 'pole_removed' WHERE tension_id = :t",
        t=w.fx.misc["tn_other"],
    )


def _unrelated_review_item_closed(w: World) -> None:
    w.x(
        "UPDATE km.review_items SET status = 'auto_resolved', decided_by = 'system:removal', decided_at = now()"
        " WHERE item_id = :i",
        i=w.fx.misc["ri_other"],
    )


def _child_page_item_closed(w: World) -> None:
    # the open page-diff item of a page the act never rebuilds (its thing only points at a judged one): A-3 (D-2549)
    w.x(
        "UPDATE km.review_items SET status = 'auto_resolved', decided_by = 'system:regen', decided_at = now()"
        " WHERE item_id = :i",
        i=w.fx.misc["ri_childpage"],
    )


def _kept_document_row_changed(w: World) -> None:
    w.x(
        "UPDATE km.documents SET filename = 'w11del-fixture-changed.txt', language = 'ru' WHERE doc_id = :d",
        d=w.fx.doc["D4"],
    )


def _kept_fact_changed(w: World) -> None:
    w.x(
        "UPDATE km.claims SET value_raw = 'synthetic changed', quote = 'synthetic changed' WHERE claim_id = :f",
        f=w.fx.fact["o2"],
    )


def _kept_thing_renamed(w: World) -> None:
    w.x(
        "UPDATE km.entities SET canonical_name = 'w11del-fixture-renamed', description_embedding = NULL"
        " WHERE entity_id = :e",
        e=w.fx.thing["other"],
    )


def _kept_thing_vector_blanked(w: World) -> None:
    w.x(
        "UPDATE km.entities SET description_embedding = NULL WHERE entity_id = :e",
        e=w.fx.thing["other"],
    )


def _kept_judged_thing_vector_blanked(w: World) -> None:
    # a thing that LOST a fact and keeps evidence: it is not retired, so its vector stays
    w.x(
        "UPDATE km.entities SET description_embedding = NULL WHERE entity_id = :e",
        e=w.fx.thing["keep"],
    )


def _kept_judged_thing_identifiers_cleared(w: World) -> None:
    # a thing that LOST a fact and keeps evidence: it is not retired, so its identifiers stay
    w.x(
        "UPDATE km.entities SET identifiers = '{}'::jsonb WHERE entity_id = :e",
        e=w.fx.thing["keep"],
    )


def _person_decision_overwritten(w: World) -> None:
    # a tension a person decided, with NO removed pole, retracted by machine (R-147-82's last clause)
    w.x(
        "UPDATE km.tensions SET retracted_at = now(), retracted_reason = 'pole_removed' WHERE tension_id = :t",
        t=w.fx.misc["tn_person_other"],
    )


def _kept_thing_aliases_deleted(w: World) -> None:
    w.x("DELETE FROM km.entity_aliases WHERE entity_id = :e", e=w.fx.thing["other"])


def _kept_conversation_changed(w: World) -> None:
    w.x(
        "UPDATE km.conversations SET title = 'synthetic changed' WHERE conversation_id = :c",
        c=w.fx.misc["conv"],
    )


def _person_tension_retracted_other_word(w: World) -> None:
    w.x(
        "UPDATE km.tensions SET retracted_at = now(), retracted_reason = 'w11del_other_word' WHERE tension_id = :t",
        t=w.fx.misc["tn_person"],
    )


def _person_tension_reset(w: World) -> None:
    w.x(
        "UPDATE km.tensions SET status = 'open', resolved_by = NULL WHERE tension_id = :t",
        t=w.fx.misc["tn_person"],
    )


def _kept_pointer_wiped(w: World) -> None:
    # an over-broad pointer rule: a kept fact's pointer to another KEPT fact set NULL
    w.x("UPDATE km.claims SET superseded_by = NULL WHERE claim_id = :f", f=w.fx.fact["o1"])


def _kept_cluster_changed(w: World) -> None:
    w.x(
        "UPDATE km.clusters SET norm_key = 'w11del-changed' WHERE cluster_id = :k",
        k=w.fx.cluster["K1"],
    )


def _kept_mention_unbound(w: World) -> None:
    w.x("UPDATE km.entity_mentions SET entity_id = NULL WHERE chunk_id = :c", c=w.fx.chunk["c4a"])


# ---- the captures (MAJOR-2), the audit vocabulary (m-1), the filings (m-15), the new tables ----
def _capture_left(w: World) -> Undo:
    from w11del.fixture import capture_path

    p = capture_path(w.roots["derived"], w.fx, "D1")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({"doc_id": w.fx.doc["D1"], "request": "synthetic request body"}),
        encoding="utf-8",
    )
    return p.unlink


def _other_capture_deleted(w: World) -> Undo:
    from w11del.fixture import capture_path

    p = capture_path(w.roots["derived"], w.fx, "D3")
    st, old = p.stat(), p.read_bytes()
    p.unlink()

    def undo() -> None:
        p.write_bytes(old)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))

    return undo


def _other_capture_changed(w: World) -> Undo:
    from w11del.fixture import capture_path

    p = capture_path(w.roots["derived"], w.fx, "D3")
    return _rewrite(p, json.dumps({"doc_id": w.fx.doc["D3"], "request": ""}).encode())


def _file_added_under_source(w: World) -> Undo:
    p = w.roots["source"] / "inbox" / "w11del-fixture-added.txt"
    p.write_bytes(b"synthetic added file\n")
    return p.unlink


def _audit_add(key: str, value: Any, action: str = "document.remove") -> Callable[[World], None]:
    def apply(w: World) -> None:
        w.x(
            "UPDATE km.audit_log SET ref = ref || CAST(:t AS jsonb) WHERE action = :a AND ref ->> 'doc_id' = :d",
            d=w.fx.doc["D1"],
            a=action,
            t=json.dumps({key: value}),
        )

    return apply


def _audit_counts_wrong(w: World) -> None:
    w.x(
        "UPDATE km.audit_log SET ref = jsonb_set(ref, '{counts,chunks}', '99') WHERE action = 'document.remove'"
        " AND ref ->> 'doc_id' = :d",
        d=w.fx.doc["D1"],
    )


def _audit_no_actor(w: World) -> None:
    w.x(
        "UPDATE km.audit_log SET actor = '' WHERE action = 'document.remove' AND ref ->> 'doc_id' = :d",
        d=w.fx.doc["D2"],
    )


def _orphan_item_not_filed(w: World) -> None:
    w.x("DELETE FROM km.review_items WHERE ref ->> 'basis' = 'removal_orphan'")


def _orphan_item_machine_closed(w: World) -> None:
    w.x(
        "UPDATE km.review_items SET status = 'auto_resolved' WHERE ref ->> 'basis' = 'removal_orphan'"
    )


def _retired_keeps_alias(w: World) -> None:
    from w11del.fixture import write_alias

    write_alias(w.conn, w.fx.thing["gone"], "w11del-fixture-gone")


def _retire_ledger_row_missing(w: World) -> None:
    w.x(
        "DELETE FROM km.admission_ledger WHERE entity_id = :e AND verdict = 'retired'",
        e=w.fx.thing["relonly"],
    )


def _ledger_vector_left(w: World) -> None:
    w.x(
        "UPDATE km.admission_ledger SET before_vector = CAST(:v AS vector) WHERE entity_id = :e AND verdict = 'entity'",
        e=w.fx.thing["gone"],
        v=VEC_HALF,
    )


def _decide_state_left(w: World) -> None:
    w.x(
        "UPDATE km.decide_records SET state = CAST(:s AS jsonb) WHERE doc_sha256 = :h",
        s=json.dumps({"shown": "synthetic state"}),
        h=w.fx.sha["D1"],
    )


def _decide_record_deleted(w: World) -> None:
    w.x("DELETE FROM km.decide_records WHERE doc_sha256 = :h", h=w.fx.sha["D1"])


def _replay_row_left(w: World) -> None:
    w.x(
        "INSERT INTO km.graph_replay_log (run_id, kind, lookup_key, address) VALUES ('w11del-plant', 'parse', 'k', CAST(:a AS jsonb))",
        a=json.dumps({"doc": w.fx.doc["D1"]}),
    )


def _candidate_left(w: World) -> None:
    w.x(
        "INSERT INTO km.link_candidates (entity_a, entity_b, name_key_a, name_key_b, language_a, language_b, cell,"
        " generator, evidence_chunk_ids, evidence_hash) VALUES (:a, :b, 'w11del-a', 'w11del-b', 'en', 'en', 'en',"
        " 'g_vec', CAST(:c AS uuid[]), 'w11del-plant')",
        a=w.fx.thing["keep"],
        b=w.fx.thing["other"],
        c=[w.fx.chunk["c1a"]],
    )


def _property_link_left(w: World) -> None:
    w.x(
        "INSERT INTO km.property_links (entity_id, language_a, norm_surface_a, language_b, norm_surface_b,"
        " category_group, verdict, evidence_chunk_ids, actor) VALUES (:e, 'en', 'w11del-plant', 'en', 'w11del-b',"
        " 'synthetic', 'same', CAST(:c AS uuid[]), 'machine')",
        e=w.fx.thing["keep"],
        c=[w.fx.chunk["c1b"]],
    )


def _decision_record_deleted(w: World) -> None:
    w.x("DELETE FROM km.link_decisions WHERE decision_id = :i", i=w.fx.misc["decision/lost"])


def _conflict_act_deleted(w: World) -> None:
    w.x("DELETE FROM km.conflict_acts WHERE tension_id = :t", t=w.fx.misc["tn_machine"])


def _distinct_record_deleted(w: World) -> None:
    w.x("DELETE FROM km.entity_distinct WHERE source = 'person'")


def _either_partly_removed(w: World) -> None:
    w.x(
        "DELETE FROM km.semantic_verdicts WHERE verdict_id = (SELECT min(CAST(verdict_id AS text))::uuid"
        " FROM km.semantic_verdicts)"
    )


def _either_new_row(w: World) -> None:
    w.x(
        "INSERT INTO km.semantic_verdicts (claim_ids, cross_doc, model, pair_key, prompt_version, verdict)"
        " VALUES (CAST(:c AS text[]), true, 'w11del-plant', 'w11del-plant', 'w11del-plant', 'compatible')",
        c=[w.fx.fact["g1"], w.fx.fact["k3"]],
    )


def _none_table_names_removed(w: World) -> None:
    w.x(
        "INSERT INTO km.attributes (attribute_id, canonical_name, value_type) VALUES (gen_random_uuid(), :n, 'text')",
        n="w11del-plant " + w.fx.chunk["c1a"],
    )


def _resubmit_bound_to_retired(w: World) -> None:
    # after the re-submission a new fact is bound to a RETIRED thing (AL-2.5: a returning name mints a new row)
    w.x(
        "UPDATE km.claims SET entity_id = :e WHERE claim_id = :f",
        e=w.fx.thing["gone"],
        f=w.fx.h("fact2/D1"),
    )
    w.x(
        "UPDATE km.entities e SET claim_count = (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id)"
        " WHERE e.entity_id = ANY(CAST(:e AS uuid[]))",
        e=[w.fx.thing["gone"], w.fx.thing["keep"]],
    )


def _resubmit_unretired(w: World) -> None:
    w.x("UPDATE km.entities SET standing = NULL WHERE entity_id = :e", e=w.fx.thing["gone"])


# ---- a held version and its two releases (MAJOR-5; R-147-70, R-147-74) ----
def _older_version_deleted_while_held(w: World) -> None:
    w.x("DELETE FROM km.claims WHERE doc_id = :d", d=w.fx.doc["D4"])


def _older_version_changed_while_held(w: World) -> None:
    w.x("UPDATE km.documents SET status = 'quarantined' WHERE doc_id = :d", d=w.fx.doc["D4"])


def _directed_replace_left_the_old(w: World) -> None:
    w.x(
        "INSERT INTO km.documents (doc_id, sha256, filename, ext, source_type, authority_tier, status, language)"
        " VALUES (:d, :s, 'w11del-fixture-D4.txt', 'txt', 'other', 3, 'active', 'en')",
        d=w.fx.doc["D4"],
        s=w.fx.sha["D4"],
    )


def _keep_beside_removed_the_old(w: World) -> None:
    w.x("DELETE FROM km.entity_mentions WHERE doc_id = :d", d=w.fx.doc["D4"])
    w.x("DELETE FROM km.job_llm_usage WHERE doc_id = :d", d=w.fx.doc["D4"])
    w.x("DELETE FROM km.jobs WHERE doc_id = :d", d=w.fx.doc["D4"])
    w.x("DELETE FROM km.claims WHERE doc_id = :d", d=w.fx.doc["D4"])
    w.x("DELETE FROM km.chunks WHERE doc_id = :d", d=w.fx.doc["D4"])
    w.x(
        "UPDATE km.documents SET version_kept_of = NULL WHERE version_kept_of = :d",
        d=w.fx.doc["D4"],
    )
    w.x("DELETE FROM km.documents WHERE doc_id = :d", d=w.fx.doc["D4"])


def _version_link_missing(w: World) -> None:
    w.x("UPDATE km.documents SET version_kept_of = NULL WHERE doc_id = :d", d=w.fx.misc["held_doc"])


def _release_by_machine(w: World) -> None:
    w.x(
        "UPDATE km.review_items SET status = 'auto_resolved', decided_by = 'system:intake' WHERE item_id = :i",
        i=w.fx.misc["held_item"],
    )


def _released_version_contributes_nothing(w: World) -> None:
    w.x("DELETE FROM km.claims WHERE doc_id = :d", d=w.fx.misc["held_doc"])
    w.x("DELETE FROM km.chunks WHERE doc_id = :d", d=w.fx.misc["held_doc"])
    w.x(
        "UPDATE km.entities e SET claim_count = (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id)"
        " WHERE e.entity_id = :e",
        e=w.fx.thing["other"],
    )


def _released_version_still_held(w: World) -> None:
    w.x("UPDATE km.documents SET status = 'intake' WHERE doc_id = :d", d=w.fx.misc["held_doc"])


def _page_new_rev_dead_relation(w: World) -> None:
    # a NEW revision that still carries the marker of a dropped relation (the other end was never queued: OI-1217)
    w.x("DELETE FROM km.page_revisions WHERE page_id = :p AND rev = 2", p=w.fx.page["P_relkeep"])
    add_revision(w.conn, w.fx, "P_relkeep", 2, [], [], ["R3", "R2"], publish=True)


def _page_dead_marker_nbsp(w: World) -> None:
    # whitespace codepoints around a dead marker must not hide it (EVAL.03, the C1 whitespace audit)
    w.x("DELETE FROM km.page_revisions WHERE page_id = :p AND rev = 3", p=w.fx.page["P_keep"])
    add_revision(w.conn, w.fx, "P_keep", 3, ["k3"], [], ["R1"], publish=True, pad=" ‌ ")


def _page_lists_dropped_relation(w: World) -> None:
    # the rebuilt revision still LISTS a dropped relation among its contributing relations (MG-7; A3.7 (iii))
    w.x(
        "UPDATE km.page_revisions SET contributing_relation_ids = CAST(:r AS uuid[]) WHERE page_id = :p AND rev = 3",
        p=w.fx.page["P_keep"],
        r=[w.fx.rel["R1"]],
    )


def _floor_page_published(w: World) -> None:
    # rebuilt without the removed facts, cites nothing missing, yet published below the three-fact floor
    add_revision(w.conn, w.fx, "P_floor", 2, ["f3", "f4"], [], [], publish=True)


def _withdrawn_page_keeps_vector(w: World) -> None:
    w.x(
        "UPDATE km.pages SET embedding = CAST(:v AS vector) WHERE page_id = :p",
        p=w.fx.page["P_gone"],
        v="[" + ",".join(["0.5"] * 1024) + "]",
    )


def _raw_copy_left(w: World) -> Undo:
    sha = w.fx.sha["D1"]
    p = w.roots["raw"] / sha[:2] / f"{sha}.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(w.fx.body["D1"])
    return p.unlink


def _derived_entry_left(w: World) -> Undo:
    sha = w.fx.sha["D2"]
    p = w.roots["derived"] / "claimcapture" / sha[:2] / f"{sha}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"synthetic derived entry\n")
    return p.unlink


def _other_raw_copy_deleted(w: World) -> Undo:
    sha = w.fx.sha["D4"]
    p = w.roots["raw"] / sha[:2] / f"{sha}.txt"
    st, old = p.stat(), p.read_bytes()
    p.unlink()

    def undo() -> None:
        p.write_bytes(old)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))

    return undo


def _not_retired(w: World) -> None:
    w.x("UPDATE km.entities SET standing = NULL WHERE entity_id = :e", e=w.fx.thing["relonly"])


def _false_retire(w: World) -> None:
    # the closure broken: a thing a kept row points at was retired
    w.x("UPDATE km.entities SET standing = 'retired' WHERE entity_id = :e", e=w.fx.thing["ptr"])


def _retired_keeps_vector(w: World) -> None:
    w.x(
        "UPDATE km.entities SET description_embedding = CAST(:v AS vector) WHERE entity_id = :e",
        e=w.fx.thing["gone"],
        v="[" + ",".join(["0.5"] * 1024) + "]",
    )


def _retired_keeps_identifiers(w: World) -> None:
    # not emptied but REPLACED: the content read lets the column move on a retired row, so only RET.3 can see it
    w.x(
        "UPDATE km.entities SET identifiers = jsonb_build_object('code', jsonb_build_array('W11-OTHER'))"
        " WHERE entity_id = :e",
        e=w.fx.thing["gone"],
    )


def _retired_page_published(w: World) -> None:
    add_revision(w.conn, w.fx, "P_gone", 2, [], [], [], publish=True)


def _retired_reachable_route(w: World) -> None:
    # the scan route without the standing predicate (DK 1.2): an active retired thing is listed again
    w.route_state["scan_lists_retired"] = True


def _mint_not_retired(w: World) -> None:
    # a document's mint (relate's own concepts.seed row) kept as if it were an admin's seed: the defect of A-1 (D-2549)
    w.x("UPDATE km.entities SET standing = NULL WHERE entity_id = :e", e=w.fx.thing["mint"])


def _seed_retired(w: World) -> None:
    # an admin's seed left with no evidence RETIRED: the shared closure keeps it (K-12 (b); retire._NOT_A_SEED)
    w.x("UPDATE km.entities SET standing = 'retired' WHERE entity_id = :e", e=w.fx.thing["seed"])


def _entity_deleted(w: World) -> None:
    # shared store: an unevidenced thing hard-deleted instead of retired (not reversible)
    w.x("DELETE FROM km.entity_aliases WHERE entity_id = :e", e=w.fx.thing["relonly"])
    w.x("DELETE FROM km.entities WHERE entity_id = :e", e=w.fx.thing["relonly"])


def _removal_audit_missing(w: World) -> None:
    w.x(
        "DELETE FROM km.audit_log WHERE action = 'document.remove' AND ref ->> 'doc_id' = :d",
        d=w.fx.doc["D2"],
    )


def _removal_audit_text(w: World) -> None:
    w.x(
        "UPDATE km.audit_log SET ref = ref || CAST(:t AS jsonb) WHERE action = 'document.remove' AND ref ->> 'doc_id' = :d",
        d=w.fx.doc["D1"],
        t=json.dumps({"title": "a synthetic title copied into the audit row"}),
    )


def _retire_audit_text(w: World) -> None:
    """After main 1392d6e19 (card L-17): the retirement row's `reason` is read against a closed list; text there FAILs."""
    w.x(
        "UPDATE km.audit_log SET ref = jsonb_set(ref, '{reason}', CAST(:t AS jsonb))"
        " WHERE action = 'entity.retire' AND ref ->> 'reason' IS NOT NULL",
        t=json.dumps("a synthetic sentence copied into the retirement row"),
    )


def _answer_deleted(w: World) -> None:
    w.x("UPDATE km.retrieval_traces SET answer_id = NULL WHERE trace_id = :t", t=w.fx.misc["trace"])
    w.x("DELETE FROM km.answers WHERE answer_id = :a", a=w.fx.misc["answer"])


def _answer_scrubbed(w: World) -> None:
    w.x("UPDATE km.answers SET citations = '[]' WHERE answer_id = :a", a=w.fx.misc["answer"])


def _conversation_source_deleted(w: World) -> None:
    w.x(
        "DELETE FROM km.conversation_sources WHERE conversation_id = :c AND cite_n = 1",
        c=w.fx.misc["conv"],
    )


def _old_revision_deleted(w: World) -> None:
    w.x("DELETE FROM km.page_revisions WHERE page_id = :p AND rev = 1", p=w.fx.page["P_keep"])


def _source_state_error(w: World) -> None:
    # the passage route answers 404 WITHOUT the ruled state (the "source removed" words gone from the reply)
    w.route_state["passage_state_missing"] = True


def _old_revision_state_wrong(w: World) -> None:
    # the revision list counts nothing gone on an old version that cited a removed row
    w.route_state["revisions_gone_zero"] = True


def _tension_deleted(w: World) -> None:
    w.x("DELETE FROM km.conflict_acts WHERE tension_id = :t", t=w.fx.misc["tn_machine"])
    w.x("DELETE FROM km.tensions WHERE tension_id = :t", t=w.fx.misc["tn_machine"])


def _tension_left_live(w: World) -> None:
    w.x(
        "UPDATE km.tensions SET needs_reeval = false WHERE tension_id = :t",
        t=w.fx.misc["tn_machine"],
    )


def _tension_retracted_acts_off(w: World) -> None:
    w.x(
        "UPDATE km.tensions SET retracted_at = now(), retracted_reason = 'pole_removed' WHERE tension_id = :t",
        t=w.fx.misc["tn_machine"],
    )


def _person_tension_retracted(w: World) -> None:
    w.x(
        "UPDATE km.tensions SET retracted_at = now(), retracted_reason = 'pole_removed' WHERE tension_id = :t",
        t=w.fx.misc["tn_person"],
    )


def _review_item_open(w: World) -> None:
    w.x(
        "UPDATE km.review_items SET status = 'open', decided_by = NULL WHERE item_id = :i",
        i=w.fx.misc["ri_chunk"],
    )


def _review_item_decided(w: World) -> None:
    w.x("UPDATE km.review_items SET status = 'decided' WHERE item_id = :i", i=w.fx.misc["ri_gone"])


def _usage_bodies_left(w: World) -> None:
    w.x(
        "UPDATE km.job_llm_usage SET bodies = CAST(:b AS jsonb) WHERE ctid = (SELECT min(ctid) FROM km.job_llm_usage WHERE doc_id = :d)",
        d=w.fx.doc["D1"],
        b=json.dumps({"prompt": "synthetic prompt"}),
    )


def _usage_row_deleted(w: World) -> None:
    w.x("DELETE FROM km.job_llm_usage WHERE doc_id = :d", d=w.fx.doc["D2"])


def _kept_document_deleted(w: World) -> None:
    # the document that pointed at a removed one was deleted instead of having its pointer set NULL
    w.x("DELETE FROM km.documents WHERE doc_id = :d", d=w.fx.doc["D5"])


def _kept_passage_deleted(w: World) -> None:
    w.x("DELETE FROM km.chunk_kw_tv WHERE chunk_id = :c", c=w.fx.chunk["c4b"])
    w.x("DELETE FROM km.chunks WHERE chunk_id = :c", c=w.fx.chunk["c4b"])


def _kept_fact_deleted(w: World) -> None:
    w.x("DELETE FROM km.claims WHERE claim_id = :f", f=w.fx.fact["o3"])
    w.x(
        "UPDATE km.entities e SET claim_count = (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id) WHERE e.entity_id = :e",
        e=w.fx.thing["other"],
    )


def _fact_count_stale(w: World) -> None:
    w.x(
        "UPDATE km.entities SET claim_count = claim_count + 5 WHERE entity_id = :e",
        e=w.fx.thing["keep"],
    )


def _cluster_miscounted(w: World) -> None:
    w.x("UPDATE km.clusters SET member_count = 2 WHERE cluster_id = :k", k=w.fx.cluster["K1"])


def _document_skipped(w: World) -> None:
    # one document of the request was not removed: its row and a passage with its vector are still stored
    w.x(
        "INSERT INTO km.documents (doc_id, sha256, filename, ext, source_type, authority_tier, status, language)"
        " VALUES (:d, :s, 'w11del-fixture-D2.txt', 'txt', 'other', 3, 'active', 'en')",
        d=w.fx.doc["D2"],
        s=w.fx.sha["D2"],
    )
    w.x(
        "INSERT INTO km.chunks (chunk_id, doc_id, seq, text, char_start, char_end, language, embedding)"
        " VALUES (:c, :d, 0, 'synthetic passage c2a', 0, 10, 'en', (SELECT embedding FROM km.chunks WHERE chunk_id = :k) )",
        c=w.fx.chunk["c2a"],
        d=w.fx.doc["D2"],
        k=w.fx.chunk["c3a"],
    )


def _held_version_ingested(w: World) -> None:
    w.x(
        "INSERT INTO km.chunks (chunk_id, doc_id, seq, text, char_start, char_end, language) VALUES (:c, :d, 0, 'synthetic held passage', 0, 10, 'en')",
        c=w.fx.u("chunk/held"),
        d=w.fx.misc["held_doc"],
    )


def _held_version_has_job(w: World) -> None:
    w.x(
        "INSERT INTO km.jobs (stage, doc_id, status) VALUES ('identify', :d, 'queued')",
        d=w.fx.misc["held_doc"],
    )


def _held_version_untold(w: World) -> None:
    w.x("DELETE FROM km.review_items WHERE item_id = :i", i=w.fx.misc["held_item"])


PROBE_DDL = (
    "CREATE TABLE km.w11del_probe (probe_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), a_uuid uuid,"
    " a_uuid_arr uuid[], a_text text, a_text_arr text[], a_jsonb jsonb, a_json json, a_varchar varchar(200))"
)


def _probe(column: str, cast: str, value: Callable[[Fx], Any]) -> Callable[[World], None]:
    """A leftover in a table NOBODY listed, in one column of one type: the generated read finds it by type."""

    def apply(w: World) -> None:
        w.conn.execute(text(PROBE_DDL))
        v = value(w.fx)
        w.x(
            f"INSERT INTO km.w11del_probe ({column}) VALUES (CAST(:v AS {cast}))",
            v=v if isinstance(v, str | list) else json.dumps(v),
        )

    return apply


def _other_derived_entry_deleted(w: World) -> Undo:
    sha = w.fx.sha["D3"]
    p = w.roots["derived"] / "canon" / f"{sha}.txt"
    st, old = p.stat(), p.read_bytes()
    p.unlink()

    def undo() -> None:
        p.write_bytes(old)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))

    return undo


def _fact_reaches_retired(w: World) -> None:
    w.x(
        "UPDATE km.claims SET entity_id = :e WHERE claim_id = :f",
        e=w.fx.thing["gone"],
        f=w.fx.fact["o1"],
    )
    w.x(
        "UPDATE km.entities e SET claim_count = (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id)"
    )


def _kept_region_deleted(w: World) -> None:
    w.x("DELETE FROM km.doc_regions WHERE doc_id = :d", d=w.fx.doc["D3"])


def _kept_relation_deleted(w: World) -> None:
    w.x("DELETE FROM km.relations WHERE relation_id = :r", r=w.fx.rel["R2"])


def _kept_review_item_deleted(w: World) -> None:
    w.x("DELETE FROM km.review_items WHERE item_id = :i", i=w.fx.misc["ri_other"])


def _closed_review_item_deleted(w: World) -> None:
    # the shared store machine-CLOSES an item that names a removed row; deleting it loses the record
    w.x("DELETE FROM km.review_items WHERE item_id = :i", i=w.fx.misc["ri_gone"])


def _kept_page_deleted(w: World) -> None:
    w.x("DELETE FROM km.page_revisions WHERE page_id = :p", p=w.fx.page["P_other"])
    w.x("DELETE FROM km.pages WHERE page_id = :p", p=w.fx.page["P_other"])


def _withdrawn_page_deleted(w: World) -> None:
    # the shared store takes a page OFF and keeps its history; deleting the page loses the old versions
    w.x("DELETE FROM km.page_revisions WHERE page_id = :p", p=w.fx.page["P_floor"])
    w.x("DELETE FROM km.pages WHERE page_id = :p", p=w.fx.page["P_floor"])


def _held_row_deleted(w: World) -> None:
    w.x("DELETE FROM km.documents WHERE doc_id = :d", d=w.fx.misc["held_doc"])


def _registry_pending(w: World) -> None:
    w.pending.add("chunks")


def _registry_unlisted(w: World) -> None:
    w.registry.pop("claim_sightings", None)


def _registry_wrong_class(w: World) -> None:
    w.registry["chunks"] = "kept_record"


def _old_ids_reused(w: World) -> None:
    # the re-submitted file came back with a passage under an OLD passage id
    w.x(
        "INSERT INTO km.chunks (chunk_id, doc_id, seq, text, char_start, char_end, language) VALUES (:o, :d, 1, 'synthetic passage again', 0, 10, 'en')",
        o=w.fx.chunk["c2a"],
        d=w.fx.misc["new_doc/D2"],
    )


def _old_doc_id_reused(w: World) -> None:
    new = w.fx.misc["new_doc/D1c"]
    w.x(
        "INSERT INTO km.documents (doc_id, sha256, filename, ext, source_type, authority_tier, status, language) SELECT :o, sha256 || '-x', filename, ext, source_type, authority_tier, status, language FROM km.documents WHERE doc_id = :n",
        o=w.fx.doc["D1c"],
        n=new,
    )


def _personal_tension_kept(w: World) -> None:
    w.x(
        "INSERT INTO km.tensions (ttype, entity_ids, pole_claims, dedupe_key, engine_rationale) VALUES ('hard', CAST(:e AS uuid[]), CAST(:p AS text[]), :k, 'synthetic rationale')",
        e=[w.fx.thing["keep"]],
        p=[w.fx.fact["k1"], w.fx.fact["k3"]],
        k=w.fx.h("planted-tension"),
    )


def _personal_entity_kept(w: World) -> None:
    w.x(
        "INSERT INTO km.entities (entity_id, canonical_name, entity_class, entity_type, status) VALUES (:e, 'w11del-plant', 'instance', 'synthetic', 'provisional')",
        e=w.fx.thing["relonly"],
    )


def _personal_usage_kept(w: World) -> None:
    job = w.conn.execute(text("SELECT min(job_id) FROM km.jobs")).scalar_one()
    w.x(
        "INSERT INTO km.job_llm_usage (job_id, attempt, doc_id, stage) VALUES (:j, 7, :d, 'extract')",
        j=job,
        d=w.fx.doc["D1"],
    )


def _personal_review_kept(w: World) -> None:
    w.x(
        "INSERT INTO km.review_items (kind, ref, status) VALUES ('supersession', CAST(:r AS jsonb), 'decided')",
        r=json.dumps({"chunk_id": w.fx.chunk["c1a"]}),
    )


ARMS: tuple[Arm, ...] = (
    # ---- the four arms the brief names
    Arm(
        "leftover-row",
        "a row naming a removed passage left in a table with no foreign key",
        ("TBL.entity_merge_unfiled",),
        apply=_leftover_row,
        headline=True,
    ),
    Arm(
        "deleted-audit-row",
        "one audit row of before the act deleted",
        ("AUD.1",),
        apply=_deleted_audit_row,
        headline=True,
    ),
    Arm(
        "touched-original",
        "one byte of a source original changed",
        ("FILE.1",),
        apply=_touched_original,
        headline=True,
    ),
    Arm(
        "page-still-cites",
        "a page still published on the revision that cites removed facts",
        ("PAGE.1", "PAGE.2", "TBL.page_revisions.current"),
        apply=_page_still_cites,
        headline=True,
    ),
    # ---- every other check gets an arm of its own
    Arm(
        "leftover-in-json",
        "a removed fact id left inside a json value of an unrelated row",
        ("TBL.jobs",),
        apply=_leftover_jsonb,
    ),
    Arm(
        "edited-audit-row",
        "one audit row of before the act rewritten",
        ("AUD.1", "TBL.audit_log"),
        apply=_edited_audit_row,
    ),
    Arm(
        "original-time-moved",
        "a source original's modification time moved, bytes equal",
        ("FILE.1",),
        apply=_touched_original_time,
    ),
    Arm("original-deleted", "a source original deleted", ("FILE.1",), apply=_deleted_original),
    Arm(
        "dead-relation-marker",
        "a new page revision that still shows a dropped relation",
        ("PAGE.1", "TBL.page_revisions.current"),
        apply=_page_new_rev_dead_relation,
    ),
    Arm(
        "dead-marker-nbsp",
        "a dead marker wrapped in non-breaking and zero-width whitespace",
        ("PAGE.1", "TBL.page_revisions.current"),
        apply=_page_dead_marker_nbsp,
    ),
    Arm(
        "floor-page-published",
        "a page below the three-fact floor republished",
        ("PAGE.3",),
        apply=_floor_page_published,
    ),
    Arm(
        "withdrawn-page-in-search",
        "a withdrawn page kept its vector",
        ("PAGE.4",),
        apply=_withdrawn_page_keeps_vector,
    ),
    Arm(
        "intake-copy-left",
        "the system's intake copy of a removed document left on disk",
        ("FILE.2",),
        apply=_raw_copy_left,
    ),
    Arm(
        "derived-entry-left",
        "a derived entry of a removed document left on disk",
        ("FILE.3",),
        apply=_derived_entry_left,
    ),
    Arm(
        "other-intake-copy-deleted",
        "the intake copy of a KEPT document deleted",
        ("FILE.4",),
        apply=_other_raw_copy_deleted,
    ),
    Arm(
        "not-retired",
        "a thing with no fact and no relation left unretired",
        ("RET.1",),
        ("RET.6",),  # an active thing left standing is listed by the scan route too
        apply=_not_retired,
    ),
    Arm(
        "false-retire",
        "a thing a kept row points at retired",
        ("RET.2", "REMC.entities"),
        apply=_false_retire,
    ),
    Arm(
        "retired-keeps-vector",
        "a retired thing kept its vector",
        ("RET.3",),
        ("REMC.entities",),
        apply=_retired_keeps_vector,
    ),
    Arm(
        "retired-keeps-identifiers",
        "a retired thing carries a code, another one than it had",
        ("RET.3",),
        apply=_retired_keeps_identifiers,
    ),
    Arm(
        "retired-page-published",
        "a retired thing's page published again",
        ("RET.4",),
        ("PAGE.3",),
        apply=_retired_page_published,
    ),
    Arm(
        "retired-reachable",
        "the scan route still lists a retired thing (no standing predicate)",
        ("RET.6",),
        apply=_retired_reachable_route,
    ),
    Arm(
        "mint-not-retired",
        "a document's mint with relate's own seed row left unretired as if an admin had seeded it",
        ("RET.1",),
        ("RET.6",),
        apply=_mint_not_retired,
    ),
    Arm(
        "seed-retired",
        "an admin's seed left with no evidence retired (the shared closure keeps it)",
        ("RET.2",),
        ("REMC.entities",),
        apply=_seed_retired,
    ),
    Arm(
        "thing-hard-deleted",
        "an unevidenced thing deleted on the shared store",
        ("REM.entities", "RET.1"),
        ("RET.8",),
        apply=_entity_deleted,
    ),
    Arm(
        "removal-audit-missing",
        "no removal audit row for one removed document",
        ("AUD.2", "AUD.4", "AUD.5"),
        apply=_removal_audit_missing,
    ),
    Arm(
        "removal-audit-text",
        "text copied into a removal audit row",
        ("AUD.3",),
        apply=_removal_audit_text,
    ),
    Arm(
        "retire-audit-text",
        "text in the reason of the retirement row the removal's rule wrote",
        ("AUD.3",),
        apply=_retire_audit_text,
    ),
    Arm(
        "past-answer-deleted",
        "a past answer that quoted the document deleted",
        ("TBL.answers", "REM.answers"),
        ("TBL.retrieval_traces", "REMC.retrieval_traces"),
        apply=_answer_deleted,
    ),
    Arm(
        "past-answer-scrubbed",
        "a past answer's citations emptied",
        ("TBL.answers", "REMC.answers"),
        apply=_answer_scrubbed,
    ),
    Arm(
        "conversation-source-deleted",
        "a conversation source that named a removed passage deleted",
        ("TBL.conversation_sources", "REM.conversation_sources"),
        apply=_conversation_source_deleted,
    ),
    Arm(
        "old-revision-deleted",
        "an old page revision deleted",
        ("TBL.page_revisions", "REM.page_revisions"),
        apply=_old_revision_deleted,
    ),
    Arm(
        "source-state-error",
        "a removed passage reads as a load error, not 'source removed'",
        ("SRC.1",),
        ("SRC.3",),
        apply=_source_state_error,
    ),
    Arm(
        "old-revision-state-wrong",
        "an old page version not shown as 'source removed'",
        ("SRC.2",),
        apply=_old_revision_state_wrong,
    ),
    Arm(
        "tension-deleted",
        "a tension row deleted on the shared store",
        ("REM.tensions", "TBL.conflict_acts"),
        ("TEN.1",),
        apply=_tension_deleted,
    ),
    Arm(
        "tension-left-live",
        "a tension with a removed pole neither retracted nor flagged",
        ("TEN.1",),
        apply=_tension_left_live,
    ),
    Arm(
        "person-tension-retracted",
        "a tension a person touched retracted by machine",
        ("TEN.2", "REMC.tensions"),
        apply=_person_tension_retracted,
    ),
    Arm(
        "review-item-open",
        "an open review item still names a removed passage",
        ("REV.1", "REV.2"),
        apply=_review_item_open,
    ),
    Arm(
        "review-item-decided",
        "such an item closed with the human status",
        ("REV.2",),
        apply=_review_item_decided,
    ),
    Arm(
        "usage-bodies-left",
        "stored model-call bodies of a removed document kept",
        ("TBL.job_llm_usage.scrub",),
        apply=_usage_bodies_left,
    ),
    Arm(
        "usage-row-deleted",
        "a usage ledger row deleted with the document",
        ("TBL.job_llm_usage", "REM.job_llm_usage"),
        apply=_usage_row_deleted,
    ),
    Arm(
        "kept-document-deleted",
        "a kept document that pointed at a removed one deleted",
        ("REM.documents",),
        apply=_kept_document_deleted,
    ),
    Arm(
        "kept-passage-deleted",
        "a passage of a kept document deleted",
        ("REM.chunks",),
        ("REM.entity_mentions",),
        apply=_kept_passage_deleted,
    ),
    Arm(
        "kept-fact-deleted",
        "a fact of a kept document deleted",
        ("REM.claims",),
        ("PAGE.1", "REMC.entities"),
        apply=_kept_fact_deleted,
    ),
    Arm(
        "document-skipped",
        "one document of the request not removed (its row, a passage and its vector stay)",
        ("TBL.documents", "TBL.chunks", "VEC.1"),
        ("TBL.chunk_kw_tv", "SRC.1"),  # its passage is still served by the passage route
        apply=_document_skipped,
    ),
    Arm(
        "other-derived-entry-deleted",
        "a derived entry of a KEPT document deleted",
        ("FILE.5",),
        apply=_other_derived_entry_deleted,
    ),
    Arm(
        "fact-reaches-retired",
        "a fact still reaches a retired thing",
        ("RET.5", "REMC.claims"),
        ("REMC.entities",),
        apply=_fact_reaches_retired,
    ),
    Arm(
        "kept-region-deleted",
        "a region row of a kept document deleted",
        ("REM.doc_regions",),
        apply=_kept_region_deleted,
    ),
    Arm(
        "kept-relation-deleted",
        "a relation of a kept document deleted",
        ("REM.relations",),
        ("PAGE.1",),
        apply=_kept_relation_deleted,
    ),
    Arm(
        "kept-review-item-deleted",
        "an unrelated open review item deleted",
        ("REM.review_items",),
        apply=_kept_review_item_deleted,
    ),
    Arm(
        "closed-review-item-deleted",
        "a review item naming a removed row deleted instead of machine-closed",
        ("REM.review_items",),
        ("REV.2",),
        apply=_closed_review_item_deleted,
    ),
    Arm(
        "kept-page-deleted",
        "an untouched page deleted with its history",
        ("REM.pages", "REM.page_revisions"),
        apply=_kept_page_deleted,
    ),
    Arm(
        "withdrawn-page-deleted",
        "a page that should come off deleted with its old versions",
        ("REM.pages", "REM.page_revisions", "TBL.page_revisions"),
        apply=_withdrawn_page_deleted,
    ),
    # ---- the generated read, one arm a column type, in a table nobody listed (default-deny)
    Arm(
        "probe-uuid",
        "a removed passage id in a uuid column of an unlisted table",
        ("TBL.w11del_probe",),
        ("REG.2",),
        apply=_probe("a_uuid", "uuid", lambda fx: fx.chunk["c1a"]),
    ),
    Arm(
        "probe-uuid-array",
        "a removed relation id in a uuid[] column of an unlisted table",
        ("TBL.w11del_probe",),
        ("REG.2",),
        apply=_probe("a_uuid_arr", "uuid[]", lambda fx: [fx.rel["R1"]]),
    ),
    Arm(
        "probe-text",
        "a removed fact id inside a longer text value of an unlisted table",
        ("TBL.w11del_probe",),
        ("REG.2",),
        apply=_probe("a_text", "text", lambda fx: "synthetic text " + fx.fact["g1"] + " more"),
    ),
    Arm(
        "probe-text-array",
        "a removed fact id in a text[] column of an unlisted table",
        ("TBL.w11del_probe",),
        ("REG.2",),
        apply=_probe("a_text_arr", "text[]", lambda fx: [fx.fact["k1"]]),
    ),
    Arm(
        "probe-jsonb",
        "a removed document id nested in a jsonb value of an unlisted table",
        ("TBL.w11del_probe",),
        ("REG.2",),
        apply=_probe("a_jsonb", "jsonb", lambda fx: {"a": {"b": [fx.doc["D2"]]}}),
    ),
    Arm(
        "probe-json",
        "a removed passage id in a json value of an unlisted table",
        ("TBL.w11del_probe",),
        ("REG.2",),
        apply=_probe("a_json", "json", lambda fx: {"chunk": fx.chunk["c1b"]}),
    ),
    Arm(
        "probe-varchar",
        "a removed passage id in a varchar column of an unlisted table",
        ("TBL.w11del_probe",),
        ("REG.2",),
        apply=_probe("a_varchar", "varchar(200)", lambda fx: fx.chunk["c1c"]),
    ),
    Arm(
        "fact-count-stale",
        "a thing's stored fact count left stale",
        ("CL.2",),
        apply=_fact_count_stale,
    ),
    Arm(
        "cluster-miscounted",
        "a touched cluster left with its old member count",
        ("CL.1",),
        apply=_cluster_miscounted,
    ),
    Arm(
        "registry-pending",
        "the product registry lists a table as PENDING",
        ("REG.2",),
        apply=_registry_pending,
    ),
    Arm(
        "registry-unlisted",
        "a table is missing from the product registry",
        ("REG.2",),
        apply=_registry_unlisted,
    ),
    Arm(
        "registry-wrong-class",
        "the product registry keeps a table the ruling removes",
        ("REG.3",),
        apply=_registry_wrong_class,
    ),
    Arm(
        "old-passage-id-reused",
        "a re-submitted file came back under an old passage id",
        ("NEWID.3", "TBL.chunks"),
        ("TBL.chunk_kw_tv", "SRC.1"),  # the old passage id is served again
        phase="resubmitted",
        apply=_old_ids_reused,
    ),
    Arm(
        "old-document-id-reused",
        "a document row under an old document id after re-submission",
        ("NEWID.3", "TBL.documents"),
        ("SRC.1",),  # the old document id stands again: its passages read "updated", not "removed"
        phase="resubmitted",
        apply=_old_doc_id_reused,
    ),
    # ---- a held newer version (R-147-74)
    Arm(
        "held-version-ingested",
        "a held version has a passage",
        ("HOLD.1",),
        phase="hold",
        apply=_held_version_ingested,
    ),
    Arm(
        "held-version-has-job",
        "a held version has an identify job",
        ("HOLD.1",),
        phase="hold",
        apply=_held_version_has_job,
    ),
    Arm(
        "held-row-deleted",
        "a held version whose documents row is gone",
        ("HOLD.2", "REM.documents"),
        apply=_held_row_deleted,
        phase="hold",
    ),
    Arm(
        "held-version-untold",
        "a held version with no open item telling the admin",
        ("HOLD.3", "REM.review_items"),
        phase="hold",
        apply=_held_version_untold,
    ),
    # ---- the personal policy (R-147-79, R-147-80, R-141b-5, R-141b-17)
    Arm(
        "personal-tension-kept",
        "a tension with a deleted pole kept in a personal store",
        ("TBL.tensions",),
        policy="personal",
        apply=_personal_tension_kept,
    ),
    Arm(
        "personal-thing-kept",
        "an unevidenced thing kept in a personal store",
        ("RET.1", "TBL.entities"),
        policy="personal",
        apply=_personal_entity_kept,
    ),
    Arm(
        "personal-usage-kept",
        "a usage row of a deleted personal document kept",
        ("TBL.job_llm_usage",),
        policy="personal",
        apply=_personal_usage_kept,
    ),
    Arm(
        "personal-review-kept",
        "a review item naming a deleted passage kept in a personal store",
        ("TBL.review_items",),
        policy="personal",
        apply=_personal_review_kept,
    ),
    Arm(
        "personal-leftover-row",
        "a row naming a deleted passage left in a personal store",
        ("TBL.entity_merge_unfiled",),
        policy="personal",
        apply=_leftover_row,
    ),
    Arm(
        "personal-page-still-cites",
        "a personal page still cites a deleted fact",
        ("PAGE.1", "PAGE.2", "TBL.page_revisions.current"),
        policy="personal",
        apply=_page_still_cites,
    ),
    Arm(
        "personal-original-touched",
        "a personal source original changed",
        ("FILE.1",),
        policy="personal",
        apply=_touched_original,
    ),
    Arm(
        "personal-audit-deleted",
        "a personal store audit row deleted",
        ("AUD.1",),
        policy="personal",
        apply=_deleted_audit_row,
    ),
)

ARMS += (
    # ---- what must STAY is read for its CONTENT (the review's thirteen, P1 .. P8b, and four more of the kind)
    Arm(
        "untouched-page-withdrawn",
        "an untouched page taken out of publication",
        ("REMC.pages",),
        apply=_untouched_page_withdrawn,
    ),
    Arm(
        "kept-passage-vector-blanked",
        "a kept passage's vector set NULL",
        ("REMC.chunks",),
        apply=_kept_passage_vector_blanked,
    ),
    Arm(
        "kept-passage-text-changed",
        "a kept passage's text changed",
        ("REMC.chunks",),
        apply=_kept_passage_text_changed,
    ),
    Arm(
        "kept-document-bodies-scrubbed",
        "a KEPT document's stored model-call bodies set NULL",
        ("REMC.job_llm_usage",),
        apply=_kept_document_bodies_scrubbed,
    ),
    Arm(
        "unrelated-tension-retracted",
        "an unrelated tension retracted by machine",
        ("REMC.tensions",),
        apply=_unrelated_tension_retracted,
    ),
    Arm(
        "unrelated-review-item-closed",
        "an unrelated open review item machine-closed",
        ("REMC.review_items",),
        apply=_unrelated_review_item_closed,
    ),
    Arm(
        "child-page-item-closed",
        "the open page-diff item of a page of a thing that only points at a judged one machine-closed",
        ("REMC.review_items",),
        apply=_child_page_item_closed,
    ),
    Arm(
        "kept-document-row-changed",
        "a kept documents row changed in two columns",
        ("REMC.documents",),
        apply=_kept_document_row_changed,
    ),
    Arm(
        "kept-fact-changed",
        "a kept fact's value and quote changed",
        ("REMC.claims",),
        apply=_kept_fact_changed,
    ),
    Arm(
        "kept-thing-identifiers-cleared",
        "a kept thing that lost a fact has its identifiers cleared, as a retirement does",
        ("REMC.entities",),
        apply=_kept_judged_thing_identifiers_cleared,
    ),
    Arm(
        "kept-thing-renamed",
        "a kept thing renamed and its vector set NULL",
        ("REMC.entities",),
        apply=_kept_thing_renamed,
    ),
    Arm(
        "kept-thing-aliases-deleted",
        "every alias row of a kept thing deleted",
        ("REM.entity_aliases",),
        apply=_kept_thing_aliases_deleted,
    ),
    Arm(
        "kept-conversation-changed",
        "a kept conversation changed",
        ("REMC.conversations",),
        apply=_kept_conversation_changed,
    ),
    Arm(
        "person-tension-retracted-other-word",
        "a person's tension retracted under another reason word",
        ("TEN.2", "REMC.tensions"),
        apply=_person_tension_retracted_other_word,
    ),
    Arm(
        "person-tension-reset",
        "a person's tension reset to open, its decider cleared",
        ("TEN.2", "REMC.tensions"),
        apply=_person_tension_reset,
    ),
    Arm(
        "kept-thing-vector-blanked",
        "a kept thing's vector set NULL, its name unchanged",
        ("REMC.entities",),
        apply=_kept_thing_vector_blanked,
    ),
    Arm(
        "kept-pointer-wiped",
        "a kept fact's pointer to a KEPT fact set NULL",
        ("REMC.claims",),
        apply=_kept_pointer_wiped,
    ),
    Arm(
        "kept-cluster-changed",
        "a touched cluster changed in a column its recompute does not write",
        ("REMC.clusters",),
        apply=_kept_cluster_changed,
    ),
    Arm(
        "kept-mention-unbound",
        "a kept passage's mention unbound from its thing",
        ("REMC.entity_mentions",),
        apply=_kept_mention_unbound,
    ),
    Arm(
        "page-lists-dropped-relation",
        "a rebuilt revision that still lists a dropped relation among its contributing relations",
        ("PAGE.1", "TBL.page_revisions.current"),
        apply=_page_lists_dropped_relation,
    ),
    Arm(
        "kept-judged-thing-vector-blanked",
        "a thing that lost a fact and keeps evidence lost its vector",
        ("REMC.entities",),
        apply=_kept_judged_thing_vector_blanked,
    ),
    Arm(
        "person-decision-overwritten",
        "a tension a person decided, no pole removed, retracted by machine",
        ("REMC.tensions",),
        apply=_person_decision_overwritten,
    ),
    # ---- the per-record captures (MAJOR-2) and an added source file (m-7)
    Arm(
        "capture-left",
        "a runaway capture whose record names a removed document left on disk",
        ("FILE.7",),
        apply=_capture_left,
    ),
    Arm(
        "other-capture-deleted",
        "the runaway capture of a KEPT document deleted",
        ("FILE.8",),
        apply=_other_capture_deleted,
    ),
    Arm(
        "other-capture-changed",
        "the runaway capture of a KEPT document rewritten",
        ("FILE.8",),
        apply=_other_capture_changed,
    ),
    Arm(
        "file-added-under-source",
        "a file added under a source root",
        ("FILE.9",),
        apply=_file_added_under_source,
    ),
    # ---- the audit row's closed vocabulary (m-1: P9 x4, P10) and its counts
    Arm(
        "audit-one-word-title",
        "an invented one-word title in a removal audit row",
        ("AUD.3",),
        apply=_audit_add("title", "Veltranewick"),
    ),
    Arm(
        "audit-file-name",
        "an invented file name in a removal audit row",
        ("AUD.3",),
        apply=_audit_add("filename", "veltrane-annual-note.md"),
    ),
    Arm(
        "audit-cjk-title",
        "a nine-character CJK title in a removal audit row",
        ("AUD.3",),
        apply=_audit_add("title", "\u5408\u6210\u7684\u6587\u4ef6\u6807\u9898\u4e5d\u5b57"),
    ),
    Arm(
        "audit-path",
        "a path outside the two trees in a removal audit row",
        ("AUD.3",),
        apply=_audit_add("path", "/srv/corpus/inbox/veltrane.md"),
    ),
    Arm(
        "audit-other-row-text",
        "a name and a sentence in ANOTHER audit row the act wrote",
        ("AUD.3",),
        apply=_audit_add(
            "note", "a synthetic sentence copied into the row", "document.remove.files"
        ),
    ),
    Arm(
        "audit-unknown-word",
        "a word outside the closed vocabulary under a known key",
        ("AUD.3",),
        apply=_audit_add("files", "later"),
    ),
    Arm(
        "audit-counts-wrong",
        "a removal audit row whose passage count is not the snapshot's",
        ("AUD.5",),
        apply=_audit_counts_wrong,
    ),
    Arm("audit-no-actor", "a removal audit row with no actor", ("AUD.5",), apply=_audit_no_actor),
    # ---- the conflict acts off: flagged, never retracted (m-2); the filing for a person (m-15)
    Arm(
        "machine-tension-retracted-acts-off",
        "a machine tension retracted while the conflict acts are off",
        ("TEN.1",),
        apply=_tension_retracted_acts_off,
    ),
    Arm(
        "orphan-item-not-filed",
        "a NULLed human pointer with no item filed for a person",
        ("REV.3",),
        apply=_orphan_item_not_filed,
    ),
    Arm(
        "orphan-item-machine-closed",
        "the item filed for a person machine-closed while its fact stands",
        ("REV.3",),
        apply=_orphan_item_machine_closed,
    ),
    # ---- retirement's record (section 7: RET.7, RET.8) and the records of 0081 .. 0088
    Arm(
        "retired-keeps-alias",
        "an alias row of a retired thing left",
        ("RET.7",),
        apply=_retired_keeps_alias,
    ),
    Arm(
        "retire-ledger-row-missing",
        "a retired thing with no ledger row of its retirement",
        ("RET.8",),
        apply=_retire_ledger_row_missing,
    ),
    Arm(
        "ledger-vector-left",
        "a before-image vector left on a retired thing's ledger row",
        ("TBL.admission_ledger.scrub",),
        apply=_ledger_vector_left,
    ),
    Arm(
        "decide-state-left",
        "what the model was shown left on a removed document's record",
        ("TBL.decide_records.scrub",),
        apply=_decide_state_left,
    ),
    Arm(
        "decide-record-deleted",
        "a removed document's decision record deleted",
        ("TBL.decide_records", "REM.decide_records"),
        apply=_decide_record_deleted,
    ),
    Arm(
        "replay-row-left",
        "a replay-log row naming a removed document left",
        ("TBL.graph_replay_log",),
        apply=_replay_row_left,
    ),
    Arm(
        "candidate-left",
        "a link candidate resting only on a removed passage left",
        ("TBL.link_candidates",),
        apply=_candidate_left,
    ),
    Arm(
        "property-link-left",
        "a property link resting only on a removed passage left",
        ("TBL.property_links",),
        apply=_property_link_left,
    ),
    Arm(
        "decision-record-deleted",
        "a link decision record deleted with its evidence",
        ("TBL.link_decisions",),
        apply=_decision_record_deleted,
    ),
    Arm(
        "conflict-act-deleted",
        "a conflict act record deleted",
        ("TBL.conflict_acts",),
        apply=_conflict_act_deleted,
    ),
    Arm(
        "distinct-record-deleted",
        "a person's DIFFERENT record deleted",
        ("TBL.entity_distinct",),
        apply=_distinct_record_deleted,
    ),
    # ---- the EITHER and NONE branches (m-3, m-5)
    Arm(
        "either-partly-removed",
        "one of two unpinned records removed, the other kept",
        ("TBL.semantic_verdicts",),
        apply=_either_partly_removed,
    ),
    Arm(
        "either-new-row",
        "a NEW row naming a removed fact in an unpinned table",
        ("TBL.semantic_verdicts",),
        apply=_either_new_row,
    ),
    Arm(
        "none-table-names-removed",
        "a removed id in a table classed not document-derived",
        ("TBL.attributes",),
        apply=_none_table_names_removed,
    ),
    # ---- after the re-submission (MAJOR-4 c; m-8)
    Arm(
        "resubmit-bound-to-retired",
        "a re-submitted fact bound to a retired thing",
        ("RET.5",),
        phase="resubmitted",
        apply=_resubmit_bound_to_retired,
    ),
    Arm(
        "resubmit-unretired",
        "a retired thing un-retired by the re-submission",
        ("RET.1",),
        phase="resubmitted",
        apply=_resubmit_unretired,
    ),
    # ---- a held version, a directed replace, keep-beside (MAJOR-5)
    Arm(
        "older-version-deleted-while-held",
        "the older version's facts deleted while the newer is held",
        ("REM.claims",),
        phase="hold",
        apply=_older_version_deleted_while_held,
    ),
    Arm(
        "older-version-changed-while-held",
        "the older version's row changed while the newer is held",
        ("REMC.documents",),
        phase="hold",
        apply=_older_version_changed_while_held,
    ),
    Arm(
        "directed-replace-left-the-old",
        "a directed replace that left the older version's row",
        ("TBL.documents",),
        phase="direct",
        apply=_directed_replace_left_the_old,
    ),
    Arm(
        "directed-release-by-machine",
        "a held version released by machine",
        ("NEWV.1",),
        phase="direct",
        apply=_release_by_machine,
    ),
    Arm(
        "directed-version-contributes-nothing",
        "a released version that contributes no passage",
        ("NEWV.3",),
        ("REMC.entities",),
        phase="direct",
        apply=_released_version_contributes_nothing,
    ),
    Arm(
        "directed-version-still-held",
        "a released version whose row never left the hold",
        ("NEWV.2",),
        phase="direct",
        apply=_released_version_still_held,
    ),
    Arm(
        "keep-beside-removed-the-old",
        "keep-beside that removed the older version",
        ("REM.documents", "REM.chunks", "REM.claims", "NEWV.4", "NEWV.5"),
        ("REM.job_llm_usage", "REM.entity_mentions", "REMC.documents"),
        phase="beside",
        apply=_keep_beside_removed_the_old,
    ),
    Arm(
        "version-link-missing",
        "a version kept beside the older one that does not name it",
        ("NEWV.4",),
        phase="beside",
        apply=_version_link_missing,
    ),
)
