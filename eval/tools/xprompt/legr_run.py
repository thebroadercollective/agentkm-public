"""Leg R's DRIVER, PLAN and CANARY CHECK (TASKPLAN-XB2 r2 XB2-B; contract 3.2, 3.5; card sections 4.1, 4.2; K0 2).

RUN. The frozen documents (``legr_dataset.load``: the door) go WHOLE through production's prepare half
(``km.claims.extract.prepare_extract``: the deployed km.toml's mode, three passes, the relation step, the support
judge as deployed) in three runs: T1 and T2 (arm T: today's prompt, ``prompt_variant`` the base "r5a" by name since
ADOPT-XP2A D1) and X (arm X: the arm
file's variant). Units are (document, run). ORDER (``legr_order`` of the frozen draw block, recomputed and compared
by the door): the CANARY BLOCK first (the first document of each language; its runs T1, X, T2 one after another, the
documents side by side), then RS1-RS6 (:func:`canary_reading`; RS6 = ``sidefile derive`` on the canary block's raw
output, :func:`rs6_derive`; a STOP ends the leg, rc 3), then the MAIN BLOCK in
THREE SWEEPS, one ``km.common.bounded_run`` a sweep (a flat queue would let sweeps overlap), so one document's T1 and
T2 are never in flight together; the engine identity is read at every block / sweep boundary (PLANE.24).

WIDTH (section 7; OI-390, PLANE.13): ``cap`` = the SUM of the stated ``max_num_seqs`` of the routed aliases in the serve
arrangement (``xc2.run.width_from_arrangement``; an unstated alias refuses); every request passes ONE hard gate of size
``cap`` (``xc2.run.ConcurrencyGate``) and the dispatcher's own admission (PLANE.06); documents in flight
``k_docs = ceil(cap / p25)`` with p25 the 25th percentile (nearest rank) of the manifest's batches a document, at least
1, fixed for the leg. k, k_docs, their source and the peak in-flight requests are in leg.json and every run.json.

OUTPUT (LANE.09): ``<out>/local-only/R/<leg id>/`` = the LEG directory (leg.json, the gateway ledger of the process,
tracebacks by document LABEL); ``<out>/local-only/R-T1/<leg id>-T1/``, ``R-X/<leg id>-X/``, ``R-T2/<leg id>-T2/`` =
the three RUN directories (contract 3.2), each with run.json and ``<run id>.side.jsonl`` / ``.raw.jsonl`` /
``.calls.jsonl`` written through ``xprompt.sidefile`` (``side_row``, ``split_calls``; ``derive`` runs offline). Each run
has its OWN client whose gateway-ledger purpose names the run (``eval.legr.t1`` / ``eval.legr.x`` / ``eval.legr.t2``):
the process ledger is SPLIT by purpose into each run directory's ``gateway-ledger/`` after the leg (a chat row of no
run's purpose voids), so M10 reads a run's own ledger (EVAL.20).

OUTCOMES (card 4.2): a document that raises in a run (production's own exception, an empty answer included) is kept
as a side row with ``error`` / ``cut`` and counted per run with its exception CLASS (row 14; dropped from all three
runs by the readers; an X-only raise is listed for N10); in the canary block any raise is RS1. A run is VOID (rc 3,
NO READING, row 15 / 16) on: a call carrying the other arm's prompt or schema name or not the arm's own (RS4; the arm
door, ``xprompt.arms.Arms.d3_problems``), a failed call other than an empty answer, a RECOVERED 400 or a call lost
in transport that the PREREG r4 redo covers (``xc2.run.failed_call_problems`` on the rest; :func:`_one`), a call or ledger row placed outside the routed aliases or with its engine
unread (``placement_problems``, ``ledger_problems``), a final non-ok ledger row other than a RECOVERED 400
(``ledger_problems`` on the rest), a stored claim stamp other than the deployed one, a database connection attempt
(``install_no_db_guard``), an engine identity moved or unread at a boundary (rc 3; controller, D-row of the XB2-B
fold). Fewer than ``legr_size`` complete documents in a language: NO READING (N3), rc 3.

THE CALL DOORS (card 4.2 row 25; rules ``call_ceiling``). Before any call: :func:`leg_door` (this leg's worst case at
the manifest's chunks + ``--spent`` <= ``approved_calls``, rc 2; ``--spent`` is required live) and
:func:`option_b_door` (the three-run mode only). During the leg: :class:`CallBudget` through :class:`BudgetGate`
counts final chat-route ledger rows (the unit of ``xb2_launch.sh spent``) from ``--spent``, a call counted when SENT
(D-1391): no call starts when rows + in flight + 1 would pass the ceiling (``CallCeilingReached``, nothing sent), no
new unit starts, in-flight calls finish (the only overshoot: CI-10's empty-length second request, printed); a unit with a
refused call is CEILING-CUT: incomplete, never a raise (out of RS1 / N10 / the run files' side and raw, kept under
``<leg>/ceiling-cut/``), and the size rule decides the verdict; the count prints (OWN.01).

THE RECOVERED-400 TEST (card 4.2 row 15, the controller's ruling (b): void only a 400 production does NOT recover).
Production answers a context-overflow 400 by re-sending the work (a multi-chunk request is BISECTED, a singleton is
retried once at a smaller budget: ``extract._generate_unit``); any other 400 raises. A failed call is a RECOVERED 400
when BOTH halves hold: (1) the call (:func:`recovered_400_candidates`, on the calls in completion order) failed with the
client's HTTP-status error, is of the claims or relation-step class, and EVERY chunk of its request is answered by a
LATER call of the same class and pass (claims: the same phase of the unit label; the relation step: any of its calls)
that ended with finish ``stop`` and no guard stop; (2) the gateway ledger (:func:`reconcile_400`) holds a FINAL row of
status 400 of the same run (purpose) and unit label for it, one row to one call. A candidate the ledger does not back,
and a final 400 row no candidate backs, void.

DOOR PARITY TABLE (every door of ``xc2.run._execute``):
  KM_TOML other than the deployed km.toml ........ re-stated (inline in _execute): refuses rc 2
  clean tool tree (non-dry) ...................... imported: xc2.run.tree_state; refuses rc 2
  run directory never overwritten ................ re-stated: a new leg id; an existing directory refuses
  D2 derived km.toml diff ........................ not applicable: Leg R runs the DEPLOYED endpoint with the deployed
                                                   km.toml (KM_TOML, as S0 did); only the claim capture is turned off
                                                   in the config object (passrecall.capture._capture_off)
  D3 config half ................................. imported: xprompt.arms.Arms.check under the deployed km.toml (the
                                                   arm file's renders and schemas) + the unit mode on, else rc 2
  D3 per call .................................... imported: Arms.d3_problems (system sha AND schema name) -> VOID
  D3 stored claim stamp .......................... re-stated (inline): xc2.run.extraction_profile's claim_stamp
  ADMISSION / env ................................ imported: xc2.run.env_problems (KM_DISPATCH_URL required live)
  IDENTITY ....................................... imported: km.common.serving.engine_serve_identity (xc2's _identity)
                                                   and xc2.run.identity_moved, at every boundary (PLANE.24)
  WINDOW (max_model_len >= context window) ....... re-stated (inline in _execute): refuses rc 2
  an exception out of prepare_extract ............ DIFFERS by card 4.2 row 14: xc2.run VOIDs it ("a plane error");
                                                   Leg R COUNTS it: the side row keeps error {class} (cut {class} for
                                                   LLMEmptyAnswer), the traceback goes to <leg>/tracebacks/<label>-
                                                   <run>.txt, run.json "raised" and leg.json raised_by_document name
                                                   the class (x_only_raises_N10 when X alone); rc 0 unless the canary
                                                   block (RS1: rc 3) or the size rule (N3: rc 3) says otherwise. The
                                                   calls it made keep their calls.jsonl rows (a raised call: ok false,
                                                   error class) and their ledger rows; a failed call or a final non-ok
                                                   ledger row inside it still VOIDs by the failed-call / ledger doors
                                                   (a transport error included); a CallCeilingReached is no raise
  call ceiling ................................... not in xc2.run: leg_door (rc 2) + the runtime door (above)
  a call lost in transport (PREREG r4) ........... DIFFERS by R11.2 (card 4.2 row 15): xc2.run voids every failed
                                                   call and Leg S keeps that; Leg R's driver re-runs the (document,
                                                   run) unit when its call ended, after production's own attempts,
                                                   in the CLOSED class (gateway 408; httpx RemoteProtocolError,
                                                   ReadError, WriteError, ConnectError, CloseError), at most
                                                   legr_redo.per_unit_max a unit and per_leg_max a leg, the
                                                   discarded attempt set apart (side, raw, call and ledger rows);
                                                   its final transport ledger row backed one to one by a redo record
                                                   (match_transport); anything else voids as before
  option_b ....................................... re-used: margins.option_b_door (rc 2)
  derive on the canary output (RS6) .............. not in xc2.run: sidefile.load_run + derive_rows (rc 3)
  width .......................................... imported: xc2.run.width_from_arrangement + ConcurrencyGate
  fan-out ........................................ imported: km.common.bounded_run (one call a sweep)
  cache bypass + call record ..................... imported: xc2.run.RecordingLLM(capture=True) (EVAL.18)
  failed calls / placement / ledger .............. imported: failed_call_problems, placement_problems,
                                                   ledger_problems; a RECOVERED 400 (above) is taken out of the first
                                                   and the last and backed call by ledger row (card 4.2 row 15)
  no-DB guard .................................... imported: xc2.run.install_no_db_guard + DB_GUARD
  candidate mode / extractor-only judge arm ...... not applicable: the production path only
  predictions file / export-fmg .................. not applicable: Leg R has no key facts (side files instead)

CANDIDATE RUNS (owner R-146-46; controller D-1516 / D-1517; DESIGN-XC3 1.1, 1.4 B-LEG, 1.5; lane s146-xc3arms).
``--runs`` (default T1,X,T2) launches only the named runs; the call arithmetic, the canary block, the size rule and
the ledger split read the ACTIVE runs, and leg.json / run.json name them (``runs``). xc3 passes ``--runs X``: ONE run a
document (arm X of the arm file; a candidate's arm file ``arms/<variant>-arms.json`` makes X the candidate, as
``xprompt.arms`` says): the canary documents first, then ONE main block of every main document in the sweeps' X
order (one run a document cannot put a document's two T runs in flight together, so the sweeps' reason is gone and
one block keeps the engine full), at the same width (the serve arrangement's stated cap and k_docs, unchanged), into
the same layout (``R-X/<leg id>-X/``: side rows of run / arm X, run.json ``prompt_variant`` the candidate), so every
reader reads it as it reads X. A run subset made LIVE states ``--reference-identity F`` (one or more run.json /
leg.json of the T and X runs it will be read beside, their ``identity_start``): the engine identity read at the start
is compared with each, field by field (PLANE.07, PLANE.24, EVAL.28); any difference, an alias missing or unread,
prints every compared field and REFUSES before any call (rc 2, for the controller to rule); the reading goes into
leg.json ``identity_reference``. ``--ceiling-waived-by R-146-46`` (the owner: no spend cap on local models) keeps the
call count and prints the door, but refuses no call; ``--canary-print-only RS5`` (DESIGN-XC3 1.5, CD-3: no
automatic threshold on a prompt) prints a canary trip whose rules are ALL RS5 (not-stop calls at or over the floor)
and runs the main block; any other rule (RS1 a raise, RS2 json validity, RS3 no payload, RS4 the arm door, RS6
derive) stops the leg as before. Both are recorded in leg.json and every run.json (``ceiling_waived_by``,
``canary_print_only``).

THE PER-UNIT JOURNAL (OI-1172; controller D-1493 / D-1499; DESIGN-XC3 1.4 / CD-2, the small form): each unit's side,
raw and call rows are APPENDED, as the unit is committed, to ``<leg dir>/journal/<run>-{side,raw,calls}.journal.jsonl``
(under local-only; a redo-discarded attempt never is; a ceiling-cut unit gives its call rows only, as at the end), so a
leg that dies keeps every finished unit on disk. RECOVERY ONLY: no reader reads the journal, the run files are written
at the leg's end exactly as before, and the journal stays beside them.

LIMITS: (1) the recovered-400 test reads the call record and the ledger, not the exception body: a 400 is matched to a
call by run and unit label (a call record carries no status); two calls of one unit label in one run share their
matching by count. (2) The stub adapter's call rows carry zero latency (byte-determinism of a fixture; a stub has no
time).
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import re
import secrets
import subprocess
import threading
import time
import traceback
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from xc2.run import ConcurrencyGate, RecordingLLM

from xprompt import legr_dataset as LS
from xprompt import legr_draw as LD

RUN_SCHEMA = "xp-run/1"
LEG_SCHEMA = "xp-legr-leg/1"
RUNS = ("T1", "X", "T2")
LABEL = {"T1": "R-T1", "X": "R-X", "T2": "R-T2"}
ARM_OF = {"T1": "T", "X": "X", "T2": "T"}
#: the gateway-ledger purpose of each run's client (a slug; the ledger is split by it)
PURPOSE = {"T1": "eval.legr.t1", "X": "eval.legr.x", "T2": "eval.legr.t2"}
NOWHERE = Path("/nonexistent/legr-run")
#: the class name of the client's HTTP-status error (a 400 the client does not retry raises it; RecordingLLM records it)
HTTP_ERROR = "HTTPStatusError"
_PHASE = re.compile(r"^extract:p(\d+):")
#: the call-number field of the rules data's call ceiling this driver needs as NUMBERS (contract 3.4: no constant here)
CALL_RATE_KEYS = ("legr_calls_per_chunk_run_max", "legs_calls_max", "l5_calls_max")
#: THE CLOSED TRANSPORT CLASS (PREREG r4, card 4.2 row 15; controller D-1469; DESIGN-LEGR-VOID (c*)): the final
#: outcome of a call, after production's own attempts (src/km/common/llm.py untouched), that returned NO model answer:
#: a gateway HTTP 408 (``httpx.HTTPStatusError`` whose response status is 408), or a connection loss in which no
#: complete response was received (these httpx classes: the NetworkError family and RemoteProtocolError). Read from
#: the exception's CLASS and status code only, never from a body or an answer. A timeout, a 400, any other 4xx / 5xx,
#: an empty answer and every content outcome are NOT in it.
TRANSPORT_408 = "gateway-408"
TRANSPORT_LOSS = "no-response"
NO_RESPONSE_ERRORS = (
    "RemoteProtocolError",
    "ReadError",
    "WriteError",
    "ConnectError",
    "CloseError",
)
#: the rules data's redo limits (PREREG r4 R11.2 (c), (d)): ``legr_redo.per_unit_max`` (redos a unit) and
#: ``legr_redo.per_leg_max`` (redos a leg starts); a transport-class failure past either = VOID
REDO_KEYS = ("per_unit_max", "per_leg_max")
#: the unit attempt a model call belongs to, set by :class:`_AttemptGate` on the calling thread for the call's span
_ATTEMPT = threading.local()
#: DESIGN-XC3 1.5 (CD-3): the canary rules ``--canary-print-only`` may print instead of stop
PRINT_ONLY_RULES = ("RS5",)
#: R11.2 (f): a LONG call ran this long or longer (the leg's gateway ledger, ``latency_ms``); printed per run and arm,
#: delivered and lost; no rule reads it
LONG_CALL_MS = 300_000


class LegRunRefused(Exception):
    """Refused before any model call (exit 2)."""


#: the class a call refused by the RUNTIME call door raises (and RecordingLLM records): never sent, never a plane fault
CEILING_ERROR = "CallCeilingReached"


class CallCeilingReached(RuntimeError):
    """The runtime call door (card 4.2 row 25, rules ``call_ceiling.runtime``): this call would take the test's total
    past the approved calls. Raised BEFORE the call is sent."""


class CallBudget:
    """The runtime call door's count, in the unit of ``xb2_launch.sh spent`` (RV1 M2 / D-1386): FINAL chat-route
    gateway-ledger rows (a retried attempt is not counted; production's empty-length second request is a second final
    row and counts). ``limit`` = ``approved_calls`` less what the test already spent at this serve (L5, Leg S, a voided
    leg: ``--spent``). ``used`` = the final rows of every finished call (at least 1 a call: a call that wrote none, the
    stub's, counts 1) + one for every admitted call not yet finished (each writes at least one final row).
    A call is counted when it is SENT (D-1391): :meth:`take` reserves one row before the call goes out and admits it
    only while ``ledger rows + in flight + 1 <= limit`` (else :class:`CallCeilingReached`, nothing sent); the
    reservation is released only for a call never sent (:meth:`release`). ``reached`` (sticky) stops every new unit.
    So the in-flight cap never passes the ceiling: the only possible overshoot is production's own second request for
    an empty length-ended answer (CI-10) of a call already sent, counted in ``extra_rows`` and printed.
    ``waived_by`` (a ruling id; R-146-46: no spend cap on local models): every count is kept, no call is refused and
    ``reached`` never sets."""

    def __init__(self, approved: int, spent: int, waived_by: str | None = None) -> None:
        self.approved, self.spent = int(approved), int(spent)
        self.waived_by = waived_by
        self.limit = self.approved - self.spent
        self.finished_rows = 0
        self.open = 0
        self.admitted = 0
        self.extra_rows = 0
        self.refused = 0
        self.reached = False
        self._lock = threading.Lock()
        self._local = threading.local()

    @property
    def used(self) -> int:
        return self.finished_rows + self.open

    def take(self) -> None:
        with self._lock:
            if self.waived_by is None and self.used >= self.limit:
                self.refused += 1
                self.reached = True
                raise CallCeilingReached(
                    f"the runtime call door: {self.spent} spent + {self.used} this leg reaches {self.approved} "
                    "approved"
                )
            self.open += 1
            self.admitted += 1
            if self.waived_by is None and self.used >= self.limit:
                self.reached = True
        self._local.rows = 0

    def note_row(self) -> None:
        """One FINAL chat-route ledger row written by the call this thread holds (the ``record_attempt`` wrap)."""
        self._local.rows = int(getattr(self._local, "rows", 0)) + 1

    def release(self) -> None:
        """The reserved call was never sent (the gate failed before it): its reservation is given back."""
        self._local.rows = 0
        with self._lock:
            self.open -= 1
            self.admitted -= 1

    def finish(self) -> None:
        rows = max(1, int(getattr(self._local, "rows", 0)))
        self._local.rows = 0
        with self._lock:
            self.open -= 1
            self.finished_rows += rows
            self.extra_rows += rows - 1
            if self.waived_by is None and self.used >= self.limit:
                self.reached = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "unit": "final chat-route gateway-ledger rows (xb2_launch.sh spent's unit; a call that wrote none counts 1)",
            "approved": self.approved,
            "spent_before": self.spent,
            "limit": self.limit,
            "used": self.used,
            "admitted_calls": self.admitted,
            "refused_calls": self.refused,
            "extra_rows_ci10": self.extra_rows,
            "reached": self.reached,
            "total": self.spent + self.used,
            "overshoot": max(0, self.spent + self.used - self.approved),
        } | ({"waived_by": self.waived_by} if self.waived_by else {})


class BudgetGate(ConcurrencyGate):
    """``xc2.run.ConcurrencyGate`` (the hard in-flight cap every call of ``RecordingLLM`` passes) that first takes one
    call from a :class:`CallBudget`: a refused call raises before it holds a slot or reaches the wire."""

    def __init__(self, n: int, budget: CallBudget) -> None:
        super().__init__(n)
        self.budget = budget

    def __enter__(self) -> ConcurrencyGate:
        self.budget.take()
        try:
            return super().__enter__()
        except BaseException:
            self.budget.release()  # never sent: the reservation is given back
            raise

    def __exit__(self, *exc: Any) -> None:
        try:
            super().__exit__(*exc)
        finally:
            self.budget.finish()


def ledger_fingerprint(
    purpose: Any,
    unit: Any,
    model: Any,
    outcome: Any,
    status: Any,
    attempt: Any,
    final: Any,
    latency_ms: Any,
) -> tuple[Any, ...]:
    """A ledger row's identity as both its writer's arguments and the written row give it (``record_attempt``'s own
    normalisation: status int, attempt int, final bool, latency rounded to 0.01 ms)."""
    return (
        purpose,
        unit,
        model,
        outcome,
        None if status is None else int(status),
        int(attempt),
        bool(final),
        round(float(latency_ms), 2),
    )


def row_fingerprint(r: Mapping[str, Any]) -> tuple[Any, ...]:
    return ledger_fingerprint(
        r.get("purpose"),
        r.get("unit"),
        r.get("model"),
        r.get("outcome"),
        r.get("status"),
        r.get("attempt") or 0,
        r.get("final"),
        r.get("latency_ms") or 0.0,
    )


def counting_ledger(budget: CallBudget, attrib: list[tuple[Any, ...]] | None = None) -> Any:
    """Wrap ``km.common.gateway_ledger.record_attempt`` (every ledger row of ``LLMClient`` goes through it) so each
    final chat-route row is counted against the call that wrote it; returns the restore callable (the caller restores
    in ``finally``)."""
    from km.common import gateway_ledger

    orig = gateway_ledger.record_attempt

    def counted(*args: Any, **kw: Any) -> Any:
        if kw.get("final") and "chat" in str(kw.get("route") or ""):
            budget.note_row()
        key = getattr(_ATTEMPT, "key", None)
        if attrib is not None and key is not None:
            # PREREG r4: which unit attempt wrote this row (a discarded attempt's rows leave the run's ledger share)
            fp = ledger_fingerprint(
                gateway_ledger._purpose.get(),
                gateway_ledger._unit.get(),
                kw.get("model"),
                kw.get("outcome"),
                kw.get("status"),
                kw.get("attempt", 0),
                kw.get("final"),
                kw.get("latency_ms", 0.0),
            )
            kept = orig(*args, **kw)
            if kept:
                attrib.append((fp, key))  # list.append is atomic under the GIL
            return kept
        return orig(*args, **kw)

    gateway_ledger.record_attempt = counted

    def restore() -> None:
        gateway_ledger.record_attempt = orig

    return restore


# ================================================================================================ RS5 sizing
def binom_tail(n: int, p: float, k: int) -> float:
    """P(X >= k), X ~ Bin(n, p): /home/user/km-runs/s146/xb1/tools/bounds_size.py ``tail()`` (sha256 2209022b...),
    the same terms in log space summed from k up (that file runs its tables at import, so it is not imported)."""
    from math import exp, lgamma, log

    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    lp, lq = log(p), log(1 - p)
    base = lgamma(n + 1)
    return sum(
        exp(base - lgamma(j + 1) - lgamma(n - j + 1) + j * lp + (n - j) * lq)
        for j in range(k, n + 1)
    )


def sized_floor(n: int, p0: float, per_test: float) -> int:
    """The smallest m with P(Bin(n, p0) >= m) <= per_test (the tail grows with n, so at a ceiling it is the worst case
    over [1, ceiling])."""
    return next(m for m in range(1, n + 2) if binom_tail(n, p0, m) <= per_test)


def rs5_threshold(
    stops: Mapping[str, Any], chunks: int, calls: int, actual_n: bool = False
) -> dict[str, Any]:
    """RS5's floor for one (language, run) of the canary (card 4.1): at n = ceil(ceiling_calls_per_chunk x chunks)
    when the run's calls are within it; above it (or for Leg S's limited run, ``actual_n``) the same tail at the
    actual n and a NOTE."""
    rs5 = stops["RS5"]
    p0 = float(rs5["p0"])
    per_test = float(rs5["alpha_family"]) / int(rs5["family_tests"])
    ceiling = math.ceil(float(rs5["ceiling_calls_per_chunk"]) * chunks)
    if actual_n or calls > ceiling:
        n, over = max(1, calls), not actual_n
    else:
        n, over = ceiling, False
    return {
        "n": n,
        "ceiling": None if actual_n else ceiling,
        "over_ceiling": over,
        "floor": sized_floor(n, p0, per_test),
        "p0": p0,
        "per_test": per_test,
    }


def not_stop(call: Mapping[str, Any]) -> bool:
    """S0-BOUNDS-r3's event, unchanged: an answered call whose finish is not stop, or that the guard stopped."""
    return call.get("finish_reason") != "stop" or call.get("stop_reason") == "repetition_detected"


