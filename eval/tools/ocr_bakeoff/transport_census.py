"""The D-O-3 transport-failure census for one claim-leg arm, read off its gateway ledger.

WHY THIS EXISTS. §2.4 VOIDs a replicate whose "transport-failure census" is above zero, and
nothing produced one. The T-G2 scorer emits no such key (executed: the frozen report's
``channels.c3_claim_differential`` carries no key containing ``transport``) and the scorer is
PINNED, so it cannot grow one here. Worse, the event the rule guards against does not fail a job:
``src/km/claims/extract.py`` completes a document with "zero staged chunks (all batches failed but
validity gate did not fire)" — a batch lost to a 408 or a ReadTimeout leaves the job ``done`` with
fewer staged payloads, so `run-arm.sh`'s exit-4 guard (``failed|blocked`` JOBS) never sees it and
the loss reaches the scorer as a lower recall indistinguishable from a worse OCR arm.

The gateway ledger is the producer that does see it. Each arm exports
``KM_GATEWAY_LEDGER_DIR=$OCR_LEDGER``, and ``km.common.gateway_ledger`` writes one record per
ATTEMPT with a CLOSED outcome vocabulary (``km.common.gateway_ledger.OUTCOMES``, read here rather
than restated: ``ok`` 2xx, ``status`` any non-2xx received, ``timeout`` an httpx timeout,
``transport`` any other transport failure, ``refused`` never sent).

WHAT IS COUNTED, and why it is the FINAL attempt. A record carries ``attempt``, ``attempts_total``
and ``final``. A 408 that was retried and then succeeded lost nothing — counting it would VOID
arms for noise the pipeline absorbed. So:

* ``transport_failures`` — REQUEST UNITS that ENDED non-``ok`` (``final`` and ``outcome != "ok"``)
  on the CLAIM-PLANE aliases (the extract engines and the OCR engines). This is the §2.4 number.
* ``transport_failures_all`` — the same over every alias in the ledger, embeds included. Reported
  beside it so an embed-only blip is visible without VOIDing the claim reading.
* ``non_ok_attempts`` — every non-``ok`` attempt, final or not: the retried-and-recovered ones.
  Reported, never a bar; a run with many of these was contended even if it lost nothing.

An ABSENT ledger is not zero. The census records ``ledger_present: false`` and
``transport_failures: null``, and `claim_bound.py` reports it as ``transport_census: null``
(ABSENT) rather than as a clean bill.
"""

from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path
from typing import Any

from km.common.gateway_ledger import OUTCOMES, read

#: The aliases whose losses move the claim differential: OCR writes the canon, extract turns it
#: into claims. Embedding losses cost retrievability, not claims, and are counted separately.
#:
#: ``km-extract-2`` is RETIRED (OI-434, 2026-09-20) and stays in this list DELIBERATELY: the
#: census counts a ledger tree, and a tree written before the re-serve carries rows under that
#: alias. Dropping it would silently stop counting real transport losses in every historical
#: arm. A name that never appears simply contributes nothing.
CLAIM_PLANE_ALIASES = (
    "km-extract-1",
    "km-extract-2",
    "km-ocr",
    "km-ocr-dots",
)


#: The ledger's own give-up line, logged once per process at ERROR when it self-disables. Matched
#: as a substring of the arm's worker logs, because nothing in the ledger TREE records it.
GIVEUP_LOG_MARKER = "gateway_ledger: DISABLED for this process after"


def census(
    ledger_dir: Path,
    *,
    claim_plane: tuple[str, ...] = CLAIM_PLANE_ALIASES,
    writer_giveups: int = 0,
) -> dict[str, Any]:
    """Count the arm's gateway ledger. Reads only; never writes to the ledger tree."""
    present = ledger_dir.exists()
    dropped = 0
    by_outcome: collections.Counter[str] = collections.Counter()
    by_model_outcome: dict[str, collections.Counter[str]] = {}
    rows_total = 0
    final_rows = 0
    non_ok_attempts = 0
    failures_all = 0
    failures_claim_plane = 0
    failing_models: collections.Counter[str] = collections.Counter()

    if present:
        for rec in read(ledger_dir):
            rows_total += 1
            outcome = str(rec.get("outcome") or "unknown")
            model = str(rec.get("model") or "unknown")
            # The reader's obligation (the ledger module's own words): a buffer overflow drops
            # records and stamps the count on the NEXT kept record. Summed here exactly as
            # `gateway_ledger.census` sums it.
            dropped += int(rec.get("dropped_since_last") or 0)
            by_outcome[outcome] += 1
            by_model_outcome.setdefault(model, collections.Counter())[outcome] += 1
            if outcome != "ok":
                non_ok_attempts += 1
            if rec.get("final"):
                final_rows += 1
                if outcome != "ok":
                    failures_all += 1
                    failing_models[model] += 1
                    if model in claim_plane:
                        failures_claim_plane += 1

    complete = present and dropped == 0 and writer_giveups == 0
    incomplete_reasons = []
    if not present:
        incomplete_reasons.append("ledger_absent")
    if dropped:
        incomplete_reasons.append(f"dropped_records={dropped}")
    if writer_giveups:
        incomplete_reasons.append(f"writer_giveups={writer_giveups}")

    return {
        "ledger_dir": str(ledger_dir),
        "ledger_present": present,
        # `complete` carries the SAME meaning as km.common.gateway_ledger.census's own key: every
        # record the writers produced reached the file. A count from an incomplete ledger is a
        # LOWER BOUND, never the measurement.
        "complete": complete,
        "incomplete_reasons": incomplete_reasons,
        "dropped": dropped,
        "writer_giveups": writer_giveups,
        "outcome_vocabulary": list(OUTCOMES),
        "claim_plane_aliases": list(claim_plane),
        "rows_total": rows_total,
        "final_rows": final_rows,
        "by_outcome": dict(sorted(by_outcome.items())),
        "by_model_outcome": {
            m: dict(sorted(c.items())) for m, c in sorted(by_model_outcome.items())
        },
        "non_ok_attempts": non_ok_attempts,
        # The §2.4 number. `null` — never 0 — when there is no ledger to count.
        "transport_failures": failures_claim_plane if present else None,
        "transport_failures_all": failures_all if present else None,
        "failing_models": dict(sorted(failing_models.items())),
        "counted": (
            "request units that ENDED non-ok (final and outcome != 'ok') on the claim-plane "
            "aliases; a retried-and-recovered attempt is reported under non_ok_attempts and is "
            "not a failure"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--ledger", type=Path, required=True, help="the arm's KM_GATEWAY_LEDGER_DIR")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--writer-giveups",
        type=int,
        default=0,
        help=(
            "how many arm worker logs carry the ledger's self-disable line "
            f"({GIVEUP_LOG_MARKER!r}); non-zero makes the census incomplete"
        ),
    )
    args = ap.parse_args(argv)

    result = census(args.ledger, writer_giveups=args.writer_giveups)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"{args.out}: rows={result['rows_total']} by_outcome={result['by_outcome']} "
        f"transport_failures={result['transport_failures']} "
        f"(all aliases {result['transport_failures_all']}, "
        f"non_ok_attempts={result['non_ok_attempts']}) "
        f"complete={result['complete']} {result['incomplete_reasons']}"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
