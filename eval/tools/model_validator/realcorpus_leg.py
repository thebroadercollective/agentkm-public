"""E6 Tier 2 — the real-corpus leg (Task 7, design §2.4).

The W2 extraction suite is synthetic. This leg is the only Tier-2 reading taken on REAL
documents: the 197 Fable-silver chunks of leg 2 (`eval/silver/fable-real/`), re-extracted
through the production path and matched against Fable's reading of the same chunks with
the leg-2 matcher itself (`fable_silver_leg2_pipeline.match_rows`) — one matcher, so the
arm's recall cannot drift from the number the pack was built to produce.

Two mechanics are load-bearing and easy to get wrong:

* **Real canon, real offsets `[N-1]`.** `extract_chunks` grounds every claim of a batch
  against ONE ``canon_text`` at ``chunk.char_start + local``. These chunks are slices of
  real documents, so the canon is the document's own
  ``/srv/km/derived/canon/<sha256>.txt`` and a batch may only contain chunks of the SAME
  document. ``sample-chunks.jsonl`` carries no offsets `[M9]`, so they are read from
  ``km.chunks`` by ``chunk_id = ANY(:ids)`` — index-backed, ``statement_timeout``-bounded,
  read-only (OI-201). Batching chunks from different documents, or synthesising a canon
  from the chunk texts, would make grounding fail for everything after the first chunk
  and the leg would silently measure the harness.
* **The session-60 49.8 % is NOT COMPARABLE `[m6]`.** That number came from the
  saturation store — k extraction passes with vote counting. This leg extracts ONCE. The
  context string saying so is written into ``realcorpus.json`` so the scorecard reader
  cannot pick the two numbers up as a delta; the only valid comparison is candidate arm
  vs incumbent arm on THIS leg, same day.
* **The silver is ``silver-final.jsonl`` `[M9]`** — the FROZEN E5 leg-2 product (1,368
  facts), not the intermediate ``silver-labels.jsonl`` (1,293). Scoring the intermediate
  would measure the arm against a denominator the pack itself superseded, and
  ``--silver`` stays overridable only so a future pack can be pointed at without a code
  change. ``excluded-disputed.jsonl`` (11 rows) is outside BOTH files by construction —
  the dispute rule (D-IMPL-226 / `[M6]`) resolves disagreements by EXCLUSION, so those
  rows are in no denominator anywhere and no run may re-admit them.
* **An errored batch removes its chunks from the denominator `[M10]`.** A batch whose
  model call failed produced no claims, so every silver fact of its chunks would be scored
  as a miss and the recall would report a model failure as a reading. Those chunks are
  reported as ``chunks_errored`` and their facts leave ``n_facts``, with both counts
  stated — a shrinking denominator is only honest while it is visible.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from extract_engines import configured_extract_aliases
from fable_silver_leg2_pipeline import match_rows

from km.common.spanmap import read_canon_file
from model_validator import REPO_ROOT
from model_validator.arms import load_arm, stamp
from model_validator.common import (
    TRUST_REAL,
    RunPaths,
    extract_batch,
    open_raw_log,
    read_jsonl,
    self_load,
    unresolved_units,
    utc_now,
    write_json,
)

__all__ = [
    "CANON_DIR",
    "CLAIMS_HEADER",
    "MATCHED_FILE",
    "MATCHED_HEADER",
    "SILVER_FILE",
    "SILVER_REAL",
    "Batch",
    "build_batches",
    "claim_rows",
    "fetch_offsets",
    "match_vector",
    "run",
]

SILVER_REAL = REPO_ROOT / "eval" / "silver" / "fable-real"
CANON_DIR = Path("/srv/km/derived/canon")

#: The FROZEN E5 leg-2 silver `M9`: 1,368 facts (+ relations + tension candidates, which the
#: fact filter drops). ``silver-labels.jsonl`` is the pre-pass-3 intermediate (1,293 facts)
#: and is NOT the product; ``excluded-disputed.jsonl`` is outside both by the dispute rule.
SILVER_FILE = "silver-final.jsonl"

#: Production's ``[extraction].batch_chunks_max``. Not a knob here: the leg is a
#: regression reading against production behaviour, and batch size changes it.
BATCH_CHUNKS = 4

#: The session-60 headline, and why it is not a baseline for this leg.
SESSION60_CONTEXT = {
    "session-60 49.8 %": (
        "NOT COMPARABLE — that run read the saturation store (k passes, votes); "
        "this leg extracts once"
    )
}

#: Row 0 of ``realcorpus-claims.jsonl`` `m6`. The offsets in this file are CANONICAL
#: document offsets carried straight off the staged claim, and the quotes are the staged
#: (typography-normalized canon) text — not raw-file bytes. Anyone resolving these against
#: ``/srv/km/raw`` instead of ``/srv/km/derived/canon`` gets the wrong span, so the file
#: says so in its own first line rather than only in a docstring nobody opens.
CLAIMS_HEADER = {
    "_header": True,
    "kind": "e6-tier2-realcorpus-claims",
    "trust_label": TRUST_REAL,
    "note": (
        "quote/char_start/char_end are STAGED CANONICAL values: offsets index "
        "/srv/km/derived/canon/<sha256>.txt (the chunk base is already added, "
        "km/claims/types.py:37) and the quote is the canon's typography-normalized text, "
        "never the raw file's bytes"
    ),
}

#: The per-fact match vector `[X10]`. NAMED HERE and echoed into `realcorpus.json` as
#: `matched_path`: the consumer (`ceiling_probe realcorpus`) reads the KEY, so the file can be
#: renamed without a second source of truth for its name.
MATCHED_FILE = "realcorpus-matched.jsonl"

#: Row 0 of that file. Says what the rows ARE and what they are FOR, in the file itself: a
#: bootstrap that resampled the wrong unit (facts instead of chunks) would silently understate
#: the floor's SE, because a chunk's facts are not independent of one another.
MATCHED_HEADER = {
    "_header": True,
    "kind": "e6-tier2-realcorpus-matched",
    "trust_label": TRUST_REAL,
    "note": (
        "one row per SCORED silver fact, in silver order: fact_id, chunk_id, language, "
        "matched, claim_id (the realcorpus-claims.jsonl row that matched, or null). Written "
        "so the floor recall's SE can be BOOTSTRAPPED OVER CHUNKS offline — resample chunks, "
        "not facts: facts within a chunk share a passage and are not independent"
    ),
}

_OFFSETS_SQL = (
    "SELECT chunk_id, char_start, char_end, kind, language "
    "FROM km.chunks WHERE chunk_id = ANY(:ids)"
)


@dataclass(frozen=True)
class Batch:
    """≤4 chunks of ONE document plus that document's canonical text."""

    sha256: str
    canon: str
    chunks: list[dict]

    @property
    def batch_id(self) -> str:
        return f"{self.sha256[:12]}:{self.chunks[0]['item_id']}"


