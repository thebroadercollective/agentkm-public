"""Regen decision — SPLIT ``prepare_regen`` / ``commit_regen`` (Wave 5 Task 7, Design §6).

The ``regen_pages`` stage recomputes an entity/topic page from the current claim store and
rewrites its ``page_revisions`` row iff the page's ``claim_set_hash`` changed. The work is
split into two halves so that NO LLM call ever runs inside the commit transaction (review
BLOCKER 1 / Global constraint 8):

* ``prepare_regen`` — READ + LLM only, NO writes. Projects the ``PageInput``, computes the
  new ``claim_set_hash``, renders the page markdown (regenerating once on a citation-lint
  failure), and embeds the final markdown. Runs in the stage's ``prepare()``.
* ``commit_regen`` — PURE DB writes under the M31 per-entity advisory lock, inside the
  caller's single transaction. Re-reads the LATEST revision's hash authoritatively and does
  skip / publish / diff-flag / lint-fail. Runs in the stage's ``commit()``.

Idempotency (review BLOCKER 2): the skip guard compares the LATEST revision's
``claim_set_hash`` (published OR flagged), not ``current_rev``'s — so a re-triggered entity
whose claim store is unchanged skips even when its last outcome was ``diff_flagged`` /
``lint_failed``. ``page_diff`` review items are deduped on ``(page_id, ref->>'claim_set_hash')``;
``review_items`` has NO ``basis`` column (0001), so ``basis`` + ``claim_set_hash`` live in the
``ref`` jsonb (review minor 9).

Diff-gate claim delta (RESOLVED by migration 0006 / D-IMPL-54): ``page_revisions`` now persists
the exact per-revision ``contributing_claim_ids`` (housekeeping ``text[]``, migration 0006). The
diff gate's ``prev``/``new`` claim delta is the symmetric difference of the prior-published
revision's stored set and ``draft.contributing_claim_ids`` — the TRUE contributing-claim set that
feeds ``claim_set_hash``. This replaces the earlier cite-marker proxy, which UNDER-counted the
delta: relation- and tension-backing contributing claims emit no marker, so an evidence-justified
change (e.g. a new 3-member cluster) rendered as a ≤1 marker delta and was FALSELY ``diff_flagged``,
defeating Design §6's delta term and churning human ``page_diff`` review.

OI-112 forward auto-resolve: nothing used to close a ``page_diff`` on publish — the only status
transitions were the human ``publish_page_diff`` / ``keep_page_diff`` API routes — so every
publishing regen left its prior lint/diff_gate items open forever (3,124 open, 73.7% provably
stale, at the end of the crawl). ``commit_regen``'s PUBLISH branch now calls
``auto_resolve_page_diffs`` to machine-close ALL open items on the page; ``regen_pages.commit``
closes them when the target is no longer projectable (merged entity / dead topic slug). Machine
closes are distinguishable from human decisions by construction: ``status='auto_resolved'``
(never ``'decided'``) + ``decided_by='system:regen'`` + an audited ``page_diff.auto_resolve``
row (invariant 3 / D-IMPL-81 actor-fencing precedent). The one-time backfill of the pre-existing
backlog lives in ``km.synth.review_hygiene`` (buckets A + C only) — see that module for why the
backfill rule is STRICTER than this close-all-on-publish rule.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from typing import TYPE_CHECKING

from sqlalchemy import text

from km.common.config import cfg_value, generate_model
from km.common.llm import EmbedInputTooLong
from km.graph.conflicts.plane import machine_show
from km.graph.contract.levers import GraphLevers
from km.synth.citations import Citations, revision_citations, unresolvable
from km.synth.diff_gate import diff_flagged, diff_metrics, relation_delta
from km.synth.entity_page import render_entity_page
from km.synth.lint import (
    OVERVIEW_REPAIRS,
    citation_lint,
    drop_unsupported,
    reformat_lead,
    unresolved_markers,
)
from km.synth.project import (
    below_off_floor,
    build_entity_page_input,
    build_topic_page_input,
    overview_source,
    page_levers,
    page_standing,
    page_subject,
    projection_hash,
    resolvable_ids,
)
from km.synth.render import footer_without_overview, link_named
from km.synth.topic_page import render_topic_page
from km.synth.types import (
    CITE_MARKER_RE,
    GENERATOR_VERSION,
    RegenDraft,
    RegenOutcome,
    RenderResult,
    ResolvableIds,
    overview_withheld,
    page_advisory_tokens,
    plain_words,
    relation_tokens,
)

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable
    from uuid import UUID

    from sqlalchemy.engine import Connection

    from km.common.config import Config
    from km.common.llm import LLMClient
    from km.synth.types import LintResult, PageInput


log = logging.getLogger(__name__)


class PageInputMissing(RuntimeError):
    """The target entity/topic is no longer projectable (gone/merged): nothing to regen."""


def _below_provisional_claim_floor(conn: Connection, entity_id, cfg: Config) -> bool:
    """2b: is ``entity_id`` a PROVISIONAL entity below ``[synth].provisional_page_min_claims``?

    One indexed PK read. ``claim_count`` is maintained live by the claim plane (resolve mints at
    0 and increments), so upward crossing is event-driven for free: every claim change already
    re-enqueues regen and the first enqueue at/above the floor renders.

    Floor ``0`` disables the lever (the rollback switch) and short-circuits the read. A missing
    entity row falls through as "not floored" — the projection builder owns that failure mode
    (``PageInputMissing``), and this probe must never invent a second one.
    """
    floor = int(cfg_value(cfg.toml, "synth.provisional_page_min_claims", 3))
    if floor <= 0 or entity_id is None:
        return False
    row = conn.execute(
        text("SELECT status, claim_count FROM km.entities WHERE entity_id = :e"),
        {"e": entity_id},
    ).first()
    if row is None:
        return False
    return row[0] == "provisional" and int(row[1]) < floor


#: The three floor endings (DESIGN-KG 1.6 (i); RC-1): today's provisional floor, and the graph's two.
FLOOR_ENDINGS: tuple[str, ...] = (
    "below_provisional_claim_floor",
    "below_off_floor",
    "no_page_standing",
)
#: The other non-publishing endings: a page whose CURRENT revision cites a missing or hidden row comes off at one of them
#: while [graph.pages].withdraw_on_nonpublish is on (DESIGN-KG 1.6 (ii); RC-1 = (a), R-147-77).
CHECKED_ENDINGS: tuple[str, ...] = (
    "lint_failed",
    "overview_degraded",
    "diff_flagged",
    "skipped_open_page_diff",
    "skipped_open_page_diff_prepare",
)
#: The prefix of a withdrawing ending's status (km.synth.types.RegenOutcome).
WITHDRAWN_PREFIX = "withdrawn_"


def _page_floor(
    conn: Connection, entity_id, cfg: Config, levers: GraphLevers
) -> tuple[str | None, tuple[str, ...] | None]:
    """K3 lane L6 (DESIGN-KG 1.6 (i), THE FLOOR WHILE PAGE STANDING IS OFF; K2-S6 = (a), R-147-76): ``(floor ending or
    None, the standing clauses that held or None)`` for an ENTITY page.

    [graph].enabled OFF: today's provisional floor, unchanged (:func:`_below_provisional_claim_floor`). ON, with
    [graph.pages].standing "on": PAGE STANDING (P-a .. P-e, km.synth.project.page_standing); none holds ->
    'no_page_standing'. ON with standing "off": the MINIMUM-FACT FLOOR over EVERY row: fewer than
    [graph.pages].off_floor_min_facts VISIBLE facts, or facts from fewer than off_floor_min_passages passages
    (OI-1379) -> 'below_off_floor' (it supersedes the provisional floor then: P-6 (d) mints no provisional row).
    Reads only; costs no model call."""
    if not levers.enabled:
        floored = _below_provisional_claim_floor(conn, entity_id, cfg)
        return ("below_provisional_claim_floor" if floored else None), None
    if levers.pages_standing == "on":
        clauses = page_standing(
            conn, [entity_id], levers=levers, show_machine=machine_show(conn, cfg)
        ).get(entity_id, ())
        return (None, clauses) if clauses else ("no_page_standing", None)
    floored = below_off_floor(conn, [entity_id], levers=levers)
    return ("below_off_floor" if floored else None), None


#: The generating endpoint's engine root, read at most once per :data:`_ROOT_TTL_S` per endpoint per process
#: (DESIGN-KG 1.6 (iv); KG-REQ 7.8 X-2): {endpoint: (root or None, read at monotonic seconds)}.
_ROOT_CACHE: dict[str, tuple[str | None, float]] = {}
_ROOT_LOCK = threading.Lock()
_ROOT_TTL_S = 600.0


def _read_root(endpoint: str) -> str | None:
    """THE seam of the root read: the weights root STATED for ``endpoint`` (the conflict plane's own reader,
    km.graph.conflicts.verify.screen: the endpoint -> model record, no engine read; R-147-264), or None."""
    from km.graph.conflicts.verify import screen  # lazy: only on the graph's store

    return screen(endpoint)


def generator_root(cfg: Config) -> str | None:
    """The engine root of the page generator's endpoint (``generate_model(cfg)``), cached; None when unreadable or
    ambiguous ("not recorded"). Called only while [graph].enabled is on, after the render (prepare, no transaction)."""
    endpoint = generate_model(cfg)
    now = time.monotonic()
    with _ROOT_LOCK:
        hit = _ROOT_CACHE.get(endpoint)
        if hit is not None and now - hit[1] < _ROOT_TTL_S:
            return hit[0]
    try:
        root = _read_root(endpoint)
    except Exception:  # noqa: BLE001 — a root we cannot read is not recorded; the page is not held for it
        log.warning("regen: the generator's engine root could not be read; not recorded")
        root = None
    with _ROOT_LOCK:
        _ROOT_CACHE[endpoint] = (root, now)
    return root


def _embed_page_markdown(llm: LLMClient, markdown: str, synth_cfg: dict) -> tuple[float, ...]:
    """Embed a page for retrieval. A large entity's full markdown (hundreds of property rows)
    can exceed the embed model's context window → ``EmbedInputTooLong`` — the same overflow
    class OI-92 fixed for the overview call; the embed guard's "chunker's hard cap makes this
    unreachable" assumption (llm.py) does NOT hold for page-level input. The LEADING markdown
    (title, overview, top-authority properties) is the most retrieval-salient, so bound it to a
    char budget, and shrink-retry as a backstop if that budget is still over the (undocumented)
    embed-model window. The ids of the links are no words: left out before the cut (OI-1390)."""
    budget = int(synth_cfg.get("page_embed_max_chars", 12000))
    snippet = plain_words(markdown)[:budget]
    while True:
        try:
            return tuple(float(v) for v in llm.embed_texts([snippet])[0])
        except EmbedInputTooLong:
            if len(snippet) <= 1500:  # already tiny → a real infra problem, surface it
                raise
            snippet = snippet[: len(snippet) // 2]


# --------------------------------------------------------------------------- prepare
def prepare_regen(
    conn: Connection,
    llm: LLMClient,
    cfg: Config,
    *,
    kind: str,
    entity_id: UUID | None = None,
    topic_slug: str | None = None,
    release_read_txn: Callable[[], None] | None = None,
    force: bool = False,
) -> RegenDraft:
    """Build a RegenDraft: read the store + render + embed. NO writes (Global 8).

    ``force`` (a ``regen_pages`` payload's ``"force": true``; lane s143-trustrule, review D2 (b)) renders even when
    the freshness key is unchanged under this generator — for a change the page shows but the key does not carry
    (an ``advisory`` flag flip on a revision rendered under the pre-OI-1090 key; since OI-1090 the key carries the
    advisory rows, :func:`km.synth.types.advisory_tokens`). Every OTHER early return stays: a floored provisional, a projection with nothing
    citable and an open no-publish ``page_diff`` at this hash are not made renderable by forcing.

    Projects the ``PageInput`` and computes ``new_hash = projection_hash(page_input)``. Reads the
    page's LATEST revision (hash + generator_version stamp) FIRST: when the hash already equals
    ``new_hash`` AND the stamp is the current ``GENERATOR_VERSION`` (session-11 fix 4) the claim
    store is unchanged and already rendered by THIS generator, so the expensive ``km-generate``
    render + embed are skipped entirely (the M31 coalescing assumption — a redundant regen must
    be cheap) and a render-free skip draft is returned; ``commit_regen`` confirms the skip under
    the lock. OI-1138 F3: that skip is taken only when the current published revision (when it is
    also the latest) cites no id the fresh projection fails to resolve; otherwise the draft carries
    ``stale_citations`` (and ``prev_rev_seen``) and the page renders as if its key had moved. A
    projection with nothing citable AND nothing mechanical short-circuits to a
    ``no_citable_content`` draft (session-11 fix 1). Otherwise renders the markdown
    (regenerating ONCE on a citation-lint failure — ``[synth].lint_regen_max`` = 1) and embeds
    it. Performs zero DB writes.
    """
    # A missing target key is the same condition as a target the store cannot project:
    # both fall through to the PageInputMissing no-op below (never a hard stage failure).
    if kind == "entity":
        page_input = build_entity_page_input(conn, entity_id, cfg) if entity_id else None
        render_page = render_entity_page
    elif kind == "topic":
        page_input = build_topic_page_input(conn, topic_slug, cfg) if topic_slug else None
        render_page = render_topic_page
    else:  # pragma: no cover - guarded by the stage payload contract
        raise ValueError(f"unknown regen kind: {kind!r}")

    if page_input is None:
        raise PageInputMissing(
            f"page not projectable (gone/merged): kind={kind} "
            f"entity_id={entity_id} topic_slug={topic_slug}"
        )

    lock_entity_id = page_input.entity_id
    if lock_entity_id is None:  # pragma: no cover - builders always set it
        raise PageInputMissing("projected page carries no lock entity")

    new_hash = projection_hash(page_input)
    levers = page_levers(cfg)
    # AL-6.8: every relation the projection shows, recorded on the revision (page_revisions.contributing_relation_ids)
    shown_relations = tuple(sorted({str(r.relation_id) for r in page_input.relations}))
    rendered_clusters = tuple(sorted({str(c.cluster_id) for c in page_input.clusters}))

    # 2b (session-39 Package 2 §3): the PROVISIONAL-page render floor. Evaluated HERE — after the
    # projection succeeds, BEFORE `_read_page_state` and therefore long before the render — so a
    # sub-floor provisional costs ZERO km-generate calls and zero embed calls by construction
    # (AM-1(b) fixes the ordering: the floored draft carries `prev_hash_seen=None` and no
    # page_id, and commit_regen re-reads page state authoritatively under the lock).
    #
    # Scope is deliberately narrow in v1: ENTITY kind, PROVISIONAL status only. Active entities
    # (24,789 of them below 3 claims) and TOPIC pages are NOT floored — topic projections draw
    # on topic material, not the backing entity's claim_count, and the active-entity extension
    # is a later, measured decision. `provisional_page_min_claims = 0` disables the lever.
    #
    # K3 lane L6 (DESIGN-KG 1.6 (i)): with [graph].enabled on the graph's two floors replace today's one
    # (_page_floor); with it off this is today's floor exactly.
    ending, standing_clauses = (
        _page_floor(conn, entity_id, cfg, levers) if kind == "entity" else (None, None)
    )
    if ending is not None:
        log.info(
            "regen: floored — entity %s ends %s; no render, no writes",
            entity_id,
            ending,
        )
        return RegenDraft(
            kind=kind,
            page_id=None,
            entity_id=entity_id,
            topic_slug=topic_slug,
            lock_entity_id=lock_entity_id,
            markdown="",
            embedding=(),
            lint_ok=True,
            new_hash=new_hash,
            contributing_claim_ids=page_input.contributing_claim_ids,
            relation_tokens=relation_tokens(page_input.relations),
            advisory_tokens=page_advisory_tokens(page_input),
            prev_hash_seen=None,
            floored=True,
            floor_ending=ending,
            relation_ids=shown_relations,
        )

    # Read current page state BEFORE rendering (M31 coalescing): if the LATEST revision already
    # carries this exact projection UNDER THIS GENERATOR, the render + embed are pure waste —
    # return a render-free skip draft. commit_regen re-reads authoritatively under the lock and
    # skips (idempotency), and its stale-prepare guard rejects this render-free draft should the
    # page have moved on. Session-11 fix 4: generator_version JOINED the freshness key — a
    # matching hash under a DIFFERENT generator re-renders, so a page pinned to a stale/broken
    # generator's output (the 83.8% lint-failure cohort, the pre-v2 relics) heals on the next
    # sweep enqueue instead of skipping forever.
    page_id, _current_rev, _prev_emb, prev_hash_seen, prev_gen_seen, _prev_ids = _read_page_state(
        conn, kind=kind, entity_id=entity_id, topic_slug=topic_slug
    )
    resolvable = resolvable_ids(page_input)
    # OI-1138 F3 (lane s147-pagefresh, D-1702): True when the key is unchanged but the published revision cites an
    # id the fresh projection no longer resolves; it rides every draft built below this point.
    stale_citations = False
    # OI-197 (session-29 review): a RETIRED page (current_rev=0 with revisions — the
    # merge-loser shape) must NEVER freshness-skip: after an unmerge restores the claim
    # store, the projection hash equals the pre-merge revision's and both skips would
    # otherwise leave a live entity's page dark forever. current_rev=0 + a seen hash is
    # unique to retirement (lint files no revision; a diff-flag needs a prior revision).
    if (
        not force
        and _current_rev
        and prev_hash_seen is not None
        and prev_hash_seen == new_hash
        and prev_gen_seen == GENERATOR_VERSION
    ):
        # OI-1138 F3: the key carries no cluster ids, so it can stay equal while the published revision cites a
        # cluster the store has since tombstoned (a claim kept its id but moved cluster: an attribute merge, or a
        # re-extract that re-minted the same id). The skip is taken only when that revision's markers all resolve
        # against the fresh pool (the unresolved-marker class of ``pages.lint_spot``'s hard test); otherwise the page
        # is re-rendered.
        dead = _current_revision_unresolved_markers(conn, page_id, _current_rev, resolvable)
        if not dead:
            return RegenDraft(
                kind=kind,
                page_id=page_id,
                entity_id=entity_id,
                topic_slug=topic_slug,
                lock_entity_id=lock_entity_id,
                markdown="",
                embedding=(),
                lint_ok=True,
                new_hash=new_hash,
                contributing_claim_ids=page_input.contributing_claim_ids,
                relation_tokens=relation_tokens(page_input.relations),
                advisory_tokens=page_advisory_tokens(page_input),
                prev_hash_seen=prev_hash_seen,
                relation_ids=shown_relations,
                standing_clauses=standing_clauses,
            )
        stale_citations = True
        log.info(
            "regen: freshness key unchanged but published revision %s of page %s cites %d id(s) the "
            "projection no longer resolves; re-rendering (OI-1138 F3)",
            _current_rev,
            page_id,
            len(dead),
        )

    # Session-11 fix 1 (E1/T modes): the projection yields NOTHING citable (no clusters, no
    # tensions, no claims) AND no mechanical body either (no relations) — the page would be
    # title + footer only. Demanding an LLM overview here guaranteed a lint failure by
    # construction, and publishing an empty page would pollute retrieval. Short-circuit with a
    # render-free, embed-free no_citable_content draft: commit_regen surfaces the outcome as
    # the job's reason_code (discoverable) and writes nothing. Relations-only projections (E1)
    # fall through: the composer itself skips the LLM and the mechanical page publishes.
    #
    # OI-1246 R-1: advisory text facts left out of the overview have no row, so alone they would leave just title +
    # footer. Retire that page (OI-245). A mechanical body still publishes, a left-out denial's row (OI-1318) included.
    nothing_shown = (
        not page_input.clusters
        and not page_input.relations
        and not page_input.tensions
        and not overview_withheld(page_input)
        and overview_source(page_input) is None
    )
    if (
        not resolvable.cluster_ids and not resolvable.claim_ids and not page_input.relations
    ) or nothing_shown:
        return RegenDraft(
            kind=kind,
            page_id=page_id,
            entity_id=entity_id,
            topic_slug=topic_slug,
            lock_entity_id=lock_entity_id,
            markdown="",
            embedding=(),
            lint_ok=True,
            new_hash=new_hash,
            contributing_claim_ids=page_input.contributing_claim_ids,
            relation_tokens=relation_tokens(page_input.relations),
            advisory_tokens=page_advisory_tokens(page_input),
            prev_hash_seen=prev_hash_seen,
            no_citable_content=True,
            stale_citations=stale_citations,
            prev_rev_seen=_current_rev if stale_citations else None,
            relation_ids=shown_relations,
            standing_clauses=standing_clauses,
        )

    # OI-181 R5: the open-page_diff dedupe, moved AHEAD of the render — but generator-scoped.
    # commit_regen's 2b branch discards a completed render when an open page_diff already
    # covers (page_id, new_hash); the census measured 24,544 such discarded renders (29.2% of
    # all regen renders), every one of them paid for in km-generate calls. Evaluating the same
    # condition here makes the skip FREE.
    #
    # Two deliberate narrowings vs the commit-time probe (`_covering_page_diff_exists` — which
    # keeps its broader shape, and is also the race-window backstop for a diff filed between this
    # read and the commit; both probes gained the same machine-close arm in session 39, see
    # `_COVERING_STATUS_SQL`):
    #   * generator_version must equal the CURRENT GENERATOR_VERSION. A diff filed by an OLDER
    #     generator must NEVER suppress a render: re-rendering under a new generator IS the
    #     healing path (the 2,197-page lint-blocked cohort is blocked by synth-v4 diffs and the
    #     whole remediation campaign depends on those pages rendering again). A generator-blind
    #     move would skip the entire cohort render-free and heal nothing.
    #   * basis must be a NO-PUBLISH one ('lint' / 'overview_degraded'). Those are the only
    #     bases commit's 2b branch can reach; an open 'diff_gate' item at this hash does NOT
    #     stop commit from inserting a (flagged) revision, so skipping the render for one would
    #     lose a real revision.
    if page_id is not None and _covering_no_publish_page_diff_at_this_generator(
        conn, page_id, new_hash
    ):
        log.info(
            "regen: skipping render — open %s-generation page_diff already covers "
            "page %s at hash %s (OI-181 R5)",
            GENERATOR_VERSION,
            page_id,
            new_hash,
        )
        return RegenDraft(
            kind=kind,
            page_id=page_id,
            entity_id=entity_id,
            topic_slug=topic_slug,
            lock_entity_id=lock_entity_id,
            markdown="",
            embedding=(),
            lint_ok=True,
            new_hash=new_hash,
            contributing_claim_ids=page_input.contributing_claim_ids,
            relation_tokens=relation_tokens(page_input.relations),
            advisory_tokens=page_advisory_tokens(page_input),
            prev_hash_seen=prev_hash_seen,
            open_page_diff_skip=True,
            stale_citations=stale_citations,
            prev_rev_seen=_current_rev if stale_citations else None,
            relation_ids=shown_relations,
            standing_clauses=standing_clauses,
        )

    # OI-239 (session 47, the D-IMPL-205 class): EVERY DB read this function makes is above this
    # line (`_below_provisional_claim_floor`, `_read_page_state`, the page-input builders, the
    # OI-1138 F3 guard's `_current_revision_unresolved_markers`, the open-page_diff probe) and
    # they all ran inside the transaction SQLAlchemy autobegan on
    # `conn`. Below this line is model work only: ONE km-generate render at the 30720 output cap
    # is ≈ 24 min @ 21 tok/s (up to TWO renders on a lint retry, then the embed) — far past
    # Postgres' idle_in_transaction_session_timeout (10 min,
    # deploy/postgres/km.conf), which terminates the backend and then raises
    # IdleInTransactionSessionTimeout at the owner's `with get_engine().connect()` exit (SA's
    # close → ROLLBACK on a dead socket). "No read follows the render" does NOT save it.
    # The OWNER of the connection (RegenPagesHandler.prepare) supplies the release; direct
    # callers and the fixture-transaction harness supply none, and their transaction is never
    # touched. Deliberately AFTER the render-free early returns above — those cost no model
    # time, so there is nothing to release for.
    if release_read_txn is not None:
        release_read_txn()

    synth = cfg.toml.get("synth", {})
    regen_max = int(synth.get("lint_regen_max", 1))

    # OI-92: the composer now returns a RenderResult (markdown + overview_overflow + capped).
    # On a body-matched context-overflow 400 the overview is empty and ``overview_overflow`` is
    # set — do NOT burn the lint-regen retries (a re-render overflows identically); commit_regen
    # takes the no-publish ``overview_degraded`` path. A genuine lint failure still regenerates.
    # OI-1338: a prose the lint refuses is repaired, so that a subject is never left without a page for one sentence:
    # first the exempt lead's form (free), then the one re-render, then the refused sentences are left out.
    result, lint, repair = _lead_repaired(render_page(llm, cfg, page_input), resolvable)
    attempts = 0
    while not lint.ok and attempts < regen_max and not result.overview_overflow:
        attempts += 1
        result, lint, repair = _lead_repaired(render_page(llm, cfg, page_input), resolvable)
    if not lint.ok and not result.overview_overflow:
        result, lint, repair = _prose_repaired(result, lint, page_input, resolvable)
    # the lint reads a link as its name (km.synth.types.plain_words), so its verdict stands
    if (linked := link_named(result.overview, page_input)) != result.overview:
        result = result.with_overview(linked)

    # Overflow takes the no-publish branch in commit_regen (no revision inserted), so its
    # embedding is never used — skip the model call (NIT-3).
    embedding: tuple[float, ...] = (
        () if result.overview_overflow else _embed_page_markdown(llm, result.markdown, synth)
    )

    return RegenDraft(
        kind=kind,
        page_id=page_id,
        entity_id=entity_id,
        topic_slug=topic_slug,
        lock_entity_id=lock_entity_id,
        markdown=result.markdown,
        embedding=embedding,
        lint_ok=lint.ok,
        new_hash=new_hash,
        contributing_claim_ids=page_input.contributing_claim_ids,
        relation_tokens=relation_tokens(page_input.relations),
        advisory_tokens=page_advisory_tokens(page_input),
        prev_hash_seen=prev_hash_seen,
        overview_overflow=result.overview_overflow,
        # Session-11 fix 5 (OI-29 class): the FINAL attempt's lint detail rides the draft so
        # _file_page_diff can persist WHAT failed — diagnosing a lint-failed page becomes one
        # SQL query over review_items.ref instead of a live re-render.
        lint_unresolved=lint.unresolved_markers,
        lint_uncited=lint.uncited_sentences,
        lint_unknown_kinds=lint.unknown_kind_markers,
        forced=force,
        stale_citations=stale_citations,
        prev_rev_seen=_current_rev if stale_citations else None,
        relation_ids=shown_relations,
        cluster_ids=rendered_clusters,
        description_sha256=_description_sha256(page_input.description),
        standing_clauses=standing_clauses,
        # DESIGN-KG 1.6 (iv): read only on the graph's store (a network read; cached), never inside a transaction
        generator_root=generator_root(cfg) if levers.enabled else None,
        overview_repair=repair,
        first_revision=prev_hash_seen is None,
    )


def _lead_repaired(
    result: RenderResult, resolvable: ResolvableIds
) -> tuple[RenderResult, LintResult, str | None]:
    """The render and its lint; when it fails only for the form of its interpretive lead, the page with that form put
    right (km.synth.lint.reformat_lead). A page that passes is returned untouched. A lead with no sourced sentence
    behind it is no overview (D-3660): it is not repaired here."""
    lint = citation_lint(result.markdown, resolvable)
    if lint.ok or result.overview_overflow or not CITE_MARKER_RE.search(result.overview):
        return result, lint, None
    fixed = result.with_overview(reformat_lead(result.overview))
    fixed_lint = citation_lint(fixed.markdown, resolvable)
    return (fixed, fixed_lint, OVERVIEW_REPAIRS[0]) if fixed_lint.ok else (result, lint, None)


def _prose_repaired(
    result: RenderResult, lint: LintResult, page_input: PageInput, resolvable: ResolvableIds
) -> tuple[RenderResult, LintResult, str | None]:
    """OI-1338: the last render still fails: the page without the sentences the lint refuses, else (no sourced sentence
    is left, and the page shows facts of its own) without the prose, which its footer then says. The failing render
    comes back when neither passes: today's lint ending."""
    if not result.overview:
        return result, lint, None
    pages: list[tuple[RenderResult, str]] = []
    if prose := drop_unsupported(reformat_lead(result.overview), resolvable):
        pages.append((result.with_overview(prose), OVERVIEW_REPAIRS[1]))
    if (
        page_input.clusters
        or page_input.relations
        or page_input.tensions
        or overview_withheld(page_input)
    ):
        footer = footer_without_overview(result.sections[-1], result.capped)
        pages.append((result.with_overview("", footer=footer), OVERVIEW_REPAIRS[2]))
    for fixed, how in pages:
        fixed_lint = citation_lint(fixed.markdown, resolvable)
        if fixed_lint.ok:
            return fixed, fixed_lint, how
    return result, lint, None


def _description_sha256(description: str | None) -> str:
    return hashlib.sha256((description or "").encode()).hexdigest()


def _written_from_another_description(conn: Connection, draft: RegenDraft) -> bool:
    """R-147-193: the subject's description changed since prepare (a document removal took it). The citations cannot
    show it: the prompt held the words, the page may cite a remaining fact alone. The fresh job reads today's."""
    if draft.description_sha256 is None:
        return False
    now = conn.execute(
        text("SELECT description FROM km.entities WHERE entity_id = :e"),
        {"e": draft.lock_entity_id},
    ).scalar_one_or_none()
    return _description_sha256(now) != draft.description_sha256


# --------------------------------------------------------------------------- commit
def commit_regen(conn: Connection, cfg: Config, draft: RegenDraft) -> RegenOutcome:
    """Apply a RegenDraft as pure DB writes under the M31 advisory lock (:func:`_commit_regen`), then RC-1's ending.

    K3 lane L6 (DESIGN-KG 1.6 (ii); RC-1 = (a), R-147-77; PLAN-W11DEL AL-6.1): while
    ``[graph.pages].withdraw_on_nonpublish`` is on, a non-publishing ending takes a PUBLISHED page OFF
    (``regen_pages.retire_page``: unpublished, out of the page vector arm, history kept) when
      * it is a floor ending (:data:`FLOOR_ENDINGS`: today's provisional floor while [graph].enabled is off, the
        graph's two while it is on): the page "comes off and returns when more facts arrive";
      * it is another non-publishing ending (:data:`CHECKED_ENDINGS`) and the page's CURRENT revision cites a missing,
        hidden or not-live row (km.synth.citations): "a rebuild failing a check: off until a later rebuild publishes or
        a person decides".
    The status becomes ``withdrawn_<ending>``; the rest of the ending is what it was (a flagged revision is still
    stored, a page_diff still filed). The lever alone switches it: [graph].enabled is not read here (AL-6.1). With the
    lever off this is :func:`_commit_regen` exactly. A later regeneration republishes a withdrawn page as it does a
    retired one (branch 1's ``current_rev`` guard). No regeneration is queued here: the page comes back on the next
    event that changes its facts.
    """
    outcome = _commit_regen(conn, cfg, draft)
    if outcome.page_id is None or outcome.status not in FLOOR_ENDINGS + CHECKED_ENDINGS:
        return outcome
    if not page_levers(cfg).pages_withdraw_on_nonpublish:
        return outcome
    current_rev = conn.execute(
        text("SELECT current_rev FROM km.pages WHERE page_id = :p"), {"p": outcome.page_id}
    ).scalar_one_or_none()
    if not current_rev:
        return outcome  # nothing published: nothing to take off
    if outcome.status in CHECKED_ENDINGS and not unresolvable(
        conn, revision_citations(conn, outcome.page_id, current_rev)
    ):
        return outcome  # the published revision resolves: it stays up while the rebuild waits
    from km.synth.regen_pages import retire_page  # lazy: avoids import cycle

    retire_page(conn, outcome.page_id)
    log.info("regen: page %s WITHDRAWN at its %s ending (RC-1)", outcome.page_id, outcome.status)
    return RegenOutcome(
        status=WITHDRAWN_PREFIX + outcome.status, page_id=outcome.page_id, rev=outcome.rev
    )


def _commit_regen(conn: Connection, cfg: Config, draft: RegenDraft) -> RegenOutcome:
    """Apply a RegenDraft as pure DB writes under the M31 advisory lock (Global 8/11).

    Acquires ``pg_advisory_xact_lock(hashtext(lock_entity::text))`` before the first write,
    re-reads the LATEST revision's hash + generator stamp authoritatively, then:

    * latest-rev hash == ``draft.new_hash`` AND latest-rev generator == GENERATOR_VERSION
      -> SKIP (idempotent; BLOCKER 2 + session-11 fix 4: a hash match under a DIFFERENT
      generator is NOT fresh — it falls through and re-publishes, the healing path). A
      ``forced`` or ``stale_citations`` (OI-1138 F3) draft is never skipped here.
    * ``draft.floored`` (2b)                           -> BELOW_PROVISIONAL_CLAIM_FLOOR (no
      writes at all; an existing published page is KEPT untouched — keep-last-projection).
    * ``draft.no_citable_content``                     -> NO_CITABLE_CONTENT (no writes at
      all; the status is the job's reason_code — the OI-29 discoverability surface).
    * ``draft.lint_ok`` is False                       -> file a deduped ``page_diff``
      (``ref.basis='lint'``, carrying the bounded lint detail — fix 5), keep prior
      current -> LINT_FAILED (a duplicate hash -> SKIP).
    * diff gate fires                                  -> insert ``page_revisions``
      (``diff_flagged=true``) WITHOUT bumping ``current_rev``; deduped ``page_diff``
      (``ref.basis='diff_gate'``) -> DIFF_FLAGGED.
    * else                                             -> insert the next revision, bump
      ``pages.current_rev`` + ``embedding``, and machine-close EVERY open ``page_diff`` on the
      page (``auto_resolve_page_diffs``, ``reason='superseded_by_publish'`` — OI-112) -> PUBLISHED.
      Closing all of them is sound under the M31 lock because ``next_rev = latest_rev + 1``
      strictly exceeds every rev any open item can reference; machine closes carry
      ``status='auto_resolved'``, never ``'decided'`` (invariant 3).
    """
    conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:t))"),
        {"t": str(draft.lock_entity_id)},
    )

    page_id, current_rev, prev_emb, latest_hash, latest_gen, prev_ids = _read_page_state(
        conn, kind=draft.kind, entity_id=draft.entity_id, topic_slug=draft.topic_slug
    )
    latest_rev = _latest_rev(conn, page_id) if page_id is not None else None

    # 1d-floor (2b, session-39 Package 2 §3). FIRST branch after the authoritative re-read, so a
    # floored draft can reach NO other branch — most importantly not 1b (same_hash + empty
    # markdown -> enqueue_regen_pages), which would requeue a job prepare will floor again and
    # spin forever (AM-1); branch 1b additionally carries its own `not draft.floored` guard so
    # the invariant survives a future reordering.
    #
    # ZERO writes, deliberately: no pages row is fabricated for a floored first birth, and an
    # EXISTING published page is left EXACTLY as it is — keep-last-projection. Downward crossing
    # (reextract deleting claims below the floor) therefore freezes the last projection rather
    # than retiring it; retirement stays exclusively OI-197's `page_input_missing` path. The
    # pages-are-projections tension this creates (a published page whose projection would now be
    # floored) is a recorded, accepted ruling — the page re-freshes on the next upward-crossing
    # enqueue. The distinct status becomes the job's reason_code (OI-29 discoverability).
    #
    # K3 lane L6: the status is the draft's floor ending (today's, or the graph's two); with
    # [graph.pages].withdraw_on_nonpublish on, commit_regen then takes a published page OFF (RC-1, R-147-77) instead of
    # keeping its last projection.
    if draft.floored:
        return RegenOutcome(status=draft.floor_ending, page_id=page_id, rev=None)

    # 1. Idempotency: latest revision (published OR flagged) already carries this claim store
    #    AND was produced by THIS generator (session-11 fix 4: generator_version is part of the
    #    freshness key — an unchanged store no longer pins a page to a stale generator's output;
    #    a sweep re-enqueue under a NEW generator falls through and re-publishes).
    same_hash = latest_hash is not None and latest_hash == draft.new_hash
    # A FORCED draft (RegenDraft.forced) was rendered on purpose at an unchanged key — it falls through to the
    # stale-prepare guard, the lint / diff gate and the publish path below, exactly like a draft whose key moved.
    # A STALE-CITATIONS draft (OI-1138 F3, RegenDraft.stale_citations) passes the same way: prepare found the
    # published revision citing ids the fresh projection no longer resolves, so the unchanged key is not freshness.
    if (
        same_hash
        and latest_gen == GENERATOR_VERSION
        and current_rev
        and not draft.forced
        and not draft.stale_citations
    ):
        # OI-74: render-free — the claim store is unchanged under this generator.
        # (`current_rev` guard: a RETIRED page — current_rev=0 with revisions, OI-197 —
        # falls through so the unmerge regen actually REPUBLISHES; see prepare's twin.)
        return RegenOutcome(status="skipped_unchanged", page_id=page_id, rev=None)

    # 1b. Render-free coalescing draft under a generator mismatch (mixed-version window: an
    #     older worker's prepare coalesced against its own GENERATOR_VERSION, a newer worker
    #     commits). There is no markdown to publish — publishing would pin an EMPTY page — so
    #     skip and requeue a fresh regen that re-renders under THIS generator.
    if (
        same_hash
        and not draft.markdown
        and not draft.no_citable_content
        and not draft.open_page_diff_skip  # 1d drafts: render-free BY DESIGN, never requeue (see 1d)
        and not draft.floored  # 2b drafts: render-free BY DESIGN too (AM-1) — see 1d-floor above
        and not draft.stale_citations  # F3 drafts were rendered (or are R5 / no-citable), never coalescing ones
    ):
        from km.synth.regen_pages import enqueue_regen_pages  # lazy: avoids import cycle

        enqueue_regen_pages(conn, [draft.lock_entity_id])
        # OI-74: render-free — an old worker's coalescing draft under a generator mismatch.
        return RegenOutcome(status="skipped_generator_requeue", page_id=page_id, rev=None)

    # 1a. Stale-prepare guard (M31 latest-state-wins, NOT last-committer-wins): the page's latest
    #     revision advanced between this job's prepare() read (which recorded that hash in
    #     ``prev_hash_seen``) and now — another regen committed under the lock in between — so this
    #     draft was rendered against a SUPERSEDED claim-store view. Publishing it would clobber the
    #     newer projection with an older one, so do NOT publish. This also fences a render-free
    #     coalescing skip draft (prepare skipped the render because prev_hash_seen == new_hash) from
    #     ever reaching a publish path with empty markdown once the page has moved on. Requeue a
    #     fresh regen so the CURRENT store is re-projected by a clean prepare (guarantees
    #     latest-state-wins regardless of commit interleaving); the fresh nonce keeps the M15 index
    #     from suppressing it against this in-flight job. ``prev_hash_seen is None`` means prepare
    #     observed NO revision (first birth) — nothing to be stale against, so let the
    #     publish/first-birth paths run. OI-1339: unless a revision is there now. The job that wrote it may
    #     have read the newer store, and pages are rendered side by side: an older first draft must not publish
    #     over it.
    born_since = draft.first_revision and latest_hash is not None
    if draft.prev_hash_seen != latest_hash and (draft.prev_hash_seen is not None or born_since):
        from km.synth.regen_pages import enqueue_regen_pages  # lazy: avoids import cycle

        enqueue_regen_pages(conn, [draft.lock_entity_id])
        # OI-74: MAY have rendered — the draft was built against a since-superseded store view
        # and is discarded (a fresh regen re-projects the current store).
        return RegenOutcome(status="skipped_stale_prepare", page_id=page_id, rev=None)

    # 1a-F3. OI-1138 F3 (review m-2): a STALE-CITATIONS draft was decided against ONE revision, the dirty current =
    #     latest one prepare linted (``prev_rev_seen``). Its key did not move, so the hash guard 1a cannot see another
    #     regen that published (or diff-flagged) a revision at the same key in between; two such prepares of one page
    #     would then both publish. Any revision inserted since was rendered from the store and linted against it, so
    #     discard this draft and requeue: the fresh prepare skips render-free, or renders against the newer state.
    if draft.stale_citations and latest_rev != draft.prev_rev_seen:
        from km.synth.regen_pages import enqueue_regen_pages  # lazy: avoids import cycle

        enqueue_regen_pages(conn, [draft.lock_entity_id])
        return RegenOutcome(status="skipped_stale_prepare", page_id=page_id, rev=None)

    # 1d. OI-181 R5: prepare already found an open no-publish page_diff at this hash filed by
    #     THIS generator and returned render-free (the free twin of branch 2b below). It is
    #     handled HERE — after the stale-prepare guard (latest-state-wins still wins: if the
    #     page moved on, requeue). Branch 1b sits textually above but excludes these drafts via
    #     its `not draft.open_page_diff_skip` guard — that guard, not position, is what stops
    #     1b from seeing empty markdown, requeueing, and spinning forever on a job prepare will
    #     skip again. Distinct status so the two skips stay separable: 2b ALWAYS paid for a
    #     render, this one never did.
    if draft.open_page_diff_skip:
        return RegenOutcome(status="skipped_open_page_diff_prepare", page_id=page_id, rev=None)

    # 1c. Session-11 fix 1: nothing citable AND nothing mechanical — no revision, no page_diff
    #     (nothing here is human-actionable: the fix is upstream extraction attaching claims),
    #     no pages row fabricated. The outcome status becomes the job's reason_code — the
    #     discoverability surface (OI-29): `SELECT count(*) FROM km.jobs WHERE stage =
    #     'regen_pages' AND reason_code = 'no_citable_content'` quantifies the cohort. The page
    #     re-renders normally as soon as the claim store gives it content (hash changes).
    #
    #     OI-245 RESIDUAL (S54 live re-demonstration): "writes nothing" was right for a page that
    #     was NEVER published and wrong for one that IS. Quarantining `kv880s-datasheet-en.md`
    #     enqueued regen for the 3 entities carrying its claims (the OI-245 fix), all 3 jobs
    #     returned `no_citable_content` — and all 3 pages went on serving their 08-24 revisions
    #     naming the KV-880S. FR-I12 excludes quarantined material from synthesis, so a LIVE page
    #     whose projection has gone empty must be RETIRED, exactly as the OI-197
    #     `page_input_missing` path retires one: `current_rev = 0` + `embedding = NULL` (out of
    #     the page ANN arm, unpublished for every "published" read), `page_revisions` rows LEFT
    #     INTACT — invariant 2: the projection is retired, not the record of it.
    #
    #     Distinct reason_code so the census can tell a never-published no-op from a live
    #     retirement, and so `retired_no_citable_content` is countable on its own (OI-29). NOT
    #     accompanied by an auto-close of the page's review items: unlike OI-197's permanently
    #     dead target, this is REVERSIBLE — un-quarantine enqueues a regen that re-renders and
    #     republishes (branch 1's `current_rev` guard lets a retired page fall through to the
    #     publish path). The retire rides this same transaction as the job-state transition.
    if draft.no_citable_content:
        if page_id is not None and current_rev:
            from km.synth.regen_pages import retire_page  # lazy: avoids import cycle

            retire_page(conn, page_id)
            log.info(
                "regen: RETIRED page %s — projection went empty while published (OI-245)",
                page_id,
            )
            return RegenOutcome(status="retired_no_citable_content", page_id=page_id, rev=None)
        return RegenOutcome(status="no_citable_content", page_id=page_id, rev=None)

    # 2b. No-publish re-run dedupe: a lint failure OR an overview overflow (OI-92) inserts no
    #     revision, so the latest hash is still the prior published one — if a live page_diff for
    #     this exact hash already exists (from a prior degraded/failed run) -> skip (no churn).
    if (
        (not draft.lint_ok or draft.overview_overflow)
        and page_id is not None
        and _covering_page_diff_exists(conn, page_id, draft.new_hash)
    ):
        # OI-74: ALWAYS rendered — this branch is reached only AFTER prepare_regen already
        # rendered (up to lint_regen_max+1 model calls); the render is discarded because an open
        # page_diff for this exact hash already exists. This is the ONLY skip that costs LLM, which
        # is why it is labelled distinctly (the measurement instrument for real render amplification).
        if not draft.lint_ok:
            _mark_repair_tried(conn, page_id, draft.new_hash)
        return RegenOutcome(status="skipped_open_page_diff", page_id=page_id, rev=None)

    # AL-6.4 (K3 lane L6; PLAN-W11DEL r1; W11-DEL A3.7): THE STALE DRAFT. Under the lock, every row a draft that would
    # write a revision cites must still exist: a draft prepared before a removal (or a teardown, a merge) and committed
    # after it would otherwise publish citations of rows that are gone, at a moment no removal rule can see. Dropped and
    # queued again, as a stale prepare is; nothing is written, no page row is fabricated. Existence only (see
    # km.synth.citations): the fresh prepare projects only rows that exist, so the requeue cannot spin. What a draft
    # can cite is its projection's pool (the lint admits no other marker), so the pool is read, not the markdown.
    if draft.lint_ok and not draft.overview_overflow and draft.markdown:
        cites = Citations.of(
            claim_ids=draft.contributing_claim_ids,
            relation_ids=draft.relation_ids,
            cluster_ids=draft.cluster_ids,
        )
        if (
            cites and unresolvable(conn, cites, existence_only=True)
        ) or _written_from_another_description(conn, draft):
            from km.synth.regen_pages import enqueue_regen_pages  # lazy: avoids import cycle

            enqueue_regen_pages(conn, [draft.lock_entity_id])
            return RegenOutcome(status="skipped_stale_draft", page_id=page_id, rev=None)

    # OI-1276: the subject may have become a holder, retired or merged since prepare. Asked again by prepare's own rule
    # under the lock, before anything is written; the page ends as a target prepare itself finds without a page.
    if draft.kind == "entity" and (
        draft.entity_id is None
        or page_subject(conn, draft.entity_id, page_levers(cfg).terms) is None
    ):
        from km.synth.regen_pages import end_unprojectable  # lazy: avoids import cycle

        end_unprojectable(conn, page_id)
        return RegenOutcome(status="page_input_missing", page_id=page_id, rev=None)

    # Ensure a pages row exists (first birth) so every write path has a page_id anchor.
    if page_id is None:
        page_id = _create_page(conn, draft)

    # 2c §4.2: compute the gate's two inputs ONCE and persist them onto EVERY page_diff this
    # commit may file, whatever the basis. Without them a filed item records only THAT the gate
    # fired, never how hard — and the auto-close policy has to reason over the magnitude. Lint
    # drafts DO carry an embedding (the embed is skipped only on overview overflow, where the
    # cosine is correctly null), so all three bases get real numbers where real numbers exist.
    cosine, claim_delta = diff_metrics(
        prev_emb, list(draft.embedding), prev_ids, set(draft.contributing_claim_ids)
    )
    # OI-226: the THIRD input. `claim_delta` is relation-BLIND — relations carry no contributing
    # claim, so an added/dropped/re-predicated edge leaves it at 0 and a magnitude-based
    # auto-close reads the revision as prose-only (the session-39 sample failed 14/50 on exactly
    # that). `relation_delta` re-derives the edge-set move from the PUBLISHED revision's stored
    # claim_set_hash (= projection_hash, which folds the edge tokens in), so no column is added.
    metrics = (
        cosine,
        claim_delta,
        relation_delta(
            prev_ids,
            _published_projection_hash(conn, page_id, current_rev),
            draft.relation_tokens,
            new_advisory_tokens=draft.advisory_tokens,
        ),
    )

    # 2a. OI-92 overview overflow: PRECEDES lint/diff handling. The overview call overflowed the
    #     model window even under the Layer-1 budget (a config>server mismatch), so the overview
    #     is empty. Publishing it would PIN an empty-overview revision at this claim_set_hash
    #     (markdown-independent), permanently skipping every future regen — it could never heal.
    #     Instead mirror the lint_failed no-publish shape: keep the prior current revision, file a
    #     deduped page_diff (basis='overview_degraded' — the OI-29 discoverability signal + the
    #     human-review queue entry), and stay re-renderable on the next enqueue (e.g. after the
    #     window is bumped). NOT pinned.
    if draft.overview_overflow:
        if not _covering_page_diff_exists(conn, page_id, draft.new_hash):
            _file_page_diff(conn, page_id, draft, basis="overview_degraded", metrics=metrics)
        return RegenOutcome(status="overview_degraded", page_id=page_id, rev=None)

    # 2. Citation-lint failure: keep the prior current revision, file a deduped page_diff.
    if not draft.lint_ok:
        _file_page_diff(conn, page_id, draft, basis="lint", metrics=metrics)
        return RegenOutcome(status="lint_failed", page_id=page_id, rev=None)

    # 3. Diff gate: big embedding swing with little/no new evidence -> flag, do not publish.
    #    prev_ids / new_ids are the TRUE contributing-claim sets (migration 0006): the prior
    #    published revision's stored set vs draft.contributing_claim_ids (feeds claim_set_hash).
    new_ids = set(draft.contributing_claim_ids)
    next_rev = (latest_rev or 0) + 1
    if diff_flagged(prev_emb, list(draft.embedding), prev_ids, new_ids, cfg.toml):
        _insert_revision(conn, page_id, next_rev, draft, diff_flagged=True)
        if not _covering_page_diff_exists(conn, page_id, draft.new_hash):
            _file_page_diff(conn, page_id, draft, basis="diff_gate", metrics=metrics)
        return RegenOutcome(status="diff_flagged", page_id=page_id, rev=next_rev)

    # 4. Publish: insert the next revision, advance the current pointer + page embedding.
    _insert_revision(conn, page_id, next_rev, draft, diff_flagged=False)
    conn.execute(
        text(
            "UPDATE km.pages SET current_rev = :rev, embedding = CAST(:emb AS vector)"
            " WHERE page_id = :pid"
        ),
        {"rev": next_rev, "emb": _vector_literal(draft.embedding), "pid": page_id},
    )
    # OI-112: this publish supersedes EVERY open page_diff on the page. Closing ALL of them
    # (not only the same-hash one) is sound here and ONLY here: the write holds the M31 per-
    # entity advisory lock and publishes next_rev = latest_rev + 1, so every open item on the
    # page necessarily references a revision strictly older than the one just published (or no
    # revision at all — a lint/overview_degraded item files none). Machine closes carry
    # status='auto_resolved' + decided_by='system:regen', NEVER 'decided' (invariant 3). If a
    # future repair path ever publishes a NON-maximal rev, this reasoning breaks — revisit then
    # (publish_page_diff's mirror monotonicity guard, api/review.py, would break in tandem).
    auto_resolve_page_diffs(
        conn,
        page_id,
        rev=next_rev,
        claim_set_hash=draft.new_hash,
        reason="superseded_by_publish",
        actor="system:regen",
    )
    return RegenOutcome(status="published", page_id=page_id, rev=next_rev)


