#!/usr/bin/env python
"""A4 / OI-192 — the trust-column + promotion-writer demonstration.

Two halves, labelled honestly (binding A4-10 / ``[F12]``) because they are NOT the same kind of
evidence:

**(a) The delta that enters the re-ingest — the D-IMPL-191 half.** What actually changes in the
system when 0041 + this code deploy: every existing gate row reads ``T1-transferred``, the seed
writes ``seed-unevidenced``, a spot-check row carries its denominators in ``evidence``, and a
weaker instrument cannot overwrite a stronger one. Each is exercised against a real database in
ONE transaction that is rolled back, so the demonstration writes nothing.

**(b) Report-only inputs to the owner's rule decision.** The scorer's reproduction of the frozen
session-60 figure, the refusal battery, and — the important one — the fact that this instrument
does NOT separate the one known-better/known-worse pair the project has. (b) is not a
D-IMPL-191 demonstration of a target case and is not called one: the promotion RULE is unpinned
(binding A4-1), so there is no target case yet.

Run (never against `km`; the tool refuses any DSN whose database is `km`)::

    PYTHONPATH=$PWD/src:$PWD/eval/tools KM_DATABASE_URL=…/km_test_a \\
        python eval/tools/silver_trust_demo.py --out eval/reports/session-74/a4-trust-silver
"""

from __future__ import annotations

import argparse
import json
import os
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[2]
E6_ROOT = REPO_ROOT / "eval/reports/session-72/e6/w1b-ingestion"
LIVE_DUMP = REPO_ROOT / "eval/reports/session-74/a3-margin-guard/live-strata-gates-2026-09-07.tsv"


def _refuse_production(dsn: str) -> None:
    name = urlsplit(dsn).path.lstrip("/")
    if name in ("km", "km_e6"):
        raise SystemExit(
            f"refusing to run the demonstration against {name!r}: it WRITES (inside a rolled-back "
            "transaction, but a rollback is not a permission). Point KM_DATABASE_URL at a lane "
            "test database."
        )


def _load_live_rows() -> list[dict[str, Any]]:
    """The 29 frozen live gate rows (read read-only in the A3 half; reused, never re-read)."""
    lines = LIVE_DUMP.read_text(encoding="utf-8").splitlines()
    rows = []
    for line in lines[1:]:
        st, lang, stage, metric, measured, threshold, passing, run = line.split("\t")
        rows.append(
            {
                "source_type": st,
                "language": lang,
                "stage": stage,
                "metric": metric,
                "measured": float(measured) if measured else None,
                "threshold": float(threshold) if threshold else None,
                "passing": passing == "t",
                "eval_run_id": None if run == "-" else run,
            }
        )
    return rows


