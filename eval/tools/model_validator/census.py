"""E6 validator — Tier 3 census + diff (Task 9, design §2.5).

Tier 3 is the integration mini-ingest: `scripts/e6/run-arm.sh` drains 15 documents through the
whole pipeline into the THROWAWAY database `km_e6`, and this module turns the resulting database
into ``census.json`` — the per-document and pooled counts a swap decision needs — and diffs a
candidate's census against the incumbent's same-document baseline.

Three things make this safe to run and honest to read:

* **The DSN guard.** ``census`` refuses any database that is not in ``allow_db`` (default
  `ALLOW_DB`, i.e. ``("km_e6",)``) — and then asks the SERVER, refusing a connection whose
  ``current_database()`` disagrees with the name the DSN claims (OI-316, landed W8-2 step 6:
  the allow-list is PINNED, in one place that the integration test reads rather than copies,
  and the DERIVED half is the run-time assertion). Pointed at production ``km`` these aggregates
  are exactly the unbounded ad-hoc cost OI-201 forbids at corpus scale, and a census of ``km``
  recorded as an arm's result would be a fabricated measurement. ``--allow-db km_test``
  (`ALLOW_DB_WITH_TEST`) exists for the integration test alone.
* **Bounded reads.** Every statement runs inside one transaction under
  ``SET LOCAL statement_timeout = '30s'`` with a conservative ``work_mem``. On a 15-document
  database the aggregates are trivial; the timeout is the mechanism that keeps them so if the
  guard is ever widened.
* **Pinned column names.** ``COLUMNS`` records every table/column this module reads with the
  migration that introduced it (`[m9]`), all verified by ``grep -n`` over ``migrations/*.sql``.
  A schema change that renames one of them breaks the census loudly rather than silently
  producing a zero that reads as "the candidate emitted no advisory claims".

**Tensions are censused BY TYPE and PER DOCUMENT** (round 1b `[M8][N1][V15][W17]`). The pooled
``tensions.open``/``tensions.dismissed`` pair is a mixed bag: window 1 read 96 open for the
candidate against 28 for the incumbent, of which 86 were ``scope_mismatch`` and 94 of the 96 sat
on ONE ``html/de`` results page — i.e. the scope machinery WORKING, not 96 contradictions. Only
typed counts compare. ``km.tension_type`` is PARSED from ``migrations/0001_initial_schema.sql``
rather than retyped (``TENSION_TYPES``), the per-document attribution goes through
``pole_claims -> km.claims.doc_id`` (``km.tensions`` has no ``doc_id``), and every typed count
reaches ``diff`` as a METRIC — never a flag, because ``[verdict].tier3_flag_blocks_swap`` makes
every tier-3 flag decide the window and the typed counts' direction is OPEN (owner ruling D8,
session 70).

What the diff FLAGS (not gates — the scorecard gates, the owner rules):

* ``failed_jobs`` — any failed/blocked job in the candidate's drain. ``run-arm.sh`` already exits
  4 on one, so a census carrying failures means the arm was re-read after a stop.
* ``dispatch_alerts`` — any ``DISPATCH_*`` condition observed during the arm.
  ``DISPATCH_ENGINE_MISMATCH`` in particular means the dispatcher pinned to affinity mid-arm,
  which changes placement and therefore the measurement.
* ``advisory_rate`` moving by more than 0.05 absolute. The advisory rate is the strata-gate
  machinery's visible output; a candidate that shifts it has changed what the system will TRUST,
  which is a bigger claim than a count delta.

Every flag is ALSO emitted in ``flag_records`` as ``{kind, side, text}`` `[M6]`. The scorecard
has PRE-REGISTERED bars for two of these kinds (``[tier3].failed_jobs_max`` and
``advisory_rate_delta_max``) and the thresholds in THIS module are its own constants, which the
bars sha does not cover; without the kind it could not tell a flag it has a bar for from one it
does not, and the constant silently outranked the bar. The kind also separates an INCUMBENT-side
finding from a candidate-side one: a baseline with failed jobs is an unsound BASELINE, which
withholds the verdict rather than condemning the candidate.

**Where the dispatch alerts come from, and why not from this database.** The arm runs against the
PRODUCTION ``km-dispatch.service``. Its audit mirror opens its own engine through
``dstatus.dispatch_engine(cfg)`` — i.e. against ``KM_DATABASE_URL``, production ``km`` — and
writes every ``dispatch.alert`` row there (``km/dispatch/server.py:384-388``). ``km_e6`` therefore
NEVER receives one, and a census that counted ``km_e6``'s alert rows carried a flag that could not
fire. ``run-arm.sh`` instead snapshots ``GET /status`` at SUBMITTED and at DRAINED into
``tier3/dispatch-status-{start,end}.json``, and :func:`dispatch_alerts_from_status` derives the
three alert kinds from that pair (``dispatch_alerts_source: "status-snapshots"``). The in-``km_e6``
alert-row count is still taken, as ``audit_rows`` — it must be 0, and its being anything else
would mean a dispatcher was pointed at the throwaway database.

**OI-286** adds a per-poll latch on top of that pair (``tier3/dispatch-status-latched.json``), so
the label reads ``status-snapshots+latch`` (``latch`` with no readable pair,
``…-after-corruption`` when the latch had to be restarted mid-drain). The counts and the keys are
unchanged — an unlatched arm censuses exactly as it did — and because a latched arm and an
unlatched one are NOT sampled alike, :func:`diff` flags the pair as ``dispatch_alerts_coverage``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from km.dispatch.status import ACTION_ALERT
from model_validator import REPO_ROOT
from model_validator.arms import load_arm, stamp
from model_validator.common import (
    DEFAULT_WINDOW,
    WINDOWS,
    RunPaths,
    utc_now,
    write_json,
)

__all__ = [
    "ALLOW_DB",
    "ALLOW_DB_WITH_TEST",
    "CensusRefused",
    "LatchCorrupt",
    "TENSION_TYPES",
    "TENSION_TYPE_NOTES",
    "assert_arm_not_interrupted",
    "census",
    "diff",
    "dispatch_alerts_from_status",
    "latch_update",
    "read_dispatch_latch",
    "read_dispatch_snapshots",
    "read_latch_file",
]

#: Every table/column this module reads, with the migration that introduced it. Verified by
#: `grep -n` over migrations/*.sql (build plan [m9]) — nothing here is remembered.
COLUMNS: dict[str, str] = {
    # 0001_initial_schema.sql:45-60
    "documents": "km.documents (doc_id, sha256, source_type, language, status, ingested_at)",
    # 0001_initial_schema.sql:78-85 — region-level quarantine; status is km.doc_status
    "doc_regions": "km.doc_regions (doc_id, status, quarantine_code)",
    # 0001_initial_schema.sql:100-115
    "chunks": "km.chunks (chunk_id, doc_id)",
    # 0001_initial_schema.sql:214-241 — `advisory boolean NOT NULL DEFAULT false` is :241.
    # `advisory_reason` is deliberately NOT listed: this module never reads it, and a pin is a
    # record of what IS read (a listed-but-unread column makes the pin unfalsifiable).
    "claims": "km.claims (claim_id, doc_id, entity_id, advisory)",
    # 0014_saturation_identity_telemetry.sql:39 — ADD COLUMN sighting_votes smallint
    "claims.sighting_votes": "km.claims.sighting_votes (nullable smallint)",
    # 0001_initial_schema.sql:149-163
    "entities": "km.entities (entity_id)",
    # 0001_initial_schema.sql:277-292 — status km.tension_status, dismissed_spurious boolean.
    # `ttype` (km.tension_type) and `pole_claims` (text[] of claim_ids) are read by the TYPED,
    # per-document census `[M8][V15]`: pole_claims is the only route from a tension to a
    # document (km.tensions carries no doc_id), via km.claims.claim_id -> claims.doc_id.
    "tensions": "km.tensions (tension_id, ttype, status, dismissed_spurious, pole_claims)",
    # 0001_initial_schema.sql:335-346; started_at/finished_at added by 0015_jobs_timing.sql:30-31
    "jobs": "km.jobs (job_id, stage, status, attempts, reason_code, finished_at)",
    # 0012_saturation_store.sql:52-65
    "extraction_passes": "km.extraction_passes (run_id, doc_id, pass_no)",
    # 0001_initial_schema.sql:441-447; dispatch rows written by km/dispatch/status.py:60-79
    "audit_log": "km.audit_log (id, ts, actor, action, ref)",
}

#: `km.doc_status` (0001:26) — the quarantine value the census counts regions by.
QUARANTINED = "quarantined"
#: `km.tension_status` (0001:31) — `open` is the lifecycle value; `dismissed_spurious` is the
#: SEPARATE verdict axis (contract row 14: a tension row is never deleted).
TENSION_OPEN = "open"

#: The migration that DEFINES `km.tension_type`. The enum below is PARSED out of this file at
#: import time rather than retyped: a seventh type added by a later migration would otherwise be
#: counted into nothing and read as "the candidate minted none of those" — a fabricated zero of
#: exactly the class `COLUMNS` exists to prevent.
TENSION_TYPE_MIGRATION = REPO_ROOT / "migrations" / "0001_initial_schema.sql"

_TENSION_TYPE_RE = re.compile(
    r"CREATE\s+TYPE\s+km\.tension_type\s+AS\s+ENUM\s*\(([^)]*)\)", re.IGNORECASE
)


def _tension_types(path: Path = TENSION_TYPE_MIGRATION) -> tuple[str, ...]:
    """The `km.tension_type` labels, in DDL order, read from the migration."""
    sql = path.read_text(encoding="utf-8")
    match = _TENSION_TYPE_RE.search(sql)
    if match is None:  # pragma: no cover - a missing enum is a broken checkout, not a state
        raise RuntimeError(f"no `CREATE TYPE km.tension_type` in {path}")
    return tuple(re.findall(r"'([^']+)'", match.group(1)))


#: `km.tension_type` (0001_initial_schema.sql:30), in DDL order.
TENSION_TYPES: tuple[str, ...] = _tension_types()

#: What each type MEANS, for a reader of the census who has not read `contradict.py`. Every
#: note below is TRANSCRIBED FROM `km/claims/modality_matrix.py`'s pinned precedence + named
#: rows (cited per line), NOT written from memory: these strings ship inside `census.json`
#: (`totals.tensions.by_type_notes`) and are the only prose the sitting reads beside the counts,
#: so under the owner's construct-validity rule they must be true against the code that mints
#: the rows. `tests/unit/eval_tools/model_validator/test_census.py` asserts each note names its
#: matrix rule, so the wording cannot drift away from the matrix silently.
#: The `scope_mismatch` note is load-bearing: 86 of the w1 candidate's 96 open tensions were of
#: this type, and reading them as "contradictions the candidate invented" inverts the finding —
#: they are the scope machinery WORKING.
TENSION_TYPE_NOTES: dict[str, str] = {
    "hard": (
        "a value/polarity conflict between comparable poles whose modalities are BOTH "
        "AUTHORITATIVE — specification x specification, requirement x requirement, "
        "finding x finding, principle x principle, finding x principle "
        "(modality_matrix.py:36-37,45-47). Every OTHER comparable-pole conflict mints "
        "requirement_gap, governance or semantic_advisory instead, and the closure rule can "
        "never mint `hard` (modality_matrix.py:50,80) — it is deliberately the narrow type"
    ),
    "requirement_gap": (
        "a comparable-pole value conflict ACROSS the requirement/specification/observation "
        "plane — requirement x specification, requirement x observation, specification x "
        "observation (modality_matrix.py:38-40). NOT 'a requirement with no satisfying spec': "
        "the contradict stage only ever classifies minted claim PAIRS (contradict.py:787-827), "
        "so an unsatisfied requirement with no counterpart claim produces no row at all"
    ),
    "governance": (
        "a comparable-pole value conflict with a DECISION pole — decision x requirement, "
        "decision x specification, decision x decision (modality_matrix.py:42-44)"
    ),
    "scope_mismatch": (
        "a pair whose scopes are INCOMPARABLE, whatever the values — minted BEFORE any value "
        "comparison (modality_matrix.py:65-66, contradict.py:807-809), so equal values under "
        "incomparable scopes mint it too, and it is EXCLUDED from supersession. It is the "
        "contradict stage's record of 'the values differ because the scopes differ — NOT a "
        "contradiction', i.e. throughput of the scope machinery rather than a defect. COST: "
        "each NEWLY minted pair spends one LLM rationale call (`is_new` guards "
        "`_make_rationale`); a refresh of an existing (ttype, dedupe_key) spends none, so on a "
        "fresh throwaway drain the count IS the cost — but since OI-332 (session 81) the call "
        "is ALSO bounded per (entity, attribute) group by `[contradiction] "
        "max_group_rationales`, past which the pair still mints carrying a deterministic "
        "display-only label. ⚠ AND since OI-332 a pair whose two clusters live in ONE document "
        "is NOT MINTED AT ALL ([contradiction] same_document_scope_mismatch_suppression, "
        "default ON): within one document an incomparability verdict is the author's own "
        "sectioning of a set, not a disagreement between sources. Measured on the frozen "
        "E-final replay that is 93.9% of the class, so a post-OI-332 census reads a "
        "fundamentally smaller number than a pre-OI-332 one and the two are NOT comparable"
    ),
    "bounds_anomaly": (
        "a comparable-pole pair where exactly ONE side is `principle` and the other is "
        "requirement/specification/observation AND the principle's registered envelope is "
        "exceeded (modality_matrix.py:69-75, precedence rule 2). The bounds flag alone mints "
        "it — no value conflict is required (contradict.py:812-827) — and outside that exact "
        "shape the flag is IGNORED (principle x principle stays `hard`)"
    ),
    "semantic_advisory": (
        "the matrix's LOW-AUTHORITY bucket, and its CLOSURE type: observation x observation "
        "(modality_matrix.py:41), any pair containing `projection` (modality_matrix.py:77-78), "
        "and every unlisted modality pair by closure (modality_matrix.py:50,80). These are "
        "ordinary STRUCTURED two-pole rows — `km.tensions.producer = 'structured'` "
        "(0027_semantic_producer_scaffolding.sql:24) — NOT text-level rows: the text-level "
        "semantic producer that once also carried this type is EXCISED from the code "
        "(contradict.py:8-16, OI-113 G1; it measured precision 0.000), and the replacement LLM "
        "producer (km/claims/semantic_producer.py, producer='semantic_llm') is INERT behind "
        "activation gates A1-A5 and has never minted a row (0027:12); all ten of w1's were "
        "producer='structured'"
    ),
}

#: `write_alert` stores every DISPATCH_* kind under this action, with the kind echoed into
#: `ref->>'kind'` so the row is greppable without a join. IMPORTED, not re-typed: a rename in
#: km/dispatch/status.py must break this module at import time, not silently return 0 rows.
DISPATCH_ALERT_ACTION = ACTION_ALERT
#: The advisory-rate flag threshold (absolute delta).
ADVISORY_RATE_FLAG = 0.05

#: The per-window arm ledger `run-arm.sh` appends its terminal line to (`env.sh`: named
#: tier3-arms.log, NOT arms.log — `arms.json` at the run root is the Task-1 arm REGISTRY).
#: Bound to env.sh's `E6_ARMS_LOG` literal by
#: `tests/unit/eval_tools/model_validator/test_e6_scripts.py` — the two spellings are two sources
#: of truth for one file name, and a rename on the shell side alone would silently disarm the
#: OI-285 refusal below (a missing file passes).
TIER3_ARMS_LOG = "tier3-arms.log"

#: The arm's OWN log, inside its tier3 directory (`run-arm.sh`: `ARMLOG="$E6_TIER3/arm.log"`).
#: It carries the same terminal lines (they are `tee`d) plus an `ARM <arm> START <utc>` line per
#: attempt, and it is NOT what the refusal's remedy rotates — which is why it is read too.
TIER3_ARM_LOG = "arm.log"

#: The two `GET /status` bodies `run-arm.sh` writes into the arm's tier3 directory.
DISPATCH_SNAPSHOTS = ("dispatch-status-start.json", "dispatch-status-end.json")

#: OI-286: the per-poll latch `run-arm.sh`'s drain loop accumulates beside those two snapshots.
DISPATCH_LATCH = "dispatch-status-latched.json"
#: Versioned because the file outlives the code that wrote it — a re-census months later must be
#: able to say WHICH latch shape it is reading rather than guess from the keys present.
DISPATCH_LATCH_SCHEMA = "e6-dispatch-latch/1"

#: The one place the reads are bounded (OI-201).
_GUARDS = ("SET LOCAL statement_timeout = '30s'", "SET LOCAL work_mem = '16MB'")


#: **OI-316, decided and landed at W8-2 step 6 — the row's own trigger ("decide when the census
#: is next touched").** The question was PINNED CONSTANT vs DERIVED FROM ``current_database()``,
#: and the answer is BOTH, in their proper roles:
#:
#: * the allow-list stays **PINNED**, and now in exactly ONE place. A pinned tuple is
#:   tamper-evident and reviewable — widening it is a visible edit to a named constant, which is
#:   what the safety property ("the census never runs against `km`") needs. The row's argument
#:   for deriving it was that a literal goes stale as parallel test slots are added; that cost
#:   was paid by the TEST duplicating the tuple at `test_e6_census.py:39`, not by the census, so
#:   the fix is to stop duplicating it. The test now reads `ALLOW_DB_WITH_TEST` from here.
#: * ``current_database()`` is **asserted at run time**, against the name the DSN claims. That is
#:   the half a pinned tuple genuinely could not cover: `_database_name` reads the SQLAlchemy
#:   URL, i.e. what the OPERATOR typed, and a URL saying `km_e6` while the session sits in `km`
#:   (a pooler, a `dbname` in the service file, a rewritten DSN) passed every check this module
#:   had. The guard now asks the SERVER which database it is in, and refuses a disagreement —
#:   so the pinned name is checked against the connection, not against the string.
ALLOW_DB: tuple[str, ...] = ("km_e6",)

#: The ONE widening, for the integration test alone (``--allow-db km_test``). Named here rather
#: than built at the call site so both the CLI and the test read one constant.
ALLOW_DB_WITH_TEST: tuple[str, ...] = (*ALLOW_DB, "km_test")


class CensusRefused(RuntimeError):
    """The DSN does not name an allowed database (default: only ``km_e6``), or the SERVER
    disagrees with the DSN about which database this connection is in (OI-316)."""


def _last_terminal_kind(lines: list[str], arm: str, *, after_start: bool) -> tuple[str, str] | None:
    """``(kind, line)`` for the LAST ``ARM <arm> EXIT|INTERRUPTED `` line, or ``None``.

    Only lines that begin with one of those two exact prefixes vote: other arms share the window
    ledger, and a prose line (a census summary, a psql dump) must never be read as a verdict.

    ``after_start`` scopes the scan to the CURRENT attempt — everything after the last
    ``ARM <arm> START `` line. The window ledger has no START lines and must be read whole; the
    arm's own ``arm.log`` is appended to by every attempt, so an old attempt's INTERRUPTED there
    would otherwise refuse a later attempt that drained cleanly. A file with no START line at all
    is read whole either way (absence of the marker is not a reason to ignore the file).
    """
    if after_start:
        starts = [i for i, ln in enumerate(lines) if ln.startswith(f"ARM {arm} START ")]
        if starts:
            lines = lines[starts[-1] + 1 :]
    last: tuple[str, str] | None = None
    for raw in lines:
        line = raw.strip()
        for kind in ("EXIT", "INTERRUPTED"):
            if line.startswith(f"ARM {arm} {kind} "):
                last = (kind, line)
    return last


def assert_arm_not_interrupted(paths: RunPaths) -> None:
    """Refuse a census of an arm whose last terminal line is ``INTERRUPTED`` (OI-285).

    ``run-arm.sh`` appends exactly ONE terminal line per attempt to
    ``<run-root>/<window>/tier3-arms.log``: ``ARM <arm> EXIT <code> <utc>`` when the arm ran to
    its own end, ``ARM <arm> INTERRUPTED <utc>`` when SIGTERM/SIGINT stopped it mid-drain (both
    exit paths ignore further TERM/INT, so only an untrappable kill can leave none). An
    interrupted arm leaves ``km_e6`` holding a PARTIAL drain — on 2026-09-05 that was 11 jobs
    still running — and a census of it produces counts that look like a finished arm's and would
    be diffed against a real baseline as though they were one.

    **The rule, stated exactly:** consider only lines that begin ``ARM <this arm> EXIT `` or
    ``ARM <this arm> INTERRUPTED ``. Refuse if the LAST of those is an INTERRUPTED line — i.e. an
    interrupt with no LATER exit.

    **TWO logs, because the refusal's own remedy rotates one of them.** The window ledger
    ``<window>/tier3-arms.log`` is what ``run-arm.sh``'s stale-line refusal makes the operator
    move aside before a re-run; after that ``mv`` a census pointed straight at the still-partial
    ``km_e6`` would pass, which is exactly the reading OI-285 exists to refuse. So the arm's own
    ``<arm>/tier3/arm.log`` — which nothing rotates — is read as well, scoped to the current
    attempt (everything after its last ``ARM <arm> START `` line, so a re-run that drained
    cleanly is not refused by the previous attempt's interrupt). Either log refusing is a
    refusal.

    A missing log passes: absence of the file is absence of evidence, not evidence of an
    interrupt.
    """
    window_log = paths.root / paths.window / TIER3_ARMS_LOG
    arm_log = paths.arm_dir / "tier3" / TIER3_ARM_LOG
    for log, after_start in ((window_log, False), (arm_log, True)):
        if not log.exists():
            continue
        last = _last_terminal_kind(
            log.read_text(encoding="utf-8").splitlines(), paths.arm, after_start=after_start
        )
        if last is not None and last[0] == "INTERRUPTED":
            raise CensusRefused(
                f"census refuses arm {paths.arm!r}: {log} records it as INTERRUPTED with no "
                f"later EXIT line ({last[1]!r}). Its km_e6 holds a partial drain, not a "
                "measurable arm.\n"
                "    Re-RUN the arm — rotating a log does not make a partial drain censusable, "
                "and this refusal reads the arm's own tier3/arm.log too, which no rotation "
                "moves. `scripts/e6/prepare-db.sh` drops and recreates km_e6, so the re-run "
                "starts from an empty database; `run-arm.sh` will tell you to rotate\n"
                f"        mv {window_log} {window_log}.$(date -u +%Y%m%dT%H%M%SZ)\n"
                "    first, so its stale terminal line cannot satisfy the controller's "
                "until-condition."
            )


class LatchCorrupt(RuntimeError):
    """The latch file exists but is not readable JSON.

    NOT tolerated the way a missing snapshot is (OI-286): a latch that cannot be parsed is a
    record of the arm's substrate that has been LOST, and silently continuing would put the
    census back where the OI found it — printing a 0 that means "nothing was read".
    """


# ------------------------------------------------------- dispatch alerts, from /status (B1)


def read_dispatch_snapshots(tier3_dir: Path | str | None) -> tuple[dict | None, dict | None]:
    """``(start, end)`` from ``dispatch-status-{start,end}.json``; ``None`` for a missing file.

    Missing is NOT an error: a re-census of an arm drained before this pair existed, or a census
    run by hand, has no snapshots — and reporting ``dispatch_alerts_source: "unavailable"`` is
    honest, where inventing a zero would read as "no alerts".
    """
    if tier3_dir is None:
        return None, None
    d = Path(tier3_dir)
    out: list[dict | None] = []
    for name in DISPATCH_SNAPSHOTS:
        p = d / name
        try:
            body = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            out.append(None)
            continue
        out.append(body if isinstance(body, dict) and body else None)
    return out[0], out[1]


def read_dispatch_latch(tier3_dir: Path | str | None) -> dict | None:
    """The arm's ``dispatch-status-latched.json`` (OI-286), or ``None`` when there is none.

    Absent is the pre-OI-286 world and stays silent: those arms are censused exactly as before.
    Present-but-unparseable raises :class:`LatchCorrupt` — see that class for why.
    """
    if tier3_dir is None:
        return None
    return read_latch_file(Path(tier3_dir) / DISPATCH_LATCH)


def read_latch_file(path: Path | str) -> dict | None:
    """:func:`read_dispatch_latch` by FILE path — what the per-poll writer re-reads, since its
    ``--latch`` argument names the file and need not sit in a tier3 directory at all."""
    p = Path(path)
    if not p.exists():
        return None
    try:
        body = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LatchCorrupt(f"{p} exists but is not readable JSON: {exc}") from exc
    if not isinstance(body, dict) or not body:
        raise LatchCorrupt(f"{p} is not a latch object: {type(body).__name__}")
    return body


def _observe(bucket: dict, key: str, now: str) -> None:
    """Record one sighting of ``key`` at ``now`` — first-seen kept, last-seen advanced.

    First/last/count is the minimum that answers the question OI-286 could not: not merely
    "did it happen" but "for how much of the drain".
    """
    row = bucket.get(key)
    if isinstance(row, dict):
        row["last_utc"] = now
        row["polls"] = int(row.get("polls", 0)) + 1
    else:
        bucket[key] = {"first_utc": now, "last_utc": now, "polls": 1}


def _mean_gap_s(first: Any, last: Any, polls: int) -> float | None:
    """Mean seconds between drain polls, from the latch's own first/last stamps (OI-286).

    WHY not the configured interval: a loop iteration is the sleep PLUS the latch subprocess and
    the poll's psql reads, so the nominal number understates the true spacing and would overstate
    how tightly the arm was sampled. ``None`` when the stamps are absent or unparseable (the
    latch's timestamps are free-form strings in tests and replays).
    """
    if polls < 2 or not isinstance(first, str) or not isinstance(last, str):
        return None
    try:
        a = datetime.fromisoformat(first)
        b = datetime.fromisoformat(last)
    except ValueError:
        return None
    return (b - a).total_seconds() / (polls - 1)


def latch_update(
    latch: dict | None, snap: dict | None, *, now: str, poll_interval_s: float
) -> dict:
    """Fold one drain poll's ``/status`` read into the latch and return the new body (OI-286).

    ``snap`` falsy means the read FAILED (the dispatcher did not answer, or the status file was
    unreadable). So does a body with no ``engines`` key — a 200 that is not a ``/status`` answer
    carries no engine picture. Either is counted as a MISSED poll and never as a healthy sample:
    reading silence, or an unreadable answer, as "all up" is the exact defect this latch removes.

    Only DEPARTURES from health are latched — an engine carrying ``down: true``, a name in
    ``stalled``, a ``placement`` other than ``free``. The healthy state is the poll count itself.
    """
    body: dict[str, Any] = dict(latch or {})
    body["schema"] = DISPATCH_LATCH_SCHEMA
    body["poll_interval_s"] = float(poll_interval_s)
    for key in ("engines_down", "stalled", "placement", "missed"):
        if not isinstance(body.get(key), dict):
            body[key] = {}
    body["polls"] = int(body.get("polls", 0)) + 1
    body.setdefault("first_poll_utc", now)
    body["last_poll_utc"] = now

    # `"engines" not in snap`: a 200 that is not a /status body (a proxy page, an error object,
    # a future dispatcher shape) carries no engine picture, so folding it would raise `polls`
    # and record NO departures — a silent "all up" sample, which is the one thing this latch
    # exists to prevent. An answer we cannot read is a MISSED poll, exactly as silence is.
    if not isinstance(snap, dict) or not snap or "engines" not in snap:
        body["missed_polls"] = int(body.get("missed_polls", 0)) + 1
        # `missed` is a single span, not a per-name bucket, so it is folded by hand rather than
        # through `_observe` (which keys by engine name).
        row = body["missed"]
        row["first_utc"] = row.get("first_utc", now)
        row["last_utc"] = now
        row["polls"] = int(row.get("polls", 0)) + 1
        body["last_poll"] = {"utc": now, "departures": ["missed"]}
        return body

    body["missed_polls"] = int(body.get("missed_polls", 0))
    departures: list[str] = []
    for name, engine in (snap.get("engines") or {}).items():
        if isinstance(engine, dict) and engine.get("down"):
            _observe(body["engines_down"], str(name), now)
            departures.append(f"down:{name}")
    for name in snap.get("stalled") or ():
        _observe(body["stalled"], str(name), now)
        departures.append(f"stalled:{name}")
    placement = snap.get("placement")
    if placement is not None and str(placement) != "free":
        _observe(body["placement"], str(placement), now)
        departures.append(f"placement={placement}")
    # THIS poll's departures, so the per-poll writer can log a line only when the picture CHANGES
    # (OI-286 review: a silent latch gives arm.log no in-drain signal, and a line every 30 s for
    # six hours would drown the log that the operator actually reads).
    body["last_poll"] = {"utc": now, "departures": sorted(departures)}
    return body


def _fingerprint(ident: Any) -> tuple | None:
    """The weights fingerprint (server.py `_fingerprint`): the WEIGHTS at the same window.

    Never the served alias — every engine here is started with its own ``--served-model-name``,
    so the ids differ by design and comparing them false-flags every arm.
    """
    if not isinstance(ident, dict):
        return None
    weights = tuple(ident.get("weights") or ())
    if not weights:
        return None
    return (weights, ident.get("max_model_len"))


def dispatch_alerts_from_status(
    start: dict | None,
    end: dict | None,
    latch: dict | None = None,
    writer_failures: int = 0,
) -> dict:
    """Derive the three ``DISPATCH_*`` alert kinds from the arm's two ``/status`` snapshots.

    The mapping is to the OBSERVABLE CONSEQUENCE of each alert, because that is what a snapshot
    can carry:

    * ``DISPATCH_ENGINE_MISMATCH`` — ``placement`` is not ``free`` in either snapshot, or an
      engine's weights fingerprint CHANGED between them, or the served extract engines disagree
      with each other. Every mismatch alert in the dispatcher calls ``_pin_to_affinity()``, and
      affinity is a LATCH (nothing un-pins it in-process), so the end snapshot catches a mismatch
      raised at any point in the arm.
    * ``DISPATCH_ENGINE_DOWN`` — an engine carrying ``down: true`` in either snapshot.
    * ``DISPATCH_STALLED`` — an engine named in ``stalled`` in either snapshot.

    **The honest limitation, recorded in the output as ``coverage``:** two point-in-time reads
    cannot see a transient that opened and closed between them. ``placement`` is exempt (it
    latches); ``down`` and ``stalled`` are not. The dispatcher's journal (every alert is logged
    at WARNING when raised, server.py:137) and production ``km.audit_log`` remain the complete
    record — this is the flag, not the archive.

    **OI-286 — the latch closes exactly that transient hole.** When ``latch`` (the drain loop's
    per-poll ``dispatch-status-latched.json``) is supplied, every engine ever seen ``down``,
    every name ever ``stalled`` and every non-``free`` placement observed at ANY poll is folded
    in, and the source label becomes ``status-snapshots+latch``. A latch alone (no readable
    snapshot pair) is still evidence, is labelled ``latch``, and is flagged by :func:`diff` as
    PARTIALLY measured (it carries no ``engine_identity``, so the weights half of the mismatch
    check cannot run). The counts, the keys AND the label are unchanged for an arm with no latch:
    the snapshot path keeps the pre-registered ``placement=<start>/<end>`` spelling, and the latch
    contributes a placement entry ONLY when the snapshot pair saw none — so one persistent pin is
    one mismatch however it was observed, and the only shape change OI-286 makes is the ``source``
    label and ``coverage``.

    ``writer_failures`` is the count of drain polls whose LATCH WRITER (not the ``/status`` read)
    failed — the shell counts them, because a poll that never reached :func:`latch_update` is
    neither a ``poll`` nor a ``missed_poll`` and would otherwise be invisible in the coverage.
    """
    snaps = [s for s in (start, end) if isinstance(s, dict) and s]
    latched = latch if isinstance(latch, dict) and latch else None
    writer_failures = int(writer_failures or 0)
    # A writer failure is a THIRD kind of hole, distinct from a missed /status read: the poll
    # never reached `latch_update`, so it raised neither `polls` nor `missed_polls`.
    wf_note = (
        f"; {writer_failures} latch WRITER failure(s) (polls that never reached the latch at all)"
        if writer_failures
        else ""
    )
    if not snaps and latched is None:
        return {
            "by_kind": {},
            "total": 0,
            "source": "unavailable",
            "coverage": (
                "no dispatch-status snapshot was readable — this is NOT evidence of zero" + wf_note
            ),
            "placement": None,
            "engine_identity": {},
        }

    placements = [str(s.get("placement")) for s in snaps if s.get("placement") is not None]
    mismatch: set[str] = set()
    # The PRE-REGISTERED spelling: one entry keyed by the JOINED pair (`placement=free/affinity`).
    # OI-286 must not change what the census counts — only how much of the drain it saw — so this
    # key is left exactly as PREREG-e6 recorded it and the latch fold below DEDUPES against it
    # (a persistent pin seen by both the snapshots and the latch is one mismatch, not two).
    if any(p != "free" for p in placements):
        mismatch.add(f"placement={'/'.join(placements) or 'unknown'}")
    snapshot_saw_placement = bool(mismatch)

    idents = [dict(s.get("engine_identity") or {}) for s in snaps]
    # Drift across the two snapshots: the same engine serving different weights at start and end.
    if len(idents) == 2:
        for name in sorted(set(idents[0]) & set(idents[1])):
            a, b = _fingerprint(idents[0][name]), _fingerprint(idents[1][name])
            if a is not None and b is not None and a != b:
                mismatch.add(f"{name}:weights-drift")
    # Disagreement WITHIN a snapshot: two extract engines serving different weights.
    for ident in idents:
        fps = {n: _fingerprint(v) for n, v in ident.items()}
        served = {n: fp for n, fp in fps.items() if fp is not None}
        if len(set(served.values())) > 1:
            mismatch.update(f"{n}:weights-disagree" for n in sorted(served))

    down: set[str] = set()
    stalled: set[str] = set()
    for s in snaps:
        for name, e in (s.get("engines") or {}).items():
            if isinstance(e, dict) and e.get("down"):
                down.add(str(name))
        for name in s.get("stalled") or ():
            stalled.add(str(name))

    coverage = (
        f"two /status reads ({len(snaps)} readable): placement latches so a mismatch at any "
        "point is caught; a down/stalled transient BETWEEN the reads is not"
    )
    detail: dict[str, Any] = {}
    if latched is not None:
        # OI-286: everything the per-poll latch ever SAW, folded into the same three kinds.
        down |= {str(n) for n in (latched.get("engines_down") or {})}
        stalled |= {str(n) for n in (latched.get("stalled") or {})}
        latch_placements = sorted(str(p) for p in (latched.get("placement") or {}))
        if latch_placements and not snapshot_saw_placement:
            # Deduped against the snapshot path: the pair already carries a placement mismatch
            # whenever it saw one, so the latch speaks only for a pin BOTH point reads missed —
            # and then still as ONE entry, spelled the same joined way.
            mismatch.add(f"placement={'/'.join(latch_placements)}")
        polls = int(latched.get("polls", 0))
        missed = int(latched.get("missed_polls", 0))
        interval = latched.get("poll_interval_s")
        # `poll_interval_s` is the loop's NOMINAL sleep; a real iteration also pays the latch
        # subprocess and four psql reads, so the honest coverage figure is the measured mean gap
        # between the first and last poll (OI-286 review: the "~" was doing unstated work).
        mean_gap = _mean_gap_s(latched.get("first_poll_utc"), latched.get("last_poll_utc"), polls)
        measured = f"measured mean gap {mean_gap:.1f}s" if mean_gap is not None else "gap unknown"
        corrupt = list(latched.get("corrupt_predecessors") or ())
        latch_coverage = (
            f"latch: {polls} poll(s) (nominal interval {interval}s, {measured}), "
            f"{missed} missed /status read(s), {writer_failures} writer failure(s) "
            "(a missed poll is a HOLE, never an 'all up' sample)"
        )
        if corrupt:
            # NOT a restart COUNT: a corrupt latch is moved aside and a fresh one is started, so
            # the fresh latch carries only the corruption(s) it has itself seen — every restart
            # before the last one took its own `corrupt_predecessors` with it into the moved-aside
            # file. `len(corrupt)` therefore under-counts and must not be reported as a total.
            last_utc = str(corrupt[-1].get("moved_utc") or "unknown")
            latch_coverage += (
                "; the latch was found CORRUPT and restarted mid-drain "
                f"(last restart {last_utc}; earlier restarts, if any, are the .corrupt.* files "
                "beside it) — every poll before the last restart is LOST"
            )
        coverage = (
            f"{coverage}; {latch_coverage}"
            if snaps
            else f"no readable /status snapshot pair; {latch_coverage}"
        )
        detail["latch"] = {
            "polls": polls,
            "missed_polls": missed,
            "writer_failures": writer_failures,
            "corrupt_predecessors": corrupt,
            "poll_interval_s": interval,
            "first_poll_utc": latched.get("first_poll_utc"),
            "last_poll_utc": latched.get("last_poll_utc"),
            "engines_down": latched.get("engines_down") or {},
            "stalled": latched.get("stalled") or {},
            "placement": latched.get("placement") or {},
            "missed": latched.get("missed") or {},
        }

    by_kind: dict[str, int] = {}
    if mismatch:
        by_kind["DISPATCH_ENGINE_MISMATCH"] = len(mismatch)
    if down:
        by_kind["DISPATCH_ENGINE_DOWN"] = len(down)
    if stalled:
        by_kind["DISPATCH_STALLED"] = len(stalled)

    if latched is None:
        source = "status-snapshots"
        coverage += wf_note
        # OI-286 round 3: the coverage PHRASE (`diff`'s side-by-side) read the writer-failure
        # count out of `detail.latch`, which a snapshots-only arm has not got — so an arm whose
        # every latch poll died in the writer showed as a clean "no drain latch" instead of as a
        # hole. Emit it beside the latch so `_dispatch_coverage_phrase` can say it either way —
        # only when NON-ZERO, so an ordinary unlatched arm's body stays byte-identical to the
        # pre-OI-286 shape the tests pin (OI-286's one promised shape change is source+coverage).
        if writer_failures:
            detail["writer_failures"] = writer_failures
    else:
        source = "status-snapshots+latch" if snaps else "latch"
        if latched.get("corrupt_predecessors"):
            # A DISTINCT label, because this arm's latch coverage does not start at SUBMITTED:
            # `diff` flags it and a reader must not mistake it for an intact latch.
            source += "-after-corruption"

    return {
        "by_kind": by_kind,
        "total": sum(by_kind.values()),
        "source": source,
        "coverage": coverage,
        "placement": placements[-1] if placements else None,
        "engine_identity": idents[-1] if idents else {},
        "detail": {
            "mismatch": sorted(mismatch),
            "down": sorted(down),
            "stalled": sorted(stalled),
            **detail,
        },
    }


def _database_name(engine: Engine | Connection) -> str:
    url = engine.engine.url if isinstance(engine, Connection) else engine.url
    return str(url.database or "")


def _current_database(engine: Engine | Connection) -> str:
    """What the SERVER says this connection's database is (OI-316).

    One trivial round trip, and the ONE read that is not a count — it runs BEFORE the guarded
    transaction on purpose, so a refused connection never opens one. A `Connection` is asked on
    itself (the fixture's uncommitted transaction is exactly where the test lives); an `Engine`
    gets a short-lived connection of its own.
    """
    sql = text("SELECT current_database()")
    if isinstance(engine, Connection):
        return str(engine.execute(sql).scalar_one())
    with engine.connect() as conn:
        return str(conn.execute(sql).scalar_one())


def _rows(conn: Any, sql: str, **params: Any) -> list[Any]:
    return list(conn.execute(text(sql), params).fetchall())


def _by_key(rows: list[Any]) -> dict[str, int]:
    """``[(key, count), …]`` → dict, with a NULL key rendered as ``"(null)"``."""
    return {("(null)" if r[0] is None else str(r[0])): int(r[1]) for r in rows}


def census(
    engine: Engine | Connection,
    *,
    allow_db: tuple[str, ...] = ALLOW_DB,
    wall_clock_s: float | None = None,
    tier3_dir: Path | str | None = None,
    latch_writer_failures: int = 0,
) -> dict:
    """Per-document + pooled counts for one tier-3 arm's drained database.

    ``allow_db`` is the guard, not a convenience: everything else about this function is a
    handful of counting queries, and the ONLY thing standing between it and an unbounded scan of
    production ``km`` is the database name.

    An ``Engine`` gets its own transaction; a ``Connection`` is read inside a SAVEPOINT
    (``begin_nested``) so the integration test can seed rows in the ``conn`` fixture's
    rolled-back transaction and still have the census see them. A fresh ``engine.begin()``
    could not — it would open a second transaction that never sees the fixture's uncommitted
    rows, and every count would silently come back 0.
    """
    dbname = _database_name(engine)
    if dbname not in allow_db:
        raise CensusRefused(
            f"census refuses database {dbname!r}: allowed {list(allow_db)}. Tier 3 runs against "
            "the throwaway km_e6 only (km_test is allowed for the integration test with "
            "--allow-db km_test)."
        )
    # OI-316's derived half: the line above checked the DSN STRING — what the operator typed.
    # This one asks the SERVER. A URL that says `km_e6` while the session is connected to `km`
    # (a pooler, a `dbname` in a service file, a rewritten DSN) satisfied every guard this
    # module had, and the census would then have run its aggregates on production at corpus
    # scale — the unbounded ad-hoc cost OI-201 forbids, recorded as an arm's result.
    live = _current_database(engine)
    if live != dbname:
        raise CensusRefused(
            f"census refuses this connection: the DSN names database {dbname!r} but the server "
            f"reports current_database() = {live!r}. The allow-list is checked against the name "
            "the DSN claims, so a connection that lands somewhere else passes it — and the "
            "somewhere else could be production `km` (OI-316, OI-201). Fix the DSN or the "
            "pooler; nothing here widens to accommodate it."
        )

    out: dict[str, Any] = {
        "database": dbname,
        "census_utc": utc_now(),
        "columns_pinned": COLUMNS,
    }
    if isinstance(engine, Connection):
        with engine.begin_nested():
            for guard in _GUARDS:
                engine.execute(text(guard))
            out.update(_collect(engine))
    else:
        with engine.begin() as conn:
            for guard in _GUARDS:
                conn.execute(text(guard))
            out.update(_collect(conn))

    # B1: the alert flag's real source is the arm's two /status snapshots — km_e6 can never carry
    # a dispatch.alert row (the production dispatcher writes them into production km).
    # OI-286: plus the drain loop's per-poll latch, which is the only reader that could see an
    # engine that died after the start snapshot and came back before the end one.
    start, end = read_dispatch_snapshots(tier3_dir)
    derived = dispatch_alerts_from_status(
        start,
        end,
        latch=read_dispatch_latch(tier3_dir),
        # OI-286 review: counted by `run-arm.sh` (the only process that can see a latch writer
        # exit non-zero) and passed in, since such a poll leaves NO trace in the latch itself.
        writer_failures=latch_writer_failures,
    )
    totals = out["totals"]
    audit_rows = totals["dispatch_alerts"]
    by_kind = dict(derived["by_kind"])
    for kind, n in audit_rows["by_kind"].items():
        by_kind[kind] = by_kind.get(kind, 0) + n
    totals["dispatch_alerts"] = {
        **derived,
        "by_kind": by_kind,
        "total": sum(by_kind.values()),
        # 0 in every real arm. Anything else means a dispatcher was pointed at km_e6.
        "audit_rows": audit_rows,
        "source": (f"{derived['source']}+audit" if audit_rows["total"] else derived["source"]),
    }
    out["dispatch_alerts_source"] = totals["dispatch_alerts"]["source"]

    claims = totals["claims"]
    totals["advisory_rate"] = round(totals["advisory_claims"] / claims, 6) if claims else 0.0
    totals["votes1_rate"] = round(totals["claims_votes1"] / claims, 6) if claims else 0.0

    if wall_clock_s is not None:
        out["wall_clock_s"] = round(float(wall_clock_s), 3)
        out["wall_clock_source"] = "arm harness (submit -> drained)"
    else:
        out["wall_clock_s"] = out.pop("_derived_wall_clock_s", None)
        # DERIVED, not measured: the span from the first document row to the last finished job.
        # It excludes the submit loop itself and is therefore a LOWER bound — run-arm.sh passes
        # the real figure with --wall-clock-s and this is only the fallback for a re-census.
        out["wall_clock_source"] = "derived (min documents.ingested_at -> max jobs.finished_at)"
    out.pop("_derived_wall_clock_s", None)
    return out


def _zero_typed() -> dict[str, dict[str, int]]:
    """Every `km.tension_type`, both axes, at 0 — the shape a document with no tension gets.

    Zero-filling is deliberate: an ABSENT key would make "this arm minted none of this type"
    indistinguishable from "this census does not read types at all", which is the exact
    distinction :func:`diff` needs to keep an old (untyped) census's counts UNMEASURED.
    """
    return {t: {"open": 0, "dismissed": 0} for t in TENSION_TYPES}


def _typed_tension_totals(conn: Any) -> dict[str, dict[str, int]]:
    """Pooled tension counts BY `km.tension_type`, open and dismissed `[M8][N1][V15]`.

    Construct validity (owner rule, session 70):

    * **(a) What model property moves it** — how the arm SCOPES its claims and how many
      comparable pole pairs it emits. `scope_mismatch` rises when a model writes distinct
      scopes (the pairs get classified rather than colliding); `hard` rises when it emits
      comparable poles with disagreeing values.
    * **(b) What else moves it** — claim VOLUME (more claims ⇒ more pairs), the corpus (94 of
      the w1 candidate's 96 sat on one `html/de` results page), the contradict stage's own
      config and thresholds, and clustering. None of these is the model under test.
    * **(c) Ceiling/floor** — floor 0; there is no ceiling: the count grows with the number of
      pole pairs, which is super-linear in claims per entity/attribute. So it is REPORTED as a
      metric and never gated, and its DIRECTION is left open (owner ruling D8, session 70).

    Two axes because they are two different facts: `status = 'open'` is the lifecycle, and
    `dismissed_spurious` is the separate verdict axis (contract row 14 — a tension row is never
    deleted), so a row can be both.
    """
    rows = _rows(
        conn,
        """
        SELECT ttype::text,
               count(*) FILTER (WHERE status = :open),
               count(*) FILTER (WHERE dismissed_spurious)
        FROM km.tensions GROUP BY 1 ORDER BY 1
        """,
        open=TENSION_OPEN,
    )
    out = _zero_typed()
    for ttype, n_open, n_dismissed in rows:
        # A type the DDL does not carry means the migration moved under us: record it rather
        # than drop it, so the reading is loud instead of quietly short.
        out.setdefault(str(ttype), {"open": 0, "dismissed": 0})
        out[str(ttype)] = {"open": int(n_open), "dismissed": int(n_dismissed)}
    return out


def _typed_tension_producer_totals(conn: Any) -> dict[str, dict[str, dict[str, int]]]:
    """The typed counts split by `km.tensions.producer` — `{ttype: {producer: {open, dismissed}}}`.

    Why a second read rather than a wider one: `by_type` is the number the sitting compares
    across arms, and it must stay one integer per type. This read is the DISCRIMINATOR beside
    it. `producer` was added by 0027 with DEFAULT 'structured' and only two values are possible:
    `structured` (the modality matrix's two-pole rows) and `semantic_llm`, which the replacement
    LLM producer would write and which is INERT behind activation gates A1-A5 — so today every
    row here reads `structured`, and an activation becomes VISIBLE in the census instead of
    being folded into the same `semantic_advisory` count as the structured rows it does not mean.

    Construct validity (owner rule, session 70):

    * **(a) What model property moves it** — none, on either arm: the producer is a property of
      which CODE PATH minted the row, not of the weights under test.
    * **(b) What else moves it** — an operator flipping the A1-A5 activation config, and 0027's
      DEFAULT. Nothing else can introduce a value: the column is a plain text discriminator.
    * **(c) Ceiling/floor** — not a scale. Its whole content is which producer names appear;
      the counts under them are the same quantity :func:`_typed_tension_totals` bounds.

    Sparse ON PURPOSE (no zero-fill): the point is which producers APPEAR, so a fabricated
    `semantic_llm: {open: 0}` row would assert an activation state this read cannot see.
    """
    rows = _rows(
        conn,
        """
        SELECT ttype::text, producer::text,
               count(*) FILTER (WHERE status = :open),
               count(*) FILTER (WHERE dismissed_spurious)
        FROM km.tensions GROUP BY 1, 2 ORDER BY 1, 2
        """,
        open=TENSION_OPEN,
    )
    out: dict[str, dict[str, dict[str, int]]] = {}
    for ttype, producer, n_open, n_dismissed in rows:
        out.setdefault(str(ttype), {})[str(producer)] = {
            "open": int(n_open),
            "dismissed": int(n_dismissed),
        }
    return out


def _typed_tensions_by_doc(conn: Any) -> dict[str, dict[str, dict[str, int]]]:
    """The same typed counts PER DOCUMENT, keyed by `doc_id` `[M8][N1]`.

    `km.tensions` carries no `doc_id`: the only route to one is `pole_claims` (text[] of
    `claim_id`) -> `km.claims.claim_id` -> `claims.doc_id`. A tension whose poles span two
    documents therefore counts under BOTH, and `count(DISTINCT tension_id)` keeps a tension with
    several poles in one document counted ONCE.

    Cost (OI-201): `unnest` over a 15-document database's tension array joined to the claims
    PRIMARY KEY — index-backed, and run under this module's `statement_timeout`/`work_mem`
    guards like every other read. The DSN guard is what keeps it off a corpus-scale database.

    Movers and ceiling: as :func:`_typed_tension_totals`, plus the per-document concentration
    itself (one dense results page can carry the whole count).
    """
    rows = _rows(
        conn,
        """
        SELECT c.doc_id::text, t.ttype::text,
               count(DISTINCT t.tension_id) FILTER (WHERE t.status = :open),
               count(DISTINCT t.tension_id) FILTER (WHERE t.dismissed_spurious)
        FROM km.tensions t
        CROSS JOIN LATERAL unnest(t.pole_claims) AS p(claim_id)
        JOIN km.claims c ON c.claim_id = p.claim_id
        GROUP BY 1, 2 ORDER BY 1, 2
        """,
        open=TENSION_OPEN,
    )
    out: dict[str, dict[str, dict[str, int]]] = {}
    for doc_id, ttype, n_open, n_dismissed in rows:
        by_type = out.setdefault(str(doc_id), _zero_typed())
        by_type.setdefault(str(ttype), {"open": 0, "dismissed": 0})
        by_type[str(ttype)] = {"open": int(n_open), "dismissed": int(n_dismissed)}
    return out


def _collect(conn: Any) -> dict:
    """Every read, in one transaction. Split out so `census` stays about the guard."""
    docs = _rows(
        conn,
        """
        SELECT d.doc_id, d.sha256, d.source_type::text, d.language, d.status::text
        FROM km.documents d ORDER BY d.sha256
        """,
    )
    chunks_by_doc = _by_key(
        _rows(conn, "SELECT doc_id::text, count(*) FROM km.chunks GROUP BY doc_id")
    )
    claims_by_doc = _by_key(
        _rows(conn, "SELECT doc_id::text, count(*) FROM km.claims GROUP BY doc_id")
    )
    votes1_by_doc = _by_key(
        _rows(
            conn,
            "SELECT doc_id::text, count(*) FROM km.claims WHERE sighting_votes = 1 GROUP BY doc_id",
        )
    )
    advisory_by_doc = _by_key(
        _rows(conn, "SELECT doc_id::text, count(*) FROM km.claims WHERE advisory GROUP BY doc_id")
    )
    entities_by_doc = _by_key(
        _rows(
            conn,
            "SELECT doc_id::text, count(DISTINCT entity_id) FROM km.claims GROUP BY doc_id",
        )
    )
    passes_by_doc = _by_key(
        _rows(conn, "SELECT doc_id::text, count(*) FROM km.extraction_passes GROUP BY doc_id")
    )
    quarantined_by_doc = _by_key(
        _rows(
            conn,
            "SELECT doc_id::text, count(*) FROM km.doc_regions WHERE status = :q GROUP BY doc_id",
            q=QUARANTINED,
        )
    )

    tensions_by_type = _typed_tension_totals(conn)
    tensions_by_producer = _typed_tension_producer_totals(conn)
    tensions_by_doc = _typed_tensions_by_doc(conn)

    per_doc = []
    for doc_id, sha256, source_type, language, status in docs:
        key = str(doc_id)
        per_doc.append(
            {
                "sha256": sha256,
                "source_type": source_type,
                "language": language,
                "status": status,
                "chunks": chunks_by_doc.get(key, 0),
                "claims": claims_by_doc.get(key, 0),
                "claims_votes1": votes1_by_doc.get(key, 0),
                "advisory_claims": advisory_by_doc.get(key, 0),
                # CLAIM-LINKED: distinct entity_id among THIS document's claims. The pooled
                # counterpart is `entities_linked`; `entities_rows` is the different, larger
                # number (every row in km.entities, linked or not). Naming both `entities` is
                # what made the old census's per-doc and pooled columns silently incomparable.
                "entities_linked": entities_by_doc.get(key, 0),
                "extraction_passes": passes_by_doc.get(key, 0),
                "quarantined_regions": quarantined_by_doc.get(key, 0),
                # `[M8][V15]`: 94 of the w1 candidate's 96 open tensions sat on ONE `html/de`
                # document, which the pooled count cannot show. A tension whose pole claims span
                # two documents is counted under BOTH — the alternative (a first-pole rule) would
                # make the per-document counts depend on array order.
                "tensions": tensions_by_doc.get(key, _zero_typed()),
            }
        )

    failed_jobs = _by_key(
        _rows(
            conn,
            """
            SELECT stage, count(*) FROM km.jobs
            WHERE status IN ('failed','blocked') GROUP BY stage ORDER BY stage
            """,
        )
    )
    quarantined_regions = _by_key(
        _rows(
            conn,
            """
            SELECT quarantine_code, count(*) FROM km.doc_regions
            WHERE status = :q GROUP BY quarantine_code ORDER BY quarantine_code
            """,
            q=QUARANTINED,
        )
    )
    # `ref->>'kind'` carries DISPATCH_STALLED / DISPATCH_ENGINE_DOWN / DISPATCH_ENGINE_MISMATCH
    # (status.py:74-79). Grouping by it keeps the census honest if a fourth kind is ever added.
    dispatch_alerts = _by_key(
        _rows(
            conn,
            """
            SELECT ref->>'kind', count(*) FROM km.audit_log
            WHERE action = :a GROUP BY 1 ORDER BY 1
            """,
            a=DISPATCH_ALERT_ACTION,
        )
    )

    scalars = _rows(
        conn,
        """
        SELECT (SELECT count(*) FROM km.documents),
               (SELECT count(*) FROM km.chunks),
               (SELECT count(*) FROM km.claims),
               (SELECT count(*) FROM km.claims WHERE sighting_votes = 1),
               (SELECT count(*) FROM km.claims WHERE advisory),
               (SELECT count(*) FROM km.entities),
               (SELECT count(DISTINCT entity_id) FROM km.claims),
               (SELECT count(*) FROM km.tensions WHERE status = :open),
               (SELECT count(*) FROM km.tensions WHERE dismissed_spurious),
               (SELECT count(*) FROM km.jobs WHERE stage = 'regen_pages' AND status = 'done'),
               (SELECT count(*) FROM km.extraction_passes),
               (SELECT count(*) FROM km.jobs),
               -- Two independent scalar subqueries, never one comma-joined SELECT over both
               -- tables: that cross join materialises |jobs| x |documents| rows to compute two
               -- aggregates that share no key. Harmless at 15 documents, but it is exactly the
               -- unbounded ad-hoc cost OI-201 forbids the moment anyone widens `allow_db`.
               (SELECT max(finished_at) FROM km.jobs),
               (SELECT min(ingested_at) FROM km.documents)
        """,
        open=TENSION_OPEN,
    )[0]
    last_finished, first_ingested = scalars[12], scalars[13]
    derived_wall_clock = (
        None
        if last_finished is None or first_ingested is None
        else round((last_finished - first_ingested).total_seconds(), 3)
    )

    totals = {
        "documents": int(scalars[0]),
        "chunks": int(scalars[1]),
        "claims": int(scalars[2]),
        "claims_votes1": int(scalars[3]),
        "advisory_claims": int(scalars[4]),
        #: EVERY row in km.entities — including entities carried by no claim in this arm.
        "entities_rows": int(scalars[5]),
        #: Distinct entity_id across km.claims — the pooled counterpart of the per-document
        #: `entities_linked`, and the one that is comparable with it.
        "entities_linked": int(scalars[6]),
        "tensions": {
            "open": int(scalars[7]),
            "dismissed": int(scalars[8]),
            "by_type": tensions_by_type,
            # The producer discriminator beside the counts (0027) — sparse, never zero-filled.
            "by_type_producer": tensions_by_producer,
            "by_type_notes": dict(TENSION_TYPE_NOTES),
        },
        "regen_pages_done": int(scalars[9]),
        "extraction_passes": int(scalars[10]),
        "jobs": int(scalars[11]),
        "failed_jobs": {"by_stage": failed_jobs, "total": sum(failed_jobs.values())},
        "quarantined_regions": {
            "by_code": quarantined_regions,
            "total": sum(quarantined_regions.values()),
        },
        "dispatch_alerts": {"by_kind": dispatch_alerts, "total": sum(dispatch_alerts.values())},
    }
    return {
        "totals": totals,
        "documents": per_doc,
        "_derived_wall_clock_s": derived_wall_clock,
    }


# --------------------------------------------------------------------------------- diff

#: The pooled scalars compared metric by metric. Nested counters (failed_jobs, dispatch_alerts,
#: quarantined_regions, tensions) are compared as their `by_*` maps plus their totals.
DIFF_METRICS = (
    "documents",
    "chunks",
    "claims",
    "claims_votes1",
    "advisory_claims",
    "entities_rows",
    "entities_linked",
    "regen_pages_done",
    "extraction_passes",
    "jobs",
    "advisory_rate",
    "votes1_rate",
)


def _delta(cand: float | None, inc: float | None) -> dict:
    if cand is None or inc is None:
        return {"candidate": cand, "incumbent": inc, "abs": None, "rel": None}
    abs_d = cand - inc
    rel = (abs_d / inc) if inc else None
    return {
        "candidate": cand,
        "incumbent": inc,
        "abs": round(abs_d, 6),
        "rel": None if rel is None else round(rel, 6),
    }


def _typed_tension_metrics(cand: dict, inc: dict) -> dict[str, dict]:
    """`tensions.by_type.<ttype>.<open|dismissed>` deltas — METRICS, never flags `[M8][N1][V15]`.

    They are metrics and not flags on purpose: `[verdict].tier3_flag_blocks_swap` makes EVERY
    tier-3 flag decide the window on its own, and the DIRECTION of the typed counts is OPEN
    (owner ruling D8, session 70) — the w1 comparison is dominated by `scope_mismatch`, which
    rises when the scope machinery WORKS. A flag here would hang a verdict on a number nobody
    has yet shown to point one way.

    A census taken BEFORE this read existed (window 1's) carries no `by_type`. Its side comes
    back ``None`` — UNMEASURED — rather than 0, because a 0 there would read as "that arm minted
    none of this type", which is precisely the fabricated zero `[W17]` is about.

    Movers/ceiling: see :func:`_typed_tension_totals`.
    """
    c_types, i_types = cand.get("by_type"), inc.get("by_type")
    names = list(TENSION_TYPES)
    names += sorted((set(c_types or {}) | set(i_types or {})) - set(names))
    out: dict[str, dict] = {}
    for ttype in dict.fromkeys(names):
        for axis in ("open", "dismissed"):
            c = None if c_types is None else int((c_types.get(ttype) or {}).get(axis, 0))
            i = None if i_types is None else int((i_types.get(ttype) or {}).get(axis, 0))
            out[f"tensions.by_type.{ttype}.{axis}"] = _delta(c, i)
    return out


def _typed_tension_doc_metrics(cand: Any, inc: Any) -> dict[str, dict]:
    """Per-DOCUMENT typed tension deltas, keyed ``<ttype>.<open|dismissed>`` `[M8][V15]`.

    Round-2 fix: the typed split was in `census.json`'s documents but not projected into
    `diff.json`, so the whole point of asking for it per document — w1's concentration, 94 of
    96 open tensions on ONE `html`/`de` page — was invisible unless the reader opened both
    census files by hand.

    Construct validity (owner rule, session 70): these are the same numbers as
    :func:`_typed_tension_totals`, sliced by document, so (a)/(b)/(c) are that function's,
    plus (b) the document's own density: a single dense page can carry a whole window's count,
    which is exactly what this projection exists to expose. Ceiling: unbounded in principle
    (pairs, not claims); floor 0. METRICS, never flags (owner ruling D8: direction OPEN).

    A document from a census predating the typed read carries no ``tensions`` map at all; both
    sides then come back ``None`` — UNMEASURED, never a fabricated 0 `[W17]`.
    """
    c_map = cand if isinstance(cand, dict) else None
    i_map = inc if isinstance(inc, dict) else None
    out: dict[str, dict] = {}
    names = list(TENSION_TYPES)
    names += sorted((set(c_map or {}) | set(i_map or {})) - set(names))
    for ttype in dict.fromkeys(names):
        for axis in ("open", "dismissed"):
            c = None if c_map is None else int((c_map.get(ttype) or {}).get(axis, 0))
            i = None if i_map is None else int((i_map.get(ttype) or {}).get(axis, 0))
            out[f"{ttype}.{axis}"] = _delta(c, i)
    return out


def _base_dispatch_source(source: Any) -> str:
    """The alert source with the ``+audit`` suffix stripped.

    ``+audit`` says km_e6 carried `dispatch.alert` rows of its own (a dispatcher pointed at the
    throwaway DB — a finding in itself, flagged elsewhere). It says nothing about HOW MUCH of the
    drain was sampled, so it must not make two otherwise identical coverages look different.
    """
    src = str(source or "unavailable")
    return src[: -len("+audit")] if src.endswith("+audit") else src


def _dispatch_coverage_phrase(totals: dict) -> str:
    """One clause describing how much of an arm's drain the alert derivation actually saw."""
    da = totals["dispatch_alerts"]
    src = _base_dispatch_source(da.get("source"))
    if src == "unavailable":
        return "no readable /status read at all"
    latch = (da.get("detail") or {}).get("latch") or {}
    wf = int((da.get("detail") or {}).get("writer_failures", 0) or 0)
    if "latch" not in src:
        phrase = "two point reads (SUBMITTED, DRAINED) and no drain latch"
        return phrase + (f", {wf} latch writer failure(s)" if wf else "")
    lead = "two point reads + " if src.startswith("status-snapshots") else "no snapshot pair, "
    phrase = (
        f"{lead}{latch.get('polls', '?')} drain poll(s) "
        f"({latch.get('missed_polls', '?')} missed, {latch.get('writer_failures', 0)} "
        "writer failure(s))"
    )
    if src.endswith("-after-corruption"):
        phrase += ", latch RESTARTED mid-drain after corruption"
    return phrase


def diff(candidate: dict, incumbent: dict) -> dict:
    """Per-metric abs/rel deltas plus ``flags``.

    A flag names the thing that produced it so it can be read without opening the census. It is
    NOT free of consequence: ``[verdict].tier3_flag_blocks_swap = true`` (bars.toml, PREREG-e6
    §"any tier-3 flag ⇒ NO-SWAP") makes EVERY tier-3 flag blocking, so a flag raised here decides
    the window's verdict on its own.
    """
    ct, it = candidate["totals"], incumbent["totals"]
    metrics = {m: _delta(ct.get(m), it.get(m)) for m in DIFF_METRICS}
    for nested, sub in (("tensions", ("open", "dismissed")),):
        for k in sub:
            metrics[f"{nested}.{k}"] = _delta(ct[nested].get(k), it[nested].get(k))
    metrics.update(_typed_tension_metrics(ct["tensions"], it["tensions"]))
    for nested in ("failed_jobs", "quarantined_regions", "dispatch_alerts"):
        metrics[f"{nested}.total"] = _delta(ct[nested]["total"], it[nested]["total"])

    flags: list[str] = []
    #: `[M6]`: the same flags, KINDED and SIDED, so a reader that has its own pre-registered bar
    #: for a kind can apply it instead of this module's constant, and so an INCUMBENT-side
    #: finding is distinguishable from a candidate-side one without parsing English. `flags`
    #: stays the human list and stays authoritative for anything that has no bar.
    records: list[dict] = []

    def flag(kind: str, side: str, text: str) -> None:
        flags.append(text)
        records.append({"kind": kind, "side": side, "text": text})

    if ct["failed_jobs"]["total"]:
        flag(
            "failed_jobs",
            "candidate",
            f"failed_jobs: candidate has {ct['failed_jobs']['by_stage']}",
        )
    if it["failed_jobs"]["total"]:
        flag(
            "failed_jobs",
            "incumbent",
            f"failed_jobs: INCUMBENT baseline has {it['failed_jobs']['by_stage']}",
        )
    if ct["dispatch_alerts"]["total"]:
        flag(
            "dispatch_alerts",
            "candidate",
            f"dispatch_alerts: candidate has {ct['dispatch_alerts']['by_kind']}",
        )
    if it["dispatch_alerts"]["total"]:
        flag(
            "dispatch_alerts",
            "incumbent",
            f"dispatch_alerts: INCUMBENT baseline has {it['dispatch_alerts']['by_kind']}",
        )
    ar = metrics["advisory_rate"]["abs"]
    if ar is not None and abs(ar) > ADVISORY_RATE_FLAG:
        flag(
            "advisory_rate",
            "both",
            f"advisory_rate moved {ar:+.4f} "
            f"({it.get('advisory_rate')} -> {ct.get('advisory_rate')}), "
            f"threshold {ADVISORY_RATE_FLAG}",
        )
    if ct["documents"] != it["documents"]:
        flag(
            "document_set",
            "both",
            f"document count differs ({it['documents']} -> {ct['documents']}): the two arms did "
            "NOT drain the same set, so every per-document comparison below is unsound",
        )

    # MINOR 4: the wall-clock delta is the throughput bar's input, and the two figures are only
    # comparable when they were obtained the same way. The harness figure spans submit -> drained;
    # the derived fallback spans first documents.ingested_at -> last jobs.finished_at, which
    # excludes the submit loop and is therefore a LOWER bound. Comparing one against the other
    # BIASES the candidate. Both sources are emitted, and a mismatch is flagged.
    c_src = candidate.get("wall_clock_source")
    i_src = incumbent.get("wall_clock_source")
    if c_src != i_src:
        flag(
            "wall_clock_source",
            "both",
            f"wall_clock_source differs (incumbent {i_src!r} -> candidate {c_src!r}): the "
            "derived figure excludes the submit loop and is a LOWER bound, so this delta is "
            "not a like-for-like throughput comparison — re-census the arm with --wall-clock-s",
        )

    # OI-286 review, MAJOR: every arm censused before OI-286 is UNLATCHED and every arm after it
    # is LATCHED, so a DISPATCH_ENGINE_DOWN delta between them can be pure sampling — the
    # candidate saw the whole drain, the incumbent saw two instants. Both figures are stated and
    # both coverages named, but this is NOT a verdict-free note: because
    # `[verdict].tier3_flag_blocks_swap` treats every tier-3 flag as blocking, a latched-vs-
    # unlatched comparison is NO-SWAP until the unlatched arm's tier 3 is re-run with the latch
    # (round 1b re-runs both).
    c_dsrc = _base_dispatch_source(ct["dispatch_alerts"].get("source"))
    i_dsrc = _base_dispatch_source(it["dispatch_alerts"].get("source"))
    if c_dsrc != i_dsrc:
        flag(
            "dispatch_alerts_coverage",
            "both",
            f"dispatch_alerts coverage differs (incumbent {i_dsrc!r} -> candidate {c_dsrc!r}): "
            f"incumbent = {_dispatch_coverage_phrase(it)}; "
            f"candidate = {_dispatch_coverage_phrase(ct)} — the two arms were sampled with "
            "DIFFERENT coverage, so a dispatch_alerts delta between them is not like-for-like; "
            "`tier3_flag_blocks_swap` makes this flag BLOCKING, so the comparison is NO-SWAP "
            "until the unlatched arm's tier 3 is re-run with the latch",
        )

    # A latch that had to be restarted mid-drain lost every poll before the restart. Blocking:
    # `[verdict].tier3_flag_blocks_swap` treats every tier-3 flag as blocking, so this arm is
    # NO-SWAP until its tier 3 is re-run with an intact latch.
    for side, label, t in (("candidate", "candidate", ct), ("incumbent", "INCUMBENT baseline", it)):
        if _base_dispatch_source(t["dispatch_alerts"].get("source")).endswith("-after-corruption"):
            flag(
                "dispatch_alerts_latch_corruption",
                side,
                f"dispatch_alerts: {label}'s drain latch was found CORRUPT and restarted during "
                "the arm — the polls before the restart are LOST, so its coverage does not start "
                "at SUBMITTED (the moved-aside file is named in the latch's corrupt_predecessors); "
                "`tier3_flag_blocks_swap` makes this flag BLOCKING, so the arm is NO-SWAP until "
                "its tier 3 is re-run with an intact latch",
            )

    # An alert count derived from no snapshot at all is not a zero (B1 coverage).
    for side, label, t in (("candidate", "candidate", ct), ("incumbent", "INCUMBENT baseline", it)):
        source = _base_dispatch_source(t["dispatch_alerts"].get("source"))
        if source == "unavailable":
            flag(
                "dispatch_alerts_unavailable",
                side,
                f"dispatch_alerts: {label} has NO dispatch-status snapshot — its 0 is "
                "'not measured', not 'no alerts'",
            )
        elif source.startswith("latch"):
            # OI-286: the latch sees down/stalled/placement but carries no `engine_identity`, so
            # the weights drift/disagree half of DISPATCH_ENGINE_MISMATCH never ran on this arm.
            # Partially measured is not measured, and must not read as a clean zero. Blocking:
            # `[verdict].tier3_flag_blocks_swap` treats every tier-3 flag as blocking, so this
            # arm is NO-SWAP until its tier 3 is re-run with a readable snapshot pair.
            flag(
                "dispatch_alerts_partial",
                side,
                f"dispatch_alerts: {label} has the drain latch but NO readable /status "
                "snapshot pair — the weights-identity half of the mismatch check did not "
                "run, so this is PARTIALLY measured; `tier3_flag_blocks_swap` makes this flag "
                "BLOCKING, so the arm is NO-SWAP until its tier 3 is re-run with a readable pair",
            )

    # Per-document comparison, keyed by sha256 — the arms are the SAME 15 documents by
    # construction, so a sha present in one census and not the other is itself a finding.
    cdocs = {d["sha256"]: d for d in candidate["documents"]}
    idocs = {d["sha256"]: d for d in incumbent["documents"]}
    per_doc = []
    for sha in sorted(set(cdocs) | set(idocs)):
        c, i = cdocs.get(sha), idocs.get(sha)
        if c is None or i is None:
            flag(
                "document_set",
                "incumbent" if c is None else "candidate",
                f"sha {sha[:12]} present only in {'incumbent' if c is None else 'candidate'}",
            )
            continue
        per_doc.append(
            {
                "sha256": sha,
                "source_type": c["source_type"],
                "language": c["language"],
                **{
                    m: _delta(c[m], i[m])
                    for m in (
                        "chunks",
                        "claims",
                        "claims_votes1",
                        "advisory_claims",
                        "entities_linked",
                    )
                },
                # [M8][V15]: the typed split, per document — this is where a concentration like
                # w1's (94 of 96 open tensions on one html/de page) becomes readable in diff.json.
                "tensions": _typed_tension_doc_metrics(c.get("tensions"), i.get("tensions")),
            }
        )

    return {
        "candidate_arm": candidate.get("arm"),
        "dispatch_alerts_coverage": {
            "candidate": _dispatch_coverage_phrase(ct),
            "incumbent": _dispatch_coverage_phrase(it),
            "same": c_dsrc == i_dsrc,
        },
        "incumbent_arm": incumbent.get("arm"),
        "diff_utc": utc_now(),
        "metrics": metrics,
        "documents": per_doc,
        "flags": flags,
        "flag_records": records,
        "wall_clock_s": _delta(candidate.get("wall_clock_s"), incumbent.get("wall_clock_s")),
        "wall_clock_source": {"candidate": c_src, "incumbent": i_src, "same": c_src == i_src},
        "dispatch_alerts_source": {
            "candidate": ct["dispatch_alerts"].get("source"),
            "incumbent": it["dispatch_alerts"].get("source"),
        },
    }


# ---------------------------------------------------------------------------------- CLI


def _engine(dsn: str) -> Engine:
    """An engine for a raw libpq DSN, on **psycopg3**.

    `/etc/km/env` carries `KM_DATABASE_URL` as a plain `postgresql://…`, which SQLAlchemy resolves
    to the psycopg2 dialect — not installed here (uv.lock pins psycopg3), so `run-arm.sh`'s
    `--dsn "$E6_DSN"` died with `ModuleNotFoundError: psycopg2` at the very end of a drained arm.
    `km.common.db._to_sqlalchemy_url` is the project's one normalizer; reuse it rather than
    re-spelling the prefix rule here.
    """
    from sqlalchemy import create_engine

    from km.common.db import _to_sqlalchemy_url

    return create_engine(_to_sqlalchemy_url(dsn), future=True)


def _tensions_phrase(tensions: dict) -> str:
    """``open=96 dismissed=0 [scope_mismatch 86 open, semantic_advisory 10 open]``.

    The TYPED half is what the operator needs on the terminal: "96 open tensions" reads as 96
    contradictions, and 86 of window 1's were `scope_mismatch` — the scope machinery working.
    Only non-zero types are listed; the full zero-filled map is in `census.json`.
    """
    head = f"open={tensions.get('open')} dismissed={tensions.get('dismissed')}"
    by_type = tensions.get("by_type")
    if by_type is None:
        return head + " [types not read]"
    parts = [
        f"{ttype} {counts['open']} open"
        + (f"/{counts['dismissed']} dismissed" if counts.get("dismissed") else "")
        for ttype, counts in by_type.items()
        if counts.get("open") or counts.get("dismissed")
    ]
    return head + (f" [{', '.join(parts)}]" if parts else " [no typed rows]")


def _cmd_census(args: argparse.Namespace) -> int:
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    load_arm(paths)  # F6 order: tier0 -> arm-register -> everything else. Refuses if unregistered.
    assert_arm_not_interrupted(paths)  # OI-285: a partial drain is not a censusable arm.
    allow = ALLOW_DB_WITH_TEST if args.allow_db == "km_test" else ALLOW_DB
    tier3 = paths.tier("tier3")
    body = census(
        _engine(args.dsn),
        allow_db=allow,
        wall_clock_s=args.wall_clock_s,
        tier3_dir=tier3,
        latch_writer_failures=args.latch_writer_failures,
    )
    stamp(paths, body)
    out = tier3 / "census.json"
    write_json(out, body)
    t = body["totals"]
    print(
        f"tier3-census {paths.window}/{paths.arm}: {t['documents']} docs, {t['chunks']} chunks, "
        f"{t['claims']} claims (advisory_rate {t['advisory_rate']}), "
        f"{t['entities_linked']} claim-linked entities ({t['entities_rows']} entity rows), "
        f"tensions {_tensions_phrase(t['tensions'])}, "
        f"failed_jobs {t['failed_jobs']['total']}, "
        f"dispatch_alerts {t['dispatch_alerts']['total']} "
        f"[{body['dispatch_alerts_source']}] -> {out}"
    )
    return 0


def _write_latch(path: Path, body: dict) -> None:
    """Write the latch so a poll killed mid-write cannot leave a truncated file (OI-286).

    WHY: the drain loop re-READS this file every poll and :class:`LatchCorrupt` is fatal under the
    arm's ``set -euo pipefail`` — a half-written latch from a killed attempt would kill the NEXT
    attempt at its first poll, with the reason discarded. Same-directory temp + ``os.replace`` is
    atomic on one filesystem, so a reader sees either the old body or the new one.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    write_json(tmp, body)
    os.replace(tmp, path)


def _corruption_record(moved: Path, exc: Exception) -> dict:
    return {"moved_to": str(moved), "moved_utc": utc_now(), "reason": str(exc)}


def _load_or_reset_latch(latch_path: Path) -> tuple[dict | None, list[str]]:
    """The poll's read of its own latch, and this poll's "what did the last one say" baseline.

    OI-286 review: a latch that does not parse (a truncated write from a killed poll, a stray
    file, an operator `echo` into it) raised :class:`LatchCorrupt` out of the writer — and under
    the arm's ``set -euo pipefail`` EVERY later poll then failed too, so the whole rest of the
    drain went unsampled and the census raised at the very end of a multi-hour arm. A corrupt
    latch is now moved ASIDE (kept: it is evidence) and a FRESH latch is started, carrying a
    ``corrupt_predecessors`` record so the census can label the arm's coverage distinctly rather
    than present a latch that starts mid-drain as if it started at SUBMITTED.
    """
    try:
        previous = read_latch_file(latch_path)
    except LatchCorrupt as exc:
        # The name must be UNIQUE, not merely timestamped: `utc_now()` has one-second resolution
        # and a poll loop can corrupt-and-reset twice inside the same second (a wedged writer
        # retried, an operator `echo`ing twice), which would have `os.replace` overwrite the FIRST
        # moved-aside file — destroying the evidence the record points at. Suffix with the pid and
        # then walk `.1`, `.2`, … until the name is free.
        stem = f"{latch_path.name}.corrupt.{utc_now().replace(':', '')}.{os.getpid()}"
        moved = latch_path.with_name(stem)
        n = 0
        while moved.exists():
            n += 1
            moved = latch_path.with_name(f"{stem}.{n}")
        try:
            os.replace(latch_path, moved)
        except OSError:  # pragma: no cover - the read succeeded, so the rename all but cannot
            moved = latch_path
        print(f"dispatch-latch CORRUPT latch moved aside -> {moved} ({exc}); starting a fresh one")
        return (
            {"corrupt_predecessors": [_corruption_record(moved, exc)]},
            [],
        )
    return previous, list((previous or {}).get("last_poll", {}).get("departures") or [])


def _cmd_dispatch_latch(args: argparse.Namespace) -> int:
    """One drain poll (OI-286). Called by `run-arm.sh`'s loop through `e6_dispatch_latch`.

    The /status read goes through `model_validator.common.dispatch_snapshot` — the SAME reader
    `e6_dispatch_status` uses (env.sh m9: one reader, one URL rule), never a second curl. A read
    that returns nothing is latched as a MISSED poll and still exits 0: a dispatcher hiccup must
    not kill a multi-hour arm, but it must not be recorded as health either. A latch file that
    does not parse is moved aside and a fresh one is started — see :func:`_load_or_reset_latch`.
    """
    snap: dict | None
    if args.status_json:
        # Test/replay path: fold a status body already on disk.
        try:
            body = json.loads(Path(args.status_json).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            body = None
        snap = body if isinstance(body, dict) and body else None
    else:
        from model_validator.common import dispatch_snapshot

        snap = dispatch_snapshot(args.dispatch_url or os.environ.get("KM_DISPATCH_URL")) or None

    latch_path = Path(args.latch)
    previous, before = _load_or_reset_latch(latch_path)
    updated = latch_update(
        previous,
        snap,
        now=utc_now(),
        poll_interval_s=args.poll_interval_s,
    )
    _write_latch(latch_path, updated)
    now_departures = list(updated["last_poll"]["departures"])
    if now_departures != before:
        # Speak only when the picture CHANGED — an outage's onset, and its RECOVERY back to
        # clean. That is the in-drain signal OI-286's compensating control was producing by hand
        # with an external /status monitor; re-announcing an unchanged outage every 30 s for six
        # hours would bury it in the log instead.
        print(
            f"dispatch-latch poll {updated['polls']} "
            f"(missed {updated['missed_polls']}): {now_departures or 'recovered: clean'} "
            f"-> {latch_path}"
        )
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    against = RunPaths(root=Path(args.run_root), window=args.window, arm=args.against)
    cand_path = paths.tier("tier3") / "census.json"
    inc_path = against.tier("tier3") / "census.json"
    for p in (cand_path, inc_path):
        if not p.exists():
            print(f"missing census: {p} — run tier3-census for that arm first", file=sys.stderr)
            return 2
    body = diff(json.loads(cand_path.read_text()), json.loads(inc_path.read_text()))
    stamp(paths, body)
    out = paths.tier("tier3") / "diff.json"
    write_json(out, body)
    print(f"tier3-diff {paths.arm} vs {args.against}: {len(body['flags'])} flag(s) -> {out}")
    for f in body["flags"]:
        print(f"  FLAG {f}")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    c = sub.add_parser("tier3-census", help="census one arm's drained km_e6 (tier 3)")
    c.add_argument("--run-root", required=True, help="the …/e6 run directory")
    c.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    c.add_argument("--arm", required=True)
    c.add_argument("--dsn", required=True, help="the km_e6 DSN — any other database is refused")
    c.add_argument(
        "--allow-db",
        default=None,
        choices=["km_test"],
        help="widen the DSN guard to km_test (the integration test only)",
    )
    c.add_argument("--wall-clock-s", type=float, default=None, help="submit -> drained, seconds")
    c.add_argument(
        "--latch-writer-failures",
        type=int,
        default=0,
        help="drain polls whose latch WRITER failed (run-arm.sh counts them): such a poll is "
        "neither a `poll` nor a `missed_poll` in the latch, so it can only come from the shell",
    )
    c.set_defaults(func=_cmd_census)

    latch = sub.add_parser(
        "dispatch-latch",
        help="fold one drain poll's dispatcher GET /status into the arm's latch (OI-286)",
    )
    latch.add_argument(
        "--latch", required=True, help="the dispatch-status-latched.json to create/append"
    )
    latch.add_argument(
        "--status-json",
        default=None,
        help="read the status body from this file instead of the dispatcher (tests/replay); "
        "an unreadable file is a MISSED poll, exactly as a dark dispatcher is",
    )
    latch.add_argument(
        "--dispatch-url", default=None, help="defaults to $KM_DISPATCH_URL (the OpenAI route base)"
    )
    latch.add_argument(
        "--poll-interval-s",
        type=float,
        default=30.0,
        help="the drain loop's poll period — recorded so the census can state coverage",
    )
    latch.set_defaults(func=_cmd_dispatch_latch)

    d = sub.add_parser("tier3-diff", help="diff a candidate's tier-3 census against an incumbent's")
    d.add_argument("--run-root", required=True)
    d.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    d.add_argument("--arm", required=True, help="the CANDIDATE arm")
    d.add_argument("--against", default="incumbent", help="the baseline arm")
    d.set_defaults(func=_cmd_diff)