# --------------------------------------------------------------------------- DB helpers
def _read_page_state(conn: Connection, *, kind: str, entity_id, topic_slug):
    """(page_id, current_rev, prev_embedding, latest_rev_hash, latest_rev_generator,
    prev_contributing_ids) or Nones.

    ``prev_embedding`` / ``prev_contributing_ids`` describe the CURRENT PUBLISHED revision (the
    diff gate compares against it — the TRUE contributing-claim set persisted by migration 0006);
    ``latest_rev_hash`` + ``latest_rev_generator`` are the MAX-rev revision's hash AND
    generator_version stamp (published OR flagged) — together the authoritative freshness/
    idempotency key (BLOCKER 2 + session-11 fix 4: a matching hash under a DIFFERENT generator
    is NOT fresh, so a sweep re-enqueue after a composer/prompt fix re-renders and heals).
    ``prev_contributing_ids`` is an empty set at first birth.
    """
    if kind == "entity":
        row = (
            conn.execute(
                text(
                    "SELECT page_id, current_rev, embedding::text AS emb"
                    " FROM km.pages WHERE kind = 'entity' AND entity_id = :e"
                ),
                {"e": entity_id},
            )
            .mappings()
            .first()
        )
    else:
        row = (
            conn.execute(
                text(
                    "SELECT page_id, current_rev, embedding::text AS emb"
                    " FROM km.pages WHERE kind = 'topic' AND topic_slug = :s"
                ),
                {"s": topic_slug},
            )
            .mappings()
            .first()
        )

    if row is None:
        # ``prev_contributing_ids`` is an EMPTY SET at first birth, never None — the diff
        # gate takes an Iterable[str] and only short-circuits on ``prev_embedding is None``.
        return None, 0, None, None, None, set()

    page_id = row["page_id"]
    current_rev = row["current_rev"]
    prev_emb = _parse_vector(row["emb"]) if current_rev else None

    latest = (
        conn.execute(
            text(
                "SELECT claim_set_hash, generator_version FROM km.page_revisions"
                " WHERE page_id = :p ORDER BY rev DESC LIMIT 1"
            ),
            {"p": page_id},
        )
        .mappings()
        .first()
    )
    latest_hash = latest["claim_set_hash"] if latest else None
    latest_gen = latest["generator_version"] if latest else None

    prev_ids: set[str] = set()
    if current_rev:
        stored = conn.execute(
            text(
                "SELECT contributing_claim_ids FROM km.page_revisions"
                " WHERE page_id = :p AND rev = :r"
            ),
            {"p": page_id, "r": current_rev},
        ).scalar_one_or_none()
        if stored:
            prev_ids = set(stored)

    return page_id, current_rev, prev_emb, latest_hash, latest_gen, prev_ids


