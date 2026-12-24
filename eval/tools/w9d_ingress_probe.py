#!/usr/bin/env python3
"""W9-D A5 ingress probe — the > 125 s gateway request(s) behind 02b-reattest-extract.sh (session 120 lane FORK).

Why: CLAUDE.md "probe any new ingress with a > 125 s single request first" (a Cloudflare-fronted proxy caps at ~100 s and turns
the cap into 524-as-408). For E-final the extract aliases may point at a TRUSTED REMOTE host (owner serve statement 2026-10-03,
R-120-5), so 02b exercises the path km.common.llm actually uses, past 125 s, before the drain.

Fable r1 MINOR-3 (fold): the call used to be a raw urllib POST inside 02b — outside km.common.llm (cache bust, /acquire
admission, the 1900 s read timeout), outside the OI-390 driver audit and the thinking pin. It now lives HERE, under eval/tools
(walked by BOTH: the audit's roots are src / eval/tools / scripts, the thinking pin's src/km + eval/tools), and goes through
``LLMClient.generate_verbose`` with:

  * ``retry_backoff_s = ()`` — ONE TRANSPORT attempt per call (len + 1 == attempts): no 408/524/5xx retry, which would mask the
    very proxy cap this probe exists to see. generate_verbose's D-IMPL-13 empty-answer retry REMAINS (a 200 with empty content
    at finish_reason=length is re-asked once at min(2x, 30720)); ``ignore_eos`` leaves no empty answer to trigger it, and a
    unit test pins the count (two requests on an empty-length answer, one on a 524);
  * ``ignore_eos`` + ``max_tokens`` 30720 (the owner's symmetric extract output cap) via ``extra_body`` (OI-68 merge order: the
    extra keys only ADD), the OI-57 cache buster, and ``thinking_kwargs(False)`` stated explicitly (OI-407);
  * ``read_timeout_s`` = the gateway mirror + 100 (OI-620; it was a literal 1900, right only at a mirror of 1800).

Two modes (the verdicts are ``w9d_reattest.py ingress`` / ``ingress-loaded``, unit-tested there):

  single  one call on one alias (the first try). A fast single stream (>= ~246 tok/s on a fast GPU) returns 200 in < 125 s and
          reads INCONCLUSIVE by construction — hence:
  loaded  N concurrent calls (N = the summed extract cap READ from /status in A3, so no /acquire queue inflates a call's wall
          time) spread over the aliases; each call records the engine the dispatcher routed it to (``last_endpoint``, the
          x-km-endpoint header — free placement may put a km-extract-1 request on km-extract-2). PASS needs every call 200, the
          slowest > 125 s and every extract engine among the routed endpoints. Concurrency N is printed in the run log (OI-390).

Wall time is client-side and includes the /acquire wait; 02b runs job-idle before 04 (no queue), so it is the forward time.
This tool never calls an engine host:port (R-118-26) — the gateway only, through the client.

    python eval/tools/w9d_ingress_probe.py single --alias km-extract-1 --out FILE
    python eval/tools/w9d_ingress_probe.py loaded --aliases km-extract-1,km-extract-2 --n 32 --out FILE
Exit 0 (the record is written; the verdict is w9d_reattest.py's) · 2 refused (bad arguments).
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from km.common.deadline import client_ceiling_s
from km.common.llm import LLMClient, thinking_kwargs

#: the HISTORICAL symmetric extract output cap this probe ran at (removed by R-144-15: the extract budget is now the
#: window alone); kept so a re-run reproduces the recorded probe
MAX_TOKENS = 30720


def read_timeout_s() -> float:
    """OI-620: the gateway mirror + 100 (``[extraction].gateway_timeout_s``), read per call — was a literal 1900.0."""
    return client_ceiling_s()


PURPOSE = "w9d-ingress-probe"
MESSAGES = [
    {"role": "user", "content": "Count upward from 1, one number per line, and never stop."}
]


def make_client() -> LLMClient:
    client = LLMClient(purpose=PURPOSE)
    client.retry_backoff_s = ()  # ONE transport attempt: a retry would hide the 408/524 this probe looks for
    return client


def _status_of(exc: BaseException) -> int | None:
    cur: BaseException | None = exc
    while cur is not None:
        if isinstance(cur, httpx.HTTPStatusError):
            return cur.response.status_code
        cur = cur.__cause__ or cur.__context__
    return None


def one_call(client: LLMClient, alias: str) -> dict[str, Any]:
    """One generation to the cap on `alias`; never raises — the record carries the failure."""
    t0 = time.monotonic()
    rec: dict[str, Any] = {
        "alias": alias,
        "http_status": None,
        "finish_reason": None,
        "error": None,
    }
    try:
        text, finish, _stop = client.generate_verbose(
            MESSAGES,
            model=alias,
            max_tokens=MAX_TOKENS,
            temperature=0.0,
            extra_body={"ignore_eos": True, "cache": {"no-cache": True}, **thinking_kwargs(False)},
            read_timeout_s=read_timeout_s(),
            max_retry_tokens=MAX_TOKENS,
        )
        rec["http_status"] = 200
        rec["finish_reason"] = finish
        rec["chars"] = len(text)
        rec["usage"] = client.last_usage
    except Exception as exc:  # noqa: BLE001 — recorded; the verdict reads it
        rec["http_status"] = _status_of(exc)
        rec["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    rec["wall_s"] = round(time.monotonic() - t0, 1)
    rec["endpoint"] = client.last_endpoint
    return rec


def run_single(alias: str, factory: Callable[[], LLMClient] = make_client) -> dict[str, Any]:
    client = factory()
    try:
        rec = one_call(client, alias)
    finally:
        client.close()
    return {"mode": "single", **rec}


def run_loaded(
    aliases: list[str], n: int, factory: Callable[[], LLMClient] = make_client
) -> dict[str, Any]:
    """N concurrent calls, round-robin over `aliases`; one shared client (last_endpoint/last_usage are per thread)."""
    client = factory()
    inflight = 0
    peak = 0
    lock = threading.Lock()

    def task(i: int) -> dict[str, Any]:
        nonlocal inflight, peak
        with lock:
            inflight += 1
            peak = max(peak, inflight)
        try:
            return {"i": i, **one_call(client, aliases[i % len(aliases)])}
        finally:
            with lock:
                inflight -= 1

    print(
        f"A5 LOADED: {n} concurrent calls over {aliases} (in-flight concurrency target {n})",
        flush=True,
    )
    try:
        with ThreadPoolExecutor(max_workers=n) as pool:
            calls = list(pool.map(task, range(n)))
    finally:
        client.close()
    print(f"A5 LOADED: done, peak in-flight {peak}", flush=True)
    return {"mode": "loaded", "n": n, "peak_inflight": peak, "aliases": aliases, "calls": calls}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("single")
    s.add_argument("--alias", required=True)
    s.add_argument("--out", type=Path, required=True)
    lo = sub.add_parser("loaded")
    lo.add_argument("--aliases", required=True)
    lo.add_argument("--n", type=int, required=True)
    lo.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "single":
        rec = run_single(a.alias)
    else:
        aliases = [x for x in a.aliases.split(",") if x]
        if not aliases or a.n < len(aliases):
            print("REFUSED: --n must cover every alias at least once", file=sys.stderr)
            return 2
        rec = run_loaded(aliases, a.n)
    rec["max_tokens"] = MAX_TOKENS
    rec["read_timeout_s"] = read_timeout_s()
    a.out.write_text(
        json.dumps(rec, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    print(json.dumps({k: v for k, v in rec.items() if k != "calls"}, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
