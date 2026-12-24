"""Gold-set contracts for the km-eval harness (Wave 1, Task 2; addendum M28).

Pydantic models for every suite's gold items, the per-suite versioned manifest,
and the loader/validator. Formats are pinned by the Wave-1 plan's "Fixed
interfaces" section: suite (b) mirrors the extractor prompt's OUTPUT block;
suite (d) uses span-based relevance judgments (M28 as amended by the wave's
D-IMPL log, Task 19).

File discovery (normative): :func:`load_suite` reads every ``*.jsonl`` file
directly in the suite directory (non-recursive, sorted by filename), so both
``extraction/passages.jsonl`` and ``extraction/passages-authored.jsonl`` load;
subdirectories (``double-annotation/``, ``images/``) are never item sources.
``content_hash`` covers exactly the files ``load_suite`` reads PLUS, for the
ocr suite only, ``images/*.png`` — sha256 over newline-joined
``"<sha256(file bytes)>  <relative filename>"`` lines sorted by filename.

Validation rules needing ``corpus_root``/worldspec degrade to a recorded
warning (``GoldSuite.warnings``) when those aren't supplied.

Real-curated gold (Wave 6b, Task 1F/T1b; ``docs/plans/wave-6b-real-gold-design.md``
§6): suites whose manifest ``provenance == "real-curated"`` load from a separate
parallel ``gold_root`` (``eval/real/gold``) and are validated against a gold-local
anomaly registry (``<gold_root>/anomalies.json``, sibling of each suite dir) instead
of ``worldspec.json``. This is purely additive: synthetic suites are never
``real-curated`` so their content-hashes, validator behaviour, and warnings are
byte-for-byte unchanged (§6.11 freeze list).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Literal

import jsonschema
import jsonschema.protocols
import jsonschema.validators
from pydantic import BaseModel, ValidationError, model_validator

from km.claims.modality_matrix import classify_pair
from km.common.config import REPO_ROOT
from km.common.jsonl import jsonl_lines

#: Repo-relative path to the gold-local anomaly registry's structural schema (Wave 6b
#: Task 1F/T1b re-review Fix A) — mirrors ``km.claims.prompt``'s extractor-output
#: schema-loading pattern.
_ANOMALIES_SCHEMA_PATH = REPO_ROOT / "eval" / "real" / "gold" / "anomalies.schema.json"

#: The six eval suites (contradiction is first-class per addendum M7).
SUITES = ("ocr", "extraction", "resolution", "contradiction", "retrieval", "task")

#: ``documents.source_type`` enum values (Design §3 DDL, migrations/0001).
SOURCE_TYPES = (
    "contract",
    "standard",
    "techdoc",
    "textbook",
    "paper",
    "email",
    "chat",
    "code",
    "spreadsheet",
    "html",
    "other",
)

#: Normative stratum field order per suite — manifest ``strata_counts`` keys are
#: the stratum's values joined by "/" in this order.
STRATUM_FIELDS: dict[str, tuple[str, ...]] = {
    "extraction": ("source_type", "language"),
    "resolution": ("trap", "language_pair"),
    "contradiction": ("expected", "cross_language"),
    "retrieval": ("pair",),
    "task": ("kind",),
    "ocr": ("stratum",),
}

#: Instance-plane modalities eligible for the bounds_anomaly pair shape.
_BOUNDS_INSTANCE_PLANE = frozenset({"requirement", "specification", "observation"})

#: UUID-shaped token — real-curated gold spans/quotes must never be (or contain) a
#: chunk_id (OI-15; T1b review Fix 2 corpus-independent guard).
_CHUNK_ID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
#: Raw-markup tokens canonicalization strips — real-curated gold must grade on the
#: rendered-text survivor, never the source markup (OI-15).
_RAW_MARKUP_TOKENS = ("<tr", "<td", "<caption", "<table", "</")


class GoldValidationError(Exception):
    """Gold-set validation failure; ``violations`` lists every problem found."""

    def __init__(self, violations: list[str]) -> None:
        self.violations = list(violations)
        summary = "\n".join(f"- {v}" for v in self.violations)
        super().__init__(
            f"gold validation failed ({len(self.violations)} violation(s)):\n{summary}"
        )


# ---------------------------------------------------------------------------
# gold item models (exact field names pinned by the Wave-1 plan)
# ---------------------------------------------------------------------------


class GoldSpan(BaseModel):
    """Offsets into the PASSAGE text (not the doc).

    Model-level sanity (gate finding G5): ``char_start >= 0``,
    ``char_start < char_end``, non-empty ``quote``. Without these, degenerate
    spans (empty quote with inverted offsets, or negative offsets) slipped
    through the loader's grounding check because Python slicing made the
    ``text[start:end] == quote`` equality succeed.
    """

    quote: str
    char_start: int
    char_end: int

    @model_validator(mode="after")
    def _sane_span(self) -> GoldSpan:
        if not self.quote:
            raise ValueError("span quote must be non-empty")
        if self.char_start < 0:
            raise ValueError(f"char_start {self.char_start} must be >= 0")
        if self.char_start >= self.char_end:
            raise ValueError(
                f"span [{self.char_start}, {self.char_end}) is empty or inverted "
                f"(char_start must be < char_end)"
            )
        return self


class GoldClaim(BaseModel):
    """Mirrors the extractor prompt's OUTPUT block (M28: suite (b) mirrors the schema)."""

    entity_surface: str
    attribute_surface: str
    attribute_hint: str | None = None  # "new" | None
    value_type: Literal["quantity", "enum", "boolean", "date", "identifier", "text"]
    value_raw: str
    value_norm: dict | str | None  # {mag,unit,si} | canonical token | ISO date | None
    modality: Literal[
        "requirement",
        "specification",
        "observation",
        "decision",
        "projection",
        "principle",
        "finding",
    ]
    polarity: Literal["affirms", "negates"] = "affirms"
    scope: dict = {}
    source_confidence: Literal["asserted", "approximate", "tentative", "tbd"] = "asserted"
    span: GoldSpan


class GoldEntity(BaseModel):
    surface: str
    entity_class: Literal["concept", "instance"]
    type_guess: str
    identifiers: dict = {}


class GoldRelation(BaseModel):
    subj_surface: str
    predicate: Literal["implements", "conforms_to", "instance_of", "uses", "part_of"]
    obj_surface: str
    quote: str


