"""Deterministic ingest gates A/B/D (Design §4.3; placement per addendum M13:
A after parse/ocr — OCR_LANG_MISMATCH sub-check after langdetect — B after
chunk, D after embed). Pure functions; quarantine side effects live in
km.ingest.quarantine (review P-11.1).

Gate functions return only FAILING outcomes (empty list ⇒ all checks passed),
except `gate_b`, which returns a single outcome whose `passed` flag callers
inspect. Region-scoped outcomes carry an inclusive (page_start, page_end)
range; `pages=None` means document scope.

`cfg` is the `[gates_ingest]` km.toml table as a flat dict (plus the OCR
confidence threshold under `ocr_conf_min`); for convenience the full effective
config dict is also accepted — keys are looked up flat first, then under the
`gates_ingest` / `ocr` sections.

Deliberate spec interpretations (Task-15 D-IMPL gate-norms entry):
- PARSE_COVERAGE exempts non-paginated (page-0) docs unless entirely empty —
  a legitimately small TXT/MD file is not a parse failure.
- GARBLED is a token-level alnum-fraction proxy: it will NOT catch
  letter-preserving mojibake (e.g. UTF-8-as-Latin-1 Cyrillic scores 0.0);
  Design §4.3's literal "non-word char runs" would not either. PDF letters the font
  does not name are read by ``km.ingest.letter_damage`` (OI-1284).
- ENCODING/GARBLED are doc-scoped only; the region-scoped codes are exactly
  OCR_CONF and OCR_LANG_MISMATCH (plan pin) — region quarantine, not
  whole-doc, is what keeps three bad chapters from sinking a textbook.
"""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from km.common.lang import DEFAULT_ACTIVE, dominant_script, language_for_script, spec
from km.ingest.mojibake import (
    ENCODING_RESIDUE_REASON,
    VERDICT_DEGRADED,
    VERDICT_QUARANTINE,
    VERDICT_RANK,
    MojibakeEvidence,
    mojibake_evidence,
)
from km.ingest.text_layer import TextLayerEvidence, check_text

REASON_CODES = (
    "PARSE_COVERAGE",
    "ENCODING",
    "LOCKED",
    "CORRUPT",
    "OCR_CONF",
    "OCR_RUNAWAY",
    "OCR_NO_TEXT",
    "GARBLED",
    "OCR_LANG_MISMATCH",
    "CHUNK_STATS",
    "CHUNK_TOO_LONG",
    "EMBED_NAN",
    "EXTRACT_JSON",
    "CITATION_FAIL",
    "EXTRACT_CONF",
    "COVERAGE_HELD",
    # Farsi DESIGN §2.1.2: reversed-order (visually ordered) Arabic-script text in a NON-PDF
    # document, which has no per-page OCR route — the document is quarantined so an admin sees
    # it instead of the system storing garbage canon. Emitted by :func:`gate_text_layer` under
    # TC-FA-7's frozen bars (km.ingest.text_layer.FROZEN_THRESHOLDS).
    "FA_REVERSED_TEXT",
    # OI-1089 (owner R-143-82): the REGION code of an OCR page whose kept reading (km-ocr's: the dots
    # fallback, a refused Picture reroute, an incumbent page) reads letter-reversed under the same frozen bars —
    # HELD out of retrieval and extraction.
    # Emitted by the OCR stage's commit (km.ingest.ocr.letter_order_hold; literal of ocr.OCR_REVERSED_TEXT).
    "OCR_REVERSED_TEXT",
)

#: The document-scope code :func:`gate_text_layer` emits (a literal of :data:`REASON_CODES`).
FA_REVERSED_TEXT = "FA_REVERSED_TEXT"

#: R-122-10 / R-125-1 (plan pcov): the REGION code of a page HELD out of search because it read LOW
#: on a document whose coverage rule fired while the rest of the document returns. A region code,
#: never a document verdict — every census that counts ``PARSE_COVERAGE`` rows keeps meaning
#: "document lost". NOT in :data:`FIGURE_RECOVERY_EXEMPT_CODES`: a held page hides everything on it.
COVERAGE_HELD = "COVERAGE_HELD"

#: Region-quarantine codes whose ``chunks.retrievable`` clear is SCOPED so that the chunks the
#: A8 figure route recovered on that page stay retrievable (owner ruling, session 75 decision 10,
#: FR-I12). Both codes mean "this page's TRANSCRIPTION failed" — an abstention or page furniture
#: — and the region row stays exactly as it is: it is the alertable record of that failure. What
#: changes is that the recovery mounted ON that failure (a whole-page figure: its visual chunk,
#: and the ``figure`` stage's transcription of it) is no longer hidden by the very row that
#: records the loss it repairs. A TEXT chunk on the same page is still cleared — its text is the
#: mistrusted material — though on a freshly recovered page there is none to clear: an abstained
#: page's transcription is the empty string and a near-blank page's is kept OUT of canon
#: (``ocr.py``), so that clause is a FAIL-SAFE for reruns and partially-recovered ranges, not a
#: guard over material normally present (round-1 fold M2). Every OTHER region code
#: (``OCR_RUNAWAY``, ``OCR_CONF``, ``OCR_LANG_MISMATCH``, …) clears unconditionally, including
#: on a page that ALSO carries one of these two (the deliberate OCR_RUNAWAY × OCR_NEAR_BLANK overlap: the stricter row wins).
#: Spelled as literals here, like ``REASON_CODES`` — ``km.ingest.ocr`` owns the constants and
#: importing it from ``chunk``/``quarantine`` would drag PyMuPDF into every chunk worker; a drift
#: test asserts this set equals ``{ocr.OCR_NO_TEXT, ocr.OCR_NEAR_BLANK}``.
FIGURE_RECOVERY_EXEMPT_CODES = frozenset({"OCR_NO_TEXT", "OCR_NEAR_BLANK"})

#: OI-625 (owner ruling R-125-3): the OCR region codes whose page text is HIDDEN by its region row — the
#: four failed-transcription codes :func:`ocr_failure_code` derives (``OCR_NO_TEXT`` / ``OCR_RUNAWAY`` /
#: ``OCR_NEAR_BLANK`` / ``OCR_CONF``) plus ``OCR_LANG_MISMATCH`` (an OCR page whose detected language
#: contradicts the document's: not necessarily a failed transcription, but hidden by the region whether or
#: not it is one — the M13 rule, not this set, decides that). On such a page an over-cap span is HARD-SPLIT by length in the chunker instead of raising
#: ``ChunkTooLong`` — its text is hidden by the page-key region hide either way. ``COVERAGE_HELD`` is NOT
#: one (a LOW page, not a failed transcription), nor is any doc-scope code. Literals, like the set above.
#: OI-1089 adds ``OCR_REVERSED_TEXT`` (a letter-reversed km-ocr read held where it stayed in canon: a failed
#: transcription whose text is hidden by its region). It is NOT derived by :func:`ocr_failure_code` (the PageText
#: carries no flag for it; ``km.ingest.ocr.letter_order_hold`` reads it from the text), so the coverage family does
#: not count it as a failed page.
OCR_FAILURE_REGION_CODES = frozenset(
    {
        "OCR_NO_TEXT",
        "OCR_NEAR_BLANK",
        "OCR_RUNAWAY",
        "OCR_CONF",
        "OCR_LANG_MISMATCH",
        "OCR_REVERSED_TEXT",
    }
)