def _published_projection_hash(conn: Connection, page_id, current_rev) -> str | None:
    """The CURRENT PUBLISHED revision's stored ``claim_set_hash``, or None when there is none.

    OI-226: that hash is ``projection_hash`` — ``claim_set_hash(contributing ∪ relation tokens)``
    — so it is the prior revision's commitment to its EDGE set, and re-hashing its stored claim
    ids (``prev_ids``, read by ``_read_page_state`` from the SAME revision) against a draft's
    tokens recovers whether the edges moved. Kept out of ``_read_page_state`` so that helper's
    shape stays as callers/tests pin it; one index-backed read on the ``(page_id, rev)`` PK,
    taken on every ``commit_regen`` that has a ``current_rev`` (it duplicates the PK lookup
    ``_read_page_state`` already performs — a deliberate trade for that helper's pinned shape).
    """
    if page_id is None or not current_rev:
        return None
    return conn.execute(
        text("SELECT claim_set_hash FROM km.page_revisions WHERE page_id = :p AND rev = :r"),
        {"p": page_id, "r": current_rev},
    ).scalar_one_or_none()


def _current_revision_unresolved_markers(
    conn: Connection, page_id, current_rev, resolvable: ResolvableIds
) -> tuple[str, ...]:
    """OI-1138 F3: the markers of the CURRENT published revision that do not resolve against ``resolvable`` (the
    fresh projection's pool), read only when that revision is also the page's LATEST revision; else ``()``.

    ``km.synth.lint.unresolved_markers`` is the unresolved part of ``citation_lint``: the guard and ``pages.lint_spot``
    agree exactly on the UNRESOLVED class (same helper, same projection, same pool). The alarm's other hard class,
    an unknown-kind token outside a stale relation bullet, is lint_spot-only: it is a property of the stored markdown
    and moves at an unchanged key only through a neighbour's ``canonical_name``, which no ``src/km`` writer changes.

    Read only when current = latest. When a later revision exists, it is a diff-flagged one at this key, awaiting
    the human ``page_diff`` decision (M4). Re-rendering there would add another flagged revision on every regen
    event, so the skip keeps its old behaviour.

    One read keyed on the ``(page_id, rev)`` primary key, plus a ``max(rev)`` probe on the same index. Taken only
    on the same-key skip path, after the projection was already built. Writes nothing (prepare is read-only,
    Global 8).
    """
    markdown = conn.execute(
        text(
            "SELECT markdown FROM km.page_revisions"
            " WHERE page_id = :p AND rev = :r"
            "   AND rev = (SELECT max(rev) FROM km.page_revisions WHERE page_id = :p)"
        ),
        {"p": page_id, "r": current_rev},
    ).scalar_one_or_none()
    if not markdown:
        return ()
    return unresolved_markers(markdown, resolvable)


