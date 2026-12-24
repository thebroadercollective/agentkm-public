#!/usr/bin/env python3
"""OI-390 item (3): the audit of EVERY other model-plane driver.

The owner rule is "never leave GPU capacity idle behind a serial loop": a driver that can be
concurrent is concurrent by default, bounded by the dispatcher. Item (3) asks for the same audit
over every driver that is not the campaign — each either fans out to the cap or states why it
must not.

**The population is the UNION of three enumerations, and that is the load-bearing part.** An
import grep over ``km.common.llm`` finds 72 files and misses every driver that reaches the gateway
through its own ``httpx`` client — including the E6 validator arms, which are exactly the drivers
the audit is about. Round-1 MAJOR-3 caught that: an audit whose enumeration cannot see the
validator arms would assert completeness falsely, and a pin test written against it would ratify
the gap forever. So:

1. ``km\\.common\\.llm``                                          — the client's importers;
2. ``km\\.dispatch\\.client`` / ``/acquire``                      — the admission plane's;
3. ``chat/completions`` / ``/v1/embeddings`` / ``/embeddings`` /
   ``KM_LLM_BASE_URL`` / ``/v1/models``                          — raw gateway routes and URLs.

``CLASSIFICATION`` below is the AUDIT: one row per file in that union, hand-assigned, with the
reason. ``tests/unit/test_model_plane_driver_audit_pin.py`` asserts set equality between the live
union and this table, so a NEW driver arriving by ANY of the three routes reddens the gate until
somebody classifies it.

Classes:

* ``W`` — a pipeline stage run by ``km-workers@``; concurrency is the stage's fan-out plus the
  dispatcher's admission. The row names the primitive.
* ``F`` — a driver outside the workers that fans out to the per-engine cap.
* ``S`` — a driver that submits one request at a time, WITH the reason it must (a probe, a latency
  measurement whose reading depends on serialisation, a one-shot). A row here without a reason is
  a finding to file, not a posture.
* ``N`` — not a driver: the client, the dispatcher, the primitives, the stubs, or an import for
  types and constants only.

Every ``<file>.py:LINE`` cite inside a reason is validated against the tree by ``cite_problems``
(OI-550, R-118-20): each carries a ``CITE_ANCHORS`` fragment that must sit within two lines of it.

Usage:  python eval/tools/oi390_driver_audit.py [--json OUT] [--md OUT]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ROOTS = ("src", "eval/tools", "scripts")

#: WHAT THE ENUMERATION DOES NOT SEE, stated rather than left to be discovered (work review
#: MAJOR-2). The population is `*.py` under the three roots above, so it excludes:
#:   * ``tests/`` — test doubles and fixtures, not drivers;
#:   * ``eval/reports/**/*.py`` and ``docs/progress/**/*.py`` — frozen run roots and history;
#:   * every ``*.sh`` — including ``scripts/w8-2/s91-adjudication-ab.sh`` and this lane's own
#:     ``scripts/w8-3-laneA/t15_preflight.sh``, both of which match the route pattern in their
#:     text. A shell wrapper drives a PYTHON driver that the population does see, so the
#:     classification of the work is not lost; the wrapper's own fan-out shape (s91 sharded into
#:     four processes) is recorded in OI-390's history, not here.
EXCLUSIONS = (
    "tests/",
    "eval/reports/**/*.py",
    "docs/progress/**/*.py",
    "*.sh (shell wrappers; the python driver they call IS in the population)",
)

#: Files classified ``S`` that lane A FILES as findings rather than justifies: a serial driver
#: whose serialisation is not the measurement. Each must carry ``FILED`` in its reason, and the
#: pin test enforces that.
FINDINGS = (
    "eval/tools/dev_adjudicate.py",
    "src/km/evalx/adapters_live_claims.py",
)

#: The three enumerations, verbatim, so the committed command and this module cannot drift.
PATTERNS = (
    r"km\.common\.llm",
    r"km\.dispatch\.client|/acquire",
    r"chat/completions|/v1/embeddings|/embeddings|KM_LLM_BASE_URL|/v1/models",
)


def union(repo: Path = REPO) -> set[str]:
    """The three greps, unioned. Paths are repo-relative and POSIX."""
    out: set[str] = set()
    for pattern in PATTERNS:
        proc = subprocess.run(
            ["grep", "-rlE", pattern, *ROOTS, "--include=*.py"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        out.update(line.strip() for line in proc.stdout.splitlines() if line.strip())
    return out


W, F, S, N = "W", "F", "S", "N"

#: path -> (class, why). THE AUDIT.
CLASSIFICATION: dict[str, tuple[str, str]] = {
    # ---------------------------------------------------------------- the plane itself (N)
    "src/km/common/llm.py": (N, "the gateway client every driver calls through; not a driver"),
    "src/km/common/config.py": (N, "config loading; names the base URL, calls nothing"),
    "src/km/decide/drainer.py": (
        F,
        "session 143 lane s143-d3rec (R-143-11 / R-143-14): the d3 RECORD-ONLY drainer. Its calls go through "
        "LLMClient.decide_or_fallback() on a ThreadPoolExecutor of width = min([decide.record].width, "
        "km.common.llm.decide_width(...).k) — the engine's cap from the running dispatcher and this checkout's "
        "configuration — and the width is logged at start (Drainer.run). Every request self-admits at km-dispatch "
        "under the decide capability",
    ),
    "src/km/decide/sites.py": (
        N,
        "session 143 lane s143-d3rec: the recorders' levers and question objects (decide_yesno / decide_choice "
        "builders); PURE — no request; it joined the union through those names",
    ),
    "src/km/common/serving.py": (N, "reads /v1/models for the serve-identity door; one read"),
    "src/km/common/embed_pin.py": (
        N,
        "session 112 lane EP (OI-519): the embed-pin document helpers (identity compare, C2b-miss "
        "classification, archive, atomic write); PURE (no network) — it joined the union through "
        "the text `/v1/models` in its docstring",
    ),
    "src/km/common/logsafe.py": (
        N,
        "session 147 lane s147-priv2 (OI-1196): log-text shaping helpers (exc_trace / exc_shape / "
        "value_shape / text_shape / detach); PURE (no network) — it joined the union through the text "
        "`km.common.llm` in its docstring",
    ),
    "src/km/common/prompts.py": (N, "per-served-model prompt resolution; no plane call"),
    "src/km/common/reasoning.py": (
        N,
        "session 143 OI-799: the per-model reasoning profile table and its body renderer; PURE (no network) — it "
        "joined the union through the text `km.common.llm` in its docstring",
    ),
    "src/km/common/rerank_profiles.py": (
        N,
        "session 111 lane rr: the code-closed reranker profile registry + per-root km.toml settings; "
        "PURE (no network) — it joined the union through the text `km.common.llm` in its docstring",
    ),
    "src/km/common/degradations/retrieval.py": (
        N,
        "retrieval-plane ledger producers; joined the union through the text `km.common.llm` in "
        "rerank_identity_warning's docstring (session 111 lane rr) — makes no call",
    ),
    "src/km/api/app.py": (
        N,
        "km-api app + NETWORK-FREE boot checks; session 111 lane rr's _rerank_boot_check imports "
        "km.common.llm only to warm the rerank TOKENIZERS from disk — no plane call; the /ask and "
        "probe routes it mounts are classified in their own modules",
    ),
    "src/km/ingest/ocr_hybrid.py": (
        N,
        "OI-438: the `auto` presence door. Two read-only GETs per OCR JOB (km-dispatch /status, "
        "then serving's gateway->engine identity read) and no inference call at all — the "
        "serving.py row's reasoning, one layer up. The transcription itself is ocr.py's W row",
    ),
    "src/km/common/gateway_ledger.py": (N, "records requests; does not make them"),
    "src/km/common/fanout.py": (N, "the in-document bounded map primitive"),
    "src/km/common/bounded_run.py": (N, "the OI-390 fan-out primitive itself (W8-3 lane A)"),
    "src/km/claims/fact_match.py": (
        N,
        "W1 matcher library (OI-487, session 108 lane M): makes no call of its own — its "
        "GatewayEmbedder embeds through an INJECTED LLMClient (62 labels per request, "
        "dispatcher-exempt embeds) for whichever driver constructs it, and that driver is "
        "classified; it joined the union through the text `km.common.llm` in its docstring",
    ),
    "src/km/claims/resighting.py": (
        N,
        "semantic re-sighting key (OI-487, session 109 lane R R.2): a pure key over fact_match; its "
        "make_embedder / t0 seam build a fact_match.GatewayEmbedder (prefetch = ONE batched pass, 62 labels "
        "per request, dispatcher-exempt embeds) only when policy X's band is pinned — never before M4; the "
        "drivers that call it (resolve, lane T0's sighting_precision) are classified",
    ),
    "src/km/dispatch/client.py": (N, "the /acquire client — the admission plane, not a driver"),
    "src/km/dispatch/server.py": (N, "km-dispatch itself: it ADMITS and forwards"),
    "src/km/dispatch/policy.py": (
        N,
        "km-dispatch's PURE scheduler (no I/O); it joined the union through the text `/acquire` in its "
        "waiters() docstring (plan OUTAGE Row 3 (f), lane OUT-B)",
    ),
    "src/km/dispatch/episodes.py": (
        N,
        "km-dispatch's PURE outage tracker (plan OUTAGE Row 3 (a)/(b)/(e), lane OUT-B; injected clock, no I/O, "
        "no model call); it joined the union through the text `/acquire` in its docstrings",
    ),
    "src/km/dispatch/route_watch.py": (
        N,
        "km-dispatch's PURE route-transient / route_failing tracker (OI-1323 (c), lane s147-oi1323; injected clock, "
        "no I/O, no model call); it joined the union through the text of its docstrings",
    ),
    "src/km/common/call_journal.py": (
        N,
        "the per-job call journal (OI-1323 (b)): stores and replays RAW answers of calls the client makes; it makes "
        "none itself",
    ),
    "src/km/common/transient_retry.py": (
        N,
        "the job-bound retry ladder's PURE configuration (OI-1323 (a)); no I/O, no model call",
    ),
    "src/km/dispatch/status.py": (
        N,
        "km-dispatch's status reader/renderer for `km status`: its one outbound call is a GET of "
        "km-dispatch's own `/status` (the admission plane, not the gateway). It joined the union "
        "only through the route grep's `/v1/models` matching TEXT — the DISPATCH_ENGINE_UNIDENTIFIED "
        "docstring and a rendered detail string (OI-244 residual i, session 106) — no plane call",
    ),
    "scripts/session-50/smoke_stub.py": (N, "a STUB that serves requests; it makes none"),
    "scripts/session-50/stub_proxy.py": (N, "a STUB OpenAI-compatible proxy"),
    "scripts/fa/gold/probe_repeat.py": (
        N,
        "the FA-GOLD zero-cost staging probe (session 141b): it names km.common.llm only in its call-monitor and "
        "socket-guard lists, to PROVE staging makes no plane call; it makes none",
    ),
    # ---------------------------------------------------------------- worker stages (W)
    "src/km/ingest/embed.py": (W, "embed stage; run_fanout at CAPTION_FANOUT_K/batch width"),
    "src/km/ingest/chunk.py": (
        N,
        "chunk stage; no plane call — joined the union through the text `km.common.llm` in the "
        "[chunk].cap_tokenizer docstring (session 111 lane rrt); tokenizers are read from disk",
    ),
    "src/km/ingest/ocr.py": (W, "ocr stage; per-page calls admitted per request by the dispatcher"),
    "src/km/claims/extract.py": (W, "extract stage; run_fanout at k=16 across the extract engines"),
    "src/km/claims/unit_extract.py": (
        W,
        "D-378 unit-indexed mode's relation step, called by the extract stage's prepare after the claim passes; "
        "run_fanout at the stage's k (16); dark ([extraction.unit_indexed] enabled = false)",
    ),
    "src/km/claims/resolve.py": (W, "resolve stage; per-decision disambiguator calls"),
    "src/km/claims/contradict.py": (W, "contradict stage; per-pair calls"),
    "src/km/graph/properties/mapper.py": (
        W,
        "resolve stage, the property mapper (K3 lane L4; dark): run_fanout at the dispatcher's cap, batches of wordings; "
        "the same call under `km graph properties map`",
    ),
    "src/km/graph/conflicts/verify.py": (
        W,
        "contradict stage, the conflict verifier (K3 lane L5; dark): run_fanout at the dispatcher's cap",
    ),
    "src/km/graph/link/commands.py": (
        F,
        "`km adjudicate link run` (K3 lane L3a): hands its client to km.graph.link.run.link_store, whose decision calls go out "
        "by km.graph.link.decide.ask, run_fanout at the engines' own cap (bounded_run.default_width), as the link stage's do",
    ),
    "src/km/graph/link/decide.py": (
        W,
        "link stage, the decisions themselves: ask() and the swapped re-checks go out by run_fanout at the engines' own cap "
        "(bounded_run.default_width); it joined the union with the import of thinking_kwargs (s147-linkperf)",
    ),
    "eval/tools/linkperf/cli.py": (
        F,
        "the link stage's load and replay tool (R-147-294, R-147-341): builds the client for linkperf.replay; its arms run at the "
        "stated widths",
    ),
    "eval/tools/linkperf/replay.py": (
        F,
        "linkperf's replay of saved link requests at a stated number in flight; the looks of ONE request go one after the "
        "other because that is what is measured",
    ),
    "src/km/claims/semantic_producer.py": (W, "INERT producer (OI-113); dark, no calls today"),
    "src/km/claims/relation_check.py": (
        W,
        "OI-1394, the check of the stored relations, called by the extract stage after the relation step; run_fanout at "
        "the stage's k (EXTRACT_FANOUT_K), one call a passage; off while [extraction].relation_check is absent",
    ),
    "src/km/claims/support_judge.py": (
        W,
        "OI-603 residual judge, called by the extract stage's pre-staging pass; run_fanout at the stage's k (16); "
        "dark (support_judge off, CARD_PASSED False)",
    ),
    "src/km/orchestrator/core.py": (W, "the worker loop; run_fanout is the stages' primitive"),
    "src/km/orchestrator/stop.py": (
        N,
        "plan OUTAGE Row 4's worker-stop registry (holding / in-flight counts, the SIGTERM decider): "
        "no model call; it joined the union only through the `/acquire` grep matching its docstring",
    ),
    "src/km/orchestrator/outage.py": (
        N,
        "plan OUTAGE Rows 1-2 + Row 3 (d): the failure classifier, the re-queue cadence and the "
        "orchestrator-side alert writer — no model call; its one outbound call is ONE bounded GET of "
        "km-dispatch's own `/status` (the admission plane, never an engine) for the cadence rule",
    ),
    "src/km/synth/entity_page.py": (W, "page synthesis, per page, inside the regen_pages stage"),
    "src/km/synth/topic_page.py": (W, "page synthesis, per page, inside the regen_pages stage"),
    "src/km/synth/revision.py": (W, "page revision bookkeeping around those calls"),
    "src/km/retrieval/ask.py": (W, "one /ask request = one user turn; concurrency is the API's"),
    "src/km/retrieval/composer.py": (W, "one composition per /ask turn"),
    "src/km/retrieval/router.py": (W, "one routing call per /ask turn"),
    "src/km/conversation/interpret.py": (
        W,
        "one follow-up interpretation per conversational /ask turn (session 141, conversational Ask, DARK behind "
        "[conversation].enabled): one km-generate call, at most one retry on a malformed reply, on the turn's worker thread; "
        "concurrency is the API's",
    ),
    "src/km/conversation/title.py": (
        W,
        "one conversation-title call per NEW conversation (R-141-26, DARK behind [conversation].enabled): one short "
        "km-generate call on its own thread IN PARALLEL with turn 0 (the owner's ruling), no retry; concurrency is the API's",
    ),
    "src/km/conversation/turn.py": (
        W,
        "one conversational /ask turn (session 141 lane TURN, DARK behind [conversation].enabled): the interpreter call "
        "(km.conversation.interpret), run_ask's own retrieval seams, then ONE streamed compose call and at most one "
        "regeneration on the turn's worker thread (Consolidate's fan-out is km.conversation.consolidate's); "
        "concurrency is the API's",
    ),
    "src/km/conversation/consolidate.py": (
        W,
        "one Consolidate per conversational /ask turn (session 141 lane CONSOL, OI-790, DARK behind "
        "[conversation].enabled): a single km-generate call, or one outline call (at most one retry) then at most "
        "consolidate_max_sections section calls fanned out in PARALLEL through km.common.fanout.run_fanout at "
        "min(sections, the dispatcher's per-engine cap via km.common.bounded_run.default_width), plus at most one "
        "regeneration per body; each call admitted by the dispatcher through km.common.llm; concurrency beyond one "
        "turn is the API's",
    ),
    "src/km/retrieval/rerank_translate.py": (W, "one translation per /ask turn"),
    "src/km/retrieval/kg_confirm.py": (
        N,
        "session 113 lane L-BR: the bridge's LLM confirm primitive (confirm_one / confirm_pairs with a caller-given width); "
        "NOT wired into /ask (R-113-7); its drivers are scripts/s113/br/dev_confirm.py and bridge_reach.py (F)",
    ),
    "src/km/retrieval/keyword_llm.py": (
        W,
        "per /ask turn (session 113 lane L-KW, R-113-3, DARK): at most TWO sequential km-generate calls (the keyword "
        "draw, then the LLMK+x translation) on one worker thread under one per-ask budget; concurrency is the API's",
    ),
    "src/km/retrieval/tier3.py": (
        W,
        "per /ask turn (session 136 lane g3, R-110-12 tier 3, DARK behind [retrieval.redesign] tier3_mode): at most "
        "tier3_max_map_calls km-generate MAP calls fanned out in PARALLEL on a with-scoped pool (one worker per batch), "
        "each admitted by the dispatcher through km.common.llm; concurrency beyond one ask is the API's",
    ),
    "src/km/retrieval/hybrid.py": (
        W,
        "the /ask point path: two query embeds + one rerank per /ask turn — two PARALLEL rerank calls "
        "(original-class + translated-class, a with-scoped 2-worker pool) under query_mode "
        "per_passage_language (session 111 lane ppl) — (concurrency is the API's); "
        "joined the union through a TYPE_CHECKING import of km.common.llm.RerankCut (session 111 lane rrt)",
    ),
    "src/km/api/ask.py": (W, "the SSE endpoint; per-request, admitted per request"),
    "src/km/api/verify.py": (
        W,
        "the admin-only km-verify second opinion (session 138 lane L-B, R-138-13): ONE call per admin click, "
        "admitted by the dispatcher through km.common.llm; nothing to fan out",
    ),
    "src/km/api/probe.py": (
        W,
        "the admin probe endpoint; one call per probe — up to two SEQUENTIAL rerank calls over at "
        "most 3 documents when the trace was scored under query_mode per_passage_language "
        "(session 111 lane ppl; a one-shot admin replay, not a driver)",
    ),
    "src/km/api/review.py": (W, "review endpoints; no batch plane work"),
    # ---------------------------------------------------------------- fanned out (F)
    "src/km/claims/adjudication/campaign.py": (
        F,
        "W8-3 lane A: bounded_run at k = sum of the resolved engines' caps (THIS row is OI-390 (1))",
    ),
    "src/km/claims/tension_adjudication/campaign.py": (
        F,
        "OI-380 (session 109): the machine tension adjudicator's scorer — bounded_run at the resolved "
        "engine's dispatcher cap (session 116 lane T380: the CLI resolves k through "
        "resolve_fanout_width and prints the dispatcher mode); in-flight concurrency on every record",
    ),
    "eval/tools/surge/driver.py": (F, "bounded_run at the per-engine cap (W8-1, OI-391)"),
    "eval/tools/surge/grade_local.py": (F, "ThreadPoolExecutor at the leg's declared width"),
    "eval/tools/ab_extract_driver.py": (F, "run_fanout across the pinned extract engines"),
    "eval/tools/a8_caption_probe.py": (F, "ThreadPoolExecutor; width recorded in its run log"),
    "eval/tools/fc2_demo.py": (
        F,
        "documents on a ThreadPoolExecutor at resolve_fanout_width(['km-ocr']); the stage's own "
        "run_fanout inside; /acquire per call; k + max in-flight in its run log (lane FC2, S118)",
    ),
    "eval/tools/cap_demo.py": (
        F,
        "session 118 lane CAP (R-118-15): reuses fc2_demo.run_one (documents on a ThreadPoolExecutor "
        "at resolve_fanout_width(['km-ocr']), the stage's run_fanout inside) and bounds ADMITTED calls "
        "to that k with a semaphore; /acquire per call; k + max admitted in-flight in its run log",
    ),
    "eval/tools/gf_exposure_sample.py": (F, "ThreadPoolExecutor over the sample"),
    "eval/tools/gf_sterility_census.py": (F, "ThreadPoolExecutor over the census"),
    "eval/tools/model_validator/common.py": (F, "self_load: the validator's bounded pool"),
    "eval/tools/xc2/run.py": (
        F,
        "session 143 lane s143-xc2run (R-143-92 / R-143-96): the XC2 extraction check's run step — every "
        "(passage, rep) of XC2-DS-1 through production's prepare_extract as a one-chunk document, fanned out "
        "through km.common.bounded_run at k = the SUM of the serve arrangement's stated max_num_seqs over the "
        "routed extract aliases (an unstated alias refuses); each request self-admits through the dispatcher "
        "(KM_DISPATCH_URL required); k and the peak in-flight are in run.json",
    ),
    "eval/tools/xprompt/sidefile.py": (
        N,
        "session 146 lane s146-xb2 (XB2-A, TASKPLAN-XB2 section 3.2): the xprompt side-file writer and the "
        "offline `derive`; imports km.common.llm only for LLMEmptyAnswer and the cut screen; makes no plane call",
    ),
    "eval/tools/xprompt/legr_run.py": (
        F,
        "session 146 lane s146-xb2 (XB2-B, TASKPLAN-XB2 section 3.3): Leg R driver: whole frozen documents through "
        "prepare_extract in runs T1, X, T2 (canary block, then three sweeps), one km.common.bounded_run per block at "
        "k_docs = ceil(cap / p25 batches a document); every request passes one ConcurrencyGate of cap = the sum of "
        "the arrangement's stated max_num_seqs over the routed extract aliases and self-admits via KM_DISPATCH_URL; "
        "cap, k_docs and peak in leg.json and every run.json",
    ),
    "eval/tools/oi258/l23.py": (
        F,
        "ING-2 leg L23 (OI-258, R-142-156): the 4 synthetic dense-list pages through the production scanned-page "
        "path (ocr_bakeoff.pilot.transcribe_one), fanned out through model_validator.common.self_load at "
        "resolve_fanout_width's MIN cap over the arm's aliases, never above the page count; width, caps, "
        "dispatcher mode and peak in-flight are written to summary.json; each request self-admits through "
        "the dispatcher on the client it wraps",
    ),
    "eval/tools/ocr_bakeoff/pilot.py": (
        F,
        "W8-4 step 2b: the OI-11 OCR pilot/replicate driver — pages fan out through "
        "model_validator.common.self_load at --width (default 8 = the per-OCR-ENGINE cap), and "
        "each request self-admits through the dispatcher on the client it wraps; the driver adds "
        "no second admission path",
    ),
    "eval/tools/oi433_l17/replay.py": (
        N,
        "session 142 lane s142-l17kit (OI-433 L17): the per-arm canon builder — imports km.common.llm only for the "
        "OCRResult type its ReplayLLM returns; it serves each captured page's RECORDED calls to the production page loop "
        "and refuses any other call (ReplayDiverged), so it makes no model call and opens no client",
    ),
    "eval/tools/oi433_l17syn/dryrun.py": (
        N,
        "session 145 lane s145-l17syn (OI-433 L17SYN, R-145-36): the zero-cost STUB chain — imports km.common.llm only "
        "for the OCRResult type its stub reader returns; the stub writes each page's emission from the pack's truth, the "
        "replay and config are built with no gateway address, no dispatcher address and no key, so it makes no model "
        "call and opens no client (the real capture is eval/tools/oi433_arms.py, classified F)",
    ),
    "eval/tools/oi433_arms.py": (
        F,
        "session 118 lane DOTS (OI-433 / OI-485, report-only): the synthetic dots pack's arm driver — pages fan out "
        "through model_validator.common.self_load at --width (default 8 = the per-OCR-ENGINE cap of km-ocr and "
        "km-ocr-dots, refused above the dispatcher's declared cap), and each request self-admits through the dispatcher "
        "on the client it wraps (pilot.transcribe_one / figure_stage.prepare_figures); no second admission path. "
        "Session 142 (lane s142-l17kit): + the corpus leg L-433 (the OI-433 L17 capture) — the same OCR sub-leg as L-314 "
        "(self_load at --width, the production transcribe_page_trusted), lever forced off on a deep copy. "
        "Session 123 (plan RUNAWAY section 2): + the corpus legs L-RW (the live rehearsal of R1-R3) and L-314 (the "
        "OI-314 before/after arm, R-122-42) — OCR pages fan out through the same self_load at --width; figure documents "
        "run one at a time with their figures fanned out inside prepare_figures (CAPTION_FANOUT_K). Session 124 "
        "(plan OI608WIRE W3): + the corpus leg L-608 (the OI-608 fresh held-out harvest, four prepare_figures passes) — "
        "documents fan out through self_load at --width, each document's figures inside prepare_figures "
        "(CAPTION_FANOUT_K), every figure request self-admitting through /acquire; the in-flight REQUEST count is "
        "logged per call (L608Tap). Session 128 (plan o608pilot section 6): + the corpus leg L-608P (the OI-608 "
        "held-out batch pilot, figure step only) — documents at WIDTH 1 by design (refused otherwise: the all-open-"
        "reservations call meter stops at 1,450), each document's figures fanned out inside prepare_figures at "
        "CAPTION_FANOUT_K 16 > the km-ocr dispatcher cap 8, so no slot idles; every request self-admits through /acquire. "
        "Session 128 lane V2 (plan v608 build row V2): + the corpus leg L-608V (the OI-608 validation's figure-only leg) — "
        "L-608P's document unit reused, so the same shape: documents at WIDTH 1 by design (the 12,000 meter of record admits "
        "one document at a time), each document's figures fanned out inside prepare_figures at CAPTION_FANOUT_K 16 > the "
        "km-ocr cap 8; every request self-admits through /acquire",
    ),
    "eval/tools/model_validator/gfail_probe.py": (F, "runs through common.self_load"),
    "eval/tools/model_validator/ocr_arm.py": (F, "runs through common.self_load"),
    "eval/tools/model_validator/polarity_probe.py": (F, "runs through common.self_load"),
    "eval/tools/model_validator/realcorpus_leg.py": (F, "runs through common.self_load"),
    "eval/tools/model_validator/scope_probe.py": (F, "runs through common.self_load"),
    "eval/tools/model_validator/scorecard.py": (F, "scores through the pooled arms"),
    "eval/tools/model_validator/tier0.py": (F, "pooled probes"),
    "eval/tools/model_validator/tier2.py": (F, "pooled fence probes"),
    "eval/tools/oi118_cache_bisect.py": (F, "pooled bisect"),
    "eval/tools/oi149_disambiguator_replay.py": (F, "pooled replay"),
    "eval/tools/oi217_rerank_levers.py": (F, "pooled lever sweep"),
    "scripts/w8-2/w8-2-13-router-demo.py": (F, "pooled; inflight_peak 8 recorded (OI-390, S86)"),
    "scripts/s111/r3/kg_reach.py": (
        N,
        "session 111 lane r3 offline reach gate: imports LLMClient ONLY for a typing cast (b4147eeb7); the router "
        "is handed the in-file _NoGenLLM stub (embed returns a frozen vector, generate returns 'point') — no plane call",
    ),
    "scripts/s111/r3/embed_questions.py": (
        F,
        "session 111 lane r3, controller ruling D-r3-1 (i): the ONE batched embed of the 119 gate questions on "
        "the two retrieval embedders; every <= embed_batch-2 slice of both aliases is submitted to a thread pool "
        "of width min(resolve_fanout_width k = 8, #slices); jobs 4, pool_width 4, peak_inflight 4 recorded in "
        "eval/reports/session-111/lanes/r3/run/embed_run.json",
    ),
    "scripts/w8-2/w8-2-14-thinking-demo.py": (F, "pooled demonstration"),
    "eval/tools/claimvalue/seams.py": (
        N,
        "session 116 lane CV: the per-thread seams the CV driver installs; calls no model itself — it names the client "
        "only to record each generate attempt's (max_tokens, finish_reason) that the driver's instrumented client reports",
    ),
    "eval/tools/claimvalue/driver.py": (
        F,
        "session 116 lane CV (OI-537): the clone-only claim-layer value driver (run_ask on km_s116cv_a / _t; refuses a "
        "km / km_test DSN and any database but the named clone). Every (question, arm) ask runs QUESTION-MAJOR in a "
        "ThreadPoolExecutor of width resolve_fanout_width k over the four aliases run_ask crosses (FOUR_ALIASES; "
        "--fanout-k may only lower it); the prepass fans out at the same k; k, the dispatcher mode and the peak "
        "in-flight are written to leg-<name>.json",
    ),
    "eval/tools/tier3read/driver.py": (
        F,
        "session 136 lane G3SB (OI-744 step B): the clone-only tier-3 reading driver (run_ask per (question, arm) on a STORE-W "
        "clone; refuses a km / km_test / unset DSN and any database but --expect-db). Every ask runs QUESTION-MAJOR in a "
        "ThreadPoolExecutor of width resolve_fanout_width k over the four aliases run_ask crosses (FOUR_ALIASES; --fanout-k may "
        "only lower it), bounded per submit by the gateway-ledger call cap; the frozen keyword prepass fans out at the same k; "
        "k, the dispatcher mode and the peak in-flight are written to leg-<name>.json",
    ),
    "eval/tools/d3cap/live.py": (
        F,
        "session 143 lane s143-d3cap (R-143-3; d3 D5/D6 captures): the ask and pool captures run every question in a "
        "ThreadPoolExecutor of width sized_fanout_width over the four aliases the point path crosses (--k may only lower "
        "it); k, the caps, the dispatcher mode and the peak in-flight go to <run-root>/<what>-summary.json. Its probe "
        "subcommand is four one-shot PLANE.15 checkable calls, one per family (not a driver)",
    ),
    "eval/tools/d3trials/bind.py": (
        F,
        "session 142 lane d3-harness (plan steps F-T0 to F-T2): binds the offline d3 trial harnesses to the shared "
        "client's decide(); the harness sends every leg through a ThreadPoolExecutor of width decide_width (the "
        "tighter of the running dispatcher's cap and the configured cap of the d3 engine, 4 by R-142-14; a wider "
        "request is refused), inside the decide_reading identity bracket (d3trials/driver.py run_leg and _fan_out); "
        "session 143 lane s143-t0: d3trials/t0_dev.py (the T0 DEV re-read) has its own send loop over the same "
        "driver._fan_out at plane.width(None).k (decide_width), inside one decide_reading bracket, its width written "
        "to run.json",
    ),
    "eval/tools/attrkey/bind.py": (
        F,
        "session 145 lane s145-attrkey (OI-1120, PLAN-ATTRNAMES-BUILD-r1.1 step 2): binds the property-key kit's four "
        "record-only legs to the shared client. The proposal, d3 and pack legs fan out through "
        "km.common.bounded_run at a width the operator states, refused above the running dispatcher's cap for that "
        "engine (attrkey/legs.py run_leg; d3 through d3trials.bind.real_plane and decide_width). The embedding leg "
        "sends ONE request at a time by rule (PLANE.11: one request in flight per embed engine, the client batching "
        "the inputs of that request), so it is serial on purpose",
    ),
    "eval/tools/d3trials/kmgen_route.py": (
        F,
        "session 143 lane s143-d3kit (D-489 D5): km-generate's own router verdict (kmgen_route) for the d3 trial-0 pack; "
        "one router._classify call per question through the shared client, in a ThreadPoolExecutor of width "
        "bounded_run.default_width over the phase-resolved generation alias (the running dispatcher's per-engine cap)",
    ),
    "eval/tools/g779/checker.py": (
        F,
        "session 145 lane s145-oi779 (OI-779 step 0): the G-779 support checker; judge_once is ONE generate call on a "
        "client handed in by its caller and holds no loop; its only driver is eval/tools/g779/leg.py, which fans it out "
        "at the running dispatcher's per-engine cap",
    ),
    "eval/tools/g779/leg.py": (
        F,
        "session 145 lane s145-oi779 (OI-779 step 0): the G-779 support checker's leg; one judge call per unit through the "
        "shared client (g779/checker.py judge_once), fanned out by km.common.bounded_run.bounded_run at "
        "bounded_run.default_width over km-generate (the running dispatcher's per-engine cap), inside a serve-identity "
        "bracket",
    ),
    "scripts/ops/restart_services.py": (
        N,
        "the restart of the services (OI-1393): reads the dispatcher's /status, sends no model call",
    ),
    "scripts/ops/kmtoml_lever.py": (
        N,
        "session 117 lane OPS (OI-372): the km.toml lever / phase-switch helper; makes no model call — it joined the union "
        "through its km-dispatch /status read (urllib GET of the dispatcher's phase + engine set after a restart) and its "
        "km.dispatch.config import, neither of which reaches an engine",
    ),
    "scripts/oi1080/cutreplay.py": (
        F,
        "session 143 OI-1080 cut-off replay (lane s143-oi1080): `run` sends every paired body twice through "
        "km.common.bounded_run at k = the SUM of the serve arrangement's km-extract-1 / km-extract-2 caps, each call "
        "self-admitting at /acquire through LLMClient; k and max_in_flight_at_submit in its TICK / RUN-END lines; "
        "every other subcommand makes no model call (render answers with a recording stub)",
    ),
    "scripts/store-p/clone_pair.py": (
        N,
        "session 142 STORE-P (ING-2 B15): the clone-pair guard and clone-isolation launcher; makes no model call - it joined "
        "the union only through the KM_LLM_BASE_URL / KM_LLM_API_KEY NAMES in its shared-env-key allow-list (copied into the "
        "child environment as-is), and it execs or starts other commands rather than reaching an engine itself; since "
        "s147-clonelever its launched child also imports km.common.llm, only to resolve the runaway-capture root "
        "(_capture_root: a path, no call), and start-api hands over to km-api (a process, no call of its own)",
    ),
    "eval/tools/sw3_disambig_choice_probe.py": (
        F,
        "session 116 lane SW3: the row-20 disambiguator_choice serve probe (12 calls, evidence only, no DB; refuses a km "
        "DSN). The 12 calls run in a ThreadPoolExecutor of width resolve_fanout_width(['km-generate']) k; k is logged in "
        "<run-root>/disambig.log",
    ),
    "eval/tools/sw3_router_arms.py": (
        F,
        "session 116 lane SW3 P6: the router classification call under arm OLD (free text) and arm NEW (closed-choice "
        "grammar), legs 6a (36 calls) and 6b (992 x 2 + a 100-question repeat). No DB; refuses a km DSN. Every call runs "
        "in a ThreadPoolExecutor of width resolve_fanout_width(['km-generate']) k (12 today, dispatcher observe); k and "
        "the peak in-flight are logged in <run-root>/<leg>.log",
    ),
    "eval/tools/sw3_diff_calibration.py": (
        F,
        "session 116 lane SW3 P13: page-diff gate calibration — 13a re-embeds stored revision pairs, 13b renders pages "
        "twice + embeds. Clone-only (refuses a km DSN). Every embed / render+embed job runs in a ThreadPoolExecutor of "
        "width resolve_fanout_width over the aliases touched (k 8 = km-embed-text-retrieval's cap); k and the peak "
        "in-flight are logged in <run-root>/<leg>.log",
    ),
    "eval/tools/kg_useful.py": (
        F,
        "session 114 lane L-KG: the clone-only keyword-leg vs knowledge-graph answer driver (run_ask on km_s114kg; "
        "refuses a km DSN). Every (question, arm) ask runs in a ThreadPoolExecutor of width resolve_fanout_width k over "
        "the four aliases run_ask crosses (FOUR_ALIASES; --fanout-k may only lower it); k, the dispatcher mode and the "
        "peak in-flight are logged: fanout k 8, dispatcher_mode observe, peak_in_flight 8 in "
        "eval/reports/session-114/lanes/kg/run/full/run.json",
    ),
    "scripts/s113/br/dev_confirm.py": (
        F,
        "session 113 lane L-BR: the DEV run of the bridge confirm; kg_confirm.confirm_pairs fans every prompt x run out at "
        "resolve_fanout_width k = 12 on km-generate; peak_inflight 12 recorded in "
        "eval/reports/session-113/lanes/br/run/dev/dev_confirm.json run_stats",
    ),
    "scripts/s113/br/prep_ne.py": (
        F,
        "session 113 lane L-BR: the frozen n-gram embed; slices of embed_batch-2 in a thread pool of width "
        "resolve_fanout_width k = 8; peak_inflight 8 recorded in eval/reports/session-113/lanes/br/run/ne/prep_ne.json",
    ),
    "scripts/s113/br/bridge_reach.py": (
        F,
        "session 113 lane L-BR: the bridge reader; one-item embeds in a pool of width k (embedder) and the confirm via "
        "kg_confirm.confirm_pairs at k (km-generate); widths and peak recorded in <run>/<mode>.json",
    ),
    "scripts/session-50/poc4_mix_run.py": (F, "the dispatcher PoC's mixed-load driver"),
    "scripts/session-50/poc_embed_load.py": (F, "PoC load generator, pooled by design"),
    "scripts/session-50/poc_ocr_load.py": (F, "PoC load generator, pooled by design"),
    "scripts/oi45/dots_coord_probe.py": (
        S,
        "OI-45 residual (1) / R-109-6 km-ocr-dots COORDINATE PROBE: ONE layout call on ONE synthetic "
        "page by design (a serve precondition, run after every dots re-serve and by the crop-flip "
        "runline); there is no second request to fan out, and it prints `in-flight 1`",
    ),
    "scripts/outage/rehearse.py": (
        S,
        "plan OUTAGE section 2 rehearsal driver (lane OUT-B; stub legs R1 / R3 / R5 / R7): a FAULT-INJECTION "
        "rehearsal, one job at a time by design — each leg asserts one job's claim / hold / free re-queue / alert "
        "sequence, which concurrent jobs would confound (R7 needs the stub engine to fail ONE job's calls only). Its "
        "upstream is a LOCAL stub behind a scratch km-dispatch on 127.0.0.1:4199 (never 4100, never an engine or the "
        "gateway); each call self-admits at /acquire through run_job's job-bound client; logs in-flight 1. Plane "
        "legs (lane outr24): R2 makes ONE injected figure call on production km-ocr (the leg asserts exactly 1 acquire "
        "+ 1 forward for it) plus one plain chaser call, all through the live dispatcher /acquire; concurrent km-ocr "
        "traffic is the plan's other leg, or --r2-background-width K plain calls; the run log prints the forwarded "
        "PEAK in-flight count over the injection window beside km-ocr's /status entry (sampled). R4 / R4b make NO "
        "model call (resolve_hybrid's door reads only)",
    ),
    "scripts/oi604/norebind_rehearsal.py": (
        F,
        "OI-604 NO-REBIND rehearsal (plan numbered section 3 steps 3 + 5, session 127; ONE document on a "
        "CLONE, controller-approved budget): replays the resolve and relate stages IN-PROCESS, so the "
        "fan-out is the stages' own (build_resolve_prep's batched embeds + the per-surface disambiguator "
        "calls, prepare_relate's one batched embed), every request self-admitting at /acquire through a "
        "DispatchContext client (the ingestion embed cap 1 per R-122-24); its own two serve-precondition "
        "probes (one embed, one checkable chat) are single by design and log in_flight 1",
    ),
    "scripts/oi45/rehearse_row4.py": (
        F,
        "OI-45 row-4 LIVE REHEARSAL (lane ROW4, session 118, report-only): 4a pages run in a "
        "ThreadPoolExecutor of `page-worker` subprocesses and 4a/4b `prepare_figures` per document in "
        "a ThreadPoolExecutor, width k = min dispatcher cap over km-ocr / km-ocr-dots (GET /status), "
        "reduced only by the memory gate; each prepare_figures fans to CAPTION_FANOUT_K; every request "
        "self-admits at /acquire; logs k, client max in-flight and the dispatcher's used/running",
    ),
    "scripts/oi472/rerun_dots_picture_pages.py": (
        F,
        "OI-472 OWED report-only E-final re-read of the Picture-reroute pages on km-ocr-dots: "
        "pooled via `run_fanout` at `--width` (default 8, the dots engine's per-engine cap); "
        "`LLMClient` self-admits at /acquire; logs in-flight width; --dry-run makes no call",
    ),
    "src/km/evalx/decode_bench.py": (F, "pooled decode benchmark"),
    # ---------------------------------------------------------------- serial, with a reason (S)
    "eval/tools/model_validator/soak.py": (
        S,
        "a HELD-LOAD soak: its reading is the load it holds, which it generates deliberately; "
        "width is the parameter under test, not a thing to maximise",
    ),
    "eval/tools/model_validator/surge_leg.py": (
        S,
        "delegates to surge.driver's run_grading_leg, which fans out (F) — the call is "
        "eval/tools/model_validator/surge_leg.py:150",
    ),
    "eval/tools/model_validator/arms.py": (
        S,
        "arm registration + attestation; issues no batch work",
    ),
    "eval/tools/model_validator/__init__.py": (S, "package entry point; dispatches to the arms"),
    "eval/tools/oi118_rerank_cache_probe.py": (
        S,
        "a CACHE probe: back-to-back identical requests are the measurement; concurrency would "
        "destroy the very ordering it reads",
    ),
    "eval/tools/oi123_schema_probe.py": (S, "a one-shot grammar probe, a handful of requests"),
    "eval/tools/tension_cert/serve_guard.py": (
        N,
        "session 116 lane T380 (OI-380): reads the engine-reported root (/model/info + /v1/models "
        "metadata) at a leg's start and end; no generation",
    ),
    "scripts/oi380/w0_probe.py": (
        S,
        "session 116 lane T380 (OI-380 W0): a one-shot 6-call checkable-answer probe, one reading per "
        "thinking mode (absent / false / true); serial by design, not throughput",
    ),
    "eval/tools/oi178_runaway_replay.py": (
        S,
        "a runaway REPLAY: each request is inspected before the next is shaped",
    ),
    "eval/tools/resolver_tuning.py": (S, "an offline tuning sweep over a frozen ledger; few calls"),
    "eval/tools/retrieval_tuning.py": (S, "an offline tuning sweep; few calls"),
    "eval/tools/visual_dim_study.py": (S, "a dimension study: one embed per configuration"),
    "eval/tools/zh_probe_pack.py": (S, "authoring aid for the zh probe pack; a handful of calls"),
    "eval/tools/fa_probe_pack.py": (
        F,
        "session 142 lane s142-c-ret (OI-868): P-RERANK-FA / P-GENERATE-FA fan out through km.common.bounded_run at "
        "resolve_fanout_width's k for the alias; max_in_flight_at_submit is written to scored.json",
    ),
    "eval/tools/tc_fa_8.py": (
        F,
        "session 142 lane s142-c-ret (TC-FA-8): run_ask or (r6) a conversation turn per question through "
        "km.common.bounded_run at the min "
        "dispatcher cap over km-generate and km-rerank; max_in_flight is printed and written to summary.json",
    ),
    "eval/tools/oi341_pool_build.py": (
        F,
        "OI-341 / OI-502 pool builder: the frozen read embeds each query (embeds are "
        "dispatcher-exempt); the OI-502 plane slots (--s-rr / --s-rr-kw: the point path's rerank "
        "and the known-worse translate+rerank on km-rerank / km-generate) run in a phase BEFORE "
        "the frozen read, fanned out over a ThreadPoolExecutor at resolve_fanout_width's k over "
        "PLANE_ALIASES (--fanout-k may only lower it); k and the peak in-flight are printed and "
        "written to the pool manifest (plane_phase)",
    ),
    "eval/tools/cal_capture.py": (
        F,
        "session 112 lane L-CAL (OI-516) calibration capture: production run_point_path once per surge item (2 query "
        "embeds, dispatcher-exempt, + one km-rerank call, + the LLM keyword leg's km-generate call(s) under keyword_mode "
        "llm_terms) fanned out over a ThreadPoolExecutor at resolve_fanout_width's k over fanout_aliases (the three "
        "aliases, plus the generate alias when the keyword leg runs: session 146 RV-CAPFIX m4; --fanout-k may only lower "
        "it); k, the aliases, caps and the peak in-flight are printed and written to the capture report",
    ),
    "eval/tools/kq_kwterms.py": (
        F,
        "session 114 lane L-KQ row KQ-3: the frozen keyword inputs of the keyword-need capture — per question the shipped "
        "keyword_llm.draw_keywords (keyword + translation calls) and ONE translation call for the random words, each "
        "stage fanned out over a ThreadPoolExecutor at resolve_fanout_width's k over the generate alias; k, caps and the "
        "peak in-flight are printed and written to the report (session 130 lane CSBUILD: --skip-kwrandx drops the "
        "random-word translation call — codesplit Row 3-4d pays 2 calls per question)",
    ),
    "eval/tools/fa_kw_arm.py": (
        F,
        "session 142 lane fa-search (FA-FC-A item 8, the Farsi keyword-arm reading): the draw leg runs the production "
        "keyword_llm.draw_keywords (keyword + translation calls, thinking off, cache busted) per pack query under the "
        "shipped plan with fa added, fanned out through km.common.bounded_run at resolve_fanout_width's k over the "
        "generate alias (--fanout-k may only lower it); k, caps and the peak in-flight are printed and written to "
        "draws.json. The score leg makes no model call",
    ),
    "eval/tools/cs3_arms.py": (
        S,
        "session 130 lane CSBUILD codesplit Row 3-2 arm-store build on the km_codesplit CLONE: the production chunk + "
        "embed stage handlers per document, SERIAL by ruling — R-122-24 admits ONE embed request in flight per ingestion "
        "embed engine (km.toml [dispatch.engines] caps 1 / 1), so a document fan-out would only queue at the dispatcher; "
        "the width is pinned BUILD_FANOUT_K = 1 and resolve_fanout_width's reading is printed beside it (Fable csbuild r1 "
        "MINOR-3: the per-thread settle stays correct at k > 1); every request is metered against the Row 3 hard stop "
        "before it is sent; --rehearse: ONE document to its first embed request (D-IMPL-285)",
    ),
    "eval/tools/convask/capture.py": (
        F,
        "session 147 lane s147-capture (DESIGN-OI1165 lane A, B1's capture): units (question x arm x run) fan out on "
        "a ThreadPoolExecutor at --width, refused above resolve_fanout_width over the four aliases a first turn "
        "crosses and refused below 2 on more than one unit; each unit is one served turn (convask.served) through a "
        "guarded, cache-busted client with a unique gateway-ledger purpose; the exposure prepass (convask.prepass) "
        "fans questions out the same way; engine identity read at start / interval / end, void on change; "
        "--rehearse (D-1960) runs the same leg on a km_test_* database over convask.rehearse's mock gateway",
    ),
    "eval/tools/convask/rehearse.py": (
        N,
        "session 147 lane s147-capture fold (D-1960, REVIEW-CAPTURE-code MAJOR-1): the capture's REHEARSAL plane: an "
        "httpx.MockTransport stand-in for the gateway that answers the real LLMClient in-process (sentinel .invalid "
        "endpoints, no dispatcher), stubbed identity / model-info / rerank-identity readers and a synthetic seed on a "
        "km_test_* lane database; it makes no model call and reaches no engine — it joined the union through the "
        "text of the gateway routes it answers",
    ),
    "eval/tools/convask/driver.py": (
        F,
        "session 141 P3 lane DRIVER (conversational Ask readings; v2 session 147: the conv arm through "
        "convask.served): jobs (one item x repeat) fan out on a "
        "ThreadPoolExecutor at --width, refused above resolve_fanout_width over the turn's aliases and refused "
        "below 2 on more than one job; inside a job the scripted turns are sequential by nature (each run_turn / "
        "run_ask makes its own calls, Consolidate's sections fan out inside km.conversation.consolidate); each "
        "(job, arm) gets its own cache-busted client with a unique gateway-ledger purpose; engine identity read at "
        "start / interval / end through km.common.serving.engine_serve_identity, void on change",
    ),
    "eval/tools/convask/identity.py": (
        N,
        "session 141 P3 lane DRIVER: the leg's engine-identity watch (km.common.serving.engine_serve_identity, one "
        "metadata read per alias per check) and the engine's prefix-cache counters (one /metrics GET at the leg's "
        "start and end); no generation call — it joined the union through the text km.common.llm and /v1/models "
        "in its docstrings",
    ),
    "eval/tools/convask/topic_switch_validate.py": (
        F,
        "session 141 lane TOPICSW (R-141-21) topic-switch detection check: ONLY the production interpreter "
        "(km.conversation.interpret.interpret, thinking off, guided JSON) per follow-up turn of the frozen pack, "
        "fanned out on a ThreadPoolExecutor at resolve_fanout_width over the generation alias; one cache-busted "
        "LLMClient with a unique gateway-ledger purpose; engine serve identity read at start and end, void on change",
    ),
    "eval/tools/cs3_capture.py": (
        F,
        "session 130 lane CSBUILD codesplit Row 4 leg driver: the plane is reached ONLY through rp_capture (cache-busted "
        "client asserted there; fan-out = resolve_fanout_width over the two retrieval embeds + km-rerank, k and the peak "
        "in-flight rerank logged in the capture report), bracketed by the engine-reported serve identity read through "
        "km.common.serving.engine_serve_identity (/v1/models resolved via the gateway's route table) and the gateway-"
        "ledger outage reader; one leg per invocation",
    ),
    "eval/tools/rp_capture.py": (
        F,
        "session 112 lane L-RP frozen capture (PLAN rev 2 rows 1-2): the embeds (dispatcher-exempt) and the production "
        "rerank stage per arm pool on km-rerank, fanned out over a ThreadPoolExecutor at resolve_fanout_width's k "
        "(--fanout-k may only lower it); k and the peak in-flight are printed and written to the step's report (the "
        "translate subcommand was removed with or_legs, session 113)",
    ),
    "eval/tools/fact_match_c0/freeze_cosines.py": (
        F,
        "W1 C0 calibration (OI-487 lane M, session 109): embeds every label pair the fit/read need ONCE through "
        "fact_match.GatewayEmbedder's door, 62 labels per request, fanned out over a ThreadPoolExecutor "
        "(--fanout, default 8; peak in-flight printed and recorded in the meta file); embeds are dispatcher-exempt",
    ),
    "eval/tools/fact_match_c0/draw.py": (
        F,
        "W1 C0 draw (OI-487 lane M; fanned out since the session-109 re-draw): attribute-label embeds for the AI-X "
        "cells only through fact_match.GatewayEmbedder's door, 62 labels per request, over freeze_cosines.Fanout's "
        "ThreadPoolExecutor (--fanout, default 8; peak in-flight printed); embeds are dispatcher-exempt",
    ),
    "eval/tools/adjudication_candidate_loop.py": (
        S,
        "delegates to run_campaign, which now fans out (F) — the call is "
        "eval/tools/adjudication_candidate_loop.py:769. ⚠ Corrected at the work review: it does "
        "NOT drive score_batch, which was this row's original reason",
    ),
    "eval/tools/adjudication_slice_run.py": (
        S,
        "delegates to run_campaign, which now fans out (F) — the call is "
        "eval/tools/adjudication_slice_run.py:475",
    ),
    "eval/tools/dev_adjudicate.py": (
        S,
        "FILED — a retired-but-runnable dev writer with ITS OWN serial plane loop: "
        "eval/tools/dev_adjudicate.py:1220 walks `range(0, len(cands), args.batch_size)` and "
        "calls llm.generate_verbose at :808, one batch at a time. It does NOT call run_campaign "
        "(grep: 0 hits), so it inherits no fan-out. ⚠ This row's original reason ('delegates to "
        "run_campaign') was FALSE and was corrected at the work review. Its own comment at "
        ":1497-1498 calls it retired; lane A files it rather than reviving it",
    ),
    "eval/tools/ingest_cost/cli.py": (N, "frozen-log census; reads logs, calls no plane"),
    "eval/tools/ingest_cost/ledger_census.py": (N, "frozen-log census"),
    "eval/tools/ingest_cost/repetition.py": (N, "frozen-log census"),
    "scripts/embed-invariance-sweep.py": (
        S,
        "the batch-INVARIANCE sweep (D-IMPL-266): it embeds ONE batch of a given size and "
        "compares the HEAD sentinel with the TAIL sentinel (scripts/embed-invariance-sweep.py:92), "
        "sweeping the batch SIZE across trials — so batch composition is the independent variable "
        "and concurrent batches would confound it. ⚠ Description corrected at the work review "
        "('alone vs in a batch' was the wrong mechanism; the posture is right)",
    ),
    "scripts/session-50/poc0_disconnect.py": (S, "a disconnect PoC: one request, cancelled"),
    "scripts/session-50/poc0b_abort.py": (S, "an abort PoC: one request, aborted"),
    "scripts/session-50/poc_common.py": (S, "PoC helpers shared by the load generators"),
    "scripts/w8-2/reasoning_probe.py": (
        S,
        "the OI-407 three-way probe (absent / explicit false / explicit true): three requests whose "
        "ORDER is the reading",
    ),
    "scripts/w8-6/oi404/stream_trace_probe.py": (
        F,
        "OI-404 streamed-trace probe: N (default 8) streamed km-generate requests at once through "
        "a ThreadPoolExecutor, each self-admitting at /acquire; prints its in-flight width",
    ),
    "scripts/a8/report.py": (N, "renders a frozen run root"),
    "scripts/ac3_end_to_end.py": (S, "an end-to-end smoke: one document, in order"),
    "scripts/w8-2/s91_adjudication_ab_readings.py": (N, "renders frozen A/B readings"),
    "scripts/w8-4/attest_ocr.py": (
        N,
        "W8-4 step 1 (OI-382) serving attestation: two GETs per OCR alias (/version, /v1/models) "
        "against the ENGINE, no completion or embedding request — an identity read, not a driver",
    ),
    "scripts/e-final/attest_read.py": (
        N,
        "OI-560 (lane C6C7, session 136): attest.sh's engine reads — the gateway /model/info route, then "
        "two GETs per alias (/v1/models, /version) at the engine the gateway names, no completion or "
        "embedding request. An identity read, not a driver",
    ),
    "scripts/w8-4-step4/attest_extract.py": (
        N,
        "W8-4 step 4's five-key serving attestation for the EXTRACT alias — the same shape as "
        "scripts/w8-4/attest_ocr.py above: two GETs per alias (/version, /v1/models) against the "
        "ENGINE, no completion or embedding request. An identity read, not a driver",
    ),
    "scripts/w8-4-step4/serve_probe.py": (
        S,
        "W8-4 step 4's §2.0 serve assertions, run ONCE before an arm's workers start: exactly TWO "
        "chat completions (a checkable-answer arithmetic call and one response_format extraction "
        "call) plus a served_model_roots read. Serial BY REQUIREMENT — it is the gate that decides "
        "whether the arm may start at all, its two calls are different questions asked in order, "
        "and fanning two one-shot refusal probes would leave no GPU capacity idle that the arm's "
        "43 workers are not about to take",
    ),
    "scripts/w8-5/drain/loss_watch.py": (
        N,
        "the drain wake's LOSS legs (session 135 lane E; lane s147-wa5 adds the LOST-CALL, RUNAWAY and reply-parse "
        "readings) — reads the gateway ledger FILES and the wake's own DB reads; makes no model call. It joins the "
        "union only through the `/chat/completions` literal its runaway filter matches on ledger rows and its "
        "docstrings naming km.common.llm's tail_loop",
    ),
    "scripts/w8-5/drain/watch.py": (
        N,
        "the drain watcher (plan WATCH, session 123) — tails the gateway ledger FILES and reads the "
        "LOCAL dispatcher /status and km READ ONLY; makes no model call. It joins the union only "
        "through the `/chat/completions` literal its LENGTH-CUT population filter matches on ledger "
        "rows",
    ),
    "scripts/w8-5/ocr-rescue/probe_picture_branch_state.py": (
        N,
        "W8-5 lane R planning probe (session 104): traces `transcribe_page`'s Picture branch with a "
        "scripted FakeLLM (`ocr_page` returns canned OCRResults) — imports km.common.llm for types "
        "only, no plane call",
    ),
    "scripts/w8-5/ocr-rescue/zh_dots_probe.py": (
        F,
        "W8-5 lane R planning probe (session 104): the one-shot live re-read of the three OI-449 zh "
        "pages — a ThreadPoolExecutor with one worker per page (width 3, the whole population), "
        "cache busted; every page is in flight at once, so no capacity idles behind a serial loop",
    ),
    "scripts/w8-5/pre-g4/probes/p01_runaway_arms_by_route.py": (
        N,
        "session-106 lane census pre-G.4 probe (OI-314): inspects `_runaway_reason`'s arms with "
        "fixtures from tests/unit/ingest/test_ocr_drift.py — imports km.common.llm for the "
        "OCRResult type only, no plane call",
    ),
    "scripts/w8-5/pre-g4/probes/p02_drift_recovered_at_escalation.py": (
        N,
        "session-106 lane census pre-G.4 probe (OI-314): drives transcribe_page_trusted with a "
        "stub LLM (hybrid off) to show an escalation-cleared drift persists no runaway reason — "
        "imports km.common.llm for types only, no plane call",
    ),
    "scripts/w8-5/serve_answer_probe.py": (
        S,
        "W8-5 §D2/§3.3 checkable-answer serve probe (lane C, session 104), run ONCE before a "
        "leg on a job-idle plane: one-shot questions (an arithmetic + a response_format "
        "extraction per [extraction].endpoints engine — two engines since R-118-1, session 118 — "
        "two more arithmetic, two /embeddings, three OCR-page calls) plus a served_model_roots and "
        "an engine_serve_identity read per alias, each asked once and checked. Serial BY "
        "REQUIREMENT — it is the "
        "gate that decides whether the leg may start, and no capacity idles behind it that a "
        "worker is about to take",
    ),
    "scripts/w9/serve-r118/route_check.py": (
        N,
        "session-118 lane SERVE R-118-1 bring-up check: reads the gateway's /model/info route table "
        "and each ingestion engine's GET /v1/models LISTING (what km-dispatch's recovery probe "
        "reads) — no completion, no embedding, no plane call",
    ),
    "scripts/w9/serve-r118/status_check.py": (
        N,
        "session-118 lane SERVE R-118-1 bring-up check: ONE read of the dispatcher's /status "
        "(km.dispatch.client.control_root) after the restart — no completion, no embedding, no "
        "plane call",
    ),
    "scripts/w9h/entry_record.py": (
        N,
        "W9-H H1.4 entry record kit (session 138, lane H1ENTRY/H1FIX): per retrieval-set alias ONE "
        "km.common.serving.engine_serve_identity read (gateway /model/info -> engine /v1/models + /version "
        "+ /metrics) and the OI-421 campaign.read_serve_roots read of the adjudication endpoints — the "
        "non-generating engine-direct identity reads R-136-86 allows; no completion, no embedding, no "
        "plane call. An identity read, not a driver",
    ),
    "scripts/w8-3-laneA/t5_dry_run.py": (
        N,
        "lane A's own dry-run harness: a scripted object and a localhost stub, no plane",
    ),
    "src/km/cli/main.py": (S, "CLI probes (km embed-probe, km host-probe): one call per probe"),
    "src/km/cli/serve_arrangement.py": (
        N,
        "session 142 post-ING-1 (A), owner R-142-98; OI-1320, OI-1346: `km serve-arrangement set|show` and `km dispatch "
        "reload` — the identity is the owner's statement (km.common.modelmap.stated, no engine host and no gateway), one "
        "GET of the dispatcher's /status and the POST /reload (dry-run first); no completion, no embedding: not a driver",
    ),
    "src/km/api/endpoints.py": (
        N,
        "session 147 lane s147-modelsui (OI-1346, owner R-147-283 D5): the admin page for what each endpoint serves — ONE "
        "GET of the dispatcher's /status per page (km.dispatch.client.control_root + km.dispatch.status.fetch_status) for "
        "the caps in use; no engine host, no gateway, no completion, no embedding: not a driver",
    ),
    "src/km/dispatch/arrangement.py": (
        N,
        "session 142 post-ING-1 (A): the serve-arrangement record (load / validate / the cap precedence / staleness); "
        "PURE (files only) — it joined the union through the text `/v1/models` in its docstring",
    ),
    "src/km/common/modelmap.py": (
        N,
        "session 146 lane L1 (owner R-146-14 / R-146-16): the endpoint -> model map's reader and writer — per endpoint "
        "ONE identity read when a binding is asked for (gateway /model/info -> the engine's /v1/models through "
        "km.common.serving; km-decide's through km.common.llm.read_decide_identity), cached 60 s; no completion, no "
        "embedding: not a driver",
    ),
    "src/km/common/serve_guard.py": (
        N,
        "session 147 lane s147-oi1320 (OI-1320; owner R-147-285 Q3): the re-serve guard of a long drive — per reading "
        "the stated record (km.common.modelmap.stated) plus ONE gateway /model/info route read (km.common.serving); "
        "never an engine host, no completion, no embedding: not a driver",
    ),
    "src/km/cli/models.py": (
        N,
        "session 146 lane L1: `km models sync|state|show|check` — the identity reads of km.common.modelmap, one per "
        "endpoint (at most eight at once, I/O only) and one READ ONLY store read; no completion, no embedding: not a "
        "driver",
    ),
    "scripts/s142/embed_pin_decide.py": (
        S,
        "session 142 post-ING-1 (D), owner R-142-103: the embed-pin decision at a serve read — ONE solo embed of the "
        "pin's sentinel per embed alias (at most four, LLMClient.solo_embed through the gateway, the same call that "
        "made the pin's v0) to read cos_vs_old_pin before an audited re-pin. Serial by design: four one-item reads "
        "on exempt embed engines, not a workload",
    ),
    "src/km/cli/jobs.py": (
        N,
        "session-120 PREEF P4 `km jobs requeue` (OI-481 (a)): ONE GET of the dispatcher's /status "
        "(km.dispatch.client.control_root + km.dispatch.status.fetch_status) to refuse on a DOWN "
        "or stalled engine — no completion, no embedding, no plane call",
    ),
    "src/km/cli/adjudicate.py": (
        S,
        "the campaign CLI; it delegates the plane work to run_campaign, which fans out (F) — the "
        "call is src/km/cli/adjudicate.py:826",
    ),
    "src/km/cli/tension_adjudicate.py": (
        S,
        "the tension-adjudicate CLI; it builds an LLMClient and hands ALL plane work to "
        "tension_adjudication.campaign.score, which fans out (F)",
    ),
    "src/km/cli/graph_properties.py": (
        S,
        "the `km graph properties` CLI (K3 lane L4); `map --apply` builds an LLMClient and hands ALL plane work to "
        "km.graph.properties.mapper, which fans out (F)",
    ),
    "src/km/claims/prompt.py": (N, "prompt loading"),
    "src/km/evalx/adapters.py": (S, "the eval adapter base; the live adapters below drive it"),
    "src/km/evalx/runner.py": (
        F,
        "km-eval's per-item prediction loop (W8-4 session 102 row 2): `_predictions` maps the "
        "adapter over `km.common.fanout.run_fanout` at `--fanout-k` (the legs run 16), and "
        "REFUSES an adapter that does not declare `fanout_safe`. `--fanout-k 1` is the "
        "original serial loop. OI-428 (session 106 lane Q): an adapter that declares "
        "`fanout_db_on_workers` (live retrieval + task) is mapped through `bounded_run` with "
        "`db_on_workers=True` at the MIN of the dispatcher's caps over every engine its path touches — the CLI "
        "default (absent `--fanout-k` = auto); a failure halts submission and drains in-flight "
        "work. The calls are `_predictions_db_on_workers` (`bounded_run(`) and `_predictions` "
        "(`run_fanout(`) in src/km/evalx/runner.py",
    ),
    "src/km/evalx/adapters_live_claims.py": (
        S,
        "km-eval live EXTRACTION adapter — one passage per call, but the RUNNER now fans it out "
        "(the F row above; this adapter declares `fanout_safe` because `extract` opens no DB "
        "connection, run_fanout's contract). The resolution and contradiction adapters in this "
        "same file run inside a DB SAVEPOINT and are NOT fanned out — that half of OI-390 (3) "
        "stays FILED",
    ),
    "src/km/evalx/adapters_live_retrieval.py": (
        S,
        "km-eval live retrieval adapter — one query per call, but the RUNNER fans it out (the F "
        "row above, OI-428 session 106): it declares `fanout_db_on_workers` because `retrieve` "
        "opens DB connections (`run_point_path`), and `prepare_fanout` gives it an api-role pool "
        ">= k + 2; the width is the min cap over km-rerank and the rerank-translate generate engine, "
        "km-rerank counted at 2 slots per query under query_mode per_passage_language (session 111 "
        "lane ppl: cap 8 -> k 4 on the bge fallback; the root is re-checked on every result)",
    ),
    "src/km/evalx/adapters_live_task.py": (
        S,
        "km-eval live task adapter — one task per call, but the RUNNER fans it out (the F row "
        "above, OI-428 session 106): it declares `fanout_db_on_workers` because `answer` runs "
        "`run_ask` (which persists an answer row), and `prepare_fanout` gives it an api-role pool "
        ">= k + 2; the width is the min cap over the phase's generation endpoint and km-rerank, "
        "km-rerank counted at 2 slots per task under query_mode per_passage_language (session 111 "
        "lane ppl; the root is re-checked on every persisted trace)",
    ),
    "src/km/evalx/goldtool.py": (S, "gold authoring aid; interactive, one call at a time"),
    "eval/tools/w9d_ingress_probe.py": (
        F,
        "session 120 lane FORK (Fable r1 MINOR-3): the W9-D A5 > 125 s gateway INGRESS probe, km.common.llm "
        "generate_verbose with ONE TRANSPORT attempt per call (no 408/524 retry). `single` is one request per extract alias BY REQUIREMENT (CLAUDE.md "
        "'probe any new ingress with a > 125 s single request first'); `loaded` fans out over a ThreadPoolExecutor at "
        "N = the summed extract cap READ from /status (02b A3), so the engines are saturated and the run log prints the "
        "in-flight concurrency target and peak",
    ),
    "eval/tools/embedcap/burst.py": (
        F,
        "session 123 plan EMBEDCAP ROW 3 (lane ec-b): the ingestion embed-engine driver. `burst` runs W "
        "threads per leg through km.common.llm (every call self-admits at /acquire); its DEFAULT width is "
        "the per-engine cap READ from km-dispatch /status via bounded_run.default_width — 1 on each "
        "ingestion embed engine, i.e. SERIAL BY OWNER RULING R-122-24 ('one batch of max-num-seqs in "
        "flight per engine ... not at all a performance concern'), which overrides the OI-390 idle-GPU "
        "rule for these two engines and is NOT a defect; an explicit --width N / cap+N (the B1 "
        "over-subscription) is logged with its reason. `probe-visual` is one request at a time BY DESIGN "
        "(a gate probe: 8 singles, the pre-registered multi-image candidates, one over-window body). The "
        "run log prints driver in-flight and the dispatcher's running/used every second",
    ),
    "scripts/s123/rehearsal_common.py": (
        N,
        "session 123 controller lane ctl: shared helpers of the scripts/s123 rehearsal drivers (DSN guard, the "
        "existing serve-identity reader + serve_guard_canon compare, an in-flight counting wrapper around a "
        "client's OWN httpx transport, a 5 s km-dispatch /status sampler, run-root ledger reader, peak RSS). It "
        "makes no inference call: its one outbound GET is km-dispatch's /status (the admission plane); it joined "
        "the union through km.dispatch.client (control_root) and the text `/v1/models` in its docstring",
    ),
    "scripts/s123/citefail/r4_rehearsal.py": (
        F,
        "session 123 plan CITEFAIL ROW 4 (controller, FOLD s123-pre MINOR-1): the clone rehearsal drives the "
        "PRODUCTION extract stage (ExtractHandler.prepare + commit) on ONE document, whose saturation passes fan "
        "out at the stage's own EXTRACT_FANOUT_K through km.common.llm with a JOB-BOUND DispatchContext — every "
        "request self-admits at /acquire, so the dispatcher's per-engine extract caps bound it (no driver-side "
        "width: the stage's fan-out IS the path rehearsed). The run log prints the forwarded in-flight count "
        "beside the dispatcher's running/used per extract engine every 5 s and the peak. `submit` / `verify` "
        "make no model call (a rerun enqueue and DB reads)",
    ),
    "scripts/s125/bisect/r3_rehearsal.py": (
        F,
        "session 125 plan BISECT row R3 (lane BISECT-R3, a fork of scripts/s123/citefail/r4_rehearsal.py rehearse): the "
        "clone rehearsal of the R-122-17 schema split drives the PRODUCTION extract stage (ExtractHandler.prepare + "
        "commit) on ONE document, whose saturation passes fan out at the stage's own EXTRACT_FANOUT_K through "
        "km.common.llm with a JOB-BOUND DispatchContext — every request self-admits at /acquire, so the dispatcher's "
        "per-engine extract caps bound it (no driver-side width: the stage's fan-out IS the path rehearsed; the split's "
        "singletons run serially on their batch's fan-out thread exactly as in production). Leg R3b's injection "
        "proxy still sends every request to the plane (the answer is discarded). The run log prints the forwarded "
        "in-flight count beside the dispatcher's running/used per extract engine every 5 s and the peak",
    ),
    "scripts/s125/pcov/rehearse.py": (
        F,
        "session 125 plan pcov row 3b (lane PCOV-RH): the clone rehearsal runs the PRODUCTION ingest stage handlers "
        "in process (identify -> parse -> ocr -> figure -> normalize -> langdetect -> chunk; prepare then commit per "
        "stage, NextJobs followed, never enqueued) on three documents, one stage job at a time as one worker would "
        "claim them. Its model calls are the STAGES' own (the ocr stage's page transcription, the figure stage's VLM "
        "fan-out) through km.common.llm with a JOB-BOUND DispatchContext per job — every request self-admits at "
        "/acquire, so the dispatcher's per-engine km-ocr / km-ocr-dots caps bound it and no driver-side width exists "
        "(the stages' own concurrency IS the path rehearsed). The run log prints the forwarded in-flight count beside "
        "the dispatcher's running/used per OCR engine every 5 s and the peak. Its shared rules module "
        "(scripts/s125/pcov/pcov_reading.py) and the row-4c pcov-verify runline (eval/reports/**, outside the "
        "population) make no model call",
    ),
    "scripts/s123/timeout/timeout_rehearsal.py": (
        F,
        "session 123 plan TIMEOUT section 2 (controller, FOLD r10 J4): the live rehearsal L1/L2/L3. L1 fans out through "
        "km.common.llm (every call self-admits at /acquire, job-bound DispatchContext) at widths READ from km-dispatch "
        "/status via bounded_run.default_width: the OCR pages at the km-ocr/km-ocr-dots cap, the claim-plane and "
        "extract-shaped calls at the SUM of the extract engines' caps (free placement spreads them over both); L3 holds "
        "the extract engines at that summed cap for its window. L2 is ONE request per target BY DESIGN (a forced-expiry "
        "probe: 'exactly one forward' is its assertion). The first call of each sub-leg runs on the owner thread (the "
        "beat / first-request record); the run log prints forwarded in-flight beside the dispatcher's running per "
        "engine every 5 s (2 s in L3) and the peak",
    ),
    "eval/tools/oi390_driver_audit.py": (
        N,
        "THIS file: it matches its own third pattern because the pattern is written down in it",
    ),
    "scripts/pus/spike/card_v3.py": (
        N,
        "session 141b: the spike v3 TEST CARD evidence builder; reads committed JSON and greps the spike scripts for "
        "model-plane markers (the ZERO-COST line) — it joined the union through those marker literals; makes no call",
    ),
    "scripts/pus/tc2/tc_pus_2.py": (
        N,
        "session 142 lane pus-pipe (PUS-P3-R1): the TC-PUS-2 fairness instrument, moved unchanged from lane pus-e0's "
        "report folder. It builds the REAL dispatcher in process with an httpx.MockTransport upstream that answers "
        "engine identity probes only; no generation call is made and no engine is reached — it joined the union "
        "through its dispatcher imports",
    ),
    "scripts/s142/file_rows.py": (
        N,
        "session 142 plan step A2 (OI-902): the one-shot registry filer (it appends OI rows to "
        "docs/plans/open-items.md). It imports sys and pathlib only; it joined the union through the text "
        "`km.common.llm.decide()` inside one row's wording, a string literal — makes no call",
    ),
    "scripts/s142/ing1_identity.py": (
        N,
        "session 142 lane ing1-kit (ING-1 identity bracket): per alias of a serving set ONE "
        "km.common.serve_guard.read_reading (the owner's statement + the gateway /model/info route record; "
        "no engine host) and d3's km.common.llm.read_decide_identity + check_decide_identity (R-142-63); the compare "
        "reads files only (serve_guard_canon verify). No completion, no embedding: an identity read, not a driver",
    ),
    "scripts/s142/ing1_serve_acceptance.py": (
        F,
        "session 142 lane ingest-pre (OI-712): the serve-acceptance runline for ingestion sitting ING-1. Its SOAK leg "
        "starts one thread per slot at width = the SUM of the extract engines' [dispatch.engines] caps (Plan.width), "
        "one km.common.llm client per 16 threads as an extract job shares its client, the LONG calls inside that "
        "fan-out; every call self-admits at km-dispatch. A km.toml cap that differs from the RUNNING dispatcher's "
        "FAILS the PRE leg and the load is skipped, and the SOAK is NO READING unless the dispatcher's own tally "
        "reached the cap on every extract engine. Serial BY DESIGN: the three THINKING calls (a property read on an "
        "idle plane before the load) and the --rehearse run (width 1, first plane call only, never an acceptance). "
        "Stub-tested; never run live yet",
    ),
    "eval/tools/ctxrel/__init__.py": (
        N,
        "session 142 lane g804 (OI-804): the package docstring and nothing else — no import, no code; it joined the "
        "union through the text `km.common.llm` in that docstring",
    ),
    "eval/tools/ctxrel/judge.py": (
        F,
        "session 142 lane g804 (OI-804): the judge seam. GatewayJudge.grade runs each batch on a ThreadPoolExecutor "
        "of `width` workers, each call through LLMClient.generate with enable_thinking stated; `width` is a required "
        "argument (refused below 1; the CLI refuses a live run without --width), no serial default. ⚠ What is NOT "
        "true: the width is the OPERATOR's statement of the judge engine's dispatcher cap — it is not read from the "
        "dispatcher (no resolve_fanout_width) and not refused above the running cap; a registry row for that is owed "
        "before the lane's GO packet. Stub-tested (peak in-flight = width); never run live yet",
    ),
    "eval/tools/ctxrel/cli.py": (
        S,
        "session 142 lane g804 (OI-804): the ctxrel CLI; its live branch builds ONE LLMClient and hands ALL plane work "
        "to ctxrel.judge.GatewayJudge.grade, which fans out (F) in the batches run_judging feeds it; it makes no "
        "generate call of its own — one engine-identity read per run, a one-shot",
    ),
    "eval/tools/passrecall/capture.py": (
        N,
        "session 142 lane h-reason (OI-793): not a driver. RecordingLLM is a recording wrapper around the gateway "
        "client — it reads the call's thinking setting off the request body, asks the run's ledger to admit the call "
        "(refused before it is sent when the setting is not the declared one or a ceiling is reached) and forwards "
        "the caller's arguments unchanged; run_unit_output makes ONE call of km.claims.extract.prepare_extract for "
        "one pack item (the stage's own prepare half, with its own within-document fan-out). Stub-tested; never run "
        "live yet",
    ),
    "eval/tools/hversion_d2/drive.py": (
        F,
        "session 142 lane psp-hversion (R-142-120, the OI-303 D2 before/after comparison): one arm, one run of the "
        "extraction suite through the live extraction adapter (production extract_chunks); the items fan out "
        "through km.evalx.runner._predictions on km.common.fanout.run_fanout at the width "
        "passrecall.drive.resolve_extract_width returns (the SUM of the dispatcher's own extract caps; an operator "
        "width may lower it, is refused above it, and a width below 2 is refused). Stub-rehearsed; never run live yet",
    ),
    "eval/tools/passrecall/drive.py": (
        F,
        "session 142 lane h-reason (OI-793): the fan-out driver of the per-pass recall reading. run_reading runs "
        "the units (one pack item in one replicate) on km.common.fanout.run_fanout at the width "
        "campaign.resolve_width returns for [extraction].endpoints — the SUM of the dispatcher's own per-engine caps "
        "(an operator width may lower it and is refused above it; outside the ingestion phase the aliases are not "
        "in the served set and the run is refused). Serial BY DESIGN: the one canary unit that runs alone first "
        "(the stop rule's content gate: if it fails nothing else is started). Stub-tested (peak in-flight = the "
        "caps' sum); never run live yet",
    ),
    "eval/tools/passrecall/cli.py": (
        S,
        "session 142 lane h-reason (OI-793): the passrecall runline. Its live branch builds one LLMClient per unit "
        "and hands ALL generation to passrecall.drive.run_reading, which fans out (F); the only plane reads it "
        "makes itself are the engine-identity reads (one per extract alias at the start and at the end of a run), "
        "one-shots by nature",
    ),
    "eval/tools/fa_ing_probe_pack.py": (
        F,
        "session 142 lane s142-ing2-inst B11 (OI-868 leg L8): the Farsi ingestion-set probes (embed, visual, extract, "
        "OCR, figure) fan out through km.common.bounded_run at resolve_fanout_width's k over the aliases each leg "
        "touches (the embed engines' cap is 1 by rule); max_in_flight_at_submit is written to scored.json",
    ),
    "eval/tools/fa_ocr_route.py": (
        F,
        "session 147 lane s147-oi868 (OI-868 PREREG FA-ING-OCR-KMOCR-r2.2): the route-like km-ocr / km-ocr-dots "
        "leg. Each run fans out through fa_ing_probe_pack.run (km.common.bounded_run) at resolve_fanout_width's k "
        "for the one alias it reads, in two phases (the 24 English units, then the 24 Persian units: the EN gate "
        "and the staging sit between them by rule); its km.common.llm import is OCRResult, for the zero-cost canon "
        "replay. Stub-tested; never run live yet",
    ),
    "scripts/ing2/oi615_marker/trigger_probe.py": (
        S,
        "session 142 lane s142-ing2-inst B9 (OI-615 leg L6, D-164): the start-of-sitting trigger probe — ONE "
        "LLMClient.embed_visual_image call of the planted strip crop, and one shrunk retry only if refused (at most "
        "two requests; a one-shot by nature, nothing to fan out)",
    ),
    "eval/tools/tcfa4/drive.py": (
        F,
        "session 142 lane s142-ing2-inst (TC-FA-4, ING-2 build B3): the fan-out driver of the Farsi prompt A/B. "
        "run_arm runs the items of each leg on km.common.fanout.run_fanout at the width passrecall.drive."
        "resolve_extract_width returns for [extraction].endpoints — the SUM of the dispatcher's own per-engine caps "
        "(an operator width may lower it and is refused above it; outside the ingestion phase the run is refused). "
        "Serial BY DESIGN: the one canary item of the first leg that runs alone first (the content gate). "
        "Stub-tested; never run live yet",
    ),
    "eval/tools/tcfa4/cli.py": (
        S,
        "session 142 lane s142-ing2-inst (TC-FA-4): the runline. Its live branch builds one LLMClient per item and "
        "hands ALL generation to tcfa4.drive.run_arm, which fans out (F); the only plane reads it makes itself are "
        "the engine-identity reads (one per extract alias at the start and end of each leg), one-shots by nature",
    ),
    "eval/tools/tcfa4/launch.py": (
        F,
        "session 142 lane s142-ing2-o8o5 (ING-2 O-8): the TC-FA-4 per-arm launcher. It makes NO model call: each "
        "arm-run is one child `python -m tcfa4.cli run` process (KM_TOML = the arm's km.toml), whose tcfa4.drive "
        "fans out to the SUM of the dispatcher's per-engine caps for [extraction].endpoints (the drive.py row, F). "
        "The children run one after another BY DESIGN: one child already fills every extract engine's cap, so a "
        "second concurrent child would only queue at /acquire; an operator --width is passed through, never set. "
        "Its own zero-cost identity children render prompts and read tomls only. Stub-tested; never run live",
    ),
    "scripts/ing2/kmocr_probe.py": (
        S,
        "session 142 lane s142-ing2-o8o5 (ING-2 O-5, PLANE.15): the km-ocr checkable-answer probe — ONE "
        "production-shape LLMClient.ocr_page call of one synthetic known-text page through the gateway (self-admitted "
        "at /acquire) plus two engine-root reads; a one-shot by nature, nothing to fan out. Stub-tested; ONE "
        "unintended live call at build time (a dead-port root-read test; the dispatcher URL came from the env file), "
        "not a recorded PLANE.15 reading",
    ),
    "eval/tools/d3probe/client.py": (
        F,
        "session 142 lane d3-plumb (inventory D3-PL-7): the session-141 host-direct d3 client RE-POINTED at "
        "LLMClient.decide() — it makes no request of its own. decide_many maps its items on a ThreadPoolExecutor "
        "whose width is fanout_width(workers) = min(workers, km.common.llm.decide_width(...).k): the engine's cap "
        "read from the running dispatcher and from this checkout's dispatcher configuration (the tighter one), 1 "
        "when no cap is known — never the operator's number alone. Kept for the session-141 record scripts' "
        "imports; stub-tested (the pool is built at the cap for workers=16); never run live since the re-point",
    ),
    "eval/tools/d3probe/probe.py": (
        F,
        "session 142 lane d3-plumb (plan lane F-PLUMB item 1): the probe through LLMClient.decide() — four "
        "synthetic cases with checkable answers, mapped on a ThreadPoolExecutor of km.common.llm.decide_width(...).k "
        "workers (the engine's cap; a requested width above it is refused; 1 when no cap is known), inside the "
        "identity bracket decide_reading. --dark sends the calls to the gateway without dispatcher admission, for "
        "the time before lane dispatch-d3 is deployed; the width is then the only bound. Stub-tested (peak "
        "in-flight between 2 and the cap); never run live by its lane",
    ),
    "scripts/ops/probe_endpoints.py": (
        S,
        "session 143 lane s143-probe (PLANE.26, owner request 2026-11-25): the canonical endpoint probe — ONE "
        "synthetic attempt per row, SERIALLY, through the LLMClient method of the name's family (generate / "
        "ocr_page / embed_texts / embed_visual_image / rerank / decide), DARK only (never through the dispatcher) and "
        "never to an ENGINE the dispatcher counts work on (read-only /status re-read per row, names grouped by the "
        "gateway route; BUSY otherwise); an "
        "availability read, nothing to fan out. Stub-tested; run live by its lane",
    ),
    "scripts/ops/long_call_probe.py": (
        F,
        "session 146 lane s146-lprobe (OI-1171, DESIGN-LEGR-VOID-r2 4.2): the long-call plane probe — `run` sends each "
        "wave of 30 synthetic km-extract-1 calls in flight together through km.common.bounded_run (k = the width, "
        "default 30, refused above the dispatcher's cap for the alias), every call self-admitting at /acquire through "
        "LLMClient; k and max_in_flight_at_submit in its TICK / SUMMARY lines; `smoke` is ONE call by design (the "
        "path and the length floor checked once before the waves)",
    ),
}


# ------------------------------------------------------------------ OI-550: the reasons' cites
#: Every ``<file>.py:LINE`` (or ``:LINE`` into the row's OWN file) cite inside a CLASSIFICATION
#: reason, mapped to a code fragment that must appear within ``CITE_WINDOW`` lines of it (OI-550,
#: owner R-118-20). Before this, the FILED rows' cites were checked by nothing — the delegating-S
#: pin skips FINDINGS — so ``dev_adjudicate.py``'s ``:1099`` loop and ``:700`` generate_verbose
#: survived several sessions green after the code moved. A cite with no anchor here, an anchor no
#: reason cites, a missing file, a line past EOF, or an anchor that has drifted out of the window is
#: a problem (``cite_problems``). A ``@<sha>`` suffix pins the cite to that commit (read through
#: ``git show``) instead of the working tree. A bare ``:N`` counts only after whitespace or ``(``,
#: so ``127.0.0.1:4199`` (a port) is not a cite.
CITE_ANCHORS: dict[str, str] = {
    "eval/tools/dev_adjudicate.py:1220": "range(0, len(cands), args.batch_size)",
    "eval/tools/dev_adjudicate.py:808": "llm.generate_verbose",
    "eval/tools/dev_adjudicate.py:1497-1498": "retired-but-runnable",
    "eval/tools/model_validator/surge_leg.py:150": "grading_leg(",
    "eval/tools/adjudication_candidate_loop.py:769": "run_campaign(",
    "eval/tools/adjudication_slice_run.py:475": "run_campaign(",
    "scripts/embed-invariance-sweep.py:92": "[SENTINEL] + FILLER",
    "src/km/cli/adjudicate.py:826": "run_campaign(",
}
CITE_WINDOW = 2

_FULL_CITE = re.compile(r"([A-Za-z0-9_./-]+\.py):(\d+)(?:-(\d+))?(?:@([0-9a-f]{7,40}))?")
_BARE_CITE = re.compile(r"(?:(?<=[\s(])|^):(\d+)(?:-(\d+))?(?:@([0-9a-f]{7,40}))?")


def row_cites(path: str, why: str) -> list[tuple[str, str, int, int, str | None]]:
    """``(key, file, lo, hi, sha)`` for every line cite in one reason; ``key`` is the
    ``CITE_ANCHORS`` key (``file:lo`` or ``file:lo-hi``, without the sha)."""
    out: list[tuple[str, str, int, int, str | None]] = []
    for m in _FULL_CITE.finditer(why):
        rel, lo, hi, sha = m.group(1), int(m.group(2)), m.group(3), m.group(4)
        out.append((m.group(0).split("@")[0], rel, lo, int(hi) if hi else lo, sha))
    for m in _BARE_CITE.finditer(why):
        lo, hi, sha = int(m.group(1)), m.group(2), m.group(3)
        key = f"{path}:{lo}" + (f"-{hi}" if hi else "")
        out.append((key, path, lo, int(hi) if hi else lo, sha))
    return out


def _file_lines(repo: Path, rel: str, sha: str | None) -> list[str] | None:
    if sha is None:
        target = repo / rel
        if not target.is_file():
            return None
        return target.read_text(encoding="utf-8").splitlines()
    proc = subprocess.run(
        ["git", "show", f"{sha}:{rel}"], cwd=repo, capture_output=True, text=True, check=False
    )
    return proc.stdout.splitlines() if proc.returncode == 0 else None


def cite_problems(
    classification: dict[str, tuple[str, str]] | None = None,
    anchors: dict[str, str] | None = None,
    repo: Path = REPO,
) -> list[str]:
    """Every stale, unanchored or unresolvable line cite in the classification reasons."""
    table = CLASSIFICATION if classification is None else classification
    anchor_map = CITE_ANCHORS if anchors is None else anchors
    problems: list[str] = []
    used: set[str] = set()
    for path, (_cls, why) in sorted(table.items()):
        for key, rel, lo, hi, sha in row_cites(path, why):
            used.add(key)
            anchor = anchor_map.get(key)
            if anchor is None:
                problems.append(f"{path}: cite {key} has no CITE_ANCHORS entry")
                continue
            lines = _file_lines(repo, rel, sha)
            if lines is None:
                problems.append(f"{path}: cite {key} names a file that does not exist")
                continue
            if lo < 1 or hi > len(lines) or hi < lo:
                problems.append(f"{path}: cite {key} is outside the file ({len(lines)} lines)")
                continue
            window = "\n".join(lines[max(0, lo - 1 - CITE_WINDOW) : hi + CITE_WINDOW])
            if anchor not in window:
                problems.append(
                    f"{path}: STALE cite {key} — {anchor!r} is not within {CITE_WINDOW} lines of it"
                )
        for shape in unparsed_cite_shapes(why):
            if (path, shape) not in SNIFF_ALLOW:
                problems.append(
                    f"{path}: line-reference-shaped text {shape!r} is not a cite the pin can check — write "
                    "it as <file>.py:N (or :N into this row's file), or list it in SNIFF_ALLOW"
                )
    for key in sorted(set(anchor_map) - used):
        problems.append(f"CITE_ANCHORS entry {key} is cited by no reason")
    return problems


#: Fable r1 MINOR-1 (session 136): a line reference written in a shape ``row_cites`` cannot parse would pass the pin
#: UNREAD — "line 808", ":L808", a non-.py file cite (``deploy.sh:12``), or a ``:NN`` the bare-cite rule skipped
#: (not after whitespace / ``(``). Each such shape in a reason is a problem unless listed here as (row path, text).
#: An IPv4 ``host:port`` is not a line reference and is ignored.
SNIFF_ALLOW: frozenset[tuple[str, str]] = frozenset()
_SNIFF = re.compile(
    r"\blines? \d+(?:-\d+)?"
    r"|[A-Za-z0-9_./-]+\.(?:sh|sql|toml|md|txt|ts|tsx|json|yaml|yml|out|tsv):L?\d+"
    r"|:L\d+"
    r"|:\d{2,}"
)
_IP_PORT = re.compile(r"\d+\.\d+\.\d+\.\d+:\d+")


def unparsed_cite_shapes(why: str) -> list[str]:
    """Line-reference-shaped text in ``why`` that ``row_cites`` does NOT parse (its two cite forms and every IPv4
    ``host:port`` are blanked first)."""
    blanked = why
    for rx in (_FULL_CITE, _BARE_CITE, _IP_PORT):
        blanked = rx.sub(lambda m: " " * len(m.group(0)), blanked)
    return [m.group(0) for m in _SNIFF.finditer(blanked)]


def audit(repo: Path = REPO) -> dict:
    live = union(repo)
    tabled = set(CLASSIFICATION)
    rows = []
    for path in sorted(live & tabled):
        cls, why = CLASSIFICATION[path]
        rows.append({"path": path, "class": cls, "why": why})
    return {
        "patterns": list(PATTERNS),
        "roots": list(ROOTS),
        "exclusions": list(EXCLUSIONS),
        "findings": list(FINDINGS),
        "n_union": len(live),
        "n_classified": len(rows),
        "missing_from_table": sorted(live - tabled),
        "stale_in_table": sorted(tabled - live),
        "by_class": {c: sum(1 for r in rows if r["class"] == c) for c in (W, F, S, N)},
        "rows": rows,
    }


def render_md(data: dict) -> str:
    lines = [
        "# OI-390 (3) — every other model-plane driver, classified",
        "",
        f"Population: the UNION of three enumerations over `{'`, `'.join(data['roots'])}` "
        f"(`--include=*.py`) — **{data['n_union']} files**.",
        "",
    ]
    for pattern in data["patterns"]:
        lines.append(f"    grep -rlE '{pattern}' {' '.join(data['roots'])} --include=*.py")
    lines += [
        "",
        "An import grep alone finds 72 and misses every driver with its own `httpx` client — the "
        "E6 validator arms among them. That is why the third pattern exists (round-1 MAJOR-3).",
        "",
        "**What the enumeration does NOT cover**, stated rather than left to be discovered:",
        "",
    ]
    lines += [f"* `{x}`" for x in data["exclusions"]]
    lines += [
        "",
        "| class | meaning | n |",
        "|---|---|---|",
        f"| W | a `km-workers@` pipeline stage | {data['by_class']['W']} |",
        f"| F | a driver that fans out to the per-engine cap | {data['by_class']['F']} |",
        f"| S | a driver that is serial, with the reason it must be | {data['by_class']['S']} |",
        f"| N | not a driver (the plane, the primitives, the stubs, census tools) | {data['by_class']['N']} |",
        "",
        "| file | class | why |",
        "|---|---|---|",
    ]
    for row in data["rows"]:
        lines.append(f"| `{row['path']}` | **{row['class']}** | {row['why']} |")
    lines += [
        "",
        "## Findings FILED (not fixed — none of these files is lane A's)",
        "",
        "* **`src/km/evalx/adapters_live_{retrieval,task}.py`** were serial with no reason that "
        "survives inspection (OI-428). ⚠ PARTLY FIXED in W8-4 session 102: the serial loop this "
        "row used to name — `src/km/evalx/runner.py:424-432` — became `_predictions` with a "
        "`--fanout-k` map through `run_fanout`, and the EXTRACTION adapter declares "
        "`fanout_safe`. FIXED for retrieval and task in session 106 (lane Q): they declare "
        "`fanout_db_on_workers` and the runner maps them through `bounded_run` "
        "(`db_on_workers=True`, api-role pool >= k + 2) at the min dispatcher cap by default — "
        "no longer findings. The resolution/contradiction half of `adapters_live_claims.py` "
        "stays FILED.",
        "* **`eval/tools/dev_adjudicate.py`** drives `llm.generate_verbose` (`:808`) from its own "
        "serial batch loop (`:1216`) and calls `run_campaign` NOWHERE (grep: 0 hits), so it "
        "inherits no fan-out. Its own comment calls it retired-but-runnable. Filed, not revived. "
        "⚠ This row previously read 'delegates to run_campaign', which was false.",
        "",
        "Every OTHER `S` row either states the property that makes serialisation the measurement "
        "(a cache probe, a held-load soak, the batch-invariance sweep, an ordered replay) or names "
        "the delegating call site by `file:line` — and the pin test checks that, not merely that a "
        "reason is long enough.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", type=Path)
    ap.add_argument("--md", type=Path)
    args = ap.parse_args()
    data = audit()
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.md:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(render_md(data), encoding="utf-8")
    print(
        f"union={data['n_union']} classified={data['n_classified']} "
        f"missing={len(data['missing_from_table'])} stale={len(data['stale_in_table'])}"
    )
    for path in data["missing_from_table"]:
        print(f"  MISSING from the table: {path}")
    for path in data["stale_in_table"]:
        print(f"  STALE in the table: {path}")
    cites = cite_problems()
    print(f"cite_problems={len(cites)}")
    for problem in cites:
        print(f"  CITE: {problem}")
    return 1 if (data["missing_from_table"] or data["stale_in_table"] or cites) else 0


if __name__ == "__main__":
    sys.exit(main())
