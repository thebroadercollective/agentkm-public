#!/usr/bin/env python
"""A4 / OI-192 — score a Fable-silver real-corpus pack PER ``(source_type, language)`` cell.

Two subcommands, the ``lang_spot_check.py`` shape:

``score``
    Read a silver pack, compute per-cell ``silver_recall_floor`` and ``silver_precision`` with
    their denominators, and write ``scores.json``. Pure file work: no database, no model, no
    network. **This is report-only output** — it decides nothing.

``write-gates``
    Select the cells the writer can accept (:func:`assemble_promotion_rows` — under-powered,
    unmeasured, frame-label, control-less and FAIL-report-only cells are SKIPPED and printed,
    because the writer refuses a whole BATCH that contains one), hand them to
    :func:`km.claims.silver_promote.write_silver_gate_rows`, which owns every refusal and
    DERIVES every verdict, then print the per-row verdict read back from the table.
    :data:`km.claims.silver_promote.RULES` is EMPTY today (binding A4-1 + ruling O5 — the rule
    is BUILT as ``silver_promote.MATCHED_CONTROL_V1`` and REGISTERED at E-final's
    pre-registration), so this subcommand refuses by design and that refusal is the DEFAULT
    path, not a flag.

**The CONTROL, computed here and nowhere else.** ``score`` resolves, for every cell, the
matched control the pinned rule ``silver-matched-control-v1`` subtracts δ from
(:func:`resolve_controls`) — the piece D-IMPL-258 ruling 3's erratum said had to exist before
shape (i) could be pinned at all. The BAR is still the rule's
(``km.claims.silver_promote.matched_control_bar``) and the VERDICT is still derived inside the
writer; what the scorer supplies is the *reading* the rule reads, with enough provenance on
every row (``control_pool`` with member READINGS, ``control_pool_n``, ``control_branch``,
``margin``) that anybody can re-derive the bar from the row alone.

**ONE matcher.** Recall is computed by ``fable_silver_leg2_pipeline.match_rows`` — the same
function that produced session 60's 0.4993 and the same one the E6 Tier-2 real-corpus leg
calls — and ``_norm`` is imported from there too. A second implementation of the matcher would
be free to drift from the number it is supposed to reproduce, and then no reading would be
comparable to any other.

**Precision is the mirrored pass**, exactly as ``lang_spot_check.score`` does it: the share of
the pipeline's claims on the sampled chunks that a silver fact confirms. Note what that means
for construct validity: an arm that emits fewer, safer claims scores higher precision and lower
recall, so precision here is as much a measure of claim VOLUME as of quality
(``eval/packs/strata-silver/PREREG-strata-silver.md`` §construct validity).

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/silver_strata_score.py score \\
        --pack eval/silver/fable-real --out eval/reports/session-74/a4-trust-silver/scores.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import statistics
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fable_silver_leg2_pipeline import _norm, match_rows  # noqa: E402

from km.claims import silver_promote as sp  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]

#: The file whose sha256 IS the pack identity (recorded on every promoted row's `evidence`).
PACK_SILVER_FILE = "silver-final.jsonl"
PACK_CHUNKS_FILE = "sample-chunks.jsonl"
PACK_CLAIMS_FILE = "pipeline-claims.jsonl"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _matches(silver: dict[str, Any], claim: dict[str, Any]) -> bool:
    """The leg-2 rule, in the ONE place this file needs it inverted (precision).

    Kept byte-identical in SEMANTICS to ``match_rows``'s inner test — whitespace-collapsed
    casefold with substring-either-way tolerance on both value and entity — and expressed
    through the same imported ``_norm`` so a change to normalisation reaches both directions.
    """
    sv, se = _norm(silver["value_raw"]), _norm(silver["entity_surface"])
    cv, ce = _norm(claim["value_raw"]), _norm(claim["entity_surface"])
    return bool(
        sv
        and cv
        and (sv == cv or sv in cv or cv in sv)
        and se
        and ce
        and (se == ce or se in ce or ce in se)
    )


#: The silver label kind the extraction metrics are ABOUT. ``silver-final.jsonl`` carries three
#: kinds (1,368 ``fact`` + 103 ``relation`` + 17 ``tension_candidate`` on the E5 pack); the
#: leg-2 recall number the E6 arms and session 60 both quote — **0.4993** — is over ``fact``
#: alone, and scoring the extractor against relation/tension labels it was never asked to emit
#: reads as a 2.7-point recall loss that is a property of the label set, not of the extractor.
#: Verified: all/1,488 gives 0.4724, fact/1,368 gives 0.4993 = the session-60 figure.
SCORED_KIND = "fact"


# ---------------------------------------------------------------------------
# OI-346 — the DOCUMENT-CLUSTER bootstrap, and the report-only margin rule
# ---------------------------------------------------------------------------

#: Session 80's numbers, kept so the reading REPRODUCES: seed 78, 3,000 resamples. Both are
#: emitted on every row, because a CI whose seed is not recorded is not a reading anyone can
#: check.
BOOTSTRAP_B = 3000
BOOTSTRAP_SEED = 78

#: The report-only rule (owed item 2), PRE-REGISTERED in
#: `eval/packs/strata-silver/PREREG-strata-silver.md` (dated revision, §8's bytes untouched):
#: a row whose |margin| is smaller than ONE cluster SE of that margin is marked
#: `margin_report_only`. **It is a DIAGNOSTIC, never a gate** (D-IMPL-278 decision 1): it writes
#: no gate row, changes no verdict, adds no refusal, and `km.claims.silver_promote` never reads
#: it — a metamorphic test pins exactly that.
MARGIN_REPORT_ONLY_SE_MULTIPLE = 1.0

#: The two metrics' tally keys: (hit, n) per document.
_METRIC_TALLY = {
    "silver_recall_floor": ("r_hit", "r_n"),
    "silver_precision": ("p_hit", "p_n"),
}


def _zero_tally() -> dict[str, int]:
    return {"r_hit": 0, "r_n": 0, "p_hit": 0, "p_n": 0}


def _ratio(per_doc: dict[str, dict[str, int]], docs: Iterable[str], metric: str) -> float | None:
    """The metric over a MULTISET of documents: a ratio of per-document sums, which is what
    recall and precision are. Returns None when the denominator is empty (an all-zero draw)."""
    hit_key, n_key = _METRIC_TALLY[metric]
    hit = n = 0
    for d in docs:
        t = per_doc.get(d)
        if t is None:
            continue
        hit += t[hit_key]
        n += t[n_key]
    return (hit / n) if n else None


def _draws(
    per_doc: dict[str, dict[str, int]], metric: str, rng: random.Random, b: int
) -> list[float]:
    """``b`` cluster-resampled readings: draw DOCUMENTS with replacement, recompute the ratio."""
    docs = sorted(per_doc)
    if not docs:
        return []
    out: list[float] = []
    for _ in range(b):
        sample = [docs[rng.randrange(len(docs))] for _ in range(len(docs))]
        value = _ratio(per_doc, sample, metric)
        if value is not None:
            out.append(value)
    return out


def identity_resample(per_doc: dict[str, dict[str, int]], metric: str) -> float | None:
    """The metric over the ORIGINAL document multiset — NO random draw at all.

    The pin (round-2 R2-6): this must reproduce the matcher's own point reading EXACTLY. It is
    what proves the per-document tallies are the same statistic as the scorer's output; ``B = 1``
    would be one RANDOM draw and would prove nothing.
    """
    return _ratio(per_doc, sorted(per_doc), metric)


def _ci(values: list[float]) -> dict[str, Any] | None:
    if len(values) < 2:
        return None
    ordered = sorted(values)
    lo = ordered[int(0.025 * (len(ordered) - 1))]
    hi = ordered[int(0.975 * (len(ordered) - 1))]
    return {
        "lo": round(lo, 6),
        "hi": round(hi, 6),
        "se": round(statistics.pstdev(values), 6),
    }


def _promotion_metrics() -> tuple[str, ...]:
    """The promotion instrument's OWN metric names — never restated in this module."""
    return sp.PROMOTION_METRICS