def _latest_rev(conn: Connection, page_id) -> int | None:
    return conn.execute(
        text("SELECT max(rev) FROM km.page_revisions WHERE page_id = :p"),
        {"p": page_id},
    ).scalar_one_or_none()


def page_id_for_target(conn: Connection, *, kind: str, entity_id, topic_slug):
    """The ``km.pages`` row id for an entity/topic regen target, or ``None`` if no page exists.

    OI-112: ``regen_pages.commit`` needs the page anchor to close its open ``page_diff`` items
    when the target is no longer projectable (the ``prepare`` phase raised ``PageInputMissing``,
    so it never produced a ``RegenDraft.page_id``). Mirrors ``_read_page_state``'s two branches
    but without the revision reads it does not need.
    """
    if kind == "entity":
        return conn.execute(
            text("SELECT page_id FROM km.pages WHERE kind = 'entity' AND entity_id = :e"),
            {"e": entity_id},
        ).scalar_one_or_none()
    return conn.execute(
        text("SELECT page_id FROM km.pages WHERE kind = 'topic' AND topic_slug = :s"),
        {"s": topic_slug},
    ).scalar_one_or_none()


def auto_resolve_page_diffs(
    conn: Connection,
    page_id,
    *,
    rev: int | None,
    claim_set_hash: str | None,
    reason: str,
    actor: str,
) -> int:
    """Machine-close every OPEN ``page_diff`` on ``page_id``; audit it. Returns the count closed.

    OI-112 (invariant 3 — humans adjudicate; machine closes must NEVER masquerade as a human
    decision): closed items get a DISTINCT ``status='auto_resolved'`` (not ``'decided'``),
    ``decided_by`` = a ``system:*`` actor, and a ``decision`` jsonb carrying the ``reason`` and
    the superseding ``rev`` (``None`` when the target is simply gone). A single
    ``km.audit_log`` row (``action='page_diff.auto_resolve'``) is written IFF at least one item
    closed, carrying the closed count + a bounded id list so a revert can reopen them. ``status``
    is plain ``text`` with no CHECK and every read site is param-driven or a ``GROUP BY``, so the
    new value is additive; ``_require_open`` (api/review.py) correctly 409s on it.

    Two callers, two rules:
      * ``commit_regen``'s PUBLISH branch closes ALL open items on the page — sound because the
        write happens under the M31 per-entity advisory lock and publishes
        ``next_rev = latest_rev + 1``, so every open item necessarily references a revision
        strictly older than the one just published (or no revision at all).
      * ``regen_pages.commit`` closes the page's items when the target no longer projects
        (merged entity / dead topic slug) — no future regen can ever heal them and
        ``publish_page_diff`` 422s a lint item, so nothing else can close them.
    """
    rows = conn.execute(
        text(
            "UPDATE km.review_items SET status = 'auto_resolved', decided_by = :by,"
            " decided_at = now(), decision = CAST(:d AS jsonb)"
            " WHERE kind = 'page_diff' AND status = 'open' AND ref->>'page_id' = :pid"
            " RETURNING item_id"
        ),
        {
            "by": actor,
            "d": json.dumps(
                {
                    "action": "auto_resolved",
                    "reason": reason,
                    "rev": rev,
                    "claim_set_hash": claim_set_hash,
                }
            ),
            "pid": str(page_id),
        },
    ).fetchall()
    if rows:
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"
            ),
            {
                "a": actor,
                "ac": "page_diff.auto_resolve",
                "r": json.dumps(
                    {
                        "page_id": str(page_id),
                        "rev": rev,
                        "reason": reason,
                        "closed": len(rows),
                        "item_ids": [str(r[0]) for r in rows[:200]],
                    }
                ),
            },
        )
    return len(rows)


