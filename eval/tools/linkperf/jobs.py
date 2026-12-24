"""THE REPLAY OF REAL LINK JOBS (owner R-147-341, R-147-343): the plan of each job, through the production code
(km.graph.link.plan.plan_pairs: rounds, vetoes, the log, packs, every ask), against km-extract-1 through the gateway, side
by side as the link workers run them. NOTHING IS WRITTEN: no commit; every arm finds the same store. REPORT-ONLY.

THE STORE is this lane's own test database, filled with the rows a sample of the last ingest's jobs needs, as those jobs
found them (every merge made since the cut taken back). A job's candidate pairs are those its commit decided.

ONE ARM = one setting of [graph.link]. The seven test cells count as lit for the arm's own scoring sha, in memory only, so
that its rounds are the ones it would run; the two cross-script cells are asked and join nothing, as in production. What is
kept of a run: per call its kind, pairs a cell, tokens and times; per pair the verdict and stated confidences. No text."""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any
from unittest.mock import patch

from sqlalchemy import Connection, Engine, text

from km.graph.contract.link import CandidateBatch
from km.graph.contract.rows import CandidateRow
from km.graph.link import ledger
from km.graph.link import plan as P
from km.graph.link.asking import COMPACT_RELATION_REPLY, SECOND_LOOK_LINE
from km.graph.link.cells import TEST_SWITCH_CELLS, CellGate, switches
from km.graph.link.decide import Calls, Serve, configure
from km.graph.link.run import built_parts
from km.graph.link.sides import Whole, read_rows

_CANDIDATES_SQL = text(
    "SELECT c.* FROM km.link_candidates c JOIN unnest(CAST(:a AS uuid[]), CAST(:b AS uuid[])) AS u(a, b)"
    " ON (c.entity_a = u.a AND c.entity_b = u.b) OR (c.entity_a = u.b AND c.entity_b = u.a) ORDER BY c.candidate_id"
)


def lit(serve: Serve) -> dict[str, CellGate]:
    root = next(iter(set(serve.screened().roots.values())))
    return {
        c: CellGate(c, 0, "test_switch", serve.scoring_sha, root, ("linkperf replay",))
        for c in TEST_SWITCH_CELLS
    }


class Meter:
    """One job's client: every request timed, with its kind, the pairs it holds by cell and its tokens."""

    def __init__(self, llm: Any, job: int, out: list[dict[str, Any]], lock: Any) -> None:
        self._llm, self._job, self._out, self._lock = llm, job, out, lock
        self.cells: dict[str, str] = {}

    def generate(self, messages: list[dict], **kw: Any) -> str:
        asked, _, only = messages[-1]["content"].partition(SECOND_LOOK_LINE)
        user, system = json.loads(asked), messages[0]["content"]
        pairs = user if isinstance(user, list) else user.get("pairs") or []
        ids = only.split(", ") if only else [str(p["id"]) for p in pairs]
        if not ids:
            kind = "group"
        elif '"relation"' in system or COMPACT_RELATION_REPLY in system:
            kind = "containment"
        elif system.startswith("You are re-checking ONE"):
            kind = "swap"
        else:
            kind = "first"
        start = time.time()
        ok, said = False, ""
        try:
            said = self._llm.generate(messages, **kw)
            ok = True
            return said
        finally:
            usage = self._llm.last_usage or {} if ok else {}
            cells: dict[str, int] = {}
            for i in ids:
                c = self.cells.get(i, "?")
                cells[c] = cells.get(c, 0) + 1
            row = {
                "job": self._job, "kind": kind, "pairs": len(ids), "cells": cells, "ok": ok, "start": start,
                "end": time.time(), "prompt": usage.get("prompt_tokens"), "reply": usage.get("completion_tokens"),
                "chars_in": sum(len(m["content"]) for m in messages), "chars_out": len(said),
            }  # fmt: skip
            with self._lock:
                self._out.append(row)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._llm, name)


class _Run(P._Run):
    """The plan's own run, which also tells the meter the cell of each pair it is about to ask."""

    meter: Any = None

    def _answers(self, conn: Connection, left: Sequence[P.Step], llm: Any, *a: Any, **kw: Any):  # type: ignore[override]
        llm.cells = {f"p{i}": s.cell for i, s in enumerate(left)}
        return super()._answers(conn, left, llm, *a, **kw)


