"""Corpus census — CPU-only text-layer probe over a directory of documents.

Mandated by the master plan's Wave 6b item list and addendum resolution 9 ("a
pre-campaign CPU-only corpus census measures the scanned fraction; if projected
OCR wall-clock > ~25% of extraction, the campaign runs two-phase"), but never
implemented until now. It is the first step of Phase 2's 2A and answers, before
any model endpoint is touched, three questions:

* **What is in the corpus?** format, page count, language, size — per document.
* **How much of it is scanned?** the text-layer probe, page by page, which decides
  the single-phase vs two-phase OCR schedule.
* **What can it measure?** the coverage of the eval strata the gates key on.

Design constraints this file honours:

* **Reuses the real pipeline's decisions, never re-implements them.** Format comes
  from ``identify.sniff_format`` (the same magic-byte routing intake uses), the
  per-page text-layer verdict IS ``parse.page_route`` — the ONE per-page decision
  ``parse_pdf`` takes: the coverage probe ``parse.page_needs_ocr``
  (``coverage_page_fraction`` × the per-page ``gates.density_norm`` — OI-275: a local
  ``0.25 × 1500`` replica called a dense Han page scanned that the pipeline parses
  natively) and then, for a page that clears it, the active languages' text-layer check
  (TC-FA-7: a reversed-order Arabic-script page also goes to OCR), and language
  comes from the fastText model ``langdetect`` uses. A census that guessed
  differently from the pipeline would be worse than no census.
* **Language is MEASURED, never inferred from filenames.** The corpus's
  ``conversions-fr-webinar.pdf`` is English — "fr" is *Final Rule* — and reading
  it as French is exactly the error this tool exists to prevent.
* **Read-only.** Nothing is written to the corpus, no document is ingested, no
  database is touched. Safe to run against a directory you do not own.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from km.ingest.identify import UnsupportedFormatError, sniff_format
from km.ingest.pdf_digit_map import open_pdf

#: Sniff tokens that carry no claim-bearing text layer to probe.
_IMAGE_FORMATS = frozenset({"png", "jpg"})


@dataclass
class DocCensus:
    """One document's measured facts. `None` fields mean "not applicable"."""

    path: str
    size_bytes: int
    fmt: str  # identify's sniff token, or "unreadable"/"unsupported"
    ingestible: bool  # would intake's accepted_extensions let it in?
    pages: int | None = None  # physical pages (paginated formats only)
    scanned_pages: int | None = None  # pages failing the text-layer probe
    language: str = "und"  # measured: any ISO code (en, ru, de, ja, ...) | mixed | und
    lang_confidence: float = 0.0
    encoding: str = ""  # detected source charset for byte-oriented text formats; "" = n/a
    note: str = ""

    @property
    def scanned_fraction(self) -> float | None:
        if not self.pages:
            return None
        return (self.scanned_pages or 0) / self.pages


@dataclass
class CorpusCensus:
    docs: list[DocCensus] = field(default_factory=list)

    @property
    def total_pages(self) -> int:
        return sum(d.pages or 0 for d in self.docs)

    @property
    def total_scanned_pages(self) -> int:
        return sum(d.scanned_pages or 0 for d in self.docs)

    @property
    def scanned_page_fraction(self) -> float:
        return (self.total_scanned_pages / self.total_pages) if self.total_pages else 0.0

    def by_format(self) -> Counter:
        return Counter(d.fmt for d in self.docs)

    def by_language(self) -> Counter:
        return Counter(d.language for d in self.docs)

    def by_encoding(self) -> Counter:
        """Counted over the documents an encoding APPLIES to (text formats), so a corpus of
        PDFs does not report a misleading 100% utf-8."""
        return Counter(d.encoding for d in self.docs if d.encoding)


