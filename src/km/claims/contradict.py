"""contradict stage — Wave 4 Task 9. The contradiction engine.

Per document, over the 1-hop entity set E, this stage compares the surviving claims of each
``(entity, attribute)`` group and mints/refreshes durable ``km.tensions`` rows keyed on
``(ttype, dedupe_key)`` (#3). Cluster PRIMARIES are compared pairwise (cluster members
corroborate — one comparison per value bucket). Two supersession producers file
``supersession`` review items — never informal-over-authority (FR-K6).

**The semantic (text-claim) path is EXCISED from this module** (OI-113 G1, session-29 sprint
wave 4). It used to route opposite-polarity text claims of the same entity to an
embedding-cosine producer gated on ``[contradiction] semantic_advisory_enabled`` /
``semantic_advisory_cosine``. That producer measured **precision 0.000** — 183 tensions minted,
0 genuine on a full census; every pair joined claims about DIFFERENT attributes of a hub entity,
and no separating threshold exists (the structurally plausible positives scored 0.51-0.69,
*below* the unrelated-pair mass), so it was never a tuning problem. A default-off flag is not a
guard when ``"contradiction."`` is an admin-editable prefix, so the CODE is gone and the keys are
retired (:mod:`km.claims.semantic_producer`, ``config.ADMIN_EDITABLE_EXCLUDE``, migration 0027).
Its replacement — deterministic candidates + an LLM verdict with vote counting, born gated on a
measured ``km.strata_gates`` row — lives in :mod:`km.claims.semantic_producer` and is INERT
until activation gates A1-A5 pass (A3 is an owner ask). Design:
``docs/plans/session-29/sprint-wave-2/oi113-replacement-producer-design.md``.

Pinned contracts (docs/plans/wave-4-claim-layer.md Task 9 + Global constraints):
- Two-phase handler: ``prepare`` reads + runs the LLM (rationale, embeddings), ``commit``
  writes inside the single stage transaction (Global constraint 6).
- Advisory locks: every entity in E, ``pg_advisory_xact_lock(hashtext(entity_id::text))`` in
  SORTED text order before the first write (M31 / Global constraint 8).
- THE CONTRADICTION HOLD (R-143-75, R-143-81; lane s143-trustrule): the three candidate statements
  (``_CANDIDATE_CLAIMS_SQL``, its COUNT twin, ``_EA_PAIRS_SQL``) also append
  :data:`km.claims.strata.CONTRADICTION_HOLD_SQL` — non-advisory facts of a claim-eligible cell lit through an
  r3-stamped T1 row, or of a language trusted by ruling and not released, are NOT candidates. The hold is read ONCE
  per job (``_expand_and_bound`` -> ``EntitySet.hold``) and every statement binds the same one; a caller with none
  in hand reads it itself (``_hold_params``) — no candidate statement ever runs unheld. Fail closed: an unreadable
  hold raises.
- Exclusions in the structured join: advisory + superseded claims, proposed attributes,
  superseded docs (M8) — ``a.status='canonical'``, ``d.status IN ('active','degraded')``,
  ``c.superseded_by IS NULL AND NOT c.advisory``.
- Modality classification is ``km.claims.modality_matrix.classify_pair`` (addendum #6) — never
  re-derived; scope/value verdicts come from ``km.claims.compare`` (Task 5).
- THE CONFLICT PLANE (K3 lane L5; DESIGN-KG 1.8; :mod:`km.graph.conflicts`): while ``[graph.conflict].acts`` is on, on
  the shared store (``plane.acts_on``), the comparison, the typing, the verifier and the machine acts are
  ``km.graph.conflicts.detect``'s, over a population without hidden facts and without other documents' holders; the two
  supersession-SUGGESTION producers below file nothing; and every raised tension ends this stage's commit in a machine
  state. The machine then writes its own columns, ``dismissed_spurious``, the engine's retraction and, on code-checked
  document evidence alone, ``claims.superseded_by`` while it is NULL (INV.03 as amended by P-1, R-147-82); every act is in
  its ledger (``km.graph.conflicts.acts``) and reverts by one command. Off (the default) every statement, row and call here is what it was.
- Tension upsert ``ON CONFLICT (store_id, ttype, dedupe_key) DO UPDATE`` (the PUS wide target,
  migration 0067; identical to the narrow one on ``km``, T-PUS-ID-2) never touches
  ``status`` / ``dismissed_spurious`` / ``visibility`` / ``engine_rationale``; the km-generate
  rationale (D-IMPL-13) is called ONLY for NEW dedupe_keys.
- 16 GB profile (Global constraint 13): every read is keyed by E; per-group pair generation is
  capped at ``contradiction.max_group_claims`` with a logged skip counter.

Concurrency / dedupe caveats (T9-DA-4, T9-DA-5 — recorded for the wave report):
- ``km.review_items`` has NO unique constraint, so supersession dedupe is a *prepare-time*
  pre-read (``_OPEN_SUPERSESSIONS_SQL``, ANY status per W4-3, entity-scoped) with no re-check under
  the commit-time advisory locks. Correctness against duplicate supersession items therefore
  depends on the PINNED ``[orchestrator.pools] contradict = 1`` (tensions are race-safe via
  ``ON CONFLICT`` per M31; review items are not). If that pool is ever raised — or a Task-12
  accept path files/closes items concurrently — two overlapping jobs could both pass the
  pre-read and insert duplicates; a commit-time keyed re-check would be needed first.
- Producer (b)'s dedupe pre-read is scoped to E (``eids_text``); its candidate generation is
  over the FULL doc's (entity, attribute) pairs. A doc whose claim/relation entities exceed
  the ``[contradiction] entity_set_limit`` truncation (default ``ENTITY_SET_LIMIT`` = 4000)
  could thus re-file ``doc_version`` items for entities outside E on requeue. Bounded by the
  same pool=1 assumption in practice; the 4000 limit makes the window empty for every doc
  observed so far (max base set 2,946 on the 500-doc run corpus, measured 2026-08-04 — 73.7%
  of the limit, so this is headroom, not folklore), and OI-111's base-first rule makes it empty by
  construction below that (base entities are never evicted). Truncation is persisted
  (``entity_set_truncated``).
- ``bounds_anomaly`` reachability is CONDITIONAL on the principle pole's source_type (corrected
  session 18; the old blanket "human-promoted only" note was wrong): the pinned candidate SQL
  excludes ``advisory`` claims and §5.1 makes REFERENCE-PLANE (textbook/paper) principle/finding
  claims born-advisory while ``[claims].reference_plane_advisory`` is on (C-1, R-147-18,
  R-147-20; off, such a claim is canonical unless another reason applies) — but a principle
  claim in a standard/contract document is not advisory and enters the structured join
  unpromoted. The class is still dark in practice because the deployed v1 extractor emits no
  ``{min,max}`` envelope (OI-20/OI-44; W2 plants reachable gold per the corpus plan's Amendment
  A1). **Session 29 (lane B): the envelope can now be DERIVED from ``value_raw`` instead
  (:mod:`km.claims.bounds`), under the dark
  ``[contradiction] bounds_envelope_derivation_enabled`` flag — see
  :func:`_bounds_envelope_derivation_enabled` and :func:`_principle_envelope`.**
- The M31 ``ENTITY_SET_LIMIT`` bound is realized BASE-FIRST in ``_expand_and_bound`` (OI-111):
  ``E = sorted(base) + first (limit - |base|) sorted 1-hop``, so a 1-hop neighbour can never
  evict one of the document's own entities. The 1-hop fetch is bounded in SQL
  (``_ONE_HOP_BOUNDED_SQL``: base excluded, ``ORDER BY e::text COLLATE "C"``, ``LIMIT``) and
  the true pre-truncation ``|base ∪ 1-hop|`` comes from ``_ENTITY_SET_COUNT_SQL``.
- The candidate-claims read is row-count-guarded (OI-111 fix 3, ``max_candidate_rows``):
  ``_candidate_row_guard`` counts before ``_load_claims`` fetches and halves the 1-hop budget
  until under the cap, never below base. Base over the cap PROCEEDS with an ERROR + a persisted
  ``candidate_rows_over_cap`` flag.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import text

from km.claims import value_canon
from km.claims.bounds import derive_envelope
from km.claims.compare import (
    authority_weight,
    date_comparison_value,
    dedupe_key,
    impact,
    recurring_event_veto,
    scope_compatibility,
    values_conflict,
)
from km.claims.extract import support_key_span
from km.claims.modality_matrix import classify_pair
from km.claims.semantic_producer import (
    SemanticGateState,
    check_retired_keys,
    semantic_gate_state,
)
from km.claims.strata import CONTRADICTION_HOLD_SQL, ContradictionHold, contradiction_hold
from km.common import tension_levers
from km.common.config import REPO_ROOT, generate_model
from km.common.fanout import run_fanout
from km.common.llm import thinking_kwargs
from km.orchestrator.core import Job, StageContext, StageResult
from km.orchestrator.registry import register

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy import TextClause
    from sqlalchemy.engine import Connection

    from km.common.config import Config
    from km.common.llm import LLMClient
    from km.graph.conflicts.calls import ModelCalls
    from km.graph.conflicts.detect import Judgement, Run

log = logging.getLogger(__name__)

_RATIONALE_PROMPT_PATH = REPO_ROOT / "prompts" / "contradiction" / "rationale-v1.md"

#: M31 hard bound on |E| — 1-hop expansion truncated (sorted) past this, with a WARNING log
#: and a persisted trace (``entity_set_truncated`` / ``entity_count_pre_truncation`` in
#: ``ContradictStats`` and the ``contradict.run`` audit ref). Python default for the config
#: seam ``[contradiction] entity_set_limit`` (read via ``_entity_set_limit``).
#:
#: **OI-111 (2026-08-04): the ceiling STAYS 4,000, but truncation is now BASE-FIRST.** It used
#: to sort ``base ∪ 1-hop`` as one flat set and keep the first ``limit`` by ``str(uuid)``, so
#: under truncation a hub's 1-hop NEIGHBOURS could evict the document's OWN BASE entities on
#: nothing but a UUID lottery — contradiction detection then ran without the doc's own
#: entities and silently minted nothing. Wrong membership is worse than wrong size. Run
#: evidence (500-doc corpus): max pre-truncation |E| = 3,623 = 90.6% of this ceiling, p95 = 69,
#: hub-driven — the next corpus increment bites. E is now
#: ``sorted(base) + first (limit - |base|) sorted 1-hop``, the 1-hop fetch is bounded in SQL,
#: and ``_candidate_row_guard`` bounds the candidate-claims transient (MAX_CANDIDATE_ROWS).
#: Together those close the two blockers the ``[orchestrator.pools] contradict > 1``
#: precondition named — the remaining blocker is the review_items dedupe race documented in
#: this module's docstring. **Do NOT raise the pool on the strength of this change alone.**
#:
#: 4000 basis (measured, session 11, 2026-07-20 — raise erring high per owner decision, to be
#: lowered after a post-walk review):
#:   * 4.4× the largest observed base entity set (rfc8446: 912; skripal 697, GOST 482 — the
#:     old 500 already truncated 2 of 11 crawl docs);
#:   * ``_CANDIDATE_CLAIMS_SQL`` is linear in |E| with no inflection (EXPLAIN ANALYZE, all
#:     shared-hit: 4.0/6.7/8.7/12.4 ms at |E|=500/1000/2000/3258) → ~15 ms at 4000;
#:   * ~130 ms of sequential per-entity ``pg_advisory_xact_lock`` round-trips in commit;
#:   * 52% of the NOMINAL cluster-wide lock-table budget of 7,680 slots
#:     (``max_locks_per_transaction``=64 × ``max_connections``=120), 25% of the measured
#:     16,000 idle-cluster ceiling (capacity probe: 16k OK, 20k → "out of shared memory").
#:
#: The governing constraint is the ADVISORY LOCKS, not the reads: the lock table is shared
#: with every backend in the cluster, so exhausting it can fail ARBITRARY bystander
#: transactions, not just this stage. **8,000 must NOT be used** on the current Postgres
#: profile — it exceeds the entire nominal cluster-wide budget by itself. Raising beyond
#: 4,000 requires first raising ``max_locks_per_transaction`` in ``deploy/postgres/km.conf``
#: via ``sudo deploy/postgres/apply-profile.sh`` (restart-class change, D-IMPL-68/69).
ENTITY_SET_LIMIT = 4000

#: OI-111 fix 3 — hard bound on the ``_CANDIDATE_CLAIMS_SQL`` transient. ``_load_claims``
#: materializes the whole result with ``.mappings().all()``; nothing before this guard bounded
#: it, and the mandate is that it be bounded BEFORE ``[orchestrator.pools] contradict`` may
#: ever be raised above 1 (N workers ⇒ N transients resident at once on a 20 GiB LXC).
#:
#: MEASURED width (2026-08-04, against the 500-doc run corpus in `km`; script re-runnable —
#: load N rows of the exact candidate projection and read the RSS delta):
#:   * N =  50,000 → RSS +121,344 KB = 2,485.1 B/row
#:   * N = 100,000 → RSS +242,944 KB = 2,487.7 B/row   (linear to within 0.1%)
#:   (Postgres-side row width is only ~371 B avg / 1,382 B max — the ~6.7× is Python object
#:    overhead: 19 boxed columns per row, str/UUID/dict/date objects, plus the Row wrapper.)
#: ``_load_claims`` then builds a ``_Claim`` per row while ``rows`` is still alive; the frozen
#: dataclass is ~200 B of wrapper (values are shared by reference, not copied). Budget
#: ~2,700 B/row.
#: ARITHMETIC: a ~100 MB transient ⇒ 100 MiB / 2,700 B ≈ 38,800 rows → **40,000** rounded,
#: i.e. 40,000 × 2,700 B = 108 MB = 103 MiB peak per contradict worker.
#: For scale: the ENTIRE 500-doc corpus holds 114,719 candidate claims, so 40,000 is ~35% of
#: everything ever loaded at once — it fires only on a genuine hub explosion.
#: Config seam ``[contradiction] max_candidate_rows`` (``_max_candidate_rows``).
MAX_CANDIDATE_ROWS = 40000

_DEFAULT_MAX_GROUP = 200
#: OI-113 G1 (session-29 sprint wave 4): ``_DEFAULT_SEMANTIC_COS`` (0.80) and
#: ``_DEFAULT_SEMANTIC_ENABLED`` (False) are DELETED with the cosine pass they configured. The
#: measured basis is preserved verbatim in this module's docstring, in
#: :mod:`km.claims.semantic_producer` and in the design update; the raw census is
#: ``docs/progress/session-11/sa_cosine_pairs.tsv`` (replayed as a regression by
#: ``tests/unit/claims/test_oi113_negative_corpus_replay.py``). Do not reintroduce either
#: constant: the semantic path is single-homed in ``semantic_producer``.
_DEFAULT_RATIONALE_TOKENS = 300
#: OI-109 (session 12, 2026-07-21): the same-span extraction-artifact guard is ON by default.
#: Within one document, two cluster reps whose claims overlap in the raw span under the same
#: (entity, attribute) are one assertion sighted twice; a tension between them is an
#: extraction/identity artifact, not a contradiction. Measured basis on the first live corpus:
#: all 21 contradict-visible overlapping cross-cluster same-EA pairs had identical value_norm.si
#: (0 genuine contradictions in the suppression set); 3 materialized as the crawl's 3 hard
#: tensions (100% of the product's headline output). All 4 live scope_mismatch rows have
#: NON-overlapping pole spans and are unaffected. Kill switch:
#: ``[contradiction] same_span_artifact_suppression = false``.
_DEFAULT_SAME_SPAN_ARTIFACT_SUPPRESSION = True
#: OI-332 (session 81). The same-document `scope_mismatch` guard, ON by default.
#: `scope_mismatch` is reached BEFORE any value comparison — it says the two poles are not
#: COMPARABLE, never that they disagree. Across documents that is worth an admin's attention
#: (two independent sources scoping one attribute differently). Within ONE document it is the
#: author's own sectioning: `volcano_ru_vezuviy.html` lists 74 eruption years under 5 headings,
#: the extractor mints one claim per year, and the C(n,2) pair loop turns a SET into 3,212
#: mutually "incompatible" scalars. Measured on the frozen E-final pair replay
#: (`eval/reports/session-78/e-final/g4-3-oi142-pairs.jsonl`, 31,060 pairs): the guard removes
#: 10,168 of 10,827 `scope_mismatch` pairs, ZERO cross-document pairs, and nothing of any other
#: type (`hard` 419, `requirement_gap` 632, `semantic_advisory` 6,409, `governance` 5 unchanged).
#: Same single-document boundary as OI-109's `_same_span_artifact` — a cluster with a member in
#: another document carries independent corroboration and is never suppressed.
#: Kill switch: ``[contradiction] same_document_scope_mismatch_suppression = false``.
_DEFAULT_SAME_DOC_SCOPE_MISMATCH_SUPPRESSION = True
#: OI-332. Per-(entity, attribute) cap on the pairs that SURVIVE every guard — the structural
#: backstop `max_group_claims` is not: capping CLAIMS does not cap PAIRS (the hot group's claim
#: count stayed under 200 while its 71 cluster reps produced C(71,2) = 2,485 pairs). Post-guard
#: the worst group on the E-final corpus is 300 pairs, so 500 costs nothing measured while still
#: bounding what a future hub can reach. 0 disables the cap.
_DEFAULT_MAX_GROUP_PAIRS = 500
#: OI-332. Per-(entity, attribute) cap on km-generate rationale calls. The rationale is
#: display-only and ALREADY runs outside the stage transaction (`_build_prep` releases the read
#: transaction before the loop — D-IMPL-205); what it costs is serial wall-clock (~18 calls/min)
#: and competition for the engine slots. Past the cap the tension is still minted, carrying the
#: same deterministic label `_make_rationale` falls back to when the model call fails. 0
#: disables the cap.
_DEFAULT_MAX_GROUP_RATIONALES = 50
#: OI-332. Cap-ordering rank: which pairs a group keeps when `max_group_pairs` bites. Lower is
#: kept. Severity first, so a cap can never drop a `hard` in favour of an advisory.
_PAIR_KEEP_RANK: dict[str, int] = {
    "hard": 0,
    "governance": 1,
    "bounds_anomaly": 2,
    "requirement_gap": 3,
    "scope_mismatch": 4,
    "semantic_advisory": 5,
}


# ---------------------------------------------------------------------------
# in-memory shapes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Claim:
    claim_id: str
    entity_id: uuid.UUID
    attribute_id: uuid.UUID
    value_type: str
    value_norm: object
    modality: str
    polarity: str
    scope: dict
    cluster_id: uuid.UUID | None
    authority_tier: int
    asserted_at: date | None
    created_at: date | None
    quote: str
    value_raw: str
    doc_id: uuid.UUID
    # OI-109: canonical-text span of this claim; the same-span artifact guard reads these.
    char_start: int
    char_end: int
    doc_title: str
    tolerance: dict
    # OI-603 lane L2 (PLAN-r5 Q15 (a)/(c), migration 0056): the claim's chunk and its v2 support
    # record (None for every v1 row). Defaulted and LAST so every existing construction holds.
    chunk_id: uuid.UUID | None = None
    support: dict | None = None
    # FA-27 wiring (lane H-VERSION): the claim's language, read only by the date comparison (a Farsi Jalali value_raw
    # compares on km.claims.jalali's ISO date, never the model's value_norm). Defaulted and LAST, as above.
    language: str | None = None


@dataclass
class _TensionCandidate:
    ttype: str
    dedupe_key: str
    entity_ids: list[str]  # sorted entity_id text
    pole_claims: list[str]  # claim_ids
    impact: float
    rationale: str  # '' when the key already exists (ON CONFLICT ignores it)
    is_new: bool
    supersession: dict | None  # producer-(a) ref (tension_id filled at write); None otherwise
    #: K3 lane L5: what the conflict plane read of this pair (None while its acts are off, and on a row it leaves alone)
    judgement: Judgement | None = None


@dataclass
class _SupersessionCandidate:
    ref: dict
    impact: float


@dataclass
class CandidateRowGuard:
    """OI-111 fix 3 — outcome of the ``_CANDIDATE_CLAIMS_SQL`` row-count guard.

    Every field is persisted (``ContradictStats`` + the ``contradict.run`` audit ref): a
    shrink is a fail-safe degradation and must be discoverable from persisted state, never
    just a log line (OI-29 class).
    """

    max_rows: int = 0
    #: candidate rows for the E actually used (post-shrink)
    rows: int = 0
    #: candidate rows for the E the entity_set_limit alone would have produced
    rows_pre_guard: int = 0
    #: the 1-hop budget was reduced to get under ``max_rows``
    shrunk: bool = False
    #: base alone exceeds ``max_rows`` — we PROCEED anyway (detection, not a silent skip)
    over_cap: bool = False


@dataclass(frozen=True)
class _Statements:
    """The candidate statements of one job and the binds they need beside their own. The three base texts, unless a
    graph lever narrows the population (:func:`_statements`)."""

    candidates: TextClause
    count: TextClause
    ea_pairs: TextClause
    params: dict = field(default_factory=dict)


@dataclass
class EntitySet:
    """Result of bounding E (OI-111). ``pre_truncation_count`` / ``truncated`` keep their
    pre-OI-111 M31 meaning EXACTLY — the true ``|base ∪ 1-hop|`` and "that total exceeded
    ``entity_set_limit``" — because 79,719 persisted ``contradict.run`` audit rows are read
    against them. The guard's shrink never touches those two; it has its own keys."""

    entity_ids: list[uuid.UUID]
    pre_truncation_count: int
    truncated: bool
    guard: CandidateRowGuard = field(default_factory=CandidateRowGuard)
    #: The contradiction hold this job read (None = E was empty and nothing was read); ``_build_prep`` binds the
    #: SAME one into the fetch, so the guard's COUNT and the fetch cannot disagree about which facts are held.
    hold: ContradictionHold | None = None
    #: The statements this job reads with (None = the base texts); bound like ``hold``, once for count and fetch.
    statements: _Statements | None = None
    #: C-2 (DESIGN-CONTRADICT-RETURN r1.2): the base subjects ``entity_set_limit`` left out of this job. While the conflict
    #: plane acts they are queued as jobs of their own in the commit (a larger document is split, never truncated).
    left_base: list[uuid.UUID] = field(default_factory=list)
    #: C-2: a continuation job's ``(subject, generation, cursor record)``: the subject alone, no 1-hop
    continuation: tuple[uuid.UUID, str, dict] | None = None
    #: F4: a continuation its subject's coverage row no longer names (another generation or cursor, or no partial row):
    #: an audited no-op, decided before any claim is read
    stale_continuation: bool = False
    #: U-4 (while the plane acts): the 1-hop neighbours leave the comparison and stay for page regeneration; the pages
    #: of ``entity_ids`` and these are queued. None: the compared set is the regenerated one (the acts off: as before)
    regen_ids: list[uuid.UUID] | None = None


