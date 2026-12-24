#!/usr/bin/env python3
"""W1 C0 — the B4 / B5 corrupted pairs, built ONCE and frozen (OI-487 lane M, M3).

For every non-canary pair of the pack, row B (the extractor side) is corrupted by each gated per-pair arm of
bars.toml [b4_arm_separation].arms: FOREIGN value / entity / attribute (km.claims.fact_match_arms.foreign — the
field comes from a row of ANOTHER document and is guaranteed to differ) and num_x10 (first numeral x10; not
applicable without a digit). Each arm is seeded per (seed, pair_id, arm), so a pair's corruption never depends
on the order or on which other pairs exist. The arms are built for EVERY pair before any label exists; the read
selects the labelled-SAME held-out subset (read_calibration.py).

Foreign-ness is by DOCUMENT through a chunk -> document map: by default the pack's own chunk-docs.jsonl (written by
draw.py since the session-109 re-draw); --doc-map JSON, or --doc-map-from-sources (rebuilt from the draw's source packs
through draw.load_packs — HOST-BOUND). The map's sha256 and per-kind counts are recorded.
quote_shift (E-5): row B's quote moved to a sentence of the same passage overlapping neither row (not applicable to a
two-passage pair).

Usage: python eval/tools/fact_match_c0/arms_build.py --pack P [--doc-map F | --doc-map-from-sources] \
           --bars eval/packs/fact-match/bars.toml --out arms.jsonl
No model, no DB.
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
from km.claims import fact_match as fm  # noqa: E402
from km.claims import fact_match_arms as arms  # noqa: E402

SEED = "c0-arms-109"
FOREIGN = ("value", "entity", "attribute")


def side(r: dict) -> fm.Side:
    return fm.Side(r["entity"], r["attribute"], r["value_raw"], quote=r.get("quote") or None)


def row_of(s: fm.Side, like: dict) -> dict:
    # the quote too: quote_shift corrupts exactly that field (a copy of three fields made it a silent no-op)
    return {
        **like,
        "entity": s.entity,
        "attribute": s.attribute,
        "value_raw": s.value_raw,
        "quote": s.quote or "",
    }


DOC_MAP_KINDS: dict[str, int] = {}


def doc_map_from_sources() -> dict[str, str]:
    """chunk -> document key through the draw's sources: doc_id, else the title (a proxy), else the chunk id. The
    per-kind counts are recorded in arms.meta.json (Fable r1 NIT-1)."""
    from fact_match_c0 import draw as dr

    out: dict[str, str] = {}
    DOC_MAP_KINDS.clear()
    for pk in dr.load_packs():
        for cid, ch in pk.chunks.items():
            if cid in out:
                continue
            kind = "doc_id" if ch.get("doc_id") else "title" if ch.get("title") else "chunk_id"
            DOC_MAP_KINDS[kind] = DOC_MAP_KINDS.get(kind, 0) + 1
            out[cid] = str(ch.get("doc_id") or ch.get("title") or cid)
    return out


def doc_map_from_pack(pack: Path) -> dict[str, str]:
    """The pack's own chunk -> document map (chunk-docs.jsonl, written by draw.py since the session-109 re-draw)."""
    f = pack / "chunk-docs.jsonl"
    if not f.exists():
        raise c.CalibError(f"{f} missing: pass --doc-map or --doc-map-from-sources")
    DOC_MAP_KINDS.clear()
    out = {}
    for r in c.read_jsonl(f):
        out[r["chunk_id"]] = str(r["doc"])
        DOC_MAP_KINDS[r.get("kind", "?")] = DOC_MAP_KINDS.get(r.get("kind", "?"), 0) + 1
    return out


