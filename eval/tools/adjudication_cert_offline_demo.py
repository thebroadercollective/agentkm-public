"""Offline re-decide of the SPENT cert-1 streams under the D-IMPL-197 fixes.

DEMONSTRATED-EFFECT EVIDENCE ONLY. This tool re-scores the frozen session-43
certification-attempt-1 gold + machine streams under the corrected adjudication plane
(merge threshold 0.90, the ``M8_fragment_name`` / ``M9_identifier_only_descriptive``
production guards, the surface-only ``part_no`` harvest) so the fixes can be shown
beating the cases they were designed for. The gold it runs on is the gold those fixes
were written from: the result is selection-biased by construction and is NEVER
certification evidence — certification needs a fresh draw and a fresh model pass.

Pure files: no DB, no model call, no writes outside ``--out``.

Two readings are reported, because the ``part_no`` change is only partly replayable:

* **Reading A** — the journaled first-pass replicates re-decided through
  ``verdict.decide()`` as it stands today (0.90 + M8/M9), with the declared M3/M6 floors,
  and the M5 (swap-verifier) / M7 (hypernym-verifier) journal demotions re-applied.
  Those two came from SECOND model passes whose replicates are not in the first-pass
  stream, so they cannot be reconstructed — they are carried over verbatim.
* **Reading B** — Reading A plus each side's ``identifiers`` recomputed from its own
  snapshot with the new ``hardid.harvest_identifiers``. This OVERSTATES the fix (see
  :data:`OVERSTATEMENT`) and is labelled as a second reading, never as the headline.

Usage::

    PYTHONPATH=eval/tools python eval/tools/adjudication_cert_offline_demo.py
"""

from __future__ import annotations

import argparse
import dataclasses
import json
from pathlib import Path
from typing import Any

import adjudication_replay as R
from adjudication_cert_scorecard import RawActionInvariantError, load_jsonl, score_rules
from candidate_floors import resolve_floors

from km.claims import hardid
from km.claims.adjudication import verdict as V
from km.claims.adjudication.features import pair_features

BANNER = (
    "DEMONSTRATED-EFFECT EVIDENCE ONLY (D-IMPL-197): computed on the SPENT cert-1 gold "
    "that motivated these changes — selection-biased by construction; never certification "
    "evidence. Rule 2 is carried by D-IMPL-197 (b)."
)
OVERSTATEMENT = (
    "Reading B OVERSTATES the effect: re-harvesting `harvest_identifiers(canonical_name, "
    "description)` runs the regexes over transliterated names and ALSO drops "
    "extractor-supplied `entities[].identifiers` that the production harvest never sees. "
    "It is a labelled second reading, not the headline."
)

DEFAULT_GOLD = Path("eval/reports/session-43/cert/gold")
DEFAULT_MACHINE = Path("eval/reports/session-43/cert/machine/f7-stack")
DEFAULT_OUT = Path("eval/reports/session-43/cert/attempt-2-offline-demo")
DEFAULT_FLOORS = ("M3_zero_claim_side_no_identity", "M6_single_token_containment")
#: The journals whose demotions a replay cannot reconstruct (A7), in application order.
JOURNALS = (("decisions-verifier.jsonl", "m5_journal"), ("decisions-hypernym.jsonl", "m7_journal"))
RULE_KEYS = ("1a", "1b", "1c_seed", "2", "4", "5")


# --------------------------------------------------------------------------- inputs
def load_gold(gold_dir: Path) -> tuple[dict[str, dict], dict[str, str]]:
    """``(items_by_item_id, verdict_by_item_id)`` — items without a verdict are dropped."""
    lines = load_jsonl(gold_dir / "manifest.jsonl")
    if not lines or not lines[0].get("_header"):
        raise ValueError(f"{gold_dir / 'manifest.jsonl'}: missing/headerless gold manifest")
    items = {r["item_id"]: r for r in lines[1:]}
    verdicts = {v["item_id"]: v["verdict"] for v in load_jsonl(gold_dir / "verdicts.jsonl")}
    return {i: r for i, r in items.items() if i in verdicts}, verdicts