def fetch_offsets(engine: Any, chunk_ids: list[str], *, timeout_ms: int = 15000) -> dict[str, dict]:
    """``chunk_id -> {char_start, char_end, kind, language}`` from the DEV ``km`` DB.

    Read-only and BOUNDED (OI-201: read-only is not the safety property, cost is): one
    PK-indexed ``= ANY`` over ≤197 ids under a ``SET LOCAL statement_timeout``, inside a
    transaction that is rolled back. Nothing here aggregates or orders a vector column.
    """
    from sqlalchemy import text

    with engine.connect() as conn:
        conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
        rows = conn.execute(text(_OFFSETS_SQL), {"ids": list(chunk_ids)}).mappings().all()
        conn.rollback()
    return {
        str(r["chunk_id"]): {
            "char_start": int(r["char_start"]),
            "char_end": int(r["char_end"]),
            "kind": r["kind"],
            "language": r["language"],
        }
        for r in rows
    }


def build_batches(
    sample: list[dict], offsets: dict[str, dict], *, canon_dir: Path = CANON_DIR
) -> tuple[list[Batch], list[dict]]:
    """``(batches, unusable)`` — chunks grouped by document, ≤``BATCH_CHUNKS`` per batch.

    A chunk with no ``km.chunks`` row (re-ingest moved it) or whose document canon is
    missing is UNUSABLE and named: extracting it with a fabricated offset would ground
    every claim against the wrong span, and a silently dropped chunk would inflate recall
    by shrinking the denominator — so the caller reports both counts.
    """
    by_doc: dict[str, list[dict]] = {}
    unusable: list[dict] = []
    canon_cache: dict[str, str | None] = {}
    for row in sample:
        cid = str(row["chunk_id"])
        off = offsets.get(cid)
        if off is None:
            unusable.append({"chunk_id": cid, "why": "no km.chunks row"})
            continue
        sha = str(row["sha256"])
        if sha not in canon_cache:
            path = canon_dir / f"{sha}.txt"
            canon_cache[sha] = read_canon_file(path) if path.exists() else None  # OI-641
        if canon_cache[sha] is None:
            unusable.append({"chunk_id": cid, "why": f"no canon {sha}.txt"})
            continue
        chunk = {
            "id": cid,  # [F1] a STRING: extract_chunks keys its envelope by c["id"]
            "chunk_id": uuid.UUID(cid),
            "item_id": cid,
            "language": row.get("language") or off["language"] or "en",
            "section": row.get("section_path") or "",
            "text": row["text"],
            "char_start": off["char_start"],
            "char_end": off["char_end"],
            "kind": row.get("chunk_kind") or off["kind"] or "text",
            "seq": 0,
            "token_count": None,
            "_doc_id": row.get("doc_id"),
            "_sha256": sha,
            "_source_type": row.get("source_type"),
        }
        by_doc.setdefault(sha, []).append(chunk)

    batches: list[Batch] = []
    for sha in sorted(by_doc):
        chunks = by_doc[sha]
        canon = canon_cache[sha] or ""
        for i in range(0, len(chunks), BATCH_CHUNKS):
            batches.append(Batch(sha256=sha, canon=canon, chunks=chunks[i : i + BATCH_CHUNKS]))
    return batches, unusable


