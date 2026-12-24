#!/usr/bin/env python3
"""OI-131 false-merge band measurement — the evidence gate for the `hint='new'` detect-only probe.

OI-131 asks `resolve_attribute` to stop minting a duplicate attribute every time the extractor
sets ``hint='new'``. The prevention that preserves invariant 3 (humans adjudicate) and invariant 4
(false-merge ≈ 0) is DETECT-ONLY: run the trigram arm anyway, never rebind, and FILE an
``attribute_merge`` review item when the top-1 existing attribute is close enough. "Close enough"
is a THRESHOLD, and OI-131's row says in as many words: *needs a measured false-merge check before
shipping*. This tool is that check. Nothing ships on a guessed band.

What it measures
----------------
Two substrates, one screen, one band curve each.

* **Substrate A — the population the arm would actually have fired on.** The
  ``status='proposed'`` attributes: 165 rows, which is exactly the session-25 condition-4
  re-extract count (``eval/reports/session-25/condition4-{pre,post}.json``: ``attributes.proposed``
  0 → 165) — the first and only exercise of the ``hint='new'`` arm on an adjudicated corpus. For
  each one this tool replays **the same SQL shape** ``resolve.py``'s trigram arm runs
  (``canonical_name % :s AND status <> 'merged'``, ``ORDER BY similarity DESC LIMIT 1``, GIN-served
  by ``attributes_name_trgm_idx``), excluding the proposed row itself — at real mint time the row
  does not exist yet, so including it would score 1.000 against itself on all 165.
* **Substrate B — the deployed sweep's population.** ``find_attribute_twins(screen=True)`` at the
  sweep floor, imported from ``km.claims.attribute_merge`` and NOT reimplemented (the OI-207 lesson:
  a re-implemented production function measures a different system than the one that ships).

Every candidate pair from both substrates is scored through the **OI-172 screen**
(``annotate_twin_rows``/``screen_twin_row``, pure and DB-free) — the same filing gate the nightly
``attribute_twin_sweep`` applies. The band table then reports, per threshold: pairs at or above it,
how many the screen VETOES, the screened-survivor rate, and the **would-be false-item rate** — the
share of items a naive band-only rule (no screen) would have filed that are known merge traps.

The honest caveat, stated in the report and here: **the screen is not gold.** It catches the
measured trap classes (numeric mismatch, value-type mismatch, designator mismatch) and flags two
advisory ones; a pair it passes is *not certified* a true duplicate — measured proof:
``вступление в ОПЕК`` / ``вступление в ОПЕК+`` scores **1.000**, is NOT vetoed (only
``symbol_delta``-flagged), and OPEC and OPEC+ are different organizations. So the tool adds a
second, independent signal for the recommendation: ``same_token_multiset`` — the two names hold the
same alphanumeric tokens in any order. That is OI-131's motivating class and its measured
generalisation (``potency vs VX`` / ``potency_vs_VX``; ``полезный объем водохранилища`` /
``объем водохранилища полезный``), and the recommended band is the lowest one whose SURVIVOR-tier
pairs are all of it — plus the tier requirement, which is what excludes the ОПЕК pair.

* **Labelled arm (optional, ``--labelled``)**: the 178 ``attribute.merge`` audit rows are
  human-accepted merges — a labelled POSITIVE set. Their name-pair similarity distribution says
  what RECALL each band costs. It says nothing about precision (there is no labelled negative set),
  and it is a different population (sweep/CLI-surfaced, not ``hint='new'``-minted).

OI-201 posture
--------------
Production ``km`` is read at the same time as ingestion/regeneration work. Every statement runs in
ONE read-only transaction with ``SET LOCAL statement_timeout`` and a conservative ``SET LOCAL
work_mem``; the read-only posture is PROVEN (``SHOW transaction_read_only``) rather than asserted;
candidate generation is index-backed (pg_trgm GIN) and every query is ``LIMIT``-bounded. **No
vector column is selected, grouped or ordered anywhere** — the OI-201 incident was a read-only
``GROUP BY`` over ``vector(1024)``.

Usage::

    KM_DATABASE_URL=... python eval/tools/oi131_false_merge_bands.py --labelled

Writes ``eval/reports/session-34/oi131-false-merge-bands.{json,md}``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT / "src") not in sys.path:  # allow a bare `python eval/tools/...` invocation
    sys.path.insert(0, str(_REPO_ROOT / "src"))

from sqlalchemy import text  # noqa: E402

from km.claims.attribute_merge import (  # noqa: E402
    annotate_twin_rows,
    find_attribute_twins,
)

#: Bands reported. 0.83 is below the deployed sweep floor (0.9) on purpose — a curve that starts
#: at the answer cannot show the answer is right. 1.00 is pg_trgm's exact-trigram-set equality,
#: which is NOT string equality (punctuation and case are discarded), i.e. the OI-131 class.
DEFAULT_BANDS = (0.83, 0.86, 0.90, 0.93, 0.95, 0.98, 1.00)

#: Substrate-A probe — the SAME shape as `resolve.py`'s attribute trigram arm (`status <> 'merged'`
#: tombstone guard included), minus the row itself. `%` is the GIN-indexable operator, so the scan
#: is index-backed; LIMIT 1 mirrors the arm's top-1 semantics exactly.
_PROBE_SQL = text(
    """
    SELECT attribute_id, canonical_name, value_type, status,
           similarity(canonical_name, :s) AS score
    FROM km.attributes
    WHERE canonical_name % :s
      AND status <> 'merged'
      AND attribute_id <> :self
    ORDER BY score DESC, attribute_id
    LIMIT 1
    """
)

_PROPOSED_SQL = text(
    """
    SELECT attribute_id, canonical_name, value_type
    FROM km.attributes
    WHERE status = 'proposed'
    ORDER BY canonical_name
    LIMIT :limit
    """
)

_MERGE_AUDIT_SQL = text(
    """
    SELECT ref->>'winner' AS winner, ref->>'loser' AS loser,
           ref->>'loser_canonical_name' AS loser_name, actor
    FROM km.audit_log
    WHERE action = 'attribute.merge'
    ORDER BY id
    LIMIT :limit
    """
)

_WINNER_NAME_SQL = text(
    "SELECT attribute_id, canonical_name, value_type FROM km.attributes "
    "WHERE attribute_id = ANY(CAST(:ids AS uuid[]))"
)

_SIM_SQL = text("SELECT similarity(:a, :b) AS sim")

_NON_ALNUM = re.compile(r"[^0-9a-zа-яё]+", re.IGNORECASE)


def punct_case_identical(a: str, b: str) -> bool:
    """True when the two names differ ONLY by case and non-alphanumeric characters.

    The literal OI-131 fragmentation signature (`potency vs VX` / `potency_vs_VX`): the extractor
    emitted the same predicate with a different separator convention, pg_trgm scores it 1.000, and
    a duplicate attribute was minted.
    """
    return _NON_ALNUM.sub("", a).casefold() == _NON_ALNUM.sub("", b).casefold()


def same_token_multiset(a: str, b: str) -> bool:
    """True when the two names hold the SAME alphanumeric tokens, in any order.

    A strict superset of :func:`punct_case_identical` and the signal the recommendation actually
    rests on, because the measured `hint='new'` duplicates are not only separator variants — they
    are also WORD REORDERINGS of one predicate (`полезный объем водохранилища` /
    `объем водохранилища полезный`; `6-балльная зона пиковое ускорение` /
    `пиковое ускорение (6-балльная зона)`). Same tokens, different arrangement, same meaning.

    It is deliberately independent of the OI-172 screen: the screen says "no known trap class",
    this says "the same words". Where they disagree is exactly where a band alone is unsafe — a
    MORPHOLOGICAL difference (`степень повреждений` / `степень повреждения`) breaks token identity
    while scoring 0.933, and morphology is the first place a trigram band starts merging predicates
    that are not the same predicate.
    """
    return sorted(t for t in _NON_ALNUM.split(a.casefold()) if t) == sorted(
        t for t in _NON_ALNUM.split(b.casefold()) if t
    )


def _screened(rows: list[dict]) -> list[dict]:
    """Annotate with the OI-172 screen and add the two independent name-identity signals."""
    out = annotate_twin_rows(rows)
    for row in out:
        n1, n2 = str(row.get("name1") or ""), str(row.get("name2") or "")
        row["punct_case_identical"] = punct_case_identical(n1, n2)
        row["same_token_multiset"] = same_token_multiset(n1, n2)
    return out


def band_table(rows: list[dict], bands: tuple[float, ...]) -> list[dict]:
    """Per-band counts over already-screened rows. ``sim`` is the pair's trigram similarity."""
    table: list[dict] = []
    for band in bands:
        at = [r for r in rows if r.get("sim") is not None and float(r["sim"]) >= band]
        vetoed = [r for r in at if r["vetoed"]]
        survivors = [r for r in at if r["tier"] == "SURVIVOR"]
        careful = [r for r in at if r["tier"] == "REVIEW-CAREFULLY"]
        # `filed_sweep_rule` = what the NIGHTLY sweep's gate files (everything non-vetoed).
        # `survivors` = what the resolve-side probe files, which is stricter — see
        # `recommend_band`: the one documented false pair at similarity 1.000 (ОПЕК / ОПЕК+)
        # is a REVIEW-CAREFULLY row, not a vetoed one.
        filed_sweep = survivors + careful
        tok = [r for r in survivors if r["same_token_multiset"]]
        table.append(
            {
                "band": band,
                "pairs": len(at),
                "vetoed": len(vetoed),
                # A naive band-only rule (no screen) files EVERY pair at the band, vetoes
                # included — this is that rule's known-false-item rate.
                "naive_false_item_rate": round(len(vetoed) / len(at), 4) if at else None,
                "veto_rate": round(len(vetoed) / len(at), 4) if at else None,
                "filed_sweep_rule": len(filed_sweep),
                "survivors": len(survivors),
                "review_carefully": len(careful),
                "screened_survivor_rate": round(len(survivors) / len(at), 4) if at else None,
                "survivors_same_token_multiset": len(tok),
                "survivors_punct_case_identical": sum(
                    1 for r in survivors if r["punct_case_identical"]
                ),
                "veto_reasons": sorted({r for row in vetoed for r in row["veto_reasons"]}),
                "review_flags": sorted({f for row in careful for f in row["review_flags"]}),
            }
        )
    return table


