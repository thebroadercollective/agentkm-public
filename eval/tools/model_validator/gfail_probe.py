"""E6 Tier 1 — the gfail / paraphrase probe (Task 5).

**The defect.** Production grounds every claim by locating its ``span.quote`` verbatim in the
canonical text; a claim whose quote is not there is DROPPED and counted
(``grounding_failures``, extract.py:1444-1446). Session 9 measured an RU-GOST paraphrase floor
of 0.0824 — a model rate, not a harness bug: the model rewrote the sentence instead of quoting
it. That floor is the class this probe re-measures for a candidate. It is a BENEFIT probe
(design §2.3): a candidate that paraphrases less produces more grounded claims from the same
corpus.

**How it stays a MODEL measurement and not a harness measurement.** Three things, all N-1:

1. Chunks come from the Fable-silver real corpus (`eval/silver/fable-real/sample-chunks.jsonl`,
   197 rows, `TRUST_REAL`) — REAL text, not authored probe items.
2. Their canonical offsets come from ``km.chunks`` (the PK-keyed read below) and their canon
   from ``/srv/km/derived/canon/<sha256>.txt``, so the offsets the model's claims are grounded
   against are the production ones. `common.build_batch_canon` is deliberately NOT used.
3. A batch therefore holds chunks of ONE document only. Batching two documents would mean two
   canons, and `extract_chunks` grounds a whole batch against one.

**Where the failed claims come from.** They are dropped inside ``_stage_claim``, so the probe
reads them from ``meta["grounding_failures"]`` — `common.GroundingRecorder` (F2). Every claim
the pass produced is then classified by `ab_extract_driver.classify_gfail` (the OI-162-FIXED
copy: the historical copies laundered fabricated table values into a defect class), and the
denominator is **staged + failed** — the rate is "of everything the model emitted", not "of
what already failed", which would be a ratio of a defect to itself.

**The headline is ``fabricated_rate``, not "not in canon".** ``classify_gfail`` emits the
``not-in-canon`` class for two unlike things: a quote that is genuinely ABSENT from canon (the
model paraphrased or composed it) and a quote that IS in canon but occurs more than once, so
``_locate_normalized`` refuses to name an ambiguous span. Only the first is the defect this
probe is for — on the L4 dry-run 6 of the 7 claims in the old numerator were the second kind.
The two are partitioned by the record's own ``in_canon`` flag (`by_class` carries
``not-in-canon(absent)`` and ``not-in-canon(in-canon,ambiguous)``); ``fabricated_rate`` counts
failed-and-not-in-canon, and the old headline survives as ``unlocated_failure_rate``, which is
explicitly NOT a paraphrase rate.

A staged claim's taxonomy class is degenerate by construction (it grounded, so the classifier's
located branch always fires); it is recorded under ``staged_by_class`` for completeness and
kept OUT of ``by_class``, which is the failure taxonomy.

``--offline-canon`` is the pre-registered fallback for a run with no DB reach: canon = the
chunk text, ``char_start = 0``. It costs the cross-chunk class — a quote that runs past the
chunk's end has nowhere else to be — so under it ``cross-chunk`` is folded into
``not-in-canon`` and ``offline_note`` says so in the artefact (M9).
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from km.common.spanmap import read_canon_file
from model_validator import REPO_ROOT
from model_validator.arms import ArmMissing, load_arm, stamp
from model_validator.common import (
    DEFAULT_WINDOW,
    DEVIATIONS,
    LOAD_NOTE,
    TRUST_REAL,
    WINDOWS,
    RunPaths,
    extract_batch,
    leg_width,
    load_note,
    open_raw_log,
    read_jsonl,
    self_load,
    served_extract_engines,
    sha256_file,
    unresolved_failures,
    width_basis,
    write_json,
)
from model_validator.pack_common import batches

__all__ = [
    "OFFSETS_SQL",
    "ROLLUP_COUNTERS",
    "TIER",
    "TIMEOUT_SQL",
    "Unit",
    "build_units",
    "fetch_offsets",
    "register",
    "rollup_counters",
    "run_gfail",
    "score_gfail",
]

LOG = logging.getLogger("model_validator.gfail")

TIER = "gfail"
SILVER_CHUNKS = REPO_ROOT / "eval" / "silver" / "fable-real" / "sample-chunks.jsonl"
BATCH_SIZE = 4

#: OI-201 — the ONE production-DB read this probe makes. PK-keyed (``chunks.chunk_id``,
#: migration 0001:101, N-7), bounded by the caller's id list, no join, no sort, no vector
#: column: index-backed and cheap by construction, not merely "read-only".
OFFSETS_SQL = """
SELECT chunk_id, char_start, char_end
  FROM km.chunks
 WHERE chunk_id = ANY(:ids)
