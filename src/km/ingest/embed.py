"""Embed stage — text + visual embeddings, Gate D, doc activation (Wave 3a Task 12).

FR-I5 / addendum B1 / D-IMPL-12 / OI-8/OI-9. Pinned contract:
docs/plans/wave-3a-spine-ingest.md ("### Task 12"). Two-phase handler (review
P-1): `prepare` does ALL LLM work — text-arm embeddings in batches of
`extraction.embed_batch` (one request per outer batch, plan EMBEDCAP ROW 1) and the visual
chunks' image embeddings via the /vllm/embeddings passthrough in serial multi-image groups (plan
EMBEDCAP ROW 2; the caption call moved to the `figure` stage at A8 / L2) — with
`ctx.heartbeat()` after every request (OI-139; see the comment at the text-arm loop).
`commit` does fast DB writes only, inside THE single stage transaction (FR-I5):
`chunks.embedding` for every chunk except an A8 drop marker (OI-323 / D-IMPL-272:
markers are filtered at `load_embed_doc` and keep a NULL vector), visual chunks'
`chunks.text = caption` (the
FTS trigger re-fires) + `chunks.embedding_v`, Gate D → quarantine OR the
guarded status flip `processing → active`. No next job — the Wave-3a spine
ends here (extract is Wave 4).

Visual dim rule (OI-8 unpinned): D = `embeddings.visual_dim` or
`embeddings.visual_dim_provisional`; the dim actually used is stamped into
`documents.meta.visual_dim_used` so migration 0002 can find/clear mismatched
vectors when D_v is pinned.

B1 text-arm safety net (mandatory): the caption text is what the visual chunk
embeds on the TEXT arm, so the phase-resolved text endpoint
(`km-embed-text-{ingestion|retrieval}`, ingestion here) always covers visual
chunks even if the visual arm underperforms.

Row-group embed input (chunker review T11-R1, reconciled here as directed by
km.ingest.chunk's module note): an oversized table is split into contiguous
row-group `table` chunks whose groups 2+ lack the header row (span fidelity
forbids repeating it in `chunks.text`). At embed time the embedding INPUT for
those groups is `header_row + "\n" + chunk.text`, where the header row is the
first line of the run's first chunk (`km.common.tablegroups.header_line`: the first
PIPE row instead only when that chunk starts at an ATX heading, which the OI-522
`[chunk].bare_heading_merge` lever can mint). `chunks.text` stays the exact canonical
slice — provenance intact; only the vector input is enriched. A "run" is a
maximal sequence of seq-consecutive `table` chunks whose canonical spans are
separated by EXACTLY 1 char — the single "\n" that `_table_spans`
(km.ingest.chunk) excludes between the row groups of ONE table. A gap of 2
is precisely the DISTINCT-table signature (the GFM blank line between two
adjacent tables, and equally normalize.PAGE_SEPARATOR="\n\n" between tables
adjacent across a page break), so it must NOT join a run (review T12-R1;
the ≤2 threshold this module first shipped with prepended the wrong header
there). CRLF cannot reach canonical text from parse (Path.read_text does
universal-newline translation), so gap==1 is exhaustive for true row groups;
if OCR-emitted "\r\n" ever shows up in PageText markdown, normalize it at
the OCR/normalize stage — never re-widen this threshold.

Token guard (OI-9 belt-and-braces with Task 11's hard cap): every chunk's
token_count must be ≤ `chunk.hard_cap_tokens` BEFORE any HTTP call, else
`EmbedInputTooLong` — the "cannot reach the embedder" test lives here. That
first guard reads the STORED `chunks.token_count`, which is the count of
`chunks.text` — NOT of the string this stage actually posts. `build_embed_inputs`
(below) prepends a table run's header row to row groups 2+, and the worst live
enriched delta measured is **+1,450 tokens** over the stored count (retune brief
§8 row 3 / §9B item 23). So a SECOND guard re-counts the enriched inputs with the
same BGE-M3 tokenizer, immediately before the text arm's first request. Subtracting
a fixed margin from the cap is not an option at +1,450; only a real re-count is.
Scope note (review 2026-07-26): only the FIRST guard is a true "before any HTTP call"
gate. The second one necessarily runs after the visual arm, because `build_embed_inputs`
needs the captions — so on a doc whose text arm is rejected, the per-figure caption and
image-embed calls have already been spent. That is inherent to the data dependency;
the raise still keeps the over-window string off the text endpoint.

OWED to the Task-15 close-out D-IMPL entry (review T12-R3 — the addendum is
the single home for build decisions; these currently live only here):
(1) "Gate D over all written vectors" realized as skip-NaN-at-write (pgvector
rejects non-finite input outright) while zero-norm vectors ARE written, then
the doc quarantines; (2) the T11-R1 row-group embed-input rule with the
run-gap == 1 boundary above (T12-R1 correction); (3) documents.meta
.visual_dim_used is stamped only when the doc HAS visual chunks (used-only
reading of the plan's stamp wording — 0002's sweep only needs docs holding
embedding_v vectors); (4) captions pass through normalize_ocr_markdown with
an empty-caption fallback to the chunk's current text — on a re-run that
"placeholder" is the previous run's caption, since chunks.text was
overwritten (harmless: still the figure's own description).
"""

from __future__ import annotations

import inspect
import json
import logging
import math
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, SupportsFloat

from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection, Engine

from km.common.config import count_tokens, get_tokenizer, load_config
from km.common.degradations import record
from km.common.llm import (
    VISUAL_EMBED_GROUP,
    VISUAL_PRECHECK_ASPECT_RATIO,
    EmbedInputTooLong,
    configured_embed_batch,
    embed_request_payload,
    embed_text_sentinels,
)
from km.common.search_header import (
    MIXED_INDEX_FAULT,
    index_stamp,
    read_levers,
    refuse_mixed_index,
    stamp,
    stamp_width,
)
from km.common.tablegroups import TABLE_RUN_MAX_GAP, RowGroupInput, plan_row_groups
from km.evalx.ocr_normalize import normalize_ocr_markdown
from km.ingest.figures import (
    VISUAL_EMBED_SHRINK_FACTOR,
    VISUAL_FITS_FLOOR_EDGE_PX,
    image_edge_px,
    shrunk_image_png,
)
from km.ingest.gates import GateOutcome, gate_d
from km.ingest.quarantine import apply_quarantine
from km.orchestrator.core import Job, NextJob, StageContext, StageResult
from km.orchestrator.registry import register
from km.titles.search_header import DocumentHeaders, read_document_headers

if TYPE_CHECKING:  # lazy at runtime: keep this module importable without the wheel
    from tokenizers import Tokenizer

logger = logging.getLogger(__name__)

#: ⚠ ``CAPTION_MAX_TOKENS`` LEFT this module in session 75 (A8 / L2). The caption call moved
#: to :mod:`km.ingest.figure_stage`, and with it the budget: ``[ocr].figure_max_tokens``, whose
#: fallback chain is ``figure_max_tokens`` → ``caption_max_tokens`` → 512. The 512 is the code
#: FALLBACK only: the shipped km.toml value is 2048 since owner ruling R-118-36 (session 118's
#: figure-cap demonstration, tag ``cap-prereg``) — read km.toml, never this comment, for the live value.

