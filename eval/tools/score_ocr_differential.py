#!/usr/bin/env python
"""T-G2 — the differential-OCR scorer: score the OCR path as a *divergence*, not as
agreement with a hand transcription.

Plan: ``docs/plans/session-16/2026-07-28-run-corpus-machine-gold-plan.md`` §2.2
(mechanism **(b)**, the three channels), task **T-G2**, gap **G-d**, owner decisions
**D-4** (ingest both halves) / **D-11** (exclude ``week-1-slides``) / **D-12**
(synthetic and real are NEVER pooled).
Gold: ``eval/real/gold/ocr-differential/`` (T-S4) — 70 pairs / 69 scorable / 910 CER pages.

Why this is a standalone tool and not a ``km-eval`` suite (the integration-shape decision)
------------------------------------------------------------------------------------------

The plan hands T-G2 three channels.  Only channel (i) is item-level; (ii) needs km's
canonical text and the real ``locate_span``; (iii) needs the **post-run database**.
``km-eval`` is a *pre-ingest, item-level* harness (gap **G-h** exists precisely because it
has no corpus-level scorer), so two of the three channels have nowhere to live in it.  On
top of that, wiring this suite into ``km-eval`` costs four ``src/km/evalx`` edits and one
of them is actively harmful:

* ``goldset.SuiteManifest.suite`` is a closed ``Literal`` that does not contain
  ``"ocr-differential"``, and ``goldset.load_suite`` reads ``*.jsonl`` — this gold is a
  ``pairs.json`` registry (deliberately: inlining 910 transcripts would breach **NFR-1**
  the moment the tree was committed);
* ``goldset.OCRPage.stratum`` is a closed ``Literal`` without ``"differential"``;
* ``runner._OCR_STRATA`` + ``runner.volume_floor_violations`` (``runner.py:779-783``)
  enforce ≥10 items per stratum and ≥60 total.  **Adding a seventh stratum raises the
  implied total floor 60 → 70 while the six existing strata live in a DIFFERENT gold root**
  (``eval/gold/ocr/``, 67 synthetic items).  A naive ``for stratum in _OCR_STRATA`` loop
  makes *both* suites unsatisfiable — verified by T-S4 and restated in its README §5.

So: **standalone, T-G1-style, read-only.**  It reuses the real scoring primitives rather
than reimplementing them —

* ``km.evalx.scoring.ocr._score_page`` for CER / word accuracy (called through a
  duck-typed page record: ``_score_page`` touches only ``.id`` / ``.transcript`` /
  ``.tables``, so no ``Literal`` has to be widened.  ``test_score_page_contract_is_pinned``
  fails if that ever stops being true);
* ``build_reference_text.sample_spans`` + ``km.evalx.adapters_live_retrieval.locate_span``
  for channel (ii) — the same two calls ``build_reference_text --divergence`` makes.  It is
  called here rather than shelled out to because ``measure_divergence`` requires every
  reference text to already exist as a file under ``eval/real/corpus/``, and the scan halves'
  references (the interesting half) are not built there yet — T-M1 owes them.  The
  measurement is identical; only the input plumbing differs.

READ-ONLY by construction, three times over
-------------------------------------------
The engine is built with ``-c default_transaction_read_only=on``, every connection
re-``SET``s it, and the connection carries SQLAlchemy's ``postgresql_readonly`` execution
option.  No writes, no model plane, no gold mutation.

The three channels (§2.2)
-------------------------

``C1`` **CER, per page** — gold page text is ``scan-transcripts/<slug>/<n>.txt``
(``render_scan_sim.extract_page_text`` emitted it from the *same* PDF that was rasterized,
so page alignment is correct by construction); the prediction is
``read_pagetexts(derived, <scan sha256>)``.  Denominator = the suite's **910** scorable
reference pages, stratified by ``degradation_tier``.  Reported as
``cer`` / ``word_accuracy``; ``table_cell_f1`` is deliberately never computed (the
references are ``pdftotext`` output, not GFM — a table metric against them would be noise).

``C2`` **Span-locatability** — sample spans from an engine-independent reference and run
the real ``locate_span`` against km's canonical text (``derived/canon/<sha>.txt``).  This
is the OI-47 content-loss class.  Reported per role (digital / scan), per tier, per ``via``.

``C3`` **Claim-level differential** — the two halves have identical ground truth by
construction, so the scan half's claim set measured against the digital half's *is* the
pipeline-level OCR quality curve, with zero gold authoring.  Two products: (a) per-tier
claim recall, both **strict** (same ``entity_id`` — the resolver linked the halves) and
**surface** (normalized surfaces, resolver-independent); (b) every tension whose poles
trace to both halves of one pair — a ``hard`` one there is an OCR-or-extraction defect by
construction and is an **ALARM** row.

Nothing aborts and nothing is silently skipped
----------------------------------------------
Every page and every pair that leaves a denominator leaves it **by a named class**, and the
report reconciles the counts against ``dispositions.json``:

* ``pair-excluded`` / ``transcript-less-document`` / ``blank-transcript-page`` /
  ``pages-beyond-render-cap`` — the four T-S4 classes.  Blank pages matter mechanically:
  ``scoring.ocr._score_page`` **raises** on an empty gold transcript, so carrying them would
  abort the suite rather than skew it;
* ``not_in_db`` / ``quarantined`` / ``no_pagetext`` / ``canon_missing`` /
  ``reference_unavailable`` — states of *this* run, not of the gold.  An un-ingested
  document is a **labeled state, never a CER of 1.0**;
* ``cap_unscopable`` — channel (iii)'s own class.  A capped pair whose digital half has no
  page numbers at all (html / txt / mhtml have ``chunks.page IS NULL`` by design — 18 of
  the 69 pairs) cannot be scoped to pages ``1..pages_emitted``.  Those pairs are scored
  anyway but reported in their own slice and labeled a **lower bound** (the digital half
  carries content the scan half was never given the chance to see).  They are not in the
  headline.

D-12 / trust
------------
This suite is **T2 / DIFFERENTIAL (bounded)** — truth is "the born-digital run", which is
itself unmeasured.  Every number is directional: it measures the delta the OCR path
introduces and cannot say the digital run was right.  The 30 synthetic D5 scans are the T1
calibration control and live in T-G1's report; ``pool_guard`` refuses any arm key that
would combine them with these (plan §2.2 / §5 D-12).

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    python eval/tools/score_ocr_differential.py --out-dir eval/reports/session-20/tg2
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

#: OI-312: the frozen gold registries record ABSOLUTE paths naming the checkout they were
#: authored in (``/home/user/source/agentkm/eval/synthetic-run/…``). The registries are
#: content-hashed, so the data cannot be hand-edited — every reader re-roots instead, or the
#: same gate reads differently in every worktree (and silently reads ANOTHER checkout's bytes
#: whenever that checkout happens to exist on the machine).
#:
#: The contract is POSIX-absolute-or-repo-relative, and re-rooting is REFUSED unless one of
#: three anchors identifies the recorded root — never the cwd, and never a guess:
#:
#: 1. this checkout (``REPO_ROOT``);
#: 2. the INNERMOST prefix that is itself an agentkm checkout. The marker is ``km.toml``, not
#:    ``.git``: a dotfiles repo at ``/home/user`` would otherwise make every recorded path
#:    re-root to ``source/agentkm/eval/…``, and the real differential registry records
#:    ``raw_path`` under the neighbouring ``corpus-prep`` project — the day that project is
#:    ``git init``-ed, a ``.git`` marker would silently re-root its three digital halves onto
#:    THIS repo and turn them into ``reference_unavailable``, in the main checkout too;
#: 3. the repository's own top-level LAYOUT, and only where the candidate names a real layout
#:    position (``REPO_ROOT/<first>/<second>`` is a directory). A bare "some component is
#:    called src/docs/models" rule re-roots ``/srv/km/derived/docs/x.pdf``, ``/tmp/src/x.py``
#:    and ``~/models/x.bin`` onto this checkout, which is the same silent-misread class
#:    OI-312 was filed against.
_REPO_MARKER = "km.toml"


def repo_relative_path(path: str | os.PathLike[str]) -> Path:
    """The repository-relative form of a path RECORDED IN A FROZEN ARTEFACT (OI-312).

    Raises ``ValueError`` naming the path when it is not POSIX, carries ``..``, or cannot be
    anchored — a caller that wants a lenient answer uses :func:`resolve_recorded_path`.
    """
    raw = os.fspath(path)
    if "\\" in raw or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(
            f"recorded path {raw!r} is not POSIX — the artefact contract is a POSIX-absolute "
            f"or repo-relative path (OI-312)"
        )
    p = Path(raw)
    if ".." in p.parts:
        raise ValueError(
            f"recorded path {raw!r} carries a '..' component — a recorded path is a location, "
            f"not a traversal; fix the writer (OI-312)"
        )
    if not p.is_absolute():
        return p
    if p.is_relative_to(REPO_ROOT):
        return p.relative_to(REPO_ROOT)
    parts = p.parts
    # anchor 2: innermost checkout wins — a marker higher up must never capture a path that
    # belongs to a checkout further down.
    for i in range(len(parts) - 1, 0, -1):
        if (Path(*parts[:i]) / _REPO_MARKER).is_file():
            return Path(*parts[i:])
    # anchor 3: leftmost candidate that names a real layout position in THIS checkout.
    for i in range(1, len(parts)):
        candidate = parts[i:]
        if len(candidate) >= 2:
            if (REPO_ROOT / candidate[0] / candidate[1]).is_dir():
                return Path(*candidate)
        elif (REPO_ROOT / candidate[0]).exists():
            return Path(*candidate)
    raise ValueError(
        f"recorded path {raw!r} is not inside any repository checkout — it cannot be "
        f"re-rooted onto {str(REPO_ROOT)!r} (OI-312)"
    )


def resolve_recorded_path(path: str | os.PathLike[str]) -> Path:
    """Same, resolved against THIS checkout; a path outside the repo is returned unchanged.

    Unchanged is the RIGHT answer for the real differential registry's corpus-prep halves:
    they are a neighbouring project's files, not this repo's, and re-rooting them would lose
    them.
    """
    try:
        return REPO_ROOT / repo_relative_path(path)
    except ValueError:
        return Path(path)


__all__ = [
    "DEGRADATION_TIERS",
    "MIN_SLICE_COVERAGE",
    "RUNAWAY_CER",
    "DiffPage",
    "DiffSuite",
    "PairClaimOutcome",
    "aggregate_cer_pages",
    "aggregate_locatability",
    "claim_key",
    "differential_recall",
    "excluded_pages_by_class",
    "load_suite",
    "norm_text",
    "pair_internal_tensions",
    "pool_guard",
    "raw_key",
    "reconcile_denominator",
    "render_coverage",
    "repo_relative_path",
    "resolve_recorded_path",
    "runaway_pages",
    "scopable_state",
    "score_cer_page",
    "scorable_page_numbers",
    "scope_digital_claims",
    "suite_content_hash",
    "trace_pole_docs",
    "value_key",
]

TOOL_VERSION = "1.2.0"

TRUST_LEVEL = "T2"
TRUST_NAME = "DIFFERENTIAL"
TRUST_NOTE = (
    "T2 / DIFFERENTIAL (bounded). Truth here is 'the born-digital run', which is itself "
    "unmeasured: this measures the DELTA the OCR path introduces and is DIRECTIONAL ONLY "
    "— it cannot say the digital run was right (plan §2.2)."
)

#: The trust stamp is a property of the SUITE, not of the tool: the same machinery scores
#: the T2 real differential suite and the T1 synthetic calibration registry, and a report
#: that stamped its own level would happily label T1 numbers T2. Each registry declares
#: ``trust_level`` in its own ``pairs.json`` and the report carries what it declared.
TRUST_NAMES = {
    "T1": "CONSTRUCTED",
    "T2": "DIFFERENTIAL",
    "T3": "ADVISORY",
    "T0": "NONE",
}
T1_TRUST_NOTE = (
    "T1 / CONSTRUCTED. The transcript is EXACTLY the text render_scan_sim drew onto the "
    "page, so this is the highest-trust OCR gold in the system — the only way it can be "
    "wrong is a renderer bug. It is the CALIBRATION CEILING for the T2 differential suite, "
    "never a substitute for it (plan §2.2 / D-12: the two are never pooled)."
)

DEGRADATION_TIERS = ("light", "medium", "heavy", "severe")

#: The four T-S4 disposition classes (``dispositions.json``). A page absent from that file
#: and present in ``pairs.json`` IS in the denominator; there is no third state.
GOLD_DISPOSITION_CLASSES = (
    "pair-excluded",
    "transcript-less-document",
    "blank-transcript-page",
    "pages-beyond-render-cap",
)

#: Page-scoped disposition classes whose pages sit INSIDE ``1..transcript_pages`` and are
#: therefore subtracted from the CER denominator. ``pages-beyond-render-cap`` is not one of
#: them — those pages were never drawn, so they never entered the transcript range.
_PAGE_DISPOSITION_CLASSES = ("transcript-less-document", "blank-transcript-page")

#: Arm keys that would violate D-12 if a caller ever tried to emit one.
_FORBIDDEN_ARM_KEYS = frozenset(
    {"all", "combined", "pooled", "total", "overall", "synthetic+real", "merged"}
)

_WS_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# normalization
# ---------------------------------------------------------------------------
def norm_text(value: Any) -> str:
    """NFKC + casefold + whitespace-collapsed. The surface-comparison normalizer.

    Deliberately *not* an OCR-error-tolerant normalizer: channel (iii) measures whether the
    OCR path preserved the assertion, so a garbled surface SHOULD miss. The strict
    ``entity_id`` arm is the resolver-mediated view of the same question.
    """
    if value is None:
        return ""
    return _WS_RE.sub(" ", unicodedata.normalize("NFKC", str(value))).strip().casefold()


def value_key(claim: dict) -> str:
    """A stable key for a claim's value: canonical ``value_norm`` if present, else raw.

    ``value_norm`` is jsonb; sorted-key JSON makes two structurally identical values
    compare equal regardless of key order.

    **The ``n:`` / ``r:`` prefixes make this key asymmetric, and the asymmetry has a
    direction that is deliberate.** A value present as ``n:{…}`` never equals the same
    value present as ``r:"…"``, so:

    * **digital normalized → scan raw-only = a MISS, and that is INTENDED.** The scan half
      lost the value's structure: the OCR garbled the number or the unit badly enough that
      the extractor could not normalize it. That is exactly the OCR-induced loss this
      channel exists to measure, and collapsing it would hide the most decision-relevant
      failure mode in the suite.
    * **digital raw-only → scan normalized = NOT a loss** — the scan half recovered
      *more* structure than the digital half, and charging that as an OCR loss would be a
      scorer bug. :func:`differential_recall` corrects only this reverse direction, via
      ``raw_key`` (see there); the forward direction is left alone on purpose.
    """
    norm = claim.get("value_norm")
    if norm not in (None, {}, ""):
        try:
            return "n:" + json.dumps(norm, sort_keys=True, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return "n:" + norm_text(norm)
    return "r:" + norm_text(claim.get("value_raw"))


def _claim_head(claim: dict, mode: str) -> tuple:
    if mode == "strict":
        return (str(claim.get("entity_id")), str(claim.get("attribute_id")))
    if mode == "surface":
        return (
            norm_text(claim.get("entity_surface")),
            norm_text(claim.get("attribute_surface")),
        )
    raise ValueError(f"unknown claim_key mode {mode!r}")  # pragma: no cover


def claim_key(claim: dict, *, mode: str = "surface") -> tuple:
    """The assertion identity used by the channel-(iii) differential.

    ``mode="strict"`` keys the entity by ``entity_id`` / ``attribute_id`` — it asks "did the
    scan half land on the SAME resolved entity"; a miss there can be an OCR loss *or* a
    resolution split. ``mode="surface"`` keys on normalized surfaces and is
    resolver-independent. Both are reported; neither is the other's correction.
    """
    return (
        *_claim_head(claim, mode),
        value_key(claim),
        str(claim.get("polarity") or ""),
        str(claim.get("modality") or ""),
    )


def raw_key(claim: dict, *, mode: str = "surface") -> tuple:
    """The same identity with the value forced to its RAW form.

    Used only for the reverse-direction cross-check in :func:`differential_recall`: a
    digital claim the extractor never normalized must not be scored as lost merely because
    the scan half's copy of it *was* normalized.
    """
    return (
        *_claim_head(claim, mode),
        "r:" + norm_text(claim.get("value_raw")),
        str(claim.get("polarity") or ""),
        str(claim.get("modality") or ""),
    )


# ---------------------------------------------------------------------------
# gold loading
# ---------------------------------------------------------------------------
@dataclass
class DiffSuite:
    """The T-S4 pair registry plus its dispositions, loaded and cross-checked."""

    suite_dir: Path
    pairs: list[dict]
    dispositions: list[dict]
    manifest: dict
    counts: dict
    sources: dict
    content_hash_recomputed: str = ""
    warnings: list[str] = field(default_factory=list)
    header: dict = field(default_factory=dict)

    @property
    def scorable_pairs(self) -> list[dict]:
        return [p for p in self.pairs if not p.get("excluded")]

    @property
    def trust_level(self) -> str:
        return str(self.header.get("trust_level") or TRUST_LEVEL)

    @property
    def trust_name(self) -> str:
        return TRUST_NAMES.get(self.trust_level, "UNKNOWN")

    @property
    def trust_note(self) -> str:
        declared = self.manifest.get("annotation", {}).get("trust_note")
        if declared:
            return str(declared)
        return T1_TRUST_NOTE if self.trust_level == "T1" else TRUST_NOTE

    @property
    def suite_name(self) -> str:
        return str(self.header.get("suite") or self.suite_dir.name)

    @property
    def stratum(self) -> str:
        return str(self.header.get("stratum") or "differential")

    @property
    def content_hash_declared(self) -> str:
        return str(self.manifest.get("content_hash") or "")

    @property
    def gold_is_pinned(self) -> bool:
        return bool(self.content_hash_declared) and (
            self.content_hash_declared == self.content_hash_recomputed
        )


def suite_content_hash(
    suite_dir: Path, names: tuple[str, ...] = ("dispositions.json", "pairs.json")
) -> str:
    """``goldset.compute_content_hash``'s normative rule, over this suite's two data files.

    sha256 of the newline-joined ``"<sha256(file bytes)>  <relative filename>"`` lines,
    sorted by filename. Reimplemented rather than imported because
    ``goldset.compute_content_hash`` globs ``*.jsonl`` — this suite is JSON, on purpose
    (NFR-1: no transcript content in the repo).
    """
    lines = []
    for name in sorted(names):
        path = Path(suite_dir) / name
        lines.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {name}")
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def load_suite(suite_dir: Path) -> DiffSuite:
    """Load ``pairs.json`` + ``dispositions.json`` + ``manifest.json`` and cross-check them.

    Cross-checks (each a warning, never a silent pass):

    * the recomputed content hash equals ``manifest.content_hash`` — a score is otherwise
      untied to a gold revision;
    * every pair's ``excluded_pages`` equals the union of its page-scoped disposition rows
      — the two files are independently authored views of the same exclusion, and a drift
      between them is exactly how a denominator goes quietly short;
    * ``Σ scorable_transcript_pages`` equals ``counts.transcript_pages_scorable``.
    """
    suite_dir = Path(suite_dir)
    pairs_doc = json.loads((suite_dir / "pairs.json").read_text(encoding="utf-8"))
    disp_doc = json.loads((suite_dir / "dispositions.json").read_text(encoding="utf-8"))
    manifest = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))

    suite = DiffSuite(
        suite_dir=suite_dir,
        pairs=list(pairs_doc.get("pairs") or []),
        dispositions=list(disp_doc.get("dispositions") or []),
        manifest=manifest,
        counts=dict(pairs_doc.get("counts") or {}),
        sources=dict(pairs_doc.get("sources") or {}),
        content_hash_recomputed=suite_content_hash(suite_dir),
        header={k: v for k, v in pairs_doc.items() if k != "pairs"},
    )

    if not suite.gold_is_pinned:
        suite.warnings.append(
            "GOLD DRIFT: recomputed content hash "
            f"{suite.content_hash_recomputed[:16]}… != manifest.content_hash "
            f"{suite.content_hash_declared[:16] or '(absent)'}… — the score is NOT tied to a "
            "pinned gold revision. Re-run build_pairs.py --check."
        )

    by_class = excluded_pages_by_class(suite.dispositions)
    for pair in suite.pairs:
        pid = pair["pair_id"]
        declared = set(pair.get("excluded_pages") or [])
        derived = set()
        for cls in _PAGE_DISPOSITION_CLASSES:
            derived |= by_class.get(pid, {}).get(cls, set())
        if declared != derived:
            suite.warnings.append(
                f"pair {pair.get('slug')}: pairs.json excluded_pages {sorted(declared)} != "
                f"dispositions.json page rows {sorted(derived)}"
            )

    declared_pages = suite.counts.get("transcript_pages_scorable")
    summed = sum(p.get("scorable_transcript_pages") or 0 for p in suite.scorable_pairs)
    if declared_pages is not None and declared_pages != summed:
        suite.warnings.append(
            f"denominator drift: counts.transcript_pages_scorable={declared_pages} but the "
            f"pairs sum to {summed}"
        )
    return suite


def excluded_pages_by_class(dispositions: list[dict]) -> dict[str, dict[str, set[int]]]:
    """``{pair_id: {class: {page, …}}}`` from the disposition rows.

    Handles both page shapes the registry uses: an explicit list, and a
    ``{"from": a, "to": b}`` inclusive range (the beyond-cap rows, which can span hundreds
    of pages and are never materialized as a list on disk).
    """
    out: dict[str, dict[str, set[int]]] = collections.defaultdict(
        lambda: collections.defaultdict(set)
    )
    for row in dispositions:
        pid = row.get("pair_id")
        cls = row.get("class")
        if not pid or not cls:
            continue
        pages = row.get("pages")
        if pages is None:
            out[pid][cls] |= set()
            continue
        if isinstance(pages, dict):
            lo, hi = int(pages["from"]), int(pages["to"])
            out[pid][cls] |= set(range(lo, hi + 1))
        else:
            out[pid][cls] |= {int(p) for p in pages}
    return {k: dict(v) for k, v in out.items()}


def scorable_page_numbers(pair: dict, by_class: dict[str, dict[str, set[int]]]) -> list[int]:
    """Pages 1..transcript_pages minus every page-scoped disposition. Never a range guess."""
    if pair.get("excluded"):
        return []
    total = int(pair.get("scan", {}).get("transcript_pages") or 0)
    excluded: set[int] = set()
    for cls in _PAGE_DISPOSITION_CLASSES:
        excluded |= by_class.get(pair["pair_id"], {}).get(cls, set())
    return [n for n in range(1, total + 1) if n not in excluded]


# ---------------------------------------------------------------------------
# channel (i) — CER
# ---------------------------------------------------------------------------
@dataclass
class DiffPage:
    """The duck-typed page record ``scoring.ocr._score_page`` consumes.

    ``_score_page`` reads exactly ``.id`` / ``.transcript`` / ``.tables``. Using this
    instead of ``goldset.OCRPage`` is what lets the differential stratum exist without
    widening ``OCRPage.stratum``'s closed ``Literal`` (and without touching
    ``runner._OCR_STRATA``, whose floors would then break the synthetic ocr suite).
    """

    id: str
    transcript: str
    tables: list = field(default_factory=list)


def score_cer_page(page_id: str, gold: str, pred: str) -> dict[str, float]:
    """CER / word-accuracy for one page, through the REAL scorer.

    Raises ``ValueError`` on an empty gold transcript — the same failure
    ``scoring.ocr._score_page`` raises. Callers must have excluded blank pages by
    disposition *before* getting here; that is the whole reason the blank-page class exists.
    """
    from km.evalx.scoring.ocr import _score_page

    return _score_page(DiffPage(id=page_id, transcript=gold), pred)


#: A page whose CER exceeds this is not "bad OCR" — it is a different failure class
#: (the prediction is longer than the reference, so the edit distance exceeds the gold
#: length). THREE distinct causes hide behind it; see :func:`runaway_pages`.
RUNAWAY_CER = 2.0

#: OI-178 R2/R3. Below this link-target-stripped length ratio an above-threshold CER is
#: **format overhead**, not content: the emitted prose is the same size as the reference and
#: the excess was markdown syntax a `pdftotext` reference can never contain. Measured on
#: `ukraine_ru_invasion-day42-wikinews` p4 — raw ratio 3.3, stripped ratio 1.03, and every
#: word the OCR emitted is on the page in the right order.
FORMAT_OVERHEAD_MAX_RATIO = 1.25

_MD_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_BARE_URL_RE = re.compile(r"https?://\S+")

#: OI-178 R4. The OCR stage records the SAME runaway class under two spellings
#: (`repetition_detected` ×18 and `repetition` ×1 on the run). The census normalizes;
#: the scored rows keep the raw value, because the raw value is what is on disk.
RUNAWAY_REASON_ALIASES = {"repetition": "repetition_detected"}


def prose_chars(markdown: str | None) -> int:
    """Emitted length with markdown link/image TARGETS removed, anchor text kept.

    C1's reference is ``pdftotext`` plain text, which can never contain a link target, so
    every target is charged to the OCR path as an insertion. Stripping them is not a
    leniency: it is what makes the two texts comparable. Anchor text is KEPT because it IS
    visible on the page.

    Measured suite-wide (OI-178 F3): 61,414 chars of link targets, 3.5% of all emitted text,
    on 134 of 750 scored pages. Immaterial to the headline length-weighted CER, but highly
    concentrated — on 8 pages targets exceed 40% of the emitted text, and on one page they
    are 69% and are the SOLE cause of a CER above 2.

    **KNOWN BIAS — ``_BARE_URL_RE`` over-strips.** A URL that is *printed on the page* (a
    reference list, a slide footer, a `See also` block) DOES appear in the ``pdftotext``
    reference, so removing it from the prediction and not from the reference deflates
    ``length_ratio`` toward the benign ``format_overhead`` label on URL-dense pages. It is
    correct on the confirmed 15-page set — where no page's classification turns on a printed
    URL — but it is a bias, not a neutrality, and a future URL-dense fabrication could hide
    behind it. The markdown-target strip has no such problem: a target is syntax that the
    reference cannot contain by construction. Only ``ocr_runaway`` decides fabrication, and
    it is unaffected by either strip, which is why this bias cannot invert the dominant call.
    """
    if not markdown:
        return 0
    stripped = _BARE_URL_RE.sub("", _MD_LINK_RE.sub(r"\1", markdown))
    return len(" ".join(stripped.split()))


def normalize_runaway_reason(reason: Any) -> str | None:
    """Fold the OCR stage's two spellings of the repetition class into one census key."""
    if not reason:
        return None
    key = str(reason)
    return RUNAWAY_REASON_ALIASES.get(key, key)