def recommend_band(table: list[dict]) -> dict:
    """Lowest band whose SURVIVOR-tier filings are non-empty and ALL same-token-multiset.

    Three things this criterion encodes, each forced by a measured number:

    1. **SURVIVOR tier only, not "non-vetoed".** The nightly sweep files REVIEW-CAREFULLY rows on
       purpose (a curated queue a human works through). The resolve-side probe is automatic and
       per-document, and substrate B contains the documented false pair `вступление в ОПЕК` /
       `вступление в ОПЕК+` at similarity **1.000** — non-vetoed, flagged `symbol_delta`. No band
       can exclude it; the tier can. So the probe's gate is the STRICTER one.
    2. **Same-token-multiset, not the screen's own survivor rate.** The screen is the filing gate,
       so its survivors are 0%-vetoed by construction — a circular criterion. The token signal is
       independent and is what makes "false-pair rate ≈ 0" checkable.
    3. **Non-empty.** A band that files nothing satisfies invariant 4 trivially and closes nothing.
    """
    for row in table:
        if row["survivors"] > 0 and row["survivors_same_token_multiset"] == row["survivors"]:
            return {
                "band": row["band"],
                "filing_tier": "SURVIVOR",
                "rationale": (
                    f"lowest band where every SURVIVOR-tier pair ({row['survivors']}) holds the "
                    "same alphanumeric tokens in a different order/punctuation — the OI-131 "
                    "fragmentation class and nothing else; the next band down admits a "
                    "morphological variant, which is where a trigram band starts merging "
                    "predicates that are not the same predicate"
                ),
                "filed_at_band": row["survivors"],
            }
    return {
        "band": None,
        "filing_tier": "SURVIVOR",
        "rationale": (
            "NO band satisfies the criterion — every band either files nothing or files at least "
            "one SURVIVOR whose tokens differ. Do not ship a threshold on this evidence."
        ),
        "filed_at_band": 0,
    }