@dataclass
class GroupGuardReport:
    """OI-332 — what the three per-(entity, attribute) group guards did on one run.

    An OUT-parameter rather than three more elements on :func:`_evaluate`'s return tuple, on
    purpose: that tuple is unpacked positionally at a dozen call sites across the engine, the
    OI-111 bounding tests and the OI-240 heartbeat tests, and widening it would churn every one
    of them for no behavioural gain. ``_evaluate(group_report=None)`` (the default) therefore
    keeps its exact pre-OI-332 signature while the guards still run.

    Every field is persisted in the ``contradict.run`` audit ref: these are fail-safe
    degradations — pairs that were NOT evaluated, rationales that were NOT written — and the
    OI-29 rule is that such a thing must be readable from state, never only from a log line.
    """

    #: pairs suppressed by the same-document `scope_mismatch` guard
    same_doc_scope_mismatch_suppressed: int = 0
    #: bounded audit sample of those pairs (same shape as the OI-109 samples)
    same_doc_scope_mismatch_samples: list[dict] = field(default_factory=list)
    #: OI-487 lane R R.3 (b): pairs suppressed by the same-document scope-SUBSET rule (one pole scoped, the other
    #: scope-less, every member of both clusters in ONE document) — counted in every lever state as `would_…`
    same_doc_scope_subset_suppressed: int = 0
    same_doc_scope_subset_would_suppress: int = 0
    same_doc_scope_subset_samples: list[dict] = field(default_factory=list)
    #: surviving pairs dropped by `max_group_pairs`
    pairs_capped: int = 0
    #: (entity, attribute) groups in which the pair cap fired
    pair_capped_groups: int = 0
    #: the cap in force when it ran — config is mutable, so a capped run is only interpretable
    #: if the ref records what the cap WAS (the OI-111 `max_candidate_rows` precedent)
    max_group_pairs: int = 0
    #: NEW tensions minted with the deterministic fallback label because the rationale cap bit
    rationale_calls_capped: int = 0
    max_group_rationales: int = 0
    #: C3(b): the width the rationale calls ran at and the fan-out's observed in-flight peak
    #: (the OI-390 rule — a driver shows its concurrency in its run log). Width 1 = the serial
    #: loop, peak 1 when it made any call; 0 when the run made none.
    rationale_width: int = 1
    rationale_max_in_flight: int = 0


@dataclass
class ContradictPrep:
    entity_ids: list[str]  # sorted text — the advisory-lock order
    tensions: list[_TensionCandidate]
    supersessions: list[_SupersessionCandidate]  # producer (b) doc_version
    groups_skipped: int
    rationale_calls: int
    # OI-29 discoverability: E-truncation must leave a persisted trace, not just a log line.
    entity_set_truncated: bool = False
    entity_count_pre_truncation: int = 0
    # OI-29 discoverability (session 11, re-based OI-113 G1): entity groups with 2+ text
    # claims that were NOT evaluated because the semantic producer is inactive.
    semantic_disabled_groups: int = 0
    #: OI-113 §4 part 3: WHY the semantic producer did or did not run, read from measured
    #: state at stage time. Persisted in the contradict.run audit ref so "blocked" is
    #: discoverable from state rather than inferred from a config file.
    semantic_gate: dict = field(default_factory=dict)
    # OI-109 discoverability: structured pole pairs suppressed as same-span extraction
    # artifacts, plus a bounded audit sample (never just a log line — the owner's OI-29 value).
    same_span_artifact_suppressed: int = 0
    same_span_artifact_samples: list[dict] = field(default_factory=list)
    # OI-111 fix 3 discoverability: the candidate-claims row-count guard. SEPARATE keys from
    # entity_set_truncated / entity_count_pre_truncation — see EntitySet's docstring.
    candidate_rows: int = 0
    candidate_rows_pre_guard: int = 0
    candidate_row_guard_shrunk: bool = False
    candidate_rows_over_cap: bool = False
    #: the cap in force when the guard ran — config is mutable, so a shrunk/over-cap row is
    #: only interpretable if the ref records what max_candidate_rows WAS (review F2)
    max_candidate_rows: int = 0
    #: OI-332 discoverability: the three per-group guards (see GroupGuardReport).
    group_guards: GroupGuardReport = field(default_factory=GroupGuardReport)
    #: OI-487 lane Q2: the levers in force + the abstain / dissolve / convert counters they produced
    #: (a None verdict on a structured pair writes no row, so this is its only durable trace).
    value_canon: dict = field(default_factory=dict)
    #: K3 lane L5: this job's conflict-plane run; None while the acts are off.
    conflict_run: Run | None = None
    #: K3 lane L5: the run's model calls, counted; None while the acts are off and no uncached run was asked for.
    model_calls: ModelCalls | None = None
    #: C-1 / C-2 (DESIGN-CONTRADICT-RETURN r1.2), while the plane acts: the compared facts and the facts a rule left out,
    #: per subject; the base subjects ``entity_set_limit`` left to jobs of their own
    coverage_facts: dict = field(default_factory=dict)
    not_checked: dict = field(default_factory=dict)
    left_base: list[uuid.UUID] = field(default_factory=list)
    #: U-4: the entities whose pages this job queues, when they are more than the compared ones (the 1-hop)
    regen_ids: list[str] | None = None


@dataclass
class ContradictStats:
    entity_count: int = 0
    tensions_inserted: int = 0
    tensions_updated: int = 0
    supersession_items: int = 0
    groups_skipped: int = 0
    rationale_calls: int = 0
    by_type: dict[str, int] = field(default_factory=dict)
    # OI-29 discoverability (both also land in the contradict.run audit ref): was E truncated
    # to the entity_set_limit, and how big was it before truncation?
    entity_set_truncated: bool = False
    entity_count_pre_truncation: int = 0
    # OI-29 discoverability (session 11): see ContradictPrep.semantic_disabled_groups.
    semantic_disabled_groups: int = 0
    # OI-113: see ContradictPrep.semantic_gate.
    semantic_gate: dict = field(default_factory=dict)
    # OI-109 discoverability: see ContradictPrep.same_span_artifact_suppressed.
    same_span_artifact_suppressed: int = 0
    # OI-111 discoverability: see ContradictPrep / CandidateRowGuard.
    candidate_rows: int = 0
    candidate_rows_pre_guard: int = 0
    candidate_row_guard_shrunk: bool = False
    candidate_rows_over_cap: bool = False
    max_candidate_rows: int = 0
    # OI-332 discoverability: see ContradictPrep.group_guards / GroupGuardReport.
    group_guards: GroupGuardReport = field(default_factory=GroupGuardReport)
    # OI-487 lane Q2: see ContradictPrep.value_canon.
    value_canon: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# config helpers
# ---------------------------------------------------------------------------


def _cfg_section(cfg) -> dict:
    toml = getattr(cfg, "toml", cfg) or {}
    if not isinstance(toml, dict):
        return {}
    return toml.get("contradiction", {}) or {}


def _max_group(cfg) -> int:
    return int(_cfg_section(cfg).get("max_group_claims", _DEFAULT_MAX_GROUP))


