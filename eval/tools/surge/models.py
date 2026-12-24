"""Surge pack + run record models — the committed interface between the W8-1 lanes.

``docs/plans/wave-8/w8-1-instrument-plan.md`` §2.1 is the spec. Three records:

* :class:`SurgeItem` — one authored question, keyed on document sha256 + canonical char range +
  verbatim quote (D-IMPL-278 decision 4), never on chunk ids. Lives in
  ``eval/real/gold/surge/items.jsonl``.
* :class:`SurgeAnswerRecord` — the driver's FROZEN per-item outcome (``raw.jsonl``), including the
  cited-chunk identity + span captured at run time (citations are never persisted by the system,
  and the synthesis-path ``CiteBlockV2`` carries no span).
* :class:`CanaryTriple` — a frozen (item, answer text, owner grades) triple planted blind into every
  grading shard; created at W8-2 step 2, never in W8-1.

Deliberately NOT registered in ``km.evalx.goldset.SUITES`` (r1 finding K-5): the surge has its own
loader and scorer under ``eval/tools/surge/``; ``km-eval`` never sees it.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

#: ``zh`` joined the set for the W8-4 session-103 ZH TRANCHE (a SEPARATE, report-only pack under
#: ``eval/real/gold/surge-zh/`` with its own pre-registration ``eval/packs/surge/PREREG-w8-surge-zh.md``).
#: The committed 992-item en/ru/de/es pack, the pinned ``PREREG-w8-surge.md`` and the grader rubric are
#: UNCHANGED by the widening — pinned by ``tests/unit/eval_tools/surge/test_zh_tranche.py``.
#: ⚠ Widening this tuple does NOT by itself widen the GRADER. ``grade_fold.LANGUAGE_CONFIRM_VALUES``
#: (``GraderRow.language_confirm``, and ``grade_local``'s stub) was widened to carry ``zh`` in session
#: 106 (OI-455 (a)) and is pinned equal to this tuple + ``und`` by ``test_oi403_oi455a.py``; the
#: pinned grader RUBRIC's prose still lists ``en/ru/de/es`` (its sha is the instrument — unedited).
SURGE_LANGUAGES = ("en", "ru", "de", "es", "zh")
EVIDENCE_STRATA = ("same_language", "other_language", "both")
UNANSWERABLE_KINDS = ("topic_adjacent", "off_topic")
ANSWER_STATUSES = ("confirmed", "replaced", "flagged", "appended")

Language = Literal["en", "ru", "de", "es", "zh"]
EvidenceStrata = Literal["same_language", "other_language", "both"]
UnanswerableKind = Literal["topic_adjacent", "off_topic"]
Frame = Literal["canonical", "chunk"]

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ITEM_ID_RE = re.compile(r"^surge-\d{4,6}$")


class SurgeEvidence(BaseModel):
    """One evidence span. ``frame == "chunk"`` only for a visual seed (the OI-341 rule: a visual
    chunk's text is the VLM transcription, absent from the canonical text)."""

    model_config = ConfigDict(extra="forbid")

    doc_sha256: str
    doc: str = Field(min_length=1, description="corpus-manifest path, copied verbatim")
    doc_language: Language
    source_type: str = Field(min_length=1)
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=1)
    quote: str = Field(min_length=1)
    frame: Frame = "canonical"
    chunk_id: str | None = None
    chunk_text_sha256: str | None = None
    chunk_kind: str | None = None
    #: Other ACTIVE documents whose canonical text carries this quote verbatim — the corpus's
    #: byte-identical TWINS (E10 finding 3). Computed at pack build by a bounded scan over the
    #: derived canon root (never from the database), recorded so that a cite landing on a twin
    #: is credited as ``evidence_hit_alternate`` rather than read as a retrieval miss. An empty
    #: list means "no twin was found", which is a measured reading, not an absence of the field.
    alternate_doc_sha256: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _shape(self) -> SurgeEvidence:
        if not _SHA256_RE.match(self.doc_sha256):
            raise ValueError("doc_sha256 must be 64 lowercase hex chars")
        if self.char_end <= self.char_start:
            raise ValueError("char_end must exceed char_start")
        if self.frame == "chunk":
            if self.chunk_kind != "visual":
                raise ValueError('frame "chunk" is accepted only for chunk_kind "visual"')
            if not self.chunk_id or not self.chunk_text_sha256:
                raise ValueError('frame "chunk" needs chunk_id and chunk_text_sha256')
            if not _SHA256_RE.match(self.chunk_text_sha256):
                raise ValueError("chunk_text_sha256 must be 64 lowercase hex chars")
        elif self.chunk_id or self.chunk_text_sha256 or self.chunk_kind:
            raise ValueError("canonical-frame evidence carries no chunk_* fields")
        for sha in self.alternate_doc_sha256:
            if not _SHA256_RE.match(sha):
                raise ValueError("alternate_doc_sha256 entries must be 64 lowercase hex chars")
        if self.doc_sha256 in self.alternate_doc_sha256:
            raise ValueError("alternate_doc_sha256 never carries the evidence document itself")
        return self


