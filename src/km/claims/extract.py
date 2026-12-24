"""Extract stage — batch → validate → repair-once → offset-recover → ground → stage.

Wave 4 Task 6 (docs/plans/wave-4-claim-layer.md "### Task 6"). Replaces the
Phase-B bootstrap stub.

`prepare()` does ALL model work (Global constraint 6): it loads the doc's
eligible chunks, resolves KNOWN_ATTRIBUTES / KNOWN_CONCEPTS, runs the extractor
in token-budgeted batches through `km.common.llm` on the config-resolved extraction
endpoint (default `km-extract-1`; see `_ext_cfg`), validates the
pinned envelope (repair-once on a schema error), then for every staged claim
performs **deterministic offset recovery** (Rev 2.1 / T1-DA-2 — the live model
emits verbatim quotes but unreliable char offsets) BEFORE the deterministic
grounding gate (Global constraint 3 / invariant 1: `canon[start:end] == quote`
EXACTLY). `commit()` upserts `km.chunk_extractions`, runs Gate C (M34) inline,
and either quarantines the doc or enqueues `resolve`.

`extract_chunks(...)` is the reusable core (Fixed interfaces): the stage handler
AND Task 14's live extraction adapter both call it — measured == deployed.

Reference-plane convention (pinned): a doc whose `source_type` is in
`extraction.reference_plane_source_types` is extracted in selective mode. The
stage signals this to `extract_chunks` by passing `known_concepts` as a *list*
(possibly empty, on a cold registry) — non-reference docs pass ``None``. So
``reference_plane = known_concepts is not None`` throughout, and
``born_advisory`` (§5.1) is set only for reference-plane principle/finding claims.
R-147-54 (owner; controller D-1853): under a claims prompt of ``unit_extract.NO_REFERENCE_PLANE`` (xp2d: no
reference-plane rule, no KNOWN_CONCEPTS line) NO document is reference-plane for extraction: the loader loads no
list, ``prepare_extract`` hands none to a pass and ``extract_chunks`` refuses one, so no request carries the block and
no claim is ``born_advisory``.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import hashlib
import importlib
import inspect
import json
import logging
import math
import os
import re
import statistics
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal, Protocol, overload

from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection

from km.claims import output_budget, support_folds, unit_extract
from km.claims import overlap_admit as overlap_admit_mod
from km.claims import relation_check as relation_check_mod
from km.claims import support as support_mod
from km.claims.claimcapture import ClaimCaptureSink, claim_record, write_capture
from km.claims.compare import normalize_scope_keys
from km.claims.figure_text import figure_text_spans, span_in_figure_text
from km.claims.grounding import ground_claim, owned_by_previous, to_canonical_span
from km.claims.identity import canonical_scope, claim_id, recompute_value
from km.claims.prompt import (
    EXTRACTOR_VERSION,
    ExtractorOutputError,
    load_extractor_output_schema,
    render_extractor_call,
    salvage_truncated_envelope,
    validate_extractor_output,
)
from km.claims.types import PassRecord, StagedClaim, StagedEntity, StagedRelation
from km.common import call_journal as _call_journal
from km.common import fa_fold, gateway_ledger
from km.common.deadline import DEFAULT_GATEWAY_TIMEOUT_S
from km.common.degradations.record import record as record_degradation
from km.common.lang import SCRIPT_RANGES
from km.common.lang import first_class as cfg_first_class
from km.common.llm import context_overflow_prompt_tokens, thinking_kwargs

# OI-93: the whole context-overflow matcher lives in llm.py (ONE phrase list, one
# 400-wrapper); this module keeps only its historical private name as an alias.
from km.common.llm import is_context_overflow_400 as _is_context_overflow_400
from km.common.spanmap import canon_paths, read_canon_file
from km.common.tablegroups import RowGroupInput, plan_row_groups
from km.decide import hooks as _decide_hooks
from km.ingest.formula_density import COUNTER_KEY as FORMULA_COUNTER_KEY
from km.ingest.formula_density import formula_line_share
from km.ingest.gates import GateOutcome, _contiguous_ranges
from km.ingest.quarantine import apply_quarantine, mark_region_degraded
from km.ingest.typography import CONTROL_TO_SPACE as _C0_TO_SPACE
from km.orchestrator.core import Job, NextJob, StageContext, StageResult
from km.orchestrator.registry import register

logger = logging.getLogger(__name__)

#: Chunk kinds eligible for claim extraction (FR-I6). Visual captions are a
#: derived, non-verbatim span whose grounding gate is unsatisfiable — excluded
#: (plan Scope boundary; addendum at close-out).
ELIGIBLE_KINDS = ("text", "table")

#: source_types skipped wholesale (FR-I9/I10): code + spreadsheets are not
#: claim-extracted in Wave 4.
INELIGIBLE_SOURCE_TYPES = ("code", "spreadsheet")

#: doc statuses eligible for extraction (retrieval-eligible: degraded claims are
#: born advisory downstream via force_accept, not filtered here).
ELIGIBLE_DOC_STATUSES = ("active", "degraded")

#: OI-102 dispatcher cut-over: the FIXED within-document batch fan-out width. It is not a
#: config key and not a live sample by design — the km-dispatch proxy owns admission now
#: (design Rev 4 §0a), so a second, client-side ceiling could only ever narrow the offer and
#: re-create the walk-tail pathology the budget caused (a doc that sampled K=1 while another
#: job existed stayed serial for hours after that job finished). 16 is the aggregate the
#: extract pool was sized for; the proxy queues whatever the engines cannot take.
EXTRACT_FANOUT_K = 16

#: OI-603 lane L2 (PLAN-r5 Q14): ``[extraction].support_validator`` — "v1" today's quote locator
#: (code default, byte for byte), "shadow" v1 decides and the v2 verdict is recorded beside it in
#: the claim capture (claimcapture.v2), "v2" the deterministic support verdict decides
#: (km.claims.support; SUPPORTED stored, PARTIAL stored ADVISORY 'support_partial' per R-131-12,
#: UNSUPPORTED and NO_READING dropped per claim with the reason recorded).
SUPPORT_VALIDATOR_MODES: tuple[str, ...] = ("v1", "shadow", "v2")
#: ``[extraction].support_judge`` — the residual judge (lane L4, PLAN-r5 S9 / Q8); code default "off".
SUPPORT_JUDGE_MODES: tuple[str, ...] = ("off", "report", "accept")
#: The module the judge lever lazily imports (lane L4 owns it; this module never edits it).
SUPPORT_JUDGE_MODULE = "km.claims.support_judge"
#: The staged-claim / payload key carrying the v2 support record (absent under v1 — the v1 payload
#: shape is unchanged) and the km.claims.support column it is written to.
SUPPORT_RECORD_KEY = "support"
#: Flat per-pass counter prefixes under v2 (absent under v1): the support_tier histogram that
#: replaces offsets_recovered* (Q10; those keys stay, written 0, for one release) and the
#: dropped-by-reason count (UNSUPPORTED + NO_READING reasons).
SUPPORT_TIER_PREFIX = "support_tier."
SUPPORT_DROP_PREFIX = "support_drop."
#: OI-603 lane L4: the residual judge's per-pass counters (present ONLY when support_judge != "off"):
#: calls, judged, answer.<verdict>, no_answer.<cause>, postcheck.<cause>, refused.<cause>, would_act, acted.
SUPPORT_JUDGE_PREFIX = "support_judge."
#: v2.10 (OI-1231, F5): where a kept claim's anchor and verdict come from (:func:`support_anchor_keys`).
SUPPORT_ANCHOR_PREFIX = "support_anchor."
#: W1-7 / OI-1132 (owner R-147-149): ``[extraction].fa_script_boundary`` (DESIGN-W17-SAFE-r1 S7: no value confirms).
FA_SCRIPT_BOUNDARY_KEY = "fa_script_boundary"
FA_SCRIPT_BOUNDARY_MODES: tuple[str, ...] = ("off", "advisory")
#: The safe form's per-pass counters, SEEDED (0) only while the lever is "advisory" under v2, so a document's
#: extract_grounding tells "on, nothing recovered" from "off" (no key): ``recovered`` (kept, stored PARTIAL),
#: ``overlap_dropped`` (recovered, then dropped by the #11 overlap rule), ``judge_no`` (S5: the second reading fits but
#: the judge answered UNSUPPORTED on today's question, so the drop stands).
SUPPORT_BOUNDARY_PREFIX = "support_boundary."
SUPPORT_BOUNDARY_COUNTERS: tuple[str, ...] = ("recovered", "overlap_dropped", "judge_no")
#: support-v2.15 (OI-1255 / OI-1291 (b), owner R-147-325): ``[extraction].unworded_denials``, what becomes of a denying fact
#: refused ONLY because its text holds no word like "not" (:func:`_support_decide_denial`). "off": refused, as before.
#: "mixed" / "all": kept as UNCONFIRMED. Where its value stands on the text, "mixed" asks the residual judge and only its
#: NO drops the fact (a partial answer or none keeps it); "all" does not ask, so a statement the model turned round is
#: kept too (code cannot tell). Where the value is not there word for word both ask, and only a YES keeps the fact.
UNWORDED_DENIALS_KEY = "unworded_denials"
UNWORDED_DENIALS_MODES: tuple[str, ...] = ("off", "mixed", "all")
#: Its counters, per DOCUMENT and only while the lever acts (zeros included): ``recovered`` (denials stored) and
#: ``already_told`` (:func:`_drop_told_denials`).
SUPPORT_DENIAL_PREFIX = "support_denial."
#: The verdicts that store a claim, as a support record spells them.
_STORED_VERDICTS = frozenset({str(support_mod.Verdict.SUPPORTED), str(support_mod.Verdict.PARTIAL)})
#: The STAGE_API the wiring below implements (km.claims.support_judge.STAGE_API must equal it).
SUPPORT_JUDGE_STAGE_API = 1

#: Per-THREAD count of truncated generations (``_generate_batch``'s two truncation returns).
#: ``truncation_failures`` cannot say which TOP-LEVEL batch truncated: the bisect branch rolls
#: it back (B1) and the fan-out merges per-batch dicts. A top-level batch's whole subtree runs on
#: one thread (the serial loop, or one ``run_fanout`` worker), so the delta of this counter across
#: one ``_extract_batch_bisecting`` call is exactly "did this batch truncate anywhere". It never
#: reaches a counter dict, so the per-pass counter shape is unchanged.
_TRUNC_EVENTS = threading.local()


def _trunc_events() -> int:
    return int(getattr(_TRUNC_EVENTS, "n", 0))


def _note_trunc_event() -> None:
    _TRUNC_EVENTS.n = _trunc_events() + 1


#: OI-487 W12 (session 108, lane D): the claim-STAGING revision — a traceability marker, NOT the
#: extractor version. The W12 fix changed what staging admits (an out-of-bounds offset on a verbatim
#: quote now reaches the recovery ladder) without touching the prompt bytes, and the controller
#: ruled NO ``EXTRACTOR_VERSION`` bump in Wave 8 (that key is the R-3 spot-check staleness key; a
#: bump would stale the session-103 zh row while G.8 is held). So every extracted document records
#: this revision in ``documents.meta.extract_staging`` (see ``_write_extract_staging_marker``) and
#: every km-eval report header carries it — that is how a pre-fix and a post-fix run are told apart.
#: Bump it whenever ``_stage_claim``'s admission rule changes.
#: NOT bumped for OI-1250 F-A (REVIEW-OI1250-FA-code m-9 (c)): ``[extraction].overlap_admit`` adds a lever-gated
#: DOCUMENT-level admission after all passes and leaves ``_stage_claim``'s rule as it was (it still drops); lever off,
#: staging is byte-identical. A lever-on run is traced by ``documents.meta.extract_overlap_admit`` (written on every
#: lever-on run), never by this revision, so a km-eval report header, which carries only this revision, does not show
#: whether the lever was on.
STAGING_REV = "staging-oob-1"

#: OI-1250 F-A: the chunk-dict key of a PARTIAL run's chunk naming its DOCUMENT predecessor text chunk
#: (``{"end": int | None, "chunk_id": str | None}``; :func:`load_extract_doc`, lever on only).
_DOC_PREV_KEY = "doc_prev"

#: modalities that make a reference-plane claim born-advisory (§5.1).
_ADVISORY_MODALITIES = frozenset({"principle", "finding"})


class ExtractorLLM(Protocol):
    """The ONE model method extraction calls — structurally, not by import.

    Satisfied by :class:`km.common.llm.LLMClient` (what ``StageContext.llm`` carries) and by
    the duck-typed fakes the unit tests and the live eval adapter inject. Declared here rather
    than importing ``LLMClient`` so the injection seam stays structural; the signature mirrors
    ``LLMClient.generate_verbose`` exactly, returning ``(text, finish_reason, stop_reason)``.
    """

    def generate_verbose(
        self,
        messages: list[dict],
        *,
        model: str = ...,
        max_tokens: int = ...,
        temperature: float = ...,
        extra_body: dict | None = ...,
        read_timeout_s: float | None = ...,
        max_retry_tokens: int | None = ...,
    ) -> tuple[str, str | None, str | None]: ...


# ---------------------------------------------------------------------------
# config access
# ---------------------------------------------------------------------------

_EXT_DEFAULTS: dict = {
    # v1→v1.3 (s30); →v1.3-zh at the G.6c zh flip; →v1.3-zh-hintenum at Wave 9 row 7 (R-108-18);
    # → the H-VERSION bump (Farsi first-class change + OI-303 D2 + OI-798 + FA-27 wiring): derived from the ONE
    # constant km.claims.prompt.EXTRACTOR_VERSION, so the owner's version name is a change there (and km.toml)
    "extractor_version": f"qwen3.6-35b-a3b-fp8/{EXTRACTOR_VERSION}",
    "batch_chunks_min": 4,
    "batch_chunks_max": 4,  # 4, NOT 8: at 8 the output overruns max_tokens_per_batch and
    # truncates for 69% of batches (100% Russian) — a syntax-broken JSON cliff, not a soft
    # cap. Mirrors km.toml [extraction] (Wave-6b phase-2 live measurement).
    "max_tokens_per_batch": 8192,
    # vLLM scheduler-side loop breaker (SamplingParams; forwarded as a top-level body key,
    # same as OCR). Aborts a degenerate extraction loop; the abort surfaces via
    # generate_verbose / llm._finish_signals as stop_reason="repetition_detected". Mirrors
    # km.toml [extraction].repetition_detection.
    "repetition_detection": {"max_pattern_size": 5, "min_pattern_size": 1, "min_count": 120},
    # Client read timeout, set ABOVE the gateway so the GATEWAY fires first. This is the
    # ABSENT-KEY CODE DEFAULT, paired with deadline.DEFAULT_GATEWAY_TIMEOUT_S (1800): a
    # self-consistent fallback pair, NOT a mirror of km.toml, which carries its own pair
    # (3800 over the 3700 s gateway mirror since R-124-3).
    # Rationale (D-IMPL-80; basis re-measured for R-144-15): neither timeout should ever fire —
    # the output budget is the window alone (km.claims.output_budget; no fixed cap since
    # R-144-15), and the OI-1080 replay's 633 length-cut calls (30,720 tokens) took 203-263 s at
    # 117-152 tok/s per stream under production load (16 per engine), so even a ~94k-token
    # output is ~620-800 s, under the 3,700 s gateway timeout km.toml mirrors. When one DOES
    # fire, a
    # gateway 408 is the better failure: llm._post treats a 4xx-non-429 as non-retryable,
    # so it raises immediately and burns exactly one orchestrator attempt — whereas a
    # client ReadTimeout is a TransportError that _post retries ×3 with backoff, silently
    # re-running the doomed ~25-min generation three times INSIDE one stage attempt (and
    # the gateway's own timeout aborts its upstream vLLM call, so the 408 does not leak an
    # orphan generation). The client timeout remains only as a backstop for a hung/dead
    # gateway, where retry-with-backoff IS the right semantics. 1900 = 1800 + 100 s margin
    # so response-transit jitter can never invert the ordering. At the previous 1500, the
    # ordering was INVERTED live once the gateway moved to 1800.
    "llm_read_timeout_s": 1900,
    # The extract endpoint(s) — km-extract-1 alone since R-146-25 (one data-parallel engine across
    # both GPUs; km-extract-1 + km-extract-2 before) — serve max_model_len = 98304 from the
    # owner's R-144-15 re-serve (was 65535 from 2026-07-26; the window is a served fact, read
    # per engine at bring-up). The OUTPUT budget is this window alone: window - margin - prompt
    # (km.claims.output_budget; R-144-15 removed the 30720 max_output_tokens cap).
    # Mirrors km.toml [extraction].
    "context_window_tokens": 98304,
    # Absorbs a FIXED-MAGNITUDE prompt-estimate error, so it deliberately does NOT scale
    # with the window.
    "context_margin_tokens": 8192,
    "temperature": 0.0,
    # OI-114: size cap on the rendered KNOWN_ATTRIBUTES prompt block. The registry is 36x
    # this (7,151 canonical rows, 2026-07-21), so WHICH 200 is the whole question — see
    # select_known_attributes (per-doc lexical relevance x language quota x claim frequency).
    # Raising the cap was rejected: the block is prompt HEAD, paid on every batch of every
    # one of the saturation passes against the extract window.
    "known_attributes_cap": 200,
    # Prefix length for the tier-1 (crude-stemmer) relevance match — catches RU inflection
    # ("определения" in the doc vs "определение" in the registry). Tier-1 hits rank strictly
    # below exact tier-2 hits, so a loose prefix only ever fills leftover quota.
    "known_attributes_prefix_len": 6,
    # ONE-DIRECTIONAL cross-language reserve: EVERY doc — RU included — always gets at least
    # this fraction of the cap as EN slots, because the language policy makes EN canonical
    # names the convergence targets ("registry names in English/SI"). The reverse does NOT
    # hold: an EN doc gets Cyrillic names only where the doc's own text evidences them
    # (tier>=1), never as global-frequency filler.
    "known_attributes_cross_lang_min_frac": 0.15,
    # Session-39 Package 1 (M-2): claim-count floor for TIER-0 FILLER ONLY. Born-canonical
    # mints enter the registry immediately, so without a floor a single-claim junk name can
    # take a slot in the 200-name prompt block of every later document. Tier >= 1 (the doc's
    # own text evidences the name, exactly or by prefix) is eligible at ANY claim_count — a
    # fresh name the current document evidences is the convergence anchor the block exists
    # for. A blanket floor was REJECTED: it would exclude fresh legitimate vocabulary
    # wholesale. AD-R2: applies to ALL tier-0 rows regardless of language (RU filler too).
    "known_attributes_min_claims_tier0": 3,
    "known_concepts_cap": 300,
    "gate_json_validity_min": 0.98,
    # Track 1 (2026-07-24): a PARTIAL EXTRACT_JSON — json_validity at or above THIS floor but
    # below gate_json_validity_min — is a SOFT, degrade-class outcome (its own rule; the D-4
    # CITATION_FAIL ceiling it once mirrored is retired, R-122-13): the doc keeps its
    # byte-exact-grounded claims from the chunks
    # that DID parse, records documents.meta.extract_gate, and (best-effort) degraded doc_regions
    # for the residual truncated chunks — instead of an all-or-nothing doc quarantine that a single
    # 2.9%-of-doc truncated chunk used to trip. BELOW this floor the extraction genuinely broke
    # (majority never produced valid JSON) → HARD doc quarantine, as before. PROVISIONAL 0.50,
    # re-derived from the walk's own json_validity distribution at exit. Mirrors km.toml.
    "gate_json_validity_hard_min": 0.50,
    # OI-99: doc-level CITATION_FAIL annotation threshold, pooled-re-derived. See km.toml
    # [extraction] gate_citation_fail_max for the full derivation. SOFT / doc-level ONLY —
    # NOT a per-stratum quantity (source_type x language carries no CFR signal). Keep this
    # byte-consistent with km.toml (test_ext_config.py drift guard enforces it).
    "gate_citation_fail_max": 0.18,
    # RETIRED (R-122-13 / R-122-25, plan citefail R1, session 123): the D-4 hard ceiling
    # `gate_citation_fail_hard_max` (a doc-scope CITATION_FAIL quarantine above 0.50) and its F1
    # half in run_saturation (a JSON-valid pass above the ceiling discarded as invalid,
    # 'cfr_ceiling') are GONE. No share of ungrounded claims — 100 % included — quarantines a
    # document: each ungrounded claim is dropped per claim in _stage_claim (invariant 1), the
    # document's text stays searchable, CITATION_FAIL is ALWAYS soft (the 0.18 flag above), and
    # documents.meta.extract_grounding carries the pooled ungrounded share for the report-only
    # ">50 %" km status line. D-IMPL-107 (b) (cfr-invalid passes excluded from pooling) retires
    # with F1. The DARK OI-334 formula-dense rule (`formula_dense_advisory` /
    # `formula_dense_line_share_min`, which softened an above-ceiling CITATION_FAIL) is deleted
    # with it (decision D3) — it can no longer act; the formula_line_share MEASUREMENT stays
    # (R-122-12). A stale copy of any of the three keys has no reader (tests pin the absence).
    # D-5 (wave-6b-phase2-session4 §1.3): EXTRACT_CONF is RETIRED via threshold; the gate
    # CODE stays intact for a future calibrated extraction_conf. 0.0 genuinely disables
    # it — gate_c compares strictly (conf_stddev < min) and pstdev >= 0.0 always, so even
    # a single-valued doc (stddev exactly 0.0) cannot fire. MEASURED basis: across 380
    # staged claims the model emits SIX values ever, on a 0.05 grid, 82.4% in {0.9, 0.95}
    # — the values hardcoded in the prompt's worked examples (prompts/extractor/v1.md).
    # Max achievable stddev on a {0.9, 0.95} doc is 0.05·√(p(1−p)) = 0.025 at a 50/50
    # split, only 1.25× the old 0.02 threshold, so the gate fired whenever the 0.95-share
    # left the ~20–80% band: a coin flip on an arbitrary mix ratio, not a quality signal.
    "gate_conf_stddev_min": 0.0,
    "gate_conf_min_claims": 30,
    "reference_plane_source_types": ["textbook", "paper"],
    # --- OI-102 dispatcher cut-over -------------------------------------------------
    # The per-worker budget arithmetic that used to live here (max_streams_per_endpoint,
    # fanout_enabled/reserve/k_max/k_max_total, the fanout_loan_* family and
    # fanout_decide_ttl_s) is DELETED: admission is no longer a client-side computation.
    # Extract fans a document's batches out unconditionally at EXTRACT_FANOUT_K and every
    # request self-admits at the km-dispatch proxy (design Rev 4 §0a), which owns the
    # per-ENGINE ceiling for ALL traffic — including the co-resident stages this module
    # used to subtract by hand.
    # --- Track 2: constrained decoding (2026-07-24 truncation-recovery plan, Task 9) -----
    # Optional vLLM `guided_json` driven by the extractor output schema, forwarded as a
    # top-level body key (same shape as repetition_detection). It eliminates the
    # MALFORMED-JSON (syntax) failure class on COMPLETE responses; it does NOT stop
    # truncation — a constrained JSON still cuts at the token cap, which is Track 1's
    # salvage/bisect job. So it COMPLEMENTS salvage and never replaces it.
    # DISABLED by default: the LiteLLM gateway is owner-managed and EXTERNAL, and must be
    # verified to forward guided_json to vLLM and honour it (Task 10 /
    # tests/llm/test_guided_json_gateway.py) before this is turned on — an unsupported
    # body key can come back as a 400. Mirrors km.toml [extraction].
    "guided_json_enabled": False,
    # --- session 108 lane X row X.1 (OI-487 claims-S3): DARK attribute_hint enum ----------
    # When true, the per-document response_format binds claim.attribute_hint to the injected
    # KNOWN_ATTRIBUTES canonical names + "new", and staging coerces any other hint to "new"
    # (counted: attribute_hint_coerced). km.toml-only (extraction.* is not admin-editable).
    # Ships False in Wave 8 (R-108-6); flipped at the Wave 9 opening act TOGETHER with an
    # EXTRACTOR_VERSION bump (the schema change is invisible to the prompt-sha lockstep pin).
    "attribute_hint_enum": False,
    # --- T4 leg (session 59): DARK table-header injection, arm `v1-thi` -------------------
    # When true, the RENDERED chunk body of a `table` chunk in row group >= 2 is prefixed
    # with its run's group-1 header line — the exact mitigation embed already applies
    # (`km.ingest.embed.build_embed_inputs`), sharing ONE inference helper
    # (`km.common.tablegroups.plan_row_groups`). It is a RENDER-ONLY VIEW (t4-build-leg-plan
    # §7 delta 2): the chunk dicts `_stage_claim` grounds against — and the gfail recorder
    # sees — are byte-identical to the flag-off ones, so spans still locate against canon and
    # provenance (invariant 1) is untouched. DELIBERATELY NOT in km.toml and NEVER seeded into
    # km.config: the A/B driver deep-copies the config and sets it in-process. False ==
    # byte-identical to pre-T4 rendering (pinned by test).
    "table_header_injection": False,
    # --- Session 27: scope vocabulary + extract-side scope vote (DARK — all default OFF) ---
    # scope_vocabulary_enforced gates the whole Change-A surface: the constrained wire-schema
    # variant + post-parse validator (World G only) AND the stage-time scope canonicalizer
    # (both worlds). False == byte-identical to pre-session-27 behaviour (pinned by the
    # flags-off byte-identity test). Flips at the A/B verdict, in km.toml, never here.
    "scope_vocabulary_enforced": False,
    # Which enforcement WORLD the F1 probe selected (design §1.0): "grammar" (World G — the
    # wire schema + validator carry the scopeKey constraint) or "validator" (World V — ALL
    # THREE consumers stay on the BASE schema and enforcement is canonicalizer-only; a
    # constrained validator over base decode would recreate F1's rejection loop, review G3).
    # Only read when scope_vocabulary_enforced is on.
    "scope_enforcement_world": "grammar",
    # The extract-prepare per-fact scope vote (design §2): after all saturation passes and
    # sibling reattribution, group staged claims by scope_blind_key, rewrite scope to the
    # rule's winner, re-mint claim_ids and merge colliding accumulators. OFF until the A/B
    # verdict; the rule choice (majority vs prefer_non_empty) is itself a measured A/B
    # outcome — both are computed offline for every arm.
    "scope_vote_enabled": False,
    "scope_vote_rule": "majority",
    # --- Part A saturation loop (Task 3) -----------------------------------------------
    # N vote-counted passes converge the additive claim store on a non-deterministic model.
    # passes_min/max bound N; the loop stops early when a valid pass adds < saturation_epsilon
    # NEW assertions (Tier-1.5 granularity). saturation_epsilon is PROVISIONAL — re-derived on
    # clean canon at gate-e (plan §10, calibration time, not build time). invalid_pass_retry_max
    # bounds how many wholly-invalid (truncated/unparseable-after-bisect) passes the loop
    # tolerates before giving up (an OI-29 discoverability alert, like passes_max_unsaturated).
    "passes_min": 2,
    "passes_max": 6,
    "saturation_epsilon": 1,
    # session 108 lane X row X.2 (OI-487 claims-S4): WHICH per-pass novelty the stop test reads.
    # "claims_new" (default == today, byte for byte) counts Tier-1.5 islands under _proxy_key,
    # a key built from the model's WORDING (FLAW-C); "spans_new" counts chunk-scoped span
    # islands on canonical OFFSETS (no wording), against saturation_span_epsilon. km.toml-only
    # (extraction.* is not admin-editable). Ships "claims_new" in Wave 8 (R-108-6); the flip is
    # an owner decision at the Wave 9 opening act, AFTER Lane R's R.2 says how n_eff is read
    # (the stop rule sets N, and single_sighting demotes only at n_eff >= 3).
    "saturation_stop_signal": "claims_new",
    "saturation_span_epsilon": 1,
    "invalid_pass_retry_max": 2,
    # Session 120 lane SHRINK (TAIL T2-A), owner ruling R-122-44 (OI-583, amends R-120-2 by
    # citation): the per-document DENSE batch shrink — a PER-BATCH rule, no document threshold.
    # After a pass, every chunk that sat in a truncated top-level batch is planned ALONE in every
    # LATER pass; a chunk that truncates ALONE is settled as a json_failure and FLAGGED in
    # documents.meta.extract_batch_shrink (flagged_chunks / flagged_n). The theta key is retained
    # strictly-validated and recorded for provenance but is RETIRED as a trigger (a truncated
    # batch is a binary event — no rate applies at any level). Code default OFF (today, byte for
    # byte); km.toml-only (extraction.* is not admin-editable).
    "dense_batch_shrink": False,
    "dense_batch_shrink_theta": 0.25,
    # Session 123 plan CITEFAIL ROW 3 (OI-603 capture, R-122-14): persist every DROPPED claim and
    # a deterministic sample of KEPT claims to a LOCAL-ONLY jsonl per extract run (sha in
    # documents.meta.extract_capture). Code default OFF; km.toml-only (extraction.* is not
    # admin-editable); read strictly by _claim_capture_lever, never in _ext_cfg. See
    # km.claims.claimcapture.
    "claim_capture": False,
    "claim_capture_kept_rate": 0.05,
    "claim_capture_dir": "/srv/km/derived/claimcapture",
    # OI-1250 F-A (session 147, D-2375): HOLD the claims the #11 overlap-ownership rule drops and ADMIT, after all passes,
    # those whose value the document keeps nowhere (km.claims.overlap_admit). Code default OFF = today's path byte for
    # byte; km.toml-only (extraction.* is not admin-editable), read strictly by overlap_admit.enabled.
    "overlap_admit": False,
    # OI-603 lane L2 (PLAN-r5 Q14; R-122-14, R-131-12): the claim-validation redesign, DARK. Both
    # km.toml-only (ADMIN_EDITABLE_EXCLUDE), strict-enum validated at stage start by
    # _support_levers. Code defaults = today's behaviour byte for byte: "v1" is today's quote
    # locator (_stage_claim unchanged), "off" never imports the judge module.
    "support_validator": "v1",
    "support_judge": "off",
    # W1-7 / OI-1132 (owner R-147-149; DESIGN-W17-SAFE-r1 S7, C-7): the Farsi glued-number SAFE FORM. "off" (code
    # default: today's decision byte for byte) | "advisory" (a claim today's v2 decision refuses, emitted by an fa-rules
    # chunk, is read once more under R-FA-SB and, if it fits, stored PARTIAL and marked). No value confirms.
    # km.toml-only (ADMIN_EDITABLE_EXCLUDE), read strictly by fa_script_boundary_lever in every lever state.
    "fa_script_boundary": "off",
    # support-v2.15 (OI-1255, owner R-147-325): denying facts whose text holds no word like "not"; km.toml-only, strict
    "unworded_denials": "off",
    # --- Part A saturation GATES (Task 8) — km-eval extraction suite + citation rollup ------
    # EVERY threshold here is PROVISIONAL (the mechanism's default, not a measurement) and is
    # re-derived on CLEAN canon at gate-e (plan §10). NEVER calibrate on the dirty-canon DB —
    # a dirty-canon number would bake in the very misread these gates exist to catch. Mirrors
    # km.toml [extraction].
    "recall_saturation_min": 0.98,  # PROVISIONAL: recall@saturation >= this * batch-1 reference.
    "tau_stability": 0.90,  # PROVISIONAL: two saturation runs' assertion-set Jaccard floor.
    "value_f1_min": 0.75,  # PROVISIONAL: per-stratum value-F1-vs-gold floor (Trap 2). Mirrors the
    # [gates] extraction_f1_min semantics on the VALUE dimension; re-derived on clean canon.
    # Threaded into the saturation gate set so the floor is config-driven, never the module const.
    "saturation_health_max_unsaturated_frac": 0.10,  # PROVISIONAL: passes_max-unsaturated alert.
    "citation_rollup_anchor": "standard/en",  # PROVISIONAL known-clean anchor "source_type/language".
    "citation_rollup_alert_margin": 0.05,  # PROVISIONAL: stratum cfr flagged when > anchor + margin.
    "citation_rollup_anchor_expected": 0.0,  # PROVISIONAL, 0.0 == unset; anchor's clean-canon mean cfr.
    # Default extraction endpoint / claim-plane fallback (docs/model-mapping.md). `endpoint`
    # is what generate_model() reads for resolve/contradict/entity_page/topic_page and what a
    # non-`extract*` worker falls back to. The extract WORKER pool (OI-62) splits round-robin
    # across `endpoints` below, keyed by KM_WORKER_INSTANCE; a bare-dict caller with no
    # `endpoints` behaves exactly as the single-endpoint config did.
    "endpoint": "km-extract-1",
    # OI-62: the ordered endpoint set an extract worker pool round-robins over (worker_plan.
    # endpoint_for_instance). Empty == single-endpoint (today's behaviour). Every entry
    # resolves to the SAME output cap — see min_decode_tps.
    "endpoints": [],
    # ONE decode floor for the whole pool. NOT per endpoint: decode rate is a property of
    # the hardware class under the enforced concurrency cap, and the two extract endpoints
    # measured effectively identical (gpu-host re-measure, OI-210 2026-08-16, observed
    # conc-8, ~7,875-token prompt, idle: min 122.9 vs 129.4 tok/s). LOWERED 91.8 → 46.5
    # (OI-102 task 13, 2026-08-23): the floor must hold in the worst regime we DELIBERATELY
    # ADMIT, and the dispatcher's one-tally-per-engine rule (D-IMPL-216) makes that 8
    # extract in flight on gpu-b beside 7 OCR — session-50 PoC leg 1 measured min 46.5 /
    # median 51.74 tok/s there, against 90.6 at the old 1-extract/7-OCR point 91.8 came
    # from. It moves no budget (the clamp it once fed is retired, plan TIMEOUT row 2d); it is
    # kept as the E6 validator's tier-2 floor lineage. See km.toml [extraction].min_decode_tps.
    # Replaces the deleted per-endpoint `endpoint_min_decode_tps` map (arbitration plan
    # Task 6); OWNER RULE 3: the two endpoints get the SAME output budget. A genuinely
    # slower future endpoint lowers this scalar as a STATIC config value — never a runtime
    # degraded/nominal state.
    "min_decode_tps": 46.5,
    # The gateway's per-request timeout — a MIRROR of an external, owner-set fact (R-122-29),
    # never a policy knob. Its code default is km.common.deadline's single constant; km.toml
    # carries the real mirror. No budget is derived from it (plan TIMEOUT row 2d retired the
    # output-time clamp and its safety fraction).
    "gateway_timeout_s": DEFAULT_GATEWAY_TIMEOUT_S,
}


def _ext_cfg(cfg: object) -> dict:
    """The effective `[extraction]` section as a flat dict over the pinned defaults.

    Accepts a Config, a full config dict, or the `[extraction]` section itself.

    Endpoint precedence (OI-62): ``KM_EXTRACT_ENDPOINT`` env (per-process escape hatch, if
    set & nonempty) > instance-derived round-robin over ``[extraction].endpoints`` — applied
    ONLY when ``KM_WORKER_INSTANCE`` names an ``extract*`` replica AND ``endpoints`` is
    non-empty, so the claim plane (resolve/contradict/... via generate_model) is never split
    by accident > toml ``[extraction].endpoint`` > ``"km-extract-1"``.

    No output cap is resolved here: the per-request budget is the window alone
    (:mod:`km.claims.output_budget`, owner ruling R-144-15, which removed the 30720
    ``max_output_tokens`` cap). One window for the whole pool, so **every endpoint resolves to the
    same budget** — owner rule 3.
    """
    toml = getattr(cfg, "toml", cfg)
    section = {}
    if isinstance(toml, dict):
        if isinstance(toml.get("extraction"), dict):
            section = toml["extraction"]
        elif "context_window_tokens" in toml or "batch_chunks_max" in toml:
            section = toml  # already the section
    merged = dict(_EXT_DEFAULTS)
    merged.update(section or {})

    # OI-102 cut-over: the per-instance ROUND ROBIN over `endpoints` is gone. Routing is a
    # dispatcher decision now (the proxy picks the engine and reports it back in
    # X-KM-Endpoint), so a worker no longer owns an endpoint by virtue of its replica number
    # and `endpoint` stays what the config resolves — the CLAIM-PLANE name generate_model()
    # routes resolve/contradict/entity_page/topic_page to during phase=ingestion.
    # KM_EXTRACT_ENDPOINT survives as the highest-precedence PER-PROCESS override: it is the
    # documented escape hatch, and it is what keeps a dark (KM_DISPATCH_URL unset) worker
    # pinnable to one gateway name.
    env_endpoint = os.environ.get("KM_EXTRACT_ENDPOINT")
    if env_endpoint:
        merged["endpoint"] = env_endpoint

    # D-378 (the R5-ae / R5-ae2 candidate, DARK): with `[extraction.unit_indexed].enabled` the loop's passes, batch
    # ceiling, loop guard and claim stamp are the mode's own keys — applied HERE so every reader of the effective
    # section (extract_chunks re-derives it per pass; _extract_extra_body; the CLI / weekly readers) sees one value.
    # Off (the shipped value) is a no-op: the six-pass default and the top-level guard are untouched.
    return unit_extract.overlay(merged)


# ---------------------------------------------------------------------------
# reusable core: extract_chunks
# ---------------------------------------------------------------------------


def _chunk_token_count(chunk: dict) -> int:
    tc = chunk.get("token_count")
    if isinstance(tc, int) and tc > 0:
        return tc
    return max(1, len(str(chunk.get("text", ""))) // 4)


def _injected_header_max_chars(ext: dict) -> int:
    """Byte/char bound on ONE injected table header (t4-build-leg-plan §7 delta 9).

    ``_plan_batches`` budgets the UN-injected ``token_count``, so every injected header is
    input the planner never counted. The bound keeps the whole uncounted overshoot inside
    ``context_margin_tokens``: a batch holds at most ``batch_chunks_max`` chunks, and a
    tokenizer never emits MORE tokens than characters, so ``batch_chunks_max × bound``
    characters is an upper bound on the uncounted tokens a single request can gain. At the
    defaults that is 4 × 2048 = 8192 == the margin. A header over the bound is SKIPPED whole
    (never truncated — a truncated header would make the two arms diverge on content, which
    is exactly what delta 9 forbids) and counted.
    """
    margin = int(ext.get("context_margin_tokens", 8192))
    per_batch = max(1, int(ext.get("batch_chunks_max", 4)))
    return max(0, margin // per_batch)


def _table_header_prefixes(chunks: list[dict], ext: dict) -> tuple[dict[str, str], int]:
    """``{chunk id -> header line}`` for row groups >= 2, plus the count SKIPPED as oversized.

    ``chunks`` must be in seq order (``load_extract_doc`` orders by seq; ``extract_chunks``
    passes its input through untouched). Computed ONCE per ``extract_chunks`` call, before
    batching — so the mapping is deterministic and the fan-out worker threads only ever READ
    it. Returns ``({}, 0)`` when the flag is off, which is the byte-identical path.
    """
    if not ext.get("table_header_injection"):
        return {}, 0
    plan = plan_row_groups(
        [
            RowGroupInput(
                str(c.get("kind", "")),
                str(c.get("text", "")),
                int(c.get("char_start", 0)),
                int(c.get("char_end", 0)),
            )
            for c in chunks
        ]
    )
    bound = _injected_header_max_chars(ext)
    prefixes: dict[str, str] = {}
    skipped = 0
    for chunk, slot in zip(chunks, plan, strict=True):
        if slot.header is None:
            continue
        if len(slot.header) > bound:
            skipped += 1
            logger.warning(
                "extract: table_header_injection SKIPPED for chunk %s — header is %d chars "
                "(> %d bound); injecting it would spend the un-budgeted context margin",
                chunk.get("id"),
                len(slot.header),
                bound,
            )
            continue
        prefixes[str(chunk["id"])] = slot.header
    return prefixes, skipped


def _inject_table_headers(sub: list[dict], prefixes: dict[str, str]) -> list[dict]:
    """RENDER-ONLY view of ``sub`` with row-group headers prefixed onto ``text``.

    Returns the SAME list object when there is nothing to inject, so the flag-off path is
    allocation-free and byte-identical. Otherwise returns shallow COPIES: the caller's dicts
    — the ones ``_stage_claim`` grounds against and the gfail recorder reads — are never
    touched (t4-build-leg-plan §7 delta 2). The header rides the ``text`` field, so
    ``prompt._render_chunk``'s tag neutralization covers it exactly as it covers chunk text;
    the shape (``header + "\\n" + text``) mirrors embed's byte-for-byte so the A/B delta is
    attributable to the injection alone.
    """
    if not prefixes or not any(str(c["id"]) in prefixes for c in sub):
        return sub
    out: list[dict] = []
    for c in sub:
        header = prefixes.get(str(c["id"]))
        out.append({**c, "text": header + "\n" + str(c.get("text", ""))} if header else c)
    return out


def _plan_batches(
    chunks: list[dict],
    head_len: int,
    ext: dict,
    *,
    phase: int = 0,
    max_batch_override: int | None = None,
    isolate: frozenset[str] = frozenset(),
) -> tuple[list[list[dict]], list[dict]]:
    """Greedy token-budgeted batching (M7).

    A batch fits iff ``head_len // 4 + Σ token_count + max_tokens_per_batch
    ≤ context_window − context_margin``. ``max_tokens_per_batch`` here is the
    MINIMUM output room a batch is guaranteed — the request actually sends the remaining
    window (``_batch_output_budget``, R-144-15: no fixed cap), so a batch that
    fits has AT LEAST this much output budget and usually much more. Packs to ``batch_chunks_max``, shrinks to
    1 as needed. A single chunk that still overflows is split out (dropped by the caller
    with a ``budget_overflow`` counter — unreachable at the 8000 chunk hard-cap + the
    extract window, but handled).

    Part A (Task 3): ``phase`` deterministically PERMUTES which chunks group into each
    request — a left-rotation of the chunk list by ``phase % n`` before greedy packing.
    Extraction is per-chunk independent (the envelope is keyed by chunk_id; ``known_*``
    context is identical for every batch), so rotation changes only batch COMPOSITION,
    never a chunk's identity or its grounding. Running each saturation pass at a distinct
    phase decorrelates the model's stochastic one-sided drops, so the union across passes
    saturates the recall a single pass would silently lose. ``phase=0`` is the identity
    (unchanged single-pass behaviour for the live-eval adapter).

    Session 120 lane SHRINK (TAIL T2-A, per-batch rule R-122-44 / OI-583): ``max_batch_override``
    lowers (never raises) the per-batch chunk ceiling and every chunk whose envelope ``id`` is
    in ``isolate`` is planned ALONE (a batch never mixes it with another chunk). Both apply AFTER
    the phase rotation, and ``fits`` still governs every batch. Neither given (the defaults) is
    the shipped plan, byte for byte. The stage's per-batch rule passes ONLY ``isolate`` (the
    truncated batches' chunks, planned alone) — never an override, so non-isolated chunks keep
    batching at ``batch_chunks_max``."""
    max_batch = int(ext["batch_chunks_max"])
    if max_batch_override is not None:
        max_batch = max(1, min(max_batch, int(max_batch_override)))
    budget = int(ext["context_window_tokens"]) - int(ext["context_margin_tokens"])
    reserve = int(ext["max_tokens_per_batch"])  # minimum output room, not the sent value
    head_est = head_len // 4

    n_total = len(chunks)
    if phase and n_total > 1:
        r = phase % n_total
        chunks = chunks[r:] + chunks[:r]

    def fits(batch: list[dict]) -> bool:
        est = (
            head_est
            + sum(_chunk_token_count(c) for c in batch)
            + _marker_tokens(batch, ext)
            + reserve
        )
        return est <= budget

    batches: list[list[dict]] = []
    overflow: list[dict] = []
    i = 0
    n = len(chunks)
    while i < n:
        size = min(max_batch, n - i)
        if isolate:
            if chunks[i].get("id") in isolate:
                size = 1
            else:
                # stop the batch before the next isolated chunk
                for j in range(1, size):
                    if chunks[i + j].get("id") in isolate:
                        size = j
                        break
        while size >= 1 and not fits(chunks[i : i + size]):
            size -= 1
        if size == 0:
            # Unreachable at the 8000-token chunk hard-cap + the extract window (plan pin),
            # but handled: drop the chunk rather than send an over-budget request.
            logger.warning(
                "extract: single chunk %s overflows the token budget; dropping (budget_overflow)",
                chunks[i].get("id"),
            )
            overflow.append(chunks[i])
            i += 1
            continue
        batches.append(chunks[i : i + size])
        i += size
    return batches, overflow


def _batch_output_budget(batch: list[dict], head_len: int, ext: dict) -> int:
    """Per-request output budget = the remaining context window (owner ruling R-144-15: the
    window alone, no fixed cap — the former 30720 ``max_output_tokens`` cap is removed; the
    measured basis is in :mod:`km.claims.output_budget`). A request's cost is its ACTUAL output
    length, not the budget, and vLLM does not pre-reserve KV to max_tokens. Chunk
    ``token_count`` is the chunker's count (its BGE-M3 tokenizer, not the extract model's: near, not exact, and
    further off for some scripts); the head + XML wrapping is char/4, and ``context_margin_tokens`` is sized to absorb
    that error so ``prompt + max_tokens`` never
    exceeds the window (which vLLM rejects outright). ``_plan_batches`` guarantees the result
    is >= ``max_tokens_per_batch``; the floor never pushes the request past the window, so a
    genuine under-estimate surfaces as a ContextWindowExceededError 400 and BISECTS
    (_is_context_overflow_400), never crashes.
    """
    return output_budget.window_output_budget(ext, _batch_prompt_estimate(batch, head_len, ext))


def _batch_prompt_estimate(batch: list[dict], head_len: int, ext: dict) -> int:
    """The planner's prompt estimate for ``batch``: head char/4 + each chunk's chunker ``token_count`` (counted by the
    chunker's BGE-M3 tokenizer, NOT the extract model's — near, not exact, for the extract engine) + the unit markers."""
    return head_len // 4 + sum(_chunk_token_count(c) for c in batch) + _marker_tokens(batch, ext)


def _marker_tokens(batch: list[dict], ext: dict) -> int:
    """The unit-indexed mode's ``[[u<k>]] `` markers, counted conservatively (``UnitContext.marker_tokens``): the
    render seam numbers the chunks AFTER the planner and the budget read their un-numbered ``token_count``, so without
    this the markers would eat the margin (R-144-15 left the margin as the only slack). 0 with the mode off."""
    unit_ctx = ext.get(_UNIT_CTX_EXT_KEY)
    return 0 if unit_ctx is None else int(unit_ctx.marker_tokens(batch))


def _repair_message(errors: list[str]) -> dict:
    joined = "\n".join(f"  - {e}" for e in errors[:40])
    return {
        "role": "user",
        "content": (
            "The previous JSON failed output-schema validation at these paths:\n"
            f"{joined}\n\nReturn the corrected JSON object only — no prose, no code "
            'fences. Same envelope: {"chunks": {"<id>": {entities, relations, '
            "claims}}}."
        ),
    }


def _scope_constrained(ext: dict) -> bool:
    """True iff the CONSTRAINED schema variant governs the wire schema + post-parse
    validator: ``scope_vocabulary_enforced`` on AND World G (``scope_enforcement_world ==
    "grammar"``). World V keeps all three consumers on the BASE schema (design §1.0/G3 —
    enforcement is canonicalizer-only there); the salvage sub-validator is ALWAYS base and
    never consults this predicate. Flags-off ⇒ False ⇒ byte-identical to today."""
    return bool(ext.get("scope_vocabulary_enforced")) and (
        str(ext.get("scope_enforcement_world") or "grammar") == "grammar"
    )


#: Private key under which extract_chunks threads the per-document attribute_hint enum names
#: (a tuple) through a per-call COPY of `ext` to :func:`_extract_extra_body` (session 108 X.1).
#: Never present in `_EXT_DEFAULTS` or km.toml; the leading underscore keeps it out of any
#: config mirror.
_HINT_ENUM_EXT_KEY = "_attribute_hint_enum_names"


def _attribute_hint_enum_on(ext: dict) -> bool:
    """``[extraction].attribute_hint_enum`` read strictly: a non-boolean value (a typo'd
    ``"yes"``, a number) fails LOUDLY instead of being truthy (the OI-339 lever precedent)."""
    val = ext.get("attribute_hint_enum", False)
    if not isinstance(val, bool):
        raise ValueError(
            f"[extraction].attribute_hint_enum must be a boolean, got {type(val).__name__} {val!r}"
        )
    return val


def _hint_enum_names(known_attributes: list[dict]) -> tuple[str, ...]:
    """The canonical names of the injected KNOWN_ATTRIBUTES slice, de-duplicated, in slice
    order — exactly the names the prompt renders (``prompt._render_known_attributes``).
    Canonical names ONLY: resolve's hint lookup reads ``canonical_name``; aliases stay a
    SURFACE route. Empty names are dropped (they could never be a useful hint)."""
    names = (str(a.get("canonical_name") or "") for a in known_attributes)
    return tuple(dict.fromkeys(n for n in names if n))


def _known_attributes_meta_with_hint_enum(meta: dict, ext: dict, doc_counters: dict) -> dict:
    """``documents.meta.extract_known_attributes`` plus the X.1 deployed-code marker (session
    108): ``hint_enum`` (the lever state this document was extracted under — written in BOTH
    states, so a post-restart read proves which code ran) and, with the lever on,
    ``hint_coerced`` (the staging coercions summed over the valid passes; expected 0 while the
    grammar binds). A fresh dict — the doc's own meta is never mutated."""
    # The empty-meta fallback mirrors _write_known_attributes_marker's, which a non-empty
    # dict would otherwise bypass.
    out = {**(meta or {"selector": "relevance-v1"}), "hint_enum": _attribute_hint_enum_on(ext)}
    if out["hint_enum"]:
        out["hint_coerced"] = int(doc_counters.get("attribute_hint_coerced", 0))
    return out


def _repetition_extra_body(ext: dict) -> dict | None:
    """`repetition_detection` as a top-level body key (same shape OCR forwards)."""
    rd = ext.get("repetition_detection")
    return {"repetition_detection": rd} if rd else None


def _extract_extra_body(ext: dict) -> dict:
    """Top-level request-body extras for an extraction call — the ONE place the extract
    request's non-OpenAI body keys are assembled, so the generation paths can never drift
    apart on request shape.

    Always ``repetition_detection``; plus ``guided_json`` when
    ``[extraction].guided_json_enabled``. ``guided_json`` constrains vLLM's decode to the
    extractor output schema, so a COMPLETE response can never be malformed JSON (the syntax
    failure class). It does NOT stop truncation — a constrained JSON still cuts at the token
    cap — so it COMPLEMENTS Track 1's salvage/bisect and never replaces it. Off by default
    until the external gateway is verified to forward it (see ``_EXT_DEFAULTS``).

    ALWAYS also carries the OI-57 cache-bust, so the return is a non-empty dict on every
    path — the old "``None`` when there is nothing to add" clause is retired.

    Returns a FRESH dict every call (the caller's ``body.update`` must never reach the
    lru_cached schema or the config).

    Reached by BOTH generations — the first batch call and the schema-REPAIR retry — because
    :func:`_generate_or_none` is a thin projection of :func:`_generate_batch`. The plan's
    H6(a) note predates that unification and assumed repair would stay on
    ``_repetition_extra_body``; keeping repair constrained is the better outcome anyway (a
    repair re-emits the SAME envelope, so the same schema applies, and the repair's own
    budget/overflow handling already lives in ``_repair_output_budget`` /
    ``_is_context_overflow_400``). Splitting them would re-introduce exactly the request-shape
    drift this function exists to prevent.
    """
    body: dict = {}
    rd = _repetition_extra_body(ext)
    if rd:
        body.update(rd)
    if ext.get("guided_json_enabled"):
        # WIRE SHAPE (owner investigation 2026-07-28, OI-148): vLLM 0.23 DELETED the legacy
        # `guided_json` param family and its request schema carries additionalProperties:true,
        # so the old key was accepted and SILENTLY DISCARDED (clean stop, unconstrained decode).
        # The portable OpenAI surface is `response_format`/json_schema — chosen over vLLM's
        # native `structured_outputs` because LiteLLM's response-cache key EXCLUDES extra_body
        # params but INCLUDES response_format (two schemas would otherwise hash to one cache
        # entry). The flag name stays `guided_json_enabled` (it names the capability, not the
        # wire key). The shared lru_cached schema object is serialized straight into the
        # request body by LLMClient._chat and never mutated downstream (it is also the
        # validator's source of truth, so a mutation here would silently corrupt validation).
        # Session 27: the flag-aware schema variant. `_scope_constrained` selects the
        # scope-vocabulary variant ONLY in World G with enforcement on; every other state
        # serializes the IDENTICAL cached base object as before (flags-off pin). The variant
        # is a deep copy built inside prompt.py — the never-mutate contract on the cached
        # base holds on both branches.
        # Session 108 X.1: the per-DOCUMENT attribute_hint enum rides `ext` under
        # _HINT_ENUM_EXT_KEY (set by extract_chunks ONLY when the lever is on), so every
        # generation of the document — first call, bisected halves, the schema-repair retry —
        # carries the same enum without a second threading path. Absent ⇒ the cached base.
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "km_extractor_output",
                "schema": load_extractor_output_schema(
                    scope_constrained=_scope_constrained(ext),
                    attribute_hint_enum=ext.get(_HINT_ENUM_EXT_KEY),
                ),
                "strict": True,
            },
        }
    # OI-57: the gateway's response cache replays byte-identical requests (~3.5 ms, same
    # response id). The saturation store re-sends byte-identical bodies for every 1-chunk
    # doc (batch permutation is a no-op at n_total=1) and whenever a permutation phase
    # repeats — a replayed pass returns claims_new=0 BY CONSTRUCTION, fabricating early
    # convergence (all 3 walk single-chunk docs show the signature: pass-2 claims_new=0,
    # stop_reason='epsilon'). Bust it on every extract generation.
    body["cache"] = {"no-cache": True}
    # OI-798 (controller D-83, PLANE.16; lane H-VERSION): the extract call STATES thinking off. A serve with a
    # reasoning parser lets a thinking-by-default model reason before the constrained answer and spend the extract
    # budget on the trace (kmeval run c9654952...: reasoning_tokens 30720 of max_tokens 30720, empty content). Set
    # HERE so every mirror of the production request (ing1_serve_acceptance, zh_probe_pack, the passrecall
    # instrument through prepare_extract) sends what production sends; _generate_batch also states it at the call
    # (the thinking-default census reads the call). The helper is Qwen-shaped (OI-799): a template that reads
    # another key ignores it, so the candidate serve's preflight reads reasoning_tokens == 0 (the THINKING leg).
    body.update(thinking_kwargs(False))
    return body


def _envelope_validator(ext: dict) -> Callable[..., dict]:
    """``validate_extractor_output`` — or, when the call's unit table carries a prompt variant (session 146 B1; the
    lever's or an eval keyword's since ADOPT-XP2A, R-146-47), the variant's
    :func:`km.claims.unit_extract_xp1.validate_output` (same contract)."""
    unit_ctx = ext.get(_UNIT_CTX_EXT_KEY)
    if unit_ctx is not None and getattr(unit_ctx, "variant", None) is not None:
        from km.claims import unit_extract_xp1

        return unit_extract_xp1.validate_output
    return validate_extractor_output


#: The prompt variant's counter prefix (``unit_extract_xp1.COUNTER_PREFIX``; a literal here so the doc-counter pool
#: needs no import of the variant module on the production path; a test pins the two equal).
_XP1_COUNTER_PREFIX = "xp1."


#: Private key under which extract_chunks threads the per-call UNIT TABLE (``unit_extract.UnitContext``) through a
#: per-call COPY of `ext` to :func:`_generate_batch` when `[extraction.unit_indexed]` is on (D-378). Never present in
#: `_EXT_DEFAULTS` or km.toml (the _HINT_ENUM_EXT_KEY precedent).
_UNIT_CTX_EXT_KEY = "_unit_indexed_ctx"

#: OI-980: private key that marks ONE request (and its repair) as the retry of a passage that looped when it was asked
#: alone; :func:`_generate_batch` then sends the passage with its curly quotes swapped (``unit_extract.quote_swap``).
#: Set by :func:`_run_batch` on a COPY of ``ext``; never in ``_EXT_DEFAULTS`` or km.toml, so every other request is
#: today's, byte for byte.
_REQUOTE_EXT_KEY = "_requote_looped_passage"
#: Counters, present ONLY when it happened: a loop stop of a passage asked alone / the retry answered it.
_LOOPED_ALONE = "looped_alone"
_LOOPS_REQUOTED = "loops_requoted"
#: OI-1392: claims requests sent with stand-ins for curly quotes, present ONLY with the switch on
#: (``unit_extract.QUOTE_LEVER``).
_QUOTE_STAND_INS = "quote_stand_in_requests"

#: D-383 m4: the degradation class of a relation-step chunk that stored nothing (km.common.degradations.registry).
RELATION_STEP_FAILED_CLASS = "claims.relation_step_failed"
#: ADOPT-XP2A (owner R-146-47; DESIGN-ADOPT-XP2A 7.3 (c), "M7"): the WARN class of a document whose prompt-variant
#: claims passes dropped MANY claims for a dangling subject id (km.common.degradations.registry), and its ARMS, each a
#: pair (min pooled dropped events, min basis points of claims kept + dropped) used TOGETHER; a document crossing ANY
#: arm is alerted. Arm 1 (7 events AND 1.0 %): the two judgement values of the prompt test's own bar (H1 of
#: eval/tools/xprompt/rules/xp-rules.json, D-1381: over 1 % of facts, or a mean over 7.0 a document). Arm 2 (3 events
#: AND 5.0 %; RV-ADOPT m5 (a)): a SMALL document with a high rate does not escape arm 1's event floor. An alerting
#: choice of the controller (REV.02, CD-4), changeable by an ordinary reviewed commit. Events, not distinct facts: an
#: upper bound of loss (the run of record read 124 events in 52,614, 0.24 %).
SUBJECT_ID_DANGLING_CLASS = "claims.subject_id_dangling"
SUBJECT_ID_DANGLING_ARMS: tuple[tuple[int, int], ...] = ((7, 100), (3, 500))
#: RV-ADOPT m5 (b): the WARN class of a document whose prompt-variant translation met an entity id listed twice in one
#: chunk or a reference to an id whose entries carry different surfaces ("first entry wins": a fact can attach to a
#: subject the model did not mean — a wrong fact, not a dropped one). Never seen in the evaluation (0 events in the run
#: of record), so ANY event alerts: claims passes and relation step summed.
ENTITY_ID_CONFLICT_CLASS = "claims.entity_id_conflict"
ENTITY_ID_CONFLICT_MIN_EVENTS = 1
#: OI-980 (session 142): an extract-eligible chunk ended the saturation run with NO converged payload (it failed in
#: every pass: a terminal singleton truncation / repetition cut, or a clean-but-unusable answer). ONE row per extract
#: commit that lost any chunk, written whatever Gate C read (a 50+ chunk document losing one chunk stays >= 0.98).
EXTRACT_CHUNK_LOST_CLASS = "claims.extract_chunk_lost"


def _generate_batch(
    llm: ExtractorLLM,
    ext: dict,
    messages: list[dict],
    max_tokens: int,
    counters: dict,
    *,
    overflow_retry: bool = False,
) -> tuple[str | None, bool]:
    """One guarded extractor generation, SALVAGE-AWARE. Returns ``(raw_text, truncated)``:

    * ``(text, False)`` — a clean ``finish_reason=="stop"`` completion; validate/repair as
      before.
    * ``(text, True)`` — a ``finish_reason=="length"`` / ``repetition_detected`` truncation.
      ``text`` holds the PARTIAL JSON, which is the whole point: every ``"<id>": {...}`` pair
      that closed before the cut is an intact, schema-valid extraction the caller can salvage
      (:func:`km.claims.prompt.salvage_truncated_envelope`). The old
      :func:`_generate_or_none` threw this body away, which is how one oversized chunk cost a
      document its other 500-900 valid claims.
    * ``(None, True)`` — a context-overflow 400 (``_is_context_overflow_400``): vLLM rejected
      the request outright, so there is NO body to salvage and the caller must bisect.

    OI-980: with :data:`_REQUOTE_EXT_KEY` in ``ext`` the passage is sent with its curly quotes swapped and the answer
    is swapped back before it is translated.

    ``overflow_retry`` (a SINGLETON request — nothing left to bisect; s144-outbudget review m1/m2): a context-overflow
    400 is retried ONCE at the budget the engine's own prompt count allows
    (``output_budget.budget_after_overflow``; fallback: the budget less the margin). The first 400 is counted in
    ``overflow_retries`` (not as a truncation); only a second overflow is the truncation above.

    A non-overflow error still raises (unchanged). ``truncation_failures`` is bumped on EVERY
    truncation, including one salvage fully recovers from: a batch that truncated is a real
    degradation and must stay visible in the Track-3 per-pass telemetry
    (``extraction_passes.truncation_failures``) and in Gate C's inputs.
    """
    body = _extract_extra_body(ext)
    # D-378 unit-indexed mode (DARK): the request becomes the unit-indexed one at THIS boundary (the schema built from
    # the claim definition production's body carries; a repair re-sends the original request) and the answer is
    # translated back into production's envelope below, so validate / repair / bisect / staging stay production's.
    unit_ctx = ext.get(_UNIT_CTX_EXT_KEY)
    unit_ids: list[str] = []
    if unit_ctx is not None:
        messages, body, unit_ids = unit_extract.unit_request(messages, body, unit_ctx)
        skipped = unit_extract.empty_answer(unit_ids, unit_ctx)
        if skipped is not None:
            # D-383 m1: no unit to ask about in any chunk of the request — no call (the pilot's skip)
            counters["unit_requests_skipped"] = counters.get("unit_requests_skipped", 0) + 1
            return skipped, False
    swap = (
        unit_extract.quote_swap(messages, body, every=False)
        if unit_extract.quote_stand_ins(ext)
        else None
    )
    if ext.get(_REQUOTE_EXT_KEY):
        first, swap = swap, unit_extract.quote_swap(messages, body, every=True)
        if swap is None or (first and first.messages(messages) == swap.messages(messages)):
            return None, True  # nothing (more) to swap: no call, the first answer's failure stands
    elif swap is not None:
        counters[_QUOTE_STAND_INS] = counters.get(_QUOTE_STAND_INS, 0) + 1
    if swap is not None:
        messages = swap.messages(messages)
    budget = max_tokens
    for attempt in (0, 1):
        try:
            raw, finish_reason, stop_reason = llm.generate_verbose(
                messages,
                model=ext["endpoint"],
                max_tokens=budget,
                temperature=float(ext["temperature"]),
                # OI-798: thinking stated OFF at the call (the census pin reads this segment); the helper carries the
                # same key, so the merge is a no-op on the wire.
                extra_body={**body, **thinking_kwargs(False)},
                read_timeout_s=float(ext["llm_read_timeout_s"]),
                # D-IMPL-13's empty-"length" defense retries ONCE at 2x max_tokens. max_tokens is
                # already the request's whole remaining window (R-144-15), so any doubling would
                # overflow it: the retry is capped at this request's own budget.
                max_retry_tokens=budget,
            )
            break
        except Exception as exc:  # noqa: BLE001
            if not _is_context_overflow_400(exc):
                raise
            retry = (
                output_budget.budget_after_overflow(
                    ext, budget, context_overflow_prompt_tokens(exc)
                )
                if overflow_retry and attempt == 0
                else None
            )
            if retry is None:
                counters["truncation_failures"] += 1
                _note_trunc_event()
                return None, True
            # ``.get`` + assign: a bare-dict caller (eval adapters, older tests) may predate the key
            counters["overflow_retries"] = counters.get("overflow_retries", 0) + 1
            logger.warning(
                "extract: singleton context-overflow 400 at max_tokens %d; retrying once at %d "
                "(engine-reported prompt %s)",
                budget,
                retry,
                context_overflow_prompt_tokens(exc),
            )
            budget = retry
    else:  # pragma: no cover — the loop always breaks or returns
        raise AssertionError("unreachable")
    if finish_reason == "length" or stop_reason == "repetition_detected":
        counters["truncation_failures"] += 1
        _note_trunc_event()
        if overflow_retry and stop_reason == "repetition_detected":  # a passage asked ALONE looped
            counters[_LOOPED_ALONE] = counters.get(_LOOPED_ALONE, 0) + 1
        # unit-indexed: nothing is salvaged from a cut answer (it is not production's envelope) — the caller bisects
        return ("" if unit_ctx is not None else swap.restore(raw) if swap and raw else raw), True
    if swap is not None:
        raw = swap.restore(raw)
    if unit_ctx is not None:
        raw = unit_extract.translate_answer(raw, unit_ids, unit_ctx, counters)
    return raw, False


def _generate_or_none(
    llm: ExtractorLLM,
    ext: dict,
    messages: list[dict],
    max_tokens: int,
    counters: dict,
    *,
    overflow_retry: bool = False,
) -> str | None:
    """One guarded extractor generation that SWALLOWS a truncated body. Returns the raw
    text, or None when the batch is too big / truncated / looped — a context-overflow 400
    (``_is_context_overflow_400``), ``finish_reason == "length"``, or a
    ``repetition_detected`` abort — so the caller BISECTS. A non-overflow error raises.

    Thin projection of :func:`_generate_batch` (ONE generation implementation, so the two
    paths cannot drift on request shape, timeout or the D-IMPL-13 retry cap). Retained for
    the REPAIR generation, where there is nothing to salvage: a repair response is a whole
    re-emission of the same envelope, so a truncated repair body would salvage the same
    chunk objects the FIRST response already offered — re-running salvage there could only
    re-count chunks the caller has already accounted for. The first generation now goes
    through :func:`_generate_batch` directly (see :func:`_run_batch`)."""
    raw, truncated = _generate_batch(
        llm, ext, messages, max_tokens, counters, overflow_retry=overflow_retry
    )
    return None if truncated else raw


def _repair_output_budget(
    repair_messages: list[dict], ext: dict, est_prompt: int | None = None
) -> int:
    """max_tokens for the REPAIR request, budgeted against the (larger) repair prompt — it
    appends the model's prior output + a repair instruction, so reusing the original batch
    budget overflows the window. char/4 estimate under the same margin; the window alone
    like ``_batch_output_budget`` (owner ruling R-144-15: no fixed cap).

    Floored at ``max_tokens_per_batch``, NOT at 1 (2026-07-26), and deliberately NOT clamped
    to the window: a floor of 1 hands ``max_tokens=1`` to the model, which returns
    ``finish_reason="length"`` and is booked as a ``truncation_failure`` — a SELF-INFLICTED
    gate hit that gets likelier as prior outputs grow (the repair prompt carries the whole
    previous generation). Overflowing instead to a CONTAINED context-overflow 400 → bisect
    (``_generate_or_none``'s guard) is strictly better: the batch splits and retries rather
    than burning a fabricated truncation. The char/4 estimate undercounts token-dense and
    non-Latin text; an under-estimate past the margin is that same contained 400.

    ``est_prompt`` (s144-outbudget review m1) = the batch's OWN prompt estimate (``_batch_prompt_estimate``: chunker
    token counts + head + markers). Given it, the repair prompt is that + the prior output at a conservative
    ``len // 2`` (JSON quoting the chunk text is token-dense) + the repair instruction at char/4 — never the whole
    prompt at char/4. Without it (bare callers) the old char/4 over every message stands.
    """
    if est_prompt is not None:
        prior = next(
            (str(m.get("content", "")) for m in repair_messages if m.get("role") == "assistant"), ""
        )
        instruction = str(repair_messages[-1].get("content", "")) if repair_messages else ""
        est = int(est_prompt) + len(prior) // 2 + len(instruction) // 4
        return max(int(ext["max_tokens_per_batch"]), output_budget.output_ceiling(ext) - est)
    est_prompt = sum(len(m.get("content", "")) for m in repair_messages) // 4
    if ext.get(_UNIT_CTX_EXT_KEY) is not None:
        # unit-indexed: the repair re-sends the numbered original request; count its markers conservatively on top of
        # their char/4 share (the same rule as _marker_tokens, read off the rendered text)
        est_prompt += unit_extract.MARK_TOKENS_EST * sum(
            len(_UNIT_MARK_RE.findall(str(m.get("content", "")))) for m in repair_messages
        )
    return max(int(ext["max_tokens_per_batch"]), output_budget.output_ceiling(ext) - est_prompt)


#: a rendered unit marker (``unit_extract.MARK``)
_UNIT_MARK_RE = re.compile(r"\[\[u\d+\]\] ")


#: XBATCH 6B — the request kinds an extract unit names: the top-level batch, the re-query of a
#: salvage's missing chunks, a bisected half (truncation), a singleton retried after a clean-but-
#: unusable multi-chunk response (R-122-17 schema split), the schema repair-once retry, and the retry of
#: a passage that looped when it was asked alone (OI-980).
UNIT_KINDS = ("top", "requery", "bisect", "split", "repair", "requote")


def _unit_tag(phase: int, batch_index: int, batch: list[dict], kind: str) -> str:
    """XBATCH 6B (session 120, R-120-4): the ledger work unit of ONE extract request.

    ``extract:p<phase>:b<top-level batch index>:n<chunks in this request>:<kind>`` plus, for any
    request that is NOT the top-level batch, ``:s<seq,seq,...>`` — the chunks' integer ``seq``
    (never text). The planner is deterministic, so ``p``/``b`` resolve to the top-level batch's
    chunks offline; a sub-request names its own subset. A chunk dict without an integer ``seq``
    (an eval adapter's own shape) drops the list rather than invent one.
    """
    # A raise on the generation path is deliberate (review r1 NIT-2): ``kind`` is always an
    # internal literal of this module (top/requery/bisect/split/repair/requote), so an unknown one is a
    # PROGRAMMER error caught by the unit test, never a runtime telemetry fault — the module's
    # "telemetry never breaks a model call" rule covers ledger I/O, not a wrong call site.
    if kind not in UNIT_KINDS:
        raise ValueError(f"extract unit kind {kind!r} not in {UNIT_KINDS}")
    tag = f"{gateway_ledger.EXTRACT_UNIT_PREFIX}p{phase}:b{batch_index}:n{len(batch)}:{kind}"
    if kind != "top":
        seqs = [c.get("seq") for c in batch]
        if seqs and all(isinstance(q, int) and not isinstance(q, bool) for q in seqs):
            tag += ":s" + ",".join(str(q) for q in seqs)
    return tag


def _unit_block(unit: Callable[[str], str] | None, kind: str):
    """``request_unit`` for ``kind`` when the caller supplied a unit, else a no-op — never
    ``request_unit(None)``, which would clobber an OUTER caller's unit (an eval driver's)."""
    if unit is None:
        return contextlib.nullcontext()
    return gateway_ledger.request_unit(unit(kind))


def _run_batch(
    llm: ExtractorLLM,
    ext: dict,
    messages: list[dict],
    counters: dict,
    max_tokens: int,
    heartbeat: Callable[[], None] | None = None,
    *,
    unit: Callable[[str], str] | None = None,
    kind: str = "top",
    est_prompt: int | None = None,
    singleton: bool = False,
) -> dict | None:
    """One batch: generate → (on truncation) SALVAGE the complete chunks → else validate →
    repair-once.

    ``est_prompt`` = the batch's own prompt estimate (sizes the repair budget); ``singleton`` = a one-chunk request,
    whose context-overflow 400 (first call or repair) is retried once at the engine-reported budget (review m1/m2).

    ``max_tokens`` is the per-request output budget (the remaining window —
    ``_batch_output_budget``, R-144-15), so ``finish_reason=="length"`` now
    means the batch's claims JSON would exceed that large budget: genuinely rare, handled
    by the caller's bisection.
    Returns a parsed envelope (``{"chunks": {...}}``) — POSSIBLY PARTIAL — or ``None``.
    Callers MUST treat the returned envelope's key set as the batch's COVERAGE set, not as
    an authoritative answer for every chunk sent (see ``_extract_batch_bisecting``), and a
    ``None`` on a CLEAN finish (schema-invalid after repair, or an empty body) as "this request
    was unusable", never as "every chunk in it failed" — ``_extract_batch_bisecting`` retries a
    multi-chunk one chunk by chunk (R-122-17) before charging anything. Two
    DISTINCT failure modes stay separable in the counters:

    * **truncation / repetition** — ``finish_reason=="length"`` (output cut mid-object) or
      ``stop_reason=="repetition_detected"`` (vLLM aborted a degenerate loop), OR a
      context-overflow 400 (``_is_context_overflow_400``). A same-size repair retry would
      re-truncate — pure waste — so we still DO NOT repair. But we no longer throw the body
      away: :func:`km.claims.prompt.salvage_truncated_envelope` decodes the ``"<id>": {...}``
      pairs that fully CLOSED before the cut, and every one of them is a complete,
      schema-valid extraction. Those are counted (``salvaged_chunks``) and returned as a
      PARTIAL envelope so the caller keeps them and re-queries only the rest. When nothing is
      recoverable (cut inside the first chunk, a degenerate loop, or an overflow 400 with no
      body at all) we return ``None`` and the caller bisects the whole batch, exactly as
      before. ``truncation_failures`` is bumped either way — a truncation is a real
      degradation even when salvage keeps every claim.
    * **schema error on a COMPLETE response** (``finish_reason=="stop"``) — a
      genuinely malformed-but-whole envelope: the existing repair-once path.

    The gateway REWRITES a repetition abort's ``finish_reason`` to ``"stop"``, so
    the truth is read via ``generate_verbose`` (``llm._finish_signals``), never the
    top-level finish_reason alone.

    Provenance (invariant 1) is untouched: a salvaged chunk's claims are handed to the
    UNCHANGED ``_stage_claim`` → ``ground_claim`` path in ``extract_chunks``, so a salvaged
    claim that does not resolve byte-exactly to its raw span is dropped like any other. No
    new claim-admission path exists.

    XBATCH 6B: ``unit(kind)`` names the ledger work unit of each generation — the first under
    ``kind``, the repair-once retry under ``"repair"``. It is set HERE, on the thread that makes
    the call (a fan-out worker thread), because a ContextVar set on the calling thread never
    reaches a ``run_fanout`` pool thread. It is ledger metadata only: the request body is
    unchanged.
    """
    before_trunc, before_loops = counters["truncation_failures"], counters.get(_LOOPED_ALONE, 0)
    with _unit_block(unit, kind):
        raw, truncated = _generate_batch(
            llm, ext, messages, max_tokens, counters, overflow_retry=singleton
        )
    if (
        singleton
        and ext.get(_UNIT_CTX_EXT_KEY) is not None
        and counters.get(_LOOPED_ALONE, 0) > before_loops
    ):
        # OI-980: a passage asked ALONE looped. The same request loops again in most readings, so it is asked once
        # more with its curly quotes swapped (unit_extract.quote_swap says why). Answered, it is an answer like any
        # other and no truncation; not answered, the ONE failure of the first request stands.
        if heartbeat is not None:
            heartbeat()
        ext = {**ext, _REQUOTE_EXT_KEY: True}  # its schema repair re-sends the same request
        with _unit_block(unit, "requote"):
            raw, truncated = _generate_batch(
                llm, ext, messages, max_tokens, counters, overflow_retry=True
            )
        counters["truncation_failures"] = before_trunc + (1 if truncated else 0)
        if not truncated:
            counters[_LOOPS_REQUOTED] = counters.get(_LOOPS_REQUOTED, 0) + 1
    if truncated:
        if raw is None:
            return None  # context-overflow 400: no body exists to salvage
        recovered = salvage_truncated_envelope(raw).get("chunks", {})
        if not recovered:
            return None
        # ``.get`` + assign, not ``+=``: a bare-dict caller (the eval adapters and the
        # older unit tests construct their own counters) may predate this key, and a
        # salvage must never KeyError the stage. The fan-out's local counters seed it
        # explicitly so the additive merge in extract_chunks still carries it up.
        counters["salvaged_chunks"] = counters.get("salvaged_chunks", 0) + len(recovered)
        return {"chunks": recovered}
    if raw is None:
        return None
    # Session 27: the post-parse validator follows the SAME world predicate as the wire
    # schema (World G constrained, World V / flags-off base) — and so does the repair
    # retry below, which re-emits the same envelope (§1.2: the repair path inherits the
    # constrained schema in World G).
    scope_constrained = _scope_constrained(ext)
    # Session 146 B1 (ADOPT-XP2A: the lever's variant too): a prompt-variant call validates its TRANSLATED envelope
    # against the variant's envelope schema (production's plus the variant's staged keys); every other call reads
    # production's validator, unchanged.
    validate = _envelope_validator(ext)
    try:
        return validate(raw, scope_constrained=scope_constrained)
    except ExtractorOutputError as first:
        counters["repair_retries"] += 1
        repair = [*messages, {"role": "assistant", "content": raw}, _repair_message(first.errors)]
        # The repair prompt appends the model's prior output + a repair instruction, so it
        # is LARGER than the original — reusing max_tokens would push prompt + max_tokens
        # past the window (ContextWindowExceededError). Budget it against the repair prompt,
        # and guard it exactly like the first call so a residual overflow BISECTS at the
        # caller instead of crashing the whole doc's extract stage.
        #
        # Second full generation for this batch (repair-once). Beat first: without it the
        # batch's no-heartbeat window is ~2x llm_read_timeout_s, and the reaper measures
        # staleness from claimed_at (core.py:429-455). Throttled to 60 s, so nearly free.
        # ``heartbeat`` is None on worker threads (fan-out) — only the calling thread beats.
        if heartbeat is not None:
            heartbeat()
        with _unit_block(unit, "repair"):
            raw2 = _generate_or_none(
                llm,
                ext,
                repair,
                _repair_output_budget(repair, ext, est_prompt),
                counters,
                overflow_retry=singleton,
            )
        if raw2 is None:
            return None
        try:
            return validate(raw2, scope_constrained=scope_constrained)
        except ExtractorOutputError:
            return None


def _extract_batch_bisecting(
    llm: ExtractorLLM,
    ext: dict,
    batch: list[dict],
    render: Callable[[list[dict]], list[dict]],
    head_len: int,
    counters: dict,
    results: dict,
    repair_by_id: dict,
    heartbeat: Callable[[], None] | None,
    *,
    unit_key: tuple[int, int] | None = None,
    kind: str = "top",
    lone_truncated: set[str] | None = None,
) -> None:
    """Run one batch, record the chunks it COVERED, re-query ONLY the still-missing ones.

    Each request sends the remaining window (R-144-15: no fixed cap) as its
    output budget (``_batch_output_budget``), so ``finish_reason=="length"`` means the
    batch's claims JSON would exceed that large budget — genuinely rare. Three outcomes:

    * **clean parse** — the envelope is AUTHORITATIVE for the whole batch (see B4 below).
    * **truncation that SALVAGED some chunks** — ``_run_batch`` returns a PARTIAL envelope.
      Those chunks are done; re-query ONLY the missing subset. This is the whole point of
      Track 1: a recovered chunk is never re-run, and one oversized chunk no longer costs the
      batch (nor, via ``json_validity``, the document) its other claims.
    * **truncation that salvaged nothing** — SPLIT the batch and re-extract each half (a
      smaller sub-batch has a smaller prompt AND less claim output, so it fits).
    * **clean but unusable** (R-122-17, OI-596) — a MULTI-chunk request that did not truncate but
      returned nothing usable (schema-invalid after repair-once, or an empty body): retry EACH
      chunk ALONE (kind ``split``), so only a chunk that fails by itself is charged its one
      json_failure and its batch-mates keep their claims. A size problem shrinks with size (halve);
      a content problem does not, so the schema split goes straight to singletons.

    Quality-safe because extraction is per-chunk independent (the envelope is keyed by
    ``chunk_id``; shared ``known_*`` context is passed identically to every sub-batch and
    every re-query). A SINGLE chunk that still truncates is a genuine anomaly — it settles as
    ONE ``truncation_failures`` / json_failure for that one chunk, never the whole batch. A
    ``repetition_detected`` abort re-aborts at every size, so it settles the same way rather
    than looping the split, after ONE retry with the passage's curly quotes swapped
    (:func:`_run_batch`, OI-980).

    **B4 — a missing id is only a failure on a TRUNCATED/unparsed response.** The output
    schema does not require every chunk id, so an id a CLEAN response omitted is a valid
    zero-claim extraction and is default-filled exactly as before. A truncated response's
    missing ids are NOT default-filled: inventing an empty result for a chunk we never got
    back would silently erase its claims instead of re-querying it.

    **B1 — the ``truncation_failures`` rollback lives ONLY in the bisect branch.** The halves
    re-account for their own truncation there, so a lone terminal chunk keeps exactly ONE
    truncation_failure. A truncation that SALVAGED is never rolled back: it genuinely happened
    and must stay visible in the Track-3 per-pass telemetry even though the claims survived.

    XBATCH 6B: ``unit_key`` = ``(phase, top-level batch index)``; with it every request this
    subtree issues carries a ledger unit (:func:`_unit_tag`) naming its ``kind`` — ``top`` here,
    ``requery`` / ``bisect`` / ``split`` on the recursion. None (eval adapters, older tests) books
    no unit.
    """
    unit: Callable[[str], str] | None = None
    if unit_key is not None:
        phase_, index_ = unit_key
        unit = functools.partial(_unit_tag, phase_, index_, batch)

    before_trunc = counters["truncation_failures"]
    before_repairs = counters["repair_retries"]
    max_tokens = _batch_output_budget(batch, head_len, ext)
    parsed = _run_batch(
        llm,
        ext,
        render(batch),
        counters,
        max_tokens,
        heartbeat,
        unit=unit,
        kind=kind,
        est_prompt=_batch_prompt_estimate(batch, head_len, ext),
        singleton=len(batch) == 1,
    )
    if heartbeat is not None:
        heartbeat()
    truncated = counters["truncation_failures"] > before_trunc
    batch_repairs = counters["repair_retries"] - before_repairs

    # (B4) CLEAN parse: authoritative for the whole batch — default-fill an omitted id.
    if parsed is not None and not truncated:
        envelope = parsed.get("chunks", {})
        for c in batch:
            results[c["id"]] = envelope.get(
                c["id"], {"entities": [], "relations": [], "claims": []}
            )
            repair_by_id[c["id"]] = batch_repairs
        return

    # TRUNCATED (``parsed`` is a PARTIAL salvage envelope, or None), or a clean-but-
    # unparseable None: coverage is ONLY the ids actually returned. Everything else must be
    # re-queried or bisected — never default-filled.
    envelope = (parsed or {}).get("chunks", {})
    covered = [c for c in batch if c["id"] in envelope]
    missing = [c for c in batch if c["id"] not in envelope]
    for c in covered:
        results[c["id"]] = envelope[c["id"]]
        repair_by_id[c["id"]] = batch_repairs
    if not missing:
        return  # salvage covered the whole batch

    if truncated and covered:
        # Salvage recovered PART of the batch -> re-query ONLY the missing chunks. The batch
        # strictly shrinks (covered is non-empty), so the recursion terminates.
        _extract_batch_bisecting(
            llm,
            ext,
            missing,
            render,
            head_len,
            counters,
            results,
            repair_by_id,
            heartbeat,
            unit_key=unit_key,
            kind="requery",
            lone_truncated=lone_truncated,
        )
        return

    # Split only a genuine size truncation (finish_reason == "length"), never a repetition
    # abort. _run_batch counts both as truncation_failures and does not surface stop_reason,
    # so we bisect any multi-chunk truncation and let a persistent single-chunk failure
    # settle it (a repetition loop re-aborts at every size).
    if truncated and len(batch) > 1:
        counters["truncation_failures"] = before_trunc  # (B1) the halves account for themselves
        mid = len(batch) // 2
        _extract_batch_bisecting(
            llm,
            ext,
            batch[:mid],
            render,
            head_len,
            counters,
            results,
            repair_by_id,
            heartbeat,
            unit_key=unit_key,
            kind="bisect",
            lone_truncated=lone_truncated,
        )
        _extract_batch_bisecting(
            llm,
            ext,
            batch[mid:],
            render,
            head_len,
            counters,
            results,
            repair_by_id,
            heartbeat,
            unit_key=unit_key,
            kind="bisect",
            lone_truncated=lone_truncated,
        )
        return

    # R-122-17 (OI-596, session 125 plan bisect): a MULTI-chunk request whose own calls did NOT
    # truncate came back clean but UNUSABLE — schema-invalid after the repair-once retry, or an
    # empty body (the empty-body arm extends the ruling's "fails schema validation AND repair" by
    # citation: "a batch that fails ... is split ... so only the chunk that really fails is
    # charged"). Retry EACH missing chunk ALONE (singletons — the ruling's "retried individually";
    # at batch <= 4 never dearer than halving), so only the chunk that really fails is charged and
    # its batch-mates keep their claims. Here ``parsed`` is None, so ``missing`` is the whole batch.
    # A singleton cannot split again (len 1), so the recursion is ONE extra level. No truncation
    # event is noted (dense_batch_shrink's inputs are untouched) and no counter key is added; a
    # singleton's timeout / non-overflow error RAISES out of _generate_batch exactly as any other
    # request's (a timeout is never a charged chunk). Each singleton gets its own repair-once.
    if not truncated and len(missing) > 1:
        seqs = [c.get("seq") for c in missing]
        logger.warning(
            "schema split: batch n=%d seqs=%s -> singletons",
            len(missing),
            ",".join(str(q) for q in seqs if isinstance(q, int) and not isinstance(q, bool)),
        )
        for c in missing:
            _extract_batch_bisecting(
                llm,
                ext,
                [c],
                render,
                head_len,
                counters,
                results,
                repair_by_id,
                heartbeat,
                unit_key=unit_key,
                kind="split",
                lone_truncated=lone_truncated,
            )
        return

    # A single chunk that still truncates (its ONE truncation_failure is NOT rolled back), or
    # a clean-but-unparseable None response on a SINGLE chunk (R-122-17 splits a multi-chunk
    # one above): settle the still-missing chunks as json_failures, one each. Region-degrade for
    # these is decided later, in commit. A chunk that TRUNCATED ALONE (R-122-44 / OI-583) is
    # also FLAGGED in ``lone_truncated`` (when the caller asked) so the per-batch rule can record
    # it durably in documents.meta.extract_batch_shrink — the residual truncation is then
    # discoverable, not silently settled.
    # ⚠ The flag fires for ANY terminal singleton truncation, not only density-driven ones:
    # an R-122-17 schema-split singleton ("split" kind) that truncates is flagged too — that is
    # consistent with R-122-44's "a chunk that truncates alone is split or flagged", but
    # flagged_chunks may therefore include a chunk whose truncation was not batch-density-driven.
    counters["json_failures"] += len(missing)
    if truncated and len(batch) == 1 and lone_truncated is not None:
        lone_truncated.update(c["id"] for c in missing)
    for c in missing:
        results[c["id"]] = None
        repair_by_id.setdefault(c["id"], batch_repairs)


def _ws_insensitive_locate(chunk_text: str, quote: str) -> tuple[int, int] | None:
    """Locate ``quote`` in ``chunk_text`` ignoring whitespace-run differences.

    Live-E2E take-4 finding: EVERY grounding failure sampled was whitespace-only —
    the source chunks are hard-line-wrapped and the model collapses newlines to
    spaces when quoting. Both strings are normalized by collapsing every
    whitespace run to one space (with an index map back to the original text);
    only a UNIQUE normalized match is adopted. The CALLER must then replace the
    claim's quote with the exact original slice, so the provenance invariant
    ``canon[start:end] == quote`` stays byte-exact — the model's re-wrapped quote
    only serves to LOCATE the span, never to represent it.
    """
    norm_chars: list[str] = []
    index_map: list[int] = []  # norm position -> original position
    in_ws = False
    for i, ch in enumerate(chunk_text):
        if ch.isspace():
            in_ws = True
            continue
        if in_ws and norm_chars:
            norm_chars.append(" ")
            index_map.append(i)  # space maps to the char AFTER the run (unused edge)
        in_ws = False
        norm_chars.append(ch)
        index_map.append(i)
    norm_text = "".join(norm_chars)
    norm_quote = " ".join(quote.split())
    if not norm_quote:
        return None
    first = norm_text.find(norm_quote)
    if first == -1 or norm_text.find(norm_quote, first + 1) != -1:
        return None
    start = index_map[first]
    last_norm = first + len(norm_quote) - 1
    end = index_map[last_norm] + 1
    return start, end


def _ws_stripped_locate(chunk_text: str, quote: str) -> tuple[int, int] | None:
    """Locate ``quote`` in ``chunk_text`` tolerating whitespace the model DROPPED.

    Last-resort recovery tier — reached only after exact grounding, the unique
    ``str.find``, AND the one-space :func:`_ws_insensitive_locate` have all failed.
    GOST's narrow, justified PDF layout puts hard line-wraps MID-WORD, which canon
    faithfully preserves as ``\\n\\n`` block separators (``parse.py``). The model
    reads the split word as one token and quotes it CLOSED to zero width (canon
    ``специфи\\n\\nкациям`` → model ``спецификациям``). :func:`_ws_insensitive_locate`
    maps every whitespace run to exactly ONE space on both sides, so it recovers a
    quote that wrote ONE space where canon has whitespace, but NOT one that wrote
    ZERO — hence this tier (OI-77 diagnosis, ~14% of clean-RU grounding failures).

    ALL whitespace is stripped from both strings (an index map carries each surviving
    char back to its original ``chunk_text`` offset); only a UNIQUE stripped match is
    adopted — a non-unique match is ambiguous and returns ``None`` so the caller DROPS
    the claim (current conservative behaviour). Scope is strictly the single chunk,
    which bounds the ambiguity (the diagnostic showed chunk-scoped has 0 ambiguous
    cases, unscoped has 2). Like :func:`_ws_insensitive_locate`, the CALLER must then
    replace the claim's quote with the exact original slice, so the provenance
    invariant ``canon[start:end] == quote`` stays byte-exact — the stripped quote only
    serves to LOCATE the span, never to represent it (the original slice keeps the
    ``\\n\\n``).
    """
    strip_chars: list[str] = []
    index_map: list[int] = []  # stripped position -> original position
    for i, ch in enumerate(chunk_text):
        if ch.isspace():
            continue
        strip_chars.append(ch)
        index_map.append(i)
    strip_text = "".join(strip_chars)
    strip_quote = "".join(ch for ch in quote if not ch.isspace())
    if not strip_quote:
        return None
    first = strip_text.find(strip_quote)
    if first == -1 or strip_text.find(strip_quote, first + 1) != -1:
        return None
    start = index_map[first]
    last = first + len(strip_quote) - 1
    end = index_map[last] + 1
    # F1 guard (session-8 review): the diagnosed class is MID-WORD hard-wraps — whitespace runs
    # CONTAINING A NEWLINE that the model closed to zero width. Stripping ALL whitespace is broader
    # than that: it would also ground a plain-space closure ("10 15" -> quote "1015"; "the rapist"
    # -> quote "therapist") to the wrong span/fact. So only accept a run the model CLOSED (the quote
    # has no whitespace between the same two matched chars) if it contains a newline; runs the model
    # KEPT as whitespace are fine (e.g. "специфи\n\nкациям заказчика" keeps the space before
    # "заказчика"). Legit recovery costs zero recall; the space-only false recoveries are rejected.
    q_index_map = [i for i, ch in enumerate(quote) if not ch.isspace()]
    for p in range(first, last):
        c_gap = chunk_text[index_map[p] + 1 : index_map[p + 1]]
        if not c_gap:  # matched chars are adjacent in the chunk — nothing was closed here
            continue
        q = p - first
        q_gap = quote[q_index_map[q] + 1 : q_index_map[q + 1]]
        model_kept_ws = any(ch.isspace() for ch in q_gap)
        if not model_kept_ws and "\n" not in c_gap and "\r" not in c_gap:
            return None  # model closed a NEWLINE-FREE whitespace run -> not the hard-wrap class
    return start, end


#: OI-208 fold classes. Quote marks are DROPPED (the measured defect is drop-or-swap, so
#: mapping them to a single token would still miss the drop half); dash variants are folded
#: to ASCII ``-`` (a swap, never a drop, so a dash cannot close a word gap).
_FOLD_QUOTE_MARKS = "“”„‟«»‘’‚‛‹›\"'`ʼ′″"
_FOLD_DASHES = "—–−‒―‐‑"
#: A Wikipedia/PDF reference marker: ``[1]``…``[999]``. Dropped only when it is not glued to
#: an alphanumeric continuation — see :func:`_punct_fold_view`.
_FOLD_REF_MARKER = re.compile(r"\[\d{1,3}\]")
#: The reference-row parentheticals the model elides: a bare format tag or a bracketed URL.
#: The leading whitespace is part of the match so the drop is TRANSPARENT to the
#: whitespace-run collapsing — canon ``Powerplant (PDF).`` must fold to ``Powerplant.``,
#: matching the model's quote, not to ``Powerplant .``.
_FOLD_PARENTHETICAL = re.compile(r"\s*\((?:PDF|HTML|DOC|DOCX|https?://[^)\s]*)\)", re.IGNORECASE)
#: FA-1b.2 (Farsi DESIGN §2.1.7 (b), §2.2; plan r2 A1): zero-width characters the view DROPS,
#: index-mapped like every other drop. U+200C ZWNJ (canon keeps it in Arabic-script runs, a
#: model quote often omits it) and the bidi marks LRM / RLM / ALM (kept in canon under both bidi
#: rules; they are invisible, and a model quote drops them). The embeddings / overrides /
#: isolates (``fa_fold.BIDI_CONTROLS``) are NOT in this set. The census ruled Rule S (OI-851,
#: 2026-11-11: 0 of 1,224 existing documents carry one), so typography strips them and canon
#: never holds one; whether this view should also drop them from a QUOTE (a quote-only class,
#: as the F0 views do) is not ruled. Zero-width, so a drop can never close a visible gap.
_FOLD_ZERO_WIDTH_DROP: frozenset[str] = frozenset({fa_fold.ZWNJ}) | fa_fold.BIDI_MARKS


def _punct_fold_view(text: str) -> tuple[str, list[int]]:
    """Folded view of ``text`` + a position map back to exact offsets in ``text``.

    OI-208. The fold is deliberately narrow — every class is one the D-IMPL-142 reviewer
    MEASURED on the a0/a3 grounding failures, and every one of them either DROPS a
    character or SUBSTITUTES one character for one character, so the map stays strictly
    increasing and a folded match maps back to a contiguous, byte-exact slice of ``text``:

    * whitespace runs → ONE space (same as :func:`_ws_insensitive_locate`; never zero —
      see the newline-guard note in :func:`_punct_fold_locate`);
    * typographic/ASCII quote marks → dropped;
    * dash variants (em/en/minus/figure/horizontal/non-breaking-hyphen) → ``-``;
    * ``[n]`` reference markers → dropped, unless glued to an alphanumeric continuation
      (``10[1]5`` must not become ``1015`` — that would fabricate a number);
    * ``(PDF)`` / ``(https://…)`` reference parentheticals → dropped.
    * U+200C ZWNJ and the bidi marks (``_FOLD_ZERO_WIDTH_DROP``) → dropped (FA-1b.2).

    ``index_map[i]`` is the offset in ``text`` of the character that produced folded
    character ``i``. Dropped characters get no entry, which is exactly why the caller may
    only ever use ``index_map`` to bound a slice of the ORIGINAL text — a slice that
    re-includes everything dropped in the middle.
    """
    folded: list[str] = []
    index_map: list[int] = []
    i = 0
    n = len(text)
    in_ws = False
    while i < n:
        marker = _FOLD_REF_MARKER.match(text, i)
        if marker is not None and not (marker.end() < n and text[marker.end()].isalnum()):
            i = marker.end()
            continue
        paren = _FOLD_PARENTHETICAL.match(text, i)
        if paren is not None and not (paren.end() < n and text[paren.end()].isalnum()):
            # Review F1: same not-glued-to-alnum guard as the [n] marker. Without it the
            # \s* prefix lets the drop close a word gap to ZERO width ("the (PDF)rapist"
            # -> "therapist") or validate a fabricated number ("10 (https://x)5" -> "105").
            i = paren.end()
            continue
        ch = text[i]
        if ch in _FOLD_ZERO_WIDTH_DROP:
            i += 1  # FA-1b.2: transparent to the whitespace-run state (in_ws is untouched)
            continue
        if ch.isspace():
            in_ws = True
            i += 1
            continue
        if ch in _FOLD_QUOTE_MARKS:
            # Review F4: never drop a quote mark BETWEEN digits (feet-inches notation:
            # 5'10\" — dropping would fabricate a number). Neighbors are judged on the
            # ORIGINAL text, so a spaced 10" 5 is unaffected.
            if 0 < i and i + 1 < n and text[i - 1].isdigit() and text[i + 1].isdigit():
                pass  # keep it literal; fall through to emit
            else:
                i += 1
                continue
        if in_ws and folded:
            folded.append(" ")
            index_map.append(i)  # the space maps to the char AFTER the run (unused edge)
        in_ws = False
        folded.append("-" if ch in _FOLD_DASHES else ch)
        index_map.append(i)
        i += 1
    return "".join(folded), index_map


def _punct_fold_locate(chunk_text: str, quote: str) -> tuple[int, int] | None:
    r"""Locate ``quote`` in ``chunk_text`` tolerating PUNCTUATION near-misses (OI-208).

    Reached only after exact ``str.find`` and BOTH whitespace tiers have failed — they are
    cheaper and cover the common case, and this tier must not re-litigate a span they
    already settled. D-IMPL-142's reviewer classified all 1,388 not-in-canon grounding
    failures on the two A/B floor documents: ≈92–98% are citation/reference rows where the
    model dropped or swapped a quote mark, normalized a dash, or elided a ``[12]`` marker
    or a ``(PDF)``/URL parenthetical. Provenance was never corrupted (``in_gold_region`` = 0
    for all 1,388) — the cost is pure recall, which is what this tier buys back.

    Construction is identical to the ws tiers, so invariant 1 holds by the same argument:
    fold BOTH sides, require a UNIQUE match in the folded view, map the match bounds back
    through the position map, and return offsets into the ORIGINAL text. The caller then
    REPLACES the claim's quote with ``chunk_text[start:end]``, so the persisted quote is a
    byte-exact canon slice and the model's punctuation never enters the store. Non-unique,
    absent, or folds-to-empty → ``None`` → the claim drops exactly as it does today.

    NEWLINE GUARD (``_ws_stripped_locate``'s F1 guard, extract.py) — deliberately NOT
    replicated here, and the reason is structural rather than empirical. That guard exists
    because the stripped tier closes whitespace runs to ZERO width, which lets ``"10 15"``
    ground a quote of ``"1015"`` and ``"the rapist"`` ground ``"therapist"``. This tier
    collapses each whitespace run to ONE space on both sides (the ``_ws_insensitive_locate``
    rule) — pinned by ``test_fold_does_not_close_a_whitespace_run``. ⚠ That rule alone is
    NOT sufficient (review F1, 2026-08-09): the DELETING fold classes can close a gap
    around the whitespace branch entirely — ``[n]`` markers, ``(PDF)``/URL parentheticals
    (whose ``\s*`` prefix swallows the run), and a quote mark between digits. Each
    therefore carries its own not-glued-to-alnum / digit-neighbor guard in
    :func:`_punct_fold_view`; the word-gap safety of this tier rests on THOSE guards, not
    on the one-space rule.

    ACCEPTED RESIDUAL (review F3, recorded): the false-uniqueness guard checks
    ``chunk_text.count(recovered) > 1`` on the RAW text, which is blind to a fold-
    equivalent rival hidden INSIDE a deleted region (e.g. the same token with an en dash
    inside a dropped URL parenthetical). Measured prevalence 0 in 1,868 replay rescues;
    the measured manufactured-uniqueness class (20/463, raw-byte-identical rivals) is
    fully caught. Revisit if a rate-based degradation class (OI-29) ever shows movement.
    """
    folded_text, index_map = _punct_fold_view(chunk_text)
    folded_quote, _ = _punct_fold_view(quote)
    folded_quote = folded_quote.strip()
    if not folded_quote:
        return None
    first = folded_text.find(folded_quote)
    if first == -1 or folded_text.find(folded_quote, first + 1) != -1:
        return None
    start = index_map[first]
    end = index_map[first + len(folded_quote) - 1] + 1
    recovered = chunk_text[start:end]
    # FALSE-UNIQUENESS GUARD (replay finding, eval/tools/oi208_locate_replay.py). Two of the
    # fold classes DELETE canon content — the `[n]` marker and the `(PDF)`/URL parenthetical —
    # so a quote that genuinely occurs several times can become "unique" merely because its
    # rival occurrences sat inside a dropped parenthetical (measured: 20 of 463 a0-r1 rescues,
    # all with slice == quote verbatim, e.g. `eprint.iacr.org` appearing both bare and inside
    # `(https://eprint.iacr.org/…)`). Picking one of those is a coin flip dressed as evidence,
    # which is exactly what every tier of this cascade refuses to do. If the recovered text
    # occurs more than once verbatim in the chunk, the ambiguity is REAL and the fold only
    # hid it — refuse, and let the claim drop as it does today.
    if chunk_text.count(recovered) > 1:
        return None
    return start, end


#: FA-1b.3 word-edge variant switch (Farsi DESIGN §2.2 step 3; TC-FA-2 reports both).
#: ``"refuse"`` (the recommended rule): a ZWNJ with an Arabic letter beyond it is INSIDE a word, so a
#: quote ending before a ZWNJ-attached clitic («کتاب» in «کتاب‌ها») or starting after a ZWNJ prefix
#: («خواهم» in «می‌خواهم») is refused. ``"permit"``: ZWNJ is a permitted word edge (only a letter,
#: a mark or a tatweel next to the edge refuses). Re-ruled on the TC-FA-2 number, never silently.
FaZwnjEdge = Literal["refuse", "permit"]
_FA_ZWNJ_EDGE: FaZwnjEdge = "refuse"
#: The pre-registered minimum needle length, counted on the FOLDED view (DESIGN §2.2 step 5).
_FA_MIN_VIEW_LEN = 8
#: What makes a canonical neighbour "inside a word" (tatweel U+0640 is ``Lm``, so it is in
#: ``ARABIC_LETTER`` already; listed for the reader).
_FA_WORD_INTERNAL: frozenset[str] = fa_fold.ARABIC_LETTER | fa_fold.ARABIC_MN | frozenset({"ـ"})


def _fa_tier_applies(chunk: Mapping[str, Any]) -> bool:
    """The ``_persian_fold_view`` tier's guard (DESIGN §2.2 step 1; F-O11 ruled (a), R-141b-16).

    True for an ``fa`` chunk. A ``mixed`` chunk qualifies only when its paragraph votes (an optional
    ``language_votes`` mapping on the chunk dict; ``und`` / ``foreign`` abstain) give ``fa`` a strict
    majority; a ``mixed`` chunk that carries no votes fails CLOSED. Every other label — ``ar``,
    ``ur``, ``ps``, an EN/RU chunk quoting Arabic — is False, so every non-fa cascade is unchanged.
    """
    language = chunk.get("language")
    if language == "fa":
        return True
    if language != "mixed":
        return False
    votes = chunk.get("language_votes")
    if not isinstance(votes, Mapping):
        return False
    counted = {
        str(code): int(n) for code, n in votes.items() if str(code) not in ("und", "foreign")
    }
    total = sum(counted.values())
    return total > 0 and 2 * counted.get("fa", 0) > total


def _fa_marks_after(text: str, offset: int) -> list[str]:
    """The ``ARABIC_MN`` run directly after ``text[offset]`` (the marks that belong to it)."""
    j = offset + 1
    while j < len(text) and text[j] in fa_fold.ARABIC_MN:
        j += 1
    return sorted(text[offset + 1 : j])


def _fa_inside_token(ch: str) -> bool:
    """A canonical neighbour that continues the token: an Arabic letter, mark or tatweel, or any
    ``isalnum`` character — a digit of ANY class (ASCII, Arabic-Indic, Persian) or a Latin letter, so
    a match never cuts a number (14035 → 1403) or a Latin word (review r1 finding 2)."""
    return ch in _FA_WORD_INTERNAL or ch.isalnum()


def _fa_inside_word_before(text: str, s: int, zwnj_edge: FaZwnjEdge) -> bool:
    if s == 0:
        return False
    prev = text[s - 1]
    if _fa_inside_token(prev):
        return True
    return (
        zwnj_edge == "refuse"
        and prev == fa_fold.ZWNJ
        and s >= 2
        and text[s - 2] in _FA_WORD_INTERNAL
    )


def _fa_inside_word_after(text: str, e: int, zwnj_edge: FaZwnjEdge) -> bool:
    if e >= len(text):
        return False
    nxt = text[e]
    if _fa_inside_token(nxt):
        return True
    return (
        zwnj_edge == "refuse"
        and nxt == fa_fold.ZWNJ
        and e + 1 < len(text)
        and text[e + 1] in _FA_WORD_INTERNAL
    )


def _persian_fold_attempt(
    chunk_text: str, quote: str, *, zwnj_edge: FaZwnjEdge | None = None
) -> tuple[tuple[int, int] | None, str]:
    """The ``_persian_fold_view`` tier with its decision named (DESIGN §2.2 steps 2–5).

    Returns ``((s, e), "located")`` or ``(None, reason)`` with reason one of ``empty`` (the quote
    folds to nothing), ``short`` (view < ``_FA_MIN_VIEW_LEN``), ``absent``, ``ambiguous`` (≥ 2 view
    occurrences), ``glyph_cut`` (the match cuts a presentation form's 1→N expansion),
    ``sub_word`` (an edge falls strictly inside a word or a digit/Latin run under ``zwnj_edge``) or
    ``mark_conflict`` (a canon letter carries explicit harakat and the quote's letter carries a mark
    canon's lacks — the minimal-pair trap عَلِمَ / عُلِّمَ; a quote WITHOUT marks, a canon letter
    without marks, or a quote whose marks are a SUBSET of canon's is never refused by this rule).

    Edge rules: ``s`` is the canonical offset of the first matched view character, so nothing
    before it (a ZWNJ, whitespace, bidi mark or tatweel) is absorbed; ``e`` is one past the last
    matched view character's offset, extended over the ``ARABIC_MN`` marks that follow it and
    nothing else. Neither edge of the returned range is therefore a ZWNJ, whitespace, bidi
    character or tatweel. Canon is never folded: the caller stores ``chunk_text[s:e]``.
    """
    edge: FaZwnjEdge = _FA_ZWNJ_EDGE if zwnj_edge is None else zwnj_edge
    q_view, q_map = fa_fold.fold_view(quote, fa_fold.DELTA_LOCATE)
    if not q_view:
        return None, "empty"
    if len(q_view) < _FA_MIN_VIEW_LEN:
        return None, "short"
    t_view, t_map = fa_fold.fold_view(chunk_text, fa_fold.DELTA_LOCATE)
    first = t_view.find(q_view)
    if first == -1:
        return None, "absent"
    if t_view.find(q_view, first + 1) != -1:
        return None, "ambiguous"
    v_end = first + len(q_view)
    if not fa_fold.view_range_respects_glyphs(t_map, first, v_end):
        return None, "glyph_cut"
    s = t_map[first]
    e = t_map[v_end - 1] + 1
    while e < len(chunk_text) and chunk_text[e] in fa_fold.ARABIC_MN:
        e += 1
    if _fa_inside_word_before(chunk_text, s, edge) or _fa_inside_word_after(chunk_text, e, edge):
        return None, "sub_word"
    for k in range(len(q_view)):
        q_last = k + 1 == len(q_view) or q_map[k + 1] != q_map[k]
        t_last = first + k + 1 == len(t_map) or t_map[first + k + 1] != t_map[first + k]
        if not (q_last and t_last):
            continue
        q_marks = _fa_marks_after(quote, q_map[k])
        t_marks = _fa_marks_after(chunk_text, t_map[first + k])
        if t_marks and set(q_marks) - set(t_marks):
            return None, "mark_conflict"
    return (s, e), "located"


def _persian_fold_locate(
    chunk_text: str, quote: str, *, zwnj_edge: FaZwnjEdge | None = None
) -> tuple[int, int] | None:
    """FA-1b.3 — the LAST locate tier, Persian letter/ZWNJ/digit fold (Farsi DESIGN §2.2).

    A model quoting Persian often writes ي/ك for ی/ک, a space or nothing for a ZWNJ, drops harakat,
    tatweel and bidi marks, or switches the digit class; none of the earlier tiers folds letters, so
    the claim silently failed to ground. This tier builds ``fa_fold.DELTA_LOCATE`` views of both
    sides (F0, then ZWNJ and whitespace deleted, digits folded to ASCII) and adopts only a UNIQUE
    view match of ≥ ``_FA_MIN_VIEW_LEN`` view characters that respects glyph and word edges (see
    :func:`_persian_fold_attempt`). Like every tier, the CALLER replaces the quote with the exact
    canonical slice, so the provenance invariant stays byte-exact. Runs only where
    :func:`_fa_tier_applies` says so; every non-fa cascade never reaches it.
    """
    return _persian_fold_attempt(chunk_text, quote, zwnj_edge=zwnj_edge)[0]


def _locate_quote(chunk_text: str, quote: str, *, fa_tier: bool = False) -> tuple[int, int] | None:
    """Deterministic quote → unique ``(local_start, local_end)`` inside ONE chunk's frame.

    The same recovery ladder ``_stage_claim`` runs on the attributed chunk, minus the
    model-offset step (a cross-attributed claim's offsets index the WRONG chunk, so they
    carry no information): unique ``str.find`` → one-space :func:`_ws_insensitive_locate`
    → :func:`_ws_stripped_locate` → :func:`_punct_fold_locate` (OI-208) → (``fa_tier`` only,
    FA-1b.3) :func:`_persian_fold_locate`. Every tier requires a UNIQUE match; the caller replaces
    the quote with the exact slice, so provenance stays byte-exact. ``fa_tier`` is the caller's
    :func:`_fa_tier_applies` verdict for the chunk; False (the default) is today's ladder.
    """
    first = chunk_text.find(quote)
    if first != -1 and chunk_text.find(quote, first + 1) == -1:
        return first, first + len(quote)
    located = _ws_insensitive_locate(chunk_text, quote)
    if located is None:
        located = _ws_stripped_locate(chunk_text, quote)
    if located is None:
        located = _punct_fold_locate(chunk_text, quote)
    if located is None and fa_tier:
        located = _persian_fold_locate(chunk_text, quote)
    return located


def _accepts_sibling_kwargs(stage_claim: Callable) -> bool:
    """True iff ``stage_claim`` can take the OI-161 ``siblings``/``reattribution`` kwargs.

    ``_stage_claim`` is a module global that out-of-tree instruments monkeypatch — e.g.
    ``eval/tools/ab_extract_driver.py``'s grounding-failure classifier wraps it with a
    signature pinned to the pre-OI-161 seven parameters. Passing the new kwargs to such a
    wrapper is an immediate TypeError on the first staged claim of any batched doc. Probed
    ONCE per ``extract_chunks`` call (never per claim); an un-introspectable callable is
    assumed capable, which is the pre-existing behaviour for anything exotic.
    """
    try:
        params = inspect.signature(stage_claim).parameters
    except (TypeError, ValueError):  # builtins / C callables — assume the real function
        return True
    if any(p.kind is p.VAR_KEYWORD for p in params.values()):
        return True
    return "siblings" in params and "reattribution" in params


def _accepts_capture_kwarg(stage_claim: Callable) -> bool:
    """True iff ``stage_claim`` NAMES a ``capture`` parameter (plan CITEFAIL ROW 3, r2 MINOR-1).

    Deliberately SEPARATE from :func:`_accepts_sibling_kwargs`, which passes ANY ``**kwargs``
    wrapper (the model_validator GroundingRecorder relies on that to keep the OI-161 retry on).
    Here a VAR_KEYWORD wrapper gets NO pass and an un-introspectable callable is refused, so an
    instrument wrapper of either shape never receives the kwarg and never captures — the lever-ON
    case then records ``meta.extract_capture.error = "stage_claim_wrapped"`` (loud, not empty)."""
    try:
        params = inspect.signature(stage_claim).parameters
    except (TypeError, ValueError):
        return False
    p = params.get("capture")
    return p is not None and p.kind in (p.KEYWORD_ONLY, p.POSITIONAL_OR_KEYWORD)


def _accepts_hold_kwarg(stage_claim: Callable) -> bool:
    """True iff ``stage_claim`` NAMES a ``hold`` parameter (OI-1250 F-A; the :func:`_accepts_capture_kwarg` shape: a
    ``**kwargs`` wrapper or an un-introspectable callable gets NO pass, so an instrument wrapper drops as today)."""
    try:
        params = inspect.signature(stage_claim).parameters
    except (TypeError, ValueError):
        return False
    p = params.get("hold")
    return p is not None and p.kind in (p.KEYWORD_ONLY, p.POSITIONAL_OR_KEYWORD)


def _occurs_in_chunk(chunk_text: str, quote: str, *, fa_tier: bool = False) -> bool:
    """True iff ``quote`` matches ANYWHERE in ``chunk_text`` at any locate tier — including
    NON-unique matches, which every tier of :func:`_locate_quote` deliberately refuses.

    This is the absent-vs-ambiguous discriminator for the OI-161 retry. A grounding failure
    has two distinct causes: the quote is ABSENT from the attributed chunk (the measured
    cross-attribution signature — all 9 schumacher quotes were wholly absent from seq 70), or
    it is PRESENT BUT AMBIGUOUS (occurs >= 2x, so no tier will pick a span). Re-attributing
    the second case is a guess: the model was quoting the chunk it said it was quoting, and
    the sibling copy is a different occurrence of the same text. Only the first case is the
    defect this retry exists to fix, so ambiguity refuses it and keeps the original failure.
    Deliberately BROADER than the locate ladder (the stripped tier's F1 newline guard is not
    applied here) because every extra hit only makes the retry MORE conservative.
    """
    if not quote:
        return False
    if quote in chunk_text:
        return True
    norm_quote = " ".join(quote.split())
    if norm_quote and norm_quote in " ".join(chunk_text.split()):
        return True
    strip_quote = "".join(quote.split())
    if strip_quote and strip_quote in "".join(chunk_text.split()):
        return True
    if fa_tier:
        # FA-1b.3: an fa chunk's fold-view occurrence (ANY count) also counts as "present", so a
        # quote the fold tier refused as AMBIGUOUS is never moved to a sibling (a guess).
        q_view, _ = fa_fold.fold_view(quote, fa_fold.DELTA_LOCATE)
        return bool(q_view) and q_view in fa_fold.fold_view(chunk_text, fa_fold.DELTA_LOCATE)[0]
    return False


@dataclass(frozen=True)
class _BatchSiblings:
    """The chunks co-presented with the attributed chunk in the SAME batched request.

    OI-161. ``chunks`` are the sibling chunk dicts (never the attributed chunk itself);
    ``prev_end`` maps a chunk's envelope ``id`` to ITS ``prev_text_end`` so a re-attributed
    claim is overlap-tested (#11) against its TRUE predecessor, not the emitting chunk's;
    ``attachable`` is the set of envelope ids that produced a valid extraction this pass —
    only those own a ``chunk_extractions`` payload a re-attributed claim can be written to.
    ``None`` on either optional field means "no constraint" (unit-test convenience).
    """

    chunks: tuple[dict, ...] = ()
    prev_end: dict[str, int | None] | None = None
    attachable: frozenset[str] | None = None


def _reground_in_siblings(
    quote: str, canon_text: str, siblings: _BatchSiblings
) -> tuple[dict, int, int, str] | None:
    """OI-161 — deterministic, model-free recovery of a batch cross-attribution.

    Measured signature (docs/progress/session-19/oi99-classification-run.md §4.3): a table
    split across a chunk boundary is co-presented to the model in one ``batch_chunks_max=4``
    request; the model reads the table whole and files every row under the FIRST chunk id.
    The quotes are real document text living in the SIBLING chunk, so grounding against the
    attributed chunk fails deterministically and the claims are lost (9/9 of the located
    failures on ``schumacher_de_1994`` came from seq 71 filed under seq 70).

    Returns ``(target_chunk, char_start, char_end, exact_quote)`` iff the quote locates in
    EXACTLY ONE sibling and the canonical slice matches byte-exactly; otherwise ``None`` and
    the caller's original failure path is untouched. Ambiguity (0 or ≥2 hits) never guesses —
    split over merge. Order-independent by construction (uniqueness is required), so it is
    deterministic under the fan-out path too.

    NOTE (scope): siblings are the TOP-LEVEL batch's members. A truncation bisection can
    narrow what was actually co-presented, so this is a superset — but the quote must still
    ground BYTE-EXACTLY in the chosen chunk and nowhere else in the batch, so a wider
    candidate set can only ever move a claim to a chunk that genuinely contains its text.
    """
    hits: list[tuple[dict, int, int, str]] = []
    for sib in siblings.chunks:
        text = str(sib["text"])
        located = _locate_quote(text, quote, fa_tier=_fa_tier_applies(sib))
        if located is None:
            continue
        local_start, local_end = located
        exact = text[local_start:local_end]
        cs, ce = to_canonical_span(int(sib["char_start"]), local_start, local_end)
        # Defensive: the chunk frame must agree with canon (it always does — the chunker
        # slices canon). A disagreement means we would be inventing provenance; skip.
        if not ground_claim(canon_text, cs, ce, exact):
            continue
        hits.append((sib, cs, ce, exact))
    if len(hits) != 1:
        return None
    sib, cs, ce, exact = hits[0]
    if siblings.attachable is not None and str(sib["id"]) not in siblings.attachable:
        # The true owner produced no payload this pass (json-failed / truncated). Writing the
        # claim would mean fabricating a chunk_extractions row for a chunk that never
        # validated, which would also mark it valid for M6. Leave the failure as it was.
        return None
    return sib, cs, ce, exact


# ---------------------------------------------------------------------------
# OI-603 lane L2 — the v2 support validator, integrated DARK (PLAN-r5 sections 2-3)
# ---------------------------------------------------------------------------


@dataclass
class _SupportCtx:
    """The per-PASS support context handed to ``_stage_claim`` when ``support_validator`` is not
    "v1" (never passed under v1, so the v1 call site is byte-for-byte today's).

    ``views`` caches ONE :class:`km.claims.support.SupportView` per (chunk, fold rules) — keyed
    ``(chunk_id, rules)`` — built on first use for the attributed chunk and, under S6, for a co-presented
    sibling; the view is immutable, so the cache is safe across the pass's claims. A chunk whose own rules are
    the default ones has exactly ONE view; an fa chunk has at most two (its own, and the default view the guard
    or the floor reads it under); so has a chunk of the five languages of R-147-15 (its own cue rules, and the default
    view a sibling retry reads it under).

    FA-10: the view's fold rules come from the chunk's language LABEL
    (:func:`km.claims.support_folds.rules_for_language`): an ``fa`` chunk gets the Arabic-script fold F8, every
    other label the ``DEFAULT_RULES`` object itself (byte-identical to the call without ``_rules``).

    FA-GUARD (R-142-71): the label has exactly TWO inputs, both here — the chunk's own label and, in the sibling
    retry of another chunk's claim (``retry_of`` = the emitting chunk), the emitter's label through
    :func:`km.claims.support_folds.retry_language`. A sibling is read under its own label's rules ONLY in the retry of
    a claim emitted by a chunk that is itself read under non-default rules; every other retry reads every sibling
    under DEFAULT_RULES, exactly as every chunk read with F8 off.

    HP-M1 (ruling R-142-80, decision FM-D3; lane fa-matcher): a ``mixed`` chunk's strict-majority language
    (``plurality``, set by :func:`load_extract_doc`) reaches the selector for the chunk's OWN view only, so an
    fa-majority mixed chunk is read under the fa rules (so, as an EMITTER, it is floored like an fa chunk). A sibling
    retry passes no plurality: ``retry_language`` receives no vote, so a claim an fa-majority MIXED chunk emitted
    retries its siblings under the default rules (as a default-rules emitter's), and a mixed sibling in an fa
    emitter's retry is read under its label's (default) rules — and the floor's sibling tests read it so
    (:func:`_support_decide`; FULL review of 90a804f59 MAJOR-1, D-188)."""

    mode: str  # "shadow" | "v2"
    views: dict[tuple[str, support_folds.FoldRules], support_mod.SupportView] = field(
        default_factory=dict
    )
    #: OI-603 lane L4: ``[extraction].support_judge`` ("off" | "report" | "accept"), the lazily imported judge
    #: module (None when off), the pass's judge answers keyed ``(chunk_id, claim index)`` — filled by
    #: :func:`_run_support_judge` BEFORE the staging loop — and the staging loop's current claim key.
    judge_mode: str = "off"
    judge_mod: Any = None
    #: R-131-18: the owner ruling the override names (None = the card-passed path) and the model alias the calls ask;
    #: both are stamped on every judge record.
    judge_override: str | None = None
    judge_model: str | None = None
    judge_answers: dict[tuple[str, int], Any] = field(default_factory=dict)
    cursor: tuple[str, int] | None = None
    #: W1-7 / OI-1132: ``[extraction].fa_script_boundary`` as this pass applies it ("off" unless the lever is "advisory"
    #: and the validator is "v2": shadow never runs the safe form).
    boundary: str = "off"
    #: support-v2.15 / OI-1255: ``[extraction].unworded_denials`` as this pass applies it ("off" unless the validator is
    #: "v2")
    denials: str = "off"

    def asks_judge(self, result: support_mod.SupportResult) -> bool:
        """Whether the judge is asked about ``result`` (the pre-pass and the staging loop, one rule): a judge-eligible
        verdict, and while ``denials`` acts a denying fact refused only for its missing negation ("all": only where its
        value is not on the text)."""
        if result.judge_eligible:
            return True
        return (
            self.denials != "off"
            and self.judge_mod.unworded_denial(result)
            and (self.denials == "mixed" or not result.n_cand)
        )

    def view(self, chunk: dict, *, retry_of: dict | None = None) -> support_mod.SupportView:
        language = (
            chunk.get("language")
            if retry_of is None
            else support_folds.retry_language(retry_of.get("language"), chunk.get("language"))
        )
        plurality = chunk.get("plurality") if retry_of is None else None
        rules = support_folds.rules_for_language(language, plurality=plurality)
        key = (str(chunk["chunk_id"]), rules)
        v = self.views.get(key)
        if v is None:
            # support-v2.13 (OI-1255, D-2428): the negation lexicon is the chunk's OWN label's, also when a sibling
            # retry reads the chunk under the emitter's rules (the cache key holds: a chunk id has one label)
            v = support_mod.build_view(
                str(chunk["text"]),
                str(chunk.get("section") or ""),
                _rules=rules,
                lexicon_label=chunk.get("language"),
            )
            self.views[key] = v
        return v

    def boundary_view(self, chunk: dict) -> support_mod.SupportView | None:
        """W1-7 / OI-1132: the SAFE FORM's second-reading view of ``chunk``: its own view under the rules'
        script-boundary twin (:func:`km.claims.support.boundary_view`; the same folds, text and offsets), or None when
        the chunk's own view has none (every chunk not read under the production fa rules)."""
        return support_mod.boundary_view(self.view(chunk))


def _locality_units(support_ctx: _SupportCtx, chunk: dict) -> tuple[tuple[int, int], ...]:
    """D-378: the chunk's validator locality units ``[s, e)`` (chunk-local), through :meth:`_SupportCtx.view`."""
    return tuple((u.s, u.e) for u in support_ctx.view(chunk).units)


@dataclass(frozen=True)
class _SupportOutcome:
    """What the v2 path decides for one claim (pure — no counter, no capture)."""

    result: support_mod.SupportResult
    outcome: str  # "kept" | "grounding_failure" | "overlap_dropped" (the capture vocabulary)
    owner: dict
    reattributed: bool
    char_start: int | None
    char_end: int | None
    quote: str | None
    record: dict  # the claims.support / claimcapture.v2 record, CANON offsets
    judge: dict | None = (
        None  # OI-603 L4: the judge record when this claim was judged (also in record)
    )
    #: FA-GUARD floor: the judge record of a call the first decision spent on a claim the floor then decided as rule-off
    #: (NEVER in ``record``: rule-off never judged it) — carried for the per-pass judge counters only
    floored_judge: dict | None = None
    #: W1-7 / OI-1132: "recovered" (the safe form's second reading stored it PARTIAL) | "judge_no" (S5: it would have,
    #: the judge's recorded 'no' stands) | "denial" (v2.15: a denial with no word like "not", stored PARTIAL) | None
    #: (today's decision, untouched)
    boundary: str | None = None
    #: W1-7: on a recovered claim, TODAY's judge record of the refused reading (NEVER in ``record``: the recovered claim
    #: was not judged) — carried for the per-pass judge counters and the d3 recorder only
    boundary_judge: dict | None = None


def _hint(raw_claim: dict) -> dict[str, Any]:
    """The model's FILING of the claim, as :func:`km.claims.support.validate`'s hint keywords: its chunk-local
    ``char_start`` / ``char_end`` and its quote, None where absent or malformed (v2.10, OI-1231: the unit the quote stands
    on is tried first for the citation; never validated here and never stored)."""
    span = raw_claim.get("span")
    if not isinstance(span, dict):
        span = {}

    def num(key: str) -> int | None:
        try:
            return int(span[key])
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    quote = span.get("quote")
    return {
        "hint_start": num("char_start"),
        "hint_end": num("char_end"),
        "hint_quote": quote if isinstance(quote, str) else None,
    }


def support_record(result: support_mod.SupportResult, chunk_base: int) -> dict:
    """``result.to_record()`` with every offset mapped CHUNK-LOCAL -> CANON (to_canonical_span),
    plus ``value_anchor`` ([cs, ce] canon, or None) and ``judge_eligible``. Deterministic JSON.

    OI-603 L4: a record whose verdict the residual judge upgraded carries ``judge`` (added by
    :func:`_support_decide`). When ``judge.anchor == "line"`` (a promoted NO_READING paraphrase) the
    ``value_anchor`` is the WHOLE pointed line, equal to ``span`` — not where the value's words are; a
    reader that needs the value's own position must not read it off such a row. ``"value"`` (a promoted
    PARTIAL) keeps the validator's anchors.

    v2.10 (OI-1231, F5): ``filed`` and, with ``verdict_by`` = "chunk", ``evidence`` (its ``span`` and its whole anchor
    list, the search's unit) are mapped the same way. ``evidence.anchors`` is never merged into ``anchors``."""
    rec = result.to_record()

    def canon(cs: int, ce: int) -> list[int]:
        a, b = to_canonical_span(chunk_base, cs, ce)
        return [a, b]

    if result.span is not None:
        rec["span"] = canon(*result.span)
    rec["anchors"] = [[a.role, *canon(a.cs, a.ce)] for a in result.anchors]
    if result.filed is not None:
        rec["filed"] = canon(*result.filed)
    if result.evidence is not None:
        rec["evidence"] = {
            "span": canon(*result.evidence.span),
            "anchors": [[a.role, *canon(a.cs, a.ce)] for a in result.evidence.anchors],
        }
    va = result.value_anchor
    rec["value_anchor"] = canon(va.cs, va.ce) if va is not None else None
    rec["judge_eligible"] = result.judge_eligible
    rec["frame"] = "canon"
    return rec


def support_anchor_keys(rec: Mapping[str, Any]) -> tuple[str, ...]:
    """The ``support_anchor.*`` counters of ONE KEPT claim, read off its support record (canon; v2.10, OI-1231 F5) — a
    pure function, so the staging loop and the replay (scripts/oi603/entity_replay.py) count the same thing. Exactly one of
    the first five, then what it contains:

    * ``judge_line`` (the residual judge placed the anchor), ``sibling`` (re-attributed: no filing on its owner),
      ``no_filed_unit`` (the model's quote could not be located, or covers nothing visible: F1 had nothing to try), else
      by POSITION: ``filed`` (the value anchor stands on a filed unit) or ``search_off_filed``;
    * ``filed_chunk_verdict``: rule (ii), the verdict is the chunk's;
    * ``judge_off_filed``: the judge moved the anchor off a filed unit that carries the claim;
    * ``value_fallback``: rule (i), inside ``search_off_filed``;
    * ``displaced``: the filed unit carries the claim and the anchor is elsewhere with neither reason. ZERO by
      construction; anything else is a defect of the validator."""
    filed, va = rec.get("filed"), rec.get("value_anchor")
    by = rec.get("anchor_by")
    off = filed is not None and va is not None and not filed[0] <= va[0] < filed[1]
    carries = rec.get("filed_verdict") in _STORED_VERDICTS
    if by == "sibling":
        return ("sibling",)
    if by == "judge_line":
        return ("judge_line", "judge_off_filed") if off and carries else ("judge_line",)
    if filed is None:
        return ("no_filed_unit",)
    if not off:
        return ("filed", "filed_chunk_verdict") if rec.get("verdict_by") == "chunk" else ("filed",)
    if not carries:
        return ("search_off_filed",)
    by_rule_i = (
        rec.get("verdict") == str(support_mod.Verdict.SUPPORTED)
        and rec.get("filed_verdict") == str(support_mod.Verdict.PARTIAL)
        and bool(support_mod.VALUE_SIDE_MISSING & set(rec.get("filed_missing") or ()))
    )
    return ("search_off_filed", "value_fallback" if by_rule_i else "displaced")


def support_key_span(support: object, char_start: int, char_end: int) -> tuple[int, int]:
    """The span a Q15 reader keys on (PLAN-r5 Q15): a row carrying a v2 support record keys on
    its VALUE ANCHOR (a sentence / row span holds several facts), REQUIRED — a v2 record without
    one is a write-path defect and RAISES :class:`km.claims.support.SupportSpanError`, never a
    fallback to the claim span. A row with no support record (every v1 row) keys on its own span,
    exactly as before."""
    if support is None:
        return int(char_start), int(char_end)
    va = support.get("value_anchor") if isinstance(support, dict) else None
    if not (
        isinstance(va, list | tuple)
        and len(va) == 2
        and all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in va)
    ):
        raise support_mod.SupportSpanError(
            f"a v2 support record without a value anchor (span {char_start}-{char_end})"
        )
    return int(va[0]), int(va[1])


#: FA-GUARD floor: a stand-in emitter read under the default rules (``retry_language(None, x)`` -> None -> DEFAULT);
#: passed as ``retry_of`` so the floor reads a chunk under default rules through ``_SupportCtx.view``'s one door.
_DEFAULT_EMITTER: dict = {"language": None}


def _support_decide_safe(
    raw_claim: dict,
    chunk: dict,
    canon_text: str,
    prev_text_end: int | None,
    ctx: _SupportCtx,
    siblings: _BatchSiblings | None,
) -> _SupportOutcome:
    """The deciding v2 decision for one (scrubbed) claim: TODAY's decision (:func:`_support_decide`, the decision and
    the FA-GUARD floor, unchanged), first and final for what it keeps, then the W1-7 SAFE FORM
    (:func:`_support_decide_boundary`) for a claim it refuses, only while ``ctx.boundary`` is "advisory". PURE. The
    shadow arm (v1 deciding) calls :func:`_support_decide` alone: it never runs the safe form. Last (support-v2.15) comes
    the denial with no word like "not" (:func:`_support_decide_denial`), for a claim both refuse, unless its lever is off."""
    out = _support_decide(raw_claim, chunk, canon_text, prev_text_end, ctx, siblings)
    if ctx.boundary == "advisory":
        out = _support_decide_boundary(out, raw_claim, chunk, canon_text, prev_text_end, ctx)
    if ctx.denials == "off":
        return out
    return _support_decide_denial(out, raw_claim, chunk, canon_text, prev_text_end, ctx)


def _support_decide_denial(
    out: _SupportOutcome,
    raw_claim: dict,
    chunk: dict,
    canon_text: str,
    prev_text_end: int | None,
    ctx: _SupportCtx,
) -> _SupportOutcome:
    """OI-1255 / OI-1291 (b) (owner R-147-325; ``[extraction].unworded_denials``, off: never called): a claim refused ONLY
    because its text holds no word like "not" is kept as UNCONFIRMED — PURE. Exactly two refusals qualify:

    * the checker's own (UNSUPPORTED, ``polarity``: no negation is read), its value and its thing found: the passage is
      read once more with the negation test set apart (``validate(..., unworded=True)``, the same filing hint), unless the
      judge said NO ("mixed"; "all" does not ask, :meth:`_SupportCtx.asks_judge`);
    * the judge's yes that the post-check overrode for it alone (``polarity_negates_no_cue``): the value is not there word
      for word, the judge reads the denial on a line that names the thing, and that line is the citation.

    A value or a thing that is not in the text, a judge's no and every other refusal stand. The result is
    :func:`km.claims.support.demote`-d (PARTIAL, never judge-eligible) and takes the common tail (canon span,
    ground_claim, overlap ownership). No sibling is tried: one that states the denial in words was already."""
    if out.outcome != "grounding_failure":
        return out
    res, judge, view = out.result, out.judge, ctx.view(chunk)
    answer = judge.get("answer") if judge is not None and ctx.judge_mode == "accept" else None
    second: support_mod.SupportResult | None = None
    if res.verdict == support_mod.Verdict.UNSUPPORTED and res.reason == "polarity" and res.n_cand:
        if answer != str(support_mod.Verdict.UNSUPPORTED):
            second = support_mod.validate(view, raw_claim, **_hint(raw_claim), unworded=True)
    elif (
        judge is not None
        and answer == str(support_mod.Verdict.SUPPORTED)
        and judge["post_check"] == "polarity_negates_no_cue"
    ):
        second = support_mod.line_reading(view, ctx.judge_mod.display_lines(view)[judge["line"]])
        if second is not None:  # the model's filing stays on the record, as for a promoted claim
            second = replace(
                second,
                filed=res.filed,
                filed_holds_value=res.filed_holds_value,
                filed_verdict=res.filed_verdict,
                filed_missing=res.filed_missing,
            )
    if second is None or not second.stored:
        return out
    denied = support_mod.demote(
        second,
        res,
        judge.get("answer") if judge is not None else None,
        rule=support_mod.DENIAL_RULE,
        reason=support_mod.DENIAL_REASON,
    )
    new = _support_tail(denied, chunk, False, view, None, canon_text, prev_text_end, None)
    return replace(new, boundary="denial", boundary_judge=judge)


def _support_decide_boundary(
    out: _SupportOutcome,
    raw_claim: dict,
    chunk: dict,
    canon_text: str,
    prev_text_end: int | None,
    ctx: _SupportCtx,
) -> _SupportOutcome:
    """W1-7 / OI-1132, THE SAFE FORM (owner R-147-149; DESIGN-W17-SAFE-r1 S1 - S6, 2.3) — PURE.

    S1 today's outcome stands unless it is a grounding failure. S2 only a claim emitted by a chunk whose OWN view is
    read under the production fa rules (an fa chunk or an fa-majority mixed one: ``ctx.boundary_view``) is read ONCE
    more, on the same chunk, under R-FA-SB, by the validator alone (the same filing hint; no sibling retry, no judge
    call, no judge answer consumed). S3 / S4 a stored-capable second reading is :func:`km.claims.support.demote`-d to
    PARTIAL and goes through the SAME tail as any stored verdict (canon span, the UNCHANGED ground_claim, the #11
    overlap ownership: a recovered claim may still be an overlap drop), with no judge record in it. S5 a claim the judge
    answered UNSUPPORTED on today's question stays refused (``boundary`` = "judge_no", for the counters)."""
    if out.outcome != "grounding_failure":
        return out
    bview = ctx.boundary_view(chunk)
    if bview is None:
        return out
    second = support_mod.validate(bview, raw_claim, **_hint(raw_claim))
    if not second.stored:
        return out
    today_judge = out.judge
    # the judge's answer word on TODAY's question (C-8), None when it was not asked or gave no answer
    judge_today: str | None = None
    if isinstance(today_judge, dict) and not today_judge.get("no_answer"):
        answer = today_judge.get("answer")
        judge_today = answer if isinstance(answer, str) else None
    if judge_today == str(support_mod.Verdict.UNSUPPORTED):
        return replace(out, boundary="judge_no")
    recovered = support_mod.demote(second, out.result, judge_today)
    new = _support_tail(recovered, chunk, False, bview, None, canon_text, prev_text_end, None)
    return replace(new, boundary="recovered", boundary_judge=today_judge)


def _support_decide(
    raw_claim: dict,
    chunk: dict,
    canon_text: str,
    prev_text_end: int | None,
    ctx: _SupportCtx,
    siblings: _BatchSiblings | None,
) -> _SupportOutcome:
    """The v2 decision for one (scrubbed) claim (:func:`_support_decide_one`) plus the FA-GUARD FLOOR (ruling
    R-142-71; design FA-GUARD-D r1 2.6) — PURE, like the decision it wraps.

    A claim emitted by a chunk read under non-default rules (an fa chunk) that the decision does not keep is decided
    once more exactly as with F8 off (every view default, the judge skipped as rule-off skips it for a re-attributed
    claim); that decision stands only when it KEEPS the claim, RE-ATTRIBUTED, on a sibling THIS RETRY reads under the
    default rules — a fact a non-fa chunk holds with the rule off never leaves the store. Every other claim (every
    claim a default-rules chunk emitted; a kept one; one in a request with no sibling this retry reads under the
    default rules) is the decision as made. A judge record the first decision produced rides on ``floored_judge``
    (counters only).

    The two SIBLING tests read a sibling as the emitter's retry reads it (``_reads_non_default(ctx, s, chunk)``), not
    by its own view: an fa-majority ``mixed`` sibling (HP-M1) reads its own view under the fa rules but is read under
    the default rules in a sibling retry (``retry_language`` receives no vote), so it is a default-read sibling here
    (lane fa-matcher, FULL review of 90a804f59 MAJOR-1, D-188: tested by the own view, the floor dropped a fact the
    rule-off and pre-HP-M1 trees both store on it). Before HP-M1 the two readings are the same for every chunk."""
    out = _support_decide_one(raw_claim, chunk, canon_text, prev_text_end, ctx, siblings, False)
    # every default-rules emitter returns here (the guard alone), and so does every kept claim
    if out.outcome == "kept" or not _reads_non_default(ctx, chunk):
        return out
    # no default-rules sibling (an fa-only request): the alternate decision never runs
    if siblings is None or all(_reads_non_default(ctx, s, chunk) for s in siblings.chunks):
        return out
    alt = _support_decide_one(raw_claim, chunk, canon_text, prev_text_end, ctx, siblings, True)
    if alt.outcome == "kept" and alt.reattributed and not _reads_non_default(ctx, alt.owner, chunk):
        return replace(alt, floored_judge=out.judge)
    return out


def _reads_non_default(ctx: _SupportCtx, chunk: dict, emitter: dict | None = None) -> bool:
    """Whether ``chunk`` is read under non-default rules — its OWN view (``emitter`` None), or as a SIBLING in the
    retry of a claim ``emitter`` emitted. Labels are read ONLY through views (the one door). Read through
    ``guard_rules`` (R-147-15): a chunk whose rules only ADD negation cues (fr / de / it / pt / ar) folds like a
    default-rules chunk, so it is never "non-default" here and the floor never runs for it."""
    view = ctx.view(chunk) if emitter is None else ctx.view(chunk, retry_of=emitter)
    return view.rules.guard_rules() != ctx.view(chunk, retry_of=_DEFAULT_EMITTER).rules


def _support_decide_one(
    raw_claim: dict,
    chunk: dict,
    canon_text: str,
    prev_text_end: int | None,
    ctx: _SupportCtx,
    siblings: _BatchSiblings | None,
    force_default: bool,
) -> _SupportOutcome:
    """The v2 decision for one (scrubbed) claim — PURE: it bumps no counter and records nothing,
    so shadow mode can call it beside the unchanged v1 path.

    S2-S5 :func:`km.claims.support.validate` on the attributed chunk's view (the model's span and quote are
    only the HINT that names the unit it filed the claim under, tried first for the citation: v2.10, OI-1231;
    they are never stored and never decide support). S6 (Q7): a non-stored verdict retries on the
    co-presented siblings and is re-attributed only when EXACTLY ONE sibling supports it (and owns
    a payload this pass). A stored verdict's span is mapped to canon with to_canonical_span, its
    quote is the canon slice, and the UNCHANGED ground_claim must accept it — a failure, or a
    stored verdict without a value anchor, is a CODE DEFECT and raises SupportSpanError (the stage
    rolls back; never a drop). S7: the #11 overlap ownership is applied to that span unchanged.

    OI-603 lane L4: with ``ctx.judge_mode`` != "off", a judge-eligible verdict of the ATTRIBUTED chunk (no sibling
    re-attribution) is handed to the judge module's ``apply`` with the answer :func:`_run_support_judge` fetched for
    ``ctx.cursor`` BEFORE the staging loop (no model call happens here); "accept" may replace the verdict with the
    judge's SUPPORTED, "report" only records. The judge record rides in the support record under ``judge``.

    FA-GUARD: ``force_default`` (the floor's alternate decision) reads the emitter and every sibling under the
    default rules and skips the judge — rule-off's own path for the claims the floor lets stand. The rule stamp is
    taken from the view that DECIDED (the emitter's, or the sibling's retry view), so a claim re-attributed onto an fa
    owner under the default view carries no fa suffix."""
    result, owner, reattributed, dview = _support_pre(
        raw_claim, chunk, ctx, siblings, force_default
    )
    judge_rec: dict | None = None
    if (
        not force_default
        and ctx.judge_mode != "off"
        and not reattributed
        and ctx.asks_judge(result)
    ):
        key = ctx.cursor
        if key is None or key not in ctx.judge_answers:
            raise ctx.judge_mod.SupportJudgeError(
                f"no judge answer for judge-eligible claim {key!r} (the pre-pass and the staging loop disagree)"
            )
        result, judge_rec = ctx.judge_mod.apply(
            ctx.view(owner),
            raw_claim,
            result,
            ctx.judge_answers[key],
            ctx.judge_mode,
            model=ctx.judge_model,
            override=ctx.judge_override,
        )
        # Session 143 lane s143-d3rec (R-143-11): the d3 support recorder notes this judged claim in
        # _stage_claim_v2, once the claim's final outcome and id are known (lane s143-d3rec2, R-143-61).
    return _support_tail(
        result, owner, reattributed, dview, judge_rec, canon_text, prev_text_end, siblings
    )


def _support_tail(
    result: support_mod.SupportResult,
    owner: dict,
    reattributed: bool,
    dview: support_mod.SupportView,
    judge_rec: dict | None,
    canon_text: str,
    prev_text_end: int | None,
    siblings: _BatchSiblings | None,
) -> _SupportOutcome:
    """The tail of every v2 decision (:func:`_support_decide_one`; W1-7: the safe form's recovered result too): the
    canon support record stamped by the deciding view, then for a stored verdict the canon span, the UNCHANGED
    ground_claim (a failure is a code defect: SupportSpanError) and the #11 overlap ownership. PURE."""
    base = int(owner["char_start"])
    record = support_record(result, base)
    # FA-10: a record decided under a per-language rule says so (empty suffix for every non-fa chunk, so their
    # stamp stays support_mod.VALIDATOR_VERSION byte for byte); covers the validator's and the judge's results
    record["rule"] += support_folds.rules_version_suffix(dview.rules)
    if judge_rec is not None:
        record["judge"] = judge_rec
    if not result.stored:
        return _SupportOutcome(
            result, "grounding_failure", owner, reattributed, None, None, None, record, judge_rec
        )
    if result.value_anchor is None or result.span is None:
        raise support_mod.SupportSpanError(
            f"a stored v2 verdict ({result.verdict}) without a value anchor / span"
        )
    ls, le = result.span
    quote = str(owner["text"])[ls:le]
    cs, ce = to_canonical_span(base, ls, le)
    if not ground_claim(canon_text, cs, ce, quote):
        raise support_mod.SupportSpanError(
            f"v2 span {cs}-{ce} does not ground on canon (chunk {owner['chunk_id']})"
        )
    if result.evidence is not None:
        # v2.10 (OI-1231, F5): the line a "chunk" verdict was read on is held to the same invariant before it is written
        es, ee = result.evidence.span
        if not ground_claim(
            canon_text, *to_canonical_span(base, es, ee), str(owner["text"])[es:ee]
        ):
            raise support_mod.SupportSpanError(
                f"v2 evidence span {base + es}-{base + ee} does not ground on canon (chunk {owner['chunk_id']})"
            )
    prev_end = prev_text_end
    if reattributed and siblings is not None and siblings.prev_end is not None:
        prev_end = siblings.prev_end.get(str(owner["id"]))
    outcome = "overlap_dropped" if owned_by_previous(prev_end, cs, ce) else "kept"
    return _SupportOutcome(result, outcome, owner, reattributed, cs, ce, quote, record, judge_rec)


def _note_support_record(
    ctx: _SupportCtx,
    chunk: dict,
    raw_claim: dict,
    dec: _SupportOutcome,
    claim_id: str | None,
) -> None:
    """The support recorder's hook body (km.decide.hooks.note_support guards it whole), called at each exit of
    :func:`_stage_claim_v2` for a JUDGED claim (``dec.judge``, or ``dec.floored_judge`` when the FA-GUARD floor's
    decision stood): the claim, what the judge was SHOWN — the judged chunk's section path and its display lines, the
    judge's own L4 line rule — the judge's answer as production's outcome, the claim id production minted (None on a
    drop exit) and what production then did (``production_detail``). Read-only on everything it is handed; guarded
    WHOLE (code review m7): nothing here may fail the stage."""
    try:
        _note_support_record_body(ctx, chunk, raw_claim, dec, claim_id)
    except Exception as exc:  # noqa: BLE001 — a recorder never fails extraction
        logger.warning("decide recorder: support row not built (swallowed): %s", type(exc).__name__)


def _note_support_record_body(
    ctx: _SupportCtx,
    chunk: dict,
    raw_claim: dict,
    dec: _SupportOutcome,
    claim_id: str | None,
) -> None:
    # W1-7: a recovered claim's row is its refused reading's judge record
    judge_rec = _judge_record(dec)
    key = ctx.cursor
    if judge_rec is None or key is None:
        return
    # the judged decision is the attributed chunk's (a re-attributed claim is never judged): the judge saw THIS view
    view = ctx.view(chunk)
    # review MINOR-1 (D3REC2): the judge's TRIMMED line index (support.lines, as render_messages slices it), so the
    # lines d3 is shown are byte-identical to the judge's; state_sha256 covers exactly these strings
    ln = support_mod.lines(view)
    lines = [view.text[ln[k][0] : ln[k][1]] for k in ctx.judge_mod.display_lines(view)]
    answer = judge_rec.get("answer")
    _decide_hooks.note_support(
        raw_claim=raw_claim,
        chunk_char_start=int(chunk.get("char_start") or 0),
        claim_index=int(key[1]),
        lines=lines,
        # the SAME expression _run_support_judge passes to the judge's render_messages (render parity, R-143-61)
        section=str(chunk.get("section") or ""),
        production=f"judge:{answer}" if answer else "judge:none",
        claim_id=claim_id,
        detail={
            # review MINOR-2: on a floored row the judge's act is NOT what production stored (the floor's rule-off
            # decision stood); a reader counting "the judge acted" uses judge_acted AND NOT floored
            "judge_acted": bool(judge_rec.get("acted")),
            "judge_would_act": bool(judge_rec.get("would_act")),
            "post_check": judge_rec.get("post_check"),
            "refused": judge_rec.get("refused"),
            "final": dec.outcome,
            "floored": dec.floored_judge is not None,
            # W1-7 / OI-1132 (DESIGN-W17-SAFE-r1 2.13, m13): the safe form stored this claim PARTIAL after the judge's
            # answer did not keep it; a reader of these rows splits or excludes them (the key only on such a row)
            **({"boundary": True} if dec.boundary in ("recovered", "denial") else {}),
        },
    )


def _support_pre(
    raw_claim: dict,
    chunk: dict,
    ctx: _SupportCtx,
    siblings: _BatchSiblings | None,
    force_default: bool = False,
) -> tuple[support_mod.SupportResult, dict, bool, support_mod.SupportView]:
    """S2-S6 of :func:`_support_decide_one` — ``(verdict, owning chunk, re-attributed, the view the verdict was
    taken on)`` — PURE and deterministic, so the judge pre-pass (:func:`_run_support_judge`) selects exactly the
    claims the staging loop will judge.

    FA-GUARD (R-142-71): each sibling is read through ``ctx.view(sib, retry_of=chunk)`` — under the default rules
    unless the EMITTER is itself read under non-default rules. The guard sits HERE, not in the staging loop, so the
    pre-pass and the loop cannot disagree. ``force_default`` (the floor) reads the emitter and every sibling under
    the default rules."""
    emitter = _DEFAULT_EMITTER if force_default else chunk
    dview = ctx.view(chunk, retry_of=_DEFAULT_EMITTER) if force_default else ctx.view(chunk)
    result = support_mod.validate(dview, raw_claim, **_hint(raw_claim))
    owner = chunk
    reattributed = False
    if not result.stored and siblings is not None and siblings.chunks:
        hits = []
        for sib in siblings.chunks:
            sv = ctx.view(sib, retry_of=emitter)
            r = support_mod.validate(sv, raw_claim)  # no hint: the filing is on the emitter
            if r.stored:
                hits.append((sib, r, sv))
        if len(hits) == 1 and (
            siblings.attachable is None or str(hits[0][0]["id"]) in siblings.attachable
        ):
            owner, result, dview = hits[0]
            result = dataclasses.replace(result, anchor_by="sibling")
            reattributed = True
    return result, owner, reattributed, dview


def _judge_record(dec: _SupportOutcome) -> dict | None:
    """The judge record a decision CONSUMED (counters and the d3 recorder): its own, the FA-GUARD floor's, or (W1-7) the
    refused reading's record of a claim the safe form recovered. At most one is set."""
    if dec.judge is not None:
        return dec.judge
    return dec.floored_judge if dec.floored_judge is not None else dec.boundary_judge


def _count_boundary(counters: dict, dec: _SupportOutcome) -> None:
    """W1-7 / OI-1132: the safe form's per-pass counters (:data:`SUPPORT_BOUNDARY_PREFIX`) of one decision. A denial is
    counted per document, where it is stored (:func:`_denial_counters`)."""
    if dec.boundary is None or dec.boundary == "denial":
        return
    if dec.boundary == "judge_no":
        k = "judge_no"
    else:
        k = "recovered" if dec.outcome == "kept" else "overlap_dropped"
    key = SUPPORT_BOUNDARY_PREFIX + k
    counters[key] = counters.get(key, 0) + 1


def fa_script_boundary_lever(ext: Mapping[str, Any]) -> str:
    """``[extraction].fa_script_boundary`` read STRICTLY (W1-7 / OI-1132; the :func:`_support_levers` precedent): absent
    -> "off"; "off" / "advisory" -> itself; anything else RAISES (a mistyped km.toml value fails the stage before any
    model call, in every lever state). No value confirms a fact (DESIGN-W17-SAFE-r1 S7)."""
    value = ext.get(FA_SCRIPT_BOUNDARY_KEY, "off")
    if not isinstance(value, str) or value not in FA_SCRIPT_BOUNDARY_MODES:
        raise ValueError(
            f"[extraction].{FA_SCRIPT_BOUNDARY_KEY} must be one of {FA_SCRIPT_BOUNDARY_MODES}, "
            f"got {value!r}"
        )
    return value


def unworded_denials_lever(ext: Mapping[str, Any]) -> str:
    """``[extraction].unworded_denials`` read STRICTLY (OI-1255; the :func:`fa_script_boundary_lever` precedent): absent
    -> "off"; one of :data:`UNWORDED_DENIALS_MODES` -> itself; anything else RAISES before any model call. "mixed"
    without a judge that acts (``support_judge`` "accept") RAISES too: it would be "all" under another name."""
    value = ext.get(UNWORDED_DENIALS_KEY, "off")
    if not isinstance(value, str) or value not in UNWORDED_DENIALS_MODES:
        raise ValueError(
            f"[extraction].{UNWORDED_DENIALS_KEY} must be one of {UNWORDED_DENIALS_MODES}, got {value!r}"
        )
    if value == "mixed" and ext.get("support_judge", "off") != "accept":
        raise ValueError(
            f"[extraction].{UNWORDED_DENIALS_KEY} = 'mixed' needs support_judge = 'accept' (the judge's no drops the fact)"
        )
    return value


def _boundary_setup(ctx: _SupportCtx, ext: Mapping[str, Any], counters: dict) -> None:
    """W1-7 / OI-1132: the pass's safe-form state. "advisory" only under the v2 validator (under shadow v1 decides, so
    the safe form never runs); then the pass's :data:`SUPPORT_BOUNDARY_COUNTERS` are SEEDED, so the document's
    extract_grounding says the lever was on even when nothing was recovered (the DEP.07 marker)."""
    lever = fa_script_boundary_lever(ext)
    ctx.boundary = lever if ctx.mode == "v2" else "off"
    if ctx.boundary == "advisory":
        for k in SUPPORT_BOUNDARY_COUNTERS:
            counters.setdefault(SUPPORT_BOUNDARY_PREFIX + k, 0)


def _count_judge(counters: dict, rec: dict | None) -> None:
    """The per-pass judge counters of one judged claim (:data:`SUPPORT_JUDGE_PREFIX`)."""
    if rec is None:
        return

    def bump(k: str) -> None:
        counters[SUPPORT_JUDGE_PREFIX + k] = counters.get(SUPPORT_JUDGE_PREFIX + k, 0) + 1

    bump("judged")
    if rec.get("no_answer"):
        bump("no_answer." + str(rec["no_answer"]))
        return
    bump("answer." + str(rec.get("answer")))
    pc = rec.get("post_check")
    if pc not in (None, "pass"):
        bump("postcheck." + str(pc))
    if rec.get("refused"):
        bump("refused." + str(rec["refused"]))
    if rec.get("would_act"):
        bump("would_act")
    if rec.get("acted"):
        bump("acted")


def _run_support_judge(
    llm: ExtractorLLM,
    ext: dict,
    chunks: list[dict],
    results: dict,
    ctx: _SupportCtx,
    sibling_by_id: dict,
    prev_end_by_id: dict,
    attachable: frozenset,
    retry_supported: bool,
    *,
    k: int,
    heartbeat: Callable[[], None] | None,
    counters: dict,
    phase: int,
) -> None:
    """OI-603 lane L4 — the judge's model calls, made BEFORE the strictly-serial staging loop and never inside a DB
    transaction (prepare-side; commit() is untouched).

    The pre-pass walks the pass's payloads in the staging loop's own order, takes each claim's deterministic verdict
    through :func:`_support_pre` (the same sibling context the loop builds), and collects the judge-eligible ones of
    the attributed chunk, keyed ``(chunk_id, claim index)``. Each chunk's group is split at the module's
    ``MAX_CLAIMS_PER_CALL`` and the calls fan out over ``k`` threads through ``run_fanout`` (OI-390; every request
    self-admits at km-dispatch like the extract batches; the heartbeat ticks on the calling thread; worker threads
    never touch a DB). Answers land in ``ctx.judge_answers``; a transport error propagates (a PLANE failure — the pass
    fails and the job re-queues), never a per-claim drop."""
    from km.common.fanout import run_fanout

    mod = ctx.judge_mod
    calls: list[tuple[dict, list]] = []
    for chunk in chunks:
        extraction = results.get(chunk["id"])
        if extraction is None:
            continue
        sibs = sibling_by_id.get(chunk["id"])
        sib_ctx = (
            _BatchSiblings(chunks=sibs, prev_end=prev_end_by_id, attachable=attachable)
            if sibs and retry_supported
            else None
        )
        items = []
        for j, raw_claim in enumerate(extraction.get("claims", [])):
            res, _owner, reatt, _view = _support_pre(raw_claim, chunk, ctx, sib_ctx)
            if not reatt and ctx.asks_judge(res):
                items.append(mod.JudgeItem((str(chunk["chunk_id"]), j), raw_claim, res))
        calls.extend((chunk, part) for part in mod.split_calls(items))
    counters[SUPPORT_JUDGE_PREFIX + "calls"] = len(calls)
    if not calls:
        return
    model = str(ext["endpoint"])
    timeout = float(ext["llm_read_timeout_s"])

    ctx.judge_model = model
    # R-131-18 review r1 MINOR-3: the job of this pass (the client's per-job DispatchContext; None outside a job)
    job_id = getattr(getattr(llm, "dispatch_ctx", None), "job_id", None)

    def one(arg: tuple[int, tuple[dict, list]]) -> list:
        idx, (chunk, part) = arg
        unit = f"support_judge:p{phase}:c{idx}:n{len(part)}"
        with gateway_ledger.request_unit(unit):
            got = mod.call_chunk(
                llm,
                model=model,
                view=ctx.view(chunk),
                section=str(chunk.get("section") or ""),
                items=part,
                read_timeout_s=timeout,
            )
        # R-131-18: every answer carries the ledger unit of its call (the ledger row names the engine that answered)
        return [dataclasses.replace(a, request_unit=unit, job_id=job_id) for a in got]

    answers = run_fanout(list(enumerate(calls)), one, k=max(1, k), on_tick=heartbeat)
    for (_chunk, part), got in zip(calls, answers, strict=True):
        for it, ans in zip(part, got, strict=True):
            ctx.judge_answers[it.key] = ans


def _capture_support(dec: _SupportOutcome) -> dict:
    """The claimcapture.v2 ``support_v2`` field: the support record + what v2 decided for it."""
    return {
        **dec.record,
        "v2_outcome": dec.outcome,
        "v2_owner_chunk_id": str(dec.owner["chunk_id"]),
    }


def _stage_claim_v2(
    raw_claim: dict,
    chunk: dict,
    canon_text: str,
    prev_text_end: int | None,
    *,
    reference_plane: bool,
    counters: dict,
    confs: list[float],
    siblings: _BatchSiblings | None,
    reattribution: dict | None,
    capture: list[dict] | None,
    ctx: _SupportCtx,
    hold: list[dict] | None = None,
) -> StagedClaim | None:
    """``support_validator = "v2"``: the support verdict DECIDES (PLAN-r5 section 2 dispositions).

    SUPPORTED -> stored under the cell's normal posture; PARTIAL -> stored, carrying the support
    record whose verdict resolve turns into advisory_reason 'support_partial' (R-131-12);
    UNSUPPORTED and NO_READING -> dropped per claim, counted as ``grounding_failures`` (so
    citation_fail_rate counts them, Q10) and by reason under ``support_drop.<reason>``. The
    offsets_recovered* counters are never bumped here (written 0 for one release, Q10); the tier
    histogram is ``support_tier.<tier>``. claim_id hashes the v2 span (S8 recipe unchanged)."""
    dec = _support_decide_safe(raw_claim, chunk, canon_text, prev_text_end, ctx, siblings)
    res = dec.result
    # FA-GUARD floor: a judge answer the first decision consumed is counted even when the floor's rule-off decision
    # stands (support_judge.judged still equals the answers consumed; support_judge.floored counts those claims)
    _count_judge(counters, _judge_record(dec))
    _count_boundary(counters, dec)
    if dec.floored_judge is not None:
        counters[SUPPORT_JUDGE_PREFIX + "floored"] = (
            counters.get(SUPPORT_JUDGE_PREFIX + "floored", 0) + 1
        )
    tier_key = SUPPORT_TIER_PREFIX + res.tier
    counters[tier_key] = counters.get(tier_key, 0) + 1
    tier = f"support:{res.tier}"
    if dec.outcome == "grounding_failure":
        counters["grounding_failures"] += 1
        drop_key = SUPPORT_DROP_PREFIX + (res.reason or str(res.verdict))
        counters[drop_key] = counters.get(drop_key, 0) + 1
        if capture is not None:
            capture.append(
                _capture_record(
                    raw_claim,
                    chunk,
                    False,
                    tier,
                    "grounding_failure",
                    support=_capture_support(dec),
                )
            )
        if _decide_hooks.collecting_now():
            # Session 143 (R-143-11 / R-143-61): RECORD d3's verdict question beside the judge on a judged claim; d3
            # decides nothing. A ContextVar read when no recorder is active (every lever off).
            _note_support_record(ctx, chunk, raw_claim, dec, None)
        return None
    if dec.outcome == "overlap_dropped":
        counters["overlap_dropped"] += 1
        # OI-1250 F-A (D-2375): with a `hold` sink (the lever on) the dropped claim is minted exactly as a kept one
        # (the v2 span, the canon slice ground_claim accepted in the decision, its support record) and HELD for the
        # document's admission after all passes; no counter moves and nothing is staged here (`confs` untouched).
        held: StagedClaim | None = None
        if hold is not None:
            assert dec.char_start is not None and dec.char_end is not None and dec.quote is not None
            held = _mint_staged(
                raw_claim,
                dec.owner,
                dec.char_start,
                dec.char_end,
                dec.quote,
                reference_plane=reference_plane,
                confs=[],
                support=dec.record,
            )
            hold.append({"claim": held, "chunk": dec.owner})
        if capture is not None:
            rec = _capture_record(
                raw_claim,
                chunk,
                False,
                tier,
                "overlap_dropped",
                owner=dec.owner if dec.reattributed else None,
                support=_capture_support(dec),
            )
            if held is not None:
                rec["held_claim_id"] = held.claim_id
            capture.append(rec)
        if _decide_hooks.collecting_now():
            _note_support_record(ctx, chunk, raw_claim, dec, None)
        return None
    if res.verdict == support_mod.Verdict.PARTIAL:
        counters["support_partial"] = counters.get("support_partial", 0) + 1
    for k in support_anchor_keys(dec.record):
        counters[SUPPORT_ANCHOR_PREFIX + k] = counters.get(SUPPORT_ANCHOR_PREFIX + k, 0) + 1
    if dec.reattributed:
        counters["sibling_reattributed"] = counters.get("sibling_reattributed", 0) + 1
        if reattribution is not None:
            reattribution["chunk"] = dec.owner
    assert dec.char_start is not None and dec.char_end is not None and dec.quote is not None
    staged = _mint_staged(
        raw_claim,
        dec.owner,
        dec.char_start,
        dec.char_end,
        dec.quote,
        reference_plane=reference_plane,
        confs=confs,
        support=dec.record,
    )
    if capture is not None:
        capture.append(
            _capture_record(
                raw_claim,
                chunk,
                False,
                tier,
                "kept",
                staged=staged,
                owner=dec.owner if dec.reattributed else None,
                support=_capture_support(dec),
            )
        )
    if _decide_hooks.collecting_now():
        _note_support_record(ctx, chunk, raw_claim, dec, staged.claim_id)
    return staged


def _mint_staged(
    raw_claim: dict,
    owner: dict,
    char_start: int,
    char_end: int,
    quote: str,
    *,
    reference_plane: bool,
    confs: list[float],
    support: dict | None,
) -> StagedClaim:
    """Identity + StagedClaim for a v2-kept claim — the SAME recipe as the v1 tail of
    :func:`_stage_claim` (S8: claim_id unchanged), plus the support record."""
    modality = raw_claim["modality"]
    scope = raw_claim.get("scope") or {}
    cid = claim_id(
        owner["chunk_id"],
        char_start,
        char_end,
        raw_claim["entity_surface"],
        raw_claim["attribute_surface"],
        raw_claim["value_raw"],
        modality,
        raw_claim["polarity"],
        scope,
    )
    conf = float(raw_claim["extraction_conf"])
    confs.append(conf)
    return StagedClaim(
        claim_id=cid,
        char_start=char_start,
        char_end=char_end,
        quote=quote,
        entity_surface=raw_claim["entity_surface"],
        attribute_surface=raw_claim["attribute_surface"],
        attribute_hint=raw_claim.get("attribute_hint", "new"),
        value_type=raw_claim["value_type"],
        value_raw=raw_claim["value_raw"],
        value_norm=raw_claim.get("value_norm"),
        modality=modality,
        polarity=raw_claim["polarity"],
        scope=scope,
        source_confidence=raw_claim["source_confidence"],
        extraction_conf=conf,
        language=str(owner.get("language", "und")),
        born_advisory=reference_plane and modality in _ADVISORY_MODALITIES,
        support=support,
    )


#: The sink-error prefix for a shadow-mode v2 code defect (Fable o3l2 r1 MAJOR-1).
SHADOW_SUPPORT_ERROR = "shadow_support_span_error"


def _note_shadow_error(sink: ClaimCaptureSink, sv2: dict) -> None:
    """Record a SHADOW-mode v2 error in the document's capture sink, BOUNDED (Fable o3l2 r2 MINOR-1,
    the A8 precedent of a capped record + an uncapped count): ONE sink-error entry carrying the FIRST
    error verbatim plus ``(+N more)``, rewritten in place, and ``sink.shadow_errors_n`` counting every
    one (surfaced as ``documents.meta.extract_capture.shadow_errors_n``). WARN once per document (the
    sink is per document). Never raises: shadow is dark."""
    sink.shadow_errors_n += 1
    idx = next((i for i, e in enumerate(sink.errors) if e.startswith(SHADOW_SUPPORT_ERROR)), None)
    if idx is None:
        sink.errors.append(
            f"{SHADOW_SUPPORT_ERROR}: {sv2.get('error', '')}: {sv2.get('message', '')}"
        )
        logger.warning(
            "extract: support_validator=shadow recorded a v2 %s (v1 decided; the document is "
            "unaffected): %s",
            sv2.get("error", ""),
            sv2.get("message", ""),
        )
        return
    first = sink.errors[idx].split(" (+", 1)[0]
    sink.errors[idx] = f"{first} (+{sink.shadow_errors_n - 1} more)"


def _staged_dict(sc: StagedClaim) -> dict:
    """``asdict(sc)`` for the chunk_extractions payload — WITHOUT the ``support`` key when it is
    None, so a v1 payload is byte-for-byte today's shape (the key exists only under v2). OI-1250 F-A: likewise without
    the ``overlap_admit`` stamp when it is None (only an admitted claim carries it)."""
    d = asdict(sc)
    if d.get(SUPPORT_RECORD_KEY) is None:
        d.pop(SUPPORT_RECORD_KEY, None)
    if d.get(overlap_admit_mod.STAMP_KEY) is None:
        d.pop(overlap_admit_mod.STAMP_KEY, None)
    return d


def _accepts_support_kwarg(stage_claim: Callable) -> bool:
    """True iff ``stage_claim`` NAMES a ``support`` parameter (the :func:`_accepts_capture_kwarg`
    shape: a ``**kwargs`` wrapper or an un-introspectable callable gets NO pass)."""
    try:
        params = inspect.signature(stage_claim).parameters
    except (TypeError, ValueError):
        return False
    p = params.get("support")
    return p is not None and p.kind in (p.KEYWORD_ONLY, p.POSITIONAL_OR_KEYWORD)


def _stage_claim(
    raw_claim: dict,
    chunk: dict,
    canon_text: str,
    prev_text_end: int | None,
    *,
    reference_plane: bool,
    counters: dict,
    confs: list[float],
    siblings: _BatchSiblings | None = None,
    reattribution: dict | None = None,
    capture: list[dict] | None = None,
    support: _SupportCtx | None = None,
    hold: list[dict] | None = None,
) -> StagedClaim | None:
    """Offset-recover → sibling-reground → overlap-drop → ground → identity for one claim.

    ``support`` (OI-603 lane L2, keyword-only, passed ONLY when ``[extraction].support_validator``
    is not "v1"): mode "v2" hands the claim to :func:`_stage_claim_v2` (the support verdict
    decides); mode "shadow" runs THIS function unchanged and, only when capturing, records the
    v2 decision beside each capture record (``support_v2``) — counters, return value and payload
    identical to v1. ``None`` (the default, and every v1 call) is today's path byte for byte.

    Returns a grounded StagedClaim, or None if it was dropped (counters bumped).

    ``siblings`` (OI-161, optional) enables the batch cross-attribution retry described in
    :func:`_reground_in_siblings`. When it fires, the claim is re-attributed BEFORE
    ``claim_id`` is minted (identity hashes over the corrected chunk) and the caller is told
    which chunk now owns it via the ``reattribution`` out-dict (``{"chunk": <chunk dict>}``) —
    the claim belongs in THAT chunk's ``chunk_extractions`` payload, not the emitting one.
    Both default to ``None``: with no siblings the behaviour is byte-for-byte what it was.

    ``capture`` (plan CITEFAIL ROW 3, OI-603; optional, keyword-only) receives exactly ONE record
    per call — appended at each of the three exits, beside the counter it mirrors — naming the
    tier that placed the quote, the outcome and the model's quote/offsets (see
    :mod:`km.claims.claimcapture`). It is diagnostic only: the return value and every counter
    are identical with or without it. ``None`` (the default) records nothing.

    ``hold`` (OI-1250 F-A, D-2375; optional, keyword-only, passed ONLY with ``[extraction].overlap_admit`` on and a
    callable that NAMES it): at the #11 ownership drop the claim is minted as a kept claim would be and appended as
    ``{"claim": StagedClaim, "chunk": <the chunk it is attributed to>}`` instead of being discarded; the return value
    (None), every counter and the capture outcome (``overlap_dropped``, plus ``held_claim_id``) are unchanged. The
    staging loop routes it to the payload; :mod:`km.claims.overlap_admit` decides it after all passes.
    """
    counters["raw_claims"] += 1
    # OI-135: scrub C0 controls (and non-finite value_norm floats) from the model-emitted
    # fields BEFORE the quote is located/grounded and BEFORE claim_id hashing, so identity
    # is computed over exactly what gets persisted (idempotent across re-extractions) and
    # a quote whose only defect is a stray control char still grounds. Canon is already
    # C0-free (the typography choke point), so a scrubbed quote grounds identically to an
    # unscrubbed clean one. One call covers the nested `span`, `scope` and `value_norm`.
    raw_claim = _scrub_payload(raw_claim)
    if support is not None and support.mode == "v2":
        return _stage_claim_v2(
            raw_claim,
            chunk,
            canon_text,
            prev_text_end,
            reference_plane=reference_plane,
            counters=counters,
            confs=confs,
            siblings=siblings,
            reattribution=reattribution,
            capture=capture,
            ctx=support,
            hold=hold,
        )
    # Shadow (lever "shadow", capturing only): the v2 decision, PURE (no counter, no capture of
    # its own). Shadow is DARK (Fable o3l2 r1 MAJOR-1; r2 NIT-2: against ANY exception of the v2
    # arm, the write_capture precedent): v1 decides, so a SupportSpanError (a v2 code defect) or any
    # other exception is RECORDED as this record's support_v2 {error, message, rule} — the staging loop
    # copies it into the sink's errors and logs once per document — and never fails the document
    # v1 extracted soundly. (Under "v2" the same error RAISES: there it is the deciding path.)
    # None under v1: nothing below changes.
    shadow_cap: dict | None = None
    if support is not None and capture is not None:
        try:
            shadow_cap = _capture_support(
                _support_decide(raw_claim, chunk, canon_text, prev_text_end, support, siblings)
            )
        except Exception as exc:  # noqa: BLE001 — shadow is a diagnostic arm (Fable o3l2 r2 NIT-2)
            shadow_cap = {
                "error": type(exc).__name__,
                "message": str(exc),
                "rule": support_mod.VALIDATOR_VERSION,
            }
    span = raw_claim["span"]
    quote = span["quote"]
    local_start = int(span["char_start"])
    local_end = int(span["char_end"])
    chunk_text = str(chunk["text"])

    # Deterministic offset recovery FIRST (Rev 2.1 / T1-DA-2): verbatim quote,
    # unreliable offsets. Only a UNIQUE str.find match is adopted — never guess
    # among ambiguous matches (provenance stays deterministic).
    #
    # OI-487 W12 (session 108): the BOUNDS are tested explicitly. A Python slice CLAMPS an end past
    # the chunk, so a quote verbatim to the chunk's tail with char_end = len + 1 used to pass the
    # slice test, skip every recovery tier below, and then fail ground_claim's bounds/equality test
    # — a byte-exact quote dropped as a grounding failure (measured: the model emitted the claim on
    # every positive record of the synthetic gold, eval/reports/session-108/lanes/d/d1). Nothing new
    # is admitted: the tiers below adopt only a UNIQUE location and ground_claim stays the gate.
    out_of_bounds = local_start < 0 or local_end > len(chunk_text) or local_start > local_end
    tier = "offsets_exact"  # CITEFAIL ROW 3: the locate tier, recorded only when capturing
    if out_of_bounds or chunk_text[local_start:local_end] != quote:
        first = chunk_text.find(quote)
        if first != -1 and chunk_text.find(quote, first + 1) == -1:
            tier = "find_unique"
            local_start, local_end = first, first + len(quote)
            counters["offsets_recovered"] += 1
            if out_of_bounds:
                counters["offsets_recovered_oob"] = counters.get("offsets_recovered_oob", 0) + 1
        else:
            # Whitespace-insensitive fallback (live-E2E take-4: the model re-wraps
            # hard-line-wrapped source when quoting). On a unique match the quote is
            # REPLACED by the exact original slice — provenance stays byte-exact.
            located = _ws_insensitive_locate(chunk_text, quote)
            tier = "ws_insensitive"
            if located is None:
                # Last-resort stripped tier (OI-77): the model DROPPED whitespace that
                # canon preserves — a mid-word hard-wrap (canon "специфи\n\nкациям"
                # quoted CLOSED as "спецификациям"), which the one-space locate above
                # cannot recover. Unique + chunk-scoped only, so the ambiguity stays
                # bounded; the exact-original-slice replacement below keeps grounding
                # byte-exact. A non-unique / genuinely-absent stripped match returns
                # None → the claim still DROPS at the grounding gate.
                located = _ws_stripped_locate(chunk_text, quote)
                tier = "ws_stripped"
                if located is not None:
                    # F2 (review): the stripped tier carries the highest false-recovery risk of
                    # the four — count it separately so a spike is discoverable (OI-29), not hidden
                    # in the aggregate offsets_recovered. `.get()` so a caller that pre-dates this
                    # key (older counters dict) still works; the production init at ~:700 seeds it.
                    counters["offsets_recovered_ws_stripped"] = (
                        counters.get("offsets_recovered_ws_stripped", 0) + 1
                    )
                else:
                    # OI-208 punctuation-fold tier, LAST because the ws tiers are cheaper and
                    # settle the common case. The class is citation/reference-row punctuation
                    # (quote-mark drop/swap, dash variant, `[12]` marker, `(PDF)`/URL
                    # parenthetical); the exact-original-slice replacement below keeps grounding
                    # byte-exact, and a non-unique fold returns None so the claim still DROPS.
                    # Counted separately for the same OI-29 discoverability reason as F2.
                    located = _punct_fold_locate(chunk_text, quote)
                    tier = "punct_fold"
                    if located is not None:
                        counters["offsets_recovered_punct_fold"] = (
                            counters.get("offsets_recovered_punct_fold", 0) + 1
                        )
                    elif _fa_tier_applies(chunk):
                        # FA-1b.3 Persian fold tier, LAST and fa-only (Farsi DESIGN §2.2): the
                        # quote's ي/ك, ZWNJ/space, harakat, tatweel, bidi-mark or digit-class
                        # variants. Same exact-slice replacement below; counted separately
                        # (`.get()`, never seeded, so a non-fa document's counters are unchanged).
                        located = _persian_fold_locate(chunk_text, quote)
                        tier = "fa_fold"
                        if located is not None:
                            counters["offsets_recovered_fa_fold"] = (
                                counters.get("offsets_recovered_fa_fold", 0) + 1
                            )
            if located is not None:
                local_start, local_end = located
                quote = chunk_text[local_start:local_end]
                counters["offsets_recovered"] += 1
                if out_of_bounds:
                    counters["offsets_recovered_oob"] = counters.get("offsets_recovered_oob", 0) + 1
            else:
                tier = "none"
        # still unlocated / ambiguous → fall through; grounding drops it below.

    char_start, char_end = to_canonical_span(int(chunk["char_start"]), local_start, local_end)

    # Pinned Task-6 step-5 order (T6-DA-2): ground FIRST (grounding failures
    # counted), THEN owned_by_previous. An ungroundable claim whose bogus offsets
    # land inside the leading-overlap region must count as a grounding_failure —
    # not be masked as overlap_dropped (which would under-count citation_fail_rate
    # and could hide a Gate-C CITATION_FAIL). A verbatim-grounded overlap claim is
    # still dropped as owned_by_previous, so the happy path is unchanged.
    owner = chunk
    prev_end = prev_text_end
    reattributed = False
    if not ground_claim(canon_text, char_start, char_end, quote):
        # OI-161: before counting a citation failure, ask whether the quote is verbatim in a
        # chunk that was co-presented in the SAME request (batch cross-attribution). A UNIQUE
        # sibling hit re-attributes the claim; 0 or >=2 hits fall through to the failure path
        # exactly as before. The retry is for quotes ABSENT from the attributed chunk only:
        # a quote that IS here but occurs >= 2x failed on AMBIGUITY, and moving it to a
        # sibling would be a guess (_occurs_in_chunk).
        alt = (
            _reground_in_siblings(quote, canon_text, siblings)
            if siblings and not _occurs_in_chunk(chunk_text, quote, fa_tier=_fa_tier_applies(chunk))
            else None
        )
        if alt is None:
            counters["grounding_failures"] += 1
            if capture is not None:
                capture.append(
                    _capture_record(
                        raw_claim,
                        chunk,
                        out_of_bounds,
                        tier,
                        "grounding_failure",
                        support=shadow_cap,
                    )
                )
            return None
        owner, char_start, char_end, quote = alt
        reattributed = True
        tier = "sibling"
        # `alt is not None` already implies `siblings` (it is the only producer above); the
        # explicit test is what makes that implication checkable rather than assumed.
        if siblings is not None and siblings.prev_end is not None:
            prev_end = siblings.prev_end.get(str(owner["id"]))
    if owned_by_previous(prev_end, char_start, char_end):
        counters["overlap_dropped"] += 1
        # OI-1250 F-A: the v1 hold — the v1 tail's recipe below, which is _mint_staged without a support record
        held_v1: StagedClaim | None = None
        if hold is not None:
            held_v1 = _mint_staged(
                raw_claim,
                owner,
                char_start,
                char_end,
                quote,
                reference_plane=reference_plane,
                confs=[],
                support=None,
            )
            hold.append({"claim": held_v1, "chunk": owner})
        if capture is not None:
            rec = _capture_record(
                raw_claim,
                chunk,
                out_of_bounds,
                tier,
                "overlap_dropped",
                owner=owner if reattributed else None,
                support=shadow_cap,
            )
            if held_v1 is not None:
                rec["held_claim_id"] = held_v1.claim_id
            capture.append(rec)
        return None
    if reattributed:
        # Counted only for a SURVIVING re-attribution (an overlap-dropped one returns above),
        # so this doc counter is exactly the number of grounding failures the retry avoided.
        counters["sibling_reattributed"] = counters.get("sibling_reattributed", 0) + 1
        if reattribution is not None:
            reattribution["chunk"] = owner

    modality = raw_claim["modality"]
    born_advisory = reference_plane and modality in _ADVISORY_MODALITIES
    scope = raw_claim.get("scope") or {}
    cid = claim_id(
        owner["chunk_id"],  # OI-161: the chunk that OWNS the span, after any re-attribution
        char_start,
        char_end,
        raw_claim["entity_surface"],
        raw_claim["attribute_surface"],
        raw_claim["value_raw"],
        modality,
        raw_claim["polarity"],
        scope,
    )
    conf = float(raw_claim["extraction_conf"])
    confs.append(conf)
    staged = StagedClaim(
        claim_id=cid,
        char_start=char_start,
        char_end=char_end,
        quote=quote,
        entity_surface=raw_claim["entity_surface"],
        attribute_surface=raw_claim["attribute_surface"],
        attribute_hint=raw_claim.get("attribute_hint", "new"),
        value_type=raw_claim["value_type"],
        value_raw=raw_claim["value_raw"],
        value_norm=raw_claim.get("value_norm"),
        modality=modality,
        polarity=raw_claim["polarity"],
        scope=scope,
        source_confidence=raw_claim["source_confidence"],
        extraction_conf=conf,
        language=str(owner.get("language", "und")),
        born_advisory=born_advisory,
    )
    if capture is not None:
        capture.append(
            _capture_record(
                raw_claim,
                chunk,
                out_of_bounds,
                tier,
                "kept",
                staged=staged,
                owner=owner if reattributed else None,
                support=shadow_cap,
            )
        )
    return staged


def _capture_record(
    raw_claim: dict,
    chunk: dict,
    oob: bool,
    tier: str,
    outcome: str,
    *,
    staged: StagedClaim | None = None,
    owner: dict | None = None,
    support: dict | None = None,
) -> dict:
    """One CITEFAIL ROW 3 capture record. The model's quote/offsets are read from the (scrubbed)
    ``span`` dict, which the locate tiers never mutate (they rebind the local ``quote``).
    ``support`` (OI-603 L2, shadow / v2 only) rides as the record's ``support_v2`` field."""
    span = raw_claim["span"]
    return claim_record(
        raw_claim=raw_claim,
        chunk=chunk,
        model_quote=str(span["quote"]),
        model_start=int(span["char_start"]),
        model_end=int(span["char_end"]),
        oob=oob,
        tier=tier,
        outcome=outcome,
        staged=(
            {
                "claim_id": staged.claim_id,
                "quote": staged.quote,
                "char_start": staged.char_start,
                "char_end": staged.char_end,
            }
            if staged is not None
            else None
        ),
        owner=owner,
        support=support,
    )


def _record_sibling_reattribution_drop(target_cid: uuid.UUID, n: int) -> None:
    """OI-29 session B — persist the sibling-reattribution DROP (design §2.2, class
    ``claims.sibling_reattribution_drop``).

    This is the shape the epic exists to abolish: claims that were already counted as
    RECOVERED by the cross-attribution retry are then discarded because the owning chunk has
    no payload, and the only trace was a ``log.warning`` — nothing persisted, nothing
    queryable, nothing alertable, and the doc-level counter still reporting the recovery.

    ⚠ DEVIATION FROM THE DESIGN'S LETTER, deliberately. §7.1 stages this as "a counter on
    ``extraction_passes``". That table is all-scalar-columns with no jsonb
    (see ``_write_sibling_reattribution_marker``), so a counter there means a MIGRATION plus a
    ``PassRecord`` field for an event that is defensive and expected to be unreachable — a
    schema change bought for a counter that should always read zero. A ledger row is the
    cheaper and better-shaped home: the class is genuinely EVENT-shaped (each drop is one
    individually-meaningful occurrence with a subject), the ledger already exists, and the
    class registration moves N → E rather than staying unsurfaceable. Recorded in the lane's
    orchestrator-patches file.

    The writer never raises; this wrapper adds a belt-and-braces guard because it sits inside
    the extraction hot path, where an exception would cost a whole document's claims.
    """
    try:
        record_degradation(
            "claims.sibling_reattribution_drop",
            severity="warn",
            subject_type="chunk",
            subject_id=str(target_cid),
            detail={"claims_dropped": int(n)},
        )
    except Exception as exc:  # noqa: BLE001 — telemetry must never break extraction
        logger.warning("extract: sibling-drop ledger write failed (ignored): %s", exc)


def _clear_last_endpoint(llm: object) -> None:
    """Forget any endpoint left on THIS thread before a batch starts.

    ``LLMClient._note_endpoint`` only WRITES when the response carries ``X-KM-Endpoint``, and
    ``run_fanout``'s pool reuses threads: with more batches than threads, a batch whose final
    response lacks the header would otherwise inherit the endpoint of the previous batch that
    ran on the same thread — a stale attribution that is indistinguishable from a true one.
    Absent beats false, so every batch starts from None. Never raises: a duck-typed fake or a
    read-only stand-in that refuses the assignment simply keeps its own semantics.
    """
    try:
        llm.last_endpoint = None  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover - a fake that forbids the attribute
        pass


def _note_batch_endpoint(
    index: int, endpoint: str | None, sink: Callable[[int, str], None] | None
) -> None:
    """Report ``batch index -> engine`` to the caller's sink, if there is one.

    ``endpoint`` is None on every dark (``KM_DISPATCH_URL`` unset) run — the client only
    reads ``X-KM-Endpoint`` when it is talking to the dispatcher — and whenever a batch made
    no successful call. None is NOT recorded: an absent key reads as "unattributed", which is
    true, where a null value would read as "the dispatcher chose nothing".
    """
    if sink is None or not endpoint:
        return
    sink(index, endpoint)


def extract_chunks(
    llm: ExtractorLLM,
    cfg: object,
    chunks: list[dict],
    *,
    known_attributes: list[dict],
    known_concepts: list[str] | None,
    canon_text: str,
    heartbeat: Callable[[], None] | None = None,
    phase: int = 0,
    k: int = 1,
    on_batch_endpoint: Callable[[int, str], None] | None = None,
    system_prompt: str | None = None,
    max_batch_override: int | None = None,
    isolate: frozenset[str] = frozenset(),
    truncated_ids: set[str] | None = None,
    lone_truncated_ids: set[str] | None = None,
    capture: ClaimCaptureSink | None = None,
    prompt_variant: str | None = None,
) -> tuple[dict[uuid.UUID, dict], dict]:
    """Run batch → validate → repair-once → ground → overlap-drop for `chunks`.

    `chunks` are dicts carrying: ``id`` (envelope key; round-trips the model
    output), ``chunk_id`` (UUID), ``language``, ``section``, ``text`` (chunk-local
    frame), ``char_start`` (canonical base offset), ``char_end`` (canonical),
    ``kind``, ``token_count``. Returns ``({chunk_id: payload}, doc_counters)`` —
    a `chunk_extractions.payload` per chunk that produced valid JSON (even with
    zero claims), and the doc-level counters Gate C consumes. Reference-plane
    mode is ``known_concepts is not None``.

    Single code path for the stage handler and the live eval adapter (Fixed
    interfaces) — the ``heartbeat`` hook (optional) is fired between batches by
    the stage; the eval adapter passes ``None``.

    ``k`` (OI-102) is the within-document batch fan-out width. ``k<=1`` (the default)
    is the ORIGINAL strictly-serial loop, byte-for-byte — heartbeat threaded into the
    bisection recursion so its per-request cadence is preserved. ``k>1`` runs the
    top-level batches on up to ``k`` threads via ``km.common.fanout.run_fanout``, each
    batch accumulating into FRESH LOCAL counter/result dicts that are merged additively in
    submission (== batch) order on the calling thread — provably identical to the serial
    result because the batch subtree only ever touches its own truncation/repair/json
    tallies. Under fan-out heartbeats move to ``run_fanout``'s calling-thread tick (worker
    threads get ``heartbeat=None``) so the 2/0 QueuePool premise is untouched.

    ``k`` is a FIXED width, never a live sample: since the dispatcher cut-over (OI-102,
    design Rev 4 §0a) every request self-admits at the km-dispatch proxy, so the client-side
    width arithmetic — ``k_provider``, the stream budgets, the loan gate — is deleted. Issuing
    wide and letting the proxy admit IS the admission control.

    ``on_batch_endpoint`` (optional) is called ``(batch_index, endpoint)`` for each top-level
    batch that reported one, where ``endpoint`` is ``llm.last_endpoint`` read ON THE THREAD
    THAT MADE THE CALL (it is thread-local — see
    :attr:`km.common.llm.LLMClient.last_endpoint`) and carried back with that batch's result.
    It is NEVER read from shared client state on the calling thread, which under a 16-wide
    fan-out would attribute every batch to whichever thread happened to finish last. Indices
    are SUBMISSION indices and ``run_fanout`` returns in submission order, so index ``i`` is
    ``batches[i]`` on both the serial and the fan-out path.

    ``system_prompt`` (session 102, W8-4 step 5 row 2 — the B3 arm seam) is the OPTIONAL
    already-rendered extractor system message. ``None`` (the default, and what the stage
    handler and every production caller pass) is the deployed ``prompts/extractor/v1.md``
    loader, byte for byte. It is threaded to BOTH render sites — the empty-chunk HEAD render
    that sizes batches, and the per-batch ``render`` closure whose messages every generation
    and every repair-once retry re-sends — because threading one only either mis-sizes batches
    or leaves the real generations on the deployed prompt (Fable round-2 F-R2-4). No arm NAME
    and no arm registry exists under ``src/km``.

    Session 120 lane SHRINK (TAIL T2-A, per-batch rule R-122-44 / OI-583): ``max_batch_override``
    / ``isolate`` reach :func:`_plan_batches` unchanged (defaults = the shipped plan).
    ``truncated_ids`` (optional sink) receives the envelope ids of every TOP-LEVEL batch whose
    request subtree truncated at least once (read off :data:`_TRUNC_EVENTS`, so B1's rollback
    cannot hide a truncation that bisection recovered). ``lone_truncated_ids`` (optional sink)
    receives the ids of chunks that TRUNCATED ALONE — a singleton batch (planned alone, e.g.
    isolated under the per-batch rule) that still truncates and settles as a json_failure
    (R-122-44: such a chunk is split or flagged; the extract stage cannot re-chunk canon, so it
    is flagged here and the caller records it durably in the marker). ``None`` (the default)
    records nothing.

    Session 123 plan CITEFAIL ROW 3 (OI-603): ``capture`` (optional sink, see
    :mod:`km.claims.claimcapture`) receives this pass's claim records — the model's RAW claim
    dict, snapshotted before the attribute-hint coercion, joined to the record ``_stage_claim``
    appends — then the pass's retention rule and summary. It is handed to ``_stage_claim`` ONLY
    when that callable NAMES ``capture`` (:func:`_accepts_capture_kwarg`); otherwise the sink is
    marked ``wrapped`` and records nothing. ``None`` (the default) is today's path byte for byte;
    the returned payloads and counters never depend on it.

    ``prompt_variant`` (session 146 build B1; DESIGN-XPROMPT r1.1 5.2-5.4; ADOPT-XP2A, owner R-146-47, DESIGN-ADOPT-XP2A
    D4): the claims prompt, resolved by :func:`km.claims.unit_extract.effective_variant`. ``None`` (the default; the
    stage handler passes nothing) follows the lever ``[extraction.unit_indexed].prompt_variant``; ``"r5a"``
    (``unit_extract.BASE_PROMPT``) is today's prompts whatever the lever says; a name of the variant table
    (:mod:`km.claims.unit_extract_xp1`: the production value "xp2a", or an eval-only name) is that variant, refused
    with the unit-indexed mode off. Under a variant the claims-pass prompt, the guided schema, the translation and the
    envelope validator become the variant's and the per-pass counters gain its ``xp1.*`` keys; under the base prompts
    the path is today's byte for byte. An explicit ``system_prompt`` with no ``prompt_variant`` under a variant lever
    REFUSES (D4's guard: a caller's own prompt says which schema family it belongs to).
    """
    ext = _ext_cfg(cfg)
    reference_plane = known_concepts is not None
    # `float`, not `int`: the tallies are integers but the four DERIVED counters written at the
    # end of this function (conf_stddev, json_validity, citation_fail_rate and the zero-chunk
    # short-circuit's defaults) are ratios.
    counters: dict[str, float] = {
        "raw_claims": 0,
        "json_failures": 0,
        "repair_retries": 0,
        "truncation_failures": 0,
        "grounding_failures": 0,
        "overlap_dropped": 0,
        "offsets_recovered": 0,
        "offsets_recovered_ws_stripped": 0,  # F2: the highest-risk recovery tier, separately visible
        "offsets_recovered_punct_fold": 0,  # OI-208: the punctuation-fold tier, separately visible
        # OI-487 W12: recoveries whose model offsets were OUT OF BOUNDS (see _stage_claim)
        "offsets_recovered_oob": 0,
        "budget_overflow": 0,
        # Track 1: chunks whose extraction was recovered from a TRUNCATED batch body. Never
        # reset by bisection (a salvage that happened, happened) — the durable recovery
        # signal persisted per pass into km.extraction_passes.salvaged_chunks (0021).
        "salvaged_chunks": 0,
        # OI-161: claims recovered from a batch cross-attribution (the model filed a
        # co-presented sibling chunk's text under this chunk's id). Zero on a clean doc.
        "sibling_reattributed": 0,
    }
    # Session 108 X.1 (OI-487 claims-S3): the attribute_hint enum. Lever read strictly (a
    # non-boolean raises). ON: the per-document names ride a per-call COPY of `ext` to every
    # generation (see _extract_extra_body) and the staging loop below coerces off-list hints.
    # The coercion counter exists ONLY with the lever on, so the flags-off counter shape is
    # unchanged (the header_injections precedent).
    hint_enum_on = _attribute_hint_enum_on(ext)
    if hint_enum_on:
        counters["attribute_hint_coerced"] = 0
    # D-378 unit-indexed mode (DARK by `[extraction.unit_indexed].enabled`): refuse before any model call unless the
    # protocol's preconditions hold; the claims-pass system prompt is the pinned unit-indexed render (an explicit
    # `system_prompt` — the arm seam — still wins); the per-call unit table rides a COPY of `ext` to _generate_batch,
    # and `render` numbers each chunk's text (the markers live in the PROMPT only: every reader below — grounding, the
    # validator, the judge, sibling recovery — reads the caller's original chunk text).
    unit_ctx: unit_extract.UnitContext | None = None
    unit_mode_on = unit_extract.unit_mode(ext) is not None
    # ADOPT-XP2A (DESIGN-ADOPT-XP2A D4): the claims prompt is resolved at ONE point (the lever, or an eval caller's
    # keyword). GUARD: a caller that hands its OWN system prompt must say which schema family it belongs to — under a
    # variant lever it never inherits the variant's schema and translation silently (the arm seam of
    # km.evalx.adapters_live_claims and the eval tools pass BASE_PROMPT or a variant name).
    if (
        system_prompt is not None
        and prompt_variant is None
        and unit_extract.effective_variant(ext) is not None
    ):
        raise ValueError(
            "extract_chunks: an explicit system_prompt under a prompt-variant lever "
            "([extraction.unit_indexed].prompt_variant) needs an explicit prompt_variant "
            f"({unit_extract.BASE_PROMPT!r} for a base-family prompt, or the variant's name)"
        )
    variant = unit_extract.effective_variant(ext, prompt_variant)
    if known_concepts is not None and variant in unit_extract.NO_REFERENCE_PLANE:
        # R-147-54 (D-1853): this prompt has no reference-plane rule and no KNOWN_CONCEPTS line; a list handed to it
        # would render a block the prompt never explains (and set born_advisory). Fail loud, before any model call.
        raise ValueError(
            f"extract_chunks: the claims prompt {variant!r} carries no reference-plane rule "
            "(unit_extract.NO_REFERENCE_PLANE): pass known_concepts=None"
        )
    xp1: Any = None
    if variant is not None:
        from km.claims import unit_extract_xp1 as xp1
    if unit_mode_on:
        unit_extract.require_preconditions(ext)
        if system_prompt is None:
            toml = getattr(cfg, "toml", cfg)
            render_cfg = toml if isinstance(toml, dict) and "languages" in toml else None
            system_prompt = (
                unit_extract.render_unit_prompt(render_cfg)
                if xp1 is None
                else xp1.render_unit_prompt(render_cfg, variant)
            )
    payloads: dict[uuid.UUID, dict] = {}
    # CITEFAIL ROW 3: probed ONCE per call, like the sibling probe (and before the zero-chunk
    # return, so a wrapped _stage_claim is reported on every path). A wrapper that does not NAME
    # `capture` never receives it; the sink says so (meta error "stage_claim_wrapped").
    capture_on = capture is not None and _accepts_capture_kwarg(_stage_claim)
    if capture is not None and not capture_on:
        capture.wrapped = True
    # OI-603 lane L2: the support levers, read STRICTLY here too (every caller of this core — the
    # stage and the eval adapters — refuses an unknown value before any model call). "v1" builds
    # no context and passes no kwarg: the call site below is today's byte for byte. "v2" with a
    # _stage_claim that does not NAME `support` (an instrument wrapper) REFUSES — a wrapper would
    # otherwise run v1 silently under a v2 label. "shadow" through a wrapper records nothing (the
    # capture's own "stage_claim_wrapped" error already says so).
    support_validator, support_judge = _support_levers(ext)
    # OI-1250 F-A: the hold lever, read STRICTLY before any model call (a malformed value costs no pass)
    overlap_lever = overlap_admit_mod.enabled(ext)
    support_ctx: _SupportCtx | None = None
    if support_validator != "v1":
        if _accepts_support_kwarg(_stage_claim):
            support_ctx = _SupportCtx(mode=support_validator)
            # W1-7 / OI-1132: the safe form's lever and counters
            _boundary_setup(support_ctx, ext, counters)
            support_ctx.denials = unworded_denials_lever(ext) if support_ctx.mode == "v2" else "off"
            if support_judge != "off":
                # _support_levers already proved the module present, card-passed and on this STAGE_API.
                support_ctx.judge_mode = support_judge
                support_ctx.judge_mod = importlib.import_module(SUPPORT_JUDGE_MODULE)
                support_ctx.judge_override = support_judge_override(ext)
        elif support_validator == "v2":
            raise ValueError(
                "[extraction].support_validator = 'v2' but the module-global _stage_claim does not "
                "name a `support` parameter (an instrument wrapper) — refusing to run v1 under a "
                "v2 label"
            )
    if unit_mode_on:
        # the markers number the v2 validator's OWN locality units: read through the ONE view path the validator
        # uses (_SupportCtx.view — the same cache), so a marked unit is exactly a unit the validator later reads
        if support_ctx is None:
            raise ValueError("[extraction.unit_indexed] needs the v2 support validator's views")
        sctx = support_ctx
        unit_ctx = unit_extract.UnitContext(
            chunks, lambda c: _locality_units(sctx, dict(c)), variant=variant
        )
        ext = {**ext, _UNIT_CTX_EXT_KEY: unit_ctx}
        # D-383 m3: the translation's counters, seeded ONLY in the mode (the lever-off counter shape is unchanged)
        for key in unit_extract.UNIT_COUNTERS:
            counters[key] = 0
        if xp1 is not None:
            # session 146 B1: the variant's counters, seeded ONLY with the variant
            for key in xp1.COUNTERS:
                counters[key] = 0
    if not chunks:
        counters.update(
            total_chunks=0,
            grounded_claims=0,
            conf_stddev=0.0,
            json_validity=1.0,
            citation_fail_rate=0.0,
        )
        if capture is not None and capture_on:
            capture.end_pass(phase=phase, records=[], chunks=[], counters=counters)
        return payloads, counters

    # The attribute_hint enum names ride a per-call copy of `ext` (`batch_ext`) to the batch planner and every
    # generation; the staging loop below coerces an off-list hint against `hint_allowed`.
    batch_ext = ext
    hint_allowed: frozenset[str] | None = None
    if hint_enum_on:
        hint_names = _hint_enum_names(known_attributes)
        batch_ext = {**ext, _HINT_ENUM_EXT_KEY: hint_names}
        hint_allowed = frozenset(hint_names) | {"new"}

    # head_len is batch-invariant (system prompt + KNOWN_ATTRIBUTES + KNOWN_CONCEPTS).
    head_msgs = render_extractor_call(
        [],
        known_attributes=known_attributes,
        known_concepts=known_concepts,
        reference_plane=reference_plane,
        system_prompt=system_prompt,
    )
    head_len = sum(len(m["content"]) for m in head_msgs)

    batches, overflow = _plan_batches(
        chunks,
        head_len,
        batch_ext,
        phase=phase,
        max_batch_override=max_batch_override,
        isolate=isolate,
    )
    counters["budget_overflow"] = len(overflow)

    # id -> parsed per-chunk extraction, or None (json-failed / overflow).
    results: dict[str, dict | None] = {c["id"]: None for c in overflow}
    # id -> repair retries incurred by the batch this chunk belonged to (for the
    # pinned per-chunk counters shape).
    repair_by_id: dict[str, int] = {}

    # T4 leg / §7 delta 2 — the ONE render seam the dark header injection lives in. The
    # mapping is built here, before batching, from the FULL seq-ordered chunk list (row-group
    # membership is a document-level property, not a batch-level one); `render` is the only
    # consumer, so nothing downstream of it — `_stage_claim`, `_reground_in_siblings`, the
    # gfail recorder — can observe an injected header. Off (the default) it is `{}` and
    # `_inject_table_headers` returns the caller's own list.
    header_prefixes, headers_skipped = _table_header_prefixes(chunks, ext)
    if ext.get("table_header_injection"):
        # Counters exist ONLY on the dark arm, so flags-off counter shape is unchanged.
        counters["header_injections"] = len(header_prefixes)
        counters["header_injection_skipped"] = headers_skipped

    def render(sub: list[dict]) -> list[dict]:
        if unit_ctx is not None:
            sub = unit_ctx.number(sub)
        return render_extractor_call(
            _inject_table_headers(sub, header_prefixes),
            known_attributes=known_attributes,
            known_concepts=known_concepts,
            reference_plane=reference_plane,
            system_prompt=system_prompt,
        )

    counters["n_batches"] = len(batches)
    if k <= 1:
        # ORIGINAL serial loop, unchanged: the real heartbeat is threaded into the
        # bisection recursion so its per-REQUEST cadence is preserved (one top-level batch of 4
        # can fire up to 14 sequential requests, repairs included — the truncation bisect and the
        # R-122-17 schema split share that ceiling — so coarsening to a per-batch beat could exceed
        # stale_running_timeout_s and let the reaper requeue a live job). K=1 == today.
        for i, batch in enumerate(batches):
            _clear_last_endpoint(llm)
            ev0 = _trunc_events()
            _extract_batch_bisecting(
                llm,
                batch_ext,
                batch,
                render,
                head_len,
                counters,
                results,
                repair_by_id,
                heartbeat,
                unit_key=(phase, i),
                lone_truncated=lone_truncated_ids,
            )
            if truncated_ids is not None and _trunc_events() > ev0:
                truncated_ids.update(c["id"] for c in batch)
            _note_batch_endpoint(i, getattr(llm, "last_endpoint", None), on_batch_endpoint)
    else:
        # OI-102: fan the top-level batches out over up to k threads. Each batch gets FRESH
        # LOCAL dicts (the batch subtree touches only truncation/repair/json + its own
        # results/repair), so there is no shared-mutable-state hazard; merge additively in
        # submission (== batch) order on the calling thread. Heartbeat moves to run_fanout's
        # calling-thread tick — worker threads pass heartbeat=None and NEVER open a DB
        # connection or beat (preserves the 2/0 QueuePool premise, tests/unit/test_db_pool.py).
        from km.common.fanout import run_fanout

        def _run_one(
            item: tuple[int, list[dict]],
        ) -> tuple[dict, dict, dict, str | None, bool, set[str]]:
            # XBATCH 6B: the batch INDEX rides with the batch so the unit is set on THIS worker
            # thread (inside _run_batch) — a ContextVar set on the calling thread never gets here.
            index, batch = item
            # Pool threads are REUSED across batches; start from no endpoint (see
            # _clear_last_endpoint) so an unheadered response cannot inherit one.
            _clear_last_endpoint(llm)
            local_counters = {
                "truncation_failures": 0,
                "repair_retries": 0,
                "json_failures": 0,
                # (B2) seeded so the additive merge below carries salvages up from a worker
                # thread; without the key the merge loop would drop them silently.
                "salvaged_chunks": 0,
            }
            local_results: dict = {}
            local_repair: dict = {}
            local_lone: set[str] = set()
            ev0 = _trunc_events()
            _extract_batch_bisecting(
                llm,
                batch_ext,
                batch,
                render,
                head_len,
                local_counters,
                local_results,
                local_repair,
                None,
                unit_key=(phase, index),
                lone_truncated=local_lone,
            )
            # Read on THIS thread, immediately after this batch's own calls, and returned
            # WITH the batch — `last_endpoint` is thread-local precisely so this reads "the
            # engine MY batch went to" rather than "whoever wrote it last".
            return (
                local_counters,
                local_results,
                local_repair,
                getattr(llm, "last_endpoint", None),
                _trunc_events() > ev0,
                local_lone,
            )

        for i, (
            local_counters,
            local_results,
            local_repair,
            endpoint,
            b_trunc,
            local_lone,
        ) in enumerate(run_fanout(list(enumerate(batches)), _run_one, k=k, on_tick=heartbeat)):
            if truncated_ids is not None and b_trunc:
                truncated_ids.update(c["id"] for c in batches[i])
            if lone_truncated_ids is not None:
                lone_truncated_ids.update(local_lone)
            for key, val in local_counters.items():
                # ``.get``: a key only a worker may add (overflow_retries, review m1/m2) is carried up, never a KeyError
                counters[key] = counters.get(key, 0) + val
            results.update(local_results)
            repair_by_id.update(local_repair)
            _note_batch_endpoint(i, endpoint, on_batch_endpoint)

    # OI-161 — batch cross-attribution recovery inputs, all derived from state that already
    # exists here (no new config, no extra model call):
    #   * which chunks shared a REQUEST with each chunk (the top-level batch; see
    #     _reground_in_siblings on why the bisection superset is safe),
    #   * each chunk's own prev_text_end, so a re-attributed claim is overlap-tested against
    #     ITS predecessor (the loop below can only carry the emitting chunk's),
    #   * which chunks produced a payload this pass and can therefore own a claim.
    sibling_by_id: dict[str, tuple[dict, ...]] = {}
    for batch in batches:
        if len(batch) < 2:
            continue
        for c in batch:
            sibling_by_id[c["id"]] = tuple(s for s in batch if s["id"] != c["id"])
    prev_end_by_id: dict[str, int | None] = {}
    # OI-1250 F-A: each chunk's #11 owner (the predecessor text chunk's id), named on a held claim. A chunk of a PARTIAL
    # run taken with the lever on carries its document predecessor (`doc_prev`, load_extract_doc), which the recurrence
    # cannot see when that predecessor is not re-extracted; every other chunk dict has no such key (today's recurrence).
    prev_id_by_id: dict[str, str | None] = {}
    _pe: int | None = None
    _pid: str | None = None
    for c in chunks:  # mirrors the prev_text_end recurrence of the staging loop below
        dp = c.get(_DOC_PREV_KEY)
        prev_end_by_id[c["id"]] = dp["end"] if dp is not None else _pe
        prev_id_by_id[c["id"]] = dp["chunk_id"] if dp is not None else _pid
        if c.get("kind") == "text":
            _pe = int(c["char_end"])
            _pid = str(c["chunk_id"])
    attachable = frozenset(cid for cid, res in results.items() if res is not None)
    # OI-1250 F-A (D-2375): the HOLD, with [extraction].overlap_admit on and a _stage_claim that names `hold` (an
    # instrument wrapper drops as today, loudly). Off: no kwarg, no payload key — today's path byte for byte.
    hold_on = overlap_lever
    if hold_on and not _accepts_hold_kwarg(_stage_claim):
        logger.warning(
            "extract: _stage_claim is patched without a `hold` parameter — overlap-held claims are DROPPED for this "
            "run ([extraction].%s is on)",
            overlap_admit_mod.LEVER_KEY,
        )
        hold_on = False
    #: target chunk_id -> held records whose claim was re-attributed to it (attached after the loop, like `reattributed`)
    reattributed_held: dict[uuid.UUID, list[dict]] = {}
    # A monkeypatched _stage_claim (out-of-tree eval instruments) may predate the OI-161
    # kwargs. Degrade to the pre-OI-161 behaviour for that run rather than crashing — and say
    # so, so the missing recovery is never silent (OI-29 discoverability).
    retry_supported = _accepts_sibling_kwargs(_stage_claim)
    if sibling_by_id and not retry_supported:
        logger.warning(
            "extract: _stage_claim is patched with a pre-OI-161 signature — sibling-chunk "
            "grounding retry DISABLED for this run"
        )
    # OI-603 lane L4: the residual judge's calls happen HERE — after every model batch of the pass and BEFORE the
    # strictly-serial staging loop below (which stays pure: it only READS the answers). Off: nothing runs.
    if support_ctx is not None and support_ctx.judge_mode != "off":
        _run_support_judge(
            llm,
            ext,
            chunks,
            results,
            support_ctx,
            sibling_by_id,
            prev_end_by_id,
            attachable,
            retry_supported,
            k=k,
            heartbeat=heartbeat,
            counters=counters,
            phase=phase,
        )
    #: target chunk_id -> claim dicts re-attributed to it, appended after the staging loop
    #: in (emitting chunk seq, emission) order — deterministic.
    reattributed: dict[uuid.UUID, list[dict]] = {}
    pass_capture: list[dict] = []

    ext_version = str(ext["extractor_version"])
    confs: list[float] = []
    prev_text_end: int | None = None
    # CL-2 (R-126-8 option A): the figure-text fences of THIS canon, scanned once per pass by the
    # shared scanner. A staged claim whose canonical span lies inside one carries the FACT
    # `figure_text = True` (the lever is read at resolve, never here). Set on the RETURNED staged
    # claim, after _stage_claim — which out-of-tree instruments monkeypatch with pinned
    # signatures — so every staging path, a sibling re-attribution included, records it.
    ft_spans = figure_text_spans(canon_text)
    # NOTE (OI-102): the loop BELOW must stay strictly serial in seq order — prev_text_end
    # carries left-to-right overlap ownership across the whole document, so it can never be
    # parallelised. Only the model-I/O batch loop above fans out.
    _delta_keys = ("raw_claims", "grounding_failures", "overlap_dropped")
    for chunk in chunks:  # original (seq) order — overlap ownership is left-to-right
        extraction = results.get(chunk["id"])
        if extraction is not None:
            snapshot = {k: counters[k] for k in _delta_keys}
            chunk_confs: list[float] = []
            staged: list[dict] = []
            chunk_held: list[dict] = []
            # OI-1250 F-A: a partial run's chunk is tested against its DOCUMENT predecessor (`doc_prev`), not the
            # previous re-extracted chunk; absent on every other run (the recurrence, unchanged)
            chunk_prev_end = (
                chunk[_DOC_PREV_KEY]["end"] if _DOC_PREV_KEY in chunk else prev_text_end
            )
            sibs = sibling_by_id.get(chunk["id"])
            sib_ctx = (
                _BatchSiblings(chunks=sibs, prev_end=prev_end_by_id, attachable=attachable)
                if sibs and retry_supported
                else None
            )
            for claim_ix, raw_claim in enumerate(extraction.get("claims", [])):
                if support_ctx is not None:
                    support_ctx.cursor = (str(chunk["chunk_id"]), claim_ix)
                target: dict = {}
                # CITEFAIL ROW 3 (r2 NIT-6): what the model said, VERBATIM — taken before the
                # hint coercion below (a shallow copy; nothing downstream mutates it in place).
                raw_model = dict(raw_claim) if capture_on else None
                # Session 108 X.1 — THE NON-MODEL GUARANTEE (D-IMPL-191): with the lever on, a
                # hint outside (injected names ∪ {"new"}) becomes "new" and is counted. Set
                # equality against strings the CODE rendered, never a free-text compare; the
                # grammar only steers (salvaged chunks validate against the BASE schema).
                # claim_id never hashes the hint, so identity is untouched. Lever off: skipped.
                if hint_allowed is not None and raw_claim.get("attribute_hint", "new") not in (
                    hint_allowed
                ):
                    raw_claim = {**raw_claim, "attribute_hint": "new"}
                    counters["attribute_hint_coerced"] += 1
                # The OI-161 kwargs are passed ONLY when this chunk actually HAS siblings.
                # `_stage_claim` is monkeypatched by out-of-tree instruments (e.g.
                # eval/tools/ab_extract_driver.py's grounding-failure classifier) with wrappers
                # pinned to the pre-OI-161 seven-parameter signature; an unconditional kwarg
                # would TypeError on the first staged claim of every doc. Gating on `sib_ctx`
                # also keeps the no-sibling call site byte-for-byte what it was.
                extra_kw: dict[str, Any] = (
                    {"siblings": sib_ctx, "reattribution": target} if sib_ctx else {}
                )
                one: list[dict] = []
                if capture_on:
                    extra_kw["capture"] = one
                if support_ctx is not None:
                    extra_kw["support"] = support_ctx
                one_held: list[dict] = []
                if hold_on:
                    extra_kw["hold"] = one_held
                sc = _stage_claim(
                    raw_claim,
                    chunk,
                    canon_text,
                    chunk_prev_end,
                    reference_plane=reference_plane,
                    counters=counters,
                    confs=chunk_confs,
                    **extra_kw,
                )
                for h in one_held:
                    # OI-1250 F-A: the held claim gets the kept claim's figure-text FACT (the same scanner) and goes to
                    # the payload of the chunk it is attributed to, naming that chunk's #11 owner
                    hc: StagedClaim = h["claim"]
                    if ft_spans and span_in_figure_text(hc.char_start, hc.char_end, ft_spans):
                        hc = replace(hc, figure_text=True)
                    att = h["chunk"]
                    rec = overlap_admit_mod.held_record(
                        overlap_admit_mod.HeldClaim(
                            hc, str(att["chunk_id"]), prev_id_by_id.get(str(att["id"]))
                        )
                    )
                    if att["id"] == chunk["id"]:
                        chunk_held.append(rec)
                    else:
                        reattributed_held.setdefault(att["chunk_id"], []).append(rec)
                if capture is not None and raw_model is not None:
                    if len(one) != 1 and "record_count_mismatch" not in capture.errors:
                        capture.errors.append("record_count_mismatch")
                    for rec in one:
                        rec["raw_model_claim"] = raw_model
                        rec["attribute_hint_coerced"] = raw_model.get(
                            "attribute_hint", "new"
                        ) != raw_claim.get("attribute_hint", "new")
                        pass_capture.append(rec)
                        sv2 = rec.get("support_v2")
                        if isinstance(sv2, dict) and sv2.get("error"):
                            _note_shadow_error(capture, sv2)
                if sc is None:
                    continue
                if ft_spans and span_in_figure_text(sc.char_start, sc.char_end, ft_spans):
                    sc = replace(sc, figure_text=True)
                owner = target.get("chunk")
                if owner is None:
                    staged.append(_staged_dict(sc))
                else:
                    # The payload IS the chunk_extractions row, so a re-attributed claim must
                    # land in the OWNING chunk's payload — its claim_id already hashes over
                    # that chunk. Deferred: the owner may be later in this same loop.
                    reattributed.setdefault(owner["chunk_id"], []).append(_staged_dict(sc))
            confs.extend(chunk_confs)
            # session 146 B1: the staged-record helpers write today's keys byte for byte for a v2 / v1 record and add
            # the prompt variant's staged keys only to a variant record (unit_extract.staged_*_dict)
            relations = [
                unit_extract.staged_relation_dict(
                    StagedRelation(
                        subj_surface=r["subj_surface"],
                        predicate=r["predicate"],
                        obj_surface=r["obj_surface"],
                        quote=r["quote"],
                        extraction_conf=float(r.get("extraction_conf", 1.0)),
                        **unit_extract.variant_relation_fields(r),
                    )
                )
                for r in extraction.get("relations", [])
            ]
            entities = [
                unit_extract.staged_entity_dict(
                    StagedEntity(
                        surface=e["surface"],
                        entity_class=e["entity_class"],
                        type_guess=e["type_guess"],
                        identifiers=e.get("identifiers") or {},
                        **unit_extract.variant_entity_fields(e),
                    )
                )
                for e in extraction.get("entities", [])
            ]
            # Per-chunk counters — the pinned km.chunk_extractions.payload shape
            # (Fixed interfaces / T6-DA-1): {raw_claims, json_failures,
            # repair_retries, grounding_failures, overlap_dropped, conf_stddev}.
            # A chunk with a payload validated JSON, so its json_failures is 0;
            # repair_retries is attributed to the chunk's batch; conf_stddev is
            # over this chunk's own grounded claims.
            # OI-161 adds an OPTIONAL `sibling_reattributed` below, on the chunk that
            # RECEIVES a claim. `raw_claims` / `conf_stddev` stay with the chunk the model
            # EMITTED the claim under (that is what the model actually did), so a receiving
            # chunk can carry more claims than its own raw_claims — by design.
            payloads[chunk["chunk_id"]] = {
                "extractor_version": ext_version,
                "claims": staged,
                "relations": relations,
                "entities": entities,
                "counters": {
                    "raw_claims": counters["raw_claims"] - snapshot["raw_claims"],
                    "json_failures": 0,
                    "repair_retries": repair_by_id.get(chunk["id"], 0),
                    "grounding_failures": (
                        counters["grounding_failures"] - snapshot["grounding_failures"]
                    ),
                    "overlap_dropped": counters["overlap_dropped"] - snapshot["overlap_dropped"],
                    "conf_stddev": statistics.pstdev(chunk_confs) if len(chunk_confs) >= 2 else 0.0,
                },
            }
            if chunk_held:
                # OI-1250 F-A: additive key, present only when this pass held something for the chunk
                payloads[chunk["chunk_id"]][overlap_admit_mod.HELD_KEY] = chunk_held
        if chunk.get("kind") == "text":
            prev_text_end = int(chunk["char_end"])

    # OI-161: attach the re-attributed claims to the payload of the chunk that owns them.
    # `attachable` guarantees that payload exists. Deduped by claim_id — the model can emit
    # the same table row under BOTH ids of one batch, and the payload must not carry the same
    # claim twice (the saturation union collapses by claim_id, the raw payload would not).
    # The per-chunk counter therefore reads "claims ATTACHED here"; the doc counter reads
    # "grounding failures the retry avoided" — they differ only in that degenerate case.
    for target_cid, extra in reattributed.items():
        payload = payloads.get(target_cid)
        if payload is None:
            # Defensive and unreachable while `attachable` gates re-attribution — but LOUD if
            # it ever fires (silent-degradation discoverability, OI-29): the claim is lost and
            # it was already counted as recovered.
            logger.warning(
                "extract: %d sibling-reattributed claim(s) had no payload for chunk %s; dropped",
                len(extra),
                target_cid,
            )
            _record_sibling_reattribution_drop(target_cid, len(extra))
            continue
        seen = {c["claim_id"] for c in payload["claims"]}
        added = 0
        for c in extra:
            if c["claim_id"] in seen:
                continue
            seen.add(c["claim_id"])
            payload["claims"].append(c)
            added += 1
        if added:
            payload["counters"]["sibling_reattributed"] = (
                payload["counters"].get("sibling_reattributed", 0) + added
            )
    # OI-1250 F-A: held claims re-attributed to a sibling ride THAT chunk's payload (deduped by claim_id, like the kept
    # ones; `attachable` guarantees the payload exists, and a missing one is loud exactly as above)
    for target_cid, extra in reattributed_held.items():
        payload = payloads.get(target_cid)
        if payload is None:
            logger.warning(
                "extract: %d sibling-reattributed HELD claim(s) had no payload for chunk %s; dropped",
                len(extra),
                target_cid,
            )
            continue
        held_list = payload.setdefault(overlap_admit_mod.HELD_KEY, [])
        seen = {c["claim_id"] for c in held_list}
        for c in extra:
            if c["claim_id"] not in seen:
                seen.add(c["claim_id"])
                held_list.append(c)

    grounded = len(confs)
    counters["total_chunks"] = len(chunks)
    counters["grounded_claims"] = grounded
    counters["conf_stddev"] = statistics.pstdev(confs) if grounded >= 2 else 0.0
    # json_validity is measured over chunks actually SENT to the model. A
    # budget_overflow drop is NOT a model-JSON failure and must not count against
    # it (T6-DA-3) — otherwise a token-budget drop could quarantine a doc as
    # EXTRACT_JSON. Denominator excludes budget_overflow; guard div-by-zero.
    judged = len(chunks) - counters["budget_overflow"]
    validated_chunks = judged - counters["json_failures"]
    counters["json_validity"] = validated_chunks / judged if judged else 1.0
    counters["citation_fail_rate"] = (
        counters["grounding_failures"] / counters["raw_claims"] if counters["raw_claims"] else 0.0
    )
    if capture is not None and capture_on:
        capture.end_pass(phase=phase, records=pass_capture, chunks=chunks, counters=counters)
    return payloads, counters


# ---------------------------------------------------------------------------
# saturation loop (Part A / Task 3) — model work only, NO DB writes
# ---------------------------------------------------------------------------
#
# The loop runs N vote-counted extraction passes inside prepare() and lets the additive
# claim store converge in memory (design §5.4). It performs NO DB writes and holds NO open
# transaction across a pass (handoff §3 Trap 5 — the orchestrator one-transaction guarantee
# stays intact: commit() alone writes, in the single stage txn). run_saturation takes an
# INJECTED pass-runner so the whole loop is unit-testable with no live model or DB.


@dataclass
class PassOutput:
    """One extraction pass's result, as returned by the injected pass-runner.

    ``claims_by_chunk`` maps chunk_id -> the pass's grounded StagedClaims for that chunk;
    ``valid_chunk_ids`` is the set of chunks that produced parseable JSON THIS pass (M6 —
    per-chunk validity: bisection can settle one chunk to None while the rest of the pass
    succeeds); ``invalid`` marks a WHOLLY-unusable pass (every chunk truncated/unparseable
    after bisect) that is recorded but not counted toward N and whose claims are discarded.
    ``payloads`` are the raw per-chunk extract_chunks payloads (relations/entities/counters/
    extractor_version) carried through for the converged chunk_extractions row."""

    invalid: bool
    claims_by_chunk: dict
    valid_chunk_ids: set
    citation_fail_rate: float
    counters: dict = field(default_factory=dict)
    payloads: dict = field(default_factory=dict)
    group_size: int = 0
    #: OI-1250 F-A: chunk_id -> the pass's HELD claims (``overlap_admit.HeldClaim``); empty with the lever off. Never
    #: part of the stop rule's novelty (a held claim is not staged), unioned by run_saturation for the admission.
    held_by_chunk: dict = field(default_factory=dict)


@dataclass
class _Island:
    """A Tier-1.5 assertion-island — one converged assertion whose jittered-span variants
    (character-range Jaccard >= 0.5 within a proxy-key group) collapse for the stop-rule's
    ``claims_new`` count. Tracks the widening span envelope used for subsequent overlap
    tests."""

    span: tuple[int, int]


def _is_recovered(c: StagedClaim) -> bool:
    """W1-7 / OI-1132: whether a staged claim is one the safe form recovered (its support record carries the boundary
    key; keyed on the key alone)."""
    sup = c.support
    return isinstance(sup, dict) and sup.get(support_mod.BOUNDARY_KEY) is not None


def _staged_dict_recovered(c: Mapping[str, Any]) -> bool:
    """W1-7 / OI-1132: :func:`_is_recovered` on a payload claim (a staged dict, ``_staged_dict``)."""
    sup = c.get("support")
    return isinstance(sup, dict) and sup.get(support_mod.BOUNDARY_KEY) is not None


def _drop_told_denials(
    staged_by_chunk: Mapping[Any, list[StagedClaim]],
    admission: overlap_admit_mod.Admission | None = None,
) -> tuple[dict[Any, list[StagedClaim]], int]:
    """support-v2.15 (OI-1255, owner R-147-325): a denial with no word like "not" does not stand beside a fact the checker
    kept on its own that TELLS it (:func:`_tells`): either that fact says the same, or it AFFIRMS what the denial denies,
    and the model read one line both ways. ``(the claims, how many denials went)``. Read within one passage, which is
    re-extracted whole, so a partial re-extract drops the same ones. A denial the overlap ``admission`` had let in goes
    back to its held claims (its value is kept), so the admission's record names only what is stored."""
    out: dict[Any, list[StagedClaim]] = {}
    gone: set[str] = set()
    for cid, claims in staged_by_chunk.items():
        kept = [c for c in claims if not _is_recovered(c)]
        told = {
            c.claim_id for c in claims if _is_unworded_denial(c) and any(_tells(k, c) for k in kept)
        }
        out[cid] = [c for c in claims if c.claim_id not in told]
        gone |= told
    if admission is not None and gone:
        back = [h for h in admission.admitted if h.claim.claim_id in gone]
        admission.admitted = [h for h in admission.admitted if h.claim.claim_id not in gone]
        admission.not_admitted += [(h, overlap_admit_mod.REASON_VALUE_KEPT) for h in back]
    return out, len(gone)


def _tells(kept: StagedClaim, denial: StagedClaim) -> bool:
    """Whether ``kept`` is about what ``denial`` denies: the same thing, property and value (as folded), read on the same
    line (the spans meet), and no condition of the two at odds (another season, year or model is another fact)."""
    fold = support_folds.fold
    if not (kept.char_start < denial.char_end and denial.char_start < kept.char_end):
        return False
    if any(
        fold(a) != fold(b)
        for a, b in (
            (kept.entity_surface, denial.entity_surface),
            (kept.attribute_surface, denial.attribute_surface),
            (kept.value_raw, denial.value_raw),
        )
    ):
        return False
    a, b = (normalize_scope_keys(c.scope)[0] for c in (kept, denial))
    return all(fold(str(a[k])) == fold(str(b[k])) for k in a.keys() & b.keys())


def _denial_counters(
    ext: Mapping[str, Any], staged_by_chunk: Mapping[Any, list[StagedClaim]], told: int
) -> dict[str, int]:
    """support-v2.15 (OI-1255): the document's :data:`SUPPORT_DENIAL_PREFIX` counters, FACTS stored and not passes; ``{}``
    while the lever does not act."""
    if ext.get("support_validator") != "v2" or unworded_denials_lever(ext) == "off":
        return {}
    stored = sum(_is_unworded_denial(c) for cs in staged_by_chunk.values() for c in cs)
    return {
        SUPPORT_DENIAL_PREFIX + "recovered": stored,
        SUPPORT_DENIAL_PREFIX + "already_told": told,
    }


def _is_unworded_denial(c: StagedClaim) -> bool:
    """A recovered claim (:func:`_is_recovered`) of the denial's rule."""
    rec = c.support.get(support_mod.BOUNDARY_KEY) if isinstance(c.support, dict) else None
    return isinstance(rec, dict) and rec.get("rule") == support_mod.DENIAL_RULE


def _boundary_loses_tie(kept: StagedClaim | None, c: StagedClaim) -> bool:
    """W1-7 S6: a recovered claim never replaces a today-path claim of the same claim_id (within one pass)."""
    return kept is not None and _is_recovered(c) and not _is_recovered(kept)


@dataclass
class _StagedAccum:
    """Tier-1 payload accumulator — one physical claim (by claim_id) and the set of passes
    it was sighted in. The converged payload keeps EVERY distinct claim_id (never drops a
    grounded span, §5.2); the widest-span member wins as primary (spans for one claim_id are
    identical, so this is a safety no-op)."""

    claim: StagedClaim
    passes: set


@dataclass
class SaturationResult:
    run_id: uuid.UUID
    staged_by_chunk: dict  # chunk_id -> [converged StagedClaim with sighting_passes]
    aux_by_chunk: dict  # chunk_id -> {relations, entities, counters, extractor_version}
    pass_records: list  # [PassRecord] — valid AND invalid, in order (m1)
    per_chunk_valid_passes: dict  # str(chunk_id) -> [valid pass numbers] (M6 denominator)
    citation_fail_rates: list  # per VALID pass — median = gate-C, max = per-pass 0.50 ceiling
    doc_counters: dict  # aggregated for gate_c()
    n_passes: int  # count of VALID passes (== N)
    stop_reason: str | None
    saturation_alert: bool  # passes_max_unsaturated / invalid_pass_retry_exhausted (OI-29)
    # Session 108 X.2: the stop RULE this run was taken under (lever + its epsilon). Carried to
    # commit and written into every chunk's group_meta (r1 fold F3) so every reading names it.
    stop_signal: str = "claims_new"
    stop_epsilon: float = 1.0
    #: OI-1250 F-A: the held claims of the VALID passes, unique by claim_id, ``sighting_passes`` = the valid passes that
    #: held them (``overlap_admit.union_held``); empty with the lever off. prepare_extract admits from it.
    held: list = field(default_factory=list)

    @property
    def valid_passes(self) -> int:
        return self.n_passes

    @property
    def staged(self) -> list:
        """Flat converged claim list (test/telemetry convenience)."""
        return [c for cs in self.staged_by_chunk.values() for c in cs]


#: Session 108 X.2 (OI-487 claims-S4): the per-pass novelty signals the stop test may read.
#: "claims_new" = Tier-1.5 islands under _proxy_key (the model's WORDING is in the key — the
#: incumbent, FLAW-C); "spans_new" = chunk-scoped span islands on canonical OFFSETS (no wording).
SATURATION_STOP_SIGNALS: tuple[str, ...] = ("claims_new", "spans_new")


def _saturation_stop_rule(ext: dict) -> tuple[str, float]:
    """``(signal, epsilon)`` for the saturation stop test, read strictly. Absent key ⇒ the
    incumbent ``("claims_new", saturation_epsilon)``, byte for byte. ``"spans_new"`` reads its
    OWN ``saturation_span_epsilon`` (default 1). Anything else — a typo, a non-string — raises
    at the first extract instead of silently running a rule nobody chose."""
    signal = ext.get("saturation_stop_signal", "claims_new")
    if not isinstance(signal, str) or signal not in SATURATION_STOP_SIGNALS:
        raise ValueError(
            f"[extraction].saturation_stop_signal must be one of {SATURATION_STOP_SIGNALS}, "
            f"got {signal!r}"
        )
    if signal == "claims_new":
        return signal, float(ext["saturation_epsilon"])
    return signal, float(ext.get("saturation_span_epsilon", 1))


def _stop_signal_value(signal: str, claims_new: int, spans_new: int) -> int:
    """The per-pass novelty the stop test compares with epsilon — ONE definition shared by
    :func:`run_saturation` and the forensics replay (km.evalx.saturation_forensics), so the
    offline replay can never drift from the shipped rule."""
    return spans_new if signal == "spans_new" else claims_new


#: stop reasons that MUST alert (OI-29 discoverability): the extraction did not converge.
_SATURATION_ALERT_REASONS = frozenset({"passes_max_unsaturated", "invalid_pass_retry_exhausted"})


def _span_width(start: int, end: int) -> int:
    return max(0, end - start)


def _range_jaccard(a: tuple[int, int], b: tuple[int, int]) -> float:
    """Character-range Jaccard over two half-open spans. 0.0 when disjoint."""
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]))
    if inter <= 0:
        return 0.0
    union = (a[1] - a[0]) + (b[1] - b[0]) - inter
    return inter / union if union > 0 else 0.0


def _proxy_key(sc: StagedClaim) -> tuple:
    """Extract-side surface proxy / Tier-1.5 group key (M2).

    Groups claims that are candidate re-sightings of ONE assertion before the span-overlap
    test. It MUST include ``canonical_scope(scope)`` (M2a — else two same-span, same-value
    claims differing only in scope, e.g. ``{mode:CBC}`` vs ``{mode:GCM}``, collapse and one
    is permanently lost, violating §5.2). It uses ``attribute_hint`` when it resolved to a
    canonical attr (M2b), and consumes the deterministically-recomputed value
    (:func:`recompute_value` off the pass-stable ``value_raw``) so quantity/date jitter in the
    model's ``value_norm`` cannot fragment the key — falling back to casefolded ``value_raw``
    when recompute abstains (text + unparseable quantities). Entity surface stays in the key
    (split-over-merge, invariant 4); its residual jitter biases ``claims_new`` slightly upward
    (M2d — accepted: resolve heals the VOTES, not the stop rule, so expect occasional extra
    passes, not a defect)."""
    attr = (
        sc.attribute_hint
        if sc.attribute_hint and sc.attribute_hint != "new"
        else sc.attribute_surface
    )
    rv = recompute_value(sc.value_type, sc.value_raw)
    value_token: tuple = ("rv", rv) if rv is not None else ("raw", (sc.value_raw or "").casefold())
    return (
        sc.entity_surface,
        attr,
        value_token,
        sc.modality,
        sc.polarity,
        canonical_scope(sc.scope),
    )


def _merge_pass(
    staged_union: dict,
    island_union: dict,
    span_island_union: dict,
    claims_by_chunk: dict,
    pass_no: int,
):
    """Fold one VALID pass into the cross-pass union (in memory).

    Tier-1 (claim_id): accumulate the physical claim's sighting passes in ``staged_union`` —
    the converged payload keeps EVERY distinct claim_id, never dropping a grounded span
    (§5.2). Tier-1.5 (character-range Jaccard >= 0.5 WITHIN a proxy-key group): tracked in
    ``island_union`` only to count ``claims_new`` at assertion granularity, so the ~35%
    within-pass near-duplicates AND prior-pass re-sightings do not inflate the stop-rule
    signal.

    OI-80 telemetry (``span_island_union``, NON-ACTING): a SECOND island structure keyed only
    by chunk_id (NO proxy key), same >= 0.5 range-Jaccard test, counts ``spans_new`` — the
    per-pass novelty at SPAN granularity, i.e. how much of this pass's ``claims_new`` touched
    text not already claimed. Measured on the crawl: ~85% of pass-6 ``claims_new`` touches no
    new span (the extractor re-carves already-claimed text into structurally different tuples),
    so ``spans_new`` << ``claims_new`` at the terminal passes. This is telemetry ONLY — the
    epsilon stop test keeps consuming ``claims_new``; ``spans_new`` is observed across the walk
    to inform the post-walk epsilon / passes_max decision, and CHANGES NOTHING pre-walk.

    Both island unions are owned by ``run_saturation`` and passed in so they persist across
    passes; a per-call structure would silently measure novelty against nothing.

    Returns ``(claims_new, claims_emitted, spans_new)``."""
    claims_new = 0
    claims_emitted = 0
    spans_new = 0
    for chunk_id, claims in claims_by_chunk.items():
        s_chunk = staged_union.setdefault(chunk_id, {})
        i_chunk = island_union.setdefault(chunk_id, {})
        # OI-80: chunk-scoped span islands (no proxy key) — the spans_new denominator.
        sp_chunk: list = span_island_union.setdefault(chunk_id, [])
        # within-pass Tier-1 collapse (an identical claim_id emitted twice in one pass).
        within: dict = {}
        for c in claims:
            if _boundary_loses_tie(within.get(c.claim_id), c):  # W1-7 S6
                continue
            within[c.claim_id] = c
        for c in within.values():
            claims_emitted += 1
            # Tier-1: physical-claim accumulation across passes (widest-span primary).
            acc = s_chunk.get(c.claim_id)
            if acc is None:
                s_chunk[c.claim_id] = _StagedAccum(claim=c, passes={pass_no})
            elif _is_recovered(acc.claim) != _is_recovered(c):
                # W1-7 S6 (DESIGN-W17-SAFE-r1 2.4, C-13): today's claim wins the tie in either order, and the
                # recovered copy adds NO pass to it (its own passes go with it)
                if _is_recovered(acc.claim):
                    acc.claim = c
                    acc.passes = {pass_no}
            else:
                acc.passes.add(pass_no)
                if _span_width(c.char_start, c.char_end) > _span_width(
                    acc.claim.char_start, acc.claim.char_end
                ):
                    acc.claim = c
            # Tier-1.5: island bookkeeping — a NEW island (no >=0.5 overlap in its group)
            # is one new assertion for the stop rule; a re-sighting widens the envelope.
            span = (c.char_start, c.char_end)
            islands = i_chunk.setdefault(_proxy_key(c), [])
            match = next((isl for isl in islands if _range_jaccard(isl.span, span) >= 0.5), None)
            if match is None:
                islands.append(_Island(span=span))
                claims_new += 1
            else:
                match.span = (min(match.span[0], span[0]), max(match.span[1], span[1]))
            # OI-80 span-granularity novelty: a NEW span island (no >=0.5 overlap with ANY
            # already-claimed span in this chunk, regardless of proxy key) touches new text.
            sp_match = next(
                (isl for isl in sp_chunk if _range_jaccard(isl.span, span) >= 0.5), None
            )
            if sp_match is None:
                sp_chunk.append(_Island(span=span))
                spans_new += 1
            else:
                sp_match.span = (min(sp_match.span[0], span[0]), max(sp_match.span[1], span[1]))
    return claims_new, claims_emitted, spans_new


def _merge_aux(aux_by_chunk: dict, payloads: dict, valid_pass_no: int | None = None) -> None:
    """Union relations/entities across valid passes (dedup by natural signature); keep the
    latest per-chunk counters + extractor_version. Additive — never drops a relation or
    entity a pass produced. Also ensures a chunk that was VALID but produced ZERO claims
    still gets a (claim-empty) converged payload row, matching single-pass behaviour.

    Session 146 B1 (DESIGN-XPROMPT 5.4 row 7; production under a variant lever since ADOPT-XP2A): a prompt-variant
    entity record (it carries ``kind``) is keyed with its kind and closed type too (``unit_extract.entity_key``) and
    records in ``passes`` the valid passes that listed it (``valid_pass_no``); a v2 / v1 record's key and value are
    today's."""
    for cid, p in payloads.items():
        aux = aux_by_chunk.setdefault(
            cid, {"relations": {}, "entities": {}, "counters": {}, "extractor_version": None}
        )
        aux["extractor_version"] = p.get("extractor_version") or aux["extractor_version"]
        # OI-161: `sibling_reattributed` must NOT be clobbered by a later pass that happened
        # to re-attribute nothing (batch composition is permuted per pass, so the recovery
        # fires in some passes and not others) — carry the MAX across valid passes. MAX, not
        # sum: every pass re-extracts the SAME chunk, so summing would multiply one recovered
        # claim by the number of passes that saw it. Copy-on-write — `p["counters"]` is the
        # pass's own payload dict and is never mutated here.
        carried = max(
            int(aux["counters"].get("sibling_reattributed", 0) or 0),
            int((p.get("counters") or {}).get("sibling_reattributed", 0) or 0),
        )
        aux["counters"] = p.get("counters", aux["counters"])
        if carried:
            aux["counters"] = {**aux["counters"], "sibling_reattributed": carried}
        for r in p.get("relations", []):
            key = (r.get("subj_surface"), r.get("predicate"), r.get("obj_surface"), r.get("quote"))
            aux["relations"][key] = r
        for e in p.get("entities", []):
            key = unit_extract.entity_key(e)
            if "kind" in e and valid_pass_no is not None:
                prev = aux["entities"].get(key) or {}
                e = {**e, "passes": sorted({*(prev.get("passes") or ()), valid_pass_no})}
            aux["entities"][key] = e


def _aggregate_doc_counters(
    valid_counters: list, staged_by_chunk: dict, invalid_counters: list | None = None
) -> dict:
    """Doc-level counters for Gate C, aggregated over the VALID passes. json_validity is the
    MEDIAN across valid passes (plan §5.4 — one bad JSON pass must not solely quarantine). Since
    R-122-13 every JSON-valid pass is valid at any citation_fail_rate. The CITATION_FAIL triple
    (citation_fail_rate, grounding_failures, raw_claims) is POOLED over the valid passes
    (OI-99): sum grounding_failures / sum raw_claims. grounded_claims is the CONVERGED claim
    count; the EXTRACT_CONF inputs are neutralised (retired by threshold, D-5).

    When there is NO valid pass (every pass truncated/unparseable), fall back to the INVALID
    passes' counters so the EXTRACT_JSON signal survives: a doc that never produced valid JSON
    must still quarantine (json_validity ≈ 0, total_chunks > 0), exactly as a single-pass
    all-JSON-failure did — not silently end because we discarded the invalid passes. Since
    R-122-13 the only invalid pass is a wholly json-invalid one, whose counters carry
    raw_claims 0 — so the fallback triple is 0.0 / 0 / 0 (no grounding reading)."""
    grounded = sum(len(cs) for cs in staged_by_chunk.values())
    src = valid_counters or (invalid_counters or [])
    if not src:
        return {
            "total_chunks": 0,
            "json_validity": 1.0,
            "json_failures": 0,
            "truncation_failures": 0,
            "citation_fail_rate": 0.0,
            "grounding_failures": 0,
            "raw_claims": 0,
            "grounded_claims": grounded,
            "conf_stddev": 0.0,
            "sibling_reattributed": 0,
            "offsets_recovered_oob": 0,
        }
    # F3 (OI-99): the CITATION_FAIL triple (citation_fail_rate, grounding_failures, raw_claims)
    # MUST be COHERENT — the reported rate == the reported failures / the reported raw. POOLING —
    # sum grounding_failures / sum raw_claims over the passes in `src` — is EQUALLY coherent (the
    # rate is still failures/raw of the numbers actually reported) and it was the median that this
    # comment's old worry ("a median RATE over SUMMED counts could read 0.01 while the sums imply
    # 0.21") argued against: pooling reports the summed counts AND their own quotient, so that
    # incoherence cannot arise. Pooling replaces the median-CFR pass because it multiplies the
    # evidence base 2-6x: kherson-en's estimator goes from 36 trials (Wilson-95 ±0.14) to 235
    # ([0.200, 0.310]), separating a stable outlier from the 0.07-0.13 corpus body that the
    # median-pass triple could not distinguish at n=36. `src` is the valid passes, or the invalid
    # passes on the no-valid-pass fallback — pooling applies to both. R-122-13 (plan citefail R1):
    # the triple pools EVERY JSON-valid pass, whatever its rate (the old 'cfr_ceiling' exclusion,
    # D-IMPL-107 (b), is retired with the per-pass discard and the hard ceiling); the no-valid-pass
    # fallback now arises only from wholly json-invalid passes. This pooled rate is the ONE
    # quantity both the 0.18 soft flag and the report-only extract_grounding record read.
    pooled_gf = sum(c.get("grounding_failures", 0) for c in src)
    pooled_raw = sum(c.get("raw_claims", 0) for c in src)
    return {
        "total_chunks": max(c.get("total_chunks", 0) for c in src),
        "json_validity": statistics.median([c.get("json_validity", 1.0) for c in src]),
        "json_failures": max(c.get("json_failures", 0) for c in src),
        "truncation_failures": sum(c.get("truncation_failures", 0) for c in src),
        "citation_fail_rate": (pooled_gf / pooled_raw) if pooled_raw else 0.0,
        "grounding_failures": pooled_gf,
        "raw_claims": pooled_raw,
        "grounded_claims": grounded,
        "conf_stddev": 0.0,
        # OI-161: this whitelist is the ONLY route from a pass's counters to prep.doc_counters,
        # so the recovery count has to be listed here or it is dropped. POOLED over the same
        # passes as the CITATION_FAIL triple it belongs to (it is exactly the number of
        # grounding failures those passes did NOT record because the retry fired).
        "sibling_reattributed": sum(c.get("sibling_reattributed", 0) for c in src),
        # OI-487 W12: pooled like the triple it belongs to — the grounding failures these passes
        # did NOT record because an out-of-bounds offset on a verbatim quote was recovered.
        "offsets_recovered_oob": sum(c.get("offsets_recovered_oob", 0) for c in src),
        # Session 108 X.1: the attribute_hint coercion count, summed over the passes. Present
        # ONLY when a pass carried it (the lever was on), so the flags-off shape is unchanged.
        **(
            {"attribute_hint_coerced": sum(c.get("attribute_hint_coerced", 0) for c in src)}
            if any("attribute_hint_coerced" in c for c in src)
            else {}
        ),
        # OI-603 lane L2 (Q10): the v2 support histogram / drop-by-reason / PARTIAL count, POOLED
        # over the same passes as the CITATION_FAIL triple. Present ONLY when a pass carried them
        # (support_validator = "v2"), so the v1 doc-counter shape is unchanged.
        **_pool_support_counters(src),
        # OI-980: passages that looped alone, and those the retry answered. Present ONLY when it happened.
        **{
            key: sum(c.get(key, 0) for c in src)
            for key in (_LOOPED_ALONE, _LOOPS_REQUOTED, _QUOTE_STAND_INS)
            if any(key in c for c in src)
        },
        # Session 146 B1 (ADOPT-XP2A: the per-document record of documents.meta.extract_prompt): the prompt variant's
        # ``xp1.*`` translation counters, summed over the same passes.
        # Present ONLY when a pass carried them (the variant), so every other doc-counter shape is unchanged.
        **_pool_variant_counters(src),
    }


def _pool_variant_counters(src: list) -> dict:
    """Sum every ``xp1.*`` key over ``src`` (sorted keys); ``{}`` when no pass carried one (session 146 B1)."""
    keys = sorted({k for c in src for k in c if k.startswith(_XP1_COUNTER_PREFIX)})
    return {k: sum(c.get(k, 0) for c in src) for k in keys}


def _pool_support_counters(src: list) -> dict:
    """Sum every ``support_tier.*`` / ``support_drop.*`` / ``support_judge.*`` / ``support_anchor.*`` /
    ``support_partial`` key over ``src`` (sorted keys — deterministic); ``{}`` when no pass carried one."""
    keys = sorted(
        {
            k
            for c in src
            for k in c
            if k.startswith(
                (
                    SUPPORT_TIER_PREFIX,
                    SUPPORT_DROP_PREFIX,
                    SUPPORT_JUDGE_PREFIX,
                    SUPPORT_ANCHOR_PREFIX,
                    SUPPORT_BOUNDARY_PREFIX,
                )
            )
            or k == "support_partial"
        }
    )
    return {k: sum(c.get(k, 0) for c in src) for k in keys}


def run_saturation(
    pass_runner: Callable[[int], PassOutput],
    ext: dict,
    *,
    run_id: uuid.UUID | None = None,
    heartbeat: Callable[[], None] | None = None,
) -> SaturationResult:
    """Run N vote-counted extraction passes, converging the additive claim store in memory.

    ``pass_runner(phase)`` does ALL model work for one pass and returns a :class:`PassOutput`;
    injecting it keeps this loop pure-ish and unit-testable with no live model or DB. This
    function performs NO DB writes and holds NO open transaction across a pass (Trap 5).

    Loop: each phase permutes batch composition. A WHOLLY-invalid pass (``out.invalid``) is
    recorded (m1) but not counted toward N and its claims are discarded — bounded by
    ``invalid_pass_retry_max``. A valid pass folds into the union (Tier-1 payload
    accumulation + Tier-1.5 ``claims_new``) and records each chunk's valid-pass membership
    (M6). Stops when a valid pass adds ``< saturation_epsilon`` NEW assertions once
    ``>= passes_min`` valid passes have run, or at ``passes_max`` (terminal
    ``passes_max_unsaturated`` → alert, OI-29)."""
    run_id = run_id or uuid.uuid4()
    passes_min = int(ext["passes_min"])
    passes_max = int(ext["passes_max"])
    stop_signal, epsilon = _saturation_stop_rule(ext)
    retry_max = int(ext["invalid_pass_retry_max"])
    # D-378: a FIXED pass count (the unit-indexed mode with passes_min == passes_max) that runs to its ceiling ends
    # 'passes_fixed' — the profile's designed stop, not an unconverged extraction — so it raises no saturation alert
    # (OI-29 counts _SATURATION_ALERT_REASONS). Mode off: unreachable, the reasons are today's.
    fixed_passes = unit_extract.unit_mode(ext) is not None and passes_min == passes_max

    staged_union: dict = {}
    island_union: dict = {}
    span_island_union: dict = {}  # OI-80: chunk-scoped span islands for spans_new telemetry
    aux_by_chunk: dict = {}
    #: OI-1250 F-A: (valid pass number, that pass's held claims) — unioned after the loop
    held_by_pass: list = []
    per_chunk_valid_passes: dict = {}
    pass_records: list = []
    valid_counters: list = []
    invalid_counters: list = []
    citation_fail_rates: list = []
    valid_pass_no = 0
    invalid_count = 0
    executed = 0
    stop_reason: str | None = None

    while True:
        if valid_pass_no >= passes_max:
            stop_reason = "passes_fixed" if fixed_passes else "passes_max_unsaturated"
            break
        if invalid_count > retry_max:
            stop_reason = "invalid_pass_retry_exhausted"
            break
        executed += 1
        # F2a: the FIRST executed pass runs at permutation phase 0 (identity — unchanged
        # single-pass batch composition, restoring scripted-test determinism and giving Task 8
        # a batch-1-composition reference); passes 2+ rotate. So the runner gets executed-1.
        phase = executed - 1
        out = pass_runner(phase)
        if heartbeat is not None:
            heartbeat()

        # A pass is INVALID only when no chunk parsed (out.invalid: json failure/truncation).
        # R-122-13 (plan citefail R1): the old F1 rule — a JSON-valid pass above the D-4 0.50
        # ceiling discarded as 'cfr_ceiling' — is RETIRED. Every claim such a pass staged was
        # byte-verified per claim in _stage_claim (invariant 1), and today's grounding checks
        # quote presence, not support (R-122-14 / OI-603), so its survivors are no different in
        # kind from any other pass's; they are KEPT and the pass counts toward N.
        if out.invalid:
            invalid_count += 1
            invalid_counters.append(out.counters)
            pass_records.append(
                PassRecord(
                    pass_no=len(pass_records) + 1,
                    phase=phase,
                    invalid_pass=True,
                    group_size=out.group_size,
                    citation_fail_rate=out.citation_fail_rate,
                    claims_emitted=0,
                    claims_new=0,
                    invalid_reason="json_failure",
                    valid_pass_no=None,
                    json_validity=out.counters.get("json_validity"),
                    truncation_failures=out.counters.get("truncation_failures", 0),
                    budget_overflow=out.counters.get("budget_overflow", 0),
                    salvaged_chunks=out.counters.get("salvaged_chunks", 0),
                )
            )
            continue

        valid_pass_no += 1
        claims_new, claims_emitted, spans_new = _merge_pass(
            staged_union, island_union, span_island_union, out.claims_by_chunk, valid_pass_no
        )
        _merge_aux(aux_by_chunk, out.payloads, valid_pass_no)
        if out.held_by_chunk:
            held_by_pass.append(
                (valid_pass_no, [h for hs in out.held_by_chunk.values() for h in hs])
            )
        for cid in out.valid_chunk_ids:
            per_chunk_valid_passes.setdefault(str(cid), []).append(valid_pass_no)
        valid_counters.append(out.counters)
        citation_fail_rates.append(out.citation_fail_rate)
        pass_records.append(
            PassRecord(
                pass_no=len(pass_records) + 1,
                phase=phase,
                invalid_pass=False,
                group_size=out.group_size,
                citation_fail_rate=out.citation_fail_rate,
                claims_emitted=claims_emitted,
                claims_new=claims_new,
                spans_new=spans_new,
                valid_pass_no=valid_pass_no,
                json_validity=out.counters.get("json_validity"),
                truncation_failures=out.counters.get("truncation_failures", 0),
                budget_overflow=out.counters.get("budget_overflow", 0),
                salvaged_chunks=out.counters.get("salvaged_chunks", 0),
            )
        )
        # OI-80: the epsilon test consumes claims_new by DEFAULT. Redefining the stop rule on
        # spans_new is a passes_max reduction in disguise and is an OWNER decision — session 108
        # X.2 makes it a km.toml-only lever (saturation_stop_signal) that ships "claims_new";
        # the flip is the owner's at the Wave 9 opening act (lane X PLAN §X.2). stop_reason
        # stays "epsilon" under either signal.
        if (
            valid_pass_no >= passes_min
            and _stop_signal_value(stop_signal, claims_new, spans_new) < epsilon
        ):
            stop_reason = "epsilon"
            break

    if pass_records:
        pass_records[-1].stop_reason = stop_reason

    # Converge each chunk's staged claims: widest-span primary, annotated with sighting_passes.
    staged_by_chunk: dict = {}
    for cid, accs in staged_union.items():
        staged_by_chunk[cid] = [
            replace(a.claim, sighting_passes=sorted(a.passes)) for a in accs.values()
        ]
    # Finalise the unioned relations/entities dicts into lists for the payload.
    for aux in aux_by_chunk.values():
        aux["relations"] = list(aux["relations"].values())
        aux["entities"] = list(aux["entities"].values())

    return SaturationResult(
        run_id=run_id,
        staged_by_chunk=staged_by_chunk,
        aux_by_chunk=aux_by_chunk,
        pass_records=pass_records,
        per_chunk_valid_passes=per_chunk_valid_passes,
        citation_fail_rates=citation_fail_rates,
        doc_counters=_aggregate_doc_counters(valid_counters, staged_by_chunk, invalid_counters),
        n_passes=valid_pass_no,
        stop_reason=stop_reason,
        saturation_alert=stop_reason in _SATURATION_ALERT_REASONS,
        stop_signal=stop_signal,
        stop_epsilon=epsilon,
        held=overlap_admit_mod.union_held(held_by_pass),
    )


# ---------------------------------------------------------------------------
# stage plumbing
# ---------------------------------------------------------------------------


def _mixed_plurality(row: Mapping, paragraph_langs: object) -> str | None:
    """Ruling R-142-80 ("Farsi-majority", F-O11) as controller decision FM-D3 reads it: the vote winner of a ``mixed``
    chunk when it holds a STRICT MAJORITY of the chunk's paragraph votes (more than half; ``und`` / ``foreign``
    abstain), else ``None``; ``None`` for any other label, or with no votes. ``paragraph_langs`` is the document's
    stored ``meta.paragraph_langs`` (the frame of chunks.char_start / end)."""
    if str(row["language"]) != "mixed" or not isinstance(paragraph_langs, list):
        return None
    # imported lazily, as relabel.py does: only a mixed chunk needs it
    from km.ingest import chunk as chunk_mod

    ranked = chunk_mod.span_votes(int(row["char_start"]), int(row["char_end"]), paragraph_langs)
    if not ranked or 2 * ranked[0][1] <= sum(n for _, n in ranked):
        return None  # no votes, or a winner with half of the votes or fewer (a plurality, not a majority)
    return ranked[0][0]


@dataclass(frozen=True)
class ExtractChunk:
    chunk_id: uuid.UUID
    seq: int
    kind: str
    language: str
    section: str | None
    text: str
    char_start: int
    char_end: int
    token_count: int | None
    #: Track 1: the source page, or None for a doc with no pagination (html/other — the
    #: majority of crawl docs). NULL-page chunks cannot be region-scoped, so a truncated one
    #: is recorded ONLY by the doc-level extract_gate flag (documented limitation).
    page: int | None
    #: Session 142 lane fa-matcher (ruling R-142-80, decision FM-D3): the paragraph-vote winner of a ``mixed`` chunk
    #: (the winner ``chunk_language`` read before it decided ``mixed``) when it holds a strict majority of the votes,
    #: re-derived at load from ``documents.meta.paragraph_langs`` by :func:`_mixed_plurality`; None otherwise and for
    #: every other chunk. Only the support validator's rule selector reads it (its keyword ``plurality``), and only for
    #: ``mixed`` (an ``fa`` majority gets the Farsi rules).
    plurality: str | None = None
    #: OI-1250 F-A (lever on, PARTIAL run only): the chunk's #11 owner in the WHOLE document — the nearest preceding
    #: eligible text chunk's ``(char_end, chunk_id)``, ``(None, None)`` for the first — read by load_extract_doc so a
    #: re-extracted chunk is tested against a predecessor that is not re-extracted with it. None on every other run.
    doc_prev: tuple[int | None, uuid.UUID | None] | None = None

    def as_dict(self) -> dict:
        return {
            "id": str(self.chunk_id),
            "chunk_id": self.chunk_id,
            # XBATCH 6B: the ledger unit names sub-requests by integer seq (never text). The
            # prompt renders only id/language/section/text, so the request body is unchanged.
            "seq": self.seq,
            "language": self.language,
            "section": self.section or "",
            "text": self.text,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "kind": self.kind,
            "token_count": self.token_count,
            "page": self.page,
            # a mixed chunk's majority language only: every other chunk's dict is unchanged (the prompt renders
            # id / language / section / text alone)
            **({"plurality": self.plurality} if self.plurality is not None else {}),
            # OI-1250 F-A: a partial run's document predecessor only (every other chunk dict is unchanged)
            **(
                {
                    _DOC_PREV_KEY: {
                        "end": self.doc_prev[0],
                        "chunk_id": str(self.doc_prev[1]) if self.doc_prev[1] is not None else None,
                    }
                }
                if self.doc_prev is not None
                else {}
            ),
        }


@dataclass(frozen=True)
class ExtractDoc:
    doc_id: uuid.UUID
    sha256: str
    source_type: str
    #: The document is extracted in reference-plane mode: its source type is a reference-plane type AND the claims
    #: prompt the LEVER names carries the rule (``unit_extract.reference_plane_prompt``; R-147-54: False for every
    #: document under xp2d). ``known_concepts`` is a list exactly when this is True.
    reference_plane: bool
    chunks: list[ExtractChunk]
    known_attributes: list[dict]
    known_concepts: list[str] | None
    # OI-114: {selector, n_selected, n_ru, n_en, n_zh, n_fa, n_tier2, n_tier1, n_tier0} describing
    # WHICH KNOWN_ATTRIBUTES slice this doc got, and how it was read. Persisted in commit()
    # as documents.meta.extract_known_attributes — the post-restart deployed-code probe.
    known_attributes_meta: dict = field(default_factory=dict)
    #: OI-1250 F-A (lever on, PARTIAL run only): the staged claim records of the chunks this run does NOT re-extract
    #: (their ``chunk_extractions.payload.claims``, stamped admissions included) — part of the document's kept set the
    #: admission compares with — and their held records. Empty on every other run.
    stored_claims: list[dict] = field(default_factory=list)
    stored_held: list[overlap_admit_mod.HeldClaim] = field(default_factory=list)
    #: OI-1250 F-A (REVIEW-OI1250-FA-code m-2; lever on, EVERY run): the staged claim records of every chunk of the
    #: document that already has a ``chunk_extractions`` row. Commit UPSERTS only the chunks this run converges and
    #: deletes no other row (_UPSERT_SQL; the OI-88 prune removes ineligible chunks only), so a row this run does not
    #: rewrite -- an untouched chunk of a partial run, a chunk that failed every pass -- stays in the document's kept
    #: set and the admission must compare with it. Empty on a fresh ingest. STORE STATE, not the document: left out of
    #: ExtractDoc equality (``compare=False``) so a document frozen without it (eval/tools/xprompt/legr_dataset.py
    #: doc_to_json, whose freeze refuses a round trip that differs) still equals the reader's object; such a replay
    #: has no unrewritten rows (a fresh-ingest kept set).
    stored_by_chunk: dict[uuid.UUID, list[dict]] = field(default_factory=dict, compare=False)


@dataclass
class ExtractPrep:
    skip: bool
    payloads: dict[uuid.UUID, dict] = field(default_factory=dict)
    doc_counters: dict = field(default_factory=dict)
    only_chunks: list[str] | None = None
    # Part A (Task 3): saturation-run metadata threaded prepare -> commit (all model work is
    # already done; commit writes the extraction_passes rows, group_meta, per-pass gate-C and
    # the run_id into the resolve NextJob).
    run_id: uuid.UUID | None = None
    pass_records: list = field(default_factory=list)
    per_chunk_valid_passes: dict = field(default_factory=dict)
    citation_fail_rates: list = field(default_factory=list)
    n_passes: int = 0
    stop_reason: str | None = None
    saturation_alert: bool = False
    # Session 108 X.2: the stop rule (signal, epsilon) the saturation run was taken under. None
    # only on a prep that never ran the loop (skip paths). Written into every chunk's group_meta.
    stop_signal: str | None = None
    stop_epsilon: float | None = None
    # OI-114: rides prepare -> commit so the marker is written in the stage transaction.
    known_attributes_meta: dict = field(default_factory=dict)
    # OI-102: the fan-out width sampled once per saturation pass (empty when fan-out was
    # disabled or single-passed). Rides prepare -> commit so documents.meta.extract_fanout is
    # a queryable, restart-durable proof the new code path ran and at what WIDTH (km.jobs's
    # started_at/finished_at from migration 0015 give timing, but not the fan-out K).
    fanout_samples: list[int] = field(default_factory=list)
    fanout_k_min: int | None = None
    fanout_k_max_seen: int | None = None
    # OI-102 dispatcher cut-over: {batch index -> LiteLLM engine the DISPATCHER routed that
    # batch to} (X-KM-Endpoint), accumulated across saturation passes — a later pass's batch
    # i overwrites an earlier one's, since batch composition is permuted per pass and the
    # last pass is the one whose payloads converged. EMPTY on every dark run (no dispatcher,
    # no header). Rides prepare -> commit into chunk_extractions.group_meta['endpoints'],
    # which is how "which engine produced this extraction" survives the loss of the
    # per-worker endpoint pinning the round-robin used to give us.
    batch_endpoints: dict[int, str] = field(default_factory=dict)
    # Track 1: inclusive page ranges of the chunks that ended the saturation run with NO
    # converged payload (residual truncation / budget overflow) and carry a known page.
    # Written as status='degraded' doc_regions in commit whenever no hard outcome won (OI-980: no longer
    # only on a soft EXTRACT_JSON).
    degraded_regions: list[tuple[int, int]] = field(default_factory=list)
    # OI-980: every eligible chunk with NO converged payload, as ``{"seq", "page"}`` (ids and numbers only, never
    # text) — the ledger row's detail; NULL-page chunks included (they have no region to degrade).
    lost_chunks: list[dict] = field(default_factory=list)
    # Session 27 (design §2): the per-doc scope-vote/canonicalizer stats — None when the
    # step did not run (flags off). Rides prepare -> commit so the one `extract.scope_vote`
    # audit row per doc is written in the stage transaction.
    scope_vote_stats: dict | None = None
    # Session 120 lane SHRINK (TAIL T2-A, per-batch rule R-122-44 / OI-583): the per-document
    # dense batch shrink record (lever ON only; None with the lever OFF or on a skip). Rides
    # prepare -> commit into documents.meta.extract_batch_shrink — the deployed-code /
    # lever-loaded probe. Carries the per-batch isolation counts and the lone-truncation flags.
    batch_shrink: dict | None = None
    # Session 123 plan CITEFAIL ROW 3 (OI-603): the capture file's {path, sha256, counts, error}
    # (lever ON only; None with the lever OFF or on a skip). Rides prepare -> commit into
    # documents.meta.extract_capture. No corpus text.
    claim_capture: dict | None = None
    # OI-603 lane L2: the [extraction].support_validator the run was taken under ("v1" default).
    # Under "v2" the grounding record and the CITATION_FAIL flag carry the rule "doc_grounding.v2"
    # (Q10); under "v1" / "shadow" every record is today's.
    support_validator: str = "v1"
    # D-378 (DARK): the unit-indexed mode's relation-step record (None with the mode or its step off, or on a skip).
    # Rides prepare -> commit into documents.meta.extract_relation_step (set/remove discipline, like extract_fanout):
    # request outcomes, the chunks whose single-chunk retry still failed, what the union added. No corpus text.
    relation_step: dict | None = None
    #: OI-1394: the record of the check of the relations (counts by answer), or None with the lever off. Rides prepare ->
    #: commit into documents.meta.extract_relation_check (set/remove discipline).
    relation_check: dict | None = None
    # ADOPT-XP2A (owner R-146-47; DESIGN-ADOPT-XP2A 4.3 / 7.3 (a)): the prompt-variant record of this run, or None when
    # the base prompts ran (or on a skip). Rides prepare -> commit into documents.meta.extract_prompt (set/remove
    # discipline, like extract_relation_step): {variant, unit_prompt_sha256, unit_schema_name, counters: the 13
    # pooled ``xp1.*`` keys}. Ids, shas and counts only.
    prompt_marker: dict | None = None
    #: Session 143 lane s143-d3rec: the d3 recorder rows of this document (km.decide.hooks.PendingRecords), or None —
    #: always None with every recorder lever off. Written by run_job, never by commit.
    decide_records: Any = None
    #: OI-1250 F-A: the ``documents.meta.extract_overlap_admit`` record of this run (lever on: rule, counts, the admitted
    #: claim ids, a partial run's report-only block), or None with the lever off (commit then removes the key).
    overlap_admit: dict | None = None


def load_extract_doc(conn: Connection, job: Job, cfg: object = None) -> ExtractDoc | None:
    """Read the doc + its eligible chunks + registry context (prepare phase; no writes).

    Returns ``None`` when the doc is ineligible or has zero eligible chunks — the
    claim pipeline ends for it (no resolve/relate/contradict). Honors a
    ``{"only_chunks": [...]}`` payload (from `reextract`).
    """
    ext = _ext_cfg(cfg)
    doc = (
        conn.execute(
            sqltext(
                "SELECT doc_id, sha256, source_type::text AS source_type, status::text AS status,"
                " meta->'paragraph_langs' AS paragraph_langs"
                " FROM km.documents WHERE doc_id = :d"
            ),
            {"d": job.doc_id},
        )
        .mappings()
        .one_or_none()
    )
    if doc is None:
        return None
    if doc["status"] not in ELIGIBLE_DOC_STATUSES or doc["source_type"] in INELIGIBLE_SOURCE_TYPES:
        return None

    only = job.payload.get("only_chunks") if isinstance(job.payload, dict) else None
    params: dict = {"d": job.doc_id, "kinds": list(ELIGIBLE_KINDS)}
    only_filter = ""
    if only:
        only_filter = " AND chunk_id = ANY(:only)"
        params["only"] = [uuid.UUID(str(c)) for c in only]
    rows = (
        conn.execute(
            sqltext(
                "SELECT chunk_id, seq, kind, language, section_path, text, char_start,"
                " char_end, token_count, page FROM km.chunks"
                " WHERE doc_id = :d AND kind = ANY(:kinds) AND NOT quoted"
                " AND extract_eligible AND retrievable"
                f"{only_filter} ORDER BY seq"
            ),
            params,
        )
        .mappings()
        .all()
    )
    if not rows:
        return None

    # OI-1250 F-A: a PARTIAL run under the lever reads each re-extracted chunk's document predecessor and the staged
    # claims of every chunk it does not re-extract (the document's kept set for the admission). Every other run: none.
    doc_prev: dict[uuid.UUID, tuple[int | None, uuid.UUID | None]] = {}
    stored_claims: list[dict] = []
    stored_held: list[overlap_admit_mod.HeldClaim] = []
    stored_by_chunk: dict[uuid.UUID, list[dict]] = {}
    if overlap_admit_mod.enabled(ext):
        if only:
            doc_prev, stored_claims, stored_held = _partial_overlap_context(
                conn, doc["doc_id"], [r["chunk_id"] for r in rows]
            )
        stored_by_chunk = {
            r.chunk_id: list(r.claims or [])
            for r in conn.execute(
                sqltext(
                    "SELECT chunk_id, payload -> 'claims' AS claims FROM km.chunk_extractions"
                    " WHERE doc_id = :d ORDER BY chunk_id"
                ),
                {"d": doc["doc_id"]},
            ).all()
        }

    chunks = [
        ExtractChunk(
            chunk_id=r["chunk_id"],
            seq=r["seq"],
            kind=str(r["kind"]),
            language=str(r["language"]),
            section=r["section_path"],
            text=r["text"],
            char_start=r["char_start"],
            char_end=r["char_end"],
            token_count=r["token_count"],
            page=r["page"],
            plurality=_mixed_plurality(r, doc["paragraph_langs"]),
            doc_prev=doc_prev.get(r["chunk_id"]),
        )
        for r in rows
    ]

    # R-147-54 (D-1853): reference-plane mode needs a reference-plane source type AND a claims prompt that carries the
    # rule (the LEVER's prompt: this loader knows no eval override; prepare_extract re-checks the RESOLVED prompt).
    # Under xp2d no concept list is loaded at all (no KNOWN_CONCEPTS block, not even the cold-start "(none)", OI-1204).
    # Short-circuit: a non-reference source type never reads the lever, as before.
    reference_plane = doc["source_type"] in tuple(
        ext["reference_plane_source_types"]
    ) and unit_extract.reference_plane_prompt(ext)
    # OI-114: per-doc lexical selection over the FULL canonical registry. Chunks are
    # already loaded above — scoring needs no extra query.
    chunk_texts = [c.text for c in chunks]
    chunk_languages = [c.language for c in chunks]
    known_attributes, known_attributes_meta = _load_known_attributes(
        conn, ext, chunk_texts, chunk_languages
    )
    known_concepts = _load_known_concepts(conn, ext) if reference_plane else None
    return ExtractDoc(
        doc_id=doc["doc_id"],
        sha256=doc["sha256"],
        source_type=doc["source_type"],
        reference_plane=reference_plane,
        chunks=chunks,
        known_attributes=known_attributes,
        known_concepts=known_concepts,
        known_attributes_meta=known_attributes_meta,
        stored_claims=stored_claims,
        stored_held=stored_held,
        stored_by_chunk=stored_by_chunk,
    )


def _partial_overlap_context(
    conn: Connection, doc_id: uuid.UUID, run_chunk_ids: list[uuid.UUID]
) -> tuple[
    dict[uuid.UUID, tuple[int | None, uuid.UUID | None]],
    list[dict],
    list[overlap_admit_mod.HeldClaim],
]:
    """OI-1250 F-A, a PARTIAL (``only_chunks``) run with the lever on (read only, prepare phase):

    (1) each re-extracted chunk's #11 owner in the WHOLE document: the nearest preceding ELIGIBLE text chunk (the
        staging loop's own recurrence over the full eligible list, the eligibility filter of the chunk read above), so
        a re-extracted chunk whose predecessor is not re-extracted is tested against it, as a full run tests it;
    (2) the staged claim records of every chunk NOT in this run (``chunk_extractions.payload.claims``, an earlier
        admission included): with this run's converged claims they are the document's kept set, so no value the
        document keeps is admitted twice;
    (3) those chunks' held records (report only: :func:`overlap_admit.partial_report`)."""
    run = set(run_chunk_ids)
    elig = conn.execute(
        sqltext(
            "SELECT chunk_id, kind, char_end FROM km.chunks"
            " WHERE doc_id = :d AND kind = ANY(:kinds) AND NOT quoted"
            " AND extract_eligible AND retrievable ORDER BY seq"
        ),
        {"d": doc_id, "kinds": list(ELIGIBLE_KINDS)},
    ).all()
    doc_prev: dict[uuid.UUID, tuple[int | None, uuid.UUID | None]] = {}
    pe: int | None = None
    pid: uuid.UUID | None = None
    for r in elig:
        if r.chunk_id in run:
            doc_prev[r.chunk_id] = (pe, pid)
        if str(r.kind) == "text":
            pe, pid = int(r.char_end), r.chunk_id
    stored_claims: list[dict] = []
    stored_held: list[overlap_admit_mod.HeldClaim] = []
    for r in conn.execute(
        sqltext(
            "SELECT chunk_id, payload FROM km.chunk_extractions"
            " WHERE doc_id = :d AND NOT (chunk_id = ANY(:run)) ORDER BY chunk_id"
        ),
        {"d": doc_id, "run": sorted(run, key=str)},
    ).all():
        payload = r.payload or {}
        stored_claims.extend(payload.get("claims") or [])
        stored_held.extend(
            overlap_admit_mod.held_from_record(h, r.chunk_id)
            for h in payload.get(overlap_admit_mod.HELD_KEY) or []
        )
    return doc_prev, stored_claims, stored_held


# OI-114 KNOWN_ATTRIBUTES selection primitives. A canonical name / alias is "relevant"
# to a document when its tokens appear (exactly = tier 2, or by 6-char prefix = tier 1) in
# the document's own text. Cyrillic presence in the canonical name is the language proxy
# (no language column exists on km.attributes — same proxy the OI-114 audit used).
_CYRILLIC_RE = re.compile(r"[Ѐ-ӿ]")


def _build_han_re() -> re.Pattern[str]:
    """W8-4 step 5 row D — the Han half of the attribute language proxy, built FROM THE
    REGISTRY's ``SCRIPT_RANGES[Script.HAN]`` rather than hand-written, for the same reason
    ``_build_attr_token_re`` is: the class moves with the registry, not with an edit."""
    from km.common.lang import SCRIPT_RANGES, Script

    parts = [
        f"{re.escape(chr(lo))}-{re.escape(chr(hi))}" for lo, hi in SCRIPT_RANGES.get(Script.HAN, ())
    ]
    return re.compile("[" + "".join(parts) + "]")


_HAN_RE = _build_han_re()

#: The pool languages of the attribute selector, in the order their quotas are taken. EN is
#: first because its quota alone carries the one-directional cross-language FLOOR.
#: Farsi FA-1d.4 (session 141b, DESIGN §2.8): fa APPENDED, so the en/ru/zh quota order does not move.
_ATTR_POOL_LANGS: tuple[str, ...] = ("en", "ru", "zh", "fa")


def _attr_language(name: str) -> str:
    """Script-derived language label for a canonical attribute name (there is no language
    column on ``km.attributes``; script IS the proxy, as the OI-114 audit used it).

    Han is tested FIRST: a name carrying Han is a zh name whatever else it carries, and a
    name with no Han reads exactly as the pre-W8-4 proxy did
    (``"ru" if _CYRILLIC_RE.search(name) else "en"``) — so no RU/EN label moves.

    Farsi FA-1d.4: an Arabic-script LETTER makes the name ``fa`` — only while fa is ACTIVE, so with fa inactive
    an Arabic-script name reads ``en`` exactly as before (the fa pool lands with its label: lane Z's lesson that a
    label without a pool drops rows, and a pool without a label is inert).

    Precedence (fa active): Han > Arabic-script letter > Cyrillic > en. A name carrying BOTH Cyrillic and Arabic-script
    letters reads ``fa`` while fa is active and ``ru`` while it is inactive (pinned in ``test_attr_pool_fa.py``)."""
    if _HAN_RE.search(name):
        return "zh"
    # Lazy imports keep this hunk in one place (lane rebase); fa_fold.ARABIC_LETTER is LETTERS, not the whole
    # block, so a name carrying only Persian digits is not labelled fa.
    from km.common.fa_fold import ARABIC_LETTER
    from km.common.lang import active

    if any(ch in ARABIC_LETTER for ch in name) and "fa" in active():
        return "fa"
    return "ru" if _CYRILLIC_RE.search(name) else "en"


def _build_attr_token_re() -> re.Pattern[str]:
    """W8-3 lane Z (E9 B3 W3.2) — the attribute tokeniser's class, built FROM THE REGISTRY.

    The hand-written ``[0-9a-zЀ-ӿ]+`` drops Han entirely, so a zh attribute name tokenises to
    nothing, ``_attr_tier`` returns 0 and no zh attribute is ever selected. The class is now
    digits plus every ACTIVE language's script range, so it widens with the registry instead
    of needing an edit per language.

    IDENTITY on ``{en, ru}`` is pinned by test: the built class matches exactly what the
    hand-written one matched on Latin/Cyrillic/digit input.

    ⚠ THIS IS NOT SUFFICIENT FOR zh, and the record says so rather than implying a fix.
    ``_attr_tier`` needs an exact-token (tier 2) or ``prefix_len``-character-prefix (tier 1)
    match, and Han is written WITHOUT word breaks — so a widened class makes a whole Han run
    ONE token and a short attribute name sitting mid-run still scores 0. E9's own scope line,
    carried verbatim: *"W3.2 lifts zh from 'structurally impossible' to 'possible when the
    attribute name starts a run or is a whole run'."* The residual is OI-271's cross-link
    (E9 review MN-11) and is NOT closed here; ``test_attr_token_han.py`` records it.
    """
    from km.common.lang import KNOWN, active

    parts: list[str] = ["0-9"]
    for code in sorted(active()):
        spec = KNOWN.get(code)
        if spec is None:
            continue
        for lo, hi in SCRIPT_RANGES.get(spec.script, ()):
            parts.append(f"{re.escape(chr(lo))}-{re.escape(chr(hi))}")
    return re.compile("[" + "".join(parts) + "]+")


_ATTR_TOKEN_RE = _build_attr_token_re()


def _attr_tier(name: str, toks: set[str], prefs: set[str], prefix_len: int) -> int:
    nt = _ATTR_TOKEN_RE.findall(name.lower())
    if not nt:
        return 0
    if all(t in toks for t in nt):
        return 2
    if all(t[:prefix_len] in prefs for t in nt):
        return 1
    return 0


def _attr_filler_pools(chunk_languages: list[str]) -> list[str]:
    """The pool languages that may take TIER-0 filler for a document: en always; another language only when the
    document carries it (first-class: by the document languages, else by the raw chunk labels; the reasons stand in
    :func:`select_known_attributes`)."""
    fc = cfg_first_class(None)
    doc_langs = {lang for lang in chunk_languages if lang in fc} or {"en"}
    carried = set(chunk_languages)
    return [
        c for c in _ATTR_POOL_LANGS if c == "en" or (c in doc_langs if c in fc else c in carried)
    ]


def _attr_quotas(
    named: list[str], chunk_languages: list[str], cap: int, ext: Mapping[str, Any]
) -> dict[str, int]:
    """The places each pool language gets, given the languages that have names (``named``); the rules are stated in
    :func:`select_known_attributes`. The quotas are never negative and add up to ``cap``."""
    lang_chunks = {
        code: sum(1 for lang in chunk_languages if lang == code) for code in _ATTR_POOL_LANGS
    }
    others = [c for c in _ATTR_POOL_LANGS if c != "en" and c in named]
    total = sum(lang_chunks[c] for c in ["en", *others])
    en_share = (lang_chunks["en"] / total) if total else 1.0
    cross_frac = float(ext["known_attributes_cross_lang_min_frac"])

    quotas: dict[str, int] = dict.fromkeys(_ATTR_POOL_LANGS, 0)
    quotas["en"] = min(cap, max(round(cap * en_share), int(cap * cross_frac)))
    rest = cap - quotas["en"]
    sub_total = sum(lang_chunks[c] for c in others)
    if rest > 0:
        if not others or sub_total <= 0:
            # `not others`: no non-EN pool has rows, so the leftover pass (which draws from
            # `en_pool[quotas["en"]:]`) disposes of `rest` exactly as the old code's empty
            # `ru_pool[:ru_q]` slice did. `sub_total <= 0`: the census languages carry no
            # chunks at all — then `total == 0`, `en_share == 1.0` and `rest == 0`, so this
            # is unreachable; it is written rather than assumed.
            for code in others[:1]:
                quotas[code] = rest
        else:
            given = 0
            for code in others[:-1]:
                # bounded by what is left: two shares rounded up could exceed `rest`, and a NEGATIVE last quota
                # would slice its pool from the end and offer nearly all of it
                q = min(round(rest * lang_chunks[code] / sub_total), rest - given)
                quotas[code] = q
                given += q
            quotas[others[-1]] = rest - given
    return quotas


def select_known_attributes(
    rows: list[dict],
    chunk_texts: list[str],
    chunk_languages: list[str],
    ext: dict,
) -> tuple[list[dict], dict]:
    """Per-document KNOWN_ATTRIBUTES selection (OI-114) — a PURE function (no DB).

    Replaces the alphabetical ``ORDER BY canonical_name LIMIT cap`` slice (which held
    exactly ONE Cyrillic name out of 7,151 canonical attributes) with:
      1. lexical relevance tiers  — every name/alias token present in the doc = tier 2;
         every token present by ``known_attributes_prefix_len`` prefix = tier 1 (RU
         inflection); no evidence = tier 0.
      2. a ONE-DIRECTIONAL language quota — every doc (RU included) reserves at least
         ``floor(cap * cross_lang_min_frac)`` EN slots because the language policy makes
         EN canonical names the convergence targets; the reverse does NOT hold — an EN
         doc gets non-EN names ONLY where its own text evidences them (tier>=1), never
         as global-frequency filler (review amendment, BLOCKING). W8-4 step 5 row D
         generalises the quota from the EN/RU pair to ``_ATTR_POOL_LANGS``: the census
         spans the languages the document CARRIES and HAS ROWS FOR, so a language with
         no rows takes no quota and dilutes nobody's share — which is why a document
         with no Han row reads byte-identically to the pre-W8-4 selector.
      3. live claim frequency — within a tier, higher ``claim_count`` first.

    ``rows`` are registry dicts {canonical_name, value_type, canonical_unit, aliases,
    claim_count}. Returns (selected, selection_meta); selected dicts carry the
    prompt-contract shape {canonical_name, value_type, unit, aliases}.
    """
    cap = int(ext["known_attributes_cap"])
    prefix_len = int(ext["known_attributes_prefix_len"])
    min_cc_tier0 = int(ext.get("known_attributes_min_claims_tier0", 0))

    empty_meta = {
        "selector": "relevance-v1",
        "n_selected": 0,
        "n_ru": 0,
        "n_en": 0,
        "n_zh": 0,
        "n_fa": 0,
        "n_tier2": 0,
        "n_tier1": 0,
        "n_tier0": 0,
        "first_class_fallback": False,
    }
    if cap <= 0 or not rows:
        fc0 = cfg_first_class(None)
        return [], {
            **empty_meta,
            "first_class_fallback": not any(c in fc0 for c in chunk_languages),
        }

    toks: set[str] = set()
    for txt in chunk_texts:
        toks.update(_ATTR_TOKEN_RE.findall(txt.lower()))
    prefs = {t[:prefix_len] for t in toks}

    # Document languages: only FIRST-CLASS codes count (E8 spec §A2, was the literal
    # ("ru", "en")), and the share is taken over the first-class-labelled chunks alone — so
    # `["ru", "en", "de"]` gives the same en_share 0.5 as today's `["ru", "en"]`. An
    # empty/other-only mix still reads as EN so a doc with no ru chunk never earns tier-0
    # Cyrillic filler; before E8 that fallback was SILENT, and after E8 it fires on documents
    # the system calls canonical (a German document's chunks read `de`, not `und`), so the
    # caller records it as a degradation (`claims.attribute_filler_language_fallback`).
    fc = cfg_first_class(None)
    doc_langs = {lang for lang in chunk_languages if lang in fc}
    first_class_fallback = not doc_langs
    if first_class_fallback:
        doc_langs = {"en"}
    # Score every registry row once.
    scored: list[dict] = []
    for r in rows:
        name = r["canonical_name"]
        tier = _attr_tier(name, toks, prefs, prefix_len)
        for alias in r.get("aliases") or []:
            if tier == 2:
                break
            tier = max(tier, _attr_tier(str(alias), toks, prefs, prefix_len))
        # W8-3 lane Z (E9 B3 W3.2) left this label at `"ru" if Cyrillic else "en"` ON
        # PURPOSE and recorded why, executed: with only two pools a row labelled `zh` joined
        # NEITHER and was dropped SILENTLY, so moving the label alone was a regression
        # (`eval/reports/session-94/w8-3/lane-Z/z8/attr-select-dryrun.txt`). W8-4 step 5
        # row D builds the third pool FIRST and moves the label with it, so the label is now
        # script-derived for all three pool languages. RU/EN labels are unmoved by
        # construction — see `_attr_language`.
        lang = _attr_language(name)
        scored.append(
            {
                "canonical_name": name,
                "value_type": r["value_type"],
                "unit": r.get("canonical_unit"),
                "aliases": r.get("aliases") or [],
                "_tier": tier,
                "_cc": int(r.get("claim_count") or 0),
                "_lang": lang,
            }
        )

    def _key(a: dict) -> tuple:
        return (-a["_tier"], -a["_cc"], a["canonical_name"])

    def _filler_ok(a: dict) -> bool:
        """Session-39 Package 1 (M-2, AD-R2): a TIER-0 row — one the document's own text does
        not evidence at all — earns a slot only once the corpus has used it ``min_cc_tier0``
        times. Applies in BOTH languages. Tier >= 1 is unaffected: a brand-new name the current
        document evidences is precisely the convergence anchor this block exists to offer, and
        excluding it would reintroduce the OI-114 starvation the selector was built to fix."""
        return a["_tier"] >= 1 or a["_cc"] >= min_cc_tier0

    # EN pool: tier-0 global-frequency filler is eligible above the claim floor (convergence
    # targets). Every NON-EN pool (RU, and since W8-4 step 5 row D, ZH): tier-0 filler
    # eligible ONLY when the doc itself carries that language, and then also above the
    # floor; otherwise restricted to lexically-evidenced (tier>=1) names.
    #
    # ⚠ The "does the doc carry it" test is `doc_langs` for a FIRST-CLASS language and the
    # raw chunk labels for the others. (HISTORY: the paragraph below describes the pre-flip
    # posture; since the W8-5 G.6c flip zh IS first-class, so it enters `doc_langs` like ru
    # and `_attr_filler_pools` reads `doc_langs` — the same answer as `carried` for zh.)
    # `zh` is ACTIVE but NOT first-class — executed
    # 2026-09-20: `lang.tier_of("zh")` is `unsupported` and `lang.SCRIPT_READY[Script.HAN]`
    # is False, so every zh claim is advisory everywhere until E9 B4 flips readiness
    # (`eval/reports/session-101/lane-d/probe-zh-tier.txt`). It is therefore never in
    # `doc_langs` (`cfg_first_class(None)` = {en, ru}), and reading `doc_langs` for it would
    # make the zh filler rule vacuous on a wholly-zh document — not "follows `ru_pool`'s
    # shape". So the predicate here is the one the rule NAMES: the document carries it.
    #
    # W8-4 step 5 row D's CHOICE, stated: tier-0 global-frequency filler is admitted for a
    # language whose registry tier is `unsupported`. That is deliberate and it is not the
    # E8 fail-open (`claims.attribute_filler_language_fallback`): filler is offered only on a
    # document that CARRIES zh chunks, never as a default on a document the system reads in
    # another language, and the claims it helps mint are advisory anyway. Offering the
    # convergence anchors is what stops OI-114 starvation on the first zh documents; the tier
    # gate that matters sits downstream, on the claims, not on the prompt's attribute list.
    #
    # The predicate is `_attr_filler_pools`.
    # ⚠ For "ru" it reduces to the pre-W8-4 predicate `"ru" in doc_langs` only
    # because `ru` is first-class in the SHIPPED config. A `[languages].first_class` without
    # `ru` is a legal value, and under it this reads `"ru" in carried` where the old code read
    # `"ru" in doc_langs` — i.e. it would GRANT RU tier-0 filler the old code refused.
    filler_pools = _attr_filler_pools(chunk_languages)
    pools: dict[str, list[dict]] = {}
    for code in _ATTR_POOL_LANGS:
        allow_filler = code in filler_pools
        pools[code] = sorted(
            (
                a
                for a in scored
                if a["_lang"] == code and (allow_filler or a["_tier"] >= 1) and _filler_ok(a)
            ),
            key=_key,
        )

    # Quotas, generalised from the old `en_q`/`ru_q = cap - en_q` split.
    #
    #  * the census spans the languages the document CARRIES **and has rows for**: a pool
    #    language with an empty pool earns no quota and does not dilute anyone else's share.
    #    EN is always in the census because its quota carries the cross-language floor and
    #    the pre-W8-4 code counted it unconditionally.
    #  * EN keeps that one-directional FLOOR;
    #  * what is left is divided among the remaining census languages in proportion to the
    #    chunks the document carries in each.
    #
    # On a document with no zh ROW the census is exactly `{en, ru}`, `en_share` is exactly
    # the old `en_chunks / (en_chunks + ru_chunks)`, and `rest` goes wholly to RU — i.e.
    # byte-identical to the old `ru_q = cap - en_q`, whatever the chunk labels say.
    quotas = _attr_quotas([c for c in _ATTR_POOL_LANGS if pools[c]], chunk_languages, cap, ext)

    selected = [a for code in _ATTR_POOL_LANGS for a in pools[code][: quotas[code]]]
    remaining = cap - len(selected)
    if remaining > 0:
        leftover = sorted(
            (a for code in _ATTR_POOL_LANGS for a in pools[code][quotas[code] :]), key=_key
        )
        selected += leftover[:remaining]

    selected.sort(key=_key)

    meta = {
        "selector": "relevance-v1",
        "n_selected": len(selected),
        "n_ru": sum(1 for a in selected if a["_lang"] == "ru"),
        "n_en": sum(1 for a in selected if a["_lang"] == "en"),
        "n_zh": sum(1 for a in selected if a["_lang"] == "zh"),
        "n_fa": sum(1 for a in selected if a["_lang"] == "fa"),
        "n_tier2": sum(1 for a in selected if a["_tier"] == 2),
        "n_tier1": sum(1 for a in selected if a["_tier"] == 1),
        "n_tier0": sum(1 for a in selected if a["_tier"] == 0),
        "first_class_fallback": first_class_fallback,
    }
    out = [
        {
            "canonical_name": a["canonical_name"],
            "value_type": a["value_type"],
            "unit": a["unit"],
            "aliases": a["aliases"],
        }
        for a in selected
    ]
    return out, meta


def _load_known_attributes(
    conn: Connection,
    ext: dict,
    chunk_texts: list[str],
    chunk_languages: list[str],
) -> tuple[list[dict], dict]:
    """The per-document KNOWN_ATTRIBUTES block (OI-114): the registry rows that can reach the list, read by index
    (:mod:`km.claims.attribute_candidates`), and :func:`select_known_attributes` over them.

    OI-1082: the list is the one the WHOLE registry would give, name for name; no read here is capped, so no name is
    out of reach because the store has grown. The meta records how many names the document evidenced and whether the
    most used names were read to fill the list."""
    from km.claims.attribute_candidates import load_candidates

    rows, read_meta = load_candidates(conn, ext, chunk_texts, chunk_languages)
    selected, meta = select_known_attributes(rows, chunk_texts, chunk_languages, ext)
    if meta.get("first_class_fallback"):
        # OI-29 discoverability: the EN attribute-filler defaults are being applied to a document
        # with NO first-class chunk. Before E8 that was a silent default reached only through
        # `und` chunks; now it fires on documents the system labels with a real language.
        #
        # OWN transaction, deliberately (review M1): the caller is `load_extract_doc`, run by
        # `ExtractHandler.prepare` under `with get_engine().connect() as conn:` — an autobegin
        # connection that is ROLLED BACK on exit. In `conn=` mode the row was inserted into that
        # doomed transaction and discarded, with `record()` returning True so nothing logged
        # either. The question here is "did this OCCUR?", not "did it take effect": the EN filler
        # was put into the prompt whatever the stage does next, so the marker must survive the
        # rollback. `record.py`'s own docstring draws exactly this line.
        # Severity `info` (S119 ALERTS row C3, R-120-4): the fallback is deliberate; the class
        # now rides the `instrumented events` line, and a default `warn` would paint it amber on
        # every de/it/pt document.
        record_degradation(
            "claims.attribute_filler_language_fallback",
            severity="info",
            detail={
                "chunk_languages": sorted(set(chunk_languages))[:20],
                "n_chunks": len(chunk_languages),
            },
        )
    return selected, {**meta, **read_meta}


def _load_known_concepts(conn: Connection, ext: dict) -> list[str]:
    # K3 lane L2 (PC-11; DESIGN-KG 1.2): a holder or a retired row is no known concept (the standing predicate).
    from km.graph.contract.fragments import standing_predicate

    cap = int(ext["known_concepts_cap"])
    rows = conn.execute(
        sqltext(
            "SELECT e.canonical_name FROM km.entities e WHERE e.entity_class = 'reference'"
            f" AND e.status IN ('active','provisional') AND {standing_predicate('e')}"
            " ORDER BY e.claim_count DESC, e.canonical_name LIMIT :cap"
        ),
        {"cap": cap},
    ).all()
    return [r[0] for r in rows]


def _dense_shrink_lever(ext: dict) -> float | None:
    """The dense-batch-shrink theta when ``[extraction].dense_batch_shrink`` is ON, else None.

    Read strictly (the ``saturation_stop_signal`` precedent): a non-boolean lever or a theta that
    is not a float in [0, 1) RAISES — a mistyped km.toml value must fail the stage loudly, never
    silently run the other arm. Since owner ruling R-122-44 (OI-583) the theta is RETIRED as a
    trigger — the per-batch rule fires on any truncated batch, no rate applies — but it stays
    validated and is recorded in the marker for provenance (the worker loaded the shipped config)."""
    on = ext.get("dense_batch_shrink", False)
    if not isinstance(on, bool):
        raise ValueError(f"[extraction].dense_batch_shrink must be a boolean, got {on!r}")
    if not on:
        return None
    theta = ext.get("dense_batch_shrink_theta")
    if isinstance(theta, bool) or not isinstance(theta, int | float) or not 0.0 <= theta < 1.0:
        raise ValueError(
            f"[extraction].dense_batch_shrink_theta must be a number in [0, 1), got {theta!r}"
        )
    return float(theta)


def _claim_capture_lever(ext: dict) -> tuple[float, str] | None:
    """``(kept_rate, dir)`` when ``[extraction].claim_capture`` is ON, else None (CITEFAIL ROW 3).

    Read strictly, the :func:`_dense_shrink_lever` precedent (FOLD s123-pre MINOR-2 — never in
    ``_ext_cfg``): a non-boolean lever, a kept rate that is not a number in [0, 1] or an empty /
    non-string dir RAISES, so a mistyped km.toml value fails the stage loudly."""
    on = ext.get("claim_capture", False)
    if not isinstance(on, bool):
        raise ValueError(f"[extraction].claim_capture must be a boolean, got {on!r}")
    if not on:
        return None
    rate = ext.get("claim_capture_kept_rate")
    if isinstance(rate, bool) or not isinstance(rate, int | float) or not 0.0 <= rate <= 1.0:
        raise ValueError(
            f"[extraction].claim_capture_kept_rate must be a number in [0, 1], got {rate!r}"
        )
    cap_dir = ext.get("claim_capture_dir")
    if not isinstance(cap_dir, str) or not cap_dir:
        raise ValueError(
            f"[extraction].claim_capture_dir must be a non-empty string, got {cap_dir!r}"
        )
    return float(rate), cap_dir


def _support_levers(ext: dict) -> tuple[str, str]:
    """``(support_validator, support_judge)`` read STRICTLY at stage start (OI-603 lane L2, Q14).

    An unknown value RAISES (a mistyped km.toml value fails the stage loudly, the
    :func:`_claim_capture_lever` precedent). ``support_judge`` other than "off" lazily imports
    :data:`SUPPORT_JUDGE_MODULE` (lane L4's module) and REFUSES unless it exists, its own card is
    recorded as passed (``CARD_PASSED is True``), it implements this stage's
    :data:`SUPPORT_JUDGE_STAGE_API`, and — for "accept" — the validator is "v2" (under shadow v1
    decides, so accept would be a silent no-op). With "off" the module is never imported."""
    validator = ext.get("support_validator", "v1")
    if not isinstance(validator, str) or validator not in SUPPORT_VALIDATOR_MODES:
        raise ValueError(
            f"[extraction].support_validator must be one of {SUPPORT_VALIDATOR_MODES}, "
            f"got {validator!r}"
        )
    if validator == "shadow" and ext.get("claim_capture", False) is not True:
        # Fable o3l2 r1 MINOR-4: shadow records ONLY into the claim capture, so without it the
        # lever would be a silent no-op (v1 runs, nothing is recorded) — refuse, never no-op.
        raise ValueError(
            "[extraction].support_validator = 'shadow' records the v2 verdict only in the claim "
            "capture; it needs [extraction].claim_capture = true"
        )
    judge = ext.get("support_judge", "off")
    if not isinstance(judge, str) or judge not in SUPPORT_JUDGE_MODES:
        raise ValueError(
            f"[extraction].support_judge must be one of {SUPPORT_JUDGE_MODES}, got {judge!r}"
        )
    override = support_judge_override(
        ext
    )  # validated in EVERY lever state: a bad value fails loudly even while off
    if judge != "off":
        _require_support_judge(judge, validator, override)
    # W1-7 / OI-1132: validated in EVERY lever state (a bad value fails loudly)
    fa_script_boundary_lever(ext)
    unworded_denials_lever(ext)
    return validator, judge


#: R-131-18: the km.toml-only override key (``[extraction]``; ADMIN_EDITABLE_EXCLUDE) and its code-closed allow-list
#: (mirrors km.claims.support_judge.OWNER_OVERRIDE_KEY / OWNER_OVERRIDE_RULINGS — pinned equal by test; this module
#: never imports the judge module while support_judge = off).
SUPPORT_JUDGE_OVERRIDE_KEY = "support_judge_owner_override"
SUPPORT_JUDGE_OVERRIDE_RULINGS: frozenset[str] = frozenset({"R-131-18"})


def support_judge_override(ext: dict) -> str | None:
    """``[extraction].support_judge_owner_override``: absent / "" -> None; a ruling id in
    :data:`SUPPORT_JUDGE_OVERRIDE_RULINGS` -> that id; anything else RAISES (never guessed, never a silent "none")."""
    value = ext.get(SUPPORT_JUDGE_OVERRIDE_KEY)
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value not in SUPPORT_JUDGE_OVERRIDE_RULINGS:
        raise ValueError(
            f"[extraction].{SUPPORT_JUDGE_OVERRIDE_KEY} must be absent, empty or one of "
            f"{sorted(SUPPORT_JUDGE_OVERRIDE_RULINGS)} (a code-closed list of owner rulings), got {value!r}"
        )
    return value


def _require_support_judge(judge: str, validator: str, override: str | None = None) -> None:
    """Refuse a judge mode the build cannot honour (never a silent no-op lever). The CARD_PASSED refusal alone may be
    passed by an owner override (R-131-18); the validator, module and STAGE_API refusals never are."""
    if validator == "v1":
        raise ValueError(
            f"[extraction].support_judge = {judge!r} needs support_validator 'shadow' or 'v2' "
            "(the judge reads the v2 verdict); got 'v1'"
        )
    try:
        mod = importlib.import_module(SUPPORT_JUDGE_MODULE)
    except ModuleNotFoundError as exc:
        if exc.name != SUPPORT_JUDGE_MODULE:
            raise
        raise ValueError(
            f"[extraction].support_judge = {judge!r} but {SUPPORT_JUDGE_MODULE} is not installed "
            "(lane L4); set support_judge = 'off'"
        ) from exc
    if getattr(mod, "CARD_PASSED", None) is not True:
        if override is None:
            raise ValueError(
                f"[extraction].support_judge = {judge!r} but {SUPPORT_JUDGE_MODULE}.CARD_PASSED is not "
                "True (the judge's own TEST CARD is not recorded as passed); set support_judge = 'off', or name "
                f"an owner ruling in [extraction].{SUPPORT_JUDGE_OVERRIDE_KEY} (allowed: "
                f"{sorted(SUPPORT_JUDGE_OVERRIDE_RULINGS)})"
            )
        if override not in getattr(mod, "OWNER_OVERRIDE_RULINGS", frozenset()):
            raise ValueError(
                f"[extraction].{SUPPORT_JUDGE_OVERRIDE_KEY} = {override!r} is not in "
                f"{SUPPORT_JUDGE_MODULE}.OWNER_OVERRIDE_RULINGS; set support_judge = 'off'"
            )
        logger.warning(
            "support_judge = %r runs UNDER OWNER OVERRIDE %s: %s.CARD_PASSED is False (the judge's own card did not "
            "pass); every judge record carries override=%s",
            judge,
            override,
            SUPPORT_JUDGE_MODULE,
            override,
        )
    if getattr(mod, "STAGE_API", None) != SUPPORT_JUDGE_STAGE_API:
        raise ValueError(
            f"[extraction].support_judge = {judge!r} but {SUPPORT_JUDGE_MODULE}.STAGE_API is "
            f"{getattr(mod, 'STAGE_API', None)!r}, this stage wires API {SUPPORT_JUDGE_STAGE_API}; "
            "set support_judge = 'off'"
        )
    if judge == "accept" and validator != "v2":
        # shadow: v1 decides, so an accepted upgrade could change nothing — a silent no-op lever.
        raise ValueError(
            "[extraction].support_judge = 'accept' needs support_validator 'v2' (under 'shadow' v1 "
            "decides and the judge can only record); use 'report' with shadow"
        )


def prepare_extract(
    doc: ExtractDoc,
    canon_text: str,
    ctx: StageContext,
    job: Job,
    *,
    prompt_variant: str | None = None,
) -> ExtractPrep:
    """Prepare-side: run the saturation loop over the doc's chunks (ALL model work here).

    N vote-counted passes converge in memory (design §5.4); NO DB writes and NO open
    transaction spans a pass (Trap 5). The injected pass-runner permutes batch composition
    by ``phase`` and reports per-chunk validity (M6). commit() writes the converged payload,
    the extraction_passes rows and the run_id into the resolve NextJob.

    OI-102 dispatcher cut-over: there is no ``budget`` any more. Every pass fans out at the
    fixed :data:`EXTRACT_FANOUT_K` and each request self-admits at the km-dispatch proxy, so
    the client-side planner (StreamBudget/EndpointBudget, the loan gate, the co-resident
    subtraction, the fence-checking heartbeat) is deleted along with the arithmetic that fed
    it. What prep still carries to commit is OBSERVATION, not planning: the per-pass width
    (the extract_fanout marker) and the per-batch engine the dispatcher actually chose.

    ``prompt_variant`` (session 146 build B1; ADOPT-XP2A, owner R-146-47, DESIGN-ADOPT-XP2A D4): the claims prompt
    override of :func:`extract_chunks` (an eval caller's keyword). It is RESOLVED ONCE here
    (:func:`km.claims.unit_extract.effective_variant`; ``None`` — the stage handler — follows the lever
    ``[extraction.unit_indexed].prompt_variant``) and the resolved name is handed on EXPLICITLY to every claims pass
    and to the relation step as a NON-None name (the base is ``"r5a"``: a callee handed None would follow the lever
    again), so one document never resolves twice. Under a variant the claims-pass system prompt is rendered ONCE here
    and handed to every pass with the variant's name, so the marker's ``unit_prompt_sha256`` hashes the string the
    passes were actually given (DEP.10). Under the base prompts with a base lever the passes get no keyword: today's
    call, byte for byte. A variant run records ``prep.prompt_marker`` (documents.meta.extract_prompt)."""
    ext = _ext_cfg(ctx.config)
    # ADOPT-XP2A (D4): THE resolution of this document's claims prompt (a refusal costs no model call)
    variant = unit_extract.effective_variant(ext, prompt_variant)
    resolved = variant if variant is not None else unit_extract.BASE_PROMPT
    # (RV-ADOPT m4) a variant's claims-pass system prompt, rendered HERE (the pin-checked renderer, on the config every
    # pass renders with; a refusal costs no claims pass) and handed to EVERY pass, so the marker hashes what was sent
    unit_system_prompt: str | None = None
    if variant is not None:
        from km.claims import unit_extract_xp1

        toml_ = getattr(ctx.config, "toml", ctx.config)
        unit_system_prompt = unit_extract_xp1.render_unit_prompt(
            toml_ if isinstance(toml_, dict) and "languages" in toml_ else None, variant
        )
    # the passes get the keyword whenever a no-keyword call would resolve differently or a variant runs; under the
    # base prompts and a base lever every pass is today's call shape (no keyword)
    pass_variant_kw: dict[str, str] = {}
    if variant is not None:
        assert unit_system_prompt is not None
        pass_variant_kw = {"prompt_variant": variant, "system_prompt": unit_system_prompt}
    elif unit_extract.effective_variant(ext) is not None:
        pass_variant_kw = {"prompt_variant": resolved}
    # R-147-54 (D-1853): the RESOLVED prompt decides whether a concept list rides the passes. The loader follows the
    # lever only, so an eval caller's keyword naming a prompt without the reference-plane rule drops the doc's list here
    # (extract_chunks would refuse it); every other prompt gets the loader's list unchanged (None off-plane).
    pass_known_concepts = (
        doc.known_concepts if variant not in unit_extract.NO_REFERENCE_PLANE else None
    )
    chunk_dicts = [c.as_dict() for c in doc.chunks]
    fanout_samples: list[int] = []
    batch_endpoints: dict[int, str] = {}
    # Session 120 lane SHRINK (TAIL T2-A), owner ruling R-122-44 (OI-583): per-DOCUMENT shrink
    # state — the PER-BATCH rule. It lives in THIS call's closure only, so it can never leak to
    # another job. Lever OFF: shrink is None and every pass calls extract_chunks exactly as
    # before (no isolation, no sinks). Lever ON: a batch that truncated in any pass has every
    # chunk planned ALONE in every LATER pass (no document threshold); a chunk that truncates
    # ALONE is flagged. ``shrink_theta`` is retired as a trigger — validated and recorded for
    # provenance only.
    shrink_theta = _dense_shrink_lever(ext)
    shrink: dict | None = None
    # Session 123 plan CITEFAIL ROW 3 (OI-603): the per-DOCUMENT capture sink (all passes), lever
    # ON only. Lever OFF: no sink, and extract_chunks is never handed the kwarg.
    capture_lever = _claim_capture_lever(ext)
    # OI-603 lane L2: the support levers at STAGE START (an unknown value, or a judge mode the
    # build cannot honour, refuses before any model call).
    support_validator, _support_judge = _support_levers(ext)
    # OI-1250 F-A: the admission lever, read STRICTLY at stage start (before any model call)
    overlap_on = overlap_admit_mod.enabled(ext)
    unit_extract.quote_stand_ins(
        ext
    )  # OI-1392: a mistyped switch refuses here, before any model call
    relation_check_on = relation_check_mod.mode(ext) != "off"  # OI-1394: likewise
    # D-378: the relation step's prompt is rendered (and its pin checked) HERE, before any model call — a refusal
    # costs no claims pass.
    relstep_prompt = _relation_step_prompt(ctx, ext, resolved)
    capture_sink = (
        ClaimCaptureSink(kept_rate=capture_lever[0], support_validator=support_validator)
        if capture_lever
        else None
    )
    shrink_isolated: set[str] = set()
    if shrink_theta is not None:
        shrink = {
            "enabled": True,
            "theta": shrink_theta,
            "truncation_failures_by_pass": [],
            "n_batches_by_pass": [],
            "isolated_n": 0,
            "flagged_n": 0,
            "flagged_chunks": [],
        }

    def pass_runner(phase: int) -> PassOutput:
        # UNCONDITIONAL width (design Rev 4 §0a). The old branch sampled a budget and could
        # collapse to the strictly-serial path for a whole pass; there is nothing to sample
        # now — the proxy admits (or queues) each request, so the client's job is simply to
        # offer the work. Recorded per pass so documents.meta.extract_fanout stays the
        # restart-durable proof of the width this doc actually ran at.
        k = EXTRACT_FANOUT_K
        k_sample = k
        fanout_samples.append(k_sample)
        shrink_kw: dict = {}
        pass_truncated: set[str] = set()
        pass_lone_truncated: set[str] = set()
        if shrink is not None:
            shrink_kw["truncated_ids"] = pass_truncated
            shrink_kw["lone_truncated_ids"] = pass_lone_truncated
            # R-122-44 per-batch rule: everything collected SO FAR (from earlier passes) is
            # planned alone in this pass. Empty on pass 1 -> the shipped plan. There is no
            # document-level theta trigger and no global batch ceiling — non-isolated chunks
            # still batch at batch_chunks_max.
            shrink_kw["isolate"] = frozenset(shrink_isolated)
        if capture_sink is not None:
            shrink_kw["capture"] = capture_sink
        shrink_kw.update(pass_variant_kw)
        payloads, counters = extract_chunks(
            ctx.llm,
            ctx.config,
            chunk_dicts,
            known_attributes=doc.known_attributes,
            known_concepts=pass_known_concepts,
            canon_text=canon_text,
            heartbeat=ctx.heartbeat,
            phase=phase,
            k=k,
            on_batch_endpoint=batch_endpoints.__setitem__,
            **shrink_kw,
        )
        if shrink is not None:
            # The isolation set accumulates over EVERY pass: a chunk that sat in a truncated
            # top-level batch in any pass so far is planned alone in every later pass (R-122-44).
            shrink_isolated.update(pass_truncated)
            shrink["truncation_failures_by_pass"].append(
                int(counters.get("truncation_failures", 0))
            )
            shrink["n_batches_by_pass"].append(int(counters.get("n_batches", 0)))
            shrink["isolated_n"] = len(shrink_isolated)
            if pass_lone_truncated:
                flagged = list(shrink["flagged_chunks"])
                # Sorted: the marker must be byte-deterministic across runs (a set's iteration
                # order is process-dependent).
                for cid in sorted(pass_lone_truncated):
                    if cid not in flagged:
                        flagged.append(cid)
                shrink["flagged_chunks"] = flagged
                shrink["flagged_n"] = len(flagged)
                logger.info(
                    "extract doc=%s dense batch shrink: %d chunk(s) truncated ALONE and flagged",
                    doc.doc_id,
                    len(pass_lone_truncated),
                )
        # `fanout_k` keeps its documented meaning — the width this pass ran at (the signal
        # docs/progress/session-12/oi63-oi102-validation.md greps for). The separate
        # `k_ceiling` field is dropped: there is no provider narrowing below a ceiling any
        # more, so the two numbers were always equal and printing both invited the reader to
        # look for a gap that cannot exist.
        logger.info(
            "extract doc=%s pass=%d fanout_k=%d batches=%d",
            doc.doc_id,
            phase,
            k,
            counters.get("n_batches", 0),
        )
        # extract_chunks emits a payload ONLY for chunks that produced parseable JSON
        # (even zero-claim ones), so its keys ARE this pass's valid chunks (M6). A pass
        # with chunks but zero valid chunks is wholly invalid (all truncated after bisect).
        valid_chunk_ids = set(payloads)
        invalid = bool(chunk_dicts) and not valid_chunk_ids
        claims_by_chunk = {
            cid: [StagedClaim(**c) for c in p.get("claims", [])] for cid, p in payloads.items()
        }
        # OI-1250 F-A: the pass's held claims (the payload key exists only with the lever on and something held)
        held_by_chunk = {
            cid: [overlap_admit_mod.held_from_record(h, cid) for h in p[overlap_admit_mod.HELD_KEY]]
            for cid, p in payloads.items()
            if p.get(overlap_admit_mod.HELD_KEY)
        }
        return PassOutput(
            invalid=invalid,
            claims_by_chunk=claims_by_chunk,
            valid_chunk_ids=valid_chunk_ids,
            citation_fail_rate=float(counters.get("citation_fail_rate", 0.0)),
            counters=counters,
            payloads=payloads,
            group_size=len(chunk_dicts),
            held_by_chunk=held_by_chunk,
        )

    sat = run_saturation(pass_runner, ext, heartbeat=ctx.heartbeat)

    # OI-1250 F-A (D-2375): THE ADMISSION, once, after every pass -- the held claims of the valid passes (unioned by
    # claim_id) against EVERY kept claim of the document: this run's converged claims and, on a partial run, the staged
    # claims of the chunks it did not re-extract. Admitted claims join their chunk's converged claims (stamped) BEFORE
    # the scope vote below, so they are staged exactly like any other claim; the rest ride the payload as held records.
    admission: overlap_admit_mod.Admission | None = None
    overlap_marker: dict | None = None
    held_records: dict[str, list[dict]] = {}
    if overlap_on:
        # every row commit will NOT rewrite stays kept (REVIEW m-2): an untouched chunk of a partial run, a chunk with
        # no converged payload in this run (e.g. a json-failed owner whose earlier row stands)
        rewritten = set(sat.aux_by_chunk) | set(sat.staged_by_chunk)
        # (named `unrewritten`: tests/unit/graph/test_cf1_inert.py reads the graph column's name assigned as a reader)
        unrewritten = [
            r for cid, recs in doc.stored_by_chunk.items() if cid not in rewritten for r in recs
        ]
        # W1-7 S1 (REVIEW-W17-code m-6): a claim the Farsi safe form recovered keeps no held claim out (with it,
        # a recovered value would block a today-path fact the lever-off run admits: the entity is not compared)
        kept_facts = [
            overlap_admit_mod.Fact(c)
            for cs in sat.staged_by_chunk.values()
            for c in cs
            if not _is_recovered(c)
        ] + [
            overlap_admit_mod.Fact(r)
            for r in (unrewritten if doc.stored_by_chunk else doc.stored_claims)
            if not _staged_dict_recovered(r)
        ]
        admission = overlap_admit_mod.admit(sat.held, kept_facts, via=overlap_admit_mod.VIA_EXTRACT)
        # INV.01: every admitted span asserted exact on canon AGAIN, here (a miss raises SupportSpanError: rolls back)
        overlap_admit_mod.assert_grounded(admission, canon_text)
        for cid_s, admitted in admission.admitted_by_chunk().items():
            sat.staged_by_chunk.setdefault(uuid.UUID(cid_s), []).extend(admitted)
    # support-v2.15 (OI-1255): after the admission, so a denial is also read against the facts it let in
    sat.staged_by_chunk, told = _drop_told_denials(sat.staged_by_chunk, admission)
    if told:
        sat.doc_counters["grounded_claims"] = len(sat.staged)
    if admission is not None:
        held_records = admission.held_records_by_chunk()
        if admission.held:
            sat.doc_counters["grounded_claims"] = sum(
                len(cs) for cs in sat.staged_by_chunk.values()
            )
            sat.doc_counters["overlap_held"] = admission.held
            sat.doc_counters["overlap_admitted"] = len(admission.admitted)
        partial = None
        if doc.stored_claims or doc.stored_held or any(c.doc_prev is not None for c in doc.chunks):
            partial = overlap_admit_mod.partial_report(
                doc.stored_claims,
                doc.stored_held,
                [c for cs in sat.staged_by_chunk.values() for c in cs],
            )
        overlap_marker = overlap_admit_mod.marker(admission, partial=partial)
        if capture_sink is not None:
            capture_sink.header_extra[overlap_admit_mod.MARKER_KEY] = overlap_marker

    # CITEFAIL ROW 3: written HERE, after the loop returns (run_id now exists) and before commit's
    # transaction opens, so the file write can never break the stage's one-transaction rule. A
    # commit that never happens leaves an orphan keyed by a run_id absent from extraction_passes.
    claim_capture: dict | None = None
    if capture_sink is not None and capture_lever is not None:
        claim_capture = write_capture(
            capture_sink,
            capture_dir=capture_lever[1],
            doc_id=doc.doc_id,
            doc_sha256=doc.sha256,
            run_id=sat.run_id,
            extractor_version=str(ext["extractor_version"]),
            pass_records=sat.pass_records,
        )

    # Session 27 (design §2, order §8-4: reattribution → vote → re-mint): the extract-side
    # scope vote + §1.1 canonicalizer over the CONVERGED staged claims. Both flags default
    # OFF, in which case this is a no-op returning the identical structures (flags-off pin).
    staged_by_chunk, scope_vote_stats = _apply_scope_vote_if_enabled(ext, sat.staged_by_chunk)
    if scope_vote_stats is not None:
        # The merge can collapse accumulators, so the converged-claim count moves with it.
        sat.doc_counters["grounded_claims"] = sum(len(cs) for cs in staged_by_chunk.values())
    sat.doc_counters.update(_denial_counters(ext, staged_by_chunk, told))

    # Assemble the converged per-chunk chunk_extractions payloads (claims carry
    # sighting_passes; relations/entities/counters come from _merge_aux). Drive over every
    # chunk that was valid in ANY pass so zero-claim valid chunks still get a row.
    payloads: dict[uuid.UUID, dict] = {}
    for cid in set(sat.aux_by_chunk) | set(staged_by_chunk):
        aux = sat.aux_by_chunk.get(cid, {})
        claims = staged_by_chunk.get(cid, [])
        payloads[cid] = {
            "extractor_version": aux.get("extractor_version") or str(ext["extractor_version"]),
            "claims": [_staged_dict(c) for c in claims],
            "relations": aux.get("relations", []),
            "entities": aux.get("entities", []),
            "counters": aux.get("counters", {}),
        }
    # OI-1250 F-A: the held claims NOT admitted ride their chunk's payload (additive key; a partial re-extract reads
    # them back). A held claim's chunk was valid in the pass that held it, so its payload exists; a miss is loud.
    by_str = {str(cid): cid for cid in payloads}
    for cid_s, recs in sorted(held_records.items()):
        if cid_s in by_str:
            payloads[by_str[cid_s]][overlap_admit_mod.HELD_KEY] = recs
        else:
            logger.warning(
                "extract doc=%s: %d held claim(s) of chunk %s have no converged payload; not staged",
                doc.doc_id,
                len(recs),
                cid_s,
            )

    # D-378 (DARK by `[extraction.unit_indexed]`): the RELATION STEP, once, after the claims passes — its entities and
    # relations are unioned into the converged payloads (the passes' record wins on a key); a chunk with no converged
    # payload gets none, so the degraded regions below are unchanged.
    relation_step = _run_relation_step(
        ctx, ext, doc, payloads, relstep_prompt, prompt_variant=resolved
    )
    # OI-1394: does the passage state each relation? Asked once every relation of the document is known; the answer
    # stands beside it in the payload. What goes on to km.relations is the view's decision (km.claims.staged_filters).
    relation_check = (
        relation_check_mod.check(
            ctx.llm, ext, chunk_dicts, payloads, k=EXTRACT_FANOUT_K, heartbeat=ctx.heartbeat
        )
        if relation_check_on
        else None
    )
    prompt_marker: dict | None = None
    if variant is not None:
        from km.claims import unit_extract_xp1

        prompt_marker = {
            "variant": variant,
            # the sha256 of the EXACT system string every claims pass was handed (RV-ADOPT m4; DEP.10)
            "unit_prompt_sha256": hashlib.sha256(
                (unit_system_prompt or "").encode("utf-8")
            ).hexdigest(),
            "unit_schema_name": unit_extract_xp1.UNIT_SCHEMA_NAME,
            # the pooled claims-pass counters (valid passes; _aggregate_doc_counters): EVENTS, never distinct facts
            "counters": unit_extract_xp1.counter_block(sat.doc_counters),
        }
        if unit_extract.quote_stand_ins(
            ext
        ):  # OI-1392: which form this document's passages were shown in
            prompt_marker[unit_extract.QUOTE_LEVER] = {
                "claims_requests": int(sat.doc_counters.get(_QUOTE_STAND_INS, 0))
            }

    # Track 1: chunks that produced NO converged payload AND carry a known page are the residual
    # truncated regions — degrade (not quarantine) them for discoverability. OI-980: every such chunk
    # (NULL page included) is also listed in ``lost_chunks`` for the commit's ledger row. A NULL-page chunk
    # can't be region-scoped (the doc-level extract_gate flag is its only record). NOTE (plan
    # bisect FOLD r1 MAJOR-1): page-less formats (html / txt) chunk at page 0, not NULL, so a
    # document whose chunks all sit on page 0 gets ONE (0, 0) region that spans the whole
    # document (a QUAR-10 row 4 / W9-G question, unchanged here).
    lost = [c for c in doc.chunks if c.chunk_id not in payloads]
    failed_pages = sorted({c.page for c in lost if c.page is not None})
    degraded_regions = _contiguous_ranges(failed_pages) if failed_pages else []
    # OI-981: the json validity of the CONVERGED run, the value Gate C's EXTRACT_JSON reads (see gate_c).
    sat.doc_counters[RECOVERED_VALIDITY_KEY] = _recovered_json_validity(
        len(doc.chunks), len(lost), sat.pass_records
    )

    # OI-334 (W8-3 lane H): the document-class measurement, taken HERE because this is the site
    # that holds the canonical text — `split_gate_outcomes` receives outcomes, counters and the
    # extraction config, and no document handle at all (round-1 MAJOR-5). It rides `doc_counters`,
    # which is exactly what the gate split is handed, using the same direct-write route as
    # `grounded_claims` above (the pass-counter whitelist is for PER-PASS counters; this is a
    # property of the document). Measurement only — the DARK rule that read it is deleted
    # (R-122-13, plan citefail R1 decision D3); R-122-12's measure-first leg reads it.
    sat.doc_counters[FORMULA_COUNTER_KEY] = formula_line_share(canon_text)

    only = job.payload.get("only_chunks") if isinstance(job.payload, dict) else None
    return ExtractPrep(
        skip=False,
        payloads=payloads,
        doc_counters=sat.doc_counters,
        only_chunks=only,
        run_id=sat.run_id,
        pass_records=sat.pass_records,
        per_chunk_valid_passes=sat.per_chunk_valid_passes,
        citation_fail_rates=sat.citation_fail_rates,
        n_passes=sat.n_passes,
        stop_reason=sat.stop_reason,
        saturation_alert=sat.saturation_alert,
        stop_signal=sat.stop_signal,
        stop_epsilon=sat.stop_epsilon,
        known_attributes_meta=_known_attributes_meta_with_hint_enum(
            doc.known_attributes_meta, ext, sat.doc_counters
        ),
        fanout_samples=fanout_samples,
        fanout_k_min=min(fanout_samples) if fanout_samples else None,
        fanout_k_max_seen=max(fanout_samples) if fanout_samples else None,
        degraded_regions=degraded_regions,
        lost_chunks=[
            {"seq": int(c.seq), "page": c.page} for c in sorted(lost, key=lambda c: c.seq)
        ],
        scope_vote_stats=scope_vote_stats,
        batch_endpoints=batch_endpoints,
        batch_shrink=shrink,
        claim_capture=claim_capture,
        support_validator=support_validator,
        relation_step=relation_step,
        relation_check=relation_check,
        prompt_marker=prompt_marker,
        overlap_admit=overlap_marker,
    )


def _relation_step_prompt(
    ctx: StageContext, ext: dict, prompt_variant: str | None = None
) -> str | None:
    """D-378: the relation step's rendered system prompt (pin-checked), or None when the mode or its step is off.
    The prompt is resolved by :func:`km.claims.unit_extract.effective_variant` (ADOPT-XP2A D4: ``prompt_variant``
    None follows the lever, ``"r5a"`` is the base, a variant name is that variant); under a variant it is the
    variant's relation-step prompt, checked against the variant's pins file (``relation_step_prompt`` is then not
    read); a variant refuses here, before any model call, when the mode is off."""
    variant = unit_extract.effective_variant(ext, prompt_variant)
    mode = unit_extract.unit_mode(ext)
    if mode is None or not mode.relation_step:
        return None
    toml = getattr(ctx.config, "toml", ctx.config)
    render_cfg = toml if isinstance(toml, dict) and "languages" in toml else None
    if variant is not None:
        from km.claims import unit_extract_xp1

        return unit_extract_xp1.render_relation_step_prompt(render_cfg, variant)
    return unit_extract.render_relation_step_prompt(render_cfg, mode.relation_step_prompt)


def _run_relation_step(
    ctx: StageContext,
    ext: dict,
    doc: ExtractDoc,
    payloads: dict[uuid.UUID, dict],
    system_text: str | None = None,
    *,
    prompt_variant: str | None = None,
) -> dict | None:
    """D-378: the unit-indexed mode's relation step (``unit_extract.relation_step``) over EVERY chunk of the document
    in seq order (the confirmed arm's batches), fed each chunk's stored claims as known subjects; its staged
    entities / relations are unioned into ``payloads`` in place. Returns the step's record (the
    ``documents.meta.extract_relation_step`` marker), or None when the mode or its step is off.

    ``prompt_variant`` (session 146 B1; ADOPT-XP2A D4: resolved by :func:`km.claims.unit_extract.effective_variant`,
    None = the lever; prepare_extract hands its resolved name): under a variant the step runs the variant (its prompt,
    its schema, its translation); each chunk's text carries the claims passes' unit markers, the units rebuilt
    through the SAME view path the passes read (``_locality_units`` over a fresh v2 ``_SupportCtx``), so a
    relation's ``unit`` names the same unit."""
    variant = unit_extract.effective_variant(ext, prompt_variant)
    mode = unit_extract.unit_mode(ext)
    if mode is None or not mode.relation_step:
        return None
    if system_text is None:
        system_text = _relation_step_prompt(
            ctx, ext, variant if variant is not None else unit_extract.BASE_PROMPT
        )
    assert system_text is not None
    chunk_dicts = [c.as_dict() for c in doc.chunks]
    # W1-7 / OI-1132 (REVIEW-W17-code m-REL): a claim the safe form recovered names no known subject to the step's
    # model, so the relation step's input is the lever-off one (its subject is still resolved and minted, P-9)
    claims_by_id = {
        str(cid): [c for c in (p.get("claims") or []) if not _staged_dict_recovered(c)]
        for cid, p in payloads.items()
    }
    variant_kw: dict[str, Any] = {}
    if variant is not None:
        sctx = _SupportCtx(mode="v2")
        variant_kw["unit_ctx"] = unit_extract.UnitContext(
            chunk_dicts, lambda c: _locality_units(sctx, dict(c)), variant=variant
        )
    graph, record = unit_extract.relation_step(
        ctx.llm,
        ext,
        chunk_dicts,
        claims_by_id,
        system_text=system_text,
        k=EXTRACT_FANOUT_K,
        heartbeat=ctx.heartbeat,
        **variant_kw,
    )
    by_id = {str(cid): cid for cid in payloads}
    n_e = n_r = 0
    no_payload = 0
    for key, add in graph.items():
        cid = by_id.get(key)
        if cid is None:
            no_payload += 1
            continue
        de, dr = unit_extract.union_relation_step(payloads[cid], add)
        n_e += de
        n_r += dr
    if variant is not None:
        from km.claims import unit_extract_xp1

        prompt_name, prompt_sha = (
            variant,
            unit_extract_xp1.relation_step_prompt_sha256(variant),
        )
    else:
        prompt_name = mode.relation_step_prompt
        prompt_sha = unit_extract.RELATION_STEP_PROMPTS[mode.relation_step_prompt][1]
    return {
        **record,
        "prompt": prompt_name,
        "prompt_sha256": prompt_sha,
        "entities_added": n_e,
        "relations_added": n_r,
        "chunks_without_payload": no_payload,
    }


def _apply_scope_vote_if_enabled(ext: dict, staged_by_chunk: dict) -> tuple[dict, dict | None]:
    """Gate + dispatch for the session-27 scope vote/canonicalizer (design §2).

    ``scope_vote_enabled`` turns on the per-fact vote (+ re-mint/merge);
    ``scope_vocabulary_enforced`` turns on the §1.1 canonicalizer (the one choke point that
    also covers salvage-recovered claims). Either alone still re-mints/merges — a rewritten
    scope changes ``claim_id`` by construction. With BOTH off (the code default) the input
    is returned UNTOUCHED — same object, no stats, no audit row (the flags-off pin)."""
    vote = bool(ext.get("scope_vote_enabled"))
    # The vote canonicalizes even when vocabulary enforcement is off (design §2: "the vote
    # also applies the §1.1 alias/value canonicalization — one choke point"; review H2):
    # the §6 verdict rule flips each lever independently, and a vote over RAW variants
    # would count `config` vs `condition` as distinct scopes — weakening the vote itself.
    canonicalize = vote or bool(ext.get("scope_vocabulary_enforced"))
    if not vote and not canonicalize:
        return staged_by_chunk, None
    from km.claims.scope_vote import apply_scope_vote

    return apply_scope_vote(
        staged_by_chunk,
        rule=str(ext.get("scope_vote_rule") or "majority"),
        vote=vote,
        canonicalize=canonicalize,
    )


#: OI-981: the doc counter Gate C's EXTRACT_JSON reads — the json validity of the CONVERGED run (see
#: :func:`_recovered_json_validity`). ``json_validity`` keeps its meaning (the MEDIAN per-pass validity) for every
#: other reader: the region / ledger detail, the extract_gate detail, the telemetry.
RECOVERED_VALIDITY_KEY = "json_validity_recovered"


def _recovered_json_validity(n_chunks: int, n_lost: int, pass_records: list[PassRecord]) -> float:
    """OI-981: the share of the run's judged chunks that ended with a CONVERGED payload (valid in at least one valid
    pass), i.e. ``(judged - lost) / judged`` with ``judged = n_chunks - budget_overflow`` (T6-DA-3: an overflow is not
    a model-JSON failure, in the denominator or among the lost). 1.0 when nothing was judged.

    Why not the median per-pass ``json_validity``: the passes are redundant re-extractions of the SAME chunks (a
    rotated batch composition, the union stored), so a chunk that failed alone in one pass and parsed in another lost
    nothing, while the median charged it (D-413, canary K2: 34/34 rows stored, EXTRACT_JSON fired). The failures each
    pass counts are already the ones that remain after that pass's bisect (``_extract_batch_bisecting`` charges only a
    terminal chunk); what the median missed is the CROSS-PASS recovery. A chunk lost in every pass still counts, so a
    document whose passes all fail still reads 0 and quarantines (HARD, below the hard floor).

    ``budget_overflow`` is the largest any pass recorded: a single chunk overflows on its own size and the shared
    head, never on the pass's rotation, so every pass drops the same chunks; clamped so the share stays in [0, 1]."""
    overflow = max((int(r.budget_overflow or 0) for r in pass_records), default=0)
    judged = n_chunks - overflow
    if judged <= 0:
        return 1.0
    lost_judged = min(max(0, n_lost - overflow), judged)
    return (judged - lost_judged) / judged


def _gate_json_validity(counters: Mapping) -> float:
    """OI-981: the json validity Gate C judges — the converged run's (:data:`RECOVERED_VALIDITY_KEY`), or the median
    per-pass ``json_validity`` for counters that carry no converged reading (a hand-built or pre-OI-981 caller)."""
    v = counters.get(RECOVERED_VALIDITY_KEY)
    return float(counters.get("json_validity", 1.0) if v is None else v)


def _gate_hard_validity(counters: Mapping) -> float:
    """OI-981 / D-570 (review finding 2 (i)): the value the HARD floor (``gate_json_validity_hard_min``) judges —
    min(median per-pass ``json_validity``, the converged reading). The hard floor is a PLANE alarm: a document whose
    chunks failed in most passes quarantines (and invites a rerun) even when one pass recovered every chunk, since its
    claims then carry roughly single-pass recall. The soft band reads the converged value alone, so a recovered
    failure above the floor (canary K2: median 0.97) still flags nothing."""
    return min(float(counters.get("json_validity", 1.0)), _gate_json_validity(counters))


def gate_c(counters: dict, ext: dict) -> list[GateOutcome]:
    """Gate C (M34, doc scope): JSON validity / citation-fail / confidence collapse.

    OI-981: EXTRACT_JSON judges the CONVERGED run's validity (:func:`_gate_json_validity`), not the median per-pass
    one; D-570: it ALSO fires when :func:`_gate_hard_validity` (min of the two) is under the hard floor, so the plane
    alarm survives. The detail records both readings and names what fired it."""
    outcomes: list[GateOutcome] = []
    if not counters or counters.get("total_chunks", 0) == 0:
        return outcomes
    judged_validity = _gate_json_validity(counters)
    hard_validity = _gate_hard_validity(counters)
    below_soft = judged_validity < float(ext["gate_json_validity_min"])
    below_hard = hard_validity < float(ext["gate_json_validity_hard_min"])
    if below_soft or below_hard:
        outcomes.append(
            GateOutcome(
                passed=False,
                code="EXTRACT_JSON",
                detail={
                    "json_validity": round(counters["json_validity"], 4),
                    # OI-981 / OI-99: the value judged against the threshold, so a flagged doc is self-describing.
                    "judged_validity": round(judged_validity, 4),
                    "judged_on": (
                        "pass_median"
                        if counters.get(RECOVERED_VALIDITY_KEY) is None
                        else "converged"
                        if below_soft
                        else "pass_median_hard_floor"  # D-570: nothing lost, but most passes failed
                    ),
                    # D-570: the value the hard floor judged (min of the median and the converged reading).
                    "hard_validity": round(hard_validity, 4),
                    "json_failures": counters["json_failures"],
                    # Distinguish truncation (output overran max_tokens) from genuine
                    # schema garbage — a high count here is the batch-too-big signal,
                    # not a broken prompt (Wave-6b phase-2). Not a gate input; annotation only.
                    "truncation_failures": counters.get("truncation_failures", 0),
                    "total_chunks": counters["total_chunks"],
                    # OI-99: record the value judged against, so a flagged doc is self-describing
                    # (OI-29 discoverability) and a restarted worker's config is provable from state.
                    "threshold": float(ext["gate_json_validity_min"]),
                },
            )
        )
    if counters["citation_fail_rate"] > float(ext["gate_citation_fail_max"]):
        outcomes.append(
            GateOutcome(
                passed=False,
                code="CITATION_FAIL",
                detail={
                    "citation_fail_rate": round(counters["citation_fail_rate"], 4),
                    "grounding_failures": counters["grounding_failures"],
                    "raw_claims": counters["raw_claims"],
                    # OI-99: the effective gate_citation_fail_max this doc was judged against.
                    # _write_extract_gate_signal splats this into documents.meta.extract_gate, so
                    # every flagged doc carries its threshold — the durable, in-DB proof of which
                    # config produced the flag (pre-OI-99 rows have no 'threshold' key).
                    "threshold": float(ext["gate_citation_fail_max"]),
                    # OI-603 lane L2 (Q10): under support_validator = "v2" the rate counts
                    # UNSUPPORTED + NO_READING drops — a different quantity, so the flag (and its
                    # extract_gate_advisory audit row, which carries this detail) is stamped with
                    # the rule. Absent under v1 / shadow: today's detail byte for byte.
                    **(
                        {"rule": EXTRACT_GROUNDING_RULE_V2}
                        if ext.get("support_validator", "v1") == "v2"
                        else {}
                    ),
                },
            )
        )
    if counters["grounded_claims"] >= int(ext["gate_conf_min_claims"]) and counters[
        "conf_stddev"
    ] < float(ext["gate_conf_stddev_min"]):
        outcomes.append(
            GateOutcome(
                passed=False,
                code="EXTRACT_CONF",
                detail={
                    "conf_stddev": round(counters["conf_stddev"], 4),
                    "grounded_claims": counters["grounded_claims"],
                },
            )
        )
    return outcomes


def split_gate_outcomes(
    outcomes: list[GateOutcome], counters: dict, ext: dict
) -> tuple[list[GateOutcome], list[GateOutcome]]:
    """Partition Gate-C outcomes into (hard, soft) — D-1/D-4, session-4 plan §2.

    HARD = quarantine, claim pipeline ends (as before). SOFT = degrade-class:

    * CITATION_FAIL — ALWAYS, at every rate, 100 % included (R-122-13 / R-122-25; the D-4
      hard ceiling is retired). The doc's staged payloads carry ONLY byte-exact-grounded
      claims (per-claim drops in ``_stage_claim``), so the survivors flow to resolve while
      the doc-level flag (``documents.meta.extract_gate``) records the degradation.
    * EXTRACT_JSON at or above ``gate_json_validity_hard_min`` (Track 1, 2026-07-24) — a
      PARTIAL truncation. The chunks that DID parse produced grounded claims through the
      unchanged path; discarding a 500-claim document because one chunk overran the output
      budget is the failure this split ends. The residual truncated chunks are recorded as
      DEGRADED ``doc_regions`` (``_write_truncated_regions``), never silently promoted.

    HARD is now only a WHOLESALE EXTRACT_JSON (validity below the hard floor: the majority
    never produced valid JSON) and EXTRACT_CONF (retired by threshold, D-5, but hard if ever
    re-enabled). The partition is PER OUTCOME: a soft CITATION_FAIL co-firing with a hard
    wholesale EXTRACT_JSON is still recorded soft (its meta flag survives a later
    force-accept, D-11) while ``ExtractHandler.commit`` quarantines on the non-empty ``hard``.
    """
    hard: list[GateOutcome] = []
    soft: list[GateOutcome] = []
    json_hard_min = float(ext["gate_json_validity_hard_min"])
    # OI-981 / D-570: the hard floor reads min(median, converged)
    json_validity = _gate_hard_validity(counters)
    for outcome in outcomes:
        if outcome.code == "CITATION_FAIL":
            # R-122-13 / R-122-25: never a quarantine, at any rate (the D-4 ceiling and the
            # DARK OI-334 formula-dense exception to it are both retired, decision D3).
            soft.append(outcome)
        elif outcome.code == "EXTRACT_JSON" and json_validity >= json_hard_min:
            # Partial truncation: the parsed chunks' byte-exact-grounded claims flow to resolve;
            # a wholesale failure (json_validity < json_hard_min) stays HARD below.
            soft.append(outcome)
        else:
            hard.append(outcome)
    return hard, soft


#: The report-only ungrounded-share record's rule label (plan citefail R2). A change to what the
#: record pools or how it reads 0/0 is a NEW label, so old and new readings never mix silently.
EXTRACT_GROUNDING_RULE = "doc_grounding.v1"
#: OI-603 lane L2 (PLAN-r5 Q10): the label under support_validator = "v2" — the same name and
#: denominator (raw_claims), but the numerator is the v2 drops (UNSUPPORTED + NO_READING), recorded
#: with their reasons (``unsupported_by_reason``) and the ``support_tier`` histogram.
EXTRACT_GROUNDING_RULE_V2 = "doc_grounding.v2"


def _extract_grounding_record(prep: ExtractPrep) -> dict:
    """The ``documents.meta.extract_grounding`` value for one gate-evaluated run (R-122-13).

    U = sum grounding_failures / sum raw_claims over every JSON-valid pass of THIS run — exactly
    prep.doc_counters' pooled triple, the SAME quantity the 0.18 soft CITATION_FAIL flag reads.
    It is the VALIDATOR-REJECTED share, not a fabrication share (OI-603: today's grounding rejects
    supported claims too), and it is report-only: no bar, no gate.

    ``pool`` says which passes the triple came from: "json_valid" when at least one pass parsed,
    "no_json_valid_pass" when the doc-counter aggregation fell back to the invalid passes'
    counters (raw_claims 0). ``rate`` is None — JSON null, NEVER 0.0 — whenever raw_claims is 0:
    a 0/0 is no reading, and a stored 0.0 would read as a clean document to any reader that forgot
    the raw_claims >= 1 clause. Unrounded, so ``rate > 0.50`` is exact at the bar.
    """
    dc = prep.doc_counters or {}
    gf = int(dc.get("grounding_failures", 0) or 0)
    raw = int(dc.get("raw_claims", 0) or 0)
    valid = int(prep.n_passes or 0)
    rec: dict = {
        "rate": (gf / raw) if raw else None,
        "grounding_failures": gf,
        "raw_claims": raw,
        "valid_passes": valid,
        "pool": "json_valid" if valid >= 1 else "no_json_valid_pass",
        "rule": EXTRACT_GROUNDING_RULE,
    }
    if prep.support_validator == "v2":
        # OI-603 lane L2 (Q10): the v2 reading — grounding_failures ARE the v2 drops here.
        rec["rule"] = EXTRACT_GROUNDING_RULE_V2
        rec["validator"] = support_mod.VALIDATOR_VERSION
        rec["unsupported_by_reason"] = {
            k[len(SUPPORT_DROP_PREFIX) :]: int(v)
            for k, v in sorted(dc.items())
            if k.startswith(SUPPORT_DROP_PREFIX)
        }
        rec["support_tier"] = {
            k[len(SUPPORT_TIER_PREFIX) :]: int(v)
            for k, v in sorted(dc.items())
            if k.startswith(SUPPORT_TIER_PREFIX)
        }
        rec["support_partial"] = int(dc.get("support_partial", 0) or 0)
        # v2.10 (OI-1231, F5): the origin of the kept claims' anchors (:func:`support_anchor_keys`)
        rec["support_anchor"] = {
            k[len(SUPPORT_ANCHOR_PREFIX) :]: int(v)
            for k, v in sorted(dc.items())
            if k.startswith(SUPPORT_ANCHOR_PREFIX)
        }
        judge = {
            k[len(SUPPORT_JUDGE_PREFIX) :]: int(v)
            for k, v in sorted(dc.items())
            if k.startswith(SUPPORT_JUDGE_PREFIX)
        }
        if judge:
            # OI-603 lane L4: present ONLY when a pass ran the judge (support_judge != "off").
            rec["support_judge"] = judge
        boundary = {
            k[len(SUPPORT_BOUNDARY_PREFIX) :]: int(v)
            for k, v in sorted(dc.items())
            if k.startswith(SUPPORT_BOUNDARY_PREFIX)
        }
        if boundary:
            # W1-7 / OI-1132: present ONLY when a pass ran the safe form ([extraction].fa_script_boundary = "advisory"
            # under v2; its counters are seeded, so "on, nothing recovered" reads {"recovered": 0, ...}, never absent)
            rec["support_boundary"] = boundary
        denial = {
            k[len(SUPPORT_DENIAL_PREFIX) :]: int(v)
            for k, v in sorted(dc.items())
            if k.startswith(SUPPORT_DENIAL_PREFIX)
        }
        if denial:  # support-v2.15 (OI-1255): present, zeros included, while [extraction].unworded_denials acts
            rec["support_denial"] = denial
    return rec


def _record_boundary_recoveries(conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep) -> None:
    """W1-7 / OI-1132 (DESIGN-W17-SAFE-r1 2.6, the OI-1226 pattern): ONE ``claims.fa_script_boundary`` ledger row
    (severity ``info``: the rule working; unthrottled; in the stage's commit transaction, so it is written iff the
    recovered facts it counts are) for a run that recovered a fact or kept one out by the judge's 'no' (S5). Counts only.
    Nothing while the lever is off (no ``support_boundary.*`` counter exists then)."""
    dc = prep.doc_counters or {}
    counts = {
        k: int(dc.get(SUPPORT_BOUNDARY_PREFIX + k, 0) or 0) for k in SUPPORT_BOUNDARY_COUNTERS
    }
    if not any(counts.values()):
        return
    record_degradation(
        support_mod.BOUNDARY_DEGRADATION_CLASS,
        severity="info",
        subject_type="document",
        subject_id=doc_id,
        detail={**counts, "validator": support_mod.VALIDATOR_VERSION},
        conn=conn,
        throttle=False,
    )


def _write_extract_grounding(conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep) -> None:
    """SET ``documents.meta.extract_grounding`` on EVERY gate-evaluated run (plan citefail R2).

    Unconditional and written BEFORE the hard branch, so every gate-evaluated run — a
    hard-quarantined one included — leaves a record and none vanishes from the report-only
    ">50 % ungrounded" population that ``km status`` counts. Additive jsonb key: no migration,
    no fingerprint. Replaced (never accumulated) on each FULL run: it describes the latest run that
    covered every eligible chunk. Since OI-643 / R-131-7 a PARTIAL run (an ``only_chunks`` subset)
    never reaches this writer — its record goes to ``extract_grounding_partial[<run key>]``
    (:func:`_write_partial_grounding`); before that fix a subset's triple replaced the whole-document
    reading (branch review N-7; OI-603 re-baselines).
    """
    conn.execute(
        sqltext(
            "UPDATE km.documents SET meta = meta ||"
            " jsonb_build_object('extract_grounding', CAST(:rec AS jsonb))"
            " WHERE doc_id = :d"
        ),
        {"d": doc_id, "rec": _json_dumps(_extract_grounding_record(prep))},
    )


def _write_extract_gate_signal(
    conn: Connection, doc_id: uuid.UUID, soft: list[GateOutcome]
) -> None:
    """Own the ``documents.meta.extract_gate`` lifecycle (D-3/D-10/D-11).

    Unconditional each gate-evaluated extract run: SET when a soft outcome fired
    (even when a hard outcome co-fired and wins — the flag must survive a later
    force-accept), REMOVED otherwise (a clean pass, or a hard-only run where the
    quarantine code is the authoritative signal). identify.py's quarantine_code
    clear names the stranded-residue hazard this prevents: a stale flag lies.

    No timestamp in the meta value, deliberately: the paired audit row's DB-side
    ``ts DEFAULT now()`` already records when, and a Python wall-clock copy would
    add nondeterminism for zero information. Audit action is the NEW
    ``extract_gate_advisory`` — never ``'quarantine'``, which admin.py groups on.
    """
    from km.ingest.quarantine import SYSTEM_ACTOR, _audit

    if soft:
        codes = [o.code for o in soft]
        # Prefer EXTRACT_JSON as the primary code when it co-fires — the truncation degradation is
        # the one recovery/telemetry keys on; else keep the last soft outcome. 'codes' persists the
        # FULL soft set so no soft signal is silently dropped (OI-29 discoverability). Track 1
        # (H3): gate_c appends EXTRACT_JSON BEFORE CITATION_FAIL, so soft[-1] alone would have
        # hidden every co-firing soft truncation from meta AND from _extract_gate_counts.
        outcome = next((o for o in soft if o.code == "EXTRACT_JSON"), soft[-1])
        signal = {"code": outcome.code, "codes": codes, **outcome.detail}
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta ||"
                " jsonb_build_object('extract_gate', CAST(:sig AS jsonb))"
                " WHERE doc_id = :d"
            ),
            {"d": doc_id, "sig": _json_dumps(signal)},
        )
        _audit(
            conn,
            SYSTEM_ACTOR,
            "extract_gate_advisory",
            {"doc_id": doc_id, "code": outcome.code, "codes": codes, "detail": outcome.detail},
        )
    else:
        conn.execute(
            sqltext("UPDATE km.documents SET meta = meta - 'extract_gate' WHERE doc_id = :d"),
            {"d": doc_id},
        )


#: The region code for a residual truncated / budget-overflowed chunk (Track 1). ONE code for
#: the whole class: a budget_overflow chunk (unreachable at the 8192-token chunk hard-cap, but
#: handled) is likewise genuinely-unextracted content, so it shares the label rather than
#: splitting a second code for an unreachable case (H8).
TRUNCATED_REGION_CODE = "EXTRACT_TRUNCATED"


def _write_truncated_regions(
    conn: Connection,
    doc_id: uuid.UUID,
    soft: list[GateOutcome],
    hard: list[GateOutcome],
    prep: ExtractPrep,
) -> None:
    """Own the EXTRACT_TRUNCATED degraded-region lifecycle (Track 1, H1/H2). Unconditional on
    every gate-evaluated extract run: DELETE this doc's prior EXTRACT_TRUNCATED degraded rows
    (a clean re-extract must not leave a stale region — mirrors _write_extract_gate_signal's
    set/remove; identify.py deletes only status='quarantined' regions, so it would otherwise
    strand these), then re-insert the current residual-truncation regions whenever no hard outcome
    won (a doc that quarantines wholesale must not also carry degraded regions). OI-980: the insert
    no longer waits for a SOFT EXTRACT_JSON — Gate C reads the MEDIAN per-pass json_validity
    against 0.98, so a document of 50+ judged chunks that loses one chunk in every pass fired
    nothing and its loss was silent; ``soft`` is kept in the signature for the twins' symmetry.
    The delete is scoped to THIS code, so a degraded region owned by another mechanism is never
    collateral damage. Runs inside the caller's transaction.

    FULL runs only (an ``only_chunks`` list covering every eligible chunk counts as full). Since
    OI-643 / R-131-7 a PARTIAL run goes to :func:`_write_partial_truncated_regions`, which deletes
    only rows wholly inside pages the run COVERED; before that fix this doc-wide delete ran on a
    subset and erased rows on pages the run never touched."""
    conn.execute(
        sqltext(
            "DELETE FROM km.doc_regions WHERE doc_id = :d"
            " AND status = 'degraded' AND quarantine_code = :code"
        ),
        {"d": doc_id, "code": TRUNCATED_REGION_CODE},
    )
    if hard:
        return
    jv = round(float(prep.doc_counters.get("json_validity", 1.0)), 4)
    for ps, pe in prep.degraded_regions:
        mark_region_degraded(conn, doc_id, ps, pe, TRUNCATED_REGION_CODE, {"json_validity": jv})


# ------------------------------------------------------------------------------------------------
# OI-624 ROW 4 (plan eval/reports/session-129/oi624/PLAN.txt r3; Fable r1 MAJOR-1, controller decision (a); r2 MINOR-D/E).
# A `region_accept`-tagged run (the targeted re-extract `km ingest region-accept` enqueues for ONE accepted page range)
# judges and writes ONLY for that range. Untagged runs keep the writers above when FULL; an untagged PARTIAL run is
# scoped by the OI-643 twins below (R-131-7).
# ------------------------------------------------------------------------------------------------

#: The tag's payload key (same literal as ``km.ingest.quarantine.REGION_ACCEPT_PAYLOAD_KEY``).
REGION_ACCEPT_PAYLOAD_KEY = "region_accept"
#: ``documents.meta`` map ``{<accept audit id>: {pages, code, codes, detail}}`` — a tagged run's SOFT gate signal. SET for
#: its own audit id on soft, only ITS entry removed when clean (the doc-level ``extract_gate`` is the full run's; never
#: touched by a tagged run).
REGION_GATE_META_KEY = "extract_gate_region_accept"
#: ``documents.meta`` map ``{<accept audit id>: {...the run's grounding record, pages}}`` — the full-run
#: ``extract_grounding`` (what ``km status`` counts) is never replaced by a tagged run.
REGION_GROUNDING_META_KEY = "extract_grounding_region_accept"
#: The tagged soft signal's audit action — DISTINCT from ``extract_gate_advisory`` on purpose: /admin/quarantine takes
#: ``max(ts)`` of that action as ``flagged_at`` and renders it beside the DOC-level flag (r2 MINOR-E).
REGION_GATE_AUDIT_ACTION = "extract_gate_advisory_region"


@dataclass(frozen=True)
class RegionAcceptScope:
    """A tagged run's scope: the accept's audit id and the inclusive accepted page range."""

    audit_id: int
    page_start: int
    page_end: int

    @property
    def key(self) -> str:
        return str(self.audit_id)


def region_accept_scope(payload: object) -> RegionAcceptScope | None:
    """The tag of an extract job, or None for an untagged run. A PRESENT but malformed tag raises ``ValueError`` — never a
    silent fall-back to document scope (T24)."""
    if not isinstance(payload, dict) or REGION_ACCEPT_PAYLOAD_KEY not in payload:
        return None
    raw = payload[REGION_ACCEPT_PAYLOAD_KEY]
    if not isinstance(raw, dict):
        raise ValueError(f"extract payload region_accept must be an object, got {raw!r}")
    aid, pages = raw.get("audit_id"), raw.get("pages")
    if not isinstance(pages, list) or len(pages) != 2:
        raise ValueError(f"extract payload region_accept malformed: {raw!r}")
    a, b = pages[0], pages[1]
    # ONE type check per value (it is also what narrows them for the checker); bool is an int subclass and refused.
    if (
        not isinstance(aid, int)
        or not isinstance(a, int)
        or not isinstance(b, int)
        or any(isinstance(v, bool) for v in (aid, a, b))
    ):
        raise ValueError(f"extract payload region_accept malformed: {raw!r}")
    if a < 1 or b < a:
        raise ValueError(f"extract payload region_accept pages must be 1 <= a <= b: {raw!r}")
    return RegionAcceptScope(audit_id=aid, page_start=a, page_end=b)


_MAP_SET_SQL = sqltext(
    "UPDATE km.documents SET meta = meta || jsonb_build_object(CAST(:k AS text),"
    " (CASE WHEN jsonb_typeof(meta -> CAST(:k AS text)) = 'object' THEN meta -> CAST(:k AS text)"
    "  ELSE '{}'::jsonb END) || jsonb_build_object(CAST(:id AS text), CAST(:v AS jsonb)))"
    " WHERE doc_id = :d"
)
_MAP_DEL_SQL = sqltext(
    "UPDATE km.documents SET meta = CASE"
    "  WHEN (meta -> CAST(:k AS text)) - CAST(:id AS text) = '{}'::jsonb THEN meta - CAST(:k AS text)"
    "  ELSE jsonb_set(meta, ARRAY[CAST(:k AS text)], (meta -> CAST(:k AS text)) - CAST(:id AS text)) END"
    " WHERE doc_id = :d AND jsonb_typeof(meta -> CAST(:k AS text)) = 'object'"
    "   AND (meta -> CAST(:k AS text)) ? CAST(:id AS text)"
)


def _write_region_gate_signal(
    conn: Connection, doc_id: uuid.UUID, scope: RegionAcceptScope, soft: list[GateOutcome]
) -> None:
    """The tagged twin of :func:`_write_extract_gate_signal`: same choice of the representative outcome, written into
    ``meta.extract_gate_region_accept[<audit id>]`` + ONE ``extract_gate_advisory_region`` audit row on soft; only this
    accept's entry removed when clean."""
    from km.ingest.quarantine import SYSTEM_ACTOR, _audit

    pages = [scope.page_start, scope.page_end]
    if soft:
        codes = [o.code for o in soft]
        outcome = next((o for o in soft if o.code == "EXTRACT_JSON"), soft[-1])
        entry = {"pages": pages, "code": outcome.code, "codes": codes, "detail": outcome.detail}
        conn.execute(
            _MAP_SET_SQL,
            {"d": doc_id, "k": REGION_GATE_META_KEY, "id": scope.key, "v": _json_dumps(entry)},
        )
        _audit(
            conn,
            SYSTEM_ACTOR,
            REGION_GATE_AUDIT_ACTION,
            {
                "doc_id": doc_id,
                "audit_id": scope.audit_id,
                "pages": pages,
                "code": outcome.code,
                "codes": codes,
                "detail": outcome.detail,
            },
        )
    else:
        conn.execute(_MAP_DEL_SQL, {"d": doc_id, "k": REGION_GATE_META_KEY, "id": scope.key})


def _write_region_grounding(
    conn: Connection, doc_id: uuid.UUID, scope: RegionAcceptScope, prep: ExtractPrep
) -> None:
    """The tagged twin of :func:`_write_extract_grounding`: the run's record under its accept's audit id."""
    rec = {**_extract_grounding_record(prep), "pages": [scope.page_start, scope.page_end]}
    conn.execute(
        _MAP_SET_SQL,
        {"d": doc_id, "k": REGION_GROUNDING_META_KEY, "id": scope.key, "v": _json_dumps(rec)},
    )


def _write_region_truncated_regions(
    conn: Connection,
    doc_id: uuid.UUID,
    scope: RegionAcceptScope,
    soft: list[GateOutcome],
    hard: list[GateOutcome],
    prep: ExtractPrep,
) -> None:
    """The tagged twin of :func:`_write_truncated_regions`, bounded to [a,b]: delete only EXTRACT_TRUNCATED rows lying
    wholly inside the range, insert only this run's ranges (inside by construction — the loader restricted the chunks to
    the run's ``only_chunks``; a range outside raises). A row straddling the boundary (e.g. [a-1,a]) is kept beside a new
    [a,a] row — harmless: a degraded row hides nothing (r2 NIT-1)."""
    for ps, pe in prep.degraded_regions:
        if ps < scope.page_start or pe > scope.page_end:
            raise ValueError(
                f"region_accept run {scope.audit_id}: degraded range {ps}-{pe} outside the accepted"
                f" {scope.page_start}-{scope.page_end}"
            )
    conn.execute(
        sqltext(
            "DELETE FROM km.doc_regions WHERE doc_id = :d AND status = 'degraded' AND quarantine_code = :code"
            " AND page_start >= :ps AND page_end <= :pe"
        ),
        {"d": doc_id, "code": TRUNCATED_REGION_CODE, "ps": scope.page_start, "pe": scope.page_end},
    )
    if hard:
        return
    jv = round(float(prep.doc_counters.get("json_validity", 1.0)), 4)
    for ps, pe in prep.degraded_regions:
        mark_region_degraded(conn, doc_id, ps, pe, TRUNCATED_REGION_CODE, {"json_validity": jv})


def _region_hard_outcome(outcome: GateOutcome, scope: RegionAcceptScope) -> GateOutcome:
    """A tagged run's HARD outcome re-holds the accepted range as a REGION (a visible row on /admin/quarantine; the
    document stays 'active'). EXTRACT_JSON is not a figure-recovery exempt code, so the hide covers everything on [a,b],
    the figure recovery included (r2 NIT-2); a later accept of that row restores it."""
    return GateOutcome(
        passed=False,
        code=outcome.code,
        pages=(scope.page_start, scope.page_end),
        detail={
            **outcome.detail,
            "scope": "region_accept",
            "region_accept_audit_id": scope.audit_id,
        },
    )


# ------------------------------------------------------------------------------------------------
# OI-643 / owner ruling R-131-7 ("fix everywhere"): OI-624 ROW 4's page scoping for EVERY partial run. An untagged
# extract run whose ``only_chunks`` does NOT cover every currently extract-eligible chunk of the document (``km reextract
# <chunk>``, the CL-4 relabel act and its revert, any future caller of ``reextract_chunks`` with a subset) judges and
# writes ONLY for the pages it ran:
#   * a HARD outcome re-holds the run's page ranges as REGIONS (never a doc-scope quarantine);
#   * the soft signal and the grounding record go to per-run maps keyed by the run's ``rerun`` nonce (the
#     ``reextract.start`` audit id), under a DISTINCT audit action — the full run's ``extract_gate`` /
#     ``extract_grounding`` are never touched;
#   * EXTRACT_TRUNCATED rows are deleted only when they lie wholly inside pages the run COVERED (every eligible chunk of
#     the page was in the run) — a page shared with a chunk the run did not re-extract keeps its row.
# A run whose ``only_chunks`` covers every eligible chunk (``km reextract --doc``) IS a full run and keeps the doc-level
# writers; a full run also clears the partial maps and the OI-643 "from a partial run" mark (both superseded by it).
# A ``region_accept``-tagged run keeps ROW 4's own scoping (it is checked first).
# ------------------------------------------------------------------------------------------------

#: ``documents.meta`` map ``{<run key>: {pages, code, codes, hard_codes, detail, n_chunks, n_eligible}}`` — a partial
#: run's gate signal (SET on soft or hard, only ITS entry removed when clean).
PARTIAL_GATE_META_KEY = "extract_gate_partial"
#: ``documents.meta`` map ``{<run key>: {...the run's grounding record, pages, n_chunks, n_eligible}}``. Both partial maps
#: grow one entry per partial run key until a FULL run clears them (ROW 4 parity; accepted, Fable r1 NIT-4) — a document
#: re-extracted chunk by chunk N times carries N grounding entries (a few hundred bytes each).
PARTIAL_GROUNDING_META_KEY = "extract_grounding_partial"
#: The partial run's gate audit action — distinct from ``extract_gate_advisory`` (/admin/quarantine's ``flagged_at``).
PARTIAL_GATE_AUDIT_ACTION = "extract_gate_advisory_partial"
#: ``documents.meta`` key the OI-643 marking act (:mod:`km.claims.partial_verdicts`) sets on a document whose
#: doc-level verdict was written by a partial run BEFORE this fix (never reconstructed). A full run clears it.
PARTIAL_OVERWRITE_META_KEY = "extract_partial_overwrite"
#: ``apply_quarantine`` detail ``scope`` of a partial run's region hold.
PARTIAL_SCOPE_LABEL = "partial_reextract"


@dataclass(frozen=True)
class PartialRunScope:
    """A partial run's scope: its key, the inclusive page ranges it ran, the page ranges it COVERED (every eligible
    chunk on the page was in the run), the HOLDABLE ranges (pages >= 1 only — see :data:`MIN_HOLD_PAGE`) and the counts
    that make it partial."""

    key: str
    ranges: tuple[tuple[int, int], ...]
    covered_ranges: tuple[tuple[int, int], ...]
    n_chunks: int
    n_eligible: int
    n_unpaged: int
    hold_ranges: tuple[tuple[int, int], ...] = ()
    n_page0: int = 0

    @property
    def pages_json(self) -> list[list[int]]:
        return [[a, b] for a, b in self.ranges]


#: The lowest page a partial run's HARD outcome may hold as a region (Fable r1 MAJOR-1). ``km ingest region-accept`` /
#: ``region-unaccept`` refuse ``page_start < 1`` (``quarantine._check_bounds``), so a (0,0) quarantined row would hide
#: every page-0 chunk with no page-scoped reversal. Page-0 (and NULL-page) chunks are therefore UNHELD on a hard partial
#: run: no region row, no retrievable clear — the run's gate-map entry (``hard_codes``, ``n_page0``) is the record.
MIN_HOLD_PAGE = 1

_PARTIAL_SCOPE_CHUNKS_SQL = sqltext(
    "SELECT chunk_id, page,"
    " (kind = ANY(:kinds) AND NOT quoted AND extract_eligible AND retrievable) AS eligible"
    " FROM km.chunks WHERE doc_id = :d"
)


def partial_scope_from_rows(
    key: str, run_ids: set[str], rows: list[tuple[str, int | None, bool]]
) -> PartialRunScope | None:
    """Pure: given the run's ``only_chunks`` ids and the document's chunk rows ``(chunk_id, page, eligible)``, return
    None when the run covers every eligible chunk (a FULL run) or its :class:`PartialRunScope` otherwise. The run RAN
    only its ELIGIBLE chunks (the loader's own filter), so an ineligible id in ``only_chunks`` (``km reextract --doc``
    lists every chunk, drop markers included) adds no page and no count."""
    eligible = {cid for cid, _, el in rows if el}
    if eligible <= run_ids:
        return None
    ran = [(cid, page) for cid, page, el in rows if el and cid in run_ids]
    run_pages = sorted({p for _, p in ran if p is not None})
    uncovered = {p for cid, p, el in rows if el and p is not None and cid not in run_ids}
    covered = [p for p in run_pages if p not in uncovered]
    return PartialRunScope(
        key=key,
        ranges=tuple(_contiguous_ranges(run_pages)),
        covered_ranges=tuple(_contiguous_ranges(covered)),
        n_chunks=len(ran),
        n_eligible=len(eligible),
        n_unpaged=sum(1 for _, p in ran if p is None),
        hold_ranges=tuple(_contiguous_ranges([p for p in run_pages if p >= MIN_HOLD_PAGE])),
        n_page0=sum(1 for _, p in ran if p is not None and p < MIN_HOLD_PAGE),
    )


def partial_run_key(job: Job) -> str:
    """The run's map key: its ``rerun`` nonce (the ``reextract.start`` audit id every ``reextract_chunks`` payload
    carries), else ``job:<job_id>``."""
    payload = job.payload if isinstance(job.payload, dict) else {}
    rerun = payload.get("rerun")
    if isinstance(rerun, int) and not isinstance(rerun, bool):
        return str(rerun)
    return f"job:{job.job_id}"


def partial_run_scope(conn: Connection, doc_id: uuid.UUID, job: Job) -> PartialRunScope | None:
    """The scope of an UNTAGGED extract run, read in the commit transaction: None for a run without ``only_chunks``
    or one whose ``only_chunks`` covers every currently eligible chunk (both are full runs)."""
    payload = job.payload if isinstance(job.payload, dict) else {}
    only = payload.get("only_chunks")
    if not only:
        return None
    run_ids = {str(c) for c in only}
    rows = [
        (str(r[0]), r[1], bool(r[2]))
        for r in conn.execute(
            _PARTIAL_SCOPE_CHUNKS_SQL, {"d": doc_id, "kinds": list(ELIGIBLE_KINDS)}
        ).all()
    ]
    return partial_scope_from_rows(partial_run_key(job), run_ids, rows)


def _write_partial_gate_signal(
    conn: Connection,
    doc_id: uuid.UUID,
    scope: PartialRunScope,
    soft: list[GateOutcome],
    hard: list[GateOutcome],
) -> None:
    """The partial twin of :func:`_write_extract_gate_signal`: the run's entry in ``meta.extract_gate_partial`` + ONE
    ``extract_gate_advisory_partial`` audit row when a soft OR hard outcome fired (a hard one is recorded here too:
    with no page to hold — every run chunk unpaged — this entry is its only record); only this run's entry removed
    when clean."""
    from km.ingest.quarantine import SYSTEM_ACTOR, _audit

    if not soft and not hard:
        conn.execute(_MAP_DEL_SQL, {"d": doc_id, "k": PARTIAL_GATE_META_KEY, "id": scope.key})
        return
    codes = [o.code for o in soft]
    hard_codes = [o.code for o in hard]
    outcome = next((o for o in soft if o.code == "EXTRACT_JSON"), soft[-1] if soft else hard[-1])
    entry = {
        "pages": scope.pages_json,
        "code": outcome.code,
        "codes": codes,
        "hard_codes": hard_codes,
        "detail": outcome.detail,
        "n_chunks": scope.n_chunks,
        "n_eligible": scope.n_eligible,
        "n_unpaged": scope.n_unpaged,
        "n_page0": scope.n_page0,
        "hold_pages": [[a, b] for a, b in scope.hold_ranges],
    }
    conn.execute(
        _MAP_SET_SQL,
        {"d": doc_id, "k": PARTIAL_GATE_META_KEY, "id": scope.key, "v": _json_dumps(entry)},
    )
    _audit(
        conn,
        SYSTEM_ACTOR,
        PARTIAL_GATE_AUDIT_ACTION,
        {"doc_id": doc_id, "run_key": scope.key, **entry},
    )


def _write_partial_grounding(
    conn: Connection, doc_id: uuid.UUID, scope: PartialRunScope, prep: ExtractPrep
) -> None:
    """The partial twin of :func:`_write_extract_grounding`: the run's record under its run key."""
    rec = {
        **_extract_grounding_record(prep),
        "pages": scope.pages_json,
        "n_chunks": scope.n_chunks,
        "n_eligible": scope.n_eligible,
    }
    conn.execute(
        _MAP_SET_SQL,
        {"d": doc_id, "k": PARTIAL_GROUNDING_META_KEY, "id": scope.key, "v": _json_dumps(rec)},
    )


def _write_partial_truncated_regions(
    conn: Connection,
    doc_id: uuid.UUID,
    scope: PartialRunScope,
    soft: list[GateOutcome],
    hard: list[GateOutcome],
    prep: ExtractPrep,
) -> None:
    """The partial twin of :func:`_write_truncated_regions`: delete only EXTRACT_TRUNCATED rows lying wholly inside a
    COVERED page range, insert only this run's ranges (on its own pages by construction — the loader restricted the
    chunks to ``only_chunks``; a range outside the run's pages raises)."""
    for ps, pe in prep.degraded_regions:
        if not any(a <= ps and pe <= b for a, b in scope.ranges):
            raise ValueError(
                f"partial run {scope.key}: degraded range {ps}-{pe} outside the run's pages {scope.pages_json}"
            )
    for a, b in scope.covered_ranges:
        conn.execute(
            sqltext(
                "DELETE FROM km.doc_regions WHERE doc_id = :d AND status = 'degraded' AND quarantine_code = :code"
                " AND page_start >= :ps AND page_end <= :pe"
            ),
            {"d": doc_id, "code": TRUNCATED_REGION_CODE, "ps": a, "pe": b},
        )
    if hard:
        return
    jv = round(float(prep.doc_counters.get("json_validity", 1.0)), 4)
    for ps, pe in prep.degraded_regions:
        mark_region_degraded(conn, doc_id, ps, pe, TRUNCATED_REGION_CODE, {"json_validity": jv})


def _partial_hard_outcomes(outcome: GateOutcome, scope: PartialRunScope) -> list[GateOutcome]:
    """A partial run's HARD outcome re-holds each HOLDABLE page range it ran (pages >= :data:`MIN_HOLD_PAGE`) as a REGION
    (the document stays 'active'). Never a NULL-bounds row (that is DOCUMENT scope, OI-315) and never a page-0 row (no
    region-accept path, Fable r1 MAJOR-1): page-0 / unpaged run chunks are left unheld — the gate-map entry is the
    record."""
    return [
        GateOutcome(
            passed=False,
            code=outcome.code,
            pages=(a, b),
            detail={**outcome.detail, "scope": PARTIAL_SCOPE_LABEL, "partial_run_key": scope.key},
        )
        for a, b in scope.hold_ranges
    ]


_CLEAR_PARTIAL_SQL = sqltext(
    "UPDATE km.documents SET meta = meta - CAST(:k1 AS text) - CAST(:k2 AS text) - CAST(:k3 AS text)"
    " WHERE doc_id = :d AND (meta ? CAST(:k1 AS text) OR meta ? CAST(:k2 AS text) OR meta ? CAST(:k3 AS text))"
)


def _clear_partial_records(conn: Connection, doc_id: uuid.UUID) -> None:
    """A FULL run supersedes every partial run's records and the OI-643 mark: drop all three keys (no-op when absent)."""
    conn.execute(
        _CLEAR_PARTIAL_SQL,
        {
            "d": doc_id,
            "k1": PARTIAL_GATE_META_KEY,
            "k2": PARTIAL_GROUNDING_META_KEY,
            "k3": PARTIAL_OVERWRITE_META_KEY,
        },
    )


_UPSERT_SQL = sqltext(
    "INSERT INTO km.chunk_extractions (chunk_id, doc_id, extractor_version, payload, group_meta)"
    " VALUES (:chunk_id, :doc_id, :ver, CAST(:payload AS jsonb), CAST(:group_meta AS jsonb))"
    " ON CONFLICT (chunk_id) DO UPDATE SET payload = EXCLUDED.payload,"
    " extractor_version = EXCLUDED.extractor_version, group_meta = EXCLUDED.group_meta,"
    " extracted_at = now()"
)

#: OI-88 — doc-level prune of `chunk_extractions` rows whose chunk is GONE or no longer
#: extract-eligible. The predicate is the exact complement of `load_extract_doc`'s chunk
#: filter (kind ∈ ELIGIBLE_KINDS, NOT quoted, extract_eligible, retrievable): whatever the
#: current run would not extract must not keep a staged payload, because `resolve` reads
#: ALL of a doc's rows and would re-mint claims from the excluded chunk, and the citation
#: rollup would blend two runs. The upsert deletes NOTHING, and the two existing cleanups
#: cover only per-chunk `reextract` and the re-chunk teardown — never an extract-only rerun.
#:
#: The `documents` EXISTS clause is a deliberate guard, not decoration: `load_extract_doc`
#: also returns None when the DOC left the eligible status/source_type set, and a
#: quarantined doc's staged extractions are the EVIDENCE of the run that quarantined it,
#: not residue. Doc-level ineligibility must therefore never trigger a prune — only
#: chunk-level ineligibility does.
_PRUNE_STALE_EXTRACTIONS_SQL = sqltext(
    "DELETE FROM km.chunk_extractions ce WHERE ce.doc_id = :d"
    " AND EXISTS (SELECT 1 FROM km.documents d WHERE d.doc_id = ce.doc_id"
    "   AND d.status::text = ANY(:statuses) AND NOT (d.source_type::text = ANY(:bad_types)))"
    " AND NOT EXISTS (SELECT 1 FROM km.chunks c WHERE c.chunk_id = ce.chunk_id"
    "   AND c.kind = ANY(:kinds) AND NOT c.quoted AND c.extract_eligible AND c.retrievable)"
)


def prune_stale_chunk_extractions(conn: Connection, doc_id: uuid.UUID) -> int:
    """Delete this doc's staged extractions for chunks the CURRENT run would exclude.

    Runs inside the extract stage's own commit transaction (the orchestrator's
    one-transaction-per-stage guarantee), on BOTH the normal and the ``prep.skip`` path —
    the all-chunks-became-ineligible case reaches commit only via skip, and that is
    precisely when every stale row survives. Returns the number of rows deleted (0 on a
    fresh ingest, which is every ingest that never re-extracts).
    """
    return conn.execute(
        _PRUNE_STALE_EXTRACTIONS_SQL,
        {
            "d": doc_id,
            "kinds": list(ELIGIBLE_KINDS),
            "statuses": list(ELIGIBLE_DOC_STATUSES),
            "bad_types": list(INELIGIBLE_SOURCE_TYPES),
        },
    ).rowcount


def _log_pruned(n: int, doc_id: uuid.UUID) -> None:
    """A prune is ALWAYS worth a log line: it means an earlier run's eligibility set
    differed from this one's. Silent deletion is the failure mode this project treats
    as always-a-bug (invariant 5 / discoverability), so the count is discoverable in the
    worker journal even though it is not a metric."""
    if n:
        logger.info(
            "extract: pruned %d stale chunk_extractions row(s) for doc %s "
            "(chunks no longer extract-eligible; OI-88)",
            n,
            doc_id,
        )


#: One row per saturation pass — valid AND invalid (m1: both recorded so a per-pass 0.50
#: breach / a truncation storm is visible for Trap-3 alerting even on the quarantine path).
_EXT_PASS_SQL = sqltext(
    "INSERT INTO km.extraction_passes"
    " (run_id, doc_id, pass_no, valid_pass_no, phase, group_size, citation_fail_rate,"
    "  claims_emitted, claims_new, spans_new, invalid_pass, stop_reason,"
    "  json_validity, truncation_failures, budget_overflow, salvaged_chunks)"
    " VALUES (:run_id, :doc_id, :pass_no, :valid_pass_no, :phase, :group_size, :cfr,"
    "  :emitted, :new, :spans, :invalid, :stop,"
    "  :json_validity, :truncation_failures, :budget_overflow, :salvaged_chunks)"
    " ON CONFLICT (run_id, pass_no) DO NOTHING"
)


def _write_saturation_passes(conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep) -> None:
    """Persist every pass record for this run (m1). No-op when the doc was single-passed
    (no run_id) or produced no passes."""
    if prep.run_id is None:
        return
    for pr in prep.pass_records:
        conn.execute(
            _EXT_PASS_SQL,
            {
                "run_id": prep.run_id,
                "doc_id": doc_id,
                "pass_no": pr.pass_no,
                "valid_pass_no": pr.valid_pass_no,
                "phase": str(pr.phase),
                "group_size": pr.group_size,
                "cfr": float(pr.citation_fail_rate),
                "emitted": pr.claims_emitted,
                "new": pr.claims_new,
                "spans": pr.spans_new,  # OI-80 span-granularity novelty (telemetry-only)
                "invalid": pr.invalid_pass,
                "stop": pr.stop_reason,
                "json_validity": pr.json_validity,
                "truncation_failures": pr.truncation_failures,
                "budget_overflow": pr.budget_overflow,
                "salvaged_chunks": pr.salvaged_chunks,
            },
        )


def _write_saturation_alert(conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep) -> None:
    """Terminal-non-convergence alert (OI-29): the loop hit passes_max still unsaturated (or
    exhausted its invalid-pass retries). Set a discoverable ``documents.meta.extract_saturation``
    flag AND file an audit row — never silently accept an unconverged extraction (the whole
    point of the saturation store is to make one-sided recall loss visible)."""
    from km.ingest.quarantine import SYSTEM_ACTOR, _audit

    signal = {
        "run_id": str(prep.run_id) if prep.run_id else None,
        "stop_reason": prep.stop_reason,
        "n_passes": prep.n_passes,
        # Session 108 X.2: an unsaturated alert names the rule it failed to satisfy.
        "stop_signal": prep.stop_signal,
        "stop_epsilon": prep.stop_epsilon,
    }
    conn.execute(
        sqltext(
            "UPDATE km.documents SET meta = meta ||"
            " jsonb_build_object('extract_saturation', CAST(:sig AS jsonb))"
            " WHERE doc_id = :d"
        ),
        {"d": doc_id, "sig": _json_dumps(signal)},
    )
    _audit(conn, SYSTEM_ACTOR, "extract_saturation_unsaturated", {"doc_id": doc_id, **signal})


def _write_known_attributes_marker(conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep) -> None:
    """OI-114: persist WHICH KNOWN_ATTRIBUTES slice this doc's extraction saw. Written
    unconditionally on the non-skip path inside the stage transaction, so
    ``documents.meta.extract_known_attributes`` is a reliable deployed-code probe after a
    worker restart (selector='relevance-v1' + n_evidenced + language split). Informational,
    not a degradation — no audit row."""
    sig = prep.known_attributes_meta or {"selector": "relevance-v1"}
    conn.execute(
        sqltext(
            "UPDATE km.documents SET meta = meta ||"
            " jsonb_build_object('extract_known_attributes', CAST(:sig AS jsonb))"
            " WHERE doc_id = :d"
        ),
        {"d": doc_id, "sig": _json_dumps(sig)},
    )


def _write_sibling_reattribution_marker(
    conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep
) -> None:
    """OI-161: own the ``documents.meta.extract_sibling_reattribution`` lifecycle.

    The per-pass telemetry table has no home for this count — ``km.extraction_passes`` is
    all-scalar-columns (0012/0014/0021) with no jsonb, so persisting it per pass would need a
    new column AND a ``PassRecord`` field. This doc-level marker is the durable, queryable
    record with NO schema change, and it mirrors ``_write_extract_fanout_marker``'s set/remove
    discipline exactly so a stale flag can never lie: SET when the retry recovered claims,
    REMOVED otherwise. Informational, not a degradation — no audit row.

    ``claims`` is pooled over the saturation passes (the same passes the CITATION_FAIL triple
    pools over), so it reads as "grounding failures this doc did not record because the
    cross-attribution retry fired".
    """
    n = int(prep.doc_counters.get("sibling_reattributed", 0) or 0)
    if n:
        signal = {"claims": n, "n_passes": prep.n_passes}
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta ||"
                " jsonb_build_object('extract_sibling_reattribution', CAST(:sig AS jsonb))"
                " WHERE doc_id = :d"
            ),
            {"d": doc_id, "sig": _json_dumps(signal)},
        )
    else:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - 'extract_sibling_reattribution'"
                " WHERE doc_id = :d"
            ),
            {"d": doc_id},
        )


def _write_extract_staging_marker(conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep) -> None:
    """OI-487 W12 (session 108): record WHICH claim-staging revision extracted this document and how
    many out-of-bounds offsets it recovered, in ``documents.meta.extract_staging``.

    Written UNCONDITIONALLY on the non-skip path (like ``_write_known_attributes_marker``), so it is
    also the deployed-code probe after a worker restart: a document extracted by a worker that
    loaded the fix carries ``staging_rev`` = :data:`STAGING_REV`; one extracted before carries no
    key. This is the traceability the controller ruled in place of an ``EXTRACTOR_VERSION`` bump.
    Informational, not a degradation — no audit row."""
    signal = {
        "staging_rev": STAGING_REV,
        "offsets_recovered_oob": int(prep.doc_counters.get("offsets_recovered_oob", 0) or 0),
        "n_passes": prep.n_passes,
    }
    conn.execute(
        sqltext(
            "UPDATE km.documents SET meta = meta ||"
            " jsonb_build_object('extract_staging', CAST(:sig AS jsonb))"
            " WHERE doc_id = :d"
        ),
        {"d": doc_id, "sig": _json_dumps(signal)},
    )


def _write_extract_fanout_marker(conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep) -> None:
    """OI-102: own the ``documents.meta.extract_fanout`` lifecycle, mirroring
    ``_write_extract_gate_signal``'s set/remove discipline so a stale flag can never lie.

    km.jobs's started_at/finished_at (migration 0015) give per-job TIMING but not the fan-out
    WIDTH, so this marker is the queryable, restart-durable proof that the fan-out code path ran
    and at what K per pass — the negative control (all-ones under load) proves the budget closed.
    SET the sampled
    K values when the doc actually fan-out-sampled; REMOVED otherwise (fan-out disabled, or a
    skip/zero-pass run), exactly like the gate flag — never leave a stale flag behind.
    Informational, not a degradation: no audit row."""
    if prep.fanout_samples:
        signal = {
            "k_samples": list(prep.fanout_samples),
            "k_max_seen": prep.fanout_k_max_seen,
            "enabled": True,
        }
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta ||"
                " jsonb_build_object('extract_fanout', CAST(:sig AS jsonb))"
                " WHERE doc_id = :d"
            ),
            {"d": doc_id, "sig": _json_dumps(signal)},
        )
    else:
        conn.execute(
            sqltext("UPDATE km.documents SET meta = meta - 'extract_fanout' WHERE doc_id = :d"),
            {"d": doc_id},
        )


def _write_extract_relation_step_marker(
    conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep
) -> None:
    """D-378: own the ``documents.meta.extract_relation_step`` lifecycle (the extract_fanout set/remove discipline):
    SET the relation step's record when it ran, REMOVED otherwise, so a stale record never outlives a run without the
    step. A failed chunk is counted there (OI-29 discoverability: the step degrades per chunk, never silently)."""
    if prep.relation_step is not None:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta ||"
                " jsonb_build_object('extract_relation_step', CAST(:sig AS jsonb))"
                " WHERE doc_id = :d"
            ),
            {"d": doc_id, "sig": _json_dumps(prep.relation_step)},
        )
    else:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - 'extract_relation_step' WHERE doc_id = :d"
            ),
            {"d": doc_id},
        )


def _write_extract_relation_check_marker(
    conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep
) -> None:
    """OI-1394: own ``documents.meta.extract_relation_check`` (SET when the check ran, REMOVED otherwise). It is the record
    of the LAST run, a partial one included; what every stored relation carries is read from the payloads
    (``relation_check.counts``, `km status`)."""
    key = relation_check_mod.MARKER_KEY
    if prep.relation_check is not None:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta || jsonb_build_object(CAST(:k AS text), CAST(:sig AS jsonb))"
                " WHERE doc_id = :d"
            ),
            {"d": doc_id, "k": key, "sig": _json_dumps(prep.relation_check)},
        )
    else:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - CAST(:k AS text) WHERE doc_id = :d AND meta ? :k"
            ),
            {"d": doc_id, "k": key},
        )


def _write_extract_prompt_marker(conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep) -> None:
    """ADOPT-XP2A (owner R-146-47; DESIGN-ADOPT-XP2A 4.3 / 7.3 (a)): own ``documents.meta.extract_prompt`` with the
    set/remove discipline of :func:`_write_extract_relation_step_marker`: SET ({variant, unit_prompt_sha256,
    unit_schema_name, counters: the 13 pooled ``xp1.*`` keys}) when a prompt variant ran, REMOVED otherwise — a
    document extracted by the base prompts keeps today's meta shape, and a rollback re-extraction clears the record.
    The per-document record of the variant's per-claim drops (OI-29). Ids, shas and counts only."""
    if prep.prompt_marker is not None:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta ||"
                " jsonb_build_object('extract_prompt', CAST(:sig AS jsonb))"
                " WHERE doc_id = :d"
            ),
            {"d": doc_id, "sig": _json_dumps(prep.prompt_marker)},
        )
    else:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - 'extract_prompt'"
                " WHERE doc_id = :d AND meta ? 'extract_prompt'"
            ),
            {"d": doc_id},
        )


def subject_id_dangling_alert(counters: Mapping[str, Any]) -> dict | None:
    """ADOPT-XP2A M7 (DESIGN-ADOPT-XP2A 7.3 (c); RV-ADOPT m5 (a)): the ``claims.subject_id_dangling`` row's detail
    when the pooled prompt-variant claims-pass counters ``counters`` (``prep.prompt_marker["counters"]``) cross ANY arm
    of :data:`SUBJECT_ID_DANGLING_ARMS` — dropped events >= the arm's events AND >= its basis points of (claims kept +
    dropped), compared in integers — else None. Pure; counts only."""
    dangling = int(counters.get("xp1.claims_subject_dangling", 0) or 0)
    kept = int(counters.get("xp1.claims_kept", 0) or 0)
    total = kept + dangling
    if total <= 0:
        return None
    fired = [
        [n, bp]
        for n, bp in SUBJECT_ID_DANGLING_ARMS
        if dangling >= n and dangling * 10_000 >= bp * total
    ]
    if not fired:
        return None
    return {
        "claims_subject_dangling": dangling,
        "claims_kept": kept,
        "rate_bp": (dangling * 10_000) // total,
        "arms_fired": fired,
    }


def entity_id_conflict_alert(
    counters: Mapping[str, Any], relation_step: Mapping[str, Any] | None
) -> dict | None:
    """RV-ADOPT m5 (b): the ``claims.entity_id_conflict`` row's detail when the prompt-variant translation counted at
    least :data:`ENTITY_ID_CONFLICT_MIN_EVENTS` ``entities_duplicate_id`` or ``refs_to_conflicting_id`` events,
    claims passes (``counters``, pooled) and the relation step (its record's ``xp1`` block) summed — else None. Pure;
    counts only."""
    step = (relation_step or {}).get("xp1") or {}
    out: dict[str, int] = {}
    for name in ("entities_duplicate_id", "refs_to_conflicting_id"):
        key = "xp1." + name
        out[f"passes.{name}"] = int(counters.get(key, 0) or 0)
        out[f"relation_step.{name}"] = int(step.get(key, 0) or 0)
    if sum(out.values()) < ENTITY_ID_CONFLICT_MIN_EVENTS:
        return None
    return out


def _write_extract_batch_shrink_marker(
    conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep
) -> None:
    """Session 120 lane SHRINK (TAIL T2-A, per-batch rule R-122-44 / OI-583): own
    ``documents.meta.extract_batch_shrink`` with the set/remove discipline of
    ``_write_extract_fanout_marker``. SET (enabled, theta — retired and recorded for provenance,
    per-pass truncations / planned batches, isolated-chunk count, flagged-chunk count + ids)
    whenever the lever was ON for this run — so EVERY extracted document proves the workers
    loaded the lever, and a document with truncated batches proves the per-batch rule engaged;
    REMOVED otherwise, so a stale record can never lie. Informational: no audit row."""
    if prep.batch_shrink is not None:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta ||"
                " jsonb_build_object('extract_batch_shrink', CAST(:sig AS jsonb))"
                " WHERE doc_id = :d"
            ),
            {"d": doc_id, "sig": _json_dumps(prep.batch_shrink)},
        )
    else:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - 'extract_batch_shrink' WHERE doc_id = :d"
            ),
            {"d": doc_id},
        )


def _write_extract_capture_marker(conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep) -> None:
    """Session 123 plan CITEFAIL ROW 3 (OI-603): own ``documents.meta.extract_capture`` with the
    set/remove discipline of ``_write_extract_batch_shrink_marker``. SET ({schema, path, sha256,
    bytes, n_records by outcome, n_chunks, n_passes, kept_rate, error} — no corpus text) whenever
    the capture lever was ON for this run, including the loud error records
    ("stage_claim_wrapped", "write_failed: ..."); REMOVED otherwise, so a stale record can never
    lie. Informational: no audit row."""
    if prep.claim_capture is not None:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta ||"
                " jsonb_build_object('extract_capture', CAST(:sig AS jsonb))"
                " WHERE doc_id = :d"
            ),
            {"d": doc_id, "sig": _json_dumps(prep.claim_capture)},
        )
    else:
        conn.execute(
            # Branch review N-8: skip the tuple rewrite when there is nothing to remove.
            sqltext(
                "UPDATE km.documents SET meta = meta - 'extract_capture'"
                " WHERE doc_id = :d AND meta ? 'extract_capture'"
            ),
            {"d": doc_id},
        )


def _write_extract_overlap_marker(conn: Connection, doc_id: uuid.UUID, prep: ExtractPrep) -> None:
    """OI-1250 F-A (D-2375): own ``documents.meta.extract_overlap_admit`` with the set/remove discipline of
    ``_write_extract_capture_marker``. SET (the admission's rule, counts, the admitted claim ids — bounded — and a partial
    run's report-only block; ids and counts only) whenever ``[extraction].overlap_admit`` was on for this run, so a
    document extracted by a worker that loaded F-A says so even when nothing was held; REMOVED by a lever-off run of ANY
    scope exactly when no staged stamp of the document remains after this run's upserts (REVIEW-OI1250-FA-code m-2), so
    a stale record never outlives the lever; KEPT while one stands (an untouched chunk of a lever-off partial run; a
    chunk that failed every pass of a whole-document run, its row not rewritten): the marker is how
    ``km claims overlap-admitted`` finds them (overlap_admit._LIST_SQL). A lever-off `km reextract --doc` is a partial
    run over every chunk and removes it. Informational: no audit row (the staged records carry the stamp)."""
    key = overlap_admit_mod.MARKER_KEY
    if prep.overlap_admit is not None:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta || jsonb_build_object(CAST(:k AS text), CAST(:sig AS jsonb))"
                " WHERE doc_id = :d"
            ),
            {"d": doc_id, "k": key, "sig": _json_dumps(prep.overlap_admit)},
        )
    else:
        conn.execute(
            sqltext(
                "UPDATE km.documents SET meta = meta - CAST(:k AS text) WHERE doc_id = :d AND meta ? :k"
                # REVIEW m-2: a row this run did not rewrite (a chunk that failed every pass) may still carry a stamp;
                # the marker is how `km claims overlap-admitted` finds it, so it stays while any stamp stands
                " AND NOT EXISTS (SELECT 1 FROM km.chunk_extractions ce WHERE ce.doc_id = :d"
                " AND jsonb_path_exists(ce.payload, '$.claims[*].overlap_admit'))"
            ),
            {"d": doc_id, "k": key},
        )


def journal_inputs_digest(doc: ExtractDoc, cfg: object) -> str:
    """OI-1323 (b2): what a replayed answer must not outlive — the chunk ids + text sha256, the effective extraction
    levers and every alias's STATED model record (``km models state``, R-147-264: a re-serve on the same alias
    changes the answer behind an identical body). The prompt itself is in every request body (the journal key)."""
    from km.common.config import MODEL_NAMES
    from km.common.llm import stated_serve_identity

    return _call_journal.digest(
        {
            "doc_sha256": doc.sha256,
            "chunks": [
                [str(c.chunk_id), hashlib.sha256(c.text.encode("utf-8")).hexdigest()]
                for c in doc.chunks
            ],
            "ext": _ext_cfg(cfg),
            "stated": {
                a: _call_journal.stated_projection(stated_serve_identity(a, config=cfg))
                for a in sorted(MODEL_NAMES)
            },
        }
    )


def freeze_journal_inputs(doc: ExtractDoc, ctx: Any) -> ExtractDoc:
    """OI-1323 (b2): the store-derived prompt inputs (``known_attributes``, their meta, ``known_concepts``) FROZEN at
    the run's first claim. No journal (lever off, a personal job, a non-job client): the document unchanged. The first
    claim records its own values; a resumed claim whose :func:`journal_inputs_digest` matches loads the first claim's
    values; ANY mismatch discards the journal (km.common.call_journal.CallJournal.freeze). The values travel as ONE
    JSON text (jsonb would reorder their keys), and the first claim uses the round-tripped copy too, so both claims
    render the same bytes. ``stored_claims`` / ``stored_by_chunk`` stay live reads: they are store state for the
    admission after the passes (extract.py's overlap admission), never a request input."""
    journal = getattr(getattr(ctx, "llm", None), "journal", None)
    if not isinstance(journal, _call_journal.CallJournal):
        return doc
    try:
        return _freeze_journal_inputs(doc, ctx, journal)
    except Exception as exc:  # noqa: BLE001 — an optimisation must never fail (or charge) the job
        logger.warning(
            "extract: call-journal freeze failed (%s); this claim runs fresh", type(exc).__name__
        )
        journal.discard()
        return doc


def _freeze_journal_inputs(
    doc: ExtractDoc, ctx: Any, journal: _call_journal.CallJournal
) -> ExtractDoc:
    values = json.dumps(
        {
            "known_attributes": doc.known_attributes,
            "known_attributes_meta": doc.known_attributes_meta,
            "known_concepts": doc.known_concepts,
        },
        ensure_ascii=False,
        default=str,
    )
    snapshot_now = {
        "values": values,
        "values_sha256": hashlib.sha256(values.encode("utf-8")).hexdigest(),
    }
    snap = journal.freeze(journal_inputs_digest(doc, ctx.config), snapshot_now)
    text_ = snap.get("values")
    if not isinstance(text_, str) or hashlib.sha256(text_.encode("utf-8")).hexdigest() != snap.get(
        "values_sha256"
    ):
        journal.discard()  # an unreadable snapshot is no snapshot: every call fresh
        journal.freeze(journal_inputs_digest(doc, ctx.config), snapshot_now)
        text_ = values
    frozen = json.loads(text_)
    return replace(
        doc,
        known_attributes=list(frozen.get("known_attributes") or []),
        known_attributes_meta=dict(frozen.get("known_attributes_meta") or {}),
        known_concepts=frozen.get("known_concepts"),
    )


@register("extract")
class ExtractHandler:
    """Two-phase `extract` stage handler (Wave 4 Task 6)."""

    def session_metrics(self, conn: Connection, job: Job, prep: ExtractPrep) -> list:
        """OI-605: this stage's ingestion-session metrics (run_job writes them in the stage txn)."""
        from km.orchestrator import session_metrics as _sm

        return _sm.extract_metrics(prep)

    def prepare(self, job: Job, ctx: StageContext) -> ExtractPrep:
        from km.common.db import get_engine

        with get_engine().connect() as conn:
            doc = load_extract_doc(conn, job, ctx.config)
        if doc is None:
            return ExtractPrep(skip=True)
        # OI-1323 (b2): a journaled claim extracts with the inputs FROZEN at the run's first claim (a resume after a
        # transient failure sees the registry as the first claim did, so its byte-identical asks replay).
        doc = freeze_journal_inputs(doc, ctx)
        canon_txt, _ = canon_paths(ctx.derived_dir, doc.sha256)
        canon_text = read_canon_file(canon_txt)
        # OI-102 cut-over: no budget is built here any more. Admission moved to the
        # km-dispatch proxy (design Rev 4 §0a), which deleted the sampler connection this
        # method used to open between the read above and the model loop, the EndpointBudget
        # declare/decide transaction, and the fenced heartbeat wrapper — the per-job client's
        # abort_inflight on _FenceLost (task 8) is what stops a dispossessed worker's
        # in-flight generations now.
        # Session 143 lane s143-d3rec (DESIGN r1 §5): while a support recorder lever is on and the document is in its
        # sample, the staging loop notes each judged claim; the rows ride this stage's commit (run_job). Lever off:
        # the wrapper yields None and `decide_records` stays None.
        with _decide_hooks.collecting(
            ctx.config.toml, ("support",), store_id=job.store_id, doc_sha256=doc.sha256
        ) as recorder:
            prep = prepare_extract(doc, canon_text, ctx, job)
        prep.decide_records = _decide_hooks.finish(recorder)
        return prep

    def commit(
        self, conn: Connection, job: Job, ctx: StageContext, prep: ExtractPrep
    ) -> StageResult:
        # Re-extraction relink map (T10-DA-1): reextract NULLed the captured inbound
        # superseded_by pointers in ITS txn (B4); the map rides extract→resolve so
        # apply_relinks can restore them. On any path that ends the chain here, the
        # victims can never reappear — run apply_relinks NOW so its not-reappeared
        # branch files the orphan audit + supersession review items instead of the
        # human-confirmed relationship silently vanishing.
        relink: dict = (job.payload or {}).get("relink") or {}
        # OI-624 ROW 4: a region_accept-tagged run judges and writes only for its accepted range. Parsed FIRST so a
        # malformed tag raises before any write (never a silent fall-back to document scope).
        region_scope = region_accept_scope(job.payload)

        if prep.skip:
            # OI-88: the skip path is reached when EVERY chunk lost eligibility — the
            # worst stale-payload case, since nothing else in this run touches the
            # table. The prune's own documents-guard keeps a quarantined doc's staged
            # rows (see _PRUNE_STALE_EXTRACTIONS_SQL); a doc-less job has nothing to
            # prune.
            if job.doc_id is not None:
                _log_pruned(prune_stale_chunk_extractions(conn, job.doc_id), job.doc_id)
            self._strand_relinks(conn, relink)
            return StageResult()  # ineligible / zero-chunk doc — claim pipeline ends

        # `km.jobs.doc_id` is nullable (the doc-less stages use it), but an extract job that
        # got past `prep.skip` HAS a doc: prepare() loads `km.documents WHERE doc_id = :d`,
        # which matches nothing for NULL, and returns skip=True. Assert it once so every write
        # below is statically known to take a non-null doc_id, and so an inversion fails
        # loudly + attributably here instead of writing markers/quarantine against a NULL doc.
        if job.doc_id is None:
            raise ValueError(f"extract commit: job {job.job_id} has no doc_id but did not skip")

        ext = _ext_cfg(ctx.config)
        # OI-88: prune BEFORE the upsert, in this same transaction. Ordering is not
        # load-bearing (the prune's predicate can never match a chunk this run just
        # extracted — that chunk is eligible by construction), but doing it first keeps
        # "the table now reflects exactly this run's eligible set" true at every point
        # after this line.
        _log_pruned(prune_stale_chunk_extractions(conn, job.doc_id), job.doc_id)
        # Converged per-chunk payload + per-chunk group_meta (M6: per-chunk valid-pass set →
        # effective-N, the singleton denominator resolve uses). run-level fields (run_id,
        # n_passes, stop_reason) ride each chunk's meta so a single-chunk read is self-describing.
        for chunk_id, payload in prep.payloads.items():
            vp = prep.per_chunk_valid_passes.get(str(chunk_id), [])
            group_meta = {
                "run_id": str(prep.run_id) if prep.run_id else None,
                "n_passes": prep.n_passes,
                "stop_reason": prep.stop_reason,
                # Session 108 X.2 (r1 fold F3): the stop RULE, on EVERY chunk of EVERY extracted
                # document, in this stage transaction — documents.meta.extract_saturation is
                # written only on the unsaturated path, so it cannot name the rule of a document
                # that converged. Additive jsonb keys: no migration, no fingerprint.
                "stop_signal": prep.stop_signal,
                "stop_epsilon": prep.stop_epsilon,
                "valid_passes": vp,
                "effective_n": len(vp),
                # OI-102: which engine the dispatcher routed each batch to. jsonb keys are
                # strings, so the batch index is stringified here rather than at read time.
                # {} on a dark run — absence means "no dispatcher told us", never "one engine".
                "endpoints": {str(i): e for i, e in sorted(prep.batch_endpoints.items())},
            }
            conn.execute(
                _UPSERT_SQL,
                {
                    "chunk_id": chunk_id,
                    "doc_id": job.doc_id,
                    "ver": payload["extractor_version"],
                    "payload": _json_dumps(payload),
                    "group_meta": _json_dumps(group_meta),
                },
            )

        # m1: write the extraction_passes rows (valid AND invalid) BEFORE the gate decision so
        # a truncation storm / a per-pass 0.50 breach is durably recorded even when the doc is
        # about to quarantine (Trap-3 alerting). Same for the non-convergence alert (OI-29).
        _write_saturation_passes(conn, job.doc_id, prep)
        if prep.saturation_alert:
            _write_saturation_alert(conn, job.doc_id, prep)
        # OI-114: record the KNOWN_ATTRIBUTES selection slice (deployed-code probe).
        _write_known_attributes_marker(conn, job.doc_id, prep)
        # OI-102: record the within-doc fan-out WIDTH (deployed-code probe; km.jobs's 0015
        # started_at/finished_at give timing but not K, so this is the proof of width).
        _write_extract_fanout_marker(conn, job.doc_id, prep)
        _write_extract_relation_step_marker(conn, job.doc_id, prep)
        # D-383 m4 (OI-29): a chunk the relation step stored nothing for is an alertable ledger event, in THIS
        # transaction (true only if the extraction commits)
        if prep.relation_step and prep.relation_step.get("failed_chunks"):
            record_degradation(
                RELATION_STEP_FAILED_CLASS,
                conn=conn,
                subject_type="document",
                subject_id=job.doc_id,
                detail={
                    "failed_chunks": len(prep.relation_step["failed_chunks"]),
                    "prompt": prep.relation_step.get("prompt"),
                },
            )
        # OI-1394: the check's record, and a WARN row when a relation got no answer (under "hold" it is then missing
        # from km.relations: never silently)
        _write_extract_relation_check_marker(conn, job.doc_id, prep)
        if prep.relation_check and prep.relation_check["unread"]:
            record_degradation(
                relation_check_mod.UNREAD_CLASS,
                conn=conn,
                subject_type="document",
                subject_id=job.doc_id,
                detail={k: prep.relation_check[k] for k in ("mode", "asked", "unread")},
            )
        # ADOPT-XP2A (R-146-47; DESIGN-ADOPT-XP2A 4.3 / 7.3): the prompt-variant record (set, or removed under the base
        # prompts) and M7's WARN row for a document with many dangling-subject drops, in THIS transaction (true only if
        # the extraction commits)
        _write_extract_prompt_marker(conn, job.doc_id, prep)
        if prep.prompt_marker is not None:
            pooled = prep.prompt_marker.get("counters") or {}
            for cls, alert in (
                (SUBJECT_ID_DANGLING_CLASS, subject_id_dangling_alert(pooled)),
                (ENTITY_ID_CONFLICT_CLASS, entity_id_conflict_alert(pooled, prep.relation_step)),
            ):
                if alert is not None:
                    record_degradation(
                        cls,
                        conn=conn,
                        subject_type="document",
                        subject_id=job.doc_id,
                        detail={"variant": prep.prompt_marker.get("variant"), **alert},
                    )
        # Session 120 lane SHRINK (TAIL T2-A): the dense batch shrink record (lever-loaded probe).
        _write_extract_batch_shrink_marker(conn, job.doc_id, prep)
        # Session 123 CITEFAIL ROW 3: the claim capture's file + sha (lever-loaded probe).
        _write_extract_capture_marker(conn, job.doc_id, prep)
        # OI-1250 F-A: the overlap admission's record (lever-loaded probe; set/remove).
        _write_extract_overlap_marker(conn, job.doc_id, prep)
        # OI-487 W12: the claim-staging revision + out-of-bounds recoveries (deployed-code probe).
        _write_extract_staging_marker(conn, job.doc_id, prep)
        # OI-161: record how many claims the sibling-chunk grounding retry recovered (the
        # count km.extraction_passes has no column for). Written BEFORE the gate decision, so
        # a quarantined doc still carries the evidence.
        _write_sibling_reattribution_marker(conn, job.doc_id, prep)
        # W1-7 / OI-1132: one info ledger row per run whose Farsi safe form recovered a fact (this transaction)
        _record_boundary_recoveries(conn, job.doc_id, prep)
        # Session 27: ONE extract.scope_vote audit row per doc when the vote/canonicalizer
        # step ran (design §2). None (flags off) writes nothing — the dark default.
        if prep.scope_vote_stats is not None:
            from km.ingest.quarantine import SYSTEM_ACTOR, _audit

            _audit(
                conn,
                SYSTEM_ACTOR,
                "extract.scope_vote",
                {"doc_id": str(job.doc_id), **prep.scope_vote_stats},
            )

        # Gate C on the saturation run: EXTRACT_JSON fires on the CONVERGED json validity (OI-981:
        # json_validity_recovered, the judged chunks with a payload from any valid pass) or on
        # min(median per-pass, converged) under the hard floor (D-570), and CITATION_FAIL on the
        # POOLED rate (prep.doc_counters); the split reads the same counters. R-122-13 (plan citefail R1): the per-pass MAX against the D-4
        # 0.50 hard ceiling is RETIRED — CITATION_FAIL is always soft, at any rate.
        outcomes = gate_c(prep.doc_counters, ext)
        hard, soft = split_gate_outcomes(outcomes, prep.doc_counters, ext)
        # OI-643 / R-131-7: an untagged run that did not cover every eligible chunk is scoped to its own pages.
        partial = None if region_scope is not None else partial_run_scope(conn, job.doc_id, job)
        if partial is not None:
            _write_partial_gate_signal(conn, job.doc_id, partial, soft, hard)
            _write_partial_grounding(conn, job.doc_id, partial, prep)
            _write_partial_truncated_regions(conn, job.doc_id, partial, soft, hard, prep)
        elif region_scope is None:
            # D-11: unconditional — set on a soft outcome (even when hard co-fires and
            # wins below, so the flag survives a later force-accept), cleared otherwise.
            _write_extract_gate_signal(conn, job.doc_id, soft)
            # R-122-13 (plan citefail R2): the report-only ungrounded-share record, beside the gate
            # signal and BEFORE the hard branch, so every gate-evaluated run leaves one.
            _write_extract_grounding(conn, job.doc_id, prep)
            # Track 1: same set/remove discipline for the residual-truncation regions — written
            # whenever a chunk was lost and no hard outcome won (OI-980), cleared on every other run.
            _write_truncated_regions(conn, job.doc_id, soft, hard, prep)
            # OI-643: a full run supersedes every partial run's records and the "from a partial run" mark.
            _clear_partial_records(conn, job.doc_id)
        else:
            # OI-624 ROW 4: the tagged twins — per-accept maps + a distinct audit action, and truncation rows
            # bounded to [a,b]; the full run's extract_gate / extract_grounding / outside rows are never touched.
            _write_region_gate_signal(conn, job.doc_id, region_scope, soft)
            _write_region_grounding(conn, job.doc_id, region_scope, prep)
            _write_region_truncated_regions(conn, job.doc_id, region_scope, soft, hard, prep)
        # OI-980: a lost chunk is never silent — ONE ledger row per commit that lost any, whatever Gate C read (the
        # regions above cover the paged ones; a NULL-page chunk has only this row). Not on a hard outcome: the
        # quarantine is that document's record. In THIS transaction (true only if the extraction commits); unthrottled
        # (one row per extract commit, expected near zero), so the ledger count is the occurrence count.
        if prep.lost_chunks and not hard:
            record_degradation(
                EXTRACT_CHUNK_LOST_CLASS,
                conn=conn,
                throttle=False,
                subject_type="document",
                subject_id=job.doc_id,
                detail={
                    "lost_chunks": len(prep.lost_chunks),
                    "seqs": [c["seq"] for c in prep.lost_chunks],
                    "null_page": sum(1 for c in prep.lost_chunks if c["page"] is None),
                    "json_validity": round(float(prep.doc_counters.get("json_validity", 1.0)), 4),
                    # OI-981 (review finding 3): the converged value Gate C's soft band judged, beside the median.
                    "judged_validity": round(_gate_json_validity(prep.doc_counters), 4),
                    "gate_fired": any(o.code == "EXTRACT_JSON" for o in soft),
                },
            )
        if hard:
            for outcome in hard:
                if partial is not None:
                    scoped = _partial_hard_outcomes(outcome, partial)
                elif region_scope is not None:
                    scoped = [_region_hard_outcome(outcome, region_scope)]
                else:
                    scoped = [outcome]
                for o in scoped:
                    apply_quarantine(conn, job.doc_id, o)
            self._strand_relinks(conn, relink)
            return StageResult(reason_code=hard[-1].code)

        if not prep.payloads:
            # zero staged chunks (all batches failed but validity gate did not fire —
            # only possible on an empty doc, already handled) → do not enqueue resolve.
            # NOT reached by a 100 %-ungrounded document (R-122-25): prepare_extract gives every
            # chunk that was JSON-valid in any pass a payload row, so such a document stages rows
            # with `claims: []`, keeps its soft CITATION_FAIL flag, and still enqueues resolve.
            self._strand_relinks(conn, relink)
            return StageResult()

        next_payload: dict = {}
        if prep.only_chunks:
            next_payload["only_chunks"] = [str(c) for c in prep.only_chunks]
        if relink:
            next_payload["relink"] = relink
        # Thread the run_id + run-level N to resolve so it keys claim_sightings on this run and
        # sizes the singleton test without re-reading extraction_passes. Only SCALARS ride the
        # payload — per-chunk effective-N lives in chunk_extractions.group_meta (resolve reads
        # it there per chunk), keeping the job payload well under the jobs_dedupe btree tuple
        # cap (the large-array-in-payload gotcha).
        if prep.run_id is not None:
            next_payload["run_id"] = str(prep.run_id)
            next_payload["n_passes"] = prep.n_passes
        return StageResult(
            # a SOFT-only run still surfaces its code (D-1) — the job completes
            # 'done' AND resolve runs; reason_code is telemetry, not a verdict.
            reason_code=soft[-1].code if soft else None,
            next_jobs=[NextJob("resolve", doc_id=job.doc_id, payload=next_payload)],
        )

    @staticmethod
    def _strand_relinks(conn: Connection, relink: dict) -> None:
        """Chain ends before resolve: file orphans for every captured pointer (T10-DA-1)."""
        if not relink:
            return
        from km.claims.reextract import apply_relinks

        apply_relinks(conn, relink)


@overload
def _scrub_payload(obj: dict) -> dict: ...


@overload
def _scrub_payload(obj: object) -> object: ...


def _scrub_payload(obj):
    """Make `obj` safe for PostgreSQL's jsonb parser without changing its meaning.

    The overloads state the shape contract the callers rely on: the mapping branch is
    structure-preserving, so a dict in is ALWAYS a dict out (only leaf strings/floats are
    rewritten) — everything else is `object` in, `object` out.

    Two hazard classes, both observed live (OI-135 / GOST-56066, 3 identical DataError
    attempts 2026-07-24): C0 control chars in strings (PG text/jsonb reject NUL outright)
    and non-finite floats (json.dumps' default allow_nan=True emits `-Infinity`, which
    jsonb rejects — the model normalized the legitimate source value "-∞ дБ" to it).
    Non-finite → None routes the claim to the semantic-advisory path (values_conflict
    returns None on a missing mag), which is the honest verdict for an unrepresentable
    magnitude. Everything else is returned unchanged.

    The control map is THE SAME one canon went through (``km.ingest.typography``,
    0x00–0x08 ∪ 0x0E–0x1B → U+0020, 1-for-1 so character offsets are preserved), so a
    model-emitted control char in a quote canonicalizes exactly the way the canon text
    did — a claim whose ONLY defect was a stray control char stays groundable instead of
    being dropped. Imported, not copied: a second hand-written copy could silently drift.
    Language policy is untouched — this changes only characters PostgreSQL cannot store
    and floats JSON cannot represent, never which characters are legal source text.
    """
    if isinstance(obj, str):
        return obj.translate(_C0_TO_SPACE)
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, dict):
        return {
            (k.translate(_C0_TO_SPACE) if isinstance(k, str) else k): _scrub_payload(v)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_scrub_payload(v) for v in obj]
    return obj


def _json_dumps(payload: dict) -> str:
    # allow_nan=False is the backstop: if a non-finite ever escapes _scrub_payload, fail
    # HERE with ValueError (attributable, this stage) — never ship `-Infinity` to PG.
    return json.dumps(_scrub_payload(payload), ensure_ascii=False, default=str, allow_nan=False)
