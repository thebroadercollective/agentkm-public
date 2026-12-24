"""The card's own SYNTHETIC store, for its sensitivity proof (R-147-13; EVAL.05; SENS.02 DETERMINISTIC).

``seed`` writes a small authored store (invented names and sentences, no corpus text) on the caller's connection.
The SHARED known-good is NOT written here: the store is removed by the product's own removal core
(w11del.realcore), with the card's stand-in rules only for the tables whose K3 rule is not merged. What is written
here is what no merged code does yet: the personal policy's end state on a single-store schema, the page stage's
endings after the drain, a re-submission, leg B's defect, and a person's release of a held version.

What the store holds, by design (each is an exposure the card's leg requires):
  D1, D2      the documents of the act, removed in ONE request; they share one thing (keep) and one relation
  D1c         an attachment child of D1 (CD-3: it goes with its parent)
  D3, D4      kept documents; D5 a kept document whose supersedes pointer names D1
  keep        a thing with facts from D1, D2, D1c AND D3: it keeps evidence, its page is rebuilt without the rest
  floor       a provisional thing left with two facts: below the three-fact floor, its page comes off
  gone        a thing with exactly three facts, all from D1: retired, its page comes off
  relonly     a thing whose only evidence is a relation of D2: retired ("no fact AND no relation")
  relkeep     a factless active thing that keeps a relation of D3 and loses one of D1: stays; its page is rebuilt
  ptr         a thing left with no evidence that a kept thing points at (parent_id): kept by the closure
  merged      a merged row whose survivor is ``gone``: it goes with its survivor
  seed        an ADMIN's seed (reference plane, a concepts.seed audit row) whose only fact is in D1: left with no
              evidence, the SHARED closure keeps it (km.graph.subjects.retire:_NOT_A_SEED; K-12 (b), D-2527); its page
              cites nothing removed and has an open page-diff item: lane L6's rule queues its rebuild all the same
              (_queue_rebuilds over every standing judged subject; L-18), which machine-closes that item
  mint        a DOCUMENT's mint on the reference plane (a concepts.seed audit row by relate itself, M22) whose only fact is
              in D1: judged as any other row and RETIRED (R-147-79; D-2549 A-1), never an admin's seed
  child       its page has an open page-diff item and is never rebuilt by the act (it only points at a judged thing):
              the item stays open (D-2549 A-3)
  relonly is ACTIVE: retired, it is what RET.6's scan route must stop listing (the standing predicate)
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

NS = uuid.UUID("6f1d3c0e-0b7a-4d8e-9f51-2a61c5a0d148")
CAPTURE_DAY = "2026-12-12"
DOCS = ("D1", "D2", "D1c", "D3", "D4", "D5")
REMOVED = ("D1", "D2", "D1c")
#: fact label -> (document, chunk, thing, cluster or None)
FACTS = {
    "k1": ("D1", "c1a", "keep", "K1"),
    "k2": ("D1", "c1b", "keep", None),
    "k3": ("D3", "c3a", "keep", "K1"),
    "k4": ("D3", "c3a", "keep", None),
    "k5": ("D3", "c3b", "keep", None),
    "kc1": ("D1c", "c1c", "keep", None),
    "d2k": ("D2", "c2a", "keep", None),
    "f1": ("D1", "c1a", "floor", None),
    "f2": ("D1", "c1b", "floor", None),
    "f3": ("D3", "c3a", "floor", None),
    "f4": ("D3", "c3b", "floor", None),
    "g1": ("D1", "c1a", "gone", "K2"),
    "g2": ("D1", "c1b", "gone", "K2"),
    "g3": ("D1", "c1b", "gone", None),
    "p1": ("D2", "c2a", "ptr", None),
    "o1": ("D4", "c4a", "other", None),
    "o2": ("D4", "c4a", "other", None),
    "o3": ("D4", "c4a", "other", None),
    "ch1": ("D4", "c4a", "child", None),
    "s1": ("D1", "c1a", "seed", None),
    "m1": ("D1", "c1a", "mint", None),
}
CHUNKS = {
    "c1a": "D1",
    "c1b": "D1",
    "c1c": "D1c",
    "c2a": "D2",
    "c3a": "D3",
    "c3b": "D3",
    "c4a": "D4",
    "c4b": "D4",
}
#: relation label -> (document, chunk, subject, object)
RELATIONS = {
    "R1": ("D2", "c2a", "relonly", "keep"),
    "R2": ("D3", "c3a", "relkeep", "other"),
    "R3": ("D1", "c1a", "relkeep", "keep"),
}
THINGS = {
    "keep": ("active", None, None),
    "floor": ("provisional", None, None),
    "gone": ("provisional", None, None),
    "relonly": ("active", None, None),
    "relkeep": ("active", None, None),
    "ptr": ("active", None, None),
    "child": ("active", "ptr", None),
    "merged": ("merged", None, "gone"),
    "merged2": ("merged", None, "keep"),
    "other": ("active", None, None),
    "seed": ("active", None, None),
    "mint": ("active", None, None),
}
RETIRE = ("gone", "merged", "relonly", "mint")
#: the reference-plane rows with a concepts.seed audit row (an admin's seed)
SEEDS = ("seed",)
#: the reference-plane rows whose concepts.seed audit row is relate's own (km.claims.relate:_ACTOR): a document's mint
MINTS = ("mint",)


def vec(i: int) -> str:
    """A deterministic 1024-wide vector, distinct per ``i``."""
    head = [f"{((i * 37 + j * 11) % 97) / 97:.4f}" for j in range(8)]
    return "[" + ",".join(head + ["0.0100"] * 1016) + "]"


@dataclass
class Fx:
    """The ids of one seeded store (they differ per seed; the card's reads print counts only)."""

    seed: str
    doc: dict[str, str] = field(default_factory=dict)
    sha: dict[str, str] = field(default_factory=dict)
    body: dict[str, bytes] = field(default_factory=dict)
    chunk: dict[str, str] = field(default_factory=dict)
    fact: dict[str, str] = field(default_factory=dict)
    rel: dict[str, str] = field(default_factory=dict)
    thing: dict[str, str] = field(default_factory=dict)
    cluster: dict[str, str] = field(default_factory=dict)
    page: dict[str, str] = field(default_factory=dict)
    misc: dict[str, Any] = field(default_factory=dict)

    def u(self, label: str) -> str:
        return str(uuid.uuid5(NS, f"{self.seed}/{label}"))

    def h(self, label: str) -> str:
        return hashlib.sha256(f"{self.seed}/{label}".encode()).hexdigest()

    @property
    def removed_docs(self) -> list[str]:
        return [self.doc[d] for d in REMOVED]


def _x(conn: Connection, sql: str, **binds: Any) -> None:
    conn.execute(text(sql), binds)


def write_alias(conn: Connection, entity_id: str, alias: str) -> None:
    """One alias row through the PRODUCT's own alias statement (relate's writer), so that the card adds no alias
    writer of its own to the tree (the tree's writer pins count them)."""
    from km.claims.relate import _UPSERT_ALIAS_SQL

    conn.execute(
        _UPSERT_ALIAS_SQL,
        {
            "eid": entity_id,
            "alias": alias,
            "lang": "en",
            "translit": None,
            "translit_en": None,
            "pinyin": None,
            "key_fa": None,
            "translit_fa": None,
            "rv": "w11del-fixture",
        },
    )


def page_markdown(
    fx: Fx, facts: list[str], clusters: list[str], rels: list[str], pad: str = " "
) -> str:
    parts = [f"Synthetic sentence{pad}[[claim:{fx.fact[f]}]]." for f in facts]
    parts += [f"Synthetic grouped sentence{pad}[[c:{fx.cluster[c]}]]." for c in clusters]
    parts += [f"- synthetic relation line{pad}[[rel:{fx.rel[r]}]]" for r in rels]
    return "\n".join(parts) + "\n"


def add_revision(
    conn: Connection,
    fx: Fx,
    page: str,
    rev: int,
    facts: list[str],
    clusters: list[str],
    rels: list[str],
    *,
    publish: bool,
    pad: str = " ",
) -> None:
    _x(
        conn,
        "INSERT INTO km.page_revisions (page_id, rev, markdown, claim_set_hash, generator_version, contributing_claim_ids)"
        " VALUES (:p, :r, :m, :h, 'w11del-fixture', CAST(:c AS text[]))",
        p=fx.page[page],
        r=rev,
        m=page_markdown(fx, facts, clusters, rels, pad),
        h=fx.h(f"{page}/{rev}"),
        c=[fx.fact[f] for f in facts],
    )
    if publish:
        _x(
            conn,
            "UPDATE km.pages SET current_rev = :r, embedding = CAST(:v AS vector) WHERE page_id = :p",
            r=rev,
            p=fx.page[page],
            v=vec(900 + rev),
        )


def seed(
    conn: Connection, seed_word: str = "s1", source: Path | None = None, *, graph_rows: bool = True
) -> Fx:
    """Write the synthetic store. Every row is authored here; nothing is read from a corpus. ``source`` = the
    directory the originals lie in (their submitted path is recorded on each documents row, as intake does).
    ``graph_rows`` False leaves the tables of migrations 0081 .. 0088 empty (a personal store's state)."""
    fx = Fx(seed_word)
    attr = fx.u("attr")
    _x(
        conn,
        "INSERT INTO km.attributes (attribute_id, canonical_name, value_type) VALUES (:a, :n, 'text')",
        a=attr,
        n=f"w11del-fixture-{fx.h('attr')[:12]}",
    )
    for d in DOCS:
        fx.doc[d] = fx.u(f"doc/{d}")
        fx.body[d] = f"synthetic fixture document {d} of seed {seed_word}\n".encode()
        fx.sha[d] = hashlib.sha256(fx.body[d]).hexdigest()
    for d in DOCS:
        _x(
            conn,
            "INSERT INTO km.documents (doc_id, sha256, filename, ext, source_type, authority_tier, status, language, supersedes, meta)"
            " VALUES (:d, :s, :f, 'txt', 'other', 3, 'active', 'en', :sup, CAST(:m AS jsonb))",
            d=fx.doc[d],
            s=fx.sha[d],
            f=f"w11del-fixture-{d}.txt",
            sup=None,
            m=json.dumps(
                {"submit_path": str(source / "inbox" / f"w11del-fixture-{d}.txt")} if source else {}
            ),
        )
    # D5 points at both removed documents: it superseded D1 and was kept beside D2 (both pointers go NULL)
    _x(
        conn,
        "UPDATE km.documents SET supersedes = :o, version_kept_of = :k WHERE doc_id = :d",
        o=fx.doc["D1"],
        k=fx.doc["D2"],
        d=fx.doc["D5"],
    )
    # a held newer version of D4 (R-147-74): its documents row, an open item telling the admin, nothing else
    fx.misc["held_doc"], fx.misc["held_item"] = fx.u("doc/held"), fx.u("item/held")
    fx.body["held"] = f"synthetic fixture held version of seed {seed_word}\n".encode()
    fx.sha["held"] = hashlib.sha256(fx.body["held"]).hexdigest()
    _x(
        conn,
        "INSERT INTO km.documents (doc_id, sha256, filename, ext, source_type, authority_tier, status, language)"
        " VALUES (:d, :s, 'w11del-fixture-held.txt', 'txt', 'other', 3, 'intake', 'en')",
        d=fx.misc["held_doc"],
        s=fx.sha["held"],
    )
    _x(
        conn,
        "INSERT INTO km.review_items (item_id, kind, ref, status) VALUES (:i, 'supersession', CAST(:r AS jsonb), 'open')",
        i=fx.misc["held_item"],
        r=json.dumps({"new": fx.misc["held_doc"], "old": fx.doc["D4"]}),
    )
    _x(
        conn,
        "INSERT INTO km.doc_links (parent_doc_id, child_doc_id, link_kind) VALUES (:p, :c, 'attachment')",
        p=fx.doc["D1"],
        c=fx.doc["D1c"],
    )
    _x(conn, "INSERT INTO km.doc_regions (doc_id, status) VALUES (:d, 'active')", d=fx.doc["D1"])
    _x(conn, "INSERT INTO km.doc_regions (doc_id, status) VALUES (:d, 'active')", d=fx.doc["D3"])
    for i, (c, d) in enumerate(sorted(CHUNKS.items())):
        fx.chunk[c] = fx.u(f"chunk/{c}")
        _x(
            conn,
            "INSERT INTO km.chunks (chunk_id, doc_id, seq, text, char_start, char_end, language, embedding)"
            " VALUES (:c, :d, :q, :t, 0, 10, 'en', CAST(:v AS vector))",
            c=fx.chunk[c],
            d=fx.doc[d],
            q=i,
            t=f"synthetic passage {c}",
            v=vec(i + 1),
        )
    for name, (status, _parent, _merged) in THINGS.items():
        fx.thing[name] = fx.u(f"thing/{name}")
        _x(
            conn,
            "INSERT INTO km.entities (entity_id, canonical_name, entity_class, entity_type, status, description_embedding,"
            " identifiers) VALUES (:e, :n, CAST(:k AS km.plane), 'synthetic', :s, CAST(:v AS vector),"
            " jsonb_build_object('code', jsonb_build_array(CAST(:i AS text))))",
            i=f"W11-{fx.h(name)[:8]}",  # every real retirement clears these (R-1, the largest document)
            e=fx.thing[name],
            k="reference" if name in SEEDS + MINTS else "instance",
            n=f"w11del-fixture-{name}-{fx.h(name)[:8]}",
            s=status,
            v=vec(500 + len(fx.thing)),
        )
        write_alias(conn, fx.thing[name], f"w11del-fixture-{name}")
    for name, (_status, parent, merged) in THINGS.items():
        if parent or merged:
            _x(
                conn,
                "UPDATE km.entities SET parent_id = :p, merged_into = :m WHERE entity_id = :e",
                p=fx.thing[parent] if parent else None,
                m=fx.thing[merged] if merged else None,
                e=fx.thing[name],
            )
    for k, thing in (("K1", "keep"), ("K2", "gone")):
        fx.cluster[k] = fx.u(f"cluster/{k}")
        _x(
            conn,
            "INSERT INTO km.clusters (cluster_id, entity_id, attribute_id, norm_key, member_count) VALUES (:k, :e, :a, :n, 2)",
            k=fx.cluster[k],
            e=fx.thing[thing],
            a=attr,
            n=f"w11del-{k}",
        )
    for f, (d, c, thing, k) in FACTS.items():
        fx.fact[f] = fx.h(f"fact/{f}")
        _x(
            conn,
            "INSERT INTO km.claims (claim_id, doc_id, chunk_id, char_start, char_end, quote, entity_id, entity_surface,"
            " attribute_id, attribute_surface, value_type, value_raw, modality, source_type, authority_tier,"
            " source_confidence, extraction_conf, language, extractor_version, resolver_version, cluster_id)"
            " VALUES (:f, :d, :c, 0, 5, 'synthetic quote', :e, 'synthetic', :a, 'synthetic', 'text', 'synthetic',"
            " 'observation', 'other', 3, 'medium', 0.9, 'en', 'w11del-fixture', 'w11del-fixture', :k)",
            f=fx.fact[f],
            d=fx.doc[d],
            c=fx.chunk[c],
            e=fx.thing[thing],
            a=attr,
            k=fx.cluster[k] if k else None,
        )
    _x(
        conn,
        "UPDATE km.clusters SET primary_claim_id = :f WHERE cluster_id = :k",
        f=fx.fact["k1"],
        k=fx.cluster["K1"],
    )
    _x(
        conn,
        "UPDATE km.clusters SET primary_claim_id = :f WHERE cluster_id = :k",
        f=fx.fact["g1"],
        k=fx.cluster["K2"],
    )
    _x(
        conn,
        "UPDATE km.entities e SET claim_count = (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id) WHERE e.entity_id = ANY(CAST(:e AS uuid[]))",
        e=list(fx.thing.values()),
    )
    # a kept fact that a removed fact superseded by a person's word: the pointer is NULLed, the kept fact stays
    _x(
        conn,
        "UPDATE km.claims SET superseded_by = :n WHERE claim_id = :o",
        n=fx.fact["k2"],
        o=fx.fact["k5"],
    )
    # a kept fact superseded by ANOTHER KEPT fact: no removal may touch this pointer
    _x(
        conn,
        "UPDATE km.claims SET superseded_by = :n WHERE claim_id = :o",
        n=fx.fact["o2"],
        o=fx.fact["o1"],
    )
    for r, (d, c, s, o) in RELATIONS.items():
        fx.rel[r] = fx.u(f"rel/{r}")
        _x(
            conn,
            "INSERT INTO km.relations (relation_id, subj_id, predicate, obj_id, doc_id, chunk_id, quote, extraction_conf)"
            " VALUES (:r, :s, 'synthetic_link', :o, :d, :c, 'synthetic quote', 0.9)",
            r=fx.rel[r],
            s=fx.thing[s],
            o=fx.thing[o],
            d=fx.doc[d],
            c=fx.chunk[c],
        )
    for p, thing in (
        ("P_keep", "keep"),
        ("P_floor", "floor"),
        ("P_gone", "gone"),
        ("P_relkeep", "relkeep"),
        ("P_other", "other"),
        ("P_seed", "seed"),
        ("P_child", "child"),
    ):
        fx.page[p] = fx.u(f"page/{p}")
        _x(
            conn,
            "INSERT INTO km.pages (page_id, kind, entity_id, current_rev) VALUES (:p, 'entity', :e, 0)",
            p=fx.page[p],
            e=fx.thing[thing],
        )
    add_revision(conn, fx, "P_keep", 1, ["k1", "k3"], [], [], publish=False)
    add_revision(
        conn,
        fx,
        "P_keep",
        2,
        ["k1", "k2", "k3", "k4", "kc1", "d2k"],
        ["K1"],
        ["R3", "R1"],
        publish=True,
    )
    add_revision(conn, fx, "P_floor", 1, ["f1", "f2", "f3", "f4"], [], [], publish=True)
    add_revision(conn, fx, "P_gone", 1, ["g1", "g2", "g3"], ["K2"], [], publish=True)
    add_revision(conn, fx, "P_relkeep", 1, [], [], ["R3", "R2"], publish=True)
    add_revision(conn, fx, "P_other", 1, ["o1", "o2", "o3"], [], [], publish=True)
    add_revision(conn, fx, "P_seed", 1, [], [], [], publish=True)
    add_revision(conn, fx, "P_child", 1, ["ch1"], [], [], publish=True)
    # past answers, conversation sources (kept by ruling, R-147-72)
    trace, answer, conv = fx.u("trace"), fx.u("answer"), fx.u("conv")
    fx.misc.update(trace=trace, answer=answer, conv=conv)
    _x(
        conn,
        "INSERT INTO km.conversations (conversation_id, user_id, title) VALUES (:c, 'w11del-fixture', 'synthetic')",
        c=conv,
    )
    _x(
        conn,
        "INSERT INTO km.retrieval_traces (trace_id, user_id, query, query_language, router, stages, selected)"
        " VALUES (:t, 'w11del-fixture', 'synthetic question', 'en', '{}', '{}', CAST(:sel AS jsonb))",
        t=trace,
        sel=json.dumps({"chunks": [fx.chunk["c1a"], fx.chunk["c3a"]]}),
    )
    _x(
        conn,
        "INSERT INTO km.answers (answer_id, trace_id, markdown, composer_version, answer_language, citations)"
        " VALUES (:a, :t, 'synthetic answer [1][2]', 'w11del-fixture', 'en', CAST(:c AS jsonb))",
        a=answer,
        t=trace,
        c=json.dumps(
            [{"n": 1, "chunk_id": fx.chunk["c1a"]}, {"n": 2, "chunk_id": fx.chunk["c3a"]}]
        ),
    )
    _x(conn, "UPDATE km.retrieval_traces SET answer_id = :a WHERE trace_id = :t", a=answer, t=trace)
    for n, kind, ref, rev in (
        (1, "chunk", fx.chunk["c1a"], None),
        (2, "page", fx.page["P_gone"], 1),
        (3, "claim_row", fx.fact["g1"], None),
        (4, "chunk", fx.chunk["c3a"], None),
    ):
        _x(
            conn,
            "INSERT INTO km.conversation_sources (conversation_id, cite_n, kind, ref_id, rev) VALUES (:c, :n, :k, :r, :v)",
            c=conv,
            n=n,
            k=kind,
            r=ref,
            v=rev,
        )
    # audit rows that exist before the act (one names D1, one carries a quote: both are kept)
    for action, ref in (
        ("w11del.fixture.submit", {"doc_id": fx.doc["D1"]}),
        (
            "w11del.fixture.merge",
            {"relation_id": fx.rel["R1"], "quote": "a synthetic quote kept by ruling"},
        ),
        ("w11del.fixture.submit", {"doc_id": fx.doc["D4"]}),
        ("w11del.fixture.other", {"n": 3}),
        ("concepts.seed", {"entity_id": fx.thing["seed"]}),
    ):
        _x(
            conn,
            "INSERT INTO km.audit_log (actor, action, ref) VALUES ('w11del-fixture', :a, CAST(:r AS jsonb))",
            a=action,
            r=json.dumps(ref),
        )
    _x(
        conn,
        "INSERT INTO km.audit_log (actor, action, ref) VALUES ('relate-stage', 'concepts.seed', CAST(:r AS jsonb))",
        r=json.dumps({"entity_id": fx.thing["mint"]}),
    )
    # review items: three open ones a person would be asked to act on, one unrelated, one a person decided
    items = {
        "ri_gone": ("entity_provisional", {"entity_id": fx.thing["gone"]}, "open"),
        "ri_page": ("page_diff", {"page_id": fx.page["P_gone"], "claim_id": fx.fact["g1"]}, "open"),
        "ri_chunk": (
            "supersession",
            {"chunk_id": fx.chunk["c1a"], "claim_id": fx.fact["k2"]},
            "open",
        ),
        "ri_other": ("entity_provisional", {"entity_id": fx.thing["other"]}, "open"),
        "ri_seedpage": ("page_diff", {"page_id": fx.page["P_seed"], "rev": 1}, "open"),
        "ri_childpage": ("page_diff", {"page_id": fx.page["P_child"], "rev": 1}, "open"),
        "ri_decided": (
            "supersession",
            {"chunk_id": fx.chunk["c1b"], "claim_id": fx.fact["g2"]},
            "decided",
        ),
    }
    for label, (kind, ref, status) in items.items():
        fx.misc[label] = fx.u(f"item/{label}")
        _x(
            conn,
            "INSERT INTO km.review_items (item_id, kind, ref, status) VALUES (:i, CAST(:k AS km.review_kind), CAST(:r AS jsonb), :s)",
            i=fx.misc[label],
            k=kind,
            r=json.dumps(ref),
            s=status,
        )
    # tensions: a machine one with a removed pole, one a person touched, one unrelated
    for label, poles, status, by in (
        ("tn_machine", ["k1", "k3"], "open", None),
        ("tn_person", ["k2", "k4"], "acknowledged", "human:w11del-fixture"),
        ("tn_other", ["k3", "k5"], "open", None),
        ("tn_person_other", ["k4", "k5"], "acknowledged", "human:w11del-fixture"),
    ):
        fx.misc[label] = fx.u(f"tension/{label}")
        _x(
            conn,
            "INSERT INTO km.tensions (tension_id, ttype, entity_ids, pole_claims, dedupe_key, engine_rationale, status, resolved_by)"
            " VALUES (:t, 'hard', CAST(:e AS uuid[]), CAST(:p AS text[]), :k, 'synthetic rationale', CAST(:s AS km.tension_status), :b)",
            t=fx.misc[label],
            e=[fx.thing["keep"]],
            p=[fx.fact[x] for x in poles],
            k=fx.h(label),
            s=status,
            b=by,
        )
    # the documents' own rows: jobs, the usage ledger with stored bodies, sightings, passes, staged extractions
    for j, d in enumerate(("D1", "D1", "D2", "D1c", "D3")):
        job_id = conn.execute(
            text(
                "INSERT INTO km.jobs (stage, doc_id, status, payload) VALUES ('extract', :d, 'done', CAST(:p AS jsonb)) RETURNING job_id"
            ),
            {"d": fx.doc[d], "p": json.dumps({"n": j})},
        ).scalar_one()
        _x(
            conn,
            "INSERT INTO km.job_llm_usage (job_id, attempt, doc_id, stage, bodies) VALUES (:j, 1, :d, 'extract', CAST(:b AS jsonb))",
            j=job_id,
            d=fx.doc[d],
            b=json.dumps({"prompt": "synthetic prompt", "response": "synthetic response"}),
        )
    run = fx.u("run")
    for d, f, c in (("D1", "k1", "c1a"), ("D2", "d2k", "c2a"), ("D3", "k3", "c3a")):
        _x(
            conn,
            "INSERT INTO km.claim_sightings (run_id, assertion_key, pass_no, doc_id, exemplar_claim_id) VALUES (:r, :k, 1, :d, :f)",
            r=run,
            k=fx.h(f"ak/{f}"),
            d=fx.doc[d],
            f=fx.fact[f],
        )
        _x(
            conn,
            "INSERT INTO km.extraction_passes (run_id, doc_id, pass_no, citation_fail_rate, claims_emitted, claims_new) VALUES (:r, :d, 1, 0, 1, 1)",
            r=fx.u(f"run/{d}"),
            d=fx.doc[d],
        )
        _x(
            conn,
            "INSERT INTO km.chunk_extractions (chunk_id, doc_id, extractor_version, payload) VALUES (:c, :d, 'w11del-fixture', CAST(:p AS jsonb))",
            c=fx.chunk[c],
            d=fx.doc[d],
            # a real payload names its facts (R-1 leg B: the stored extraction of a document that stays)
            p=json.dumps(
                {"claims": [fx.fact[f] for f, row in sorted(FACTS.items()) if row[1] == c]}
            ),
        )
    for label, c, d in (("unfiled_removed", "c1a", "D1"), ("unfiled_kept", "c3a", "D3")):
        fx.misc[label] = fx.u(f"unfiled/{label}")
        _x(
            conn,
            "INSERT INTO km.entity_merge_unfiled (unfiled_id, producer, decision_path, surface, language, left_entity_id, right_entity_id, predicate, ref, chunk_id, doc_id)"
            " VALUES (:u, 'resolve', 'synthetic', 'synthetic', 'en', :l, :r, '{}', '{}', :c, :d)",
            u=fx.misc[label],
            l=fx.thing["keep"],
            r=fx.thing["other"],
            c=fx.chunk[c],
            d=fx.doc[d],
        )
    if graph_rows:
        seed_graph_rows(conn, fx)
    return fx


def seed_graph_rows(conn: Connection, fx: Fx) -> None:
    """One row or more in each table of migrations 0081 .. 0088 where a removal rule can bite, the recorder's
    queue, a usage row of ANOTHER document that quotes a removed fact id (it stays: REM-3 speaks of a removed
    document's bodies), and an open page-diff item of a touched page (a publishing rebuild closes it)."""
    c, t = fx.chunk, fx.thing
    for chunk, doc, thing in (("c1a", "D1", "keep"), ("c3a", "D3", "keep"), ("c4a", "D4", "other")):
        _x(
            conn,
            "INSERT INTO km.entity_mentions (chunk_id, surface, entity_id, doc_id, language, name_key, source)"
            " VALUES (:c, :s, :e, :d, 'en', :s, 'claim_subject')",
            c=c[chunk],
            s=f"w11del-fixture-{thing}",
            e=t[thing],
            d=fx.doc[doc],
        )
    for key, doc in (("k1", "D1"), ("k2", "D3")):
        _x(
            conn,
            "INSERT INTO km.graph_replay_log (run_id, kind, lookup_key, doc_id) VALUES (:r, 'parse', :k, :d)",
            r=f"w11del-{fx.seed}",
            k=fx.h(f"replay/{key}"),
            d=fx.doc[doc],
        )
    for thing in ("gone", "other"):
        _x(
            conn,
            "INSERT INTO km.admission_ledger (entity_id, name_key, language, verdict, cell, version, before_vector)"
            " VALUES (:e, :n, 'en', 'entity', 'en', 'w11del-fixture', CAST(:v AS vector))",
            e=t[thing],
            n=f"w11del-fixture-{thing}",
            v=vec(700),
        )
    for a, b, gen, chunks in (
        ("keep", "other", "g_loose", ["c1a"]),
        ("keep", "floor", "g_stem", ["c1b", "c3a"]),
        ("other", "child", "g_trgm", ["c4a"]),
    ):
        _x(
            conn,
            "INSERT INTO km.link_candidates (entity_a, entity_b, name_key_a, name_key_b, language_a, language_b, cell,"
            " generator, evidence, evidence_chunk_ids, evidence_hash) VALUES (:a, :b, 'w11del-a', 'w11del-b', 'en', 'en',"
            " 'en', :g, CAST(:ev AS jsonb), CAST(:c AS uuid[]), :h)",
            a=t[a],
            b=t[b],
            g=gen,
            ev=json.dumps({"chunk_ids": [c[x] for x in chunks]}),
            c=[c[x] for x in chunks],
            h=fx.h(f"cand/{gen}"),
        )
    for label, chunks in (("lost", ["c1a"]), ("kept", ["c4a"])):
        fx.misc[f"decision/{label}"] = conn.execute(
            text(
                "INSERT INTO km.link_decisions (entity_a, entity_b, name_key_a, name_key_b, language_a, language_b,"
                " cell, evidence, evidence_chunk_ids, evidence_hash, verdict, mode) VALUES (:a, :b, 'w11del-a',"
                " 'w11del-b', 'en', 'en', 'en', CAST(:ev AS jsonb), CAST(:c AS uuid[]), :h, 'different', 'shadow')"
                " RETURNING decision_id"
            ),
            {
                "a": t["keep"],
                "b": t["other"],
                "ev": json.dumps({"chunk_ids": [c[x] for x in chunks]}),
                "c": [c[x] for x in chunks],
                "h": fx.h(f"decision/{label}"),
            },
        ).scalar_one()
    for source, chunks in (("decision", ["c2a"]), ("person", ["c1a"]), ("veto", ["c4a"])):
        _x(
            conn,
            "INSERT INTO km.entity_distinct (name_key_a, name_key_b, language_a, language_b, cell, source,"
            " evidence_chunk_ids) VALUES (:a, 'w11del-b', 'en', 'en', 'en', :s, CAST(:c AS uuid[]))",
            a=f"w11del-{source}",
            s=source,
            c=[c[x] for x in chunks],
        )
    for label, chunks in (("gone", ["c1b"]), ("narrowed", ["c1a", "c3b"]), ("kept", ["c4a"])):
        _x(
            conn,
            "INSERT INTO km.property_links (entity_id, language_a, norm_surface_a, language_b, norm_surface_b,"
            " category_group, verdict, evidence_chunk_ids, actor) VALUES (:e, 'en', :l, 'en', 'w11del-b', 'synthetic',"
            " 'same', CAST(:c AS uuid[]), 'machine')",
            e=t["keep"],
            l=f"w11del-{label}",
            c=[c[x] for x in chunks],
        )
    _x(
        conn,
        "INSERT INTO km.conflict_acts (tension_id, act, evidence, cell, actor) VALUES (:t, 'M-1', CAST(:ev AS jsonb),"
        " 'en', 'machine')",
        t=fx.misc["tn_machine"],
        ev=json.dumps({"claims": [fx.fact["k1"], fx.fact["k3"]]}),
    )
    for label, doc in (("removed", "D1"), ("kept", "D3")):
        _x(
            conn,
            "INSERT INTO km.decide_records (site, question_id, question_sha256, state_sha256, subject_key,"
            " production_outcome, doc_sha256, state) VALUES ('w11del_fixture', :q, :h, :h, :q, 'synthetic', :sha,"
            " CAST(:st AS jsonb))",
            q=f"w11del-{fx.seed}-{label}",
            h=fx.h(f"decide/{label}"),
            sha=fx.sha[doc],
            st=json.dumps({"shown": "synthetic state"}),
        )
    job_id = conn.execute(
        text(
            "INSERT INTO km.jobs (stage, doc_id, status, payload) VALUES ('contradict', :d, 'done', '{}'::jsonb)"
            " RETURNING job_id"
        ),
        {"d": fx.doc["D4"]},
    ).scalar_one()
    _x(
        conn,
        "INSERT INTO km.job_llm_usage (job_id, attempt, doc_id, stage, bodies) VALUES (:j, 1, :d, 'contradict', CAST(:b AS jsonb))",
        j=job_id,
        d=fx.doc["D4"],
        b=json.dumps(
            {"prompt": f"synthetic prompt naming {fx.fact['g1']}", "response": "synthetic"}
        ),
    )
    # two machine verdicts that judged a removed fact (no ruling pins the table: all kept, or all gone)
    for n, pair in enumerate((("k1", "k3"), ("k2", "k4"))):
        _x(
            conn,
            "INSERT INTO km.semantic_verdicts (claim_ids, cross_doc, model, pair_key, prompt_version, verdict)"
            " VALUES (CAST(:c AS text[]), true, 'w11del-fixture', :k, 'w11del-fixture', 'compatible')",
            c=[fx.fact[x] for x in pair],
            k=fx.h(f"verdict/{n}"),
        )
    fx.misc["ri_pagediff"] = fx.u("item/ri_pagediff")
    _x(
        conn,
        "INSERT INTO km.review_items (item_id, kind, ref, status) VALUES (:i, 'page_diff', CAST(:r AS jsonb), 'open')",
        i=fx.misc["ri_pagediff"],
        r=json.dumps({"page_id": fx.page["P_keep"], "rev": 2}),
    )


def capture_path(derived: Path, fx: Fx, label: str) -> Path:
    return (
        derived
        / "runaway-capture"
        / "local-only"
        / CAPTURE_DAY
        / f"{fx.h('capture/' + label)[:24]}.json"
    )


def seed_files(root: Path, fx: Fx) -> dict[str, Path]:
    """The three trees of the synthetic store, under ``root``: source originals, the raw tree, the derived tree."""
    source, raw, derived = root / "source", root / "raw", root / "derived"
    for d in DOCS:
        sha = fx.sha[d]
        (source / "inbox").mkdir(parents=True, exist_ok=True)
        (source / "inbox" / f"w11del-fixture-{d}.txt").write_bytes(fx.body[d])
        (raw / sha[:2]).mkdir(parents=True, exist_ok=True)
        (raw / sha[:2] / f"{sha}.txt").write_bytes(fx.body[d])
        for sub, name in (
            ("canon", f"{sha}.txt"),
            ("canon", f"{sha}.spanmap.json"),
            ("pagetext", f"{sha}/p1.txt"),
            ("claimcapture", f"{sha[:2]}/{sha}.jsonl"),
        ):
            p = derived / sub / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"synthetic derived entry\n")
    (derived / "gateway-ledger" / "2026-12-12").mkdir(parents=True, exist_ok=True)
    (derived / "gateway-ledger" / "2026-12-12" / "ledger.jsonl").write_bytes(b"{}\n")
    # runaway captures: one whose record names a removed document, one of a kept document (D-2167 (2))
    for label in ("D1", "D3"):
        p = capture_path(derived, fx, label)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps({"doc_id": fx.doc[label], "request": "synthetic request body"}),
            encoding="utf-8",
        )
    # the held version: its original, and the system's intake copy (the hold's contract value "kept")
    (source / "inbox" / "w11del-fixture-held.txt").write_bytes(fx.body["held"])
    (raw / fx.sha["held"][:2]).mkdir(parents=True, exist_ok=True)
    (raw / fx.sha["held"][:2] / f"{fx.sha['held']}.txt").write_bytes(fx.body["held"])
    (root / "intake").mkdir(parents=True, exist_ok=True)
    return {"source": source, "raw": raw, "derived": derived, "intake": root / "intake"}