class ExtractionPassage(BaseModel):
    """One JSONL line in ``extraction/*.jsonl``."""

    id: str  # "ext-0001"
    text: str  # the passage, verbatim
    doc: str  # corpus-relative path
    doc_char_start: int  # passage position in the corpus doc file's text
    source_type: str  # documents.source_type enum value
    #: + ``fa`` (session 142 lane fa-frame, plan lane C6a): FRAME-ONLY — the frame can NAME
    #: Farsi gold; nothing here makes fa first-class, floors a cell or writes a gate row.
    language: Literal["en", "ru", "zh", "fa", "mixed"]  # W8-3 lane Z (E9 B3 W3.4): zh
    tags: list[str] = []  # "scope_bearing","hedged","homonym","cross_plane"
    entities: list[GoldEntity]
    relations: list[GoldRelation]
    claims: list[GoldClaim]


class MentionSide(BaseModel):
    surface: str
    language: str
    context: str  # the sentence around the mention
    doc: str


class ResolutionPair(BaseModel):
    """One JSONL line in ``resolution/pairs.jsonl``."""

    id: str  # "res-0001"
    a: MentionSide
    b: MentionSide
    label: Literal["same", "different"]
    trap: Literal["cross_script_twin", "homonym", "alias_variant", "plain"]
    language_pair: Literal[
        "en-en", "ru-ru", "en-ru", "zh-zh", "en-zh", "zh-en"
    ]  # W8-3 lane Z (E9 B3 W3.4): zh pairs


class ContradictionClaimRef(BaseModel):
    """A full claim payload, self-contained."""

    claim: GoldClaim
    source_type: str
    authority_tier: int
    doc: str


class ContradictionPair(BaseModel):
    """One JSONL line in ``contradiction/pairs.jsonl``."""

    id: str  # "con-0001"
    a: ContradictionClaimRef
    b: ContradictionClaimRef
    scope_compatible: bool  # False -> expected must be "scope_mismatch"
    bounds_exceeded: bool = False  # only valid for principle x instance-plane pairs
    expected: Literal[
        "hard",
        "requirement_gap",
        "governance",
        "scope_mismatch",
        "bounds_anomaly",
        "semantic_advisory",
        "none",
    ]
    cross_language: bool
    anomaly_id: str | None = None  # worldspec / gold-local-registry anomaly this pair realizes
    # --- real-curated only (§6.4); synthetic omits both -> defaults preserve its hash ---
    mining_arm: Literal["a", "b", "c"] | None = None  # positives: which mine-tensions arm
    negative_reason: (
        Literal[
            "same_value_within_tolerance",
            "scope_incompatible",
            "advisory_variance",
            "different_entity",
            "different_attribute",
        ]
        | None
    ) = None  # negatives: hard-negative reason code


class RelevanceJudgment(BaseModel):
    doc: str  # corpus-relative path (source frame) or corpus-manifest path (canonical frame)
    char_start: int  # judged span in the doc file's text (chunking-independent)
    char_end: int
    grade: int  # 0..3
    #: OI-341 R2: the VERBATIM carrier of the judgment, required under
    #: ``gold_frame: "canonical"`` and absent from every source-frame (synthetic) pack.
    #: It is what verify-at-offsets reads: the loader and the live adapter both assert
    #: ``canon[char_start:char_end] == quote`` instead of re-LOCATING the span, so a
    #: quote occurring twice in canon can no longer raise ``AmbiguousSpanError`` and a
    #: drifted canon fails LOUD per judgment (plan §2.1.1).
    quote: str | None = None
    #: PER-JUDGMENT frame override (OI-341 M1, controller ruling session 81). ``None`` means
    #: "the pack's ``gold_frame``". ``"chunk"`` is the VISUAL identity: a ``kind = 'visual'``
    #: chunk's ``chunks.text`` is the VLM TRANSCRIPTION, which does not occur in the canonical
    #: text at all — canon carries the ``[[FIGURE …]]`` placeholder instead. Measured on the
    #: committed draw: all 110 text/table seeds satisfy ``canon[start:end] == chunks.text``; all
    #: 12 visual seeds do not, and the transcription is not a substring of canon anywhere. A
    #: visual judgment is therefore identified by ``chunk_id`` plus the sha256 of ``chunks.text``
    #: at pool-freeze time and verified by RE-READING the chunk, never by canonical offsets; its
    #: recorded span stays the chunk's own ``[char_start, char_end)`` so the scorer's overlap
    #: rule against the adapter's prediction span still works.
    frame: Literal["canonical", "chunk"] | None = None
    #: chunk-frame only: the chunk this judgment is about.
    chunk_id: str | None = None
    #: chunk-frame only: ``sha256(chunks.text)`` at pool-freeze time — the drift detector that
    #: verify-at-offsets gives the canonical frame.
    chunk_text_sha256: str | None = None
    #: ``chunks.kind``. On the chunk frame the loader accepts ``frame: "chunk"`` ONLY for
    #: ``visual`` — a text/table chunk HAS a canonical identity and must use it. OI-502: a
    #: keep-off-pair (PREREG-oi341x) fold ALSO stamps it on canonical-frame judgments, where it
    #: is read only by the scorer's pair filter (a ``visual`` kind is exempt, as in the fold).
    chunk_kind: str | None = None
    #: OI-502 / PREREG-oi341x (session 111 lane PK, PK PLAN rev 3 row 1 item 2): the judged
    #: CHUNK's ``chunks.language`` at pool-freeze time. OPTIONAL — absent on every pre-oi341x
    #: pack (the old behaviour). It is the axis of the report-only per-(query language x chunk
    #: language) cells of ``km.evalx.scoring.retrieval``. Plain ``str`` on purpose: chunk
    #: languages include ``und``/``mixed``/``fr``…, and this field is NOT one of the three
    #: ``language`` Literals ``km health``'s lang.registry_lockstep reads.
    chunk_language: str | None = None
    #: OI-502: the judged chunk's DOCUMENT language (``documents.language``) at freeze time —
    #: the PAIR authority the fold used to DROP an off-pair judgment (OI-385). A pack folded in
    #: keep-off-pair mode carries every relevant judgment and the scorer applies the SAME
    #: predicate at score time; absent = no filter (the old behaviour).
    doc_language: str | None = None


class GoldCell(BaseModel):
    """OI-341 R6: the REPORTED ``source_type × language`` cell of a query (report-only).

    Deliberately NOT a scored stratum: the scored axis stays ``pair`` and nothing here
    reaches ``km.strata_gates`` (the claim plane's instrument — plan §9).
    """

    source_type: str
    language: str