def add_cluster_ci(scores: dict[str, Any], *, b: int = BOOTSTRAP_B) -> None:
    """Attach a per-cell, per-metric document-cluster CI to a scores file, in place.

    ⚠ What this measures (construct validity (a)/(b)): the spread of THIS PACK'S reading under
    resampling of its own DOCUMENTS. It moves with the pack's clustering — how many independent
    documents a cell drew and how alike they are — and not with extraction quality. It is a
    NOISE BAND for the margin, never a quality statement.
    """
    tallies = scores.get("cluster_tallies") or {}
    for key, cell in scores.get("cells", {}).items():
        per_doc = tallies.get(key) or {}
        ci: dict[str, Any] = {}
        for metric in _promotion_metrics():
            rng = random.Random(f"{BOOTSTRAP_SEED}:{key}:{metric}")
            drawn = _draws(per_doc, metric, rng, b)
            entry = _ci(drawn)
            if entry is not None:
                entry.update(
                    {
                        "b": b,
                        "seed": BOOTSTRAP_SEED,
                        "cluster": "doc_id",
                        "n_clusters": len(per_doc),
                    }
                )
                ci[metric] = entry
        cell["ci"] = ci


def margin_se(
    scores: dict[str, Any], key: str, metric: str, control: dict[str, Any], *, b: int = BOOTSTRAP_B
) -> float | None:
    """The cluster SE of the MARGIN — the quantity the report-only rule actually reads.

    ``margin = measured - bar`` and ``bar = control - delta`` with δ a pre-registered constant,
    so the margin's spread IS the spread of ``measured - control``. Target and control are
    different cells drawn from DIFFERENT documents, so the two are resampled independently and
    the difference is taken draw by draw — a joint resample by construction, not an assumption of
    independence bolted on afterwards.

    On the MEDIAN branch the control is the median across the pool's cells, so every pool member
    is resampled in the same draw and the median is taken there — the statistic that produced the
    bar is the statistic that is resampled (round-1 MINOR-3's "a median-branch control resamples
    its pool").
    """
    tallies = scores.get("cluster_tallies") or {}
    target = tallies.get(key) or {}
    if not target:
        return None
    pool_keys: list[str]
    if control.get("control_source") == CONTROL_MATCHED and control.get("control_cell"):
        pool_keys = [str(control["control_cell"])]
    else:
        pool_keys = [str(m["cell"]) for m in (control.get("control_pool") or []) if m.get("cell")]
    pool = [k for k in pool_keys if tallies.get(k)]
    if not pool:
        return None
    rng_t = random.Random(f"{BOOTSTRAP_SEED}:{key}:{metric}:target")
    rng_c = random.Random(f"{BOOTSTRAP_SEED}:{key}:{metric}:control")
    diffs: list[float] = []
    for _ in range(b):
        t = _ratio(
            target,
            [sorted(target)[rng_t.randrange(len(target))] for _ in range(len(target))],
            metric,
        )
        members: list[float] = []
        for pk in pool:
            per_doc = tallies[pk]
            docs = sorted(per_doc)
            value = _ratio(
                per_doc, [docs[rng_c.randrange(len(docs))] for _ in range(len(docs))], metric
            )
            if value is not None:
                members.append(value)
        if t is None or not members:
            continue
        diffs.append(t - statistics.median(members))
    return round(statistics.pstdev(diffs), 6) if len(diffs) > 1 else None


