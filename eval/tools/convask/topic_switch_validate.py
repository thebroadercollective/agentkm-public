"""Topic-switch detection check (owner ruling R-141-21; lane TOPICSW; API-CONTRACT v1.4 §8).

Re-runs ONLY the follow-up interpreter (:func:`km.conversation.interpret.interpret`, the production stage: thinking
off, guided JSON, cache bust) on the frozen pack's follow-up turns, with the conversation state the full reading's
``conv`` arm stored at repeat 0 as input (earlier turns' user text, standalone query, answer markdown and cited
numbers; the source table's numbers and titles; the turn's recorded query language). No turn runs, no judge call.

Truth = the pack's ``follow_up_type`` (``topic_switch`` = positive; every other follow-up type = negative). The
summary is COUNTS ONLY (by follow-up type: n, detected, ignored, degraded); the per-turn file holds ids, types and
booleans — never the user text, the standalone query or the answer — and is written under ``--out`` (a local-only
directory) anyway.

The plane is reached ONLY through ``km.common.llm.LLMClient`` (wrapped in ``_NoCacheLLM``) with a unique gateway-
ledger purpose; turns fan out on a thread pool at ``resolve_fanout_width(["km-generate"], …)``; the engine-reported
serve identity of the generation alias is read at the start and the end and the run is VOID when it moved.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

#: The follow-up types that are NOT asked of the interpreter (turn 0 and the Consolidate action).
NOT_FOLLOW_UPS = frozenset({"initial", "consolidate"})
POSITIVE = "topic_switch"


@dataclass(frozen=True)
class Case:
    """One follow-up turn as the interpreter reads it (TurnView tuples + the source table)."""

    item_id: str
    turn: int
    follow_up_type: str
    user_text: str
    query_language: str
    #: (turn_index, kind, user_text, standalone_query, answer_markdown, cited_numbers), ascending
    prior: tuple[tuple[int, str, str, str | None, str | None, tuple[int, ...]], ...]
    sources: Mapping[int, str]


def _jsonl(path: Path) -> list[dict[str, Any]]:
    from km.common.jsonl import read_jsonl

    return [r for r in read_jsonl(path) if isinstance(r, dict)]


def build_cases(
    records: Iterable[Mapping[str, Any]],
    texts: Iterable[Mapping[str, Any]],
    pack: Iterable[Mapping[str, Any]],
    *,
    arm: str = "conv",
    repeat: int = 0,
) -> tuple[list[Case], Counter[str]]:
    """The follow-up cases of (``arm``, ``repeat``), plus the excluded-case counts by reason.

    A follow-up is kept only when the run stored it AND every earlier turn of its conversation (so the interpreter
    reads the state the conversation really had). ``follow_up_type`` comes from the PACK (by item and turn); a
    record that disagrees with the pack is excluded (``type_mismatch``)."""
    pack_type = {
        (str(p["item_id"]), i): str(t.get("follow_up_type"))
        for p in pack
        for i, t in enumerate(p.get("turns") or [])
    }
    recs: dict[tuple[str, int], Mapping[str, Any]] = {}
    for r in records:
        if r.get("type") != "turn" or r.get("arm") != arm or r.get("repeat") != repeat:
            continue
        if not isinstance(r.get("turn"), int):  # the Consolidate turn is keyed "consolidate"
            continue
        recs[(str(r["item_id"]), int(r["turn"]))] = r  # a later attempt replaces an earlier one
    txt: dict[tuple[str, int], Mapping[str, Any]] = {}
    for t in texts:
        if t.get("arm") == arm and t.get("repeat") == repeat and isinstance(t.get("turn"), int):
            txt[(str(t["item_id"]), int(t["turn"]))] = t
    excluded: Counter[str] = Counter()
    cases: list[Case] = []
    for (item, turn), rec in sorted(recs.items()):
        ftype = pack_type.get((item, turn))
        if ftype is None or ftype in NOT_FOLLOW_UPS or turn == 0:
            continue
        if rec.get("follow_up_type") not in (None, ftype):
            excluded["type_mismatch"] += 1
            continue
        if (item, turn) not in txt:
            excluded["no_text"] += 1
            continue
        earlier = list(range(turn))
        if any((item, k) not in recs or (item, k) not in txt for k in earlier):
            excluded["earlier_turn_missing"] += 1
            continue
        prior = []
        titles: dict[int, str] = {}
        for k in earlier:
            rk, tk = recs[(item, k)], txt[(item, k)]
            for b in tk.get("blocks") or []:
                if isinstance(b, Mapping) and isinstance(b.get("n"), int):
                    titles.setdefault(int(b["n"]), str(b.get("title") or ""))
            prior.append(
                (
                    int(rk.get("turn_index", k)),
                    str(rk.get("turn_kind") or ("initial" if k == 0 else "new_aspect")),
                    str(tk.get("user_text") or ""),
                    tk.get("standalone_query"),
                    tk.get("markdown"),
                    tuple(sorted(int(n) for n in rk.get("cited") or [])),
                )
            )
        numbers = [int(n) for n in rec.get("conv_numbers_before") or titles]
        ctx = rec.get("turn_context") if isinstance(rec.get("turn_context"), Mapping) else {}
        qlang = str((ctx or {}).get("query_language") or rec.get("language") or "en")
        cases.append(
            Case(
                item_id=item,
                turn=turn,
                follow_up_type=ftype,
                user_text=str(txt[(item, turn)].get("user_text") or ""),
                query_language=qlang,
                prior=tuple(prior),
                sources={n: titles.get(n, "") for n in sorted(set(numbers))},
            )
        )
    return cases, excluded


def score(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts only: per follow-up type n / detected / ignored / degraded, and the confusion against ``topic_switch``."""
    by_type: dict[str, Counter[str]] = {}
    for r in rows:
        c = by_type.setdefault(str(r["follow_up_type"]), Counter())
        c["n"] += 1
        c["detected"] += int(bool(r["topic_switch"]))
        c["ignored"] += int(r.get("topic_switch_ignored") is not None)
        c["degraded"] += int(bool(r.get("degraded")))
        c["errors"] += int(r.get("error") is not None)
    tp = sum(1 for r in rows if r["follow_up_type"] == POSITIVE and r["topic_switch"])
    fn = sum(1 for r in rows if r["follow_up_type"] == POSITIVE and not r["topic_switch"])
    fp = sum(1 for r in rows if r["follow_up_type"] != POSITIVE and r["topic_switch"])
    tn = sum(1 for r in rows if r["follow_up_type"] != POSITIVE and not r["topic_switch"])
    return {
        "n": len(rows),
        "tp": tp,
        "fn": fn,
        "fp": fp,
        "tn": tn,
        "precision": round(tp / (tp + fp), 4) if tp + fp else None,
        "recall": round(tp / (tp + fn), 4) if tp + fn else None,
        "fp_on_new_aspect": by_type.get("new_aspect", Counter())["detected"],
        "by_type": {k: dict(v) for k, v in sorted(by_type.items())},
    }


