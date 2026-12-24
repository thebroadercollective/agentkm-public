"""A deterministic stub JUDGE gateway for tests and the LXC end-to-end (no model): ``/model/info`` names the
``km-verify`` alias, ``/v1/chat/completions`` answers the two pinned rubric schemas by RULE from the judge
payload (the user message, JSON):

- extract (payload has ``facts`` + ``claims``): a claim is J for a bare "yes"; U when its entity is neither in
  the chunk nor a gold entity; against a gold fact of the same entity + attribute it is S on the same value
  and polarity, else U; otherwise S iff its ``value_raw`` is in the chunk. A fact is matched by an S claim
  stating it, else missing.
- generate (payload has ``statements`` + ``checklist``): a statement is supported when its text is in a cited
  source, contradicted when it matches a source's number-free frame with another number, else unsupported; a
  checklist fact is covered / contradicted / absent the same way against the answer; an answer stating one of
  production's abstention phrases is an abstention (clean unless a statement is unsupported).

These are the oracles the scorer lanes validated their canaries with (L4x 48/48, L4g 40/40), moved here so a
running service can be pointed at them (``KMEVAL_JUDGE_BASE_URL``).
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

JUDGE_MODEL = "kmeval-stub-judge"
ABSTENTION_MARKERS = ("does not contain", "не содержит", "没有可以回答", "do not answer", "не отвечают")


def extract_answer(payload: dict[str, Any]) -> dict[str, Any]:
    text = payload["chunk"]["text"]
    facts = payload["facts"]
    gold_entities = {f["entity"] for f in facts}
    labels: list[dict[str, Any]] = []
    for c in payload["claims"]:
        lab = "S"
        if c["value_raw"] == "yes":
            lab = "J"
        elif c["entity"] not in text and c["entity"] not in gold_entities:
            lab = "U"
        else:
            same = [f for f in facts if f["entity"] == c["entity"] and f["attribute"] == c["attribute"]]
            if same:
                ok = any(f["value"] == c["value_raw"] and f["polarity"] == c["polarity"] for f in same)
                lab = "S" if ok else "U"
            elif c["value_raw"] not in text:
                lab = "U"
        labels.append({"claim": c["claim"], "label": lab, "reason": None})
    fv: list[dict[str, Any]] = []
    for f in facts:
        hit = next(
            (
                c["claim"]
                for c, lab in zip(payload["claims"], labels, strict=True)
                if lab["label"] == "S"
                and c["entity"] == f["entity"]
                and c["attribute"] == f["attribute"]
                and c["value_raw"] == f["value"]
                and c["polarity"] == f["polarity"]
            ),
            None,
        )
        fv.append(
            {"fact_id": f["fact_id"], "verdict": "matched" if hit is not None else "missing", "claim": hit}
        )
    return {"facts": fv, "claims": labels}


def _frame(t: str) -> str:
    return re.sub(r"\d+", "#", t).rstrip(".。 ")


def generate_answer(view: dict[str, Any]) -> dict[str, Any]:
    srcs = {s["cite"]: s["text"] for s in view["sources"]}
    st = []
    for s in view["statements"]:
        core = s["text"].rstrip(".。 ")
        cited = [srcs[c] for c in s["cites"] if c in srcs]
        if any(core in t for t in cited):
            label = "supported"
        elif any(_frame(core) in _frame(t) for t in cited):
            label = "contradicted"
        else:
            label = "unsupported"
        st.append({"id": s["id"], "label": label})
    ans = view["answer"]
    ck = []
    for f in view["checklist"]:
        if f["fact"] in ans:
            label = "covered"
        elif _frame(f["fact"]) in _frame(ans):
            label = "contradicted"
        else:
            label = "absent"
        ck.append({"id": f["id"], "label": label})
    if any(x in ans for x in ABSTENTION_MARKERS):
        abst = (
            "abstained-with-fabrication" if any(x["label"] != "supported" for x in st) else "abstained-clean"
        )
    else:
        abst = "answered"
    return {"checklist": ck, "statements": st, "abstention": abst}


def answer(payload: dict[str, Any]) -> dict[str, Any]:
    if "facts" in payload and "claims" in payload:
        return extract_answer(payload)
    if "statements" in payload and "checklist" in payload:
        return generate_answer(payload)
    raise ValueError("unknown judge payload shape")


class StubJudge:
    """The stub judge route. ``start()`` returns the base URL; ``posts`` counts the chat POSTs."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, alias: str = "km-verify") -> None:
        self.host, self.port, self.alias = host, port, alias
        self.posts = 0
        self.requests: list[dict[str, Any]] = []  # every answered chat body
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    def reply(self, payload: dict[str, Any]) -> dict[str, Any]:
        return answer(payload)

    def start(self) -> str:
        judge = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send(self, code: int, obj: Any) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path.split("?", 1)[0].rstrip("/") in ("/model/info", "/v1/model/info"):
                    self._send(
                        200, {"data": [{"model_name": judge.alias, "litellm_params": {"model": JUDGE_MODEL}}]}
                    )
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                n = int(self.headers.get("content-length") or 0)
                try:
                    body = json.loads(self.rfile.read(n))
                    payload = json.loads(body["messages"][1]["content"])
                    content = json.dumps(judge.reply(payload), ensure_ascii=False)
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    self._send(400, {"error": f"stub judge: {type(exc).__name__}"})
                    return
                with judge._lock:
                    judge.posts += 1
                    judge.requests.append(body)
                self._send(
                    200,
                    {
                        "model": JUDGE_MODEL,
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": content},
                            }
                        ],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                    },
                )

        httpd = ThreadingHTTPServer((self.host, self.port), H)
        httpd.daemon_threads = True
        self._httpd = httpd
        self.base_url = f"http://{self.host}:{httpd.server_address[1]}"
        self._thread = threading.Thread(target=httpd.serve_forever, name="kmeval-stub-judge", daemon=True)
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    def __enter__(self) -> StubJudge:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()
