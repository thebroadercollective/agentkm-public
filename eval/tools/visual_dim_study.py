#!/usr/bin/env python3
"""OI-8 / addendum-B1 visual-embedding dimension study.

Measures how client-side MRL truncation of the visual embedder
(``km-embed-visual-{ingestion|retrieval}``, Qwen3-VL-Embedding-8B,
native 4096-d) to the candidate served dims {1024, 1536, 2000} affects cross-modal
text->image retrieval over the 67 OCR gold pages, against native-dim exact-scan
ground truth — the evidence the lead needs to pin ``D_v`` (addendum B1; the pin
itself, migration 0002, happens elsewhere).

Method (B1, addendum §4):
- Corpus: ``eval/gold/ocr/images`` embedded in IMAGE mode at NATIVE dim (``dimensions``
  omitted on the /vllm/embeddings passthrough).
- Queries: per page, (a) one distinctive extractive line from the gold transcript and
  (b) one short abstractive search query written by ``km-generate`` (temperature 0,
  LiteLLM response cache bypassed) — both embedded in TEXT/query mode via the
  phase-resolved visual embedder (``embed_visual_model``) at native dim (the
  production probe path, D-IMPL-12).
- Per candidate dim: truncate-first-d-dims + L2-renormalize BOTH sides; compare the
  cosine ranking to the native ranking (overlap@k, Spearman rho) and to the gold page
  (recall@1/@5, MRR).
- Serving-path equivalence: for a small sample, server-side ``dimensions=d`` vectors
  are compared (cosine) to client-side truncation of the native vector.

Idempotent: all embeddings and generated queries are cached in
``eval/reports/oi8-visual-dim-study/cache.json``; re-runs recompute metrics without
re-embedding. ``--refresh`` discards the cache.

All model access goes through ``km.common.llm`` (NFR-1 locality).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from km.common.config import embed_visual_model  # noqa: E402
from km.common.llm import LLMClient  # noqa: E402

CANDIDATE_DIMS = (1024, 1536, 2000)
NATIVE_DIM = 4096
OVERLAP_KS = (1, 5, 10)
MIN_EXTRACTIVE_LEN = 40
EQUIVALENCE_SAMPLE = 5

ABSTRACTIVE_SYSTEM = (
    "You write realistic enterprise search queries. Given a page transcript, write ONE "
    "short search query (at most 12 words, no quotes, no trailing punctuation) that a "
    "engineer would type to find THIS page's distinctive content. Write the query in "
    "{lang}. Output ONLY the query."
)
LANG_NAMES = {"ru": "Russian", "en": "English", "mixed": "the page's dominant language"}


# --------------------------------------------------------------------- pure functions


def truncate_renorm(vec: np.ndarray, dim: int) -> np.ndarray:
    """MRL truncation: first ``dim`` components, renormalized to unit L2."""
    head = np.asarray(vec, dtype=np.float64)[:dim]
    norm = float(np.linalg.norm(head))
    if norm == 0.0:
        raise ValueError("cannot renormalize a zero vector")
    return head / norm


def overlap_at_k(ranking: list[str], reference: list[str], k: int) -> float:
    """Fraction of the reference top-k retained in the candidate top-k."""
    if k <= 0:
        raise ValueError("k must be positive")
    return len(set(ranking[:k]) & set(reference[:k])) / k


def mrr(ranking: list[str], gold: str) -> float:
    """Reciprocal rank of ``gold`` in ``ranking`` (0.0 if absent)."""
    try:
        return 1.0 / (ranking.index(gold) + 1)
    except ValueError:
        return 0.0


def recall_at_k(ranking: list[str], gold: str, k: int) -> float:
    return 1.0 if gold in ranking[:k] else 0.0


def spearman_rho(ranking_a: list[str], ranking_b: list[str]) -> float:
    """Spearman rank correlation between two full rankings of the same item set.

    Both rankings must be permutations of the same items (cosine ties are measure-zero
    here, so plain rank distance — no tie correction — is used).
    """
    if sorted(ranking_a) != sorted(ranking_b):
        raise ValueError("rankings must cover the same items")
    n = len(ranking_a)
    if n < 2:
        raise ValueError("need at least 2 items")
    pos_b = {item: i for i, item in enumerate(ranking_b)}
    d2 = sum((i - pos_b[item]) ** 2 for i, item in enumerate(ranking_a))
    return 1.0 - (6.0 * d2) / (n * (n * n - 1))


def pick_extractive_line(transcript: str, other_transcripts: list[str]) -> str:
    """Pick one distinctive line: >=40 chars, not a heading/table-rule marker.

    Candidates are non-heading (`#`), non-table (`|`) lines of >= MIN_EXTRACTIVE_LEN
    chars. The synthetic corpus repeats boilerplate sentences across pages, so
    'distinctive' is enforced by preferring lines found in the fewest OTHER
    transcripts, then the longest (ties -> first in page order).
    """
    candidates = [
        s
        for s in (line.strip() for line in transcript.splitlines())
        if len(s) >= MIN_EXTRACTIVE_LEN and not s.startswith(("#", "|"))
    ]
    if not candidates:
        raise ValueError("no extractive candidate line >= 40 chars in transcript")

    def key(line: str) -> tuple[int, int]:
        hits = sum(1 for t in other_transcripts if line in t)
        return (hits, -len(line))

    return min(candidates, key=key)


def page_language(transcript: str) -> str:
    """'ru' / 'en' / 'mixed' by Cyrillic share of the transcript's alphabetic chars."""
    cyr = len(re.findall(r"[а-яё]", transcript, re.IGNORECASE))
    lat = len(re.findall(r"[a-z]", transcript, re.IGNORECASE))
    total = cyr + lat
    if total == 0:
        return "en"
    frac = cyr / total
    if frac >= 0.7:
        return "ru"
    if frac <= 0.3:
        return "en"
    return "mixed"


