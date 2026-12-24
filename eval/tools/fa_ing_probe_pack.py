#!/usr/bin/env python3
"""FA-B2 INGESTION-set probes for Farsi (OI-868, leg L8 of the ING-2 sitting): P-EMBED-FA, P-VISUAL-FA,
P-EXTRACT-FA, P-OCR-FA and P-FIGURE-FA.

VOID ON VERSION 2 (CAND2 review MINOR-5, D-408): READING_TREE_PROMPT_SHAS names only the pre-R-142-200 v1 renders, so on
a tree that holds fa out of the prompt enumeration (D-393 option C) runs A/B refuse; leg L8 was struck at the ING-2
restart (ING2-RESTART-READINESS S5.10 B11, D-394). The refusal is the intended failure; do not re-pin to bypass it.

Session 142 lane s142-ing2-inst (builder B11). The ingestion half of the Farsi model-plane probes; the retrieval half
(P-RERANK-FA, P-GENERATE-FA) is ``eval/tools/fa_probe_pack.py`` and is already read. The readout rules are
pre-registered in ``eval/packs/model-validator/fa-scope-ing/PREREG.md`` and mirrored here as module constants; nothing
in this file reads a number off a run to set a bar.

Inputs are AUTHORED, never corpus text: the fa-scope Persian renderings (``fa-scope/fa_text.json``) of the zh-scope
English sentences, the zh-scope en/ru visual pages (by path), and this pack's own Persian/English twin passages
(``passages.jsonl``) and figure cards (``figures.jsonl``). Page and figure images are rendered locally at the sitting
(``RENDER.md``); this runner writes their HTML sources (``write-sources``) and never renders.

Every live call goes through ``km.common.llm.LLMClient`` (the LiteLLM gateway, self-admitted at km-dispatch; a live
leg REFUSES without ``KM_DISPATCH_URL``), busts the response cache, and names no host or port. The extract call states
``enable_thinking`` False through ``thinking_kwargs``; the OCR and figure calls are production's ``ocr_page``, which
takes no extra body (a recorded deviation, PREREG section 0). Units fan out through ``km.common.bounded_run`` at the
width ``resolve_fanout_width`` gives for the aliases a leg touches; the achieved width is in ``scored.json``. The
engine identity of every alias a leg touches is read at the start and the end; a compared field that moves makes the
run VOID. ``raw.jsonl`` is written one unit at a time, flushed, under ``<out>/local-only/``; ``--resume`` re-runs only
missing or errored units; a run that did not record every unit reads INCOMPLETE.

  python eval/tools/fa_ing_probe_pack.py self-test --out DIR              # zero model cost: C1-C4 evidence
  python eval/tools/fa_ing_probe_pack.py cost --out DIR                   # zero model cost: the sitting's cost
  python eval/tools/fa_ing_probe_pack.py write-sources --out DIR          # the HTML sources RENDER.md renders
  python eval/tools/fa_ing_probe_pack.py embed   --adapter live --run A --out DIR
  python eval/tools/fa_ing_probe_pack.py visual  --adapter live --run A --images DIR --out DIR
  python eval/tools/fa_ing_probe_pack.py extract --adapter live --run A --out DIR
  python eval/tools/fa_ing_probe_pack.py ocr     --adapter live --run A --alias km-ocr --pages DIR --out DIR
  python eval/tools/fa_ing_probe_pack.py figure  --adapter live --run A --images DIR --out DIR
  python eval/tools/fa_ing_probe_pack.py twin --a DIR_A --b DIR_B         # the reading of a twin pair
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
import statistics
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT / "src", REPO_ROOT / "eval" / "tools"):
    if str(_p) not in sys.path:  # pragma: no cover - import bootstrap
        sys.path.insert(0, str(_p))

import fa_probe_pack as fpp  # noqa: E402
import zh_probe_pack as zpp  # noqa: E402

ZH_PACK = REPO_ROOT / "eval" / "packs" / "model-validator" / "zh-scope"
ING_PACK = REPO_ROOT / "eval" / "packs" / "model-validator" / "fa-scope-ing"
NO_CACHE: dict[str, Any] = dict(fpp.NO_CACHE)
TRUST_LABEL = "fa ingestion probe pack (authored), single-sitting reading"

EMBED_ALIAS = "km-embed-text-ingestion"
VISUAL_ALIAS = "km-embed-visual-ingestion"
EXTRACT_ALIASES = ("km-extract-1", "km-extract-2")
OCR_ALIASES = ("km-ocr", "km-ocr-dots")
#: The figure stage calls ``ctx.llm.ocr_page`` with no ``model`` (figure_stage.prepare_figures ``_ask``), so the
#: alias is ``LLMClient.ocr_page``'s default.
FIGURE_ALIAS = "km-ocr"

VERDICT_OK, VERDICT_NOT, VERDICT_INCOMPLETE = "SERVED-ADEQUATELY", "NOT-ADEQUATE", "INCOMPLETE"
VERDICT_VOID, VERDICT_NO_CONTROL = "VOID", "CONTROL-INVALID"
#: The verdicts that read NO READING under C0 (an incomplete run, a moved identity, a broken same-day control).
NO_READING_VERDICTS = (VERDICT_INCOMPLETE, VERDICT_VOID, VERDICT_NO_CONTROL)
TWIN_NO_READING = "NO READING"
NOT_EXERCISED = "(not exercised)"

# ------------------------------------------------------------------ PRE-REGISTERED (fa-scope-ing/PREREG.md)
#: P-EMBED-FA (section 1). Floors are uncalibrated sanity floors (the zh pack's); the two parity clauses read a
#: control measured in the same sitting.
EMBED_MIN_PAIR_COSINE = 0.60
EMBED_MIN_SEPARATION = 0.15
EMBED_MAX_RU_EN_DEFICIT = 0.05
EMBED_MIN_FA_FA_R1 = 0.60
EMBED_MIN_FA_FA_R5 = 0.80
EMBED_MIN_FA_EN_R5 = 0.70
EMBED_MAX_R5_EN_CONTROL_DEFICIT = 0.10
EMBED_STRIDE_NONPARTNERS = 10
#: P-VISUAL-FA (section 2): page identification fa -> en over the 10 pages.
VISUAL_DIM = zpp.VISUAL_DIM
VISUAL_MIN_FA_EN_TOP1 = 9
VISUAL_MAX_TOP1_CONTROL_DEFICIT = 1
#: The zh-shape absolute-cosine clause, REPORT-ONLY here (script-appearance confound, PREREG section 2).
VISUAL_REPORT_ONLY_COS_DEFICIT = 0.05
#: P-EXTRACT-FA (section 3).
EXTRACT_BATCH = 4
EXTRACT_MIN_GROUNDED = 0.90
EXTRACT_MAX_GROUNDED_EN_DEFICIT = 0.03
EXTRACT_MIN_CLAIM_YIELD_VS_EN = 0.50
#: P-OCR-FA (section 4). 0.0519 = 3 x the RU clean-set median 0.0173 (the zh pack's bar, historical).
OCR_MAX_MEDIAN_CER = zpp.OCR_RU_CLEAN_MEDIAN_CER * zpp.OCR_PASS_MULTIPLE
#: The same band as an additive deficit against the same-day, tier-matched EN twins (0.0519 - 0.0173).
OCR_MAX_CER_EN_DEFICIT = 0.035
OCR_SCAN_SEED_FROM = 20261117
OCR_SCAN_MAX_MEDIUM = 3
OCR_SCAN_MIN_MEDIUM = 2
OCR_PAGE_IDS = tuple(f"fx-{i:03d}" for i in range(1, 11))
#: Fable FULL review MAJOR (D-164), uncalibrated sanity clauses registered before the tag: "fa pages with CER above 0.15 or
#: an unreadable layout number at most 1 of 10, and at most the en count plus 1; the fa - en median over the medium-tier
#: pages is at most 0.10."
OCR_BAD_PAGE_CER = 0.15
OCR_MAX_BAD_PAGES = 1
OCR_MAX_BAD_PAGES_OVER_EN = 1
OCR_MAX_MEDIUM_DEFICIT = 0.10
#: Review m2: the EN twin control is valid only while its median CER is at most the RU clean-set median 0.0173.
OCR_EN_CONTROL_MAX_MEDIAN = zpp.OCR_RU_CLEAN_MEDIAN_CER
#: Review m3 (PLANE.15): a rehearsal unit's checkable answer — an OCR / figure transcription within this CER.
CHECKABLE_MAX_CER = 0.15
#: D3 (D-164): the reading of record of P-EXTRACT-FA runs on the ING-2 candidate tree, whose rendered extractor prompt
#: is this sha (H-VERSION, D-117); runs A and B refuse any other bytes; a rehearsal records them.
READING_TREE_PROMPT_SHA256 = "3ca6a498e90fdab584f8214fa201594adb85296d08702f291604aab2e5137da5"
#: D-187: the candidate may ship either registered render — with the D2 sentence (3ca6a498…, v1.md) or, if the D2 kit
#: or a TC-FA-4 card takes D2 out, without it (3eed703b…, v1.3-fa.md); runs A and B accept either and record which.
READING_TREE_PROMPT_SHAS: dict[str, str] = {
    READING_TREE_PROMPT_SHA256: "with D2 (prompts/extractor/v1.md)",
    "3eed703b2ed0847697891981785204886ec11481fdcdf6688e2a0e0b60e7e5c5": "arm-without-D2",
}
#: D7 (D-164): a reasoning trace in an OCR or figure answer voids the run.
THINK_MARKERS = ("<think>", "</think>")
#: P-FIGURE-FA (section 5).
FIGURE_MIN_PARSED = 11
FIGURE_MAX_PARSED_EN_DEFICIT = 1
FIGURE_MAX_MEDIAN_CER = 0.10
FIGURE_MAX_CER_EN_DEFICIT = 0.035
FIGURE_MIN_DESC_LANGUAGE_OK = 11

# ------------------------------------------------------------------------------------------------ pack


def _jsonl(path: Path) -> list[dict[str, Any]]:
    from km.common.jsonl import read_jsonl

    return read_jsonl(path)


def load_ing_pack() -> dict[str, Any]:
    base = fpp.load_pack()
    pairs = base["pairs"]
    fa_ids = [pid for pid in sorted(pairs) if "fa" in pairs[pid]]
    queries = [
        {
            "query_id": r["query_id"],
            "query_fa": r["query_fa"],
            "query_en": r["query_en"],
            "gold_pair_id": r["gold_pair_id"],
        }
        for r in base["rerank"]
    ]
    pages = _jsonl(ZH_PACK / "p-visual" / "pages.jsonl")
    return {
        "pairs": pairs,
        "fa_ids": fa_ids,
        "queries": queries,
        "visual_pages": pages,
        "passages": _jsonl(ING_PACK / "passages.jsonl"),
        "figures": _jsonl(ING_PACK / "figures.jsonl"),
    }


def persian_digits(n: int) -> str:
    from km.common import fa_fold

    return str(n).translate({ord(str(i)): fa_fold.PERSIAN_DIGITS[i] for i in range(10)})


def passage_reference(p: Mapping[str, Any], lang: str) -> str:
    """The text a perfect OCR of the page reads: the heading, then the passage (the page is exactly these)."""
    return f"{p[f'section_{lang}']}\n\n{p[f'text_{lang}']}"


def figure_reference(f: Mapping[str, Any], lang: str) -> str:
    return "\n".join([f[f"title_{lang}"], *f[f"lines_{lang}"]])


# ---------------------------------------------------------------------------------- sources (HTML)

_FA_FONT = '"Noto Naskh Arabic", "Noto Sans Arabic", serif'
_LATIN_FONT = '"Noto Serif", serif'


def _page_html(lang: str, title: str, heading: str, paras: Sequence[str]) -> str:
    rtl = lang == "fa"
    font = _FA_FONT if rtl else _LATIN_FONT
    direction = ' dir="rtl"' if rtl else ""
    body = "\n".join(f"<p>{html.escape(p)}</p>" for p in paras)
    return (
        f'<!DOCTYPE html>\n<html lang="{lang}"{direction}>\n<head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title>\n<style>\n"
        " @page { size: A4; margin: 20mm; }\n"
        f" body {{ font-family: {font}; font-size: 13pt; line-height: 1.8; }}\n"
        " h1 { font-size: 16pt; border-bottom: 1px solid #000; padding-bottom: 4px; }\n"
        " p { text-align: justify; }\n"
        f"</style></head>\n<body>\n<h1>{html.escape(heading)}</h1>\n{body}\n</body>\n</html>\n"
    )


def _figure_html(lang: str, title: str, lines: Sequence[str]) -> str:
    rtl = lang == "fa"
    font = _FA_FONT if rtl else _LATIN_FONT
    direction = ' dir="rtl"' if rtl else ""
    rows = "\n".join(f'<div class="row">{html.escape(x)}</div>' for x in lines)
    return (
        f'<!DOCTYPE html>\n<html lang="{lang}"{direction}>\n<head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title>\n<style>\n"
        f" body {{ margin: 0; background: #fff; font-family: {font}; }}\n"
        " .card { margin: 18px; padding: 14px 22px; border: 3px solid #222; width: 640px; }\n"
        " .title { font-size: 26px; font-weight: bold; border-bottom: 2px solid #222;"
        " padding-bottom: 6px; margin-bottom: 10px; }\n"
        " .row { font-size: 22px; line-height: 1.7; }\n"
        f'</style></head>\n<body>\n<div class="card">\n<div class="title">{html.escape(title)}</div>\n'
        f"{rows}\n</div>\n</body>\n</html>\n"
    )


def build_sources(pack: Mapping[str, Any]) -> dict[str, str]:
    """``{relative path: html}``, deterministic: the fa visual pages, the OCR page twins and the figure twins.

    The en/ru visual pages are the zh-scope files, rendered by path (RENDER.md); they are not regenerated here.
    """
    out: dict[str, str] = {}
    pairs = pack["pairs"]
    for i, page in enumerate(pack["visual_pages"], 1):
        heading = f"خلاصه فنی (صفحه {persian_digits(i)})"
        paras = [pairs[pid]["fa"] for pid in page["pair_ids"]]
        out[f"visual-fa/{page['page_id']}-fa.html"] = _page_html("fa", heading, heading, paras)
    for p in pack["passages"]:
        if p["passage_id"] not in OCR_PAGE_IDS:
            continue
        n = OCR_PAGE_IDS.index(p["passage_id"]) + 1
        for lang in ("fa", "en"):
            out[f"ocr-{lang}/fa_ing_p{n:02d}.html"] = _page_html(
                lang, p[f"section_{lang}"], p[f"section_{lang}"], [p[f"text_{lang}"]]
            )
    for f in pack["figures"]:
        for lang in ("fa", "en"):
            out[f"fig-{lang}/{f['figure_id']}.html"] = _figure_html(
                lang, f[f"title_{lang}"], f[f"lines_{lang}"]
            )
    return out


def ocr_scan_seed() -> tuple[int, dict[str, str]]:
    """The scan-sim seed of record: the FIRST seed >= OCR_SCAN_SEED_FROM whose ten OCR basenames all draw the light
    or medium tier with 2-3 medium (the owner's planned 80/20 light/moderate scan share, FA-23 section 1), computed
    by the renderer's own pure ``assign_tier``. Both twin directories use the same basenames, so a fa page and its
    EN twin always share a tier and a dpi."""
    import render_scan_sim as rss

    names = [f"fa_ing_p{n:02d}" for n in range(1, 11)]
    seed = OCR_SCAN_SEED_FROM
    while True:
        tiers = rss.assign_tiers(names, seed)
        medium = sum(1 for t in tiers.values() if t == "medium")
        if (
            all(t in ("light", "medium") for t in tiers.values())
            and OCR_SCAN_MIN_MEDIUM <= medium <= OCR_SCAN_MAX_MEDIUM
        ):
            return seed, tiers
        seed += 1


# ------------------------------------------------------------------------------------------ scoring


def conservative_rank(sims: Sequence[float], gold: int) -> int:
    """1 + the number of OTHER candidates scoring >= the gold (ties go against the gold, as fa_probe_pack.gold_rank)."""
    g = sims[gold]
    return 1 + sum(1 for j, s in enumerate(sims) if j != gold and s >= g)


def score_embed(
    vecs: Mapping[str, Sequence[Sequence[float]]], pack: Mapping[str, Any]
) -> dict[str, Any]:
    fa_ids = pack["fa_ids"]
    pairs = pack["pairs"]
    fa, en = vecs["fa"], vecs["en"]
    pair_cos = [zpp.cosine(fa[i], en[i]) for i in range(len(fa_ids))]
    partners = zpp._stride_partners(len(fa_ids), EMBED_STRIDE_NONPARTNERS)
    stride = [zpp.cosine(fa[i], en[j]) for i in range(len(fa_ids)) for j in partners[i]]
    ru_index = [i for i, pid in enumerate(fa_ids) if "ru" in pairs[pid]]
    ru_en = [zpp.cosine(vecs["ru"][k], en[i]) for k, i in enumerate(ru_index)]
    fa_en_on_ru = [pair_cos[i] for i in ru_index]
    index_of = {pid: i for i, pid in enumerate(fa_ids)}
    ranks: dict[str, list[int]] = {"fa_fa": [], "fa_en": [], "en_en": []}
    for qi, q in enumerate(pack["queries"]):
        gold = index_of[q["gold_pair_id"]]
        for arm, qv, pool in (
            ("fa_fa", vecs["q_fa"][qi], fa),
            ("fa_en", vecs["q_fa"][qi], en),
            ("en_en", vecs["q_en"][qi], en),
        ):
            ranks[arm].append(conservative_rank([zpp.cosine(qv, d) for d in pool], gold))

    def r_at(arm: str, k: int) -> float:
        return sum(1 for r in ranks[arm] if r <= k) / len(ranks[arm])

    n: dict[str, Any] = {
        "n_pairs": len(fa_ids),
        "n_ru_pairs": len(ru_index),
        "n_queries": len(pack["queries"]),
        "pair_cosine_mean": zpp.mean(pair_cos),
        "stride_nonpartner_cosine_mean": zpp.mean(stride),
        "ru_en_cosine_mean_30": zpp.mean(ru_en),
        "fa_en_cosine_mean_30": zpp.mean(fa_en_on_ru),
    }
    n["separation"] = (n["pair_cosine_mean"] or 0.0) - (n["stride_nonpartner_cosine_mean"] or 0.0)
    n["ru_en_deficit"] = (n["ru_en_cosine_mean_30"] or 0.0) - (n["fa_en_cosine_mean_30"] or 0.0)
    for arm in ranks:
        n[f"{arm}_r1"] = r_at(arm, 1)
        n[f"{arm}_r5"] = r_at(arm, 5)
    n["fa_fa_r5_vs_en_en_r5_deficit"] = n["en_en_r5"] - n["fa_fa_r5"]
    clauses = {
        "pair_cosine": (n["pair_cosine_mean"] or 0.0) >= EMBED_MIN_PAIR_COSINE,
        "separation": n["separation"] >= EMBED_MIN_SEPARATION,
        "ru_en_parity": n["ru_en_deficit"] <= EMBED_MAX_RU_EN_DEFICIT + 1e-12,
        "fa_fa_r1": n["fa_fa_r1"] >= EMBED_MIN_FA_FA_R1 - 1e-12,
        "fa_fa_r5": n["fa_fa_r5"] >= EMBED_MIN_FA_FA_R5 - 1e-12,
        "fa_en_r5": n["fa_en_r5"] >= EMBED_MIN_FA_EN_R5 - 1e-12,
        "fa_vs_en_control_r5": n["fa_fa_r5_vs_en_en_r5_deficit"]
        <= EMBED_MAX_R5_EN_CONTROL_DEFICIT + 1e-12,
    }
    basis = {k: "sanity floor, uncalibrated" for k in clauses}
    basis["ru_en_parity"] = "same-day in-pack control (ru<->en on the 30 three-language pairs)"
    basis["fa_vs_en_control_r5"] = "same-day in-pack control (en query -> en pool, same 30 items)"
    return {
        "numbers": n,
        "ranks": ranks,
        "clauses": clauses,
        "clause_basis": basis,
        "verdict": VERDICT_OK if all(clauses.values()) else VERDICT_NOT,
    }


def score_visual(
    vecs: Mapping[str, Mapping[str, Sequence[float]]],
    page_ids: Sequence[str],
    persian_pages: Sequence[str] = (),
) -> dict[str, Any]:
    """Page identification: for each fa page, is its own en twin the nearest of the en pages (ties against)?"""
    complete = all(set(vecs.get(p, {})) >= {"fa", "en", "ru"} for p in page_ids)
    if not complete:
        return {
            "numbers": {"n_pages": len(page_ids)},
            "clauses": {"complete": False},
            "verdict": VERDICT_INCOMPLETE,
        }

    hit_pages: dict[str, set[str]] = {"fa": set(), "ru": set()}

    def top1(src: str) -> tuple[int, list[float]]:
        hits, margins = 0, []
        for i, p in enumerate(page_ids):
            sims = [zpp.cosine(vecs[p][src], vecs[q]["en"]) for q in page_ids]
            if conservative_rank(sims, i) == 1:
                hits += 1
                hit_pages[src].add(p)
            margins.append(sims[i] - max(s for j, s in enumerate(sims) if j != i))
        return hits, margins

    fa_hits, fa_margin = top1("fa")
    ru_hits, ru_margin = top1("ru")
    cos = {
        f"cos_{a}_{b}_mean": statistics.fmean(zpp.cosine(vecs[p][a], vecs[p][b]) for p in page_ids)
        for a, b in (("fa", "en"), ("fa", "ru"), ("ru", "en"))
    }
    n = {
        "n_pages": len(page_ids),
        "fa_en_top1": fa_hits,
        "ru_en_top1_control": ru_hits,
        "fa_en_margin_mean": statistics.fmean(fa_margin),
        "ru_en_margin_mean": statistics.fmean(ru_margin),
        "persian_reading_pages": list(persian_pages),
        "fa_en_top1_persian_reading_pages": sum(1 for p in persian_pages if p in hit_pages["fa"]),
        "ru_en_top1_persian_reading_pages_control": sum(
            1 for p in persian_pages if p in hit_pages["ru"]
        ),
        **cos,
    }
    base = n["cos_ru_en_mean"]
    report_only = {
        "zh_shape_fa_en_vs_ru_en": n["cos_fa_en_mean"] >= base - VISUAL_REPORT_ONLY_COS_DEFICIT,
        "zh_shape_fa_ru_vs_ru_en": n["cos_fa_ru_mean"] >= base - VISUAL_REPORT_ONLY_COS_DEFICIT,
    }
    clauses = {
        "complete": True,
        "fa_en_top1": fa_hits >= VISUAL_MIN_FA_EN_TOP1,
        "fa_vs_ru_control_top1": fa_hits >= ru_hits - VISUAL_MAX_TOP1_CONTROL_DEFICIT,
    }
    return {
        "numbers": n,
        "clauses": clauses,
        "clause_basis": {
            "fa_en_top1": "sanity floor, uncalibrated",
            "fa_vs_ru_control_top1": "same-day in-pack control (ru page -> en pages)",
        },
        "report_only": report_only,
        "verdict": VERDICT_OK if all(clauses.values()) else VERDICT_NOT,
    }


def claim_grounding(text: str, claims: Sequence[Any], lang: str) -> dict[str, Any]:
    """Production's quote-to-span ladder over ONE chunk: a claim is GROUNDED when its model offsets slice the quote
    exactly or ``_locate_quote`` (with the fa fold tier where ``_fa_tier_applies``) places it uniquely. The raw
    offset match is kept as a report-only count (the zh sitting's 2-of-327 instrument lesson, OI-278)."""
    from km.claims.extract import _fa_tier_applies, _locate_quote, _occurs_in_chunk

    fa_tier = _fa_tier_applies({"language": lang})
    grounded = offset_exact = ambiguous = absent = 0
    for claim in claims:
        start, end, quote = zpp._claim_span(claim)
        if quote is None:
            absent += 1
            continue
        exact = start is not None and end is not None and text[start:end] == quote
        offset_exact += int(exact)
        if exact or _locate_quote(text, quote, fa_tier=fa_tier) is not None:
            grounded += 1
        elif _occurs_in_chunk(text, quote, fa_tier=fa_tier):
            ambiguous += 1
        else:
            absent += 1
    return {
        "n_claims": len(claims),
        "grounded": grounded,
        "offset_exact_report_only": offset_exact,
        "ambiguous": ambiguous,
        "absent": absent,
        "fa_tier": fa_tier,
    }


def extract_batch_record(
    batch: Sequence[Mapping[str, Any]], lang: str, text: str
) -> dict[str, Any]:
    from km.claims.prompt import ExtractorOutputError, validate_extractor_output

    rec: dict[str, Any] = {"lang": lang, "passage_ids": [p["passage_id"] for p in batch]}
    try:
        envelope = validate_extractor_output(text)
    except ExtractorOutputError as exc:
        rec.update(
            schema_valid=False, schema_errors=[str(e) for e in getattr(exc, "errors", []) or []]
        )
        return rec
    rec["schema_valid"] = True
    per = []
    for j, p in enumerate(batch):
        block = (envelope.get("chunks") or {}).get(str(j)) or {}
        claims = list(block.get("claims") or [])
        per.append(
            {"passage_id": p["passage_id"], **claim_grounding(p[f"text_{lang}"], claims, lang)}
        )
    rec["passages"] = per
    return rec


def score_extract(
    rows: Sequence[Mapping[str, Any]], n_batches: Mapping[str, int]
) -> dict[str, Any]:
    by_lang: dict[str, list[Mapping[str, Any]]] = {"fa": [], "en": []}
    for r in rows:
        by_lang[str(r["lang"])].append(r)
    n: dict[str, Any] = {}
    for lang, rs in by_lang.items():
        pp = [p for r in rs for p in (r.get("passages") or [])]
        claims = sum(int(p["n_claims"]) for p in pp)
        n[f"{lang}_batches_recorded"] = len(rs)
        n[f"{lang}_schema_valid_batches"] = sum(1 for r in rs if r.get("schema_valid"))
        n[f"{lang}_claims"] = claims
        n[f"{lang}_grounded"] = sum(int(p["grounded"]) for p in pp)
        n[f"{lang}_grounded_rate"] = (n[f"{lang}_grounded"] / claims) if claims else None
        n[f"{lang}_offset_exact_report_only"] = sum(int(p["offset_exact_report_only"]) for p in pp)
        n[f"{lang}_ambiguous"] = sum(int(p["ambiguous"]) for p in pp)
        n[f"{lang}_absent"] = sum(int(p["absent"]) for p in pp)
    complete = all(n[f"{lang}_batches_recorded"] == n_batches[lang] for lang in ("fa", "en"))
    control_ok = n["en_schema_valid_batches"] == n_batches["en"] and n["en_claims"] > 0
    fa_rate = n["fa_grounded_rate"] or 0.0
    en_rate = n["en_grounded_rate"] or 0.0
    n["fa_vs_en_grounded_deficit"] = en_rate - fa_rate
    clauses = {
        "complete": complete,
        "en_control_valid": control_ok,
        "fa_schema_valid": n["fa_schema_valid_batches"] == n_batches["fa"],
        "fa_claim_yield": n["fa_claims"] >= EXTRACT_MIN_CLAIM_YIELD_VS_EN * n["en_claims"]
        and n["fa_claims"] > 0,
        "fa_grounded_floor": fa_rate >= EXTRACT_MIN_GROUNDED - 1e-12,
        "fa_grounded_parity": n["fa_vs_en_grounded_deficit"]
        <= EXTRACT_MAX_GROUNDED_EN_DEFICIT + 1e-12,
    }
    if not complete:
        verdict = VERDICT_INCOMPLETE
    elif not control_ok:
        verdict = VERDICT_NO_CONTROL
    else:
        verdict = VERDICT_OK if all(clauses.values()) else VERDICT_NOT
    return {
        "numbers": n,
        "clauses": clauses,
        "clause_basis": {
            "fa_schema_valid": "by construction (constrained decoding, D-IMPL-115)",
            "fa_claim_yield": "sanity floor, uncalibrated",
            "fa_grounded_floor": "sanity floor, uncalibrated",
            "fa_grounded_parity": "same-day in-pack control (the EN twin passages)",
        },
        "verdict": verdict,
    }


def fold_for_score(text: str) -> str:
    """The scoring fold, applied to BOTH sides: production's FTS split fold (fa_fold DELTA_FTS_SPLIT: bidi controls
    and marks dropped, presentation forms expanded, Arabic yeh/kaf -> Persian, ZWNJ -> space, digits -> ASCII), then
    the F5 canonicalization (markdown structure and whitespace). What search sees is what is scored."""
    from ocr_silver_align import canonical_text

    from km.common import fa_fold

    return canonical_text(fa_fold.fold_view(text, fa_fold.DELTA_FTS_SPLIT)[0])


def text_cer(reference: str, output: str) -> float:
    """Character error rate of ``output`` against ``reference`` after :func:`fold_for_score` on both sides; an empty
    reference never occurs in this pack (the self-test audits it)."""
    from rapidfuzz.distance import Levenshtein

    ref = fold_for_score(reference)
    out = fold_for_score(output)
    return Levenshtein.distance(ref, out) / len(ref)


def orthography_counts(text: str) -> dict[str, int]:
    """Report-only: what the fold hides (Arabic yeh/kaf, ZWNJ, bidi marks) counted on the RAW output."""
    from km.common import fa_fold

    return {
        "arabic_yeh_kaf": sum(text.count(c) for c in fpp.ARABIC_YEH_KAF),
        "zwnj": text.count(fa_fold.ZWNJ),
        "bidi": sum(1 for c in text if c in fa_fold.BIDI_CONTROLS or c in fa_fold.BIDI_MARKS),
    }


def _median(xs: Sequence[float]) -> float | None:
    return statistics.median(xs) if xs else None


def token_recall(reference: str, output: str) -> float:
    """Report-only (review m4): the share of the reference's folded whitespace tokens found in the output (multiset)."""
    from collections import Counter

    ref = Counter(fold_for_score(reference).split())
    out = Counter(fold_for_score(output).split())
    total = sum(ref.values())
    return sum(min(c, out[t]) for t, c in ref.items()) / total if total else 0.0


def has_think_block(text: str) -> bool:
    return any(m in (text or "") for m in THINK_MARKERS)


def persian_reading_pages(pack: Mapping[str, Any]) -> list[str]:
    """Review m1: the visual pages whose fa text carries no ASCII letter or digit — identifying them needs Persian
    reading, not a shared Latin designator."""
    out = []
    for pg in pack["visual_pages"]:
        text = " ".join(pack["pairs"][pid]["fa"] for pid in pg["pair_ids"])
        if not any(c.isascii() and c.isalnum() for c in text):
            out.append(pg["page_id"])
    return out


def score_ocr(rows: Sequence[Mapping[str, Any]], n_pages: int) -> dict[str, Any]:
    cer = {lang: [float(r["cer"]) for r in rows if r["lang"] == lang] for lang in ("fa", "en")}
    bad = {
        lang: sum(
            1
            for r in rows
            if r["lang"] == lang
            and (float(r["cer"]) > OCR_BAD_PAGE_CER or r.get("layout_ok") is False)
        )
        for lang in ("fa", "en")
    }
    medium = {
        lang: [float(r["cer"]) for r in rows if r["lang"] == lang and r.get("tier") == "medium"]
        for lang in ("fa", "en")
    }
    bad_finish_fa = sum(
        1
        for r in rows
        if r["lang"] == "fa"
        and (r.get("finish_reason") == "length" or "repetition" in str(r.get("stop_reason") or ""))
    )
    n = {
        "n_pages_per_language": n_pages,
        "fa_pages_scored": len(cer["fa"]),
        "en_pages_scored": len(cer["en"]),
        "fa_median_cer": _median(cer["fa"]),
        "en_median_cer": _median(cer["en"]),
        "fa_max_cer": max(cer["fa"]) if cer["fa"] else None,
        "fa_bad_finishes": bad_finish_fa,
        "fa_layout_unreadable": sum(
            1 for r in rows if r["lang"] == "fa" and r.get("layout_ok") is False
        ),
        "fa_picture_flagged": sum(1 for r in rows if r["lang"] == "fa" and r.get("picture_flag")),
        "fa_arabic_yeh_kaf_report_only": sum(
            int(r["orthography"]["arabic_yeh_kaf"]) for r in rows if r["lang"] == "fa"
        ),
        "fa_bad_pages": bad["fa"],
        "en_bad_pages": bad["en"],
        "fa_medium_median_cer": _median(medium["fa"]),
        "en_medium_median_cer": _median(medium["en"]),
        "fa_token_recall_mean_report_only": (
            statistics.fmean(
                float(r["token_recall"]) for r in rows if r["lang"] == "fa" and "token_recall" in r
            )
            if any("token_recall" in r for r in rows if r["lang"] == "fa")
            else None
        ),
    }
    complete = n["fa_pages_scored"] == n_pages and n["en_pages_scored"] == n_pages
    if not complete:
        return {"numbers": n, "clauses": {"complete": False}, "verdict": VERDICT_INCOMPLETE}
    n["fa_vs_en_cer_deficit"] = (n["fa_median_cer"] or 0.0) - (n["en_median_cer"] or 0.0)
    n["fa_vs_en_medium_deficit"] = (n["fa_medium_median_cer"] or 0.0) - (
        n["en_medium_median_cer"] or 0.0
    )
    control_ok = (n["en_median_cer"] or 0.0) <= OCR_EN_CONTROL_MAX_MEDIAN + 1e-12
    clauses = {
        "complete": True,
        "en_control_valid": control_ok,
        "fa_median_cer": (n["fa_median_cer"] or 0.0) <= OCR_MAX_MEDIAN_CER + 1e-12,
        "fa_vs_en_twins": n["fa_vs_en_cer_deficit"] <= OCR_MAX_CER_EN_DEFICIT + 1e-12,
        "fa_bad_pages": bad["fa"] <= OCR_MAX_BAD_PAGES
        and bad["fa"] <= bad["en"] + OCR_MAX_BAD_PAGES_OVER_EN,
        "fa_medium_vs_en": n["fa_vs_en_medium_deficit"] <= OCR_MAX_MEDIUM_DEFICIT + 1e-12,
        "fa_no_bad_finish": bad_finish_fa == 0,
    }
    if not control_ok:
        verdict = VERDICT_NO_CONTROL
    else:
        verdict = VERDICT_OK if all(clauses.values()) else VERDICT_NOT
    return {
        "numbers": n,
        "clauses": clauses,
        "clause_basis": {
            "en_control_valid": "control validity (review m2): the EN twin median at most the RU clean-set median 0.0173",
            "fa_median_cer": "historical bar (3 x the RU clean-set median 0.0173, the zh pack's), labelled historical",
            "fa_vs_en_twins": "derived (the zh band 0.0519 - 0.0173 as a deficit) against the same-day EN twins",
            "fa_bad_pages": "sanity clause, uncalibrated (Fable FULL review, D-164)",
            "fa_medium_vs_en": "sanity clause, uncalibrated (Fable FULL review, D-164)",
            "fa_no_bad_finish": "by construction (zero length / repetition stops, VI-7's question)",
        },
        "verdict": verdict,
    }


def figure_record(raw: str, figure: Mapping[str, Any], lang: str) -> dict[str, Any]:
    """The figure stage's own post-processing of one answer (normalize -> parse -> per-half typography + CR fold),
    then the probe's scores: parsed, transcription CER, the description-language clause."""
    from km.evalx.ocr_normalize import normalize_ocr_markdown
    from km.ingest.figure_stage import parse_figure_output, refusal_reason, safe_for_canon
    from km.ingest.pagetext import fold_cr
    from km.ingest.typography import normalize_typography

    normalized = normalize_ocr_markdown(raw or "")
    ft = parse_figure_output(normalized)
    description = fold_cr(normalize_typography(ft.description))
    transcription = fold_cr(normalize_typography(ft.transcription))
    ref = figure_reference(figure, lang)
    cer = text_cer(ref, transcription) if ft.parsed else 1.0
    if lang == "fa":
        lang_ok, lang_detail = fpp.fa_answer_language(description)
    else:
        lang_ok, lang_detail = True, {"note": "en control: report-only"}
    return {
        "parsed": bool(ft.parsed),
        "refusal": refusal_reason(normalized),
        "canon_refusal": (safe_for_canon(transcription) if ft.parsed else None),
        "transcription_cer": cer,
        "description_language_ok": bool(lang_ok),
        "description_language": lang_detail,
        "orthography": orthography_counts(transcription),
    }


def score_figure(rows: Sequence[Mapping[str, Any]], n_figures: int) -> dict[str, Any]:
    by = {lang: [r for r in rows if r["lang"] == lang] for lang in ("fa", "en")}
    n = {
        "n_figures_per_language": n_figures,
        "fa_recorded": len(by["fa"]),
        "en_recorded": len(by["en"]),
        "fa_parsed": sum(1 for r in by["fa"] if r["parsed"]),
        "en_parsed": sum(1 for r in by["en"] if r["parsed"]),
        "fa_median_cer": _median([float(r["transcription_cer"]) for r in by["fa"]]),
        "en_median_cer": _median([float(r["transcription_cer"]) for r in by["en"]]),
        "fa_description_language_ok": sum(1 for r in by["fa"] if r["description_language_ok"]),
        "fa_canon_refusals_report_only": sum(1 for r in by["fa"] if r.get("canon_refusal")),
    }
    complete = n["fa_recorded"] == n_figures and n["en_recorded"] == n_figures
    if not complete:
        return {"numbers": n, "clauses": {"complete": False}, "verdict": VERDICT_INCOMPLETE}
    n["fa_vs_en_cer_deficit"] = (n["fa_median_cer"] or 0.0) - (n["en_median_cer"] or 0.0)
    clauses = {
        "complete": True,
        "fa_parsed_floor": n["fa_parsed"] >= FIGURE_MIN_PARSED,
        "fa_parsed_parity": n["fa_parsed"] >= n["en_parsed"] - FIGURE_MAX_PARSED_EN_DEFICIT,
        "fa_cer_floor": (n["fa_median_cer"] or 0.0) <= FIGURE_MAX_MEDIAN_CER + 1e-12,
        "fa_cer_parity": n["fa_vs_en_cer_deficit"] <= FIGURE_MAX_CER_EN_DEFICIT + 1e-12,
        "fa_description_language": n["fa_description_language_ok"] >= FIGURE_MIN_DESC_LANGUAGE_OK,
    }
    return {
        "numbers": n,
        "clauses": clauses,
        "clause_basis": {
            "fa_parsed_floor": "sanity floor, uncalibrated",
            "fa_parsed_parity": "same-day in-pack control (EN twin figures)",
            "fa_cer_floor": "sanity floor, uncalibrated",
            "fa_cer_parity": "derived (the zh band 0.0519 - 0.0173 as a deficit) against the same-day EN twin figures",
            "fa_description_language": "sanity floor, uncalibrated (the v2 prompt names Persian)",
        },
        "verdict": VERDICT_OK if all(clauses.values()) else VERDICT_NOT,
    }


#: The zero-cost per-character-error simulation of the P-OCR-FA rule (Fable FULL review, D-164): each page's errors are
#: Binomial(page characters, per-character error rate x tier factor); a missed page reads CER 1.0 with its layout
#: unreadable; the whole verdict rule (score_ocr) is applied to every simulated run. Points are named before any number.
OCR_SIM_TIER_FACTOR = {"light": 1.0, "medium": 2.0}
OCR_SIM_POINTS: tuple[tuple[str, float, float, float, float], ...] = (
    # (name, fa per-char rate, en per-char rate, fa page-miss probability, fa medium-tier per-char rate override or 0)
    ("known_better", 0.005, 0.005, 0.0, 0.0),
    ("better_zh_level", 0.010, 0.005, 0.0, 0.0),
    ("edge_fa_0.02", 0.020, 0.005, 0.0, 0.0),
    ("edge_fa_0.03", 0.030, 0.005, 0.0, 0.0),
    ("known_worse_chars", 0.060, 0.005, 0.0, 0.0),
    ("known_worse_misses", 0.005, 0.005, 0.45, 0.0),
    ("worse_misses_0.30", 0.005, 0.005, 0.30, 0.0),
    ("worse_misses_0.15", 0.005, 0.005, 0.15, 0.0),
    ("known_worse_medium", 0.005, 0.005, 0.0, 0.30),
)


def ocr_rule_simulation(trials: int = 2000, seed: int = 20261117) -> dict[str, float]:
    """``{point: P(the verdict a known-better point should get)}``: P(SERVED-ADEQUATELY) for the better points,
    P(not SERVED-ADEQUATELY) for the ``known_worse*`` / ``worse*`` points. Deterministic (one seeded generator)."""
    import random

    pack = load_ing_pack()
    by_id = {p["passage_id"]: p for p in pack["passages"]}
    _seed, tiers = ocr_scan_seed()
    chars = {
        (pid, lang): len(fold_for_score(passage_reference(by_id[pid], lang)))
        for pid in OCR_PAGE_IDS
        for lang in ("fa", "en")
    }
    rng = random.Random(seed)
    out: dict[str, float] = {}
    for name, e_fa, e_en, q_fa, e_fa_medium in OCR_SIM_POINTS:
        good = 0
        for _t in range(trials):
            rows = []
            for i, pid in enumerate(OCR_PAGE_IDS):
                tier = tiers[f"fa_ing_p{i + 1:02d}"]
                for lang, e in (("fa", e_fa), ("en", e_en)):
                    medium_override = lang == "fa" and tier == "medium" and e_fa_medium > 0
                    rate = (
                        e_fa_medium if medium_override else min(1.0, e * OCR_SIM_TIER_FACTOR[tier])
                    )
                    missed = lang == "fa" and rng.random() < q_fa
                    n = chars[(pid, lang)]
                    cer = 1.0 if missed else rng.binomialvariate(n, rate) / n
                    rows.append(
                        {
                            "lang": lang,
                            "passage_id": pid,
                            "tier": tier,
                            "cer": cer,
                            "layout_ok": False if missed else None,
                            "finish_reason": "stop",
                            "stop_reason": None,
                            "orthography": {"arabic_yeh_kaf": 0},
                        }
                    )
            verdict = score_ocr(rows, len(OCR_PAGE_IDS))["verdict"]
            good += (
                int(verdict == VERDICT_OK)
                if not name.startswith(("known_worse", "worse"))
                else int(verdict != VERDICT_OK)
            )
        out[name] = round(good / trials, 3)
    return out


def twin_reading(verdict_a: str, verdict_b: str) -> str:
    """A is the reading of record; a disagreement, or any no-reading verdict on either run, is NO READING."""
    if (
        verdict_a in NO_READING_VERDICTS
        or verdict_b in NO_READING_VERDICTS
        or verdict_a != verdict_b
    ):
        return TWIN_NO_READING
    return verdict_a


# ------------------------------------------------------------------------------------- plane helpers


class CheckpointLog:
    """``<out>/local-only/raw.jsonl``, one flushed row per unit (bounded_run appends on the calling thread)."""

    def __init__(self, out: Path, *, resume: bool) -> None:
        self.path = out / "local-only" / "raw.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.rows: list[dict[str, Any]] = []
        if resume and self.path.exists():
            self.rows = _jsonl(self.path)
            self._fh = self.path.open("a", encoding="utf-8")
        else:
            self._fh = self.path.open("w", encoding="utf-8")
        self.resumed = len(self.done())

    def done(self) -> set[str]:
        return {str(r["unit_id"]) for r in self.rows if r.get("unit_id") and not r.get("error")}

    def append(self, row: dict[str, Any]) -> None:
        self.rows.append(row)
        self._fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        self._fh.flush()

    def ok(self) -> list[dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        for r in self.rows:
            if not r.get("error"):
                latest[str(r["unit_id"])] = r
        return list(latest.values())

    def close(self) -> None:
        self._fh.close()


class CallCeilingExceeded(RuntimeError):
    """A model call past the run's computed ceiling (review r1 m11): the unit becomes an error row, never a call."""


class CallBudget:
    """Counts the model calls of one run (client-method calls; an embed call counts its requests) and REFUSES the first
    one past the ceiling computed by :func:`leg_plan`. Thread-safe: units call it from bounded_run's workers."""

    def __init__(self, ceiling: int) -> None:
        import threading

        self.ceiling = int(ceiling)
        self.used = 0
        self.refused = 0
        self._lock = threading.Lock()

    def take(self, n: int = 1) -> None:
        with self._lock:
            if self.used + n > self.ceiling:
                self.refused += 1
                raise CallCeilingExceeded(
                    f"call ceiling {self.ceiling} reached ({self.used} used, {n} more asked)"
                )
            self.used += n

    def record(self) -> dict[str, int]:
        return {"ceiling": self.ceiling, "used": self.used, "refused": self.refused}


def budget_for(kind: str, alias: str) -> CallBudget:
    from km.common.config import load_config

    return CallBudget(run_ceiling(load_config().toml, kind, alias))


def require_live(args: argparse.Namespace) -> None:
    if getattr(args, "adapter", None) != "live":
        raise SystemExit("REFUSE: a live leg needs --adapter live (EVAL.25)")
    if not os.environ.get("KM_DISPATCH_URL"):
        raise SystemExit(
            "REFUSE: KM_DISPATCH_URL is not set — every request self-admits at km-dispatch (PLANE.06); "
            "load the deployment environment first"
        )


def fanout(aliases: Sequence[str], limit: int) -> tuple[int, dict[str, int], str]:
    from km.common.config import load_config
    from km.evalx.adapters_live_retrieval import resolve_fanout_width

    k, caps, mode = resolve_fanout_width(list(aliases), load_config().toml, None)
    return (min(k, limit) if limit else k), caps, mode


def extract_fanout(limit: int) -> tuple[int, dict[str, int], str]:
    """The extract width: the SUM of the dispatcher's caps over ``[extraction].endpoints`` (review r1 n1), by the
    per-pass recall instrument's own resolver; ``--limit`` may only lower it."""
    from passrecall.drive import resolve_extract_width

    from km.common.config import load_config

    plan = resolve_extract_width(load_config().toml, None)
    return (min(plan.k, limit) if limit else plan.k), dict(plan.caps), plan.mode


def start(
    args: argparse.Namespace,
    probe: str,
    aliases: Sequence[str],
    width: Callable[[int], tuple[int, dict[str, int], str]] | None = None,
) -> tuple[Path, Any, dict[str, Any], int, CheckpointLog]:
    """The shared live preamble: refusals, identities at the start, fan-out width, client, header, log."""
    from km.common.gateway_ledger import PURPOSE_EVAL
    from km.common.llm import LLMClient

    require_live(args)
    out = Path(args.out).resolve()
    if (out / "local-only" / "raw.jsonl").exists() and not args.resume:
        raise SystemExit(
            f"REFUSE: {out / 'local-only' / 'raw.jsonl'} exists — pass --resume to continue it, or use a fresh --out"
        )
    out.mkdir(parents=True, exist_ok=True)
    idents = {a: fpp.identity_or_stop(a) for a in aliases}
    k, caps, mode = width(args.limit) if width else fanout(aliases, args.limit)
    client = LLMClient(purpose=PURPOSE_EVAL)
    client.require_ready()
    head = {
        "probe": probe,
        "aliases": list(aliases),
        "adapter": "live",
        "run": args.run,
        "rehearsal_limit": args.limit or None,
        "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "cache": "busted on every call (cache.no-cache)",
        "fanout": {"k": k, "caps": caps, "dispatcher_mode": mode},
        "dispatch_url_set": True,
        "identity_start": idents,
        "trust_label": TRUST_LABEL,
        "pack_sha256": pack_sha256(),
    }
    print(f"{probe} run {args.run}: adapter=live fan-out k={k} caps={caps} mode={mode}", flush=True)
    for a, ident in idents.items():
        print(
            f"{probe} identity start {a}: {json.dumps(ident, sort_keys=True, default=str)}",
            flush=True,
        )
    return out, client, head, k, CheckpointLog(out, resume=args.resume)


def checkable_answer(kind: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Review m3 (PLANE.15): a rehearsal's units carry a checkable answer; ``ok`` only when every recorded unit holds."""

    def unit_ok(r: Mapping[str, Any]) -> bool:
        if r.get("think_block"):
            return False
        if kind in ("embed", "visual"):
            return bool(r.get("vectors")) and all(any(x != 0 for x in v) for v in r["vectors"])
        if kind == "extract":
            pp = r.get("passages") or []
            claims = sum(int(p["n_claims"]) for p in pp)
            return (
                bool(r.get("schema_valid"))
                and claims > 0
                and sum(int(p["grounded"]) for p in pp) == claims
            )
        if kind == "ocr":
            return float(r["cer"]) <= CHECKABLE_MAX_CER
        if kind == "figure":
            return bool(r.get("parsed")) and float(r["transcription_cer"]) <= CHECKABLE_MAX_CER
        return False

    checked = {str(r["unit_id"]): unit_ok(r) for r in rows}
    return {"kind": kind, "units": checked, "ok": bool(checked) and all(checked.values())}


def finish(
    out: Path,
    head: dict[str, Any],
    scored: dict[str, Any],
    log: CheckpointLog,
    stats: dict[str, Any],
) -> int:
    from km.common.serving import compare_serve_identity

    head["identity_end"] = {}
    head["identity_changed"] = {}
    for a, ident in head["identity_start"].items():
        end = fpp.identity_or_stop(a)
        changed, unread = compare_serve_identity(ident, end)
        head["identity_end"][a] = end
        head["identity_changed"][a] = {"changed": changed, "unread": unread}
        print(
            f"{head['probe']} identity end {a}: {json.dumps(end, sort_keys=True, default=str)}",
            flush=True,
        )
        if changed:
            scored["verdict"] = VERDICT_VOID
    rows = log.ok()
    thinking = sorted(str(r["unit_id"]) for r in rows if r.get("think_block"))
    if thinking:
        scored["verdict"] = VERDICT_VOID
        scored["void_reason"] = (
            f"think block in {len(thinking)} answer(s): {thinking[:5]} (D7, D-164)"
        )
    if head.get("rehearsal_limit"):
        scored["verdict"] = VERDICT_INCOMPLETE
        scored["rehearsal"] = "a --limit run is never a reading"
        scored["checkable_answer"] = checkable_answer(str(head.get("leg")), rows)
    if "per_alias" in scored:
        # an alias that served a unit carries the FINAL verdict (VOID / rehearsal included), never a stale one
        scored["per_alias"] = {
            a: (v if str(v).endswith(NOT_EXERCISED) else scored["verdict"])
            for a, v in scored["per_alias"].items()
        }
    scored["run_stats"] = stats
    scored["units_recorded"] = len(log.rows)
    scored["units_resumed"] = log.resumed
    log.close()
    (out / "scored.json").write_text(
        json.dumps({**head, **scored}, indent=1, sort_keys=True, default=str, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    return 0 if scored["verdict"] == VERDICT_OK else 1


def run(
    units: Sequence[dict[str, Any]],
    fn: Callable[[dict[str, Any]], dict[str, Any]],
    k: int,
    log: CheckpointLog,
) -> dict[str, Any]:
    from km.common.bounded_run import bounded_run

    stats = bounded_run(
        units,
        fn,
        k=k,
        log_append=log.append,
        decided_ids=log.done,
        unit_id=lambda u: str(u["unit_id"]),
    )
    return {**stats.as_dict(), "error_rows": sum(1 for r in log.rows if r.get("error"))}


def pack_sha256() -> dict[str, str]:
    paths = [
        ING_PACK / "passages.jsonl",
        ING_PACK / "figures.jsonl",
        REPO_ROOT / "eval/packs/model-validator/fa-scope/fa_text.json",
    ]
    return {
        str(p.relative_to(REPO_ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths
    }


def _limit(units: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    return units[:limit] if limit else units


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ----------------------------------------------------------------------------------------- live legs


def cmd_embed(args: argparse.Namespace) -> int:
    pack = load_ing_pack()
    from km.common.config import load_config

    budget = budget_for("embed", EMBED_ALIAS)
    per_request = embed_texts_per_request(load_config().toml)
    out, client, head, k, log = start(args, "P-EMBED-FA (OI-868)", [EMBED_ALIAS])
    head["leg"] = "embed"
    budget.take(1)
    dim = zpp.probe_embed_family(client, EMBED_ALIAS)
    pairs, fa_ids = pack["pairs"], pack["fa_ids"]
    texts = {
        "fa": [pairs[p]["fa"] for p in fa_ids],
        "en": [pairs[p]["en"] for p in fa_ids],
        "ru": [pairs[p]["ru"] for p in fa_ids if "ru" in pairs[p]],
        "q_fa": [q["query_fa"] for q in pack["queries"]],
        "q_en": [q["query_en"] for q in pack["queries"]],
    }
    units = _limit([{"unit_id": f"vectors:{name}", "name": name} for name in texts], args.limit)

    def one(u: dict[str, Any]) -> dict[str, Any]:
        budget.take(math.ceil(len(texts[u["name"]]) / per_request))
        vecs = client.embed_texts(texts[u["name"]], model=EMBED_ALIAS, extra_body=dict(NO_CACHE))
        return {"kind": "vectors", "name": u["name"], "vectors": vecs}

    t0 = time.monotonic()
    stats = run(units, one, k, log)
    got = {r["name"]: r["vectors"] for r in log.ok()}
    if set(got) != set(texts):
        scored: dict[str, Any] = {
            "verdict": VERDICT_INCOMPLETE,
            "missing": sorted(set(texts) - set(got)),
        }
    else:
        scored = score_embed(got, pack)
        scored.pop("ranks")
    scored.update(elapsed_s=round(time.monotonic() - t0, 2), response_dim=dim)
    scored["call_budget"] = budget.record()
    rc = finish(out, head, scored, log, stats)
    print(
        f"VERDICT P-EMBED-FA {scored['verdict']}: {json.dumps(scored.get('numbers', {}), sort_keys=True)} [{EMBED_ALIAS}]"
    )
    return rc


def cmd_visual(args: argparse.Namespace) -> int:
    from km.common.config import embed_visual_model, load_config

    resolved = embed_visual_model(load_config())
    if resolved != VISUAL_ALIAS:
        raise SystemExit(
            f"REFUSE: embed_visual_images would call {resolved!r}, not {VISUAL_ALIAS!r} ([system].phase)"
        )
    pack = load_ing_pack()
    images = Path(args.images).resolve()
    page_ids = [p["page_id"] for p in pack["visual_pages"]]
    paths = [(p, lang, images / f"{p}-{lang}.png") for p in page_ids for lang in ("fa", "en", "ru")]
    for _p, _l, path in paths:
        if not path.exists():
            raise SystemExit(f"missing render: {path} (RENDER.md)")
    budget = budget_for("visual", VISUAL_ALIAS)
    out, client, head, k, log = start(args, "P-VISUAL-FA (OI-868)", [VISUAL_ALIAS])
    head["leg"] = "visual"
    budget.take(1)
    dim = zpp.probe_embed_family(client, VISUAL_ALIAS, dimensions=VISUAL_DIM)
    if dim != VISUAL_DIM:
        raise SystemExit(f"{VISUAL_ALIAS}: /embeddings dim {dim}, expected the pinned {VISUAL_DIM}")
    head["image_sha256"] = {f"{p}-{lang}": _sha(path) for p, lang, path in paths}
    groups = [paths[i : i + 8] for i in range(0, len(paths), 8)]
    units = _limit(
        [{"unit_id": f"images:{gi}", "group": gi} for gi in range(len(groups))], args.limit
    )

    def one(u: dict[str, Any]) -> dict[str, Any]:
        grp = groups[u["group"]]
        budget.take(1)
        vecs = client.embed_visual_images([path for _p, _l, path in grp], dimensions=VISUAL_DIM)
        if any(len(v) != VISUAL_DIM for v in vecs):
            raise RuntimeError("image embed returned a non-pinned dimension")
        return {"kind": "images", "keys": [f"{p}:{lang}" for p, lang, _ in grp], "vectors": vecs}

    t0 = time.monotonic()
    stats = run(units, one, k, log)
    vecs: dict[str, dict[str, list[float]]] = {}
    for r in log.ok():
        for key, v in zip(r["keys"], r["vectors"], strict=True):
            p, lang = key.split(":")
            vecs.setdefault(p, {})[lang] = v
    scored = score_visual(vecs, page_ids, persian_reading_pages(pack))
    if not args.limit:
        budget.take(2)
        scored["cache_check"] = zpp._visual_cache_check(client, paths[0][2], page_ids[0])
    scored.update(elapsed_s=round(time.monotonic() - t0, 2))
    scored["call_budget"] = budget.record()
    rc = finish(out, head, scored, log, stats)
    print(
        f"VERDICT P-VISUAL-FA {scored['verdict']}: {json.dumps(scored.get('numbers', {}), sort_keys=True)} [{VISUAL_ALIAS}]"
    )
    return rc


def extract_body(ext: Mapping[str, Any]) -> dict[str, Any]:
    """Production's request body (``_extract_extra_body``) plus ``enable_thinking`` False. A body that already states
    the flag (the candidate's H-VERSION change, D-83) must state False; anything else REFUSES."""
    from km.claims.extract import _extract_extra_body
    from km.common.llm import thinking_kwargs

    body = _extract_extra_body(dict(ext))
    if "response_format" not in body:
        raise SystemExit(
            "REFUSE: [extraction].guided_json_enabled is false — a different question (PREREG section 3)"
        )
    stated = (body.get("chat_template_kwargs") or {}).get("enable_thinking")
    if stated is not None and stated is not False:
        raise SystemExit(f"REFUSE: the production extract body states enable_thinking={stated!r}")
    return {**body, **thinking_kwargs(False)}


def cmd_extract(args: argparse.Namespace) -> int:
    from km.claims.extract import _ext_cfg, _extract_extra_body
    from km.claims.output_budget import (
        output_ceiling,
        passages_prompt_estimate,
        window_output_budget,
    )
    from km.claims.prompt import (
        prompt_version_lockstep,
        render_extractor_call,
        rendered_prompt_sha256,
    )
    from km.common.config import load_config
    from km.common.llm import thinking_kwargs

    cfg = load_config()
    ext = _ext_cfg(cfg.toml)
    rendered = rendered_prompt_sha256(cfg.toml)
    if args.run in ("A", "B") and rendered not in READING_TREE_PROMPT_SHAS:
        raise SystemExit(
            f"REFUSE: the reading of record runs on the ING-2 candidate tree (rendered extractor prompt "
            f"{' or '.join(READING_TREE_PROMPT_SHAS)}); this tree renders {rendered} (D3, D-164/D-187). "
            "A rehearsal may run here."
        )
    reading_tree_variant = READING_TREE_PROMPT_SHAS.get(rendered, "rehearsal tree")
    production_states_thinking = "chat_template_kwargs" in _extract_extra_body(dict(ext))
    body = extract_body(ext)
    pack = load_ing_pack()
    budget = budget_for("extract", "km-extract-1+km-extract-2")
    out, client, head, k, log = start(
        args, "P-EXTRACT-FA (OI-868)", list(EXTRACT_ALIASES), width=extract_fanout
    )
    head["leg"] = "extract"
    head["placement"] = (
        "a bare client's extract waiter takes the whole extract capability (lane bench, empty engine set) and the "
        "dispatcher places least-loaded first; each row records the granted engine (x-km-endpoint)"
    )
    head["request_shape"] = {
        "batch": EXTRACT_BATCH,
        "model_sent": ext["endpoint"],
        # R-144-15: no fixed output cap — each call sends window - margin - its prompt estimate
        "output_budget": "window - margin - prompt (R-144-15)",
        "output_ceiling": output_ceiling(ext),
        "temperature": float(ext["temperature"]),
        "read_timeout_s": float(ext["llm_read_timeout_s"]),
        "enable_thinking": thinking_kwargs(False),
        "production_body_states_thinking": production_states_thinking,
        "prompt": prompt_version_lockstep(cfg.toml),
        "reading_tree_prompt": {"rendered_sha256": rendered, "variant": reading_tree_variant},
        "reading_tree_prompt_accepted": sorted(READING_TREE_PROMPT_SHAS),
        "reference_plane": False,
        "known_attributes": "none (cold registry)",
        "deviation": "off-plane, cold-registry call (zh m-5); thinking stated False by the probe (OI-798, D-83)",
    }
    passages = pack["passages"]
    units = []
    for lang in ("fa", "en"):
        for bi in range(0, len(passages), EXTRACT_BATCH):
            units.append(
                {
                    "unit_id": f"extract:{lang}:{bi // EXTRACT_BATCH}",
                    "lang": lang,
                    "batch": passages[bi : bi + EXTRACT_BATCH],
                }
            )
    n_batches = {lang: sum(1 for u in units if u["lang"] == lang) for lang in ("fa", "en")}
    units = _limit(units, args.limit)

    def extract_unit(u: dict[str, Any]) -> dict[str, Any]:
        lang = u["lang"]
        chunks = [
            {
                "id": str(j),
                "language": lang,
                "section": p[f"section_{lang}"],
                "text": p[f"text_{lang}"],
            }
            for j, p in enumerate(u["batch"])
        ]
        messages = render_extractor_call(
            chunks, known_attributes=[], known_concepts=None, reference_plane=False
        )
        budget.take(1)
        # review m3: a pack token count where present, else len // 2 for the fa passages
        out_budget = window_output_budget(
            ext,
            passages_prompt_estimate(
                messages, [(p[f"text_{lang}"], p.get(f"token_count_{lang}")) for p in u["batch"]]
            ),
        )
        text, finish_reason, stop_reason = client.generate_verbose(
            messages,
            model=ext["endpoint"],
            max_tokens=out_budget,
            temperature=float(ext["temperature"]),
            extra_body={**body, **thinking_kwargs(False)},
            read_timeout_s=float(ext["llm_read_timeout_s"]),
            max_retry_tokens=out_budget,
        )
        tokens, source = zpp.completion_tokens(client, text)
        return {
            **extract_batch_record(u["batch"], lang, text),
            "endpoint_attributed": client.last_endpoint,
            "finish_reason": finish_reason,
            "stop_reason": stop_reason,
            "completion_tokens": tokens,
            "completion_tokens_source": source,
            "raw": text,
        }

    t0 = time.monotonic()
    stats = run(units, extract_unit, k, log)
    rows = log.ok()
    scored = score_extract(rows, n_batches)
    served = sorted({str(r.get("endpoint_attributed")) for r in rows})
    roots = {a: (head["identity_start"][a] or {}).get("root") for a in EXTRACT_ALIASES}
    scored["per_alias"] = {
        a: (
            scored["verdict"]
            if a in served and len(set(roots.values())) == 1
            else f"{VERDICT_INCOMPLETE} {NOT_EXERCISED}"
        )
        for a in EXTRACT_ALIASES
    }
    scored["per_engine_report_only"] = {
        e: score_extract([r for r in rows if str(r.get("endpoint_attributed")) == e], n_batches)[
            "numbers"
        ]
        for e in served
    }
    scored.update(elapsed_s=round(time.monotonic() - t0, 2))
    scored["call_budget"] = budget.record()
    rc = finish(out, head, scored, log, stats)
    n = scored["numbers"]
    print(
        f"VERDICT P-EXTRACT-FA {scored['verdict']}: fa_grounded={n['fa_grounded']}/{n['fa_claims']} "
        f"en_grounded={n['en_grounded']}/{n['en_claims']} fa_schema={n['fa_schema_valid_batches']} "
        f"per_alias={scored['per_alias']} max_in_flight={stats.get('max_in_flight_at_submit')}"
    )
    return rc


def ocr_text_dots(markdown: str) -> tuple[str, bool, bool]:
    """Production's dots leg after the call: fence strip, ``json.loads(strict=False)``, ``dots_json_to_markdown``.
    ``(text, layout_ok, picture_flag)``; an unreadable layout is ``("", False, False)`` (production would fall back
    to km-ocr; this sub-leg scores the dots alias alone and counts the page as fully missed)."""
    from km.evalx.ocr_normalize import dots_json_to_markdown
    from km.ingest.ocr import _strip_json_fence

    try:
        elements = json.loads(_strip_json_fence(markdown), strict=False)
        if not isinstance(elements, list) or not all(isinstance(e, dict) for e in elements):
            return "", False, False
        picture = any(e.get("category") == "Picture" for e in elements)
        return dots_json_to_markdown(elements), True, picture
    except (ValueError, TypeError, AttributeError, KeyError, IndexError):
        return "", False, False


def cmd_ocr(args: argparse.Namespace) -> int:
    from km.common.config import load_config
    from km.evalx.ocr_normalize import normalize_ocr_markdown
    from km.ingest.ocr import DOTS_LAYOUT_PROMPT, load_ocr_prompt

    alias = args.alias
    if alias not in OCR_ALIASES:
        raise SystemExit(f"--alias must be one of {OCR_ALIASES}")
    cfg = load_config()
    ocr_cfg = dict(cfg.toml.get("ocr") or {})
    if ocr_cfg.get("capture_cut_bodies_dir"):
        raise SystemExit(
            "REFUSE: [ocr].capture_cut_bodies_dir is set; this probe writes nothing outside --out"
        )
    if alias == "km-ocr-dots" and str(ocr_cfg.get("hybrid_dots_model", "km-ocr-dots")) != alias:
        raise SystemExit("REFUSE: [ocr].hybrid_dots_model does not name km-ocr-dots")
    prompt = DOTS_LAYOUT_PROMPT if alias == "km-ocr-dots" else load_ocr_prompt(ocr_cfg)
    max_tokens = int(ocr_cfg.get("max_tokens", 4096))
    temperature = float(ocr_cfg.get("temperature", 0.1))
    repetition = ocr_cfg.get("repetition_detection") or None
    rt = ocr_cfg.get("llm_read_timeout_s")
    pack = load_ing_pack()
    by_id = {p["passage_id"]: p for p in pack["passages"]}
    pages = Path(args.pages).resolve()
    items = [
        (pid, n, lang, pages / f"ocr-{lang}" / f"fa_ing_p{n:02d}.png")
        for n, pid in enumerate(OCR_PAGE_IDS, 1)
        for lang in ("fa", "en")
    ]
    for *_x, path in items:
        if not path.exists():
            raise SystemExit(f"missing OCR page: {path} (RENDER.md)")
    budget = budget_for("ocr", alias)
    out, client, head, k, log = start(args, f"P-OCR-FA (OI-868) [{alias}]", [alias])
    head["leg"] = "ocr"
    seed, tiers = ocr_scan_seed()
    head["scan"] = {
        "seed": seed,
        "tiers": tiers,
        "image_sha256": {f"{lang}/{n:02d}": _sha(p) for _i, n, lang, p in items},
    }
    head["request_shape"] = {
        "prompt": "DOTS_LAYOUT_PROMPT"
        if alias == "km-ocr-dots"
        else str(ocr_cfg.get("prompt_path")),
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "max_tokens": max_tokens,
        "max_tokens_escalate_not_used": int(ocr_cfg.get("max_tokens_escalate", 8192)),
        "temperature": temperature,
        "repetition_detection": repetition,
        "enable_thinking": "not stated: LLMClient.ocr_page takes no extra body (PREREG section 0)",
    }
    units = _limit(
        [
            {
                "unit_id": f"ocr:{lang}:{n:02d}",
                "pid": pid,
                "lang": lang,
                "path": str(path),
                "tier": tiers[f"fa_ing_p{n:02d}"],
            }
            for pid, n, lang, path in items
        ],
        args.limit,
    )

    def one(u: dict[str, Any]) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"max_tokens": max_tokens, "temperature": temperature}
        if repetition:
            kwargs["repetition_detection"] = repetition
        if rt is not None:
            kwargs["read_timeout_s"] = float(rt)
        budget.take(1)
        result = client.ocr_page(Path(u["path"]), prompt=prompt, model=alias, **kwargs)
        raw = result.markdown or ""
        layout_ok, picture = None, None
        text = raw
        if alias == "km-ocr-dots":
            text, layout_ok, picture = ocr_text_dots(raw)
        text = normalize_ocr_markdown(text)
        tokens, source = zpp.completion_tokens(client, raw)
        return {
            "lang": u["lang"],
            "passage_id": u["pid"],
            "tier": u["tier"],
            "cer": text_cer(passage_reference(by_id[u["pid"]], u["lang"]), text),
            "token_recall": token_recall(passage_reference(by_id[u["pid"]], u["lang"]), text),
            "think_block": has_think_block(raw),
            "layout_ok": layout_ok,
            "picture_flag": picture,
            "finish_reason": result.finish_reason,
            "stop_reason": result.stop_reason,
            "ocr_conf": result.conf,
            "orthography": orthography_counts(raw),
            "completion_tokens": tokens,
            "completion_tokens_source": source,
            "markdown": raw,
        }

    t0 = time.monotonic()
    stats = run(units, one, k, log)
    scored = score_ocr(log.ok(), len(OCR_PAGE_IDS))
    scored.update(elapsed_s=round(time.monotonic() - t0, 2))
    scored["call_budget"] = budget.record()
    rc = finish(out, head, scored, log, stats)
    print(
        f"VERDICT P-OCR-FA {scored['verdict']}: {json.dumps(scored['numbers'], sort_keys=True)} [{alias}]"
    )
    return rc


def cmd_figure(args: argparse.Namespace) -> int:
    from km.common.config import load_config
    from km.ingest.figure_stage import _figure_max_tokens, load_figure_prompt, render_figure_prompt

    cfg = load_config()
    template = load_figure_prompt(cfg.toml)
    prompts = {lang: render_figure_prompt(template, lang) for lang in ("fa", "en")}
    max_tokens = _figure_max_tokens(dict(cfg.toml))
    rt = (cfg.toml.get("ocr") or {}).get("llm_read_timeout_s")
    pack = load_ing_pack()
    figs = {f["figure_id"]: f for f in pack["figures"]}
    images = Path(args.images).resolve()
    items = [
        (fid, lang, images / f"fig-{lang}" / f"{fid}.png") for fid in figs for lang in ("fa", "en")
    ]
    for *_x, path in items:
        if not path.exists():
            raise SystemExit(f"missing figure render: {path} (RENDER.md)")
    budget = budget_for("figure", FIGURE_ALIAS)
    out, client, head, k, log = start(args, "P-FIGURE-FA (OI-868)", [FIGURE_ALIAS])
    head["leg"] = "figure"
    head["image_sha256"] = {f"{lang}/{fid}": _sha(p) for fid, lang, p in items}
    head["request_shape"] = {
        "prompt_path": str((cfg.toml.get("ocr") or {}).get("figure_prompt_path")),
        "prompt_sha256": {
            lang: hashlib.sha256(p.encode()).hexdigest() for lang, p in prompts.items()
        },
        "max_tokens": max_tokens,
        "retry": "not used (the cut-retry lever re-asks only a cut answer; a cut is recorded as finish_reason)",
        "enable_thinking": "not stated: LLMClient.ocr_page takes no extra body (PREREG section 0)",
    }
    units = _limit(
        [
            {"unit_id": f"figure:{lang}:{fid}", "fid": fid, "lang": lang, "path": str(p)}
            for fid, lang, p in items
        ],
        args.limit,
    )

    def one(u: dict[str, Any]) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"max_tokens": max_tokens}
        if rt is not None:
            kwargs["read_timeout_s"] = float(rt)
        budget.take(1)
        result = client.ocr_page(Path(u["path"]), prompt=prompts[u["lang"]], **kwargs)
        raw = result.markdown or ""
        return {
            "lang": u["lang"],
            "figure_id": u["fid"],
            **figure_record(raw, figs[u["fid"]], u["lang"]),
            "think_block": has_think_block(raw),
            "finish_reason": result.finish_reason,
            "stop_reason": result.stop_reason,
            "raw": raw,
        }

    t0 = time.monotonic()
    stats = run(units, one, k, log)
    scored = score_figure(log.ok(), len(figs))
    scored.update(elapsed_s=round(time.monotonic() - t0, 2))
    scored["call_budget"] = budget.record()
    rc = finish(out, head, scored, log, stats)
    print(
        f"VERDICT P-FIGURE-FA {scored['verdict']}: {json.dumps(scored['numbers'], sort_keys=True)} [{FIGURE_ALIAS}]"
    )
    return rc


#: What must be equal across A and B for the pair to be a twin at all (PREREG section 6): the probe, the pack inputs,
#: the images read (renders are made once) and the request shape; and A must be run A, B run B.
TWIN_SAME_FIELDS = ("probe", "pack_sha256", "image_sha256", "scan", "request_shape")


def twin_record_reading(a: Mapping[str, Any], b: Mapping[str, Any]) -> tuple[str, list[str]]:
    """``(reading, reasons)`` for two ``scored.json`` records: a differing input field, or runs not A then B, is
    NO READING with the reason named; otherwise :func:`twin_reading` of the two verdicts."""
    reasons = [f for f in TWIN_SAME_FIELDS if a.get(f) != b.get(f)]
    if (a.get("run"), b.get("run")) != ("A", "B"):
        reasons.append("run labels are not A then B")
    if reasons:
        return TWIN_NO_READING, reasons
    return twin_reading(str(a["verdict"]), str(b["verdict"])), []


def cmd_twin(args: argparse.Namespace) -> int:
    a = json.loads((Path(args.a) / "scored.json").read_text(encoding="utf-8"))
    b = json.loads((Path(args.b) / "scored.json").read_text(encoding="utf-8"))
    reading, reasons = twin_record_reading(a, b)
    why = f" (inputs differ: {reasons})" if reasons else ""
    print(
        f"TWIN {a.get('probe')}: A={a.get('verdict')} B={b.get('verdict')} -> READING {reading}{why}"
    )
    return 0 if reading == VERDICT_OK else 1


def cmd_write_sources(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    for rel, text in build_sources(load_ing_pack()).items():
        path = out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    seed, tiers = ocr_scan_seed()
    print(
        f"wrote {len(build_sources(load_ing_pack()))} sources under {out}; scan seed {seed} tiers {tiers}"
    )
    return 0


# ------------------------------------------------------------------------------------------- cost


#: Per-unit planning times from the zh sitting 1 (session 65, serial, eval/reports/session-65/e9-b2/*/scored.json
#: elapsed_s / units): HISTORICAL, an estimate for sizing, never a bar.
PLANNING_S_PER_UNIT = {
    "embed": 3.63 / 4,
    "visual": 10.26 / 31,
    "extract": 189.57 / 5,
    "ocr": 37.12 / 10,
    "figure": 37.12 / 10,
}


def leg_plan(toml: Mapping[str, Any]) -> tuple[list[tuple[Any, ...]], dict[str, int], int]:
    """``(legs, caps, embed texts per request)``: one row per leg ``(probe, alias, calls, ceiling, units, cap, kind,
    output cap)`` — the ONE computation behind both the cost probe and each live leg's call ceiling (review r1 m11)."""
    pack = load_ing_pack()
    engines = ((toml.get("dispatch") or {}).get("engines")) or {}
    caps = {
        a: int((engines.get(a) or {}).get("cap", 1))
        for a in (EMBED_ALIAS, VISUAL_ALIAS, *EXTRACT_ALIASES, *OCR_ALIASES)
    }
    from km.claims.output_budget import output_ceiling
    from km.common.llm import embed_request_payload

    sentinels = 2 if (toml.get("embeddings") or {}).get("integrity_sentinels") else 0
    emb_batch = embed_request_payload(
        int((toml.get("extraction") or {}).get("embed_batch", 64)), sentinels
    )
    ext = toml.get("extraction") or {}
    ocr = toml.get("ocr") or {}
    n_fa = len(pack["fa_ids"])
    n_ru = sum(1 for p in pack["fa_ids"] if "ru" in pack["pairs"][p])
    n_q = len(pack["queries"])
    embed_calls = (
        1
        + 2 * math.ceil(n_fa / emb_batch)
        + math.ceil(n_ru / emb_batch)
        + 2 * math.ceil(n_q / emb_batch)
    )
    visual_calls = 1 + math.ceil(3 * len(pack["visual_pages"]) / 8) + 2
    n_batches = 2 * math.ceil(len(pack["passages"]) / EXTRACT_BATCH)
    ocr_pages = 2 * len(OCR_PAGE_IDS)
    figs = 2 * len(pack["figures"])
    # R-144-15: the window-alone ceiling (no fixed cap); over the merged section, so a toml without the window keys
    # reads the code defaults instead of a KeyError (review m3)
    from km.claims.extract import _ext_cfg

    ext_cap = output_ceiling(_ext_cfg({"extraction": ext}))
    ocr_cap = int(ocr.get("max_tokens", 4096))
    fig_cap = int(ocr.get("figure_max_tokens", 2048))
    legs = [
        ("P-EMBED-FA", EMBED_ALIAS, embed_calls, embed_calls, 5, caps[EMBED_ALIAS], "embed", 0),
        (
            "P-VISUAL-FA",
            VISUAL_ALIAS,
            visual_calls,
            visual_calls,
            math.ceil(3 * len(pack["visual_pages"]) / 8),
            caps[VISUAL_ALIAS],
            "visual",
            0,
        ),
        (
            "P-EXTRACT-FA",
            "km-extract-1+km-extract-2",
            n_batches,
            2 * n_batches,
            n_batches,
            caps["km-extract-1"] + caps["km-extract-2"],
            "extract",
            ext_cap,
        ),
        ("P-OCR-FA", "km-ocr", ocr_pages, ocr_pages, ocr_pages, caps["km-ocr"], "ocr", ocr_cap),
        (
            "P-OCR-FA",
            "km-ocr-dots",
            ocr_pages,
            ocr_pages,
            ocr_pages,
            caps["km-ocr-dots"],
            "ocr",
            ocr_cap,
        ),
        ("P-FIGURE-FA", "km-ocr", figs, figs, figs, caps["km-ocr"], "figure", fig_cap),
    ]
    return legs, caps, emb_batch


def embed_texts_per_request(toml: Mapping[str, Any]) -> int:
    return leg_plan(toml)[2]


def run_ceiling(toml: Mapping[str, Any], kind: str, alias: str) -> int:
    """The computed per-run call ceiling of one leg (cost.out's ``calls_ceiling_per_run``)."""
    for _probe, a, _calls, ceiling, _units, _cap, k, _out in leg_plan(toml)[0]:
        if k == kind and a == alias:
            return int(ceiling)
    raise KeyError(f"no leg {kind}/{alias}")


def cost_lines(toml: Mapping[str, Any]) -> list[str]:
    """The sitting's calls per alias per run, x2 runs, with output-token ceilings and a wall estimate at the cap."""
    legs, caps, emb_batch = leg_plan(toml)
    lines = [
        "FA-ING COST caps source: km.toml [dispatch.engines] FALLBACK; the owner's stated serve governs at the sitting (R-142-98)",
        f"FA-ING COST caps: {json.dumps(caps, sort_keys=True)} embed_texts_per_request={emb_batch}",
    ]
    total_calls = total_ceiling = 0
    total_wall = 0.0
    for probe, alias, calls, ceiling, units, cap, kind, out_cap in legs:
        k = max(1, min(cap, units))
        wall = math.ceil(units / k) * PLANNING_S_PER_UNIT[kind]
        tok = f" output_tokens_ceiling_per_run={calls * out_cap}" if out_cap else ""
        lines.append(
            f"FA-ING COST {probe} [{alias}]: calls_per_run={calls} calls_ceiling_per_run={ceiling} runs=2 "
            f"calls_total={2 * calls} ceiling_total={2 * ceiling} units={units} k={k}{tok} wall_estimate_s_per_run={wall:.0f}"
        )
        total_calls += 2 * calls
        total_ceiling += 2 * ceiling
        total_wall += 2 * wall
    per_alias: dict[str, int] = {}
    for _probe, alias, calls, *_rest in legs:
        per_alias[alias] = per_alias.get(alias, 0) + 2 * calls
    lines.append(f"FA-ING COST calls per alias, both runs: {json.dumps(per_alias, sort_keys=True)}")
    lines.append(
        f"FA-ING COST TOTAL: calls={total_calls} ceiling={total_ceiling} identity_reads={2 * 2 * 7} "
        f"wall_estimate_s={total_wall:.0f} (historical serial per-unit times, scaled by ceil(units/k); an estimate, not a bar)"
    )
    return lines


def cmd_ocr_rule_sim(args: argparse.Namespace) -> int:
    """Zero cost: the per-character-error simulation of the P-OCR-FA rule (Fable FULL review, D-164) to a probe file."""
    trials = 2000
    res = ocr_rule_simulation(trials)
    lines = [
        f"FA-ING OCR-RULE-SIM trials={trials} per point, seed 20261117; page errors Binomial(page characters, rate x tier"
        f" factor {json.dumps(OCR_SIM_TIER_FACTOR, sort_keys=True)}); a missed fa page = CER 1.0 + layout unreadable;"
        " the whole score_ocr rule per run"
    ]
    for name, e_fa, e_en, q_fa, e_med in OCR_SIM_POINTS:
        want = (
            "P(not SERVED-ADEQUATELY)"
            if name.startswith(("known_worse", "worse"))
            else "P(SERVED-ADEQUATELY)"
        )
        lines.append(
            f"FA-ING OCR-RULE-SIM {name}: fa_rate={e_fa} en_rate={e_en} fa_page_miss={q_fa}"
            f" fa_medium_rate={e_med or 'tier'} {want}={res[name]:.3f}"
        )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "ocr-rule-sim.out").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


def cmd_cost(args: argparse.Namespace) -> int:
    import tomllib

    toml = tomllib.loads((REPO_ROOT / "km.toml").read_text(encoding="utf-8"))
    lines = cost_lines(toml)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "cost.out").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


# ------------------------------------------------------------------------------------------ self-test


def _binom_ge(n: int, k: int, p: float) -> float:
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1))


def _unit(i: int, dim: int = 64) -> list[float]:
    """A deterministic near-orthogonal vector per index (no RNG)."""
    return [1.0 if j == i % dim else 0.01 * ((i * 7 + j * 3) % 5) for j in range(dim)]


def _synth_extract_rows(pack: Mapping[str, Any], kind: str) -> list[dict[str, Any]]:
    """Synthesized extractor ENVELOPES (R-139-13: outputs, never inputs) run through the real validator and ladder."""
    passages = pack["passages"]
    rows = []
    for lang in ("fa", "en"):
        for bi in range(0, len(passages), EXTRACT_BATCH):
            batch = passages[bi : bi + EXTRACT_BATCH]
            chunks: dict[str, Any] = {}
            for j, p in enumerate(batch):
                text = p[f"text_{lang}"]
                sentences = [s for s in text.split(". ") if s][:3]
                claims = []
                for s in sentences:
                    quote = s.rstrip(".")
                    if lang == "fa" and kind == "paraphrase":
                        quote = "مقدار گزارش{}شده {}".format("‌", j)
                    if lang == "fa" and kind == "zwnj_as_space":
                        quote = quote.replace("‌", " ")
                    start = text.find(quote)
                    off = (
                        (0, len(quote))
                        if kind == "offsets_wrong"
                        else (max(start, 0), max(start, 0) + len(quote))
                    )
                    claims.append(
                        {
                            "entity_surface": "x",
                            "attribute_surface": "y",
                            "attribute_hint": "new",
                            "value_type": "text",
                            "value_raw": quote[:20],
                            "value_norm": None,
                            "modality": "specification",
                            "polarity": "affirms",
                            "scope": {},
                            "source_confidence": "asserted",
                            "extraction_conf": 0.9,
                            "span": {"quote": quote, "char_start": off[0], "char_end": off[1]},
                        }
                    )
                if lang == "fa" and kind == "no_claims":
                    claims = []
                chunks[str(j)] = {"entities": [], "relations": [], "claims": claims}
            text_out = json.dumps({"chunks": chunks}, ensure_ascii=False)
            if lang == "fa" and kind == "schema_invalid" and bi == 0:
                text_out = text_out[: len(text_out) // 2]
            rows.append(
                {**extract_batch_record(batch, lang, text_out), "unit_id": f"extract:{lang}:{bi}"}
            )
    return rows


def self_test(out: Path) -> int:
    """Zero model cost, no database. C1-C3 by SYNTHESIZED outputs through the real scorers; C2 the pack audit; C4
    decisiveness by the exact binomial and the scorers' determinism. Every line is prefixed for a unique lint key."""
    pack = load_ing_pack()
    lines: list[str] = []
    ok_all = True

    def say(tag: str, label: str, got: str, want: str, extra: str = "") -> None:
        nonlocal ok_all
        ok_all &= got == want
        word = "PASS" if got == VERDICT_OK else "FAIL"
        lines.append(
            f"FA-ING {tag} {label}: whole rule {word} (verdict={got}, as expected={int(got == want)}){extra}"
        )

    # ---- P-EMBED-FA
    n = len(pack["fa_ids"])
    index_of = {pid: i for i, pid in enumerate(pack["fa_ids"])}
    ru_n = sum(1 for p in pack["fa_ids"] if "ru" in pack["pairs"][p])

    def embed_vecs(kind: str) -> dict[str, list[list[float]]]:
        base = [_unit(i) for i in range(n)]
        fa = [_unit(i + 1000) for i in range(n)] if kind == "fa_unrelated" else base
        q_fa = [base[index_of[q["gold_pair_id"]]] for q in pack["queries"]]
        if kind == "fa_unrelated":
            q_fa = [_unit(i + 2000) for i in range(len(pack["queries"]))]
        if kind == "fa_misaligned":
            fa = base[1:] + base[:1]
        ru_rows = [base[i] for i, p in enumerate(pack["fa_ids"]) if "ru" in pack["pairs"][p]]
        return {
            "fa": fa,
            "en": base,
            "ru": ru_rows,
            "q_fa": q_fa,
            "q_en": [base[index_of[q["gold_pair_id"]]] for q in pack["queries"]],
        }

    for label, kind, want in (
        ("KNOWN-GOOD fa vectors aligned with their en pairs", "good", VERDICT_OK),
        ("KNOWN-BAD fa vectors unrelated to every en pair", "fa_unrelated", VERDICT_NOT),
        ("KNOWN-BAD fa vectors shifted one pair", "fa_misaligned", VERDICT_NOT),
    ):
        sc = score_embed(embed_vecs(kind), pack)
        say("P-EMBED", label, sc["verdict"], want)
        lines.append(
            f"FA-ING ATTRIBUTION P-EMBED {label}: failing clauses={sorted(k for k, v in sc['clauses'].items() if not v)}"
        )
    good = embed_vecs("good")
    scaled = {k: [[3.0 * x for x in v] for v in vs] for k, vs in good.items()}

    def _r(d: Mapping[str, Any]) -> str:
        return json.dumps(
            {k: round(v, 9) if isinstance(v, float) else v for k, v in d.items()}, sort_keys=True
        )

    same = int(_r(score_embed(good, pack)["numbers"]) == _r(score_embed(scaled, pack)["numbers"]))
    ok_all &= bool(same)
    lines.append(f"FA-ING C1 P-EMBED vector scale: scores equal to the original={same}")
    tie = conservative_rank([0.5, 0.5, 0.1], 0)
    ok_all &= tie == 2
    lines.append(f"FA-ING C1 P-EMBED tie goes against the gold: rank={tie} ok={int(tie == 2)}")

    # ---- P-VISUAL-FA
    page_ids = [p["page_id"] for p in pack["visual_pages"]]

    def vis(kind: str) -> dict[str, dict[str, list[float]]]:
        out_v: dict[str, dict[str, list[float]]] = {}
        for i, p in enumerate(page_ids):
            en = _unit(i + 10)
            fa = (
                _unit(99)
                if kind == "fa_collapsed"
                else [x + 0.05 * (j == (i + 20) % 64) for j, x in enumerate(en)]
            )
            out_v[p] = {
                "en": en,
                "ru": [x + 0.05 * (j == (i + 30) % 64) for j, x in enumerate(en)],
                "fa": fa,
            }
        if kind == "incomplete":
            out_v[page_ids[-1]].pop("fa")
        return out_v

    for label, kind, want in (
        ("KNOWN-GOOD each fa page nearest its en twin", "good", VERDICT_OK),
        ("KNOWN-BAD every fa page the same vector", "fa_collapsed", VERDICT_NOT),
        ("KNOWN-BAD one fa page missing", "incomplete", VERDICT_INCOMPLETE),
    ):
        sc = score_visual(vis(kind), page_ids)
        say("P-VISUAL", label, sc["verdict"], want)
        lines.append(
            f"FA-ING ATTRIBUTION P-VISUAL {label}: failing clauses={sorted(k for k, v in sc['clauses'].items() if not v)}"
        )

    # ---- P-EXTRACT-FA
    nb = {
        "fa": math.ceil(len(pack["passages"]) / EXTRACT_BATCH),
        "en": math.ceil(len(pack["passages"]) / EXTRACT_BATCH),
    }
    for label, kind, want in (
        ("KNOWN-GOOD quotes are passage substrings", "good", VERDICT_OK),
        ("KNOWN-BAD fa quotes paraphrased, not in the passage", "paraphrase", VERDICT_NOT),
        ("KNOWN-BAD one fa batch truncated (schema-invalid)", "schema_invalid", VERDICT_NOT),
        ("KNOWN-BAD no fa claims at all", "no_claims", VERDICT_NOT),
    ):
        sc = score_extract(_synth_extract_rows(pack, kind), nb)
        say("P-EXTRACT", label, sc["verdict"], want)
        lines.append(
            f"FA-ING ATTRIBUTION P-EXTRACT {label}: failing clauses={sorted(k for k, v in sc['clauses'].items() if not v)}"
        )
    base_n = score_extract(_synth_extract_rows(pack, "good"), nb)["numbers"]
    for vname in ("offsets_wrong", "zwnj_as_space"):
        vn = score_extract(_synth_extract_rows(pack, vname), nb)["numbers"]
        eq = int(
            vn["fa_grounded"] == base_n["fa_grounded"] and vn["fa_claims"] == base_n["fa_claims"]
        )
        ok_all &= bool(eq)
        lines.append(
            f"FA-ING C1 P-EXTRACT variant {vname}: grounded count equal to the original={eq} "
            f"(offset_exact_report_only {vn['fa_offset_exact_report_only']} vs {base_n['fa_offset_exact_report_only']})"
        )
    partial = _synth_extract_rows(pack, "good")[:-1]
    say(
        "P-EXTRACT",
        "KNOWN-BAD one en batch missing",
        score_extract(partial, nb)["verdict"],
        VERDICT_INCOMPLETE,
    )

    # ---- P-OCR-FA
    by_id = {p["passage_id"]: p for p in pack["passages"]}

    def drop_every(text: str, n_: int) -> str:
        return "".join(c for i, c in enumerate(text) if i % n_ != 0 or not c.isalpha())

    _scan_seed, scan_tiers = ocr_scan_seed()

    def ocr_rows(kind: str) -> list[dict[str, Any]]:
        rows = []
        for pi, pid in enumerate(OCR_PAGE_IDS):
            p = by_id[pid]
            tier = scan_tiers[f"fa_ing_p{pi + 1:02d}"]
            for lang in ("fa", "en"):
                ref = passage_reference(p, lang)
                md = f"# {p[f'section_{lang}']}\n\n{p[f'text_{lang}']}"
                finish = "stop"
                if lang == "fa":
                    if kind == "reversed_words":
                        md = " ".join(reversed(md.split()))
                    elif kind == "letters_dropped":
                        md = drop_every(md, 9)
                    elif kind == "empty":
                        md = ""
                    elif kind == "length_cut" and pid == OCR_PAGE_IDS[0]:
                        finish = "length"
                    elif kind == "four_missed" and pi < 4:
                        md = ""
                    elif kind == "medium_060" and tier == "medium":
                        md = md[: round(len(md) * 0.40)]
                    elif kind == "wrapped":
                        md = md.replace(" ", "\n", 7)
                    elif kind == "ascii_digits":
                        from km.common import fa_fold

                        md = md.translate({ord(a): b for a, b in fa_fold.DIGIT_TO_ASCII.items()})
                    elif kind == "zwnj_as_space":
                        md = md.replace("‌", " ")
                    elif kind == "bidi_marks":
                        md = md.replace(" ", " ‏")
                    elif kind == "nbsp":
                        md = md.replace(" ", " ")
                    elif kind == "arabic_yeh_kaf":
                        md = md.replace("ی", "ي").replace("ک", "ك")
                rows.append(
                    {
                        "lang": lang,
                        "passage_id": pid,
                        "tier": tier,
                        "cer": text_cer(ref, md),
                        "finish_reason": finish,
                        "stop_reason": None,
                        "orthography": orthography_counts(md),
                    }
                )
        return rows

    for label, kind, want in (
        ("KNOWN-GOOD the page text itself as markdown", "good", VERDICT_OK),
        ("KNOWN-BAD fa words in visual (reversed) order", "reversed_words", VERDICT_NOT),
        ("KNOWN-BAD every ninth fa letter dropped", "letters_dropped", VERDICT_NOT),
        ("KNOWN-BAD empty fa output", "empty", VERDICT_NOT),
        ("KNOWN-BAD one fa page cut at the token cap", "length_cut", VERDICT_NOT),
        ("KNOWN-BAD 4 of 10 fa pages fully missed, 6 perfect", "four_missed", VERDICT_NOT),
        ("KNOWN-BAD all 3 medium-tier fa pages at CER about 0.60", "medium_060", VERDICT_NOT),
    ):
        sc = score_ocr(ocr_rows(kind), len(OCR_PAGE_IDS))
        say(
            "P-OCR",
            label,
            sc["verdict"],
            want,
            f" fa_median_cer={sc['numbers']['fa_median_cer']:.4f}"
            f" fa_medium_median_cer={sc['numbers']['fa_medium_median_cer']:.4f}"
            f" fa_bad_pages={sc['numbers']['fa_bad_pages']}",
        )
        lines.append(
            f"FA-ING ATTRIBUTION P-OCR {label}: failing clauses={sorted(k for k, v in sc['clauses'].items() if not v)}"
        )
    ctl = score_ocr(
        [{**r, "cer": 0.03} if r["lang"] == "en" else r for r in ocr_rows("good")],
        len(OCR_PAGE_IDS),
    )["verdict"]
    ok_all &= ctl == VERDICT_NO_CONTROL
    lines.append(
        f"FA-ING CONTROL P-OCR en twin median 0.03 above 0.0173: verdict={ctl} ok={int(ctl == VERDICT_NO_CONTROL)}"
    )
    think = [has_think_block("<think>a</think> متن"), has_think_block("متن بدون فکر")]
    ok_all &= think == [True, False]
    lines.append(
        f"FA-ING D7 think marker detected in an answer={int(think[0])} absent={int(not think[1])} (a think block voids the run)"
    )
    pr = persian_reading_pages(pack)
    ok_all &= pr == ["pv-05", "pv-09", "pv-10"]
    lines.append(
        f"FA-ING M1 Persian-reading visual pages (no ASCII letter or digit in the fa text)={pr}"
    )
    base_cer = json.dumps([r["cer"] for r in ocr_rows("good")])
    for vname in (
        "wrapped",
        "ascii_digits",
        "zwnj_as_space",
        "bidi_marks",
        "nbsp",
        "arabic_yeh_kaf",
    ):
        eq = int(json.dumps([r["cer"] for r in ocr_rows(vname)]) == base_cer)
        ok_all &= bool(eq)
        lines.append(f"FA-ING C1 P-OCR variant {vname}: CER equal to the original={eq}")
    yk = sum(
        int(r["orthography"]["arabic_yeh_kaf"])
        for r in ocr_rows("arabic_yeh_kaf")
        if r["lang"] == "fa"
    )
    lines.append(
        f"FA-ING C1 P-OCR the yeh/kaf fold is reported, not hidden: raw arabic_yeh_kaf count={yk} (report-only)"
    )
    dots_md, dots_ok, dots_pic = ocr_text_dots(
        '```json\n[{"bbox": [10, 10, 500, 40], "category": "Title", "text": "عنوان"}, {"bbox": [10, 60, 500, 300], "category": "Text", "text": "متن"}]\n```'
    )
    dots_bad = ocr_text_dots('[{"bbox": [1, 2')
    ok_dots = dots_ok and not dots_pic and "عنوان" in dots_md and dots_bad == ("", False, False)
    ok_all &= ok_dots
    lines.append(
        f"FA-ING C1 P-OCR dots layout read through production's reader: parsed={int(dots_ok)} truncated_refused={int(dots_bad[1] is False)} ok={int(ok_dots)}"
    )

    # ---- P-FIGURE-FA
    figs = pack["figures"]

    def fig_rows(kind: str) -> list[dict[str, Any]]:
        rows = []
        for f in figs:
            for lang in ("fa", "en"):
                desc = (
                    f"این تصویر برچسب فنی «{f['title_fa']}» را با چهار ردیف مشخصات نشان می‌دهد."
                    if lang == "fa"
                    else f"The figure shows the technical label '{f['title_en']}' with four rows of data."
                )
                trans = figure_reference(f, lang)
                raw = f"<<<DESCRIPTION>>>\n{desc}\n<<<TRANSCRIPTION>>>\n{trans}"
                if lang == "fa":
                    if kind == "no_markers":
                        raw = f"{desc}\n{trans}"
                    elif kind == "english_description":
                        raw = f"<<<DESCRIPTION>>>\nThe figure shows a technical label.\n<<<TRANSCRIPTION>>>\n{trans}"
                    elif kind == "lines_missing":
                        raw = f"<<<DESCRIPTION>>>\n{desc}\n<<<TRANSCRIPTION>>>\n{f['title_fa']}"
                rows.append(
                    {"lang": lang, "figure_id": f["figure_id"], **figure_record(raw, f, lang)}
                )
        return rows

    for label, kind, want in (
        ("KNOWN-GOOD both sections, Persian description, every printed line", "good", VERDICT_OK),
        ("KNOWN-BAD fa answers without the marker lines", "no_markers", VERDICT_NOT),
        ("KNOWN-BAD fa descriptions in English", "english_description", VERDICT_NOT),
        ("KNOWN-BAD fa transcription carries the title only", "lines_missing", VERDICT_NOT),
    ):
        sc = score_figure(fig_rows(kind), len(figs))
        say("P-FIGURE", label, sc["verdict"], want)
        lines.append(
            f"FA-ING ATTRIBUTION P-FIGURE {label}: failing clauses={sorted(k for k, v in sc['clauses'].items() if not v)}"
        )

    # ---- twin rule
    tw = [
        twin_reading(VERDICT_OK, VERDICT_OK),
        twin_reading(VERDICT_OK, VERDICT_NOT),
        twin_reading(VERDICT_NOT, VERDICT_NOT),
        twin_reading(VERDICT_OK, VERDICT_VOID),
    ]
    tw_ok = tw == [VERDICT_OK, TWIN_NO_READING, VERDICT_NOT, TWIN_NO_READING]
    ok_all &= tw_ok
    lines.append(
        f"FA-ING TWIN rule A/B: agree-ok={tw[0]} disagree={tw[1]} agree-not={tw[2]} void={tw[3]} ok={int(tw_ok)}"
    )
    rec = {
        "probe": "P",
        "pack_sha256": {"x": "1"},
        "image_sha256": {"i": "1"},
        "verdict": VERDICT_OK,
    }
    same_in = twin_record_reading({**rec, "run": "A"}, {**rec, "run": "B"})[0]
    moved = twin_record_reading(
        {**rec, "run": "A"}, {**rec, "run": "B", "image_sha256": {"i": "2"}}
    )
    tw2 = same_in == VERDICT_OK and moved == (TWIN_NO_READING, ["image_sha256"])
    ok_all &= tw2
    lines.append(
        f"FA-ING TWIN inputs: same images={same_in} re-rendered images={moved[0]} {moved[1]} ok={int(tw2)}"
    )

    # ---- C2 pack audit
    from km.common import fa_fold

    persian = [pack["pairs"][p]["fa"] for p in pack["fa_ids"]] + [
        q["query_fa"] for q in pack["queries"]
    ]
    persian += [p["text_fa"] for p in pack["passages"]] + [
        p["section_fa"] for p in pack["passages"]
    ]
    persian += [f["title_fa"] for f in figs] + [x for f in figs for x in f["lines_fa"]]
    joined = "".join(persian)
    yk_pack = sum(joined.count(c) for c in fpp.ARABIC_YEH_KAF)
    golds_in_pool = all(q["gold_pair_id"] in index_of for q in pack["queries"])
    no_substring = all(
        q["query_fa"] not in pack["pairs"][q["gold_pair_id"]]["fa"]
        and q["query_en"] not in pack["pairs"][q["gold_pair_id"]]["en"]
        for q in pack["queries"]
    )
    visual_full = all(
        all("fa" in pack["pairs"][pid] and "ru" in pack["pairs"][pid] for pid in pg["pair_ids"])
        for pg in pack["visual_pages"]
    )
    twins = all(
        p["text_fa"] and p["text_en"] and p["section_fa"] and p["section_en"]
        for p in pack["passages"]
    )
    fig_twins = all(len(f["lines_fa"]) == len(f["lines_en"]) == 4 for f in figs)
    refs_nonempty = all(
        fold_for_score(passage_reference(by_id[pid], lang))
        for pid in OCR_PAGE_IDS
        for lang in ("fa", "en")
    )
    persian_letters_in_fa = all(
        any(c in fa_fold.ARABIC_LETTER for c in p["text_fa"]) for p in pack["passages"]
    )
    audit_ok = (
        yk_pack == 0
        and golds_in_pool
        and no_substring
        and visual_full
        and twins
        and fig_twins
        and refs_nonempty
        and persian_letters_in_fa
        and n == 60
        and ru_n == 30
        and len(pack["queries"]) == 30
        and len(pack["passages"]) == 16
        and len(figs) == 12
        and len(page_ids) == 10
    )
    ok_all &= audit_ok
    lines.append(
        f"FA-ING C2 PACK AUDIT: fa_pairs={n} ru_pairs={ru_n} recall_queries={len(pack['queries'])} visual_pages={len(page_ids)}"
        f" passages={len(pack['passages'])} ocr_pages={len(OCR_PAGE_IDS)} figures={len(figs)} arabic_yeh_kaf={yk_pack}"
        f" zwnj={joined.count(fa_fold.ZWNJ)} golds_in_pool={int(golds_in_pool)} query_not_substring_of_gold={int(no_substring)}"
        f" twins_complete={int(twins and fig_twins)} clean={int(audit_ok)}"
    )
    seed, tiers = ocr_scan_seed()
    hist = {
        t: sum(1 for v in tiers.values() if v == t) for t in ("light", "medium", "heavy", "severe")
    }
    lines.append(
        f"FA-ING C2 SCAN SEED of record={seed} tiers={json.dumps(hist, sort_keys=True)} (fa and EN twins share basenames)"
    )
    srcs = build_sources(pack)
    digest = hashlib.sha256(
        json.dumps(srcs, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    lines.append(f"FA-ING C2 SOURCES generated={len(srcs)} sha256={digest}")
    sha = pack_sha256()
    for rel in sorted(sha):
        lines.append(f"FA-ING C2 INPUT {rel} sha256={sha[rel]}")

    # ---- C4 decisiveness (exact binomial) and determinism
    for name, nn, kk in (
        ("figure 11/12", 12, FIGURE_MIN_PARSED),
        ("visual top1 9/10", 10, VISUAL_MIN_FA_EN_TOP1),
        ("embed fa_fa_r5 24/30", 30, 24),
        ("embed fa_fa_r1 18/30", 30, 18),
        ("embed fa_en_r5 21/30", 30, 21),
    ):
        for p in (0.99, 0.97, 0.95):
            lines.append(
                f"FA-ING DECISIVENESS {name}: P(pass | per-item ok rate {p})={_binom_ge(nn, kk, p):.3f}"
            )
        for p in (0.75, 0.60):
            lines.append(
                f"FA-ING DECISIVENESS {name}: P(fail | per-item ok rate {p})={1 - _binom_ge(nn, kk, p):.3f}"
            )
    a = json.dumps(
        [
            score_extract(_synth_extract_rows(pack, "good"), nb),
            score_ocr(ocr_rows("letters_dropped"), 10),
            score_figure(fig_rows("good"), 12),
        ],
        sort_keys=True,
    )
    b = json.dumps(
        [
            score_extract(_synth_extract_rows(pack, "good"), nb),
            score_ocr(ocr_rows("letters_dropped"), 10),
            score_figure(fig_rows("good"), 12),
        ],
        sort_keys=True,
    )
    det = int(a == b)
    ok_all &= bool(det)
    lines.append(f"FA-ING DETERMINISM scorers twice byte-identical={det}")
    lines.append(f"FA-ING SELF-TEST VERDICT: {'PASS' if ok_all else 'FAIL'}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "self-test.out").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if ok_all else 1


# ------------------------------------------------------------------------------------------------ CLI


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("self-test", "cost", "write-sources", "ocr-rule-sim"):
        sub.add_parser(name).add_argument("--out", required=True)
    tw = sub.add_parser("twin")
    tw.add_argument("--a", required=True)
    tw.add_argument("--b", required=True)
    for name in ("embed", "visual", "extract", "ocr", "figure"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        p.add_argument("--adapter", required=True, choices=("live",))
        p.add_argument("--run", required=True, choices=("A", "B", "rehearsal"))
        p.add_argument(
            "--limit",
            type=int,
            default=0,
            help="rehearsal: the first N units only (never a reading)",
        )
        p.add_argument("--resume", action="store_true")
        if name in ("visual", "figure"):
            p.add_argument("--images", required=True)
        if name == "ocr":
            p.add_argument("--pages", required=True)
            p.add_argument("--alias", required=True, choices=OCR_ALIASES)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "self-test":
        return self_test(Path(args.out))
    if args.cmd == "cost":
        return cmd_cost(args)
    if args.cmd == "ocr-rule-sim":
        return cmd_ocr_rule_sim(args)
    if args.cmd == "write-sources":
        return cmd_write_sources(args)
    if args.cmd == "twin":
        return cmd_twin(args)
    return {
        "embed": cmd_embed,
        "visual": cmd_visual,
        "extract": cmd_extract,
        "ocr": cmd_ocr,
        "figure": cmd_figure,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
