"""Session 114 lane L-KG — the CLONE DRIVER for R-113-3's second evaluation (PLAN rev 1 row 1 + the Fable r1 folds).

"how much additional USEFUL information that makes it into the final answer is sourced to this method versus the knowledge
graph search" (owner, R-113-3). REPORT-ONLY: no verdict, no bar, no ``km.strata_gates`` row, no lever.

One in-process PRODUCTION ``run_ask`` per (question, arm) on a CLONE of km (run_ask persists km.retrieval_traces /
km.answers / degradations, so ``km`` is refused twice: the DSN string and the server's ``current_database()``). The arm is a
``Config`` whose toml is km.toml deep-copied with the arm's ``[retrieval.redesign]`` overlay — km.toml is never edited.

Arms (all ``union_quotas`` 75/20/10 except S; PLAN §1 ROW 1, fold 2 adds ULN):
  S     shipped (rrf_truncate, LLMK@5, kg off) — production reference; attribution there = fused VOTES
  UL    union, LLMK@5, kg 0
  UG    union, keyword slot quota 0 (keyword_mode "today": no keyword model call), kg 20
  ULG   union, LLMK@5, kg 20 — "both", the primary attribution arm
  ULG2  ULG again (same frozen keywords) — the answer-level null (composer resampling)
  URG   union, KWRand@5 in the keyword slot, kg 20                 — keyword-slot reader-mechanism known-worse
  ULR   union, LLMK@5, KGRand@20 (real kg matches kept)            — kg-slot reader-mechanism known-worse
  ULN   union, LLMK@5, kg slot = dense_text ranks 76-95 (real kg matches kept) — the NEAR-MISS known-worse
        (fold 2): "is the knowledge graph better than simply a deeper dense read?"

SEAMS (module attributes the production path resolves AT CALL TIME; installed ONCE, dispatched per THREAD so concurrent asks
on different arms never see each other's patch; a thread with no context runs production unchanged):
  km.retrieval.keyword_llm.start_keyword_llm   (imported inside run_point_path) -> the question's ONE frozen draw
  km.retrieval.keyword_llm.run_keyword_llm_arm (imported inside run_point_path) -> KWRand@5 on URG
  km.retrieval.hybrid.run_kg_arm               (module-level name, called by run_point_path) -> KGRand@20 / near-miss
Random draws exclude every chunk the question's REAL arms hold (NIT 11) and are seeded sha256(tag|qid).

Refusals BEFORE the first ask (fold 7): DSN names km; get_engine().url.database != --expect-db; current_database() on the
run_ask engine != --expect-db; the standing adjudication stage on; km.config / km.toml divergence on the retrieval keys the
instruments read; phase != retrieval; the clone's eligible universe != --expect-universe (p05 universe_n); no cache-busting
wrapper. Every embed is ONE item (a raising wrapper, rule 23). k = resolve_fanout_width over the four aliases run_ask crosses.

Output: ``<run-root>/local-only/answers.jsonl`` (text-bearing: markdown + need-free cite map + cited chunk metadata) and
``<run-root>/run.json`` (counts, shas, fan-out, peak in-flight, refusal readings, the canary rule — committed).
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import hashlib
import json
import os
import random
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

KWRAND_N = 5
KGRAND_N = 20
NEAR_RANKS = (76, 95)
KG_QUOTA = 20
UNION = {"pool_mode": "union_quotas"}
USER_ID = "eval-s114kg"
FOUR_ALIASES = ("km-embed-text-retrieval", "km-embed-visual-retrieval", "km-rerank", "km-generate")

#: the U2 canary rule (Fable r1 MAJOR 1) — recorded verbatim in every run log and applied by kg_useful_read.u2_kit
CANARY_RULE = (
    "a U2 canary sentence is drawn ONLY from an answer to a question with a DIFFERENT need_id AND a different document "
    "family (lane L-TX's map when merged; until then a different seed document) — a sibling-need or same-family "
    "canary may legitimately answer the need"
)


@dataclass(frozen=True)
class Arm:
    name: str
    overlay: Mapping[str, Any]
    seam: str | None = None  # None | "kwrand" | "kgrand" | "near"


ARMS: dict[str, Arm] = {
    a.name: a
    for a in (
        Arm("S", {}),
        Arm("UL", {**UNION, "pool_quota_kg": 0}),
        Arm(
            "UG", {**UNION, "pool_quota_fts": 0, "pool_quota_kg": KG_QUOTA, "keyword_mode": "today"}
        ),
        Arm("ULG", {**UNION, "pool_quota_kg": KG_QUOTA}),
        Arm("ULG2", {**UNION, "pool_quota_kg": KG_QUOTA}),
        Arm("URG", {**UNION, "pool_quota_kg": KG_QUOTA}, seam="kwrand"),
        Arm("ULR", {**UNION, "pool_quota_kg": KG_QUOTA}, seam="kgrand"),
        Arm("ULN", {**UNION, "pool_quota_kg": KG_QUOTA}, seam="near"),
    )
}


class Refused(RuntimeError):
    """A precondition the driver refuses to run under (exit 4)."""


def arm_toml(toml: Mapping[str, Any], arm: str) -> dict[str, Any]:
    """km.toml deep-copied with ONLY the arm's [retrieval.redesign] overlay laid over (km.toml is never edited)."""
    t = copy.deepcopy(dict(toml))
    t.setdefault("retrieval", {}).setdefault("redesign", {}).update(ARMS[arm].overlay)
    return t


