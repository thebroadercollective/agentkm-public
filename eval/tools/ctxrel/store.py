"""The judgement store: an append-only JSONL file, one row per judgement attempt, the LAST row of a key wins.

The key is sha256 of the canonical JSON list [cache namespace, judge identity, template sha, view id]:

* the NAMESPACE separates replicates — the noise-floor replicate is the same requests judged again under another
  namespace, so it never reads the first replicate's judgements (the floor then includes the judge);
* the JUDGE IDENTITY (engine-reported) keeps one engine's judgements from ever answering for another's;
* the TEMPLATE SHA makes a changed rubric file a new instrument;
* the VIEW ID is the hash of the normalised (question, passage) pair.

Resume is reading the file: a key whose last row is ``ok`` is done. A failed row (``ok`` false) is kept as a record and
re-attempted on the next run. A ``void`` row withdraws a key (an identity change mid-leg); a later ``ok`` row restores
it. A torn last line (a kill mid-write) is ignored and counted, and the next append starts on a fresh line.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from ctxrel.view import canonical_json, sha256_text
from km.common.jsonl import jsonl_lines


def judgement_key(namespace: str, judge_id: str, template_sha: str, view_id: str) -> str:
    return sha256_text(canonical_json([namespace, judge_id, template_sha, view_id]))


class JudgementStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._rows: dict[str, dict[str, Any]] = {}
        self.torn = 0
        self.attempts = 0
        self._needs_newline = False
        if self.path.exists():
            raw = self.path.read_text(encoding="utf-8")
            self._needs_newline = bool(raw) and not raw.endswith("\n")
            # a row ends at "\n" and nowhere else (km.common.jsonl, OI-740): U+2028 / U+2029 / U+0085 inside a
            # string value are written raw and must never cut a row (a cut row was a silently dropped judgement)
            for line in jsonl_lines(raw):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    self.torn += 1
                    continue
                if not isinstance(row, dict) or "key" not in row:
                    self.torn += 1
                    continue
                self._apply(row)

    def _apply(self, row: dict[str, Any]) -> None:
        self.attempts += 1
        if row.get("void"):
            self._rows.pop(str(row["key"]), None)
        else:
            self._rows[str(row["key"])] = row

    def _append(self, rows: Iterable[dict[str, Any]]) -> None:
        """Append a batch as ONE ``os.write`` on an ``O_APPEND`` descriptor: shard processes share the file, and a
        single append write is placed whole at the end of the file by the kernel, so rows of two processes never
        interleave inside a row (a property of this code, not of a stream's buffer size)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)
        if not data:
            return
        if self._needs_newline:
            data = "\n" + data
        payload = data.encode("utf-8")
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            written = os.write(fd, payload)
        finally:
            os.close(fd)
        if written != len(payload):
            raise OSError(
                f"{self.path}: short append ({written} of {len(payload)} bytes) — the last row is torn; "
                "re-run to resume"
            )
        self._needs_newline = False

    def put(self, row: dict[str, Any]) -> None:
        self.put_many([row])

    def put_many(self, rows: Iterable[dict[str, Any]]) -> None:
        rows = [dict(r) for r in rows]
        self._append(rows)
        for r in rows:
            self._apply(r)

    def void(self, keys: Iterable[str], reason: str) -> None:
        self.put_many({"key": k, "void": True, "reason": reason} for k in keys)

    def get(self, key: str) -> dict[str, Any] | None:
        """The key's effective row (the last non-void one), ok or failed; None when absent or voided."""
        return self._rows.get(key)

    def done(self, key: str) -> bool:
        row = self._rows.get(key)
        return bool(row and row.get("ok"))

    def rows(self) -> Iterator[dict[str, Any]]:
        """Every effective row, in key order (deterministic)."""
        for k in sorted(self._rows):
            yield self._rows[k]
