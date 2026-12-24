"""Wave 3b evidence driver: POST /ask (SSE) with timings; optional /probe.

Usage:
  python eval/tools/ask_sse_driver.py ask <query_id> [<query_id> ...]
  python eval/tools/ask_sse_driver.py probe <trace_id> <doc_id>

Env: KM_API_BASE (default http://127.0.0.1:8801), KM_API_COOKIES (cookie file
written by curl -c; km_session extracted). Gold set read from
eval/gold/retrieval/queries.jsonl. Output JSON per query to
eval/reports/wave-3b/ask-traces/<query_id>.json (evidence only; no src/ deps).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
GOLD = ROOT / "eval/gold/retrieval/queries.jsonl"
OUT = ROOT / "eval/reports/wave-3b/ask-traces"
BASE = os.environ.get("KM_API_BASE", "http://127.0.0.1:8801")


def _session_cookie() -> str:
    cookie_file = os.environ["KM_API_COOKIES"]
    for line in Path(cookie_file).read_text().splitlines():
        # curl marks HttpOnly cookies with a "#HttpOnly_" prefix — still valid.
        if "km_session" in line and (not line.startswith("#") or line.startswith("#HttpOnly_")):
            return line.split()[-1]
    raise SystemExit(f"no km_session cookie in {cookie_file}")


def _gold_by_id() -> dict[str, dict]:
    return {r["id"]: r for r in map(json.loads, GOLD.read_text().splitlines()) if r}


def ask_one(client: httpx.Client, qid: str, record: dict) -> dict:
    events: list[dict] = []
    t0 = time.monotonic()
    t_first_token = None
    t_final = None
    n_tokens = 0
    with client.stream("POST", f"{BASE}/ask", json={"query": record["query"]}, timeout=600) as resp:
        resp.raise_for_status()
        event = None
        for line in resp.iter_lines():
            if line.startswith("event: "):
                event = line[7:].strip()
            elif line.startswith("data: ") and event:
                now = time.monotonic() - t0
                payload = json.loads(line[6:])
                if event == "token":
                    n_tokens += 1
                    if t_first_token is None:
                        t_first_token = now
                    # keep only first/last token events verbatim to bound size
                    if n_tokens <= 3:
                        events.append({"t": round(now, 3), "event": event, "data": payload})
                else:
                    if event == "final":
                        t_final = now
                        if t_first_token is None:
                            t_first_token = now
                    events.append({"t": round(now, 3), "event": event, "data": payload})
                event = None
    total = time.monotonic() - t0
    return {
        "query_id": qid,
        "query": record["query"],
        "language": record["language"],
        "pair": record["pair"],
        "judged_docs": [j["doc"] for j in record["judgments"]],
        "ttft_s": round(t_first_token, 3) if t_first_token is not None else None,
        "final_event_s": round(t_final, 3) if t_final is not None else None,
        "total_s": round(total, 3),
        "n_token_events": n_tokens,
        "events": events,
    }


def main() -> None:
    mode, *args = sys.argv[1:]
    cookie = _session_cookie()
    client = httpx.Client(cookies={"km_session": cookie})
    if mode == "ask":
        OUT.mkdir(parents=True, exist_ok=True)
        gold = _gold_by_id()
        for qid in args:
            res = ask_one(client, qid, gold[qid])
            (OUT / f"{qid}.json").write_text(json.dumps(res, ensure_ascii=False, indent=2))
            print(
                f"{qid}: ttft={res['ttft_s']}s total={res['total_s']}s "
                f"tokens={res['n_token_events']} "
                f"status={next((e['data'].get('status') for e in res['events'] if e['event'] == 'final'), 'NO-FINAL')}"
            )
    elif mode == "probe":
        trace_id, doc_id = args
        r = client.post(f"{BASE}/probe", json={"trace_id": trace_id, "doc_id": doc_id}, timeout=300)
        print(r.status_code)
        print(json.dumps(r.json(), ensure_ascii=False, indent=2))
    elif mode == "view":
        (chunk_id,) = args
        r = client.get(f"{BASE}/chunks/{chunk_id}/view", timeout=60)
        print(r.status_code)
        print(json.dumps(r.json(), ensure_ascii=False, indent=2))
    else:
        raise SystemExit(f"unknown mode {mode}")


if __name__ == "__main__":
    main()
