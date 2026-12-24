"""The kmeval pack contract (plan Rev 2 §2 P1a.3).

A pack is a directory ``<pack-id>/`` holding ``MANIFEST.json`` + ``items.jsonl`` (+ ``judge/``). Every
pack is self-contained: it carries every byte the production functions need, so a run never reads the
AgentKM store (DESIGN §4.5). Item records hold production-function INPUTS (not rendered requests):
the pinned km code renders them, so prompt bytes are production's by construction (DESIGN §2.1).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Language = Literal["en", "ru", "zh"]
Suite = Literal["extract", "generate", "adjudication"]
Topic = Literal["hydro", "seismo", "software", "synthetic"]
Trust = Literal["human-gold", "silver", "synthetic"]
PACK_SCHEMA_VERSION = 1


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------------------------------------- manifest


class Deviation(_Strict):
    """One deliberate difference from production (DESIGN §4.4), shown on every results page."""

    id: str  # "D1".."D10"
    title: str
    key: str | None = None  # km.toml key it overrides, when it is a config override
    production: str | None = None
    kmeval: str | None = None
    reason: str


class JudgeSpec(_Strict):
    model: str  # the judge model id the run must call (e.g. "claude-opus-5-5")
    prompt_sha256: str
    rubric_sha256: str
    locality: str  # "external API — owner exception R-139-2" | "local"


class SuiteFingerprint(_Strict):
    """What the suite asks, scores and judges under one km tree (:mod:`kmeval.fingerprint`)."""

    version: int
    sha: str  # over the parts
    parts: dict[str, str]  # requests, artefacts, scores, judge, scorer, items, canaries, prompts, settings
    #: the repository files the measured run really loaded or opened (not in the sha: a list of what to read
    #: when one of them changes)
    files: list[str] = Field(default_factory=list)

    @classmethod
    def of(cls, version: int, parts: dict[str, str], files: Sequence[str] = ()) -> SuiteFingerprint:
        text = json.dumps([version, parts], sort_keys=True)
        return cls(version=version, sha=sha256_bytes(text.encode("utf-8")), parts=parts, files=list(files))

    @model_validator(mode="after")
    def _sha_is_of_the_parts(self) -> SuiteFingerprint:
        if self.sha != sha256_bytes(json.dumps([self.version, self.parts], sort_keys=True).encode("utf-8")):
            raise ValueError("suite_fingerprint: the sha is not that of the parts")
        return self


class KeptFor(_Strict):
    """One decision to keep a pack under another km pin."""

    pin: str
    files: list[str]  # the files behind the suite that had changed since the pin before
    read: str | None = None  # who read them and what was found; None only when nothing had changed


class Manifest(_Strict):
    schema_version: int = PACK_SCHEMA_VERSION
    pack_id: str
    suite: Suite
    version: int
    km_sha: str  # the pinned agentkm git sha the pack was built for
    #: later km pins under which the suite was shown to be unchanged (``packbuilder.publish --keep``)
    also_km_shas: list[str] = Field(default_factory=list)
    kept: list[KeptFor] = Field(default_factory=list)  # why, one entry a pin of ``also_km_shas``
    #: None = a pack made before kmeval kept one: its runs are only comparable under the same km sha
    suite_fingerprint: SuiteFingerprint | None = None
    prompt_shas: dict[str, str] = Field(default_factory=dict)  # name -> sha256 of the rendered/loaded prompt
    source_bundle_sha: str | None = None
    contexts_sha: str | None = None
    items_sha256: str  # sha256 of items.jsonl bytes
    counts: dict[str, int] = Field(default_factory=dict)  # "<lang>/<topic>/<family>" -> n
    deviations: list[Deviation] = Field(default_factory=list)
    judge: JudgeSpec | None = None
    budget_output_tokens: int  # planned candidate output tokens (incl. reasoning)
    calibration: dict[str, Any] = Field(default_factory=dict)  # noise floor, MDD, judge-canary baseline
    #: gold trust per language (en / ru / zh), shown on every results page (API-CONTRACT C9). Optional: a pack
    #: without it gets its trust derived from the items (adjudication PairRec.trust; synthetic topics).
    trust: dict[str, Trust] = Field(default_factory=dict)
    notes: str = ""

    def accepts(self, pin: str) -> bool:
        """Whether the pack may run under the km sha ``pin`` (a full sha, or the short one of a dev tree)."""
        return any(pin == s or (len(s) >= 7 and pin.startswith(s)) for s in (self.km_sha, *self.also_km_shas))


# ---------------------------------------------------------------------------------------------- extract


class ChunkRec(_Strict):
    """A frozen chunk, mirroring ``km.claims.extract.ExtractChunk`` field for field."""

    chunk_id: str  # the REAL chunk UUID from the clone export (the envelope key the model echoes)
    seq: int
    kind: Literal["text", "table"]
    language: str
    section: str | None
    text: str
    char_start: int
    char_end: int
    token_count: int | None
    page: int | None = None


class KeyFact(_Strict):
    """A gold key fact: atomic, salient, anchored verbatim + uniquely in its chunk."""

    fact_id: str
    chunk_id: str
    entity: str
    attribute: str
    value: str
    polarity: Literal["affirms", "negates"] = "affirms"
    scope: dict[str, str] = Field(default_factory=dict)
    anchor: str  # verbatim quote; canon[s:e] == anchor and unique in the chunk
    anchor_start: int  # chunk-local offsets
    anchor_end: int
    table_borne: bool = False


class ExtractItem(_Strict):
    """One document's frozen chunk set (run through ``prepare_extract`` → ``run_saturation``)."""

    suite: Literal["extract"] = "extract"
    item_id: str
    doc_id: str
    doc_sha256: str
    source_type: str
    reference_plane: bool = False
    language: Language
    topic: Topic
    canon_text: str  # canonical text covering at least every chunk span (offsets are canonical)
    canon_base: int = 0  # canonical offset of canon_text[0]
    chunks: list[ChunkRec]
    known_attributes: list[dict[str, Any]] = Field(default_factory=list)
    known_concepts: list[str] | None = None
    scored_chunk_ids: list[str]  # the balanced, scored chunks (context-only chunks are not scored)
    empty_expected: list[str] = Field(default_factory=list)
    gold: list[KeyFact] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> ExtractItem:
        ids = {c.chunk_id for c in self.chunks}
        missing = [c for c in self.scored_chunk_ids if c not in ids]
        if missing:
            raise ValueError(f"scored chunk ids not in chunks: {missing}")
        for f in self.gold:
            if f.chunk_id not in ids:
                raise ValueError(f"gold fact {f.fact_id} on unknown chunk {f.chunk_id}")
        return self


