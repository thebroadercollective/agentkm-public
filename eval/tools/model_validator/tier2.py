"""E6 Tier 2 — regression packs orchestration (Task 7, design §2.4).

Tier 2 asks "does the candidate still do the job?" on the frozen packs the repo already
has, and it is deliberately mostly ORCHESTRATION: the extraction / resolution /
contradiction suites are run by ``km-eval`` itself, so the arm is measured by the same
harness that gates production rather than by a probe written for this sitting.

Five legs, each writing one file under ``<arm>/tier2/``:

* ``suites`` — ``km-eval run --suite S --adapter live`` for extraction, resolution and
  contradiction. **Never ``--write-gates``**: a validator arm must not be able to move
  ``km.strata_gates`` and change what production treats as advisory. Engine identity and
  placement are read BEFORE and AFTER every suite; a change between the two means the
  serve moved mid-measurement and the suite's numbers are stamped ``voided: true`` rather
  than quietly reported.
* ``stability`` `[M8]` — the OI-69-tolerant determinism reading. Byte parity is an invalid
  gate, so this is a Jaccard over per-item assertion keys from two independent extraction
  passes, read through `km.evalx.saturation.assertion_set_stability_gate`. **No gate is
  written** — the GateResult is used purely as the arithmetic + threshold, and the reading
  lands in ``stability.json``.

  Each pass runs as ONE cap-8 self-load pool (`M3`, width = 8 x served extract engines) with
  every unit appended to ``tier2/stability/raw.jsonl`` as it completes, so an interrupted leg
  resumes instead of re-paying for it — and, more importantly, so the number is taken under
  the same load posture as every other leg rather than serially at concurrency 1. Engine
  identity is read before and after EACH pass; a move between them voids that pass.

  TWO keys are computed `M4`: ``jaccard_shipped`` (`km.claims.resolve._text_assertion_key`,
  the 32-char span bucket — THE BAR, because it is the key production's vote counting uses)
  and ``jaccard_strict`` (`_strict_proxy_key`, which carries the fact's identity instead of
  its span). Their divergence is the OI-80 over-merge monitor carried into this leg: a
  shipped Jaccard sitting above the strict one is two different facts sharing one span
  bucket. Only the shipped number is compared against ``tau_stability``.

  Why the adapter is driven directly rather than the suite run twice: ``write_report``
  persists an ``EvalReport`` of ``SuiteScores`` — suite metrics and per-stratum metrics
  with confusion-matrix details (report.py:184, scoring/__init__.py:25) — and NO per-item
  predictions. Two reports therefore cannot be diffed at item level, so the plan's second
  path applies: `LiveExtractionClaimAdapter.extract` is called over the gold passages
  twice, which is the same production ``extract_chunks`` call the suite makes.
* ``realcorpus`` — `model_validator.realcorpus_leg`.
* ``ocr`` — `model_validator.ocr_arm`.
* ``throughput`` `[m3]` — THE loaded decode reading: ``width`` concurrent 1,024-token
  generations, where width is 8 x served engines — THE CAP, never 2x it `M8`. Reported as
  aggregate tokens/s, p50/p95 latency and — the number that matters —
  ``per_stream_tps_min`` against ``min_decode_tps``. Tier 0's smoke is solo and unloaded; a
  serve can pass it and still miss the floor under load, which is what actually decides
  whether a document finishes inside the gateway timeout.
* ``task`` — WINDOW 2 ONLY `[B2]`, implemented but never dry-run in window 1: the
  retrieval-plane stack is not served during the ingestion window, so running it here
  would measure a dead endpoint.

``--limit`` on every leg is a PREFIX SLICE of the pack, not a sample `m3`: it exists for the
dry runs, and a limited run is never evidential.

**Answer capture** `[OPEN-4]`, session 86: ``km-eval``'s persisted report carries suite and
stratum metrics, never per-item answers (report.py:184) — so the answers are read BACK from the
database the leg just wrote, which is the one place the EMITTED text exists. `capture_leg_answers`
reads ``km.answers`` joined to ``km.retrieval_traces`` on the clone DSN, matches each row to a
pack question by its query TEXT (no question id is persisted anywhere) and hands
`language_policy_count` its ``{item_id, query_language, answer}`` rows; the fastText reading
(`km.ingest.langdetect.predict_top_label`) is recorded BESIDE it as ``witness`` and is never the
gate — D-IMPL-191 admits only a non-model mechanism behind a zero-tolerance rule (PREREG-e6-w2
§4.3). The ``query_language`` compared against is the PACK's declared language, not
``retrieval_traces.query_language`` and not ``answers.answer_language``.
``retrieval_traces.query_language`` IS the router's reading, and a bar read off it is the router
agreeing with itself (§4.3 (b)); the router's reading is recorded as a divergence count instead.
``answers.answer_language`` was, for a composed answer, a copy of that router reading until
session 116 (OI-545): since P14 (lane SW3, merge ``78d809692``, deployed deploy-80) it stores the
language read off its DELIVERED text (``km.retrieval.ask.delivered_answer_language`` — fastText
lid.176's top label at >= ``ANSWER_LANG_MIN_CHARS`` characters and qlang's confidence floor, else
the query language marked ``assumed``), and an empty-selection answer stores its template's
language. The composed value is a MODEL reading with a router fallback, not a non-model
mechanism, so the column is kept beside the reading as ``answer_language_field``, never gated on.

The read is bounded, never indexed-by-assumption `MINOR-6`: ``km.answers`` has ONE index,
``answers_trace_idx (trace_id)``, and the live task adapter does not expose the trace ids it
minted (``LiveTaskAdapter.answer`` calls ``run_ask`` without ``trace_cb``, and ``km-eval`` runs in
a SUBPROCESS besides), so this is a bounded scan of the clone's small ``answers`` table under
``SET TRANSACTION READ ONLY`` + ``SET LOCAL statement_timeout`` + a conservative ``work_mem``,
``ORDER BY created_at DESC LIMIT`` twice the pack size (OI-201). Capture still records
``status: "not_measured"`` — with the reason — whenever no row matched: a leg that quietly
reported ``mismatches: 0`` over zero answers would be the worst of the three options.
"""

# OI-487 EXACT-KEY (session 108): the stability key (_assertion_keys / _text_assertion_key: offsets bucketed to 32 chars +
# modality/polarity) compares an LLM run with itself at span granularity (eval E11); stability_jaccard
# must be re-derived through a semantic arm or declared report-only before any NEW E6 window.
# Register: eval/OI487-EXACT-KEY-REGISTER.txt row(s) E11e. OI-487 EXACT-KEY end

from __future__ import annotations

import argparse
import json
import os
import shlex
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from extract_engines import extract_alias_csv

from km.common.llm import thinking_kwargs
from km.retrieval.coverage import answer_body
from model_validator import REPO_ROOT
from model_validator.arms import (
    W2_SERVING_PIN_ALIASES,
    bars_path_for,
    load_arm,
    read_serving_pin,
    stamp,
)
from model_validator.arms import (
    _pin_norm as pin_norm,
)
from model_validator.common import (
    DEFAULT_WINDOW,
    LOAD_NOTE,
    NO_CACHE,
    TRUST_W2,
    W2_RETRIEVAL,
    WINDOWS,
    RunPaths,
    default_width,
    engine_identity,
    open_raw_log,
    placement,
    redact_dsn,
    self_load,
    utc_now,
    write_json,
)

__all__ = [
    "ANSWER_READBACK_LIMIT_FACTOR",
    "ANSWER_READBACK_STATEMENT_TIMEOUT",
    "ANSWER_READBACK_WORK_MEM",
    "DEFAULT_SUITES",
    "LEGS",
    "SURGE_DEFAULT_K",
    "W1_LEGS",
    "W1_ONLY_LEGS",
    "W2_LEGS",
    "W2_REAL_GOLD_REL",
    "TASK_ADAPTER_USER_ID",
    "TaskDsnRefused",
    "capture_leg_answers",
    "check_task_dsn",
    "check_w2_gold_root",
    "default_legs",
    "fetch_answer_rows",
    "language_policy_count",
    "language_policy_witness",
    "load_task_questions",
    "resolve_min_decode_tps",
    "run_suites",
    "run_task_leg",
    "stability",
    "task_dsn_database",
    "throughput",
]

DEFAULT_SUITES = ("extraction", "resolution", "contradiction")
LEGS = ("suites", "stability", "realcorpus", "ocr", "throughput", "task", "surge")

#: The window-1 default: everything except ``task``, whose stack is not served then.
W1_LEGS = ("suites", "stability", "realcorpus", "ocr", "throughput")

#: The legs window 2 ADMITS, and its ``--legs`` default (w2 whole-path audit rows 1 and 2,
#: session 88 lane T4). Every other leg in `LEGS` measures the EXTRACTION (or OCR) plane, which
#: is not served while the machine carries the retrieval/generation set: `suites` runs
#: `DEFAULT_SUITES` = (extraction, resolution, contradiction) with ``--adapter live``, whose
#: adapter calls ``extract_chunks`` -> ``km-extract-*`` -> the dispatcher's 409 "engine not
#: served". None of those legs BURNS model time on a dead engine — they stamp ``ok: false``
#: bodies whose `[tier2]` rows then WITHHOLD the whole window-2 render, which is worse: a leg
#: that could not run reads as a leg that failed.
W2_LEGS = ("task", "surge")

#: What each refused leg TOUCHES. The refusal names the plane rather than the leg, because
#: "not a window-2 leg" sends an operator looking for a flag and the fact is that the engine
#: is not served at all.
W1_ONLY_LEG_PLANE: dict[str, str] = {
    "suites": (
        "the EXTRACTION plane — `km-eval run --suite {extraction,resolution,contradiction} "
        "--adapter live` calls extract_chunks -> [extraction].endpoints (km-extract-1/2)"
    ),
    "stability": "the EXTRACTION plane — two self-loaded extraction passes over the pack",
    "realcorpus": "the EXTRACTION plane — a self-loaded extraction pass over the real corpus",
    "ocr": "the OCR plane — km-ocr, served with the ingestion set",
    "throughput": "the EXTRACTION plane — a loaded decode reading on km-extract-1",
}

#: The legs `W2_RETRIEVAL` refuses: `LEGS` minus `W2_LEGS`, derived so a new leg cannot be
#: added to one list and forgotten in the other.
W1_ONLY_LEGS = tuple(leg for leg in LEGS if leg not in W2_LEGS)

#: How the ONE window-2 retrieval reading is taken — named in the refusal, because the reason
#: `suites` is refused is not that retrieval is unmeasurable here (audit rows 1/3).
W2_RETRIEVAL_RUNLINE = (
    "km-eval run --suite retrieval --adapter live --gold eval/real/gold --prereg <PREREG>"
)

#: The ONLY gold root window 2 may score against (OI-341). `eval/gold` is the Wave-2 SYNTHETIC
#: pack whose anchor documents are NOT in `[intake].manifest_path`, so a live run against the
#: real corpus scores a loud ``0.0000`` that means "no gold", never "no recall".
W2_REAL_GOLD_REL = "eval/real/gold"


def default_legs(window: str) -> tuple[str, ...]:
    """The ``--legs`` default for ``window``.

    A bare ``tier2 --window w2-retrieval`` used to inherit `W1_LEGS` — five legs against
    engines that are not served (audit row 2) — so the default is resolved per window rather
    than baked into the parser. ``--legs`` is still what an operator states explicitly; this is
    only what an omission means.
    """
    return W2_LEGS if window == W2_RETRIEVAL else W1_LEGS


def refuse_w1_only_legs(legs: list[str], window: str) -> str:
    """The refusal text for any `W1_ONLY_LEGS` named on `W2_RETRIEVAL`, or ``""``."""
    if window != W2_RETRIEVAL:
        return ""
    refused = [leg for leg in legs if leg in W1_ONLY_LEGS]
    if not refused:
        return ""
    lines = [
        f"tier2: the {'/'.join(refused)} leg(s) cannot run on --window {W2_RETRIEVAL}: this "
        f"window serves the retrieval/generation set, and window 2 admits {list(W2_LEGS)} only "
        "[w2 whole-path audit rows 1-2]"
    ]
    for leg in refused:
        lines.append(f"  - {leg}: {W1_ONLY_LEG_PLANE[leg]}")
    lines.append(
        "  A refused leg does not burn model time — it stamps `ok: false` bodies whose "
        "[tier2] rows then WITHHOLD the whole render, which reads as a leg that FAILED."
    )
    lines.append(f"  The window-2 retrieval reading is taken standalone: {W2_RETRIEVAL_RUNLINE}")
    return "\n".join(lines)