def substrate_a(conn, *, limit: int, bands: tuple[float, ...]) -> dict:
    """Replay resolve.py's trigram arm for every `status='proposed'` attribute."""
    proposed = [dict(r) for r in conn.execute(_PROPOSED_SQL, {"limit": limit}).mappings()]
    rows: list[dict] = []
    no_candidate = 0
    for p in proposed:
        top = (
            conn.execute(_PROBE_SQL, {"s": p["canonical_name"], "self": p["attribute_id"]})
            .mappings()
            .first()
        )
        if top is None:
            no_candidate += 1
            continue
        rows.append(
            {
                # winner = the INCUMBENT existing attribute, loser = the fresh proposed mint
                # (DIRECTION_INCUMBENT — what the detect-only producer proposes).
                "a1": str(top["attribute_id"]),
                "name1": top["canonical_name"],
                "a2": str(p["attribute_id"]),
                "name2": p["canonical_name"],
                "value_type": top["value_type"],
                "value_type_loser": p["value_type"],
                "winner_status": top["status"],
                "sim": float(top["score"]),
            }
        )
    screened = _screened(rows)
    return {
        "population": len(proposed),
        "with_trigram_candidate": len(rows),
        "no_trigram_candidate": no_candidate,
        "bands": band_table(screened, bands),
        "rows": screened,
    }


