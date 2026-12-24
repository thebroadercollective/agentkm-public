"""The claim CAPTURE (plan CITEFAIL ROW 3; OI-603 step 1; owner ruling R-122-14).

A DIAGNOSTIC COPY, never a claim store: with ``[extraction].claim_capture`` ON, every claim the
extract stage's staging loop sees is recorded by ``extract._stage_claim`` (the tier that placed
its quote, the exact occurrence count of the model's quote in its chunk, the outcome, the model's
quote + offsets + the text actually AT those offsets, the stored quote + canonical span when kept,
the normalised fields) and by the staging loop (the model's RAW claim dict, verbatim — before the
attribute-hint coercion). At the end of each pass the records are filtered:

* every DROPPED claim (``grounding_failure`` | ``overlap_dropped``) is retained;
* a KEPT claim is retained iff ``int(sha256(str(claim_id))[:8], 16) / 2**32 < kept_rate``
  (deterministic by claim id, decision D4), OR its pass's citation_fail_rate is > 0.50 (then ALL
  that pass's kept claims are retained — the population F1 used to discard).

``prepare_extract`` writes ONE jsonl file per extract run after the saturation loop returns,
``<claim_capture_dir>/<sha[0:2]>/<doc sha256>/<run_id>.jsonl``, atomically (tmp + os.replace), and
hands ``{path, sha256, counts}`` to commit, which records it in ``documents.meta.extract_capture``
(no corpus text in the DB). The file holds corpus text: it is LOCAL-ONLY (NFR-1; never committed),
and self-contained (each chunk's full text rides along — a later ``rerun('identify')`` re-mints
chunk rows).

OI-1250 F-A (lever ``[extraction].overlap_admit`` on): an ``overlap_dropped`` record whose claim the stage HELD carries
``held_claim_id`` (the claim id it was minted under; the outcome vocabulary is unchanged), and the header carries the
document's admission record under ``extract_overlap_admit`` (rule, counts, the admitted claim ids).

Records, in file order: one ``header``; one ``chunk`` per chunk that any retained record names
(emitting AND owning chunk for a sibling re-attribution); the ``claim`` records; one ``pass``
summary per executed pass (its counters, stamped with the saturation verdict by executed index).

The current validator's tier and outcome are recorded as a HINT for the redesign, never as the
label of truth (R-122-14: today's grounding checks quote presence, not support). Nothing gates on
the capture's contents; its own criterion is COMPLETENESS (:func:`completeness`): per pass,
n(grounding_failure records) == the pass's ``grounding_failures`` counter (likewise overlap_dropped).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from km.common.logsafe import exc_shape

logger = logging.getLogger(__name__)

SCHEMA = "claimcapture.v1"
#: OI-603 lane L2 (PLAN-r5 Q14): the schema of a file written while ``[extraction].support_validator``
#: is "shadow" or "v2" — every claim record then carries a ``support_v2`` field (the v2 support
#: record in CANON offsets + ``v2_outcome`` / ``v2_owner_chunk_id``) beside the v1 tier / outcome
#: (shadow: v1 decided; v2: the record's ``tier`` reads ``support:<tier>``). A v1 file is unchanged.
#: From support-v2.10 (OI-1231) ``support_v2`` also says where its anchor and verdict come from, additive keys:
#: ``anchor_by`` (filed | search | judge_line | sibling), ``filed`` (the unit(s) the model filed the claim under, canon,
#: or null), ``filed_holds_value``, ``filed_verdict`` + ``filed_missing`` (that unit's own reading), ``verdict_by`` (cite |
#: chunk | judge) and, with "chunk" only, ``evidence`` ``{"span", "anchors"}`` (canon; the line the verdict was read on).
SCHEMA_V2 = "claimcapture.v2"
#: A pass whose citation_fail_rate is STRICTLY above this keeps every kept claim (decision D4).
HIGH_CFR = 0.50
SAMPLE_RULE = "int(sha256(str(claim_id)).hexdigest()[:8], 16) / 2**32 < kept_rate"
#: The file's JSON dialect: one object per line, Python ``json.dumps`` defaults — so a non-finite
#: float in ``raw_model_claim`` (the model's VERBATIM dict) appears as a bare ``NaN`` /
#: ``Infinity`` / ``-Infinity`` token: readable by Python's ``json``, NOT strict RFC 8259 JSON.
JSON_DIALECT = "jsonl; python-json (bare NaN/Infinity/-Infinity tokens possible in raw_model_claim)"
#: The normalised claim fields a record carries (what the stage would persist, post-scrub).
_FIELDS = (
    "entity_surface",
    "attribute_surface",
    "attribute_hint",
    "value_type",
    "value_raw",
    "value_norm",
    "modality",
    "polarity",
    "scope",
    "source_confidence",
    "extraction_conf",
)
_OUTCOMES = ("grounding_failure", "overlap_dropped", "kept")


def kept_sampled(claim_id: object, rate: float) -> bool:
    """The deterministic kept-claim sample (decision D4): hash the claim id's canonical string."""
    h = hashlib.sha256(str(claim_id).encode("utf-8")).hexdigest()[:8]
    return int(h, 16) / 2**32 < rate


