#!/usr/bin/env python3
"""eval/tools/relate_census.py — the OI-1154 relate census and replay (session 146, owner R-146-49, R-146-50;
DESIGN-OI1154-1155 r1 section 3.T and section 7). READ ONLY, model-free, counts only.

    relate_census.py census [--expect-db km] [--out FILE]
    relate_census.py replay [--expect-db km] [--out FILE]

CAPPED SCOPE (BG.19; RV-CODE-OI1154 m9). The tool reads whole tables into memory (every entity, every claim of a live
entity, every staged payload): run it inside a capped user scope, e.g. ``systemd-run --user --scope -p MemoryMax=10G
-p MemorySwapMax=0 -p CPUQuota=200% <python> eval/tools/relate_census.py ...`` (the dry run of 2026-12-09 did).

GUARDS. One connection, ``BEGIN READ ONLY`` + ``SET LOCAL statement_timeout`` (MIG.12, MIG.06); ``current_database()``
must equal ``--expect-db`` (default ``km``; a clone is named explicitly) and ``transaction_read_only`` must be on, else
the tool refuses (rc 2) before reading anything. The DSN comes from ``KM_DATABASE_URL`` and is never printed. No model
call. The output carries ids of nothing: counts, decision paths and language codes only (INV.06, LANE.09).

``census`` — the deferred leg's close rows and the e-Smoke's standing lines:
  R1  live relate mints typed 'unknown' whose key has a TYPED record in the mint document's staged lists;
  R2  live relate-stage mints on a BAND outcome (recorded decision path mint, middle_band, two_high_llm) whose key
      (cleaned surface casefold + language) is a claim subject of their OWN document bound to exactly one other live
      entity;
  R2g the same on a GUARD verdict (homonym_divert, ann_uncorroborated, a veto, section_label_divert), by language;
  R3  self-loop relation rows (subj_id = obj_id);
  R4  documents with a done relate job and no documents.meta.relate.
  STANDING LINES (report-only, no threshold, R-146-46): summed over documents.meta.relate (indoc agree / disagree by
  path, bound by replaced path, guard_held by path, ambiguous, self_loop_same_entity, each by chunk language) and over
  the arm's audit rows (the band path and the over-guard path on lines of their own, by replaced path and language);
  beside them the bind population of DESIGN M3 (relate binds on in-document keys: the claims' entity or another).
  What follows a reading (design 3.T): a disagree share far above 1.15 % (604 of 52,477 on path resolve, 2026-12-06)
  or any ambiguous group is examined before e-Final (R-143-24, R-143-71); the lever is the stop.

``replay`` — the NEW deterministic steps of km.claims.relate over the stored payloads and claims (blocking stubbed out;
each mint's RECORDED decision path stands in for decide's outcome): (i) staged_type_index types R1's rows; (ii) the
in-document map + indoc_arm bind / hold / pass every live relate-stage mint under the override values false, true and
the list en, ru; (iii) same_key_self_loop rejects the same-key payload records (and the per-document rejects arm of
claims.relation_rejects is projected on the payloads, report-only).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import os
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from km.claims.decide import INDOC_CLAIM_SUBJECT_PATH, INDOC_OVER_GUARD_PATH
from km.claims.entity_lint import clean_mint_surface
from km.claims.relate import (
    INDOC_BAND_PATHS,
    INDOC_GUARD_HELD,
    INDOC_GUARD_PATHS,
    RELATE_META_KEY,
    VALID_PREDICATES,
    indoc_arm,
    indoc_claim_subject_map,
    indoc_subject_key,
    over_guard_applies,
    parse_indoc_over_guard,
    relation_rejects_alert,
    same_key_self_loop,
    staged_type_index,
)

RC_OK, RC_USAGE, RC_REFUSED = 0, 1, 2
TIMEOUT_S = 300
LIVE = ("active", "provisional")
RELATE_MINT_ACTIONS = ("relate.mint", "relate.mint_provisional")
CONCEPT_SEED_ACTION = "concepts.seed"
BIND_ACTIONS = ("resolver.bind", "resolver.hard_id_bind", "resolver.translit_bind")
#: The override values the replay runs (the owner's options of design 4.4: A, B, C).
OVER_GUARD_VALUES: tuple[tuple[str, Any], ...] = (
    ("false", False),
    ("true", True),
    ("en,ru", ["en", "ru"]),
)
#: design 3.T: today's disagree share on path resolve, the reference the standing line is read against.
DISAGREE_REFERENCE = "604 of 52,477 = 1.15 % on path resolve (2026-12-06)"


class Refused(RuntimeError):
    """A guard refused the run (wrong database, not read-only)."""


# ---------------------------------------------------------------------------------------------------------------------
# the read-only session
# ---------------------------------------------------------------------------------------------------------------------
@contextlib.contextmanager
def ro_session(expect_db: str, timeout_s: int = TIMEOUT_S) -> Iterator[Any]:
    """One psycopg connection inside BEGIN READ ONLY with a statement timeout; refuses unless current_database()
    equals ``expect_db`` and the transaction is read-only. ROLLBACK at exit. The DSN is never printed."""
    import psycopg

    assert 0 < timeout_s <= 300
    dsn = os.environ.get("KM_DATABASE_URL")
    if not dsn:
        raise Refused("KM_DATABASE_URL is not set")
    with psycopg.connect(dsn) as conn:
        conn.execute("BEGIN READ ONLY")
        conn.execute(f"SET LOCAL statement_timeout = '{int(timeout_s)}s'")
        check_session(conn, expect_db)
        try:
            yield conn
        finally:
            conn.execute("ROLLBACK")


def check_session(conn: Any, expect_db: str) -> None:
    db = conn.execute("SELECT current_database()").fetchone()[0]
    if db != expect_db:
        raise Refused(f"current_database() {db!r} != --expect-db {expect_db!r}")
    if conn.execute("SHOW transaction_read_only").fetchone()[0] != "on":
        raise Refused("the session is not read-only")


def _stream(
    conn: Any, name: str, sql: str, params: Any = None, itersize: int = 20000
) -> Iterator[tuple]:
    with conn.cursor(name=name) as cur:
        cur.itersize = itersize
        cur.execute(sql, params)
        yield from cur


# ---------------------------------------------------------------------------------------------------------------------
# the store, as the pure functions see it
# ---------------------------------------------------------------------------------------------------------------------
@dataclass
class Mint:
    action: str
    entity_id: str
    doc_id: str | None
    surface: str
    language: str
    decision_path: str


@dataclass
class Store:
    #: entity id -> (status, entity_type, merged_into)
    entities: dict[str, tuple[str, str, str | None]] = field(default_factory=dict)
    mints: list[Mint] = field(default_factory=list)
    #: doc id -> the in-document claim-subject map (km.claims.relate.indoc_claim_subject_map over live entities)
    subject_maps: dict[str, dict[tuple[str, str], frozenset]] = field(default_factory=dict)
    #: doc id -> km.claims.relate.staged_type_index of the document (mint documents only): the CODE under review
    type_indexes: dict[str, dict[str, str]] = field(default_factory=dict)
    #: doc id -> keys with ANY typed staged record, by this tool's own loop (P4 p07 / d04's rule): R1's definition,
    #: independent of the code, so replay (i) is not circular (mint documents only)
    typed_keys: dict[str, set[str]] = field(default_factory=dict)
    payload: Counter = field(default_factory=Counter)
    rejects_docs: Counter = field(default_factory=Counter)
    scalars: dict[str, int] = field(default_factory=dict)
    meta_records: list[dict] = field(default_factory=list)
    arm_rows: Counter = field(default_factory=Counter)
    binds: list[tuple[str, str | None, str, str, str]] = field(default_factory=list)


def is_live(store: Store, entity_id: str | None) -> bool:
    return entity_id is not None and store.entities.get(entity_id, ("gone", "", None))[0] in LIVE


def survivor(store: Store, entity_id: str | None, hops: int = 10) -> str | None:
    """Follow merged_into to the live survivor (r03's rule)."""
    cur = entity_id
    for _ in range(hops):
        rec = store.entities.get(cur or "")
        if rec is None or rec[0] != "merged" or not rec[2]:
            break
        cur = rec[2]
    return cur


def typed_keys_of(rows: list[tuple[str, int | None, list | None, list | None]]) -> set[str]:
    """P4 p07 / d04's existence rule, written here independently of km.claims.relate: the cleaned casefold keys that
    have at least one staged record whose type_guess is non-empty after strip and is not 'unknown'. PURE."""
    out: set[str] = set()
    for _cid, _seq, ents, _rels in rows:
        for e in ents or []:
            tg = e.get("type_guess")
            if isinstance(tg, str) and tg.strip() and tg.strip().casefold() != "unknown":
                out.add(clean_mint_surface(e.get("surface") or "").casefold())
    return out


def doc_staged_scan(
    rows: list[tuple[str, int | None, list | None, list | None]],
) -> tuple[dict[str, str], Counter]:
    """One document's staged rows ``(chunk_id, seq, entities, relations)`` -> (the CODE's type index, payload
    counts). PURE."""
    type_index = staged_type_index(
        [(cid, {"entities": ents or []}) for cid, _seq, ents, _rels in rows],
        {cid: seq for cid, seq, _e, _r in rows if seq is not None},
    )
    c: Counter = Counter()
    for _cid, _seq, _ents, rels in rows:
        for raw in rels or []:
            c["relations"] += 1
            valid = raw.get("predicate") in VALID_PREDICATES
            if not valid:
                c["invalid_predicate"] += 1
            subj = clean_mint_surface(raw.get("subj_surface") or "")
            obj = clean_mint_surface(raw.get("obj_surface") or "")
            if same_key_self_loop(subj, obj):
                c["same_key"] += 1
                c["same_key_valid_predicate" if valid else "same_key_invalid_predicate"] += 1
    return type_index, c


def read_store(conn: Any) -> Store:
    st = Store()
    for eid, status, etype, merged_into in _stream(
        conn,
        "ent",
        "SELECT entity_id::text, status, entity_type, merged_into::text FROM km.entities",
        None,
        50000,
    ):
        st.entities[eid] = (status, etype, merged_into)
    for action, eid, did, surface, lang, path in _stream(
        conn,
        "mints",
        "SELECT action, ref->>'entity_id', ref->>'doc_id', ref->>'surface', ref->>'language', ref->>'decision_path'"
        " FROM km.audit_log WHERE action = ANY(%s)",
        (list((*RELATE_MINT_ACTIONS, CONCEPT_SEED_ACTION)),),
    ):
        st.mints.append(Mint(action, eid, did, surface or "", lang or "", path or ""))
    rows_by_doc: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for did, surface, lang, eid in _stream(
        conn,
        "claims",
        "SELECT c.doc_id::text, c.entity_surface, c.language, c.entity_id::text FROM km.claims c"
        " JOIN km.entities e ON e.entity_id = c.entity_id AND e.status <> 'merged'",
        None,
        50000,
    ):
        rows_by_doc[did].append((surface, lang, eid))
    st.subject_maps = {did: indoc_claim_subject_map(rows) for did, rows in rows_by_doc.items()}
    del rows_by_doc
    mint_docs = {m.doc_id for m in st.mints if m.doc_id}
    current: str | None = None
    buf: list[tuple[str, int | None, list | None, list | None]] = []

    def _flush() -> None:
        if current is None:
            return
        index, counts = doc_staged_scan(buf)
        st.payload.update(counts)
        rec = {
            "invalid_predicate": counts["invalid_predicate"],
            "self_loop_same_surface": counts["same_key_valid_predicate"],
            "self_loop_same_entity": 0,
            "relations_seen": counts["relations"],
        }
        if relation_rejects_alert(rec) is not None:
            st.rejects_docs["fires"] += 1
        if counts["relations"]:
            st.rejects_docs["documents_with_relations"] += 1
        if current in mint_docs:
            st.type_indexes[current] = index
            st.typed_keys[current] = typed_keys_of(buf)

    for did, cid, seq, ents, rels in _stream(
        conn,
        "staged",
        "SELECT x.doc_id::text, x.chunk_id::text, c.seq, x.payload->'entities', x.payload->'relations'"
        " FROM km.chunk_extractions x LEFT JOIN km.chunks c ON c.chunk_id = x.chunk_id ORDER BY x.doc_id",
        None,
        2000,
    ):
        if did != current:
            _flush()
            current, buf = did, []
        buf.append((cid, seq, ents, rels))
    _flush()
    st.scalars["self_loop_rows"] = conn.execute(
        "SELECT count(*) FROM km.relations WHERE subj_id = obj_id"
    ).fetchone()[0]
    st.scalars["relation_rows"] = conn.execute("SELECT count(*) FROM km.relations").fetchone()[0]
    st.scalars["relate_done_documents"], st.scalars["relate_done_without_meta"] = conn.execute(
        "SELECT count(DISTINCT j.doc_id), count(DISTINCT j.doc_id) FILTER (WHERE NOT (d.meta ? %s))"
        " FROM km.jobs j JOIN km.documents d ON d.doc_id = j.doc_id WHERE j.stage = 'relate' AND j.status = 'done'",
        (RELATE_META_KEY,),
    ).fetchone()
    for (rec,) in _stream(
        conn,
        "meta",
        "SELECT meta->%s FROM km.documents WHERE meta ? %s",
        (RELATE_META_KEY, RELATE_META_KEY),
    ):
        st.meta_records.append(rec or {})
    for path, replaced, lang, n in conn.execute(
        "SELECT ref->>'decision_path', coalesce(ref->>'indoc_replaced_path', '?'), coalesce(ref->>'language', '?'),"
        " count(*) FROM km.audit_log WHERE action = 'resolver.bind' AND ref->>'decision_path' = ANY(%s)"
        " GROUP BY 1, 2, 3",
        ([INDOC_CLAIM_SUBJECT_PATH, INDOC_OVER_GUARD_PATH],),
    ).fetchall():
        st.arm_rows[(path, replaced, lang)] += n
    for eid, did, surface, lang, path in _stream(
        conn,
        "binds",
        "SELECT ref->>'entity_id', ref->>'doc_id', ref->>'surface', ref->>'language', coalesce(ref->>'decision_path',"
        " '?') FROM km.audit_log WHERE action = ANY(%s) AND coalesce(ref->>'producer', ref->>'source') = 'relate'",
        (list(BIND_ACTIONS),),
    ):
        if did and surface is not None:
            st.binds.append((eid, did, surface, lang or "", path))
    return st


# ---------------------------------------------------------------------------------------------------------------------
# readings (PURE over a Store)
# ---------------------------------------------------------------------------------------------------------------------
def _lang_group(language: str) -> str:
    return language if language in ("en", "ru", "zh", "fa") else "other"


def mint_subject(store: Store, m: Mint) -> tuple[str | None, int]:
    """(E, n): the one live entity OTHER than the mint itself that the mint document's claims bind the mint's key to
    (None when there is none or several), and how many there are. The mint is in the store; at relate time it was
    not, so it is left out."""
    if not m.doc_id:
        return None, 0
    hit = set(
        store.subject_maps.get(m.doc_id, {}).get(
            indoc_subject_key(m.surface, m.language), frozenset()
        )
    )
    hit.discard(m.entity_id)
    return (next(iter(hit)) if len(hit) == 1 else None), len(hit)


def r_counts(store: Store) -> dict[str, Any]:
    out: dict[str, Any] = {
        "R1": 0,
        "R2": 0,
        "R2g": 0,
        "R2g_by_language": Counter(),
        "R2_by_path": Counter(),
    }
    out["R2g_by_path"] = Counter()
    out["live_relate_stage_mints"] = 0
    for m in store.mints:
        if not is_live(store, m.entity_id):
            continue
        out["live_relate_stage_mints"] += 1
        etype = store.entities[m.entity_id][1]
        key = clean_mint_surface(m.surface).casefold()
        if (
            m.action in RELATE_MINT_ACTIONS
            and etype == "unknown"
            and m.doc_id
            and key in store.typed_keys.get(m.doc_id, set())
        ):
            out["R1"] += 1
        subject, _n = mint_subject(store, m)
        if subject is None:
            continue
        if m.decision_path in INDOC_BAND_PATHS:
            out["R2"] += 1
            out["R2_by_path"][m.decision_path] += 1
        elif m.decision_path in INDOC_GUARD_PATHS:
            out["R2g"] += 1
            out["R2g_by_path"][m.decision_path] += 1
            out["R2g_by_language"][_lang_group(m.language)] += 1
    out["R3"] = store.scalars.get("self_loop_rows", 0)
    out["R4"] = store.scalars.get("relate_done_without_meta", 0)
    return out


def replay_counts(store: Store) -> dict[str, Any]:
    out: dict[str, Any] = {}
    typed = untyped = 0
    for m in store.mints:
        if not (m.action in RELATE_MINT_ACTIONS and is_live(store, m.entity_id) and m.doc_id):
            continue
        if store.entities[m.entity_id][1] != "unknown":
            continue
        key = clean_mint_surface(m.surface).casefold()
        if key not in store.typed_keys.get(m.doc_id, set()):
            continue  # not an R1 row (R1 is the tool's own rule, typed_keys_of)
        if store.type_indexes.get(m.doc_id, {}).get(key):
            typed += 1  # the CODE's index gives the row a type
        else:
            untyped += 1
    out["type"] = {"R1_rows_typed": typed, "R1_rows_untyped": untyped}
    for label, raw in OVER_GUARD_VALUES:
        value, err = parse_indoc_over_guard(raw)
        assert err is None, err
        res: Counter = Counter()
        for m in store.mints:
            if not is_live(store, m.entity_id):
                continue
            subject, n = mint_subject(store, m)
            if n >= 2:
                res["ambiguous"] += 1
            outcome = indoc_arm(
                m.decision_path, subject is not None, over_guard_applies(value, m.language)
            )
            if outcome == INDOC_CLAIM_SUBJECT_PATH:
                res["bind_band"] += 1
            elif outcome == INDOC_OVER_GUARD_PATH:
                res["bind_over_guard"] += 1
                res[f"bind_over_guard:{m.decision_path}"] += 1
            elif outcome == INDOC_GUARD_HELD:
                res["held"] += 1
                res[f"held:{m.decision_path}"] += 1
            elif subject is not None:
                res[f"pass:{m.decision_path or '?'}"] += 1
        out[f"arm[{label}]"] = res
    out["payload"] = dict(store.payload)
    out["rejects_arm_projection"] = dict(store.rejects_docs)
    return out


def bind_population(store: Store) -> Counter:
    """DESIGN M3 / r03: relate's binds (distinct document, key, language, entity) on in-document one-entity keys —
    the claims' entity or another — by decision path."""
    seen: set[tuple] = set()
    c: Counter = Counter()
    for eid, did, surface, lang, path in store.binds:
        key = indoc_subject_key(surface, lang)
        if (did, key, eid) in seen:
            continue
        seen.add((did, key, eid))
        hit = {survivor(store, x) for x in store.subject_maps.get(did, {}).get(key, frozenset())}
        if len(hit) != 1:
            continue
        c[("same" if survivor(store, eid) in hit else "another", path)] += 1
    return c


def meta_sums(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """The standing lines' sums over documents.meta.relate records. PURE."""
    out: dict[str, Any] = {
        "documents": 0,
        "with_indoc": 0,
        "self_loop_same_entity": 0,
        "self_loop_same_surface": 0,
        "invalid_predicate": 0,
        "ambiguous": 0,
        "over_guard_values": Counter(),
        "over_guard_invalid": 0,
        "bind_invalid": 0,
    }
    for what in ("agree", "disagree", "bound_replaced", "guard_held"):
        out[what] = Counter()
    by_lang: dict[str, Counter] = defaultdict(Counter)
    for rec in records:
        out["documents"] += 1
        for k in ("self_loop_same_entity", "self_loop_same_surface", "invalid_predicate"):
            out[k] += int(rec.get(k, 0) or 0)
        out["bind_invalid"] += 1 if rec.get("indoc_bind_invalid") else 0
        ind = rec.get("indoc")
        if not isinstance(ind, Mapping):
            continue
        out["with_indoc"] += 1
        out["ambiguous"] += int(ind.get("ambiguous", 0) or 0)
        out["over_guard_values"][str(ind.get("over_guard"))] += 1
        out["over_guard_invalid"] += 1 if ind.get("over_guard_invalid") else 0
        for what in ("agree", "disagree", "bound_replaced", "guard_held"):
            for path, n in (ind.get(what) or {}).items():
                out[what][path] += int(n)
        for lang, counts in (ind.get("by_language") or {}).items():
            for what, n in (counts or {}).items():
                by_lang[_lang_group(lang)][what] += int(n)
    out["by_language"] = {k: dict(v) for k, v in sorted(by_lang.items())}
    return out


def _fmt(counter: Mapping[Any, Any]) -> str:
    if not counter:
        return "none"
    return ", ".join(f"{k} {v}" for k, v in sorted(counter.items(), key=lambda kv: str(kv[0])))


def _share(part: int, whole: int) -> str:
    return (
        f"{part} of {whole} = {100.0 * part / whole:.2f} %"
        if whole
        else f"{part} of 0 (no reading)"
    )


def census_lines(store: Store) -> list[str]:
    r = r_counts(store)
    lines = [
        "## close rows (DESIGN-OI1154-1155 r1 section 7)",
        f"R1  live relate mints typed 'unknown' with a typed staged record ......... {r['R1']}",
        f"R2  live relate-stage mints on a BAND outcome, in-document claim subject .. {r['R2']}"
        f"   ({_fmt(r['R2_by_path'])})",
        f"R2g the same on a GUARD verdict ........................................ {r['R2g']}"
        f"   ({_fmt(r['R2g_by_path'])}; by language {_fmt(r['R2g_by_language'])})",
        f"R3  self-loop relation rows .............................................. {r['R3']}"
        f"   (of {store.scalars.get('relation_rows', 0)} relation rows)",
        f"R4  documents with a done relate job and no documents.meta.relate ........ {r['R4']}"
        f"   (of {store.scalars.get('relate_done_documents', 0)} with a done relate job)",
        f"    live relate-stage mints {r['live_relate_stage_mints']}",
        "## standing lines (the e-Smoke read of the deferred leg; report-only, no threshold, R-146-46)",
    ]
    ms = meta_sums(store.meta_records)
    agree_r = int(ms["agree"].get("resolve", 0))
    disagree_r = int(ms["disagree"].get("resolve", 0))
    lines += [
        f"documents.meta.relate records {ms['documents']}; with the indoc block {ms['with_indoc']};"
        f" over_guard values {_fmt(ms['over_guard_values'])}; over_guard_invalid {ms['over_guard_invalid']};"
        f" indoc_bind_invalid {ms['bind_invalid']}",
        f"indoc agree by path ............ {_fmt(ms['agree'])}",
        f"indoc disagree by path ......... {_fmt(ms['disagree'])}",
        f"disagree share on path resolve . {_share(disagree_r, agree_r + disagree_r)}"
        f"   (reference {DISAGREE_REFERENCE})",
        f"bound by replaced path ......... {_fmt(ms['bound_replaced'])}",
        f"guard_held by path ............. {_fmt(ms['guard_held'])}",
        f"ambiguous ...................... {ms['ambiguous']}",
        f"self_loop_same_entity .......... {ms['self_loop_same_entity']}"
        f"   (self_loop_same_surface {ms['self_loop_same_surface']}; invalid_predicate {ms['invalid_predicate']})",
    ]
    for lang, counts in ms["by_language"].items():
        lines.append(f"   by chunk language {lang:<6} {_fmt(counts)}")
    band = Counter()
    over = Counter()
    for (path, replaced, lang), n in store.arm_rows.items():
        (band if path == INDOC_CLAIM_SUBJECT_PATH else over)[(replaced, _lang_group(lang))] += n
    lines += [
        f"arm audit rows, BAND path ({INDOC_CLAIM_SUBJECT_PATH}) ........ {sum(band.values())}"
        f"   by (replaced path, language): {_fmt(band)}",
        f"arm audit rows, OVER-GUARD path ({INDOC_OVER_GUARD_PATH}) ... {sum(over.values())}"
        f"   by (replaced path, language): {_fmt(over)}",
    ]
    pop = bind_population(store)
    same = sum(n for (cls, _p), n in pop.items() if cls == "same")
    another = sum(n for (cls, _p), n in pop.items() if cls == "another")
    lines += [
        "## beside them: relate's binds on in-document one-entity keys (distinct document, key, language, entity)",
        f"the claims' entity {same}: {_fmt({p: n for (c, p), n in pop.items() if c == 'same'})}",
        f"another entity     {another}: {_fmt({p: n for (c, p), n in pop.items() if c == 'another'})}",
    ]
    return lines


def replay_lines(store: Store) -> list[str]:
    rp = replay_counts(store)
    t = rp["type"]
    lines = [
        "## replay (i): staged_type_index over R1's rows",
        f"R1 rows typed {t['R1_rows_typed']}; untyped {t['R1_rows_untyped']}",
        "## replay (ii): indoc_arm over every live relate-stage mint, the recorded decision path standing in for"
        " decide",
    ]
    for label, _raw in OVER_GUARD_VALUES:
        res: Counter = rp[f"arm[{label}]"]
        held = {k.split(":", 1)[1]: v for k, v in res.items() if k.startswith("held:")}
        over = {k.split(":", 1)[1]: v for k, v in res.items() if k.startswith("bind_over_guard:")}
        lines.append(
            f"indoc_bind_over_guard = {label:<6} bind band {res['bind_band']}; bind over guard"
            f" {res['bind_over_guard']} ({_fmt(over)}); held {res['held']} ({_fmt(held)}); bound in all"
            f" {res['bind_band'] + res['bind_over_guard']}; ambiguous {res['ambiguous']}"
        )
    p = rp["payload"]
    rj = rp["rejects_arm_projection"]
    lines += [
        "## replay (iii): same_key_self_loop over the staged payload relations",
        f"payload relations {p.get('relations', 0)}; same-key records {p.get('same_key', 0)}"
        f" (rejected as self_loop_same_surface {p.get('same_key_valid_predicate', 0)}; already rejected as"
        f" invalid_predicate {p.get('same_key_invalid_predicate', 0)}); invalid_predicate {p.get('invalid_predicate', 0)}",
        f"claims.relation_rejects projected on the payloads (invalid predicate + same-key only; report-only):"
        f" {rj.get('fires', 0)} of {rj.get('documents_with_relations', 0)} documents with relations",
    ]
    return lines


# ---------------------------------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="relate_census.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("verb", choices=("census", "replay"))
    ap.add_argument("--expect-db", default="km")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    out_path = args.out.resolve() if args.out else None
    try:
        with ro_session(args.expect_db) as conn:
            server_time = conn.execute("SELECT now()").fetchone()[0]
            store = read_store(conn)
    except Refused as exc:
        print(f"relate_census: REFUSED: {exc}", file=sys.stderr)
        return RC_REFUSED
    head = [
        f"# relate_census {args.verb} — database {args.expect_db}; server time {server_time.isoformat()};"
        f" run {dt.datetime.now(dt.UTC).isoformat(timespec='seconds')}; READ ONLY; counts only",
    ]
    body = census_lines(store) if args.verb == "census" else replay_lines(store)
    text = "\n".join(head + body) + "\n"
    if out_path is not None:
        out_path.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return RC_OK


if __name__ == "__main__":
    raise SystemExit(main())