def rng(qid: str, tag: str) -> random.Random:
    return random.Random(int(hashlib.sha256(f"{tag}|{qid}".encode()).hexdigest()[:16], 16))


def random_ids(qid: str, tag: str, universe: list[str], exclude: set[str], n: int) -> list[str]:
    """n seeded random eligible chunk ids, none in ``exclude`` (the question's REAL arms) — deterministic per (tag, qid)."""
    pool = [c for c in universe if c not in exclude]
    return rng(qid, tag).sample(pool, min(n, len(pool)))


def as_arm(ids: list[str]) -> list[Any]:
    from km.retrieval.types import ArmCandidate

    return [
        ArmCandidate(chunk_id=uuid.UUID(c), score=float(len(ids) - i), rank=i + 1)
        for i, c in enumerate(ids)
    ]


# ---------------------------------------------------------------------------------------------------- per-question prep


@dataclass
class Prep:
    """What one question's asks need from the prepass: its frozen keyword draw and its seam arms."""

    qid: str
    draw: Any  # km.retrieval.keyword_llm.KeywordDraw
    kwrand: list[str]
    kgrand: list[str]
    near: list[str]
    real_ids: set[str] = field(default_factory=set)


# ----------------------------------------------------------------------------------------------------------- the seams

_CTX = threading.local()


class FrozenJob:
    """Stands in for KeywordLLMJob: returns the question's ONE captured draw (every LLMK arm, identical keywords)."""

    def __init__(self, draw: Any) -> None:
        self._draw = draw

    def collect(self) -> Any:
        return self._draw

    def cancel(self) -> None:
        return None


@dataclass
class Seams:
    """The three call-time patches, dispatched on the calling thread's (arm, prep). Installed once per process."""

    orig_start: Callable[..., Any]
    orig_run_kw: Callable[..., Any]
    orig_kg: Callable[..., Any]
    calls: dict[str, int] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    #: the three module attributes as found at install — restored by uninstall_seams whatever orig_* became
    restore: tuple[Any, ...] = ()

    def _count(self, key: str) -> None:
        with self.lock:
            self.calls[key] = self.calls.get(key, 0) + 1

    def start_keyword_llm(self, llm, cfg, nq, qlang, plan):
        prep: Prep | None = getattr(_CTX, "prep", None)
        if prep is None:
            return self.orig_start(llm, cfg, nq, qlang, plan)
        self._count("frozen_draw")
        return FrozenJob(prep.draw)

    def run_keyword_llm_arm(self, conn, draw, qlang, plan, today):
        prep: Prep | None = getattr(_CTX, "prep", None)
        arm: str | None = getattr(_CTX, "arm", None)
        if prep is None or arm is None or ARMS[arm].seam != "kwrand":
            return self.orig_run_kw(conn, draw, qlang, plan, today)
        self._count("kwrand")
        rec = {"kwrand": True, "fallback": None, "top_k": plan.llm_top_k, "n": len(prep.kwrand)}
        return as_arm(prep.kwrand), rec

    def run_kg_arm(self, conn, queries, qvec, params, **kw):
        res = self.orig_kg(conn, queries, qvec, params, **kw)
        prep: Prep | None = getattr(_CTX, "prep", None)
        arm: str | None = getattr(_CTX, "arm", None)
        if prep is None or arm is None or ARMS[arm].seam not in ("kgrand", "near"):
            return res
        seam = ARMS[arm].seam
        self._count(str(seam))
        ids = prep.kgrand if seam == "kgrand" else prep.near
        # the REAL matches stay (the router input is ULG's); only the pool route's candidates are replaced
        return dataclasses.replace(res, candidates=as_arm(ids), hits=())


