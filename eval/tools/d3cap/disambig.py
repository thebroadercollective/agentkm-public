"""D3 (M-DISAMBIG): freeze the RECORDED production disambiguator candidate lists of today's store.

MEASURE-FIRST page 1 owes "a second arm on recorded production candidate lists". eval/tools/sw3_disambig_choice_probe.py
is NOT that source: it renders SYNTHETIC candidates. This tool reads the store's own records, READ ONLY (the engine's
every connection is a READ ONLY session and each transaction is asserted), and makes NO model call.

Population (one REPEATABLE READ snapshot):
  pick_bound              km.audit_log resolver.bind, decision_path two_high_llm: the disambiguator picked CANDIDATE k
                          (ref.llm_pick_index) and production bound it.
  pick_vetoed_accept      resolver.llm_accept_veto: picked k, refused by the LLM-accept guard (provisional + review).
  pick_vetoed_year        resolver.year_veto WITH an llm_pick_index: picked k, refused by the OI-156 year veto.
  pick_vetoed_designator  resolver.designator_veto WITH an llm_pick_index: picked k, refused by the OI-170 veto.
  new_or_unparsed         km.review_items entity_merge, decision_path llm_new (producer resolve): the reply was NEW, or
                          unparsed / empty / a non-member pick (all fall to NEW; the record does not separate them).
  relate_unasked          km.review_items entity_merge, decision_path two_high_llm, producer relate: >= 2 high-band
                          candidates that relate never sends to the disambiguator (no production answer exists).
Not separable from the record (stated limit): an llm_new outcome swallowed by AC-5 provisional dedup or a veto swallowed
by divert dedup is written as a provisional_dedup / divert_dedup bind without any LLM mark.

Per item, the state production rendered: the surface, the CONTEXT (the quote of the first staged claim with that surface
key; the bind ref carries no context, so it is RECONSTRUCTED from the claims of the recorded chunk and flagged:
``unique`` one matching claim, ``same_quote`` several with one quote, ``first_of_n`` several quotes (the lowest
char_start is taken), ``missing`` none), and the <= 5 candidates in the recorded order with TODAY's display row
(canonical_name, entity_type, description; ``entity_status`` / ``merged_into`` say when the row moved since the
decision). ``rendered_user`` is ``render_disambiguator_call``'s user message over that state, byte for byte.

    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m d3cap.disambig --out <run-root>/local-only/disambig-items.jsonl \
        --counts <run-root>/disambig-counts.json --expect-db km
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from d3cap.common import (
    CaptureRefused,
    assert_read_only,
    canonical,
    read_only_engine,
    require_local_only,
    sha256_file,
    sha256_text,
    write_jsonl,
)

CLASSES = (
    "pick_bound",
    "pick_vetoed_accept",
    "pick_vetoed_year",
    "pick_vetoed_designator",
    "new_or_unparsed",
    "relate_unasked",
)
_AUDIT_CLASS = {
    "resolver.llm_accept_veto": "pick_vetoed_accept",
    "resolver.year_veto": "pick_vetoed_year",
    "resolver.designator_veto": "pick_vetoed_designator",
}
CONTEXT_STATUSES = ("unique", "same_quote", "first_of_n", "missing")

AUDIT_SQL = """
SELECT id, ts, action, ref FROM km.audit_log
 WHERE (action = 'resolver.bind' AND ref->>'decision_path' = 'two_high_llm')
    OR action = 'resolver.llm_accept_veto'
    OR (action IN ('resolver.year_veto', 'resolver.designator_veto') AND ref->>'llm_pick_index' IS NOT NULL)
 ORDER BY id
"""
REVIEW_SQL = """
SELECT item_id, created_at, status, ref FROM km.review_items
 WHERE kind = 'entity_merge'
   AND ((ref->>'decision_path' = 'llm_new' AND ref->>'producer' = 'resolve')
        OR (ref->>'decision_path' = 'two_high_llm' AND ref->>'producer' = 'relate'))
 ORDER BY created_at, item_id
"""


def audit_class(action: str, ref: Mapping[str, Any]) -> str | None:
    """The class of one audit row, or None when the row is not a disambiguator outcome."""
    if action == "resolver.bind":
        return "pick_bound" if ref.get("decision_path") == "two_high_llm" else None
    cls = _AUDIT_CLASS.get(action)
    if cls is None:
        return None
    if cls != "pick_vetoed_accept" and ref.get("llm_pick_index") is None:
        return None  # a decide()-path veto: no model was asked
    return cls


def review_class(ref: Mapping[str, Any]) -> str | None:
    dp, prod = ref.get("decision_path"), ref.get("producer")
    if dp == "llm_new" and prod == "resolve":
        return "new_or_unparsed"
    if dp == "two_high_llm" and prod == "relate":
        return "relate_unasked"
    return None


def display_rows(
    candidates: Sequence[Mapping[str, Any]], entities: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The display rows ``resolve._disambiguate`` builds, in candidate order (a missing entity row renders its id and
    empty fields, as production does), plus TODAY's status of each row (not shown to a model)."""
    out = []
    for c in candidates:
        eid = str(c["entity_id"])
        row = entities.get(eid)
        out.append(
            {
                "entity_id": eid,
                "canonical_name": row["canonical_name"] if row else eid,
                "entity_type": (row["entity_type"] or "") if row else "",
                "description": (row["description"] or "") if row else "",
                "entity_status": row["status"] if row else "absent",
                "merged_into": row.get("merged_into") if row else None,
                "score": c.get("score"),
                "via": c.get("via"),
                "ann_cosine": c.get("ann_cosine"),
            }
        )
    return out