def occurrences(text: str, quote: str) -> int:
    """EXACT (overlapping) occurrences of ``quote`` in ``text``: 0 = absent, >= 2 = ambiguous."""
    if not quote:
        return 0
    n, i = 0, text.find(quote)
    while i != -1:
        n += 1
        i = text.find(quote, i + 1)
    return n


def text_at(text: str, start: int, end: int) -> str:
    """The text AT the model's local offsets, clamped to the chunk ('' when start >= end)."""
    s = min(max(start, 0), len(text))
    e = min(max(end, 0), len(text))
    return text[s:e] if s < e else ""


def claim_record(
    *,
    raw_claim: dict,
    chunk: dict,
    model_quote: str,
    model_start: int,
    model_end: int,
    oob: bool,
    tier: str,
    outcome: str,
    staged: dict | None = None,
    owner: dict | None = None,
    support: dict | None = None,
) -> dict:
    """One claim record, built by ``extract._stage_claim`` at each of its three exits.

    ``raw_claim`` is the (scrubbed, possibly hint-coerced) dict the stage normalises from;
    ``staged`` is the kept claim's identity/span (claim_id, char_start, char_end, quote) or None;
    ``owner`` is the chunk a sibling re-attribution moved the claim to, else None; ``support``
    (claimcapture.v2 only) is the v2 support record — the key is ABSENT when it is None, so a
    v1 record is byte-for-byte unchanged."""
    chunk_text = str(chunk["text"])
    rec = {
        "type": "claim",
        "chunk_id": str(chunk["chunk_id"]),
        "owner_chunk_id": str(owner["chunk_id"]) if owner is not None else None,
        "outcome": outcome,
        "tier": tier,
        "occurrences": occurrences(chunk_text, model_quote),
        "oob": oob,
        "model_quote": model_quote,
        "model_char_start": model_start,
        "model_char_end": model_end,
        "text_at_model_offsets": text_at(chunk_text, model_start, model_end),
        "claim_id": str(staged["claim_id"]) if staged else None,
        "stored_quote": staged["quote"] if staged else None,
        "stored_char_start": staged["char_start"] if staged else None,
        "stored_char_end": staged["char_end"] if staged else None,
        "fields": {k: raw_claim.get(k) for k in _FIELDS},
    }
    if support is not None:
        rec["support_v2"] = support
    return rec


def _chunk_record(chunk: dict) -> dict:
    return {
        "type": "chunk",
        "chunk_id": str(chunk["chunk_id"]),
        "seq": chunk.get("seq"),
        "kind": chunk.get("kind"),
        "language": chunk.get("language"),
        "section": chunk.get("section"),
        "page": chunk.get("page"),
        "char_start": chunk.get("char_start"),
        "char_end": chunk.get("char_end"),
        "text": chunk.get("text"),
    }