def score_pack(pack: Path) -> dict[str, Any]:
    """Per-cell readings + denominators + provenance for one frozen silver pack."""
    all_silver = _read_jsonl(pack / PACK_SILVER_FILE)
    silver = [s for s in all_silver if s.get("kind") == SCORED_KIND]
    chunks = _read_jsonl(pack / PACK_CHUNKS_FILE)
    claims = _read_jsonl(pack / PACK_CLAIMS_FILE)

    cell_of: dict[str, tuple[str, str]] = {
        c["chunk_id"]: (c["source_type"], c["language"]) for c in chunks
    }
    unknown = sorted({s["chunk_id"] for s in silver} - set(cell_of))
    if unknown:
        raise SystemExit(
            f"{len(unknown)} silver fact(s) reference chunks that are not in "
            f"{PACK_CHUNKS_FILE}: a reading cannot be stratified onto a cell it cannot name"
        )

    # DEDUPE claim SIGHTINGS on (chunk, normalised entity, normalised value). The pipeline
    # emits one row per sighting; the precision denominator is about DISTINCT assertions, and
    # counting a value asserted three times in one chunk as three chances to be wrong makes
    # the metric a function of the chunker (4,673 rows -> the deduped count below).
    seen: set[tuple[str, str, str]] = set()
    deduped: list[dict[str, Any]] = []
    for c in claims:
        key = (c["chunk_id"], _norm(c["entity_surface"]), _norm(c["value_raw"]))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(c)

    _matched, _unmatched, table = match_rows(
        silver, deduped, stratum_of=lambda row: cell_of[row["chunk_id"]]
    )

    silver_by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in silver:
        silver_by_chunk[s["chunk_id"]].append(s)

    # OI-346: the DOCUMENT of every sampled chunk. Recall and precision are ratios of per-document
    # SUMS, so the cluster bootstrap needs nothing more than this map plus per-document tallies.
    doc_of: dict[str, str] = {c["chunk_id"]: str(c.get("doc_id") or c["chunk_id"]) for c in chunks}

    per_cell: dict[str, dict[str, Any]] = {}
    for entry in table["by_stratum"]:
        st, lang = entry["stratum"]
        per_cell[f"{st}/{lang}"] = {
            "source_type": st,
            "language": lang,
            "silver_recall_floor": round(entry["recall"], 4),
            "n_silver": entry["facts"],
        }

    # precision: over the DEDUPED pipeline claims of each cell's chunks
    claims_by_cell: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for c in deduped:
        cell = cell_of.get(c["chunk_id"])
        if cell is not None:
            claims_by_cell[cell].append(c)
    for cell, rows in claims_by_cell.items():
        key = f"{cell[0]}/{cell[1]}"
        hits = sum(
            1 for c in rows if any(_matches(s, c) for s in silver_by_chunk.get(c["chunk_id"], []))
        )
        entry = per_cell.setdefault(
            key,
            {
                "source_type": cell[0],
                "language": cell[1],
                "silver_recall_floor": None,
                "n_silver": 0,
            },
        )
        entry["silver_precision"] = round(hits / len(rows), 4) if rows else None
        entry["n_claims"] = len(rows)
        entry["chunks"] = len({c["chunk_id"] for c in rows})
    for entry in per_cell.values():
        entry.setdefault("silver_precision", None)
        entry.setdefault("n_claims", 0)
        entry.setdefault("chunks", 0)

    # ---------------------------------------------------------------- OI-346
    # PER-DOCUMENT TALLIES, computed ONCE by the scorer's own matcher. Everything the cluster
    # bootstrap needs is here: recall is matched/total silver facts and precision is
    # hits/claims, and BOTH are ratios of per-document SUMS, so a resample of DOCUMENTS only
    # ever re-adds these integers. (Re-running the matcher per draw would be |silver| × |claims|
    # per cell per draw — hours-to-days; round-1 MINOR-3.)
    matched_ids = {id(s) for s, _c in _matched}
    tallies: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(_zero_tally))
    for s in silver:
        cell = cell_of[s["chunk_id"]]
        doc = doc_of.get(s["chunk_id"], s["chunk_id"])
        t = tallies[f"{cell[0]}/{cell[1]}"][doc]
        t["r_n"] += 1
        t["r_hit"] += 1 if id(s) in matched_ids else 0
    for cell, rows in claims_by_cell.items():
        for c in rows:
            doc = doc_of.get(c["chunk_id"], c["chunk_id"])
            t = tallies[f"{cell[0]}/{cell[1]}"][doc]
            t["p_n"] += 1
            if any(_matches(s, c) for s in silver_by_chunk.get(c["chunk_id"], [])):
                t["p_hit"] += 1
    # The POWER TERM (owed item 1): document-cluster geometry per cell, report-only.
    for key, entry in per_cell.items():
        per_doc = tallies.get(key, {})
        chunk_docs: dict[str, int] = defaultdict(int)
        for chunk_id, cell in cell_of.items():
            if f"{cell[0]}/{cell[1]}" == key:
                chunk_docs[doc_of.get(chunk_id, chunk_id)] += 1
        entry["n_documents"] = len(chunk_docs)
        entry["docs_min_chunks"] = min(chunk_docs.values(), default=0)
        entry["docs_max_chunks"] = max(chunk_docs.values(), default=0)
        entry["n_documents_with_silver"] = len(per_doc)

    kind_mix: dict[str, int] = {}
    for s in all_silver:
        kind_mix[str(s.get("kind"))] = kind_mix.get(str(s.get("kind")), 0) + 1

    result: dict[str, Any] = {
        "pack": str(pack.relative_to(REPO_ROOT)) if pack.is_relative_to(REPO_ROOT) else str(pack),
        "pack_sha256": _sha256(pack / PACK_SILVER_FILE),
        "scored_kind": SCORED_KIND,
        "kind_mix": kind_mix,
        "overall_recall_floor": round(table["recall"], 4) if table["recall"] is not None else None,
        "n_silver_total": table["facts"],
        "n_silver_labels_all_kinds": len(all_silver),
        "n_claim_rows_raw": len(claims),
        "n_claim_rows_deduped": len(deduped),
        "n_chunks": len(chunks),
        "matcher": "fable_silver_leg2_pipeline.match_rows (leg-2, deterministic)",
        "cells": {k: per_cell[k] for k in sorted(per_cell)},
        # OI-346: the per-document tallies themselves, so the CI is re-derivable from the scores
        # file alone and a reader can check the resample without the pack.
        "cluster_tallies": {k: dict(sorted(v.items())) for k, v in sorted(tallies.items())},
        "cluster_bootstrap": {"b": BOOTSTRAP_B, "seed": BOOTSTRAP_SEED, "cluster": "doc_id"},
    }
    add_cluster_ci(result)
    # The resolved control per cell, so `score` stays REPORT-ONLY and inspectable without ever
    # running `write-gates`. It is derived from `cells` alone, so `assemble_promotion_rows`
    # recomputes it whenever a scores file carries no `controls` OR carries them in a shape older
    # than ruling RD (session 81) — without `matched_pool_n`/`median_pool_n` (OI-483, the
    # session-78 file): see `_stored_controls_are_current`.
    result["controls"] = resolve_controls(result)
    return result


# ---------------------------------------------------------------------------
# The CONTROL (OI-192 §1.2, owner ruling D-IMPL-273 including ruling 8)
# ---------------------------------------------------------------------------

#: Branch names, rendered onto every row so a reader can tell WHICH rule sent a cell down the
#: median. ``B-median-thin-pool`` is ruling 8's own switch (an html/other target with fewer than
#: two other powered same-type cells); ``B-median-empty-matched`` is the ordinary empty pool.
#:
#: IMPORTED from ``km.claims.silver_promote`` (below), never restated: refusal 11 reads the
#: branch off the row to pick P1's per-branch threshold, so a spelling that drifted between the
#: two sides would silently take the strict fallback on every row.
BRANCH_MATCHED = sp.BRANCH_MATCHED
BRANCH_MEDIAN_THIN = sp.BRANCH_MEDIAN_THIN
BRANCH_MEDIAN_EMPTY = sp.BRANCH_MEDIAN_EMPTY

CONTROL_MATCHED = "matched-source-type"
CONTROL_MEDIAN = "first-class-median"

#: Ruling 8's switch: an ``html``/``other`` target whose same-``source_type`` first-class pool
#: holds FEWER than this many OTHER powered cells is barred against the corpus-wide
#: claim-eligible median instead of against its sibling.
MIN_MATCHED_SIBLINGS_FOR_EXEMPT = 2


def _finite(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool) and math.isfinite(x)


