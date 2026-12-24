"""Live retrieval adapter for the km-eval harness (Wave 3b Task 12, OI-3).

Runs the REAL point path (:func:`km.retrieval.hybrid.run_point_path`) against
the ingested synthetic corpus for every gold query and translates the results
into the harness's span-based prediction shape (D-IMPL-8).

Prerequisite — the corpus database. Predictions are made against
``KM_DATABASE_URL``; for the Wave-3b eval that is ``km_e2e``, (re)populated by
the live E2E harness::

    set -a; source /etc/km/env; set +a
    KM_E2E=1 .venv/bin/python -m pytest tests/integration/test_pipeline_e2e.py -q

**Gold offset-frame mapping (pinned, plan-review MAJOR):** gold judgments
(``{doc, char_start, char_end, grade}``) index the SOURCE file under
``eval/corpus/<doc>``, while chunks carry offsets into the doc's CANONICAL
text. :func:`map_gold_to_canonical` extracts each judged span's TEXT from the
gold source file and locates it in the canonical text — verbatim first, then
whitespace-normalized — to derive canonical offsets. A judgment whose span
cannot be located FAILS LOUD (listed per judgment in the
:class:`GoldMappingReport`; dropped from scoring, never silently mis-scored)
and the located fraction is reported.

Gold-stripping (D-IMPL-11) is the runner's job: ``retrieve`` receives items
with ``judgments=[]``; the mapping runs on the runner side over the un-stripped
gold via the ``map_gold`` hook.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from km.evalx.goldset import AdapterInfo, RelevanceJudgment, RetrievalQuery, corpus_sha_index
from km.retrieval.hybrid import retrievable_universe, run_point_path
from km.retrieval.types import ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS, PointPathResult

logger = logging.getLogger(__name__)

LIVE_RETRIEVAL_VERSION = "live-1.0.0"

#: Gold ``judgment.doc`` paths are corpus-relative (``docs/<source_type>/<file>``);
#: the E2E harness submits from ``eval/corpus/docs``, so ``documents.meta ->>
#: 'intake_relpath'`` is the same path without this prefix.
GOLD_DOC_PREFIX = "docs/"

#: Arm order pinned by the trace jsonb shape (and the Wave-1 RetrievalArm vocab).
_ARM_ORDER = (ARM_DENSE_TEXT, ARM_DENSE_VISUAL, ARM_FTS)

_WS_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# OI-428: the DB-on-workers fan-out plumbing shared by the retrieval and task adapters
# ---------------------------------------------------------------------------
#
# The extraction adapter is ``fanout_safe`` (it opens no DB connection — the contract of
# ``km.common.fanout.run_fanout``). These two cannot be: ``run_point_path`` and ``run_ask`` each
# check a connection out of the adapter's engine on the prediction path. They take the surge
# grading leg's route instead (``eval/tools/surge/driver.py``, which drives the same ``run_ask``
# over ``km.common.bounded_run`` with ``db_on_workers=True``): an API-role pool that carries the
# fan-out width plus two, the fastText singleton warmed on the calling thread, and the width
# bounded by the MIN of the dispatcher's caps over every engine the path touches (task: generate +
# km-rerank -> 8 in the retrieval phase). The runner owns the loop
# (``km.evalx.runner._predictions``); the adapters only declare and prepare.


class FanoutPoolError(RuntimeError):
    """The adapter's engine cannot carry the fan-out width (needs ``pool >= k + 2``)."""


def _warm_langdetect() -> None:
    """Warm the unguarded lid.176 singleton on the CALLING thread (surge grading leg rule).

    ``km.retrieval.qlang.detect_query_language`` (reached by ``run_point_path`` and ``run_ask``)
    loads it lazily through ``km.ingest.langdetect``; a first concurrent touch from ``k`` worker
    threads is the race the surge driver warms against. A module-level seam so tests can replace
    the ~130 MB load.
    """
    from km.ingest.langdetect import predict_top_label

    predict_top_label("warming the lid.176 singleton before the km-eval fan-out")


def fanout_engine(engine, k: int):
    """An engine whose pool carries ``k`` worker threads + 2, or a :class:`FanoutPoolError`.

    ``None`` (the adapter's lazy default) builds the API-role pool (``make_engine(role="api")``)
    — the worker-role 2/0 default would stall a fan-out at two connections — after the SAME
    ``k + 2`` check the surge grading leg makes (``eval/tools/surge/driver.py``, the
    ``api_pool_size + api_pool_max_overflow < k + 2`` refusal). An INJECTED engine is checked by
    reading its own pool (``QueuePool.size()`` + its overflow; ``-1`` overflow = unbounded); an
    engine whose pool is not a ``QueuePool`` (a test double) is passed through unchecked.
    """
    need = k + 2
    have = fanout_pool_capacity(engine)
    if have is not None and have < need:
        which = "api-role pool" if engine is None else "the adapter's engine pool"
        raise FanoutPoolError(
            f"{which} carries {have} connections, cannot carry fan-out width {k} (needs >= "
            f"k + 2 = {need}); the worker-role 2/0 pool stalls any fan-out — lower --fanout-k"
        )
    if engine is None:
        from km.common.config import driver_dsn, load_config
        from km.common.db import make_engine

        driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
        return make_engine(load_config(), role="api")
    return engine