def reconstruct_context(
    surface: str, language: str | None, claims: Iterable[Mapping[str, Any]]
) -> tuple[str | None, str, int]:
    """The production context for ``surface``: the quote of the first staged claim of the recorded chunk whose
    CLEANED entity surface (``clean_mint_surface``) and language match. Returns (context, status, n matches)."""
    from km.claims.entity_lint import clean_mint_surface

    hits = [
        c
        for c in claims
        if clean_mint_surface(c["entity_surface"] or "") == surface
        and (language is None or c.get("language") == language)
    ]
    if not hits:
        return None, "missing", 0
    hits.sort(
        key=lambda c: (
            c.get("char_start") if c.get("char_start") is not None else 1 << 30,
            c["claim_id"],
        )
    )
    quotes = {c["quote"] for c in hits}
    if len(hits) == 1:
        status = "unique"
    elif len(quotes) == 1:
        status = "same_quote"
    else:
        status = "first_of_n"
    return hits[0]["quote"], status, len(hits)


def build_item(
    *,
    source: str,
    row_key: str,
    cls: str,
    ref: Mapping[str, Any],
    recorded_at: str,
    review_status: str | None,
    entities: Mapping[str, Mapping[str, Any]],
    chunk_claims: Mapping[str, list[Mapping[str, Any]]],
    docs: Mapping[str, Mapping[str, Any]],
    max_candidates: int,
) -> dict[str, Any]:
    from km.claims.resolve import render_disambiguator_call

    surface = str(ref.get("surface") or "")
    language = ref.get("language")
    cands = list(ref.get("candidates") or [])[:max_candidates]
    disp = display_rows(cands, entities)
    chunk = str(ref.get("chunk_id") or "")
    context, cstatus, n_match = reconstruct_context(surface, language, chunk_claims.get(chunk, []))
    rendered = (
        render_disambiguator_call(surface, context, disp)[1]["content"]
        if context is not None and disp
        else None
    )
    pick = ref.get("llm_pick_index")
    doc = docs.get(str(ref.get("doc_id") or ""), {})
    return {
        "id": sha256_text(f"{source}|{row_key}")[:24],
        "source": source,
        "row_key": row_key,
        "class": cls,
        "recorded_at": recorded_at,
        "review_status": review_status,
        "resolver_version": ref.get("resolver_version"),
        "surface": surface,
        "language": language,
        "doc_id": ref.get("doc_id"),
        "chunk_id": ref.get("chunk_id"),
        "doc_status": doc.get("status"),
        "source_type": doc.get("source_type"),
        "doc_language": doc.get("language"),
        "context": context,
        "context_status": cstatus,
        "context_matches": n_match,
        "candidate_count_recorded": ref.get("candidate_count", len(ref.get("candidates") or [])),
        "candidates": disp,
        "production_answer": (
            f"CANDIDATE {int(pick)}"
            if pick is not None
            else ("NEW" if cls == "new_or_unparsed" else None)
        ),
        "production_pick_index": pick,
        "target_entity_id": ref.get("entity_id") or ref.get("left_entity_id"),
        "veto_reason": ref.get("veto_reason"),
        "rendered_user": rendered,
    }