def _scope_key_normalization_enabled(cfg) -> bool:
    """``[contradiction] scope_key_normalization_enabled`` — OI-142, DEFAULT OFF.

    Dark by construction: the key table changes which pairs reach value comparison, and the
    payoff is unmeasured until the compare-layer re-measure runs on a drained substrate. The
    default lives here rather than in ``km.toml`` so the flag is inert everywhere until the
    owner seeds it — mirroring the G3 scope/polarity dark landing (session 27).
    """
    return bool(_cfg_section(cfg).get("scope_key_normalization_enabled", False))


def _recurring_event_veto_enabled(cfg) -> bool:
    """``[contradiction] recurring_event_veto_enabled`` — OI-140's guard, DEFAULT OFF.

    A veto SUPPRESSES tensions, so it stays off until measured. Firings log at INFO with both
    pole claim ids — never a silent degradation (the OI-29 class).
    """
    return bool(_cfg_section(cfg).get("recurring_event_veto_enabled", False))


def _bounds_envelope_derivation_enabled(cfg) -> bool:
    """``[contradiction] bounds_envelope_derivation_enabled`` — OI-20, DEFAULT OFF.

    Turns on :func:`km.claims.bounds.derive_envelope` as a compare-time source of the
    ``{min,max}`` envelope :func:`_violates` needs, for principle claims whose stored
    ``value_norm`` carries none — i.e. every one of them under the deployed v1 extractor
    (0 of 130,016 walk-DB claims carry ``min``/``max``, 2026-07-31). This is the OI-20
    activation lever and it CHANGES MINTED OUTPUT: a planted-shape pair flips from
    ``semantic_advisory``/``requirement_gap`` to ``bounds_anomaly``. So it lands dark, exactly
    like OI-140/OI-142 and the session-27 G3 scope/polarity levers. The default lives here
    rather than in ``km.toml`` so the flag is inert everywhere until the owner seeds it after
    the measured A/B (the W2 bounds gold is that A/B's substrate — OI-44).
    """
    return bool(_cfg_section(cfg).get("bounds_envelope_derivation_enabled", False))


def _rationale_tokens(cfg) -> int:
    return int(_cfg_section(cfg).get("rationale_max_tokens", _DEFAULT_RATIONALE_TOKENS))


def _same_span_suppression_enabled(cfg) -> bool:
    """``[contradiction] same_span_artifact_suppression`` (OI-109). Default ON: within one
    document a span cannot contradict itself, so an overlapping-span pole pair under the same
    (entity, attribute) is an extraction artifact, not a contradiction."""
    return bool(
        _cfg_section(cfg).get(
            "same_span_artifact_suppression", _DEFAULT_SAME_SPAN_ARTIFACT_SUPPRESSION
        )
    )


def _same_doc_scope_mismatch_suppression_enabled(cfg) -> bool:
    """``[contradiction] same_document_scope_mismatch_suppression`` (OI-332). Default ON —
    see :data:`_DEFAULT_SAME_DOC_SCOPE_MISMATCH_SUPPRESSION` for the measured basis and
    ``docs/plans/session-81/oi332-scope-mismatch-design.md`` for the four options it was
    chosen over. Setting it false restores the pre-fix minting exactly."""
    return bool(
        _cfg_section(cfg).get(
            "same_document_scope_mismatch_suppression",
            _DEFAULT_SAME_DOC_SCOPE_MISMATCH_SUPPRESSION,
        )
    )


#: OI-487 lane R R.3 (b) (session 109) — the km.toml-only lever (a [claims] key, so never admin-editable; read from
#: the RAW toml like every claims.* lever). Default OFF.
SAME_DOC_SCOPE_SUBSET_KEY = "same_document_scope_subset_suppression"


def same_doc_scope_subset_enabled(cfg) -> bool:
    """``[claims].same_document_scope_subset_suppression`` (OI-487 lane R R.3 (b)), default OFF."""
    toml = getattr(cfg, "toml", cfg) or {}
    node = toml.get("claims") if isinstance(toml, dict) else None
    val = (node or {}).get(SAME_DOC_SCOPE_SUBSET_KEY, False)
    if not isinstance(val, bool):
        raise ValueError(f"[claims].{SAME_DOC_SCOPE_SUBSET_KEY} must be a boolean, got {val!r}")
    return val


def same_doc_scope_subset(
    ra: _Claim, rb: _Claim, members_a: list[_Claim], members_b: list[_Claim]
) -> bool:
    """OI-487 lane R R.3 (b): True iff EXACTLY ONE pole carries a scope and every member of both clusters lives in
    ONE document (:func:`_single_document_pair`, the OI-109 / OI-332 member-level boundary).

    Design §5.4 reads "empty vs non-empty" as the SUBSET case — comparable (``compare.scope_compatibility``). Across
    documents that stands. Inside one document it is lane Q2's F-6 class (lane R probe p04: 324 of the 329
    same-document scope-comparable conflicts Q2's unit resolution would mint pair a scoped claim with a scope-less
    claim of the same chunk — a series row against its unscoped sibling, not two sources disagreeing), so the pair is
    "not comparable" there. A cluster with a member in another document keeps independent corroboration and is
    never suppressed. An addendum-by-citation departure from Design §5.4 (lane R PLAN R.3 (b), OD-R3).
    """
    if bool(ra.scope) == bool(rb.scope):
        return False
    return _single_document_pair(members_a, members_b)


def _max_group_pairs(cfg) -> int:
    """``[contradiction] max_group_pairs`` (OI-332). 0 disables the cap."""
    return int(_cfg_section(cfg).get("max_group_pairs", _DEFAULT_MAX_GROUP_PAIRS))


def _max_group_rationales(cfg) -> int:
    """``[contradiction] max_group_rationales`` (OI-332). 0 disables the cap."""
    return int(_cfg_section(cfg).get("max_group_rationales", _DEFAULT_MAX_GROUP_RATIONALES))


#: C3(b) (W8-4 step 4.3, owner ruling D-IMPL-297; built OFF under R45, session 96). km.toml-only
#: (`ADMIN_EDITABLE_EXCLUDE`). 1 = today's serial rationale loop, byte for byte. k > 1 DEFERS the
#: calls: every cap decision, counter and tension position is still taken inside the group loop,
#: and the calls run afterwards through ``km.common.fanout.run_fanout`` at width k — each call
#: self-admits at ``km-dispatch /acquire`` (OI-390: a serial driver on a live engine is a defect).
_DEFAULT_RATIONALE_WIDTH = 1


def _rationale_width(cfg) -> int:
    """``[contradiction] rationale_width`` (C3(b)). Anything below 1 reads as 1."""
    return max(1, int(_cfg_section(cfg).get("rationale_width", _DEFAULT_RATIONALE_WIDTH)))


def _entity_set_limit(cfg) -> int:
    """M31 |E| bound — ``[contradiction] entity_set_limit`` (see ENTITY_SET_LIMIT's basis)."""
    return int(_cfg_section(cfg).get("entity_set_limit", ENTITY_SET_LIMIT))


def _max_candidate_rows(cfg) -> int:
    """OI-111 candidate-claims row cap — ``[contradiction] max_candidate_rows``
    (see MAX_CANDIDATE_ROWS for the measured row-width arithmetic)."""
    return int(_cfg_section(cfg).get("max_candidate_rows", MAX_CANDIDATE_ROWS))


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------

_BASE_ENTITIES_SQL = text(
    """
    SELECT DISTINCT entity_id AS e FROM km.claims WHERE doc_id = :doc
    UNION
    SELECT subj_id AS e FROM km.relations WHERE doc_id = :doc
    UNION
    SELECT obj_id AS e FROM km.relations WHERE doc_id = :doc
    """
)

#: OI-111 fix 2 — the 1-hop fetch is BOUNDED in SQL. The old unbounded ``UNION`` materialized
#: every neighbour of a hub in Python before Python truncated it. Base is excluded here (E is
#: assembled base-first in Python), and the ordering is pinned to ``COLLATE "C"``:
#: ``uuid::text`` is lowercase hyphenated and C collation is byte order, which is exactly
#: Python's ``sorted(key=str)``. **Never drop the COLLATE** — under a locale collation the
#: LIMIT would select a different prefix than the Python side assumes (pinned by
#: ``test_oi111_sql_bounded_one_hop_ordering_agrees_with_python_str_sort``).
_ONE_HOP_BOUNDED_SQL = text(
    """
    SELECT e FROM (
        SELECT obj_id AS e FROM km.relations WHERE subj_id = ANY(:base)
        UNION
        SELECT subj_id AS e FROM km.relations WHERE obj_id = ANY(:base)
    ) n
    WHERE NOT (e = ANY(:base))
    ORDER BY e::text COLLATE "C"
    LIMIT :lim
    """
)

#: OI-111 fix 2 — because the fetch above is bounded, the TRUE ``|base ∪ 1-hop|`` (the M31
#: ``entity_count_pre_truncation`` number, consumed by monitoring) comes from this COUNT
#: instead. It runs entirely in Postgres with bounded (spillable) memory — that is the point.
_ENTITY_SET_COUNT_SQL = text(
    """
    SELECT count(*) FROM (
        SELECT unnest(CAST(:base AS uuid[])) AS e
        UNION
        SELECT obj_id AS e FROM km.relations WHERE subj_id = ANY(:base)
        UNION
        SELECT subj_id AS e FROM km.relations WHERE obj_id = ANY(:base)
    ) u
    """
)

_CANDIDATE_CLAIMS_SQL = text(
    """
    SELECT c.claim_id, c.entity_id, c.attribute_id, c.value_type, c.value_norm,
           c.modality::text AS modality, c.polarity, c.scope, c.cluster_id,
           c.authority_tier, c.asserted_at, c.created_at::date AS created_date,
           c.quote, c.value_raw, c.doc_id, c.char_start, c.char_end,
           COALESCE(d.title, d.filename) AS doc_title,
           a.tolerance AS tolerance,
           c.chunk_id, c.support, c.language
    FROM km.claims c
    JOIN km.attributes a ON a.attribute_id = c.attribute_id AND a.status = 'canonical'
    JOIN km.documents d ON d.doc_id = c.doc_id AND d.status IN ('active', 'degraded')
    WHERE c.entity_id = ANY(:eids) AND c.superseded_by IS NULL AND NOT c.advisory
    """
    + CONTRADICTION_HOLD_SQL
)

#: OI-111 fix 3 — the SAME predicate as _CANDIDATE_CLAIMS_SQL, counted instead of fetched.
#: Must be kept byte-for-byte in step with the WHERE/JOIN clauses above or the guard bounds
#: the wrong thing (the contradiction hold included: ONE shared fragment, pinned by test).
_CANDIDATE_CLAIMS_COUNT_SQL = text(
    """
    SELECT count(*)
    FROM km.claims c
    JOIN km.attributes a ON a.attribute_id = c.attribute_id AND a.status = 'canonical'
    JOIN km.documents d ON d.doc_id = c.doc_id AND d.status IN ('active', 'degraded')
    WHERE c.entity_id = ANY(:eids) AND c.superseded_by IS NULL AND NOT c.advisory
    """
    + CONTRADICTION_HOLD_SQL
)

_ENTITY_COUNTS_SQL = text(
    "SELECT entity_id, claim_count FROM km.entities WHERE entity_id = ANY(:eids)"
)

_EXISTING_TENSION_KEYS_SQL = text(
    "SELECT ttype::text AS ttype, dedupe_key FROM km.tensions "
    "WHERE entity_ids && CAST(:eids AS uuid[])"
)

# ANY status (W4-3, wave gate): a REJECTED suggestion must not be re-filed by every
# contradict requeue (merge / force-accept / attribute accept / sweep re-runs) — the
# dedupe key below (basis + winner/loser claim ids) treats a human decision as durable.
_OPEN_SUPERSESSIONS_SQL = text(
    "SELECT ref FROM km.review_items "
    "WHERE kind = 'supersession' AND ref->>'entity_id' = ANY(:eids_text)"
)

_EA_PAIRS_SQL = text(
    """
    SELECT DISTINCT c.entity_id, c.attribute_id
    FROM km.claims c
    JOIN km.attributes a ON a.attribute_id = c.attribute_id AND a.status = 'canonical'
    WHERE c.doc_id = :doc AND c.superseded_by IS NULL AND NOT c.advisory
    """
    + CONTRADICTION_HOLD_SQL
)

_BASE_STATEMENTS = _Statements(_CANDIDATE_CLAIMS_SQL, _CANDIDATE_CLAIMS_COUNT_SQL, _EA_PAIRS_SQL)


def _conflict_acts_on(cfg) -> bool:
    """Is the conflict plane's switch on for this stage (K3 lane L5; ``km.graph.conflicts.plane.acts_on``)?"""
    toml = getattr(cfg, "toml", cfg)
    if not isinstance(toml, dict) or "graph" not in toml:
        return False
    from km.graph.conflicts import plane

    return plane.acts_on(toml)


def _statements(cfg, base: list[uuid.UUID], job_doc: uuid.UUID | None) -> _Statements:
    """The candidate statements for this job. The base texts themselves with every graph lever off; without hidden
    facts once the hide is on ([graph.hide], lane L4); the conflict plane's population while its acts are on."""
    toml = getattr(cfg, "toml", cfg)
    if not isinstance(toml, dict) or "graph" not in toml:
        return _BASE_STATEMENTS
    from km.graph.conflicts import population

    if _conflict_acts_on(cfg):
        return _Statements(
            population.graph_population(_CANDIDATE_CLAIMS_SQL),
            population.graph_population(_CANDIDATE_CLAIMS_COUNT_SQL),
            population.graph_population(_EA_PAIRS_SQL),
            {"job_entities": list(base), "job_doc": job_doc},
        )
    if population.hide_on(toml):
        return _Statements(
            population.hidden_out(_CANDIDATE_CLAIMS_SQL),
            population.hidden_out(_CANDIDATE_CLAIMS_COUNT_SQL),
            population.hidden_out(_EA_PAIRS_SQL),
        )
    return _BASE_STATEMENTS


_DOC_META_SQL = text(
    "SELECT supersedes, authority_tier, doc_date FROM km.documents WHERE doc_id = :doc"
)

_UPSERT_TENSION_SQL = text(
    """
    INSERT INTO km.tensions (ttype, dedupe_key, entity_ids, pole_claims, engine_rationale,
                             impact, visibility)
    VALUES (CAST(:t AS km.tension_type), :k, CAST(:eids AS uuid[]), CAST(:poles AS text[]),
            :rat, :imp, 'admin')
    ON CONFLICT (store_id, ttype, dedupe_key) DO UPDATE
      SET pole_claims = EXCLUDED.pole_claims, entity_ids = EXCLUDED.entity_ids,
          impact = EXCLUDED.impact, needs_reeval = false, updated_at = now()
    RETURNING tension_id, (xmax = 0) AS inserted
    """
)

_INSERT_REVIEW_SQL = text(
    "INSERT INTO km.review_items (kind, ref, impact) "
    "VALUES (CAST(:kind AS km.review_kind), CAST(:ref AS jsonb), :impact)"
)

_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb))"
)


# ---------------------------------------------------------------------------
# entity set E
# ---------------------------------------------------------------------------


