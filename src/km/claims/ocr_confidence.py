"""The ``ocr_confidence`` advisory reason: claims from a LOW-CONFIDENCE DOTS-ROUTE OCR page start advisory.

Lane OCRCONF (session 130), plan eval/reports/session-130/ocrconf/PLAN.txt; owner ruling R-130-18
(eval/reports/session-130/owner-rulings.txt), option "Build the 0.90 rule": "Claims from an OCR page with confidence
below 0.90 start advisory. Built as a km.toml lever (default off until you flip it), reviewed by Fable, full gate,
then a report of exactly which claims moved. Scope stated as dots-route pages." The evidence is the OI-646 OCRCARD
reading (eval/reports/session-130/ocrcard/reading-review/REVIEW-fable-ocrcard-reading.txt): supported at 0.90 ONLY,
and for dots-route pages only.

WHAT IS MEASURED IS WHAT IS GATED. The survey's per-page confidence is ``PageText.ocr_conf`` (``exp(mean token
logprob)`` of the engine that transcribed the page) read from ``/srv/km/derived/pagetext/<sha>/<NNNN>.json``, its
route is ``PageText.hybrid_route`` and its OCR predicate is ``source == "ocr"`` — exactly the three fields
eval/tools/ocrcard.py and its frame probe read. This module reads the SAME three fields from the SAME files:

* a page is LOW iff ``source == "ocr"`` AND ``hybrid_route == "dots"`` (:data:`SCOPE_ROUTE`, the tex-glyph
  rule's own constant) AND ``ocr_conf`` is a number AND ``ocr_conf < threshold`` (strict: a page AT the threshold
  is not "below" it). ``picture_reroute`` / ``dots_fallback`` / ``dots_selected`` / ``incumbent_dots_absent`` /
  un-routed OCR pages and native pages are NEVER low, whatever their confidence (the reading does not cover them).
  An OCR dots page with no confidence (``ocr_conf`` None — no logprobs) is not low; it is COUNTED
  (``conf_unreadable_pages``) so the gap is visible;
* a claim is ON a page iff its canonical span ``[char_start, char_end)`` overlaps one of that page's spanmap
  segments. A claim touching ANY low page is stamped (a straddler of a low and a high page included: part of its
  evidence is low-confidence text, and weak evidence degrades fail-safe — invariant 5's direction);
* a claim whose span lies WHOLLY inside a ```` ```figure-text ```` fence is EXEMPT: that text is a VLM figure
  transcription, not the page's OCR text (the survey excluded it by rule), and it has its own reason
  (``figure_text``). The fence scanner is the shared one (:func:`km.claims.figure_text.figure_text_spans`).

No source-type or language exemption: the reading's low band included html / paper / standard / techdoc pages and
the ruling's scope is the ROUTE. Languages the survey did not sample (ar, es, …) are stamped as policy, and the
census reports them by name.

The three parts (the CL-2 ``figure_text`` shape, :mod:`km.claims.figure_text`):

* the LEVER ``[claims].ocr_confidence_advisory`` (strict bool, code default FALSE — today's posture) and its
  threshold ``[claims].ocr_confidence_advisory_threshold`` (a number strictly inside (0, 1), code default 0.90 —
  the only measured cut). km.toml-ONLY by code: the ``claims.`` prefix is in neither ``ADMIN_EDITABLE_KEYS`` nor
  ``ADMIN_EDITABLE_PREFIXES`` (``km.common.config``);
* the MINT (``km.claims.resolve``): with the lever on, ``build_resolve_prep`` reads the document's page files once
  (:func:`decide_document`) and flags the staged claims on low pages; ``_commit`` appends the reason and writes ONE
  ``claim.ocr_confidence`` audit row per resolved document that has at least one OCR page. With the lever OFF
  nothing is read and nothing is written — the stage is byte-for-byte today's;
* the RETRO act (:func:`run_act`, CLI ``km claims apply-ocr-confidence``): dry-run by default (READ ONLY, either
  lever state) and the census of exactly which claims would move; ``--apply`` (refused unless the lever is ON) adds
  the reason to existing claims the way the advisory sweep's failing direction does; ``--revert`` (refused unless the
  lever is OFF) removes it the way the figure-text recover act does. Never a delete. One audit row per document.
"""

from __future__ import annotations

import json
import logging
import math
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from km.common.config import ConfigError, cfg_value
from km.common.spanmap import SpanMap, canon_paths, read_canon_text, read_spanmap
from km.ingest.pagetext import pagetext_dir
from km.ingest.tex_glyph import DOTS_ROUTE

logger = logging.getLogger(__name__)

