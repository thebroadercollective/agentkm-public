#!/usr/bin/env python3
"""W1 C0 — the tier-3 JUDGE's blinded input and the merge of its verdicts (OI-487 lane M; R-108-24 option 1b).

build (after fit_bands.py; before the held-out read): the items the judge reads, WITHOUT reading any label —
  base items     every non-canary S pair (dev + held-out) whose tiers-1-2 verdict under the FITTED bands is
                 UNDECIDED (the pairs tier 3 exists for) or MATCH (1b: the judge verifies the attribute of every
                 S MATCH, which tiers 1-2 are blind to in S);
  corrupted      for every held-out S pair, each arm-corrupted row B (arms.jsonl) whose tiers-1-2 verdict is
                 UNDECIDED or MATCH — the corrupted pairs that WOULD reach the judge (false-accept evidence, B5).
  Every item gets a neutral item_id (sha256 of seed|pair|arm); rows A/B are order-randomised; the judge sees the
  task, language, chunk id (text in chunks.jsonl) and the two rows — never the verdict, stratum, arm, split or
  pair id. The item -> (pair, arm, tiers-1-2 verdict) map is written to KEY-DIR/judge-key.json (--key-out, refused
  when inside --out, so it never sits under the judge's run root); the judge must
  not open (dispatch_judge.txt).
merge (after the judge ran): validate every output line (enums, no orphan / missing / duplicate item), write
  judge-verdicts.jsonl (pair_id, arm, verdict, attribute_same_property, rationale) and judge-base.jsonl — the
  FileJudge form (pair_id, verdict, rationale) of the BASE items only — each with its sha256.

Usage:
  python eval/tools/fact_match_c0/judge_input.py build --pack P --bands bands.json (--cosines cosines.jsonl | \
      --no-cosines) [--all-heldout] --arms arms.jsonl --bars eval/packs/fact-match/bars.toml --out DIR --key-out KEYDIR
  (PREREG revision 2, C1: --no-cosines = no embedder, refused when policy S has a pinned band; --all-heldout refuses
  a pack with any non-held-out pair)
  python eval/tools/fact_match_c0/judge_input.py merge --key KEYDIR/judge-key.json --judge-output DIR2 --out DIR3
No model, no DB (the judge is an agent the controller dispatches — rule 16).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fact_match_c0 import calib as c  # noqa: E402
from fact_match_c0 import scoring as sc  # noqa: E402
from km.claims import fact_match as fm  # noqa: E402

SEED = "c0-judge-109"
SHARD = 60
JUDGE_ATTR = ("Y", "N", "?")


def _iid(pair_id: str, arm: str) -> str:
    return hashlib.sha256(f"{SEED}|{pair_id}|{arm}".encode()).hexdigest()[:16]


def _strip(r: dict) -> dict:
    return {k: r.get(k) for k in ("entity", "attribute", "value_raw", "quote")}


def build_items(
    pairs: list[dict],
    arm_rows: list[dict],
    bands: dict,
    chunks: dict[str, str],
    emb: object,
    bars: dict,
) -> tuple[list[dict], dict[str, dict]]:
    pols = sc.policies_with_bands(bands)
    if emb is None:  # the no-cosines mode (PREREG rev 2): refuse a pinned S band
        sc.refuse_no_cosines_with_a_band(pols, {"S"})
    by_id = {p["pair_id"]: p for p in pairs}
    items: list[tuple[str, dict, dict, dict]] = []  # (item_id, pair, row_b, key)
    for p in sorted(pairs, key=lambda x: x["pair_id"]):
        if p.get("canary"):
            continue
        _k, pop = c.scoring_unit(p, bars)
        if pop != "S":
            continue
        v = sc.verdict(p, pols[pop], chunks, emb)
        if v.verdict in ("UNDECIDED", "MATCH"):
            iid = _iid(p["pair_id"], "base")
            items.append(
                (iid, p, p["row_b"], {"pair_id": p["pair_id"], "arm": "base", "t12": v.verdict})
            )
    for r in sorted(arm_rows, key=lambda x: (x["pair_id"], x["arm"])):
        p = by_id[r["pair_id"]]
        if r.get("row_b") is None or p["split"] != "heldout":
            continue
        _k, pop = c.scoring_unit(p, bars)
        if pop != "S":
            continue
        v = sc.verdict(p, pols[pop], chunks, emb, row_b=r["row_b"])
        if v.verdict in ("UNDECIDED", "MATCH"):
            iid = _iid(p["pair_id"], r["arm"])
            items.append(
                (iid, p, r["row_b"], {"pair_id": p["pair_id"], "arm": r["arm"], "t12": v.verdict})
            )
    rng = random.Random(SEED)
    items.sort(key=lambda t: t[0])
    rng.shuffle(items)
    rows, key = [], {}
    for iid, p, rb, k in items:
        if iid in key:
            raise c.CalibError(f"item id collision {iid}")
        a, b = (p["row_a"], rb) if rng.random() < 0.5 else (rb, p["row_a"])
        rows.append(
            {
                "item_id": iid,
                "task": "fact_match",
                "language": p["language"],
                "chunk_id": p["chunk_id"],
                "row_A": _strip(a),
                "row_B": _strip(b),
            }
        )
        key[iid] = k
    return rows, key


def merge(
    key: dict[str, dict], out_dir_rows: list[tuple[str, int, dict]]
) -> tuple[list[dict], list[dict]]:
    seen: dict[str, dict] = {}
    for fname, n, row in out_dir_rows:
        iid = row.get("item_id")
        if iid not in key:
            raise c.CalibError(f"judge {fname}:{n}: orphan item_id {iid!r}")
        if iid in seen:
            raise c.CalibError(f"judge {fname}:{n}: duplicate item_id {iid}")
        if row.get("verdict") not in fm.JUDGE_VERDICTS:
            raise c.CalibError(
                f"judge {fname}:{n}: verdict {row.get('verdict')!r} not in {fm.JUDGE_VERDICTS}"
            )
        if row.get("attribute_same_property") not in JUDGE_ATTR:
            raise c.CalibError(
                f"judge {fname}:{n}: attribute_same_property {row.get('attribute_same_property')!r} "
                f"not in {JUDGE_ATTR}"
            )
        seen[iid] = row
    missing = sorted(set(key) - set(seen))
    if missing:
        raise c.CalibError(f"judge: {len(missing)} item(s) without a verdict, e.g. {missing[:3]}")
    verdicts, base = [], []
    for iid in sorted(key):
        k, r = key[iid], seen[iid]
        verdicts.append(
            {
                "pair_id": k["pair_id"],
                "arm": k["arm"],
                "t12": k["t12"],
                "verdict": r["verdict"],
                "attribute_same_property": r["attribute_same_property"],
                "rationale": str(r.get("rationale", ""))[:400],
            }
        )
        if k["arm"] == "base":
            base.append(
                {
                    "pair_id": k["pair_id"],
                    "verdict": r["verdict"],
                    "rationale": str(r.get("rationale", ""))[:400],
                }
            )
    return verdicts, base


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    for f in ("pack", "bands", "arms", "bars", "out", "key-out"):
        b.add_argument(f"--{f}", type=Path, required=True)
    b.add_argument("--cosines", type=Path, default=None)
    b.add_argument(
        "--no-cosines", action="store_true", help="PREREG rev 2: no embedder (S-only C1)"
    )
    b.add_argument(
        "--all-heldout", action="store_true", help="PREREG rev 2: refuse a non-held-out pair"
    )
    m = sub.add_parser("merge")
    for f in ("key", "judge-output", "out"):
        m.add_argument(f"--{f}", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "build":
            bars, bars_sha = c.load_bars(a.bars)
            pairs = c.read_jsonl(a.pack / "pairs.jsonl")
            chunks = {r["chunk_id"]: r["text"] for r in c.read_jsonl(a.pack / "chunks.jsonl")}
            bands_doc = json.loads(a.bands.read_text(encoding="utf-8"))
            emb = c.resolve_embedder(a.cosines, a.no_cosines)
            if a.all_heldout:
                c.require_all_heldout(pairs)
            rows, key = build_items(
                pairs, c.read_jsonl(a.arms), bands_doc["bands"], chunks, emb, bars
            )
            d = a.out / "judge-input"
            d.mkdir(parents=True, exist_ok=True)
            for old in d.glob("shard-*.jsonl"):
                old.unlink()
            shas = {}
            for i in range(0, len(rows), SHARD):
                name = f"shard-{i // SHARD + 1:02d}.jsonl"
                shas[name] = c.write_jsonl(d / name, rows[i : i + SHARD])
            # Fable r1 MINOR-7: the key never sits under the directory the judge is pointed at
            if (
                a.key_out.resolve() == a.out.resolve()
                or a.out.resolve() in a.key_out.resolve().parents
            ):
                raise c.CalibError("--key-out must not be inside --out (the judge's run root)")
            a.key_out.mkdir(parents=True, exist_ok=True)
            (a.key_out / "judge-key.json").write_text(
                json.dumps(key, indent=1, sort_keys=True) + "\n", encoding="utf-8"
            )
            counts: dict[str, int] = {}
            for k in key.values():
                counts[f"{k['arm']}|{k['t12']}"] = counts.get(f"{k['arm']}|{k['t12']}", 0) + 1
            manifest = {
                "items": len(rows),
                "by_arm_t12": counts,
                "shards": shas,
                "key_sha": c.sha256_file(a.key_out / "judge-key.json"),
                "inputs": {
                    "pairs": c.sha256_file(a.pack / "pairs.jsonl"),
                    "bands": c.sha256_file(a.bands),
                    "cosines": emb.sha256 if emb is not None else None,
                    "embedder": "none (--no-cosines)" if emb is None else "frozen cosines",
                    "arms": c.sha256_file(a.arms),
                    "bars": bars_sha,
                },
            }
        else:
            key = json.loads(a.key.read_text(encoding="utf-8"))
            verdicts, base = merge(key, c.read_jsonl_dir(a.judge_output))
            manifest = {
                "judge_verdicts_sha": c.write_jsonl(a.out / "judge-verdicts.jsonl", verdicts),
                "judge_base_sha": c.write_jsonl(a.out / "judge-base.jsonl", base),
                "items": len(verdicts),
                "base_items": len(base),
                "key_sha": c.sha256_file(a.key),
            }
    except c.CalibError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    (a.out / f"judge-{a.cmd}-manifest.json").write_text(
        json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