def _hold_params(conn: Connection, hold: ContradictionHold | None) -> dict[str, list[str]]:
    """The contradiction hold's binds for a candidate statement. ``hold`` is the one this job already read; with
    none in hand it is read HERE (``km.claims.strata.contradiction_hold``) — a candidate statement never runs
    without it, and an unreadable hold raises (fail closed)."""
    return (hold if hold is not None else contradiction_hold(conn)).params()


def _count_candidate_rows(
    conn: Connection,
    eids: list[uuid.UUID],
    hold: ContradictionHold | None = None,
    statements: _Statements = _BASE_STATEMENTS,
) -> int:
    """Rows ``_CANDIDATE_CLAIMS_SQL`` would materialize for ``eids`` (OI-111 fix 3)."""
    if not eids:
        return 0
    return int(
        conn.execute(
            statements.count,
            {"eids": list(eids), **_hold_params(conn, hold), **statements.params},
        ).scalar_one()
    )


def _candidate_row_guard(
    conn: Connection,
    base: list[uuid.UUID],
    neighbours: list[uuid.UUID],
    cfg,
    hold: ContradictionHold | None = None,
    statements: _Statements = _BASE_STATEMENTS,
) -> tuple[list[uuid.UUID], CandidateRowGuard]:
    """OI-111 fix 3 — bound the ``_load_claims`` transient by COUNTING before fetching.

    Shrinks the 1-hop budget by halving until the candidate-row count is under
    ``max_candidate_rows``. ``neighbours`` is already the deterministic sorted prefix, so a
    smaller budget is a PREFIX of a larger one — no re-query of the 1-hop set is needed, only
    a re-count.

    **Base is a floor.** If base alone still exceeds the cap we PROCEED with base and flag it
    (``over_cap``) at ERROR: a silent skip would drop the document's own contradictions with
    no trace, which is exactly the failure mode OI-111 exists to remove.

    Snapshot note (review F3): under READ COMMITTED the COUNT and the later ``_load_claims``
    fetch are separate snapshots, so the bound is approximate under concurrent claim-plane
    commits. Harmless at ``pools.contradict = 1``; revisit if the pool question is reopened.
    """
    cap = _max_candidate_rows(cfg)
    guard = CandidateRowGuard(max_rows=cap)
    eids = list(base) + list(neighbours)
    if hold is None and eids:
        hold = contradiction_hold(conn)  # ONE read for every re-count below
    rows = _count_candidate_rows(conn, eids, hold, statements)
    guard.rows_pre_guard = rows
    guard.rows = rows

    budget = len(neighbours)
    while rows > cap and budget > 0:
        budget //= 2
        eids = list(base) + list(neighbours[:budget])
        rows = _count_candidate_rows(conn, eids, hold, statements)
        guard.shrunk = True
        guard.rows = rows

    if guard.shrunk:
        # One line, not one per halving: the loop runs at most log2(|1-hop|) times.
        log.warning(
            "contradict: candidate-row guard shrank the 1-hop budget %d -> %d entities "
            "(%d -> %d candidate rows, max_candidate_rows=%d) — see audit ref "
            "candidate_row_guard_shrunk",
            len(neighbours),
            budget,
            guard.rows_pre_guard,
            rows,
            cap,
        )

    if rows > cap:
        guard.over_cap = True
        log.error(
            "contradict: candidate_rows_over_cap — base entity set alone yields %d candidate "
            "claim rows, over max_candidate_rows=%d; PROCEEDING with base (%d entities). The "
            "transient is unbounded for this run — see audit ref candidate_rows_over_cap",
            rows,
            cap,
            len(base),
        )
    return eids, guard


def _expand_and_bound(
    conn: Connection, base: list[uuid.UUID], cfg=None, *, job_doc: uuid.UUID | None = None
) -> EntitySet:
    """base ∪ 1-hop over relations (both directions), sorted, bounded to the configured
    ``[contradiction] entity_set_limit`` (default ENTITY_SET_LIMIT), then bounded again by the
    candidate-row guard (``max_candidate_rows``).

    **Base-first (OI-111).** ``E = sorted(base) + first (limit - |base|) sorted 1-hop``: a
    1-hop neighbour can never evict one of the document's own entities. Only if ``|base|``
    itself exceeds the limit is base truncated — deterministically, sorted, with its own
    WARNING (not yet observed, but close: max base 2,946 vs limit 4000 on the 500-doc run
    corpus, measured 2026-08-04 — at the owner-capped 1,500 docs this branch is plausible).

    ``pre_truncation_count`` / ``truncated`` keep their exact pre-OI-111 meaning (see
    EntitySet); they are threaded to ``ContradictStats`` and the ``contradict.run`` audit ref
    so truncation stays discoverable from persisted state (OI-29 class), not just this WARNING.
    """
    limit = _entity_set_limit(cfg)
    base_sorted = sorted(set(base), key=str)
    if not base_sorted:
        return EntitySet(entity_ids=[], pre_truncation_count=0, truncated=False)

    # TRUE |base ∪ 1-hop| — computed in Postgres so it survives the bounded fetch below.
    pre_count = int(conn.execute(_ENTITY_SET_COUNT_SQL, {"base": base_sorted}).scalar_one())
    pre_count = max(pre_count, len(base_sorted))

    neighbours: list[uuid.UUID] = []
    left_base: list[uuid.UUID] = []
    if len(base_sorted) >= limit:
        if len(base_sorted) > limit:
            left_base = base_sorted[limit:]
            log.warning(
                "contradict: BASE entity set alone (%d) exceeds entity_set_limit=%d — base "
                "truncated to the sorted first %d and NO 1-hop expansion is performed "
                "(OI-111; max observed base 2,946 at run scale, 2026-08-04)",
                len(base_sorted),
                limit,
                limit,
            )
            base_sorted = base_sorted[:limit]
    else:
        neighbours = [
            row.e
            for row in conn.execute(
                _ONE_HOP_BOUNDED_SQL, {"base": base_sorted, "lim": limit - len(base_sorted)}
            )
        ]

    if pre_count > limit:
        log.warning(
            "contradict: entity set E truncated %d -> %d (M31 bound, entity_set_limit=%d; "
            "base-first per OI-111 — all %d base entities retained)",
            pre_count,
            len(base_sorted) + len(neighbours),
            limit,
            len(base_sorted),
        )

    # The contradiction hold, read ONCE for this job (R-143-75 / R-143-81) and carried on the EntitySet.
    hold = contradiction_hold(conn)
    statements = _statements(cfg, base_sorted, job_doc)
    if _conflict_acts_on(cfg):
        # U-4: pairs form inside one subject, so a 1-hop neighbour adds no pair with a new fact: it leaves the
        # comparison (and the locks and the coverage rows) and stays for page regeneration
        eids, guard = _candidate_row_guard(conn, base_sorted, [], cfg, hold, statements)
        return EntitySet(
            entity_ids=sorted(eids, key=str),
            pre_truncation_count=pre_count,
            truncated=pre_count > limit,
            hold=hold,
            guard=guard,
            statements=statements,
            left_base=left_base,
            regen_ids=sorted({*base_sorted, *neighbours}, key=str),
        )
    eids, guard = _candidate_row_guard(conn, base_sorted, neighbours, cfg, hold, statements)
    # Base-first is a SELECTION rule, not an ordering one: E is still returned fully sorted,
    # so an untruncated run is byte-identical to the pre-OI-111 flat-sorted union.
    return EntitySet(
        entity_ids=sorted(eids, key=str),
        pre_truncation_count=pre_count,
        truncated=pre_count > limit,
        hold=hold,
        guard=guard,
        statements=statements,
        left_base=left_base,
    )


def entity_set_E(conn: Connection, doc_id: uuid.UUID, cfg=None) -> list[uuid.UUID]:
    """Doc's claim+relation entities plus one hop over relations (M31 bounded, sorted)."""
    base = [row.e for row in conn.execute(_BASE_ENTITIES_SQL, {"doc": doc_id})]
    return _expand_and_bound(conn, base, cfg, job_doc=doc_id).entity_ids


# ---------------------------------------------------------------------------
# pure classification
# ---------------------------------------------------------------------------


def _principle_envelope(principle: _Claim, cfg) -> tuple[object, object] | None:
    """The ``(min, max)`` envelope to adjudicate ``principle`` against, or ``None``.

    Two sources, in strict precedence:

    1. the extractor's own ``value_norm['min'/'max']`` — always honoured, flag or no flag;
    2. **OI-20 activation** (only under ``bounds_envelope_derivation_enabled``, default OFF):
       a deterministic derivation off ``value_raw`` (:mod:`km.claims.bounds`) for the claims
       that carry no envelope at all, which under the deployed v1 extractor is all of them.

    Source 2 never overrides source 1: a model that stated an envelope owns it.
    """
    pn = principle.value_norm
    if not isinstance(pn, dict):
        return None
    if "min" in pn or "max" in pn:
        return pn.get("min"), pn.get("max")
    if principle.value_type != "quantity" or not _bounds_envelope_derivation_enabled(cfg):
        return None
    env = derive_envelope(principle.value_raw, pn)
    if env is None:
        return None
    return env["min"], env["max"]


def _violates(principle: _Claim, other: _Claim, cfg=None) -> bool:
    """True iff ``other``'s SI magnitude falls outside ``principle``'s ``{min,max}`` envelope.

    ``cfg`` is optional and defaults to ``None`` = derivation OFF, so every existing caller
    (and the counterfactual tooling) keeps its exact pre-OI-20 behaviour.
    """
    if principle.modality != "principle":
        return False
    on = other.value_norm
    if not isinstance(on, dict):
        return False
    si = on.get("si")
    if not isinstance(si, int | float) or isinstance(si, bool):
        return False
    envelope = _principle_envelope(principle, cfg)
    if envelope is None:
        return False
    lo, hi = envelope
    outside = (isinstance(lo, int | float) and not isinstance(lo, bool) and si < lo) or (
        isinstance(hi, int | float) and not isinstance(hi, bool) and si > hi
    )
    if outside and _bounds_envelope_derivation_enabled(cfg):
        pn = principle.value_norm
        if isinstance(pn, dict) and "min" not in pn and "max" not in pn:
            # Discoverability (OI-29 class): a DERIVED envelope changed a durable verdict, so
            # say so with both pole ids — never a silent re-typing. OI-1188 G2 (D-1696): the
            # ids name the rows, so the line carries the value_raw's LENGTH only and no bound:
            # the raw value and the derived min / max are the claim's own value (document
            # text), and the journal sits outside every personal store; read both off the
            # principle's row by its id.
            log.info(
                "bounds envelope DERIVED from the principle's value_raw (%d chars): claim %s "
                "violates principle %s (OI-20 activation)",
                len(principle.value_raw or ""),
                other.claim_id,
                principle.claim_id,
            )
    return bool(outside)


def _bounds_exceeded(a: _Claim, b: _Claim, cfg=None) -> bool:
    return _violates(a, b, cfg) or _violates(b, a, cfg)


def _spans_overlap(a: _Claim, b: _Claim) -> bool:
    """Half-open span overlap within the SAME document. Offsets index the per-document canonical
    text, so an overlap only means anything when the doc ids match.

    OI-603 lane L2 (PLAN-r5 Q15 (c)): each side is read on its KEY span — a v2 row's VALUE ANCHOR
    (REQUIRED; :func:`km.claims.extract.support_key_span` raises without one), a v1 row's own span —
    so two cells of one table row (one v2 span, two value anchors) are never "the same span"."""
    if a.doc_id != b.doc_id:
        return False
    a_cs, a_ce = support_key_span(a.support, a.char_start, a.char_end)
    b_cs, b_ce = support_key_span(b.support, b.char_start, b.char_end)
    if a_cs == b_cs and a_ce == b_ce:
        return True  # covers zero-length spans
    return a_cs < b_ce and b_cs < a_ce


def _same_span_artifact(members_a: list[_Claim], members_b: list[_Claim]) -> bool:
    """OI-109: True iff the two clusters are one assertion sighted twice within a single
    document — i.e. every member of both clusters lives in the SAME document AND some member of
    one overlaps a member of the other. Callers are already scoped to one (entity, attribute)
    group.

    The single-document gate is the walk-scale tightening (MANDATORY REVIEW AMENDMENT item 3,
    option b): if either cluster carries a member in a DIFFERENT document, the conflict has
    independent cross-document corroboration and is NOT suppressed. Member lists are bounded by
    ``max_group_claims``, so the O(n*m) scan is fine; a span-envelope shortcut would over-suppress.
    """
    if not _single_document_pair(members_a, members_b):
        return False
    return any(_spans_overlap(x, y) for x in members_a for y in members_b)


def _single_document_pair(members_a: list[_Claim], members_b: list[_Claim]) -> bool:
    """OI-332: True iff every member of both clusters lives in ONE document.

    The same single-document test :func:`_same_span_artifact` applies, factored out and used on
    its own: a cluster carrying a member in a DIFFERENT document has independent cross-document
    corroboration, and neither guard may suppress such a pair.

    ⚠ ``members`` are the candidate claims this run LOADED, not necessarily the full cluster. If
    the OI-111 candidate-row guard shrank the 1-hop budget and dropped a cluster's
    other-document member, this reads True where the complete cluster would say False. That is
    the exposure OI-109's guard already carries, and it is bounded the same way — the shrink is
    itself persisted (``candidate_row_guard_shrunk``), so a suppression taken under a shrunk
    budget is reconstructible. Recorded here rather than fixed: closing it means a per-cluster
    membership read inside the pair loop, which is the cost profile the row-count guard exists
    to avoid. The DISPOSITION sweep, which runs outside the stage and can afford it, takes the
    complete member-level read (:mod:`km.claims.scope_sweep`).
    """
    return len({m.doc_id for m in members_a} | {m.doc_id for m in members_b}) == 1


def _capped_rationale(ttype: str) -> str:
    """OI-332: the display-only label a tension carries when the per-group rationale cap bit.

    Deliberately distinct from :func:`_make_rationale`'s failure fallback — "the model was not
    asked" and "the model was asked and failed" are different facts, and the admin inbox is the
    one place that difference is read.
    """
    return f"{ttype}: rationale not generated (per-group rationale cap, OI-332)."


def value_canon_ref(cfg, report: Counter) -> dict:
    """The ``contradict.run`` ref's ``value_canon`` block: both levers' states + the counters.

    Keys present ALWAYS (zeros included), so "the lever was on and nothing moved" and "the
    lever was off" are distinguishable from the persisted row alone.
    """
    keys = (
        "identifier_dissolved",
        "boolean_nontoken_abstain",
        "boolean_mixed_polarity_abstain",
        "mixed_type_abstain",
        "scope_type_normalized",
        "quantity_dimension_abstain",
        "quantity_temperature_ambiguous",
        "quantity_converted_hz",
        "quantity_converted_w",
        "quantity_converted_pa",
        "quantity_converted_temperature",
        "quantity_temperature_same_scale",
    )
    # a combined alias ("pa+w") is rare but must never be dropped from the persisted row
    extra = sorted(k for k in report if k.startswith("quantity_converted_") and k not in keys)
    return {
        "value_canon_enabled": value_canon.value_canon_enabled(cfg),
        "quantity_compare_v2": value_canon.quantity_compare_v2_enabled(cfg),
        **{k: int(report.get(k, 0)) for k in (*keys, *extra)},
    }


