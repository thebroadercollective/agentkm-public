"""Offline walk/run throughput estimator (OI-105).

Derives extraction units, LLM requests, page-equivalents and per-scenario extract
makespan hours for a corpus, from a manifest, using ONLY measured constants. It opens
NO database connection and makes NO network / LLM call — it is a pure cost model plus a
`fitz`-based corpus measurer, so it can be re-run at any time (before `run`, and
re-calibrated after the walk) without a live system.

WHY A MODULE, NOT A MARKDOWN TABLE
    The same model must be re-run for the `run`-stage decision (500-1,000 docs) and
    re-calibrated against `km.jobs.started_at/finished_at` after the walk. A table baked
    into a doc rots in one session — this repo's demonstrated failure mode. The durable
    narrative lives in `docs/plans/walk-throughput-plan.md`; the numbers in it are produced
    HERE so they cannot silently drift from the model.

MEASURED CONSTANTS (every one carries its provenance below)
    All journald windows and DB queries behind these constants are recorded in
    docs/plans/walk-throughput-plan.md §"Provenance". The crawl referenced is the
    11-document crawl of 2026-07-19..20.

Public API
    measure_corpus(manifest_path) -> list[FileMeasure]   # needs fitz + the corpus files
    estimate(rows, scenario, passes=...) -> Estimate      # pure arithmetic, no I/O
    page_equivalents(tokens) -> float
    submission_order(rows) -> list[FileMeasure]           # longest-processing-time-first

CLI
    python -m km.evalx.walk_estimate <manifest.json>
        prints the three-scenario ETA table and the LPT submission order.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------------------
# Measured constants  (OI-105, session 12 — see walk-throughput-plan.md provenance)
# ---------------------------------------------------------------------------

#: Canonicalization inflates raw extracted BGE-M3 tokens. Backtested against the live
#: crawl's canonical token counts vs the raw parse-side counts.
CANON_INFLATION = 1.06

#: An OCR-routed page contributes ~this many canonical tokens (median OCR page output).
OCR_TOKENS_PER_PAGE = 500

#: Canonical tokens per eligible text chunk. Live crawl: 253,357 canonical tokens / 391
#: text chunks.
TOKENS_PER_CHUNK = 648

#: Table chunks add to the extraction-unit count beyond text chunks. Live crawl:
#: 103 table / 386 text chunks, HALVED because that ratio is aes-dominated (aes alone has
#: 87 table chunks) and does not generalise — per-document error is +/-50%; the corpus
#: aggregate backtests to 0.94x. See risks in the plan doc.
TABLE_CHUNK_RATIO = 0.13

#: Default extraction passes: the crawl-measured value the backtests are pinned on (the pre-unit-indexed six-pass
#: loop), used only when km.toml cannot be read. It is NOT production's count: the authoritative value is the
#: EFFECTIVE pass count, :func:`passes_from_toml` (OI-1114: with [extraction.unit_indexed] on, that table's fixed
#: claim passes plus one for the relation step; [extraction].passes_max is overridden). Pass `passes=`.
DEFAULT_PASSES = 6

#: LLM requests issued per unit-pass. Live crawl journald: 999 extract requests for 3,030
#: unit-passes (3.03 units per request; batch cap is 4, the shortfall is bisection/retry).
REQ_PER_UNIT_PASS = 0.330

#: A page-equivalent (PE) is defined as this many canonical BGE-M3 tokens. Measured:
#: 798,730 native tokens / 1,567 native PDF pages = 510 tok/page, rounded to 500 (also the
#: OCR-page figure, so PE is one consistent unit across native and scanned pages).
PE_TOKENS = 500

#: Saturated AGGREGATE extract throughput, km-extract-1 at 8 streams, 1 endpoint. Live
#: crawl journald, first three full hours: 114 / 131 / 111 req/h -> ~119. Already includes
#: the claim-plane tax (regen_pages shares this endpoint via generate_model()).
AGG_REQ_PER_HOUR_CONC8 = 119

#: Single-stream extract throughput. Live crawl journald: 33/23/23/27 -> ~26 req/h.
REQ_PER_HOUR_SINGLE_STREAM = 26

#: Per-stream throughput at conc-8 (aggregate 119 / ~8, contended by the claim plane).
#: This is the rate a single serial document sees while the endpoint is saturated.
PER_STREAM_REQ_PER_HOUR_AT_CONC8 = 15

#: ⚠ OI-434 (2026-09-20): there is no second extract endpoint any more — extraction is ONE
#: tensor-parallel engine across both GPUs (km-extract-2 RETIRED), so every `oi62*` scenario
#: below is HISTORY and the multiplier is not a plan for capacity that can be added.
#: OI-62 aggregate multiplier from a SECOND extract endpoint (km-extract-2, on
#: gpu-host-gpu-b since 2026-08-16; on gpu-node-4 when this figure was ASSUMED).
#: ASSUMPTION, not a measurement — never measured on any host; the co-resident
#: GPU also hosts km-ocr (same pairing on gpu-node-4 before), so real gain may be < 2x.
#: The decode_bench probe (OI-105 step 16) is the check on this figure.
OI62_AGG_MULTIPLIER = 1.85

#: OI-102 within-document parallel-extract speedup (chunk-group parallelism inside one
#: doc). Inherited from session-5/10, NOT re-measured (needs model calls). Scenario C
#: depends on it and is labelled dependent-on-unverified in the plan doc.
OI102_WITHIN_DOC_SPEEDUP = 2.81

#: Packing inefficiency: the crawl extract window ran at avg concurrency 4.23, not 8, so a
#: real campaign never perfectly saturates. +15% on the binding term.
PACKING_OVERHEAD = 1.15


@dataclass(frozen=True)
class _Scenario:
    """Per-scenario extract-plane rates (requests/hour)."""

    name: str
    aggregate_req_per_hour: float
    #: rate a single serial (longest) document's requests complete at, under this
    #: scenario's contention.
    single_doc_req_per_hour: float


# today: 1 endpoint x 8 streams; the claim plane shares it (generate_model()).
# oi62:  + km-extract-2 (1.85x aggregate); a lone big doc sees less contention (~20 req/h,
#        the "once alone" figure) but does NOT itself use the 2nd endpoint (still one doc).
# oi62+oi102: OI-102 lets one document fan across streams -> single-stream x 2.81.
SCENARIOS: dict[str, _Scenario] = {
    "today": _Scenario(
        "today",
        aggregate_req_per_hour=AGG_REQ_PER_HOUR_CONC8,
        single_doc_req_per_hour=PER_STREAM_REQ_PER_HOUR_AT_CONC8,
    ),
    "oi62": _Scenario(
        "oi62",
        aggregate_req_per_hour=AGG_REQ_PER_HOUR_CONC8 * OI62_AGG_MULTIPLIER,
        single_doc_req_per_hour=20.0,
    ),
    "oi62+oi102": _Scenario(
        "oi62+oi102",
        aggregate_req_per_hour=AGG_REQ_PER_HOUR_CONC8 * OI62_AGG_MULTIPLIER,
        single_doc_req_per_hour=REQ_PER_HOUR_SINGLE_STREAM * OI102_WITHIN_DOC_SPEEDUP,
    ),
}


# ---------------------------------------------------------------------------
# data types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FileMeasure:
    """One corpus file's measured extraction inputs."""

    path: str
    raw_tokens: int
    ocr_pages: int

    def canonical_tokens(self) -> float:
        return self.raw_tokens * CANON_INFLATION + self.ocr_pages * OCR_TOKENS_PER_PAGE

    def units(self) -> float:
        """Extraction units = eligible text chunks x (1 + table ratio)."""
        return (self.canonical_tokens() / TOKENS_PER_CHUNK) * (1.0 + TABLE_CHUNK_RATIO)

    def requests(self, passes: int) -> float:
        return self.units() * passes * REQ_PER_UNIT_PASS


