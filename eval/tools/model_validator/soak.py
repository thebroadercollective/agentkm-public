"""E6 round 1b — the SERVING SOAK (plan §2.6 ``[W3]``, §3 ``[X12]``, decision 4 / OI-289).

Window 1 lost engines mid-window (OI-289) and nothing in the harness could say whether a serve
had ever been held under load before an arm's numbers were taken. Rev 4 answered that with a
"pre-registered precondition" that had no tool, no artefact and no reader. This module is the
tool; ``arm-register`` (exit 7) and the scorecard's ``_soak_block``/``require_soak`` withhold
are the readers. ``arm-register`` lives in lane E3 and CALLS :func:`soak_refusal` by name
(`arms._soak_refusal`, S71 merge) — it carried a copy while the lanes ran in parallel and the
two drifted once, so the copy was deleted at the merge. `REFUSAL_FIXTURES` now pins the
DOOR's own verdicts (and, structurally, that every refusal branch has a case behind it); what
still spans the two lanes is the WRITER: ``arms._soak_binding_refusal`` reads ``window``,
``arm`` and ``engine_identity_after[alias]["weights"]`` off this module's output, and
``test_the_writer_stamps_every_key_arm_registers_doors_read`` is where a rename of one of
those fails.

What it does: for ``--minutes`` it keeps ``--extract-width`` extract requests and
``--ocr-width`` OCR page requests in flight against the serve that is about to be measured
(the wall clock recorded overshoots ``--minutes`` by the drain tail), then writes ONE file,
``<run-root>/<window>/<arm>/soak.json``.

Six properties that are the mechanism, not implementation detail:

* **It writes exactly one file under the arm directory, and nothing to the database `[X12]`.**
  ``arm-register`` refuses (exit 6) an arm whose directory already holds any ``**/scored.json``,
  any ``**/raw.jsonl`` or any ``tier2/*.json`` / ``tier3/*.json`` (``arms._tier_outputs``), and
  the soak runs BEFORE registration — so a soak that dropped a raw log would make its own arm
  permanently unregisterable. Hence: no ``open_raw_log``, no ``tier()`` directory, no engine
  handed to any writer. ``test_soak_writes_only_soak_json`` is the guard.
* **The load is the PRODUCTION request shape, reused rather than re-implemented.** Extract goes
  through `common.extract_batch` (the same `km.claims.extract.extract_chunks` path the scope
  probe drives, cache-busted at ``extract.py:680``) over the scope pack's own items, cycled;
  OCR goes through `ocr_arm.transcribe` (production's escalate-once policy) over the OCR packs'
  pages. A soak that exercised a bespoke request shape would be a soak of the harness.
* **The engine-down count is read from PRODUCTION ``km.audit_log`` by PRIMARY KEY `[X5]`.** The
  dispatcher writes its alerts there (`km.dispatch.status.write_alert`, ``action =
  'dispatch.alert'``, ``ref->>'kind' = 'DISPATCH_ENGINE_DOWN'``), and no index covers
  ``(action, ts)`` — a ``ts``-bounded ``count(*)`` is a sequential scan of the whole audit log,
  OI-201's hazard exactly. So the soak brackets itself with two O(1) ``max(id)`` reads and
  counts inside that pkey range under a bounded subquery, a 5 s ``statement_timeout`` and a
  conservative ``work_mem``, read-only, in one short transaction.
* **The audit read WAITS for the dispatcher's mirror.** Alerts are queued, not written
  (`server.py:137-141`), and flushed on the housekeeper tick — skipped entirely with no DSN,
  and backed off 60 s after any write failure. So the soak polls for a ``dispatch.snapshot``
  row above the drain mark (snapshot and queued alerts go in ONE transaction) before it reads
  ``end_id``; an unconfirmed mirror writes ``dispatch_engine_down_count: null``, which the
  refusal treats as unread rather than as zero.
* **The journal cross-check never fails the soak on its own SILENCE.** ``journalctl -u
  km-dispatch.service`` over the same window is a SECOND witness, written synchronously; a
  missing binary or a permission denial records ``null`` plus the reason, and a cross-check
  that could abort a two-hour soak would be a worse instrument than no cross-check. But a
  journal that DISAGREES (more alert lines than the audit count) refuses: silence is not
  evidence, disagreement is.
* **Engine identity and build are recorded before AND after.** The served name comes from the
  dispatcher's ``engine_identity``; the build is `tier0.engine_versions`' MACHINE read of each
  engine's ``/version`` (`[X11]`) — never an operator-typed string. A serve that was restarted
  mid-soak shows as a before/after difference in the artefact instead of being invisible.

Construct validity (owner rule, session 70) for the value this feeds — ``arm-register``'s exit-7
refusal and the scorecard's tier-0 withhold:

* **(a) What property of the measured thing moves it** — the SERVE's ability to hold the
  pre-registered concurrency for the pre-registered duration without the dispatcher marking an
  engine down. It is deliberately a property of the serve, not of the weights.
* **(b) What else moves it** — the box (another tenant on the GPUs), the dispatcher's own
  ``DOWN_AFTER_CONSECUTIVE`` threshold, and the pack the load is drawn from (a shorter pack
  cycles faster). None of these is a model property, which is why the artefact is a
  PRECONDITION gate (pass/refuse) and never a rated bar.
* **(c) Ceiling/floor** — not a scale. ``dispatch_engine_down_count`` floors at 0 (the only
  passing value), ``requests.errors`` and ``threads_ended_before_deadline`` likewise, and
  ``minutes_under_load`` is bounded below by the pre-registered ``--minutes``. Wall-clock
  ``minutes`` is deliberately NOT the gated number: it carries a drain tail that GROWS with
  degradation, so it moves the wrong way. The WIDTHS are operator inputs, which is exactly why
  the door compares them to pre-registered constants (`REQUIRED_EXTRACT_WIDTH` /
  `REQUIRED_OCR_WIDTH`) rather than rating them, and why a non-zero request tally is required
  beside them: a flag is a claim about an intention, a request is evidence of an applied load.
  The ATTESTED ENGINE COUNT is no longer an operator input at all (round-3 F1):
  `attested_extract_aliases` derives it from the dispatcher's served ``engine_identity`` set,
  and `REQUIRED_EXTRACT_ENGINES` is what that derived number is compared to. Absence is a
  WITHHOLD, never a pass.
* **(d) Separation** — seven cases, seven readings. A 1-wide/0-OCR run separates on the widths
  and on ``requests.ocr`` (round-2 F1: before that it read identically to a 16+8 run). A pool
  that DIED at minute 1 separates on ``threads_ended_before_deadline`` (round-2 F4). A serve that answers every request for two
  hours records 0 down, 0 errors. A serve that CRASHES separates on the down count: window
  1's ``tier3.one-engine`` replicate ran with an engine down (OI-286/289) and would have
  refused here. A serve that WEDGES — answering nothing while the gateway returns 408s, which
  are <500 and reset the dispatcher's failure run — separates only on ``requests.errors``,
  which is why that is a refusal and not a report key. A one-engine serve named twice on the
  command line separates on ``attested_extract_engines`` only because that value is DERIVED
  from the dispatcher (round-3 F1) — as ``len(--aliases)`` it read 2 for the same machine.
  A serve RESTARTED at minute 60 — new weights, or an engine that never came back — separates
  on ``engine_identity_before``/``_after`` (round-3 F2) and on nothing else: the dispatcher's
  three-strike DOWN rule does not fire on a clean restart and the retry ladder hides the gap.

Usage::

    python -m model_validator soak --run-root eval/reports/session-N/e6 \\
        --window w1b-ingestion --arm incumbent --minutes 120 \\
        --dispatch-url "$KM_DISPATCH_URL"
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from model_validator import ocr_arm, scope_probe, tier0
from model_validator.common import (
    DEFAULT_WINDOW,
    WINDOWS,
    RunPaths,
    dispatch_snapshot,
    extract_batch,
    make_chunk,
    sha256_file,
    utc_now,
    write_json,
)

__all__ = [
    "DRY_RUN_REL",
    "DRY_RUN_MAX_REQUESTS",
    "GENERATE_ALIAS",
    "PLANE_GENERATION",
    "PLANE_INGESTION",
    "FIXTURE_GENERATION_LOAD",
    "GENERATION_REFUSAL_FIXTURES",
    "REFUSAL_FIXTURES",
    "REQUIRED_EXTRACT_ENGINES",
    "REQUIRED_EXTRACT_WIDTH",
    "REQUIRED_OCR_WIDTH",
    "SOAK_REL",
    "IDENTITY_FIELDS",
    "LoadUnruled",
    "W2_ATTESTED_ALIASES",
    "WINDOW_LOAD",
    "WindowLoad",
    "allowed_empty_answers",
    "attested_serving_aliases",
    "audit_down_count",
    "composer_load_messages",
    "dedupe_aliases",
    "required_generate_requests",
    "run_generation_soak",
    "window_load",
    "audit_down_events",
    "alias_refusal",
    "attested_extract_aliases",
    "audit_max_id",
    "mirror_flushed",
    "engine_identity_block",
    "journal_down_count",
    "pack_shas",
    "run_soak",
    "soak_refusal",
    "unattested_extract_aliases",
    "unserved_aliases",
    "wait_for_mirror",
    "window_refusal",
]

#: The ONE file a soak writes under the arm directory. Pinned equal to `scorecard.SOAK_REL`
#: by ``test_soak_rel_matches_the_scorecard`` — the writer and the reader must not drift.
SOAK_REL = "soak.json"

#: Where ``--dry-run`` writes, and the ONE name it may write. NEVER `SOAK_REL`: the arm
#: directory's registrable artefact is the real soak, and a dry run that landed under that name
#: would be a two-request file `arm-register` reads as a passed precondition (and, with
#: ``--force`` absent, one the real soak then refuses to overwrite at exit 6). The name is also
#: outside `arms._tier_outputs`' patterns, so a dry run cannot make its own arm unregisterable.
DRY_RUN_REL = "soak.dry-run.json"

#: The request ceiling a ``--dry-run`` may issue, in TOTAL across every pool. A dry run exists
#: to walk the code path on the live plane, not to buy model time: the pools stop as soon as the
#: tally reaches it, whatever ``--minutes`` says, and the body records ``dry_run: true`` plus
#: ``exit_reason: "dry-run-cap"`` when the cap is what ended it.
DRY_RUN_MAX_REQUESTS = 30

#: The dispatcher unit whose journal is the cross-check witness.
DISPATCH_UNIT = "km-dispatch.service"

#: The alert row the count is over (`km.dispatch.status`: ACTION_ALERT, ``ref.kind``).
ALERT_ACTION = "dispatch.alert"
ALERT_KIND = "DISPATCH_ENGINE_DOWN"

#: The subquery's row cap `[X5]`. A soak that produced 1000 engine-down alerts has failed a
#: hundred times over; the cap exists so a pathological range can never cost a scan.
ALERT_LIMIT = 1000

#: Conservative per-statement memory for the ad-hoc read on the LIVE `km` database (OI-201).
AUDIT_WORK_MEM = "4MB"
AUDIT_STATEMENT_TIMEOUT = "5s"

#: The dispatcher's periodic snapshot row (`km.dispatch.status.ACTION_SNAPSHOT`). Its presence
#: with an id ABOVE the drain mark is the PROOF that the audit mirror flushed: `_mirror`
#: (`server.py:386-389`) writes the snapshot row and every queued alert in ONE transaction, so
#: a snapshot the soak can see means every alert queued before it is already in the table.
SNAPSHOT_ACTION = "dispatch.snapshot"

#: How long to wait for that proof, and how often to look. The dispatcher writes a snapshot
#: every ``SNAPSHOT_EVERY_S`` = 60 s and backs off ``SNAPSHOT_BACKOFF_S`` = 60 s after a failed
#: write, so three intervals covers one full backoff plus two clean ticks.
MIRROR_WAIT_S = 180.0
MIRROR_POLL_S = 5.0

#: The prefix `_raise_alert` logs (`server.py:137`, ``"dispatch alert %s: %s"``). The
#: queue-full line (`server.py:140`) also names the kind, so a bare substring over-counts.
JOURNAL_ALERT_PREFIX = f"dispatch alert {ALERT_KIND}:"

#: Float slop on the duration comparison. `minutes` is a measured wall clock, so an exact
#: equality would refuse a soak that ran 120.0000000001 minutes. The compared value is
#: ``minutes_under_load`` (the held span), never wall-clock ``minutes``.
MINUTES_EPSILON = 1e-9

#: The PRE-REGISTERED concurrency the door reads (plan §2.6 `[W3]`, decision 4 as RULED in
#: S70: "16-wide extract + 8-wide OCR for two hours"), and the number of extract engines the
#: production serve carries — the two-engine set the throughput leg is read on at k=16. These
#: are `soak_refusal`'s DEFAULTS, so `arm-register` gets them without knowing they exist;
#: lowering one is an owner waiver and belongs in `PREREG-e6-1b` in writing.
REQUIRED_EXTRACT_WIDTH = 16
REQUIRED_OCR_WIDTH = 8
REQUIRED_EXTRACT_ENGINES = 2

#: The two planes a soak can load. The window decides which, because the machine serves EITHER
#: the ingestion set OR the retrieval set and never both (CLAUDE.md): a ``w2-retrieval`` soak
#: issuing extraction batches would be asserting the ingestion widths against an unserved
#: ``km-extract`` — a soak that fails for the wrong reason — and one that skipped them would be
#: a soak that passes by measuring nothing (`[OPEN-2]`, window plan section 8.2 step 0).
PLANE_INGESTION = "ingestion"
PLANE_GENERATION = "generation"

#: The window-2 load's ALIASES. ``km-generate`` is the one the load is ISSUED against (it is the
#: alias the candidate is served behind); the other three are ATTESTED siblings — identity and
#: ``/version`` recorded before and after — because a retrieval answer is composed from all four
#: and a rerank engine restarted at minute 60 is as much a moved serve as the generator is.
#: Attestation is not steering: exactly the rule `--aliases` follows on the ingestion plane.
GENERATE_ALIAS = "km-generate"
W2_ATTESTED_ALIASES: tuple[str, ...] = (
    GENERATE_ALIAS,
    "km-rerank",
    "km-embed-text-retrieval",
    "km-embed-visual-retrieval",
)


@dataclass(frozen=True)
class WindowLoad:
    """The PRE-REGISTERED load shape one window's soak is read against.

    One object rather than three loose ints because the two planes pre-register different
    numbers and a door that read ``extract_width`` off a generation soak would be reading a key
    the writer has no honest value for. ``source`` names WHERE the numbers came from, and is
    printed by the CLI: "16/8/2 out of soak.WINDOW_LOAD" and "8 out of
    bars-w2-retrieval.toml [soak]" are different pre-registrations and the run log says which.
    """

    plane: str
    source: str
    #: PLANE_INGESTION only.
    extract_width: int = 0
    ocr_width: int = 0
    extract_engines: int = 0
    #: PLANE_GENERATION only. ``applied_load_floor`` is a RATE — completed generate requests per
    #: minute-under-load per width unit; see `required_generate_requests`.
    generate_width: int = 0
    applied_load_floor: float = 0.0
    attested_engines: int = 0
    #: PLANE_GENERATION only, OI-409 (owner act 13 / R6). The share of ``requests.generate``
    #: that may come back as `LLMEmptyAnswer` — a SEPARATE tally from transport failures, and
    #: its own refusal. 0.0 means "no empty answer is tolerated": the strict reading, which is
    #: what a hand-built load with no ruling gets.
    empty_answer_max_fraction: float = 0.0


#: The load per window `[OPEN-2]`. The two PINNED ingestion windows keep TODAY's constants, by
#: reference rather than by literal, so the door they read is the door they have always read and
#: their frozen bars files are untouched (`test_windows_*` pins both).
#:
#: ``w2-retrieval`` is ``None`` ON PURPOSE: its three numbers are the OWNER's act 13 and live in
#: ``bars-w2-retrieval.toml``'s ``[soak]`` section, unpinned until he rules them. Until then
#: `window_load` raises `LoadUnruled` and a w2 soak refuses before it issues a request — which
#: is the whole point of the pre-step: an artefact asserting a load nobody pre-registered is
#: exactly the "passes by measuring nothing" case.
WINDOW_LOAD: dict[str, WindowLoad | None] = {
    WINDOWS[0]: WindowLoad(
        plane=PLANE_INGESTION,
        source="soak.WINDOW_LOAD",
        extract_width=REQUIRED_EXTRACT_WIDTH,
        ocr_width=REQUIRED_OCR_WIDTH,
        extract_engines=REQUIRED_EXTRACT_ENGINES,
    ),
    WINDOWS[1]: WindowLoad(
        plane=PLANE_INGESTION,
        source="soak.WINDOW_LOAD",
        extract_width=REQUIRED_EXTRACT_WIDTH,
        ocr_width=REQUIRED_OCR_WIDTH,
        extract_engines=REQUIRED_EXTRACT_ENGINES,
    ),
    WINDOWS[2]: None,
}


#: The ingestion windows' shared load, named once so the CLI's ``--extract-width`` /
#: ``--ocr-width`` defaults are a REFERENCE to the pre-registration rather than a second copy of
#: it. Both pinned windows carry the same numbers, and `test_windows` pins that they do.
_W1_LOAD = WINDOW_LOAD[WINDOWS[0]]
assert _W1_LOAD is not None  # noqa: S101 - a module-level invariant, not a test assertion


def _ingestion_aliases_default() -> str:
    """``--aliases``' ingestion default: the CONFIGURED extract engines (OI-434, 2026-09-20).

    It was the flag's original literal ``"km-extract-1,km-extract-2"``. That was the serve both
    PINNED ingestion windows were soaked on, and nothing about those records moves — their
    alias sets live in their own ``soak.json`` / ``arms.json``. What moves is what a NEW soak
    defaults to: on the tensor-parallel serve the retired alias answers nothing, and a soak
    whose flag names it fails its own identity reads instead of saying what happened.

    ⚠ `REQUIRED_EXTRACT_ENGINES` is NOT touched by this. It is 2 because the two pinned
    ingestion windows pre-registered 2 (`PREREG-e6-1b.md` §9 refusal 10), so a soak on the
    one-engine serve REFUSES under the w1/w1b pre-registration — loudly, and correctly: a
    future ingestion window pre-registers its own number in `WINDOW_LOAD`.
    """
    from extract_engines import extract_alias_csv

    return extract_alias_csv()


class LoadUnruled(RuntimeError):
    """This window's soak load is not pre-registered anywhere a reader can find it."""