def demo_a(conn) -> dict[str, Any]:
    """(a) the delta that enters the re-ingest, on a real schema, rolled back."""
    import lang_spot_check as lsc

    from km.claims.spot_check import spot_check_run_id, write_spot_check_rows
    from km.claims.strata_trust import Trust
    from km.evalx.strata_seed import WALK_SEED_PROFILE, seed_walk_strata

    out: dict[str, Any] = {}
    conn.execute(text("DELETE FROM km.strata_gates"))

    # a1 — the live 29-row table, replayed onto the 0041 schema through the DEFAULT.
    ins = text(
        "INSERT INTO km.strata_gates (source_type, language, stage, metric, measured, "
        "threshold, passing, eval_run_id) VALUES (:source_type, :language, :stage, :metric, "
        ":measured, :threshold, :passing, :eval_run_id)"
    )
    live = _load_live_rows()
    for row in live:
        conn.execute(ins, row)
    census = dict(
        conn.execute(text("SELECT trust, count(*) FROM km.strata_gates GROUP BY trust")).all()
    )
    out["a1_live_table_relabelled"] = {
        "rows_replayed": len(live),
        "by_trust": {str(k): int(v) for k, v in census.items()},
        "note": (
            "the DEFAULT does the work: 29 pre-0041 rows are all synthetic-transfer readings "
            "and are labelled T1-transferred without anyone touching them"
        ),
    }

    # a2 — the walk seed writes `seed-unevidenced` through the shared per-row upsert.
    conn.execute(text("DELETE FROM km.strata_gates"))
    seed_walk_strata(conn)
    seed_census = dict(
        conn.execute(text("SELECT trust, count(*) FROM km.strata_gates GROUP BY trust")).all()
    )
    run_ids = sorted(
        r[0] for r in conn.execute(text("SELECT DISTINCT eval_run_id FROM km.strata_gates")).all()
    )
    out["a2_seed_rows"] = {
        "rows": len(WALK_SEED_PROFILE),
        "by_trust": {str(k): int(v) for k, v in seed_census.items()},
        "eval_run_ids": run_ids,
        "note": "the seed keeps BOTH of its run ids ([F4b]) — `km strata revert` deletes by them",
    }

    # a3 — a re-seed over a stronger instrument REFUSES (monotone trust).
    conn.execute(
        text(
            "UPDATE km.strata_gates SET trust = 'human-gold' "
            "WHERE source_type = 'standard' AND language = 'en'"
        )
    )
    try:
        seed_walk_strata(conn)
        out["a3_monotone_refusal"] = {"refused": False}
    except ValueError as exc:
        out["a3_monotone_refusal"] = {"refused": True, "message": str(exc)[:220]}

    # a4 — a spot-check row carries its denominators in `evidence`.
    conn.execute(text("DELETE FROM km.strata_gates"))
    sha = uuid.uuid4().hex * 2
    doc_id = conn.execute(
        text(
            "INSERT INTO km.documents (sha256, filename, ext, source_type, authority_tier,"
            " language, status, canon_sha256, ingested_at)"
            " VALUES (:sha, 'demo.pdf', 'pdf', CAST('html' AS km.source_type), 2, 'de',"
            " 'active', :sha, now()) RETURNING doc_id"
        ),
        {"sha": sha},
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO km.chunks (doc_id, seq, kind, text, char_start, char_end, language)"
            " VALUES (:d, 0, 'text', 'abcde', 0, 5, 'de')"
        ),
        {"d": doc_id},
    )
    verdict = lsc.gate_rows(
        language="de",
        per_cell={"html": lsc.ScoreResult(0.74, 0.81, n_claims=210, n_silver=190)},
        control={"html": lsc.ScoreResult(0.80, 0.86, n_claims=300, n_silver=280)},
        eval_run_id=spot_check_run_id("de", "2026-09-07"),
    )
    rows = lsc.strip_reporting_keys(verdict)
    run_id = rows[0]["eval_run_id"]
    for r in rows:
        r.pop("eval_run_id", None)
    write_spot_check_rows(conn, "de", rows, eval_run_id=run_id, cfg=None)
    got = (
        conn.execute(
            text(
                "SELECT metric, trust, evidence FROM km.strata_gates "
                "WHERE language = 'de' ORDER BY metric"
            )
        )
        .mappings()
        .all()
    )
    out["a4_spot_check_evidence"] = {
        "rows": [
            {"metric": r["metric"], "trust": r["trust"], "evidence": r["evidence"]} for r in got
        ],
        "note": (
            "before 0041 lang_spot_check STRIPPED n_claims/n_silver, so no spot-check row in km "
            "could be audited against the n >= 150 condition the ruling puts on the instrument"
        ),
    }
    assert Trust.T1.value == "T1-transferred"
    conn.execute(text("DELETE FROM km.strata_gates"))
    return out