def install_seams() -> Seams:
    import km.retrieval.hybrid as hybrid
    import km.retrieval.keyword_llm as kl

    s = Seams(kl.start_keyword_llm, kl.run_keyword_llm_arm, hybrid.run_kg_arm)
    s.restore = (kl.start_keyword_llm, kl.run_keyword_llm_arm, hybrid.run_kg_arm)
    kl.start_keyword_llm = s.start_keyword_llm
    kl.run_keyword_llm_arm = s.run_keyword_llm_arm
    hybrid.run_kg_arm = s.run_kg_arm
    return s


def uninstall_seams(s: Seams) -> None:
    import km.retrieval.hybrid as hybrid
    import km.retrieval.keyword_llm as kl

    kl.start_keyword_llm, kl.run_keyword_llm_arm, hybrid.run_kg_arm = s.restore


class ask_context:  # noqa: N801 — a context manager used as a statement
    """Binds (arm, prep) to the CURRENT thread for the duration of one ask."""

    def __init__(self, arm: str, prep: Prep) -> None:
        self.arm, self.prep = arm, prep

    def __enter__(self) -> None:
        _CTX.arm, _CTX.prep = self.arm, self.prep

    def __exit__(self, *exc: object) -> None:
        _CTX.arm, _CTX.prep = None, None


# ------------------------------------------------------------------------------------------------ wrappers + records


class OneItemLLM:
    """Refuses a multi-item embed (rule 23) and counts calls; everything else passes to the cache-busted client."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.counts: dict[str, int] = {}
        self._lock = threading.Lock()

    def _count(self, k: str) -> None:
        with self._lock:
            self.counts[k] = self.counts.get(k, 0) + 1

    def embed_texts(self, texts, **kw):
        if len(texts) != 1:
            raise Refused(f"multi-item embed refused ({len(texts)} items; rule 23)")
        self._count("embed")
        return self._inner.embed_texts(texts, **kw)

    def generate(self, *a, **kw):
        self._count("generate")  # _NoCacheLLM.generate forces cache: no-cache
        return self._inner.generate(*a, **kw)

    def generate_stream(self, *a, **kw):
        self._count(
            "generate_stream"
        )  # the client sends cache: no-cache itself (llm.generate_stream)
        return self._inner.generate_stream(*a, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def cite_map(citations: list[Any]) -> list[dict[str, Any]]:
    """outcome.citations -> [{cite_id, kind, ref_id}] — CiteBlockV2 (synthesis, pages first) OR v1 CiteBlock (point path,
    NIT 12: chunk-only, numbered 1..C). The ONLY faithful [n] map (PLAN P-A)."""
    out = []
    for b in citations:
        if hasattr(b, "kind") and hasattr(b, "ref_id"):
            out.append({"cite_id": int(b.cite_id), "kind": str(b.kind), "ref_id": str(b.ref_id)})
        else:
            out.append({"cite_id": int(b.cite_id), "kind": "chunk", "ref_id": str(b.chunk_id)})
    return out


def refuse_preconditions(
    *,
    dsn: str,
    expect_db: str,
    engine_db: str,
    current_db: str,
    adjudication_enabled: bool,
    timer_state: str,
    parity_all_equal: bool,
    phase: str,
    universe_n: int,
    expect_universe: int,
    llm_wrapper_name: str,
) -> None:
    """Every refusal of fold 7 + the surge driver's standing-stage refusal, in one pure function (tested)."""
    if dsn.rstrip("/").rsplit("/", 1)[-1].split("?")[0] == "km":
        raise Refused("refusing a DSN naming database `km`: run_ask persists traces and answers")
    if engine_db != expect_db:
        raise Refused(f"get_engine().url.database {engine_db!r} != --expect-db {expect_db!r}")
    if current_db != expect_db or current_db == "km":
        raise Refused(f"current_database() {current_db!r} != --expect-db {expect_db!r}")
    if adjudication_enabled or timer_state == "active":
        raise Refused(
            f"standing adjudication stage ON (enabled={adjudication_enabled}, timer={timer_state!r})"
        )
    if not parity_all_equal:
        raise Refused("km.config / km.toml diverge on the retrieval keys the instruments read")
    if phase != "retrieval":
        raise Refused(f"[system].phase {phase!r} != 'retrieval'")
    if universe_n != expect_universe:
        raise Refused(
            f"eligible universe {universe_n} != --expect-universe {expect_universe} (not p05's corpus)"
        )
    if llm_wrapper_name != "_NoCacheLLM":
        raise Refused("refusing to call the gateway without cache busting (OI-57)")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _read_jsonl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