def _powered(cell: dict[str, Any], min_cell_n: int, metrics: tuple[str, ...]) -> bool:
    """``n_silver >= 150 AND n_claims >= 150``, plus both metrics present and finite.

    The SAME predicate governs TARGET and CONTROL. The ruling's "n >= 150 on both denominators"
    is read here as a condition on BOTH SIDES, because a bar computed from an under-powered
    control is exactly the un-auditable number the power condition exists to forbid.

    ⚠ RECORDED DIVERGENCE from the demotion twin (review m6): ``lang_spot_check`` powers the
    TARGET only — its control is a drawn parity sample with no ``n`` condition. This build's
    reading is the stricter one, and PREREG §8 records it as a reading rather than as an
    obvious consequence of the ruling's words.
    """
    if int(cell.get("n_silver") or 0) < min_cell_n or int(cell.get("n_claims") or 0) < min_cell_n:
        return False
    return all(_finite(cell.get(m)) for m in metrics)


def _rank_key(cell: dict[str, Any]) -> tuple[float, float, str]:
    """O3's "best": recall DESC, then precision DESC, then language ASC.

    Used with ``min()`` over the NEGATED numerics so the ordering is TOTAL — a tie can never
    depend on ``dict`` insertion order. "Best" makes the bar the HARDEST available, which errs
    conservative on an instrument where *passing is the act*, and it gives ONE auditable
    provenance per row (the demotion twin reads its single parity sample on both metrics too).
    """
    return (-float(cell["silver_recall_floor"]), -float(cell["silver_precision"]), cell["language"])


def resolve_controls(scores: dict[str, Any], cfg: dict | None = None) -> dict[str, dict[str, Any]]:
    """The control record for EVERY cell of one ``scores.json`` — one pack, one matcher, one
    extractor, never across packs.

    Returns ``{cell_key: record}``. A record either carries a control (``control_source``,
    ``control_branch``, per-metric ``control`` values, the pool with its member READINGS) or is
    ``{"skip": "no-control", ...}``.

    **The step ORDER is pinned** (controller call (c), review N1), because getting it wrong is a
    crash rather than a refusal:

    1. resolve the BRANCH first, from the target's source type and its matched-pool SIZE;
    2. build the SELECTED branch's pool;
    3. **if that pool is empty -> ``no-control``, and RETURN before any statistic is computed.**
       :func:`statistics.median` is never called on an empty list, by CONTROL FLOW rather than
       by exception handling. The reachable case is one label short of real: ``standard/en`` at
       ``n_silver`` 163 -> 149 empties the median pool while both html cells keep their single
       sibling, so the "both pools empty" reading would have raised ``StatisticsError``.

    **And the single html sibling is NEVER used as a fallback** once branch B is selected:
    ruling 8 says the thin-pool case goes to the median, so the sibling is not a control.
    """
    from km.claims.silver_promote import FRAME_LABELS, MIN_CELL_N, PROMOTION_METRICS
    from km.claims.strata import EXEMPT_SOURCE_TYPES
    from km.common.lang import first_class

    fc = set(first_class(cfg))
    cells = scores["cells"]

    def pool_member(key: str) -> dict[str, Any]:
        c = cells[key]
        return {
            "cell": key,
            "silver_recall_floor": c["silver_recall_floor"],
            "silver_precision": c["silver_precision"],
            "n_silver": int(c.get("n_silver") or 0),
            "n_claims": int(c.get("n_claims") or 0),
        }

    powered_fc = {
        key
        for key, c in cells.items()
        if c["language"] in fc and _powered(c, MIN_CELL_N, PROMOTION_METRICS)
    }

    out: dict[str, dict[str, Any]] = {}
    for key in sorted(cells):
        target = cells[key]
        if target["language"] in FRAME_LABELS:
            continue  # never a target (refusal 10); resolving a control for it means nothing

        # step 1 — the pools, and then the BRANCH
        matched = sorted(
            k for k in powered_fc if k != key and cells[k]["source_type"] == target["source_type"]
        )
        exempt_target = target["source_type"] in EXEMPT_SOURCE_TYPES
        if exempt_target and len(matched) < MIN_MATCHED_SIBLINGS_FOR_EXEMPT:
            # RULING 8. `thin-pool` WINS at zero siblings too (review n5): it is the ruling's own
            # name for the switch and the empty case is its limit, so a reader can always tell a
            # ruled html switch from an ordinary empty matched pool.
            branch = BRANCH_MEDIAN_THIN
        elif matched:
            branch = BRANCH_MATCHED
        else:
            branch = BRANCH_MEDIAN_EMPTY

        # step 2 — the SELECTED branch's pool. BOTH candidate pools are sized unconditionally
        # (owner ruling RD, session 81, OI-339): the promotion still uses exactly one of them —
        # nothing about the bar, the branch or the verdict changes — but the READ-TIME retire
        # rule in `km.claims.strata` asks whether the CELL has a control pool of adequate
        # breadth on EITHER branch, and only the scorer holds the pack's cell set. Sizing the
        # unselected pool here is what lets every future row answer that from its own
        # `evidence`, with no migration and no second scan of the pack.
        median_candidates = sorted(
            k for k in powered_fc if k != key and cells[k]["source_type"] not in EXEMPT_SOURCE_TYPES
        )
        pool = matched if branch == BRANCH_MATCHED else median_candidates

        # step 3 — empty pool REFUSES, before any statistic
        if not pool:
            out[key] = {
                "skip": "no-control",
                "control_branch": branch,
                "matched_pool_n": len(matched),
                "median_pool_n": len(median_candidates),
                "detail": (
                    f"no usable control: branch {branch} and its pool is empty. Every candidate "
                    f"must be first-class, powered (n_silver and n_claims >= {MIN_CELL_N}), carry "
                    "both metrics and not be this cell itself"
                    + (
                        f". Ruling 8 sent this html/other target to the MEDIAN with "
                        f"{len(matched)} powered same-type sibling(s), so that sibling is NOT a "
                        "fallback control"
                        if branch == BRANCH_MEDIAN_THIN
                        else ""
                    )
                ),
            }
            continue

        members = [pool_member(k) for k in pool]
        record: dict[str, Any] = {
            "control_branch": branch,
            "control_pool": members,
            "control_pool_n": len(members),
            "matched_pool_n": len(matched),
            "median_pool_n": len(median_candidates),
        }
        if branch == BRANCH_MATCHED:
            winner = min(pool, key=lambda k: _rank_key(cells[k]))
            w = cells[winner]
            record.update(
                control_source=CONTROL_MATCHED,
                control_cell=winner,
                control_n_silver=int(w["n_silver"]),
                control_n_claims=int(w["n_claims"]),
                control_rank_key=list(_rank_key(w)),
                control={m: float(w[m]) for m in PROMOTION_METRICS},
            )
        else:
            # The EVEN-POOL rule, accepted deliberately: `statistics.median` of an even pool is
            # the MEAN of the two middle readings — a number no cell produced. The ruling says
            # *median*, and `control_pool`'s member readings are what make the number
            # re-derivable. `statistics.median_low` was REJECTED: it is a different (and
            # strictly harsher) statistic per metric, and the two metrics' low-medians can come
            # from different cells, which is the two-provenance shape O3 already refused.
            record.update(
                control_source=CONTROL_MEDIAN,
                control_cell=None,
                control_n_silver=None,
                control_n_claims=None,
                control_rank_key=None,
                control={
                    m: statistics.median([float(cells[k][m]) for k in pool])
                    for m in PROMOTION_METRICS
                },
            )
        out[key] = record
    return out