#: The km.toml keys, dotted.
CONFIG_KEY = "claims.ocr_confidence_advisory"
THRESHOLD_KEY = "claims.ocr_confidence_advisory_threshold"
#: Code default: OFF — the posture the store has today (R-130-18: "default off until you flip it").
ADVISORY_DEFAULT: bool = False
#: Code default threshold: the ONLY cut the OCRCARD reading supports (review C-1).
THRESHOLD_DEFAULT: float = 0.90
#: The ``advisory_reason`` element (``km.claims.advisory_reason`` is a free text[]).
ADVISORY_REASON = "ocr_confidence"
#: The staged-record key ``build_resolve_prep`` sets on a claim to stamp (never persisted in a payload).
RECORD_KEY = "ocr_confidence_low"
#: The one route in scope (R-130-18 "Scope stated as dots-route pages"); the tex-glyph rule's constant.
SCOPE_ROUTE: str = DOTS_ROUTE
#: ``PageText.source`` of an OCR page.
OCR_SOURCE = "ocr"
#: One row per resolved document with >= 1 OCR page (lever on), one per document the retro act writes.
AUDIT_ACTION = "claim.ocr_confidence"
AUDIT_APPLY_ACTION = "claim.ocr_confidence_apply"
AUDIT_REVERT_ACTION = "claim.ocr_confidence_revert"


# --------------------------------------------------------------------------- the lever


def advisory_enabled(cfg: Mapping | None = None) -> bool:
    """Is ``[claims].ocr_confidence_advisory`` on? ABSENT => :data:`ADVISORY_DEFAULT` (False).

    Read the RAW toml (a ``claims.`` key is never overlaid). Fail-loud on a non-boolean: a quoted ``"true"`` is
    truthy and a quoted ``"false"`` would silently turn the lever ON."""
    cfg = _toml(cfg)
    value = cfg_value(dict(cfg), CONFIG_KEY, ADVISORY_DEFAULT)
    if not isinstance(value, bool):
        raise ConfigError(
            f"{CONFIG_KEY} must be a TOML boolean, got {value!r} ({type(value).__name__}): a quoted "
            "'false' is truthy and would silently switch the OCR-confidence posture ON"
        )
    return value


def threshold(cfg: Mapping | None = None) -> float:
    """``[claims].ocr_confidence_advisory_threshold``: a TOML number strictly inside (0, 1). ABSENT => 0.90.

    A boolean, a string, NaN or a value outside (0, 1) raises — a threshold of 1.0 would demote every dots page, 0.0
    none, and neither is a cut anyone measured."""
    cfg = _toml(cfg)
    value = cfg_value(dict(cfg), THRESHOLD_KEY, THRESHOLD_DEFAULT)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(
            f"{THRESHOLD_KEY} must be a TOML number, got {value!r} ({type(value).__name__})"
        )
    v = float(value)
    if math.isnan(v) or not (0.0 < v < 1.0):
        raise ConfigError(f"{THRESHOLD_KEY} must lie strictly inside (0, 1), got {value!r}")
    return v


def settings(cfg: Mapping | None = None) -> tuple[bool, float]:
    """``(enabled, threshold)``, BOTH validated in every lever state (a bad threshold fails loudly even while off)."""
    cfg = _toml(cfg)
    return advisory_enabled(cfg), threshold(cfg)


def derived_dir(cfg: Mapping | None = None) -> Path:
    """``[paths].derived`` (default ``/srv/km/derived``), the root ``km.common.config.load_config`` uses.

    The TOML copy: ``km.pus.files.store_config`` redirects a personal job's ``Config.paths`` (and the stage context's
    ``derived_dir``) into the store's own tree but never this table, so a STAGE never reads its root here (OI-1197:
    :func:`apply_to_staged` takes the job's own root). The operator act (:func:`run_act`) runs on the corpus."""
    cfg = _toml(cfg)
    return Path(dict(cfg).get("paths", {}).get("derived", "/srv/km/derived"))


def _toml(cfg: Mapping | None) -> Mapping:
    if cfg is None:
        from km.common.config import load_config

        return load_config().toml
    return cfg


# --------------------------------------------------------------------------- the page facts


@dataclass(frozen=True)
class PageConf:
    page: int
    source: str | None
    conf: float | None
    route: str | None