def page_is_scanned(text: str, cfg: dict, *, active_set: frozenset[str] | None = None) -> bool:
    """The per-page verdict on a page's TEXT — the pipeline's OWN ``parse.page_route`` (``_probe_pdf`` has the page and
    asks ``parse.route_page``, which adds the letter-damage check, OI-1284).

    One call, not a re-derived rule: ``page_route`` is what ``parse_pdf`` asks for every page
    (the coverage probe, then the active languages' text-layer check — session 142, TC-FA-7),
    so a reversed-order Persian page the pipeline sends to OCR is counted as OCR here too. On
    a page with no Arabic-script finding it IS ``page_needs_ocr``, which keys ``chars_per_page_norm``
    PER PAGE through ``gates.density_norm`` (E9 B1 W1.5), so a dense Han page is judged at
    the zh-scaled bar once ``zh`` is active. The census used to multiply
    ``coverage_page_fraction × chars_per_page_norm`` itself (OI-275) and therefore kept the
    un-scaled 375-char bar the pipeline had already left. On Han-free pages the divisor is
    1.0 and the verdict is bit-identical to ``len(text.strip()) < 0.25 × 1500``.

    ``active_set`` is M-5 discipline: production passes nothing (live toml); tests pass the
    set so a verdict cannot silently flip with ``[languages].active``.
    """
    from km.ingest.parse import page_route

    return page_route(text, cfg, active_set=active_set).needs_ocr


def _probe_pdf(
    path: Path, cfg: dict, *, active_set: frozenset[str] | None = None
) -> tuple[int, int, str]:
    """(pages, scanned_pages, sample_text) for a PDF, by the parse_pdf rule (``parse.route_page``)."""
    from km.ingest.parse import route_page

    sample: list[str] = []
    with open_pdf(path, cfg) as (pdf, digits):  # the text parse_pdf reads (OI-1230)
        pages = pdf.page_count
        scanned = 0
        for i in range(pages):
            decision = route_page(pdf[i], cfg, active_set=active_set, digits=digits)
            if decision.needs_ocr:
                scanned += 1
            elif len(sample) < 12:  # enough prose for a confident language call
                sample.append(decision.text)
    return pages, scanned, "\n".join(sample)


def _document_text(
    path: Path, fmt: str, cfg: dict, *, active_set: frozenset[str] | None = None
) -> tuple[int | None, int | None, str, str]:
    """(pages, scanned_pages, text-for-language, source encoding). Text extraction here is
    deliberately cheap and lossy — it feeds fastText, not the claim store. The encoding is
    the PIPELINE's own detection (km.ingest.parse.detect_text_encoding): reading these files
    as utf-8/replace made the census blind to the OI-261 mojibake path."""
    if fmt == "pdf":
        pages, scanned, sample = _probe_pdf(path, cfg, active_set=active_set)
        return pages, scanned, sample, ""
    if fmt in _IMAGE_FORMATS:
        # A scanned image is 1 page and 100% scanned by construction: it has no
        # text layer to probe, and its language is unknowable until OCR runs.
        return 1, 1, "", ""
    if fmt in ("txt", "md", "code"):
        from km.ingest.parse import detect_text_encoding

        text, encoding = detect_text_encoding(path.read_bytes())
        return None, None, text[:200_000], encoding
    if fmt in ("html", "mhtml", "eml"):
        from km.ingest.parse import PARSERS, html_to_markdown_encoded

        if fmt == "html":
            # Same charset the parse stage would record (§A4 / OI-272), free here.
            markdown, encoding = html_to_markdown_encoded(path.read_bytes())
            return None, None, markdown[:200_000], encoding or ""
        if fmt == "mhtml":
            # A8: the mhtml parser now RECOVERS inline images as figures, so the derived
            # root it is handed is a place files get written. The census wants the markdown
            # only — hand it a throwaway directory rather than the process CWD, which is
            # what `Path(".")` meant before there was anything to write.
            import tempfile

            with tempfile.TemporaryDirectory(prefix="km-census-") as scratch:
                parsed = PARSERS["mhtml"](path, _stub_doc(), Path(scratch), {}, lambda: None)
                markdown = parsed.pagetexts[0].markdown[:200_000]
                return None, None, markdown, parsed.encoding or ""
        return None, None, path.read_text(encoding="utf-8", errors="replace")[:200_000], ""
    return None, None, "", ""


def _stub_doc():
    """parse_mhtml only touches doc_id (error text) — a stub keeps the census
    free of DB/ingest coupling."""
    import uuid

    from km.ingest.parse import DocInfo

    return DocInfo(
        doc_id=uuid.uuid4(), sha256="0" * 64, ext="mhtml", source_type="other", meta={}, filename=""
    )


