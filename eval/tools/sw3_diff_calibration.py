#!/usr/bin/env python3
"""Session 116 lane SW3, P13 — page-diff gate calibration readings (report-only; no flip, no bar written).

The gate (km.synth.diff_gate.diff_flagged) holds a revision when cosine(prev, new) < [synth].diff_cosine_min (0.85)
AND claim_delta <= [synth].diff_claim_delta_max (1). review_items only holds FLAGGED revisions, so its cosines are a
censored sample; these legs read the uncensored distributions.

  13a  STORED consecutive revision pairs (rev n-1 -> n of one page), strata by claim_delta (0 / 1 / >1; the gate acts on
       0 and 1, so delta-1 is the graded known-worse). Strata sizes are read first (all pairs, arrays only), then up to
       --per-stratum pairs per stratum (seeded md5 order) have BOTH sides re-embedded now with the page embedder
       (km.synth.revision._embed_page_markdown — the production truncation — one item per call).
  13b  IDENTICAL-EVIDENCE floor: --pages live entity pages (seeded md5 order, stratified into page-length terciles) are
       projected ONCE (km.synth.project.build_entity_page_input) and rendered TWICE (km.synth.entity_page.
       render_entity_page, the production call site with its explicit thinking-off flag) + embedded; cosine(render 1,
       render 2). Floor-sanity known-worse: render 1 of page i vs render 1 of the next page in the same tercile.

DB: reads ONLY, in short READ ONLY transactions opened BEFORE any model call (no transaction is held across a render).
The DSN must NOT be km (refused): run on the clone the controller names (km_s116sw3). Corpus-derived text never leaves
<run-root>/local-only/ (per-pair rows with cosines + sha256 of each markdown side); the committed summary carries
quantiles and counts only. Width k = resolve_fanout_width over every alias touched; peak in-flight logged. Serve identity
(km-generate + km-embed-text-retrieval engine roots) at start and end; a change VOIDS (exit 6).

    PYTHONPATH=$PWD/src KM_SYSTEM_PHASE=retrieval python eval/tools/sw3_diff_calibration.py --leg 13a --run-root <dir>
    PYTHONPATH=$PWD/src KM_SYSTEM_PHASE=retrieval python eval/tools/sw3_diff_calibration.py --leg 13b --run-root <dir>
    ... --fake   (no DB, no plane: synthetic pairs through the same statistics path)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import statistics
import sys
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
EMBED = "km-embed-text-retrieval"
GEN = "km-generate"
BAR = 0.85

_STRATA_SQL = """
SELECT r.page_id::text AS page_id, r.rev AS rev, p.contributing_claim_ids AS prev_ids, r.contributing_claim_ids AS new_ids,
       r.generator_version AS gen, r.diff_flagged AS flagged
  FROM km.page_revisions r
  JOIN km.page_revisions p ON p.page_id = r.page_id AND p.rev = r.rev - 1
 WHERE r.rev > 1
"""
_MARKDOWN_SQL = (
    "SELECT markdown FROM km.page_revisions WHERE page_id = CAST(:pid AS uuid) AND rev = :rev"
)
_PAGES_SQL = """
SELECT pg.page_id::text AS page_id, pg.entity_id::text AS entity_id, length(r.markdown) AS n_chars
  FROM km.pages pg
  JOIN km.page_revisions r ON r.page_id = pg.page_id AND r.rev = pg.current_rev
  JOIN km.entities e ON e.entity_id = pg.entity_id
 WHERE pg.entity_id IS NOT NULL AND pg.current_rev > 0 AND e.status <> 'merged' AND e.merged_into IS NULL
