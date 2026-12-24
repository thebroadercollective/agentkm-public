"""The zero-cost stand-ins of a rehearsal (``--adapter stub``): a gateway client that answers every extract call with
one schema-valid claim quoting the chunk's first characters, and an identity reader. No network, no model.

The stub goes through the REAL ``extract_chunks`` (render, validate, ground), so a rehearsal exercises every leg's
call path end to end; it says nothing about any model.
"""

from __future__ import annotations

import html
import json
import re
import threading
from collections.abc import Callable
from typing import Any

__all__ = ["StubLLM", "stub_identity"]

_CHUNK_RE = re.compile(
    r'<chunk id="([^"]*)" language="([^"]*)" section="([^"]*)">(.*?)</chunk>', re.DOTALL
)
_UNNEUTRALIZE_RE = re.compile(r"<(/?)\\(chunk)", re.IGNORECASE)


class StubLLM:
    """One schema-valid claim per chunk: its first word (or first ``quote_chars`` characters), an exact span."""

    def __init__(self, quote_chars: int = 8) -> None:
        self._n = quote_chars
        self._local = threading.local()
        self.calls = 0
        self._lock = threading.Lock()

    @property
    def last_endpoint(self) -> str | None:
        return getattr(self._local, "endpoint", None)

    @last_endpoint.setter
    def last_endpoint(self, value: str | None) -> None:
        self._local.endpoint = value

    @property
    def last_usage(self) -> dict[str, Any] | None:
        return getattr(self._local, "usage", None)

    def generate_verbose(
        self,
        messages: list[dict],
        *,
        model: str = "km-generate",
        max_tokens: int = 1024,
        temperature: float = 0.0,
        extra_body: dict | None = None,
        read_timeout_s: float | None = None,
        max_retry_tokens: int | None = None,
    ) -> tuple[str, str | None, str | None]:
        with self._lock:
            self.calls += 1
        user = next((str(m.get("content", "")) for m in messages if m.get("role") == "user"), "")
        rf = ((extra_body or {}).get("response_format") or {}).get("json_schema") or {}
        if rf.get("name") == "km_support_judge":
            self._local.usage = {"completion_tokens": 1}
            return _judge_reply(user, rf.get("schema") or {}), "stop", None
        chunks: dict[str, Any] = {}
        for m in _CHUNK_RE.finditer(user):
            cid = html.unescape(m.group(1))
            text = _UNNEUTRALIZE_RE.sub(r"<\1\2", m.group(4))
            head = text.split(" ", 1)[0] if " " in text[: self._n * 4] else text[: self._n]
            quote = head if head.strip() else text[: self._n]
            claims = []
            if quote.strip():
                claims.append(
                    {
                        "entity_surface": quote,
                        "attribute_surface": "statement",
                        "attribute_hint": "new",
                        "value_type": "text",
                        "value_raw": quote,
                        "value_norm": None,
                        "modality": "observation",
                        "polarity": "affirms",
                        "scope": {},
                        "source_confidence": "asserted",
                        "extraction_conf": 0.9,
                        "span": {"quote": quote, "char_start": 0, "char_end": len(quote)},
                    }
                )
            chunks[cid] = {"entities": [], "relations": [], "claims": claims}
        self.last_endpoint = "stub"
        self._local.usage = {"completion_tokens": 1}
        return json.dumps({"chunks": chunks}, ensure_ascii=False), "stop", None


def _judge_reply(user: str, schema: dict[str, Any]) -> str:
    """Every judged claim SUPPORTED on the first line that holds its value (the passrecall test stub's rule)."""
    lines: list[str] = []
    claims: list[dict[str, Any]] = []
    section: str | None = None
    for row in user.split("\n"):
        if row in ("LINES:", "CLAIMS:"):
            section = row[:-1].lower()
            continue
        m = re.match(r"\[(\d+)\] (.*)$", row)
        if not m or section is None:
            continue
        if section == "lines":
            lines.append(m.group(2))
        else:
            try:
                claims.append(json.loads(m.group(2)))
            except ValueError:
                claims.append({})
    try:
        n = int(schema["properties"]["answers"]["minItems"])
    except (KeyError, TypeError, ValueError):
        n = len(claims)
    answers = []
    for j in range(n):
        value = str((claims[j] if j < len(claims) else {}).get("value") or "")
        line = next((i for i, ln in enumerate(lines) if value and value in ln), 0 if lines else -1)
        answers.append({"claim": j, "verdict": "SUPPORTED", "missing": [], "line": line})
    return json.dumps({"answers": answers})


def stub_identity(root: str, *, change_after: int | None = None) -> Callable[[str], list[str]]:
    """An identity reader that reports ``root`` (and another root after ``change_after`` reads, for the void test)."""
    seen = [0]
    lock = threading.Lock()

    def read(alias: str) -> list[str]:
        with lock:
            seen[0] += 1
            n = seen[0]
        if change_after is not None and n > change_after:
            return [root + "-moved"]
        return [root]

    return read