# Tokens that are pure Markdown/GFM structure (table pipes, separator rows,
# horizontal rules, emphasis, fences, blockquote markers…) — never counted as
# garbled content.
_MD_STRUCTURAL_RE = re.compile(r"^[|:\-–—=*_#>`+.~^\[\]()]+$")


@dataclass(frozen=True)
class GateOutcome:
    passed: bool
    code: str | None = None
    #: Region scope ``(page_start, page_end)``; ``None`` = doc scope. Either BOUND may itself be
    #: ``None``: ``km.doc_regions`` leaves both nullable and OI-315 rules an open bound UNBOUNDED
    #: in that direction, so ``(None, None)`` is a document-scope region ROW — not the same thing
    #: as ``pages=None``, which is a document-scope VERDICT and takes a different branch in
    #: ``quarantine.apply_quarantine``. No gate in this module emits one (they all compute both
    #: bounds); the annotation stops denying a shape the DDL allows and the readers handle.
    pages: tuple[int | None, int | None] | None = None
    detail: dict = field(default_factory=dict)


def _cfg(cfg: dict, key: str, default: Any, section: str = "gates_ingest") -> Any:
    if key in cfg:
        return cfg[key]
    sub = cfg.get(section)
    if isinstance(sub, dict) and key in sub:
        return sub[key]
    return default


def density_norm(text: str, cfg: dict, *, active_set: frozenset[str] | None = None) -> float:
    """``chars_per_page_norm`` scaled for information-dense scripts (E9 B1, W1.5).

    ONE rule for BOTH consumers — the per-page text-layer probe (``parse.page_needs_ocr``, which
    routes a page to OCR and never quarantines) and the doc-scope PARSE_COVERAGE gate below
    (which quarantines the document). Applying a Han-aware norm at one site only would let a
    dense zh page pass the probe and be counted low by the gate, or the reverse (review MJ-10).

    Keyed PER PAGE at both sites (review M-4): a Latin-dominant bilingual document must not have
    its dense Han pages judged at the Latin bar.

    Identity: text with no dominant non-whitespace script — or whose dominant script's owner has
    ``chars_per_word == 1.0`` — gets divisor 1.0 and the arithmetic is bit-identical to today's.
    For zh: 1500/1.7 ≈ 882, page fraction 25 % → ≈ 220 chars, because a Han page carries ~1.7×
    the information per character (E4 probe P5 found the 375-char bar can quarantine a dense zh
    page).

    Scope note (review m-12): the dominance test is over LETTER shares, so a digit/table page
    whose only letters are a handful of Han characters reads as Han-dominant and gets the 220-char
    bar. Unreachable on an RU/EN page (its own letters dominate) and identity therefore holds; a
    Han-letter FLOOR is the B3 fix if a real page ever lands in that shape.

    Parse runs BEFORE langdetect, so this keys on the text's own script shares, never on
    ``documents.language``. It also keys on ACTIVATION: ``language_for_script`` only names an
    owner language that is in the active set, so before ``zh`` is active a Han page gets the
    unscaled norm. That is intended — the norm follows activation.

    ``active_set`` is explicit because ``language_for_script`` otherwise reads the
    process-lifetime toml cache; production call sites pass nothing (live toml), tests pass the
    set.
    """
    norm = float(_cfg(cfg, "chars_per_page_norm", 1500))
    script, share = dominant_script(text)
    if share < 0.5:
        return norm
    lang = language_for_script(script, active_set=active_set)
    if lang is None:
        return norm
    return norm / spec(lang).chars_per_word


def _ocr_conf_min(cfg: dict) -> float:
    if "ocr_conf_min" in cfg:
        return float(cfg["ocr_conf_min"])
    ocr = cfg.get("ocr")
    if isinstance(ocr, dict) and "conf_min" in ocr:
        return float(ocr["conf_min"])
    return float(cfg.get("conf_min", 0.50))


def _contiguous_ranges(pages: list[int]) -> list[tuple[int, int]]:
    """Group a sorted list of page numbers into inclusive contiguous ranges."""
    ranges: list[tuple[int, int]] = []
    for p in pages:
        if ranges and p == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], p)
        else:
            ranges.append((p, p))
    return ranges


def _alnum_fraction(token: str) -> float:
    return sum(1 for ch in token if ch.isalnum()) / len(token)


def _garbled_ratio(text: str) -> float:
    """Fraction of content tokens (len ≥ 3, not pure Markdown structure) that
    are mostly non-alphanumeric or contain replacement characters — a
    deterministic proxy for Design §4.3's "non-word char runs"."""
    considered = [t for t in text.split() if len(t) >= 3 and not _MD_STRUCTURAL_RE.match(t)]
    if not considered:
        return 0.0
    garbled = sum(1 for t in considered if "�" in t or _alnum_fraction(t) < 0.5)
    return garbled / len(considered)