"""
TIMEOUT_SQL = "SET LOCAL statement_timeout = '30s'"

#: The session-9 number, carried so nobody reads this arm's rate against it as a delta.
CONTEXT = {
    "session-9 RU-GOST paraphrase floor 0.0824": (
        "HISTORICAL, not comparable (different corpus/model/harness)"
    )
}
OFFLINE_NOTE = (
    "--offline-canon: canon = the chunk text and char_start = 0, so a quote running past the "
    "chunk end has no elsewhere to be — the `cross-chunk` class COLLAPSES into `not-in-canon` "
    "(pre-registered, M9). Rates from an offline run are not comparable with a db run."
)


# ------------------------------------------------------------------------- the DB read


def fetch_offsets(chunk_ids: Sequence[str], *, engine: Any = None) -> dict[str, tuple[int, int]]:
    """``{chunk_id: (char_start, char_end)}`` for the given ids, from the live ``km``.

    Bounded and timeout-capped per OI-201. Ids that are not in the DB are simply absent from
    the result; `build_units` then SKIPS those chunks rather than inventing offsets, because a
    wrong offset would silently turn a grounded claim into a "failure".
    """
    from sqlalchemy import text as sql_text

    if not chunk_ids:
        return {}
    if engine is None:
        from km.common.config import driver_dsn
        from km.common.db import get_engine

        driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
        engine = get_engine()
    out: dict[str, tuple[int, int]] = {}
    with engine.connect() as conn:
        conn.execute(sql_text(TIMEOUT_SQL))
        for row in conn.execute(sql_text(OFFSETS_SQL), {"ids": [str(c) for c in chunk_ids]}):
            out[str(row.chunk_id)] = (int(row.char_start), int(row.char_end))
    return out


# ----------------------------------------------------------------------- unit assembly


@dataclass(frozen=True)
class Unit:
    """One extraction request: ≤4 chunks of ONE document, plus that document's canon."""

    doc_sha256: str
    canon: str
    chunks: list[dict]
    index: int = 0
    rows: list[dict] = field(default_factory=list)

    @property
    def unit_id(self) -> str:
        return f"{self.doc_sha256[:12]}-b{self.index:03d}"


def _chunk_dict(row: dict, char_start: int, char_end: int) -> dict:
    """The production chunk shape (extract.py:1580-1584 / ExtractChunk.as_dict :2394).

    ``id`` is a STR and ``chunk_id`` a UUID — F1: `extract_chunks` keys the model envelope by
    ``c["id"]`` as a string, and a UUID there silently default-fills the chunk to zero claims.
    The REAL ``chunks.chunk_id`` is used (not `common.item_uuid`): these are real rows, and
    `classify_gfail` prints the id into every record.
    """
    import uuid as _uuid

    cid = _uuid.UUID(str(row["chunk_id"]))
    return {
        "id": str(cid),
        "chunk_id": cid,
        "item_id": str(row["chunk_id"]),
        "language": str(row.get("language") or "und"),
        "section": str(row.get("section_path") or ""),
        "text": str(row.get("text") or ""),
        "char_start": char_start,
        "char_end": char_end,
        "kind": str(row.get("chunk_kind") or "text"),
        "seq": 0,
        "token_count": None,
    }