def _measure_language(text: str, cfg: dict) -> tuple[str, float]:
    """Document language via the SAME fastText path the pipeline uses.

    Never guesses from the filename: the corpus's `conversions-fr-webinar.pdf` is
    English ("fr" = Final Rule), and a marker-based reading gets it wrong.

    Note the real pipeline shape — `detect_paragraphs` labels each paragraph and
    `doc_language` takes those LABELS and applies the majority/mixed rule. Handing
    `doc_language` the raw text instead type-checks fine and silently returns
    'und' for everything (Counter over a str counts characters, so nothing ever
    votes). E8: the census runs the SAME smoothing pass the pipeline runs — otherwise a
    censused corpus and the ingested corpus report different languages for the same file,
    and the T7 census is what the manifest's expectations are checked against.
    Deliberately no try/except: a missing model is a ConfigError that must
    fail loud, not degrade every document to 'und' — a censused corpus that
    quietly reports no detectable language is worse than no census.
    """
    if not text.strip():
        return "und", 0.0
    from km.common.lang import active as active_languages
    from km.common.lang import first_class as cfg_first_class
    from km.common.lang import foreign_script_share as cfg_foreign_script_share
    from km.common.lang import smoothing_max_distance as cfg_smoothing_max_distance
    from km.common.lang import smoothing_min_letters as cfg_smoothing_min_letters
    from km.ingest.langdetect import (
        DEFAULT_MIN_CONFIDENCE,
        cfg_mixed_min_mass_share,
        detect_paragraphs_full,
        doc_language,
        settle_home_language,
        smooth_paragraph_labels,
    )

    lcfg = cfg.get("langdetect", {})
    min_conf = float(lcfg.get("min_confidence", DEFAULT_MIN_CONFIDENCE))
    mixed_fraction = float(lcfg.get("mixed_secondary_fraction", _default_mixed_fraction()))
    active = active_languages(cfg)
    # The census PREDICTS what the ingest stage will label a document, so it must read the same
    # three `[languages]` keys `langdetect.analyze_document` reads (review m3). They are equal to
    # the defaults today, which is exactly why passing the defaults instead was invisible: the
    # divergence would appear the day one of them is tuned, as a census that quietly disagrees
    # with the pipeline it exists to predict.
    labelled = smooth_paragraph_labels(
        text,
        settle_home_language(  # OI-1305: the stage's own step between detection and smoothing
            text,
            detect_paragraphs_full(
                text,
                min_confidence=min_conf,
                active=active,
                foreign_script_share=cfg_foreign_script_share(cfg),
            ),
            min_confidence=min_conf,
            second_share=mixed_fraction,
        ),
        max_distance=cfg_smoothing_max_distance(cfg),
        min_letters=cfg_smoothing_min_letters(cfg),
    )
    label = doc_language(
        labelled,
        mixed_secondary_fraction=mixed_fraction,
        first_class=cfg_first_class(cfg),
        text=text,
        mixed_min_mass_share=cfg_mixed_min_mass_share(lcfg),  # OI-638: the stage's own key
    )
    # `lang_confidence` widens with the label: it used to average the {en, ru} paragraphs only,
    # which reported 0.0 for every German document. It now averages every CONFIDENT non-inherited
    # paragraph — a deliberate change, and the census is the only consumer.
    confident = [p.conf for p in labelled if not p.inherited and p.label != "und"]
    mean_conf = sum(confident) / len(confident) if confident else 0.0
    return label, round(mean_conf, 4)


def _default_mixed_fraction() -> float:
    from km.ingest.langdetect import DEFAULT_MIXED_SECONDARY_FRACTION

    return DEFAULT_MIXED_SECONDARY_FRACTION