# ================================================================================================ the recovered 400
def _pass_key(call: Mapping[str, Any]) -> str | None:
    if call.get("class") == "claims":
        m = _PHASE.match(str(call.get("unit") or ""))
        return f"claims:p{m.group(1)}" if m else None
    if call.get("class") == "relation_step":
        return "relation_step"
    return None


def recovered_400_candidates(calls: Sequence[Mapping[str, Any]]) -> tuple[list[int], list[int]]:
    """(indices of failed calls production's own path RE-SENT AND ANSWERED, indices of every other failed call but an
    empty answer), over ``calls`` in COMPLETION order (``RecordingLLM.calls``; see the module docstring, half 1)."""
    recovered: list[int] = []
    other: list[int] = []
    for i, c in enumerate(calls):
        if c.get("ok") or c.get("error") == "LLMEmptyAnswer":
            continue
        key, chunks = _pass_key(c), set(c.get("chunk_ids") or [])
        if c.get("error") != HTTP_ERROR or key is None or not chunks:
            other.append(i)
            continue
        answered: set[str] = set()
        for d in calls[i + 1 :]:
            if (
                d.get("ok")
                and _pass_key(d) == key
                and d.get("finish_reason") == "stop"
                and d.get("stop_reason") != "repetition_detected"
            ):
                answered |= set(d.get("chunk_ids") or [])
        (recovered if chunks <= answered else other).append(i)
    return recovered, other


def transport_class(exc: BaseException) -> str | None:
    """The closed transport class of a raised call (:data:`TRANSPORT_408` / :data:`TRANSPORT_LOSS`), or None."""
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        resp = getattr(exc, "response", None)
        return TRANSPORT_408 if resp is not None and resp.status_code == 408 else None
    if type(exc).__name__ in NO_RESPONSE_ERRORS and isinstance(exc, httpx.TransportError):
        return TRANSPORT_LOSS
    return None


def transport_row_class(r: Mapping[str, Any]) -> str | None:
    """The closed transport class of a FINAL non-ok chat ledger row (status 408; or outcome ``transport`` whose error
    class is one of :data:`NO_RESPONSE_ERRORS`), or None."""
    if not ("chat" in str(r.get("route") or "") and r.get("final") and r.get("outcome") != "ok"):
        return None
    if r.get("status") == 408:
        return TRANSPORT_408
    if r.get("outcome") == "transport" and str(r.get("error")) in NO_RESPONSE_ERRORS:
        return TRANSPORT_LOSS
    return None


