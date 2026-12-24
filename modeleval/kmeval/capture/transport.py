"""The recording transport — kmeval's stand-in for the LiteLLM gateway (plan Rev 2 §3.1; DESIGN §2.1, §3).

One :class:`CaptureTransport` per ITEM, handed to that item's ``LLMClient(transport=…)``. Context never rides
a contextvar (km fans out over its own thread pools, fanout.py:71); the binding (run, suite, item) is the
transport's own.

For ``POST …/chat/completions`` it:

1. records the body AS KM BUILT IT (production alias kept in ``alias``) — after km's one-place reasoning
   render (``km.common.reasoning.render``, OI-799; it absorbed the former ``_apply_km_generate_budget``), so
   the reasoning fields and the km-generate thinking budget are production's by construction (DESIGN §3, trap
   1);
2. rewrites ``model`` (alias -> the candidate's model name) and forwards to ``candidate_base_url +
   /chat/completions`` with ``Authorization: Bearer <candidate key>``, holding the per-run semaphore around
   the forward;
3. records the response, usage (incl. ``completion_tokens_details.reasoning_tokens``), ``finish_reason`` and
   the native finish / stop reason (``provider_specific_fields``, llm.py:2395-2414) into the ``calls`` table.

A STREAMED call (the conversation composer's draft, as every live answer is sent) is recorded as km built it
and stored as one whole completion (:func:`stream_payload`), so every reader of ``calls.response`` sees one
shape; km gets the frames unchanged. The forwarded body alone also asks for the usage frame
(``stream_options``): an engine counts a streamed answer's tokens only when asked. It changes no token of the
reply.

Every other request (km's own ``GET /model/info`` read, llm.py:1983) passes through unrecorded to its URL —
which is the per-subprocess identity listener, because ``KM_LLM_BASE_URL`` points there.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from typing import Any

import httpx

from kmeval import db
from kmeval.capture import classify as _classify

CHAT_SUFFIX = "/chat/completions"


def _usage_fields(payload: Any) -> tuple[int | None, int | None, int | None]:
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return None, None, None
    details = usage.get("completion_tokens_details")
    reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
    if reasoning is None:
        reasoning = usage.get("reasoning_tokens")

    def _int(v: Any) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    return _int(usage.get("prompt_tokens")), _int(usage.get("completion_tokens")), _int(reasoning)


def _finish_fields(payload: Any) -> tuple[str | None, str | None]:
    """``(finish_reason, native)``; ``native`` = compact JSON of the provider fields, if any."""
    try:
        choice = payload["choices"][0]
    except (KeyError, IndexError, TypeError):
        return None, None
    if not isinstance(choice, dict):
        return None, None
    psf = choice.get("provider_specific_fields")
    psf = psf if isinstance(psf, dict) else {}
    native = {
        "native_finish_reason": choice.get("native_finish_reason", psf.get("native_finish_reason")),
        "stop_reason": choice.get("stop_reason", psf.get("stop_reason")),
    }
    native = {k: v for k, v in native.items() if v is not None}
    fr = choice.get("finish_reason")
    return (fr if isinstance(fr, str) else None), (db.dumps(native) if native else None)


def stream_payload(text: str) -> dict[str, Any] | None:
    """The chat completion an SSE body adds up to: content and reasoning joined, the last finish reason,
    provider fields and usage. ``None`` when a data frame is not JSON (km refuses such a stream too)."""
    head: dict[str, Any] = {}
    parts: dict[str, list[str]] = {"content": [], "reasoning_content": []}
    choice: dict[str, Any] = {"index": 0}
    usage: Any = None
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:") :].strip()
        if data == "[DONE]":
            break
        try:
            frame = json.loads(data)
        except ValueError:
            return None
        if not isinstance(frame, dict):
            return None
        head = head or {k: frame[k] for k in ("id", "created", "model") if k in frame}
        usage = frame.get("usage") or usage
        if not (choices := frame.get("choices")):
            continue
        delta = choices[0].get("delta") or {}
        trace = delta.get("reasoning_content") or delta.get("reasoning")
        for key, piece in (("content", delta.get("content")), ("reasoning_content", trace)):
            if isinstance(piece, str):
                parts[key].append(piece)
        for k in ("finish_reason", "native_finish_reason", "stop_reason", "provider_specific_fields"):
            if choices[0].get(k) is not None:
                choice[k] = choices[0][k]
    message: dict[str, Any] = {"role": "assistant", "content": "".join(parts["content"])}
    if parts["reasoning_content"]:
        message["reasoning_content"] = "".join(parts["reasoning_content"])
    out = {**head, "object": "chat.completion", "choices": [{**choice, "message": message}]}
    return {**out, "usage": usage} if usage is not None else out


def stream_fault(text: str) -> str | None:
    """Why an answered stream (HTTP 200) is not a whole answer, or None. A serve reports a failure inside a
    stream as an ``error`` frame, and a cut one simply ends: neither may pass as an answer the model
    finished."""
    payload = stream_payload(text)
    if payload is None:
        return "the stream could not be read"
    for line in text.splitlines():
        data = line.strip().removeprefix("data:").strip()
        if '"error"' in data and line.strip().startswith("data:") and json.loads(data).get("error"):
            return "the serve reported an error inside the stream"
    if payload["choices"][0].get("finish_reason") is None:
        return "the stream ended without a finish reason"
    return None


#: candidate serves (URL, model) that refused ``stream_options``: not offered it again in this process
_NO_STREAM_OPTIONS: set[tuple[str, str]] = set()


def truncate_system(messages: Any) -> Any:
    """TEST-ONLY (T-CORRUPT, calibration C3): every system message cut to its first quarter of characters."""
    if not isinstance(messages, list):
        return messages
    out: list[Any] = []
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), str):
            c = m["content"]
            m = {**m, "content": c[: len(c) // 4]}
        out.append(m)
    return out


def drop_system(messages: Any) -> Any:
    """TEST-ONLY (T-CORRUPT, calibration C3): every system message removed (a template ignoring the role)."""
    if not isinstance(messages, list):
        return messages
    return [m for m in messages if not (isinstance(m, dict) and m.get("role") == "system")]


_CHUNK = re.compile(r"(<chunk\b[^>]*>)(.*?)(</chunk>)", re.DOTALL)


def rotate_chunks(messages: Any) -> Any:
    """TEST-ONLY (T-CORRUPT wrong-chunk, calibration C3, owner ruling R-139-12): in every user message with
    two or more ``<chunk ...>`` elements, each chunk's text is replaced by the NEXT chunk's text (ids, order,
    attributes and the schema untouched), so every chunk id carries another chunk's text."""
    if not isinstance(messages, list):
        return messages
    out: list[Any] = []
    for m in messages:
        c = m.get("content") if isinstance(m, dict) else None
        if isinstance(m, dict) and m.get("role") == "user" and isinstance(c, str):
            parts = _CHUNK.findall(c)
            if len(parts) >= 2:
                bodies = [p[1] for p in parts]
                rotated = iter(bodies[1:] + bodies[:1])

                def _swap(mm: re.Match[str], it: Any = rotated) -> str:
                    return mm.group(1) + next(it) + mm.group(3)

                c = _CHUNK.sub(_swap, c)
                m = {**m, "content": c}
        out.append(m)
    return out