# ----------------------------------------------------------------------------------------------------------- the run


def prepass(
    q: Mapping[str, Any], *, engine, toml, llm, universe: list[str]
) -> Prep:  # pragma: no cover - live
    """ONE snapshot per question through the production arm functions: the frozen keyword draw, the real arms (for the
    random draws' exclusion) and dense_text ranks 76-95 (the near-miss slot). READ ONLY in the SQL (asserted)."""
    from dataclasses import replace

    from sqlalchemy import text

    import km.retrieval.hybrid as hybrid
    import km.retrieval.keyword_llm as kl
    from km.common.config import embed_visual_model
    from km.ingest.embed import visual_dim
    from km.retrieval.hybrid import dense_text_arm, dense_visual_arm, fts_arm, set_retrieval_session
    from km.retrieval.keyword_langs import resolve_keyword_plan
    from km.retrieval.kg_match import DEFAULT_PARAMS
    from km.retrieval.qlang import detect_query_language, normalize_query

    nq, qlang = normalize_query(q["query"]), detect_query_language(q["query"])
    plan = resolve_keyword_plan(toml)
    draw = kl.start_keyword_llm(
        llm, toml, nq, qlang, plan
    ).collect()  # no ctx on this thread -> production
    qv_t = llm.embed_texts([nq])[0]
    qv_v = llm.embed_texts([nq], model=embed_visual_model(toml), dimensions=visual_dim(toml))[0]
    with engine.connect() as raw:
        conn = raw.execution_options(isolation_level="REPEATABLE READ")
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        assert (
            conn.execute(text("SELECT current_setting('transaction_read_only')")).scalar() == "on"
        )
        set_retrieval_session(conn, toml)
        dt = dense_text_arm(conn, toml, qv_t)
        dv = dense_visual_arm(conn, toml, qv_v)
        today = fts_arm(conn, toml, nq, qlang=qlang)
        llmk, _rec = kl.run_keyword_llm_arm(conn, draw, qlang, plan, lambda: today)
        kg = hybrid.run_kg_arm(conn, [nq], qv_t, replace(DEFAULT_PARAMS, quota=KG_QUOTA))
        conn.rollback()
    real = {str(c.chunk_id) for a in (dt, dv, today, llmk, kg.candidates) for c in a}
    dt_sorted = sorted(dt, key=lambda c: c.rank)
    near = [str(c.chunk_id) for c in dt_sorted[NEAR_RANKS[0] - 1 : NEAR_RANKS[1]]]
    qid = str(q["qid"])
    kwr = random_ids(qid, "kwrand", universe, real, KWRAND_N)
    kgr = random_ids(qid, "kgrand", universe, real | set(kwr), KGRAND_N)
    return Prep(qid=qid, draw=draw, kwrand=kwr, kgrand=kgr, near=near, real_ids=real)


def read_back(
    engine, trace_id: str, chunk_ids: list[str], sha_to_path: Mapping[str, str]
) -> dict[str, Any]:  # pragma: no cover - live
    """The persisted trace row + the cited chunks' provenance, READ ONLY from the clone."""
    from sqlalchemy import bindparam, text

    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        t = conn.execute(
            text(
                "SELECT stages, selected, router FROM km.retrieval_traces WHERE trace_id = CAST(:t AS uuid)"
            ),
            {"t": trace_id},
        ).one()
        rows = []
        if chunk_ids:
            rows = (
                conn.execute(
                    text(
                        "SELECT c.chunk_id, c.doc_id, c.char_start, c.char_end, c.language, d.sha256,"
                        " d.language AS doc_language FROM km.chunks c JOIN km.documents d USING (doc_id)"
                        " WHERE c.chunk_id IN :ids"
                    ).bindparams(bindparam("ids", expanding=True)),
                    {"ids": chunk_ids},
                )
                .mappings()
                .all()
            )
        conn.rollback()
    chunks = {
        str(r["chunk_id"]): {
            "doc": sha_to_path.get(str(r["sha256"])),
            "sha256": str(r["sha256"]),
            "doc_id": str(r["doc_id"]),
            "char_start": int(r["char_start"]),
            "char_end": int(r["char_end"]),
            "language": r["language"],
            "doc_language": r["doc_language"],
        }
        for r in rows
    }
    return {"stages": t.stages, "selected": t.selected, "router": t.router, "chunks": chunks}


