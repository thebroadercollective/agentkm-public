"""OI-313 row 1 — the CUT-FREE per-route × per-``source_type`` OCR-confidence census.

**What this is, and what it deliberately is not** (plan §2.2, owner ruling D-IMPL-307 D1/D2).
The OCR stage already writes an engine-reported confidence on every OCR page
(``PageText.ocr_conf`` = ``exp(mean token logprob)``), and the region-scope ``OCR_CONF``
quarantine already reads it against ONE threshold for every page. W8-4 step 3 showed the
hybrid path's failure mode on severe scans is QUIET — a plausible-length page, roughly half
its characters wrong, no runaway flag — and that the confidence separates those pages from
good ones ROUTE-PURELY (dots-arm AUC 0.931, exact permutation p = 0.00078) while **no
defensible cut exists**: every non-fitted rule the lane could construct costs good pages, and
the control pool's own silent pages sit at 0.93–0.99.

The owner therefore ruled: pin NOTHING, ship no cut, and make the class VISIBLE. This module
is that visibility and nothing else.

* **No threshold lives here.** Nothing in this file compares a confidence to anything. A
  reader looking for the gate wants :func:`km.ingest.gates.gate_a`'s ``OCR_CONF`` outcome,
  which is untouched by this lane.
* **No model call, no CER.** The census is a PREDICATE over the persisted page artefacts.
* **"No comparison" means no threshold, NOT no posture.** A registered degradation class is
  rendered OK/WARN/FAIL whether or not the plan asks for a posture, so the posture is
  pre-registered and closed: **OK** = the census was computed for every OCR page of the
  document; **WARN** = it was uncomputable for at least one; **there is no FAIL branch, at any
  count**. That last is enforced STRUCTURALLY, not by this module's discipline — the class is
  registered ``tier='warn'`` and ``probes._cap_tier`` clamps any posture to the class's tier.
  **OK here asserts "measured", never "healthy".**
* **The ledger row is written only on the WARN branch** (the writer's job, ``km.ingest.ocr``):
  a ``km.degradations`` row means something degraded, and one per ingested document would turn
  the ledger into a document counter and inflate every "degradations in 24 h" reading.
* **Quantiles are NOT a per-document reading.** A p05 over a four-page document is not a
  quantile. The per-document carrier stores ``n`` and the page confidences; ``p05``/``p10`` are
  computed at HEALTH-CHECK time by :func:`aggregate`, pooled ACROSS documents per
  ``(route, source_type)`` cell, and always reported with their ``n``.

The route key is ``PageText.hybrid_route``, which has FIVE non-null values (``dots``,
``picture_reroute``, ``dots_fallback``, ``incumbent_dots_absent``, and OI-472's
``dots_selected`` — written only with ``[ocr].hybrid_picture_dots_select`` or (R-143-60)
``[ocr].hybrid_picture_dots_select_arabic`` on, carrying DOTS'
confidence, so it is a cell of its own and never pooled into ``picture_reroute``) and a
further state, ``None``
— a native page, a page transcribed with the hybrid OFF, or an artifact written before the
field existed. ``None`` gets its own explicit :data:`NONE_ROUTE` bucket and is NEVER folded
into a route: under ``[ocr].hybrid_enabled = "auto"`` a corpus is a MIX of routings, and a
bucket that hid the un-routed pages inside ``dots`` would misattribute exactly the population
this census exists to separate.

Pure and dependency-free on purpose: the stage writer and the ``km status`` / ``km health``
probe both reduce through the SAME functions here, so the two surfaces cannot drift.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

__all__ = [
    "CENSUS_ACTION",
    "CENSUS_META_KEY",
    "NONE_ROUTE",
    "CONFS_PER_CELL_CAP",
    "cell_key",
    "census",
    "aggregate",
    "quantile",
]

#: ONE spelling for the degradation class id, the audit action and the ledger class.
CENSUS_ACTION = "ingest.ocr_conf_census"

#: The SOLE per-document carrier (plan §2.2). ``documents.meta`` is ``jsonb NOT NULL
#: DEFAULT '{}'``, so the write is a ``meta || patch`` and needs no migration.
CENSUS_META_KEY = "ocr_conf_census"

#: The explicit bucket for ``PageText.hybrid_route is None``. Never a route.
NONE_ROUTE = "none"

#: Per-cell cap on the stored confidence list. Above it the cell keeps ``n``/``min``/``p50``
#: and sets ``confs_truncated``; the probe then DISCLOSES that its pooled quantiles are
#: computed over a subset. Chosen far above any real document's page count (the largest page
#: count the project has ingested is in the hundreds) so the disclosure is a guard, not a
#: routine caveat.
CONFS_PER_CELL_CAP = 500


def cell_key(route: str | None, source_type: str | None) -> str:
    """``"<route>|<source_type>"`` — the cell identity, with the two explicit unknowns named.

    ``route is None`` becomes :data:`NONE_ROUTE` (a real state, not a missing value) and an
    unreadable ``source_type`` becomes ``"unknown"`` (which is the WARN branch's cause, so it
    must be nameable rather than silently absent).
    """
    return f"{route or NONE_ROUTE}|{source_type or 'unknown'}"


def quantile(sorted_values: Sequence[float], q: float) -> float | None:
    """The ``q``-quantile of an ALREADY SORTED sequence, nearest-rank, or ``None`` when empty.

    Nearest-rank on purpose: with n in the tens an interpolated quantile invents a value no
    page has, and every number this census reports must be a confidence some page actually
    carried. ``q=0`` is the minimum and ``q=1`` the maximum, by the same rule.

    ⚠ The rank is ``floor(q·(n−1) + 0.5)``, i.e. HALF-UP, and not :func:`round`: Python's
    ``round`` is banker's rounding, so ``round(0.5) == 0`` while ``round(1.5) == 2`` and the
    same quantile would resolve up or down depending on where in the array it landed. A
    quantile rule that is not a rule is how two readers of one number disagree.
    """
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    idx = math.floor(q * (len(sorted_values) - 1) + 0.5)
    return float(sorted_values[max(0, min(idx, len(sorted_values) - 1))])


def census(pages: Iterable[Mapping[str, Any]], source_type: str | None) -> dict[str, Any] | None:
    """The per-document census over the COMPLETE on-disk page set.

    ``pages`` are ``PageText``-shaped mappings (``source``, ``ocr_conf``, ``hybrid_route``,
    ``page``). Returns ``None`` when the document has NO OCR page at all — a native document
    has nothing to censure and writing an empty carrier for it would make the corpus-level
    ``n_documents`` count documents this instrument never measured.

    The predicate, stated once:

    * an OCR page with a confidence is COMPUTED and joins its ``(route, source_type)`` cell;
    * an OCR page whose confidence is ``None`` is UNCOMPUTABLE — the serving stack returned no
      logprobs for it (``km.ingest.ocr`` logs exactly that) — and is listed by page number;
    * a document with no readable ``source_type`` makes EVERY one of its OCR pages
      uncomputable, because the cell the page belongs to cannot be named.

    ``uncomputable.n > 0`` is the WARN branch and the ONLY thing that writes a ledger row.
    """
    # Materialised ONCE: `pages` may be any iterable, and a second pass over a consumed
    # generator would silently report `page_count` 0 for a document that has pages.
    all_pages = list(pages)
    ocr_pages = [p for p in all_pages if p.get("source") == "ocr"]
    if not ocr_pages:
        return None

    cells: dict[str, dict[str, Any]] = {}
    uncomputable_pages: list[int] = []
    reasons: dict[str, int] = {}

    def _mark(page: Any, reason: str) -> None:
        uncomputable_pages.append(int(page) if page is not None else -1)
        reasons[reason] = reasons.get(reason, 0) + 1

    for p in ocr_pages:
        conf = p.get("ocr_conf")
        if source_type is None or not str(source_type).strip():
            _mark(p.get("page"), "source_type_unreadable")
            continue
        if conf is None:
            _mark(p.get("page"), "ocr_conf_null")
            continue
        key = cell_key(p.get("hybrid_route"), source_type)
        cell = cells.setdefault(
            key,
            {
                "route": p.get("hybrid_route") or NONE_ROUTE,
                "source_type": str(source_type),
                "n": 0,
                "confs": [],
            },
        )
        cell["n"] += 1
        cell["confs"].append(float(conf))

    for cell in cells.values():
        confs = sorted(cell["confs"])
        cell["min"] = confs[0]
        cell["p50"] = quantile(confs, 0.5)
        if len(confs) > CONFS_PER_CELL_CAP:
            # Keep an EVENLY SPACED subset, never the head: a truncated prefix would bias the
            # pooled quantile toward the document's first pages, and the disclosure below would
            # then understate the damage. The min is preserved explicitly above.
            step = len(confs) / CONFS_PER_CELL_CAP
            cell["confs"] = [
                confs[min(int(i * step), len(confs) - 1)] for i in range(CONFS_PER_CELL_CAP)
            ]
            cell["confs_truncated"] = True
        else:
            cell["confs"] = confs
            cell["confs_truncated"] = False

    return {
        "cells": cells,
        "ocr_page_count": len(ocr_pages),
        "page_count": len(all_pages),
        "computed": sum(int(c["n"]) for c in cells.values()),
        "uncomputable": {
            "n": len(uncomputable_pages),
            "pages": sorted(uncomputable_pages),
            "reasons": reasons,
        },
    }


def aggregate(documents: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Pool per-document censuses into the corpus-level per-cell reading (health-check time).

    ``documents`` are the ``documents.meta.ocr_conf_census`` objects :func:`census` wrote.
    Every cell reports ``n`` beside its quantiles, because a p05 without its n is not a
    reading; ``truncated`` is carried up so a surface can say that a cell's quantiles were
    pooled over a subset of one document's pages.

    No threshold, no comparison, no verdict — this function returns numbers and nothing else.
    """
    pooled: dict[str, dict[str, Any]] = {}
    n_documents = 0
    n_uncomputable_pages = 0
    for doc in documents:
        if not isinstance(doc, Mapping):
            continue
        n_documents += 1
        unc = doc.get("uncomputable") or {}
        n_uncomputable_pages += int(unc.get("n") or 0)
        for key, cell in (doc.get("cells") or {}).items():
            if not isinstance(cell, Mapping):
                continue
            acc = pooled.setdefault(
                key,
                {
                    "route": cell.get("route") or NONE_ROUTE,
                    "source_type": cell.get("source_type") or "unknown",
                    "n": 0,
                    "n_documents": 0,
                    "confs": [],
                    "truncated": False,
                },
            )
            acc["n"] += int(cell.get("n") or 0)
            acc["n_documents"] += 1
            acc["confs"].extend(float(c) for c in (cell.get("confs") or []))
            acc["truncated"] = bool(acc["truncated"] or cell.get("confs_truncated"))

    cells = []
    for key, acc in sorted(pooled.items()):
        confs = sorted(acc["confs"])
        cells.append(
            {
                "cell": key,
                "route": acc["route"],
                "source_type": acc["source_type"],
                # `n` is the number of PAGES the cell saw; `n_sampled` is how many
                # confidences the quantiles below were computed over. They differ only when a
                # document truncated, and a surface that printed one for the other would
                # overstate the quantiles' support.
                "n": acc["n"],
                "n_sampled": len(confs),
                "n_documents": acc["n_documents"],
                "truncated": acc["truncated"],
                "min": quantile(confs, 0.0),
                "p05": quantile(confs, 0.05),
                "p10": quantile(confs, 0.10),
                "p50": quantile(confs, 0.50),
            }
        )
    return {
        "cells": cells,
        "n_documents": n_documents,
        "n_pages": sum(int(c["n"]) for c in cells),
        "n_uncomputable_pages": n_uncomputable_pages,
    }
