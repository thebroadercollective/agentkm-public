"""codelabel CL-4 — the audited RELABEL ACT (owner ruling R-126-12 option B).

Plan of record: eval/reports/session-126/plans/codelabel/PLAN.txt r2 section 3.5 (B1-B3) and 3.6b,
amended by eval/reports/session-127/cl2/PLAN-FOLD-r3.txt F3 (``paragraph_context`` in the patch and
in C6). The owner's words (R-126-12): "a small audited relabel tool that fixes the labels in place and
re-extracts only the ~2,800 changed chunks, one job per document (~33,000 claims rebuilt; chunk ids
kept); the 4 documents whose chunk boundaries change take option A (full re-run)."

WHAT A DOCUMENT GETS (one transaction per document, :func:`apply_document`):

* the langdetect result under the LIVE rules, written by the stage's OWN writer
  (:func:`km.ingest.langdetect.write_langdetect_result`): ``documents.language``, the meta patch
  (``paragraph_langs``, ``paragraph_langs_raw``, ``paragraph_context`` and ``figures`` when present —
  :func:`km.ingest.langdetect.langdetect_patch`) and every gate_a_lang outcome through
  ``apply_quarantine`` (doc_regions);
* ``chunks.language`` UPDATEd on every chunk whose label MOVES (``chunks_tsv_trg`` re-fires on
  ``UPDATE OF language``) — the new label is what the PRODUCTION chunker assigns to the SAME span
  under the new meta (:func:`km.ingest.chunk.prepare_chunks`, the stage's own prepare);
* :func:`km.claims.reextract.reextract_chunks` over the moved chunks (plus any chunk a new region
  just hid), in the SAME transaction — the relabel and its re-extract commit or roll back together;
* ONE ``claims.relabel_languages`` audit row, and one line in the run's REVERT LEDGER (written and
  fsync'd BEFORE the commit; it carries the before-state, so :func:`revert_from_ledger` can undo
  the labels; captions ride in ``figures``, so the ledger is corpus text — keep it under a
  ``local-only/`` run-root directory).

THE POPULATION is computed AT RUN TIME (plan 3.5 B1), never from a frozen list. Every document with
canon is classified (:func:`plan_document`):

* ``current`` — its ``documents.meta`` already carries ``paragraph_context``: it was labelled by the
  CL-2+ langdetect stage (written on EVERY run since CL-2's deploy), i.e. by the live rules. The oi334
  Row 4 re-mint and every ingest since CL-2 pass through that stage, so they are EXCLUDED BY
  CONSTRUCTION (the stage's own write is the predicate) — and the dry run still recomputes them: a
  ``current`` document whose labels would move is reported as ``current_differs`` and never acted on;
* ``path_a`` — the production chunker produces DIFFERENT spans under the new labels: the chunk ids
  cannot be kept, so the document takes a FULL re-run (``quarantine.rerun(.., 'langdetect', ..)``,
  which cascades langdetect -> chunk -> embed -> extract);
* ``relabel`` — spans equal, at least one chunk label moves (labels + re-extract);
* ``meta_only`` — spans equal, no chunk moves, but the document label / meta / regions differ;
* ``unchanged`` / ``no_canon`` / ``busy`` (a queued or running job for the document) / ``hidden``
  (status not active|degraded) / ``refused_too_long`` (the chunker raises ChunkTooLong under the new
  labels: a full re-run would QUARANTINE a live document, so the act never does it) — not acted on.

PERSONAL REFUSAL (PUS-P1-R2, DESIGN §7.2 r2 #12): both :func:`relabel_languages` and :func:`revert_from_ledger`
refuse a personal database (``km.pus.guard.is_personal_db``) on a dry run and on apply, before any other guard.

APPLY GUARDS (:func:`relabel_languages`): ``current_database()`` must equal ``expect_db``; the system
phase must be ``ingestion`` (the re-extract goes to the extraction endpoints) and km-dispatch must
answer; a revert ledger path is required and must not exist yet. Each document is re-checked under a
row lock against a FINGERPRINT of its planned state: a document re-minted or relabelled after the plan
was read is skipped as ``stale``.

C6 (plan 7, extended by MAJOR-3c and PLAN-FOLD-r3 F3) — :func:`label_state`, :func:`cascade_label_state`
(the REAL langdetect -> chunk stage handlers run inside one ROLLED-BACK transaction),
:func:`compare_label_states`, :func:`tsv_mismatches`, :func:`claim_language_mismatches` and
:func:`regen_missing`. The rehearsal driver is ``scripts/codelabel/cl4_c6_rehearse.py``.

No model-plane call anywhere here: the act ENQUEUES extract jobs; the workers make the calls.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from km.common.jsonl import jsonl_lines
from km.pus.guard import is_personal_db, personal_refusal

logger = logging.getLogger(__name__)

AUDIT_ACTION = "claims.relabel_languages"
AUDIT_ACTION_REVERT = "claims.relabel_languages_revert"
#: The classes the act WRITES; everything else is reported only.
ACTIONABLE = ("relabel", "meta_only", "path_a")
CLASSES = (
    "relabel",
    "meta_only",
    "path_a",
    "unchanged",
    "current",
    "current_differs",
    "no_canon",
    "busy",
    "hidden",
    "refused_too_long",
)
#: The document statuses the act touches (a quarantined / rejected / in-flight document is not ours).
ACT_STATUSES = ("active", "degraded")
#: The meta keys whose EQUALITY C6 requires (``figures`` only when the document carries figures;
#: ``paragraph_flags`` — FA-19, session 142 — only when an ``fa`` paragraph is flagged;
#: ``ocr_lang_mismatch_admitted`` — R-147-25 / D-1750 — only when the English OCR-page exception admitted a page).
#: Every key ``langdetect_patch`` can write is here, so the ledger's before / absent record covers it and a
#: revert removes a key the act added (``tests/unit/claims/test_relabel_meta_keys.py``).
META_KEYS = (
    "paragraph_langs",
    "paragraph_langs_raw",
    "paragraph_context",
    "figures",
    "paragraph_flags",
    "ocr_lang_mismatch_admitted",
)
#: The CL-2+ langdetect stage writes this key on EVERY run: its presence is the "labelled by the live
#: rules" predicate that excludes re-minted documents by construction.
CURRENT_MARKER_KEY = "paragraph_context"
_MISSING = object()


class RelabelRefused(RuntimeError):
    """An apply guard refused (wrong database, wrong phase, dispatcher down, ledger problem)."""


# --------------------------------------------------------------------------- plan


@dataclass
class ChunkMove:
    chunk_id: str
    seq: int
    kind: str
    old: str
    new: str


@dataclass
class DocPlan:
    doc_id: str
    sha256: str
    source_type: str
    status: str
    klass: str
    old_language: str | None = None
    new_language: str | None = None
    meta_keys_changed: list[str] = field(default_factory=list)
    moves: list[ChunkMove] = field(default_factory=list)
    new_regions: list[list[Any]] = field(default_factory=list)
    fingerprint: str = ""
    detail: str = ""
    #: chunk ids (moved) the re-extract will take — visual chunks only when they hold claims
    reextract_ids: list[str] = field(default_factory=list)
    #: the langdetect result to write (not serialised: ``figures`` carries caption text)
    prep: Any = None

    def summary(self) -> dict:
        """Counts and ids only — never corpus text."""
        return {
            "doc_id": self.doc_id,
            "source_type": self.source_type,
            "class": self.klass,
            "from_language": self.old_language,
            "to_language": self.new_language,
            "meta_keys_changed": list(self.meta_keys_changed),
            "moves": [[m.chunk_id, m.old, m.new] for m in self.moves],
            "reextract": list(self.reextract_ids),
            "regions_added": [list(r) for r in self.new_regions],
            "detail": self.detail,
        }


def _norm_json(value: Any) -> Any:
    """JSON-normalise (tuples -> lists, keys -> str) so a Python value compares with a stored one."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