def read_page_confs(derived: Path, sha256: str) -> dict[int, PageConf]:
    """``page -> PageConf`` from the document's PageText files — the survey's reader (``json.loads`` of each
    all-numeric-stem ``*.json``, fields ``page`` / ``source`` / ``ocr_conf`` / ``hybrid_route``). ``{}`` when the
    document has no PageText directory (html, docx, … documents)."""
    d = pagetext_dir(derived, sha256)
    if not d.is_dir():
        return {}
    out: dict[int, PageConf] = {}
    for p in d.glob("*.json"):
        if not p.stem.isdigit():
            continue
        o = json.loads(p.read_text(encoding="utf-8"))
        conf = o.get("ocr_conf")
        out[int(o["page"])] = PageConf(
            page=int(o["page"]),
            source=o.get("source"),
            conf=float(conf)
            if isinstance(conf, int | float) and not isinstance(conf, bool)
            else None,
            route=o.get("hybrid_route"),
        )
    return out


class MissingPageFiles(FileNotFoundError):
    """A document whose own record says pages were OCR'd has fewer OCR page files than that (OI-1274)."""


def require_page_files(pages: Mapping[int, PageConf], recorded: int, *, sha256: str) -> None:
    """Refuse a decision made from files that are not there (OI-1274). ``recorded`` = the document's
    ``meta.ocr_conf_census.ocr_page_count``, written by the OCR commit and cleared by a new parse (0: no page was OCR'd, nothing is owed).

    :func:`read_page_confs` gives ``{}`` for a folder that is absent, and "no page files" then read as "no low page": a
    rebuild on a tree without them took the flag from every fact that carried it, with no error (rehearsal P-2 r7)."""
    found = sum(1 for pc in pages.values() if is_ocr_page(pc))
    if found < recorded:
        raise MissingPageFiles(
            f"ocr_confidence: document {sha256[:12]} records {recorded} OCR page(s) and {found} OCR page file(s) are"
            " readable under the derived root: refused (a missing file never reads as a clear page)"
        )


def is_ocr_page(pc: PageConf) -> bool:
    return pc.source == OCR_SOURCE


def in_scope(pc: PageConf) -> bool:
    """An OCR page on the dots route — the population the reading measured."""
    return pc.source == OCR_SOURCE and pc.route == SCOPE_ROUTE


def is_low(pc: PageConf, thr: float) -> bool:
    """In scope AND a readable confidence strictly below ``thr``."""
    return in_scope(pc) and pc.conf is not None and pc.conf < thr


def low_pages(pages: Mapping[int, PageConf], thr: float) -> frozenset[int]:
    return frozenset(p for p, pc in pages.items() if is_low(pc, thr))


def pages_of_span(spanmap: SpanMap, start: int, end: int) -> frozenset[int]:
    """Every page whose spanmap segments overlap the canonical ``[start, end)``. Empty for a span in a gap."""
    segs = spanmap.segments
    if end <= start or not segs:
        return frozenset()
    starts = [s.canon_start for s in segs]
    i = max(0, bisect_right(starts, start) - 1)
    out: set[int] = set()
    while i < len(segs) and segs[i].canon_start < end:
        s = segs[i]
        if s.canon_end > start:
            out.add(s.page)
        i += 1
    return frozenset(out)


#: Per-claim outcome vocabulary (closed).
STAMP = "stamp"  # on >= 1 low page, not figure-text: carries the reason
EXEMPT_FIGURE = "exempt_figure_text"  # on a low page but wholly inside a figure-text fence
UNMAPPED = (
    "unmapped"  # the span overlaps no spanmap segment (never seen on km; counted, never stamped)
)
CLEAR = "clear"  # on no low page


@dataclass
class DocumentDecision:
    """What the rule says about one document's claims. ``outcome`` maps claim_id (str) -> one of the four words."""

    ocr_pages: int = 0
    scope_pages: int = 0
    low_pages: list[int] = field(default_factory=list)
    conf_unreadable_pages: int = 0
    outcome: dict[str, str] = field(default_factory=dict)
    straddle_stamped: int = 0

    def stamped_ids(self) -> list[str]:
        return sorted(cid for cid, o in self.outcome.items() if o == STAMP)

    def counts(self) -> dict[str, int]:
        c = Counter(self.outcome.values())
        return {k: int(c.get(k, 0)) for k in (STAMP, EXEMPT_FIGURE, UNMAPPED, CLEAR)}