def journal_demotions(machine_dir: Path) -> dict[str, tuple[str, str]]:
    """``pair_key -> (override_label, source)`` for every journaled demotion."""
    out: dict[str, tuple[str, str]] = {}
    for filename, source in JOURNALS:
        path = machine_dir / filename
        if not path.exists():
            continue
        for row in load_jsonl(path):
            if row.get("demoted"):
                out[str(row.get("pair_key") or row.get("item_id"))] = (
                    str(row.get("override") or ""),
                    source,
                )
    return out


def reharvest_side(side: Any) -> Any:
    """A pack side whose identifiers are re-derived from its own snapshot (Reading B)."""
    facts = dataclasses.replace(
        side.facts,
        identifiers=hardid.harvest_identifiers(side.facts.canonical_name, side.description or ""),
    )
    return dataclasses.replace(side, facts=facts)


# --------------------------------------------------------------------------- the re-decide
def redecide(
    gold_dir: Path,
    machine_dir: Path,
    *,
    merge_threshold: float = V.DEFAULT_MERGE_THRESHOLD,
    floors: tuple[str, ...] | list[str] = DEFAULT_FLOORS,
    reharvest: bool = False,
) -> list[dict]:
    """One final decision per first-pass record, under the corrected plane.

    Keyed on ``pair_key`` throughout (A7): both journals carry it and it is the only key
    that survives a reset. A journal demotion is re-applied ONLY when the re-decided
    action is still ``merge`` — if 0.90 / M3 / M6 / M8 / M9 already abstained the pair,
    the deterministic attribution is the honest one and is kept (``source: redecided``).
    """
    packs = R.packs_by_pair_key(gold_dir / "manifest.jsonl")
    items, _ = load_gold(gold_dir)
    by_pair = {it["pair_key"]: it for it in items.values()}
    demotions = journal_demotions(machine_dir)
    seam, arity = R.seam_status()
    if seam != "src":
        raise RuntimeError(
            "verdict.decide(merge_floors=) is not drivable in this tree — the demo would "
            "measure an emulation of the plane instead of the plane"
        )
    R.seam_floors(list(floors))  # assert the declared floors resolve through the live seam
    cfg = R.ReplayConfig(
        floors=tuple(resolve_floors(list(floors))), merge_threshold=merge_threshold
    )

    out: list[dict] = []
    for rec in V.read_decisions(machine_dir / "decisions-firstpass.jsonl"):
        pack = packs.get(rec.pair_key) or packs.get(rec.item_id)
        if pack is None:
            raise ValueError(f"first-pass record {rec.pair_key[:12]} has no gold pack")
        if reharvest:
            pack = dataclasses.replace(
                pack, left=reharvest_side(pack.left), right=reharvest_side(pack.right)
            )
        feats = pair_features(pack.left.facts, pack.right.facts)
        verdict, _fired = R.decide_with_floors(
            pack,
            feats,
            rec.replicates,
            cfg=cfg,
            seam=seam,
            arity=arity,
            left_name=pack.left.facts.canonical_name,
            right_name=pack.right.facts.canonical_name,
        )
        source = "redecided"
        label, journal_source = demotions.get(rec.pair_key, ("", ""))
        if label and verdict.action == V.ACTION_MERGE:
            verdict = R._floor_verdict(
                verdict,
                label,
                combined_claims=int(feats.combined_claims),
                residue_max=cfg.residue_max_combined_claims,
            )
            source = journal_source
        item = by_pair.get(rec.pair_key, {})
        out.append(
            {
                "item_id": rec.item_id,
                "pair_key": rec.pair_key,
                "action": verdict.action,
                "tier": verdict.tier,
                "override": verdict.override,
                "confidence": verdict.confidence,
                "replicate_flip": verdict.replicate_flip,
                "combined_claims": int(feats.combined_claims),
                "source": source,
                "base_action": rec.action,
                "left": pack.left.facts.canonical_name,
                "right": pack.right.facts.canonical_name,
                "signal_class": item.get("signal_class", ""),
                "stratum": rec.stratum,
            }
        )
    return out