#: Flat width of the per-figure caption fan-out (OI-102, task 11/12). Constant on purpose:
#: the km-dispatch proxy admits per ENGINE (km-ocr cap 8, with a floor for caption calls),
#: so the client asks and queues rather than computing a width of its own. Matches
#: EXTRACT_FANOUT_K's shape. Its ONE reader since plan EMBEDCAP ROW 2 is the figure stage's
#: km-ocr fan-out (``km.ingest.figure_stage``); this stage's image embeds no longer fan out
#: (serial groups of ``VISUAL_EMBED_GROUP``, owner ruling R-122-24).
CAPTION_FANOUT_K = 16

#: Max canonical-span gap between row-group slices of ONE table: exactly the
#: single "\n" _table_spans excludes. Gap 2 == distinct tables (GFM blank line
#: / page separator) — review T12-R1. See module docstring before changing.
#: Kept as a back-compat alias of the SHARED constant (km.common.tablegroups), which is
#: now the single definition — the inference moved there so extraction can share it.
_TABLE_RUN_MAX_GAP = TABLE_RUN_MAX_GAP


@dataclass(frozen=True)
class ChunkRow:
    """The chunks-row slice the embed stage needs (as inserted by Task 11)."""

    chunk_id: uuid.UUID
    seq: int
    kind: str  # 'text' | 'table' | 'visual'
    text: str
    char_start: int
    char_end: int
    image_path: str | None
    token_count: int | None
    #: OI-323 / D-IMPL-272: this chunk IS an A8 `[[GRAPHIC-DROPPED …]]` marker — a canon
    #: record of a dropped graphic. It is NOT an embedding input: `load_embed_doc` filters
    #: marker rows out of `EmbedDocInfo.chunks` and `prepare_embed` filters again (a
    #: hand-built info in a test takes the same path), so a marker row keeps
    #: `embedding IS NULL` / `embedded_at IS NULL` for the life of the row.
    graphic_dropped: bool = False


@dataclass(frozen=True)
class EmbedDocInfo:
    doc_id: uuid.UUID
    chunks: list[ChunkRow]  # seq order
    #: A8 / L2: ``documents.meta.figures[].path -> .caption`` — the DESCRIPTION half the
    #: ``figure`` stage minted and ``normalize`` copied beside the span. Since A8 this stage
    #: makes NO caption call: it READS this map. Empty for a pre-A8 document, for a document
    #: with no figure, and for every figure whose call was refused — all of which take the
    #: unchanged empty-caption placeholder fallback below.
    captions: dict[str, str] = field(default_factory=dict)


@dataclass
class EmbedPrep:
    """prepare() → commit() carrier."""

    #: chunks.embedding for every chunk EXCEPT the A8 drop markers (OI-323 / D-IMPL-272),
    #: which are filtered out at `load_embed_doc` and keep `embedding IS NULL`.
    text_vectors: list[tuple[uuid.UUID, list[float]]]
    visual: list[tuple[uuid.UUID, str, list[float]]]  # (chunk_id, caption, embedding_v)
    visual_dim: int  # D actually used (meta stamp)
    outcomes: list[GateOutcome] = field(default_factory=list)  # Gate D over all vectors
    #: OI-116 serving-window stamp: chunk_id -> wall-clock instant the text vector was
    #: produced (captured in prepare, per embed batch — NOT commit-time now(), which can
    #: lag the actual requests by >25 min on a large doc, wider than a bad window).
    text_embedded_at: dict[uuid.UUID, datetime] = field(default_factory=dict)
    #: OI-116 free observable: mean/min norm + sampled pairwise-cosine stats over the
    #: doc's text vectors, written to documents.meta.embed_stats. Recorded, NOT gated —
    #: corrupted-slot cosines fall inside the healthy band, so no threshold separates them.
    embed_stats: dict = field(default_factory=dict)
    #: OI-615 / owner ruling R-136-56: visual chunks whose crop the visual embedder refused as
    #: over its window (``EmbedInputTooLong``). ``shrunk`` = embedded from ONE
    #: ``VISUAL_EMBED_SHRINK_FACTOR`` downscale (its vector is in ``visual``); ``skipped`` = still
    #: refused after that one shrink (or undecodable, so no shrink was possible): NO vector, the
    #: chunk keeps ``embedding_v`` NULL and its caption text (still in FTS and the text arm).
    #: Each entry is ``{"chunk_id", "image_path"[, "reason"]}``; commit writes both lists to
    #: ``documents.meta.visual_embed_too_long`` and one ``ingest.visual_embed_too_long`` event.
    visual_shrunk: list[dict] = field(default_factory=list)
    visual_skipped: list[dict] = field(default_factory=list)
    #: OI-615: (chunk_id, caption) of every SKIPPED visual chunk — commit still writes its
    #: caption to ``chunks.text`` (the FTS trigger re-fires) and clears ``embedding_v``.
    visual_caption_only: list[tuple[uuid.UUID, str]] = field(default_factory=list)


#: OI-615: ``documents.meta`` key carrying the per-document over-window crop record (above).
VISUAL_TOO_LONG_META_KEY = "visual_embed_too_long"
#: OI-615: the ledger class (registry ``ingest.visual_embed_too_long``) — ONE spelling.
VISUAL_TOO_LONG_CLASS = "ingest.visual_embed_too_long"
#: OI-615 r1 MAJOR-1: the configuration-fault marker a small-image refusal carries (``outage`` owns the key).
VISUAL_SMALL_IMAGE_FAULT = "visual_embed_refuses_small_image"
#: OI-615: closed vocabulary of the skip reasons.
SKIP_TOO_LONG_AFTER_SHRINK = "too_long_after_shrink"
SKIP_UNDECODABLE = "shrink_undecodable"
#: OI-615 / D-300: the CLIENT refused the crop before sending it — its aspect ratio is over the
#: visual engine's limit (``km.common.llm._visual_precheck``). No shrink is tried (it keeps the ratio).
SKIP_ASPECT_RATIO = VISUAL_PRECHECK_ASPECT_RATIO
VISUAL_SKIP_REASONS = (SKIP_TOO_LONG_AFTER_SHRINK, SKIP_UNDECODABLE, SKIP_ASPECT_RATIO)


