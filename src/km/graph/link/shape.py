"""Opt-in link JSON grammar. The swap asks the first question's fields; F7 asks relation first."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Final

import jsonschema

from km.claims.adjudication import verdict as V

REVISION: Final = "link_decisions_v1"


def response_format(ids: list[str], *, relation: bool) -> dict[str, Any]:
    """Bind to this request, not the original batch: retries and re-asks have one id."""
    fields: dict[str, Any] = {"id": {"type": "string", "enum": ids}}
    if relation:
        fields["relation"] = {"type": "string", "enum": ["same", "variant", "subset", "different"]}
    fields.update(
        verdict={"type": "string", "enum": [V.ACTION_MERGE, V.ACTION_REJECT, V.ACTION_ABSTAIN]},
        confidence={"type": "number", "minimum": 0, "maximum": 1},
        why={"type": "string"},
    )
    return {
        "type": "json_schema",
        "json_schema": {
            "name": REVISION + ("_relation" if relation else ""),
            "strict": True,
            "schema": {
                "type": "array",
                "minItems": len(ids),
                "maxItems": len(ids),
                "items": {
                    "type": "object",
                    "properties": fields,
                    "required": list(fields),
                    "additionalProperties": False,
                },
            },
        },
    }


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate field in link reply")
    return row


def checked(raw: str, fmt: dict[str, Any]) -> str:
    """Do not trust decoder enforcement. Keep good siblings in a short reply, but never
    let the tolerant campaign parser coerce an id or take the last of duplicate answers.
    Missing rows still take its one retry, then the existing unheard/OPEN path.
    """
    try:
        rows = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, TypeError, RecursionError):
        return "[]"
    if not isinstance(rows, list):
        return "[]"
    counts = Counter(r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str))
    validator = jsonschema.Draft202012Validator(fmt["json_schema"]["schema"]["items"])
    good = [
        r
        for r in rows
        if validator.is_valid(r) and counts[r["id"]] == 1 and 0 <= r["confidence"] <= 1
    ]
    # A code fence inside a reason is text, not the campaign parser's outer fence.
    return json.dumps(good).replace("`", r"\u0060")