def _configured_gold_root(cfg: Any) -> Path | None:
    """km.toml ``[eval].gold_root`` — what `km-eval` uses when no ``--gold`` is passed.

    Read HERE rather than left to the subprocess (`km.evalx.cli._gold_root`) so the refusal
    can see the value an OMITTED flag resolves to. A config shape this cannot read returns
    None, which `check_w2_gold_root` treats as "nothing to refuse": a refusal that fired on a
    config-reading accident would be worse than the one it is guarding.
    """
    toml = getattr(cfg, "toml", None)
    if not isinstance(toml, dict):
        return None
    configured = (toml.get("eval") or {}).get("gold_root")
    return Path(str(configured)) if configured else None


def resolve_gold_root(gold_root: Path | None, cfg: Any) -> Path | None:
    """The ONE absolute gold root every reader on the task path uses (round 1, MAJOR-2).

    ``--gold`` if given, otherwise km.toml ``[eval].gold_root``; a relative value resolves
    against `REPO_ROOT`, never the CWD, because that is where both packs live and the two
    downstream readers disagree about the CWD (`km-eval` hands an explicit ``--gold`` through
    as written; `load_task_questions` opens it directly). None only when the config carries no
    root at all, which `check_w2_gold_root` treats as "nothing to refuse".
    """
    if gold_root is None:
        gold_root = _configured_gold_root(cfg)
    if gold_root is None:
        return None
    p = Path(gold_root)
    return (p if p.is_absolute() else REPO_ROOT / p).resolve()


def check_w2_gold_root(
    gold_root: Path | None, *, window: str, allow_synthetic: bool = False
) -> str | None:
    """The refusal text for a SYNTHETIC gold root on window 2, or ``None`` (audit rows 5/10).

    ``gold_root`` is the EFFECTIVE root — the caller resolves ``--gold``'s absence against
    km.toml ``[eval].gold_root`` first, because the default IS the synthetic pack and a
    refusal that only fires on an explicit flag would never fire at all.
    """
    if window != W2_RETRIEVAL or allow_synthetic or gold_root is None:
        return None
    real = (REPO_ROOT / W2_REAL_GOLD_REL).resolve()
    resolved = Path(gold_root)
    resolved = (resolved if resolved.is_absolute() else REPO_ROOT / resolved).resolve()
    if resolved == real or real in resolved.parents:
        return None
    return (
        f"tier2: --gold {resolved} is not under {real} — on --window {W2_RETRIEVAL} the task "
        "and retrieval suites must score the REAL pack. `eval/gold` is the Wave-2 SYNTHETIC "
        "gold whose anchor documents are not in [intake].manifest_path (OI-341): run live "
        "against the real corpus it scores a loud 0.0000 that means 'no gold', not 'no "
        "recall', and km-eval's membership pre-flight exits 3. Pass --gold "
        f"{W2_REAL_GOLD_REL} (the km.toml default is the synthetic pack, so passing nothing "
        "is the same mistake), or --allow-synthetic-gold to say you mean it."
    )


#: The surge grading leg's default fan-out (plan §4.1). Defined HERE and imported by
#: `surge_leg` rather than the other way round: `surge_leg` imports this module's refusals,
#: so the constant has to live on the side of the cycle that does not need the other.
SURGE_DEFAULT_K = 8

#: The generation used for the loaded throughput reading. 1,024 tokens is long enough
#: that prefill and connection setup stop dominating the per-stream rate, short enough
#: that a full width of them is a few minutes rather than a serving window.
_TPS_PROMPT = (
    "Write a detailed technical description of the TCP three-way handshake, congestion "
    "control, and retransmission behaviour. Be thorough and specific."
)
_TPS_TOKENS = 1024


# ------------------------------------------------------------------ identity fencing


def _read_serving_pin() -> tuple[dict[str, list[str]], dict[str, Any]]:
    """The `[OPEN-10]` serving pin, read by `arms.read_serving_pin` — the ONE reader.

    `arm-register` (`arms.py`) and tier 0's window-2 form (`tier0.w2_serving_read`) make the
    SAME read, and this module calls it rather than deriving a third: a fence that read the
    plane differently from the record it fences could say "the serve did not move" about a
    stack the arm record describes differently. Module-level so a test can replace it.
    """
    return read_serving_pin()


def _fence(dispatch_url: str | None, *, window: str | None = None) -> dict:
    """The serving fingerprint a leg is measured under.

    WINDOW-GATED (Task 1c). On window 1 this is the dispatcher's extract-only identity map
    plus placement, unchanged: `km-dispatch` knows which weights each extract engine serves,
    so it IS the identity source there.

    On `W2_RETRIEVAL` that map is ``{}`` BY DESIGN (it is extract-only, `server.py`), so the
    window-1 fence over the retrieval/generation stack is empty, `_fence_present` is false and
    every w2 leg refuses — which is exactly what the first `tier2 --legs suites` on the
    registered incumbent did. The identity source for a generation window is the `[OPEN-10]`
    SERVING PIN: per alias, the gateway's ``/model/info`` names the engine and that engine's
    ``/v1/models`` names the weights it serves. It is added to the fence dict (normalised by
    `arms._pin_norm`, so the comparison is order-insensitive), and the dispatcher map and
    placement stay in it — a dispatcher that goes dark MID-LEG, or placement flipping to
    affinity, still voids a window-2 reading. A dispatcher dark on BOTH reads is not a void
    (the two fences compare equal); `_fence_present` refuses that case instead (round-1
    MINOR-1).
    """
    fence: dict[str, Any] = {
        "engine_identity": engine_identity(dispatch_url),
        "placement": placement(dispatch_url),
    }
    if window == W2_RETRIEVAL:
        pin, _source = _read_serving_pin()
        fence["serving_pin"] = pin_norm(pin)
    return fence


def _fence_is_w2(fence: dict) -> bool:
    """Is this a window-2 fence? Read off the fence itself, never a second window argument.

    The presence of the ``serving_pin`` key IS the window form, so `_fence_present`,
    `_require_fence` and the body keys cannot disagree with `_fence` about which fence they
    were handed — a before/after pair taken in one form is read in that form.
    """
    return "serving_pin" in fence


def _fence_present(fence: dict) -> bool:
    """Did the identity source for this window actually answer? `M2`

    ``engine_identity`` is ``{}`` both when ``--dispatch-url`` is empty and when the
    dispatcher is dark, and an empty fence compares equal to an empty fence — so an unfenced
    run reports ``voided: false`` for a serve that could have been swapped mid-suite. That is
    a silent degradation, so it is named in every body and refused on a real run.

    On a WINDOW-2 fence the dispatcher map is empty by design, so the WEIGHTS half of presence
    rests on the pin, and FAIL-CLOSED: every one of `arms.W2_SERVING_PIN_ALIASES` must name
    weights. A partial pin is a partial description of the stack that answered (the same rule
    `arm-register`'s `w2_arm_refusal` applies), and an alias that answered with nothing would
    otherwise compare equal to itself before and after while its engine was swapped underneath
    the leg.

    The DISPATCHER half is still required (round-1 MINOR-1): ``placement`` is None only when
    `common.dispatch_snapshot` came back empty, i.e. the dispatcher is dark — and dark on BOTH
    reads compares equal to itself, so admitting it would be the very silent degradation this
    function exists to refuse, on a window where w1 refuses it.
    """
    if _fence_is_w2(fence):
        pin = fence.get("serving_pin") or {}
        if fence.get("placement") is None:
            return False
        return bool(pin) and all(pin.get(alias) for alias in W2_SERVING_PIN_ALIASES)
    return bool(fence.get("engine_identity"))


def _require_fence(fence: dict, *, allow_unfenced: bool) -> None:
    """A real run refuses an empty fence; ``--allow-unfenced`` is for dry runs only `M2`."""
    if _fence_present(fence) or allow_unfenced:
        return
    if _fence_is_w2(fence):
        pin = fence.get("serving_pin") or {}
        missing = [alias for alias in W2_SERVING_PIN_ALIASES if not pin.get(alias)]
        if fence.get("placement") is None:
            raise SystemExit(
                "tier2: the dispatcher did not answer — window 2's fence is the [OPEN-10] "
                "serving pin AND the dispatcher's placement, and a dispatcher dark on both "
                "reads compares equal to itself, so a placement flip under the leg would read "
                "as 'not voided'. Pass --dispatch-url (or set KM_DISPATCH_URL) and check that "
                "km-dispatch is up, or pass --allow-unfenced for a DRY RUN whose numbers are "
                "not evidential."
            )
        raise SystemExit(
            f"tier2: no serving pin for {missing} — window 2's identity is the [OPEN-10] "
            f"SERVING PIN (arms.read_serving_pin over {list(W2_SERVING_PIN_ALIASES)}), not "
            "the dispatcher's engine_identity map, which is extract-only and empty in the "
            "retrieval phase. Without weights for every alias the before/after fence would "
            "be a partial description of the stack and a mid-leg serve move would read as "
            "'not voided'. Check that KM_LLM_BASE_URL / KM_LLM_API_KEY are exported in THIS "
            "shell (the pin is read from the gateway's /model/info and each engine's "
            "/v1/models) and that the retrieval/generation engines are actually served — or "
            "pass --allow-unfenced for a DRY RUN whose numbers are not evidential."
        )
    raise SystemExit(
        "tier2: no engine identity from the dispatcher — the before/after fence would be "
        "empty and a mid-suite serve move would read as 'not voided'. Pass --dispatch-url "
        "(or set KM_DISPATCH_URL), or --allow-unfenced for a DRY RUN whose numbers are not "
        "evidential."
    )


def _voided(before: dict, after: dict) -> bool:
    """Did the serve move under the measurement?

    Weights swapped mid-suite, an engine dropping out, or placement flipping to affinity
    all mean the numbers describe two different stacks averaged together. That is not a
    failing arm — it is a VOID one, and saying so is the whole point of reading twice.

    The comparison is over the WHOLE fence dict, so on window 2 a serving pin that moved
    between the two reads voids the leg exactly as a dispatcher identity change does.
    """
    return before != after


def _pin_matches_record(fence: dict, record: Any) -> bool | None:
    """Is the stack this fence describes the one the ARM RECORD was registered under?

    None on a window-1 fence (there is no pin to compare). On window 2: False when the record
    carries no pin at all — "not recorded" is never "agreed" — and otherwise the `_pin_norm`
    comparison `arm-register` and tier 0's `tier0_pin_matches_arm_record` already make.
    """
    if not _fence_is_w2(fence):
        return None
    recorded = getattr(record, "serving_pin", None)
    if not recorded:
        return False
    return pin_norm(recorded) == (fence.get("serving_pin") or {})


def _require_pin_matches_record(fence: dict, record: Any, *, allow_unfenced: bool) -> None:
    """Refuse a window-2 leg whose serve is NOT the serve its arm was registered under.

    Round-1 MAJOR-1, and today's exact incident class. In window 2 both arms are served under
    the SAME production aliases — swapping `km-generate` IS the experiment — so nothing in the
    fence itself says WHICH arm answered: a `tier2 --legs task --arm incumbent` run while the
    candidate is served reads `fence_present: true`, `voided: false`, and lands a leg attributed
    to the wrong arm. The dispatcher's map made this moot on window 1; on window 2 the only
    machine carrier of "which weights" is the pin, and the arm record already holds the one this
    arm registered under (`arms.ArmRecord.serving_pin`, written by `arm-register` from the same
    `read_serving_pin`).

    So the door is the same comparison tier 0 makes, at every leg, BEFORE any plane call. Refused
    fail-closed: a record with NO pin cannot be checked, and an unverifiable attribution is the
    thing this refuses. ``--allow-unfenced`` stands it down with the rest of the fence — that
    posture is a DRY RUN whose numbers are not evidential.
    """
    if not _fence_is_w2(fence) or allow_unfenced:
        return
    if _pin_matches_record(fence, record) is True:
        return
    arm = f"{getattr(record, 'window', '?')}/{getattr(record, 'arm', '?')}"
    recorded = getattr(record, "serving_pin", None)
    if not recorded:
        raise SystemExit(
            f"tier2: the arm record {arm} carries no serving pin, so this leg cannot be shown "
            "to have run on the serve the arm was registered under. In window 2 both arms are "
            "served under the SAME aliases, so the pin is the only thing that says which "
            "weights answered — an unpinned record makes every number on this leg "
            "unattributable. Re-register the arm (arm-register reads the pin from the gateway "
            "and the engines), or pass --allow-unfenced for a DRY RUN whose numbers are not "
            "evidential."
        )
    raise SystemExit(
        f"tier2: the serve MOVED since {arm} registered — this leg would be attributed to an "
        f"arm it did not run on. The arm record was registered on "
        f"{pin_norm(recorded)} and the plane is now serving "
        f"{fence.get('serving_pin') or {}}. In window 2 both arms answer on the same aliases, "
        "so a leg run under the other arm's weights reads fenced and un-voided and is still "
        "the wrong arm's number. Serve this arm's weights again, or register the serve that is "
        "up as its own arm — or pass --allow-unfenced for a DRY RUN whose numbers are not "
        "evidential."
    )