def match_transport(
    rows: Sequence[Mapping[str, Any]], redo: Sequence[Mapping[str, Any]]
) -> tuple[set[int], int]:
    """(indices of the final transport rows a redo record backs, redo records no row backs): one row to one record of
    the same run (purpose), unit label and class (the reconcile_400 pattern)."""
    by_purpose = {v: k for k, v in PURPOSE.items()}
    pool: Counter[tuple[str | None, str, str]] = Counter(
        (str(x["run"]), str(x["unit"]), str(x["class"])) for x in redo
    )
    backed: set[int] = set()
    for idx, r in enumerate(rows):
        cls = transport_row_class(r)
        if cls is None:
            continue
        key = (by_purpose.get(str(r.get("purpose"))), str(r.get("unit")), cls)
        if pool[key] > 0:
            pool[key] -= 1
            backed.add(idx)
    return backed, sum(pool.values())


def reconcile_400(
    rows: Sequence[Mapping[str, Any]],
    pending: Sequence[Mapping[str, Any]],
    routed: Sequence[str],
    require_engine: bool,
    redo: Sequence[Mapping[str, Any]] = (),
) -> tuple[list[str], int]:
    """(problems, backed 400 rows): the ledger half of the test. Each final 400 chat row of a run's purpose is matched
    to ONE pending candidate of that run and unit label; matched rows leave ``ledger_problems`` (their model is still
    checked); an unmatched final 400 row stays in it (it voids), and so does every other non-ok final row; a pending
    candidate no row backs is a problem of its own. PREREG r4: a final TRANSPORT row (408 / no response) backed one to
    one by a ``redo`` record (:func:`match_transport`) leaves ``ledger_problems`` the same way; an unbacked one stays
    (it voids), and a redo record no row backs is a problem of its own."""
    from xc2.run import ledger_problems

    by_purpose = {v: k for k, v in PURPOSE.items()}
    pool: Counter[tuple[str | None, str]] = Counter(
        (str(p["run"]), str(p["unit"])) for p in pending
    )
    backed: set[int] = set()
    for idx, r in enumerate(rows):
        if (
            "chat" in str(r.get("route") or "")
            and r.get("final")
            and r.get("outcome") != "ok"
            and r.get("status") == 400
        ):
            key = (by_purpose.get(str(r.get("purpose"))), str(r.get("unit")))
            if pool[key] > 0:
                pool[key] -= 1
                backed.add(idx)
    backed_t, unbacked_redo = match_transport(rows, redo)
    problems = list(
        ledger_problems(
            [r for i, r in enumerate(rows) if i not in backed and i not in backed_t],
            routed,
            require_engine,
        )
    )
    problems += [
        f"backed 400 row model {rows[i].get('model')!r} not routed"
        for i in sorted(backed)
        if rows[i].get("model") not in routed
    ]
    problems += [
        f"backed transport row model {rows[i].get('model')!r} not routed"
        for i in sorted(backed_t)
        if rows[i].get("model") not in routed
    ]
    if unbacked_redo:
        problems.append(
            f"{unbacked_redo} redo record(s) with no final transport ledger row of their run and unit"
        )
    left = sum(pool.values())
    if left:
        problems.append(
            f"{left} failed call(s) production re-sent and answered, but no final 400 ledger row backs "
            "them: not a recovered 400"
        )
    return problems, len(backed)


