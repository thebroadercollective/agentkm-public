"""E7 / A6 (OI-170) — the resolution plane's health checks.

Three checks, ONE payload (:func:`km.claims.false_merge_census.build_payload`), which is also
what ``km resolver-census`` prints and what the E-final scorecard cites. That shared payload is
the OI-29 discipline: a class visible in one surface and invisible in another is how
thirty-five degradation classes ended up with six status lines.

Exactly ONE of the three is FAIL-able, and which one is a construct-validity decision
(D-IMPL-246), not a taste:

* ``resolution.bind_guard_coverage`` — **gated.** "Does every post-epoch row of every
  bind-producing action carry a guard disposition?" is a property of the RESOLVER, binary,
  written into the ledger by the resolver's own audit builders, and moved by essentially
  nothing corpus-shaped. Its floor is 0 undispositioned pairs and its ceiling is the number of
  distinct ``(decision_path, producer)`` pairs — 6, all dispositioned, measured on corpus A.
  Its (d) evidence is the stamp MECHANISM (three ref builders), the AST closure test and the
  mutation run — NOT a ledger comparison: a pre-stamp ledger fails this check whether its
  resolver was guarded or not, which is precisely why the epoch row exists. The verdict
  function's response to a missing stamp is demonstrated offline (leg 3).

  It FAILs on ``unknown``/missing (binding A6-5) and, as a DEVIATION from the letter of that
  binding, also on a stamp that disagrees with the disposition table — drift between ledger and
  table is the same fail-open class. The cost of the deviation: renaming a disposition after the
  first epoch would FAIL every row stamped under the old name, with no epoch to move
  (``read_epoch`` takes ``min(id)``), so a rename belongs BEFORE the first epoch row is written
  — which is where ``partial_year_veto_only`` landed.
* ``resolution.guard_residual`` — **WARN only (UNKNOWN when the read hit the cap — a lower bound,
  not a verdict; session 131 lane FUP), never an exit code, never a run gate, and with
  NO undo hint**: it is a candidate list with unmeasured precision, and an undo hint would point
  a non-verdict at a write. The
  count is moved by corpus identifier density, by bind volume, by the extractor's
  surface-minting behaviour, and — decisively — by the deployed guard itself, which removes its
  own rule's population before it can become a bind row. Measured: 0/16,645 on corpus A while
  the alias-aware aperture found 6 live candidates. More sensitive to the implementation than
  to the thing measured ⇒ report-only, by the owner's rule. Since R-130-14 the WARN compares the
  WITHIN-RULE residual (``hits`` − ``outside_repair_rule``, the hits the OI-604 repair rule covers)
  with the warn rate; the total and the outside-the-rule count are still printed on every rendering.
* ``resolution.merge_reversals`` — **report/UNKNOWN.** The only reading here with a human or
  certified-machine judgement behind it, and post-reset its population is 0/0, which renders
  UNKNOWN ("no adjudicated population — nothing to measure"), never OK.

The apertures the payload also carries (form collisions, fan-in, veto firings) are rendered by
``km resolver-census`` and ride along in ``measured``; none of them gates anything, and none of
them is ever called a false merge (A6-9 vocabulary).
"""

from __future__ import annotations

from typing import Any

from km.claims import false_merge_census as census
from km.health.context import HealthContext
from km.health.types import FAIL, OK, UNKNOWN, WARN, CheckResult

__all__ = ["CHECK_IDS", "PLANE", "check_resolution"]

PLANE = "claims"

CHECK_IDS: tuple[str, ...] = (
    "resolution.bind_guard_coverage",
    "resolution.guard_residual",
    "resolution.merge_reversals",
)

_EVIDENCE = (
    "km.claims.false_merge_census.build_payload — pk-bracketed, LIMITed reads of km.audit_log"
    " (`km resolver-census --json` prints the same payload without persisting anything)"
)