def counts_of(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts only (the tracked record): by class, context status, candidate count, doc status, source type,
    language, and how many candidate rows moved since the decision."""
    c: dict[str, Any] = {}
    c["items"] = len(items)
    c["by_class"] = dict(collections.Counter(i["class"] for i in items))
    c["by_context_status"] = dict(collections.Counter(i["context_status"] for i in items))
    c["by_class_context_status"] = dict(
        collections.Counter(f"{i['class']}/{i['context_status']}" for i in items)
    )
    c["by_candidate_n"] = dict(collections.Counter(str(len(i["candidates"])) for i in items))
    c["by_doc_status"] = dict(collections.Counter(str(i["doc_status"]) for i in items))
    c["by_source_type"] = dict(collections.Counter(str(i["source_type"]) for i in items))
    c["by_language"] = dict(collections.Counter(str(i["language"]) for i in items))
    moved = collections.Counter(d["entity_status"] for i in items for d in i["candidates"])
    c["candidate_rows_by_entity_status_today"] = dict(moved)
    c["items_with_a_moved_candidate"] = sum(
        1
        for i in items
        if any(d["entity_status"] not in ("active", "provisional") for d in i["candidates"])
    )
    c["items_renderable"] = sum(1 for i in items if i["rendered_user"] is not None)
    c["pick_index_outside_list"] = sum(
        1
        for i in items
        if i["production_pick_index"] is not None
        and not (1 <= int(i["production_pick_index"]) <= len(i["candidates"]))
    )
    return c


def _batched(seq: Sequence[str], n: int) -> Iterable[list[str]]:
    for i in range(0, len(seq), n):
        yield list(seq[i : i + n])


def capture(
    engine, expect_db: str, max_candidates: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:  # pragma: no cover - live
    from sqlalchemy import text

    t0 = time.perf_counter()
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        assert_read_only(conn, expect_db)
        audit = conn.execute(text(AUDIT_SQL)).all()
        review = conn.execute(text(REVIEW_SQL)).all()
        rows: list[tuple[str, str, str, dict, str, str | None]] = []
        for rid, ts, action, ref in audit:
            cls = audit_class(action, ref)
            if cls is not None:
                rows.append(("audit_log", str(rid), cls, ref, ts.isoformat(), None))
        for iid, ts, status, ref in review:
            cls = review_class(ref)
            if cls is not None:
                rows.append(("review_items", str(iid), cls, ref, ts.isoformat(), status))
        eids = sorted(
            {
                str(c["entity_id"])
                for r in rows
                for c in (r[3].get("candidates") or [])[:max_candidates]
            }
        )
        chunks = sorted({str(r[3]["chunk_id"]) for r in rows if r[3].get("chunk_id")})
        doc_ids = sorted({str(r[3]["doc_id"]) for r in rows if r[3].get("doc_id")})
        entities: dict[str, dict[str, Any]] = {}
        q_ent = text(
            "SELECT entity_id::text, canonical_name, entity_type, description, status, merged_into::text"
            " FROM km.entities WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
        )
        for b in _batched(eids, 5000):
            for r in conn.execute(q_ent, {"ids": b}).mappings():
                entities[r["entity_id"]] = dict(r)
        chunk_claims: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        q_cl = text(
            "SELECT claim_id, chunk_id::text AS chunk_id, char_start, entity_surface, language, quote"
            " FROM km.claims WHERE chunk_id = ANY(CAST(:ids AS uuid[]))"
        )
        for b in _batched(chunks, 2000):
            for r in conn.execute(q_cl, {"ids": b}).mappings():
                chunk_claims[r["chunk_id"]].append(dict(r))
        docs: dict[str, dict[str, Any]] = {}
        q_doc = text(
            "SELECT doc_id::text, status, source_type::text, language FROM km.documents"
            " WHERE doc_id = ANY(CAST(:ids AS uuid[]))"
        )
        for b in _batched(doc_ids, 5000):
            for r in conn.execute(q_doc, {"ids": b}).mappings():
                docs[r["doc_id"]] = dict(r)
        snap = conn.execute(text("SELECT now()")).scalar_one().isoformat()
        assert_read_only(conn, expect_db)
        conn.rollback()
    read_s = time.perf_counter() - t0
    items = [
        build_item(
            source=src,
            row_key=key,
            cls=cls,
            ref=ref,
            recorded_at=ts,
            review_status=st,
            entities=entities,
            chunk_claims=chunk_claims,
            docs=docs,
            max_candidates=max_candidates,
        )
        for src, key, cls, ref, ts, st in rows
    ]
    meta = {
        "snapshot_at": snap,
        "read_s": round(read_s, 1),
        "build_s": round(time.perf_counter() - t0 - read_s, 1),
        "audit_rows_read": len(audit),
        "review_rows_read": len(review),
        "entities_read": len(entities),
        "chunks_read": len(chunk_claims),
        "documents_read": len(docs),
    }
    return items, meta


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - live
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--out", type=Path, required=True, help="items JSONL, under a local-only/ directory"
    )
    ap.add_argument("--counts", type=Path, required=True, help="counts-only JSON (tracked)")
    ap.add_argument("--expect-db", required=True)
    a = ap.parse_args(argv)
    try:
        out = require_local_only(a.out, "--out")
        if "local-only" in a.counts.resolve().parts:
            raise CaptureRefused("--counts is the tracked counts file: keep it outside local-only/")
        if out.exists():
            raise CaptureRefused(f"{out} exists: a capture is written once")
        from km.claims.resolve import load_disambiguator_prompt
        from km.common.config import cfg_value, load_config

        cfg = load_config()
        max_c = int(cfg_value(cfg.toml, "resolution.disambiguation_max_candidates"))
        items, meta = capture(read_only_engine(), a.expect_db, max_c)
    except CaptureRefused as exc:
        print(f"d3cap.disambig: REFUSED: {exc}", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    write_jsonl(out, items)
    counts = {
        "tool": "d3cap.disambig",
        "expect_db": a.expect_db,
        "max_candidates": max_c,
        "prompt_sha256": sha256_text(load_disambiguator_prompt()),
        **meta,
        **counts_of(items),
        "items_sha256": sha256_file(out),
    }
    a.counts.parent.mkdir(parents=True, exist_ok=True)
    a.counts.write_text(json.dumps(counts, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(canonical({k: counts[k] for k in ("items", "by_class", "read_s", "items_sha256")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
