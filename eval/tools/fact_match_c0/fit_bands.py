#!/usr/bin/env python3
"""W1 C0 — fit the tier-2 cosine bands on the DEV half only (OI-487 lane M, M3; bars.toml [fit]).

Per population P (calib.scoring_unit) and component comp in {attribute, entity} that P's policy requires and for
which a cosine exists (entity: the tier-1 entity state is differ/unknown; attribute: the labels differ):
  hi = the SMALLEST observed cosine t such that, among eligible dev pairs whose OTHER required components agree
       at tier 1 and whose cos >= t, the Wilson 95 % LB of the positive share >= [fit].hi_precision_lb;
  lo = the LARGEST observed cosine t such that, among the pairs with cos < t, the Wilson 95 % LB of the negative
       share >= [fit].lo_npv_lb;
  no band when either does not exist or hi < lo — a legitimate, reported outcome.
The positive/negative label is [fit].label: "collapse" (the task's binary collapse — the DRAFT's rule, P(SAME))
or "component" (the component's own Y/N field). EXCL labels are dropped and counted.

The held-out labels are NEVER read: a path whose name contains "heldout" refuses, and any label row whose pair
sits on the held-out side refuses. Deterministic (sorted inputs, no randomness).

Usage: python eval/tools/fact_match_c0/fit_bands.py --pack P --labels-dev labels-final-dev.jsonl \
           --cosines cosines.jsonl --bars eval/packs/fact-match/bars.toml --out bands.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fact_match_c0 import calib as c  # noqa: E402
from fact_match_c0 import scoring as sc  # noqa: E402
from km.claims import fact_match as fm  # noqa: E402

COMPONENTS = ("attribute", "entity")


def refuse_heldout_path(p: Path) -> None:
    if "heldout" in Path(p).name.lower():
        raise c.CalibError(
            f"fit_bands refuses to open {p}: the held-out labels are never read by the fit"
        )


def _other_agree(pair: dict, pol: fm.Policy, comp: str, chunks: dict[str, str]) -> bool:
    a, b = sc.side(pair["row_a"]), sc.side(pair["row_b"])
    req = pol.required
    if "anchor" in req and fm.anchor_state(a, b, sc.text_for(pair, pol, chunks)) != "overlap":
        return False
    if (
        "value" in req
        and fm.value_state(
            a.value_raw, b.value_raw, text=sc.text_for(pair, pol, chunks), rel_tol=pol.value_rel_tol
        )
        != "agree"
    ):
        return False
    if (
        comp != "entity"
        and "entity" in req
        and fm.entity_state(a, b) not in ("id_equal", "contain")
    ):
        return False
    if (
        comp != "attribute"
        and "attribute" in req
        and fm._norm(a.attribute) != fm._norm(b.attribute)
    ):
        return False
    return not fm.qualifier_veto(a.attribute, b.attribute)


def _cos(pair: dict, comp: str, emb: c.FrozenEmbedder) -> float | None:
    a, b = pair["row_a"], pair["row_b"]
    if comp == "entity":
        if fm.entity_state(sc.side(a), sc.side(b)) not in ("differ", "unknown"):
            return None
    x, y = a[comp], b[comp]
    if not x or not y:
        return None
    if fm._norm(x) == fm._norm(y):
        return None if comp == "entity" else 1.0
    return emb.cosine(x, y)


def fit_threshold_hi(items: list[tuple[float, str]], bar: float) -> float | None:
    """smallest t (an observed cosine) with Wilson LB(POS | cos >= t) >= bar"""
    for t in sorted({x for x, _ in items}):
        sel = [lab for x, lab in items if x >= t]
        if c.wilson_lb(sum(1 for lab in sel if lab == c.POS), len(sel)) >= bar:
            return t
    return None


def fit_threshold_lo(items: list[tuple[float, str]], bar: float) -> float | None:
    """largest t (an observed cosine) with Wilson LB(NEG | cos < t) >= bar"""
    for t in sorted({x for x, _ in items}, reverse=True):
        sel = [lab for x, lab in items if x < t]
        if sel and c.wilson_lb(sum(1 for lab in sel if lab == c.NEG), len(sel)) >= bar:
            return t
    return None


def fit(
    pairs: list[dict],
    labels_dev: dict[str, dict],
    chunks: dict[str, str],
    emb: c.FrozenEmbedder,
    bars: dict,
) -> dict:
    fcfg = bars["fit"]
    rule = fcfg.get("label", "collapse")
    if rule not in ("collapse", "component"):
        raise c.CalibError(f"[fit].label {rule!r} not in (collapse, component)")
    pols = sc.policies_with_bands(None)
    by_id = {p["pair_id"]: p for p in pairs}
    for pid in labels_dev:
        if pid not in by_id:
            raise c.CalibError(f"dev label for unknown pair {pid}")
        if by_id[pid]["split"] != "dev":
            raise c.CalibError(f"fit_bands refuses: pair {pid} is on the held-out side")
    hi_items: dict[tuple[str, str], list[tuple[float, str]]] = defaultdict(list)
    lo_items: dict[tuple[str, str], list[tuple[float, str]]] = defaultdict(list)
    excluded: dict[str, int] = defaultdict(int)
    for p in sorted(pairs, key=lambda x: x["pair_id"]):
        if p.get("canary") or p["split"] != "dev" or p["pair_id"] not in labels_dev:
            continue
        _key, pop = c.scoring_unit(p, bars)
        pol = pols[pop]
        for comp in COMPONENTS:
            if comp not in pol.required:
                continue
            cos = _cos(p, comp, emb)
            if cos is None:
                continue
            lab_row = labels_dev[p["pair_id"]]
            if rule == "collapse":
                lab = c.collapse(p["task"], lab_row, bars)
            else:
                lab = c.component_collapse(
                    lab_row,
                    "attribute_same_property" if comp == "attribute" else "entity_same_referent",
                )
            if lab == c.EXCL:
                excluded[f"{pop}|{comp}"] += 1
                continue
            lo_items[(pop, comp)].append((cos, lab))
            if _other_agree(p, pol, comp, chunks):
                hi_items[(pop, comp)].append((cos, lab))
    out: dict = {}
    for pop, comp in sorted(set(hi_items) | set(lo_items)):
        hi = fit_threshold_hi(hi_items[(pop, comp)], float(fcfg["hi_precision_lb"]))
        lo = fit_threshold_lo(lo_items[(pop, comp)], float(fcfg["lo_npv_lb"]))
        reason = None
        if hi is None:
            reason = "no hi threshold qualifies"
        elif lo is None:
            reason = "no lo threshold qualifies"
        elif hi < lo:
            reason = f"hi {hi:.6f} < lo {lo:.6f}"
        out.setdefault(pop, {})[comp] = {
            "hi": None if reason else hi,
            "lo": None if reason else lo,
            "hi_candidate": hi,
            "lo_candidate": lo,
            "no_band": reason,
            "n_hi_eligible": len(hi_items[(pop, comp)]),
            "n_lo_eligible": len(lo_items[(pop, comp)]),
            "excluded": excluded.get(f"{pop}|{comp}", 0),
        }
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument("--labels-dev", type=Path, required=True)
    ap.add_argument("--cosines", type=Path, required=True)
    ap.add_argument("--cosines-sha", default=None)
    ap.add_argument("--bars", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        refuse_heldout_path(a.labels_dev)
        bars, bars_sha = c.load_bars(a.bars)
        pairs = c.read_jsonl(a.pack / "pairs.jsonl")
        chunks = {r["chunk_id"]: r["text"] for r in c.read_jsonl(a.pack / "chunks.jsonl")}
        labels = {r["pair_id"]: r for r in c.read_jsonl(a.labels_dev)}
        emb = c.FrozenEmbedder(a.cosines, a.cosines_sha)
        bands = fit(pairs, labels, chunks, emb, bars)
    except c.CalibError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    doc = {
        "bands": bands,  # full precision: a rounded band edge would move the rule
        "bars_sha": bars_sha,
        "pairs_sha": c.sha256_file(a.pack / "pairs.jsonl"),
        "labels_dev_sha": c.sha256_file(a.labels_dev),
        "cosines_sha": emb.sha256,
        "embedder_root": emb.root,
        "fit": bars["fit"],
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(doc["bands"], indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
