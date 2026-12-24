#!/usr/bin/env python3
"""OI-170's comparison rule — PRE-REGISTERED, committed BEFORE the census is read.

OI-170's trigger names a comparison: the live bind-ledger census against
``eval/reports/session-74/a6-false-merge-census/baseline-corpusA.json``. The census RAN
(2026-09-10 10:00:26Z, epoch audit id 1) but the comparison was never pre-registered or executed.
The charter requires the rule to be committed before the census is read, so a wrong rule cannot be
fitted to a number that is already on the table.

**The premise, corrected (round-1 MAJOR-2).** ``false-merge-census/v1`` does NOT emit a
whole-ledger block once an epoch exists: ``false_merge_census.py:817-834`` builds
``coverage.whole_ledger`` only inside ``if not epoch:``, and ``whole_ledger`` on the residual
(``:875``) and fan-in (``:910``) apertures is a BOOLEAN flag (``epoch is None``), not a
sub-reading. So an epoch-present payload carries post-epoch counts and nothing else.

**What makes the two readings comparable on THIS store.** The epoch row is audit id **1**: the
``--write-epoch`` ran on the reset store before the first submit, so post-epoch = every bind since
the reset = this substrate's own whole ledger. That is the ONLY reason a post-epoch reading can be
set beside a whole-ledger one. The rule therefore records the ``min(id)`` it read and
**REFUSES if it is not 1** — a different epoch would be a bracket INSIDE the ledger, and the
comparison degrades to "not comparable".

**Vocabulary (A6-9).** The payload confines the phrase "false merge" to its ``not_measured`` block,
pinned by ``test_no_rendered_line_says_false_merge_outside_not_measured``. This renderer inherits
that: it must not manufacture a verdict the census refuses to make. The native false-merge RATE
stays unmeasured — it needs labels, and ``eval/real/gold/`` is empty by owner decision
(D-IMPL-225/226, OI-193).

Usage:
    python eval/tools/oi170_comparison_rule.py --baseline <baseline.json> --live <census.json> \\
        [--baseline-guard-commit SHA --live-guard-commit SHA] [--json OUT] [--md OUT]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

#: The epoch this rule is valid for. Anything else is a bracket inside the ledger, which makes a
#: post-epoch reading a SUBSET of its own ledger rather than the whole of it.
EXPECTED_EPOCH_ID = 1

#: Verdicts this rule may print. "uninformative" is a legitimate outcome, not a failure.
COMPARABLE = "comparable"
NOT_COMPARABLE = "not comparable"
UNINFORMATIVE = "uninformative"
REPORT_ONLY = "report-only"


def _payload(doc: dict[str, Any]) -> dict[str, Any]:
    return doc.get("payload", doc)


def _has_epoch(payload: dict[str, Any]) -> bool:
    return payload.get("epoch") is not None


def epoch_id_of(payload: dict[str, Any]) -> int | None:
    """The epoch id READ FROM THE PAYLOAD (work review MAJOR-3c).

    The rule used to take the id from a caller-supplied ``--epoch-id``, which meant the refusal it
    advertises was a refusal to believe the OPERATOR rather than a check on the census. The payload
    carries it (``epoch.id``, written by ``false_merge_census.read_epoch``), so that is what is
    read; ``--epoch-id``, if given, is cross-checked against it and a disagreement is itself a
    refusal.
    """
    epoch = payload.get("epoch")
    if not isinstance(epoch, dict):
        return None
    value = epoch.get("id")
    return int(value) if value is not None else None


def binds(payload: dict[str, Any]) -> tuple[int | None, str]:
    """``(bind count, its LABEL)``. The label travels with the number, always."""
    coverage = payload.get("coverage") or {}
    if not _has_epoch(payload):
        whole = coverage.get("whole_ledger") or {}
        n = whole.get("binds")
        return (int(n) if n is not None else None, "whole-ledger (no epoch)")
    n = coverage.get("post_epoch_binds")
    return (int(n) if n is not None else None, "post-epoch")


def residual(payload: dict[str, Any]) -> dict[str, Any]:
    block = dict(payload.get("guard_residual") or {})
    block.pop("examples", None)
    block["label"] = "whole-ledger" if block.get("whole_ledger") else "post-epoch"
    return block


def bounds(hits: int, n: int) -> tuple[float, float]:
    """(c): the floor and ceiling this ratio CAN take on the row counts actually present.

    Computed, never assumed: with ``n`` binds and ``hits`` observed the rate is what it is, but the
    comparison's resolution is ``1/n`` — one more or one fewer hit moves it by that much. A
    difference smaller than either side's resolution cannot be read.
    """
    if n <= 0:
        return (0.0, 1.0)
    return (max(0.0, (hits - 1) / n), min(1.0, (hits + 1) / n))


def compare(
    baseline_doc: dict[str, Any],
    live_doc: dict[str, Any],
    *,
    epoch_id: int | None = None,
    baseline_guard_commit: str = "",
    live_guard_commit: str = "",
) -> dict[str, Any]:
    """The rule. Returns one record per comparison, each carrying its own verdict.

    ``epoch_id`` is OPTIONAL and is only a cross-check: the id that governs is the one read from
    the live payload.
    """
    b, live = _payload(baseline_doc), _payload(live_doc)
    refusals: list[str] = []

    payload_epoch = epoch_id_of(live)
    if epoch_id is not None and payload_epoch is not None and epoch_id != payload_epoch:
        refusals.append(
            f"the caller asserted epoch {epoch_id} but the live payload carries "
            f"{payload_epoch} — the payload governs, and the disagreement is itself a refusal"
        )
    epoch_id = payload_epoch

    # --- refusal 1: the epoch must be THE epoch -------------------------------------------
    if _has_epoch(live) and epoch_id != EXPECTED_EPOCH_ID:
        refusals.append(
            f"the live census's epoch is audit id {epoch_id!r}, not {EXPECTED_EPOCH_ID}. This rule "
            "is valid only when post-epoch == the whole ledger since the reset; any other epoch is "
            "a bracket INSIDE the ledger and a post-epoch reading is then a subset of its own "
            "ledger, not comparable with a whole-ledger one"
        )
    if not _has_epoch(live):
        refusals.append(
            "the live census carries NO epoch row, so it reports whole-ledger counts and the "
            "coverage verdict is UNMEASURED — there is nothing post-epoch to compare"
        )

    b_binds, b_label = binds(b)
    l_binds, l_label = binds(live)
    comparisons: list[dict[str, Any]] = []

    # --- the denominators themselves -------------------------------------------------------
    comparisons.append(
        {
            "quantity": "bind ledger size",
            "baseline": {"value": b_binds, "label": b_label},
            "live": {"value": l_binds, "label": l_label},
            "verdict": NOT_COMPARABLE if refusals else COMPARABLE,
            "note": (
                "CROSS-SUBSTRATE in either case: corpus A (130-doc era, audit_log_rows "
                f"{baseline_doc.get('audit_log_rows')}) vs the current store. A ratio between them "
                "is a statement about two different corpora, and every line says so."
            ),
        }
    )

    # --- guard coverage: the GATED, construct-valid reading (D-IMPL-254) --------------------
    l_cov = live.get("coverage") or {}
    comparisons.append(
        {
            "quantity": "guard coverage",
            "baseline": {
                "value": None,
                "label": "UNMEASURED — the baseline has no epoch, so it has no coverage verdict",
            },
            "live": {
                "value": {
                    "post_epoch_binds": l_cov.get("post_epoch_binds"),
                    "missing_guards": len(l_cov.get("missing_guards") or []),
                    "unknown_paths": len(l_cov.get("unknown_paths") or []),
                    "disagreeing_paths": len(l_cov.get("disagreeing_paths") or []),
                },
                "label": l_label,
            },
            "verdict": NOT_COMPARABLE,
            "note": (
                "The baseline predates its own epoch, so coverage exists on ONE side only. This is "
                "the current reading, with no comparator — which is the honest form, not a gap."
            ),
        }
    )

    # --- the residual RATE: informative in one direction, and only under one condition -------
    b_res, l_res = residual(b), residual(live)
    both_commits = bool(baseline_guard_commit and live_guard_commit)
    b_lo, b_hi = bounds(int(b_res.get("hits") or 0), int(b_res.get("binds") or 0))
    l_lo, l_hi = bounds(int(l_res.get("hits") or 0), int(l_res.get("binds") or 0))
    overlapping = not (b_hi < l_lo or l_hi < b_lo)
    if not both_commits:
        residual_verdict = REPORT_ONLY
        residual_note = (
            "REPORT-ONLY: the guard-set commit each ledger was bound under was not supplied. A "
            "residual rate is a statement about the guard that was DEPLOYED at bind time; two "
            "ledgers minted under different guard sets are two different measurements wearing one "
            "name. Supply --baseline-guard-commit and --live-guard-commit to lift this."
        )
    elif refusals:
        residual_verdict = NOT_COMPARABLE
        residual_note = "the epoch refusal above governs"
    elif overlapping:
        residual_verdict = UNINFORMATIVE
        residual_note = (
            f"the two rates' resolution bands overlap ([{b_lo:.6f}, {b_hi:.6f}] vs "
            f"[{l_lo:.6f}, {l_hi:.6f}]): one hit more or fewer on either side would cover the "
            "difference, so this comparison cannot separate them. A legitimate outcome."
        )
    else:
        residual_verdict = COMPARABLE
        residual_note = (
            f"the resolution bands are disjoint ([{b_lo:.6f}, {b_hi:.6f}] vs "
            f"[{l_lo:.6f}, {l_hi:.6f}]); both ledgers were bound under the stated guard sets"
        )
    comparisons.append(
        {
            "quantity": "guard residual rate",
            "baseline": {
                "value": b_res.get("rate"),
                "label": b_res["label"],
                "hits": b_res.get("hits"),
                "binds": b_res.get("binds"),
                "guard_commit": baseline_guard_commit or None,
                "resolution_band": [b_lo, b_hi],
            },
            "live": {
                "value": l_res.get("rate"),
                "label": l_res["label"],
                "hits": l_res.get("hits"),
                "binds": l_res.get("binds"),
                "guard_commit": live_guard_commit or None,
                "resolution_band": [l_lo, l_hi],
            },
            "verdict": residual_verdict,
            "note": residual_note,
        }
    )

    return {
        "rule": "oi170-comparison-v1",
        "expected_epoch_id": EXPECTED_EPOCH_ID,
        "epoch_id_read": epoch_id,
        "refusals": refusals,
        "comparisons": comparisons,
        "not_measured": list(live.get("not_measured") or []),
        "standing_limit": (
            "The native false-merge RATE — the number this row was opened about — remains "
            "UNMEASURED on both sides. It needs labels and eval/real/gold/ is empty by owner "
            "decision (D-IMPL-225/226, OI-193). Nothing here claims it."
        ),
    }


def render_md(result: dict[str, Any]) -> str:
    lines = [
        "# OI-170 — the pre-registered comparison, executed",
        "",
        f"Rule `{result['rule']}`, committed before the census was read.",
        f"Epoch expected **{result['expected_epoch_id']}**, read **{result['epoch_id_read']}**.",
        "",
    ]
    if result["refusals"]:
        lines += ["## Refusals", ""] + [f"* {r}" for r in result["refusals"]] + [""]
    lines += ["| quantity | baseline | live | verdict |", "|---|---|---|---|"]
    for c in result["comparisons"]:
        lines.append(
            f"| {c['quantity']} | `{c['baseline'].get('value')}` "
            f"({c['baseline'].get('label')}) | `{c['live'].get('value')}` "
            f"({c['live'].get('label')}) | **{c['verdict']}** |"
        )
    lines += [""] + [f"* **{c['quantity']}** — {c['note']}" for c in result["comparisons"]]
    lines += ["", "## Standing limit", "", result["standing_limit"], ""]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--live", type=Path, required=True)
    ap.add_argument("--epoch-id", type=int, default=None)
    ap.add_argument("--baseline-guard-commit", default="")
    ap.add_argument("--live-guard-commit", default="")
    ap.add_argument("--json", type=Path)
    ap.add_argument("--md", type=Path)
    args = ap.parse_args()

    result = compare(
        json.loads(args.baseline.read_text(encoding="utf-8")),
        json.loads(args.live.read_text(encoding="utf-8")),
        epoch_id=args.epoch_id,
        baseline_guard_commit=args.baseline_guard_commit,
        live_guard_commit=args.live_guard_commit,
    )
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.md:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(render_md(result), encoding="utf-8")
    print(render_md(result))
    # ⚠ A REFUSAL EXITS NON-ZERO (work review MAJOR-3c). A refusal that prints and exits 0 is a
    # sentence in a file; the operator's `set -e` must see it.
    if result["refusals"]:
        print(f"REFUSE: {len(result['refusals'])} refusal(s) — see above", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