def _coverage(payload: dict[str, Any], version: str) -> CheckResult:
    coverage = payload.get("coverage") or {}
    epoch = payload.get("epoch")
    common = {"census_version": version, "epoch_id": (epoch or {}).get("id")}

    if "error" in coverage:
        return CheckResult(
            check_id="resolution.bind_guard_coverage",
            plane=PLANE,
            status=UNKNOWN,
            measured={**common, "error": coverage["error"]},
            evidence=_EVIDENCE,
            detail=f"coverage read FAILED — {coverage['error']}",
        )
    if not epoch:
        # No epoch row means nobody has declared when the stamp shipped, so "post-epoch" has no
        # meaning and every reading below would be a guess. UNKNOWN with the command, never OK.
        return CheckResult(
            check_id="resolution.bind_guard_coverage",
            plane=PLANE,
            status=UNKNOWN,
            measured=common,
            evidence=_EVIDENCE,
            detail=(
                "no resolver.census_epoch row — run `km resolver-census --write-epoch --reason"
                ' "<why>"` (the deploy step); until then nothing is post-epoch and coverage is'
                " unmeasured. AFTER A DATABASE RESET this is not a resting state: the row is"
                " dropped with the database, so it means the post-reset epoch write was"
                " skipped, and every bind minted since is pre-epoch forever (the reader takes"
                " min(id))"
            ),
        )

    total = int(coverage.get("post_epoch_binds") or 0)
    measured = {
        **common,
        "post_epoch_binds": total,
        "by_disposition": coverage.get("by_disposition") or {},
        # `[F2b]`: carried in its own key so a scorecard reader never has to know that
        # `partial_year_veto_only` is the one disposition that is not a clean hook.
        "partial_binds": census.partial_binds(coverage),
        "missing_guards": coverage.get("missing_guards") or [],
        "unknown_paths": coverage.get("unknown_paths") or [],
        "disagreeing_paths": coverage.get("disagreeing_paths") or [],
        "pre_epoch": payload.get("pre_epoch") or {},
        "truncated": bool(coverage.get("truncated")),
        # OI-674: the cap the TRUNCATED note in the detail names (None on an older payload).
        "cap": coverage.get("cap"),
    }
    if not total:
        # 0 binds is NOT a pass. An empty ledger is the one corpus-shaped thing that can move
        # this check, and it moves it to "we measured nothing", not to "everything is fine".
        return CheckResult(
            check_id="resolution.bind_guard_coverage",
            plane=PLANE,
            status=UNKNOWN,
            measured=measured,
            evidence=_EVIDENCE,
            detail="0 post-epoch bind rows — nothing to measure (not a pass)",
        )

    offenders = (
        measured["missing_guards"] + measured["unknown_paths"] + measured["disagreeing_paths"]
    )
    if offenders:
        return CheckResult(
            check_id="resolution.bind_guard_coverage",
            plane=PLANE,
            status=FAIL,
            measured=measured,
            evidence=_EVIDENCE,
            # `worker_restart` first: a post-epoch row with NO `guards` key is, far more often
            # than a code defect, a worker still running the code it loaded before the deploy.
            undo_hint="worker_restart",
            detail=census.coverage_detail(coverage),
        )
    if measured["truncated"]:
        # D-110 (3) / D-113 (OI-674): COVERAGE_SQL reads groups largest-first, so a capped read drops the RAREST
        # groups — exactly where a lone unstamped path would sit. With no offender in the part read it carries no
        # verdict: UNKNOWN (the residual's rule, FUP review r1 MINOR-1); an offender found above still FAILs. The
        # detail's TRUNCATED note says why.
        return CheckResult(
            check_id="resolution.bind_guard_coverage",
            plane=PLANE,
            status=UNKNOWN,
            measured=measured,
            evidence=_EVIDENCE,
            detail=census.coverage_detail(coverage),
        )
    return CheckResult(
        check_id="resolution.bind_guard_coverage",
        plane=PLANE,
        status=OK,
        measured=measured,
        evidence=_EVIDENCE,
        detail=census.coverage_detail(coverage),
    )


def _lower_bound(aperture: dict[str, Any]) -> str:
    """OI-674: `` (a LOWER BOUND: TRUNCATED at the read cap N)`` for a capped report-only aperture
    in the residual's one-line detail, else ``""``. The full per-aperture note is the CLI's
    (:func:`km.claims.false_merge_census.truncation_note`); this line has room for the fact only."""
    if not aperture.get("truncated"):
        return ""
    cap = aperture.get("cap")
    return f" (a LOWER BOUND: TRUNCATED at the read cap {cap if cap is not None else '?'})"