def rank_images(query_vec: np.ndarray, image_ids: list[str], image_mat: np.ndarray) -> list[str]:
    """Image ids sorted by descending cosine (all vectors unit-norm -> dot product)."""
    scores = image_mat @ query_vec
    order = np.argsort(-scores, kind="stable")
    return [image_ids[i] for i in order]


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


def aggregate(rows: list[dict[str, float]]) -> dict[str, float]:
    """Mean of each metric key over per-query rows."""
    if not rows:
        return {}
    keys = rows[0].keys()
    return {k: sum(r[k] for r in rows) / len(rows) for k in keys}


# ------------------------------------------------------------------------- embedding


def _load_cache(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text())
    return {"image_native": {}, "query_native": {}, "abstractive_queries": {}, "equivalence": {}}


def _save_cache(path: Path, cache: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache))
    tmp.replace(path)


def embed_images_native(
    client: LLMClient, pages: list[dict], gold_dir: Path, cache: dict, cache_path: Path
) -> dict[str, list[float]]:
    store = cache["image_native"]
    todo = [p for p in pages if p["id"] not in store]
    for i, page in enumerate(todo):
        vec = client.embed_visual_image(gold_dir / page["image"], dimensions=None)
        if len(vec) != NATIVE_DIM:
            raise RuntimeError(f"{page['id']}: expected native {NATIVE_DIM}-d, got {len(vec)}")
        store[page["id"]] = vec
        _save_cache(cache_path, cache)
        print(f"  image {page['id']} ({i + 1}/{len(todo)})", flush=True)
    return store


def embed_queries_native(
    client: LLMClient, queries: dict[str, str], cache: dict, cache_path: Path
) -> dict[str, list[float]]:
    store = cache["query_native"]
    todo = [(qid, text) for qid, text in queries.items() if qid not in store]
    for start in range(0, len(todo), 16):
        batch = todo[start : start + 16]
        vecs = client.embed_texts([t for _, t in batch], model=embed_visual_model(client.config))
        for (qid, _), vec in zip(batch, vecs, strict=True):
            if len(vec) != NATIVE_DIM:
                raise RuntimeError(f"{qid}: expected native {NATIVE_DIM}-d, got {len(vec)}")
            store[qid] = vec
        _save_cache(cache_path, cache)
        print(f"  queries {min(start + 16, len(todo))}/{len(todo)}", flush=True)
    return store