def _structured_ttype(a: _Claim, b: _Claim, cfg, *, report=None) -> str | None:
    """Tension type for a structured (clustered) pole pair, or None for no tension.

    Scope is gated FIRST (Design §5.4 / modality-matrix precedence): incompatible OR
    incomparable scopes ⇒ ``scope_mismatch``. Comparable scopes ⇒ a tension is minted only
    when the values conflict OR a principle envelope is exceeded; the surviving pair is then
    classified by the addendum-#6 matrix.

    Polarity-aware conflict (addendum M2/#21 — ``norm_key`` includes polarity so opposite-
    polarity claims NEVER corroborate and are deliberately kept in separate clusters to be
    CONTRASTED). For comparable structured values the conflict is the XOR of value-difference
    and polarity-opposition:
      * equal value  + opposite polarity ("is X" / "is NOT X")  → conflict (clearest hard case);
      * differing value + same polarity  ("is X" / "is Y")      → conflict (the core case);
      * equal value  + same polarity                            → corroboration (no tension);
      * differing value + opposite polarity ("is X" / "is NOT Y")→ mutually consistent (no tension).
    ``values_conflict`` returning None (text / structurally-uncomparable) yields no structured
    verdict here — that pair is the semantic-advisory path's concern, never a structured tension.

    OI-487 lane Q2, under the km.toml-only ``[claims].value_canon_enabled`` (default OFF): a pair
    of DIFFERENT value types, and a boolean pair of MIXED polarity, get no structured verdict (the
    extractor writes one boolean fact both as false/negates == false/affirms and as false/negates
    == true/affirms, so no polarity rule can decide it — probe p13), and an integral numeric
    scope string compares as the integer. Every such abstain is counted in ``report`` (a
    Counter persisted in the ``contradict.run`` ref): a None on a structured pair writes no row
    anywhere else. With the lever off this function is byte-identical.
    """
    normalize = _scope_key_normalization_enabled(cfg)
    canon = value_canon.value_canon_enabled(cfg)
    scope_verdict = scope_compatibility(
        a.scope, b.scope, normalize_keys=normalize, canon_values=canon
    )
    if (
        canon
        and report is not None
        and scope_verdict != scope_compatibility(a.scope, b.scope, normalize_keys=normalize)
    ):
        report["scope_type_normalized"] += 1
    if scope_verdict != "comparable":
        return classify_pair(a.modality, b.modality, scope_compatible=False)
    if canon and a.value_type != b.value_type:
        if report is not None:
            report["mixed_type_abstain"] += 1
        return None
    if canon and a.value_type == "boolean" and a.polarity != b.polarity:
        if report is not None:
            report["boolean_mixed_polarity_abstain"] += 1
        return None
    norm_a, norm_b = a.value_norm, b.value_norm
    if a.value_type == "date":
        # FA-27 wiring (lane H-VERSION, fa-pkg INDEX P6): a Farsi Jalali date compares on the converter's ISO date,
        # never on the model's calendar conversion; any other claim keeps its value_norm (byte-identical).
        norm_a = date_comparison_value(a.value_raw, norm_a, language=a.language)
        norm_b = date_comparison_value(b.value_raw, norm_b, language=b.language)
    vc = values_conflict(a.value_type, norm_a, norm_b, a.tolerance or {}, cfg, report=report)
    be = _bounds_exceeded(a, b, cfg)
    polar_conflict = None if vc is None else (bool(vc) != (a.polarity != b.polarity))
    if polar_conflict or be:
        # OI-140's recurring-event guard, consulted ONLY on the mint path and only under its
        # (default-off) flag — so a disabled guard cannot change a single verdict.
        if _recurring_event_veto_enabled(cfg):
            reason = recurring_event_veto(
                a.scope, a.quote, a.value_raw, b.scope, b.quote, b.value_raw
            )
            if reason is not None:
                log.info(
                    "recurring-event veto (%s) suppressed a structured tension: %s / %s",
                    reason,
                    a.claim_id,
                    b.claim_id,
                )
                return None
        return classify_pair(a.modality, b.modality, scope_compatible=True, bounds_exceeded=be)
    return None


def _newest(*claims: _Claim) -> date | None:
    dates = [d for c in claims if (d := c.asserted_at or c.created_at) is not None]
    return max(dates) if dates else None


def _fr_k6_ok(winner: _Claim, loser: _Claim) -> bool:
    """FR-K6: an informal-source (tier-4) winner must never supersede a higher-authority loser."""
    return not (winner.authority_tier == 4 and loser.authority_tier < 4)


def _supersession_decision(a: _Claim, b: _Claim) -> dict | None:
    """Producer (a): the authority-dominance / newer-decision supersession suggestion (#12).

    Returns a ``supersession`` ref (basis + winner/loser claim ids + entity/attribute;
    ``tension_id`` filled at write) or None. Two INDEPENDENT bases (#12 / plan Task 9:
    "one pole strictly dominates on authority OR a newer decision-modality claim conflicts"),
    tried newer-decision first (a governance decision that post-dates a conflicting claim can
    supersede even a higher-authority one), then authority dominance.

    FR-K6 is applied per basis, not as a terminal veto: a newer-decision winner that is
    informal-source (tier 4) over a higher-authority loser is barred — but the pair may STILL
    strictly dominate the other way on authority, so we fall through to the authority-dominance
    basis (whose winner is FR-K6-checked in its own right). Concretely: a newer tier-4 chat
    "decision" conflicting with an older tier-1 standard yields an ``authority_dominance`` item
    whose winner is the tier-1 claim — the informal-contradicts-standard cleanup #12/FR-K6
    anticipates — never nothing at all.
    """
    da = a.asserted_at or a.created_at
    db = b.asserted_at or b.created_at
    newer = older = None
    if da and db and da != db:
        newer, older = (a, b) if da > db else (b, a)

    winner = loser = basis = None
    # ``newer``/``older`` are assigned as a pair, so the second guard is a formality — it is
    # spelled out because nothing in the types ties the two names together.
    if (
        newer is not None
        and older is not None
        and newer.modality == "decision"
        and _fr_k6_ok(newer, older)
    ):
        winner, loser, basis = newer, older, "newer_decision"
    else:
        wa, wb = authority_weight(a.authority_tier), authority_weight(b.authority_tier)
        if wa != wb:
            cand_w, cand_l = (a, b) if wa > wb else (b, a)
            if _fr_k6_ok(cand_w, cand_l):
                winner, loser, basis = cand_w, cand_l, "authority_dominance"

    if winner is None or loser is None:
        return None  # no surviving basis (equal authority, no newer decision, or FR-K6-barred)
    return {
        "basis": basis,
        "winner_claim_id": winner.claim_id,
        "loser_claim_id": loser.claim_id,
        "tension_id": None,
        "entity_id": str(winner.entity_id),
        "attribute_id": str(winner.attribute_id),
        "new_doc_id": None,
        "old_doc_id": None,
    }


def _cosine(u: list[float], v: list[float]) -> float:
    """Plain cosine over two dense vectors.

    ⚠ OI-113 G1: this is **no longer a contradiction verdict input** and must never become one
    again (the excised producer's measured precision was 0.000, and DoR §3.4 rules cosine out of
    the replacement's verdict entirely). It survives only as a shared numeric helper for OTHER
    planes — ``km.synth.diff_gate`` and ``eval/tools/resolver_tuning.py`` import it so their
    numbers are the engine's arithmetic rather than a re-implementation. Adding a caller in this
    module would re-home the deleted mechanism.
    """
    dot = sum(x * y for x, y in zip(u, v, strict=False))
    nu = math.sqrt(sum(x * x for x in u))
    nv = math.sqrt(sum(y * y for y in v))
    if nu == 0.0 or nv == 0.0:
        return 0.0
    return dot / (nu * nv)


# ---------------------------------------------------------------------------
# rationale
# ---------------------------------------------------------------------------

_rationale_prompt_cache: str | None = None


def _rationale_prompt() -> str:
    global _rationale_prompt_cache
    if _rationale_prompt_cache is None:
        _rationale_prompt_cache = _RATIONALE_PROMPT_PATH.read_text(encoding="utf-8").strip()
    return _rationale_prompt_cache


def _rationale_messages(ttype: str, poles: list[_Claim]) -> list[dict]:
    lines = [f"Tension type (engine label, do not restate): {ttype}", ""]
    for i, c in enumerate(poles, start=1):
        lines.append(
            f"Pole {i}: modality={c.modality}, polarity={c.polarity}, "
            f"value={c.value_raw!r}, document={c.doc_title!r}\n"
            f"        quote: {c.quote!r}"
        )
    return [
        {"role": "system", "content": _rationale_prompt()},
        {"role": "user", "content": "\n".join(lines)},
    ]


def _make_rationale(llm: LLMClient, cfg, ttype: str, poles: list[_Claim]) -> str:
    """One km-generate call; a failure degrades to a deterministic label (display-only).

    ``enable_thinking: false`` (owner ruling 2026-09-14): a 300-token one-sentence
    characterization, and a reasoning trace would eat the budget and return empty content,
    degrading every tension to the deterministic fallback label. Claim-plane, so it runs on the
    extract serve too — see ``km.common.llm.thinking_kwargs``.
    """
    try:
        return llm.generate(
            _rationale_messages(ttype, poles),
            model=generate_model(cfg),
            max_tokens=_rationale_tokens(cfg),
            temperature=0.0,
            extra_body=thinking_kwargs(False),
        )
    except Exception as exc:  # noqa: BLE001 — rationale is advisory; never fail the stage on it
        # Plan OUTAGE Row 1 (R-122-21 "items must be paused"): an OUTAGE / TIMEOUT class is NOT a
        # rationale failure — swallowing it minted every tension of an outage with the fallback
        # label, permanently. Re-raise it: the job then re-queues FREE and pauses like any other.
        # Content-class failures (an empty answer, a 400) keep the display-only fallback.
        from km.orchestrator.outage import is_free

        if is_free(exc):
            raise
        log.warning("contradict: rationale generation failed for ttype=%s; using fallback", ttype)
        return f"{ttype}: automated characterization unavailable."


# ---------------------------------------------------------------------------
# evaluation (pure over in-memory claims; uses the LLM for rationale + embeddings)
# ---------------------------------------------------------------------------


def _primary(claims: list[_Claim]) -> _Claim:
    """Cluster primary ordering: authority_tier ASC, asserted_at ASC NULLS LAST, claim_id ASC."""
    return min(claims, key=lambda c: (c.authority_tier, c.asserted_at or date.max, c.claim_id))


def _group_by(claims: list[_Claim], key) -> dict:
    out: dict = {}
    for c in claims:
        out.setdefault(key(c), []).append(c)
    return out


class _InFlightPeak:
    """A context manager counting concurrent entries; `.max` is the observed peak (C3(b))."""

    def __init__(self) -> None:
        self._n = 0
        self.max = 0
        self._lock = threading.Lock()

    def __enter__(self) -> None:
        with self._lock:
            self._n += 1
            self.max = max(self.max, self._n)

    def __exit__(self, *exc: object) -> None:
        with self._lock:
            self._n -= 1


