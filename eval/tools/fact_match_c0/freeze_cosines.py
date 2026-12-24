#!/usr/bin/env python3
"""W1 C0 — embed every label pair the fit and the read need, ONCE, and freeze the cosines (OI-487 lane M, M3).

Why frozen: a re-embed of the same labels moves cosines by up to ~5e-4 (session 109 probe p03: the serve's
batch composition), which flipped one AI-X pool candidate across a tertile and changed a re-draw. The fit and
the held-out read therefore consume ONE sha-pinned cosine file and never embed (calib.FrozenEmbedder).

Label pairs: for every non-canary pair — base rows and every arm-corrupted row B of arms.jsonl — the
(attribute A, attribute B) and (entity A, entity B) pairs whose normalised strings differ (identical strings
read 1.0 inside fact_match and are never embedded).

Model plane: km-embed-text-ingestion through km.common.llm behind km.claims.fact_match.GatewayEmbedder's
engine-root door (foreign / empty / ambiguous root refuses), cache busted on every request, 62 labels per
request, FANNED OUT over --fanout threads (OI-390; embeds are dispatcher-exempt); the peak in-flight request
count is printed and recorded in the meta file.

Usage: python eval/tools/fact_match_c0/freeze_cosines.py --pack P --arms arms.jsonl --out cosines.jsonl
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fact_match_c0 import calib as c  # noqa: E402
from km.claims import fact_match as fm  # noqa: E402

ALIAS = "km-embed-text-ingestion"
BATCH = 62


def label_pairs(pairs: list[dict], arm_rows: list[dict]) -> list[tuple[str, str]]:
    by_id = {p["pair_id"]: p for p in pairs}
    need: set[tuple[str, str]] = set()

    def add(a: str, b: str) -> None:
        if a and b and fm._norm(a) != fm._norm(b):
            need.add((a, b))

    rows_b: list[tuple[dict, dict]] = [
        (p["row_a"], p["row_b"]) for p in pairs if not p.get("canary")
    ]
    for r in arm_rows:
        if r.get("row_b") is not None:
            rows_b.append((by_id[r["pair_id"]]["row_a"], r["row_b"]))
    for ra, rb in rows_b:
        add(ra["attribute"], rb["attribute"])
        add(ra["entity"], rb["entity"])
    return sorted(need)


class Fanout:
    def __init__(self, emb: fm.GatewayEmbedder, fanout: int) -> None:
        self.emb, self.fanout = emb, fanout
        self.inflight = self.peak = self.requests = 0
        self._lock = threading.Lock()

    def _one(self, batch: list[str]) -> None:
        with self._lock:
            self.inflight += 1
            self.peak = max(self.peak, self.inflight)
            self.requests += 1
        try:
            vecs = self.emb.llm.embed_texts(batch, model=self.emb.alias, extra_body=fm.NO_CACHE)
            if len(vecs) != len(batch):
                raise fm.EmbedderRefused(f"{len(vecs)} vectors for {len(batch)} texts")
            for t, v in zip(batch, vecs, strict=True):
                n = math.sqrt(sum(x * x for x in v))
                if n == 0:
                    raise fm.EmbedderRefused(f"zero vector for {t!r}")
                self.emb._vec[t] = [x / n for x in v]
        finally:
            with self._lock:
                self.inflight -= 1

    def prefetch(self, texts: set[str]) -> None:
        todo = sorted(t for t in texts if t and t not in self.emb._vec)
        batches = [todo[i : i + BATCH] for i in range(0, len(todo), BATCH)]
        with ThreadPoolExecutor(self.fanout) as ex:
            list(ex.map(self._one, batches))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument("--arms", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--fanout", type=int, default=8)
    a = ap.parse_args(argv)
    from km.common.config import load_config
    from km.common.llm import LLMClient

    pairs = c.read_jsonl(a.pack / "pairs.jsonl")
    need = label_pairs(pairs, c.read_jsonl(a.arms))
    emb = fm.GatewayEmbedder(
        LLMClient(load_config()), alias=ALIAS, pinned_root=fm.embedder_settings()["root"]
    )
    fan = Fanout(emb, max(1, a.fanout))
    t0 = time.time()
    fan.prefetch({x for ab in need for x in ab})
    print(
        f"embedded {len(emb._vec)} labels in {time.time() - t0:.1f}s requests={fan.requests} "
        f"peak_inflight={fan.peak} fanout={fan.fanout} root={emb.root}",
        flush=True,
    )
    rows = [{"root": emb.root, "alias": ALIAS}] + [
        {"a": x, "b": y, "cos": emb.cosine(x, y)} for x, y in need
    ]
    sha = c.write_jsonl(a.out, rows)
    meta = {
        "cosines_sha": sha,
        "label_pairs": len(need),
        "labels": len(emb._vec),
        "requests": fan.requests,
        "peak_inflight": fan.peak,
        "fanout": fan.fanout,
        "root": emb.root,
        "pairs_sha": c.sha256_file(a.pack / "pairs.jsonl"),
        "arms_sha": c.sha256_file(a.arms),
        "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    a.out.with_suffix(".meta.json").write_text(
        json.dumps(meta, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(meta, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