class SurgeItem(BaseModel):
    """One authored question (plan §2.1)."""

    model_config = ConfigDict(extra="forbid")

    id: str
    question: str = Field(min_length=1)
    language: Language
    answerable: bool
    unanswerable_kind: UnanswerableKind | None = None
    multi_doc: bool = False
    evidence_strata: EvidenceStrata | None = None
    visual: bool = False
    expected_answer: str = Field(min_length=1)
    expected_facts: list[str] = Field(default_factory=list)
    facts_report_only: bool = False
    evidence: list[SurgeEvidence] = Field(default_factory=list)
    seed_ids: list[str] = Field(default_factory=list)
    authored_by: str = "opus"
    rubric_sha: str | None = None

    @model_validator(mode="after")
    def _shape(self) -> SurgeItem:
        if not _ITEM_ID_RE.match(self.id):
            raise ValueError("id must look like surge-0001")
        if self.answerable:
            if self.unanswerable_kind is not None:
                raise ValueError("an answerable item carries no unanswerable_kind")
            if not self.evidence:
                raise ValueError("an answerable item needs at least one evidence span")
            if self.evidence_strata is None:
                raise ValueError("an answerable item needs evidence_strata")
            if len(self.expected_facts) < 2 or len(self.expected_facts) > 5:
                raise ValueError("expected_facts: 2–5 regexes on an answerable item")
            for pat in self.expected_facts:
                try:
                    compiled = re.compile(pat, re.IGNORECASE | re.DOTALL)
                except re.error as exc:
                    raise ValueError(
                        f"expected_facts regex does not compile: {pat!r}: {exc}"
                    ) from exc
                if not compiled.search(self.expected_answer):
                    raise ValueError(f"expected_facts regex must match expected_answer: {pat!r}")
            docs = {e.doc_sha256 for e in self.evidence}
            if self.multi_doc and len(docs) < 2:
                raise ValueError("multi_doc needs evidence from >= 2 distinct documents")
            if not self.multi_doc and len(docs) > 1:
                raise ValueError("a single-doc item cites one document; set multi_doc")
            langs = {e.doc_language for e in self.evidence}
            same = langs == {self.language}
            other = self.language not in langs
            expected = "same_language" if same else ("other_language" if other else "both")
            if self.evidence_strata != expected:
                raise ValueError(
                    f"evidence_strata {self.evidence_strata!r} disagrees with the evidence "
                    f"languages {sorted(langs)} for a {self.language} item (expected {expected!r})"
                )
            if self.visual != any(e.frame == "chunk" for e in self.evidence):
                raise ValueError("visual must be true iff an evidence span is in the chunk frame")
        else:
            if self.unanswerable_kind is None:
                raise ValueError("an unanswerable item needs unanswerable_kind")
            if self.evidence:
                raise ValueError("an unanswerable item carries no evidence")
            if self.evidence_strata is not None or self.multi_doc or self.visual:
                raise ValueError("an unanswerable item has no evidence strata / multi_doc / visual")
            if self.expected_facts:
                raise ValueError("an unanswerable item carries no expected_facts")
        return self