def _create_page(conn: Connection, draft: RegenDraft):
    return conn.execute(
        text(
            "INSERT INTO km.pages (kind, entity_id, topic_slug, current_rev)"
            " VALUES (:kind, :e, :s, 0) RETURNING page_id"
        ),
        {"kind": draft.kind, "e": draft.entity_id, "s": draft.topic_slug},
    ).scalar_one()


def _insert_revision(
    conn: Connection, page_id, rev: int, draft: RegenDraft, *, diff_flagged: bool
) -> None:
    # K3 lane L6 (DESIGN-KG 1.6 (iv), MG-7; PLAN-W11DEL AL-6.8): EVERY new revision records the relation ids it shows
    # (an empty list = none; NULL is left to revisions written before MG-7: "not recorded"); the standing clauses and
    # the generator's engine root when the graph's page writer computed them (else NULL).
    conn.execute(
        text(
            "INSERT INTO km.page_revisions"
            " (page_id, rev, markdown, claim_set_hash, generator_version, diff_flagged,"
            "  contributing_claim_ids, contributing_relation_ids, standing_clauses, generator_root)"
            " VALUES (:p, :rev, :md, :hash, :gen, :flag, CAST(:cids AS text[]), CAST(:rids AS uuid[]),"
            "  CAST(:clauses AS text[]), :root)"
        ),
        {
            "p": page_id,
            "rev": rev,
            "md": draft.markdown,
            "hash": draft.new_hash,
            "gen": GENERATOR_VERSION,
            "flag": diff_flagged,
            "cids": list(draft.contributing_claim_ids),
            "rids": list(draft.relation_ids),
            "clauses": None if draft.standing_clauses is None else list(draft.standing_clauses),
            "root": draft.generator_root,
        },
    )


