"""THE MAPPING STEP OF RESOLVE (DESIGN-KG 1.7): the document's distinct property wordings get their categories, and its facts
their two columns. Lane L2 calls the two halves from src/km/claims/resolve.py:

  plan(ctx, staged_claims)          in ``prepare``: reads, the rules, the model calls; no transaction is open over a call;
  apply(conn, ctx, doc_id, planned) in ``commit``, after the facts are written and clustered: the only writes.

``plan`` is None while [graph.property].method is "off" and nothing is hidden: no statement, no call, and ``apply`` returns
before its first statement. The claims are read back from the store, never taken from the plan: a wording another document
mapped meanwhile keeps that answer.

THE METHODS, one field and no code path each (OQ-12):
  "rule"                        the word lists alone (:mod:`km.graph.properties.rules`);
  "mapper:<endpoint>"           every wording goes to the model (:mod:`km.graph.properties.mapper`): a generation endpoint
                                by its name, or "generation" = the phase's own; km-decide is refused (R-142-13);
  "rule+mapper:<endpoint>"      what a word list names stands, the rest goes to the model;
  "extractor"                   closed (R-147-53): refused.
WHICH ONE is set from the labelled check's comparison (R-147-101), never here.

ON A PERSONAL STORE only code runs (R-147-80; 1.12 (iii)): the rules where the method has them, no model call in any method,
and the store's own table."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection

from km.graph.contract.levers import GraphLevers, graph_levers
from km.graph.errors import ContractViolation
from km.graph.properties import hide, wordmap
from km.graph.properties.categories import LIST_VERSION
from km.graph.properties.mapper import DECIDE, Calls, Mapper
from km.graph.properties.wording import WordingKey, fits, key_of

if TYPE_CHECKING:
    from km.graph.properties.rules import Rules
    from km.orchestrator.core import StageContext

__all__ = ["AUDIT_ACTION", "Method", "Plan", "answer", "apply", "method_of", "plan"]

AUDIT_ACTION = "property.map"
#: the endpoint word for the phase's own generation endpoint (km.common.config.generate_model)
PHASE_GENERATION = "generation"


@dataclass(frozen=True)
class Method:
    rules: bool = False
    mapper: Mapper | None = None

    @property
    def on(self) -> bool:
        return self.rules or self.mapper is not None


def method_of(config: Any, *, personal: bool = False) -> Method:
    """The lever's method, its endpoint resolved to a stable name now (R-146-14), or a refusal."""
    from km.common.config import cfg_value, generate_model

    value = graph_levers(config.toml).property_method
    if value == "off":
        return Method()
    if value == "extractor":
        raise ContractViolation(
            "[graph.property].method: the constrained extractor is closed (R-147-53)"
        )
    rules = value == "rule" or value.startswith("rule+")
    endpoint = "" if value == "rule" else value.removeprefix("rule+").removeprefix("mapper:")
    if personal or not endpoint:
        return Method(rules=rules)
    if endpoint == PHASE_GENERATION:
        endpoint = generate_model(config)
    generation = {
        "km-generate",
        str(cfg_value(config.toml, "extraction.endpoint", default="km-extract-1")),
    }
    if endpoint == DECIDE:
        raise ContractViolation(
            "[graph.property].method: km-decide answers no path of the product before the owner's ruling (R-142-13)"
        )
    if endpoint not in generation:
        raise ContractViolation("[graph.property].method names no generation endpoint")
    return Method(rules=rules, mapper=Mapper(endpoint))


@dataclass
class Plan:
    """What ``prepare`` found for one document."""

    policy: hide.HidePolicy
    method: str
    #: the new machine decisions, to be written in the commit
    rows: list[wordmap.MapRow] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    calls: Calls = field(default_factory=Calls)
    rules_sha256: str | None = None