_DOC_SQL = text(
    "SELECT doc_id, sha256, source_type::text AS source_type, status::text AS status, language,"
    " meta, page_count, ext FROM km.documents WHERE doc_id = :d"
)
_DOC_LOCK_SQL = text(
    "SELECT doc_id, sha256, source_type::text AS source_type, status::text AS status, language,"
    " meta, page_count, ext FROM km.documents WHERE doc_id = :d FOR UPDATE"
)
_CHUNKS_SQL = text(
    "SELECT chunk_id, seq, kind, char_start, char_end, language, retrievable, page"
    " FROM km.chunks WHERE doc_id = :d ORDER BY seq"
)
_BUSY_SQL = text(
    "SELECT count(*) FROM km.jobs WHERE doc_id = :d AND status NOT IN ('done', 'failed')"
)
_REGIONS_SQL = text(
    "SELECT page_start, page_end, status, quarantine_code FROM km.doc_regions WHERE doc_id = :d"
)


def fingerprint(row: Any, chunks: Sequence[Any]) -> str:
    """A digest of exactly what the plan read: the document label, status, the C6 meta keys and every
    chunk's (id, seq, kind, span, label). A re-mint (new ids), a relabel or a langdetect run between
    plan and apply changes it."""
    meta = dict(row.meta or {})
    body = {
        "language": row.language,
        "status": row.status,
        "meta": {k: meta.get(k) for k in META_KEYS},
        "chunks": [
            [str(c.chunk_id), c.seq, c.kind, c.char_start, c.char_end, c.language] for c in chunks
        ],
    }
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def _span_key(kind: str, start: int, end: int) -> str:
    return f"{kind}:{start}:{end}"