def window_load(window: str, *, bars_path: Path | None = None) -> WindowLoad:
    """The pre-registered load for ``window``. Raises `LoadUnruled` when it is not ruled yet.

    Two sources, in this order and no other: `WINDOW_LOAD` (the ingestion constants, pinned in
    ``PREREG-e6-1b.md`` section 9 refusals 8 and 10), then the window's canonical bars
    ``[soak]`` section for a window `WINDOW_LOAD` deliberately leaves ``None``. There is no
    third: an operator flag is not a pre-registration, which is the finding the widths grew a
    door for in the first place (round-2 F1).
    """
    from model_validator import bars as B

    if window not in WINDOWS:
        raise LoadUnruled(f"{window!r} is not a known window ({list(WINDOWS)})")
    ruled = WINDOW_LOAD.get(window)
    if ruled is not None:
        return ruled
    path = Path(bars_path) if bars_path is not None else B.canonical_bars(window)
    try:
        loaded = B.load(path)
    except (B.BarsInvalid, FileNotFoundError, OSError, tomllib.TOMLDecodeError) as err:
        raise LoadUnruled(
            f"{window}'s soak load is read from {path} [soak], and that file did not load "
            f"({type(err).__name__}: {err})"
        ) from err
    unruled = B.soak_missing(loaded)
    if unruled:
        raise LoadUnruled(
            f"{window}'s soak load is UNRULED — owner act 13. {path} has no [soak] "
            f"pre-registration for {unruled} (the keys are {list(B.SOAK_KEYS)}). This window "
            "has no module constant on purpose: PREREG-e6-w2 [OPEN-2] records that "
            "REQUIRED_EXTRACT_WIDTH = 16 / REQUIRED_OCR_WIDTH = 8 are INGESTION numbers, so a "
            "retrieval-window soak run against them asserts a load this plane never held. Ask "
            "the owner to rule generate_width, applied_load_floor, attested_engines and "
            "empty_answer_max_fraction, write them into that [soak] section, and re-run"
        )
    section = B.soak_section(loaded)
    return WindowLoad(
        plane=PLANE_GENERATION,
        source=f"{path} [soak]",
        generate_width=int(section["generate_width"]),
        applied_load_floor=float(section["applied_load_floor"]),
        attested_engines=int(section["attested_engines"]),
        empty_answer_max_fraction=float(section["empty_answer_max_fraction"]),
    )


#: Relative slop on the applied-load product (see `required_generate_requests`). Sized far
#: above double-precision representation error (~1e-16 relative) and far below one request in
#: any tally this door will ever see, so it can only ever undo a 144 -> 145.
_RATE_EPSILON = 1e-9


def required_generate_requests(load: WindowLoad, minutes_required: float) -> int:
    """The APPLIED-LOAD floor as a request COUNT: ``ceil(floor x width x minutes)``, min 1.

    The ingestion door's refusal 9 is a count floor of "not zero" — the only evidence a width
    flag was ever behind a request. On a generation plane that degenerate form is too weak to
    be worth anything: one composer-shaped answer in two hours would clear it. So the floor is
    pre-registered as a RATE and multiplied out here, which also makes ONE ruled number readable
    against a 0.5-minute dry run and the 120-minute soak alike. Never below 1: a soak with no
    request behind its width is not an applied load at any duration.

    ⚠ The ceiling is taken with a RELATIVE epsilon. The ruled rate is a decimal fraction that
    binary floating point cannot hold exactly: act 13's ``0.1 x 12 x 120`` evaluates to
    144.00000000000003, and a bare ``ceil`` turns the owner's 144 into 145 — a floor one
    request above the one he ruled, which a soak that delivered EXACTLY the ruled load would
    refuse. The epsilon is scaled to the product so it stays a representation slop at any
    magnitude and can never absorb a whole request.
    """
    if load.applied_load_floor <= 0 or load.generate_width <= 0 or minutes_required <= 0:
        return 1
    product = load.applied_load_floor * float(load.generate_width) * float(minutes_required)
    return max(1, math.ceil(product - abs(product) * _RATE_EPSILON))


def allowed_empty_answers(load: WindowLoad, generate: int) -> int:
    """How many `LLMEmptyAnswer` answers the pre-registered bound tolerates (OI-409, R6).

    ``floor(fraction x requests.generate)``, so the bound is a SHARE of the load actually
    applied and reads the same against a 30-request dry run and a 1,440-request soak. A
    fraction of 0 (a hand-built `WindowLoad` with no ruling) tolerates none — unruled is
    strict, never permissive.

    WHY a separate tally at all: at the production composer turn (51,465 served tokens under an
    8,192-token reasoning budget) a request can spend the whole budget on the trace and return
    EMPTY at ``finish_reason: length``, which `km.common.llm`'s D-IMPL-13 defence raises after
    one retry. That is a property of the PROMPT SIZE this soak chose, not of whether the serve
    held under load — and refusal 7, the WEDGED-serve door, is the only door a 408-answering
    serve fails, so it was not relaxed. The two classes are counted apart and refused apart.
    """
    if load.empty_answer_max_fraction <= 0 or generate <= 0:
        return 0
    return int(math.floor(load.empty_answer_max_fraction * float(generate)))


#: Float slop on "did this load thread reach the deadline?". A thread exits its loop only at
#: or after the deadline, so any earlier exit is a death; the epsilon covers the clock read
#: between the last `time.monotonic()` check and the `finally`.
THREAD_EXIT_EPSILON_S = 0.5


def _die(code: int, message: str) -> None:
    print(f"SOAK REFUSED: {message}", file=sys.stderr)
    raise SystemExit(code)


# --------------------------------------------------------------------------- refusals


def window_refusal(window: str) -> str | None:
    """Why this window may not be soaked, or None `[Y4]`.

    The soak is a round-1b mechanism and `bars.reader_rules_apply` is the schema-2 predicate
    that says where 1b's reader rules bite. A ``w1-ingestion`` soak is refused because window 1
    is FROZEN (`e6-pin-w1-ingestion`): no w1 arm has a ``soak.json``, the scorecard's withhold
    is scoped away from w1 on purpose, and writing one into a w1 arm directory would put a file
    into a pinned record that the pin never covered.

    The window's canonical bars file is consulted when it parses; when it is absent or not yet
    valid (lane E runs before ``PREREG-e6-1b``) the window map alone decides, which is the same
    answer `reader_rules_apply` gives for every non-legacy window.
    """
    from model_validator import bars as B

    if window not in WINDOWS:
        return f"{window!r} is not a known window ({list(WINDOWS)})"
    try:
        loaded = B.load(B.canonical_bars(window))
    except (B.BarsInvalid, B.UnknownWindow, FileNotFoundError, OSError, tomllib.TOMLDecodeError):
        # An absent or not-yet-valid bars file is not the soak's job (lane E runs before
        # PREREG-e6-1b). A programming error inside `bars` IS, and must not be laundered
        # into "the window applies".
        applies = window not in B.LEGACY_READER_WINDOWS
    else:
        applies = B.reader_rules_apply(window, loaded)
    if applies:
        return None
    return (
        f"{window} is a FROZEN schema-1 window (bars.LEGACY_READER_WINDOWS): its arms carry no "
        "soak.json by design and the scorecard's soak withhold is scoped away from it, so a "
        "soak.json written here would be a file inside a pinned record"
    )


def unserved_aliases(snap: dict, aliases: list[str]) -> list[str]:
    """The named aliases the DISPATCHER does not report as serving, in the order given.

    Two sources, because the dispatcher publishes two `[status.py]`: ``engines`` carries every
    admitted alias with a ``down`` flag (``km-ocr`` included), while ``engine_identity`` carries
    the weights read of the EXTRACT engines only and is ``None``/absent for one that is down.
    An alias missing from ``engines`` altogether is unserved too — that is the dispatcher saying
    it does not admit this name at all, which is the ``--aliases`` typo case.
    """
    engines = dict(snap.get("engines") or {})
    identity = dict(snap.get("engine_identity") or {})
    out: list[str] = []
    for alias in aliases:
        row = engines.get(alias)
        if not isinstance(row, dict) or row.get("down"):
            out.append(alias)
            continue
        if alias in identity and identity.get(alias) is None:
            out.append(alias)
    return out