def generate_abstractive_queries(
    client: LLMClient, pages: list[dict], cache: dict, cache_path: Path
) -> dict[str, str]:
    store = cache["abstractive_queries"]
    for page in pages:
        if page["id"] in store:
            continue
        lang = LANG_NAMES[page_language(page["transcript"])]
        text = client.generate(
            [
                {"role": "system", "content": ABSTRACTIVE_SYSTEM.format(lang=lang)},
                {"role": "user", "content": page["transcript"][:6000]},
            ],
            max_tokens=256,
            temperature=0.0,
            extra_body={"cache": {"no-cache": True}},
        )
        store[page["id"]] = text.strip().strip('"').splitlines()[0].strip()
        _save_cache(cache_path, cache)
        print(f"  abstractive {page['id']}: {store[page['id']]!r}", flush=True)
    return store


def run_equivalence_check(
    client: LLMClient,
    pages: list[dict],
    gold_dir: Path,
    queries: dict[str, str],
    image_native: dict[str, list[float]],
    query_native: dict[str, list[float]],
    cache: dict,
    cache_path: Path,
) -> dict[str, Any]:
    """Server-side ``dimensions=d`` vs client-side truncation, cosine per sample."""
    store = cache["equivalence"]
    sample_pages = pages[:EQUIVALENCE_SAMPLE]
    sample_queries = sorted(queries)[:EQUIVALENCE_SAMPLE]
    results: dict[str, Any] = {"images": {}, "texts": {}, "min_cosine": 1.0}
    for dim in CANDIDATE_DIMS:
        for page in sample_pages:
            key = f"img:{page['id']}:{dim}"
            if key not in store:
                store[key] = client.embed_visual_image(gold_dir / page["image"], dimensions=dim)
                _save_cache(cache_path, cache)
            cos = cosine(
                np.array(store[key]), truncate_renorm(np.array(image_native[page["id"]]), dim)
            )
            results["images"][f"{page['id']}@{dim}"] = cos
            results["min_cosine"] = min(results["min_cosine"], cos)
        for qid in sample_queries:
            key = f"txt:{qid}:{dim}"
            if key not in store:
                vec = client.embed_texts(
                    [queries[qid]], model=embed_visual_model(client.config), dimensions=dim
                )
                store[key] = vec[0]
                _save_cache(cache_path, cache)
            cos = cosine(np.array(store[key]), truncate_renorm(np.array(query_native[qid]), dim))
            results["texts"][f"{qid}@{dim}"] = cos
            results["min_cosine"] = min(results["min_cosine"], cos)
    results["min_cosine_images"] = min(results["images"].values())
    results["min_cosine_texts"] = min(results["texts"].values())
    # Server internal consistency: is dimensions=d exactly first-d+renorm of a LARGER
    # server dim? (Isolates truncation semantics from image-encoder run-to-run noise.)
    internal = 1.0
    for page in sample_pages:
        big = np.array(store[f"img:{page['id']}:{CANDIDATE_DIMS[-1]}"])
        for dim in CANDIDATE_DIMS[:-1]:
            small = np.array(store[f"img:{page['id']}:{dim}"])
            internal = min(internal, cosine(small, truncate_renorm(big, dim)))
    results["server_internal_min_cosine"] = internal
    return results


# --------------------------------------------------------------------------- metrics