def cmd_score(args: argparse.Namespace) -> int:
    result = score_pack(Path(args.pack))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        f"overall deterministic floor recall {result['overall_recall_floor']} over "
        f"{result['n_silver_total']} silver facts on {result['n_chunks']} chunks "
        f"({result['n_claim_rows_raw']} claim rows -> {result['n_claim_rows_deduped']} deduped)"
    )
    print(
        f"{'cell':22s} {'n_silver':>9s} {'recall':>8s} {'n_claims':>9s} {'prec':>8s}  "
        f"{'powered':8s} control"
    )
    for key, cell in result["cells"].items():
        eligible = cell["n_silver"] >= 150 and cell["n_claims"] >= 150
        rec = "-" if cell["silver_recall_floor"] is None else f"{cell['silver_recall_floor']:.4f}"
        pre = "-" if cell["silver_precision"] is None else f"{cell['silver_precision']:.4f}"
        ctl = result["controls"].get(key)
        if ctl is None:
            control = "- (frame label)"
        elif ctl.get("skip"):
            control = f"- ({ctl['skip']}, branch {ctl['control_branch']})"
        else:
            control = (
                f"{ctl['control_source']} {ctl['control_cell'] or '(median)'} "
                f"pool={ctl['control_pool_n']} branch={ctl['control_branch']}"
            )
        print(
            f"{key:22s} {cell['n_silver']:>9d} {rec:>8s} {cell['n_claims']:>9d} {pre:>8s}  "
            f"{'yes' if eligible else 'no':8s} {control}"
        )
    print(f"wrote {out}")
    return 0


def parse_cell_scope(
    specs: Iterable[str],
    known: Iterable[str],
) -> set[str]:
    """Validate a ``--cells`` target scope against the cells the scores file actually holds.

    A malformed spec or a cell the scores do not carry RAISES. Silently writing nothing looks
    exactly like a correctly scoped run that had nothing to say, which is the failure mode a scope
    filter must not have.
    """
    known_set = set(known)
    scope: set[str] = set()
    for spec in specs:
        st, sep, lang = str(spec).partition("/")
        if not sep or not st or not lang:
            raise ValueError(f"cell must be source_type/language, got {spec!r}")
        if spec not in known_set:
            raise ValueError(
                f"cell {spec} is not in the scores file (present: {', '.join(sorted(known_set))})"
            )
        scope.add(str(spec))
    return scope


#: The keys ruling RD (session 81) added to every non-skip control record. A stored `controls`
#: block missing either was written by an older build (OI-483: the session-78 scores file).
_RD_POOL_KEYS = ("matched_pool_n", "median_pool_n")


def _stored_controls_are_current(stored: Any) -> bool:
    """True when a scores file's stored ``controls`` can be read as they stand.

    False for an absent/empty block and for one written before ruling RD — any non-skip record
    lacking a pool size. The caller then recomputes with :func:`resolve_controls`, which reads
    ``cells`` alone, so an old file assembles exactly as the same file re-scored today.
    """
    if not stored or not isinstance(stored, dict):
        return False
    return all(
        all(k in c for k in _RD_POOL_KEYS)
        for c in stored.values()
        if isinstance(c, dict) and not c.get("skip")
    )


def _refuse_if_stored_controls_disagree(stored: Any, fresh: dict[str, dict[str, Any]]) -> None:
    """Raise ``ValueError`` (named OI-483) when a pre-RD stored ``controls`` block disagrees with
    today's derivation on anything it DID store.

    The recompute may only ADD the pool sizes an older build never wrote; it must never silently
    override a stored reading. Compared: the cell set, skip-vs-control status, and — on every
    non-skip record — each key the stored record carries (``control``, ``control_branch``,
    ``control_cell``, ``control_pool``, ``matched_pool_n`` …). On a mismatch the pack is to be
    re-scored, which writes a current block.
    """
    if not isinstance(stored, dict):
        raise ValueError(f"OI-483: stored controls are not a mapping ({type(stored).__name__})")
    if set(stored) != set(fresh):
        diff = sorted(set(stored) ^ set(fresh))
        raise ValueError(
            f"OI-483: the stored controls' cell set differs from today's derivation ({diff}); "
            "re-score the pack"
        )
    for key in sorted(stored):
        old, new = stored[key], fresh[key]
        if not isinstance(old, dict):
            raise ValueError(f"OI-483: stored control for {key} is not a record; re-score the pack")
        if bool(old.get("skip")) != bool(new.get("skip")):
            raise ValueError(
                f"OI-483: stored control for {key} disagrees with today's derivation on skip "
                f"(stored {old.get('skip')!r}, derived {new.get('skip')!r}); re-score the pack"
            )
        if old.get("skip"):
            continue  # the assembly reads only `detail` off a skip record
        bad = sorted(k for k in old if k not in new or old[k] != new[k])
        if bad:
            raise ValueError(
                f"OI-483: stored control for {key} disagrees with today's derivation on "
                f"{', '.join(bad)}; re-score the pack"
            )


