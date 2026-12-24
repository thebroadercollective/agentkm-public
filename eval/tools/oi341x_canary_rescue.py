"""OI-512 — the CANARY RESCUE lane: a pass-2 audit for the records the canaries replaced (session 112 PKL).

``oi341_shards.plant_canaries`` REPLACES each canary's source record inside its lane, and the fold
(``oi341_gold_fold.assemble`` with per-lane ``CanaryLane``s) excludes a source as
``canary_replaced`` unless a lane that did NOT replace it audited it. In the OI-341 shape every
pass-1 record sits in exactly ONE pass-2 shard, so every canary source is lost from the gold — and
the ``quote_transplant`` shape draws ONLY from grade-3 records. On a 26-query pilot with ~6
transplants per shard x 8 shards that is up to ~48 grade-3 labels removed and queries left
unanchored (the synthetic dry run lost a whole query this way). Session 86 met the same loss
(``eval/silver/retrieval-oi341/repool-s86/pass2-extra/s81-canary-replaced-pass1.jsonl``, 88 records
re-audited); this module makes that repair a standing step of the round.

The rescue shard = every canary SOURCE record (re-joined to the frozen pool for its query and
text) + a seeded FILLER sample of records that were NOT sources, all minted under a fresh
``shard_nonce()``. Canaries are planted on the FILLER ONLY (a filler's own main lane audited it, so
replacing it here costs nothing), so the lane is held to the same 0.70 catch floor while every
source record receives a real, non-replacing audit. Its registry is a separate file with its own
lane id; ``merge_canary_registries`` refuses a duplicate lane id or nonce.

Pure: no database, no model.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oi341_shards import (  # noqa: E402
    PASS2_FIELDS,
    mint_label_id,
    plant_canaries,
    pool_context,
    rejoin,
    shard_nonce,
)

__all__ = ["main", "rescue_shard", "source_ids"]


def source_ids(registries: Iterable[Mapping[str, Any]]) -> set[str]:
    """The UNSALTED pass-1 ids every canary replaced, over every lane of every registry."""
    return {
        str(c.get("source_label_id", c["label_id"]))
        for reg in registries
        for lane in reg.get("lanes", [])
        for c in lane.get("canaries", [])
    }


def rescue_shard(
    labels: list[dict[str, Any]],
    sources: set[str],
    *,
    lane: int,
    filler: int,
    canaries: int,
    seed: int,
    secret: str,
    chunk_text_by_id: dict[str, str] | None = None,
    doc_siblings: dict[str, list[str]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``(shard, registry lane)``. ``labels`` are pass-1 records already re-joined to the pool."""
    rescued = [r for r in labels if str(r["label_id"]) in sources]
    missing = sorted(sources - {str(r["label_id"]) for r in labels})
    if missing:
        raise ValueError(f"REFUSED: {len(missing)} canary source id(s) have no pass-1 record")
    others = [r for r in labels if str(r["label_id"]) not in sources and r.get("text")]
    rng = random.Random(f"{seed}|rescue|{lane}")
    rng.shuffle(others)
    fill = others[:filler]
    # Fable r1 MINOR 4: plant_canaries draws a canary's `reason` from the grade>=2 reasons of the list
    # it is HANDED — here the filler only. With none, every inflation canary would carry one fixed
    # fallback phrase: a sortable marker. Refuse instead; the residual (a small reason vocabulary,
    # each string also on a genuine filler record) is recorded in the registry.
    reasons = {str(r["reason"]) for r in fill if r.get("reason") and int(r.get("grade") or 0) >= 2}
    if not reasons:
        raise ValueError(
            "REFUSED: the rescue filler holds no grade>=2 record with a reason — canary reasons would "
            "fall back to one fixed phrase (a tell); raise --filler"
        )
    planted, registry = plant_canaries(
        fill,
        n=canaries,
        seed=seed + lane,
        chunk_text_by_id=chunk_text_by_id,
        doc_siblings=doc_siblings,
        secret=secret,
    )
    minted = [
        {**r, "label_id": mint_label_id(str(r["qid"]), str(r["chunk_id"]), salt=secret)}
        for r in rescued
    ]
    shard = [{k: r.get(k) for k in PASS2_FIELDS} for r in (*minted, *planted)]
    rng.shuffle(shard)
    registry.update(
        lane=lane,
        role="canary_rescue",
        rescued_sources=len(rescued),
        filler=len(fill),
        filler_reason_vocabulary=len(reasons),
        note_rescue=(
            "canaries are planted on FILLER records only (audited in their own main lanes); the "
            "rescued source records get a non-replacing audit here, so the fold keeps them"
        ),
    )
    return shard, registry


def _read_jsonl(paths: Iterable[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in paths:
        rows += [json.loads(x) for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--labels", type=Path, nargs="+", required=True, help="pass-1 output files")
    ap.add_argument("--pool", type=Path, required=True, help="the pool the labels were made on")
    ap.add_argument("--registry", type=Path, nargs="+", required=True, help="the round's registry")
    ap.add_argument("--lane", type=int, required=True)
    ap.add_argument("--filler", type=int, default=48)
    ap.add_argument("--canaries-per-shard", type=int, default=12)
    ap.add_argument("--min-canaries", type=int, default=6)
    ap.add_argument("--seed", type=int, default=112)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--registry-out", type=Path, required=True)
    args = ap.parse_args(argv)
    out_file = args.out_dir / f"pass2-lane{args.lane:02d}.jsonl"
    if out_file.exists() or args.registry_out.exists():
        print(f"REFUSED: {out_file} or {args.registry_out} exists", file=sys.stderr)
        return 2
    pool = _read_jsonl([args.pool])
    registries = [json.loads(p.read_text(encoding="utf-8")) for p in args.registry]
    labels = rejoin(_read_jsonl(args.labels), pool, fields=PASS2_FIELDS)
    texts, siblings = pool_context(pool)
    try:
        shard, registry = rescue_shard(
            labels,
            source_ids(registries),
            lane=args.lane,
            filler=args.filler,
            canaries=args.canaries_per_shard,
            seed=args.seed,
            secret=shard_nonce(),
            chunk_text_by_id=texts,
            doc_siblings=siblings,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if registry["realised"] < args.min_canaries:
        print(
            f"REFUSED: rescue lane {args.lane} realised {registry['realised']} canaries "
            f"(< --min-canaries {args.min_canaries}) — raise --filler",
            file=sys.stderr,
        )
        return 2
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out_file.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in shard), encoding="utf-8"
    )
    args.registry_out.parent.mkdir(parents=True, exist_ok=True)
    args.registry_out.write_text(
        json.dumps({"lanes": [registry]}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"{out_file}: {len(shard)} lines (rescued {registry['rescued_sources']}, filler "
        f"{registry['filler']}, canaries {registry['realised']}); registry -> {args.registry_out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
