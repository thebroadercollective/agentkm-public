"""The per-leg SERVE GUARD (PLAN rev 1.1 row 2f; lane rule 35, the session-115 ``serve_guard`` pattern).

``record`` reads the ENGINE-REPORTED weights root of each alias (metadata GETs only — the gateway's
``/model/info`` and the engine's ``/v1/models``, through ``km.claims.adjudication.campaign.read_serve_roots``)
and writes it; ``compare`` re-reads and exits 3 when any root moved or is unreadable — the leg is then VOID.

Usage: python -m tension_cert.serve_guard record  --file <leg>/serve-start.json [--alias km-adjudication]
       python -m tension_cert.serve_guard compare --file <leg>/serve-start.json --out <leg>/serve-end.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

EXIT_MOVED = 3


def read(aliases: Sequence[str], reader: Callable | None = None) -> dict[str, str]:
    if reader is None:
        from km.claims.adjudication.campaign import read_serve_roots as reader
    return dict(reader(list(aliases)))


def verdict(start: Mapping[str, str], end: Mapping[str, str]) -> tuple[bool, str]:
    from km.claims.adjudication.campaign import SERVE_ROOT_UNREADABLE

    bad = [a for a in start if end.get(a) != start[a] or end.get(a) in ("", SERVE_ROOT_UNREADABLE)]
    unreadable = [a for a in start if start[a] in ("", SERVE_ROOT_UNREADABLE)]
    if unreadable:
        return False, f"unreadable at leg start: {unreadable}"
    if bad:
        return (
            False,
            f"serve moved or unreadable at leg end: {[(a, start[a], end.get(a)) for a in bad]}",
        )
    return True, "unchanged"


def main(argv: list[str] | None = None, reader: Callable | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["record", "compare"])
    ap.add_argument("--file", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--alias", action="append", default=None)
    a = ap.parse_args(argv)
    if a.mode == "record":
        aliases = a.alias or ["km-adjudication"]
        roots = read(aliases, reader)
        a.file.parent.mkdir(parents=True, exist_ok=True)
        a.file.write_text(
            json.dumps({"utc": time.strftime("%FT%TZ", time.gmtime()), "roots": roots})
        )
        ok, why = verdict(roots, roots)
        print(json.dumps({"mode": "record", "roots": roots, "ok": ok, "why": why}))
        return 0 if ok else EXIT_MOVED
    start = json.loads(a.file.read_text())["roots"]
    end = read(list(start), reader)
    ok, why = verdict(start, end)
    rec = {"utc": time.strftime("%FT%TZ", time.gmtime()), "roots": end, "ok": ok, "why": why}
    if a.out:
        a.out.write_text(json.dumps(rec))
    print(json.dumps({"mode": "compare", **rec}))
    return 0 if ok else EXIT_MOVED


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