class RetrievalQuery(BaseModel):
    """One JSONL line in ``retrieval/queries.jsonl``."""

    id: str  # "ret-0001"
    query: str
    #: OI-394 / W8-1 (D-IMPL-278 decision 2): the surge asks de/es questions of an en/ru
    #: corpus, so the QUERY-side label must be carriable. `pair` was deliberately NOT widened
    #: then — it is the SCORED retrieval stratum (``km.evalx.scoring.retrieval``; the
    #: ``STRATA_BY_SUITE`` this comment used to name exists nowhere, PK F3) — and the de/es
    #: pairs below arrived only with their PREREG (PREREG-oi341x DRAFT, session 111). The
    #: CLAIM-side ExtractionPassage.language is untouched.
    #: + ``fa`` (session 142 lane fa-frame): the query-side LABEL only. ``pair`` below is NOT
    #: widened — a Farsi pair still needs its draw tables and its PREREG.
    language: Literal["en", "ru", "zh", "fa", "de", "es"]  # W8-3 lane Z (E9 B3 W3.4): zh
    #: OI-502 (session 111 lane PK): + en-es / es-en / es-es and the en-de CONTROL
    #: (PREREG-oi341x DRAFT). Not a floored stratum: the Design-§9 floors stay on the five
    #: OI-341 pairs (``runner._RETRIEVAL_PAIR_FLOORS``) and every other pair is scored
    #: report-only (``km.evalx.scoring.retrieval.GATED_PAIRS``). Widening again (fa) is a code
    #: edit here, in the draw's pair tables and in the PREREG — never config-only.
    pair: Literal[
        "en-en",
        "en-ru",
        "ru-en",
        "ru-ru",
        "zh-zh",
        "en-zh",
        "zh-en",
        "en-es",
        "es-en",
        "es-es",
        "en-de",
        "visual",
    ]  # W8-3 lane Z (E9 B3 W3.4): zh pairs; session 111 lane PK: es pairs + en-de control
    judgments: list[RelevanceJudgment]  # every grade>=2 item is "relevant" for recall
    cell: GoldCell | None = None  # OI-341 R6 — report-only cell coverage


class TaskQuestion(BaseModel):
    """One JSONL line in ``task/questions.jsonl``."""

    id: str  # "task-0001"
    question: str
    # OI-394 / W8-1 + zh (W8-3 lane Z, B3 W3.4) + fa (session 142 lane fa-frame, frame-only)
    language: Literal["en", "ru", "zh", "fa", "de", "es"]
    kind: Literal["point", "synthesis", "scaffolding", "contradiction"]
    gold_answer: str  # reference answer; every expected_facts regex MUST match it
    expected_facts: list[str]  # case-insensitive regexes that must match the answer
    required_citation_docs: list[str]  # corpus-relative paths that must be cited
    required_tensions: list[str]  # worldspec anomaly ids that must surface


class TableGold(BaseModel):
    cells: list[list[str]]  # row-major grid, normalized whitespace


class OCRPage(BaseModel):
    """One JSONL line in ``ocr/pages.jsonl``."""

    id: str  # "ocr-0001"
    image: str  # path relative to eval/gold/ocr/, e.g. "images/ocr-0001.png"
    stratum: Literal[
        "en_print", "ru_print", "zh_print", "mixed", "tables", "figures", "degraded"
    ]  # zh_print: W8-3 lane Z (E9 B3 W3.4)
    transcript: str  # ground-truth markdown, reading order; tables as GFM pipe-tables
    tables: list[TableGold] = []
    source_doc: str | None = None  # corpus doc it was rendered from


class AdapterInfo(BaseModel):
    """Shared adapter identity contract (adapters.py and report.py import it from here)."""

    name: str
    kind: Literal["stub", "live"]  # strata_gates are written ONLY for kind == "live"
    version: str


class SuiteManifest(BaseModel):
    """Per-suite gold manifest (M28): version + content hash tie scores to a gold set."""

    suite: Literal["ocr", "extraction", "resolution", "contradiction", "retrieval", "task"]
    version: str  # "1.0.0-synthetic"
    provenance: Literal["synthetic", "real", "real-curated"]
    content_hash: str  # sha256 over the suite's data files (rule in module docstring)
    item_count: int
    strata_counts: dict[str, int]  # serialized stratum -> count
    annotation: dict = {}  # extraction only (double-annotation block, Task 16)
    created: str  # ISO date
    #: OI-341 R2: which text frame the pack's offsets index.
    #: ``"source"`` (the default, every pre-existing pack) = offsets into the corpus
    #: SOURCE file, relocated into canon by the live adapter. ``"canonical"`` = offsets
    #: already index ``/srv/km/derived/canon/<sha256>.txt``, verified at those offsets
    #: against the judgment's ``quote`` — the only frame a real-corpus pack can use, since
    #: its sources are ``.mhtml``/``.pdf``/scans (plan §7 R2).
    gold_frame: Literal["source", "canonical"] = "source"


GoldItem = (
    ExtractionPassage | ResolutionPair | ContradictionPair | RetrievalQuery | TaskQuestion | OCRPage
)

_ITEM_MODELS: dict[str, type[GoldItem]] = {
    "extraction": ExtractionPassage,
    "resolution": ResolutionPair,
    "contradiction": ContradictionPair,
    "retrieval": RetrievalQuery,
    "task": TaskQuestion,
    "ocr": OCRPage,
}


class GoldSuite(BaseModel):
    manifest: SuiteManifest
    items: list[GoldItem]
    warnings: list[str] = []  # recorded degradations (corpus/worldspec checks skipped)


# ---------------------------------------------------------------------------
# strata helpers
# ---------------------------------------------------------------------------


def item_stratum(suite: str, item: GoldItem) -> dict[str, str]:
    """The stratum dict for a gold item (suite-specific shape, pinned field order)."""
    if suite == "extraction" and isinstance(item, ExtractionPassage):
        return {"source_type": item.source_type, "language": item.language}
    if suite == "resolution" and isinstance(item, ResolutionPair):
        return {"trap": item.trap, "language_pair": item.language_pair}
    if suite == "contradiction" and isinstance(item, ContradictionPair):
        return {
            "expected": item.expected,
            "cross_language": "true" if item.cross_language else "false",
        }
    if suite == "retrieval" and isinstance(item, RetrievalQuery):
        return {"pair": item.pair}
    if suite == "task" and isinstance(item, TaskQuestion):
        return {"kind": item.kind}
    if suite == "ocr" and isinstance(item, OCRPage):
        return {"stratum": item.stratum}
    raise ValueError(f"cannot compute stratum: suite {suite!r} with item {type(item).__name__}")


def serialize_stratum(suite: str, stratum: dict[str, str]) -> str:
    """Manifest ``strata_counts`` key: stratum values joined by "/" in pinned field order."""
    return "/".join(stratum[field] for field in STRATUM_FIELDS[suite])


# ---------------------------------------------------------------------------
# manifest + content hash
# ---------------------------------------------------------------------------