def passes(summary: Mapping[str, Any], *, min_recall: float = 0.8, max_fp: int = 2) -> bool:
    """The brief's iterate-once rule: recall >= 0.8 and at most 2 false positives on non-topic-switch turns."""
    rec = summary.get("recall")
    return rec is not None and rec >= min_recall and int(summary["fp"]) <= max_fp


def run_case(llm: Any, cfg: Any, case: Case) -> dict[str, Any]:
    """ONE interpreter call (plus its own retry) for ``case``. A client exception is recorded as an error row (the
    run is then incomplete and says so) — never read as a negative."""
    from km.conversation import TurnKind, TurnView
    from km.conversation.interpret import interpret

    views = [TurnView(i, cast("TurnKind", k), u, s, a, c) for (i, k, u, s, a, c) in case.prior]
    row: dict[str, Any] = {
        "item_id": case.item_id,
        "turn": case.turn,
        "follow_up_type": case.follow_up_type,
    }
    try:
        out = interpret(
            llm,
            cfg,
            user_text=case.user_text,
            turns=views,
            sources=case.sources,
            query_language=case.query_language,
        )
    except Exception as exc:  # noqa: BLE001 — recorded, counted, never a negative
        row.update(error=type(exc).__name__, topic_switch=False, kind=None, degraded=None)
        return row
    rec = out.record
    row.update(
        kind=out.kind,
        topic_switch=out.topic_switch,
        topic_switch_ignored=rec.get("topic_switch_ignored"),
        topic_switch_missing=bool(rec.get("topic_switch_missing")),
        correction=out.correction,
        degraded=out.degraded,
        attempts=rec.get("attempts"),
        prompt_id=(rec.get("prompt") or {}).get("id"),
        prompt_sha256=(rec.get("prompt") or {}).get("prompt_sha256"),
        error=None,
    )
    return row