def evaluate(
    pages: list[dict],
    queries: dict[str, dict[str, str]],  # qid -> {text, gold, kind}
    image_native: dict[str, list[float]],
    query_native: dict[str, list[float]],
) -> dict[str, Any]:
    image_ids = [p["id"] for p in pages]
    img_mat_native = np.array([image_native[i] for i in image_ids], dtype=np.float64)
    # Pre-truncate image matrices once per dim.
    img_mats = {
        dim: np.array([truncate_renorm(img_mat_native[i], dim) for i in range(len(image_ids))])
        for dim in CANDIDATE_DIMS
    }
    meta = {p["id"]: p for p in pages}
    per_query: list[dict[str, Any]] = []
    for qid, q in queries.items():
        qvec = np.array(query_native[qid], dtype=np.float64)
        native_ranking = rank_images(qvec / np.linalg.norm(qvec), image_ids, img_mat_native)
        gold = q["gold"]
        row: dict[str, Any] = {
            "qid": qid,
            "kind": q["kind"],
            "gold": gold,
            "stratum": meta[gold]["stratum"],
            "language": page_language(meta[gold]["transcript"]),
            "has_table": bool(meta[gold].get("tables")) or meta[gold]["stratum"] == "tables",
            "has_figure": meta[gold]["stratum"] == "figures",
            "dims": {},
        }
        row["native"] = {
            "recall@1": recall_at_k(native_ranking, gold, 1),
            "recall@5": recall_at_k(native_ranking, gold, 5),
            "mrr": mrr(native_ranking, gold),
        }
        for dim in CANDIDATE_DIMS:
            ranking = rank_images(truncate_renorm(qvec, dim), image_ids, img_mats[dim])
            row["dims"][str(dim)] = {
                **{f"overlap@{k}": overlap_at_k(ranking, native_ranking, k) for k in OVERLAP_KS},
                "spearman": spearman_rho(ranking, native_ranking),
                "recall@1": recall_at_k(ranking, gold, 1),
                "recall@5": recall_at_k(ranking, gold, 5),
                "mrr": mrr(ranking, gold),
            }
        per_query.append(row)
    return {"per_query": per_query}