def classify_runaway_page(row: dict) -> str:
    """OI-178 R3 — the decision table that replaced ``class: "undetermined"``.

    =====================  ==================  ========================  =========
    ``ocr_runaway``        ``length_ratio``    class                     confirmed
    =====================  ==================  ========================  =========
    key ABSENT             any                 ``undetermined_legacy``   n/a
    present, truthy        any                 ``model_fabrication``     12/12
    present, falsy         ≤ 1.25              ``format_overhead``       1/1
    present, falsy         > 1.25 or unknown   ``referee_under_capture`` 2/2
    =====================  ==================  ========================  =========

    **OI-178 (a) — the fabrication class now carries a MODE, and the class does not move.**
    ``ocr_runaway_reason`` gained ``"incrementing_drift"`` (``km.ingest.ocr_drift``): a
    fabricated block looped under a mutating counter, the mode that produced rows 3 and 9
    of the confirmed fifteen (`ukraine_ru_mariupol-battle-wikipedia` p13,
    `energy_ru_renewables-wikipedia` p7) and that both of them were filed under
    ``"length"`` for want of a name. A drift page is still ``model_fabrication`` —
    deliberately, so that this table's 12/12 pin and every consumer keyed on the class
    survive a re-mint — and the mode is read off ``ocr_runaway_reason`` (census key via
    ``normalize_runaway_reason``, which does NOT alias it: the emitter writes exactly one
    spelling). Sub-dividing the class itself would silently change a published count.

    Validated against all 15 image-confirmed CER > 2 pages (session 24, task A3). The flag
    dominates deliberately: a runaway that TRUNCATED its page has a ratio below 1 and is
    still a fabrication. An unknown ratio degrades to ``referee_under_capture`` rather than
    to the most benign label — an unmeasurable page must not acquire "it's only formatting".

    **Key-absent is not the same as False.** A row scored before R1 carries no
    ``ocr_runaway`` key at all; calling it ``referee_under_capture`` would be an assertion
    ("the gold is at fault") about pages that may well be fabrications. Such rows get
    ``undetermined_legacy``, which says the only true thing: this row predates the
    discriminator. Re-score to classify it.
    """
    if "ocr_runaway" not in row:
        return "undetermined_legacy"
    if row.get("ocr_runaway"):
        return "model_fabrication"
    ratio = row.get("length_ratio")
    if isinstance(ratio, int | float) and ratio <= FORMAT_OVERHEAD_MAX_RATIO:
        return "format_overhead"
    return "referee_under_capture"


