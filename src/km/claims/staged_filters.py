"""Compose document exclusions before any subject, mention or relation is planned.

D-3334: coordinates are (chunk id, original array position), never positions in
another detector's output. Each census describes its own decisions, including
intersections. A shared exclusion removes only one row. Entity records are not
filtered: the graph's type split still spans the full document.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from km.claims import relation_check

if TYPE_CHECKING:
    from km.claims.label_less_values import LabelLessReport
    from km.claims.reference_runs import ReferenceEntryReport

Rows = list[tuple[Any, dict]]
Positions = set[tuple[str, int]]


def exclude(staged: Rows, claims: Positions, relations: Positions) -> Rows:
    """Project once. Leave the stored rows and unchanged payload objects untouched."""
    if not claims and not relations:
        return staged
    result: Rows = []
    for chunk_id, payload in staged:
        cid = str(chunk_id)
        kept = {}
        for field, omitted in (("claims", claims), ("relations", relations)):
            rows = payload.get(field) or []
            if rows and omitted:
                selected = [row for i, row in enumerate(rows) if (cid, i) not in omitted]
                if len(selected) != len(rows):
                    kept[field] = selected
        result.append((chunk_id, {**payload, **kept} if kept else payload))
    return result


def resolve_view(
    conn: Any, cfg: dict | None, *, doc_id: Any, staged: Rows, only_chunks: Sequence[Any] | None
) -> tuple[Rows, ReferenceEntryReport, LabelLessReport]:
    """Both detectors run even when dark, for their independent in-transaction censuses."""
    from km.claims import catch_all_twin as twin
    from km.claims import label_less_values as llv
    from km.claims import reference_runs as rc
    from km.claims.resighting import demote_enabled

    claims, relations, refs = rc.plan_exclusions(
        conn, cfg, doc_id=doc_id, staged=staged, only_chunks=only_chunks
    )
    enabled = llv.enabled(cfg)
    report = llv.LabelLessReport()
    report.configure(drop=enabled)
    values = None
    try:
        values = llv.view(conn, staged, enabled=False)
        report.record_document(staged, values, applied=enabled)
    except SQLAlchemyError:
        raise  # the transaction is gone: the stage's own fault path
    except Exception as exc:
        if enabled:
            raise
        report = llv.LabelLessReport(detector_error=type(exc).__name__)
        report.configure(drop=False)
    if enabled and values is not None:
        claims.update(k for k, decision in values.decisions.items() if decision.drop)
        relations.update(values.rel_drops)
    # last: a fact another rule leaves out is no twin
    twins, report.twin = twin.plan(
        staged, claims, on=twin.enabled(cfg), demotes=demote_enabled(cfg or {})
    )
    if report.twin.on:
        claims.update(twins)
    relations.update(relation_check.held(staged, cfg))
    return exclude(staged, claims, relations), refs, report


def relate_view(
    conn: Any, cfg: dict | None, *, doc_id: Any, staged: Rows, only_chunks: Sequence[Any] | None
) -> tuple[Rows, int | None]:
    """No dark reads. Filter the full document before limiting the end walk to the job.

    The relation-end collector also reads claims to exclude subjects. It must
    not suppress a retained end on behalf of a claim resolve did not mint.
    """
    from km.claims import catch_all_twin as twin
    from km.claims import label_less_values as llv
    from km.claims import reference_runs as rc
    from km.claims.resighting import demote_enabled

    claims: Positions = set()
    relations: Positions = set()
    dropped = None
    whole = rc.drop_enabled(cfg)
    if whole or rc.subject_drop_enabled(cfg):
        claims, relations, _ = rc.plan_exclusions(
            conn, cfg, doc_id=doc_id, staged=staged, only_chunks=only_chunks
        )
    if whole:
        scope = {str(c) for c in only_chunks} if only_chunks else None
        dropped = sum(scope is None or cid in scope for cid, _ in relations)
    if llv.enabled(cfg):
        values = llv.view(conn, staged, enabled=False)
        claims.update(k for k, decision in values.decisions.items() if decision.drop)
        relations.update(values.rel_drops)
    if twin.enabled(cfg):
        claims.update(twin.plan(staged, claims, on=True, demotes=demote_enabled(cfg or {}))[0])
    # OI-1394: a relation the check holds is no relation for either stage (a surface it alone names is a listed name)
    relations.update(relation_check.held(staged, cfg))
    return exclude(staged, claims, relations), dropped