def score(gold_dir: Path, decisions: list[dict]) -> dict[str, dict]:
    """The D-IMPL-193/195 rule blocks over a re-decided stream (arithmetic NOT re-implemented)."""
    items, verdicts = load_gold(gold_dir)
    machine = {d["pair_key"]: d for d in decisions}
    missing = [it["pair_key"] for it in items.values() if it["pair_key"] not in machine]
    if missing:
        raise ValueError(f"{len(missing)} gold pairs lack a re-decided record")
    results, fm_rows = score_rules(items, verdicts, machine)
    results.pop("_overlap", None)
    results["_false_merges"] = {"rows": fm_rows}
    return results


# --------------------------------------------------------------------------- reporting
def _ledger(decisions: list[dict], verdicts: dict[str, str]) -> dict[str, dict[str, int]]:
    """Floor/guard attribution x owner verdict, under the new rules."""
    out: dict[str, dict[str, int]] = {}
    for d in decisions:
        if not d["override"]:
            continue
        row = out.setdefault(d["override"], {})
        key = verdicts.get(d["item_id"], "no-verdict")
        row[key] = row.get(key, 0) + 1
        row["total"] = row.get("total", 0) + 1
    return out


def _changed(
    baseline: dict[str, str], decisions: list[dict], verdicts: dict[str, str]
) -> list[dict]:
    rows = []
    for d in decisions:
        before = baseline.get(d["pair_key"], d["base_action"])
        if before == d["action"]:
            continue
        rows.append(
            {
                "pair_key": d["pair_key"],
                "left": d["left"],
                "right": d["right"],
                "signal_class": d["signal_class"],
                "owner_verdict": verdicts.get(d["item_id"], "no-verdict"),
                "before": before,
                "after": d["action"],
                "mechanism": d["override"]
                or (
                    "merge threshold / no confident verdict"
                    if d["action"] == "abstain"
                    else f"a floor stopped firing — confident {d['action']} released"
                ),
                "source": d["source"],
            }
        )
    return rows


def _rule_cell(results: dict[str, dict], key: str) -> str:
    r = results.get(key) or {}
    if key == "1a":
        return f"{r.get('claim_bearing_signal_fms')} signal FMs"
    if key == "1b":
        return f"{r.get('claim_bearing_nonsignal_fms')} FMs @ n={r.get('n_nonsignal_merges')}"
    if key == "1c_seed":
        return (
            f"{r.get('pooled_fms')}/{r.get('pooled_nonsignal_merges')} "
            f"(Wilson {r.get('wilson_upper_at_pool')})"
        )
    if key == "2":
        return f"{r.get('reject_precision')} @ n={r.get('confident_reject_overlaps')}"
    if key == "4":
        return f"{r.get('agreement')} @ n={r.get('n')}"
    if key == "5":
        return f"{len(r.get('failing_strata') or {})} failing strata"
    return json.dumps(r, sort_keys=True)


def _rule_table(before: dict, a: dict, b: dict) -> list[str]:
    lines = [
        "| rule | cert-1 (committed scorecard) | reading A (re-decided) | reading B (+re-harvest) |",
        "|---|---|---|---|",
    ]
    for key in RULE_KEYS:
        lines.append(
            f"| {key} | {_rule_cell(before, key)} | {_rule_cell(a, key)} | {_rule_cell(b, key)} |"
        )
    return lines