@dataclass(frozen=True)
class Estimate:
    scenario: str
    passes: int
    units: float
    requests: float
    page_equivalents: float
    #: total requests / aggregate endpoint throughput
    aggregate_hours: float
    #: longest single document's requests / this scenario's single-doc rate (serial floor)
    longest_doc_hours: float
    #: max(aggregate, longest_doc) x packing overhead — what the campaign actually takes
    makespan_hours: float
    #: True when the longest-document serial floor, not aggregate throughput, sets makespan
    longest_doc_binds: bool


# ---------------------------------------------------------------------------
# the cost model  (pure arithmetic — no I/O)
# ---------------------------------------------------------------------------


def page_equivalents(tokens: float) -> float:
    """Canonical BGE-M3 tokens -> page-equivalents (PE = 500 canonical tokens)."""
    return tokens / PE_TOKENS


def estimate(rows: list[FileMeasure], scenario: str, passes: int = DEFAULT_PASSES) -> Estimate:
    """Project extraction cost + extract-plane makespan for a corpus.

    `rows` are per-file measures (from measure_corpus, or hand-supplied for a backtest).
    `scenario` is a key of SCENARIOS. `passes` should come from :func:`passes_from_toml` (the
    effective count, OI-1114) — never [extraction].passes_max, and never a hardcoded value at the
    call site other than the tested default.
    """
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}; choose from {sorted(SCENARIOS)}")
    sc = SCENARIOS[scenario]

    total_units = sum(r.units() for r in rows)
    total_requests = sum(r.requests(passes) for r in rows)
    total_canonical = sum(r.canonical_tokens() for r in rows)

    aggregate_hours = (
        total_requests / sc.aggregate_req_per_hour if sc.aggregate_req_per_hour else 0.0
    )
    longest_doc_requests = max((r.requests(passes) for r in rows), default=0.0)
    longest_doc_hours = (
        longest_doc_requests / sc.single_doc_req_per_hour if sc.single_doc_req_per_hour else 0.0
    )

    binding = max(aggregate_hours, longest_doc_hours)
    return Estimate(
        scenario=scenario,
        passes=passes,
        units=total_units,
        requests=total_requests,
        page_equivalents=page_equivalents(total_canonical),
        aggregate_hours=aggregate_hours,
        longest_doc_hours=longest_doc_hours,
        makespan_hours=binding * PACKING_OVERHEAD,
        longest_doc_binds=longest_doc_hours > aggregate_hours,
    )