def runaway_census(scored: list[dict], threshold: float = RUNAWAY_CER) -> dict:
    """OI-178 R4 — the runaway count over the WHOLE scored denominator, not the CER tail.

    Cross-tabulating the run's 750 scored pages against the persisted flag: 12 flagged
    above the threshold, 3 unflagged above it, **9 flagged BELOW it**. CER > 2 catches 57%
    of the class. Four of the nine misses have ``ocr_chars < gold_chars`` — the runaway ate
    the page, so it DEPRESSES CER instead of inflating it and is structurally invisible to
    any CER cut. This block is here so the threshold documents its own miss rate instead of
    implying the class is 15 pages wide.
    """
    flagged = [r for r in scored if r.get("ocr_runaway")]
    by_reason: collections.Counter = collections.Counter()
    by_reason_raw: collections.Counter = collections.Counter()
    for r in flagged:
        raw = r.get("ocr_runaway_reason")
        if raw:
            by_reason_raw[str(raw)] += 1
            by_reason[normalize_runaway_reason(raw)] += 1
    truncating = sum(
        1
        for r in flagged
        if isinstance(r.get("ocr_chars"), int) and r["ocr_chars"] < (r.get("gold_chars") or 0)
    )
    above = [r for r in scored if (r.get("cer") or 0) > threshold]
    above_ids = {id(r) for r in above}
    return {
        "scored_pages": len(scored),
        "flagged_pages": len(flagged),
        "flagged_share": (len(flagged) / len(scored)) if scored else None,
        "by_reason": dict(by_reason),
        "by_reason_raw": dict(by_reason_raw),
        "truncating_flagged_pages": truncating,
        "threshold": threshold,
        "cross_tab": {
            "flagged_above_threshold": sum(1 for r in flagged if id(r) in above_ids),
            "flagged_at_or_below_threshold": sum(1 for r in flagged if id(r) not in above_ids),
            "unflagged_above_threshold": sum(1 for r in above if not r.get("ocr_runaway")),
            "unflagged_at_or_below_threshold": sum(
                1 for r in scored if id(r) not in above_ids and not r.get("ocr_runaway")
            ),
        },
        "note": (
            "`ocr_runaway` is written by the OCR stage onto the page artifact, in the same "
            "transaction that derives the OCR_RUNAWAY doc_regions rows — the report and the "
            "database cannot disagree. A CER threshold is NOT a census of this class: a "
            "runaway that truncates its page lowers CER. `by_reason` folds the stage's two "
            "spellings of the repetition class (`repetition` -> `repetition_detected`); "
            "`by_reason_raw` is what is actually on disk. OI-178."
        ),
    }


def aggregate_cer_pages(rows: list[dict]) -> dict:
    """Aggregate scored page rows overall and by ``degradation_tier``.

    **Three aggregations, because they answer three different questions and diverge hard
    on this corpus.** Only rows with ``state == "scored"`` enter any of them:

    * ``cer`` — unweighted mean over PAGES (the plan's 910-page denominator);
    * ``by_pair_macro_cer`` — mean of per-pair means, one vote per DOCUMENT;
    * ``length_weighted_cer`` — Σ(edit distance) / Σ(gold chars), i.e. the corpus-wide
      character error rate. This is the only one of the three that is a *rate*: the other
      two average ratios whose denominators differ by two orders of magnitude across
      pages, so a 40-character page counts as much as a 4,000-character one. Where the
      three disagree, the disagreement is the finding.
    """
    scored = [r for r in rows if r.get("state") == "scored"]

    def _agg(subset: list[dict]) -> dict:
        if not subset:
            return {
                "pages": 0,
                "pairs": 0,
                "cer": None,
                "word_accuracy": None,
                "by_pair_macro_cer": None,
                "length_weighted_cer": None,
                "gold_chars": 0,
            }
        by_pair: dict[str, list[dict]] = collections.defaultdict(list)
        for r in subset:
            by_pair[r["pair_id"]].append(r)
        pair_means = [sum(x["cer"] for x in rs) / len(rs) for rs in by_pair.values()]
        gold_chars = sum(r.get("gold_chars") or 0 for r in subset)
        edits = sum((r.get("gold_chars") or 0) * r["cer"] for r in subset)
        return {
            "pages": len(subset),
            "pairs": len(by_pair),
            "cer": sum(r["cer"] for r in subset) / len(subset),
            "word_accuracy": sum(r["word_accuracy"] for r in subset) / len(subset),
            "by_pair_macro_cer": sum(pair_means) / len(pair_means),
            "length_weighted_cer": (edits / gold_chars) if gold_chars else None,
            "gold_chars": gold_chars,
        }

    out = {
        "macro_page": _agg(scored),
        "by_tier": {
            tier: _agg([r for r in scored if r.get("degradation_tier") == tier])
            for tier in DEGRADATION_TIERS
        },
        "by_source_type": {},
        "runaway_pages": runaway_pages(scored),
        # OI-178 R4 — the class census over the whole denominator, not the CER tail.
        "runaway_census": runaway_census(scored),
        "states": dict(collections.Counter(r.get("state") for r in rows)),
    }
    source_types = sorted({r.get("source_type") for r in scored if r.get("source_type")})
    for st in source_types:
        out["by_source_type"][st] = _agg([r for r in scored if r.get("source_type") == st])
    return out


def runaway_pages(scored: list[dict], threshold: float = RUNAWAY_CER) -> dict:
    """Pages whose CER exceeds ``threshold``, called out by name rather than averaged in.

    A CER above 1.0 means the prediction is *longer* than the reference, and above ~2.0 it
    is no longer a degradation measurement at all. **THREE different defects land here and
    the report must not merge them**, because they point at different parts of the system:

    * **model fabrication** — the OCR model ran away and emitted text that is not on the
      page (the OI-69/runaway-generation class, `repetition_detection` is its lever);
    * **referee under-capture** — the *reference* is short, not the prediction long: the
      engine-independent referee (``pdftotext`` on a scan render) recovered almost nothing
      from a page the OCR path read correctly. The gold is at fault, not the pipeline;
    * **format overhead** — neither is at fault: the excess is markdown link/image TARGETS,
      which a plain-text reference can never contain (OI-178 F3). Strip them and the
      emitted prose is the same size as the reference.

    **The class is read, not inferred.** Every OCR page artifact carries ``ocr_runaway`` /
    ``ocr_runaway_reason``, written by the stage that produced the text in the same
    transaction that derived the ``OCR_RUNAWAY`` ``doc_regions`` rows. All 15 CER > 2 pages
    were image-confirmed in session 24 and the persisted flag is a perfect classifier on
    them (12/12 fabrications flagged, 0/3 non-fabrications flagged).

    The old ``gold_chars`` discriminator is RETIRED: it cannot separate "the referee missed
    text" from "the page really is almost empty", and it inverted on
    ``ukraine_en_kherson-liberation-rferl`` p10 — a 264-char reference that is a genuinely
    near-empty page against 5,163 chars of a looped copyright line. ``gold_chars`` is still
    published on every row, as context rather than as a verdict.

    ``ocr_conf`` is deliberately not consulted anywhere here: on the confirmed set it orders
    the classes BACKWARDS (the 12 fabrications score 0.982–0.9992; the two pages the OCR
    read correctly score 0.868 and 0.941). Same failure shape as OI-110's
    ``review_items.ref.score``.
    """
    hits = [r for r in scored if r.get("cer", 0) > threshold]
    hits.sort(key=lambda r: -r["cer"])
    return {
        "threshold": threshold,
        "count": len(hits),
        "pages": [
            {
                "slug": r.get("slug"),
                "page": r.get("page"),
                "cer": r.get("cer"),
                "gold_chars": r.get("gold_chars"),
                "ocr_chars": r.get("ocr_chars"),
                "length_ratio": r.get("length_ratio"),
                "ocr_runaway": bool(r.get("ocr_runaway")),
                "ocr_runaway_reason": r.get("ocr_runaway_reason"),
                "degradation_tier": r.get("degradation_tier"),
                "class": classify_runaway_page(r),
            }
            for r in hits[:25]
        ],
        "classes": dict(collections.Counter(classify_runaway_page(r) for r in hits)),
        "note": (
            "CER > threshold means the PREDICTION is longer than the REFERENCE. Three "
            "distinct classes live here — model fabrication (runaway generation), referee "
            "under-capture (the pdftotext reference recovered almost nothing from a page "
            "the OCR read correctly), and format overhead (the excess is markdown link "
            "targets a plain-text reference cannot contain). They must never be summed. "
            "The class is read from the persisted `PageText.ocr_runaway` written by the OCR "
            "stage, NOT inferred from `gold_chars`: `gold_chars` cannot distinguish a short "
            "reference from an empty page and was shown to invert on "
            "`ukraine_en_kherson-liberation-rferl` p10 (OI-178). Nothing here gates on "
            "`ocr_conf`, which orders these classes backwards. `undetermined_legacy` means "
            "the row predates the discriminator (no `ocr_runaway` key) — re-score to "
            "classify it; it is NOT a third verdict. See `runaway_census` for the count "
            "over the whole denominator — this threshold catches ~57% of the class."
        ),
    }