def compute_embed_stats(
    vectors: list[list[float]], doc_id: uuid.UUID, *, max_pairs: int = 5000
) -> dict:
    """Free per-document embedding observable (OI-116): norms + bounded pairwise cosine.

    Pure arithmetic over vectors already in memory — no model call. The pairwise-cosine
    sample is DETERMINISTIC (seeded on doc_id) and BOUNDED by ``max_pairs`` so a
    5,000-chunk doc costs ~max_pairs dot products, not O(n^2). Returned as metadata only;
    the 5,567-pair evidence shows corrupted-slot cosines land inside the healthy
    0.35-0.78 band, so any threshold here would be assumed, not measured (invariant 5).
    """
    import numpy as np

    if not vectors:
        return {}
    mat = np.asarray(vectors, dtype=float)
    norms = np.linalg.norm(mat, axis=1)
    n = len(vectors)
    unit = mat / np.where(norms == 0.0, 1.0, norms)[:, None]
    total_pairs = n * (n - 1) // 2
    rng = np.random.default_rng(doc_id.int & 0xFFFFFFFF)
    if total_pairs == 0:
        cvals = np.asarray([], dtype=float)
        n_sampled = 0
    elif total_pairs <= max_pairs:
        iu = np.triu_indices(n, k=1)
        cvals = (unit[iu[0]] * unit[iu[1]]).sum(axis=1)
        n_sampled = int(total_pairs)
    else:
        ii = rng.integers(0, n, size=max_pairs)
        jj = rng.integers(0, n, size=max_pairs)
        keep = ii != jj
        ii, jj = ii[keep], jj[keep]
        cvals = (unit[ii] * unit[jj]).sum(axis=1)
        n_sampled = int(len(cvals))

    # embed_stats is telemetry (recorded, not gated) written to documents.meta as jsonb.
    # A poisoned (NaN/Inf) embedding must not crash the stage: PostgreSQL's JSON rejects the
    # `NaN`/`Infinity` tokens Python's json.dumps emits by default, so non-finite stats are
    # stored as JSON null. The NaN quarantine (gate D) happens separately from this record.
    # `x` is a numpy scalar at every call site (ndarray.mean/min/max, np.percentile),
    # so the parameter is typed by what the body needs — float(x) — not as `float`.
    def _finite(x: SupportsFloat) -> float | None:
        f = round(float(x), 6)
        return f if math.isfinite(f) else None

    stats: dict = {
        "n_vectors": n,
        "mean_norm": _finite(norms.mean()),
        "min_norm": _finite(norms.min()),
        "max_norm": _finite(norms.max()),
        "n_pairs_sampled": n_sampled,
    }
    if n_sampled:
        stats["mean_cos"] = _finite(cvals.mean())
        stats["max_cos"] = _finite(cvals.max())
        stats["p99_cos"] = _finite(np.percentile(cvals, 99))
    return stats


def visual_dim(cfg: dict) -> int:
    """D = embeddings.visual_dim or embeddings.visual_dim_provisional (OI-8)."""
    emb = cfg.get("embeddings", {})
    return int(emb.get("visual_dim", 0) or 0) or int(emb.get("visual_dim_provisional", 1024))


def vector_literal(vector: list[float]) -> str:
    """pgvector input literal: '[v1,v2,…]'."""
    return "[" + ",".join(str(float(v)) for v in vector) + "]"


def build_embed_inputs(
    chunks: list[ChunkRow], captions: dict[uuid.UUID, str]
) -> list[tuple[uuid.UUID, str]]:
    """Text-arm embedding input per chunk, in seq order.

    text → chunk text; visual → its caption; table → chunk text, with the
    run's header row prefixed for row groups after the first (T11-R1).

    The row-group inference itself lives in :func:`km.common.tablegroups.plan_row_groups`
    — ONE implementation, shared with the dark extraction-side header injection
    (`[extraction].table_header_injection`, T4 leg). The output of this function is
    byte-identical to the pre-refactor inline state machine (pinned by
    ``tests/unit/common/test_tablegroups.py``).
    """
    ordered = sorted(chunks, key=lambda c: c.seq)
    plan = plan_row_groups(
        [RowGroupInput(c.kind, c.text, c.char_start, c.char_end) for c in ordered]
    )
    out: list[tuple[uuid.UUID, str]] = []
    for c, slot in zip(ordered, plan, strict=True):
        if c.kind == "visual":
            out.append((c.chunk_id, captions[c.chunk_id]))
        elif slot.header is not None:
            out.append((c.chunk_id, slot.header + "\n" + c.text))
        else:
            out.append((c.chunk_id, c.text))
    return out


def add_search_headers(
    headers: DocumentHeaders, inputs: list[tuple[uuid.UUID, str]], *, hard_cap: int, cfg: dict
) -> list[tuple[uuid.UUID, str]]:
    """OI-1156 (`[search_header].embedding`): the document title and section path in front of each text-arm input, a
    table run's own header row included after them. `chunks.text` is untouched. A header never costs a passage its
    vector: where header + input would pass the hard cap the input goes without one."""
    out: list[tuple[uuid.UUID, str]] = []
    for cid, body in inputs:
        text = headers.put(cid, body)
        if (
            text != body
            and len(text.encode("utf-8")) * _MAX_TOKENS_PER_BYTE + _BYTE_BOUND_SLACK > hard_cap
            and count_tokens(text, _tokenizer_for(cfg)) > hard_cap
        ):
            text = body
        out.append((cid, text))
    return out


def _hard_cap(cfg: dict) -> int:
    return int(cfg.get("chunk", {}).get("hard_cap_tokens", 8192))


def stored_embed_inputs(conn: Connection, doc_id: uuid.UUID) -> dict[uuid.UUID, str]:
    """What the stored text vectors of one document were made from: the header its own record names, or none. For a
    check that embeds stored passages again (a visual chunk's ``text`` IS its caption after the ingest)."""
    # the stage's own list: a chunk that is only a drop marker has no vector (OI-323)
    chunks = [c for c in load_embed_doc(conn, doc_id).chunks if not c.graphic_dropped]
    inputs = build_embed_inputs(chunks, _stored_captions(chunks))
    recorded = conn.execute(
        sqltext("SELECT meta->'embed_stats'->>'search_header' FROM km.documents WHERE doc_id = :d"),
        {"d": doc_id},
    ).scalar_one()
    if recorded is not None:
        cfg = load_config().toml
        headers = read_document_headers(conn, doc_id, max_width=stamp_width(recorded))
        inputs = add_search_headers(headers, inputs, hard_cap=_hard_cap(cfg), cfg=cfg)
    return dict(inputs)


def _stored_captions(chunks: list[ChunkRow]) -> dict[uuid.UUID, str]:
    return {c.chunk_id: c.text for c in chunks if c.kind == "visual"}


def _guard_token_counts(chunks: list[ChunkRow], hard_cap: int) -> None:
    over = [c for c in chunks if c.token_count is not None and c.token_count > hard_cap]
    if over:
        worst = max(over, key=lambda c: c.token_count or 0)
        raise EmbedInputTooLong(
            f"chunk {worst.chunk_id} (seq {worst.seq}) has token_count="
            f"{worst.token_count} > chunk.hard_cap_tokens={hard_cap}; the chunker's "
            "hard cap should make this unreachable (OI-9 belt-and-braces)."
        )


#: A successful tokenizer load is cached per configured path (mirrors parse._tokenizer_for).
_tokenizers: dict[str, Tokenizer] = {}


def _tokenizer_for(cfg: dict) -> Tokenizer:
    key = str(cfg.get("chunk", {}).get("tokenizer_path", ""))
    tok = _tokenizers.get(key)
    if tok is None:
        tok = get_tokenizer(cfg)  # ConfigError (with fetch instructions) when absent
        _tokenizers[key] = tok
    return tok