def load_manifest(suite_dir: Path) -> SuiteManifest:
    """Load and validate ``<suite_dir>/manifest.json``."""
    path = Path(suite_dir) / "manifest.json"
    if not path.is_file():
        raise GoldValidationError([f"manifest.json missing in {suite_dir}"])
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GoldValidationError([f"{path}: invalid JSON: {exc}"]) from exc
    try:
        return SuiteManifest.model_validate(data)
    except ValidationError as exc:
        raise GoldValidationError([f"{path}: {_summarize(exc)}"]) from exc


def _data_files(suite_dir: Path) -> list[Path]:
    """Every *.jsonl directly in the suite dir (non-recursive), sorted by filename."""
    return sorted((p for p in Path(suite_dir).glob("*.jsonl") if p.is_file()), key=lambda p: p.name)


def anomaly_id(entity_key: str, attribute_key: str, doc_a: str, doc_b: str) -> str:
    """Content-hash id for a gold-local anomaly registry entry (design §6.1).

    ``sha256`` hex of the ``\\x1f``-joined canonical tuple ``(entity_key,
    attribute_key, *sorted(doc_a, doc_b))`` — order-independent in the doc pair
    so the id doesn't depend on which claim is ``a`` vs ``b``. ``entity_key``/
    ``attribute_key`` are used verbatim (already-canonical tokens; no
    lowercasing, which could collide distinct ids). Mirrors
    :func:`compute_content_hash`'s sha256/utf-8/hexdigest conventions.
    """
    lo, hi = sorted((doc_a, doc_b))
    canonical = "\x1f".join((entity_key, attribute_key, lo, hi))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _suite_name_for_hash(suite_dir: Path) -> str:
    """The suite a dir holds: manifest ``suite`` field when readable, else the dir name."""
    manifest_path = Path(suite_dir) / "manifest.json"
    if manifest_path.is_file():
        try:
            suite = json.loads(manifest_path.read_text(encoding="utf-8")).get("suite")
        except (OSError, json.JSONDecodeError):
            suite = None
        if suite in SUITES:
            return suite
    return Path(suite_dir).name


def _suite_provenance_for_hash(suite_dir: Path) -> str | None:
    """Manifest ``provenance``, read the same defensive way ``_suite_name_for_hash``
    reads ``suite`` (no new I/O pattern) — gates the real-curated registry fold
    (design §6.7/D3). ``None`` when the manifest is missing/unreadable (the
    registry is simply not folded in that case; the bootstrap order used by
    ``km-eval hash --write`` always writes ``manifest.json`` with its
    ``provenance`` field first, then recomputes ``content_hash``).
    """
    manifest_path = Path(suite_dir) / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8")).get("provenance")
    except (OSError, json.JSONDecodeError):
        return None


def compute_content_hash(suite_dir: Path) -> str:
    """Content hash over the suite's data files (plus ``images/*.png`` for ocr).

    sha256 of the newline-joined ``"<sha256(file bytes)>  <relative filename>"``
    lines sorted by filename (normative rule from the Wave-1 plan).

    For suites whose manifest ``provenance == "real-curated"``, the gold-root
    anomaly registry ``<suite_dir>/../anomalies.json`` (shared by both real
    suites, design §3/D3) is also folded in, hashed under the pinned name
    ``"../anomalies.json"`` — this mirrors the existing ``ocr images/*.png``
    special-case (a suite-specific extra file source) and ties both real
    suites' hashes to the registry. Synthetic suites are never real-curated,
    so this fold never fires for them and their hashes are unaffected.
    """
    suite_dir = Path(suite_dir)
    files = _data_files(suite_dir)
    if _suite_name_for_hash(suite_dir) == "ocr":
        images_dir = suite_dir / "images"
        if images_dir.is_dir():
            files = files + [p for p in images_dir.glob("*.png") if p.is_file()]
    if _suite_name_for_hash(suite_dir) == "sterility":
        # OI-174: the sterility tree's data are *.txt renderings (no *.jsonl at all), so
        # the jsonl-only rule hashed an empty file list. Same shape as the ocr images fold.
        files = files + [p for p in suite_dir.glob("*.txt") if p.is_file()]
    named = [(p.relative_to(suite_dir).as_posix(), p) for p in files]
    if _suite_provenance_for_hash(suite_dir) == "real-curated":
        registry_path = suite_dir.parent / "anomalies.json"
        if registry_path.is_file():
            named.append(("../anomalies.json", registry_path))
    named.sort(key=lambda pair: pair[0])
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {name}" for name, p in named]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# corpus / worldspec helpers (degrade to warnings when unavailable)
# ---------------------------------------------------------------------------


def _load_corpus_manifest(corpus_root: Path | None) -> dict[str, dict] | None:
    """``eval/corpus/manifest.json`` entries keyed by path, or None when unavailable.

    Accepts either a top-level JSON array of entries or an object holding the
    entry list under ``"documents"``/``"entries"``/``"files"`` (build_manifest.py owns
    the exact wrapper; entries carry {path, sha256, source_type, language, format,
    provenance}).

    OI-341 R1: ``"files"`` is the PROMOTED real manifest's wrapper
    (``eval/real/corpus/manifest.json``, ``manifest_version`` 2). Without it that
    manifest loaded as ``{}`` — not ``None`` — so ``corpus_sha_index`` was empty and the
    sha256 join frame, the ONLY frame a real-corpus document has, was dead: every
    judgment then read "doc … not in corpus manifest". A pure widening; the synthetic
    wrappers are unchanged and no pack carries two wrappers.
    """
    if corpus_root is None:
        return None
    path = Path(corpus_root) / "manifest.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        entries = data.get("documents") or data.get("entries") or data.get("files") or []
    else:
        entries = []
    return {e["path"]: e for e in entries if isinstance(e, dict) and "path" in e}


def corpus_sha_index(corpus_root: Path | None) -> dict[str, str]:
    """Raw-file ``sha256`` → corpus-manifest ``path`` for every entry carrying one.

    The content-addressed gold→document join (Wave 6b Phase 2, T5): real-corpus
    documents are keyed by ``km.documents.sha256`` (reset-stable — a re-ingest
    of the same raw file always lands on the same sha), not by
    ``meta.intake_relpath``, which only watcher-ingested docs carry. Returns
    ``{}`` when no manifest / no sha-bearing entries exist, so callers degrade
    to the intake_relpath frame alone (the synthetic suite's join, unchanged).
    """
    entries = _load_corpus_manifest(corpus_root) or {}
    index: dict[str, str] = {}
    for path, entry in entries.items():
        sha = entry.get("sha256")
        if isinstance(sha, str) and sha:
            index[sha] = path
    return index


def _load_worldspec_anomaly_ids(corpus_root: Path | None) -> set[str] | None:
    """Anomaly ids from ``<corpus_root>/worldspec.json``, or None when unavailable."""
    if corpus_root is None:
        return None
    path = Path(corpus_root) / "worldspec.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return {a["id"] for a in data.get("anomalies", []) if isinstance(a, dict) and "id" in a}