# ================================================================================================ the canary reading
def canary_reading(
    records: Sequence[Mapping[str, Any]],
    stops: Mapping[str, Any],
    *,
    leg: str,
    derive_refusals: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """RS1-RS6 over the canary units (card 4.1): RS1-RS5 per (language, run); RS6 = ``derive_refusals`` (``{run,
    arm, reason}``: ``sidefile derive`` refused the run's canary raw output). ``records``: ``{language, run, side,
    calls, void}`` (a unit the runtime call door cut is no canary unit: the caller leaves it out). A trip of RS1-RS5 on arm X is a CONTENT STOP, on T1 / T2 a SERVE STOP; RS6 is a DERIVE STOP (the
    instrument, EVAL.32); RS4 (the arm door) or any void = VOID."""
    by: dict[str, dict[str, dict[str, Any]]] = {}
    for r in records:
        lang, run = str(r["language"]), str(r["run"])
        g = by.setdefault(lang, {}).setdefault(
            run,
            {
                "arm": None,
                "units": 0,
                "raised": 0,
                "json_validity_min": 1.0,
                "no_payload": 0,
                "chunks": 0,
                "calls": 0,
                "not_stop": 0,
                "void": 0,
            },
        )
        side = r["side"]
        g["arm"] = side.get("arm")
        g["units"] += 1
        g["chunks"] += len(side.get("chunks") or [])
        if side.get("error") or side.get("cut"):
            g["raised"] += 1
        else:
            jv = (side.get("doc_counters") or {}).get("json_validity")
            g["json_validity_min"] = min(
                g["json_validity_min"], float(jv) if jv is not None else 0.0
            )
            if not any(c.get("has_payload") for c in side.get("chunks") or []):
                g["no_payload"] += 1
        answered = [c for c in r["calls"] if c.get("ok")]
        g["calls"] += len(answered)
        g["not_stop"] += sum(1 for c in answered if not_stop(c))
        g["void"] += 1 if r.get("void") else 0
    trips: list[dict[str, Any]] = []
    notes: list[str] = []
    for lang, runs in sorted(by.items()):
        for run, g in sorted(runs.items()):
            th = rs5_threshold(stops, g["chunks"], g["calls"], actual_n=leg == "S")
            g["RS5"] = th
            if th["over_ceiling"]:
                notes.append(
                    f"{lang} {run}: {g['calls']} calls above the ceiling {th['ceiling']}: floor {th['floor']} "
                    "from the tail at that n"
                )
            fired = []
            if g["raised"]:
                fired.append("RS1")
            if g["json_validity_min"] < float(stops["RS2_json_validity_min"]):
                fired.append("RS2")
            if g["no_payload"]:
                fired.append("RS3")
            if g["void"]:
                fired.append("RS4")
            if g["not_stop"] >= th["floor"]:
                fired.append("RS5")
            g["fired"] = fired
            if fired:
                trips.append({"language": lang, "run": run, "arm": g["arm"], "rules": fired})
    x_trip = any(t["arm"] == "X" for t in trips)
    t_trip = any(t["arm"] != "X" for t in trips)
    for d in derive_refusals:
        trips.append(
            {
                "language": "*",
                "run": d.get("run"),
                "arm": d.get("arm"),
                "rules": ["RS6"],
                "class": d.get("class"),
                "reason": d.get("reason"),
            }
        )
    if any("RS4" in t["rules"] for t in trips):
        verdict = "VOID"
    else:
        # the card names no precedence when several kinds trip: every kind is printed and the controller reads it
        kinds = [
            k
            for k, on in (("CONTENT", x_trip), ("SERVE", t_trip), ("DERIVE", bool(derive_refusals)))
            if on
        ]
        verdict = "STOP-" + "+".join(kinds) if kinds else "OK"
    return {"by": by, "trips": trips, "notes": notes, "verdict": verdict}


def canary_lines(reading: Mapping[str, Any]) -> list[str]:
    out = []
    for lang, runs in sorted(reading["by"].items()):
        for run, g in sorted(runs.items()):
            out.append(
                f"LEGR CANARY {lang} {run} units={g['units']} chunks={g['chunks']} raised={g['raised']} "
                f"json_validity_min={g['json_validity_min']:.3f} no_payload={g['no_payload']} "
                f"not_stop={g['not_stop']}/{g['calls']} floor={g['RS5']['floor']} fired={','.join(g['fired']) or '-'}"
            )
    for n in reading["notes"]:
        out.append(f"LEGR CANARY NOTE {n}")
    for t in reading["trips"]:
        if "RS6" in t["rules"]:
            # the exception CLASS only on the console (outside local-only; RV1 m5): the reason is in leg.json
            out.append(
                f"LEGR CANARY RS6 run={t['run']} arm={t['arm']}: sidefile derive refused ({t.get('class')})"
            )
    what = {
        "CONTENT": "arm X tripped: returns to the design author, EVAL.32",
        "SERVE": "arm T tripped: NO READING; the controller reads the serve",
        "DERIVE": "derive refused the canary's raw output (RS6): the instrument returns to the design author, EVAL.32",
    }
    v = reading["verdict"]
    if v == "OK":
        out.append("LEGR CANARY-OK")
    elif v == "VOID":
        out.append("LEGR CANARY-VOID (RS4: NO READING)")
    else:
        kinds = v.removeprefix("STOP-").split("+")
        tail = "; ".join(what[k] for k in kinds) + (
            "; the card names no precedence" if len(kinds) > 1 else ""
        )
        out.append(f"LEGR CANARY-STOP {'+'.join(kinds)} ({tail})")
    return out


# ================================================================================================ sizing and the door
def p25_nearest_rank(values: Sequence[int]) -> int:
    s = sorted(int(v) for v in values)
    if not s:
        raise LegRunRefused("no documents to size")
    return s[max(0, math.ceil(0.25 * len(s)) - 1)]


def k_docs_for(cap: int, batches: Sequence[int]) -> int:
    return max(1, math.ceil(int(cap) / max(1, p25_nearest_rank(batches))))


def call_door(
    legr: LS.LegR, rules: Mapping[str, Any], spent: int, *, leg_r_only: bool = False
) -> dict[str, Any]:
    """THE CALL DOOR (m19) by the rules data's ``call_ceiling.formula``: documents x ``legr_draw.chunks_max`` x runs x
    ``legr_calls_per_chunk_run_max`` + ``legs_calls_max`` + ``l5_calls_max`` (+ ``spent``) <= ``approved_calls``. The
    rates are NUMBERS of the rules data (:data:`CALL_RATE_KEYS`); absent ones refuse (no constant here). The projection
    at the manifest's actual chunks prints beside it (information).

    ``leg_r_only`` (PREREG r4: a Leg-R-only sitting; Leg S's runs of record stand and are IN ``spent``): projected =
    Leg R's worst at the FROZEN manifest's own chunks (the rule ``legr run``'s leg_door applies) + L5-R's share
    (``l5_calls_max``) + ``spent``; no ``legs_calls_max`` (Leg S makes no call in such a sitting) and no second
    allowance for what ``spent`` already holds."""
    cc = rules.get("call_ceiling") or {}
    missing = [
        k
        for k in CALL_RATE_KEYS
        if not isinstance(cc.get(k), int | float) or isinstance(cc.get(k), bool)
    ]
    if "approved_calls" not in cc or missing:
        raise LegRunRefused(
            f"the rules data's call_ceiling carries no number for {missing or ['approved_calls']}: the door cannot be "
            "read (contract 3.4)"
        )
    if leg_r_only and not cc.get("legr_only_sitting"):
        raise LegRunRefused(
            "--leg-r-only: the rules data registers no call_ceiling.legr_only_sitting (PREREG r4 R11.6)"
        )
    rate = float(cc["legr_calls_per_chunk_run_max"])
    chunks_max = int(legr.block["legr_draw"]["chunks_max"])
    chunks = sum(int(e["n_chunks"]) for e in legr.documents)
    # DESIGN-S6B B3: the documents are the SUM of the frozen block's documents_per_language (56 under R-146-37)
    n_docs = sum(LD.documents_per_language(legr.block).values())
    if n_docs != len(legr.documents):
        raise LegRunRefused(
            f"the manifest holds {len(legr.documents)} documents, its draw block {n_docs}"
        )
    legr_worst = math.ceil(n_docs * chunks_max * len(RUNS) * rate)
    at_manifest = math.ceil(chunks * len(RUNS) * rate)
    if leg_r_only:
        projected = at_manifest + int(cc["l5_calls_max"]) + int(spent)
    else:
        projected = legr_worst + int(cc["legs_calls_max"]) + int(cc["l5_calls_max"]) + int(spent)
    allowed = int(cc["approved_calls"])
    return {
        "documents": n_docs,
        "chunks_max": chunks_max,
        "runs": len(RUNS),
        "rate": rate,
        "legr_worst": legr_worst,
        "legr_at_manifest_chunks": at_manifest,
        "chunks": chunks,
        "leg_r_only": leg_r_only,
        "legs": 0 if leg_r_only else int(cc["legs_calls_max"]),
        "l5": int(cc["l5_calls_max"]),
        "spent": int(spent),
        "projected": projected,
        "approved": allowed,
        "ok": projected <= allowed,
        "ruling": cc.get("ruling"),
    }


def sizing(
    legr: LS.LegR,
    rules: Mapping[str, Any],
    width: Mapping[str, Any],
    runs: Sequence[str] = RUNS,
) -> dict[str, Any]:
    stops = rules["s1_stops"]
    cap = int(width["k"])
    batches = [int(e["n_batches"]) for e in legr.documents]
    per_lang: dict[str, Any] = {}
    for lang, ids in legr.by_language().items():
        es = [legr.entry(d) for d in ids]
        canary = legr.entry(
            next(d for d in legr.order["canary"] if legr.entry(d)["language"] == lang)
        )
        per_lang[lang] = {
            "documents": len(es),
            "chunks": sum(int(e["n_chunks"]) for e in es),
            "batches": sum(int(e["n_batches"]) for e in es),
            "canary_chunks": int(canary["n_chunks"]),
            "rs5_canary": rs5_threshold(stops, int(canary["n_chunks"]), 0),
        }
    return {
        "cap": cap,
        "cap_source": width.get("source"),
        "caps": width.get("caps"),
        "p25_batches": p25_nearest_rank(batches),
        "k_docs": k_docs_for(cap, batches),
        "documents": len(legr.documents),
        "chunk_runs": sum(int(e["n_chunks"]) for e in legr.documents) * len(runs),
        "per_language": per_lang,
        "sweeps": [len(s) for s in legr.order["sweeps"]],
    }


def _width(
    deployed_doc: Mapping[str, Any], arrangement: str | None
) -> tuple[tuple[str, ...], dict[str, Any]]:
    from xc2 import run as xr

    routed = xr.routed_aliases(deployed_doc)
    try:
        return routed, xr.width_from_arrangement(
            routed, deployed_doc, Path(arrangement) if arrangement else None
        )
    except xr.Refusal as exc:
        raise LegRunRefused(str(exc)) from exc


def _deployed(arg: str | None) -> Path:
    from xprompt.legr import main_checkout_toml

    path = Path(arg) if arg else main_checkout_toml()
    if path is None or not path.is_file():
        raise LegRunRefused("no deployed km.toml (pass --deployed-toml)")
    return path.resolve()


def _rules(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_bytes().decode("utf-8"))


def size_mins(legr: LS.LegR, rules: Mapping[str, Any]) -> dict[str, int]:
    """``legr_size.complete_documents_min_per_language`` (CN-10: an int or {language: int} over EXACTLY
    languages.all), read BEFORE any call: a malformed value, or a minimum above the language's frozen documents (a
    size rule no leg can meet), refuses."""
    langs = list(legr.block["languages.all"])
    try:
        mins = LD.per_language(
            (rules.get("legr_size") or {}).get("complete_documents_min_per_language"),
            langs,
            "legr_size.complete_documents_min_per_language",
            minimum=1,
        )
    except LD.DrawRefused as exc:
        raise LegRunRefused(str(exc)) from exc
    have = {lang: len(ids) for lang, ids in legr.by_language().items()}
    over = {
        lang: f"{mins[lang]} > {have.get(lang, 0)}"
        for lang in langs
        if mins[lang] > have.get(lang, 0)
    }
    if over:
        raise LegRunRefused(
            f"legr_size: a minimum above the frozen documents {over}: no leg can meet it"
        )
    return mins


def redo_limits_of(rules: Mapping[str, Any]) -> tuple[int, int]:
    """PREREG r4 (R11.2 (c), (d)): (``legr_redo.per_unit_max``, ``legr_redo.per_leg_max``), each an int >= 0, read
    before any call; absent or malformed refuses (a registered rule is never defaulted)."""
    got = []
    for key in REDO_KEYS:
        v = (rules.get("legr_redo") or {}).get(key)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise LegRunRefused(
                f"the rules data's legr_redo.{key} is not an int >= 0 ({v!r}): the redo rule cannot be read"
            )
        got.append(v)
    return got[0], got[1]


def option_b_door(rules: Mapping[str, Any]) -> None:
    """Review RV1 m7: ``margins.option_b_door`` reused (one rule for every tool): ``option_b.enabled`` must be false
    (absent = false). legr run / plan build, size and door the THREE-run mode only (T1, X, T2; the frozen draw block's
    3 x 3 Latin rows and chunks_max): a true value refuses, never three runs run silently under a four-run plan."""
    from xprompt import margins as MG

    try:
        MG.option_b_door(rules)
    except MG.Refused as exc:
        raise LegRunRefused(
            f"{exc}; nor in legr run / plan, which size and run the three-run mode only (T1, X, T2)"
        ) from exc


def leg_door(
    legr: LS.LegR,
    rules: Mapping[str, Any],
    doc_ids: Sequence[str],
    spent: int,
    runs: Sequence[str] = RUNS,
) -> dict[str, Any]:
    """The call door INSIDE ``legr run`` (review RV1 m1): THIS leg's worst case at the frozen manifest's own chunks of
    the documents it will run x runs x ``legr_calls_per_chunk_run_max``, + ``spent`` <= ``approved_calls``. The
    allowances of the stages that already ran (``l5_calls_max``, ``legs_calls_max``) are NOT added: ``spent`` holds
    their actual rows (adding both is review m10's double count); the whole-test projection is ``legr plan`` (L4.4,
    before L5). The runtime door (:class:`CallBudget`) then holds the count during the leg."""
    cc = rules.get("call_ceiling") or {}
    rate = cc.get("legr_calls_per_chunk_run_max")
    if not isinstance(rate, int | float) or isinstance(rate, bool) or "approved_calls" not in cc:
        raise LegRunRefused(
            "the rules data's call_ceiling carries no legr rate / approved_calls (contract 3.4)"
        )
    chunks = sum(int(legr.entry(d)["n_chunks"]) for d in doc_ids)
    worst = math.ceil(chunks * len(runs) * float(rate))
    allowed = int(cc["approved_calls"])
    return {
        "documents": len(doc_ids),
        "chunks": chunks,
        "runs": len(runs),
        "rate": float(rate),
        "leg_worst": worst,
        "spent": int(spent),
        "projected": worst + int(spent),
        "approved": allowed,
        "ok": worst + int(spent) <= allowed,
    }


def cmd_plan(a: Any) -> int:
    import tomllib

    try:
        rules = _rules(a.rules)
        option_b_door(rules)
        legr = LS.load(Path(a.manifest), rules_path=Path(a.rules))
        size_min = size_mins(legr, rules)
        deployed = _deployed(a.deployed_toml)
        doc = tomllib.loads(deployed.read_text(encoding="utf-8"))
        routed, width = _width(doc, a.arrangement)
        size = sizing(legr, rules, width)
        door = call_door(
            legr, rules, int(a.spent), leg_r_only=bool(getattr(a, "leg_r_only", False))
        )
    except (LS.LegRRefused, LegRunRefused) as exc:
        print(f"LEGR PLAN REFUSED {exc}", flush=True)
        return 2
    print(
        f"LEGR PLAN manifest_sha256={legr.manifest_sha256} routed={list(routed)} cap={size['cap']} "
        f"(source {size['cap_source']}, caps {json.dumps(size['caps'], sort_keys=True)}) p25_batches={size['p25_batches']} "
        f"k_docs={size['k_docs']} documents={size['documents']} chunk_runs={size['chunk_runs']} "
        f"sweeps={size['sweeps']}",
        flush=True,
    )
    for lang, v in size["per_language"].items():
        r = v["rs5_canary"]
        print(
            f"LEGR PLAN {lang} documents={v['documents']} size_min={size_min[lang]} chunks={v['chunks']} "
            f"batches={v['batches']} canary_chunks={v['canary_chunks']} rs5_ceiling={r['ceiling']} "
            f"rs5_floor={r['floor']}",
            flush=True,
        )
    if door["leg_r_only"]:
        print(
            f"LEGR PLAN CALL-DOOR LEG-R-ONLY legr_at_manifest_chunks={door['legr_at_manifest_chunks']} (chunks "
            f"{door['chunks']} x runs {door['runs']} x {door['rate']}) l5={door['l5']} spent={door['spent']} "
            f"projected={door['projected']} approved={door['approved']} ({door['ruling']}) (no Leg S allowance: "
            f"Leg S stands, its calls are in spent) {'WITHIN' if door['ok'] else 'OVER'}",
            flush=True,
        )
        print(
            f"LEGR PLAN NOTE legr_worst at chunks_max {door['legr_worst']} (documents {door['documents']} x "
            f"{door['chunks_max']} x {door['runs']} x {door['rate']}): information, not this sitting's door",
            flush=True,
        )
    else:
        print(
            f"LEGR PLAN CALL-DOOR legr_worst={door['legr_worst']} (documents {door['documents']} x chunks_max "
            f"{door['chunks_max']} x runs {door['runs']} x {door['rate']}; at the manifest's {door['chunks']} chunks "
            f"{door['legr_at_manifest_chunks']}) legs={door['legs']} l5={door['l5']} "
            f"spent={door['spent']} projected={door['projected']} approved={door['approved']} ({door['ruling']}) "
            f"{'WITHIN' if door['ok'] else 'OVER'}",
            flush=True,
        )
    if not door["ok"]:
        print(
            "LEGR PLAN REFUSED the projected calls exceed the approved calls: the controller decides (OWN.01)",
            flush=True,
        )
        return 2
    return 0


# ================================================================================================ canary-check (files)
def _records_of_run_dir(run_dir: Path, only: set[str] | None = None) -> list[dict[str, Any]]:
    from xprompt import sidefile as SF

    run = SF.load_run(run_dir)
    calls_by: dict[str, list[dict[str, Any]]] = {}
    for c in run.rows("calls"):
        calls_by.setdefault(f"{c.get('unit_id')}#{c.get('run')}", []).append(c)
    out = []
    for s in run.rows("side"):
        if only is not None and str(s["unit_id"]) not in only:
            continue
        out.append(
            {
                "language": s.get("language"),
                "run": s.get("run"),
                "side": s,
                "calls": calls_by.get(f"{s['unit_id']}#{s.get('run')}", []),
                "void": bool(run.run_json.get("void")),
                "leg": s.get("leg"),
            }
        )
    return out


def _rs6_of_dirs(run_dirs: Sequence[Path], kind: str, manifest: str | None) -> list[dict[str, Any]]:
    """RS6 for canary-check: ``sidefile derive``'s code (``load_run`` + ``derive_rows``) on each run directory as it
    is on disk, with derive's chunk source of the leg (Leg R: ``chunks_legr(manifest)``; Leg S: ``chunks_xc2_ds1()``,
    as ``sidefile derive --dataset xc2-ds1``). Nothing is written. Any exception is a refusal."""
    from xprompt import sidefile as SF

    try:
        if kind == "S":
            chunks_of = SF.chunks_xc2_ds1()
        elif manifest:
            chunks_of = SF.chunks_legr(Path(manifest))
        else:
            raise LegRunRefused("the run names no Leg R manifest (run.json manifest.path)")
    except Exception as exc:  # noqa: BLE001 - any failure of derive's chunk source is RS6
        return [
            {
                "run": "*",
                "arm": "*",
                "class": type(exc).__name__,
                "reason": f"chunk source: {type(exc).__name__}: {exc}"[:300],
            }
        ]
    out = []
    for d in run_dirs:
        run = SF.load_run(d)
        try:
            SF.derive_rows(run, chunks_of)
        except Exception as exc:  # noqa: BLE001 - a refusal or any other failure of derive is RS6
            out.append(
                {
                    "run": run.run_json.get("run") or d.name,
                    "arm": run.run_json.get("arm"),
                    "class": type(exc).__name__,
                    "reason": f"{type(exc).__name__}: {exc}"[:300],
                }
            )
    return out


def cmd_canary_check(a: Any) -> int:
    """RS1-RS6 on a Leg R LEG directory (its canary documents; RS6 derives its three run directories) or on a run
    directory (Leg S: every unit, the ``--limit-units`` content canary at its actual call count)."""
    d = Path(a.run_dir)
    rules = _rules(a.rules)
    stops = rules["s1_stops"]
    leg_json = d / "leg.json"
    if leg_json.is_file():
        leg = json.loads(leg_json.read_text(encoding="utf-8"))
        canary = set(leg["canary_doc_ids"])
        leg_runs = [run for run in RUNS if run in leg["run_dirs"]]  # a --runs leg holds its subset
        records = [
            r for run in leg_runs for r in _records_of_run_dir(Path(leg["run_dirs"][run]), canary)
        ]
        kind = "R"
        derive_dirs = [Path(leg["run_dirs"][run]) for run in leg_runs]
        manifest = (leg.get("manifest") or {}).get("path")
    elif (d / "run.json").is_file():
        records = _records_of_run_dir(d)
        kind = "S" if any(r.get("leg") == "S" for r in records) else "R"
        derive_dirs = [d]
        rj = json.loads((d / "run.json").read_text(encoding="utf-8"))
        manifest = (rj.get("manifest") or {}).get("path")
    else:
        print(
            f"LEGR CANARY-CHECK REFUSED {d}: neither a leg directory (leg.json) nor a run directory (run.json)"
        )
        return 2
    if not records:
        print("LEGR CANARY-CHECK REFUSED no canary unit to read")
        return 2
    unjoined = [
        r
        for r in records
        if not r["calls"] and not (r["side"].get("error") or r["side"].get("cut"))
    ]
    if unjoined:
        print(
            f"LEGR CANARY-CHECK REFUSED {len(unjoined)} unit(s) with no call joined (unit_id#run): RS5 would read 0/0"
        )
        return 2
    reading = canary_reading(
        records, stops, leg=kind, derive_refusals=_rs6_of_dirs(derive_dirs, kind, manifest)
    )
    for line in canary_lines(reading):
        print(line, flush=True)
    return 0 if reading["verdict"] == "OK" else 3


# ================================================================================================ the run
@dataclasses.dataclass
class _Leg:
    legr: LS.LegR
    arms: Any
    cfg: Any
    clients: dict[str, Any]
    gate: Any
    routed: tuple[str, ...]
    adapter: str
    require_engine: bool
    claim_stamp: str
    leg_dir: Path
    void: list[str] = dataclasses.field(default_factory=list)
    records: dict[tuple[str, str], dict[str, Any]] = dataclasses.field(default_factory=dict)
    #: failed calls that passed half 1 of the recovered-400 test, awaiting the ledger's half
    pending_400: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)
    #: PREREG r4 (card 4.2 row 15): the redo limits (rules legr_redo), the redos started, one record per transport
    #: call a redo backs (run, unit label, class: the ledger reconcile), the units, the discarded attempts
    redo_per_unit: int = 0
    redo_per_leg: int = 0
    redo_used: int = 0
    redo_backing: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    redo_units: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    discarded: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    #: OI-1172 journal: run -> {side, raw, calls} paths a committed unit's rows are appended to (empty: no journal)
    live_files: dict[str, dict[str, Path]] = dataclasses.field(default_factory=dict)

    def add_void(self, reason: str) -> None:
        with self.lock:
            if reason not in self.void:
                self.void.append(reason)