def _pack_label(pack: Path) -> str:
    """Repo-relative when the pack is in the repo (the real one is), else absolute."""
    try:
        return str(pack.relative_to(REPO_ROOT))
    except ValueError:
        return str(pack)


def _claim_id(chunk_id: str, claim: dict) -> str:
    """The claim's id: production's own where the staged claim carries one.

    `_stage_claim` mints ``claim_id`` with `km.claims.claim_id` over the owning chunk, the
    canonical span and the identifying fields (extract.py:1468-1478), which is exactly the
    id the committed ``pipeline-claims.jsonl`` rows carry — so reusing it makes the two
    files directly comparable. The local sha256 is only the fallback for a staged shape
    without one (a stubbed extractor in tests); it keeps the row stable across a resume.
    """
    existing = claim.get("claim_id")
    if existing:
        return str(existing)
    basis = "|".join(
        [
            chunk_id,
            str(claim.get("entity_surface") or ""),
            str(claim.get("attribute_surface") or ""),
            str(claim.get("value_raw") or ""),
            str(claim.get("quote") or ""),
        ]
    )
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def claim_rows(chunk: dict, claims: list[dict]) -> list[dict]:
    """Staged claims -> the ``pipeline-claims.jsonl`` row shape `match_rows` reads.

    `extract_batch` returns FLAT staged claims (``asdict(StagedClaim)``, types.py:33 —
    ``entity_surface`` / ``attribute_surface`` / ``value_raw`` / ``quote`` / ``modality``
    / ``polarity`` / ``char_start`` / ``char_end`` at the top level), NOT the nested
    ``span: {quote, …}`` schema shape the model emits, so this maps flat to flat.

    ``char_start``/``char_end`` are carried in addition to the committed pack's nine
    fields: they are CANONICAL offsets (the chunk base is already added, types.py:37) and
    without them a row in this file could not be resolved back to the document text —
    provenance is not an optional column.
    """
    cid = str(chunk["chunk_id"])
    return [
        {
            "claim_id": _claim_id(cid, c),
            "doc_id": chunk.get("_doc_id"),
            "chunk_id": cid,
            "entity_surface": c.get("entity_surface"),
            "attribute_surface": c.get("attribute_surface"),
            "value_raw": c.get("value_raw"),
            "quote": c.get("quote"),
            "modality": c.get("modality"),
            "polarity": c.get("polarity"),
            "char_start": c.get("char_start"),
            "char_end": c.get("char_end"),
        }
        for c in claims
    ]