def plan_document(conn: Connection, doc_id: Any, cfg: dict, ctx: Any) -> DocPlan:
    """Classify ONE document under the live rules (reads only). ``ctx`` is a StageContext (its
    ``config.toml`` is the EFFECTIVE view the workers use, its ``derived_dir`` the canon root)."""
    from km.common.spanmap import canon_paths
    from km.ingest.chunk import (
        ChunkDocInfo,
        QuarantinedRegion,
        _chunk_boundary_regions,
        prepare_chunks,
    )
    from km.ingest.langdetect import analyze_document, langdetect_patch

    row = conn.execute(_DOC_SQL, {"d": doc_id}).one()
    meta = dict(row.meta or {})
    plan = DocPlan(
        doc_id=str(row.doc_id),
        sha256=str(row.sha256),
        source_type=str(row.source_type),
        status=str(row.status),
        klass="unchanged",
        old_language=row.language,
    )
    if row.status not in ACT_STATUSES:
        plan.klass = "hidden"
        return plan
    if int(conn.execute(_BUSY_SQL, {"d": row.doc_id}).scalar_one()):
        plan.klass = "busy"
        return plan
    canon_txt, _ = canon_paths(Path(ctx.derived_dir), str(row.sha256))
    if not canon_txt.exists():
        plan.klass = "no_canon"
        return plan
    chunks = conn.execute(_CHUNKS_SQL, {"d": row.doc_id}).all()
    plan.fingerprint = fingerprint(row, chunks)

    figures = meta.get("figures")
    prep = analyze_document(
        str(row.sha256),
        ctx.derived_dir,
        cfg,
        figures=figures if isinstance(figures, list) else None,
    )
    plan.prep = prep
    plan.new_language = prep.doc_language
    patch = langdetect_patch(prep)
    plan.meta_keys_changed = [
        k for k in patch if _norm_json(patch[k]) != _norm_json(meta.get(k, None)) or k not in meta
    ]
    existing = {
        (r.page_start, r.page_end, r.quarantine_code)
        for r in conn.execute(_REGIONS_SQL, {"d": row.doc_id}).all()
        if r.status == "quarantined"
    }
    for o in prep.outcomes:
        ps, pe = o.pages if o.pages else (None, None)
        if (ps, pe, o.code) not in existing:
            plan.new_regions.append([o.code, ps, pe])

    # The chunker's view AFTER the langdetect write: the new label + meta, and the region rows the
    # boundary read would then see (the stored ones plus the new outcomes').
    info = ChunkDocInfo(
        doc_id=row.doc_id,
        sha256=str(row.sha256),
        source_type=str(row.source_type),
        language=str(prep.doc_language or "und"),
        meta={**meta, **patch},
        page_count=row.page_count,
        ext=str(row.ext or ""),
    )
    regions = list(_chunk_boundary_regions(conn, row.doc_id))
    regions += [QuarantinedRegion(ps, pe, code) for code, ps, pe in plan.new_regions]
    cprep = prepare_chunks(info, ctx, regions=regions)
    if cprep.too_long is not None:
        plan.klass = "refused_too_long"
        plan.detail = "ChunkTooLong under the new labels"
        return plan

    stored = [(c.seq, c.kind, c.char_start, c.char_end) for c in chunks]
    drafted = [(d.seq, d.kind, d.char_start, d.char_end) for d in cprep.drafts]
    is_current = CURRENT_MARKER_KEY in meta
    if stored != drafted:
        plan.klass = "current_differs" if is_current else "path_a"
        plan.detail = f"spans differ: stored {len(stored)} chunks, drafted {len(drafted)}"
        return plan
    for c, d in zip(chunks, cprep.drafts, strict=True):
        if str(c.language) != str(d.language):
            plan.moves.append(
                ChunkMove(str(c.chunk_id), c.seq, c.kind, str(c.language), d.language)
            )
    lang_changed = row.language != prep.doc_language
    differs = bool(plan.moves or plan.meta_keys_changed or lang_changed or plan.new_regions)
    if is_current:
        plan.klass = "current_differs" if differs else "current"
        return plan
    # Review r1 MINOR-4: a NEW region will clear `retrievable` on the chunks of its pages (apply_quarantine's
    # page-range hide); a full cascade re-chunks them hidden and re-extracts nothing there, so the act re-extracts
    # them too — PROJECTED here, so a meta_only document that gains a region shows its job in the dry run.
    # (apply_document still recomputes the set under the lock, from the rows the hide actually changed.)
    from km.ingest.chunk import _covers_page

    new_regs = [QuarantinedRegion(ps, pe, code) for code, ps, pe in plan.new_regions]
    hidden_proj = [
        str(c.chunk_id)
        for c in chunks
        if c.retrievable and c.page is not None and any(_covers_page(r, c.page) for r in new_regs)
    ]
    moved_rx: list[str] = []
    if plan.moves:
        holding = _claim_holding_chunks(conn, [m.chunk_id for m in plan.moves])
        moved_rx = [m.chunk_id for m in plan.moves if m.kind != "visual" or m.chunk_id in holding]
    plan.reextract_ids = sorted(set(moved_rx) | set(hidden_proj))
    if plan.moves:
        plan.klass = "relabel"
    elif differs:
        plan.klass = "meta_only"
    else:
        plan.klass = "unchanged"
    return plan


def _claim_holding_chunks(conn: Connection, chunk_ids: Sequence[str]) -> set[str]:
    if not chunk_ids:
        return set()
    rows = conn.execute(
        text(
            "SELECT DISTINCT chunk_id::text FROM km.claims WHERE chunk_id = ANY(CAST(:c AS uuid[]))"
            " UNION SELECT chunk_id::text FROM km.chunk_extractions"
            " WHERE chunk_id = ANY(CAST(:c AS uuid[]))"
        ),
        {"c": list(chunk_ids)},
    ).scalars()
    return set(rows)


# --------------------------------------------------------------------------- intersections


