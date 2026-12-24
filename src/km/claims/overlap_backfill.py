"""OI-1250 F-A, the BACKFILL and the post-ingest CAPTURE CHECK (session 147, D-2375; REVIEW-OI1250-r0 section 6 and m-1).

THE BACKFILL (:func:`run_backfill`; CLI ``km claims overlap-backfill``): model-free. For each document extracted BEFORE
F-A (its staged payloads hold no held record and no stamp), it reads the claim CAPTURE of the document's CURRENT
extraction (``documents.meta.extract_capture``) and applies the extract stage's own admission
(:func:`km.claims.overlap_admit.admit`) to the ``overlap_dropped`` records:

* REFUSES the document (nothing written) when: the meta names no capture, carries an ``error``, or names a file that is
  missing or whose sha256 differs; the file is not ``claimcapture.v2`` (a v1 record holds no grounded span); its header
  names another document sha or a run that is not the run of EVERY staged row of the document (a later partial
  re-extract); :func:`km.claims.claimcapture.completeness` is not ok against the meta; a pass cannot be joined to its
  valid-pass number; a dropped record has no stored support span, names a chunk the document no longer has, or its chunk
  frame / span no longer equals canon (ING.03: canon read through :func:`km.common.spanmap.read_canon_text`); the
  ownership test no longer drops the span (the chunking moved).
* re-mints each dropped claim EXACTLY as the stage's hold does (``extract._mint_staged`` over the attributed chunk, the
  canon slice at the recorded v2 span, the recorded support record, the figure-text fact), unions the valid passes,
  and admits a held claim iff no staged claim of the document has a loosely equal value;
* dry run by default (counts only); ``--apply`` writes, per document in ONE transaction, the admitted claims (stamped
  ``via = backfill`` with the capture's sha and run) into their chunk's ``payload.claims`` and the rest into
  ``payload.overlap_held``, the ``documents.meta.extract_overlap_admit`` marker and one ``claim.overlap_admit_backfill``
  audit row; it REFUSES while ``[extraction].overlap_admit`` is off (a re-extract would drop the facts again: INV.01
  "survives re-extraction") and without a reason, and a document whose pipeline is in flight or whose staged payloads
  moved since the plan;
* names what each written document then needs (resolve over the touched chunks with the capture's run, then relate,
  contradict and the page regen) and RUNS NONE.

THE CHECK (:func:`check_captures`; CLI ``km claims capture-check``): read only. Every document with a staged extraction:
its ``extract_capture`` meta names a path, its error is null, the file exists with the recorded sha256, and
:func:`~km.claims.claimcapture.completeness` is ok against the meta. Counts of documents failing, by reason.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from km.claims import overlap_admit as oa
from km.claims.claimcapture import SCHEMA_V2, completeness
from km.claims.figure_text import figure_text_spans, span_in_figure_text
from km.claims.grounding import ground_claim, owned_by_previous
from km.claims.support import SupportSpanError
from km.common.spanmap import read_canon_text

logger = logging.getLogger(__name__)

#: what a written document needs next, in order (none is run here)
DOWNSTREAM = ("resolve", "relate", "contradict", "regen_pages")
_ELIGIBLE_KINDS = ("text", "table")
_STORED = ("SUPPORTED", "PARTIAL")
_CAPTURE_DROP_KEYS = ("v2_outcome", "v2_owner_chunk_id")


class BackfillRefused(oa.OverlapAdmitRefused):
    """One document cannot be backfilled (the reason is the message); nothing was written for it."""


# --------------------------------------------------------------------------------------- reading
def load_capture(path: str | Path) -> tuple[list[dict], str]:
    """The decoded records of a capture file and its sha256. Split on ``\\n`` only (U+2028 may live in the text)."""
    data = Path(path).read_bytes()
    body = data.decode("utf-8")
    return [json.loads(x) for x in body.split("\n") if x.strip()], hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class ChunkRow:
    chunk_id: str
    seq: int
    kind: str
    char_start: int
    char_end: int
    language: str
    eligible: bool


@dataclass
class DocPlan:
    doc_id: str
    sha256: str
    status: str = "ok"  # ok | nothing_held | already | refused
    reason: str | None = None
    capture_path: str | None = None
    capture_sha256: str | None = None
    run_id: str | None = None
    dropped_records: int = 0
    admission: oa.Admission | None = None
    #: chunk id -> the staged payload's sha256 as planned (the apply re-checks it under lock)
    payload_sha: dict[str, str] = field(default_factory=dict)
    jobs_in_flight: dict[str, int] = field(default_factory=dict)

    @property
    def touched_chunks(self) -> list[str]:
        if self.admission is None:
            return []
        return sorted(
            {h.chunk_id for h in self.admission.admitted}
            | {h.chunk_id for h, _ in self.admission.not_admitted}
        )

    def counts(self) -> dict[str, int]:
        return (self.admission or oa.Admission()).counts()


def _payload_sha(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()


def held_from_capture(
    lines: Sequence[Mapping[str, Any]],
    *,
    canon: str,
    chunks: Mapping[str, ChunkRow],
    reference_plane: bool,
) -> list[oa.HeldClaim]:
    """PURE: the held claims a capture's ``overlap_dropped`` records stand for, re-minted as the stage's hold mints them
    and unioned over the VALID passes. Raises :class:`BackfillRefused` on anything that is not exactly recoverable."""
    from km.claims.extract import _mint_staged

    if not lines or lines[0].get("type") != "header":
        raise BackfillRefused("capture_no_header")
    head = lines[0]
    if head.get("schema") != SCHEMA_V2:
        raise BackfillRefused("capture_not_v2")
    valid_no: dict[int, int] = {}
    for p in (x for x in lines if x.get("type") == "pass"):
        if "valid_pass_no" not in p:
            raise BackfillRefused("pass_join_mismatch")
        if not p.get("invalid_pass") and p.get("valid_pass_no") is not None:
            valid_no[int(p["phase"])] = int(p["valid_pass_no"])
    cap_chunks = {str(c["chunk_id"]): c for c in lines if c.get("type") == "chunk"}
    # ING.03 re-grounding of the FRAME: every chunk the capture carries is the document's current chunk (same offsets)
    # and its text is canon's slice there, so the capture's offsets still index today's canon
    for cid, cc in cap_chunks.items():
        row = chunks.get(cid)
        if row is None:
            raise BackfillRefused("chunk_missing")
        if (int(cc["char_start"]), int(cc["char_end"])) != (row.char_start, row.char_end) or canon[
            row.char_start : row.char_end
        ] != str(cc.get("text")):
            raise BackfillRefused("canon_or_chunk_moved")
    eligible = sorted((c for c in chunks.values() if c.eligible), key=lambda c: c.seq)
    prev: dict[str, tuple[int | None, str | None]] = {}
    pe: int | None = None
    pid: str | None = None
    for c in eligible:  # the staging loop's recurrence over the document's eligible chunks
        prev[c.chunk_id] = (pe, pid)
        if c.kind == "text":
            pe, pid = c.char_end, c.chunk_id
    ft = figure_text_spans(canon)
    per_pass: dict[int, list[oa.HeldClaim]] = {}
    for rec in lines:
        if rec.get("type") != "claim" or rec.get("outcome") != "overlap_dropped":
            continue
        phase = int(rec.get("phase", -1))
        if phase not in valid_no:
            continue  # an invalid pass's claims were discarded, as the stage discards them
        sv2 = rec.get("support_v2")
        span = sv2.get("span") if isinstance(sv2, Mapping) else None
        if not (
            isinstance(span, list) and len(span) == 2 and all(isinstance(x, int) for x in span)
        ):
            raise BackfillRefused("dropped_record_without_support_span")
        assert isinstance(sv2, Mapping)
        if sv2.get("verdict") not in _STORED:
            raise BackfillRefused("dropped_record_not_stored_verdict")
        att = str(sv2.get("v2_owner_chunk_id") or rec.get("owner_chunk_id") or rec.get("chunk_id"))
        row = chunks.get(att)
        cc = cap_chunks.get(att)
        if row is None or cc is None or not row.eligible:
            raise BackfillRefused("chunk_missing")
        cs, ce = span
        quote = canon[cs:ce]
        if not (row.char_start <= cs < ce <= row.char_end) or not ground_claim(
            canon, cs, ce, quote
        ):
            raise BackfillRefused("span_not_exact")
        owner_end, owner_id = prev[att]
        if not owned_by_previous(owner_end, cs, ce):
            raise BackfillRefused("ownership_moved")
        fields = rec.get("fields") or {}
        support = {k: v for k, v in sv2.items() if k not in _CAPTURE_DROP_KEYS}
        sc = _mint_staged(
            dict(fields),
            {"chunk_id": uuid.UUID(att), "language": row.language},
            cs,
            ce,
            quote,
            reference_plane=reference_plane,
            confs=[],
            support=support,
        )
        if ft and span_in_figure_text(cs, ce, ft):
            sc = replace(sc, figure_text=True)
        per_pass.setdefault(valid_no[phase], []).append(oa.HeldClaim(sc, att, owner_id))
    return oa.union_held(sorted(per_pass.items()))


# --------------------------------------------------------------------------------------- the plan
_DOCS_SQL = text(
    "SELECT d.doc_id::text AS doc_id, d.sha256, d.source_type::text AS source_type,"
    "       d.meta -> 'extract_capture' AS cap, d.meta ? :mk AS marked"
    "  FROM km.documents d"
    " WHERE EXISTS (SELECT 1 FROM km.chunk_extractions ce WHERE ce.doc_id = d.doc_id)"
    "   AND (CAST(:doc AS uuid) IS NULL OR d.doc_id = CAST(:doc AS uuid))"
    " ORDER BY d.doc_id LIMIT :lim"
)
_CHUNKS_SQL = text(
    "SELECT chunk_id::text AS chunk_id, seq, kind, char_start, char_end, language,"
    "       (kind = ANY(:kinds) AND NOT quoted AND extract_eligible AND retrievable) AS eligible"
    "  FROM km.chunks WHERE doc_id = CAST(:d AS uuid) ORDER BY seq"
)
_PAYLOADS_SQL = text(
    "SELECT chunk_id::text AS chunk_id, payload, group_meta ->> 'run_id' AS run_id"
    "  FROM km.chunk_extractions WHERE doc_id = CAST(:d AS uuid) ORDER BY chunk_id"
)
_JOBS_SQL = text(
    "SELECT stage, count(*) FROM km.jobs WHERE doc_id = CAST(:d AS uuid) AND status = ANY(CAST(:st AS text[]))"
    " GROUP BY stage ORDER BY stage"
)
_IN_FLIGHT = ("queued", "running")


def _reference_plane(source_type: str, ext: Mapping[str, Any]) -> bool:
    """The stage's reference-plane reading (load_extract_doc): a reference-plane source type AND a claims prompt that
    carries the rule (R-147-54: False for every document under xp2d)."""
    from km.claims import unit_extract

    types = [str(t) for t in (ext.get("reference_plane_source_types") or [])]
    return source_type in types and bool(unit_extract.reference_plane_prompt(dict(ext)))


def plan_document(
    conn: Connection, row: Mapping[Any, Any], *, derived_dir: Path, ext: Mapping[str, Any]
) -> DocPlan:
    """Read one document and decide its backfill (READ ONLY). Never raises for a document: a refusal is its status."""
    dp = DocPlan(str(row["doc_id"]), str(row["sha256"]))
    try:
        payload_rows = conn.execute(_PAYLOADS_SQL, {"d": dp.doc_id}).mappings().all()
        payloads = {r["chunk_id"]: (r["payload"] or {}) for r in payload_rows}
        dp.payload_sha = {cid: _payload_sha(p) for cid, p in payloads.items()}
        if row["marked"] or any(
            oa.HELD_KEY in p or any(oa.is_admitted(c) for c in p.get("claims") or [])
            for p in payloads.values()
        ):
            dp.status = "already"
            return dp
        cap = row["cap"]
        if not isinstance(cap, Mapping) or not cap.get("path"):
            raise BackfillRefused("no_capture")
        if cap.get("error"):
            raise BackfillRefused("capture_error")
        dp.capture_path = str(cap["path"])
        path = Path(dp.capture_path)
        if not path.is_file():
            raise BackfillRefused("capture_missing")
        lines, sha = load_capture(path)
        if sha != cap.get("sha256"):
            raise BackfillRefused("capture_sha_mismatch")
        dp.capture_sha256 = sha
        head = lines[0] if lines else {}
        if oa.MARKER_KEY in head:
            dp.status = "already"
            return dp
        if head.get("doc_sha256") != dp.sha256:
            raise BackfillRefused("capture_other_document")
        dp.run_id = str(head.get("run_id"))
        if {r["run_id"] for r in payload_rows} != {dp.run_id}:
            raise BackfillRefused("capture_not_current_run")
        if not completeness(lines, meta=dict(cap))["ok"]:
            raise BackfillRefused("capture_incomplete")
        chunks = {
            r["chunk_id"]: ChunkRow(
                r["chunk_id"],
                int(r["seq"]),
                str(r["kind"]),
                int(r["char_start"]),
                int(r["char_end"]),
                str(r["language"]),
                bool(r["eligible"]),
            )
            for r in conn.execute(_CHUNKS_SQL, {"d": dp.doc_id, "kinds": list(_ELIGIBLE_KINDS)})
            .mappings()
            .all()
        }
        canon = read_canon_text(derived_dir, dp.sha256)
        held = held_from_capture(
            lines,
            canon=canon,
            chunks=chunks,
            reference_plane=_reference_plane(str(row["source_type"]), ext),
        )
        dp.dropped_records = sum(
            1 for x in lines if x.get("type") == "claim" and x.get("outcome") == "overlap_dropped"
        )
        missing = {h.chunk_id for h in held} - set(payloads)
        if missing:
            raise BackfillRefused("held_chunk_without_payload")
        kept = [oa.Fact(c) for p in payloads.values() for c in p.get("claims") or []]
        dp.admission = oa.admit(
            held,
            kept,
            via=oa.VIA_BACKFILL,
            stamp_extra={"capture_sha256": sha, "capture_run_id": dp.run_id},
        )
        try:
            oa.assert_grounded(dp.admission, canon)  # INV.01 at admission
        except SupportSpanError as exc:
            raise BackfillRefused("admitted_span_not_exact") from exc
        if not dp.admission.held:
            dp.status = "nothing_held"
        dp.jobs_in_flight = {
            s: int(n) for s, n in conn.execute(_JOBS_SQL, {"d": dp.doc_id, "st": list(_IN_FLIGHT)})
        }
    except BackfillRefused as exc:
        dp.status, dp.reason = "refused", str(exc)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        dp.status, dp.reason = "refused", f"unreadable: {type(exc).__name__}"
    return dp


# --------------------------------------------------------------------------------------- the write
def write_document(conn: Connection, dp: DocPlan, *, actor: str, reason: str) -> dict[str, int]:
    """Write one planned document's admission, in the CALLER's transaction: lock its staged rows, re-check they are
    exactly as planned and that no job of the document is queued or running, then rewrite the touched payloads, set the
    marker and write ONE audit row. Raises :class:`oa.OverlapAdmitRefused` (nothing written) otherwise."""
    assert dp.admission is not None
    jobs_now = {
        s: int(n) for s, n in conn.execute(_JOBS_SQL, {"d": dp.doc_id, "st": list(_IN_FLIGHT)})
    }
    if jobs_now:
        raise oa.OverlapAdmitRefused(
            f"document {dp.doc_id}: the pipeline is in flight ({jobs_now})"
        )
    locked = {
        str(r.chunk_id): r.payload
        for r in conn.execute(
            text(
                "SELECT chunk_id, payload FROM km.chunk_extractions WHERE doc_id = CAST(:d AS uuid)"
                " ORDER BY chunk_id FOR UPDATE"
            ),
            {"d": dp.doc_id},
        )
    }
    if {cid: _payload_sha(p or {}) for cid, p in locked.items()} != dp.payload_sha:
        raise oa.OverlapAdmitRefused(
            f"document {dp.doc_id}: its staged payloads moved since the plan"
        )
    admitted = dp.admission.admitted_by_chunk()
    held = dp.admission.held_records_by_chunk()
    for cid in dp.touched_chunks:
        payload = dict(locked[cid] or {})
        add = [oa.staged_record(c) for c in admitted.get(cid, [])]
        if add:
            payload["claims"] = [*(payload.get("claims") or []), *add]
        if held.get(cid):
            payload[oa.HELD_KEY] = held[cid]
        conn.execute(
            text(
                "UPDATE km.chunk_extractions SET payload = CAST(:p AS jsonb) WHERE chunk_id = CAST(:c AS uuid)"
            ),
            {"p": json.dumps(payload, ensure_ascii=False, default=str), "c": cid},
        )
    mark = {
        **oa.marker(dp.admission),
        "via": oa.VIA_BACKFILL,
        "capture_sha256": dp.capture_sha256,
        "capture_run_id": dp.run_id,
    }
    conn.execute(
        text(
            "UPDATE km.documents SET meta = meta || jsonb_build_object(CAST(:k AS text), CAST(:m AS jsonb))"
            " WHERE doc_id = CAST(:d AS uuid)"
        ),
        {"k": oa.MARKER_KEY, "m": json.dumps(mark), "d": dp.doc_id},
    )
    ids = [h.claim.claim_id for h in dp.admission.admitted]
    conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"),
        {
            "a": actor,
            "ac": oa.BACKFILL_ACTION,
            "r": json.dumps(
                {
                    "doc_id": dp.doc_id,
                    "rule": oa.RULE,
                    "reason": reason,
                    "capture_sha256": dp.capture_sha256,
                    "capture_run_id": dp.run_id,
                    **dp.counts(),
                    "admitted_claim_ids": ids[: oa.ID_CAP],
                    "admitted_ids_truncated": max(0, len(ids) - oa.ID_CAP),
                    "chunks": dp.touched_chunks,
                    "downstream": list(DOWNSTREAM) if ids else [],
                }
            ),
        },
    )
    return {"admitted": len(ids), "chunks": len(dp.touched_chunks)}


@dataclass
class BackfillReport:
    applied: bool
    lever_on: bool
    plans: list[DocPlan]
    documents_written: int = 0
    claims_admitted_written: int = 0
    refused_at_write: list[str] = field(default_factory=list)

    def by_status(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for p in self.plans:
            key = p.status if p.status != "refused" else f"refused:{p.reason}"
            out[key] = out.get(key, 0) + 1
        return dict(sorted(out.items()))

    def totals(self) -> dict[str, int]:
        tot = {**oa.Admission().counts(), "dropped_records": 0}
        for p in self.plans:
            for k, v in p.counts().items():
                tot[k] += v
            tot["dropped_records"] += p.dropped_records
        return tot

    def needs(self) -> list[dict]:
        """Per document with an admission: what it then needs (none is run here)."""
        return [
            {
                "doc_id": p.doc_id,
                "resolve": {"only_chunks": p.touched_chunks, "run_id": p.run_id},
                "then": list(DOWNSTREAM[1:]),
            }
            for p in self.plans
            if p.admission is not None and p.admission.admitted
        ]


def run_backfill(
    engine: Engine,
    *,
    derived_dir: Path,
    ext: Mapping[str, Any],
    apply: bool,
    actor: str,
    reason: str,
    doc_id: str | None = None,
    limit: int = 1_000_000,
    statement_timeout: str = "120s",
) -> BackfillReport:
    """The dry-run-by-default backfill. ``--apply`` REFUSES while ``[extraction].overlap_admit`` is off and without a
    reason; one transaction per written document; a document is written only when its plan is ``ok`` with at least one
    held claim and no job in flight."""
    lever_on = oa.enabled(ext)
    if apply and not lever_on:
        raise oa.OverlapAdmitRefused(
            f"--apply refused: [extraction].{oa.LEVER_KEY} is off -- a re-extract would drop the admitted facts again "
            "(INV.01: a claim survives re-extraction). Switch it on (owner act, full worker restart) first."
        )
    if apply and not reason.strip():
        raise oa.OverlapAdmitRefused("--apply needs --reason (it is recorded on every audit row)")
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(
            text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout}
        )
        rows = (
            conn.execute(_DOCS_SQL, {"doc": doc_id, "lim": limit, "mk": oa.MARKER_KEY})
            .mappings()
            .all()
        )
        plans = [plan_document(conn, r, derived_dir=derived_dir, ext=ext) for r in rows]
        conn.rollback()
    rep = BackfillReport(applied=apply, lever_on=lever_on, plans=plans)
    if not apply:
        return rep
    for dp in plans:
        if dp.status != "ok":
            continue
        if dp.jobs_in_flight:
            # REVIEW-OI1250-FA-code m-4: skipped, and SAID (the CLI exits 3), never silently
            rep.refused_at_write.append(dp.doc_id)
            continue
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("SELECT set_config('statement_timeout', :t, true)"),
                    {"t": statement_timeout},
                )
                got = write_document(conn, dp, actor=actor, reason=reason)
        except oa.OverlapAdmitRefused as exc:
            logger.warning("overlap backfill: %s", exc)
            rep.refused_at_write.append(dp.doc_id)
            continue
        rep.documents_written += 1
        rep.claims_admitted_written += got["admitted"]
    return rep


# --------------------------------------------------------------------------------------- the check (m-1)
@dataclass
class CaptureCheck:
    documents: int = 0
    ok: int = 0
    failing: dict[str, int] = field(default_factory=dict)
    failing_docs: dict[str, list[str]] = field(default_factory=dict)

    def fail(self, doc_id: str, reason: str) -> None:
        self.failing[reason] = self.failing.get(reason, 0) + 1
        self.failing_docs.setdefault(reason, []).append(doc_id)

    @property
    def n_failing(self) -> int:
        return sum(self.failing.values())


_CHECK_SQL = text(
    "SELECT d.doc_id::text AS doc_id, d.meta -> 'extract_capture' AS cap, d.meta ? :mk AS marked,"
    # REVIEW-OI1250-FA-code m-5: the runs of the staged rows (the backfill refuses a capture that is not the run of
    # EVERY staged row, e.g. after a partial re-extract)
    "       (SELECT array_agg(DISTINCT ce.group_meta ->> 'run_id') FROM km.chunk_extractions ce"
    "         WHERE ce.doc_id = d.doc_id) AS runs"
    "  FROM km.documents d"
    " WHERE EXISTS (SELECT 1 FROM km.chunk_extractions ce WHERE ce.doc_id = d.doc_id)"
    "   AND (CAST(:doc AS uuid) IS NULL OR d.doc_id = CAST(:doc AS uuid))"
    " ORDER BY d.doc_id"
)


def check_document(
    cap: object, runs: Sequence[object] | None = None, *, marked: bool = False
) -> str | None:
    """None when the document's capture is recoverable, else the failure reason. ``runs`` (the staged rows' run ids)
    and ``marked`` (the document carries the F-A marker, so the backfill reads it as done and needs no capture): an
    unmarked document whose staged rows are not all of the capture's run is one the backfill would refuse
    (``capture_not_current_run``, REVIEW-OI1250-FA-code m-5)."""
    if not isinstance(cap, Mapping):
        return "no_capture_meta"
    if not cap.get("path"):
        return f"no_path:{cap.get('error') or 'none'}"
    if cap.get("error"):
        return "error"
    path = Path(str(cap["path"]))
    if not path.is_file():
        return "file_missing"
    try:
        lines, sha = load_capture(path)
    except (OSError, ValueError):
        return "file_unreadable"
    if sha != cap.get("sha256"):
        return "sha_mismatch"
    if not completeness(lines, meta=dict(cap))["ok"]:
        return "incomplete"
    if runs is not None and not marked:
        head = lines[0] if lines else {}
        if {str(r) for r in runs} != {str(head.get("run_id"))}:
            return "capture_not_current_run"
    return None


def check_captures(
    engine: Engine, *, doc_id: str | None = None, statement_timeout: str = "120s"
) -> CaptureCheck:
    """REVIEW-OI1250-r0 m-1 (ii): every extracted document's capture names a path, its error is null, the file exists
    with its recorded sha256 and is complete against the meta. Read only."""
    out = CaptureCheck()
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(
            text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout}
        )
        rows = conn.execute(_CHECK_SQL, {"doc": doc_id, "mk": oa.MARKER_KEY}).mappings().all()
        conn.rollback()
    for r in rows:
        out.documents += 1
        why = check_document(r["cap"], r["runs"] or [], marked=bool(r["marked"]))
        if why is None:
            out.ok += 1
        else:
            out.fail(str(r["doc_id"]), why)
    return out
