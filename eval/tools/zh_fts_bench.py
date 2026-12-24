#!/usr/bin/env python3
"""E9 B1 leg 2 — the frozen zh FTS bench (pre-registration: eval/packs/zh-fts-bench/PREREG.md).

Loads the frozen pack as active ``zh`` chunks in ``km_test`` THROUGH the real
``chunks_tsv_trg`` trigger (migration 0040's ``km.han_bigrams`` branch), runs
``km.retrieval.hybrid.fts_arm`` — the FTS arm ALONE, no dense arm, no reranker, no model
endpoint — once per query at ``retrieval.fts_top_k = 20``, and scores recall@20 and
precision@20 against the pack's labels.

Three properties this tool holds itself to, because a bench that fails any of them measures
something other than what it claims:

* **km_test only.** The DSN's database must be ``km_test``; anything else is refused before a
  connection is opened. (CLAUDE.md: ``/etc/km/env`` points ``KM_DATABASE_URL`` at PRODUCTION.)
* **No residue.** Every insert happens inside ONE transaction that is rolled back at the end,
  in the success path and on any exception. The bench never commits.
* **The target is a module constant, not a flag.** ``TARGET_SUB_RUN_RECALL`` is the PREREG bar
  (0.60 on the sub-run kind) and there is deliberately no way to move it from the command line;
  a FAIL is a verdict, not a reason to edit the bench or the bar.

Runline (from the repo root):

    source .venv/bin/activate; set -a; . /etc/km/env; set +a
    export PYTHONPATH="$PWD/src:$PWD/eval/tools"
    KM_DATABASE_URL="${KM_DATABASE_URL%/km}/km_test" python eval/tools/zh_fts_bench.py \
      --json-out eval/reports/session-65/e9-b1/leg2-zh-fts-bench.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

#: The pre-registered bar (PREREG.md §4 criterion 1): recall@20 on the FTS arm alone, sub-run
#: kind. Pinned here as a constant so a `--target` typo cannot quietly change the verdict.
TARGET_SUB_RUN_RECALL = 0.60
#: retrieval.fts_top_k for the bench; the "@20" in every metric name.
TOP_K = 20
#: Informational expectation for the per-chunk INSERT-through-trigger time (m-5). NOT a gate.
TRIGGER_MS_EXPECTATION = 400.0

DEFAULT_PACK = Path("eval/packs/zh-fts-bench")

#: Pack floors, from Task 7's shape paragraph. A pack that misses them is a broken pack.
KIND_FLOORS = {"sub-run": 30, "designator": 5, "quoted-phrase": 5}
PASSAGE_MIN_CHARS = 80
PASSAGE_MAX_CHARS = 300


# ---------------------------------------------------------------------------
# pack
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Passage:
    id: str
    text: str
    topic: str


@dataclass(frozen=True)
class Query:
    id: str
    query: str
    relevant: tuple[str, ...]
    kind: str


@dataclass(frozen=True)
class Pack:
    passages: tuple[Passage, ...]
    queries: tuple[Query, ...]


class PackError(ValueError):
    """The pack on disk is not the frozen bench (missing ids, short passages, kind floors)."""


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise PackError(f"pack file not found: {path}")
    rows: list[dict[str, Any]] = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:  # pragma: no cover - defensive
            raise PackError(f"{path}:{i}: not JSON: {exc}") from exc
        rows.append(row)
    return rows


def load_pack(pack_dir: Path) -> Pack:
    """Load and VALIDATE the frozen pack: ids unique, lengths in range, every `relevant`
    id resolvable, every query kind at or above its floor, no query equal to a passage."""
    passages = tuple(
        Passage(id=r["id"], text=r["text"], topic=r["topic"])
        for r in _read_jsonl(pack_dir / "passages.jsonl")
    )
    queries = tuple(
        Query(id=r["id"], query=r["query"], relevant=tuple(r["relevant"]), kind=r["kind"])
        for r in _read_jsonl(pack_dir / "queries.jsonl")
    )
    validate_pack(passages, queries)
    return Pack(passages=passages, queries=queries)


def validate_pack(passages: tuple[Passage, ...], queries: tuple[Query, ...]) -> None:
    ids = [p.id for p in passages]
    if len(set(ids)) != len(ids):
        raise PackError("duplicate passage ids")
    if not passages:
        raise PackError("no passages")
    known = set(ids)
    bad_len = [
        (p.id, len(p.text))
        for p in passages
        if not PASSAGE_MIN_CHARS <= len(p.text) <= PASSAGE_MAX_CHARS
    ]
    if bad_len:
        raise PackError(
            f"passages outside {PASSAGE_MIN_CHARS}-{PASSAGE_MAX_CHARS} chars: {bad_len}"
        )

    qids = [q.id for q in queries]
    if len(set(qids)) != len(qids):
        raise PackError("duplicate query ids")
    texts = {p.text for p in passages}
    counts: dict[str, int] = {}
    for q in queries:
        counts[q.kind] = counts.get(q.kind, 0) + 1
        if not q.relevant:
            raise PackError(f"{q.id}: no relevant passages labelled")
        missing = [pid for pid in q.relevant if pid not in known]
        if missing:
            raise PackError(f"{q.id}: relevant ids not in the pack: {missing}")
        if q.query in texts:
            raise PackError(f"{q.id}: the query is a whole passage")
    for kind, floor in KIND_FLOORS.items():
        if counts.get(kind, 0) < floor:
            raise PackError(f"kind {kind!r}: {counts.get(kind, 0)} queries, floor is {floor}")
    unknown = set(counts) - set(KIND_FLOORS)
    if unknown:
        raise PackError(f"unknown query kinds: {sorted(unknown)}")


# ---------------------------------------------------------------------------
# guards + metrics (pure)
# ---------------------------------------------------------------------------


class DsnRefused(RuntimeError):
    """The DSN is not km_test. Never downgrade this to a warning."""


def check_dsn(dsn: str | None) -> str:
    """Return `dsn` if its database is `km_test`, else refuse.

    `/etc/km/env` points KM_DATABASE_URL at PRODUCTION `km`; this bench WRITES (inside a
    rolled-back transaction, but it still takes locks and fires triggers), so a wrong-DB run is
    not an inconvenience, it is the recorded pollution incident.
    """
    if not dsn:
        raise DsnRefused("KM_DATABASE_URL is not set; this bench runs on km_test only")
    db = urlsplit(dsn).path.rsplit("/", 1)[-1]
    if db != "km_test":
        raise DsnRefused(
            f"refusing to run against database {db!r}: this bench runs on km_test only"
        )
    return dsn


def recall_at_k(retrieved: list[str], relevant: tuple[str, ...] | list[str], k: int) -> float:
    """|relevant ∩ top-k| / |relevant| (PREREG §3). Empty relevant set is a broken pack."""
    if not relevant:
        raise ValueError("empty relevant set")
    top = retrieved[:k]
    return len(set(top) & set(relevant)) / len(set(relevant))


def precision_at_k(retrieved: list[str], relevant: tuple[str, ...] | list[str], k: int) -> float:
    """|relevant ∩ top-k| / |top-k ACTUALLY returned| (PREREG §3); 0.0 when nothing came back."""
    top = retrieved[:k]
    if not top:
        return 0.0
    return len(set(top) & set(relevant)) / len(top)


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile (no interpolation) — the honest reading for n = 200."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, min(len(ordered), int(-(-pct * len(ordered) // 100))))
    return ordered[rank - 1]


@dataclass
class QueryResult:
    query_id: str
    kind: str
    query: str
    n_relevant: int
    n_retrieved: int
    hits: list[str]
    misses: list[str]
    recall_at_20: float
    precision_at_20: float
    top_ids: list[str] = field(default_factory=list)


def score(results: list[QueryResult], target: float = TARGET_SUB_RUN_RECALL) -> dict[str, Any]:
    """Macro-average per kind and overall; PASS/FAIL on the pre-registered sub-run recall."""
    by_kind: dict[str, list[QueryResult]] = {}
    for r in results:
        by_kind.setdefault(r.kind, []).append(r)

    def mean(vals: list[float]) -> float:
        return sum(vals) / len(vals) if vals else 0.0

    per_kind = {
        kind: {
            "n_queries": len(rs),
            "recall_at_20": mean([r.recall_at_20 for r in rs]),
            "precision_at_20": mean([r.precision_at_20 for r in rs]),
        }
        for kind, rs in sorted(by_kind.items())
    }
    sub_run_recall = per_kind.get("sub-run", {}).get("recall_at_20", 0.0)
    return {
        "target_sub_run_recall_at_20": target,
        "sub_run_recall_at_20": sub_run_recall,
        "precision_at_20_all": mean([r.precision_at_20 for r in results]),
        "recall_at_20_all": mean([r.recall_at_20 for r in results]),
        "per_kind": per_kind,
        "verdict": "PASS" if sub_run_recall >= target else "FAIL",
    }


def verdict_lines(summary: dict[str, Any], timing: dict[str, Any]) -> list[str]:
    """The two lines Task 7 step 3 pre-registers, verbatim in shape."""
    return [
        "LEG2 recall@20(sub-run) = {:.2f} (target ≥ {:.2f}) · precision@20 = {:.2f} · {}".format(
            summary["sub_run_recall_at_20"],
            summary["target_sub_run_recall_at_20"],
            summary["precision_at_20_all"],
            summary["verdict"],
        ),
        "LEG2 trigger p95 = {:.0f} ms over {} inserts".format(
            timing["p95_ms"], timing["n_inserts"]
        ),
    ]


# ---------------------------------------------------------------------------
# database leg
# ---------------------------------------------------------------------------

_INSERT_DOC = (
    "INSERT INTO km.documents (sha256, filename, ext, source_type, authority_tier,"
    " language, status, meta)"
    " VALUES (:sha, :fn, 'txt', CAST(:st AS km.source_type), 2, :lang,"
    " CAST('active' AS km.doc_status), CAST('{}' AS jsonb))"
    " RETURNING doc_id"
)

_INSERT_CHUNK = (
    "INSERT INTO km.chunks (doc_id, seq, kind, text, page, char_start, char_end, language,"
    " token_count, retrievable)"
    " VALUES (:d, :seq, 'text', :t, NULL, :s, :e, :lang, :tc, true)"
    " RETURNING chunk_id"
)

_HAN_BIGRAMS_EXISTS = (
    "SELECT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
    " WHERE n.nspname = 'km' AND p.proname = 'han_bigrams')"
)


def preflight(conn: Any) -> dict[str, Any]:
    """What the bench depends on that other B1 tasks deliver: 0040's function and the zh leg.

    Reported, not asserted: a missing piece means "the bench could not run" (PREREG §6), which
    is a different statement from a FAIL, and the caller should be able to tell them apart.
    """
    from sqlalchemy import text as sqltext

    han_bigrams = bool(conn.execute(sqltext(_HAN_BIGRAMS_EXISTS)).scalar_one())
    trigger_body = conn.execute(
        sqltext("SELECT pg_get_functiondef('km.chunks_tsv_update'::regproc)")
    ).scalar_one()
    from km.retrieval import hybrid

    builder = getattr(hybrid, "build_fts_sql", None)
    zh_leg: bool | None = None
    if callable(builder):
        zh_leg = "km.han_bigrams" in builder("制冷机组")
    return {
        "km_han_bigrams_present": han_bigrams,
        "trigger_has_zh_branch": "NEW.language = 'zh'" in trigger_body,
        "trigger_calls_han_bigrams": "km.han_bigrams" in trigger_body,
        "fts_arm_zh_leg": zh_leg,
    }


def insert_pack(conn: Any, pack: Pack) -> tuple[dict[str, str], list[float]]:
    """Insert the pack as one document + N active zh chunks through the trigger.

    Returns ``({chunk_id: passage_id}, per-insert milliseconds)``. The column list mirrors
    ``tests/integration/retrieval_fixtures.seed_retrieval_corpus`` — re-implemented here because
    eval tools must not import from ``tests/`` — and deliberately writes NO ``tsv``: the whole
    point is that the BEFORE trigger computes it.
    """
    from sqlalchemy import text as sqltext

    sha = hashlib.sha256(f"zh-fts-bench-{uuid.uuid4()}".encode()).hexdigest()
    doc_id = conn.execute(
        sqltext(_INSERT_DOC),
        {"sha": sha, "fn": "zh-fts-bench.txt", "st": "techdoc", "lang": "zh"},
    ).scalar_one()

    by_chunk: dict[str, str] = {}
    timings: list[float] = []
    pos = 0
    for seq, p in enumerate(pack.passages):
        params = {
            "d": doc_id,
            "seq": seq,
            "t": p.text,
            "s": pos,
            "e": pos + len(p.text),
            "lang": "zh",
            "tc": max(1, len(p.text) // 2),
        }
        t0 = time.perf_counter()
        chunk_id = conn.execute(sqltext(_INSERT_CHUNK), params).scalar_one()
        timings.append((time.perf_counter() - t0) * 1000.0)
        by_chunk[str(chunk_id)] = p.id
        pos += len(p.text) + 1
    return by_chunk, timings


def run_queries(conn: Any, cfg: dict, pack: Pack, by_chunk: dict[str, str]) -> list[QueryResult]:
    """One ``fts_arm`` call per query; candidates outside the pack are ignored as noise.

    ``km_test`` may hold rows from other work, so a chunk_id the pack does not know is not a
    failure — it is simply not one of our passages. It still counts against precision, because
    it occupied one of the twenty slots.
    """
    from km.retrieval.hybrid import fts_arm
    from km.retrieval.qlang import normalize_query

    results: list[QueryResult] = []
    for q in pack.queries:
        # m-7: production reaches `fts_arm` through `normalize_query` (NFC + whitespace
        # collapse); a bench that skips it is not measuring the deployed call.
        candidates = fts_arm(conn, cfg, normalize_query(q.query))
        top_ids = [by_chunk.get(str(c.chunk_id), f"<other:{c.chunk_id}>") for c in candidates]
        hits = [pid for pid in top_ids[:TOP_K] if pid in q.relevant]
        results.append(
            QueryResult(
                query_id=q.id,
                kind=q.kind,
                query=q.query,
                n_relevant=len(q.relevant),
                n_retrieved=len(candidates),
                hits=hits,
                misses=[pid for pid in q.relevant if pid not in hits],
                recall_at_20=recall_at_k(top_ids, q.relevant, TOP_K),
                precision_at_20=precision_at_k(top_ids, q.relevant, TOP_K),
                top_ids=top_ids[:TOP_K],
            )
        )
    return results


def bench_config() -> dict:
    """km.toml as a config dict with retrieval.fts_top_k pinned to the bench's k."""
    import copy

    from km.common.config import load_config

    cfg = copy.deepcopy(load_config().toml)
    cfg.setdefault("retrieval", {})["fts_top_k"] = TOP_K
    return cfg