def _bad_number(value: Any) -> bool:
    """True when ``value`` is not a usable non-negative FINITE number.

    Bools, non-numbers, NaN and negatives are the obvious cases; ``Infinity`` is the one that
    reads as a number and is not one (round-4 F1). Python's JSON dialect PARSES the bare
    literal ``Infinity``, and an infinite held span cleared the door's only duration
    comparison (``inf + 1e-9 < 120.0`` is False) — "very long" rather than "unread". The
    artefact is hand-editable, so every malformity a reader could meet in the file is in
    scope here; `arms.register` already applies `math.isfinite` on the flag side of the same
    comparison.

    An OUT-OF-RANGE integer is the third shape of the same class (round-5 F2): ``json.loads``
    of a 400-digit literal yields a Python ``int`` no float can hold, and both
    ``math.isfinite(10**400)`` and the door's later ``float(held)`` raise ``OverflowError``.
    Fail-closed either way, but the door's stated standard is "an unread number is REFUSED,
    never raised" — a traceback out of ``arm-register`` names no key and no reason. So the
    conversion is done here, once, and its failure is a refusal.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return True
    try:
        numeric = float(value)
    except (OverflowError, ValueError):
        return True
    return numeric != numeric or numeric < 0 or not math.isfinite(numeric)


def _is_int(value: Any) -> bool:
    """True when ``value`` is a real integer — ``bool`` is not one, and ``None`` least of all.

    Every count this door reads (widths, request tallies, the engine count, the dead-thread
    count, the down count) uses it, because the failure mode is always the same: an unread
    number laundered into a passing number.
    """
    return isinstance(value, int) and not isinstance(value, bool)


def _down_engines(body: dict) -> str:
    """`` (km-extract-2, km-ocr)`` — the engines the recorded down EVENTS name, or ``""``.

    The gated value stays the TOTAL count (round-2 F6: an embed engine dropping during the
    soak is still a box that moved under the measurement, and the conservative reading is the
    right one), but a two-hour soak lost to an outage must be able to say WHICH engine.
    """
    events = body.get("dispatch_engine_down_events")
    if not isinstance(events, list):
        return ""
    names = sorted(
        {str(e.get("engine")) for e in events if isinstance(e, dict) and e.get("engine")}
    )
    return f" ({', '.join(names)})" if names else ""


def unattested_extract_aliases(snap: dict, aliases: list[str]) -> list[str]:
    """Extract engines the dispatcher IS serving that ``--aliases`` does not name.

    ``--aliases`` does not steer the load: `extract_batch` targets ``[extraction].endpoint``
    and `km-dispatch` free-places across every served extract engine regardless. So the flag
    is the ATTESTED set — the engines whose identity and ``/version`` build the record claims
    the soak covered — and a set narrower than the served one would attest less than the load
    actually hit. The dispatcher's ``engine_identity`` map carries the extract engines (and
    only those); an engine the dispatcher reports DOWN is excluded here — `unserved_aliases`
    owns that case, and a down engine takes none of the load.
    """
    identity = dict(snap.get("engine_identity") or {})
    down = set(unserved_aliases(snap, sorted(identity)))
    named = set(aliases)
    return [a for a in sorted(identity) if a not in down and a not in named]


def dedupe_aliases(aliases: list[str]) -> list[str]:
    """``--aliases`` with repeats removed, first occurrence order kept."""
    seen: set[str] = set()
    out: list[str] = []
    for alias in aliases:
        if alias not in seen:
            seen.add(alias)
            out.append(alias)
    return out


def attested_extract_aliases(snap: dict, aliases: list[str]) -> list[str]:
    """The extract engines the record may ATTEST: ``--aliases`` ∩ the dispatcher's SERVED
    ``engine_identity`` set, de-duplicated (round-3 F1).

    The attested count is a property of the MACHINE, so it is derived from the snapshot and
    never from the length of an operator flag: ``--aliases km-extract-1,km-extract-1`` cleared
    both exit-3 doors and wrote ``attested_extract_engines: 2`` beside `engine_caps` naming ONE
    engine — round-2's one-engine serve attested as the two-engine machine, reachable with a
    comma. ``engine_identity`` carries the EXTRACT engines only, so an alias outside it (a
    typo, or ``km-ocr``) contributes nothing here; `unserved_aliases` owns the down case, and a
    down engine takes none of the load.
    """
    identity = dict(snap.get("engine_identity") or {})
    unserved = set(unserved_aliases(snap, sorted(identity)))
    return [a for a in dedupe_aliases(aliases) if a in identity and a not in unserved]


def attested_serving_aliases(snap: dict, aliases: list[str]) -> list[str]:
    """The generation plane's analogue of `attested_extract_aliases`: ``aliases`` ∩ the engines
    the DISPATCHER reports serving, de-duplicated, in the order given.

    Two differences from the extract version, both forced by what the dispatcher publishes in
    the retrieval phase (probed 2026-09-13: ``engines`` names all four retrieval aliases with
    their GPU and cap; ``engine_identity`` is ``{}``). So the served set is read from
    ``engines``, and the count is a count of SERVING ALIASES — which on this plane is a count of
    engines, because the four aliases are four distinct vLLM processes (``km-generate`` on
    gpu-a; rerank and the two embedders on gpu-b, `km.toml [hosts.urls]`). The record names them
    (``attested_aliases``) so the count is never readable without the engines it counts.

    Derived from the SNAPSHOT and never from the length of a flag — round-3 F1's rule, which is
    about attestation and not about which plane is being attested.
    """
    unserved = set(unserved_aliases(snap, dedupe_aliases(list(aliases))))
    engines = dict(snap.get("engines") or {})
    return [a for a in dedupe_aliases(list(aliases)) if a in engines and a not in unserved]


def alias_refusal(snap: dict, aliases: list[str]) -> str | None:
    """Why ``--aliases`` cannot be an attestation of this serve, or None (round-3 F1).

    Two ways the flag lies about the machine while every other door clears: the same engine
    named TWICE (each copy is "served", each copy was "named"), and a name that is not an
    extract engine at all (``km-ocr`` is served, and is not one). Both are refused at the CLI
    before the load starts — the derived count would catch them in the artefact, but a
    two-hour soak that refuses at ``arm-register`` is two hours the sitting cannot get back.
    """
    dupes = sorted({a for a in aliases if aliases.count(a) > 1})
    if dupes:
        return (
            f"--aliases names {dupes} more than once (aliases={aliases}) — the attested engine "
            "count is a property of the SERVE, and a repeated name is one engine attested twice"
        )
    identity = dict(snap.get("engine_identity") or {})
    not_extract = [a for a in aliases if a not in identity]
    if not_extract:
        return (
            f"--aliases names {not_extract}, which the dispatcher does not report among its "
            f"extract engines (engine_identity={sorted(identity)}) — --aliases is the ATTESTED "
            "EXTRACT set (--ocr-alias carries the OCR engine), and a name outside it attests "
            "nothing about the serve the extract load hit"
        )
    return None


#: The identity fields a serve may not change under a soak without the record saying so.
#: ``served``/``weights``/``max_model_len`` come from the dispatcher's own identity read and
#: ``build`` from `tier0.engine_versions`' MACHINE read of ``/version`` `[X11]`.
IDENTITY_FIELDS = ("served", "weights", "max_model_len", "build")


def _identity_refusal(before: dict, after: dict) -> str | None:
    """Why the serve recorded before the load is not the serve recorded after it (round-3 F2).

    The module's own claim is that a serve restarted mid-soak "shows as a before/after
    difference instead of being invisible" — visible, but until now not GATED. A restart is
    invisible to every other door whenever the dispatcher did not alert (``DOWN`` needs three
    consecutive ``error``/>=500, a dispatcher restart resets ``app.state.down`` and loses the
    queued alerts) and the client's retry ladder absorbed the gap. So: an engine the record
    names that is unserved AFTER, or whose weights/served names/context/build moved across the
    load, refuses. Every alias in the identity block is read, the OCR engine included — a
    ``km-ocr`` restarted at minute 60 is as much a different serve as a restarted extractor,
    though for it only ``engine_served`` and the machine-read ``build`` carry information: the
    dispatcher's ``engine_identity`` map covers the EXTRACT engines, so ``served``/``weights``
    are recorded empty for km-ocr at both ends and compare equal.
    """
    for alias in sorted(before):
        row = before.get(alias)
        post = after.get(alias)
        if not isinstance(row, dict) or not isinstance(post, dict):
            return (
                f"{SOAK_REL} records engine {alias!r} before the load but not after it — an "
                "engine that vanished from the dispatcher's identity read did not hold"
            )
        if not row.get("engine_served"):
            return (
                f"{SOAK_REL} records engine {alias!r} as NOT served before the load — a soak "
                "over a down engine is not a soak of that engine"
            )
        if not post.get("engine_served"):
            return (
                f"{SOAK_REL} records engine {alias!r} as NOT served after the load — the serve "
                "the arm's numbers will be taken on is not the serve that was held"
            )
        for field in IDENTITY_FIELDS:
            if row.get(field) != post.get(field):
                gaps = [
                    end
                    for end, r in (("before", row), ("after", post))
                    if r.get("served_name_source") == "alias-fallback"
                ]
                if field == "build" and gaps:
                    # r655 Fable r1 MINOR-2: a gateway read gap at one end is not a restart. Still
                    # a refusal (the identity was not read at that end), named for what it is.
                    return (
                        f"{SOAK_REL} records engine {alias!r} build={row.get(field)!r} before the "
                        f"load and {post.get(field)!r} after it, but the gateway served name was "
                        f"NOT READ {' and '.join(gaps)} the load (served_name_source "
                        "alias-fallback) — an identity read gap, not evidence the serve changed; "
                        "re-run the soak with the gateway readable"
                    )
                return (
                    f"{SOAK_REL} records engine {alias!r} {field}={row.get(field)!r} before the "
                    f"load and {post.get(field)!r} after it — the serve changed under the soak, "
                    "so no continuous span at the pre-registered width was ever held"
                )
    return None


def _dry_run_refusal(body: dict) -> str | None:
    """Is this a ``--dry-run`` record? (round-1 MINOR-1.)

    Both doors call it, first, because a dry run is a record of a walk through the code path
    and never of a held serve — and the only guard before this was the FILE NAME plus an
    operator's ``--soak-minutes``. A dry run that ended at its *deadline* rather than at its
    request cap records ``exit_reason: "completed"`` (the committed one does), so nothing else
    in either door distinguishes it: the cap can be 30 requests and the duration whatever the
    operator asked for. The artefact says what it is, in one key, and the door reads it.
    """
    if body.get("dry_run") is True:
        cap = body.get("max_requests")
        return (
            f"{SOAK_REL} is a --dry-run record (dry_run: true, max_requests={cap!r}, "
            f"requests={body.get('requests')!r}) — a dry run walks the code path on the live "
            "plane under a request cap and is written to "
            f"{DRY_RUN_REL}; it is never evidence that a serve HELD. Run the soak without "
            "--dry-run"
        )
    return None


def _generate_cap_refusal(body: dict, width: int) -> str | None:
    """Refusal 15: the DISPATCHER's own cap for ``km-generate`` must not be below the width.

    THE HOLE THIS CLOSES (Fable round 1, MAJOR-1). Every load thread self-admits through
    `/acquire` (OI-390), so a pool of ``width`` threads against a dispatcher whose cap for this
    engine is lower does not run at ``width`` — the surplus threads sit in the admission queue
    and the in-flight concurrency is the CAP. The artefact would then record
    ``generate_width: 12`` beside ``engine_caps: {"km-generate": 8}`` and pass every other
    refusal: a soak that says it held the pre-registered concurrency and did not.

    Before R6 this could not happen, because the ruled width and the cap were the same 8. The
    raise to 12 is what opens it, and R6 consequence (a) — "both arms run under cap 12" —
    sequences the km.toml edit and the `km-dispatch` restart in PROSE. D-IMPL-191 wants a
    NON-MODEL mechanism behind a rule like that, and this is it: the cap the soak READ off the
    live dispatcher, compared against the width it claims.

    It reads ``engine_caps`` — the snapshot value the body already records — rather than
    km.toml, deliberately: a config file is what the dispatcher will admit at AFTER its next
    restart, and the failure mode is precisely a restart that did not happen. An unread cap
    refuses like every other unread number here (a `None` is what a dark or narrower snapshot
    leaves behind, and "unread" is not "adequate").
    """
    caps = body.get("engine_caps")
    if not isinstance(caps, dict) or GENERATE_ALIAS not in caps:
        return (
            f"{SOAK_REL} records engine_caps={caps!r}, which does not carry "
            f"{GENERATE_ALIAS!r} — the dispatcher's own per-engine cap is the ceiling on the "
            "concurrency this load could ACTUALLY reach (every thread self-admits at "
            "/acquire), so a record without it cannot say the pre-registered width was held"
        )
    cap = caps.get(GENERATE_ALIAS)
    if not _is_int(cap):
        return (
            f"{SOAK_REL} records engine_caps[{GENERATE_ALIAS!r}]={cap!r}, not an integer — an "
            "unread admission cap is not an adequate one"
        )
    if int(cap) < int(width):
        return (
            f"{SOAK_REL} records generate_width={int(width)} against a dispatcher admitting "
            f"{int(cap)} on {GENERATE_ALIAS!r} (engine_caps). Every load thread self-admits via "
            f"/acquire, so {int(width) - int(cap)} of them queued and the concurrency actually "
            f"held was {int(cap)}, not {int(width)} — the artefact's central claim. The cap follows "
            "the owner's STATED serve (R-142-98): ask the owner to restate it, then "
            "`km serve-arrangement set` + `km dispatch reload` before the soak (R6 consequence (a): both "
            "arms run under cap 12), then re-run"
        )
    return None


def _generation_refusal(
    body: dict,
    minutes_required: float,
    *,
    load: WindowLoad | None = None,
) -> str | None:
    """`arm-register`'s exit-7 reason for a GENERATION-plane ``soak.json``, or None.

    Reached only through `soak_refusal`, and only for a body whose own ``plane`` says
    ``generation`` — the routing is on the ARTEFACT, not on a keyword, so `arms._soak_refusal`
    (which calls the door with a body and a duration and nothing else) gets this window's
    semantics without knowing this plane exists. One door, still.

    Every refusal `soak_refusal` gives is carried, because none of them is about extraction:
    an unread number, an interrupted run, a short held span, a dead load thread, an engine the
    dispatcher marked down, a journal that disagrees, a failed request after the retry ladder,
    a serve whose identity moved across the load. What is re-formed is the three that name the
    ingestion plane's shape — the widths, the request tally and the engine count — plus one
    that only exists here:

    * **The REQUEST SHAPE is read, not merely recorded (rule 9 of the session-86 plan).** The
      served ``km-generate`` THINKS BY DEFAULT: a request with no ``chat_template_kwargs``
      returns ``reasoning_content`` (probe
      ``eval/reports/session-86/e6-w2/default-thinking-probe.json``). So "the soak sent no
      flag" and "the soak sent reasoning ON" are the same traffic on this serve and DIFFERENT
      traffic on the next one, and an artefact that does not say which it sent is not evidence
      about either. The frozen ON path sends ``{"enable_thinking": true}`` EXPLICITLY
      (`composer._generate_kwargs`), so the soak does too, and this door refuses a record that
      does not say so. Same reasoning for the alias and the output cap: a soak of
      ``km-generate`` at 512 output tokens is a soak of a different engine's workload than the
      composer's 8192-token reasoning budget.
    * **The applied-load floor is a RATE, multiplied out** (`required_generate_requests`). A
      composer-shaped answer under a thinking budget takes tens of seconds, so "not zero"
      would be cleared by a serve that answered once in two hours.
    * **The attested count is over SERVING ALIASES** (`attested_serving_aliases`), because the
      dispatcher publishes no ``engine_identity`` for the retrieval set.
    * **The DISPATCHER's cap must not be below the width** (`_generate_cap_refusal`; recorded
      in ``PREREG-e6-w2.md`` §1 as refusal 15). A 12-wide pool against an engine the dispatcher
      admits 8 on is an 8-wide load with four threads in the admission queue, and R6
      consequence (a)'s "both arms run under cap 12" needs a door rather than a sentence.
    * **`LLMEmptyAnswer` is its OWN refusal** (OI-409; owner act 13 / R6, session 87 —
      recorded in ``PREREG-e6-w2.md`` §1 as refusal 14 of this door). The ingestion door's
      refusal 7 ("any non-zero ``requests.errors``") is the WEDGED-serve door and is the only
      door a 408-answering serve fails, so it was NOT relaxed: on this plane it refuses
      TRANSPORT failures only. The empty answers are counted apart
      (``requests.empty_answers``, `_is_empty_answer`) and refused against
      ``[soak].empty_answer_max_fraction`` through `allowed_empty_answers`. A record that
      does not carry the separate tally is malformed — an unread count is not a zero count,
      and on a pre-OI-409 artefact an absent key would otherwise read as "no empties".

    ``load`` is the pre-registration to read against; when it is None it is resolved from the
    body's own ``window`` through `window_load` — so an unruled window refuses HERE too, and
    never passes by default.
    """
    dry = _dry_run_refusal(body)
    if dry:
        return dry
    for key in ("started_utc", "ended_utc", "window", "generate_width", "requests"):
        if body.get(key) is None:
            return f"{SOAK_REL} is malformed: required key {key!r} is absent or null"
    requests = body.get("requests")
    if not isinstance(requests, dict):
        return f"{SOAK_REL} is malformed: 'requests' is not an object"
    if load is None:
        try:
            load = window_load(str(body.get("window")))
        except LoadUnruled as err:
            return (
                f"{SOAK_REL} records window {body.get('window')!r}, whose soak load is not "
                f"pre-registered: {err}"
            )
    if load.plane != PLANE_GENERATION:
        return (
            f"{SOAK_REL} records plane={PLANE_GENERATION!r} but window "
            f"{body.get('window')!r} pre-registers a {load.plane!r} load ({load.source}) — the "
            "artefact and the pre-registration describe two different machines"
        )
    minutes = body.get("minutes")
    if _bad_number(minutes):
        return f"{SOAK_REL} is malformed: 'minutes' is not a usable number ({minutes!r})"
    held = body.get("minutes_under_load")
    if _bad_number(held):
        return (
            f"{SOAK_REL} is malformed: 'minutes_under_load' is not a usable number ({held!r}) "
            "— wall-clock 'minutes' carries the drain tail and is not the held duration"
        )
    width = body.get("generate_width")
    if not _is_int(width):
        return (
            f"{SOAK_REL} is malformed: 'generate_width' is not an integer ({width!r}) — an "
            "unread width is not the pre-registered width"
        )
    for key in ("generate", "errors", "empty_answers"):
        value = requests.get(key)
        if not _is_int(value):
            return (
                f"{SOAK_REL} is malformed: 'requests.{key}' is not an integer ({value!r}) — an "
                "unread tally is the only evidence the load was ever APPLIED"
            )
    engines = body.get("attested_engines")
    if not _is_int(engines):
        return (
            f"{SOAK_REL} is malformed: 'attested_engines' is not an integer ({engines!r}) — an "
            "unread engine count is not the pre-registered serve"
        )
    names = body.get("attested_aliases")
    if (
        not isinstance(names, list)
        or not all(isinstance(n, str) and n for n in names)
        or len(set(names)) != len(names)
    ):
        return (
            f"{SOAK_REL} is malformed: 'attested_aliases' is not a list of distinct engine "
            f"names ({names!r}) — the attested count is only readable beside the engines it "
            "counts"
        )
    if len(names) != int(engines):
        return (
            f"{SOAK_REL} is malformed: attested_engines={int(engines)} but attested_aliases "
            f"names {len(names)} engine(s) ({names!r}) — a count that does not match the "
            "engines the record names is not a count of the serve"
        )
    if GENERATE_ALIAS not in names:
        return (
            f"{SOAK_REL} attests {names}, which does not include {GENERATE_ALIAS!r} — that is "
            "the alias the load is ISSUED against and the one the candidate is served behind, "
            "so a record that does not attest it says nothing about the engine it measured"
        )
    before = body.get("engine_identity_before")
    after = body.get("engine_identity_after")
    for key, block in (("engine_identity_before", before), ("engine_identity_after", after)):
        if not isinstance(block, dict) or not block:
            return (
                f"{SOAK_REL} is malformed: {key!r} is not a non-empty object ({block!r}) — the "
                "serve's identity before and after IS the artefact's claim that THIS serve "
                "held, and an unrecorded identity is not an unchanged one"
            )
    if not isinstance(before, dict) or not isinstance(after, dict):
        return f"{SOAK_REL} is malformed: engine identity is unreadable"  # pragma: no cover
    for alias in names:
        if not isinstance(before.get(alias), dict) or not isinstance(after.get(alias), dict):
            return (
                f"{SOAK_REL} is malformed: attested engine {alias!r} has no identity row "
                "before and after the load, so nothing attests that it served the soak"
            )
    shape = body.get("request_shape")
    if not isinstance(shape, dict):
        return (
            f"{SOAK_REL} carries no 'request_shape' object — on this serve a request with no "
            "chat_template_kwargs returns reasoning_content (the chat template's default is "
            "enable_thinking=true), so an artefact that does not record WHAT it sent cannot "
            "say whether it soaked the reasoning path or the plain one"
        )
    if shape.get("alias") != GENERATE_ALIAS:
        return (
            f"{SOAK_REL} records request_shape.alias={shape.get('alias')!r}; the window-2 load "
            f"is issued against {GENERATE_ALIAS!r}, the production generation alias"
        )
    if shape.get("enable_thinking") is not True:
        return (
            f"{SOAK_REL} records request_shape.enable_thinking="
            f"{shape.get('enable_thinking')!r} — the frozen composer sends "
            '{"enable_thinking": true} EXPLICITLY (composer._generate_kwargs), and on this '
            "serve an ABSENT key is not 'off': it is the same reasoning traffic under a "
            "different name on this build and different traffic on the next one"
        )
    for key in ("prompt_chars", "max_tokens"):
        if not _is_int(shape.get(key)) or int(shape[key]) <= 0:
            return (
                f"{SOAK_REL} records request_shape.{key}={shape.get(key)!r}, not a positive "
                "integer — the prompt size and the output cap ARE the workload a generation "
                "engine is held at"
            )
    dead = body.get("threads_ended_before_deadline")
    if not _is_int(dead):
        return (
            f"{SOAK_REL} is malformed: 'threads_ended_before_deadline' is not an integer "
            f"({dead!r}) — an unread count of dead load threads is not a zero count"
        )
    count = body.get("dispatch_engine_down_count")
    if not _is_int(count):
        return (
            f"{SOAK_REL} is malformed: 'dispatch_engine_down_count' is not an integer "
            f"({count!r}) — an unread count is not a zero count"
        )
    exit_reason = body.get("exit_reason")
    if exit_reason != "completed":
        return (
            f"{SOAK_REL} records exit_reason={exit_reason!r} — only a soak that ran its load "
            "to the deadline is evidence of the pre-registered duration (a --dry-run writes "
            f"{DRY_RUN_REL} and never this file)"
        )
    if float(held) + MINUTES_EPSILON < float(minutes_required):
        return (
            f"{SOAK_REL} held the serve under load for {float(held):.2f} min, short of the "
            f"pre-registered {float(minutes_required):.2f} min "
            f"(wall clock was {float(minutes):.2f} min, drain tail included)"
        )
    if int(width) < int(load.generate_width):
        return (
            f"{SOAK_REL} records generate_width={int(width)}, below the pre-registered "
            f"{int(load.generate_width)} ({load.source}) — the artefact's claim is that the "
            "serve held the PRE-REGISTERED concurrency, and a narrower pool never asked it to"
        )
    if int(engines) < int(load.attested_engines):
        return (
            f"{SOAK_REL} attests {int(engines)} serving alias(es) {names}, below the "
            f"pre-registered {int(load.attested_engines)} ({load.source}) — a retrieval answer "
            "is composed across this plane's engines, and a soak of a narrower plane attests a "
            "different machine"
        )
    identity_why = _identity_refusal(before, after)
    if identity_why:
        return identity_why
    floor = required_generate_requests(load, float(minutes_required))
    if int(requests["generate"]) < floor:
        return (
            f"{SOAK_REL} records requests.generate={int(requests['generate'])} with "
            f"generate_width={int(width)} over {float(minutes_required):.2f} min, below the "
            f"pre-registered applied-load floor of {floor} "
            f"(applied_load_floor={load.applied_load_floor:g} request(s) per minute per width "
            f"unit, {load.source}) — a width flag with no request behind it is not an applied "
            "load, and the request tally is the only evidence there was one"
        )
    if int(dead) != 0:
        return (
            f"{SOAK_REL} records threads_ended_before_deadline={int(dead)} — that many load "
            "threads died before the deadline, so the recorded width was not held for the "
            f"recorded {float(held):.2f} min"
        )
    if count != 0:
        return (
            f"{SOAK_REL} records dispatch_engine_down_count={count}{_down_engines(body)} — the "
            f"dispatcher marked an engine down during the soak ({ALERT_KIND}), which is the "
            "OI-289 failure itself"
        )
    journal = body.get("dispatch_engine_down_journal_lines")
    if _is_int(journal) and int(journal) > count:
        return (
            f"{SOAK_REL} records {journal} {ALERT_KIND} journal line(s) against an audit count "
            f"of {count} — the journal is written synchronously and the audit row is mirrored, "
            "so the two disagreeing means an engine went down and the count missed it"
        )
    if requests["errors"] != 0:
        return (
            f"{SOAK_REL} records {requests['errors']} failed request(s) after the client's "
            f"retry ladder (by_status={requests.get('by_status')!r}) — a serve that could not "
            "answer did not hold under load, and a gateway 408 from a wedged engine never "
            "reaches the down count. TRANSPORT failures only: `LLMEmptyAnswer` is tallied "
            "apart under requests.empty_answers and has its own refusal (OI-409)"
        )
    cap_why = _generate_cap_refusal(body, int(width))
    if cap_why:
        return cap_why
    allowed = allowed_empty_answers(load, int(requests["generate"]))
    if int(requests["empty_answers"]) > allowed:
        return (
            f"{SOAK_REL} records requests.empty_answers={int(requests['empty_answers'])} of "
            f"{int(requests['generate'])} generate request(s), above the pre-registered bound "
            f"of {allowed} (empty_answer_max_fraction="
            f"{load.empty_answer_max_fraction:g}, {load.source}) — an answer that came back "
            "EMPTY at finish_reason=length is a turn whose whole reasoning budget went on the "
            "trace (OI-409, D-IMPL-13's defence). A few are the chosen prompt size; this many "
            "means the load shape and the serve cannot both stand as pre-registered"
        )
    return None


def soak_refusal(
    body: dict | None,
    minutes_required: float,
    *,
    extract_width_required: int = REQUIRED_EXTRACT_WIDTH,
    ocr_width_required: int = REQUIRED_OCR_WIDTH,
    extract_engines_required: int = REQUIRED_EXTRACT_ENGINES,
    load: WindowLoad | None = None,
) -> str | None:
    """``arm-register``'s exit-7 reason for this arm's ``soak.json``, or None when it passes.

    This IS ``arm-register``'s numbers door: `arms._soak_refusal` calls this function (the
    private copy that once drifted from it was deleted at the S71 merge, round-4 F2).
    `REFUSAL_FIXTURES` is therefore a pin on THIS door — every verdict it gives, and (through
    `test_refusal_fixtures_cover_every_refusal_this_door_has`) a case behind every refusal
    branch in its own AST, so a refusal added without a fixture fails a test. The plan's
    `[W3]` triad is absent / shorter than the
    pre-registered ``--minutes`` / non-zero ``dispatch_engine_down_count``; malformity is the
    fourth ("a soak.json whose ``minutes`` is a string is not evidence of anything"). Review
    rounds 1 and 2 added the rest, each because the triad alone reads PASS on a serve that did
    not hold — they are an AMENDMENT to the triad and are restated in ``PREREG-e6-1b`` (see
    ``eval/reports/session-71/e6/lanes/e2-soak-prereg-amendment.md``):

    * **Duration is compared on ``minutes_under_load``, not on wall ``minutes``.** Wall time
      is the requested span PLUS the drain tail, and the tail grows with the degradation the
      soak exists to detect (a hung last batch can add many minutes) — so ``--minutes 100``
      against a sick serve can clear a 120-minute bar. ``minutes_under_load`` is the span in
      which every thread was still STARTING requests, which is the property "the serve was
      held at width" names.
    * **The pre-registered CONCURRENCY is read, not merely recorded (round 2 F1).** Decision 4
      pins "16-wide extract + 8-wide OCR"; before this the widths were operator flags the door
      never compared, so ``soak --minutes 120 --extract-width 1 --ocr-width 0`` wrote a
      PASSING artefact under a withhold text that asserts 16+8. The widths are refused below
      the pre-registered values, and ``requests.extract``/``requests.ocr`` of ZERO refuse as
      well — an applied-load floor, not a throughput bar: a width flag with no request behind
      it is a claim about an intention, not about a serve.
    * **The number of ATTESTED extract engines is read (round 2 F2).** The serve the 1b legs
      are taken on is the two-engine production set (throughput reads it at k=16). A soak run
      with one engine down attests a different serve: ``--aliases km-extract-1`` clears both
      exit-3 doors and 16 wide simply queues 8 deep behind the per-engine cap of 8. Fewer
      attested engines than pre-registered refuses; a one-engine soak needs an explicit owner
      waiver in ``PREREG-e6-1b`` (which is what lowering this keyword records).
    * **That count is DERIVED FROM THE SNAPSHOT, and the record names the engines (round 3
      F1).** ``attested_extract_engines`` used to be ``len(--aliases)`` — an operator input —
      so ``--aliases km-extract-1,km-extract-1`` cleared both exit-3 doors and attested the
      one-engine serve as the two-engine machine. The writer now derives it from the
      dispatcher's served ``engine_identity`` set and records the names in
      ``attested_extract_aliases``; this door refuses a count that disagrees with them.
    * **The serve recorded before the load must be the serve recorded after it (round 3
      F2).** ``engine_identity_before``/``_after`` were recorded and never read, so an engine
      restarted mid-soak (or unserved at the end) passed whenever the dispatcher's three-strike
      DOWN rule did not fire and the retry ladder absorbed the gap. `_identity_refusal` reads
      them: unserved after, or a moved ``served``/``weights``/``max_model_len``/``build``,
      refuses.
    * **A thread that died before the deadline refuses (round 2 F4).** ``minutes_under_load``
      is the span the POOL was meant to be starting requests in; 15 of 16 extract threads
      dying in minute 1 left an artefact reading "width 16, held 120 min, 0 errors". The
      writer now records every early thread exit and the door refuses a non-zero count.
    * **A non-zero ``requests.errors`` refuses.** The dispatcher marks an engine down only on
      ``error``/>=500 three times over (`server.py:157-159`); a gateway 408 from a WEDGED
      vLLM is <500 and RESETS the counter, so a serve that answered nothing for two hours
      records ``dispatch_engine_down_count: 0``. ``errors`` counts failures AFTER the client's
      retry ladder, so an absorbed transient does not refuse.
    * **``exit_reason`` must be ``completed``, and a journal count ABOVE the audit count
      refuses.** An interrupted soak is not a soak of the pre-registered duration; and the
      journal line is written synchronously while the audit row is mirrored, so the journal
      is the lag-free witness. "Never fails the soak" applies to journal UNAVAILABILITY
      (a null count), not to a journal that disagrees with the table.

    The artefact is hand-editable, so the standard is that every malformity a reader can meet
    in the file is REFUSED with a reason and never raised out of this call: ``Infinity``
    (round-4 F1) and an out-of-range integer (round-5 F2) are both `_bad_number` cases, and
    the numeric comparisons below run only on values it has already accepted as finite.

    Malformity is checked BEFORE duration and duration before the count, so the message names
    the first thing wrong rather than a consequence of it.
    """
    if body is None:
        return (
            f"{SOAK_REL} is absent — the pre-registered serving soak (OI-289) is the "
            "precondition for this arm, and an absent artefact is not a passed soak"
        )
    if not isinstance(body, dict):
        return f"{SOAK_REL} is not a JSON object (parsed as {type(body).__name__})"
    # Window 2 (`[OPEN-2]`): the plane is routed on the ARTEFACT's own stamp, so the single
    # caller `arms._soak_refusal` — which passes a body and a duration and nothing else — gets
    # this window's semantics without a second door. A body with no `plane` is an ingestion
    # soak: every artefact written before this pre-step is one, and reading them must not move.
    if body.get("plane") == PLANE_GENERATION:
        return _generation_refusal(body, minutes_required, load=load)
    if load is not None and load.plane == PLANE_GENERATION:
        # Round-1 MAJOR-2: the plane check has to run in BOTH directions. A window-2
        # ``soak.json`` written by the pre-`[OPEN-2]` code carries no ``plane`` key at all, so
        # without this it fell through to the INGESTION door and cleared it on 16/8/2 — an
        # extraction soak discharging a generation precondition, which is the very "asserts a
        # load this plane never held" artefact the pre-step exists to refuse. An artefact's own
        # silence about its plane is not a claim to be the right one.
        return (
            f"{SOAK_REL} carries plane={body.get('plane')!r}, but this window pre-registers a "
            f"{PLANE_GENERATION} load ({load.source}) — an ingestion-shaped artefact (extract "
            "and OCR widths over extract engines) cannot discharge a generation precondition, "
            "and a body with no 'plane' key at all was written before this window existed. "
            "Re-run the soak on this window"
        )
    dry = _dry_run_refusal(body)
    if dry:
        return dry
    if load is not None and load.plane == PLANE_INGESTION:
        extract_width_required = load.extract_width
        ocr_width_required = load.ocr_width
        extract_engines_required = load.extract_engines
    for key in ("started_utc", "ended_utc", "extract_width", "ocr_width", "requests"):
        if body.get(key) is None:
            return f"{SOAK_REL} is malformed: required key {key!r} is absent or null"
    requests = body.get("requests")
    if not isinstance(requests, dict):
        return f"{SOAK_REL} is malformed: 'requests' is not an object"
    minutes = body.get("minutes")
    if _bad_number(minutes):
        return f"{SOAK_REL} is malformed: 'minutes' is not a usable number ({minutes!r})"
    held = body.get("minutes_under_load")
    if _bad_number(held):
        return (
            f"{SOAK_REL} is malformed: 'minutes_under_load' is not a usable number ({held!r}) "
            "— wall-clock 'minutes' carries the drain tail and is not the held duration"
        )
    for key in ("extract_width", "ocr_width"):
        value = body.get(key)
        if not _is_int(value):
            return (
                f"{SOAK_REL} is malformed: {key!r} is not an integer ({value!r}) — an unread "
                "width is not the pre-registered width"
            )
    for key in ("extract", "ocr"):
        value = requests.get(key)
        if not _is_int(value):
            return (
                f"{SOAK_REL} is malformed: 'requests.{key}' is not an integer ({value!r}) — an "
                "unread request tally is the only evidence the load was ever APPLIED"
            )
    engines = body.get("attested_extract_engines")
    if not _is_int(engines):
        return (
            f"{SOAK_REL} is malformed: 'attested_extract_engines' is not an integer "
            f"({engines!r}) — an unread engine count is not the pre-registered serve"
        )
    names = body.get("attested_extract_aliases")
    if (
        not isinstance(names, list)
        or not all(isinstance(n, str) and n for n in names)
        or len(set(names)) != len(names)
    ):
        return (
            f"{SOAK_REL} is malformed: 'attested_extract_aliases' is not a list of distinct "
            f"engine names ({names!r}) — the attested count is only readable beside the "
            "engines it counts"
        )
    if len(names) != int(engines):
        return (
            f"{SOAK_REL} is malformed: attested_extract_engines={int(engines)} but "
            f"attested_extract_aliases names {len(names)} engine(s) ({names!r}) — a count "
            "that does not match the engines the record names is not a count of the serve"
        )
    before = body.get("engine_identity_before")
    after = body.get("engine_identity_after")
    for key, block in (("engine_identity_before", before), ("engine_identity_after", after)):
        if not isinstance(block, dict) or not block:
            return (
                f"{SOAK_REL} is malformed: {key!r} is not a non-empty object ({block!r}) — the "
                "serve's identity before and after IS the artefact's claim that THIS serve "
                "held, and an unrecorded identity is not an unchanged one"
            )
    if not isinstance(before, dict) or not isinstance(after, dict):
        return f"{SOAK_REL} is malformed: engine identity is unreadable"  # pragma: no cover
    for alias in names:
        if not isinstance(before.get(alias), dict) or not isinstance(after.get(alias), dict):
            return (
                f"{SOAK_REL} is malformed: attested engine {alias!r} has no identity row "
                "before and after the load, so nothing attests that it served the soak"
            )
    dead = body.get("threads_ended_before_deadline")
    if not _is_int(dead):
        return (
            f"{SOAK_REL} is malformed: 'threads_ended_before_deadline' is not an integer "
            f"({dead!r}) — an unread count of dead load threads is not a zero count"
        )
    errors = requests.get("errors")
    if not _is_int(errors):
        return (
            f"{SOAK_REL} is malformed: 'requests.errors' is not an integer ({errors!r}) — an "
            "unread error tally is not a zero error tally"
        )
    count = body.get("dispatch_engine_down_count")
    if not _is_int(count):
        return (
            f"{SOAK_REL} is malformed: 'dispatch_engine_down_count' is not an integer "
            f"({count!r}) — an unread count is not a zero count"
        )
    exit_reason = body.get("exit_reason")
    if exit_reason != "completed":
        return (
            f"{SOAK_REL} records exit_reason={exit_reason!r} — only a soak that ran its load "
            "to the deadline is evidence of the pre-registered duration"
        )
    if float(held) + MINUTES_EPSILON < float(minutes_required):
        return (
            f"{SOAK_REL} held the serve under load for {float(held):.2f} min, short of the "
            f"pre-registered {float(minutes_required):.2f} min "
            f"(wall clock was {float(minutes):.2f} min, drain tail included)"
        )
    for key, required in (
        ("extract_width", int(extract_width_required)),
        ("ocr_width", int(ocr_width_required)),
    ):
        width = int(body[key])
        if width < required:
            return (
                f"{SOAK_REL} records {key}={width}, below the pre-registered {required} — the "
                "artefact's claim is that the serve held the PRE-REGISTERED concurrency, and a "
                "narrower pool never asked it to"
            )
    if int(engines) < int(extract_engines_required):
        return (
            f"{SOAK_REL} attests {int(engines)} extract engine(s), below the pre-registered "
            f"{int(extract_engines_required)} — the 1b legs are taken on the multi-engine "
            "serve, and a soak of a narrower serve (16 wide over one engine is a queue behind "
            "a cap of 8, not concurrency) attests a different machine"
        )
    identity_why = _identity_refusal(before, after)
    if identity_why:
        return identity_why
    for key, width_required in (
        ("extract", int(extract_width_required)),
        ("ocr", int(ocr_width_required)),
    ):
        if width_required > 0 and int(requests[key]) == 0:
            return (
                f"{SOAK_REL} records requests.{key}=0 with {key}_width="
                f"{int(body[key + '_width'])} — a width flag with no request behind it is not "
                "an applied load, and the request tally is the only evidence there was one"
            )
    if int(dead) != 0:
        return (
            f"{SOAK_REL} records threads_ended_before_deadline={int(dead)} — that many load "
            "threads died before the deadline, so the recorded width was not held for the "
            f"recorded {float(held):.2f} min"
        )
    if count != 0:
        return (
            f"{SOAK_REL} records dispatch_engine_down_count={count}{_down_engines(body)} — the "
            f"dispatcher marked an engine down during the soak ({ALERT_KIND}), which is the "
            "OI-289 failure itself"
        )
    journal = body.get("dispatch_engine_down_journal_lines")
    if _is_int(journal) and int(journal) > count:
        return (
            f"{SOAK_REL} records {journal} {ALERT_KIND} journal line(s) against an audit count "
            f"of {count} — the journal is written synchronously and the audit row is mirrored, "
            "so the two disagreeing means an engine went down and the count missed it"
        )
    if errors != 0:
        by_status = requests.get("by_status")
        return (
            f"{SOAK_REL} records {errors} failed request(s) after the client's retry ladder "
            f"(by_status={by_status!r}) — a serve that could not answer did not hold under "
            "load, and a gateway 408 from a wedged engine never reaches the down count"
        )
    return None


# ------------------------------------------------------- the cross-lane refusal fixtures


def _fixture_identity(**over: Any) -> dict:
    """The identity block a clean two-engine soak records, mutated per alias by ``over``."""
    block = {
        alias: {
            "served": [alias],
            "weights": ["/models/W"],
            "max_model_len": 65535,
            "engine_served": True,
            "build": "0.11.0",
            "build_raw": "0.11.0",
            "identity_confirmed": True,
            "version_error": None,
        }
        for alias in ("km-extract-1", "km-extract-2", "km-ocr")
    }
    for alias, patch in over.items():
        block[alias.replace("_", "-")] = {**block[alias.replace("_", "-")], **patch}
    return block


def _fixture_body(**over: Any) -> dict:
    """A PASSING soak body at the pre-registered shape, mutated by ``over``."""
    body: dict[str, Any] = {
        "started_utc": "2026-09-05T00:00:00Z",
        "ended_utc": "2026-09-05T02:00:00Z",
        "minutes": 120.4,
        "minutes_requested": 120.0,
        "minutes_under_load": 120.0,
        "drain_tail_minutes": 0.4,
        "extract_width": REQUIRED_EXTRACT_WIDTH,
        "ocr_width": REQUIRED_OCR_WIDTH,
        "attested_extract_engines": REQUIRED_EXTRACT_ENGINES,
        "attested_extract_aliases": ["km-extract-1", "km-extract-2"],
        "engine_identity_before": _fixture_identity(),
        "engine_identity_after": _fixture_identity(),
        "threads_ended_before_deadline": 0,
        "requests": {"extract": 900, "ocr": 300, "errors": 0, "by_status": {"ok": 1200}},
        "dispatch_engine_down_count": 0,
        "dispatch_engine_down_events": [],
        "dispatch_engine_down_journal_lines": 0,
        "exit_reason": "completed",
    }
    body.update(over)
    return body


def _generation_fixture_identity(**over: Any) -> dict:
    """The identity block a clean window-2 soak records, mutated per alias by ``over``.

    ``served``/``weights`` are EMPTY on purpose: the dispatcher publishes ``engine_identity``
    for the extract engines only and it is ``{}`` in the retrieval phase (probed 2026-09-13), so
    the retrieval aliases record the same shape ``km-ocr`` already does on the ingestion plane.
    The information that does move is the machine-read ``build`` — which is what a serve
    restarted mid-soak changes.
    """
    block = {
        alias: {
            "served": [],
            "weights": [],
            "max_model_len": None,
            "engine_served": True,
            "build": "0.11.0",
            "build_raw": "0.11.0",
            "identity_confirmed": True,
            "version_error": None,
        }
        for alias in W2_ATTESTED_ALIASES
    }
    for alias, patch in over.items():
        block[alias.replace("_", "-")] = {**block[alias.replace("_", "-")], **patch}
    return block


def _generation_fixture_shape(**over: Any) -> dict:
    """The ``request_shape`` a clean window-2 soak records, mutated by ``over``."""
    shape: dict[str, Any] = {
        "alias": GENERATE_ALIAS,
        "prompt_chars": 120_000,
        "max_tokens": 8192,
        "enable_thinking": True,
        "streaming": False,
        "cache_posture": "extra_body cache:{no-cache} (OI-57)",
        "prompt_tokens_served": 51465,
        "prompt_tokens_error": None,
        "window_fit": "51465 + 8192 = 59657 of the served window",
        "target_chars_basis": "(fixture)",
    }
    shape.update(over)
    return shape


def _generation_fixture_body(**over: Any) -> dict:
    """A PASSING window-2 soak body at `FIXTURE_GENERATION_LOAD`'s shape, mutated by ``over``."""
    body: dict[str, Any] = {
        "tier": "soak",
        "plane": PLANE_GENERATION,
        "window": WINDOWS[2],
        "arm": "incumbent",
        "started_utc": "2026-09-14T00:00:00Z",
        "ended_utc": "2026-09-14T02:00:00Z",
        "minutes": 120.4,
        "minutes_requested": 120.0,
        "minutes_under_load": 120.0,
        "drain_tail_minutes": 0.4,
        "generate_width": 8,
        "attested_engines": len(W2_ATTESTED_ALIASES),
        "attested_aliases": list(W2_ATTESTED_ALIASES),
        # The LIVE dispatcher caps the record carries (refusal 15). 12 on `km-generate` is the
        # R6 cap, which is >= this fixture's 8-wide pool, so the clean case stays clean and the
        # refusal-15 fixtures move only this number.
        "engine_caps": {
            alias: 12 if alias == GENERATE_ALIAS else 8 for alias in W2_ATTESTED_ALIASES
        },
        "engine_identity_before": _generation_fixture_identity(),
        "engine_identity_after": _generation_fixture_identity(),
        "request_shape": _generation_fixture_shape(),
        "threads_ended_before_deadline": 0,
        "requests": {
            "generate": 900,
            "errors": 0,
            "empty_answers": 0,
            "by_status": {"ok": 900},
        },
        "dispatch_engine_down_count": 0,
        "dispatch_engine_down_events": [],
        "dispatch_engine_down_journal_lines": 0,
        "exit_reason": "completed",
    }
    body.update(over)
    return body