@dataclass
class Intersections:
    """MINOR-5 of the plan: what the re-mint touches (dry-run counts, by key)."""

    claims_on_moved: int = 0
    live_claims_on_moved: int = 0
    entities: int = 0
    entities_with_page: int = 0
    open_tensions: int = 0
    watched_entities: int = 0
    watched_claims: int = 0
    path_a_claims: int = 0
    path_a_entities: int = 0
    #: claims on moved figure-text spans of claim-eligible documents whose NEW cell is not failing:
    #: re-minted, they are held by 'figure_text' alone (the q11 trigger's projection; REPORT-ONLY —
    #: a re-extraction is a model re-run, so the post-act count is never expected to EQUAL it)
    projected_figure_text_alone: int = 0
    pack_files: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _intersections(
    conn: Connection,
    plans: Sequence[DocPlan],
    derived_dir: Path,
    *,
    watch_entities: Sequence[str] = (),
    pack_roots: Sequence[Path] = (),
) -> Intersections:
    from km.claims.figure_text import figure_text_spans, span_in_figure_text
    from km.claims.strata import CLAIM_ELIGIBLE_SOURCE_TYPES, stratum_failing
    from km.common.spanmap import canon_paths, read_canon_file

    out = Intersections()
    moved = [m.chunk_id for p in plans if p.klass == "relabel" for m in p.moves]
    path_a = [p.doc_id for p in plans if p.klass == "path_a"]
    claim_ids: set[str] = set()
    if moved:
        rows = conn.execute(
            text(
                "SELECT c.claim_id, c.entity_id::text AS entity_id, c.superseded_by, c.chunk_id::text"
                " AS chunk_id, c.char_start, c.char_end, c.doc_id::text AS doc_id"
                " FROM km.claims c WHERE c.chunk_id = ANY(CAST(:c AS uuid[]))"
            ),
            {"c": moved},
        ).all()
        out.claims_on_moved = len(rows)
        out.live_claims_on_moved = sum(1 for r in rows if r.superseded_by is None)
        ents = sorted({r.entity_id for r in rows})
        out.entities = len(ents)
        claim_ids = {r.claim_id for r in rows}
        if ents:
            out.entities_with_page = int(
                conn.execute(
                    text(
                        "SELECT count(*) FROM km.pages WHERE kind = 'entity'"
                        " AND entity_id = ANY(CAST(:e AS uuid[]))"
                    ),
                    {"e": ents},
                ).scalar_one()
            )
        if claim_ids:
            out.open_tensions = int(
                conn.execute(
                    text(
                        "SELECT count(*) FROM km.tensions WHERE status = 'open'"
                        " AND pole_claims && CAST(:c AS text[])"
                    ),
                    {"c": sorted(claim_ids)},
                ).scalar_one()
            )
        watch = set(watch_entities)
        if watch:
            hit = [r for r in rows if r.entity_id in watch]
            out.watched_entities = len({r.entity_id for r in hit})
            out.watched_claims = len(hit)
        # the figure_text projection, per document
        new_label = {m.chunk_id: m.new for p in plans if p.klass == "relabel" for m in p.moves}
        by_doc: dict[str, list[Any]] = {}
        for r in rows:
            by_doc.setdefault(r.doc_id, []).append(r)
        plan_by_doc = {p.doc_id: p for p in plans}
        failing: dict[str, bool] = {}
        for did, rs in by_doc.items():
            p = plan_by_doc[did]
            if p.source_type not in CLAIM_ELIGIBLE_SOURCE_TYPES:
                continue
            canon, _ = canon_paths(derived_dir, p.sha256)
            spans = figure_text_spans(read_canon_file(canon))
            for r in rs:
                if r.superseded_by is not None:
                    continue
                if not span_in_figure_text(r.char_start, r.char_end, spans):
                    continue
                code = new_label[r.chunk_id]
                if code not in failing:
                    failing[code] = stratum_failing(conn, code)
                if not failing[code]:
                    out.projected_figure_text_alone += 1
    if path_a:
        out.path_a_claims = int(
            conn.execute(
                text("SELECT count(*) FROM km.claims WHERE doc_id = ANY(CAST(:d AS uuid[]))"),
                {"d": path_a},
            ).scalar_one()
        )
        out.path_a_entities = int(
            conn.execute(
                text(
                    "SELECT count(DISTINCT entity_id) FROM km.claims"
                    " WHERE doc_id = ANY(CAST(:d AS uuid[]))"
                ),
                {"d": path_a},
            ).scalar_one()
        )
    if pack_roots and claim_ids:
        out.pack_files = count_claim_ids_in_files(claim_ids, pack_roots)
    return out


_HEX64 = re.compile(r"\b[0-9a-f]{64}\b")


def count_claim_ids_in_files(
    claim_ids: Iterable[str], roots: Sequence[Path], *, max_bytes: int = 64 << 20
) -> dict[str, int]:
    """Per file under ``roots``: how many of ``claim_ids`` it names (a claim-id-keyed sample goes stale
    where its claim is re-minted). Counts only; a binary or oversized file is skipped."""
    ids = set(claim_ids)
    out: dict[str, int] = {}
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            try:
                if path.stat().st_size > max_bytes:
                    continue
                body = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            n = len(ids & set(_HEX64.findall(body)))
            if n:
                out[str(path)] = n
    return out


# --------------------------------------------------------------------------- apply


class _Stale(Exception):
    pass


def _ledger_write(fh: Any, entry: dict) -> None:
    fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    fh.flush()
    os.fsync(fh.fileno())


def apply_document(
    conn: Connection,
    plan: DocPlan,
    cfg: dict,
    *,
    actor: str,
    reason: str,
    ledger: Any | None,
) -> dict:
    """Write ONE planned document in the CALLER's transaction. Returns a small result dict;
    ``result`` is ``applied``, ``stale`` or ``busy`` (nothing written for the last two)."""
    from km.claims.reextract import reextract_chunks
    from km.ingest.langdetect import write_langdetect_result
    from km.ingest.quarantine import rerun

    if plan.klass not in ACTIONABLE:
        raise ValueError(f"apply_document: class {plan.klass!r} is not actionable")
    row = conn.execute(_DOC_LOCK_SQL, {"d": plan.doc_id}).one()
    chunks = conn.execute(_CHUNKS_SQL, {"d": plan.doc_id}).all()
    if fingerprint(row, chunks) != plan.fingerprint or row.status not in ACT_STATUSES:
        return {"doc_id": plan.doc_id, "result": "stale"}
    if int(conn.execute(_BUSY_SQL, {"d": plan.doc_id}).scalar_one()):
        return {"doc_id": plan.doc_id, "result": "busy"}
    meta = dict(row.meta or {})
    before = {
        "language": row.language,
        "meta": {k: meta[k] for k in META_KEYS if k in meta},
        "absent": [k for k in META_KEYS if k not in meta],
        "chunks": {m.chunk_id: m.old for m in plan.moves},
    }
    ref: dict[str, Any] = {**plan.summary(), "reason": reason, "fingerprint": plan.fingerprint}

    if plan.klass == "path_a":
        rerun(conn, uuid.UUID(plan.doc_id), "langdetect", actor)
        audit_id = _audit(conn, actor, AUDIT_ACTION, ref)
        if ledger is not None:
            _ledger_write(
                ledger,
                {"doc_id": plan.doc_id, "class": "path_a", "audit_id": audit_id, "before": before},
            )
        return {"doc_id": plan.doc_id, "result": "applied", "class": "path_a", "jobs": 1}

    retr_before = {str(c.chunk_id): bool(c.retrievable) for c in chunks}
    write_langdetect_result(conn, uuid.UUID(plan.doc_id), plan.prep)
    for m in plan.moves:
        done = conn.execute(
            text("UPDATE km.chunks SET language = :new WHERE chunk_id = :c AND language = :old"),
            {"new": m.new, "c": m.chunk_id, "old": m.old},
        ).rowcount
        if done != 1:
            raise _Stale(f"chunk {m.chunk_id} moved under the lock")
    # A NEW region (gate_a_lang outcome) cleared `retrievable` on the chunks of its pages: a full
    # cascade would re-chunk them hidden and re-extract nothing there, so their claims go too.
    hidden_now = [
        str(r.chunk_id)
        for r in conn.execute(
            text("SELECT chunk_id, retrievable FROM km.chunks WHERE doc_id = :d"),
            {"d": plan.doc_id},
        ).all()
        if retr_before.get(str(r.chunk_id)) and not r.retrievable
    ]
    reextract_ids = sorted(set(plan.reextract_ids) | set(hidden_now))
    losing = sorted(
        set(
            conn.execute(
                text(
                    "SELECT DISTINCT entity_id::text FROM km.claims"
                    " WHERE chunk_id = ANY(CAST(:c AS uuid[]))"
                ),
                {"c": reextract_ids},
            ).scalars()
        )
    )
    n = reextract_chunks(conn, cfg, uuid.UUID(plan.doc_id), reextract_ids, actor=actor)
    ref["reextract"] = reextract_ids
    ref["hidden_by_new_region"] = hidden_now
    ref["entities_losing_claims"] = len(losing)
    audit_id = _audit(conn, actor, AUDIT_ACTION, ref)
    if ledger is not None:
        _ledger_write(
            ledger,
            {
                "doc_id": plan.doc_id,
                "class": plan.klass,
                "audit_id": audit_id,
                "before": before,
                "after": {
                    "language": plan.new_language,
                    "chunks": {m.chunk_id: m.new for m in plan.moves},
                },
                "reextract": reextract_ids,
                "regions_added": plan.new_regions,
                "entities_losing_claims": losing,
            },
        )
    return {
        "doc_id": plan.doc_id,
        "result": "applied",
        "class": plan.klass,
        "jobs": 1 if n else 0,
        "reextracted": n,
        "entities_losing_claims": losing,
    }