def reference_file_removal(roots: dict[str, Path], fx: Fx) -> None:
    """What a correct removal leaves on disk: the intake copy and every derived entry of the removed documents
    gone; the source originals never opened for writing (R-147-72, R-147-73)."""
    for d in REMOVED:
        sha = fx.sha[d]
        (roots["raw"] / sha[:2] / f"{sha}.txt").unlink()
        for p in sorted(roots["derived"].rglob(f"{sha}*"), reverse=True):
            if p.is_dir():
                for q in sorted(p.rglob("*"), reverse=True):
                    q.unlink()
                p.rmdir()
            elif p.exists():
                p.unlink()
        cap = capture_path(roots["derived"], fx, d)
        if cap.exists():
            cap.unlink()


def reference_removal_personal(conn: Connection, fx: Fx, *, audit_action: str) -> None:
    """THE PERSONAL KNOWN-GOOD (the card's reading of R-147-79, R-147-80, R-141b-5 and R-141b-17 on one store of a
    single-store schema): nothing derived from D1 and D2 (with D1c) remains; a thing left with no evidence is hard
    deleted with its pages and aliases; the tensions of a deleted fact go. The SHARED known-good is not written
    here: it is the product's own removal (w11del.realcore)."""
    d = fx.removed_docs
    facts = [fx.fact[f] for f, row in FACTS.items() if row[0] in REMOVED]
    rels = [fx.rel[r] for r, row in RELATIONS.items() if row[0] in REMOVED]
    chunks = [fx.chunk[c] for c, doc in CHUNKS.items() if doc in REMOVED]
    # the personal closure has no seed exemption (km.removal.rules_personal:retirement_set): the seed goes there
    retire = [fx.thing[t] for t in RETIRE + SEEDS]
    b: dict[str, Any] = {"d": d, "f": facts, "r": rels, "c": chunks, "e": retire}

    def x(sql: str) -> None:
        conn.execute(text(sql), b)

    x("DELETE FROM km.job_llm_usage WHERE doc_id = ANY(CAST(:d AS uuid[]))")
    x("DELETE FROM km.jobs WHERE doc_id = ANY(CAST(:d AS uuid[]))")
    x("DELETE FROM km.claim_sightings WHERE doc_id = ANY(CAST(:d AS uuid[]))")
    x("DELETE FROM km.extraction_passes WHERE doc_id = ANY(CAST(:d AS uuid[]))")
    x("DELETE FROM km.chunk_extractions WHERE doc_id = ANY(CAST(:d AS uuid[]))")
    x(
        "DELETE FROM km.entity_merge_unfiled WHERE doc_id = ANY(CAST(:d AS uuid[])) OR chunk_id = ANY(CAST(:c AS uuid[]))"
    )
    x("DELETE FROM km.semantic_verdicts WHERE claim_ids && CAST(:f AS text[])")
    x("DELETE FROM km.tensions WHERE pole_claims && CAST(:f AS text[])")
    x("UPDATE km.claims SET superseded_by = NULL WHERE superseded_by = ANY(CAST(:f AS text[]))")
    x(
        "UPDATE km.clusters SET primary_claim_id = NULL WHERE primary_claim_id = ANY(CAST(:f AS text[]))"
    )
    x("DELETE FROM km.claims WHERE doc_id = ANY(CAST(:d AS uuid[]))")
    x(
        "DELETE FROM km.clusters k WHERE NOT EXISTS (SELECT 1 FROM km.claims c WHERE c.cluster_id = k.cluster_id)"
    )
    conn.execute(
        text(
            "UPDATE km.clusters k SET member_count = (SELECT count(*) FROM km.claims c WHERE c.cluster_id = k.cluster_id),"
            " primary_claim_id = (SELECT min(c.claim_id) FROM km.claims c WHERE c.cluster_id = k.cluster_id)"
            " WHERE k.cluster_id = :k"
        ),
        {"k": fx.cluster["K1"]},
    )
    x("DELETE FROM km.relations WHERE doc_id = ANY(CAST(:d AS uuid[]))")
    x(
        "UPDATE km.entities e SET claim_count = (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id)"
        " WHERE e.claim_count <> (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id)"
    )
    for p in ("P_keep", "P_floor", "P_gone", "P_relkeep"):
        conn.execute(
            text("UPDATE km.pages SET current_rev = 0, embedding = NULL WHERE page_id = :p"),
            {"p": fx.page[p]},
        )
    named = d + facts + rels + chunks + retire + [fx.page["P_gone"], fx.page["P_seed"]]
    conn.execute(
        text(
            "DELETE FROM km.review_items WHERE EXISTS (SELECT 1 FROM unnest(CAST(:n AS text[])) x WHERE position(x IN CAST(ref AS text)) > 0)"
        ),
        {"n": named},
    )
    x(
        "DELETE FROM km.page_revisions WHERE page_id IN (SELECT page_id FROM km.pages WHERE entity_id = ANY(CAST(:e AS uuid[])))"
    )
    x("DELETE FROM km.pages WHERE entity_id = ANY(CAST(:e AS uuid[]))")
    x("DELETE FROM km.entity_aliases WHERE entity_id = ANY(CAST(:e AS uuid[]))")
    x("DELETE FROM km.clusters WHERE entity_id = ANY(CAST(:e AS uuid[]))")
    x(
        "DELETE FROM km.entities WHERE merged_into = ANY(CAST(:e AS uuid[])) AND entity_id = ANY(CAST(:e AS uuid[]))"
    )
    x("DELETE FROM km.entities WHERE entity_id = ANY(CAST(:e AS uuid[]))")
    x("DELETE FROM km.chunks WHERE doc_id = ANY(CAST(:d AS uuid[]))")
    x("DELETE FROM km.doc_regions WHERE doc_id = ANY(CAST(:d AS uuid[]))")
    x(
        "DELETE FROM km.doc_links WHERE parent_doc_id = ANY(CAST(:d AS uuid[])) OR child_doc_id = ANY(CAST(:d AS uuid[]))"
    )
    x("UPDATE km.documents SET supersedes = NULL WHERE supersedes = ANY(CAST(:d AS uuid[]))")
    x(
        "UPDATE km.documents SET version_kept_of = NULL WHERE version_kept_of = ANY(CAST(:d AS uuid[]))"
    )
    x("DELETE FROM km.documents WHERE doc_id = ANY(CAST(:d AS uuid[]))")
    for label in REMOVED:
        # the shape of src/km/pus/delete.py's row: ids and counts, no file hash
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES ('user:w11del-fixture', :a, CAST(:r AS jsonb))"
            ),
            {
                "a": audit_action,
                "r": json.dumps(
                    {
                        "doc_id": fx.doc[label],
                        "replaced_by": [],
                        "freed_bytes": 0,
                        "retired_entities": len(retire),
                        "regen_jobs": 0,
                        "counts": {"chunks": len(chunks), "claims": len(facts)},
                    }
                ),
            },
        )