def decide_spans(
    claims: Iterable[tuple[str, int, int]],
    *,
    pages: Mapping[int, PageConf],
    thr: float,
    spanmap: SpanMap | None,
    figure_spans: list[tuple[int, int]],
) -> DocumentDecision:
    """The pure rule over one document: ``claims`` = ``(claim_id, char_start, char_end)``."""
    from km.claims.figure_text import span_in_figure_text

    dec = DocumentDecision()
    dec.ocr_pages = sum(1 for pc in pages.values() if is_ocr_page(pc))
    dec.scope_pages = sum(1 for pc in pages.values() if in_scope(pc))
    dec.conf_unreadable_pages = sum(1 for pc in pages.values() if in_scope(pc) and pc.conf is None)
    lows = low_pages(pages, thr)
    dec.low_pages = sorted(lows)
    for cid, cs, ce in claims:
        if not lows:
            dec.outcome[str(cid)] = CLEAR
            continue
        if spanmap is None:
            raise ValueError("decide_spans: a document with low pages needs its spanmap")
        touched = pages_of_span(spanmap, int(cs), int(ce))
        if not touched:
            dec.outcome[str(cid)] = UNMAPPED
            continue
        if not (touched & lows):
            dec.outcome[str(cid)] = CLEAR
            continue
        if figure_spans and span_in_figure_text(int(cs), int(ce), figure_spans):
            dec.outcome[str(cid)] = EXEMPT_FIGURE
            continue
        dec.outcome[str(cid)] = STAMP
        if len(touched) > 1:
            dec.straddle_stamped += 1
    return dec


def decide_document(
    derived: Path,
    sha256: str,
    claims: Iterable[tuple[str, int, int]],
    *,
    thr: float,
    recorded_ocr_pages: int = 0,
    pages: Mapping[int, PageConf] | None = None,
) -> DocumentDecision:
    """Read the document's page files (and, only when a low page exists, its spanmap + canon) and decide.

    A document with low pages AND claims but no readable spanmap / canon RAISES (``FileNotFoundError``): its claims cannot be
    placed on pages, and silently minting them canonical is the failure this lever exists to prevent.

    ``pages``: the mapping a caller has read AND checked already. It is used as it is: a second read could meet another
    tree than the one that was checked (REVIEW-OCRMISS M3)."""
    from km.claims.figure_text import figure_text_spans

    claims = list(claims)
    if pages is None:
        pages = read_page_confs(derived, sha256)
        require_page_files(pages, recorded_ocr_pages, sha256=sha256)
    # No low page, or nothing to place (a quarantined document whose OCR ran but whose canon was never built carries
    # no claims — measured on km, PLAN.txt): the spanmap is not needed and is not read.
    if not low_pages(pages, thr) or not claims:
        return decide_spans(claims, pages=pages, thr=thr, spanmap=None, figure_spans=[])
    spanmap = read_spanmap(derived, sha256)
    canon = read_canon_text(derived, sha256)
    return decide_spans(
        claims, pages=pages, thr=thr, spanmap=spanmap, figure_spans=figure_text_spans(canon)
    )


# --------------------------------------------------------------------------- the mint (resolve)


@dataclass
class MintReport:
    """``build_resolve_prep``'s per-document decision, written by ``_commit`` as one audit row."""

    enabled: bool = False
    threshold: float = THRESHOLD_DEFAULT
    decision: DocumentDecision | None = None

    def should_audit(self) -> bool:
        return self.enabled and self.decision is not None and self.decision.ocr_pages > 0

    def audit_ref(self, *, doc_id: Any, rv: str) -> dict[str, Any]:
        d = self.decision or DocumentDecision()
        return {
            "doc_id": str(doc_id),
            "resolver_version": rv,
            "lever": CONFIG_KEY,
            "threshold": self.threshold,
            "route": SCOPE_ROUTE,
            "ocr_pages": d.ocr_pages,
            "scope_pages": d.scope_pages,
            "low_pages": d.low_pages,
            "conf_unreadable_pages": d.conf_unreadable_pages,
            "claims": d.counts(),
            "straddle_stamped": d.straddle_stamped,
        }


_SHA_SQL = text("SELECT sha256 FROM km.documents WHERE doc_id = :d")
#: How many pages the document's own record says were OCR'd (km.ingest.ocr_conf_census; 0 where none was).
_RECORDED_OCR = "coalesce((meta -> 'ocr_conf_census' ->> 'ocr_page_count')::int, 0)"
_RECORDED_OCR_SQL = text(f"SELECT {_RECORDED_OCR} FROM km.documents WHERE doc_id = :d")


