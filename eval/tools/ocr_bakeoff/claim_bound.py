"""Derive the §2.4 CLAIM-DIFFERENTIAL bound from two incumbent replicate T-G2 reports.

NUMBERS AND PROVENANCE ONLY. Nothing here emits a verdict: the output carries no ``PASS``,
``FAIL`` or ``FLIP`` token and a test asserts that. The one threshold it reports is the
pre-registered **admissibility** floor, and "clears / does not clear the 0.10 floor" is
admissibility language, never a verdict (PREREG-oi11 §5.3).

THE KEY PATH, read off the frozen E-final report
``eval/reports/session-78/e-final/g4-3-oi177/tg2-report.json``::

    report["channels"]["c3_claim_differential"]["summary"]["headline"]["by_tier"]["light"]["recall_strict"]
                                                                       ^^^^^^^^ also "medium", …

KEY PATHS, stated exactly (executed check: main's
``eval/reports/session-97/w8-4/step2b/probes/construct_d.txt`` at ``fa64fd6a``)::

    channels.c3_claim_differential.summary.headline.overall.recall_strict
    channels.c3_claim_differential.summary.headline.excluding_quarantined_halves.recall_strict
        -> POOLED OVER TIERS. Reported beside the bar; never the bar.
    channels.c3_claim_differential.summary.headline.by_tier.light.recall_strict
        -> the tier curve INCLUDING quarantined pairs. Reported beside the bar; never the bar.
    channels.c3_claim_differential.per_pair
        -> THE BAR: pooled sum(matched_strict) / sum(denominator) over rows with
           degradation_tier == "light" AND an EMPTY quarantined_halves list.

⚠ **The report carries the two VARIANTS only at the TOP of ``headline``** — ``overall`` and
``excluding_quarantined_halves`` are siblings of ``by_tier``, and ``by_tier`` is computed over the
FULL headline set (``score_ocr_differential.py`` builds it as ``_curve([o for o in headline if
o.degradation_tier == tier])``). So ``by_tier.light.recall_strict`` **is** the light tier's
``overall`` variant, and the light tier's ``excluding_quarantined_halves`` variant **does not
exist in the file**. §2.4's bar reads ``excluding_quarantined_halves``, so this module DERIVES the
per-tier excluded variant from ``per_pair`` by the scorer's own ``_curve`` rule — pairs of that
tier, in the headline set, with no ``quarantined_halves``, pooled as
``sum(matched_strict) / sum(denominator)`` — and cross-checks its own ``overall`` derivation
against the report's stored ``by_tier`` value, so a scorer change that moved the aggregation shows
up as a disagreement rather than as a silently different bound.

THE RULE (W8-4 session-97 task plan §2.4, as amended at the round-1 plan review, MAJOR 7)::

    admissibility : light must clear 0.10 on BOTH replicates, read on
                    `excluding_quarantined_halves`  (reported per replicate as
                    `clears_min_base_rate`, never as a verdict word)
    spread        = |r1 - r2|
    bound         = -max(0.01, spread)          (abs-delta, non-regression)
    tolerance     = 0.01                        (a FIXED convention, independent of the bound)
    s_max         = 0.25 * r_inc                (the spread cap)
    r_inc         = mean(r1, r2)
    convention_floor_applied = spread < 0.01
    report_only_reason = "spread_cap" when spread > s_max

0.01 is a pre-registered CONVENTION, not a measured noise floor (D-IMPL-253's warning applies:
surviving it is not evidence). It is also why the tolerance is FIXED rather than another copy of
the spread: a tolerance that tracked the spread would double every widening of the bound, so a
noisy incumbent would buy itself twice the room — the bound already carries the noise.

VOID flags (the reading is not taken, regardless of the numbers):
  * any pair of the tier not ``both_present`` (read off ``per_pair``'s ``db_state``);
  * a transport-failure census above zero, OR a census that says it is INCOMPLETE (a count from a
    ledger that dropped records is a lower bound, and a lower bound of 0 clears "> 0" while telling
    you nothing). The T-G2 scorer emits none and is pinned, so the census is produced by
    ``eval/tools/ocr_bakeoff/transport_census.py`` off the arm's own gateway ledger and written by
    ``run-arm.sh`` to ``<armdir>/transport-census.json``; this module reads it beside the report
    (or from ``--rep1-census``/``--rep2-census``). No file ⇒ ``transport_census: null`` and
    ``transport_census_absent: true`` — ABSENT, never zero — and the bar goes report-only with
    ``"census_absent"`` in ``report_only_reasons`` (``report_only_reason`` is only the FIRST
    entry, in the fixed precedence below). (D-O-3.)

The frozen E-final reading is reported BESIDE ``r1``/``r2`` as ``efinal_light_recall_strict``: a
third, non-replicate point from different code against a different database. It is never an input.

THE CANDIDATE ARM (W8-4 session-98 step 3, row 2). ``--candidate`` classifies a candidate arm's
T-G2 report against the derived bound. Until step 3 it ran ``tier_reading`` alone: the
:func:`replicate` wrapper — which computes ``void``, reads the transport census and checks the
engine identity — was never applied to it, and there was no flag to pass one, so the tool would
print a ``classification`` for an arm that is VOID by the step-3 plan's §2.8. ``--candidate-census``
and ``--candidate-identity`` close that: the candidate now runs through the SAME
:func:`replicate` void logic (pairs not ``both_present``, a non-zero or INCOMPLETE transport
census) plus the arm's ``identity-moved.txt``, and a VOID candidate carries ``void`` +
``void_reasons`` and **no** ``classification`` at all. The ``--rep1`` / ``--rep2`` path is
unchanged: an identity file is read only when one is named or found beside the candidate.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

#: The pre-registered admissibility floor on the incumbent base rate (PREREG-oi11 §5.3).
MIN_BASE_RATE = 0.10
#: The pre-registered convention floor on the bound's width, and the fixed tolerance.
CONVENTION_FLOOR = 0.01
TOLERANCE = 0.01
#: The spread cap, as a fraction of r_inc: beyond it the replicates are too far apart for the
#: bound to mean anything and the bar is report-only.
SPREAD_CAP_FRACTION = 0.25
#: The only tier §2.4 bounds. `medium` is read too, as the known-worse case.
TIER = "light"
#: The scorer's OWN headline membership rule, reproduced so the bar's population is the one the
#: report's curves are built over: `summarize_claim_outcomes` (`score_ocr_differential.py`
#: ~:1633-1700) keeps `db_state == "both_present" and denominator > 0` as `scored`, then splits
#: `scored` into `headline` (`scope_state in {"not_capped", "scoped"}`) and `lower_bound`
#: (`cap_unscopable`). The cap slice is HELD OUT of every curve on purpose — those pairs' digital
#: halves carry content beyond the render cap their scan halves were never given, so their recall
#: is a LOWER BOUND, not a reading. A bar that pooled them would move with the render cap.
#: On the frozen report the 18 light pairs are 13 `not_capped` + 5 `scoped`, none `cap_unscopable`,
#: so the filter changes nothing there and the recompute stays 0.10334.
HEADLINE_SCOPE_STATES = ("not_capped", "scoped")

CHANNEL_KEY = "c3_claim_differential"


def _c3(report: dict[str, Any]) -> dict[str, Any]:
    try:
        return report["channels"][CHANNEL_KEY]
    except (KeyError, TypeError) as exc:  # pragma: no cover - shape guard
        raise SystemExit(f"report carries no channels.{CHANNEL_KEY}: {exc}") from exc


def tier_reading(report: dict[str, Any], tier: str) -> dict[str, Any]:
    """Both variants of one tier's ``recall_strict``, plus the VOID inputs.

    ``overall`` comes from the report's stored ``by_tier`` cell; ``excluding_quarantined_halves``
    is derived from ``per_pair`` (the file has no per-tier variant — see the module docstring).
    """
    channel = _c3(report)
    summary = channel["summary"]
    stored = (summary["headline"]["by_tier"] or {}).get(tier) or {}
    per_pair = channel.get("per_pair") or []

    of_tier = [p for p in per_pair if p.get("degradation_tier") == tier]
    # The scorer's `headline` membership, reproduced so the derived variant is the same
    # population the stored cell was computed over.
    headline = [
        p
        for p in of_tier
        if p.get("db_state") == "both_present"
        and (p.get("denominator") or 0) > 0
        and p.get("scope_state") in HEADLINE_SCOPE_STATES
    ]
    unquarantined = [p for p in headline if not p.get("quarantined_halves")]

    def _pooled(rows: list[dict[str, Any]]) -> float | None:
        denom = sum(r.get("denominator") or 0 for r in rows)
        if not denom:
            return None
        return sum(r.get("matched_strict") or 0 for r in rows) / denom

    # The bar's population stated the coordinator's way — tier rows with an EMPTY
    # `quarantined_halves`, with no other filter — recorded beside the scorer-faithful one so a
    # disagreement between the two is visible rather than a silent choice of rule.
    plain_unquarantined = [p for p in of_tier if not p.get("quarantined_halves")]
    derived_overall = _pooled(headline)
    stored_overall = stored.get("recall_strict")
    agrees = (
        derived_overall is not None
        and stored_overall is not None
        and math.isclose(derived_overall, stored_overall, rel_tol=1e-9, abs_tol=1e-12)
    )
    return {
        "tier": tier,
        "overall": stored_overall,
        "overall_derived_from_per_pair": derived_overall,
        "overall_agrees_with_stored": agrees,
        "excluding_quarantined_halves": _pooled(unquarantined),
        "excluding_quarantined_halves_plain": _pooled(plain_unquarantined),
        "bar_population_rules_agree": (
            _pooled(unquarantined) is not None
            and _pooled(plain_unquarantined) is not None
            and math.isclose(
                _pooled(unquarantined),  # type: ignore[arg-type]
                _pooled(plain_unquarantined),  # type: ignore[arg-type]
                rel_tol=1e-9,
                abs_tol=1e-12,
            )
        ),
        "headline_pooled_over_tiers": {
            variant: ((summary["headline"].get(variant) or {}).get("recall_strict"))
            for variant in ("overall", "excluding_quarantined_halves")
        },
        "pairs": stored.get("pairs"),
        "pairs_in_headline": len(headline),
        "pairs_quarantined": len(headline) - len(unquarantined),
        "pairs_of_tier": len(of_tier),
        "pairs_by_scope_state": {
            state: sum(1 for p in of_tier if p.get("scope_state") == state)
            for state in sorted({str(p.get("scope_state")) for p in of_tier})
        },
        "pairs_excluded_by_scope": sorted(
            str(p.get("slug"))
            for p in of_tier
            if p.get("db_state") == "both_present"
            and (p.get("denominator") or 0) > 0
            and p.get("scope_state") not in HEADLINE_SCOPE_STATES
        ),
        "db_states": sorted({str(p.get("db_state")) for p in of_tier}),
        "pairs_not_both_present": sorted(
            str(p.get("slug")) for p in of_tier if p.get("db_state") != "both_present"
        ),
        "clears_min_base_rate": (
            None
            if _pooled(unquarantined) is None
            else bool(_pooled(unquarantined) >= MIN_BASE_RATE)
        ),
        "min_base_rate": MIN_BASE_RATE,
    }


def census_path_for(report_path: Path) -> Path:
    """Where `run-arm.sh` writes the arm's census, relative to its T-G2 report.

    The report lands at ``<armdir>/tg2/tg2-report.json`` and the census beside it at
    ``<armdir>/transport-census.json``.
    """
    return report_path.parent.parent / "transport-census.json"


def transport_census(report_path: Path, explicit: Path | None = None) -> dict[str, Any] | None:
    """The D-O-3 census for one replicate, or ``None`` when no census file exists.

    ``None`` means ABSENT — not zero. A reader that treated a missing census as zero would turn
    "we never counted" into "there were none", which is the whole reason the field is recorded.
    On a LIVE replicate `run-arm.sh` ALWAYS writes this file after DRAINED, so an absent census
    there means the arm died between DRAINED and the scorer, or this tool was pointed at the wrong
    tree — either way the replicate carries no bound (``"census_absent"`` joins
    ``report_only_reasons``). The
    FROZEN E-final report has no arm and no ledger; it is the third point, never a replicate.

    What the census adds beyond the job-status door, stated from an EXECUTED probe: a gateway 408
    does NOT leave an extract job ``done``. It raises out of ``km.claims.extract._generate_or_none``
    (only a context-overflow 400 / ``length`` / ``repetition_detected`` become ``None``), through
    ``run_fanout``, into ``km/orchestrator/core.py:679``'s ``_fail_or_retry``, burning one of
    ``[orchestrator].max_attempts = 3``; three failures make the job ``failed`` and `run-arm.sh`
    exits 4. The census is the STRICTER door beside that one: when a LATER orchestrator attempt
    succeeds the job ends ``done`` having lost nothing, yet the ledger still carries the earlier
    ``final`` non-``ok`` row and §2.4's "census > 0 ⇒ VOID" applies. Conservative by design — a
    VOID costs a re-run, a missed loss costs a wrong bound.

    The census is produced by `eval/tools/ocr_bakeoff/transport_census.py` off the arm's own
    gateway ledger — NOT by the T-G2 scorer, which emits no such key and is pinned.
    """
    path = explicit if explicit is not None else census_path_for(report_path)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    data["census_path"] = str(path)
    return data


def identity_path_for(report_path: Path) -> Path:
    """Where `run-arm.sh` writes the arm's five-key identity verdict, beside its census."""
    return report_path.parent.parent / "identity-moved.txt"