@lru_cache(maxsize=1)
def _anomalies_schema() -> dict:
    return json.loads(_ANOMALIES_SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _anomalies_validator() -> jsonschema.protocols.Validator:
    schema = _anomalies_schema()
    cls = jsonschema.validators.validator_for(schema)
    cls.check_schema(schema)
    return cls(schema)


def _format_anomalies_schema_error(path: Path, err: jsonschema.ValidationError) -> str:
    loc = "$" + "".join(f"[{p!r}]" if isinstance(p, str) else f"[{p}]" for p in err.absolute_path)
    return f"{path}: {loc}: {err.message}"


def _load_gold_local_anomalies(suite_dir: Path) -> list[dict] | None:
    """Raw, validated entries from the gold-local registry
    ``<suite_dir>/../anomalies.json``, or ``None`` when the file is absent/unreadable
    (design §6.6). Shared by :func:`_load_gold_local_anomaly_ids` (referential-integrity
    id set, used by both ``_validate_contradiction`` and ``_validate_task``) and
    ``_validate_contradiction``'s ``anomaly_id`` referential check — one file read
    serves every caller, so the integrity checks below apply wherever the registry is
    loaded, for EVERY suite that touches it (T1b re-review Fix A/B).

    Two checks run here, at LOAD time, before any entry is handed back:

    1. **Structural** — ``jsonschema.validate`` against
       ``eval/real/gold/anomalies.schema.json`` (previously wired nowhere — the schema
       was dead code). A missing/mis-shaped key, a ``docs`` that isn't length-2, a
       non-hex ``id``, etc. now raises :class:`GoldValidationError` here instead of
       being silently ``continue``-d past downstream — gold must be self-validating
       ("measured, not assumed"; a malformed entry must never be surfaced as if it were
       valid just because it carries an ``id``).
    2. **Recompute-integrity** (§6.10 D2, T1b review Fix 3), now run on every
       schema-valid entry regardless of which suite triggered the load:
       ``anomaly_id(entity_key, attribute_key, *docs)`` must equal the stored ``id`` —
       catches a hand-edited/drifted id that is internally referenced-consistent (a
       pair/task cites it) but doesn't match its own content-hash recompute.

    Only ever called for ``manifest.provenance == "real-curated"`` suites (both call
    sites gate on that), so a synthetic suite's stray/absent sibling file is never read
    through this path — the §6.11 freeze is untouched.
    """
    path = Path(suite_dir).parent / "anomalies.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    schema_errors = sorted(
        _anomalies_validator().iter_errors(data), key=lambda e: list(e.absolute_path)
    )
    if schema_errors:
        raise GoldValidationError([_format_anomalies_schema_error(path, e) for e in schema_errors])

    entries = [a for a in data.get("anomalies", []) if isinstance(a, dict)]
    integrity_violations: list[str] = []
    for entry in entries:
        eid = entry["id"]
        entity_key = entry["entity_key"]
        attribute_key = entry["attribute_key"]
        docs = entry["docs"]
        recomputed = anomaly_id(entity_key, attribute_key, docs[0], docs[1])
        if recomputed != eid:
            integrity_violations.append(
                f"{path}: anomalies.json entry {eid!r}: recomputed anomaly_id "
                f"{recomputed!r} != stored id (entity_key={entity_key!r}, "
                f"attribute_key={attribute_key!r}, docs={docs!r}) — tampered/drifted "
                f"registry id"
            )
    if integrity_violations:
        raise GoldValidationError(integrity_violations)

    return entries


def _load_gold_local_anomaly_ids(suite_dir: Path) -> set[str] | None:
    """Anomaly ids from the gold-local registry ``<suite_dir>/../anomalies.json``,
    or ``None`` when unavailable (design §6.6). The real-curated analogue of
    :func:`_load_worldspec_anomaly_ids` — used as the fallback anomaly source
    when no ``worldspec.json`` is supplied (real gold has none by design), and
    reused by ``_validate_contradiction``'s ``anomaly_id`` referential check.
    """
    entries = _load_gold_local_anomalies(suite_dir)
    if entries is None:
        return None
    return {a["id"] for a in entries if isinstance(a.get("id"), str)}


def _read_doc_text(corpus_root: Path, doc: str, cache: dict[str, str | None]) -> str | None:
    if doc not in cache:
        try:
            cache[doc] = (Path(corpus_root) / doc).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            cache[doc] = None
    return cache[doc]


# ---------------------------------------------------------------------------
# per-suite semantic validators
# ---------------------------------------------------------------------------


def _validate_extraction(
    items: list[GoldItem],
    *,
    suite_dir: Path,
    corpus_root: Path | None,
    violations: list[str],
    warnings: list[str],
    manifest: SuiteManifest,
) -> None:
    corpus = _load_corpus_manifest(corpus_root)
    if corpus is None:
        warnings.append("extraction: corpus manifest not available — doc-anchor checks skipped")
    doc_cache: dict[str, str | None] = {}
    for p in items:
        if not isinstance(p, ExtractionPassage):  # pragma: no cover - guarded by loader
            continue
        if p.source_type not in SOURCE_TYPES:
            violations.append(
                f"{p.id}: source_type {p.source_type!r} not in documents.source_type vocabulary"
            )
        for i, claim in enumerate(p.claims):
            span = claim.span
            if p.text[span.char_start : span.char_end] != span.quote:
                violations.append(
                    f"{p.id}: claims[{i}] span quote != passage.text"
                    f"[{span.char_start}:{span.char_end}] (grounding invariant)"
                )
            if claim.value_norm is None and claim.value_type != "text":
                violations.append(
                    f"{p.id}: claims[{i}] value_norm required for value_type {claim.value_type!r}"
                )
        for i, rel in enumerate(p.relations):
            if rel.quote not in p.text:
                violations.append(
                    f"{p.id}: relations[{i}] quote is not a substring of the passage text"
                )
        if corpus is not None:
            if p.doc not in corpus:
                violations.append(f"{p.id}: doc {p.doc!r} not in corpus manifest")
                continue
            doc_text = _read_doc_text(corpus_root, p.doc, doc_cache)  # type: ignore[arg-type]
            if doc_text is None:
                violations.append(f"{p.id}: doc {p.doc!r} could not be read as text")
            elif doc_text[p.doc_char_start : p.doc_char_start + len(p.text)] != p.text:
                violations.append(
                    f"{p.id}: passage text does not anchor at doc_char_start "
                    f"{p.doc_char_start} in {p.doc}"
                )


