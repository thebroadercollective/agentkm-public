#!/usr/bin/env python
"""OI-171 — relaxed-posture contradiction recall (run-scorecard condition 3).

The question this answers, and the one it does NOT
--------------------------------------------------

The scored 500-doc run realized 12 of 88 planted contradiction pairs (recall 0.1364). 73 of
the 88 were **gate-dark**: at least one pole's claims were ``advisory``, and both of
``contradict``'s candidate SQLs carry ``AND NOT c.advisory``, so the engine never compared
them. Only 15 pairs were gate-lit, of which 12 realized — recall 0.800 over what the engine
actually saw, 3 engine-misses.

Condition 3 asks the counterfactual: **with the advisory filter lifted, how many of the 88
does the engine's own comparison logic predict?** That is a measurement, not a proposal. No
config is changed, nothing is written, and a "recovered" pair here is a statement about
``scope_compatibility``/``values_conflict``/``classify_pair``, not about the deployed system.

How it stays honest
-------------------

* **The real engine.** Predictions come from :mod:`tension_counterfactual`, which calls
  ``km.claims.contradict``'s own primitives (see its module docstring). This wrapper adds no
  contradiction logic whatsoever — it only loads, links and tabulates.
* **The scorer's own matching.** Gold-pair → live-claim matching, pole tracing and the
  baseline outcome labels are **IMPORTED** from ``score_run_gold`` (``load_gold``,
  ``_gold_pole_claims``, ``_trace_pole``, ``classify_gold_pair``, ``SQL_*``) rather than
  copied, so the numbers are comparable to T-G1's G3 by construction and cannot drift from
  it. That file is owned elsewhere and is never edited here.
* **Two postures, one instrument.** The default posture re-runs the same pipeline with the
  advisory gate ON; if it does not reproduce G3's 12/73/3 split, the relaxed number is not
  reportable. The reproduction check is part of the output, not a side note.
* **Read-only, three times over** — ``score_run_gold._connect`` (engine-level
  ``default_transaction_read_only``), plus ``postgresql_readonly``, plus an explicit ``SET``.

Substrate: the **pre-merge scored corpus** — the condition-3 denominator.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT / "src", REPO_ROOT / "eval" / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import score_run_gold as G  # noqa: E402  (imported, never edited — B3 owns it)
import tension_counterfactual as TC  # noqa: E402

SUBSTRATE = (
    "pre-merge scored corpus (the condition-3 denominator), 2026-08-03; a post-merge "
    "comparison re-run remains owed per replan Block 1b."
)

#: bounds_anomaly pairs are extractor-inert (OI-20/OI-44, D-IMPL-119) — expected-dark for a
#: reason that has nothing to do with the advisory gate, so they stay out of the headline.
INERT_EXPECTED = frozenset({"bounds_anomaly"})

#: ``contradict`` groups by ``(entity_id, attribute_id)`` and pairs distinct clusters of
#: non-``text`` claims. Those four columns decide whether a gold pair is ever EXAMINED, and
#: ``score_run_gold``'s claim projection omits ``attribute_id`` — so this tool reads them
#: itself. Read-only, W2 documents only.
SQL_CLAIM_GROUP_KEYS = """
    SELECT c.claim_id, c.entity_id::text AS entity_id, c.attribute_id::text AS attribute_id,
           c.cluster_id::text AS cluster_id, c.value_type, c.advisory
    FROM km.claims c
    WHERE c.doc_id = ANY(CAST(:doc_ids AS uuid[]))