#: 2d site 5 (session-39 Package 2 §1.4): the status classes a page_diff dedupe probe treats as
#: COVERING its (page_id, claim_set_hash). ``open`` plus MACHINE closes.
#:
#: Both probes used to match ``status='open'`` only, so a machine close (2c's
#: ``system:page_diff_autoclose``, ``system:review-hygiene``) removed the suppressor and the
#: next enqueue re-rendered (paid km-generate), failed identically and re-filed the SAME item —
#: a permanent ping-pong with model cost (MF-4). The refile condition is STRUCTURAL, not
#: temporal: both probes key on ``(page_id, claim_set_hash)`` (the prepare-side one also on
#: ``generator_version`` + a no-publish basis), so a hash change (the claim store moved) or a
#: generator change (the healing path) does not match the closed row and re-renders/re-files
#: normally. ``system:regen`` closes were filed at an OLDER hash and never match a current-hash
#: probe; ``target_not_projectable`` closes belong to retired pages that no longer enqueue — so
#: the widening bites precisely the same-hash 2c / review-hygiene rows, which is the intent.
#:
#: HUMAN ``keep_page_diff`` decisions (``status='decided'``) keep today's semantics: the next
#: same-hash regen re-files. Changing that is a separate policy call.
_COVERING_STATUS_SQL = (
    "(status = 'open' OR (status = 'auto_resolved' AND decided_by LIKE 'system:%'))"
)


