"""OI-608: the CODE-CLOSED registry of VALIDATED analyzer triples (plan OI608WIRE section 1b(ii)).

A response analyzer registered in the figure stage's cut-retry seam is VALIDATED only when its triple
(analyzer, thresholds_sha, code_sha) equals an entry here. The figure stage's start check (built by the wiring row, W2)
refuses a figure_cut_retry lever that is ON unless the loaded triple is validated — so a threshold edit, a code edit
(a comment included) or a version bump UN-validates the lever until a new pre-registered (d) passes.

This module lives in a SEPARATE file so that adding an entry does not move the code_sha it records. An entry is added by
the certification commit after a pre-registered (d) PASSES (plan section 4) — OR, by OWNER WAIVER, by a commit that
records the waiver in the entry's ``waiver`` field (R-126-7, amending by citation R-123-2, PREREG v1.1 section 1 and plan
OI608WIRE section 4; addendum D-IMPL-336). An entry whose ``waiver`` is not None is UNCERTIFIED: no (d) passed for it,
its ``prereg_tag`` / ``result_path`` name the set it was re-scored on in-sample and that reading, not a certification.

CODE_SHA is computed ONCE, at import, over the bytes of the analyzer module this process loaded (the OI-437 rule: the
digest is over the file's bytes). The figure stage imports this module at its module top, so the hash is taken at worker
process start, never lazily at stage start.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final

from km.ingest import response_analyzer

__all__ = ["ANALYZER", "CODE_SHA", "THRESHOLDS_SHA", "VALIDATED", "Validation"]


@dataclass(frozen=True)
class Validation:
    """One analyzer triple the door accepts and the evidence for it: a certification, or (``waiver`` set) an owner
    waiver standing in for one. ``waiver`` is REQUIRED (no default, Fable branch review r1 MINOR-3): every entry states
    its route, so an entry that forgets the field fails to construct instead of silently reading as certified."""

    analyzer: str  # e.g. "oi608-ra@2"
    thresholds_sha: str
    code_sha: str  # sha256 of response_analyzer.py's bytes
    # under a waiver: prereg_tag = the set it was re-scored on, result_path = that in-sample re-score (NOT a pass)
    prereg_tag: str  # the annotated, pushed PREREG tag of the (d)
    result_path: str  # the committed scored reading
    d_impl: str  # the addendum decision recording the certification (or the waiver)
    #: None = certified by a passing (d), passed EXPLICITLY; else the owner ruling that WAIVED the (d) — UNCERTIFIED
    waiver: str | None


#: The loaded analyzer's identity, read once at import.
ANALYZER: Final = response_analyzer.ANALYZER
THRESHOLDS_SHA: Final = response_analyzer.THRESHOLDS_SHA
CODE_SHA: Final = hashlib.sha256(Path(response_analyzer.__file__).read_bytes()).hexdigest()

#: analyzer label -> Validation.
VALIDATED: Final[Mapping[str, Validation]] = MappingProxyType(
    {
        # UNCERTIFIED — OWNER WAIVER R-126-7 (D-IMPL-336). ra@2 met R-126-3's goals (both failed approvals fixed, 0
        # regressions on the leg, the session-122 validation sets, W1's parity set and the self-test fixture) but NO (d)
        # PASSED: re-scored IN-SAMPLE on the L-608 set (the set it was tuned on; probes/rescore_insample.out) it reads
        # INCONCLUSIVE-NONDISCRIMINATING by that set's construction — B-L(all) n 21, allow 1, analyzer approves 0;
        # B-G(all) n 26, allow 2, blocks 0; n(G at 2,048) = 0. A FRESH DISCRIMINATING HELD-OUT SET IS OWED
        # (eval/reports/session-126/oi608-improve/RECOMMENDATION.txt section 6, with the numeric stratum the Fable branch
        # review r1 named). Monitored in future ingests. The withhold of R-123-3 (W5) is NOT covered by this waiver.
        # code_sha is over response_analyzer.py's bytes at 972eb7892 (OI-437: a comment edit moves it — then
        # tests/unit/ingest/test_figure_stage_analyzer.py::test_validated_entries_match_loaded_code reddens at the gate).
        # HISTORY since ra@3 (session 128): no longer the loaded analyzer, so its triple can never pass the door again; kept
        # so the registry records every analyzer that has gated the retry and under what route.
        "oi608-ra@2": Validation(
            analyzer="oi608-ra@2",
            thresholds_sha="d6599f94f097404f104d28266e15dd5152dc5fdcaa4d210448c4cb243dd57aec",
            code_sha="d06d0182e087d255a9beef7bc9ffe54bb733c148b3727530ae72db1b10c52168",
            prereg_tag="prereg-oi608-figure-d-v1.1",
            result_path="eval/reports/session-126/oi608-improve/probes/rescore_insample.out",
            d_impl="D-IMPL-336",
            waiver="R-126-7",
        ),
        # CERTIFIED — OWNER RULING R-129-9 (eval/reports/session-129/owner-rulings.txt): oi608-ra@3 is VALIDATED for
        # figure-text loops by its pre-registered held-out (d), V608 (plan eval/reports/session-128/v608/PLAN.txt pair A;
        # PREREG eval/packs/oi608/PREREG-oi608-figure-d-v2.md, annotated tag prereg-oi608-figure-d-v2). Verdict PASS at
        # step "(4) score_heldout steps 3-6", sides_failed [] (result_path, sha256
        # 60297574f83088b33b226852d33da3e83c44a7d63436b1bc5eb4d7779c1417b9; its pins name THIS triple and that tag; the
        # Fable reading review eval/reports/session-129/v608/REVIEW-fable-reading-r1.txt re-ran the scorer byte-equal;
        # the relay is eval/reports/session-129/v608/READING.txt). B-L: 4 approved of 130 loops (allow 12; Wilson 95 %
        # 1.2-7.6 %); B-G: 12 blocked of 122 goods (allow 22; 5.7-16.4 %, below the 25 % fail line); A/B disagree 0 of 282.
        # SCOPE: figure-text loops in documents like the cut set — 80 % of its 157 cut documents come from four publishers
        # (TI, Bank of Russia, IPCC, Microchip); a claim beyond them is not measured. RESIDUALS (recorded by the ruling):
        # a rater error shared by the Opus raters is unmeasurable (FAIL-ward); a loop that fools the analyzer AND the raters
        # is invisible to any model-only test; one document was lost to an engine outage; the stop was batch_exhausted with
        # an L margin of 5 over the floor (meter T 10593 of the 12,000 cap, c7/08-meter.out). History: ra@3 (one threshold moved,
        # numeric_drift_nonzero_min 0.50 -> 0.40, R-128-7 (3)) shipped under R-126-7's waiver extended to it (R-128-8)
        # until this certification replaced the waiver; the triple is UNCHANGED by it. d_impl: the session-129 records
        # pass's decision of record for R-129-9 — PROVISIONAL number, renumber here if that pass takes another id (this
        # file is outside code_sha, so a renumber moves nothing). code_sha is over response_analyzer.py's bytes as
        # committed by lane V1 (OI-437: a comment edit moves it — then
        # tests/unit/ingest/test_figure_stage_analyzer.py::test_validated_entries_match_loaded_code reddens).
        "oi608-ra@3": Validation(
            analyzer="oi608-ra@3",
            thresholds_sha="8c421b46a5f7cbf2df4549d7a9e6a63597212d3b444046cf71048c035775fa49",
            code_sha="a92b92da52cb566768eb2d18bb97c9aac0ea3d20fd7fb1a161d88e5f902526ba",
            prereg_tag="prereg-oi608-figure-d-v2",
            result_path="eval/reports/session-129/v608/score/score.json",
            d_impl="D-IMPL-339",
            waiver=None,
        ),
    }
)