def _audit(conn: Connection, actor: str, action: str, ref: dict) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) "
                "VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
            ),
            {"actor": actor, "action": action, "ref": json.dumps(ref, default=str)},
        ).scalar_one()
    )


# --------------------------------------------------------------------------- the act


@dataclass
class RelabelReport:
    mode: str = "dry-run"
    database: str = ""
    population: int = 0
    by_class: Counter = field(default_factory=Counter)
    doc_moves: Counter = field(default_factory=Counter)  # (source_type, from, to)
    chunk_moves: Counter = field(default_factory=Counter)  # (source_type, from, to)
    path_a: list[str] = field(default_factory=list)
    current_differs: list[str] = field(default_factory=list)
    projected_jobs: int = 0
    intersections: dict = field(default_factory=dict)
    code_attr: dict = field(default_factory=dict)
    applied: Counter = field(default_factory=Counter)
    jobs_enqueued: int = 0
    timings_s: dict = field(default_factory=dict)
    documents: list[dict] = field(default_factory=list)
    #: per applied document: result, class, jobs, reextracted, entities_losing_claims (ids only)
    applied_docs: list[dict] = field(default_factory=list)
    #: doc_id -> class for EVERY planned document (ids only): the runline asserts that a re-mint
    #: list is wholly 'current' (excluded by construction) from this map
    classes: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "database": self.database,
            "population": self.population,
            "by_class": dict(sorted(self.by_class.items())),
            "doc_moves": {"|".join(k): v for k, v in sorted(self.doc_moves.items())},
            "chunk_moves": {"|".join(k): v for k, v in sorted(self.chunk_moves.items())},
            "path_a": list(self.path_a),
            "current_differs": list(self.current_differs),
            "projected_jobs": self.projected_jobs,
            "intersections": self.intersections,
            "code_attr": self.code_attr,
            "applied": dict(sorted(self.applied.items())),
            "jobs_enqueued": self.jobs_enqueued,
            "timings_s": self.timings_s,
            "documents": self.documents,
            "applied_docs": self.applied_docs,
            "classes": dict(sorted(self.classes.items())),
        }