def answer(
    keys: Iterable[WordingKey],
    method: Method,
    *,
    config: Any,
    llm: Any,
    heartbeat: Any = None,
    calls: Calls | None = None,
) -> tuple[list[wordmap.MapRow], dict[str, int], Rules | None]:
    """Machine rows for wordings that have none: the rules, then the model for what they do not name. No database. The
    counts: by the rules, by the model, and unanswered (no row: the facts stay unmapped, and visible)."""
    todo = sorted(set(keys))
    rows: list[wordmap.MapRow] = []
    rules = None
    left: list[WordingKey] = todo
    if method.rules and todo:
        from km.graph.properties.rules import load_rules

        rules, left = load_rules(), []
        for k in todo:
            got = rules.read(k.norm_surface, k.language, k.value_type)
            if got.named or method.mapper is None:
                rows.append(wordmap.machine_row(k, got.option, method="rule", confidence=None))
            else:
                left.append(k)
    by_rule = len(rows)
    if method.mapper is not None and left:
        got_all = method.mapper.ask(llm, left, calls=calls or Calls(), heartbeat=heartbeat)
        rows += [
            wordmap.machine_row(k, a.option, method=method.mapper.method, confidence=a.confidence)
            for k, a in got_all.items()
        ]
    counts = {"rule": by_rule, "model": len(rows) - by_rule, "unanswered": len(todo) - len(rows)}
    return rows, counts, rules


def plan(ctx: StageContext, staged_claims: Iterable[Mapping[str, Any]]) -> Plan | None:
    from km.common.db import current_plane, get_engine

    personal = current_plane() == "personal"
    method = method_of(ctx.config, personal=personal)
    policy = hide.hide_policy(graph_levers(ctx.config.toml), personal=personal)
    if not method.on and not policy.on:
        return None
    out = Plan(policy, graph_levers(ctx.config.toml).property_method)
    keys = {
        key_of(c["language"], c["attribute_surface"] or "", c["value_type"]) for c in staged_claims
    }
    usable = {k for k in keys if fits(k)}
    with get_engine().connect() as conn:  # closed before the first model call (OI-239)
        have = wordmap.read_rows(conn, usable)
        conn.rollback()
    misses = {k for k in usable if not wordmap.is_hit(have.get(k))}
    out.counts = {
        "wordings": len(keys),
        "too_long_or_empty": len(keys) - len(usable),
        "from_table": len(usable) - len(misses),
    }
    if method.on:
        out.rows, counts, rules = answer(
            misses,
            method,
            config=ctx.config,
            llm=ctx.llm,
            heartbeat=ctx.heartbeat,
            calls=out.calls,
        )
        out.counts |= counts
        out.rules_sha256 = rules.sha256 if rules else None
    return out


def apply(
    conn: Connection, ctx: StageContext, doc_id: uuid.UUID, planned: Plan | None
) -> hide.Changes | None:
    if planned is None:
        return None
    wordmap.insert_machine_rows(conn, planned.rows)
    oldest: list[datetime] = []

    def table(keys: Any) -> dict[WordingKey, wordmap.MapRow]:
        rows = wordmap.read_rows(conn, keys)
        oldest[:] = [r.mapped_at for r in rows.values() if r.mapped_at is not None]
        return rows

    ch = hide.rewrite_claims(
        conn, where=hide.WHERE_DOCUMENT, params={"d": doc_id}, rows=table, policy=planned.policy
    )
    if ch.surface:
        # resolve queues the pages of the subjects it wrote; a fact of an earlier run can stand on another one since a merge
        ch.jobs = hide.queue_surfaces(conn, ch, GraphLevers(), nonce=f"property-{doc_id}")
    wordmap.audit(
        conn,
        actor="resolver",
        action=AUDIT_ACTION,
        ref={
            "doc_id": str(doc_id),
            "method": planned.method,
            "list_version": LIST_VERSION,
            "rules_sha256": planned.rules_sha256,
            "hide": planned.policy.record(),
            "wordings": planned.counts,
            "facts": ch.counts(),
            "model_calls": planned.calls.record(),
            # a run on a fresh copy proves by this that it replayed no earlier decision (CONTROLLER D-2246)
            "oldest_row_used": min(oldest).isoformat() if oldest else None,
        },
    )
    return ch
