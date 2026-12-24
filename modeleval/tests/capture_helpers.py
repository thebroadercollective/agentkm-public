"""L1-capture test helper: a deterministic fake OpenAI endpoint (extends the spike's fake_server.py).

Decodes the request by its shape — extractor envelope (``<chunk id=…>`` blocks), support-judge ``CLAIMS:``
list,
adjudication JSON-array items, the 1-token probe, composer prose — and answers schema-shaped content. It
records every
request it saw (``.requests``) so a test can assert recorded calls == requests seen. Not the realistic stub
(L1-stub
builds ``kmeval/testing/stub_llm.py``); this one only has to drive every production path once.
"""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_CHUNK = re.compile(r'<chunk id="([^"]+)" language="[^"]*" section="[^"]*">(.*?)</chunk>', re.S)
_CLAIM_LINE = re.compile(r"^\[(\d+)\] \{", re.M)


def _sentence(text: str) -> tuple[int, int]:
    for sep in ("。", ". "):
        i = text.find(sep)
        if i > 0:
            return 0, i + (1 if sep == "。" else 1)
    return 0, len(text)


def extractor_content(user: str) -> str:
    chunks: dict[str, Any] = {}
    for cid, text in _CHUNK.findall(user):
        s, e = _sentence(text)
        quote = text[s:e]
        m = re.search(r"\d+", quote)
        claims: list[dict[str, Any]] = []
        words = quote.split()
        entity = words[0] if words else quote[:4]
        if m:
            claims.append(
                {
                    "entity_surface": entity,
                    "attribute_surface": "rated flow",
                    "attribute_hint": "new",
                    "value_type": "quantity",
                    "value_raw": m.group(0),
                    "value_norm": {"mag": float(m.group(0)), "unit": "m3/h", "si": float(m.group(0)) / 3600},
                    "modality": "specification",
                    "polarity": "affirms",
                    "scope": {},
                    "source_confidence": "asserted",
                    "extraction_conf": 0.9,
                    "span": {"quote": quote, "char_start": s, "char_end": e},
                }
            )
        claims.append(
            {
                "entity_surface": entity,
                "attribute_surface": "description",
                "attribute_hint": "new",
                "value_type": "text",
                "value_raw": "kmeval paraphrase value",  # absent verbatim -> v2 NO_READING -> support judge
                "value_norm": None,
                "modality": "observation",
                "polarity": "affirms",
                "scope": {},
                "source_confidence": "asserted",
                "extraction_conf": 0.8,
                "span": {"quote": quote, "char_start": s, "char_end": e},
            }
        )
        chunks[cid] = {
            "entities": [{"surface": entity, "entity_class": "instance", "type_guess": "equipment"}],
            "relations": [],
            "claims": claims,
        }
    return json.dumps({"chunks": chunks}, ensure_ascii=False)


def unit_content(user: str) -> str:
    """:func:`extractor_content`'s facts in the unit-indexed shape production asks for: the claims go under
    the chunk's first numbered unit, without spans."""
    chunks: dict[str, Any] = {}
    for cid, numbered in _CHUNK.findall(user):
        units = re.split(r"\[\[u(\d+)\]\] ", numbered)
        plain = f'<chunk id="{cid}" language="" section="">{units[2] if len(units) > 2 else ""}</chunk>'
        got = json.loads(extractor_content(plain))["chunks"][cid]
        entity = got["entities"][0]
        claims = [
            {"subject": "e1", **{k: v for k, v in c.items() if k not in ("entity_surface", "span")}}
            for c in got["claims"]
        ]
        chunks[cid] = {
            "entities": [{"id": "e1", "kind": "generic", "type": None, **entity}],
            "relations": [],
            **{f"u{k}": {"verdict": "none", "claims": []} for k in units[1::2]},
        }
        if len(units) > 2:
            chunks[cid]["u" + units[1]] = {"verdict": "fact", "claims": claims}
    return json.dumps({"chunks": chunks}, ensure_ascii=False)