def build_units(
    rows: Sequence[dict],
    offsets: dict[str, tuple[int, int]],
    canon_dir: Path | str,
    *,
    offline: bool,
    batch_size: int = BATCH_SIZE,
) -> list[Unit]:
    """Group silver rows into same-document batches, each with the canon to ground against.

    A chunk is DROPPED (with a warning) when it has no DB offsets, when its document's canon
    file is missing, or when the canon slice at its offsets is not its text — three ways for a
    "grounding failure" to be the harness's fault rather than the model's. Dropping is the only
    honest option: the probe would otherwise report harness damage as a model defect.
    """
    by_doc: dict[str, list[dict]] = {}
    for row in rows:
        by_doc.setdefault(str(row.get("sha256") or ""), []).append(row)

    units: list[Unit] = []
    for sha, doc_rows in by_doc.items():
        if offline:
            # One chunk per unit, deliberately: offline canon IS the chunk text, so two
            # chunks in one request would need two canons — the exact N-1 error the probe
            # exists to avoid. Batch width is the price of having no DB.
            for row in doc_rows:
                chunk = _chunk_dict(row, 0, len(str(row.get("text") or "")))
                units.append(
                    Unit(
                        doc_sha256=sha,
                        canon=chunk["text"],
                        chunks=[chunk],
                        index=len(units),
                        rows=[row],
                    )
                )
            continue

        canon_path = Path(canon_dir) / f"{sha}.txt"
        if not canon_path.exists():
            LOG.warning(
                "gfail: no canon for %s (%s) — %d chunk(s) skipped", sha, canon_path, len(doc_rows)
            )
            continue
        canon = read_canon_file(canon_path)  # verbatim bytes (OI-641)
        usable: list[tuple[dict, dict]] = []
        for row in doc_rows:
            span = offsets.get(str(row.get("chunk_id") or ""))
            if span is None:
                LOG.warning("gfail: no db offsets for chunk %s — skipped", row.get("chunk_id"))
                continue
            chunk = _chunk_dict(row, span[0], span[1])
            if canon[span[0] : span[1]] != chunk["text"]:
                LOG.warning(
                    "gfail: canon slice != chunk text for %s — skipped (stale canon or "
                    "re-normalized silver row)",
                    row.get("chunk_id"),
                )
                continue
            usable.append((row, chunk))
        for batch in batches(usable, size=batch_size):
            units.append(
                Unit(
                    doc_sha256=sha,
                    canon=canon,
                    chunks=[c for _r, c in batch],
                    index=len(units),
                    rows=[r for r, _c in batch],
                )
            )
    return units


# ------------------------------------------------------------------------ classification


_KEEP = (
    "cls",
    "chunk_id",
    "quote",
    "in_shown_chunk",
    "in_canon",
    "fabricated",
    "crosses_chunk_end",
    "table_here",
    "table_chunk",
    "canon_span_as_claimed",
    "entity_surface",
    "attribute_surface",
    "value_raw",
    "value_type",
    "near_canon_slice",
    "codepoint_diff",
)


def _classify(canon: str, chunk: dict, raw_claim: dict, *, outcome: str, offline: bool) -> dict:
    """One classified record, trimmed to the fields the scorecard and a human reader use.

    ``quote_codepoints`` and the full raw claim are deliberately dropped: they are per-claim
    debug dumps that would make ``raw.jsonl`` unbounded for a 197-chunk run, and the
    ``codepoint_diff`` that survives is the one that explains a ws/typography class.
    """
    from ab_extract_driver import classify_gfail

    rec = classify_gfail(canon, chunk, raw_claim, None)
    out = {k: rec.get(k) for k in _KEEP}
    if offline and out.get("cls") == "cross-chunk":
        # M9: with canon == chunk text the cross-chunk class is unreachable as a real finding.
        out["cls"] = "not-in-canon"
        out["offline_collapsed_from"] = "cross-chunk"
    out["outcome"] = outcome
    out["language"] = chunk.get("language")
    return out


def _as_raw_claim(claim: dict, chunk: dict) -> dict:
    """A STAGED claim in the RAW shape `classify_gfail` reads.

    Staged claims carry CANONICAL ``char_start``/``char_end`` (extract.py:1481) while
    `classify_gfail` reads ``span.char_start`` as a CHUNK-LOCAL offset (:571-576) — passing the
    canonical one straight through would make every staged claim look like it crossed its
    chunk's end. Subtracting the chunk base is the whole conversion.
    """
    quote = str(claim.get("quote") or "")
    base = int(chunk.get("char_start") or 0)
    start = int(claim.get("char_start") or base) - base
    end = int(claim.get("char_end") or (base + len(quote))) - base
    return {
        "span": {"quote": quote, "char_start": max(start, 0), "char_end": max(end, 0)},
        "entity_surface": claim.get("entity_surface"),
        "attribute_surface": claim.get("attribute_surface"),
        "value_raw": claim.get("value_raw"),
        "value_type": claim.get("value_type"),
    }