def identity_moved(report_path: Path, explicit: Path | None = None) -> dict[str, Any]:
    """The arm's ``identity-moved.txt``, read as a fact — ABSENT is never ``false``.

    `run-arm.sh` writes one line, ``identity_moved=<true|false> (<detail>)``. A missing file
    means the question was not answered; an UNPARSABLE one means it was answered in a spelling
    this reader does not know. Neither is evidence the identity held, so both are recorded as
    ``moved: null`` with the reason, and the caller decides (the step-3 plan §2.8 voids only on
    a stated ``true``; an absent file is reported, never silently cleared).
    """
    path = explicit if explicit is not None else identity_path_for(report_path)
    if not path.is_file():
        return {"moved": None, "absent": True, "path": str(path), "line": None}
    line = path.read_text(encoding="utf-8").strip()
    token = line.split("(", 1)[0].strip().lower()
    moved: bool | None = None
    if token == "identity_moved=true":
        moved = True
    elif token == "identity_moved=false":
        moved = False
    return {"moved": moved, "absent": False, "path": str(path), "line": line}


def replicate(
    report: dict[str, Any],
    label: str,
    path: Path,
    tier: str = TIER,
    census_path: Path | None = None,
    identity_file: Path | None = None,
    read_identity: bool = False,
) -> dict[str, Any]:
    reading = tier_reading(report, tier)
    census = transport_census(path, census_path)
    failures = None if census is None else census.get("transport_failures")
    # `complete` is absent from a hand-written or older census file; treat that as "not stated",
    # which is not the same as False. A census that SAYS it is incomplete is a lower bound, and a
    # lower bound of 0 clears "> 0" while telling you nothing.
    census_complete = None if census is None else census.get("complete")
    void_reasons: list[str] = []
    if reading["pairs_not_both_present"]:
        void_reasons.append(
            f"{len(reading['pairs_not_both_present'])} {tier} pair(s) not both_present"
        )
    if failures is not None and failures > 0:
        void_reasons.append(
            f"transport_failures {failures} > 0 on the claim-plane aliases "
            f"({census.get('failing_models') if census else None})"
        )
    if census_complete is False:
        # VOID, not report-only. The count from an incomplete ledger is a LOWER BOUND (the ledger
        # module's own words), so a `0` here does not mean "no transport failures" — it means the
        # question was not answered, and §2.4 makes an unanswered census a VOID rather than a bar
        # that quietly loosens. The reasons are named so the operator knows whether to re-run
        # (dropped records: the buffer overflowed) or to fix the host (writer give-ups: a full disk).
        void_reasons.append(
            "the transport census is INCOMPLETE "
            f"({census.get('incomplete_reasons') if census else None}) — its count is a lower "
            "bound, so it cannot clear the > 0 rule"
        )
    identity = (
        identity_moved(path, identity_file)
        if (read_identity or identity_file is not None)
        else None
    )
    if identity is not None and identity["moved"] is True:
        void_reasons.append(f"the serving identity moved during the arm ({identity['line']})")
    if identity is not None and identity["moved"] is None:
        # `run-arm.sh` ALWAYS writes this file after the arm's after-snapshot, so on a live arm
        # an ABSENT file means the arm died before that snapshot and an UNPARSABLE one means it
        # was answered in a spelling this reader does not know. Row 4 requires
        # `identity_moved == false` QUOTED; "unanswered" is not that, and an unanswered
        # identity question is a VOID rather than a classification (review round 1, MINOR 5).
        void_reasons.append(
            "the serving identity is not answered for this arm: "
            + (
                f"{identity['path']} is absent"
                if identity["absent"]
                else f"{identity['path']} reads {identity['line']!r}, which is not "
                "identity_moved=true|false"
            )
        )
    if reading["excluding_quarantined_halves"] is None:
        void_reasons.append(f"no scorable {tier} pair carried a denominator")
    if reading["overall"] is not None and not reading["overall_agrees_with_stored"]:
        void_reasons.append(
            "the per_pair-derived overall does not reproduce the report's stored by_tier cell"
        )
    return {
        "label": label,
        "report": str(path),
        "generated_at": report.get("generated_at"),
        "database": (report.get("database") or {}).get("name")
        if isinstance(report.get("database"), dict)
        else report.get("database"),
        "reading": reading,
        # ABSENT (null) when no census file was produced — never read as "none occurred".
        "transport_census": census,
        "transport_failures": failures,
        "transport_census_absent": census is None,
        "transport_census_complete": census_complete,
        # Present only on an arm whose identity file was asked for (the candidate); the
        # --rep1/--rep2 path is byte-unchanged.
        **({"identity": identity} if identity is not None else {}),
        "void": bool(void_reasons),
        "void_reasons": void_reasons,
    }