# ---------------------------------------------------------------------------------------------- generate


class BlockRec(_Strict):
    """A frozen composer block (``km.retrieval.composer.CiteBlock`` inputs; cite ids assigned by km)."""

    chunk_id: str
    doc_id: str
    text: str
    doc_title: str
    source_type: str
    language: str
    page: int | None = None
    char_start: int
    char_end: int
    visual: bool = False
    gold_evidence: bool = False  # forced in (D4)


class PageRec(_Strict):
    page_id: str
    kind: Literal["entity", "topic"]
    title: str
    markdown: str


class ChecklistItem(_Strict):
    fact_id: str
    text: str
    anchor_doc_sha256: str
    anchor_start: int
    anchor_end: int
    anchor: str
    family: str


class GenerateItem(_Strict):
    suite: Literal["generate"] = "generate"
    item_id: str
    family: Literal["point", "synthesis", "unanswerable", "cross"]
    language: Language  # the item's evidence language (the balance unit)
    question_language: str
    target_language: str  # the response-language target the composer is told
    topic: Topic
    question: str
    blocks: list[BlockRec]
    pages: list[PageRec] = Field(default_factory=list)
    checklist: list[ChecklistItem] = Field(default_factory=list)
    answerable: bool = True
    secondary: list[Literal["keywords", "translate", "router", "map", "title"]] = Field(default_factory=list)
    deviations: list[str] = Field(default_factory=list)  # per-item deviation ids (e.g. chunks-only synthesis)
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> GenerateItem:
        if self.family == "unanswerable" and self.answerable:
            raise ValueError("unanswerable item marked answerable")
        if self.answerable and not self.checklist:
            raise ValueError("answerable item needs a checklist")
        if self.family == "synthesis" and not self.pages and "D-chunks-only" not in self.deviations:
            raise ValueError("synthesis item needs pages or the chunks-only deviation")
        if not self.blocks:
            raise ValueError("an item needs at least one block (empty selections never reach the composer)")
        return self