def build_report(payload: dict) -> str:
    a, b = payload["reading_a"], payload["reading_b"]
    out = [
        "# Cert attempt-2 offline demonstration (D-IMPL-197)",
        "",
        f"> {BANNER}",
        "",
        f"> {OVERSTATEMENT}",
        "",
        "## Configuration",
        "",
        f"- gold: `{payload['gold']}` — machine: `{payload['machine']}`",
        f"- merge threshold {payload['merge_threshold']}; declared floors "
        f"{', '.join(payload['floors'])}; production guards M8/M9 fire inside `decide()`",
        f"- baseline actions: `{payload['baseline']}`; journal demotions re-applied: "
        f"{payload['journal_demotions']}",
        "",
        "## Rules: before -> after",
        "",
        *_rule_table(payload["before"], a["results"], b["results"]),
        "",
        "Rule 2 moves only through abstains removing confident rejects from the denominator;",
        "its reject-precision shortfall is carried by D-IMPL-197 (b), not by this tool.",
        "",
        "## Changed verdicts (reading A)",
        "",
        "| left | right | class | owner | before -> after | mechanism | source |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in a["changed"]:
        out.append(
            f"| {row['left']} | {row['right']} | {row['signal_class']} | {row['owner_verdict']} "
            f"| {row['before']} -> {row['after']} | {row['mechanism']} | {row['source']} |"
        )
    out += [
        "",
        f"Total changed: {len(a['changed'])} (reading B: {len(b['changed'])}).",
        "",
        "### Reading B only (re-harvested identifiers — OVERSTATED, see the banner)",
        "",
        "| left | right | class | owner | before -> after | mechanism |",
        "|---|---|---|---|---|---|",
        *(
            f"| {row['left']} | {row['right']} | {row['signal_class']} | {row['owner_verdict']} "
            f"| {row['before']} -> {row['after']} | {row['mechanism']} |"
            for row in b["changed"]
            if row["pair_key"] not in {r["pair_key"] for r in a["changed"]}
        ),
        "",
        "## Floor / guard ledger under the new rules (reading A)",
        "",
        "| label | total | accept | reject | unsure | no-verdict |",
        "|---|---|---|---|---|---|",
    ]
    for label, counts in sorted(a["ledger"].items()):
        out.append(
            f"| {label} | {counts.get('total', 0)} | {counts.get('accept', 0)} | "
            f"{counts.get('reject', 0)} | {counts.get('unsure', 0)} | "
            f"{counts.get('no-verdict', 0)} |"
        )
    out += [
        "",
        "## Remaining claim-bearing false merges (reading A)",
        "",
    ]
    rows = [r for r in a["results"]["_false_merges"]["rows"] if r["claim_bearing"]]
    if not rows:
        out.append("_none_")
    for row in rows:
        out.append(f"- {row['left']} <-> {row['right']} ({row['signal_class']})")
    out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gold", type=Path, default=DEFAULT_GOLD)
    ap.add_argument("--machine", type=Path, default=DEFAULT_MACHINE)
    ap.add_argument("--before", type=Path, default=None, help="committed cert-1 scorecard.json")
    ap.add_argument("--merge-threshold", type=float, default=V.DEFAULT_MERGE_THRESHOLD)
    ap.add_argument("--floors", default=",".join(DEFAULT_FLOORS))
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args(argv)

    floors = tuple(f for f in args.floors.split(",") if f)
    _items, verdicts = load_gold(args.gold)
    before_path = args.before or (args.gold.parent / "scorecard.json")
    before = (
        json.loads(before_path.read_text(encoding="utf-8")).get("results", {})
        if before_path.exists()
        else {}
    )
    baseline_path = args.machine / "decisions.jsonl"
    baseline = (
        {r["pair_key"]: r["action"] for r in load_jsonl(baseline_path)}
        if baseline_path.exists()
        else {}
    )

    readings = {}
    for name, reharvest in (("reading_a", False), ("reading_b", True)):
        decisions = redecide(
            args.gold,
            args.machine,
            merge_threshold=args.merge_threshold,
            floors=floors,
            reharvest=reharvest,
        )
        try:
            results = score(args.gold, decisions)
        except RawActionInvariantError as exc:
            print(f"raw-action invariant violated on {exc.pair_key[:12]}")
            return 2
        readings[name] = {
            "results": results,
            "changed": _changed(baseline, decisions, verdicts),
            "ledger": _ledger(decisions, verdicts),
            "decisions": decisions,
        }

    payload = {
        "banner": BANNER,
        "overstatement": OVERSTATEMENT,
        "gold": str(args.gold),
        "machine": str(args.machine),
        "baseline": str(baseline_path) if baseline else "decisions-firstpass.jsonl (fallback)",
        "merge_threshold": args.merge_threshold,
        "floors": list(floors),
        "journal_demotions": len(journal_demotions(args.machine)),
        "before": before,
        **readings,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.md").write_text(build_report(payload), encoding="utf-8")
    (args.out / "report.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(
        "\n".join(
            _rule_table(before, readings["reading_a"]["results"], readings["reading_b"]["results"])
        )
    )
    print(f"\nwrote {args.out}/report.md + report.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
