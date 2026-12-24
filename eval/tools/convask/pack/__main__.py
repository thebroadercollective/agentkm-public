"""CLI of the conversational-Ask pack kit: ``python -m convask.pack <stage> …`` (run with ``eval/tools`` on sys.path).

Stages: ``draw`` (READ ONLY on a clone) -> ``author-shards`` -> [controller dispatches conv-author-opus per prompt file]
-> ``audit-shards`` (validates the author outputs, renders the valid ones for the Fable audit) -> [controller dispatches
the audit] -> ``assemble`` -> the frozen pack + manifest. ``sizing`` prints the size proposal. Every text-bearing
output goes under ``--local`` (a ``local-only/`` directory); stdout and ``--counts-out`` are counts only.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from convask.pack import draw as draw_mod
from convask.pack import sizing
from convask.pack.assemble import assemble, by_unit, manifest, read_jsonl, write_meta, write_pack
from convask.pack.draw import EVIDENCE_LANGUAGES, read_seeds
from convask.pack.shards import audit_shards, author_shards
from convask.pack.shards import manifest as shard_manifest
from convask.pack.validate import validate_authored


def _emit(obj: dict[str, Any], out: Path | None) -> None:
    text = json.dumps(obj, indent=2, sort_keys=True) + "\n"
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    sys.stdout.write(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="convask.pack")
    sub = ap.add_subparsers(dest="stage", required=True)
    sub.add_parser("draw", add_help=False)
    s = sub.add_parser("author-shards")
    s.add_argument("--seeds", type=Path, required=True)
    s.add_argument("--local", type=Path, required=True)
    s.add_argument("--counts-out", type=Path)
    s = sub.add_parser("audit-shards")
    s.add_argument("--seeds", type=Path, required=True)
    s.add_argument("--authored", type=Path, nargs="+", required=True)
    s.add_argument("--local", type=Path, required=True)
    s.add_argument("--counts-out", type=Path)
    s = sub.add_parser("assemble")
    s.add_argument("--seeds", type=Path, required=True)
    s.add_argument("--authored", type=Path, nargs="+", required=True)
    s.add_argument("--audits", type=Path, nargs="+", required=True)
    s.add_argument("--per-language", type=int, required=True)
    s.add_argument("--pack-out", type=Path, required=True)
    s.add_argument("--counts-out", type=Path)
    sub.add_parser("sizing")
    ns, rest = ap.parse_known_args(argv)
    if ns.stage == "draw":
        return draw_mod.main(rest)
    if rest:
        ap.error(f"unrecognised arguments: {rest}")
    if ns.stage == "sizing":
        return sizing.main([])
    seeds = read_seeds(ns.seeds)
    if ns.stage == "author-shards":
        files = author_shards(seeds, ns.local)
        _emit({"seeds": len(seeds), **shard_manifest(files)}, ns.counts_out)
        return 0
    if ns.stage == "audit-shards":
        recs, dup = by_unit(read_jsonl(ns.authored))
        status: Counter[str] = Counter()
        pairs = []
        for sd in seeds:
            r = recs.get(sd.seed_id)
            if r is None:
                status["no_record"] += 1
                continue
            v = validate_authored(sd, r)
            status[v.status] += 1
            if v.status == "authored":
                pairs.append((sd, r))
        files = audit_shards(pairs, ns.local)
        _emit({"duplicates": dup, "status": dict(status), **shard_manifest(files)}, ns.counts_out)
        return 0
    quota = dict.fromkeys(EVIDENCE_LANGUAGES, ns.per_language)
    a = assemble(seeds, read_jsonl(ns.authored), read_jsonl(ns.audits), quota)
    write_pack(ns.pack_out, a.items)
    write_meta(ns.pack_out, a)
    _emit(manifest(a, quota), ns.counts_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