# ---------------------------------------------------------------------------
# channel (ii) — span locatability
# ---------------------------------------------------------------------------
def aggregate_locatability(rows: list[dict]) -> dict:
    """Aggregate per-half locatability rows by role, tier and ``via``.

    ``located_fraction`` is pooled (Σ located / Σ spans), never a mean of fractions — a
    2-span document must not outweigh a 40-span one.
    """
    measured = [r for r in rows if r.get("state") == "measured"]

    def _agg(subset: list[dict]) -> dict:
        spans = sum(r["spans"] for r in subset)
        located = sum(r["located"] for r in subset)
        ambiguous = sum(r["ambiguous"] for r in subset)
        missed = sum(r["missed"] for r in subset)
        return {
            "documents": len(subset),
            "spans": spans,
            "located": located,
            "ambiguous": ambiguous,
            "missed": missed,
            "located_fraction": (located / spans) if spans else None,
        }

    roles = ("digital", "scan")
    vias = sorted({r.get("via") for r in measured if r.get("via")})
    return {
        "overall": _agg(measured),
        "by_role": {role: _agg([r for r in measured if r.get("role") == role]) for role in roles},
        "by_tier": {
            tier: _agg([r for r in measured if r.get("degradation_tier") == tier])
            for tier in DEGRADATION_TIERS
        },
        "by_role_tier": {
            f"{role}/{tier}": _agg(
                [r for r in measured if r.get("role") == role and r.get("degradation_tier") == tier]
            )
            for role in roles
            for tier in DEGRADATION_TIERS
        },
        "by_via": {via: _agg([r for r in measured if r.get("via") == via]) for via in vias},
        "states": dict(collections.Counter(r.get("state") for r in rows)),
        "half_ledger": {
            "halves_in_report": len(rows),
            "measured": len(measured),
            "excluded_by_gold_channel": sum(
                1 for r in rows if r.get("state") == "excluded_by_gold_channel"
            ),
            "unmeasurable_this_run": sum(
                1 for r in rows if r.get("state") not in ("measured", "excluded_by_gold_channel")
            ),
            "note": (
                "halves_in_report must equal 2 × scorable pairs. A half excluded by a gold "
                "channel flag is emitted as a row, never skipped, or the flag becomes an "
                "invisible hole in the denominator."
            ),
        },
    }


def measure_locatability(
    canon: str,
    reference: str,
    *,
    n_spans: int = 40,
    sampler: Callable[..., list[str]] | None = None,
    locator: Callable[[str, str], tuple[int, int] | None] | None = None,
    ambiguous_exc: type[BaseException] | None = None,
) -> dict:
    """Sample spans from ``reference`` and locate them in ``canon`` — the divergence measure.

    Same two calls ``build_reference_text.measure_divergence`` makes (``sample_spans`` +
    the real ``locate_span``); the callables are injectable purely so the aggregation can be
    unit-tested without the km import.
    """
    if sampler is None or locator is None or ambiguous_exc is None:
        from build_reference_text import sample_spans

        from km.evalx.adapters_live_retrieval import AmbiguousSpanError, locate_span

        sampler = sampler or sample_spans
        locator = locator or locate_span
        ambiguous_exc = ambiguous_exc or AmbiguousSpanError

    spans = sampler(reference, n=n_spans)
    located = ambiguous = missed = 0
    miss_samples: list[str] = []
    for span in spans:
        try:
            hit = locator(canon, span)
        except ambiguous_exc:
            ambiguous += 1
            continue
        if hit is None:
            missed += 1
            if len(miss_samples) < 3:
                miss_samples.append(" ".join(span.split())[:80])
        else:
            located += 1
    return {
        "spans": len(spans),
        "located": located,
        "ambiguous": ambiguous,
        "missed": missed,
        "located_fraction": (located / len(spans)) if spans else None,
        "miss_samples": miss_samples,
    }


# ---------------------------------------------------------------------------
# channel (iii) — claim-level differential
# ---------------------------------------------------------------------------
@dataclass
class PairClaimOutcome:
    pair_id: str
    slug: str
    degradation_tier: str | None
    source_type: str | None
    bucket: str | None
    db_state: str
    scope_state: str
    pages_emitted: int | None = None
    native_page_count: int | None = None
    render_coverage: float | None = None
    digital_claims: int = 0
    scan_claims: int = 0
    #: OI-176 — invariant-5 advisory degradation, counted per half. A differential whose two
    #: halves carry different advisory shares is measuring the strata gate as much as the OCR.
    digital_advisory: int = 0
    scan_advisory: int = 0
    digital_scoped_out: int = 0
    digital_page_unknown: int = 0
    recall_strict: float | None = None
    recall_surface: float | None = None
    matched_strict: int = 0
    matched_surface: int = 0
    matched_surface_raw_fallback: int = 0
    denominator: int = 0
    scan_only_keys: int = 0
    tensions: list[dict] = field(default_factory=list)
    hard_tensions: int = 0
    notes: list[str] = field(default_factory=list)
    #: OI-176 — the machine-readable twin of the "half quarantined" note. 15 of the run's 69
    #: pairs had a quarantined half contributing its full digital-key denominator and zero
    #: matches; the only trace was a prose note that the markdown never rendered.
    quarantined_halves: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        return d


def render_coverage(pair: dict) -> float | None:
    """``pages_emitted / native_page_count`` — how much of the digital half the scan saw.

    This is what makes the ``cap_unscopable`` slice's "LOWER BOUND" label quantitative
    instead of decorative. A capped Bitwig pair covers 20 of 696 pages: its unscoped recall
    is not "slightly pessimistic", it is measuring a 2.9%-sized scan against a whole book.
    ``None`` when the native page count is unknown.
    """
    scan = pair.get("scan") or {}
    native = scan.get("native_page_count")
    emitted = scan.get("pages_emitted")
    if not native or emitted is None:
        return None
    return min(1.0, emitted / native)


def scopable_state(pair: dict, digital_claims: list[dict]) -> str:
    """Can channel (iii) honour the ``1..pages_emitted`` cap on this pair?

    ``not_capped``     — the whole digital half was rendered; no scoping needed.
    ``scoped``         — capped, and the digital claims carry page numbers.
    ``cap_unscopable`` — capped, but the digital half has NO page numbers at all
                         (``chunks.page IS NULL`` — html / txt / mhtml have no page
                         concept, by design, and 18 of the 69 pairs are in this shape).
                         The pair is still scored, as an explicit **lower bound**, in its
                         own slice — never in the headline.
    ``no_claims``      — the digital half produced nothing to compare against.
    """
    if not digital_claims:
        return "no_claims"
    if not pair.get("scan", {}).get("capped"):
        return "not_capped"
    if any(c.get("page") is not None for c in digital_claims):
        return "scoped"
    return "cap_unscopable"


def scope_digital_claims(pair: dict, digital_claims: list[dict]) -> tuple[list[dict], dict]:
    """Restrict the digital half to pages ``1..pages_emitted`` when the render was capped.

    Beyond-cap pages were never drawn, so the scan half has no counterpart: without this,
    every capped document reads as a catastrophic OCR loss when nothing was ever rendered
    (T-S4 README §4.1, the load-bearing half of the ``pages-beyond-render-cap`` class).

    Returns ``(kept, info)``; ``info`` carries the state and the two exclusion counts so the
    report can show them. A page-less claim inside a *capped* document is
    ``page_unknown`` — counted, labeled, and left in the denominator only in the
    ``cap_unscopable`` slice.
    """
    state = scopable_state(pair, digital_claims)
    emitted = int(pair.get("scan", {}).get("pages_emitted") or 0)
    info = {
        "scope_state": state,
        "pages_emitted": emitted,
        "scoped_out": 0,
        "page_unknown": 0,
    }
    if state in ("not_capped", "no_claims", "cap_unscopable"):
        info["page_unknown"] = sum(1 for c in digital_claims if c.get("page") is None)
        return list(digital_claims), info

    kept: list[dict] = []
    for c in digital_claims:
        page = c.get("page")
        if page is None:
            info["page_unknown"] += 1
            continue
        if page <= emitted:
            kept.append(c)
        else:
            info["scoped_out"] += 1
    return kept, info


def differential_recall(digital: list[dict], scan: list[dict], *, mode: str) -> dict:
    """Set-semantics claim recall of the scan half against the digital half.

    **Sets, not multisets.** ``km.claims`` holds one row per converged assertion per
    CHUNK (the per-sighting rows live in ``km.claim_sightings``), so the same assertion
    legitimately appears once per chunk that carries it — and a chunk boundary is not a
    fact about the OCR path. A multiset comparison would therefore charge a
    3-chunks-vs-1-chunk split as a 67% loss when the assertion survived intact. The
    question this channel asks is "did the assertion survive the OCR path", so distinct
    assertion keys are the right unit; raw row counts are reported alongside, never
    divided.

    **Reverse-direction cross-check (the ``value_key`` asymmetry).** A digital claim whose
    value the extractor never normalized (``r:`` key) is re-checked against the scan half's
    RAW forms before being counted lost, so "digital raw-only ↔ scan normalized" is a
    match, not a loss. The forward direction — digital normalized, scan raw-only — is
    deliberately NOT corrected: that is a real OCR-induced normalization failure and is the
    most decision-relevant loss the channel measures.
    """
    d_by_key = {claim_key(c, mode=mode): c for c in digital}
    s_keys = {claim_key(c, mode=mode) for c in scan}
    s_raw_keys = {raw_key(c, mode=mode) for c in scan}

    matched = set(d_by_key) & s_keys
    raw_fallback = {
        k
        for k in set(d_by_key) - matched
        if k[2].startswith("r:") and raw_key(d_by_key[k], mode=mode) in s_raw_keys
    }
    return {
        "mode": mode,
        "digital_keys": len(d_by_key),
        "scan_keys": len(s_keys),
        "matched": len(matched) + len(raw_fallback),
        "matched_exact": len(matched),
        "matched_raw_fallback": len(raw_fallback),
        "recall": ((len(matched) + len(raw_fallback)) / len(d_by_key)) if d_by_key else None,
        "scan_only": len(s_keys - set(d_by_key)),
    }


def trace_pole_docs(
    pole_claims: list[str],
    claims_by_id: dict[str, dict],
    claims_by_cluster: dict[str, list[dict]],
) -> set[str]:
    """Doc ids ONE pole rests on, expanded through that claim's CLUSTER.

    ``tensions.pole_claims`` stores primaries only; a pole is really its whole cluster
    (Amendment A1 §5). Tracing only the primaries under-counts pair-internal tensions —
    the exact defect class this channel exists to surface.

    **Call this per pole, never over the whole ``pole_claims`` list** — see
    :func:`pair_internal_tensions` for why unioning the two poles manufactures ALARMs.
    """
    docs: set[str] = set()
    for cid in pole_claims or []:
        claim = claims_by_id.get(cid)
        if claim is None:
            continue
        docs.add(str(claim["doc_id"]))
        cluster = claim.get("cluster_id")
        if cluster:
            for sibling in claims_by_cluster.get(str(cluster), []):
                docs.add(str(sibling["doc_id"]))
    return docs


