"""OI-118 Stage-0 gateway bisect — is the embed slot corruption the LiteLLM cache?

Separates the two leading hypotheses for the wrong-slot embedding corruption
(docs/progress/session-19/oi118-bge-m3-embedding-investigation.md):

  H1  LiteLLM partial-cache-hit positional merge (BerriAI/litellm#20456/#22659)
  H2  vLLM pooling-path race (engine-side)

by running engineered PARTIAL-CACHE-HIT batches through three arms:

  direct    straight to the vLLM pod (bypasses LiteLLM entirely)
  nocache   via the gateway with extra body {"cache": {"no-cache": true}}
  prod      via the gateway exactly as production ran until session 19 (no directive)

Every iteration sends N_CACHED previously-seen texts (guaranteed cache hits on the
prod arm) plus N_FRESH never-seen texts (guaranteed misses) at RANDOMIZED positions —
the partial-hit shape litellm#22659 identifies as the trigger. Each returned vector is
compared against a per-text reference computed ONCE, single-input, DIRECT from the pod.

Verdicts per response: SLOT_WRONG (cosine vs reference < --slot-tol), DUP (two distinct
inputs with cosine >= 0.99999). On any prod-arm SLOT_WRONG the script immediately
re-requests that single text via gateway AND direct (the poisoned-cache persistence
check — gateway-wrong + direct-right closes the case).

READ-ONLY everywhere: no database, no repo state. Texts are nonce-salted so the run
never collides with real corpus cache entries and is self-contained.

Usage (run from the repo root, venv active, /etc/km/env sourced):

  python eval/tools/oi118_cache_bisect.py \
      --direct-base http://gpu-node-3:8002/v1 \
      --iterations 300 --concurrency 4

  # arm subset / quick smoke:
  python eval/tools/oi118_cache_bisect.py --arms prod --iterations 50
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx
import numpy as np

MODEL = "km-embed-text-ingestion"
BATCH = 62
N_FRESH = 7  # never-seen texts per iteration -> guaranteed partial hit on prod arm

RU_FILLER = "контроль целостности эмбеддингов посредством бисекции шлюза"
EN_FILLER = "gateway bisection integrity control for embedding slot corruption"


def _texts_pool(nonce: str, n: int) -> list[str]:
    # Distinct, realistic-length, bilingual-ish, nonce-salted (cache-cold at start).
    out = []
    for i in range(n):
        base = RU_FILLER if i % 2 else EN_FILLER
        out.append(f"oi118-bisect {nonce} item {i:05d}: {base}; payload {i * 7919 % 104729}")
    return out


@dataclass
class ArmStats:
    requests: int = 0
    slot_wrong: int = 0
    dup_pairs: int = 0
    wrong_events: list[dict] = field(default_factory=list)


def _cos(a: np.ndarray, b: np.ndarray) -> float:
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12))


class Arm:
    def __init__(self, name: str, base: str, key: str | None, no_cache: bool):
        self.name = name
        self.base = base.rstrip("/")
        self.key = key
        self.no_cache = no_cache
        self.stats = ArmStats()

    def embed(self, client: httpx.Client, texts: list[str]) -> list[np.ndarray]:
        body: dict = {"model": MODEL, "input": texts}
        if self.no_cache:
            body["cache"] = {"no-cache": True}
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        r = client.post(f"{self.base}/embeddings", json=body, headers=headers, timeout=120)
        r.raise_for_status()
        data = sorted(r.json()["data"], key=lambda d: d["index"])
        if len(data) != len(texts):
            raise RuntimeError(f"{self.name}: {len(data)} vectors for {len(texts)} inputs")
        return [np.asarray(d["embedding"], dtype=np.float64) for d in data]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway-base", default=os.environ.get("KM_LLM_BASE_URL"))
    ap.add_argument("--gateway-key", default=os.environ.get("KM_LLM_API_KEY"))
    ap.add_argument(
        "--direct-base", default=None, help="vLLM pod base, e.g. http://gpu-node-3:8002/v1"
    )
    ap.add_argument("--direct-key", default=None)
    ap.add_argument("--iterations", type=int, default=300)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--arms", default="direct,nocache,prod")
    ap.add_argument("--slot-tol", type=float, default=0.999)
    ap.add_argument("--seed", type=int, default=20260801)
    ap.add_argument("--out", default=None, help="JSON report path (default: stdout summary only)")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    nonce = uuid.uuid4().hex[:12]
    arm_names = [a.strip() for a in args.arms.split(",") if a.strip()]

    arms: dict[str, Arm] = {}
    # The direct base is always required: per-text references are computed single-input
    # straight from the pod, whichever arms run.
    if not args.direct_base:
        print("ERROR: --direct-base is required (references are computed direct from the pod).")
        return 2
    if "direct" in arm_names:
        arms["direct"] = Arm("direct", args.direct_base, args.direct_key, no_cache=False)
    if "nocache" in arm_names:
        arms["nocache"] = Arm("nocache", args.gateway_base, args.gateway_key, no_cache=True)
    if "prod" in arm_names:
        arms["prod"] = Arm("prod", args.gateway_base, args.gateway_key, no_cache=False)

    ref_arm = Arm("reference", args.direct_base, args.direct_key, no_cache=False)

    # Pool sized so fresh texts never run out: BATCH-N_FRESH seen + N_FRESH new per iter per arm.
    pool = _texts_pool(nonce, 4096 + args.iterations * N_FRESH * (len(arms) + 1))
    seen_cut = 512  # the initial "seen" universe; grows as fresh texts are consumed
    fresh_cursor = seen_cut

    refs: dict[str, np.ndarray] = {}
    state_lock = threading.Lock()

    def reference(client: httpx.Client, text: str) -> np.ndarray:
        with state_lock:
            cached = refs.get(text)
        if cached is not None:
            return cached
        vec = ref_arm.embed(client, [text])[0]
        with state_lock:
            refs[text] = vec
        return vec

    persistence_findings: list[dict] = []

    with httpx.Client() as client:
        # Pre-warm the prod-arm cache with the seen universe (through the gateway, prod path).
        if "prod" in arms:
            print(f"[warm] caching {seen_cut} texts through the gateway (prod path)...")
            for i in range(0, seen_cut, BATCH):
                arms["prod"].embed(client, pool[i : i + BATCH])

        def run_iteration(arm: Arm, it: int) -> None:
            nonlocal fresh_cursor
            # compose: BATCH-N_FRESH seen + N_FRESH fresh, shuffled positions.
            # rng + cursor are shared across worker threads — allocate under the lock.
            with state_lock:
                seen = rng.sample(pool[:seen_cut], BATCH - N_FRESH)
                fresh = pool[fresh_cursor : fresh_cursor + N_FRESH]
                fresh_cursor += N_FRESH
                batch = seen + fresh
                rng.shuffle(batch)
            vecs = arm.embed(client, batch)
            with state_lock:
                arm.stats.requests += 1
            # slot check vs single-input direct references
            for slot, (text, vec) in enumerate(zip(batch, vecs, strict=True)):
                c = _cos(vec, reference(client, text))
                if c < args.slot_tol:
                    ev = {"arm": arm.name, "iter": it, "slot": slot, "cos_vs_ref": c, "text": text}
                    with state_lock:
                        arm.stats.slot_wrong += 1
                        arm.stats.wrong_events.append(ev)
                    print(f"[HIT] {arm.name} iter={it} slot={slot} cos={c:.6f}")
                    if arm.name == "prod":
                        gw = arms["prod"].embed(client, [text])[0]
                        di = ref_arm.embed(client, [text])[0]
                        finding = {
                            "text": text,
                            "gateway_single_cos_vs_ref": _cos(gw, reference(client, text)),
                            "direct_single_cos_vs_ref": _cos(di, reference(client, text)),
                        }
                        persistence_findings.append(finding)
                        print(
                            f"[PERSIST] gateway={finding['gateway_single_cos_vs_ref']:.6f} "
                            f"direct={finding['direct_single_cos_vs_ref']:.6f}"
                        )
            # dup check across distinct inputs
            for i in range(len(vecs)):
                for j in range(i + 1, len(vecs)):
                    if batch[i] != batch[j] and _cos(vecs[i], vecs[j]) >= 0.99999:
                        with state_lock:
                            arm.stats.dup_pairs += 1
                        print(f"[DUP] {arm.name} iter={it} slots {i},{j}")

        for arm in arms.values():
            print(
                f"[arm:{arm.name}] {args.iterations} iterations x {BATCH} inputs "
                f"({N_FRESH} fresh/iter), concurrency {args.concurrency}"
            )
            t0 = time.time()
            with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
                list(ex.map(lambda it, _arm=arm: run_iteration(_arm, it), range(args.iterations)))
            dt = time.time() - t0
            s = arm.stats
            print(
                f"[arm:{arm.name}] done in {dt:.0f}s — requests={s.requests} "
                f"slot_wrong={s.slot_wrong} dup_pairs={s.dup_pairs}"
            )

    print("\n================ VERDICT ================")
    for name, arm in arms.items():
        s = arm.stats
        rate = s.slot_wrong / max(1, s.requests * BATCH)
        print(
            f"{name:8s} requests={s.requests:4d} slot_wrong={s.slot_wrong:3d} "
            f"dup_pairs={s.dup_pairs:3d} per-slot rate={rate:.5%}"
        )
    if persistence_findings:
        print(
            f"persistence checks: {len(persistence_findings)} "
            f"(gateway-wrong + direct-right == poisoned cache, H1 CONFIRMED)"
        )
    print(
        "interpretation: corruption in prod ONLY -> H1 (cache). corruption in direct -> "
        "engine-side (H2+), go to Stage 1. clean everywhere -> raise iterations / "
        "check the cache was actually enabled for this alias."
    )

    if args.out:
        report = {
            "nonce": nonce,
            "config": vars(args),
            "arms": {n: vars(a.stats) for n, a in arms.items()},
            "persistence_findings": persistence_findings,
        }
        with open(args.out, "w") as f:
            json.dump(report, f, indent=2, default=str)
        print(f"report written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
