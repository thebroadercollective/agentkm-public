"""E6 tier-2 ``surge`` leg — the W8-1 retrieval-quality instrument, wrapped (plan §7).

The leg is deliberately a WRAPPER and nothing else. Three committed pieces already do the work:

* ``surge.loader.load_surge_pack`` verifies the frozen pack (every quote at its offsets);
* ``surge.driver.run_grading_leg`` answers one question per item through the production
  ``run_ask`` path, fanned out to the dispatcher's per-engine cap (the OI-390 rule), and freezes
  the answers into an E6-shaped ``raw.jsonl`` — so ``model_validator.common.unresolved_units``
  reads the surge's log unchanged;
* ``surge.citecheck`` + ``surge.score`` turn that frozen log into the deterministic citation
  verdicts and the counts.

Re-implementing any of them here would give the campaign two answers to the same question, so
this module only adds what a tier-2 leg owes the harness:

1. **w2-only** (exit 2 outside ``w2-retrieval``, like ``task``) — the retrieval/generation set is
   not served in window 1, so a window-1 invocation would measure a dead endpoint;
2. **the DSN refusal**, through the EXISTING `tier2.check_task_dsn` and before the pack, the
   config, the LLM client and the dispatcher probe: ``run_ask`` persists an ``answers`` row and
   its ``retrieval_traces``, so the surge is a WRITING leg and where it writes is checked first
   or not at all;
3. **the identity fence** (`tier2._fence` / `_require_fence` / `_voided`) around the leg, so a
   serve that moved mid-leg reads as VOID rather than as a measurement;
4. **the partial-leg accounting** — ``n_items``, ``n_items_scored``, ``units_failed``, ``errors``,
   ``excluded_items``, ``width``, ``voided``, ``fence_present`` — because those key NAMES are what
   `scorecard._partial_leg_reasons` reads off any tier-2 body to decide a leg is not evidence;
5. ``stamp`` + ``write_json(tier2/surge.json)``.

**No verdict.** The surge is a report-only diagnostic by owner charter (wave-8-plan §2: "no
strata-gate instrument, no trust-ladder row"), so nothing in this module compares a number to a
bar, and ``surge.json`` carries no threshold, no floor and no PASS/FAIL. The one ``[tier2]`` row
that names this file — ``surge_placeholder`` — ships INERT in ``bars-w2-retrieval.toml`` and
``bars-template.toml``; its name and its metric are chosen at the W8-2 pin, after the construct
review, or it stays inert and is named in ``[meta].deliberately_inert`` there.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from model_validator.arms import load_arm, stamp
from model_validator.common import RunPaths, utc_now, write_json
from model_validator.common import redact_dsn as _redact
from model_validator.tier2 import (
    SURGE_DEFAULT_K,
    _fence,
    _fence_body,
    _fence_present,
    _require_fence,
    _require_pin_matches_record,
    _voided,
    check_task_dsn,
)
from model_validator.tier2 import (
    task_dsn_database as database_name,
)

__all__ = ["DEFAULT_K", "TRUST_SURGE", "run_surge_leg"]

#: The grading leg's default fan-out, re-exported from `tier2` so the CLI default and the
#: function default are ONE number. NOT a second admission authority: every model call
#: self-admits at ``km-dispatch /acquire`` inside `km.common.llm` (plan §4.1, the OI-390 rule).
DEFAULT_K = SURGE_DEFAULT_K

#: NOT `common.TRUST_W2` ("synthetic, Fable-revalidated"), which names the WAVE-2 SYNTHETIC
#: task/retrieval gold the `task` leg runs. The surge pack is Opus-authored over REAL corpus
#: text and Opus-graded, and there is still no human real gold (PREREG-e6-w2 §5) — stamping it
#: with the synthetic label would misdescribe the pack in every artefact that carries it.
#:
#: It deliberately names NO trust-ladder token. The label is a run-artefact string with no
#: writer — `km.strata_gates.trust` admits four values and would reject it — but the owner
#: ruled the surge gets no trust-ladder row at all, and spelling a ladder value here is the
#: seed of one (Fable lane-C finding 2). What the label says instead is what it is NOT.
TRUST_SURGE = (
    "Opus-authored over real corpus text, Opus-graded; report-only diagnostic — NOT a "
    "trust-ladder value, no strata_gates row; no human real gold"
)

_NOTE = (
    "the surge is a REPORT-ONLY diagnostic (wave-8-plan §2, owner charter): counts, means and "
    "per-class censuses, no bar and no outcome. Its bars row ships inert and is chosen at the "
    "W8-2 pin after the construct review [plan §7, r1 C-3]"
)


def run_surge_leg(
    paths: RunPaths,
    *,
    surge_dsn: str | None,
    pack_dir: Path | str,
    derived_root: Path | str,
    k: int = DEFAULT_K,
    replay: Path | str | None = None,
    clone_parity: Path | str | None = None,
    resume: bool = False,
    dispatch_url: str | None = None,
    allow_unfenced: bool = False,
    loader: Callable[..., Any] | None = None,
    grading_leg: Callable[..., Any] | None = None,
    fence: Callable[..., dict] | None = None,
    amendment: Path | str | None = None,
) -> dict:
    """WINDOW 2 ONLY: one answer per pack item, frozen, checked and counted. Plan §7.

    ``loader`` / ``grading_leg`` / ``fence`` are INJECTION SEAMS for the unit tests; each defaults
    to the real thing. ``replay`` hands the driver a recorded ``raw.jsonl`` instead of the model
    plane — the W8-1 E1 dry-run path, and the only way this leg runs with no plane at all.

    ``clone_parity`` is the committed record `scripts/oi341/clone_parity_record.py` writes; the
    DRIVER refuses a live leg without it (PREREG §9 refusal 3), and this leg only carries the path
    through and RECORDS it (path + sha256) beside the DSN it wrote to. A ``--replay`` leg needs
    none. Fable lane-B2 finding 1: this wrapper used not to pass it, so after the B2 merge every
    LIVE tier-2 surge leg was refused by the driver while replay legs passed.

    Refusal ORDER is load-bearing: the DSN first (``run_ask`` WRITES), then the fence, then the
    pack. Nothing is opened before the DSN is cleared.

    ``amendment`` (R-132-3): a registered re-anchor amendment the LOADER applies (``load_surge_pack(...,
    amendment=)``); the leg then asks the kept items only, ``pack_content_hash`` stays the frozen hash and the
    amendment stamp is recorded beside it (``pack_amendment``, only when given). Not on the G.10 chain (G.10 drives
    ``surge.driver`` directly); wired so this reader cannot silently read a drifted frozen pack.
    """
    dsn = check_task_dsn(surge_dsn)
    # The arm record, BEFORE the fence and before a single model call. `stamp` needs it at the
    # END, so an unregistered arm used to be discovered only after a 1,000-item leg had burned
    # the plane — and the `tier2/surge/raw.jsonl` it left behind then makes `arm-register` refuse
    # (exit 6), which is the rule working as designed on a run nobody wanted. Every other tier-2
    # leg reads the record first; so does this one (Fable lane-C finding 1).
    record = load_arm(paths)
    take_fence = fence or _fence
    before = take_fence(dispatch_url, window=paths.window)
    _require_fence(before, allow_unfenced=allow_unfenced)
    _require_pin_matches_record(before, record, allow_unfenced=allow_unfenced)

    if loader is None:
        from surge.loader import load_surge_pack as loader  # noqa: PLW0127
    pack = (
        loader(pack_dir, derived_root=derived_root)
        if amendment is None
        else loader(pack_dir, derived_root=derived_root, amendment=amendment)
    )

    if grading_leg is None:
        from surge.driver import run_grading_leg as grading_leg  # noqa: PLW0127

    run_root = paths.tier("tier2") / "surge"
    summary = grading_leg(
        pack.items,
        dsn=dsn,
        k=int(k),
        run_root=run_root,
        derived_root=derived_root,
        replay=replay,
        resume=resume,
        pack_path=Path(pack_dir) / "items.jsonl",
        clone_parity=clone_parity,
        **({"pack_amendment": pack.amendment} if amendment is not None else {}),
    )
    after = take_fence(dispatch_url, window=paths.window)

    rollups = _check_and_score(pack, run_root, derived_root=derived_root)

    body: dict[str, Any] = {
        "tier": "tier2",
        "leg": "surge",
        "window": paths.window,
        "trust_label": TRUST_SURGE,
        "pack_dir": str(pack_dir),
        "pack_content_hash": pack.content_hash,
        **({"pack_amendment": pack.amendment} if amendment is not None else {}),
        "pack_item_count": pack.item_count,
        "derived_root": str(derived_root),
        # REDACTED: the body is a committed artefact and a libpq DSN carries a password.
        # What has to be readable from the record is WHICH database was written to.
        "db_written_to": _redact(dsn),
        "db_database": database_name(dsn),
        "db_note": (
            "the grading leg WRITES (run_ask persists answers + retrieval_traces); it ran against "
            "the database named above, which must be a CLONE of km (restore.md §3), never km [B1]"
        ),
        "replay": None if replay is None else str(replay),
        # the record the driver's refusal 4 stood on, stamped here too: `surge.json` is the
        # artefact the scorecard reads, and "which parity record was this leg run under" must be
        # answerable from it without opening `raw.jsonl` [Fable lane-B2 finding 1].
        "clone_parity": _parity_reading(clone_parity),
        "fence_present": _fence_present(before) and _fence_present(after),
        "voided": _voided(before, after),
        "engine_identity_before": before,
        "engine_identity_after": after,
        **_fence_body(before, after, record),
        "note": _NOTE,
        "ran_utc": utc_now(),
        **summary.as_dict(),
        **rollups,
    }
    stamp(paths, body)
    write_json(paths.tier("tier2") / "surge.json", body)
    return body


def _parity_reading(clone_parity: Path | str | None) -> dict[str, Any] | None:
    """``{path, sha256}`` for the committed parity record, or ``None`` (a replay leg has none).

    The sha is taken here rather than copied from the driver's header so the tier-2 body records
    the file THIS leg was handed; an unreadable path is recorded as such rather than raised — the
    driver has already refused (or accepted) it by the time this runs.
    """
    if clone_parity is None:
        return None
    path = Path(clone_parity)
    try:
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:  # pragma: no cover - the driver refuses an unreadable record first
        return {"path": str(path), "sha256": None, "note": f"unreadable: {exc}"}
    return {"path": str(path), "sha256": sha}


def _check_and_score(pack: Any, run_root: Path, *, derived_root: Path | str) -> dict[str, Any]:
    """The deterministic citation check and the committed scorer, over the leg's OWN frozen log.

    Both write their artefacts beside the log (``citecheck.jsonl``, ``citecheck-summary.json``,
    ``report.json``, ``report.md``) and only their SCALAR rollups are lifted into ``surge.json`` —
    the per-item class map stays in ``report.json``, because a tier-2 body is read by the
    scorecard, not by a human looking for one item.
    """
    import json

    from surge.citecheck import check_run, load_records, write_jsonl
    from surge.score import Run, build_report, render_markdown

    items = {item.id: item for item in pack.items}
    records = load_records(run_root / "raw.jsonl")
    checks, cite_summary = check_run(records, items, derived_root=derived_root)
    write_jsonl(run_root / "citecheck.jsonl", [c.model_dump() for c in checks])
    (run_root / "citecheck-summary.json").write_text(
        json.dumps(cite_summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    # `Run` re-reads the artefacts from disk on purpose: the rollups in `surge.json` are then the
    # rollups of the FROZEN files a later paired scoring will read, not of an in-memory state
    # nothing else can see.
    report = build_report(items, Run(run_root, label="surge"))
    write_json(run_root / "report.json", report)
    (run_root / "report.md").write_text(render_markdown(report), encoding="utf-8")

    census = report["run_a"]
    return {
        "classes": census["class_multiset"],
        "class_sub_counts": census["class_sub_counts"],
        "items_clean": census["items_clean"],
        "items_with_any_class": census["items_with_any_class"],
        "items_missing": census["items_missing"],
        "n_items_recorded": census["n_items_recorded"],
        "n_items_graded": census["n_items_graded"],
        "n_items_answerable": census["n_items_answerable"],
        "n_error_records": census["n_error_records"],
        # (a) and (c) are NULL on an unanswerable item by the rubric, so these are means over
        # ANSWERABLE, GRADED items only — and NULL, never 0.0, when nothing has been graded.
        "accuracy_mean": census["accuracy_mean"],
        "accuracy_n": census["accuracy_n"],
        "completeness_mean": census["completeness_mean"],
        "completeness_n": census["completeness_n"],
        "abstention_counts": census["abstention_counts"],
        "language_policy_mismatches": census["class_multiset"].get("language_policy", 0),
        "language_policy_methods": census["class_sub_counts"].get("language_policy", {}),
        "provenance": {
            "raw_span_failed_total": cite_summary["raw_span_failed_total"],
            "raw_span_unverified_total": cite_summary["raw_span_unverified_total"],
            "canon_mismatch_total": cite_summary["canon_mismatch_total"],
            "identity_unresolved_total": cite_summary["identity_unresolved_total"],
            "canon_missing_total": cite_summary["canon_missing_total"],
            # the r1 V-4 rule: a mis-pinned derived root is ONE run-level reading, never a pile
            # of per-item provenance flaws
            "derived_root_invalid": cite_summary["derived_root_invalid"],
            "items_not_in_pack": cite_summary["items_not_in_pack"],
        },
        "strata": census["strata"],
        "latency_by_status": census["latency_by_status"],
        "run_level": census["run_level"],
    }