def _residual(payload: dict[str, Any], version: str, warn_rate: float) -> CheckResult:
    residual = payload.get("guard_residual") or {}
    collisions = payload.get("form_collisions") or {}
    fan_in = payload.get("fan_in") or {}
    vetoes = payload.get("veto_firings") or {}
    if "error" in residual:
        return CheckResult(
            check_id="resolution.guard_residual",
            plane=PLANE,
            status=UNKNOWN,
            measured={"census_version": version, "error": residual["error"]},
            evidence=_EVIDENCE,
            detail=f"residual read FAILED — {residual['error']}",
        )
    hits = int(residual.get("hits") or 0)
    binds = int(residual.get("binds") or 0)
    rate = residual.get("rate")
    # Review round-2 F4: with no epoch row this aperture read the WHOLE ledger while the
    # coverage check beside it read UNKNOWN. Same DB, two brackets — so the bracket is part of
    # the reading, in `measured` (the scorecard) as well as in the detail (the human).
    whole_ledger = bool(residual.get("whole_ledger"))
    # R-130-14 (OI-637, amending R-130-11's "counts unchanged" for the WARN input only): the WARN
    # reads the WITHIN-RULE residual = hits − outside_repair_rule (the hits the OI-604 repair rule
    # covers). A payload without the key (written before R-130-11) cannot say which hits are
    # outside the rule, so it keeps the old rule — WARN on the total — rather than be silenced.
    outside = residual.get("outside_repair_rule")
    if outside is None:
        warn_population = "total"
        within: int | None = None
        within_rate: float | None = None
        warn_on = rate
    else:
        warn_population = "within_rule"
        within = hits - int(outside)
        within_rate = (within / binds) if binds else None
        warn_on = within_rate
    measured = {
        "census_version": version,
        "hits": hits,
        "binds": binds,
        "rate": rate,
        "whole_ledger": whole_ledger,
        "by_reason": residual.get("by_reason") or {},
        # R-130-11 (OI-637): the MIP-g subclass of `hits` (NOT added to it). None on a payload
        # written before the key existed, never an invented 0.
        "outside_repair_rule": residual.get("outside_repair_rule"),
        "outside_repair_rule_entities": residual.get("outside_repair_rule_entities"),
        # R-130-14: what the WARN compared against `warn_rate`, named so a stored snapshot says it.
        "within_rule_hits": within,
        "within_rule_rate": within_rate,
        "warn_population": warn_population,
        "warn_rate": warn_rate,
        # Session 131 lane FUP (A5 REPORT §5(v)): a capped read says so in the snapshot too.
        "truncated": bool(residual.get("truncated")),
        "cap": residual.get("cap"),
        "truncated_reads": residual.get("truncated_reads") or [],
        # The report-only apertures ride here so one snapshot carries the whole census.
        # OI-674: a capped read of either is a LOWER BOUND; the flag rides with the count.
        "form_collisions": {
            "hits": collisions.get("hits"),
            "entities_scanned": collisions.get("entities_scanned"),
            "examples": (collisions.get("examples") or [])[:5],
            "truncated": bool(collisions.get("truncated")),
            "cap": collisions.get("cap"),
        },
        "fan_in": {
            "groups": fan_in.get("groups"),
            "entities": fan_in.get("entities"),
            "truncated": bool(fan_in.get("truncated")),
            "cap": fan_in.get("cap"),
            "truncated_reads": fan_in.get("truncated_reads") or [],
        },
        "veto_firings": vetoes.get("rows") or [],
        "not_measured": payload.get("not_measured") or list(census.NOT_MEASURED),
    }
    # The old `<= 4` target was an ABSOLUTE count taken on a 27,670-bind corpus and does not
    # transfer to any other one; it is replaced by a rate whose value is recorded PROVISIONAL,
    # with E-final's post-drain reading as the baseline that sets it (build plan A6-7).
    warned = warn_on is not None and warn_on > warn_rate
    detail = (
        (census.WHOLE_LEDGER_PREFIX if whole_ledger else "")
        + f"{hits} / {binds} binds"
        + (f" = {rate:.5f}" if rate is not None else " (no post-epoch binds)")
        + (
            # only when it differs from the total (some hit is outside the rule)
            f"; within the repair rule {within}"
            + (f" = {within_rate:.5f}" if within_rate is not None else "")
            + ", which the WARN reads (R-130-14)"
            if outside
            else ""
        )
        + (
            f" — above the PROVISIONAL warn rate {warn_rate}"
            if warned
            else f" (provisional warn rate {warn_rate})"
        )
        + census.outside_repair_rule_note(residual)
        + census.residual_truncation_note(residual)
        + f"; {collisions.get('hits', 0)} form-collision candidate entities"
        + _lower_bound(collisions)
        + f", {fan_in.get('groups', 0)} fan-in groups"
        + _lower_bound(fan_in)
        + " — report-only"
    )
    return CheckResult(
        check_id="resolution.guard_residual",
        plane=PLANE,
        # FUP review r1 MINOR-1: a read that hit the cap is a LOWER BOUND whose rate is not a
        # reading, so it carries no verdict — UNKNOWN ("could not measure"), detail and measured
        # unchanged (the TRUNCATED note in the detail says why).
        status=UNKNOWN if residual.get("truncated") else (WARN if warned else OK),
        measured=measured,
        evidence=_EVIDENCE,
        # Review F10: NO undo hint. `entities_unmerge` is a WRITE, and this WARN is a
        # candidate list with unmeasured precision, not a verdict that a merge was wrong
        # (invariant 3: merges are reversed by a human on a review item, and the check's own
        # docstring calls this reading report-only). An undo hint pointing at a write from a
        # non-verdict is the wrong nudge; there is no review-queue lever to point at instead.
        undo_hint=None,
        detail=detail,
    )