def _evaluate(
    claims: list[_Claim],
    *,
    cfg,
    llm: LLMClient,
    entity_claim_counts: dict[str, int],
    existing_tension_keys: set[tuple[str, str]],
    existing_supersession_keys: set[tuple[str, str, str]],
    gate: SemanticGateState | None = None,
    heartbeat: Callable[[], None] | None = None,
    group_report: GroupGuardReport | None = None,
    canon_report: Counter | None = None,
) -> tuple[list[_TensionCandidate], int, int, int, int, list[dict]]:
    """Structured pass → (tension candidates, groups_skipped, rationale_calls,
    semantic_disabled_groups, same_span_artifact_suppressed, same_span_artifact_samples).

    ``group_report`` (OI-332) is an OUT-parameter filled with the three per-group guards'
    counters — see :class:`GroupGuardReport` for why it is not three more tuple elements. The
    guards RUN whether or not one is supplied; passing ``None`` only discards their counters,
    so a caller can never accidentally disable a guard by forgetting the argument.

    ``heartbeat`` (OI-240) is the orchestrator's lease refresh (``make_heartbeat``: throttled,
    on its OWN short ``engine.begin()`` — never the caller's read connection or the stage
    transaction). It fires at the top of every (entity, attribute) group and after every
    km-generate rationale call, so a 20–50 min loop keeps ``jobs.claimed_at`` fresh instead
    of reading ``[STALE?]`` in ``km ingest progress`` after 10 min. ``None`` (direct/test
    callers) beats nothing.

    ``gate`` is the OI-113 semantic producer's stage-time activation state (design §4 part 3).
    It is read, never assumed: while ``gate.active`` is False — which is every deployment today —
    the semantic producer contributes NOTHING, and the groups it would have examined are counted
    so the darkness is discoverable from persisted state (OI-29). ``gate=None`` (direct/test
    callers with no DB) means "no measured state available" and is therefore INACTIVE — the same
    fail-safe rule OI-42 applies to an unmeasured stratum."""
    if gate is None:
        gate = SemanticGateState(flag_on=False, override=False)
    # OI-487 lane Q2: an OUT-parameter like `group_report` — the abstain counters of the
    # value-canon / quantity-v2 levers. A throwaway when the caller passes none.
    if canon_report is None:
        canon_report = Counter()
    max_group = _max_group(cfg)
    tensions: list[_TensionCandidate] = []
    seen_keys: set[tuple[str, str]] = set()
    seen_supersessions: set[tuple[str, str, str]] = set()
    groups_skipped = 0
    rationale_calls = 0
    # OI-109 same-span extraction-artifact guard (default ON) + its persisted trace.
    suppress_same_span = _same_span_suppression_enabled(cfg)
    same_span_artifact_suppressed = 0
    same_span_artifact_samples: list[dict] = []
    # OI-332: the three per-group guards. `gr` is a throwaway when the caller passes none, so
    # the guards themselves are unconditional — only their counters can be discarded.
    gr = group_report if group_report is not None else GroupGuardReport()
    suppress_same_doc_sm = _same_doc_scope_mismatch_suppression_enabled(cfg)
    suppress_scope_subset = same_doc_scope_subset_enabled(cfg)
    max_pairs = _max_group_pairs(cfg)
    max_rationales = _max_group_rationales(cfg)
    gr.max_group_pairs = max_pairs
    gr.max_group_rationales = max_rationales
    width = _rationale_width(cfg)
    gr.rationale_width = width
    # C3(b): at width > 1 a NEW, uncapped pair's call is DEFERRED — (index into `tensions`,
    # ttype, poles) — and run after the structured pass. Everything the loop DECIDES (cap,
    # counters, order) is unchanged; only WHEN the call happens moves.
    pending: list[tuple[int, str, list[_Claim]]] = []

    def entity_count_for(eids: list[str]) -> int:
        return max((entity_claim_counts.get(e, 0) for e in eids), default=0)

    # ---- structured pass: per (entity, attribute), compare cluster primaries -------------
    for (_ent, _attr), group in _group_by(claims, lambda c: (c.entity_id, c.attribute_id)).items():
        if heartbeat is not None:
            heartbeat()  # OI-240: once per group, whatever the group goes on to cost
        if len(group) > max_group:
            groups_skipped += 1
            log.warning(
                "contradict: (entity=%s, attribute=%s) group of %d exceeds max_group_claims=%d "
                "— skipped",
                _ent,
                _attr,
                len(group),
                max_group,
            )
            continue
        by_cluster = _group_by(
            [c for c in group if c.value_type != "text" and c.cluster_id is not None],
            lambda c: c.cluster_id,
        )
        # The cluster id is carried out of the grouping key rather than re-read off the
        # primary: the comprehension above already filtered ``cluster_id is not None``, and
        # the key is the only place that fact survives as a non-optional ``uuid.UUID``.
        rep_groups: list[tuple[uuid.UUID, _Claim, list[_Claim]]] = [
            (cid, _primary(members), members) for cid, members in by_cluster.items()
        ]
        # OI-332: the group's pairs are COLLECTED first and only then capped and priced.
        # Before this the loop minted and paid for a rationale inside the pair iteration, so
        # neither cap could exist: a cap has to see the whole group to know what to drop.
        group_pairs: list[tuple[str, str, _Claim, _Claim, bool]] = []
        for (cid_a, ra, ma), (cid_b, rb, mb) in combinations(rep_groups, 2):
            ttype = _structured_ttype(ra, rb, cfg, report=canon_report)
            if ttype is None:
                continue
            # OI-109: a source span cannot contradict itself. Suppress BEFORE the dedupe key
            # is claimed and BEFORE any km-generate rationale is spent — the pair is an
            # extraction/identity artifact, never reaches km.tensions, and never files a
            # supersession review item.
            if suppress_same_span and _same_span_artifact(ma, mb):
                same_span_artifact_suppressed += 1
                if len(same_span_artifact_samples) < 20:
                    same_span_artifact_samples.append(
                        {
                            "ttype": ttype,
                            "doc_id": str(ra.doc_id),
                            "poles": [ra.claim_id, rb.claim_id],
                        }
                    )
                log.warning(
                    "contradict: suppressed same-span extraction artifact (OI-109) "
                    "ttype=%s doc=%s poles=%s/%s",
                    ttype,
                    ra.doc_id,
                    ra.claim_id,
                    rb.claim_id,
                )
                continue
            single_doc = _single_document_pair(ma, mb)
            # OI-332: a `scope_mismatch` verdict is reached BEFORE any value comparison — it
            # says "not comparable", never "they disagree". Within ONE document that is the
            # author's own sectioning of a SET (a chronology under headings), not a conflict
            # between sources, and the C(n,2) loop turns it into thousands of admin-inbox
            # rows. Suppressed here, on the same single-document boundary OI-109 drew, before
            # the dedupe key is claimed and before any rationale is spent.
            if suppress_same_doc_sm and ttype == "scope_mismatch" and single_doc:
                gr.same_doc_scope_mismatch_suppressed += 1
                if len(gr.same_doc_scope_mismatch_samples) < 20:
                    gr.same_doc_scope_mismatch_samples.append(
                        {
                            "doc_id": str(ra.doc_id),
                            "entity_id": str(ra.entity_id),
                            "attribute_id": str(ra.attribute_id),
                            "poles": [ra.claim_id, rb.claim_id],
                        }
                    )
                continue
            # OI-487 lane R R.3 (b): the same-document scope-SUBSET rule — decided in every lever state (the
            # `would_` count), applied only under the km.toml-only lever; same boundary and same place as OI-332.
            if ttype != "scope_mismatch" and same_doc_scope_subset(ra, rb, ma, mb):
                gr.same_doc_scope_subset_would_suppress += 1
                if suppress_scope_subset:
                    gr.same_doc_scope_subset_suppressed += 1
                    if len(gr.same_doc_scope_subset_samples) < 20:
                        gr.same_doc_scope_subset_samples.append(
                            {
                                "ttype": ttype,
                                "doc_id": str(ra.doc_id),
                                "entity_id": str(ra.entity_id),
                                "attribute_id": str(ra.attribute_id),
                                "poles": [ra.claim_id, rb.claim_id],
                            }
                        )
                    continue
            poles_cids = sorted([cid_a.hex, cid_b.hex])
            dk = dedupe_key(True, poles_cids)
            if (ttype, dk) in seen_keys:
                continue
            seen_keys.add((ttype, dk))
            group_pairs.append((ttype, dk, ra, rb, single_doc))

        # OI-332 keep-order — severity, then cross-document before same-document, then the
        # content-derived dedupe key — so a re-run treats exactly the same pairs the same way
        # (dedupe keys stay additive across runs) and whatever a cap withholds is the least
        # informative pair in the group, never a lottery.
        #
        # It is applied whenever EITHER cap can bite, not just the pair cap (review r1 MINOR-5):
        # the rationale loop walks this list in order, so under `combinations()` order alone a
        # group of 60 pairs with a 50-rationale cap could spend the budget on same-document
        # advisories and leave cross-document `hard` pairs with the fallback label. One promise,
        # both caps.
        if (max_pairs > 0 and len(group_pairs) > max_pairs) or (
            max_rationales > 0 and len(group_pairs) > max_rationales
        ):
            group_pairs.sort(key=lambda p: (_PAIR_KEEP_RANK.get(p[0], 99), 1 if p[4] else 0, p[1]))
        if max_pairs > 0 and len(group_pairs) > max_pairs:
            dropped = len(group_pairs) - max_pairs
            group_pairs = group_pairs[:max_pairs]
            gr.pairs_capped += dropped
            gr.pair_capped_groups += 1
            log.warning(
                "contradict: (entity=%s, attribute=%s) pair cap max_group_pairs=%d dropped %d "
                "surviving pole pair(s) — they were NOT minted (see audit ref pairs_capped)",
                _ent,
                _attr,
                max_pairs,
                dropped,
            )

        group_rationales = 0
        for ttype, dk, ra, rb, _single in group_pairs:
            eids = sorted({str(ra.entity_id), str(rb.entity_id)})
            imp = impact(
                [authority_weight(ra.authority_tier), authority_weight(rb.authority_tier)],
                entity_count_for(eids),
                _newest(ra, rb),
            )
            is_new = (ttype, dk) not in existing_tension_keys
            rationale = ""
            if is_new:
                # OI-332 rationale cap: the tension is still minted, carrying the deterministic
                # display-only label. An EXISTING key never cost a call and never consumes cap.
                if max_rationales > 0 and group_rationales >= max_rationales:
                    rationale = _capped_rationale(ttype)
                    gr.rationale_calls_capped += 1
                elif width > 1:
                    pending.append((len(tensions), ttype, [ra, rb]))
                    rationale_calls += 1
                    group_rationales += 1
                else:
                    rationale = _make_rationale(llm, cfg, ttype, [ra, rb])
                    rationale_calls += 1
                    group_rationales += 1
                    gr.rationale_max_in_flight = 1
                    if heartbeat is not None:
                        heartbeat()  # OI-240: a group of n clusters costs C(n,2) model calls
            supersession = None
            if ttype != "scope_mismatch":
                supersession = _supersession_decision(ra, rb)
                if supersession is not None:
                    key = (
                        supersession["basis"],
                        supersession["winner_claim_id"],
                        supersession["loser_claim_id"],
                    )
                    if key in existing_supersession_keys or key in seen_supersessions:
                        supersession = None
                    else:
                        seen_supersessions.add(key)
            tensions.append(
                _TensionCandidate(
                    ttype=ttype,
                    dedupe_key=dk,
                    entity_ids=eids,
                    pole_claims=[ra.claim_id, rb.claim_id],
                    impact=imp,
                    rationale=rationale,
                    is_new=is_new,
                    supersession=supersession,
                )
            )

    # ---- C3(b): the deferred rationale calls, fanned at `rationale_width` ------------------
    if pending:
        peak = _InFlightPeak()

        def _one(item: tuple[int, str, list[_Claim]]) -> str:
            # Worker thread: model I/O only — no DB, no heartbeat (run_fanout's contract).
            # `_make_rationale` never raises (its except returns the fallback label).
            with peak:
                return _make_rationale(llm, cfg, item[1], item[2])

        results = run_fanout(pending, _one, k=width, on_tick=heartbeat)
        for (idx, _ttype, _poles), text_out in zip(pending, results, strict=True):
            tensions[idx].rationale = text_out
        gr.rationale_max_in_flight = peak.max

    # ---- semantic (text-claim) pass ------------------------------------------------------
    # EXCISED (OI-113 G1). The cosine producer that lived here — embed(value_raw) pairs of
    # opposite-polarity text claims, mint above 0.80 — measured precision 0.000 and is deleted,
    # not flagged off: `"contradiction."` is an admin-editable prefix, so a default was one
    # `PUT /admin/config/...` + a worker restart away from re-minting. Its replacement is
    # :mod:`km.claims.semantic_producer`, which is INERT until activation gates A1-A5 pass.
    #
    # What remains here is the OI-29 discoverability hook the design relies on: the count of
    # entity groups the semantic producer WOULD have looked at is persisted (audit ref
    # `semantic_disabled_groups`), so "this producer is dark" is readable from state, not
    # inferred from config. It is now counted over ALL multi-claim text groups rather than only
    # opposite-polarity ones, because the replacement rule has NO polarity condition (DoR §3.2
    # clause 5 — polarity keeps only the 1.1% of text claims that negate and discards the class
    # it hunts, and OI-109 showed opposite polarity minted from the IDENTICAL span).
    text_by_entity = _group_by([c for c in claims if c.value_type == "text"], lambda c: c.entity_id)
    semantic_disabled_groups = sum(1 for members in text_by_entity.values() if len(members) >= 2)
    if semantic_disabled_groups and not gate.active:
        log.warning(
            "contradict: semantic producer INACTIVE (%s) — %d entity group(s) with 2+ text "
            "claims were not evaluated for semantic contradictions (OI-113; see audit ref "
            "semantic_disabled_groups / semantic_gate)",
            gate.blocked_reason,
            semantic_disabled_groups,
        )

    return (
        tensions,
        groups_skipped,
        rationale_calls,
        semantic_disabled_groups,
        same_span_artifact_suppressed,
        same_span_artifact_samples,
    )


# ---------------------------------------------------------------------------
# DB reads (prepare) → prep
# ---------------------------------------------------------------------------


def _load_claims(
    conn: Connection,
    entity_ids: list[uuid.UUID],
    hold: ContradictionHold | None = None,
    statements: _Statements = _BASE_STATEMENTS,
) -> list[_Claim]:
    if not entity_ids:
        return []
    rows = (
        conn.execute(
            statements.candidates,
            {"eids": list(entity_ids), **_hold_params(conn, hold), **statements.params},
        )
        .mappings()
        .all()
    )
    return [
        _Claim(
            claim_id=r["claim_id"],
            entity_id=r["entity_id"],
            attribute_id=r["attribute_id"],
            value_type=r["value_type"],
            value_norm=r["value_norm"],
            modality=r["modality"],
            polarity=r["polarity"],
            scope=r["scope"] or {},
            cluster_id=r["cluster_id"],
            authority_tier=r["authority_tier"],
            asserted_at=r["asserted_at"],
            created_at=r["created_date"],
            quote=r["quote"],
            value_raw=r["value_raw"],
            doc_id=r["doc_id"],
            char_start=r["char_start"],
            char_end=r["char_end"],
            doc_title=r["doc_title"],
            tolerance=r["tolerance"] or {},
            chunk_id=r["chunk_id"],
            support=r["support"],
            language=r["language"],
        )
        for r in rows
    ]


def _producer_b(
    conn: Connection,
    *,
    doc_id: uuid.UUID,
    entity_counts: dict[str, int],
    existing_docver_keys: set[tuple[str, str, str, str, str]],
    hold: ContradictionHold | None = None,
    statements: _Statements = _BASE_STATEMENTS,
) -> list[_SupersessionCandidate]:
    """Producer (b): doc_version supersession items for (entity,attribute) pairs present in
    BOTH this doc and the doc it supersedes (pre-read deduped — review_items has no unique key).
    """
    meta = conn.execute(_DOC_META_SQL, {"doc": doc_id}).mappings().one_or_none()
    if meta is None or meta["supersedes"] is None:
        return []
    old_doc = meta["supersedes"]
    tier = meta["authority_tier"]
    doc_date = meta["doc_date"]
    held = {**_hold_params(conn, hold), **statements.params}
    new_pairs = {
        (r.entity_id, r.attribute_id)
        for r in conn.execute(statements.ea_pairs, {"doc": doc_id, **held})
    }
    old_pairs = {
        (r.entity_id, r.attribute_id)
        for r in conn.execute(statements.ea_pairs, {"doc": old_doc, **held})
    }
    out: list[_SupersessionCandidate] = []
    for ent, attr in sorted(new_pairs & old_pairs, key=lambda p: (str(p[0]), str(p[1]))):
        key = ("doc_version", str(ent), str(attr), str(doc_id), str(old_doc))
        if key in existing_docver_keys:
            continue
        ref = {
            "basis": "doc_version",
            "winner_claim_id": None,
            "loser_claim_id": None,
            "tension_id": None,
            "entity_id": str(ent),
            "attribute_id": str(attr),
            "new_doc_id": str(doc_id),
            "old_doc_id": str(old_doc),
        }
        imp = impact([authority_weight(tier)], entity_counts.get(str(ent), 0), doc_date)
        out.append(_SupersessionCandidate(ref=ref, impact=imp))
    return out