def relabel_languages(
    engine: Engine,
    config: Any,
    ctx: Any,
    *,
    apply: bool,
    actor: str,
    reason: str,
    expect_db: str | None,
    ledger_path: Path | None = None,
    doc_ids: Sequence[Any] | None = None,
    limit: int | None = None,
    code_attr: bool = True,
    watch_entities: Sequence[str] = (),
    pack_roots: Sequence[Path] = (),
    dispatcher_check: Callable[[Any], bool],
    statement_timeout: str = "60s",
    progress: Callable[[str], None] | None = None,
) -> RelabelReport:
    """The audited act. DRY-RUN by default: every read in short READ ONLY transactions, nothing
    written (the code-attribute backfill is dry too). ``apply=True`` runs the guards, then the
    code-attribute backfill (B3, store-wide, once), then ONE transaction per actionable document
    (:func:`apply_document`), then re-plans the backfill to prove 0 rows remain (C7 on its writes).

    ``config`` is the loaded :class:`~km.common.config.Config` (phase, dispatcher URL); ``ctx`` a
    StageContext whose ``config.toml`` is the EFFECTIVE view the workers use. ``dispatcher_check``
    answers "does km-dispatch answer a healthy status for this phase" (the CLI passes the worker
    start-up probe's shape, ``km.cli.main._dispatcher_answers``; a status read, never a model call)."""
    from km.common.config import system_phase
    from km.ingest.code_attr import backfill_code_attr

    rep = RelabelReport(mode="apply" if apply else "dry-run")
    cfg = ctx.config.toml
    with engine.connect() as conn:
        rep.database = str(conn.execute(text("SELECT current_database()")).scalar_one())
        personal = is_personal_db(conn)
        conn.rollback()
    # PUS-P1-R2 (DESIGN §7.2 r2 #12): corpus-only, refused before any other guard or read
    if personal:
        raise RelabelRefused(personal_refusal("relabel-languages", rep.database))
    if expect_db is not None and rep.database != expect_db:
        raise RelabelRefused(
            f"current_database() is {rep.database!r}, --expect-db said {expect_db!r}"
        )
    if apply:
        if expect_db is None:
            raise RelabelRefused(
                "--apply needs --expect-db (the database is asserted, never assumed)"
            )
        if not reason.strip():
            raise RelabelRefused("--apply needs --reason (recorded on every audit row)")
        if ledger_path is None:
            raise RelabelRefused("--apply needs --ledger (the revert ledger, under local-only/)")
        if ledger_path.exists():
            raise RelabelRefused(f"ledger {ledger_path} exists: one ledger per run, never appended")
        phase = system_phase(config)
        if phase != "ingestion":
            raise RelabelRefused(
                f"[system].phase is {phase!r}: the re-extract goes to the extraction endpoints, so "
                "the act runs in the ingestion phase only"
            )
        if not dispatcher_check(config):
            raise RelabelRefused("km-dispatch did not answer a healthy /status for this phase")

    say = progress or (lambda _m: None)
    scoped = [uuid.UUID(str(d)) for d in doc_ids] if doc_ids is not None else None
    t0 = time.monotonic()
    if code_attr:
        # store-wide (B3) unless the run is restricted to named documents (a rehearsal)
        bf = backfill_code_attr(engine, ctx.derived_dir, apply=apply, doc_ids=scoped)
        rep.code_attr = {
            "changes": bf.changes,
            "rows_written": bf.rows_written,
            "batches": bf.batches,
            "vacuumed": bf.vacuumed,
            "docs_without_canon": bf.docs_without_canon,
            "by_source_type": dict(bf.by_source_type),
            "elapsed_s": round(bf.elapsed_s, 3),
        }
        if apply:
            again = backfill_code_attr(engine, ctx.derived_dir, apply=False, doc_ids=scoped)
            rep.code_attr["remaining_after_apply"] = again.changes
    rep.timings_s["code_attr"] = round(time.monotonic() - t0, 3)

    t1 = time.monotonic()
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        if doc_ids is not None:
            ids = [str(d) for d in doc_ids]
        else:
            ids = [
                str(d)
                for d in conn.execute(
                    text("SELECT doc_id FROM km.documents ORDER BY doc_id")
                ).scalars()
            ]
        conn.rollback()
    if limit is not None:
        ids = ids[:limit]
    rep.population = len(ids)
    plans: list[DocPlan] = []
    for i, did in enumerate(ids):
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(
                text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout}
            )
            plan = plan_document(conn, did, cfg, ctx)
            conn.rollback()
        plans.append(plan)
        rep.classes[plan.doc_id] = plan.klass
        rep.by_class[plan.klass] += 1
        if plan.klass == "path_a":
            rep.path_a.append(plan.doc_id)
        if plan.klass == "current_differs":
            rep.current_differs.append(plan.doc_id)
        if plan.klass in ("relabel", "meta_only") and plan.old_language != plan.new_language:
            rep.doc_moves[(plan.source_type, str(plan.old_language), str(plan.new_language))] += 1
        if plan.klass == "relabel":
            for m in plan.moves:
                rep.chunk_moves[(plan.source_type, m.old, m.new)] += 1
        if (i + 1) % 50 == 0:
            say(f"planned {i + 1}/{len(ids)}")
    # one extract job per relabel / meta_only document with a re-extract set (moved chunks + chunks a NEW region
    # will hide, review r1 MINOR-4), plus one full re-run per path-A document
    rep.projected_jobs = sum(
        1
        for p in plans
        if (p.klass in ("relabel", "meta_only") and p.reextract_ids) or p.klass == "path_a"
    )
    rep.timings_s["plan"] = round(time.monotonic() - t1, 3)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(
            text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout}
        )
        rep.intersections = _intersections(
            conn,
            plans,
            Path(ctx.derived_dir),
            watch_entities=watch_entities,
            pack_roots=pack_roots,
        ).as_dict()
        conn.rollback()
    rep.documents = [p.summary() for p in plans if p.klass in ACTIONABLE + ("current_differs",)]
    if not apply:
        return rep

    t2 = time.monotonic()
    assert ledger_path is not None
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("x", encoding="utf-8") as fh:
        for plan in plans:
            if plan.klass not in ACTIONABLE:
                continue
            try:
                with engine.begin() as conn:
                    conn.execute(
                        text("SELECT set_config('statement_timeout', :t, true)"),
                        {"t": statement_timeout},
                    )
                    got = apply_document(conn, plan, cfg, actor=actor, reason=reason, ledger=fh)
            except _Stale:
                got = {"doc_id": plan.doc_id, "result": "stale"}
            rep.applied[got["result"] if got["result"] != "applied" else got["class"]] += 1
            rep.jobs_enqueued += int(got.get("jobs", 0))
            rep.applied_docs.append(got)
    rep.timings_s["apply"] = round(time.monotonic() - t2, 3)
    return rep


# --------------------------------------------------------------------------- revert


