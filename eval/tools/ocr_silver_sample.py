#!/usr/bin/env python3
"""L3-T0 — OCR-silver page inventory, stratified sampler, and blind staging tool.

Evolution-2 **E5 leg 3** (`docs/plans/evolution-2/e5-legs23-plan.md` §L3-T0, binding review
deltas **F4**, **F7**, **F11**). This tool prepares the ~55-page real-scan sample that two
independent blind Fable transcription lanes (L3-T1) will read, and it is the *mechanism*
that makes those lanes blind.

Four subcommands
----------------
``inventory``
    Walk ``/srv/km/derived/pagetext/<sha>/NNNN.json``, keep the records whose ``source`` is
    ``ocr`` (the persisted km-ocr output — 403 page-instances across 11 documents as of
    session 60), join each to its full-resolution page image
    ``/srv/km/derived/pages/<sha>/NNNN.png`` (**missing image = loud failure**, never a
    silent skip), and attach per-document metadata: ``language`` and the page-scoped
    ``km.doc_regions`` quarantine code.  Emits ``inventory.jsonl``.  ``--sha-filter``
    (session-61 review delta **F5**) scopes the walk to a named sub-corpus, so a later
    leg never drags in an earlier leg's pages.

``thumbnails``
    Downscaled JPEGs (max dimension ~700 px, quality ~60) for every inventoried page —
    only full PNGs exist on disk (**F11**) and the Opus layout/quality classification pass
    reads thumbnails, not originals.

``sample``
    The seeded stratified draw over the classification file the Opus pass produces.
    Forced inclusions (**F4**): every page in ``--forced-languages`` (default ``ru`` —
    leg-3 behavior; pass ``''``/``none`` on an all-RU substrate, session-61 review delta
    **F1**), all runaway pages, and **every** *other*-quarantined page whose persisted
    markdown is empty (``--min-quarantined-blank`` is only the availability floor, and 0
    is valid — session-61 review delta **F5**).  Remaining slots are allocated across
    layout × quality strata by largest-remainder proportional allocation, with a per-document
    cap (default 10) and a deterministic seed.  ``--scan-manifest`` joins the ground-truth
    scan ``degradation_tier`` by sha256 into each row's ``tier`` field (delta **F2**),
    which ``ocr_silver_score.py rollup --field tier`` then keys on.

``stage``
    **F7 — blindness is a mechanism, not a policy.** Copies the sampled full-resolution
    PNGs into a neutral directory tree under opaque names ``page-001.png`` … with an
    *independently* seeded shuffle per pass, so pass 1 and pass 2 see different orderings
    and no document grouping. The opaque → (sha, page) mapping is written ONLY to the
    orchestrator manifest ``staging-map.json``; the staged trees contain nothing but images.

Safety posture
--------------
Read-only apart from its own outputs. **No served endpoint, no model call, no DB write.**
The single database access is one bounded, index-backed read of ``km.documents`` +
``km.doc_regions`` (14 rows live) inside a read-only transaction with
``SET LOCAL statement_timeout='10s'`` — OI-201 discipline. ``--doc-meta`` bypasses the DB
entirely with a JSON file, which is how every unit test runs.

Every filesystem root is injectable so the whole tool is exercisable on tmp fixtures.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

DEFAULT_PAGETEXT_ROOT = Path("/srv/km/derived/pagetext")
DEFAULT_PAGES_ROOT = Path("/srv/km/derived/pages")
DEFAULT_OUT_DIR = Path("eval/silver/ocr-fable")

LAYOUT_CLASSES = ("table", "figure_heavy", "multi_column", "dense_plain", "sparse")
QUALITY_TIERS = ("clean", "degraded")

DEFAULT_SEED = 60
DEFAULT_TARGET = 55
DEFAULT_PER_DOC_CAP = 10
DEFAULT_MIN_QUARANTINED_BLANK = 2
#: Session-61 review delta F1 — the leg-3 behavior ("force every RU page") is now the
#: DEFAULT of a parameter, not a hard-coded rule; an all-RU substrate passes it empty.
DEFAULT_FORCED_LANGUAGES = ("ru",)
#: E6 round-1b (owner ruling S72 #1) — the pack's default orientation label.
DEFAULT_ORIENTATION = "upright"
DEFAULT_MAX_DIM = 700
DEFAULT_QUALITY = 60
PASS_NAMES = ("pass1", "pass2")

#: Trust label pinned by review delta F12 — used verbatim in every leg-3 product.
TRUST_LABEL = "Fable-silver (machine, OCR)"


class InventoryError(RuntimeError):
    """The pagetext / page-image / metadata joins did not close. Always fatal."""


class SamplingError(RuntimeError):
    """The requested draw is not satisfiable, or its inputs are malformed."""


class StagingError(RuntimeError):
    """The blind staging tree cannot be written safely."""


# --------------------------------------------------------------------------- data model


@dataclass(frozen=True)
class DocMeta:
    """Per-document facts the inventory needs, from ``km.documents``/``km.doc_regions``."""

    sha256: str
    filename: str
    source_type: str
    language: str
    quarantine_by_page: Mapping[int, str]


@dataclass(frozen=True)
class PageRecord:
    """One persisted km-ocr page instance joined to its image and document metadata."""

    sha256: str
    page: int
    image_path: str
    filename: str
    source_type: str
    language: str
    ocr_conf: float | None
    ocr_runaway: bool
    ocr_runaway_reason: str | None
    ocr_abstained: bool
    ocr_near_blank: bool
    #: Whitespace-stripped length of the persisted markdown — 0 means "no text survived",
    #: which is exactly the F4 blank-page population.
    markdown_len: int
    quarantine_code: str | None

    @property
    def key(self) -> tuple[str, int]:
        return (self.sha256, self.page)


@dataclass(frozen=True)
class Classification:
    """One Opus layout/quality verdict for a page (steers sampling; not a yardstick label)."""

    sha256: str
    page: int
    layout_class: str
    quality_tier: str

    @property
    def key(self) -> tuple[str, int]:
        return (self.sha256, self.page)


@dataclass(frozen=True)
class SampleRow:
    """A drawn page, carrying its stratum and the reason it was drawn."""

    sha256: str
    page: int
    image_path: str
    filename: str
    language: str
    source_type: str
    layout_class: str
    quality_tier: str
    ocr_conf: float | None
    runaway: bool
    quarantine_code: str | None
    markdown_len: int
    #: ``""`` for a proportionally drawn page; otherwise the forced language (``ru``) /
    #: ``runaway`` / ``quarantined_blank`` (review delta F4).
    forced_reason: str
    #: Ground-truth scan degradation tier (``light``/``medium``/``heavy``/``severe``),
    #: joined by sha256 from a scan manifest (session-61 review delta F2). ``None`` when
    #: no scan manifest was supplied or the document has no row in it. Distinct from
    #: ``quality_tier``, which is the Opus visual ``{clean, degraded}`` guess.
    tier: str | None = None
    #: OI-288 page orientation as produced by the scan simulator — ``upright`` unless the
    #: flip record says otherwise (``mirror_lr`` / ``mirror_ud`` / …). E6 round-1b (owner
    #: ruling S72 #1, option A: keep + LABEL the misoriented pages). **Seam:** a sibling
    #: lane is landing ``eval/tools/oi288_orientation.py::orientation_for(sha256, page)``;
    #: until it exists this column is filled from the flip record directly via
    #: :func:`load_orientation_map`, which reads the same JSON that tool will read.
    orientation: str = "upright"

    @property
    def key(self) -> tuple[str, int]:
        return (self.sha256, self.page)

    @property
    def stratum(self) -> tuple[str, str, str]:
        return (self.language, self.layout_class, self.quality_tier)


# ----------------------------------------------------------------------------- inventory


def iter_ocr_pagetext(
    pagetext_root: Path, sha_filter: Collection[str] | None = None
) -> Iterator[tuple[str, int, dict[str, Any]]]:
    """Yield ``(sha256, page, record)`` for every pagetext JSON with ``source == 'ocr'``.

    ``sha_filter`` (review delta F5) scopes the walk to the listed documents, so a run
    can inventory a new sub-corpus without dragging in earlier legs' pages.
    """
    for doc_dir in sorted(p for p in Path(pagetext_root).iterdir() if p.is_dir()):
        if sha_filter is not None and doc_dir.name not in sha_filter:
            continue
        for json_path in sorted(doc_dir.glob("*.json")):
            try:
                record = json.loads(json_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:  # pragma: no cover - I/O guard
                raise InventoryError(f"unreadable pagetext {json_path}: {exc}") from exc
            if record.get("source") != "ocr":
                continue
            page = record.get("page")
            if not isinstance(page, int):
                raise InventoryError(f"pagetext {json_path} has no integer page number")
            yield doc_dir.name, page, record


def build_inventory(
    *,
    pagetext_root: Path = DEFAULT_PAGETEXT_ROOT,
    pages_root: Path = DEFAULT_PAGES_ROOT,
    doc_meta: Mapping[str, DocMeta],
    sha_filter: Collection[str] | None = None,
) -> list[PageRecord]:
    """Join persisted OCR pagetext to page images and document metadata.

    Fails loudly (never silently skips) on a missing page image or a document with no
    metadata row — a silently short inventory would bias the whole leg-3 baseline.
    ``sha_filter`` scopes the walk (review delta F5); documents outside it are never
    read, so they need no metadata row either.
    """
    records: list[PageRecord] = []
    for sha, page, raw in iter_ocr_pagetext(Path(pagetext_root), sha_filter):
        meta = doc_meta.get(sha)
        if meta is None:
            raise InventoryError(f"no document metadata for sha {sha} (page {page})")
        image = Path(pages_root) / sha / f"{page:04d}.png"
        if not image.is_file():
            raise InventoryError(f"missing page image for {sha} p{page}: {image}")
        markdown = raw.get("markdown") or ""
        conf = raw.get("ocr_conf")
        records.append(
            PageRecord(
                sha256=sha,
                page=page,
                image_path=str(image),
                filename=meta.filename,
                source_type=meta.source_type,
                language=meta.language,
                ocr_conf=float(conf) if isinstance(conf, int | float) else None,
                ocr_runaway=bool(raw.get("ocr_runaway")),
                ocr_runaway_reason=raw.get("ocr_runaway_reason"),
                ocr_abstained=bool(raw.get("ocr_abstained")),
                ocr_near_blank=bool(raw.get("ocr_near_blank")),
                markdown_len=len(markdown.strip()),
                quarantine_code=meta.quarantine_by_page.get(page),
            )
        )
    records.sort(key=lambda r: r.key)
    return records


def write_inventory(records: Sequence[PageRecord], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(asdict(record), ensure_ascii=False, sort_keys=True) + "\n")


def load_inventory(path: Path) -> list[PageRecord]:
    out: list[PageRecord] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(PageRecord(**json.loads(line)))
    return out


def load_doc_meta_from_json(path: Path) -> dict[str, DocMeta]:
    """Read the DB-free metadata escape hatch (also the unit-test path)."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {
        sha: DocMeta(
            sha256=sha,
            filename=body.get("filename", ""),
            source_type=body.get("source_type", ""),
            language=body.get("language", ""),
            quarantine_by_page={
                int(k): v for k, v in (body.get("quarantine_by_page") or {}).items()
            },
        )
        for sha, body in raw.items()
    }