#: Cheap UTF-8-byte upper bound used to pre-select tokenization candidates:
#: `tokens <= bytes * _MAX_TOKENS_PER_BYTE + _BYTE_BOUND_SLACK`. This bound must only ever
#: OVER-estimate — under-estimating skips the guard on a real overflow, which is precisely
#: the silent degradation the guard exists to close.
#:
#: This shipped first as `bytes + 16`, justified by "every BGE-M3 piece consumes at least one
#: input byte". **That is false** (review 2026-07-26): BGE-M3's sentencepiece `Precompiled`
#: normalizer applies NFKC compatibility expansion, so a single character can explode into
#: several tokens — e.g. U+FDFA and U+33AF give ~1.33 tokens/byte, and a constructed
#: 6,000-byte input of U+FDFA counts 8,002 tokens, sailing under a bytes+16 bound at
#: hard_cap=8000. Exhaustive per-codepoint measurement over every assigned Unicode codepoint
#: against models/bge-m3-tokenizer.json puts the worst repeated-character ratio at **1.677
#: tokens/byte** (U+331A SQUARE KURUZEIRO, 3 bytes → 5 tokens); mixed strings measure lower,
#: since merges only reduce the count. 3 is deliberate headroom over that measured 1.677 —
#: cheap, because the only cost of over-selecting is tokenizing a string we already hold.
#: Inputs under the bound cannot exceed the cap, so they are not tokenized — which also keeps
#: the tokenizer artifact off the hot path for small corpora.
_MAX_TOKENS_PER_BYTE = 3
_BYTE_BOUND_SLACK = 16


def _guard_enriched_inputs(
    chunks: list[ChunkRow], inputs: list[tuple[uuid.UUID, str]], hard_cap: int, cfg: dict
) -> None:
    """Guard the strings this stage ACTUALLY posts, not the stored `chunks.token_count`.

    ``_guard_token_counts`` above checks the persisted count of ``chunks.text``.
    ``build_embed_inputs`` then prepends a table run's header row to row groups 2+ and
    substitutes captions for visual chunks, so the posted string can be materially longer
    than the value that was guarded — worst live enriched delta **+1,450 tokens** (retune
    brief §8 row 3). Re-count with the same ``count_tokens`` helper the chunker uses; do
    not subtract a margin from the cap, which is unworkable at that delta.
    """
    candidates = [
        (cid, s)
        for cid, s in inputs
        if len(s.encode("utf-8")) * _MAX_TOKENS_PER_BYTE + _BYTE_BOUND_SLACK > hard_cap
    ]
    if not candidates:
        return
    tokenizer = _tokenizer_for(cfg)
    by_id = {c.chunk_id: c for c in chunks}
    over = [(cid, n) for cid, s in candidates if (n := count_tokens(s, tokenizer)) > hard_cap]
    if not over:
        return
    cid, n = max(over, key=lambda t: t[1])
    row = by_id.get(cid)
    seq = "?" if row is None else row.seq
    stored = "?" if row is None else row.token_count
    raise EmbedInputTooLong(
        f"chunk {cid} (seq {seq}): the enriched embed input is {n} tokens > "
        f"chunk.hard_cap_tokens={hard_cap} (stored chunks.token_count={stored}). "
        "build_embed_inputs prepends a table run's header row (T11-R1) / substitutes a "
        "caption, so the posted string is longer than the guarded stored count."
    )