def reference_rebuild(conn: Connection, fx: Fx, policy: str) -> None:
    """THE PAGE STAGE'S STAND-IN (no model is called in the proof): after the page jobs drain, the pages that can
    publish are back on a NEW revision that cites only what is there; the page below the floor and the page of the
    retired thing stay off (R-147-77); the rebuild jobs are done; a publishing rebuild machine-closes the open
    page-diff items of its page (src/km/synth/revision.py:auto_resolve_page_diffs)."""
    add_revision(conn, fx, "P_keep", 3, ["k3", "k4"], ["K1"], [], publish=True)
    add_revision(conn, fx, "P_relkeep", 2, [], [], ["R2"], publish=True)
    if policy == "shared":
        # lane L6 queues the rebuild of every STANDING judged subject (L-18): the seed's page is rebuilt too
        add_revision(conn, fx, "P_seed", 2, [], [], [], publish=True)
    conn.execute(
        text("UPDATE km.jobs SET status = 'done' WHERE stage = 'regen_pages' AND status = 'queued'")
    )
    if policy == "shared":
        conn.execute(
            text(
                "UPDATE km.review_items SET status = 'auto_resolved', decided_by = 'system:regen', decided_at = now()"
                " WHERE status = 'open' AND CAST(kind AS text) = 'page_diff' AND ref ->> 'page_id' = ANY(CAST(:p AS text[]))"
            ),
            {"p": [fx.page["P_keep"], fx.page["P_relkeep"], fx.page["P_seed"]]},
        )