def cmd_run(
    args: argparse.Namespace,
) -> int:  # pragma: no cover - live (rehearsal + run are the executed dry runs)
    from oi341_pool_build import eligible_chunk_ids
    from rp_capture import _seeded_config, config_parity
    from sqlalchemy import text
    from surge.driver import read_adjudicate_timer, read_adjudication_enabled

    from km.common.config import load_config
    from km.common.db import get_engine
    from km.common.llm import LLMClient
    from km.evalx.adapters_live_claims import _NoCacheLLM
    from km.evalx.adapters_live_retrieval import resolve_fanout_width
    from km.retrieval.ask import run_ask

    run_root = Path(args.run_root)
    lo = run_root / "local-only"
    lo.mkdir(parents=True, exist_ok=True)
    out_path = lo / "answers.jsonl"
    dsn = os.environ.get("KM_DATABASE_URL", "")
    cfg = load_config(toml_path=Path(args.toml))
    toml = cfg.toml
    engine = get_engine("api")
    with engine.connect() as conn:
        current_db = str(conn.execute(text("SELECT current_database()")).scalar())
        conn.rollback()
    inner = _NoCacheLLM(LLMClient())
    llm = OneItemLLM(inner)
    parity = config_parity(toml, _seeded_config(engine, args.expect_db))
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        universe = eligible_chunk_ids(conn)
        conn.rollback()
    from km.common.config import cfg_value

    phase = str(os.environ.get("KM_SYSTEM_PHASE") or cfg_value(toml, "system.phase", "ingestion"))
    adj, timer = read_adjudication_enabled(cfg), read_adjudicate_timer()
    refuse_preconditions(
        dsn=dsn,
        expect_db=args.expect_db,
        engine_db=str(engine.url.database),
        current_db=current_db,
        adjudication_enabled=adj,
        timer_state=timer,
        parity_all_equal=bool(parity["all_equal"]),
        phase=phase,
        universe_n=len(universe),
        expect_universe=args.expect_universe,
        llm_wrapper_name=type(inner).__name__,
    )
    k, caps, dmode = resolve_fanout_width(list(FOUR_ALIASES), dict(toml), args.fanout_k)
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    sha_to_path = {e["sha256"]: e.get("path") for e in manifest.get("files", []) if e.get("sha256")}
    queries: list[dict[str, Any]] = []
    for qp in args.queries:
        for r in _read_jsonl(Path(qp)):
            r["qset"] = Path(qp).stem
            queries.append(r)
    if args.qids:
        keep = set(args.qids.split(","))
        queries = [q for q in queries if str(q["qid"]) in keep]
    arms = args.arms.split(",") if args.arms else list(ARMS)
    unknown = [a for a in arms if a not in ARMS]
    if unknown:
        raise Refused(f"unknown arms {unknown}")
    done: set[tuple[str, str]] = set()
    if out_path.exists():
        done = {(r["qid"], r["arm"]) for r in _read_jsonl(out_path)}
    seams = install_seams()
    lock = threading.RLock()  # re-entrant: say() is called while the in-flight counter holds it
    infl = {"now": 0, "peak": 0}
    errors: list[dict[str, Any]] = []
    started = datetime.now(UTC).isoformat()
    t0 = time.time()
    log = open(run_root / "run.log", "a", encoding="utf-8")  # noqa: SIM115 — closed at the end

    def say(msg: str) -> None:
        with lock:
            log.write(f"{datetime.now(UTC).isoformat()} {msg}\n")
            log.flush()

    say(
        f"start k={k} caps={caps} dispatcher={dmode} arms={arms} questions={len(queries)} canary_rule={CANARY_RULE!r}"
    )
    with ThreadPoolExecutor(max_workers=k) as ex:
        preps = dict(
            zip(
                [str(q["qid"]) for q in queries],
                ex.map(
                    lambda q: prepass(q, engine=engine, toml=toml, llm=llm, universe=universe),
                    queries,
                ),
                strict=True,
            )
        )
    say(f"prepass done {len(preps)}")
    jobs = [(q, a) for q in queries for a in arms if (str(q["qid"]), a) not in done]

    def one(job: tuple[dict[str, Any], str]) -> None:
        q, arm = job
        qid = str(q["qid"])
        with lock:
            infl["now"] += 1
            infl["peak"] = max(infl["peak"], infl["now"])
            say(f"ask {qid} {arm} in_flight={infl['now']}")
        t1 = time.perf_counter()
        try:
            acfg = dataclasses.replace(cfg, toml=arm_toml(toml, arm))
            with ask_context(arm, preps[qid]):
                oc = run_ask(engine, acfg, llm, query=q["query"], user_id=USER_ID)
            cites = cite_map(list(oc.citations))
            chunk_ids = [c["ref_id"] for c in cites if c["kind"] == "chunk"]
            back = read_back(engine, str(oc.trace_id), chunk_ids, sha_to_path)
            rec = {
                "qid": qid,
                "arm": arm,
                "qset": q["qset"],
                "pair": q.get("pair"),
                "language": q.get("language"),
                "need_id": q.get("need_id"),
                "seed_chunk_id": q.get("seed_chunk_id"),
                "trace_id": str(oc.trace_id),
                "answer_id": str(oc.answer_id),
                "status": oc.status,
                "markdown": oc.markdown,
                "citations": cites,
                "warnings": [w.get("kind") or w.get("class") for w in oc.warnings],
                "wall_ms": round((time.perf_counter() - t1) * 1000.0, 1),
                **back,
            }
            with lock:
                with out_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, default=str, sort_keys=True) + "\n")
        except Exception as exc:  # noqa: BLE001 — recorded per ask; the run continues and reports it
            with lock:
                errors.append(
                    {"qid": qid, "arm": arm, "error": f"{type(exc).__name__}: {exc}"[:400]}
                )
            say(f"ERROR {qid} {arm} {type(exc).__name__}")
        finally:
            with lock:
                infl["now"] -= 1

    try:
        with ThreadPoolExecutor(max_workers=k) as ex:
            list(ex.map(one, jobs))
    finally:
        uninstall_seams(seams)
    rows = _read_jsonl(out_path) if out_path.exists() else []
    report = {
        "started_utc": started,
        "ended_utc": datetime.now(UTC).isoformat(),
        "seconds": round(time.time() - t0, 1),
        "expect_db": args.expect_db,
        "current_database": current_db,
        "get_engine_database": str(engine.url.database),
        "universe_n": len(universe),
        "phase": phase,
        "adjudication": {"enabled": adj, "timer": timer},
        "config_parity_all_equal": parity["all_equal"],
        "cache_busting": "_NoCacheLLM asserted",
        "llm_calls": dict(llm.counts),
        "seam_calls": dict(seams.calls),
        "fanout": {"k": k, "caps": caps, "dispatcher_mode": dmode, "peak_in_flight": infl["peak"]},
        "arms": arms,
        "arm_overlays": {a: dict(ARMS[a].overlay) for a in arms},
        "arm_seams": {a: ARMS[a].seam for a in arms},
        "questions": len(queries),
        "jobs_this_invocation": len(jobs),
        "answers_total": len(rows),
        "answers_by_arm": {a: sum(1 for r in rows if r["arm"] == a) for a in arms},
        "errors": errors,
        "canary_rule": CANARY_RULE,
        "inputs_sha256": {Path(p).name: _sha(Path(p)) for p in args.queries},
        "km_toml_sha256": _sha(Path(args.toml)),
        "answers_sha256": _sha(out_path) if out_path.exists() else None,
        "gateway_ledger_window_utc": [started, datetime.now(UTC).isoformat()],
    }
    (run_root / "run.json").write_text(
        json.dumps(report, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    say(f"end answers={len(rows)} errors={len(errors)} peak_in_flight={infl['peak']}")
    log.close()
    print(
        json.dumps(
            {
                k2: report[k2]
                for k2 in ("answers_total", "answers_by_arm", "errors", "fanout", "seconds")
            },
            default=str,
        )
    )
    return 0 if not errors else 3


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="kg_useful", description=(__doc__ or "").split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="generate answers on the clone (persists there)")
    r.add_argument("--run-root", required=True)
    r.add_argument("--queries", nargs="+", required=True)
    r.add_argument("--manifest", required=True)
    r.add_argument("--toml", required=True)
    r.add_argument("--expect-db", required=True)
    r.add_argument("--expect-universe", type=int, required=True)
    r.add_argument("--arms", default="")
    r.add_argument("--qids", default="")
    r.add_argument("--fanout-k", type=int, default=None)
    args = p.parse_args(argv)
    try:
        return cmd_run(args)
    except Refused as exc:
        print(f"kg_useful: REFUSED: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