class _AttemptGate(ConcurrencyGate):
    """The leg's ONE gate (every call still passes it), seen by one unit attempt: for the call's span it names the
    attempt on the calling thread, so the ledger rows the call writes are attributed to it (:func:`counting_ledger`)."""

    def __init__(
        self, gate: Any, key: tuple[str, str, int]
    ) -> None:  # the wrapped gate keeps all the state
        self._gate, self._key = gate, key

    def __getattr__(self, name: str) -> Any:
        return getattr(self._gate, name)

    def __enter__(self) -> ConcurrencyGate:
        got = self._gate.__enter__()
        _ATTEMPT.key = self._key
        return got

    def __exit__(self, *exc: Any) -> None:
        _ATTEMPT.key = None
        self._gate.__exit__(*exc)


class AttemptEnded(Exception):
    """A call that leftover fan-out work of an ENDED unit attempt would start (:meth:`_AttemptLLM.settle`): refused
    before the wire, so it writes no ledger row and no call row. Raised on a worker thread no caller reads."""


class _AttemptLLM(RecordingLLM):
    """One unit attempt's recorder (``xc2.run.RecordingLLM``, unchanged) that knows the attempt's calls in flight,
    each from its start until its call row is recorded (OI-1205, OI-1189; OI-1182's redo-block count).

    Production's ``run_fanout`` ends a FAILED attempt with ``shutdown(wait=False)``: a call it had started still runs
    (a straggler), and a worker it had started may start another. A straggler's ledger row is the attempt's
    (:class:`_AttemptGate` names the attempt on the call's thread), so its call row must be too. :meth:`settle`, run
    once when the attempt ends, refuses every call started after it (:class:`AttemptEnded`) and waits for every
    started call to end, so the attempt's call rows, read after it, pair one to one with the ledger rows its calls
    wrote. The wait lasts as long as the started calls do, so it is bounded only as every call of the leg is: first
    dispatcher admission (an unbound acquire keeps looping while the engine answers ``admitted: false``, so admission
    itself has no time bound), then the client's read timeouts (a generating call: its alias's gateway timeout
    + 100 s, 3 attempts). The interpreter's exit already waited for these threads before this change
    (``concurrent.futures`` joins its workers at exit); the drain moves that wait forward to the attempt."""

    def __init__(self, *args: Any, **kw: Any) -> None:
        super().__init__(*args, **kw)
        # RecordingLLM's __setattr__ forwards to the client: the recorder's own state is set on itself
        object.__setattr__(self, "_settled", threading.Condition())
        object.__setattr__(self, "_flight", {"open": 0, "ended": False})

    def generate_verbose(
        self, messages: list[dict], *, extra_body: dict | None = None, **kw: Any
    ) -> Any:
        with self._settled:
            if self._flight["ended"]:
                raise AttemptEnded("the unit attempt has ended: no call of it reaches the wire")
            self._flight["open"] += 1
        try:
            return super().generate_verbose(messages, extra_body=extra_body, **kw)
        finally:  # after RecordingLLM recorded the call's row, raised or answered
            with self._settled:
                self._flight["open"] -= 1
                self._settled.notify_all()

    def settle(self) -> None:
        """The attempt has ended: no call of it starts from now on, and every call it started has its row on return."""
        with self._settled:
            self._flight["ended"] = True
            self._settled.wait_for(lambda: self._flight["open"] == 0)


class _TransportWatch:
    """The unit attempt's view of its run's client, between ``RecordingLLM`` and the client: a call that RAISES with
    the closed transport class (:func:`transport_class`) is noted (class, error class, unit label, from the exception
    alone) and re-raised unchanged; everything else passes through (attributes read and set on the client itself)."""

    def __init__(self, inner: Any, seen: list[dict[str, Any]]) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_seen", seen)
        object.__setattr__(self, "_lock", threading.Lock())

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._inner, name, value)

    def generate_verbose(self, messages: list[dict], **kw: Any) -> Any:
        from km.common import gateway_ledger

        try:
            return self._inner.generate_verbose(messages, **kw)
        except Exception as exc:
            cls = transport_class(exc)
            if cls is not None:
                with self._lock:
                    self._seen.append(
                        {
                            "class": cls,
                            "error": type(exc).__name__,
                            "unit": gateway_ledger._unit.get(),
                        }
                    )
            raise


def _attempt(leg: _Leg, doc_id: str, run: str, n: int) -> dict[str, Any]:
    """ONE attempt of the unit (document, run): its record, its problems (voids as before PREREG r4), the transport
    calls it lost (matched one to one to its failed call records and taken out of the failed-call door, never out of
    the arm or placement doors) and its recovered-400 candidates. Registers nothing on the leg."""
    from xc2.run import failed_call_problems, placement_problems

    from km.claims.extract import prepare_extract
    from km.claims.unit_extract import BASE_PROMPT
    from km.common.llm import LLMEmptyAnswer
    from km.orchestrator.core import StageContext
    from xprompt import sidefile as SF
    from xprompt.legr_stub import LegrStub

    entry = leg.legr.entry(doc_id)
    lang, label = str(entry["language"]), str(entry["label"])
    arm_name = ARM_OF[run]
    arm = leg.arms.arm(arm_name)
    base = leg.clients[run]
    inner = base.bind(lang) if isinstance(base, LegrStub) else base
    seen: list[dict[str, Any]] = []
    gate = _AttemptGate(leg.gate, (doc_id, run, n))
    llm = _AttemptLLM(_TransportWatch(inner, seen), gate, None, None, capture=True)
    doc = leg.legr.extract_doc(doc_id)
    sctx = StageContext(
        config=leg.cfg, llm=llm, derived_dir=NOWHERE, raw_dir=NOWHERE, heartbeat=lambda: None
    )
    # ADOPT-XP2A D1 / D4: arm T is today's prompt BY NAME (the base, "r5a"), never the km.toml lever's value
    kw = {"prompt_variant": arm.prompt_variant or BASE_PROMPT}
    prep: Any = None
    error = cut = None
    try:
        prep = prepare_extract(doc, leg.legr.canon(doc_id), sctx, leg.legr.job(doc_id), **kw)
    except Exception as exc:  # noqa: BLE001 - a raising document is a counted outcome (card 4.2 rows 8, 14)
        cls = type(exc).__name__
        if isinstance(exc, LLMEmptyAnswer):
            cut = {"class": cls}
        else:
            error = {"class": cls}
        tb = leg.leg_dir / "tracebacks"
        tb.mkdir(exist_ok=True)
        name = f"{label}-{run}.txt" if n == 1 else f"{label}-{run}-redo.txt"
        (tb / name).write_text(traceback.format_exc(), encoding="utf-8")
    # OI-1205: the attempt has ended; its calls (a failed attempt's stragglers too) and its transport notes are read
    # only once every call it started has its row. No call that STARTS after this reaches the wire; one that started
    # before it and is still waiting for a gate slot goes out after it, and is drained and paired (one call row, the
    # ledger rows it writes), like any other started call
    llm.settle()
    side = SF.side_row(
        leg="R",
        arm=arm_name,
        run=run,
        unit_id=doc_id,
        language=lang,
        source_type=entry.get("source_type"),
        chunks=[c.as_dict() for c in doc.chunks],
        prep=prep,
        adapter=leg.adapter,
        error=error,
        cut=cut,
    )
    # a call the runtime door refused never reached the wire: it is no call of the record (counted in leg.json)
    calls = [
        c for c in llm.calls if c.get("error") != CEILING_ERROR
    ]  # completion order (the 400 test reads it)
    refused = len(llm.calls) - len(calls)
    call_rows, raw_rows = SF.split_calls(calls, doc_id, run)
    for c in call_rows:
        c.update(unit_id=doc_id, run=run)
        if leg.adapter == "stub":
            c.update(latency_s=0.0, latency_ms=0)
    problems = [f"ARM {p}" for p in leg.arms.d3_problems(calls, arm_name)]
    # the transport calls (what the watch saw) leave the failed-call door one to one by (unit label, error class)
    pool: Counter[tuple[Any, Any]] = Counter((t["unit"], t["error"]) for t in seen)
    lost: set[int] = set()
    for i, c in enumerate(calls):
        key = (c.get("unit"), c.get("error"))
        if not c.get("ok") and pool[key] > 0:
            pool[key] -= 1
            lost.add(i)
    rest = [c for i, c in enumerate(calls) if i not in lost]
    rec_idx, other_idx = recovered_400_candidates(rest)
    problems += [f"CALL {p}" for p in failed_call_problems([rest[i] for i in other_idx])]
    pending_400 = [{"run": run, "unit": rest[i].get("unit"), "label": label} for i in rec_idx]
    problems += [
        f"PLACEMENT {p}" for p in placement_problems(calls, leg.routed, leg.require_engine)
    ]
    if prep is not None:
        stamps = sorted(
            {
                str(p.get("extractor_version"))
                for p in prep.payloads.values()
                if isinstance(p, Mapping)
            }
        )
        if stamps and stamps != [leg.claim_stamp]:
            problems.append(f"D3 stored claim stamp {stamps}")
    rec = {
        "doc_id": doc_id,
        "label": label,
        "language": lang,
        "run": run,
        "side": side,
        "calls": call_rows,
        "raw": raw_rows,
        # a unit the runtime call door cut (any call refused) is INCOMPLETE, never an arm raise: it leaves the
        # canary reading, the raise counts and the run files (its side and raw go to <leg>/ceiling-cut/; its sent
        # calls stay in calls.jsonl, so calls and the ledger still agree)
        "raised": None if refused else (error or cut or {}).get("class"),
        "refused_calls": refused,
        "ceiling_cut": bool(refused),
        "ceiling_raised": (error or cut or {}).get("class") if refused else None,
        "void": bool(problems),
        "attempt": n,
        "redo_discarded": False,
    }
    return {"rec": rec, "problems": problems, "transport": seen, "pending_400": pending_400}


def _commit(leg: _Leg, att: Mapping[str, Any], extra: Sequence[str] = ()) -> None:
    rec = att["rec"]
    for p in [*att["problems"], *extra]:
        leg.add_void(f"{rec['label']} {rec['run']}: {p}")
    with leg.lock:
        leg.records[(rec["doc_id"], rec["run"])] = rec
        append_unit_rows(leg.live_files.get(rec["run"]), rec)


def journal_paths(leg_dir: Path, run: str) -> dict[str, Path]:
    """OI-1172: the run's journal files under the leg directory (names a ``*.calls.jsonl`` glob never matches)."""
    return {k: leg_dir / "journal" / f"{run}-{k}.journal.jsonl" for k in ("side", "raw", "calls")}


def append_unit_rows(paths: Mapping[str, Path] | None, rec: Mapping[str, Any]) -> None:
    """OI-1172: append ONE committed unit's rows to its run's journal (the rule of :func:`write_run_files`: a
    ceiling-cut unit gives its call rows only); a no-op without paths. The caller holds the leg's lock."""
    if not paths:
        return
    from xprompt import sidefile as SF

    rows = {"calls": list(rec["calls"])}
    if not rec["ceiling_cut"]:
        rows["side"], rows["raw"] = [rec["side"]], list(rec["raw"])
    for kind, items in rows.items():
        if not items:
            continue
        with open(paths[kind], "a", encoding="utf-8") as fh:
            fh.write("".join(SF.canonical(r) + "\n" for r in items))
            fh.flush()


def _one(leg: _Leg, doc_id: str, run: str) -> dict[str, Any]:
    """The unit (document, run) with PREREG r4's ONE changed disposition (R11.2; card 4.2 row 15): an attempt that
    lost a call of the closed transport class, and has no other problem, is DISCARDED (its side rows, raw answers and
    call rows set apart under <leg>/redo-discarded/, its ledger rows out of the run's ledger share: in no figure) and
    the unit runs again as a fresh whole pass, at most ``legr_redo.per_unit_max`` times. A transport loss past that, a
    redo past ``legr_redo.per_leg_max`` in the leg, or a transport loss beside any other problem VOIDS; so does
    everything that voided before. A redo the runtime call door refuses is a ceiling cut (row 25)."""
    att = _attempt(leg, doc_id, run, 1)
    with leg.lock:
        leg.pending_400.extend(
            att["pending_400"]
        )  # a discarded attempt's 400 rows stay in the ledger
    if not att["transport"]:
        _commit(leg, att)
        return {"doc": att["rec"]["label"], "run": run}
    label = att["rec"]["label"]
    unit: dict[str, Any] = {
        "doc_id": doc_id,
        "label": label,
        "run": run,
        "arm": ARM_OF[run],
        "class": sorted({t["class"] for t in att["transport"]}),
        "discarded": [],
    }

    def done(outcome: str, extra: Sequence[str] = ()) -> dict[str, Any]:
        with leg.lock:
            leg.redo_units.append({**unit, "outcome": outcome})
        _commit(leg, att, extra)
        return {"doc": label, "run": run}

    redos = 0
    while att["transport"]:
        classes = sorted({t["class"] for t in att["transport"]})
        if att["problems"]:  # a transport loss never masks another problem
            return done("void-other", [f"TRANSPORT {classes} beside another problem: no redo"])
        if leg.void:
            return done(
                "not-redone-leg-void",
                [f"TRANSPORT {classes}: not redone (the leg is already void)"],
            )
        if redos >= leg.redo_per_unit:
            return done(
                "second-transport" if redos else "no-redo-allowed",
                [
                    f"TRANSPORT {classes} after {redos} redo(s) of the unit (legr_redo.per_unit_max "
                    f"{leg.redo_per_unit}): VOID"
                ],
            )
        with leg.lock:
            over = leg.redo_used >= leg.redo_per_leg
            if not over:
                leg.redo_used += 1
                leg.redo_backing.extend(
                    {"run": run, "unit": t["unit"], "class": t["class"], "label": label}
                    for t in att["transport"]
                )
        if over:
            return done(
                "over-cap",
                [
                    f"TRANSPORT {classes}: the leg has started legr_redo.per_leg_max {leg.redo_per_leg} redos: VOID "
                    "(the controller reads the serve)"
                ],
            )
        _discard(leg, att)
        calls = att["rec"]["calls"]
        unit["discarded"].append(
            {
                "attempt": att["rec"]["attempt"],
                "class": classes,
                "calls": len(calls),
                "window_ended": sum(1 for c in calls if c.get("finish_reason") == "length"),
            }
        )
        redos += 1
        att = _attempt(leg, doc_id, run, redos + 1)
        with leg.lock:
            leg.pending_400.extend(att["pending_400"])
    r = att["rec"]
    return done("redo-void" if att["problems"] else "ceiling-cut" if r["ceiling_cut"] else "redone")