def reference_resubmit(conn: Connection, fx: Fx) -> None:
    """The same files submitted again (R-147-71): new documents, new passage and fact ids."""
    attr = conn.execute(
        text(
            "SELECT attribute_id FROM km.attributes WHERE canonical_name LIKE 'w11del-fixture-%' LIMIT 1"
        )
    ).scalar_one()
    for label in REMOVED:
        new_doc, new_chunk = fx.u(f"doc2/{label}"), fx.u(f"chunk2/{label}")
        fx.misc[f"new_doc/{label}"] = new_doc
        _x(
            conn,
            "INSERT INTO km.documents (doc_id, sha256, filename, ext, source_type, authority_tier, status, language)"
            " VALUES (:d, :s, :f, 'txt', 'other', 3, 'active', 'en')",
            d=new_doc,
            s=fx.sha[label],
            f=f"w11del-fixture-{label}.txt",
        )
        _x(
            conn,
            "INSERT INTO km.chunks (chunk_id, doc_id, seq, text, char_start, char_end, language) VALUES (:c, :d, 0, 'synthetic passage again', 0, 10, 'en')",
            c=new_chunk,
            d=new_doc,
        )
        _x(
            conn,
            "INSERT INTO km.claims (claim_id, doc_id, chunk_id, char_start, char_end, quote, entity_id, entity_surface,"
            " attribute_id, attribute_surface, value_type, value_raw, modality, source_type, authority_tier,"
            " source_confidence, extraction_conf, language, extractor_version, resolver_version)"
            " VALUES (:f, :d, :c, 0, 5, 'synthetic quote', :e, 'synthetic', :a, 'synthetic', 'text', 'synthetic',"
            " 'observation', 'other', 3, 'medium', 0.9, 'en', 'w11del-fixture', 'w11del-fixture')",
            f=fx.h(f"fact2/{label}"),
            d=new_doc,
            c=new_chunk,
            e=fx.thing["keep"],
            a=attr,
        )
    _x(
        conn,
        "UPDATE km.entities e SET claim_count = (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id) WHERE e.entity_id = :e",
        e=fx.thing["keep"],
    )