def parse_sha_filter(value: str | None) -> set[str] | None:
    """Parse ``--sha-filter``: a comma-separated sha list OR a file with one sha per line.

    A value naming an existing file is read line-by-line (blank lines and ``#`` comments
    ignored); anything else is split on commas. ``None`` means "no filter" (review F5).
    """
    if value is None:
        return None
    candidate = Path(value)
    if candidate.is_file():
        raw: Iterable[str] = candidate.read_text(encoding="utf-8").splitlines()
    else:
        raw = value.split(",")
    shas = {item.strip() for item in raw}
    return {sha for sha in shas if sha and not sha.startswith("#")}


def parse_forced_languages(value: str | None) -> tuple[str, ...]:
    """Parse ``--forced-languages`` (review delta F1).

    ``None`` keeps the default (``ru``); ``""`` or ``none`` disables language forcing
    entirely; otherwise a comma-separated list, lower-cased.
    """
    if value is None:
        return DEFAULT_FORCED_LANGUAGES
    if value.strip().lower() in ("", "none"):
        return ()
    return tuple(item.strip().lower() for item in value.split(",") if item.strip())


def load_scan_manifest_tiers(path: Path) -> dict[str, str]:
    """Read ``output_sha256 → degradation_tier`` from a scan-simulation manifest (F2).

    The shape is ``{"documents": [{"output_sha256": …, "degradation_tier": …}, …]}``
    (``~/source/corpus-prep/scan-manifest.json``). Rows missing either field are skipped:
    an absent tier is a legitimate ``null``, never an invented value.
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    documents = raw.get("documents") if isinstance(raw, Mapping) else raw
    tiers: dict[str, str] = {}
    for row in documents or []:
        if not isinstance(row, Mapping):
            continue
        sha, tier = row.get("output_sha256"), row.get("degradation_tier")
        if isinstance(sha, str) and isinstance(tier, str):
            tiers[sha] = tier
    return tiers


def effective_tier_by_sha(
    shas: Iterable[str],
    tier_by_sha: Mapping[str, str] | None,
    *,
    default_tier: str | None = None,
) -> dict[str, str]:
    """Ground-truth tier per document, with an explicit label for documents that have none.

    E6 round-1b: the corpus mixes SYNTHETIC scans (which carry a scan-simulator
    ``degradation_tier``) with REAL scans (which carry none). Silently leaving the real
    ones ``None`` would make "light/medium" un-filterable and would let a real page
    masquerade as a ground-truth tier; ``default_tier`` names them instead (the 1b pack
    uses ``real_clean``).
    """
    tiers = dict(tier_by_sha or {})
    out: dict[str, str] = {}
    for sha in shas:
        if sha in tiers:
            out[sha] = tiers[sha]
        elif default_tier is not None:
            out[sha] = default_tier
    return out


def load_exclusion_keys(paths: Iterable[Path | str]) -> set[tuple[str, int]]:
    """``(sha256, page)`` keys already drawn into earlier packs' ``sample-manifest.jsonl``.

    E6 round-1b: the gate pack must be DISJOINT from ``eval/silver/ocr-fable`` and
    ``eval/silver/ocr-fable-ru`` — a page transcribed once is not fresh silver.
    """
    keys: set[tuple[str, int]] = set()
    for path in paths:
        for row in load_sample_manifest(Path(path)):
            keys.add(row.key)
    return keys


def load_orientation_map(path: Path | str) -> dict[tuple[str, int], str]:
    """Read the OI-288 flip record into ``(sha256, page) → orientation``.

    Shape: a JSON list of objects carrying ``sha256``, ``page`` and ``orientation``
    (``eval/reports/session-71/e6/investigations/flips.json``). Pages absent from the
    record are upright by construction — the investigation enumerated every anomalous
    page. **Seam:** the sibling lane's ``oi288_orientation.orientation_for`` reads the
    same file; when it lands this loader is the place to delegate. (That lane has since
    regenerated the record as ``orientation.jsonl`` with all 54 rows sha-keyed; the 1b
    pack was drawn against ``flips.json`` and stays pinned to it.)

    **A record that carries an orientation but no ``sha256`` cannot be keyed, and is NOT
    dropped silently** (review round 1, m2): the count and the affected basenames go to
    stderr. In ``flips.json`` these are the four ``eval/synthetic-run`` ``sp-s*`` scans
    (two contract, one standard, one techdoc; all ``rot180``), which are not in ``km``
    today but WILL be after the E-smoke reset — at which point "absent from the record ⇒
    upright" would quietly stop holding.
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = raw.get("pages", raw.get("flips", [])) if isinstance(raw, Mapping) else raw
    out: dict[tuple[str, int], str] = {}
    unkeyed: list[str] = []
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        sha, page, orient = row.get("sha256"), row.get("page"), row.get("orientation")
        if isinstance(sha, str) and isinstance(page, int) and isinstance(orient, str):
            out[(sha, page)] = orient
        elif isinstance(orient, str) and orient != DEFAULT_ORIENTATION:
            label = row.get("basename") or row.get("path") or "<unnamed>"
            unkeyed.append(f"{label} p{row.get('page')} ({orient})")
    if unkeyed:
        print(
            f"orientation record {path}: {len(unkeyed)} non-upright record(s) carry no sha256 "
            f"and cannot be keyed — {', '.join(sorted(unkeyed))}",
            file=sys.stderr,
        )
    return out