def match_vector(
    facts: list[dict],
    matched_pairs: list[tuple[dict, dict]],
    *,
    chunk_meta: dict[str, dict],
) -> list[dict]:
    """The per-fact match rows `[X10]` — the SE input, not a new reading.

    Construct validity (owner rule, session 70), for the statistic these rows feed
    (``deterministic_floor_recall``'s standard error, bootstrapped over chunks):

    * **(a) What model property moves it** — how many of Fable's real-corpus facts the arm's
      single extraction pass actually emits, on the same fact-bearing chunks. It is the
      conjunction's only silence penaliser: a terser model loses here.
    * **(b) What else moves it** — the deterministic matcher's tolerance (whitespace-collapsed
      casefold, substring either way), the silver's own coverage (1,368 facts over 160 of the
      pack's 197 chunks, unevenly — the other 37 carry NO silver fact, so they never enter the
      recall and are not bootstrap units either: the SE's n is the 160 fact-bearing chunks, and
      `realcorpus.json.chunks_with_facts` records it so the probe reads it rather than
      recounting), which chunks left the denominator on batch errors `[M10]`, and — for the SE
      specifically — the CHUNK as the resampling unit: facts inside one chunk share a passage,
      so resampling facts would understate the SE.
    * **(c) Ceiling/floor** — floor 0; the ceiling is NOT 1.0 but the fraction of silver facts
      the matcher can recognise at all, which is why the SE is computed rather than assumed.

    Pairing is by row IDENTITY (``id()``), not by the fact's ``id`` field: ``match_rows``
    returns the very row objects it was handed, and two silver rows may legitimately share an
    ``id`` field without the vector being allowed to conflate them.
    """
    hit_by_row = {id(silver): claim for silver, claim in matched_pairs}
    rows = []
    for fact in facts:
        claim = hit_by_row.get(id(fact))
        chunk_id = str(fact["chunk_id"])
        rows.append(
            {
                "fact_id": fact.get("id"),
                "chunk_id": chunk_id,
                "language": chunk_meta.get(chunk_id, {}).get("language"),
                "matched": claim is not None,
                "claim_id": None if claim is None else claim.get("claim_id"),
            }
        )
    return rows