def _accepts_on_slice(fn: object) -> bool:
    """Does this client's ``embed_texts`` take the OI-139 ``on_slice`` callback?

    Pass-only-when-supported, mirroring the ``read_timeout_s`` discipline above: the real
    ``LLMClient`` always accepts it (pinned by
    ``tests/unit/test_embed_stage.py::test_real_client_accepts_on_slice``, which is what
    keeps this probe from silently degrading), while older test/eval client shims may not.
    """
    try:
        params = inspect.signature(fn).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):  # pragma: no cover — exotic callables only
        return False
    return "on_slice" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def prepare_embed(
    info: EmbedDocInfo,
    ctx: StageContext,
    *,
    headers: DocumentHeaders | None = None,
    text_only: bool = False,
) -> EmbedPrep:
    """Prepare-side work: ALL LLM calls, heartbeats between units, NO DB writes.

    Both arms are SERIAL on the calling thread (owner ruling R-122-24, plan EMBEDCAP): the image
    embeds go as one multi-image request per ``VISUAL_EMBED_GROUP`` figures, the texts as one
    request per outer batch, each followed by a heartbeat. Admission is the dispatcher's
    (one request in flight per ingestion embed engine).

    ``headers`` (OI-1156): the search header of this document's passages; None = plain passages. ``text_only``: the text
    vectors alone, over the stored passages and captions; no image is embedded."""
    cfg = ctx.config.toml
    hard_cap = _hard_cap(cfg)
    # OI-323 / D-IMPL-272: drop-marker chunks are not embedding inputs. Filtered HERE, before
    # anything reads the list — in particular BEFORE `plan_row_groups` (review M5): the pinned
    # order is filter-then-plan, so this stage's header-injection plane sees the same chunk
    # list `extract`'s copy does (`extract_eligible AND retrievable`, which no marker
    # satisfies). `load_embed_doc` filters at the SQL level too; this is the same predicate
    # applied to a hand-built `EmbedDocInfo`.
    chunks = [c for c in info.chunks if not c.graphic_dropped]
    _guard_token_counts(chunks, hard_cap)
    dim = visual_dim(cfg)
    # [embed].llm_read_timeout_s: raise the per-request read timeout above llm.py's 120 s
    # DEFAULT for embed-stage model calls (text batches, figure captions, image embeds) —
    # the 120 s default was breached under two-Spark contention (walk incident 2026-07-22).
    # Pass-only-when-configured (mirrors ocr.py) so stub LLMs without the kwarg stay unaffected.
    _rt = cfg.get("embed", {}).get("llm_read_timeout_s")
    llm_kwargs: dict = {"read_timeout_s": float(_rt)} if _rt is not None else {}
    # Plan EMBEDCAP ROW 1 part A (R-122-23/24/38): the text arm's OUTER batch is the client's
    # request payload — `embed_batch` (the request size in sequences, sentinels included) minus
    # the sentinel copies a production request carries (0 since R-122-38; 2 with
    # `[embeddings].integrity_sentinels` on) — computed by the SAME helper the client slices
    # with, so one outer batch is exactly one HTTP request.
    batch_size = embed_request_payload(
        configured_embed_batch(ctx.config), embed_text_sentinels(ctx.config)
    )

    # --- visual chunks: caption (km-ocr) + image embedding (km-embed-visual-
    #     {ingestion|retrieval}, phase-resolved by the client; ingestion here) ---
    visuals = [] if text_only else [c for c in chunks if c.kind == "visual"]
    n_visuals = len(visuals)
    captions: dict[uuid.UUID, str] = _stored_captions(chunks) if text_only else {}
    visual_vecs: list[tuple[uuid.UUID, list[float]]] = []

    def _stored_caption(c: ChunkRow) -> tuple[Path, str]:
        """The figure crop's path + its STORED caption. Calling thread only (it logs).

        A8 / L2: the km-ocr caption call has MOVED to the ``figure`` stage, which runs before
        normalize so its transcription half can become canonical text. Net km-ocr call count is
        unchanged — the calls moved stage, they did not multiply — and this stage loses its
        second model client entirely. What it reads instead is
        ``documents.meta.figures[].caption``, the description half, written by ``normalize``.
        ``_SET_VISUAL_SQL`` is untouched (``chunks.text = caption``, the FTS trigger re-fires,
        the B1 text-arm safety net intact).
        """
        if not c.image_path:
            raise ValueError(
                f"visual chunk {c.chunk_id} (seq {c.seq}) has no image_path — the "
                "chunker guarantees one (a phantom placeholder downgrades to text)"
            )
        image = Path(ctx.derived_dir) / c.image_path
        caption = normalize_ocr_markdown(info.captions.get(c.image_path, "") or "").strip()
        if not caption:
            # UNCHANGED fallback, restated for the read-from-meta path: chunks.text is NOT NULL
            # and the caption is the text-arm input, so an absent/refused/empty description
            # keeps the placeholder text rather than storing nothing. On a re-run the
            # "placeholder" is the previous run's caption (chunks.text was overwritten) —
            # harmless, still the figure's own description.
            logger.warning(
                "no stored caption for visual chunk %s (%s): keeping placeholder text",
                c.chunk_id,
                c.image_path,
            )
            caption = c.text
        return image, caption

    # Plan EMBEDCAP ROW 2 branch M (owner rulings R-122-23/24): the image embeds go in GROUPS of
    # VISUAL_EMBED_GROUP (the visual serve's --max-num-seqs) as ONE multi-image request each,
    # SERIALLY on the calling thread — one request in flight, never the old k = 16 fan-out
    # (x 2 embed workers = up to 32 in flight, the flood R-122-24 names). A heartbeat after every
    # group; CAPTION_FANOUT_K stays for its other reader (the figure stage's km-ocr fan-out).
    shrunk: list[dict] = []
    skipped: list[dict] = []

    def _config_fault(
        c: ChunkRow, refusal: EmbedInputTooLong, edge_px: int, which: str
    ) -> NoReturn:
        """OI-615 r1 MAJOR-1: a 400 for a crop at/below ``VISUAL_FITS_FLOOR_EDGE_PX`` cannot be a size
        fault (``km.ingest.figures``: <= 361 vision tokens vs a 16,384 window) — it is a configuration
        fault of ours (R-122-21/29, R-131-1). RAISE the refusal (the pre-OI-615 loud path: the job is
        CHARGED and fails) marked with the fault, so ``EmbedHandler.prepare`` opens ONE
        ``orchestrator.config:visual_embed_refuses_small_image`` alert. Never a skip."""
        refusal.config_fault = VISUAL_SMALL_IMAGE_FAULT
        refusal.config_facts = {
            "doc_id": str(info.doc_id),
            "chunk_id": str(c.chunk_id),
            "image_path": c.image_path,
            "image": which,
            "edge_px": edge_px,
            "floor_edge_px": VISUAL_FITS_FLOOR_EDGE_PX,
        }
        logger.error(
            "embed doc=%s: visual chunk %s (%s) refused at %d px (%s image) <= the %d px floor that "
            "provably fits the window — a CONFIGURATION fault, not an image fault: failing the job",
            info.doc_id,
            c.chunk_id,
            c.image_path,
            edge_px,
            which,
            VISUAL_FITS_FLOOR_EDGE_PX,
        )
        raise refusal

    def _shrink_and_retry(
        c: ChunkRow, image: Path, refusal: EmbedInputTooLong
    ) -> list[float] | None:
        """OI-615 / R-136-56: the crop was refused as over the window — shrink ONCE and retry.

        Bounded: exactly ONE extra visual call per refused crop (the shrunk retry; none when the
        crop cannot be decoded or is at/below the fits floor), serial on the calling thread like
        every other request here (R-122-24, one in flight). Still refused after the shrink, or
        undecodable: returns None — the crop is SKIPPED (no vector) and recorded. A refusal of an
        image at/below ``VISUAL_FITS_FLOOR_EDGE_PX`` (the original or the shrunk one) RAISES as a
        configuration fault (r1 MAJOR-1). The shrunk PNG lives only for its request.

        OI-615 / D-300: a refusal the CLIENT pre-checked (``precheck_reason`` set — an aspect ratio
        over the engine's limit, nothing was sent) is SKIPPED at once with that reason: no shrink
        (it keeps the ratio, so the retry is futile) and never a configuration fault (the serve
        never saw the image)."""
        entry = {"chunk_id": str(c.chunk_id), "image_path": c.image_path}
        if refusal.precheck_reason == VISUAL_PRECHECK_ASPECT_RATIO:
            logger.warning(
                "embed doc=%s: visual chunk %s (%s) refused client-side before sending (%s) — "
                "skipping its image vector without a shrink; its caption text stays searchable",
                info.doc_id,
                c.chunk_id,
                c.image_path,
                refusal,
            )
            skipped.append({**entry, "reason": SKIP_ASPECT_RATIO})
            return None
        edge = image_edge_px(image)
        if edge is None:
            logger.warning(
                "embed doc=%s: visual chunk %s (%s) refused (%s) and undecodable — skipping its "
                "image vector",
                info.doc_id,
                c.chunk_id,
                c.image_path,
                refusal,
            )
            skipped.append({**entry, "reason": SKIP_UNDECODABLE})
            return None
        if edge <= VISUAL_FITS_FLOOR_EDGE_PX:
            _config_fault(c, refusal, edge, "original")
        logger.warning(
            "embed doc=%s: visual chunk %s (%s, %d px) over the embedder's window (%s) — shrinking "
            "once (x%s per edge) and retrying",
            info.doc_id,
            c.chunk_id,
            c.image_path,
            edge,
            refusal,
            VISUAL_EMBED_SHRINK_FACTOR,
        )
        png = shrunk_image_png(image)
        if png is None:
            skipped.append({**entry, "reason": SKIP_UNDECODABLE})
            return None
        shrunk_edge = max(1, int(edge * VISUAL_EMBED_SHRINK_FACTOR))
        with tempfile.TemporaryDirectory(prefix="km-embed-shrink-") as td:
            small = Path(td) / f"{image.stem}-shrunk.png"
            small.write_bytes(png)
            try:
                vec = ctx.llm.embed_visual_images([small], dimensions=dim, **llm_kwargs)[0]
            except EmbedInputTooLong as exc:
                # D-300: the shrink's rounding can push a near-limit ratio over it — the client then
                # refuses the shrunk copy unsent: recorded with that reason, never a config fault.
                aspect = exc.precheck_reason == VISUAL_PRECHECK_ASPECT_RATIO
                if not aspect and shrunk_edge <= VISUAL_FITS_FLOOR_EDGE_PX:
                    _config_fault(c, exc, shrunk_edge, "shrunk")
                logger.warning(
                    "embed doc=%s: visual chunk %s (%s) still over the window after one shrink "
                    "(%d px; %s) — skipping its image vector; its caption text stays searchable",
                    info.doc_id,
                    c.chunk_id,
                    c.image_path,
                    shrunk_edge,
                    exc,
                )
                skipped.append(
                    {**entry, "reason": SKIP_ASPECT_RATIO if aspect else SKIP_TOO_LONG_AFTER_SHRINK}
                )
                return None
            finally:
                ctx.heartbeat()
        shrunk.append(entry)
        return vec

    def _embed_single(c: ChunkRow, image: Path) -> list[float] | None:
        """One crop alone, with the OI-615 shrink-once on refusal. ONLY ``EmbedInputTooLong`` is
        caught: a transport error, an admission error or any other HTTP status propagates and
        fails the job exactly as before (the engine-outage path, R-122-8/9, never an image fault)."""
        try:
            return ctx.llm.embed_visual_images([image], dimensions=dim, **llm_kwargs)[0]
        except EmbedInputTooLong as exc:
            return _shrink_and_retry(c, image, exc)

    vi = 0
    for g0 in range(0, n_visuals, VISUAL_EMBED_GROUP):
        group = visuals[g0 : g0 + VISUAL_EMBED_GROUP]
        staged = [_stored_caption(c) for c in group]
        vecs: list[list[float] | None]
        try:
            vecs = list(
                ctx.llm.embed_visual_images(
                    [image for image, _ in staged], dimensions=dim, **llm_kwargs
                )
            )
        except EmbedInputTooLong as exc:
            # OI-615: a crop of this group was refused. A 1-image group's call WAS that crop's
            # single call, so it goes straight to the shrink. A larger group is re-sent ONE image at
            # a time (serial), so every refused crop is named and the rest embed. COST on the real
            # client (r1 MAJOR-2, tests/unit/test_embed_visual_too_long_real_client.py): the client's
            # own isolate already sent singles up to the bad crop and returns NO partial vectors, so
            # a refused group of n costs 1 group body + up to n isolate singles + n re-send singles
            # + 1 shrunk retry per refused crop — bounded by 1 + 8 + 8 + 8 = 25 bodies per group.
            if len(group) == 1:
                vecs = [_shrink_and_retry(group[0], staged[0][0], exc)]
            else:
                vecs = []
                for c, (image, _) in zip(group, staged, strict=True):
                    vecs.append(_embed_single(c, image))
                    ctx.heartbeat()
        for c, (_, caption), vec in zip(group, staged, vecs, strict=True):
            captions[c.chunk_id] = caption
            if vec is not None:
                visual_vecs.append((c.chunk_id, vec))
        vi += len(group)
        ctx.heartbeat()
        # OI-54 progress leg: one group is a multi-second model round trip; without this a
        # doc heavy in figures is silent for its whole visual-arm duration. "processed", with the
        # OI-615 skips counted separately (r1 MINOR-1): a skipped crop has no image vector.
        logger.info(
            "embed doc=%s: visual %d/%d processed, %d skipped (group of %d, chunks=%s..%s)",
            info.doc_id,
            vi,
            n_visuals,
            len(skipped),
            len(group),
            group[0].chunk_id,
            group[-1].chunk_id,
        )

    # --- text arm for every non-marker chunk (captions included — B1 safety net;
    #     A8 drop markers were filtered out above, OI-323) ---
    inputs = build_embed_inputs(chunks, captions)
    if headers is not None:
        inputs = add_search_headers(headers, inputs, hard_cap=hard_cap, cfg=cfg)
    # Guard the ENRICHED strings, not the stored counts: the header prefix / caption
    # substitution above happens AFTER _guard_token_counts (brief §8 row 3). Runs before
    # the text arm's first request, so an over-window input never reaches the endpoint.
    _guard_enriched_inputs(chunks, inputs, hard_cap, cfg)
    n_batches = -(-len(inputs) // batch_size) if inputs else 0  # ceil div, 0 chunks -> 0
    text_vecs: list[tuple[uuid.UUID, list[float]]] = []
    text_embedded_at: dict[uuid.UUID, datetime] = {}
    # OI-139: the client used to slice each outer batch AGAIN (slice_size = embed_batch - 2
    # while the OI-116 integrity check was on), so the tick after each outer batch below left a
    # no-heartbeat window spanning BOTH slices — measured worst 3,612 s against the
    # H < 0.5 x [orchestrator].stale_running_timeout_s (7200) rule. Since plan EMBEDCAP ROW 1
    # the outer batch IS the client slice (one request per outer batch, `batch_size` above),
    # so that window is closed by construction; `on_slice` stays as the belt for a caller
    # whose batch the client would still split. It runs on the CALLING thread: this loop is
    # strictly serial, so the 2/0 QueuePool premise (no heartbeat from a worker thread) holds.
    text_llm_kwargs = dict(llm_kwargs)
    if _accepts_on_slice(ctx.llm.embed_texts):
        text_llm_kwargs["on_slice"] = ctx.heartbeat
    for bi, start in enumerate(range(0, len(inputs), batch_size), start=1):
        batch = inputs[start : start + batch_size]
        vectors = ctx.llm.embed_texts([t for _, t in batch], **text_llm_kwargs)
        # OI-116: capture the wall-clock instant THIS batch's vectors were produced, in
        # prepare — the forensic join Layer 2 exists for must not be off by the (up to
        # ~25 min) gap between the request and the stage commit.
        ts = datetime.now(UTC)
        for (cid, _), vec in zip(batch, vectors, strict=True):
            text_vecs.append((cid, vec))
            text_embedded_at[cid] = ts
        ctx.heartbeat()
        # OI-54 progress leg: this is the exact loop that stayed silent for the
        # ~25-minute embed run OI-54 was filed from (372/372 text vectors, 0 log
        # lines) — one INFO line per batch makes forward motion visible mid-job.
        logger.info(
            "embed doc=%s: text batch %d/%d done (%d chunks)",
            info.doc_id,
            bi,
            n_batches,
            len(batch),
        )

    visual_by_id = dict(visual_vecs)
    stats_max_pairs = int(cfg.get("embeddings", {}).get("stats_max_pairs", 5000))
    embed_stats = compute_embed_stats(
        [vec for _, vec in text_vecs], info.doc_id, max_pairs=stats_max_pairs
    )
    if headers is not None and embed_stats:
        # which header made these vectors; the record is replaced whole on every embed, so it is never stale
        embed_stats["search_header"] = stamp(headers.max_width)
    skipped_ids = {e["chunk_id"] for e in skipped}
    return EmbedPrep(
        text_vectors=text_vecs,
        visual=[
            (c.chunk_id, captions[c.chunk_id], visual_by_id[c.chunk_id])
            for c in visuals
            if c.chunk_id in visual_by_id
        ],
        visual_dim=dim,
        outcomes=gate_d(text_vecs + visual_vecs),
        text_embedded_at=text_embedded_at,
        embed_stats=embed_stats,
        visual_shrunk=shrunk,
        visual_skipped=skipped,
        visual_caption_only=[
            (c.chunk_id, captions[c.chunk_id]) for c in visuals if str(c.chunk_id) in skipped_ids
        ],
    )


def load_embed_doc(conn: Connection, doc_id: uuid.UUID) -> EmbedDocInfo:
    """Read the doc's chunks in seq order (prepare phase; no writes)."""
    rows = (
        conn.execute(
            sqltext(
                "SELECT chunk_id, seq, kind, text, char_start, char_end, image_path,"
                " token_count, graphic_dropped FROM km.chunks WHERE doc_id = :d ORDER BY seq"
            ),
            {"d": doc_id},
        )
        .mappings()
        .all()
    )
    figures = conn.execute(
        sqltext(
            "SELECT COALESCE(meta->'figures', '[]'::jsonb) AS figures"
            " FROM km.documents WHERE doc_id = :d"  # documents_pkey
        ),
        {"d": doc_id},
    ).scalar_one()
    captions = {
        str(f["path"]): str(f.get("caption") or "")
        for f in (figures or [])
        if isinstance(f, dict) and f.get("path")
    }
    return EmbedDocInfo(
        doc_id=doc_id,
        captions=captions,
        chunks=[
            ChunkRow(
                chunk_id=r["chunk_id"],
                seq=r["seq"],
                kind=str(r["kind"]),
                text=r["text"],
                char_start=r["char_start"],
                char_end=r["char_end"],
                image_path=r["image_path"],
                token_count=r["token_count"],
                graphic_dropped=bool(r["graphic_dropped"]),
            )
            # OI-323 / D-IMPL-272: a drop marker never reaches the text arm — not the
            # row-group plan, not a batch, not `embed_stats`. Filtered at the load so every
            # reader of `EmbedDocInfo.chunks` (guards, plan, batches, commit) agrees.
            for r in rows
            if not r["graphic_dropped"]
        ],
    )


_SET_EMBEDDING_SQL = sqltext(
    "UPDATE km.chunks SET embedding = CAST(:v AS vector), embedded_at = :ts WHERE chunk_id = :id"
)

_SET_VISUAL_SQL = sqltext(
    "UPDATE km.chunks SET text = :caption, embedding_v = CAST(:v AS vector) WHERE chunk_id = :id"
)

#: OI-116: record the per-document embedding observable (norms + sampled pairwise cosine).
#: Metadata only — NOT a gate (no measured separating threshold exists).
_SET_EMBED_STATS_SQL = sqltext(
    "UPDATE km.documents SET meta = jsonb_set(meta, '{embed_stats}', CAST(:stats AS jsonb))"
    " WHERE doc_id = :d"
)

#: OI-615: a SKIPPED visual chunk (no image vector) still gets its caption as ``chunks.text``
#: (the FTS trigger re-fires; the caption is also its text-arm input) and NO ``embedding_v`` —
#: cleared explicitly so a re-run never leaves an earlier run's vector beside a skip record.
_SET_CAPTION_ONLY_SQL = sqltext(
    "UPDATE km.chunks SET text = :caption, embedding_v = NULL WHERE chunk_id = :id"
)

#: OI-615: the per-document over-window crop record, replaced whole on every run (idempotent),
#: and removed on a run of a visual-bearing document that had none (no stale record).
_SET_VISUAL_TOO_LONG_SQL = sqltext(
    "UPDATE km.documents SET meta = jsonb_set(meta, '{visual_embed_too_long}',"
    " CAST(:rec AS jsonb)) WHERE doc_id = :d"
)
_CLEAR_VISUAL_TOO_LONG_SQL = sqltext(
    "UPDATE km.documents SET meta = meta - 'visual_embed_too_long'"
    " WHERE doc_id = :d AND meta ? 'visual_embed_too_long'"
)

_STAMP_VISUAL_DIM_SQL = sqltext(
    "UPDATE km.documents SET meta = jsonb_set(meta, '{visual_dim_used}',"
    " to_jsonb(CAST(:dim AS int))) WHERE doc_id = :d"
)

#: Guarded flip (pinned): only a doc still 'processing' activates — never
#: un-quarantine / un-supersede / un-reject from a straggler embed job.
_ACTIVATE_SQL = sqltext(
    "UPDATE km.documents SET status = 'active' WHERE doc_id = :d AND status = 'processing'"
)


def visual_too_long_record(prep: EmbedPrep) -> dict | None:
    """The ``documents.meta.visual_embed_too_long`` value for this run, or None when no crop was
    refused. Counts + chunk ids (owner ruling R-136-56); ``shrink_factor`` is the one step taken."""
    if not prep.visual_shrunk and not prep.visual_skipped:
        return None
    reasons: dict[str, int] = {}
    for e in prep.visual_skipped:
        reasons[e["reason"]] = reasons.get(e["reason"], 0) + 1
    return {
        "shrink_factor": VISUAL_EMBED_SHRINK_FACTOR,
        "shrunk_n": len(prep.visual_shrunk),
        "shrunk": list(prep.visual_shrunk),
        "skipped_n": len(prep.visual_skipped),
        "skipped": list(prep.visual_skipped),
        "skip_reasons": reasons,
    }


def _record_visual_too_long(conn: Connection, doc_id: uuid.UUID, prep: EmbedPrep) -> None:
    """OI-615 / R-136-56: write the skipped chunks' caption-only rows, the meta record and ONE
    throttled ledger event — all inside the stage transaction (a rolled-back commit embedded
    nothing, so it leaves no record either: the ``conn=`` mode)."""
    if prep.visual_caption_only:
        conn.execute(
            _SET_CAPTION_ONLY_SQL,
            [{"id": cid, "caption": caption} for cid, caption in prep.visual_caption_only],
        )
    rec = visual_too_long_record(prep)
    if rec is None:
        if prep.visual:
            conn.execute(_CLEAR_VISUAL_TOO_LONG_SQL, {"d": doc_id})
        return
    conn.execute(_SET_VISUAL_TOO_LONG_SQL, {"d": doc_id, "rec": json.dumps(rec)})
    record.record(
        VISUAL_TOO_LONG_CLASS,
        # A skip loses an image vector (WARN); a shrink-only document lost nothing searchable —
        # its vectors came from a downscaled crop — so it is recorded at `info`.
        severity="warn" if rec["skipped_n"] else "info",
        subject_type="document",
        subject_id=str(doc_id),
        detail={
            "shrunk_n": rec["shrunk_n"],
            "skipped_n": rec["skipped_n"],
            "skip_reasons": rec["skip_reasons"],
            "skipped_chunk_ids": [e["chunk_id"] for e in prep.visual_skipped],
            "shrink_factor": rec["shrink_factor"],
        },
        conn=conn,
    )


#: OI-615 r1 MAJOR-1: per-process throttle of the closer's alert-stream read (mirrors the R-131-1 closer,
#: ``km.orchestrator.core._config_clearer``): a healthy embed stream pays at most one read per window.
_VISUAL_CONFIG_OK_CHECKED: list[float] = []
_VISUAL_CONFIG_OK_RECHECK_S = 60.0


def _open_visual_config_alert(engine: Engine, job: Job, exc: EmbedInputTooLong) -> None:
    """Open ``orchestrator.config:visual_embed_refuses_small_image`` (never raises; one row per open key)."""
    from km.orchestrator import outage

    key = outage.config_key(VISUAL_SMALL_IMAGE_FAULT)
    if key is None:  # pragma: no cover — the fault is registered in outage.ALERT_ONLY_CONFIG_FAULTS
        return
    facts = dict(exc.config_facts or {})
    facts.update({"job_id": job.job_id, "stage": job.stage})
    outage.write_outage_alert(engine, key, facts)
    _VISUAL_CONFIG_OK_CHECKED.clear()  # the next success re-reads at once


def _clear_visual_config_alert(engine: Engine, job: Job) -> None:
    """Close the key once an image call succeeded (throttled; never raises, never fails the job)."""
    import time

    from km.orchestrator import outage

    now = time.monotonic()
    if (
        _VISUAL_CONFIG_OK_CHECKED
        and now - _VISUAL_CONFIG_OK_CHECKED[0] < _VISUAL_CONFIG_OK_RECHECK_S
    ):
        return
    key = outage.config_key(VISUAL_SMALL_IMAGE_FAULT)
    if key is None:  # pragma: no cover
        return
    cleared = outage.clear_config_alert(
        engine,
        key,
        {
            "job_id": job.job_id,
            "doc_id": str(job.doc_id) if job.doc_id else None,
            "stage": job.stage,
        },
    )
    if cleared is False:
        _VISUAL_CONFIG_OK_CHECKED[:] = [now]


#: Job payload key: make a finished document's TEXT vectors again (its search header changed: `km titles repick`). No
#: image is embedded, nothing is handed on to extraction, and the document's status stays as it is.
TEXT_VECTORS_ONLY = "text_vectors_only"


def _index_sound(ctx: StageContext) -> None:
    """Tell the job's ``DispatchContext`` that index and configuration agree, so R-131-1's closer clears an open
    mixed-index alert (throttled there). A context without a job-bound client is a no-op. Never raises."""
    config_ok = getattr(getattr(ctx.llm, "dispatch_ctx", None), "config_ok", None)
    if callable(config_ok):
        config_ok(MIXED_INDEX_FAULT)


@register("embed")
class EmbedHandler:
    """Two-phase stage handler for `embed` (pinned StageHandler contract)."""

    def prepare(self, job: Job, ctx: StageContext) -> EmbedPrep:
        from km.common.db import get_engine  # short read connection (prepare phase)

        if job.doc_id is None:
            # `Job.doc_id` is nullable for doc-less stages (sweeps); embed is doc-scoped
            # and every enqueue carries one. A NULL here is a corrupt queue row — fail
            # loud rather than read/quarantine a NULL doc.
            raise ValueError(f"embed job {job.job_id} has no doc_id")
        engine = get_engine()
        levers = read_levers(ctx.config.toml)
        with engine.connect() as conn:
            refuse_mixed_index(conn, levers, job.doc_id)  # OI-1156: before any model call
            info = load_embed_doc(conn, job.doc_id)
            headers = (
                read_document_headers(conn, job.doc_id, max_width=levers.max_width)
                if index_stamp(levers) is not None
                else None
            )
        _index_sound(ctx)
        try:
            prep = prepare_embed(
                info, ctx, headers=headers, text_only=bool(job.payload.get(TEXT_VECTORS_ONLY))
            )
        except EmbedInputTooLong as exc:
            # OI-615 r1 MAJOR-1: a refusal marked as the small-image configuration fault opens ONE
            # admin alert (own transaction, so it survives the job failure), then fails the job.
            if exc.config_fault == VISUAL_SMALL_IMAGE_FAULT:
                _open_visual_config_alert(engine, job, exc)
            raise
        if prep.visual:
            _clear_visual_config_alert(engine, job)
        return prep

    def commit(self, conn: Connection, job: Job, ctx: StageContext, prep: EmbedPrep) -> StageResult:
        if job.doc_id is None:  # doc-scoped stage; see prepare()
            raise ValueError(f"embed job {job.job_id} has no doc_id")
        # OI-1156: read again where it is written (prepare can be many minutes old)
        refuse_mixed_index(conn, read_levers(ctx.config.toml), job.doc_id)
        # pgvector REJECTS non-finite components ("NaN not allowed in vector"),
        # so a nan-flagged vector is unwritable by construction: skip it at
        # write (its chunk keeps embedding NULL) while the doc quarantines
        # below. Zero-norm vectors ARE storable and are written. (Deliberate
        # reading of the plan's "Gate D over all written vectors" — owed to the
        # Task-15 D-IMPL gate-norms entry.)
        unwritable = {
            o.detail.get("chunk_id")
            for o in prep.outcomes
            if not o.passed and o.detail.get("reason") == "nan"
        }
        text_params = [
            {"id": cid, "v": vector_literal(vec), "ts": prep.text_embedded_at.get(cid)}
            for cid, vec in prep.text_vectors
            if str(cid) not in unwritable
        ]
        if text_params:
            conn.execute(_SET_EMBEDDING_SQL, text_params)
        if prep.embed_stats:
            conn.execute(
                _SET_EMBED_STATS_SQL,
                {"d": job.doc_id, "stats": json.dumps(prep.embed_stats)},
            )
        visual_params = [
            {"id": cid, "caption": caption, "v": vector_literal(vec)}
            for cid, caption, vec in prep.visual
            if str(cid) not in unwritable
        ]
        if visual_params:
            conn.execute(_SET_VISUAL_SQL, visual_params)
        # Stamped only when the doc HOLDS embedding_v vectors (migration 0002's sweep reads it). OI-615 r1
        # MINOR-2: a document whose EVERY visual chunk was skipped holds none, so it gets no stamp — an
        # absent stamp means "no image vector written", never "no visual chunks" (see visual_embed_too_long).
        if prep.visual:
            conn.execute(_STAMP_VISUAL_DIM_SQL, {"d": job.doc_id, "dim": prep.visual_dim})
        _record_visual_too_long(conn, job.doc_id, prep)
        failed = [o for o in prep.outcomes if not o.passed]
        if failed:
            for outcome in failed:
                apply_quarantine(conn, job.doc_id, outcome)
            return StageResult(reason_code=failed[-1].code)
        if job.payload.get(TEXT_VECTORS_ONLY):
            return StageResult()
        conn.execute(_ACTIVATE_SQL, {"d": job.doc_id})
        # Wave 4: hand the activated doc to the claim layer (extract → resolve →
        # relate → contradict). Extract re-checks eligibility and no-ops on docs
        # with zero claim-eligible chunks.
        return StageResult(next_jobs=[NextJob("extract", doc_id=job.doc_id)])