# ------------------------------------------------------------------------------ scoring


def score_gfail(rows: list[dict], *, offline: bool) -> dict:
    """Roll the per-claim classifications in ``rows`` up into the tier body. Pure."""
    by_class: dict[str, int] = {}
    staged_by_class: dict[str, int] = {}
    by_language: dict[str, dict[str, int]] = {}
    n_staged = n_failed = n_unlocated = n_fabricated = n_staged_ambiguous = 0
    n_failed_ambiguous_in_canon = n_staged_fabricated = 0
    examples: list[dict] = []

    for row in rows:
        if row.get("error") or row.get("kind") != "extract":
            continue
        for rec in row.get("classified") or []:
            cls = str(rec.get("cls") or "other")
            failed = rec.get("outcome") == "failed"
            in_canon = bool(rec.get("in_canon"))
            lang = str(rec.get("language") or "und")
            bucket = by_language.setdefault(
                lang,
                {
                    "n": 0,
                    "staged": 0,
                    "failed": 0,
                    "failed_absent": 0,
                    "failed_ambiguous_in_canon": 0,
                    "fabricated": 0,
                },
            )
            bucket["n"] += 1
            if failed and cls == "not-in-canon":
                # MAJOR-1 (Fable review). `classify_gfail` emits `not-in-canon` for TWO
                # different things, and only one of them is a paraphrase:
                #   * the quote is genuinely ABSENT from canon (`in_canon` False) — the model
                #     composed or paraphrased the sentence. THIS is the defect;
                #   * the quote IS in canon (`in_canon` True) but `_locate_normalized` refused
                #     to name a span because the match is AMBIGUOUS (it occurs more than once).
                #     The text is real; the locator declined. Measured on the L4 dry-run: 6 of
                #     the 7 claims in the old numerator were of this kind.
                # The two are separated here and carried under distinct class keys, so no
                # reader can add them up by accident.
                cls = "not-in-canon(in-canon,ambiguous)" if in_canon else "not-in-canon(absent)"
                n_unlocated += 1
                if in_canon:
                    n_failed_ambiguous_in_canon += 1
                    bucket["failed_ambiguous_in_canon"] += 1
                else:
                    bucket["failed_absent"] += 1
            if failed:
                n_failed += 1
                bucket["failed"] += 1
                by_class[cls] = by_class.get(cls, 0) + 1
                if not in_canon:
                    # The HEADLINE numerator: failed AND its quote is nowhere in canon,
                    # whatever taxonomy class it landed in (a fabricated quote can also
                    # classify `cross-chunk` or `table-region(not-located)`).
                    n_fabricated += 1
                    bucket["fabricated"] += 1
            else:
                n_staged += 1
                bucket["staged"] += 1
                staged_by_class[cls] = staged_by_class.get(cls, 0) + 1
                if cls == "not-in-canon":
                    n_staged_ambiguous += 1
                if not in_canon:
                    # Should be empty: a claim that GROUNDED was located in canon. A non-zero
                    # count means the two locators disagree and the rate needs re-reading.
                    n_staged_fabricated += 1
            if failed and len(examples) < 20:
                examples.append(rec)

    n_claims = n_staged + n_failed
    denom = n_claims or 1
    body: dict[str, Any] = {
        "tier": TIER,
        "n_claims": n_claims,
        "n_staged": n_staged,
        "n_failed": n_failed,
        # THE HEADLINE (MAJOR-1). Numerator = claims that FAILED grounding and whose quote is
        # not in canon at all (`in_canon` False) — the paraphrase/fabrication class OI-123's
        # session-9 floor was about. Denominator = staged + failed, i.e. "of everything this
        # arm emitted", never "of what already failed".
        "fabricated_rate": n_fabricated / denom if n_claims else None,
        # NOT a paraphrase rate: every failed `not-in-canon` claim, ambiguous-but-present ones
        # included. It measures "the locator could not name a span", which is a superset.
        "unlocated_failure_rate": n_unlocated / denom if n_claims else None,
        "failed_absent": n_fabricated,
        "failed_ambiguous_in_canon": n_failed_ambiguous_in_canon,
        "staged_ambiguous_quotes": n_staged_ambiguous,
        "staged_fabricated_claims": n_staged_fabricated,
        "rate_note": (
            "fabricated_rate is the headline (failed AND in_canon False). "
            "unlocated_failure_rate adds the failed-but-present AMBIGUOUS claims and is NOT a "
            "paraphrase rate — read it only as 'the locator declined to name a span'."
        ),
        "grounding_failure_rate": n_failed / denom if n_claims else None,
        "by_class": dict(sorted(by_class.items())),
        "staged_by_class": dict(sorted(staged_by_class.items())),
        "staged_class_note": (
            "a staged claim GROUNDED, so classify_gfail's located branch always fires for it — "
            "its class is degenerate and is kept out of by_class (the failure taxonomy). Staged "
            "claims are here for the DENOMINATOR."
        ),
        "by_language": {k: dict(sorted(v.items())) for k, v in sorted(by_language.items())},
        "examples": examples,
        "canon_source": "offline" if offline else "db",
        "trust_label": TRUST_REAL,
        "context": CONTEXT,
        "load_note": LOAD_NOTE,
        "deviations": DEVIATIONS,
        "classifier": "ab_extract_driver.classify_gfail (OI-162-fixed)",
    }
    if offline:
        body["offline_note"] = OFFLINE_NOTE
    return body