def apply_language_map(
    records: Sequence[PageRecord], language_by_sha: Mapping[str, str]
) -> list[PageRecord]:
    """Override per-document language — the SOURCE language rule for synthetic scans.

    A scan-simulated copy's detected language is the language of a degraded image, and
    for the 1b population it reads ``und`` on several documents. Plan §2.2 ``[V17]``: a
    synthetic scan page takes the language of the document it is a scan OF
    (``scan_of_sha256`` → ``km.documents.language``), never the ``und`` field. ``und`` is
    therefore refused as a mapped value: an unresolved language must fail loudly.
    """
    bad = sorted(
        sha for sha, lang in language_by_sha.items() if (lang or "").lower() in ("", "und")
    )
    if bad:
        raise SamplingError(
            f"language map assigns 'und'/empty to {len(bad)} document(s), e.g. {bad[:3]} — "
            "the per-language rule forbids it (plan §2.2 [V17])"
        )
    out: list[PageRecord] = []
    for record in records:
        lang = language_by_sha.get(record.sha256)
        out.append(record if lang is None else replace(record, language=lang))
    return out


def load_language_map(path: Path | str) -> dict[str, str]:
    """Read ``{sha256: language}`` for :func:`apply_language_map`."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise SamplingError(f"{path}: language map must be a JSON object of sha256 → language")
    return {str(k): str(v) for k, v in raw.items()}


def filter_population(
    records: Sequence[PageRecord],
    classifications: Sequence[Classification],
    *,
    tier_by_sha: Mapping[str, str] | None = None,
    allowed_tiers: Collection[str] | None = None,
    exclude_keys: Collection[tuple[str, int]] = (),
    exclude_layouts: Collection[str] = (),
    allowed_quality_tiers: Collection[str] | None = None,
    drop_quarantined: bool = False,
    drop_blank: bool = False,
) -> list[PageRecord]:
    """Narrow an inventory to a stated POPULATION before any draw is made.

    E6 round-1b needs the population and the draw to be separable, because the population
    rule is the pre-registered object (`[meta].ocr_pack_sha256` pins what came out of it):

    * ``allowed_tiers`` — ground-truth ``degradation_tier`` admission (the RULED gate
      population is light/medium, zero severe);
    * ``exclude_keys`` — pages already spent in an earlier pack (disjointness);
    * ``exclude_layouts`` — e.g. ``figure_heavy``, which the ruled clean-tier definition
      excludes and whose CERs are a silver artefact, not a transcription reading;
    * ``allowed_quality_tiers`` — the per-PAGE visual quality admission. This is what makes
      a REAL scan (which has no simulator ``degradation_tier``) arguable as light/medium:
      only a ``clean`` page is admitted, a ``degraded`` one never is;
    * ``drop_quarantined`` / ``drop_blank`` — the abstention population, measured by the
      ``ocr_empty_output_pages`` / ``ocr_near_blank_pages`` rows rather than by CER.

    Classification is required for every SURVIVING page (the layout filter and the later
    draw both key on it), and a missing one is fatal exactly as in :func:`select_sample`.
    """
    by_key = {c.key: c for c in classifications}
    excluded = set(exclude_keys)
    layouts = {item for item in exclude_layouts}
    tiers = dict(tier_by_sha or {})
    allowed = set(allowed_tiers) if allowed_tiers is not None else None

    kept: list[PageRecord] = []
    for record in records:
        if record.key in excluded:
            continue
        if allowed is not None and tiers.get(record.sha256) not in allowed:
            continue
        if drop_quarantined and record.quarantine_code:
            continue
        if drop_blank and record.markdown_len == 0:
            continue
        cls = by_key.get(record.key)
        if cls is None:
            raise SamplingError(f"unclassified page in the inventory: {record.key}")
        if cls.layout_class in layouts:
            continue
        if allowed_quality_tiers is not None and cls.quality_tier not in allowed_quality_tiers:
            continue
        kept.append(record)
    kept.sort(key=lambda r: r.key)
    return kept


def parse_language_targets(value: str | None) -> dict[str, int] | None:
    """Parse ``--language-target`` (``ru=35,en=85``). ``None`` keeps the global target."""
    if value is None or not value.strip():
        return None
    out: dict[str, int] = {}
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise SamplingError(f"bad --language-target item {item!r}: expected LANG=N")
        lang, _, n = item.partition("=")
        try:
            out[lang.strip().lower()] = int(n)
        except ValueError as exc:
            raise SamplingError(f"bad --language-target item {item!r}: {exc}") from exc
    return out or None


def load_doc_meta_from_db(shas: Sequence[str], dsn: str) -> dict[str, DocMeta]:
    """One bounded, read-only, index-backed read (OI-201 posture).

    Two small queries keyed on ``documents.sha256`` (unique) and ``doc_regions.doc_id``
    (14 rows live). No vector column is touched; ``statement_timeout`` is set LOCAL.
    """
    import sqlalchemy as sa  # imported lazily so DB-free paths need no engine

    if "+psycopg" not in dsn:
        dsn = dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = sa.create_engine(dsn)
    metas: dict[str, DocMeta] = {}
    quarantine: dict[str, dict[int, str]] = {}
    with engine.connect() as conn:
        with conn.begin():
            conn.execute(sa.text("SET LOCAL statement_timeout = '10s'"))
            conn.execute(sa.text("SET LOCAL work_mem = '16MB'"))
            conn.execute(sa.text("SET LOCAL transaction_read_only = on"))
            docs = conn.execute(
                sa.text(
                    "SELECT doc_id, sha256, filename, source_type, language "
                    "FROM km.documents WHERE sha256 = ANY(:shas)"
                ),
                {"shas": list(shas)},
            ).all()
            by_doc_id = {row.doc_id: row.sha256 for row in docs}
            regions = conn.execute(
                sa.text(
                    "SELECT doc_id, page_start, page_end, quarantine_code "
                    "FROM km.doc_regions WHERE doc_id = ANY(:ids) "
                    "AND status = 'quarantined' LIMIT 5000"
                ),
                {"ids": list(by_doc_id)},
            ).all()
    for row in regions:
        sha = by_doc_id[row.doc_id]
        for page in range(int(row.page_start), int(row.page_end) + 1):
            quarantine.setdefault(sha, {})[page] = row.quarantine_code
    for row in docs:
        metas[row.sha256] = DocMeta(
            sha256=row.sha256,
            filename=row.filename,
            source_type=row.source_type,
            language=row.language,
            quarantine_by_page=quarantine.get(row.sha256, {}),
        )
    return metas


# ---------------------------------------------------------------------------- thumbnails


def make_thumbnails(
    records: Iterable[PageRecord],
    out_dir: Path,
    *,
    max_dim: int = DEFAULT_MAX_DIM,
    quality: int = DEFAULT_QUALITY,
) -> list[Path]:
    """Write one downscaled JPEG per page; returns the written paths in input order."""
    from PIL import Image

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for record in records:
        dest = out_dir / f"{record.sha256}-{record.page:04d}.jpg"
        with Image.open(record.image_path) as im:
            im = im.convert("RGB")
            im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            im.save(dest, format="JPEG", quality=quality, optimize=True)
        written.append(dest)
    return written


# -------------------------------------------------------------------------- classification


def load_classifications(path: Path) -> list[Classification]:
    out: list[Classification] = []
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        body = json.loads(line)
        if body.get("_header"):
            continue
        layout, quality = body.get("layout_class"), body.get("quality_tier")
        if layout not in LAYOUT_CLASSES:
            raise SamplingError(f"{path}:{lineno}: bad layout_class {layout!r}")
        if quality not in QUALITY_TIERS:
            raise SamplingError(f"{path}:{lineno}: bad quality_tier {quality!r}")
        out.append(
            Classification(
                sha256=body["sha256"],
                page=int(body["page"]),
                layout_class=layout,
                quality_tier=quality,
            )
        )
    return out


# ------------------------------------------------------------------------------- sampling


def _rng(seed: int, *salt: str) -> random.Random:
    """A seeded RNG whose stream depends on the salt — stable across Python runs."""
    digest = hashlib.sha256(("|".join((str(seed), *salt))).encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _row(
    record: PageRecord,
    cls: Classification,
    forced_reason: str,
    tier: str | None = None,
    orientation: str = DEFAULT_ORIENTATION,
) -> SampleRow:
    return SampleRow(
        sha256=record.sha256,
        page=record.page,
        image_path=record.image_path,
        filename=record.filename,
        language=record.language,
        source_type=record.source_type,
        layout_class=cls.layout_class,
        quality_tier=cls.quality_tier,
        ocr_conf=record.ocr_conf,
        runaway=record.ocr_runaway,
        quarantine_code=record.quarantine_code,
        markdown_len=record.markdown_len,
        forced_reason=forced_reason,
        tier=tier,
        orientation=orientation,
    )


def select_sample(
    records: Sequence[PageRecord],
    classifications: Sequence[Classification],
    *,
    target: int = DEFAULT_TARGET,
    per_doc_cap: int = DEFAULT_PER_DOC_CAP,
    seed: int = DEFAULT_SEED,
    min_quarantined_blank: int = DEFAULT_MIN_QUARANTINED_BLANK,
    forced_languages: Sequence[str] = DEFAULT_FORCED_LANGUAGES,
    tier_by_sha: Mapping[str, str] | None = None,
    orientation_by_key: Mapping[tuple[str, int], str] | None = None,
    language_targets: Mapping[str, int] | None = None,
) -> list[SampleRow]:
    """Draw the leg-3 page sample: forced inclusions first, then stratified proportional fill.

    Forced (review delta F4): every page whose language is in ``forced_languages``
    (default ``("ru",)`` — leg-3 behavior; pass ``()`` on an all-RU substrate where
    language forcing is meaningless, session-61 review delta F1), every runaway page, and
    **every** *other*-quarantined page with empty persisted markdown.
    ``min_quarantined_blank`` is a FLOOR on how many such blanks must exist (0 = no
    floor, never an error — review delta F5); it is no longer a cap, because Phase B
    promises every quarantined/near-blank page.
    The remainder is allocated across (language, layout, quality) strata in proportion to
    stratum size (largest remainder), drawn with a per-stratum seeded shuffle, then topped
    up from a global seeded shuffle if per-document caps left a shortfall.
    ``tier_by_sha`` (review delta F2) stamps the ground-truth degradation tier onto every
    drawn row; a sha with no entry keeps ``tier=None``.
    """
    by_key = {c.key: c for c in classifications}
    missing = [r.key for r in records if r.key not in by_key]
    if missing:
        raise SamplingError(
            f"{len(missing)} unclassified page(s) in the inventory, e.g. {missing[:3]}"
        )

    if language_targets is not None:
        return _select_per_language(
            records,
            classifications,
            language_targets=language_targets,
            per_doc_cap=per_doc_cap,
            seed=seed,
            min_quarantined_blank=min_quarantined_blank,
            forced_languages=forced_languages,
            tier_by_sha=tier_by_sha,
            orientation_by_key=orientation_by_key,
        )

    orientations: Mapping[tuple[str, int], str] = orientation_by_key or {}
    ordered = sorted(records, key=lambda r: r.key)
    chosen: dict[tuple[str, int], SampleRow] = {}
    per_doc: dict[str, int] = {}

    tiers: Mapping[str, str] = tier_by_sha or {}
    forced = {lang.strip().lower() for lang in forced_languages if lang.strip()}

    def take(record: PageRecord, reason: str) -> None:
        if record.key in chosen:
            return
        chosen[record.key] = _row(
            record,
            by_key[record.key],
            reason,
            tiers.get(record.sha256),
            orientations.get(record.key, DEFAULT_ORIENTATION),
        )
        per_doc[record.sha256] = per_doc.get(record.sha256, 0) + 1

    for record in ordered:
        language = (record.language or "").lower()
        if language in forced:
            take(record, language)
    for record in ordered:
        if record.ocr_runaway:
            take(record, "runaway")

    blanks = [
        r
        for r in ordered
        if r.quarantine_code and not r.ocr_runaway and r.markdown_len == 0 and r.key not in chosen
    ]
    if len(blanks) < min_quarantined_blank:
        raise SamplingError(
            f"only {len(blanks)} quarantined-blank page(s) available, "
            f"need {min_quarantined_blank} (review delta F4)"
        )
    # F5: ALL blanks are forced, not `min_quarantined_blank` random ones — the promise is
    # "every quarantined/near-blank page"; the parameter is only the availability floor.
    for record in blanks:
        take(record, "quarantined_blank")

    if len(chosen) > target:
        raise SamplingError(
            f"target {target} is below the {len(chosen)} forced inclusions (review delta F4)"
        )

    remaining = target - len(chosen)
    pool = [r for r in ordered if r.key not in chosen]
    strata: dict[tuple[str, str, str], list[PageRecord]] = {}
    for record in pool:
        cls = by_key[record.key]
        strata.setdefault((record.language, cls.layout_class, cls.quality_tier), []).append(record)

    # Largest-remainder proportional allocation over the strata.
    total = len(pool)
    allocations: dict[tuple[str, str, str], int] = {}
    remainders: list[tuple[float, tuple[str, str, str]]] = []
    if total and remaining:
        for key, members in strata.items():
            exact = remaining * len(members) / total
            allocations[key] = int(exact)
            remainders.append((exact - int(exact), key))
        short = remaining - sum(allocations.values())
        remainders.sort(key=lambda item: (-item[0], item[1]))
        for _, key in remainders[:short]:
            allocations[key] += 1

    for key in sorted(strata):
        members = strata[key]
        want = min(allocations.get(key, 0), len(members))
        if want <= 0:
            continue
        shuffled = list(members)
        _rng(seed, "stratum", *key).shuffle(shuffled)
        for record in shuffled:
            if want == 0:
                break
            if per_doc.get(record.sha256, 0) >= per_doc_cap:
                continue
            take(record, "")
            want -= 1

    # Top-up: per-document caps and small strata can leave the draw short of target.
    if len(chosen) < target:
        leftovers = [r for r in ordered if r.key not in chosen]
        _rng(seed, "topup").shuffle(leftovers)
        for record in leftovers:
            if len(chosen) >= target:
                break
            if per_doc.get(record.sha256, 0) >= per_doc_cap:
                continue
            take(record, "")

    return [chosen[key] for key in sorted(chosen)]


def _select_per_language(
    records: Sequence[PageRecord],
    classifications: Sequence[Classification],
    *,
    language_targets: Mapping[str, int],
    per_doc_cap: int,
    seed: int,
    min_quarantined_blank: int,
    forced_languages: Sequence[str],
    tier_by_sha: Mapping[str, str] | None,
    orientation_by_key: Mapping[tuple[str, int], str] | None,
) -> list[SampleRow]:
    """Draw an EXACT n per language, each language stratified independently.

    E6 round-1b needs this because the two languages are not interchangeable: RU is a
    CENSUS of what the corpus can reach on the light/medium population (plan §2.2's ≈ 56
    ceiling, further narrowed by disjointness), while EN fills the rest of the ≥ 120.
    A single global target would let the larger EN pool swamp RU. Each language's draw is
    the ordinary :func:`select_sample` over that language's records, so the per-document
    cap and the layout × quality allocation are unchanged.
    """
    by_language: dict[str, list[PageRecord]] = {}
    for record in records:
        by_language.setdefault((record.language or "").lower(), []).append(record)

    rows: list[SampleRow] = []
    for language in sorted(language_targets):
        want = language_targets[language]
        pool = by_language.get(language, [])
        if not pool:
            raise SamplingError(
                f"language target {language}={want} but the population holds no {language!r} "
                f"pages (languages present: {sorted(by_language)})"
            )
        if want > len(pool):
            raise SamplingError(
                f"language target {language}={want} exceeds the reachable {language} "
                f"inventory of {len(pool)} page(s)"
            )
        rows.extend(
            select_sample(
                pool,
                classifications,
                target=want,
                per_doc_cap=per_doc_cap,
                seed=seed,
                min_quarantined_blank=min_quarantined_blank,
                forced_languages=forced_languages,
                tier_by_sha=tier_by_sha,
                orientation_by_key=orientation_by_key,
            )
        )
    return sorted(rows, key=lambda r: r.key)


def write_sample_manifest(rows: Sequence[SampleRow], path: Path, *, seed: int) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    header = {
        "_header": True,
        "kind": "ocr-silver-sample",
        "trust_label": TRUST_LABEL,
        "seed": seed,
        "pages": len(rows),
        "documents": len({r.sha256 for r in rows}),
    }
    with path.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(header, ensure_ascii=False, sort_keys=True) + "\n")
        for row in rows:
            fh.write(json.dumps(asdict(row), ensure_ascii=False, sort_keys=True) + "\n")


def load_sample_manifest(path: Path) -> list[SampleRow]:
    out: list[SampleRow] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        body = json.loads(line)
        if body.get("_header"):
            continue
        out.append(SampleRow(**body))
    return out


# -------------------------------------------------------------------------------- staging


def stage_pages(
    rows: Sequence[SampleRow],
    dest_root: Path,
    *,
    seed: int = DEFAULT_SEED,
    passes: Sequence[str] = PASS_NAMES,
    force: bool = False,
) -> dict[str, Any]:
    """Copy sampled PNGs into neutral per-pass trees under opaque names (review delta F7).

    Each pass gets its OWN seeded shuffle, so the two transcription lanes see different
    orderings and no document grouping; the opaque → (sha, page) mapping is returned for
    the orchestrator manifest and is never written into a staged tree.
    """
    dest_root = Path(dest_root)
    mapping: dict[str, Any] = {
        "kind": "ocr-silver-staging-map",
        "trust_label": TRUST_LABEL,
        "seed": seed,
        "pages": len(rows),
        "passes": {},
    }
    for pass_name in passes:
        pass_dir = dest_root / pass_name
        if pass_dir.exists() and any(pass_dir.iterdir()):
            if not force:
                raise StagingError(f"staging directory {pass_dir} is not empty (use force=True)")
            shutil.rmtree(pass_dir)
        pass_dir.mkdir(parents=True, exist_ok=True)
        order = list(rows)
        _rng(seed, "stage", pass_name).shuffle(order)
        entries: dict[str, Any] = {}
        for index, row in enumerate(order, 1):
            opaque = f"page-{index:03d}.png"
            shutil.copyfile(row.image_path, pass_dir / opaque)
            entries[opaque] = {
                "sha256": row.sha256,
                "page": row.page,
                "source_image": row.image_path,
            }
        stray = [p.name for p in pass_dir.iterdir() if p.suffix != ".png"]
        if stray:  # pragma: no cover - defensive: the tree must hold images only
            raise StagingError(f"non-image files in {pass_dir}: {stray}")
        mapping["passes"][pass_name] = entries
    return mapping


def write_staging_map(mapping: Mapping[str, Any], path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


# ------------------------------------------------------------------------------------ CLI


def _cmd_inventory(args: argparse.Namespace) -> int:
    pagetext_root = Path(args.pagetext_root)
    sha_filter = parse_sha_filter(args.sha_filter)
    shas = sorted(
        p.name
        for p in pagetext_root.iterdir()
        if p.is_dir() and (sha_filter is None or p.name in sha_filter)
    )
    if args.doc_meta:
        doc_meta = load_doc_meta_from_json(Path(args.doc_meta))
    else:
        dsn = args.dsn or os.environ.get("KM_DATABASE_URL")
        if not dsn:
            print("no --doc-meta and no KM_DATABASE_URL/--dsn", file=sys.stderr)
            return 2
        doc_meta = load_doc_meta_from_db(shas, dsn)
    records = build_inventory(
        pagetext_root=pagetext_root,
        pages_root=Path(args.pages_root),
        doc_meta=doc_meta,
        sha_filter=sha_filter,
    )
    write_inventory(records, Path(args.out))
    docs = sorted({r.sha256 for r in records})
    runaway = [r for r in records if r.ocr_runaway]
    blank_q = [r for r in records if r.quarantine_code and r.markdown_len == 0]
    ru = [r for r in records if (r.language or "").lower() == "ru"]
    print(
        f"inventory: {len(records)} OCR pages / {len(docs)} documents "
        f"→ {args.out}\n  runaway={len(runaway)} quarantined={sum(1 for r in records if r.quarantine_code)} "
        f"quarantined-blank={len(blank_q)} ru_pages={len(ru)}"
    )
    return 0


def _cmd_thumbnails(args: argparse.Namespace) -> int:
    records = load_inventory(Path(args.inventory))
    written = make_thumbnails(
        records, Path(args.out_dir), max_dim=args.max_dim, quality=args.quality
    )
    print(f"thumbnails: {len(written)} JPEGs → {args.out_dir}")
    return 0


def _cmd_sample(args: argparse.Namespace) -> int:
    records = load_inventory(Path(args.inventory))
    classifications = load_classifications(Path(args.classifications))
    raw_tiers = load_scan_manifest_tiers(Path(args.scan_manifest)) if args.scan_manifest else None
    tier_by_sha: dict[str, str] | None = None
    if raw_tiers is not None or args.default_tier:
        tier_by_sha = effective_tier_by_sha(
            {r.sha256 for r in records}, raw_tiers, default_tier=args.default_tier
        )
    if args.language_map:
        records = apply_language_map(records, load_language_map(Path(args.language_map)))
    orientation_by_key = (
        load_orientation_map(Path(args.orientation_flips)) if args.orientation_flips else None
    )
    allowed_tiers = (
        tuple(item.strip() for item in args.allowed_tiers.split(",") if item.strip())
        if args.allowed_tiers
        else None
    )
    exclude_layouts = tuple(
        item.strip() for item in (args.exclude_layouts or "").split(",") if item.strip()
    )
    allowed_quality = (
        tuple(item.strip() for item in args.allowed_quality_tiers.split(",") if item.strip())
        if args.allowed_quality_tiers
        else None
    )
    exclude_keys = load_exclusion_keys(args.exclude or ())
    before = len(records)
    records = filter_population(
        records,
        classifications,
        tier_by_sha=tier_by_sha,
        allowed_tiers=allowed_tiers,
        exclude_keys=exclude_keys,
        exclude_layouts=exclude_layouts,
        allowed_quality_tiers=allowed_quality,
        drop_quarantined=args.drop_quarantined,
        drop_blank=args.drop_blank,
    )
    if before != len(records):
        print(f"population: {before} inventoried → {len(records)} admitted", file=sys.stderr)
    rows = select_sample(
        records,
        classifications,
        target=args.target,
        per_doc_cap=args.per_doc_cap,
        seed=args.seed,
        min_quarantined_blank=args.min_quarantined_blank,
        forced_languages=parse_forced_languages(args.forced_languages),
        tier_by_sha=tier_by_sha,
        orientation_by_key=orientation_by_key,
        language_targets=parse_language_targets(args.language_target),
    )
    write_sample_manifest(rows, Path(args.out), seed=args.seed)
    forced = sum(1 for r in rows if r.forced_reason)
    print(
        f"sample: {len(rows)} pages / {len({r.sha256 for r in rows})} documents "
        f"({forced} forced, seed {args.seed}) → {args.out}"
    )
    return 0


def _cmd_stage(args: argparse.Namespace) -> int:
    rows = load_sample_manifest(Path(args.sample))
    mapping = stage_pages(
        rows, Path(args.dest), seed=args.seed, passes=tuple(args.passes), force=args.force
    )
    write_staging_map(mapping, Path(args.map_out))
    print(
        f"staged {len(rows)} pages × {len(args.passes)} passes → {args.dest} (map → {args.map_out})"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    inv = sub.add_parser("inventory", help="scan persisted OCR pagetext into inventory.jsonl")
    inv.add_argument("--pagetext-root", default=str(DEFAULT_PAGETEXT_ROOT))
    inv.add_argument("--pages-root", default=str(DEFAULT_PAGES_ROOT))
    inv.add_argument("--doc-meta", default=None, help="JSON metadata file (bypasses the DB read)")
    inv.add_argument("--dsn", default=None)
    inv.add_argument(
        "--sha-filter",
        default=None,
        help=(
            "scope the walk to these documents: a comma-separated sha256 list, or a path "
            "to a file with one sha256 per line (blank/# lines ignored)"
        ),
    )
    inv.add_argument("--out", default=str(DEFAULT_OUT_DIR / "inventory.jsonl"))
    inv.set_defaults(func=_cmd_inventory)

    thumbs = sub.add_parser("thumbnails", help="downscaled JPEGs for the classification pass")
    thumbs.add_argument("--inventory", default=str(DEFAULT_OUT_DIR / "inventory.jsonl"))
    thumbs.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR / "thumbs"))
    thumbs.add_argument("--max-dim", type=int, default=DEFAULT_MAX_DIM)
    thumbs.add_argument("--quality", type=int, default=DEFAULT_QUALITY)
    thumbs.set_defaults(func=_cmd_thumbnails)

    smp = sub.add_parser("sample", help="seeded stratified draw with F4 forced inclusions")
    smp.add_argument("--inventory", default=str(DEFAULT_OUT_DIR / "inventory.jsonl"))
    smp.add_argument("--classifications", required=True)
    smp.add_argument("--out", default=str(DEFAULT_OUT_DIR / "sample-manifest.jsonl"))
    smp.add_argument("--target", type=int, default=DEFAULT_TARGET)
    smp.add_argument("--per-doc-cap", type=int, default=DEFAULT_PER_DOC_CAP)
    smp.add_argument("--seed", type=int, default=DEFAULT_SEED)
    smp.add_argument(
        "--min-quarantined-blank",
        type=int,
        default=DEFAULT_MIN_QUARANTINED_BLANK,
        help=(
            "floor on how many quarantined-blank pages must EXIST (0 = no floor, never an "
            "error); every blank that exists is force-included regardless"
        ),
    )
    smp.add_argument(
        "--forced-languages",
        default=None,
        help=(
            "comma-separated languages force-included whole (default 'ru'); pass '' or "
            "'none' to disable language forcing entirely"
        ),
    )
    smp.add_argument(
        "--scan-manifest",
        default=None,
        help=(
            "scan-simulation manifest JSON (documents[].output_sha256 + "
            "documents[].degradation_tier) joined by sha256 into each row's 'tier' field"
        ),
    )
    # --- E6 round-1b population controls (plan §2.2 decision 1; owner ruling S72 #1) ---
    smp.add_argument(
        "--allowed-tiers",
        default=None,
        help=(
            "comma-separated ground-truth degradation tiers admitted into the population "
            "(e.g. 'light,medium,real_clean'); pages whose document has no admitted tier "
            "are dropped"
        ),
    )
    smp.add_argument(
        "--default-tier",
        default=None,
        help=(
            "tier label stamped on documents absent from --scan-manifest (real scans have "
            "no simulator tier); the 1b pack uses 'real_clean' so a real page never "
            "masquerades as a ground-truth light/medium reading"
        ),
    )
    smp.add_argument(
        "--exclude",
        action="append",
        default=None,
        metavar="SAMPLE_MANIFEST",
        help="an earlier pack's sample-manifest.jsonl whose pages are excluded (repeatable)",
    )
    smp.add_argument(
        "--exclude-layouts",
        default=None,
        help="comma-separated layout_class values dropped from the population",
    )
    smp.add_argument(
        "--allowed-quality-tiers",
        default=None,
        help=(
            "comma-separated per-page quality_tier values admitted (e.g. 'clean') — the "
            "degradation evidence for REAL scans, which carry no simulator tier"
        ),
    )
    smp.add_argument(
        "--drop-quarantined",
        action="store_true",
        help="drop pages carrying a quarantine code (the abstention population)",
    )
    smp.add_argument(
        "--drop-blank",
        action="store_true",
        help="drop pages whose persisted markdown is empty",
    )
    smp.add_argument(
        "--language-map",
        default=None,
        help=(
            "JSON {sha256: language} overriding per-document language — the source-language "
            "rule for synthetic scans; 'und' is refused"
        ),
    )
    smp.add_argument(
        "--language-target",
        default=None,
        help="exact per-language draw sizes, e.g. 'ru=35,en=85' (overrides --target)",
    )
    smp.add_argument(
        "--orientation-flips",
        default=None,
        help="OI-288 flip record JSON; fills the manifest's orientation column",
    )
    smp.set_defaults(func=_cmd_sample)

    stg = sub.add_parser("stage", help="blind-stage sampled pages under opaque names (F7)")
    stg.add_argument("--sample", default=str(DEFAULT_OUT_DIR / "sample-manifest.jsonl"))
    stg.add_argument("--dest", required=True)
    stg.add_argument("--map-out", default=str(DEFAULT_OUT_DIR / "staging-map.json"))
    stg.add_argument("--seed", type=int, default=DEFAULT_SEED)
    stg.add_argument("--passes", nargs="+", default=list(PASS_NAMES))
    stg.add_argument("--force", action="store_true", help="clear non-empty staging directories")
    stg.set_defaults(func=_cmd_stage)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = args.func(args)
    return int(result)


if __name__ == "__main__":
    raise SystemExit(main())
