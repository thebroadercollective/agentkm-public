"""E7 / OI-238 — the ingestion/pipeline checks.

These are the GENUINELY NEW measurements (design §5 delta 1): jobs, quarantine census, the
sampled invariant-1 probe, the sampled page re-lint, and advisory drift. Everything that a
degradation class already covers is CONSUMED from :mod:`km.common.degradations.report` in
:mod:`km.health.checks.wraps`, never re-implemented here.

Sampling discipline (design §5 delta 5) — the rule that keeps these bounded on a corpus that
grows: **never scan ``claims`` or ``page_revisions`` by ``created_at``**, neither of which is
indexed. Sample recent ``doc_id``s from ``documents`` (131 rows today) and descend via
``claims_doc_idx``; reach revisions through the ``pages.current_rev`` join on a bounded page
sample. Every check calls ``ctx.bound()`` first (OI-201).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import text

from km.common.degradations import census_scope
from km.common.spanmap import canon_paths, read_canon_file
from km.graph.contract.fragments import standing_predicate
from km.health import ack
from km.health.context import HealthContext
from km.health.store import ITEM_ALERTS_KEY
from km.health.types import FAIL, OK, UNKNOWN, WARN, CheckResult
from km.orchestrator.hold import HELD_SQL

__all__ = [
    "check_advisory_drift",
    "check_jobs",
    "check_pages_lint_spot",
    "check_provenance_spot",
    "check_quarantine",
]

PLANE = "pipeline"

# `km ingest progress`'s own query shape, reached through the shared helper rather than copied
# (design §5 delta 11): one definition of "the job histogram" for the CLI, the admin API and
# this engine.
#
# Plan OUTAGE Row 2 (H) (R-122-32): a HELD document's jobs sit 'queued' for the whole hold, so they
# are EXCLUDED here (the claim's own anti-join, composed from hold.HELD_SQL) and REPORTED as held —
# never a WARN/FAIL that blames the queue, never a worker_restart hint for a deliberate operator state.
_OLDEST_QUEUED_SQL = text(
    "SELECT stage, EXTRACT(EPOCH FROM (now() - min(run_after)))::float AS age_s"
    " FROM km.jobs WHERE status = 'queued' AND NOT " + HELD_SQL + " GROUP BY stage"
)

_QUARANTINED_DOCS_SQL = text(
    "SELECT count(*) FROM km.documents WHERE status = 'quarantined'"  # documents_status_idx
)

#: OI-720 (session 136): open region quarantines by code, split by whether the document is
#: still in the corpus (``census_scope``). ``km.doc_regions`` is small (hundreds of rows) and the
#: join is by ``documents`` primary key. The live split is the census; the excluded split is
#: carried and named, never counted into the line's figure.
_QUARANTINED_REGIONS_SQL = text(
    "SELECT r.quarantine_code AS code,"
    "       count(*) FILTER (WHERE " + census_scope.live_doc_predicate("d") + ") AS live,"
    "       count(*) FILTER (WHERE " + census_scope.excluded_doc_predicate("d") + ") AS excluded"
    "  FROM km.doc_regions r JOIN km.documents d ON d.doc_id = r.doc_id"
    " WHERE r.status = 'quarantined'"
    " GROUP BY r.quarantine_code"
)

_RECENT_DOCS_SQL = text(
    "SELECT doc_id, sha256, filename FROM km.documents"
    " WHERE status IN ('active', 'degraded')"
    " ORDER BY ingested_at DESC, doc_id LIMIT :n"
)

#: OI-238 residual 1 (W8-3 lane H): the RANDOM half of the provenance sample.
#:
#: `_RECENT_DOCS_SQL` takes the newest N deterministically, so the one invariant whose breach is
#: SILENT (nothing in the read path re-checks that canon[start:end] == quote) was never checked
#: against an old document: a re-extraction, a canon rebuild or a restore could ungroundedly
#: rewrite history and this probe would never look there. This draws the rest of the sample across
#: the whole corpus.
#:
#: OI-201 cost: `km.documents` is corpus-cardinality (hundreds of rows, 671 on the E-final store),
#: the projection is three small columns, there is no join, no grouping and no `vector` column, and
#: the whole check already runs under `SET LOCAL statement_timeout`. `ORDER BY random()` on a table
#: this size is a sort of a few hundred narrow rows — the alternative, `TABLESAMPLE`, cannot give a
#: bounded COUNT on a small table and would sometimes return nothing.
_RANDOM_DOCS_SQL = text(
    "SELECT doc_id, sha256, filename FROM km.documents"
    " WHERE status IN ('active', 'degraded') AND doc_id <> ALL(:exclude)"
    " ORDER BY random() LIMIT :n"
)

_CLAIMS_FOR_DOC_SQL = text(
    "SELECT c.claim_id, c.char_start, c.char_end, c.quote, c.support,"
    "       k.char_start AS chunk_start, k.char_end AS chunk_end"
    "  FROM (SELECT claim_id, char_start, char_end, quote, support, chunk_id FROM km.claims"
    "         WHERE doc_id = :d LIMIT :k) c"  # claims_doc_idx
    "  LEFT JOIN km.chunks k ON k.chunk_id = c.chunk_id"  # chunks_pkey: one lookup per sampled claim
)

#: v2.10 (OI-1231, F5): the closed vocabularies of the origin keys.
_ANCHOR_BY = ("filed", "search", "judge_line", "sibling")
_VERDICT_BY = ("cite", "chunk", "judge")


def _frame(span: object, lo: int, hi: int) -> tuple[int, int] | None:
    """``span`` as ``(start, end)`` when it is a ``[start, end]`` pair of integers inside ``[lo, hi]``, else None."""
    if not isinstance(span, list) or len(span) != 2:
        return None
    a, b = span
    if any(not isinstance(x, int) or isinstance(x, bool) for x in (a, b)):
        return None
    return (a, b) if lo <= a < b <= hi else None


def _support_origin_defects(support: dict, n_canon: int, chunk: tuple[int, int] | None) -> list:
    """OI-1231 (F5): the frame of a v2.10 record's ORIGIN keys; ``[]`` for an older record (no ``anchor_by``).

    ``filed``, the evidence span and EVERY evidence anchor lie inside canon and inside the claim's chunk (``chunk``, when
    known); the evidence names exactly one value anchor, inside its span; an anchor_by "filed" value anchor lies inside
    ``filed``; a "chunk" verdict is SUPPORTED on a filed line that reads PARTIAL and misses context fields only. Evidence
    anchors are judged here alone: they are never part of ``anchors``."""
    if "anchor_by" not in support:
        return []
    from km.claims.support import CONTEXT_MISSING

    out: list[str] = []
    lo, hi = chunk if chunk is not None else (0, n_canon)
    lo, hi = max(lo, 0), min(hi, n_canon)
    by, verdict_by = support.get("anchor_by"), support.get("verdict_by")
    ev = support.get("evidence")
    if by not in _ANCHOR_BY or verdict_by not in _VERDICT_BY:
        out.append("origin_vocabulary")
    filed = _frame(support.get("filed"), lo, hi)
    if filed is None and support.get("filed") is not None:
        out.append("filed_out_of_frame")
    if by == "filed" and (filed is None or _frame(support.get("value_anchor"), *filed) is None):
        out.append("filed_anchor_outside_filed")
    if (verdict_by == "chunk") != (ev is not None):
        out.append("evidence_mismatch")
    if verdict_by == "chunk":
        missing = support.get("filed_missing")
        if not (
            support.get("verdict") == "SUPPORTED"
            and support.get("filed_verdict") == "PARTIAL"
            and isinstance(missing, list)
            and missing
            and set(missing) <= CONTEXT_MISSING
        ):
            out.append("chunk_verdict_not_context")
    if ev is None:
        return out
    span = _frame(ev.get("span"), lo, hi) if isinstance(ev, dict) else None
    if span is None:
        return [*out, "evidence_out_of_frame"]
    anchors = ev.get("anchors")
    if not isinstance(anchors, list) or any(
        not isinstance(a, list) or len(a) != 3 or _frame(a[1:], lo, hi) is None for a in anchors
    ):
        return [*out, "evidence_anchor_out_of_frame"]
    values = [a[1:] for a in anchors if a[0] == "value"]
    if len(values) != 1 or _frame(values[0], *span) is None:
        out.append("evidence_value_anchor")
    return out


def _support_anchor_defects(
    support: object,
    char_start: int,
    char_end: int,
    n_canon: int,
    chunk: tuple[int, int] | None = None,
) -> list:
    """OI-603 lane L2 (PLAN-r5 Q15, D2): the provenance sample iterates a v2 row's SECONDARY anchors.

    Anchors carry no stored text, so what can be verified is their FRAME: every anchor
    ``[role, cs, ce]`` lies inside canon (0 <= cs < ce <= len(canon)), the record names exactly one
    ``value`` anchor equal to its ``value_anchor``, that value anchor lies inside the stored span,
    and the record's ``span`` IS the stored span. Returns the defect names (empty = sound). A row
    with no support record (every v1 row) returns ``[]`` — the check is today's for it. A v2.10 record's origin keys
    are checked too (:func:`_support_origin_defects`), inside ``chunk`` (the claim's chunk, canon) when it is given."""
    if support is None:
        return []
    if not isinstance(support, dict):
        return ["support_not_object"]
    out: list[str] = []
    anchors = support.get("anchors")
    if not isinstance(anchors, list):
        return ["anchors_missing"]
    values = []
    for a in anchors:
        ok = isinstance(a, list) and len(a) == 3 and all(isinstance(x, int) for x in a[1:])
        if not ok or not 0 <= a[1] < a[2] <= n_canon:
            out.append("anchor_out_of_canon")
            continue
        if a[0] == "value":
            values.append([a[1], a[2]])
    va = support.get("value_anchor")
    if len(values) != 1 or values[0] != va:
        out.append("value_anchor_mismatch")
    elif not char_start <= values[0][0] < values[0][1] <= char_end:
        out.append("value_anchor_outside_span")
    if support.get("span") != [char_start, char_end]:
        out.append("span_mismatch")
    return out + _support_origin_defects(support, n_canon, chunk)


_PAGE_SAMPLE_SQL = text(
    "SELECT p.page_id, p.kind, p.entity_id, p.topic_slug, p.current_rev, pr.markdown"
    " FROM km.pages p"
    " JOIN km.page_revisions pr ON pr.page_id = p.page_id AND pr.rev = p.current_rev"
    " WHERE p.current_rev > 0"
    " ORDER BY random() LIMIT :n"
)

# OI-297 — the DIAGNOSIS half of a `pages.lint_spot` FAIL. The check reported the broken
# marker and nothing else, so the operator could not tell WHICH document to force-accept or
# regenerate: an unresolved marker is (almost always) a page published before its cited
# document was quarantined, and `km.synth.project`'s _ACTIVE_STATUSES then drops that
# document's claims out of `resolvable_ids`. The claim/cluster/relation ROW is still there —
# quarantine hides claims, it never deletes them — so the id in the marker still resolves to a
# document by a plain key lookup, which is what this does.
#
# One statement, three kind-keyed arms, each a PRIMARY-KEY lookup over the (deduped, capped)
# marker set — OI-201's "index-backed and bounded". The predicate side is where that is won or
# lost, and round 1 lost it (review M1): `cl.cluster_id::text = ANY(:markers)` is an EXPRESSION
# over the pk column, so `clusters_pkey`/`relations_pkey` (btree over uuid) cannot serve it and
# both arms degraded to full scans that FINISH inside the 30 s bound today and therefore no
# test would ever have shown it. The malformed-marker guard the text compare was paying for —
# "deadbeef" must not raise 22P02 — is now paid in PYTHON (`_as_uuid`), and the two uuid arms
# bind a uuid[] parameter instead (the CAST-in-SQL list-bind house style of
# `km.synth.regen_pages`). Arm 1 keeps `= ANY(:markers)` because `claims.claim_id` IS text.
# The `::text` casts that remain are in the SELECT list — projection, never a predicate.
#
# Measured on km_test_a (5,000 claims / clusters / relations seeded + ANALYZE, all inside a
# rolled-back transaction; EXPLAIN (COSTS OFF), 200 markers). BEFORE — two full scans:
#     Seq Scan on clusters cl   Filter: ((cluster_id)::text = ANY ('{...}'::text[]))
#     Seq Scan on relations r   Filter: ((relation_id)::text = ANY ('{...}'::text[]))
# AFTER — three primary-key lookups, one per arm:
#     Bitmap Index Scan on claims_pkey     Index Cond: (claim_id = ANY ('{...}'::text[]))
#     Bitmap Index Scan on clusters_pkey   Index Cond: (cluster_id = ANY ('{...}'::uuid[]))
#     Bitmap Index Scan on relations_pkey  Index Cond: (relation_id = ANY ('{...}'::uuid[]))
# (`documents`/`chunks` seq-scan in that probe because the fixture seeds one row of each; on a
# real corpus they are the `documents_pkey`/`chunks_pkey` nested-loop lookups the empty-table
# EXPLAIN already shows.) The property is pinned in source by
# ``test_no_arm_casts_its_key_column_in_the_predicate`` — an EXPLAIN test would need thousands
# of seeded rows to be meaningful, because on an empty table the planner picks any index at all.
#
# Arm 2 is LEFT-joined on purpose (review m4): `km.claims.cluster` mints clusters with a NULL
# `primary_claim_id` (member_count=0 tombstones, contract row 19), and an inner join would drop
# such a row and report a REAL cluster id as "no document behind it" — a wrong diagnosis, not
# just a missing one. It comes back with a null doc_id and its own doc_status instead.
_MARKER_DOCS_SQL = text(
    "SELECT c.claim_id AS marker, 'claim' AS marker_kind, c.doc_id, d.sha256,"
    "       d.status::text AS doc_status, ch.page"
    " FROM km.claims c"
    " JOIN km.documents d ON d.doc_id = c.doc_id"
    " JOIN km.chunks ch ON ch.chunk_id = c.chunk_id"
    " WHERE c.claim_id = ANY(:markers)"  # claims_pkey (claim_id is text)
    " UNION ALL"
    " SELECT cl.cluster_id::text, 'cluster', c.doc_id, d.sha256,"
    "        COALESCE(d.status::text, :no_primary), ch.page"
    " FROM km.clusters cl"
    " LEFT JOIN km.claims c ON c.claim_id = cl.primary_claim_id"
    " LEFT JOIN km.documents d ON d.doc_id = c.doc_id"
    " LEFT JOIN km.chunks ch ON ch.chunk_id = c.chunk_id"
    " WHERE cl.cluster_id = ANY(CAST(:uuid_markers AS uuid[]))"  # clusters_pkey
    " UNION ALL"
    " SELECT r.relation_id::text, 'relation', r.doc_id, d.sha256, d.status::text, ch.page"
    " FROM km.relations r"
    " JOIN km.documents d ON d.doc_id = r.doc_id"
    " JOIN km.chunks ch ON ch.chunk_id = r.chunk_id"
    " WHERE r.relation_id = ANY(CAST(:uuid_markers AS uuid[]))"  # relations_pkey
)

#: Cap on the marker ids one lint-spot run looks up. The reported breach list is already
#: bounded (10 pages x 5 unresolved + 5 unknown-kind markers each), so this only ever bites a
#: pathological page — but the bound is the OI-201 property, so it is applied and tested.
_MARKER_LOOKUP_CAP = 200

#: ``doc_status`` for a cluster whose ``primary_claim_id`` is NULL (a member_count=0 tombstone,
#: contract row 19) or points at a claim a re-extract removed. The cluster EXISTS — the citation
#: is not fabricated — but nothing backs it any more, so neither document-scoped remedy applies
#: and ``page_regen`` is the lever (``km.synth.project`` never renders a primary-less cluster).
_CLUSTER_WITHOUT_PRIMARY = "cluster-without-primary"


def _as_uuid(marker: str) -> str | None:
    """``marker`` as a canonical uuid string, or None if it is not one.

    The malformed-marker guard (review M1): a residual short cite id or a mangled real id must
    never reach the uuid arms, where it would raise 22P02 and fail the whole check. NB
    ``uuid.UUID`` normalises case and accepts brace/urn forms, so this could in principle
    re-key a marker — it cannot in practice, because ``CITE_MARKER_RE`` admits only
    ``[0-9a-f-]`` and anything outside that is not a uuid on either spelling.
    """
    try:
        return str(UUID(marker))
    except ValueError:
        return None


def _marker_documents(ctx: HealthContext, markers: list[str]) -> dict[str, dict[str, Any]]:
    """Map each reported marker id to the document behind it (OI-297).

    Keyed by the marker body exactly as the lint reported it. A marker with NO row — a
    fabricated id, or one whose claim a re-extract tore down — is simply ABSENT, which is
    itself the diagnosis ("nothing backs this citation any more"). A row with a null ``doc_id``
    is the different, narrower finding: the cited cluster exists but has no primary claim
    (:data:`_CLUSTER_WITHOUT_PRIMARY`). One marker normally resolves on one arm only: the three
    id spaces are disjoint in practice (a claim_id is a sha256 hex string, the other two are
    uuids), and a collision would merely keep the first-seen, clearly labelled row.
    """
    ids = sorted({m for m in markers if m})[:_MARKER_LOOKUP_CAP]
    if not ids:
        return {}
    uuid_ids = sorted({u for u in (_as_uuid(m) for m in ids) if u is not None})
    params = {
        "markers": ids,
        # An empty uuid[] is legal but makes the planner's job odd; the nil uuid is never a
        # real key, so it is a cheap "match nothing" that keeps the plan shape constant.
        "uuid_markers": uuid_ids or ["00000000-0000-0000-0000-000000000000"],
        "no_primary": _CLUSTER_WITHOUT_PRIMARY,
    }
    out: dict[str, dict[str, Any]] = {}
    for row in ctx.conn.execute(_MARKER_DOCS_SQL, params).mappings():
        doc_id = row["doc_id"]
        sha256 = row["sha256"]
        out.setdefault(
            str(row["marker"]),
            {
                "marker": str(row["marker"]),
                "marker_kind": str(row["marker_kind"]),
                "doc_id": str(doc_id) if doc_id is not None else None,
                "sha256": str(sha256) if sha256 is not None else None,
                "doc_status": str(row["doc_status"]),
                "page": row["page"],
            },
        )
    return out


#: OI-584 (session 136): which unknown-kind wiki-link bodies name an entity that EXISTS (any
#: status — a merged-away neighbour keeps its row, ``status = 'merged'``). Bounded by the breach
#: list (10 pages x 5 tokens, capped again below).
_ENTITY_NAMES_SQL = text(
    "SELECT e.canonical_name, e.status FROM km.entities e WHERE e.canonical_name = ANY(:names)"
    f" AND {standing_predicate('e')}"
)

#: Cap on the names one lint-spot run looks up (the OI-201 property, as for the marker ids).
_STALE_BULLET_NAME_CAP = 100


def _stale_relation_bullets(
    ctx: HealthContext, markdown: str, unknown_kind: list[str]
) -> list[dict[str, Any]]:
    """OI-584: the unknown-kind tokens on a PUBLISHED revision that are STALE RELATION BULLETS.

    A page renders a mechanical bullet ``- → [[<neighbour>]]``; the lint exempts it only while
    the FRESH projection still supplies that neighbour's name (``relation_bullet_names``,
    R-120-4). When the neighbour was merged away (or the relation set moved) after the page was
    published — the transient merge -> contradict -> regen window, or a standing page left by
    truncation, a failed job or an unpublished re-render (eval/reports/session-120/lanes/lint/
    REPORT.txt RESIDUAL) — the same bullet reads ``unknown_kind`` and, before this, the check
    FAILed it as an invariant-1 "unresolvable marker".

    Classified by SUPPLIED DATA, never by the token's shape: a token is a stale bullet only when
    (1) its body is the canonical name of an entity that EXISTS in ``km.entities`` (so it is a
    real neighbour name, not a fabricated marker), and (2) the lint's OWN exemption — re-run
    with that name supplied (``km.synth.lint._unknown_kind_markers``) — drops EVERY occurrence,
    i.e. each one sits on a mechanical relation-bullet line. The same token anywhere in prose
    stays an unknown-kind marker (hard).
    """
    from km.synth.lint import _unknown_kind_markers

    names = sorted({t[2:-2] for t in unknown_kind if t.startswith("[[") and t.endswith("]]")})
    names = names[:_STALE_BULLET_NAME_CAP]
    if not names:
        return []
    status_by_name: dict[str, str] = {}
    for row in ctx.conn.execute(_ENTITY_NAMES_SQL, {"names": names}).mappings():
        # several entities can share a name; "merged" is the reading the triage rule names
        prev = status_by_name.get(str(row["canonical_name"]))
        status = str(row["status"])
        if prev is None or status == "merged":
            status_by_name[str(row["canonical_name"])] = status
    if not status_by_name:
        return []
    still = set(_unknown_kind_markers(markdown, frozenset(status_by_name)))
    return [
        {"token": t, "entity_status": status_by_name[t[2:-2]]}
        for t in unknown_kind
        if t not in still and t[2:-2] in status_by_name
    ]


#: OI-1330: at most this many per-item alert keys per check per run (the newest). The store derives
#: open state from a fenced window of alert rows (store._ALERT_SCAN_LIMIT), so a bulk failure must not
#: flood it; the check's own line still carries every count.
ITEM_ALERT_CAP = 25
#: How many unacknowledged keys a check lists as PRESENT (what keeps an open item alert from clearing).
#: Past it the list is marked incomplete and the store clears nothing for that check this run.
_ITEM_PRESENT_CAP = 2000


def _failed_detail(failed: int, by_stage: dict[str, int], sp: ack.Split) -> str:
    if not failed and not sp.unacknowledged:
        return "no failed jobs"
    stages = ", ".join(f"{s}:{n}" for s, n in sorted(by_stage.items()))
    return f"{failed} failed — {stages} · {ack.describe_unacked(sp, 'failed jobs')}{ack.describe_acks(sp)}"


def _present(keys: list[str]) -> tuple[list[str], bool]:
    return keys[:_ITEM_PRESENT_CAP], len(keys) <= _ITEM_PRESENT_CAP


JOB_ITEM_PREFIX = "jobs.failed:job:"
QUARANTINE_DOC_PREFIX = "quarantine.census:doc:"
QUARANTINE_REGION_PREFIX = "quarantine.census:region:"


def _newest_failed(events: list[ack.Event]) -> list[ack.Event]:
    """The newest ``ITEM_ALERT_CAP`` failures by FAILURE time (review m3: a requeued old job that fails
    again is new and must not sort out of the cap by its low job id), oldest of them first."""
    return sorted(
        events, key=lambda e: (e.at.timestamp() if e.at is not None else 0.0, e.job_id or 0)
    )[-ITEM_ALERT_CAP:]


def _job_item_alerts(sp: ack.Split) -> dict[str, Any]:
    """One alert key per NEW unacknowledged failed job (newest ``ITEM_ALERT_CAP``); every
    unacknowledged one is PRESENT, so a job that turns 'standing' when a later ingest opens is not
    cleared — only an acknowledgement or a requeue clears it."""
    present, complete = _present([f"{JOB_ITEM_PREFIX}{e.job_id}" for e in sp.unacknowledged])
    items = {
        f"{JOB_ITEM_PREFIX}{e.job_id}": {
            "level": "warn",
            "detail": f"NEW failed job {e.job_id} ({e.stage}"
            + (f", doc {e.doc_id}" if e.doc_id else "")
            + (f", {e.code}" if e.code else "")
            + f") since {sp.baseline.describe()} — acknowledge with `km health-ack` once dispositioned",
            "value": e.as_item(),
            "undo_hint": "worker_restart",
        }
        for e in _newest_failed(sp.new)
    }
    return {
        "prefixes": [JOB_ITEM_PREFIX],
        "present": present,
        "complete": complete,
        "items": items,
    }


def _quarantine_item_key(e: ack.Event) -> str:
    prefix = QUARANTINE_REGION_PREFIX if e.kind == "region_quarantine" else QUARANTINE_DOC_PREFIX
    return f"{prefix}{e.doc_id}:{e.code}"


def _quarantine_item_alerts(sp: ack.Split) -> dict[str, Any]:
    """One alert key per UNACKNOWLEDGED quarantine — ``quarantine.census:doc:<doc_id>:<CODE>`` for a
    document, ``quarantine.census:region:<doc_id>:<CODE>`` for a document's regions of one code — so
    the alert row itself names the document and the code (OI-1330 (3)). Quarantine rows carry no
    timestamp, so 'new' cannot be read reliably: EVERY unacknowledged quarantine has its key (newest
    first under a cap of ``ITEM_ALERT_CAP`` for documents and another for regions) until it is
    acknowledged or lifted."""
    grouped: dict[str, list[ack.Event]] = {}
    for e in ack.shown_order(sp.unacknowledged):  # documents first, then newest first
        grouped.setdefault(_quarantine_item_key(e), []).append(e)
    ordered = list(grouped.items())
    present, complete = _present([k for k, _ in ordered])
    # Documents and regions each get their own cap, so dozens of designed region quarantines can never
    # crowd a whole-document quarantine out of its alert key (or the reverse).
    docs = [kv for kv in ordered if kv[0].startswith(QUARANTINE_DOC_PREFIX)][:ITEM_ALERT_CAP]
    regs = [kv for kv in ordered if kv[0].startswith(QUARANTINE_REGION_PREFIX)][:ITEM_ALERT_CAP]
    items: dict[str, Any] = {}
    for key, evs in [*docs, *regs]:
        e = evs[0]
        if e.kind == "region_quarantine":
            pages = ", ".join(f"p{x.pages}" for x in evs[:10]) + (
                f", +{len(evs) - 10} more" if len(evs) > 10 else ""
            )
            detail = f"quarantined region(s) of doc {e.doc_id} code {e.code}: {pages}"
        else:
            detail = f"quarantined document {e.doc_id} code {e.code}"
        items[key] = {
            "level": "warn",
            "detail": detail
            + " — unacknowledged (`km health-ack --kind quarantines` once dispositioned)",
            "value": {"doc_id": e.doc_id, "code": e.code, "items": [x.as_item() for x in evs[:50]]},
            "undo_hint": "quarantine_rerun",
        }
    return {
        "prefixes": [QUARANTINE_DOC_PREFIX, QUARANTINE_REGION_PREFIX],
        "present": present,
        "complete": complete,
        "items": items,
    }


def _progress(ctx: HealthContext) -> dict[str, Any]:
    from km.orchestrator.core import progress

    return progress(ctx.conn)


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------
def check_jobs(ctx: HealthContext) -> list[CheckResult]:
    """``jobs.failed`` / ``jobs.stuck`` / ``jobs.queue_age`` from one progress read + one
    oldest-queued read.

    ``jobs.stuck`` uses ONE global age bound in v1, not per-stage heartbeat bounds: the
    heartbeat refreshes ``claimed_at`` on a healthy job, so a large ``running_age_s`` is
    already the "held far beyond its stage's expected duration" signal, and per-stage bounds
    are a threshold set nothing has measured yet (design §4's honest limit).

    ``jobs.queue_age`` reads ``min(run_after)``: ``km.jobs`` has no ``created_at``, and
    ``run_after`` defaults to insert time (a retry pushes it forward, which is the correct
    direction — a backed-off job is not an aged one). The evidence field says so.
    """
    ctx.bound()
    t = ctx.thresholds
    prog = _progress(ctx)
    jobs: dict[str, dict[str, int]] = prog["jobs"]

    by_stage_failed = {stage: h.get("failed", 0) for stage, h in jobs.items() if h.get("failed")}
    failed = sum(by_stage_failed.values())
    # OI-1330: the status reads only UNACKNOWLEDGED failures (an administrator's audited
    # `km health-ack` is the one silencer); the ingest baseline LABELS the rest new / standing.
    # Each NEW failure also raises its own alert key (`jobs.failed:job:<id>`), so a standing FAIL
    # can never mask a new failure (an open check key writes no second alert row).
    sp = ack.split(ack.read_failed_jobs(ctx.conn), ack.read_acks(ctx.conn), ack.baseline(ctx.conn))
    unacked = len(sp.unacknowledged)
    if unacked >= t.jobs_failed_fail:
        failed_status, hint = FAIL, "worker_restart"
    elif unacked >= t.jobs_failed_warn:
        failed_status, hint = WARN, "worker_restart"
    else:
        failed_status, hint = OK, None
    results = [
        CheckResult(
            check_id="jobs.failed",
            plane=PLANE,
            status=failed_status,
            measured={
                "failed": failed,
                "by_stage": by_stage_failed,
                **sp.counts(),
                "new_job_ids": [e.job_id for e in _newest_failed(sp.new)],
                ITEM_ALERTS_KEY: _job_item_alerts(sp),
            },
            evidence="km.orchestrator.core.progress — km.jobs GROUP BY stage, status "
            "(the `km ingest progress` shape); km.jobs WHERE status='failed' split by "
            "km.health.ack (live `km health-ack` rows; the ingest session start labels new)",
            undo_hint=hint,
            detail=_failed_detail(failed, by_stage_failed, sp),
        )
    ]

    running_age = {k: float(v) for k, v in prog["running_age_s"].items()}
    # OI-238 residual 3 (W8-3 lane H): PER-STAGE bounds, falling back to the global one for any
    # stage not named. The measured thing is `now() - claimed_at` and the heartbeat refreshes that
    # every `heartbeat_interval_s` on a healthy job, so the right bound is the heartbeat interval
    # plus the stage's longest legitimate UN-BEATEN window (one model call with its in-client
    # attempts) — never the stage's wall clock. A stage with no model call has no per-call ceiling
    # to derive from and keeps the global bound; `measured` says which bound each stage used, so a
    # reader never has to guess.
    bounds = {s: float(t.jobs_stuck_age_s_by_stage.get(s, t.jobs_stuck_age_s)) for s in running_age}
    stuck = {s: a for s, a in running_age.items() if a > bounds.get(s, t.jobs_stuck_age_s)}
    results.append(
        CheckResult(
            check_id="jobs.stuck",
            plane=PLANE,
            status=WARN if stuck else OK,
            measured={
                "running_age_s": running_age,
                "stuck": stuck,
                "bound_s": t.jobs_stuck_age_s,
                "bound_s_by_stage": bounds,
                "per_stage_bounds_configured": dict(t.jobs_stuck_age_s_by_stage),
            },
            evidence="km.jobs max(now() - claimed_at) WHERE status='running' "
            "(heartbeats refresh claimed_at on a healthy job; the bound is that interval plus the "
            "stage's longest un-beaten model call, OI-238)",
            undo_hint="worker_restart" if stuck else None,
            detail=(
                "no job held beyond the bound"
                if not stuck
                else ", ".join(f"{s}:{a / 3600:.1f}h" for s, a in sorted(stuck.items()))
            ),
        )
    )

    oldest = {
        str(stage): float(age_s)
        for stage, age_s in ctx.conn.execute(_OLDEST_QUEUED_SQL)
        if age_s is not None
    }
    worst_age = max(oldest.values(), default=0.0)
    held = prog.get("held") or {}
    held_documents = int(held.get("documents", 0) or 0)
    held_jobs_by_stage = {str(k): int(v) for k, v in (held.get("jobs_by_stage") or {}).items()}
    held_note = (
        f'; {held_documents} held (km jobs release --doc-id <uuid> --reason "<why>")'
        if held_documents
        else ""
    )
    if worst_age > t.jobs_queue_age_fail_s:
        age_status = FAIL
    elif worst_age > t.jobs_queue_age_warn_s:
        age_status = WARN
    else:
        age_status = OK
    results.append(
        CheckResult(
            check_id="jobs.queue_age",
            plane=PLANE,
            status=age_status,
            measured={
                "oldest_queued_age_s": oldest,
                "worst_s": worst_age,
                "held_documents": held_documents,
                "held_jobs_by_stage": held_jobs_by_stage,
            },
            evidence="km.jobs min(run_after) WHERE status='queued' AND NOT held GROUP BY stage "
            "(jobs has no created_at; run_after defaults to insert time; a held document's jobs "
            "are excluded and reported as held — plan OUTAGE Row 2 (H))",
            undo_hint="worker_restart" if age_status != OK else None,
            detail=(
                "queue empty or fresh" + held_note
                if age_status == OK
                else f"oldest queued job {worst_age / 3600:.1f}h old" + held_note
            ),
        )
    )
    return results


# ---------------------------------------------------------------------------
# quarantine
# ---------------------------------------------------------------------------
def check_quarantine(ctx: HealthContext) -> list[CheckResult]:
    """Quarantined documents + region quarantines, with the delta since the last snapshot.

    A census that MOVED between two snapshots is the plane doing something new. OI-1330: the
    delta alone was not enough — it WARNed for one snapshot, never named the document, and a new
    quarantine beside a standing one read the same. The status now holds WARN while any quarantine
    is UNACKNOWLEDGED, and each unacknowledged one carries its own alert key naming the document id
    and the code; an audited ``km health-ack --kind quarantines`` takes a dispositioned one off.
    """
    ctx.bound()
    docs = int(ctx.conn.execute(_QUARANTINED_DOCS_SQL).scalar_one())
    # OI-720: regions on LIVE documents only; those on rejected / superseded documents are
    # carried under census_scope.EXCLUDED_KEY and named on the line.
    regions: dict[str, int] = {}
    excluded_regions: dict[str, int] = {}
    for row in ctx.conn.execute(_QUARANTINED_REGIONS_SQL).mappings():
        if int(row["live"]):
            regions[str(row["code"])] = int(row["live"])
        if int(row["excluded"]):
            excluded_regions[str(row["code"])] = int(row["excluded"])
    total_regions = sum(regions.values())
    total_excluded = sum(excluded_regions.values())

    prev_docs = ctx.carried("quarantined_docs")
    # OI-720: diff against the LIVE carried figure only. A snapshot written before this change
    # carries `quarantined_regions` over EVERY document (rejected included); diffing the live
    # figure against it would print a fabricated drop, so such a snapshot reads "no prior live
    # figure" for regions (the advisory_fail_safe_share pattern).
    prev_regions = ctx.carried("quarantined_regions_live")
    d_docs = None if prev_docs is None else docs - int(prev_docs)
    d_regions = None if prev_regions is None else total_regions - int(prev_regions)

    grew = max(d_docs or 0, d_regions or 0)
    # OI-1330: the status HOLDS while any quarantine is unacknowledged (it used to WARN for one
    # snapshot on a growth delta and then read OK with the new quarantine still unnamed). Each
    # unacknowledged quarantine has its own alert key naming the document and the code; an audited
    # `km health-ack --kind quarantines` is what takes one off. The delta stays on the line.
    sp = ack.split(ack.read_quarantines(ctx.conn), ack.read_acks(ctx.conn), ack.baseline(ctx.conn))
    status = WARN if sp.unacknowledged else OK
    docs_part = f"{docs} quarantined docs" + ("" if d_docs is None else f" ({d_docs:+d})")
    regions_part = f"{total_regions} quarantined regions" + (
        "" if d_regions is None else f" ({d_regions:+d})"
    )
    detail = f"{docs_part} / {regions_part}"
    if d_docs is None and d_regions is None:
        detail += " (no prior snapshot to diff)"
    elif d_regions is None:
        detail += " (no prior live region figure to diff — OI-720)"
    detail += census_scope.excluded_clause(total_excluded, "quarantined regions")
    detail += " · " + ack.describe_unacked(sp, "quarantines") + ack.describe_acks(sp)
    if grew >= ctx.thresholds.quarantine_delta_warn and not sp.unacknowledged:
        detail += " (the growth is acknowledged)"
    return [
        CheckResult(
            check_id="quarantine.census",
            plane=PLANE,
            status=status,
            measured={
                "docs": docs,
                "regions_total": total_regions,
                "regions_by_code": regions,
                "delta_docs": d_docs,
                "delta_regions": d_regions,
                **sp.counts(),
                ITEM_ALERTS_KEY: _quarantine_item_alerts(sp),
                census_scope.SCOPE_KEY: census_scope.SCOPE_LIVE,
                census_scope.EXCLUDED_KEY: {
                    "regions_total": total_excluded,
                    "regions_by_code": excluded_regions,
                },
            },
            evidence="km.documents WHERE status='quarantined' (documents_status_idx) + "
            "km.doc_regions WHERE status='quarantined' JOIN km.documents GROUP BY "
            "quarantine_code, split live / rejected-or-superseded (OI-720); per quarantine "
            "split by km.health.ack (live `km health-ack` rows; OI-1330)",
            undo_hint="quarantine_rerun" if status != OK else None,
            detail=detail,
        )
    ]


# ---------------------------------------------------------------------------
# provenance.spot — the invariant-1 probe
# ---------------------------------------------------------------------------
def check_provenance_spot(ctx: HealthContext) -> list[CheckResult]:
    """Re-verify N sampled claims span-deterministically against canon.

    Invariant 1 ("provenance is sacred") is the one invariant whose breach is silent: nothing
    in the read path re-checks that ``canon[char_start:char_end] == quote``. This samples it,
    using the SAME function the write path gates on
    (:func:`km.claims.grounding.ground_claim`) — not a re-implementation, so the probe cannot
    be more lenient than the gate.

    Any single failure is FAIL, not WARN. There is no acceptable rate of ungrounded claims.
    """
    ctx.bound()
    t = ctx.thresholds
    from km.claims.grounding import ground_claim

    derived = Path(ctx.cfg.paths.get("derived", "/srv/km/derived"))
    # OI-238 residual 1: a NEWEST slice plus a RANDOM slice. Newest is kept (a regression usually
    # arrives with new ingestion, and a purely random sample would notice it later than today's
    # does); random is added so an old document can be checked at all.
    n_newest = max(1, round(t.doc_sample_n * t.provenance_sample_newest_fraction))
    newest = ctx.conn.execute(_RECENT_DOCS_SQL, {"n": n_newest}).mappings().all()
    n_random = max(0, t.doc_sample_n - len(newest))
    random_docs = (
        ctx.conn.execute(
            _RANDOM_DOCS_SQL,
            {"n": n_random, "exclude": [r["doc_id"] for r in newest]},
        )
        .mappings()
        .all()
        if n_random
        else []
    )
    docs = [*newest, *random_docs]
    if not docs:
        return [
            CheckResult(
                check_id="provenance.spot",
                plane=PLANE,
                status=UNKNOWN,
                measured={"sampled": 0},
                evidence="km.documents (no active/degraded documents to sample)",
                detail="nothing to sample",
            )
        ]

    per_doc = max(1, math.ceil(t.provenance_sample_n / len(docs)))
    checked = 0
    failures: list[dict[str, Any]] = []
    missing_canon: list[str] = []
    for doc in docs:
        if checked >= t.provenance_sample_n:
            break
        canon_file, _ = canon_paths(derived, str(doc["sha256"]))
        try:
            canon_text = read_canon_file(canon_file)
        except OSError:
            missing_canon.append(str(doc["filename"]))
            continue
        remaining = min(per_doc, t.provenance_sample_n - checked)
        rows = ctx.conn.execute(
            _CLAIMS_FOR_DOC_SQL, {"d": doc["doc_id"], "k": remaining}
        ).mappings()
        for row in rows:
            checked += 1
            cs, ce = int(row["char_start"]), int(row["char_end"])
            chunk = (
                (int(row["chunk_start"]), int(row["chunk_end"]))
                if row.get("chunk_start") is not None and row.get("chunk_end") is not None
                else None
            )
            anchor_defects = _support_anchor_defects(
                row.get("support"), cs, ce, len(canon_text), chunk
            )
            if not ground_claim(canon_text, cs, ce, str(row["quote"])) or anchor_defects:
                failure: dict[str, Any] = {
                    "claim_id": str(row["claim_id"]),
                    "doc_id": str(doc["doc_id"]),
                    "filename": str(doc["filename"]),
                    "span": [cs, ce],
                }
                if anchor_defects:  # OI-603 L2: present only for a v2 row's anchor defect
                    failure["support_anchors"] = anchor_defects
                failures.append(failure)

    if failures:
        status = FAIL
        detail = (
            f"{len(failures)} of {checked} sampled claims do NOT ground against canon — "
            "invariant 1 breach"
        )
    elif checked == 0:
        status = UNKNOWN
        detail = "no claims reachable in the sampled documents"
    elif missing_canon:
        status = WARN
        detail = (
            f"{checked} sampled claims ground; canon unreadable for {len(missing_canon)} doc(s)"
        )
    else:
        status = OK
        detail = f"{checked} sampled claims ground exactly against canon"

    return [
        CheckResult(
            check_id="provenance.spot",
            plane=PLANE,
            status=status,
            measured={
                "sampled": checked,
                "failures": failures[:10],
                "n_failures": len(failures),
                "docs_sampled": len(docs),
                "canon_unreadable": missing_canon[:10],
            },
            evidence="km.claims via claims_doc_idx on a NEWEST + RANDOM km.documents sample "
            "(OI-238 residual 1), re-verified "
            "with km.claims.grounding.ground_claim against /srv/km/derived/canon",
            undo_hint="quarantine_rerun" if failures else None,
            detail=detail,
        )
    ]


# ---------------------------------------------------------------------------
# pages.lint_spot
# ---------------------------------------------------------------------------
def check_pages_lint_spot(ctx: HealthContext) -> list[CheckResult]:
    """Re-lint N published page revisions against a FRESHLY computed resolvable pool.

    The mechanism is the session-54 A-1 invariant watcher's, re-implemented here rather than
    imported: ``eval/reports/session-54/campaign/tooling/inv_watch.py`` is session tooling
    under ``eval/`` and importing it would make a shipped check depend on a report tree
    (design §5 delta 5). What IS reused is the production code both of them call —
    :func:`km.synth.project.resolvable_ids` and :func:`km.synth.lint.citation_lint`.

    Recomputing the pool is the whole point: linting a published page against the pool it was
    RENDERED with would only re-derive the render-time verdict. A page whose backing claims
    have since moved is exactly the silent breach this samples for.
    """
    ctx.bound()
    from km.synth.lint import citation_lint
    from km.synth.project import (
        build_entity_page_input,
        build_topic_page_input,
        resolvable_ids,
    )
    from km.synth.types import plain_links

    rows = ctx.conn.execute(_PAGE_SAMPLE_SQL, {"n": ctx.thresholds.lint_sample_n}).mappings().all()
    if not rows:
        return [
            CheckResult(
                check_id="pages.lint_spot",
                plane=PLANE,
                status=UNKNOWN,
                measured={"sampled": 0},
                evidence="km.pages JOIN km.page_revisions ON current_rev (no published pages)",
                detail="no published page revisions to sample",
            )
        ]

    breaches: list[dict[str, Any]] = []
    no_input: list[str] = []
    for row in rows:
        if row["kind"] == "entity" and row["entity_id"] is not None:
            page_input = build_entity_page_input(ctx.conn, UUID(str(row["entity_id"])), ctx.cfg)
        elif row["kind"] == "topic" and row["topic_slug"]:
            page_input = build_topic_page_input(ctx.conn, str(row["topic_slug"]), ctx.cfg)
        else:
            page_input = None
        if page_input is None:
            # A PUBLISHED revision whose projection no longer builds is itself a finding.
            no_input.append(str(row["page_id"]))
            continue
        markdown = plain_links(str(row["markdown"] or ""))
        res = citation_lint(markdown, resolvable_ids(page_input))
        if not res.ok:
            unknown = list(res.unknown_kind_markers)
            stale = _stale_relation_bullets(ctx, markdown, unknown) if unknown else []
            stale_tokens = {s["token"] for s in stale}
            breaches.append(
                {
                    "page_id": str(row["page_id"]),
                    "rev": int(row["current_rev"]),
                    "unresolved": list(res.unresolved_markers)[:5],
                    # every unknown-kind token, stale bullets included (the persisted meaning)
                    "unknown_kind": unknown[:5],
                    "uncited_n": len(res.uncited_sentences),
                    # OI-584: the subset classified as stale relation bullets, and the rest
                    "stale_relation_bullets": stale[:5],
                    "unknown_kind_hard": [t for t in unknown if t not in stale_tokens][:5],
                }
            )

    # OI-297: name the DOCUMENT behind each unresolved marker, so the alert says what to act
    # on. Unknown-kind tokens are deliberately not looked up — their KIND is the finding and
    # their body is not an id in any of the three spaces. The existing breach keys are left
    # exactly as they were; ``documents`` is added beside them.
    doc_by_marker = _marker_documents(ctx, [m for b in breaches for m in b["unresolved"]])
    for breach in breaches:
        breach["documents"] = [doc_by_marker[m] for m in breach["unresolved"] if m in doc_by_marker]
    breach_doc_ids = sorted(
        {d["doc_id"] for b in breaches for d in b["documents"] if d["doc_id"] is not None}
    )

    # An unresolved / unknown-kind marker on a PUBLISHED page is an invariant-1 breach; an
    # uncited sentence is a lint failure of a different order. Both fail the lint, so both are
    # reported — the severity split follows the marker classes.
    #
    # OI-584: a STALE RELATION BULLET (see _stale_relation_bullets) is NOT an invariant-1 breach:
    # it names a real entity and carries no proposition. It is its own WARN class with its own
    # remedy (the session-120 LINT triage rule), never folded into `hard`.
    hard = [b for b in breaches if b["unresolved"] or b["unknown_kind_hard"]]
    stale_pages = [b for b in breaches if b["stale_relation_bullets"]]
    stale_note = (
        f"; {len(stale_pages)} carry a STALE relation bullet (a neighbour merged away or the"
        " relation set moved since publish — not an invariant-1 breach, OI-584: re-enqueue"
        " regen; if the re-render did not publish, decide the page_diff / clear the floor)"
        if stale_pages
        else ""
    )
    if hard:
        status = FAIL
        detail = (
            f"{len(hard)} of {len(rows)} sampled published revisions carry an unresolvable marker"
            + stale_note
        )
    elif breaches or no_input:
        status = WARN
        detail = (
            f"{len(breaches)} of {len(rows)} sampled revisions fail the citation lint"
            f"{f'; {len(no_input)} have no rebuildable projection' if no_input else ''}"
            + stale_note
        )
    else:
        status = OK
        detail = f"{len(rows)} sampled published revisions re-lint clean"

    return [
        CheckResult(
            check_id="pages.lint_spot",
            plane=PLANE,
            status=status,
            measured={
                "sampled": len(rows),
                "breaches": breaches[:10],
                "n_breaches": len(breaches),
                "n_hard": len(hard),
                "n_stale_relation_bullet_pages": len(stale_pages),
                "no_page_input": no_input[:10],
                "doc_ids": breach_doc_ids,
            },
            evidence="km.pages JOIN km.page_revisions ON current_rev, re-linted with "
            "km.synth.lint.citation_lint against a freshly built km.synth.project.resolvable_ids; "
            "each unresolved marker keyed back to its km.claims / km.clusters / km.relations row "
            "for the owning doc_id + sha256 + source page (OI-297)",
            undo_hint="force_accept_republish,page_regen" if status != OK else None,
            detail=detail,
        )
    ]


# ---------------------------------------------------------------------------
# advisory.rate_drift
# ---------------------------------------------------------------------------
def check_advisory_drift(ctx: HealthContext) -> list[CheckResult]:
    """Corpus FAIL-SAFE advisory share vs the last snapshot's stored figure.

    CONSUMES the ``claims.advisory`` degradation class's own census (design §5 delta 1) — the
    absolute share is that class's job and is rendered by the degradations wrap; what this
    adds is the DELTA, which is how a strata-gate state change shows up without re-running any
    gate.

    OI-117 (b), owner ruling R-117-2: the status watches ONLY the fail-safe share —
    ``(advisory − single_sighting.alone) / total``. ``single_sighting.alone`` counts claims whose
    ONLY advisory reason is ``single_sighting`` (an identity-bucket effect, not a trust signal;
    owner ruling 25), so a claim carrying a fail-safe reason beside it stays in the watched
    share. The seen-once share is reported beside it and NEVER moves the status.
    ``measured["share"]`` keeps its persisted meaning (the TOTAL share) and is carried as
    ``advisory_share``; the watched share rides its OWN carried key
    ``advisory_fail_safe_share``, so the first snapshot after this change — whose previous
    snapshot carries only the total share — reads "first reading", never a fail-safe-vs-total
    diff (W9-A scoping trap F7). An advisory claim with an empty/NULL reason array (census key
    ``"(none)"``) is not ``alone`` and so counts as FAIL-SAFE — the conservative direction.

    A payload WITHOUT the ``single_sighting`` split reads UNKNOWN (review r1 MINOR-1): the
    fail-safe share is not derivable, and treating the total as the fail-safe share would diff a
    total against a carried fail-safe figure — a spurious alarm manufactured by an instrument
    change. Its measured carries the total ``share`` (still carried as ``advisory_share``) and
    ``single_sighting_reported = False``, and NO ``fail_safe_share``, so nothing poisons the
    next run's carry. The exact census always writes the split; the bounded one has no
    ``advisory`` key and reads UNKNOWN above.
    """
    ctx.bound()
    report = ctx.degradation_report()
    row = next(
        (c for c in report.get("classes", []) if c.get("id") == "claims.advisory"),
        None,
    )
    value = (row or {}).get("value") or {}
    advisory = value.get("advisory")
    total = value.get("total_estimate")
    if not row or advisory is None or not total:
        return [
            CheckResult(
                check_id="advisory.rate_drift",
                plane=PLANE,
                status=UNKNOWN,
                measured={"error": ctx.degradation_error},
                evidence="km.common.degradations.report.build_report -> claims.advisory "
                "(census unavailable)",
                detail="advisory census unavailable"
                + (f": {ctx.degradation_error}" if ctx.degradation_error else ""),
            )
        ]

    single = value.get("single_sighting")
    if not (isinstance(single, dict) and single.get("alone") is not None):
        total_share = float(advisory) / float(total)
        return [
            CheckResult(
                check_id="advisory.rate_drift",
                plane=PLANE,
                status=UNKNOWN,
                measured={
                    "share": total_share,
                    "advisory": advisory,
                    "total_estimate": total,
                    "single_sighting_reported": False,
                },
                evidence="km.common.degradations.report.build_report -> claims.advisory "
                "(no single_sighting split in the census payload)",
                detail="single_sighting split absent — fail-safe advisory share not derivable "
                f"(total share {total_share * 100:.1f}%, reported only)",
            )
        ]
    alone = int(single["alone"])
    fail_safe = max(int(advisory) - alone, 0)
    share = float(advisory) / float(total)
    fs_share = float(fail_safe) / float(total)
    so_share = float(alone) / float(total)
    measured: dict[str, Any] = {
        "share": share,
        "fail_safe_share": fs_share,
        "seen_once_share": so_share,
        "advisory": advisory,
        "fail_safe_advisory": fail_safe,
        "single_sighting_alone": alone,
        "single_sighting_reported": True,
        "total_estimate": total,
    }
    seen_once_clause = f"; seen-once share {so_share * 100:.1f}% (reported, never alarms)"
    prev = ctx.carried("advisory_fail_safe_share")
    if prev is None:
        return [
            CheckResult(
                check_id="advisory.rate_drift",
                plane=PLANE,
                status=OK,
                measured=measured,
                evidence="km.common.degradations.report.build_report -> claims.advisory "
                "(no prior fail-safe share to diff)",
                detail=f"fail-safe advisory share {fs_share * 100:.1f}% — first reading, "
                f"nothing to diff{seen_once_clause}",
            )
        ]

    drift_pp = (fs_share - float(prev)) * 100.0
    measured["previous_fail_safe_share"] = float(prev)
    measured["drift_pp"] = drift_pp
    # NIT-1: the same figure under an unambiguous name, so a reader of mixed-era snapshots
    # (where ``drift_pp`` was the TOTAL drift) need not know the era. Alias, never rename.
    measured["fail_safe_drift_pp"] = drift_pp
    # Report-only deltas beside the watched one: never read by the status below.
    prev_total = ctx.carried("advisory_share")
    if prev_total is not None:
        measured["previous_share"] = float(prev_total)
        measured["total_drift_pp"] = (share - float(prev_total)) * 100.0
    prev_seen_once = ctx.carried("advisory_seen_once_share")
    if prev_seen_once is not None:
        measured["previous_seen_once_share"] = float(prev_seen_once)
        measured["seen_once_drift_pp"] = (so_share - float(prev_seen_once)) * 100.0
    t = ctx.thresholds
    if abs(drift_pp) >= t.advisory_drift_fail_pp:
        status = FAIL
    elif abs(drift_pp) >= t.advisory_drift_warn_pp:
        status = WARN
    else:
        status = OK
    return [
        CheckResult(
            check_id="advisory.rate_drift",
            plane=PLANE,
            status=status,
            measured=measured,
            evidence="km.common.degradations.report.build_report -> claims.advisory "
            "(fail-safe share = advisory - single_sighting.alone, OI-117 (b)), diffed against "
            "the previous health.snapshot's carried advisory_fail_safe_share",
            undo_hint="gate_dark" if status != OK else None,
            detail=f"fail-safe advisory share {fs_share * 100:.1f}% ({drift_pp:+.1f} pp since "
            f"the last snapshot){seen_once_clause}",
        )
    ]
