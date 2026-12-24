"""pptx STRUCTURAL completeness — R-120-3 (c), session 125 plan pcov row 2.

A short slide deck fails the chars-per-page PARSE_COVERAGE rule on nearly every slide (a title and two lines
read LOW against a 375-char bar) although its read is COMPLETE. With the km.toml-only lever
``[gates_ingest.pptx_structural]`` ON, a pptx whose today-verdict fails is judged instead on the READ:

* every slide's bag-of-letters RECALL of its own XML ``<a:t>`` runs in the stored read is >= ``recall_min``;
* AND every slide carries >= ``letters_min`` run letters — the zero-run floor: a picture slide (a nameplate
  photograph, a logo) has no runs to compare against, so the check is NOT APPLICABLE and today's rule (with
  its D-IMPL-265 figure deferral) stands.

Slides are taken in PRESENTATION order (``prs.slides`` — ``presentation.xml``'s ``sldIdLst``), the order
``parse.parse_pptx`` numbers pages in; never ``slideN.xml`` file order. A slide count that does not match the
read's page count is not applicable either. Pure apart from :func:`slide_runs`, which reads the raw file.

Construct (plan pcov D7, p05): the stored reads of the four E-final decks recall 1.0 on every slide while the
read-deletion arm (every second run removed) reads 0.39-0.42, so the 0.90 bar separates; the letters floor is
52-68 on those decks against a bar of 20.
"""

from __future__ import annotations

import collections
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

TABLE = "gates_ingest.pptx_structural"
_KEYS = frozenset({"enabled", "recall_min", "letters_min"})
_A_T = "{http://schemas.openxmlformats.org/drawingml/2006/main}t"

#: ``documents.meta`` key of the verdict carrier (written by parse's commit when the check RAN).
META_KEY = "coverage_structural"


@dataclass(frozen=True)
class PptxStructuralLever:
    enabled: bool = False
    recall_min: float = 0.90
    letters_min: int = 20


def pptx_structural_lever(toml: dict) -> PptxStructuralLever:
    """Read and STRICTLY validate ``[gates_ingest.pptx_structural]`` (absent ⇒ OFF defaults). A non-table
    value, an unknown key, a non-bool ``enabled``, a ``recall_min`` outside (0, 1] or a non-number, or a
    ``letters_min`` that is not an int >= 1 (bool refused) raises ``ValueError`` naming the table."""
    gi = toml.get("gates_ingest")
    raw = gi.get("pptx_structural") if isinstance(gi, dict) else None
    if raw is None:
        return PptxStructuralLever()
    if not isinstance(raw, dict):
        raise ValueError(f"[{TABLE}] must be a table, got {raw!r}")
    unknown = set(raw) - _KEYS
    if unknown:
        raise ValueError(f"[{TABLE}] unknown key(s) {sorted(unknown)}")
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError(f"[{TABLE}] enabled must be a bool, got {enabled!r}")
    rmin = raw.get("recall_min", 0.90)
    if isinstance(rmin, bool) or not isinstance(rmin, int | float) or not 0 < rmin <= 1:
        raise ValueError(f"[{TABLE}] recall_min must be a number in (0, 1], got {rmin!r}")
    lmin = raw.get("letters_min", 20)
    if isinstance(lmin, bool) or not isinstance(lmin, int) or lmin < 1:
        raise ValueError(f"[{TABLE}] letters_min must be an int >= 1, got {lmin!r}")
    return PptxStructuralLever(enabled=enabled, recall_min=float(rmin), letters_min=lmin)


def slide_runs(path: Path) -> list[list[str]]:
    """Every slide's ``<a:t>`` run texts, slides in PRESENTATION order (``prs.slides``)."""
    from pptx import Presentation

    prs = Presentation(str(path))
    out: list[list[str]] = []
    for slide in prs.slides:
        root = ET.fromstring(slide.part.blob)
        out.append([el.text or "" for el in root.iter(_A_T)])
    return out


def letters(text: str) -> collections.Counter[str]:
    return collections.Counter(ch.casefold() for ch in text if ch.isalpha())


def recall(truth: str, read: str) -> float | None:
    """Bag-of-letters recall of ``truth`` in ``read`` (case-folded letters only); None when ``truth`` has
    no letters."""
    t = letters(truth)
    if not t:
        return None
    r = letters(read)
    return sum(min(v, r[k]) for k, v in t.items()) / sum(t.values())


def structural_verdict(
    runs: list[list[str]], reads: dict[int, str], lever: PptxStructuralLever
) -> tuple[bool, dict]:
    """``(complete, detail)``. ``reads`` maps the 1-based page number to the stored read of that slide.

    ``detail["verdict"]`` is ``complete`` (pass: the coverage outcome is dropped), ``incomplete`` (a slide's
    recall is under the bar: today's verdict stands) or ``not_applicable`` (no slides, a page-count
    mismatch, or a slide under ``letters_min``: today's verdict stands)."""
    per_letters = [sum(letters("".join(r)).values()) for r in runs]
    detail: dict = {
        "slides": len(runs),
        "recall_min": lever.recall_min,
        "letters_min": lever.letters_min,
        "min_letters": min(per_letters) if per_letters else 0,
    }
    pages = sorted(p for p in reads if p >= 1)
    if not runs or pages != list(range(1, len(runs) + 1)):
        return False, {**detail, "min_recall": None, "verdict": "not_applicable"}
    if min(per_letters) < lever.letters_min:
        return False, {**detail, "min_recall": None, "verdict": "not_applicable"}
    recalls = [recall("".join(r), reads[i]) or 0.0 for i, r in enumerate(runs, start=1)]
    failing = [i for i, x in enumerate(recalls, start=1) if x < lever.recall_min]
    detail = {**detail, "min_recall": round(min(recalls), 4), "failing_slides": failing}
    if failing:
        return False, {**detail, "verdict": "incomplete"}
    return True, {**detail, "verdict": "complete"}
