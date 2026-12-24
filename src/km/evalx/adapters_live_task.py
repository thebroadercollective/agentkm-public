"""Live task-suite eval adapter (Wave 5, Task 15, D-IMPL-31).

Registered as ``("task","live")`` (in :mod:`km.evalx.runner`, per the wave
plan) — the natural home is :mod:`km.evalx.adapters` alongside the other live
factories; the runner-side registration is the plan-pinned interface (concern
noted in the wave report). The adapter drives the REAL synthesis stack:
``km.retrieval.ask.run_ask`` (router → point ∪ synthesis → composer → server
post-checks → persisted answer), so the km-eval fact-coverage / provenance
numbers measure what actually ships (measured == deployed), not a
re-implementation.

Predictions are made against ``KM_DATABASE_URL`` — for the Wave-5 task eval
that is the ingested ``km_e2e`` corpus (54 docs / 258 chunks / 502 claims /
105 entities at pin time). ``run_ask`` writes an ``answers`` row + trace per
question (inherent to using the real ask flow); the eval user is ``'eval'``.

Scoring rubric (:mod:`km.evalx.scoring.task`):

- ``fact_score`` — fraction of the gold ``expected_facts`` regexes matching the
  answer text;
- ``provenance_score`` — |required ∩ cited| / |required| over gold-doc paths;
  ``cited_docs`` here is the set of gold-doc paths of the answer's cited chunk
  blocks that **resolve to an exact raw span** (NFR-5 provenance invariant,
  verified deterministically via :mod:`km.common.spanmap`). A cited chunk whose
  canonical span does NOT resolve to a raw span is a provenance violation and is
  EXCLUDED from ``cited_docs`` (fail-loud, listed in :attr:`LiveTaskAdapter.audits`).

Live adapters (``info.kind == "live"``) are handed gold-stripped items by the
runner (:func:`km.evalx.adapters.strip_gold`, gate finding G19): the task item
keeps ``question``/``language``/``kind``; ``gold_answer``/``expected_facts``/
``required_citation_docs``/``required_tensions`` are blanked — none leak.

**Tension surfacing (known limitation this wave).** ``surfaced_tensions`` is
empty: a tension is answer-visible only at ``visibility='user'``, and promotion
is a human/admin action (Task 14/16) not yet run against ``km_e2e`` at task-eval
time; the engine tension row also carries no worldspec ``anomaly_id`` backref
(no such column). So contradiction/synthesis questions with ``required_tensions``
score ``tension_score = 0`` — but ``tension_score`` is NOT gated (``[gates]`` has
only ``task_fact_score_min`` / ``task_provenance_min``); it is reported for
information. Scaffolding is likewise gated OFF on synthetic (Global 5), so
scaffolding questions run without scaffold injection.

**Gate re-pin (Wave-1/4 rule).** :func:`task_gate_floor` computes the provisional
``[gates]`` task floor from a LIVE ``SuiteReport`` as ``measured_macro −
TASK_GATE_MARGIN`` (~0.05, floored to two decimals — the same measured-minus-margin
convention the retrieval gates use), and raises
:class:`km.evalx.report.StubGateError` for a non-live adapter — stub numbers must
never pin FR-E2 gates.

Locality (NFR-1): every model call goes through ``km.common.llm.LLMClient`` →
LiteLLM (``km-generate`` / phase-resolved ``km-embed-text-{ingestion|retrieval}``
inside ``run_ask``); no direct vLLM.
"""

from __future__ import annotations

import logging
import math
import os
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.evalx import adapters_live_retrieval as _live_retrieval
from km.evalx.adapters import TaskAnswer
from km.evalx.adapters_live_claims import _NoCacheLLM
from km.evalx.adapters_live_retrieval import discover_derived_root, gold_doc_for
from km.evalx.goldset import AdapterInfo, TaskQuestion, corpus_sha_index

logger = logging.getLogger(__name__)

#: Version stamp for the Wave-5 live task adapter (reported in AdapterInfo).
LIVE_TASK_VERSION = "live-task-1.0.0"