def respond(body: dict[str, Any], faults: frozenset[str] = frozenset()) -> tuple[str, dict[str, Any]]:
    """``(content, extra usage fields)`` for one chat body. ``faults``: ``extract_invalid_first`` answers
    an extractor attempt with schema-invalid JSON, so repair-once fires (FakeLLM drops the fault for the
    repair, which the unit-indexed mode sends as the original request again)."""
    msgs = body.get("messages") or []
    user = msgs[1]["content"] if len(msgs) > 1 else (msgs[0]["content"] if msgs else "")
    first_user = next((m["content"] for m in msgs if m.get("role") == "user"), "")
    schema_name = ((body.get("response_format") or {}).get("json_schema") or {}).get("name")
    if schema_name == "km_xp1_relstep":
        ids = [cid for cid, _ in _CHUNK.findall(first_user)]
        return json.dumps({"chunks": {cid: {"entities": [], "relations": []} for cid in ids}}), {}
    if "<chunk id=" in first_user:
        if "extract_invalid_first" in faults and len(msgs) == 2:
            return json.dumps({"chunks": [], "unexpected": 1}), {}
        return (unit_content if schema_name == "km_xp1_unit_extract" else extractor_content)(first_user), {}
    if "CLAIMS:" in first_user and "LINES:" in first_user:
        n = len(_CLAIM_LINE.findall(first_user.split("CLAIMS:", 1)[1]))
        ans = [{"claim": j, "verdict": "SUPPORTED", "missing": [], "line": 0} for j in range(n)]
        return json.dumps({"answers": ans}), {}
    if user.lstrip().startswith("["):
        items = json.loads(user)
        if "ONE LINE per input id" in msgs[0]["content"]:  # the link stage's short reply, a pair a line
            relation = "same " if "then the relation" in msgs[0]["content"] else ""
            return "\n".join(f"{it['id']} {relation}merge 0.95" for it in items), {}
        return (
            json.dumps(
                [{"id": it["id"], "verdict": "merge", "confidence": 0.95, "why": "fake"} for it in items]
            ),
            {},
        )
    if body.get("max_tokens") == 1:
        return "OK", {}
    return "Pump P-101 has a rated flow of 120 m3/h [1].", {"reasoning_tokens": 7}


class FakeLLM:
    def __init__(
        self,
        root: str = "Fake/Cand-1B",
        served: str = "cand",
        max_model_len: int = 65535,
        delay_s: float = 0.0,
        faults: frozenset[str] = frozenset(),
    ) -> None:
        self.delay_s = delay_s
        self.faults = faults
        self.root = root
        self.served = served
        self.max_model_len = max_model_len
        self.requests: list[dict[str, Any]] = []
        self.awaiting_repair: set[str] = set()
        self._lock = threading.Lock()
        self._srv: ThreadingHTTPServer | None = None
        self.base_url = ""

    def start(self) -> str:
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _send(self, obj: Any) -> None:
                b = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _stream(self, content: str, usage: dict[str, Any]) -> None:
                last = {"index": 0, "delta": {}, "finish_reason": "stop"}
                frames: list[dict[str, Any]] = [
                    {"choices": [{"index": 0, "delta": {"content": content[:9]}}]},
                    {"choices": [{"index": 0, "delta": {"content": content[9:]}}]},
                    {"choices": [last]},
                    {"choices": [], "usage": usage},
                ]
                out = "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
                self.send_response(200)
                self.send_header("content-type", "text/event-stream; charset=utf-8")
                self.send_header("content-length", str(len(out.encode())))
                self.end_headers()
                self.wfile.write(out.encode())

            def do_GET(self) -> None:  # noqa: N802
                self._send(
                    {
                        "object": "list",
                        "data": [
                            {"id": outer.served, "root": outer.root, "max_model_len": outer.max_model_len}
                        ],
                    }
                )

            def do_POST(self) -> None:  # noqa: N802
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n))
                with outer._lock:
                    outer.requests.append(
                        {"path": self.path, "auth": self.headers.get("authorization"), "body": body}
                    )
                if outer.delay_s:
                    time.sleep(outer.delay_s)
                key = json.dumps(body.get("messages"), sort_keys=True)
                with outer._lock:
                    again = key in outer.awaiting_repair
                    (outer.awaiting_repair.discard if again else outer.awaiting_repair.add)(key)
                content, extra = respond(body, frozenset() if again else outer.faults)
                usage: dict[str, Any] = {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16}
                if extra.get("reasoning_tokens"):
                    usage["completion_tokens_details"] = {"reasoning_tokens": extra["reasoning_tokens"]}
                if body.get("stream"):
                    self._stream(content, usage)
                    return
                self._send(
                    {
                        "id": "fake",
                        "object": "chat.completion",
                        "model": body.get("model"),
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": content},
                                "provider_specific_fields": {"stop_reason": None},
                            }
                        ],
                        "usage": usage,
                    }
                )

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self._srv.daemon_threads = True
        self.base_url = f"http://127.0.0.1:{self._srv.server_address[1]}/v1"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return self.base_url

    def stop(self) -> None:
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None
