"""The SENSITIVITY PROOF of the OI-1148 card, both directions (R-147-13; EVAL.03, EVAL.05, EVAL.06; SENS.02
DETERMINISTIC: C3 both ways and byte-identical scoring).

THE KNOWN-GOOD IS THE PRODUCT'S: the card's synthetic store (w11del.fixture) is seeded COMMITTED on a lane database
and removed by ``km.removal.core.remove_documents`` (w11del.realcore: the registry's whole plan, the card's stand-in
only on the rows whose K3 rule is not merged). On that end state:
  known-good   the store reads PASS at commit, after the page stage's stand-in, and after a re-submission;
  known-bad    every arm of w11del.plants planted on it (a savepoint, rolled back) reads FAIL, on the checks it names
               and on no other;
  no reading   a run that cannot be read prints NO READING, never PASS;
  irrelevant   other ids, other row order, unrelated later activity and whitespace codepoints read the same;
  rerun        two runs print one byte-identical report.
The worlds no merged code makes yet (the personal policy on a single-store schema, leg B's defect and sweep, a held
version and its two releases, a document with no passage) run in ONE transaction that is rolled back, with the
product's RULES called on that connection where a removal is part of them.
The printed files hold counts and check ids only. The committed store is removed again and the lane database is
proven back at its baseline; the proof refuses any database that is not a lane database or holds a document.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from w11del import FAIL, realcore
from w11del.checks import GROUPS, Ctx, run_checks
from w11del.expect import (
    Contract,
    Expectations,
    Leg,
    ProductRegistry,
    TableExpectation,
    load_contract,
    load_expectations,
    load_legs,
    load_product_registry,
)
from w11del.fixture import (
    REMOVED,
    RETIRE,
    Fx,
    add_revision,
    capture_path,
    reference_defect,
    reference_file_removal,
    reference_rebuild,
    reference_release,
    reference_removal_personal,
    reference_resubmit,
    restore_resubmit_files,
    seed,
    seed_files,
)
from w11del.model import (
    VERDICT_FAIL,
    VERDICT_NO_READING,
    VERDICT_PASS,
    VERDICT_REHEARSAL,
    Result,
    Verdict,
    decide,
    render,
)
from w11del.onstore import OnStoreRow, plant_and_check
from w11del.plants import ARMS, PROBE_DDL, Arm, World
from w11del.snapshot import take_full_snapshot

#: plant-check may run on a lane or a clone database (it rolls everything back); the proof on a lane one only
ALLOWED_DB = re.compile(r"^km_(test|clone)_[a-z0-9_]+$")
#: the levers of the proof's store, as its km.toml would hold them
PROOF_TOML: Mapping[str, Any] = {"synth": {"provisional_page_min_claims": 3}}
ARM_LEG = {
    "drained": ("PROOF-SHARED", "drained"),
    "resubmitted": ("PROOF-SHARED", "resubmitted"),
    "hold": ("PROOF-HOLD", "commit"),
    "direct": ("PROOF-DIRECT", "drained"),
    "beside": ("PROOF-BESIDE", "drained"),
}


@dataclass
class Run:
    name: str
    leg: str
    phase: str
    results: list[Result]
    verdict: Verdict
    report: str
    #: who made the end state this run read (a known-good only): see MADE_BY
    made_by: str = ""


#: who made a known-good's END STATE. Only the first reads a state NO line of this card wrote.
MADE_BY = {
    (
        "PROOF-SHARED",
        "commit",
    ): "core",  # km.removal.core:remove_documents, its rules, audit rows and file step
    ("PROOF-SHARED", "drained"): "core+card-page-stage",
    ("PROOF-SHARED", "resubmitted"): "core+card-page-stage+card-resubmission",
    ("PROOF-DIRECT", "drained"): "product-rules-inline+card-release",
    ("PROOF-BARE", "drained"): "product-rules-inline",
    ("PROOF-BARE", "resubmitted"): "product-rules-inline+card-resubmission",
    ("PROOF-PERSONAL", "drained"): "card",
    ("PROOF-LEGB", "drained"): "card",
    ("PROOF-HOLD", "commit"): "card-seed-only",
    ("PROOF-BESIDE", "drained"): "card",
}
#: reads whose good state is a stand-in of the card whatever rule ran: the route stand-in answers them
ROUTE_STANDIN = frozenset({"RET.6", "SRC.1", "SRC.2", "SRC.3"})


@dataclass
class ProofOutcome:
    ok: bool
    files: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


@dataclass
class Shared:
    """One committed REAL world: the store after the product's removal, its snapshot and the open check connection."""

    world: World
    snap: dict[str, Any]
    files: dict[str, Any]
    vectors: list[list[str]]
    commit: Run
    drained: Run