class CaptureTransport(httpx.BaseTransport):
    """Records + forwards one item's chat calls. Thread-safe (km's fan-out threads share one client)."""

    def __init__(
        self,
        *,
        run_id: str,
        suite: str,
        item_id: str,
        conn: sqlite3.Connection,
        candidate_base_url: str,
        candidate_model: str,
        api_key: str,
        semaphore: threading.Semaphore,
        db_lock: threading.Lock | None = None,
        inner: httpx.BaseTransport | None = None,
        classify_table: dict[str, str] | None = None,
        corrupt: str | None = None,
    ) -> None:
        self.run_id = run_id
        self.suite = suite
        self.item_id = item_id
        self.conn = conn
        self.candidate_base_url = candidate_base_url.rstrip("/")
        self.candidate_model = candidate_model
        self._api_key = api_key
        self.semaphore = semaphore
        self.db_lock = db_lock or threading.Lock()
        self._inner = inner or httpx.HTTPTransport()
        self._classify_table = classify_table
        if corrupt not in (None, "truncate-system", "drop-system", "wrong-chunk"):
            raise ValueError(f"unknown test corruption {corrupt!r}")
        self.corrupt = corrupt
        self._seq_lock = threading.Lock()
        with self.db_lock:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), -1) FROM calls WHERE run_id=? AND suite=? AND item_id=?",
                (run_id, suite, item_id),
            ).fetchone()
        self._next_seq = int(row[0]) + 1
        self.recorded = 0

    def _seq(self) -> int:
        with self._seq_lock:
            s = self._next_seq
            self._next_seq += 1
            return s

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.method != "POST" or not request.url.path.endswith(CHAT_SUFFIX):
            return self._inner.handle_request(request)
        raw = request.read()
        body = json.loads(raw)
        alias = str(body.get("model") or "")
        step = _classify.classify(alias, body, self._classify_table, _classify.request_unit())
        seq = self._seq()
        started = time.time()
        with self.db_lock:
            cur = self.conn.execute(
                "INSERT INTO calls (run_id, suite, item_id, step, seq, alias, request, started_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (self.run_id, self.suite, self.item_id, step, seq, alias, db.dumps(body), started),
            )
            call_id = cur.lastrowid
        fwd_body = {**body, "model": self.candidate_model}
        serve = (self.candidate_base_url, self.candidate_model)
        ours = bool(body.get("stream")) and "stream_options" not in body and serve not in _NO_STREAM_OPTIONS
        if ours:
            fwd_body["stream_options"] = {"include_usage": True}
        if self.corrupt == "truncate-system":
            fwd_body["messages"] = truncate_system(body.get("messages"))
        elif self.corrupt == "drop-system":
            fwd_body["messages"] = drop_system(body.get("messages"))
        elif self.corrupt == "wrong-chunk":
            fwd_body["messages"] = rotate_chunks(body.get("messages"))
        headers = {
            "content-type": "application/json",
            "accept": request.headers.get("accept", "application/json"),
        }
        if (
            self._api_key
        ):  # a keyless endpoint (e.g. a bare vLLM) gets NO Authorization header, never "Bearer "
            headers["authorization"] = f"Bearer {self._api_key}"

        def send() -> tuple[httpx.Response, bytes]:
            fwd = httpx.Request(
                "POST",
                self.candidate_base_url + CHAT_SUFFIX,
                headers=headers,
                content=json.dumps(fwd_body, ensure_ascii=False).encode("utf-8"),
                extensions={k: v for k, v in request.extensions.items() if k == "timeout"},
            )
            r = self._inner.handle_request(fwd)
            return r, r.read()

        try:
            with self.semaphore:
                resp, content = send()
                if ours and resp.status_code in (400, 422) and b"stream_options" in content:
                    # kmeval's own field, not km's: a serve that does not know it is asked as production asks
                    _NO_STREAM_OPTIONS.add(serve)
                    del fwd_body["stream_options"]
                    resp, content = send()
        except httpx.HTTPError as exc:
            with self.db_lock:
                self.conn.execute(
                    "UPDATE calls SET error=?, ended_at=? WHERE id=?",
                    (f"{type(exc).__name__}: {exc}", time.time(), call_id),
                )
            self.recorded += 1
            raise
        text = content.decode("utf-8", errors="replace")
        streamed = body.get("stream") and resp.headers.get("content-type", "").startswith("text/event-stream")
        fault = stream_fault(text) if streamed and resp.status_code == 200 else None
        try:
            payload: Any = stream_payload(text) if streamed else json.loads(text)
            if payload is None:
                raise ValueError("unreadable stream")
            response_json = db.dumps(payload)
        except ValueError:
            payload = None
            response_json = json.dumps({"_raw": text}, ensure_ascii=False)
        pt, ct, rt = _usage_fields(payload)
        fr, native = _finish_fields(payload)
        with self.db_lock:
            self.conn.execute(
                "UPDATE calls SET response=?, status_code=?, error=?, prompt_tokens=?, completion_tokens=?,"
                " reasoning_tokens=?, finish_reason=?, native_finish=?, ended_at=? WHERE id=?",
                (
                    response_json,
                    resp.status_code,
                    fault or (None if resp.status_code < 400 else f"HTTP {resp.status_code}"),
                    pt,
                    ct,
                    rt,
                    fr,
                    native,
                    time.time(),
                    call_id,
                ),
            )
        self.recorded += 1
        if fault:  # as a dropped connection: km sends the call again, and the item fails if it stays so
            raise httpx.RemoteProtocolError(fault, request=request)
        headers = {"content-type": resp.headers.get("content-type", "application/json")}
        return httpx.Response(resp.status_code, headers=headers, content=content, request=request)

    def close(self) -> None:
        self._inner.close()