def restore_resubmit_files(roots: dict[str, Path], fx: Fx) -> None:
    """A re-submission stores the system's intake copy again."""
    for d in REMOVED:
        sha = fx.sha[d]
        (roots["raw"] / sha[:2]).mkdir(parents=True, exist_ok=True)
        (roots["raw"] / sha[:2] / f"{sha}.txt").write_bytes(fx.body[d])


def reference_defect(conn: Connection, fx: Fx) -> None:
    """LEG B's KNOWN-WORSE: the facts and relations of D1 deleted by direct SQL, with NO page rule, no recompute
    and no retirement (today's teardown without the remedy; W-r1 section 5 leg B; R-139-13)."""
    b = {"d": [fx.doc["D1"]], "f": [fx.fact[f] for f, row in FACTS.items() if row[0] == "D1"]}
    for sql in (
        "DELETE FROM km.claim_sightings WHERE exemplar_claim_id = ANY(CAST(:f AS text[]))",
        "UPDATE km.claims SET superseded_by = NULL WHERE superseded_by = ANY(CAST(:f AS text[]))",
        "UPDATE km.clusters SET primary_claim_id = NULL WHERE primary_claim_id = ANY(CAST(:f AS text[]))",
        "DELETE FROM km.claims WHERE doc_id = ANY(CAST(:d AS uuid[]))",
        "DELETE FROM km.relations WHERE doc_id = ANY(CAST(:d AS uuid[]))",
    ):
        conn.execute(text(sql), b)