def gate_a(
    pages: list[dict], cfg: dict, *, active_set: frozenset[str] | None = None
) -> list[GateOutcome]:
    """Coverage / encoding / garbled / OCR-confidence checks over PageText dicts.

    Coverage counts paginated pages (page ≥ 1) only; a non-paginated document
    (single page-0 artifact) fails coverage only when it has no content at all —
    a legitimately small TXT/MD file is not a parse failure.

    A SINGLE paginated page is judged by the same content-or-nothing rule, because
    the fraction rule cannot express itself at n=1: one low page is 1/1 = 100%,
    which always exceeds coverage_doc_fraction, so every sparse-but-legitimate
    one-page scan (a slide, a form, a manual cover) would whole-doc quarantine.
    Sparse single pages remain covered by the GARBLED/ENCODING/OCR_CONF checks
    below — this exempts them from the *chars-per-page* rule only.

    ``coverage_exempt`` on a page dict removes it from the coverage rule's numerator AND
    denominator — P-10's treatment of an OCR-routed page, applied to a page whose loss the A8
    figure route has REPAIRED (S75 seam 2, OI-307). Only :func:`km.ingest.figure_stage`
    sets it, and only on a page that the deferring stage read as **LOW** and that now carries
    an ACCEPTED transcription fence; every other caller passes ``PageText.model_dump()``
    dicts, which have no such key, so every number below is bit-identical to today's for them.
    The chars-per-page proxy cannot answer "was this page's text recovered?" for a page whose
    content is a picture — the figure route answers it instead, and answers NO (the page stays
    in both counts) whenever the transcription was refused or withheld.

    The LOW restriction is load-bearing (review round 1, M1): exempting a page that was
    already over the bar takes a page out of the DENOMINATOR only, which RAISES the low
    fraction and makes the re-check stricter than the reading that was deferred. Three low
    pages among ten, seven of the high ones illustrated, reads 3/10 at ``parse`` and 2/2 under
    a fence-only exemption; under the LOW restriction it reads 2/9, which is the deferred
    reading minus exactly the page the figure route repaired.

    The coverage bar is keyed PER PAGE through :func:`density_norm` (E9 B1 W1.5, review M-4):
    a page whose dominant script is information-dense gets a proportionally lower bar, and
    `detail["scaled_pages"]` itemises which pages that applied to. On Han-free pages the
    divisor is 1.0 and every number here is bit-identical to the pre-W1.5 gate.
    `active_set` is threaded to `density_norm` (M-5); production passes nothing.
    """
    outcomes: list[GateOutcome] = []
    markdowns = [p.get("markdown") or "" for p in pages]
    full_text = "\n\n".join(markdowns)

    # --- PARSE_COVERAGE (doc scope) ---
    norm = float(_cfg(cfg, "chars_per_page_norm", 1500))
    page_fraction = float(_cfg(cfg, "coverage_page_fraction", 0.25))
    doc_fraction = float(_cfg(cfg, "coverage_doc_fraction", 0.20))
    paginated = [p for p in pages if (p.get("page") or 0) >= 1 and not p.get("coverage_exempt")]
    if len(paginated) > 1:
        threshold = page_fraction * norm
        low: list[int] = []
        scaled: list[int] = []
        for p in paginated:
            markdown = p.get("markdown") or ""
            page_norm = density_norm(markdown, cfg, active_set=active_set)
            if page_norm != norm:
                scaled.append(p["page"])
            if len(markdown) < page_fraction * page_norm:
                low.append(p["page"])
        if len(low) / len(paginated) > doc_fraction:
            outcomes.append(
                GateOutcome(
                    passed=False,
                    code="PARSE_COVERAGE",
                    detail={
                        "low_pages": sorted(low),
                        "page_count": len(paginated),
                        "threshold_chars": threshold,
                        "scaled_pages": sorted(scaled),
                    },
                )
            )
    elif not full_text.strip():
        outcomes.append(
            GateOutcome(passed=False, code="PARSE_COVERAGE", detail={"reason": "empty_document"})
        )

    # --- ENCODING (doc scope) ---
    if full_text:
        replacement_max = float(_cfg(cfg, "encoding_replacement_max", 0.05))
        replacement_fraction = full_text.count("�") / len(full_text)
        if replacement_fraction > replacement_max:
            outcomes.append(
                GateOutcome(
                    passed=False,
                    code="ENCODING",
                    detail={"replacement_fraction": round(replacement_fraction, 4)},
                )
            )

    # --- GARBLED (doc scope) ---
    garbled_max = float(_cfg(cfg, "garbled_ratio_max", 0.20))
    ratio = _garbled_ratio(full_text)
    if ratio > garbled_max:
        outcomes.append(
            GateOutcome(passed=False, code="GARBLED", detail={"garbled_ratio": round(ratio, 4)})
        )

    # --- OCR_CONF (region scope, contiguous failing page ranges) ---
    conf_min = _ocr_conf_min(cfg)
    confs = {
        p["page"]: p["ocr_conf"]
        for p in pages
        if p.get("source") == "ocr" and p.get("ocr_conf") is not None
    }
    failing = sorted(page for page, conf in confs.items() if conf < conf_min)
    for start, end in _contiguous_ranges(failing):
        outcomes.append(
            GateOutcome(
                passed=False,
                code="OCR_CONF",
                pages=(start, end),
                detail={
                    "conf_min": conf_min,
                    "page_confs": {str(p): confs[p] for p in range(start, end + 1)},
                },
            )
        )

    return outcomes


def text_layer_counts(ev: TextLayerEvidence) -> dict[str, Any]:
    """The evidence a text-layer reading records: COUNTS and rates only, never text."""
    return {
        "arabic_letters": ev.arabic_letters,
        "arabic_dominant": ev.arabic_dominant,
        "words": ev.words,
        "lexicon_hits": ev.lexicon_hits,
        "reversed_hits": ev.reversed_hits,
        "lexicon_hit_rate": round(ev.lexicon_hit_rate, 4),
        "reversed_rate": round(ev.reversed_rate, 4),
        "final_first_share": round(ev.final_first_share, 4),
        "pf_share": round(ev.pf_share, 4),
    }


#: OI-917: the ``detail["reason"]`` of the doc-scope ``ENCODING`` outcome :func:`gate_eml_mojibake`
#: emits (the U+FFFD-fraction ENCODING outcome of :func:`gate_a` carries no ``reason``).
MOJIBAKE_REASON = "mojibake"


@dataclass(frozen=True)
class EmlTextReading:
    """What :func:`gate_eml_mojibake` decided. At most one of the two is set: ``outcome`` is the
    doc-scope ``ENCODING`` quarantine (mojibake-shaped residue); ``degraded`` is the counts-only
    detail of an isolated-C1 residue the parse stage records as a DEGRADED region
    (``quarantine.ENCODING_RESIDUE``) instead (controller D-491)."""

    outcome: GateOutcome | None = None
    degraded: dict | None = None