def _fence_source_for_window(window: str | None) -> str:
    """Which read identifies the stack on this window — the ONE place the mapping lives."""
    return "serving_pin" if window == W2_RETRIEVAL else "dispatcher"


def _fence_source(fence: dict) -> str:
    """The same mapping, read off a fence that has already been taken."""
    return _fence_source_for_window(W2_RETRIEVAL if _fence_is_w2(fence) else None)


def _fence_body(before: dict, after: dict, record: Any = None) -> dict:
    """The fence keys a leg body carries BESIDES its ``identity_before``/``identity_after``.

    ``fence_source`` always, so a reader never has to infer the window form from the shape of
    a nested dict. ``serving_pin_before``/``serving_pin_after`` only on a window-2 fence: on
    window 1 there is no pin, and a pair of nulls would read as "read and empty" rather than
    "not applicable". The pin also travels inside the fence dicts themselves — this is the
    flat, greppable form the run log and a human reader want.
    """
    body: dict[str, Any] = {"fence_source": _fence_source(before)}
    if _fence_is_w2(before) or _fence_is_w2(after):
        body["serving_pin_before"] = before.get("serving_pin")
        body["serving_pin_after"] = after.get("serving_pin")
        # MAJOR-1: the door's own reading, written down. A body that says `true` was shown to
        # have run on the serve its arm registered under; nothing downstream has to re-derive it.
        body["pin_matches_arm_record"] = _pin_matches_record(before, record)
    return body


# ------------------------------------------------------------------- km-eval suites


def _report_path(out_dir: Path, stdout: str) -> Path | None:
    """The report ``km-eval`` just wrote.

    ``run_cmd`` prints ``report: <path>`` as its last line (cli.py), which is exact; the
    newest ``*.json`` under ``--out`` is the fallback for a build whose output changes.
    """
    for line in reversed(stdout.strip().splitlines()):
        if line.startswith("report:"):
            candidate = Path(line.split(":", 1)[1].strip())
            if candidate.exists():
                return candidate
    written = sorted(Path(out_dir).glob("*.json"), key=lambda p: p.stat().st_mtime)
    return written[-1] if written else None


def _report_is_for_suite(report: dict | None, suite: str) -> bool | None:
    """Does the report we picked up actually describe THIS suite? `m2`

    None when there is no report to check, or when the report shape names no suite. The
    ``--out`` directory is per suite now, so the newest-json fallback can no longer pick up a
    sibling suite's report; this verifies it anyway, because "the fallback cannot be wrong" is
    exactly the assumption that makes a mislabeled scorecard row possible.
    """
    if report is None:
        return None
    suites = report.get("suites")
    if isinstance(suites, list) and suites:
        return any(
            str((row or {}).get("suite")) == suite for row in suites if isinstance(row, dict)
        )
    if report.get("suite") is not None:
        return str(report["suite"]) == suite
    return None


def report_adapter_kind(report: dict | None, suite: str) -> str | None:
    """The adapter kind ``km-eval`` recorded for ``suite``, or None if it recorded none.

    THE TRAP (CLAUDE.md, session 87): `km-eval run` DEFAULTS to ``--adapter stub-perfect``. A
    runline without ``--adapter live`` scores the stub — every stratum at recall 1.0000 in 0 s,
    exit 0 — so a green suite body is not evidence that a model was called. `_suite_argv`
    passes ``--adapter live``, and this reads back what the REPORT says ran, which is the only
    reading that survives an argv change, a wrapper, or a stale binary on PATH.

    Both report shapes are read: ``suites[].adapter.kind`` (`km.evalx.report.EvalReport`) and a
    single-suite body's top-level ``adapter.kind``. None means "the report names no adapter",
    which is an ABSENCE of evidence and is treated exactly like a stub by the caller.
    """
    if not isinstance(report, dict):
        return None
    rows = report.get("suites")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and str(row.get("suite")) == suite:
                adapter = row.get("adapter")
                if isinstance(adapter, dict) and adapter.get("kind") is not None:
                    return str(adapter["kind"])
                return None
    adapter = report.get("adapter")
    if isinstance(adapter, dict) and adapter.get("kind") is not None:
        return str(adapter["kind"])
    return None