def _covering_page_diff_exists(conn: Connection, page_id, claim_set_hash_value: str) -> bool:
    """A page_diff review already COVERS (page_id, claim_set_hash) — the dedupe key.

    "Covers" = open OR machine-closed (``_COVERING_STATUS_SQL``). Named ``_open_…`` until
    session 39; the outcome status labels it feeds (``skipped_open_page_diff``) are deliberately
    left alone — they are measurement labels with dashboards and queries on them.
    """
    found = conn.execute(
        text(
            "SELECT 1 FROM km.review_items"
            " WHERE kind = 'page_diff' AND " + _COVERING_STATUS_SQL + ""
            "   AND ref->>'page_id' = :pid AND ref->>'claim_set_hash' = :hash LIMIT 1"
        ),
        {"pid": str(page_id), "hash": claim_set_hash_value},
    ).first()
    return found is not None


#: OI-181 R5: the no-publish page_diff bases — the ONLY ones commit_regen's 2b branch can
#: discard a render for. 'diff_gate' is deliberately absent (see prepare_regen's comment).
_NO_PUBLISH_DIFF_BASES = ("lint", "overview_degraded")


def _covering_no_publish_page_diff_at_this_generator(
    conn: Connection, page_id, claim_set_hash_value: str
) -> bool:
    """A COVERING lint/overview page_diff at (page_id, hash) filed by the CURRENT generator.

    The prepare-side (render-free) half of the dedupe (OI-181 R5). Deliberately NARROWER than
    ``_covering_page_diff_exists``: generator-scoped, so a diff filed by an older generator
    cannot suppress the re-render that heals the page; and basis-scoped to the no-publish bases,
    so a ``diff_gate`` item never costs a real (flagged) revision. "Covering" widened in session
    39 to include machine closes — see ``_COVERING_STATUS_SQL``.

    Served by ``review_items_page_diff_open_page_idx`` (migration 0020) for the open arm and
    ``review_items_page_diff_autoresolved_page_idx`` (migration 0030) for the machine-closed arm
    — the planner BitmapOrs the two disjoint partials; the extra ``ref`` predicates are heap
    filters over that page's few items."""
    found = conn.execute(
        text(
            "SELECT 1 FROM km.review_items"
            " WHERE kind = 'page_diff' AND " + _COVERING_STATUS_SQL + ""
            "   AND ref->>'page_id' = :pid AND ref->>'claim_set_hash' = :hash"
            "   AND ref->>'generator_version' = :gen"
            "   AND ref->>'basis' = ANY(CAST(:bases AS text[]))"
            # OI-1338: an item filed before the prose repair existed covers nothing: the render it would save now
            # publishes. An item this code files carries the key, so an unrepairable page is still not re-rendered.
            "   AND (ref->>'basis' <> 'lint' OR (ref->>'repair_tried')::boolean IS TRUE) LIMIT 1"
        ),
        {
            "pid": str(page_id),
            "hash": claim_set_hash_value,
            "gen": GENERATOR_VERSION,
            "bases": list(_NO_PUBLISH_DIFF_BASES),
        },
    ).first()
    return found is not None