#: ``(label, body, minutes_required, passes)`` — the pin on this door's verdicts (round-2 F5,
#: re-aimed round-4 F2).
#:
#: Every entry is read at the DEFAULT keyword requirements by
#: ``test_refusal_fixtures_are_the_verdicts_this_door_gives`` (the verdicts), by
#: ``test_refusal_fixtures_cover_every_refusal_this_door_has`` (a case behind every refusal
#: branch in the door's AST) and by lane E3's ``test_this_modules_soak_reader_is_lane_e2s``,
#: which asserts `arm-register` is reading THIS function rather than a copy of it. While the
#: lanes ran in parallel E3 did carry a copy, and the two drifted once; the copy is gone
#: (`arms._soak_refusal` calls in), so the fixtures now guard the door itself.
REFUSAL_FIXTURES: list[tuple[str, Any, float, bool]] = [
    ("a clean 16+8 two-hour soak", _fixture_body(), 120.0, True),
    ("absent", None, 120.0, False),
    ("not an object", ["soak"], 120.0, False),
    ("short held span", _fixture_body(minutes_under_load=119.5), 120.0, False),
    ("wall clock long, held span short", _fixture_body(minutes_under_load=100.0), 120.0, False),
    ("interrupted", _fixture_body(exit_reason="interrupted"), 120.0, False),
    ("engine went down", _fixture_body(dispatch_engine_down_count=1), 120.0, False),
    ("unread down count", _fixture_body(dispatch_engine_down_count=None), 120.0, False),
    ("journal disagrees", _fixture_body(dispatch_engine_down_journal_lines=2), 120.0, False),
    (
        "wedged serve (errors)",
        _fixture_body(requests={"extract": 9, "ocr": 3, "errors": 4}),
        120.0,
        False,
    ),
    ("one-wide extract", _fixture_body(extract_width=1), 120.0, False),
    ("no OCR pool", _fixture_body(ocr_width=0), 120.0, False),
    (
        "widths recorded, no load applied",
        _fixture_body(requests={"extract": 0, "ocr": 0, "errors": 0}),
        120.0,
        False,
    ),
    (
        "one attested engine",
        _fixture_body(attested_extract_engines=1, attested_extract_aliases=["km-extract-1"]),
        120.0,
        False,
    ),
    ("dead load threads", _fixture_body(threads_ended_before_deadline=15), 120.0, False),
    ("unread width", _fixture_body(extract_width="16"), 120.0, False),
    ("unread engine count", _fixture_body(attested_extract_engines=None), 120.0, False),
    ("a required key is absent", _fixture_body(started_utc=None), 120.0, False),
    ("requests is not an object", _fixture_body(requests=[]), 120.0, False),
    ("unread wall clock", _fixture_body(minutes="120"), 120.0, False),
    ("infinite wall clock", _fixture_body(minutes=float("inf")), 120.0, False),
    ("unread held span", _fixture_body(minutes_under_load=None), 120.0, False),
    ("infinite held span", _fixture_body(minutes_under_load=float("inf")), 120.0, False),
    (
        "out-of-range held span (a 400-digit integer)",
        _fixture_body(minutes_under_load=10**400),
        120.0,
        False,
    ),
    (
        "unread request tally",
        _fixture_body(requests={"extract": "900", "ocr": 300, "errors": 0}),
        120.0,
        False,
    ),
    (
        "unread error tally",
        _fixture_body(requests={"extract": 900, "ocr": 300, "errors": None}),
        120.0,
        False,
    ),
    ("unread dead-thread count", _fixture_body(threads_ended_before_deadline=None), 120.0, False),
    (
        "an attested engine has no identity row",
        _fixture_body(attested_extract_aliases=["km-extract-1", "km-extract-9"]),
        120.0,
        False,
    ),
    (
        "count of 2 over one named engine (duplicate alias)",
        _fixture_body(attested_extract_aliases=["km-extract-1"]),
        120.0,
        False,
    ),
    ("unread attested engine names", _fixture_body(attested_extract_aliases=None), 120.0, False),
    (
        "unrecorded engine identity",
        _fixture_body(engine_identity_after=None),
        120.0,
        False,
    ),
    (
        "an attested engine is unserved after the load",
        _fixture_body(
            engine_identity_after=_fixture_identity(km_extract_2={"engine_served": False})
        ),
        120.0,
        False,
    ),
    (
        "the serve was rebuilt mid-soak",
        _fixture_body(engine_identity_after=_fixture_identity(km_extract_1={"build": "0.11.1"})),
        120.0,
        False,
    ),
    (
        # r655 Fable r1 MINOR-2: the gateway served name was not read after the load, so the
        # build reads None there — refused, and named as a READ GAP, never as a rebuild.
        "the gateway served name was not read at one end of the soak",
        _fixture_body(
            engine_identity_after=_fixture_identity(
                km_extract_1={
                    "build": None,
                    "identity_confirmed": False,
                    "served_name_source": "alias-fallback",
                }
            )
        ),
        120.0,
        False,
    ),
    (
        "an engine vanished from the identity read after the load",
        _fixture_body(
            engine_identity_after={a: r for a, r in _fixture_identity().items() if a != "km-ocr"}
        ),
        120.0,
        False,
    ),
    (
        "an engine was already down before the load",
        _fixture_body(engine_identity_before=_fixture_identity(km_ocr={"engine_served": False})),
        120.0,
        False,
    ),
    (
        "the OCR engine was restarted onto other weights mid-soak",
        _fixture_body(
            engine_identity_after=_fixture_identity(km_ocr={"weights": ["/models/OTHER"]})
        ),
        120.0,
        False,
    ),
    # `[OPEN-2]`: the ROUTING branch. A generation-plane body reaches this door through the same
    # single call `arms._soak_refusal` makes, and is read against WINDOW 2's pre-registration
    # rather than against ingestion constants it has no keys for. Since act 13 / R6 that
    # pre-registration exists (12 / 0.1 / 4 / 0.25), so this fixture's 8-wide body now refuses
    # for being NARROWER than the ruled width instead of for the load being unruled — a
    # refusal either way, which is what this 4-tuple pins. The generation door's OWN branches
    # are pinned by `GENERATION_REFUSAL_FIXTURES`, which can carry a load this tuple cannot.
    (
        "a window-2 generation soak, narrower than the ruled act-13 width",
        _generation_fixture_body(),
        120.0,
        False,
    ),
    # Round-1 MINOR-1: a dry run that ended at its DEADLINE records `exit_reason: "completed"`,
    # so nothing else in this door tells it apart from a soak. Its own key does.
    ("a --dry-run record", _fixture_body(dry_run=True, max_requests=30), 120.0, False),
]