def _build_prep(
    conn: Connection,
    cfg: Config,
    llm: LLMClient,
    *,
    doc_id: uuid.UUID | None,
    entity_ids: list[uuid.UUID],
    pre_truncation_count: int | None = None,
    entity_set_truncated: bool | None = None,
    guard: CandidateRowGuard | None = None,
    release_read_txn: Callable[[], None] | None = None,
    heartbeat: Callable[[], None] | None = None,
    hold: ContradictionHold | None = None,
    statements: _Statements | None = None,
    bypass_cache: bool = False,
    continuation: tuple[uuid.UUID, str, dict] | None = None,
    left_base: list[uuid.UUID] | None = None,
    regen_ids: list[uuid.UUID] | None = None,
) -> ContradictPrep:
    calls: ModelCalls | None = None
    if bypass_cache or _conflict_acts_on(cfg):
        from km.graph.conflicts.calls import ModelCalls

        calls = ModelCalls(llm, bypass=bypass_cache)
        llm = cast("LLMClient", calls)
    eids_text = sorted(str(e) for e in entity_ids)
    if pre_truncation_count is None:
        pre_truncation_count = len(entity_ids)
    if entity_set_truncated is None:
        # Legacy/direct callers with no EntitySet: the pre-OI-111 derivation. Callers that DO
        # have one pass it, because the guard can shrink E without entity_set_limit having
        # bitten — and this key must keep meaning "the M31 bound truncated E".
        entity_set_truncated = pre_truncation_count > len(eids_text)
    if guard is None:
        guard = CandidateRowGuard()

    # OI-113 G2 + §4 part 3: fail loud on any retired-key state that could re-enable the excised
    # cosine producer, then read (never assume) the replacement producer's activation state.
    check_retired_keys(cfg)
    gate = semantic_gate_state(conn, cfg)

    if statements is None:
        statements = _statements(cfg, entity_ids, doc_id)
    claims = _load_claims(conn, entity_ids, hold, statements)

    counts: dict[str, int] = {}
    if entity_ids:
        for r in conn.execute(_ENTITY_COUNTS_SQL, {"eids": list(entity_ids)}):
            counts[str(r.entity_id)] = r.claim_count

    existing_tension_keys: set[tuple[str, str]] = set()
    existing_supersession_keys: set[tuple[str, str, str]] = set()
    existing_docver_keys: set[tuple[str, str, str, str, str]] = set()
    if eids_text:
        for r in conn.execute(_EXISTING_TENSION_KEYS_SQL, {"eids": eids_text}):
            existing_tension_keys.add((r.ttype, r.dedupe_key))
        for r in conn.execute(_OPEN_SUPERSESSIONS_SQL, {"eids_text": eids_text}):
            ref = r.ref
            existing_supersession_keys.add(
                (ref.get("basis"), ref.get("winner_claim_id"), ref.get("loser_claim_id"))
            )
            if ref.get("basis") == "doc_version":
                existing_docver_keys.add(
                    (
                        "doc_version",
                        str(ref.get("entity_id")),
                        str(ref.get("attribute_id")),
                        str(ref.get("new_doc_id")),
                        str(ref.get("old_doc_id")),
                    )
                )

    if _conflict_acts_on(cfg):
        prep = _build_plane_prep(
            conn,
            cfg,
            llm,
            claims=claims,
            entity_ids=entity_ids,
            counts=counts,
            existing_tension_keys=existing_tension_keys,
            gate=gate,
            guard=guard,
            entity_set_truncated=entity_set_truncated,
            pre_truncation_count=pre_truncation_count,
            release_read_txn=release_read_txn,
            heartbeat=heartbeat,
            hold=hold if hold is not None else contradiction_hold(conn),
            continuation=continuation,
            statements=statements,
            job_doc=doc_id,
        )
        prep.model_calls = calls
        prep.left_base = list(left_base or [])
        if regen_ids is not None:
            prep.regen_ids = sorted({str(e) for e in regen_ids} | set(prep.entity_ids))
        return prep

    # Session 47 (D-IMPL-205): every read above ran inside the transaction SQLAlchemy
    # autobegan on `conn`, and the LLM loop below takes 20–50 min on a large entity set.
    # Postgres' idle_in_transaction_session_timeout (10 min, deploy/postgres/km.conf)
    # then terminated the connection on the first read AFTER the loop (_producer_b's
    # _DOC_META_SQL) — `IdleInTransactionSessionTimeout`, 3/3 attempts on two corpus-A
    # documents (jobs 3794, 4814). The OWNER of the connection (ContradictHandler.prepare)
    # supplies the release; direct callers and test harnesses that hand in a connection
    # mid-transaction supply none, and their transaction is never touched.
    if release_read_txn is not None:
        release_read_txn()

    group_guards = GroupGuardReport()
    canon_report: Counter = Counter()
    (
        tensions,
        groups_skipped,
        rationale_calls,
        semantic_disabled_groups,
        same_span_artifact_suppressed,
        same_span_artifact_samples,
    ) = _evaluate(
        claims,
        cfg=cfg,
        llm=llm,
        entity_claim_counts=counts,
        existing_tension_keys=existing_tension_keys,
        existing_supersession_keys=existing_supersession_keys,
        gate=gate,
        heartbeat=heartbeat,
        group_report=group_guards,
        canon_report=canon_report,
    )

    supersessions: list[_SupersessionCandidate] = []
    if doc_id is not None:
        supersessions = _producer_b(
            conn,
            doc_id=doc_id,
            entity_counts=counts,
            existing_docver_keys=existing_docver_keys,
            hold=hold,
            statements=statements,
        )

    return ContradictPrep(
        entity_ids=eids_text,
        tensions=tensions,
        supersessions=supersessions,
        groups_skipped=groups_skipped,
        rationale_calls=rationale_calls,
        entity_set_truncated=entity_set_truncated,
        entity_count_pre_truncation=pre_truncation_count,
        semantic_disabled_groups=semantic_disabled_groups,
        semantic_gate=gate.audit_ref(),
        same_span_artifact_suppressed=same_span_artifact_suppressed,
        same_span_artifact_samples=same_span_artifact_samples,
        candidate_rows=guard.rows,
        candidate_rows_pre_guard=guard.rows_pre_guard,
        candidate_row_guard_shrunk=guard.shrunk,
        candidate_rows_over_cap=guard.over_cap,
        max_candidate_rows=guard.max_rows,
        group_guards=group_guards,
        value_canon=value_canon_ref(cfg, canon_report),
        model_calls=calls,
    )


def _build_plane_prep(  # noqa: PLR0913 - _build_prep's own readings, handed over
    conn: Connection,
    cfg: Config,
    llm: LLMClient,
    *,
    claims: list[_Claim],
    entity_ids: list[uuid.UUID],
    counts: dict[str, int],
    existing_tension_keys: set[tuple[str, str]],
    gate: SemanticGateState,
    guard: CandidateRowGuard,
    entity_set_truncated: bool,
    pre_truncation_count: int,
    release_read_txn: Callable[[], None] | None,
    heartbeat: Callable[[], None] | None,
    hold: ContradictionHold,
    continuation: tuple[uuid.UUID, str, dict] | None = None,
    statements: _Statements = _BASE_STATEMENTS,
    job_doc: uuid.UUID | None = None,
) -> ContradictPrep:
    """:func:`_build_prep`'s second half while the conflict plane's acts are on (K3 lane L5). Neither producer of
    supersession suggestions runs: M-4 and a person's own route replace them (DESIGN-KG 1.8.2). C-1 / C-2: the facts a
    rule leaves out are counted per subject, and a continuation job starts its subject at its cursor."""
    from km.graph.conflicts import coverage, detect

    run, guards, canon = detect.Run(), GroupGuardReport(), Counter()
    if continuation is not None:
        subject, generation, record = continuation
        cursor = detect.Cursor.of(record)
        if cursor is not None:
            run.cursors[subject] = cursor
            run.continuing[subject] = generation

    def _load_now(c: Connection, subjects: Sequence[uuid.UUID]) -> list[_Claim]:
        """F1 / C-4: the subjects' compared facts as they stand at the commit, by this job's own statements."""
        return _load_claims(c, list(subjects), contradiction_hold(c), statements)

    run.load = _load_now
    not_checked = coverage.not_checked(conn, entity_ids, claims, hold)
    tensions, calls = detect.evaluate(
        conn,
        claims,
        cfg=cfg,
        llm=llm,
        entity_ids=entity_ids,
        entity_claim_counts=counts,
        existing_tension_keys=existing_tension_keys,
        run=run,
        group_report=guards,
        canon_report=canon,
        release_read_txn=release_read_txn,
        heartbeat=heartbeat,
        job_doc=job_doc,
    )
    by_entity = _group_by([c for c in claims if c.value_type == "text"], lambda c: c.entity_id)
    return ContradictPrep(
        entity_ids=sorted(str(e) for e in entity_ids),
        tensions=tensions,
        supersessions=[],
        groups_skipped=run.counts["groups_skipped"],
        rationale_calls=calls,
        entity_set_truncated=entity_set_truncated,
        entity_count_pre_truncation=pre_truncation_count,
        semantic_disabled_groups=sum(1 for ms in by_entity.values() if len(ms) >= 2),
        semantic_gate=gate.audit_ref(),
        same_span_artifact_suppressed=run.counts["guard.same_span"],
        candidate_rows=guard.rows,
        candidate_rows_pre_guard=guard.rows_pre_guard,
        candidate_row_guard_shrunk=guard.shrunk,
        candidate_rows_over_cap=guard.over_cap,
        max_candidate_rows=guard.max_rows,
        group_guards=guards,
        value_canon=value_canon_ref(cfg, canon),
        conflict_run=run,
        coverage_facts=coverage.subjects_of(claims),
        not_checked=not_checked,
    )


# ---------------------------------------------------------------------------
# DB writes (commit)
# ---------------------------------------------------------------------------


def _audit(conn: Connection, actor: str, action: str, ref: dict) -> None:
    conn.execute(
        _AUDIT_SQL,
        {"actor": actor, "action": action, "ref": json.dumps(ref, default=str)},
    )


def _apply(conn: Connection, cfg: Config, prep: ContradictPrep, *, actor: str) -> ContradictStats:
    stats = ContradictStats(entity_count=len(prep.entity_ids))
    stats.groups_skipped = prep.groups_skipped
    stats.rationale_calls = prep.rationale_calls
    stats.entity_set_truncated = prep.entity_set_truncated
    stats.entity_count_pre_truncation = prep.entity_count_pre_truncation
    stats.semantic_disabled_groups = prep.semantic_disabled_groups
    stats.semantic_gate = prep.semantic_gate
    stats.same_span_artifact_suppressed = prep.same_span_artifact_suppressed
    stats.candidate_rows = prep.candidate_rows
    stats.candidate_rows_pre_guard = prep.candidate_rows_pre_guard
    stats.candidate_row_guard_shrunk = prep.candidate_row_guard_shrunk
    stats.candidate_rows_over_cap = prep.candidate_rows_over_cap
    stats.max_candidate_rows = prep.max_candidate_rows
    stats.group_guards = prep.group_guards
    stats.value_canon = prep.value_canon

    # OI-29 discoverability: both silent-degradation shapes (E truncation, per-group skip)
    # surface at WARNING at stage level AND land in the audit ref below — persisted state,
    # not just logs. (_expand_and_bound / _evaluate already log the fine-grained warnings.)
    if stats.groups_skipped:
        log.warning(
            "contradict: %d (entity, attribute) group(s) skipped over max_group_claims "
            "— tensions within them were NOT evaluated (see audit ref groups_skipped)",
            stats.groups_skipped,
        )
    # OI-109 discoverability: same-span artifact suppression is a fail-safe degradation — it
    # MUST be visible from persisted state (stage WARNING + audit ref count + bounded samples).
    if stats.same_span_artifact_suppressed:
        log.warning(
            "contradict: %d same-span extraction artifact pole pair(s) suppressed (OI-109) "
            "— see audit ref same_span_artifact_suppressed/same_span_artifact_samples",
            stats.same_span_artifact_suppressed,
        )
    # OI-111 discoverability: the candidate-row guard's shrink is a fail-safe degradation
    # (fewer 1-hop entities examined); over_cap is worse still — the transient stayed
    # unbounded. Both must surface at stage level AND in the audit ref below.
    if stats.candidate_row_guard_shrunk:
        log.warning(
            "contradict: candidate-row guard shrank the 1-hop entity budget "
            "(%d -> %d candidate rows) — 1-hop contradictions outside the surviving budget "
            "were NOT evaluated (see audit ref candidate_row_guard_shrunk)",
            stats.candidate_rows_pre_guard,
            stats.candidate_rows,
        )
    if stats.candidate_rows_over_cap:
        log.error(
            "contradict: candidate_rows_over_cap — %d candidate claim rows for the BASE "
            "entity set alone; the guard cannot shrink below base, so this run loaded an "
            "unbounded transient (see audit ref candidate_rows_over_cap)",
            stats.candidate_rows,
        )
    # OI-332 discoverability. All three guards are fail-safe degradations of the SAME shape as
    # OI-109's: work that was not done. Stage WARNING + audit ref below; the pair cap also
    # writes a ledger row (it is the only one of the three that can silently lose a genuine
    # cross-document tension, so it is the one that must be alertable).
    gg = stats.group_guards
    if gg.same_doc_scope_mismatch_suppressed:
        log.warning(
            "contradict: %d same-document scope_mismatch pole pair(s) suppressed (OI-332) "
            "— see audit ref same_doc_scope_mismatch_suppressed/_samples",
            gg.same_doc_scope_mismatch_suppressed,
        )
    if gg.rationale_calls_capped:
        log.warning(
            "contradict: %d new tension(s) minted WITHOUT a km-generate rationale — the "
            "per-group cap max_group_rationales=%d bit (OI-332; display-only, see audit ref "
            "rationale_calls_capped)",
            gg.rationale_calls_capped,
            gg.max_group_rationales,
        )
    if gg.pairs_capped:
        log.warning(
            "contradict: %d surviving pole pair(s) across %d (entity, attribute) group(s) were "
            "NOT minted — the pair cap max_group_pairs=%d bit (OI-332, see audit ref "
            "pairs_capped)",
            gg.pairs_capped,
            gg.pair_capped_groups,
            gg.max_group_pairs,
        )
        from km.common.degradations import record as _degradations

        # conn= mode: the question is "did this degradation take EFFECT?", and a contradict
        # stage that rolls back capped nothing (the figures.record_drops precedent).
        _degradations.record(
            "claims.contradict_pair_cap",
            severity="warn",
            detail={
                "pairs_capped": gg.pairs_capped,
                "groups": gg.pair_capped_groups,
                "max_group_pairs": gg.max_group_pairs,
            },
            conn=conn,
        )

    # M31 / Global constraint 8: lock every entity in E, sorted text order, before writes.
    for e in prep.entity_ids:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:e))"), {"e": e})

    plane = None
    raised_by_subject: dict[uuid.UUID, set[uuid.UUID]] = {}
    skip: set[uuid.UUID] = set()
    moved: set[uuid.UUID] = set()
    if prep.conflict_run is not None:
        from km.graph.conflicts import coverage
        from km.graph.conflicts.detect import Commit

        stale = coverage.before_commit(conn, prep.conflict_run)
        plane = Commit(
            conn,
            prep.conflict_run,
            entity_ids=[uuid.UUID(e) for e in prep.entity_ids],
            pairs=[(c.ttype, c.dedupe_key, c.pole_claims) for c in prep.tensions],
            cfg=cfg,
        )
        # F1 / C-4: a subject whose generation moved since prepare, or whose continuation was overtaken, gets nothing
        # written and nothing retired in this commit; a moved one is queued again
        moved = plane.moved()
        skip = moved | stale
        prep.conflict_run.complete -= skip

    for cand in prep.tensions:
        if skip and any(uuid.UUID(str(e)) in skip for e in cand.entity_ids):
            continue
        if plane is not None and plane.passes_over(cand):
            continue  # a person has decided these two statements: no row beside his
        row = conn.execute(
            _UPSERT_TENSION_SQL,
            {
                "t": cand.ttype,
                "k": cand.dedupe_key,
                "eids": cand.entity_ids,
                "poles": cand.pole_claims,
                "rat": cand.rationale,
                "imp": cand.impact,
            },
        ).one()
        if row.inserted:
            stats.tensions_inserted += 1
        else:
            stats.tensions_updated += 1
        stats.by_type[cand.ttype] = stats.by_type.get(cand.ttype, 0) + 1
        if plane is not None:
            plane.settle(row.tension_id, cand.judgement)
            for e in cand.entity_ids:
                raised_by_subject.setdefault(uuid.UUID(str(e)), set()).add(row.tension_id)
        if cand.supersession is not None:
            ref = dict(cand.supersession)
            ref["tension_id"] = str(row.tension_id)
            conn.execute(
                _INSERT_REVIEW_SQL,
                {
                    "kind": "supersession",
                    "ref": json.dumps(ref, default=str),
                    "impact": cand.impact,
                },
            )
            stats.supersession_items += 1

    for sc in prep.supersessions:
        conn.execute(
            _INSERT_REVIEW_SQL,
            {"kind": "supersession", "ref": json.dumps(sc.ref, default=str), "impact": sc.impact},
        )
        stats.supersession_items += 1

    if plane is not None and prep.conflict_run is not None:
        plane.cover(
            subjects=[uuid.UUID(e) for e in prep.entity_ids],
            raised_by_subject=raised_by_subject,
            facts=prep.coverage_facts,
            not_checked=prep.not_checked,
            left_base=prep.left_base,
            skip=skip,
            moved=moved,
        )
    plane_ref: dict[str, Any] = {} if plane is None else {"conflict_plane": plane.finish()}
    if prep.model_calls is not None:
        plane_ref["model_calls"] = prep.model_calls.record()

    _audit(
        conn,
        actor,
        "contradict.run",
        {
            **plane_ref,
            "entity_count": stats.entity_count,
            "tensions_inserted": stats.tensions_inserted,
            "tensions_updated": stats.tensions_updated,
            "supersession_items": stats.supersession_items,
            "groups_skipped": stats.groups_skipped,
            "entity_set_truncated": stats.entity_set_truncated,
            "entity_count_pre_truncation": stats.entity_count_pre_truncation,
            "semantic_disabled_groups": stats.semantic_disabled_groups,
            "semantic_gate": stats.semantic_gate,
            "same_span_artifact_suppressed": stats.same_span_artifact_suppressed,
            "same_span_artifact_samples": prep.same_span_artifact_samples,
            # OI-111 fix 3 — separate keys; entity_set_* above keep their M31 meaning.
            "candidate_rows": stats.candidate_rows,
            "candidate_rows_pre_guard": stats.candidate_rows_pre_guard,
            "candidate_row_guard_shrunk": stats.candidate_row_guard_shrunk,
            "candidate_rows_over_cap": stats.candidate_rows_over_cap,
            "max_candidate_rows": stats.max_candidate_rows,
            # OI-487 lane Q2 — levers in force + the abstains/dissolves they produced.
            "value_canon": stats.value_canon,
            # OI-332 — the three per-group guards; separate keys from every counter above.
            "same_doc_scope_mismatch_suppressed": gg.same_doc_scope_mismatch_suppressed,
            "same_doc_scope_mismatch_samples": gg.same_doc_scope_mismatch_samples,
            # OI-487 lane R R.3 (b) — the same-document scope-subset rule (lever state + counts, always present).
            "same_doc_scope_subset": {
                "enabled": same_doc_scope_subset_enabled(cfg),
                "would_suppress": gg.same_doc_scope_subset_would_suppress,
                "suppressed": gg.same_doc_scope_subset_suppressed,
                "samples": gg.same_doc_scope_subset_samples,
            },
            "pairs_capped": gg.pairs_capped,
            "pair_capped_groups": gg.pair_capped_groups,
            "max_group_pairs": gg.max_group_pairs,
            "rationale_calls_capped": gg.rationale_calls_capped,
            "max_group_rationales": gg.max_group_rationales,
            # C3(b) — the width the calls ran at and the fan-out's observed in-flight peak.
            "rationale_width": gg.rationale_width,
            "rationale_max_in_flight": gg.rationale_max_in_flight,
            "by_type": stats.by_type,
        },
    )

    # Trigger page regen for the batch's entity set E (Wave 5 Task 8): this ADDS enqueues
    # after the existing tension/supersession writes and never alters contradict's semantics.
    # An entity job per entity in E plus a topic job per concept (reference-plane) entity —
    # topic pages must run live (BLOCKER 3). claim_set_hash makes unchanged pages skip (M31).
    from km.synth.regen_pages import enqueue_regen_pages

    enqueue_regen_pages(conn, prep.regen_ids if prep.regen_ids is not None else prep.entity_ids)

    return stats