"""


def stratum(delta: int) -> str:
    return "delta0" if delta == 0 else ("delta1" if delta == 1 else "delta2plus")


def seeded_key(*parts: object) -> str:
    return hashlib.md5("|".join(map(str, parts)).encode()).hexdigest()  # noqa: S324 — an ordering key, not security


def quantiles(xs: list[float]) -> dict[str, Any]:
    if not xs:
        return {"n": 0}
    s = sorted(xs)

    def q(p: float) -> float:
        return round(s[min(len(s) - 1, int(p * (len(s) - 1) + 0.5))], 4)

    return {
        "n": len(s),
        "min": round(s[0], 4),
        "p05": q(0.05),
        "p10": q(0.10),
        "median": round(statistics.median(s), 4),
        "p90": q(0.90),
        "max": round(s[-1], 4),
        "below_bar_0.85": sum(1 for x in s if x < BAR),
        "below_bar_share": round(sum(1 for x in s if x < BAR) / len(s), 4),
    }


def _engine_root(toml: dict, alias: str) -> str:
    import httpx

    d = httpx.get(f"http://{toml['hosts']['urls'][alias]}/v1/models", timeout=10).json()["data"][0]
    return f"{d.get('id')} {d.get('root')} {d.get('max_model_len')}"


def _fanout(fn, jobs: list, k: int, log) -> list:
    lock = threading.Lock()
    cur, peak = [0], [0]

    def run(j):
        with lock:
            cur[0] += 1
            peak[0] = max(peak[0], cur[0])
        try:
            return fn(j)
        finally:
            with lock:
                cur[0] -= 1

    with ThreadPoolExecutor(max_workers=k) as pool:
        out = list(pool.map(run, jobs))
    log(f"fan-out: {len(jobs)} jobs, k={k}, peak in-flight={peak[0]}")
    return out


class _BustingCounter:
    """Fable r1 MAJOR-1 (for any RE-RUN): wraps the client used by 13b's renders. (1) Adds the OI-57 cache buster
    to every generate call (the production entity_page call carries none); (2) counts generate calls per thread, so
    each render is flagged ``overview_generated`` (a model call happened) or not (a mechanical / model-skipped page
    whose two renders are byte-identical by construction and must not count as rewording evidence)."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._tl = threading.local()

    def reset(self) -> None:
        self._tl.n = 0

    def calls(self) -> int:
        return getattr(self._tl, "n", 0)

    def generate(self, messages, **kw):
        self._tl.n = self.calls() + 1
        kw["extra_body"] = {**(kw.get("extra_body") or {}), "cache": {"no-cache": True}}
        return self._inner.generate(messages, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _read_only(conn) -> None:
    from sqlalchemy import text

    conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text("SET LOCAL statement_timeout = '120s'"))


class _Fake:
    """--fake: deterministic markdown + unit vectors with controlled drift (no DB, no plane)."""

    def embed(self, md: str) -> tuple[float, ...]:
        rnd = random.Random(md)
        base = random.Random(md.split("#", 1)[0])
        v = [base.gauss(0, 1) + 0.35 * rnd.gauss(0, 1) for _ in range(64)]
        n = sum(x * x for x in v) ** 0.5
        return tuple(x / n for x in v)


def leg_13a(args, toml, log, fake) -> tuple[dict, list[dict]]:
    from km.synth.diff_gate import diff_metrics

    md: dict[tuple[str, int], str] = {}
    from km.common.config import driver_dsn

    driver_dsn(allow_production=False)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    if fake:
        pairs = [
            {"page_id": f"p{i}", "rev": 2, "delta": i % 3, "gen": "synth-v7", "flagged": False}
            for i in range(30)
        ]
        fetch = lambda p: (f"page{p['page_id']}#a", f"page{p['page_id']}#b{p['delta']}")  # noqa: E731
        embed = fake.embed
    else:
        from sqlalchemy import text

        from km.common.config import load_config
        from km.common.db import get_engine
        from km.common.llm import LLMClient
        from km.synth.revision import _embed_page_markdown

        cfg = load_config()
        eng = get_engine()
        with eng.begin() as conn:
            _read_only(conn)
            rows = conn.execute(text(_STRATA_SQL)).mappings().all()
        pairs = [
            {
                "page_id": r["page_id"],
                "rev": r["rev"],
                "delta": len(set(r["prev_ids"] or []) ^ set(r["new_ids"] or [])),
                "gen": r["gen"],
                "flagged": bool(r["flagged"]),
            }
            for r in rows
        ]

        def fetch(p):
            return md[(p["page_id"], p["rev"] - 1)], md[(p["page_id"], p["rev"])]

        llm = LLMClient(cfg)
        synth_cfg = cfg.toml.get("synth", {})
        embed = lambda m: _embed_page_markdown(llm, m, synth_cfg)  # noqa: E731
    sizes: dict[str, dict[str, int]] = {}
    for p in pairs:
        s = sizes.setdefault(stratum(p["delta"]), {"pairs": 0, "flagged": 0})
        s["pairs"] += 1
        s["flagged"] += int(p["flagged"])
    log(f"13a strata sizes (all successor pairs): {sizes}")
    chosen: list[dict] = []
    for st in ("delta0", "delta1", "delta2plus"):
        pool = sorted(
            (p for p in pairs if stratum(p["delta"]) == st),
            key=lambda p: seeded_key("13a", p["page_id"], p["rev"]),
        )
        chosen += pool[: args.per_stratum]
    if not fake:
        from sqlalchemy import text

        from km.common.db import get_engine

        with get_engine().begin() as conn:
            _read_only(conn)
            for p in chosen:
                for rv in (p["rev"] - 1, p["rev"]):
                    md[(p["page_id"], rv)] = conn.execute(
                        text(_MARKDOWN_SQL), {"pid": p["page_id"], "rev": rv}
                    ).scalar_one()

    def one(p):
        a, b = fetch(p)
        ea, eb = embed(a), embed(b)
        cos, _ = diff_metrics(ea, eb, [], [])
        return {
            **p,
            "stratum": stratum(p["delta"]),
            "cosine": cos,
            "sha_prev": hashlib.sha256(a.encode()).hexdigest(),
            "sha_new": hashlib.sha256(b.encode()).hexdigest(),
        }

    out = _fanout(one, chosen, args.k, log)
    by = {
        st: quantiles([r["cosine"] for r in out if r["stratum"] == st and r["cosine"] is not None])
        for st in ("delta0", "delta1", "delta2plus")
    }
    return {
        "leg": "13a",
        "strata_sizes_all_pairs": sizes,
        "per_stratum_sampled": args.per_stratum,
        "cosine_by_stratum": by,
    }, out