def apply_to_staged(
    conn: Connection, cfg: Mapping, *, doc_id: Any, staged: list[dict], derived: Path
) -> MintReport:
    """The prepare-phase hook: with the lever on, flag (``rec[RECORD_KEY] = True``) every staged claim the rule
    stamps. With the lever OFF this reads nothing (no DB row, no file) and flags nothing.

    ``derived`` is the JOB's derived root (OI-1197): the stage context's ``derived_dir``, which a personal job's
    context points into its store's tree (``km.pus.worker``), so a personal document is decided from its OWN page
    files, never from the toml ``[paths]`` copy (the corpus tree). Required, so no caller can fall back silently."""
    enabled, thr = settings(cfg)
    rep = MintReport(enabled=enabled, threshold=thr)
    if not enabled or not staged:
        return rep
    sha = conn.execute(_SHA_SQL, {"d": doc_id}).scalar()
    if not sha:
        return rep
    rep.decision = decide_document(
        Path(derived),
        str(sha),
        [(str(c["claim_id"]), int(c["char_start"]), int(c["char_end"])) for c in staged],
        thr=thr,
        recorded_ocr_pages=int(conn.execute(_RECORDED_OCR_SQL, {"d": doc_id}).scalar() or 0),
    )
    for c in staged:
        if rep.decision.outcome.get(str(c["claim_id"])) == STAMP:
            c[RECORD_KEY] = True
    return rep


# --------------------------------------------------------------------------- the retro act


class OcrConfidenceActRefused(RuntimeError):
    """``--apply`` while the lever is off, or ``--revert`` while it is on — nothing is written."""


#: Every document (905 rows on km): the act decides from the page FILES, which are the truth the survey read; the
#: ``documents.meta.ocr_conf_census`` key is not used as an index (a document written before it existed would be
#: invisible). Primary-key scan of a small table.
_DOCS_SQL = text(
    "SELECT doc_id::text AS doc_id, sha256, source_type::text AS source_type, status::text AS status,"
    f"       {_RECORDED_OCR} AS recorded_ocr_pages"
    "  FROM km.documents ORDER BY doc_id"
)

#: One document's claims, by ``claims_doc_idx``.
_CLAIMS_SQL = text(
    "SELECT claim_id, char_start, char_end, advisory, advisory_reason,"
    "       superseded_by IS NULL AS live, language"
    "  FROM km.claims WHERE doc_id = CAST(:d AS uuid)"
)

#: The advisory sweep's FAILING shape (``km.claims.advisory_sweep._FAIL_SQL``), by claim id.
_APPLY_SQL = text(
    """
    UPDATE km.claims
       SET advisory_reason = array_append(advisory_reason, :reason),
           advisory = true
     WHERE claim_id = ANY(CAST(:ids AS text[]))
       AND NOT (:reason = ANY(advisory_reason))
    RETURNING claim_id, entity_id, cardinality(advisory_reason) AS card
    """
)

#: The figure-text recover shape (``km.claims.figure_text._RECOVER_SQL``), per document.
_REVERT_SQL = text(
    """
    UPDATE km.claims
       SET advisory_reason = array_remove(advisory_reason, :reason),
           advisory = (array_remove(advisory_reason, :reason) <> '{}')
     WHERE doc_id = CAST(:d AS uuid) AND :reason = ANY(advisory_reason)
    RETURNING claim_id, entity_id, cardinality(advisory_reason) AS card
    """
)

#: The documents holding claims that carry the reason (the revert's plan). A seq scan of km.claims, like the
#: figure-text act's (``= ANY(advisory_reason)`` is not served by the btree); an operator act — reports, never blocks.
_CARRIERS_SQL = text(
    """
    SELECT doc_id::text AS doc_id, count(*) AS carrying,
           count(*) FILTER (WHERE array_remove(advisory_reason, :reason) = '{}') AS would_flip
      FROM km.claims
     WHERE advisory AND :reason = ANY(advisory_reason)
     GROUP BY doc_id ORDER BY doc_id
    """
)

_TENSION_REEVAL_SQL = text(
    """
    UPDATE km.tensions
       SET needs_reeval = true, updated_at = now()
     WHERE EXISTS (SELECT 1 FROM unnest(pole_claims) pc WHERE pc = ANY(:claim_ids))
    RETURNING tension_id
    """
)

#: entity_ids per requeued contradict job — the advisory sweep's bound and reason.
_CONTRADICT_BATCH = 40


@dataclass
class DocPlan:
    doc_id: str
    source_type: str
    status: str
    low_pages: list[int]
    to_stamp: list[str]  # claim ids lacking the reason that the rule stamps
    newly_advisory: int  # of to_stamp: advisory false today
    already_advisory: int  # of to_stamp: advisory today for another reason
    already_carrying: int  # stamped by the rule and already carrying the reason
    exempt_figure_text: int
    unmapped: int
    straddle_stamped: int
    live_newly_advisory: int
    by_language: dict[str, dict[str, int]]