def _as_text(value: Any) -> str:
    """``TimeoutExpired.stdout``/``stderr`` are bytes, str or None depending on the call."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _suite_argv(km_eval: str, suite: str, out_dir: Path, gold_root: Path | None) -> list[str]:
    argv = [km_eval, "run", "--suite", suite, "--adapter", "live", "--out", str(out_dir)]
    if gold_root is not None:
        argv += ["--gold", str(gold_root)]
    return argv  # NOTE: --write-gates is never appended. See the module docstring.


def run_suites(
    paths: RunPaths,
    *,
    suites: tuple[str, ...] = DEFAULT_SUITES,
    gold_root: Path | None = None,
    km_eval: str = "km-eval",
    dispatch_url: str | None = None,
    runner: Any = subprocess.run,
    timeout_s: float = 14400.0,
    allow_unfenced: bool = False,
    env: dict[str, str] | None = None,
    require_live_adapter: bool = False,
) -> dict[str, dict]:
    """Run each suite through ``km-eval`` and write ``tier2/<suite>.json``.

    Returns ``{suite: body}``. A suite that exits non-zero, or that runs past ``timeout_s``,
    is recorded with its stderr and ``ok: false`` rather than aborting the tier — the
    remaining suites are still model time already paid for, and a partial Tier 2 is more
    useful than none `M1`. A timed-out suite is additionally marked ``timed_out: true``: it is
    a DIFFERENT operator situation from a suite that ran and failed (the serve is slow or
    wedged, and the killed run may still be draining engine slots), and folding it into a
    plain failure would hide that.

    Each suite gets its OWN ``--out`` subdirectory `m2`, so `_report_path`'s newest-json
    fallback cannot pick up a sibling suite's report; the report it does pick up is verified
    to name this suite (``report_is_for_suite``).

    ``env`` is the subprocess environment `[B1]`. It exists because `km-eval run --suite task`
    is not read-only: its live adapter calls `km.retrieval.ask.run_ask`, which PERSISTS an
    `answers` row and its `retrieval_traces`. Inherited, that lands in production `km`. The task
    leg therefore passes an explicit non-`km` DSN here, and the environment each suite ran under
    is recorded (`db_written_to`) so a reader never has to trust that it did.

    ``require_live_adapter`` (audit rows 3/5, session 88 lane T4) makes the body record what the
    REPORT says ran and turns ``ok`` FALSE when that is not ``live``. It is OPT-IN, and the task
    leg is the only caller that sets it: the two ingestion windows are PINNED, their suite
    bodies are on disk, and a new key or a flipped ``ok`` there would move a frozen render.
    """
    record = load_arm(paths)
    tier = paths.tier("tier2")
    bodies: dict[str, dict] = {}
    for suite in suites:
        out_dir = tier / "km-eval" / suite
        out_dir.mkdir(parents=True, exist_ok=True)
        argv = _suite_argv(km_eval, suite, out_dir, gold_root)
        before = _fence(dispatch_url, window=paths.window)
        _require_fence(before, allow_unfenced=allow_unfenced)
        _require_pin_matches_record(before, record, allow_unfenced=allow_unfenced)
        started = time.perf_counter()
        timed_out = False
        try:
            proc = runner(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
                **({} if env is None else {"env": env}),
            )
            returncode = getattr(proc, "returncode", None)
            stdout = _as_text(getattr(proc, "stdout", ""))
            stderr = _as_text(getattr(proc, "stderr", ""))
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            returncode = None
            stdout = _as_text(exc.stdout)
            stderr = (
                _as_text(exc.stderr)
                + f"\n[tier2] TimeoutExpired after {timeout_s}s — km-eval was killed"
            )
        wall = time.perf_counter() - started
        after = _fence(dispatch_url, window=paths.window)
        ok = returncode == 0
        report_path = _report_path(out_dir, stdout) if ok else None
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path else None
        body: dict[str, Any] = {
            "tier": "tier2",
            "leg": "suites",
            "suite": suite,
            "trust_label": TRUST_W2,
            "argv": argv,
            "cmdline": shlex.join(argv),
            "write_gates": False,
            # OI-398 `MINOR-4`: masked, like every other DSN this package records.
            "db_written_to": redact_dsn((env or dict(os.environ)).get("KM_DATABASE_URL") or ""),
            "returncode": returncode,
            "ok": ok,
            "timed_out": timed_out,
            "timeout_s": timeout_s,
            "wall_s": wall,
            "stdout_tail": stdout[-4000:],
            "stderr_tail": stderr[-4000:],
            "report_path": str(report_path) if report_path else None,
            "report": report,
            "report_is_for_suite": _report_is_for_suite(report, suite),
            "identity_before": before,
            "identity_after": after,
            "fence_present": _fence_present(before) and _fence_present(after),
            "voided": _voided(before, after),
            **_fence_body(before, after, record),
            "load_note": LOAD_NOTE,
            "ran_utc": utc_now(),
        }
        if require_live_adapter:
            # MINOR-2: a suite that FAILED has no report to read (`report` is None above), so
            # asking it which adapter ran would record `adapter_not_live` over an exit 3 from
            # the membership pre-flight, or over a timeout. The verdict is the same either way
            # (`ok` is already False and the scorecard reads only that) — the RECORD is not, and
            # the record is what a reader opens to find out what happened.
            if not ok:
                body["adapter_kind"] = None
                body["adapter_not_live"] = None
                body["not_ok_reason"] = (
                    f"km_eval_failed: km-eval timed out after {timeout_s}s"
                    if timed_out
                    else f"km_eval_failed: km-eval exited {returncode} — see stderr_tail "
                    "(exit 3 is the OI-341 gold-membership pre-flight). The adapter was not "
                    "read: a failed run has no report to read it from"
                )
            else:
                kind = report_adapter_kind(report, suite)
                body["adapter_kind"] = kind
                body["adapter_not_live"] = kind != "live"
                if kind != "live":
                    body["ok"] = False
                    body["not_ok_reason"] = (
                        f"adapter_not_live: the report records adapter.kind = {kind!r}, not "
                        "'live'. km-eval DEFAULTS to --adapter stub-perfect, which scores every "
                        "stratum at 1.0000 in 0 s and exits 0 — a number from a stub is never a "
                        "reading (CLAUDE.md, session 87). A report naming no adapter at all is "
                        "the same absence of evidence, not a pass"
                    )
        stamp(paths, body)
        write_json(tier / f"{suite}.json", body)
        bodies[suite] = body
    return bodies


# ------------------------------------------------------------------------- stability


def _assertion_keys(item_id: str, prediction: Any) -> tuple[set[str], set[str]]:
    """``(shipped, strict)`` assertion keys for one gold item's predicted claims `M4`.

    ``shipped`` is `km.claims.resolve._text_assertion_key` — the SHIPPED key (B2): a sha256
    over the frame id, the char span BUCKETED to 32 chars, modality and polarity. It is THE
    BAR, because it is the key production's saturation vote counting uses, so the stability
    number answers the question the saturation store answers: would these two passes have
    been counted as the same assertion? The bucket is what keeps small span jitter from
    reading as instability — and, at a bucket EDGE, what makes a 1-character jitter read as
    a total mismatch (31 -> 32 crosses a bucket). That edge behaviour is production's, not
    this leg's, and it is pinned by a test rather than smoothed over here.

    ``strict`` is `_strict_proxy_key` — the OI-80 honest key, carrying the normalized
    entity / attribute / value instead of the span. Two distinct facts inside one 32-char
    bucket collapse in the shipped key and stay separate in this one, so the divergence
    between the two Jaccards is the over-merge monitor.

    The gold item id stands in for ``doc_id``: each gold passage is its own canonical frame
    (the live adapter passes the passage as the whole canon, char_start 0).
    """
    from km.claims.resolve import _strict_proxy_key, _text_assertion_key

    shipped: set[str] = set()
    strict: set[str] = set()
    for claim in getattr(prediction, "claims", []) or []:
        span = getattr(claim, "span", None)
        char_start = getattr(span, "char_start", 0)
        char_end = getattr(span, "char_end", 0)
        modality = getattr(claim, "modality", "") or ""
        polarity = getattr(claim, "polarity", "") or ""
        shipped.add(_text_assertion_key(item_id, char_start, char_end, modality, polarity))
        row = {
            "entity_surface": getattr(claim, "entity_surface", "") or "",
            "attribute_surface": getattr(claim, "attribute_surface", "") or "",
            "attribute_hint": getattr(claim, "attribute_hint", None),
            "value_type": getattr(claim, "value_type", "") or "",
            "value_raw": getattr(claim, "value_raw", "") or "",
            "modality": modality,
            "polarity": polarity,
            "scope": getattr(claim, "scope", None) or {},
        }
        strict.add(json.dumps(_strict_proxy_key(row), default=str, ensure_ascii=False))
    return shipped, strict


def _jaccard(a: set[str], b: set[str]) -> float:
    union = a | b
    return 1.0 if not union else len(a & b) / len(union)


#: The stability leg's OWN load posture `M3`. The generic `LOAD_NOTE` describes the k=3
#: tier-1 legs (all replicates interleaved in one pool, fixed batch composition) and would
#: MISDESCRIBE this one, whose two passes are sequential by construction: pass 2 sharing a
#: pool with pass 1 would not be a second independent run of the same work.
STABILITY_LOAD_NOTE = (
    "each pass is ONE cap-8 self-load pool (width = 8 x served extract engines); the two "
    "passes are SEQUENTIAL by construction (pass 2 must be an independent run, not a "
    "co-scheduled half of one pool), so this reading under-approximates production "
    "co-residency exactly as the other legs do, and additionally does not measure the two "
    "passes under identical queue depth"
)


def stability(
    paths: RunPaths,
    *,
    cfg: Any,
    gold_root: Path | None = None,
    limit: int | None = None,
    adapter: Any = None,
    width: int = 8,
    dispatch_url: str | None = None,
    resume: bool = False,
    allow_unfenced: bool = False,
) -> dict:
    """Two independent extraction passes over the W2 gold; Jaccard over assertion keys.

    NO GATE IS WRITTEN (``[M8]``): `assertion_set_stability_gate` is called for its
    arithmetic and its ``tau_stability`` threshold, and the resulting GateResult is
    serialised into ``stability.json`` as a READING.

    `M3`: every unit goes through `self_load` at ``width`` (8 x served extract engines) and
    lands in ``tier2/stability/raw.jsonl`` (``unit_id = "<pass>:<item_id>"``) as it
    completes, so the leg is resumable and is read under the same load posture as the rest
    of Tier 2. Engine identity is fenced before and after EACH pass.

    An item whose row is MISSING or errored in either pass is excluded from both key sets
    and named in ``excluded_items``: counting a failed call as "zero assertions this pass"
    would report a model that crashed as a model that changed its mind.

    The leg REFUSES to run against a dark dispatcher unless ``allow_unfenced`` is passed:
    with an empty identity both fences compare ``{} == {}`` per pass, every pass reports
    ``voided: false``, and the scorecard would score ``stability_jaccard`` as measured for
    a serve that could have moved mid-leg. When it is allowed anyway the body carries a
    top-level ``fence_present: false`` so the scorecard reads the bar unmeasured.
    """
    from km.claims.extract import _ext_cfg
    from km.evalx.adapters import strip_gold
    from km.evalx.goldset import load_suite
    from km.evalx.saturation import assertion_set_stability_gate

    record = load_arm(paths)
    root = Path(gold_root) if gold_root is not None else REPO_ROOT / "eval" / "gold"
    suite = load_suite(root, "extraction")
    items = list(suite.items)[: int(limit)] if limit is not None else list(suite.items)

    if adapter is None:  # pragma: no cover - the live path, exercised by the dry-run
        from km.evalx.adapters_live_claims import LiveExtractionClaimAdapter

        adapter = LiveExtractionClaimAdapter(cfg=getattr(cfg, "toml", cfg))

    out_dir = paths.tier("tier2") / "stability"
    # NOT a fence: the label of the engines this leg's raw log was written against. Read
    # directly so the window-2 pin is never fetched for a window-1-only leg (Task 1c).
    served = sorted(engine_identity(dispatch_url))
    log = open_raw_log(  # m1: THIS leg's pack, trust label, endpoints and load posture
        out_dir,
        probe="tier2-stability",
        endpoints=served,
        resume=resume,
        pack=str(root),
        trust_label=TRUST_W2,
        load_note=STABILITY_LOAD_NOTE,
    )

    def _work(unit: tuple[int, Any]) -> dict:
        pass_no, item = unit
        shipped, strict = _assertion_keys(
            # The runner hands LIVE adapters gold-stripped items (G19/D-IMPL-11); the
            # stability pass must do the same or it would measure a different prompt.
            item.id,
            adapter.extract(strip_gold("extraction", item)),
        )
        return {
            "pass": pass_no,
            "item_id": item.id,
            "shipped": sorted(shipped),
            "strict": sorted(strict),
        }

    fences: list[dict] = []
    walls: list[float] = []
    for pass_no in (1, 2):
        before = _fence(dispatch_url, window=paths.window)
        if pass_no == 1:
            _require_fence(before, allow_unfenced=allow_unfenced)
            _require_pin_matches_record(before, record, allow_unfenced=allow_unfenced)
        started = time.perf_counter()
        self_load(
            [(pass_no, item) for item in items],
            _work,
            width=max(1, int(width)),
            log=log,
            unit_id=lambda unit: f"{unit[0]}:{unit[1].id}",
        )
        walls.append(time.perf_counter() - started)
        after = _fence(dispatch_url, window=paths.window)
        fences.append(
            {
                "pass": pass_no,
                "identity_before": before,
                "identity_after": after,
                "fence_present": _fence_present(before) and _fence_present(after),
                "voided": _voided(before, after),
                **_fence_body(before, after, record),
            }
        )

    rows = {str(r["unit_id"]): r for r in log.rows if r.get("unit_id")}

    def _ok(item_id: str, pass_no: int) -> bool:
        row = rows.get(f"{pass_no}:{item_id}")
        return bool(row) and not (row or {}).get("error")

    usable = [item.id for item in items if _ok(item.id, 1) and _ok(item.id, 2)]
    excluded = [
        {
            "item_id": item.id,
            "why": {
                pass_no: (rows.get(f"{pass_no}:{item.id}") or {}).get("error", "no row")
                for pass_no in (1, 2)
                if not _ok(item.id, pass_no)
            },
        }
        for item in items
        if item.id not in set(usable)
    ]

    def _keys(pass_no: int, kind: str) -> set[str]:
        return {
            f"{item_id}|{key}"
            for item_id in usable
            for key in (rows[f"{pass_no}:{item_id}"].get(kind) or [])
        }

    shipped_a, shipped_b = _keys(1, "shipped"), _keys(2, "shipped")
    strict_a, strict_b = _keys(1, "strict"), _keys(2, "strict")
    ext = _ext_cfg(cfg)
    overall = assertion_set_stability_gate(shipped_a, shipped_b, ext)
    jaccard_strict = _jaccard(strict_a, strict_b)

    per_item_rows = []
    for item_id in usable:
        ka = set(rows[f"1:{item_id}"].get("shipped") or [])
        kb = set(rows[f"2:{item_id}"].get("shipped") or [])
        sa = set(rows[f"1:{item_id}"].get("strict") or [])
        sb = set(rows[f"2:{item_id}"].get("strict") or [])
        per_item_rows.append(
            {
                "item_id": item_id,
                "keys_a": len(ka),
                "keys_b": len(kb),
                "jaccard": _jaccard(ka, kb),
                "jaccard_strict": _jaccard(sa, sb),
            }
        )

    body = {
        "tier": "tier2",
        "leg": "stability",
        "trust_label": TRUST_W2,
        "method": (
            "write_report persists SuiteScores only (report.py:184) — no per-item "
            "predictions — so the two passes drive LiveExtractionClaimAdapter.extract "
            "directly, the same production extract_chunks call the suite makes [M8]"
        ),
        "gate_written": False,
        "n_items": len(items),
        "n_items_scored": len(usable),
        "excluded_items": excluded,
        # the bar, under its historical name AND its explicit one
        "assertion_set_jaccard": overall.measured,
        "jaccard_shipped": overall.measured,
        "jaccard_strict": jaccard_strict,
        "jaccard_divergence": float(overall.measured) - jaccard_strict,
        "divergence_note": (
            "shipped = _text_assertion_key (32-char span bucket, THE bar); strict = "
            "_strict_proxy_key (normalized entity/attribute/value, no span). shipped > "
            "strict is the OI-80 over-merge showing up: two distinct facts pooled inside one "
            "span bucket. Only shipped is compared with tau_stability [M4]"
        ),
        "passing": overall.passing,
        "tau_stability": overall.threshold,
        "keys_a": len(shipped_a),
        "keys_b": len(shipped_b),
        "strict_keys_a": len(strict_a),
        "strict_keys_b": len(strict_b),
        "width": max(1, int(width)),
        "pass_wall_s": walls,
        "fences": fences,
        "fence_present": all(f["fence_present"] for f in fences),
        "voided": any(f["voided"] for f in fences),
        "raw_log": str(log.path),
        "per_item": per_item_rows,
        "note": (
            "byte parity is an INVALID gate across these engines (OI-69); this is a "
            "Jaccard over the SHIPPED span-bucketed assertion key"
        ),
        "load_note": STABILITY_LOAD_NOTE,
        "ran_utc": utc_now(),
    }
    stamp(paths, body)
    write_json(paths.tier("tier2") / "stability.json", body)
    return body


# ------------------------------------------------------------------------ throughput


def resolve_min_decode_tps(
    ext: dict,
    *,
    window: str = DEFAULT_WINDOW,
    override: float | None = None,
    bars_path: Path | None = None,
) -> tuple[float, dict]:
    """The decode floor to read the throughput leg against, plus WHERE it came from `m5`.

    Precedence: an explicit ``--min-decode-tps`` > ``bars.toml [tier2].min_decode_tps`` (the
    pre-registered bar, once the bars file carries one) > ``km.toml [extraction]``. Both
    candidate values are recorded whatever wins, because "the arm missed the floor" reads
    differently depending on which floor it was, and the bars file is pinned per run while
    km.toml is not.

    The bars read is DEFENSIVE by design: the file may not exist yet, may carry no
    ``[tier2]`` section, and is written by a different lane. Anything unreadable or
    non-numeric is recorded as absent rather than raised — a missing pre-registered bar must
    not take the throughput leg down.
    """
    import tomllib

    # `[B1]`: the pinned floor is THIS window's file. A module-level default resolved window 1's
    # frozen bars for every window, so a 1b throughput leg would have run against w1's pin.
    bars_path = Path(bars_path) if bars_path is not None else bars_path_for(window)
    bars_value: float | None = None
    bars_error: str | None = None
    try:
        with Path(bars_path).open("rb") as fh:
            section = tomllib.load(fh).get("tier2")
        raw = section.get("min_decode_tps") if isinstance(section, dict) else None
        if isinstance(raw, int | float) and not isinstance(raw, bool):
            bars_value = float(raw)
        elif raw is not None:
            bars_error = f"[tier2].min_decode_tps is {type(raw).__name__}, not a number"
    except FileNotFoundError:
        bars_error = "no bars.toml"
    except (OSError, tomllib.TOMLDecodeError, AttributeError) as exc:
        bars_error = f"{type(exc).__name__}: {exc}"

    toml_value = float(ext["min_decode_tps"])
    if override is not None:
        chosen, source = float(override), "override"
    elif bars_value is not None:
        chosen, source = bars_value, "bars"
    else:
        chosen, source = toml_value, "km.toml"
    return chosen, {
        "source": source,
        "chosen": chosen,
        "override": None if override is None else float(override),
        "bars_path": str(bars_path),
        "bars_value": bars_value,
        "bars_error": bars_error,
        "toml_value": toml_value,
    }


def throughput(
    paths: RunPaths,
    *,
    client: Any,
    alias: str,
    width: int,
    min_decode_tps: float,
    max_tokens: int = _TPS_TOKENS,
    floor_source: dict | None = None,
    dispatch_url: str | None = None,
    allow_unfenced: bool = False,
) -> dict:
    """``width`` concurrent generations — the LOADED decode reading `[m3]`.

    ``width`` IS the stream count `M8`: 8 x served engines, the per-ENGINE dispatcher cap
    (D-IMPL-216), never 2x it. Oversubscribing the cap does not load the engine harder — the
    surplus requests sit in the dispatcher's admission queue, and their wait lands in the
    per-stream wall clock, so a 2x run reports a decode rate that is really a queueing
    number and reads as a serve that missed its floor.

    ``per_stream_tps_min`` is the reported number, not the aggregate: a generation's time
    against the gateway timeout is per stream (``min_decode_tps`` is the per-stream floor; the
    extract decode-time clamp that once derived a budget from it was retired by plan TIMEOUT
    row 2d), so a stack whose aggregate looks healthy while its slowest stream sits under the
    floor is a stack whose long generations will breach the timeout. Each stream's tps is
    ``completion_tokens / wall``, and that wall includes TTFT (prefill) and any dispatcher
    admission wait — i.e. this is a CONSERVATIVE reading of decode, deliberately so: the
    production budget it is compared against is wall-clock too.

    ``n1``: the leg reads the engine identity BEFORE and AFTER, exactly as the suites do. A
    decode rate is the most serve-sensitive number in the pyramid — a weights swap or an engine
    dropping out mid-reading averages two stacks into one tok/s — and without the fence the
    throughput file carried no ``voided`` key at all, so the scorecard's void rule could never
    fire on it.
    """
    from concurrent.futures import ThreadPoolExecutor

    record = load_arm(paths)
    streams = max(1, int(width))
    before = _fence(dispatch_url, window=paths.window)
    _require_fence(before, allow_unfenced=allow_unfenced)
    _require_pin_matches_record(before, record, allow_unfenced=allow_unfenced)

    def one(index: int) -> dict:
        started = time.perf_counter()
        try:
            text = client.generate(
                [{"role": "user", "content": _TPS_PROMPT}],
                model=alias,
                max_tokens=max_tokens,
                temperature=0.0,
                # OI-407 (audit row 24): a reasoning-parser serve THINKS BY DEFAULT, so a call
                # that states nothing spends its 1,024-token budget on the trace and returns an
                # EMPTY answer at `finish_reason=length`. On `km-extract-1` that default is not
                # in force today, which is exactly why the site was easy to leave unflagged —
                # and `--alias` can name any chat alias. The flag is stated in CODE, never left
                # to a serving default (owner ruling). `completion_tokens` is the reading
                # either way, so the decode number this leg publishes does not move on the
                # serve it was pinned against.
                extra_body={**NO_CACHE, **thinking_kwargs(False)},
            )
        except Exception as exc:  # noqa: BLE001 — a failed stream is a RESULT
            return {"stream": index, "error": f"{type(exc).__name__}: {exc}"}
        wall = time.perf_counter() - started
        usage = getattr(client, "last_usage", None)
        completion = usage.get("completion_tokens") if isinstance(usage, dict) else None
        return {
            "stream": index,
            "wall_s": wall,
            "completion_tokens": completion,
            "chars": len(text),
            "endpoint": getattr(client, "last_endpoint", None),
            "tps": (float(completion) / wall) if (completion and wall > 0) else None,
        }

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=streams) as pool:
        rows = list(pool.map(one, range(streams)))
    wall = time.perf_counter() - started
    after = _fence(dispatch_url, window=paths.window)

    ok = [r for r in rows if r.get("tps") is not None]
    tps_values = [float(r["tps"]) for r in ok]
    latencies = sorted(float(r["wall_s"]) for r in ok)
    tokens = sum(int(r["completion_tokens"] or 0) for r in ok)
    per_stream_min = min(tps_values) if tps_values else None

    body = {
        "tier": "tier2",
        "leg": "throughput",
        "alias": alias,
        "streams": streams,
        "width": int(width),
        "streams_note": (
            "streams == width == 8 x served engines, the per-ENGINE dispatcher cap; never 2x "
            "it — the surplus would queue at /acquire and be reported as slow decode [M8]"
        ),
        "tps_note": (
            "per-stream tps = completion_tokens / wall, and wall includes TTFT plus any "
            "dispatcher admission wait: a CONSERVATIVE decode reading, matching the "
            "wall-clock budget it is compared against"
        ),
        "max_tokens": max_tokens,
        "wall_s": wall,
        "streams_ok": len(ok),
        "completion_tokens": tokens,
        "aggregate_tps": (tokens / wall) if wall > 0 else None,
        "per_stream_tps_median": statistics.median(tps_values) if tps_values else None,
        "per_stream_tps_min": per_stream_min,
        "min_decode_tps": min_decode_tps,
        "min_decode_tps_source": floor_source,
        "passing": bool(per_stream_min is not None and per_stream_min >= min_decode_tps),
        "p50_latency_s": statistics.median(latencies) if latencies else None,
        "p95_latency_s": (
            latencies[min(len(latencies) - 1, int(round(0.95 * (len(latencies) - 1))))]
            if latencies
            else None
        ),
        "streams_detail": rows,
        "identity_before": before,
        "identity_after": after,
        "fence_present": _fence_present(before) and _fence_present(after),
        "voided": _voided(before, after),
        **_fence_body(before, after, record),
        "load_note": LOAD_NOTE,
        "ran_utc": utc_now(),
    }
    stamp(paths, body)
    write_json(paths.tier("tier2") / "throughput.json", body)
    return body


# ------------------------------------------------------- the window-2 task leg [B2]


def language_policy_count(answers: list[dict], *, active_codes: Any = None) -> dict:
    """How many answers came back in a script other than the query language's.

    The policy (CLAUDE.md): answers in the QUERY language. A claim-plane swap changes the
    router and composer, and answering an RU question in English is the failure this
    catches — nothing else in the pyramid exercises the composer's language behaviour.

    The test is SCRIPT-level, through the `km.common.lang` registry (``dominant_script`` vs
    ``script_of_code``) and therefore deterministic and model-free. Its limit is ENFORCED,
    not merely stated `B1`: a row is ``comparable`` only when the query language is the ONLY
    language sharing its script among the active set (plus the query language itself). With
    en/ru/zh active every wrong-language answer IS a script flip and is caught; the day a
    second Latin-script language is activated (de, the E8 pilot), every en and de row turns
    ``comparable: false`` — a visibly unmeasured leg — instead of silently passing every
    answer that stayed in the Latin script.

    ``answers`` rows are ``{"item_id", "query_language", "answer"}``. ``active_codes``
    overrides the ``[languages].active`` set (tests, and a what-if reading).
    """
    from km.common.lang import active, dominant_script, has_letters, script_of_code

    codes = set(active_codes) if active_codes is not None else set(active())
    rows: list[dict] = []
    mismatches = 0
    not_comparable = 0
    for row in answers:
        expected_code = str(row.get("query_language") or "")
        expected_script = script_of_code(expected_code) if expected_code else None
        answer = str(row.get("answer") or "")
        answer_script, share = dominant_script(answer) if has_letters(answer) else (None, 0.0)
        peers = (
            sorted(c for c in codes | {expected_code} if script_of_code(c) == expected_script)
            if expected_script is not None
            else []
        )
        comparable = expected_script is not None and answer_script is not None and len(peers) == 1
        mismatch = bool(comparable and answer_script != expected_script)
        mismatches += int(mismatch)
        not_comparable += int(not comparable)
        rows.append(
            {
                "item_id": row.get("item_id"),
                "query_language": expected_code,
                "expected_script": str(expected_script) if expected_script else None,
                "answer_script": str(answer_script) if answer_script else None,
                "answer_script_share": share,
                "script_peers": peers,
                "comparable": comparable,
                "mismatch": mismatch,
            }
        )
    comparable_n = len(answers) - not_comparable
    ambiguous = sorted(
        {
            str(script_of_code(code))
            for code in codes
            if script_of_code(code) is not None
            and len([c for c in codes if script_of_code(c) == script_of_code(code)]) > 1
        }
    )
    return {
        "answers": len(answers),
        "comparable": comparable_n,
        "not_comparable": not_comparable,
        "mismatches": mismatches,
        "rate": (mismatches / comparable_n) if comparable_n else None,
        "active_languages": sorted(codes),
        "ambiguous_scripts": ambiguous,
        "method": (
            "km.common.lang dominant_script vs script_of_code — script-level, model-free; a "
            "row is comparable ONLY where the query language is alone in its script among "
            "the active set [B1]"
        ),
        "rows": rows,
    }


#: Why ``task.json`` carries no language-policy number when capture is not asked for.
LANGUAGE_POLICY_NOT_MEASURED = {
    "status": "not_measured",
    "reason": (
        "no answers: km-eval's persisted report carries suite and per-stratum metrics only "
        "(report.py:184), never per-item answers, so the suite runs above cannot themselves "
        "supply {item_id, query_language, answer} rows. The leg was given neither an explicit "
        "`answers` list nor `capture_answers=True` (the CLI passes it), so nothing read the "
        "emitted answers back out of the task DSN. Reporting 'mismatches: 0' over zero answers "
        "would be a pass nobody measured."
    ),
}


def _not_measured(reason: str) -> dict:
    """A not-measured verdict that NAMES why — never a silent zero `[OPEN-4]`."""
    return {"status": "not_measured", "reason": reason}


def _clock_refusal(capture: dict, since: Any) -> str:
    """`MINOR-1`: refuse the capture when the DATABASE clock sits behind the leg's own start.

    ``since`` is this process's clock minus a margin; ``created_at`` is the database's
    (``DEFAULT now()``). Both live on this host today, so skew is 0 — but the bracket is the only
    thing keeping an immediately-preceding run of the SAME pack out of this leg's rows, and a DB
    clock behind the leg silently widens it. Returns "" when there is nothing to refuse.
    """
    db_now, since_str = capture.get("db_now"), capture.get("since")
    if not db_now or since is None or not isinstance(since, datetime):
        return ""
    try:
        observed = datetime.fromisoformat(str(db_now))
    except ValueError:
        return ""
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=UTC)
    leg_start = since + timedelta(seconds=ANSWER_READBACK_CLOCK_MARGIN_S)
    if observed >= leg_start:
        return ""
    return (
        f"the database clock ({db_now}) sits behind this leg's start ({leg_start.isoformat()}; "
        f"bracket {since_str}) — the read window cannot be trusted to exclude an earlier run of "
        "the same pack, so the capture is UNMEASURED rather than attributed by newest-wins "
        "[OPEN-4, MINOR-1]"
    )


# --------------------------------------------------- the answer producer `[OPEN-4]`

#: How many ``km.answers`` rows the read-back is allowed to bring back, as a multiple of the
#: pack size. With the `TASK_ADAPTER_USER_ID` predicate the window holds only THIS writer's rows,
#: so a factor of 2 covers the leg's own run plus exactly one prior `eval` run inside the
#: bracket (`NOTE-6`); the NEWEST matching row per question wins and the rest are counted.
ANSWER_READBACK_LIMIT_FACTOR = 2

#: The user id `km.evalx.adapters_live_task.LiveTaskAdapter.answer` passes to `run_ask` — a
#: LITERAL there, pinned here by test `MAJOR-2`. The read-back is scoped to it: without the
#: predicate any other writer on the clone (the surge driver writes ~16-35 traces/min under
#: `surge`) displaces the `LIMIT` window within minutes and the leg silently reads partial or
#: nothing. A drift between the two must fail the pin, never quietly un-measure the leg.
TASK_ADAPTER_USER_ID = "eval"

#: OI-201: an ad-hoc read on a live database is bounded by COST, not by being read-only.
ANSWER_READBACK_STATEMENT_TIMEOUT = "30s"
ANSWER_READBACK_WORK_MEM = "16MB"

#: Clock margin on the leg's start time. The bracket is a coarse PRE-FILTER — correctness comes
#: from the question-text match plus newest-row-wins — so a slow clock cannot lose an answer; it
#: only widens the scan, which the LIMIT still bounds.
ANSWER_READBACK_CLOCK_MARGIN_S = 120

#: The read-back. One join, no aggregate, no vector column, LIMIT-bounded (OI-201). ``km.answers``
#: carries NO question id — the only link back to the pack is ``retrieval_traces.query``, the
#: verbatim text ``run_ask`` was called with (`adapters_live_task.LiveTaskAdapter.answer`).
ANSWER_READBACK_SQL = (
    "SELECT a.answer_id::text AS answer_id,"
    "       a.trace_id::text AS trace_id,"
    "       a.markdown AS answer,"
    "       a.post_check AS post_check,"
    "       a.answer_language AS answer_language_field,"
    "       a.created_at AS created_at,"
    "       t.query AS query,"
    "       t.query_language AS router_query_language,"
    "       t.user_id AS user_id"
    "  FROM km.answers a"
    "  JOIN km.retrieval_traces t ON t.trace_id = a.trace_id"
    " WHERE t.user_id = :user_id"
    "{since}"
    " ORDER BY a.created_at DESC"
    " LIMIT :limit"
)


def load_task_questions(gold_root: Path | None) -> list[dict]:
    """``{id, question, language}`` for every item in the task pack.

    Read as plain JSONL rather than through `km.evalx.goldset.load_suite`: the producer needs
    three fields and must not fail — and so silently un-measure the policy check — because some
    unrelated gold rule (content hash, worldspec anomaly ids) is unhappy. The suite runs above
    already validated the pack; this is the SAME files, read for their ids.
    """
    root = Path(gold_root) if gold_root is not None else REPO_ROOT / "eval" / "gold"
    questions: list[dict] = []
    for path in sorted((root / "task").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            item_id, question = payload.get("id"), payload.get("question")
            if not item_id or not question:
                continue
            questions.append(
                {
                    "id": str(item_id),
                    "question": str(question),
                    "language": str(payload.get("language") or ""),
                }
            )
    return questions


def _normalize_query(value: object) -> str:
    """The match key: whitespace-collapsed text. The composer never sees it; `run_ask` stores the
    query verbatim, so this only absorbs a trailing newline in the pack."""
    return " ".join(str(value or "").split())


def fetch_answer_rows(task_dsn: str, *, limit: int, since: Any = None) -> dict:
    """The bounded read-back of ``km.answers`` on the task DSN `MINOR-6` / OI-201.

    Returns ``{"rows": [...], "db_now": <the DATABASE's clock>}``.

    ``km.answers`` has exactly ONE index — ``answers_trace_idx (trace_id)``
    (`migrations/0001_initial_schema.sql:393`) — and there is NO index on ``created_at``; this
    function claims none. The live task adapter does not hand back the trace ids it minted
    (``LiveTaskAdapter.answer`` calls ``run_ask`` with no ``trace_cb``) and ``km-eval`` runs as a
    subprocess besides, so the leg cannot bracket by trace id.

    What it does instead, and why the read IS index-backed `MINOR-2`: the join partner
    ``km.retrieval_traces`` has ``retrieval_traces_ts_idx (ts)`` (migration 0036), and ``ts`` is
    written before the answer it belongs to, so ``t.ts >= :since`` under the same margin loses
    nothing and drives the plan through that index (measured on the clone: 1,792 buffers vs
    2,286 for the unfiltered form). ``t.user_id = :user_id`` scopes the window to the task
    adapter's own writer `MAJOR-2`. On top of that the transaction is READ ONLY with a statement
    timeout and a conservative ``work_mem``, and ``ORDER BY created_at DESC LIMIT`` is a top-N
    heapsort, never a full sort.

    ``db_now`` is read in the SAME transaction so the leg can say — in the artefact — which clock
    its bracket was taken against `MINOR-1`.
    """
    # `_to_sqlalchemy_url` below is the SAME normalisation every other connection in the system
    # gets: a bare `postgresql://` DSN selects psycopg2, which is not installed (this stack is
    # psycopg3), so the read would die on an import rather than on anything about the data.
    from sqlalchemy import create_engine
    from sqlalchemy import text as sa_text

    from km.common.db import _to_sqlalchemy_url

    params: dict[str, Any] = {"limit": int(limit), "user_id": TASK_ADAPTER_USER_ID}
    since_sql = ""
    if since is not None:
        # BOTH sides: `a.created_at` is the reading the bracket is about, `t.ts` is the one an
        # index can drive (MINOR-2). `ts` precedes its answer, so the pair can only be redundant.
        since_sql = " AND t.ts >= :since AND a.created_at >= :since"
        params["since"] = since
    engine = create_engine(_to_sqlalchemy_url(task_dsn))
    try:
        with engine.connect() as conn, conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            conn.exec_driver_sql(
                f"SET LOCAL statement_timeout = '{ANSWER_READBACK_STATEMENT_TIMEOUT}'"
            )
            conn.exec_driver_sql(f"SET LOCAL work_mem = '{ANSWER_READBACK_WORK_MEM}'")
            db_now = conn.execute(sa_text("SELECT now()")).scalar_one()
            rows = conn.execute(
                sa_text(ANSWER_READBACK_SQL.format(since=since_sql)), params
            ).mappings()
            return {"rows": [dict(row) for row in rows], "db_now": db_now}
    finally:
        engine.dispose()


def capture_leg_answers(
    task_dsn: str,
    questions: list[dict],
    *,
    since: Any = None,
    fetch: Any = None,
) -> dict:
    """The EMITTED answers of the task leg, as `language_policy_count` rows `[OPEN-4]`.

    Returns ``{"answers": [...], "capture": {...}}``. Each answer row is
    ``{"item_id", "query_language", "answer"}`` plus provenance the gate ignores (trace/answer
    ids, the router's own language reading, the persisted ``answer_language``).

    ``query_language`` is the PACK's declared language. ``retrieval_traces.query_language`` IS
    the router — gating on it is the router agreeing with itself, which is exactly the E-final
    defect PREREG-e6-w2 §4.3 (b) records; its disagreements with the pack are counted as
    ``router_language_divergences``, a finding, never the gate. ``answers.answer_language`` is
    NOT the router's copy any more for a composed answer (OI-545; P14, merge ``78d809692``): it
    is ``ask.delivered_answer_language``'s lid.176 reading of the delivered text, falling back to
    the query language when the text is short or the reading unconfident; template answers store
    the template's language. A model reading is a witness, never a zero-tolerance gate
    (D-IMPL-191), so it rides along as ``answer_language_field`` only. COMPOSED rows written
    before deploy-80 still carry the router's copy (template rows always stored the template's).

    Matching is by query TEXT because nothing persists the question id. The NEWEST row per
    question wins (the read is ``created_at DESC``), so a pre-existing answer to the same text
    cannot displace the one this leg just wrote.
    """
    by_text: dict[str, dict] = {}
    for q in questions:
        by_text.setdefault(_normalize_query(q["question"]), q)
    limit = max(len(questions) * ANSWER_READBACK_LIMIT_FACTOR, 1)
    fetcher = fetch if fetch is not None else fetch_answer_rows
    fetched = fetcher(task_dsn, limit=limit, since=since)
    rows = list(fetched["rows"])
    db_now = fetched.get("db_now")

    answers: list[dict] = []
    seen: set[str] = set()
    unmatched_rows = 0
    divergences = 0
    for row in rows:
        question = by_text.get(_normalize_query(row.get("query")))
        if question is None:
            unmatched_rows += 1
            continue
        if question["id"] in seen:
            continue  # an older answer to the same question — the newest already won
        seen.add(question["id"])
        router = str(row.get("router_query_language") or "")
        divergences += int(bool(router) and router != question["language"])
        answers.append(
            {
                "item_id": question["id"],
                "query_language": question["language"],
                # Session 112 lane L-COV: the composer's answer — a code-appended coverage line follows the QUERY
                # language and would push a wrong-language answer's script share toward the expected one.
                "answer": answer_body(row.get("answer"), row.get("post_check")),
                "trace_id": row.get("trace_id"),
                "answer_id": row.get("answer_id"),
                "router_query_language": router,
                "answer_language_field": row.get("answer_language_field"),
                "created_at": row.get("created_at"),
            }
        )
    capture = {
        # OI-398: the DATABASE NAME, never the DSN — the task DSN carries a password and 22
        # artefacts already carry one.
        "database": task_dsn_database(task_dsn),
        "questions": len(questions),
        "rows_read": len(rows),
        "row_limit": limit,
        "since": str(since) if since is not None else None,
        # `MINOR-1`: WHICH clock the bracket was taken against, and how far back the oldest row
        # attributed to this leg actually sits. Both are readable in the artefact, so a reader
        # never has to assume the two clocks agreed.
        "db_now": str(db_now) if db_now is not None else None,
        "oldest_matched_created_at": (
            str(min(a["created_at"] for a in answers)) if answers else None
        ),
        "writer_user_id": TASK_ADAPTER_USER_ID,
        "matched": len(answers),
        "unmatched_rows": unmatched_rows,
        "questions_without_answer": sorted(q["id"] for q in questions if q["id"] not in seen),
        "router_language_divergences": divergences,
        "distinct_user_ids": sorted({str(r.get("user_id") or "") for r in rows}),
        "method": (
            "read back from km.answers JOIN km.retrieval_traces on the task database, SCOPED to "
            f"retrieval_traces.user_id = {TASK_ADAPTER_USER_ID!r} (the task adapter's own "
            "writer), matched to the pack by query TEXT (no question id is persisted), newest "
            "row per question; query_language is the PACK's, never the router's [OPEN-4]"
        ),
        "index_note": (
            "km.answers has ONE index, answers_trace_idx (trace_id) — there is NO created_at "
            "index and none is claimed. The read is driven by retrieval_traces_ts_idx (ts, "
            "migration 0036) via `t.ts >= since`, scoped by `t.user_id`, inside a READ ONLY "
            f"transaction: statement_timeout {ANSWER_READBACK_STATEMENT_TIMEOUT}, work_mem "
            f"{ANSWER_READBACK_WORK_MEM}, LIMIT {limit} (OI-201, MINOR-6 / MINOR-2)"
        ),
    }
    return {"answers": answers, "capture": capture}


def language_policy_witness(answers: list[dict], gate: dict | None = None) -> dict:
    """The fastText SECOND WITNESS beside the gate — never the gate `[OPEN-4]`.

    `km.ingest.langdetect.predict_top_label` calls the lid.176 MODEL, so D-IMPL-191 forbids it
    behind a zero-tolerance rule; it is the finer reading and it is reported. Where the two
    disagree, the disagreement is the finding (PREREG-e6-w2 §4.3 (c)), so the count is carried.

    The model is a gitignored host-local asset (``models/lid.176.bin``), so its absence is
    recorded as ``status: "unavailable"`` with the reason — a missing witness never fails, and
    never silently reads as agreement.
    """
    try:
        from km.ingest.langdetect import predict_top_label
    except Exception as exc:  # noqa: BLE001 - any import fault is an unavailable witness
        return {
            "status": "unavailable",
            "instrument": "km.ingest.langdetect.predict_top_label",
            "reason": f"import failed: {exc}",
            "note": "the gate is language_policy_count and is unaffected [OPEN-4]",
        }
    gate_rows = {r.get("item_id"): r for r in (gate or {}).get("rows", [])}
    rows: list[dict] = []
    mismatches = 0
    disagreements = 0
    for row in answers:
        expected = str(row.get("query_language") or "")
        try:
            label, confidence = predict_top_label(str(row.get("answer") or ""))
        except Exception as exc:  # noqa: BLE001 - a missing model file is not a failing arm
            return {
                "status": "unavailable",
                "instrument": "km.ingest.langdetect.predict_top_label",
                "reason": f"predict failed: {exc}",
                "note": "the gate is language_policy_count and is unaffected [OPEN-4]",
            }
        mismatch = bool(expected) and label != expected
        mismatches += int(mismatch)
        gate_row = gate_rows.get(row.get("item_id"))
        if gate_row is not None and gate_row.get("comparable"):
            disagreements += int(bool(gate_row.get("mismatch")) != mismatch)
        rows.append(
            {
                "item_id": row.get("item_id"),
                "query_language": expected,
                "top_label": label,
                "confidence": confidence,
                "mismatch": mismatch,
            }
        )
    return {
        "status": "recorded",
        "instrument": "km.ingest.langdetect.predict_top_label",
        "answers": len(answers),
        "mismatches": mismatches,
        "disagreements_with_gate": disagreements,
        "note": (
            "REPORTED SECOND WITNESS, never the gate: predict_top_label calls the lid.176 "
            "fastText model and D-IMPL-191 admits only a non-model mechanism behind a "
            "zero-tolerance rule; the gate is language_policy_count (PREREG-e6-w2 §4.3)"
        ),
        "rows": rows,
    }


class TaskDsnRefused(RuntimeError):
    """`[B1]` The task leg was asked to run without a safe database to write to — exit 4."""


def task_dsn_database(dsn: str) -> str:
    """The database name in ``dsn``, or ``""``. Query string and userinfo are stripped first so
    a password containing ``/`` cannot be read as the path."""
    path = urlsplit(dsn).path
    return path.rsplit("/", 1)[-1] if path else ""


def _dsn_label(dsn: str | None = None) -> str:
    """The DATABASE NAME a DSN resolves to, and nothing else.

    The env DSN carries the `km` role's dev password; a run log that printed it would be a
    credential inside a record that gets committed (MINOR-8 / OI-398). So the label is the one
    field the reader needs — `km` vs `km_surge` is the whole question the window-2 runline
    asserts — read through `task_dsn_database`, which strips userinfo and the query string
    before it looks at the path. The HOST is deliberately not printed: ``urlsplit`` mis-parses
    the netloc of a DSN whose password contains ``/``, so a host read off it is not reliably
    the host. ``"(unset)"`` when there is no DSN in the environment at all — which the reader
    must be able to SEE rather than infer.
    """
    raw = os.environ.get("KM_DATABASE_URL") if dsn is None else dsn
    if not raw:
        return "(unset)"
    return task_dsn_database(raw) or "(none)"


def check_task_dsn(task_dsn: str | None) -> str:
    """`[B1]` The task leg's DSN, or raise `TaskDsnRefused`.

    ``km-eval run --suite task --adapter live`` is the ONE leg in this validator that writes.
    Its adapter answers each gold question through `km.retrieval.ask.run_ask`
    (`adapters_live_task.py`), and `run_ask` persists an `answers` row plus its
    `retrieval_traces` — production rows, written by a measurement, under the inherited
    `KM_DATABASE_URL` that `/etc/km/env` points at production `km`.

    So the DSN is REQUIRED and explicit (never inherited, never defaulted), and its database
    may not be `km`. A validator that has to be run carefully is a validator that will one day
    be run carelessly.
    """
    if not task_dsn:
        raise TaskDsnRefused(
            "the task leg needs an explicit --task-dsn. `km-eval run --suite task --adapter "
            "live` WRITES: run_ask persists an answers row and its retrieval_traces for every "
            "gold question, and with the inherited KM_DATABASE_URL those rows land in "
            "production km. Point it at a throwaway database (km_e6 / km_test)"
        )
    dbname = task_dsn_database(task_dsn)
    if dbname == "km":
        raise TaskDsnRefused(
            f"--task-dsn names database {dbname!r}: the task leg WRITES answers and "
            "retrieval_traces rows, and production km is not a measurement scratch space. "
            "Use km_e6 (or km_test)"
        )
    if not dbname:
        raise TaskDsnRefused(
            f"--task-dsn {task_dsn!r} names no database — refusing rather than guessing where "
            "the task leg's answers rows would land"
        )
    return task_dsn


def run_task_leg(
    paths: RunPaths,
    *,
    task_dsn: str | None = None,
    gold_root: Path | None = None,
    allow_synthetic_gold: bool = False,
    km_eval: str = "km-eval",
    dispatch_url: str | None = None,
    runner: Any = subprocess.run,
    answers: list[dict] | None = None,
    capture_answers: bool = False,
    fetch: Any = None,
    allow_unfenced: bool = False,
) -> dict:
    """WINDOW 2 ONLY `[B2]`: the task + retrieval suites and the language-policy count.

    Deliberately NOT dry-run in window 1 — ``km-generate`` / ``km-rerank`` / the retrieval
    embedders are not served while the machine carries the ingestion set, so a window-1
    invocation would measure a dead endpoint and record it as a failing arm.

    ``answers`` is the explicit override and wins. Otherwise ``capture_answers`` `[OPEN-4]`
    reads the emitted answers back out of ``task_dsn`` once the suites have run
    (`capture_leg_answers`), and the leg records ``status: "measured"`` with the count, the
    fastText witness beside it. Capture is OPT-IN at the API and ON in the CLI, deliberately:
    it opens a database connection, and a caller that merely forwards a DSN — a round-trip
    fixture, a unit test — must not be made to reach for one. Whenever nothing matched, the
    leg records NOT MEASURED with the reason; ``mismatches: 0`` over zero answers would be a
    pass nobody measured.

    ``task_dsn`` is REQUIRED `[B1]`: this is the only writing leg in the validator, and it
    writes into the database named here and nowhere else. See `check_task_dsn`.
    """
    dsn = check_task_dsn(task_dsn)
    # The leg's own start, taken BEFORE the suites write anything. A coarse pre-filter only:
    # the question-text match plus newest-row-wins is what makes the capture correct, so the
    # margin costs nothing but a slightly wider (still LIMIT-bounded) scan.
    since = datetime.now(UTC) - timedelta(seconds=ANSWER_READBACK_CLOCK_MARGIN_S)
    suites = run_suites(
        paths,
        suites=("task", "retrieval"),
        gold_root=gold_root,
        km_eval=km_eval,
        dispatch_url=dispatch_url,
        runner=runner,
        allow_unfenced=allow_unfenced,
        env={**os.environ, "KM_DATABASE_URL": dsn},
        # audit rows 3/5: never a number from a stub, and the leg says which adapter ran.
        require_live_adapter=True,
    )
    capture: dict | None = None
    empty_reason = ""
    if answers is None and capture_answers:
        questions = load_task_questions(gold_root)
        if not questions:
            root = Path(gold_root) if gold_root is not None else REPO_ROOT / "eval" / "gold"
            answers = []
            empty_reason = (
                f"no task questions under {root / 'task'}: the capture has nothing to match the "
                "km.answers rows to (no question id is persisted), so no answer can be "
                "attributed to a pack item [OPEN-4]"
            )
        else:
            captured = capture_leg_answers(dsn, questions, since=since, fetch=fetch)
            answers, capture = captured["answers"], captured["capture"]
            empty_reason = (
                f"the read-back matched none of the {len(questions)} pack questions in the "
                f"{capture['rows_read']} km.answers row(s) read from database "
                f"{capture['database']!r} (writer {capture['writer_user_id']!r}) — the suites "
                "wrote no answer this leg can attribute, so the check is UNMEASURED, never a "
                "passing zero [OPEN-4]"
            )
            clock_reason = _clock_refusal(capture, since)
            if clock_reason:
                answers, empty_reason = [], clock_reason

    language_policy: dict
    if answers is None:
        language_policy = dict(LANGUAGE_POLICY_NOT_MEASURED)
    elif not answers:
        # An EMPTY answer list is not a pass, whether it was captured or handed in.
        language_policy = _not_measured(
            empty_reason
            or "an empty `answers` list was supplied: zero answers is UNMEASURED, never a "
            "passing zero [OPEN-4]"
        )
    else:
        gate = language_policy_count(answers)
        witness = language_policy_witness(answers, gate)
        missing = list(capture["questions_without_answer"]) if capture is not None else []
        if missing:
            # `MAJOR-1`: a PARTIAL leg is WITHHELD (PREREG-e6-w2 §0 row 44), never rendered as a
            # measured zero-tolerance reading. The gate and witness numbers are kept — under a
            # NON-GATING key, so the scorecard's `status == "measured"` branch cannot reach
            # `mismatches` and withholds on the reason instead. `run_ask` can persist a trace and
            # no answer, so this is an observed shape, not a hypothetical one.
            language_policy = {
                "status": "partial",
                "reason": (
                    f"{len(missing)} of {capture['questions'] if capture else 0} pack questions "
                    f"have no attributable answer: {missing} — a partial leg is WITHHELD "
                    "(PREREG-e6-w2 §0), never rendered as a measured zero-tolerance reading"
                ),
                "n_items": capture["questions"] if capture else len(answers),
                "n_items_scored": len(answers),
                "partial_reading": {**gate, "witness": witness},
            }
        else:
            language_policy = {
                "status": "measured",
                **gate,
                "witness": witness,
            }
    if capture is not None:
        language_policy["capture"] = capture
    body = {
        "tier": "tier2",
        "leg": "task",
        "window": paths.window,
        "trust_label": TRUST_W2,
        "suites": {
            name: {k: v for k, v in b.items() if k != "report"} for name, b in suites.items()
        },
        "reports": {name: b.get("report") for name, b in suites.items()},
        # audit rows 3/5: WHICH gold and WHICH adapter, in the artefact. A reading whose pack
        # and adapter are a matter of memory is a reading of something unknown — `eval/gold` is
        # the Wave-2 synthetic pack and `stub-perfect` is km-eval's default. The CLI resolves
        # ONE absolute root (`resolve_gold_root`) and hands it here, so this names the pack the
        # subprocess scored AND the pack `load_task_questions` read the ids from (MAJOR-2).
        "gold_root": str(gold_root) if gold_root is not None else None,
        "gold_root_note": (
            "the absolute root passed to both `km-eval --gold` and `load_task_questions`. None "
            "only when a caller passed none AND km.toml carries no [eval].gold_root — the CLI "
            f"always resolves one, and on {W2_RETRIEVAL} it refuses a root outside "
            f"{W2_REAL_GOLD_REL} before the leg runs unless --allow-synthetic-gold (OI-341)"
        ),
        "allow_synthetic_gold": bool(allow_synthetic_gold),
        "adapter_kind": {name: b.get("adapter_kind") for name, b in suites.items()},
        "language_policy": language_policy,
        # OI-398 `MINOR-4`: the artefact names the database it wrote to, with the credential
        # masked. Rotation and the repo-wide scrub stay W8-3.
        "db_written_to": redact_dsn(dsn),
        "db_database": task_dsn_database(dsn),
        "db_note": (
            "the task suite WRITES (run_ask persists answers + retrieval_traces); it ran with "
            "KM_DATABASE_URL forced to the database named above, never the inherited one [B1]"
        ),
        "note": "window 2 only: the retrieval/generation set is not served in window 1 [B2]",
        "ran_utc": utc_now(),
    }
    stamp(paths, body)
    write_json(paths.tier("tier2") / "task.json", body)
    return body


# ------------------------------------------------------------------------------- CLI


def _cmd_tier2(args: argparse.Namespace) -> int:
    from km.claims.extract import _ext_cfg
    from km.common.config import load_config
    from km.common.llm import LLMClient

    # The ``--legs`` default is per WINDOW (`default_legs`, audit row 2): the parser's default
    # is None so an OMISSION can mean something different on a window whose plane is different.
    legs_raw = args.legs if args.legs is not None else ",".join(default_legs(args.window))
    legs = [leg.strip() for leg in str(legs_raw).split(",") if leg.strip()]
    unknown = [leg for leg in legs if leg not in LEGS]
    if unknown:
        # MINOR-4: every REFUSAL goes to stderr, none to stdout. The bracket tees both today, so
        # nothing is lost either way — but a refusal on the stream the run log reads as RESULTS
        # is one an operator can pipe away without noticing, and four refusals on two streams is
        # a distinction that means nothing.
        print(f"tier2: unknown leg(s) {unknown}; known: {list(LEGS)}", file=sys.stderr)
        return 2
    # Audit rows 1/2, BEFORE anything is constructed: a leg whose engines are not served must
    # not first open an LLM client, and must never write an `ok: false` body that reads as a
    # measurement.
    refusal = refuse_w1_only_legs(legs, args.window)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    # Both refusals happen BEFORE anything is constructed: a wrong invocation must not
    # first open an LLM client or touch the dispatcher.
    # W8-1 lane C: `surge` joins `task` in BOTH refusals. It answers through the same `run_ask`
    # path on the same retrieval/generation stack, so it is window 2 only and it WRITES.
    writing = [leg for leg in ("task", "surge") if leg in legs]
    if writing and args.window != W2_RETRIEVAL:
        print(
            f"tier2: the {'/'.join(writing)} leg is window 2 only (--window {W2_RETRIEVAL}) [B2]",
            file=sys.stderr,
        )
        return 2
    if writing:
        # B1: refuse BEFORE the config load, the LLM client and the dispatcher probe. These are
        # the legs that write, and where they write is checked first or not at all.
        try:
            check_task_dsn(args.task_dsn)
        except TaskDsnRefused as exc:
            print(f"tier2: {exc}", file=sys.stderr)
            return 4

    cfg = load_config()
    ext = _ext_cfg(cfg)
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    gold_root = Path(args.gold) if args.gold else None
    # Audit rows 5/10 + round 1 MAJOR-2: ONE ABSOLUTE root, resolved here and used by every
    # reader of it on the task path. `--gold`'s absence resolves to km.toml `[eval].gold_root`
    # — which IS the synthetic pack — inside the `km-eval` subprocess, so the refusal has to see
    # that value; and a RELATIVE `--gold` is resolved against the REPO ROOT by this check but
    # against the CWD by `km-eval` (`km.evalx.cli._gold_root` returns an explicit Path as given)
    # and by `load_task_questions`. Resolving once and handing THAT to the task leg is what
    # makes "one flag feeds both" true — otherwise the leg can score one pack while the
    # language-policy capture reads the ids of another and matches 0 of 31. Still before any
    # plane call: `load_config` reads a TOML file.
    allow_synthetic_gold = bool(getattr(args, "allow_synthetic_gold", False))
    effective_gold = resolve_gold_root(gold_root, cfg)
    gold_refusal = check_w2_gold_root(
        effective_gold, window=args.window, allow_synthetic=allow_synthetic_gold
    )
    if gold_refusal and any(leg in legs for leg in ("task", "suites")):
        print(gold_refusal, file=sys.stderr)
        return 2
    client: Any = None

    def need_client() -> Any:
        nonlocal client
        if client is None:
            client = LLMClient(cfg)
            client.require_ready()
        return client

    allow_unfenced = bool(args.allow_unfenced)
    resolved: dict[str, Any] = {}

    def need_dispatch_url() -> str | None:
        """M2: an explicit flag wins, otherwise the client's own dispatch URL — the same
        fallback tier0 and the scope probe use. Without it the identity fence silently
        no-ops, which is why no leg reads ``args.dispatch_url`` directly."""
        if "dispatch_url" not in resolved:
            resolved["dispatch_url"] = args.dispatch_url or need_client().dispatch_url
        return resolved["dispatch_url"]

    def need_width() -> int:
        """The self-load width: the SERVED engines' dispatcher cap SUM (design §1.3, as
        corrected by OI-434 — it was ``8 x served`` over the literal two-engine set, and the
        tensor-parallel serve is ONE engine capped 16). With no dispatcher answer there is
        nothing to count, so one engine is the conservative default. The alias set is read
        from `[extraction].endpoints` and the arithmetic is `common.default_width`, so tier 2
        and the scope/gfail/polarity legs cannot drift apart on what full load is."""
        if "width" not in resolved:
            if args.width:
                resolved["width"] = int(args.width)
            else:
                aliases = list(extract_alias_csv().split(","))
                resolved["width"] = default_width(engine_identity(need_dispatch_url()), aliases)
        return int(resolved["width"])

    if "suites" in legs:
        # W8-2-P0 (window plan section 8.2 step 0, the harness minor): the `suites` leg has no
        # DSN flag of its own — it inherits `KM_DATABASE_URL`, and `/etc/km/env` points that at
        # production `km`. The window-2 runline exports the clone in the SAME shell and asserts
        # it there, but that assertion lives in the shell rather than in the process that
        # matters. So the leg PRINTS what it actually resolved, into the run log, REDACTED
        # (`os.environ` carries the dev password and the gateway key; MINOR-8 / OI-398 — a run
        # log is a record, not a secret store). `db_written_to` in each body carries the rest.
        print(f"[suites] resolved KM_DATABASE_URL -> database {_dsn_label()}")
        # Task 1c: and WHICH read identifies the stack the suites are fenced against — the
        # dispatcher's extract-only map on window 1, the [OPEN-10] serving pin on window 2.
        # It is a refusal the operator hits before any plane call, so it belongs in the log
        # line next to the DSN rather than only inside the bodies.
        print(f"[suites] identity fence source: {_fence_source_for_window(paths.window)}")
        for suite, body in run_suites(
            paths,
            gold_root=gold_root,
            km_eval=args.km_eval,
            dispatch_url=need_dispatch_url(),
            allow_unfenced=allow_unfenced,
        ).items():
            flag = "ok" if body["ok"] else f"FAILED rc={body['returncode']}"
            if body["timed_out"]:
                flag = f"TIMED OUT after {body['timeout_s']}s"
            print(f"[suite {suite}] {flag} voided={body['voided']} wall={body['wall_s']:.1f}s")
    if "stability" in legs:
        body = stability(
            paths,
            cfg=cfg,
            gold_root=gold_root,
            limit=args.limit,
            width=need_width(),
            dispatch_url=need_dispatch_url(),
            resume=bool(args.resume),
            allow_unfenced=allow_unfenced,
        )
        print(
            f"[stability] shipped={body['jaccard_shipped']:.4f} "
            f"strict={body['jaccard_strict']:.4f} "
            f"divergence={body['jaccard_divergence']:.4f} "
            f"tau={body['tau_stability']} passing={body['passing']} "
            f"items={body['n_items_scored']}/{body['n_items']} width={body['width']} "
            f"voided={body['voided']} (no gate written)"
        )
    if "realcorpus" in legs:
        from km.common.config import driver_dsn
        from km.common.db import make_engine
        from model_validator import realcorpus_leg

        driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
        body = realcorpus_leg.run(
            paths,
            client=need_client(),
            cfg=cfg,
            engine=make_engine(cfg),
            limit=args.limit,
            width=need_width(),
            resume=bool(args.resume),
            silver=Path(args.silver) if args.silver else None,
            dispatch_url=need_dispatch_url(),
            allow_unfenced=allow_unfenced,
        )
        print(
            f"[realcorpus] claims={body['n_claims']} facts={body['n_facts']} "
            f"recall={body['deterministic_floor_recall']}"
        )
    if "ocr" in legs:
        from model_validator import ocr_arm

        ocr_arm.cli(
            argparse.Namespace(
                run_root=args.run_root,
                window=args.window,
                arm=args.arm,
                ocr_alias=args.ocr_alias,
                # [Y1]: None -> `ocr_arm.PACKS`, the two w1 constants, so a w1 re-run reads
                # the population it always read and its record renders unchanged.
                ocr_pack=args.ocr_pack,
                limit=args.limit,
                width=args.width,
                no_check_images=args.no_check_images,
                resume=args.resume,
            )
        )
    if "throughput" in legs:
        floor, floor_source = resolve_min_decode_tps(
            ext, window=args.window, override=args.min_decode_tps
        )
        body = throughput(
            paths,
            client=need_client(),
            alias=args.alias,
            width=need_width(),
            min_decode_tps=floor,
            floor_source=floor_source,
            dispatch_url=need_dispatch_url(),
            allow_unfenced=allow_unfenced,
        )
        print(
            f"[throughput] streams={body['streams_ok']}/{body['streams']} "
            f"aggregate_tps={body['aggregate_tps']} "
            f"per_stream_tps_min={body['per_stream_tps_min']} "
            f"floor={body['min_decode_tps']} ({floor_source['source']}) "
            f"passing={body['passing']}"
        )
    if "task" in legs:
        body = run_task_leg(
            paths,
            task_dsn=args.task_dsn,
            # MAJOR-2: the RESOLVED absolute root, so `km-eval` and `load_task_questions` read
            # the same pack. The w1 legs below keep the un-resolved `gold_root` — their argv is
            # frozen by two pins and must not change.
            gold_root=effective_gold,
            allow_synthetic_gold=allow_synthetic_gold,
            km_eval=args.km_eval,
            dispatch_url=need_dispatch_url(),
            # `[OPEN-4]`: a real run ALWAYS reads its answers back — the leg exists to measure
            # the emitted language, and `--no-capture-answers` is the escape hatch, not the
            # default posture.
            capture_answers=not args.no_capture_answers,
            allow_unfenced=allow_unfenced,
        )
        policy = body["language_policy"]
        # a PARTIAL leg carries its numbers under the non-gating `partial_reading` key [MAJOR-1]
        reading = policy.get("partial_reading") or policy
        witness = reading.get("witness", {})
        cap = policy.get("capture") or {}
        print(
            f"[task] language_policy={policy['status']} [B2] "
            f"mismatches={reading.get('mismatches')} "
            f"comparable={reading.get('comparable')} "
            f"matched={cap.get('matched')}/{cap.get('questions')} "
            f"witness={witness.get('status')}/{witness.get('mismatches')} "
            f"(gate = language_policy_count; fastText is the witness [OPEN-4])"
        )
    if "surge" in legs:
        from model_validator import surge_leg

        body = surge_leg.run_surge_leg(
            paths,
            surge_dsn=args.task_dsn,
            pack_dir=args.surge_pack,
            derived_root=args.derived_root or Path(cfg.paths["derived"]),
            k=int(args.surge_k),
            replay=args.surge_replay,
            clone_parity=args.surge_clone_parity,
            resume=bool(args.resume),
            dispatch_url=need_dispatch_url(),
            allow_unfenced=allow_unfenced,
        )
        # Counts only — the surge is report-only by owner charter, so there is no verdict to
        # print and printing one would be the first place a reader looked for it.
        print(
            f"[surge] items={body['n_items_scored']}/{body['n_items']} "
            f"failed={body['units_failed']} width={body['width']} "
            f"in_flight_max={body['max_in_flight_at_submit']} "
            f"clean={body['items_clean']} voided={body['voided']} (report-only, no bar)"
        )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "tier2", help="regression packs: km-eval suites, stability, real corpus, OCR, throughput"
    )
    p.add_argument("--run-root", required=True, help="the …/e6 run directory")
    p.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    p.add_argument("--arm", required=True)
    p.add_argument(
        "--legs",
        default=None,
        help=f"comma list of {list(LEGS)}; default per window (`default_legs`): "
        f"{list(W1_LEGS)} on an ingestion window, {list(W2_LEGS)} on {W2_RETRIEVAL}, which "
        "admits no other leg",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=None,
        help="PREFIX SLICE of the pack (not a sample) — DRY RUNS ONLY, never evidential [m3]",
    )
    p.add_argument(
        "--width",
        type=int,
        default=None,
        help="self-load width; default 8 x served extract engines, and the throughput leg's "
        "stream count",
    )
    p.add_argument("--alias", default="km-extract-1", help="chat alias for the throughput leg")
    p.add_argument("--ocr-alias", default="km-ocr")
    p.add_argument(
        "--ocr-pack",
        default=None,
        help="OCR silver pack directory, or a comma list of them; default: the two frozen w1 "
        "packs (eval/silver/ocr-fable{,-ru}). Each pack's sample-manifest.jsonl sha256 is "
        "recorded in ocr.json — the cross-arm page-identity mechanism [Y1]",
    )
    p.add_argument("--gold", default=None, help="gold root (default: km.toml [eval].gold_root)")
    p.add_argument(
        "--allow-synthetic-gold",
        action="store_true",
        help=f"window 2 only: score a gold root OUTSIDE {W2_REAL_GOLD_REL}. The default root "
        "is the Wave-2 SYNTHETIC pack whose anchors are not in the real manifest (OI-341), so "
        "this says you mean it — DRY RUNS ONLY",
    )
    p.add_argument(
        "--no-capture-answers",
        action="store_true",
        help="do NOT read the task leg's emitted answers back out of --task-dsn; the "
        "language-policy check then records not_measured with the reason [OPEN-4]",
    )
    p.add_argument("--km-eval", default="km-eval")
    p.add_argument("--dispatch-url", default=None, help="default: the LLM client's own")
    p.add_argument(
        "--allow-unfenced",
        action="store_true",
        help="run the suite/task legs without an engine-identity fence — DRY RUNS ONLY [M2]",
    )
    p.add_argument(
        "--silver",
        default=None,
        help="realcorpus silver file (default: the frozen silver-final.jsonl) [M9]",
    )
    p.add_argument(
        "--min-decode-tps",
        type=float,
        default=None,
        help="default: bars.toml [tier2].min_decode_tps, else km.toml [extraction] [m5]",
    )
    p.add_argument(
        "--task-dsn",
        default=None,
        help="REQUIRED for the task leg: the database km-eval's live task adapter writes its "
        "answers/retrieval_traces rows into. Must NOT be production `km` [B1]",
    )
    p.add_argument(
        "--surge-pack",
        default="eval/real/gold/surge",
        help="surge leg: the frozen pack directory (manifest.json + items.jsonl)",
    )
    p.add_argument(
        "--derived-root",
        default=None,
        help="surge leg: the derived root the pack's quotes and the citation check resolve "
        "against (default: km.toml [paths].derived)",
    )
    p.add_argument(
        "--surge-k",
        type=int,
        default=SURGE_DEFAULT_K,
        help="surge leg: grading fan-out. NOT a second admission authority — every model call "
        "self-admits at km-dispatch /acquire (OI-390)",
    )
    p.add_argument(
        "--surge-clone-parity",
        type=Path,
        default=None,
        help="surge leg: REQUIRED for a LIVE leg (PREREG §9 refusal 3) — the committed JSON "
        "parity record of the clone against `km`, as written by "
        "scripts/oi341/clone_parity_record.py. The driver refuses a live leg without it; a "
        "--surge-replay leg needs none",
    )
    p.add_argument(
        "--surge-replay",
        default=None,
        help="surge leg: a recorded raw.jsonl to replay instead of calling the plane — the "
        "DRY-RUN path, never evidential",
    )
    p.add_argument("--no-check-images", action="store_true", help="skip the OCR image pre-check")
    p.add_argument("--resume", action="store_true", help="continue an interrupted raw.jsonl")
    p.set_defaults(func=_cmd_tier2)