def sqlalchemy_url(dsn: str) -> str:
    """libpq URL -> the psycopg3 SQLAlchemy driver (km.common.db's rule, kept local so this
    tool does not reach into a private helper)."""
    for prefix in ("postgresql://", "postgres://"):
        if dsn.startswith(prefix):
            return "postgresql+psycopg://" + dsn[len(prefix) :]
    return dsn


def execute(dsn: str, pack: Pack) -> dict[str, Any]:
    """Open ONE transaction on km_test, insert, query, ROLL BACK, return the report."""
    from sqlalchemy import create_engine

    cfg = bench_config()
    engine = create_engine(
        sqlalchemy_url(dsn), connect_args={"options": "-csearch_path=km,public"}, future=True
    )
    try:
        with engine.connect() as conn:
            trans = conn.begin()
            try:
                pre = preflight(conn)
                by_chunk, timings = insert_pack(conn, pack)
                # m-6: with 0040 absent every query scores 0 and the report would dress "the
                # bench could not run" up as a measured FAIL. Score nothing instead.
                results = (
                    run_queries(conn, cfg, pack, by_chunk) if pre["km_han_bigrams_present"] else []
                )
            finally:
                # NEVER commit: the bench leaves km_test exactly as it found it.
                trans.rollback()
    finally:
        engine.dispose()

    timing = {
        "n_inserts": len(timings),
        "max_ms": max(timings) if timings else 0.0,
        "p95_ms": percentile(timings, 95.0),
        "median_ms": percentile(timings, 50.0),
        "expectation_ms": TRIGGER_MS_EXPECTATION,
        "gate": False,
    }
    summary = score(results)
    return {
        "bench": "e9-b1-leg2-zh-fts",
        "prereg": "eval/packs/zh-fts-bench/PREREG.md",
        "top_k": TOP_K,
        "n_passages": len(pack.passages),
        "n_queries": len(pack.queries),
        "preflight": pre,
        "summary": summary,
        "trigger_timing": timing,
        "per_query": [asdict(r) for r in results],
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--pack", type=Path, default=DEFAULT_PACK, help="frozen pack directory")
    ap.add_argument("--json-out", type=Path, default=None, help="write the full report here")
    ap.add_argument(
        "--dsn",
        default=None,
        help="database URL (default: KM_DATABASE_URL). Must be km_test — anything else is refused.",
    )
    ap.add_argument(
        "--validate-only",
        action="store_true",
        help="load and validate the pack, print its statistics, touch no database",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    import os

    args = build_parser().parse_args(argv)
    pack = load_pack(args.pack)
    if args.validate_only:
        kinds: dict[str, int] = {}
        for q in pack.queries:
            kinds[q.kind] = kinds.get(q.kind, 0) + 1
        lengths = [len(p.text) for p in pack.passages]
        rel = [len(q.relevant) for q in pack.queries]
        print(
            f"pack OK: {len(pack.passages)} passages "
            f"({min(lengths)}-{max(lengths)} chars), {len(pack.queries)} queries {kinds}, "
            f"mean relevant/query {sum(rel) / len(rel):.2f}"
        )
        return 0

    try:
        dsn = check_dsn(args.dsn or os.environ.get("KM_DATABASE_URL"))
    except DsnRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    report = execute(dsn, pack)
    could_not_run = not report["preflight"]["km_han_bigrams_present"]
    if could_not_run:
        print(
            "BENCH COULD NOT RUN: km.han_bigrams is not deployed on this database "
            "(migration 0040 — Task 1). This is not a FAIL of the pre-registered criterion.",
            file=sys.stderr,
        )
    else:
        for line in verdict_lines(report["summary"], report["trigger_timing"]):
            print(line)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {args.json_out}")
    # m-6: three DISTINCT exits — 0 PASS, 1 the pre-registered criterion FAILED, 2 the bench
    # could not run (or the DSN was refused). A caller must not have to parse prose for this.
    if could_not_run:
        return 2
    return 0 if report["summary"]["verdict"] == "PASS" else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