#: Session-11 fix 5: bounds on the lint detail persisted into a page_diff ref — enough to
#: diagnose (which markers, which sentences) without dumping whole pages into review_items.
_LINT_DETAIL_MAX_MARKERS = 50
_LINT_DETAIL_MAX_SENTENCES = 30
_LINT_DETAIL_SENTENCE_CHARS = 400


def _mark_repair_tried(conn: Connection, page_id, claim_set_hash_value: str) -> None:
    """OI-1338: this render could not be repaired either, so the item an older build filed for it covers the next one."""
    conn.execute(
        text(
            "UPDATE km.review_items SET ref = ref || '{\"repair_tried\": true}'::jsonb"
            " WHERE kind = 'page_diff' AND " + _COVERING_STATUS_SQL + ""
            "   AND ref->>'page_id' = :pid AND ref->>'claim_set_hash' = :hash"
            "   AND ref->>'basis' = 'lint' AND NOT ref ? 'repair_tried'"
        ),
        {"pid": str(page_id), "hash": claim_set_hash_value},
    )


def _file_page_diff(
    conn: Connection,
    page_id,
    draft: RegenDraft,
    *,
    basis: str,
    metrics: tuple[float | None, int, int | None] | None = None,
) -> None:
    """Open a page_diff review item. ``basis`` + ``claim_set_hash`` live in ``ref`` (minor 9).

    Impact (C2 discoverability): a page_diff is filed with a NON-ZERO impact derived from
    the page's provenance breadth = ``len(draft.contributing_claim_ids)`` (the count of
    grounded claims backing the page), floored at 1. The review queue sorts ``impact DESC``,
    so the previously hardcoded ``0`` sent every page_diff to the very bottom — below every
    other kind — where a low-priority one could fall off a bounded listing window and become
    unreachable (the >500-open-items gap). Provenance breadth is a defensible priority proxy
    (a page grounded in more claims affects more of the corpus) and is already carried on the
    draft, so no extra read is needed. It stays a within-kind ordering signal — page_diff auth
    and the diff/lint decision are unchanged.

    Session-11 fix 5 (OI-29 class — silent degradations must be discoverable): the ref now
    persists ``generator_version`` (which generator produced the failure) and, for a ``lint``
    basis, the bounded failure detail — ``unresolved_markers`` / ``uncited_sentences`` plus
    their TRUE totals. Root-causing the 83.8% lint-failure cohort required live re-rendering
    because this detail was thrown away; it is now one SQL query over ``review_items.ref``.
    """
    impact = max(1, len(draft.contributing_claim_ids))
    ref = {
        "basis": basis,
        "claim_set_hash": draft.new_hash,
        "page_id": str(page_id),
        "kind": draft.kind,
        "entity_id": None if draft.entity_id is None else str(draft.entity_id),
        "topic_slug": draft.topic_slug,
        "generator_version": GENERATOR_VERSION,
        # 2c §4.2: the diff gate's own two inputs, persisted for EVERY basis. `cosine` is null
        # when there was nothing to compare (first birth, or the overview-overflow path that
        # skips the embed); `claim_delta` is always a real number. Additive jsonb keys — no
        # migration, no reader breakage — and the ONLY evidence a magnitude-based auto-close
        # policy can use. Items filed BEFORE this landed carry neither key, which is exactly
        # how the auto-close pass excludes the pre-existing backlog (`ref ? 'claim_delta'`).
        "cosine": None if metrics is None else metrics[0],
        "claim_delta": None if metrics is None else metrics[1],
        # OI-226: the relation-aware third input. 0 = the edge set is PROVABLY unchanged;
        # 1 = it moved (or the move is not attributable — fail-safe); null = nothing to compare
        # (first birth). The 2c auto-close predicate requires an explicit 0, so a null or a 1
        # keeps the item human.
        "relation_delta": None if metrics is None else metrics[2],
    }
    if basis == "lint":
        ref["repair_tried"] = True  # OI-1338: _covering_no_publish_page_diff_at_this_generator
        ref["unresolved_markers"] = list(draft.lint_unresolved[:_LINT_DETAIL_MAX_MARKERS])
        ref["unresolved_marker_count"] = len(draft.lint_unresolved)
        ref["uncited_sentences"] = [
            s[:_LINT_DETAIL_SENTENCE_CHARS] for s in draft.lint_uncited[:_LINT_DETAIL_MAX_SENTENCES]
        ]
        ref["uncited_sentence_count"] = len(draft.lint_uncited)
        # OI-181 P1: the fabricated-marker-KIND findings, so the class that produced 77.7% of
        # corpus A's blocked pages is one SQL query rather than a markdown re-read.
        ref["unknown_kind_markers"] = list(draft.lint_unknown_kinds[:_LINT_DETAIL_MAX_MARKERS])
        ref["unknown_kind_marker_count"] = len(draft.lint_unknown_kinds)
    conn.execute(
        text(
            "INSERT INTO km.review_items (kind, ref, impact)"
            " VALUES ('page_diff', CAST(:ref AS jsonb), :impact)"
        ),
        {"ref": json.dumps(ref), "impact": impact},
    )


# --------------------------------------------------------------------------- pure helpers
def _vector_literal(vector) -> str:
    """pgvector input literal '[v1,v2,…]' (mirrors km.ingest.embed.vector_literal)."""
    return "[" + ",".join(str(float(v)) for v in vector) + "]"


def _parse_vector(literal: str | None) -> list[float] | None:
    """Parse a pgvector ``::text`` literal '[v1,v2,…]' back to a Python list."""
    if literal is None:
        return None
    body = literal.strip().lstrip("[").rstrip("]")
    if not body:
        return []
    return [float(x) for x in body.split(",")]