def gate_eml_mojibake(pages: Sequence[dict], meta: dict | None) -> EmlTextReading:
    """OI-917 (owner R-142-292; controller D-491): the e-mail body's residual mojibake, graded
    by ONE classifier (:attr:`km.ingest.mojibake.MojibakeEvidence.verdict`) over two readings,
    the WORSE of which decides. E-MAIL ONLY (the parse stage's eml branch calls it): the row is
    the e-mail body, and no other format is judged by it.

    The readings: the identify-time one persisted in ``documents.meta.mojibake`` (taken on the
    repaired MIME decode, BEFORE the html conversion and the typography pass can collapse U+0085
    NEL as whitespace or delete U+00AD), and one of the stored page text itself, which also
    covers a body identified before this check existed. Counts only in the detail, never text.
    Not added to :func:`gate_a`, which every format runs."""
    readings: list[tuple[str, MojibakeEvidence]] = []
    persisted = (meta or {}).get("mojibake")
    if isinstance(persisted, dict):
        try:
            readings.append(
                (
                    "identify",
                    MojibakeEvidence(
                        c1_controls=int(persisted.get("c1_controls", 0)),
                        double_utf8_signatures=int(persisted.get("double_utf8_signatures", 0)),
                        mappable_non_ascii=int(persisted.get("mappable_non_ascii", 0)),
                    ),
                )
            )
        except (TypeError, ValueError):
            pass  # a malformed record is ignored; the canon reading still runs
    readings.append(
        ("canon", mojibake_evidence("\n\n".join(p.get("markdown") or "" for p in pages)))
    )
    # the worse verdict wins; on a tie the identify reading (listed first) is kept
    reading, evidence = max(readings, key=lambda r: VERDICT_RANK[r[1].verdict])
    detail = {"reason": MOJIBAKE_REASON, "reading": reading, **evidence.as_detail()}
    if evidence.verdict == VERDICT_QUARANTINE:
        return EmlTextReading(outcome=GateOutcome(passed=False, code="ENCODING", detail=detail))
    if evidence.verdict == VERDICT_DEGRADED:
        # review N1: a degraded reading's audit detail names the residue, not "mojibake"
        return EmlTextReading(degraded={**detail, "reason": ENCODING_RESIDUE_REASON})
    return EmlTextReading()


def gate_text_layer(
    pages: list[dict], *, active_set: Iterable[str]
) -> tuple[GateOutcome | None, dict | None]:
    """The NON-PDF text-layer check, at DOCUMENT scope (Farsi DESIGN §2.1.2; TC-FA-7).

    A non-PDF format has no per-page OCR route, so reversed-order Arabic-script text — criterion
    (a) under the frozen bars, inside the judged population — quarantines the DOCUMENT with
    ``FA_REVERSED_TEXT``. Returns ``(the failing outcome or None, the reading to record or
    None)``: a presentation-form-heavy document and reversed evidence outside the judged
    population are RECORDED and never quarantine.

    Reads the NATIVE pages only (an OCR transcript is not a text layer). ``(None, None)`` for
    every document with no Arabic-script finding and for every active set without a check —
    there the caller's outcomes are exactly what they were before this gate existed.
    """
    text = "\n\n".join(
        p.get("markdown") or "" for p in pages if (p.get("source") or "native") != "ocr"
    )
    got = check_text(text, active_set)
    if got is None:
        return None, None
    name, ev, v = got
    counts = text_layer_counts(ev)
    record = {"check": name, "scope": "document", "verdict": v.reason, **counts}
    if not v.route:
        return None, record
    return (
        GateOutcome(passed=False, code=FA_REVERSED_TEXT, detail={"check": name, **counts}),
        record,
    )


#: The document-scope code whose decision the ``figure`` stage may re-take (S75 seam 2).
COVERAGE_CODE = "PARSE_COVERAGE"


def split_deferred_coverage(
    outcomes: list[GateOutcome], figure_pages: Iterable[int]
) -> tuple[list[GateOutcome], GateOutcome | None]:
    """``(outcomes to act on now, the PARSE_COVERAGE outcome deferred to ``figure``)``.

    **The defect this exists for (S75 seam 2, OI-307).** ``PARSE_COVERAGE`` is a
    DOCUMENT-scope quarantine taken at ``parse`` (and at OCR completion) from the page
    markdown as it stands THERE — which, for a picture-only page, is a ``[[FIGURE …]]``
    token and nothing else. The A8 figure route exports that picture and the ``figure``
    stage transcribes it into canon one stage LATER, so the gate quarantines the document
    before the recovery it exists to make unnecessary has been attempted: a nameplate deck,
    a scanned poster or a slide of photographs ends at ``parse`` with zero chunks exactly as
    it did before A8, and no ``figure`` job is ever enqueued (measured live at the session-75
    deploy: ``c4-nameplate-deck-en.pptx``, audit row 136650).

    The deferral is deliberately NARROW — every clause is a guard that keeps today's
    semantics byte-identical for everything else:

    * ``outcomes`` is exactly the set the caller would ACT on to stop the chain (``parse``
      passes every failing outcome, ``ocr`` passes its doc-scope list — its region rows do
      not stop anything), and that set must be EXACTLY one doc-scope ``PARSE_COVERAGE``.
      A document that also fails ``ENCODING``/``GARBLED``, or that carries a stopping
      region outcome, quarantines NOW with the same last-write-wins code it gets today: no
      figure transcription rescues mojibake, and deferring a decision a second gate has
      already taken would only move the audit rows around;
    * the outcome must carry ``low_pages`` — the ``empty_document`` shape (a single page-0
      or wholly empty artifact set) has no page to carry a figure and is never deferred;
    * at least one LOW page must be in ``figure_pages`` — the 1-based pages carrying at
      least one exported figure, which the caller reads off its own ``PageText`` set. A
      figure-less
      low-coverage document therefore takes the identical decision, in the identical place,
      with the identical audit row, and never reaches the re-check.

    Pure (no DB, no config): the caller records the deferral and the ``figure`` stage
    re-evaluates the SAME ``gate_a`` over the SAME page set once the transcriptions are in
    the markdown — so a deck whose pictures transcribe stays active, and one whose pictures
    are refused or held back by the chart guard is quarantined with the detail it has today.
    """
    failing = [o for o in outcomes if not o.passed]
    if len(failing) != 1 or failing[0].pages is not None or failing[0].code != COVERAGE_CODE:
        return outcomes, None
    coverage = failing[0]
    low = {int(p) for p in (coverage.detail.get("low_pages") or ())}
    if not low:
        return outcomes, None
    figured = {int(p) for p in figure_pages}
    if not (low & figured):
        return outcomes, None
    return [o for o in outcomes if o is not coverage], coverage


def doc_scope_coverage(outcomes: list[GateOutcome]) -> GateOutcome | None:
    """The failing doc-scope ``PARSE_COVERAGE`` outcome in ``outcomes``, or ``None``.

    The ``figure`` stage's half of :func:`split_deferred_coverage`: it re-runs ``gate_a``
    over the rewritten pages and acts on this ONE code only. Every other code the re-run
    might now report is out of scope — those decisions were already taken (and passed) by
    the stage that deferred, over text that is unchanged apart from the figure fences, and
    a fence body has never been gated by ``ENCODING``/``GARBLED`` (it enters canon after
    both, exactly as today).
    """
    for o in outcomes:
        if not o.passed and o.pages is None and o.code == COVERAGE_CODE:
            return o
    return None