def withhold_ruling_trusted(
    rows: list[dict[str, Any]], skipped: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Writer refusal 12's harness half, applied at the WRITE site only (lane s143-trustrule, review m3; owner
    rulings R-143-76 / R-143-77 / R-143-80). A language in km.toml ``[strata].trusted_by_ruling`` gets NO promotion
    row, passing or failing — its figures are report-only — and the writer refuses a whole batch that names one, so
    a mixed en / ru / zh pack could never be written. This drops such rows from what ``write-gates`` hands the
    writer and adds one ``ruling-trusted`` skip per cell, so the omission is printed by name.

    DELIBERATELY NOT inside :func:`assemble_promotion_rows`: that function is also the DRY READING (the pinned G.7
    instrument ``g7_reading.read_one`` and the report-only real-document re-checks call it), and "report-only" means
    the reading stays computable. The dry assembly therefore stays a pure function of the scores file, whatever
    km.toml says; only the write withholds. The rows' control fields are untouched (a withheld cell still served
    as a control for the others when the bars were resolved)."""
    from km.claims.strata import trusted_by_ruling

    ruled = trusted_by_ruling()
    kept = [r for r in rows if r["language"] not in ruled]
    held = sorted({(r["source_type"], r["language"]) for r in rows if r["language"] in ruled})
    extra = [
        {
            "cell": f"{st}/{code}",
            "source_type": st,
            "language": code,
            "reason": "ruling-trusted",
            "detail": (
                f"`{code}` is trusted BY OWNER RULING (km.toml [strata].trusted_by_ruling): its figures are "
                "report-only, so no row is written for it — passing or failing; the reading stays in the "
                "scores file"
            ),
        }
        for st, code in held
    ]
    return kept, [*skipped, *extra]


def assemble_promotion_rows(
    scores: dict[str, Any],
    *,
    rule_id: str | None = None,
    cells: Iterable[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split a ``scores.json`` into ``(rows the writer can accept, skipped cells + why)``.

    **Why a filter here at all** (review fold round 3, F9). The writer refuses a BATCH, not a
    row: one under-powered cell (refusal 1), one ``und``/``mixed`` cell (refusal 10) or one
    thin-pool FAIL (refusal 11) kills the whole promotion, by design — "NO ROW" is the fail-safe
    on an instrument where *passing is the act*. This function used not to exist and
    ``write-gates`` handed the writer every cell in the file, so on its OWN scorer output the
    promotion could never reach a verdict: the scorer→writer seam did not work end to end. The
    refusals stay the mechanism (they still fire, and they are still what a careless caller
    hits); the filter is what makes the shipped pipeline runnable, and the skip table is what
    makes the omission visible instead of silent.

    Pure: no database, no import-time cost beyond ``km.claims``. The reasons mirror the writer's
    refusals ONE FOR ONE — ``under-powered`` (refusal 1), ``unmeasured`` (refusal 8),
    ``no-control`` (refusal 8 via a ``None`` bar), ``frame-label`` (refusal 10) and
    ``fail-report-only`` (refusal 11) — and nothing else, so the harness can never become a
    second, quieter policy about which cells may be promoted. ``exempt`` (refusal 2) is GONE:
    D-IMPL-273 lifted it and ``html``/``other`` cells are promotion TARGETS.

    **And the harness never derives its own verdict** (review N2). ``fail-report-only`` needs to
    know whether a row FAILS, and it finds out through **the REGISTERED rule's own**
    ``threshold_for`` and the SAME ``float32(measured) >= float32(bar)`` comparison ``_decide``
    uses (:func:`km.claims.strata_margin.float32`) — never a second implementation. A test puts a
    reading exactly on the float32 boundary and asserts the two agree.

    ``rule_id`` names that rule. ``write-gates`` passes the id it is about to write under, so the
    skip and the writer read the SAME bar; ``score`` (and any caller that just wants the rows)
    omits it and falls back to :func:`km.claims.silver_promote.matched_control_bar`, which is
    ``silver-matched-control-v1``'s ``threshold_for``. Code review m2: with one rule registered
    the two are the same function, but a ``…-v2`` carrying a different bar would otherwise make
    the harness's ``fail-report-only`` decision disagree with the writer's verdict.

    **The P1 skip is WHOLE-CELL, deliberately.** Refusal 9 is both-metrics-or-neither, so
    dropping only the failing ROW would hand the writer a half-measured cell and kill the batch
    on a different refusal. Skipping the cell is both the fail-safe direction and the one that
    keeps the mirror exact.

    **``cells`` — the TARGET SCOPE, and the one skip reason that is NOT a writer refusal**
    (controller ruling, session 81). Everything above mirrors a refusal; this does not, and it is
    labelled ``out-of-scope`` so no reader can mistake a cell the CALLER left out for a cell the
    instrument refused. It exists because a pack may have to be scored WIDER than it is written:
    tranche 2's RU targets need the combined tranche-1 + tranche-2 pack to get the median pool the
    either-branch retire rule reads, but re-writing the 14 tranche-1 rows under a new pack sha, a
    new run id and — for four of them — a *changed control population* is exactly the pack surgery
    the pre-registration warns about (their controls shift: ``techdoc/en`` and ``textbook/en`` fall
    from a median pool of 5 to a matched pool of 1 against the new RU cells).

    **It narrows TARGETS only, never the control population.** ``resolve_controls`` still runs over
    the WHOLE ``scores`` file above, so a scoped row's bar, ``control_cell``, ``control_branch``,
    ``control_pool`` and ``control_pool_n`` are byte-identical to what the unfiltered run would
    have computed — pinned by
    ``test_the_cell_filter_narrows_the_TARGETS_and_never_the_CONTROL_population``. A filter that
    reached the pool would change the very number it exists to preserve. It can only ever NARROW,
    it is named on the command line, and every cell it drops is printed in the skip table.
    """
    from km.claims.silver_promote import (
        FRAME_LABELS,
        MIN_CELL_N,
        PROMOTION_METRICS,
        RULES,
        matched_control_bar,
        min_control_pool_for_fail,
    )
    from km.claims.strata_margin import float32

    # m2 — the BAR is the registered rule's, so the skip can never disagree with the writer.
    rule = RULES.get(rule_id) if rule_id else None
    threshold_for = rule.threshold_for if rule is not None else matched_control_bar

    # The control population is the WHOLE scores file, always — `cells` narrows TARGETS only.
    # OI-483: stored controls are used only when they carry BOTH pool sizes; an older build's
    # block is recomputed from `cells` (the same derivation a fresh `score` stores) and REFUSED by
    # name if the recompute disagrees with anything the old block did store (Fable r1 MINOR-1).
    stored = scores.get("controls")
    if _stored_controls_are_current(stored):
        controls = stored
    else:
        controls = resolve_controls(scores)
        if stored:
            _refuse_if_stored_controls_disagree(stored, controls)
    scope = parse_cell_scope(cells, scores["cells"]) if cells is not None else None

    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    def skip(key: str, cell: dict[str, Any], reason: str, detail: str) -> None:
        skipped.append(
            {
                "cell": key,
                "source_type": cell["source_type"],
                "language": cell["language"],
                "reason": reason,
                "detail": detail,
            }
        )

    for key in sorted(scores["cells"]):
        cell = scores["cells"][key]
        n_silver = int(cell.get("n_silver") or 0)
        n_claims = int(cell.get("n_claims") or 0)
        if scope is not None and key not in scope:
            # NOT a writer refusal — a caller-declared target scope. See the docstring.
            skip(
                key,
                cell,
                "out-of-scope",
                "outside the target scope this run declared with --cells; its control reading "
                "still contributes to every in-scope cell's bar, and its own gate row is left "
                "exactly as it stands",
            )
            continue
        if cell["language"] in FRAME_LABELS:  # writer refusal 10
            skip(
                key,
                cell,
                "frame-label",
                f"`{cell['language']}` is a FRAME label, not a language — an abstention (`und`) "
                "or an en/ru rollup (`mixed`); no tier places it and no first-class control of "
                "the same language family exists for it",
            )
            continue
        if n_silver < MIN_CELL_N or n_claims < MIN_CELL_N:  # writer refusal 1
            skip(
                key,
                cell,
                "under-powered",
                f"n_silver={n_silver}, n_claims={n_claims}; both must be >= {MIN_CELL_N}",
            )
            continue
        missing = [m for m in PROMOTION_METRICS if cell.get(m) is None]
        if missing:  # writer refusal 9 — the WHOLE cell, never half of it (L1 F13)
            skip(
                key,
                cell,
                "unmeasured",
                f"no reading for {', '.join(missing)}; a promotion writes BOTH "
                f"{list(PROMOTION_METRICS)} for a cell or neither (refusal 9), because "
                "cell_state is bool_or over the rows that exist and a half-sent cell LIGHTS",
            )
            continue
        control = controls.get(key) or {"skip": "no-control", "detail": "no control record"}
        if control.get("skip"):  # writer refusal 8, via a None bar
            skip(key, cell, "no-control", control["detail"])
            continue

        pool_n = int(control["control_pool_n"])
        branch = control["control_branch"]
        need = min_control_pool_for_fail(branch)
        cell_rows: list[dict[str, Any]] = []
        report_only: list[str] = []
        for metric in PROMOTION_METRICS:
            measured = float(cell[metric])
            ctl = float(control["control"][metric])
            # OI-346: the cluster SE of the MARGIN (target − control), resampled jointly over
            # both sides' documents. None when the scores file carries no tallies (a file
            # written by an older build) — the row then says "not recorded" rather than
            # inventing a number.
            se = margin_se(scores, key, metric, control)
            bar = threshold_for({"control": ctl})
            assert bar is not None  # a finite control always yields a bar (§2.2)
            passing = float32(measured) >= float32(bar)
            if not passing and pool_n < need:
                report_only.append(f"{metric} {measured:.4f} < bar {bar:.4f} (control {ctl:.4f})")
            cell_rows.append(
                {
                    "source_type": cell["source_type"],
                    "language": cell["language"],
                    "stage": "extraction",
                    "metric": metric,
                    "measured": measured,
                    # NO `threshold`, NO `passing` (review fold round 2, F1). The RULE supplies
                    # the bar (`PromotionRule.threshold_for`) and the writer DERIVES the
                    # verdict. The placeholders that used to sit here (`threshold: None,
                    # passing: True`) were exactly the row shape that reads LIT while bypassing
                    # the OI-182 margin guard, which requires a non-NULL threshold.
                    "control": ctl,
                    "control_source": control["control_source"],
                    "control_branch": control["control_branch"],
                    "control_cell": control["control_cell"],
                    "control_n_silver": control["control_n_silver"],
                    "control_n_claims": control["control_n_claims"],
                    "control_pool": control["control_pool"],
                    "control_pool_n": pool_n,
                    # BOTH pool SIZES, for the read-time retire rule only (OI-339 ruling RD).
                    # The bar, the branch and the verdict are untouched; `control_pool_n` stays
                    # the SELECTED branch's size and writer refusal 11c checks the two agree.
                    "matched_pool_n": control["matched_pool_n"],
                    "median_pool_n": control["median_pool_n"],
                    "control_rank_key": control["control_rank_key"],
                    # REPORT-ONLY (P2): the writer re-derives `threshold` and `passing` from the
                    # rule and never reads this. It exists because ruling 8 requires the margin
                    # to be reported per row.
                    "margin": round(measured - bar, 6),
                    # OI-346, REPORT-ONLY and carried onto the row's `evidence` through
                    # `silver_promote._EVIDENCE_PASSTHROUGH` (the writer folds it; `_decide`
                    # never reads it — the metamorphic test pins that). A margin smaller than
                    # ONE cluster SE of itself is inside this pack's own sampling noise, and a
                    # bar cleared by less than the noise is not evidence. The keys are emitted
                    # HERE because `write_promotion` folds `row[key]`: the passthrough tuple
                    # alone carries nothing (round-2 R2-1).
                    "ci": (cell.get("ci") or {}).get(metric),
                    "margin_se": se,
                    "margin_report_only": (
                        None
                        if se is None
                        else abs(measured - bar) < MARGIN_REPORT_ONLY_SE_MULTIPLE * se
                    ),
                    "n_silver": cell["n_silver"],
                    "n_claims": cell["n_claims"],
                    "chunks": cell["chunks"],
                }
            )
        if report_only:  # writer refusal 11 — P1
            skip(
                key,
                cell,
                "fail-report-only",
                f"{'; '.join(report_only)}; control_pool_n={pool_n} < {need} on branch "
                f"{branch}, so the FAIL direction is REPORT-ONLY (power condition P1). A degrade "
                "whose bar rests on too few powered cells is not auditable; a PASSING reading "
                "would still have been written. The WHOLE cell is dropped because refusal 9 is "
                "both-metrics-or-neither",
            )
            continue
        rows.extend(cell_rows)
    return rows, skipped