#: Answer citations are the numeric ``[n]`` markers over the supplied blocks.
_CITE_RE = re.compile(r"\[(\d+)\]")


def cited_marker_ids(markdown: str) -> list[int]:
    """Distinct ``[n]`` cite ids present in the answer text, ascending."""
    return sorted({int(m) for m in _CITE_RE.findall(markdown)})


#: Bracket-like citation markers ``_CITE_RE`` does NOT parse (OI-487 lane Q2, eval site E8): a
#: list ``[1, 2]``, a range ``[1-3]``, a padded ``[ 1 ]``, a full-width ``【1】``, a footnote ``[^1]``.
#: Each reads as "uncited" to every consumer of :func:`cited_marker_ids`, silently. They are
#: COUNTED here as their own class (report-only), never parsed: the production post-check regex
#: (``km.retrieval.post_checks._CITE_RE``) and the shared return above are unchanged.
_UNPARSED_MARKER_RES = (
    re.compile(r"\[\s*\d+\s*(?:[,;]\s*\d+\s*)+\]"),
    re.compile(r"\[\s*\d+\s*[-–]\s*\d+\s*\]"),
    re.compile(r"\[\s+\d+\s*\]|\[\s*\d+\s+\]"),
    re.compile(r"【\s*\d+\s*】"),
    re.compile(r"\[\^\d+\]"),
)


def task_answer_text(outcome: Any) -> str:
    """The text the task scorer reads: the COMPOSER's answer, the code-appended coverage line removed (session 112
    lane L-COV). Its numbers and titles are not the composer's and would satisfy gold fact regexes (lane cov p03:
    T10.fact_hits_in_template_part=8) — stripping keeps a pre-flip and a post-flip fact_score comparable. The citation
    audit keeps reading the delivered text (its markers are unaffected)."""
    from km.retrieval.coverage import answer_body

    return answer_body(outcome.markdown, getattr(outcome, "post_check", None))


def unparsed_marker_count(markdown: str) -> int:
    """How many bracket-like citation markers :func:`cited_marker_ids` cannot see (E8)."""
    return sum(len(rx.findall(markdown or "")) for rx in _UNPARSED_MARKER_RES)


@dataclass(frozen=True)
class CitationAudit:
    """Per-question provenance audit of an answer's ``[n]`` citations.

    ``raw_span_ok`` counts chunk citations whose canonical span resolved to an
    exact raw span (NFR-5); ``raw_span_unverified`` counts those left unverified
    because no spanmap/derived root was available (best-effort, still scored).
    ``unresolved_ids`` are ``[n]`` markers with no supplied block — the server
    post-check strips these, so a non-empty set is a defect worth surfacing.
    """

    cited_ids: tuple[int, ...]
    resolved_docs: tuple[str, ...]
    chunk_cites: int
    page_cites: int
    raw_span_ok: int
    raw_span_unverified: int
    raw_span_failed: int
    unresolved_ids: tuple[int, ...]
    #: OI-487 lane Q2 (E8): bracket-like markers the ``[n]`` parse cannot see — their own class.
    unparsed_markers: int = 0
    #: Session 111 lane r4 (DARK): ``[n]`` citations of a claim-table ROW. Counted apart from ``chunk_cites`` (a row is
    #: not a chunk) while its span is still verified through the chunk that holds its primary claim. 0 while the lever
    #: is off, and then ABSENT from ``as_dict`` so a lever-off report is byte-identical.
    claim_row_cites: int = 0
    #: OI-509 residual (session 114 lane L-FIX): each claim_row cite's OWN span (its primary claim's canonical offsets
    #: + verbatim quote on the block) checked by ``claim_span_for``: non-empty, inside the holding chunk, and the quote
    #: at those offsets in every readable frame (canonical text; chunk text). A FAILED row credits no document (as a
    #: chunk whose span resolves False); an unverified one still does. Each is ABSENT from ``as_dict`` while 0.
    claim_span_ok: int = 0
    claim_span_failed: int = 0
    claim_span_unverified: int = 0

    def as_dict(self) -> dict:
        return {
            "cited_ids": list(self.cited_ids),
            "resolved_docs": list(self.resolved_docs),
            "chunk_cites": self.chunk_cites,
            "page_cites": self.page_cites,
            "raw_span_ok": self.raw_span_ok,
            "raw_span_unverified": self.raw_span_unverified,
            "raw_span_failed": self.raw_span_failed,
            "unresolved_ids": list(self.unresolved_ids),
            "unparsed_markers": self.unparsed_markers,
            **({"claim_row_cites": self.claim_row_cites} if self.claim_row_cites else {}),
            **{
                k: getattr(self, k)
                for k in ("claim_span_ok", "claim_span_failed", "claim_span_unverified")
                if getattr(self, k)
            },
        }