def classify(candidate: float, *, r_inc: float, bound: float, tolerance: float) -> str:
    """The three NEUTRAL labels. Never PASS/FAIL/FLIP — this module decides nothing.

    ``inside_bound``    : at or above ``r_inc + bound`` (no regression beyond the bound)
    ``within_tolerance``: below the bound but by at most ``tolerance``
    ``beyond_tolerance``: below the bound by more than ``tolerance``
    """
    floor = r_inc + bound
    if candidate >= floor:
        return "inside_bound"
    if candidate >= floor - tolerance:
        return "within_tolerance"
    return "beyond_tolerance"


def derive(
    rep1: dict[str, Any],
    rep2: dict[str, Any],
    *,
    efinal: dict[str, Any] | None = None,
    candidate: dict[str, Any] | None = None,
    candidate_arm: dict[str, Any] | None = None,
    tier: str = TIER,
) -> dict[str, Any]:
    """§2.4, applied. Numbers and provenance; no verdict."""
    reps = [rep1, rep2]
    admissible = all(r["reading"]["clears_min_base_rate"] for r in reps)
    any_void = any(r["void"] for r in reps)

    r1 = rep1["reading"]["excluding_quarantined_halves"]
    r2 = rep2["reading"]["excluding_quarantined_halves"]

    out: dict[str, Any] = {
        "rule": "w8-4-session-97-step2b-§2.4 (round-1 fold MAJOR 7)",
        "tier": tier,
        "variant_read_for_the_bound": "excluding_quarantined_halves",
        "replicates": reps,
        "admissible": bool(admissible),
        "admissibility_note": (
            "'clears / does not clear the 0.10 floor' is ADMISSIBILITY language: it decides "
            "whether the tier may CARRY a bound at all. It is never a verdict."
        ),
        "void": any_void,
        "min_base_rate": MIN_BASE_RATE,
        "convention_floor": CONVENTION_FLOOR,
        "tolerance_convention": TOLERANCE,
        "spread_cap_fraction": SPREAD_CAP_FRACTION,
        "efinal_light_recall_strict": None,
        "efinal_note": (
            "the frozen E-final reading, reported beside r1/r2 as a third, non-replicate point "
            "(different code, different database). It is NEVER an input to the bound."
        ),
    }
    if efinal is not None:
        efinal_reading = tier_reading(efinal, tier)
        # m5: like-for-like. r1/r2 are the `excluding_quarantined_halves` recompute, so the third
        # point reports THAT variant under the headline key and names the other beside it. On the
        # frozen report they coincide (0 light pairs quarantined) — which is a fact about that
        # report, not a licence to quote either one.
        out["efinal_light_recall_strict"] = efinal_reading["excluding_quarantined_halves"]
        out["efinal_light"] = {
            "excluding_quarantined_halves": efinal_reading["excluding_quarantined_halves"],
            "overall": efinal_reading["overall"],
            "pairs_quarantined": efinal_reading["pairs_quarantined"],
            "variant_reported_as_efinal_light_recall_strict": "excluding_quarantined_halves",
        }

    if r1 is None or r2 is None:
        out["bound"] = None
        out["report_only"] = True
        out["report_only_reason"] = "a replicate carried no reading"
        return out

    spread = abs(r1 - r2)
    r_inc = (r1 + r2) / 2
    bound = -max(CONVENTION_FLOOR, spread)
    s_max = SPREAD_CAP_FRACTION * r_inc

    reasons: list[str] = []
    if not admissible:
        reasons.append("base_rate")
    if any_void:
        reasons.append("void")
    # m-C: an ABSENT census on a replicate is not a clean bill. `run-arm.sh` always writes one, so
    # its absence means the arm did not finish or this is the wrong tree. Report-only rather than
    # VOID, because the numbers themselves may be perfectly good — what is missing is the evidence
    # that nothing was lost getting them.
    if any(r["transport_census_absent"] for r in reps):
        reasons.append("census_absent")
    if spread > s_max:
        reasons.append("spread_cap")

    out.update(
        {
            "r1": r1,
            "r2": r2,
            "r_inc": r_inc,
            "spread": spread,
            "s_max": s_max,
            "bound": bound,
            "tolerance": TOLERANCE,
            "convention_floor_applied": bool(spread < CONVENTION_FLOOR),
            "report_only": bool(reasons),
            # The FIRST reason in a fixed precedence, so the field is one string the way the
            # fold names it ("report_only_reason: spread_cap"); every reason is listed beside it.
            "report_only_reason": reasons[0] if reasons else None,
            "report_only_reasons": reasons,
        }
    )

    if candidate is not None:
        c_reading = tier_reading(candidate, tier)
        c = c_reading["excluding_quarantined_halves"]
        # `candidate_arm` is the :func:`replicate` block for the candidate: its VOID predicate
        # is the SAME one the replicates run through (§2.8). A VOID arm carries NO
        # classification — not a null one and not a bad one: the reading is withheld.
        arm_void = bool(candidate_arm and candidate_arm.get("void"))
        block: dict[str, Any] = {
            "reading": c_reading,
            "recall_strict": c,
            "delta_vs_r_inc": None if c is None else c - r_inc,
            "void": arm_void,
            "void_reasons": list((candidate_arm or {}).get("void_reasons") or []),
        }
        if candidate_arm is not None:
            for key in (
                "transport_census",
                "transport_failures",
                "transport_census_absent",
                "transport_census_complete",
                "identity",
            ):
                if key in candidate_arm:
                    block[key] = candidate_arm[key]
        if not arm_void:
            block["classification"] = (
                None if c is None else classify(c, r_inc=r_inc, bound=bound, tolerance=TOLERANCE)
            )
        out["candidate"] = block
    return out


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=(
            "Derive the §2.4 claim-differential bound from two incumbent replicate T-G2 reports. "
            "Numbers only — this tool emits no verdict."
        )
    )
    ap.add_argument("--rep1", type=Path, required=True, help="replicate 1 tg2-report.json")
    ap.add_argument("--rep2", type=Path, required=True, help="replicate 2 tg2-report.json")
    ap.add_argument(
        "--efinal",
        type=Path,
        default=None,
        help="the frozen E-final tg2-report.json, reported beside r1/r2 and never an input",
    )
    ap.add_argument(
        "--candidate",
        type=Path,
        default=None,
        help="a candidate arm's tg2-report.json, classified against the derived bound (step 3)",
    )
    ap.add_argument(
        "--rep1-census",
        type=Path,
        default=None,
        help="replicate 1 transport-census.json (default: beside its run root's tg2/ directory)",
    )
    ap.add_argument(
        "--rep2-census", type=Path, default=None, help="replicate 2 transport-census.json"
    )
    ap.add_argument(
        "--candidate-census",
        type=Path,
        default=None,
        help="the candidate arm's transport-census.json (default: beside its run root's tg2/ "
        "directory). With --candidate this applies the SAME void logic the replicates run "
        "through; a VOID candidate is classified not at all",
    )
    ap.add_argument(
        "--candidate-identity",
        type=Path,
        default=None,
        help="the candidate arm's identity-moved.txt (default: beside its census)",
    )
    ap.add_argument("--tier", default=TIER)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)

    r1 = replicate(_load(args.rep1), "rep1", args.rep1, args.tier, args.rep1_census)
    r2 = replicate(_load(args.rep2), "rep2", args.rep2, args.tier, args.rep2_census)
    candidate_report = _load(args.candidate) if args.candidate else None
    candidate_arm = (
        replicate(
            candidate_report,
            "candidate",
            args.candidate,
            args.tier,
            args.candidate_census,
            args.candidate_identity,
            read_identity=True,
        )
        if candidate_report is not None
        else None
    )
    result = derive(
        r1,
        r2,
        efinal=_load(args.efinal) if args.efinal else None,
        candidate=candidate_report,
        candidate_arm=candidate_arm,
        tier=args.tier,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"{args.out}: bound={result.get('bound')} tolerance={result.get('tolerance')} "
        f"r_inc={result.get('r_inc')} spread={result.get('spread')} "
        f"report_only={result.get('report_only')} reason={result.get('report_only_reason')}"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
