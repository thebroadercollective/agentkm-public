"""kmeval recurring-issue engine (DESIGN §6). Importing this package registers EVERY detector: the common ones
and the three suite modules (so a registry never depends on which scorer happened to be built first)."""

from kmeval.issues import adjudication_detectors as adjudication_detectors
from kmeval.issues import detectors as detectors
from kmeval.issues import extract_detectors as extract_detectors
from kmeval.issues import generate_detectors as generate_detectors
from kmeval.issues.engine import (
    MAX_EXAMPLES,
    DetectorContext,
    DetectorDef,
    Hit,
    IssueResult,
    Threshold,
    detector,
    disqualifiers,
    registered,
    run_detectors,
    thresholds_from,
    unimplemented,
)

adjudication_detectors.register()
extract_detectors.ensure_registered()

__all__ = [
    "MAX_EXAMPLES",
    "DetectorContext",
    "DetectorDef",
    "Hit",
    "IssueResult",
    "Threshold",
    "adjudication_detectors",
    "detector",
    "detectors",
    "disqualifiers",
    "extract_detectors",
    "generate_detectors",
    "registered",
    "run_detectors",
    "thresholds_from",
    "unimplemented",
]