def pair_internal_tensions(
    tensions: list[dict],
    claims_by_id: dict[str, dict],
    claims_by_cluster: dict[str, list[dict]],
    doc_pair_index: dict[str, tuple[str, str]],
) -> dict[str, list[dict]]:
    """Tensions that place the two halves of one pair on OPPOSITE poles, keyed by pair.

    ``doc_pair_index`` maps ``doc_id -> (pair_id, role)``.

    **Poles are positional and must be traced SEPARATELY.** ``contradict.py:712`` builds
    ``pole_claims=[ra.claim_id, rb.claim_id]`` — element 0 is one side of the disagreement,
    element 1 is the other. Unioning both poles' clusters and then asking "does the union
    contain both halves" flags the **success** topology as a defect: when the resolver
    correctly links the digital and the scan claim into ONE cluster, that cluster IS a
    single pole, and any organic tension between it and a *third* document then shows both
    halves in the union. That is corroboration across the halves plus a real finding about
    the world — the exact opposite of an OCR defect — and it would have been reported as a
    ``hard`` ALARM.

    The sound test: the two halves must arrive via **different poles**. Only then did the
    engine conclude that the born-digital text and its own scan disagree, which — because
    the halves are identical content by construction — can only be an OCR-or-extraction
    defect.
    """
    out: dict[str, list[dict]] = collections.defaultdict(list)
    for t in tensions:
        poles = list(t.get("pole_claims") or [])
        # Positional, one cluster-expansion per pole. A malformed row (≠2 poles) is still
        # handled: each element is its own pole, which is the conservative reading.
        pole_docs = [trace_pole_docs([cid], claims_by_id, claims_by_cluster) for cid in poles]
        # pair_id -> role -> {pole indices that reached it}
        seen: dict[str, dict[str, set[int]]] = collections.defaultdict(
            lambda: collections.defaultdict(set)
        )
        for idx, docs in enumerate(pole_docs):
            for doc in docs:
                hit = doc_pair_index.get(doc)
                if hit:
                    seen[hit[0]][hit[1]].add(idx)
        for pair_id, roles in seen.items():
            digital_poles = roles.get("digital", set())
            scan_poles = roles.get("scan", set())
            # opposite poles: some pole carries the digital half that does NOT also carry
            # the scan half (and vice versa). Set difference is exactly that test.
            if (digital_poles - scan_poles) and (scan_poles - digital_poles):
                out[pair_id].append(
                    {
                        "tension_id": str(t.get("tension_id")),
                        "ttype": t.get("ttype"),
                        "status": t.get("status"),
                        "dismissed_spurious": bool(t.get("dismissed_spurious")),
                        "digital_poles": sorted(digital_poles),
                        "scan_poles": sorted(scan_poles),
                        "docs": sorted(set().union(*pole_docs) if pole_docs else set()),
                    }
                )
    return dict(out)


# ---------------------------------------------------------------------------
# reconciliation + D-12
# ---------------------------------------------------------------------------
def reconcile_denominator(suite: DiffSuite, cer_rows: list[dict]) -> dict:
    """Prove every gold page is accounted for: scored + excluded-by-class + unavailable.

    ``reconciled`` is the arithmetic claim the whole "nothing is silently skipped" promise
    rests on. If it is false, the report says so in its first table rather than quietly
    reporting a metric over a short denominator.
    """
    declared = int(suite.counts.get("transcript_pages_scorable") or 0)
    states = collections.Counter(r.get("state") for r in cer_rows)
    accounted = sum(states.values())
    by_class = excluded_pages_by_class(suite.dispositions)
    excluded_counts = {
        cls: sum(len(v.get(cls, set())) for v in by_class.values())
        for cls in GOLD_DISPOSITION_CLASSES
        if cls != "pair-excluded"
    }
    excluded_counts["pair-excluded"] = sum(
        1 for d in suite.dispositions if d.get("class") == "pair-excluded"
    )
    return {
        "gold_pages_declared_scorable": declared,
        "pages_in_report": accounted,
        "page_states": dict(states),
        "pages_scored": states.get("scored", 0),
        "gold_exclusions_by_class": excluded_counts,
        "reconciled": accounted == declared,
        "note": (
            "pages_in_report == gold_pages_declared_scorable is the promise: every scorable "
            "gold page appears with a state, whether or not the run produced a prediction "
            "for it. Beyond-cap and blank pages are subtracted by dispositions.json BEFORE "
            "this denominator, never inside it."
        ),
    }


def pool_guard(arms: dict) -> dict:
    """D-12: refuse to emit a key that pools synthetic and real (plan §5 D-12).

    This suite is the **real** arm. The 30 synthetic D5 scans are T1 and are scored by
    T-G1; a combined OCR number would silently transfer the synthetic ceiling onto real
    documents, which is the exact inference D-12 was written to keep visible.
    """
    bad = sorted(k for k in arms if k.strip().lower() in _FORBIDDEN_ARM_KEYS)
    if bad:
        raise ValueError(
            f"D-12 violation: synthetic and real OCR metrics must never be pooled (found key(s): {bad})"
        )
    return arms


# ---------------------------------------------------------------------------
# DB layer (read-only, three times over)
# ---------------------------------------------------------------------------
SQL_DOCUMENTS = """
SELECT d.doc_id::text AS doc_id, d.sha256, d.status::text AS status,
       d.quarantine_code, d.page_count, d.source_type::text AS source_type, d.language
  FROM km.documents d
 WHERE d.sha256 = ANY(:shas)
"""

SQL_CLAIMS_FOR_DOCS = """
SELECT c.claim_id, c.doc_id::text AS doc_id, c.entity_id::text AS entity_id,
       c.entity_surface, c.attribute_id::text AS attribute_id, c.attribute_surface,
       c.value_raw, c.value_norm, c.polarity, c.modality::text AS modality,
       c.advisory, c.cluster_id::text AS cluster_id, ch.page AS page
  FROM km.claims c
  JOIN km.chunks ch ON ch.chunk_id = c.chunk_id
 WHERE c.doc_id = ANY(CAST(:doc_ids AS uuid[]))
   AND c.superseded_by IS NULL
"""

SQL_TENSIONS = """
SELECT t.tension_id::text AS tension_id, t.ttype::text AS ttype, t.status::text AS status,
       t.dismissed_spurious, t.pole_claims
  FROM km.tensions t
"""

SQL_CLAIMS_BY_CLUSTER = """
SELECT c.claim_id, c.doc_id::text AS doc_id, c.cluster_id::text AS cluster_id
  FROM km.claims c
 WHERE c.cluster_id = ANY(CAST(:cluster_ids AS uuid[]))
"""

SQL_POLE_CLAIMS = """
SELECT c.claim_id, c.doc_id::text AS doc_id, c.cluster_id::text AS cluster_id
  FROM km.claims c
 WHERE c.claim_id = ANY(:claim_ids)
"""


def _connect(dsn: str):
    """A psycopg3 engine that is read-only before the first statement runs.

    ``km.common.db._to_sqlalchemy_url`` is reused rather than forked: a bare
    ``postgresql://`` URL resolves to psycopg2, which is not installed here.
    """
    from sqlalchemy import create_engine

    from km.common.db import _to_sqlalchemy_url

    return create_engine(
        _to_sqlalchemy_url(dsn),
        connect_args={"options": "-csearch_path=km,public -c default_transaction_read_only=on"},
        pool_pre_ping=True,
    )


def _rows(conn, sql: str, **params) -> list[dict]:
    from sqlalchemy import text

    return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


# ---------------------------------------------------------------------------
# channel drivers (I/O-bearing; the arithmetic lives in the pure helpers above)
# ---------------------------------------------------------------------------
def _read_transcript(corpus_prep_root: Path, transcript_dir: str, page: int) -> str | None:
    """``<corpus-prep>/scan-transcripts/<slug>/<n>.txt`` — ``transcript_dir`` is recorded in
    ``pairs.json`` relative to the corpus-prep root, never absolute (the tree is committed;
    the transcripts are not)."""
    path = Path(corpus_prep_root) / transcript_dir / f"{page}.txt"
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def run_channel_cer(
    suite: DiffSuite,
    *,
    corpus_prep_root: Path,
    derived_dir: Path,
    doc_by_sha: dict[str, dict],
) -> tuple[list[dict], dict]:
    """Channel (i). One row per scorable gold page, each carrying an explicit ``state``.

    **OI-178 R1 — the whole ``PageText`` is kept, not just ``.markdown``.** ``read_pagetexts``
    already parses the complete artifact, and that artifact carries the OCR stage's own
    ``ocr_runaway`` / ``ocr_runaway_reason`` verdict. Dropping it (which this function used
    to do) threw away the only discriminator that separates a model fabrication from a short
    reference, at zero I/O cost, on every scored page.
    """
    from km.ingest.pagetext import read_pagetexts

    by_class = excluded_pages_by_class(suite.dispositions)
    rows: list[dict] = []
    for pair in suite.scorable_pairs:
        pages = scorable_page_numbers(pair, by_class)
        if not pages or not pair["channels"].get("cer"):
            continue
        scan = pair["scan"]
        doc = doc_by_sha.get(scan["sha256"])
        pt_by_page: dict[int, Any] = {}
        pair_state: str | None = None
        if doc is None:
            pair_state = "not_in_db"
        elif doc.get("status") == "quarantined":
            pair_state = "quarantined"
        else:
            pts = read_pagetexts(Path(derived_dir), scan["sha256"])
            if not pts:
                pair_state = "no_pagetext"
            else:
                pt_by_page = {pt.page: pt for pt in pts}

        for page in pages:
            base = {
                "pair_id": pair["pair_id"],
                "slug": pair["slug"],
                "page": page,
                "degradation_tier": pair.get("degradation_tier"),
                "source_type": pair.get("source_type"),
                "bucket": pair.get("bucket"),
            }
            if pair_state:
                rows.append({**base, "state": pair_state})
                continue
            gold = _read_transcript(corpus_prep_root, scan["transcript_dir"], page)
            if gold is None:
                rows.append({**base, "state": "gold_transcript_missing"})
                continue
            if not gold.split():
                # Defensive: a blank page that dispositions.json did not catch would ABORT
                # _score_page. Label it instead of raising, and warn loudly.
                rows.append({**base, "state": "blank_gold_undisposed"})
                continue
            pt = pt_by_page.get(page)
            pred = getattr(pt, "markdown", None) if pt is not None else None
            metrics = score_cer_page(f"{pair['slug']}#{page}", gold, pred or "")
            gold_chars = len(" ".join(gold.split()))
            rows.append(
                {
                    **base,
                    "state": "scored",
                    "prediction": "present" if pt is not None else "missing_page",
                    "cer": metrics["cer"],
                    "word_accuracy": metrics["word_accuracy"],
                    "gold_chars": gold_chars,
                    # --- OI-178, all read straight off the persisted artifact ---
                    "ocr_chars": len(" ".join((pred or "").split())),
                    # link-target-stripped, so the format-overhead class stops masquerading
                    # as a runaway (R2)
                    "length_ratio": (prose_chars(pred) / gold_chars) if gold_chars else None,
                    "ocr_runaway": bool(getattr(pt, "ocr_runaway", False)),
                    # RAW spelling preserved; the census normalizes, the row does not
                    "ocr_runaway_reason": getattr(pt, "ocr_runaway_reason", "") or None,
                }
            )
    return rows, aggregate_cer_pages(rows)