def format_skip_table(skipped: list[dict[str, Any]]) -> str:
    """The cells that were NOT sent, and why — printed before the write either way."""
    if not skipped:
        return "skipped: none — every cell in the scores file is eligible"
    lines = [f"{'skipped cell':22s} {'reason':17s} why"]
    lines += [f"{s['cell']:22s} {s['reason']:17s} {s['detail']}" for s in skipped]
    return "\n".join(lines)


#: What LANDED, read back inside the writing transaction — including the GENERATED `marginal`
#: column, which no caller can compute (review fold round 3, F12).
#:
#: Keyed on the PRIMARY-KEY TUPLES ACTUALLY SENT, not on `eval_run_id` (L1 F14). The run id is
#: `silver-real:<pack sha[:12]>:<day>:<extractor>:<rule>:<revision>` — NOT unique per invocation,
#: so two `write-gates` runs on the same pack, day, extractor and rule share one, and the old
#: `WHERE eval_run_id = :run` printed the FIRST run's rows as if they were this one's. `eval_run_id`
#: is still SELECTED so the caller can assert every read-back row carries this run's id, which
#: catches a stale row upserted under the same primary key (review m4).
_WRITTEN_SQL = (
    "SELECT g.source_type::text AS source_type, g.language, g.metric, g.measured, g.threshold,"
    "       g.passing, g.marginal, g.trust, g.eval_run_id"
    "  FROM km.strata_gates g"
    "  JOIN unnest(CAST(:sts AS text[]), CAST(:langs AS text[]), CAST(:metrics AS text[]))"
    "         AS want(source_type, language, metric)"
    "    ON g.source_type::text = want.source_type"
    "   AND g.language = want.language"
    "   AND g.metric = want.metric"
    " WHERE g.stage = 'extraction'"
    " ORDER BY 1, 2, 3"
)