def _block_kind(block: object) -> str:
    """``'page'`` | ``'chunk'`` | ``'claim_row'`` (session 111 lane r4) — ``CiteBlockV2`` carries ``kind``;
    plain point-path ``CiteBlock``s are always chunks."""
    return getattr(block, "kind", "chunk")


def _block_chunk_id(block: object) -> UUID | None:
    """The chunk id of a chunk block (``CiteBlock.chunk_id`` or
    ``CiteBlockV2.ref_id``); ``None`` for page blocks."""
    cid = getattr(block, "chunk_id", None)
    if cid is not None:
        return cid
    return getattr(block, "ref_id", None)


def audit_citations(
    markdown, citations, *, doc_for, span_for, claim_span_for=None
) -> CitationAudit:
    """Resolve every ``[n]`` in ``markdown`` to a supplied block and map chunk
    citations to gold-doc paths, keeping only span-backed ones.

    ``doc_for(chunk_id) -> str | None`` returns the gold-doc path (or ``None``
    when the chunk's document has no gold-matchable ``intake_relpath``).
    ``span_for(chunk_id) -> bool | None`` returns ``True`` (canonical span
    resolves to a raw span), ``False`` (provenance violation — excluded), or
    ``None`` (unverifiable; still counted toward ``cited_docs``).
    ``claim_span_for(block) -> bool | None`` (OI-509 residual, optional) is the same verdict over a claim_row
    block's OWN span; absent, every row reads ``claim_span_unverified``.
    """
    by_cite = {c.cite_id: c for c in citations}
    docs: set[str] = set()
    chunk_cites = page_cites = raw_ok = unverified = failed = row_cites = 0
    span_ok = span_failed = span_unverified = 0
    unresolved: list[int] = []
    for n in cited_marker_ids(markdown):
        block = by_cite.get(n)
        if block is None:
            unresolved.append(n)
            continue
        kind = _block_kind(block)
        if kind == "page":
            page_cites += 1
            continue
        if kind == "claim_row":
            row_cites += 1
        else:
            chunk_cites += 1
        chunk_id = _block_chunk_id(block)
        ok = span_for(chunk_id)
        if ok is False:
            failed += 1
            continue
        if ok is None:
            unverified += 1
        else:
            raw_ok += 1
        if kind == "claim_row":
            verdict = claim_span_for(block) if claim_span_for is not None else None
            if verdict is False:
                span_failed += 1
                continue
            if verdict is None:
                span_unverified += 1
            else:
                span_ok += 1
        doc = doc_for(chunk_id)
        if doc:
            docs.add(doc)
    return CitationAudit(
        cited_ids=tuple(cited_marker_ids(markdown)),
        resolved_docs=tuple(sorted(docs)),
        chunk_cites=chunk_cites,
        page_cites=page_cites,
        raw_span_ok=raw_ok,
        raw_span_unverified=unverified,
        raw_span_failed=failed,
        unresolved_ids=tuple(unresolved),
        unparsed_markers=unparsed_marker_count(markdown),
        claim_row_cites=row_cites,
        claim_span_ok=span_ok,
        claim_span_failed=span_failed,
        claim_span_unverified=span_unverified,
    )