def _validate_resolution(
    items: list[GoldItem],
    *,
    suite_dir: Path,
    corpus_root: Path | None,
    violations: list[str],
    warnings: list[str],
    manifest: SuiteManifest,
) -> None:
    """No semantic rules beyond pydantic + the shared id/strata checks."""


def _validate_contradiction(
    items: list[GoldItem],
    *,
    suite_dir: Path,
    corpus_root: Path | None,
    violations: list[str],
    warnings: list[str],
    manifest: SuiteManifest,
) -> None:
    for pair in items:
        if not isinstance(pair, ContradictionPair):  # pragma: no cover - guarded by loader
            continue
        modality_a = pair.a.claim.modality
        modality_b = pair.b.claim.modality
        if not pair.scope_compatible and pair.expected != "scope_mismatch":
            violations.append(
                f"{pair.id}: scope_compatible=false requires expected='scope_mismatch', "
                f"got {pair.expected!r}"
            )
        if pair.bounds_exceeded:
            a_is_principle = modality_a == "principle"
            b_is_principle = modality_b == "principle"
            other = modality_b if a_is_principle else modality_a
            if not ((a_is_principle != b_is_principle) and other in _BOUNDS_INSTANCE_PLANE):
                violations.append(
                    f"{pair.id}: bounds_exceeded=true only valid when exactly one side is "
                    f"'principle' and the other is instance-plane "
                    f"(got {modality_a!r} x {modality_b!r})"
                )
        structured = (
            pair.expected != "none"
            and pair.a.claim.value_type != "text"
            and pair.b.claim.value_type != "text"
        )
        if structured:
            want = classify_pair(
                modality_a,
                modality_b,
                scope_compatible=pair.scope_compatible,
                bounds_exceeded=pair.bounds_exceeded,
            )
            if pair.expected != want:
                violations.append(
                    f"{pair.id}: expected {pair.expected!r} disagrees with the addendum-#6 "
                    f"matrix ({want!r} for {modality_a!r} x {modality_b!r})"
                )

    # --- real-curated only (design §6.5); synthetic ("synthetic") suites never
    # reach this branch, so their validation is byte-for-byte unchanged. ---
    if manifest.provenance == "real-curated":
        con_pairs = [p for p in items if isinstance(p, ContradictionPair)]
        positives = [p for p in con_pairs if p.expected != "none"]
        negatives = [p for p in con_pairs if p.expected == "none"]

        for pair in positives:
            if pair.mining_arm not in ("a", "b", "c"):
                violations.append(
                    f"{pair.id}: real-curated positive pair (expected={pair.expected!r}) "
                    f"requires mining_arm in {{'a','b','c'}}, got {pair.mining_arm!r}"
                )

        arm_c = sum(1 for p in positives if p.mining_arm == "c")
        if positives and arm_c / len(positives) < 0.30:
            violations.append(
                f"real-curated contradiction suite: arm-c positives {arm_c}/{len(positives)} "
                f"({arm_c / len(positives):.1%}) below the mandated 30% floor (design §4 arm c)"
            )

        for pair in negatives:
            if pair.negative_reason is None:
                violations.append(
                    f"{pair.id}: real-curated negative pair (expected='none') requires "
                    f"negative_reason"
                )

        # --- OI-15 load-time guard, corpus-independent part (T1b review Fix 2) ---
        # A drifted/chunk-id/markup span would otherwise pass silently; this needs no
        # corpus, so it always runs for real-curated gold.
        for pair in con_pairs:
            for label, side in (("a", pair.a), ("b", pair.b)):
                span = side.claim.span
                for field_name, value in (
                    ("entity_surface", side.claim.entity_surface),
                    ("attribute_surface", side.claim.attribute_surface),
                    ("value_raw", side.claim.value_raw),
                    ("span.quote", span.quote),
                ):
                    if _CHUNK_ID_RE.search(value):
                        violations.append(
                            f"{pair.id}: side {label!r} {field_name} {value!r} looks like a "
                            f"chunk_id (UUID shape) — gold spans must be source text, never "
                            f"chunk_ids (OI-15)"
                        )
                    if any(tok in value for tok in _RAW_MARKUP_TOKENS):
                        violations.append(
                            f"{pair.id}: side {label!r} {field_name} {value!r} contains raw "
                            f"markup — gold spans must be canonicalization-surviving rendered "
                            f"text, never source markup (OI-15)"
                        )

        # --- quote-vs-source re-derivation (T1b review Fix 2) ---
        # ContradictionClaimRef carries no embedded source text (only a `doc` path), so
        # this check is corpus-conditional — it mirrors _validate_extraction's
        # doc_char_start anchor check. Active once a resolvable corpus_root is supplied
        # (Phase 2 gate; design §8); degrades to a warning, never a violation, when none
        # is given (never fabricated on a corpus-free load).
        if corpus_root is not None:
            span_doc_cache: dict[str, str | None] = {}
            for pair in con_pairs:
                for label, side in (("a", pair.a), ("b", pair.b)):
                    doc_text = _read_doc_text(corpus_root, side.doc, span_doc_cache)
                    if doc_text is None:
                        continue  # doc not resolvable under this corpus_root; not this check's job
                    span = side.claim.span
                    if doc_text[span.char_start : span.char_end] != span.quote:
                        violations.append(
                            f"{pair.id}: side {label!r} claim span quote != source doc text"
                            f"[{span.char_start}:{span.char_end}] in {side.doc!r} "
                            f"(span-vs-source check, OI-15)"
                        )
        else:
            warnings.append(
                "contradiction: corpus_root not available — span-vs-source check skipped "
                "(Phase 2 gate, design §8; active once the real corpus is present)"
            )

        # Structural + recompute-integrity validation of the registry itself now runs
        # inside `_load_gold_local_anomalies` (T1b re-review Fix A/B) — by the time this
        # call returns without raising, every entry is schema-valid AND its `id` matches
        # its own content-hash recompute, so no per-entry re-check is needed here. That
        # guarantee applies wherever the registry is loaded (this call, and
        # `_validate_task`'s via `_load_gold_local_anomaly_ids`), not contradiction-only.
        registry_entries = _load_gold_local_anomalies(suite_dir)
        registry_ids = (
            None if registry_entries is None else {e["id"] for e in registry_entries if "id" in e}
        )
        for pair in con_pairs:
            if pair.anomaly_id is not None and (
                registry_ids is None or pair.anomaly_id not in registry_ids
            ):
                violations.append(
                    f"{pair.id}: anomaly_id {pair.anomaly_id!r} not found in the gold-local "
                    f"anomalies registry ({suite_dir.parent / 'anomalies.json'})"
                )