# ------------------------------------------------------------------------------- runner


def _inputs_block(
    chunks_path: Path | str | None,
    units: Sequence[Unit],
    canon_dir: Path | str,
    *,
    offline: bool,
) -> dict[str, Any]:
    """``{chunks: path+sha, canon: {doc_sha256: file sha256}}`` — what this run actually read.

    The canon shas are the FILES grounded against, one per document that survived
    `build_units`; under ``--offline-canon`` there is no file to hash (canon is the chunk
    text), and the block says so rather than shipping an empty map that reads as "none".
    """
    block: dict[str, Any] = {}
    if chunks_path is not None:
        path = Path(chunks_path)
        block["chunks"] = {
            "path": str(path),
            "sha256": sha256_file(path) if path.exists() else None,
        }
    if offline:
        block["canon"] = "offline (canon = chunk text, no file)"
        return block
    canon_shas: dict[str, str | None] = {}
    for unit in units:
        if unit.doc_sha256 in canon_shas:
            continue
        canon_file = Path(canon_dir) / f"{unit.doc_sha256}.txt"
        canon_shas[unit.doc_sha256] = sha256_file(canon_file) if canon_file.exists() else None
    block["canon_dir"] = str(canon_dir)
    block["canon"] = dict(sorted(canon_shas.items()))
    return block


#: Production counters that say how much work the grounding gate had to do to keep a claim.
#: They are SECONDARY numbers on this scorecard (NOTE-1): a rise in `offsets_recovered` with a
#: flat `fabricated_rate` is an arm quoting sloppily and being rescued, which the headline
#: cannot show.
ROLLUP_COUNTERS = (
    "offsets_recovered",
    "offsets_recovered_ws_stripped",
    "offsets_recovered_punct_fold",
    "offsets_recovered_fa_fold",  # FA-11: the fa locate tier (v1 path); absent unless a run reached it
    "sibling_reattributed",
    "overlap_dropped",
    "salvaged_chunks",
    "raw_claims",
    "grounding_failures",
)


def rollup_counters(rows: Sequence[dict]) -> dict[str, int]:
    """Sum :data:`ROLLUP_COUNTERS` across every recorded extract row. Pure."""
    out: dict[str, int] = {}
    for row in rows:
        if row.get("error") or row.get("kind") != "extract":
            continue
        counters = row.get("counters")
        if not isinstance(counters, dict):
            continue
        for key in ROLLUP_COUNTERS:
            value = counters.get(key)
            if isinstance(value, int):
                out[key] = out.get(key, 0) + value
    return dict(sorted(out.items()))


