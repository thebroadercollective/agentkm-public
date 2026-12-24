"""D-E IN-CONTEXT EXPOSURE MEASUREMENT — scaffold residue on FULL documents.

The G-F census (``gf_sterility_census.py``) and the G-F gate
(``tests/llm/test_w2_scaffold_sterility.py``) both measure a *standalone,
facts-removed rendering* of each template: the scaffold alone, one chunk, one request.
That is the right instrument for AUTHORING — it isolates what the scaffold says — but
it is not the situation the run is in. At run time the extractor sees the FULL
document, with the scaffold interleaved among the planted facts, and the planted facts
compete for the model's attention. The residue can move in either direction:

  * DOWN, because a sentence that is the only assertable thing in a bare rendering is
    unremarkable next to twenty planted facts, and
  * UP, because the surrounding facts supply entities and attributes the model can
    project onto scaffold text it would otherwise have skipped.

The brief's reviewer (M-6) refused to let the wave certify sterility on the standalone
number alone and demanded the gap be quantified. This driver quantifies it.

**The headline it produces is the number that calibrates D-A2's ``K``**: the total
scaffold-grounded claims emitted on ``sterile``-mode documents when the extractor reads
them whole. D-A2 voids the synthetic precision number iff
``sterile_leaks > max(K, x · synthetic_precision_denominator)``; ``K`` protects small
denominators and must sit above the measured in-context floor, or the run's most likely
outcome is a voided precision number regardless of repair quality.

WHAT IT DOES
------------
For each sampled document (default: the 21-doc D-E sample — all 7 ``declared``-mode
docs, the 10 worst round-4 leakers, 4 clean controls) it runs ONE real extractor pass
over the full document text, using the census call shape exactly (``km-extract-1``,
``temperature=0.0``, the PRODUCTION output cap, the OI-57 cache defeat, the production
read timeout, ``max_retry_tokens`` pinned to the cap). Documents above
``--max-chunk-chars`` are split into sequential slices at paragraph boundaries and each
slice is a separate request; ``n_slices`` records it per row.

Every emitted claim is classified, planted-first (the D-A carve order):

``planted-fact-like``
    The claim's quote locates inside a passage of ``gold/extraction/passages.jsonl``
    that carries planted claims for this doc, or its normalized quote overlaps a gold
    claim's own ``span.quote``. This is the extractor doing its job; it is NOT residue.

``scaffold-grounded``
    Not planted-like, and the claim's normalized quote grounds in the document's
    committed facts-removed sterility rendering (``gold/sterility/*.txt``) — the same
    NFKC / soft-hyphen / whitespace-collapse / casefold normalization the census and the
    scorer's carve use. **This is the exposure number.** On a ``sterile`` doc it is
    charged to precision and counts against D-A2's budget; on a ``declared`` doc it is
    what the carve removes.

``other``
    Neither. Either an unplanted claim on document text that is neither scaffold nor a
    fact rendering (a real FP of a third kind), or a quote that does not locate in the
    document at all (fabrication — reported separately as ``quote_not_in_doc``).

Outputs (under ``--out-dir``):
    exposure-<tag>.jsonl          one row per document, full classified claim payloads
    exposure-summary-<tag>.json   headline, per-doc breakdown, census comparison

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    python eval/tools/gf_exposure_sample.py --tag round4

~21 requests at the default sample (more if a document slices). Concurrency is capped
at 6 (owner rule: ~8 concurrent requests per Spark HOST).

CAVEAT — THIS IS A THIRD REGIME, NOT THE RUN
--------------------------------------------
There are three extraction regimes in play and only two of them are measured:

  1. the census: scaffold alone, one chunk;
  2. **this driver**: the whole document, one chunk (or a few paragraph slices);
  3. the run: the same document under PRODUCTION chunking (``[chunking]`` sizes) and
     batching (4 chunks per request).

Regime 2 brackets regime 3 from the "maximum surrounding context" side — a production
chunk sees LESS competing planted-fact context than the whole document, so if the
suppression measured here comes from fact-competition it will be somewhat weaker at run
time. Treat the exposure number as an optimistic bound on regime 3, and set K with
headroom rather than at the measured value.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from km.claims.extract import _ext_cfg  # noqa: E402
from km.claims.prompt import render_extractor_call  # noqa: E402
from km.common.config import PlaneUrlsRefused, driver_plane_urls, load_config  # noqa: E402
from km.common.llm import LLMClient  # noqa: E402

LOG = logging.getLogger("gf_exposure_sample")

EXTRACT_ENDPOINT = "km-extract-1"
SYNTH_ROOT = REPO_ROOT / "eval" / "synthetic-run"
DEFAULT_DOCS_DIR = SYNTH_ROOT / "docs"
DEFAULT_STERILITY_DIR = SYNTH_ROOT / "gold" / "sterility"
DEFAULT_PASSAGES = SYNTH_ROOT / "gold" / "extraction" / "passages.jsonl"
DEFAULT_OUT_DIR = REPO_ROOT / "eval" / "reports" / "session-20" / "gf"
DEFAULT_CENSUS = DEFAULT_OUT_DIR / "census-round4.jsonl"
RETRY_SLEEP_S = 5.0

#: ~6k tokens of budget per slice. The Cyrillic half of the corpus runs ~2.5 chars per
#: token, so 15 000 chars is the conservative (RU-shaped) reading of "~6k tokens"; an EN
#: document of the same length is nearer 3.7k tokens. Every document in the current W2
#: corpus is under this (largest ≈ 10.4 kchars), so the slicing path is a guard, not a
#: routine — when it fires, ``n_slices > 1`` says so in the row and the summary.
DEFAULT_MAX_CHUNK_CHARS = 15_000

#: The D-E sample (brief §2 D-E), 21 documents. Deterministic and committed here rather
#: than recomputed, so a re-run measures the SAME sample and the deltas mean something.
#:
#: * 7 ``declared``-mode docs — the 5 F6 homonym templates, the ferrymark charter and
#:   the f9 workbook. Their scaffold-grounded count is what the carve must cover.
#: * the 10 worst round-4 leakers, in the census's ``(-n_claims, doc)`` order — the
#:   templates whose standalone residue is largest, hence the tightest test of whether
#:   full-doc context suppresses or amplifies it.
#: * 4 clean controls spanning 4 lanes and both languages, each clean in BOTH round 3
#:   and round 4 — including the largest clean document (worst-case context) and the EN
#:   twin of the declared f9 workbook.
DEFAULT_SAMPLE: tuple[tuple[str, str], ...] = (
    # --- declared-mode (7)
    ("docs/contract/ferrymark-cold-charter-en.md", "declared"),
    ("docs/paper/f6-homonym-survey-en.md", "declared"),
    ("docs/paper/f6-obzor-omonimov-ru.md", "declared"),
    ("docs/textbook/f6-cold-chain-primer-en.md", "declared"),
    ("docs/textbook/f6-reefer-terminology-reader-en.md", "declared"),
    ("docs/textbook/f6-uchebnik-kholodovoi-tsepi-ru.md", "declared"),
    ("docs/textbook/f9-rabochaya-tetrad-kholodovoi-tsepi-ru.md", "declared"),
    # --- 10 worst round-4 leakers
    ("docs/standard/f1-skerry-pravila-osvidetelstvovaniya-ru.md", "worst-leaker"),
    ("docs/standard/f3-havbryn-standart-obolochki-ru.md", "worst-leaker"),
    ("docs/chat/f7-vakhta-dubl-a-ru.txt", "worst-leaker"),
    ("docs/paper/kryolapse-field-study-en.md", "worst-leaker"),
    ("docs/standard/f1-fl2-reefer-integrity-en.md", "worst-leaker"),
    ("docs/standard/f7-fl2-popravka-b-ru.md", "worst-leaker"),
    ("docs/standard/f8-meo2-environmental-annex-en.md", "worst-leaker"),
    ("docs/standard/f8-prd3-plug-annex-en.md", "worst-leaker"),
    ("docs/techdoc/f1-havbryn-hb2-rukovodstvo-ru.md", "worst-leaker"),
    ("docs/chat/f5-perepiska-po-nazvaniyam-ru.txt", "worst-leaker"),
    # --- 4 clean controls
    ("docs/chat/f8-vakhta-prichala-ru.txt", "clean-control"),
    ("docs/email/f2-marnes-slot-decision-en.eml", "clean-control"),
    ("docs/textbook/f9-cold-chain-workbook-en.md", "clean-control"),
    ("docs/techdoc/f4-kv880-matritsa-rezhimov-ru.md", "clean-control"),
)

_RU_SUFFIXES = ("-ru.md", "-ru.txt", "-ru.eml")
_WS_RE = re.compile(r"\s+")
_SOFT_HYPHEN = "­"
_PARA_RE = re.compile(r"\n\s*\n")

#: The scorer's M-7 carve guard, mirrored (``score_run_gold.carve_grounds`` /
#: ``scaffold_sentences`` / ``CARVE_MIN_QUOTE_CHARS``): a quote grounds *strongly enough
#: to carve* only if it is ≥20 normalized chars OR an exact full-sentence anchor of the
#: rendering. Mirrored rather than imported for the reason given on ``normalize``.
#:
#: The distinction is load-bearing for K. ``scaffold_grounded`` below is the LOOSE
#: containment count; ``scaffold_grounded_m7`` is the subset the scorer will actually
#: recognise as a sterile leak. Report both — the gap is the "понял"-class residue that
#: the guard deliberately refuses to carve and that therefore stays in the precision
#: denominator as an ordinary spurious claim, NOT as a sterile leak.
CARVE_MIN_QUOTE_CHARS = 20
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+|\n+")


def sentence_anchors(text: str) -> frozenset[str]:
    """Normalized full-sentence anchors of a RAW rendering (M-7's second limb)."""
    return frozenset(u for u in (normalize(p) for p in _SENTENCE_SPLIT_RE.split(text or "")) if u)


# ------------------------------------------------------------------- normalization
def normalize(value: object) -> str:
    """NFKC + soft-hyphen strip + whitespace collapse + casefold.

    The census comparator and the scorer's carve key, reimplemented locally: importing
    ``score_run_gold`` would let a scorer refactor silently redefine what this
    measurement means, and this measurement is an input to the scorer's thresholds.
    """
    text = unicodedata.normalize("NFKC", str(value)).replace(_SOFT_HYPHEN, "")
    return _WS_RE.sub(" ", text).strip().casefold()


def language_for(doc: str) -> str:
    return "ru" if doc.endswith(_RU_SUFFIXES) else "en"


def claim_quote(claim: Any) -> str | None:
    if not isinstance(claim, dict):
        return None
    span = claim.get("span")
    if isinstance(span, dict) and isinstance(span.get("quote"), str):
        return span["quote"]
    return claim["quote"] if isinstance(claim.get("quote"), str) else None


def locate(text: str, quote: str) -> tuple[int, int] | None:
    """Char span of ``quote`` in ``text``: exact first, then whitespace-tolerant.

    The extractor re-flows whitespace often enough that an exact-only search would
    under-count planted-fact matches and push real fact claims into ``other``. The
    tolerant arm keeps every other character (including case) exact, so it cannot
    manufacture a match.
    """
    idx = text.find(quote)
    if idx >= 0:
        return idx, idx + len(quote)
    collapsed = _WS_RE.sub(" ", quote).strip()
    if not collapsed:
        return None
    pattern = r"\s+".join(re.escape(tok) for tok in collapsed.split(" "))
    match = re.search(pattern, text)
    return (match.start(), match.end()) if match else None


# ------------------------------------------------------------------------- inputs
def load_sample(path: Path | None) -> list[tuple[str, str]]:
    """The document sample: the built-in D-E set, or a listing file.

    Listing format: one entry per line, ``<doc id>`` or ``<doc id><TAB|whitespace><role>``.
    ``#`` comments and blank lines are ignored.
    """
    if path is None:
        return list(DEFAULT_SAMPLE)
    entries: list[tuple[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 1)
        entries.append((parts[0], parts[1].strip() if len(parts) > 1 else "sampled"))
    return entries


def load_sterility(sterility_dir: Path) -> dict[str, dict[str, Any]]:
    """doc id -> {mode, rendering path, normalized rendering text, enumeration}."""
    manifest = json.loads((sterility_dir / "manifest.json").read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}
    for template in manifest["templates"]:
        raw = (sterility_dir / template["rendering"]).read_text(encoding="utf-8")
        out[template["doc"]] = {
            "mode": template["mode"],
            "rendering": template["rendering"],
            "rendering_norm": normalize(raw),
            # M-7's second limb needs the RAW rendering: normalize() collapses newlines,
            # so anchoring off the normalized text would merge chat lines and headings
            # into their neighbours and weaken the anchor set.
            "anchors": sentence_anchors(raw),
            "enumeration": [normalize(q) for q in (template.get("expected_scaffold_claims") or [])],
        }
    return out


def load_planted(passages_path: Path, docs: set[str]) -> dict[str, dict[str, Any]]:
    """Per doc: the char ranges of fact-bearing passages + normalized gold claim quotes.

    ``doc_char_start`` is a verified-exact offset into the document file, so a range
    join is a sound test of "this quote sits where a planted fact is rendered". The
    normalized-quote set is the second arm, for a claim whose quote straddles a passage
    boundary or whose whitespace the extractor re-flowed.
    """
    out: dict[str, dict[str, Any]] = {
        doc: {"ranges": [], "quotes": set(), "n_passages": 0, "n_fact_passages": 0} for doc in docs
    }
    with passages_path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            passage = json.loads(line)
            doc = passage.get("doc")
            if doc not in out:
                continue
            entry = out[doc]
            entry["n_passages"] += 1
            claims = passage.get("claims") or []
            if not claims:
                continue
            entry["n_fact_passages"] += 1
            start = int(passage["doc_char_start"])
            entry["ranges"].append((start, start + len(passage["text"])))
            for claim in claims:
                quote = claim_quote(claim)
                if quote:
                    entry["quotes"].add(normalize(quote))
    return out


def load_census(census_path: Path) -> dict[str, dict[str, Any]]:
    """doc id -> the standalone census row (the certificate side of the comparison)."""
    if not census_path.is_file():
        return {}
    rows = {}
    for line in census_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            rows[row["doc"]] = row
    return rows


# ---------------------------------------------------------------------- slicing
def slice_document(text: str, max_chars: int) -> list[str]:
    """Sequential slices at paragraph boundaries, each ≤ ``max_chars`` where possible.

    A single paragraph longer than ``max_chars`` is emitted whole rather than cut
    mid-sentence — truncating a sentence would change what the extractor can ground,
    which is the one thing this measurement must not do.
    """
    if len(text) <= max_chars:
        return [text]
    paragraphs = _PARA_RE.split(text)
    slices: list[str] = []
    current = ""
    for para in paragraphs:
        candidate = f"{current}\n\n{para}" if current else para
        if current and len(candidate) > max_chars:
            slices.append(current)
            current = para
        else:
            current = candidate
    if current:
        slices.append(current)
    return slices


# ------------------------------------------------------------------ one document
def parse_envelope(raw: str) -> tuple[bool, str | None, list]:
    """Unwrap ``{"chunks": {"<id>": {...}}}``; any other shape is an error, not empty."""
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        return False, f"json: {exc}", []
    if not isinstance(payload, dict):
        return False, f"top-level is {type(payload).__name__}, not object", []
    chunks = payload.get("chunks")
    if not isinstance(chunks, dict):
        return False, f"missing 'chunks' envelope (keys={sorted(payload)!r})", []
    claims: list = []
    for block in chunks.values():
        if isinstance(block, dict):
            claims.extend(block.get("claims") or [])
    return True, None, claims


def classify(
    claim: Any,
    doc_text: str,
    planted: dict[str, Any],
    sterility: dict[str, Any] | None,
) -> dict[str, Any]:
    """Classify ONE emitted claim: planted-fact-like / scaffold-grounded / other.

    Planted FIRST — this is the D-A carve order, and it matters: a scaffold sentence
    that happens to sit inside a fact-bearing passage must not be counted as residue.
    """
    quote = claim_quote(claim)
    normalized = normalize(quote) if quote else ""
    span = locate(doc_text, quote) if quote else None

    overlaps_fact_passage = bool(
        span and any(span[0] < end and start < span[1] for start, end in planted["ranges"])
    )
    quote_matches_gold = bool(
        normalized and any(normalized in gold or gold in normalized for gold in planted["quotes"])
    )
    in_rendering = bool(normalized and sterility and normalized in sterility["rendering_norm"])
    in_enumeration = bool(
        normalized
        and sterility
        and any(
            re.search(rf"(?<!\w){re.escape(normalized)}(?!\w)", e) for e in sterility["enumeration"]
        )
    )
    # The scorer's M-7 guard, applied to the scaffold-containment limb only (the
    # enumerated-substring path bypasses the guard by design — a hand-authored
    # per-template declaration cannot carve arbitrarily).
    if not in_rendering:
        m7_reason = "not_in_rendering"
    elif len(normalized) >= CARVE_MIN_QUOTE_CHARS:
        m7_reason = "length"
    elif sterility and normalized in sterility["anchors"]:
        m7_reason = "full_sentence_anchor"
    else:
        m7_reason = "too_short_and_not_a_sentence"
    carves_under_m7 = m7_reason in {"length", "full_sentence_anchor"} or in_enumeration

    if overlaps_fact_passage or quote_matches_gold:
        classification = "planted-fact-like"
    elif in_rendering or in_enumeration:
        classification = "scaffold-grounded"
    else:
        classification = "other"

    return {
        "classification": classification,
        "quote": quote,
        "quote_in_doc": span is not None,
        "doc_span": list(span) if span else None,
        "overlaps_fact_passage": overlaps_fact_passage,
        "quote_matches_gold_claim": quote_matches_gold,
        "grounds_in_sterility_rendering": in_rendering,
        "grounds_in_enumeration": in_enumeration,
        "carves_under_m7": carves_under_m7,
        "m7_reason": m7_reason,
        "quote_norm_chars": len(normalized),
        "claim": claim,
    }


def measure_doc(
    client: LLMClient,
    doc: str,
    role: str,
    docs_dir: Path,
    planted: dict[str, Any],
    sterility: dict[str, Any] | None,
    output_cap: int,
    read_timeout_s: float,
    max_chunk_chars: int,
) -> dict[str, Any]:
    """One (or, for a long doc, a few) real extractor pass(es) over the FULL document."""
    path = docs_dir / doc.split("/", 1)[1]
    text = path.read_text(encoding="utf-8")
    language = language_for(doc)
    slices = slice_document(text, max_chunk_chars)

    row: dict[str, Any] = {
        "doc": doc,
        "role": role,
        "mode": (sterility or {}).get("mode"),
        "language": language,
        "doc_chars": len(text),
        "n_slices": len(slices),
        "sliced": len(slices) > 1,
        "endpoint": EXTRACT_ENDPOINT,
        "max_tokens": output_cap,
        "temperature": 0.0,
        "n_fact_passages": planted["n_fact_passages"],
        "n_passages": planted["n_passages"],
        "declared_scaffold_claims": (sterility or {}).get("enumeration", []),
    }

    claims: list = []
    errors: list[str] = []
    finish_reasons: list[str | None] = []
    started = time.monotonic()
    for index, chunk_text in enumerate(slices):
        messages = render_extractor_call(
            [{"id": "0", "language": language, "section": "", "text": chunk_text}],
            known_attributes=[],
            known_concepts=None,
            reference_plane=False,
        )
        raw = ""
        # R-144-15: production's budget for this prompt — the ceiling less a char/4 prompt estimate
        budget = max(1, output_cap - sum(len(str(m.get("content", ""))) for m in messages) // 4)
        for attempt in (1, 2):
            try:
                raw, finish_reason, _ = client.generate_verbose(
                    messages,
                    model=EXTRACT_ENDPOINT,
                    max_tokens=budget,
                    temperature=0.0,
                    # OI-57: a cached response would make this measurement fiction.
                    extra_body={"cache": {"no-cache": True}},
                    read_timeout_s=read_timeout_s,
                    max_retry_tokens=budget,
                )
                finish_reasons.append(finish_reason)
                break
            except Exception as exc:  # noqa: BLE001 — an error ROW beats a dead sample
                message = f"slice {index}: {type(exc).__name__}: {exc}"
                LOG.warning("%s attempt %d failed: %s", doc, attempt, message)
                if attempt == 2:
                    errors.append(message)
                else:
                    time.sleep(RETRY_SLEEP_S)
        if not raw:
            continue
        parse_ok, parse_error, slice_claims = parse_envelope(raw)
        if not parse_ok:
            errors.append(f"slice {index}: envelope: {parse_error}")
            continue
        claims.extend(slice_claims)

    row["elapsed_s"] = round(time.monotonic() - started, 2)
    row["finish_reasons"] = finish_reasons
    row["errors"] = errors
    row["ok"] = not errors

    classified = [classify(c, text, planted, sterility) for c in claims]
    counts = Counter(c["classification"] for c in classified)
    row["claims"] = classified
    row["n_claims"] = len(classified)
    row["counts"] = dict(counts)
    row["n_planted_fact_like"] = counts.get("planted-fact-like", 0)
    row["n_scaffold_grounded"] = counts.get("scaffold-grounded", 0)
    row["n_scaffold_grounded_m7"] = sum(
        1 for c in classified if c["classification"] == "scaffold-grounded" and c["carves_under_m7"]
    )
    row["n_other"] = counts.get("other", 0)
    row["n_quote_not_in_doc"] = sum(1 for c in classified if not c["quote_in_doc"])
    return row


# --------------------------------------------------------------------- reporting
def build_summary(
    rows: list[dict[str, Any]],
    census: dict[str, dict[str, Any]],
    meta: dict[str, Any],
) -> dict[str, Any]:
    """The headline, the per-doc breakdown, and the certificate-vs-exposure gap."""
    sterile = [r for r in rows if r["mode"] == "sterile"]
    declared = [r for r in rows if r["mode"] == "declared"]

    def bucket(role: str) -> list[dict[str, Any]]:
        return [r for r in rows if r["role"] == role]

    per_doc = []
    for row in rows:
        census_row = census.get(row["doc"], {})
        standalone = census_row.get("n_claims")
        per_doc.append(
            {
                "doc": row["doc"],
                "role": row["role"],
                "mode": row["mode"],
                "language": row["language"],
                "doc_chars": row["doc_chars"],
                "n_slices": row["n_slices"],
                "n_claims_fulldoc": row["n_claims"],
                "planted_fact_like": row["n_planted_fact_like"],
                "scaffold_grounded_fulldoc": row["n_scaffold_grounded"],
                "scaffold_grounded_fulldoc_m7": row["n_scaffold_grounded_m7"],
                "other": row["n_other"],
                "quote_not_in_doc": row["n_quote_not_in_doc"],
                "census_standalone_claims": standalone,
                "exposure_minus_standalone": (
                    None if standalone is None else row["n_scaffold_grounded"] - standalone
                ),
                "ok": row["ok"],
                "errors": row["errors"],
            }
        )

    joined = [d for d in per_doc if d["census_standalone_claims"] is not None]
    sterile_joined = [d for d in joined if d["mode"] == "sterile"]
    sterile_exposure = sum(d["scaffold_grounded_fulldoc"] for d in sterile_joined)
    sterile_standalone = sum(d["census_standalone_claims"] for d in sterile_joined)

    n_sterile_sampled = len(sterile)
    per_doc_rate = (
        round(sum(r["n_scaffold_grounded"] for r in sterile) / n_sterile_sampled, 4)
        if n_sterile_sampled
        else None
    )

    return {
        **meta,
        "headline": {
            "sterile_docs_sampled": n_sterile_sampled,
            "scaffold_grounded_on_sterile_docs_FULLDOC": sum(
                r["n_scaffold_grounded"] for r in sterile
            ),
            "scaffold_grounded_on_sterile_docs_FULLDOC_m7": sum(
                r["n_scaffold_grounded_m7"] for r in sterile
            ),
            "scaffold_grounded_on_declared_docs_FULLDOC": sum(
                r["n_scaffold_grounded"] for r in declared
            ),
            "scaffold_grounded_per_sterile_doc": per_doc_rate,
            "note": (
                "scaffold_grounded_on_sterile_docs_FULLDOC is the D-E number that "
                "calibrates D-A2's K; the _m7 variant is the subset the scorer will "
                "actually charge as a sterile leak (score_run_gold.carve_grounds' "
                ">=20-char / full-sentence guard), and is the tighter number to set K "
                "against. The sample is deliberately WORST-CASE biased (10 of the "
                "sterile docs are the round-4 top leakers, only 4 are clean controls), "
                "so a corpus-wide projection must be built from the role-stratified "
                "rates below, not from this total."
            ),
        },
        "by_role": {
            role: {
                "docs": len(bucket(role)),
                "claims": sum(r["n_claims"] for r in bucket(role)),
                "planted_fact_like": sum(r["n_planted_fact_like"] for r in bucket(role)),
                "scaffold_grounded": sum(r["n_scaffold_grounded"] for r in bucket(role)),
                "scaffold_grounded_m7": sum(r["n_scaffold_grounded_m7"] for r in bucket(role)),
                "other": sum(r["n_other"] for r in bucket(role)),
                "scaffold_grounded_per_doc": (
                    round(
                        sum(r["n_scaffold_grounded"] for r in bucket(role)) / len(bucket(role)),
                        4,
                    )
                    if bucket(role)
                    else None
                ),
            }
            for role in sorted({r["role"] for r in rows})
        },
        "certificate_vs_exposure": {
            "comparator": (
                "census standalone = claims emitted from the facts-removed rendering "
                "alone (gf_sterility_census.py); exposure = scaffold-grounded claims "
                "emitted when the SAME document is read whole, facts included"
            ),
            "sterile_docs_joined": len(sterile_joined),
            "census_standalone_claims_total": sterile_standalone,
            "fulldoc_scaffold_grounded_total": sterile_exposure,
            "fulldoc_scaffold_grounded_total_m7": sum(
                d["scaffold_grounded_fulldoc_m7"] for d in sterile_joined
            ),
            "gap_absolute": sterile_exposure - sterile_standalone,
            "exposure_over_standalone_ratio": (
                round(sterile_exposure / sterile_standalone, 3) if sterile_standalone else None
            ),
        },
        "totals": {
            "docs": len(rows),
            "docs_ok": sum(1 for r in rows if r["ok"]),
            "docs_with_errors": sum(1 for r in rows if not r["ok"]),
            "docs_sliced": sum(1 for r in rows if r["sliced"]),
            "requests": sum(r["n_slices"] for r in rows),
            "claims": sum(r["n_claims"] for r in rows),
            "planted_fact_like": sum(r["n_planted_fact_like"] for r in rows),
            "scaffold_grounded": sum(r["n_scaffold_grounded"] for r in rows),
            "scaffold_grounded_m7": sum(r["n_scaffold_grounded_m7"] for r in rows),
            "other": sum(r["n_other"] for r in rows),
            "quote_not_in_doc": sum(r["n_quote_not_in_doc"] for r in rows),
        },
        "per_doc": per_doc,
    }


# -------------------------------------------------------------------------- main
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--tag", default="round4", help="tag for the output filenames")
    parser.add_argument("--docs-dir", type=Path, default=DEFAULT_DOCS_DIR)
    parser.add_argument("--sterility-dir", type=Path, default=DEFAULT_STERILITY_DIR)
    parser.add_argument("--passages", type=Path, default=DEFAULT_PASSAGES)
    parser.add_argument(
        "--census",
        type=Path,
        default=DEFAULT_CENSUS,
        help="standalone census jsonl to compare against (the certificate side)",
    )
    parser.add_argument(
        "--sample",
        type=Path,
        default=None,
        help="listing file of doc ids (optionally '<doc> <role>'); default = the built-in "
        "21-document D-E sample",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=6,
        help="in-flight extractor requests (owner rule: ~8 per Spark host)",
    )
    parser.add_argument("--max-chunk-chars", type=int, default=DEFAULT_MAX_CHUNK_CHARS)
    return parser.parse_args(argv)


def driver_config() -> Any:
    """The loaded configuration bound to the plane EXPORTED in this process (OI-959): ``KM_LLM_BASE_URL`` and
    ``KM_DISPATCH_URL`` from the process environment only, never the /etc/km/env fallback (where the old
    ``cfg.llm_base_url`` guard could never fire); both are required because every request self-admits through the
    dispatcher (PLANE.06). SystemExit when either URL or the key is unset."""
    try:
        cfg = driver_plane_urls().apply(load_config())
    except PlaneUrlsRefused as exc:
        raise SystemExit(f"{exc} — run `set -a; . /etc/km/env; set +a` first.") from exc
    if not cfg.llm_api_key:
        raise SystemExit("KM_LLM_API_KEY is not set — run `set -a; . /etc/km/env; set +a` first.")
    return cfg


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    sample = load_sample(args.sample)
    if not sample:
        raise SystemExit("empty document sample")
    docs_dir: Path = args.docs_dir.resolve()
    missing = [doc for doc, _ in sample if not (docs_dir / doc.split("/", 1)[1]).is_file()]
    if missing:
        raise SystemExit(f"sample references missing documents: {missing}")

    sterility = load_sterility(args.sterility_dir.resolve())
    planted = load_planted(args.passages.resolve(), {doc for doc, _ in sample})
    census = load_census(args.census.resolve())

    cfg = driver_config()
    ext = _ext_cfg(cfg)
    # R-144-15: no fixed output cap — the ceiling is window - margin; each call sends it less its prompt estimate
    output_cap = int(ext["context_window_tokens"]) - int(ext["context_margin_tokens"])
    read_timeout_s = float(ext["llm_read_timeout_s"])
    client = LLMClient(cfg)

    out_dir: Path = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    rows_path = out_dir / f"exposure-{args.tag}.jsonl"
    summary_path = out_dir / f"exposure-summary-{args.tag}.json"

    LOG.info(
        "D-E exposure: %d document(s), endpoint=%s cap=%d concurrency=%d -> %s",
        len(sample),
        EXTRACT_ENDPOINT,
        output_cap,
        args.concurrency,
        rows_path,
    )

    rows: list[dict[str, Any]] = []
    lock = threading.Lock()
    started = time.monotonic()

    with rows_path.open("w", encoding="utf-8") as handle:

        def run(entry: tuple[str, str]) -> dict[str, Any]:
            doc, role = entry
            row = measure_doc(
                client,
                doc,
                role,
                docs_dir,
                planted[doc],
                sterility.get(doc),
                output_cap,
                read_timeout_s,
                args.max_chunk_chars,
            )
            with lock:
                rows.append(row)
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                handle.flush()
                LOG.info(
                    "[%2d/%2d] %-56s claims=%-3d planted=%-3d scaffold=%-3d other=%-3d%s",
                    len(rows),
                    len(sample),
                    row["doc"],
                    row["n_claims"],
                    row["n_planted_fact_like"],
                    row["n_scaffold_grounded"],
                    row["n_other"],
                    "" if row["ok"] else f" ERRORS {row['errors']}",
                )
            return row

        with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
            list(pool.map(run, sample))

    order = {doc: i for i, (doc, _) in enumerate(sample)}
    rows.sort(key=lambda r: order[r["doc"]])
    rows_path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )

    meta = {
        "tag": args.tag,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "rows_file": rows_path.name,
        "endpoint": EXTRACT_ENDPOINT,
        "max_tokens": output_cap,
        "temperature": 0.0,
        "read_timeout_s": read_timeout_s,
        "concurrency": args.concurrency,
        "cache_defeated": True,
        "max_chunk_chars": args.max_chunk_chars,
        "docs_dir": str(docs_dir.relative_to(REPO_ROOT)),
        "census_file": args.census.name,
        "sample_source": str(args.sample) if args.sample else "built-in DEFAULT_SAMPLE",
        "wall_s": round(time.monotonic() - started, 1),
    }
    summary = build_summary(rows, census, meta)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")

    head = summary["headline"]
    gap = summary["certificate_vs_exposure"]
    LOG.info(
        "HEADLINE scaffold-grounded on sterile docs (FULL DOC) = %d (%d under the M-7 "
        "carve guard) over %d docs; census standalone for the same docs = %d, gap %+d "
        "— wrote %s, %s",
        head["scaffold_grounded_on_sterile_docs_FULLDOC"],
        head["scaffold_grounded_on_sterile_docs_FULLDOC_m7"],
        head["sterile_docs_sampled"],
        gap["census_standalone_claims_total"],
        gap["gap_absolute"],
        rows_path.name,
        summary_path.name,
    )
    client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