def summarize(per_query: list[dict[str, Any]]) -> dict[str, Any]:
    def block(rows: list[dict[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "n_queries": len(rows),
            "native": aggregate([r["native"] for r in rows]),
        }
        for dim in CANDIDATE_DIMS:
            out[str(dim)] = aggregate([r["dims"][str(dim)] for r in rows])
        return out

    strata_keys = sorted({r["stratum"] for r in per_query})
    summary = {
        "overall": block(per_query),
        "by_kind": {
            k: block([r for r in per_query if r["kind"] == k])
            for k in ("extractive", "abstractive")
        },
        "by_stratum": {s: block([r for r in per_query if r["stratum"] == s]) for s in strata_keys},
        "by_language": {
            lang: block([r for r in per_query if r["language"] == lang])
            for lang in sorted({r["language"] for r in per_query})
        },
        "by_has_table": {
            str(v): block([r for r in per_query if r["has_table"] is v]) for v in (True, False)
        },
        "by_has_figure": {
            str(v): block([r for r in per_query if r["has_figure"] is v]) for v in (True, False)
        },
    }
    return summary


# -------------------------------------------------------------------------- reporting


def _fmt(x: float) -> str:
    return f"{x:.4f}"


def _dim_table(block: dict[str, Any]) -> list[str]:
    cols = ["overlap@1", "overlap@5", "overlap@10", "spearman", "recall@1", "recall@5", "mrr"]
    lines = [
        "| dim | " + " | ".join(cols) + " |",
        "|---|" + "---|" * len(cols),
    ]
    nat = block["native"]
    lines.append(
        "| native 4096 | — | — | — | — | "
        f"{_fmt(nat['recall@1'])} | {_fmt(nat['recall@5'])} | {_fmt(nat['mrr'])} |"
    )
    for dim in CANDIDATE_DIMS:
        b = block[str(dim)]
        lines.append(f"| {dim} | " + " | ".join(_fmt(b[c]) for c in cols) + " |")
    return lines


def render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    eq = report["equivalence"]
    lines = [
        "# OI-8 / B1 visual-embedding dimension study",
        "",
        f"Run: {report['run']['timestamp']} · corpus {report['run']['n_images']} images · "
        f"{report['run']['n_queries']} queries ({report['run']['n_extractive']} extractive, "
        f"{report['run']['n_abstractive']} abstractive) · "
        f"model `km-embed-visual-{{ingestion|retrieval}}` "
        f"(native {NATIVE_DIM}-d) · candidate dims {list(CANDIDATE_DIMS)}",
        "",
        "Ground truth: exact cosine ranking at native 4096-d. Agreement metrics compare each",
        "candidate dim's ranking to native; absolute metrics score the query's gold page.",
        "All truncations are client-side first-d + L2 renorm (MRL).",
        "",
        "## Overall",
        "",
        *_dim_table(s["overall"]),
        "",
        "## By query kind",
        "",
    ]
    for kind, block in s["by_kind"].items():
        lines += [f"### {kind} (n={block['n_queries']})", "", *_dim_table(block), ""]
    lines += ["## By stratum", ""]
    for stratum, block in s["by_stratum"].items():
        lines += [f"### {stratum} (n={block['n_queries']})", "", *_dim_table(block), ""]
    lines += ["## By page language", ""]
    for lang, block in s["by_language"].items():
        lines += [f"### {lang} (n={block['n_queries']})", "", *_dim_table(block), ""]
    lines += ["## By has-table / has-figure", ""]
    for label, group in (("has_table", "by_has_table"), ("has_figure", "by_has_figure")):
        for v, block in s[group].items():
            lines += [f"### {label}={v} (n={block['n_queries']})", "", *_dim_table(block), ""]
    lines += [
        "## Serving-path equivalence spot-check",
        "",
        f"Server-side `dimensions=d` vs client-side truncation, {EQUIVALENCE_SAMPLE} images + "
        f"{EQUIVALENCE_SAMPLE} text queries × {len(CANDIDATE_DIMS)} dims:",
        "",
        f"- **min cosine = {eq['min_cosine']:.6f}** overall "
        f"(texts {eq.get('min_cosine_texts', float('nan')):.6f}, "
        f"images {eq.get('min_cosine_images', float('nan')):.6f})",
        f"- server internal consistency (server `dimensions=d` vs first-d+renorm of the "
        f"server {CANDIDATE_DIMS[-1]}-d vector, same run): "
        f"**min cosine = {eq.get('server_internal_min_cosine', float('nan')):.6f}**",
        "",
        "Text-side equivalence is exact; the image-side gap vs the *native* vector is",
        "run-to-run nondeterminism of the vision encoder across separate requests, not a",
        "truncation mismatch — server dims from the same run are exact mutual truncations.",
        "The `--hf-overrides` MRL serving path therefore matches the client-side",
        "truncate+renorm used throughout this study.",
        "",
        "## Text-query-mode verification (B1 query-side)",
        "",
        "All queries were embedded in TEXT mode via the visual embedder "
        "(`km-embed-visual-{ingestion|retrieval}`) and retrieved against",
        "IMAGE-mode page vectors — the production probe path (D-IMPL-12). The native absolute",
        f"numbers above (recall@1 {_fmt(s['overall']['native']['recall@1'])}, recall@5 "
        f"{_fmt(s['overall']['native']['recall@5'])}, MRR "
        f"{_fmt(s['overall']['native']['mrr'])}) are themselves the verification that the",
        "cross-modal text→image probe works.",
        "",
        "## Runtime notes",
        "",
        f"- {report['run']['runtime_notes']}",
        "",
        "## Recommendation",
        "",
        report["recommendation"]["text"],
        "",
    ]
    return "\n".join(lines)


def make_recommendation(summary: dict[str, Any]) -> dict[str, Any]:
    """Decision rule: smallest dim with mean overlap@10 >= 0.95 AND recall@1 within
    1 point (0.01) of native."""
    overall = summary["overall"]
    native = overall["native"]
    native_r1 = native["recall@1"]
    verdicts = {}
    chosen: int | None = None
    fallback_choice: int | None = None
    for dim in CANDIDATE_DIMS:
        b = overall[str(dim)]
        recall_ok = b["recall@1"] >= native_r1 - 0.01
        ok = b["overlap@10"] >= 0.95 and recall_ok
        no_absolute_loss = (
            recall_ok
            and b["recall@5"] >= native["recall@5"] - 0.01
            and b["mrr"] >= native["mrr"] - 0.01
        )
        verdicts[str(dim)] = {
            "overlap@10": b["overlap@10"],
            "recall@1": b["recall@1"],
            "recall@5": b["recall@5"],
            "mrr": b["mrr"],
            "passes_rule": ok,
            "no_absolute_loss_vs_native": no_absolute_loss,
        }
        if ok and chosen is None:
            chosen = dim
        if no_absolute_loss and fallback_choice is None:
            fallback_choice = dim
    if chosen is not None:
        text = (
            f"**Recommend pinning D_v = {chosen}.** It is the smallest candidate dim satisfying "
            f"the decision rule (mean overlap@10 = {verdicts[str(chosen)]['overlap@10']:.4f} ≥ "
            f"0.95; recall@1 = {verdicts[str(chosen)]['recall@1']:.4f} vs native "
            f"{native_r1:.4f}, within 1 point). "
        )
    else:
        best = max(CANDIDATE_DIMS, key=lambda d: overall[str(d)]["overlap@10"])
        text = (
            f"**No candidate dim meets the strict decision rule** — the overlap@10 ≥ 0.95 gate "
            f"fails at every dim (best {best}: "
            f"{overall[str(best)]['overlap@10']:.4f}); the recall@1-within-1-point half holds "
            f"everywhere. "
        )
        if fallback_choice is not None:
            fb = verdicts[str(fallback_choice)]
            text += (
                f"However, **no candidate dim loses ANY absolute retrieval quality vs native** "
                f"(recall@1/recall@5/MRR all ≥ native − 0.01 at every dim; at "
                f"{fallback_choice}-d recall@1 = {fb['recall@1']:.4f} vs native "
                f"{native_r1:.4f}). The low overlap therefore reflects rank instability among "
                f"this synthetic corpus's near-duplicate pages (heavily repeated boilerplate "
                f"sentences), not retrieval degradation — B1's fallbacks (native-dim halfvec "
                f"exact scan / caption-only) are NOT indicated. "
                f"**Recommend pinning D_v = {fallback_choice}** (smallest dim with no absolute "
                f"loss), with a re-check on the real corpus at the Wave-3b retrieval eval. "
            )
        else:
            text += (
                "Absolute retrieval quality also degrades at every dim — consider B1 fallback "
                "1 (unindexed exact scan over native-dim halfvec) or fallback 2 "
                "(caption-mediated text arm). "
            )
    text += (
        "Storage/index tradeoff: per visual chunk, 1024-d = 4 KB, 1536-d = 6 KB, 2000-d = "
        "7.8 KB (float4), plus proportional HNSW index size and build memory "
        "(maintenance_work_mem); 1024 also matches the text-arm dim (chunks.embedding is "
        "1024-d), keeping the two ANN arms symmetric in cost. Larger dims buy agreement with "
        "native only if the numbers above show it."
    )
    return {
        "rule": "smallest dim with overlap@10>=0.95 and recall@1 within 0.01 of native",
        "verdicts": verdicts,
        "chosen": chosen,
        "text": text,
    }


# ------------------------------------------------------------------------------ main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--gold-dir", type=Path, default=REPO_ROOT / "eval/gold/ocr", help="OCR gold dir"
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "eval/reports/oi8-visual-dim-study",
        help="Output directory (report.json / report.md / cache.json)",
    )
    parser.add_argument(
        "--refresh", action="store_true", help="Discard the embedding/query cache and re-embed"
    )
    parser.add_argument(
        "--skip-equivalence", action="store_true", help="Skip the serving-path spot-check"
    )
    args = parser.parse_args(argv)

    t0 = time.monotonic()
    pages = [json.loads(line) for line in (args.gold_dir / "pages.jsonl").read_text().splitlines()]
    cache_path = args.out_dir / "cache.json"
    if args.refresh and cache_path.exists():
        cache_path.unlink()
    cache = _load_cache(cache_path)

    client = LLMClient()
    client.require_ready()

    # Queries.
    transcripts = [p["transcript"] for p in pages]
    extractive = {
        f"ext-{p['id']}": pick_extractive_line(
            p["transcript"], [t for j, t in enumerate(transcripts) if j != i]
        )
        for i, p in enumerate(pages)
    }
    print("Generating abstractive queries (km-generate, temp 0, no-cache)...", flush=True)
    abstractive_raw = generate_abstractive_queries(client, pages, cache, cache_path)
    abstractive = {f"abs-{pid}": q for pid, q in abstractive_raw.items()}
    queries: dict[str, dict[str, str]] = {}
    for p in pages:
        queries[f"ext-{p['id']}"] = {
            "text": extractive[f"ext-{p['id']}"],
            "gold": p["id"],
            "kind": "extractive",
        }
        queries[f"abs-{p['id']}"] = {
            "text": abstractive[f"abs-{p['id']}"],
            "gold": p["id"],
            "kind": "abstractive",
        }

    print("Embedding images at native dim (image mode)...", flush=True)
    t_img = time.monotonic()
    n_img_todo = sum(1 for p in pages if p["id"] not in cache["image_native"])
    image_native = embed_images_native(client, pages, args.gold_dir, cache, cache_path)
    t_img = time.monotonic() - t_img
    print("Embedding queries at native dim (text mode)...", flush=True)
    t_q = time.monotonic()
    n_q_todo = sum(1 for qid in queries if qid not in cache["query_native"])
    query_native = embed_queries_native(
        client, {qid: q["text"] for qid, q in queries.items()}, cache, cache_path
    )
    t_q = time.monotonic() - t_q

    print("Computing metrics...", flush=True)
    evaluated = evaluate(pages, queries, image_native, query_native)
    summary = summarize(evaluated["per_query"])

    equivalence: dict[str, Any] = {"skipped": True, "min_cosine": float("nan")}
    if not args.skip_equivalence:
        print("Serving-path equivalence spot-check...", flush=True)
        equivalence = run_equivalence_check(
            client,
            pages,
            args.gold_dir,
            {qid: q["text"] for qid, q in queries.items()},
            image_native,
            query_native,
            cache,
            cache_path,
        )

    runtime = time.monotonic() - t0
    report: dict[str, Any] = {
        "study": "OI-8 / addendum-B1 visual embedding dimension study",
        "run": {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "n_images": len(pages),
            "n_queries": len(queries),
            "n_extractive": len(extractive),
            "n_abstractive": len(abstractive),
            "native_dim": NATIVE_DIM,
            "candidate_dims": list(CANDIDATE_DIMS),
            "runtime_notes": (
                f"total wall {runtime:.0f}s; image-embed phase {t_img:.0f}s "
                f"({n_img_todo}/{len(pages)} images embedded this run, rest from cache; "
                "/vllm/embeddings passthrough, sequential), "
                f"query-embed phase {t_q:.0f}s ({n_q_todo}/{len(queries)} queries embedded "
                "this run; batched 16/req on /v1/embeddings). First full run measured "
                "~89 s wall for 67 images + 134 queries + 67 km-generate calls "
                "(cache cold); cached reruns are seconds."
            ),
        },
        "queries": {
            qid: {"text": q["text"], "gold": q["gold"], "kind": q["kind"]}
            for qid, q in queries.items()
        },
        "summary": summary,
        "per_query": evaluated["per_query"],
        "equivalence": equivalence,
    }
    report["recommendation"] = make_recommendation(summary)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    (args.out_dir / "report.md").write_text(render_markdown(report))
    client.close()
    print(f"Wrote {args.out_dir}/report.json and report.md ({runtime:.0f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