def fanout_pool_capacity(engine) -> int | None:
    """How many connections the engine :func:`fanout_engine` would hand the fan-out can carry.

    ``None`` (lazy) = the API-role pool the adapter WOULD build (``api_pool_size +
    api_pool_max_overflow`` from the loaded config); an injected ``QueuePool`` engine = its own
    size + overflow; unbounded (``-1`` overflow) or unreadable (a test double) = ``None``.
    """
    if engine is None:
        from km.common.config import load_config

        cfg = load_config()
        return cfg.api_pool_size + cfg.api_pool_max_overflow
    from sqlalchemy.pool import QueuePool

    pool = getattr(engine, "pool", None)
    if not isinstance(pool, QueuePool):
        return None
    raw = getattr(pool, "_max_overflow", 0)  # SQLAlchemy exposes no public max-overflow
    overflow = raw if isinstance(raw, int) else 0
    return None if overflow < 0 else pool.size() + overflow


class FanoutNoCapError(ValueError):
    """An engine the path touches has no cap in the PHASE's served set: nothing bounds ``k``."""


class FanoutWidthError(ValueError):
    """A requested width above the dispatcher's own ceiling for the path (OI-390)."""


def resolve_fanout_width(
    aliases: Sequence[str],
    toml: dict,
    requested: int | None,
    slots_per_unit: Mapping[str, int] | None = None,
) -> tuple[int, dict[str, int], str]:
    """``(k, {alias: cap}, dispatcher mode)`` — ``k`` is the MIN cap over every engine touched.

    ``slots_per_unit`` (session 111 lane ppl, OI-390): how many CONCURRENT calls ONE unit holds on
    an alias (default 1). Under the rerank ``query_mode`` ``per_passage_language`` one ask holds
    2 km-rerank calls at once, so that alias contributes ``cap // 2`` (floor, at least 1) — e.g.
    the bge fallback: km-rerank cap 8 -> k = 4. The returned caps stay the dispatcher's own.

    Each unit of the path (one query / one task) holds a slot on EVERY engine in ``aliases`` in
    turn, so the width that saturates the tightest engine without oversubscribing it is the
    minimum (Fable r1 MAJOR: task AUTO at km-generate's 12 put 12 concurrent calls on km-rerank,
    cap 8). This matters most in the retrieval phase, where ``km-dispatch`` runs ``observe`` and
    ``/acquire`` admits everything — the driver width is then the ONLY bound.

    The dispatcher's own view of the engines is parsed FIRST and outside any handler
    (``campaign._dispatch_config`` → ``load_dispatch``), so a malformed ``[dispatch.engines]`` row
    RAISES as itself. Only an alias absent from the phase's served set is
    :class:`FanoutNoCapError`; each cap is then read by ``campaign.cap_of`` — the resolver the
    campaign driver uses, not a copy. ``requested`` may LOWER ``k``; above it is
    :class:`FanoutWidthError`.
    """
    from km.claims.adjudication.campaign import _dispatch_config, cap_of

    dc = _dispatch_config(toml)
    missing = [a for a in aliases if a not in dc.engines]
    if missing:
        raise FanoutNoCapError(
            f"{', '.join(repr(a) for a in missing)} not in the {dc.phase!r} served set "
            f"({', '.join(sorted(dc.engines)) or 'no engines'}) — no cap to bound k"
        )
    caps = {a: cap_of(a, toml) for a in aliases}
    slots = {a: int((slots_per_unit or {}).get(a, 1)) for a in aliases}
    if any(n < 1 for n in slots.values()):
        raise ValueError(f"slots_per_unit must be >= 1 per alias, got {slots}")
    ceiling = min(max(1, caps[a] // slots[a]) for a in aliases)
    if requested is None:
        return ceiling, caps, dc.mode
    if requested > ceiling:
        raise FanoutWidthError(
            f"--fanout-k {requested} exceeds the dispatcher's own ceiling for this path "
            f"({ceiling} = min of "
            f"{', '.join(f'{a}:{c}' + (f'/{slots[a]}' if slots[a] > 1 else '') for a, c in caps.items())}"
            ") — k may LOWER "
            "the width, never raise it above a per-engine cap (OI-390: k is not a second "
            "admission authority)"
        )
    return requested, caps, dc.mode


class RerankRootChangedError(RuntimeError):
    """The km-rerank root changed mid-run: the fan-out was sized for ANOTHER query mode."""


def rerank_fanout_sizing(adapter, toml) -> tuple[dict[str, int], str | None, str | None]:
    """``(slots_per_unit, sized root, query_mode)`` for the km-rerank term of the fan-out width.

    Session 111 lane ppl (Fable r1 F3, OI-390). Config-only pre-check FIRST: unless some
    ``[retrieval.rerank_by_model]`` row carries ``per_passage_language`` nothing is read and the
    width is today's (``({}, None, None)``). Otherwise the serving root is read ONCE
    (``llm.rerank_identity`` — the caller has already resolved the caps, so a no-cap refusal
    never needs the network) and km-rerank is sized at that root's mode's slots per unit.
    """
    from km.common.rerank_profiles import (
        any_row_uses_per_passage,
        rerank_settings,
        rerank_slots_per_unit,
    )

    if not any_row_uses_per_passage(toml):
        return {}, None, None
    identity = adapter.llm.rerank_identity("km-rerank")  # built only past the pre-check
    mode = rerank_settings(toml, identity.root).query_mode
    return {"km-rerank": rerank_slots_per_unit(mode)}, identity.root, mode


def sized_fanout_width(adapter, toml, requested: int | None) -> tuple[int, dict[str, int], str]:
    """The live adapters' ``fanout_width``: caps FIRST, then the rerank mode sizing, then ``k``.

    Records the root + mode the width was sized for on the adapter (``_fanout_rerank_root``) —
    every later result is checked against it (:func:`assert_rerank_root`) — and says so on stderr.
    """
    resolve_fanout_width(adapter.fanout_aliases, toml, None)  # a no-cap refusal needs no network
    slots, root, mode = rerank_fanout_sizing(adapter, toml)
    adapter._fanout_rerank_root = root
    if root is not None:
        print(
            f"km-eval: fan-out sized for km-rerank root {root!r} query_mode {mode!r}: "
            f"{slots.get('km-rerank', 1)} km-rerank slot(s) per unit",
            file=sys.stderr,
            flush=True,
        )
    return resolve_fanout_width(adapter.fanout_aliases, toml, requested, slots)


def assert_rerank_root(sized_root: str | None, root: str | None) -> None:
    """Refuse a result scored by a root other than the one the width was sized for."""
    if sized_root is not None and root is not None and root != sized_root:
        raise RerankRootChangedError(
            f"km-rerank root changed mid-run: the fan-out was sized for {sized_root!r} and a "
            f"result was scored by {root!r} — re-run (OI-390 width no longer matches the mode)"
        )


def intake_relpath_for(gold_doc: str) -> str:
    """Gold ``judgment.doc`` → the ``documents.meta.intake_relpath`` key."""
    return gold_doc.removeprefix(GOLD_DOC_PREFIX)


def gold_doc_for(intake_relpath: str) -> str:
    """``documents.meta.intake_relpath`` → the gold-style corpus-relative path."""
    return GOLD_DOC_PREFIX + intake_relpath


# ---------------------------------------------------------------------------
# span location (source-file frame → canonical frame)
# ---------------------------------------------------------------------------


def _ws_collapse_with_map(s: str) -> tuple[str, list[int]]:
    """Whitespace-collapsed copy of ``s`` plus a normalized→original index map."""
    out: list[str] = []
    idx_map: list[int] = []
    in_ws = True  # leading whitespace is dropped entirely
    for i, ch in enumerate(s):
        if ch.isspace():
            in_ws = True
            continue
        if in_ws and out:
            out.append(" ")
            idx_map.append(i)  # the space maps to the first char after the run
        out.append(ch)
        idx_map.append(i)
        in_ws = False
    return "".join(out), idx_map


class AmbiguousSpanError(ValueError):
    """The judged span text occurs more than once in the canonical text, so a
    first-hit mapping could silently mis-score (T12-DA-4 hardening — the
    fail-loud pin covers ambiguity, not just absence). Carries the occurrence
    count as ``args[1]``."""

    def __init__(self, span_text: str, count: int) -> None:
        super().__init__(
            f"span text occurs {count} times in canonical text (ambiguous): {span_text[:80]!r}",
            count,
        )


def _count_occurrences(hay: str, needle: str, *, limit: int = 2) -> int:
    """Non-overlapping occurrence count, stopping early at ``limit``."""
    count = 0
    pos = 0
    while count < limit:
        pos = hay.find(needle, pos)
        if pos < 0:
            break
        count += 1
        pos += len(needle)
    return count


def locate_span(canon: str, span_text: str) -> tuple[int, int] | None:
    """Locate ``span_text`` in ``canon``: verbatim first, then whitespace-normalized.

    Returns canonical ``(char_start, char_end)`` of the occurrence, or ``None``
    when the span cannot be located (or is whitespace-only). Raises
    :class:`AmbiguousSpanError` when the matching tier finds MORE than one
    occurrence — repeated boilerplate must fail loud, never map to an arbitrary
    first hit. A unique verbatim hit is authoritative (whitespace variants of
    it elsewhere are not counted — the exact text is the judged span).
    """
    if not span_text.strip():
        return None
    pos = canon.find(span_text)
    if pos >= 0:
        if _count_occurrences(canon, span_text) > 1:
            raise AmbiguousSpanError(span_text, _count_occurrences(canon, span_text, limit=1000))
        return pos, pos + len(span_text)
    norm_span = _WS_RE.sub(" ", span_text).strip()
    norm_canon, idx_map = _ws_collapse_with_map(canon)
    pos = norm_canon.find(norm_span)
    if pos < 0:
        return None
    if _count_occurrences(norm_canon, norm_span) > 1:
        raise AmbiguousSpanError(span_text, _count_occurrences(norm_canon, norm_span, limit=1000))
    start = idx_map[pos]
    end = idx_map[pos + len(norm_span) - 1] + 1
    return start, end


# ---------------------------------------------------------------------------
# gold mapping (fail-loud per judgment)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class JudgmentFailure:
    """One gold judgment that could not be mapped to the canonical frame."""

    query_id: str
    doc: str
    char_start: int
    char_end: int
    reason: str


#: What the chunk-frame verifier reads back for one chunk:
#: ``(text, char_start, char_end, kind, gold doc path | None)``. The last two exist so the
#: verifier can enforce "visual only" and "this chunk belongs to this document" (re-review
#: NEW-2/NEW-3) where the database is available.
ChunkFrameRow = tuple[str, int, int, str, str | None]


@dataclass
class GoldMappingReport:
    """Outcome of :func:`map_gold_to_canonical` — reported, never swallowed."""

    total: int = 0
    located: int = 0
    failures: list[JudgmentFailure] = field(default_factory=list)

    @property
    def located_fraction(self) -> float:
        return self.located / self.total if self.total else 1.0

    def as_dict(self) -> dict:
        return {
            "total_judgments": self.total,
            "located": self.located,
            "located_fraction": self.located_fraction,
            "failures": [vars(f) for f in self.failures],
        }


def _verify_at_offsets(
    query: RetrievalQuery,
    j: RelevanceJudgment,
    canon_text_for: Callable[[str], str | None],
    report: GoldMappingReport,
) -> RelevanceJudgment | None:
    """OI-341 R2: the CANONICAL frame's mapping — verify, never re-locate.

    A canonical-frame judgment already indexes ``/srv/km/derived/canon/<sha256>.txt``, so
    the only question is whether canon still says what the pack recorded. Verification is
    NOT a constant 1.0: a pack whose canon drifted (a re-ingest, a different derived root)
    still fails loud, per judgment, and ``gold_located_fraction`` stays a real measurement
    (PREREG §4 Bar 1). It also closes the ``AmbiguousSpanError`` mover the ``locate_span``
    path carries — a quote occurring twice in canon is no longer ambiguous when its
    offsets are given.
    """
    reason: str | None = None
    canon = canon_text_for(j.doc)
    if canon is None:
        reason = "no canonical text (document not ingested?)"
    elif not j.quote:
        reason = "canonical-frame judgment carries no quote to verify"
    elif not (0 <= j.char_start < j.char_end <= len(canon)):
        reason = f"judged span out of range for canonical text of length {len(canon)}"
    elif canon[j.char_start : j.char_end] != j.quote:
        reason = (
            f"quote does not verify at canonical offsets: "
            f"canon has {canon[j.char_start : j.char_end][:80]!r}"
        )
    if reason is not None:
        report.failures.append(
            JudgmentFailure(
                query_id=query.id,
                doc=j.doc,
                char_start=j.char_start,
                char_end=j.char_end,
                reason=reason,
            )
        )
        return None
    report.located += 1
    return j


def _verify_at_chunk(
    query: RetrievalQuery,
    j: RelevanceJudgment,
    chunk_row_for: Callable[[str], ChunkFrameRow | None] | None,
    report: GoldMappingReport,
    doc_for_chunk: Callable[[str], str | None] | None = None,
) -> RelevanceJudgment | None:
    """OI-341 M1: the VISUAL identity — verify by RE-READING the chunk, never by canon offsets.

    A ``kind = 'visual'`` chunk's ``chunks.text`` is the VLM transcription; the canonical text
    carries a ``[[FIGURE …]]`` placeholder in its place, so the transcription is not a substring
    of canon anywhere and there is no canonical offset that could carry the judgment. Identity is
    ``chunk_id`` + ``sha256(chunks.text)`` recorded at pool-freeze time; drift in either is a
    LOUD per-judgment failure, exactly as canon drift is for the canonical frame.

    The verified judgment's span is rewritten to the CHUNK's own ``[char_start, char_end)`` so the
    scorer's overlap rule (same ``doc`` and overlapping spans against the adapter's prediction
    span, which IS the chunk extent) still matches.
    """
    reason: str | None = None
    row = None
    if chunk_row_for is None:
        reason = "no chunk reader available for a chunk-frame judgment"
    elif not j.chunk_id or not j.chunk_text_sha256:
        reason = "chunk-frame judgment carries no chunk_id / chunk_text_sha256"
    elif not j.quote:
        reason = "chunk-frame judgment carries no quote to verify"
    else:
        row = chunk_row_for(j.chunk_id)
        if row is None:
            reason = f"chunk {j.chunk_id} not found (document not ingested?)"
        else:
            chunk_text, _start, _end, kind, doc = row
            digest = hashlib.sha256(chunk_text.encode("utf-8")).hexdigest()
            # NEW-3: the loader can only shape-check `chunk_kind`; HERE the database is available,
            # so the "a text/table chunk HAS a canonical identity and must use it" rule is
            # enforced by code rather than by a gold author's honesty.
            if kind != "visual":
                reason = f"chunk-frame judgment on a {kind!r} chunk — only 'visual' may use it"
            # NEW-2: and the chunk must belong to the document the judgment names. Otherwise a
            # judgment carrying doc A with a chunk from document B verifies and is rewritten to
            # B's offsets under A's doc, where any A-chunk overlapping those coordinates HITS.
            # ⚠ NEW-C: an UNRESOLVED document (no corpus-manifest row — 2 of 671 here) must refuse
            # too. Skipping the check there left the hole open for exactly those chunks, and a
            # judgment on a non-manifest document can never be legal gold anyway (the fold drops
            # it as `no_manifest_row`).
            elif doc is None:
                reason = (
                    f"chunk {j.chunk_id}'s document is not in the corpus manifest — a chunk-frame "
                    f"judgment on it can never be legal gold"
                )
            elif doc != j.doc:
                reason = f"chunk {j.chunk_id} belongs to {doc!r}, not to the judgment's {j.doc!r}"
            elif digest != j.chunk_text_sha256:
                reason = (
                    f"chunk text drifted since the pool was frozen: sha256 {digest[:12]}… "
                    f"!= recorded {j.chunk_text_sha256[:12]}…"
                )
            elif j.quote not in chunk_text:
                reason = f"quote is not a substring of the chunk text: {j.quote[:80]!r}"
    if reason is not None or row is None:
        report.failures.append(
            JudgmentFailure(
                query_id=query.id,
                doc=j.doc,
                char_start=j.char_start,
                char_end=j.char_end,
                reason=reason or "chunk-frame judgment could not be verified",
            )
        )
        return None
    report.located += 1
    _text, start, end, _kind, _doc = row
    return j.model_copy(update={"char_start": start, "char_end": end})


def map_gold_to_canonical(
    queries: Sequence[RetrievalQuery],
    *,
    source_text_for: Callable[[str], str | None],
    canon_text_for: Callable[[str], str | None],
    gold_frame: str = "source",
    chunk_row_for: Callable[[str], ChunkFrameRow | None] | None = None,
) -> tuple[list[RetrievalQuery], GoldMappingReport]:
    """Bring every judgment into the canonical frame the predictions live in.

    ``source_text_for`` / ``canon_text_for`` take a gold ``judgment.doc`` path
    and return that doc's source / canonical text (``None`` = unavailable).
    Unmappable judgments are dropped from the returned queries and listed
    per-judgment in the report (the pinned fail-loud rule); callers MUST
    surface ``report.failures`` and ``report.located_fraction``.

    ``gold_frame`` (OI-341 R2) selects the mapping: ``"source"`` REMAPS source-file
    offsets by locating the span's text in canon (every pre-existing pack, unchanged);
    ``"canonical"`` VERIFIES the recorded offsets against the judgment's ``quote`` and
    never re-locates — the only mapping a real-corpus pack can have, since its sources are
    .mhtml/.pdf/scans that ``source_text_for`` cannot even read.
    """
    report = GoldMappingReport()
    mapped_queries: list[RetrievalQuery] = []
    canonical = gold_frame == "canonical"
    for query in queries:
        mapped: list[RelevanceJudgment] = []
        for j in query.judgments:
            report.total += 1
            if j.frame == "chunk":
                # M1: per-judgment override, used by the visual stratum in either pack frame.
                by_chunk = _verify_at_chunk(query, j, chunk_row_for, report)
                if by_chunk is not None:
                    mapped.append(by_chunk)
                continue
            if canonical:
                verified = _verify_at_offsets(query, j, canon_text_for, report)
                if verified is not None:
                    mapped.append(verified)
                continue
            reason = None
            loc: tuple[int, int] | None = None
            src = source_text_for(j.doc)
            if src is None:
                reason = "source file not found"
            elif not (0 <= j.char_start < j.char_end <= len(src)):
                reason = f"judged span out of range for source of length {len(src)}"
            else:
                span_text = src[j.char_start : j.char_end]
                canon = canon_text_for(j.doc)
                if canon is None:
                    reason = "no canonical text (document not ingested?)"
                else:
                    try:
                        loc = locate_span(canon, span_text)
                    except AmbiguousSpanError as exc:
                        loc = None
                        reason = str(exc.args[0])
                    else:
                        if loc is None:
                            reason = f"span not located in canonical text: {span_text[:80]!r}"
            # `loc is None` is implied by `reason is not None` on every path above; it is
            # spelled out so the located span below is unambiguously non-None.
            if reason is not None or loc is None:
                report.failures.append(
                    JudgmentFailure(
                        query_id=query.id,
                        doc=j.doc,
                        char_start=j.char_start,
                        char_end=j.char_end,
                        reason=reason or "span not located in canonical text",
                    )
                )
                continue
            report.located += 1
            # OI-502: model_copy (not a fresh judgment) so the oi341x stamps (chunk_language /
            # doc_language / chunk_kind) survive the source-frame remap too; every other field of
            # a source-frame judgment is unset, so pre-oi341x packs map exactly as before.
            mapped.append(j.model_copy(update={"char_start": loc[0], "char_end": loc[1]}))
        mapped_queries.append(query.model_copy(update={"judgments": mapped}))
    return mapped_queries, report


# ---------------------------------------------------------------------------
# derived-root discovery (canonical text artifacts)
# ---------------------------------------------------------------------------


def discover_derived_root(sample_sha256: str | None) -> Path:
    """Locate the derived/ tree holding the corpus DB's canonical text.

    Order: ``KM_EVAL_DERIVED_ROOT`` env; else the newest pytest E2E work dir
    (``/tmp/pytest-of-ai/pytest-*/km-e2e*/derived``) whose ``canon/`` contains
    ``sample_sha256``; else the km.toml ``[paths] derived``. Fails loud with
    the repopulation command when nothing matches.
    """
    from km.common.config import load_config
    from km.common.spanmap import canon_paths

    def has_sample(root: Path) -> bool:
        if sample_sha256 is None:
            return root.is_dir()
        return canon_paths(root, sample_sha256)[0].is_file()

    env_root = os.environ.get("KM_EVAL_DERIVED_ROOT")
    if env_root:
        root = Path(env_root)
        if has_sample(root):
            return root
        raise RuntimeError(
            f"KM_EVAL_DERIVED_ROOT={env_root} has no canonical text for the corpus DB"
        )
    candidates = sorted(
        Path("/tmp/pytest-of-ai").glob("pytest-*/km-e2e*/derived"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    cfg_derived = load_config().paths.get("derived")
    if cfg_derived:
        candidates.append(Path(cfg_derived))
    for root in candidates:
        if has_sample(root):
            return root
    raise RuntimeError(
        "no derived/ root with canonical text for the corpus DB found; repopulate with\n"
        "  set -a; source /etc/km/env; set +a\n"
        "  KM_E2E=1 .venv/bin/python -m pytest tests/integration/test_pipeline_e2e.py -q\n"
        "or point KM_EVAL_DERIVED_ROOT at the E2E work dir's derived/."
    )


# ---------------------------------------------------------------------------
# the adapter
# ---------------------------------------------------------------------------


class LiveRetrievalAdapter:
    """RetrievalAdapter over the real point path (arms + RRF + rerank).

    ``fused`` in the returned :class:`RetrievalResult` is the system's FULL
    final ranking: the reranked pool in rerank order (``selected`` is always a
    prefix of it) followed by the RRF-only tail beyond the rerank pool. The τ
    cutoff does not reorder, so ranking metrics (recall@k) are well defined.

    ``universe_size`` (per-arm dict, OI-3 item 3) and ``map_gold`` are
    duck-typed hooks the runner consumes for live retrieval adapters.
    """

    #: OI-428: ``retrieve`` opens DB connections (``run_point_path`` + the chunk-meta read), so it
    #: is NOT ``fanout_safe``; it declares the surge grading leg's form instead — the runner maps it
    #: through ``km.common.bounded_run`` after :meth:`prepare_fanout` (API-role pool >= k + 2).
    fanout_db_on_workers = True

    @property
    def fanout_aliases(self) -> tuple[str, ...]:
        """Every ADMITTED engine the point path touches; the width is the MIN of their caps.

        One rerank call per query (``km.retrieval.hybrid.run_point_path`` → ``llm.rerank(...)``,
        ``model="km-rerank"``) — TWO concurrent ones when the serving root's
        ``[retrieval.rerank_by_model."<root>"].query_mode`` is ``"per_passage_language"`` (sized
        by :func:`sized_fanout_width`, session 111 lane ppl) — and at most one
        ``generate_model()`` translation (``km.retrieval.rerank_translate.rerank_query_for``) for a
        ru query under ``"translate_ru_replace"`` (the retired ``rerank_translate_query = "ru"``)
        or an en/ru query under ``"per_passage_language"``. The two query embeds are
        dispatcher-EXEMPT (``[dispatch.engines]`` ``exempt = true``) and bound nothing.
        """
        from km.common.config import generate_model

        return ("km-rerank", generate_model(self.cfg))

    def __init__(
        self,
        *,
        corpus_root: str | Path,
        engine=None,
        cfg: dict | None = None,
        llm=None,
        derived_root: str | Path | None = None,
        gold_frame: str = "source",
    ) -> None:
        self.info = AdapterInfo(name="live", kind="live", version=LIVE_RETRIEVAL_VERSION)
        if corpus_root is None:
            raise ValueError("retrieval live adapter requires corpus_root (gold source files)")
        self.corpus_root = Path(corpus_root)
        self._engine = engine
        self._cfg = cfg
        self._llm = llm
        self._derived_root = Path(derived_root) if derived_root else None
        #: OI-341 R2 — the gold pack's own declared frame (SuiteManifest.gold_frame).
        self.gold_frame = gold_frame
        self._doc_index: dict[str, dict] | None = None  # gold doc -> {doc_id, sha256}
        self._sha_to_gold: dict[str, str] | None = None  # raw sha256 -> gold doc path
        self._canon_cache: dict[str, str | None] = {}
        #: chunk_id -> (text, char_start, char_end) | None — the chunk-frame verifier's cache.
        self._chunk_rows: dict[str, ChunkFrameRow | None] = {}
        self._chunk_meta: dict[UUID, tuple[str, int, int]] = {}
        self.last_mapping_report: GoldMappingReport | None = None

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
    def cfg(self) -> dict:
        if self._cfg is None:
            from km.common.config import load_config

            self._cfg = load_config().toml
        return self._cfg

    @property
    def llm(self):
        if self._llm is None:
            from km.common import gateway_ledger
            from km.common.llm import LLMClient
            from km.evalx.adapters_live_claims import _NoCacheLLM

            # Cache-immunity for the ONLY two model calls this suite makes: the point
            # path embeds the query (hybrid.py:184-185) and reranks the fused pool
            # (hybrid.py:248) — no generation at all. OI-118 (LiteLLM's embedding cache
            # returning another input's vector by list position) and OI-57 (two
            # measurements silently invalidated by gateway caching) are exactly this
            # route, so the eval asserts the buster itself rather than inheriting the
            # client default.
            self._llm = _NoCacheLLM(LLMClient(purpose=gateway_ledger.PURPOSE_EVAL))
        return self._llm

    # -------------------------------------------------------- OI-428 fan-out hooks

    def fanout_width(self, requested: int | None) -> tuple[int, dict[str, int], str]:
        """The fan-out width (:func:`sized_fanout_width`): the min dispatcher cap over
        :attr:`fanout_aliases`, km-rerank counted at its query mode's slots per unit (session 111 lane
        ppl); with that mode off nothing is read and k is the min cap."""
        return sized_fanout_width(self, self.cfg, requested)

    def fanout_pool_capacity(self) -> int | None:
        """Connections the fan-out's pool can carry (:func:`fanout_pool_capacity`)."""
        return fanout_pool_capacity(self._engine)

    def prepare_fanout(self, k: int) -> None:
        """CALLING thread, before any worker: a pool that carries ``k``, and every lazy member the
        WORKER path reads built — ``engine``, ``cfg``, ``llm`` and ``sha_to_gold`` (read by
        ``_chunk_meta_for`` from ``retrieve``), plus the lid.176 singleton.

        ``_docs()`` / ``derived_root()`` are NOT on the worker path: only ``map_gold`` (and
        ``canon_text_for`` under it) reads them, on the calling thread AFTER the predictions — so
        they are deliberately left lazy (``derived_root`` can raise, and warming it here would
        move that failure ahead of the predictions).
        """
        self._engine = fanout_engine(self._engine, k)
        _ = self.cfg
        _ = self.llm
        _ = self.sha_to_gold
        _warm_langdetect()

    # -------------------------------------------------------- doc / canon lookup

    @property
    def sha_to_gold(self) -> dict[str, str]:
        """Raw ``sha256`` → gold doc path, from the corpus manifest (may be empty)."""
        if self._sha_to_gold is None:
            self._sha_to_gold = corpus_sha_index(self.corpus_root)
        return self._sha_to_gold

    def _docs(self) -> dict[str, dict]:
        """Gold doc path → ``{doc_id, sha256}``, joined in TWO frames (T5, blocker 1).

        - **sha256 frame** (real corpus): corpus-manifest entries carry the raw
          file's sha256; ``km.documents.sha256`` is the content-addressed,
          reset-stable join key. Real-corpus docs have NO ``intake_relpath``
          (CLI submits record only ``meta.submit_path``), so without this frame
          the index was empty and every judgment dropped.
        - **intake_relpath frame** (synthetic corpus / watcher ingests):
          unchanged, and it wins on a key collision — for the synthetic corpus
          the two frames produce identical keys ("docs/" + relpath == the
          manifest path) over the same rows, so precedence is only defensive.
        """
        if self._doc_index is None:
            index: dict[str, dict] = {}
            shas = list(self.sha_to_gold)
            with self.engine.connect() as conn:
                if shas:
                    sha_rows = conn.execute(
                        text(
                            "SELECT doc_id, sha256 FROM km.documents"
                            " WHERE sha256 = ANY(:shas) AND status <> 'superseded'"
                        ),
                        {"shas": shas},
                    ).all()
                    for r in sha_rows:
                        index[self.sha_to_gold[r.sha256]] = {
                            "doc_id": r.doc_id,
                            "sha256": r.sha256,
                        }
                rows = conn.execute(
                    text(
                        "SELECT doc_id, sha256, meta ->> 'intake_relpath' AS rel"
                        "  FROM km.documents"
                        " WHERE meta ->> 'intake_relpath' IS NOT NULL"
                        "   AND status <> 'superseded'"
                    )
                ).all()
            for r in rows:
                index[gold_doc_for(r.rel)] = {"doc_id": r.doc_id, "sha256": r.sha256}
            self._doc_index = index
        return self._doc_index

    def derived_root(self) -> Path:
        if self._derived_root is None:
            docs = self._docs()
            sample = next(iter(docs.values()))["sha256"] if docs else None
            self._derived_root = discover_derived_root(sample)
        return self._derived_root

    def source_text_for(self, gold_doc: str) -> str | None:
        path = self.corpus_root / gold_doc
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    def canon_text_for(self, gold_doc: str) -> str | None:
        from km.common.spanmap import canon_paths, read_canon_file

        if gold_doc in self._canon_cache:
            return self._canon_cache[gold_doc]
        doc = self._docs().get(gold_doc)
        canon: str | None = None
        if doc is not None:
            canon_file, _ = canon_paths(self.derived_root(), doc["sha256"])
            try:
                canon = read_canon_file(canon_file)
            except OSError:
                canon = None
        self._canon_cache[gold_doc] = canon
        return canon

    def chunk_row_for(self, chunk_id: str) -> ChunkFrameRow | None:
        """``(text, char_start, char_end, kind, gold doc)`` — the chunk-frame verifier's reader.

        One bounded, pkey-keyed read per chunk, cached. No vector column is selected. ``kind`` and
        the document's gold path are read too so the verifier can refuse a non-visual chunk and a
        chunk that does not belong to the judgment's ``doc`` (re-review NEW-2/NEW-3).
        """
        if chunk_id in self._chunk_rows:
            return self._chunk_rows[chunk_id]
        row: ChunkFrameRow | None = None
        with self.engine.connect() as conn:
            found = conn.execute(
                text(
                    "SELECT c.text, c.char_start, c.char_end, c.kind, d.sha256"
                    "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
                    " WHERE c.chunk_id = CAST(:cid AS uuid)"
                ),
                {"cid": chunk_id},
            ).one_or_none()
        if found is not None:
            row = (
                found.text or "",
                int(found.char_start),
                int(found.char_end),
                str(found.kind),
                self.sha_to_gold.get(found.sha256),
            )
        self._chunk_rows[chunk_id] = row
        return row

    # -------------------------------------------------------- runner hooks

    def map_gold(self, queries: Sequence[RetrievalQuery]) -> list[RetrievalQuery]:
        """Runner hook: remap gold judgments to the canonical frame (fail-loud).

        The per-judgment failures + located fraction land in
        ``self.last_mapping_report`` and are logged; the tuning report persists
        them (no silent mis-scoring).
        """
        mapped, report = map_gold_to_canonical(
            queries,
            source_text_for=self.source_text_for,
            canon_text_for=self.canon_text_for,
            gold_frame=self.gold_frame,
            chunk_row_for=self.chunk_row_for,
        )
        self.last_mapping_report = report
        for f in report.failures:
            logger.warning(
                "gold judgment NOT locatable in canonical text: query=%s doc=%s [%d,%d): %s",
                f.query_id,
                f.doc,
                f.char_start,
                f.char_end,
                f.reason,
            )
        logger.info(
            "gold offset-frame mapping: %d/%d judgments located (%.1f%%)",
            report.located,
            report.total,
            100.0 * report.located_fraction,
        )
        return mapped

    @property
    def universe_size(self) -> dict[str, int]:
        """Per-arm retrievable-chunk counts (OI-3 item 3)."""
        with self.engine.connect() as conn:
            return retrievable_universe(conn)

    # -------------------------------------------------------- prediction path

    def _chunk_meta_for(self, chunk_ids: list[UUID]) -> dict[UUID, tuple[str, int, int]]:
        """chunk_id → (gold doc path, canonical char_start, char_end); cached."""
        missing = [c for c in chunk_ids if c not in self._chunk_meta]
        if missing:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(
                        "SELECT c.chunk_id, c.char_start, c.char_end,"
                        "       d.meta ->> 'intake_relpath' AS rel, d.sha256, c.doc_id"
                        "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
                        " WHERE c.chunk_id = ANY(:ids)"
                    ),
                    {"ids": missing},
                ).all()
            for r in rows:
                # intake_relpath frame first (synthetic), then the sha256 frame
                # (real corpus, T5 blocker 1). Docs in neither frame (e.g. EML
                # attachment children) can never match gold judgments; give
                # them a non-colliding sentinel.
                doc = (
                    gold_doc_for(r.rel)
                    if r.rel
                    else self.sha_to_gold.get(r.sha256) or f"unmapped:{r.doc_id}"
                )
                self._chunk_meta[r.chunk_id] = (doc, int(r.char_start), int(r.char_end))
        return {c: self._chunk_meta[c] for c in chunk_ids}

    def _judgments(self, chunk_ids: list[UUID]) -> list[RelevanceJudgment]:
        meta = self._chunk_meta_for(chunk_ids)
        return [
            RelevanceJudgment(doc=meta[c][0], char_start=meta[c][1], char_end=meta[c][2], grade=0)
            for c in chunk_ids
        ]

    def final_ranking(self, result: PointPathResult) -> list[UUID]:
        """Reranked pool in rerank order, then the RRF tail beyond the pool."""
        ranked = [r.chunk_id for r in result.reranked]
        pool = set(ranked)
        ranked.extend(f.chunk_id for f in result.fused if f.chunk_id not in pool)
        return ranked

    def retrieve(self, query: RetrievalQuery, k: int):  # noqa: ARG002 - k: full ranking returned
        from km.evalx.adapters import RetrievalArm, RetrievalResult

        result = run_point_path(self.engine, self.cfg, self.llm, query.query)
        assert_rerank_root(
            getattr(self, "_fanout_rerank_root", None),
            (getattr(result, "rerank_model", None) or {}).get("model_root"),
        )
        arms = [
            RetrievalArm(
                arm=name,  # type: ignore[arg-type]
                candidates=self._judgments([c.chunk_id for c in result.arms.get(name, [])]),
            )
            for name in _ARM_ORDER
        ]
        return RetrievalResult(arms=arms, fused=self._judgments(self.final_ranking(result)))