@dataclass
class ClaimCaptureSink:
    """Per-DOCUMENT capture buffer (all passes), owned by one ``prepare_extract`` call.

    ``wrapped`` is set by ``extract_chunks`` when the lever is on but the module-global
    ``_stage_claim`` does not NAME a ``capture`` parameter (an instrument wrapper): then no record
    is taken, no file is written, and commit records ``{error: "stage_claim_wrapped"}``."""

    kept_rate: float
    #: OI-603 L2: the ``[extraction].support_validator`` the run was taken under ("v1" | "shadow" |
    #: "v2"); anything but "v1" writes the file as :data:`SCHEMA_V2`.
    support_validator: str = "v1"
    records: list[dict] = field(default_factory=list)
    chunks: dict[str, dict] = field(default_factory=dict)
    passes: list[dict] = field(default_factory=list)
    wrapped: bool = False
    errors: list[str] = field(default_factory=list)
    #: OI-603 L2 (Fable o3l2 r2 MINOR-1): shadow-mode v2 errors, COUNTED (``errors`` holds ONE bounded
    #: entry). Surfaced in the meta record only when > 0, so every other record is unchanged.
    shadow_errors_n: int = 0
    #: OI-1250 F-A: document-level keys the extract stage adds to the HEADER after the passes (the overlap admission's
    #: record, ``km.claims.overlap_admit.MARKER_KEY``: rule, counts, admitted claim ids). Empty = today's header.
    header_extra: dict = field(default_factory=dict)

    @property
    def schema(self) -> str:
        return SCHEMA if self.support_validator == "v1" else SCHEMA_V2

    def retain(self, rec: dict) -> None:
        """Keep one record (the seam criterion (d)'s lossy sink overrides)."""
        self.records.append(rec)

    def end_pass(self, *, phase: int, records: list[dict], chunks: list[dict], counters: dict):
        """Apply the retention rule to one pass's records and append its pass summary."""
        cfr = float(counters.get("citation_fail_rate", 0.0))
        high = cfr > HIGH_CFR
        by_id = {str(c["chunk_id"]): c for c in chunks}
        kept_seen = kept_retained = 0
        for rec in records:
            rec["phase"] = phase
            rec["pass_cfr"] = cfr
            if rec["outcome"] != "kept":
                rec["retained_by"] = "dropped"
            else:
                kept_seen += 1
                if high:
                    rec["retained_by"] = "high_cfr_pass"
                elif kept_sampled(rec["claim_id"], self.kept_rate):
                    rec["retained_by"] = "sample"
                else:
                    continue
                kept_retained += 1
            self.retain(rec)
            for cid in (rec["chunk_id"], rec.get("owner_chunk_id")):
                if cid is not None and cid not in self.chunks and cid in by_id:
                    self.chunks[cid] = _chunk_record(by_id[cid])
        self.passes.append(
            {
                "type": "pass",
                "phase": phase,
                "raw_claims": int(counters.get("raw_claims", 0)),
                "grounding_failures": int(counters.get("grounding_failures", 0)),
                "overlap_dropped": int(counters.get("overlap_dropped", 0)),
                "grounded_claims": int(counters.get("grounded_claims", 0)),
                "sibling_reattributed": int(counters.get("sibling_reattributed", 0)),
                "citation_fail_rate": cfr,
                "kept_seen": kept_seen,
                "kept_retained": kept_retained,
            }
        )

    def lines(self, *, header: dict) -> list[dict]:
        """The file's records in order: header, chunks, claims, pass summaries."""
        head = {
            "type": "header",
            "schema": self.schema,
            **({"support_validator": self.support_validator} if self.schema == SCHEMA_V2 else {}),
            "kept_rate": self.kept_rate,
            "high_cfr": HIGH_CFR,
            "sample_rule": SAMPLE_RULE,
            "json_dialect": JSON_DIALECT,
            **header,
            **self.header_extra,
        }
        return [head, *self.chunks.values(), *self.records, *self.passes]


def counts(lines: Iterable[dict]) -> dict:
    """Record counts by outcome + chunk/pass counts (what ``meta.extract_capture`` carries)."""
    n = dict.fromkeys(_OUTCOMES, 0)
    n_chunks = n_passes = 0
    for rec in lines:
        t = rec.get("type")
        if t == "claim":
            n[rec["outcome"]] = n.get(rec["outcome"], 0) + 1
        elif t == "chunk":
            n_chunks += 1
        elif t == "pass":
            n_passes += 1
    return {"n_records": n, "n_chunks": n_chunks, "n_passes": n_passes}


def _capture_root(capture_dir: str) -> Path:
    """The directory a capture file goes under: ``capture_dir`` as given. The ONE place the setting becomes a path
    (OI-1188 G3, D-1696): the test suite redirects a root that resolves under /srv/km to a per-run temporary
    directory HERE (tests/conftest.py, pytest_configure), the ``cut_capture.capture_dir`` / ``llm._capture_root``
    twins, so no test writes into the production capture tree (the census found 14 test files there)."""
    return Path(capture_dir)


