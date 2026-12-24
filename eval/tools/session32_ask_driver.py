"""Session-32 Block-3 S2 driver: POST /ask (SSE) over the wire, one query at a time.

Adapted from `eval/tools/ask_sse_driver.py` (Wave 3b) for the session-32 measurement
plan §4: literal queries from a JSONL file (not the hard-coded retrieval gold), output
retargeted to an arbitrary directory, cookie jar path on the CLI, and every SSE frame
type recorded — `meta` (trace_id), `progress`, `token`, `final`, `error`, plus the
`: ping` heartbeat comments.

NFR-4 wants two client-side frames: time-to-first-token and time-to-final. Both are
measured from request start (`t0`), monotonic, on the real wire. Queries run SEQUENTIALLY
and each is run ONCE — cache-immunity by construction (the /ask API takes `{query}` only;
there is no client no-cache knob on this path).

A 429 (admission control, `ask_max_concurrent`) is RECORDED, never retried: retrying
would hide the back-pressure the measurement is meant to observe. Any per-query failure
is captured into that query's record and the run continues.

Answer bodies are never printed: markdown stays inside the per-query JSON files, and the
summary JSONL carries timings/status/warnings only.

Usage:
  python eval/tools/session32_ask_driver.py \
      eval/reports/session-32/block3/queries.jsonl \
      --out-dir eval/reports/session-32/block3/asks \
      [--cookie-jar PATH] [--base URL] [--limit N] [--canary]

Input JSONL fields: qid, query, intent, language, notes (extra fields are passed through
to the record untouched — e.g. `canary`, `visual`, `twin_sha256`).
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

DEFAULT_BASE = "http://127.0.0.1:8080"
DEFAULT_COOKIE_JAR = (
    "/tmp/claude-1000/-home-ai-source-agentkm/"
    "01a9e3a5-1c84-461e-bbd1-e4c429f46630/scratchpad/km_cookie.txt"
)
# Fields copied from the query row into the record verbatim (everything else is metadata
# the driver does not interpret).
PASSTHROUGH = ("intent", "language", "notes", "canary", "visual", "twin_sha256", "tension")


def _session_cookie(cookie_jar: str) -> str:
    for line in Path(cookie_jar).read_text().splitlines():
        # curl marks HttpOnly cookies with a "#HttpOnly_" prefix — still valid.
        if "km_session" in line and (not line.startswith("#") or line.startswith("#HttpOnly_")):
            return line.split()[-1]
    raise SystemExit(f"no km_session cookie in {cookie_jar}")


def _load_queries(path: Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    qids = [r["qid"] for r in rows]
    if len(set(qids)) != len(qids):
        raise SystemExit(f"duplicate qid in {path}")
    texts = [r["query"] for r in rows]
    if len(set(texts)) != len(texts):
        # Unique-query-run-once IS the cache-immunity argument (plan §4) — a duplicate
        # silently invalidates the measurement, so fail loud rather than measure a cache.
        raise SystemExit(f"duplicate query text in {path} — breaks cache-immunity")
    return rows


def ask_one(client: httpx.Client, base: str, row: dict[str, Any]) -> dict[str, Any]:
    """Drive one /ask over the wire and return its full record (answer body included)."""
    rec: dict[str, Any] = {
        "qid": row["qid"],
        "query": row["query"],
        **{k: row[k] for k in PASSTHROUGH if k in row},
        "t0_wall": datetime.now(UTC).isoformat(),
        "http_status": None,
        "ok": False,
        "ttm_s": None,  # time to the `meta` frame (trace_id)
        "ttft_s": None,  # time to the first `token` frame
        "tt_final_s": None,  # time to the `final` frame
        "total_s": None,  # stream closed
        "event_types": [],
        "event_counts": {},
        "n_token_events": 0,
        "progress_frames": [],
        "events": [],  # every non-token frame, verbatim, with its offset
        "trace_id": None,
        "answer_id": None,
        "status": None,  # post-check outcome: confirmed|appended|replaced|flagged
        "composer_version": None,
        "query_language": None,
        "warnings": None,
        "tensions_rendered": None,
        "n_citations": None,
        "citations": None,
        "answer_markdown": None,
        "error": None,
    }
    counts: dict[str, int] = {}
    t0 = time.monotonic()
    try:
        with client.stream(
            "POST", f"{base}/ask", json={"query": row["query"]}, timeout=1200
        ) as resp:
            rec["http_status"] = resp.status_code
            if resp.status_code != 200:
                # 429 = admission control; recorded, NOT retried (plan §0/§4).
                body = b"".join(resp.iter_bytes()).decode("utf-8", "replace")[:2000]
                rec["error"] = {"type": "http_status", "detail": body}
                rec["total_s"] = round(time.monotonic() - t0, 3)
                rec["retry_after"] = resp.headers.get("Retry-After")
                return rec
            event: str | None = None
            for line in resp.iter_lines():
                if line.startswith(": "):  # heartbeat comment
                    counts["heartbeat"] = counts.get("heartbeat", 0) + 1
                    continue
                if line.startswith("event: "):
                    event = line[7:].strip()
                elif line.startswith("data: ") and event:
                    now = time.monotonic() - t0
                    payload = json.loads(line[6:])
                    counts[event] = counts.get(event, 0) + 1
                    if event == "token":
                        rec["n_token_events"] += 1
                        if rec["ttft_s"] is None:
                            rec["ttft_s"] = round(now, 3)
                    else:
                        rec["events"].append({"t": round(now, 3), "event": event, "data": payload})
                    if event == "meta" and rec["ttm_s"] is None:
                        rec["ttm_s"] = round(now, 3)
                        rec["trace_id"] = payload.get("trace_id")
                    elif event == "progress":
                        rec["progress_frames"].append(
                            {"t": round(now, 3), "stage": payload.get("stage")}
                        )
                    elif event == "final":
                        rec["tt_final_s"] = round(now, 3)
                        rec["ok"] = True
                        rec["answer_id"] = payload.get("answer_id")
                        rec["status"] = payload.get("status")
                        rec["composer_version"] = payload.get("composer_version")
                        rec["query_language"] = payload.get("query_language")
                        rec["warnings"] = payload.get("warnings")
                        rec["tensions_rendered"] = payload.get("tensions_rendered")
                        rec["citations"] = payload.get("citations")
                        rec["n_citations"] = len(payload.get("citations") or [])
                        rec["answer_markdown"] = payload.get("markdown")
                    elif event == "error":
                        rec["error"] = {"type": "sse_error", "detail": payload}
                    event = None
    except Exception as exc:  # noqa: BLE001 — one bad query must not abort the run
        rec["error"] = {"type": type(exc).__name__, "detail": str(exc)[:2000]}
    rec["total_s"] = round(time.monotonic() - t0, 3)
    rec["event_counts"] = counts
    rec["event_types"] = sorted(counts)
    return rec


def _summary_row(rec: dict[str, Any]) -> dict[str, Any]:
    """Record minus the answer body and the verbatim frames (never carries prose)."""
    drop = {"answer_markdown", "citations", "events"}
    return {k: v for k, v in rec.items() if k not in drop}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("queries", type=Path, help="queries JSONL (qid/query/intent/language/notes)")
    ap.add_argument("--out-dir", type=Path, required=True, help="output directory")
    ap.add_argument("--cookie-jar", default=DEFAULT_COOKIE_JAR, help="curl cookie jar (km_session)")
    ap.add_argument("--base", default=DEFAULT_BASE, help=f"km-api base (default {DEFAULT_BASE})")
    ap.add_argument("--limit", type=int, default=None, help="run only the first N queries")
    ap.add_argument("--canary", action="store_true", help="run only rows with canary=true")
    ap.add_argument("--summary", default="summary.jsonl", help="summary filename in --out-dir")
    args = ap.parse_args()

    rows = _load_queries(args.queries)
    if args.canary:
        rows = [r for r in rows if r.get("canary")]
    if args.limit is not None:
        rows = rows[: args.limit]
    if not rows:
        raise SystemExit("no queries selected")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = args.out_dir / args.summary
    client = httpx.Client(cookies={"km_session": _session_cookie(args.cookie_jar)})
    with client, summary_path.open("a", encoding="utf-8") as summary:
        for i, row in enumerate(rows, 1):
            rec = ask_one(client, args.base, row)
            out = args.out_dir / f"{row['qid']}.json"
            out.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
            summary.write(json.dumps(_summary_row(rec), ensure_ascii=False) + "\n")
            summary.flush()
            print(
                f"[{i}/{len(rows)}] {row['qid']} {row.get('intent', '?')}/"
                f"{row.get('language', '?')} http={rec['http_status']} "
                f"ttm={rec['ttm_s']} ttft={rec['ttft_s']} final={rec['tt_final_s']} "
                f"total={rec['total_s']} status={rec['status']} "
                f"cites={rec['n_citations']} progress={len(rec['progress_frames'])} "
                f"err={(rec['error'] or {}).get('type')}"
            )
    print(f"wrote {len(rows)} records to {args.out_dir} (summary: {summary_path})")


if __name__ == "__main__":
    main()