# ---------------------------------------------------------------------------
# public engine entry + stage handler
# ---------------------------------------------------------------------------


def run_contradictions(
    conn: Connection,
    cfg: Config,
    llm: LLMClient,
    *,
    doc_id: uuid.UUID | None,
    entity_ids: list[uuid.UUID],
    bypass_cache: bool = False,
) -> ContradictStats:
    """Read → evaluate (LLM) → write, on a single connection/transaction.

    ``bypass_cache`` (K3 lane L5; EVAL.18): every model call of this run bypasses the gateway's response cache, and its
    ``contradict.run`` record says so (``model_calls``). A queued job asks for the same with ``"no_cache": true`` in its
    payload. Default off: every request is what it was.

    The stage handler splits this across prepare/commit to honor the orchestrator's
    "no writes in prepare" guarantee; direct callers (tests, requeue paths) get the whole
    engine in one call. ``entity_ids`` are the resolve+relate touched entities (payload); they
    are expanded one hop over relations here. An empty set falls back to ``entity_set_E``.

    R-133-10: this direct engine entry is NOT lever-gated on purpose — it has no production caller
    (tests and offline instruments on clones only; the producer redesign of Wave 10 measures the engine
    through it). The production paths are gated at ``enqueue`` (no contradict job is created) and at
    :class:`ContradictHandler` (a queued job no-ops).
    """
    if entity_ids:
        es = _expand_and_bound(conn, list(entity_ids), cfg, job_doc=doc_id)
    elif doc_id is not None:
        base = [row.e for row in conn.execute(_BASE_ENTITIES_SQL, {"doc": doc_id})]
        es = _expand_and_bound(conn, base, cfg, job_doc=doc_id)
    else:
        es = EntitySet(entity_ids=[], pre_truncation_count=0, truncated=False)
    prep = _build_prep(
        conn,
        cfg,
        llm,
        doc_id=doc_id,
        entity_ids=es.entity_ids,
        pre_truncation_count=es.pre_truncation_count,
        entity_set_truncated=es.truncated,
        guard=es.guard,
        hold=es.hold,
        statements=es.statements,
        bypass_cache=bypass_cache,
        left_base=es.left_base,
        regen_ids=es.regen_ids,
    )
    return _apply(conn, cfg, prep, actor="contradict")


@dataclass(frozen=True)
class ProducerOffNoop:
    """R-133-10: what ``ContradictHandler.prepare`` returns while ``[contradiction] producer_enabled``
    is false — no DB read, no model call. ``commit`` turns it into ONE audit row and a done job with
    reason_code :data:`PRODUCER_OFF_REASON`: no tension write and no model call; its only other write
    is the page-regen enqueue of the payload's ``entity_ids`` (OI-1138 F-2, :func:`_producer_off_noop`)."""

    entity_count: int
    #: why: :data:`PRODUCER_OFF_REASON`, or ``tension_levers.PERSONAL_REASON`` off the corpus plane (C-0)
    reason: str = "producer_disabled"


#: The job reason_code of a contradict job completed as a no-op while the producer is off.
PRODUCER_OFF_REASON = "producer_disabled"


@dataclass(frozen=True)
class ContinuationStale:
    """F4 (DESIGN-CONTRADICT-RETURN r1.2 C-2; P1a review): a continuation job whose subject's coverage row no longer names
    it (another generation or cursor, or no partial row): ``commit`` writes ONE audit row and nothing else. No claim was
    read, no model asked."""

    rerun: object = None


CONTINUATION_STALE_REASON = "continuation_stale"
CONTINUATION_STALE_ACTION = "contradict.continuation_stale"


def _payload_entity_ids(payload: dict) -> list[str]:
    """The payload's ``entity_ids`` that parse as UUIDs, as text. Anything else is skipped, so a malformed
    payload can never turn the drain-safe no-op into a failing job (the ``uuid[]`` cast of the regen enqueue)."""
    raw = payload.get("entity_ids")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for e in raw:
        try:
            out.append(str(uuid.UUID(str(e))))
        except ValueError:
            continue
    return out


def _producer_off_noop(conn: Connection, job: Job, noop: ProducerOffNoop) -> StageResult:
    # OI-1138 F-2 (lane s147-pagefresh2): the producer-flip race. An act made while its process read the producer ON
    # queued this job INSTEAD of its own page regen (merge, attribute merge / unmerge, relate, the unmerge neighbours
    # (lane s147-relfresh R-2) and the five R-3 sites: advisory_sweep, ocr_confidence._cascade, figure_text,
    # judge_rescue and the supersession accept: their producer-off regen runs only when the act itself reads OFF); the job is drained after a flip to OFF, so ``_apply`` and its regen never
    # run. Queue the page regen of the payload's entities here. No lever read (this commit is reached only after
    # ``prepare`` read OFF; ``prepare`` itself stays read-free); the enqueue reads only km.entities (the concept
    # check) and km.jobs (the coalesce), never the claim store, and a doc-only payload queues nothing. Producer ON
    # never reaches this function. Sequence nonce; coalesced against a regen already queued for the same target.
    from km.synth.regen_pages import enqueue_regen_pages

    regen_jobs = enqueue_regen_pages(conn, _payload_entity_ids(job.payload))
    personal = noop.reason == tension_levers.PERSONAL_REASON
    _audit(
        conn,
        "contradict",
        tension_levers.NOOP_ACTION,
        {
            "job_id": job.job_id,
            "doc_id": str(job.doc_id) if job.doc_id is not None else None,
            "entity_count": noop.entity_count,
            "rerun": job.payload.get("rerun"),
            "reason": noop.reason,
            "lever": "plane"
            if personal
            else f"[{tension_levers.SECTION}].{tension_levers.PRODUCER_KEY}",
            "ruling": tension_levers.PERSONAL_RULING if personal else "R-133-10",
            "regen_jobs": regen_jobs,
        },
    )
    return StageResult(reason_code=noop.reason)


@register("contradict")
class ContradictHandler:
    """Two-phase contradict stage (Wave 4 Task 9)."""

    def prepare(
        self, job: Job, ctx: StageContext
    ) -> ContradictPrep | ProducerOffNoop | ContinuationStale:
        refused = tension_levers.refusal(ctx.config)
        if refused is not None:
            # R-133-10: an already-queued job completes as an audited no-op — the queue stays
            # drainable, and nothing is read, judged by a model or written as a tension. C-0 (R-147-287):
            # the same on a personal store, whatever the producer lever says.
            eids = job.payload.get("entity_ids")
            return ProducerOffNoop(
                entity_count=len(eids) if isinstance(eids, list) else 0, reason=refused
            )
        from km.common.db import get_engine  # short read connection (prepare phase)

        with get_engine().connect() as conn:
            # D-IMPL-205: a pooled connection arrives with NO transaction open — that is
            # how we know it is ours to end before the LLM loop. A connection handed in
            # mid-transaction (a caller's, a test fixture's) is never ended here.
            # OI-240: `ctx.heartbeat` runs on make_heartbeat's own separate engine.begin(),
            # never on this read connection — this prepare now holds `conn` (checked out,
            # transaction released) WHILE beating, i.e. 2 concurrent checkouts, the same
            # shape as resolve._prepare (km/common/db.py's 2-connection proof).
            owned_txn = not conn.in_transaction()

            def _release_read_txn() -> None:
                if owned_txn and conn.in_transaction():
                    conn.rollback()  # read-only so far; _producer_b autobegins afresh

            es = self._resolve_entity_set(conn, job, ctx.config)
            if es.stale_continuation:
                return ContinuationStale(job.payload.get("rerun"))
            return _build_prep(
                conn,
                ctx.config,
                ctx.llm,
                doc_id=job.doc_id,
                entity_ids=es.entity_ids,
                pre_truncation_count=es.pre_truncation_count,
                entity_set_truncated=es.truncated,
                guard=es.guard,
                release_read_txn=_release_read_txn,
                heartbeat=ctx.heartbeat,
                hold=es.hold,
                statements=es.statements,
                bypass_cache=job.payload.get("no_cache") is True,
                continuation=es.continuation,
                left_base=es.left_base,
                regen_ids=es.regen_ids,
            )

    def commit(
        self,
        conn: Connection,
        job: Job,
        ctx: StageContext,
        prep: ContradictPrep | ProducerOffNoop | ContinuationStale,
    ) -> StageResult:
        if isinstance(prep, ProducerOffNoop):
            return _producer_off_noop(conn, job, prep)
        if isinstance(prep, ContinuationStale):
            _audit(
                conn,
                "contradict",
                CONTINUATION_STALE_ACTION,
                {"job_id": job.job_id, "rerun": prep.rerun, "reason": CONTINUATION_STALE_REASON},
            )
            return StageResult(reason_code=CONTINUATION_STALE_REASON)
        _apply(conn, ctx.config, prep, actor="contradict")
        # No next job — `cluster` is a repair-only pass, never chained (Task 9).
        return StageResult()

    @staticmethod
    def _resolve_entity_set(conn: Connection, job: Job, cfg=None) -> EntitySet:
        """Bounded E + its M31/guard trace — see _expand_and_bound."""
        payload_eids = job.payload.get("entity_ids")
        if _conflict_acts_on(cfg):
            from km.graph.conflicts.coverage import continuing

            cont = continuing(job.payload)
            if cont is not None:
                from km.graph.conflicts.coverage import current

                if not current(conn, cont):
                    # F4: the row no longer names this continuation (a newer pass of the subject took it over, or the
                    # subject is complete): an audited no-op, before any claim is read
                    return EntitySet(
                        entity_ids=[],
                        pre_truncation_count=0,
                        truncated=False,
                        continuation=cont,
                        stale_continuation=True,
                    )
                # C-2: a continuation compares its subject alone, from its cursor (no 1-hop: pairs form inside one subject)
                hold = contradiction_hold(conn)
                statements = _statements(cfg, [cont[0]], None)
                eids, guard = _candidate_row_guard(conn, [cont[0]], [], cfg, hold, statements)
                return EntitySet(
                    entity_ids=eids,
                    pre_truncation_count=1,
                    truncated=False,
                    guard=guard,
                    hold=hold,
                    statements=statements,
                    continuation=cont,
                )
        if payload_eids:
            base = [uuid.UUID(str(e)) for e in payload_eids]
            es = _expand_and_bound(conn, base, cfg, job_doc=job.doc_id)
            if es.regen_ids is not None and "sweep" in job.payload:
                # a sweep job (km.graph.conflicts.sweep) regenerates its own subjects' pages only: a back-check over the
                # store would otherwise queue the 1-hop of every subject again
                es.regen_ids = list(es.entity_ids)
            return es
        if job.doc_id is not None:
            base = [row.e for row in conn.execute(_BASE_ENTITIES_SQL, {"doc": job.doc_id})]
            return _expand_and_bound(conn, base, cfg, job_doc=job.doc_id)
        return EntitySet(entity_ids=[], pre_truncation_count=0, truncated=False)