@dataclass
class ActPlan:
    threshold: float
    documents_scanned: int = 0
    documents_with_ocr: int = 0
    scope_pages: int = 0
    low_pages: int = 0
    conf_unreadable_pages: int = 0
    by_doc: list[DocPlan] = field(default_factory=list)

    def totals(self) -> dict[str, Any]:
        lang: dict[str, Counter] = {}
        for d in self.by_doc:
            for lg, c in d.by_language.items():
                lang.setdefault(lg, Counter()).update(c)
        return {
            "documents_with_low_pages": len(self.by_doc),
            "documents_with_stamps": sum(1 for d in self.by_doc if d.to_stamp),
            "claims_to_stamp": sum(len(d.to_stamp) for d in self.by_doc),
            "newly_advisory": sum(d.newly_advisory for d in self.by_doc),
            "newly_advisory_live": sum(d.live_newly_advisory for d in self.by_doc),
            "already_advisory": sum(d.already_advisory for d in self.by_doc),
            "already_carrying": sum(d.already_carrying for d in self.by_doc),
            "exempt_figure_text": sum(d.exempt_figure_text for d in self.by_doc),
            "unmapped": sum(d.unmapped for d in self.by_doc),
            "straddle_stamped": sum(d.straddle_stamped for d in self.by_doc),
            "by_language": {k: dict(sorted(v.items())) for k, v in sorted(lang.items())},
        }


@dataclass
class ActReport:
    mode: str
    lever_on: bool
    plan: ActPlan
    applied_documents: int = 0
    touched: int = 0
    flipped: int = 0
    tensions_reeval: int = 0
    contradict_jobs: int = 0
    revert_plan: list[dict[str, Any]] = field(default_factory=list)


def plan_document(
    conn: Connection, derived: Path, doc: Mapping[Any, Any], *, thr: float
) -> tuple[DocumentDecision, DocPlan | None]:
    """Read-only: the rule's decision for one document and, if it has low pages, what the act would write."""
    pages = read_page_confs(derived, str(doc["sha256"]))
    require_page_files(
        pages, int(doc.get("recorded_ocr_pages") or 0), sha256=str(doc["sha256"])
    )  # the act never plans from files that are not there
    if not low_pages(pages, thr):
        return decide_spans([], pages=pages, thr=thr, spanmap=None, figure_spans=[]), None
    rows = conn.execute(_CLAIMS_SQL, {"d": doc["doc_id"]}).mappings().all()
    dec = decide_document(
        derived,
        str(doc["sha256"]),
        [(r["claim_id"], int(r["char_start"]), int(r["char_end"])) for r in rows],
        thr=thr,
        pages=pages,  # the checked mapping, never a second read
    )
    to_stamp: list[str] = []
    newly = already = carrying = live_newly = 0
    by_lang: dict[str, Counter] = {}
    for r in rows:
        if dec.outcome.get(r["claim_id"]) != STAMP:
            continue
        reasons = list(r["advisory_reason"] or [])
        lc = by_lang.setdefault(str(r["language"]), Counter())
        if ADVISORY_REASON in reasons:
            carrying += 1
            lc["already_carrying"] += 1
            continue
        to_stamp.append(r["claim_id"])
        if r["advisory"]:
            already += 1
            lc["already_advisory"] += 1
        else:
            newly += 1
            lc["newly_advisory"] += 1
            if r["live"]:
                live_newly += 1
                lc["newly_advisory_live"] += 1
    c = dec.counts()
    return dec, DocPlan(
        doc_id=str(doc["doc_id"]),
        source_type=str(doc["source_type"]),
        status=str(doc["status"]),
        low_pages=dec.low_pages,
        to_stamp=sorted(to_stamp),
        newly_advisory=newly,
        already_advisory=already,
        already_carrying=carrying,
        exempt_figure_text=c[EXEMPT_FIGURE],
        unmapped=c[UNMAPPED],
        straddle_stamped=dec.straddle_stamped,
        live_newly_advisory=live_newly,
        by_language={k: dict(v) for k, v in sorted(by_lang.items())},
    )


def documents_missing_page_files(
    conn: Connection, derived: Path, doc_ids: Sequence[Any], cfg: Mapping | None = None
) -> int:
    """How many of these documents resolve would refuse for want of a file (OI-1274): fewer OCR page files than the
    record names, or a low page with no canon / spanmap to place its claims. The graph rebuild asks it BEFORE its
    teardown, when refusing still costs nothing. EVERY document is read, as resolve does: one normalized before the
    record existed names no count, and its low page still needs its map. Lever off: 0 and no file is read, as in resolve."""
    if not advisory_enabled(cfg):
        return 0
    thr = threshold(cfg)
    short = 0
    rows = conn.execute(
        text(
            f"SELECT sha256, {_RECORDED_OCR} AS n FROM km.documents"
            " WHERE doc_id = ANY(CAST(:d AS uuid[]))"
        ),
        {"d": [str(d) for d in doc_ids]},
    ).all()
    for sha, n in rows:
        try:
            pages = read_page_confs(derived, str(sha))
            require_page_files(pages, int(n), sha256=str(sha))
        except MissingPageFiles:
            short += 1
            continue
        if low_pages(pages, thr) and not all(p.is_file() for p in canon_paths(derived, str(sha))):
            short += 1
    return short