def canonical_derived_root() -> Path | None:
    """The derived/ tree the CANONICAL gold frame verifies against, or None.

    Resolution order, deliberately SHORT (OI-341 R2 / PREREG §4 Bar 1 (b)):
    ``KM_EVAL_DERIVED_ROOT`` then ``km.toml [paths].derived``. The live adapter's
    :func:`km.evalx.adapters_live_retrieval.discover_derived_root` also scans
    ``/tmp/pytest-of-ai/*/km-e2e*/derived`` and PREFERS the newest match — a stale pytest
    work dir would silently become the canon a real pack is verified against. That mover
    is closed here by construction, not by a runline convention.
    """
    env = os.environ.get("KM_EVAL_DERIVED_ROOT")
    if env:
        return Path(env)
    try:
        from km.common.config import load_config

        configured = load_config().toml.get("paths", {}).get("derived")
    except Exception:  # noqa: BLE001 - a missing/broken km.toml is "unresolvable", not a crash
        return None
    return Path(configured) if configured else None


def _validate_retrieval_canonical(
    items: list[GoldItem],
    *,
    corpus: dict[str, dict],
    violations: list[str],
) -> None:
    """R2's canonical-frame branch: verify every judgment AT its recorded offsets.

    No ``format == 'text'`` check and no source-file read — a real-corpus source is an
    ``.mhtml``/``.pdf``/scan, and its canonical text is the only frame the offsets mean
    anything in. Failure is per judgment and loud, exactly as the source frame's is.
    """
    from km.common.spanmap import canon_paths, read_canon_file

    derived_root = canonical_derived_root()
    if derived_root is None:
        violations.append(
            "retrieval: gold_frame 'canonical' needs a derived root — set KM_EVAL_DERIVED_ROOT "
            "or [paths].derived (canonical text could not be located)"
        )
        return
    canon_cache: dict[str, str | None] = {}
    for q in items:
        if not isinstance(q, RetrievalQuery):  # pragma: no cover - guarded by loader
            continue
        for i, j in enumerate(q.judgments):
            entry = corpus.get(j.doc)
            if entry is None:
                violations.append(f"{q.id}: judgments[{i}] doc {j.doc!r} not in corpus manifest")
                continue
            if j.frame == "chunk":
                # M1: the VISUAL identity. The loader checks its SHAPE only — the content check
                # is a re-read of km.chunks, which is the adapter's job (the loader is DB-free by
                # contract, and a pack must validate on a machine with no database).
                if j.chunk_kind != "visual":
                    violations.append(
                        f"{q.id}: judgments[{i}] frame 'chunk' is accepted ONLY for "
                        f"chunk_kind 'visual' (got {j.chunk_kind!r}) — a text/table chunk has a "
                        f"canonical identity and must use frame 'canonical'"
                    )
                if not j.chunk_id or not j.chunk_text_sha256:
                    violations.append(
                        f"{q.id}: judgments[{i}] frame 'chunk' needs chunk_id and "
                        f"chunk_text_sha256 (the identity is the chunk, not an offset)"
                    )
                if not j.quote:
                    violations.append(
                        f"{q.id}: judgments[{i}] has no quote — a chunk-frame judgment is "
                        f"verified by re-reading the chunk and cannot be checked without one"
                    )
                continue
            sha = entry.get("sha256")
            if not isinstance(sha, str) or not sha:
                violations.append(
                    f"{q.id}: judgments[{i}] doc {j.doc!r} has no sha256 in the corpus "
                    f"manifest (canonical text cannot be named)"
                )
                continue
            if not j.quote:
                violations.append(
                    f"{q.id}: judgments[{i}] has no quote — gold_frame 'canonical' verifies "
                    f"at offsets and cannot be checked without one"
                )
                continue
            if sha not in canon_cache:
                canon_file, _ = canon_paths(derived_root, sha)
                try:
                    canon_cache[sha] = read_canon_file(canon_file)
                except OSError:
                    canon_cache[sha] = None
            canon = canon_cache[sha]
            if canon is None:
                violations.append(
                    f"{q.id}: judgments[{i}] doc {j.doc!r}: canonical text not readable "
                    f"({canon_paths(derived_root, sha)[0]})"
                )
                continue
            if j.char_end > len(canon):
                violations.append(
                    f"{q.id}: judgments[{i}] char_end {j.char_end} beyond canonical text "
                    f"length {len(canon)}"
                )
                continue
            if canon[j.char_start : j.char_end] != j.quote:
                violations.append(
                    f"{q.id}: judgments[{i}] quote does not verify at canonical offsets "
                    f"[{j.char_start}, {j.char_end}) of {j.doc!r}"
                )


def _validate_retrieval(
    items: list[GoldItem],
    *,
    suite_dir: Path,
    corpus_root: Path | None,
    violations: list[str],
    warnings: list[str],
    manifest: SuiteManifest,
) -> None:
    corpus = _load_corpus_manifest(corpus_root)
    if corpus is None:
        warnings.append("retrieval: corpus manifest not available — judged-doc checks skipped")
    doc_cache: dict[str, str | None] = {}
    for q in items:
        if not isinstance(q, RetrievalQuery):  # pragma: no cover - guarded by loader
            continue
        if not any(j.grade >= 2 for j in q.judgments):
            violations.append(
                f"{q.id}: no judgment with grade >= 2 (recall denominator would be zero)"
            )
        for i, j in enumerate(q.judgments):
            if not 0 <= j.grade <= 3:
                violations.append(f"{q.id}: judgments[{i}] grade {j.grade} outside 0..3")
            if not 0 <= j.char_start < j.char_end:
                violations.append(
                    f"{q.id}: judgments[{i}] invalid span [{j.char_start}, {j.char_end})"
                )
            if corpus is None or manifest.gold_frame == "canonical":
                continue
            entry = corpus.get(j.doc)
            if entry is None:
                violations.append(f"{q.id}: judgments[{i}] doc {j.doc!r} not in corpus manifest")
                continue
            if entry.get("format") != "text":
                violations.append(f"{q.id}: judgments[{i}] doc {j.doc!r} is not format 'text'")
                continue
            doc_text = _read_doc_text(corpus_root, j.doc, doc_cache)  # type: ignore[arg-type]
            if doc_text is None:
                violations.append(f"{q.id}: judgments[{i}] doc {j.doc!r} could not be read")
            elif j.char_end > len(doc_text):
                violations.append(
                    f"{q.id}: judgments[{i}] char_end {j.char_end} beyond doc text "
                    f"length {len(doc_text)}"
                )
    if corpus is not None and manifest.gold_frame == "canonical":
        _validate_retrieval_canonical(items, corpus=corpus, violations=violations)