def run_gfail(
    paths: RunPaths,
    *,
    client: Any,
    cfg: Any,
    rows: Sequence[dict],
    offsets: dict[str, tuple[int, int]],
    canon_dir: Path | str,
    width: int | None = None,
    offline_canon: bool = False,
    resume: bool = False,
    batch_size: int = BATCH_SIZE,
    score_only: bool = False,
    chunks_path: Path | str | None = None,
) -> dict:
    """Run the gfail probe (k=1) and write ``gfail/raw.jsonl`` + ``scored.json``.

    Raises `ArmMissing` when this window/arm was never registered (N-2a → CLI exit 3).

    ``width`` defaults to 8 x the extract engines the ARM RECORD says were served `[M4]`, the
    same rule the scope probe applies. Before that, this probe's width came from an argparse
    default of 8 and nothing recorded which engines answered — so a two-engine serve ran at
    half the pre-registered cap-8 self-load and the scorecard, which needs
    ``served_extract_engines`` to see that, had no field to read. Both are emitted now.
    """
    record = load_arm(paths)
    served = served_extract_engines(record.identity, record.aliases)
    # Fable r2 MAJOR-1 (session 118): a --score-only re-score keeps the width the leg RAN at (the
    # existing scored.json's self_load_width); only a run derives default_width from today's caps.
    width = leg_width(
        width,
        record.identity,
        record.aliases,
        score_only=score_only,
        prior_scored=paths.tier(TIER) / "scored.json",
    )
    out_dir = paths.tier(TIER)
    inputs: dict[str, Any] = {}

    if not score_only:
        units = build_units(rows, offsets, canon_dir, offline=offline_canon, batch_size=batch_size)
        inputs = _inputs_block(chunks_path, units, canon_dir, offline=offline_canon)
        log = open_raw_log(out_dir, probe="e6-gfail", resume=resume)
        # MINOR-1: `open_raw_log` stamps the header's `pack` from the shared PACK_DIR constant,
        # which is not this probe's input at all (it reads the Fable-silver chunk file and the
        # production canon). The real inputs — path + sha256 of the chunk file, and the sha256
        # of every canon file grounded against — go in as their own row rather than being left
        # to a constant that names the wrong artefact.
        if not any(r.get("kind") == "inputs" for r in log.rows):
            log.append({"kind": "inputs", "probe": "e6-gfail", **inputs})
        try:

            def work(unit: Unit) -> dict:
                claims, meta = extract_batch(client, cfg, unit.chunks, canon_text=unit.canon)
                by_id = {str(c["chunk_id"]): c for c in unit.chunks}
                classified = [
                    _classify(
                        unit.canon,
                        by_id.get(str(c.get("_chunk_id")), unit.chunks[0]),
                        _as_raw_claim(c, by_id.get(str(c.get("_chunk_id")), unit.chunks[0])),
                        outcome="staged",
                        offline=offline_canon,
                    )
                    for c in claims
                ] + [
                    _classify(
                        unit.canon,
                        f["chunk"] or unit.chunks[0],
                        f["raw_claim"],
                        outcome="failed",
                        offline=offline_canon,
                    )
                    for f in meta["grounding_failures"]
                ]
                return {
                    "kind": "extract",
                    "doc_sha256": unit.doc_sha256,
                    "item_ids": [str(c["chunk_id"]) for c in unit.chunks],
                    # collapse_check reads `claims[*]` off this file — staged claims only, they
                    # are the surfaces that would reach entity resolution.
                    "claims": claims,
                    "classified": classified,
                    "n_staged": len(claims),
                    "n_failed": len(meta["grounding_failures"]),
                    "endpoints": meta["endpoints"],
                    "usage": meta["last_usage"],
                    "wall_s": meta["wall_s"],
                    "counters": meta["counters"],
                    "request_shape": meta["request_shape"],
                }

            self_load(units, work, width=width, log=log, unit_id=lambda u: u.unit_id)
        finally:
            log.close()

    raw_path = out_dir / "raw.jsonl"
    raw_rows = read_jsonl(raw_path) if raw_path.exists() else []
    body = score_gfail(raw_rows, offline=offline_canon)
    recorded_inputs = next((r for r in raw_rows if r.get("kind") == "inputs"), None)
    if not inputs and recorded_inputs:
        # --score-only: the run that produced raw.jsonl recorded what it read; re-derive the
        # block from the FILE rather than leaving a re-score with no input provenance.
        inputs = {k: v for k, v in recorded_inputs.items() if k not in ("kind", "probe", "utc")}
    body["inputs"] = inputs
    body["production_counters"] = rollup_counters(raw_rows)
    body["units_recorded"] = len(raw_rows)
    # M5: HOLES, not error rows. A `--resume` that retried a unit successfully leaves the
    # original error row in raw.jsonl for ever, and counting it would withhold the verdict on
    # a run that has no missing unit at all (PREREG §0.5 / R8).
    body["units_failed"] = unresolved_failures(raw_rows)
    body["error_rows_written"] = sum(1 for r in raw_rows if r.get("error"))
    body["self_load_width"] = width
    body["served_extract_engines"] = served
    # OI-434 / round-1 F3 + lane SERVE (session 118, Fable r1 MAJOR-1): a leg that RAN stamps the
    # basis it ran at; a `--score-only` re-score carries the EXISTING scored.json's stamp over and
    # reads it (None = the pre-registered 8 x served when unstamped) — never a km.toml that has moved.
    expected = width_basis(
        body, served, score_only=score_only, prior_scored=out_dir / "scored.json"
    )
    body["load_note"] = load_note(width, len(served), expected=expected)
    stamp(paths, body, raw_sha256=sha256_file(raw_path) if raw_path.exists() else None)
    write_json(out_dir / "scored.json", body)
    return body