def write_promotion(
    conn: Any,
    rows: list[dict[str, Any]],
    *,
    scores: dict[str, Any],
    rule: str,
    day: str,
    actor: str,
) -> dict[str, Any]:
    """Write the eligible rows through the SRC writer and read the verdict back.

    The verdict is read from the TABLE, not from what the harness sent: the bar comes from the
    rule and ``passing`` is derived inside :func:`km.claims.silver_promote.write_silver_gate_rows`
    (fold round 2, F1), and ``marginal`` is a generated column. Anything this tool printed from
    its own inputs would be a guess about the write rather than a report of it.
    """
    from sqlalchemy import text

    from km.claims.silver_promote import silver_run_id, write_silver_gate_rows

    run_id = silver_run_id(scores["pack_sha256"], day, rule_id=rule)
    flips = write_silver_gate_rows(
        conn,
        rows,
        eval_run_id=run_id,
        rule_id=rule,
        pack_sha256=scores["pack_sha256"],
        actor=actor,
    )
    written = [
        dict(r)
        for r in conn.execute(
            text(_WRITTEN_SQL),
            {
                "sts": [r["source_type"] for r in rows],
                "langs": [r["language"] for r in rows],
                "metrics": [r["metric"] for r in rows],
            },
        )
        .mappings()
        .all()
    ]
    if len(written) != len(rows):
        raise RuntimeError(
            f"read back {len(written)} rows for the {len(rows)} sent: the verdict table would "
            "report a write that did not happen (L1 F14)"
        )
    stale = sorted({r["eval_run_id"] for r in written} - {run_id})
    if stale:
        raise RuntimeError(
            f"read back row(s) carrying eval_run_id {stale} rather than {run_id!r}: a row under "
            "the same primary key was NOT overwritten by this run, so the verdict printed below "
            "would be another run's (review m4)"
        )
    return {"rows": len(rows), "flips": flips, "eval_run_id": run_id, "written": written}


def format_verdict_table(written: list[dict[str, Any]]) -> str:
    """Per-row ``measured / bar / passing / marginal`` — the numbers the pre-registration says
    an operator must see, taken from the rows that actually landed."""
    lines = [f"{'cell':22s} {'metric':22s} {'measured':>9s} {'bar':>7s} {'verdict':>9s}"]
    for r in written:
        verdict = "PASS" if r["passing"] else "FAIL"
        if r["passing"] and r["marginal"]:
            verdict = "PASS(marg)"
        lines.append(
            f"{r['source_type'] + '/' + r['language']:22s} {r['metric']:22s} "
            f"{r['measured']:>9.4f} {r['threshold']:>7.4f} {verdict:>9s}"
        )
    return "\n".join(lines)


def cmd_write_gates(args: argparse.Namespace) -> int:
    """Hand the verdict to the SRC write path, which owns every refusal.

    Refuses BEFORE any database contact when the scores file is not one this tool wrote, when
    no promotion rule is registered, and when no cell is eligible — so a refusal never depends
    on a live connection (the ``lang_spot_check.write_gates_refusal`` pattern).
    """
    from km.claims.silver_promote import RULES
    from km.common.db import make_engine

    scores = json.loads(Path(args.scores).read_text(encoding="utf-8"))
    for key in ("pack_sha256", "cells", "matcher"):
        if key not in scores:
            print(
                f"REFUSED: {args.scores} has no {key!r} block — not a scores.json", file=sys.stderr
            )
            return 2

    # Harness-side twin of the writer's refusal 4, so the refusal does not depend on a live
    # database connection (the `lang_spot_check.write_gates_refusal` pattern). The WRITER's
    # refusal is still the mechanism — this one only makes the message readable.
    if args.rule not in RULES:
        print(
            f"REFUSED: no promotion rule {args.rule!r} is registered "
            f"(registered: {sorted(RULES) or 'none'}). km.claims.silver_promote.RULES ships "
            "EMPTY by decision (D-IMPL-240 A4, binding A4-1): the owner pins the promotion rule "
            "at the E-final pre-registration. See eval/packs/strata-silver/PREREG-strata-silver.md.",
            file=sys.stderr,
        )
        return 2

    # m2: name the rule we are about to WRITE under, so the `fail-report-only` skip reads the
    # same bar the writer will. The refusal above has already established that it is registered.
    # `--cells` narrows the TARGETS (never the control population) — a bad cell refuses HERE,
    # before any database contact, like every other refusal in this command.
    try:
        rows, skipped = assemble_promotion_rows(scores, rule_id=args.rule, cells=args.cells)
    except ValueError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    rows, skipped = withhold_ruling_trusted(
        rows, skipped
    )  # writer refusal 12 (R-143-76 / R-143-77)
    if args.cells:
        print(f"TARGET SCOPE (--cells): {', '.join(sorted(args.cells))}")
    print(format_skip_table(skipped))
    if not rows:
        print(
            f"REFUSED: nothing to promote — 0 of {len(scores['cells'])} cells eligible "
            "(see the skip table above)",
            file=sys.stderr,
        )
        return 2

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = make_engine()
    with engine.begin() as conn:
        result = write_promotion(
            conn, rows, scores=scores, rule=args.rule, day=args.day, actor=args.actor
        )
    print(format_verdict_table(result["written"]))
    print(
        json.dumps(
            {
                "rows": result["rows"],
                "skipped_cells": len(skipped),
                "flips": result["flips"],
                "eval_run_id": result["eval_run_id"],
            },
            indent=2,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("score", help="score a frozen silver pack per cell (no DB, no model)")
    s.add_argument("--pack", default="eval/silver/fable-real")
    s.add_argument("--out", default="eval/reports/session-74/a4-trust-silver/scores.json")
    s.set_defaults(func=cmd_score)

    w = sub.add_parser("write-gates", help="apply a pre-registered rule and WRITE (refuses today)")
    w.add_argument("--scores", required=True)
    w.add_argument("--rule", required=True, help="a rule_id registered in silver_promote.RULES")
    w.add_argument("--day", required=True, help="YYYY-MM-DD, stamped into the eval_run_id")
    w.add_argument("--actor", default="system")
    w.add_argument(
        "--cells",
        nargs="+",
        default=None,
        help="write ONLY these source_type/language cells. The control population stays the WHOLE "
        "scores file, so every written bar is what the unfiltered run would have computed; cells "
        "left out keep their existing gate rows untouched. Use when a pack must be SCORED wider "
        "than it is WRITTEN.",
    )
    w.set_defaults(func=cmd_write_gates)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
