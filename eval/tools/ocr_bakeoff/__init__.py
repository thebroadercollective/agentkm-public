"""OI-11 / OI-45 OCR bake-off — the W8-4 step-2b pilot driver and its derive script.

Two modules, deliberately split:

* :mod:`ocr_bakeoff.pilot` RUNS one arm over a pre-registered page set through the
  PRODUCTION path (``km.ingest.ocr.transcribe_page_trusted``) and writes ``raw.jsonl``;
* :mod:`ocr_bakeoff.derive` READS those run directories and emits numbers and provenance.

The split is the pre-registration's (``eval/packs/ocr-bakeoff/PREREG-oi11.md`` §2,
"raw outputs, then scored"): a driver that also decided things could not be re-run against a
frozen log. Neither module emits a verdict — the bake-off's bars live in the PREREG, and a
diagnostic is not a gate (D-IMPL-278 decision 1).
"""

from __future__ import annotations

from typing import Any


def collapse_by_unit(rows: list[dict]) -> tuple[list[dict], dict[str, list[dict]]]:
    """``(latest row per unit_id in first-seen order, {unit_id: superseded rows})``.

    ``RawLog`` deliberately KEEPS an errored unit's row and retries the unit on ``--resume``
    (`eval/tools/zh_probe_pack.py:206-208`), so after one resume the log holds two rows for that
    page. Every count downstream must therefore read the LAST row per unit — otherwise a 3-page
    leg reports 4 pages, ``n_done + n_errors > n_requested``, and the replicate pair reads VOID
    with every page scored (lane-A work review round 1, MAJOR 1). The superseded rows are
    returned rather than dropped: plan §2.2's "any transport error is VOID" stays computable by
    key through ``errors_transport_ever`` / ``resumed_after_error``.
    """
    latest: dict[str, dict] = {}
    order: list[str] = []
    superseded: dict[str, list[dict]] = {}
    for row in rows:
        unit = str(row.get("unit_id") or row.get("page_id") or "")
        if unit in latest:
            superseded.setdefault(unit, []).append(latest[unit])
        else:
            order.append(unit)
        latest[unit] = row
    return [latest[unit] for unit in order], superseded


def ever_error_units(
    latest: list[dict], superseded: dict[str, list[dict]], kinds: tuple[str, ...]
) -> list[str]:
    """Unit ids that carried an error of one of ``kinds`` on ANY invocation, resumes included."""
    out: list[str] = []
    for row in latest:
        unit = str(row.get("unit_id") or row.get("page_id") or "")
        candidates: list[Any] = [row, *superseded.get(unit, [])]
        if any(
            r.get("error") and (r.get("error_kind") or "unclassified") in kinds for r in candidates
        ):
            out.append(unit)
    return out
