"""Review-queues + read-only tensions API (Wave 4 Task 12; FR-A1/A2).

Claim-layer review kinds (M4 dropped ``tension`` from the enum and ``page_diff``
is synthesis-era, Wave 5): ``entity_provisional | entity_merge |
attribute_proposal | supersession``, joined by ``attribute_merge`` (OI-130,
migration 0029 — the attribute-registry counterpart of ``entity_merge``; it
accepts through ``km.claims.attribute_merge.merge_attributes`` and is barred
from the BATCH route only, see ``_reject_batched_attribute_merge``).

Auth (pinned API contract; **M9 amendment, Wave 6b Phase 1 Task 1H** — see
addendum D-IMPL-66, superseding D-IMPL-60's admin-only fence for the delegated
surface below):
- ``/admin/review*`` DECIDE/BATCH routes (``decide``, ``batch``) and the four
  claim-layer kinds on the LIST/PREVIEW routes stay ``require_admin`` — merges,
  supersessions and registry decisions are still admin-only (Design §8, FR-A2;
  M4/M9). Delegation below is scoped to ``page_diff`` ONLY (least privilege).
- ``/review/{id}/publish`` and ``/review/{id}/keep`` (page_diff actions) now
  require ``require_reviewer`` (``role='admin' OR can_adjudicate``): the M9
  amendment scopes ``can_adjudicate`` to TENSION adjudication **and**
  ``page_diff`` adjudication (a reviewer is still a human with an
  admin-granted, audited, revocable grant — invariant 3 preserved). A plain
  non-reviewer user still 403s.
- ``GET /admin/review`` (the list route) is also ``require_reviewer`` now, but
  a non-admin reviewer may ONLY pass ``kind=page_diff`` — any other kind (or no
  kind filter, which would return every kind) 403s for a non-admin, so a
  delegated reviewer can discover open page_diffs without gaining visibility
  into the four admin-only claim-layer queues (see
  ``_require_admin_or_page_diff_kind``).
- ``/admin/tensions*`` are READ-ONLY and use ``require_reviewer``
  (``role='admin' OR can_adjudicate``) as an AC-3 admin evidence surface;
  tension ADJUDICATION actions are Wave 5.

Every decide happens in ONE transaction with its audit row (``review.decide`` /
``review.batch``, actor = user_id). A PERSON writes ``claims.superseded_by`` only through
the supersession accept path here; the conflict plane's machine supersession (INV.03 as signed,
R-147-82) is K3 lane L5's, on code-checked document evidence alone. Merges execute via
``km.claims.merge.merge_entities`` (Task 11) through the ``_merge_entities``
indirection so this module imports cleanly while that sibling lands.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text

from km.api.ask import request_llm  # shared LLM-client seam (OI-27c; mirrors probe.py)
from km.api.auth import UserCtx
from km.api.deps import audit, request_engine, require_scope_admin, require_scope_reviewer
from km.claims import polarity_display
from km.common.db import current_plane
from km.common.llm import LLMClient
from km.ingest.embed import vector_literal
from km.orchestrator.core import enqueue, enqueue_contradict_for_entities
from km.pus import scope as pus_scope
from km.pus import uploads as pus_uploads
from km.synth.citations import revision_citations, unresolvable
from km.synth.revision import _embed_page_markdown
from km.titles import overlay

# page_diff (Wave 5, M4): opened by a citation-lint failure (ref.basis='lint', NO
# revision persisted) OR the embedding diff gate (ref.basis='diff_gate', an
# unpublished diff_flagged revision exists). Publish/keep-prior are REVIEWER-
# GRANTABLE (require_reviewer: role='admin' OR can_adjudicate) as of the M9
# amendment (Wave 6b Task 1H, addendum D-IMPL-66) — can_adjudicate's scope now
# covers page_diff adjudication in addition to tensions (governing M9/FR-A2 was
# amended, superseding D-IMPL-60's admin-only fence for this surface). See
# publish_page_diff / keep_page_diff below.

router = APIRouter(tags=["review"])

# The four Wave-4 claim-layer kinds (M4: no 'tension'; 'page_diff' is Wave 5).
_REVIEW_KINDS = frozenset(
    {
        "entity_provisional",
        "entity_merge",
        "attribute_proposal",
        "supersession",
        # OI-130 (migration 0029): attribute merges reach a human through this queue
        # instead of an operator's `km attributes merge` CLI call. Admin-only like the
        # other claim-layer kinds, decided one at a time — see _reject_batched_attribute_merge.
        "attribute_merge",
    }
)

# READ-path filterable kinds: the four claim-layer kinds PLUS ``page_diff`` (C2
# discoverability). ``page_diff`` is admissible as a ``kind=`` filter on the LIST
# route so admins can surface page_diffs directly rather than have low-impact ones
# fall below a bounded window of other kinds (the >500-open-items gap). It stays
# BARRED from the generic decide/batch EFFECT paths via ``_reject_generic_page_diff``
# — filtering to read is not the same as finalizing.
_LIST_REVIEW_KINDS = _REVIEW_KINDS | {"page_diff"}

# Enum value sets (migration 0001) — validated in-Python so a typo returns 422,
# not a 500 from an unhandled CAST DataError (mirrors the _REVIEW_KINDS pattern).
_TENSION_TYPES = frozenset(
    {
        "hard",
        "requirement_gap",
        "governance",
        "scope_mismatch",
        "bounds_anomaly",
        "semantic_advisory",
    }
)
_TENSION_STATUSES = frozenset({"open", "acknowledged", "resolved", "irreconcilable"})
_TENSION_VISIBILITIES = frozenset({"admin", "user"})


def _lock_entities(conn, entity_ids) -> None:
    """M31 advisory locks: every entity, sorted text order, before the first write.

    Global constraint 8 — any txn touching claims/clusters/tensions for an entity
    set takes ``pg_advisory_xact_lock(hashtext(entity_id))`` in sorted text order
    before its first write. The supersession accept paths below write
    ``km.claims.superseded_by`` for one entity, so they lock it first.
    """
    for eid in sorted({str(e) for e in entity_ids if e is not None}):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": eid})


# ---------------------------------------------------------------------------
# merge indirection — Task 11's merge op lands as a Phase-C sibling; the lazy
# import keeps this module importable meanwhile, and lets tests monkeypatch
# ``km.api.review._merge_entities`` without the module existing yet.
# ---------------------------------------------------------------------------
def _merge_entities(conn, *, winner: uuid.UUID, loser: uuid.UUID, actor: str, by: str) -> dict:
    from km.api import app as app_module  # load_config seam (same as _synth_cfg)

    # OI-204 + OI-147: thread BOTH identity flags into the relink so a human merge re-keys
    # moved claims with the SAME keys resolve ships — [resolution].polarity_fold_enabled and
    # [contradiction].interval_compare_enabled, read exactly as resolve reads them (km.toml is
    # the only home for either). They travel together; threading one alone is the OI-204 defect.
    from km.claims.compare import interval_compare_enabled
    from km.claims.merge import merge_entities  # Task 11 seam (pinned signature)
    from km.claims.resolve import _polarity_fold_enabled
    from km.claims.value_canon import value_canon_enabled
    from km.common.db import on_corpus_plane
    from km.graph.contract.levers import graph_levers

    toml = app_module.load_config().toml
    return merge_entities(
        conn,
        winner=winner,
        loser=loser,
        actor=actor,
        by=by,
        graph=graph_levers(toml) if on_corpus_plane() else None,
        fold=_polarity_fold_enabled(toml),
        intervals=interval_compare_enabled(toml),
        canon=value_canon_enabled(toml),
    )


def _person_keeps_apart(conn, entity_a: uuid.UUID, entity_b: uuid.UUID) -> tuple[int, ...]:
    """The standing records of a person that keep these two rows apart (OI-1278), as a MACHINE's merge of the two would be
    refused for them; ``()`` and no statement while [graph].enabled is off or on a personal store. For the caller that writes
    before it merges (the adjudication writeback) and for the batch accept."""
    from km.api import app as app_module
    from km.common.db import on_corpus_plane
    from km.graph.contract.levers import graph_levers
    from km.graph.link import distinct

    toml = app_module.load_config().toml
    return distinct.person_keeps_apart(
        conn, entity_a, entity_b, graph=graph_levers(toml) if on_corpus_plane() else None
    )


def _merge_attributes(conn, *, winner: uuid.UUID, loser: uuid.UUID, actor: str) -> dict:
    """OI-130 seam onto ``km.claims.attribute_merge.merge_attributes`` (OI-72's operation).

    Lazy-imported for the same two reasons as ``_merge_entities``: it keeps this module
    importable without the claims package's transitive deps, and it gives tests one
    monkeypatch point (``km.api.review._merge_attributes``).

    ``force=False`` deliberately: a ``value_type`` or ``canonical_unit`` mismatch RAISES
    rather than being folded silently. The producer's OI-172 screen already vetoes
    value_type mismatches, so reaching the guard here means the registry changed under the
    item — exactly the case a human must re-examine, not one an API default should override.
    The merge is audited (``attribute.merge``, actor = the human's user_id) and reversible
    (``km attributes unmerge --audit-id``) — invariant 3.
    """
    from km.claims.attribute_merge import merge_attributes

    return merge_attributes(conn, winner=winner, loser=loser, actor=actor, force=False)


# ---------------------------------------------------------------------------
# request bodies
# ---------------------------------------------------------------------------
class DecideBody(BaseModel):
    action: Literal["accept", "reject", "defer"]
    note: str | None = None
    # attribute_proposal accept may carry canonical overrides (Task 12 spec).
    canonical_name: str | None = None
    canonical_unit: str | None = None
    tolerance: dict | None = None
    # attribute_merge accept only (OI-130): invert the proposed merge direction. The
    # trigram discovery arm orders its pair by ``attribute_id``, so which name SURVIVES
    # is an accident of UUID order (``ref.direction == 'arbitrary_id_order'``); a reviewer
    # who wants the other name to be canonical accepts with ``swap_winner=true``. Default
    # false = take the ref's proposal, which is also the only behaviour reachable from the
    # batch route (extra=None there — and attribute_merge is barred from batch anyway).
    swap_winner: bool = False
    # A {new, old} document supersession on the CORPUS plane, accept only (K3 lane L6, PLAN-W11DEL AL-6.6): the two
    # counts of the stored version that goes, as the preview showed them (``replace.confirm_documents`` /
    # ``replace.confirm_passages``); the removal refuses when the store no longer holds them (A45.2). Required there.
    confirm_documents: int | None = None
    confirm_passages: int | None = None
    # OI-1260 (F-2): the preview's ``replace.confirm_digest`` (the id-set digest of what goes), OPTIONAL: an accept that
    # sends none is checked by the two counts alone, as before.
    confirm_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class BatchBody(BaseModel):
    item_ids: list[uuid.UUID]
    action: Literal["accept", "reject", "defer"]
    note: str | None = None


def _require_admin_or_page_diff_kind(user: UserCtx, kind: str | None) -> None:
    """M9 amendment (D-IMPL-66): a non-admin reviewer (``can_adjudicate``) may
    list ONLY ``kind=page_diff`` — the four claim-layer kinds (and the
    no-filter "every kind" default) stay admin-only, so delegating page_diff
    discovery never leaks entity_merge/attribute_proposal/entity_provisional/
    supersession visibility to a reviewer who only holds the page_diff grant.

    Scope ``mine`` (IMPLEMENTATION-PLAN section 9, "Who may decide"): the caller is the store's OWNER and lists
    every kind of his own store; the corpus roles govern the corpus only."""
    if user.role == "admin" or current_plane() == "personal":
        return
    if kind != "page_diff":
        raise HTTPException(
            status_code=403,
            detail="reviewers may list kind=page_diff only; the other review kinds"
            " (and the no-filter default) require the admin role",
        )


# ---------------------------------------------------------------------------
# GET /admin/review  (impact DESC)
# ---------------------------------------------------------------------------
@router.get("/admin/review")
def list_review(
    user: Annotated[UserCtx, Depends(require_scope_reviewer)],
    kind: str | None = None,
    status: str = "open",
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[dict]:
    if kind is not None and kind not in _LIST_REVIEW_KINDS:
        raise HTTPException(
            status_code=422,
            detail=f"unknown review kind {kind!r}; valid: {sorted(_LIST_REVIEW_KINDS)}",
        )
    _require_admin_or_page_diff_kind(user, kind)
    where = ["status = :status"]
    params: dict = {"status": status, "limit": limit, "offset": offset}
    if kind is not None:
        where.append("kind = CAST(:kind AS km.review_kind)")
        params["kind"] = kind
    sql = (
        "SELECT item_id, kind, ref, impact, status FROM km.review_items"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY impact DESC, item_id LIMIT :limit OFFSET :offset"
    )
    with request_engine().connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    return [
        {
            "item_id": str(r["item_id"]),
            "kind": r["kind"],
            "ref": r["ref"],
            "impact": r["impact"],
            "status": r["status"],
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# GET /admin/review/{item_id}/preview  (consequence summary per kind)
# ---------------------------------------------------------------------------
@router.get("/admin/review/{item_id}/preview")
def review_preview(
    item_id: uuid.UUID, user: Annotated[UserCtx, Depends(require_scope_admin)]
) -> dict:
    with request_engine().connect() as conn:
        item = _fetch_item(conn, item_id)
        return _build_preview(conn, item)


# ---------------------------------------------------------------------------
# Scope ``mine``: files of a document version the owner's confirmation deleted (CONTRACTS 3.3 "Versions").
# The rows go in the decide transaction; the FILES go after its commit, as for any delete. The effect runs
# deep inside that transaction, so it hands the delete results out through this request-local list.
# ---------------------------------------------------------------------------
_REMOVE_AFTER_COMMIT: ContextVar[list[pus_uploads.DeleteResult] | None] = ContextVar(
    "km_review_removals", default=None
)


@contextmanager
def _files_removed_after_commit() -> Iterator[None]:
    """Wrap ONE decide transaction: the files of the deletes queued inside it are removed only when the block
    exits cleanly (the transaction committed); on any exception nothing is removed."""
    pending: list[pus_uploads.DeleteResult] = []
    token = _REMOVE_AFTER_COMMIT.set(pending)
    try:
        yield
    finally:
        _REMOVE_AFTER_COMMIT.reset(token)
    if pending:
        from km.api import app as app_module

        pus_uploads.remove_deleted_files(
            pending, pus_scope.personal_root(app_module.load_config().toml)
        )


# ---------------------------------------------------------------------------
# POST /admin/review/{item_id}/decide
# ---------------------------------------------------------------------------
@router.post("/admin/review/{item_id}/decide")
def decide_review(
    item_id: uuid.UUID, body: DecideBody, user: Annotated[UserCtx, Depends(require_scope_admin)]
) -> dict:
    # K3 lane L6 (AL-6.6): a {new, old} document supersession on the corpus plane is a DIRECTED VERSION. Its accept is
    # one call into km.removal.versions (a replace), which decides the item itself in its own transaction; a reject of
    # a HELD version would close the only item that waits for it, so it is refused. Read once, unlocked: the
    # direction re-reads and locks what it acts on, and a reject that falls through re-reads under FOR UPDATE.
    with request_engine().connect() as peek:
        seen = _fetch_item(peek, item_id)
    version = _corpus_version(seen)
    if version is not None and body.action == "accept":
        _require_open(seen)
        return _accept_version(item_id, version, body, actor=user.user_id)
    if version is not None and body.action == "reject" and _version_held(version[0]):
        raise HTTPException(
            status_code=409,
            detail="this newer version is HELD: rejecting its item would leave it waiting with no item. Direct it"
            " instead: keep it beside the stored version, or discard it (the documents' direction route)",
        )
    with (
        _files_removed_after_commit(),
        request_engine().begin() as conn,  # mutation + audit: ONE transaction
    ):
        item = _fetch_item(conn, item_id, lock=True)
        _reject_generic_page_diff(item)  # Finding 3: page_diff only via publish/keep
        _require_open(item)
        standing = apply_one_decision(conn, item, body, actor=user.user_id)
        audit(
            conn,
            actor=user.user_id,
            action="review.decide",
            ref={
                "item_id": str(item_id),
                "kind": item["kind"],
                "action": body.action,
                "note": body.note,
            },
        )
    return {
        "item_id": str(item_id),
        "kind": item["kind"],
        "action": body.action,
        "status": "open" if body.action == "defer" else "decided",
        # D-2799: only where a record of 'these two are different' still stands after his accept
        **({"standing_records": standing} if standing else {}),
    }


# ---------------------------------------------------------------------------
# POST /admin/review/batch  (per-item txn; partial-failure report)
# ---------------------------------------------------------------------------
@router.post("/admin/review/batch")
def decide_batch(body: BatchBody, user: Annotated[UserCtx, Depends(require_scope_admin)]) -> dict:
    decided: list[str] = []
    failed: list[dict] = []
    for item_id in body.item_ids:
        standing: list[dict] = []  # D-2799: the records an accept of this item was sent back for
        try:
            with _files_removed_after_commit(), request_engine().begin() as conn:
                item = _fetch_item(conn, item_id, lock=True)
                _reject_generic_page_diff(item)  # Finding 3: page_diff only via publish/keep
                _reject_batched_attribute_merge(item)  # OI-130: per-pair preview is the point
                _reject_batched_version(item)  # AL-6.6 / CD-10: a directed version is decided alone
                _require_open(item)
                _reject_batched_accept_under_a_record(conn, item, body.action, standing)  # S-6
                _apply_effect(conn, item, body.action, actor=user.user_id, by="person", extra=None)
                _finalize(conn, item, body.action, body.note, actor=user.user_id)
                audit(
                    conn,
                    actor=user.user_id,
                    action="review.batch",
                    ref={
                        "item_id": str(item_id),
                        "kind": item["kind"],
                        "action": body.action,
                        "note": body.note,
                    },
                )
            decided.append(str(item_id))
        except HTTPException as exc:  # noqa: PERF203 - per-item isolation is the contract
            told = {"standing_records": standing} if standing else {}
            failed.append({"item_id": str(item_id), "error": exc.detail, **told})
        except Exception as exc:
            failed.append({"item_id": str(item_id), "error": str(exc)})
    return {"decided": decided, "failed": failed}


# ---------------------------------------------------------------------------
# page_diff actions (M4): publish-new-revision / keep-prior — reviewer-grantable
# (role='admin' OR can_adjudicate) per the M9 amendment, D-IMPL-66; supersedes
# D-IMPL-60's admin-only fence for this surface.
# ---------------------------------------------------------------------------
def _require_page_diff(item: dict) -> dict:
    if item["kind"] != "page_diff":
        raise HTTPException(
            status_code=422,
            detail=f"item {item['item_id']} is kind {item['kind']!r}, not page_diff",
        )
    return item["ref"]


def _synth_cfg() -> dict:
    """The ``[synth]`` block, resolved at call time through ``km.api.app`` so test
    monkeypatches of ``load_config`` apply (same seam as ``km.api.deps.request_engine``
    and ``km.api.ask._load_config``). ``page_embed_max_chars`` is NOT seeded into
    ``km.config``, so the toml value is the effective one."""
    from km.api import app as app_module

    return app_module.load_config().toml.get("synth", {})


def _reject_generic_page_diff(item: dict) -> None:
    """Finding 3 (kind guard): a ``page_diff`` item must NEVER be finalized by the
    generic decide/batch path. The generic ``_finalize`` would flip it to
    ``status='decided'`` with NO page write — orphaning its ``diff_flagged``
    revision (``current_rev`` never bumped, flag never cleared) and permanently
    consuming the item. Direct the caller to the dedicated routes instead."""
    if item["kind"] == "page_diff":
        raise HTTPException(
            status_code=409,
            detail="page_diff items are actioned only via the dedicated"
            " POST /review/{item_id}/publish (bump to the flagged revision) or"
            " /review/{item_id}/keep (keep prior) routes, not the generic decide path",
        )


def _reject_batched_attribute_merge(item: dict) -> None:
    """OI-130 (page_diff precedent, ``_reject_generic_page_diff``): an ``attribute_merge``
    item is decided ONE AT A TIME through ``/decide``, never through ``/batch``.

    Two reasons, both structural rather than stylistic. (1) The per-pair PREVIEW is the
    point: the OI-172 screen puts false merges at the TOP of the similarity ranking (a
    digit-swap pair scores 1.000), so "accept everything above the fold" is precisely the
    false-merge mode invariant 4 exists to prevent — and a batch route offers no place to
    see the two names side by side. (2) Batch passes ``extra=None``, so ``swap_winner`` is
    unreachable, and the trigram arm's winner side is ``attribute_id``-ordered, i.e.
    arbitrary — a batch accept would silently make an accident canonical. Unlike page_diff,
    the SINGLE decide path is fully supported; only the batch route is barred."""
    if item["kind"] == "attribute_merge":
        raise HTTPException(
            status_code=409,
            detail="attribute_merge items are decided one at a time via"
            " POST /admin/review/{item_id}/decide (the side-by-side preview and the"
            " swap_winner direction choice are the point), not through the batch route",
        )


def _reject_batched_accept_under_a_record(
    conn, item: dict, action: str, standing: list[dict]
) -> None:
    """OI-1278 (FRAGMENT-P-ANCHOR r1.1 S-6, K-9): a BATCH accept is no decision about each pair, and a person's own merge lifts
    his record of the two: so an accept of two rows that a person keeps apart is not done here, and the item stays open for
    a decision of its own. Asked in the item's transaction, under both rows' locks (the merge takes them again at no cost).
    ``standing`` is given what the item's answer says of each such record: its id, its effect and the command that lifts it
    (D-2799). No statement while [graph].enabled is off or on a personal store."""
    ref = item.get("ref") or {}
    left, right = ref.get("left_entity_id"), ref.get("right_entity_id")
    if item["kind"] != "entity_merge" or action != "accept" or not left or not right:
        return
    if str(left) != str(right) and (
        kept := _person_keeps_apart(conn, uuid.UUID(str(left)), uuid.UUID(str(right)))
    ):
        from km.graph.link.distinct import kept_apart_notes

        standing.extend(kept_apart_notes(kept))
        raise HTTPException(
            status_code=409,
            detail="a person has said that these two are different: decide it one at a time via"
            " POST /admin/review/{item_id}/decide, not through the batch route."
            + "".join(f" {n['message']}" for n in standing),
        )


def _corpus_version(item: dict) -> tuple[uuid.UUID, uuid.UUID] | None:
    """``(new, old)`` of a {new, old} DOCUMENT supersession item on the CORPUS plane (intake's "newer version of"
    item, W11-DEL A46.2), else None. A personal store's own item keeps its path (``_delete_superseded_version``)."""
    ref = item.get("ref") or {}
    if (
        item.get("kind") != "supersession"
        or current_plane() == "personal"
        or not ref.get("new")
        or not ref.get("old")
        or ref.get("winner_claim_id")
    ):
        return None
    try:
        return uuid.UUID(str(ref["new"])), uuid.UUID(str(ref["old"]))
    except ValueError:
        raise HTTPException(status_code=422, detail="supersession names no document") from None


def _version_held(doc_id: uuid.UUID) -> bool:
    from km.ingest.intake import HELD_META_KEY

    with request_engine().connect() as conn:
        return (
            conn.execute(
                text("SELECT 1 FROM km.documents WHERE doc_id = :d AND meta ? :k"),
                {"d": doc_id, "k": HELD_META_KEY},
            ).first()
            is not None
        )


def _removal_roots():
    """The file roots the removal core runs with: None = the km.toml [paths] of production (the core refuses them off
    production, D-2213). A test points it at its own roots."""
    return None


#: What the route answers for each direction outcome other than DONE (km.removal.versions.DirectionOutcome).
_VERSION_REFUSALS: dict[str, tuple[int, str]] = {
    "not_waiting": (409, "this version no longer waits: it was directed or removed meanwhile"),
    "stale": (409, "the stored version is no longer the one the item names: read the item again"),
    "not_possible": (409, "this version cannot be directed so"),
    "lock_timeout": (503, "the stored version could not be locked in time: try again"),
}


def _accept_version(
    item_id: uuid.UUID, version: tuple[uuid.UUID, uuid.UUID], body: DecideBody, *, actor: str
) -> dict:
    """AL-6.6 (W11-DEL A46.2, CD-10): accepting a corpus {new, old} item REPLACES the stored version through
    km.removal.versions.direct_version: the old version is removed by the removal core and the newer one enters the
    pipeline, in ONE transaction of its own (with the file step after its commit), which also decides the item. Called
    OUTSIDE any transaction of this route; nothing here writes the item. Success, not 422."""
    from km.api import app as app_module
    from km.removal.preview import Confirmation
    from km.removal.versions import Direction, DirectionOutcome, direct_version

    if body.confirm_documents is None or body.confirm_passages is None:
        raise HTTPException(
            status_code=422,
            detail="accepting a newer version removes the stored one: confirm its counts"
            " (confirm_documents, confirm_passages, as GET /admin/review/{item_id}/preview shows them)",
        )
    new, old = version
    try:
        result = direct_version(
            request_engine(),
            new,
            Direction.REPLACE,
            actor=actor,
            toml=app_module.load_config().toml,
            seen_old=old,
            roots=_removal_roots(),
            confirm=Confirmation(
                documents=body.confirm_documents,
                passages=body.confirm_passages,
                digest=body.confirm_digest,
            ),
        )
    except (
        ValueError
    ) as exc:  # the actor is not a person, or the plane is not the corpus: fixed texts, no data
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if result.outcome is DirectionOutcome.DONE:
        return {
            "item_id": str(item_id),
            "kind": "supersession",
            "action": "accept",
            "status": "decided",
            "direction": "replace",
            "new": str(new),
            "old": str(old),
            "audit_id": result.audit_id,
        }
    if result.outcome is DirectionOutcome.REMOVAL_REFUSED:
        removal = result.removal
        why = (
            removal.refused.value
            if removal is not None and removal.refused is not None
            else next(
                (
                    d.outcome.value
                    for d in (removal.documents if removal else ())
                    if d.doc_id == old
                ),
                "refused",
            )
        )
        raise HTTPException(
            status_code=409, detail=f"the removal of the stored version was refused: {why}"
        )
    code, detail = _VERSION_REFUSALS[result.outcome.value]
    raise HTTPException(status_code=code, detail=detail)


def _reject_batched_version(item: dict) -> None:
    """AL-6.6 / CD-10: a corpus {new, old} item is decided one at a time (its accept removes a document, behind the
    counts its preview shows): never through the batch route."""
    if _corpus_version(item) is not None:
        raise HTTPException(
            status_code=409,
            detail="a newer version of a stored document is decided one at a time via"
            " POST /admin/review/{item_id}/decide (its accept removes the stored version), not through the batch route",
        )


@router.post("/review/{item_id}/publish")
def publish_page_diff(
    item_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_scope_reviewer)],
    llm: Annotated[LLMClient, Depends(request_llm)],
) -> dict:
    """Accept the flagged revision: bump ``pages.current_rev`` to it, clear its
    ``diff_flagged`` flag, and refresh ``pages.embedding`` to match (OI-27c). Only a
    ``diff_gate`` page_diff has a persisted revision to publish — a ``lint`` page_diff
    produced NO revision (an un-cited page is never committed, NFR-5), so publishing
    one is 422 (keep prior instead).

    OI-27c (Global constraint 6, "models outside the txn"): the plan's original fix —
    enqueue a regen refresh after publish — is a NO-OP here. The flagged revision IS
    the latest revision for its claim-set hash, so ``commit_regen``'s idempotency check
    (``latest_hash == draft.new_hash``, synth/revision.py) skips immediately, and
    ``pages.embedding`` stays at the stale PRE-diff-gate vector forever. The correct
    fix embeds the flagged revision's OWN markdown directly: read it and embed it via
    the phase-resolved text endpoint (``km-embed-text-{ingestion|retrieval}``, resolved
    by the client from the system phase — no model arg) BEFORE opening the write
    transaction (no model call inside a DB txn — avoids long-held locks on
    ``review_items``/``pages``), then in the ONE write
    txn re-check the existing forward-only ``current_rev`` guard and, on success, bump
    ``current_rev`` AND set ``embedding`` in the same atomic UPDATE.
    """
    # --- pre-txn: locate the flagged revision's markdown (soft, unlocked read — the
    # write txn below re-validates authoritatively under FOR UPDATE) and embed it.
    with request_engine().connect() as conn:
        item = _fetch_item(conn, item_id)
        _require_open(item)
        ref = _require_page_diff(item)
        page_id = ref.get("page_id")
        claim_set_hash = ref.get("claim_set_hash")
        rev = conn.execute(
            text(
                "SELECT max(rev) FROM km.page_revisions"
                " WHERE page_id = :p AND claim_set_hash = :h AND diff_flagged"
            ),
            {"p": page_id, "h": claim_set_hash},
        ).scalar_one_or_none()
        if rev is None:
            basis = ref.get("basis")
            raise HTTPException(
                status_code=422,
                detail=f"no publishable revision for this page_diff (basis={basis!r}: only a"
                " diff_gate basis persists a flagged revision — a lint failure and an"
                " overview_degraded overflow both file none. Keep prior; regen re-runs on"
                " its own once the underlying cause is fixed)",
            )
        markdown = conn.execute(
            text("SELECT markdown FROM km.page_revisions WHERE page_id = :p AND rev = :r"),
            {"p": page_id, "r": rev},
        ).scalar_one()
        # K3 lane L6 (AL-6.5): before the embed is paid for; checked again under the lock below
        _refuse_unresolvable(conn, page_id, rev)
    # BOUNDED embed input (retune brief §8 row 2 / §9B item 24). Embedding the full page
    # markdown here was an unhandled hard 400 waiting to happen — 10 live page_revisions
    # already exceed the 8,192-token embed window and the largest is 120,587 chars =
    # 54,107 tokens (6.6x) — AND a vector-comparability bug: commit_regen
    # (km.synth.revision) writes pages.embedding from markdown truncated to
    # [synth].page_embed_max_chars, so the same page got a DIFFERENT vector depending on
    # which path published it, with both landing in pages_embedding_hnsw. Call the regen
    # path's own helper (leading markdown = the most retrieval-salient, plus its
    # EmbedInputTooLong shrink-retry backstop) so the two paths are identical by
    # construction rather than by convention.
    embedding = _embed_page_markdown(llm, markdown, _synth_cfg())

    with request_engine().begin() as conn:  # page write + decide + audit: ONE txn
        # K3 lane L6 (AL-6.5): an ENTITY page's M31 lock FIRST (the order commit_regen and the removal core take: the
        # subject's lock, then the rows), so that a removal cannot delete a row the revision cites between the check
        # below and the publish. The ref is immutable once filed, so the pre-transaction read names the subject.
        if ref.get("kind") == "entity" and ref.get("entity_id"):
            conn.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:t))"), {"t": str(ref["entity_id"])}
            )
        item = _fetch_item(conn, item_id, lock=True)
        _require_open(item)
        ref = _require_page_diff(item)
        # page_id/claim_set_hash/rev identify the SAME flagged revision as the pre-txn
        # read above (a review_item's ref is immutable once filed) — no need to
        # recompute them here; only the monotonic current_rev guard (Finding 5) is
        # re-checked, exactly as before OI-27c.
        # K3 lane L6 (AL-6.5): the revision must cite no row that no longer resolves (the lock above).
        _refuse_unresolvable(conn, page_id, rev)
        conn.execute(
            text(
                "UPDATE km.page_revisions SET diff_flagged = false WHERE page_id = :p AND rev = :r"
            ),
            {"p": page_id, "r": rev},
        )
        # Finding 5 (monotonicity): only publish FORWARD, ATOMICALLY. A check-then-act
        # guard (SELECT current_rev; compare; UPDATE) races commit_regen (synth/revision.py):
        # a newer revision can auto-publish and bump current_rev BETWEEN our read and our
        # write, after which we would roll the page back to this older flagged rev and serve
        # stale content/embedding. commit_regen serializes on the M31 per-entity advisory
        # lock, but a page_diff ``ref`` carries no lock entity for topic pages (entity_id is
        # None), so we cannot re-derive that key here. Instead fold the guard into the
        # UPDATE's WHERE clause: the row lock on the pages row serializes us against
        # commit_regen's own ``UPDATE km.pages SET current_rev``, and we advance current_rev
        # (+ embedding, OI-27c) only when this rev is not older than the currently-published
        # one — else 409, and neither current_rev nor embedding is touched.
        # OI-245 retire fence (S54): a RETIRED page — current_rev = 0 WITH revisions, the
        # shape retire_page/_RETIRE_PAGE_SQL leaves and prepare_regen keys on — must not be
        # resurrectable here. The monotonic guard alone passes trivially at 0, and the
        # flagged revision may name exactly the content (e.g. a quarantined document's
        # claims) the retirement excluded (FR-I12). Folded into the same atomic WHERE so the
        # check cannot race commit_regen; the correct path back is a regen (it republishes a
        # retired page — revision.py's OI-197 guards), after which this item is decidable.
        bumped = conn.execute(
            text(
                "UPDATE km.pages SET current_rev = :r, embedding = CAST(:emb AS vector)"
                " WHERE page_id = :p AND current_rev <= :r"
                " AND NOT (current_rev = 0 AND EXISTS ("
                "   SELECT 1 FROM km.page_revisions pr WHERE pr.page_id = :p))"
            ),
            {"p": page_id, "r": rev, "emb": vector_literal(list(embedding))},
        ).rowcount
        if bumped == 0:
            current_rev = conn.execute(
                text("SELECT current_rev FROM km.pages WHERE page_id = :p"),
                {"p": page_id},
            ).scalar_one_or_none()
            if current_rev == 0:
                raise HTTPException(
                    status_code=409,
                    detail=f"page is retired: flagged revision {rev} belongs to a page whose"
                    " projection was retired (current_rev = 0 — no citable content, e.g."
                    " its sources were quarantined). Publishing it would resurrect excluded"
                    " content. Re-enqueue a regen instead; a republish makes this item"
                    " decidable again.",
                )
            raise HTTPException(
                status_code=409,
                detail=f"stale page_diff: flagged revision {rev} is older than the page's"
                f" current published revision {current_rev} — a newer revision already"
                " became current, so publishing this one would roll the page backward"
                " (keep prior instead)",
            )
        _finalize(conn, item, "publish", None, actor=user.user_id)
        audit(
            conn,
            actor=user.user_id,
            action="page_diff.publish",
            ref={"item_id": str(item_id), "page_id": str(page_id), "rev": rev},
        )
    return {"item_id": str(item_id), "action": "publish", "page_id": str(page_id), "rev": rev}