class CapturedCitation(BaseModel):
    """A citation as captured by the driver AT RUN TIME (never persisted by the system)."""

    model_config = ConfigDict(extra="forbid")

    cite_id: int
    #: ``claim_row`` (OI-509 instrument half, session 113 lane L-FIX): a claim-table ROW cite (redesign row 4, DARK
    #: behind ``claim_table_mode``). It is captured through the chunk HOLDING its primary claim (``ref_id``), so every
    #: chunk-identity field below is that chunk's and the provenance checks run on it unchanged; only the COUNT is
    #: kept apart. Absent every row, no record carries the value, so the dumps are byte-identical.
    kind: Literal["chunk", "page", "claim_row"]
    chunk_id: str | None = None
    doc_id: str | None = None
    doc_sha256: str | None = None
    char_start: int | None = None
    char_end: int | None = None
    chunk_kind: str | None = None
    chunk_text_sha256: str | None = None
    #: The cited chunk's TEXT as served, captured at run time beside its sha. Criterion (b)
    #: hallucination is graded against the CITED evidence (controller ruling, W8-1 lane-B review
    #: finding 7), and the grader cannot read a sha — so the shard ships these texts. Completeness
    #: (c) stays against the item's AUTHORED evidence. ``None`` on a page cite and on any chunk the
    #: run-time identity read did not resolve.
    chunk_text: str | None = None
    page: int | None = None
    visual: bool = False
    #: The cited SYNTHESIS PAGE's identity and text (OI-399, owner ruling session 84). ``page_text``
    #: is the page markdown THE COMPOSER SAW (``CiteBlockV2.text``) — a projection of the claims
    #: the system holds, never raw provenance — captured beside its sha256 (over the UNTRUNCATED
    #: markdown) and the revision the run-time read found, and capped at ``driver.PAGE_TEXT_CAP``
    #: characters. Before the
    #: ruling a page cite reached the grader as ``text: null``, so criterion (b) was graded blind to
    #: 40 % of the pilot's cited support. ``None`` on a chunk cite and on a page id the run-time read
    #: did not resolve.
    page_id: str | None = None
    page_text: str | None = None
    page_text_sha256: str | None = None
    page_rev: int | None = None
    page_text_truncated: bool = False
    #: Did the run-time DB read of the page's CURRENT revision carry the same bytes the composer
    #: was given? ``page_text`` is the composer's own block text (review MINOR 6) and this records
    #: the comparison rather than assuming it. ``None`` = nothing was compared: the page id did not
    #: resolve, or the block is an old point-path ``CiteBlock`` carrying no text of its own and the
    #: DB text WAS the source.
    page_text_db_match: bool | None = None
    #: OI-509 residual (session 114 lane L-FIX): a claim-table ROW's OWN span — its primary claim's id, CANONICAL
    #: offsets (``CiteBlockV2.char_start``/``char_end``, never the holding chunk's, which stay in ``char_start`` /
    #: ``char_end`` above) and the sha256 of the claim's verbatim quote (``CiteBlockV2.text``; the quote itself is not
    #: stored). ``surge.citecheck`` checks the span against the canon and the holding chunk. Serialised ONLY on a
    #: ``claim_row`` cite (see the serializer below), so every chunk / page cite dumps byte-identically.
    claim_id: str | None = None
    claim_char_start: int | None = None
    claim_char_end: int | None = None
    claim_quote_sha256: str | None = None
    #: OI-532 (session 132 lane L532): the row AS THE COMPOSER SAW IT — its rendered label (``CiteBlockV2.entity`` /
    #: ``attribute`` / ``value``) and its verbatim quote (``CiteBlockV2.text``, the body of the ``<fact>`` block,
    #: whose sha256 is ``claim_quote_sha256`` above). ``grade_prep``'s answer-cited view ships these to the grader
    #: instead of the HOLDING chunk's text, which carries no label — so a wrong (rotated) value becomes visible.
    #: Serialised only on a ``claim_row`` cite AND only when set, so every pre-lane record (rows included) dumps
    #: byte-identically.
    claim_row_entity: str | None = None
    claim_row_attribute: str | None = None
    claim_row_value: str | None = None
    claim_row_quote: str | None = None

    @model_serializer(mode="wrap")
    def _claim_fields_only_on_rows(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> dict[str, Any]:
        dumped = handler(self)
        if self.kind != "claim_row":
            for key in CLAIM_ROW_FIELDS + CLAIM_ROW_LABEL_FIELDS:
                dumped.pop(key, None)
        else:
            for key in CLAIM_ROW_LABEL_FIELDS:
                if dumped.get(key) is None:
                    dumped.pop(key, None)
        return dumped


#: The CapturedCitation fields written only on a claim_row cite (OI-509 residual).
CLAIM_ROW_FIELDS = ("claim_id", "claim_char_start", "claim_char_end", "claim_quote_sha256")
#: The OI-532 row-label capture: written only on a claim_row cite, and only when set.
CLAIM_ROW_LABEL_FIELDS = (
    "claim_row_entity",
    "claim_row_attribute",
    "claim_row_value",
    "claim_row_quote",
)


class SurgeAnswerRecord(BaseModel):
    """The driver's frozen per-item outcome — one JSONL row of ``raw.jsonl`` (E6 shape: the log's
    row 0 is a header, every row carries ``unit_id`` + ``utc``; an error row carries ``error``)."""

    model_config = ConfigDict(extra="forbid")

    unit_id: str  # == item id
    utc: str
    run_id: str
    trace_id: str | None = None
    answer_id: str | None = None
    status: Literal["confirmed", "replaced", "flagged", "appended"] | None = None
    markdown: str | None = None
    post_check: dict | None = None
    citations: list[CapturedCitation] = Field(default_factory=list)
    query_language: str | None = None
    composer_version: str | None = None
    warnings: list[dict] = Field(default_factory=list)
    ttft_ms: float | None = None
    completion_ms: float | None = None
    in_flight_at_submit: int | None = None
    #: HARNESS-ONLY (session 90, review fold F8): the ATTEMPT-1 draft, accumulated from the
    #: driver's own ``stream_cb`` — which ``run_ask`` feeds with draft tokens only, a regen
    #: composing with ``stream_cb=None``. ``markdown`` is the DELIVERED answer (post-strip,
    #: post-regen); before this field the attempt-1 text existed nowhere, so a later
    #: counterfactual over a frozen log could re-judge only the capped, 400-char-truncated
    #: ``post_check['uncited_sentences']`` strings and never re-split a paragraph.
    #:
    #: A FIELD rather than a stray extra key because ``SurgeAnswerRecord`` is ``extra="forbid"``:
    #: an unmodelled key would make ``citecheck.load_records`` and ``--replay`` refuse the very
    #: logs it is written into. Optional with a default, so every frozen pre-session-90 log
    #: still validates byte-identically. No scorer, grader shard or E6 reader looks at it.
    draft_markdown: str | None = None
    error: dict | None = None

    @model_validator(mode="after")
    def _shape(self) -> SurgeAnswerRecord:
        if self.error is None and self.markdown is None:
            raise ValueError("a record without an error must carry the answer markdown")
        if self.error is not None and not {"class", "detail"} <= set(self.error):
            raise ValueError("error needs 'class' and 'detail'")
        return self


class CanaryTriple(BaseModel):
    """A frozen (item, answer text, owner grades) triple — plan §2.1 / r1 finding T-1.

    ``sitting`` defaults to 1 (the field is absent on every row planted at the step-2 sitting,
    session 84); the step-4 fix-loop plan's canary sitting 2 (Lane G) appends rows carrying
    ``sitting: 2`` explicitly. Optional with a default so the existing rows keep validating
    byte-identically with no key added."""

    model_config = ConfigDict(extra="forbid")

    item_id: str
    answer_markdown: str
    source_run_id: str
    owner_grades: dict[str, int | str]
    graded_utc: str
    sitting: int = 1