def plan_act(conn: Connection, derived: Path, *, thr: float) -> ActPlan:
    plan = ActPlan(threshold=thr)
    for doc in conn.execute(_DOCS_SQL).mappings().all():
        plan.documents_scanned += 1
        dec, dp = plan_document(conn, derived, doc, thr=thr)
        if dec.ocr_pages:
            plan.documents_with_ocr += 1
        plan.scope_pages += dec.scope_pages
        plan.low_pages += len(dec.low_pages)
        plan.conf_unreadable_pages += dec.conf_unreadable_pages
        if dp is not None:
            plan.by_doc.append(dp)
    return plan


def _cascade(
    conn: Connection, rows: Sequence[Any], *, boundary: int, rerun: str
) -> tuple[list, int, int]:
    """A claim that crossed the advisory boolean (``card == boundary``) changed contradiction eligibility: flag the
    tensions whose poles hold it (``needs_reeval``, never a delete) and requeue contradict for its entities."""
    from km.orchestrator.core import enqueue

    flipped = [r for r in rows if r.card == boundary]
    ids = [r.claim_id for r in flipped]
    reeval = len(conn.execute(_TENSION_REEVAL_SQL, {"claim_ids": ids}).all()) if ids else 0
    entities = sorted({str(r.entity_id) for r in flipped})
    jobs = 0
    for i in range(0, len(entities), _CONTRADICT_BATCH):
        enqueue(
            conn,
            "contradict",
            doc_id=None,
            payload={"entity_ids": entities[i : i + _CONTRADICT_BATCH], "rerun": rerun},
        )
        jobs += 1
    # OI-1138 R-3 (lane s147-relfresh): the flip re-keys the page; with the tension producer off the contradict
    # enqueue above is refused and with it the page regen its ``_apply`` would queue, so queue that regen here (apply
    # and revert both pass through this function). With the producer on this returns before any statement.
    from km.synth.regen_pages import enqueue_regen_pages_when_producer_off

    enqueue_regen_pages_when_producer_off(conn, entities)
    return ids, reeval, jobs


def _audit(conn: Connection, actor: str, action: str, ref: dict[str, Any]) -> None:
    conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"),
        {"a": actor, "ac": action, "r": json.dumps(ref, default=str)},
    )


def apply_document(
    conn: Connection, dp: DocPlan, *, thr: float, actor: str, reason: str
) -> dict[str, int]:
    """Stamp one document's planned claims, in the CALLER's transaction; one audit row carrying the stamped ids
    (the in-database record of exactly which claims moved — the revert removes the reason wherever it is)."""
    rows = (
        conn.execute(_APPLY_SQL, {"reason": ADVISORY_REASON, "ids": dp.to_stamp}).all()
        if dp.to_stamp
        else []
    )
    flipped, reeval, jobs = _cascade(
        conn, rows, boundary=1, rerun=f"ocr_confidence_apply:{dp.doc_id}"
    )
    _audit(
        conn,
        actor,
        AUDIT_APPLY_ACTION,
        {
            "doc_id": dp.doc_id,
            "reason": reason,
            "lever": CONFIG_KEY,
            "threshold": thr,
            "route": SCOPE_ROUTE,
            "low_pages": dp.low_pages,
            "claims_touched": len(rows),
            "claims_flipped": len(flipped),
            "stamped_claim_ids": sorted(str(r.claim_id) for r in rows),
            "flipped_claim_ids": sorted(str(c) for c in flipped),
            "tensions_needs_reeval": reeval,
            "contradict_jobs": jobs,
        },
    )
    return {
        "touched": len(rows),
        "flipped": len(flipped),
        "tensions_reeval": reeval,
        "contradict_jobs": jobs,
    }


def revert_document(conn: Connection, doc_id: str, *, actor: str, reason: str) -> dict[str, int]:
    """Remove the reason from one document's claims, in the CALLER's transaction (figure-text recover's shape)."""
    rows = conn.execute(_REVERT_SQL, {"reason": ADVISORY_REASON, "d": doc_id}).all()
    flipped, reeval, jobs = _cascade(
        conn, rows, boundary=0, rerun=f"ocr_confidence_revert:{doc_id}"
    )
    _audit(
        conn,
        actor,
        AUDIT_REVERT_ACTION,
        {
            "doc_id": doc_id,
            "reason": reason,
            "lever": CONFIG_KEY,
            "claims_touched": len(rows),
            "claims_flipped": len(flipped),
            "tensions_needs_reeval": reeval,
            "contradict_jobs": jobs,
        },
    )
    return {
        "touched": len(rows),
        "flipped": len(flipped),
        "tensions_reeval": reeval,
        "contradict_jobs": jobs,
    }