def run(
    paths: RunPaths,
    *,
    client: Any,
    cfg: Any,
    engine: Any,
    base: Path = SILVER_REAL,
    canon_dir: Path = CANON_DIR,
    limit: int | None = None,
    width: int = 8,
    resume: bool = False,
    silver: Path | None = None,
    dispatch_url: str | None = None,
    allow_unfenced: bool = False,
) -> dict:
    """Extract the sample chunks once, match against the silver, write ``tier2/realcorpus.json``.

    ``silver`` defaults to the frozen ``silver-final.jsonl`` `M9`. ``limit`` is a PREFIX
    SLICE of ``sample-chunks.jsonl`` for dry runs, never a sample.

    `N2`: the leg is FENCED like ``tier2.throughput`` — engine identity and placement are
    read before and after the extraction pool, an identity that moved stamps
    ``voided: true``, and an EMPTY identity (a dark dispatcher, where every fence compares
    ``{} == {}`` and would report "not voided" for a serve that was swapped mid-leg) refuses
    the leg unless ``allow_unfenced`` is passed. When it is, the body carries
    ``fence_present: false`` so the scorecard reads the leg's bars unmeasured rather than
    trusting an unfenced recall.
    """
    from model_validator.tier2 import (
        _fence,
        _fence_body,
        _fence_present,
        _require_fence,
        _require_pin_matches_record,
        _voided,
    )

    record = load_arm(paths)
    base = Path(base)
    silver_path = Path(silver) if silver is not None else base / SILVER_FILE
    sample = read_jsonl(base / "sample-chunks.jsonl")
    if limit is not None:
        sample = sample[: int(limit)]
    offsets = fetch_offsets(engine, [str(r["chunk_id"]) for r in sample])
    batches, unusable = build_batches(sample, offsets, canon_dir=canon_dir)

    out_dir = paths.tier("tier2") / "realcorpus"
    log = open_raw_log(  # m1: THIS leg's pack, trust label and endpoints
        out_dir,
        probe="tier2-realcorpus",
        # OI-434: the endpoints this leg actually runs on, read from
        # `[extraction].endpoints` — it was the two-engine literal until 2026-09-20.
        endpoints=list(configured_extract_aliases()),
        resume=resume,
        pack=f"{_pack_label(base)} ({silver_path.name})",
        trust_label=TRUST_REAL,
    )

    def work(batch: Batch) -> dict:
        claims, meta = extract_batch(client, cfg, batch.chunks, canon_text=batch.canon)
        by_item: dict[str, list[dict]] = {}
        for claim in claims:
            by_item.setdefault(str(claim.get("_item_id")), []).append(claim)
        rows: list[dict] = []
        for chunk in batch.chunks:
            rows.extend(claim_rows(chunk, by_item.get(str(chunk["item_id"]), [])))
        return {
            "sha256": batch.sha256,
            "chunk_ids": [str(c["chunk_id"]) for c in batch.chunks],
            "claims": rows,
            "endpoints": meta.get("endpoints"),
            "wall_s": meta.get("wall_s"),
            "counters": meta.get("counters"),
            "grounding_failures": len(meta.get("grounding_failures") or []),
            "request_shape": meta.get("request_shape"),
        }

    before = _fence(dispatch_url, window=paths.window)
    _require_fence(before, allow_unfenced=allow_unfenced)
    _require_pin_matches_record(before, record, allow_unfenced=allow_unfenced)
    self_load(batches, work, width=max(1, int(width)), log=log, unit_id=lambda b: b.batch_id)
    after = _fence(dispatch_url, window=paths.window)

    chunks_of_batch = {b.batch_id: [str(c["chunk_id"]) for c in b.chunks] for b in batches}
    claims: list[dict] = []
    errors: list[dict] = []
    errored_chunks: set[str] = set()
    gfails = 0
    # M5 / PREREG R8: a batch that ERRORED and was later retried successfully under `--resume`
    # still has its error row in raw.jsonl for ever. Counting that row would drop the retried
    # chunks out of the recall denominator and hand the scorecard a `chunks_errored > 0` it
    # would withhold on — on a run with no hole in it. Only UNRESOLVED units count.
    unresolved = unresolved_units(log.rows)
    for row in log.rows:
        if row.get("kind") == "header" or not row.get("unit_id"):
            continue
        unit = str(row["unit_id"])
        if row.get("error"):
            if unit not in unresolved:
                continue  # a later row for this batch succeeded
            # M10: an errored batch produced NO claims, so its chunks' silver facts have
            # nothing to be recalled from — they leave the denominator below, counted.
            errors.append(
                {
                    "batch": unit,
                    "error": row["error"],
                    "chunk_ids": chunks_of_batch.get(unit, []),
                }
            )
            errored_chunks.update(chunks_of_batch.get(unit, []))
            continue
        claims.extend(row.get("claims") or [])
        gfails += int(row.get("grounding_failures") or 0)

    claims_path = paths.tier("tier2") / "realcorpus-claims.jsonl"
    claims_path.write_text(
        "".join(
            json.dumps(r, ensure_ascii=False) + "\n" for r in [CLAIMS_HEADER, *claims]
        ),  # m6: the header line names what the offsets index
        encoding="utf-8",
    )

    # Silver facts, restricted to the chunks this run actually extracted: a fact whose
    # chunk was limited out, unusable, or in a batch that ERRORED (M10) has nothing to be
    # recalled FROM, so leaving it in the denominator would report a floor the arm was never
    # given the chance to reach.
    batched = {cid for b in batches for cid in (str(c["chunk_id"]) for c in b.chunks)}
    covered = batched - errored_chunks
    chunk_meta = {str(r["chunk_id"]): r for r in sample}
    all_facts = [s for s in read_jsonl(silver_path) if s.get("kind") == "fact"]
    facts = [s for s in all_facts if str(s.get("chunk_id")) in covered]

    def stratum_of(row: dict) -> tuple[Any, ...]:
        meta = chunk_meta.get(str(row["chunk_id"]), {})
        return (meta.get("source_type", "unknown"), meta.get("language", "unknown"))

    def lang_of(row: dict) -> tuple[Any, ...]:
        return (chunk_meta.get(str(row["chunk_id"]), {}).get("language", "unknown"),)

    matched_pairs, _unmatched, table = match_rows(facts, claims, stratum_of=stratum_of)
    _m2, _u2, lang_table = match_rows(facts, claims, stratum_of=lang_of)

    matched_path = paths.tier("tier2") / MATCHED_FILE
    matched_rows = match_vector(facts, matched_pairs, chunk_meta=chunk_meta)
    matched_path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in [MATCHED_HEADER, *matched_rows]),
        encoding="utf-8",
    )

    body = {
        "tier": "tier2",
        "leg": "realcorpus",
        "trust_label": TRUST_REAL,
        "context": SESSION60_CONTEXT,
        "pack": _pack_label(base),
        "silver_path": str(silver_path),
        "silver_note": (
            "silver-final.jsonl — the FROZEN E5 leg-2 product; silver-labels.jsonl is the "
            "pre-pass-3 intermediate and excluded-disputed.jsonl is outside both by the "
            "dispute rule (D-IMPL-226) [M9]"
        ),
        "silver_facts_total": len(all_facts),
        "chunks_requested": len(sample),
        "chunks_batched": len(batched),
        "chunks_extracted": len(covered),
        "chunks_errored": len(errored_chunks),
        # M3: a COUNT, because that is what the scorecard's partial-leg rule reads (`_num`),
        # and a list there silently became None — i.e. "no unusable chunks". The rows keep
        # their own key so the reason for each drop stays readable.
        "unusable_chunks": len(unusable),
        "unusable": unusable,
        "unusable_note": (
            "an ARM-INDEPENDENT drop (no km.chunks row, no canon file): the same chunk is "
            "unusable for every arm, so this count must be EQUAL across arms. The scorecard "
            "voids the ROW when the two arms differ, and never voids a single arm on it "
            "(PREREG §0.5 / §3.1.5)"
        ),
        "batches": len(batches),
        "batch_chunks_max": BATCH_CHUNKS,
        "n_claims": len(claims),
        "n_facts": table["facts"],
        "n_facts_note": (
            f"{len(all_facts)} facts in the silver; scored against the "
            f"{len(covered)} chunk(s) this run extracted — "
            f"{len(errored_chunks)} chunk(s) left the denominator on batch errors [M10]"
        ),
        "deterministic_floor_recall": table["recall"],
        "matched": table["matched"],
        "unmatched": table["unmatched"],
        "by_stratum": table["by_stratum"],
        "by_language": lang_table["by_stratum"],
        # [X10]: the per-fact match VECTOR, so `ceiling_probe realcorpus` can bootstrap the
        # floor's SE over CHUNKS without re-running the matcher over silver-final.jsonl +
        # realcorpus-claims.jsonl. The key (not the file name) is what the probe reads.
        "matched_path": str(matched_path),
        "matched_rows_written": len(matched_rows),
        # [X10] round-2: the bootstrap's UNIT COUNT, recorded rather than recounted. Distinct
        # chunk_ids among the SCORED facts — 160 of the pack's 197 on the frozen silver, because
        # 37 sampled chunks carry no silver fact at all and are not resampling units.
        "chunks_with_facts": len({r["chunk_id"] for r in matched_rows}),
        "chunks_with_facts_note": (
            "distinct chunk_ids over the scored facts = the resampling unit count for the "
            "floor's chunk bootstrap; ALWAYS <= chunks_extracted (a chunk with no silver fact "
            "contributes nothing to the recall and is not a bootstrap unit)"
        ),
        "matched_rows_note": (
            "one row per SCORED fact (the n_facts denominator, so facts whose batch errored "
            "are absent [M10]) — fact_id, chunk_id, language, matched, claim_id. A projection "
            "of the same match_rows call the totals come from, never a second matcher"
        ),
        "grounding_failures": gfails,
        "errors": errors,
        "error_rows_written": sum(1 for r in log.rows if r.get("error")),
        "claims_path": str(claims_path),
        "identity_before": before,
        "identity_after": after,
        "fence_present": _fence_present(before) and _fence_present(after),
        "voided": _voided(before, after),
        **_fence_body(before, after, record),
        "ran_utc": utc_now(),
    }
    stamp(paths, body)
    write_json(paths.tier("tier2") / "realcorpus.json", body)
    return body


def cli(args: argparse.Namespace) -> int:
    from km.common.config import driver_dsn, load_config
    from km.common.db import make_engine
    from km.common.llm import LLMClient

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    cfg = load_config()
    client = LLMClient(cfg)
    client.require_ready()
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    body = run(
        paths,
        client=client,
        cfg=cfg,
        engine=make_engine(cfg),
        limit=args.limit,
        width=int(args.width or 8),
        resume=bool(args.resume),
        silver=Path(args.silver) if getattr(args, "silver", None) else None,
        dispatch_url=getattr(args, "dispatch_url", None) or client.dispatch_url,
        allow_unfenced=bool(getattr(args, "allow_unfenced", False)),
    )
    print(
        f"realcorpus: chunks={body['chunks_extracted']}/{body['chunks_requested']} "
        f"(errored {body['chunks_errored']}) "
        f"claims={body['n_claims']} facts={body['n_facts']} "
        f"deterministic_floor_recall={body['deterministic_floor_recall']} "
        f"[{TRUST_REAL}]"
    )
    for key, why in SESSION60_CONTEXT.items():
        print(f"  {key}: {why}")
    return 0