def _refuse_unresolvable(conn, page_id, rev: int) -> None:
    """AL-6.5 (W11-DEL 2.3; DESIGN-KG 1.9 THE PAGE LINE): a person's publish never makes a revision current that cites
    a fact, cluster or relation that is gone, a hidden fact or a row of a document that is no longer live
    (km.synth.citations). 409 with the counts by kind (no id, no text); a regeneration is the way back."""
    bad = unresolvable(conn, revision_citations(conn, page_id, rev))
    if bad:
        counts = ", ".join(f"{k} {n}" for k, n in sorted(bad.counts().items()))
        raise HTTPException(
            status_code=409,
            detail=f"flagged revision {rev} cites rows that no longer resolve ({counts}): publishing it would show"
            " citations of removed, hidden or withdrawn rows (INV.01). Re-enqueue a regen instead.",
        )


@router.post("/review/{item_id}/keep")
def keep_page_diff(
    item_id: uuid.UUID, user: Annotated[UserCtx, Depends(require_scope_reviewer)]
) -> dict:
    """Keep the prior current revision: close the page_diff, no page write."""
    with request_engine().begin() as conn:
        item = _fetch_item(conn, item_id, lock=True)
        _require_open(item)
        ref = _require_page_diff(item)
        _finalize(conn, item, "keep", None, actor=user.user_id)
        audit(
            conn,
            actor=user.user_id,
            action="page_diff.keep",
            ref={"item_id": str(item_id), "page_id": ref.get("page_id")},
        )
    return {"item_id": str(item_id), "action": "keep", "status": "decided"}


