#!/usr/bin/env python3
"""OI-217 measure-first campaign: cross-language rerank-ordering levers (session 34).

OI-217 decomposed the ru-en recall failure (0.6017 < 0.69 gate) to **rerank
ORDERING inside a pool that already holds 0.932 of the relevant material**. τ and
arm weights are measurably inert (OI-194 / D-IMPL-176), so the levers left are the
reranker's input framing or a cross-language score calibration.

This tool measures four lever families against recall@10 in the OI-194 probe's
frame (``adapters_live_retrieval.final_ranking`` head, span-overlap scoring):

* **A / A2 — baseline + replicate.** Two independent full live point-path passes
  per query. A2 is the NOISE FLOOR: any arm delta smaller than |A2 - A| is noise.
* **B — query translation for the rerank call ONLY.** The normalized query is
  translated to the other language by ``km-generate`` (temp 0), and the SAME fused
  pool from pass A is re-reranked with the translated string. Everything else
  (arms, fusion, pool membership, τ, keep_top) is byte-identical to A.
  ⚠ Applied by QUERY LANGUAGE, not by pair — production cannot know the target
  document's language — so a RU→EN translation lever necessarily also hits ru-ru.
* **C — reranker input framing.** Same pool, different query STRING:
  ``C_bilingual`` = original + "\\n" + translation; ``C_langtag`` = a short
  language-tag prefix on the original. Both are strings the production code path
  already permits (``hybrid.py`` passes one query string to ``llm.rerank``); no
  production code is changed by this tool.
* **D — cross-language score calibration, OFFLINE (zero model calls).** Using the
  pass-A per-candidate rerank scores plus each candidate chunk's document
  language, re-order the pool by a per-language-group normalization (z-score, or a
  rank-blend), sweeping a small grid. Pure math over baseline scores. A third D
  family, ``D_crossboost_<δ>``, adds δ pool-sd to every candidate whose language
  differs from the query's — the most literal reading of OI-217's diagnosis.
* **E — fuse the two rerank passes** (original-query scores from A + translated-query
  scores from B), element-wise max / mean. Zero model calls beyond arm B's, and it
  is the arm that keeps the same-language strata untouched.

Also emits the **miss anatomy**: for every relevant judgment MISSED at k, the
document family prefix (``f1``…``fN``) parsed from the gold doc basename, so the
"misses concentrate in the F4 scope-trap family" claim in OI-217 is quantified.

Read-only against the live DB (one small indexed ``doc_id → language`` lookup on
top of the point path's own reads; OI-201-safe — no vector aggregation). Every
model call is cache-busted: the adapter's ``_NoCacheLLM`` wrapper for embeds and
reranks (OI-118/OI-57), and an explicit ``extra_body`` cache buster on generate.

All numbers are **T1** (synthetic-by-construction gold) and upper bounds on real
corpus behaviour, exactly like the session-33 suite run they are compared to.

CLI::

    oi217_rerank_levers.py [--gold eval/synthetic-run/gold]
                           [--corpus eval/synthetic-run/corpus]
                           [--out eval/reports/session-34/oi217-rerank-levers.json]
                           [--k 10] [--concurrency 4] [--limit N] [--pairs a,b]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID

from selection_cut import cut_of_result

REPO_ROOT = Path(__file__).resolve().parents[2]

#: doc-family prefix in the gold doc basename, e.g. "f4-kv880-duty-matrix-en.md" -> "f4".
_FAMILY_RE = re.compile(r"^(f\d+)")

#: Language-tag framing prefixes for arm C_langtag (query-language conditioned).
_LANGTAG = {
    "ru": "Запрос (русский); релевантный документ может быть на английском языке: ",
    "en": "Query (English); the relevant passage may be in Russian: ",
}

_TRANSLATE_TARGET = {"ru": "English", "en": "Russian"}


def _family(doc: str) -> str:
    m = _FAMILY_RE.match(Path(doc).name)
    return m.group(1) if m else "other"


def _overlaps(spans: list, j) -> bool:
    return any(
        p.doc == j.doc and not (p.char_end <= j.char_start or p.char_start >= j.char_end)
        for p in spans
    )


def _recall(spans: list, rel: list) -> float:
    return sum(1 for j in rel if _overlaps(spans, j)) / len(rel)


def _missed(spans: list, rel: list) -> list:
    return [j for j in rel if not _overlaps(spans, j)]


# --------------------------------------------------------------------------- D


def _zscore_reorder(scored: list[tuple[Any, float, str]], blend: float) -> list[Any]:
    """Per-language z-normalized reordering, blended with the raw score.

    ``scored`` is ``(chunk_id, raw_score, doc_language)``. Within each language
    group the scores are z-normalized (population sd; a degenerate group of size
    < 2 or sd == 0 contributes z = 0). The ranking key is
    ``(1 - blend) * raw_z_global + blend * z_within_language`` where
    ``raw_z_global`` is the z-score over the whole pool — so ``blend=0`` is exactly
    the baseline ordering (a monotone transform of the raw score) and ``blend=1``
    is fully within-language calibrated.
    """
    raw = [s for _, s, _ in scored]
    g_mu = statistics.fmean(raw)
    g_sd = statistics.pstdev(raw) or 1.0
    by_lang: dict[str, list[float]] = {}
    for _, s, lang in scored:
        by_lang.setdefault(lang, []).append(s)
    stats = {
        lang: (statistics.fmean(v), statistics.pstdev(v) or 0.0) for lang, v in by_lang.items()
    }
    keyed = []
    for cid, s, lang in scored:
        mu, sd = stats[lang]
        z_l = ((s - mu) / sd) if sd > 0 else 0.0
        z_g = (s - g_mu) / g_sd
        keyed.append((cid, (1.0 - blend) * z_g + blend * z_l, s))
    keyed.sort(key=lambda t: (-t[1], -t[2], t[0].hex))
    return [t[0] for t in keyed]


def _rankblend_reorder(scored: list[tuple[Any, float, str]], blend: float) -> list[Any]:
    """Rank-blend: global rank blended with within-language rank (both 1-based)."""
    order = sorted(range(len(scored)), key=lambda i: (-scored[i][1], scored[i][0].hex))
    g_rank = {scored[i][0]: r + 1 for r, i in enumerate(order)}
    l_rank: dict[Any, int] = {}
    seen: dict[str, int] = {}
    for i in order:
        cid, _, lang = scored[i]
        seen[lang] = seen.get(lang, 0) + 1
        l_rank[cid] = seen[lang]
    keyed = [(cid, (1.0 - blend) * g_rank[cid] + blend * l_rank[cid], -s) for cid, s, _ in scored]
    keyed.sort(key=lambda t: (t[1], t[2], t[0].hex))
    return [t[0] for t in keyed]


def _crossboost_reorder(
    scored: list[tuple[Any, float, str]], qlang: str, delta: float
) -> list[Any]:
    """Additive boost, in pool-z units, for candidates NOT in the query's language.

    The most direct expression of OI-217's diagnosis ("same-language distractors
    outrank cross-language evidence"): leave the reranker alone and simply move the
    other-language group up by ``delta`` standard deviations of the pool's score
    distribution. ``delta = 0`` is exactly the baseline ordering.
    """
    raw = [s for _, s, _ in scored]
    sd = statistics.pstdev(raw) or 1.0
    keyed = [(cid, s + (delta * sd if lang != qlang else 0.0), s) for cid, s, lang in scored]
    keyed.sort(key=lambda t: (-t[1], -t[2], t[0].hex))
    return [t[0] for t in keyed]


D_GRID = (0.0, 0.25, 0.5, 0.75, 1.0)
D_BOOST_GRID = (0.0, 0.10, 0.25, 0.50, 1.00, 2.00)


# --------------------------------------------------------------------------- main


def selection_environment(cuts: set[tuple[str, int]]) -> dict[str, Any]:
    """Session 112 lane KT: the ``environment`` keys naming the selection the pass-A results RAN under.

    ``rerank_keep_top`` is recorded from config; under document-first selection (redesign row 4) it is not the cut
    the point path applied, so the (mode, ceiling) pairs seen are recorded beside it. Empty (no key at all) when
    every result ran today's rerank-head cut, so a lever-off report is unchanged byte for byte."""
    if not cuts:
        return {}
    return {"selection": [{"mode": m, "ceiling": c} for m, c in sorted(cuts)]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gold", type=Path, default=Path("eval/synthetic-run/gold"))
    ap.add_argument("--corpus", type=Path, default=Path("eval/synthetic-run/corpus"))
    ap.add_argument(
        "--out", type=Path, default=Path("eval/reports/session-34/oi217-rerank-levers.json")
    )
    ap.add_argument("--k", type=int, default=10)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0, help="first N queries (smoke)")
    ap.add_argument("--pairs", type=str, default="", help="comma-separated pair filter")
    args = ap.parse_args(argv)
    if args.concurrency > 4:
        raise SystemExit("concurrency > 4 violates the per-GPU arbitration budget")

    # OI-570: LiveRetrievalAdapter builds its engine from load_config(), which falls back to /etc/km/env (production
    # km) when KM_DATABASE_URL is unset — refuse that before any read. An EXPORTED km stays allowed (a live-corpus probe).
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)

    from sqlalchemy import text as sqltext

    from km.common.config import load_config
    from km.common.llm import thinking_kwargs
    from km.evalx.adapters_live_retrieval import LiveRetrievalAdapter
    from km.evalx.goldset import load_suite
    from km.retrieval.hybrid import run_point_path

    suite = load_suite(args.gold, "retrieval", corpus_root=args.corpus)
    ad = LiveRetrievalAdapter(corpus_root=args.corpus)
    mapped = ad.map_gold(list(suite.items))
    if args.pairs:
        want = {p.strip() for p in args.pairs.split(",")}
        mapped = [q for q in mapped if q.pair in want]
    if args.limit:
        mapped = mapped[: args.limit]

    cfg = load_config().toml
    k = args.k

    # chunk_id -> document language (for lever D). Indexed lookup, no aggregation.
    lang_lock = threading.Lock()
    lang_cache: dict[UUID, str] = {}

    def doc_langs(chunk_ids: list[UUID]) -> dict[UUID, str]:
        with lang_lock:
            missing = [c for c in chunk_ids if c not in lang_cache]
        if missing:
            with ad.engine.connect() as conn:
                rows = conn.execute(
                    sqltext(
                        # EFFECTIVE candidate language: the chunk's own label when it is
                        # ru/en, else the document's. 2,319 of 13,384 chunks carry
                        # language='und' (measured) while their document is labelled — a
                        # raw chunks.language grouping would put a third of every pool in
                        # a meaningless 'und' bucket and make lever D untestable.
                        "SELECT c.chunk_id,"
                        "       CASE WHEN c.language IN ('ru','en') THEN c.language"
                        "            ELSE coalesce(d.language, 'unk') END AS lang"
                        "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
                        " WHERE c.chunk_id = ANY(:ids)"
                    ),
                    {"ids": missing},
                ).all()
            with lang_lock:
                for r in rows:
                    lang_cache[r.chunk_id] = str(r.lang)
                for c in missing:
                    lang_cache.setdefault(c, "unk")
        with lang_lock:
            return {c: lang_cache[c] for c in chunk_ids}

    def translate(nq: str, qlang: str) -> str:
        target = _TRANSLATE_TARGET.get(qlang)
        if target is None:
            return nq
        msgs = [
            {
                "role": "user",
                "content": (
                    f"Translate the following search query into {target}. "
                    "Reply with the translation ONLY — no quotes, no explanation, "
                    "no alternatives.\n\n" + nq
                ),
            }
        ]
        out = ad.llm.generate(
            msgs,
            max_tokens=192,
            temperature=0.0,
            # Owner ruling 2026-09-14 (Fable round-2 MAJOR-1): the TWIN of the production
            # `rerank_translate` call, same prompt and same 192-token cap. Without the flag
            # this instrument reads lever B as a no-op on a thinking-by-default serve — the
            # production site failed 147/147 RU items in surge run 3 for exactly this reason.
            extra_body={"cache": {"no-cache": True}, **thinking_kwargs(False)},
        )
        return " ".join(str(out).strip().splitlines()).strip()

    def order_from_scores(pool_ids: list[UUID], scores: list[float]) -> list[UUID]:
        """Rerank ordering exactly as hybrid.py does, then the (empty) RRF tail."""
        return [
            cid
            for cid, _ in sorted(
                zip(pool_ids, scores, strict=True), key=lambda t: (-t[1], t[0].hex)
            )
        ]

    rows: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    lock = threading.Lock()
    applied_taus: set[tuple[str, float]] = set()
    doc_first_cuts: set[tuple[str, int]] = set()
    t_start = time.time()

    def work(q) -> None:
        rel = [j for j in q.judgments if j.grade >= 2]
        if not rel:
            return
        try:
            res = run_point_path(ad.engine, ad.cfg, ad.llm, q.query)
            res2 = run_point_path(ad.engine, ad.cfg, ad.llm, q.query)
        except Exception as exc:  # pragma: no cover - live path
            with lock:
                errors.append({"id": q.id, "stage": "baseline", "error": repr(exc)[:300]})
            return
        if res.tau is not None and res.rerank_model is not None:
            with lock:
                applied_taus.add((str(res.rerank_model.get("model_root")), float(res.tau)))
        cut = cut_of_result(res, keep_top=int(cfg["retrieval"]["rerank_keep_top"]))
        if cut.ceiling is not None:
            with lock:
                doc_first_cuts.add((cut.mode, cut.ceiling))

        pool_ids = [r.chunk_id for r in res.reranked]
        span_cache = {c: ad._judgments([c]) for c in pool_ids}  # noqa: SLF001
        # fused tail beyond the rerank pool (identical for every arm — same pass A pool)
        tail = [f.chunk_id for f in res.fused if f.chunk_id not in set(pool_ids)]

        def head_spans(order: list[UUID]) -> list:
            ids = (order + tail)[:k]
            return [p for c in ids for p in span_cache.get(c, ad._judgments([c]))]  # noqa: SLF001

        arms: dict[str, list[UUID]] = {"A_baseline": pool_ids}
        arms["A2_replicate"] = ad.final_ranking(res2)[: len(pool_ids) + len(tail)]

        # texts, in pass-A pool order, for the re-rerank arms
        with ad.engine.connect() as conn:
            trows = conn.execute(
                sqltext("SELECT chunk_id, text FROM km.chunks WHERE chunk_id = ANY(:ids)"),
                {"ids": pool_ids},
            ).all()
        texts_by_id = {r.chunk_id: r.text for r in trows}
        docs = [texts_by_id[c] for c in pool_ids]

        nq = res.normalized_query
        qlang = res.query_language if res.query_language in ("ru", "en") else q.language
        translation = ""
        variants: dict[str, str] = {}
        try:
            translation = translate(nq, qlang)
            if translation and translation.lower() != nq.lower():
                variants["B_translated"] = translation
                variants["C_bilingual"] = nq + "\n" + translation
        except Exception as exc:  # pragma: no cover - live path
            with lock:
                errors.append({"id": q.id, "stage": "translate", "error": repr(exc)[:300]})
        variants["C_langtag"] = _LANGTAG.get(qlang, "") + nq

        arm_scores: dict[str, list[float]] = {"A_baseline": [r.rerank_score for r in res.reranked]}
        for arm, qs in variants.items():
            try:
                sc = ad.llm.rerank(qs, docs)
            except Exception as exc:  # pragma: no cover - live path
                with lock:
                    errors.append({"id": q.id, "stage": arm, "error": repr(exc)[:300]})
                continue
            arm_scores[arm] = sc
            arms[arm] = order_from_scores(pool_ids, sc)

        # ---- lever E: fuse the two rerank passes (original + translated query).
        # Zero ADDITIONAL model calls beyond arm B's; motivated by B's measured
        # asymmetry (it lifts cross-language and can only dent same-language, where
        # the ORIGINAL-query pass is already right). bge-reranker relevance scores
        # are per-pair and on the same scale for both passes, so element-wise
        # max/mean over the two score vectors is defined.
        if "B_translated" in arm_scores:
            sa, sb = arm_scores["A_baseline"], arm_scores["B_translated"]
            arm_scores["E_max_orig_translated"] = [max(x, y) for x, y in zip(sa, sb, strict=True)]
            arm_scores["E_mean_orig_translated"] = [
                (x + y) / 2.0 for x, y in zip(sa, sb, strict=True)
            ]
            for a in ("E_max_orig_translated", "E_mean_orig_translated"):
                arms[a] = order_from_scores(pool_ids, arm_scores[a])

        # ---- lever D: offline calibration over the pass-A scores
        langs = doc_langs(pool_ids)
        scored = [
            (c, s, langs.get(c, "unk"))
            for c, s in zip(pool_ids, arm_scores["A_baseline"], strict=True)
        ]
        for b in D_GRID:
            arms[f"D_zscore_{b:.2f}"] = _zscore_reorder(scored, b)
            arms[f"D_rankblend_{b:.2f}"] = _rankblend_reorder(scored, b)
        for d in D_BOOST_GRID:
            arms[f"D_crossboost_{d:.2f}"] = _crossboost_reorder(scored, qlang, d)

        recalls: dict[str, float] = {}
        miss_fam_by_arm: dict[str, dict[str, int]] = {}
        for a, o in arms.items():
            spans = head_spans(o)
            recalls[a] = _recall(spans, rel)
            fm: dict[str, int] = {}
            for j in _missed(spans, rel):
                fm[_family(j.doc)] = fm.get(_family(j.doc), 0) + 1
            miss_fam_by_arm[a] = fm
        fam_miss = miss_fam_by_arm["A_baseline"]
        miss = _missed(head_spans(arms["A_baseline"]), rel)
        fam_all: dict[str, int] = {}
        for j in rel:
            fam_all[_family(j.doc)] = fam_all.get(_family(j.doc), 0) + 1

        row = {
            "id": q.id,
            "pair": q.pair,
            "query_language": qlang,
            "relevant": len(rel),
            "pool_size": len(pool_ids),
            "pool_langs": {
                lg: sum(1 for _, _, x in scored if x == lg)
                for lg in sorted({x for _, _, x in scored})
            },
            "translation": translation,
            "recall": recalls,
            "missed_baseline": len(miss),
            "missed_by_family": fam_miss,
            "missed_by_family_per_arm": miss_fam_by_arm,
            "relevant_by_family": fam_all,
        }
        with lock:
            rows.append(row)
            print(
                f"  [{len(rows):3d}] {q.id} {q.pair} base={recalls['A_baseline']:.3f} "
                f"rep={recalls['A2_replicate']:.3f} "
                f"B={recalls.get('B_translated', float('nan')):.3f}",
                file=sys.stderr,
                flush=True,
            )

    with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        list(ex.map(work, mapped))

    # ------------------------------------------------------------------ aggregate
    arm_names: list[str] = []
    for r in rows:
        for a in r["recall"]:
            if a not in arm_names:
                arm_names.append(a)

    strata: dict[str, dict[str, Any]] = {}
    for pair in sorted({r["pair"] for r in rows}):
        sub = [r for r in rows if r["pair"] == pair]
        cell: dict[str, Any] = {"queries": len(sub)}
        for a in arm_names:
            vals = [r["recall"][a] for r in sub if a in r["recall"]]
            cell[a] = {"recall": (sum(vals) / len(vals)) if vals else None, "scored": len(vals)}
        strata[pair] = cell

    macro = {}
    for a in arm_names:
        per_pair = [strata[p][a]["recall"] for p in strata if strata[p][a]["recall"] is not None]
        macro[a] = sum(per_pair) / len(per_pair) if per_pair else None

    # miss anatomy (baseline), per stratum
    anatomy: dict[str, Any] = {}
    for pair in sorted({r["pair"] for r in rows}):
        sub = [r for r in rows if r["pair"] == pair]
        miss_fam: dict[str, int] = {}
        rel_fam: dict[str, int] = {}
        for r in sub:
            for f, n in r["missed_by_family"].items():
                miss_fam[f] = miss_fam.get(f, 0) + n
            for f, n in r["relevant_by_family"].items():
                rel_fam[f] = rel_fam.get(f, 0) + n
        total_miss = sum(miss_fam.values())
        per_arm_fam: dict[str, dict[str, int]] = {}
        for r in sub:
            for a, fm in r.get("missed_by_family_per_arm", {}).items():
                acc = per_arm_fam.setdefault(a, {})
                for f, n in fm.items():
                    acc[f] = acc.get(f, 0) + n
        anatomy[pair] = {
            "relevant_judgments": sum(rel_fam.values()),
            "missed_judgments": total_miss,
            "missed_per_query": total_miss / len(sub),
            "missed_by_family": dict(sorted(miss_fam.items(), key=lambda t: -t[1])),
            "relevant_by_family": dict(sorted(rel_fam.items(), key=lambda t: -t[1])),
            "family_miss_rate": {
                f: miss_fam.get(f, 0) / n for f, n in sorted(rel_fam.items(), key=lambda t: -t[1])
            },
            "missed_by_family_per_arm": {
                a: dict(sorted(v.items(), key=lambda t: -t[1])) for a, v in per_arm_fam.items()
            },
        }

    out = {
        "tool": "oi217_rerank_levers",
        "trust_level": "T1",
        "oi": "OI-217",
        "k": k,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "wall_clock_s": round(time.time() - t_start, 1),
        "environment": {
            "phase": cfg["system"]["phase"],
            "llm_base_url": os.environ.get("KM_LLM_BASE_URL", ""),
            "database": (os.environ.get("KM_DATABASE_URL", "").rsplit("/", 1) or [""])[-1],
            # Session 111 lane rr: the tau APPLIED per engine-reported root, off the
            # PointPathResults (the retired retrieval.tau key is never read).
            "tau_by_root": {root: tau for root, tau in sorted(applied_taus)},
            "rerank_keep_top": int(cfg["retrieval"]["rerank_keep_top"]),
            **selection_environment(doc_first_cuts),
            "fused_top_k": int(cfg["retrieval"]["fused_top_k"]),
            "arm_weights": [
                float(cfg["retrieval"]["arm_weight_dense_text"]),
                float(cfg["retrieval"]["arm_weight_dense_visual"]),
                float(cfg["retrieval"]["arm_weight_fts"]),
            ],
            "hnsw_ef_search": int(cfg["retrieval"]["hnsw_ef_search"]),
            "cache_posture": (
                "embed+rerank via _NoCacheLLM (extra_body cache:no-cache asserted client-side); "
                "generate sent with extra_body={'cache':{'no-cache':True}} (OI-57/OI-118)"
            ),
            "concurrency": args.concurrency,
        },
        "note": (
            "Arms B/C re-rerank the SAME pass-A fused pool with a different query string; "
            "arms D re-order the pass-A scores offline (zero model calls). A2 is an "
            "independent full point-path pass = the noise floor. Levers are applied by QUERY "
            "LANGUAGE, never by pair, because production cannot know the target doc language."
        ),
        "arms": arm_names,
        "macro_recall": macro,
        "strata": strata,
        "miss_anatomy": anatomy,
        "errors": errors,
        "per_query": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"\n# oi217_rerank_levers -> {args.out}  ({out['wall_clock_s']}s)", file=sys.stderr)
    hdr = "arm".ljust(22) + "".join(p.rjust(10) for p in sorted(strata)) + "macro".rjust(10)
    print("# " + hdr, file=sys.stderr)
    for a in arm_names:
        line = a.ljust(22)
        for p in sorted(strata):
            v = strata[p][a]["recall"]
            line += (f"{v:.4f}" if v is not None else "--").rjust(10)
        line += (f"{macro[a]:.4f}" if macro[a] is not None else "--").rjust(10)
        print("# " + line, file=sys.stderr)
    if errors:
        print(f"# {len(errors)} errors recorded", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
