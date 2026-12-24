"""OI-341 re-pool DIFF — what the W8-2 step-5 re-pool changed, and what it costs to label.

The re-pool (session 86, seed 86, 105 queries) replaces the session-81 pool (seed 81, 98
queries). PREREG-oi341 §13 / the step-5 plan §1 rule 5 say the round re-labels the AFFECTED
judgments only: a ``(qid, chunk_id)`` pair already carrying a pass-1 record **and** a pass-2
verdict keeps them; a pair NEW to the pool goes through pass 1 -> pass 2 -> pass 3; a pair that
LEFT is dropped from the pack (and counted, never deleted).

This tool MEASURES that partition before a single shard is cut (plan §1 rule 6, trap 6): the
labelling volume is a measurement, not an estimate, and ``pool-diff.md`` is what the controller
re-pre-registers PREREG-oi341 §6 on.

Two things it is careful about:

* **A kept pair's pass-2 verdict is keyed by a SALTED id.** ``oi341_shards.pass2`` re-mints every
  pass-2 label id as ``mint_label_id(qid, chunk_id, salt=<per-lane nonce>)``; the plain pass-1 id
  never appears in an audit file. The translation is rebuilt exactly as the fold rebuilds it
  (``oi341_gold_fold.verdict_id_map_from_registry``) from the session-81 canary registry over the
  OLD pool's pairs. Without the registry no kept pair could be SHOWN to carry a translatable
  verdict and rule 5 would collapse into a full re-label (plan MAJOR-3).
* **A canary SOURCE id carries no verdict of its own** — the verdict on a replaced record belongs
  to the canary. Such a pair is reported ``canary_replaced``, never ``MISSING`` (the fold's
  ``MISSING`` inflation is the plan's MAJOR-2).

The only DB work is one bounded assertion (plan lane P step 3, trap 5): every NEW pair's pooled
text must still be the clone's chunk text. A mismatch is a SUBSTRATE change masquerading as a
pool change, and the tool refuses. OI-201 posture: ``SET TRANSACTION READ ONLY``, ``SET LOCAL
statement_timeout``, conservative ``work_mem``, ``WHERE chunk_id = ANY(...)`` in batches of 500 —
index-backed and bounded, never a scan.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:  # the sibling tools are imported, never re-spelled
    sys.path.insert(0, str(_HERE))

from oi341_gold_fold import verdict_id_map_from_registry  # noqa: E402
from oi341_shards import mint_label_id  # noqa: E402

CHUNK_BATCH = 500
RELEVANT_GRADE = 2
#: the two RANDOM-NEGATIVE arms. A candidate whose `sources` are entirely these was drawn by the
#: seed, not by a retrieval arm — so a pair that is `new` only because the seed moved 81 -> 86 is a
#: SEED artefact, not evidence that the arms saw the corpus differently (review MAJOR-1).
NEGATIVE_ARMS = frozenset({"negatives_corpus", "negatives_same_doc"})
#: the candidate fields a KEPT pair must carry identically in both pools: the S81 verdicts were made
#: against the OLD pool's text, so a kept pair whose text moved is a substrate change wearing a
#: "kept" label (review MINOR-4).
KEPT_PARITY_FIELDS = (
    "text",
    "doc",
    "source_type",
    "language",
    "section_path",
    "kind",
    "sha256",
    "char_start",
    "char_end",
)
Pair = tuple[str, str]


# ---------------------------------------------------------------------------
# inputs
# ---------------------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in Path(path).read_text(encoding="utf-8").split("\n"):
        if line.strip():
            rows.append(json.loads(line))
    return rows


def read_many(paths: list[Path]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in paths:
        out.extend(read_jsonl(path))
    return out


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def pool_pairs(pool: list[dict[str, Any]]) -> dict[str, set[str]]:
    """``qid -> {chunk_id}``."""
    return {str(e["qid"]): {str(c["chunk_id"]) for c in e.get("candidates", [])} for e in pool}


def pool_candidates(pool: list[dict[str, Any]]) -> dict[Pair, dict[str, Any]]:
    return {(str(e["qid"]), str(c["chunk_id"])): c for e in pool for c in e.get("candidates", [])}


def pool_meta(pool: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(e["qid"]): e for e in pool}


# ---------------------------------------------------------------------------
# the partition
# ---------------------------------------------------------------------------


def classify(
    old: list[dict[str, Any]], new: list[dict[str, Any]]
) -> dict[str, dict[str, list[str]]]:
    """Per query: ``kept`` / ``new`` / ``left`` chunk-id lists.

    A qid present only in the NEW pool has every pair ``new`` and no ``kept``/``left``; a qid
    present only in the OLD pool has every pair ``left``. Lists are sorted so the artefact is
    byte-stable across runs.
    """
    old_pairs, new_pairs = pool_pairs(old), pool_pairs(new)
    out: dict[str, dict[str, list[str]]] = {}
    for qid in sorted(set(old_pairs) | set(new_pairs)):
        o, n = old_pairs.get(qid, set()), new_pairs.get(qid, set())
        out[qid] = {"kept": sorted(o & n), "new": sorted(n - o), "left": sorted(o - n)}
    return out


def arm_class(candidate: Mapping[str, Any]) -> str:
    """``negatives_only`` or ``arm_touched`` — WHICH MOVER put this pair in the pool.

    A candidate drawn ONLY by the 5 + 5 random negatives changes with the pool SEED; one any
    retrieval arm touched changes only if the arm saw the corpus differently. Reporting the new
    and left pairs by stratum and kind alone conflates the two, and the aggregate then reads as
    "the re-pool perturbed the carried queries" when the arms were byte-identical on them
    (review MAJOR-1).
    """
    sources = {str(s) for s in (candidate.get("sources") or [])}
    return "negatives_only" if sources and sources <= NEGATIVE_ARMS else "arm_touched"


def arm_churn_on_carried_queries(
    old: list[dict[str, Any]], new: list[dict[str, Any]]
) -> dict[str, dict[str, int]]:
    """Per ARM, the symmetric difference of its ``(qid, chunk_id)`` set on the CARRIED queries.

    Restricted to the queries both pools hold, so an added query cannot masquerade as arm churn.
    ``swapped_in`` is the arm's pairs only the NEW pool has, ``swapped_out`` only the OLD pool,
    ``queries_touched`` the carried queries where either is non-empty. An arm reading 0/0/0 did
    not move at all — that is the finding, not a gap.
    """
    old_meta, new_meta = pool_pairs(old), pool_pairs(new)
    carried = set(old_meta) & set(new_meta)

    def by_arm(pool: list[dict[str, Any]]) -> dict[str, set[Pair]]:
        out: dict[str, set[Pair]] = {}
        for entry in pool:
            qid = str(entry["qid"])
            if qid not in carried:
                continue
            for cand in entry.get("candidates", []):
                for source in cand.get("sources") or []:
                    out.setdefault(str(source), set()).add((qid, str(cand["chunk_id"])))
        return out

    old_arms, new_arms = by_arm(old), by_arm(new)
    churn: dict[str, dict[str, int]] = {}
    for arm in sorted(set(old_arms) | set(new_arms)):
        o, n = old_arms.get(arm, set()), new_arms.get(arm, set())
        churn[arm] = {
            "old_pairs_on_carried_queries": len(o),
            "new_pairs_on_carried_queries": len(n),
            "swapped_in": len(n - o),
            "swapped_out": len(o - n),
            "queries_touched": len({q for q, _c in (n - o) | (o - n)}),
        }
    return churn


def assert_kept_pair_parity(
    old: list[dict[str, Any]],
    new: list[dict[str, Any]],
    partition: dict[str, dict[str, list[str]]],
) -> dict[str, Any]:
    """Refuse unless every KEPT pair's candidate is field-identical in both pool FILES.

    No DB: this is a file-vs-file assertion. A kept pair carries its S81 pass-1 grade and pass-2
    verdict forward, and those were made against the OLD pool's text — so a kept pair whose text
    (or doc / source_type / language / section_path / kind / offsets) moved is a substrate change
    wearing a "kept" label, and the carry-forward would be invalid (review MINOR-4).
    """
    old_cands, new_cands = pool_candidates(old), pool_candidates(new)
    mismatched: list[dict[str, Any]] = []
    kept = [(q, c) for q, part in partition.items() for c in part["kept"]]
    for key in kept:
        o, n = old_cands.get(key), new_cands.get(key)
        if o is None or n is None:  # unreachable for a kept pair; a guard, not a branch
            mismatched.append({"qid": key[0], "chunk_id": key[1], "fields": ["absent"]})
            continue
        moved = [f for f in KEPT_PARITY_FIELDS if o.get(f) != n.get(f)]
        if moved:
            mismatched.append({"qid": key[0], "chunk_id": key[1], "fields": moved})
    if mismatched:
        raise SystemExit(
            f"REFUSED: {len(mismatched)} KEPT pair(s) differ between the two pool files "
            f"({KEPT_PARITY_FIELDS}). A kept pair carries its S81 grade and verdict forward; a "
            f"moved candidate is a SUBSTRATE change wearing a 'kept' label. "
            f"first={mismatched[:3]}"
        )
    return {"kept_pairs_compared": len(kept), "fields": list(KEPT_PARITY_FIELDS), "mismatched": 0}


# ---------------------------------------------------------------------------
# the labelled state of a pair
# ---------------------------------------------------------------------------


def label_state(
    *,
    old_pool: list[dict[str, Any]],
    silver: list[dict[str, Any]],
    pass1: list[dict[str, Any]],
    pass2: list[dict[str, Any]],
    additions: list[dict[str, Any]],
    pass3: list[dict[str, Any]],
    registry: dict[str, Any],
) -> dict[Pair, dict[str, Any]]:
    """The labelled state of every OLD-pool pair that has a pass-1 record, by ``(qid, chunk_id)``.

    ``pass2_verdict`` is the audit verdict TRANSLATED through the registry's salted->plain map,
    exactly as ``oi341_gold_fold.assemble`` translates it. ``canary_replaced`` marks a pair whose
    plain pass-1 id a canary replaced: its verdict belongs to the canary, so the pair carries no
    verdict of its own and would have to be re-audited if it were ever re-labelled.
    """
    id_map, canary_source_ids = verdict_id_map_from_registry(registry, old_pool)

    def translate(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return {str(id_map.get(str(r["label_id"]), r["label_id"])): r for r in rows}

    pass2_by_plain = {k: str(r.get("verdict", "")) for k, r in translate(pass2).items()}
    pass3_by_plain = {k: str(r.get("verdict", "")) for k, r in translate(pass3).items()}
    additions_by_plain = translate(additions)
    silver_ids = {str(r["label_id"]): r for r in silver}

    state: dict[Pair, dict[str, Any]] = {}
    for record in pass1:
        qid, chunk_id = str(record["qid"]), str(record["chunk_id"])
        plain = str(record.get("label_id") or mint_label_id(qid, chunk_id))
        is_canary_source = plain in canary_source_ids
        silver_row = silver_ids.get(plain)
        addition = additions_by_plain.get(plain)
        verdict = None if is_canary_source else pass2_by_plain.get(plain)
        state[(qid, chunk_id)] = {
            "label_id": plain,
            "pass1_grade": record.get("grade"),
            "pass2_verdict": verdict,
            "canary_replaced": is_canary_source,
            "translatable_pass2": (not is_canary_source) and plain in pass2_by_plain,
            "in_silver_final": silver_row is not None,
            "silver_grade": None if silver_row is None else silver_row.get("grade"),
            "disputed": (not is_canary_source) and verdict is not None and verdict != "OK",
            "addition_grade": None if addition is None else addition.get("grade"),
            "addition_pass3_verdict": None if addition is None else pass3_by_plain.get(plain),
        }
    return state


# ---------------------------------------------------------------------------
# the drift assertion (the only DB work)
# ---------------------------------------------------------------------------


def drift_verdict(want: dict[str, str], seen: dict[str, str], db_name: str) -> dict[str, Any]:
    """The pure half of the drift assertion: compare, or refuse.

    Split out of the fetch so both refusal branches are reachable without a database (review
    MINOR-3). ``want`` is ``chunk_id -> sha256(pooled text)``, ``seen`` what the clone returned.
    """
    if db_name == "km":
        raise SystemExit(
            "REFUSED: the drift assertion never runs on the working DB `km` — name the clone. "
            "(current_database() said 'km'; the DSN spelling is not the authority.)"
        )
    missing = sorted(cid for cid in want if cid not in seen)
    mismatched = sorted(cid for cid in want if cid in seen and seen[cid] != want[cid])
    if missing or mismatched:
        raise SystemExit(
            f"REFUSED: chunk-text drift on {db_name} — {len(missing)} NEW-pair chunk(s) absent, "
            f"{len(mismatched)} with a different text sha. A drift is a SUBSTRATE change, not a "
            f"pool change: the kept/new partition is void. "
            f"first absent={missing[:3]} first mismatched={mismatched[:3]}"
        )
    return {
        "database": db_name,
        "new_pair_chunks_checked": len(want),
        "batches": (len(want) + CHUNK_BATCH - 1) // CHUNK_BATCH,
        "absent": 0,
        "mismatched": 0,
        "posture": "READ ONLY, statement_timeout 60s, work_mem 16MB, chunk_id = ANY(...) only",
    }


def assert_no_text_drift(dsn: str, candidates: dict[Pair, dict[str, Any]]) -> dict[str, Any]:
    """Refuse unless every NEW pair's pooled text is still the clone's chunk text.

    One ``WHERE chunk_id = ANY(:ids)`` per batch of :data:`CHUNK_BATCH` inside a READ ONLY
    transaction with a statement timeout and a conservative ``work_mem`` (OI-201): index-backed
    and bounded, never a scan. A drift is a substrate change, not a pool change, and voids the
    kept/new partition — so it raises.
    """
    from sqlalchemy import bindparam, create_engine, text

    want = {
        chunk_id: sha256_text(str(cand.get("text") or ""))
        for (_qid, chunk_id), cand in candidates.items()
    }

    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(url, pool_pre_ping=True, future=True)
    stmt = text(
        "SELECT chunk_id::text AS chunk_id, "
        "encode(sha256(convert_to(text, 'UTF8')), 'hex') AS sha "
        "FROM km.chunks WHERE chunk_id = ANY(:ids)"
    ).bindparams(bindparam("ids"))

    seen: dict[str, str] = {}
    ids = sorted(want)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '60s'"))
            conn.execute(text("SET LOCAL work_mem = '16MB'"))
            db_name = str(conn.execute(text("SELECT current_database()")).scalar_one())
            if db_name == "km":  # the ASSERTION, before a single batch (review MINOR-1)
                drift_verdict(want, {}, db_name)
            for start in range(0, len(ids), CHUNK_BATCH):
                batch = ids[start : start + CHUNK_BATCH]
                for row in conn.execute(stmt, {"ids": batch}).mappings():
                    seen[str(row["chunk_id"])] = str(row["sha"])
    finally:
        engine.dispose()

    return drift_verdict(want, seen, db_name)


# ---------------------------------------------------------------------------
# the report
# ---------------------------------------------------------------------------


def _as_int(value: Any) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return -1


def _census(pairs: list[Pair], state: dict[Pair, dict[str, Any]]) -> dict[str, Any]:
    known = [state[k] for k in pairs if k in state]
    # A canary-replaced pair HAS a pass-1 grade and NO verdict of its own. Plan rule 5 is silent on
    # the class (it covers "record AND verdict -> keep" and "new -> label"), so the cost of
    # RE-AUDITING them — pass-2 lines only, never a re-grade — is printed beside the census and the
    # controller decides (review MAJOR-2).
    no_verdict = [s for s in known if s["canary_replaced"]]
    return {
        "pairs": len(pairs),
        "with_a_pass1_record": len(known),
        "without_a_pass1_record": len(pairs) - len(known),
        "with_a_translatable_pass2_verdict": sum(1 for s in known if s["translatable_pass2"]),
        "canary_replaced": sum(1 for s in known if s["canary_replaced"]),
        "disputed": sum(1 for s in known if s["disputed"]),
        "in_silver_final": sum(1 for s in known if s["in_silver_final"]),
        "silver_relevant_ge_2": sum(
            1
            for s in known
            if s["in_silver_final"] and _as_int(s["silver_grade"]) >= RELEVANT_GRADE
        ),
        "pass1_grade_histogram": dict(
            sorted(Counter(str(s["pass1_grade"]) for s in known).items())
        ),
        "pass2_verdict_histogram": dict(
            sorted(Counter(str(s["pass2_verdict"]) for s in known).items())
        ),
        "re_audit_cost_pass2_lines": len(no_verdict),
        "re_audit_grade_histogram": dict(
            sorted(Counter(str(s["pass1_grade"]) for s in no_verdict).items())
        ),
    }


def build_report(  # noqa: PLR0913 - a diff names every input it hashes
    *,
    old_pool: list[dict[str, Any]],
    new_pool: list[dict[str, Any]],
    partition: dict[str, dict[str, list[str]]],
    state: dict[Pair, dict[str, Any]],
    shas: dict[str, str],
    old_manifest: dict[str, Any],
    new_manifest: dict[str, Any],
    drift: dict[str, Any] | None,
    kept_parity: dict[str, Any] | None = None,
    runline: str | None = None,
) -> dict[str, Any]:
    old_qids, new_qids = set(pool_pairs(old_pool)), set(pool_pairs(new_pool))
    brand_new_qids = sorted(new_qids - old_qids)
    dropped_qids = sorted(old_qids - new_qids)
    new_cands = pool_candidates(new_pool)
    new_meta, old_meta = pool_meta(new_pool), pool_meta(old_pool)

    kept = [(q, c) for q, p in partition.items() for c in p["kept"]]
    new_pairs = [(q, c) for q, p in partition.items() for c in p["new"]]
    left = [(q, c) for q, p in partition.items() for c in p["left"]]

    # pass-1 candidates: every `new` pair + every pair of a query absent from the old pool.
    # The second set is CONTAINED in the first by construction (an unseen qid has no kept pair);
    # both are printed so the identity is visible rather than assumed.
    pairs_of_new_queries = sum(len(partition[q]["new"]) for q in brand_new_qids)
    pass1_candidates = len(new_pairs)

    old_cands = pool_candidates(old_pool)

    def by(keyfn: Callable[[str, str], str]) -> dict[str, int]:
        return dict(sorted(Counter(keyfn(q, c) for q, c in new_pairs).items()))

    def arm_class_census(pairs: list[Pair], cands: dict[Pair, dict[str, Any]]) -> dict[str, int]:
        counts = Counter(arm_class(cands[key]) for key in pairs if key in cands)
        return {"negatives_only": counts["negatives_only"], "arm_touched": counts["arm_touched"]}

    per_query = []
    for qid in sorted(partition):
        part = partition[qid]
        meta = new_meta.get(qid) or old_meta.get(qid) or {}
        if qid in brand_new_qids:
            status = "new-query"
        elif qid in dropped_qids:
            status = "dropped-query"
        else:
            status = "carried"
        per_query.append(
            {
                "qid": qid,
                "pair": meta.get("pair"),
                "query_language": meta.get("language"),
                "status": status,
                "kept": len(part["kept"]),
                "new": len(part["new"]),
                "left": len(part["left"]),
                "old_pool_size": len(part["kept"]) + len(part["left"]),
                "new_pool_size": len(part["kept"]) + len(part["new"]),
            }
        )

    old_uniq = dict(old_manifest.get("arm_unique_contributions") or {})
    new_uniq = dict(new_manifest.get("arm_unique_contributions") or {})
    shift = {
        arm: {
            "old": old_uniq.get(arm, 0),
            "new": new_uniq.get(arm, 0),
            "delta": new_uniq.get(arm, 0) - old_uniq.get(arm, 0),
        }
        for arm in sorted(set(old_uniq) | set(new_uniq))
    }

    return {
        "tool": "eval/tools/oi341_pool_diff.py",
        "generated_utc": datetime.now(UTC).isoformat(),
        "inputs_sha256": shas,
        "pools": {
            "old": {
                "queries": len(old_qids),
                "pairs": sum(len(v) for v in pool_pairs(old_pool).values()),
                "sha256": old_manifest.get("pool_sha256"),
                "seed": old_manifest.get("seed"),
                "pool_depths": old_manifest.get("pool_depths"),
            },
            "new": {
                "queries": len(new_qids),
                "pairs": sum(len(v) for v in pool_pairs(new_pool).values()),
                "sha256": new_manifest.get("pool_sha256"),
                "seed": new_manifest.get("seed"),
                "pool_depths": new_manifest.get("pool_depths"),
            },
        },
        "queries": {
            "carried": len(old_qids & new_qids),
            "new": brand_new_qids,
            "dropped": dropped_qids,
        },
        "totals": {"kept": len(kept), "new": len(new_pairs), "left": len(left)},
        "labelling_round": {
            "pass1_candidates": pass1_candidates,
            "pass1_candidates_from_new_queries": pairs_of_new_queries,
            "pass1_candidates_from_carried_queries": pass1_candidates - pairs_of_new_queries,
            "pass2_candidates": (
                "= the pass-1 OUTPUT (one audit line per pass-1 record, canaries planted on top): "
                f"{pass1_candidates} if every lane returns every line"
            ),
            "pass3_candidates": "= the pass-2 ADDITIONS — UNKNOWN until pass 2 returns",
            "note": (
                "Every pair of a query absent from the old pool is `new` by construction, so the "
                "two pass-1 sets coincide; both are printed rather than assumed."
            ),
        },
        "new_pairs_breakdown": {
            "by_pair_stratum": by(lambda q, _c: str((new_meta.get(q) or {}).get("pair"))),
            "by_kind": by(lambda q, c: str((new_cands.get((q, c)) or {}).get("kind"))),
            "by_kind_visual_vs_text": dict(
                sorted(
                    Counter(
                        "visual"
                        if str((new_cands.get((q, c)) or {}).get("kind")) == "visual"
                        else "text"
                        for q, c in new_pairs
                    ).items()
                )
            ),
            "by_source_type": by(
                lambda q, c: str((new_cands.get((q, c)) or {}).get("source_type"))
            ),
            "by_arm_class": arm_class_census(new_pairs, new_cands),
            "by_arm_class_on_carried_queries": arm_class_census(
                [k for k in new_pairs if k[0] not in set(brand_new_qids)], new_cands
            ),
        },
        "left_pairs_breakdown": {"by_arm_class": arm_class_census(left, old_cands)},
        "arm_churn_on_carried_queries": arm_churn_on_carried_queries(old_pool, new_pool),
        "kept_pairs_state": _census(kept, state),
        "left_pairs_state": _census(left, state),
        "unique_contribution_shift": shift,
        "per_query": per_query,
        "drift_assertion": drift
        or {"skipped": "no --dsn given; the NEW pairs' chunk texts were NOT verified"},
        "kept_pair_parity_assertion": kept_parity or {"skipped": "not run"},
        "runline": runline,
    }


def render_md(report: dict[str, Any]) -> str:
    totals = report["totals"]
    round_ = report["labelling_round"]
    lines: list[str] = [
        "# OI-341 re-pool diff — the measured labelling volume (W8-2 step 5)",
        "",
        (
            f"**PASS-1 CANDIDATES: {round_['pass1_candidates']}** pairs "
            f"({round_['pass1_candidates_from_carried_queries']} in carried queries + "
            f"{round_['pass1_candidates_from_new_queries']} in the "
            f"{len(report['queries']['new'])} new queries). "
            f"kept {totals['kept']} · new {totals['new']} · left {totals['left']}."
        ),
        "",
        (
            "Pass 2 = the pass-1 OUTPUT; pass 3 = the pass-2 ADDITIONS (unknown until pass 2 "
            "returns). No shard is cut before this file and the PREREG-oi341 §6 dated line "
            "exist (plan §1 rule 6, trap 6)."
        ),
        "",
        "## Pools",
        "",
        "| pool | queries | pairs | seed | sha256 |",
        "|---|---:|---:|---:|---|",
    ]
    for name in ("old", "new"):
        pool = report["pools"][name]
        lines.append(
            f"| {name} | {pool['queries']} | {pool['pairs']} | {pool['seed']} "
            f"| `{pool['sha256']}` |"
        )
    lines += [
        "",
        (
            f"New queries: {', '.join(report['queries']['new']) or '—'}. "
            f"Dropped queries: {', '.join(report['queries']['dropped']) or 'none'}. "
            f"Carried: {report['queries']['carried']}."
        ),
        "",
        "## NEW pairs — the pass-1 set",
        "",
    ]
    for title, key in (
        ("by `pair` stratum", "by_pair_stratum"),
        ("by chunk `kind`", "by_kind"),
        ("visual vs text", "by_kind_visual_vs_text"),
        ("by `source_type`", "by_source_type"),
    ):
        row = report["new_pairs_breakdown"][key]
        lines.append(f"- **{title}**: " + ", ".join(f"{k} {v}" for k, v in row.items()))

    new_class = report["new_pairs_breakdown"]["by_arm_class"]
    new_class_carried = report["new_pairs_breakdown"]["by_arm_class_on_carried_queries"]
    left_class = report["left_pairs_breakdown"]["by_arm_class"]
    lines += [
        "",
        "### WHICH MOVER — by arm class",
        "",
        (
            "A `negatives_only` pair was drawn by the 5 + 5 random negatives, so it changed because "
            "the SEED moved 81 -> 86; an `arm_touched` pair changed because a retrieval arm saw the "
            "corpus differently. Reading the volume by stratum alone conflates the two."
        ),
        "",
        "| set | negatives_only | arm_touched |",
        "|---|---:|---:|",
        f"| NEW pairs (all) | {new_class['negatives_only']} | {new_class['arm_touched']} |",
        (
            f"| NEW pairs, carried queries only | {new_class_carried['negatives_only']} "
            f"| {new_class_carried['arm_touched']} |"
        ),
        f"| LEFT pairs | {left_class['negatives_only']} | {left_class['arm_touched']} |",
        "",
        "### Per-arm churn on the CARRIED queries",
        "",
        "An arm reading 0 / 0 / 0 did not move at all — that is the finding, not a gap.",
        "",
        "| arm | old | new | swapped in | swapped out | queries touched |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for arm, row in report["arm_churn_on_carried_queries"].items():
        lines.append(
            f"| {arm} | {row['old_pairs_on_carried_queries']} "
            f"| {row['new_pairs_on_carried_queries']} | {row['swapped_in']} "
            f"| {row['swapped_out']} | {row['queries_touched']} |"
        )

    kept_state, left_state = report["kept_pairs_state"], report["left_pairs_state"]
    lines += [
        "",
        "## Kept and left pairs — what labelling they already carry",
        "",
        "| | kept | left |",
        "|---|---:|---:|",
    ]
    for label, key in (
        ("pairs", "pairs"),
        ("with a pass-1 record", "with_a_pass1_record"),
        ("without a pass-1 record", "without_a_pass1_record"),
        ("with a TRANSLATABLE pass-2 verdict", "with_a_translatable_pass2_verdict"),
        ("canary-replaced (the verdict belongs to the canary)", "canary_replaced"),
        ("disputed at pass 2", "disputed"),
        ("in `silver-final.jsonl`", "in_silver_final"),
        ("relevant (grade >= 2) in the silver", "silver_relevant_ge_2"),
    ):
        lines.append(f"| {label} | {kept_state[key]} | {left_state[key]} |")
    lines += [
        "",
        f"Kept pass-1 grades: `{kept_state['pass1_grade_histogram']}`; "
        f"left pass-1 grades: `{left_state['pass1_grade_histogram']}`.",
        "",
        "### Kept pairs with NO verdict of their own (the S81 canary-replaced class)",
        "",
        (
            f"**{kept_state['re_audit_cost_pass2_lines']} kept pairs** have an S81 pass-1 GRADE and "
            f"no pass-2 verdict — the canary that replaced them took it. Pass-1 grades: "
            f"`{kept_state['re_audit_grade_histogram']}`. Plan §1 rule 5 is SILENT on this class "
            f'(it covers "record AND verdict -> keep" and "new -> label"), and the S81 fold '
            f"already dropped them once. **Controller decision (session 86): they are RE-AUDITED** "
            f"— pass-2 lines only, never re-graded. The records are written verbatim in the pass-1 "
            f"OUTPUT shape to `pass2-extra/s81-canary-replaced-pass1.jsonl`, which "
            f"`oi341_shards.py pass2 --labels` takes beside the S86 pass-1 outputs (the FULL new "
            f"pool as `--pool`). This does NOT change the 1,046 pass-1 candidates."
        ),
        "",
        "## Unique contribution shift, old -> new",
        "",
        "| arm | old | new | delta |",
        "|---|---:|---:|---:|",
    ]
    for arm, row in report["unique_contribution_shift"].items():
        lines.append(f"| {arm} | {row['old']} | {row['new']} | {row['delta']:+d} |")
    lines += [
        "",
        "## Input shas (the instrument of this round)",
        "",
        "| input | sha256 |",
        "|---|---|",
    ]
    for name, sha in report["inputs_sha256"].items():
        lines.append(f"| `{name}` | `{sha}` |")
    lines += [
        "",
        "## Assertions",
        "",
        "NEW-pair chunk-text drift against the clone:",
        "",
        "```json",
        json.dumps(report["drift_assertion"], indent=2),
        "```",
        "",
        "KEPT-pair parity between the two pool FILES (no DB — a kept pair carries its S81 grade "
        "and verdict forward):",
        "",
        "```json",
        json.dumps(report["kept_pair_parity_assertion"], indent=2),
        "```",
        "",
        "## Runline",
        "",
        "```",
        report["runline"] or "(not recorded)",
        "```",
        "",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# the restricted pool file (the pass-1 shard maker's input)
# ---------------------------------------------------------------------------


def restricted_pool(
    new_pool: list[dict[str, Any]],
    partition: dict[str, dict[str, list[str]]],
    *,
    full_pool_sha256: str,
) -> list[dict[str, Any]]:
    """The NEW pool's record shape with ``candidates`` restricted to each query's ``new`` pairs.

    Queries with zero new pairs are omitted; ``pool_size`` is recomputed; the record carries
    ``restricted_to_new_pairs`` and ``full_pool_sha256`` so nothing downstream can mistake it for
    the pool. ``oi341_shards.pass1`` consumes it unchanged (``pass1_records`` flattens
    ``candidates`` and asserts nothing about pool completeness). **Pass 2 and pass 3 must be
    given the FULL pool instead** (plan MAJOR-5): ``oi341_shards.rejoin`` restores a pass-1
    output's query/text by ``(qid, chunk_id)`` against the pool, and ``pool_context`` draws the
    quote-transplant canaries from same-``sha256`` siblings — a restricted pool thins the sibling
    set and can push a lane under ``--min-canaries``.
    """
    out: list[dict[str, Any]] = []
    for entry in new_pool:
        qid = str(entry["qid"])
        wanted = set(partition.get(qid, {}).get("new", []))
        if not wanted:
            continue
        cands = [c for c in entry.get("candidates", []) if str(c["chunk_id"]) in wanted]
        record = {k: v for k, v in entry.items() if k != "candidates"}
        record["pool_size"] = len(cands)
        record["restricted_to_new_pairs"] = True
        record["full_pool_sha256"] = full_pool_sha256
        record["candidates"] = cands
        out.append(record)
    return out


def canary_replaced_pass1_records(
    partition: dict[str, dict[str, list[str]]],
    state: dict[Pair, dict[str, Any]],
    pass1: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The KEPT pairs whose S81 pass-2 verdict a canary took — as pass-1 OUTPUT records.

    Controller decision (session 86, review MAJOR-2): this class is RE-AUDITED in the session-86
    pass 2 rather than dropped a second time. They already have a pass-1 GRADE, so they never go
    through pass 1 again and are never re-graded — pass 2 may only drop, never re-grade
    (``oi341_gold_fold.fold_passes``). The record is emitted VERBATIM as the S81 lane wrote it
    ({label_id, qid, chunk_id, grade} + optional quote/reason), which is exactly what
    ``oi341_shards.py pass2 --labels`` consumes: it re-joins by ``(qid, chunk_id)`` against the
    FULL new pool, and every one of these pairs is in it (they are KEPT pairs).

    Sorted by ``(qid, chunk_id)`` so the file is byte-stable.
    """
    kept = {(q, c) for q, part in partition.items() for c in part["kept"]}
    wanted = {key for key in kept if key in state and state[key]["canary_replaced"]}
    by_pair = {(str(r["qid"]), str(r["chunk_id"])): r for r in pass1}
    return [dict(by_pair[key]) for key in sorted(wanted) if key in by_pair]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _redacted_runline(argv: list[str] | None) -> str:
    """The executed runline, with the DSN's VALUE redacted.

    The artefact must say which files were passed (review MINOR-2), but a DSN carries the dev
    password and never reaches a committed file or a log (OI-398). The database the assertion
    actually ran on is recorded separately, read from the server via ``current_database()``.
    """
    args = list(argv if argv is not None else sys.argv[1:])
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            out.append("<redacted>")
            skip = False
            continue
        if arg == "--dsn":
            out.append(arg)
            skip = True
            continue
        out.append("--dsn=<redacted>" if arg.startswith("--dsn=") else arg)
    return "python eval/tools/oi341_pool_diff.py " + " ".join(out)