def batch_of(conn: Connection, pairs: Sequence[tuple[str, str]]) -> CandidateBatch:
    rows = conn.execute(_CANDIDATES_SQL, {"a": [a for a, _ in pairs], "b": [b for _, b in pairs]})
    return CandidateBatch(
        tuple(
            CandidateRow(
                generator=r.generator,
                entity_a=r.entity_a,
                entity_b=r.entity_b,
                name_key_a=r.name_key_a,
                name_key_b=r.name_key_b,
                language_a=r.language_a,
                language_b=r.language_b,
                cell=r.cell,
                evidence=ledger.evidence_from_json(r.evidence),
                score=r.score,
            )  # fmt: skip
            for r in rows
        )
    )


def replay(
    engine: Engine,
    toml: Mapping[str, Any],
    llm: Any,
    jobs: Sequence[Mapping[str, Any]],
    *,
    workers: int,
    width: int | None = None,
) -> dict[str, Any]:
    """One arm over ``jobs`` ({"job", "pairs"}), in their order, ``workers`` side by side."""
    serve, on, parts = configure(toml), switches(toml), built_parts()
    gates = lit(serve)
    calls: list[dict[str, Any]] = []
    lock = threading.Lock()

    def one(job: Mapping[str, Any]) -> dict[str, Any]:
        start = time.time()
        with engine.connect() as conn:
            batch = batch_of(conn, job["pairs"])
            plan = P.plan_pairs(
                conn, batch, on=on, vetoes=parts.vetoes, serve=serve,
                llm=Meter(Calls(llm), int(job["job"]), calls, lock), release=conn.rollback, width=width,
            )  # fmt: skip
            conn.rollback()
        steps = [
            {
                "a": sorted(str(e) for e in s.a.ids),
                "b": sorted(str(e) for e in s.b.ids),
                "cell": s.cell,
                "veto": s.veto,
                "verdict": s.verdict,
                "join": s.join,
                "logged": s.hit is not None,
                "said": None if s.veto else dict(s.scored.replicates or {}),
            }  # fmt: skip
            for s in plan.steps
        ]
        return {
            "job": job["job"],
            "start": start,
            "end": time.time(),
            "counts": dict(plan.counts),
            "steps": steps,
        }

    began = time.time()
    with (
        patch.object(P, "read_gates", lambda _c: gates),
        patch.object(P, "_Run", _Run),
        ThreadPoolExecutor(workers) as pool,
    ):
        done = list(pool.map(one, jobs))
    return {
        "scoring_sha": serve.scoring_sha, "asking": dict(serve.asking.switches), "workers": workers,
        "start": began, "end": time.time(), "jobs": done, "calls": calls,
    }  # fmt: skip


def known(
    engine: Engine,
    toml: Mapping[str, Any],
    llm: Any,
    cases: Sequence[Mapping[str, Any]],
    *,
    width: int,
) -> dict[str, Any]:
    """The known cases (wholes given by their rows), each cell's in batches of its own, through the same packs and asks."""
    from km.graph.link.decide import ask
    from km.graph.link.packs import build_pack

    serve = configure(toml).screened()
    located = switches(toml).levers.link_evidence == "located"
    calls: list[dict[str, Any]] = []
    lock = threading.Lock()
    out: list[dict[str, Any]] = []
    todo: dict[str, list[tuple[Mapping[str, Any], Any]]] = {}
    with engine.connect() as conn:
        for c in cases:
            rows = read_rows(conn, [uuid.UUID(e) for e in (*c["a"], *c["b"])])
            sides = []
            for ids in (c["a"], c["b"]):
                parts = [
                    rows[u] for e in ids if (u := uuid.UUID(e)) in rows and rows[u].key is not None
                ]
                sides.append(
                    Whole(max(parts, key=lambda r: (r.claims, r.mentions)), tuple(parts))
                    if parts
                    else None
                )
            if None in sides:
                out.append({"key": c["key"], "left_out": True})
                continue
            a, b = sorted(sides, key=lambda w: w.order)  # type: ignore[union-attr, arg-type]
            ev = ledger.evidence_from_json(c["ev"] or {})
            pack = build_pack(conn, "p", a, b, ev, c["gen"] or (), located=located)
            todo.setdefault(c["cell"], []).append((c, pack))
        conn.rollback()
    for cell, items in sorted(todo.items()):
        meter = Meter(Calls(llm), 0, calls, lock)
        meter.cells = {f"p{i}": cell for i in range(len(items))}
        packs = [replace(p, item_id=f"p{i}") for i, (_c, p) in enumerate(items)]
        for (c, _p), a in zip(items, ask(meter, packs, serve, width=width), strict=True):
            out.append(
                {
                    "key": c["key"],
                    "truth": c["truth"],
                    "cell": cell,
                    "verdict": a.verdict,
                    "said": dict(a.replicates),
                }
            )
    return {
        "scoring_sha": serve.scoring_sha,
        "asking": dict(serve.asking.switches),
        "cases": out,
        "calls": calls,
    }