def demo_b_refusals(conn) -> list[dict[str, Any]]:
    """(b) the refusal battery: every guard fired with its own message."""
    from km.claims import silver_promote as sp

    pack_sha = "f" * 64
    good_run = sp.silver_run_id(pack_sha, "2026-09-07", rule_id="r1")

    sha = uuid.uuid4().hex * 2
    doc_id = conn.execute(
        text(
            "INSERT INTO km.documents (sha256, filename, ext, source_type, authority_tier,"
            " language, status, canon_sha256, ingested_at)"
            " VALUES (:sha, 'demo.pdf', 'pdf', CAST('standard' AS km.source_type), 2, 'en',"
            " 'active', :sha, now()) RETURNING doc_id"
        ),
        {"sha": sha},
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO km.chunks (doc_id, seq, kind, text, char_start, char_end, language)"
            " VALUES (:d, 0, 'text', 'abcde', 0, 5, 'en')"
        ),
        {"d": doc_id},
    )

    def rows(**over: Any) -> list[dict[str, Any]]:
        base = {
            "source_type": "standard",
            "language": "en",
            "stage": "extraction",
            "measured": 0.4908,
            "threshold": 0.30,
            "passing": True,
            "n_claims": 239,
            "n_silver": 163,
        }
        base.update(over)
        return [{**base, "metric": m} for m in sp.PROMOTION_METRICS]

    cases: list[tuple[str, dict[str, Any]]] = [
        ("the SHIPPED state: no rule is registered", {"rule_id": "silver-promote-r1"}),
        ("an empty rule_id cannot slip past the lookup", {"rule_id": ""}),
    ]
    results: list[dict[str, Any]] = []
    for name, kwargs in cases:
        try:
            sp.write_silver_gate_rows(
                conn, rows(), eval_run_id=good_run, pack_sha256=pack_sha, **kwargs
            )
            results.append({"case": name, "refused": False})
        except ValueError as exc:
            results.append({"case": name, "refused": True, "message": str(exc)[:200]})

    # With a rule registered, each remaining guard in turn.
    sp.RULES["r1"] = sp.PromotionRule(
        rule_id="r1",
        prereg="eval/packs/strata-silver/PREREG-strata-silver.md",
        describe="demo-only; the real rule is pinned at the E-final pre-registration",
        threshold_for=lambda row: 0.30,
    )
    sp.RULES["r-nobar"] = sp.PromotionRule(
        rule_id="r-nobar",
        prereg="eval/packs/strata-silver/PREREG-strata-silver.md",
        describe="demo-only: a rule that yields no bar for the row",
        threshold_for=lambda row: None,
    )
    try:
        battery: list[tuple[str, list[dict[str, Any]], dict[str, Any]]] = [
            ("under-powered cell (n_silver 149) writes NO ROW", rows(n_silver=149), {}),
            ("exempt source type html is refused (OI-52)", rows(source_type="html"), {}),
            (
                "a stale eval_run_id is refused",
                rows(),
                {
                    "eval_run_id": sp.silver_run_id(
                        pack_sha, "2026-09-07", rule_id="r1", extractor_version="extractor-v0.9"
                    )
                },
            ),
            ("an unknown metric is refused", [{**rows()[0], "metric": "f1"}], {}),
            (
                "a pack sha mismatch is refused",
                [{**r, "pack_sha256": "a" * 64} for r in rows()],
                {},
            ),
            ("a cell with no chunks is refused", rows(source_type="paper"), {}),
            # fold round 2, F1 — the bar and the verdict
            ("a promotion with no bar is refused", rows(), {"rule_id": "r-nobar"}),
            ("a row with no measurement is refused", rows(measured=None), {}),
            (
                "a caller threshold that disagrees with the rule is refused",
                rows(threshold=0.05),
                {},
            ),
            (
                "a caller passing=True under the rule's bar is refused",
                rows(measured=0.10, threshold=None),
                {},
            ),
        ]
        for name, rs, over in battery:
            kw = {"eval_run_id": good_run, "rule_id": "r1", "pack_sha256": pack_sha, **over}
            try:
                sp.write_silver_gate_rows(conn, rs, **kw)
                results.append({"case": name, "refused": False})
            except ValueError as exc:
                results.append({"case": name, "refused": True, "message": str(exc)[:200]})

        # monotone trust, on the real write path
        conn.execute(
            text(
                "INSERT INTO km.strata_gates (source_type, language, stage, metric, measured, "
                "threshold, passing, trust) VALUES ('standard','en','extraction',"
                "'silver_recall_floor',0.9,0.3,true,'human-gold')"
            )
        )
        try:
            sp.write_silver_gate_rows(
                conn, rows(), eval_run_id=good_run, rule_id="r1", pack_sha256=pack_sha
            )
            results.append({"case": "a silver run cannot lower human-gold", "refused": False})
        except ValueError as exc:
            results.append(
                {
                    "case": "a silver run cannot lower human-gold",
                    "refused": True,
                    "message": str(exc)[:200],
                }
            )
        conn.execute(text("DELETE FROM km.strata_gates"))
    finally:
        sp.RULES.pop("r1", None)
        sp.RULES.pop("r-nobar", None)
    return results