# ---------------------------------------------------------------------------
# GET /admin/tensions  (read-only; reviewer)
# ---------------------------------------------------------------------------
@router.get("/admin/tensions")
def list_tensions(
    user: Annotated[UserCtx, Depends(require_scope_reviewer)],
    ttype: str | None = None,
    status: str | None = None,
    visibility: str | None = None,
    min_impact: float | None = None,
    machine: bool = False,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[dict]:
    # Wave 6a A2b: visibility/min_impact filters added (Fixed interfaces). Scope note:
    # A2b's task "Owns" list named tensions.py as the home for "list filters", but the
    # actual GET /admin/tensions route has always lived here in review.py (Wave 4 Task
    # 12) — moving/duplicating it into tensions.py would either collide with this path
    # (FastAPI first-match routing) or fork the endpoint into two implementations.
    # Implemented AS PINNED against the API contract (Fixed interfaces' path), not the
    # file attribution, which appears to be a plan error; flagged in the task report
    # (Global constraint 13: "implement AS PINNED and raise the concern").
    if ttype is not None and ttype not in _TENSION_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"unknown tension type {ttype!r}; valid: {sorted(_TENSION_TYPES)}",
        )
    if status is not None and status not in _TENSION_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"unknown tension status {status!r}; valid: {sorted(_TENSION_STATUSES)}",
        )
    if visibility is not None and visibility not in _TENSION_VISIBILITIES:
        raise HTTPException(
            status_code=422,
            detail=(
                f"unknown tension visibility {visibility!r}; valid: {sorted(_TENSION_VISIBILITIES)}"
            ),
        )
    where: list[str] = []
    params: dict = {"limit": limit, "offset": offset}
    if ttype is not None:
        where.append("ttype = CAST(:ttype AS km.tension_type)")
        params["ttype"] = ttype
    if status is not None:
        where.append("status = CAST(:status AS km.tension_status)")
        params["status"] = status
        if status == "open" and not machine:
            # K3 lane L5: open WORK. What the machine settled, or retracted, waits on no one (DESIGN-KG 1.8.2)
            where.append("machine_state IS NULL AND retracted_at IS NULL")
    if visibility is not None:
        where.append("visibility = :visibility")
        params["visibility"] = visibility
    if min_impact is not None:
        where.append("impact >= :min_impact")
        params["min_impact"] = min_impact
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    sql = (
        "SELECT tension_id, ttype, status, dismissed_spurious, visibility, impact,"
        " entity_ids, engine_rationale, needs_reeval, created_at, machine_state, machine_class, retracted_at"
        f" FROM km.tensions {clause}"
        " ORDER BY impact DESC, tension_id LIMIT :limit OFFSET :offset"
    )
    with request_engine().connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    return [_tension_row(r) for r in rows]