def _resolve_reference(
    pair: dict,
    role: str,
    *,
    reference_root: Path,
    corpus_prep_root: Path,
    by_class: dict[str, dict[str, set[int]]],
) -> tuple[str | None, str]:
    """Reference text for one half, with its ``via``. Precedence, all engine-independent:

    1. the built reference tree (``eval/real/corpus/<reference_text>``) — what
       ``build_reference_text.py`` emits and what ``--divergence`` consumes;
    2. the scan half's per-page transcripts, concatenated over the SCORABLE pages — the
       same source the tree is built from, available for every bucket-C scan whose
       manifest row T-M1 has not written yet;
    3. a ``.txt`` digital half read VERBATIM off disk — for a plain-text original the file
       *is* its own engine-independent reference (this is exactly what
       ``build_reference_text``'s ``verbatim-txt`` branch does), and it is the only route
       available for the T1 registry's scan sources;
    4. nothing → ``reference_unavailable`` (bucket B's 24 digital halves are here until
       T-M1 + a ``build_reference_text`` pass over ``been-converted/``).
    """
    half = pair[role]
    rel = half.get("reference_text")
    if rel:
        path = Path(reference_root) / rel
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace"), (
                half.get("reference_via") or "reference-tree"
            )
    if role == "scan" and half.get("transcript_dir"):
        pages = scorable_page_numbers(pair, by_class)
        chunks = []
        for page in pages:
            text = _read_transcript(corpus_prep_root, half["transcript_dir"], page)
            if text:
                chunks.append(text)
        if chunks:
            return "\n".join(chunks), "scan-transcripts(inline)"
    raw = half.get("raw_path")
    if role == "digital" and raw and str(raw).lower().endswith(".txt"):
        # OI-312: the registries record the authoring checkout's absolute path; read THIS
        # checkout's copy, never another worktree's bytes.
        path = resolve_recorded_path(raw)
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace"), "verbatim-txt"
    return None, "reference_unavailable"


def run_channel_locatability(
    suite: DiffSuite,
    *,
    reference_root: Path,
    corpus_prep_root: Path,
    canon_root: Path,
    doc_by_sha: dict[str, dict],
    n_spans: int = 40,
) -> tuple[list[dict], dict]:
    """Channel (ii). One row per pair-half, each with an explicit ``state``."""
    by_class = excluded_pages_by_class(suite.dispositions)
    rows: list[dict] = []
    for pair in suite.scorable_pairs:
        for role in ("digital", "scan"):
            half = pair[role]
            base = {
                "pair_id": pair["pair_id"],
                "slug": pair["slug"],
                "role": role,
                "sha256": half["sha256"],
                "degradation_tier": pair.get("degradation_tier"),
                "source_type": pair.get("source_type"),
                "bucket": pair.get("bucket"),
            }
            if not pair["channels"].get("span_locatability"):
                # Emitted, not skipped: the half-ledger must sum to 2 × scorable pairs, or
                # a channel flag becomes an invisible hole in the denominator.
                rows.append({**base, "state": "excluded_by_gold_channel", "via": None})
                continue
            reference, via = _resolve_reference(
                pair,
                role,
                reference_root=reference_root,
                corpus_prep_root=corpus_prep_root,
                by_class=by_class,
            )
            if reference is None:
                rows.append({**base, "state": "reference_unavailable", "via": None})
                continue
            doc = doc_by_sha.get(half["sha256"])
            canon_file = Path(canon_root) / f"{half['sha256']}.txt"
            if doc is None:
                rows.append({**base, "state": "not_in_db", "via": via})
                continue
            if not canon_file.is_file():
                rows.append({**base, "state": "canon_missing", "via": via})
                continue
            canon = canon_file.read_text(encoding="utf-8", errors="replace")
            measured = measure_locatability(canon, reference, n_spans=n_spans)
            rows.append({**base, "state": "measured", "via": via, **measured})
    return rows, aggregate_locatability(rows)


def run_channel_claims(
    suite: DiffSuite,
    *,
    doc_by_sha: dict[str, dict],
    claims_by_doc: dict[str, list[dict]],
    tensions: list[dict],
    claims_by_id: dict[str, dict],
    claims_by_cluster: dict[str, list[dict]],
) -> tuple[list[PairClaimOutcome], dict]:
    """Channel (iii). One outcome per scorable pair, each with a ``db_state``."""
    doc_pair_index: dict[str, tuple[str, str]] = {}
    for pair in suite.scorable_pairs:
        for role in ("digital", "scan"):
            doc = doc_by_sha.get(pair[role]["sha256"])
            if doc:
                doc_pair_index[doc["doc_id"]] = (pair["pair_id"], role)

    tensions_by_pair = pair_internal_tensions(
        tensions, claims_by_id, claims_by_cluster, doc_pair_index
    )

    outcomes: list[PairClaimOutcome] = []
    for pair in suite.scorable_pairs:
        if not pair["channels"].get("claim_differential"):
            continue
        d_doc = doc_by_sha.get(pair["digital"]["sha256"])
        s_doc = doc_by_sha.get(pair["scan"]["sha256"])
        if d_doc and s_doc:
            db_state = "both_present"
        elif d_doc:
            db_state = "digital_only"
        elif s_doc:
            db_state = "scan_only"
        else:
            db_state = "not_in_db"

        oc = PairClaimOutcome(
            pair_id=pair["pair_id"],
            slug=pair["slug"],
            degradation_tier=pair.get("degradation_tier"),
            source_type=pair.get("source_type"),
            bucket=pair.get("bucket"),
            db_state=db_state,
            scope_state="n/a",
            pages_emitted=pair.get("scan", {}).get("pages_emitted"),
            native_page_count=pair.get("scan", {}).get("native_page_count"),
            render_coverage=render_coverage(pair),
        )
        found = tensions_by_pair.get(pair["pair_id"], [])
        oc.tensions = found
        oc.hard_tensions = sum(1 for t in found if t["ttype"] == "hard")

        if db_state != "both_present":
            for role, doc in (("digital", d_doc), ("scan", s_doc)):
                if doc is not None:
                    half = claims_by_doc.get(doc["doc_id"], [])
                    setattr(oc, f"{role}_claims", len(half))
                    setattr(oc, f"{role}_advisory", sum(1 for c in half if c.get("advisory")))
                    if doc.get("status") == "quarantined":
                        oc.notes.append(f"{role} half quarantined ({doc.get('quarantine_code')})")
                        oc.quarantined_halves.append(role)
            outcomes.append(oc)
            continue

        digital = claims_by_doc.get(d_doc["doc_id"], [])
        scan = claims_by_doc.get(s_doc["doc_id"], [])
        oc.digital_claims = len(digital)
        oc.scan_claims = len(scan)
        oc.digital_advisory = sum(1 for c in digital if c.get("advisory"))
        oc.scan_advisory = sum(1 for c in scan if c.get("advisory"))
        for role, doc in (("digital", d_doc), ("scan", s_doc)):
            if doc.get("status") == "quarantined":
                oc.notes.append(f"{role} half quarantined ({doc.get('quarantine_code')})")
                oc.quarantined_halves.append(role)

        kept, info = scope_digital_claims(pair, digital)
        oc.scope_state = info["scope_state"]
        oc.digital_scoped_out = info["scoped_out"]
        oc.digital_page_unknown = info["page_unknown"]

        strict = differential_recall(kept, scan, mode="strict")
        surface = differential_recall(kept, scan, mode="surface")
        oc.recall_strict = strict["recall"]
        oc.recall_surface = surface["recall"]
        oc.matched_strict = strict["matched"]
        oc.matched_surface = surface["matched"]
        oc.matched_surface_raw_fallback = surface["matched_raw_fallback"]
        oc.denominator = surface["digital_keys"]
        oc.scan_only_keys = surface["scan_only"]
        outcomes.append(oc)

    return outcomes, summarize_claim_outcomes(outcomes)


#: Below this mean render coverage the ``cap_unscopable`` slice's pooled recall is
#: suppressed: at, say, 29% coverage the "lower bound" is so far below the true value that
#: publishing a single number invites it to be quoted as a measurement.
MIN_SLICE_COVERAGE = 0.60


def summarize_claim_outcomes(outcomes: list[PairClaimOutcome]) -> dict:
    """Per-tier recall curves + the tension-defect census, with the cap slice held out."""

    def _curve(subset: list[PairClaimOutcome]) -> dict:
        if not subset:
            return {
                "pairs": 0,
                "denominator": 0,
                "recall_strict": None,
                "recall_surface": None,
                "mean_render_coverage": None,
            }
        denom = sum(o.denominator for o in subset)
        covs = [o.render_coverage for o in subset if o.render_coverage is not None]
        return {
            "pairs": len(subset),
            "denominator": denom,
            "digital_claims": sum(o.digital_claims for o in subset),
            "scan_claims": sum(o.scan_claims for o in subset),
            "matched_strict": sum(o.matched_strict for o in subset),
            "matched_surface": sum(o.matched_surface for o in subset),
            "matched_surface_raw_fallback": sum(o.matched_surface_raw_fallback for o in subset),
            "recall_strict": (sum(o.matched_strict for o in subset) / denom) if denom else None,
            "recall_surface": (sum(o.matched_surface for o in subset) / denom) if denom else None,
            "scan_only_keys": sum(o.scan_only_keys for o in subset),
            "mean_render_coverage": (sum(covs) / len(covs)) if covs else None,
            "pages_emitted": sum(o.pages_emitted or 0 for o in subset),
            "native_pages": sum(o.native_page_count or 0 for o in subset),
        }

    scored = [o for o in outcomes if o.db_state == "both_present" and o.denominator > 0]
    headline = [o for o in scored if o.scope_state in ("not_capped", "scoped")]
    lower_bound = [o for o in scored if o.scope_state == "cap_unscopable"]
    all_tensions = [t for o in outcomes for t in o.tensions]

    lb_curve = _curve(lower_bound)
    lb_cov = lb_curve.get("mean_render_coverage")
    lb_suppressed = lb_cov is not None and lb_cov < MIN_SLICE_COVERAGE
    if lb_suppressed:
        # Keep the counts, withhold the RATE. A pooled recall over pairs whose scans saw
        # ~29% of their own digital halves is not a lower bound anyone can act on, and a
        # number in a table gets quoted no matter what the caption says.
        lb_curve = {
            **lb_curve,
            "recall_strict": None,
            "recall_surface": None,
            "suppressed": True,
            "suppressed_reason": (
                f"mean render coverage {lb_cov:.1%} < {MIN_SLICE_COVERAGE:.0%}: the scan "
                "halves saw only a fraction of their own digital halves, so a pooled "
                "recall here is a lower bound too loose to quote. Per-pair rows retain "
                "their values."
            ),
        }

    # OI-176 — the quarantine-excluded slice, published ALONGSIDE the headline, always.
    # A quarantined half emits no claims but its partner still contributes every digital key
    # to the denominator, so those pairs score a structural 0 and drag the pooled rate down.
    # Neither number is the "right" one: the headline is what the pipeline produced end to
    # end, the excluded slice is what the OCR path did on the pairs it was actually given.
    unquarantined = [o for o in headline if not o.quarantined_halves]
    excluded_curve = {
        **_curve(unquarantined),
        "pairs_excluded": len(headline) - len(unquarantined),
        "note": (
            "the headline WITHOUT pairs whose digital or scan half is quarantined. Those "
            "pairs contribute their full digital-key denominator and zero matches, because "
            "a quarantined half emits no claims — a document-quality outcome, not an OCR "
            "outcome. Report both or neither: the difference between them IS the "
            "quarantine's cost."
        ),
    }

    def _half(attr_claims: str, attr_adv: str) -> dict:
        claims_n = sum(getattr(o, attr_claims) for o in outcomes)
        adv_n = sum(getattr(o, attr_adv) for o in outcomes)
        return {
            "claims": claims_n,
            "advisory": adv_n,
            "advisory_share": (adv_n / claims_n) if claims_n else None,
        }

    return {
        "db_states": dict(collections.Counter(o.db_state for o in outcomes)),
        "scope_states": dict(collections.Counter(o.scope_state for o in outcomes)),
        "advisory_census": {
            "digital": _half("digital_claims", "digital_advisory"),
            "scan": _half("scan_claims", "scan_advisory"),
            "note": (
                "invariant 5: claims in a weak source_type x language stratum degrade to "
                "advisory automatically. The two halves of a differential pair are the SAME "
                "content in different source_types, so an asymmetric advisory share means "
                "the gate — not the OCR — moved the number. Counted over every pair with "
                "that half present, including pairs outside the headline."
            ),
        },
        "headline": {
            "overall": _curve(headline),
            "excluding_quarantined_halves": excluded_curve,
            "quarantined_pairs": len(headline) - len(unquarantined),
            "by_tier": {
                tier: _curve([o for o in headline if o.degradation_tier == tier])
                for tier in DEGRADATION_TIERS
            },
            "by_source_type": {
                st: _curve([o for o in headline if o.source_type == st])
                for st in sorted({o.source_type for o in headline if o.source_type})
            },
        },
        "lower_bound_cap_unscopable": {
            "overall": lb_curve,
            "suppressed": lb_suppressed,
            "min_slice_coverage": MIN_SLICE_COVERAGE,
            "per_pair_coverage": [
                {
                    "slug": o.slug,
                    "pages_emitted": o.pages_emitted,
                    "native_page_count": o.native_page_count,
                    "render_coverage": o.render_coverage,
                }
                for o in sorted(lower_bound, key=lambda x: (x.render_coverage or 0))
            ],
            "note": (
                "capped pairs whose digital half has no page numbers (html/txt/mhtml — "
                "chunks.page IS NULL by design). The digital half carries content beyond "
                "the 20-page render cap that the scan half was never given; recall here is "
                "a LOWER BOUND and is deliberately out of the headline. `render_coverage` "
                "= pages_emitted / native_page_count is how loose that bound is."
            ),
        },
        "pair_internal_tensions": {
            "pairs_with_any": sum(1 for o in outcomes if o.tensions),
            "total": len(all_tensions),
            "by_ttype": dict(collections.Counter(t["ttype"] for t in all_tensions)),
            "hard": sum(1 for t in all_tensions if t["ttype"] == "hard"),
            "alarm": sum(1 for t in all_tensions if t["ttype"] == "hard") > 0,
            "note": (
                "the two halves are identical content by construction, so a tension that "
                "puts them on OPPOSITE poles is an OCR-or-extraction defect, and a `hard` "
                "one is an ALARM. Poles are positional (contradict.py:712) and are traced "
                "SEPARATELY, each through its own claim CLUSTER (Amendment A1 §5): when the "
                "resolver correctly links both halves into ONE cluster, that cluster is a "
                "single pole and a tension against a third document is corroboration, not a "
                "defect."
            ),
        },
    }