def run_act(
    engine: Engine,
    *,
    mode: str = "dry-run",
    actor: str,
    reason: str,
    cfg: Mapping | None = None,
    statement_timeout: str = "120s",
    derived: Path | None = None,
) -> ActReport:
    """The audited, dry-run-by-default act. ``mode``: ``dry-run`` | ``apply`` | ``revert``.

    dry-run: the census, in a READ ONLY transaction, in EITHER lever state (the owner sizes the step before the flip).
    apply: REFUSED unless the lever is ON; then one transaction per document. revert: REFUSED unless the lever is
    OFF (else new mints would keep stamping while old ones were cleared); one transaction per carrying document."""
    if mode not in ("dry-run", "apply", "revert"):
        raise ValueError(f"mode must be dry-run | apply | revert, got {mode!r}")
    cfg = _toml(cfg)
    lever_on, thr = settings(cfg)
    root = derived if derived is not None else derived_dir(cfg)
    if mode == "apply" and not lever_on:
        raise OcrConfidenceActRefused(
            f"--apply refused: {CONFIG_KEY} is false (absent reads false). Stamping existing claims is the lever-ON "
            "half of R-130-18: set the key true in km.toml (an owner act, with the full worker restart) and re-run; "
            "drop --apply for the dry run."
        )
    if mode == "revert" and lever_on:
        raise OcrConfidenceActRefused(
            f"--revert refused: {CONFIG_KEY} is true. Set it false in km.toml (owner act, full worker restart) "
            "first, or new mints keep stamping while old ones are cleared."
        )
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(
            text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout}
        )
        if mode == "revert":
            plan = ActPlan(threshold=thr)
            carriers = [
                dict(r) for r in conn.execute(_CARRIERS_SQL, {"reason": ADVISORY_REASON}).mappings()
            ]
        else:
            plan = plan_act(conn, root, thr=thr)
            carriers = []
        conn.rollback()
    report = ActReport(mode=mode, lever_on=lever_on, plan=plan, revert_plan=carriers)
    if mode == "dry-run":
        return report
    targets: list[Any] = carriers if mode == "revert" else [d for d in plan.by_doc if d.to_stamp]
    for t in targets:
        with engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout}
            )
            if mode == "apply":
                got = apply_document(conn, t, thr=thr, actor=actor, reason=reason)
            else:
                got = revert_document(conn, t["doc_id"], actor=actor, reason=reason)
        report.applied_documents += 1
        report.touched += got["touched"]
        report.flipped += got["flipped"]
        report.tensions_reeval += got["tensions_reeval"]
        report.contradict_jobs += got["contradict_jobs"]
    logger.info(
        "ocr_confidence %s: documents=%d touched=%d flipped=%d",
        mode,
        report.applied_documents,
        report.touched,
        report.flipped,
    )
    return report


def census_json(report: ActReport) -> dict[str, Any]:
    """The report-only census: totals, by language, and per document the claim ids that would move (ids only —
    no corpus text). The CLI writes it with ``--json-out``."""
    return {
        "mode": report.mode,
        "lever_on": report.lever_on,
        "threshold": report.plan.threshold,
        "route": SCOPE_ROUTE,
        "documents_scanned": report.plan.documents_scanned,
        "documents_with_ocr": report.plan.documents_with_ocr,
        "scope_pages": report.plan.scope_pages,
        "low_pages": report.plan.low_pages,
        "conf_unreadable_pages": report.plan.conf_unreadable_pages,
        "totals": report.plan.totals(),
        "by_doc": [
            {
                "doc_id": d.doc_id,
                "source_type": d.source_type,
                "status": d.status,
                "low_pages": d.low_pages,
                "newly_advisory": d.newly_advisory,
                "already_advisory": d.already_advisory,
                "already_carrying": d.already_carrying,
                "exempt_figure_text": d.exempt_figure_text,
                "unmapped": d.unmapped,
                "by_language": d.by_language,
                "claim_ids": d.to_stamp,
            }
            for d in report.plan.by_doc
        ],
        "applied": {
            "documents": report.applied_documents,
            "touched": report.touched,
            "flipped": report.flipped,
            "tensions_needs_reeval": report.tensions_reeval,
            "contradict_jobs": report.contradict_jobs,
        },
        "revert_plan": report.revert_plan,
    }