@router.get("/admin/tensions/{tension_id}")
def tension_detail(
    tension_id: uuid.UUID, user: Annotated[UserCtx, Depends(require_scope_reviewer)]
) -> dict:
    with request_engine().connect() as conn:
        row = (
            conn.execute(
                text(
                    "SELECT tension_id, ttype, status, dismissed_spurious, visibility, impact,"
                    " entity_ids, engine_rationale, needs_reeval, created_at, machine_state, machine_class,"
                    " retracted_at, pole_claims"
                    " FROM km.tensions WHERE tension_id = :t"
                ),
                {"t": tension_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise HTTPException(status_code=404, detail=f"unknown tension {tension_id}")
        detail = _tension_row(row)
        detail["poles"] = _claim_poles(conn, list(row["pole_claims"]))
    return detail


# ---------------------------------------------------------------------------
# helpers — item fetch / lifecycle
# ---------------------------------------------------------------------------
def _fetch_item(conn, item_id: uuid.UUID, *, lock: bool = False) -> dict:
    # ``lock`` (decide/batch paths only) takes a row-level FOR UPDATE so two
    # concurrent decides serialize: the second blocks, then re-reads status =
    # 'decided' and _require_open raises 409 — closing the double-decide race
    # (a plain SELECT lets both pass _require_open and both apply side effects).
    sql = "SELECT item_id, kind, ref, impact, status FROM km.review_items WHERE item_id = :i"
    if lock:
        sql += " FOR UPDATE"
    row = conn.execute(text(sql), {"i": item_id}).mappings().one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=f"unknown review item {item_id}")
    return dict(row)


def _require_open(item: dict) -> None:
    if item["status"] != "open":
        raise HTTPException(status_code=409, detail=f"review item already {item['status']}")


#: The two terminal statuses a review item may be closed into. ``decided`` is a JUDGMENT —
#: a human (or, historically, v1's machine tool) looked at this item. ``auto_resolved`` is
#: the shape the system's own closes already use (``km.synth.review_hygiene``:
#: ``system:regen`` / ``system:review-hygiene`` / ``system:oi-stale-close``), and it is what
#: Package 4's machine plane writes so a system close is never mistakable for a human one
#: and Package 2d's refile predicate (``decided_by LIKE 'system:%'``) can find it again.
_CLOSE_STATUSES = frozenset({"decided", "auto_resolved"})


def _finalize(
    conn,
    item: dict,
    action: str,
    note: str | None,
    *,
    actor: str,
    close_status: str = "decided",
    decision_extra: dict | None = None,
) -> None:
    """Close (or defer) one review item. The ONE writer of ``review_items`` lifecycle state.

    ``close_status`` / ``decision_extra`` exist for the machine-adjudication plane
    (session-39 Package 4 §6.1) and both DEFAULT to the human behaviour, so all four human
    call sites are byte-identical without passing anything — pinned by
    ``tests/integration/test_review_finalize_machine_close.py``. The alternative was a
    second, parallel raw-SQL writer for machine closes, which is how two code paths end up
    disagreeing about what "closed" means.

    ``decision_extra`` merges into the decision jsonb (never overwriting ``action``/``note``),
    giving the machine close the same self-describing shape ``review_hygiene`` writes.
    """
    if close_status not in _CLOSE_STATUSES:
        raise ValueError(
            f"close_status must be one of {sorted(_CLOSE_STATUSES)} (got {close_status!r})"
        )
    payload: dict = {"action": action, "note": note}
    if decision_extra:
        payload = {**decision_extra, **payload}
    # ``default=str`` only ever fires on ``decision_extra`` values (a machine caller may
    # carry a datetime); the human payload is two strings and serializes as it always did.
    decision = json.dumps(payload, default=str)
    if action == "defer":
        # Stays open (skips to the back by impact untouched); records the note.
        conn.execute(
            text("UPDATE km.review_items SET decision = CAST(:d AS jsonb) WHERE item_id = :i"),
            {"d": decision, "i": item["item_id"]},
        )
    else:
        conn.execute(
            text(
                "UPDATE km.review_items SET status = :st, decided_by = :by,"
                " decided_at = now(), decision = CAST(:d AS jsonb) WHERE item_id = :i"
            ),
            {"st": close_status, "by": actor, "d": decision, "i": item["item_id"]},
        )


# ---------------------------------------------------------------------------
# helpers — per-kind decide effects
# ---------------------------------------------------------------------------
def apply_one_decision(conn, item: dict, body: DecideBody, *, actor: str) -> list[dict]:
    """THE EFFECT OF ONE DECISION OF A PERSON about ONE open item, in the caller's transaction (its audit row is the caller's):
    the single decide route and the owner's gold sitting (eval/tools/adjudication_gold_sit.py) both come here, so that a
    reject says the same thing at either (OI-1278). The batch route and every machine close do not. Returns what he is to be
    told once it is committed: the records of 'these two are different' that stand after his accept (D-2799; else [])."""
    standing = _apply_effect(conn, item, body.action, actor=actor, by="person", extra=body)
    if item["kind"] == "entity_merge" and body.action == "reject":
        _record_rejected_merge(conn, item, actor=actor)
    _finalize(conn, item, body.action, body.note, actor=actor)
    return standing


def _apply_effect(
    conn, item: dict, action: str, *, actor: str, by: str, extra: DecideBody | None
) -> list[dict]:
    """The item's effect; what a person is to be told of his own merge (``_effect_entity_merge``), else []."""
    if action == "defer":
        return []  # no state change beyond the deferred note
    kind = item["kind"]
    ref = item["ref"]
    nonce = item["item_id"].hex if isinstance(item["item_id"], uuid.UUID) else str(item["item_id"])
    if kind == "entity_provisional":
        _effect_entity_provisional(conn, ref, action)
    elif kind == "entity_merge":
        return _effect_entity_merge(conn, ref, action, actor=actor, by=by)
    elif kind == "attribute_merge":
        _effect_attribute_merge(conn, ref, action, actor=actor, extra=extra)
    elif kind == "attribute_proposal":
        _effect_attribute_proposal(conn, ref, action, extra=extra, nonce=nonce)
    elif kind == "supersession":
        _effect_supersession(conn, ref, action, nonce=nonce, actor=actor)
    # page_diff (out of scope this wave) falls through — item is just finalized.
    return []


def _effect_entity_provisional(conn, ref: dict, action: str) -> None:
    if action == "accept":
        conn.execute(
            text(
                "UPDATE km.entities SET status = 'active'"
                " WHERE entity_id = :e AND status = 'provisional'"
            ),
            {"e": ref["entity_id"]},
        )
    # reject: entity stays provisional, claims untouched (bindings stand).


def _effect_entity_merge(conn, ref: dict, action: str, *, actor: str, by: str) -> list[dict]:
    if action != "accept":
        return []  # reject: closed, no merge
    from km.graph.link.distinct import standing_notes

    merged = _merge_entities(
        conn,
        winner=uuid.UUID(str(ref["left_entity_id"])),
        loser=uuid.UUID(str(ref["right_entity_id"])),
        actor=actor,
        by=by,
    )
    return standing_notes(merged)


def _record_rejected_merge(conn, item: dict, *, actor: str) -> None:
    """OI-1278 (FRAGMENT-P-ANCHOR r1.1 S-6): ONE reject of an entity_merge item by a person is his decision that the two
    differ: his record is written in the decide transaction, and the machine joins them no more. Called by
    :func:`apply_one_decision` alone: closing a queue (the batch route) is no decision about each pair, and a machine's close
    never comes here.
    Nothing, and no statement, while [graph].enabled is off or on a personal store."""
    from km.api import app as app_module  # load_config seam (same as _merge_entities)
    from km.common.db import on_corpus_plane
    from km.graph.contract.levers import graph_levers
    from km.graph.link.distinct import record_rejected_pair

    toml = app_module.load_config().toml
    ref = item["ref"] or {}
    record_rejected_pair(
        conn,
        ref.get("left_entity_id"),
        ref.get("right_entity_id"),
        item_id=item["item_id"],
        actor=actor,
        graph=graph_levers(toml) if on_corpus_plane() else None,
    )


def _effect_attribute_merge(
    conn, ref: dict, action: str, *, actor: str, extra: DecideBody | None
) -> None:
    """OI-130: accept folds the loser attribute into the winner; reject closes the item.

    ``swap_winner`` inverts the ref's PROPOSED direction (see ``DecideBody``); the merge
    itself runs in this request's single transaction with the decide + audit rows, and
    ``merge_attributes`` writes its own reversal record (``attribute.merge``) under the
    human's user_id.

    A ``ValueError`` from ``merge_attributes`` (self-merge, missing attribute, a loser that
    is no longer ``canonical``/``proposed`` — e.g. already merged by an earlier decision or
    by the CLI — a value_type/unit mismatch, or the affected-entity ceiling) surfaces as a
    409 with the guard's own text rather than a 500: the item stays OPEN and the reviewer
    reads why. Rejecting is always available."""
    if action != "accept":
        return  # reject: item closed, registry untouched
    winner = uuid.UUID(str(ref["winner_attribute_id"]))
    loser = uuid.UUID(str(ref["loser_attribute_id"]))
    if extra is not None and extra.swap_winner:
        winner, loser = loser, winner
    try:
        _merge_attributes(conn, winner=winner, loser=loser, actor=actor)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=f"attribute merge refused: {exc}") from exc


def _effect_attribute_proposal(
    conn, ref: dict, action: str, *, extra: DecideBody | None, nonce: str
) -> None:
    attribute_id = ref["attribute_id"]
    if action == "reject":
        # Design §5.2 suppression list.
        conn.execute(
            text("UPDATE km.attributes SET status = 'suppressed' WHERE attribute_id = :a"),
            {"a": attribute_id},
        )
        return
    # accept -> canonical (+ optional canonical overrides).
    sets = ["status = 'canonical'"]
    params: dict = {"a": attribute_id}
    tolerance_changed = False
    if extra is not None:
        if extra.canonical_name is not None:
            sets.append("canonical_name = :cn")
            params["cn"] = extra.canonical_name
        if extra.canonical_unit is not None:
            sets.append("canonical_unit = :cu")
            params["cu"] = extra.canonical_unit
        if extra.tolerance is not None:
            sets.append("tolerance = CAST(:tol AS jsonb)")
            params["tol"] = json.dumps(extra.tolerance)
            tolerance_changed = True
    conn.execute(
        text(f"UPDATE km.attributes SET {', '.join(sets)} WHERE attribute_id = :a"), params
    )
    # Requeue contradict for entities that already carry claims on this attribute
    # (sorted payload + rerun nonce so the enqueue is non-duplicate; M1).
    entity_ids = sorted(
        str(r[0])
        for r in conn.execute(
            # superseded_by IS NULL: contradiction ignores superseded claims anyway.
            # NOTE (W4-10): claims_contradiction_idx leads on entity_id, so an
            # attribute-only probe still seq-scans — the pre-Wave-6b index migration
            # (OI-22) adds claims(attribute_id) WHERE superseded_by IS NULL.
            text(
                "SELECT DISTINCT entity_id FROM km.claims"
                " WHERE attribute_id = :a AND superseded_by IS NULL"
            ),
            {"a": attribute_id},
        )
    )
    if entity_ids:
        # Batched fan-out (OI-32): a common attribute (≥~59 entities) would overflow the
        # jobs_dedupe_uniq btree tuple and roll back this accept transaction. ≤cap → 1 job.
        enqueue_contradict_for_entities(conn, entity_ids, nonce=nonce)
    # A tolerance change re-buckets every existing cluster norm_key for the attr;
    # enqueue an attribute-scoped cluster repair (Task 10 handler; rerun nonce).
    if tolerance_changed:
        enqueue(
            conn,
            "cluster",
            doc_id=None,
            payload={"attribute_id": str(attribute_id), "rerun": nonce},
        )


def _effect_supersession(conn, ref: dict, action: str, *, nonce: str, actor: str) -> None:
    if action != "accept":
        return  # reject: closed
    if (
        current_plane() == "personal"
        and ref.get("old")
        and ref.get("new")
        and not ref.get("winner_claim_id")
    ):
        # Scope ``mine``, a DOCUMENT supersession (intake's "new version of" item, ref {new, old}): the owner
        # confirms that one document supersedes another, and the old version is HARD-DELETED in this transaction
        # (CONTRACTS 3.3 "Versions"; IMPLEMENTATION-PLAN section 9): a personal store keeps one version of a file
        # and never holds a row with status ``superseded``. The delete is lane E-DEL's function.
        _delete_superseded_version(conn, ref, actor=actor)
        return
    basis = ref.get("basis")
    if basis == "doc_version" and not ref.get("winner_claim_id"):
        _apply_doc_version(conn, ref)
    else:
        winner = ref.get("winner_claim_id")
        loser = ref.get("loser_claim_id")
        if not winner or not loser:
            # e.g. reextract_orphan (no winner): nothing to point at — the human
            # must reject/acknowledge it, not accept. Fail loudly.
            raise HTTPException(
                status_code=422,
                detail="supersession has no winner/loser claim to apply (reject to acknowledge)",
            )
        # M31 (Global constraint 8): lock the entity before writing claims.
        _lock_entities(conn, [ref.get("entity_id")])
        # THE only writer of claims.superseded_by (invariant 3). W4-8 (wave gate):
        # only while still NULL — a second accept must not silently clobber an
        # earlier human decision (mirrors apply_relinks / _apply_doc_version).
        done = conn.execute(
            text(
                "UPDATE km.claims SET superseded_by = :w"
                " WHERE claim_id = :l AND superseded_by IS NULL"
            ),
            {"w": winner, "l": loser},
        ).rowcount
        if done == 0:
            raise HTTPException(
                status_code=409,
                detail="loser claim already superseded (or missing) — earlier decision stands",
            )
    entity_id = ref.get("entity_id")
    if entity_id:
        enqueue(
            conn,
            "contradict",
            doc_id=None,
            payload={"entity_ids": [str(entity_id)], "rerun": nonce},
        )
        # OI-1138 R-3 (lane s147-relfresh): the superseded claim leaves the page projection; with the tension
        # producer off the contradict enqueue above is refused and with it the page regen its ``_apply`` would
        # queue, so queue that regen here. With the producer on this returns before any statement.
        from km.synth.regen_pages import enqueue_regen_pages_when_producer_off

        enqueue_regen_pages_when_producer_off(conn, [str(entity_id)])


def _delete_superseded_version(conn, ref: dict, *, actor: str) -> None:
    store_id = pus_scope.current_store_id()
    if store_id is None:  # the personal plane without a store: nothing may be touched
        raise HTTPException(status_code=409, detail="no personal store in scope")
    try:
        old, new = uuid.UUID(str(ref["old"])), uuid.UUID(str(ref["new"]))
    except ValueError:
        raise HTTPException(status_code=422, detail="supersession names no document") from None
    if (
        conn.execute(text("SELECT 1 FROM km.documents WHERE doc_id = :d"), {"d": new}).first()
        is None
    ):
        raise HTTPException(status_code=409, detail="the superseding document no longer exists")
    gone = pus_uploads.delete_document(
        conn, old, store_id=store_id, actor=actor, deleter=pus_uploads.document_deleter()
    )
    pending = _REMOVE_AFTER_COMMIT.get()
    if gone is not None and pending is not None:
        pending.append(gone)


def _docver_winner(conn, entity_id, attribute_id, new_doc_id) -> str | None:
    """The NEW doc's representative claim for (entity, attribute).

    The winner MUST be a new-doc claim — accept points every OTHER old-doc claim's
    ``superseded_by`` at it (``claim_id <> :w``), so a winner from the old doc would
    leave that old claim un-superseded and silently fail to retire the old document
    (T12-DA-3). The pinned plan wording ("the new doc's cluster PRIMARY") is
    ambiguous because cluster primary is ordered ``authority_tier ASC, asserted_at
    ASC NULLS LAST`` — the OLDEST claim wins, so an old-doc claim sharing an
    agreeing-value cluster with a new-doc claim is typically the primary. Disambiguation
    (record as a D-IMPL): prefer a cluster primary that is ITSELF a new-doc claim (the
    corroborated representative); otherwise fall back to the new-doc claim under the
    same pinned ordering (also covers clusterless text-valued pairs).
    """
    winner = conn.execute(
        text(
            "SELECT c.claim_id FROM km.claims c"
            " JOIN km.clusters cl ON cl.cluster_id = c.cluster_id"
            " WHERE cl.entity_id = :e AND cl.attribute_id = :a"
            "   AND cl.primary_claim_id = c.claim_id"
            "   AND c.doc_id = :nd"
            " ORDER BY cl.cluster_id LIMIT 1"
        ),
        {"e": entity_id, "a": attribute_id, "nd": new_doc_id},
    ).scalar_one_or_none()
    if winner is not None:
        return winner
    return conn.execute(
        text(
            "SELECT claim_id FROM km.claims"
            " WHERE entity_id = :e AND attribute_id = :a AND doc_id = :nd"
            " ORDER BY authority_tier ASC, asserted_at ASC NULLS LAST, claim_id ASC LIMIT 1"
        ),
        {"e": entity_id, "a": attribute_id, "nd": new_doc_id},
    ).scalar_one_or_none()


def _apply_doc_version(conn, ref: dict) -> None:
    # M31 (Global constraint 8): lock the entity before writing claims.
    _lock_entities(conn, [ref["entity_id"]])
    winner = _docver_winner(conn, ref["entity_id"], ref["attribute_id"], ref["new_doc_id"])
    if winner is None:
        raise HTTPException(
            status_code=422, detail="doc_version supersession has no new-doc winner claim"
        )
    conn.execute(
        text(
            "UPDATE km.claims SET superseded_by = :w"
            " WHERE entity_id = :e AND attribute_id = :a AND doc_id = :od"
            "   AND claim_id <> :w AND superseded_by IS NULL"
        ),
        {
            "w": winner,
            "e": ref["entity_id"],
            "a": ref["attribute_id"],
            "od": ref["old_doc_id"],
        },
    )


# ---------------------------------------------------------------------------
# helpers — preview
# ---------------------------------------------------------------------------
def _build_preview(conn, item: dict) -> dict:
    kind = item["kind"]
    ref = item["ref"]
    out: dict = {"item_id": str(item["item_id"]), "kind": kind, "ref": ref}
    if kind == "entity_merge":
        out["left"] = _entity_brief(conn, ref["left_entity_id"])
        out["right"] = _entity_brief(conn, ref["right_entity_id"])
        out["repointed"] = _repoint_flag(ref)
    elif kind == "entity_provisional":
        out["entity"] = _entity_brief(conn, ref["entity_id"])
        out["sample_claims"] = _sample_claims(conn, ref["entity_id"])
    elif kind == "attribute_merge":
        # OI-130: the side-by-side an accept decision actually needs — both registry rows
        # plus what each one's claims LOOK like (a name pair alone cannot tell a true
        # duplicate from the digit-swap trap), and the blast radius of accepting.
        out["winner_attribute"] = _attribute_brief(conn, ref["winner_attribute_id"])
        out["loser_attribute"] = _attribute_brief(conn, ref["loser_attribute_id"])
        out["winner_value_samples"] = _value_raw_samples(conn, ref["winner_attribute_id"])
        out["loser_value_samples"] = _value_raw_samples(conn, ref["loser_attribute_id"])
        out["merge_impact"] = _attribute_merge_impact(conn, ref["loser_attribute_id"])
    elif kind == "attribute_proposal":
        out["attribute"] = _attribute_brief(conn, ref["attribute_id"])
        out["value_samples"] = _value_raw_samples(conn, ref["attribute_id"])
    elif kind == "supersession":
        out["poles"] = _supersession_poles(conn, ref)
        version = _corpus_version(item)
        if version is not None:
            out["replace"] = _replace_preview(conn, *version)
    return out


def _replace_preview(conn, new: uuid.UUID, old: uuid.UUID) -> dict:
    """AL-6.6: what accepting a corpus {new, old} item removes (the stored version ``old`` with its attachment unit:
    km.removal.preview, the removal's own preview) and the two counts the accept must confirm, with the id-set digest
    it may send back (OI-1260). Counts, ids and the digest only."""
    from km.ingest.intake import HELD_META_KEY
    from km.removal.preview import preview

    seen = preview(conn, [old])
    doc = seen.documents[0] if seen.documents else None
    held = conn.execute(
        text("SELECT 1 FROM km.documents WHERE doc_id = :d AND meta ? :k"),
        {"d": new, "k": HELD_META_KEY},
    ).first()
    return {
        "new": str(new),
        "old": str(old),
        "held": held is not None,
        "old_exists": bool(doc and doc.exists),
        "confirm_documents": seen.total_documents,
        "confirm_passages": seen.total_passages,
        "confirm_digest": seen.digest,
        "facts": doc.facts if doc else 0,
        "relations": doc.relations if doc else 0,
        "pages_touched": doc.pages_touched if doc else 0,
    }


REPOINT_LABEL = "re-pointed by cross-language coalesce"


def _repoint_flag(ref: dict) -> dict | None:
    """OI-559: an entity_merge item the cross-language coalesce re-pointed onto its surviving
    entity (OI-547, ``km.claims.resolve._coalesce_repoint``) carries ``coalesce_repointed_from``
    (the abandoned uuid) and ``right_status_at_filing`` (the survivor's status when the item was
    filed). The preview flags such an item so a reviewer sees that the right side is a survivor
    and whether it was provisional at filing; its status NOW is the right brief's ``status``.
    A never-re-pointed item returns None."""
    src = ref.get("coalesce_repointed_from")
    if not src:
        return None
    return {
        "label": REPOINT_LABEL,
        "repointed_from": str(src),
        "right_status_at_filing": ref.get("right_status_at_filing"),
    }


def _entity_brief(conn, entity_id) -> dict | None:
    row = (
        conn.execute(
            text(
                "SELECT entity_id, canonical_name, claim_count, status"
                " FROM km.entities WHERE entity_id = :e"
            ),
            {"e": entity_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    aliases = [
        r[0]
        for r in conn.execute(
            text(
                "SELECT alias FROM km.entity_aliases WHERE entity_id = :e"
                " ORDER BY seen_count DESC, alias LIMIT 10"
            ),
            {"e": entity_id},
        )
    ]
    return {
        "entity_id": str(row["entity_id"]),
        "canonical_name": row["canonical_name"],
        "claim_count": row["claim_count"],
        # OI-559: the entity's CURRENT status (active | provisional | merged).
        "status": row["status"],
        "aliases": aliases,
    }


def _attribute_brief(conn, attribute_id) -> dict | None:
    row = (
        conn.execute(
            text(
                "SELECT attribute_id, canonical_name, value_type, canonical_unit, tolerance, status"
                " FROM km.attributes WHERE attribute_id = :a"
            ),
            {"a": attribute_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    return {
        "attribute_id": str(row["attribute_id"]),
        "canonical_name": row["canonical_name"],
        "value_type": row["value_type"],
        "canonical_unit": row["canonical_unit"],
        "tolerance": row["tolerance"],
        "status": row["status"],
    }


def _attribute_merge_impact(conn, loser_attribute_id) -> dict:
    """What accepting this merge would MOVE (OI-130 preview).

    Only the LOSER's claims are rebound, and only the entities they touch are re-clustered
    and re-contradicted (``merge_attributes`` step 4), so those two counts are the honest
    blast radius. Both are index-backed count(*)s over ``km.claims`` keyed by
    ``attribute_id`` (migration 0024's ``claims(attribute_id)``) — never a vector scan
    (OI-201)."""
    row = (
        conn.execute(
            text(
                "SELECT count(*) AS claims, count(DISTINCT entity_id) AS entities"
                " FROM km.claims WHERE attribute_id = :a"
            ),
            {"a": loser_attribute_id},
        )
        .mappings()
        .one()
    )
    return {"claims_moved": int(row["claims"]), "entities_affected": int(row["entities"])}


def _sample_claims(conn, entity_id) -> list[dict]:
    """N2 (s147-n2): each sample also carries its ``polarity`` and ``value_display``, the value as a person should read
    it (a negating fact negated, :mod:`km.claims.polarity_display`); ``value_raw`` stays the stored value."""
    rows = conn.execute(
        text(
            "SELECT claim_id, quote, value_raw, polarity, value_raw_extractor, language FROM km.claims"
            " WHERE entity_id = :e AND superseded_by IS NULL"
            " ORDER BY claim_id LIMIT 5"
        ),
        {"e": entity_id},
    ).mappings()
    return [
        {
            "claim_id": r["claim_id"],
            "quote": r["quote"],
            "value_raw": r["value_raw"],
            "polarity": r["polarity"],
            "value_display": polarity_display.display(
                r["value_raw"],
                polarity=r["polarity"],
                value_raw_extractor=r["value_raw_extractor"],
                language=r["language"],
            ),
        }
        for r in rows
    ]


def _value_raw_samples(conn, attribute_id) -> list[str]:
    """Up to five distinct values of the attribute, as a person should read them. N2 (s147-n2): one sample per
    (stored value, polarity), a negating one shown negated (:mod:`km.claims.polarity_display`); an attribute whose
    facts all affirm lists exactly the stored values it listed before, in the same order."""
    return [
        polarity_display.display(
            r["value_raw"],
            polarity=r["polarity"],
            value_raw_extractor=r["vrx"],
            language=r["lang"],
        )
        for r in conn.execute(
            text(
                "SELECT value_raw, polarity, min(value_raw_extractor) AS vrx, min(language) AS lang"
                " FROM km.claims"
                " WHERE attribute_id = :a AND superseded_by IS NULL"
                " GROUP BY value_raw, polarity ORDER BY value_raw, polarity LIMIT 5"
            ),
            {"a": attribute_id},
        ).mappings()
    ]


def _supersession_poles(conn, ref: dict) -> list[dict]:
    if ref.get("basis") == "doc_version" and not ref.get("winner_claim_id"):
        winner = _docver_winner(conn, ref["entity_id"], ref["attribute_id"], ref["new_doc_id"])
        losers = [
            r[0]
            for r in conn.execute(
                text(
                    "SELECT claim_id FROM km.claims"
                    " WHERE entity_id = :e AND attribute_id = :a AND doc_id = :od"
                    "   AND superseded_by IS NULL"
                    " ORDER BY claim_id"
                ),
                {"e": ref["entity_id"], "a": ref["attribute_id"], "od": ref["old_doc_id"]},
            )
        ]
        ids = [i for i in (winner, *losers) if i]
    else:
        ids = [i for i in (ref.get("winner_claim_id"), ref.get("loser_claim_id")) if i]
    return _claim_poles(conn, ids)


# ---------------------------------------------------------------------------
# helpers — claim/tension serialization
# ---------------------------------------------------------------------------
def _claim_poles(conn, claim_ids: list[str]) -> list[dict]:
    if not claim_ids:
        return []
    rows = (
        conn.execute(
            text(
                "SELECT c.claim_id, c.quote, c.value_raw, c.modality, c.polarity, c.doc_id,"
                f" d.filename AS doc_title, {overlay.COLUMNS}, c.authority_tier, c.advisory, c.value_raw_extractor, c.language"
                " FROM km.claims c JOIN km.documents d ON d.doc_id = c.doc_id"
                " WHERE c.claim_id = ANY(:ids) ORDER BY c.claim_id"
            ),
            {"ids": list(claim_ids)},
        )
        .mappings()
        .all()
    )
    titles_shown = overlay.shown_sources()
    # N2 (s147-n2): each pole's value as a person should read it; two poles of opposite polarity never the same (F3)
    shown = polarity_display.pole_texts(
        [
            (
                r["claim_id"],
                polarity_display.shown(
                    r["value_raw"],
                    polarity=r["polarity"],
                    value_raw_extractor=r["value_raw_extractor"],
                    language=r["language"],
                ),
                r["language"],
            )
            for r in rows
        ]
    )
    return [
        {
            "claim_id": r["claim_id"],
            "quote": r["quote"],
            "value_raw": r["value_raw"],
            "value_display": shown[r["claim_id"]],
            "modality": r["modality"],
            "polarity": r["polarity"],
            "doc_id": str(r["doc_id"]),
            "doc_title": r["doc_title"],  # documents.filename (no title column)
            "authority_tier": r["authority_tier"],
            "advisory": r["advisory"],
            **overlay.field(r, titles_shown),
        }
        for r in rows
    ]


def _tension_row(r) -> dict:
    return {
        "tension_id": str(r["tension_id"]),
        "ttype": r["ttype"],
        "status": r["status"],
        "dismissed_spurious": r["dismissed_spurious"],
        "visibility": r["visibility"],
        "impact": r["impact"],
        "entity_ids": [str(e) for e in r["entity_ids"]],
        "engine_rationale": r["engine_rationale"],
        "needs_reeval": r["needs_reeval"],
        "created_at": r["created_at"],
        "machine_state": r["machine_state"],
        "machine_class": r["machine_class"],
        "retracted_at": r["retracted_at"],
    }