def drive(
    cases: Sequence[Case], call: Callable[[Case], dict[str, Any]], width: int
) -> list[dict[str, Any]]:
    with ThreadPoolExecutor(max_workers=max(1, width)) as pool:
        return list(pool.map(call, cases))


def _main(a: argparse.Namespace) -> int:  # pragma: no cover - live
    from km.common.config import generate_model, load_config
    from km.common.llm import LLMClient
    from km.common.serving import compare_serve_identity, engine_serve_identity
    from km.evalx.adapters_live_claims import _NoCacheLLM
    from km.evalx.adapters_live_retrieval import resolve_fanout_width

    a.out.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("KM_GATEWAY_LEDGER_DIR", str(a.out / "ledger"))
    cfg = load_config(toml_path=a.toml)
    if a.prompt_id:
        cfg.toml.setdefault("prompts", {}).setdefault("conv_interpret", {})["default"] = a.prompt_id
    alias = generate_model(cfg)
    width, caps, mode = resolve_fanout_width([alias], dict(cfg.toml), a.width)
    run_root = a.run_root
    cases, excluded = build_cases(
        _jsonl(run_root / "records.jsonl"),
        _jsonl(run_root / "local-only" / "texts.jsonl"),
        _jsonl(a.pack),
    )
    if a.limit:
        cases = cases[: a.limit]
    id0 = engine_serve_identity(alias, base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)
    if id0 is None:
        print(f"REFUSED: the serve identity of {alias} is unreadable", file=sys.stderr)
        return 2
    llm = _NoCacheLLM(LLMClient(cfg, purpose=a.purpose))
    t0 = time.time()
    rows = drive(cases, lambda c: run_case(llm, cfg, c), width)
    t1 = time.time()
    id1 = engine_serve_identity(alias, base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)
    changed, unread = compare_serve_identity(id0, id1) if id1 is not None else ({}, ["end"])
    with (a.out / "rows.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    summary = {
        "schema": "topicsw-validate-v1",
        "prompt_ids": sorted({str(r.get("prompt_id")) for r in rows if r.get("prompt_id")}),
        "prompt_sha256": sorted(
            {str(r.get("prompt_sha256")) for r in rows if r.get("prompt_sha256")}
        ),
        "alias": alias,
        "root": id0.get("root"),
        "width": width,
        "caps": caps,
        "dispatch_mode": mode,
        "purpose": a.purpose,
        "excluded": dict(excluded),
        "wall_s": round(t1 - t0, 1),
        "identity_void": bool(changed or unread),
        "identity_changed": changed,
        **score(rows),
    }
    summary["passes_iterate_rule"] = passes(summary)
    (a.out / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, sort_keys=True))
    return 1 if summary["identity_void"] else 0


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - live
    p = argparse.ArgumentParser(
        description="Topic-switch detection check (R-141-21; interpreter only)."
    )
    p.add_argument("--run-root", type=Path, required=True)
    p.add_argument("--pack", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True, help="a local-only directory")
    p.add_argument("--toml", type=Path, default=Path(__file__).resolve().parents[3] / "km.toml")
    p.add_argument("--prompt-id", default=None, help="override [prompts.conv_interpret] default")
    p.add_argument("--purpose", default="convask.topicsw.validate")
    p.add_argument("--width", type=int, default=None)
    p.add_argument("--limit", type=int, default=0, help="first N cases only (rehearsal)")
    return _main(p.parse_args(argv))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
