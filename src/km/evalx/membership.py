"""Manifest-membership pre-flight for gold suites (OI-341 rider (b)) — PURE, NOT YET WIRED.

E-final §G.10 scheduled the ``retrieval`` and ``task`` gold suites live against the 671-document
real corpus. Their 35 anchor documents are Wave-2 synthetic files that are not in that corpus, so
every judgment was dropped at gold mapping and the harness reported ``retrieval_recall_min``
0.0000 / ``task_fact_score_min`` 0.1328 — numbers that READ as "the system found nothing" and
MEAN "there was no gold". Nothing in the harness separated the two (OI-341).

This module is the deterministic half of the fix: given a gold suite's items and a corpus
manifest, say what fraction of the suite's ANCHOR documents the corpus actually contains. It is
deliberately:

* **pure** — no database, no model calls, no config; a manifest file and a list of gold items;
* **unwired** — ``km-eval run`` does not call it yet. Wiring it (and the ``GateSkip``
  "SKIPPED (unmeasured)" collapse it keys, plus the exit-code decision) is a behavioural change
  that belongs to the executed plan, pre-registered first:
  ``docs/plans/session-81/oi341-fable-silver-retrieval-task-plan.md`` §7 and
  ``eval/packs/retrieval-silver/PREREG-oi341.md``;
* **wrapper-tolerant** — it reads the PROMOTED real manifest, whose entry list sits under
  ``files`` (``eval/real/corpus/manifest.json``). :func:`km.evalx.goldset._load_corpus_manifest`
  accepts only ``documents``/``entries`` and therefore loads that manifest as EMPTY; widening the
  loader itself is a behavioural change and is left to the plan.

The FLOOR is not set here. A floor is a pre-registered constant of the run that reads it; this
module only computes the fraction and answers :meth:`MembershipReport.is_absence` for a floor the
caller supplies.

**What this is NOT.** Manifest membership is not "the document is ingested", and it is not the
``gold_located_fraction`` gate:

* the 21 quarantined documents of the E-final corpus ARE manifest members;
* the 2 ``eml_attachment_children`` (671 ingested = 669 manifest files + 2 children) are NOT — they
  have no ``files[]`` row, the live retrieval adapter emits ``unmapped:<doc_id>`` for their chunks,
  and a gold anchored on one reads MISSING here. Such subjects are refused at draw time;
* locating a judgment's span in canonical text is a different, later instrument (the adapter's
  mapping report). This module is the EARLY refusal; that one is the gate.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "MembershipReport",
    "manifest_entries",
    "membership_report",
    "retrieval_anchor_docs",
    "task_anchor_docs",
]

#: Wrapper keys a corpus manifest may hold its entry list under. ``files`` is the promoted real
#: manifest (``eval/real/corpus/manifest.json``, ``manifest_version`` 2); ``documents``/
#: ``entries`` are the synthetic/eval-corpus wrappers ``goldset`` already knows.
_ENTRY_KEYS = ("documents", "entries", "files")


def manifest_entries(path: Path | str) -> dict[str, dict[str, Any]]:
    """Corpus-manifest entries keyed by ``path``.

    Unlike :func:`km.evalx.goldset._load_corpus_manifest` this RAISES rather than degrading to
    ``None``: a pre-flight that cannot read the manifest it was asked about has established
    nothing, and a silent ``{}`` would reproduce exactly the absence-looks-like-a-reading defect
    it exists to prevent.
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"corpus manifest not found: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"corpus manifest unreadable: {p}: {exc}") from exc
    if isinstance(data, list):
        entries: Any = data
    elif isinstance(data, dict):
        entries = next((data[k] for k in _ENTRY_KEYS if isinstance(data.get(k), list)), [])
    else:
        entries = []
    return {e["path"]: e for e in entries if isinstance(e, dict) and "path" in e}


def retrieval_anchor_docs(items: Iterable[Any]) -> set[str]:
    """Every ``judgment.doc`` a retrieval gold suite cites (its anchor documents)."""
    return {j.doc for item in items for j in getattr(item, "judgments", ())}


def task_anchor_docs(items: Iterable[Any]) -> set[str]:
    """Every ``required_citation_docs`` entry a task gold suite cites."""
    return {doc for item in items for doc in getattr(item, "required_citation_docs", ())}


@dataclass(frozen=True)
class MembershipReport:
    """How much of a gold suite's anchor set the corpus under test actually contains."""

    anchors: int
    present: int
    missing: tuple[str, ...]

    @property
    def membership_fraction(self) -> float:
        """``present / anchors``; **0.0 when the suite has no anchors at all**.

        A gold suite with no anchor document cannot be located in any corpus, so the degenerate
        case is the same defect as total absence and must never read as a perfect 1.0.
        """
        if self.anchors == 0:
            return 0.0
        return self.present / self.anchors

    def is_absence(self, *, floor: float) -> bool:
        """True when the reading must be treated as ABSENCE OF GOLD, not as a score."""
        return self.membership_fraction < floor

    def as_dict(self) -> dict[str, Any]:
        return {
            "anchors": self.anchors,
            "present": self.present,
            "membership_fraction": self.membership_fraction,
            "missing": list(self.missing),
        }


def membership_report(anchors: Iterable[str], entries: Mapping[str, Any]) -> MembershipReport:
    """Compare a gold suite's anchor documents against a corpus manifest's entry paths."""
    anchor_set = set(anchors)
    missing = tuple(sorted(a for a in anchor_set if a not in entries))
    return MembershipReport(
        anchors=len(anchor_set), present=len(anchor_set) - len(missing), missing=missing
    )
