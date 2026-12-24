"""OI-29 — the declarative degradation catalog.

WHY A CATALOG AND NOT MORE STATUS LINES (design §1). Before this module the system
instantiated the silent-degradation class ONCE PER SUBSYSTEM: six *de facto* degradation lines
were bolted onto ``km status``'s ``Pipeline:`` section one open item at a time, each with a
comment apologising for sitting beside queue counters, while a measured inventory found **35
degradation classes across 7 planes** (plus 3 second-order meta-classes) of which **20 were not
surfaced anywhere** — 14 of those already fully persisted and read by nothing. One more bespoke
helper per class is how that state was reached; a catalog is what makes the result a *surface*.

``km status``, the admin API and the frontend render THE SAME catalog, so a class added once
appears in all three and can never again be visible in one place and invisible in another.

THE TWO SHAPES. A registry entry describes a class; it does not decide where the class's state
lives:

* **S (state-shaped)** — the degradation is already durably recorded in its own home table
  (``claims.advisory``, ``doc_regions.status``, ``extraction_passes``…). Its probe reads THAT
  table. It must NEVER also write a ledger row: a second home is a second source of truth, and a
  discoverability system whose own records drift is worse than none.
* **E (event-shaped)** — the degradation leaves no durable state, so it writes one
  ``km.degradations`` row per occurrence (throttled) and its probe reads the ledger.
* **N (persists nothing)** — inventoried, understood, and NOT YET surfaceable: it needs a write
  before a probe can exist. Registered anyway, deliberately — an unsurfaced class that is in the
  catalog is a known gap; one that is not in the catalog is an invisible one.

CLOSED VOCABULARY. ``record()`` refuses a class id that is not registered here, and adding a
class is an edit to this file rather than a drive-by string at a call site. Wave 1's
``degrade.py:74`` already carried the intent — *"Adding a member is an OI-29-design decision,
not a drive-by"* — and this module is where that decision is now made.

TIERS ARE NOT SEVERITIES. ``tier`` is the WORST posture a class may ever render (design §5):
``accepted`` is a risk the owner has signed off with a D-IMPL citation and is displayed
distinctly from a fault, precisely so signed-off risk stays visible without crying wolf. Event
rows carry their own ``severity`` because "one router degrade in 24 h" and "four hundred" are
not the same posture.

AN ACCEPTED RISK MUST CARRY AN END CONDITION, STRUCTURALLY. ``tier='accepted'`` is the one tier
that can be *comfortable*: it renders WARN and never turns a green pre-flight red, which is
exactly the shape that outlives its justification without anyone noticing. So the registration
gate refuses an ``accepted`` class that declares no end condition — either :attr:`expires` (a
date) or :attr:`reversal_triggers` (the conditions that end it). "A compromise with no end
condition" is therefore not a review habit anyone has to remember; it does not build (lane C3,
OI-52). And an :attr:`expires` that has PASSED lifts the tier ceiling to FAIL — a sign-off that
cannot lapse is not a sign-off, it is a permanent grant with an apology attached.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field

__all__ = [
    "DegradationClass",
    "CATALOG",
    "PLANES",
    "SHAPES",
    "TIERS",
    "get",
    "ids",
    "probed_classes",
    "for_plane",
    "probe_fn",
    "sign_off_expired",
    "timeout_ms_for",
]

#: The ledger's ``plane`` vocabulary. ``meta`` is the second-order plane (§2.8): degradations OF
#: the degradation surface itself.
#: ``conversation`` (session 141 P0.4, R-141-1) is the conversational-Ask turn pipeline — an /ask-time plane like
#: ``retrieval``, rendered on the same ``ask degradations`` line (its classes are covered by
#: ``retrieval.router_degraded``); a separate plane because the class id must carry its plane as its prefix.
#: ``model`` and ``extract`` (session 146 lane L1, owner R-146-14 / R-146-16): the serve record's planes — which model is
#: behind an endpoint (``model.*``) and an extraction batch answered by more than one model (``extract.*``). Their
#: classes are declared ONCE by lane L1 (the shared contract) and written only through
#: :mod:`km.common.degradations.models`.
PLANES = (
    "retrieval",
    "conversation",
    "claims",
    "ingest",
    "synth",
    "embed",
    "llm",
    "ops",
    "model",
    "extract",
    "meta",
)

#: E = event-shaped (ledger) · S = state-shaped (probe the existing home) · N = persists nothing.
SHAPES = ("E", "S", "N")

#: The worst posture a class may render. See the module docstring and design §5.1.
TIERS = ("info", "warn", "fail", "accepted")


@dataclass(frozen=True)
class DegradationClass:
    """One silent-degradation class. Data only — probes live in :mod:`.probes`."""

    id: str
    plane: str
    shape: str
    title: str
    tier: str
    #: Where the degradation is durably recorded TODAY. Prose on purpose: this is the field an
    #: operator reads when asking "if I do not trust this line, what do I go look at?".
    persists: str
    oi: str | None = None
    #: Name of the callable in :mod:`km.common.degradations.probes` that answers "what is this
    #: class's posture right now?". ``None`` = inventoried but not yet surfaced.
    probe: str | None = None
    #: ``km status`` line label. Pinned by tests for classes the bring-up checklist asserts on.
    label: str | None = None
    #: Per-probe cost budget (design §3.4). The runner sets ``statement_timeout`` to
    #: :func:`timeout_ms_for` — 2× this unless the row STATES a timeout.
    budget_ms: int | None = None
    #: OI-437: the probe's hard stop in milliseconds, STATED rather than derived. ``None`` keeps
    #: the historical ``2 × budget_ms``. A row states it when the probe splits that envelope
    #: between an exact read and a bounded fallback, because then the number an operator needs
    #: ("how long before this line degrades to a lower bound?") is no longer readable off
    #: ``budget_ms`` alone.
    timeout_ms: int | None = None
    #: Other class ids this class's probe reports on (one line, several classes).
    covers: tuple[str, ...] = ()
    #: True when the writer throttles, i.e. rendered counts are LOWER BOUNDS and every surface
    #: must say so. Design §3.5 rule 2.
    throttled: bool = False
    #: For ``tier='accepted'``: the D-IMPL entry recording the sign-off.
    dimpl: str | None = None
    #: The day the sign-off LAPSES — first-class, not a sentence in a note. Past this date the
    #: tier ceiling lifts to FAIL (see :func:`sign_off_expired` and ``probes._cap_tier``): the
    #: risk is then unjustified rather than accepted (design §5.2 rule 1). Renewal means
    #: RE-MEASURING and rewriting the class's ``evidence``, never editing this date alone.
    expires: _dt.date | None = None
    #: The conditions that END this class — the non-dated form of an end condition. An
    #: ``accepted`` class must carry this or ``expires``; both is better.
    reversal_triggers: tuple[str, ...] = ()
    #: Repo-relative path to the measurement justifying an accepted risk.
    evidence: str | None = None
    #: Where this class is surfaced when it is NOT surfaced by this catalog's own section.
    surfaced_by: str | None = None
    note: str = ""
    #: Populated at registration; never set by hand.
    covered_by: str | None = field(default=None, compare=False)


def _c(**kw: object) -> DegradationClass:
    return DegradationClass(**kw)  # type: ignore[arg-type]


# ===============================================================================================
# The catalog. Ordered by plane, then by the inventory order of design §2 so the two can be
# diffed by eye. Every `fires at` / `persists today` claim here was verified in the tree; when a
# line number is quoted in the design it is deliberately NOT repeated here — line numbers drift
# while class identities do not.
# ===============================================================================================
_CLASSES: tuple[DegradationClass, ...] = (
    # ---------------------------------------------------------------- 2.1 retrieval plane
    _c(
        id="retrieval.router_degraded",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Router degraded to point-only",
        oi="OI-122",
        persists="km.degradations (was: nothing durable before sprint wave 1)",
        probe="ask_degradations",
        label="ask degradations",
        budget_ms=100,
        covers=(
            "retrieval.synthesis_context_degraded",
            "retrieval.phase_mismatch",
            "retrieval.synthesis_context_trimmed",
            "retrieval.synthesis_context_overflow",
            "retrieval.point_context_trimmed",
            "retrieval.tier3_map_failed",
            "retrieval.rerank_translation_failed",
            "retrieval.prompt_identity_unread",
            "retrieval.keyword_llm_failed",
            "retrieval.rerank_identity_refused",
            "retrieval.rerank_input_truncated",
            # session 141 P0.4 (R-141-1): the conversation turn's four classes ride the ask line
            "conversation.interpreter_failed",
            "conversation.carried_source_missing",
            "conversation.history_trimmed",
            "conversation.floor_exceeded",
            # session 141 integration I2 (lane CONSOL C2): Consolidate's two classes ride the same line
            "conversation.consolidate_outline_failed",
            "conversation.consolidate_section_over_budget",
            # Session 147 lane s147-titles2 (R-147-197): the display read of document titles failed open
            "retrieval.title_overlay_degraded",
        ),
        throttled=True,
        note=(
            "The router raised and the answer fell back to the point path. router.path='point' "
            "is then byte-indistinguishable from a genuine point classification, so any "
            "answer-quality measurement scores a synthesis path that never executed."
        ),
    ),
    _c(
        id="retrieval.synthesis_context_degraded",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Synthesis context read failed; answer degraded to point-only",
        oi="OI-122",
        persists="km.degradations",
        throttled=True,
    ),
    _c(
        id="retrieval.title_overlay_degraded",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Document titles not shown; the screens fell back to file names",
        oi="OI-29",
        persists="km.degradations",
        throttled=True,
        note=(
            "Written by km.titles.overlay, the one display read of document titles (R-147-197): a refused [titles] "
            "value in km.toml (detail.where='levers': no title is shown anywhere until it is corrected) or a failed "
            "read of an answer's titles (detail.where='answer': that response named its sources by file name). The "
            "answer, its status and every stored row are unaffected: titles are display only. The detail carries "
            "the exception TYPE name only. Rows are THROTTLED per class, so the count is a LOWER BOUND."
        ),
    ),
    _c(
        id="retrieval.phase_mismatch",
        plane="retrieval",
        shape="E",
        # FAIL, not WARN (design §5.2 rule 1 — measurement invalidation): an ask served while
        # [system].phase != 'retrieval' generated its answer off the INGESTION plane
        # (km-extract-1, km-embed-text-ingestion). Every answer-quality number taken in that
        # window is not comparable to a retrieval-phase number.
        tier="fail",
        title="/ask served off the ingestion plane",
        oi="OI-122",
        persists="km.degradations",
        throttled=True,
    ),
    _c(
        id="retrieval.synthesis_context_trimmed",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Synthesis context trimmed to fit the model window",
        oi="OI-29",
        persists="km.degradations (+ the counts on km.answers.post_check.context_trim)",
        throttled=True,
        note=(
            "composer-v2's token budget dropped whole pages (and, past that, trailing chunks) "
            "to fit km-generate's window. The answer is still cited and still grounded, but it "
            "was composed over LESS than the selection the router and the point path chose — "
            "invisible in the markdown, so it is recorded here. A standing high count means "
            "the pages are outgrowing the window, not that one query was unlucky."
        ),
    ),
    _c(
        id="retrieval.point_context_trimmed",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Point-path context trimmed to fit the model window",
        oi="OI-517",
        persists="km.degradations (+ the counts on km.answers.post_check.context_trim)",
        throttled=True,
        note=(
            "Session 136 lane g3 (owner S117-Q023, 'fund both in Wave 9'). The point path's budget "
            "(session 111 lane r1) dropped TAIL chunks (or, under document-first selection, every "
            "non-first passage first) to fit km-generate's window. The answer is still cited, but it "
            "was composed over LESS than the point path selected. Until this class existed a point "
            "trim rode retrieval.synthesis_context_trimmed with path='point', so km status counted it "
            "on the synthesis line; the ledger payload still carries path='point'."
        ),
    ),
    _c(
        id="retrieval.tier3_map_failed",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Tier-3 map-reduce fell open; the answer was composed over tier 1 only",
        oi="OI-517",
        persists="km.degradations (+ the counts and type names on km.answers.post_check.tier3)",
        throttled=True,
        note=(
            "Session 136 lane g3 (Fable r1 MAJOR-1; R-110-12 tier 3, DARK behind [retrieval.redesign] "
            "tier3_mode). A map call raised, or the remainder block read failed, and tier 3 fell OPEN by "
            "design: the answer is still cited, over tier 1, and the remainder documents are disclosed as "
            "'not read'. That is indistinguishable from tier 3 finding nothing relevant, so it is recorded "
            "here; a standing count means the map serve is failing, not that questions are narrow."
        ),
    ),
    _c(
        id="retrieval.synthesis_context_overflow",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Synthesis compose overflowed the window; answer degraded to point-only",
        oi="OI-29",
        persists="km.degradations (+ km.answers.post_check.synthesis_context_overflow)",
        throttled=True,
        note=(
            "The budget's floor still did not fit (or the estimate under-counted) and the "
            "gateway returned a context-overflow 400. The ask degrades to the point path "
            "rather than 500-ing — the same guaranteed-floor rule as router_degraded — so the "
            "user sees a plausible cited answer with no sign the synthesis layer never ran."
        ),
    ),
    _c(
        id="retrieval.rerank_translation_failed",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Rerank query translation failed; rerank used the original query",
        oi="OI-217",
        persists="km.degradations",
        throttled=True,
        note=(
            "OI-217 lever B translates the normalized query into the other language for the "
            "km-rerank call ONLY. The call fails OPEN by design — a translation fault must "
            "never deny the user an answer — so the fail-open fired: rerank used the original "
            "query. Nothing else discriminates that state: the trace, the scores and the "
            "answer are byte-indistinguishable from the lever being off, so a silently-dead "
            "translation would read as a lever that simply stopped helping."
        ),
    ),
    _c(
        id="retrieval.keyword_llm_failed",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="LLM-keyword leg fell open; today's keyword arm (or the untranslated leg) ran",
        oi="OI-510",
        persists="km.degradations",
        throttled=True,
        note=(
            "Session 113 (owner ruling R-113-3, lane L-KW): with [retrieval.redesign] keyword_mode = 'llm_terms' the "
            "question's <= 3 critical keywords come from one km-generate call and drive a tiered OR search. The leg is "
            "FAIL-OPEN: an exception, the per-ask budget, an unparseable reply or a failed / timed-out leg statement "
            "puts TODAY'S AND arm in the keyword slot, and a failed LLMK+x translation runs the untranslated leg. The "
            "answer is still cited, so a dead keyword path would read only as a keyword slot that quietly stopped "
            "doing what the flip was for."
        ),
    ),
    _c(
        id="retrieval.prompt_identity_unread",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Composer prompt fell back to the default: the served model could not be identified",
        oi="OI-29",
        persists="km.degradations (+ km.answers.post_check.prompt.source)",
        throttled=True,
        note=(
            "The per-endpoint prompt registry (km.common.prompts) asks the gateway which engine "
            "serves the generation alias and that engine which weights it holds. When nothing "
            "answers (identity-unread) or two engines answer for one alias "
            "(identity-ambiguous), the registry composes with the ROLE'S DEFAULT prompt — "
            "fail-safe, and correct — but the model-specific prompt the operator configured is "
            "NOT in force, and the answer is byte-indistinguishable from one composed on a "
            "deliberately unlisted model. The identity is read per PROCESS, so the state lasts "
            "until km-api and the workers are restarted: bring the engine behind the alias up, "
            "then restart. post_check.prompt on each answer names the alias's role, the prompt "
            "that was used and which of the two readings fired."
        ),
    ),
    _c(
        id="retrieval.rerank_identity_refused",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Rerank refused: the weights behind km-rerank match no registered profile",
        # OI-29 (the ledger epic), as retrieval.prompt_identity_unread: the identity refusal is
        # RR row 1 (R-110-7 / D-IMPL-318) and owns no OI of its own. OI-495 is the tokenizer
        # cache (RR row 3), NOT this class.
        oi="OI-29",
        persists="km.degradations",
        throttled=True,
        note=(
            "Session 111 lane rr (D-IMPL-318). The client applies a per-model reranker template "
            "selected by the ENGINE-REPORTED weights root (km.common.rerank_profiles). When the "
            "root cannot be read, two engines answer for the alias, or the root is not in the "
            "code-closed registry, the rerank REFUSES — the only fallback would be scoring the "
            "raw pair, the known-worse arm for a templated model — and the ask fails as "
            "model_unavailable, which on the wire looks exactly like a dead endpoint. This row "
            "is what distinguishes the two: check the serve behind km-rerank (gateway "
            "/model/info route; the stated model, `km models show`) against the registry."
        ),
    ),
    _c(
        id="retrieval.rerank_input_truncated",
        plane="retrieval",
        shape="E",
        tier="warn",
        title="Rerank scored an over-window passage on the part that fits",
        oi="OI-29",
        persists="km.degradations (+ km.retrieval_traces.stages.rerank_model.truncated)",
        throttled=True,
        note=(
            "Session 111 lane rrt, owner ruling R-110-11 (B). A (query, passage) pair exceeded "
            "the served reranker's window (min(profile window, engine max_model_len)), so the "
            "client cut the PASSAGE side with the profile's own tokenizer and scored the part "
            "that fits; the query and the template are never cut. Selection, quoting and "
            "citation still use the FULL passage (provenance is unaffected), but the SCORE "
            "was taken on less than the passage, so a passage whose answer sits past the cut "
            "can rank low. Each trace names the cut chunks with original and kept token "
            "counts. A standing count means the chunker's cap is out of step with the "
            "reranker's tokenizer — the structural fix is the [chunk].cap_tokenizer lever at "
            "the next re-chunk (R-110-11 E)."
        ),
    ),
    _c(
        id="retrieval.citation_stripped",
        plane="retrieval",
        shape="S",
        tier="warn",
        title="Answers served flagged (uncited-stripped / unresolved refs / no content / dialect)",
        oi="OI-29",
        persists=(
            "km.answers.post_check (uncited_sentences / unresolved_refs / zero_assertion / "
            "dialect_markers / citation_ok|ok)"
        ),
        probe="flagged_answers",
        label="flagged answers",
        budget_ms=50,
        note=(
            "An unresolved [n] citation survived the one recompose retry, so the citation was "
            "DELETED from the answer text and the answer served anyway. Nothing read this back: "
            "the system could serve a rising share of citation-stripped answers under a green "
            "status. OI-280 adds the second flagged class to the SAME count: an answer with no "
            "content at all (the bare '[1]' collapse) keeps its text — nothing is strippable — "
            "so `unresolved_refs` is empty and only `post_check.zero_assertion` sees it. "
            "OI-369 adds the third and by far the most common class — the STRIP class: "
            "`citation_ok=false` with a non-empty `uncited_sentences` and an EMPTY "
            "`unresolved_refs` (7 of 31 E-final answers) — plus the OI-216(a) dialect class, "
            "and the line now SPLITS the count by class: one number cannot carry four meanings."
        ),
    ),
    _c(
        id="retrieval.tension_callout_bare",
        plane="retrieval",
        shape="N",
        tier="warn",
        title="Tension callout degraded to a bare marker",
        oi="OI-29",
        persists=(
            "nothing discriminating — answers.tensions_rendered records the surfaced set but "
            "does not distinguish a bare-marker degrade from a resolved callout"
        ),
        note="Needs a discriminator field on the answer row before it can be probed (wave B).",
    ),
    _c(
        id="retrieval.trace_fusion_truncated",
        plane="retrieval",
        shape="S",
        tier="info",
        title="Probe trace fusion list truncated",
        oi="OI-29",
        persists="derived at read time from the stored trace (conservative; never over-claims a rank)",
        note="Degrades PROBE REPORTING, not answers. Informational tier; session B.",
    ),
    # ---------------------------------------------------------------- conversation plane (session 141 P0.4)
    # R-141-1 conversational Ask, DARK behind [conversation].enabled (docs/plans/session-141/conv-ask/DESIGN.md §6, §10).
    # All four are event-shaped and written per turn through km.common.degradations.retrieval.record_warnings (the
    # producers live beside the retrieval ones there); none can fire while the lever is off.
    _c(
        id="conversation.interpreter_failed",
        plane="conversation",
        shape="E",
        tier="warn",
        title="Follow-up interpreter reply unusable; the turn ran as a new aspect",
        oi="OI-789",
        persists="km.degradations (+ the turn's turn_context.interpretation.degraded)",
        throttled=True,
        note=(
            "DESIGN.md §6.2. The interpreter's RECEIVED reply failed to parse or validate against its schema after one "
            "retry, so the turn fell back to new_aspect with standalone = previous standalone query + the user's text. "
            "The answer is still cited, but the system may have misread the follow-up (a drill-down answered as a "
            "fresh question, no carried sources). A transport/5xx/timeout/admission failure is NOT this class: it "
            "propagates as an error frame (OI-122: a dead plane is never papered over)."
        ),
    ),
    _c(
        id="conversation.carried_source_missing",
        plane="conversation",
        shape="E",
        tier="warn",
        title="A carried source no longer resolves; it was dropped from the turn",
        oi="OI-789",
        persists="km.degradations (+ km.conversation_sources / the turn's carried record)",
        throttled=True,
        note=(
            "DESIGN.md §6.3. A drill-down / reshape / consolidate re-reads its carried sources from the store (chunk by "
            "chunk_id, page at its stored rev, claim row); one that no longer resolves (a chunk gone after a "
            "re-ingest) is dropped and its number marked 'source no longer available'. The turn answers from less "
            "than the conversation cited, which nothing else in the answer shows."
        ),
    ),
    _c(
        id="conversation.history_trimmed",
        plane="conversation",
        shape="E",
        # REPORT-ONLY (DESIGN.md §10): the §6.5 shrink order is the DESIGNED response to the hard history cap, so a
        # trim is counted on the ask line but never turns it amber on its own (probes.ask_degradations).
        tier="info",
        title="Conversation history shrunk to fit its cap or the window (report-only)",
        oi="OI-789",
        persists="km.degradations (+ the turn's history decisions in turn_context)",
        throttled=True,
        note=(
            "DESIGN.md §6.5 / §7.1. Older verbatim turns were reduced to question lines, or question lines dropped "
            "oldest first, to fit history_max_tokens or the per-turn budget. The last user text and the focus turn "
            "are never dropped. Report-only: a standing count says conversations are outgrowing the cap, not that "
            "an answer is wrong."
        ),
    ),
    _c(
        id="conversation.floor_exceeded",
        plane="conversation",
        shape="E",
        tier="warn",
        title="A conversation turn's irreducible floor did not fit the window",
        oi="OI-789",
        persists="km.degradations (+ the turn's budget record)",
        throttled=True,
        note=(
            "DESIGN.md §7.1. History was shrunk to its floor, fresh blocks trimmed to fresh_floor and carried blocks "
            "trimmed tail-first, and the reserved floor (question, last user text, focus turn, the fresh floor) still "
            "exceeded the input budget — the composer's floor_exceeded case, met on a conversation turn. The answer "
            "is composed over less than the turn's own floor."
        ),
    ),
    # Session 141 integration I2 (lane CONSOL C2; DARK): Consolidate's two degradations, written per turn through
    # record_warnings from the turn's post warnings (km.conversation.turn._consolidate -> _persist).
    _c(
        id="conversation.consolidate_outline_failed",
        plane="conversation",
        shape="E",
        tier="warn",
        title="Consolidate's outline was unusable; the response fell back",
        oi="OI-790",
        persists="km.degradations (+ the turn's consolidation record: outline.degraded / fallback)",
        throttled=True,
        note=(
            "DESIGN.md §6.8. The outline call's reply failed validation after one retry (and could not be repaired), "
            "so the consolidated response was written by the single call (its input fit; the answer may be "
            "length-cut) or by deterministic sections in conversation order with no headings. The response is still "
            "cited, but it is not organised by topic as designed."
        ),
    ),
    _c(
        id="conversation.consolidate_section_over_budget",
        plane="conversation",
        shape="E",
        tier="warn",
        title="A consolidation section was larger than one section call can write",
        oi="OI-790",
        persists="km.degradations (+ the turn's consolidation record: sections[].over_output_budget)",
        throttled=True,
        note=(
            "DESIGN.md §6.8 / §7.3. After the outline retry and the code's own split, consolidate_max_sections left "
            "no room to split a section whose sentences exceed one section call's answer part; it was written over "
            "budget and may be cut short."
        ),
    ),
    # ---------------------------------------------------------------- 2.2 claims plane
    _c(
        id="claims.advisory",
        plane="claims",
        shape="S",
        tier="warn",
        title="Advisory claims",
        oi="OI-42",
        persists="km.claims.advisory + advisory_reason text[]",
        probe="advisory_claims",
        label="advisory claims",
        budget_ms=150,
        timeout_ms=300,
        note=(
            "OI-437 (session 100): the hard stop is STATED (300 ms) and the probe SPLITS it — "
            "200 ms for the exact census, 100 ms for a bounded read of 20,000 index rows if "
            "the census is cancelled. MEASURED on live km (2026-09-20, 509,735 claims / "
            "259,659 advisory): exact 107.6 ms warm over 37,204 buffers (parallel index-only "
            "scan of claims_advisory_reason_idx, 132,965 heap fetches), bounded 16.7 ms over "
            "4,286 buffers. The exact read fits warm and does NOT fit a cold buffer pool — "
            "which is how it timed out at the session-99 open and rendered posture UNKNOWN. "
            "The bounded reading renders as a NAMED LOWER BOUND and NOTHING ELSE: no "
            "per-reason breakdown, because a LIMIT over this index returns an ORDER-BIASED "
            "PREFIX and not a sample (measured: the 20,000-row prefix omits {stratum_gate}, "
            "32,472 rows in the census, entirely) — the line says so rather than naming the "
            "reasons that happen to sort first. It also omits the `advisory` and "
            "`total_estimate` keys, so km health's advisory.rate_drift renders UNKNOWN instead "
            "of reading a 47.0 pp share collapse (0.5094 -> 0.0392 on the measured keys) as "
            "real drift. ⚠ The 200 ms exact split is crossed under LOAD as well as cold "
            "(re-measured warm at 249.8 ms with other work on the box), so during a drain the "
            "BOUNDED line and an UNKNOWN rate_drift are the EXPECTED readings. "
            "The single biggest gap in the inventory: 156,691 of 282,425 claims (55.5%) are "
            "advisory on live km and no surface had ever read it back. Reasons: born-advisory, "
            "failing stratum gate, a language with no evidence of its own (the OI-42 fail-safe), "
            "force-accept, single-sighting, reference-plane."
        ),
    ),
    _c(
        id="claims.stratum_gate",
        plane="claims",
        shape="S",
        tier="warn",
        title="Strata gate posture (invariant 5)",
        oi="OI-42",
        persists=(
            "km.strata_gates — including the OI-182 margin guard (`marginal`, a STORED "
            "GENERATED column whose 0.01 lives in migrations/expected-schema.txt, so widening "
            "it out of band is a schema-drift alarm; see km.claims.strata_margin)"
        ),
        probe="strata_gates",
        label="strata gates",
        budget_ms=50,
        note=(
            "Invariant 5's posture in one line, by LANGUAGE (R-147-198). Design §5.2 rule 1 would "
            "make an unmeasured stratum a FAIL; the design's own rendered example (§6.1) shows the "
            "same state as WARN, and F-4 says ship every new class at WARN and promote only "
            "after a campaign of observed behaviour. WARN it is — see probes.strata_gates. "
            "OI-182 (D-IMPL-240 A3): a row that PASSED but cleared its bar by less than 0.01 "
            "is `lit-marginal` — recorded, not evidence, and it counts as failing. "
            "0.01 is a pre-registered CONVENTION, not a measured noise floor (run-to-run "
            "movement of these cells is ~0.10, sampling error ~0.04), so surviving the guard "
            "is not evidence of quality either."
        ),
    ),
    _c(
        id="claims.advisory_sweep_flip",
        plane="claims",
        shape="E",
        tier="warn",
        title="Advisory gate flips (FR-E2 crossings)",
        oi="OI-29",
        persists="km.degradations (MOVED off km.audit_log by this design — §2.0)",
        probe="advisory_gate_flips",
        label="advisory gate flips",
        budget_ms=50,
        throttled=False,
        note=(
            "A gate state FLIP retroactively degrades or recovers whole strata of claims. The "
            "flip event is the alertable signal; the advisory_sweep queue depth (the only thing "
            "visible before) is not. Its km.audit_log write was the ledger's SOLE consumer, so "
            "the write MOVED here rather than being duplicated (design §2.0)."
        ),
    ),
    _c(
        id="claims.reference_plane_recover",
        plane="claims",
        shape="E",
        tier="info",
        title="Reference-plane claim recovered support",
        oi="OI-29",
        persists="km.degradations (session B) + the promote_topic_advisory audit row",
        note=(
            "The AUDIT ASYMMETRY the design names: the advisory_sweep degrade direction was "
            "audited and this recover direction was not, which makes the trail "
            "unreconstructible in one direction only. Session B writes the ledger row in the "
            "SAME transaction as the claim UPDATE (conn= mode), so a promotion that rolls back "
            "is not in the ledger."
        ),
    ),
    _c(
        id="claims.grounding_failure",
        plane="claims",
        shape="S",
        tier="warn",
        title="Extraction grounding / repair / budget degradations",
        oi="OI-29",
        persists="km.extraction_passes (citation_fail_rate, json_validity, budget_overflow)",
        probe="extraction_degrades",
        label="grounding failures",
        budget_ms=100,
        covers=("claims.json_repair", "claims.budget_overflow"),
        note=(
            "A per-claim drop, never a document quarantine (R-122-13 / R-122-25). Under "
            "[extraction].support_validator = v1 (today's code default) it is the quote locator: "
            "a model quote that does not resolve BYTE-EXACTLY to its raw span drops the claim — "
            "the VALIDATOR-REJECTED share, not a fabrication share (OI-603: it rejects supported "
            "claims too). Under v2 (rule doc_grounding.v2) it counts the claims the support "
            "validator reads UNSUPPORTED or NO_READING, by reason; PARTIAL claims are stored "
            "advisory 'support_partial' (R-131-12), not counted here. Every STORED claim still "
            "cites an exact, deterministically verified span (invariant 1). The status line "
            "already queried km.extraction_passes for truncation and skipped these. A non-zero "
            "rate ALONE is report-only on the line (OI-576 P2); JSON repair and budget overflow "
            "warn, and a stratum-level rate warns on the saturation store line."
        ),
    ),
    # Session 143, lane s143-failmark (controller D-584; found by D-562 / D-581 in the OI-983 P1 pilot): a claim stage
    # that failed on all its attempts left the document ACTIVE, retrievable by chunk, with no claims and no mark.
    _c(
        id="claims.claim_stage_failed",
        plane="claims",
        shape="S",
        # WARN, never FAIL (a new class ships at WARN): the document's chunks are valid and served; what is lost is
        # its claim layer (claims, relations or tensions), which no answer marks as missing.
        tier="warn",
        title="Live document with a terminally failed claim stage (claim layer incomplete)",
        oi="OI-29",
        persists=(
            "km.documents.meta.claim_stage_failed = {stage, reason_code, job_id, attempts, at}, written by the "
            "orchestrator's two terminal failure transitions (km.orchestrator.core) and cleared by that stage's next "
            "done transaction for the document"
        ),
        probe="claim_stage_failed",
        label="failed claim stages",
        budget_ms=40,
        note=(
            "Embed flips a document to 'active' before extract, resolve, relate and contradict run; a terminal "
            "failure of one of those stages (the charged arm after max_attempts, or the reaper's STALE_MAX_ATTEMPTS) "
            "used to update km.jobs only. The transition now marks the live document in its own fenced transaction "
            "and leaves the status as it is (quarantine would hide valid chunks; 'degraded' would make a later "
            "re-run's claims advisory as force_accept). WARN at one marked live document; the detail counts them by "
            "stage and reason code. The CLAIM stages are every stage after embed: extract, resolve, relate, contradict, "
            "cluster, advisory_sweep and regen_pages; today only the first four carry a doc_id (cluster, advisory_sweep "
            "and regen_pages jobs are doc_id NULL), so a future per-document job of the other three would also mark. "
            "A fan-in contradict batch (no doc_id) and a pre-embed stage write no mark (the "
            "first is not one document's loss; the second leaves the document 'processing', which is not served). "
            "It NOTIFIES and never acts: `km health` writes its per-class alert row, `km status` and the admin page "
            "render it; the remedy is the owner's `km jobs requeue`, and the done re-run clears the mark. A store "
            "whose failures predate the deploy carries no mark: read the failed job rows there."
        ),
    ),
    _c(
        id="claims.extract_truncated",
        plane="claims",
        shape="S",
        tier="warn",
        title="Extract response truncated (salvage)",
        oi="OI-29",
        persists="km.extraction_passes.truncation_failures / .salvaged_chunks",
        surfaced_by="km status Pipeline: 'extract truncation' line",
        note=(
            "Already surfaced. Registered so ONE vocabulary covers the plane; its line moves "
            "into the Degradations section in wave B (design §6.1) once nothing pins the "
            "Pipeline ordering."
        ),
    ),
    _c(
        id="claims.json_repair",
        plane="claims",
        shape="S",
        tier="warn",
        title="Malformed extraction envelope repaired",
        oi="OI-29",
        persists="km.extraction_passes.json_validity",
        covered_by="claims.grounding_failure",
    ),
    _c(
        id="claims.budget_overflow",
        plane="claims",
        shape="S",
        tier="warn",
        title="Context-overflow bisect / shrink-retry",
        oi="OI-29",
        persists="km.extraction_passes.budget_overflow (extract path only — the synth path persists nothing)",
        covered_by="claims.grounding_failure",
    ),
    _c(
        id="claims.sibling_reattribution_drop",
        plane="claims",
        # N → E in session B. The design staged "a counter on km.extraction_passes"; that table
        # is all-scalar-columns with no jsonb, so the counter would cost a migration plus a
        # PassRecord field for a defensive event expected to read zero. The class is genuinely
        # event-shaped — one occurrence, one subject chunk — so it writes a ledger row instead.
        shape="E",
        tier="warn",
        title="Sibling-reattributed claims dropped",
        oi="OI-29",
        persists="km.degradations (was: log.warning only)",
        note=(
            "Claims already COUNTED as recovered by the cross-attribution retry are then "
            "discarded for want of a payload on the owning chunk. Defensive and expected to be "
            "unreachable — which is exactly why a rate of zero has to be VISIBLE rather than "
            "assumed."
        ),
    ),
    _c(
        id="claims.contradict_run",
        plane="claims",
        shape="S",
        tier="warn",
        title="Contradiction-run guards",
        oi="OI-29",
        persists="km.audit_log action='contradict.run' (a 16-key ref jsonb, TEN of them degradation counters)",
        probe="contradict_guards",
        label="contradict guards",
        #: RE-DECLARED 100 -> 30 (session 104, OI-441, migration 0050 `audit_log_contradict_run_idx`):
        #: on the REAL 384,536 rows with every `contradict.run` row deleted (the worst state for an
        #: unindexed read), the pkey walk measured 89.962 / 89.464 ms and the partial-index read
        #: 2.443 / 1.837 ms warm (`eval/reports/session-104/lane-m/build-log/oi441-scratch-demo.json`). Rule (lane-M plan C-M2a):
        #: max(10, 10 x worst warm) rounded up to 10 ms = 30; the 2x hard stop covers a cold read.
        #: ⚠ The demo's `after` readings visit the same transaction's DELETED tuples, so they are an
        #: UPPER BOUND on the shipped read's cost, not its measurement (lane M code review r1 m-2).
        budget_ms=30,
        note=(
            "REGISTRY CORRECTION owed to OI-29's row: its body says these fields appear in ZERO "
            "of 7,302 contradict.run audit rows. That is STALE — the data IS written (groups "
            "skipped, entity set truncated, semantic producer disabled, same-span artifacts "
            "suppressed, candidate-row guard shrunk/over cap). Nothing CONSUMED it. This is the "
            "consumer."
        ),
    ),
    _c(
        id="claims.contradict_pair_cap",
        plane="claims",
        shape="E",
        tier="warn",
        title="Contradict dropped surviving pole pairs at the per-group pair cap",
        oi="OI-332",
        persists=(
            "km.degradations (one throttled row per contradict run that capped) + the "
            "contradict.run audit ref keys pairs_capped / pair_capped_groups / max_group_pairs"
        ),
        throttled=True,
        surfaced_by="the `instrumented events` line on km status",
        note=(
            "OI-332 (session 81). `max_group_claims` caps the CLAIMS a (entity, attribute) "
            "group may carry; it does not cap the PAIRS, and the pair loop is C(n,2) — "
            "volcano_ru_vezuviy.html's 71 cluster reps produced 2,485 pairs under a group whose "
            "claim count never approached 200. `max_group_pairs` is the structural backstop, "
            "applied to the pairs that SURVIVE every guard in a deterministic severity-first "
            "order. It is the only one of the three OI-332 guards that can drop a genuine "
            "cross-document tension, which is why it — and not the same-document scope_mismatch "
            "guard or the rationale cap — carries a ledger row rather than audit-ref counters "
            "alone. Measured on the frozen E-final pair replay it fires on NOTHING at the "
            "default 500 (worst post-guard group: 300 pairs), so a non-zero count here means a "
            "hub the corpus has not seen before. Counts are a LOWER BOUND (300 s per-class "
            "throttle) and a rolled-back contradict stage loses its row."
        ),
    ),
    # OI-1154 D5b (session 146, owner R-146-49; DESIGN-OI1154-1155 r1 D5b): the relate stage's per-document rejects
    # (a relation with an unknown predicate, one key at both ends, both ends on one entity) are dropped per relation
    # and counted in documents.meta.relate; this class makes a document with MANY of them alertable (OI-29).
    _c(
        id="claims.relation_rejects",
        plane="claims",
        shape="E",
        tier="warn",
        title="Relate rejected many of a document's staged relations (unknown predicate or self-loop)",
        oi="OI-29",
        persists=(
            "km.degradations (one throttled row per relate commit that crossed the arm) + documents.meta.relate, "
            "the per-document record (invalid_predicate, self_loop_same_surface, self_loop_same_entity)"
        ),
        throttled=True,
        surfaced_by="the `instrumented events` line on km status",
        note=(
            "WARN, never FAIL, never a gate, never a kill switch: the admin is notified and decides (OWN.04, REV.12). "
            "Written in the relate stage's commit transaction for a document whose rejects (invalid_predicate + "
            "self_loop_same_surface + self_loop_same_entity) cross km.claims.relate.RELATION_REJECTS_ARMS: >= 5 "
            "rejects AND >= 5.0 % of relations_seen (on the store of 2026-12-06, 18 of 921 documents would fire on "
            "self-loops alone); an alerting choice of the controller (REV.02), changeable by an ordinary reviewed "
            "commit. The detail carries COUNTS ONLY (the three counts, relations_seen, the rate in basis points; "
            "never a surface or a quote). Rows are THROTTLED per class, so the row count is a LOWER BOUND: the "
            "per-document truth is documents.meta.relate. A self-loop on ONE entity reached by two surfaces can "
            "also mean a wrong bind. NOTHING is automatic: the rejected relations are absent from km.relations; "
            "the staged records stay in km.chunk_extractions.payload."
        ),
    ),
    # Session 147 lane s147-refcite (OI-1304, D-3204; D-IMPL-450): R-CITE, claims inside a run of reference entries
    # (a bibliography, a reference list) not minted behind the km.toml-only lever [claims].reference_entry_drop. The
    # census is an audit row per resolved document in every lever state; this class puts a document whose claims the
    # lever DROPPED on the instrumented-events line (its writer records `info`: "(info)", no amber).
    _c(
        id="claims.reference_entry_drop",
        plane="claims",
        shape="E",
        tier="warn",
        title="Claims inside a run of reference entries not minted (R-CITE)",
        oi="OI-1304",
        persists=(
            "km.degradations (info, one unthrottled row per resolve commit that dropped >= 1 claim; detail = counts) + "
            "km.audit_log action='claim.reference_entry_drop' (one per resolved document in EVERY lever state: runs, "
            "entries, claims seen / would_drop / dropped by arm, relations in runs, subjects whose every claim lies in "
            "a run, bounded claim ids; counts and ids only)"
        ),
        throttled=False,
        surfaced_by=(
            "km status 'instrumented events' line (reference_entry_drop=N (info)); per document: the "
            "claim.reference_entry_drop audit row (would_drop with the lever off)"
        ),
        note=(
            "OI-1304 (D-3204): a reference entry states facts about the CITED WORK, never about an author's surname, a "
            "city or a publisher, but the unit cutter splits it, the prompt files year / title / venue under the nearest "
            "name and the validator accepts it. km.claims.reference_runs (rule r2, fail open: a line is an entry only "
            "when one citation style's field sequence reads it whole, from a personal-name head) drops an entry only "
            "with two of: a typed source field, >= 3 entries of one style class in a row, a whole reference heading; only "
            "while [claims].reference_entry_drop = true (strict bool, default false) it mints no claim whose value "
            "anchor and cited span lie inside one entry; relate drops a relation whose quote does. The text stays retrievable and quotable; "
            "the payloads stay in km.chunk_extractions. Designation-led lines (normative references of standards) "
            "are never entries. Insert-only resolve: switching on acts on fresh mints (a rebuild or re-extract); "
            "reversal = lever off + re-resolve. The narrow rule [claims].reference_subject_drop "
            "(km.claims.reference_subject, own strict bool, default false) writes the same row with detail "
            "subject_dropped: only a cited work's title, date or source filed under its author, place or publisher. "
            "What it cannot see: entries with no personal head or no date, "
            "unheaded lists of one or two, footnote citations outside a reference heading, OCR that lost the "
            "punctuation the shapes read."
        ),
    ),
    # Session 147 K3 lane L1a (CF-1; DESIGN-KG r1.5 1.8.4 THE SMALL-SUPPLY STATE; R-147-47, R-147-89): the conflict
    # plane's supply count per cell is below what ':show' / ':supersede' can be read on. Named in the design
    # 'conflict.supply_too_small'; a class id carries its plane as its prefix and the conflict plane is a claims plane,
    # hence the id below. Registered at CF-1 (record() refuses an unregistered id); WRITTEN by lane L5 after each
    # detection run (one row per cell, beside the 'conflict.supply' audit row and its `km status` line). Nothing writes
    # it at CF-1.
    _c(
        id="claims.conflict_supply_too_small",
        plane="claims",
        shape="E",
        tier="warn",
        title="Too few natural raised conflicts in a cell for the show / supersede gates (small-supply state)",
        oi="OI-29",
        persists=(
            "km.degradations (one row per cell per detection run that counts below the readable supply) + the "
            "'conflict.supply' audit row with the count, the bucket-D exclusion count and the run id (lane L5)"
        ),
        throttled=True,
        surfaced_by="the `instrumented events` line on km status",
        note=(
            "WARN, never FAIL, never a gate: the state is entered by a COUNT, not a verdict (DESIGN-KG 1.8.4); "
            "':act' stays lit, ':show' and ':supersede' dark. THE NOTICE to the owner is the controller's duty at "
            "every such count (R-147-47, R-147-89). Expected zero rows until lane L5's detection runs on a clone."
        ),
    ),
    # Session 147 lane s147-contra (C-6 of DESIGN-CONTRADICT-RETURN r1.2): the conflict plane's identity moved under a lit
    # certificate (an edit of a deciding file or lever, another category list): every such gate reads dark and withdraws
    # what it showed. The admin is told and decides (no automatic relight). Written by the contradict stage's commit.
    _c(
        id="claims.conflict_gates_darkened",
        plane="claims",
        shape="E",
        tier="warn",
        title="A lit conflict gate reads dark: the plane's identity is no longer the one its certificate names",
        oi="OI-29",
        persists=(
            "km.degradations (one throttled row per detection run that reads such a gate: the cells and kinds, the "
            "plane sha now) + the `conflict gates` line of km status ('lit for ANOTHER configuration')"
        ),
        throttled=True,
        surfaced_by="the `instrumented events` line on km status",
        note=(
            "C-6: a deciding file, a lever of [claims] / [contradiction] or the category list changed after a gate was"
            " lit (km.graph.conflicts.plane.config_sha). The gate reads dark at once and what it showed is withdrawn;"
            " the admin decides whether to re-read and relight (a new certificate), or to roll the change back. Expected"
            " zero rows while no conflict gate is lit. ORDER RULE: every change to a deciding file lands before any gate"
            " is lit; later ones are batched (DESIGN-CONTRADICT-RETURN P5)."
        ),
    ),
    _c(
        id="claims.spot_check_due",
        plane="claims",
        shape="E",
        tier="warn",
        title="A supported language crossed the spot-check threshold",
        oi="OI-1378",
        persists=(
            "km.degradations (+ km health's lang.spot_check_due check, which reads the same "
            "fact live from km.chunks and km.strata_gates)"
        ),
        note=(
            "Owner ruling 2026-09-02: every Latin/Cyrillic-script language is canonical by "
            "default, and the instrument behind that trust is a change-triggered Fable-silver "
            "spot check. This event is the CROSSING — written in the chunk stage's own commit "
            "the first time a language passes `[languages].spot_check_chunk_threshold` chunks "
            "with no current spot-check row. It exists because `km status` renders "
            "only the newest PERSISTED snapshot: without a ledger row, the notification would "
            "wait for the next run of `km health`, by hand or by `km-health.timer` where that "
            "is enabled. It NOTIFIES and never degrades — the language stays "
            "supported until a FAILING row is recorded (which is a strata_gates row, not this "
            "class). Counts are a LOWER BOUND: the 300 s per-class throttle is the default, "
            "and a rolled-back chunk stage loses its row."
        ),
    ),
    _c(
        id="claims.attribute_filler_language_fallback",
        plane="claims",
        shape="E",
        tier="warn",
        title="KNOWN_ATTRIBUTES filler fell back to the EN defaults (no first-class chunk)",
        oi="OI-29",
        persists="km.degradations",
        throttled=True,
        note=(
            "`select_known_attributes` pools the attribute-filler language decision over the "
            "FIRST-CLASS-labelled chunks; a document with none of them silently took the EN "
            "defaults (`doc_langs = {'en'}`). Before E8 that was reached only through `und` "
            "chunks, i.e. a document the system already admitted it could not read. After E8 a "
            "German document's chunks read `de`, so the same silent branch now fires on a "
            "document the system labels with a real language — which is exactly the class of "
            "silent fail-safe the OI-29 discoverability rule exists for. The FALLBACK ITSELF is "
            "unchanged and deliberate (Cyrillic tier-0 filler on a German document would be a "
            "fail-open); only its visibility changes. Recorded in its OWN transaction (review "
            "M1): the write site runs inside `ExtractHandler.prepare`'s rolled-back read "
            "connection, so a caller's-transaction row would be discarded and the visibility "
            "would never arrive. Severity `info` and rendered on the `instrumented events` line "
            "(S119 ALERTS row C3, R-120-4): visible, never amber — the fallback is the "
            "deliberate fail-safe."
        ),
    ),
    # Session 75, lane L3 (OI-123 / OI-169, D-IMPL-258 decision 3b — route R1 + FLIP).
    _c(
        id="claims.polarity_write_norm",
        plane="claims",
        shape="S",
        tier="warn",
        title="Write-time polarity normalisation (R1) + the compare-time fold (FLIP)",
        oi="OI-123",
        persists="km.audit_log action='claim.polarity_norm' (one per resolved document, ref jsonb)",
        probe="polarity_write_norm",
        label="write-time polarity norm",
        #: MEASURED, not guessed: `EXPLAIN (ANALYZE, BUFFERS)` on live `km` (2026-09-07) put the
        #: WORST case — the backwards `audit_log_pkey` walk that matches nothing and so reads all
        #: 134,285 rows — at 36.1 ms, all buffers shared-hit. It declared 50, its sibling's
        #: number, for the cold-buffer headroom; over budget renders WARN/UNKNOWN (fail-safe).
        #: RE-DECLARED 50 -> 10 (session 104, OI-441, migration 0050 `audit_log_polarity_norm_idx`):
        #: the unindexed walk had grown to 89.573 / 91.405 ms on the real 384,536 rows; the
        #: partial-index read measures 0.362 / 0.229 ms warm (`eval/reports/session-104/lane-m/build-log/oi441-scratch-demo.json`).
        #: Rule: max(10, 10 x worst warm) rounded up to 10 ms = 10; the 2x hard stop covers cold.
        budget_ms=10,
        note=(
            "The extractor double-encodes negation: `polarity='negates'` AND the negation token "
            "left inside `value_raw` ('не открыт'). R1 strips ONE leading token at resolve's "
            "claim-staging choke point and REFUSES wherever a strip could change meaning (a "
            "comparator phrase — 'не более 5 мм' minus its 'не' is an interval whose direction "
            "inverts — an interior token, an idiom head, a lexical/correlative comparative, "
            "quantity and date outright because their `value_raw` is an identity input, and a "
            "value that IS the token). Those refusals are the class: they are the arms the fix "
            "deliberately leaves standing, not failures. THE MARKER IS THE ROW: every document "
            "with `negates` claims writes one, in EVERY lever state, so 'the levers are dark / "
            "the workers are stale' is visible instead of rendering as a clean run. The row "
            "also carries the FLIP's state, because the route is both halves: R1 without the "
            "fold cleans the corpus and leaves OI-169's split saturation vote exactly where it "
            "was. What it cannot see: a re-key it did not cause, and the ~26% of double-encoded "
            "boolean pairs whose model `value_norm` disagree — measured, reported, unfixable by "
            "any polarity fold."
        ),
    ),
    # Session 108, lane D (OI-487 W13 — the class-example hold, built DARK).
    _c(
        id="claims.class_example_hold",
        plane="claims",
        shape="S",
        tier="warn",
        title="Class-example hold (OI-487 W13)",
        oi="OI-487",
        persists=(
            "km.audit_log action='claim.class_example_hold' "
            "(one per resolved document, in every lever state, ref jsonb)"
        ),
        probe="class_example_hold",
        label="class-example hold",
        #: MEASURED, not guessed: the WINDOWED statement this probe runs (the value-type
        #: constraint's shape, one action string apart) was read on live `km` with NO row of this
        #: action present — the worst case, the whole window walked without a hit — at
        #: `Execution Time: 7.458 ms` / `5.902 ms` warm, `Buffers: shared hit=2690`
        #: (`eval/reports/session-108/lanes/d/d3/probe_explain.out.txt`). 30 ms is the value-type
        #: constraint's own declaration for the identical shape (~4x the worst reading).
        budget_ms=30,
        note=(
            "The extractor sometimes pins a CLASS statement ('equipment of class X shall ...', "
            "'any X') on a specific entity the text mentions only as an EXAMPLE, storing a false "
            "fact about a real entity that can then mint a false tension (session-108 T1 "
            "classifier: T1D-029/030/051). The guard reads SOURCE text only (the claim's chunk "
            "text and verbatim quote; the entity surface is only located there) and, when the "
            "km.toml-only lever is on, mints such a claim ADVISORY with reason 'class_example' "
            "(never re-attached: split over merge). It ships DARK; the census row is written for "
            "EVERY resolved document in both lever states, so a dark lever and a stale worker are "
            "distinguishable. What it cannot see: whether a hold is CORRECT (the lexicon is fitted "
            "to the synthetic template; its real-text miss and false-hold rates are the lane-D D4 "
            "label read), a claim whose entity surface is not found in its chunk, and a claim a "
            "previous resolve already minted (the mint is ON CONFLICT DO NOTHING)."
        ),
    ),
    # Session 131, lane O3L4 (OI-603; owner ruling R-131-18).
    _c(
        id="claims.support_judge",
        plane="claims",
        shape="S",
        tier="warn",
        title="Residual support judge under owner override; judge-rescued claims",
        oi="OI-603",
        persists=(
            "km.claims.support -> judge.acted (the durable rescue tag, migration 0056; partial index "
            "claims_judge_rescue_idx, 0057) + km.audit_log action='claim.judge_rescue' (one per resolved document "
            "that minted a rescue) + action='claim.judge_rescue_revert' (the revert ledger)"
        ),
        probe="support_judge",
        label="support judge",
        #: MEASURED (the section-budget rule in `probes.SECTION_BUDGET_MS`): both statements are index reads of
        #: their own partial index (0057), see eval/reports/session-131/o3l4/l4build/judge_rescue_probe_explain.out.
        budget_ms=20,
        note=(
            "R-131-18: the owner turned the OI-603 residual judge ON with its rescues fully trusted, under an override "
            "of the CARD_PASSED refusal ([extraction].support_judge_owner_override, a code-closed list of ruling ids) "
            "— the judge's own TEST CARD did NOT pass (its pre-tag re-simulation refused, NO READING). WARN whenever a "
            "judge mode other than off runs under the override, naming the ruling; WARN when the judge is off and "
            "rescued claims remain (the audited revert is `km claims revert-judge-rescues`, dry-run by default). The "
            "count is LIVE (the tag on the claims), not a ledger sum: a removed rescue leaves the count, an advisory "
            "one is counted apart. What it cannot see: whether a rescue is RIGHT — that is the judge card, re-run on "
            "the post-Wave-9 re-ingest with claim capture on."
        ),
    ),
    # Session 147, lane s147-oi1231 (OI-1231, owner ruling R-147-136; DESIGN-OI1231-r2 F5): the origin of the line a fact
    # cites (support-v2.10). One probe, one line, five classes; the owner of the line is the only one that can WARN.
    _c(
        id="claims.support_anchor_displaced",
        plane="claims",
        shape="S",
        tier="warn",
        title="A fact cites another line although the line the model filed it under carries it",
        oi="OI-1231",
        persists=(
            "documents.meta.extract_grounding.support_anchor (the support_anchor.* counters of the last whole-document "
            "extraction, km.claims.extract.support_anchor_keys) + per fact: km.claims.support anchor_by / filed / "
            "filed_holds_value / filed_verdict / filed_missing / verdict_by / evidence"
        ),
        probe="support_anchor",
        label="cited lines",
        #: MEASURED on the live store with every document stale (the worst case):
        #: eval/reports/session-147/lanes/s147-oi1231/kit/probe-explain.out.
        budget_ms=60,
        covers=(
            "claims.support_anchor_off_filed",
            "claims.support_verdict_by_chunk",
            "claims.support_judge_off_filed",
            "claims.support_rule_stale",
        ),
        note=(
            "support-v2.10 tries the line the model filed a fact under FIRST for the citation. This count is ZERO by "
            "construction; anything else is a defect of the validator (or a rollback of it) and is examined at once. "
            "What it cannot see: whether a filed line is the RIGHT one (about 1 filed line in 12 does not carry the "
            "fact), and a partial or region re-extract's own record."
        ),
    ),
    _c(
        id="claims.support_anchor_off_filed",
        plane="claims",
        shape="S",
        tier="info",
        title="Facts cited off the line the model filed them under (that line does not carry them)",
        oi="OI-1231",
        persists="documents.meta.extract_grounding.support_anchor.search_off_filed (value_fallback inside it)",
        note=(
            "A share, report-only, no threshold (R-146-46): the search placed the fact because the filed line does not "
            "hold its value, or fails it on the value itself while another line passes in full (value_fallback)."
        ),
    ),
    _c(
        id="claims.support_verdict_by_chunk",
        plane="claims",
        shape="S",
        tier="info",
        title="Facts SUPPORTED by the passage on a cited line that lacks their context",
        oi="OI-1231",
        persists=(
            "documents.meta.extract_grounding.support_anchor.filed_chunk_verdict + km.claims.support verdict_by = "
            "'chunk' (filed_missing names what the line lacks, evidence the line the verdict was read on)"
        ),
        note=(
            "A share, report-only: the cited line holds the value and may not name the subject, a scope or the table "
            "header, which stands elsewhere in the same passage. A tool that re-validates the cited span alone reads "
            "PARTIAL on these: it must read verdict_by and evidence."
        ),
    ),
    _c(
        id="claims.support_judge_off_filed",
        plane="claims",
        shape="S",
        tier="info",
        title="The residual judge moved a citation off a filed line that carries the fact",
        oi="OI-1231",
        persists="documents.meta.extract_grounding.support_anchor.judge_off_filed",
        note=(
            "A share, report-only, never blocked: the judge answered on another line than the one the fact was filed "
            "under. 36 of about 206,000 kept records on the small store's replay; a rate above that on the first "
            "documents is examined at once and told to the owner (the lane card's A6 dispositions)."
        ),
    ),
    _c(
        id="claims.support_rule_stale",
        plane="claims",
        shape="S",
        tier="info",
        title="Documents whose facts keep an older citation rule",
        oi="OI-1231",
        persists=(
            "documents.meta.extract_grounding.validator (the rule of the last whole-document extraction) against the "
            "deployed VALIDATOR_VERSION; per fact km.claims.support.rule"
        ),
        note=(
            "R-147-136: the documents not re-loaded keep their citations, LISTED (the probe's value['docs'], `km "
            "degradations --json` and the health snapshot) and COUNTED (the line). The population the rule has not "
            "reached, not the facts it would change. A document leaves the list when it is removed and re-ingested or "
            "extracted whole again. Stamps are ordered by their minor as a number, never as strings."
        ),
    ),
    # Session 74, lane L4 (A14 / B-ii, D-IMPL-240 §D).
    _c(
        id="claims.si_write_norm",
        plane="claims",
        shape="S",
        tier="warn",
        title="Write-time SI / interval normalisation",
        oi="OI-157",
        persists="km.audit_log action='claim.si_normalize' (one per resolved document, ref jsonb)",
        probe="si_write_norm",
        label="write-time si norm",
        #: MEASURED, not guessed (the section-budget rule in `probes.SECTION_BUDGET_MS`): 48.4 ms
        #: for the WORST case — an `ORDER BY id DESC LIMIT 1` backwards walk of `audit_log_pkey`
        #: that matches NOTHING and therefore reads all 132,889 live rows (`EXPLAIN ANALYZE` on
        #: `km`, 2026-09-07, buffers all shared-hit). That case is exactly "no resolve recorded";
        #: once the stage is live the newest row sits at the head of the pkey and the walk stops
        #: within a few rows — the identically-shaped `contradict_guards` measured 2.6 ms with
        #: rows present. The 2x hard stop (100 ms) clears the measured worst case; a cold buffer
        #: pool on the empty-ledger branch could still trip it, which renders WARN/UNKNOWN, the
        #: fail-safe direction.
        #: RE-DECLARED 50 -> 10 (session 104, OI-441, migration 0050 `audit_log_si_normalize_idx`):
        #: the unindexed walk had grown to 94.600 / 90.099 ms on the real 384,536 rows (so the
        #: 100 ms hard stop was no longer clear); the partial-index read measures 0.776 / 0.460 ms
        #: warm (`eval/reports/session-104/lane-m/build-log/oi441-scratch-demo.json`). Rule: max(10, 10 x worst warm)
        #: rounded up to 10 ms = 10; the 2x hard stop covers a cold read.
        budget_ms=10,
        note=(
            "A14 derives `value_norm.si` from `mag` + `unit` by code at resolve's claim-staging "
            "choke point and keeps the extractor's number only as `si_extractor`; B-ii mints a "
            "new range-phrased claim as an interval at the same point. Both are unconditional "
            "and deterministic, so the class here is NOT the fix failing — it is the two arms "
            "the fix deliberately leaves standing. ABSTAINS: a claim whose unit the table "
            "cannot resolve (or a calendar year, or an ambiguous denominator) keeps the MODEL's "
            "si, marked `si_abstain_reason`; deleting it would decluster and de-adjudicate the "
            "row, so it is marked instead, and the mark has to be visible or the honesty is "
            "theoretical. MULTIPLIER CANDIDATES: rows still wrong by 10^6 BY RULING, awaiting "
            "the reviewed post-drain ON pass. THE MARKER IS THE ROW: every document that had "
            "quantity claims writes one, in EVERY lever state (`seen_quantity`, not "
            "`examined` -- fold round 2, Fable F1: keyed on `examined` a dark lever wrote "
            "nothing and the probe rendered a stale OK). The probe reads the newest row and "
            "WARNs whenever EITHER flag is off, naming which. What it cannot see, by "
            "construction: a stale worker after the first good row, and a system that has "
            "resolved nothing, which renders `no resolve recorded` like its "
            "`contradict_guards` precedent."
        ),
    ),
    # ---------------------------------------------------------------- 2.3 ingest plane
    _c(
        id="ingest.ocr_runaway",
        plane="ingest",
        shape="S",
        tier="warn",
        title="OCR runaway — page range quarantined",
        oi="OI-61",
        persists="km.doc_regions status='quarantined' code='OCR_RUNAWAY' + documents.meta rollup",
        surfaced_by="km status Pipeline: 'quarantined regions' line",
        note=(
            "An aborted OCR page quarantines a page RANGE, so the doc-scope quarantine counter "
            "never moves for it — the region line is the ONLY surface for this page loss."
        ),
    ),
    _c(
        id="ingest.ocr_near_blank",
        plane="ingest",
        shape="S",
        tier="info",
        title="Near-blank OCR text kept out of canon",
        oi="OI-61",
        persists="km.doc_regions + PageText.ocr_near_blank_text",
        surfaced_by="km status Pipeline: 'quarantined regions' line",
    ),
    # W8-4 lane C fold F2 (owner decision 2026-09-19; round-1 MAJOR 1 (ii)). The hybrid OCR path
    # falls back to the incumbent on an unusable dots layout. That is a RECOVERY — the page is
    # transcribed by the certified `km-ocr` exactly as the incumbent arm would have transcribed
    # it — so nothing downstream is weaker for it and nothing is hidden from retrieval. What was
    # missing is the OPERATOR SURFACE: the fallback is unconditional and has no rate bound, so a
    # dots serve emitting an unusable body on EVERY page (wrong weights under the alias, a broken
    # prompt/template, an empty body at finish_reason=stop) would be transcribed 100 % by the
    # incumbent while the audit rows, the meta rollup and a `logging` WARNING — the three carriers
    # that existed — render on no surface anyone watches.
    _c(
        id="ingest.ocr_hybrid_fallback",
        plane="ingest",
        shape="E",
        # WARN, never FAIL and never a kill switch: detection NOTIFIES the admin, who disables
        # the hybrid or re-serves dots (D-IMPL-200 / the admin-notified rule). No threshold and
        # no VOID rule live here either — whether a fallback FRACTION voids a bake-off reading is
        # an owner decision taken elsewhere, and a class note asserting one would pre-empt it.
        tier="warn",
        title="Hybrid OCR fell back to the incumbent (the dots layout was unusable)",
        oi="OI-11",
        persists=(
            "km.degradations (one throttled row per DOCUMENT) + km.audit_log "
            "'ingest.ocr_hybrid_fallback' (one row per PAGE) + "
            "documents.meta.ocr_hybrid_fallback_pages (pages / count / reasons / fraction)"
        ),
        throttled=True,
        note=(
            "Three carriers answering three questions: the per-PAGE audit rows are the forensic "
            "read (which page, which reason, the dots call's own finish/stop signals), "
            "documents.meta.ocr_hybrid_fallback_pages is the idempotent per-document rollup a "
            "census reads, and this ledger row is the alertable, countable one. The reasons are "
            "the closed vocabulary km.ingest.ocr.HYBRID_FALLBACK_REASONS (four members since plan "
            "RUNAWAY R1: dots_layout_degenerate is a dots body cut at length whose text "
            "detect_degenerate flagged, so the escalate-once was skipped). ⚠ A fallen-back page "
            "is a NORMAL scored page of the hybrid arm in the OI-11 bake-off — it is POOLED into "
            "the candidate median, so the parity bars move toward parity as dots degrades; "
            "`derive --kind candidate` publishes dots_fallback_n / dots_fallback_fraction and a "
            "dots-only companion median beside every bar so a reader can see it. Nothing here "
            "quarantines, degrades a claim or flips a lever."
        ),
    ),
    # OI-313 row 1 (owner rulings D-IMPL-307 D1/D2, session 101). THE CUT-FREE CENSUS.
    # W8-4 step 3 showed the hybrid path's failure mode on severe scans is QUIET: a page of
    # plausible length with roughly half its characters wrong, no runaway flag, not near-blank,
    # and a confidence that no live threshold touches (not one of the 25 frozen pages falls
    # below `[ocr].conf_min = 0.50`). The engine-reported confidence SEPARATES those pages
    # route-purely (dots-arm AUC 0.931, exact permutation p = 0.00078) and yet supports NO
    # defensible cut: every rule not fitted to the nine positives costs good pages, and the
    # clean/light control pool's own three silent pages sit at 0.9336 / 0.9871 / 0.9894. The
    # owner therefore ruled: pin NOTHING, ship the gate OFF on every route, and make the class
    # VISIBLE. This class IS that visibility — a per-route x per-source_type confidence census
    # with no threshold in it anywhere.
    _c(
        id="ingest.ocr_conf_census",
        plane="ingest",
        shape="E",
        # WARN is the CEILING, and that is the point: the posture rule pre-registered in the
        # plan is OK = computed / WARN = uncomputable / NEVER FAIL, and `probes._cap_tier`
        # clamps to this tier — so "there is no FAIL branch, at any count" is enforced by the
        # registry rather than by the probe remembering. The class also never quarantines,
        # never degrades a claim and never moves a lever: it counts.
        tier="warn",
        title="OCR confidence census (cut-free, per route x source_type)",
        oi="OI-313",
        probe="ocr_conf_census",
        label="ocr confidence census",
        # MEASURED, not assumed (EXPLAIN (ANALYZE, BUFFERS) on the lane DB at build time,
        # committed at eval/reports/session-101/lane-m/row1/dry_run_ocr_conf_census.out):
        # the ledger read is the same `record.recent` its five ingest twins take and plans an
        # Index Scan on `degradations_class_ts_idx` (2 buffers); the carrier read plans a
        # 3-buffer SEQ SCAN of `documents` with a Sort and the LIMIT on top. ⚠ The claim is the
        # ORDER, not the digits: both statements execute WELL UNDER 0.1 ms against the 30 ms
        # declared, and the exact Execution Times move in the hundredths from run to run — the
        # committed run's own figures are in that .out, which is the artefact to quote
        # — correct at this table's size, `documents` is not one of the cost gate's hot
        # tables, and the LIMIT is what bounds the worst case. 30 ms is the same envelope its
        # nearest twin carries, three orders of magnitude above the measurement.
        budget_ms=30,
        persists=(
            "documents.meta.ocr_conf_census (the SOLE per-document carrier, every posture) + "
            "km.audit_log 'ingest.ocr_conf_census' (one row per document, on the batch that "
            "COMPLETES the page set) + km.degradations (ONLY when a page was UNCOMPUTABLE)"
        ),
        throttled=True,
        note=(
            "READ THE OK BRANCH CORRECTLY: OK asserts MEASURED, never HEALTHY. This line "
            "carries no threshold and takes no verdict -- the owner pinned no cut (D-IMPL-307 "
            "D1) because 9 positives cannot fit one, and the `OCR_CONF` gate stays OFF on every "
            "route (D2). WARN means the census could not be computed for at least one OCR page, "
            "which is a gap in the INSTRUMENT, not a bad page. ⚠ In practice there is ONE live "
            "cause: the serving stack returned no logprobs for that page. The second cause the "
            "code names, an unreadable source_type, is a DEFENSIVE branch and is effectively "
            "unreachable -- km.documents.source_type is NOT NULL, so it can only fire if the "
            "documents row vanished between the stage claiming the job and committing it. An "
            "operator reading a WARN should look for the logprobs, not the source type. A ledger "
            "row is "
            "written only on that WARN branch, so a rendered count is uncomputable DOCUMENTS "
            "and is a lower bound (the writer throttles); the un-throttled per-document record "
            "is documents.meta. QUANTILES ARE NOT A PER-DOCUMENT READING: p05/p10 are pooled "
            "ACROSS documents per (route, source_type) at probe time and always printed with "
            "their n. ⚠ TWO COUNTS, TWO SCOPES: the line prints the EXACT uncomputable-page "
            "count CORPUS-TO-DATE from documents.meta, which never clears (the mark stays until "
            "that document is re-OCR'd), and separately the ledger's THROTTLED count of "
            "documents in the window. The POSTURE follows the WINDOW, like every ingest sibling: "
            "a posture driven by the sticky count would be WARN forever with no act an operator "
            "could take to clear it. The `none` bucket is PageText.hybrid_route IS NULL -- a native page, the "
            "hybrid off, or an artifact older than the field -- and is never folded into a "
            "route, because under `auto` a corpus is a MIX of routings and the strata gates "
            "cannot see the route."
        ),
    ),
    # OI-438 (owner request, session 99): `[ocr].hybrid_enabled = "auto"` routed this
    # document's OCR to the INCUMBENT because no CERTIFIED `km-ocr-dots` engine was present
    # when the job started. A sibling of `ingest.ocr_hybrid_fallback` and deliberately NOT the
    # same class: there the dots engine answered and its layout was unusable (a content
    # failure, per page); here the engine was never asked (a configuration fact, per job).
    # Different cause, different remedy — re-serve dots, or accept the incumbent routing — so
    # a shared class would make the two indistinguishable on the one surface that reports them.
    _c(
        id="ingest.hybrid_dots_absent",
        plane="ingest",
        shape="E",
        # WARN, never FAIL and never a kill: the document WAS transcribed, by the certified
        # incumbent `km-ocr` — the engine the whole corpus used before the 2026-09-20 flip. The
        # posture says "the routing changed under you", which is a thing an operator must see
        # and never a thing the machine should act on (D-IMPL-200 / the admin-notified rule).
        tier="warn",
        title="Hybrid OCR ran INCUMBENT-ONLY: no certified dots engine was present",
        oi="OI-438",
        persists=(
            "km.degradations (one throttled row per DOCUMENT) + km.audit_log "
            "'ingest.hybrid_dots_absent' (one row per DOCUMENT) + "
            "documents.meta.ocr_hybrid_dots_absent_pages (pages / count / reason / fraction / "
            "mixed_batches / the serve reading) + PageText.hybrid_route "
            "'incumbent_dots_absent' per page"
        ),
        probe="hybrid_dots_absent",
        label="hybrid OCR incumbent-only (dots absent)",
        budget_ms=30,
        throttled=True,
        note=(
            "Fires ONLY under the `auto` lever value: an incumbent page under `hybrid_enabled "
            "= false` is an ordinary incumbent page, not a recorded routing decision, and "
            "`true` with dots absent still fails the job loudly by design. The `reason` is the "
            "closed vocabulary km.ingest.ocr_hybrid.DOTS_ABSENT_REASONS, and every member of it "
            "is something the machine was TOLD: `dots_not_served` (the dispatcher's own "
            "declaration, the predicate its admission endpoint answers 409 on), "
            "`dots_not_routed` (the gateway answered and routes the alias nowhere), "
            "`dots_root_mismatch` (an alias answering with other weights is not presence, "
            "OI-421) and `dots_root_unreadable` (the engine ANSWERED and named no root for the "
            "alias, or named two). What is NOT in that vocabulary is an OUTAGE, i.e. any "
            "failure to be told anything: an unreachable dispatcher, an engine the dispatcher "
            "declares `down`, an unreadable gateway, a declared engine whose own model-list "
            "endpoint cannot be reached, and a transport failure mid-job all RAISE and fail the "
            "job — a "
            "fallback must never swallow an outage (the OI-438 row's own ruling; its transport "
            "half is the confirmed-claims line of the lane-C round-1 review, session 99). That "
            "last case is the one this lane's round-1 MAJOR-1 was: the identity read is a DIRECT "
            "GET of the model host (:8007), not a gateway call, and the incumbent km-ocr is a "
            "different engine (:8005), so a stopped dots container would otherwise have "
            "transcribed a whole corpus on the incumbent behind this WARN line. ⚠ CONSEQUENCE "
            "FOR EVERY READING "
            "TAKEN OVER SUCH A CORPUS: it is a MIX of two OCR routings, recorded per page on "
            "PageText.hybrid_route. The strata gates are keyed by source_type x language and "
            "know nothing about the route, so a cell can span both; "
            "documents.meta.ocr_hybrid_dots_absent_pages is the uncapped per-document census "
            "and `mixed_batches` marks a document whose batches straddled a re-serve. Counts "
            "on the status line are a LOWER BOUND for the usual two reasons: the per-class "
            "throttle, and the write living inside the OCR stage's commit transaction. "
            "Nothing here quarantines, degrades a claim or flips a lever."
        ),
    ),
    # R-143-60 (session 143; e-Smoke analysis Q2 and its Fable review). On Persian pages km-ocr wrote
    # words with their letters in reverse order, and NOTHING checked OCR output for letter order (the
    # TC-FA-7 check read PDF text layers only) — so the mirrored text was retrievable and quoted by
    # claims with no trace anywhere. The owner's fix takes km-ocr-dots' reading where it passes its
    # screens; this class is the trace of every page that KEPT a km-ocr read the frozen check records.
    _c(
        id="ingest.ocr_letter_order",
        plane="ingest",
        shape="E",
        # WARN, never FAIL and never an act: the frozen bars were calibrated on PDF text layers, not
        # on OCR output, so this is a reading an admin looks at (the admin-notified rule). The WRITER
        # records `warn` only when a `reversed` page is live in canon or held (OI-1089), `info` otherwise.
        tier="warn",
        title="OCR page kept a km-ocr read with reversed-letter-order evidence (Arabic script)",
        # no `oi`: the class is owner ruling R-143-60's; the controller files the item (the owed km-ocr
        # Persian reading itself is OI-868, a different thing)
        persists=(
            "km.degradations (one throttled row per DOCUMENT; warn when a reversed page is live or held in "
            "canon, else info) + km.audit_log 'ingest.ocr_letter_order' (one row per DOCUMENT, "
            "per-page counts) + documents.meta.ocr_letter_order (page lists per verdict / "
            "live_reversed_pages / counts)"
        ),
        throttled=True,
        note=(
            "Written by the OCR stage's completing commit ONLY with "
            "[ocr].hybrid_picture_dots_select_arabic on and an active language registering the "
            "'arabic' text-layer check (km.ingest.ocr._persist_ocr_letter_order). The population is "
            "the OCR pages whose canon text is km-ocr's own: a Picture reroute the selection rules "
            "did not take (km.ingest.ocr.arabic_dots_selection refused dots' reading, by the closed "
            "vocabulary ARABIC_REFUSALS, or had no reason to act), a dots fallback, an incumbent "
            "page. A page whose text WAS taken from dots is not here: it is counted by "
            "documents.meta.ocr_hybrid_dots_selected_pages under the reasons kmocr_runaway_arabic / "
            "kmocr_reversed / arabic_picture_page (the last: R-147-64's widening, lever "
            "[ocr].hybrid_picture_dots_select_arabic_all; with it on, a Picture reroute keeps km-ocr's read "
            "only where dots' reading failed a screen, is not Arabic-script dominant, or km-ocr found no "
            "text). The verdicts are km.ingest.text_layer.REPORTED_REASONS, read under "
            "TC-FA-7's frozen bars — calibrated on PDF text layers, NOT on OCR output, which is why "
            "this record is a reading and not a gate (its one act is the OI-1089 hold below). "
            "`live_reversed_pages` are the `reversed` pages neither "
            "already quarantined OCR_RUNAWAY nor HELD: their mirrored words are retrievable and "
            "extractable, and a Persian search will not match them. `held_reversed_pages` (OI-1089, "
            "owner R-143-82) are the `reversed` pages that kept km-ocr's read (km.ingest.ocr."
            "LETTER_ORDER_HOLD_ROUTES: dots_fallback, a refused picture_reroute, the incumbent routes) that the same commit HELD as a "
            "region-scope OCR_REVERSED_TEXT quarantine (km.ingest.ocr.letter_order_hold): hidden from "
            "retrieval and extraction until `km ingest region-accept`; severity is warn when either "
            "list is non-empty. LIMIT: a bidi mark inside a word splits it for the frozen check (a false "
            "negative, never a false hold). Counts and page numbers only, never text. "
            "Ledger counts are a LOWER BOUND (the per-class throttle, and the write living inside "
            "the OCR stage's commit transaction); the per-document truth is the meta key. Nothing "
            "in THIS record quarantines, degrades a claim or flips a lever (the hold is its own region row)."
        ),
    ),
    _c(
        id="ingest.force_accept",
        plane="ingest",
        shape="S",
        tier="warn",
        title="Operator force-accepted a quarantined document",
        oi="OI-143",
        persists="km.documents.status + km.doc_regions.status ('degraded')",
        surfaced_by="km status Pipeline: 'degraded regions' line",
        note=(
            "Its claims-plane CONSEQUENCE is claims.advisory (advisory_reason += 'force_accept') "
            "— a link no surface drew before the catalog."
        ),
    ),
    _c(
        id="ingest.encoding_residue_region",
        plane="ingest",
        shape="S",
        tier="warn",
        title="E-mail body kept with isolated C1 control residue — claims advisory",
        oi="OI-917",
        persists=(
            "km.doc_regions code='ENCODING_RESIDUE' status 'degraded' (+ an audit row "
            "'encoding_residue_region' on FIRST insert only)"
        ),
        surfaced_by="km status Pipeline: 'degraded regions' line",
        note=(
            "Controller D-491: one or two C1 controls with no mojibake-shaped evidence "
            "(km.ingest.mojibake.C1_DEGRADE_MAX) keep the document and its exact text; its claims "
            "are minted advisory (advisory_reason 'encoding_residue'). More residue is a doc-scope "
            "ENCODING quarantine (reason 'mojibake') instead."
        ),
    ),
    _c(
        id="ingest.digit_map_region",
        plane="ingest",
        shape="S",
        tier="warn",
        title="PDF pages whose digits may be wrong (a faulty digit map that was not repaired): claims advisory",
        oi="OI-1230",
        persists=(
            "km.doc_regions code='TEXT_LAYER_DIGIT_MAP' status 'degraded' (+ an audit row "
            "'text_layer_digit_map_region' when a region is new); per document documents.meta.digit_map"
        ),
        probe="digit_map_regions",
        label="digit-map regions",
        budget_ms=10,
        note=(
            "Owner R-147-125; D-3012. With [pdf_text] digit_map = 'repair', a change requires independent outline "
            "evidence. A credible font map alone against the PDF map routes the pages that draw the digit to OCR instead (digit_map."
            "ocr_routed_pages). A region stands for other refusals: the native pages that draw the "
            "font keep their text, and their claims are minted advisory (advisory_reason 'text_layer_digit_map'). "
            "documents.meta.digit_map.refusals names the guard. STATE: the next parse of the document rewrites or "
            "clears it. A font whose evidence agrees, or that no evidence reaches, is never a region: it is counted on "
            "the stamp (fonts_verified / fonts_undecided), report-only. 'Clean' on the stamp covers fonts_verified "
            "ONLY: simple and non-TrueType fonts and fonts written inline in a page's resources are never read "
            "(fonts_out_of_scope). Scope of the advisory: claims; relations and harvested identifiers of such a page "
            "keep its digits."
        ),
    ),
    _c(
        id="ingest.letter_damage_kept",
        plane="ingest",
        shape="E",
        tier="warn",
        title="PDF pages kept with a few letters their font does not name (a glyph number stands in the text)",
        oi="OI-1284",
        persists=(
            "km.degradations (one row per parse of such a document, unthrottled; detail = pages, unnamed letters, the "
            "highest share) + documents.meta.letter_damage (kept_pages / ocr_routed_pages / foreign_letters)"
        ),
        surfaced_by=(
            "km status 'instrumented events' line (letter_damage_kept=N, WARN); per document, past the line's window: "
            "documents.meta.letter_damage"
        ),
        note=(
            "Below km.ingest.letter_damage.UNREADABLE_SHARE (2.5 percent of the page's visible characters), and with under half "
            "of all its characters unnamed, only a sign that stands by itself stays searchable and claim-eligible. One "
            "lost in a word, number or unit goes to OCR even below both bars (D-3012) "
            "(ocr_routed_pages, no row). Mostly bullets and dot leaders; a number lost at the start of a line looks the same: ACT = look at the page when a value matters. A non-PDF "
            "text with letters of unrelated scripts inside its words writes an info row with the count: nothing is held."
        ),
    ),
    _c(
        id="ingest.margin_numbers_kept",
        plane="ingest",
        shape="E",
        tier="warn",
        title="line-numbered PDF that kept number lines which do not count its lines (years, values, or unread margins)",
        oi="OI-1238",
        persists=(
            "km.degradations (info, one row per parse of such a document, unthrottled; detail = pages, lines) + "
            "documents.meta.margin_lines (lines by page)"
        ),
        surfaced_by=(
            "km status 'instrumented events' line (margin_numbers_kept=N (info)); per document, past the line's window: "
            "documents.meta.margin_lines"
        ),
        note=(
            "D-3012: km.ingest.parse.margin_number_lines removes only numbers that count the lines; in doubt they stay. `info`: "
            "a column of years kept is the rule WORKING. ACT = look at the document when its facts fail to quote: "
            "margin numbers whose count could not be followed stand between its lines and cost facts that cross a line end."
        ),
    ),
    # Session 147 lane s147-valueonly (OI-1303, D-3204): a resolved document whose label-less values the lever ON did
    # not mint. Its writer records `info` (the rule working), unthrottled, one row per resolve of such a document.
    _c(
        id="claims.label_less_value_drop",
        plane="claims",
        shape="E",
        tier="warn",
        title="Values with no printed label (legend bins, axis ticks, bare table cells) not minted as claims",
        oi="OI-1303",
        persists=(
            "km.degradations (info, one row per resolve that dropped >= 1 claim, unthrottled; detail = counts by region "
            "and rule) + km.audit_log action='claim.label_less_value' (one per resolved document, in EVERY lever state: "
            "the would-drop census, counts and claim ids only)"
        ),
        surfaced_by=(
            "km status 'instrumented events' line (label_less_value_drop=N (info)); per document: km.audit_log "
            "action='claim.label_less_value'"
        ),
        note=(
            "OI-1303 (km.claims.label_less_values): inside figure text or a detected cell run, a claim whose cited unit "
            "holds only its value is not minted when its attribute is printed nowhere in the chunk (V1; the ladder "
            "rules V2 were removed, D-3239). INERT unless "
            "[claims].label_less_value_drop = true, or the twin rule [claims].catch_all_twin_drop = true "
            "(km.claims.catch_all_twin: a nameless copy of a named fact; detail catch_all_twin_dropped) (km.toml-only, strict "
            "bools, default false); the census row says what "
            "a dark lever would drop. `info`: the rule working. What it costs is claims, never retrieval: the text "
            "stays findable and the claim stays in km.chunk_extractions. FALSE DROPS to look for: a translated or "
            "paraphrased attribute with no alias, a column-wise table whose header cells sit in the previous chunk. Resolve is insert-only: "
            "switching on removes nothing already minted; reversal = lever off + re-resolve."
        ),
    ),
    _c(
        id="ingest.digit_map_check_failed",
        plane="ingest",
        shape="E",
        tier="warn",
        title="PDF digit-map check failed: the document's digits stand unchecked, its claims canonical",
        oi="OI-1230",
        persists=(
            "km.degradations (warn, one row per parse of such a document, unthrottled; detail = mode, the exception "
            "class of a failed detector, fonts_unreadable) + documents.meta.digit_map (error / fonts_unreadable)"
        ),
        surfaced_by=(
            "km status 'instrumented events' line (digit_map_check_failed=N, WARN); per document, past the line's "
            "window: documents.meta.digit_map (error not null, or fonts_unreadable > 0)"
        ),
        note=(
            "Expected reading ZERO (0 detector errors and 0 unreadable fonts on the corpus' 300 PDFs at build time). The "
            "parse goes on with the digits the file's own maps name: a wrong map then reaches canon with no region and "
            "no advisory, which is why this is a warning and not a count on the stamp. A map whose ranges expand past "
            "1,000,000 codes is refused and counted here. ACT: find the cause (a library change, a broken font), then "
            "parse the document again; the next clean parse rewrites the stamp, this row stays."
        ),
    ),
    _c(
        id="ingest.digit_map_repaired",
        plane="ingest",
        shape="E",
        tier="warn",
        title="PDF whose digits were repaired with outline evidence (canon differs from the file's text layer)",
        oi="OI-1230",
        persists=(
            "km.degradations (info, one row per parse of a repaired document, unthrottled; detail = fonts_wrong, "
            "entries_repaired, entries_own_alone, evidence, chars_changed, pages_changed) + "
            "documents.meta.digit_map (the same counts)"
        ),
        surfaced_by=(
            "km status 'instrumented events' line (digit_map_repaired=N (info)); per document, past the line's "
            "window: documents.meta.digit_map (entries_repaired > 0)"
        ),
        note=(
            "Owner R-147-125; D-3012: every repair is visible. An info row records a repair, not proof of OCR quality. "
            "entries_own_alone > 0 identifies a legacy change without independent evidence: re-read the PDF."
        ),
    ),
    _c(
        id="ingest.eml_mojibake_suspect",
        plane="ingest",
        shape="E",
        tier="info",
        title="E-mail body READ as possible mojibake — flagged, not acted on",
        oi="OI-917",
        persists=(
            "km.degradations (info, per document; detail = documents.meta.mojibake_shape counts) "
            "+ documents.meta->'mojibake_shape' on every e-mail"
        ),
        throttled=True,
        surfaced_by=(
            "km status 'instrumented events' line (info); per document: "
            "documents.meta->'mojibake_shape'->>'suspect' (review r3 m1: kept OUT of "
            "/admin/quarantine, whose SPA table cannot render a flag-only row)"
        ),
        note=(
            "Controller D-514: the shape heuristic (repair + signature-count quarantine) ships OFF "
            "(km.ingest.mojibake.SHAPE_HEURISTIC_ENABLED). Every e-mail identify still persists the "
            "raw signature count, the skipped-coincidence count and the would-repair verdict, and "
            "raises this class when the raw count reaches SIGNATURE_MIN, so a body the heuristic "
            "would have repaired or held is discoverable while nothing is rewritten or held. Raw "
            "counts include coincidence shapes of genuine text (an all-caps Nordic line, a French "
            "ticket): this is a suspicion, read the per-document counts. Ledger counts are a lower "
            "bound (throttled); the per-document truth is the meta key."
        ),
    ),
    # Session 147 lane s147-titles (W11-5; owner R-147-10 option A; DESIGN-TITLES r3.1 s5, R2 / T2 / T6): document
    # display titles are taken from the document itself at ingest, FAIL OPEN. A title reader that raised, a title write
    # the database refused, a refused [titles] lever or a raising pick leaves the document with NO title (never a failed
    # parse or chunk) and this row, so the fail-open is discoverable (OI-29).
    _c(
        id="ingest.title_degraded",
        plane="ingest",
        shape="E",
        # WARN, never FAIL and never an act: a missing display title is cosmetic (the screens show the file name);
        # the admin is notified and decides (the admin-notified rule).
        tier="warn",
        title="Document display title degraded: a title reader, pick or write failed (no title shown)",
        oi="OI-29",
        persists=(
            "km.degradations (one THROTTLED row per occurrence; detail = stage, where and the exception TYPE "
            "name only) + the per-document markers documents.meta->'file_title'->'error' (parse) and "
            "documents.display_title_ref->'error' (the pick)"
        ),
        throttled=True,
        note=(
            "Written by km.titles.pick in the parse and chunk stages' commit transactions (record(conn=) in its "
            "own savepoint, after the per-document marker): a reader that raised in prepare, a refused [titles] "
            "lever, a raising pick, or a title UPDATE the database refused. The document gets no display title "
            "(NULL: the screens show the file name) and is never failed or quarantined for it. Rows are THROTTLED "
            "per class, so the row count is a LOWER BOUND: the exact per-document count is the two markers. The "
            "detail carries the exception TYPE name only (its text can carry the title). Display only: nothing "
            "here touches documents.title, a model input or answer text. NOTHING is automatic: the admin may "
            "inspect the document and re-run its parse or `km titles repick` (ING.21 first)."
        ),
    ),
    _c(
        id="ingest.eml_ancestor_wait_expired",
        plane="ingest",
        shape="E",
        tier="info",
        title="E-mail reply stopped waiting for its ancestor — quoted text left unmarked by the verbatim pass",
        oi="OI-1190",
        persists=(
            "km.degradations (info, per document, unthrottled; detail = the wait record) "
            "+ documents.meta->'ancestor_wait' (outcome 'expired')"
        ),
        surfaced_by=(
            "km status 'instrumented events' line (info); per document: "
            "documents.meta->'ancestor_wait'->>'outcome' = 'expired'"
        ),
        note=(
            "Session 147 lane s147-emlorder (OI-1190): a reply's normalize waits, bounded by "
            "[ingest].eml_ancestor_wait_max waits of eml_ancestor_wait_delay_s (twice that when the ancestor "
            "is itself a reply), while its In-Reply-To ancestor exists without a canonical text or is not "
            "found while an e-mail identify job is pending. Past the bound it proceeds with the marker "
            "patterns only, so an unmarked quote of the ancestor becomes fresh text whose claims duplicate "
            "the ancestor's (the defect the wait exists to prevent; nothing re-marks it later, R-147-5). "
            "Expected reading zero: a row is an ancestor held, failed or stuck before its canon, or a "
            "Message-ID cycle. Successful waits are countable without this class: "
            "documents.meta->'ancestor_wait' with another outcome, and non-empty meta->'quoted_spans_ancestor'."
        ),
    ),
    _c(
        id="ingest.eml_body_repaired",
        plane="ingest",
        shape="S",
        tier="info",
        title="E-mail body text REWRITTEN by the deterministic mojibake repair",
        oi="OI-917",
        persists=(
            "km.documents.meta->'encoding_repair' (non-null: declared charset, c1_as_cp1252, "
            "double_utf8_runs; counts only)"
        ),
        surfaced_by=(
            "not on km status yet; with SHAPE_HEURISTIC_ENABLED off (D-514) the only rewrite is "
            "the live remap of a label onto its windows code page (iso-8859-1, D-520; iso-8859-9, "
            "iso-8859-11 and tis-620, OI-1017), so this counts those: "
            "SELECT count(*) FROM km.documents WHERE "
            "jsonb_typeof(meta->'encoding_repair') = 'object'"
        ),
        note=(
            "Review F3 (session 143): the repair rewrites canonical text with a known non-zero "
            "false rate (the guard's residual shapes, and a mail that QUOTES mojibake as its "
            "subject), so every repaired document stays countable for audit. Inventoried, no "
            "probe line yet."
        ),
    ),
    _c(
        id="ingest.extract_truncated_region",
        plane="ingest",
        shape="S",
        tier="warn",
        title="Claim extraction partially failed for a page range",
        oi="OI-143",
        persists="km.doc_regions code='EXTRACT_TRUNCATED' (+ an audit row on FIRST insert only)",
        # OI-980 / owner R-145-35 (session 145, lane s145-oi980): the marked extraction-loss regions raise an ADMIN
        # ALERT (discoverability, OI-29). Before it the class had no probe: the km status Pipeline 'degraded regions'
        # line counted it (it still does, beside the OCR force-accept and ENCODING_RESIDUE codes), the catalog posted
        # it `unsurfaced` and no `km health` run alerted on it.
        probe="extract_loss_regions",
        label="extraction-loss regions",
        budget_ms=20,
        note=(
            "STATE, not a window: a region stands from the extract commit that lost the chunk (every claim pass "
            "failed it; the same commit writes one claims.extract_chunk_lost ledger row). It CLEARS on a FULL extract"
            " of the document (`km reextract --doc`, or the next production extraction: the writer deletes and "
            "re-writes every row of this code for the document) or when the document is retired. A partial or "
            "single-chunk re-extract (OI-643) deletes only the rows lying wholly inside the pages its run fully "
            "covered, so a chunk it recovers on a page shared with other chunks, or a multi-page region recovered "
            "piecemeal, leaves the region and this alert standing (review M1): the alert's lever "
            "(extract_loss_full_reextract) names the full document re-extract. WARN at ONE region on a live document "
            "(WARN, never FAIL: the document's other chunks are stored and the lost chunk's text stays retrievable; "
            "only its claims are missing). Regions on rejected/superseded documents are named, never WARNed (OI-720)."
            " It NOTIFIES and never acts: `km health` writes its per-class alert "
            "(degradations.catalog:ingest.extract_truncated_region) with the document ids, page ranges and lost chunk"
            " seqs in its measured value AS AT THE ALERT'S OPENING (a standing key is never rewritten); `km "
            "degradations --json` prints them live. The page ranges are authoritative; the seqs are those of each "
            "document's LATEST ledger row, a hint: after a partial run an earlier run's seqs on another standing "
            "region may be missing, and a seq a partial run recovered may still be listed. The rendered line carries "
            "COUNTS ONLY (km status lines are quoted into records, LANE.09). A page 0-0 region is an unpaged format "
            "(html / txt / e-mail chunk at page 0): it spans the whole document. Standing key: the alert opens once "
            "and stays open while ANY region stands, so a NEW region under an open key writes no second alert "
            "(km.health.store.reconcile_alerts). The event class claims.extract_chunk_lost announces a new loss under"
            " its own key only when that key is not already open (the first loss after a quiet 24 h): losses inside a"
            " drain burst write no new alert under either key; the live km status line and km degradations --json "
            "move on every read. Blind spots: a lost chunk with a NULL page has no region (the ledger row is its only"
            " record) and a hard Gate C quarantine writes neither (OI-1030; the quarantine is that document's "
            "record). The audit write is idempotence bookkeeping, not the signal, so it STAYS and no ledger row is "
            "written (design §2.0). ⚠ audit count ≠ occurrence count."
        ),
    ),
    _c(
        id="ingest.extract_gate_advisory",
        plane="ingest",
        shape="S",
        tier="warn",
        title="Extract Gate C soft failure — claims KEPT",
        oi="OI-29",
        persists="km.documents.meta->'extract_gate' + audit 'extract_gate_advisory'",
        surfaced_by="km status Pipeline: 'extract-gate flagged docs' line",
    ),
    _c(
        id="ingest.gate_outcomes",
        plane="ingest",
        shape="S",
        tier="warn",
        title="Ingest gate outcomes (coverage / language / chunk-ratio / vector sanity)",
        oi="OI-29",
        persists="terminal document + region status",
        note=(
            "Gate D's nan / zero_norm vectors are an EMBEDDING-INTEGRITY signal that currently "
            "only ever appears as a document status. Session B."
        ),
    ),
    _c(
        id="ingest.native_ocr_mix",
        plane="ingest",
        shape="S",
        tier="info",
        title="Native-text / OCR page mix",
        oi="OI-29",
        persists="PageText.source per page on disk",
        note="Normal operation; the MIX RATIO is the quality signal. Informational; session B.",
    ),
    _c(
        id="ingest.typography_ocr",
        plane="ingest",
        shape="S",
        tier="info",
        title="Typography-repair prevalence",
        oi="OI-70",
        persists="km.documents.meta.typography_ocr",
        note="Informational; session B.",
    ),
    # OI-615 / owner ruling R-136-56 (session 136): a figure crop the visual embedder refused as
    # over its window used to fail the WHOLE embed job, leaving the document 'processing' — all
    # of its text unsearchable and no claims. Now it is shrunk once and retried; still refused,
    # its image vector is skipped and the document activates. This class makes that visible.
    _c(
        id="ingest.visual_embed_too_long",
        plane="ingest",
        shape="E",
        tier="warn",
        title="Figure crop over the visual embedder's window: shrunk once, or its image vector skipped",
        oi="OI-615",
        persists=(
            "km.degradations (one throttled row per DOCUMENT) + "
            "documents.meta.visual_embed_too_long (per document: shrink_factor, shrunk_n / shrunk[], "
            "skipped_n / skipped[] with chunk_id, image_path and reason, skip_reasons)"
        ),
        throttled=True,
        note=(
            "Writer: km.ingest.embed (the embed stage's commit, `conn=` mode — a rolled-back commit "
            "embedded nothing and leaves no row). Severity `warn` when any crop was SKIPPED (that "
            "chunk keeps embedding_v NULL; its caption is still chunks.text, so it stays in FTS and "
            "the text arm), `info` when every refused crop embedded after the ONE x0.5-per-edge "
            "shrink (km.ingest.figures.VISUAL_EMBED_SHRINK_FACTOR). Skip reasons are the closed "
            "vocabulary km.ingest.embed.VISUAL_SKIP_REASONS; `aspect_ratio_over_limit` is a crop the client "
            "refused UNSENT (long/short edge over km.ingest.dots_geometry.MAX_RATIO; skipped with no "
            "shrink, D-300). Only EmbedInputTooLong is handled: a "
            "transport, admission or other HTTP failure still fails the job (R-122-8/9), and so does a 400 "
            "for a crop whose longest edge (original or shrunk) is at/below "
            "km.ingest.figures.VISUAL_FITS_FLOOR_EDGE_PX — it provably fits the window, so it is a "
            "configuration fault: the job fails and `orchestrator.config:visual_embed_refuses_small_image` "
            "opens on the admin alert stream (OI-615 r1), never a skip here. Expected reading is zero; "
            "a non-zero count is a corpus with crops larger than the visual serve's window. Counts "
            "are a LOWER BOUND (the per-class throttle); the uncapped per-document census is the "
            "meta key, never this line. No lever, no threshold, no kill switch."
        ),
    ),
    _c(
        id="ingest.graphics_dropped",
        plane="ingest",
        shape="E",
        tier="warn",
        title="Graphics dropped instead of recovered as figures",
        oi="OI-252",
        persists=(
            "km.degradations (one throttled row per DOCUMENT) + km.audit_log "
            "'ingest.graphics_dropped' (one row per GRAPHIC, capped at "
            "[figures].audit_rows_per_doc with a summary row past the cap) + "
            "documents.meta.graphics_dropped (uncapped) / graphics_dropped_n (stored int)"
        ),
        throttled=True,
        note=(
            "A8 (design §3). Four carriers, each doing the job it is good at, because they "
            "answer different questions: the [[GRAPHIC-DROPPED …]] token in canonical text is "
            "what a HUMAN reading the canon (or a retrieval snippet) sees; the audit rows are "
            "the per-document FORENSIC read (id-bracketable through that document's job "
            "window); this ledger row is the alertable, countable one; the meta array joins a "
            "dropped graphic to its canonical marker span. Some drops are BY DESIGN and will "
            "never go to zero — a remote html <img> is never fetched (NFR-1 / OI-47), so a "
            "corpus of web captures renders a standing non-zero count. The census that reads "
            "the per-document count is km health's figures.drop_census, over documents.meta — "
            "deliberately NOT over km.audit_log, which has no natural bracket for a "
            "corpus-wide question (OI-201 cost shape, design §3)."
        ),
    ),
    _c(
        id="ingest.chunk_oversized",
        plane="ingest",
        shape="E",
        tier="warn",
        title="Chunks packed above the chunk target ceiling",
        oi="OI-29",
        persists="km.degradations",
        probe="chunk_oversized",
        label="oversized chunks",
        budget_ms=30,
        throttled=True,
        note=(
            "The packer cannot cut inside an atom, so an atom that alone exceeds "
            "`chunk.target_tokens_max` is emitted whole (chunk.py's `j = i + 1` branch). It is "
            "under `hard_cap_tokens`, so no gate fires and no error is raised — the whole "
            "900 -> 8,000-token band was invisible (E4 dossier D1 §1.6 defect 3). Advisory by "
            "design: an oversized chunk is retrievable and citable, it merely carries more than "
            "the retrieval budget was tuned for. Counts are a LOWER BOUND: the writer runs on a "
            "per-document path under the default 300 s per-class throttle, and because it writes "
            "in the chunk commit transaction a rolled-back stage both loses its row and (the "
            "throttle stamps `_last_write` BEFORE the INSERT) silences the class on that worker "
            "for the rest of the window. The class answers 'is this happening?', never 'how "
            "many documents'."
        ),
    ),
    # A8 / L2 (design §6.1, D-IMPL-258): the figure stage's delimiter REFUSAL. The model's
    # figure output did not honour the two-marker contract (markers absent, out of order, or an
    # empty transcription section), so NO `figure-text` fence was written: the whole output
    # stayed a retrieval-only caption and nothing from that figure reached canonical text. The
    # refusal is the safety mechanism working — which is exactly why it needs a surface: a
    # standing non-zero rate means figure recovery is silently not happening on that corpus
    # slice, and the D2 recall number would be read against a mechanism that mostly refused.
    _c(
        id="ingest.figure_text_unparsed",
        plane="ingest",
        shape="E",
        tier="warn",
        title="Figure text refused: no `figure-text` fence was written for a figure",
        oi="OI-252",
        persists="km.degradations",
        probe="figure_text_unparsed",
        label="figure text unparsed",
        budget_ms=30,
        throttled=True,
        note=(
            "POSTURE (S119 ALERTS A2.2, R-120-4): the line follows the WORST OCCURRENCE SEVERITY in "
            "the window; this writer STAYS `warn` (a per-row info could hide an all-empty serve) "
            "until a window-rate reading exists (ALERTS P6), so the line reads as before. "
            "WARN, never FAIL: a refused figure is exactly today's pre-A8 behaviour (a caption, "
            "extraction-ineligible), so nothing is lost relative to the incumbent — what is lost "
            "is the RECOVERY this item exists to deliver. Counts are a LOWER BOUND: the writer "
            "runs on a per-document path under the default per-class throttle and writes inside "
            "the figure stage's commit transaction, so a rolled-back stage loses its row (and the "
            "throttle stamps `_last_write` BEFORE the INSERT, silencing the class on that worker "
            "for the rest of the window). The class answers 'is this happening?', never 'on how "
            "many figures'. Read it beside `figures.recovery` in `km health`: this one says the "
            "model would not label a split, that one says the pipeline dropped the figure. "
            "The `by_reason` map is a CLOSED vocabulary, and every member is a fact about the "
            "model's ANSWER or about this document's own artifacts: `delimiters` / `empty` "
            "(the §6.1 split), `truncated` (plan RUNAWAY R3: the answer hit the figure cap "
            "before any transcription — a `length` cut whose split refused), "
            "`marker_impersonation` / `degenerate` (the canon guards), "
            "`image_rejected` (a 4xx ABOUT THE IMAGE — never a gateway 401/403/404 or a "
            "routing-marked 400, which mean the call reached no model) / `image_unreadable` "
            "(this document's derived file is missing/unreadable — never a worker-resource "
            "`OSError`), `quoted_span_unmappable` (the page carries quotes the fence would "
            "shift), `empty_paraphrase` (OI-487: the model wrote a SENTENCE saying no text is "
            "legible where the prompt asked for an empty section — withheld by the absence-"
            "statement guard; the row then also carries `by_arm`, the guard's lone/en/ru/zh arm "
            "counts, so a first ru/zh hit is visible). A transport, admission, gateway-config or timeout failure is NOT in it: "
            "it raises and FAILS THE JOB "
            "(visible in `km.jobs`), because a class titled `refused` that also counted 'the "
            "call never happened' would render a plane outage as a throttled warn row."
        ),
    ),
    # A8 / L2 (owner ruling, session 75, D-IMPL-258 re-put after D1b): the CHART GUARD fired.
    # A DIFFERENT cause from `ingest.figure_text_unparsed` and therefore a different class: the
    # model honoured the two-marker contract and the transcription half is real printed text,
    # but that text is chart AXIS SCAFFOLDING (a contiguous run of >= 3 bare unit-less number
    # lines — `figure_stage.is_axis_scaffolding`). In canon those numbers are quantities with no
    # subject and no unit, which is what extraction would mint claims from, so the figure falls
    # back to caption-only. Posture (a) stands; this is its one non-model brake.
    _c(
        id="ingest.figure_text_scaffold_only",
        plane="ingest",
        shape="E",
        tier="warn",
        title="Figure text withheld: the transcription half was chart axis scaffolding",
        oi="OI-252",
        persists="km.degradations",
        probe="figure_text_scaffold_only",
        label="figure text scaffold-only",
        budget_ms=30,
        throttled=True,
        note=(
            "POSTURE (S119 ALERTS A2.2, R-120-4): the line follows the WORST OCCURRENCE SEVERITY in "
            "the window; this writer STAYS `warn` (a per-row info would let an axis-ladder "
            "regression read OK) until a window-rate reading exists (ALERTS P6). "
            "WARN, never FAIL: the guard firing is the mechanism WORKING, and the figure keeps "
            "exactly its pre-A8 behaviour (a retrieval-only caption). It is surfaced because the "
            "rate is the number D2 condition 5 is read against — a chart channel that stays 0/4 "
            "because the guard withheld every chart is a different fact from a channel that "
            "stayed 0/4 because the model read nothing. Counts are a LOWER BOUND for the same "
            "two reasons as its sibling: the per-class throttle, and the write living inside the "
            "figure stage's commit transaction (a rolled-back stage loses its row, and the "
            "throttle stamps `_last_write` BEFORE the INSERT). The class answers 'is this "
            "happening?', never 'on how many figures'. It is NOT part of `figures.recovery`'s "
            "reading: that check FAILs on a figure-bearing document with zero `visual` chunks (a "
            "wiring break), and a scaffold-only figure still mints its visual chunk and its "
            "caption — it writes no `figure_text_span`, exactly as a §6.1 refusal does, which "
            "that check already reports as report-only. SCOPE, stated so the rate is not "
            "over-read (post-ruling review M2): the guard is the non-model mechanism for the "
            "axis-LADDER shape only. It does not catch a units-bearing fabrication or a "
            "one-line tick list, and over the six frozen D1b transcriptions it fires on the "
            "dp-chart alone — the airflow chart D2 condition 5 names passes it, so condition 5 "
            "stays a MEASURED bar read with this rate beside it, never a discharged one. A row "
            "whose `detail.scaffold_only[]` entry carries `stale_fence_kept` is a figure whose "
            "page was left alone by the unmappable-span branch: the guard fired but the "
            "PREVIOUS run's fence still stands in canon."
        ),
    ),
    # Session 81 (owner ruling RC, OI-337): the FURNITURE guard. A FOURTH cause and therefore a
    # fourth class. The model honoured the two-marker contract, the chart guard saw no ladder,
    # and what the transcription half carries is page FURNITURE — at most two alphanumerics in
    # total (`iv`, `4`), i.e. a folio off a near-blank page. E-final §G.2 found exactly that in
    # canon as 20-21-byte searchable chunks (`crypto_en_aes-fips197.pdf` p5/p9), which is the
    # measured case this class exists to make countable.
    _c(
        id="ingest.figure_text_furniture_only",
        plane="ingest",
        shape="E",
        tier="warn",
        title="Figure text withheld: the transcription half was page furniture only",
        oi="OI-337",
        persists="km.degradations",
        probe="figure_text_furniture_only",
        label="figure text furniture-only",
        budget_ms=30,
        throttled=True,
        note=(
            "POSTURE (S119 ALERTS A2.1/A2.2, R-120-4): the writer records `info` (the guard firing is "
            "a DESIGNED outcome) and the line follows the WORST OCCURRENCE SEVERITY in the window: "
            "an all-info window reads OK with its count kept and a `(designed)` tag. "
            "At most WARN, never FAIL: the guard firing is the mechanism WORKING, and the figure keeps "
            "exactly its pre-A8 behaviour (a retrieval-only caption). Read it beside "
            "`figure text scaffold-only`: that one says the transcription was an axis ladder, "
            "this one says it was a page number — a DIFFERENT cause with a different remedy "
            "(the page's OCR failed, and the figure route recovered its folio instead of its "
            "content). Counts are a LOWER BOUND for the same two reasons as its siblings: the "
            "per-class throttle, and the write living inside the figure stage's commit "
            "transaction (a rolled-back stage loses its row, and the throttle stamps "
            "`_last_write` BEFORE the INSERT). The uncapped census is "
            "`documents.meta.figure_furniture_only_n`, never this line. A row whose "
            "`detail.furniture_only[]` entry carries `stale_fence_kept` is a figure whose page "
            "was left alone by the unmappable-span branch: the guard fired but the PREVIOUS "
            "run's fence still stands in canon."
        ),
    ),
    # Session 130, lane W5 (owner ruling R-123-3, option (A); oi608wire PLAN.txt section 9, OI-608 W5): the ANALYZER
    # WITHHOLD. A FIFTH cause on the figure route: the model honoured the contract, every existing guard passed the
    # transcription, but the FIRST answer was CUT at the figure cap and the VALIDATED OI-608 analyzer BLOCKED it — so no
    # fence is written and the figure falls back to caption-only. Behind the km.toml-only lever
    # `[ocr].figure_cut_withhold` (code default False), refused ON at the stage start unless THE DOOR passes.
    _c(
        id="ingest.figure_text_analyzer_withheld",
        plane="ingest",
        shape="E",
        tier="warn",
        title="Figure text withheld: the OI-608 analyzer blocked a first answer cut at the figure cap",
        oi="OI-608",
        persists="km.degradations",
        probe="figure_text_analyzer_withheld",
        label="figure text analyzer-withheld",
        budget_ms=30,
        throttled=True,
        note=(
            "R-123-3 (owner, option (A)): an analyzer-blocked CUT figure transcription is withheld from canon, its "
            "description kept as the caption — the FIRST 2,048-token answer only (the 4,096 retry's answer is kept, "
            "R-122-26), never a stop answer, never an answer the existing guards already disposed of (they keep their "
            "own classes and win), never an error-block (a mapping carrying the `error` key is a VALIDATOR fault, never "
            "a figure fault — R-122-21 applied to canon; those stay kept and counted in "
            "`documents.meta.figure_analyzer_error_n`). Amends D-IMPL-259's figure-text-canonical default by citation. "
            "INERT unless `[ocr].figure_cut_withhold = true` (km.toml-only, strict bool), and the stage REFUSES that "
            "lever at its start unless the registered seam fn is the production analyzer at a VALIDATED triple "
            "(`figure_stage.analyzer_door_refusal`, src/km/ingest/figure_analyzer_validated.py) — the non-model "
            "mechanism (D-IMPL-191). POSTURE: the writer records `warn` (the furniture writer's rule: a class stays "
            "`warn` until a window-rate reading exists; this one has none yet — a later demotion is a records act); "
            "the line follows the WORST OCCURRENCE SEVERITY in the window, WARN never FAIL. Its false-positive bound is "
            "the certification's B-G reading (good cut transcriptions the analyzer blocks). Counts are a LOWER BOUND "
            "for the same two reasons as its siblings (the per-class throttle; the write living inside the figure "
            "stage's commit transaction). The uncapped census is `documents.meta.figure_analyzer_withheld_n`, never "
            "this line; the per-figure record reads `decision = analyzer_withheld`. A row whose "
            "`detail.analyzer_withheld[]` entry carries `stale_fence_kept` is a figure whose page was left alone by "
            "the unmappable-span branch: the withhold fired but the PREVIOUS run's fence still stands in canon."
        ),
    ),
    # S76 catalogue row 9 (owner ruling, the OI-45 residual): the SEARCHABLE-ONLY flip. The A8
    # figure recovery that S75 decision 10 keeps retrievable on an OCR_NO_TEXT / OCR_NEAR_BLANK
    # page lands `extract_eligible=false` — findable, but minting no claims. A THIRD cause and
    # therefore a third class: `figure_text_unparsed` is the model refusing, `scaffold_only` is
    # the chart guard withholding, this is the pipeline declining to BELIEVE a transcription it
    # did produce, because the page's own transcription is mistrusted. Without this row the
    # suppression is invisible on `km status` — `chunks` has no `meta` column, so the only other
    # carrier is a `documents.meta` rollup nothing renders.
    _c(
        id="ingest.figure_text_searchable_only",
        plane="ingest",
        shape="E",
        tier="warn",
        title="Figure recovery kept searchable-only: no claims minted from it",
        oi="OI-45",
        persists="km.degradations",
        probe="figure_text_searchable_only",
        label="figure text searchable-only",
        budget_ms=30,
        throttled=True,
        note=(
            "POSTURE (S119 ALERTS A2.1/A2.2, R-120-4): the writer records `info` (the flip is the "
            "D-IMPL-267 ruling working) and the line follows the WORST OCCURRENCE SEVERITY in the "
            "window: an all-info window reads OK with its count kept and a `(designed)` tag. "
            "At most WARN, never FAIL: the flip is the ruling WORKING. What it costs is claims — the "
            "recovery is retrievable and a human can read it, but nothing extracts from it "
            "until the page is cleared, so a standing non-zero rate means a slice of the "
            "corpus is being recovered for search and not for the claim store. Read it beside "
            "`region quarantines`: this line counts documents, that one counts the pages that "
            "caused them. Counts are a LOWER BOUND for the usual two reasons — the per-class "
            "throttle, and the write living inside the `chunk` stage's commit transaction (a "
            "rolled-back commit loses its row, and the throttle stamps `_last_write` BEFORE "
            "the INSERT). The class answers 'is this happening?', never 'on how many chunks' "
            "— for that, read `documents.meta.figure_recovery_searchable_only`, which is "
            "uncapped and per document (BOTH decision points write both carriers — the "
            "chunk stage's insert and the region re-apply twin — so the T7 re-gating path is "
            "not a third, silent reason the count is low). REVERSAL, so the WARN has an end "
            "condition — written out once in `km.ingest.chunk`'s module docstring, which is "
            "the authoritative copy: `UPDATE km.chunks SET extract_eligible = true` over the "
            "rollup's `seqs` `AND NOT graphic_dropped` (OI-323: a hand-copied runline must "
            "never make a drop marker extractor input), THEN `km reextract --doc <id>` (the "
            "UPDATE must come first — the "
            "`only_chunks` path applies the same filter). NEVER "
            "`POST /admin/quarantine/{doc_id}/rerun`: it re-runs the FULL pipeline from "
            "`identify`, which deletes the region row, lets `ocr` re-assert it and re-applies "
            "the flip. `A human clears the page` is the audited act `km ingest region-accept "
            "--doc-id <uuid> --pages <a-b> --actor <who> --reason <why> --apply` (OI-624): the "
            "region row goes 'degraded' (so a later chunk-stage re-run does not re-flip), this "
            "flip is lifted on the range through the rollup's own writer, and exactly that "
            "range is re-extracted."
        ),
    ),
    # Session 147 lane s147-oi1226 (OI-1226, owner ruling R-147-122 option (a); DESIGN-OI1226-r0 R1-R3): a passage
    # printed as COLLAPSED NUMBERED TABLE ROWS (cells with nothing between them; the boundary is not in the file) lands
    # SEARCH-ONLY behind the km.toml-only lever [chunk].collapsed_rows_searchable_only. A cause of its own (the
    # pipeline declining to take facts from text whose cell boundaries were lost before the file was made), so its own
    # class, on the instrumented-events line (its writer records `info`: "(info)", no amber; the line's budget is
    # shared, the section budget is full).
    _c(
        id="ingest.collapsed_rows_searchable_only",
        plane="ingest",
        shape="E",
        tier="warn",
        title="Passage of collapsed numbered table rows kept searchable-only: no claims minted from it",
        oi="OI-1226",
        persists=(
            "km.degradations (info, one row per flipping chunk-stage run of a document, unthrottled; detail = the "
            "rollup) + documents.meta->'collapsed_rows_searchable_only' (reason, detector_version, chunk_count, "
            "pages, seqs = the exact reversal list, per chunk row_lines / run_rows / other_lines; counts only)"
        ),
        surfaced_by=(
            "km status 'instrumented events' line (collapsed_rows_searchable_only=N (info)); per document: "
            "documents.meta ? 'collapsed_rows_searchable_only'; the report-only census "
            "`km ingest collapsed-rows-census` (the detector's would-flag count beside the landed one, and the "
            "fact-side Method B line)"
        ),
        note=(
            "OI-1226 (owner R-147-122): rule T-ROW (km.ingest.collapsed_rows.has_run) reads a text chunk's line shape "
            "only (>= 3 consecutive lines that start and end with digit runs around >= 2 letter words, one end glued "
            "to a letter of a spaced script, one end a counter rising by 1); it never reads a value's shape. INERT "
            "unless [chunk].collapsed_rows_searchable_only = true (km.toml-only, strict bool, default false). POSTURE: "
            "the writer records `info` (the flip is the ruling WORKING, a designed outcome: the figure_text_"
            "searchable_only precedent) and is UNTHROTTLED (rare by construction: 1 document in 1,070 on the old store "
            "and 1 in 217 on the new one at design time), so the ledger count is exact up to a rolled-back chunk "
            "commit. What it costs is claims, never retrieval: the passage stays retrievable and quotable; a mixed "
            "chunk loses its prose facts too (the rollup's other_lines counts them, review m-10). A row names a "
            "document whose passage is ALREADY search-only: look at it once and tell the owner (R-147-123; the census "
            "names it as newly_search_only), nothing to reload. The census's would-flag-but-eligible count names "
            "documents chunked with the lever off (remove-and-reload list, R-147-56 / R-147-123). FALSE FLIPS to look "
            "for (synthetic only; 0 of the 30,968 other text chunks of the two stores at build time): a properly "
            "spaced numbered list whose rows END in a letter-digit code (a standard number, a thread size, a nominal "
            "diameter), and numbered references, contents lines, affiliations or code lines whose leading number is "
            "glued and whose line ends in a number; such a passage loses good facts. REVERSAL is written "
            "once, in km.ingest.collapsed_rows' module docstring (UPDATE the rollup's seqs eligible AND NOT "
            "graphic_dropped, drop the rollup key, THEN `km reextract --doc <id>`); a full rerun re-applies the flip "
            "while the lever is on. Never the figure rollup (figure_recovery_searchable_only): region-accept lifts "
            "only that one, so a collapsed FIGURE text on an OCR-failure page, which that rollup alone lists, is "
            "extracted after a region-accept and the census then names it."
        ),
    ),
    # ---------------------------------------------------------------- 2.4 synthesis plane
    _c(
        id="synth.projection_truncated",
        plane="synth",
        shape="S",
        tier="warn",
        title="Pages published with a truncated claim set",
        oi="OI-195",
        persists="the rendered TRUNCATED footer in km.page_revisions.markdown",
        probe="projection_truncation",
        label="projection truncation",
        budget_ms=150,
        timeout_ms=300,
        note=(
            "OI-437 (session 100): the hard stop is STATED (300 ms), split 200 ms exact / "
            "100 ms bounded. UNINDEXED this read was a SEQUENTIAL DETOAST of every "
            "page_revisions row — MEASURED on live km (2026-09-20) at 269.4 ms over 70,015 "
            "buffers, 95,243 rows filtered, i.e. OVER its own 150 ms budget warm and cancelled "
            "cold (the session-99 UNKNOWN). Migration 0048 adds the partial index "
            "page_revisions_truncated_footer_idx on the SAME marker literal, which makes the "
            "read a scan of the matching rows only; the probe's marker is INLINED, not bound — "
            "measured both ways, a bound marker reaches the index in a CUSTOM plan and LOSES it "
            "under a GENERIC one (psycopg3 auto-prepares), i.e. an index that works until it "
            "silently stops. "
            "The strongest pattern in the codebase — the ARTEFACT declares its own degradation. "
            "Wave 1 made the page honest; this makes the FLEET honest, because before it you "
            "had to grep markdown to know how many pages were affected."
        ),
    ),
    _c(
        id="synth.page_input_missing",
        plane="synth",
        shape="S",
        tier="warn",
        title="Page regeneration skipped (input gone)",
        oi="OI-133",
        persists="km.jobs.reason_code='page_input_missing'",
        probe="regen_skips",
        label="regen page skips",
        budget_ms=100,
        # The S55 review's wiring rule: a class whose data lives on this probe's line is
        # COVERED here, not left surfaced_by-only, so the drill-down posture agrees with the
        # status line (the report resolves covered classes through covers/covered_by).
        covers=("synth.page_retired_no_citable_content",),
        note=(
            "The swallow is LABELLED now; the residue is legacy NULL reason_code rows, which "
            "this probe turns into a named, closeable cohort rather than an open defect."
        ),
    ),
    _c(
        id="synth.page_retired_no_citable_content",
        plane="synth",
        shape="S",
        tier="warn",
        title="Published page retired (projection lost all citable content)",
        oi="OI-245",
        persists=(
            "km.pages.current_rev=0 with revisions present + "
            "km.jobs.reason_code='retired_no_citable_content'"
        ),
        surfaced_by=(
            "km status Degradations: 'regen page skips' line "
            "(reason_code retired_no_citable_content)"
        ),
        note=(
            "The OI-245 live-page twin of no_citable_content (S54): a regen whose draft is "
            "entirely non-citable used to be a silent no-op, leaving the published projection "
            "serving excluded material. retire_page() now un-publishes it (reversible; review "
            "items stay open; publish_page_diff 409s on the retired shape). Each retirement is "
            "a deliberate safety act worth noticing, not an error — but a spike in this count "
            "means the claim store is losing citable ground under live pages."
        ),
    ),
    _c(
        id="synth.auto_resolved",
        plane="synth",
        # RECLASSIFIED from E to S (design §2.0): the km.audit_log write STAYS. It is the
        # FORENSIC record that makes a revert possible — it carries the closed-item id list —
        # and it is an invariant-3 artefact, not telemetry. Duplicating it into the ledger would
        # create exactly the second source of truth §1 rejects.
        shape="S",
        # FAIL-capable by design §5.2 rule 2 (invariant risk): the ROUTINE posture is WARN — a
        # machine close is legitimate — but a machine close landing on an item that carries a
        # HUMAN decision is an invariant-3 breach, and a breach that cannot turn the exit code
        # red is not enforced.
        tier="fail",
        title="Review items closed by the machine (invariant-3 monitor)",
        oi="OI-133",
        persists="km.review_items status='auto_resolved' + decided_by='system:*' + audit row",
        probe="review_auto_closures",
        label="review auto-closures",
        budget_ms=150,
        note=(
            "Invariant 3 says humans adjudicate. Machine closes must never masquerade as human "
            "decisions — and until this probe, NOTHING checked that they don't. There was no "
            "review-queue line at all."
        ),
    ),
    # ---------------------------------------------------------------- 2.5 embedding integrity
    _c(
        id="embed.integrity_recovered",
        plane="embed",
        shape="S",
        tier="fail",
        title="Embedding sentinel anomaly (incl. recovered-on-retry)",
        oi="OI-116",
        persists="km.embed_probe via embed_health.record_event",
        surfaced_by="km status Pipeline: 'embed canary' line (FAIL counts as a problem)",
        note="The best-covered class in the codebase; registered so the vocabulary is complete.",
    ),
    _c(
        id="embed.sentinel_unreadable",
        plane="embed",
        # WRITER LANDED (session 29 sprint wave 4, integration): the lane-SB patch to
        # `LLMClient._load_sentinel_reference` was held back while `llm.py` was concurrently
        # owned by the OI-179 gateway-ledger lane; it is applied now, on top of that lane's
        # changes. The read side was already wired (`probes._INSTRUMENTED_EVENT_CLASSES`).
        shape="E",
        tier="fail",
        title="Sentinel reference pin unreadable — the canary's C2b check silently no-ops",
        oi="OI-116",
        persists="km.degradations",
        throttled=True,
        note=(
            "The worst shape in the inventory: the pin file is present but corrupt or "
            "vector-less, _load_sentinel_reference returns None, the CANARY's C2b leg (and the "
            "re-pin's; production text requests load the pin only with the R-122-38 "
            "[embeddings].integrity_sentinels lever on) silently no-ops for that model — and "
            "every surface stays green. A no-op integrity checker reported as healthy. ⚠ A "
            "MISSING pin records NOTHING — absence is a legitimate pre-embed-probe state "
            "already surfaced by the km status pin line."
        ),
    ),
    _c(
        id="embed.dup_scan",
        plane="embed",
        shape="S",
        tier="warn",
        title="Cross-request embedding attractor groups",
        oi="OI-125",
        persists="km.embed_dupscan last-scan summary row",
        surfaced_by="km status Pipeline: 'embed dup scan' line",
        note=(
            "WARN-never-FAIL by design (the fault is owner-side). Session B adds the STALENESS "
            "check it lacks: today the line reports the last scan, so if scanning stops the line "
            "goes stale rather than red — unlike the backup line, which does check age."
        ),
    ),
    # ---------------------------------------------------------------- 2.6 model-call layer
    _c(
        id="llm.transport_retry",
        plane="llm",
        # S, not E, ON PURPOSE — see the note. record() refuses S, which is what structurally
        # keeps this class single-homed in its own ledger instead of flooding km.degradations.
        shape="S",
        tier="warn",
        title="LiteLLM transport retry (timeout / connect / 429 / 5xx / 408 / 499)",
        oi="OI-179",
        persists=(
            "km.common.gateway_ledger — append-only JSONL at "
            "/srv/km/derived/gateway-ledger/<day>/<host>-<pid>.jsonl, ONE record per ATTEMPT "
            "(kill switch KM_GATEWAY_LEDGER=0)"
        ),
        note=(
            "OI-179's per-request gateway ledger, and the largest single item in the epic: it "
            "is the reason the run scorecard's timeout/499 census was unanswerable. Design F-3 "
            "anticipated that at one row per retry a 500-doc campaign would flood "
            "km.degradations, so this class got its OWN home — a file, not a table, for three "
            "reasons the module documents: attempt volume (millions per campaign), the 116/120 "
            "connection budget (a per-request DB write from 45 workers is exactly what "
            "D-IMPL-69 forbids), and the fact that the question is asked OFFLINE after a drain. "
            "OWED: a probe over an AGGREGATE of the ledger (counts per model x outcome x hour) "
            "so km status can render a posture; the per-attempt records never move into "
            "Postgres. Reader today: gateway_ledger.census()."
        ),
    ),
    _c(
        id="llm.served_model_fingerprint_lost",
        plane="llm",
        # WRITER LANDED alongside embed.sentinel_unreadable (session 29 sprint wave 4,
        # integration), in `LLMClient.served_model_fingerprint`'s swallowing except.
        shape="E",
        tier="info",
        title="Served-model fingerprint probe failed (swallowed)",
        oi="OI-29",
        persists="km.degradations",
        throttled=True,
        note=(
            "The fingerprint is MODEL-ATTRIBUTION evidence: without it a measurement cannot "
            "later be tied to the weights that produced it. Best-effort by design and its "
            "failure was swallowed with a log line; it now also writes a ledger row."
        ),
    ),
    _c(
        id="llm.timeout_config",
        plane="llm",
        # OI-750 (session 136): written by LLMClient._observe_alert for an OBSERVE-mode (retrieval-phase)
        # generating call on an alias [llm.deadline_observe] lists.
        shape="E",
        tier="fail",
        title="Retrieval-phase timeout configuration: no rate known, or derived T above the gateway",
        oi="OI-750",
        persists="km.degradations",
        throttled=True,
        note=(
            "Owner rule (session 121; R-122-21/22/29): a generating call's timeout is derived from its "
            "budget and the current full-load rate, and a wrong timeout VALUE is a configuration alert, "
            "never an item fault. warn / suspect no_rate_known: no live-book rate and no seed, so the "
            "caller's FIXED timeout stood (fix: a measured [llm.deadline_observe] seed_rate_tps). fail / "
            "suspect gateway_timeout_below_budget_at_rate: the derived T exceeds the ALIAS's own gateway "
            "timeout (read from /model/info; the [extraction] mirror only as the named fallback), so the "
            "call went with its full budget at read timeout min(T, that gateway + 100) (fix: the owner's "
            "gateway timeout). Also written (warn, dark_client) for a client with no dispatcher."
        ),
    ),
    _c(
        id="llm.decide_unavailable",
        plane="llm",
        # Session 142 lane d3-plumb (plan lane F-PLUMB item 6; owner task R-142-3): written by the model client's
        # fallback method — the ONLY way a product site asks the d3 decision model (the method is deliberately not
        # named here: tests/unit/test_thinking_default_pin.py lists every module that names it). No live path calls
        # it in Wave 9 (offline readings only), so the honest expected reading is zero until the owner turns a d3
        # lever on.
        shape="E",
        tier="fail",
        title="d3 decision plane not used: the calling site ran today's path",
        oi="OI-879",
        persists="km.degradations",
        throttled=True,
        note=(
            "A site that asks the d3 decision model (stable name km-decide, a gateway path route) FALLS BACK "
            "SILENTLY to today's path when d3 cannot be used, and this row is the admin's notice. Nothing is "
            "switched off: the next call asks again. detail.site names the calling site and detail.cause says why "
            "— warn: not_configured (no [decide] table or no gateway URL / key), admission (the dispatcher does not "
            "serve or cannot place the engine), transport, http_5xx, http_408, http_429 (a 4xx is never sent "
            "again), identity_unread (a pinned identity field or the pin itself could not be read); fail: rejected "
            "(the route refuses the request as sent — a request bug or a moved route), response_contract (a 200 "
            "outside the response contract), identity_mismatch (the serve's ROOT or a SETTING is not the pinned "
            "one: every site threshold is fitted to one model and stops applying until [decide.pin] is re-read and "
            "the sites are re-fitted or confirmed; an engine-build difference alone is report-only and writes no "
            "row, EVAL.34). The detail carries codes, a status and field names only — never request or response "
            "text."
        ),
    ),
    _c(
        id="llm.decide_recorder",
        plane="llm",
        # Session 143 lane s143-d3rec (owner rulings R-143-11 / R-143-14; DESIGN r1 §10, review MAJOR-1 c and r1 m5):
        # the d3 RECORD-ONLY recorders' queue + sink km.decide_records (migration 0074). State-shaped: the probe reads
        # the table (never the unit, DEP.15). The honest expected reading is "off" until the owner turns a recorder
        # lever on at the GO.
        shape="S",
        tier="warn",
        title="d3 recorders: queue not draining or not recording",
        oi="OI-310",
        persists="km.decide_records (and km.ingest_session_metrics family decide_record for hook-side drops)",
        probe="decide_recorder",
        label="d3 recorders",
        budget_ms=30,
        note=(
            "d3 records beside production and decides nothing (R-143-11). WARN when a site's oldest pending row is "
            "older than 2 x its max_age_s (no drainer is sweeping: the km-decide-recorder unit is stopped or dead) or "
            "when rows are pending and none was recorded over max_age_s (the drainer is alive but paused on a d3 "
            "outage, or latched off by a pin mismatch). Production is untouched either way: the hook's INSERT carries "
            "the per-site bound, so the queue stays bounded with no drainer; the rows age out as dropped_stale. Act: "
            "read the drainer's journal and llm.decide_recorder_event / llm.decide_unavailable; starting or stopping "
            "the unit is the owner's act."
        ),
    ),
    _c(
        id="llm.decide_recorder_event",
        plane="llm",
        # Session 143 lane s143-d3rec: the recorders' event notices, written by km.decide.hooks (inside the stage
        # transaction under a savepoint, m15) and by the drainer (its own transaction).
        shape="E",
        tier="fail",
        title="d3 recorder event: a lever row invalid, a batch not written, the pin latch, retrieval drops",
        oi="OI-310",
        persists="km.degradations",
        throttled=True,
        note=(
            "detail.cause: config_invalid (warn: a [decide.record] row read as OFF — malformed, or the figure_gate "
            "lever refused until its image state shape is built, review Q4), enqueue_failed (warn: a site batch was "
            "rolled back to its savepoint — a lock or statement timeout, a missing table; the stage committed), "
            "retrieval_drops (warn: the /ask sites' accumulated capped / refused_full / enqueue_failed counts), "
            "pin_disabled (fail: the d3 serve's root or a setting is not the pinned one; the drainer latched "
            "recording off for its lifetime and voided the rows answered since its last good identity check; an "
            "engine-build move never latches, EVAL.34). Codes and counts only — never request, response or corpus "
            "text."
        ),
    ),
    _c(
        id="llm.ocr_max_tokens_default",
        plane="llm",
        shape="N",
        tier="info",
        title="OCR max_tokens fell back to the bare 8192 default",
        oi="OI-29",
        persists="nothing",
        note="Low volume, high confusion value. Assert-or-event; session B.",
    ),
    # ---------------------------------------------------------------- 2.7 ops posture
    _c(
        id="ops.backup_local_only",
        plane="ops",
        shape="S",
        tier="accepted",
        title="Backups are local-only (no off-host copy)",
        oi="OI-127",
        dimpl="D-IMPL-85/101",
        persists="nothing in the DB — stderr to journald + dump-file mtimes",
        surfaced_by="km status 'Backups:' section (_backup_posture)",
        # The non-dated end condition. OI-127 is REVERSAL-TRIGGERED rather than dated, and
        # D-IMPL-135 names the trigger: the local-only posture reverses the moment real team
        # documents ingest. Recorded here so the accepted risk carries its end condition as data
        # — inventing a date for it would fabricate an owner decision that was never made.
        reversal_triggers=(
            "real team documents ingest (D-IMPL-135) — the local-only posture reverses",
            "OI-127's off-host leg is built",
        ),
        note=(
            "The ACCEPTED tier's archetype: NFR-6 is KNOWINGLY unsatisfied and the owner "
            "re-affirmed the deferral, so the line is WARN-never-FAIL and must not turn a green "
            "pre-flight red. Rendered by the existing Backups: section, which sits OUTSIDE the "
            "DB block on purpose so it survives an unreachable database — the Degradations "
            "section does not, so this class is not duplicated into it."
        ),
    ),
    _c(
        id="ops.cluster_oom",
        plane="ops",
        shape="E",
        tier="fail",
        title="Unexplained Postgres restart (cgroup OOM)",
        oi="OI-201",
        persists="km.degradations (session B boot check)",
        # This class OWNS the session-B event line. The line reports EVERY newly-instrumented
        # event class in ONE bounded ledger read rather than spending a status line — and a cost
        # budget — per class on five classes whose honest expected reading is zero; the detail
        # names whichever ones actually fired. Ownership sits here because this is the
        # highest-severity member that HAS its writer: a line owned by a class nobody writes
        # would render a permanent, meaningless zero.
        probe="instrumented_events",
        label="instrumented events",
        budget_ms=50,
        covers=(
            "embed.sentinel_unreadable",
            "claims.sibling_reattribution_drop",
            "llm.served_model_fingerprint_lost",
            # OI-750: the retrieval-phase timeout-configuration alert (honest expected reading: zero).
            "llm.timeout_config",
            # Session 142 lane d3-plumb: the d3 fallback notice (expected zero: no live path asks d3 in Wave 9).
            "llm.decide_unavailable",
            # Session 143 lane s143-d3rec: the d3 recorders' event notices (expected zero with every lever off).
            "llm.decide_recorder_event",
            "claims.reference_plane_recover",
            "claims.spot_check_due",
            "ingest.graphics_dropped",
            "claims.contradict_pair_cap",
            # OI-1154 D5b (R-146-49): a document whose staged relations relate rejected in number (expected near zero).
            "claims.relation_rejects",
            # OI-1304 R-CITE (lane s147-refcite): claims in a run of reference entries not minted (info; inert unless
            # [claims].reference_entry_drop is on).
            "claims.reference_entry_drop",
            # Session 147 K3 lane L1a (CF-1): the conflict plane's small-supply state (written by lane L5; zero today).
            "claims.conflict_supply_too_small",
            # Session 147 lane s147-contra (C-6): a lit conflict gate reads dark under a moved identity (zero today).
            "claims.conflict_gates_darkened",
            # W8-3 lane L: OI-222's registry-cap degrade, and meta.marker_write_failed, which
            # until now was registered but rendered by NOTHING (shape='N', no probe, in no
            # covers tuple) — a FAIL-tier class describing the surface lying to itself, which
            # was itself invisible.
            "claims.attribute_registry_capped",
            "meta.marker_write_failed",
            # W8-4 lane C fold F2: the hybrid OCR fallback. Like graphics_dropped its honest
            # expected reading is not zero on a hybrid corpus — its job on the line is to make a
            # CHANGE in the fallback rate visible.
            "ingest.ocr_hybrid_fallback",
            # R-143-60: an OCR page that KEPT a km-ocr read with reversed-letter-order evidence (expected zero
            # outside Arabic-script scans; warn only when a reversed page is live in canon or held, OI-1089).
            "ingest.ocr_letter_order",
            # OI-615 / R-136-56: an over-window figure crop shrunk once or skipped (expected zero).
            "ingest.visual_embed_too_long",
            # OI-917 / D-514: an e-mail body flagged as possible mojibake (info; never acted on).
            "ingest.eml_mojibake_suspect",
            # OI-1190 (session 147 lane s147-emlorder): an e-mail reply's ancestor wait reached its bound (info).
            "ingest.eml_ancestor_wait_expired",
            # OI-1226 (session 147 lane s147-oi1226, R-147-122): a passage of collapsed numbered table rows landed
            # search-only (info; inert unless [chunk].collapsed_rows_searchable_only is on).
            "ingest.collapsed_rows_searchable_only",
            # OI-1230 (session 147 lane s147-oi1230, D-2207): the digit-map check failed (warn); a document's digits
            # were repaired (info).
            "ingest.digit_map_check_failed",
            "ingest.digit_map_repaired",
            # OI-1284 (session 147 lane s147-fontmap): PDF pages kept with letters their font does not name.
            "ingest.letter_damage_kept",
            # D-3012 (session 147 lane s147-ingpdf): number runs a line-numbered PDF kept (info).
            "ingest.margin_numbers_kept",
            # OI-1303 (session 147 lane s147-valueonly): label-less values not minted (info; inert with the lever off).
            "claims.label_less_value_drop",
            # Session 147 lane s147-titles (W11-5, R-147-10): a document display title degraded, fail open
            # (expected zero).
            "ingest.title_degraded",
            # S119 ALERTS row C3 (R-120-4): the attribute-filler EN fallback, rendered nowhere
            # until now; its writer records `info`, so it shows as "(info)" and adds no amber.
            "claims.attribute_filler_language_fallback",
            # D-383 m4: the unit-indexed relation step's failed chunks (expected zero; dark with the mode).
            "claims.relation_step_failed",
            # OI-1394: relations the check could not read (expected near zero; dark with [extraction].relation_check off).
            "claims.relation_check_unread",
            # OI-980: a chunk every claim pass failed (expected near zero).
            "claims.extract_chunk_lost",
            # ADOPT-XP2A (R-146-47, DESIGN-ADOPT-XP2A 7.3 (c)): a document whose prompt-variant claims passes dropped
            # many claims for a dangling subject id (expected near zero; dark under the base prompt).
            "claims.subject_id_dangling",
            # ADOPT-XP2A (RV-ADOPT m5 (b)): a prompt-variant entity id listed twice or referenced with conflicting
            # surfaces (expected zero; dark under the base prompt).
            "claims.entity_id_conflict",
        ),
        note=(
            "2026-08-04: a read-only query crossed the cgroup limit, the OOM killer took the "
            "postmaster, the cluster was down ~9 minutes and NOTHING alerted — it surfaced as "
            "906 connection-refused errors in a test gate. The session-B boot check "
            "(km.common.degradations.boot) compares pg_postmaster_start_time() with the "
            "restart the ledger last saw and records the unexplained ones, closing OI-201 "
            "action (c). ⚠ It detects a RESTART, not its cause: the cause is the operator's to "
            "establish from the journal, and the class name is the hypothesis the incident "
            "makes most likely on this box, not a claim. Two rows are `info`: the boot check's "
            "first-ever BASELINE, and a restart the host's own reboot explains (no OOM kill "
            "counted since that boot). The line renders them `cluster_oom_baseline=N or host reboot`; other "
            "info-only members carry an `(info)` tag. Posture is unchanged: worst severity."
        ),
    ),
    # Session 142 lane ops / OI-792: the disk filled to 0 bytes on 2026-11-02 and nothing alerted.
    # `km status` has a 30 GB free-space floor, but that line only turns red AT the floor and only
    # for whoever runs the command then. This class carries two thresholds ABOVE it.
    _c(
        id="ops.disk_space_low",
        plane="ops",
        shape="S",
        # WARN, not FAIL (design F-4: a new class ships at WARN). `km status` counts a FAIL row into
        # its exit code, and its red line for disk is the 30 GB floor; a `fail` tier here would move
        # the pre-flight's floor to this class's FAIL threshold with no ruling behind it. The
        # MEASURED level rides in the probe's `value`, and `km health`'s roll-up reads it
        # (km.health.checks.wraps.ROLLUP_ALERT_CLASSES): the class's own `health.alert` row carries
        # WARN or FAIL as measured.
        tier="warn",
        title="Free disk space is approaching the km status floor",
        oi="OI-792",
        persists=(
            "nothing in the DB — the filesystem itself: statvfs of /, the raw and derived trees, "
            "the backup staging directory, the Postgres data root and the directory the checkout "
            "and its worktrees sit in, once per device (km.common.degradations.disk)"
        ),
        probe="disk_space",
        label="disk space",
        #: 20 ms, hard stop 40 (review r1 finding 3). The probe runs no SQL; its cost is ONE parse
        #: of km.toml in a fresh process, which is what every `km status` / `km health` call is.
        #: The declaration rests on that COLD first call, not on the warm one (see the section
        #: budget's note in `probes.SECTION_BUDGET_MS` for the readings).
        budget_ms=20,
        note=(
            "2026-11-02: lane worktrees (~3.4 GB each), a dev clone and lane test databases "
            "accumulated on the SAME volume as production Postgres until it reached 0 bytes free; "
            "the nightly pg_dump failed and the standing adjudication pass crashed. The floor line "
            "says nothing until the floor is crossed, so this class WARNs below 60 GB free and "
            "reads FAIL below 40 GB (conventions, not measured floors: the floor plus roughly a "
            "nine-lane wave, and the floor plus roughly three lane worktrees). It runs no SQL. "
            "It NOTIFIES and never acts: nothing is deleted, stopped or killed on a low reading — "
            "the administrator frees space with the documented lever (`km health` prints it), and "
            "that lever never touches /backup/km/preserved/, the kmeval pack folder or any "
            "local-only/ directory. Watched: /, the raw and derived trees, the backup staging "
            "directory, the Postgres data root (/var/lib/postgresql) and the directory the "
            "checkout and its lane worktrees sit in — one reading per device, the emptiest "
            "first. ⚠ The alert ROW is written by a `km health` run; `km status` and the admin "
            "page render the reading and the open alert and write nothing. Whether "
            "`km-health.timer` runs it on a schedule is live state — read `systemctl is-enabled "
            "km-health.timer`, never this note."
        ),
    ),
    # Session 143, lane s143-ops / OI-975 (owner R-142-297): a stated serve whose identity read failed at `set` is
    # GATED (a sitting's PRE refuses on cap_stale=unread) but was ALERTED by nothing.
    _c(
        id="ops.arrangement_identity_unread",
        plane="ops",
        shape="S",
        # WARN, never FAIL (design F-4: a new class ships at WARN): the cap still follows the statement, so admission
        # is right; what is lost is the check that the statement still describes the engine.
        tier="warn",
        title="A stated serve has no identity baseline (cap staleness check blind)",
        oi="OI-975",
        persists=(
            "nothing in the DB — the serve-arrangement record file itself (km.dispatch.arrangement.arrangement_path "
            "of the km.toml the services load; identity null + identity_unread)"
        ),
        probe="arrangement_identity",
        label="serve identity",
        budget_ms=20,
        note=(
            "2026-11-17 03:55Z: a `km serve-arrangement set` stored identity=null for km-extract-2, km-ocr and "
            "km-ocr-dots (the identity read failed); for about 27 h the dispatcher reported cap_stale=unread for them "
            "and nothing alerted — found only when a kit printed max_model_len None. The cap followed the statement, "
            "so no data was harmed, but the staleness check was blind. WARN while any seq-capped alias of km.toml's "
            "[dispatch.engines] has a record entry judged against the owner's MODEL statement (the endpoint -> "
            "model record; since OI-1320, lane s147-hostreads2, R-147-263/264 — never an engine host and never the "
            "stored engine-read text): WARN for a model not stated, or a cap recording no model whose model was "
            "stated after it; the detail names each alias. Clears when the model is stated or the cap restated "
            "(both records are re-read on every call). It runs no SQL. It NOTIFIES and never acts: `km health` "
            "writes its alert row (the roll-up "
            "carries every own-posture class), `km status` and the admin page render it; nothing restates, refuses "
            "or stops. The dispatcher's own view rides beside it: the `caps` WARN row of `km status`'s Dispatch "
            "block and the DISPATCH_ARRANGEMENT_IDENTITY_UNREAD alert (once per alias and statement)."
        ),
    ),
    # W8-3 lane L / OI-222: the attribute-registry read cap. Filed for silent-degradation
    # DISCOVERABILITY, not for performance — the degrade itself is the designed fail-safe, and
    # the measured cost (288 ms/doc at 76,444 canonical rows; ~0.4 s/doc at the guard) is noise
    # against a multi-minute extract stage. What was wrong is that it announced itself with ONE
    # `logging` WARNING per document, which nothing alerts on and which would be ignored within a
    # day, while the universe offered to the extractor silently narrowed — the OI-114 starvation
    # mechanism in a milder form. The guard's NUMBER is untouched and the loader is unchanged.
    _c(
        id="claims.attribute_registry_capped",
        plane="claims",
        shape="E",
        tier="warn",
        title="Attribute registry read hit its cap; the extractor's KNOWN_ATTRIBUTES universe narrowed",
        oi="OI-222",
        persists="km.degradations",
        throttled=True,
        note=(
            "HISTORY ONLY: nothing writes it since migration 0100 (OI-1082), when the extractor's names came to be read "
            "by index and the cap went. "
            "WARN, never FAIL: the degrade is the designed fail-safe working — a "
            "frequency-ordered top-N read, never a return to the pre-OI-114 alphabetical slice. "
            "What it does: canonical names outside the top-N can no longer be offered to the "
            "extractor, and which names that drops is uneven by script (DESIGN-ATTRIBUTES r1 1.7). "
            "Whether that changes naming is NOT SHOWN: the comparison at hand could not show it, "
            "and it is not ruled out either. Counts are a LOWER BOUND for the usual two reasons — "
            "the per-class throttle, and the write living inside the extract stage's transaction. "
            "This class answers 'is the cap being hit?'; 'by how much, how fast, and what is the "
            "limit' is the budget line `claims.attribute_registry_budget` (km.common.budgets)."
        ),
    ),
    # DESIGN-ATTRIBUTES r1 P0 (owner R-147-283 D2: the administrator is "fully aware of, can see progress towards the
    # limit and can adjust as necessary"; R-147-288 set the limit to 1,000,000): the registry read limit as a BUDGET.
    _c(
        id="claims.attribute_registry_budget",
        plane="claims",
        shape="S",
        # The pattern's tier (a budget with a limit warns, never fails); a retired one always reads ok.
        tier="warn",
        title="Attribute registry read budget (retired: the read has no limit)",
        oi="OI-1082",
        persists=(
            "nothing now; km.audit_log action='budget.reading' and 'budget.acknowledged' keep the rows of the time it "
            "had a limit"
        ),
        probe="attribute_registry_budget",
        label="attribute registry budget",
        budget_ms=20,
        note=(
            "RETIRED, no limit: since migration 0100 (OI-1082, D-IMPL-459) the attribute names offered to the extractor "
            "are read by index (km.claims.attribute_candidates), never the whole registry, so nothing is left out as it "
            "grows. The line says so, is always ok, raises no alert and takes no acknowledgement; there is no setting to "
            "adjust, and nothing writes 'budget.reading' rows any more. The class stays as the one user of the budget "
            "pattern (km.common.budgets: Budget.retired), which the next cap follows."
        ),
    ),
    # OI-980 (session 142): an extract-eligible chunk ended the claim passes with NO converged payload (every pass
    # failed it: a terminal singleton truncation / repetition cut, or a clean-but-unusable answer). Before it, the loss
    # was recorded only when Gate C's soft EXTRACT_JSON fired (median json_validity < 0.98), so a 50+ chunk document
    # losing one chunk left no flag, no region and no row: silent. Paged chunks also get the EXTRACT_TRUNCATED region.
    _c(
        id="claims.extract_chunk_lost",
        plane="claims",
        shape="E",
        tier="warn",
        title="Claim extraction stored nothing for a chunk (every pass failed it)",
        oi="OI-980",
        persists="km.degradations (+ km.doc_regions code='EXTRACT_TRUNCATED' for a paged chunk)",
        throttled=False,
        note=(
            "WARN, never FAIL and never a kill switch (the admin is notified and decides): the document's other chunks "
            "are stored; the chunk's text stays retrievable; only its claims are missing. ONE row per extract commit "
            "that lost any chunk (detail: lost_chunks, seqs, null_page, json_validity, gate_fired — numbers only), "
            "written in the stage's commit transaction and UNTHROTTLED, so the count is the occurrence count. Not "
            "written on a hard Gate C outcome (the quarantine is that record). Expected reading near zero."
        ),
    ),
    # Session 142, D-378 / D-383 m4 (OI-29): the unit-indexed mode's relation step stored NOTHING for a chunk whose
    # single-chunk retry still failed (truncated, loop-stopped, unparseable or context-overflowed). The chunk keeps
    # its claim-pass graph; what it loses is the step's added entities / relations. DARK with the mode.
    _c(
        id="claims.relation_step_failed",
        plane="claims",
        shape="E",
        tier="warn",
        title="Relation step stored nothing for a chunk (its single-chunk retry failed)",
        oi="OI-29",
        persists="km.degradations (+ documents.meta.extract_relation_step.failed_chunks, the per-document record)",
        throttled=True,
        note=(
            "WARN, never FAIL and never a kill switch (the admin is notified and decides): the claims and the "
            "claim-pass graph of the chunk are stored; only the relation step's additions are missing. Written in the "
            "extract stage's commit transaction (the record is true only if the extraction it describes commits), so "
            "counts are a LOWER BOUND (the per-class throttle). Expected reading zero; dark while "
            "[extraction.unit_indexed] is off."
        ),
    ),
    # OI-1394 (session 147 lane s147-relcheck): the check of the stored relations got no usable answer for a relation.
    _c(
        id="claims.relation_check_unread",
        plane="claims",
        shape="E",
        tier="warn",
        title="Relation check gave no usable answer for a relation (asked twice)",
        oi="OI-1394",
        persists=(
            "km.degradations (+ documents.meta.extract_relation_check.unread, the per-document record, and the answer "
            "'unread' beside the relation in km.chunk_extractions)"
        ),
        throttled=True,
        note=(
            "WARN, never FAIL and never a kill switch (the admin is notified and decides): with "
            '[extraction].relation_check = "hold" an unread relation is not a confirmed one, so it is NOT in '
            "km.relations; it stays in the extraction with its mark. The remedy is a new extraction of the document (km "
            'reextract, ING.21), or the lever at "record" and the document related again. Written in the extract '
            "stage's commit transaction; rows are THROTTLED per class, so their count is a LOWER BOUND: `km status` counts "
            "what the store holds. Expected reading near zero; dark while the lever is off."
        ),
    ),
    # ADOPT-XP2A (owner R-146-47; DESIGN-ADOPT-XP2A section 7, "M7"): under a prompt variant (km.claims.unit_extract_xp1)
    # a claim names its subject by a chunk-local entity id, and a claim whose id is in no entity list of its chunk is
    # DROPPED per claim and counted (``xp1.claims_subject_dangling``; the design's disposition, as evaluated). This
    # class makes a document with MANY such drops alertable (OI-29: a fail-safe drop is discoverable and alertable).
    _c(
        id="claims.subject_id_dangling",
        plane="claims",
        shape="E",
        tier="warn",
        title="Prompt-variant claims passes dropped many claims for a dangling subject id",
        oi="OI-29",
        persists=(
            "km.degradations (+ documents.meta.extract_prompt.counters, the per-document record, and the "
            "extract_variant_drop session metric)"
        ),
        throttled=True,
        note=(
            "WARN, never FAIL, never a gate, never a kill switch: the admin is notified and decides (OWN.04, REV.12). "
            "Written in the extract stage's commit transaction for a document whose POOLED dropped-claim EVENTS (the "
            "three claims passes summed: an upper bound of distinct lost facts) cross ANY arm of "
            "km.claims.extract.SUBJECT_ID_DANGLING_ARMS: >= 7 events AND >= 1.0 % of claims kept + dropped (the two "
            "judgement values of the prompt test's own bar, H1, D-1381), or >= 3 events AND >= 5.0 % (a small "
            "document with a high rate); an alerting choice of the controller (REV.02), changeable by an ordinary "
            "reviewed commit. The run of record read 124 events in 52,614 (0.24 %). The detail carries COUNTS ONLY "
            "(events, kept, the rate in basis points, the arms fired; never a surface or a quote). Rows are "
            "THROTTLED per class, so the row count is a LOWER BOUND: the per-document truth is "
            "documents.meta.extract_prompt.counters (and the extract_variant_drop session metric). NOTHING is "
            "automatic: the dropped facts are ABSENT from the store; the only remedy is a re-extraction of the "
            "document (km reextract, intersected with the open acts first, ING.21) under a prompt that keeps them, "
            "which is the admin's call. Dark under the base prompt ([extraction.unit_indexed].prompt_variant = "
            '"r5a").'
        ),
    ),
    # RV-ADOPT m5 (b) (ADOPT-XP2A, R-146-47): the prompt variant's two "first entry wins" dispositions
    # (km.claims.unit_extract_xp1: an id listed twice in one chunk, ``xp1.entities_duplicate_id``; a reference to an id
    # whose entries carry different surfaces, ``xp1.refs_to_conflicting_id``) can attach a fact or a relation to a
    # subject the model did not mean. 0 events in the evaluation, so ANY event is alertable (OI-29).
    _c(
        id="claims.entity_id_conflict",
        plane="claims",
        shape="E",
        tier="warn",
        title="Prompt-variant answer listed an entity id twice or with conflicting surfaces (first entry wins)",
        oi="OI-29",
        persists=(
            "km.degradations (+ documents.meta.extract_prompt.counters and documents.meta.extract_relation_step.xp1, "
            "the per-document records)"
        ),
        throttled=True,
        note=(
            "WARN, never FAIL, never a gate, never a kill switch: the admin is notified and decides (OWN.04, REV.12). "
            "Written in the extract stage's commit transaction for a document with >= "
            "km.claims.extract.ENTITY_ID_CONFLICT_MIN_EVENTS (1) entities_duplicate_id or refs_to_conflicting_id "
            "events, the claims passes (pooled) and the relation step summed. The translation keeps the FIRST "
            "entry's surface, so a fact or a relation may be attached to a subject the model did not mean (a WRONG "
            "fact, not a dropped one); the evaluation never met the case. The detail carries COUNTS ONLY (per source "
            "and counter). Rows are THROTTLED per class, so the row count is a LOWER BOUND: the per-document truth is "
            "in documents.meta. NOTHING is automatic: the admin may inspect the document's claims and decide on a "
            "re-extraction (km reextract, intersected with the open acts first, ING.21). Dark under the base prompt."
        ),
    ),
    # Session 147 lane s147-w17 (W1-7 / OI-1132, owner ruling R-147-149 option (a); DESIGN-W17-SAFE-r1 2.6, the OI-1226
    # pattern): the Farsi glued-number SAFE FORM recovered refused facts, stored PARTIAL and marked. Its own class with
    # its OWN line and probe (the window's recoveries + the hard contract on the store): a new km health check id would
    # move the closed W8-5 scorer's pre-registered health vector (km.health.checks.wraps ROLLUP_NAMED_CLASSES' note;
    # tests/unit/health/test_disk_alert.py), so the contract rides this class's own alert key instead (D-584's pattern).
    _c(
        id="claims.fa_script_boundary",
        plane="claims",
        shape="E",
        # WARN, never FAIL (a new class ships at WARN; a FAIL tier would move km status's exit code with no ruling).
        tier="warn",
        title="Farsi safe form: refused facts read again under the script boundary rule, stored partly supported",
        oi="OI-1132",
        persists=(
            "km.degradations (info, one row per extract run of a document that recovered a fact or kept one out by "
            "the judge's 'no', unthrottled, written in the stage's commit transaction; detail = the run's counts) + "
            "documents.meta.extract_grounding.support_boundary (recovered / overlap_dropped / judge_no of the last "
            "whole-document run; present, zeros included, whenever the lever was on) + per fact: km.claims.support -> "
            "'boundary' (the rule, the second reading's verdict, today's refused reading, the judge's word) and "
            "advisory_reason 'support_partial' + 'fa_script_boundary'"
        ),
        surfaced_by=(
            "km status line 'Farsi safe form' (probes.fa_script_boundary: the window's runs and recovered facts, and "
            "THE CONTRACT on the newest 15 recovering documents: WARN on any recovered fact that is not advisory, "
            "unmarked, not PARTIAL or carries a judge act; expected reading zero); km health: the class's own alert "
            "key degradations.catalog:claims.fa_script_boundary at that posture; per document: "
            "documents.meta.extract_grounding.support_boundary"
        ),
        probe="fa_script_boundary",
        label="Farsi safe form",
        budget_ms=30,
        note=(
            "Owner R-147-149: in a chunk read under the fa rules, a claim today's checker REFUSES is read once more "
            "with a switch between an Arabic letter and a digit or Latin letter as a word boundary (R-FA-SB), by the "
            "checker alone (no sibling retry, no judge call); what then fits is stored PARTIAL: advisory, never "
            "judge-eligible, never confirmed, out of conflicts, property merging and every page overview (S8: only a "
            "recovered fact's own properties-table row shows, marked). Today's decision is first and final for what it "
            'keeps (no stored fact moves). INERT unless [extraction].fa_script_boundary = "advisory" (km.toml-only, '
            'strict, default "off"; no value confirms). POSTURE: the writer records `info` (the rule working) and is '
            "UNTHROTTLED (one row per extract run that recovered), so the ledger count is exact up to a rolled-back "
            "commit. What it cannot see: whether a recovered fact is RIGHT (no reader has read one; the owner's 5 / 15 "
            "limit governs any later test that would confirm them). REVERSAL: the lever off + restart stops new "
            "recoveries; stored ones are found by `support #>> '{boundary,rule}' = 'fa-script-boundary-safe-1'` (the key "
            "alone also finds the denials with no word like 'not', rule 'unworded-denial-1', OI-1255) and removed by re-extracting "
            "their documents with the lever off (`km reextract --doc`), not an exact undo (DESIGN-W17-SAFE-r1 2.10)."
        ),
    ),
    # Session 146 lane L1 (owner R-146-14 / R-146-16; the shared contract of PLAN-MODELMAP-BUILD 1.1 (c)): the EIGHT
    # ledger classes of the endpoint -> model map, declared once here and written only through
    # km.common.degradations.models.emit (once per process per key). Event-shaped: nothing else records them. No
    # probe yet — `km models check` / `show` read the map live, and the standing `km health` rows model.* are a later
    # lane's (they read these classes). In wave 1 no running process resolves a binding, so none of them is written.
    _c(
        id="model.record_mismatch",
        plane="model",
        shape="E",
        tier="warn",
        title="The engine behind an endpoint serves another model than the serve record says",
        oi="OI-1158",
        persists="km.degradations",
        throttled=True,
        surfaced_by="`km models check` line 1 (live read vs the record)",
        note=(
            "WARN, never a kill switch (the admin is notified and decides): the call follows the LIVE read (the model "
            "that answers gets its own prompt and its own name on the stamp); the owner restates the endpoint with "
            "`km models state` (`km models sync` writes nothing, OI-1320). One row per process per (endpoint, recorded model, live model)."
        ),
    ),
    _c(
        id="model.record_missing",
        plane="model",
        shape="E",
        tier="warn",
        title="The serve record is unusable (malformed) or has no entry for an endpoint that answers",
        oi="OI-1158",
        persists="km.degradations",
        throttled=True,
        surfaced_by="`km models show` / `km models check` (they print the fault; a report command writes no row)",
        note=(
            "A present-but-unusable record file is read as MISSING (never a crash, never a partial read); an ABSENT "
            "file is a normal state (before the first sync, every lane, clone and test) and writes nothing. Written "
            "only by a long-running process or a writing command, once per process per key."
        ),
    ),
    _c(
        id="model.ambiguous",
        plane="model",
        shape="E",
        tier="warn",
        title="More than one model answers behind one endpoint (two engines under one route, or several rows)",
        oi="OI-1158",
        persists="km.degradations",
        throttled=True,
        surfaced_by="`km models check` line 1",
        note=(
            "A K-TUNED choice takes its named default; a K-FORMAT act refuses (identity_ambiguous); `km models state` "
            "(the owner's statement) is the only writer of an entry; the old one is kept. One row per process per (endpoint, roots read)."
        ),
    ),
    _c(
        id="model.unprofiled",
        plane="model",
        shape="E",
        tier="warn",
        title="The mapped model has no row for a choice that is made per model; the named default is in force",
        oi="OI-1158",
        persists="km.degradations",
        throttled=True,
        surfaced_by="`km models check` line 2 (knowledge)",
        note=(
            "K-TUNED (a prompt per role, a reasoning profile): the role's default runs, loudly — one row per process "
            "per (endpoint, role, model) and source 'default' on every stamp. Not a fault of the serve: a measured "
            "row for the model is the remedy."
        ),
    ),
    _c(
        id="model.unbound",
        plane="model",
        shape="E",
        tier="fail",
        title="No record entry and no live read: no model can be named for an endpoint",
        oi="OI-1158",
        persists="km.degradations",
        throttled=True,
        surfaced_by="`km models check` line 1",
        note=(
            "A stamp that must name a model refuses (model_unbound): an answer is a named error, an extraction batch "
            "a configuration fault. `unbound` means no entry AND no positive read in this process; a transient "
            "unread after a positive read reads `unread` (the last positive read stands in)."
        ),
    ),
    _c(
        id="model.unread_answering",
        plane="model",
        shape="E",
        tier="warn",
        title="An endpoint answered calls while its model identity could not be read",
        oi="OI-1158",
        persists="km.degradations",
        throttled=True,
        note=(
            "Declared by the shared contract (lane L1) for the standing health row of the same name; written by a "
            "later lane, which needs BOTH 'answered a call' and 'identity unread'. Nothing writes it in wave 1."
        ),
    ),
    _c(
        id="model.unread",
        plane="model",
        shape="E",
        tier="info",
        title="The model behind an endpoint could not be read now; the record entry is followed",
        oi="OI-1158",
        persists="km.degradations",
        throttled=True,
        surfaced_by="`km models check` line 1",
        note=(
            "INFO: an endpoint that is not served is the normal dev state (PLANE.18). K-TUNED choices follow the "
            "entry; a K-FORMAT act refuses (identity_unread). One row per process per endpoint."
        ),
    ),
    _c(
        id="extract.model_split",
        plane="extract",
        shape="E",
        tier="warn",
        title="One extraction job's batches were answered by more than one model",
        oi="OI-1158",
        persists="km.degradations",
        throttled=True,
        note=(
            "Declared by the shared contract (lane L1); written by the extraction lane (per-batch labels in "
            "group_meta). The job's claims stay labelled per batch; the row and the alert make the split visible. "
            "Nothing writes it in wave 1."
        ),
    ),
    # ------------------------------------------- 2.8 second-order: the surface lying to itself
    _c(
        id="meta.marker_write_failed",
        plane="meta",
        shape="N",
        tier="fail",
        title="A degradation ledger write was swallowed",
        oi="OI-29",
        # W8-3 lane L: the ledger IS the persistence now, and the class finally renders — it
        # joins `meta.instrumented_events`' covers tuple, i.e. the `instrumented events` line.
        # Before this it was registered, FAIL-tier, and surfaced by nothing at all: the class
        # whose whole subject is a surface lying to itself was the one class no surface showed.
        persists="km.degradations (rendered on `km status`'s `instrumented events` line)",
        note=(
            "The highest-severity SHAPE in the inventory: a swallowed marker write makes the "
            "status line read a table that was never written and render OK for a window in "
            "which degradations actually fired."
        ),
    ),
    _c(
        id="meta.embed_event_write_failed",
        plane="meta",
        shape="N",
        tier="fail",
        title="An embed-health event write was swallowed",
        oi="OI-29",
        persists="nothing",
        note="A green canary means 'no events' OR 'events could not be written' — indistinguishable.",
    ),
    _c(
        id="meta.probe_failed",
        plane="meta",
        shape="E",
        tier="warn",
        title="A degradation probe could not run",
        oi="OI-29",
        persists="rendered inline as WARN/unknown by the probe runner",
        note=(
            "Handled correctly TODAY by every km status helper's F3 convention (swallow → WARN, "
            "never a green lie) and this section follows it — otherwise the discoverability "
            "surface becomes a silent degradation itself. Never render OK for a class you could "
            "not measure."
        ),
    ),
)


def _validate_class(c: DegradationClass) -> None:
    """Every registration-time rule, in one place so a test can exercise it on a made-up class.

    These are refusals, not warnings: a catalog that accepts a malformed entry is a catalog you
    have to re-read to trust.
    """
    if c.plane not in PLANES:
        raise ValueError(f"{c.id}: unknown plane {c.plane!r}")
    if not c.id.startswith(f"{c.plane}."):
        raise ValueError(f"{c.id}: id must be prefixed with its plane {c.plane!r}")
    if c.shape not in SHAPES:
        raise ValueError(f"{c.id}: unknown shape {c.shape!r}")
    if c.tier not in TIERS:
        raise ValueError(f"{c.id}: unknown tier {c.tier!r}")
    if c.tier == "accepted" and not c.dimpl:
        raise ValueError(f"{c.id}: tier='accepted' requires a D-IMPL citation")
    if c.tier == "accepted" and not (c.expires or c.reversal_triggers):
        # The structural version of "a compromise with no end condition" (OI-52). An
        # accepted risk that cannot lapse and names nothing that would end it is a
        # permanent grant, and the tier that renders WARN-forever is exactly where such a
        # grant hides. Refuse it at import rather than at review.
        raise ValueError(
            f"{c.id}: tier='accepted' requires an end condition — set expires= (a date) "
            "or reversal_triggers= (what would end it)"
        )
    if c.expires is not None and not isinstance(c.expires, _dt.date):
        raise ValueError(f"{c.id}: expires must be a datetime.date, not {type(c.expires)}")
    if c.probe and (not c.label or not c.budget_ms):
        raise ValueError(f"{c.id}: a probe requires both a label and a budget_ms")
    if c.budget_ms is not None and c.budget_ms <= 0:
        raise ValueError(f"{c.id}: budget_ms must be positive")
    if c.timeout_ms is not None:
        # OI-437. A stated timeout is a HARD STOP, so it may not be tighter than the budget the
        # probe is allowed to spend — that shape would cancel a probe inside its own budget and
        # render a lower bound for a read that was never slow.
        if c.timeout_ms <= 0:
            raise ValueError(f"{c.id}: timeout_ms must be positive")
        if c.budget_ms is not None and c.timeout_ms < c.budget_ms:
            raise ValueError(
                f"{c.id}: timeout_ms ({c.timeout_ms}) is tighter than budget_ms ({c.budget_ms})"
            )


def _build() -> dict[str, DegradationClass]:
    out: dict[str, DegradationClass] = {}
    for c in _CLASSES:
        if c.id in out:
            raise ValueError(f"duplicate degradation class id {c.id!r}")
        _validate_class(c)
        out[c.id] = c
    for c in _CLASSES:
        for covered in c.covers:
            if covered not in out:
                raise ValueError(f"{c.id}: covers unknown class {covered!r}")
            if out[covered].probe:
                raise ValueError(f"{c.id}: covers {covered!r}, which carries its own probe")
            out[covered] = DegradationClass(
                **{**out[covered].__dict__, "covered_by": c.id}  # type: ignore[arg-type]
            )
    return out


#: The catalog, keyed by class id. Built (and validated) at import.
CATALOG: dict[str, DegradationClass] = _build()


def get(cls_id: str) -> DegradationClass:
    """The registered class, or ``KeyError``. The vocabulary is closed on purpose."""
    try:
        return CATALOG[cls_id]
    except KeyError:
        raise KeyError(
            f"unknown degradation class {cls_id!r} — add it to "
            "km.common.degradations.registry._CLASSES (design §3.3: a class is a registry "
            "edit, not a drive-by string)"
        ) from None


def ids() -> tuple[str, ...]:
    """Every registered class id, in catalog order."""
    return tuple(CATALOG)


def for_plane(plane: str) -> tuple[DegradationClass, ...]:
    """Every class on ``plane``, in catalog order."""
    return tuple(c for c in CATALOG.values() if c.plane == plane)


def probed_classes() -> tuple[DegradationClass, ...]:
    """Every class carrying a probe, in catalog order — i.e. the rendered section, in order."""
    return tuple(c for c in CATALOG.values() if c.probe)


def sign_off_expired(cls: DegradationClass, today: _dt.date | None = None) -> bool:
    """True once a dated sign-off has LAPSED (``today`` strictly past ``expires``).

    The expiry day itself is still covered.

    This is what makes ``expires`` load-bearing rather than documentation: ``probes._cap_tier``
    lifts an expired ``accepted`` class's ceiling from WARN to FAIL, so the risk stops being
    displayed as signed-off on the day the sign-off runs out, with no code change and no human
    remembering.
    """
    if cls.expires is None:
        return False
    return (today or _dt.date.today()) > cls.expires


def probe_fn(cls: DegradationClass):
    """Resolve a class's probe callable.

    Imported lazily so :mod:`.registry` stays a leaf module: :mod:`.probes` imports the
    registry, and a top-level import here would close the cycle.
    """
    if not cls.probe:
        raise ValueError(f"{cls.id}: no probe registered")
    from km.common.degradations import probes

    fn = getattr(probes, cls.probe, None)
    if fn is None:
        raise ValueError(f"{cls.id}: probes.{cls.probe} does not exist")
    return fn


def timeout_ms_for(cls: DegradationClass) -> int:
    """The probe's hard stop in milliseconds (OI-437).

    The historical rule — ``statement_timeout = 2 × budget_ms``, "a probe at 2× its budget is
    broken, not slow" — survives for every class that does not state its own. What changes is
    that a class MAY state one, and that the number is then readable off the catalog rather
    than reconstructed from a multiplication in the runner. The two OI-437 classes state theirs
    because they spend the envelope on two statements (exact, then bounded), and an operator
    reading ``km status`` during a drain needs to know when the line degrades.
    """
    if cls.timeout_ms is not None:
        return cls.timeout_ms
    return 2 * (cls.budget_ms or 150)
