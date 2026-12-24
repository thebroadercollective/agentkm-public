"""The owed analyses of surge run 1 — W8-2 step 4, lane F (session 85). **REPORT-ONLY.**

Every counter in `eval/reports/session-85/surge/run1-analysis-2.md` is produced here. The
instrument is report-only by owner ruling (D-IMPL-278 decision 1): this module contains no bar,
no threshold, no PASS/FAIL and writes no `km.strata_gates` row. A grep of it for adjudicating
vocabulary finds none.

Six sections, matching the plan's §2 lane F items 1-6:

1. ``zero_chunk_blocks``  the 47 items the composer saw with NO ``<chunk>`` block; for each
   ANSWERABLE one the trace's route mode, arm sizes, fused-pool size, tau survivors, and whether
   a chunk of an evidence document sat in the fused pool below the cutoff — a THRESHOLD reading.
2. ``ocr_provenance``     were the evidence documents of the retrieval-shaped misses
   (``retrieval_miss`` / ``wrong_evidence``) OCR-derived, and at what rate against the hits.
3. ``oi370_strip``        the rejected-sentence census over the ``citation_strip`` items, by kind.
4. ``oi371_arms``         arm sizes over the pilot + run-1 traces against
   ``min(top_k, universe)``, and any ``RetrievalInvariantError`` in the frozen logs.
5. ``deferred_triggers``  OI-207 / OI-254 / OI-47: trigger text, the evidence that would fire it,
   what run 1 carries, FIRED / NOT FIRED.
6. ``true_miss_profile``  the ``retrieval_miss`` items where NOTHING from an evidence document
   reached the composer, by language / strata / source_type, with the position reading.

Inputs: the FROZEN logs under ``eval/reports/session-84/surge/run1/`` and the pilot legs, the
pack, ``km.toml``, and BOUNDED reads on ``km_surge`` ONLY (``SET LOCAL statement_timeout``,
PK/`ANY(...)`-bounded, batched; never ``km``, OI-201). The DB is used for three things and
nothing else: the retrieval traces named by ``trace_id``, the chunk -> document identity of the
chunk ids inside those traces, and the OCR-provenance census of the evidence documents.

CLI::

    python -m surge.analysis2 --run-root eval/reports/session-84/surge/run1/grade \\
        --repeat-root eval/reports/session-84/surge/run1/grade-repeat \\
        --pack eval/real/gold/surge/items.jsonl --pilot-root eval/reports/session-84/surge/pilot \\
        --dsn "$KM_SURGE_DSN" --out eval/reports/session-85/surge/analysis2.json

``--no-db`` runs every pure section and records the DB sections as ``skipped``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from selection_cut import cut_of_stages, selected_of_stages

from surge.citecheck import CiteCheck, read_jsonl
from surge.models import SurgeAnswerRecord, SurgeItem
from surge.score import Run, classes_for_item

__all__ = [
    "CITATION_CAP",
    "CITATION_CAP_PARTS",
    "DEFERRED_TRIGGERS",
    "MANUAL_TRIGGER_READINGS",
    "STRIP_KINDS",
    "cap_line",
    "read_retrieval_config",
    "evidence_pool_verdict",
    "fusion_reading",
    "is_non_prose_block",
    "strip_kind",
]

# --------------------------------------------------------------------- the citation cap (OI-370)

#: The repository's shipped ``km.toml`` — the lever the citation cap is DERIVED from.
_REPO_KM_TOML = Path(__file__).resolve().parents[3] / "km.toml"


def _shipped_keep_top(toml_path: Path = _REPO_KM_TOML) -> int:
    """``[retrieval] rerank_keep_top`` as the repository ships it (read, never remembered)."""
    return int(tomllib.loads(toml_path.read_text(encoding="utf-8"))["retrieval"]["rerank_keep_top"])


#: The selection cap every citation-count line is read against: ``[retrieval].rerank_keep_top`` chunk
#: blocks plus the 10-page synthesis arm. The chunk half is DERIVED from the shipped lever at import (session
#: 133 lane FLIP: the old literal 12 went stale when owner ruling R-133-18 moved the lever to 38, which made
#: the "22-block cap" a 48-block cap); :func:`read_cap_from_toml` re-asserts it against the analysed run's own
#: ``km.toml`` and the run's observed ``cutoff.keep_top``, so an older run read after a lever move reports
#: the disagreement (``observed_keep_top_matches_toml`` / ``matches_constant`` False) instead of hiding it.
CITATION_CAP_PARTS = {"rerank_keep_top": _shipped_keep_top(), "page_arm": 10}
CITATION_CAP = CITATION_CAP_PARTS["rerank_keep_top"] + CITATION_CAP_PARTS["page_arm"]


def citation_counts(
    cites: list[int], observed_document_first_ceiling: dict[int, int] | None = None
) -> dict[str, Any]:
    """Citation counts read against the citation cap (OI-370; ``CITATION_CAP`` = rerank_keep_top + page arm).

    Session 112 lane KT: when the run carried DOCUMENT-FIRST traces (a non-empty ceiling histogram) the citation cap
    does not bound their chunk blocks, so ``at_cap`` is not a reading of "hit the cap" there: the block says so
    (``cap_bounds_document_first_traces`` False + the ceilings) and adds ``at_cap_by_ceiling`` — counts at or above
    ``ceiling + page_arm`` per observed ceiling. Lever-off runs: the block is unchanged byte for byte."""
    out: dict[str, Any] = {
        "cap": CITATION_CAP,
        "cap_parts": CITATION_CAP_PARTS,
        "n_items": len(cites),
        "max": max(cites) if cites else None,
        "min": min(cites) if cites else None,
        "mean": round(sum(cites) / len(cites), 3) if cites else None,
        "at_cap": sum(1 for c in cites if c >= CITATION_CAP),
        "cap_line_for_max": cap_line(max(cites)) if cites else None,
    }
    if observed_document_first_ceiling:
        out["cap_bounds_document_first_traces"] = False
        out["at_cap_by_ceiling"] = {
            str(k): sum(1 for c in cites if c >= k + CITATION_CAP_PARTS["page_arm"])
            for k in sorted(observed_document_first_ceiling)
        }
    return out


def cap_line(n: int) -> str:
    """One citation count rendered WITH its cap, as OI-370 asks (never a count alone)."""
    return (
        f"{n} of the {CITATION_CAP}-block cap "
        f"({CITATION_CAP_PARTS['rerank_keep_top']} rerank_keep_top chunks "
        f"+ {CITATION_CAP_PARTS['page_arm']} pages)"
    )


#: Retrieval keys read back from km.toml so that no arm size or cap in this report is asserted
#: from memory (Fable MINOR-4). Every one is a plain ``key = int`` line in ``[retrieval]`` /
#: ``[synth]``.
_TOML_INT_KEYS = (
    "rerank_keep_top",
    "dense_top_k_text",
    "dense_top_k_visual",
    "fts_top_k",
    "fused_top_k",
    "trace_below_cutoff_top",
    "ann_probe_top_k",
)


def read_retrieval_config(toml_path: Path) -> dict[str, int | None]:
    """Read the retrieval integers this report quotes straight out of ``km.toml``."""
    text = toml_path.read_text(encoding="utf-8")
    out: dict[str, int | None] = {}
    for key in _TOML_INT_KEYS:
        m = re.search(rf"^\s*{key}\s*=\s*(\d+)", text, re.MULTILINE)
        out[key] = int(m.group(1)) if m else None
    return out


def observed_cuts(
    summaries: dict[str, dict[str, Any]],
) -> tuple[dict[int, int], dict[int, int]]:
    """``(keep_top histogram, document-first ceiling histogram)`` over ``SurgeDb.trace_summaries`` rows.

    Session 112 lane KT: a summary carrying ``selection_ceiling`` (a document-first trace) counts ONLY in the second
    histogram — its ``cutoff.keep_top`` is that ceiling, never a head cap. Lever-off summaries read as before."""
    observed_keep_top: dict[int, int] = {}
    observed_ceiling: dict[int, int] = {}
    for summary in summaries.values():
        if summary.get("selection_ceiling") is not None:
            c = int(summary["selection_ceiling"])
            observed_ceiling[c] = observed_ceiling.get(c, 0) + 1
            continue
        kt = (summary["cutoff"] or {}).get("keep_top")
        if kt is not None:
            observed_keep_top[int(kt)] = observed_keep_top.get(int(kt), 0) + 1
    return observed_keep_top, observed_ceiling


def read_cap_from_toml(
    toml_path: Path,
    *,
    observed_keep_top: dict[int, int] | None = None,
    observed_page_blocks_max: int | None = None,
    observed_document_first_ceiling: dict[int, int] | None = None,
) -> dict[str, Any]:
    """Assert BOTH halves of the citation cap — from config AND from what the run did.

    Session 112 lane KT: ``observed_document_first_ceiling`` is the histogram of ``stages.selection.ceiling`` over the
    run's DOCUMENT-FIRST traces (those are left out of ``observed_keep_top``: their ``cutoff.keep_top`` is the
    ceiling, never a head cap). When any is present the output says the citation cap does NOT bound those traces;
    when none is (every lever-off run) the output is unchanged.

    ``observed_keep_top`` is the histogram of ``stages.cutoff.keep_top`` over the run's own
    traces (the value the run actually applied) and ``observed_page_blocks_max`` the largest
    page-block count any record carried: the page arm was a constant in this module until
    Fable MINOR-4 pointed out it was never checked against anything.
    """
    cfg = read_retrieval_config(toml_path)
    keep_top = cfg["rerank_keep_top"]
    observed_values = sorted(int(k) for k in (observed_keep_top or {}))
    out: dict[str, Any] = {
        "km_toml": cfg,
        "rerank_keep_top_in_toml": keep_top,
        "matches_constant": keep_top == CITATION_CAP_PARTS["rerank_keep_top"],
        "page_arm_constant": CITATION_CAP_PARTS["page_arm"],
        "page_arm_in_toml_synth_ann_probe_top_k": cfg["ann_probe_top_k"],
        "page_arm_matches_toml": cfg["ann_probe_top_k"] == CITATION_CAP_PARTS["page_arm"],
        "observed_keep_top_histogram": {
            str(k): v for k, v in sorted((observed_keep_top or {}).items())
        },
        "observed_keep_top_matches_toml": (
            observed_values == [keep_top] if observed_values and keep_top is not None else None
        ),
        "observed_page_blocks_max": observed_page_blocks_max,
        "observed_page_blocks_max_within_arm": (
            observed_page_blocks_max <= CITATION_CAP_PARTS["page_arm"]
            if observed_page_blocks_max is not None
            else None
        ),
        "cap": CITATION_CAP,
    }
    if observed_document_first_ceiling:
        out["observed_document_first_ceiling_histogram"] = {
            str(k): v for k, v in sorted(observed_document_first_ceiling.items())
        }
        out["cap_bounds_document_first_traces"] = False
    return out


# ----------------------------------------------------------- item 3: the strip-kind taxonomy

STRIP_KINDS = (
    "non_prose_block",
    "splitter_fragment",
    "scaffold_lead_in",
    "absence_meta",
    "genuinely_uncited",
)

#: Absence phrases that are SELF-SUFFICIENT — the negation is inside the phrase, so the sentence
#: is about what the sources do NOT carry. Frozen, per language, lower-cased substring match.
_ABSENCE_PHRASES: tuple[str, ...] = (
    # en
    "no information",
    "not contain",
    "do not cover",
    "does not cover",
    "not stated in",
    "not specified in",
    "no figure",
    # de
    "keine angaben",
    "keine weiteren informationen",
    # ru
    "не содержат",
    "отсутству",
    # es
    "no contienen",
    "no se indica",
)

#: A BARE mention of the sources. On its own this is NOT an absence reading (Fable MAJOR-1: the
#: bare list labelled "… varies across the provided sources, with values ranging from 10 to 30
#: minutes" — a citable quantity — as ``absence_meta``). A source mention is read as meta only
#: when the sentence also carries a negation OR carries no number at all.
_SOURCE_MENTIONS: tuple[str, ...] = (
    "the sources",
    "the provided sources",
    "the supplied sources",
    "die quellen",
    "den quellen",
    "der quellen",
    "vorliegenden quellen",
    "bereitgestellten quellen",
    "источник",
    "в предоставленных",
    "las fuentes",
    "los documentos proporcionados",
)

_NEGATION = re.compile(
    r"(?:\b(?:no|not|never|none|without)\b|kein|nicht|\bне\b|\bнет\b|отсутств|\bsin\b|ningun)",
    re.IGNORECASE | re.UNICODE,
)
_DIGIT = re.compile(r"\d")

#: The CLOSED abbreviation set the sentence splitter cuts on (Fable MAJOR-1: the old
#: ``\w{1,3}\.`` tail rule called every sentence ending in a short word a fragment, including
#: "… the 3rd century BC." and "… the permitted values of Nk."). Matched case-insensitively on
#: the final token; a bare 1-2 digit ordinal ("am 24.") and a dotted-initial run ("the U.S.")
#: are handled by their own patterns.
_ABBREVIATIONS = frozenset(
    {
        "bzw",
        "ca",
        "bspw",
        "vgl",
        "evtl",
        "ggf",
        "usw",
        "nr",
        "abb",
        "st",
        "dr",
        "prof",
        "mt",
        "vs",
        "etc",
        "approx",
        "fig",
        "no",
        "ed",
        "al",
        "г",
        "гг",
        "ул",
        "рис",
        "см",
        "стр",
        "тыс",
        "др",
        "sr",
        "sra",
        "av",
        "núm",
        "pág",
    }
)
_ABBREV_TAIL = re.compile(r"(?:^|\s)([^\W\d_]{1,6})\.\s*$", re.UNICODE)
_ORDINAL_TAIL = re.compile(r"(?:^|\s)(\d{1,2})\.\s*$")
#: "the U.S." / "U. S." — dotted initials the splitter cuts on. Two or more single-letter groups.
_INITIALS_TAIL = re.compile(r"(?:^|\s)(?:[^\W\d_]\.\s?){2,}$", re.UNICODE)

_TERMINAL = ".!?»\"'’”)"
_LEAD_IN = re.compile(r"[:：]\s*$")
_LABEL = re.compile(r"^\s*(#{1,6}\s|[-*]\s|\*\*[^*]+\*\*\s*[:：])")

#: A non-prose block the composer emitted inside the answer — a LaTeX display-math block or a
#: table row. It is not a sentence at all, so the splitter's terminal-punctuation rule reads it
#: as a fragment; Fable MAJOR-1 found 10 of the 16 run-1 ``splitter_fragment`` members are this
#: shape, whose fix owner (block rendering / composer prompt) differs from the splitter's.
_MATH_BLOCK = re.compile(r"^\s*(?:\$\$|\\\[|\\begin\{|\\\()")
_TABLE_ROW = re.compile(r"^\s*\|")


def _is_atomic_token(token: str) -> bool:
    """A table-cell-shaped token: a bare number, a single character, or pure punctuation."""
    core = token.strip("()[]{}.,;:|«»\"'")
    if not core or len(core) == 1:
        return True
    if re.fullmatch(r"[-+]?\d+(?:[.,]\d+)?%?", core):
        return True
    return bool(re.fullmatch(r"[^\w\s]+", core, re.UNICODE))


def is_non_prose_block(text: str) -> bool:
    """Display math or a table row — decided BEFORE any punctuation rule."""
    if "$$" in text or _MATH_BLOCK.match(text) or _TABLE_ROW.match(text):
        return True
    tokens = text.split()
    if len(tokens) < 4:
        return False
    atomic = sum(1 for t in tokens if _is_atomic_token(t))
    numeric = sum(
        1 for t in tokens if re.fullmatch(r"[-+]?\d+(?:[.,]\d+)?%?", t.strip("()[]{}.,;:|"))
    )
    return atomic / len(tokens) >= 0.7 and numeric >= 2


def strip_kind(sentence: str, language: str = "en") -> str:
    """Classify ONE rejected (uncited-stripped) sentence into the closed taxonomy.

    The labels are structural readings of the sentence, not judgements about the answer. The
    order is load-bearing and pre-registered here:

    1. ``non_prose_block`` — display math / a table row (not a sentence; the punctuation rules
       below cannot read it).
    2. ``scaffold_lead_in`` — a colon lead-in or a bold/heading label.
    3. ``splitter_fragment`` — the splitter cut a CLOSED-SET abbreviation, a 1-2 digit ordinal,
       a dotted-initial run, or the text starts lower-case / does not end in terminal
       punctuation.
    4. ``absence_meta`` — a self-sufficient absence phrase, or a bare source mention in a
       sentence that carries a negation or no number.
    5. ``genuinely_uncited`` — everything else: a full assertion the composer did not cite.

    A heuristic, stated as one: it reads SHAPE, never meaning.
    """
    text = sentence.strip()
    if not text:
        return "genuinely_uncited"
    if is_non_prose_block(text):
        return "non_prose_block"
    if _LEAD_IN.search(text) or _LABEL.match(text):
        return "scaffold_lead_in"
    if _INITIALS_TAIL.search(text) or _ORDINAL_TAIL.search(text):
        return "splitter_fragment"
    m = _ABBREV_TAIL.search(text)
    if m and m.group(1).lower() in _ABBREVIATIONS:
        return "splitter_fragment"
    if text[0].islower():
        return "splitter_fragment"
    if text[-1] not in _TERMINAL:
        return "splitter_fragment"
    low = text.lower()
    if any(p in low for p in _ABSENCE_PHRASES):
        return "absence_meta"
    if any(p in low for p in _SOURCE_MENTIONS) and (
        _NEGATION.search(low) is not None or _DIGIT.search(text) is None
    ):
        return "absence_meta"
    return "genuinely_uncited"


# ------------------------------------------------------------- item 1 / 4: the trace readings


def fusion_reading(stages: dict[str, Any]) -> dict[str, Any]:
    """Arm sizes, fused-pool size, rerank pool, tau survivors and kept — from ONE trace."""
    arms = stages.get("arms") or {}
    cutoff = stages.get("cutoff") or {}
    tau = cutoff.get("tau")
    rerank = stages.get("rerank") or []
    survived = (
        sum(1 for r in rerank if r.get("score") is not None and float(r["score"]) >= float(tau))
        if tau is not None
        else None
    )
    cut = cut_of_stages(stages)
    out: dict[str, Any] = {
        "arm_sizes": {k: len(v) for k, v in arms.items()},
        "fusion_n": len(stages.get("fusion") or []),
        "rerank_n": len(rerank),
        "tau": tau,
        # Session 112 lane KT: under document-first selection `cutoff.keep_top` records the CEILING, not a head
        # cap — so `keep_top` reads None there and the ceiling is named separately (lever-off: unchanged).
        "keep_top": cutoff.get("keep_top") if cut.ceiling is None else None,
        "kept": cutoff.get("kept"),
        "survived_tau": survived,
        "ef_search": stages.get("ef_search"),
        "iterative_scan": stages.get("iterative_scan"),
    }
    if cut.ceiling is not None:
        out["selection_mode"] = cut.mode
        out["selection_ceiling"] = cut.ceiling
    return out


def evidence_pool_verdict(
    stages: dict[str, Any], *, evidence_chunk_ids: Iterable[str]
) -> dict[str, Any]:
    """WHERE an evidence chunk stopped: the fused pool, the rerank pool, tau, or keep_top.

    ``mechanism`` names the surface a count is attributable to, never a defect:

    ``pool``       no evidence chunk reached the fused pool at all (router / arms).
    ``rerank_pool``in the fused pool but below ``fused_top_k`` — never cross-encoded.
    ``tau``        cross-encoded and scored BELOW tau.
    ``keep_top``   at or above tau but past the ``rerank_keep_top`` cut.
    ``ceiling``    at or above tau but NOT admitted by document-first selection's ceiling (session 112 lane KT: a
                   trace carrying ``stages.selection``; its ``cutoff.keep_top`` is the ceiling, never a head cap).
    ``selected``   it WAS selected (so the block list, not retrieval, is the surface).

    ⚠ NOTE-1: ``stages.fusion`` is PERSISTED bounded — ``kept`` plus
    ``[retrieval].trace_below_cutoff_top`` (200) entries (``trace.py``). ``pool`` therefore reads
    "not in the PERSISTED fused pool (<= kept + 200)", which equals the full pool only while the
    pool is no larger than that bound (it is on every item this report reads; see §4's arm
    sizes). For any future item where the lexical arm adds candidates past the bound, the
    ``pool`` mechanism must be restated that way.
    """
    wanted = {str(c) for c in evidence_chunk_ids}
    fusion_ids = [str(f.get("chunk_id")) for f in (stages.get("fusion") or [])]
    rerank = [(str(r.get("chunk_id")), r.get("score")) for r in (stages.get("rerank") or [])]
    cutoff = stages.get("cutoff") or {}
    tau = cutoff.get("tau")
    ordered = sorted((r for r in rerank if r[1] is not None), key=lambda r: (-float(r[1]), r[0]))
    above = [cid for cid, score in ordered if tau is not None and float(score) >= float(tau)]
    cut = cut_of_stages(stages)
    selected = selected_of_stages(stages, above)
    in_fusion = bool(wanted & set(fusion_ids))
    in_rerank = bool(wanted & {cid for cid, _ in rerank})
    in_selected = bool(wanted & set(selected))
    if in_selected:
        mechanism = "selected"
    elif wanted & set(above):
        mechanism = "keep_top" if cut.ceiling is None else "ceiling"
    elif in_rerank:
        mechanism = "tau"
    elif in_fusion:
        mechanism = "rerank_pool"
    else:
        mechanism = "pool"
    return {
        "in_fusion": in_fusion,
        "in_rerank_pool": in_rerank,
        "in_selected_region": in_selected,
        "mechanism": mechanism,
        "fusion_rank": next(
            (i for i, cid in enumerate(fusion_ids, start=1) if cid in wanted), None
        ),
        "n_evidence_chunks_considered": len(wanted),
    }


# ------------------------------------------------------------------- item 5: deferred triggers

#: Trigger text quoted VERBATIM from `docs/plans/deferred-items.md` (W8-0 triage 2026-09-13,
#: session 83, D-IMPL-279). Each row names what evidence would fire it; the run-1 reading and
#: the FIRED / NOT FIRED verdict are computed by :func:`deferred_trigger_section`.
DEFERRED_TRIGGERS: tuple[dict[str, str], ...] = (
    {
        "item_id": "OI-207",
        "trigger": (
            "A Wave 8 reading attributes a concrete defect to a dropped scope — the W8-2 surge "
            "flaw census names a wrong answer caused by a lost condition, or the OI-380 "
            "tension-adjudicator design finds dropped scopes in the E-final tension population."
        ),
        "evidence_that_would_fire": (
            "A run-1 item whose wrong or contradicted answer is attributable to a scope "
            "(condition) that `canonicalize_scope` discarded on the claim the answer rests on."
        ),
    },
    {
        "item_id": "OI-254",
        "trigger": (
            "The W8-2 surge flaw census (step 3) attributes any answer failure to figure/caption "
            "separation, OR the W8-4 OCR ruling adopts a routing rule that emits sub-page figures."
        ),
        "evidence_that_would_fire": (
            "A run-1 failure item whose authored evidence or cited support is a figure-derived "
            "chunk whose caption prose sits in a different, unlinked chunk."
        ),
    },
    {
        "item_id": "OI-47",
        "trigger": (
            "A Wave 8 measurement attributes a concrete miss to a dropped html `<img>` — i.e. the "
            "W8-2 surge flaw census or the W8-4/W8-5 figure drop census names a figure-bearing "
            "html document whose answer or extraction failed for want of the image."
        ),
        "evidence_that_would_fire": (
            "A run-1 miss whose authored evidence span lies inside an image token or a "
            "`[[GRAPHIC-DROPPED …]]` marker on an html evidence document."
        ),
    },
)

#: **The three trigger VERDICTS are human readings, not computations** (Fable MAJOR-2). Each was
#: reached by reading the candidate items one by one against the trigger text; the script's job is
#: to COMPUTE the candidate sets (`_trigger_candidates`) and to carry the reading verbatim so the
#: records pass can see who read what. ``examined_unit_ids`` for OI-47 is filled at run time from
#: the computed image-token candidate set (the set that was read).
MANUAL_TRIGGER_READINGS: dict[str, dict[str, Any]] = {
    "OI-207": {
        "verdict": "NOT FIRED",
        "reader": "lane F (session 85)",
        "kind": "code-state argument — no item-level read",
        "examined_unit_ids": [],
        "basis": (
            "`canonicalize_scope` is dark on this corpus: both km.toml flags "
            "(extraction.scope_vocabulary_enforced / scope_vote_enabled) are false, so no scope "
            "was canonicalised away and no run-1 answer can rest on a condition this code "
            "dropped. The failing items were NOT read one by one for a lost condition."
        ),
    },
    "OI-254": {
        "verdict": "NOT FIRED",
        "reader": "lane F (session 85), item-by-item",
        "kind": "item-by-item reading of the computed candidates",
        "examined_unit_ids": [
            "surge-0958",
            "surge-0960",
            "surge-0961",
            "surge-0624",
            "surge-0036",
        ],
        "basis": (
            "On the gap-0 rows the offered figure block carries EXACTLY the authored evidence "
            "span and the answer cited other blocks (a cite-selection reading). The closest case "
            "in the run, surge-0036, is a figure RETRIEVAL miss (no visual block reached the "
            "context at all), not a figure-caption association failure."
        ),
    },
    "OI-47": {
        "verdict": "NOT FIRED",
        "reader": "lane F (session 85), item-by-item",
        "kind": "item-by-item reading of the computed candidates",
        "examined_unit_ids": [],  # filled from the computed candidate set at run time
        "basis": (
            "Every html evidence quote carrying an image token is a decorative national-flag "
            "icon inside a wiki result table ([[IMAGE: Флаг США]]); its alt text is already in "
            "the canonical text and the asked-for fact sits in the same table row's prose."
        ),
    },
}


_FIGURE_KINDS = frozenset({"visual", "figure", "figure-text"})
_IMAGE_TOKEN = re.compile(r"\[\[(IMAGE|GRAPHIC-DROPPED|FIGURE)\b", re.IGNORECASE)


# ----------------------------------------------------------------------------- bounded DB reads

_TIMEOUT = "30s"
_BATCH = 200


def _batched(seq: Sequence[str], n: int = _BATCH) -> Iterable[list[str]]:
    for i in range(0, len(seq), n):
        yield list(seq[i : i + n])


class SurgeDb:
    """BOUNDED reads on ``km_surge`` (OI-201): `SET LOCAL statement_timeout`, every query keyed
    by a batched primary key or an indexed column, never a scan of a vector column, never `km`."""

    def __init__(self, dsn: str) -> None:
        from sqlalchemy import create_engine

        from km.common.db import _to_sqlalchemy_url

        name = dsn.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
        if name in {"km", "km_e2e"}:
            raise SystemExit(f"REFUSED: analysis2 never reads `{name}` (lane F rule).")
        self.dsn = dsn
        self.database = name
        self._engine = create_engine(
            _to_sqlalchemy_url(dsn),
            connect_args={"options": "-csearch_path=km,public"},
            pool_pre_ping=True,
        )

    def _rows(self, sql: str, params: dict[str, Any]) -> list[Any]:
        from sqlalchemy import text as sa_text

        with self._engine.connect() as conn, conn.begin():
            conn.execute(sa_text(f"SET LOCAL statement_timeout = '{_TIMEOUT}'"))
            return list(conn.execute(sa_text(sql), params))

    def assert_database(self) -> str:
        (row,) = self._rows("SELECT current_database() AS db", {})
        if row.db in {"km", "km_e2e"}:
            raise SystemExit(f"REFUSED: connected to `{row.db}`.")
        return str(row.db)

    def trace_summaries(self, trace_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Per-trace SIZES computed server-side — the jsonb payloads never cross the wire."""
        out: dict[str, dict[str, Any]] = {}
        sql = (
            "SELECT t.trace_id::text AS trace_id,"
            " (SELECT jsonb_object_agg(k, jsonb_array_length(v))"
            "    FROM jsonb_each(t.stages->'arms') AS a(k, v)) AS arm_sizes,"
            " jsonb_array_length(t.stages->'fusion') AS fusion_n,"
            " jsonb_array_length(t.stages->'rerank') AS rerank_n,"
            " t.stages->'cutoff' AS cutoff,"
            " t.stages->'selection'->'ceiling' AS selection_ceiling,"
            " t.stages->>'ef_search' AS ef_search,"
            " t.stages->>'iterative_scan' AS iterative_scan,"
            " t.router->>'path' AS path,"
            " t.router->>'classified_mode' AS classified_mode,"
            " (t.router ? 'degraded') AS degraded"
            " FROM km.retrieval_traces t"
            " WHERE t.trace_id = ANY(CAST(:ids AS uuid[]))"
        )
        for batch in _batched(list(trace_ids)):
            for row in self._rows(sql, {"ids": batch}):
                summary: dict[str, Any] = {
                    "arm_sizes": row.arm_sizes or {},
                    "fusion_n": row.fusion_n,
                    "rerank_n": row.rerank_n,
                    "cutoff": row.cutoff or {},
                    "ef_search": row.ef_search,
                    "iterative_scan": row.iterative_scan,
                    "path": row.path,
                    "classified_mode": row.classified_mode,
                    "router_degraded": bool(row.degraded),
                }
                # Session 112 lane KT: a document-first trace's ceiling (absent key == lever off / pre-row-4).
                if row.selection_ceiling is not None:
                    summary["selection_ceiling"] = int(row.selection_ceiling)
                out[row.trace_id] = summary
        return out

    def trace_stages(self, trace_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """FULL stages for a SMALL, named set of traces (item 1's ten answerable items)."""
        if len(trace_ids) > 60:
            raise SystemExit("REFUSED: full-stage reads are bounded to 60 traces (OI-201).")
        out: dict[str, dict[str, Any]] = {}
        sql = (
            "SELECT trace_id::text AS trace_id, stages, router"
            " FROM km.retrieval_traces WHERE trace_id = ANY(CAST(:ids AS uuid[]))"
        )
        for row in self._rows(sql, {"ids": list(trace_ids)}):
            out[row.trace_id] = {"stages": row.stages, "router": row.router}
        return out

    def chunk_identity(self, chunk_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """chunk_id -> (doc sha256, char span, kind). PK-bounded, batched, no vector column."""
        out: dict[str, dict[str, Any]] = {}
        sql = (
            "SELECT c.chunk_id::text AS chunk_id, d.sha256, d.source_type::text AS source_type,"
            " c.char_start, c.char_end, c.kind::text AS kind"
            " FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
            " WHERE c.chunk_id = ANY(CAST(:ids AS uuid[]))"
        )
        for batch in _batched(list(chunk_ids)):
            for row in self._rows(sql, {"ids": batch}):
                out[row.chunk_id] = {
                    "sha256": row.sha256,
                    "source_type": row.source_type,
                    "char_start": row.char_start,
                    "char_end": row.char_end,
                    "kind": row.kind,
                }
        return out

    def document_provenance(self, shas: Sequence[str]) -> dict[str, dict[str, Any]]:
        """The OCR-provenance census row per evidence document — only the keys asked for."""
        out: dict[str, dict[str, Any]] = {}
        sql = (
            "SELECT d.sha256, d.doc_id::text AS doc_id, d.source_type::text AS source_type,"
            " d.language, d.status::text AS status, d.quarantine_code, d.page_count,"
            " (d.meta ? 'typography_ocr') AS typography_ocr,"
            " (d.meta ? 'ocr_abstention') AS ocr_abstention,"
            " (d.meta ? 'ocr_runaway') AS ocr_runaway,"
            " (d.meta ? 'ocr_near_blank') AS ocr_near_blank,"
            " COALESCE((d.meta->>'graphics_dropped_n')::int, 0) AS graphics_dropped_n,"
            " (SELECT count(*) FROM km.jobs j"
            "   WHERE j.doc_id = d.doc_id AND j.stage = 'ocr') AS ocr_jobs,"
            " (SELECT count(*) FROM km.doc_regions r"
            "   WHERE r.doc_id = d.doc_id AND r.status = 'quarantined') AS quarantined_regions,"
            " (SELECT array_agg(DISTINCT r.quarantine_code) FROM km.doc_regions r"
            "   WHERE r.doc_id = d.doc_id) AS region_codes"
            " FROM km.documents d WHERE d.sha256 = ANY(:shas)"
        )
        for batch in _batched(list(shas)):
            for row in self._rows(sql, {"shas": batch}):
                out[row.sha256] = {
                    "doc_id": row.doc_id,
                    "source_type": row.source_type,
                    "language": row.language,
                    "status": row.status,
                    "quarantine_code": row.quarantine_code,
                    "page_count": row.page_count,
                    "typography_ocr": bool(row.typography_ocr),
                    "ocr_abstention": bool(row.ocr_abstention),
                    "ocr_runaway": bool(row.ocr_runaway),
                    "ocr_near_blank": bool(row.ocr_near_blank),
                    "graphics_dropped_n": int(row.graphics_dropped_n or 0),
                    "ocr_jobs": int(row.ocr_jobs or 0),
                    "quarantined_regions": int(row.quarantined_regions or 0),
                    "region_codes": sorted(c for c in (row.region_codes or []) if c),
                }
        return out

    def universe(self) -> dict[str, int]:
        """The per-arm eligible universe the invariant asserts against (OI-371)."""
        from sqlalchemy import text as sa_text

        from km.retrieval.hybrid import retrievable_universe

        with self._engine.connect() as conn, conn.begin():
            conn.execute(sa_text(f"SET LOCAL statement_timeout = '{_TIMEOUT}'"))
            out = dict(retrievable_universe(conn))
            # NOTE-2: the ELIGIBLE universe is what the invariant asserts against, but what the
            # HNSW index scans is every embedded row. The ineligible share is the quantity that
            # decides whether `max_scan_tuples` can bind under `strict_order`.
            row = conn.execute(
                sa_text(
                    "SELECT count(*) FILTER (WHERE embedding IS NOT NULL) AS text_rows,"
                    "       count(*) FILTER (WHERE embedding_v IS NOT NULL) AS visual_rows"
                    "  FROM km.chunks"
                )
            ).one()
            out["indexed_text_rows"] = int(row.text_rows)
            out["indexed_visual_rows"] = int(row.visual_rows)
            out["ineligible_text_rows"] = int(row.text_rows) - out["dense_text"]
            out["ineligible_visual_rows"] = int(row.visual_rows) - out["dense_visual"]
        return out


# ----------------------------------------------------------------------------- the sections


def _class_map(run: Run, items: dict[str, SurgeItem]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for uid, item in items.items():
        check = run.checks.get(uid)
        grade = run.grades.get(uid)
        record = run.records.get(uid)
        if record is None:
            continue
        leg_error = record.error if getattr(record, "error", None) else None
        classes, _subs = classes_for_item(
            item,
            check,
            grade,
            leg_error=leg_error if isinstance(leg_error, dict) else None,
        )
        out[uid] = classes
    return out


def _evidence_shas(item: SurgeItem) -> set[str]:
    shas: set[str] = set()
    for ev in item.evidence:
        shas.add(ev.doc_sha256)
        shas.update(ev.alternate_doc_sha256 or [])
    return shas


def _overlaps(a0: int | None, a1: int | None, b0: int, b1: int) -> bool:
    if a0 is None or a1 is None:
        return False
    return a0 < b1 and b0 < a1


def zero_chunk_section(
    records: dict[str, SurgeAnswerRecord],
    repeat_records: dict[str, SurgeAnswerRecord],
    items: dict[str, SurgeItem],
    classes_a: dict[str, list[str]],
    classes_b: dict[str, list[str]],
    db: SurgeDb | None,
) -> dict[str, Any]:
    """Item 1 — the items whose composer context carried NO chunk block."""
    zero: list[str] = []
    for uid, rec in records.items():
        if not any(c.kind == "chunk" for c in rec.citations):
            zero.append(uid)
    zero.sort()
    answerable = [u for u in zero if items[u].answerable]
    rows: list[dict[str, Any]] = []
    trace_ids = [records[u].trace_id for u in answerable if records[u].trace_id]
    stages = db.trace_stages(trace_ids) if db and trace_ids else {}
    # chunk identity for every fused-pool chunk of those traces, in one batched read
    all_chunk_ids: set[str] = set()
    for payload in stages.values():
        for f in payload["stages"].get("fusion") or []:
            all_chunk_ids.add(str(f.get("chunk_id")))
    identity = db.chunk_identity(sorted(all_chunk_ids)) if db and all_chunk_ids else {}
    for uid in answerable:
        rec = records[uid]
        item = items[uid]
        payload = stages.get(rec.trace_id or "")
        row: dict[str, Any] = {
            "unit_id": uid,
            "language": item.language,
            "multi_doc": item.multi_doc,
            "evidence_strata": item.evidence_strata,
            "visual": item.visual,
            "source_types": sorted({ev.source_type for ev in item.evidence}),
            "status": rec.status,
            "page_blocks": sum(1 for c in rec.citations if c.kind == "page"),
            "classes_run1": classes_a.get(uid, []),
            "classes_repeat": classes_b.get(uid, []),
            "trace_id": rec.trace_id,
        }
        if payload is None:
            row["trace"] = None
            rows.append(row)
            continue
        st = payload["stages"]
        row["route_mode"] = {
            "path": (payload["router"] or {}).get("path"),
            "classified_mode": (payload["router"] or {}).get("classified_mode"),
            "router_degraded": "degraded" in (payload["router"] or {}),
        }
        row["trace"] = fusion_reading(st)
        ev_shas = _evidence_shas(item)
        ev_spans = [(ev.doc_sha256, ev.char_start, ev.char_end) for ev in item.evidence]
        doc_chunks = {
            cid
            for cid, ident in identity.items()
            if ident["sha256"] in ev_shas
            and cid in {str(f.get("chunk_id")) for f in (st.get("fusion") or [])}
        }
        span_chunks = {
            cid
            for cid in doc_chunks
            if any(
                identity[cid]["sha256"] == sha
                and _overlaps(identity[cid]["char_start"], identity[cid]["char_end"], s, e)
                for sha, s, e in ev_spans
            )
        }
        row["evidence_doc_chunk_in_pool"] = evidence_pool_verdict(st, evidence_chunk_ids=doc_chunks)
        row["evidence_span_chunk_in_pool"] = evidence_pool_verdict(
            st, evidence_chunk_ids=span_chunks
        )
        rows.append(row)
    zero_repeat = sorted(
        uid
        for uid, rec in repeat_records.items()
        if not any(c.kind == "chunk" for c in rec.citations)
    )
    return {
        "n_zero_chunk_items": len(zero),
        "repeat_control": {
            "n_zero_chunk_items": len(zero_repeat),
            "n_answerable": sum(1 for u in zero_repeat if items[u].answerable),
            "unit_ids": zero_repeat,
            "n_in_both_runs": len(set(zero) & set(zero_repeat)),
        },
        "n_answerable": len(answerable),
        "n_unanswerable": len(zero) - len(answerable),
        "unit_ids": zero,
        "answerable_unit_ids": answerable,
        "class_multiset_run1": dict(Counter(c for u in zero for c in classes_a.get(u, []))),
        "class_multiset_repeat": dict(Counter(c for u in zero for c in classes_b.get(u, []))),
        "mechanism_counts": dict(
            Counter(
                r["evidence_doc_chunk_in_pool"]["mechanism"]
                for r in rows
                if r.get("evidence_doc_chunk_in_pool")
            )
        ),
        "rows": rows,
    }


def ocr_provenance_section(
    items: dict[str, SurgeItem],
    classes_a: dict[str, list[str]],
    classes_b: dict[str, list[str]],
    db: SurgeDb | None,
) -> dict[str, Any]:
    """Item 2 — OCR provenance of the evidence documents of the retrieval-shaped misses."""
    miss_classes = {"retrieval_miss", "wrong_evidence"}

    def split(cmap: dict[str, list[str]]) -> tuple[set[str], set[str]]:
        misses = {u for u, cs in cmap.items() if items[u].answerable and miss_classes & set(cs)}
        hits = {u for u, cs in cmap.items() if items[u].answerable and not (miss_classes & set(cs))}
        return misses, hits

    miss_a, hit_a = split(classes_a)
    miss_b, hit_b = split(classes_b)
    all_shas = sorted({s for u in items for s in _evidence_shas(items[u])})
    prov = db.document_provenance(all_shas) if db else {}

    def census(units: set[str]) -> dict[str, Any]:
        shas = {s for u in units for s in _evidence_shas(items[u])}
        known = [prov[s] for s in shas if s in prov]
        ocr_docs = [p for p in known if p["ocr_jobs"] > 0]
        unit_with_ocr = 0
        unit_with_quarantined_region = 0
        for u in units:
            ps = [prov[s] for s in _evidence_shas(items[u]) if s in prov]
            if any(p["ocr_jobs"] > 0 for p in ps):
                unit_with_ocr += 1
            if any(p["quarantined_regions"] > 0 for p in ps):
                unit_with_quarantined_region += 1
        return {
            "n_units": len(units),
            "n_evidence_docs": len(shas),
            "n_evidence_docs_resolved": len(known),
            "n_ocr_derived_docs": len(ocr_docs),
            "rate_ocr_derived_docs": (round(len(ocr_docs) / len(known), 4) if known else None),
            "n_units_with_an_ocr_derived_evidence_doc": unit_with_ocr,
            "rate_units_with_an_ocr_derived_evidence_doc": (
                round(unit_with_ocr / len(units), 4) if units else None
            ),
            "n_units_with_a_quarantined_evidence_region": unit_with_quarantined_region,
            "n_docs_typography_ocr": sum(1 for p in known if p["typography_ocr"]),
            "n_docs_ocr_runaway": sum(1 for p in known if p["ocr_runaway"]),
            "n_docs_ocr_abstention": sum(1 for p in known if p["ocr_abstention"]),
            "n_docs_ocr_near_blank": sum(1 for p in known if p["ocr_near_blank"]),
            "region_codes": dict(Counter(c for p in known for c in p["region_codes"])),
            "source_types": dict(Counter(p["source_type"] for p in known)),
        }

    return {
        "db_read": db is not None,
        "run1": {"misses": census(miss_a), "hits": census(hit_a)},
        "repeat_control": {"misses": census(miss_b), "hits": census(hit_b)},
        "n_docs_resolved": len(prov),
        "n_docs_requested": len(all_shas),
    }


def oi370_section(
    run: Run,
    repeat: Run | None,
    items: dict[str, SurgeItem],
    classes_a: dict[str, list[str]],
    classes_b: dict[str, list[str]],
    toml_path: Path,
    observed_keep_top: dict[int, int] | None = None,
    observed_page_blocks_max: int | None = None,
    observed_document_first_ceiling: dict[int, int] | None = None,
) -> dict[str, Any]:
    """Item 3 — the rejected-sentence census over the ``citation_strip`` items."""

    def census(r: Run, cmap: dict[str, list[str]]) -> dict[str, Any]:
        units = sorted(u for u, cs in cmap.items() if "citation_strip" in cs)
        sentences: list[dict[str, Any]] = []
        sub = Counter()
        per_item_counts = Counter()
        attempts = Counter()
        statuses = Counter()
        cites = []
        all_attempt_total = 0
        truncated_attempts = 0
        for uid in units:
            rec = r.records.get(uid)
            if rec is None:
                continue
            pc = rec.post_check or {}
            lang = items[uid].language
            statuses[rec.status] += 1
            attempts[int(pc.get("attempts") or 0)] += 1
            cites.append(len(rec.citations))
            check = r.checks.get(uid)
            if check is not None:
                for klass in check.post_check_classes:
                    sub[klass] += 1
            final = list(pc.get("uncited_sentences") or [])
            per_item_counts[len(final)] += 1
            for s in final:
                sentences.append(
                    {
                        "unit_id": uid,
                        "language": lang,
                        "answerable": items[uid].answerable,
                        "attempt": "final",
                        "kind": strip_kind(s, lang),
                        "chars": len(s),
                        "sentence": s,
                    }
                )
            # OI-212 BOUNDS `attempt_details[*].uncited_sentences` (the list is truncated and the
            # delivered attempt's list IS `post_check.uncited_sentences`), so the all-attempts
            # figure is taken from the DECLARED totals only and never from the bounded lists —
            # summing them would double-count the delivered sentences (Fable MINOR-2).
            for det in pc.get("attempt_details") or []:
                all_attempt_total += int(det.get("uncited_sentences_total") or 0)
                if det.get("uncited_sentences_truncated"):
                    truncated_attempts += 1
        final_only = [s for s in sentences if s["attempt"] == "final"]
        return {
            "n_items": len(units),
            "unit_ids": units,
            "sub_class_counts": dict(sub),
            "status_counts": dict(statuses),
            "attempts_counts": {str(k): v for k, v in sorted(attempts.items())},
            "final_stripped_sentences": len(final_only),
            "kind_counts_final": dict(Counter(s["kind"] for s in final_only)),
            "all_attempts": {
                "n_uncited_sentences_declared_total": all_attempt_total,
                "n_attempt_rows_truncated": truncated_attempts,
                "note": (
                    "summed from attempt_details[*].uncited_sentences_total (the DECLARED "
                    "pre-bounding count, OI-212); the sentence TEXTS are only kept for the "
                    "delivered answer, so no kind histogram is taken over all attempts"
                ),
            },
            "kind_by_language_final": {
                lang: dict(Counter(s["kind"] for s in final_only if s["language"] == lang))
                for lang in sorted({s["language"] for s in final_only})
            },
            "answerable_split_final": dict(
                Counter("answerable" if s["answerable"] else "unanswerable" for s in final_only)
            ),
            "sentences_per_item_final": {str(k): v for k, v in sorted(per_item_counts.items())},
            "citation_counts": citation_counts(cites, observed_document_first_ceiling),
            "sentences": sentences,
        }

    out: dict[str, Any] = {
        "cap_assertion": read_cap_from_toml(
            toml_path,
            observed_keep_top=observed_keep_top,
            observed_page_blocks_max=observed_page_blocks_max,
            observed_document_first_ceiling=observed_document_first_ceiling,
        ),
        "run1": census(run, classes_a),
    }
    if repeat is not None:
        out["repeat_control"] = census(repeat, classes_b)
    return out


def oi371_section(
    run_summaries: dict[str, dict[str, Any]],
    pilot_summaries: dict[str, dict[str, Any]],
    n_run_trace_ids: int,
    n_pilot_trace_ids: int,
    error_classes: dict[str, dict[str, int]],
    log_paths: Sequence[Path],
    toml_path: Path,
    db: SurgeDb | None,
) -> dict[str, Any]:
    """Item 4 — arm sizes against ``min(top_k, universe)`` plus the invariant-error reading.

    **The invariant reading is taken from the RECORDS, not the logs** (Fable MINOR-3): the driver
    runs ``run_ask`` in-process and a raised ``RetrievalInvariantError`` lands as the record's
    ``error.class`` in ``raw.jsonl``; the ``*.log`` files carry INFO lines and would not show it.
    The log grep is kept as a secondary sweep and labelled one. The PRIMARY evidence that the
    invariant never fired is the arm-size census itself (every dense arm at ``min(top_k,
    universe)`` on every trace).
    """
    invariant_hits: list[dict[str, Any]] = []
    for path in log_paths:
        if not path.exists():
            continue
        for i, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            if "RetrievalInvariantError" in line:
                invariant_hits.append({"file": str(path), "line": i, "text": line[:400]})
    cfg = read_retrieval_config(toml_path)
    top_k = {
        "dense_text": cfg["dense_top_k_text"],
        "dense_visual": cfg["dense_top_k_visual"],
        "fts": cfg["fts_top_k"],
    }
    out: dict[str, Any] = {
        "record_error_classes": error_classes,
        "n_retrieval_invariant_error_records": {
            leg: counts.get("RetrievalInvariantError", 0) for leg, counts in error_classes.items()
        },
        "invariant_error_occurrences_in_logs": len(invariant_hits),
        "invariant_error_hits_in_logs": invariant_hits[:50],
        "logs_scanned_secondary": [str(path) for path in log_paths if path.exists()],
        "configured_top_k_from_km_toml": top_k,
        "hnsw_max_scan_tuples_default": 20000,
        "primary_evidence": (
            "the arm-size census below (a raise would have replaced the answer record with an "
            "error row; n_retrieval_invariant_error_records is that count)"
        ),
    }
    if db is None:
        out["traces"] = "skipped (--no-db)"
        return out
    universe = db.universe()
    out["universe"] = universe
    out["expected_min_top_k_universe"] = {
        "dense_text": min(top_k["dense_text"] or 0, universe["dense_text"]),
        "dense_visual": min(top_k["dense_visual"] or 0, universe["dense_visual"]),
    }
    for label, summaries, n_ids in (
        ("run1", run_summaries, n_run_trace_ids),
        ("pilot", pilot_summaries, n_pilot_trace_ids),
    ):
        sizes: dict[str, Counter] = defaultdict(Counter)
        ef = Counter()
        scan = Counter()
        keep_top: Counter = Counter()
        ceilings: Counter = Counter()
        degraded = 0
        for summary in summaries.values():
            for arm, n in (summary["arm_sizes"] or {}).items():
                sizes[arm][int(n)] += 1
            ef[str(summary["ef_search"])] += 1
            scan[str(summary["iterative_scan"])] += 1
            if summary.get("selection_ceiling") is not None:
                ceilings[int(summary["selection_ceiling"])] += 1
            else:
                kt = (summary["cutoff"] or {}).get("keep_top")
                if kt is not None:
                    keep_top[int(kt)] += 1
            degraded += 1 if summary["router_degraded"] else 0
        out[label] = {
            "n_trace_ids_in_log": n_ids,
            "n_traces_read": len(summaries),
            "arm_size_histogram": {
                a: {str(k): v for k, v in sorted(c.items())} for a, c in sizes.items()
            },
            "arm_size_min": {a: min(c) for a, c in sizes.items()},
            "arm_size_max": {a: max(c) for a, c in sizes.items()},
            "short_of_expected": {
                arm: sum(
                    n
                    for size, n in sizes[arm].items()
                    if size < out["expected_min_top_k_universe"][arm]
                )
                for arm in ("dense_text", "dense_visual")
                if arm in sizes
            },
            "keep_top_histogram": {str(k): v for k, v in sorted(keep_top.items())},
            "ef_search": dict(ef),
            "iterative_scan": dict(scan),
            "router_degraded_traces": degraded,
        }
        if ceilings:
            out[label]["document_first_ceiling_histogram"] = {
                str(k): v for k, v in sorted(ceilings.items())
            }
    return out


def _trigger_candidates(
    records: dict[str, SurgeAnswerRecord],
    checks: dict[str, CiteCheck],
    items: dict[str, SurgeItem],
    classes: dict[str, list[str]],
    prov: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """The CANDIDATE sets the three deferred rows are read against — all computed.

    This function COMPUTES sets; it reaches no verdict. The verdicts live in
    :data:`MANUAL_TRIGGER_READINGS` and are item-by-item readings by a human (Fable MAJOR-2).
    """
    failure_classes = {"retrieval_miss", "wrong_evidence", "hallucination", "incomplete"}
    failing = {u for u, cs in classes.items() if failure_classes & set(cs)}

    fig_offered_units: list[str] = []
    fig_evidence_units: list[str] = []
    fig_abutting_units: list[dict[str, Any]] = []
    fig_really_cited_units: list[str] = []
    for uid in sorted(failing):
        rec = records[uid]
        item = items[uid]
        # ``record.citations`` is the block list the composer was SHOWN (census §0), so these
        # are OFFERED blocks; what the answer actually referenced is ``citecheck.cited_ids``.
        fig_cites = [c for c in rec.citations if (c.chunk_kind or "") in _FIGURE_KINDS]
        cited_ids = set(checks[uid].cited_ids) if uid in checks else set()
        if fig_cites:
            fig_offered_units.append(uid)
        if any(c.cite_id in cited_ids for c in fig_cites):
            fig_really_cited_units.append(uid)
        if item.visual or any((ev.chunk_kind or "") in _FIGURE_KINDS for ev in item.evidence):
            fig_evidence_units.append(uid)
        gaps: list[int] = []
        for c in fig_cites:
            for ev in item.evidence:
                if c.doc_sha256 != ev.doc_sha256:
                    continue
                if c.char_start is None or c.char_end is None:
                    continue
                if _overlaps(c.char_start, c.char_end, ev.char_start, ev.char_end):
                    gaps.append(0)
                else:
                    gaps.append(
                        min(abs(c.char_start - ev.char_end), abs(ev.char_start - c.char_end))
                    )
        if gaps:
            fig_abutting_units.append(
                {"unit_id": uid, "min_gap_chars": min(gaps), "classes": classes.get(uid, [])}
            )

    img_units: list[str] = []
    for uid in sorted(failing):
        for ev in items[uid].evidence:
            if ev.source_type == "html" and _IMAGE_TOKEN.search(ev.quote or ""):
                img_units.append(uid)
                break
    html_failing_docs: set[str] = set()
    for uid in failing:
        for ev in items[uid].evidence:
            if ev.source_type == "html":
                html_failing_docs.add(ev.doc_sha256)
    html_docs_with_drops = sorted(
        s for s, prow in prov.items() if s in html_failing_docs and prow["graphics_dropped_n"] > 0
    )
    return {
        "n_failing_items": len(failing),
        "failing_unit_ids": sorted(failing),
        "oi254": {
            "n_failing_items_OFFERED_a_figure_derived_block": len(fig_offered_units),
            "unit_ids_offered_a_figure_derived_block": fig_offered_units,
            "n_failing_items_that_actually_CITED_a_figure_block": len(fig_really_cited_units),
            "unit_ids_that_cited_a_figure_block": fig_really_cited_units,
            "n_failing_items_with_figure_or_visual_authored_evidence": len(fig_evidence_units),
            "unit_ids_with_figure_or_visual_authored_evidence": fig_evidence_units[:50],
            "n_failing_items_with_an_OFFERED_figure_block_on_an_evidence_document": len(
                fig_abutting_units
            ),
            "min_gap_chars_offered_figure_block_to_authored_span": sorted(
                r["min_gap_chars"] for r in fig_abutting_units
            ),
            "n_within_2k_chars": sum(1 for r in fig_abutting_units if r["min_gap_chars"] < 2000),
            "abutting_rows": fig_abutting_units,
            "classes_of_abutting_rows": dict(
                Counter(c for r in fig_abutting_units for c in r["classes"])
            ),
        },
        "oi47": {
            "n_failing_items_whose_html_evidence_quote_is_an_image_token": len(img_units),
            "unit_ids": img_units,
            "n_html_evidence_docs_of_failing_items": len(html_failing_docs),
            "n_those_docs_carrying_graphics_dropped": len(html_docs_with_drops),
        },
    }


def deferred_trigger_section(
    records: dict[str, SurgeAnswerRecord],
    checks: dict[str, CiteCheck],
    repeat_records: dict[str, SurgeAnswerRecord],
    repeat_checks: dict[str, CiteCheck],
    items: dict[str, SurgeItem],
    classes_a: dict[str, list[str]],
    classes_b: dict[str, list[str]],
    toml_path: Path,
    db: SurgeDb | None,
) -> dict[str, Any]:
    """Item 5 — OI-207 / OI-254 / OI-47 checked EXPLICITLY against the run-1 census.

    **The verdicts in this section are HUMAN readings, not computations** (Fable MAJOR-2). The
    script computes the CANDIDATE sets (the failing set, the figure-block sets, the image-token
    set) for run 1 AND for the repeat control; each row then carries a ``manual_reading``
    sub-object naming the reader, the unit ids read one by one, and the basis. No key of this
    section is a machine verdict, and nothing here can "fire" on its own.
    """
    toml = toml_path.read_text(encoding="utf-8")

    def flag(name: str) -> str | None:
        m = re.search(rf"^\s*{name}\s*=\s*(\w+)", toml, re.MULTILINE)
        return m.group(1) if m else None

    scope_flags = {
        "extraction.scope_vocabulary_enforced": flag("scope_vocabulary_enforced"),
        "extraction.scope_vote_enabled": flag("scope_vote_enabled"),
    }
    scope_dark = all(v == "false" for v in scope_flags.values())

    html_shas = sorted(
        {ev.doc_sha256 for uid in items for ev in items[uid].evidence if ev.source_type == "html"}
    )
    prov = db.document_provenance(html_shas) if db else {}
    cand_a = _trigger_candidates(records, checks, items, classes_a, prov)
    cand_b = (
        _trigger_candidates(repeat_records, repeat_checks, items, classes_b, prov)
        if repeat_records
        else None
    )

    rows: list[dict[str, Any]] = []
    for base in DEFERRED_TRIGGERS:
        row = dict(base)
        manual = dict(MANUAL_TRIGGER_READINGS[base["item_id"]])
        if base["item_id"] == "OI-207":
            row["candidates_run1"] = {
                "scope_flags_in_km_toml": scope_flags,
                "canonicalize_scope_dark": scope_dark,
                "n_failing_items": cand_a["n_failing_items"],
            }
            row["candidates_repeat_control"] = (
                {"n_failing_items": cand_b["n_failing_items"]} if cand_b else None
            )
        elif base["item_id"] == "OI-254":
            row["candidates_run1"] = {
                "n_failing_items": cand_a["n_failing_items"],
                **cand_a["oi254"],
            }
            row["candidates_repeat_control"] = (
                {
                    "n_failing_items": cand_b["n_failing_items"],
                    **{k: v for k, v in cand_b["oi254"].items() if k.startswith("n_")},
                }
                if cand_b
                else None
            )
        else:
            row["candidates_run1"] = {
                "n_failing_items": cand_a["n_failing_items"],
                "db_read": db is not None,
                **cand_a["oi47"],
            }
            row["candidates_repeat_control"] = (
                {
                    "n_failing_items": cand_b["n_failing_items"],
                    **{k: v for k, v in cand_b["oi47"].items() if k.startswith("n_")},
                }
                if cand_b
                else None
            )
            manual["examined_unit_ids"] = list(cand_a["oi47"]["unit_ids"])
        row["manual_reading"] = manual
        rows.append(row)
    return {
        "rows": rows,
        "n_failing_items": cand_a["n_failing_items"],
        "n_failing_items_repeat_control": cand_b["n_failing_items"] if cand_b else None,
        "verdict_provenance": (
            "Every verdict in this section is a HUMAN item-by-item reading (see each row's "
            "manual_reading). The script computes candidate SETS only and reaches no verdict."
        ),
    }


def true_miss_section(
    records: dict[str, SurgeAnswerRecord],
    repeat_records: dict[str, SurgeAnswerRecord],
    items: dict[str, SurgeItem],
    classes_a: dict[str, list[str]],
    classes_b: dict[str, list[str]],
    db: SurgeDb | None = None,
) -> dict[str, Any]:
    """Item 6 — the ``retrieval_miss`` items where NOTHING from an evidence document reached
    the composer's context, profiled, with the evidence-chunk position reading."""

    def profile(cmap: dict[str, list[str]], recs: dict[str, SurgeAnswerRecord]) -> dict[str, Any]:
        misses = sorted(u for u, cs in cmap.items() if "retrieval_miss" in cs)
        true_miss: list[str] = []
        in_context: list[str] = []
        positions: list[dict[str, Any]] = []
        for uid in misses:
            rec = recs.get(uid)
            if rec is None:
                continue
            ev_shas = _evidence_shas(items[uid])
            chunk_blocks = [c for c in rec.citations if c.kind == "chunk"]
            hit_positions = [
                i for i, c in enumerate(chunk_blocks, start=1) if c.doc_sha256 in ev_shas
            ]
            if hit_positions:
                in_context.append(uid)
                positions.append(
                    {
                        "unit_id": uid,
                        "first_evidence_doc_chunk_rank": hit_positions[0],
                        "n_chunk_blocks": len(chunk_blocks),
                        "normalised": round(
                            (hit_positions[0] - 1) / max(1, len(chunk_blocks) - 1), 4
                        )
                        if len(chunk_blocks) > 1
                        else 0.0,
                    }
                )
            else:
                true_miss.append(uid)

        def cut(key) -> dict[str, int]:
            return dict(Counter(key(items[u]) for u in true_miss))

        return {
            "n_retrieval_miss": len(misses),
            "n_true_miss": len(true_miss),
            "n_evidence_doc_in_context": len(in_context),
            "true_miss_unit_ids": true_miss,
            "by_language": cut(lambda it: it.language),
            "by_evidence_strata": cut(lambda it: it.evidence_strata),
            "by_source_type": dict(
                Counter(
                    st
                    for u in true_miss
                    for st in sorted({e.source_type for e in items[u].evidence})
                )
            ),
            "by_multi_doc": cut(lambda it: "multi" if it.multi_doc else "single"),
            "by_visual": cut(lambda it: "visual" if it.visual else "text"),
            "by_status": dict(Counter(recs[u].status for u in true_miss if u in recs)),
            "chunk_blocks_offered_on_true_miss": dict(
                Counter(
                    sum(1 for c in recs[u].citations if c.kind == "chunk")
                    for u in true_miss
                    if u in recs
                )
            ),
            "position_reading_on_in_context_misses": {
                "n": len(positions),
                "mean_first_rank": (
                    round(
                        sum(p["first_evidence_doc_chunk_rank"] for p in positions) / len(positions),
                        3,
                    )
                    if positions
                    else None
                ),
                "mean_normalised": (
                    round(sum(p["normalised"] for p in positions) / len(positions), 4)
                    if positions
                    else None
                ),
                "rows": positions,
            },
        }

    out: dict[str, Any] = {"run1": profile(classes_a, records)}
    if repeat_records:
        out["repeat_control"] = profile(classes_b, repeat_records)
        core = sorted(
            set(out["run1"]["true_miss_unit_ids"])
            & set(out["repeat_control"]["true_miss_unit_ids"])
        )
        out["stable_core"] = {
            "n_true_miss_in_both_runs": len(core),
            "unit_ids": core,
            "run1_only": sorted(
                set(out["run1"]["true_miss_unit_ids"])
                - set(out["repeat_control"]["true_miss_unit_ids"])
            ),
            "repeat_only": sorted(
                set(out["repeat_control"]["true_miss_unit_ids"])
                - set(out["run1"]["true_miss_unit_ids"])
            ),
        }
    if db is not None:
        out["fused_pool_position_on_true_miss"] = _true_miss_pool_positions(
            out["run1"]["true_miss_unit_ids"], records, items, db
        )
    return out


def _true_miss_pool_positions(
    unit_ids: Sequence[str],
    records: dict[str, SurgeAnswerRecord],
    items: dict[str, SurgeItem],
    db: SurgeDb,
) -> dict[str, Any]:
    """NOTE-4: the FUSED-POOL position of an evidence-document chunk on every true miss.

    Item 6's block-list rank only exists for a miss whose evidence document reached the context;
    a true miss by definition has none. The same bounded ``trace_stages`` read §1 uses gives the
    reading one layer earlier — where in the fused pool (if anywhere) the evidence document sat.
    """
    trace_ids = [records[u].trace_id for u in unit_ids if records.get(u) and records[u].trace_id]
    if not trace_ids:
        return {"n_units": 0, "rows": []}
    if len(trace_ids) > 60:  # the OI-201 bound on full-stage reads
        return {
            "n_units": len(trace_ids),
            "rows": [],
            "skipped": "more than 60 true misses — full-stage reads are bounded to 60 (OI-201)",
        }
    stages = db.trace_stages([t for t in trace_ids if t])
    all_chunk_ids: set[str] = set()
    for payload in stages.values():
        for f in payload["stages"].get("fusion") or []:
            all_chunk_ids.add(str(f.get("chunk_id")))
    identity = db.chunk_identity(sorted(all_chunk_ids)) if all_chunk_ids else {}
    rows: list[dict[str, Any]] = []
    for uid in unit_ids:
        rec = records.get(uid)
        payload = stages.get((rec.trace_id or "") if rec else "")
        if rec is None or payload is None:
            rows.append({"unit_id": uid, "trace": None})
            continue
        st = payload["stages"]
        ev_shas = _evidence_shas(items[uid])
        fusion_ids = {str(f.get("chunk_id")) for f in (st.get("fusion") or [])}
        doc_chunks = {cid for cid in fusion_ids if identity.get(cid, {}).get("sha256") in ev_shas}
        verdict = evidence_pool_verdict(st, evidence_chunk_ids=doc_chunks)
        rows.append(
            {
                "unit_id": uid,
                "n_evidence_doc_chunks_in_fused_pool": len(doc_chunks),
                "fusion_rank": verdict["fusion_rank"],
                "mechanism": verdict["mechanism"],
                "fusion_n": len(fusion_ids),
            }
        )
    return {
        "n_units": len(rows),
        "mechanism_counts": dict(Counter(r["mechanism"] for r in rows if r.get("mechanism"))),
        "n_with_an_evidence_doc_chunk_in_the_fused_pool": sum(
            1 for r in rows if r.get("n_evidence_doc_chunks_in_fused_pool")
        ),
        "rows": rows,
    }


# --------------------------------------------------------------------------------- the CLI


def build(args: argparse.Namespace) -> dict[str, Any]:
    items = {r["id"]: SurgeItem.model_validate(r) for r in read_jsonl(args.pack)}
    run = Run(args.run_root, label="run1/grade")
    repeat = Run(args.repeat_root, label="run1/grade-repeat") if args.repeat_root else None
    classes_a = _class_map(run, items)
    classes_b = _class_map(repeat, items) if repeat else {}
    db = None if args.no_db else SurgeDb(args.dsn)
    database = db.assert_database() if db else None

    pilot_trace_ids: list[str] = []
    pilot_error_classes: Counter = Counter()
    pilot_logs: list[Path] = []
    if args.pilot_root:
        for raw in sorted(Path(args.pilot_root).glob("*/raw.jsonl")):
            for row in read_jsonl(raw):
                if row.get("kind") == "header":
                    continue
                if row.get("trace_id"):
                    pilot_trace_ids.append(str(row["trace_id"]))
                err = row.get("error")
                if isinstance(err, dict) and err.get("class"):
                    pilot_error_classes[str(err["class"])] += 1
        pilot_logs = sorted(Path(args.pilot_root).glob("*.log"))
    run_logs = sorted(Path(args.run_root).parent.glob("*.log"))
    run_trace_ids = [r.trace_id for r in run.records.values() if r.trace_id]

    # MINOR-3: a raised RetrievalInvariantError lands as the RECORD's error class, not in a log.
    error_classes: dict[str, dict[str, int]] = {
        "run1": dict(
            Counter(
                str(r.error["class"])
                for r in run.records.values()
                if r.error and r.error.get("class")
            )
        ),
        "pilot": dict(pilot_error_classes),
    }
    if repeat is not None:
        error_classes["run1_repeat"] = dict(
            Counter(
                str(r.error["class"])
                for r in repeat.records.values()
                if r.error and r.error.get("class")
            )
        )

    run_summaries = db.trace_summaries(run_trace_ids) if db else {}
    pilot_summaries = db.trace_summaries(pilot_trace_ids) if db else {}
    observed_keep_top, observed_ceiling = observed_cuts(run_summaries)
    observed_page_blocks_max = max(
        (sum(1 for c in rec.citations if c.kind == "page") for rec in run.records.values()),
        default=None,
    )

    out: dict[str, Any] = {
        "instrument": "surge (report-only, D-IMPL-278 decision 1) — counts only, no bar",
        "inputs": {
            "run_root": str(args.run_root),
            "repeat_root": str(args.repeat_root) if args.repeat_root else None,
            "pack": str(args.pack),
            "pack_sha256": run.header.get("pack_sha256"),
            "rubric_grader_sha": run.grader_sha(),
            "pilot_root": str(args.pilot_root) if args.pilot_root else None,
            "database": database,
            "km_toml": str(args.km_toml),
            "retrieval_config_read_back": read_retrieval_config(Path(args.km_toml)),
        },
        "item_1_zero_chunk_blocks": zero_chunk_section(
            run.records,
            repeat.records if repeat else {},
            items,
            classes_a,
            classes_b,
            db,
        ),
        "item_2_ocr_provenance": ocr_provenance_section(items, classes_a, classes_b, db),
        "item_3_oi370_strip_census": oi370_section(
            run,
            repeat,
            items,
            classes_a,
            classes_b,
            Path(args.km_toml),
            observed_keep_top=observed_keep_top,
            observed_page_blocks_max=observed_page_blocks_max,
            observed_document_first_ceiling=observed_ceiling,
        ),
        "item_4_oi371_arms": oi371_section(
            run_summaries,
            pilot_summaries,
            len(run_trace_ids),
            len(pilot_trace_ids),
            error_classes,
            [*run_logs, *pilot_logs],
            Path(args.km_toml),
            db,
        ),
        "item_5_deferred_triggers": deferred_trigger_section(
            run.records,
            run.checks,
            repeat.records if repeat else {},
            repeat.checks if repeat else {},
            items,
            classes_a,
            classes_b,
            Path(args.km_toml),
            db,
        ),
        "item_6_true_miss_profile": true_miss_section(
            run.records,
            repeat.records if repeat else {},
            items,
            classes_a,
            classes_b,
            db,
        ),
    }
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.analysis2",
        description="The owed analyses of surge run 1 (W8-2 step 4 lane F). Counts only.",
    )
    ap.add_argument("--run-root", required=True, type=Path)
    ap.add_argument("--repeat-root", type=Path, default=None)
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument("--pilot-root", type=Path, default=None)
    ap.add_argument("--km-toml", type=Path, default=Path("km.toml"))
    ap.add_argument("--dsn", default=None)
    ap.add_argument("--no-db", action="store_true")
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    if not args.no_db and not args.dsn:
        print("REFUSED: --dsn is required unless --no-db is given.", file=sys.stderr)
        return 2
    report = build(args)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "zero_chunk_items": report["item_1_zero_chunk_blocks"]["n_zero_chunk_items"],
                "citation_strip_items": report["item_3_oi370_strip_census"]["run1"]["n_items"],
                "true_miss": report["item_6_true_miss_profile"]["run1"]["n_true_miss"],
                # The three trigger verdicts are HUMAN readings carried by the module, never a
                # computation (Fable MAJOR-2) — printed as such.
                "trigger_verdicts_manual": {
                    r["item_id"]: r["manual_reading"]["verdict"]
                    for r in report["item_5_deferred_triggers"]["rows"]
                },
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