class LiveTaskAdapter:
    """TaskAdapter over the real ``run_ask`` synthesis stack.

    Lazy engine/cfg/llm accessors mirror the other live adapters and are
    injectable for tests. ``audits`` accumulates a :class:`CitationAudit` per
    answered question id, consumed by the Task-15 per-question report.
    """

    #: OI-428: ``answer`` opens DB connections (``run_ask`` persists an answer row; the chunk-meta
    #: read), so it is NOT ``fanout_safe``; it declares the surge grading leg's form — the same
    #: ``run_ask`` that leg drives over ``km.common.bounded_run`` with ``db_on_workers=True``.
    fanout_db_on_workers = True

    def __init__(
        self,
        *,
        engine=None,
        cfg=None,
        llm=None,
        derived_root: str | Path | None = None,
        corpus_root: str | Path | None = None,
    ) -> None:
        self.info = AdapterInfo(name="live", kind="live", version=LIVE_TASK_VERSION)
        self._engine = engine
        self._cfg = cfg
        self._llm = llm
        self._derived_root = Path(derived_root) if derived_root else None
        self._derived_missing = False
        self._derived_lock = threading.Lock()
        self._corpus_root = Path(corpus_root) if corpus_root else None
        self._sha_to_gold: dict[str, str] | None = None
        #: chunk_id -> (gold doc path | None, sha256 | None, canonical char_start)
        self._chunk_meta: dict[UUID, tuple[str | None, str | None, int]] = {}
        #: OI-509 residual: chunk_id -> (canonical char_start, char_end, chunk kind, chunk text) — the holding-chunk
        #: bounds and text a claim_row's own span is checked against (``_claim_span_for``)
        self._chunk_span: dict[UUID, tuple[int, int, str | None, str | None]] = {}
        #: sha256 -> canonical text (None = absent), read once per document by ``_claim_span_for``
        self._canon_cache: dict[str, str | None] = {}
        #: chunk_id -> raw-span resolution (True | False | None-unverified)
        self._span_cache: dict[UUID, bool | None] = {}
        self.audits: dict[str, CitationAudit] = {}

    # -------------------------------------------------------- lazy plumbing

    @property
    def engine(self):
        if self._engine is None:
            from km.common.config import driver_dsn
            from km.common.db import make_engine

            driver_dsn(
                allow_production=True
            )  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
            self._engine = make_engine()
        return self._engine

    @property
    def cfg(self):
        if self._cfg is None:
            from km.common.config import load_config

            self._cfg = load_config()
        return self._cfg

    @property
    def llm(self):
        if self._llm is None:
            from km.common import gateway_ledger
            from km.common.llm import LLMClient

            # Bypass the LiteLLM response cache so an eval is never served a
            # stale completion (mirrors the Wave-4 live claim adapters).
            self._llm = _NoCacheLLM(LLMClient(purpose=gateway_ledger.PURPOSE_EVAL))
        return self._llm

    # -------------------------------------------------------- OI-428 fan-out hooks

    @property
    def fanout_aliases(self) -> tuple[str, ...]:
        """Every ADMITTED engine ``run_ask`` touches; the width is the MIN of their caps (Fable
        r1 MAJOR): the router + composer on the phase's generation endpoint (``generate_model``)
        AND the point path's rerank (``km-rerank``, cap 8 < km-generate's 12)."""
        from km.common.config import generate_model

        return (generate_model(self.cfg), "km-rerank")

    def fanout_width(self, requested: int | None) -> tuple[int, dict[str, int], str]:
        """The fan-out width (``sized_fanout_width``): the min dispatcher cap over :attr:`fanout_aliases`,
        km-rerank counted at its query mode's slots (session 111 lane ppl)."""
        return _live_retrieval.sized_fanout_width(self, self.cfg.toml, requested)

    def fanout_pool_capacity(self) -> int | None:
        """Connections the fan-out's pool can carry (``fanout_pool_capacity``)."""
        return _live_retrieval.fanout_pool_capacity(self._engine)

    def prepare_fanout(self, k: int) -> None:
        """CALLING thread, before any worker: a pool that carries ``k``, ``cfg``/``llm``, the
        lid.176 singleton, and ``sha_to_gold`` (which resolves ``_corpus_root_or_none`` too).

        ``_derived_root_or_none`` CANNOT be warmed here: it discovers the root from a SAMPLE sha
        (``discover_derived_root(sha)``) that exists only once an answer cites a chunk, and
        ``discover_derived_root(None)`` would pick a different root. Its first touch on the
        workers is serialised by a lock instead.
        """
        self._engine = _live_retrieval.fanout_engine(self._engine, k)
        _ = self.cfg
        _ = self.llm
        _ = self.sha_to_gold
        _live_retrieval._warm_langdetect()

    # -------------------------------------------------------- provenance plumbing

    def _corpus_root_or_none(self) -> Path | None:
        """Corpus root for the sha256→gold-doc citation frame (T5, blocker 1).

        Order: explicit ``corpus_root`` param → ``KM_EVAL_CORPUS_ROOT`` env
        (mirrors ``KM_EVAL_DERIVED_ROOT``) → the km.toml ``[eval] gold_root``'s
        sibling ``corpus`` dir. The runner's task factory FORWARDS the
        ``corpus_root`` it receives (``runner._make_live_task``, runner.py:116-123
        — it must: dropping it silently resolved every real-corpus run against the
        synthetic corpus and deflated provenance_score to ~0), so the env var is a
        manual override, not a requirement for a non-default gold root. ``None``
        degrades to the intake_relpath frame alone (the synthetic behaviour,
        unchanged).
        """
        if self._corpus_root is not None:
            return self._corpus_root
        env = os.environ.get("KM_EVAL_CORPUS_ROOT")
        if env:
            self._corpus_root = Path(env)
            return self._corpus_root
        try:
            gold_root = Path(self.cfg.toml.get("eval", {}).get("gold_root", "eval/gold"))
        except AttributeError:
            return None
        candidate = gold_root.parent / "corpus"
        if candidate.is_dir():
            self._corpus_root = candidate
        return self._corpus_root

    @property
    def sha_to_gold(self) -> dict[str, str]:
        """Raw ``sha256`` → gold doc path from the corpus manifest (may be empty)."""
        if self._sha_to_gold is None:
            self._sha_to_gold = corpus_sha_index(self._corpus_root_or_none())
        return self._sha_to_gold

    def _derived_root_or_none(self, sha256: str | None) -> Path | None:
        if self._derived_root is not None:
            return self._derived_root
        # OI-428 fan-out: first touch from k worker threads — discover ONCE (Fable r1 fold 2).
        with self._derived_lock:
            return self._discover_derived_root_locked(sha256)

    def _discover_derived_root_locked(self, sha256: str | None) -> Path | None:
        if self._derived_root is not None:
            return self._derived_root
        if self._derived_missing:
            return None
        try:
            self._derived_root = discover_derived_root(sha256)
        except RuntimeError as exc:
            self._derived_missing = True
            logger.warning(
                "no derived/ root with canonical text found; raw-span verification "
                "will be SKIPPED (cited_docs still scored): %s",
                exc,
            )
            return None
        return self._derived_root

    def _ensure_chunk_meta(self, chunk_ids: list[UUID]) -> None:
        missing = [c for c in chunk_ids if c is not None and c not in self._chunk_meta]
        if not missing:
            return
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT c.chunk_id, c.char_start, c.char_end, c.kind, c.text,"
                    "       d.meta ->> 'intake_relpath' AS rel, d.sha256"
                    "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
                    " WHERE c.chunk_id = ANY(:ids)"
                ),
                {"ids": missing},
            ).all()
        for r in rows:
            # intake_relpath frame (synthetic) first, then the sha256 frame
            # (real corpus, T5 blocker 1); None when the doc is in neither.
            doc = gold_doc_for(r.rel) if r.rel else self.sha_to_gold.get(r.sha256)
            self._chunk_meta[r.chunk_id] = (doc, r.sha256, int(r.char_start))
            end = getattr(r, "char_end", None)
            if end is not None:
                self._chunk_span[r.chunk_id] = (
                    int(r.char_start),
                    int(end),
                    getattr(r, "kind", None),
                    getattr(r, "text", None),
                )

    def gold_membership(self, items: Sequence[TaskQuestion]) -> dict:
        """OI-341 R4: what fraction of the pack's ``required_citation_docs`` this corpus has.

        The task suite had NO membership metric at all: at §G.10 its gold cited 35 synthetic
        documents that are not in the corpus, and the only number the run produced was
        ``task_fact_score_min`` 0.1328 — a score-shaped reading of an absence.

        Resolution uses BOTH document frames, exactly as the citation path does: the sha256
        frame (real corpus, via the corpus manifest) and the ``intake_relpath`` frame
        (synthetic / watcher ingests). A question deliberately carrying
        ``required_citation_docs = []`` (the multiplicity rule — plan §3) is EXCLUDED from
        the denominator rather than scored as a miss.
        """
        wanted = {doc for q in items for doc in q.required_citation_docs}
        questions_without_citations = sum(1 for q in items if not q.required_citation_docs)
        if not wanted:
            # ALIGNED with km.evalx.membership.MembershipReport (review m11): a suite with no
            # anchor at all cannot be located in any corpus, so the degenerate case reads 0.0 —
            # never a flattering 1.0. Questions that deliberately carry [] (the multiplicity
            # rule) are excluded from the denominator and counted separately, above.
            return {
                "anchors": 0,
                "present": 0,
                "membership_fraction": 0.0,
                "missing": [],
                "questions_without_citation_docs": questions_without_citations,
            }
        gold_to_sha = {path: sha for sha, path in self.sha_to_gold.items()}
        shas = [gold_to_sha[d] for d in sorted(wanted) if d in gold_to_sha]
        present: set[str] = set()
        with self.engine.connect() as conn:
            if shas:
                # the POOL predicate's statuses, not "anything not superseded": a quarantined
                # document must not read as present (review m11).
                rows = conn.execute(
                    text(
                        "SELECT sha256 FROM km.documents"
                        " WHERE sha256 = ANY(:shas) AND status IN ('active','degraded')"
                    ),
                    {"shas": shas},
                ).all()
                present |= {self.sha_to_gold[r.sha256] for r in rows}
            rel_rows = conn.execute(
                text(
                    "SELECT meta ->> 'intake_relpath' AS rel FROM km.documents"
                    " WHERE meta ->> 'intake_relpath' IS NOT NULL"
                    "   AND status IN ('active','degraded')"
                )
            ).all()
        present |= {gold_doc_for(r.rel) for r in rel_rows} & wanted
        missing = sorted(wanted - present)
        return {
            "anchors": len(wanted),
            "present": len(wanted) - len(missing),
            "membership_fraction": (len(wanted) - len(missing)) / len(wanted),
            "missing": missing,
            "questions_without_citation_docs": questions_without_citations,
        }

    def _doc_for(self, chunk_id: UUID | None) -> str | None:
        if chunk_id is None:
            return None
        meta = self._chunk_meta.get(chunk_id)
        return meta[0] if meta else None

    def _span_for(self, chunk_id: UUID | None) -> bool | None:
        """Does the chunk's canonical char_start resolve to an exact raw span?

        ``True`` resolved, ``False`` provenance violation, ``None`` unverifiable
        (no spanmap available for the doc)."""
        if chunk_id is None:
            return None
        if chunk_id in self._span_cache:
            return self._span_cache[chunk_id]
        meta = self._chunk_meta.get(chunk_id)
        result: bool | None = None
        if meta is not None:
            _doc, sha256, char_start = meta
            root = self._derived_root_or_none(sha256)
            if root is not None and sha256 is not None:
                result = self._resolve_span(root, sha256, char_start)
        self._span_cache[chunk_id] = result
        return result

    def _claim_span_for(self, block: object) -> bool | None:
        """OI-509 residual: a claim_row block's OWN span (``char_start``/``char_end`` = the claim's canonical offsets,
        ``text`` = its verbatim quote, ``ref_id`` = the holding chunk). ``False`` = empty / inverted, outside the
        holding chunk, or the quote is not at those offsets in a readable frame (``ground_claim``, the write path's
        predicate, on the canonical text and on the chunk text); ``None`` = nothing to check against; else ``True``."""
        from km.claims.grounding import ground_claim
        from km.common.spanmap import canon_paths, read_canon_file

        cs, ce = getattr(block, "char_start", None), getattr(block, "char_end", None)
        quote = getattr(block, "text", None)
        chunk_id = _block_chunk_id(block)
        if cs is None or ce is None or quote is None or chunk_id is None:
            return None
        if cs >= ce or not quote:
            return False  # an empty / inverted span or an EMPTY quote (ground_claim's rule; Fable r2 NIT 3)
        bounds = self._chunk_span.get(chunk_id)
        if bounds is None:
            return None
        chs, che, kind, chunk_text = bounds
        if not (chs <= cs and ce <= che):
            return False
        read = False
        if chunk_text is not None:
            read = True
            if not ground_claim(chunk_text, cs - chs, ce - chs, quote):
                return False
        meta = self._chunk_meta.get(chunk_id)
        sha256 = meta[1] if meta is not None else None
        if sha256 is not None and kind != "visual":
            if sha256 not in self._canon_cache:  # one read per document (Fable r2 NIT 2)
                root = self._derived_root_or_none(sha256)
                path = canon_paths(root, sha256)[0] if root is not None else None
                self._canon_cache[sha256] = (
                    read_canon_file(path) if path is not None and path.is_file() else None
                )
            canon = self._canon_cache[sha256]
            if canon is not None:
                read = True
                if not ground_claim(canon, cs, ce, quote):
                    return False
        return True if read else None

    @staticmethod
    def _resolve_span(root: Path, sha256: str, char_start: int) -> bool | None:
        from km.common.spanmap import read_spanmap

        try:
            spanmap = read_spanmap(root, sha256)
        except (OSError, ValueError):
            return None  # no spanmap for this doc -> unverifiable, not a violation
        try:
            spanmap.resolve(char_start)
        except Exception:  # noqa: BLE001 - any resolve failure is a provenance miss
            return False
        return True

    # -------------------------------------------------------- prediction path

    def answer(self, q: TaskQuestion) -> TaskAnswer:
        from km.retrieval.ask import run_ask

        outcome = run_ask(self.engine, self.cfg, self.llm, query=q.question, user_id="eval")
        sized_root = getattr(self, "_fanout_rerank_root", None)
        if sized_root is not None:
            # Session 111 lane ppl (OI-390): the width was sized for this root's rerank mode;
            # the persisted trace says which root scored THIS ask (PK read).
            from sqlalchemy import text as _sql

            with self.engine.connect() as conn:
                root = conn.execute(
                    _sql(
                        "SELECT stages->'rerank_model'->>'model_root' FROM km.retrieval_traces"
                        " WHERE trace_id = :t"
                    ),
                    {"t": outcome.trace_id},
                ).scalar_one_or_none()
            _live_retrieval.assert_rerank_root(sized_root, root)

        chunk_ids = [
            cid
            for c in outcome.citations
            if _block_kind(c) != "page"
            for cid in [_block_chunk_id(c)]
            if cid is not None
        ]
        self._ensure_chunk_meta(chunk_ids)
        audit = audit_citations(
            outcome.markdown,
            outcome.citations,
            doc_for=self._doc_for,
            span_for=self._span_for,
            claim_span_for=self._claim_span_for,
        )
        self.audits[q.id] = audit
        if audit.unresolved_ids:
            logger.warning(
                "task %s: answer cites [n] with no supplied block: %s",
                q.id,
                audit.unresolved_ids,
            )
        if audit.raw_span_failed:
            logger.warning(
                "task %s: %d cited chunk(s) did NOT resolve to a raw span (excluded)",
                q.id,
                audit.raw_span_failed,
            )
        # surfaced_tensions stays empty this wave (see module docstring): no tension is
        # user-visible against km_e2e at task-eval time and engine rows carry no anomaly_id.
        return TaskAnswer(
            text=task_answer_text(outcome),
            cited_docs=list(audit.resolved_docs),
            surfaced_tensions=[],
        )

    # -------------------------------------------------------- provenance audit rollup

    def provenance_audit_summary(self) -> dict:
        """Aggregate the per-question :class:`CitationAudit`s for the run.

        The runner persists this into the task ``SuiteReport`` and FAILS LOUD
        when NFR-5 raw-span verification silently degraded to "no verification"
        (``derived_missing`` — the derived/ root was absent — or every cited
        chunk was left unverified). Without this, cited chunks that were counted
        as ``raw_span_unverified`` still credit ``provenance_score``, so the
        provenance gate can pass with zero spans actually verified.
        """
        return {
            "questions_audited": len(self.audits),
            "chunk_cites": sum(a.chunk_cites for a in self.audits.values()),
            "raw_span_ok": sum(a.raw_span_ok for a in self.audits.values()),
            "raw_span_unverified": sum(a.raw_span_unverified for a in self.audits.values()),
            "raw_span_failed": sum(a.raw_span_failed for a in self.audits.values()),
            "unparsed_markers": sum(a.unparsed_markers for a in self.audits.values()),
            "derived_missing": self._derived_missing,
        }