def substrate_b(
    conn, *, floor: float, limit: int, shared_entities: int, bands: tuple[float, ...]
) -> dict:
    """The deployed sweep's own population, at a floor below its configured one."""
    raw = find_attribute_twins(
        conn,
        min_similarity=floor,
        shared_entities=shared_entities,
        limit=limit,
        screen=False,
    )
    truncated = len(raw) >= limit
    screened = _screened([dict(r) | {"sim": float(r["sim"])} for r in raw])
    return {
        "floor": floor,
        "limit": limit,
        "shared_entities": shared_entities,
        # The finder LIMITs before screening, so a filled limit means rows below the cut were
        # never seen — the band curve would be silently truncated. Reported, never hidden.
        "limit_filled_truncated": truncated,
        "population": len(raw),
        "bands": band_table(screened, bands),
        "rows": screened,
    }


def labelled_arm(conn, *, limit: int, bands: tuple[float, ...]) -> dict:
    """Recall side: what similarity did the 178 human-accepted attribute merges carry?"""
    audits = [dict(r) for r in conn.execute(_MERGE_AUDIT_SQL, {"limit": limit}).mappings()]
    winner_ids = sorted({a["winner"] for a in audits if a["winner"]})
    names = {
        str(r["attribute_id"]): (r["canonical_name"], r["value_type"])
        for r in conn.execute(
            _WINNER_NAME_SQL, {"ids": "{" + ",".join(winner_ids) + "}"}
        ).mappings()
    }
    pairs: list[dict] = []
    for a in audits:
        w = names.get(str(a["winner"]))
        loser_name = a["loser_name"]
        if w is None or not loser_name:
            continue
        sim = float(conn.execute(_SIM_SQL, {"a": w[0], "b": loser_name}).scalar_one())
        pairs.append(
            {
                "winner_name": w[0],
                "loser_name": loser_name,
                "sim": sim,
                "punct_case_identical": punct_case_identical(w[0], loser_name),
                "actor": a["actor"],
            }
        )
    coverage = [
        {
            "band": b,
            "accepted_merges_at_or_above": sum(1 for p in pairs if p["sim"] >= b),
            "recall": round(sum(1 for p in pairs if p["sim"] >= b) / len(pairs), 4)
            if pairs
            else None,
        }
        for b in bands
    ]
    return {
        "audit_rows": len(audits),
        "scored_pairs": len(pairs),
        "actors": sorted({p["actor"] for p in pairs}),
        "cross_script_or_zero_sim": sum(1 for p in pairs if p["sim"] == 0.0),
        "band_recall": coverage,
        "pairs": pairs,
    }