# --- R-120-3 (b) as ruled: region-held coverage (R-122-10) with a good-page floor (R-125-1) -----

#: The km.toml table of the region-hold lever: ``[gates_ingest.region]``. km.toml-ONLY — the subtree is
#: in ``config.ADMIN_EDITABLE_EXCLUDE_PREFIXES``, so an admin PUT can never move it.
REGION_LEVER_TABLE = "gates_ingest.region"
_REGION_LEVER_KEYS = frozenset({"enabled", "min_good_pages"})


@dataclass(frozen=True)
class RegionLever:
    """``[gates_ingest.region]``: ``enabled`` (default False — today's rule byte for byte) and
    ``min_good_pages`` (R-125-1: a document returns iff it keeps at least this many GOOD pages; the
    ruled value is 1)."""

    enabled: bool = False
    min_good_pages: int = 1


def region_lever(toml: dict) -> RegionLever:
    """Read and STRICTLY validate ``[gates_ingest.region]`` from a full km.toml dict.

    Absent table ⇒ :class:`RegionLever` defaults (OFF). A non-table value, an unknown key, a
    non-bool ``enabled`` or a ``min_good_pages`` that is not an int >= 1 (``bool`` refused —
    ``isinstance(True, int)`` is True) raises ``ValueError`` naming the table: every stage that reads
    it reads it at STAGE START, so a misconfigured lever fails every document loudly instead of
    silently running one branch.
    """
    gi = toml.get("gates_ingest")
    raw = gi.get("region") if isinstance(gi, dict) else None
    if raw is None:
        return RegionLever()
    if not isinstance(raw, dict):
        raise ValueError(f"[{REGION_LEVER_TABLE}] must be a table, got {raw!r}")
    unknown = set(raw) - _REGION_LEVER_KEYS
    if unknown:
        raise ValueError(f"[{REGION_LEVER_TABLE}] unknown key(s) {sorted(unknown)}")
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError(f"[{REGION_LEVER_TABLE}] enabled must be a bool, got {enabled!r}")
    mgp = raw.get("min_good_pages", 1)
    if isinstance(mgp, bool) or not isinstance(mgp, int) or mgp < 1:
        raise ValueError(f"[{REGION_LEVER_TABLE}] min_good_pages must be an int >= 1, got {mgp!r}")
    return RegionLever(enabled=enabled, min_good_pages=mgp)


def ocr_failure_code(page: dict, conf_min: float) -> str | None:
    """The OCR failure code a page's OWN artifact flags — the same derivations ``ocr.py`` turns into
    region rows (``OCR_NO_TEXT`` / ``OCR_RUNAWAY`` / ``OCR_NEAR_BLANK``) plus ``OCR_CONF`` (an OCR page
    under ``[ocr].conf_min``, :func:`gate_a`'s own region rule). ``ocr_sentinel_inline`` is NOT one:
    ``ocr.py`` writes no region for it (plan pcov p01: counting it disagreed with ``km.doc_regions``)."""
    if page.get("ocr_abstained"):
        return "OCR_NO_TEXT"
    if page.get("ocr_runaway"):
        return "OCR_RUNAWAY"
    if page.get("ocr_near_blank"):
        return "OCR_NEAR_BLANK"
    conf = page.get("ocr_conf")
    if page.get("source") == "ocr" and conf is not None and conf < conf_min:
        return "OCR_CONF"
    return None


@dataclass(frozen=True)
class CoverageDecision:
    """What the coverage family decided over ONE page set (:func:`coverage_family`).

    * ``outcomes`` — :func:`gate_a`'s full list over the same pages (callers act on its other
      doc-scope codes exactly as today);
    * ``trigger`` — today's doc-scope ``PARSE_COVERAGE`` outcome, or None (today's rule passed);
    * ``doc_outcome`` — the doc-scope verdict to APPLY (None ⇒ the document is not quarantined for
      coverage). Lever OFF, a native document or the zero-good branch: today's outcome (its detail
      gains ``region_rule`` in the zero-good branch only);
    * ``held`` — one ``COVERAGE_HELD`` region outcome PER PAGE (empty unless the document returns);
    * ``detail`` — the region-rule reading (the ``documents.meta.coverage_region`` carrier), or None
      when the region rule did not run.
    """

    outcomes: tuple[GateOutcome, ...]
    trigger: GateOutcome | None
    doc_outcome: GateOutcome | None
    held: tuple[GateOutcome, ...] = ()
    detail: dict | None = None


def coverage_family(
    pages: list[dict],
    toml: dict,
    *,
    lever: RegionLever | None = None,
    active_set: frozenset[str] | None = None,
) -> CoverageDecision:
    """THE seam of plan pcov (D6a): the coverage decision over one COMPLETE page set, called by the
    OCR commit, the figure re-take and the offline demonstration driver alike.

    ``toml`` is the full km.toml dict (``[gates_ingest]`` + ``[gates_ingest.region]`` + ``[ocr].conf_min``).
    The trigger is TODAY's rule, unchanged (:func:`gate_a`'s doc-scope ``PARSE_COVERAGE``: LOW/judged >
    ``coverage_doc_fraction``). The region rule runs only when the lever is ON, the trigger fired with a
    page reading (``low_pages`` — never the ``empty_document`` shape) and at least one JUDGED page is
    OCR-routed (R-120-3 (b) "for OCR documents"; a native document keeps today's rule). Then
    (R-122-10): every LOW judged page carrying NO OCR failure code is held, one region per page; a LOW
    page that already carries an OCR code keeps its own region row and gets no second one. Floor
    (R-125-1, a COUNT): ``good_pages`` = judged pages that are neither LOW nor OCR-coded; the document
    returns iff ``good_pages >= min_good_pages``, else today's doc-scope verdict stands.

    Pure: no DB, no I/O. ``lever`` overrides the toml's table (the demonstration driver stamps it).
    """
    lv = lever if lever is not None else region_lever(toml)
    outcomes = tuple(gate_a(pages, toml, active_set=active_set))
    trigger = doc_scope_coverage(list(outcomes))
    today = CoverageDecision(outcomes=outcomes, trigger=trigger, doc_outcome=trigger)
    if not lv.enabled or trigger is None or "low_pages" not in trigger.detail:
        return today
    judged = [p for p in pages if (p.get("page") or 0) >= 1 and not p.get("coverage_exempt")]
    if not any(p.get("source") == "ocr" for p in judged):
        return today
    low = {int(p) for p in trigger.detail["low_pages"]}
    conf_min = _ocr_conf_min(toml)
    coded = {int(p["page"]): c for p in judged if (c := ocr_failure_code(p, conf_min))}
    held_pages = sorted(p for p in low if p not in coded)
    good = [p for p in judged if int(p["page"]) not in low and int(p["page"]) not in coded]
    returned = len(good) >= lv.min_good_pages
    detail = {
        "rule": "R-122-10/R-125-1",
        "trigger_low": len(low),
        "judged": len(judged),
        "held_pages": held_pages if returned else [],
        "ocr_coded_low": sorted(p for p in low if p in coded),
        "good_pages": len(good),
        "min_good_pages": lv.min_good_pages,
        "verdict": "returned" if returned else "doc_scope",
    }
    if not returned:
        doc = replace(trigger, detail={**trigger.detail, "region_rule": detail})
        return CoverageDecision(outcomes=outcomes, trigger=trigger, doc_outcome=doc, detail=detail)
    chars = {int(p["page"]): len(p.get("markdown") or "") for p in judged}
    held = tuple(
        GateOutcome(
            passed=False,
            code=COVERAGE_HELD,
            pages=(p, p),
            detail={
                "rule": "R-122-10/R-125-1",
                "page_chars": chars.get(p, 0),
                "threshold_chars": trigger.detail.get("threshold_chars"),
                "good_pages": len(good),
            },
        )
        for p in held_pages
    )
    return CoverageDecision(
        outcomes=outcomes, trigger=trigger, doc_outcome=None, held=held, detail=detail
    )