def demo_b_separation() -> dict[str, Any]:
    """(b) does the instrument separate a known-better from a known-worse case? Honestly: no."""
    arms = {}
    for arm in ("incumbent", "qwen38-27b"):
        doc = json.loads((E6_ROOT / arm / "tier2/realcorpus.json").read_text(encoding="utf-8"))
        arms[arm] = {
            "overall": round(doc["deterministic_floor_recall"], 4),
            "by_cell": {
                f"{s['stratum'][0]}/{s['stratum'][1]}": round(s["recall"], 4)
                for s in doc["by_stratum"]
            },
        }
    cells = sorted(set(arms["incumbent"]["by_cell"]) & set(arms["qwen38-27b"]["by_cell"]))
    deltas = {
        c: round(arms["qwen38-27b"]["by_cell"][c] - arms["incumbent"]["by_cell"][c], 4)
        for c in cells
    }
    wins = sum(1 for d in deltas.values() if d > 0.01)
    losses = sum(1 for d in deltas.values() if d < -0.01)
    return {
        "arms": arms,
        "deltas_candidate_minus_incumbent": deltas,
        "cells_candidate_better": wins,
        "cells_incumbent_better": losses,
        "verdict": (
            "the metric does NOT separate the pair consistently — the candidate wins "
            f"{wins} cell(s) and loses {losses}, and the owner ruled the pair 'roughly a wash' "
            "(D-IMPL-251). Construct validity (d) is therefore UNMET for an absolute-floor "
            "promotion rule on this matcher; the rule shape is an owner decision at the "
            "E-final pre-registration (binding A4-1)."
        ),
    }


