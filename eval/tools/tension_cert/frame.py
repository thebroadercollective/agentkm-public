"""The population FRAME: a READ-ONLY census of the open tensions on a CLONE (PLAN rev 1.1 rows 2a/2b).

For every open, undismissed tension it builds the pack snapshot (``km.claims.tension_adjudication.packs``,
the code the scorer uses — cells come from the code's ``pair_script``) and a CANON WINDOW around each
pole's quote (``/srv/km/derived/canon/<documents.sha256>.txt``, ``claims.char_start/char_end``), with a
per-pole check that the canon slice equals the stored quote (reported as counts).

Refuses a database named ``km`` (the legs run on the clone, lane rule 2) and asserts the name the caller
expects. Reads only: ``BEGIN READ ONLY`` + ``SET LOCAL statement_timeout``. Text lands under
``<out>/local-only/`` with sha256; the committed manifest is counts per cell.

Usage: python -m tension_cert.frame --out <run-root> --expect-db km_t380 [--pad 400] [--limit N]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

from sqlalchemy import text

_SPAN_SQL = text(
    "SELECT c.char_start, c.char_end, d.sha256 FROM km.claims c JOIN km.documents d"
    " ON d.doc_id = c.doc_id WHERE c.claim_id = :c"
)


class FrameRefused(RuntimeError):
    pass


def assert_database(conn, expect: str) -> str:
    db = conn.execute(text("SELECT current_database()")).scalar_one()
    if db == "km":
        raise FrameRefused("refusing to read the frame from `km`: the OI-380 legs run on the clone")
    if db != expect:
        raise FrameRefused(f"connected to {db!r}, expected {expect!r}")
    return db


def window(canon: str, start: int, end: int, pad: int) -> str:
    return canon[max(0, start - pad) : end + pad]


def build(
    conn, ids: list[str], *, canon_dir: Path, pad: int
) -> tuple[list[dict], dict[str, str], Counter]:
    from km.claims.tension_adjudication import packs as P
    from km.common.spanmap import read_canon_file

    @lru_cache(maxsize=64)
    def canon_text(sha: str) -> str | None:
        p = canon_dir / f"{sha}.txt"
        return read_canon_file(p) if p.is_file() else None  # verbatim bytes (OI-641)

    snaps, windows, stats = [], {}, Counter()
    for tid in ids:
        try:
            pack = P.build_pack(conn, tid)
        except P.PackError:
            stats["unscorable"] += 1
            continue
        snaps.append(P.snapshot(pack))
        for pole in pack.poles:
            r = conn.execute(_SPAN_SQL, {"c": pole.claim_id}).mappings().one_or_none()
            canon = canon_text(r["sha256"]) if r and r["sha256"] else None
            if r is None or canon is None or r["char_start"] is None:
                stats["window_missing"] += 1
                continue
            s, e = int(r["char_start"]), int(r["char_end"])
            windows[pole.claim_id] = window(canon, s, e, pad)
            stats[
                "quote_verbatim" if canon[s:e][: len(pole.quote)] == pole.quote else "quote_differs"
            ] += 1
    return snaps, windows, stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--expect-db", required=True)
    ap.add_argument("--pad", type=int, default=400)
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args(argv)
    from km.common.config import load_config
    from km.common.db import make_engine

    eng = make_engine()
    with eng.connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        db = assert_database(conn, a.expect_db)
        sql = "SELECT tension_id::text FROM km.tensions WHERE status = 'open' AND NOT dismissed_spurious ORDER BY 1"
        ids = [
            r[0] for r in conn.execute(text(sql + (f" LIMIT {int(a.limit)}" if a.limit else "")))
        ]
        snaps, windows, stats = build(conn, ids, canon_dir=load_config().canon_dir, pad=a.pad)
        conn.execute(text("ROLLBACK"))
    lo = a.out / "local-only"
    lo.mkdir(parents=True, exist_ok=True)
    fp, wp = lo / "frame-packs.jsonl", lo / "frame-windows.json"
    fp.write_text(
        "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in snaps), encoding="utf-8"
    )
    wp.write_text(json.dumps(windows, ensure_ascii=False), encoding="utf-8")
    cells = Counter(
        f"{s['ttype']}/{s['pair_script']}|{'same' if s['same_document'] else 'cross'}"
        for s in snaps
    )
    manifest = {
        "database": db,
        "open_ids": len(ids),
        "packs": len(snaps),
        "stats": dict(stats),
        "cells": dict(sorted(cells.items())),
        "frame_packs_sha256": hashlib.sha256(fp.read_bytes()).hexdigest(),
        "frame_windows_sha256": hashlib.sha256(wp.read_bytes()).hexdigest(),
        "pad": a.pad,
    }
    (a.out / "frame-manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True))
    print(json.dumps(manifest, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
