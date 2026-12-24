#!/usr/bin/env python3
"""E9 B2 — the model-plane zh probe pack runner (six probes, two owner sittings).

Runs the frozen pack in ``eval/packs/model-validator/zh-scope/`` against the served model
plane and prints, per probe, the PRE-REGISTERED verdict line. The readout rules live in
``PREREG.md`` next to the pack and are mirrored here as module constants — they were
written before any number existed and MUST NOT be edited after a sitting has run
(a probe whose readout rule is written after the numbers is not evidence).

Standing requirements this runner honours, and why
--------------------------------------------------
* **LiteLLM stable names only** (NFR-1 locality). Every call goes through
  ``km.common.llm.LLMClient``; nothing here knows a host or a port.
* **Dispatcher admission, exactly as pipeline code does it.** ``LLMClient`` self-admits via
  ``/acquire`` whenever ``KM_DISPATCH_URL`` is set (``llm.LLMClient._acquire_slot`` ->
  ``km.dispatch.client.acquire``); there is no probe-side admission code and no way to
  bypass it. ``--require-dispatch`` (default ON for the extract probe) refuses to run when
  the variable is unset, which is the ingestion workers' own posture.
* **Cache-busting on every call** (OI-57). ``embed_texts`` / ``ocr_page`` / ``rerank`` set
  ``cache: {"no-cache": true}`` in the client; this runner ALSO re-asserts it through
  ``extra_body`` on every route that accepts one, so the immunity does not silently depend
  on a client default staying true (the OI-118 lesson).
* **Probe by FAMILY before planning work against an alias** (session-45 correction): an
  embed alias is probed with ``/embeddings``, never ``/chat/completions`` — a 404 from a
  chat probe of an embed alias is the caller's error, not a dead endpoint.

Sitting 1 (ingestion set: km-embed-text-ingestion, km-embed-visual-ingestion,
km-extract-1, km-ocr) runs ``embed``, ``visual``, ``extract``, ``ocr``.
Sitting 2 (retrieval set: km-rerank, km-generate, retrieval embeds) runs ``rerank`` and
``generate``.

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    python eval/tools/zh_probe_pack.py embed   --out eval/reports/session-N/e9-b2/p-embed
    python eval/tools/zh_probe_pack.py visual  --images <render-dir> --out .../p-visual
    python eval/tools/zh_probe_pack.py extract --out .../p-extract
    python eval/tools/zh_probe_pack.py ocr --pages <png-dir> --transcripts <txt-dir> \\
        --out .../p-ocr

Every subcommand writes ``raw.jsonl`` (one row per unit of work, exactly as returned) and
``scored.json`` (the numbers + the verdict) under ``--out``, then prints one VERDICT line.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT / "src", REPO_ROOT / "eval" / "tools"):
    if str(_p) not in sys.path:  # pragma: no cover - import bootstrap
        sys.path.insert(0, str(_p))

from km.claims.extract import _ext_cfg, _extract_extra_body  # noqa: E402
from km.claims.prompt import (  # noqa: E402
    ExtractorOutputError,
    load_extractor_output_schema,
    render_extractor_call,
    validate_extractor_output,
)
from km.common.config import load_config  # noqa: E402
from km.common.lang import active, script_shares  # noqa: E402
from km.common.llm import LLMClient  # noqa: E402

LOG = logging.getLogger("zh_probe_pack")

PACK_DIR = REPO_ROOT / "eval" / "packs" / "model-validator" / "zh-scope"

#: The OI-57 cache buster, re-asserted probe-side on every route that takes an extra body.
NO_CACHE: dict[str, Any] = {"cache": {"no-cache": True}}

#: Pinned matryoshka dimension for both visual-embed aliases (docs/model-mapping.md, "4. Serving requirements that no statement shows").
VISUAL_DIM = 1024

EXTRACT_ENDPOINT = "km-extract-1"
OCR_ENDPOINT = "km-ocr"
RERANK_ENDPOINT = "km-rerank"
GENERATE_ENDPOINT = "km-generate"

LANGS = ("zh", "en", "ru")

#: m-7: which probes belong to which owner sitting, and which alias each embed probe must
#: use there. The machine serves ingestion XOR retrieval, so running a sitting-2 probe during
#: sitting 1 cannot work — and the sitting-2 P-EMBED re-run differs from sitting 1's ONLY by
#: the alias, which is exactly the kind of thing an operator forgets at 2 a.m.
SITTINGS: dict[int, dict[str, str | None]] = {
    1: {
        "embed": "km-embed-text-ingestion",
        "visual": "km-embed-visual-ingestion",
        "extract": None,
        "ocr": None,
    },
    2: {
        "embed": "km-embed-text-retrieval",
        "visual": "km-embed-visual-retrieval",
        "rerank": None,
        "generate": None,
    },
}
DEFAULT_MODELS = {"embed": "km-embed-text-ingestion", "visual": "km-embed-visual-ingestion"}

# --------------------------------------------------------------------------------------
# PRE-REGISTERED READOUT RULES (PREREG.md; frozen before sitting 1)
# --------------------------------------------------------------------------------------

#: P-EMBED (VI-1). All three clauses must hold for SERVED-ADEQUATELY.
EMBED_MIN_PAIR_COSINE = 0.60  # mean cos over the 120 zh<->en translation pairs
EMBED_MIN_SEPARATION = 0.15  # mean translation cosine minus mean random-pair cosine
EMBED_MAX_RU_EN_DEFICIT = 0.05  # zh<->en must not trail the same-day ru<->en comparator
EMBED_MIN_ZH_ZH_RECALL_AT_1 = 0.60
EMBED_MIN_ZH_ZH_RECALL_AT_5 = 0.80
EMBED_MIN_ZH_EN_RECALL_AT_5 = 0.70
EMBED_STRIDE_NONPARTNERS_PER_ITEM = 10

#: P-VISUAL (VI-2). Read against the SAME-DAY ru<->en page-pair cosine from this pack.
VISUAL_MAX_RU_EN_DEFICIT = 0.05

#: P-EXTRACT (VI-4 / VI-5).
EXTRACT_BATCH = 4
EXTRACT_REQUIRED_SCHEMA_VALID_RATE = 1.0  # constrained decoding eliminates the syntax class
EXTRACT_SPAN_FIDELITY_PASS = 0.98
EXTRACT_SPAN_FIDELITY_ADVISORY = 0.90

#: P-OCR (VI-6 / VI-7). Baseline: the RU simulated-scan CLEAN-SET median CER (n=32),
#: eval/reports/session-61/ru-ocr-silver.md:67-75, session 61 / D-IMPL-231/232. Same substrate
#: class (scan-sim), which is why the RU reading and not the S60 EN real-scan reading is the
#: comparator. m-1: NOT rollup-tier.json — that file's OVERALL median is 0.1188 because it
#: pools the degraded tiers; the clean-set figure is the one the report quotes.
OCR_RU_CLEAN_MEDIAN_CER = 0.0173
OCR_PASS_MULTIPLE = 3.0  # <= 3x the RU clean-set median  -> served adequately
OCR_MARGINAL_MULTIPLE = 6.0  # <= 6x -> marginal; above -> not adequate

#: P-RERANK (VI-3, sitting 2). nDCG@10, one relevant document per query.
#: M-6: these three are SANITY FLOORS, uncalibrated — no committed EN/RU rerank standard
#: exists in this repo to anchor them, and the candidate windows are a stride over the
#: ru-subset, so most negatives are cross-domain (easier than a realistic candidate set).
#: The verdict-bearing comparison is the RELATIVE one below, against the same-day EN control.
RERANK_MIN_NDCG = {"zh": 0.80, "en": 0.65, "ru": 0.55}
RERANK_MAX_EN_CONTROL_DEFICIT = 0.10

#: P-GENERATE (VI-9, sitting 2). Read against the SAME-DAY EN control arm in this pack.
GENERATE_MAX_CITATION_FAIL_DEFICIT = 0.05
#: M-2: the answer-language clause is CHARACTER-level (``script_shares``), not word-unit
#: (``dominant_script``). A perfectly Chinese answer that is identifier-dense — "HMAC 的 B 为
#: 64 字节，MD5 的 L 为 16 字节" — reads LATIN by word units (measured 0.50 / 0.73), and nine of
#: the 30 generate queries are crypto/network items of exactly that shape. The pack could
#: rewrite its own two offending SOURCE sentences; model answers cannot be rewritten.
GENERATE_MIN_HAN_SHARE = 0.30
GENERATE_MIN_ANSWER_LANGUAGE_OK = 27  # of 30


# ------------------------------------------------------------------------------- helpers


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    num = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return 0.0 if not na or not nb else num / (na * nb)


def mean(values: Sequence[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.4f}"


class RawLog:
    """``raw.jsonl`` written one unit at a time, flushed, and resumable (M-3).

    The sitting is unrepeatable owner time and every call in it can raise: ``_post`` after
    its third attempt, ``generate_verbose`` with ``LLMEmptyAnswer``, ``embed_visual_image``
    with ``EmbedInputTooLong`` on any 400. Accumulating rows in memory and writing once at
    the end means a failure in batch 5 of 5 (each up to 3 x 1900 s) discards everything
    earlier. So: append + flush per unit, wrap each unit so a failure becomes an ``error``
    ROW rather than the end of the probe, and let ``--resume`` skip units already recorded.
    Scoring then reads the FILE, which also satisfies plan §B2's "raw outputs, then scored".
    """

    def __init__(self, out_dir: Path, *, resume: bool) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        self.path = out_dir / "raw.jsonl"
        self.out_dir = out_dir
        self.rows: list[dict[str, Any]] = []
        self.resumed = 0
        if resume and self.path.exists():
            self.rows = load_jsonl(self.path)
            # A unit that ERRORED is deliberately NOT treated as done: a resume should
            # retry it. Its old row stays in the file as the record that it failed once.
            self.resumed = len(self.done)
            self._fh = self.path.open("a", encoding="utf-8")
        else:
            self._fh = self.path.open("w", encoding="utf-8")

    @property
    def done(self) -> set[str]:
        return {str(r["unit_id"]) for r in self.rows if r.get("unit_id") and not r.get("error")}

    def append(self, row: dict[str, Any]) -> None:
        self.rows.append(row)
        self._fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._fh.flush()

    def run(self, unit_id: str, work: Callable[[], dict[str, Any]]) -> dict[str, Any] | None:
        """Run one unit unless it is already done; record its row (or an error row)."""
        if unit_id in self.done:
            LOG.info("resume: %s already recorded, skipping", unit_id)
            return None
        try:
            row = work()
        except Exception as exc:  # noqa: BLE001 — an error ROW beats a dead sitting
            LOG.warning("%s FAILED: %s: %s", unit_id, type(exc).__name__, exc)
            row = {"unit_id": unit_id, "error": f"{type(exc).__name__}: {exc}"}
            self.append(row)
            return None
        row["unit_id"] = unit_id
        self.append(row)
        return row

    def ok_rows(self, kind: str | None = None) -> list[dict[str, Any]]:
        rows = [r for r in self.rows if not r.get("error")]
        return [r for r in rows if r.get("kind") == kind] if kind else rows

    def errors(self) -> list[dict[str, Any]]:
        return [r for r in self.rows if r.get("error")]

    def close(self) -> None:
        self._fh.close()


def write_scored(log: RawLog, scored: dict[str, Any]) -> None:
    scored["units_recorded"] = len(log.rows)
    scored["units_failed"] = len(log.errors())
    scored["units_resumed"] = log.resumed
    (log.out_dir / "scored.json").write_text(
        json.dumps(scored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    log.close()


def completion_tokens(client: LLMClient, text: str) -> tuple[int | None, str]:
    """``(completion_tokens, source)`` for the call THIS thread just made.

    Preference order, and why: the gateway's own ``usage`` block is the truth
    (``LLMClient.last_usage``, M-4); when a gateway omits it, fall back to counting the
    returned text with the repo's configured tokenizer and LABEL the row ``estimate`` — the
    chunker's BGE-M3 tokenizer is not the extract/OCR model's, so the count is indicative,
    never a measurement. ``(None, "unavailable")`` when neither path works: VI-7 loses a
    number, which must be visible, not silently zero.
    """
    usage = client.last_usage
    if isinstance(usage, dict) and isinstance(usage.get("completion_tokens"), int):
        return int(usage["completion_tokens"]), "gateway-usage"
    try:
        from km.common.config import count_tokens, get_tokenizer, load_config

        return int(count_tokens(text, get_tokenizer(load_config()))), "offline-estimate"
    except Exception as exc:  # noqa: BLE001 — an absent tokenizer must not kill a sitting
        LOG.warning("no token count available (%s: %s)", type(exc).__name__, exc)
        return None, "unavailable"


#: m-2: what this runner actually sends per route, rather than a blanket assertion.
#: PREREG §8 treats a missing cache bust as INVALIDATING, so the claim has to be checkable.
CACHE_POSTURE: dict[str, str] = {
    "/embeddings": (
        "cache:{no-cache} set by the client (llm.py _post_embeddings) AND re-asserted by this "
        "runner via extra_body"
    ),
    "/chat/completions": (
        "cache:{no-cache} via extra_body — carried by _extract_extra_body for P-EXTRACT and "
        "passed explicitly for the family probe and P-GENERATE; hard-coded by the client for "
        "ocr_page"
    ),
    "/rerank": "cache:{no-cache} set by the client AND re-asserted by this runner via extra_body",
    "/vllm/embeddings": (
        "cache:{no-cache} set by the client (embed_visual_image, OI-607; the method takes no "
        "extra_body). Whether the gateway caches this passthrough is measured by m-2, never "
        "asserted: P-VISUAL re-embeds one image and records whether the second vector is "
        "bit-identical and how the two latencies compare"
    ),
}


def run_header(probe: str, endpoints: Sequence[str], routes: Sequence[str]) -> dict[str, Any]:
    return {
        "probe": probe,
        "pack": str(PACK_DIR.relative_to(REPO_ROOT)),
        "endpoints": list(endpoints),
        "routes": list(routes),
        "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "cache_posture": {route: CACHE_POSTURE[route] for route in routes},
        "trust_label": "zh probe pack (authored), single-sitting reading",
    }


# ------------------------------------------------------------------------ family probes


def probe_embed_family(client: LLMClient, model: str, *, dimensions: int | None = None) -> int:
    """Probe an EMBED alias on /embeddings (never /chat/completions). Returns the dim."""
    vectors = client.embed_texts(
        ["probe"], model=model, dimensions=dimensions, extra_body=dict(NO_CACHE)
    )
    if not vectors or not vectors[0]:
        raise RuntimeError(f"{model}: /embeddings returned no vector")
    dim = len(vectors[0])
    LOG.info("family probe OK: %s -> /embeddings, dim=%d", model, dim)
    return dim


def probe_chat_family(client: LLMClient, model: str) -> None:
    """Probe a CHAT alias on /chat/completions with a minimal request."""
    text = client.generate(
        [{"role": "user", "content": "ping"}],
        model=model,
        max_tokens=8,
        temperature=0.0,
        extra_body=dict(NO_CACHE),
    )
    LOG.info("family probe OK: %s -> /chat/completions (%d chars)", model, len(text))


def probe_rerank_family(client: LLMClient, model: str) -> None:
    # A LIVENESS probe ("did it answer"): template="none" skips the client-side template AND the
    # identity refusal (session 111 lane rr), so a candidate alias serving a root the registry
    # does not list yet is probed for liveness, not refused for identity.
    scores = client.rerank(
        "probe", ["probe document"], model=model, extra_body=dict(NO_CACHE), template="none"
    )
    if len(scores) != 1:
        raise RuntimeError(f"{model}: /rerank returned {len(scores)} scores for 1 document")
    LOG.info("family probe OK: %s -> /rerank", model)


def require_dispatch(client: LLMClient, *, required: bool) -> str | None:
    """The dispatcher URL the client will self-admit against, or None when dark.

    Ingestion workers DEMAND the dispatcher (exit 2 without ``KM_DISPATCH_URL``); a probe
    that measured the extract plane WITHOUT admission would not be measuring what the
    pipeline does, so ``extract`` defaults to required.
    """
    if client.dispatch_url:
        return client.dispatch_url
    if required:
        raise SystemExit(
            "KM_DISPATCH_URL is not set: this probe admits via km-dispatch exactly as the "
            "ingestion workers do (D-IMPL-217). Source /etc/km/env, or pass "
            "--no-require-dispatch to measure the gateway directly and SAY SO in the run "
            "record."
        )
    LOG.warning("dispatcher DARK (no KM_DISPATCH_URL) — recorded on the run header")
    return None


# ---------------------------------------------------------------------------- P-EMBED


def _embed_all(client: LLMClient, texts: list[str], model: str) -> list[list[float]]:
    return client.embed_texts(texts, model=model, extra_body=dict(NO_CACHE))


def _stride_partners(n: int, per_item: int) -> list[list[int]]:
    """Non-partner English sentences for the separation term: a fixed stride walk (i+1, i+8,
    ...), no RNG and no seed to record.

    m-4: these are NOT a random draw. The pack is ordered by domain, so a stride picks a mix
    of same-domain and neighbouring-domain sentences — HARDER negatives than random ones.
    That makes ``separation`` conservative (a random draw would score higher), which is the
    safe direction for a floor, but the field name must not claim otherwise."""
    return [[(i + 1 + k * 7) % n for k in range(per_item)] for i in range(n)]


def cmd_embed(args: argparse.Namespace) -> int:
    client = LLMClient()
    client.require_ready()
    dispatch = require_dispatch(client, required=args.require_dispatch)
    model = args.model
    dim = probe_embed_family(client, model)

    pairs = load_jsonl(PACK_DIR / "p-embed" / "pairs.jsonl")
    recall = load_jsonl(PACK_DIR / "p-embed" / "recall.jsonl")
    ru_index = [i for i, p in enumerate(pairs) if "ru" in p]
    started = time.monotonic()
    log = RawLog(Path(args.out), resume=args.resume)

    # M-3 units: the four embed CALLS. Each persists its vectors before anything is scored,
    # so a failure costs one call, not the sitting — and a resumed run re-scores from the
    # vectors on disk rather than re-embedding.
    calls = {
        "vectors:zh": [p["zh"] for p in pairs],
        "vectors:en": [p["en"] for p in pairs],
        "vectors:ru": [pairs[i]["ru"] for i in ru_index],
        "vectors:queries": [r["query_zh"] for r in recall],
    }
    ids = {
        "vectors:zh": [p["pair_id"] for p in pairs],
        "vectors:en": [p["pair_id"] for p in pairs],
        "vectors:ru": [pairs[i]["pair_id"] for i in ru_index],
        "vectors:queries": [r["query_id"] for r in recall],
    }
    for unit_id, texts in calls.items():
        log.run(
            unit_id,
            lambda unit_id=unit_id, texts=texts: {
                "kind": "vectors",
                "model": model,
                "ids": ids[unit_id],
                "vectors": _embed_all(client, texts, model),
            },
        )

    by_unit = {r["unit_id"]: r for r in log.ok_rows("vectors")}
    missing = [u for u in calls if u not in by_unit]
    if missing:
        scored = {
            **run_header("P-EMBED (VI-1)", [model], ["/embeddings"]),
            "dispatch_url": dispatch,
            "elapsed_s": round(time.monotonic() - started, 2),
            "verdict": "INCOMPLETE",
            "missing_units": missing,
            "rule": "no verdict is printed from a partial run — resume with --resume",
        }
        write_scored(log, scored)
        print(f"VERDICT P-EMBED (VI-1) INCOMPLETE: missing {missing} — re-run with --resume")
        return 2

    zh_vecs = by_unit["vectors:zh"]["vectors"]
    en_vecs = by_unit["vectors:en"]["vectors"]
    ru_vecs = by_unit["vectors:ru"]["vectors"]
    query_vecs = by_unit["vectors:queries"]["vectors"]

    partners = _stride_partners(len(pairs), EMBED_STRIDE_NONPARTNERS_PER_ITEM)
    pair_cos: list[float] = []
    stride_cos: list[float] = []
    for i, pair in enumerate(pairs):
        c = cosine(zh_vecs[i], en_vecs[i])
        others = [cosine(zh_vecs[i], en_vecs[j]) for j in partners[i]]
        pair_cos.append(c)
        stride_cos.extend(others)
        log.run(
            f"pair:{pair['pair_id']}",
            lambda pair=pair, c=c, others=others: {
                "kind": "pair",
                "pair_id": pair["pair_id"],
                "domain": pair["domain"],
                "cos_zh_en": c,
                "cos_zh_stride_nonpartner_en_mean": mean(others),
            },
        )
    # Same-day, same-pack comparator (never a historical number): ru<->en on the 30 pairs
    # that carry a Russian side, against zh<->en on those SAME 30 pairs.
    ru_en_cos = [cosine(ru_vecs[k], en_vecs[i]) for k, i in enumerate(ru_index)]
    zh_en_cos_on_ru_subset = [pair_cos[i] for i in ru_index]
    for k, i in enumerate(ru_index):
        log.run(
            f"comparator:{pairs[i]['pair_id']}",
            lambda k=k, i=i: {
                "kind": "comparator",
                "pair_id": pairs[i]["pair_id"],
                "cos_ru_en": ru_en_cos[k],
                "cos_zh_en": pair_cos[i],
            },
        )

    # Recall: rank the gold document inside its own language pool (120 candidates each).
    ranks: dict[str, list[int]] = {"zh": [], "en": []}
    index_of = {p["pair_id"]: i for i, p in enumerate(pairs)}
    for qi, row in enumerate(recall):
        gold = index_of[row["gold_pair_id"]]
        entry: dict[str, Any] = {
            "kind": "recall",
            "query_id": row["query_id"],
            "gold_pair_id": row["gold_pair_id"],
        }
        for arm, pool in (("zh", zh_vecs), ("en", en_vecs)):
            sims = [cosine(query_vecs[qi], v) for v in pool]
            order = sorted(range(len(pool)), key=lambda j: -sims[j])
            rank = order.index(gold) + 1
            ranks[arm].append(rank)
            entry[f"rank_{arm}"] = rank
            entry[f"cos_gold_{arm}"] = sims[gold]
        log.run(f"recall:{row['query_id']}", lambda entry=entry: entry)

    def recall_at(arm: str, k: int) -> float:
        return sum(1 for r in ranks[arm] if r <= k) / len(ranks[arm])

    numbers = {
        "n_pairs": len(pairs),
        "n_queries": len(recall),
        "response_dim": dim,
        "pair_cosine_mean": mean(pair_cos),
        "pair_cosine_min": min(pair_cos),
        "stride_nonpartner_cosine_mean": mean(stride_cos),
        "separation": (mean(pair_cos) or 0.0) - (mean(stride_cos) or 0.0),
        "ru_en_cosine_mean_30": mean(ru_en_cos),
        "zh_en_cosine_mean_30": mean(zh_en_cos_on_ru_subset),
        "zh_zh_recall_at_1": recall_at("zh", 1),
        "zh_zh_recall_at_5": recall_at("zh", 5),
        "zh_en_recall_at_1": recall_at("en", 1),
        "zh_en_recall_at_5": recall_at("en", 5),
    }
    deficit = (numbers["ru_en_cosine_mean_30"] or 0.0) - (numbers["zh_en_cosine_mean_30"] or 0.0)
    clauses = {
        "pair_cosine": (numbers["pair_cosine_mean"] or 0.0) >= EMBED_MIN_PAIR_COSINE,
        "separation": numbers["separation"] >= EMBED_MIN_SEPARATION,
        "ru_en_parity": deficit <= EMBED_MAX_RU_EN_DEFICIT,
        "zh_zh_recall_at_1": numbers["zh_zh_recall_at_1"] >= EMBED_MIN_ZH_ZH_RECALL_AT_1,
        "zh_zh_recall_at_5": numbers["zh_zh_recall_at_5"] >= EMBED_MIN_ZH_ZH_RECALL_AT_5,
        "zh_en_recall_at_5": numbers["zh_en_recall_at_5"] >= EMBED_MIN_ZH_EN_RECALL_AT_5,
    }
    verdict = "SERVED-ADEQUATELY" if all(clauses.values()) else "NOT-ADEQUATE"
    scored = {
        **run_header("P-EMBED (VI-1)", [model], ["/embeddings"]),
        "dispatch_url": dispatch,
        "elapsed_s": round(time.monotonic() - started, 2),
        "numbers": numbers,
        "ru_en_deficit": deficit,
        "clauses": clauses,
        "clause_basis": {
            "pair_cosine": "sanity floor, uncalibrated",
            "separation": "sanity floor, uncalibrated",
            "ru_en_parity": "same-day in-pack control (ru<->en on the 30 three-language pairs)",
            "zh_zh_recall_at_1": "sanity floor, uncalibrated",
            "zh_zh_recall_at_5": "sanity floor, uncalibrated",
            "zh_en_recall_at_5": "sanity floor, uncalibrated",
        },
        "verdict": verdict,
        "rule": (
            f"pair cosine >= {EMBED_MIN_PAIR_COSINE}, separation >= {EMBED_MIN_SEPARATION}, "
            f"ru-en deficit <= {EMBED_MAX_RU_EN_DEFICIT}, zh->zh R@1 >= "
            f"{EMBED_MIN_ZH_ZH_RECALL_AT_1}, zh->zh R@5 >= {EMBED_MIN_ZH_ZH_RECALL_AT_5}, "
            f"zh->en R@5 >= {EMBED_MIN_ZH_EN_RECALL_AT_5}"
        ),
    }
    write_scored(log, scored)
    print(
        f"VERDICT P-EMBED (VI-1) {verdict}: pair_cos={_fmt(numbers['pair_cosine_mean'])} "
        f"sep={_fmt(numbers['separation'])} ru-en_deficit={_fmt(deficit)} "
        f"zh->zh R@1={_fmt(numbers['zh_zh_recall_at_1'])} R@5={_fmt(numbers['zh_zh_recall_at_5'])} "
        f"zh->en R@5={_fmt(numbers['zh_en_recall_at_5'])} [{model}]"
    )
    return 0 if verdict == "SERVED-ADEQUATELY" else 1


# ---------------------------------------------------------------------------- P-VISUAL


def _visual_cache_check(client: LLMClient, path: Path, page_id: str) -> dict[str, Any]:
    """Re-embed one image and report whether the passthrough looks cached (m-2)."""
    t0 = time.monotonic()
    first = client.embed_visual_image(path, dimensions=VISUAL_DIM)
    t1 = time.monotonic()
    second = client.embed_visual_image(path, dimensions=VISUAL_DIM)
    t2 = time.monotonic()
    return {
        "kind": "cachecheck",
        "route": "/vllm/embeddings",
        "page_id": page_id,
        "identical": first == second,
        "first_s": round(t1 - t0, 3),
        "second_s": round(t2 - t1, 3),
        "note": (
            "identical vectors AND a much faster second call suggest the gateway caches this "
            "passthrough; identical-but-same-latency is just a deterministic model"
        ),
    }


def cmd_visual(args: argparse.Namespace) -> int:
    from km.common.config import embed_visual_model

    client = LLMClient()
    client.require_ready()
    dispatch = require_dispatch(client, required=args.require_dispatch)
    model = args.model
    # m-3: `--model` reaches only the family probe — `embed_visual_image` resolves the alias
    # from `[system].phase`. If they differ, the run header would name an endpoint the image
    # embeds never touched, so refuse rather than mislabel the reading.
    resolved = embed_visual_model(client.config)
    if resolved != model:
        raise SystemExit(
            f"--model is {model!r} but embed_visual_image will call {resolved!r} "
            f"([system].phase resolves it, docs/model-mapping.md). Set KM_SYSTEM_PHASE / "
            f"[system].phase to the phase that serves {model!r}, or drop --model."
        )
    # Family probe on /embeddings: the visual alias serves TEXT queries on the OpenAI route
    # (D-IMPL-12), so this confirms the alias is up WITHOUT touching /chat/completions. The
    # image route (/vllm/embeddings) is exercised by the run itself.
    dim = probe_embed_family(client, model, dimensions=VISUAL_DIM)
    if dim != VISUAL_DIM:
        raise SystemExit(
            f"{model}: /embeddings returned dim {dim}, expected the pinned {VISUAL_DIM} "
            "(the matryoshka --hf-overrides may be missing from the serve — "
            'docs/model-mapping.md, "4. Serving requirements that no statement shows")'
        )

    pages = load_jsonl(PACK_DIR / "p-visual" / "pages.jsonl")
    images = Path(args.images)
    for page in pages:  # fail before spending endpoint time, not halfway through
        for lang in LANGS:
            path = images / f"{page['page_id']}-{lang}.png"
            if not path.exists():
                raise SystemExit(f"missing render: {path} (see p-visual/RENDER.md)")

    started = time.monotonic()
    log = RawLog(Path(args.out), resume=args.resume)

    def embed_one(path: Path, page_id: str, lang: str) -> dict[str, Any]:
        vec = client.embed_visual_image(path, dimensions=VISUAL_DIM)
        if len(vec) != VISUAL_DIM:
            raise RuntimeError(f"{resolved}: image embed returned dim {len(vec)}")
        return {"kind": "image", "page_id": page_id, "lang": lang, "vector": vec}

    # M-3 units: ONE image embed each (30 of them).
    for page in pages:
        for lang in LANGS:
            path = images / f"{page['page_id']}-{lang}.png"
            log.run(
                f"image:{page['page_id']}:{lang}",
                lambda path=path, page=page, lang=lang: embed_one(path, page["page_id"], lang),
            )

    # m-2: the /vllm/embeddings passthrough carries the client's cache:{no-cache} since OI-607,
    # but whether the GATEWAY honours it on this passthrough is not shown here. Re-embed ONE
    # image and record whether the gateway replays it (bit-identical vector returned much
    # faster) — evidence, rather than an assertion, about the route's gateway-side posture.
    first_page = pages[0]["page_id"]
    log.run(
        "cachecheck:image",
        lambda: _visual_cache_check(client, images / f"{first_page}-zh.png", first_page),
    )

    vecs: dict[str, dict[str, list[float]]] = {}
    for row in log.ok_rows("image"):
        vecs.setdefault(str(row["page_id"]), {})[str(row["lang"])] = row["vector"]

    zh_en, zh_ru, ru_en = [], [], []
    scored_pages = 0
    for page in pages:
        page_id = page["page_id"]
        v = vecs.get(page_id, {})
        if set(v) != set(LANGS):
            LOG.warning("page %s incomplete (%s) — excluded from the means", page_id, sorted(v))
            continue
        scored_pages += 1
        c_zh_en = cosine(v["zh"], v["en"])
        c_zh_ru = cosine(v["zh"], v["ru"])
        c_ru_en = cosine(v["ru"], v["en"])
        zh_en.append(c_zh_en)
        zh_ru.append(c_zh_ru)
        ru_en.append(c_ru_en)
        log.run(
            f"page:{page_id}",
            lambda page=page, page_id=page_id, a=c_zh_en, b=c_zh_ru, c=c_ru_en: {
                "kind": "page",
                "page_id": page_id,
                "pair_ids": page["pair_ids"],
                "cos_zh_en": a,
                "cos_zh_ru": b,
                "cos_ru_en": c,
            },
        )

    numbers = {
        "n_pages": len(pages),
        "n_pages_scored": scored_pages,
        "dim": VISUAL_DIM,
        "cos_zh_en_mean": mean(zh_en),
        "cos_zh_ru_mean": mean(zh_ru),
        "cos_ru_en_mean": mean(ru_en),
    }
    base = numbers["cos_ru_en_mean"] or 0.0
    clauses = {
        "complete": scored_pages == len(pages),
        "zh_en_vs_ru_en": (numbers["cos_zh_en_mean"] or 0.0) >= base - VISUAL_MAX_RU_EN_DEFICIT,
        "zh_ru_vs_ru_en": (numbers["cos_zh_ru_mean"] or 0.0) >= base - VISUAL_MAX_RU_EN_DEFICIT,
    }
    verdict = (
        "SERVED-ADEQUATELY"
        if all(clauses.values())
        else ("INCOMPLETE" if not clauses["complete"] else "NOT-ADEQUATE")
    )
    scored = {
        **run_header("P-VISUAL (VI-2)", [resolved], ["/embeddings", "/vllm/embeddings"]),
        "dispatch_url": dispatch,
        "elapsed_s": round(time.monotonic() - started, 2),
        "numbers": numbers,
        "clauses": clauses,
        "clause_basis": {
            "zh_en_vs_ru_en": "same-day in-pack control (ru<->en page pairs)",
            "zh_ru_vs_ru_en": "same-day in-pack control (ru<->en page pairs)",
        },
        "verdict": verdict,
        "rule": (
            "mean cos(zh,en) and mean cos(zh,ru) each >= mean cos(ru,en) - "
            f"{VISUAL_MAX_RU_EN_DEFICIT} (same-day, same-pack comparator)"
        ),
    }
    write_scored(log, scored)
    print(
        f"VERDICT P-VISUAL (VI-2) {verdict}: zh-en={_fmt(numbers['cos_zh_en_mean'])} "
        f"zh-ru={_fmt(numbers['cos_zh_ru_mean'])} ru-en(baseline)="
        f"{_fmt(numbers['cos_ru_en_mean'])} dim={VISUAL_DIM} pages={scored_pages}/{len(pages)} "
        f"[{resolved}]"
    )
    return 0 if verdict == "SERVED-ADEQUATELY" else 1


# --------------------------------------------------------------------------- P-EXTRACT


def _claim_span(claim: Any) -> tuple[int | None, int | None, str | None]:
    if not isinstance(claim, dict):
        return None, None, None
    span = claim.get("span")
    if not isinstance(span, dict):
        return None, None, None
    start = span.get("char_start")
    end = span.get("char_end")
    quote = span.get("quote")
    return (
        start if isinstance(start, int) else None,
        end if isinstance(end, int) else None,
        quote if isinstance(quote, str) else None,
    )


def _score_spans(text: str, claims: list[Any]) -> tuple[int, int, list[dict[str, Any]]]:
    """Deterministic span fidelity: ``text[char_start:char_end] == quote``, exactly."""
    exact = 0
    total = 0
    failures: list[dict[str, Any]] = []
    for claim in claims:
        start, end, quote = _claim_span(claim)
        total += 1
        if start is None or end is None or quote is None:
            failures.append({"reason": "missing span fields", "quote": quote})
            continue
        if text[start:end] == quote:
            exact += 1
            continue
        failures.append(
            {
                "reason": "span mismatch",
                "char_start": start,
                "char_end": end,
                "quote": quote,
                "text_at_span": text[start:end],
                "quote_is_substring": quote in text,
            }
        )
    return exact, total, failures


def cmd_extract(args: argparse.Namespace) -> int:
    client = LLMClient()
    client.require_ready()
    dispatch = require_dispatch(client, required=args.require_dispatch)
    probe_chat_family(client, EXTRACT_ENDPOINT)

    cfg = load_config()
    ext = _ext_cfg(cfg.toml)
    extra_body = _extract_extra_body(ext)  # repetition_detection + response_format + no-cache
    if "response_format" not in extra_body:
        raise SystemExit(
            "[extraction].guided_json_enabled is false: this probe measures whether "
            "CONSTRAINED decoding holds on zh output, so an unconstrained run would answer "
            "a different question. Fix the config, do not work around it."
        )
    from km.claims.output_budget import (
        output_ceiling,
        passages_prompt_estimate,
        window_output_budget,
    )

    # R-144-15: no fixed output cap — each batch sends window - margin - its prompt estimate (production's rule)
    ceiling = output_ceiling(ext)
    read_timeout = float(ext.get("llm_read_timeout_s", 1900))

    passages = load_jsonl(PACK_DIR / "p-extract" / "passages.jsonl")
    started = time.monotonic()
    log = RawLog(Path(args.out), resume=args.resume)
    batches = [passages[i : i + EXTRACT_BATCH] for i in range(0, len(passages), EXTRACT_BATCH)]

    def run_batch(bi: int, batch: list[dict[str, Any]]) -> dict[str, Any]:
        chunks = [
            {
                "id": str(j),
                "language": "zh",
                "section": p["section"],
                "text": p["text"],
            }
            for j, p in enumerate(batch)
        ]
        # m-5: OFF-PLANE, COLD-REGISTRY call. Production sets reference_plane for
        # `textbook`/`paper` source types and injects KNOWN_ATTRIBUTES from the registry;
        # 4 of the 20 passages are hinted `paper`. Acceptable for a well-formedness / span
        # probe (it is the shape a cold corpus is extracted with), but it is a deviation and
        # is recorded as one in the run header.
        messages = render_extractor_call(
            chunks, known_attributes=[], known_concepts=None, reference_plane=False
        )
        # review m3: zh text tokenises ~1.3-1.5 chars a token — a pack token count, else len // 2
        max_tokens = window_output_budget(
            ext,
            passages_prompt_estimate(messages, [(p["text"], p.get("token_count")) for p in batch]),
        )
        text, finish_reason, stop_reason = client.generate_verbose(
            messages,
            model=EXTRACT_ENDPOINT,
            max_tokens=max_tokens,
            temperature=0.0,
            extra_body=extra_body,
            read_timeout_s=read_timeout,
            max_retry_tokens=max_tokens,
        )
        tokens, tokens_source = completion_tokens(client, text)
        row: dict[str, Any] = {
            "batch": bi,
            "passage_ids": [p["passage_id"] for p in batch],
            "endpoint_attributed": client.last_endpoint,
            "finish_reason": finish_reason,
            "stop_reason": stop_reason,
            "raw_len": len(text),
            "completion_tokens": tokens,
            "completion_tokens_source": tokens_source,
            "max_output_tokens": max_tokens,
            "raw": text,
        }
        try:
            envelope = validate_extractor_output(text)
            row["schema_valid"] = True
        except ExtractorOutputError as exc:
            # A schema failure is a RESULT of this probe, not an error: record it and move on.
            row.update(schema_valid=False, schema_errors=list(getattr(exc, "errors", []) or []))
            return row
        per_passage = []
        for j, passage in enumerate(batch):
            block = (envelope.get("chunks") or {}).get(str(j)) or {}
            claims = list(block.get("claims") or [])
            exact, total, failures = _score_spans(passage["text"], claims)
            per_passage.append(
                {
                    "passage_id": passage["passage_id"],
                    "n_claims": total,
                    "n_expected_facts": len(passage["expected_facts"]),
                    "span_exact": exact,
                    "span_failures": failures,
                    "claims": claims,
                }
            )
        row["passages"] = per_passage
        return row

    # M-3 units: ONE extract batch each (5 of them, up to 3 x 1900 s apiece).
    for bi, batch in enumerate(batches):
        log.run(f"batch:{bi}", lambda bi=bi, batch=batch: run_batch(bi, batch))

    rows = log.ok_rows()
    schema_valid = sum(1 for r in rows if r.get("schema_valid"))
    exact_total = sum(int(pp["span_exact"]) for r in rows for pp in (r.get("passages") or []))
    claims_total = sum(int(pp["n_claims"]) for r in rows for pp in (r.get("passages") or []))
    schema_rate = schema_valid / len(batches)
    span_rate = (exact_total / claims_total) if claims_total else None
    if schema_rate < EXTRACT_REQUIRED_SCHEMA_VALID_RATE or span_rate is None:
        verdict = "NOT-ADEQUATE"
    elif span_rate >= EXTRACT_SPAN_FIDELITY_PASS:
        verdict = "SERVED-ADEQUATELY"
    elif span_rate >= EXTRACT_SPAN_FIDELITY_ADVISORY:
        verdict = "MARGINAL"
    else:
        verdict = "NOT-ADEQUATE"
    scored = {
        **run_header("P-EXTRACT (VI-4, VI-5)", [EXTRACT_ENDPOINT], ["/chat/completions"]),
        "dispatch_url": dispatch,
        "elapsed_s": round(time.monotonic() - started, 2),
        "request_shape": {
            "batch": EXTRACT_BATCH,
            "output_ceiling": ceiling,
            "constrained_schema": "km_extractor_output",
            "scope_vocabulary_enforced": bool(ext.get("scope_vocabulary_enforced")),
            "reference_plane": False,
            "known_attributes": "none (cold registry)",
            "deviation": (
                "off-plane, cold-registry call: production would set reference_plane for the "
                "textbook/paper source types and inject KNOWN_ATTRIBUTES (m-5)"
            ),
            "schema_properties": sorted(load_extractor_output_schema()["properties"]),
        },
        "numbers": {
            "n_passages": len(passages),
            "batches_recorded": len(rows),
            "n_batches": len(batches),
            "schema_valid_batches": schema_valid,
            "schema_valid_rate": schema_rate,
            "claims_total": claims_total,
            "span_exact_total": exact_total,
            "span_fidelity_rate": span_rate,
        },
        "verdict": verdict,
        "rule": (
            f"schema-valid rate must be {EXTRACT_REQUIRED_SCHEMA_VALID_RATE:.0%}; span fidelity "
            f">= {EXTRACT_SPAN_FIDELITY_PASS} PASS, >= {EXTRACT_SPAN_FIDELITY_ADVISORY} MARGINAL"
        ),
    }
    write_scored(log, scored)
    print(
        f"VERDICT P-EXTRACT (VI-4,VI-5) {verdict}: schema_valid={schema_valid}/{len(batches)} "
        f"span_fidelity={_fmt(span_rate)} claims={claims_total} [{EXTRACT_ENDPOINT}]"
    )
    return 0 if verdict == "SERVED-ADEQUATELY" else 1


# -------------------------------------------------------------------------------- P-OCR


def cmd_ocr(args: argparse.Namespace) -> int:
    import ocr_silver_score as score_mod  # local: the amended scorer is the CER authority
    from ocr_silver_align import canonical_text  # F5: the SAME canonicalizer both sides

    from km.ingest.ocr import load_ocr_prompt

    client = LLMClient()
    client.require_ready()
    dispatch = require_dispatch(client, required=args.require_dispatch)
    probe_chat_family(client, OCR_ENDPOINT)

    cfg = load_config()
    ocr_cfg = dict(cfg.toml.get("ocr") or {})
    prompt = load_ocr_prompt(ocr_cfg)
    max_tokens = int(ocr_cfg.get("max_tokens", 4096))
    temperature = float(ocr_cfg.get("temperature", 0.1))
    repetition = ocr_cfg.get("repetition_detection") or None
    read_timeout = float(ocr_cfg.get("llm_read_timeout_s", 1000))

    pages = load_jsonl(PACK_DIR / "p-ocr" / "pages.jsonl")
    if len(pages) < 10:
        raise SystemExit(f"the OCR probe needs >= 10 pages, the pack index has {len(pages)}")
    images = Path(args.pages)
    transcripts = Path(args.transcripts)
    for page in pages:  # fail before spending endpoint time, not halfway through
        for path in (
            images / f"{page['page_id']}.png",
            transcripts / f"{page['page_id']}.txt",
        ):
            if not path.exists():
                raise SystemExit(f"missing OCR input: {path} (see p-ocr/RENDER.md)")

    started = time.monotonic()
    log = RawLog(Path(args.out), resume=args.resume)

    def run_page(page: dict[str, Any]) -> dict[str, Any]:
        page_id = page["page_id"]
        image = images / f"{page_id}.png"
        transcript = transcripts / f"{page_id}.txt"
        result = client.ocr_page(
            image,
            prompt=prompt,
            model=OCR_ENDPOINT,
            max_tokens=max_tokens,
            temperature=temperature,
            repetition_detection=repetition,
            read_timeout_s=read_timeout,
        )
        # B-1: score_page canonicalizes ONLY the OCR side (the RU leg's silver arrived
        # already F5-canonical from align/resolve). A pdftotext transcript is NOT canonical
        # — hard line wraps inside Han runs, literal `| --- |` rows, a trailing form feed —
        # and scoring it raw costs CER 0.17-0.22 against a PERFECT transcription, above the
        # MARGINAL bar before a single character is misread. Canonicalize it here with the
        # same function, and record that it happened.
        silver = canonical_text(transcript.read_text(encoding="utf-8"))
        record = score_mod.score_page(
            page_id, silver, [], result.markdown, ocr_conf=result.conf, language="zh"
        )
        record["silver_canonicalized"] = "F5 (ocr_silver_align.canonical_text)"
        tokens, tokens_source = completion_tokens(client, result.markdown)
        return {
            **record,
            "finish_reason": result.finish_reason,
            "stop_reason": result.stop_reason,
            "ocr_chars_raw": len(result.markdown),
            # VI-7 is posed in TOKENS: repetition_detection.min_count is 120 tokens and
            # the budget is max_tokens, so "did this page come near the cap?" is only
            # answerable here.
            "completion_tokens": tokens,
            "completion_tokens_source": tokens_source,
            "markdown": result.markdown,
            "max_tokens": max_tokens,
        }

    # M-3 units: ONE page each.
    for page in pages:
        log.run(f"page:{page['page_id']}", lambda page=page: run_page(page))

    rows = log.ok_rows()
    cers = [float(r["cer"]) for r in rows if r.get("cer") is not None]
    token_counts = [int(r["completion_tokens"]) for r in rows if r.get("completion_tokens")]
    finishes: dict[str, int] = {}
    for r in rows:
        key = f"{r.get('finish_reason')}/{r.get('stop_reason')}"
        finishes[key] = finishes.get(key, 0) + 1

    median_cer = statistics.median(cers) if cers else None
    pass_bar = OCR_RU_CLEAN_MEDIAN_CER * OCR_PASS_MULTIPLE
    marginal_bar = OCR_RU_CLEAN_MEDIAN_CER * OCR_MARGINAL_MULTIPLE
    bad_finish = sum(n for k, n in finishes.items() if "repetition" in k or "length" in k)
    if len(rows) < len(pages):
        verdict = "INCOMPLETE"
    elif median_cer is None:
        verdict = "NOT-ADEQUATE"
    elif median_cer <= pass_bar and bad_finish == 0:
        verdict = "SERVED-ADEQUATELY"
    elif median_cer <= marginal_bar:
        verdict = "MARGINAL"
    else:
        verdict = "NOT-ADEQUATE"
    scored = {
        **run_header("P-OCR (VI-6, VI-7)", [OCR_ENDPOINT], ["/chat/completions"]),
        "dispatch_url": dispatch,
        "elapsed_s": round(time.monotonic() - started, 2),
        "baseline": {
            "ru_clean_median_cer": OCR_RU_CLEAN_MEDIAN_CER,
            "source": (
                "eval/reports/session-61/ru-ocr-silver.md:67-75 (session 61, D-IMPL-231/232) "
                "— the CLEAN-SET median. NOT rollup-tier.json, whose overall median is 0.1188 "
                "because it includes the degraded tiers"
            ),
            "substrate": "simulated scans, like-for-like with this probe",
        },
        "request_shape": {
            "max_tokens": max_tokens,
            # m-6: the probe deliberately does NOT escalate the way ocr.py does on a
            # `length` finish — a length finish at 4096 IS the VI-7 finding. Recorded so a
            # reader knows the pipeline would have retried at this budget.
            "max_tokens_escalate_not_used": int(ocr_cfg.get("max_tokens_escalate", 8192)),
            "temperature": temperature,
            "repetition_detection": repetition,
            "prompt_path": str(ocr_cfg.get("prompt_path")),
        },
        "numbers": {
            "n_pages": len(pages),
            "n_pages_scored": len(cers),
            "median_cer": median_cer,
            "mean_cer": mean(cers),
            "max_cer": max(cers) if cers else None,
            "pass_bar": pass_bar,
            "marginal_bar": marginal_bar,
            "finish_reasons": finishes,
            "completion_tokens": token_counts,
            "completion_tokens_max": max(token_counts) if token_counts else None,
            "completion_tokens_median": (statistics.median(token_counts) if token_counts else None),
            "wer": None,
            "wer_reason": "zh has whitespace_words=False — CER only (plan B2 item 5)",
        },
        "verdict": verdict,
        "rule": (
            f"median CER <= {OCR_PASS_MULTIPLE}x the RU clean-set median "
            f"({pass_bar:.4f}) with zero repetition/length finishes -> served adequately; "
            f"<= {OCR_MARGINAL_MULTIPLE}x ({marginal_bar:.4f}) -> marginal"
        ),
    }
    write_scored(log, scored)
    print(
        f"VERDICT P-OCR (VI-6,VI-7) {verdict}: median_CER={_fmt(median_cer)} "
        f"(RU baseline {OCR_RU_CLEAN_MEDIAN_CER}, pass bar {pass_bar:.4f}) "
        f"finishes={finishes} WER=null-by-rule [{OCR_ENDPOINT}]"
    )
    return 0 if verdict == "SERVED-ADEQUATELY" else 1


# ----------------------------------------------------------------------------- P-RERANK


def _ndcg_single_relevant(rank: int) -> float:
    """nDCG@10 with exactly one relevant document: 1/log2(rank+1), 0 beyond rank 10."""
    return 0.0 if rank > 10 else 1.0 / math.log2(rank + 1)


def cmd_rerank(args: argparse.Namespace) -> int:
    client = LLMClient()
    client.require_ready()
    dispatch = require_dispatch(client, required=args.require_dispatch)
    probe_rerank_family(client, RERANK_ENDPOINT)

    pairs = {p["pair_id"]: p for p in load_jsonl(PACK_DIR / "p-embed" / "pairs.jsonl")}
    queries = load_jsonl(PACK_DIR / "p-rerank" / "queries.jsonl")
    started = time.monotonic()
    log = RawLog(Path(args.out), resume=args.resume)

    def run_query(row: dict[str, Any]) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "kind": "query",
            "query_id": row["query_id"],
            "gold_pair_id": row["gold_pair_id"],
        }
        for lang in LANGS:
            docs = [pairs[pid][lang] for pid in row["candidate_pair_ids"]]
            scores = client.rerank(
                row["query_zh"], docs, model=RERANK_ENDPOINT, extra_body=dict(NO_CACHE)
            )
            order = sorted(range(len(docs)), key=lambda j: -scores[j])
            rank = order.index(0) + 1  # the gold is always candidate 0 in the pack
            entry[f"rank_{lang}"] = rank
            entry[f"scores_{lang}"] = scores
        # Same-day EN control: the SAME item asked in English over the EN candidates.
        docs_en = [pairs[pid]["en"] for pid in row["candidate_pair_ids"]]
        scores_en = client.rerank(
            row["query_en"], docs_en, model=RERANK_ENDPOINT, extra_body=dict(NO_CACHE)
        )
        order_en = sorted(range(len(docs_en)), key=lambda j: -scores_en[j])
        entry["rank_en_query_en_doc"] = order_en.index(0) + 1
        return entry

    # M-3 units: ONE query each (four rerank calls apiece).
    for row in queries:
        log.run(f"query:{row['query_id']}", lambda row=row: run_query(row))

    rows = log.ok_rows("query")
    cells = {lang: [_ndcg_single_relevant(int(r[f"rank_{lang}"])) for r in rows] for lang in LANGS}
    en_control = [_ndcg_single_relevant(int(r["rank_en_query_en_doc"])) for r in rows]

    numbers: dict[str, Any] = {f"ndcg_zhq_{lang}doc": mean(cells[lang]) for lang in LANGS}
    numbers["ndcg_enq_endoc_control"] = mean(en_control)
    numbers["n_queries"] = len(queries)
    numbers["n_queries_scored"] = len(rows)
    control = numbers["ndcg_enq_endoc_control"] or 0.0
    numbers["zh_vs_en_control_deficit"] = control - (numbers["ndcg_zhq_zhdoc"] or 0.0)
    clauses = {
        f"zhq_{lang}doc": (numbers[f"ndcg_zhq_{lang}doc"] or 0.0) >= RERANK_MIN_NDCG[lang]
        for lang in LANGS
    }
    # M-6: the verdict-bearing RELATIVE clause. The absolute floors above have no committed
    # EN/RU standard behind them, and the candidate windows are a stride over the ru-subset,
    # so 7-9 of each query's 10 negatives are cross-DOMAIN — easier than a realistic
    # candidate set, which makes the absolute bars weaker than they look. The same-day EN
    # control is the calibrated comparator, so it is IN the rule, not merely reported.
    clauses["zh_vs_en_control"] = (
        numbers["zh_vs_en_control_deficit"] <= RERANK_MAX_EN_CONTROL_DEFICIT
    )
    clauses["complete"] = len(rows) == len(queries)
    weakest = min(LANGS, key=lambda lang: numbers[f"ndcg_zhq_{lang}doc"] or 0.0)
    verdict = (
        "SERVED-ADEQUATELY"
        if all(clauses.values())
        else ("INCOMPLETE" if not clauses["complete"] else "NOT-ADEQUATE")
    )
    scored = {
        **run_header("P-RERANK (VI-3)", [RERANK_ENDPOINT], ["/rerank"]),
        "dispatch_url": dispatch,
        "elapsed_s": round(time.monotonic() - started, 2),
        "numbers": numbers,
        "clauses": clauses,
        "clause_basis": {
            **{f"zhq_{lang}doc": "sanity floor, uncalibrated" for lang in LANGS},
            "zh_vs_en_control": "same-day in-pack control (EN query over EN documents)",
        },
        "weakest_cell": weakest,
        "verdict": verdict,
        "rule": "nDCG@10 per (zh query x doc language): "
        + ", ".join(f"{lang} >= {RERANK_MIN_NDCG[lang]} (sanity floor)" for lang in LANGS)
        + f"; AND nDCG(zh,zh) >= nDCG(en,en control) - {RERANK_MAX_EN_CONTROL_DEFICIT}",
    }
    write_scored(log, scored)
    print(
        "VERDICT P-RERANK (VI-3) "
        + verdict
        + ": "
        + " ".join(f"zhq-{lang}doc={_fmt(numbers[f'ndcg_zhq_{lang}doc'])}" for lang in LANGS)
        + f" en-control={_fmt(numbers['ndcg_enq_endoc_control'])} weakest={weakest}"
        + f" [{RERANK_ENDPOINT}]"
    )
    return 0 if verdict == "SERVED-ADEQUATELY" else 1


# --------------------------------------------------------------------------- P-GENERATE


def _answer_language_ok(answer: str) -> tuple[bool, dict[str, float]]:
    """The M-2 answer-language clause: Han share >= 0.30 and NO Cyrillic at all.

    Character-level shares (``km.common.lang.script_shares``) — see
    :data:`GENERATE_MIN_HAN_SHARE` for why the word-unit reading is the wrong instrument
    here. The Cyrillic veto is what keeps the clause from passing an answer that drifted
    into the other non-query language; Latin is NOT vetoed, because identifiers, standard
    designators and units are Latin inside correct Chinese.
    """
    shares = {script.value: share for script, share in script_shares(answer).items()}
    ok = shares.get("han", 0.0) >= GENERATE_MIN_HAN_SHARE and shares.get("cyrillic", 0.0) == 0.0
    return ok, shares


class _CiteBlock:
    """The minimal shape ``post_checks.citation_check`` reads (a ``cite_id``)."""

    def __init__(self, cite_id: int) -> None:
        self.cite_id = cite_id


_COMPOSER_SYSTEM = (
    "You answer strictly from the numbered sources below. Answer in the SAME language as "
    "the question. Every sentence that asserts a fact must end with a citation marker of "
    "the form [n] naming the source it came from. Do not assert anything the sources do "
    "not say."
)


def cmd_generate(args: argparse.Namespace) -> int:
    from km.retrieval.post_checks import citation_check

    # M-1: the real precondition is that zh is ACTIVE, not merely that E8's A3 shipped.
    # post_checks builds its sentence splitter from the ACTIVE codes
    # (`_build_split_pattern(active_codes)`), so with zh inactive a zh paragraph never splits
    # into sentences, every sentence is exempt, and the citation-fail rate is VACUOUSLY 0 —
    # a pass would be an artifact of the checker. `km.common.lang` caches the active set for
    # the process lifetime, so this reads the km.toml of the checkout the runner ran from.
    if "zh" not in active():
        raise SystemExit(
            "P-GENERATE requires zh in [languages].active (E9 B1). This checkout's active "
            f"set is {sorted(active())}: post_checks' sentence splitter has no Han branch, so "
            "every zh sentence would be exempt from the citation check and the fail rate "
            "would be vacuously 0. Run this probe from a checkout whose km.toml has zh "
            "active — do not 'fix' it by relaxing the check."
        )

    client = LLMClient()
    client.require_ready()
    dispatch = require_dispatch(client, required=args.require_dispatch)
    probe_chat_family(client, GENERATE_ENDPOINT)

    pairs = {p["pair_id"]: p for p in load_jsonl(PACK_DIR / "p-embed" / "pairs.jsonl")}
    queries = load_jsonl(PACK_DIR / "p-generate" / "queries.jsonl")
    blocks = [_CiteBlock(i + 1) for i in range(3)]
    started = time.monotonic()
    log = RawLog(Path(args.out), resume=args.resume)

    def run_query(row: dict[str, Any]) -> dict[str, Any]:
        entry: dict[str, Any] = {"kind": "query", "query_id": row["query_id"]}
        for arm, lang in (("zh", "zh"), ("en_control", "en")):
            sources = "\n".join(
                f"[{i + 1}] {pairs[pid][lang]}" for i, pid in enumerate(row["context_pair_ids"])
            )
            question = row["query_zh"] if arm == "zh" else row["query_en"]
            answer = client.generate(
                [
                    {"role": "system", "content": _COMPOSER_SYSTEM},
                    {"role": "user", "content": f"{sources}\n\n{question}"},
                ],
                model=GENERATE_ENDPOINT,
                max_tokens=512,
                temperature=0.0,
                extra_body=dict(NO_CACHE),
            )
            check = citation_check(answer, blocks)
            entry[f"{arm}_answer"] = answer
            entry[f"{arm}_ok"] = check.ok
            entry[f"{arm}_unresolved_refs"] = list(check.unresolved_refs)
            entry[f"{arm}_uncited_sentences"] = list(check.uncited_sentences)
            if arm == "zh":
                lang_ok, shares = _answer_language_ok(answer)
                entry["zh_script_shares"] = shares
                entry["zh_answer_language_ok"] = lang_ok
        return entry

    # M-3 units: ONE query each (the zh arm plus its EN control).
    for row in queries:
        log.run(f"query:{row['query_id']}", lambda row=row: run_query(row))

    rows = log.ok_rows("query")
    zh_fail = sum(1 for r in rows if not r["zh_ok"])
    en_fail = sum(1 for r in rows if not r["en_control_ok"])
    han_answers = sum(1 for r in rows if r["zh_answer_language_ok"])
    n = len(rows) or 1
    numbers = {
        "n_queries": len(queries),
        "n_queries_scored": len(rows),
        "zh_citation_fail_rate": zh_fail / n,
        "en_control_citation_fail_rate": en_fail / n,
        "zh_answer_language_ok": han_answers,
        "zh_answer_language_rate": han_answers / n,
    }
    deficit = numbers["zh_citation_fail_rate"] - numbers["en_control_citation_fail_rate"]
    clauses = {
        "citation_parity": deficit <= GENERATE_MAX_CITATION_FAIL_DEFICIT,
        "answer_language": han_answers >= GENERATE_MIN_ANSWER_LANGUAGE_OK,
        "complete": len(rows) == len(queries),
    }
    verdict = (
        "SERVED-ADEQUATELY"
        if all(clauses.values())
        else ("INCOMPLETE" if not clauses["complete"] else "NOT-ADEQUATE")
    )
    scored = {
        **run_header("P-GENERATE (VI-9)", [GENERATE_ENDPOINT], ["/chat/completions"]),
        "dispatch_url": dispatch,
        "elapsed_s": round(time.monotonic() - started, 2),
        "precondition_checked": "zh in [languages].active",
        "active_languages": sorted(active()),
        "numbers": numbers,
        "citation_fail_deficit": deficit,
        "clauses": clauses,
        "verdict": verdict,
        "rule": (
            f"zh citation-fail rate <= the same-day EN control + "
            f"{GENERATE_MAX_CITATION_FAIL_DEFICIT}; and >= {GENERATE_MIN_ANSWER_LANGUAGE_OK} "
            f"of {n} zh answers carry Han share >= {GENERATE_MIN_HAN_SHARE}, zero Cyrillic"
        ),
    }
    write_scored(log, scored)
    print(
        f"VERDICT P-GENERATE (VI-9) {verdict}: zh_citation_fail="
        f"{_fmt(numbers['zh_citation_fail_rate'])} en_control="
        f"{_fmt(numbers['en_control_citation_fail_rate'])} "
        f"answer_lang={_fmt(numbers['zh_answer_language_rate'])} [{GENERATE_ENDPOINT}]"
    )
    return 0 if verdict == "SERVED-ADEQUATELY" else 1


# ------------------------------------------------------------------------------------ CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--log-level", default="INFO")
    subparsers = parser.add_subparsers(dest="command", required=True)

    def common(sub: argparse.ArgumentParser, *, dispatch_default: bool) -> None:
        sub.add_argument("--out", required=True, help="output directory (raw.jsonl + scored.json)")
        sub.add_argument(
            "--sitting",
            type=int,
            choices=(1, 2),
            default=None,
            help=(
                "pin the owner sitting: 1 = the ingestion set, 2 = the retrieval set. It "
                "selects the embed alias and refuses a probe that belongs to the other "
                "sitting (the machine serves one set at a time)"
            ),
        )
        sub.add_argument(
            "--resume",
            action="store_true",
            help=(
                "continue an interrupted run: units already recorded in --out/raw.jsonl are "
                "skipped (a unit that ERRORED is retried)"
            ),
        )
        sub.add_argument(
            "--require-dispatch",
            action=argparse.BooleanOptionalAction,
            default=dispatch_default,
            help="refuse to run without KM_DISPATCH_URL (the ingestion workers' posture)",
        )

    p_embed = subparsers.add_parser("embed", help="P-EMBED (VI-1)")
    p_embed.add_argument("--model", default=None, help="default: the --sitting alias")
    common(p_embed, dispatch_default=False)
    p_embed.set_defaults(func=cmd_embed)

    p_visual = subparsers.add_parser("visual", help="P-VISUAL (VI-2)")
    p_visual.add_argument("--model", default=None, help="default: the --sitting alias")
    p_visual.add_argument("--images", required=True, help="dir of pv-NN-{zh,en,ru}.png renders")
    common(p_visual, dispatch_default=False)
    p_visual.set_defaults(func=cmd_visual)

    p_extract = subparsers.add_parser("extract", help="P-EXTRACT (VI-4, VI-5)")
    common(p_extract, dispatch_default=True)
    p_extract.set_defaults(func=cmd_extract)

    p_ocr = subparsers.add_parser("ocr", help="P-OCR (VI-6, VI-7)")
    p_ocr.add_argument("--pages", required=True, help="dir of po-NN.png degraded page renders")
    p_ocr.add_argument("--transcripts", required=True, help="dir of po-NN.txt silver transcripts")
    common(p_ocr, dispatch_default=True)
    p_ocr.set_defaults(func=cmd_ocr)

    p_rerank = subparsers.add_parser("rerank", help="P-RERANK (VI-3, sitting 2)")
    common(p_rerank, dispatch_default=False)
    p_rerank.set_defaults(func=cmd_rerank)

    p_generate = subparsers.add_parser("generate", help="P-GENERATE (VI-9, sitting 2)")
    common(p_generate, dispatch_default=False)
    p_generate.set_defaults(func=cmd_generate)
    return parser


def apply_sitting(args: argparse.Namespace) -> None:
    """Resolve ``--model`` against ``--sitting`` (m-7), refusing a mismatch."""
    command = str(args.command)
    sitting = getattr(args, "sitting", None)
    if sitting is not None:
        allowed = SITTINGS[int(sitting)]
        if command not in allowed:
            other = next(n for n, probes in SITTINGS.items() if command in probes)
            raise SystemExit(
                f"probe {command!r} belongs to sitting {other}, not sitting {sitting}: the "
                "machine serves the ingestion set XOR the retrieval set, so its endpoints are "
                "not up in this sitting (docs/model-mapping.md)."
            )
        pinned = allowed[command]
        if pinned is not None:
            if getattr(args, "model", None) not in (None, pinned):
                raise SystemExit(
                    f"--model {args.model!r} contradicts --sitting {sitting}, which serves "
                    f"{pinned!r}. Drop one of them."
                )
            args.model = pinned
    if getattr(args, "model", None) is None and command in DEFAULT_MODELS:
        args.model = DEFAULT_MODELS[command]


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=getattr(logging, str(args.log_level).upper(), logging.INFO))
    apply_sitting(args)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