#: R-147-25 (owner, answering A3: "make English an exception to this rule, i.e. don't hide an English language page
#: found within a non-English document, but continue hiding other cases"; controller D-1750): the page languages an
#: OCR_LANG_MISMATCH never holds. An ENGLISH OCR page inside a non-English document (on the s147 store: English
#: abstracts / reference lists at the end of Persian and Russian papers, W1-1 FINDINGS 2.4) stays a normal page —
#: it is still held by every other OCR region code (runaway, confidence, near-blank, ...), which are separate
#: regions. A foreign page inside an English document, and any other pair, is held as before. Known cost, stated: a
#: non-English page whose OCR reading detects as English is admitted too (the fenced-Han F-12 class; a mis-read
#: picture); ``ocr_lang_mismatch_admitted`` (the census marker in ``documents.meta``) is how a census finds them.
#: No lever: the owner's ruling is the behaviour (DEP.02 / DEP.11 ask for none).
LANG_MISMATCH_ADMITTED_LANGUAGES: frozenset[str] = frozenset({"en"})


def _lang_mismatch_pages(
    doc_language: str, ocr_pages_langs: dict[int, str], active: frozenset[str]
) -> tuple[list[int], list[int]]:
    """(held, admitted) pages of the M13 contradiction rule, one reading for both
    (:func:`gate_a_lang`, :func:`ocr_lang_mismatch_admitted`)."""
    if doc_language not in active:
        return [], []
    contradicting = sorted(
        page for page, lang in ocr_pages_langs.items() if lang in active and lang != doc_language
    )
    admitted = [p for p in contradicting if ocr_pages_langs[p] in LANG_MISMATCH_ADMITTED_LANGUAGES]
    held = [p for p in contradicting if ocr_pages_langs[p] not in LANG_MISMATCH_ADMITTED_LANGUAGES]
    return held, admitted


def ocr_lang_mismatch_admitted(
    doc_language: str,
    ocr_pages_langs: dict[int, str],
    *,
    active: frozenset[str] = frozenset(DEFAULT_ACTIVE),
) -> dict[int, str]:
    """R-147-25: {page: language} of the OCR pages :func:`gate_a_lang` would have held before the
    English exception and now admits — the pages behind the ``ocr_lang_mismatch_admitted`` marker."""
    _held, admitted = _lang_mismatch_pages(doc_language, ocr_pages_langs, active)
    return {p: ocr_pages_langs[p] for p in admitted}


def gate_a_lang(
    doc_language: str,
    ocr_pages_langs: dict[int, str],
    *,
    active: frozenset[str] = frozenset(DEFAULT_ACTIVE),
) -> list[GateOutcome]:
    """OCR_LANG_MISMATCH (M13): OCR-sourced pages whose detected language contradicts the
    document language. Only a confident ACTIVE-vs-ACTIVE disagreement is a contradiction —
    `mixed`, `und`, and any language outside the active set never fire on either side. A German
    document with German pages is not a mismatch; it is a document we do not gate. Region-scoped
    over contiguous failing page ranges.

    R-147-25 (D-1750): an ENGLISH page in a non-English document is NOT held
    (:data:`LANG_MISMATCH_ADMITTED_LANGUAGES`; :func:`ocr_lang_mismatch_admitted` names it); it
    also splits a held range around it."""
    failing, _admitted = _lang_mismatch_pages(doc_language, ocr_pages_langs, active)
    return [
        GateOutcome(
            passed=False,
            code="OCR_LANG_MISMATCH",
            pages=(start, end),
            detail={
                "doc_language": doc_language,
                "page_langs": {str(p): ocr_pages_langs[p] for p in range(start, end + 1)},
            },
        )
        for start, end in _contiguous_ranges(failing)
    ]


def content_chunk_count(drafts: Sequence[Any]) -> int:
    """Gate B's NUMERATOR: the CONTENT chunks of a document (OI-349, W8-3 lane G).

    A content chunk is a draft that is none of:

    * a ``visual`` reference — one ~94-char chunk per EXPORTED FIGURE since A8 (D-IMPL-259);
    * a ``figure-text`` fence body (``figure_derived``) — a hard packing boundary since D-IMPL-260;
    * a ``[[GRAPHIC-DROPPED …]]`` marker (``graphic_dropped``) — a CANON RECORD, never a search or
      embed unit (OI-323 / D-IMPL-272; CLAUDE.md's standing rule is to count chunks with NOT
      ``graphic_dropped``). Counting canon bookkeeping in a content ratio is counting the wrong thing;
      this exclusion goes beyond OI-349's literal wording and was ruled in by the controller (Q5).

    Why: E-final E-16 quarantined four figure-rich documents at 15.10–17.67 chunks/page against the
    [0.2, 15] band while their TEXT chunks/page were 7.0–9.75 — one visual chunk plus one fence per
    figure (281/38/35/17 figures) had turned the gate into a figure counter. Cost: 0 claims from four
    documents and 1,170 hidden chunks, 93 % of the whole quarantine chunk cost.

    The ALTERNATIVE the row offered — "merge fences with their page" — is NOT taken: it regroups the
    numerator per page, which the gate has no shape for, and no census can reconstruct it from the
    stored columns.

    ⚠ This rule excludes EVERY ``visual`` draft, while the DB-side twin in ``quarantine.py`` excludes
    only ``kind = 'visual' AND image_path IS NOT NULL``. The two nest but are not equal, so the OI-349
    census reports ``visual_with_image`` and ``visual_without_image`` separately and a reading can be
    reconciled to this rule.

    OI-468 (S117-Q037, W9-A A-2): this count is UNCHANGED and is still what ``gate_b``'s
    ``chunk_count`` and its low-bound exemption read. The chunk stage now ALSO passes
    ``chunk.searchable_figure_text_count`` (figure-text bodies the INSERT lands retrievable —
    never the visual references) through ``gate_b``'s ``searchable_figure_text`` keyword, which
    the RATIO adds. The "DB-side twin" above is the region-clear predicate in ``quarantine.py``;
    it is an input to "searchable", not a Gate B numerator, and does not move.
    """
    return sum(1 for d in drafts if is_content_chunk(d))