def submission_order(rows: list[FileMeasure], passes: int = DEFAULT_PASSES) -> list[FileMeasure]:
    """Longest-processing-time-first: submit the heaviest documents at the lowest
    `--priority` number so the serial makespan floor (the biggest doc) starts early.
    Ordering key is the projected request count, which is now computable offline — NOT
    file bytes (a 168-page OCR-only scan has zero native text but huge cost)."""
    return sorted(rows, key=lambda r: r.requests(passes), reverse=True)


# ---------------------------------------------------------------------------
# corpus measurement  (needs fitz + the corpus files; imports lazily)
# ---------------------------------------------------------------------------


def _load_manifest(manifest_path: str | Path) -> list[dict]:
    data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    for key in ("files", "documents"):
        if isinstance(data.get(key), list):
            return data[key]
    # dict-of-something: take the first list value
    for value in data.values():
        if isinstance(value, list):
            return value
    raise ValueError(f"{manifest_path}: could not locate the file list in the manifest")


def _bge_tokenizer():
    from tokenizers import Tokenizer  # type: ignore

    repo_root = Path(__file__).resolve().parents[3]
    return Tokenizer.from_file(str(repo_root / "models" / "bge-m3-tokenizer.json"))


def _count_tokens(tok, text: str) -> int:
    if not text:
        return 0
    # Encode in bounded slices — the tokenizer truncates/allocates poorly on multi-MB
    # strings, and a large manual would otherwise blow memory.
    total = 0
    step = 200_000  # chars
    for i in range(0, len(text), step):
        total += len(tok.encode(text[i : i + step], add_special_tokens=False).ids)
    return total


