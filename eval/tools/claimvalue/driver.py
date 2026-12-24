"""Lane CV — the CLONE DRIVER (PLAN rev 1.2 §B.1). One in-process production ``run_ask`` per (question, arm), QUESTION-MAJOR
with arms interleaved, on a CLONE only (run_ask persists a trace and an answer: km is refused by DSN and by
``current_database()``). Width k = resolve_fanout_width over the four aliases run_ask crosses (logged with the peak
in-flight count; OI-390). Every arm is a FULL pin set (claimvalue.arms); the seams (claimvalue.seams) patch the bindings
run_ask calls. One LEG per invocation (a list of qids); the runline brackets every leg with the session-115 serve guard.

Output (text-bearing, under ``<run-root>/local-only/``): ``answers.jsonl`` — per unit the delivered markdown, the
``cv_blocks`` (every offered block with its OWN content: a row's entity / attribute / value / supporting documents / quote),
the callout ``poles``, the executed path, the composer version, ``tensions_rendered``, the seam record (moved counts,
the fitted chunk ids -> ORACLE survival). ``<run-root>/leg-<name>.json`` (committed): counts, shas, fan-out, refusals.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import re
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claimvalue import arms as A  # noqa: E402
from claimvalue import seams as S  # noqa: E402

USER_ID = "eval-s116cv"
FOUR_ALIASES = ("km-embed-text-retrieval", "km-embed-visual-retrieval", "km-rerank", "km-generate")
#: r2 MINOR 6: BOTH callout shapes — the bolded FR-R5 append / prompt template ("> - **v** — src … [[claim:id]]") and the
#: unbolded <tensions> input line a model may copy ("- v — src … [[claim:id]]").
CALLOUT_LINE = re.compile(
    r"^\s*>?\s*-\s*(?:\*\*(?P<bold>.+?)\*\*|(?P<plain>[^\[]+?))\s+—\s.*?\[\[claim:(?P<cid>[^\]\s]+)\]\]"
)
COMPOSER_FLOOR = A.COMPOSER_PINS["max_tokens"]
POST_CHECK_KEEP = (
    "prompt",
    "claim_table",
    "context_fit",
    "context_trimmed",
    "rows_dropped_by_budget",
)
POLE = re.compile(r"\[\[claim:([^\]\s]+)\]\]")

SEAM_OF: dict[str, str] = {name: arm.seam for name, arm in A.ARMS.items()}


# ------------------------------------------------------------------------------------------------ pure helpers


def cv_block(block: Any) -> dict[str, Any]:
    """An offered block with its OWN content (CiteBlockV2 synthesis blocks or v1 CiteBlock point blocks)."""
    kind = str(getattr(block, "kind", "chunk"))
    out: dict[str, Any] = {
        "cite_id": int(block.cite_id),
        "kind": kind,
        "ref_id": str(getattr(block, "ref_id", None) or getattr(block, "chunk_id", "")),
        "title": str(getattr(block, "title", None) or getattr(block, "doc_title", "") or ""),
        "text": getattr(block, "text", None),
    }
    if kind == "claim_row":
        out.update(
            entity=block.entity,
            attribute=block.attribute,
            value=block.value,
            supporting_documents=block.supporting_documents,
            quote=block.text,
            claim_id=block.claim_id,
            advisory=block.advisory,
        )
    return out


def callout_values(markdown: str) -> dict[str, str]:
    """{pole claim id: the value AS RENDERED in the answer's callout line} (the FR-R5 line shape of post_checks)."""
    out: dict[str, str] = {}
    for line in markdown.splitlines():
        m = CALLOUT_LINE.match(line)
        if m:
            out[m.group("cid")] = (m.group("bold") or m.group("plain") or "").strip()
    return out


def pole_records(markdown: str, db: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each resolved pole with its value AS RENDERED (value_source 'rendered') or, when no callout line parses, its
    stored value (value_source 'db')."""
    rendered = callout_values(markdown)
    return [
        {
            **v,
            "value": rendered.get(cid, v["db_value"]),
            "value_source": "rendered" if cid in rendered else "db",
        }
        for cid, v in db.items()
    ]


def post_check_stamps(pc: Mapping[str, Any] | None) -> dict[str, Any]:
    pc = pc or {}
    return {k: pc[k] for k in POST_CHECK_KEEP if k in pc} | {"keys": sorted(pc)}


def instrument_client(client: Any) -> Any:
    """r2 MAJOR 1: wrap the INNER LLMClient's two attempt-cycle methods so the asking thread records every generate
    attempt's (max_tokens, finish_reason) — generate() reaches generate_verbose, generate_stream reaches _stream_chat
    (src/km/common/llm.py). Instance attributes: the class and every other client are untouched."""
    gv, sc = client.generate_verbose, client._stream_chat

    def generate_verbose(messages, **kw):
        out = gv(messages, **kw)
        S.record_generation(kw.get("max_tokens", 1024), out[1])
        return out

    def _stream_chat(messages, **kw):
        out = sc(messages, **kw)
        S.record_generation(kw["max_tokens"], out[1])
        return out

    client.generate_verbose = generate_verbose
    client._stream_chat = _stream_chat
    return client


def kg_only_ids(stage_arms: Mapping[str, Sequence[Mapping[str, Any]]]) -> set[str]:
    """Chunk ids whose ONLY pool source is the kg arm (the trace's ``stages.arms``, src/km/retrieval/trace.py)."""
    seen: dict[str, set[str]] = {}
    for arm, cands in stage_arms.items():
        for c in cands:
            seen.setdefault(str(c["chunk_id"]), set()).add(arm)
    return {cid for cid, arms in seen.items() if arms == {"kg"}}


def selected_chunk_ids(selected: Sequence[Mapping[str, Any]]) -> list[str]:
    """The trace's ``selected`` holds chunk rows AND non-chunk rows (a synthesis page entry has no ``chunk_id`` — the pilot's
    first leg died on it); only chunk rows count for kg reach."""
    return [str(x["chunk_id"]) for x in selected if x.get("chunk_id")]


def cited_chunk_ids(markdown: str, blocks: Sequence[Mapping[str, Any]]) -> set[str]:
    """Chunk ids behind every cited chunk OR claim_row block. A claim_row block's ref_id is the fact row's PROVENANCE
    chunk (src/km/retrieval/composer.py), so ``kg_only & cited_chunk_ids`` (the recorded ``kg_only_cited``) also counts
    I1 fact rows — a DIAGNOSTIC only, never the I3 exposure predicate (A1-R2, Fable r1 MAJOR-1)."""
    by = {int(b["cite_id"]): b for b in blocks}
    return {
        str(by[int(n)]["ref_id"])
        for n in re.findall(r"\[(\d+)\]", markdown)
        if int(n) in by and by[int(n)]["kind"] in ("chunk", "claim_row")
    }


def cited_passage_chunk_ids(markdown: str, blocks: Sequence[Mapping[str, Any]]) -> set[str]:
    """Chunk ids of cited PASSAGES only (block kind "chunk" — the composer's chunk blocks are a subset of result.selected). The I3
    exposure predicate PREREG-cv §2 names — "the KG-ON answer cites a kg-only chunk" — is ``kg_only & this`` (A1-R2)."""
    by = {int(b["cite_id"]): b for b in blocks}
    return {
        str(by[int(n)]["ref_id"])
        for n in re.findall(r"\[(\d+)\]", markdown)
        if int(n) in by and by[int(n)]["kind"] == "chunk"
    }


def oracle_survived(offered: Sequence[str], fitted: Sequence[str]) -> bool | None:
    return None if not offered else set(offered) <= set(fitted)


def executed_path(citations: Sequence[Any]) -> str:
    """Synthesis ships the fused CiteBlockV2 list (with a ``kind``); the point path ships v1 CiteBlocks."""
    return "synthesis" if any(hasattr(b, "kind") for b in citations) else "point"


def question_major(qids: Sequence[str], arms: Sequence[str]) -> list[tuple[str, str]]:
    return [(q, a) for q in qids for a in arms]


def arms_for_clone(arms: Sequence[str], clone: str) -> list[str]:
    bad = [a for a in arms if A.ARMS[a].clone != clone]
    if bad:
        raise A.Unpinned(f"arms {bad} do not run on clone '{clone}'")
    return list(arms)


# ------------------------------------------------------------------------------------------------ live


def prepass(
    q: Mapping[str, Any], *, engine: Any, toml: Mapping[str, Any], llm: Any, universe: Sequence[str]
) -> S.Prep:  # pragma: no cover
    """READ ONLY per question: the frozen keyword draw, the fact spans' holding chunks (ORACLE / BEST-1), KG-KW randoms,
    PAGES-KW donors, TENS-KW donor pole values."""
    from collections import Counter

    from sqlalchemy import text

    import km.retrieval.keyword_llm as kl
    from km.retrieval.keyword_langs import resolve_keyword_plan
    from km.retrieval.qlang import detect_query_language, normalize_query

    qid = str(q["qid"])
    nq, qlang = normalize_query(q["question"]), detect_query_language(q["question"])
    draw = kl.start_keyword_llm(llm, toml, nq, qlang, resolve_keyword_plan(toml)).collect()
    spans = [
        (s["doc_sha256"], int(s["char_start"]), int(s["char_end"]))
        for f in q["facts"]
        for s in f["sources"]
    ]
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        per_fact: list[set[str]] = []
        for f in q["facts"]:
            hold: set[str] = set()
            for s in f["sources"]:
                rows = conn.execute(
                    text(
                        "SELECT c.chunk_id::text FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
                        " WHERE d.sha256 = :sha AND c.retrievable AND NOT c.graphic_dropped"
                        " AND c.char_start <= :a AND c.char_end >= :b LIMIT 5"
                    ),
                    {"sha": s["doc_sha256"], "a": int(s["char_start"]), "b": int(s["char_end"])},
                ).all()
                hold |= {r[0] for r in rows}
            per_fact.append(hold)
        donors = conn.execute(
            text(
                "SELECT p.page_id::text, p.entity_id::text, e.canonical_name, pr.markdown FROM km.pages p"
                " JOIN km.page_revisions pr ON pr.page_id = p.page_id AND pr.rev = p.current_rev"
                " JOIN km.entities e ON e.entity_id = p.entity_id AND e.status <> 'merged'"
                " WHERE p.kind = 'entity' AND p.current_rev >= 1 ORDER BY md5(p.page_id::text || :q) LIMIT 20"
            ),
            {"q": qid},
        ).all()
        poles = conn.execute(
            text(
                "SELECT t.ttype::text, c.value_raw FROM km.tensions t JOIN km.claims c ON c.claim_id = t.pole_claims[1]"
                " WHERE t.status = 'open' ORDER BY md5(t.tension_id::text || :q) LIMIT 60"
            ),
            {"q": qid},
        ).all()
        conn.rollback()
    counts = Counter(c for hold in per_fact for c in hold)
    oracle = tuple(sorted({c for hold in per_fact for c in hold}))
    best = max(sorted(counts), key=lambda c: counts[c]) if counts else None
    excl = set(oracle)
    kgrand = (
        tuple(S.rng("kgrand", qid).sample([u for u in universe if u not in excl], 20))
        if universe
        else ()
    )
    _ = spans
    return S.Prep(
        qid=qid,
        draw=draw,
        oracle_chunks=oracle,
        best_chunk=best,
        kgrand=kgrand,
        donor_pages=tuple(S.DonorPage(*r) for r in donors),
        donor_pole_values=tuple((r[0], r[1]) for r in poles if r[1]),
    )


def read_trace_arms(engine: Any, trace_id: str) -> dict[str, Any]:  # pragma: no cover
    from sqlalchemy import text

    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        row = conn.execute(
            text(
                "SELECT stages->'arms', selected FROM km.retrieval_traces WHERE trace_id = CAST(:t AS uuid)"
            ),
            {"t": trace_id},
        ).one()
        conn.rollback()
    return {"arms": row[0] or {}, "selected": selected_chunk_ids(row[1] or [])}


def read_poles(
    engine: Any, claim_ids: Sequence[str]
) -> dict[str, dict[str, Any]]:  # pragma: no cover
    from sqlalchemy import text

    if not claim_ids:
        return {}
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        rows = conn.execute(
            text(
                "SELECT c.claim_id, c.value_raw, c.quote, COALESCE(NULLIF(d.meta->>'title', ''), d.filename)"
                " FROM km.claims c JOIN km.documents d USING (doc_id) WHERE c.claim_id = ANY(:ids) LIMIT 500"
            ),
            {"ids": list(claim_ids)},
        ).all()
        conn.rollback()
    return {
        r[0]: {"claim_id": r[0], "db_value": r[1], "quote": r[2], "source_title": r[3]}
        for r in rows
    }


def cmd_run(
    a: argparse.Namespace,
) -> int:  # pragma: no cover - live (the stub dry run + the pilot are its executions)
    import kg_useful as ku
    from oi341_pool_build import eligible_chunk_ids
    from rp_capture import _seeded_config, config_parity
    from sqlalchemy import text
    from surge.driver import read_adjudicate_timer, read_adjudication_enabled

    from km.common.config import cfg_value, load_config
    from km.common.db import get_engine
    from km.common.llm import LLMClient
    from km.evalx.adapters_live_claims import _NoCacheLLM
    from km.evalx.adapters_live_retrieval import resolve_fanout_width
    from km.retrieval.ask import run_ask

    run_root = Path(a.run_root)
    lo = run_root / "local-only"
    lo.mkdir(parents=True, exist_ok=True)
    out_path = lo / "answers.jsonl"
    dsn = os.environ.get("KM_DATABASE_URL", "")
    if dsn.rstrip("/").rsplit("/", 1)[-1].split("?")[0] in ("km", "km_test", ""):
        raise A.Unpinned(
            "refusing a DSN naming `km` / `km_test` (or none): run_ask persists traces and answers"
        )
    cfg = load_config(toml_path=Path(a.toml))
    toml = cfg.toml
    A.refuse_unpinned(toml)
    arms = arms_for_clone(a.arms.split(","), a.clone)
    if not a.expect_db.endswith("_" + a.clone):
        raise A.Unpinned(
            f"--expect-db {a.expect_db!r} is not a clone of kind '{a.clone}' (*_{a.clone})"
        )
    engine = get_engine("api")
    with engine.connect() as conn:
        current_db = str(conn.execute(text("SELECT current_database()")).scalar())
        conn.execute(text("SET TRANSACTION READ ONLY"))
        universe = eligible_chunk_ids(conn)
        conn.rollback()
    inner = _NoCacheLLM(instrument_client(LLMClient()))
    llm = ku.OneItemLLM(inner)
    phase = str(os.environ.get("KM_SYSTEM_PHASE") or cfg_value(toml, "system.phase", "ingestion"))
    ku.refuse_preconditions(
        dsn=os.environ.get("KM_DATABASE_URL", ""),
        expect_db=a.expect_db,
        engine_db=str(engine.url.database),
        current_db=current_db,
        adjudication_enabled=read_adjudication_enabled(cfg),
        timer_state=read_adjudicate_timer(),
        parity_all_equal=bool(
            config_parity(toml, _seeded_config(engine, a.expect_db))["all_equal"]
        ),
        phase=phase,
        universe_n=len(universe),
        expect_universe=len(universe),
        llm_wrapper_name=type(inner).__name__,
    )
    k, caps, dmode = resolve_fanout_width(list(FOUR_ALIASES), dict(toml), a.fanout_k)
    pack = {
        str(q["qid"]): q
        for q in (json.loads(x) for x in Path(a.pack).read_text().splitlines() if x.strip())
    }
    qids = [q for q in a.qids.split(",") if q] if a.qids else sorted(pack)
    done: set[tuple[str, str]] = set()
    if out_path.exists():
        done = {(r["qid"], r["arm"]) for r in map(json.loads, out_path.read_text().splitlines())}
    log = (run_root / f"leg-{a.leg}.log").open("a", encoding="utf-8")
    lock = threading.RLock()
    infl = {"now": 0, "peak": 0}
    errors: list[dict[str, Any]] = []

    def say(msg: str) -> None:
        with lock:
            log.write(f"{datetime.now(UTC).isoformat()} {msg}\n")
            log.flush()

    started = datetime.now(UTC).isoformat()
    say(
        f"start leg={a.leg} clone={a.clone} db={current_db} k={k} caps={caps} dispatcher={dmode} arms={arms} q={len(qids)}"
    )
    with ThreadPoolExecutor(max_workers=k) as ex:
        preps = dict(
            zip(
                qids,
                ex.map(
                    lambda q: prepass(
                        pack[q], engine=engine, toml=toml, llm=llm, universe=universe
                    ),
                    qids,
                ),
                strict=True,
            )
        )
    inst = S.install()

    def one(job: tuple[str, str]) -> None:
        qid, arm = job
        with lock:
            infl["now"] += 1
            infl["peak"] = max(infl["peak"], infl["now"])
            say(f"ask {qid} {arm} in_flight={infl['now']}")
        t1 = time.perf_counter()
        try:
            acfg = dataclasses.replace(cfg, toml=A.arm_toml(toml, arm))
            with S.ask_context(SEAM_OF[arm], preps[qid]) as rec:
                oc = run_ask(engine, acfg, llm, query=pack[qid]["question"], user_id=USER_ID)
            cites = list(oc.citations)
            db = read_poles(engine, sorted(set(POLE.findall(oc.markdown))))
            poles = pole_records(oc.markdown, db)
            finish, truncated = S.shipped_finish(rec.gen_calls, COMPOSER_FLOOR)
            blocks = [cv_block(b) for b in cites]
            tr = read_trace_arms(engine, str(oc.trace_id))
            kg_only = kg_only_ids(tr["arms"])
            row = {
                "qid": qid,
                "arm": arm,
                "clone": a.clone,
                "leg": a.leg,
                "trace_id": str(oc.trace_id),
                "answer_id": str(oc.answer_id),
                "status": oc.status,
                "markdown": oc.markdown,
                "composer_version": oc.composer_version,
                "path": executed_path(cites),
                "tensions_rendered": [str(t) for t in oc.tensions_rendered],
                "callouts": len(oc.tensions_rendered),
                "cv_blocks": blocks,
                "poles": poles,
                "kg_only_selected": len(kg_only & set(tr["selected"])),
                "kg_only_cited": len(kg_only & cited_chunk_ids(oc.markdown, blocks)),  # diagnostic
                "kg_only_passage_cited": len(
                    kg_only & cited_passage_chunk_ids(oc.markdown, blocks)
                ),  # the I3 exposure predicate (A1-R2)
                "seam": {
                    "name": SEAM_OF[arm],
                    "calls": rec.seam_calls,
                    "moved": rec.seam_moved,
                    "fit_kind": rec.fit_kind,
                },
                "oracle_survived": oracle_survived(rec.oracle_offered, rec.fitted_chunk_ids),
                "warnings": [w.get("kind") or w.get("class") for w in oc.warnings],
                "wall_ms": round((time.perf_counter() - t1) * 1000.0, 1),
                "finish_reason": finish,
                "truncated": truncated,
                "gen_calls": rec.gen_calls,
                "post_check": post_check_stamps(oc.post_check),
            }
            with lock, out_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, default=str, sort_keys=True) + "\n")
        except Exception as exc:  # noqa: BLE001 — recorded per unit; the leg reports it
            import traceback

            err = {
                "qid": qid,
                "arm": arm,
                "error": f"{type(exc).__name__}: {exc}"[:300],
                "where": traceback.format_exc()[-1500:],
            }
            with lock:
                errors.append(err)
                with (lo / "errors.jsonl").open(
                    "a", encoding="utf-8"
                ) as ef:  # durable if the leg is killed
                    ef.write(json.dumps(err, sort_keys=True) + "\n")
            say(f"ERROR {qid} {arm} {type(exc).__name__}")
        finally:
            with lock:
                infl["now"] -= 1

    jobs = [j for j in question_major(qids, arms) if j not in done]
    try:
        with ThreadPoolExecutor(max_workers=k) as ex:
            list(ex.map(one, jobs))
    finally:
        S.uninstall(inst)
    report = {
        "leg": a.leg,
        "clone": a.clone,
        "current_database": current_db,
        "started_utc": started,
        "ended_utc": datetime.now(UTC).isoformat(),
        "arms": arms,
        "questions": len(qids),
        "jobs": len(jobs),
        "errors": errors,
        "fanout": {"k": k, "caps": caps, "dispatcher_mode": dmode, "peak_in_flight": infl["peak"]},
        "llm_calls": dict(llm.counts),
        "km_toml_sha256": hashlib.sha256(Path(a.toml).read_bytes()).hexdigest(),
        "pack_sha256": hashlib.sha256(Path(a.pack).read_bytes()).hexdigest(),
        "driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "seams_sha256": hashlib.sha256(Path(S.__file__).read_bytes()).hexdigest(),
        "keyword_draw": "FROZEN per question (one production draw in the prepass) — a stated deviation from production",
        "fanout_note": "k is bound by km-rerank's cap; km-generate (cap 12) is under-driven by design (r1 NIT 2)",
    }
    (run_root / f"leg-{a.leg}.json").write_text(
        json.dumps(report, indent=1, sort_keys=True, default=str) + "\n"
    )
    say(f"end jobs={len(jobs)} errors={len(errors)} peak_in_flight={infl['peak']}")
    log.close()
    return 0 if not errors else 3


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI
    p = argparse.ArgumentParser(prog="claimvalue.driver")
    p.add_argument("--run-root", required=True)
    p.add_argument(
        "--pack",
        required=True,
        help="local-only JSONL: one question per line (qid, question, facts[])",
    )
    p.add_argument("--toml", required=True)
    p.add_argument("--expect-db", required=True)
    p.add_argument("--clone", choices=("a", "t"), required=True)
    p.add_argument("--arms", required=True)
    p.add_argument("--leg", required=True)
    p.add_argument("--qids", default="")
    p.add_argument("--fanout-k", type=int, default=None)
    a = p.parse_args(argv)
    if "local-only" not in Path(a.pack).parts:
        print("claimvalue.driver: REFUSED: --pack must be under local-only/", file=sys.stderr)
        return 4
    try:
        return cmd_run(a)
    except (A.Unpinned, RuntimeError) as exc:
        print(f"claimvalue.driver: REFUSED: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