def _md_band_table(table: list[dict]) -> list[str]:
    out = [
        "| band | pairs | vetoed | veto rate (= naive band-only false-item rate) |"
        " sweep rule files | SURVIVOR (probe files) | REVIEW-CAREFULLY |"
        " SURVIVORs with identical tokens |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in table:
        vr = "—" if r["veto_rate"] is None else f"{r['veto_rate']:.3f}"
        tok = (
            "—" if r["survivors"] == 0 else f"{r['survivors_same_token_multiset']}/{r['survivors']}"
        )
        out.append(
            f"| {r['band']:.2f} | {r['pairs']} | {r['vetoed']} | {vr} | {r['filed_sweep_rule']} |"
            f" {r['survivors']} | {r['review_carefully']} | {tok} |"
        )
    return out


def render_markdown(result: dict) -> str:
    a, b = result["substrate_a"], result["substrate_b"]
    rec = result["recommendation"]
    lines = [
        "# OI-131 — false-merge band measurement (`hint='new'` detect-only probe)",
        "",
        f"Generated {result['generated_at']} · database `{result['database']}` ·"
        " READ-ONLY (`transaction_read_only=on`, proven not asserted)",
        "",
        "Reproduce: `python eval/tools/oi131_false_merge_bands.py --labelled`",
        "",
        "## Why this exists",
        "",
        "OI-131's row: *\"Needs a measured false-merge check before shipping (tune for"
        ' false-merge ≈ 0, invariant 4)."* The detect-only probe in `resolve_attribute` files an'
        " `attribute_merge` review item when the top-1 trigram match clears a band. This is the"
        " measurement of that band. **The code does not ship without these numbers.**",
        "",
        "## Recommended band",
        "",
        f"**`resolution.attribute_new_hint_band = {rec['band']}`**, filing tier"
        f" **{rec['filing_tier']}** — {rec['rationale']}.",
        "",
        "The band is a FLOOR on similarity applied AFTER the OI-172 screen, and the probe files"
        " only `SURVIVOR`-tier pairs (no veto AND no advisory flag). Both gates are load-bearing"
        " and NEITHER is sufficient alone:",
        "",
        "- the band alone files known traps — at 0.90 the naive band-only false-item rate is"
        f" {result['substrate_b']['bands'][2]['veto_rate']:.0%} on substrate B;",
        "- the screen alone is not a threshold — it passes low-similarity pairs the probe has no"
        " business proposing;",
        "- **the veto alone is not enough**: `вступление в ОПЕК` / `вступление в ОПЕК+` scores"
        " **1.000**, is NOT vetoed (only `symbol_delta`-flagged), and is a genuine false merge"
        " (OPEC and OPEC+ are different organizations). Requiring `SURVIVOR` — not merely"
        ' "non-vetoed" — is what excludes it, and it is why this probe\'s gate is stricter than'
        " the nightly sweep's.",
        "",
        "## Substrate A — the `hint='new'` population (`status='proposed'`)",
        "",
        f"- population: **{a['population']}** proposed attributes"
        f" ({result['substrate_a_provenance']})",
        f"- with a trigram candidate at all (`canonical_name % surface`, `status <> 'merged'`,"
        f" self excluded): **{a['with_trigram_candidate']}**",
        f"- no candidate (the probe would be a no-op): **{a['no_trigram_candidate']}**",
        "",
        *_md_band_table(a["bands"]),
        "",
        "## Substrate B — the deployed sweep population (`find_attribute_twins`)",
        "",
        f"- floor {b['floor']}, shared_entities {b['shared_entities']}, limit {b['limit']}"
        f" — limit filled (truncated): **{b['limit_filled_truncated']}**",
        f"- pairs: **{b['population']}**",
        "",
        *_md_band_table(b["bands"]),
        "",
        "## What the probe would actually file at the recommended band",
        "",
        "Every `SURVIVOR` pair at or above the band, both substrates — the whole filing set, listed"
        " rather than summarised, so the false-pair claim is checkable by eye and not by trust.",
        "",
        "| substrate | sim | incumbent (winner) | fresh mint / twin (loser) | same tokens |",
        "|---|---:|---|---|---|",
    ]
    if rec["band"] is not None:
        for label, sub in (("A", a), ("B", b)):
            for r in sorted(
                (
                    r
                    for r in sub["rows"]
                    if r["tier"] == "SURVIVOR" and float(r["sim"]) >= rec["band"]
                ),
                key=lambda r: -float(r["sim"]),
            ):
                lines.append(
                    f"| {label} | {float(r['sim']):.3f} | `{r['name1']}` | `{r['name2']}` |"
                    f" {'yes' if r['same_token_multiset'] else 'NO'} |"
                )
    lines += [""]
    if result.get("labelled"):
        lab = result["labelled"]
        lines += [
            "## Labelled arm — human-accepted merges (recall side, OPTIONAL)",
            "",
            f"- `attribute.merge` audit rows: **{lab['audit_rows']}** (actors:"
            f" {', '.join(lab['actors'])}); scored name-pairs: **{lab['scored_pairs']}**",
            f"- pairs at trigram similarity 0.000 (cross-script / dictionary-arm merges a trigram"
            f" band can NEVER reach): **{lab['cross_script_or_zero_sim']}**",
            "",
            "| band | accepted merges at or above | recall |",
            "|---:|---:|---:|",
        ]
        for r in lab["band_recall"]:
            rc = "—" if r["recall"] is None else f"{r['recall']:.3f}"
            lines.append(f"| {r['band']:.2f} | {r['accepted_merges_at_or_above']} | {rc} |")
        lines += [
            "",
            "Read this as a COST, not a target. A high band deliberately trades recall for"
            " precision: the nightly `attribute_twin_sweep` already covers the low-similarity and"
            " cross-script pairs, so the resolve-side probe does not need to.",
            "",
        ]
    lines += [
        "## Caveats (read before quoting any number)",
        "",
        "1. **The screen is not gold.** `screen_twin_row` catches the measured trap classes"
        " (numeric mismatch, value-type mismatch, designator mismatch) and advisory-flags two more."
        " A pair it passes is *not certified* a true duplicate — the ОПЕК/ОПЕК+ pair above is the"
        " proof, and it is the reason the recommendation rests on the independent"
        " `same_token_multiset` signal and on the SURVIVOR tier, not on the screen's own survivor"
        " rate (0%-vetoed by construction, therefore circular).",
        "2. **`same_token_multiset` is a signal, not a proof.** Two names with the same tokens in"
        " a different order could in principle mean different things; no instance of that has been"
        " observed in this corpus, and the detect-only design means the worst case is a review"
        " item a human rejects — never a merge, never a rebind.",
        "3. **Substrate A is one corpus at one moment**, and the whole population comes from the"
        " session-25 condition-4 re-extract of 4 RU documents. It is the only exercise of the"
        " `hint='new'` arm on an adjudicated corpus that exists; it is not a random sample of"
        " future extraction.",
        "4. **Substrate B is a different population** — it requires a SHARED ENTITY between the two"
        " attributes, which the resolve-side probe does not. It bounds the trap prevalence of the"
        " trigram arm generally; it does not replace substrate A.",
        "5. **No labelled negative set exists.** Nothing here measures a true false-positive rate;"
        " it measures the rate of KNOWN trap classes. Invariant 4 is served by the detect-only"
        " posture (nothing is ever rebound or merged) as much as by the band.",
        "",
    ]
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--floor", type=float, default=0.83, help="substrate-B trigram floor")
    ap.add_argument("--limit", type=int, default=2000, help="substrate-B candidate LIMIT")
    ap.add_argument("--shared-entities", type=int, default=1)
    ap.add_argument("--proposed-limit", type=int, default=5000, help="substrate-A row cap")
    ap.add_argument("--labelled", action="store_true", help="add the accepted-merge recall arm")
    ap.add_argument("--statement-timeout", default="120s")
    ap.add_argument("--work-mem", default="16MB")
    ap.add_argument(
        "--out-dir", default=str(_REPO_ROOT / "eval/reports/session-34"), help="artifact directory"
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from km.common.db import get_engine

    bands = DEFAULT_BANDS
    engine = get_engine()
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        with conn.begin():
            # OI-201: bound cost inside the transaction, and PROVE the read-only posture rather
            # than asserting it in a comment — production `km` is serving a live campaign.
            conn.execute(text(f"SET LOCAL statement_timeout = '{args.statement_timeout}'"))
            conn.execute(text(f"SET LOCAL work_mem = '{args.work_mem}'"))
            ro = conn.execute(text("SHOW transaction_read_only")).scalar_one()
            if ro != "on":
                raise RuntimeError(f"refusing to run: transaction_read_only={ro!r}, expected 'on'")
            dbname = conn.execute(text("SELECT current_database()")).scalar_one()
            a = substrate_a(conn, limit=args.proposed_limit, bands=bands)
            b = substrate_b(
                conn,
                floor=args.floor,
                limit=args.limit,
                shared_entities=args.shared_entities,
                bands=bands,
            )
            lab = labelled_arm(conn, limit=1000, bands=bands) if args.labelled else None

    result: dict[str, Any] = {
        "purpose": "OI-131 false-merge band measurement (hint='new' detect-only probe)",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "database": dbname,
        "read_only": True,
        "bands": list(bands),
        "substrate_a_provenance": (
            "status='proposed' == the session-25 condition-4 re-extract mints; "
            "condition4-pre.json attributes.proposed=0 -> condition4-post.json 165, and the live "
            "count still reads 165, so the current proposed population IS that population"
        ),
        "substrate_a": a,
        "substrate_b": b,
        "recommendation": recommend_band(a["bands"]),
    }
    if lab is not None:
        result["labelled"] = lab

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "oi131-false-merge-bands.json").write_text(
        # default=str: substrate B's rows come straight off `find_attribute_twins`, whose `a1`/`a2`
        # are real `uuid.UUID`s. allow_nan=False keeps the artifact strict-JSON.
        json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False, default=str) + "\n",
        encoding="utf-8",
    )
    (out_dir / "oi131-false-merge-bands.md").write_text(render_markdown(result), encoding="utf-8")
    print(f"substrate A: {a['population']} proposed, {a['with_trigram_candidate']} with candidate")
    print(f"substrate B: {b['population']} pairs (truncated={b['limit_filled_truncated']})")
    print(f"recommended band: {result['recommendation']['band']}")
    print(f"wrote {out_dir}/oi131-false-merge-bands.{{json,md}}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