class Proof:
    def __init__(self, engine: Engine, tmp: Path) -> None:
        self.engine = engine
        self.tmp = tmp
        self.exp: Expectations = load_expectations()
        self.stub_contract: Contract = load_contract()
        # the proof reads every section: a section whose lane is not merged is read against the card's stand-in
        # value (named in COUNTS.out), so that the strict path (PRE.6 on) is the one proven
        raw = {k: dict(v) for k, v in self.stub_contract.raw.items()}
        self.standin_sections = sorted(k for k, v in raw.items() if v.get("status") != "fixed")
        for v in raw.values():
            v["status"] = "fixed"
        raw["source_state"]["claim_route"] = "/api/claims/{claim_id}"
        self.contract = Contract(raw)
        self.legs: dict[str, Leg] = load_legs()
        self.problems: list[str] = []
        self.good: list[Run] = []
        self.bad: list[tuple[Arm, Run, bool]] = []
        self.noread: list[tuple[str, Run]] = []
        self.rehearsal: list[tuple[str, Run]] = []
        self.c1: list[tuple[str, bool]] = []
        self.onstore: list[OnStoreRow] = []
        self.counts: dict[str, Mapping[str, int]] = {}
        self.audit: dict[str, int] = {}
        self.core_notes: list[str] = []
        self.standin_tables: tuple[str, ...] = ()
        self.real_pending: tuple[str, ...] = ()
        self.baseline_left: list[str] = []
        self.hold: Connection | None = None
        self.conn: Connection = engine.connect()

    # ------------------------------------------------------------------------------------------- plumbing
    def new_world(self, fx: Fx, roots: dict[str, Path], policy: str) -> World:
        world = World(self.conn, fx, roots)
        reg = load_product_registry(self.contract, policy)
        if not reg.present:
            self.problems.append(f"the product registry is not readable: {reg.detail}")
        _plan, stood = realcore.standin_plan()
        self.standin_tables = stood
        if policy == "shared":
            self.real_pending = tuple(sorted(reg.pending))
        world.registry.update(reg.classes)
        # a PENDING row the proof's plan covers by a stand-in is not pending IN THE PROOF (it is on main: C3.out)
        world.pending.update(set(reg.pending) - set(stood) if policy == "shared" else set())
        return world

    @staticmethod
    def fetch_for(world: World, snap: Mapping[str, Any]):
        """THE ROUTES' STAND-IN (the proof runs no API). Each answers from the check connection's own store, by the
        product's predicate or statement, so the known-good is the end state's own (main 1392d6e19):
          GET /entities?q=&limit=   status 'active' AND km.graph.contract.fragments:standing_predicate, name ILIKE,
                                    src/km/api/entities.py:search_entities's order and limit;
          GET /chunks/{id}/view     200 while the passage is there; else, with doc_id, 404 and source_state
                                    'updated' (the document stays) or 'removed' (src/km/api/ask.py);
          GET /pages/{id}/revisions every revision with sources_gone (src/km/api/pages.py:_REVISIONS_SQL);
          /api/claims/{id}          the card's stand-in route for SRC.3 (main ships none).
        ``world.route_state`` plants a broken route (a scan without the predicate, a 404 without the state, a list
        that counts nothing gone) or an API that does not answer (a status)."""
        from km.api.pages import _REVISIONS_SQL
        from km.graph.contract.fragments import standing_predicate

        rs, conn = world.route_state, world.conn
        del snap

        def fetch(url: str) -> tuple[int, Any]:
            parts = urlsplit(url)
            q = parse_qs(parts.query)
            path = parts.path
            if path == "/entities":
                status = int(rs.get("control_status", 200))
                if status != 200:
                    return (status, None)
                pred = "true" if rs.get("scan_lists_retired") else standing_predicate("e")
                name = q.get("q", [""])[0]
                pat = "%" + name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                rows = conn.execute(
                    text(
                        "SELECT CAST(e.entity_id AS text) FROM km.entities e WHERE e.status = 'active'"
                        f" AND {pred} AND e.canonical_name ILIKE :pat ESCAPE '\\'"
                        " ORDER BY e.claim_count DESC, e.canonical_name LIMIT :lim"
                    ),
                    {"pat": pat, "lim": int(q.get("limit", ["20"])[0])},
                ).scalars()
                return (200, [{"entity_id": str(e)} for e in rows])
            if path.startswith("/chunks/") and path.endswith("/view"):
                if "passage_status" in rs:
                    return (int(rs["passage_status"]), None)
                chunk = path.split("/")[2]
                if conn.execute(
                    text("SELECT 1 FROM km.chunks WHERE CAST(chunk_id AS text) = :c"), {"c": chunk}
                ).first():
                    return (200, {"chunk_id": chunk})
                doc = q.get("doc_id", [None])[0]
                if doc is None or rs.get("passage_state_missing"):
                    return (404, {"detail": "not found"})
                stays = conn.execute(
                    text("SELECT 1 FROM km.documents WHERE CAST(doc_id AS text) = :d"), {"d": doc}
                ).first()
                return (
                    404,
                    {"detail": "not found", "source_state": "updated" if stays else "removed"},
                )
            if path.startswith("/pages/") and path.endswith("/revisions"):
                if "revisions_status" in rs:
                    return (int(rs["revisions_status"]), None)
                page = path.split("/")[2]
                listed = [
                    {
                        "rev": int(r[0]),
                        "sources_gone": 0 if rs.get("revisions_gone_zero") else int(r[5]),
                    }
                    for r in conn.execute(text(_REVISIONS_SQL), {"pid": uuid.UUID(page)}).all()
                ]
                return (200, listed)
            if path.startswith("/api/claims/"):
                if "passage_status" in rs:
                    return (int(rs["passage_status"]), None)
                return (200, {} if rs.get("passage_state_missing") else {"source_state": "removed"})
            return (404, None)

        return fetch

    def check(
        self,
        name: str,
        leg: str,
        phase: str,
        snap: Mapping[str, Any],
        world: World,
        files_before: Mapping[str, Any] | None,
        vectors: Sequence[Sequence[str]] | None,
        *,
        registry_present: bool = True,
        contract: Contract | None = None,
        exp: Expectations | None = None,
        toml: Mapping[str, Any] | None = None,
        require_contract: bool = True,
        fetch: bool = True,
        leg_obj: Leg | None = None,
    ) -> Run:
        the_leg = leg_obj or self.legs[leg]
        ctx = Ctx(
            conn=self.conn,
            snap=snap,
            exp=exp or self.exp,
            contract=contract or self.contract,
            leg=the_leg,
            phase=phase,
            product=ProductRegistry(
                registry_present, dict(world.registry), frozenset(world.pending)
            ),
            files_before=files_before,
            vectors=vectors,
            fetch=self.fetch_for(world, snap) if fetch else None,
            require_contract=require_contract,
            toml=toml or {},
        )
        results = run_checks(ctx)
        verdict = decide(results, the_leg.groups, stubs_allowed=not require_contract)
        return Run(
            name, leg, phase, results, verdict, render(results, verdict, f"leg={leg} phase={phase}")
        )

    def expect_good(self, run: Run) -> None:
        run.made_by = MADE_BY[(run.leg, run.phase)]
        self.good.append(run)
        if run.verdict.verdict != VERDICT_PASS:
            self.problems.append(
                f"known-good {run.leg}@{run.phase}: verdict {run.verdict.verdict}; failing {run.verdict.failing}; unread {run.verdict.unread}"
            )

    def run_arm(self, arm: Arm, snap, world: World, files_before, vectors) -> None:
        leg, phase = ARM_LEG[arm.phase] if arm.policy == "shared" else ("PROOF-PERSONAL", "drained")
        sp = self.conn.begin_nested()
        saved = dict(world.route_state), dict(world.registry), set(world.pending)
        undo = None
        try:
            undo = arm.apply(world)
            run = self.check(f"arm={arm.name}", leg, phase, snap, world, files_before, vectors)
        finally:
            sp.rollback()
            if undo is not None:
                undo()
            world.route_state.clear()
            world.route_state.update(saved[0])
            world.registry.clear()
            world.registry.update(saved[1])
            world.pending.clear()
            world.pending.update(saved[2])
        failing = set(run.verdict.failing)
        as_declared = (
            run.verdict.verdict == VERDICT_FAIL
            and set(arm.must_fail) <= failing
            and failing <= set(arm.must_fail) | set(arm.may_fail)
        )
        self.bad.append((arm, run, as_declared))
        if not as_declared:
            self.problems.append(
                f"arm {arm.name}: verdict {run.verdict.verdict}; failing {sorted(failing)}; declared {arm.must_fail} (+{arm.may_fail}); unread {run.verdict.unread}"
            )

    def snapshot(
        self,
        fx: Fx,
        world: World,
        leg: str,
        docs: Sequence[str],
        held: Sequence[str] = (),
    ) -> tuple[dict[str, Any], dict[str, Any], list[list[str]]]:
        return take_full_snapshot(
            self.conn,
            docs,
            leg=self.legs[leg],
            exp=self.exp,
            contract=self.contract,
            toml=PROOF_TOML,
            held_doc_ids=held,
            source_roots=[world.roots["source"]],
            raw_root=world.roots["raw"],
            derived_root=world.roots["derived"],
            hash_sources=True,
        )

    def item_audit(self, fx: Fx, snap: Mapping[str, Any]) -> None:
        """C2 ITEM AUDIT: the synthetic store carries every designed property (counted, by its own ids)."""
        retire = {fx.thing[t] for t in RETIRE}
        self.audit = {
            "children_found": int(snap["children"] == [fx.doc["D1c"]]),
            "retire_set_as_designed": int(set(snap["retire_predicted"]) == retire),
            "pointer_kept_thing_not_in_retire_set": int(
                fx.thing["ptr"] not in snap["retire_predicted"]
            ),
            "floor_page_as_designed": int(snap["pages_floor_predicted"] == [fx.page["P_floor"]]),
            "pages_touched_as_designed": int(
                set(snap["pages_touched"])
                == {fx.page[p] for p in ("P_keep", "P_floor", "P_gone", "P_relkeep")}
            ),
            "emptied_cluster_as_designed": int(snap["clusters_emptied"] == [fx.cluster["K2"]]),
            "dangling_before_zero": int(snap["dangling_before"] == 0),
            "human_pointer_to_a_removed_fact": int(
                snap["pointer_facts"] == [[fx.fact["k5"], fx.fact["k2"]]]
            ),
            "one_machine_and_one_person_tension": int(
                snap["exposure"]["tensions_machine"] == 1
                and snap["exposure"]["tensions_person_touched"] == 1
            ),
            "originals_recorded_and_present": int(snap["exposure"]["originals_present"] == 3),
            "one_capture_of_a_removed_and_one_of_a_kept_document": int(
                snap["exposure"]["runaway_captures"] == 1
                and snap["exposure"]["captures_other"] == 1
            ),
            # K-12 (b): an admin's seed judged and left with no evidence is NOT predicted retired (shared)
            "a_seed_judged_and_not_predicted_retired": int(
                fx.thing["seed"] in snap["judged"]
                and fx.thing["seed"] not in snap["retire_predicted"]
            ),
            # L-18: an open page-diff item of an UNTOUCHED page of a judged thing is in REMC's allowed set
            "an_untouched_judged_page_item_allowed": int(
                fx.page["P_seed"] not in snap["pages_touched"]
                and fx.misc["ri_seedpage"] in snap["review_pagediff_open"]
            ),
            # A-3 (D-2549): a page of a thing that only POINTS AT a judged one is not rebuilt: its item is not allowed
            "a_childs_page_item_not_allowed": int(
                fx.thing["child"] in snap["entity_neighbourhood"]
                and fx.thing["child"] not in snap["judged"]
                and fx.misc["ri_childpage"] not in snap["review_pagediff_open"]
            ),
            # A-1 (D-2549): a reference row whose only concepts.seed row is relate's own is a document's mint
            "a_documents_mint_predicted_retired": int(
                fx.thing["mint"] in snap["judged"] and fx.thing["mint"] in snap["retire_predicted"]
            ),
            # RET.6: a retired thing the scan route would list but for the standing predicate (active), named
            "an_active_thing_predicted_retired": int(
                fx.thing["relonly"] in snap["retire_predicted"]
            ),
        }
        for k, v in self.audit.items():
            if v != 1:
                self.problems.append(f"item audit: {k} is not as designed")

    # ------------------------------------------------------------------------------------------- the REAL world
    def real_world(self, word: str) -> Shared:
        """Seed COMMITTED, snapshot, the product's removal through its public entry, the commit read, the page
        stage's stand-in (uncommitted, on the check connection) and the drained read."""
        root = self.tmp / f"{word}-real"
        self.hold = realcore.hold_statistics(self.engine)
        with self.engine.begin() as c:
            fx = seed(c, word, root / "source")
        roots = seed_files(root, fx)
        world = self.new_world(fx, roots, "shared")
        self.conn.begin()
        snap, files, vectors = self.snapshot(
            fx, world, "PROOF-SHARED", [fx.doc["D1"], fx.doc["D2"]]
        )
        self.conn.rollback()
        self.counts.setdefault("PROOF-SHARED", dict(snap["exposure"]))
        if not self.audit:
            self.item_audit(fx, snap)
        res = realcore.remove(self.engine, [fx.doc["D1"], fx.doc["D2"]], roots)
        for note in realcore.problems_of(res, len(REMOVED)):
            self.core_notes.append(note)
            self.problems.append(f"THE REMOVAL CORE (handed back, not worked around): {note}")
        self.conn.begin()
        commit = self.check("known-good", "PROOF-SHARED", "commit", snap, world, files, vectors)
        reference_rebuild(self.conn, fx, "shared")
        drained = self.check("known-good", "PROOF-SHARED", "drained", snap, world, files, vectors)
        return Shared(world, snap, files, vectors, commit, drained)

    def end_real_world(self) -> None:
        self.conn.rollback()
        hold, self.hold = self.hold, None
        left = realcore.purge(self.engine, self.baseline, hold, self.baseline_keys)
        with self.engine.connect() as c:
            stats = realcore.statistics_of(c, realcore.GRAPH_TABLES)
            c.rollback()
        if stats != self.baseline_stats:
            self.problems.append(
                f"planner statistics of the new-graph tables moved: {self.baseline_stats} -> {stats} column rows"
            )
        if left:
            self.baseline_left = left
            self.problems.append(
                f"the lane database is not back at its baseline: {len(left)} tables differ"
            )

    def irrelevant(self, sh: Shared) -> None:
        """C1: differences that do not bear on the removal read the same (EVAL.03)."""
        world, snap, files, vectors, base = sh.world, sh.snap, sh.files, sh.vectors, sh.drained
        fx = world.fx

        def same(name: str) -> None:
            run = self.check(
                f"irrelevant={name}", "PROOF-SHARED", "drained", snap, world, files, vectors
            )
            ok = run.report == base.report
            self.c1.append((name, ok))
            if not ok:
                self.problems.append(f"C1 {name}: the report moved on an irrelevant difference")

        sp = self.conn.begin_nested()
        self.conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES ('w11del-fixture', 'w11del.fixture.later', '{}')"
            )
        )
        add_revision(self.conn, fx, "P_other", 2, ["o1", "o2", "o3"], [], [], publish=True)
        self.conn.execute(
            text(
                "INSERT INTO km.review_items (kind, ref, status) VALUES ('entity_provisional', CAST(:r AS jsonb), 'open')"
            ),
            {"r": json.dumps({"entity_id": fx.thing["child"]})},
        )
        same("unrelated-later-activity")
        sp.rollback()
        sp = self.conn.begin_nested()
        self.conn.execute(
            text("DELETE FROM km.page_revisions WHERE page_id = :p AND rev = 3"),
            {"p": fx.page["P_keep"]},
        )
        add_revision(self.conn, fx, "P_keep", 3, ["k3", "k4"], ["K1"], [], publish=True, pad=" ‌ \t")
        same("whitespace-codepoints-around-live-markers")
        sp.rollback()
        sp = self.conn.begin_nested()
        trace, answer = fx.u("trace/later"), fx.u("answer/later")
        self.conn.execute(
            text(
                "INSERT INTO km.retrieval_traces (trace_id, user_id, query, query_language, router, stages, selected)"
                " VALUES (:t, 'w11del-fixture', 'a later synthetic question', 'en', '{}', '{}', '{}')"
            ),
            {"t": trace},
        )
        self.conn.execute(
            text(
                "INSERT INTO km.answers (answer_id, trace_id, markdown, composer_version, answer_language, citations)"
                " VALUES (:a, :t, 'a later synthetic answer [1]', 'w11del-fixture', 'en', CAST(:c AS jsonb))"
            ),
            {"a": answer, "t": trace, "c": json.dumps([{"n": 1, "chunk_id": fx.chunk["c3a"]}])},
        )
        same("a-later-answer-citing-a-kept-passage")
        sp.rollback()
        # REM-3 speaks of a removed document's bodies: a stored body of ANOTHER document's job that quotes a
        # removed fact id is on the store throughout (the fixture seeds one) and the known-good reads PASS with it
        sp = self.conn.begin_nested()
        self.conn.execute(
            text(
                "INSERT INTO km.job_llm_usage (job_id, attempt, doc_id, stage, bodies) SELECT job_id, 9, doc_id,"
                " 'contradict', CAST(:b AS jsonb) FROM km.jobs WHERE doc_id = :d AND stage = 'contradict'"
            ),
            {
                "d": fx.doc["D4"],
                "b": json.dumps({"prompt": f"a later prompt naming {fx.fact['k1']}"}),
            },
        )
        same("a-later-stored-body-of-another-document-naming-a-removed-fact")
        sp.rollback()
        # ON THE LIVE STORE people act between the snapshot and the read: what a PERSON decided meanwhile and a
        # conversation that moved are not the act's (a leg with live = true); a MACHINE's change of a kept row still
        # fails there
        live = replace(self.legs["PROOF-SHARED"], live=True)

        def live_run(name: str) -> Run:
            return self.check(
                name, "PROOF-SHARED", "drained", snap, world, files, vectors, leg_obj=live
            )

        live_base = live_run("live-base")
        sp = self.conn.begin_nested()
        self.conn.execute(
            text(
                "UPDATE km.review_items SET status = 'decided', decided_by = 'admin:w11del-later', decided_at = now()"
                " WHERE item_id = :i"
            ),
            {"i": fx.misc["ri_other"]},
        )
        self.conn.execute(
            text(
                "UPDATE km.tensions SET status = 'acknowledged', resolved_by = 'human:w11del-later' WHERE tension_id = :t"
            ),
            {"t": fx.misc["tn_other"]},
        )
        self.conn.execute(
            text(
                "UPDATE km.conversations SET title = 'a later title', updated_at = now() WHERE conversation_id = :c"
            ),
            {"c": fx.misc["conv"]},
        )
        ok = live_run("live").report == live_base.report
        self.c1.append(("live-store-a-person-decided-and-conversed-meanwhile", ok))
        if not ok:
            self.problems.append("C1 live: a person's later decision moved the live leg's report")
        strict = self.check("strict", "PROOF-SHARED", "drained", snap, world, files, vectors)
        self.live_bound_strict = sorted(set(strict.verdict.failing))
        if strict.verdict.verdict != VERDICT_FAIL:
            self.problems.append(
                "C1 live: the same later changes did not fail a leg that is not live"
            )
        sp.rollback()
        sp = self.conn.begin_nested()
        self.conn.execute(
            text(
                "UPDATE km.review_items SET status = 'auto_resolved', decided_by = 'system:removal', decided_at = now()"
                " WHERE item_id = :i"
            ),
            {"i": fx.misc["ri_other"]},
        )
        machine = live_run("live-machine")
        self.live_bound_machine = sorted(set(machine.verdict.failing))
        if "REMC.review_items" not in machine.verdict.failing:
            self.problems.append("C1 live: a machine's change of a kept row passed on the live leg")
        sp.rollback()
        sp = self.conn.begin_nested()
        self.conn.execute(
            text(
                "UPDATE km.tensions SET retracted_at = now(), retracted_reason = 'pole_removed' WHERE tension_id = :t"
            ),
            {"t": fx.misc["tn_person_other"]},
        )
        old = live_run("live-old-decision")
        self.live_bound_old = sorted(set(old.verdict.failing))
        if "REMC.tensions" not in old.verdict.failing:
            self.problems.append(
                "C1 live: a machine's rewrite of an OLD person decision passed on the live leg"
            )
        sp.rollback()

    def no_reading(self, sh: Shared) -> None:
        """The NO READING worlds: a run that cannot be read never prints PASS."""
        world, snap, files, vectors = sh.world, sh.snap, sh.files, sh.vectors
        fx = world.fx

        def want(name: str, run: Run, word: str = VERDICT_NO_READING) -> None:
            (self.noread if word == VERDICT_NO_READING else self.rehearsal).append((name, run))
            if run.verdict.verdict != word:
                self.problems.append(
                    f"no-reading {name}: verdict {run.verdict.verdict}; failing {run.verdict.failing}"
                )

        def run(
            leg: str = "PROOF-SHARED", phase: str = "drained", s=None, f=files, v=vectors, **kw
        ) -> Run:
            return self.check("nr", leg, phase, snap if s is None else s, world, f, v, **kw)

        def with_state(**state: Any) -> Run:
            saved = dict(world.route_state)
            world.route_state.update(state)
            try:
                return run()
            finally:
                world.route_state.clear()
                world.route_state.update(saved)

        want("no-file-snapshot", run(f=None))
        want("no-vector-sample", run(v=None))
        want("registry-not-readable", run(registry_present=False))
        want("snapshot-of-another-database", run(s={**snap, "db": "another_database"}))
        want("snapshot-of-another-format", run(s={**snap, "format": 1}))
        thin = {**snap, "exposure": {**snap["exposure"], "pages_floor_predicted": 0}}
        want("fixture-lacks-a-floor-page", run(s=thin))
        for status in ("queued", "blocked"):
            sp = self.conn.begin_nested()
            self.conn.execute(
                text("INSERT INTO km.jobs (stage, status) VALUES ('regen_pages', :s)"),
                {"s": status},
            )
            want(f"drain-not-over-a-{status}-job", run())
            sp.rollback()
        raw = {k: dict(v) for k, v in self.contract.raw.items()}
        raw["retirement"]["column"] = "no_such_column"
        want("no-retirement-column", run(contract=Contract(raw)))
        raw = {k: dict(v) for k, v in self.contract.raw.items()}
        raw["retirement"]["vector_column"] = "no_such_vector_column"
        want("retirement-vector-column-not-in-the-store", run(contract=Contract(raw)))
        sp = self.conn.begin_nested()
        self.conn.execute(text(PROBE_DDL))
        world.registry["w11del_probe"] = "rule"
        want("a-table-the-card-does-not-list", run())
        del world.registry["w11del_probe"]
        sp.rollback()
        pend = dict(self.exp.tables)
        pend["entity_mentions"] = TableExpectation("entity_mentions", "GO", "GO", pending=True)
        want("a-table-whose-card-row-is-a-stub", run(exp=Expectations(pend)))
        want("the-entity-route-unreachable", with_state(control_status=0))
        want("the-cookie-refused-by-the-entity-route", with_state(control_status=401))
        want("no-route-read-at-all", run(fetch=False))
        want(
            "the-source-routes-unreachable",
            with_state(passage_status=0, revisions_status=0),
        )
        raw = {k: dict(v) for k, v in self.contract.raw.items()}
        raw["source_state"]["status"] = "stub"
        want("a-contract-section-still-a-stub", run(contract=Contract(raw)))
        want(
            "stubs-allowed-is-a-rehearsal-never-a-reading",
            run(contract=Contract(raw), require_contract=False),
            VERDICT_REHEARSAL,
        )
        want(
            "a-document-id-that-is-not-in-the-store",
            run(s={**snap, "docs": [*snap["docs"], fx.u("no/doc")]}),
        )
        want(
            "the-floor-lever-unreadable",
            run(s={**snap, "floor": {**snap["floor"], "min_visible_facts": -1}}),
        )
        want("the-conflict-acts-on", run(toml={"graph": {"conflict": {"acts": True}}}))
        lost = {**files, "originals": [{**o, "state": "outside"} for o in files["originals"]]}
        want("a-source-root-without-the-originals", run(f=lost))
        sp = self.conn.begin_nested()
        self.conn.execute(
            text(
                "INSERT INTO km.documents (sha256, filename, ext, source_type, authority_tier, status, language)"
                " VALUES (:s, 'w11del-fixture-later.txt', 'txt', 'other', 3, 'active', 'en')"
            ),
            {"s": fx.h("later-bytes")},
        )
        want("a-document-ingested-between-snapshot-and-read", run())
        sp.rollback()
        odd = world.roots["derived"] / "a-new-writer"
        odd.mkdir()
        want("a-derived-subtree-the-card-does-not-class", run())
        odd.rmdir()
        cap = capture_path(world.roots["derived"], fx, "D3").with_name("w11del-unreadable.json")
        cap.write_bytes(b"{not a record")
        want("a-capture-that-cannot-be-read", run())
        cap.unlink()
        sp = self.conn.begin_nested()
        self.conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES ('admin:w11del-proof', 'document.remove',"
                " CAST(:r AS jsonb))"
            ),
            {"r": json.dumps({"doc_id": fx.doc["D4"], "sha256": fx.sha["D4"], "counts": {}})},
        )
        self.conn.execute(text("DELETE FROM km.chunks WHERE chunk_id = :c"), {"c": fx.chunk["c4b"]})
        want("a-later-removal-of-another-scope-voids-the-snapshot", run())
        sp.rollback()
        want("fact-counts-already-off-at-snapshot", run(s={**snap, "count_drift_before": 1}))
        want("store-already-dangling-at-snapshot", run(s={**snap, "dangling_before": 2}))
        want("files-not-stored-again-yet", run(phase="resubmitted"))
        sp = self.conn.begin_nested()
        reference_resubmit(self.conn, fx)
        restore_resubmit_files(world.roots, fx)
        self.conn.execute(
            text("INSERT INTO km.jobs (stage, doc_id, status) VALUES ('extract', :d, 'queued')"),
            {"d": fx.misc["new_doc/D2"]},
        )
        want("stored-again-but-its-ingest-not-over", run(phase="resubmitted"))
        sp.rollback()
        for label in REMOVED:
            sha = fx.sha[label]
            (world.roots["raw"] / sha[:2] / f"{sha}.txt").unlink()

    # ------------------------------------------------------------------------------------------- the rolled-back worlds
    def tx_world(self, word: str, tag: str, *, graph_rows: bool = True) -> tuple[Fx, World]:
        root = self.tmp / f"{word}-{tag}"
        fx = seed(self.conn, word, root / "source", graph_rows=graph_rows)
        roots = seed_files(root, fx)
        return fx, self.new_world(fx, roots, "personal" if tag == "personal" else "shared")

    def personal(self) -> None:
        self.conn.begin()
        fx, world = self.tx_world("s1", "personal", graph_rows=False)
        snap, files, vectors = self.snapshot(
            fx, world, "PROOF-PERSONAL", [fx.doc["D1"], fx.doc["D2"]]
        )
        self.counts["PROOF-PERSONAL"] = dict(snap["exposure"])
        reference_removal_personal(
            self.conn, fx, audit_action=str(self.contract.value("removal_audit", "personal_action"))
        )
        reference_file_removal(world.roots, fx)
        reference_rebuild(self.conn, fx, "personal")
        self.expect_good(
            self.check("known-good", "PROOF-PERSONAL", "drained", snap, world, files, vectors)
        )
        for arm in ARMS:
            if arm.policy == "personal":
                self.run_arm(arm, snap, world, files, vectors)
        # a personal leg that owes PERS cannot be read on a schema with no store column
        with_pers = replace(
            self.legs["PROOF-PERSONAL"], groups=(*self.legs["PROOF-PERSONAL"].groups, "PERS")
        )
        nr = self.check(
            "nr", "PROOF-PERSONAL", "drained", snap, world, files, vectors, leg_obj=with_pers
        )
        self.noread.append(("a-personal-leg-that-owes-pers-on-a-single-store-schema", nr))
        if nr.verdict.verdict != VERDICT_NO_READING:
            self.problems.append(
                f"no-reading a-personal-leg-on-a-single-store-schema: verdict {nr.verdict.verdict}"
            )
        self.conn.rollback()

    def leg_b(self) -> None:
        """Leg B: the synthesized defect read BEFORE the sweep (the known-worse) and AFTER it (the known-good)."""
        self.conn.begin()
        fx, world = self.tx_world("s1", "legb")
        snap, files, _vec = self.snapshot(fx, world, "PROOF-LEGB", [fx.doc["D1"]])
        self.counts["PROOF-LEGB"] = dict(snap["exposure"])
        # leg B owes no FILE read: of the local-only artefact it gets only the names RET.6's scan read asks by
        names = {"entity_names": files.get("entity_names", {})}
        reference_defect(self.conn, fx)
        before = self.check("legb-before-sweep", "PROOF-LEGB", "drained", snap, world, names, None)
        allowed = {
            "PAGE.1", "PAGE.2", "PAGE.3", "RET.1", "RET.3", "RET.4", "RET.6", "RET.7", "RET.8", "CL.1",
            "CL.2", "REV.1", "REV.2", "TBL.clusters", "TBL.page_revisions.current", "TBL.entity_mentions",
            "TBL.link_candidates", "TBL.property_links", "TBL.admission_ledger.scrub",
        }  # fmt: skip
        self.legb_before = before
        if (
            before.verdict.verdict != VERDICT_FAIL
            or not {"PAGE.1", "PAGE.2"} <= set(before.verdict.failing) <= allowed
        ):
            self.problems.append(
                f"leg B before the sweep: verdict {before.verdict.verdict}; failing {before.verdict.failing}"
            )
        realcore.reference_sweep(self.conn, snap["judged"], snap["clusters_touched"])
        add_revision(
            self.conn, fx, "P_keep", 3, ["k3", "k4", "kc1", "d2k"], ["K1"], ["R1"], publish=True
        )
        add_revision(self.conn, fx, "P_relkeep", 2, [], [], ["R2"], publish=True)
        self.expect_good(
            self.check("known-good", "PROOF-LEGB", "drained", snap, world, names, None)
        )
        self.conn.rollback()

    def versions(self) -> None:
        """A held newer version (R-147-74), then its two releases by a person (R-147-70)."""
        self.conn.begin()
        fx, world = self.tx_world("s1", "hold")
        snap, files, vectors = self.snapshot(fx, world, "PROOF-HOLD", [fx.misc["held_doc"]])
        self.expect_good(
            self.check("known-good", "PROOF-HOLD", "commit", snap, world, files, vectors)
        )
        for arm in ARMS:
            if arm.phase == "hold":
                self.run_arm(arm, snap, world, files, vectors)
        self.conn.rollback()
        # a directed replace: the older version (D4) removed by the product's rules, the held one released
        self.conn.begin()
        fx, world = self.tx_world("s1", "direct")
        snap, files, vectors = self.snapshot(
            fx, world, "PROOF-DIRECT", [fx.doc["D4"]], held=[fx.misc["held_doc"]]
        )
        self.counts["PROOF-DIRECT"] = dict(snap["exposure"])
        reference_release(self.conn, fx, beside=False)  # the person's direction comes first
        realcore.inline_removal(self.conn, [fx.doc["D4"]])
        self.conn.execute(
            text(
                "UPDATE km.jobs SET status = 'done' WHERE stage = 'regen_pages' AND status = 'queued'"
            )
        )
        self.expect_good(
            self.check("known-good", "PROOF-DIRECT", "drained", snap, world, files, vectors)
        )
        for arm in ARMS:
            if arm.phase == "direct":
                self.run_arm(arm, snap, world, files, vectors)
        self.conn.rollback()
        # keep-beside: nothing removed, the held version released beside the older one
        self.conn.begin()
        fx, world = self.tx_world("s1", "beside")
        snap, files, vectors = self.snapshot(
            fx, world, "PROOF-BESIDE", [fx.doc["D4"]], held=[fx.misc["held_doc"]]
        )
        self.counts["PROOF-BESIDE"] = dict(snap["exposure"])
        reference_release(self.conn, fx, beside=True)
        self.expect_good(
            self.check("known-good", "PROOF-BESIDE", "drained", snap, world, files, vectors)
        )
        for arm in ARMS:
            if arm.phase == "beside":
                self.run_arm(arm, snap, world, files, vectors)
        self.conn.rollback()

    def bare(self) -> None:
        """A document with NO passage (a quarantined one): removed, read, submitted again, read. Every read that
        has nothing to look at says so (scope=0); none is NO READING by construction."""
        self.conn.begin()
        fx, world = self.tx_world("s1", "bare")
        bare, sha = fx.u("doc/bare"), fx.h("bare-bytes")
        self.conn.execute(
            text(
                "INSERT INTO km.documents (doc_id, sha256, filename, ext, source_type, authority_tier, status, language)"
                " VALUES (:d, :s, 'w11del-fixture-bare.txt', 'txt', 'other', 3, 'quarantined', 'en')"
            ),
            {"d": bare, "s": sha},
        )
        snap, files, vectors = self.snapshot(fx, world, "PROOF-BARE", [bare])
        self.counts["PROOF-BARE"] = dict(snap["exposure"])
        realcore.inline_removal(self.conn, [bare])
        self.expect_good(
            self.check("known-good", "PROOF-BARE", "drained", snap, world, files, vectors)
        )
        self.conn.execute(
            text(
                "INSERT INTO km.documents (sha256, filename, ext, source_type, authority_tier, status, language)"
                " VALUES (:s, 'w11del-fixture-bare.txt', 'txt', 'other', 3, 'quarantined', 'en')"
            ),
            {"s": sha},
        )
        (world.roots["raw"] / sha[:2]).mkdir(parents=True, exist_ok=True)
        (world.roots["raw"] / sha[:2] / f"{sha}.txt").write_bytes(b"synthetic bare document\n")
        self.expect_good(
            self.check("known-good", "PROOF-BARE", "resubmitted", snap, world, files, vectors)
        )
        self.conn.rollback()

    # ------------------------------------------------------------------------------------------- the proof
    def run(self) -> None:
        self.conn.begin()
        realcore.guard(self.conn)
        self.baseline = realcore.table_counts(self.conn)
        self.baseline_keys = realcore.table_keys(self.conn, self.baseline)
        self.baseline_stats = realcore.statistics_of(self.conn, realcore.GRAPH_TABLES)
        self.conn.rollback()
        try:
            sh = self.real_world("s1")
            world, snap, files, vectors = sh.world, sh.snap, sh.files, sh.vectors
            self.expect_good(sh.commit)
            self.expect_good(sh.drained)
            rerun = self.check("known-good", "PROOF-SHARED", "drained", snap, world, files, vectors)
            self.rerun_equal = rerun.report == sh.drained.report
            if not self.rerun_equal:
                self.problems.append("RERUN: two runs of one store printed different reports")
            # the main tree as it is: the rules the proof stood in for are PENDING there (REG.2 says so)
            saved = set(world.pending)
            world.pending.update(self.real_pending)
            self.main_tree = self.check(
                "main-tree", "PROOF-SHARED", "drained", snap, world, files, vectors
            )
            world.pending.clear()
            world.pending.update(saved)
            if self.real_pending and "REG.2" not in self.main_tree.verdict.failing:
                self.problems.append("the pending rules of the main tree did not fail REG.2")
            for arm in ARMS:
                if arm.policy == "shared" and arm.phase == "drained":
                    self.run_arm(arm, snap, world, files, vectors)
            # the GENERIC arms (the ones a clone run plants on the product's own end state), on this end state
            self.onstore = plant_and_check(
                self.conn,
                snap,
                self.contract,
                self.legs["PROOF-SHARED"].groups,
                lambda: self.check(
                    "onstore", "PROOF-SHARED", "drained", snap, world, files, vectors
                ).results,
            )
            for row in self.onstore:
                if row.outcome != "as-declared":
                    self.problems.append(
                        f"on-store arm {row.arm}: {row.outcome}; verdict {row.verdict}; tripped {row.tripped}"
                    )
            self.irrelevant(sh)
            sp = self.conn.begin_nested()
            reference_resubmit(self.conn, world.fx)
            restore_resubmit_files(world.roots, world.fx)
            self.expect_good(
                self.check("known-good", "PROOF-SHARED", "resubmitted", snap, world, files, vectors)
            )
            for arm in ARMS:
                if arm.policy == "shared" and arm.phase == "resubmitted":
                    self.run_arm(arm, snap, world, files, vectors)
            sp.rollback()
            for label in REMOVED:  # the re-submission is rolled back: its intake copies go again
                (
                    world.roots["raw"] / world.fx.sha[label][:2] / f"{world.fx.sha[label]}.txt"
                ).unlink()
            self.no_reading(sh)
            drained = sh.drained
        finally:
            self.end_real_world()
        # a second seed: other ids, other insertion order of the hashes -> one byte-identical report
        try:
            sh2 = self.real_world("s2")
            self.seeds_equal = sh2.drained.report == drained.report
            self.c1.append(("other-ids-other-order", self.seeds_equal))
            if not self.seeds_equal:
                self.problems.append("C1: two seeds printed different reports")
        finally:
            self.end_real_world()
        self.personal()
        self.leg_b()
        self.versions()
        self.bare()
        self.conn.close()
        self.report_sha = hashlib.sha256(drained.report.encode()).hexdigest()
        self.report_sha2 = hashlib.sha256(sh2.drained.report.encode()).hexdigest()
        self.rerun_sha = hashlib.sha256(rerun.report.encode()).hexdigest()

    # ------------------------------------------------------------------------------------------- the printed files
    def outputs(self) -> dict[str, str]:
        out: dict[str, str] = {}
        c3 = ["# OI-1148 card, C3 both ways (w11del proof). Counts and check ids only."]
        c3.append(
            f"C3 REAL-CORE entry=km.removal.core:remove_documents documents_removed={len(REMOVED)}"
            f" core_problems={len(self.core_notes)} standin_rules={len(self.standin_tables)}"
            " confirmation=counts+digest"
            f" :: {','.join(self.standin_tables) or '-'}"
        )
        for run in self.good:
            v = run.verdict
            c3.append(
                f"C3 KNOWN-GOOD leg={run.leg} phase={run.phase} verdict={v.verdict} owed={v.owed} n_ok={v.n_pass}"
                f" n_unread={v.n_no_reading + v.n_waiting} scope0={len(v.scope0)} end_state_made_by={run.made_by}"
            )
        v = self.main_tree.verdict
        c3.append(
            f"C3 MAIN-TREE leg=PROOF-SHARED phase=drained pending_rules={len(self.real_pending)} verdict={v.verdict}"
            f" tripped={','.join(v.failing) or '-'}"
        )
        for arm, run, ok in self.bad:
            v = run.verdict
            c3.append(
                f"C3 KNOWN-BAD arm={arm.name} leg={run.leg} phase={run.phase} verdict={v.verdict} tripped={','.join(v.failing) or '-'}"
                f" declared={'as-declared' if ok else 'NOT-AS-DECLARED'} headline={'yes' if arm.headline else 'no'}"
            )
        c3.extend(row.line() for row in self.onstore)
        v = self.legb_before.verdict
        c3.append(
            f"LEGB-BEFORE-SWEEP leg=PROOF-LEGB phase=drained verdict={v.verdict} tripped={','.join(v.failing) or '-'}"
        )
        n_bad_ok = sum(1 for _a, _r, ok in self.bad if ok)
        c3.append(
            f"C3 COUNT known_good_runs={len(self.good)} known_good_printing_the_good_word={sum(1 for r in self.good if r.verdict.verdict == VERDICT_PASS)}"
        )
        c3.append(f"C3 COUNT known_bad_arms={len(self.bad)} arms_as_declared={n_bad_ok}")
        c3.append(
            f"C3 COUNT generic_on_store_arms={len(self.onstore)}"
            f" as_declared={sum(1 for r in self.onstore if r.outcome == 'as-declared')}"
        )
        c3.append(
            f"STAGING zero-cost proof complete problems={len(self.problems)} model_calls=0"
            f" rows_left_committed={len(self.baseline_left)}"
        )
        out["C3.out"] = "\n".join(c3) + "\n"
        nr = [
            "# OI-1148 card: the NO READING worlds (a run that cannot be read never prints the good word)."
        ]
        for name, run in self.noread:
            nr.append(
                f"NOREADING world={name} verdict={run.verdict.verdict} unread={','.join(run.verdict.unread) or '-'}"
            )
        for name, run in self.rehearsal:
            nr.append(
                f"REHEARSAL world={name} verdict={run.verdict.verdict} stubs={'allowed' if run.verdict.stubs_allowed else 'refused'}"
            )
        nr.append(
            f"NOREADING COUNT worlds={len(self.noread)} printing_no_reading={sum(1 for _n, r in self.noread if r.verdict.verdict == VERDICT_NO_READING)}"
            f" rehearsal_worlds={len(self.rehearsal)} printing_the_good_word=0"
        )
        out["NOREADING.out"] = "\n".join(nr) + "\n"
        c1 = ["# OI-1148 card, C1: irrelevant differences score equal (EVAL.03)."]
        for name, ok in self.c1:
            c1.append(f"C1 IRRELEVANT {name} report {'equal' if ok else 'MOVED'}")
        c1.append(
            f"C1 LIVE-BOUND the same later changes on a leg that is not live: verdict=FAIL tripped={','.join(self.live_bound_strict) or '-'}"
        )
        c1.append(
            f"C1 LIVE-BOUND a MACHINE's change of a kept row on the live leg: verdict=FAIL tripped={','.join(self.live_bound_machine) or '-'}"
        )
        c1.append(
            f"C1 LIVE-BOUND a MACHINE's rewrite of a decision a person made BEFORE the snapshot, on the live leg: verdict=FAIL tripped={','.join(self.live_bound_old) or '-'}"
        )
        c1.append(
            f"C1 COUNT irrelevant_variants={len(self.c1)} equal={sum(1 for _n, ok in self.c1 if ok)}"
        )
        out["C1.out"] = "\n".join(c1) + "\n"
        cov: dict[str, list[str]] = {}
        for arm, run, _ok in self.bad:
            for cid in run.verdict.failing:
                cov.setdefault(cid, []).append(arm.name)
        printed = sorted({r.check for run in self.good for r in run.results})
        unread_kind = sorted({c for _n, run in self.noread for c in run.verdict.unread})
        standin_reads = {
            c for t in self.standin_tables for c in realcore.STANDIN_READS.get(t, ())
        } | ROUTE_STANDIN
        # ids printed where the END STATE is the core's own (the commit read of the real world)
        core_ids = {r.check for run in self.good if run.made_by == "core" for r in run.results}

        def made_by(cid: str) -> str:
            if cid.startswith(("PRE.", "FIT.", "REG.")) or cid == "NEWID.0":
                return "the-run"  # a read of the run, the snapshot or the registry, not of an end state
            if cid in standin_reads:
                return "standin-rule"
            return "product-rule" if cid in core_ids else "card-written"

        lines = [
            "# OI-1148 card: ATTRIBUTION and COVERAGE. Which arms trip which check; checks no arm trips."
        ]
        blind, same_statement, noread_kind = [], [], []
        for cid in printed:
            arms = sorted(set(cov.get(cid, [])))
            kind = "arm"
            if not arms:
                if cid in unread_kind or cid.startswith("FIT.") or cid == "NEWID.0":
                    kind = "no-reading-kind"
                    noread_kind.append(cid)
                elif cid.startswith(("TBL.", "REM.", "REMC.")):
                    kind = "generated-same-statement"
                    same_statement.append(cid)
                else:
                    kind = "BLIND"
                    blind.append(cid)
            by = made_by(cid)
            lines.append(
                f"COVERAGE check={cid} kind={kind} good_state_by={by} arms={len(arms)} :: {','.join(arms) or '-'}"
            )
        lines.append(
            f"COVERAGE-COUNT checks_printed={len(printed)} tripped_by_an_arm={sum(1 for c in printed if cov.get(c))}"
            f" generated_same_statement={len(same_statement)} no_reading_kind={len(noread_kind)} blind={len(blind)}"
        )
        kinds = [made_by(c) for c in printed]
        lines.append(
            f"COVERAGE-COUNT known_good_state_made_by product_rule={kinds.count('product-rule')}"
            f" standin_rule={kinds.count('standin-rule')} card_written={kinds.count('card-written')}"
            f" the_run={kinds.count('the-run')} (only product_rule reads a state the product's merged rules, audit"
            " writer and file step made; standin_rule and card_written prove the card's reading)"
        )
        runs = [r.made_by for r in self.good]
        lines.append(
            f"COVERAGE-COUNT known_good_runs_by_end_state core={runs.count('core')}"
            f" core_then_card_steps={sum(1 for m in runs if m.startswith('core+'))}"
            f" product_rules_inline={sum(1 for m in runs if m.startswith('product-rules-inline'))}"
            f" card={sum(1 for m in runs if m.startswith('card'))}"
        )
        lines.append(
            f"GENERATED-SAME-STATEMENT per-table reads no arm planted a row in (one statement shape a column type, each type tripped on the probe table): {len(same_statement)}"
        )
        lines.append(
            f"BLIND checks no arm trips and no unreadable world shows: {','.join(blind) or '-'}"
        )
        wrong = [a.name for a, _r, ok in self.bad if not ok]
        lines.append(
            f"ATTRIBUTION arms as declared {len(self.bad) - len(wrong)} of {len(self.bad)} (an arm trips the checks it names and no check outside its allowance)"
        )
        out["COVERAGE.out"] = "\n".join(lines) + "\n"
        cnt = ["# OI-1148 card, C2: the synthetic store's item audit and its exposure counts."]
        for k, v in sorted(self.audit.items()):
            cnt.append(f"ITEM {k}={v}")
        cnt.append(
            f"ITEM-AUDIT designed properties present {sum(self.audit.values())} of {len(self.audit)}"
        )
        for leg, exposure in sorted(self.counts.items()):
            for k, v in sorted(exposure.items()):
                cnt.append(f"EXPOSURE leg={leg} {k}={v}")
            need = self.legs[leg].require_exposure
            cnt.append(
                f"COUNTS leg={leg} required exposures met {sum(1 for k in need if exposure.get(k, 0) >= 1)} of {len(need)}"
            )
        cnt.append(
            f"COUNTS groups implemented {len(GROUPS)} arms {len(ARMS)} legs {len(self.legs)}"
        )
        cnt.append(
            f"STANDIN contract sections read against the card's stand-in value in the proof: {len(self.standin_sections)}"
            f" :: {','.join(self.standin_sections) or '-'}"
        )
        cnt.append(
            f"STANDIN removal rules the proof stands in for (PENDING on the main tree): {len(self.standin_tables)}"
            f" :: {','.join(self.standin_tables) or '-'}"
        )
        out["COUNTS.out"] = "\n".join(cnt) + "\n"
        rr = [
            "# OI-1148 card, C4: rerun and byte-determinism.",
            f"RERUN second run byte-identical {'yes' if self.rerun_equal else 'NO'} sha256={self.rerun_sha}",
            f"DETERMINISTIC two seeds one sha256 {'yes' if self.seeds_equal else 'NO'} seed1={self.report_sha} seed2={self.report_sha2}",
        ]
        out["RERUN.out"] = "\n".join(rr) + "\n"
        for run in self.good:
            out[f"run-known-good-{run.leg}-{run.phase}.out"] = run.report
        for arm, run, _ok in self.bad:
            if arm.headline:
                out[f"run-arm-{arm.name}.out"] = run.report
        return out


def run_proof(engine: Engine, out_dir: Path | None, tmp_root: Path | None = None) -> ProofOutcome:
    """Run the whole proof. The committed synthetic store is removed again; every other world is rolled back."""
    with tempfile.TemporaryDirectory(prefix="w11del-proof-", dir=tmp_root) as tmp:
        proof = Proof(engine, Path(tmp).resolve())
        try:
            proof.run()
        finally:
            if not proof.conn.closed:
                proof.conn.rollback()
                proof.conn.close()
        files = proof.outputs()
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, body in files.items():
            (out_dir / name).write_text(body, encoding="utf-8")
    return ProofOutcome(ok=not proof.problems, files=files, problems=proof.problems)


__all__ = ["FAIL", "ProofOutcome", "run_proof"]