def _discard(leg: _Leg, att: Mapping[str, Any]) -> None:
    """Set a unit attempt apart (R11.2 (b)): it leaves leg.records, the run's side / raw / calls files and the run's
    ledger share; its rows go to <leg>/redo-discarded/ at the leg's end; its traceback is renamed."""
    rec = att["rec"]
    with leg.lock:
        leg.discarded.append({**rec, "redo_discarded": True})
    tb = leg.leg_dir / "tracebacks"
    for name in (f"{rec['label']}-{rec['run']}.txt", f"{rec['label']}-{rec['run']}-redo.txt"):
        if (tb / name).is_file():
            (tb / name).rename(tb / f"{rec['label']}-{rec['run']}-discarded-{rec['attempt']}.txt")
            break


def long_calls(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """R11.2 (f): the calls of :data:`LONG_CALL_MS` or more, from the leg's WHOLE gateway ledger (a discarded attempt's
    rows included), per run and per arm: ``delivered`` (outcome ok), ``lost`` (the closed transport class,
    :func:`transport_row_class`), ``other`` (any other non-ok). A call = a FINAL chat row; read from durations and
    status only, never a body. Rows of no run's purpose are not counted."""
    by_purpose = {v: k for k, v in PURPOSE.items()}
    zero = {"delivered": 0, "lost": 0, "other": 0}
    by_run: dict[str, dict[str, int]] = {run: dict(zero) for run in RUNS}
    for r in rows:
        run = by_purpose.get(str(r.get("purpose")))
        if run is None or not ("chat" in str(r.get("route") or "") and r.get("final")):
            continue
        if float(r.get("latency_ms") or 0.0) < LONG_CALL_MS:
            continue
        kind = (
            "delivered"
            if r.get("outcome") == "ok"
            else "lost"
            if transport_row_class(r)
            else "other"
        )
        by_run[run][kind] += 1
    by_arm = {
        arm: {k: sum(by_run[run][k] for run in RUNS if ARM_OF[run] == arm) for k in zero}
        for arm in ("T", "X")
    }
    return {"threshold_s": LONG_CALL_MS // 1000, "by_run": by_run, "by_arm": by_arm}


def redo_block(leg: _Leg) -> dict[str, Any]:
    """leg.json's "redo" block (R11.2 (f)): the limits, the redos started, per run and per arm the redos, the calls of
    the discarded attempts and their window-ended calls, and every unit with its class and outcome. No rule reads it."""
    units = sorted(leg.redo_units, key=lambda u: (u["run"], u["label"]))

    def tally(sel: Any) -> dict[str, int]:
        mine = [u for u in units if sel(u)]
        return {
            "redos": sum(len(u["discarded"]) for u in mine),
            "discarded_calls": sum(d["calls"] for u in mine for d in u["discarded"]),
            "discarded_window_ended": sum(d["window_ended"] for u in mine for d in u["discarded"]),
        }

    return {
        "rule": "PREREG r4 R11.2 (card 4.2 row 15): a call lost in transport (gateway 408 / no response) re-runs its "
        "(document, run) unit; the discarded attempt is in no figure",
        "per_unit_max": leg.redo_per_unit,
        "per_leg_max": leg.redo_per_leg,
        "used": leg.redo_used,
        "by_run": {run: tally(lambda u, run=run: u["run"] == run) for run in RUNS},
        "by_arm": {arm: tally(lambda u, arm=arm: u["arm"] == arm) for arm in ("T", "X")},
        "units": units,
        "backing_records": len(leg.redo_backing),
        "discarded_attempts": len(leg.discarded),
    }


def write_run_files(
    run_dir: Path, run_id: str, rows: Sequence[Mapping[str, Any]]
) -> dict[str, str]:
    """The side, raw and calls files of one run (the ONE writer: the run of record and the RS6 staging copy). A
    ceiling-cut unit gives no side and no raw row (derive never meets it); its SENT calls stay in calls.jsonl, so
    calls and the ledger agree. A redo-discarded attempt is never passed here (PREREG r4 R11.2 (b): its side, raw,
    call and ledger rows go to <leg>/redo-discarded/)."""
    from xprompt import sidefile as SF

    names = SF.file_names(run_id)
    kept = [r for r in rows if not (r["ceiling_cut"] or r.get("redo_discarded"))]
    return {
        "side": SF.write_jsonl(run_dir / names["side"], [r["side"] for r in kept]),
        "raw": SF.write_jsonl(run_dir / names["raw"], [x for r in kept for x in r["raw"]]),
        "calls": SF.write_jsonl(run_dir / names["calls"], [x for r in rows for x in r["calls"]]),
    }


def rs6_derive(
    stage: Path,
    records: Mapping[str, Sequence[Mapping[str, Any]]],
    arms: Any,
    leg_id: str,
    manifest: Path,
    runs: Sequence[str] = RUNS,
) -> list[dict[str, Any]]:
    """RS6 (rules ``s1_stops.RS6_derive``, card 4.2 row 26): ``sidefile derive``'s own code (``load_run`` +
    ``derive_rows`` on ``chunks_legr(manifest)``, as ``sidefile derive --manifest`` runs it) on the canary block's raw
    output, written by :func:`write_run_files` into ``stage`` (under local-only) and removed after the derive (its
    run.json stays). Any exception is a refusal."""
    from xprompt import sidefile as SF

    out: list[dict[str, Any]] = []
    try:
        chunks_of = SF.chunks_legr(manifest)
    except Exception as exc:  # noqa: BLE001 - any failure of derive's chunk source is RS6
        return [
            {
                "run": run,
                "arm": ARM_OF[run],
                "class": type(exc).__name__,
                "reason": f"chunks_legr: {type(exc).__name__}: {exc}"[:300],
            }
            for run in runs
        ]
    for run in runs:
        run_id = f"{leg_id}-{run}-rs6"
        d = stage / f"{LABEL[run]}"
        d.mkdir(parents=True, exist_ok=False)
        write_run_files(d, run_id, records.get(run, ()))
        arm = arms.arm(ARM_OF[run])
        rj = {
            "schema": RUN_SCHEMA,
            "run_id": run_id,
            "arm": ARM_OF[run],
            "run": run,
            "prompt_variant": arm.prompt_variant,
            "leg": "R",
            "rs6_staging": True,
            "of_record": False,
        }
        (d / "run.json").write_text(
            json.dumps(rj, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        try:
            SF.derive_rows(SF.load_run(d), chunks_of)
        except Exception as exc:  # noqa: BLE001 - a refusal or any other failure of derive is RS6
            out.append(
                {
                    "run": run,
                    "arm": ARM_OF[run],
                    "class": type(exc).__name__,
                    "reason": f"{type(exc).__name__}: {exc}"[:300],
                }
            )
        finally:
            # the staged copy is not kept: the run files of the leg hold the same rows, and a second *.calls.jsonl
            # under the run root would be counted again by the launcher's spent figure
            for kind in ("side", "raw", "calls"):
                (d / SF.file_names(run_id)[kind]).unlink(missing_ok=True)
    return out


def _ledger_rows(leg: _Leg) -> list[dict[str, Any]]:
    """The process ledger as written so far (flushed first): the seam the recovered-400 tests replace."""
    from km.common import gateway_ledger

    gateway_ledger.flush()
    return list(gateway_ledger.read(leg.leg_dir / "gateway-ledger"))


def _identity_reads(routed: Sequence[str], cfg: Any, stub: bool) -> dict[str, Any]:
    if stub:
        return {
            a: {"served_id": "stub", "root": "stub:xprompt.legr_stub", "adapter": "stub"}
            for a in routed
        }
    from km.common.serving import engine_serve_identity

    return {
        a: engine_serve_identity(a, base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)
        for a in routed
    }


LS_REPO = Path(__file__).resolve().parents[3]


def _prereg(tag: str | None, path: str | None) -> dict[str, Any] | None:
    if not tag and not path:
        return None
    if not (tag and path):
        raise LegRunRefused("--prereg-tag and --prereg-path go together")
    p = subprocess.run(
        ["git", "-C", str(LS_REPO), "show", f"{tag}:{path}"], capture_output=True, check=False
    )
    if p.returncode != 0:
        raise LegRunRefused(f"git show {tag}:{path} failed: the PREREG door path does not resolve")
    import hashlib

    return {"tag": tag, "path": path, "sha256": hashlib.sha256(p.stdout).hexdigest()}


def split_ledger(
    rows: Sequence[Mapping[str, Any]], discard: Counter[tuple[Any, ...]] | None = None
) -> dict[str, Any]:
    """The process ledger's rows split by the run clients' purposes (pure): ``{"lines": {run: {day: [json]}},
    "by_run": counts, "rows": n, "stray_chat_rows": chat rows of no run's purpose}`` (a stray chat row voids).
    ``discard`` (PREREG r4 R11.2 (b)): the fingerprints (:func:`row_fingerprint`) of the rows a redo-discarded
    attempt wrote, matched one to one: they leave the run's share for ``discarded_lines`` (the leg's whole ledger
    keeps every row: the call door and the void checks read it)."""
    by_purpose = {v: k for k, v in PURPOSE.items()}
    counts: Counter[str] = Counter()
    gone: Counter[str] = Counter()
    pool: Counter[tuple[Any, ...]] = Counter(discard or {})
    stray = 0
    per: dict[str, dict[str, list[str]]] = {run: {} for run in RUNS}
    out: dict[str, list[str]] = {}
    for r in rows:
        run = by_purpose.get(str(r.get("purpose")))
        if run is None:
            if "chat" in str(r.get("route") or ""):
                stray += 1
            continue
        line = json.dumps(dict(r), sort_keys=True, ensure_ascii=False)
        fp = row_fingerprint(r)
        if pool[fp] > 0:
            pool[fp] -= 1
            out.setdefault(run, []).append(line)
            gone[run] += 1
            continue
        day = str(r.get("ts") or "")[:10] or "unknown"
        per[run].setdefault(day, []).append(line)
        counts[run] += 1
    return {
        "lines": per,
        "by_run": dict(counts),
        "rows": len(rows),
        "stray_chat_rows": stray,
        "discarded_lines": out,
        "discarded_by_run": dict(gone),
        "discard_unmatched": sum(pool.values()),
    }


def write_split(split: Mapping[str, Any], run_dirs: Mapping[str, Path]) -> None:
    """Each run's share of the ledger as ``<run dir>/gateway-ledger/<day>/legr-split.jsonl`` (gateway_ledger.read's
    layout, so a reader reads a run's own rows)."""
    for run, days in split["lines"].items():
        for day, lines in days.items():
            p = run_dirs[run] / "gateway-ledger" / day
            p.mkdir(parents=True, exist_ok=True)
            (p / "legr-split.jsonl").write_text("".join(x + "\n" for x in lines), encoding="utf-8")


def runs_of(arg: str | None) -> tuple[str, ...]:
    """``--runs``: a comma list of :data:`RUNS` (each at most once), returned in RUNS order; None = all three."""
    if arg is None:
        return RUNS
    got = [x.strip() for x in str(arg).split(",") if x.strip()]
    bad = sorted(set(got) - set(RUNS))
    if not got or bad or len(got) != len(set(got)):
        raise LegRunRefused(f"--runs {arg!r}: a comma list of {list(RUNS)}, each at most once")
    return tuple(r for r in RUNS if r in got)


def cmd_run(a: Any) -> int:  # noqa: C901, PLR0912, PLR0915 - one linear driver, its steps in order
    import tomllib

    from passrecall.capture import _capture_off
    from xc2 import run as xr

    from km.common import gateway_ledger
    from km.common.bounded_run import bounded_run
    from km.common.config import load_config
    from xprompt import arms as xarms
    from xprompt import sidefile as SF
    from xprompt.legr_stub import LegrStub

    stub_mode = a.dry_run
    saved_env = {k: os.environ.get(k) for k in ("KM_GATEWAY_LEDGER_DIR", "KM_TOML")}
    try:
        rules_bytes = Path(
            a.rules
        ).read_bytes()  # read once: the parsed bytes are the stamped bytes (RV1 m8)
        rules = json.loads(rules_bytes.decode("utf-8"))
        option_b_door(rules)
        legr = LS.load(Path(a.manifest), rules_path=Path(a.rules))
        size_min = size_mins(legr, rules)  # CN-10, read before any call
        deployed = _deployed(a.deployed_toml)
        km_toml = os.environ.get("KM_TOML")
        if km_toml and Path(km_toml).resolve() != deployed:
            raise LegRunRefused(f"KM_TOML is set to {km_toml}, not the deployed km.toml {deployed}")
        if not stub_mode and xr.tree_state(LS_REPO).get("dirty") is not False:
            raise LegRunRefused(
                f"the tool tree {LS_REPO} is dirty or unreadable: a live leg runs committed code"
            )
        deployed_doc = tomllib.loads(deployed.read_text(encoding="utf-8"))
        from km.claims import unit_extract as ue
        from km.claims.extract import _ext_cfg

        if ue.unit_mode(_ext_cfg(deployed_doc)) is None:
            raise LegRunRefused(
                "the deployed km.toml has the unit-indexed mode off (the variant is of that mode)"
            )
        try:
            arms = xarms.load(Path(a.arm_file))
        except Exception as exc:  # noqa: BLE001 - the arm file's own refusal, quoted
            raise LegRunRefused(f"the arm file refuses: {exc}") from exc
        arm_problems = arms.check(deployed)
        if arm_problems:
            raise LegRunRefused(
                "the arm file does not hash under the deployed km.toml: "
                + "; ".join(arm_problems[:5])
            )
        profile = xr.extraction_profile(deployed_doc)
        runs = runs_of(getattr(a, "runs", None))
        ref_paths = list(getattr(a, "reference_identity", None) or ())
        if runs != RUNS and not stub_mode and not ref_paths:
            raise LegRunRefused(
                f"--runs {','.join(runs)} live: state --reference-identity (the run.json / leg.json of the T and X "
                "runs this subset is read beside): its start identity must equal theirs (PLANE.24, EVAL.28)"
            )
        try:
            refs = [xr.load_reference_identity(Path(r)) for r in ref_paths]
        except xr.Refusal as exc:
            raise LegRunRefused(str(exc)) from exc
        waived_by = getattr(a, "ceiling_waived_by", None)
        if waived_by is not None and not xr.RULING_RE.match(str(waived_by)):
            raise LegRunRefused(f"--ceiling-waived-by {waived_by!r}: a ruling id (R-<session>-<n>)")
        print_only = sorted(set(getattr(a, "canary_print_only", None) or ()))
        if set(print_only) - set(PRINT_ONLY_RULES):
            raise LegRunRefused(
                f"--canary-print-only {print_only}: only {list(PRINT_ONLY_RULES)} (DESIGN-XC3 1.5)"
            )
        routed, width = _width(deployed_doc, a.arrangement)
        size = sizing(legr, rules, width, runs)
        prereg = _prereg(getattr(a, "prereg_tag", None), getattr(a, "prereg_path", None))
        limit = a.limit_docs
        if limit is not None and not 1 <= int(limit) <= len(legr.order["canary"]):
            raise LegRunRefused(
                f"--limit-docs {limit}: 1 .. {len(legr.order['canary'])} (the canary documents)"
            )
        # the RUNTIME call door (card 4.2 row 25) and RS6 (row 26) read their rules; the door's count starts at what
        # the test already spent at this serve (the launcher's `spent`: L5, Leg S, a voided leg)
        cc = rules.get("call_ceiling") or {}
        missing = [
            k
            for k, v in (
                ("call_ceiling.runtime", cc.get("runtime")),
                ("call_ceiling.approved_calls", cc.get("approved_calls")),
                ("s1_stops.RS6_derive", (rules.get("s1_stops") or {}).get("RS6_derive")),
            )
            if not v
        ]
        if missing:
            raise LegRunRefused(
                f"the rules data carries no {missing}: the runtime door and RS6 cannot be read"
            )
        spent = getattr(a, "spent", None)
        if spent is None and not stub_mode:
            raise LegRunRefused(
                "a live leg states --spent (the gateway-ledger rows this test already made at this serve: "
                "xb2_launch.sh spent); the runtime call door counts from it"
            )
        spent = int(spent or 0)
        redo_per_unit, redo_per_leg = redo_limits_of(rules)  # PREREG r4: read before any call
        if spent < 0 or (spent >= int(cc["approved_calls"]) and waived_by is None):
            raise LegRunRefused(
                f"--spent {spent}: 0 .. {int(cc['approved_calls']) - 1} (approved_calls)"
            )
        run_docs = list(legr.order["canary"])[: int(limit) if limit is not None else None]
        if limit is None and not a.canary_only:
            run_docs += list(legr.order["main"])
        door = leg_door(legr, rules, run_docs, spent, runs)
        print(
            f"LEGR RUN CALL-DOOR leg_worst={door['leg_worst']} (documents {door['documents']}, chunks {door['chunks']} "
            f"x runs {door['runs']} x {door['rate']}) spent={door['spent']} projected={door['projected']} "
            f"approved={door['approved']} {'WITHIN' if door['ok'] else 'OVER'}"
            + (f" WAIVED by {waived_by} (counted, no call refused)" if waived_by else ""),
            flush=True,
        )
        if not door["ok"] and waived_by is None:
            raise LegRunRefused(
                f"the call door: this leg's worst case {door['leg_worst']} + spent {spent} = {door['projected']} "
                f"> {door['approved']} approved (R-146-18)"
            )
        out = Path(a.out).resolve()
        leg_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
        leg_dir = out / "local-only" / "R" / leg_id
        run_dirs = {run: out / "local-only" / LABEL[run] / f"{leg_id}-{run}" for run in runs}
        for p in (leg_dir, *run_dirs.values()):
            if p.exists():
                raise LegRunRefused(f"{p} exists: a run directory is never overwritten")
        cfg = load_config(toml_path=deployed)
        cfg = _capture_off(dataclasses.replace(cfg, database_url=None))
        if not stub_mode:
            probs = xr.env_problems(
                os.environ,
                cfg.dispatch_url,
                True,
                str((deployed_doc.get("system") or {}).get("phase") or "ingestion"),
            )
            if probs:
                raise LegRunRefused("; ".join(probs))
        ident_start = _identity_reads(routed, cfg, bool(stub_mode))
        unread = [al for al, v in ident_start.items() if not (v or {}).get("root")]
        if unread:
            raise LegRunRefused(f"engine identity unreadable for {unread} (PLANE.24): NO READING")
        if not stub_mode:
            short = {
                al: (v or {}).get("max_model_len")
                for al, v in ident_start.items()
                if not isinstance((v or {}).get("max_model_len"), int)
                or int(v["max_model_len"]) < int(profile["context_window_tokens"])
            }
            if short:
                raise LegRunRefused(
                    f"WINDOW: engine max_model_len {short} unread or below the deployed context window "
                    f"{profile['context_window_tokens']}"
                )
        identity_reference: list[dict[str, Any]] | None = None
        if refs:
            # R-146-46 candidate runs: the start identity equals the T / X runs' (every compared field printed)
            same, ref_lines, identity_reference = xr.reference_identity_reading(
                refs, ident_start, routed, "LEGR"
            )
            for line in ref_lines:
                print(line, flush=True)
            if not same:
                raise LegRunRefused(
                    "IDENTITY: the engine identity read at the start differs from the reference runs' (every "
                    "compared field printed above): no call made; the controller rules (PLANE.24, EVAL.28)"
                )
    except (LS.LegRRefused, LegRunRefused) as exc:
        print(f"LEGR RUN REFUSED {exc}", flush=True)
        return 2
    # ---------------------------------------------------------------- from here calls may be made
    for p in (leg_dir, *run_dirs.values()):
        p.mkdir(parents=True)
    os.chmod(out / "local-only", 0o700)
    os.environ["KM_GATEWAY_LEDGER_DIR"] = str(leg_dir / "gateway-ledger")
    os.environ["KM_TOML"] = str(
        deployed
    )  # every in-process reader reads the deployed km.toml (as S0, L3)
    budget = CallBudget(int(cc["approved_calls"]), spent, waived_by=waived_by)
    attrib: list[
        tuple[Any, ...]
    ] = []  # (ledger row fingerprint, unit attempt) of every row a unit call wrote
    restore_ledger = counting_ledger(budget, attrib)
    try:
        gateway_ledger.reset()
        xr.install_no_db_guard()
        xr.DB_GUARD["attempts"] = 0
        gate = BudgetGate(int(size["cap"]), budget)
        if stub_mode:
            stub = LegrStub(stub_mode, endpoint=routed[0])
            clients: dict[str, Any] = dict.fromkeys(runs, stub)
            adapter = "stub"
        else:
            from km.common.llm import LLMClient

            stub = None
            clients = {run: LLMClient(cfg, purpose=PURPOSE[run]) for run in runs}
            adapter = "live"
        leg = _Leg(
            legr=legr,
            arms=arms,
            cfg=cfg,
            clients=clients,
            gate=gate,
            routed=routed,
            adapter=adapter,
            require_engine=not stub_mode,
            claim_stamp=str(profile["claim_stamp"]),
            leg_dir=leg_dir,
            redo_per_unit=redo_per_unit,
            redo_per_leg=redo_per_leg,
            live_files={run: journal_paths(leg_dir, run) for run in runs},
        )
        (leg_dir / "journal").mkdir()
        started = datetime.now(UTC).isoformat(timespec="seconds")
        identity_reads: list[dict[str, Any]] = [{"at": "start", "identity": ident_start}]
        fanout: list[dict[str, Any]] = []
        print(
            f"LEGR RUN leg={leg_id} adapter={adapter} cap={size['cap']} k_docs={size['k_docs']} "
            f"p25_batches={size['p25_batches']} documents={len(legr.documents)} limit_docs={limit} "
            f"runs={','.join(runs)} prompt_variant={arms.arm('X').prompt_variant}",
            flush=True,
        )

        def boundary(at: str) -> bool:
            ident = _identity_reads(routed, cfg, bool(stub_mode))
            identity_reads.append({"at": at, "identity": ident})
            moved, detail = xr.identity_moved(ident_start, ident)
            if moved:
                leg.add_void(f"IDENTITY moved or unread at {at}: {detail}")
            if xr.DB_GUARD[
                "attempts"
            ]:  # e.g. a degradation writer on the prepare path: surfaced at the boundary
                leg.add_void(
                    f"{xr.DB_GUARD['attempts']} database connection attempt(s) by {at} (the run opens none)"
                )
            problems, _backed = reconcile_400(
                _ledger_rows(leg), leg.pending_400, routed, not stub_mode, leg.redo_backing
            )
            for (
                p
            ) in problems:  # a serve failing calls stops at the next boundary, not at the leg's end
                leg.add_void(f"LEDGER {p}")
            return not moved

        # ---- the canary block: each document's T1, X, T2 one after another, the documents side by side
        canary = list(legr.order["canary"])[: int(limit) if limit is not None else None]
        t0 = time.monotonic()

        def halt() -> bool:
            return bool(leg.void) or budget.reached

        def canary_unit(doc_id: str) -> dict[str, Any]:
            for run in runs:
                if halt():
                    break
                _one(leg, doc_id, run)
            return {"doc": legr.label(doc_id)}

        log: list[dict[str, Any]] = []
        stats = bounded_run(
            canary,
            canary_unit,
            k=min(int(size["k_docs"]), len(canary)),
            log_append=log.append,
            decided_ids=set,
            should_halt=halt,
            unit_id=lambda d: legr.label(d),
        )
        fanout.append({"block": "canary", **stats.as_dict()})
        canary_s = max(1e-9, time.monotonic() - t0)
        for r in log:
            if r.get("error"):
                leg.add_void(f"unit {r.get('unit_id')}: {r['error']}")
        boundary("canary-end")
        recs = [
            leg.records[(d, run)]
            for d in canary
            for run in runs
            if (d, run) in leg.records and not leg.records[(d, run)]["ceiling_cut"]
        ]
        # RS6: derive meets the canary block's (and so L5's) real raw output BEFORE the main block spends (EVAL.32)
        derive_refusals = rs6_derive(
            leg_dir / "rs6-derive",
            {
                run: [leg.records[(d, run)] for d in canary if (d, run) in leg.records]
                for run in runs
            },
            arms,
            leg_id,
            Path(a.manifest).resolve(),
            runs,
        )
        reading = canary_reading(recs, rules["s1_stops"], leg="R", derive_refusals=derive_refusals)
        if leg.void and reading["verdict"] == "OK":
            reading["verdict"] = "VOID"
        for line in canary_lines(reading):
            print(line, flush=True)
        canary_tokens = sum(int(c.get("completion_tokens") or 0) for r in recs for c in r["calls"])
        canary_chunk_runs = sum(len(r["side"]["chunks"]) for r in recs)
        main_docs = [] if (limit is not None or a.canary_only) else list(legr.order["main"])
        remaining = sum(int(legr.entry(d)["n_chunks"]) for d in main_docs) * len(runs)
        rate = canary_tokens / canary_s
        eta_min = (
            (remaining * (canary_tokens / max(1, canary_chunk_runs)) / rate / 60)
            if rate > 0
            else None
        )
        rate_read = {
            "canary_completion_tokens": canary_tokens,
            "canary_wall_s": round(canary_s, 1),
            "tokens_per_s": round(rate, 1),
            "remaining_chunk_runs": remaining,
            "eta_main_min": None if eta_min is None else round(eta_min, 1),
        }
        print(
            f"LEGR RATE {json.dumps(rate_read, sort_keys=True)} (information, never a cap)",
            flush=True,
        )
        stopped = reading["verdict"] != "OK"
        printed_only = None
        fired = {r for t in reading["trips"] for r in t["rules"]}
        if stopped and print_only and reading["verdict"] != "VOID" and fired <= set(print_only):
            # DESIGN-XC3 1.5 / CD-3 (R-146-46 (3): no automatic threshold on a prompt): an RS5-only trip is printed
            # and counted; any other rule stops as before
            printed_only = {"rules": print_only, "trips": list(reading["trips"])}
            stopped = False
            print(
                f"LEGR CANARY PRINT-ONLY {','.join(print_only)}: the canary tripped only {sorted(fired)} "
                f"({reading['verdict']}); the main block runs (leg.json canary_print_only)",
                flush=True,
            )
        # ---- the main block: three sweeps (one run: ONE block), one bounded_run a block, an identity read at each
        # boundary
        if not stopped and main_docs:
            if stub is not None and stub.mode in ("late", "late-rel", "runaway"):
                stub.degraded = True  # these known-bads degrade only after a clean canary
            sweeps = legr.order["sweeps"]
            if len(runs) == 1:
                blocks = [("main", [(d, run) for sw in sweeps for d, run in sw if run in runs])]
            else:
                blocks = [
                    (f"sweep-{s}", [(d, run) for d, run in sw if run in runs])
                    for s, sw in enumerate(sweeps)
                ]
            for block, units in blocks:
                if halt():
                    break
                slog: list[dict[str, Any]] = []
                st = bounded_run(
                    units,
                    lambda u: _one(leg, u[0], u[1]),
                    k=int(size["k_docs"]),
                    log_append=slog.append,
                    decided_ids=set,
                    should_halt=halt,
                    unit_id=lambda u: f"{legr.label(u[0])}#{u[1]}",
                )
                fanout.append({"block": block, **st.as_dict()})
                for r in slog:
                    if r.get("error"):
                        leg.add_void(f"unit {r.get('unit_id')}: {r['error']}")
                boundary(f"{block}-end")
                print(
                    f"LEGR {block.replace('-', ' ').upper()} units={len(units)} void={bool(leg.void)}",
                    flush=True,
                )
        finished = datetime.now(UTC).isoformat(timespec="seconds")
        ledger_rows = _ledger_rows(leg)
        problems_400, backed_400 = reconcile_400(
            ledger_rows, leg.pending_400, routed, not stub_mode, leg.redo_backing
        )
        backed_transport = len(match_transport(ledger_rows, leg.redo_backing)[0])
        for p in sorted(set(problems_400)):
            leg.add_void(f"LEDGER {p}")
        if xr.DB_GUARD["attempts"]:
            leg.add_void(
                f"{xr.DB_GUARD['attempts']} database connection attempt(s) (the run opens none)"
            )
        gone_keys = {(r["doc_id"], r["run"], r["attempt"]) for r in leg.discarded}
        split = split_ledger(ledger_rows, Counter(fp for fp, key in attrib if key in gone_keys))
        if split[
            "discard_unmatched"
        ]:  # a discarded attempt's row left in a run's share would enter M10 (R11.2 (b))
            leg.add_void(
                f"LEDGER {split['discard_unmatched']} row(s) a redo-discarded attempt wrote are not in the ledger read"
            )
        if split["stray_chat_rows"]:
            leg.add_void(f"LEDGER {split['stray_chat_rows']} chat row(s) of no run's purpose")
        # ---- outcomes
        ran = canary + main_docs
        raised: dict[str, dict[str, str]] = {}
        for (d, run), r in leg.records.items():
            if r["raised"]:
                raised.setdefault(legr.label(d), {})[run] = r["raised"]
        x_only = sorted(lbl for lbl, runs in raised.items() if set(runs) == {"X"})
        complete: Counter[str] = Counter()
        for d in ran:
            if all(
                (d, run) in leg.records
                and not leg.records[(d, run)]["raised"]
                and not leg.records[(d, run)]["ceiling_cut"]
                for run in runs
            ):
                complete[legr.entry(d)["language"]] += 1
        langs = list(legr.block["languages.all"])
        # the size rule reads a FULL leg only (a stopped canary or a limited run is no reading of size)
        under = (
            sorted(lang for lang in langs if complete.get(lang, 0) < size_min[lang])
            if main_docs and not stopped
            else []
        )
        void = bool(leg.void)
        of_record = (
            adapter == "live" and limit is None and not a.canary_only and not void and not stopped
        )
        if void:
            verdict = "VOID"
        elif stopped:
            verdict = f"CANARY-{reading['verdict']}"
        elif (limit is not None or a.canary_only) and budget.reached:
            verdict = "CANARY-ONLY-INCOMPLETE"  # the ceiling cut a limited run (L5): never a passing canary, rc 3
        elif limit is not None or a.canary_only:
            verdict = "CANARY-ONLY-DONE"
        elif under:
            verdict = "NO-READING-UNDER-SIZE"
        else:
            verdict = "DONE"
        launch = {
            "deployed_toml": {
                "path": str(deployed),
                "sha256": LD.sha256_bytes(deployed.read_bytes()),
            },
            "lane_head": xr.git_head(LS_REPO),
            "tool_tree": xr.tree_state(LS_REPO),
            "prereg": prereg,
        }
        order_ids = [d for d in ran]
        common = {
            "leg": "R",
            "leg_id": leg_id,
            "leg_dir": str(leg_dir),
            "adapter": adapter,
            "of_record": of_record,
            "void": void,
            "void_reasons": sorted(set(leg.void))[:200],
            "limit_units": None,
            "limit_docs": limit,
            "canary_only": bool(a.canary_only),
            "verdict": verdict,
            "manifest": {"path": str(Path(a.manifest).resolve()), "sha256": legr.manifest_sha256},
            "draw_block_sha256": legr.manifest["draw_block_sha256"],
            "rules": {
                "path": str(Path(a.rules).resolve()),
                "sha256": LD.sha256_bytes(rules_bytes),
            },
            "arm_file": {"path": str(Path(a.arm_file).resolve()), "sha256": arms.sha256},
            "routed_aliases": list(routed),
            "width": {
                "k": size["cap"],
                "k_source": size["cap_source"],
                "caps": size["caps"],
                "k_docs": size["k_docs"],
                "p25_batches": size["p25_batches"],
                "arrangement": width,
            },
            "peak_in_flight_requests": gate.peak,
            "fanout": fanout,
            "identity_start": ident_start,
            "identity_end": identity_reads[-1]["identity"],
            "identity_reads": identity_reads,
            "launch_stamp": launch,
            "started": started,
            "finished": finished,
            "documents": [legr.label(d) for d in order_ids],
            "db_connect_attempts": xr.DB_GUARD["attempts"],
            "context_window_tokens": profile["context_window_tokens"],
            "claim_stamp": profile["claim_stamp"],
            "runs": list(runs),
            "identity_reference": identity_reference,
            "ceiling_waived_by": waived_by,
            "canary_print_only": printed_only,
        }
        n_calls: dict[str, int] = {}
        for run in runs:
            run_id = f"{leg_id}-{run}"
            names = SF.file_names(run_id)
            rows = [leg.records[(d, run)] for d in order_ids if (d, run) in leg.records]
            gone = [
                r for r in leg.discarded if r["run"] == run
            ]  # PREREG r4: redo-discarded attempts
            shas = write_run_files(run_dirs[run], run_id, rows)
            if gone:  # R11.2 (b): set apart, in no figure (side, raw, calls and the ledger rows they wrote)
                ddir = leg_dir / "redo-discarded"
                ddir.mkdir(exist_ok=True)
                SF.write_jsonl(ddir / f"{run}-side.jsonl", [r["side"] for r in gone])
                SF.write_jsonl(ddir / f"{run}-raw.jsonl", [x for r in gone for x in r["raw"]])
                SF.write_jsonl(
                    ddir / f"{run}-call-rows.jsonl", [x for r in gone for x in r["calls"]]
                )
                (ddir / f"{run}-ledger-rows.jsonl").write_text(
                    "".join(x + "\n" for x in split["discarded_lines"].get(run, [])),
                    encoding="utf-8",
                )
            cut_rows = [r for r in rows if r["ceiling_cut"]]
            if cut_rows:  # kept, never a unit of the run (card 4.2 row 25: the leg ends incomplete)
                cdir = leg_dir / "ceiling-cut"
                cdir.mkdir(exist_ok=True)
                SF.write_jsonl(cdir / f"{run}-side.jsonl", [r["side"] for r in cut_rows])
                SF.write_jsonl(cdir / f"{run}-raw.jsonl", [x for r in cut_rows for x in r["raw"]])
            n_calls[run] = sum(len(r["calls"]) for r in rows)
            arm = arms.arm(ARM_OF[run])
            rj = {
                "schema": RUN_SCHEMA,
                "run_id": run_id,
                "arm": ARM_OF[run],
                "run": run,
                "prompt_variant": arm.prompt_variant,
                "arm_file_sha256": arms.sha256,
                **common,
                "units": len(rows) - len(cut_rows),
                "ceiling_cut_units": [legr.label(r["doc_id"]) for r in cut_rows],
                "redo_discarded_units": [legr.label(r["doc_id"]) for r in gone],
                "calls": n_calls[run],
                "raised": {legr.label(r["doc_id"]): r["raised"] for r in rows if r["raised"]},
                "gateway_ledger": {
                    "dir": str(run_dirs[run] / "gateway-ledger"),
                    "purpose": PURPOSE[run],
                    "rows": split["by_run"].get(run, 0),
                    "leg_ledger": str(leg_dir / "gateway-ledger"),
                },
                "files": {k: names[k] for k in ("side", "raw", "calls", "derived")},
                "sha256": shas,
            }
            (run_dirs[run] / "run.json").write_text(
                json.dumps(rj, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
            )
            if void:
                (run_dirs[run] / "VOID").write_text(
                    "NO READING: this leg is VOID; see run.json void_reasons\n", encoding="utf-8"
                )
        split_error = None
        try:  # after every run file is on disk: a failure here loses no raw answer
            write_split(split, run_dirs)
        except OSError as exc:
            split_error = type(exc).__name__
            print(
                f"LEGR LEDGER-SPLIT FAILED {split_error}: the leg ledger stays whole in {leg_dir}",
                flush=True,
            )
        ledger_counts = {
            k: v for k, v in split.items() if k not in ("lines", "discarded_lines")
        } | {
            "split_error": split_error,
            "recovered_400_backed": backed_400,
            "recovered_400_candidates": len(leg.pending_400),
        }
        leg_json = {
            "schema": LEG_SCHEMA,
            **common,
            "run_dirs": {run: str(p) for run, p in run_dirs.items()},
            "canary_doc_ids": canary,
            "canary_reading": reading,
            "rate_read": rate_read,
            "raised_by_document": raised,
            "x_only_raises_N10": x_only,
            "complete_documents": dict(sorted(complete.items())),
            "legr_size_min": size_min,
            "under_size_N3": under,
            "calls": n_calls,
            "ledger": ledger_counts,
            "sizing": size,
            "redo": redo_block(leg) | {"ledger_backed_rows": backed_transport},
            "long_calls": long_calls(ledger_rows),
            "call_ceiling": budget.as_dict()
            | {
                # beside "used": the process ledger's own count (a live mismatch shows at the first L5)
                "ledger_final_chat_rows": sum(
                    1 for r in ledger_rows if r.get("final") and "chat" in str(r.get("route") or "")
                ),
                "ceiling_cut_units": sorted(
                    f"{legr.label(d)}#{run}"
                    for (d, run), r in leg.records.items()
                    if r["ceiling_cut"]
                ),
                "rs6_staging": str(leg_dir / "rs6-derive"),
            },
        }
        (leg_dir / "leg.json").write_text(
            json.dumps(leg_json, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
        )
        print(
            f"LEGR RUN DONE leg={leg_id} verdict={verdict} void={void} calls={json.dumps(n_calls, sort_keys=True)} "
            f"raised={sum(len(v) for v in raised.values())} x_only={len(x_only)} under_size={under} "
            f"peak={gate.peak} dir={leg_dir}",
            flush=True,
        )
        for reason in sorted(set(leg.void))[:20]:
            print(f"LEGR VOID {reason}", flush=True)
        rb = leg_json["redo"]
        print(
            f"LEGR REDO used={rb['used']} per_unit_max={rb['per_unit_max']} per_leg_max={rb['per_leg_max']} "
            f"by_run={json.dumps(rb['by_run'], sort_keys=True)} "
            f"by_arm={json.dumps(rb['by_arm'], sort_keys=True)} outcomes="
            f"{json.dumps(dict(Counter(u['outcome'] for u in rb['units'])), sort_keys=True)} "
            f"ledger_backed_rows={rb['ledger_backed_rows']} (PREREG r4, card 4.2 row 15)",
            flush=True,
        )
        lc = leg_json["long_calls"]
        print(
            f"LEGR LONG calls of {lc['threshold_s']} s or more (the leg's gateway ledger; R11.2 (f), no rule reads "
            f"them): by_run={json.dumps(lc['by_run'], sort_keys=True)} by_arm={json.dumps(lc['by_arm'], sort_keys=True)}",
            flush=True,
        )
        if budget.reached:
            # OWN.01: the owner gets the count (card 4.2 row 25); the size rule above decided the verdict
            cut_n = sum(1 for r in leg.records.values() if r["ceiling_cut"])
            print(
                f"LEGR CALL-CEILING REACHED total={budget.spent + budget.used} (spent {budget.spent} + this leg "
                f"{budget.used} ledger rows) approved={budget.approved} refused_calls={budget.refused} "
                f"overshoot={max(0, budget.spent + budget.used - budget.approved)} (CI-10 empty-length second requests "
                f"{budget.extra_rows}) "
                f"cut_units={cut_n}: no new unit was launched, in-flight calls finished, the leg ended incomplete "
                f"(verdict {verdict}: the size rule decides)",
                flush=True,
            )
        if verdict in ("DONE", "CANARY-ONLY-DONE"):
            return 0
        return 3
    finally:
        restore_ledger()
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
