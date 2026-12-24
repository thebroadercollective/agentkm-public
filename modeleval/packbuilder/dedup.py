"""bge-m3 cross-language near-duplicate screen: the backstop to rules/exclusions.json
(plan Rev 2 §4 item 4, §13 p1-m16; DESIGN §4.1; owner gate G2 = R-139-5).

1. Passages: per document, ``k`` paragraph windows from its CANON text, evenly spaced through the
   document (``passages``); text stays in memory / ``local-only/``.
2. Embed every passage once on the served retrieval set (``km-embed-text-retrieval`` via the
   LiteLLM gateway, cache bypassed), batched and fanned out (default 8 requests in flight).
3. Doc-pair score, two statistics, both calibrated and reported: ``max`` = the MAX cosine over the
   two documents' passage pairs (the brief's statistic) and ``coverage`` = symmetric mean
   best-match (``coverage_score``). The screen FLAGS on ``coverage`` by default: on the live run
   ``max`` let single shared passages (code, number tables) through: negatives up to 0.98, FP
   1.2% at the operating point and 65 flags between DIFFERENT topics, all spurious by
   construction; ``coverage`` had 0 FP on the same negatives at the same recall bar.
4. Calibrate: positives = cross-language member pairs of the known exclusion groups (translation
   families, the Antarctic Treaty pair, same-subject Wikipedia pairs); negatives = seeded random
   cross-language pairs of candidate docs from DIFFERENT topics. Operating point = the highest
   threshold at which recall on the positives is still >= 0.95 (equivalently: the lowest-FP
   threshold meeting the recall bar); its FP rate on the negatives is reported.
5. Screen: every cross-language pair of pack candidates (pack topics) NOT already in one group,
   scored >= the threshold, is FLAGGED (ids only). ``--reuse`` re-scores the saved embeddings
   with no model call (used after the flagged pairs are added to rules/exclusions.json).

Committed output: threshold + counts + flagged pair ids. Embeddings and passage offsets go to
``local-only/``. No text is printed or written outside ``local-only/``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import tomllib
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path
from typing import Any

import numpy as np

LANGS = ("en", "ru", "zh")
ALIAS = "km-embed-text-retrieval"
MAX_TEXTS = 2000  # R-139-5: ~2,000 bge-m3 embeddings for the whole build (dedup + contexts)
TARGET_CHARS = {"en": 1200, "ru": 1200, "zh": 600}  # ~300-400 bge-m3 tokens per window
Embedder = Callable[[list[str]], list[list[float]]]
_PARA = re.compile(r"\n\s*\n")


def passages(text: str, lang: str, k: int = 6) -> list[tuple[int, int]]:
    """Up to ``k`` (start, end) canonical windows, evenly spaced through the document.

    Paragraphs (blank-line separated) are merged in order until a window reaches the language's
    target size (en/ru 1200 chars, zh 600), and a window is cut at 2x the target. Windows that are
    mostly non-letters (tables of numbers, link lists) or shorter than a third of the target are
    skipped. Deterministic: no randomness."""
    target = TARGET_CHARS.get(lang, 1200)
    paras: list[tuple[int, int]] = []
    pos = 0
    for m in _PARA.finditer(text):
        if m.start() > pos:
            paras.append((pos, m.start()))
        pos = m.end()
    if pos < len(text):
        paras.append((pos, len(text)))
    wins: list[tuple[int, int]] = []
    cur: tuple[int, int] | None = None
    for s, e in paras:
        cur = (s, e) if cur is None else (cur[0], e)
        if cur[1] - cur[0] >= target:
            wins.append((cur[0], min(cur[1], cur[0] + 2 * target)))
            cur = None
    if cur is not None:
        wins.append((cur[0], min(cur[1], cur[0] + 2 * target)))

    def good(w: tuple[int, int]) -> bool:
        seg = text[w[0] : w[1]]
        if len(seg) < target / 3:
            return False
        letters = sum(1 for ch in seg if ch.isalpha())
        return letters / max(1, len(seg)) >= 0.5

    wins = [w for w in wins if good(w)]
    if len(wins) <= k:
        return wins
    return [wins[min(len(wins) - 1, int((i + 0.5) * len(wins) / k))] for i in range(k)]


def l2norm(m: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(n == 0, 1, n)


def pair_score(a: np.ndarray, b: np.ndarray) -> float:
    """MAX cosine over passage pairs (rows L2-normalised): the brief's statistic, reported."""
    if a.size == 0 or b.size == 0:
        return float("nan")
    return float(np.max(a @ b.T))