# ---------------------------------------------------------------------------
# markdown
# ---------------------------------------------------------------------------
def _cell(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4f}"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        out.append("| " + " | ".join(_cell(c) for c in row) + " |")
    return "\n".join(out)


def render_markdown(report: dict) -> str:
    lines: list[str] = []
    add = lines.append
    ch = report["channels"]

    add(
        f"## T-G2 — OCR scorecard · suite `{report['suite']}` "
        f"[{report['trust']['level']}] ({report['generated_at']})"
    )
    add("")
    add(
        f"`score_ocr_differential.py` v{report['tool_version']} · database "
        f"`{report['database']}` · READ-ONLY · gold `{report['inputs']['suite_dir']}`"
    )
    add("")
    # The note usually opens by restating "T2 / DIFFERENTIAL …"; the banner already says it.
    note = re.sub(r"^T[0-3]\s*/\s*\w+[^.]*\.\s*", "", report["trust"]["note"])
    add(f"> **Trust: {report['trust']['level']} / {report['trust']['name']}.** {note}")
    add("")
    add(f"> **D-12 — synthetic and real are never pooled.** {report['d12_note']}")
    add("")
    gold = report["gold"]
    add(
        _md_table(
            ["gold", "value"],
            [
                ["content hash (recomputed)", gold["content_hash_recomputed"][:16] + "…"],
                ["pinned to manifest", gold["pinned"]],
                ["pairs total / scorable", f"{gold['pairs_total']} / {gold['pairs_scorable']}"],
                ["CER pages declared scorable", gold["transcript_pages_scorable"]],
            ],
        )
    )
    add("")

    rec = report["denominator_reconciliation"]
    add("### Denominator reconciliation — nothing silently skipped")
    add("")
    add(
        _md_table(
            ["check", "value"],
            [
                ["gold pages declared scorable", rec["gold_pages_declared_scorable"]],
                ["pages present in this report", rec["pages_in_report"]],
                ["pages actually scored", rec["pages_scored"]],
                ["**reconciled**", rec["reconciled"]],
            ],
        )
    )
    add("")
    add(
        _md_table(
            ["page state", "pages"],
            sorted(rec["page_states"].items(), key=lambda kv: -kv[1]),
        )
    )
    add("")
    add("Gold exclusions (from `dispositions.json`, subtracted before the denominator):")
    add("")
    add(
        _md_table(
            ["disposition class", "pages / pairs"],
            sorted(rec["gold_exclusions_by_class"].items()),
        )
    )
    add("")

    c1 = ch["c1_cer"]["aggregate"]
    add("### C1 — character error rate vs the engine-independent reference")
    add("")
    o = c1["macro_page"]
    add(
        _md_table(
            [
                "slice",
                "pages",
                "pairs",
                "CER (macro page)",
                "**CER (length-weighted)**",
                "CER (macro pair)",
                "word acc.",
            ],
            [
                [
                    "overall",
                    o.get("pages"),
                    o.get("pairs"),
                    o.get("cer"),
                    o.get("length_weighted_cer"),
                    o.get("by_pair_macro_cer"),
                    o.get("word_accuracy"),
                ]
            ]
            + [
                [
                    tier,
                    v["pages"],
                    v.get("pairs"),
                    v.get("cer"),
                    v.get("length_weighted_cer"),
                    v.get("by_pair_macro_cer"),
                    v.get("word_accuracy"),
                ]
                for tier, v in c1["by_tier"].items()
            ],
        )
    )
    add("")
    add(
        "> **Length-weighted CER is the corpus character error RATE** (Σ edit distance / Σ "
        "gold chars). The macro-page and macro-pair columns average ratios whose "
        "denominators differ by orders of magnitude across pages; where the three diverge, "
        "the divergence is the finding, not a rounding difference."
    )
    add("")
    if c1["by_source_type"]:
        add(
            _md_table(
                ["source_type", "pages", "CER", "CER (length-weighted)", "word acc."],
                [
                    [
                        st,
                        v["pages"],
                        v.get("cer"),
                        v.get("length_weighted_cer"),
                        v.get("word_accuracy"),
                    ]
                    for st, v in c1["by_source_type"].items()
                ],
            )
        )
        add("")
    rw = c1["runaway_pages"]
    add(f"#### Runaway pages (CER > {rw['threshold']}) — {rw['count']} page(s)")
    add("")
    if rw["pages"]:
        add(
            _md_table(
                [
                    "slug",
                    "page",
                    "CER",
                    "gold chars",
                    "ocr chars",
                    "length ratio",
                    "runaway flag",
                    "reason",
                    "tier",
                    "class",
                ],
                [
                    [
                        p["slug"],
                        p["page"],
                        p["cer"],
                        p["gold_chars"],
                        p.get("ocr_chars"),
                        p.get("length_ratio"),
                        p.get("ocr_runaway"),
                        p.get("ocr_runaway_reason"),
                        p["degradation_tier"],
                        p["class"],
                    ]
                    for p in rw["pages"]
                ],
            )
        )
        add("")
        if rw.get("classes"):
            add(f"Class split: `{json.dumps(rw['classes'], ensure_ascii=False)}`")
            add("")
    add(f"> {rw['note']}")
    add("")

    census = c1.get("runaway_census")
    if census:
        add("#### Runaway census over the WHOLE scored denominator (OI-178)")
        add("")
        ct = census["cross_tab"]
        add(
            _md_table(
                ["metric", "value"],
                [
                    ["scored pages", census["scored_pages"]],
                    ["**pages flagged `ocr_runaway`**", census["flagged_pages"]],
                    ["flagged share", census["flagged_share"]],
                    [f"flagged AND CER > {census['threshold']}", ct["flagged_above_threshold"]],
                    [
                        f"flagged but CER ≤ {census['threshold']} (the threshold's miss)",
                        ct["flagged_at_or_below_threshold"],
                    ],
                    [
                        f"CER > {census['threshold']} but NOT flagged",
                        ct["unflagged_above_threshold"],
                    ],
                    [
                        "flagged pages that TRUNCATED (ocr chars < gold chars)",
                        census["truncating_flagged_pages"],
                    ],
                    ["by reason", json.dumps(census["by_reason"], ensure_ascii=False)],
                    [
                        "by reason (raw, on disk)",
                        json.dumps(census["by_reason_raw"], ensure_ascii=False),
                    ],
                ],
            )
        )
        add("")
        add(f"> {census['note']}")
        add("")

    c2 = ch["c2_span_locatability"]["aggregate"]
    add("### C2 — span locatability (OI-47 content-loss class)")
    add("")
    add(
        _md_table(
            ["slice", "documents", "spans", "located", "ambiguous", "missed", "located fraction"],
            [
                [
                    "overall",
                    *[
                        c2["overall"][k]
                        for k in (
                            "documents",
                            "spans",
                            "located",
                            "ambiguous",
                            "missed",
                            "located_fraction",
                        )
                    ],
                ]
            ]
            + [
                [
                    f"role={role}",
                    *[
                        v[k]
                        for k in (
                            "documents",
                            "spans",
                            "located",
                            "ambiguous",
                            "missed",
                            "located_fraction",
                        )
                    ],
                ]
                for role, v in c2["by_role"].items()
            ]
            + [
                [
                    f"tier={tier}",
                    *[
                        v[k]
                        for k in (
                            "documents",
                            "spans",
                            "located",
                            "ambiguous",
                            "missed",
                            "located_fraction",
                        )
                    ],
                ]
                for tier, v in c2["by_tier"].items()
            ],
        )
    )
    add("")
    add("Per role × tier — the by-tier rows above pool the two roles, which hides the gap:")
    add("")
    add(
        _md_table(
            ["role/tier", "documents", "spans", "located", "missed", "located fraction"],
            [
                [
                    key,
                    v["documents"],
                    v["spans"],
                    v["located"],
                    v["missed"],
                    v["located_fraction"],
                ]
                for key, v in c2["by_role_tier"].items()
                if v["documents"]
            ],
        )
    )
    add("")
    hl = c2["half_ledger"]
    add(
        _md_table(
            ["half ledger", "count"],
            [
                ["halves in report (= 2 × scorable pairs)", hl["halves_in_report"]],
                ["measured", hl["measured"]],
                ["excluded by gold channel flag", hl["excluded_by_gold_channel"]],
                ["unmeasurable this run", hl["unmeasurable_this_run"]],
            ],
        )
    )
    add("")
    add(_md_table(["half state", "count"], sorted(c2["states"].items(), key=lambda kv: -kv[1])))
    add("")

    c3 = ch["c3_claim_differential"]["summary"]
    add("### C3 — claim-level differential (the pipeline-level OCR curve)")
    add("")
    add(
        _md_table(
            ["pair DB state", "pairs"], sorted(c3["db_states"].items(), key=lambda kv: -kv[1])
        )
    )
    add("")
    h = c3["headline"]
    add(
        _md_table(
            [
                "slice",
                "pairs",
                "digital keys",
                "matched (strict)",
                "recall (strict)",
                "matched (surface)",
                "recall (surface)",
            ],
            [
                [
                    "headline",
                    h["overall"]["pairs"],
                    h["overall"]["denominator"],
                    h["overall"].get("matched_strict"),
                    h["overall"].get("recall_strict"),
                    h["overall"].get("matched_surface"),
                    h["overall"].get("recall_surface"),
                ]
            ]
            + (
                [
                    [
                        "headline, quarantined halves EXCLUDED",
                        h["excluding_quarantined_halves"]["pairs"],
                        h["excluding_quarantined_halves"]["denominator"],
                        h["excluding_quarantined_halves"].get("matched_strict"),
                        h["excluding_quarantined_halves"].get("recall_strict"),
                        h["excluding_quarantined_halves"].get("matched_surface"),
                        h["excluding_quarantined_halves"].get("recall_surface"),
                    ]
                ]
                if "excluding_quarantined_halves" in h
                else []
            )
            + [
                [
                    tier,
                    v["pairs"],
                    v["denominator"],
                    v.get("matched_strict"),
                    v.get("recall_strict"),
                    v.get("matched_surface"),
                    v.get("recall_surface"),
                ]
                for tier, v in h["by_tier"].items()
            ],
        )
    )
    add("")
    if "excluding_quarantined_halves" in h:
        ex = h["excluding_quarantined_halves"]
        add(
            f"*Quarantine slice (OI-176):* {ex['pairs_excluded']} pair(s) of "
            f"{h['overall']['pairs']} have a quarantined half. {ex['note']}"
        )
        add("")

    ac = c3.get("advisory_census")
    if ac:
        add("#### Advisory census per half (invariant 5)")
        add("")
        add(
            _md_table(
                ["half", "claims", "advisory", "advisory share"],
                [
                    [role, ac[role]["claims"], ac[role]["advisory"], ac[role]["advisory_share"]]
                    for role in ("digital", "scan")
                ],
            )
        )
        add("")
        add(f"> {ac['note']}")
        add("")

    per_pair = ch["c3_claim_differential"].get("per_pair") or []
    noted = [p for p in per_pair if p.get("notes")]
    if noted:
        add(f"#### Per-pair notes — {len(noted)} pair(s) carry one (OI-176)")
        add("")
        add(
            _md_table(
                ["slug", "db state", "digital keys", "recall (surface)", "notes"],
                [
                    [
                        p.get("slug"),
                        p.get("db_state"),
                        p.get("denominator"),
                        p.get("recall_surface"),
                        "; ".join(p.get("notes") or []),
                    ]
                    for p in noted
                ],
            )
        )
        add("")
        add(
            "> These notes were emitted into the JSON and rendered NOWHERE. A quarantined "
            "half contributes its partner's full digital-key denominator and zero matches, "
            "so every row here is a structural zero in the headline above."
        )
        add("")

    lb = c3["lower_bound_cap_unscopable"]
    add(f"*Lower-bound slice (held out of the headline):* {lb['note']}")
    add("")
    add(
        _md_table(
            [
                "slice",
                "pairs",
                "digital keys",
                "mean render coverage",
                "recall (strict)",
                "recall (surface)",
            ],
            [
                [
                    "cap-unscopable",
                    lb["overall"]["pairs"],
                    lb["overall"]["denominator"],
                    lb["overall"].get("mean_render_coverage"),
                    lb["overall"].get("recall_strict"),
                    lb["overall"].get("recall_surface"),
                ]
            ],
        )
    )
    add("")
    if lb.get("suppressed"):
        add(f"> ⚠ **Slice recall SUPPRESSED.** {lb['overall'].get('suppressed_reason')}")
        add("")
    if lb.get("per_pair_coverage"):
        add("Loosest-covered pairs in the slice:")
        add("")
        add(
            _md_table(
                ["slug", "pages emitted", "native pages", "render coverage"],
                [
                    [p["slug"], p["pages_emitted"], p["native_page_count"], p["render_coverage"]]
                    for p in lb["per_pair_coverage"][:10]
                ],
            )
        )
        add("")
    pit = c3["pair_internal_tensions"]
    add("#### Pair-internal tensions — every one is an OCR-or-extraction defect")
    add("")
    add(
        _md_table(
            ["metric", "value"],
            [
                ["pairs with ≥1", pit["pairs_with_any"]],
                ["tensions total", pit["total"]],
                ["**hard (ALARM)**", pit["hard"]],
                ["by ttype", json.dumps(pit["by_ttype"], ensure_ascii=False)],
            ],
        )
    )
    add("")
    add(f"> {pit['note']}")
    add("")

    if report["warnings"]:
        add("### Warnings")
        add("")
        for w in report["warnings"]:
            add(f"* {w}")
        add("")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="T-G2 — differential-OCR scorer (READ-ONLY).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    # NB: the DSN default is resolved in main(), never here — argparse's help would
    # otherwise print the password into any pasted transcript.
    ap.add_argument("--dsn", default=None, help="database URL (default: $KM_DATABASE_URL)")
    ap.add_argument("--suite-dir", type=Path, default=REPO_ROOT / "eval/real/gold/ocr-differential")
    ap.add_argument(
        "--corpus-prep",
        type=Path,
        default=None,
        help="corpus-prep root (default: pairs.json sources.corpus_prep_root)",
    )
    ap.add_argument(
        "--reference-root",
        type=Path,
        default=REPO_ROOT / "eval/real/corpus",
        help="build_reference_text.py output tree",
    )
    ap.add_argument(
        "--derived",
        type=Path,
        default=None,
        help="km derived root (default: km.toml [paths].derived)",
    )
    ap.add_argument("--out-dir", type=Path, default=REPO_ROOT / "eval/reports/session-20/tg2")
    ap.add_argument(
        "--report-name",
        default=None,
        help="report basename (default: tg2-report, or tg2-t1-report under --t1)",
    )
    ap.add_argument("--format", default="json+md", choices=["json", "md", "json+md"])
    ap.add_argument("--spans", type=int, default=40, help="channel (ii) spans per document")
    ap.add_argument(
        "--skip-locatability",
        action="store_true",
        help="skip channel (ii) (it is the only channel that reads whole canon files)",
    )
    ap.add_argument(
        "--t1",
        action="store_true",
        help=(
            "score the T1 CALIBRATION registry (the 30 synthetic D5 scans) instead of the "
            "T2 real differential suite: sets --suite-dir eval/synthetic-run/gold/ocr-t1 "
            "and --corpus-prep eval/synthetic-run/render. D-12 keeps the two reports "
            "separate — this is the ceiling, never a substitute for the real arm."
        ),
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    args.dsn = args.dsn or os.environ.get("KM_DATABASE_URL")
    if not args.dsn:
        print("no DSN: pass --dsn or set KM_DATABASE_URL", file=sys.stderr)
        return 2

    defaults = build_arg_parser().parse_args([])
    if args.t1:
        if args.suite_dir == defaults.suite_dir:
            args.suite_dir = REPO_ROOT / "eval/synthetic-run/gold/ocr-t1"
        if args.report_name is None:
            args.report_name = "tg2-t1-report"
    args.report_name = args.report_name or "tg2-report"

    suite = load_suite(args.suite_dir)
    corpus_prep = Path(
        args.corpus_prep
        or suite.sources.get("corpus_prep_root")
        or Path.home() / "source/corpus-prep"
    )

    if args.derived:
        derived = Path(args.derived)
    else:
        from km.common.config import load_config

        derived = Path(load_config().paths["derived"])

    shas: list[str] = []
    for pair in suite.pairs:
        shas += [pair["digital"]["sha256"], pair["scan"]["sha256"]]

    from sqlalchemy import text as _sql_text

    engine = _connect(args.dsn)
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        conn.execute(_sql_text("SET default_transaction_read_only = on"))
        documents = _rows(conn, SQL_DOCUMENTS, shas=shas)
        doc_ids = [d["doc_id"] for d in documents]
        claims = _rows(conn, SQL_CLAIMS_FOR_DOCS, doc_ids=doc_ids) if doc_ids else []
        tensions = _rows(conn, SQL_TENSIONS)
        pole_ids = sorted({cid for t in tensions for cid in (t.get("pole_claims") or [])})
        pole_claims = _rows(conn, SQL_POLE_CLAIMS, claim_ids=pole_ids) if pole_ids else []
        cluster_ids = sorted(
            {c["cluster_id"] for c in pole_claims if c.get("cluster_id")}
            | {c["cluster_id"] for c in claims if c.get("cluster_id")}
        )
        cluster_claims = (
            _rows(conn, SQL_CLAIMS_BY_CLUSTER, cluster_ids=cluster_ids) if cluster_ids else []
        )
    engine.dispose()

    doc_by_sha = {d["sha256"]: d for d in documents}
    claims_by_doc: dict[str, list[dict]] = collections.defaultdict(list)
    for c in claims:
        claims_by_doc[c["doc_id"]].append(c)
    claims_by_id: dict[str, dict] = {c["claim_id"]: c for c in pole_claims}
    for c in claims:
        claims_by_id.setdefault(c["claim_id"], c)
    claims_by_cluster: dict[str, list[dict]] = collections.defaultdict(list)
    for c in cluster_claims:
        claims_by_cluster[str(c["cluster_id"])].append(c)

    cer_rows, cer_agg = run_channel_cer(
        suite,
        corpus_prep_root=corpus_prep,
        derived_dir=derived,
        doc_by_sha=doc_by_sha,
    )
    if args.skip_locatability:
        loc_rows, loc_agg = [], aggregate_locatability([])
    else:
        loc_rows, loc_agg = run_channel_locatability(
            suite,
            reference_root=args.reference_root,
            corpus_prep_root=corpus_prep,
            canon_root=derived / "canon",
            doc_by_sha=doc_by_sha,
            n_spans=args.spans,
        )
    outcomes, claim_summary = run_channel_claims(
        suite,
        doc_by_sha=doc_by_sha,
        claims_by_doc=claims_by_doc,
        tensions=tensions,
        claims_by_id=claims_by_id,
        claims_by_cluster=claims_by_cluster,
    )

    warnings = list(suite.warnings)
    undisposed = sum(1 for r in cer_rows if r.get("state") == "blank_gold_undisposed")
    if undisposed:
        warnings.append(
            f"{undisposed} gold page(s) are blank but carry NO dispositions.json row — "
            "scoring.ocr._score_page would raise on them. Add rows via build_pairs.py."
        )
    missing_gold = sum(1 for r in cer_rows if r.get("state") == "gold_transcript_missing")
    if missing_gold:
        warnings.append(f"{missing_gold} gold transcript page file(s) missing under {corpus_prep}")

    is_t1 = suite.trust_level == "T1"
    this_arm = "synthetic_calibration" if is_t1 else "real_differential"
    other_arm = "real_differential" if is_t1 else "synthetic_calibration"
    other_note = (
        "The 69 REAL differential pairs are T2 / DIFFERENTIAL and are scored by the same "
        "tool WITHOUT --t1, into its own report. D-12: never pooled with this arm."
        if is_t1
        else "The 30 synthetic D5 scans are T1 / CONSTRUCTED and are scored by the same "
        "tool WITH --t1, into its own report. D-12: never pooled with the real arm."
    )
    arms = pool_guard(
        {
            this_arm: {
                "pairs_scorable": len(suite.scorable_pairs),
                "documents_expected": len(shas),
                "documents_in_db": len(documents),
                "claims": len(claims),
                "trust_level": suite.trust_level,
                "note": suite.trust_note,
            },
            other_arm: {"pairs_scorable": None, "scored_here": False, "note": other_note},
        }
    )
    d12_note = (
        f"This whole report is the **{this_arm}** arm ({suite.trust_level}). {other_note} "
        "There is no combined OCR number anywhere, and `pool_guard` refuses to make one."
    )

    report = {
        "tool": "score_ocr_differential",
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "database": args.dsn.rsplit("/", 1)[-1],
        "read_only": True,
        "suite": suite.suite_name,
        "stratum": suite.stratum,
        "trust": {
            "level": suite.trust_level,
            "name": suite.trust_name,
            "note": suite.trust_note,
        },
        "d12_note": d12_note,
        "inputs": {
            "suite_dir": str(args.suite_dir),
            "corpus_prep_root": str(corpus_prep),
            "reference_root": str(args.reference_root),
            "derived": str(derived),
            "spans_per_document": args.spans,
        },
        "gold": {
            "content_hash_declared": suite.content_hash_declared,
            "content_hash_recomputed": suite.content_hash_recomputed,
            "pinned": suite.gold_is_pinned,
            "pairs_total": len(suite.pairs),
            "pairs_scorable": len(suite.scorable_pairs),
            "transcript_pages_scorable": suite.counts.get("transcript_pages_scorable"),
            "counts": suite.counts,
        },
        "arms": arms,
        "denominator_reconciliation": reconcile_denominator(suite, cer_rows),
        "channels": {
            "c1_cer": {"aggregate": cer_agg, "pages": cer_rows},
            "c2_span_locatability": {"aggregate": loc_agg, "halves": loc_rows},
            "c3_claim_differential": {
                "summary": claim_summary,
                "per_pair": [o.as_dict() for o in outcomes],
            },
        },
        "warnings": warnings,
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    if "json" in args.format:
        (args.out_dir / f"{args.report_name}.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )
    if "md" in args.format:
        (args.out_dir / f"{args.report_name}.md").write_text(
            render_markdown(report), encoding="utf-8"
        )

    rec = report["denominator_reconciliation"]
    pit = claim_summary["pair_internal_tensions"]
    print(
        f"T-G2 [{suite.trust_level}] suite {suite.suite_name} · pairs "
        f"{len(suite.scorable_pairs)} · pages "
        f"{rec['pages_scored']}/{rec['gold_pages_declared_scorable']} scored "
        f"(reconciled={rec['reconciled']}) · CER macro "
        f"{_cell(cer_agg['macro_page'].get('cer'))} / weighted "
        f"{_cell(cer_agg['macro_page'].get('length_weighted_cer'))} · claim-recall(surface) "
        f"{_cell(claim_summary['headline']['overall'].get('recall_surface'))} · "
        f"pair-internal hard tensions {pit['hard']}"
    )
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