# ---------------------------------------------------------------------------
# gate re-pin helper (Wave-1/4 rule: never pin gates from stub numbers)
# ---------------------------------------------------------------------------


#: Subtractive safety margin below the measured macro, so run-to-run LLM
#: nondeterminism doesn't spuriously fail the gate. Same ~0.05 convention the
#: retrieval gates use (``retrieval_recall*_min``, eval/reports/wave-3b); the
#: single source of truth for the [gates] task floor is this constant + _floor2.
TASK_GATE_MARGIN = 0.05


def _floor2(x: float) -> float:
    """Round DOWN to two decimals (conservative — the pinned floor never exceeds
    the value it is derived from)."""
    return math.floor(x * 100.0) / 100.0


def task_gate_floor(suite_report) -> dict[str, float]:
    """Provisional ``[gates]`` task floor from a LIVE task ``SuiteReport``.

    Raises :class:`km.evalx.report.StubGateError` when the report's task adapter
    is not ``kind == "live"`` — stub-perfect numbers (which return the gold
    answer by design) must never pin the FR-E2 gate (D-IMPL-31; the Wave-1/4
    rule that :func:`km.evalx.report.write_strata_gates` enforces for the
    claim-layer suites).

    The floor is ``measured_macro − TASK_GATE_MARGIN`` (~0.05), then floored to
    two decimals — the SAME measured-minus-margin convention the retrieval gates
    use (``retrieval_recall_min`` / ``retrieval_recall_suite_min``), so the
    values this helper produces reproduce the committed ``km.toml [gates]`` pin
    (measured macro fact 0.7542 / provenance 0.8177 → 0.70 / 0.76).
    PROVISIONAL-ON-SYNTHETIC, never relaxed to force a pass.
    """
    from km.evalx.report import StubGateError

    if suite_report.adapter.kind != "live":
        raise StubGateError(
            f"task suite adapter kind={suite_report.adapter.kind!r}: only kind='live' "
            "results may pin the [gates] task floor (D-IMPL-31 / Wave-1/4 rule)"
        )
    metrics = suite_report.scores.metrics
    return {
        "task_fact_score_min": _floor2(float(metrics.get("fact_score", 0.0)) - TASK_GATE_MARGIN),
        "task_provenance_min": _floor2(
            float(metrics.get("provenance_score", 0.0)) - TASK_GATE_MARGIN
        ),
    }