def _sibling_manifest(pool_path: Path) -> dict[str, Any]:
    path = Path(pool_path).with_name("pool-manifest.json")
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--old-pool", type=Path, required=True)
    ap.add_argument("--new-pool", type=Path, required=True)
    ap.add_argument("--silver", type=Path, required=True)
    ap.add_argument("--pass1", type=Path, nargs="+", required=True)
    ap.add_argument("--pass2", type=Path, nargs="+", required=True, help="pass-2 AUDIT files")
    ap.add_argument("--additions", type=Path, nargs="*", default=[])
    ap.add_argument("--pass3", type=Path, nargs="*", default=[])
    ap.add_argument("--registry", type=Path, required=True, help="the S81 canary registry")
    ap.add_argument("--rubrics", type=Path, nargs="*", default=[])
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument(
        "--dsn", help="clone DSN for the NEW-pair text-drift assertion (read-only; never `km`)"
    )
    args = ap.parse_args(argv)

    old_pool = read_jsonl(args.old_pool)
    new_pool = read_jsonl(args.new_pool)
    registry = json.loads(Path(args.registry).read_text(encoding="utf-8"))
    pass1_rows = read_many(list(args.pass1))

    partition = classify(old_pool, new_pool)
    kept_parity = assert_kept_pair_parity(old_pool, new_pool, partition)
    state = label_state(
        old_pool=old_pool,
        silver=read_jsonl(args.silver),
        pass1=pass1_rows,
        pass2=read_many(list(args.pass2)),
        additions=read_many(list(args.additions)),
        pass3=read_many(list(args.pass3)),
        registry=registry,
    )

    drift = None
    if args.dsn:
        if args.dsn.rstrip("/").endswith("/km"):
            print(
                "REFUSED: the drift assertion never runs on `km` — name the clone", file=sys.stderr
            )
            return 2
        new_cands = pool_candidates(new_pool)
        wanted = {
            (q, c): new_cands[(q, c)]
            for q, part in partition.items()
            for c in part["new"]
            if (q, c) in new_cands
        }
        drift = assert_no_text_drift(args.dsn, wanted)

    # Every input that determines a kept/left pair's STATE is hashed, not only the pools and the
    # rubrics (review MINOR-2): the pass files ARE the instrument of this round's reading.
    hashed: list[Path] = [args.old_pool, args.new_pool, args.silver, args.registry]
    hashed += list(args.pass1) + list(args.pass2) + list(args.additions) + list(args.pass3)
    hashed += list(args.rubrics)
    shas: dict[str, str] = {str(p): sha256_file(p) for p in hashed}

    report = build_report(
        old_pool=old_pool,
        new_pool=new_pool,
        partition=partition,
        state=state,
        shas=shas,
        old_manifest=_sibling_manifest(args.old_pool),
        new_manifest=_sibling_manifest(args.new_pool),
        drift=drift,
        kept_parity=kept_parity,
        runline=_redacted_runline(argv),
    )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "pool-diff.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (out_dir / "pool-diff.md").write_text(render_md(report), encoding="utf-8")

    restricted = restricted_pool(new_pool, partition, full_pool_sha256=shas[str(args.new_pool)])
    (out_dir / "pool-new-pairs.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in restricted), encoding="utf-8"
    )

    re_audit = canary_replaced_pass1_records(partition, state, pass1_rows)
    extra_dir = out_dir / "pass2-extra"
    extra_dir.mkdir(parents=True, exist_ok=True)
    (extra_dir / "s81-canary-replaced-pass1.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in re_audit), encoding="utf-8"
    )

    print(
        f"pass-1 candidates {report['labelling_round']['pass1_candidates']} · "
        f"kept {report['totals']['kept']} · left {report['totals']['left']} · "
        f"restricted pool {len(restricted)} queries · "
        f"pass-2 re-audit lines {len(re_audit)} -> {out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