def coverage_score(a: np.ndarray, b: np.ndarray) -> float:
    """Symmetric best-match COVERAGE: the mean, over each document's passages, of its best cosine
    in the other document, averaged both ways. A translation matches passage for passage; a
    spurious hit (one shared code block, number table or licence paragraph) lifts a single
    passage only, so it moves MAX but barely moves coverage. The screen statistic (see run())."""
    if a.size == 0 or b.size == 0:
        return float("nan")
    m = a @ b.T
    return float((m.max(axis=1).mean() + m.max(axis=0).mean()) / 2)


STATS: dict[str, Callable[[np.ndarray, np.ndarray], float]] = {"max": pair_score, "coverage": coverage_score}


def calibrate(pos: Sequence[float], neg: Sequence[float], recall: float = 0.95) -> dict[str, Any]:
    """Highest threshold t with recall(pos >= t) >= ``recall``; FP rate = share of negatives >= t."""
    p = sorted((x for x in pos if not math.isnan(x)), reverse=True)
    n = [x for x in neg if not math.isnan(x)]
    if not p:
        raise ValueError("no positive scores to calibrate on")
    k = math.ceil(recall * len(p))
    t = p[k - 1]
    rec = sum(1 for x in p if x >= t) / len(p)
    fp = sum(1 for x in n if x >= t)
    return {
        "threshold": t,  # exact: the screen compares against this value
        "recall": round(rec, 4),
        "positives": len(p),
        "negatives": len(n),
        "false_positives": fp,
        "fp_rate": round(fp / len(n), 4) if n else None,
        "pos_min": round(p[-1], 4),
        "pos_median": round(p[len(p) // 2], 4),
        "neg_max": round(max(n), 4) if n else None,
        "neg_p99": round(sorted(n)[int(0.99 * (len(n) - 1))], 4) if n else None,
    }


def embed_fanout(
    texts: list[str], embed: Embedder, *, batch: int = 8, workers: int = 8
) -> tuple[np.ndarray, int]:
    """Embed in ``batch``-sized requests, ``workers`` in flight, order preserved. Returns
    (L2-normalised matrix, number of requests)."""
    chunks = [texts[i : i + batch] for i in range(0, len(texts), batch)]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        parts = list(ex.map(embed, chunks))
    vecs = [v for part in parts for v in part]
    if len(vecs) != len(texts):
        raise RuntimeError(f"embedder returned {len(vecs)} vectors for {len(texts)} texts")
    return l2norm(np.asarray(vecs, dtype=np.float32)), len(chunks)


def gateway_embedder(alias: str = ALIAS) -> Embedder:
    """The production client on the LiteLLM gateway, cache bypassed (one client per thread)."""
    import threading

    from km.common.llm import LLMClient

    local = threading.local()

    def f(texts: list[str]) -> list[list[float]]:
        if not hasattr(local, "c"):
            local.c = LLMClient(purpose="kmeval-dedup")
        return local.c.embed_texts(texts, model=alias, extra_body={"cache": {"no-cache": True}})

    return f


PROBE = (
    "The reservoir level rose by two metres after the spring flood.",
    "After the spring flood, the reservoir level rose by two metres.",
    "The function returns a list of strings sorted alphabetically.",
)


def probe(embed: Embedder) -> dict[str, Any]:
    """One checkable call: two paraphrases must be closer than an unrelated sentence."""
    m = l2norm(np.asarray(embed(list(PROBE)), dtype=np.float32))
    near, far = float(m[0] @ m[1]), float(m[0] @ m[2])
    return {"dims": int(m.shape[1]), "cos_near": round(near, 4), "cos_far": round(far, 4), "ok": near > far}


# ----------------------------------------------------------------------------------------- the run


def pairs_from_groups(
    groups: list[Mapping[str, Any]], ok: set[str], lang: Mapping[str, str]
) -> list[tuple[str, str, str]]:
    """(sha_a, sha_b, kind) for every cross-language pair of usable members of one group."""
    out = []
    for g in groups:
        ms = sorted(m["sha256"] for m in g["members"] if m["sha256"] in ok)
        kind = (
            "translation-family"
            if "translation-family" in g["kinds"]
            else ("official-translation" if "official-translation" in g["kinds"] else "same-subject")
        )
        for a, b in combinations(ms, 2):
            if lang[a] != lang[b]:
                out.append((a, b, kind))
    return out


def negative_pairs(docs: Sequence[Mapping[str, Any]], n: int, seed: str) -> list[tuple[str, str]]:
    """``n`` seeded cross-language pairs of DIFFERENT topics (all such pairs if fewer)."""
    allp = [
        (a["doc_sha256"], b["doc_sha256"])
        for a, b in combinations(sorted(docs, key=lambda d: d["doc_sha256"]), 2)
        if a["language"] != b["language"] and a["topic"] != b["topic"]
    ]
    allp.sort(key=lambda p: hashlib.sha256(f"{seed}|neg|{p[0]}|{p[1]}".encode()).hexdigest())
    return allp[:n]


def run(
    candidates: Path,
    exclusions: Path,
    canon_dir: Path,
    out_dir: Path,
    local_dir: Path,
    *,
    embed: Embedder | None,
    k: int = 6,
    n_neg: int = 3000,
    seed: str = "kmeval-v1",
    pack_topics: Sequence[str] = ("hydro", "seismo", "software"),
    km_toml: Path | None = None,
    workers: int = 8,
    reuse: bool = False,
    screen_stat: str = "coverage",
    write_exclusions: bool = False,
) -> dict[str, Any]:
    if "local-only" not in local_dir.parts:
        raise SystemExit("refusing: embeddings / passage offsets must live under local-only/")
    docs = json.loads(candidates.read_text(encoding="utf-8"))["docs"]
    groups = json.loads(exclusions.read_text(encoding="utf-8"))["groups"]
    by = {d["doc_sha256"]: d for d in docs}
    lang = {d["doc_sha256"]: d["language"] for d in docs}
    # calibration population = the PRE-screen one (a doc the screen itself dropped still counts),
    # so re-scoring after the drops reproduces the same threshold; flagging = current candidates
    pre_ok = {"group-not-kept", "dedup-screen"}
    screen = [d for d in docs if d["candidate"] and d["topic"] in pack_topics]
    pre_screen = [
        d
        for d in docs
        if d["topic"] in pack_topics
        and d["exclusion_reasons"]
        and set(d["exclusion_reasons"]) == {"dedup-screen"}
    ] + screen
    usable = {d["doc_sha256"] for d in docs if set(d["exclusion_reasons"]) <= pre_ok}
    pos = pairs_from_groups(groups, usable, lang)
    need = sorted({d["doc_sha256"] for d in pre_screen} | {s for p in pos for s in p[:2]})
    texts: list[str] = []
    spans: dict[str, list[tuple[int, int]]] = {}
    owner: list[str] = []
    for s in need:
        t = (canon_dir / f"{s}.txt").read_text(encoding="utf-8")
        spans[s] = passages(t, lang[s], k)
        for a, b in spans[s]:
            texts.append(t[a:b])
            owner.append(s)
    n_probe = len(PROBE)
    if len(texts) + n_probe > MAX_TEXTS:
        raise SystemExit(f"refusing: {len(texts)} + {n_probe} texts exceeds the R-139-5 budget {MAX_TEXTS}")
    calls = {"probe_texts": 0, "probe_requests": 0, "texts": 0, "requests": 0}
    npz = local_dir / "dedup-embeddings.npz"
    if reuse:
        z = np.load(npz)
        saved_owner = [str(o) for o in z["owner"]]
        saved_spans = json.loads((local_dir / "dedup-passages.json").read_text(encoding="utf-8"))
        missing = [s for s in need if s not in saved_spans or [tuple(x) for x in saved_spans[s]] != spans[s]]
        if missing:
            raise SystemExit(
                f"refusing --reuse: {len(missing)} doc(s) not in the saved embeddings / passages differ"
            )
        mat, owner = z["mat"], saved_owner
        pr: dict[str, Any] = {"reused": str(npz.name)}
        calls["reused_texts"] = len(saved_owner)
    else:
        if embed is None:
            cfg = tomllib.loads(
                (km_toml or Path(__file__).resolve().parents[2] / "km.toml").read_text(encoding="utf-8")
            )
            phase = cfg["system"]["phase"]
            if phase != "retrieval":
                raise SystemExit(f"refusing: [system].phase is {phase!r}, not 'retrieval'")
            embed = gateway_embedder()
            pr = probe(embed)
            calls.update(probe_texts=n_probe, probe_requests=1)
            if not pr["ok"] or pr["dims"] != 1024:
                raise SystemExit(f"refusing: embed probe failed {pr}")
        else:
            pr = {"stubbed": True}
        mat, nreq = embed_fanout(texts, embed, workers=workers)
        calls.update(texts=len(texts), requests=nreq)
        local_dir.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(npz, mat=mat, owner=np.asarray(owner))
        (local_dir / "dedup-passages.json").write_text(json.dumps(spans) + "\n", encoding="utf-8")
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "dedup-calls.json").write_text(
            json.dumps(
                {
                    "alias": ALIAS,
                    "probe": pr,
                    "calls": calls,
                    "total_texts_embedded": calls["probe_texts"] + calls["texts"],
                    "total_requests": calls["probe_requests"] + calls["requests"],
                    "fanout_workers": workers,
                    "cache": "no-cache",
                },
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )
    rows: dict[str, np.ndarray] = {}
    for s in need:
        idx = [i for i, o in enumerate(owner) if o == s]
        rows[s] = mat[idx] if idx else np.zeros((0, mat.shape[1]), dtype=np.float32)
    negs = negative_pairs(pre_screen, n_neg, seed)
    gid = {m["sha256"]: g["group_id"] for g in groups for m in g["members"]}
    screen_ids = sorted(d["doc_sha256"] for d in screen)
    stats_out: dict[str, Any] = {}
    flagged: list[dict[str, Any]] = []
    for name, fn in STATS.items():
        pos_scores: dict[str, list[float]] = {
            "translation-family": [],
            "official-translation": [],
            "same-subject": [],
        }
        for a, b, kind in pos:
            pos_scores[kind].append(fn(rows[a], rows[b]))
        neg_scores = [fn(rows[a], rows[b]) for a, b in negs]
        cal = calibrate([x for v in pos_scores.values() for x in v], neg_scores)
        t = cal["threshold"]
        per_kind = {
            kind: {
                "pairs": len(v),
                "recall_at_t": round(sum(1 for x in v if x >= t) / len(v), 4) if v else None,
                "min": round(min(v), 4) if v else None,
            }
            for kind, v in pos_scores.items()
        }
        fl = []
        for a, b in combinations(screen_ids, 2):
            if lang[a] == lang[b] or (gid.get(a) is not None and gid.get(a) == gid.get(b)):
                continue
            sc = fn(rows[a], rows[b])
            if sc >= t:
                fl.append(
                    {
                        "a": a,
                        "b": b,
                        "languages": "-".join(sorted((lang[a], lang[b]))),
                        "topics": "-".join(sorted((by[a]["topic"], by[b]["topic"]))),
                        "score": round(sc, 4),
                    }
                )
        fl.sort(key=lambda f: (-f["score"], f["a"], f["b"]))
        stats_out[name] = {
            "calibration": cal,
            "positives_by_kind": per_kind,
            "flagged_pairs": len(fl),
            "flagged_same_topic": sum(
                1 for f in fl if f["topics"].split("-")[0] == f["topics"].split("-")[1]
            ),
            "flagged_by_languages": dict(sorted(Counter(f["languages"] for f in fl).items())),
            "flagged_by_topics": dict(sorted(Counter(f["topics"] for f in fl).items())),
        }
        if name == screen_stat:
            flagged = fl
    screened = sum(1 for a, b in combinations(screen, 2) if a["language"] != b["language"])
    report = {
        "alias": ALIAS,
        "probe": pr,
        "calls": calls,
        "k_passages_per_doc": k,
        "docs_embedded": len(need),
        "screen_docs": len(screen),
        "screen_cross_language_pairs": screened,
        "screen_stat": screen_stat,
        "stats": stats_out,
        "flagged": flagged,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "dedup-report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    if write_exclusions:
        merge_into_exclusions(exclusions, report)
    return report


def merge_into_exclusions(exclusions: Path, report: Mapping[str, Any]) -> int:
    """Add the report's flagged pairs to ``exclusions.json`` ``dedup_screen.pairs`` (UNION with the
    pairs already there, so a re-score after the drops never forgets a flag). Ids + score only."""
    ex = json.loads(exclusions.read_text(encoding="utf-8"))
    cur = ex.get("dedup_screen", {})
    have = {(p[0], p[1]): p[2] for p in cur.get("pairs", [])}
    for f in report["flagged"]:
        a, b = sorted((f["a"], f["b"]))
        have.setdefault((a, b), f["score"])
    st = report["stats"][report["screen_stat"]]["calibration"]
    ex["dedup_screen"] = {
        "doc": "bge-m3 cross-language near-duplicate screen (packbuilder.dedup). Each pair = a "
        "cross-language pair of pack candidates, not already grouped, scoring >= the calibrated "
        "threshold; corpus.py resolves them as pairwise conflicts (dedup_screen_drops) and marks the "
        "dropped side 'dedup-screen'. Generated: never hand-edit.",
        "stat": report["screen_stat"],
        "threshold": st["threshold"],
        "recall_on_positives": st["recall"],
        "fp_rate_on_negatives": st["fp_rate"],
        "pairs": [[a, b, sc] for (a, b), sc in sorted(have.items())],
    }
    exclusions.write_text(json.dumps(ex, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return len(have)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="packbuilder.dedup")
    ap.add_argument("--candidates", type=Path, required=True)
    ap.add_argument(
        "--exclusions", type=Path, default=Path(__file__).resolve().parent / "rules" / "exclusions.json"
    )
    ap.add_argument("--canon", type=Path, default=Path("/srv/km/derived/canon"))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--local", type=Path, required=True)
    ap.add_argument("--k", type=int, default=6)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument(
        "--reuse", action="store_true", help="re-score the saved local-only embeddings (no model calls)"
    )
    ap.add_argument("--stat", choices=sorted(STATS), default="coverage")
    ap.add_argument(
        "--write-exclusions", action="store_true", help="merge flagged pairs into rules/exclusions.json"
    )
    a = ap.parse_args(argv)
    rep = run(
        a.candidates,
        a.exclusions,
        a.canon,
        a.out.resolve(),
        a.local.resolve(),
        embed=None,
        k=a.k,
        workers=a.workers,
        reuse=a.reuse,
        screen_stat=a.stat,
        write_exclusions=a.write_exclusions,
    )
    json.dump({k: v for k, v in rep.items() if k != "flagged"}, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