def render_md(payload: dict[str, Any]) -> str:
    a = payload["a_delta_that_enters_the_reingest"]
    scores = payload["b_scorer_reproduction"]
    sep = payload["b_separation"]
    lines = [
        "# A4 / OI-192 — trust column + Fable-silver promotion writer: demonstration",
        "",
        "Two halves, labelled as binding A4-10 (`[F12]`) requires, because they are different",
        "kinds of evidence.",
        "",
        "## (a) The delta that enters the re-ingest — the D-IMPL-191 half",
        "",
        "Exercised against a real 0041 schema in ONE transaction, rolled back; nothing written.",
        "",
        f"1. **The live 29-row table, replayed:** {a['a1_live_table_relabelled']['rows_replayed']}"
        f" rows -> `{a['a1_live_table_relabelled']['by_trust']}`. "
        f"{a['a1_live_table_relabelled']['note']}.",
        f"2. **The walk seed:** {a['a2_seed_rows']['rows']} rows -> "
        f"`{a['a2_seed_rows']['by_trust']}`, run ids `{a['a2_seed_rows']['eval_run_ids']}` "
        f"({a['a2_seed_rows']['note']}).",
        f"3. **Monotone trust:** re-seeding over a `human-gold` row refused = "
        f"`{a['a3_monotone_refusal']['refused']}`.",
        "4. **Spot-check denominators now recorded:**",
        "",
        "| metric | trust | evidence |",
        "|---|---|---|",
    ]
    for row in a["a4_spot_check_evidence"]["rows"]:
        lines.append(f"| `{row['metric']}` | `{row['trust']}` | `{json.dumps(row['evidence'])}` |")
    lines += [
        "",
        f"   {a['a4_spot_check_evidence']['note']}.",
        "",
        "## (b) Report-only inputs to the owner's rule decision",
        "",
        "**NOT a D-IMPL-191 demonstration of a target case** — the promotion rule is unpinned",
        "(binding A4-1), so there is no target case to beat yet.",
        "",
        "### b1 — the scorer reproduces the frozen session-60 figure",
        "",
        f"Overall deterministic floor recall **{scores['overall_recall_floor']}** over "
        f"{scores['n_silver_total']} `fact` labels "
        f"(of {scores['n_silver_labels_all_kinds']} total: `{scores['kind_mix']}`) on "
        f"{scores['n_chunks']} chunks; {scores['n_claim_rows_raw']} claim rows deduped to "
        f"{scores['n_claim_rows_deduped']} sightings. Session 60 reported 49.8%.",
        "",
        "| cell | n_silver | recall floor | n_claims | precision | n >= 150 both? |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for key, cell in scores["cells"].items():
        eligible = cell["n_silver"] >= 150 and cell["n_claims"] >= 150
        exempt = cell["source_type"] in ("html", "other")
        verdict = "yes" if eligible else "no"
        if eligible and exempt:
            verdict = "yes — but EXEMPT, refused"
        rec = "-" if cell["silver_recall_floor"] is None else f"{cell['silver_recall_floor']:.4f}"
        pre = "-" if cell["silver_precision"] is None else f"{cell['silver_precision']:.4f}"
        lines.append(
            f"| `{key}` | {cell['n_silver']} | {rec} | {cell['n_claims']} | {pre} | {verdict} |"
        )
    eligible_cells = [
        k
        for k, c in scores["cells"].items()
        if c["n_silver"] >= 150
        and c["n_claims"] >= 150
        and c["source_type"] not in ("html", "other")
    ]
    lines += [
        "",
        f"**Consequence for the E-final leg:** on today's evidence exactly "
        f"{len(eligible_cells)} of {len(scores['cells'])} cells would be eligible at all "
        f"({', '.join('`' + c + '`' for c in eligible_cells) or 'none'}). The two cells with "
        "comfortable n are `html/en` and `html/ru`, which the writer must REFUSE (OI-52). "
        "E-final therefore has to draw a bigger, cell-stratified silver pack or it lights "
        "nothing.",
        "",
        "### b2 — the refusal battery",
        "",
        "| case | refused | message |",
        "|---|---|---|",
    ]
    for case in payload["b_refusals"]:
        msg = case.get("message", "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {case['case']} | {'YES' if case['refused'] else '**NO**'} | {msg} |")
    lines += [
        "",
        "### b3 — construct validity (d): does the instrument separate a known pair?",
        "",
        "The only real known-better/known-worse pair the project has is E6 round 1b's two arms",
        "(same pack, same matcher, frozen `realcorpus.json`).",
        "",
        "| cell | incumbent | candidate | delta |",
        "|---|---:|---:|---:|",
    ]
    inc = sep["arms"]["incumbent"]["by_cell"]
    cand = sep["arms"]["qwen38-27b"]["by_cell"]
    for cell, delta in sep["deltas_candidate_minus_incumbent"].items():
        lines.append(f"| `{cell}` | {inc[cell]:.4f} | {cand[cell]:.4f} | {delta:+.4f} |")
    lines += [
        f"| **overall** | {sep['arms']['incumbent']['overall']:.4f} | "
        f"{sep['arms']['qwen38-27b']['overall']:.4f} | "
        f"{sep['arms']['qwen38-27b']['overall'] - sep['arms']['incumbent']['overall']:+.4f} |",
        "",
        f"**{sep['verdict']}**",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="eval/reports/session-74/a4-trust-silver")
    ap.add_argument("--scores", default="eval/reports/session-74/a4-trust-silver/scores.json")
    args = ap.parse_args(argv)

    dsn = os.environ.get("KM_DATABASE_URL", "")
    if not dsn:
        raise SystemExit("KM_DATABASE_URL must name a LANE TEST database")
    _refuse_production(dsn)

    from km.common.config import driver_dsn
    from km.common.db import make_engine

    driver_dsn(allow_production=False)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = make_engine()
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            payload = {
                "a_delta_that_enters_the_reingest": demo_a(conn),
                "b_refusals": demo_b_refusals(conn),
            }
        finally:
            trans.rollback()  # the demonstration WRITES NOTHING

    payload["b_scorer_reproduction"] = json.loads(
        (REPO_ROOT / args.scores).read_text(encoding="utf-8")
    )
    payload["b_separation"] = demo_b_separation()

    out_dir = REPO_ROOT / args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "silver-strata-demo.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (out_dir / "silver-strata-demo.md").write_text(render_md(payload), encoding="utf-8")
    refused = sum(1 for c in payload["b_refusals"] if c["refused"])
    print(
        f"(a) live table -> "
        f"{payload['a_delta_that_enters_the_reingest']['a1_live_table_relabelled']['by_trust']}; "
        f"seed -> "
        f"{payload['a_delta_that_enters_the_reingest']['a2_seed_rows']['by_trust']}; "
        f"monotone refusal "
        f"{payload['a_delta_that_enters_the_reingest']['a3_monotone_refusal']['refused']}"
    )
    print(f"(b) refusal battery: {refused}/{len(payload['b_refusals'])} refused")
    print(
        f"(b) separation: {payload['b_separation']['cells_candidate_better']} better / "
        f"{payload['b_separation']['cells_incumbent_better']} worse cells"
    )
    print(f"wrote {out_dir / 'silver-strata-demo.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