def build(
    pairs: list[dict],
    doc_of: dict[str, str],
    arm_names: list[str],
    seed: str = SEED,
    chunks: dict[str, str] | None = None,
) -> list[dict]:
    def doc(chunk_id: str | None) -> str:
        if not chunk_id or chunk_id not in doc_of:
            raise c.CalibError(f"chunk {chunk_id!r} has no document in the doc map")
        return doc_of[chunk_id]

    pool: list[tuple[str, fm.Side]] = []
    for p in pairs:
        pool.append((doc(p["chunk_id"]), side(p["row_a"])))
        pool.append((doc(p.get("chunk_id_b") or p["chunk_id"]), side(p["row_b"])))
    pool.sort(key=lambda t: (t[0], t[1].entity, t[1].attribute, t[1].value_raw))
    out: list[dict] = []
    for p in sorted(pairs, key=lambda x: x["pair_id"]):
        if p.get("canary"):
            continue
        sb = side(p["row_b"])
        home = doc(p.get("chunk_id_b") or p["chunk_id"])
        for arm in arm_names:
            rng = random.Random(f"{seed}|{p['pair_id']}|{arm}")
            row: dict = {"pair_id": p["pair_id"], "arm": arm}
            try:
                if arm in FOREIGN:
                    bad = arms.foreign(sb, arm, pool=pool, doc_id=home, rng=rng)
                elif arm == "num_x10":
                    bad = arms.num_x10(sb)
                elif arm == "quote_shift":
                    # the anchor's own corruption (E-5): same passage only — a two-passage pair has no shared anchor
                    two = bool(p.get("chunk_id_b")) and p["chunk_id_b"] != p["chunk_id"]
                    text = (chunks or {}).get(p["chunk_id"])
                    if text is None and not two:
                        raise c.CalibError(f"quote_shift: chunk {p['chunk_id']} has no text")
                    bad = (
                        None
                        if two
                        else arms.quote_shift(sb, text or "", avoid=[side(p["row_a"])], rng=rng)
                    )
                else:
                    raise c.CalibError(f"unknown arm {arm!r}")
            except fm.FactMatchError as e:
                out.append({**row, "status": f"refused: {e}", "row_b": None})
                continue
            if bad is None:
                out.append({**row, "status": "not_applicable", "row_b": None})
                continue
            out.append({**row, "status": "ok", "row_b": row_of(bad, p["row_b"])})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pack", type=Path, required=True)
    g = ap.add_mutually_exclusive_group(required=False)  # default: the pack's own chunk-docs.jsonl
    g.add_argument("--doc-map", type=Path)
    g.add_argument("--doc-map-from-sources", action="store_true")
    ap.add_argument("--bars", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        bars, bars_sha = c.load_bars(a.bars)
        pairs = c.read_jsonl(a.pack / "pairs.jsonl")
        if a.doc_map:
            doc_of, source = json.loads(a.doc_map.read_text(encoding="utf-8")), str(a.doc_map)
        elif a.doc_map_from_sources:
            doc_of, source = doc_map_from_sources(), "draw.load_packs (host-bound)"
        else:
            doc_of, source = doc_map_from_pack(a.pack), "pack chunk-docs.jsonl"
        chunks = {r["chunk_id"]: r["text"] for r in c.read_jsonl(a.pack / "chunks.jsonl")}
        rows = build(pairs, doc_of, list(bars["b4_arm_separation"]["arms"]), chunks=chunks)
    except c.CalibError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    sha = c.write_jsonl(a.out, rows)
    dm = hashlib.sha256(json.dumps(doc_of, sort_keys=True).encode()).hexdigest()
    meta = {
        "arms_sha": sha,
        "bars_sha": bars_sha,
        "pairs_sha": c.sha256_file(a.pack / "pairs.jsonl"),
        "doc_map_sha": dm,
        "doc_map_source": source,
        "doc_map_kinds": dict(DOC_MAP_KINDS),
        "rows": len(rows),
        "by_status": {},
    }
    for r in rows:
        k = f"{r['arm']}|{r['status'].split(':')[0]}"
        meta["by_status"][k] = meta["by_status"].get(k, 0) + 1
    a.out.with_suffix(".meta.json").write_text(
        json.dumps(meta, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(meta, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