def _validate_task(
    items: list[GoldItem],
    *,
    suite_dir: Path,
    corpus_root: Path | None,
    violations: list[str],
    warnings: list[str],
    manifest: SuiteManifest,
) -> None:
    # design §6.6/D5: worldspec is the synthetic anomaly source (unchanged path);
    # when it's absent AND the suite is real-curated (real gold has none by design),
    # fall back to the gold-local registry, resolving (violate on miss) rather than
    # silently skipping the OI-25-class check. The real-curated gate (T1b review Fix 1)
    # mirrors _validate_contradiction's explicit `manifest.provenance` check — a
    # synthetic suite must never resolve against a merely-present sibling
    # anomalies.json. Only when NEITHER a worldspec NOR a real-curated gold-local
    # registry resolves do we still warn-and-skip.
    anomaly_ids = _load_worldspec_anomaly_ids(corpus_root)
    if anomaly_ids is None and manifest.provenance == "real-curated":
        anomaly_ids = _load_gold_local_anomaly_ids(suite_dir)
    if anomaly_ids is None:
        warnings.append(
            "task: no worldspec or gold-local anomalies — required_tensions checks skipped"
        )
    # Validate required_citation_docs against the corpus manifest (mirrors the
    # extraction doc-anchor / retrieval judged-doc checks): a typo'd gold doc id
    # would otherwise silently make provenance UNMEASURABLE — the live task
    # adapter can never cite a doc that isn't in the corpus, so the question's
    # provenance_score would be capped below 1.0 with no way to tell a real
    # miss from a bad gold path.
    corpus = _load_corpus_manifest(corpus_root)
    if corpus is None:
        warnings.append(
            "task: corpus manifest not available — required_citation_docs checks skipped"
        )
    for q in items:
        if not isinstance(q, TaskQuestion):  # pragma: no cover - guarded by loader
            continue
        if corpus is not None:
            for doc in q.required_citation_docs:
                if doc not in corpus:
                    violations.append(
                        f"{q.id}: required_citation_docs doc {doc!r} not in corpus manifest"
                    )
        for i, rx in enumerate(q.expected_facts):
            try:
                pattern = re.compile(rx, re.IGNORECASE | re.DOTALL)
            except re.error as exc:
                violations.append(f"{q.id}: expected_facts[{i}] does not compile: {exc}")
                continue
            if pattern.search(q.gold_answer) is None:
                violations.append(
                    f"{q.id}: expected_facts[{i}] {rx!r} does not match gold_answer "
                    f"(gold must be self-validating)"
                )
        if anomaly_ids is not None:
            for tension_id in q.required_tensions:
                if tension_id not in anomaly_ids:
                    violations.append(
                        f"{q.id}: required_tensions id {tension_id!r} not in worldspec/"
                        f"gold-local anomalies"
                    )


def _validate_ocr(
    items: list[GoldItem],
    *,
    suite_dir: Path,
    corpus_root: Path | None,
    violations: list[str],
    warnings: list[str],
    manifest: SuiteManifest,
) -> None:
    for page in items:
        if not isinstance(page, OCRPage):  # pragma: no cover - guarded by loader
            continue
        if not (Path(suite_dir) / page.image).is_file():
            violations.append(f"{page.id}: image file {page.image!r} missing under {suite_dir}")
        if not page.transcript.strip():
            violations.append(f"{page.id}: transcript is empty")
        if page.stratum == "tables" and not page.tables:
            violations.append(f"{page.id}: tables-stratum page has no tables gold")


_SUITE_VALIDATORS: dict[str, Callable[..., None]] = {
    "extraction": _validate_extraction,
    "resolution": _validate_resolution,
    "contradiction": _validate_contradiction,
    "retrieval": _validate_retrieval,
    "task": _validate_task,
    "ocr": _validate_ocr,
}


def _summarize(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}" for err in exc.errors()
    )


# ---------------------------------------------------------------------------
# loader
# ---------------------------------------------------------------------------


def load_suite(gold_root: Path, suite: str, *, corpus_root: Path | None = None) -> GoldSuite:
    """Load + validate one gold suite; raises :class:`GoldValidationError` on any violation.

    Enforces the manifest content hash, item/strata recounts, per-suite semantic
    rules (grounding invariant, modality-matrix agreement, judgment sanity,
    self-validating task gold, ocr image presence) and id uniqueness. Rules
    needing ``corpus_root``/worldspec degrade to entries in the returned
    suite's ``warnings`` when those aren't supplied.
    """
    if suite not in SUITES:
        raise GoldValidationError([f"unknown suite {suite!r}; expected one of {', '.join(SUITES)}"])
    suite_dir = Path(gold_root) / suite
    manifest = load_manifest(suite_dir)

    violations: list[str] = []
    warnings: list[str] = []

    if manifest.suite != suite:
        violations.append(f"manifest.suite {manifest.suite!r} != suite directory {suite!r}")

    actual_hash = compute_content_hash(suite_dir)
    if actual_hash != manifest.content_hash:
        violations.append(
            f"manifest content_hash mismatch: manifest={manifest.content_hash} "
            f"actual={actual_hash} (run `km-eval hash --suite {suite} --write`)"
        )

    data_files = _data_files(suite_dir)
    if not data_files:
        violations.append(f"no *.jsonl data files directly in {suite_dir}")

    model = _ITEM_MODELS[suite]
    items: list[GoldItem] = []
    for path in data_files:
        for lineno, line in enumerate(jsonl_lines(path.read_text(encoding="utf-8")), start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                violations.append(f"{path.name}:{lineno}: invalid JSON: {exc}")
                continue
            try:
                items.append(model.model_validate(payload))  # type: ignore[arg-type]
            except ValidationError as exc:
                item_id = payload.get("id", "<no id>") if isinstance(payload, dict) else "<no id>"
                violations.append(f"{path.name}:{lineno}: item {item_id}: {_summarize(exc)}")

    id_counts = Counter(item.id for item in items)
    for item_id, count in sorted(id_counts.items()):
        if count > 1:
            violations.append(f"duplicate item id {item_id!r} ({count} occurrences)")

    if manifest.item_count != len(items):
        violations.append(f"manifest item_count {manifest.item_count} != actual {len(items)}")
    actual_strata = dict(
        Counter(serialize_stratum(suite, item_stratum(suite, item)) for item in items)
    )
    if actual_strata != dict(manifest.strata_counts):
        violations.append(
            f"manifest strata_counts mismatch: manifest={dict(manifest.strata_counts)} "
            f"actual={actual_strata}"
        )

    _SUITE_VALIDATORS[suite](
        items,
        suite_dir=suite_dir,
        corpus_root=corpus_root,
        violations=violations,
        warnings=warnings,
        manifest=manifest,
    )

    if violations:
        raise GoldValidationError(violations)
    return GoldSuite(manifest=manifest, items=items, warnings=warnings)
