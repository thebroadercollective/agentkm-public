#!/usr/bin/env python3
"""W1 C0 — merge the blind labels (labeller A, labeller B, adjudicator) into labels-final (OI-487 lane M, M3).

Two steps, each REFUSING on any orphan, missing or duplicate pair_id and on any value outside the rubric's enums
(the eval E4 lesson; dispatch_label.txt):

  pre-adjudicate  A + B -> the disagreement set (any component differs) -> adjudication-input shards: the same
                  neutral fields as a labelling line, row order freshly randomised, plus "labels" = the two
                  answers as an UNORDERED list (sorted canonically, no labeller names)
  final           A + B + adjudication -> labels-final, written as TWO files by the pair's pre-fixed split:
                  labels-final-dev.jsonl and labels-final-heldout.jsonl (fit_bands.py refuses to open the second).
                  An agreed pair takes the agreed label; a disagreed pair takes the adjudicator's; an adjudicated
                  pair that was not disagreed, or a disagreed pair with no adjudication, refuses.

Usage:
  python eval/tools/fact_match_c0/merge_labels.py pre-adjudicate --pack P --labels-a DIR --labels-b DIR --out DIR
  python eval/tools/fact_match_c0/merge_labels.py final --pack P --labels-a DIR --labels-b DIR \
      --adjudication DIR --out DIR
No model, no DB.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fact_match_c0 import calib as c  # noqa: E402

SHARD = 60
SEED = "c0-adjudication-109"


def load_pairs(pack: Path) -> dict[str, dict]:
    pairs = {p["pair_id"]: p for p in c.read_jsonl(pack / "pairs.jsonl")}
    if not pairs:
        raise c.CalibError(f"{pack}: empty pairs.jsonl")
    return pairs


def load_labels(d: Path, pairs: dict[str, dict], who: str) -> dict[str, dict]:
    """Every pair labelled exactly once, nothing else, every value in its enum."""
    out: dict[str, dict] = {}
    for fname, n, row in c.read_jsonl_dir(d):
        pid = row.get("pair_id")
        if pid not in pairs:
            raise c.CalibError(f"{who} {fname}:{n}: orphan pair_id {pid!r} (not in pairs.jsonl)")
        if pid in out:
            raise c.CalibError(f"{who} {fname}:{n}: duplicate pair_id {pid}")
        task = pairs[pid]["task"]
        c.validate_label(row, task)
        out[pid] = c.label_of(row, task)
    missing = sorted(set(pairs) - set(out))
    if missing:
        raise c.CalibError(f"{who}: {len(missing)} pair(s) unlabelled, e.g. {missing[:3]}")
    return out


def disagreements(a: dict[str, dict], b: dict[str, dict]) -> list[str]:
    return sorted(pid for pid in a if a[pid] != b[pid])


def adjudication_rows(
    pairs: dict[str, dict], a: dict[str, dict], b: dict[str, dict], seed: str = SEED
) -> list[dict]:
    rng = random.Random(seed)
    order = disagreements(a, b)
    rng.shuffle(order)
    rows = []
    for pid in order:
        p = pairs[pid]
        ra, rb = (p["row_a"], p["row_b"]) if rng.random() < 0.5 else (p["row_b"], p["row_a"])

        def strip(r: dict) -> dict:
            return {k: r.get(k) for k in ("entity", "attribute", "value_raw", "quote")}

        labels = sorted((a[pid], b[pid]), key=lambda x: json.dumps(x, sort_keys=True))
        row = {
            "pair_id": pid,
            "task": p["task"],
            "language": p["language"],
            "chunk_id": p["chunk_id"],
            "row_A": strip(ra),
            "row_B": strip(rb),
            "labels": labels,
        }
        if p.get("chunk_id_b"):
            row["chunk_id_B"] = p["chunk_id_b"]
        rows.append(row)
    return rows


def pre_adjudicate(pack: Path, la: Path, lb: Path, out: Path) -> dict:
    pairs = load_pairs(pack)
    a, b = load_labels(la, pairs, "labeller A"), load_labels(lb, pairs, "labeller B")
    rows = adjudication_rows(pairs, a, b)
    d = out / "adjudication-input"
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob("shard-*.jsonl"):
        old.unlink()
    shas = {}
    for i in range(0, len(rows), SHARD):
        name = f"shard-{i // SHARD + 1:02d}.jsonl"
        shas[name] = c.write_jsonl(d / name, rows[i : i + SHARD])
    manifest = {
        "step": "pre-adjudicate",
        "pairs": len(pairs),
        "disagreements": len(rows),
        "inputs": {
            "pairs.jsonl": c.sha256_file(pack / "pairs.jsonl"),
            **_dir_shas(la, "labels-A"),
            **_dir_shas(lb, "labels-B"),
        },
        "outputs": shas,
    }
    (out / "pre-adjudicate-manifest.json").write_text(
        json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def _dir_shas(d: Path, tag: str) -> dict[str, str]:
    return {f"{tag}/{f.name}": c.sha256_file(f) for f in sorted(Path(d).glob("*.jsonl"))}


def final_labels(
    pairs: dict[str, dict], a: dict[str, dict], b: dict[str, dict], adj_dir: Path | None
) -> dict[str, dict]:
    dis = set(disagreements(a, b))
    adj: dict[str, dict] = {}
    if adj_dir is not None:
        for fname, n, row in c.read_jsonl_dir(adj_dir):
            pid = row.get("pair_id")
            if pid not in pairs:
                raise c.CalibError(f"adjudication {fname}:{n}: orphan pair_id {pid!r}")
            if pid not in dis:
                raise c.CalibError(f"adjudication {fname}:{n}: pair {pid} was not disagreed")
            if pid in adj:
                raise c.CalibError(f"adjudication {fname}:{n}: duplicate pair_id {pid}")
            task = pairs[pid]["task"]
            c.validate_label(row, task)
            adj[pid] = c.label_of(row, task)
    missing = sorted(dis - set(adj))
    if missing:
        raise c.CalibError(
            f"{len(missing)} disagreed pair(s) have no adjudication, e.g. {missing[:3]}"
        )
    out = {}
    for pid in sorted(pairs):
        if pid in dis:
            out[pid] = {**adj[pid], "source": "adjudicated"}
        else:
            out[pid] = {**a[pid], "source": "agreed"}
    return out


def final(pack: Path, la: Path, lb: Path, adj_dir: Path | None, out: Path) -> dict:
    pairs = load_pairs(pack)
    a, b = load_labels(la, pairs, "labeller A"), load_labels(lb, pairs, "labeller B")
    fin = final_labels(pairs, a, b, adj_dir)
    by_split: dict[str, list[dict]] = {"dev": [], "heldout": []}
    for pid, lab in fin.items():
        by_split[pairs[pid]["split"]].append({"pair_id": pid, **lab})
    shas = {
        "labels-final-dev.jsonl": c.write_jsonl(out / "labels-final-dev.jsonl", by_split["dev"]),
        "labels-final-heldout.jsonl": c.write_jsonl(
            out / "labels-final-heldout.jsonl", by_split["heldout"]
        ),
    }
    manifest = {
        "step": "final",
        "pairs": len(pairs),
        "agreed": sum(1 for v in fin.values() if v["source"] == "agreed"),
        "adjudicated": sum(1 for v in fin.values() if v["source"] == "adjudicated"),
        "by_split": {k: len(v) for k, v in by_split.items()},
        "inputs": {
            "pairs.jsonl": c.sha256_file(pack / "pairs.jsonl"),
            **_dir_shas(la, "labels-A"),
            **_dir_shas(lb, "labels-B"),
            **(_dir_shas(adj_dir, "adjudication") if adj_dir else {}),
        },
        "outputs": shas,
    }
    (out / "final-manifest.json").write_text(
        json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("pre-adjudicate", "final"):
        s = sub.add_parser(name)
        s.add_argument("--pack", type=Path, required=True)
        s.add_argument("--labels-a", type=Path, required=True)
        s.add_argument("--labels-b", type=Path, required=True)
        s.add_argument("--out", type=Path, required=True)
        if name == "final":
            s.add_argument("--adjudication", type=Path, default=None)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "pre-adjudicate":
            m = pre_adjudicate(a.pack, a.labels_a, a.labels_b, a.out)
        else:
            m = final(a.pack, a.labels_a, a.labels_b, a.adjudication, a.out)
    except c.CalibError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    print(json.dumps({k: v for k, v in m.items() if k != "inputs"}, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
