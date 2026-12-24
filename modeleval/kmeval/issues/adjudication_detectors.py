"""km-adjudication issue detectors (DESIGN §6): A-FM, A-WREJ, A-BATCH, A-FLIP, A-OVERCONF.

Every detector reads the per-unit metrics :mod:`kmeval.scoring.adjudication` writes, over the MAIN
population only (canary units, ``metrics["canary"]``, are a separate sub-suite scored by
``canary_false_merges``):

- **A-FM** (major): one hit per claim-bearing false merge on a SIGNAL (containment) pair — the cert rule-1a
  class (DESIGN §5.3). It is shown for a look and disqualifies nothing by itself: the labels are silver, and
  one wrong label would fail a good model. It was critical until the version 3 packs.
- **A-FM-NS** (major): one hit per claim-bearing false merge on a NON-signal pair. The utility (-10) and
  ``false_merges`` count both.
- **A-WREJ** (major): one hit per wrong reject (a gold duplicate rejected).
- **A-BATCH** (major): one hit per SHORT pass-1 batch reply (weight = the batch's ``short_batches``,
  attributed to the batch's item).
- **A-FLIP** (minor): one hit per pair whose first-pass replicates disagreed (reconcile flip).
- **A-OVERCONF** (major): one hit per error (false merge or wrong reject on decided gold) at final
  confidence >= 0.95 (``OVERCONF_CONFIDENCE``); the full calibration bins are the scorer's ``_conf_hist``
  reserved rows.

Registered when ``kmeval.issues`` is imported (its ``__init__`` calls :func:`register`, idempotent; the
scorer calls it again harmlessly).
"""

from __future__ import annotations

from collections.abc import Callable

from kmeval.issues.engine import DetectorContext, Hit, detector, registered


def _main(ctx: DetectorContext):
    return [u for u in ctx.units if not u.metrics.get("canary")]


def a_fm(ctx: DetectorContext) -> list[Hit]:
    return [Hit(unit_id=u.unit_id) for u in _main(ctx) if u.metrics.get("false_merge_signal")]


def a_fm_ns(ctx: DetectorContext) -> list[Hit]:
    return [
        Hit(unit_id=u.unit_id)
        for u in _main(ctx)
        if u.metrics.get("false_merge_claim") and not u.metrics.get("false_merge_signal")
    ]


def a_wrej(ctx: DetectorContext) -> list[Hit]:
    return [Hit(unit_id=u.unit_id) for u in _main(ctx) if u.metrics.get("wrong_reject")]


def a_batch(ctx: DetectorContext) -> list[Hit]:
    per_item: dict[str, int] = {}
    for u in _main(ctx):
        n = int(u.metrics.get("short_batches") or 0)
        per_item[u.item_id] = max(per_item.get(u.item_id, 0), n)
    return [Hit(item_id=iid, n=n) for iid, n in sorted(per_item.items()) if n > 0]


def a_flip(ctx: DetectorContext) -> list[Hit]:
    return [Hit(unit_id=u.unit_id) for u in _main(ctx) if u.metrics.get("replicate_flip")]


def a_overconf(ctx: DetectorContext) -> list[Hit]:
    return [Hit(unit_id=u.unit_id) for u in _main(ctx) if u.metrics.get("overconf_error")]


DETECTORS: dict[str, Callable[[DetectorContext], list[Hit]]] = {
    "A-FM": a_fm,
    "A-FM-NS": a_fm_ns,
    "A-WREJ": a_wrej,
    "A-BATCH": a_batch,
    "A-FLIP": a_flip,
    "A-OVERCONF": a_overconf,
}


def register() -> None:
    """Install the five detectors over their stubs (no-op where already installed)."""
    reg = registered()
    for iid, fn in DETECTORS.items():
        cur = reg.get(iid)
        if cur is not None and cur.fn is fn:
            continue
        detector(iid)(fn)