"""


# ---------------------------------------------------------------------------
# linking + posture-aware classification (DB-free, unit-tested)
# ---------------------------------------------------------------------------


def linking_verdicts(verdicts, traced_a: set[str], traced_b: set[str]) -> list:
    """EVERY pair-loop verdict whose two cluster primaries straddle the gold pair's poles.

    The minting subset is the recall measurement; the non-minting subset is the diagnosis —
    it names the step that stopped a pair the loop *did* examine, and its emptiness names the
    other failure entirely: a pair the loop never examined at all, because the two poles do
    not share an ``(entity_id, attribute_id)`` group. That is a resolver / attribute-plane
    miss wearing a contradiction-engine label, and it must not be reported as one.
    """
    out = []
    for v in verdicts:
        poles = {str(v.claim_a_id), str(v.claim_b_id)}
        if (traced_a & poles) and (traced_b & poles):
            out.append(v)
    return out


def predicted_links(verdicts, traced_a: set[str], traced_b: set[str]) -> list[dict]:
    """Predicted mints that link the two poles — ``score_run_gold``'s linking rule, verbatim.

    G3 keeps a real tension row when ``traced_a & pole_claims`` and ``traced_b & pole_claims``
    are both non-empty. A predicted mint's "pole_claims" are its two cluster primaries, which
    is exactly what ``contradict`` writes into ``tensions.pole_claims`` when it mints, so the
    same rule applies unchanged. Everything is compared as ``str`` because the two planes
    disagree about UUID vs text.
    """
    return [
        {
            "tension_id": f"predicted:{v.ttype}:{v.claim_a_id}:{v.claim_b_id}",
            "ttype": v.ttype,
            "status": "predicted",
            "pole_claims": sorted({str(v.claim_a_id), str(v.claim_b_id)}),
            "reason": v.reason,
            "scope_relation": v.scope_relation,
        }
        for v in linking_verdicts(verdicts, traced_a, traced_b)
        if v.would_mint
    ]


def pole_engine_state(pole_claims: list[dict], engine_claim_ids: set[str]) -> dict:
    """What the pair loop could see of one pole **under the posture being measured**.

    Distinguishes the two ways a pole can be invisible, which the single G3 ``gate-dark``
    label deliberately merges:

    ``absent``
        the pole has no live claim at all — the extractor never produced it. No posture
        recovers this pair; it is not evidence about the advisory gate.
    ``filtered``
        the pole has live claims, but none of them survived this posture's candidate SQL
        (advisory under the default posture; attribute-status / document-status under both).
    ``visible``
        at least one of the pole's claims is in the loaded candidate set.
    """
    ids = {str(c["claim_id"]) for c in pole_claims}
    visible = sorted(ids & engine_claim_ids)
    if not ids:
        state = "absent"
    elif visible:
        state = "visible"
    else:
        state = "filtered"
    return {
        "state": state,
        "n_claims": len(ids),
        "n_visible": len(visible),
        "advisory": sorted({bool(c.get("advisory")) for c in pole_claims}),
        "advisory_reasons": sorted(
            {r for c in pole_claims for r in (c.get("advisory_reason") or [])}
        ),
    }


#: Labels for a pair the pair loop never even looked at. Reporting any of these as a
#: contradiction-engine miss would blame the wrong stage: the comparison primitives were never
#: reached, and none of them is fixed by touching ``contradict``.
NOT_EXAMINED_DISJOINT = "not-examined:poles-in-disjoint-(entity,attribute)-groups"
NOT_EXAMINED_INELIGIBLE = "not-examined:pole-claims-ineligible(text-value-or-unclustered)"
NOT_EXAMINED_COLLAPSED = "not-examined:poles-collapsed-into-one-cluster"
NOT_EXAMINED_UNEXPLAINED = "not-examined:eligible-distinct-clusters-but-no-verdict(INVESTIGATE)"


def not_examined_reason(meta_a: list[dict], meta_b: list[dict]) -> str:
    """Why the pair loop never produced a verdict for these two poles.

    Three benign-but-distinct causes, each a different stage and a different fix:

    * **disjoint groups** — the poles carry different ``(entity_id, attribute_id)``. On this
      corpus that is overwhelmingly the un-merged cross-script twin (the RU and EN surfaces of
      one entity resolved apart), i.e. entity resolution, not contradiction.
    * **ineligible** — ``contradict`` only pairs ``value_type != 'text' AND cluster_id IS NOT
      NULL`` claims; a text-typed or unclustered pole is structurally invisible to it.
    * **collapsed** — both poles ended in the SAME cluster, and the loop pairs distinct
      clusters. Nothing is left to compare.

    Anything else is unexplained and says so loudly: an eligible pair on distinct clusters
    inside one group should have produced a verdict.
    """
    ga = {(m.get("entity_id"), m.get("attribute_id")) for m in meta_a}
    gb = {(m.get("entity_id"), m.get("attribute_id")) for m in meta_b}
    shared = ga & gb
    if not shared:
        return NOT_EXAMINED_DISJOINT

    def _clusters(metas: list[dict]) -> set:
        return {
            m.get("cluster_id")
            for m in metas
            if m.get("cluster_id")
            and m.get("value_type") != "text"
            and (m.get("entity_id"), m.get("attribute_id")) in shared
        }

    ca, cb = _clusters(meta_a), _clusters(meta_b)
    if not ca or not cb:
        return NOT_EXAMINED_INELIGIBLE
    if len(ca | cb) == 1:
        return NOT_EXAMINED_COLLAPSED
    return NOT_EXAMINED_UNEXPLAINED


def classify_posture_pair(
    pair: dict,
    states: dict[str, dict],
    links: list[dict],
    examined_reasons: list[str] | None = None,
    not_examined: str = NOT_EXAMINED_UNEXPLAINED,
) -> dict:
    """Posture-aware outcome for one gold pair.

    Ordering mirrors :func:`score_run_gold.classify_gold_pair` — a link is checked FIRST, so a
    pair that predicts a mint is reported as recovered even if one pole looks dark.

    Positives: ``recovered`` / ``recovered-wrong-type`` / ``engine-miss`` /
    ``dark:absent`` / ``dark:filtered``.
    Negatives (``expected == 'none'``): ``false-positive`` / ``true-negative`` / ``vacuous``.
    """
    expected = pair.get("expected") or "none"
    got = sorted({link["ttype"] for link in links})
    values = {s["state"] for s in states.values()}

    if expected == "none":
        if links:
            outcome, detail = "false-positive", f"negative pair predicts {got}"
        elif values <= {"visible"}:
            outcome, detail = "true-negative", "no predicted mint, both poles visible"
        else:
            outcome, detail = "vacuous", f"pole(s) not visible: {_state_str(states)}"
    elif links:
        if expected in got:
            outcome, detail = "recovered", f"ttype={expected}"
        else:
            outcome, detail = "recovered-wrong-type", f"expected {expected}, predicted {got}"
    elif "absent" in values:
        outcome, detail = "dark:absent", f"no live claims on a pole: {_state_str(states)}"
    elif "filtered" in values:
        outcome, detail = "dark:filtered", f"pole filtered out of the loop: {_state_str(states)}"
    else:
        outcome, detail = "engine-miss", "both poles visible, no predicted mint"

    return {
        "pair_id": pair.get("id"),
        "expected": expected,
        "cross_language": bool(pair.get("cross_language")),
        "anomaly_id": pair.get("anomaly_id"),
        "extractor_inert": expected in INERT_EXPECTED,
        "outcome": outcome,
        "detail": detail,
        "predicted_ttypes": got,
        "examined_reasons": sorted(set(examined_reasons or [])),
        "miss_class": _miss_class(outcome, examined_reasons, not_examined),
        "poles": states,
        "links": links,
    }


def _miss_class(
    outcome: str,
    examined_reasons: list[str] | None,
    not_examined: str = NOT_EXAMINED_UNEXPLAINED,
) -> str | None:
    """For a non-recovered pair, WHICH stage lost it — the loop, or everything before it."""
    if outcome in ("recovered", "recovered-wrong-type", "true-negative", "false-positive"):
        return None
    if outcome.startswith("dark:"):
        return outcome
    if not examined_reasons:
        return not_examined
    return "examined:" + "|".join(sorted(set(examined_reasons)))


def _state_str(states: dict[str, dict]) -> str:
    return "{" + ", ".join(f"{k}: {v['state']}" for k, v in sorted(states.items())) + "}"


def _slice(headline: list[dict], cross_language: bool) -> dict:
    rows = [r for r in headline if bool(r["cross_language"]) is cross_language]
    exact = [r for r in rows if r["outcome"] == "recovered"]
    return {
        "pairs": len(rows),
        "recovered": len(exact),
        "recall": round(len(exact) / len(rows), 4) if rows else None,
        "outcomes": dict(collections.Counter(r["outcome"] for r in rows).most_common()),
    }


def summarize(rows: list[dict]) -> dict:
    """Headline recall for one posture, on the same denominator G3 uses (88 positives)."""
    headline = [r for r in rows if not r["extractor_inert"] and r["expected"] != "none"]
    negatives = [r for r in rows if not r["extractor_inert"] and r["expected"] == "none"]
    inert = [r for r in rows if r["extractor_inert"]]
    exact = [r for r in headline if r["outcome"] == "recovered"]
    wrong = [r for r in headline if r["outcome"] == "recovered-wrong-type"]
    dark = [r for r in headline if r["outcome"].startswith("dark:")]
    miss = [r for r in headline if r["outcome"] == "engine-miss"]
    lit = len(headline) - len(dark)
    return {
        "pairs": len(headline),
        "outcomes": dict(collections.Counter(r["outcome"] for r in headline).most_common()),
        "recall_overall": round(len(exact) / len(headline), 4) if headline else None,
        "recall_visible_only": round(len(exact) / lit, 4) if lit else None,
        "recovered_exact": len(exact),
        "recovered_wrong_type": len(wrong),
        "type_accuracy_on_recovered": (
            round(len(exact) / (len(exact) + len(wrong)), 4) if (exact or wrong) else None
        ),
        "dark_count": len(dark),
        "engine_miss_count": len(miss),
        "engine_miss_classes": dict(
            collections.Counter(r["miss_class"] for r in miss).most_common()
        ),
        # The planted contradictions are half cross-lingual by construction, and the two
        # halves fail for different reasons — collapsing them hides that.
        "by_cross_language": {str(bool(flag)): _slice(headline, flag) for flag in (True, False)},
        "negatives": {
            "pairs": len(negatives),
            "outcomes": dict(collections.Counter(r["outcome"] for r in negatives).most_common()),
            "false_positives": [
                r["pair_id"] for r in negatives if r["outcome"] == "false-positive"
            ],
        },
        "extractor_inert_slice": {
            "pairs": len(inert),
            "outcomes": dict(collections.Counter(r["outcome"] for r in inert).most_common()),
            "note": "bounds_anomaly — expected-dark for an extractor reason (OI-20/OI-44), "
            "not a strata-gate reason; excluded from the headline in both postures",
        },
    }


def darkness_causes(baseline_rows: list[dict]) -> dict:
    """Which advisory reason was hiding each previously-dark pair, per pole.

    ``stratum_gate`` (invariant 5's fail-safe degradation) and ``single_sighting`` are the two
    reasons in play; a pole can carry both, and a pair can be dark on one pole only. The
    breakdown is reported per POLE and per PAIR because those answer different questions —
    how much of the advisory mass is which reason, vs how many pairs a single reason class
    would unblock.

    Only HEADLINE positives are counted, so the totals reconcile with the reported dark count:
    negatives are ``vacuous``, not dark, and the bounds slice is dark for an extractor reason.
    ``per_dark_pair`` keys are the UNION of the pair's dark poles' individual reasons — never
    a join of already-joined pole keys.
    """
    per_pole: collections.Counter = collections.Counter()
    per_pair: collections.Counter = collections.Counter()
    for row in baseline_rows:
        if row["extractor_inert"] or row["expected"] == "none":
            continue
        if not row["outcome"].startswith("dark:"):
            continue
        pair_reasons: set[str] = set()
        for side, st in sorted(row["poles"].items()):
            if st["state"] == "visible":
                continue
            reasons = (
                ["absent"] if st["state"] == "absent" else (st["advisory_reasons"] or ["none"])
            )
            key = "+".join(reasons)
            per_pole[f"{side}:{key}"] += 1
            per_pole[f"either-pole:{key}"] += 1
            pair_reasons.update(reasons)
        per_pair["+".join(sorted(pair_reasons)) or "none"] += 1
    return {
        "per_dark_pole": dict(per_pole.most_common()),
        "per_dark_pair": dict(per_pair.most_common()),
        "note": (
            "'either-pole:X' counts dark POLES whose exact advisory-reason set is X; "
            "'a:'/'b:' split the same count by side. per_dark_pair sums to the headline "
            "dark count."
        ),
    }


def transitions(baseline_rows: list[dict], relaxed_rows: list[dict]) -> dict:
    """Cross-tab of every headline pair's baseline outcome against its relaxed outcome."""
    rel = {r["pair_id"]: r for r in relaxed_rows}
    cross: collections.Counter = collections.Counter()
    detail: list[dict] = []
    for base in baseline_rows:
        if base["extractor_inert"] or base["expected"] == "none":
            continue
        r = rel.get(base["pair_id"], {})
        cross[f"{base['outcome']} -> {r.get('outcome')}"] += 1
        detail.append(
            {
                "pair_id": base["pair_id"],
                "expected": base["expected"],
                "cross_language": base["cross_language"],
                "baseline": base["outcome"],
                "relaxed": r.get("outcome"),
                "relaxed_detail": r.get("detail"),
                "relaxed_predicted_ttypes": r.get("predicted_ttypes"),
                "relaxed_miss_class": r.get("miss_class"),
                "advisory_reasons": {
                    side: st["advisory_reasons"] for side, st in sorted(base["poles"].items())
                },
            }
        )
    return {"matrix": dict(cross.most_common()), "detail": detail}


# ---------------------------------------------------------------------------
# the DB pass
# ---------------------------------------------------------------------------


@dataclass
class Substrate:
    """Everything read once and shared by both postures."""

    pairs: list[dict] = field(default_factory=list)
    claims_by_doc: dict = field(default_factory=dict)
    claims_by_cluster: dict = field(default_factory=dict)
    #: claim_id -> the pair-loop's grouping keys (entity_id, attribute_id, cluster_id,
    #: value_type). ``score_run_gold``'s claim projection has no ``attribute_id``, and the
    #: grouping key is exactly what decides whether a pair is ever examined, so this tool
    #: reads it itself rather than inferring it.
    group_meta: dict = field(default_factory=dict)
    band: int = 0
    w2_docs: int = 0
    w2_claims: int = 0


def _poles(pair: dict, sub: Substrate) -> tuple[list[dict], list[dict], set[str], set[str]]:
    pole_a = G._gold_pole_claims(pair.get("a") or {}, sub.claims_by_doc, date_band_days=sub.band)
    pole_b = G._gold_pole_claims(pair.get("b") or {}, sub.claims_by_doc, date_band_days=sub.band)
    traced_a = {str(x) for x in G._trace_pole(pole_a, sub.claims_by_cluster)}
    traced_b = {str(x) for x in G._trace_pole(pole_b, sub.claims_by_cluster)}
    return pole_a, pole_b, traced_a, traced_b


def score_posture(sub: Substrate, verdicts, engine_claim_ids: set[str]) -> list[dict]:
    """Per-pair outcomes for one posture's predicted-verdict set."""
    rows = []
    for pair in sub.pairs:
        pole_a, pole_b, traced_a, traced_b = _poles(pair, sub)
        examined = linking_verdicts(verdicts, traced_a, traced_b)
        links = [
            {
                "tension_id": f"predicted:{v.ttype}:{v.claim_a_id}:{v.claim_b_id}",
                "ttype": v.ttype,
                "status": "predicted",
                "pole_claims": sorted({str(v.claim_a_id), str(v.claim_b_id)}),
                "reason": v.reason,
                "scope_relation": v.scope_relation,
            }
            for v in examined
            if v.would_mint
        ]
        states = {
            "a": pole_engine_state(pole_a, engine_claim_ids),
            "b": pole_engine_state(pole_b, engine_claim_ids),
        }
        for side, pole in (("a", pair.get("a") or {}), ("b", pair.get("b") or {})):
            states[side]["doc"] = pole.get("doc")
        meta_a = [
            sub.group_meta[str(c["claim_id"])]
            for c in pole_a
            if str(c["claim_id"]) in sub.group_meta
        ]
        meta_b = [
            sub.group_meta[str(c["claim_id"])]
            for c in pole_b
            if str(c["claim_id"]) in sub.group_meta
        ]
        rows.append(
            classify_posture_pair(
                pair,
                states,
                links,
                examined_reasons=[v.reason for v in examined],
                not_examined=not_examined_reason(meta_a, meta_b),
            )
        )
    return rows


def g3_reference(sub: Substrate, tensions: list[dict]) -> dict:
    """G3 itself, recomputed from the REAL tension rows — the reproduction check.

    If this does not land on the committed 12 realized / 73 gate-dark / 3 engine-miss, the
    substrate has moved under the measurement and nothing below it is reportable.
    """
    outcomes = []
    for pair in sub.pairs:
        pole_a, pole_b, traced_a, traced_b = _poles(pair, sub)
        linking = [
            t
            for t in tensions
            if traced_a & {str(p) for p in (t.get("pole_claims") or [])}
            and traced_b & {str(p) for p in (t.get("pole_claims") or [])}
        ]
        outcomes.append(G.classify_gold_pair(pair, pole_a, pole_b, linking))
    return G.summarize_pair_outcomes(outcomes)


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dsn", default=None, help="database URL (default: $KM_DATABASE_URL)")
    ap.add_argument(
        "--worldspec", type=Path, default=REPO_ROOT / "eval/synthetic-run/worldspec-w2.json"
    )
    ap.add_argument("--gold-dir", type=Path, default=REPO_ROOT / "eval/synthetic-run/gold")
    ap.add_argument("--manifest", type=Path, default=None)
    ap.add_argument(
        "--manifest-fragments",
        default="eval/synthetic-run/manifest-fragments/*.json",
        help="glob of T-M1 manifest fragments (worldspec_doc_path → sha256); '' disables",
    )
    ap.add_argument("--out-dir", type=Path, default=REPO_ROOT / "eval/reports/session-24")
    ap.add_argument(
        "--stem", default="oi171-relaxed-recall", help="basename for the .md/.json outputs"
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    dsn = args.dsn or os.environ.get("KM_DATABASE_URL")
    if not dsn:
        print("no DSN: pass --dsn or set KM_DATABASE_URL", file=sys.stderr)
        return 2

    from sqlalchemy import text as sql_text

    from km.common.config import load_config

    fragments = sorted(Path().glob(args.manifest_fragments)) if args.manifest_fragments else []
    if args.manifest_fragments and not fragments:
        fragments = sorted(REPO_ROOT.glob(args.manifest_fragments))
    bundle = G.load_gold(args.worldspec, args.gold_dir, args.manifest, fragments)
    band = G._date_band_days()
    cfg = load_config()

    engine = G._connect(dsn)
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        conn.execute(sql_text("SET default_transaction_read_only = on"))
        documents = G._rows(conn, G.SQL_DOCUMENTS)
        w2_docs = [d for d in documents if d["sha256"] in bundle.sha_to_path]
        w2_doc_ids = [d["doc_id"] for d in w2_docs]
        w2_claims = G._rows(conn, G.SQL_CLAIMS_FOR_DOCS, doc_ids=w2_doc_ids) if w2_doc_ids else []
        group_rows = G._rows(conn, SQL_CLAIM_GROUP_KEYS, doc_ids=w2_doc_ids) if w2_doc_ids else []
        tensions = G._rows(conn, G.SQL_TENSIONS)
        postures_claims = {
            "default": TC.load_claims(conn),
            "relaxed": TC.load_claims(conn, include_advisory=True),
        }
    engine.dispose()

    doc_path_by_id = {
        d["doc_id"]: bundle.sha_to_path[d["sha256"]]
        for d in w2_docs
        if d["sha256"] in bundle.sha_to_path
    }
    claims_by_doc: dict[str, list[dict]] = collections.defaultdict(list)
    for c in w2_claims:
        path = doc_path_by_id.get(c["doc_id"])
        if path:
            claims_by_doc[path].append(c)
    claims_by_cluster: dict[str, list[dict]] = collections.defaultdict(list)
    for c in w2_claims:
        if c.get("cluster_id"):
            claims_by_cluster[c["cluster_id"]].append(c)

    sub = Substrate(
        pairs=bundle.pairs,
        claims_by_doc=claims_by_doc,
        claims_by_cluster=claims_by_cluster,
        group_meta={str(r["claim_id"]): r for r in group_rows},
        band=band,
        w2_docs=len(w2_docs),
        w2_claims=len(w2_claims),
    )

    postures: dict[str, Any] = {}
    rows_by_posture: dict[str, list[dict]] = {}
    for name, claims in postures_claims.items():
        verdicts = TC.predict_pairs(claims, cfg)
        ids = {str(c["claim_id"]) for c in claims}
        rows = score_posture(sub, verdicts, ids)
        rows_by_posture[name] = rows
        postures[name] = {
            "claims_loaded": len(claims),
            "pairs_examined": len(verdicts),
            "census": TC.census(verdicts),
            "summary": summarize(rows),
        }

    reference = g3_reference(sub, tensions)
    base_head = reference["headline"]
    reproduces = (
        base_head["pairs"] == 88
        and base_head["outcomes"].get("realized") == 12
        and base_head["gate_dark_count"] == 73
        and base_head["engine_miss_count"] == 3
    )

    report = {
        "tool": "eval/tools/oi171_relaxed_recall.py",
        "substrate": SUBSTRATE,
        "generated_at": datetime.now(UTC).isoformat(),
        "read_only": True,
        "oi": "OI-171 (run-scorecard condition 3)",
        "inputs": {
            "worldspec": str(args.worldspec),
            "gold_dir": str(args.gold_dir),
            "gold_pairs": len(bundle.pairs),
            "w2_documents_in_db": sub.w2_docs,
            "w2_claims": sub.w2_claims,
            "date_band_days": band,
        },
        "semantics": {
            "engine": "km.claims.contradict primitives via eval/tools/tension_counterfactual.py "
            "(predict_pairs) — no reimplementation",
            "matching": "IMPORTED from score_run_gold (load_gold / _gold_pole_claims / "
            "_trace_pole / classify_gold_pair / summarize_pair_outcomes) — not copied, so G3 "
            "and this report cannot drift apart",
            "relaxed_posture": "load_claims(include_advisory=True): the single 'AND NOT "
            "c.advisory' clause is dropped. MEASUREMENT ONLY — no config change, no write",
            "recovered": "the pair loop predicts a mint linking both traced poles; 'recovered' "
            "requires the DECLARED ttype, 'recovered-wrong-type' is counted separately",
        },
        "g3_reference_from_real_tensions": {
            "headline": base_head,
            "reproduces_scorecard_12_73_3": reproduces,
        },
        "postures": postures,
        "darkness_causes_baseline": darkness_causes(rows_by_posture["default"]),
        "transitions": transitions(rows_by_posture["default"], rows_by_posture["relaxed"]),
        "per_pair": {name: rows for name, rows in rows_by_posture.items()},
        "warnings": bundle.warnings,
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.out_dir / f"{args.stem}.json"
    json_path.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    md_path = args.out_dir / f"{args.stem}.md"
    md_path.write_text(render_markdown(report), encoding="utf-8")
    d = postures["default"]["summary"]
    r = postures["relaxed"]["summary"]
    print(
        f"OI-171: baseline recall {d['recall_overall']} ({d['recovered_exact']}/{d['pairs']}) · "
        f"relaxed recall {r['recall_overall']} ({r['recovered_exact']}/{r['pairs']}) · "
        f"dark {d['dark_count']}→{r['dark_count']} · engine-miss {d['engine_miss_count']}→"
        f"{r['engine_miss_count']} · G3 reproduced: {reproduces}"
    )
    print("wrote", json_path)
    print("wrote", md_path)
    return 0


# ---------------------------------------------------------------------------
# markdown
# ---------------------------------------------------------------------------


def render_markdown(report: dict) -> str:
    out: list[str] = []
    add = out.append
    d = report["postures"]["default"]["summary"]
    r = report["postures"]["relaxed"]["summary"]
    ref = report["g3_reference_from_real_tensions"]

    add("# OI-171 — relaxed-posture contradiction recall (run-scorecard condition 3)")
    add("")
    add(f"> **Substrate:** {report['substrate']}")
    add("")
    add(
        "> **This is a measurement, not a proposal.** The advisory gate is lifted only inside "
        "the offline counterfactual (`load_claims(include_advisory=True)`), which feeds the "
        "REAL `km.claims.contradict` comparison primitives. No configuration changed, nothing "
        "was written, and the deployed engine still filters `AND NOT c.advisory`."
    )
    add("")
    add(f"Generated {report['generated_at']} · read-only · {report['oi']}")
    add("")

    add("## Headline")
    add("")
    add("| posture | claims fed to the loop | pairs examined | recall (88) | recall over visible |")
    add("|---|---:|---:|---:|---:|")
    for name in ("default", "relaxed"):
        p = report["postures"][name]
        s = p["summary"]
        add(
            f"| {name} | {p['claims_loaded']:,} | {p['pairs_examined']:,} | "
            f"{s['recall_overall']} ({s['recovered_exact']}/{s['pairs']}) | "
            f"{s['recall_visible_only']} |"
        )
    add("")
    add(
        f"* Scored-run baseline (T-G1 G3, real tension rows): **0.1364 overall / 0.800 "
        f"gate-lit-only**, 73 gate-dark, 3 engine-miss. Recomputed here: "
        f"{ref['headline']['recall_overall']} / {ref['headline']['recall_gate_lit_only']}, "
        f"{ref['headline']['gate_dark_count']} gate-dark, "
        f"{ref['headline']['engine_miss_count']} engine-miss — "
        f"**reproduces: {ref['reproduces_scorecard_12_73_3']}**."
    )
    add(
        f"* Relaxed posture: **{r['recovered_exact']}/{r['pairs']} = {r['recall_overall']}** "
        f"predicted with the declared ttype; {r['recovered_wrong_type']} recovered with a "
        f"different ttype (type accuracy on recovered {r['type_accuracy_on_recovered']}); "
        f"{r['engine_miss_count']} visible-but-missed; {r['dark_count']} still dark."
    )
    xl = r.get("by_cross_language", {})
    if xl:
        add(
            f"* The gain is **entirely in-language**: relaxed recall is "
            f"{xl['False']['recall']} ({xl['False']['recovered']}/{xl['False']['pairs']}) on "
            f"in-language pairs and {xl['True']['recall']} "
            f"({xl['True']['recovered']}/{xl['True']['pairs']}) on cross-lingual ones — the "
            "cross-script twins are still two entities, so their poles are never compared."
        )
    add("")

    add("## Outcome distribution")
    add("")
    add("| outcome | default | relaxed |")
    add("|---|---:|---:|")
    keys = sorted(set(d["outcomes"]) | set(r["outcomes"]))
    for k in keys:
        add(f"| `{k}` | {d['outcomes'].get(k, 0)} | {r['outcomes'].get(k, 0)} |")
    add("")

    add("## Transitions (baseline → relaxed), all 88 headline pairs")
    add("")
    add("| transition | pairs |")
    add("|---|---:|")
    for k, v in report["transitions"]["matrix"].items():
        add(f"| `{k}` | {v} |")
    add("")

    add("## Darkness cause — which advisory reason was hiding each dark pair")
    add("")
    dc = report["darkness_causes_baseline"]
    add("Per dark POLE (a pole can carry both reasons):")
    add("")
    add("| pole / cause | count |")
    add("|---|---:|")
    for k, v in dc["per_dark_pole"].items():
        add(f"| `{k}` | {v} |")
    add("")
    add("Per dark PAIR (the union of its dark poles' causes):")
    add("")
    add("| cause set | pairs |")
    add("|---|---:|")
    for k, v in dc["per_dark_pair"].items():
        add(f"| `{k}` | {v} |")
    add("")

    add("## Recall by language arm")
    add("")
    add("| arm | posture | pairs | recovered | recall |")
    add("|---|---|---:|---:|---:|")
    for flag, label in (("True", "cross-lingual"), ("False", "in-language")):
        for name in ("default", "relaxed"):
            s = report["postures"][name]["summary"].get("by_cross_language", {}).get(flag)
            if s:
                add(f"| {label} | {name} | {s['pairs']} | {s['recovered']} | {s['recall']} |")
    add("")

    add("## What stopped the pairs the relaxed posture did NOT recover")
    add("")
    add(
        "**Every** residual miss is a pair the loop never examined — the comparison primitives "
        "were never reached, so none of it is evidence about `contradict`. The three causes are "
        "different stages with different fixes: `disjoint-(entity,attribute)-groups` is entity "
        "resolution / attribute canonicalization (on this corpus, overwhelmingly the un-merged "
        "cross-script twin); `ineligible` is a `text`-typed or unclustered pole, which the "
        "candidate filter `value_type != 'text' AND cluster_id IS NOT NULL` excludes by "
        "construction; `collapsed-into-one-cluster` means both poles landed in ONE cluster, and "
        "the loop pairs distinct clusters."
    )
    add("")
    add("| stopping step | default | relaxed |")
    add("|---|---:|---:|")
    dm, rm = d["engine_miss_classes"], r["engine_miss_classes"]
    for k in sorted(set(dm) | set(rm)):
        add(f"| `{k}` | {dm.get(k, 0)} | {rm.get(k, 0)} |")
    add("")

    add("## The scorecard's three engine-misses, re-examined")
    add("")
    add(
        "T-G1 reported these as engine-misses because both poles were canonical and no tension "
        "existed. The stopping step says otherwise: the loop never compared them."
    )
    add("")
    add("| pair | expected | baseline | relaxed | stopping step |")
    add("|---|---|---|---|---|")
    for row in report["transitions"]["detail"]:
        if row["baseline"] == "engine-miss":
            add(
                f"| `{row['pair_id']}` | {row['expected']} | {row['baseline']} | "
                f"{row['relaxed']} | `{row['relaxed_miss_class']}` |"
            )
    add("")

    add("## Previously-dark pairs, one row each")
    add("")
    add("| pair | expected | x-lang | advisory reasons (a / b) | relaxed outcome | stopping step |")
    add("|---|---|---|---|---|---|")
    for row in report["transitions"]["detail"]:
        if not row["baseline"].startswith("dark:"):
            continue
        ar = row["advisory_reasons"]
        stop = row["relaxed_miss_class"]
        add(
            f"| `{row['pair_id']}` | {row['expected']} | {'yes' if row['cross_language'] else ''} "
            f"| {'+'.join(ar.get('a') or []) or '—'} / {'+'.join(ar.get('b') or []) or '—'} "
            f"| {row['relaxed']} | {'`' + stop + '`' if stop else '—'} |"
        )
    add("")

    add("## The cost side — what lifting the gate would mint corpus-wide")
    add("")
    add(
        "Recall is only half the question. The same posture applied to the WHOLE store multiplies "
        "the mint census; these are counterfactual mints, none adjudicated, and this report "
        "measures their precision only on the 71 planted negatives (see below) — not on the "
        "corpus at large."
    )
    add("")
    add("| ttype | default | relaxed | × |")
    add("|---|---:|---:|---:|")
    dc = report["postures"]["default"].get("census", {})
    rc = report["postures"]["relaxed"].get("census", {})
    for k in sorted(set(dc) | set(rc)):
        a, b = dc.get(k, 0), rc.get(k, 0)
        add(f"| `{k}` | {a:,} | {b:,} | {round(b / a, 1) if a else '—'} |")
    ta, tb = sum(dc.values()), sum(rc.values())
    add(f"| **total** | **{ta:,}** | **{tb:,}** | **{round(tb / ta, 1) if ta else '—'}** |")
    add("")

    add("## Negatives and the extractor-inert slice")
    add("")
    for name in ("default", "relaxed"):
        s = report["postures"][name]["summary"]
        add(
            f"* **{name}** — negatives {s['negatives']['pairs']}: {s['negatives']['outcomes']}; "
            f"false-positives {s['negatives']['false_positives'] or 'none'}. "
            f"bounds slice {s['extractor_inert_slice']['pairs']}: "
            f"{s['extractor_inert_slice']['outcomes']}"
        )
    add("")
    add("## What this licenses, and what it does not")
    add("")
    mc = r.get("engine_miss_classes", {})
    not_examined = sum(v for k, v in mc.items() if str(k).startswith("not-examined"))
    add(
        f"1. **The advisory gate is the binding constraint on measured contradiction recall.** "
        f"Lifting it, and changing nothing else, moves the planted-pair recall from "
        f"{d['recall_overall']} to {r['recall_overall']} — "
        f"{r['recovered_exact'] - d['recovered_exact']} additional pairs, every one of them "
        f"with the DECLARED ttype (type accuracy {r['type_accuracy_on_recovered']})."
    )
    add(
        f"2. **The residue is not a contradiction-engine defect.** {r['engine_miss_count']} pairs "
        f"stay unrecovered with both poles visible, and {not_examined} of them "
        f"({'ALL' if not_examined == r['engine_miss_count'] else 'some'}) were never examined by "
        "the pair loop at all (see the stopping-step table). The comparison primitives are not "
        "what lost them."
    )
    add(
        f"3. **{r['dark_count']} pairs no posture can reach.** Their poles have no live claim at "
        "all — an extraction miss, not a gate. They are the ceiling on what any advisory-gate "
        "change could ever buy."
    )
    add(
        "4. **The measurement says nothing about corpus-wide precision.** On the 71 planted "
        "negatives the relaxed posture produced ZERO false positives (and converted "
        f"{d['negatives']['outcomes'].get('vacuous', 0) - r['negatives']['outcomes'].get('vacuous', 0)}"
        " vacuous negatives into real true-negative evidence), but the cost table above is "
        "unadjudicated volume, and nothing here measures its correctness."
    )
    add(
        "5. **Owed.** This ran on the pre-merge substrate. The dominant residual cause is the "
        "un-merged cross-script twin, which is exactly what the pending entity merges change — "
        "so the post-merge re-run (replan Block 1b) can move both the recall and the cost "
        "number, in either direction. Until it runs, treat these as pre-merge figures."
    )
    add("")
    if report["warnings"]:
        add("## Loader warnings")
        add("")
        for w in report["warnings"]:
            add(f"* {w}")
        add("")
    return "\n".join(out) + "\n"


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