# ------------------------------------------- the generation door's fixtures (`[OPEN-2]`)

#: The pre-registration `GENERATION_REFUSAL_FIXTURES` are read against — the SHAPE of an act-13
#: ruling, never the ruling: these are the numbers the session-86 dry run used under a
#: deliberately uncommitted `[soak]` block, kept here so the door's verdicts have a load to be
#: read against at all. **It is deliberately NOT the ruled load** (act 13 / R6 wrote 12 / 0.1 /
#: 4 / 0.25 into `bars-w2-retrieval.toml`): a fixture that tracked the pre-registration would
#: stop being able to show that the door reads the FILE, and every verdict below would move the
#: day the owner re-rules a number.
FIXTURE_GENERATION_LOAD = WindowLoad(
    plane=PLANE_GENERATION,
    source="soak.FIXTURE_GENERATION_LOAD (a fixture, not a pre-registration)",
    generate_width=8,
    applied_load_floor=0.5,
    attested_engines=1,
    empty_answer_max_fraction=0.25,
)

#: ``(label, body, minutes_required, load, passes)`` — the pin on `_generation_refusal`'s
#: verdicts, and (through ``test_generation_refusal_fixtures_cover_every_refusal_that_door_has``)
#: on there being a case behind every refusal branch in ITS AST.
#:
#: Five-wide rather than four, because a generation verdict is only readable against a load: the
#: ingestion door carries its pre-registration as module constants and this one cannot, which is
#: the whole of `[OPEN-2]`. `REFUSAL_FIXTURES` keeps its four-tuple shape and its own test
#: untouched; the entry it gained is the ROUTING branch, whose verdict needs no load.
GENERATION_REFUSAL_FIXTURES: list[tuple[str, Any, float, WindowLoad | None, bool]] = [
    (
        "a clean 8-wide 120-minute generation soak",
        _generation_fixture_body(),
        120.0,
        FIXTURE_GENERATION_LOAD,
        True,
    ),
    (
        "a required key is absent",
        _generation_fixture_body(started_utc=None),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "requests is not an object",
        _generation_fixture_body(requests=[]),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    # `load=None` means "resolve it from the body's own window". Act 13 is RULED since session
    # 87, so `WINDOWS[2]` now resolves; the branch this case has to keep covered is the
    # `LoadUnruled` one, and the body that still reaches it names a window no table knows.
    (
        "the body names a window whose load is not pre-registered anywhere",
        _generation_fixture_body(window="w9-imaginary"),
        120.0,
        None,
        False,
    ),
    (
        "a --dry-run record",
        _generation_fixture_body(dry_run=True, max_requests=30),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    # Round-1 MAJOR-2, the other direction: an INGESTION-shaped body (no `plane` key — every
    # artefact written before this pre-step) under a GENERATION load. It is routed by
    # `soak_refusal`, not by this door, so the fixture lives beside its sibling and the
    # assertion is in `test_the_routing_is_on_the_artefacts_own_stamp` as well.
    (
        "an ingestion-shaped body under a generation load",
        _fixture_body(),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "the window pre-registers an INGESTION load",
        _generation_fixture_body(),
        120.0,
        WINDOW_LOAD[WINDOWS[1]],
        False,
    ),
    (
        "unread wall clock",
        _generation_fixture_body(minutes="120"),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "unread held span",
        _generation_fixture_body(minutes_under_load=float("inf")),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "unread width",
        _generation_fixture_body(generate_width="8"),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "unread request tally",
        _generation_fixture_body(requests={"generate": "900", "errors": 0}),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "unread engine count",
        _generation_fixture_body(attested_engines=None),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "unread attested alias names",
        _generation_fixture_body(attested_aliases=None),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "a count that disagrees with the engines it names",
        _generation_fixture_body(attested_engines=9),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "the generation alias itself is not attested",
        _generation_fixture_body(
            attested_engines=1,
            attested_aliases=["km-rerank"],
            engine_identity_before=_generation_fixture_identity(),
            engine_identity_after=_generation_fixture_identity(),
        ),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "unrecorded engine identity",
        _generation_fixture_body(engine_identity_after=None),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "an attested engine has no identity row",
        _generation_fixture_body(
            attested_engines=5, attested_aliases=[*W2_ATTESTED_ALIASES, "km-extract-1"]
        ),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "no request shape recorded",
        _generation_fixture_body(request_shape=None),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "the load was issued against another alias",
        _generation_fixture_body(request_shape=_generation_fixture_shape(alias="km-rerank")),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "the explicit enable_thinking was not sent (this serve thinks by default)",
        _generation_fixture_body(request_shape=_generation_fixture_shape(enable_thinking=None)),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "an unread prompt size",
        _generation_fixture_body(request_shape=_generation_fixture_shape(prompt_chars=0)),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "unread dead-thread count",
        _generation_fixture_body(threads_ended_before_deadline=None),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "unread down count",
        _generation_fixture_body(dispatch_engine_down_count=None),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "interrupted",
        _generation_fixture_body(exit_reason="interrupted"),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "short held span",
        _generation_fixture_body(minutes_under_load=119.5),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "a narrower pool than pre-registered",
        _generation_fixture_body(generate_width=2),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "fewer attested aliases than pre-registered",
        _generation_fixture_body(
            attested_engines=4,
            attested_aliases=list(W2_ATTESTED_ALIASES),
        ),
        120.0,
        WindowLoad(plane=PLANE_GENERATION, source="fixture", generate_width=8, attested_engines=5),
        False,
    ),
    (
        "the serve was rebuilt mid-soak",
        _generation_fixture_body(
            engine_identity_after=_generation_fixture_identity(km_generate={"build": "0.11.1"})
        ),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "widths recorded, no load applied",
        _generation_fixture_body(requests={"generate": 3, "errors": 0, "empty_answers": 0}),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    # Refusal 15 (Fable round-1 MAJOR-1): the R6 cap raise and the km-dispatch restart it needs
    # get a DOOR, not a sentence. The pair moves exactly one number — the live cap — so what
    # separates them is the thing under test and nothing else.
    (
        "a 12-wide pool under a dispatcher still admitting 8 (the restart did not happen)",
        _generation_fixture_body(
            generate_width=12,
            engine_caps={a: 8 for a in W2_ATTESTED_ALIASES},
        ),
        120.0,
        WindowLoad(
            plane=PLANE_GENERATION,
            source="fixture",
            generate_width=12,
            applied_load_floor=0.1,
            attested_engines=1,
            empty_answer_max_fraction=0.25,
        ),
        False,
    ),
    (
        "the same 12-wide pool once the dispatcher admits 12",
        _generation_fixture_body(
            generate_width=12,
            engine_caps={a: 12 if a == GENERATE_ALIAS else 8 for a in W2_ATTESTED_ALIASES},
        ),
        120.0,
        WindowLoad(
            plane=PLANE_GENERATION,
            source="fixture",
            generate_width=12,
            applied_load_floor=0.1,
            attested_engines=1,
            empty_answer_max_fraction=0.25,
        ),
        True,
    ),
    (
        "the dispatcher's cap for km-generate is unread",
        _generation_fixture_body(engine_caps={a: None for a in W2_ATTESTED_ALIASES}),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "the record carries no engine_caps at all",
        _generation_fixture_body(engine_caps={"km-rerank": 8}),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    # OI-409 / act 13 / R6. The tally is SEPARATE from `errors` and so is its refusal; an
    # ABSENT count is malformed, not zero (every pre-OI-409 artefact lacks the key, and reading
    # it as "no empties" would be the door quietly not existing on exactly those records).
    (
        "the empty-answer tally is unread",
        _generation_fixture_body(requests={"generate": 900, "errors": 0}),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "more empty answers than the pre-registered fraction",
        _generation_fixture_body(
            requests={
                "generate": 900,
                "errors": 0,
                "empty_answers": 226,  # 0.2511 of 900, one over floor(0.25 x 900) = 225
                "by_status": {"ok": 674, "error_LLMEmptyAnswer": 226},
            }
        ),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "empty answers exactly AT the pre-registered fraction still pass",
        _generation_fixture_body(
            requests={
                "generate": 900,
                "errors": 0,
                "empty_answers": 225,  # floor(0.25 x 900); the bound is inclusive
                "by_status": {"ok": 675, "error_LLMEmptyAnswer": 225},
            }
        ),
        120.0,
        FIXTURE_GENERATION_LOAD,
        True,
    ),
    (
        "dead load threads",
        _generation_fixture_body(threads_ended_before_deadline=3),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "an engine went down",
        _generation_fixture_body(dispatch_engine_down_count=1),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "the journal disagrees with the audit count",
        _generation_fixture_body(dispatch_engine_down_journal_lines=2),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
    (
        "a wedged serve (TRANSPORT errors after the retry ladder), empty answers within bound",
        _generation_fixture_body(
            requests={"generate": 900, "errors": 4, "empty_answers": 3},
        ),
        120.0,
        FIXTURE_GENERATION_LOAD,
        False,
    ),
]


# ------------------------------------------------------------------- the audit-log read


def audit_max_id(engine: Any) -> int | None:
    """``SELECT max(id) FROM km.audit_log`` — an O(1) pkey read. None on an empty table.

    The ``statement_timeout`` is not decoration: OI-201 asks for it on EVERY ad-hoc statement
    against the live ``km`` database, and "this one is O(1) in practice" is the reasoning that
    put unbounded queries on this box in the first place.
    """
    from sqlalchemy import text

    with engine.connect() as conn:
        conn.execute(text(f"SET LOCAL statement_timeout = '{AUDIT_STATEMENT_TIMEOUT}'"))
        value = conn.execute(text("SELECT max(id) FROM km.audit_log")).scalar()
        conn.rollback()  # read-only: the SET LOCAL dies with the transaction
    return None if value is None else int(value)


def mirror_flushed(engine: Any, after_id: int | None) -> bool:
    """Is there a ``dispatch.snapshot`` row ABOVE ``after_id``? (pkey-bounded, OI-201.)

    That row is the mirror's receipt: it is written in the same transaction as the alerts that
    were queued when it ran, so its existence proves the queue was drained past the soak's
    load. ``after_id`` None means the audit log was empty, and any snapshot row will do.
    """
    from sqlalchemy import text

    sql = text("SELECT 1 FROM km.audit_log WHERE id > :after_id AND action = :action LIMIT 1")
    low = -1 if after_id is None else int(after_id)
    with engine.connect() as conn:
        conn.execute(text(f"SET LOCAL statement_timeout = '{AUDIT_STATEMENT_TIMEOUT}'"))
        conn.execute(text(f"SET LOCAL work_mem = '{AUDIT_WORK_MEM}'"))
        found = conn.execute(sql, {"after_id": low, "action": SNAPSHOT_ACTION}).scalar()
        conn.rollback()
    return found is not None


def wait_for_mirror(
    engine: Any,
    after_id: int | None,
    *,
    timeout_s: float = MIRROR_WAIT_S,
    poll_s: float = MIRROR_POLL_S,
    sleep: Any = time.sleep,
    clock: Any = time.monotonic,
) -> dict:
    """Block until the dispatcher's audit mirror is proven caught up, or give up.

    Why this exists: the dispatcher does NOT write alerts synchronously. `_raise_alert`
    (`server.py:137-141`) queues them and `_mirror` flushes on the housekeeper tick, skipping
    entirely with no DSN and backing off ``SNAPSHOT_BACKOFF_S`` after any write failure — which
    is exactly the state a box under a 24-thread soak can be in. Reading ``max(id)`` the
    instant the load drains therefore brackets a window an alert raised in the last seconds
    (or during a backoff) lands OUTSIDE of, and the soak would record 0 and PASS with an
    engine down. Waiting for the receipt closes that; failing to get one is recorded as
    ``confirmed: False``, and the caller writes ``dispatch_engine_down_count: null``, which
    `soak_refusal` already refuses ("an unread count is not a zero count").

    Returns ``{"confirmed": bool, "waited_s": float, "error": str | None}``. A read error is
    an unconfirmed mirror, never an exception out of a two-hour soak.
    """
    started = clock()
    error: str | None = None
    while True:
        try:
            if mirror_flushed(engine, after_id):
                return {"confirmed": True, "waited_s": round(clock() - started, 3), "error": None}
            error = None
        except Exception as exc:  # noqa: BLE001 - an unreadable mirror is an unread count
            error = f"{type(exc).__name__}: {exc}"
        if clock() - started >= float(timeout_s):
            return {
                "confirmed": False,
                "waited_s": round(clock() - started, 3),
                "error": error or f"no {SNAPSHOT_ACTION} row within {float(timeout_s):.0f}s",
            }
        sleep(float(poll_s))


def audit_down_events(engine: Any, start_id: int | None, end_id: int | None) -> list[dict]:
    """The ``DISPATCH_ENGINE_DOWN`` alert ROWS inside the pkey range the soak bracketed `[X5]`.

    ``start_id`` is the max id BEFORE the soak (exclusive) and ``end_id`` the max id after
    (inclusive), so the range is exactly the rows the soak's own window could have produced. A
    ``None`` start means the table was empty at the start (count from 0); a ``None`` end means
    it is still empty, so there is nothing to count.

    Each row carries ``{id, ts, engine}`` — ``ref->>'engine'`` is the alias `alert_ref`
    (`km/dispatch/status.py:82-92`) puts on every engine-scoped alert. The count alone cannot
    say WHICH engine dropped, and a two-hour soak refused by an engine outside the attested set
    is a two-hour loss the record must be able to explain (round-2 F6).

    OI-201 posture, every clause load-bearing: the pkey range is the index-backed predicate,
    the ``LIMIT`` caps the work, ``statement_timeout`` caps the wall clock and ``work_mem``
    caps the memory on a box whose OOM killer takes Postgres down with it.
    """
    from sqlalchemy import text

    if end_id is None:
        return []
    low = -1 if start_id is None else int(start_id)
    sql = text(
        "SELECT id, ts, ref->>'engine' AS engine FROM km.audit_log"
        "   WHERE id > :start_id AND id <= :end_id"
        f"     AND action = '{ALERT_ACTION}'"
        f"     AND ref->>'kind' = '{ALERT_KIND}'"
        f"   ORDER BY id LIMIT {ALERT_LIMIT}"
    )
    with engine.connect() as conn:
        conn.execute(text(f"SET LOCAL statement_timeout = '{AUDIT_STATEMENT_TIMEOUT}'"))
        conn.execute(text(f"SET LOCAL work_mem = '{AUDIT_WORK_MEM}'"))
        rows = conn.execute(sql, {"start_id": low, "end_id": int(end_id)}).mappings().all()
        conn.rollback()  # read-only: nothing to commit, and the SET LOCALs die with the tx
    return [{"id": int(r["id"]), "ts": str(r["ts"]), "engine": r["engine"]} for r in rows]


def audit_down_count(engine: Any, start_id: int | None, end_id: int | None) -> int:
    """How many of those rows there are — the value `soak_refusal` gates on.

    One query, not two: the count is ``len`` of the events, so the number in the artefact and
    the engines named beside it can never come from different reads. The ``LIMIT`` caps both
    identically (a soak with 1000 engine-down alerts has failed a hundred times over).
    """
    return len(audit_down_events(engine, start_id, end_id))


def journal_down_count(started_utc: str, ended_utc: str, unit: str = DISPATCH_UNIT) -> dict:
    """A SECOND witness to the same alerts, off the dispatcher's journal.

    Returns ``{"count": int | None, "reason": str | None}``. Never raises and never fails the
    soak: ``journalctl`` may be absent, may refuse a non-root reader, or may have rotated the
    window away, and none of those is evidence about the serve. A ``None`` count with a reason
    is an honest silence; a count that DISAGREES with the audit read is what a reader wants to
    see, which is why both numbers are recorded rather than reconciled here.
    """
    binary = shutil.which("journalctl")
    if binary is None:
        return {"count": None, "reason": "journalctl is not on PATH"}
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [
                binary,
                "-u",
                unit,
                "--since",
                started_utc,
                "--until",
                ended_utc,
                "--no-pager",
                "-o",
                "cat",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001 - a cross-check must not end a two-hour soak
        return {"count": None, "reason": f"{type(exc).__name__}: {exc}"}
    if proc.returncode != 0:
        return {
            "count": None,
            "reason": f"journalctl exited {proc.returncode}: {(proc.stderr or '').strip()[:200]}",
        }
    return {
        "count": sum(1 for line in proc.stdout.splitlines() if JOURNAL_ALERT_PREFIX in line),
        "reason": None,
    }


# ----------------------------------------------------------------- identity and packs


def engine_identity_block(snap: dict, cfg: Any, aliases: list[str]) -> dict:
    """Per-alias ``{served, weights, max_model_len, build}`` — the dispatcher's identity plus
    the MACHINE-read ``/version`` build `[X11]`.

    `tier0.engine_versions` is imported and called rather than re-implemented: it carries the
    ``/v1/models`` identity confirmation that keeps a build read off a shared port (gpu-host
    serves km-extract-1 and km-generate on the same :8000) out of the gateable ``build`` field.
    """
    identity = dict(snap.get("engine_identity") or {})
    unserved = unserved_aliases(snap, aliases)
    served = [a for a in aliases if a not in unserved]
    # OI-655: confirm each engine on the gateway's UPSTREAM served name (R-130-20: the embed
    # aliases are served as km-embed-text / km-embed-visual) and on the routed api_base, read off
    # the route mirror — gateway GETs only, no engine call. A gateway gap is RECORDED per alias
    # (`served_name_source` alias-fallback) so `_identity_refusal` names it instead of a restart.
    read = tier0.gateway_routes(served)
    builds = tier0.engine_versions(
        tier0._hosts_urls(cfg),
        served,
        unserved=unserved,
        routes=read.routes,
        route_gap=read.gap,
    )
    out: dict[str, dict] = {}
    for alias in aliases:
        ident = identity.get(alias) or {}
        version = builds.get(alias) or {}
        out[alias] = {
            "served": list(ident.get("served") or []),
            "weights": list(ident.get("weights") or []),
            "max_model_len": ident.get("max_model_len"),
            "engine_served": alias not in unserved,
            "build": version.get("build"),
            "build_raw": version.get("build_raw"),
            "identity_confirmed": version.get("identity_confirmed"),
            "served_name_source": version.get("served_name_source"),
            "version_error": version.get("error"),
        }
    return out


def pack_shas(scope_pack: Path, ocr_packs: tuple[Path, ...]) -> dict:
    """The load's provenance: each pack's path and the sha256 of its manifest.

    The scope pack's manifest IS ``pack.jsonl`` (its item list); an OCR pack's is
    ``sample-manifest.jsonl``, and `ocr_arm.pack_sha256` is the function the OCR leg already
    gates page identity on, called here so the two records name the same bytes.
    """
    return {
        "scope": {
            "path": str(scope_pack),
            "manifest": "pack.jsonl",
            "sha256": sha256_file(Path(scope_pack) / "pack.jsonl"),
        },
        "ocr": [
            {
                "path": str(pack),
                "manifest": "sample-manifest.jsonl",
                "sha256": ocr_arm.pack_sha256(Path(pack)),
            }
            for pack in ocr_packs
        ],
    }


# ------------------------------------------------------------------------- the load


def _status_label(exc: BaseException | None) -> str:
    """The ``by_status`` key for one completed request: ``ok``, an HTTP status, or the type.

    An HTTP status is preferred where one exists (a 408 from the gateway and a connection reset
    are different serving stories), and the exception TYPE is the fallback — never the message,
    which carries per-request text that would explode the histogram.
    """
    if exc is None:
        return "ok"
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return f"http_{status}"
    return f"error_{type(exc).__name__}"


def _is_empty_answer(exc: BaseException | None) -> bool:
    """Is this the D-IMPL-13 empty-answer defence, and not a transport failure? (OI-409)

    Matched by CLASS through an import inside the function — `km.common.llm` is the writer of
    the exception and the only authority on it, and the name string is not the pin (a rename
    there must break here, loudly, rather than silently reclassify every empty answer as a
    transport error). The import is local because this module is imported by the CLI on hosts
    where the load path is never reached.
    """
    if exc is None:
        return False
    from km.common.llm import LLMEmptyAnswer

    return isinstance(exc, LLMEmptyAnswer)


class _Counters:
    """Thread-safe tallies. One lock, held only around the increment.

    ``max_requests`` is the ``--dry-run`` cap: the TOTAL across every pool, checked inside the
    same lock as the increment so no two threads can each believe they were the last. Reaching
    it sets ``stop`` — the pools then finish their in-flight request and exit, exactly as they do
    at the deadline — and stamps ``capped_at`` so the caller can record the moment the load
    stopped being APPLIED rather than the moment the last request drained.
    """

    def __init__(
        self, *, stop: threading.Event | None = None, max_requests: int | None = None
    ) -> None:
        self._lock = threading.Lock()
        self._stop = stop
        self._max = None if max_requests is None else int(max_requests)
        self.extract = 0
        self.ocr = 0
        self.generate = 0
        self.errors = 0
        #: OI-409 / R6: `LLMEmptyAnswer` on the GENERATION pool only, counted APART from
        #: ``errors`` and bounded by its own pre-registration. Deliberately not applied to the
        #: extract/OCR pools: the two ingestion windows are pinned and frozen, and quietly
        #: removing a class from the `errors` their door reads would move a frozen refusal.
        self.empty_answers = 0
        self.escalations = 0
        self.capped_at: float | None = None
        self.by_status: Counter[str] = Counter()
        self.first_errors: list[str] = []

    def record(self, kind: str, exc: BaseException | None, *, escalated: bool = False) -> None:
        with self._lock:
            if kind == "extract":
                self.extract += 1
            elif kind == "generate":
                self.generate += 1
            else:
                self.ocr += 1
            if escalated:
                self.escalations += 1
            self.by_status[_status_label(exc)] += 1
            if exc is not None:
                if kind == "generate" and _is_empty_answer(exc):
                    self.empty_answers += 1
                else:
                    self.errors += 1
                if len(self.first_errors) < 10:
                    self.first_errors.append(f"{kind}: {type(exc).__name__}: {exc}")
            if self._max is not None and self.extract + self.ocr + self.generate >= self._max:
                if self.capped_at is None:
                    self.capped_at = time.monotonic()
                if self._stop is not None:
                    self._stop.set()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "extract": self.extract,
                "ocr": self.ocr,
                "errors": self.errors,
                "by_status": dict(sorted(self.by_status.items())),
                "ocr_escalations": self.escalations,
                "first_errors": list(self.first_errors),
            }

    def generation_snapshot(self) -> dict:
        """The tally a GENERATION soak records: no extract/OCR keys it has no value for."""
        with self._lock:
            return {
                "generate": self.generate,
                "errors": self.errors,
                # OI-409: SEPARATE from `errors` and never folded back into it. `by_status`
                # still carries `error_LLMEmptyAnswer`, so the two readings sit side by side
                # and `errors + empty_answers` is the total that did not answer.
                "empty_answers": self.empty_answers,
                "by_status": dict(sorted(self.by_status.items())),
                "first_errors": list(self.first_errors),
            }


def _cycler(items: list[Any]) -> Any:
    """A thread-safe ``next()`` over an endless cycle of ``items``."""
    lock = threading.Lock()
    it = itertools.cycle(items)

    def _next() -> Any:
        with lock:
            return next(it)

    return _next


def _run_pool(
    width: int,
    deadline: float,
    stop: threading.Event,
    one: Any,
    *,
    label: str = "soak",
    on_exit: Any = None,
) -> list[threading.Thread]:
    """Start ``width`` daemon threads, each calling ``one()`` until the deadline or ``stop``.

    Every thread reports its OWN exit through ``on_exit(name, monotonic, exc)`` — round-2 F4:
    ``_one_extract``/``_one_ocr`` swallow ``Exception`` into the tally, but anything else
    (a ``SystemExit`` out of a lower layer, a ``MemoryError``, a bug in ``record``) killed the
    thread silently, and the outer wait ends only when EVERY thread is gone. Fifteen of
    sixteen extract threads dying in minute 1 therefore left an artefact reading "width 16,
    held 120 min, 0 errors". The exception is caught here so the exit is RECORDED rather than
    printed to a stderr nobody keeps; `run_soak` turns an early exit into a refusal.
    """

    def _loop() -> None:
        exc: BaseException | None = None
        try:
            while not stop.is_set() and time.monotonic() < deadline:
                one()
        except BaseException as err:  # noqa: BLE001 - a dead thread must be COUNTED, not lost
            exc = err
        finally:
            if on_exit is not None:
                on_exit(threading.current_thread().name, time.monotonic(), exc)

    threads = [
        threading.Thread(target=_loop, daemon=True, name=f"{label}-{i}") for i in range(width)
    ]
    for thread in threads:
        thread.start()
    return threads


#: The question the composer-shaped load turn asks. Content-free on purpose: the soak is a
#: precondition on the SERVE, not a measurement of an answer, so nothing downstream reads what
#: came back. What must be production-shaped is the SIZE and the framing, which the renderer
#: below supplies.
SOAK_QUERY = "Summarise what the sources below say, with citations."


def composer_load_messages(cfg: Any, texts: Sequence[str], target_chars: int) -> list[dict]:
    """The PRODUCTION composer request, reused rather than re-implemented.

    ``km.retrieval.composer`` builds every ``/ask`` body as two turns: its own system prompt
    (``prompts/composer/v4.md``) and a user turn of ``<pages>/<chunks>/<tensions>/<question>/
    <instructions>`` containers rendered from numbered cite blocks. The soak calls THOSE two
    functions — `_system_prompt_v3` and `_render_user_message_v2` — with chunk blocks filled
    from the scope pack's own corpus text, padded to ``target_chars``. Reaching past the
    underscore is deliberate and is the lesser evil by the module's own rule: a soak that
    exercised a bespoke request shape would be a soak of the harness, and re-spelling the
    framing here would be a second copy of a prompt the pin does not cover.

    No DB, no retrieval: a soak needs the SHAPE and the SIZE of the traffic, not its content.
    The blocks are numbered 1..n by `build_blocks_v2`, so the rendered turn is byte-shaped like
    a real one.
    """
    from uuid import UUID

    from km.retrieval.composer import (  # noqa: PLC0415 - deferred: composer imports the DB layer
        CiteBlock,
        _render_user_message_v2,
        _system_prompt_v3,
        build_blocks_v2,
    )

    pool = [t for t in texts if t and t.strip()] or ["(no corpus text available)"]
    chunks: list[CiteBlock] = []
    total = 0
    index = 0
    while total < max(1, int(target_chars)):
        text = pool[index % len(pool)]
        index += 1
        chunks.append(
            CiteBlock(
                cite_id=len(chunks) + 1,
                chunk_id=UUID(int=index),
                doc_id=UUID(int=1),
                text=text,
                doc_title=f"soak source {index}",
                source_type="book",
                language="en",
                page=None,
                char_start=0,
                char_end=len(text),
                visual=False,
            )
        )
        total += len(text)
        if len(chunks) > 4000:  # pragma: no cover - a pathological pack of empty items
            break
    user = _render_user_message_v2(SOAK_QUERY, "en", build_blocks_v2([], chunks), [])
    return [
        # `cfg` (W8-2 session 90 lane R, r1 fold 10): the system prompt is now resolved PER
        # SERVED MODEL, and `_load_turn_target_chars` already sizes this turn with
        # `context_budget_tokens(cfg)` — which charges the resolved prompt. Calling the no-arg
        # form here would size the turn against one prompt and send another, which is exactly
        # the asymmetry the budget exists to prevent.
        {"role": "system", "content": _system_prompt_v3(cfg)},
        {"role": "user", "content": user},
    ]


def run_generation_soak(
    paths: RunPaths,
    *,
    client: Any,
    cfg: Any,
    minutes: float,
    generate_width: int,
    aliases: Sequence[str] = W2_ATTESTED_ALIASES,
    dispatch_url: str | None = None,
    scope_pack: Path = scope_probe.SCOPE_PACK,
    limit: int | None = None,
    audit_engine: Any = None,
    mirror_timeout_s: float = MIRROR_WAIT_S,
    mirror_poll_s: float = MIRROR_POLL_S,
    max_requests: int | None = None,
    dry_run: bool = False,
) -> dict:
    """Hold the GENERATION plane under composer-shaped load and return the body (UNWRITTEN).

    The window-1 soak's structure verbatim — two durations (the HELD span is the gated one, wall
    clock carries the drain tail), per-thread exit recording, the identity read before AND
    after, the pkey-bracketed `km.audit_log` down-count with its mirror wait (OI-201, unchanged
    by `[OPEN-2]` part iii), the journal as a second witness. What differs is the three things
    a retrieval plane forces:

    * **The traffic.** One pool of ``generate_width`` threads issuing `composer_load_messages`
      against ``km-generate``, through `LLMClient.generate` — so every request self-admits at
      `km-dispatch` ``/acquire`` like every other driver (OI-390) and the client's own retry
      ladder and timeouts apply. ``max_tokens`` is `[composer].reasoning_max_tokens` and the
      body carries the EXPLICIT ``chat_template_kwargs {"enable_thinking": true}`` the frozen
      ON path sends (`composer._generate_kwargs`) beside the OI-57 cache buster. The shape is
      RECORDED (``request_shape``) and the door refuses a record that does not carry it: on this
      serve the absent key is not "off" (rule 9, probe
      ``eval/reports/session-86/e6-w2/default-thinking-probe.json``).
    * **The attestation.** ``km-rerank`` and the two retrieval embedders are attested SIBLINGS
      (identity + ``/version`` before and after) and take no load: a retrieval answer is
      composed across all four, and an engine restarted at minute 60 is a moved serve whichever
      one it was. The count is derived from the dispatcher (`attested_serving_aliases`).
    * **No extract or OCR keys at all.** The body says ``plane: "generation"`` and carries
      ``generate_width`` / ``requests.generate`` / ``attested_engines``; writing
      ``extract_width: 0`` into it would be a key with no honest value that the ingestion door
      would then read.

    ``dry_run`` only labels the body (and, with ``max_requests``, bounds it): the CALLER decides
    where it lands, and `cli` sends a dry run to `DRY_RUN_REL` and never to `SOAK_REL`.
    """
    aliases = dedupe_aliases(list(aliases))
    if GENERATE_ALIAS not in aliases:
        raise ValueError(
            f"the window-2 load is issued against {GENERATE_ALIAS!r}; --aliases {aliases} does "
            "not name it"
        )
    items, _labels = scope_probe.load_pack(scope_pack)
    if limit:
        items = sorted(items, key=lambda i: str(i.get("item_id")))[:limit]
    texts = [str(i.get("text") or "") for i in items]
    if not texts:
        raise ValueError(f"the scope pack {scope_pack} yielded no text to build a load turn from")

    from km.retrieval.composer import composer_output_tokens

    composer_cfg = (getattr(cfg, "toml", cfg) or {}).get("composer", {})
    max_tokens = int(composer_output_tokens(cfg, int(composer_cfg.get("max_tokens", 2048))))
    temperature = float(composer_cfg.get("temperature", 0.2))
    target_chars = _load_turn_target_chars(cfg)
    messages = composer_load_messages(cfg, texts, target_chars)
    prompt_chars = sum(len(str(m["content"])) for m in messages)
    from km.common.llm import thinking_kwargs

    # the composer's ON intent through the ONE helper (OI-799: the wire form is the model's reasoning profile)
    extra_body = {"cache": {"no-cache": True}, **thinking_kwargs(True)}
    request_shape = {
        "alias": GENERATE_ALIAS,
        "prompt_chars": prompt_chars,
        "user_turn_chars": len(str(messages[-1]["content"])),
        "max_tokens": max_tokens,
        "temperature": temperature,
        "enable_thinking": True,
        "cache_posture": "extra_body cache:{no-cache} (OI-57)",
        # NOTE-3: production `/ask` composes through `generate_stream` (``stream: true``); this
        # is the BLOCKING path. The engine work is the same, the gateway path is not, and a
        # record that did not say so would be read as "the production request" without
        # qualification.
        "streaming": False,
        "shape_source": (
            "km.retrieval.composer._system_prompt_v3 + _render_user_message_v2 + "
            "composer_output_tokens — the production path, called by name (blocking, not the "
            "streaming path /ask uses)"
        ),
        "target_chars": target_chars,
        "target_chars_basis": _LOAD_TURN_BASIS,
        **_measure_prompt_tokens(client, messages, extra_body, max_tokens),
    }
    # NOTE-2: what the identity block on THIS plane can and cannot catch, said in the record
    # rather than inferred from an empty `served`/`weights` pair by a later reader.
    identity_basis = (
        "build only — the dispatcher publishes engine_identity for the EXTRACT engines, so on "
        "the retrieval plane served/weights/max_model_len are empty for all four aliases and "
        "only tier0.engine_versions' machine read of /version moves. A mid-soak restart onto a "
        "different vLLM BUILD is caught; a restart onto different WEIGHTS on the same build is "
        "NOT — no weights read exists on this plane (the per-arm serving pin is arm-register's, "
        "PREREG-e6-w2 [OPEN-10])"
    )

    snap_before = dispatch_snapshot(dispatch_url)
    identity_before = engine_identity_block(snap_before, cfg, aliases)
    attested = attested_serving_aliases(snap_before, list(aliases))
    start_id = audit_max_id(audit_engine) if audit_engine is not None else None

    stop = threading.Event()
    counters = _Counters(stop=stop, max_requests=max_requests)
    started_utc = utc_now()
    started_at = time.monotonic()
    deadline = started_at + float(minutes) * 60.0
    load_ended_at = deadline

    def _one_generate() -> None:
        exc: BaseException | None = None
        try:
            client.generate(
                messages,
                model=GENERATE_ALIAS,
                max_tokens=max_tokens,
                temperature=temperature,
                extra_body=extra_body,
                max_retry_tokens=max_tokens,
            )
        except Exception as err:  # noqa: BLE001 - an error is a COUNT, never the end of a soak
            exc = err
        counters.record("generate", exc)

    exit_reason = "completed"
    threads: list[threading.Thread] = []
    exits: list[tuple[str, float, BaseException | None]] = []
    exits_lock = threading.Lock()

    def _on_exit(name: str, at: float, exc: BaseException | None) -> None:
        with exits_lock:
            exits.append((name, at, exc))

    try:
        threads += _run_pool(
            max(0, int(generate_width)),
            deadline,
            stop,
            _one_generate,
            label="soak-generate",
            on_exit=_on_exit,
        )
        while any(t.is_alive() for t in threads):
            for thread in threads:
                thread.join(timeout=1.0)
    except KeyboardInterrupt:  # pragma: no cover - operator's Ctrl-C, exercised live
        exit_reason = "interrupted"
        load_ended_at = time.monotonic()
        stop.set()
        for thread in threads:
            thread.join(timeout=120.0)
    if exit_reason == "completed" and counters.capped_at is not None:
        # The cap, not the deadline, is what stopped the pool starting requests — so it is the
        # end of the HELD span, and the reason is named rather than rendered as "completed".
        exit_reason = "dry-run-cap"
        load_ended_at = min(load_ended_at, counters.capped_at)

    threads_alive = sum(1 for t in threads if t.is_alive())
    ended_utc = utc_now()
    measured_minutes = (time.monotonic() - started_at) / 60.0
    held_minutes = max(0.0, (min(load_ended_at, time.monotonic()) - started_at) / 60.0)
    with exits_lock:
        recorded_exits = list(exits)
    early = [e for e in recorded_exits if e[1] < load_ended_at - THREAD_EXIT_EPSILON_S]
    snap_after = dispatch_snapshot(dispatch_url)
    identity_after = engine_identity_block(snap_after, cfg, aliases)
    mirror: dict = {"confirmed": None, "waited_s": None, "error": None}
    end_id: int | None = None
    down_count: int | None = None
    down_events: list[dict] = []
    if audit_engine is not None:
        drain_id = audit_max_id(audit_engine)
        mirror = wait_for_mirror(
            audit_engine, drain_id, timeout_s=mirror_timeout_s, poll_s=mirror_poll_s
        )
        end_id = audit_max_id(audit_engine)
        if mirror["confirmed"]:
            down_events = audit_down_events(audit_engine, start_id, end_id)
            down_count = len(down_events)
    journal = journal_down_count(started_utc, utc_now())

    return {
        "tier": "soak",
        "plane": PLANE_GENERATION,
        "window": paths.window,
        "arm": paths.arm,
        "run_root": str(paths.root),
        "dry_run": bool(dry_run),
        "max_requests": None if max_requests is None else int(max_requests),
        "started_utc": started_utc,
        "ended_utc": ended_utc,
        "minutes": round(measured_minutes, 4),
        "minutes_under_load": round(held_minutes, 4),
        "drain_tail_minutes": round(max(0.0, measured_minutes - held_minutes), 4),
        "minutes_requested": float(minutes),
        "generate_width": int(generate_width),
        "requests": counters.generation_snapshot(),
        "request_shape": request_shape,
        "identity_basis": identity_basis,
        "engine_identity_before": identity_before,
        "engine_identity_after": identity_after,
        "attested_engines": len(attested),
        "attested_aliases": list(attested),
        "engine_caps": {
            alias: ((snap_before.get("engines") or {}).get(alias) or {}).get("cap")
            for alias in aliases
        },
        "dispatch_engine_down_count": down_count,
        "dispatch_engine_down_events": down_events,
        "audit_mirror_confirmed": mirror["confirmed"],
        "audit_mirror_wait_s": mirror["waited_s"],
        "audit_mirror_error": mirror["error"],
        "dispatch_engine_down_journal_lines": journal["count"],
        "dispatch_engine_down_journal_reason": journal["reason"],
        "audit_log_id_range": {"start_id": start_id, "end_id": end_id},
        "aliases": list(aliases),
        "packs": {
            "scope": {
                "path": str(scope_pack),
                "manifest": "pack.jsonl",
                "sha256": sha256_file(Path(scope_pack) / "pack.jsonl"),
            }
        },
        "scope_items": len(items),
        "limit": limit,
        "exit_reason": exit_reason,
        "threads_alive_at_exit": threads_alive,
        "load_threads": len(threads),
        "threads_ended_before_deadline": len(early),
        "thread_deaths": [
            {
                "thread": name,
                "seconds_before_deadline": round(load_ended_at - at, 3),
                "exception": None if exc is None else f"{type(exc).__name__}: {exc}",
            }
            for name, at, exc in early
        ][:20],
    }


#: How the window-2 load turn's SIZE is chosen, recorded in every body beside the number.
#:
#: The per-answer prompt length is NOT recorded in the frozen surge logs: run 3's
#: ``eval/reports/session-85/surge/run3/grade/raw.jsonl`` carries 992 answers whose keys are
#: markdown / post_check / citations / ttft / completion_ms and no prompt size. The only context
#: readings in it are the 12 ``synthesis_context_trimmed`` warnings, and those are POST-trim
#: ``est_tokens`` at the ceiling (min 11,704, median 31,312, max 37,322) — the twelve LARGEST
#: contexts, not a median of the 992. So there is no median to measure and this is an ESTIMATE,
#: said so here rather than dressed as a measurement.
#:
#: The estimate taken is the composer's OWN input ceiling under reasoning ON —
#: ``context_budget_tokens(cfg)`` tokens at ``[composer].context_chars_per_token`` — because it
#: is computable from the pinned config rather than guessed, and it is the upper edge of the
#: traffic this plane really serves (980 of 992 run-3 answers fitted UNDER it without a trim).
#: A soak is a PRECONDITION, never a rated bar, so erring at the top of the real distribution is
#: the conservative direction: it asks the serve for more than production does, and a serve that
#: holds there holds below it.
_LOAD_TURN_BASIS = (
    "context_budget_tokens(cfg) x [composer].context_chars_per_token — the composer's own "
    "input ceiling under reasoning ON. Run 3's raw.jsonl records NO per-answer prompt length "
    "(only 12 of 992 rows carry a post-trim est_tokens, and those are the largest contexts), so "
    "this is a documented ESTIMATE at the upper edge of the real distribution, not a measured "
    "median"
)


def _measure_prompt_tokens(
    client: Any, messages: list[dict], extra_body: dict, max_tokens: int
) -> dict:
    """One ``max_tokens=1`` CALL of the load turn — TWO gateway requests — to RECORD the served
    ``prompt_tokens``.

    Round-1 MINOR-2: the turn's size was recorded as a character count plus a sentence saying it
    was an estimate, while the client already returns the measurement — `LLMClient.last_usage`
    carries ``prompt_tokens`` from the response. So the shape is measured once, BEFORE the pool
    starts, and the record carries a number instead of an inference: "fits the served window" is
    then ``prompt_tokens + max_tokens`` against 65,535 in the artefact rather than arithmetic a
    reader has to redo.

    Round-2 NOTE-A — it is **two gateway requests, not one**, and the record says so.
    `LLMClient.generate` carries D-IMPL-13's defence: an empty answer at
    ``finish_reason == 'length'`` is retried ONCE at ``min(2x, max_retry_tokens)``, and a
    one-token budget under a thinking serve produces exactly that. So the probe issues a call
    and the client issues two requests; ``prompt_tokens`` is read off the SECOND, which sends
    the same prompt and therefore the same count. The retry is not suppressed: capping it would
    not remove the request, and the cost is one prefill of a turn the pool is about to send 8 of.

    Before the pool, and never from inside it: `last_usage` is ONE attribute on the shared
    client, and eight threads writing it would make whichever value survived meaningless.
    ``max_tokens=1`` because the question is about the PREFILL — the decode is what the soak
    itself measures. The same cache-buster and the same explicit thinking flag ride it, so the
    tokenised prompt is the one the pool will send. A failure is RECORDED, never raised: the
    soak's job is to hold the serve, and a probe that could abort it would be a worse
    instrument than a probe that says it could not read.
    """
    out: dict[str, Any] = {
        "prompt_tokens_served": None,
        "prompt_tokens_error": None,
        "prompt_tokens_probe_exception": None,
    }
    try:
        client.generate(
            messages,
            model=GENERATE_ALIAS,
            max_tokens=1,
            temperature=0.0,
            extra_body=extra_body,
        )
    except Exception as err:  # noqa: BLE001 - a probe that cannot read says so
        out["prompt_tokens_probe_exception"] = f"{type(err).__name__}: {err}"
    usage = getattr(client, "last_usage", None)
    if isinstance(usage, dict):
        out["prompt_tokens_served"] = usage.get("prompt_tokens")
        out["probe_usage"] = dict(usage)
    if out["prompt_tokens_served"] is None:
        # Only a probe that came back with NO reading is a failed probe. An ``LLMEmptyAnswer``
        # is the EXPECTED outcome here and not a plane fault: D-IMPL-13's defence raises on
        # empty content at ``finish_reason == 'length'``, and a one-token budget under a
        # thinking serve produces exactly that — after the response, and therefore after
        # ``last_usage`` carries the prefill count the probe exists to read. Recording it as an
        # error would put a red line in every healthy run log.
        out["prompt_tokens_error"] = out["prompt_tokens_probe_exception"] or "no usage returned"
    out["prompt_tokens_probe"] = (
        "one cache-busted max_tokens=1 CALL of THIS turn — TWO gateway requests, because "
        "D-IMPL-13 retries an empty 'length' answer once and a 1-token budget under a thinking "
        "serve always produces one; prompt_tokens is read off the second, same prompt, same "
        "count — issued before the pool started (LLMClient.last_usage is a single shared "
        "attribute, never read it from the threads)"
    )
    out["prompt_tokens_gateway_requests"] = 2
    served = out["prompt_tokens_served"]
    if isinstance(served, int):
        out["window_fit"] = f"{served} + {max_tokens} = {served + max_tokens} of the served window"
    return out


def _load_turn_target_chars(cfg: Any) -> int:
    """The user turn's target size in CHARACTERS — see `_LOAD_TURN_BASIS`."""
    from km.retrieval.composer import _CONTEXT_CHARS_PER_TOKEN, context_budget_tokens

    composer_cfg = (getattr(cfg, "toml", cfg) or {}).get("composer", {})
    cpt = float(composer_cfg.get("context_chars_per_token", _CONTEXT_CHARS_PER_TOKEN))
    return max(1, int(context_budget_tokens(cfg) * cpt))


def run_soak(
    paths: RunPaths,
    *,
    client: Any,
    cfg: Any,
    minutes: float,
    extract_width: int = 16,
    ocr_width: int = 8,
    aliases: list[str] | None = None,
    ocr_alias: str = "km-ocr",
    dispatch_url: str | None = None,
    scope_pack: Path = scope_probe.SCOPE_PACK,
    ocr_packs: tuple[Path, ...] = ocr_arm.PACKS,
    limit: int | None = None,
    audit_engine: Any = None,
    mirror_timeout_s: float = MIRROR_WAIT_S,
    mirror_poll_s: float = MIRROR_POLL_S,
    max_requests: int | None = None,
    dry_run: bool = False,
) -> dict:
    """Hold the serve under load for ``minutes`` and return the soak body (UNWRITTEN).

    Writing is the caller's, exactly as `scope_probe.run_scope` leaves it: a body on disk under
    the final name before its counters are complete is a file a reader can misread.

    ``limit`` caps BOTH packs (per pack, as `ocr_arm.load_pack`'s does) — it shortens the cycle,
    never the duration, which is what a dry run needs.

    **Two durations, because they are two different facts.** ``minutes_under_load`` is the
    span in which every thread was still STARTING requests (the deadline, or the Ctrl-C, minus
    the start) — that is "the serve was held at width for N minutes", and it is the number
    `soak_refusal` gates on. ``minutes`` is wall clock to the last in-flight finish and
    OVERSHOOTS it: the deadline stops new requests from starting and the ones already issued
    are let finish, because killing a request mid-decode wastes model time and leaves the
    dispatcher holding a ticket. That tail (``drain_tail_minutes``) is NOT a safety margin —
    it grows with exactly the degradation the soak detects (a 2-minute dry run measured 4.75
    minutes on 2026-09-05 while an engine was dying, bounded only by the 1900 s read timeout ×
    retries), so gating on wall clock would let ``--minutes 100`` against a sick serve clear a
    120-minute bar. Both are recorded; only the held span is gated. An operator scheduling the
    1b window's two 120-minute soaks should still budget for the overrun.

    **The audit read waits for the dispatcher's mirror.** After the drain the soak blocks (up
    to `MIRROR_WAIT_S`) for a ``dispatch.snapshot`` row above the drain mark — see
    `wait_for_mirror` — before reading ``end_id``. Unconfirmed ⇒ ``dispatch_engine_down_count``
    is ``null``, which the refusal treats as unread, not as zero.
    """
    from km.ingest.ocr import load_ocr_prompt

    aliases = dedupe_aliases(list(aliases or []))
    all_aliases = dedupe_aliases([*aliases, ocr_alias])
    items, _labels = scope_probe.load_pack(scope_pack)
    if limit:
        items = sorted(items, key=lambda i: str(i.get("item_id")))[:limit]
    batches = scope_probe.build_batches(items, size=scope_probe.BATCH_SIZE, seed=0)
    pages: list[ocr_arm.SilverPage] = []
    for pack in ocr_packs:
        loaded, _skipped = ocr_arm.load_pack(Path(pack), limit=limit)
        pages.extend(loaded)
    pages = [p for p in pages if p.image_path.exists()]
    if not batches:
        raise ValueError(f"the scope pack {scope_pack} yielded no batches to soak with")
    if not pages and ocr_width > 0:
        raise ValueError(
            f"no OCR page image under {[str(p) for p in ocr_packs]} exists on disk — the "
            "renders live outside the repo and a soak with no OCR load is not the soak"
        )

    prompt = load_ocr_prompt(getattr(cfg, "toml", cfg))
    snap_before = dispatch_snapshot(dispatch_url)
    identity_before = engine_identity_block(snap_before, cfg, all_aliases)
    # Round-3 F1: the attested engine count is read off the DISPATCHER's served extract set,
    # never off the length of --aliases (an operator input that a comma can double).
    attested = attested_extract_aliases(snap_before, aliases)
    start_id = audit_max_id(audit_engine) if audit_engine is not None else None

    next_batch = _cycler(batches)
    next_page = _cycler(pages) if pages else None
    stop = threading.Event()
    counters = _Counters(stop=stop, max_requests=max_requests)
    started_utc = utc_now()
    started_at = time.monotonic()
    deadline = started_at + float(minutes) * 60.0
    load_ended_at = deadline  # overwritten on Ctrl-C: the load stopped when the operator did

    def _one_extract() -> None:
        batch = next_batch()
        chunks = [
            make_chunk(str(i["item_id"]), str(i.get("text") or ""), str(i.get("language") or "en"))
            for i in batch
        ]
        exc: BaseException | None = None
        try:
            extract_batch(client, cfg, chunks)
        except Exception as err:  # noqa: BLE001 - an error is a COUNT, never the end of a soak
            exc = err
        counters.record("extract", exc)

    def _one_ocr() -> None:
        assert next_page is not None
        page = next_page()
        exc: BaseException | None = None
        escalated = False
        try:
            row = ocr_arm.transcribe(client, cfg, page.image_path, prompt, alias=ocr_alias)
            escalated = bool(row.get("escalated"))
        except Exception as err:  # noqa: BLE001
            exc = err
        counters.record("ocr", exc, escalated=escalated)

    exit_reason = "completed"
    threads: list[threading.Thread] = []
    exits: list[tuple[str, float, BaseException | None]] = []
    exits_lock = threading.Lock()

    def _on_exit(name: str, at: float, exc: BaseException | None) -> None:
        with exits_lock:
            exits.append((name, at, exc))

    try:
        threads += _run_pool(
            max(0, int(extract_width)),
            deadline,
            stop,
            _one_extract,
            label="soak-extract",
            on_exit=_on_exit,
        )
        if next_page is not None:
            threads += _run_pool(
                max(0, int(ocr_width)),
                deadline,
                stop,
                _one_ocr,
                label="soak-ocr",
                on_exit=_on_exit,
            )
        while any(t.is_alive() for t in threads):
            for thread in threads:
                thread.join(timeout=1.0)
    except KeyboardInterrupt:  # pragma: no cover - operator's Ctrl-C, exercised live
        exit_reason = "interrupted"
        load_ended_at = time.monotonic()
        stop.set()
        for thread in threads:
            thread.join(timeout=120.0)
    if exit_reason == "completed" and counters.capped_at is not None:
        # ``--dry-run``: the CAP stopped the pools starting requests, so it is the end of the
        # HELD span and the reason is named rather than rendered as "completed".
        exit_reason = "dry-run-cap"
        load_ended_at = min(load_ended_at, counters.capped_at)

    threads_alive = sum(1 for t in threads if t.is_alive())
    ended_utc = utc_now()
    measured_minutes = (time.monotonic() - started_at) / 60.0
    held_minutes = max(0.0, (min(load_ended_at, time.monotonic()) - started_at) / 60.0)
    with exits_lock:
        recorded_exits = list(exits)
    early = [e for e in recorded_exits if e[1] < load_ended_at - THREAD_EXIT_EPSILON_S]
    snap_after = dispatch_snapshot(dispatch_url)
    identity_after = engine_identity_block(snap_after, cfg, all_aliases)
    mirror: dict = {"confirmed": None, "waited_s": None, "error": None}
    end_id: int | None = None
    down_count: int | None = None
    down_events: list[dict] = []
    if audit_engine is not None:
        # The ORDER is the mechanism (review round 1 F1): the mirror receipt is waited for
        # BEFORE `end_id` is read, or an alert queued in the last seconds of the load lands
        # above the bracket and the soak records 0 with an engine down.
        drain_id = audit_max_id(audit_engine)
        mirror = wait_for_mirror(
            audit_engine, drain_id, timeout_s=mirror_timeout_s, poll_s=mirror_poll_s
        )
        end_id = audit_max_id(audit_engine)
        if mirror["confirmed"]:
            down_events = audit_down_events(audit_engine, start_id, end_id)
            down_count = len(down_events)
    journal = journal_down_count(started_utc, utc_now())

    return {
        "tier": "soak",
        "plane": PLANE_INGESTION,
        "window": paths.window,
        "arm": paths.arm,
        "run_root": str(paths.root),
        "dry_run": bool(dry_run),
        "max_requests": None if max_requests is None else int(max_requests),
        "started_utc": started_utc,
        "ended_utc": ended_utc,
        "minutes": round(measured_minutes, 4),
        "minutes_under_load": round(held_minutes, 4),
        "drain_tail_minutes": round(max(0.0, measured_minutes - held_minutes), 4),
        "minutes_requested": float(minutes),
        "extract_width": int(extract_width),
        "ocr_width": int(ocr_width) if pages else 0,
        "requests": counters.snapshot(),
        "engine_identity_before": identity_before,
        "engine_identity_after": identity_after,
        "attested_extract_engines": len(attested),
        "attested_extract_aliases": list(attested),
        "engine_caps": {
            alias: ((snap_before.get("engines") or {}).get(alias) or {}).get("cap")
            for alias in all_aliases
        },
        "dispatch_engine_down_count": down_count,
        "dispatch_engine_down_events": down_events,
        "audit_mirror_confirmed": mirror["confirmed"],
        "audit_mirror_wait_s": mirror["waited_s"],
        "audit_mirror_error": mirror["error"],
        "dispatch_engine_down_journal_lines": journal["count"],
        "dispatch_engine_down_journal_reason": journal["reason"],
        "audit_log_id_range": {"start_id": start_id, "end_id": end_id},
        "aliases": list(aliases),
        "ocr_alias": ocr_alias,
        "packs": pack_shas(Path(scope_pack), tuple(Path(p) for p in ocr_packs)),
        "scope_items": len(items),
        "scope_batches": len(batches),
        "ocr_pages": len(pages),
        "limit": limit,
        "exit_reason": exit_reason,
        "threads_alive_at_exit": threads_alive,
        "load_threads": len(threads),
        "threads_ended_before_deadline": len(early),
        "thread_deaths": [
            {
                "thread": name,
                "seconds_before_deadline": round(load_ended_at - at, 3),
                "exception": None if exc is None else f"{type(exc).__name__}: {exc}",
            }
            for name, at, exc in early
        ][:20],
    }


# ----------------------------------------------------------------------------- the CLI


def _generation_cli(
    args: argparse.Namespace, paths: RunPaths, load: WindowLoad, out_path: Path
) -> int:
    """``soak --window w2-retrieval`` — the generation plane. See `run_generation_soak`."""
    from km.common.config import driver_dsn, load_config
    from km.common.db import make_engine
    from km.common.llm import LLMClient

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    cfg = load_config()
    client = LLMClient(cfg)
    client.require_ready()
    aliases = dedupe_aliases(
        [a.strip() for a in str(args.aliases).split(",") if a.strip()]
        if args.aliases
        else list(W2_ATTESTED_ALIASES)
    )
    dispatch_url = args.dispatch_url or client.dispatch_url

    # BEFORE any request, exactly as the ingestion path does: a soak against a serve that is
    # already down measures nothing, and finding that out at the end is time nobody gets back.
    snap = dispatch_snapshot(dispatch_url)
    down = unserved_aliases(snap, aliases)
    if down:
        _die(
            3,
            f"the dispatcher does not report {down} as serving (aliases={aliases}) — a soak "
            "over a down engine is not a soak",
        )
    width = int(args.generate_width if args.generate_width is not None else load.generate_width)
    max_requests = DRY_RUN_MAX_REQUESTS if args.dry_run else None
    body = run_generation_soak(
        paths,
        client=client,
        cfg=cfg,
        minutes=float(args.minutes),
        generate_width=width,
        aliases=aliases,
        dispatch_url=dispatch_url,
        limit=args.limit,
        audit_engine=make_engine(cfg),
        max_requests=max_requests,
        dry_run=bool(args.dry_run),
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(out_path, body)
    req = body["requests"]
    shape = body["request_shape"]
    print(
        f"SOAK {paths.window}/{paths.arm} ({PLANE_GENERATION}"
        f"{', DRY RUN' if args.dry_run else ''}): {body['minutes']:.2f} min "
        f"(requested {body['minutes_requested']}) generate={req['generate']} "
        f"errors={req['errors']} engine_down={body['dispatch_engine_down_count']} "
        f"journal={body['dispatch_engine_down_journal_lines']} -> {out_path}"
    )
    print(f"  by_status: {json.dumps(req['by_status'], sort_keys=True)}")
    print(f"  audit id range: {body['audit_log_id_range']}")
    print(
        f"  request shape: alias={shape['alias']} prompt_chars={shape['prompt_chars']} "
        f"prompt_tokens_served={shape['prompt_tokens_served']} "
        f"max_tokens={shape['max_tokens']} enable_thinking={shape['enable_thinking']} "
        f"streaming={shape['streaming']} ({shape['cache_posture']})"
    )
    if shape.get("window_fit"):
        print(f"  window fit: {shape['window_fit']}")
    if shape.get("prompt_tokens_error"):
        print(f"  prompt-token probe FAILED (recorded, not raised): {shape['prompt_tokens_error']}")
    elif shape.get("prompt_tokens_probe_exception"):
        print(
            f"  prompt-token probe read {shape['prompt_tokens_served']} and then raised "
            f"{shape['prompt_tokens_probe_exception']} — EXPECTED at max_tokens=1 under a "
            "thinking serve (D-IMPL-13's empty-'length' defence), not a plane fault"
        )
    print(f"  prompt size basis: {shape['target_chars_basis']}")
    print(f"  identity basis: {body['identity_basis']}")
    print(
        f"  held under load: {body['minutes_under_load']:.2f} min "
        f"(drain tail {body['drain_tail_minutes']:.2f} min); "
        f"audit mirror confirmed: {body['audit_mirror_confirmed']} "
        f"after {body['audit_mirror_wait_s']}s; exit_reason={body['exit_reason']}"
    )
    print(
        f"  width held: generate={body['generate_width']} over "
        f"{body['attested_engines']} attested serving alias(es) {body['attested_aliases']} "
        f"(caps {json.dumps(body['engine_caps'], sort_keys=True)}); "
        f"in-flight concurrency {body['generate_width']} via km-dispatch /acquire (OI-390); "
        f"threads dead before the deadline: {body['threads_ended_before_deadline']}"
    )
    if args.dry_run:
        print(
            f"  DRY RUN: capped at {DRY_RUN_MAX_REQUESTS} request(s) and written to "
            f"{DRY_RUN_REL}. It is NOT a soak: no verdict is rendered, {SOAK_REL} is untouched, "
            "and arm-register reads neither"
        )
        return 0
    required = float(args.required_minutes if args.required_minutes is not None else args.minutes)
    verdict = soak_refusal(body, required, load=load)
    floor = required_generate_requests(load, required)
    shape_line = (
        f"{required:.2f} min at generate={load.generate_width} over "
        f"{load.attested_engines} serving alias(es), >= {floor} request(s) "
        f"(applied_load_floor={load.applied_load_floor:g}/min/width, {load.source})"
    )
    if verdict:
        print(f"  WOULD REFUSE at arm-register (exit 7, against {shape_line}):")
        print(f"    {verdict}")
        return 1
    print(f"  arm-register precondition: PASS against the PRE-REGISTERED {shape_line}")
    return 0


def cli(args: argparse.Namespace) -> int:
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)

    refusal = window_refusal(args.window)
    if refusal:
        _die(2, refusal)

    # `[OPEN-2]`: WHICH plane this window's soak loads, and at what widths, is resolved here —
    # before a single request — so an unruled window refuses in the first second rather than
    # after two hours of traffic nobody pre-registered.
    try:
        load = window_load(args.window)
    except LoadUnruled as err:
        _die(2, str(err))
        raise  # pragma: no cover - `_die` raises; this keeps the type checker honest

    out_path = paths.arm_dir / (DRY_RUN_REL if args.dry_run else SOAK_REL)
    if out_path.exists() and not args.force:
        _die(6, f"{out_path} already exists — pass --force to overwrite a soak record")

    if load.plane == PLANE_GENERATION:
        return _generation_cli(args, paths, load, out_path)

    from km.common.config import driver_dsn, load_config
    from km.common.db import make_engine
    from km.common.llm import LLMClient

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    cfg = load_config()
    client = LLMClient(cfg)
    client.require_ready()
    raw_aliases = [
        a.strip() for a in str(args.aliases or _ingestion_aliases_default()).split(",") if a.strip()
    ]
    dispatch_url = args.dispatch_url or client.dispatch_url

    # BEFORE any request: a soak against a serve that is already down measures nothing, and
    # finding that out after two hours is two hours the sitting cannot get back.
    snap = dispatch_snapshot(dispatch_url)
    down = unserved_aliases(snap, [*raw_aliases, args.ocr_alias])
    if down:
        _die(
            3,
            f"the dispatcher does not report {down} as serving (aliases={raw_aliases}, "
            f"ocr={args.ocr_alias}) — a soak over a down engine is not a soak",
        )

    bad_aliases = alias_refusal(snap, raw_aliases)
    if bad_aliases:
        _die(3, bad_aliases)
    aliases = dedupe_aliases(raw_aliases)

    missing = unattested_extract_aliases(snap, aliases)
    if missing:
        _die(
            3,
            f"the dispatcher is serving extract engine(s) {missing} that --aliases does not "
            f"name (aliases={aliases}) — the dispatcher free-places the load across every "
            "served extract engine, so a narrower --aliases would attest a narrower engine "
            "set than the load hit",
        )

    # `[OPEN-2]` part (i): the flags' DEFAULTS are this window's pre-registered widths, read
    # from `WINDOW_LOAD` rather than written as literals here (`register` below), so the two
    # PINNED windows keep exactly the numbers they have always had and a window whose load
    # differs cannot silently inherit them. A flag the operator DID pass still wins — and the
    # verdict line then judges it against the pre-registration, which is the point of the door.
    extract_width = int(args.extract_width)
    ocr_width = int(args.ocr_width)
    print(
        f"  load pre-registration: {load.plane} {load.extract_width}/{load.ocr_width} over "
        f"{load.extract_engines} engine(s) ({load.source}); "
        f"this run holds extract={extract_width} ocr={ocr_width}"
    )
    body = run_soak(
        paths,
        client=client,
        cfg=cfg,
        minutes=float(args.minutes),
        extract_width=extract_width,
        ocr_width=ocr_width,
        aliases=aliases,
        ocr_alias=args.ocr_alias,
        dispatch_url=dispatch_url,
        limit=args.limit,
        audit_engine=make_engine(cfg),
        max_requests=DRY_RUN_MAX_REQUESTS if args.dry_run else None,
        dry_run=bool(args.dry_run),
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(out_path, body)
    req = body["requests"]
    print(
        f"SOAK {paths.window}/{paths.arm}: {body['minutes']:.2f} min "
        f"(requested {body['minutes_requested']}) extract={req['extract']} ocr={req['ocr']} "
        f"errors={req['errors']} engine_down={body['dispatch_engine_down_count']} "
        f"journal={body['dispatch_engine_down_journal_lines']} -> {out_path}"
    )
    print(f"  by_status: {json.dumps(req['by_status'], sort_keys=True)}")
    print(f"  audit id range: {body['audit_log_id_range']}")
    if args.dry_run:
        print(
            f"  DRY RUN: capped at {DRY_RUN_MAX_REQUESTS} request(s) and written to "
            f"{DRY_RUN_REL}. It is NOT a soak: no verdict is rendered, {SOAK_REL} is untouched, "
            "and arm-register reads neither"
        )
        return 0
    required = float(args.required_minutes if args.required_minutes is not None else args.minutes)
    req_extract = int(
        args.required_extract_width if args.required_extract_width is not None else extract_width
    )
    req_ocr = int(args.required_ocr_width if args.required_ocr_width is not None else ocr_width)
    # Round-3 F1: the DEFAULT requirement is the serve the dispatcher reported, not the flag.
    req_engines = int(
        args.required_extract_engines
        if args.required_extract_engines is not None
        else len(attested_extract_aliases(snap, aliases))
    )
    print(
        f"  held under load: {body['minutes_under_load']:.2f} min "
        f"(drain tail {body['drain_tail_minutes']:.2f} min); "
        f"audit mirror confirmed: {body['audit_mirror_confirmed']} "
        f"after {body['audit_mirror_wait_s']}s"
    )
    print(
        f"  width held: extract={body['extract_width']} ocr={body['ocr_width']} over "
        f"{body['attested_extract_engines']} attested extract engine(s) "
        f"{body['attested_extract_aliases']} "
        f"(caps {json.dumps(body['engine_caps'], sort_keys=True)}); "
        f"threads dead before the deadline: {body['threads_ended_before_deadline']}"
    )
    verdict = soak_refusal(
        body,
        required,
        extract_width_required=req_extract,
        ocr_width_required=req_ocr,
        extract_engines_required=req_engines,
    )
    source = "--required-minutes" if args.required_minutes is not None else "the REQUESTED"
    shape = (
        f"{required:.2f} min at extract={req_extract}/ocr={req_ocr} over {req_engines} engine(s)"
    )
    if verdict:
        print(f"  WOULD REFUSE at arm-register (exit 7, against {source} {shape}):")
        print(f"    {verdict}")
        return 1
    print(
        f"  arm-register precondition: PASS against {source} {shape} — arm-register compares "
        f"against the PRE-REGISTERED duration and the PRE-REGISTERED concurrency "
        f"({REQUIRED_EXTRACT_WIDTH}-wide extract + {REQUIRED_OCR_WIDTH}-wide OCR over "
        f"{REQUIRED_EXTRACT_ENGINES} engines, `soak_refusal`'s defaults), which this run does "
        "not know; a dry run passing here proves nothing about the 1b bar"
    )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "soak", help="serving soak (OI-289): hold the serve under load, write soak.json"
    )
    p.add_argument("--run-root", required=True, help="the …/e6 run directory")
    p.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    p.add_argument("--arm", required=True)
    p.add_argument(
        "--minutes",
        type=float,
        required=True,
        help=(
            "how long the pools keep STARTING requests (1b: 120). The wall clock recorded in "
            "soak.json overshoots it by the drain tail; the gated duration is the held span"
        ),
    )
    # `[OPEN-2]` part (i): the DEFAULTS are the ingestion windows' pre-registration read out of
    # `WINDOW_LOAD`, not literals — the two PINNED windows therefore keep 16 and 8 by reference,
    # and lowering either is one edit in one place (and an owner waiver in PREREG-e6-1b).
    p.add_argument(
        "--extract-width",
        type=int,
        default=_W1_LOAD.extract_width,
        help="concurrent extract requests (ingestion windows only)",
    )
    p.add_argument(
        "--ocr-width",
        type=int,
        default=_W1_LOAD.ocr_width,
        help="concurrent OCR page requests (ingestion windows only)",
    )
    p.add_argument(
        "--generate-width",
        type=int,
        default=None,
        help=(
            "concurrent composer-shaped requests on a GENERATION window (default: the window's "
            "pre-registered [soak].generate_width — owner act 13; a w2 soak refuses until it "
            "is ruled)"
        ),
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            f"walk the code path on the live plane: at most {DRY_RUN_MAX_REQUESTS} request(s) "
            f"in total, written to {DRY_RUN_REL} and NEVER to {SOAK_REL}, with no verdict "
            "rendered. It is not a soak and arm-register reads neither file"
        ),
    )
    p.add_argument("--dispatch-url", default=None)
    p.add_argument(
        "--aliases",
        default=None,
        help=(
            "the ATTESTED engines (identity + /version recorded). It does NOT steer the load — "
            "the dispatcher free-places — so on an INGESTION window it must name every extract "
            "engine the dispatcher is serving, or the soak refuses (exit 3); a repeated name, "
            "or a name the dispatcher does not report as an extract engine, refuses too "
            "(exit 3), and the count written to soak.json is derived from the dispatcher's "
            "served set. Defaults per plane: `[extraction].endpoints` (km.toml) on an "
            f"ingestion window — OI-434, it was the literal km-extract-1,km-extract-2 — and "
            f"{','.join(W2_ATTESTED_ALIASES)} on a generation one"
        ),
    )
    p.add_argument("--ocr-alias", default="km-ocr")
    p.add_argument(
        "--limit", type=int, default=None, help="first N items/pages PER PACK (dry runs)"
    )
    p.add_argument(
        "--required-minutes",
        type=float,
        default=None,
        help="the PRE-REGISTERED duration the verdict line judges against (default: --minutes)",
    )
    p.add_argument(
        "--required-extract-width",
        type=int,
        default=None,
        help=(
            "the PRE-REGISTERED extract concurrency the verdict line judges against "
            f"(default: --extract-width; arm-register's own default is {REQUIRED_EXTRACT_WIDTH})"
        ),
    )
    p.add_argument(
        "--required-ocr-width",
        type=int,
        default=None,
        help=(
            "the PRE-REGISTERED OCR concurrency the verdict line judges against "
            f"(default: --ocr-width; arm-register's own default is {REQUIRED_OCR_WIDTH})"
        ),
    )
    p.add_argument(
        "--required-extract-engines",
        type=int,
        default=None,
        help=(
            "how many ATTESTED extract engines the verdict line requires (default: the number "
            "the DISPATCHER reports serving among --aliases; arm-register's own default is "
            f"{REQUIRED_EXTRACT_ENGINES}, the "
            "production serve — a one-engine soak needs an owner waiver in PREREG-e6-1b)"
        ),
    )
    p.add_argument("--force", action="store_true", help="overwrite an existing soak.json")
    p.set_defaults(func=cli)