# ---------------------------------------------------------------------------------------------- adjudication


class PairRec(_Strict):
    """One merge pair and its gold label. ``row``: the gold-draw manifest row it comes from (in the packs up
    to v2, whose runs asked the former campaign question, it was the whole input). ``link``: what the graph
    link stage shows of the pair (``suites.adjudication.linkpack``): ``{"pack", "built", "generators",
    "cell", "passages"}``."""

    item_id: str
    pair_key: str
    row: dict[str, Any] = Field(default_factory=dict)
    link: dict[str, Any] | None = None
    gold: Literal["accept", "reject", "unsure"]
    trust: Trust
    script_class: Literal["en", "ru", "zh", "mixed"]
    signal: bool
    combined_claims: int


class AdjudicationItem(_Strict):
    """One FROZEN batch of up to 8 pairs (batch membership + order is part of the pack, OI-69)."""

    suite: Literal["adjudication"] = "adjudication"
    item_id: str
    language: Language
    canary: bool = False
    pairs: Annotated[list[PairRec], Field(min_length=1, max_length=8)]


# ---------------------------------------------------------------------------------------------- canaries


class JudgeCanary(_Strict):
    canary_id: str
    suite: Suite
    defect: str
    payload: dict[str, Any]  # the judge-call input, in the suite's judge-input shape
    expected: dict[str, Any]  # the one known label(s)


Item = ExtractItem | GenerateItem | AdjudicationItem
_ITEM_MODEL: dict[str, type[BaseModel]] = {
    "extract": ExtractItem,
    "generate": GenerateItem,
    "adjudication": AdjudicationItem,
}


# ---------------------------------------------------------------------------------------------- io


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class Pack:
    """A loaded, verified pack (manifest sha of items.jsonl must match)."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.manifest = Manifest.model_validate_json(
            (self.root / "MANIFEST.json").read_text(encoding="utf-8")
        )
        raw = (self.root / "items.jsonl").read_bytes()
        got = sha256_bytes(raw)
        if got != self.manifest.items_sha256:
            raise ValueError(
                f"{self.root}: items.jsonl sha {got[:12]} != manifest {self.manifest.items_sha256[:12]}"
            )
        model = _ITEM_MODEL[self.manifest.suite]
        self.items: list[Any] = [
            model.model_validate_json(line) for line in raw.decode("utf-8").splitlines() if line.strip()
        ]
        ids = [i.item_id for i in self.items]
        if len(set(ids)) != len(ids):
            raise ValueError(f"{self.root}: duplicate item ids")
        canary_path = self.root / "judge" / "canaries.jsonl"
        self.canaries: list[JudgeCanary] = (
            [
                JudgeCanary.model_validate_json(x)
                for x in canary_path.read_text(encoding="utf-8").splitlines()
                if x.strip()
            ]
            if canary_path.exists()
            else []
        )

    def __iter__(self) -> Iterator[Any]:
        return iter(self.items)

    def by_id(self, item_id: str) -> Any:
        for it in self.items:
            if it.item_id == item_id:
                return it
        raise KeyError(item_id)


def write_pack(root: Path, manifest_fields: dict[str, Any], items: Sequence[BaseModel]) -> Manifest:
    """Write items.jsonl + MANIFEST.json (items sha and counts computed here, never by hand)."""
    root.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(i.model_dump(mode="json"), ensure_ascii=False, sort_keys=True) for i in items]
    raw = ("\n".join(lines) + "\n").encode("utf-8")
    (root / "items.jsonl").write_bytes(raw)
    counts: dict[str, int] = {}
    for it in items:
        d = it.model_dump()
        key = "/".join(str(d.get(k, "-")) for k in ("language", "topic", "family"))
        counts[key] = counts.get(key, 0) + 1
    m = Manifest(**{**manifest_fields, "items_sha256": sha256_bytes(raw), "counts": counts})
    (root / "MANIFEST.json").write_text(m.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return m