def revert_from_ledger(
    engine: Engine,
    cfg: dict,
    ledger_path: Path,
    *,
    apply: bool,
    actor: str,
    reason: str,
    config: Any = None,
    dispatcher_check: Callable[[Any], bool] | None = None,
) -> Counter:
    """Undo the LABELS a relabel run wrote, from its ledger (dry-run by default).

    ``apply=True`` carries the forward act's guards (review r1 MINOR-3) — it ENQUEUES extract jobs too: refused
    (:class:`RelabelRefused`) unless ``config``'s system phase is ``ingestion`` and ``dispatcher_check(config)`` is
    true. A ``meta_only`` entry has an empty ``after.chunks`` (it moved no chunk label), so its divergence check is the
    document label alone — nothing else was written for it (review r1 NIT-2).

    Per ``relabel`` / ``meta_only`` entry, in one transaction: refuse the document (``diverged``)
    unless its current label and every moved chunk's label still equal the ledger's AFTER state;
    else restore ``documents.language``, each meta key (a key absent before is removed) and every
    moved chunk's label, and re-extract the moved chunks again (:func:`reextract_chunks`) — the
    re-minted claims follow the restored labels. Regions the run added are NOT removed (releasing a
    quarantined region is a human act: ``km ingest force-accept``); a ``path_a`` entry was a full
    re-run and is reported, never reverted. One ``claims.relabel_languages_revert`` audit row per
    reverted document."""
    from km.claims.reextract import reextract_chunks
    from km.common.config import system_phase

    with engine.connect() as conn:
        database = str(conn.execute(text("SELECT current_database()")).scalar_one())
        personal = is_personal_db(conn)
        conn.rollback()
    # PUS-P1-R2 (DESIGN §7.2 r2 #12): corpus-only, refused before any other guard or read
    if personal:
        raise RelabelRefused(personal_refusal("relabel-languages --revert", database))
    if apply:
        if config is None or dispatcher_check is None:
            raise RelabelRefused("--revert --apply needs the config and the dispatcher probe")
        phase = system_phase(config)
        if phase != "ingestion":
            raise RelabelRefused(
                f"[system].phase is {phase!r}: the revert re-extracts through the extraction endpoints, so "
                "it runs in the ingestion phase only"
            )
        if not dispatcher_check(config):
            raise RelabelRefused("km-dispatch did not answer a healthy /status for this phase")
    out: Counter = Counter()
    entries = [
        json.loads(line)
        for line in jsonl_lines(ledger_path.read_text(encoding="utf-8"))
        if line.strip()
    ]
    for e in entries:
        if e.get("class") not in ("relabel", "meta_only"):
            out["not_revertible_" + str(e.get("class"))] += 1
            continue
        with engine.begin() as conn:
            row = conn.execute(_DOC_LOCK_SQL, {"d": e["doc_id"]}).one_or_none()
            if row is None:
                out["missing"] += 1
                continue
            after = e.get("after") or {}
            ok = row.language == after.get("language")
            cur = {
                str(r.chunk_id): r.language
                for r in conn.execute(_CHUNKS_SQL, {"d": e["doc_id"]}).all()
            }
            ok = ok and all(
                cur.get(cid) == lang for cid, lang in (after.get("chunks") or {}).items()
            )
            if not ok:
                out["diverged"] += 1
                conn.rollback()
                continue
            if int(conn.execute(_BUSY_SQL, {"d": e["doc_id"]}).scalar_one()):
                out["busy"] += 1  # its re-extract chain is still running: revert after it drains
                conn.rollback()
                continue
            if not apply:
                out["would_revert"] += 1
                conn.rollback()
                continue
            before = e["before"]
            patch = dict(before.get("meta") or {})
            conn.execute(
                text(
                    "UPDATE km.documents SET language = :lang,"
                    " meta = (meta - CAST(:absent AS text[])) || CAST(:patch AS jsonb)"
                    " WHERE doc_id = :d"
                ),
                {
                    "lang": before.get("language"),
                    "absent": list(before.get("absent") or []),
                    "patch": json.dumps(patch, ensure_ascii=False),
                    "d": e["doc_id"],
                },
            )
            moved = before.get("chunks") or {}
            for cid, lang in moved.items():
                conn.execute(
                    text("UPDATE km.chunks SET language = :l WHERE chunk_id = :c"),
                    {"l": lang, "c": cid},
                )
            n = reextract_chunks(conn, cfg, uuid.UUID(e["doc_id"]), list(moved), actor=actor)
            _audit(
                conn,
                actor,
                AUDIT_ACTION_REVERT,
                {
                    "doc_id": e["doc_id"],
                    "reason": reason,
                    "relabel_audit_id": e.get("audit_id"),
                    "chunks_restored": len(moved),
                    "reextracted": n,
                    "regions_left_in_place": e.get("regions_added") or [],
                },
            )
            out["reverted"] += 1
    return out


# --------------------------------------------------------------------------- C6


def label_state(conn: Connection, doc_id: Any) -> dict:
    """What C6 compares, keyed by SPAN (a cascade re-mints chunk ids): the document label, the meta
    keys, every chunk's label and ``retrievable``, the doc_regions rows."""
    row = conn.execute(_DOC_SQL, {"d": doc_id}).one()
    meta = dict(row.meta or {})
    chunks = conn.execute(_CHUNKS_SQL, {"d": doc_id}).all()
    return {
        "language": row.language,
        "meta": {k: _norm_json(meta[k]) for k in META_KEYS if k in meta},
        "chunks": {_span_key(c.kind, c.char_start, c.char_end): c.language for c in chunks},
        "retrievable": {
            _span_key(c.kind, c.char_start, c.char_end): bool(c.retrievable) for c in chunks
        },
        "regions": sorted(
            [r.page_start, r.page_end, r.status, r.quarantine_code]
            for r in conn.execute(_REGIONS_SQL, {"d": doc_id}).all()
        ),
    }


def cascade_label_state(engine: Engine, ctx: Any, doc_id: Any) -> dict:
    """The FULL langdetect -> chunk cascade's result for ``doc_id``, computed by the REAL stage
    handlers' commits inside ONE transaction that is ROLLED BACK (the database is left as it was).

    Langdetect's prepare is the stage's own (it reads only the sha and ``figures``, which its commit
    does not change); the chunk prepare is ``prepare_chunks`` over the document row and region rows
    read on THIS connection — what the stage's prepare reads once langdetect has committed."""
    from km.ingest.chunk import (
        ChunkHandler,
        _chunk_boundary_regions,
        _load_doc,
        prepare_chunks,
    )
    from km.ingest.langdetect import LangdetectHandler
    from km.orchestrator.core import Job

    did = uuid.UUID(str(doc_id))

    def job(stage: str) -> Job:
        return Job(job_id=0, stage=stage, doc_id=did, payload={}, attempts=1, priority=5)

    lprep = LangdetectHandler().prepare(job("langdetect"), ctx)
    conn = engine.connect()
    try:
        trans = conn.begin()
        try:
            LangdetectHandler().commit(conn, job("langdetect"), ctx, lprep)
            cprep = prepare_chunks(
                _load_doc(did, conn), ctx, regions=_chunk_boundary_regions(conn, did)
            )
            ChunkHandler().commit(conn, job("chunk"), ctx, cprep)
            return label_state(conn, did)
        finally:
            trans.rollback()
    finally:
        conn.close()