def write_capture(
    sink: ClaimCaptureSink,
    *,
    capture_dir: str,
    doc_id: object,
    doc_sha256: str,
    run_id: object,
    extractor_version: str,
    pass_records: list,
) -> dict:
    """Write the run's capture file and return the ``documents.meta.extract_capture`` record.

    Never raises: a diagnostic never costs the paid-for extraction (R-121-10's principle). The
    wrapped case writes nothing; any failure is logged and returned as ``error``.

    Controller D-1688 (REVIEW-WA5 C-1's adjacent finding; owner R-141b-3, R-141b-10): the FIRST check — a process
    (or request) not on the CORPUS plane writes NOTHING (``km.common.db.on_corpus_plane``; an unreadable plane fails
    closed): a personal store's claim text never lands in the shared capture tree, which its purge would not reach.
    The returned record says so (``error`` ``plane_not_corpus``); it is the personal store's own document meta."""
    base = {"schema": sink.schema, "kept_rate": sink.kept_rate}
    try:
        from km.common.db import on_corpus_plane

        corpus = on_corpus_plane()
    except Exception:  # noqa: BLE001 — an unreadable plane is never the corpus plane
        corpus = False
    if not corpus:
        logger.info(
            "extract claim capture ON but this process is not on the corpus plane: nothing written"
        )
        return {**base, "error": "plane_not_corpus"}
    if sink.wrapped:
        logger.warning(
            "extract doc=%s claim capture ON but _stage_claim is wrapped: no capture written",
            doc_id,
        )
        return {**base, "error": "stage_claim_wrapped"}
    tmp: Path | None = None
    try:
        # Stamp each executed pass with the saturation verdict. Both lists hold one entry per
        # EXECUTED pass in execution order, and the join verifies itself on the phase both carry;
        # a length or phase mismatch is recorded, never guessed.
        if len(pass_records) == len(sink.passes) and all(
            pr.phase == p["phase"] for p, pr in zip(sink.passes, pass_records, strict=True)
        ):
            for p, pr in zip(sink.passes, pass_records, strict=True):
                p["pass_no"] = pr.pass_no
                p["invalid_pass"] = pr.invalid_pass
                p["invalid_reason"] = pr.invalid_reason
                p["valid_pass_no"] = pr.valid_pass_no
        else:
            sink.errors.append("pass_join_mismatch")
        lines = sink.lines(
            header={
                "run_id": str(run_id),
                "doc_id": str(doc_id),
                "doc_sha256": doc_sha256,
                "extractor_version": extractor_version,
            }
        )
        body = "".join(json.dumps(x, ensure_ascii=False, default=str) + "\n" for x in lines)
        data = body.encode("utf-8")
        target = _capture_root(capture_dir) / doc_sha256[:2] / doc_sha256 / f"{run_id}.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
        tmp = None
    except Exception as exc:  # noqa: BLE001 — a diagnostic must never fail the extract job
        # OI-1188 G2 (D-1696): the exception's CLASS and errno only, never its text: a UnicodeEncodeError's repr
        # quotes the whole body it failed on (chunk text, raw claims), and the journal is outside every store
        logger.warning(
            "extract doc=%s claim capture write FAILED (ignored): %s",
            doc_id,
            exc_shape(exc),
        )
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return {**base, "error": f"write_failed: {type(exc).__name__}"}
    return {
        **base,
        "path": str(target),
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        **counts(lines),
        "error": ";".join(sink.errors) or None,
        **({"shadow_errors_n": sink.shadow_errors_n} if sink.shadow_errors_n else {}),
    }


def completeness(lines: Iterable[dict], *, meta: dict | None = None) -> dict:
    """ROW 3's criterion: per pass (keyed by phase), n(grounding_failure records) equals the pass
    summary's ``grounding_failures`` (and the same for ``overlap_dropped``, and the retained kept
    count) — and, given ``meta``, the file's counts equal what commit recorded. Pure; reads a list
    of decoded records (e.g. ``[json.loads(x) for x in open(path)]``)."""
    lines = list(lines)
    tally: dict[int, dict[str, int]] = {}
    for rec in lines:
        if rec.get("type") == "claim":
            t = tally.setdefault(rec["phase"], dict.fromkeys(_OUTCOMES, 0))
            t[rec["outcome"]] += 1
    by_pass = []
    ok = True
    for p in (x for x in lines if x.get("type") == "pass"):
        t = tally.get(p["phase"], dict.fromkeys(_OUTCOMES, 0))
        row = {
            "phase": p["phase"],
            "grounding_failure_records": t["grounding_failure"],
            "grounding_failures": p["grounding_failures"],
            "overlap_dropped_records": t["overlap_dropped"],
            "overlap_dropped": p["overlap_dropped"],
            "kept_records": t["kept"],
            "kept_retained": p["kept_retained"],
        }
        row["ok"] = (
            row["grounding_failure_records"] == row["grounding_failures"]
            and row["overlap_dropped_records"] == row["overlap_dropped"]
            and row["kept_records"] == row["kept_retained"]
        )
        ok = ok and row["ok"]
        by_pass.append(row)
    summary_phases = {p["phase"] for p in lines if p.get("type") == "pass"}
    orphan_phases = sorted(set(tally) - summary_phases)
    # Branch review MINOR-1: a written file always carries >= 1 pass summary, so a read with none
    # (an empty / missing / filtered-away file) FAILS rather than passing vacuously.
    ok = ok and not orphan_phases and bool(by_pass)
    out: dict = {
        "ok": ok,
        "n_passes": len(by_pass),
        "by_pass": by_pass,
        "orphan_phases": orphan_phases,
        "grounding_failure_records": sum(t["grounding_failure"] for t in tally.values()),
        "sum_grounding_failures": sum(r["grounding_failures"] for r in by_pass),
    }
    if meta is not None:
        file_counts = counts(lines)
        meta_ok = all(meta.get(k) == v for k, v in file_counts.items())
        out["meta_ok"] = meta_ok
        out["ok"] = out["ok"] and meta_ok
    return out