def _reversals(payload: dict[str, Any], version: str) -> CheckResult:
    rev = payload.get("reversals") or {}
    if "error" in rev:
        return CheckResult(
            check_id="resolution.merge_reversals",
            plane=PLANE,
            status=UNKNOWN,
            measured={"census_version": version, "error": rev["error"]},
            evidence=_EVIDENCE,
            detail=f"reversal read FAILED — {rev['error']}",
        )
    measured = {"census_version": version, **{k: v for k, v in rev.items()}}
    if not rev.get("adjudicated_population"):
        # The post-reset resting state, and the honest one: nothing has been adjudicated, so
        # there is no reversal RATE to read. OK here would be a claim nobody measured.
        return CheckResult(
            check_id="resolution.merge_reversals",
            plane=PLANE,
            status=UNKNOWN,
            measured=measured,
            evidence=_EVIDENCE,
            detail="no adjudicated population — nothing to measure",
        )
    by_action = ", ".join(f"{k}={v}" for k, v in (rev.get("by_action") or {}).items())
    return CheckResult(
        check_id="resolution.merge_reversals",
        plane=PLANE,
        status=OK,
        measured=measured,
        evidence=_EVIDENCE,
        detail=(
            f"{by_action}; entity_merge {rev.get('entity_merge_reversed', 0)} refused of"
            f" {rev.get('entity_merge_decided', 0)} decided — report-only"
        ),
    )


def check_resolution(ctx: HealthContext) -> list[CheckResult]:
    """The three resolution-plane checks, from ONE census payload.

    ``ctx.bound()`` is applied by :func:`km.claims.false_merge_census.build_payload` itself
    (it takes the timeout as an argument), so this check is cost-bounded the same way every
    other one is, and each aperture additionally runs in its own SAVEPOINT — a single failing
    aperture reports UNKNOWN instead of aborting the transaction under the whole suite.
    """
    payload = census.build_payload(
        ctx.conn,
        limit=ctx.thresholds.census_limit,
        statement_timeout=ctx.thresholds.statement_timeout,
        now=ctx.now,
    )
    version = str(payload.get("census_version") or census.CENSUS_VERSION)
    return [
        _coverage(payload, version),
        _residual(payload, version, float(ctx.thresholds.guard_residual_warn_rate)),
        _reversals(payload, version),
    ]