def leg_13b(args, toml, log, fake) -> tuple[dict, list[dict]]:
    from km.synth.diff_gate import diff_metrics

    if fake:
        pages = [
            {"page_id": f"p{i}", "entity_id": f"e{i}", "n_chars": 500 + 97 * i}
            for i in range(args.pages)
        ]
        render = lambda pi, n: f"entity{pi['entity_id']}#render{n}"  # noqa: E731
        embed = fake.embed
        inputs = {p["page_id"]: p for p in pages}
        counter: _BustingCounter | None = None
    else:
        from uuid import UUID

        from sqlalchemy import text

        from km.common.config import load_config
        from km.common.db import get_engine
        from km.common.llm import LLMClient
        from km.synth.entity_page import render_entity_page
        from km.synth.project import build_entity_page_input
        from km.synth.revision import _embed_page_markdown

        cfg = load_config()
        from km.common.config import driver_dsn

        driver_dsn(allow_production=False)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
        with get_engine().begin() as conn:
            _read_only(conn)
            allp = [dict(r) for r in conn.execute(text(_PAGES_SQL)).mappings().all()]
        log(f"13b eligible live entity pages: {len(allp)}")
        allp.sort(key=lambda p: p["n_chars"])
        third = max(1, len(allp) // 3)
        terciles = [allp[:third], allp[third : 2 * third], allp[2 * third :]]
        pages = []
        for t, group in enumerate(terciles):
            pick = sorted(group, key=lambda p: seeded_key("13b", p["page_id"]))[: args.pages // 3]
            pages += [{**p, "tercile": t} for p in pick]
        inputs = {}
        with get_engine().begin() as conn:
            _read_only(conn)
            for p in pages:
                inputs[p["page_id"]] = build_entity_page_input(conn, UUID(p["entity_id"]), cfg)
        pages = [p for p in pages if inputs.get(p["page_id"]) is not None]
        llm = _BustingCounter(LLMClient(cfg))
        counter = llm
        synth_cfg = cfg.toml.get("synth", {})
        render = lambda pi, n: render_entity_page(llm, cfg, pi).markdown  # noqa: E731, ARG005
        embed = lambda m: _embed_page_markdown(llm, m, synth_cfg)  # noqa: E731
    for i, p in enumerate(pages):
        p.setdefault("tercile", min(2, 3 * i // max(1, len(pages))))

    def one(job):
        p, n = job
        if counter is not None:
            counter.reset()
        m = render(inputs[p["page_id"]], n)
        return {
            "page_id": p["page_id"],
            "n": n,
            "overview_generated": True if counter is None else counter.calls() > 0,
            "tercile": p["tercile"],
            "vec": embed(m),
            "sha": hashlib.sha256(m.encode()).hexdigest(),
            "chars": len(m),
        }

    jobs = [(p, n) for p in pages for n in (1, 2)]
    res = _fanout(one, jobs, args.k, log)
    vec = {(r["page_id"], r["n"]): r["vec"] for r in res}
    gen = {(r["page_id"], r["n"]): r["overview_generated"] for r in res}
    rows, same, cross = [], [], []
    for t in (0, 1, 2):
        grp = [p for p in pages if p["tercile"] == t]
        for i, p in enumerate(grp):
            c_same, _ = diff_metrics(vec[(p["page_id"], 1)], vec[(p["page_id"], 2)], [], [])
            nxt = grp[(i + 1) % len(grp)] if len(grp) > 1 else None
            c_cross = (
                diff_metrics(vec[(p["page_id"], 1)], vec[(nxt["page_id"], 1)], [], [])[0]
                if nxt
                else None
            )
            rows.append(
                {
                    "page_id": p["page_id"],
                    "tercile": t,
                    "cos_identical": c_same,
                    "cos_cross_entity": c_cross,
                    "model_rendered_both": gen[(p["page_id"], 1)] and gen[(p["page_id"], 2)],
                }
            )
            if c_same is not None:
                same.append(c_same)
            if c_cross is not None:
                cross.append(c_cross)
    by_t = {
        f"tercile{t}": quantiles(
            [
                r["cos_identical"]
                for r in rows
                if r["tercile"] == t and r["cos_identical"] is not None
            ]
        )
        for t in (0, 1, 2)
    }
    sep = (min(same) > max(cross)) if same and cross else None
    summary = {
        "leg": "13b",
        "pages": len(pages),
        "identical_evidence": quantiles(same),
        # Fable r1 MAJOR-1: the reading of record is over pairs whose BOTH renders made a model call
        "identical_evidence_model_rendered": quantiles(
            [
                r["cos_identical"]
                for r in rows
                if r["model_rendered_both"] and r["cos_identical"] is not None
            ]
        ),
        "identical_by_length_tercile": by_t,
        "cross_entity_floor_sanity": quantiles(cross),
        "full_separation_identical_over_cross": sep,
        "note": "n small: a 5th percentile rests on ~3 pairs at 60 pages",
    }
    for r in res:
        r.pop("vec", None)
    return summary, rows + res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--leg", choices=("13a", "13b"), required=True)
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--fake", action="store_true")
    ap.add_argument("--per-stratum", type=int, default=100)
    ap.add_argument("--pages", type=int, default=60)
    args = ap.parse_args(argv)
    root = args.run_root
    (root / "local-only").mkdir(parents=True, exist_ok=True)
    logf = (root / f"{args.leg}.log").open("a", encoding="utf-8")

    def log(msg: str) -> None:
        line = f"{datetime.now(UTC).isoformat()} {msg}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    toml = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    fake = _Fake() if args.fake else None
    if not args.fake:
        dsn_db = os.environ.get("KM_DATABASE_URL", "").rsplit("/", 1)[-1]
        if dsn_db in ("", "km"):
            log(
                f"REFUSED: KM_DATABASE_URL database is {dsn_db!r}: run on the controller's clone (S5)"
            )
            return 2
        if os.environ.get("KM_SYSTEM_PHASE", toml.get("system", {}).get("phase")) != "retrieval":
            log(
                "REFUSED: the page embedder must resolve to the retrieval alias (KM_SYSTEM_PHASE=retrieval)"
            )
            return 2
        from km.evalx.adapters_live_retrieval import resolve_fanout_width

        aliases = [EMBED] if args.leg == "13a" else [GEN, EMBED]
        args.k, caps, mode = resolve_fanout_width(aliases, toml, None)
        log(f"width k={args.k} caps={caps} dispatcher_mode={mode} dsn_db={dsn_db}")
        roots_start = {a: _engine_root(toml, a) for a in (GEN, EMBED)}
    else:
        args.k, roots_start = 4, {"fake": "fake"}
    log(
        f"leg={args.leg} fake={args.fake} serve_start={roots_start} git={os.popen('git rev-parse --short HEAD').read().strip()}"
    )
    t0 = time.monotonic()
    summary, rows = (leg_13a if args.leg == "13a" else leg_13b)(args, toml, log, fake)
    roots_end = roots_start if args.fake else {a: _engine_root(toml, a) for a in (GEN, EMBED)}
    raw = root / "local-only" / f"{args.leg}-rows.jsonl"
    raw.write_text("".join(json.dumps(r, default=str) + "\n" for r in rows), encoding="utf-8")
    summary.update(
        {
            "fake": args.fake,
            "k": args.k,
            "serve_start": roots_start,
            "serve_end": roots_end,
            "serve_same": roots_start == roots_end,
            "seconds": round(time.monotonic() - t0, 1),
            "local_only_rows_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
            "finished_utc": datetime.now(UTC).isoformat(),
        }
    )
    (root / f"{args.leg}-summary.json").write_text(
        json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    log(f"summary written; serve_same={summary['serve_same']}")
    return 0 if summary["serve_same"] else 6


if __name__ == "__main__":
    sys.exit(main())