def reference_release(conn: Connection, fx: Fx, *, beside: bool) -> None:
    """A PERSON RELEASES THE HELD VERSION (R-147-70; lane DEL-5 is not built: the card's reading): its item is
    decided by a person, its row leaves the hold and its ingest runs (one passage, one fact). Kept beside the older
    version, its row names it (documents.version_kept_of, MG-8)."""
    held = fx.misc["held_doc"]
    _x(
        conn,
        "UPDATE km.review_items SET status = 'decided', decided_by = 'admin:w11del-fixture', decided_at = now()"
        " WHERE item_id = :i",
        i=fx.misc["held_item"],
    )
    _x(
        conn,
        "UPDATE km.documents SET status = 'active', version_kept_of = :o WHERE doc_id = :d",
        d=held,
        o=fx.doc["D4"] if beside else None,
    )
    attr = conn.execute(
        text(
            "SELECT attribute_id FROM km.attributes WHERE canonical_name LIKE 'w11del-fixture-%' LIMIT 1"
        )
    ).scalar_one()
    chunk = fx.u("chunk/held")
    _x(
        conn,
        "INSERT INTO km.chunks (chunk_id, doc_id, seq, text, char_start, char_end, language) VALUES (:c, :d, 0, 'synthetic held passage', 0, 10, 'en')",
        c=chunk,
        d=held,
    )
    _x(
        conn,
        "INSERT INTO km.claims (claim_id, doc_id, chunk_id, char_start, char_end, quote, entity_id, entity_surface,"
        " attribute_id, attribute_surface, value_type, value_raw, modality, source_type, authority_tier,"
        " source_confidence, extraction_conf, language, extractor_version, resolver_version)"
        " VALUES (:f, :d, :c, 0, 5, 'synthetic quote', :e, 'synthetic', :a, 'synthetic', 'text', 'synthetic',"
        " 'observation', 'other', 3, 'medium', 0.9, 'en', 'w11del-fixture', 'w11del-fixture')",
        f=fx.h("fact/held"),
        d=held,
        c=chunk,
        e=fx.thing["other"],
        a=attr,
    )
    _x(
        conn,
        "UPDATE km.entities e SET claim_count = (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id) WHERE e.entity_id = :e",
        e=fx.thing["other"],
    )