def is_content_chunk(d: Any) -> bool:
    """One draft's membership in :func:`content_chunk_count` (the ONE predicate; OI-1327 reuses it
    for the held-page count the chunk stage passes as ``gate_b(held_content_chunks=...)``)."""
    return (
        getattr(d, "kind", "text") != "visual"
        and not getattr(d, "figure_derived", False)
        and not getattr(d, "graphic_dropped", False)
    )


def gate_b(
    chunk_count: int,
    page_count: int | None,
    cfg: dict,
    *,
    drafts: Sequence[Any] | None = None,
    searchable_figure_text: int | None = None,
    held_content_chunks: int = 0,
    held_pages: int = 0,
) -> GateOutcome:
    """CHUNK_STATS: chunks/page outside the inclusive [min, max] band.
    Skipped (passes) when page_count is unknown or zero (non-paginated docs).

    ``chunk_count`` is the CONTENT-chunk count (:func:`content_chunk_count`) — the caller selects, so
    this stays a pure arithmetic gate. ``drafts`` is optional and PURELY for the audit row: it lets
    the verdict say what it counted and what it left out. Without it the ``detail`` is byte-identical
    to the pre-OI-349 gate, so every other caller and test is unmoved.

    The band ``[chunks_per_page_min, chunks_per_page_max]`` is a km.toml lever VALUE and this lane
    does not move it (charter §3 / ruling Q7); whether 15 is still the right ceiling for a content
    numerator is a reading handed to the owner.

    **The LOW-BOUND EXEMPTION (OI-349 residual, D-IMPL-295 ruling 2)**: when ``drafts`` is supplied,
    ``chunk_count`` is 0 and at least one draft is ``figure_derived``, the low bound is skipped and
    only the high bound applies; the verdict records ``low_bound_exempt``. Without ``drafts`` the
    behaviour is byte-identical to before. See the inline note below.

    **SEARCHABLE FIGURE TEXT (OI-468, S117-Q037, W9-A A-2)**: ``searchable_figure_text`` is the
    count from ``chunk.searchable_figure_text_count`` (figure-text drafts the INSERT lands
    retrievable on an un-hidden document). When given (``drafts`` required), the RATIO is
    ``(chunk_count + searchable_figure_text) / page_count`` — a document whose content IS its
    recovered figure text is not "too few chunks" — while ``chunk_count`` stays the CONTENT count
    and the low-bound exemption keeps reading it, exactly as D-IMPL-295 ruling 2 rules ("when
    ``content_chunk_count == 0`` AND the document carries >= 1 ``figure_derived`` draft, SKIP the
    LOW bound and apply only the HIGH bound"; Fable r1 MAJOR-1: re-keying it on the sum would
    quarantine a sparse figure-only document). The ``visual`` references are never counted (OI-349 /
    E-16). Without the keyword the arithmetic and the ``detail`` are byte-identical to before.

    **THE HIGH BOUND COUNTS TEXT CHUNKS ONLY (R-147-21, owner option (b); controller D-1745)**: the
    LOW bound reads the combined ratio above (picture descriptions count, so a document is not held
    as too short for the wrong reason: S117-Q037), while the HIGH bound ``chunks_per_page_max``
    reads ``chunk_count / page_count`` — the CONTENT count alone. Before, the high bound read the
    combined ratio (OI-468's choice), and a one-slide deck with 18 pictures (5 content + 17
    picture descriptions = 22.0 per page) was held as a chunker pathology it is not (W1-1 FINDINGS
    1.2). Consequence, stated: a document whose content count is 0 (the low-bound-exempt
    figure-only genre) has no upper limit from this gate; the figure stage's own per-page cap
    (``[figures].max_figures_per_page``) is its bound. When a picture description was counted the
    ``detail`` also carries ``chunks_per_page_text`` (the high-bound reading); with none (every
    text-only document, ``searchable_figure_text`` 0 or absent) the two readings are equal and the
    verdict and ``detail`` are byte-identical to before. The band VALUES do not move.

    **HELD PAGES DO NOT DECIDE THE DOCUMENT (OI-1327, owner R-147-283 D6)**: ``held_content_chunks``
    is how many of ``chunk_count``'s content chunks sit on a held page, and ``held_pages`` how many
    pages a hold covers (the chunk stage counts both over ``chunk._chunk_boundary_regions``: every
    open quarantined row plus an ACCEPTED OCR-failure row, OI-1348, so a re-chunk after a
    region-accept does not re-trip). The HIGH bound then reads only the content the document ADMITS
    over the pages it admits, never above today's reading: ``min(chunk_count / page_count,
    (chunk_count - held_content_chunks) / max(page_count - held_pages, 1))`` (review MINOR-1: held
    pages must not dilute fragmentation on the admitted ones). Why: an OCR_RUNAWAY page is
    already held at region scope and yields no claim, yet one such page (739 chunks of ~8 tokens,
    a looping transcript of numbered headings) read 26.6 chunks/page and quarantined a 29-page
    document; without it the document reads ~1.1. Deliberately ONE-DIRECTIONAL: only the high
    bound reads the held count, and its reading is capped at today's, so the change can only
    turn a CHUNK_STATS failure into a pass, never a pass into a failure (the LOW bound and its
    figure-only exemption keep today's count: dropping held chunks there would newly hold a short
    scan with several held pages). The gate's purpose stands: a document fragmented on the pages
    it admits still fails, and when NO content would land outside a held page (every content
    chunk is held), or when the admitted content alone would fail the LOW bound, the high bound falls
    back to today's reading, so the exclusion can never admit a document on the strength of having
    hidden (nearly) all of it (``detail.held.fallback``). With
    ``held_content_chunks`` 0 (every caller but the chunk stage, and every document without a held
    page) the verdict and ``detail`` are byte-identical to before; otherwise ``detail`` gains a
    ``held`` key with the count and the high-bound reading.
    """
    if not 0 <= held_content_chunks <= max(chunk_count, 0):
        raise ValueError(
            f"gate_b: held_content_chunks={held_content_chunks} outside [0, chunk_count={chunk_count}]"
        )
    if not 0 <= held_pages <= max(page_count or 0, 0):
        raise ValueError(f"gate_b: held_pages={held_pages} outside [0, page_count={page_count}]")
    if searchable_figure_text is not None and drafts is None:
        raise ValueError(
            "gate_b: searchable_figure_text requires drafts (the audit detail keys it)"
        )
    if not page_count:
        return GateOutcome(passed=True, detail={"skipped": "no_page_count"})
    lo = float(_cfg(cfg, "chunks_per_page_min", 0.2))
    hi = float(_cfg(cfg, "chunks_per_page_max", 15))
    ratio = (chunk_count + (searchable_figure_text or 0)) / page_count
    # R-147-21 (D-1745): the HIGH bound reads the text (content) chunks alone; equal to `ratio`
    # whenever no picture description was counted, so a text-only document is unmoved.
    text_ratio = chunk_count / page_count
    detail: dict = {"chunks_per_page": round(ratio, 4), "bounds": [lo, hi]}
    if searchable_figure_text:
        detail["chunks_per_page_text"] = round(text_ratio, 4)
    if drafts is not None and searchable_figure_text is not None:
        # Fable r1 MINOR-1: key every figure — a figure text the ratio COUNTED is never reported
        # as excluded. `figure_text_unsearchable` = figure-text drafts (figure_derived, not a
        # visual reference, not a drop marker) the count left out (a non-exempt region hid them).
        figure_text_all = sum(
            1
            for d in drafts
            if getattr(d, "figure_derived", False)
            and getattr(d, "kind", "text") != "visual"
            and not getattr(d, "graphic_dropped", False)
        )
        detail["counted"] = {
            "content_chunks": chunk_count,
            "searchable_figure_text": searchable_figure_text,
        }
        detail["excluded"] = {
            "visual": sum(1 for d in drafts if getattr(d, "kind", "text") == "visual"),
            "figure_text_unsearchable": figure_text_all - searchable_figure_text,
            "graphic_dropped": sum(1 for d in drafts if getattr(d, "graphic_dropped", False)),
        }
    elif drafts is not None:
        detail["counted"] = "content_chunks"
        detail["excluded"] = {
            "visual": sum(1 for d in drafts if getattr(d, "kind", "text") == "visual"),
            "figure_derived": sum(1 for d in drafts if getattr(d, "figure_derived", False)),
            "graphic_dropped": sum(1 for d in drafts if getattr(d, "graphic_dropped", False)),
        }
    if drafts is not None:
        # OI-349 residual / D-IMPL-295 ruling 2 (W8-3 lane H): the LOW-BOUND EXEMPTION.
        # A document whose ONLY content is a recovered figure is a GENRE, not a chunker
        # pathology: the figure route already treated it as recoverable, and the content
        # numerator (OI-349, lane G) then reads 0, which trips `chunks_per_page_min`. On the
        # E-final store that is exactly one ACTIVE document
        # (`ukraine_en_zaporizhzhia-iaea-wikinews.png`: one `visual` reference + one
        # `figure-text` fence on one page), and the re-ingest would quarantine it.
        #
        # The exemption is bound to `chunk_count == 0` AND at least one `figure_derived`
        # draft. It is NOT "has figures": a non-zero content count with figures is unexempt,
        # and a zero count with NO figure-derived draft (a drop-marker-only document, or a
        # `visual` draft carrying no image path — the numerator excludes EVERY visual draft
        # while `figure_derived` requires an image path, `chunk.py:774`) still quarantines.
        #
        # ⚠ It reads `drafts`, which until now was audit-only, so a caller that passes no
        # drafts gets today's behaviour byte for byte — the fail-safe direction: an unknown
        # draft set never grants an exemption. The exemption never touches the HIGH bound; since
        # R-147-21 (D-1745) that bound reads the CONTENT count alone, so an exempt document
        # (content 0) cannot trip it — the figure stage's per-page cap bounds that genre.
        #
        # OI-468 (Fable r1 MAJOR-1): `chunk_count` here is the CONTENT count even when
        # `searchable_figure_text` is given — the ruled predicate is `content_chunk_count == 0`,
        # never "content + figure text == 0".
        #
        # The refused alternatives stay refused: (b) lowering `chunks_per_page_min` is a
        # lever VALUE, (c) accepting the quarantine was ruled against.
        if chunk_count == 0 and any(getattr(d, "figure_derived", False) for d in drafts):
            detail["low_bound_exempt"] = "figure_only_document"
            lo = 0.0
            detail["bounds"] = [lo, hi]
    if held_content_chunks:
        # OI-1327: the HIGH bound reads the ADMITTED content only (one-directional; see the docstring).
        # The relief applies only when the ADMITTED content is itself in band at the low end: held chunks must not
        # satisfy the low bound while being excused from the high one (one admitted chunk on 29 pages plus a held
        # runaway page would otherwise pass). Either fallback keeps today's high-bound reading.
        admitted = chunk_count - held_content_chunks
        held: dict = {"content_chunks": held_content_chunks}
        if admitted <= 0:
            held["fallback"] = "no_admitted_content"
        elif (admitted + (searchable_figure_text or 0)) / page_count < lo:
            held["fallback"] = "admitted_below_low_bound"
        else:
            held["pages"] = held_pages
            text_ratio = min(text_ratio, admitted / max(page_count - held_pages, 1))
            held["chunks_per_page_text_admitted"] = round(text_ratio, 4)
        detail["held"] = held
    if lo <= ratio and text_ratio <= hi:
        return GateOutcome(passed=True, detail=detail)
    return GateOutcome(passed=False, code="CHUNK_STATS", detail=detail)


def gate_d(vectors: list[tuple[uuid.UUID, list[float]]]) -> list[GateOutcome]:
    """EMBED_NAN: non-finite components or zero-norm vectors, per chunk."""
    outcomes: list[GateOutcome] = []
    for chunk_id, vector in vectors:
        if any(not math.isfinite(v) for v in vector):
            reason = "nan"
        elif not any(v != 0.0 for v in vector):
            reason = "zero_norm"
        else:
            continue
        outcomes.append(
            GateOutcome(
                passed=False,
                code="EMBED_NAN",
                detail={"chunk_id": str(chunk_id), "reason": reason},
            )
        )
    return outcomes