def measure_corpus(manifest_path: str | Path) -> list[FileMeasure]:
    """Measure (raw_tokens, ocr_pages) per file, reproducing the intake parse-side probe.

    Uses PyMuPDF (fitz) for PDFs — a page is OCR-routed exactly when the pipeline's own
    per-page decision `parse.route_page` says so: the coverage probe `parse.page_needs_ocr`,
    then the active languages' text-layer check (session 142, TC-FA-7: a reversed-order
    Arabic-script page also goes to OCR). The probe is (`coverage_page_fraction` × the per-page
    `gates.density_norm`; Han-free pages keep the un-scaled default 0.25 * 1500 = 375, a
    dense Han page gets the zh-scaled bar once `zh` is active — OI-275 retired the local
    replica of that product); the rest are tokenized natively. HTML/MHTML/TXT are decoded
    with the exact km.ingest.parse helpers. PNG files are OCR-routed (1 page each).

    Requires the corpus files on disk (manifest `path` fields) and the BGE-M3 tokenizer.
    """
    from km.ingest.parse import (
        decode_text_bytes,
        html_to_markdown,
        route_page,
    )
    from km.ingest.pdf_digit_map import open_pdf

    # Read km.toml so the probe tracks the pipeline's `[gates_ingest]`, not a hardcode; an
    # unreadable toml means `route_page` runs on its documented defaults (no text-layer check).
    cfg: dict = {}
    try:
        import tomllib

        repo_root = Path(__file__).resolve().parents[3]
        cfg = tomllib.loads((repo_root / "km.toml").read_text(encoding="utf-8"))
    except Exception:  # pragma: no cover - falls back to the documented defaults
        pass

    tok = _bge_tokenizer()
    rows: list[FileMeasure] = []

    for rec in _load_manifest(manifest_path):
        path = Path(rec["path"])
        fmt = (rec.get("format") or path.suffix.lstrip(".")).lower()
        raw_tokens = 0
        ocr_pages = 0
        try:
            if fmt == "pdf":
                with open_pdf(path, cfg) as (pdf, digits):  # the text parse_pdf reads (OI-1230)
                    for i in range(pdf.page_count):
                        decision = route_page(pdf[i], cfg, digits=digits)
                        if decision.needs_ocr:
                            ocr_pages += 1
                        else:
                            raw_tokens += _count_tokens(tok, decision.text)
            elif fmt == "png":
                ocr_pages = 1
            elif fmt in ("html", "htm"):
                raw_tokens = _count_tokens(tok, html_to_markdown(path.read_bytes()))
            elif fmt == "mhtml":
                import email
                from email import policy as email_policy

                with open(path, "rb") as fh:
                    msg = email.message_from_binary_file(fh, policy=email_policy.default)
                md = ""
                for part in msg.walk():
                    if part.get_content_type() == "text/html":
                        payload = part.get_payload(decode=True)
                        if isinstance(payload, bytes):
                            md = html_to_markdown(payload)
                            break
                raw_tokens = _count_tokens(tok, md)
            elif fmt in ("txt", "md"):
                raw_tokens = _count_tokens(tok, decode_text_bytes(path.read_bytes()))
            else:  # unknown -> skip token contribution but keep the row visible
                pass
        except Exception as exc:  # noqa: BLE001 - a bad file must not sink the whole run
            print(f"  ! {path.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
        rows.append(FileMeasure(path=str(path), raw_tokens=raw_tokens, ocr_pages=ocr_pages))
    return rows


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def passes_from_toml(toml: dict) -> int:
    """Pass-equivalents a document costs under ``toml`` (DEP.10: the EFFECTIVE config, as the stage reads it).

    D-383 m6: through ``km.claims.extract._ext_cfg``, so ``[extraction.unit_indexed]``'s fixed pass count governs when
    the mode is on; its relation step adds ONE pass-equivalent (one request per batch of 4 chunks, the claim passes'
    top-level batching; an upper bound — the step never bisects except on a failure)."""
    from km.claims import unit_extract
    from km.claims.extract import _ext_cfg

    ext = _ext_cfg(toml)
    passes = int(ext["passes_max"])
    mode = unit_extract.unit_mode(ext)
    if mode is not None and mode.relation_step:
        passes += 1
    return passes


def _read_passes_from_toml() -> int:
    try:
        import tomllib

        repo_root = Path(__file__).resolve().parents[3]
        cfg = tomllib.loads((repo_root / "km.toml").read_text(encoding="utf-8"))
        return passes_from_toml(cfg)
    except Exception:  # pragma: no cover
        return DEFAULT_PASSES


def _main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m km.evalx.walk_estimate <manifest.json>", file=sys.stderr)
        return 2
    manifest = argv[0]
    passes = _read_passes_from_toml()
    print(f"measuring corpus from {manifest} (passes={passes}) ...", file=sys.stderr)
    rows = measure_corpus(manifest)

    total_units = sum(r.units() for r in rows)
    total_requests = sum(r.requests(passes) for r in rows)
    total_pe = page_equivalents(sum(r.canonical_tokens() for r in rows))
    total_ocr = sum(r.ocr_pages for r in rows)
    total_raw = sum(r.raw_tokens for r in rows)

    print(f"\nfiles={len(rows)}  raw_tokens={total_raw:,}  ocr_pages={total_ocr}")
    print(
        f"units={total_units:,.0f}  requests={total_requests:,.0f}  page_equivalents={total_pe:,.0f}"
    )

    print(f"\n{'scenario':<14}{'agg_h':>9}{'longest_h':>11}{'makespan_h':>12}{'days':>7}  binds")
    for name in ("today", "oi62", "oi62+oi102"):
        e = estimate(rows, name, passes=passes)
        binds = "longest-doc" if e.longest_doc_binds else "aggregate"
        print(
            f"{name:<14}{e.aggregate_hours:>9.1f}{e.longest_doc_hours:>11.1f}"
            f"{e.makespan_hours:>12.1f}{e.makespan_hours / 24:>7.1f}  {binds}"
        )

    print("\nlongest-processing-time-first submission order (submit the top rows at --priority 1):")
    for r in submission_order(rows, passes=passes)[:12]:
        print(f"  {r.requests(passes):>7.0f} req  {Path(r.path).name}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main(sys.argv[1:]))