def census_file(
    path: Path, cfg: dict, accepted: set[str], *, active_set: frozenset[str] | None = None
) -> DocCensus:
    ext = path.suffix.lstrip(".").lower()
    size = path.stat().st_size
    try:
        fmt = sniff_format(path, ext, cfg)
    except UnsupportedFormatError:
        return DocCensus(
            path=path.name,
            size_bytes=size,
            fmt="unsupported",
            ingestible=False,
            note=f"no identify route for .{ext}",
        )
    except Exception as exc:
        return DocCensus(
            path=path.name, size_bytes=size, fmt="unreadable", ingestible=False, note=str(exc)[:120]
        )

    rec = DocCensus(path=path.name, size_bytes=size, fmt=fmt, ingestible=ext in accepted)
    try:
        pages, scanned, text, encoding = _document_text(path, fmt, cfg, active_set=active_set)
    except Exception as exc:
        rec.note = f"probe failed: {str(exc)[:100]}"
        return rec
    rec.pages, rec.scanned_pages, rec.encoding = pages, scanned, encoding
    if fmt in _IMAGE_FORMATS:
        rec.note = "scanned image — language unknown until OCR"
    else:
        rec.language, rec.lang_confidence = _measure_language(text, cfg)
    return rec


def run_census(root: Path, cfg: dict) -> CorpusCensus:
    accepted = {
        e.lstrip(".").lower()
        for e in [
            *(cfg.get("intake", {}).get("accepted_extensions") or []),
            *(cfg.get("intake", {}).get("code_extensions") or []),
        ]
    }
    docs = [
        census_file(p, cfg, accepted)
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.name.startswith(".")
    ]
    return CorpusCensus(docs=docs)


def ocr_schedule_note(
    c: CorpusCensus, ocr_pages_per_hour: float, extract_pages_per_hour: float
) -> str:
    """Addendum resolution 9's decision, stated with its inputs.

    Two-phase when projected OCR wall-clock exceeds ~25% of extraction. Reported
    as advice with the arithmetic shown — the throughput terms are Wave-2
    measurements and deserve to be re-checked, not silently trusted.
    """
    ocr_h = c.total_scanned_pages / ocr_pages_per_hour if ocr_pages_per_hour else 0.0
    ext_h = c.total_pages / extract_pages_per_hour if extract_pages_per_hour else 0.0
    if ext_h <= 0:
        return "insufficient data for an OCR schedule decision"
    ratio = ocr_h / ext_h
    verdict = "TWO-PHASE" if ratio > 0.25 else "single-phase"
    return (
        f"{verdict}: OCR {c.total_scanned_pages} pages ~{ocr_h:.1f}h vs extraction "
        f"{c.total_pages} pages ~{ext_h:.1f}h = {ratio:.0%} of extraction "
        f"(resolution 9 threshold: 25%)"
    )


#: Encodings that are Unicode, i.e. NOT legacy-codec documents (review m3).
_UNICODE_ENCODINGS = frozenset({"utf-8", "utf-8-sig", "utf-16", "utf-32"})


def to_json(c: CorpusCensus) -> str:
    return json.dumps(
        {
            "documents": [
                {
                    "path": d.path,
                    "size_bytes": d.size_bytes,
                    "format": d.fmt,
                    "ingestible": d.ingestible,
                    "pages": d.pages,
                    "scanned_pages": d.scanned_pages,
                    "language": d.language,
                    "lang_confidence": d.lang_confidence,
                    "encoding": d.encoding,
                    "note": d.note,
                }
                for d in c.docs
            ],
            "totals": {
                "documents": len(c.docs),
                "ingestible": sum(1 for d in c.docs if d.ingestible),
                "pages": c.total_pages,
                "scanned_pages": c.total_scanned_pages,
                "scanned_page_fraction": round(c.scanned_page_fraction, 4),
                "by_format": dict(sorted(c.by_format().items())),
                "by_language": dict(sorted(c.by_language().items())),
                "by_encoding": dict(sorted(c.by_encoding().items())),
                # The LEGACY-CODEC count (review m3): Unicode encodings — plain UTF-8, a
                # BOM'd `utf-8-sig`, UTF-16/UTF-32 — carry no transcoding risk and must not
                # inflate the number the owner reads at census time. `utf-8-replace` DOES
                # count: it means nothing decoded cleanly.
                "non_utf8_documents": sum(
                    1 for d in c.docs if d.encoding and d.encoding not in _UNICODE_ENCODINGS
                ),
            },
        },
        indent=2,
        ensure_ascii=False,
    )