def compare_label_states(act: dict, cascade: dict) -> list[str]:
    """C6's equality on every key. Returns the mismatching keys (names and counts — never text)."""
    bad: list[str] = []
    if act["language"] != cascade["language"]:
        bad.append(f"documents.language {act['language']} != {cascade['language']}")
    for k in sorted(set(act["meta"]) | set(cascade["meta"])):
        if act["meta"].get(k, _MISSING) != cascade["meta"].get(k, _MISSING):
            bad.append(f"meta.{k}")
    if set(act["chunks"]) != set(cascade["chunks"]):
        bad.append("chunk spans differ")
    diff = [s for s in act["chunks"] if cascade["chunks"].get(s) != act["chunks"][s]]
    if diff:
        bad.append(f"chunks.language differs on {len(diff)} span(s)")
    rdiff = [
        s for s in act["retrievable"] if cascade["retrievable"].get(s) != act["retrievable"][s]
    ]
    if rdiff:
        bad.append(f"chunks.retrievable differs on {len(rdiff)} span(s)")
    if act["regions"] != cascade["regions"]:
        bad.append("doc_regions differ")
    return bad


def tsv_mismatches(conn: Connection, chunk_ids: Sequence[Any]) -> list[str]:
    """Chunk ids whose STORED tsv differs from what ``chunks_tsv_trg`` computes for the stored
    (text, language) NOW. The trigger itself recomputes it: ``UPDATE ... SET language = language``
    inside a SAVEPOINT that is rolled back — no copy of the trigger's logic to drift. Needs a
    writable transaction (a clone / test database)."""
    out: list[str] = []
    for cid in chunk_ids:
        stored = conn.execute(
            text("SELECT tsv::text FROM km.chunks WHERE chunk_id = :c"), {"c": cid}
        ).scalar_one()
        sp = conn.begin_nested()
        try:
            fired = conn.execute(
                text(
                    "UPDATE km.chunks SET language = language WHERE chunk_id = :c"
                    " RETURNING tsv::text"
                ),
                {"c": cid},
            ).scalar_one()
        finally:
            sp.rollback()
        if fired != stored:
            out.append(str(cid))
    return out


def claim_language_mismatches(conn: Connection, doc_id: Any) -> dict[str, int]:
    """Live claims of the document whose language is not their chunk's, and supersession pointers
    that dangle (a relink that was never restored nor orphaned)."""
    wrong = int(
        conn.execute(
            text(
                "SELECT count(*) FROM km.claims c JOIN km.chunks k ON k.chunk_id = c.chunk_id"
                " WHERE c.doc_id = :d AND c.superseded_by IS NULL AND c.language <> k.language"
            ),
            {"d": doc_id},
        ).scalar_one()
    )
    dangling = int(
        conn.execute(
            text(
                "SELECT count(*) FROM km.claims c WHERE c.doc_id = :d AND c.superseded_by IS NOT NULL"
                " AND NOT EXISTS (SELECT 1 FROM km.claims s WHERE s.claim_id = c.superseded_by)"
            ),
            {"d": doc_id},
        ).scalar_one()
    )
    return {"claim_language_mismatch": wrong, "dangling_superseded_by": dangling}


def c6_verdict(
    engine: Engine,
    doc_id: Any,
    cascade: dict,
    *,
    moved_chunk_ids: Sequence[str],
    losing_entities: Sequence[str],
    since_job_id: int,
) -> list[str]:
    """C6 for ONE document after the act: every failing clause by name (empty = PASS).

    (1) label equality with the full cascade on every key (:func:`compare_label_states`);
    (2) the tsv of every relabelled chunk equals the trigger's value (:func:`tsv_mismatches`, in a
        transaction that is rolled back);
    (3) no live claim of the document carries a label other than its chunk's, no dangling
        supersession pointer (:func:`claim_language_mismatches`);
    (4) every entity that lost claims has a regen job after ``since_job_id`` (:func:`regen_missing`).
    """
    bad: list[str] = []
    with engine.connect() as conn:
        bad += compare_label_states(label_state(conn, doc_id), cascade)
        try:
            stale = tsv_mismatches(conn, list(moved_chunk_ids))
        finally:
            conn.rollback()  # the probe's savepoints are rolled back; nothing is ever committed
        if stale:
            bad.append(f"tsv stale on {len(stale)} relabelled chunk(s)")
        cl = claim_language_mismatches(conn, doc_id)
        if cl["claim_language_mismatch"]:
            bad.append(
                f"{cl['claim_language_mismatch']} live claim(s) carry a label != their chunk's"
            )
        if cl["dangling_superseded_by"]:
            bad.append(f"{cl['dangling_superseded_by']} dangling superseded_by pointer(s)")
        miss = regen_missing(conn, list(losing_entities), since_job_id=since_job_id)
        if miss:
            bad.append(f"{len(miss)} entit(ies) lost claims without a regen_pages job")
    return bad


def regen_missing(conn: Connection, entity_ids: Sequence[str], *, since_job_id: int) -> list[str]:
    """Entities that lost claims but have NO ``regen_pages`` entity job enqueued after
    ``since_job_id`` (queued or already run) — a stale page would keep citing deleted ids."""
    if not entity_ids:
        return []
    have = set(
        conn.execute(
            text(
                "SELECT DISTINCT payload->>'entity_id' FROM km.jobs WHERE stage = 'regen_pages'"
                " AND job_id > :m AND payload->>'kind' = 'entity'"
                " AND payload->>'entity_id' = ANY(CAST(:e AS text[]))"
            ),
            {"m": since_job_id, "e": list(entity_ids)},
        ).scalars()
    )
    return sorted(set(entity_ids) - have)
