"""A deterministic stub extraction model for the prompt variant xp1 (session 146 B1; no model call).

It answers the variant's two guided schemas (``km_xp1_unit_extract``, ``km_xp1_relstep``) as a pure function of the
request bytes, the way ``unit_extract_replay.answer`` answers v2's, and plants every outcome class the translation has
a disposition for, so a stub run through production's path exercises them all: a dangling claim subject, a dangling
relation end, a self-loop, a unit outside the chunk, a generic entry with a type, a named entry with no type, an id
listed twice with two surfaces, and quotes found / not found. It also keeps v2's two fault triggers
(``TRUNCATE-ME`` cuts a multi-chunk claims request, ``RELFAIL`` cuts a multi-chunk relation-step request). Any other
request (the support judge) gets ``{}``.

Used by ``tests/unit/claims/test_unit_extract_xp1.py`` (the stub end-to-end) and by ``xprompt.s0_smoke --dry-run``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from typing import Any

from unit_extract_replay import (
    _CHUNK_BLOCK,
    _KNOWN,
    _MARK,
    _WORD,
    RELFAIL_TRIGGER,
    TRUNCATE_TRIGGER,
    _claim,
    _schema_name,
    _units_of_block,
)

XP1_UNIT = "km_xp1_unit_extract"
XP1_RELSTEP = "km_xp1_relstep"
#: a chunk whose text holds this gets a claim pointed at an id it never listed (the dangling-subject class)
DANGLING_TRIGGER = "MPa"
#: a chunk whose text holds this lists id e1 twice with two different surfaces (the conflicting-id class)
DUPLICATE_TRIGGER = "KX-9"


def _subject_claim(unit_text: str, subject: str) -> dict[str, Any] | None:
    c = _claim(unit_text)
    if c is None:
        return None
    return {
        ("subject" if k == "entity_surface" else k): (subject if k == "entity_surface" else v)
        for k, v in c.items()
    }


def _entities(words: list[str], body: str, plant: bool = True) -> list[dict[str, Any]]:
    ents: list[dict[str, Any]] = []
    if words:
        ents.append(
            {
                "id": "e1",
                "surface": words[0],
                "kind": "named",
                "type": "product",
                "entity_class": "instance",
                "type_guess": "thing",
                "identifiers": {},
            }
        )
    if len(words) > 1:  # a generic entry WITH a type: the translation nulls it and counts it
        ents.append(
            {
                "id": "e2",
                "surface": words[1],
                "kind": "generic",
                "type": "system" if plant else None,
                "entity_class": "instance",
                "type_guess": "other",
                "identifiers": {},
            }
        )
    if len(words) > 2:  # a named entry with no type (R-146-21: kept, counted)
        ents.append(
            {
                "id": "e3",
                "surface": words[2],
                "kind": "named",
                "type": None if plant else "concept",
                "entity_class": "concept",
                "type_guess": "term",
                "identifiers": {},
            }
        )
    if (
        plant and DUPLICATE_TRIGGER in body and len(words) > 3
    ):  # e1 again, another surface: first wins, counted
        ents.append(
            {
                "id": "e1",
                "surface": words[3],
                "kind": "named",
                "type": "product",
                "entity_class": "instance",
                "type_guess": "thing",
                "identifiers": {},
            }
        )
    return ents


def _relations(words: list[str], text: str, plant: bool = True) -> list[dict[str, Any]]:
    if len(words) < 3:
        return []
    if not plant:
        return [{"subj": "e1", "predicate": "uses", "obj": "e3", "unit": 0, "quote": words[0]}]
    return [
        # unit 0, quote = the first word (found when it occurs once in the chunk, else unlocated)
        {"subj": "e1", "predicate": "uses", "obj": "e3", "unit": 0, "quote": words[0]},
        # a quote that is not in the text: kept, quote_located false
        {
            "subj": "e3",
            "predicate": "part_of",
            "obj": "e1",
            "unit": 0,
            "quote": words[0] + " ... " + words[2],
        },
        {
            "subj": "e1",
            "predicate": "part_of",
            "obj": "e1",
            "unit": 0,
            "quote": words[0],
        },  # self-loop
        {
            "subj": "e1",
            "predicate": "uses",
            "obj": "e7",
            "unit": 0,
            "quote": words[0],
        },  # dangling end
        {
            "subj": "e2",
            "predicate": "part_of",
            "obj": "e1",
            "unit": 99,
            "quote": words[1],
        },  # unit out of range
    ]


def answer(req: Mapping[str, Any], plant: bool = True) -> tuple[str, str, str | None]:
    """The stub's answer to one request. ``plant=False`` answers cleanly (no planted fault class: a known-good for a
    dry run's content checks); the two cut triggers still apply."""
    name = _schema_name(req.get("extra_body"))
    user = next((m["content"] for m in req["messages"] if m.get("role") == "user"), "")
    blocks = _CHUNK_BLOCK.findall(user)
    if name == XP1_UNIT:
        if len(blocks) > 1 and any(TRUNCATE_TRIGGER in b for _, b in blocks):
            return '{"chunks": {"', "length", None
        chunks: dict[str, Any] = {}
        for cid, body in blocks:
            units = _units_of_block(body)
            plain = _MARK.sub("", body)
            words = _WORD.findall(plain)
            entry: dict[str, Any] = {
                "entities": _entities(words, body, plant),
                "relations": _relations(words, plain, plant),
            }
            for k in sorted(units):
                subject = "e9" if (plant and k == 0 and DANGLING_TRIGGER in body) else "e1"
                c = _subject_claim(units[k], subject) if words else None
                entry[f"u{k}"] = {"verdict": "fact" if c else "none", "claims": [c] if c else []}
            chunks[cid] = entry
        return json.dumps({"chunks": chunks}, ensure_ascii=False), "stop", None
    if name == XP1_RELSTEP:
        if len(blocks) > 1 and any(RELFAIL_TRIGGER in b for _, b in blocks):
            return '{"chunks": {', "length", None
        known = dict(_KNOWN.findall(user))
        chunks = {}
        for cid, body in blocks:
            subj = [s for s in (known.get(cid) or "").split("; ") if s]
            plain = _MARK.sub("", body)
            words = _WORD.findall(plain)
            ents = [
                {
                    "id": f"e{i + 1}",
                    "surface": s,
                    "kind": "named" if i % 2 == 0 else "generic",
                    "type": "concept" if i % 2 == 0 else None,
                    "entity_class": "concept",
                    "type_guess": "subject",
                    "identifiers": {},
                }
                for i, s in enumerate(subj)
            ]
            n = len(ents)
            if len(words) > 2:
                ents.append(
                    {
                        "id": f"e{n + 1}",
                        "surface": words[2],
                        "kind": "named",
                        "type": "place",
                        "entity_class": "instance",
                        "type_guess": "other",
                        "identifiers": {},
                    }
                )
            rels = (
                [
                    {
                        "subj": "e1",
                        "predicate": "part_of",
                        "obj": f"e{n + 1}",
                        "unit": 0,
                        "quote": words[2],
                    }
                ]
                if len(words) > 2 and n >= 1
                else []
            )
            chunks[cid] = {"entities": ents, "relations": rels}
        return json.dumps({"chunks": chunks}, ensure_ascii=False), "stop", None
    return "{}", "stop", None


class Xp1Stub:
    """A thread-safe ExtractorLLM stand-in that records every request (JSON, unsorted keys) and answers with
    :func:`answer`."""

    def __init__(self, plant: bool = True) -> None:
        self.plant = plant
        self._lock = threading.Lock()
        self.requests: list[str] = []
        self.last_endpoint: str | None = None
        self.last_usage: dict[str, Any] | None = None

    def generate_verbose(
        self,
        messages: list[dict],
        *,
        model: str,
        max_tokens: int,
        temperature: float,
        extra_body: Mapping[str, Any] | None = None,
        read_timeout_s: float | None = None,
        max_retry_tokens: int | None = None,
    ) -> tuple[str, str | None, str | None]:
        req = {
            "messages": messages,
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "extra_body": extra_body,
            "read_timeout_s": read_timeout_s,
            "max_retry_tokens": max_retry_tokens,
        }
        blob = json.dumps(req, ensure_ascii=False)
        with self._lock:
            self.requests.append(blob)
        return answer(json.loads(blob), self.plant)