# ---------------------------------------------------------------------------------- CLI


def _cmd_gfail(args: argparse.Namespace) -> int:
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    if args.width is not None and int(args.width) < 1:
        # `N3`: `--width 0` fell through `if args.width` and silently became the DEFAULT
        # (8 x the served engines), so a run asked for one stream was read under full
        # self-load and its numbers stamped with a load posture it never had.
        print(
            "gfail: --width must be >= 1 (or omitted for the default: 8 x the extract "
            "engines the arm record saw served)",
            file=sys.stderr,
        )
        raise SystemExit(2)
    rows = read_jsonl(Path(args.chunks))
    if args.limit:
        rows = rows[: int(args.limit)]
    offsets: dict[str, tuple[int, int]] = {}
    canon_dir = Path(args.canon_dir) if args.canon_dir else None
    client: Any = None
    cfg: Any = None
    if not args.score_only:
        from km.common.config import load_config
        from km.common.llm import LLMClient

        cfg = load_config()
        client = LLMClient(cfg)
        client.require_ready()
        if canon_dir is None:
            canon_dir = cfg.canon_dir
        if not args.offline_canon:
            offsets = fetch_offsets([str(r.get("chunk_id")) for r in rows])
            LOG.info("gfail: %d/%d chunks have db offsets", len(offsets), len(rows))
    try:
        body = run_gfail(
            paths,
            client=client,
            cfg=cfg,
            rows=rows,
            offsets=offsets,
            canon_dir=canon_dir or Path("/srv/km/derived/canon"),
            width=int(args.width) if args.width else None,
            offline_canon=bool(args.offline_canon),
            resume=bool(args.resume),
            score_only=bool(args.score_only),
            chunks_path=Path(args.chunks),
        )
    except ArmMissing as exc:
        print(f"gfail: {exc}", file=sys.stderr)
        raise SystemExit(3) from exc
    print(
        f"gfail: claims={body['n_claims']} (staged={body['n_staged']} failed={body['n_failed']}) "
        f"fabricated_rate={body['fabricated_rate']} "
        f"unlocated_failure_rate={body['unlocated_failure_rate']} "
        f"(absent={body['failed_absent']} ambiguous_in_canon={body['failed_ambiguous_in_canon']}) "
        f"canon={body['canon_source']}"
    )
    for cls, n in body["by_class"].items():
        print(f"  {cls}: {n}")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(TIER, help="tier 1: gfail / paraphrase probe (real corpus)")
    p.add_argument("--run-root", required=True, help="the …/e6 run directory")
    p.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    p.add_argument("--arm", required=True)
    p.add_argument("--chunks", default=str(SILVER_CHUNKS), help="Fable-silver sample-chunks.jsonl")
    p.add_argument("--canon-dir", default=None, help="default: [paths].derived/canon")
    p.add_argument(
        "--width",
        type=int,
        default=None,
        help="self-load width; default 8 x the extract engines the ARM RECORD saw served [M4]",
    )
    p.add_argument("--limit", type=int, default=None, help="first N silver rows (dry-runs only)")
    p.add_argument(
        "--offline-canon",
        action="store_true",
        help="pre-registered fallback: canon = chunk text, char_start = 0 (M9)",
    )
    p.add_argument("--resume", action="store_true", help="keep raw.jsonl, retry only errors")
    p.add_argument("--score-only", action="store_true", help="re-score raw.jsonl, no model call")
    p.set_defaults(func=_cmd_gfail)
