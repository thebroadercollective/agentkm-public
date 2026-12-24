"""Step classification of one recorded /chat/completions body (plan Rev 2 §3.1; §12 risk row 2).

A step is named from the production alias + the sha256 of the system message, with a body-shape fallback. The
shas are
computed from the PINNED km tree's own prompt files and constants (the process imports km from that tree), so
a
re-pinned km re-derives them; nothing here is a copied prompt. Built lazily on first use, after the worker has
set
``KM_TOML`` (the extractor prompt renders ``[languages].first_class`` from the loaded toml).

Repair / regeneration = the same system prompt with extra turns after the first user message (extract repair
appends
assistant + user, extract.py:1062; the composer regen appends one ``<correction>`` user turn,
``turn._compose_turn``).
The unit-indexed extraction (``[extraction.unit_indexed]``, production since V2) re-sends the ORIGINAL
request as its repair, so no body tells it from a first call: there the repair is read from km's own
request tag (``unit``, the gateway ledger's ``extract:...:repair``). Its relation step is
``extract-relations``. An unclassified body is ``unknown``: the worker stops a run that has any.
"""

from __future__ import annotations

import hashlib
import importlib.util
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

STEPS = (
    "extract",
    "extract-repair",
    "extract-relations",
    "relation-check",
    "support-judge",
    "adj-pass1",
    "adj-verifier",
    "adj-hypernym",
    "adj-probe",  # the former campaign's one-token probe: only in runs made before OI-1361
    "compose-point",
    "compose-synth",
    "compose-regen",
    "keywords",
    "translate",
    "router",
    "map",
    "title",
    "unknown",
)

_lock = threading.Lock()
_table: dict[str, str] | None = None


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _add(table: dict[str, str], text: str, step: str) -> None:
    for variant in (text, text.strip()):
        table.setdefault(_sha(variant), step)


def build_table(toml: Mapping[str, Any] | None = None) -> dict[str, str]:
    """``{sha256(system message): step}`` from the pinned tree (imports km)."""
    from km.claims import support_judge, unit_extract
    from km.claims.prompt import load_extractor_prompt, render_extractor_prompt
    from km.common import prompts as km_prompts
    from km.common.config import load_config
    from km.retrieval import router

    from kmeval.suites.adjudication.linkpack import sent_prompts

    cfg_toml = dict(toml) if toml is not None else load_config(env_file=Path("/nonexistent")).toml
    table: dict[str, str] = {}
    _add(table, load_extractor_prompt(), "extract")
    _add(table, render_extractor_prompt(cfg_toml), "extract")
    # the unit-indexed mode's two prompts, as km says it sends them (None: the mode or its step is off)
    pins = unit_extract.live_prompt_pins(cfg_toml)
    for key, step in (("unit", "extract"), ("relation_step", "extract-relations")):
        if pins[key] is not None:
            table.setdefault(pins[key]["rendered_sha256"], step)
    _add(table, support_judge._prompt_text(), "support-judge")  # noqa: SLF001 — the judge's own system text
    # the link stage's three questions, as km itself renders them (OI-1361); the former campaign's own prompts
    # are not listed: a request that still carried one is unknown, and stops the run
    for text, step in zip(sent_prompts(cfg_toml), ("adj-pass1", "adj-verifier", "adj-hypernym"), strict=True):
        if text:
            _add(table, text, step)
    if importlib.util.find_spec("km.claims.relation_check") is not None:  # OI-1394; an older km has none
        from km.claims import relation_check

        _add(table, relation_check.prompt_text(), "relation-check")
    _add(table, router._system_prompt(), "router")  # noqa: SLF001
    role_steps = {
        "conv_point": "compose-point",
        "conv": "compose-synth",
        "conv_title": "title",
        "composer_map": "map",
        "retrieval_keywords": "keywords",
        "retrieval_keyword_translate": "translate",
    }
    # Every prompt id the config can resolve for a role (default + by_model values). The answer prompts are
    # the conversation turn's (OI-1165); the single-question composer's are not listed, so a request that
    # still carried one is unknown and stops the run.
    for role, step in role_steps.items():
        default_id, by_model = km_prompts.role_config(cfg_toml, role)
        for pid in (default_id, *by_model.values()):
            text, _sha256 = km_prompts.read_prompt_file(str(km_prompts.prompt_path(role, pid)))
            _add(table, text, step)
    return table


def table() -> dict[str, str]:
    global _table
    with _lock:
        if _table is None:
            _table = build_table()
        return _table


def reset() -> None:
    """Test seam: forget the table (a new KM_TOML / pinned tree)."""
    global _table
    with _lock:
        _table = None


def system_sha(body: Mapping[str, Any]) -> str | None:
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return None
    first = msgs[0]
    if not isinstance(first, Mapping) or first.get("role") != "system":
        return None
    content = first.get("content")
    return _sha(content) if isinstance(content, str) else None


def _extra_turns(body: Mapping[str, Any]) -> bool:
    msgs = body.get("messages")
    return isinstance(msgs, list) and len(msgs) > 2


def request_unit() -> str | None:
    """km's own tag of the request being sent on this thread (``km.common.gateway_ledger.request_unit``)."""
    from km.common import gateway_ledger

    return gateway_ledger.unit_class(gateway_ledger._unit.get())  # noqa: SLF001 — km has no public reader


def classify(
    alias: str, body: Mapping[str, Any], tbl: Mapping[str, str] | None = None, unit: str | None = None
) -> str:
    """The step name for one request body as km built it (``alias`` = the production model name; ``unit`` =
    :func:`request_unit` when the call is live)."""
    tbl = table() if tbl is None else tbl
    sha = system_sha(body)
    step = tbl.get(sha) if sha else None
    if step is None:
        rf = body.get("response_format")
        if isinstance(rf, Mapping) and (rf.get("json_schema") or {}).get("name") == "km_extractor_output":
            step = "extract"
        else:
            return "unknown"
    if step == "extract" and (_extra_turns(body) or unit == "extract:repair"):
        return "extract-repair"
    if step in ("compose-point", "compose-synth") and _extra_turns(body):
        return "compose-regen"
    return step
