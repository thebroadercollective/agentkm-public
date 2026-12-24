"""Eval runner for the km-eval harness (Wave 1, Task 11).

Wires the six suites end-to-end: gold loading (:mod:`km.evalx.goldset`) →
adapter predictions (:mod:`km.evalx.adapters`) → scorers
(:mod:`km.evalx.scoring`) → gate evaluation + scored-JSON report
(:mod:`km.evalx.report`). ``run``/``run_suite`` are the pinned library
interfaces; pytest drives the same runner in the test suite ("pytest-based
CLI" per the wave's D-IMPL log). The CLI (:mod:`km.evalx.cli`) is a thin
click wrapper over this module.

Conventions owned here:

- **corpus root discovery:** the corpus is the sibling of the gold root
  (``eval/gold`` → ``eval/corpus``); when it's absent, corpus-dependent gold
  checks degrade to warnings (Task 2) and the retrieval stub cannot run.
- **retrieval scoring parameters** come from config: ``[eval] recall_k``,
  ``[retrieval] dense_top_k_text / dense_top_k_visual``; Wave-1
  ``universe_size`` = corpus-manifest document count (redefined in Wave 3b —
  OI row, Task 19).
- **strata_gates:** written only when ``write_gates`` is requested; the
  engine is built lazily so stub runs never need a database —
  :func:`km.evalx.report.write_strata_gates` still raises ``StubGateError``
  for non-live extraction adapters before any DB work.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import types
import uuid
from collections import Counter
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Literal, Union, cast, get_args, get_origin

from pydantic import BaseModel, SerializeAsAny
from pydantic_core import PydanticUndefined

from km.common.config import (
    PRODUCTION_DB,
    REPO_ROOT,
    Config,
    DsnRefused,
    driver_dsn,
    dsn_database,
)
from km.common.db import make_engine
from km.common.fanout import run_fanout
from km.common.jsonl import jsonl_lines
from km.common.lang import first_class as configured_first_class
from km.evalx.adapters import _REGISTRY as _ADAPTER_REGISTRY
from km.evalx.adapters import ExtractionPrediction, get_adapter, strip_gold
from km.evalx.goldset import (
    _ITEM_MODELS,
    GoldSpan,
    GoldSuite,
    GoldValidationError,
    _data_files,
    _load_corpus_manifest,
    compute_content_hash,
    item_stratum,
    load_suite,
    serialize_stratum,
)
from km.evalx.membership import (
    manifest_entries,
    membership_report,
    retrieval_anchor_docs,
    task_anchor_docs,
)
from km.evalx.report import (
    _WRITE_SUITES,
    CandidateCountError,
    EvalReport,
    GateResult,
    GateSkip,
    SuiteReport,
    apply_report_only,
    evaluate_gates,
    known_gate_names,
    write_report,
    write_strata_gates,
)
from km.evalx.scoring import SuiteScores
from km.evalx.scoring.contradiction import score_contradiction
from km.evalx.scoring.extraction import score_extraction
from km.evalx.scoring.ocr import score_ocr
from km.evalx.scoring.resolution import score_resolution
from km.evalx.scoring.retrieval import score_retrieval
from km.evalx.scoring.task import score_task
from km.evalx.t1_governing import (
    Instrument,
    T1GoverningRefused,
    check_gold,
    check_instrument,
    persist_predictions,
    predictions_lines,
    score_reading,
)

__all__ = [
    "ADVISORY_FLOOR_STAGES",
    "GOLD_STAGES",
    "FloorAwareEvalReport",
    "PREREG_PIN_SCAN_LINES",
    "PreregPinError",
    "FloorAwareSuiteReport",
    "SaturationSuiteReport",
    "VolumeFloorCheck",
    "blank_item",
    "check_volume_floors",
    "config_hash",
    "corpus_root_for",
    "extraction_floor_languages",
    "floor_enforcement",
    "harness_version",
    "manifest_floor_waiver",
    "manifest_stage",
    "report_only_gates",
    "unverified_prereg_stamp",
    "refresh_manifest",
    "run",
    "run_suite",
    "task_membership_metrics",
    "unwaived_violations",
    "template_text",
    "verify_prereg_pin",
    "volume_floor_violations",
    "worldspec_realization_violations",
]


# ---------------------------------------------------------------------------
# adapter registration (Wave 5, Task 15)
# ---------------------------------------------------------------------------
#
# The live task adapter drives the real ``run_ask`` synthesis stack. The
# adapter *registry* lives in :mod:`km.evalx.adapters` (alongside the other
# live factories, its natural home), but the wave plan pins THIS registration
# to the runner; we mutate the registry at import so ``get_adapter("task",
# "live")`` resolves once this module is loaded — the CLI and ``run_suite``
# both import the runner before dispatching, so the registration is always in
# place before any lookup. Lazy import keeps ``km.retrieval`` out of stub-only
# harness runs.


def _make_live_task(suite: str, gold: object, corpus_root: str | Path | None) -> object:  # noqa: ARG001
    from km.evalx.adapters_live_task import LiveTaskAdapter

    # corpus_root MUST be forwarded: without it the adapter falls back to km.toml's
    # [eval] gold_root and silently resolves to the SYNTHETIC corpus, so every citation
    # on a real-corpus run gets doc=None and provenance_score quietly deflates to ~0 —
    # a passing-looking run measuring nothing (OI-29 silent-degradation class).
    return LiveTaskAdapter(corpus_root=corpus_root)


_ADAPTER_REGISTRY.setdefault(("task", "live"), _make_live_task)


# ---------------------------------------------------------------------------
# config-derived pieces
# ---------------------------------------------------------------------------


def harness_version() -> str:
    """``"km-eval/<package version>[+<git short sha>]"`` (reported in every EvalReport).

    The ``+<sha>`` suffix (G9/G20) pins a report to the exact tree that
    produced it; it is appended only when ``git rev-parse --short HEAD``
    succeeds — every failure (no git, no repo, timeout, …) is swallowed and
    the bare package version is reported.
    """
    try:
        version = metadata.version("km")
    except metadata.PackageNotFoundError:  # pragma: no cover - dev tree without install
        version = "0.0.0"
    try:
        sha = subprocess.run(  # noqa: S603 - fixed argv, no user input
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
            cwd=Path(__file__).resolve().parent,
        ).stdout.strip()
        if sha:
            version = f"{version}+{sha}"
    except Exception:  # noqa: BLE001 - version stamp is best-effort by contract
        pass
    return f"km-eval/{version}"


def config_hash(config: Config) -> str:
    """sha256 of the canonical JSON of the km.toml ``[gates]`` + ``[eval]`` tables."""
    payload = json.dumps(
        {"eval": config.toml.get("eval", {}), "gates": config.toml.get("gates", {})},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


#: How far into a pre-registration the machine-readable pin may sit (OI-386).
PREREG_PIN_SCAN_LINES = 20

#: The machine-readable pin. ⚠ Fable r1 finding 1 retired ``pinned_commit:``: a file cannot
#: contain the sha of the commit that contains it, so the pin necessarily named an EARLIER
#: commit at which the file lacked the pin line — making ``git diff --quiet <sha> -- <path>``
#: non-empty for every honestly pinned, tracked file. There was no input on which the
#: condition both ran and passed. The fixed point this repo already uses is an ANNOTATED TAG
#: (the E6 convention ``e6-pin-<window>``, D-IMPL-248/250): the file names the tag, the tag
#: names the commit that contains the file.
_PREREG_PIN_RE = re.compile(
    r"^[\s>*-]*pinned_tag:\s*([A-Za-z0-9][A-Za-z0-9._/-]{0,127})\s*$", re.MULTILINE
)


class PreregPinError(RuntimeError):
    """The named pre-registration is not PINNED — the run must not proceed (OI-386).

    OI-341 run 1 executed against ``PREREG-oi341.md`` while it was Rev 1 DRAFT with every
    pin ``TBD`` and 12 open before-run boxes, and the harness printed six ``PASS`` verdicts
    on bars that pre-registration declares report-only. By the PREREG's own rule nothing in
    that run was pre-registered — but nothing refused, so the log reads like evidence.
    """


def report_only_gates(config: Config) -> frozenset[str]:
    """The gate names declared REPORT-ONLY for this run: ``[eval].report_only_gates``.

    ⚠ Deliberately under ``[eval]`` and NOT under ``[gates]``: ``gates.*`` is an
    ``ADMIN_EDITABLE_PREFIXES`` member, seeded into ``km.config`` with
    ``ON CONFLICT DO NOTHING``, so a ``[gates]`` declaration would be overlaid by the
    config table and go DEAD after a reset — a report-only declaration that silently
    stops declaring is worse than none. ``[eval]`` is already inside ``config_hash``
    (:func:`config_hash`), so the declaration is part of the run's config identity.

    A name that is not a gate name AT ALL is refused (Fable r1 finding 7): a typo
    (``task_provenence_min``) otherwise leaves the real bar printing ``PASS`` — the
    green-by-omission failure restated on the declaration side. The comparison is against
    the harness's STATIC gate vocabulary, not against this run's produced bars, so
    declaring a retrieval bar while running ``--suite task`` stays legal (km.toml is
    global; a per-run comparison would refuse every partial run). :func:`run` separately
    NOTICES declared names that produced no bar in the run that just happened.
    """
    raw = config.toml.get("eval", {}).get("report_only_gates", [])
    if isinstance(raw, str) or not isinstance(raw, list):
        raise ValueError(
            "[eval].report_only_gates must be a list of gate names, got "
            f"{type(raw).__name__} — a malformed declaration is refused, never ignored"
        )
    declared = frozenset(str(name) for name in raw)
    unknown = sorted(declared - known_gate_names())
    if unknown:
        raise ValueError(
            f"[eval].report_only_gates names {len(unknown)} gate(s) this harness has no bar "
            f"for: {', '.join(unknown)}. A misspelled declaration declares nothing and leaves "
            "the real bar printing a verdict (OI-386), so it is refused rather than ignored."
        )
    return declared


def _git(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv; every interpolated value is validated
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _repo_relative(path: Path) -> tuple[Path, str]:
    """``(toplevel, path relative to it)`` — the ONLY correct pathspec for ``git``.

    ⚠ Fable r1 finding 1: git pathspecs resolve against ``cwd``. The first cut ran
    ``git diff --quiet <sha> -- <path>`` with ``cwd=path.parent`` and the path AS GIVEN, so
    the real invocation shape (``--prereg eval/packs/…/PREREG.md`` from the repo root) made
    git look for ``eval/packs/…/eval/packs/…/PREREG.md``, match nothing, and exit 0 —
    accepting an edited file and reporting every tracked file as untracked.
    """
    resolved = Path(path).resolve()
    proc = _git(["rev-parse", "--show-toplevel"], cwd=resolved.parent)
    if proc.returncode != 0:
        raise PreregPinError(
            f"--prereg {path}: not inside a git repository, so its pin cannot be verified "
            f"(`git rev-parse --show-toplevel` exited {proc.returncode}). Use "
            "--prereg-unverified for a pre-registration that is deliberately not committed."
        )
    toplevel = Path(proc.stdout.strip()).resolve()
    return toplevel, resolved.relative_to(toplevel).as_posix()


def verify_prereg_pin(path: Path) -> dict[str, object]:
    """Refuse unless ``path`` is PINNED to an annotated tag and unchanged since it.

    Three conditions, all mechanical (a prose status line is not a mechanism):

    1. a line ``pinned_tag: <tag>`` within the first :data:`PREREG_PIN_SCAN_LINES` lines;
    2. that tag RESOLVES (``git rev-parse --verify refs/tags/<tag>^{commit}``) — a pin to a
       tag nobody created pins nothing;
    3. the file is TRACKED (``git ls-files --error-unmatch``) **and**
       ``git diff --quiet <tag> -- <relpath>`` is empty — the document has not been edited
       since it was pinned (the E6 no-edit rule, enforced rather than trusted).

    Every git call uses a TOPLEVEL-relative pathspec with ``cwd`` at the toplevel, which is
    the only shape in which a pathspec means what it looks like.

    An UNTRACKED file is REFUSED, not warned about (Fable r1 finding 5): `git diff` ignores
    untracked files, so warning-and-proceeding stamped three pin fields into a report header
    for a document git could not vouch for, with the warning only on stderr where no reader
    of the JSON ever sees it. The deliberate dry-run case has its own flag,
    ``--prereg-unverified``, which stamps ``prereg_verified: false``.

    Returns ``{prereg_path, prereg_sha256, prereg_pinned_tag, prereg_verified}``.
    Raises :class:`PreregPinError`, naming the file, on every refusal.
    """
    path = Path(path)
    if not path.is_file():
        raise PreregPinError(f"--prereg {path}: no such file — a run cannot pin to it")
    text = path.read_text(encoding="utf-8", errors="replace")
    head = "\n".join(text.splitlines()[:PREREG_PIN_SCAN_LINES])
    match = _PREREG_PIN_RE.search(head)
    if match is None:
        raise PreregPinError(
            f"--prereg {path}: NOT PINNED — no `pinned_tag: <annotated tag>` line in the "
            f"first {PREREG_PIN_SCAN_LINES} lines. An unpinned pre-registration pre-registers "
            "nothing, so nothing measured under it may be quoted as pre-registered (OI-386)."
        )
    tag = match.group(1)
    toplevel, relpath = _repo_relative(path)

    resolved_tag = _git(["rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"], cwd=toplevel)
    if resolved_tag.returncode != 0:
        raise PreregPinError(
            f"--prereg {path}: pinned to tag {tag!r}, which does not resolve in this "
            "repository. A pin to a tag nobody created is not a pin."
        )

    tracked = _git(["ls-files", "--error-unmatch", "--", relpath], cwd=toplevel)
    if tracked.returncode != 0:
        raise PreregPinError(
            f"--prereg {path}: NOT TRACKED by git, so its pin to {tag!r} cannot be verified "
            "at all (`git diff` ignores untracked files — it would pass vacuously). Commit "
            "the pre-registration, or pass --prereg-unverified to record explicitly that "
            "this run's pre-registration was not verified."
        )

    diff = _git(["diff", "--quiet", tag, "--", relpath], cwd=toplevel)
    if diff.returncode == 1:
        raise PreregPinError(
            f"--prereg {path}: CHANGED since its pin {tag!r} — the pre-registration was "
            "edited after it was pinned, which voids it (the no-edit-at-pinning rule)."
        )
    if diff.returncode != 0:
        raise PreregPinError(
            f"--prereg {path}: cannot verify the pin {tag!r} — "
            f"`git diff` exited {diff.returncode}: {(diff.stderr or '').strip()}"
        )
    return {
        "prereg_path": str(path),
        "prereg_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "prereg_pinned_tag": tag,
        "prereg_verified": True,
    }


def unverified_prereg_stamp(path: Path) -> dict[str, object]:
    """The ``--prereg-unverified`` stamp: the document is NAMED but vouched for by nobody.

    ``prereg_verified: false`` rides in the report HEADER, next to the path and sha256, so a
    reader of the JSON alone can tell a verified pin from a dry-run one. That is the whole
    point of the flag: OI-386 asked for "a refusal (or a loud stamp)", and a stderr line is
    neither.
    """
    path = Path(path)
    if not path.is_file():
        raise PreregPinError(f"--prereg {path}: no such file — a run cannot name it")
    pin = _PREREG_PIN_RE.search(
        "\n".join(
            path.read_text(encoding="utf-8", errors="replace").splitlines()[:PREREG_PIN_SCAN_LINES]
        )
    )
    return {
        "prereg_path": str(path),
        "prereg_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "prereg_pinned_tag": pin.group(1) if pin else None,
        "prereg_verified": False,
    }


def corpus_root_for(gold_root: Path) -> Path | None:
    """The corpus dir that pairs with a gold root: its sibling ``corpus`` dir.

    ``eval/gold`` → ``eval/corpus`` (and the same convention for fixture
    trees). Returns None when the sibling doesn't exist — corpus-dependent
    validation then degrades to warnings per the Task-2 contract.
    """
    candidate = Path(gold_root).parent / "corpus"
    return candidate if candidate.is_dir() else None


def _recall_k(config: Config) -> int:
    return int(config.toml.get("eval", {}).get("recall_k", 10))


def _dense_top_k(config: Config) -> dict[str, int]:
    retrieval_cfg = config.toml.get("retrieval", {})
    return {
        "dense_text": int(retrieval_cfg.get("dense_top_k_text", 100)),
        "dense_visual": int(retrieval_cfg.get("dense_top_k_visual", 50)),
    }


# ---------------------------------------------------------------------------
# run_suite / run (pinned interfaces)
# ---------------------------------------------------------------------------


class FanoutUnsupportedError(RuntimeError):
    """``fanout_k > 1`` was asked of an adapter that does not declare ``fanout_safe``.

    A REFUSAL, never a silent fall back to the serial loop: ``run_fanout``'s contract is
    that ``fn`` opens no DB connection, and an adapter that does (retrieval, resolution)
    would corrupt the pool rather than merely run slowly. A leg that asked for k and
    quietly got 1 would also read as an OI-390 defect after the fact.
    """


def _predict_one(suite: str, adapter: object, item: object, *, suite_dir: Path, k: int) -> object:
    if suite == "extraction":
        return adapter.extract(item)  # type: ignore[attr-defined]
    if suite == "resolution":
        return adapter.decide(item)  # type: ignore[attr-defined]
    if suite == "contradiction":
        return adapter.classify(item)  # type: ignore[attr-defined]
    if suite == "retrieval":
        return adapter.retrieve(item, k)  # type: ignore[attr-defined]
    if suite == "task":
        return adapter.answer(item)  # type: ignore[attr-defined]
    return adapter.transcribe(item, suite_dir / item.image)  # type: ignore[attr-defined]


def _predictions(
    suite: str,
    adapter: object,
    gold: GoldSuite,
    *,
    suite_dir: Path,
    k: int,
    fanout_k: int | None = 1,
    fanout_out: dict[str, object] | None = None,
) -> dict[str, object]:
    """Predictions keyed by gold item id (every item predicted, never skipped).

    Live adapters (``info.kind == "live"``) receive gold-stripped items
    (:func:`km.evalx.adapters.strip_gold`, gate finding G19) — they must never
    see gold labels. Stub adapters receive the full gold: they return the gold
    answer by design to prove the plumbing.

    ``fanout_k`` (session 102, OI-390): ``<= 1`` predicts one item at a time on the CALLING
    thread, in gold order, and is the default — the same behaviour as the loop this replaced,
    though not the same bytes (the arms moved into :func:`_predict_one` and ``strip_gold`` is
    now applied to every item before the first prediction, which is why the OI-428 byte pin had
    to be re-anchored on the property). ``> 1`` maps the same per-item call over up to
    ``fanout_k`` threads through :func:`km.common.fanout.run_fanout` — the helper the claim
    plane already uses, so admission stays at the dispatcher's ``/acquire`` and ``k`` is a
    flat ceiling. Results are collected in SUBMISSION order, so the ``{id: prediction}``
    mapping is identical to the serial one. Only an adapter that declares ``fanout_safe``
    (it opens no DB connection — ``run_fanout``'s contract) may be mapped; anything else
    RAISES :class:`FanoutUnsupportedError`.

    OI-428 (session 106): an adapter that declares ``fanout_db_on_workers`` (the live retrieval
    and task adapters — their prediction path opens DB connections, so they can never be
    ``fanout_safe``) is mapped through :func:`km.common.bounded_run.bounded_run` instead — see
    :func:`_predictions_db_on_workers`. ``fanout_k=None`` is AUTO (the CLI default since session
    106): such an adapter runs at the MIN of the dispatcher's own caps over every engine its path
    touches, every other adapter at 1 (unchanged). An explicit ``fanout_k > 1`` for such an
    adapter is checked against that ceiling and REFUSED above it (OI-390: ``k`` is never a second
    admission authority).

    ``fanout_out`` (Fable r1 fold 3): when given, it is filled with ``{"width", "why", "mode"}`` —
    the width this suite's predictions ACTUALLY ran at, why, and the dispatcher mode (``None``
    when no dispatcher view was read) — which :func:`run_suite` writes into the suite report.
    """
    live = adapter.info.kind == "live"  # type: ignore[attr-defined]
    items = [strip_gold(suite, gi) if live else gi for gi in gold.items]
    record: dict[str, object] = fanout_out if fanout_out is not None else {}
    if getattr(adapter, "fanout_db_on_workers", False):
        width, why, mode = _db_on_workers_width(suite, adapter, fanout_k)
        record.update(width=width, why=why, mode=mode)
        if width > 1:
            return _predictions_db_on_workers(
                suite, adapter, items, suite_dir=suite_dir, k=k, width=width, why=why
            )
        fanout_k = 1
    if fanout_k is None:
        fanout_k = 1  # AUTO for an adapter that declares no fan-out form: the serial loop
    if not record:
        record.update(
            width=max(1, fanout_k),
            why=(
                "serial loop (--fanout-k <= 1 or AUTO on an adapter declaring no fan-out form)"
                if fanout_k <= 1
                else "requested; km.common.fanout.run_fanout (fanout_safe), a flat ceiling"
            ),
            mode=None,
        )
    if fanout_k <= 1:
        return {
            item.id: _predict_one(suite, adapter, item, suite_dir=suite_dir, k=k) for item in items
        }
    if not getattr(adapter, "fanout_safe", False):
        raise FanoutUnsupportedError(
            f"{suite}: adapter {getattr(adapter.info, 'name', '?')!r} does not declare "  # type: ignore[attr-defined]
            f"fanout_safe; refusing --fanout-k {fanout_k} (run_fanout's fn must open no DB "
            "connection)"
        )
    warm = getattr(adapter, "warm_up", None)
    if callable(warm):
        warm()  # build lazy cfg/llm on the CALLING thread, before any worker touches them
    total = len(items)
    # OI-390 asks the leg to SHOW its in-flight concurrency. `k` is only a CEILING, so the
    # observed maximum is MEASURED inside the mapped call under a lock and printed at the end
    # beside the ceiling; a leg whose plane serialises it would otherwise report a width it
    # never had (Fable r1 MINOR-1). `done` is incremented in the same place — `on_tick` fires
    # once per wait() return, not once per completion, so it cannot count items.
    meter = {"in_flight": 0, "max_in_flight": 0, "done": 0}
    lock = threading.Lock()

    def predict(item: object) -> object:
        with lock:
            meter["in_flight"] += 1
            meter["max_in_flight"] = max(meter["max_in_flight"], meter["in_flight"])
        try:
            return _predict_one(suite, adapter, item, suite_dir=suite_dir, k=k)
        finally:
            with lock:
                meter["in_flight"] -= 1
                meter["done"] += 1
                n, mx = meter["done"], meter["max_in_flight"]
            if n == 1 or n % 25 == 0 or n == total:
                print(
                    f"km-eval: {suite} fan-out k={fanout_k}: {n}/{total} items, "
                    f"observed max in flight {mx}",
                    file=sys.stderr,
                    flush=True,
                )

    print(
        f"km-eval: {suite} predictions fanned out over {total} items at k={fanout_k} "
        "(a CEILING — the observed maximum is measured and printed; OI-390: no serial driver "
        "on a live engine)",
        file=sys.stderr,
        flush=True,
    )
    results = run_fanout(items, predict, k=fanout_k, thread_name_prefix="km-eval")
    print(
        f"km-eval: {suite} fan-out finished: {total} items, ceiling k={fanout_k}, "
        f"OBSERVED max in flight {meter['max_in_flight']}",
        file=sys.stderr,
        flush=True,
    )
    return {item.id: result for item, result in zip(items, results, strict=True)}


def _db_on_workers_width(
    suite: str, adapter: object, fanout_k: int | None
) -> tuple[int, str, str | None]:
    """``(width, the run-log reason, dispatcher mode)`` for a ``fanout_db_on_workers`` adapter.

    AUTO (``None``) = the MIN of the dispatcher's own caps over the adapter's ``fanout_aliases``
    (every admitted engine its path touches — Fable r1 MAJOR). When one of those engines has no
    cap in the phase's served set (:class:`FanoutNoCapError` — and ONLY that; a malformed
    ``[dispatch.engines]`` row raises as itself, fold 5) AUTO runs the serial loop and SAYS SO on
    stderr — never an invented width, never silently. An explicit ``<= 1`` is the serial loop; an
    explicit ``> 1`` above the ceiling, or with no cap, is REFUSED. In ``observe`` mode (the
    retrieval phase: ``/acquire`` admits everything) the reason says the driver width is the only
    bound.
    """
    from km.evalx.adapters_live_retrieval import FanoutNoCapError, FanoutWidthError

    if fanout_k is not None and fanout_k <= 1:
        return 1, "explicit --fanout-k <= 1", None
    try:
        width, caps, mode = adapter.fanout_width(fanout_k)  # type: ignore[attr-defined]
    except (FanoutNoCapError, FanoutWidthError) as exc:
        if fanout_k is not None:
            raise FanoutUnsupportedError(f"{suite}: --fanout-k {fanout_k} refused: {exc}") from exc
        if isinstance(exc, FanoutWidthError):  # pragma: no cover — AUTO requests nothing
            raise
        print(
            f"km-eval: {suite} fan-out NOT applied (serial loop): {exc} — pass --fanout-k 1 to "
            "silence this, or run in the phase that serves the engine",
            file=sys.stderr,
            flush=True,
        )
        return 1, f"serial loop: {exc}", None
    source = "auto" if fanout_k is None else "requested"
    caps_txt = ", ".join(f"{a} cap {c}" for a, c in caps.items())
    why = f"{source}; min of dispatcher caps ({caps_txt}), mode {mode} (km.toml parse)"
    if mode == "observe":
        why += " — dispatcher in observe mode — the driver width is the only bound"
    if fanout_k is None:
        # AUTO never asks for more than the DB pool can carry (k + 2, the surge rule): the pool is
        # a LOCAL bound the dispatcher cannot see, so it is stated beside the cap, not hidden. An
        # explicit width above it is refused in prepare_fanout instead (FanoutPoolError).
        pool = adapter.fanout_pool_capacity()  # type: ignore[attr-defined]
        if pool is not None and width > pool - 2:
            width = max(1, pool - 2)
            why += f"; bounded to {width} by the DB pool ({pool} connections = k + 2)"
    return width, why, mode


def _predictions_db_on_workers(
    suite: str,
    adapter: object,
    items: list,
    *,
    suite_dir: Path,
    k: int,
    width: int,
    why: str,
) -> dict[str, object]:
    """The OI-428 map: ``bounded_run`` at ``width`` with the database on the WORKER threads.

    The surge grading leg's shape (``eval/tools/surge/driver.py`` drives the same ``run_ask``
    through the same primitive): ``adapter.prepare_fanout(width)`` runs on the CALLING thread
    first — an API-role pool of at least ``width + 2`` (refused otherwise, before any item) and
    every lazy member built. Every model call still self-admits at ``km-dispatch /acquire``
    through ``km.common.llm``; ``width`` only bounds the driver.

    A failure HALTS and DRAINS: ``should_halt`` turns true the moment any unit fails, so nothing
    further is submitted; work already in flight is finished (``bounded_run`` never abandons a
    started unit — a task unit persists an ``answers`` row, and a straggler must not be writing
    it after the run has raised); then the error of the FIRST failed unit in SUBMISSION order is
    re-raised — the serial loop's contract, which raised the first failure in gold order.
    Predictions are returned in submission (= gold) order, so the mapping equals the serial one.
    """
    from km.common.bounded_run import bounded_run

    adapter.prepare_fanout(width)  # type: ignore[attr-defined]
    total = len(items)
    # Worker-side meter, as the fanout_safe path keeps: `bounded_run`'s own reading is taken AT
    # SUBMISSION (the width the driver achieved); this one is the width the adapter SAW.
    meter = {"in_flight": 0, "max_in_flight": 0}
    lock = threading.Lock()
    failures: dict[str, BaseException] = {}
    results: dict[str, object] = {}

    def one(item: object) -> dict[str, object]:
        with lock:
            meter["in_flight"] += 1
            meter["max_in_flight"] = max(meter["max_in_flight"], meter["in_flight"])
        try:
            pred = _predict_one(suite, adapter, item, suite_dir=suite_dir, k=k)
        except Exception as exc:
            with lock:
                failures[item.id] = exc  # type: ignore[attr-defined]
            raise  # bounded_run turns it into an error ROW; the halt predicate reads `failures`
        finally:
            with lock:
                meter["in_flight"] -= 1
        return {"pred": pred}

    def append(row: dict[str, object]) -> None:  # CALLING thread, submission order
        if not row.get("error"):
            results[str(row["unit_id"])] = row["pred"]

    last = {"done": -1, "t": 0.0}

    def on_tick(stats: dict[str, object]) -> None:  # CALLING thread
        done = int(stats["done"])  # type: ignore[arg-type]
        now = time.monotonic()
        progressed = done != last["done"] and (done in (1, total) or done % 25 == 0)
        if not progressed and now - last["t"] < 60.0:
            return
        last.update(done=done, t=now)
        print(
            f"km-eval: {suite} fan-out k={width}: in_flight={stats['in_flight']} "
            f"submitted={stats['submitted']} done={done}/{total} errors={stats['errors']} "
            f"max_in_flight_at_submit={stats['max_in_flight_at_submit']} "
            f"observed max in flight {meter['max_in_flight']}",
            file=sys.stderr,
            flush=True,
        )

    print(
        f"km-eval: {suite} predictions fanned out over {total} items at k={width} ({why}; "
        "db_on_workers, km.common.bounded_run; every call self-admits at /acquire; a failure "
        "halts submission and drains in-flight work; OI-390/OI-428)",
        file=sys.stderr,
        flush=True,
    )
    stats = bounded_run(
        items,
        one,
        k=width,
        log_append=append,
        decided_ids=set,
        should_halt=lambda: bool(failures),
        on_tick=on_tick,
        db_on_workers=True,
        unit_id=lambda item: str(item.id),
    )
    print(
        f"km-eval: {suite} fan-out finished: {stats.done}/{total} items, ceiling k={width}, "
        f"OBSERVED max in flight {meter['max_in_flight']} "
        f"(max_in_flight_at_submit {stats.max_in_flight_at_submit}), errors {stats.errors}, "
        f"halted {stats.halted}",
        file=sys.stderr,
        flush=True,
    )
    for item in items:
        if item.id in failures:
            raise failures[item.id]
    return {item.id: results[item.id] for item in items}


def _score(
    suite: str,
    gold: GoldSuite,
    preds: dict[str, object],
    *,
    config: Config,
    corpus_root: Path | None,
    adapter: object | None = None,
) -> SuiteScores:
    if suite == "extraction":
        return score_extraction(gold.items, preds)  # type: ignore[arg-type]
    if suite == "resolution":
        return score_resolution(gold.items, preds)  # type: ignore[arg-type]
    if suite == "contradiction":
        return score_contradiction(gold.items, preds)  # type: ignore[arg-type]
    if suite == "task":
        return score_task(gold.items, preds)  # type: ignore[arg-type]
    if suite == "ocr":
        # OI-487 lane Q2 (E16): a live adapter's per-page failure classes ride beside CER.
        failures = getattr(adapter, "failures", None)
        return score_ocr(
            gold.items,  # type: ignore[arg-type]
            preds,  # type: ignore[arg-type]
            failures=failures if isinstance(failures, dict) else None,
        )
    # retrieval universe_size (invariant #8): adapters that expose a
    # `universe_size` attribute own the semantics — the Wave-1 stub reports the
    # corpus-manifest document count, the Wave-3b live adapter the per-arm
    # retrievable-chunk dict (OI-3 item 3). Fallback: corpus-manifest count.
    universe = getattr(adapter, "universe_size", None)
    if universe is None:
        corpus = _load_corpus_manifest(corpus_root)
        if not corpus:
            raise GoldValidationError(
                ["retrieval: corpus manifest required to score (universe_size); none found"]
            )
        universe = len(corpus)
    return score_retrieval(
        gold.items,  # type: ignore[arg-type]
        preds,  # type: ignore[arg-type]
        k=_recall_k(config),
        dense_top_k=_dense_top_k(config),
        universe_size=universe,
    )


# ---------------------------------------------------------------------------
# OI-341 R4/R5/R7 — the membership pre-flight and the unmeasured collapse
# ---------------------------------------------------------------------------

#: The suite → (membership gate, membership metric) map (R4). These two bars are the ONLY
#: gates that survive an unmeasured run: they ARE the measurement of "is this gold about
#: this corpus", so skipping them would hide the very thing the skip is about.
MEMBERSHIP_GATE: dict[str, tuple[str, str]] = {
    "retrieval": ("retrieval_gold_membership_min", "gold_located_fraction"),
    "task": ("task_gold_membership_min", "task_membership_fraction"),
}

#: Floor used when ``[gates]`` configures none. A missing floor must NOT disable the
#: refusal — green-by-omission is the defect R5/R7 exist to close — so the absence falls
#: back to the plan's proposed value rather than to "anything passes"
#: (``PREREG-oi341.md`` §4, floor 0.95 TBD until the pack is assembled).
DEFAULT_MEMBERSHIP_FLOOR = 0.95

#: How many missing anchor documents the report lists before truncating.
_MAX_MISSING_LISTED = 20


def membership_floor(suite: str, gates_cfg: dict) -> float:
    gate = MEMBERSHIP_GATE[suite][0]
    return float(gates_cfg.get(gate, DEFAULT_MEMBERSHIP_FLOOR))


def membership_gate(suite: str, metrics: dict[str, float], gates_cfg: dict) -> GateResult | None:
    """The membership bar, emitted EVEN WHEN ``[gates]`` configures no floor (review m5).

    Without this, an unconfigured floor still refused the run at the fallback 0.95 while
    ``evaluate_gates`` emitted no membership ``GateResult`` at all — so "the membership bars stay,
    they are the reading that says why" was false in exactly the unconfigured case and the reason
    survived only inside a skip string. The fallback-floored gate is marked in its ``gate`` name
    so nobody reads it as a pre-registered threshold.
    """
    gate, metric = MEMBERSHIP_GATE[suite]
    if gate in gates_cfg or metric not in metrics:
        return None  # configured floors are evaluated by evaluate_gates in the normal way
    measured = float(metrics[metric])
    return GateResult(
        gate=f"{gate} (default floor — not configured in [gates])",
        metric=metric,
        threshold=DEFAULT_MEMBERSHIP_FLOOR,
        measured=measured,
        passing=measured >= DEFAULT_MEMBERSHIP_FLOOR,
        stratum=None,
    )


def membership_preflight(suite: str, gold: GoldSuite, config: Config) -> dict | None:
    """R5: is this gold's ANCHOR set in the corpus the system is actually serving?

    Executed BEFORE the adapter is constructed, against ``[intake].manifest_path`` — not
    the gold's own ``corpus_root``, which is the thing under suspicion. At §G.10 the
    retrieval and task suites ran live against the 671-document real corpus while their
    gold cited 35 Wave-2 synthetic documents: 0 of 35 present. This is the reading that
    would have said so before a single model call.

    Returns ``None`` for suites without an anchor notion, and a ``status: "unavailable"``
    record (never a silent 1.0) when the manifest cannot be read.
    """
    if suite not in MEMBERSHIP_GATE:
        return None
    configured = config.toml.get("intake", {}).get("manifest_path")
    if not configured:
        return {"status": "unavailable", "reason": "[intake].manifest_path is not configured"}
    path = Path(configured)
    if not path.is_absolute():
        path = REPO_ROOT / path
    try:
        entries = manifest_entries(path)
    except (FileNotFoundError, ValueError) as exc:
        return {"status": "unavailable", "reason": str(exc), "manifest_path": str(path)}
    anchors = (
        retrieval_anchor_docs(gold.items) if suite == "retrieval" else task_anchor_docs(gold.items)
    )
    report = membership_report(anchors, entries)
    record = report.as_dict()
    missing = record["missing"]
    record["missing_total"] = len(missing)
    record["missing"] = missing[:_MAX_MISSING_LISTED]
    record["status"] = "measured"
    record["manifest_path"] = str(path)
    return record


def unmeasured_reasons(
    suite: str,
    *,
    preflight: dict | None,
    metrics: dict[str, float],
    gates_cfg: dict,
) -> list[str]:
    """Why this suite's quality gates cannot be read (empty list = it can).

    Two instruments, deliberately kept apart (PREREG §4): the PRE-FLIGHT asks manifest
    membership of the anchor documents; the BAR asks what fraction of judgments verified
    against canon. Either one below the floor means the quality numbers are an ABSENCE.
    """
    if suite not in MEMBERSHIP_GATE:
        return []
    floor = membership_floor(suite, gates_cfg)
    reasons: list[str] = []
    if preflight is not None and preflight.get("status") == "measured":
        fraction = float(preflight["membership_fraction"])
        if fraction < floor:
            reasons.append(
                f"gold manifest membership {fraction:.4f} < floor {floor:.4f} "
                f"({preflight['present']} of {preflight['anchors']} anchor documents present "
                f"in {preflight['manifest_path']})"
            )
    metric = MEMBERSHIP_GATE[suite][1]
    measured = metrics.get(metric)
    if measured is not None and float(measured) < floor:
        reasons.append(f"{metric} {float(measured):.4f} < floor {floor:.4f}")
    return reasons


def collapse_to_skips(
    gates: list[GateResult], reasons: list[str]
) -> tuple[list[GateResult], list[GateSkip]]:
    """R3/R7: every non-membership gate becomes an explicit SKIP, never a 0.0 FAIL.

    §G.10 recorded ``retrieval_recall_min measured=0.0000 … FAIL`` — a number that reads as
    "the system found nothing" and means "there was no gold". The membership gates stay as
    gates (they are the reading that says so); everything else is unmeasured.
    """
    reason = "; ".join(reasons)
    kept: list[GateResult] = []
    skips: list[GateSkip] = []
    membership = {g for g, _m in MEMBERSHIP_GATE.values()}
    for gate in gates:
        if gate.gate in membership or gate.gate.split(" (")[0] in membership:
            kept.append(gate)
        else:
            skips.append(GateSkip(gate=gate.gate, reason=reason, stratum=gate.stratum))
    return kept, skips


def _retrieval_mapping_guard(
    scores: SuiteScores, gates_cfg: dict, report: object | None
) -> tuple[dict[str, float], list[GateResult]]:
    """Persist the gold offset-frame mapping outcome and fail loud on collapse.

    The live retrieval adapter remaps gold judgments to the canonical frame and
    DROPS any it cannot locate (:class:`GoldMappingReport`, fail-loud per
    judgment). When the mapping loses every relevant judgment for a stratum,
    each query there is zero-relevant, ``recall_at_k`` is OMITTED, the configured
    recall gate silently vanishes, and a completely unmeasured stack reads as
    PASS (exit 0). Because ``load_suite`` guarantees every retrieval query
    carries a grade>=2 judgment in the source frame, a stratum (or the suite)
    whose ``recall_at_k`` is absent can only mean the mapping dropped all its
    relevant judgments — so we emit an explicit FAILING gate there and persist
    ``located_fraction`` + the failure count into the scored report.
    """
    extra_metrics: dict[str, float] = {}
    extra_gates: list[GateResult] = []
    if report is not None:
        extra_metrics["gold_located_fraction"] = float(report.located_fraction)  # type: ignore[attr-defined]
        extra_metrics["gold_mapping_failures"] = float(len(report.failures))  # type: ignore[attr-defined]

    stratum_gate = "retrieval_recall_min"
    if stratum_gate in gates_cfg:
        threshold = float(gates_cfg[stratum_gate])
        from km.evalx.scoring.retrieval import GATED_PAIRS

        for sr in scores.strata:
            # OI-502 (Fable r1 finding 2): only a GATED pair stratum can owe `recall_at_k`.
            # A report-only pair carries `report_only_recall_at_k`, and a language CELL stratum
            # (keyed query_language/chunk_language, no "pair") is never gated — a FAIL for either
            # would be the OI-386 defect (a verdict printed on a report-only reading).
            if sr.stratum.get("pair") not in GATED_PAIRS:
                continue
            if sr.details.get("queries", 0) > 0 and "recall_at_k" not in sr.metrics:
                extra_gates.append(
                    GateResult(
                        gate=stratum_gate,
                        metric="recall_at_k",
                        threshold=threshold,
                        measured=0.0,
                        passing=False,
                        stratum=sr.stratum,
                    )
                )
    suite_gate = "retrieval_recall_suite_min"
    from km.evalx.scoring.retrieval import GATED_PAIRS as _GATED

    # OI-502: the gated suite `recall_at_k` is the macro over GATED-pair queries only, so only
    # they can owe it (an all-extra-pair pack has no gated suite reading to lose).
    total_queries = sum(
        int(sr.details.get("queries", 0))
        for sr in scores.strata
        if sr.stratum.get("pair") in _GATED
    )
    if suite_gate in gates_cfg and total_queries > 0 and "recall_at_k" not in scores.metrics:
        extra_gates.append(
            GateResult(
                gate=suite_gate,
                metric="recall_at_k",
                threshold=float(gates_cfg[suite_gate]),
                measured=0.0,
                passing=False,
                stratum=None,
            )
        )
    return extra_metrics, extra_gates


def _task_provenance_guard(
    summary: dict,
) -> tuple[dict[str, float], list[GateResult]]:
    """Persist the live task run's NFR-5 provenance audit and fail loud when
    raw-span verification silently degraded to no verification.

    The live task adapter counts a cited chunk toward ``provenance_score`` even
    when its canonical span was left UNVERIFIED (no derived/ root, no spanmap) —
    fail-safe so a missing artifact doesn't zero the score, but it means the
    provenance gate can pass with the NFR-5 span check never actually run. We
    persist the audit aggregate and emit an explicit FAILING gate when the
    derived root was missing or no cited chunk resolved to a raw span.
    """
    chunk_cites = int(summary["chunk_cites"])
    raw_ok = int(summary["raw_span_ok"])
    verified_fraction = raw_ok / chunk_cites if chunk_cites else 1.0
    extra_metrics: dict[str, float] = {
        "provenance_chunk_cites": float(chunk_cites),
        "provenance_raw_span_ok": float(raw_ok),
        "provenance_raw_span_unverified": float(summary["raw_span_unverified"]),
        "provenance_raw_span_failed": float(summary["raw_span_failed"]),
        "provenance_verified_fraction": verified_fraction,
        # OI-487 lane Q2 (E8): bracket-like markers the [n] parse could not see (report-only).
        "provenance_unparsed_markers": float(summary.get("unparsed_markers", 0)),
    }
    extra_gates: list[GateResult] = []
    unverified_stack = bool(summary["derived_missing"]) or (chunk_cites > 0 and raw_ok == 0)
    if unverified_stack:
        extra_gates.append(
            GateResult(
                gate="task_provenance_verified",
                metric="provenance_verified_fraction",
                threshold=1.0,
                measured=verified_fraction,
                passing=False,
                stratum=None,
            )
        )
    return extra_metrics, extra_gates


def _extraction_saturation_gates(
    conn, config: Config, gold_items: list, preds: dict[str, ExtractionPrediction]
) -> tuple[list[GateResult], list[GateSkip]]:
    """Assemble the Part-A saturation gate set for a live extraction run (OI-87 wiring).

    Uses an injected :class:`~sqlalchemy.engine.Connection` when given (integration tests seed
    ``extraction_passes`` inside a rolled-back txn — a fresh engine connection would not see those
    uncommitted rows); otherwise opens its own connection to the configured ``km`` DB. The
    DB-scoped gates read the live DB; if that DB is unreachable the gold/prediction-scoped gates
    still run and the DB gates degrade to an explicit skip (never crash the eval run)."""
    from km.claims.extract import _ext_cfg
    from km.evalx.saturation import collect_extraction_saturation_gates, saturation_value_gates

    ext = _ext_cfg(config)
    # The value-F1 floor is config-driven ([extraction].value_f1_min), NEVER the module constant —
    # threading it here keeps the gate threshold a single km.toml PROVISIONAL that gate-e re-derives.
    value_f1_min = float(ext["value_f1_min"])
    if conn is not None:
        return collect_extraction_saturation_gates(
            conn, ext, gold_items, preds, value_f1_min=value_f1_min
        )
    try:
        driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
        engine = make_engine(config)
        with engine.connect() as own_conn:
            return collect_extraction_saturation_gates(
                own_conn, ext, gold_items, preds, value_f1_min=value_f1_min
            )
    except DsnRefused as exc:
        # OI-570: a refused DSN is not "db down" — name it, still never crash the eval (the
        # --write-gates engine in run() refuses loud on the same condition).
        ran, skips = saturation_value_gates(gold_items, preds, ext, value_f1_min=value_f1_min)
        return ran, [
            GateSkip(gate="saturation_db_gates", reason=f"db refused (OI-570): {exc}"),
            *skips,
        ]
    except Exception as exc:  # noqa: BLE001 - DB down must not crash the eval; surface a skip
        ran, skips = saturation_value_gates(gold_items, preds, ext, value_f1_min=value_f1_min)
        return ran, [GateSkip(gate="saturation_db_gates", reason=f"db unavailable: {exc}"), *skips]


def task_membership_metrics(membership: Mapping[str, object]) -> dict[str, float]:
    """The task suite's membership metrics, from ``LiveTaskAdapter.gold_membership``.

    OI-341 R4 gave the task suite ``task_membership_fraction`` /
    ``task_membership_anchors``. OI-387 adds ``task_questions_without_citation_docs``:
    the adapter ALREADY excludes questions with an empty ``required_citation_docs``
    from the membership denominator, but the count never reached the report — so the
    GATED bar's denominator was undefined to anyone reading it. The count is surfaced
    only when the adapter reports it; it is never defaulted to 0, which would fabricate
    "there are none" out of "nobody asked".
    """
    metrics = {
        "task_membership_fraction": float(membership["membership_fraction"]),  # type: ignore[arg-type]
        "task_membership_anchors": float(membership["anchors"]),  # type: ignore[arg-type]
    }
    without = membership.get("questions_without_citation_docs")
    if without is not None:
        metrics["task_questions_without_citation_docs"] = float(without)  # type: ignore[arg-type]
    return metrics


def run_suite(
    suite: str,
    *,
    gold_root: Path,
    adapter_name: str,
    config: Config,
    conn: object | None = None,
    extractor_prompt_path: Path | None = None,
    fanout_k: int | None = 1,
    t1_instrument: Instrument | None = None,
) -> SuiteReport:
    """Load one suite's gold, run the adapter over it, score, and evaluate gates.

    On a retrieval invariant-#8 violation the scorer's
    :class:`~km.evalx.report.CandidateCountError` carries the computed scores;
    the assembled :class:`SuiteReport` is attached to it as ``suite_report``
    before re-raising (G8) so :func:`run` can still write the full report.

    ``conn`` (OI-87): an optional live-DB :class:`~sqlalchemy.engine.Connection` for the
    extraction suite's saturation gates. Passed only by tests that seed the DB in a rolled-back
    transaction; production runs leave it ``None`` and the saturation wiring opens its own
    connection to the configured ``km`` DB.

    ``extractor_prompt_path`` (session 102, the B3 arm seam) hands the adapter an ARM prompt
    FILE — a path, never an arm name. An adapter that cannot take one REFUSES (the flag is
    for the live extraction adapter); the stamp :func:`run` puts in the report header is
    derived from the same file. ``fanout_k`` is the OI-390 width for the per-item prediction
    loop (``<= 1`` = today's serial path).

    ``t1_instrument`` (OI-686 K5): the r3 instrument :func:`run` checked for a gate-writing run. Given, the
    EXTRACTION suite refuses any gold but the r3 suite BEFORE the adapter exists, and a live run is scored a second
    time by the r3 matcher (:func:`km.evalx.t1_governing.score_reading`, the ``t1_governing`` reading the gate write
    reads); its exact-scorer gates are then marked report-only — they are never written and carry no verdict.
    """
    gold_root = Path(gold_root)
    corpus_root = corpus_root_for(gold_root)
    gold = load_suite(gold_root, suite, corpus_root=corpus_root)
    governing = t1_instrument is not None and suite == "extraction"
    if governing:
        check_gold(gold.manifest.content_hash)
    # Design-§9 volume floors, enforced at run for real-curated gold only (the
    # synthetic path is frozen — §6.11 of wave-6b-real-gold-design.md — and its
    # tiny fixtures/suites never enter this branch). Blocking mode fails HERE,
    # before any adapter/model time is spent: a run-stage gold set below the
    # floors is not acceptance-grade evidence, so scoring it would only
    # manufacture numbers that look citable.
    floors: VolumeFloorCheck | None = None
    if gold.manifest.provenance in _FLOOR_CHECKED_PROVENANCES:
        floors = check_volume_floors(
            suite,
            gold.items,
            provenance=gold.manifest.provenance,
            stage=manifest_stage(gold_root / suite),
            waiver=manifest_floor_waiver(gold_root / suite),
            # OI-853: the run's OWN configuration, not the process cache — a run is
            # floor-checked against the first-class list it was given.
            first_class=configured_first_class(config.toml),
        )
        blocking = unwaived_violations(floors)
        if blocking and floors.enforcement == "blocking":
            raise GoldValidationError(
                [
                    f"volume floor (blocking at stage {floors.stage or 'undeclared'}): {v}"
                    for v in blocking
                ]
            )
    # OI-341 R5: the membership pre-flight runs HERE — after the gold is loaded, before the
    # adapter exists and before a single model call. Its subject is [intake].manifest_path.
    # OI-386: which bars carry NO verdict this run, declared by name in [eval].
    report_only = report_only_gates(config)
    preflight = membership_preflight(suite, gold, config)
    adapter = get_adapter(suite, adapter_name, gold=gold, corpus_root=corpus_root)
    if extractor_prompt_path is not None:
        setter = getattr(adapter, "set_extractor_prompt_path", None)
        if not callable(setter):
            raise GoldValidationError(
                [
                    f"{suite}: adapter {adapter_name!r} takes no extractor prompt "
                    "(--extractor-prompt is for the live extraction adapter)"
                ]
            )
        setter(extractor_prompt_path)
    fanout_rec: dict[str, object] = {}
    preds = _predictions(
        suite,
        adapter,
        gold,
        suite_dir=gold_root / suite,
        k=_recall_k(config),
        fanout_k=fanout_k,
        fanout_out=fanout_rec,
    )
    if suite == "retrieval" and hasattr(adapter, "map_gold"):
        # Wave 3b live adapter (OI-3): gold judgments index the SOURCE files;
        # predictions carry canonical-text offsets. map_gold remaps the gold to
        # the canonical frame (fail-loud per judgment) AFTER predictions — the
        # adapter's retrieve() only ever saw gold-stripped items (D-IMPL-11).
        gold = gold.model_copy(update={"items": adapter.map_gold(gold.items)})  # type: ignore[attr-defined]
    try:
        scores = _score(suite, gold, preds, config=config, corpus_root=corpus_root, adapter=adapter)
    except CandidateCountError as exc:
        if exc.scores is None:  # defensive: a bare error has nothing to report
            raise
        exc.suite_report = SuiteReport(
            suite=suite,
            gold_manifest=gold.manifest,
            adapter=adapter.info,  # type: ignore[attr-defined]
            scores=exc.scores,
            gates=evaluate_gates(exc.scores, config.toml.get("gates", {}), report_only=report_only),
            gold_membership=preflight,
            fanout=fanout_rec or None,
        )
        raise
    gates_cfg = config.toml.get("gates", {})
    # Live-adapter observability guards: persist the measurement's own health
    # (gold-mapping located fraction; provenance verification coverage) into the
    # report and emit explicit FAILING gates when an unmeasured stack would
    # otherwise read as PASS (silent-degradation discoverability).
    # ⚠ ORDER (OI-341 R4): the guards' METRICS are merged BEFORE evaluate_gates, so the
    # membership bars (keyed on gold_located_fraction / task_membership_fraction) are
    # ordinary declarative gates rather than a second, hand-rolled gate path.
    guard_gates: list[GateResult] = []
    if suite == "retrieval" and hasattr(adapter, "map_gold"):
        extra_metrics, guard_gates = _retrieval_mapping_guard(
            scores, gates_cfg, getattr(adapter, "last_mapping_report", None)
        )
        scores.metrics.update(extra_metrics)
    elif suite == "task" and hasattr(adapter, "provenance_audit_summary"):
        extra_metrics, guard_gates = _task_provenance_guard(adapter.provenance_audit_summary())  # type: ignore[attr-defined]
        scores.metrics.update(extra_metrics)
    if suite == "task" and hasattr(adapter, "gold_membership"):
        # R4: the task suite has no membership metric at all today.
        membership = adapter.gold_membership(gold.items)  # type: ignore[attr-defined]
        scores.metrics.update(task_membership_metrics(membership))
    gates = evaluate_gates(scores, gates_cfg, report_only=report_only)
    gates.extend(guard_gates)
    if suite in MEMBERSHIP_GATE and adapter.info.kind == "live":  # type: ignore[attr-defined]
        fallback = membership_gate(suite, scores.metrics, gates_cfg)
        if fallback is not None:
            gates.append(fallback)
    # the guard/membership bars are built directly, so they are marked here — a bar that
    # is report-only in one place and a verdict in another is the confusion the flag ends.
    gates = apply_report_only(gates, report_only)
    t1_reading = None
    if governing and adapter.info.kind == "live":  # type: ignore[attr-defined]
        assert t1_instrument is not None
        # OI-686 K5: score the bytes that will be PERSISTED, never the in-memory objects.
        t1_reading = score_reading(
            t1_instrument,
            gold.manifest.content_hash,
            gold.items,
            predictions_lines(gold.items, preds),
        )
        gates = [g.model_copy(update={"report_only": True}) for g in gates]
    # R7: a live run whose gold is not about this corpus is an ABSENCE, not a score. The
    # quality gates become explicit SKIPs; the membership bars stay and say why.
    skips: list[GateSkip] = []
    unmeasured = False
    if adapter.info.kind == "live":  # type: ignore[attr-defined]
        reasons = unmeasured_reasons(
            suite, preflight=preflight, metrics=scores.metrics, gates_cfg=gates_cfg
        )
        if reasons:
            unmeasured = True
            gates, skips = collapse_to_skips(gates, reasons)
    # Part-A saturation gates (OI-87): a live extraction run invokes the saturation gate set
    # against the live km DB + this run's gold/preds. They are surfaced in the report body
    # (SaturationSuiteReport, printed by the CLI) but DELIBERATELY kept out of `gates` — they are
    # report-only diagnostics, not the FR-E2 f1/modality mechanism that write_strata_gates upserts
    # into km.strata_gates. Every gate lands as a ran GateResult or an explicit GateSkip: a gate
    # with absent inputs (no second run, no batch-1 reference, no-gold stratum) is skipped
    # EXPLICITLY, never silently omitted (the green-by-omission bug OI-87 fixes).
    sat_gates: list[GateResult] = []
    sat_skips: list[GateSkip] = []
    if suite == "extraction" and adapter.info.kind == "live":  # type: ignore[attr-defined]
        # `preds` is heterogeneous across suites (`dict[str, object]`), but this branch runs
        # ONLY for suite == "extraction", where `_predictions` filled it from
        # `adapter.extract(item)` — i.e. every value is an ExtractionPrediction.
        sat_gates, sat_skips = _extraction_saturation_gates(
            conn, config, gold.items, cast("dict[str, ExtractionPrediction]", preds)
        )
        # OI-487 lane Q2 (gate audit A8): the saturation bars honour the same report-only
        # declaration as every other bar — before this they printed PASS/FAIL whatever
        # [eval].report_only_gates said, and declaring one was refused as unknown.
        sat_gates = apply_report_only(sat_gates, report_only)
    has_sat = bool(sat_gates or sat_skips)

    if floors is not None:
        # Persist the floor outcome into the scores (floats only, per the
        # metrics contract) AND as a structured record on the suite report.
        # Deliberately NOT GateResults: extraction/resolution/contradiction
        # gates are upserted 1:1 into km.strata_gates by write_strata_gates,
        # and a floor pseudo-gate would pollute that table.
        scores.metrics["volume_floor_violations"] = float(len(floors.violations))
        scores.metrics["volume_floors_advisory"] = 1.0 if floors.enforcement == "advisory" else 0.0
        # OI-384: a waived violation is a NUMBER in the report, not only prose in a manifest.
        scores.metrics["volume_floors_waived"] = float(len(floors.waived_violations))
        if has_sat:
            return SaturationSuiteReport(
                suite=suite,
                gold_manifest=gold.manifest,
                adapter=adapter.info,  # type: ignore[attr-defined]
                scores=scores,
                gates=gates,
                volume_floors=floors,
                saturation_gates=sat_gates,
                saturation_skips=sat_skips,
                skips=skips,
                gold_membership=preflight,
                unmeasured=unmeasured,
                fanout=fanout_rec or None,
                t1_governing=t1_reading,
            )
        return FloorAwareSuiteReport(
            suite=suite,
            gold_manifest=gold.manifest,
            adapter=adapter.info,  # type: ignore[attr-defined]
            scores=scores,
            gates=gates,
            volume_floors=floors,
            skips=skips,
            gold_membership=preflight,
            unmeasured=unmeasured,
            fanout=fanout_rec or None,
            t1_governing=t1_reading,
        )
    if has_sat:
        return SaturationSuiteReport(
            suite=suite,
            gold_manifest=gold.manifest,
            adapter=adapter.info,  # type: ignore[attr-defined]
            scores=scores,
            gates=gates,
            saturation_gates=sat_gates,
            saturation_skips=sat_skips,
            skips=skips,
            gold_membership=preflight,
            unmeasured=unmeasured,
            fanout=fanout_rec or None,
            t1_governing=t1_reading,
        )
    return SuiteReport(
        suite=suite,
        gold_manifest=gold.manifest,
        adapter=adapter.info,  # type: ignore[attr-defined]
        scores=scores,
        gates=gates,
        skips=skips,
        gold_membership=preflight,
        unmeasured=unmeasured,
        fanout=fanout_rec or None,
        t1_governing=t1_reading,
    )


def _extract_staging_rev() -> str:
    from km.claims.extract import STAGING_REV

    return STAGING_REV


def _extractor_prompt_header(path: Path | None) -> dict[str, str]:
    """The report-header keys naming the extractor ARM in force — empty when it is the
    deployed prompt. Rendered sha AND file sha, so a pre-registration's frozen-input sha is
    re-assertable against the file that actually ran."""
    if path is None:
        return {}
    from km.claims.prompt import extractor_prompt_stamp

    stamp = extractor_prompt_stamp(path)
    return {
        "extractor_prompt_path": stamp["path"],
        "extractor_prompt_id": stamp["id"],
        "extractor_prompt_sha256": stamp["sha256"],
        "extractor_prompt_file_sha256": stamp["file_sha256"],
    }


def _pool_identity_header(config: Config) -> dict[str, str | None]:
    """``shipped_pool_mode`` + ``km_toml_path`` + ``km_toml_sha256`` for the report header (km.retrieval.pool.pool_identity)."""
    from km.retrieval.pool import pool_identity

    return pool_identity(config.toml)


#: Adapter names whose adapters are stubs (``kind == "stub"``): every other registered name is a live adapter.
_STUB_ADAPTER_NAMES = frozenset({"stub-perfect"})


def _live_gate_write_planned(suites: list[str], adapter_name: str, *, write_gates: bool) -> bool:
    """D-113 MINOR-1 (OI-570): will this run write strata_gates from a LIVE adapter? Decided BEFORE any suite runs,
    from the adapter NAME and the registry (the kind is known only after construction, so the name stands in for it:
    every registered non-stub name builds a ``kind == "live"`` adapter). The gate-write engine check in :func:`run`
    stays as the backstop for anything this misses."""
    return write_gates and any(
        s in _WRITE_SUITES
        and adapter_name not in _STUB_ADAPTER_NAMES
        and (s, adapter_name) in _ADAPTER_REGISTRY
        for s in suites
    )


#: OI-1106: the shape of the owner ruling a production extraction gate write must name (e.g. ``R-144-12``).
_RULING_ID_RE = re.compile(r"R-\d+-\d+")


def _refuse_production_extraction_gate_write(
    config: Config, owner_ruling: str | None, *, warn: bool = True
) -> None:
    """OI-1106 (INV.05; R-143-91): the T1 extraction check is REPORT-ONLY and writes no strata row to production, so a
    gate-writing LIVE extraction run against production ``km`` REFUSES (fail closed) unless the operator names the
    owner ruling that permits that write (``--production-extraction-write-ruling R-<session>-<n>``). The database is
    read from BOTH the process environment and the run's config; either naming production (or the config DSN not
    parsing) counts as production. A clone or lane database is never refused here. Raises
    :class:`T1GoverningRefused` (exit 2), before a single model call when called from the early check."""
    if owner_ruling is not None and not _RULING_ID_RE.fullmatch(owner_ruling):
        raise T1GoverningRefused(
            f"--production-extraction-write-ruling {owner_ruling!r} is not an owner ruling id (R-<session>-<n>) "
            "(OI-1106)"
        )
    env_db = dsn_database(os.environ.get("KM_DATABASE_URL") or "")
    config_db = dsn_database(config.database_url) if config.database_url else None
    production = PRODUCTION_DB in (env_db, config_db) or bool(
        config.database_url and config_db is None
    )
    if not production:
        return
    if owner_ruling is None:
        raise T1GoverningRefused(
            "a LIVE extraction --write-gates run against the production database is refused: the T1 extraction "
            "check is report-only and writes no strata row to production (INV.05, R-143-91); a production write "
            "needs a separate owner ruling, named with --production-extraction-write-ruling R-<session>-<n> "
            "(OI-1106)"
        )
    if warn:
        print(
            f"warning: a LIVE extraction --write-gates run may write strata rows to PRODUCTION under owner ruling "
            f"{owner_ruling} (OI-1106; INV.05)",
            file=sys.stderr,
        )


def run(
    suites: list[str],
    *,
    gold_root: Path,
    adapter_name: str,
    out_dir: Path,
    write_gates: bool,
    config: Config,
    conn: object | None = None,
    allow_unmeasured: bool = False,
    prereg: Mapping[str, object] | None = None,
    extractor_prompt_path: Path | None = None,
    fanout_k: int | None = 1,
    production_extraction_write_ruling: str | None = None,
) -> EvalReport:
    """Run suites, write the scored-JSON report, optionally write strata_gates.

    OI-1106: a gate-writing LIVE extraction run against production refuses (:class:`T1GoverningRefused`) before any
    suite runs unless ``production_extraction_write_ruling`` names the owner ruling that permits it; the gate-write
    step re-checks (the backstop).

    Raises :class:`km.evalx.report.StubGateError` when ``write_gates`` is
    requested for a non-live extraction adapter (the report file is still
    written — the eval itself ran). The database engine is only constructed
    when a live extraction suite actually needs rows written, so stub runs
    never require ``KM_DATABASE_URL``.

    A :class:`~km.evalx.report.CandidateCountError` (retrieval invariant #8)
    does not abort the run (G8): the remaining suites still run, the full
    EvalReport — violating suite included, with its
    ``candidate_count_violations`` metric — is written, and the error is
    re-raised afterwards so the CLI still exits 1.
    """
    if _live_gate_write_planned(suites, adapter_name, write_gates=write_gates):
        # D-113 MINOR-1 (OI-570): refuse an unset / empty KM_DATABASE_URL BEFORE the suites spend model calls; the
        # gate-write engine below re-checks (the backstop).
        driver_dsn(allow_production=True)
    if "extraction" in suites and _live_gate_write_planned(
        ["extraction"], adapter_name, write_gates=write_gates
    ):
        # OI-1106: refuse a production extraction gate write BEFORE the suites spend model calls.
        _refuse_production_extraction_gate_write(config, production_extraction_write_ruling)
    # OI-686 K5 (lane s143-k5write, D-579): a gate-writing LIVE extraction run is the GOVERNING T1 write. Every r3 pin
    # door runs HERE, before a single model call; the extraction suite is then scored by the r3 instrument and only
    # its rows are written (km.evalx.report._live_rows re-runs the doors at write time).
    t1_instrument = (
        check_instrument()
        if "extraction" in suites
        and _live_gate_write_planned(["extraction"], adapter_name, write_gates=write_gates)
        else None
    )
    suite_reports: list[SuiteReport] = []
    candidate_count_error: CandidateCountError | None = None
    for suite in suites:
        try:
            suite_reports.append(
                run_suite(
                    suite,
                    gold_root=gold_root,
                    adapter_name=adapter_name,
                    config=config,
                    conn=conn,
                    extractor_prompt_path=extractor_prompt_path,
                    fanout_k=fanout_k,
                    t1_instrument=t1_instrument,
                )
            )
        except CandidateCountError as exc:
            if exc.suite_report is None:  # nothing to report — fail loud immediately
                raise
            suite_reports.append(exc.suite_report)
            candidate_count_error = exc
    header = {
        "run_id": str(uuid.uuid4()),
        "created_at": datetime.now(UTC).isoformat(),
        "harness_version": harness_version(),
        "config_hash": config_hash(config),
        # OI-341 R7: stamped into the WRITTEN report, so an unmeasured run that was
        # knowingly allowed can be told apart later from one that was never checked.
        "unmeasured_allowed": allow_unmeasured,
        # OI-386: the pre-registration this run pinned to, beside the config hash.
        **dict(prereg or {}),
        # Session 102 (the B3 arm seam): WHICH extractor prompt this run's claims came from.
        # Absent = the deployed prompts/extractor/v1.md, which is itself a readable fact.
        **_extractor_prompt_header(extractor_prompt_path),
        # OI-487 W12: the claim-staging revision (no EXTRACTOR_VERSION bump in Wave 8).
        "extract_staging_rev": _extract_staging_rev(),
        # Session 115 L-PF (Fable plan r1 MINOR 2): the shipped pool mode + the km.toml bytes the run read.
        **_pool_identity_header(config),
    }
    # Stage-aware floors (see the floor-enforcement section): a run that
    # touched any real-curated suite reports its floor enforcement in the
    # header; any advisory suite makes the WHOLE report loudly
    # non-acceptance-grade — in the header, in the written JSON, and on
    # stderr — because a floor that no longer blocks is a new
    # silent-degradation surface (OI-29 family) unless it screams.
    floor_checks = [
        s.volume_floors
        for s in suite_reports
        if isinstance(s, FloorAwareSuiteReport) and s.volume_floors is not None
    ]
    # OI-384: a WAIVED violation is as loud as an advisory stage — both mean a
    # Design-§9 floor did not block, which is exactly what the banner exists to say.
    advisory = [c for c in floor_checks if c.enforcement == "advisory" or c.waived_violations]
    # A SaturationSuiteReport carries extra fields (saturation_gates/skips) that only serialize
    # through FloorAwareEvalReport's SerializeAsAny[SuiteReport] suites — a plain EvalReport
    # (list[SuiteReport]) would drop them from the written JSON. So route through the
    # serialization-aware report whenever floors OR saturation results are present; synthetic /
    # stub-only runs (neither) stay a plain EvalReport, byte-for-byte unchanged.
    has_saturation = any(isinstance(s, SaturationSuiteReport) for s in suite_reports)
    if floor_checks or has_saturation:
        banner = _advisory_floor_banner(advisory) if advisory else None
        report: EvalReport = FloorAwareEvalReport(
            **header,
            suites=suite_reports,
            acceptance_grade=not advisory,
            advisory_floor_banner=banner,
        )
        if banner is not None:
            print(banner, file=sys.stderr)
    else:
        # Synthetic-only runs: plain EvalReport, byte-for-byte unchanged.
        report = EvalReport(**header, suites=suite_reports)
    for suite_report in report.suites:
        if suite_report.t1_governing is not None:
            # OI-686 K5: the scored predictions land beside the report BEFORE it is written (its JSON names the file).
            persist_predictions(suite_report.t1_governing, Path(out_dir), report.run_id)
    write_report(report, Path(out_dir))
    if candidate_count_error is not None:
        raise candidate_count_error
    if write_gates:
        # Any live gate-writing suite needs the engine (T13-DA-1: resolution/
        # contradiction --write-gates runs crashed with engine=None otherwise).
        needs_engine = any(
            s.suite in _WRITE_SUITES and s.adapter.kind == "live" for s in report.suites
        )
        engine = None
        if needs_engine:
            # OI-570: an unset DSN refuses (no /etc/km/env fallback). NOT inside a try — a
            # --write-gates run with KM_DATABASE_URL unset refuses loud instead of writing
            # strata_gates rows into whatever /etc/km/env names.
            driver_dsn(allow_production=True)
            if any(s.suite == "extraction" and s.adapter.kind == "live" for s in report.suites):
                # OI-1106 backstop: whatever the early check missed, no extraction row reaches production unruled.
                _refuse_production_extraction_gate_write(
                    config, production_extraction_write_ruling, warn=False
                )
            engine = make_engine(config)
        write_strata_gates(engine, report)
    return report


# ---------------------------------------------------------------------------
# km-eval hash support
# ---------------------------------------------------------------------------


def _recompute_manifest_fields(suite_dir: Path, suite: str) -> dict[str, object]:
    """Recount ``content_hash`` / ``item_count`` / ``strata_counts`` from the data files."""
    model = _ITEM_MODELS[suite]
    violations: list[str] = []
    strata: Counter[str] = Counter()
    item_count = 0
    for path in _data_files(suite_dir):
        for lineno, line in enumerate(jsonl_lines(path.read_text(encoding="utf-8")), start=1):
            if not line.strip():
                continue
            try:
                item = model.model_validate(json.loads(line))
            except Exception as exc:  # noqa: BLE001 - reported as a violation
                violations.append(f"{suite}: {path.name}:{lineno}: cannot recount item: {exc}")
                continue
            item_count += 1
            strata[serialize_stratum(suite, item_stratum(suite, item))] += 1
    if violations:
        raise GoldValidationError(violations)
    return {
        "content_hash": compute_content_hash(suite_dir),
        "item_count": item_count,
        "strata_counts": dict(strata),
    }


def refresh_manifest(gold_root: Path, suite: str, *, write: bool) -> tuple[bool, dict[str, object]]:
    """Recompute a suite manifest's derived fields; optionally rewrite them.

    Returns ``(changed, computed)`` where ``computed`` holds the recomputed
    ``content_hash`` / ``item_count`` / ``strata_counts``. With ``write=True``
    and a stale manifest, ONLY those three fields are rewritten — everything
    else (``version``, ``provenance``, ``annotation``, ``created``, …) is
    preserved byte-for-byte in value. Raises :class:`GoldValidationError`
    when the manifest is missing/unreadable or an item can't be parsed.
    """
    suite_dir = Path(gold_root) / suite
    manifest_path = suite_dir / "manifest.json"
    if not manifest_path.is_file():
        raise GoldValidationError(
            [f"{suite}: manifest.json missing in {suite_dir} (nothing to refresh)"]
        )
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GoldValidationError([f"{suite}: manifest.json unreadable: {exc}"]) from exc
    if not isinstance(raw, dict):
        raise GoldValidationError([f"{suite}: manifest.json is not a JSON object"])
    computed = _recompute_manifest_fields(suite_dir, suite)
    changed = any(raw.get(key) != value for key, value in computed.items())
    if write and changed:
        raw.update(computed)
        manifest_path.write_text(
            json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return changed, computed


# ---------------------------------------------------------------------------
# km-eval validate support — Design §9 volume floors
# ---------------------------------------------------------------------------

#: Extractor-prompt SOURCE_TYPE vocabulary — the seven claim-eligible source types
#: (html/other are exempt; code/spreadsheet are claim-ineligible). The floored CELLS are
#: this tuple × the configured first-class languages (:func:`extraction_floor_languages`,
#: OI-853): fourteen while the list was {en, ru}, twenty-one since zh joined it.
CLAIM_ELIGIBLE_SOURCE_TYPES = (
    "contract",
    "standard",
    "techdoc",
    "textbook",
    "paper",
    "email",
    "chat",
)

_EXTRACTION_TAG_FLOORS = {
    "scope_bearing": 60,
    "hedged": 40,
    "homonym": 30,
    "cross_plane": 30,
}

_CONTRADICTION_CLASSES = (
    "hard",
    "requirement_gap",
    "governance",
    "scope_mismatch",
    "bounds_anomaly",
    "semantic_advisory",
    "none",
)

_RETRIEVAL_PAIR_FLOORS = {"en-en": 20, "en-ru": 20, "ru-en": 20, "ru-ru": 20, "visual": 8}

_TASK_KIND_FLOORS = {"contradiction": 8, "scaffolding": 6}

# ⚠ W8-3 lane Z (E9 B3 W3.4) does NOT add "zh_print" here, and the omission is the point.
# This tuple is not an enum mirror: it IS the OCR suite's VOLUME-FLOOR key set, and the
# floor check demands >= 10 items per member. MEASURED: adding "zh_print" here
# immediately fails `TestVolumeFloors::test_ocr_floor_met` and the CLI validate command
# with "stratum:zh_print count 0 below floor 10", because no zh OCR gold exists yet.
# Widening the floor table is E9 B6's act, IN THE SAME COMMIT as the zh gold that
# satisfies it (lane C hand-off 2: the zh floor entries are a controller act at W8-4
# step 5). The goldset Literal IS widened, so a zh OCR row PARSES today; it simply does
# not yet carry a floor.
_OCR_STRATA = ("en_print", "ru_print", "mixed", "tables", "figures", "degraded")


def extraction_floor_languages(first_class: Collection[str] | None = None) -> tuple[str, ...]:
    """The languages whose ``source_type × language`` cells carry the extraction floor (OI-853).

    The loop used to be the literal ``("en", "ru")``, so a first-class language outside that
    pair was never floor-checked: zh from the W8-5 G.6c flip on, and Farsi on the day it joins.
    It is now ``km.toml [languages].first_class`` — the SAME list the eval-frame lockstep check
    keys on (``km.health.checks.lang``), so "first-class" cannot mean one set to the frame and
    another to the floors.

    ``first_class=None`` reads the process's loaded ``km.toml``
    (:func:`km.common.lang.first_class`, which REFUSES an unknown code rather than looping a
    typo); a caller with a configuration in hand passes its own list (:func:`run_suite` does).
    Sorted, so the ``cell:`` keys of ``counts`` keep one order whatever order the list is
    written in — and ``en`` still precedes ``ru``, as under the literal.

    A language that is in the FRAME but not in this list (an ACTIVE language awaiting its
    first-class flip, such as fa while its gold is frame-only) carries no floor here.
    """
    codes = configured_first_class() if first_class is None else first_class
    return tuple(sorted(set(codes)))


def volume_floor_violations(
    suite: str, items: list, *, first_class: Collection[str] | None = None
) -> tuple[dict[str, int], list[str]]:
    """Check a loaded suite against the Design-§9 volume floors.

    Returns ``(counts, violations)``: the counts quoted in the wave report and
    every unmet floor. Floors are lower bounds only — extra gold is never a
    violation. ``first_class`` is :func:`extraction_floor_languages`'s argument.
    """
    counts, named = _named_floor_violations(suite, items, first_class=first_class)
    return counts, [message for _, message in named]


def _named_floor_violations(
    suite: str, items: list, *, first_class: Collection[str] | None = None
) -> tuple[dict[str, int], list[tuple[str, str]]]:
    """:func:`volume_floor_violations` keeping each violation's FLOOR NAME.

    OI-384's waiver is per stratum (``pair:ru-en``), so the name has to survive
    as data — parsing it back out of the message string would make the waiver
    depend on prose.
    """
    counts: dict[str, int] = {"total": len(items)}
    violations: list[tuple[str, str]] = []

    def floor(name: str, actual: int, minimum: int) -> None:
        counts[name] = actual
        if actual < minimum:
            violations.append((name, f"{suite}: {name} count {actual} below floor {minimum}"))

    if suite == "extraction":
        floor("total", len(items), 300)
        tag_counts = Counter(tag for item in items for tag in item.tags)
        for tag, minimum in _EXTRACTION_TAG_FLOORS.items():
            floor(f"tag:{tag}", tag_counts.get(tag, 0), minimum)
        cell_counts = Counter((item.source_type, item.language) for item in items)
        floor_languages = extraction_floor_languages(first_class)
        for source_type in CLAIM_ELIGIBLE_SOURCE_TYPES:
            for language in floor_languages:
                floor(
                    f"cell:{source_type}/{language}",
                    cell_counts.get((source_type, language), 0),
                    12,
                )
    elif suite == "resolution":
        floor("total", len(items), 120)
        trap_counts = Counter(item.trap for item in items)
        floor("trap:cross_script_twin", trap_counts.get("cross_script_twin", 0), 40)
        floor("trap:homonym", trap_counts.get("homonym", 0), 30)
    elif suite == "contradiction":
        floor("total", len(items), 60)
        class_counts = Counter(item.expected for item in items)
        for cls in _CONTRADICTION_CLASSES:
            floor(f"expected:{cls}", class_counts.get(cls, 0), 1)
        floor("cross_language", sum(1 for item in items if item.cross_language), 4)
    elif suite == "retrieval":
        floor("total", len(items), 80)
        pair_counts = Counter(item.pair for item in items)
        for pair, minimum in _RETRIEVAL_PAIR_FLOORS.items():
            floor(f"pair:{pair}", pair_counts.get(pair, 0), minimum)
    elif suite == "task":
        floor("total", len(items), 25)
        kind_counts = Counter(item.kind for item in items)
        for kind, minimum in _TASK_KIND_FLOORS.items():
            floor(f"kind:{kind}", kind_counts.get(kind, 0), minimum)
    elif suite == "ocr":
        floor("total", len(items), 60)
        stratum_counts = Counter(item.stratum for item in items)
        for stratum in _OCR_STRATA:
            floor(f"stratum:{stratum}", stratum_counts.get(stratum, 0), 10)
    else:  # pragma: no cover - suite vocabulary guarded upstream
        raise ValueError(f"unknown suite {suite!r}")

    return counts, violations


def worldspec_realization_violations(items: list, corpus_root: Path) -> list[str]:
    """AC-3: every planted worldspec anomaly with an ``expected_tension`` must be
    realized by at least one contradiction gold pair (via ``anomaly_id``)."""
    worldspec_path = Path(corpus_root) / "worldspec.json"
    if not worldspec_path.is_file():
        return []
    try:
        worldspec = json.loads(worldspec_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    realized = {item.anomaly_id for item in items if item.anomaly_id}
    # Only anomalies that EXPECT a tension realize as contradiction-gold pairs. The W2
    # world (session 19) carries entity-level kinds (cross_script_twin, alias_variant,
    # homonym) and near_dupe rows with an explicit ``"expected_tension": null`` — those
    # realize via their own gold suites (crosslingual/neardupe emitters), never via
    # pairs, so a null must exempt exactly like an absent key (the pilot's shape).
    return [
        f"contradiction: worldspec anomaly {anomaly['id']!r} "
        f"(expected_tension={anomaly['expected_tension']!r}) is not realized by any gold pair"
        for anomaly in worldspec.get("anomalies", [])
        if isinstance(anomaly, dict)
        and anomaly.get("expected_tension") is not None
        and anomaly.get("id") not in realized
    ]


# ---------------------------------------------------------------------------
# stage-aware floor enforcement (Wave 6b Phase 2 — Design §9 deviation, its
# own D-IMPL in the addendum)
# ---------------------------------------------------------------------------
#
# The Design-§9 floors were sized for the run-stage corpus (500–1,000 docs); a
# crawl (~10 docs) or walk (125 docs) corpus fails them BY CONSTRUCTION (see
# docs/progress/wave-6b-phase2-corpus-coverage.md). The floor NUMBERS never
# change here — what the manifest's declared stage decides is whether a
# violation BLOCKS the run or is reported as advisory.
#
# The relaxation is keyed to the gold suite's MANIFEST (declared ``stage`` +
# ``provenance``), never to a config flag: a config flag is something a future
# session can flip and leave advisory forever, while the manifest ties the
# relaxation to one specific, declared, provenanced gold set. LOUDNESS IS
# LOAD-BEARING: an eval gate that no longer blocks is itself a new
# silent-degradation surface (OI-29 family) created by this very change — the
# whole point of the floors is that they stop us fooling ourselves, so an
# advisory-floor report must be unmistakably non-acceptance-grade in the
# report header and on the operator's terminal. If it can be read as
# acceptance-grade at a glance, this change built the thing it was guarding
# against.

#: Manifest-declared corpus stages (authoritative naming): crawl ≈ 10 docs,
#: walk = 125 docs, run = the 500–1,000-doc corpus the floors were sized for.
GOLD_STAGES = ("crawl", "walk", "run")

#: Stages whose floor violations are reported as ADVISORY instead of blocking
#: — only ever honored for ``provenance == "real-curated"`` manifests.
ADVISORY_FLOOR_STAGES = ("crawl", "walk")

#: OI-384 — the manifest ``provenance`` values whose floors are CHECKED at run.
#: Before OI-384 this was the single value ``"real-curated"``, so the OI-341
#: packs (which declare ``"real"``) skipped :func:`check_volume_floors`
#: entirely: their ``ru-en`` shortfall (16 against the Design-§9 floor of 20)
#: never reached the report JSON, the banner, or an ``acceptance_grade`` key.
#: ``floor_enforcement`` is DELIBERATELY unchanged, so ``real`` is BLOCKING —
#: the only relaxation is a manifest ``floor_waiver`` naming the stratum and
#: its reason (:func:`manifest_floor_waiver`). Synthetic gold never enters the
#: run-time floor path (its behaviour is frozen).
_FLOOR_CHECKED_PROVENANCES = ("real", "real-curated")


def manifest_stage(suite_dir: Path) -> str | None:
    """The suite manifest's declared ``stage``, or None (→ blocking, fail-closed).

    Read raw from ``manifest.json`` the same defensive way goldset's
    ``_suite_provenance_for_hash`` reads ``provenance`` — ``SuiteManifest``
    tolerates-and-drops unknown keys, so the ``stage`` key rides in
    ``manifest.json`` without touching the frozen manifest model, the loader,
    or any content hash (hashes cover data files, never the manifest;
    :func:`refresh_manifest` preserves the key on rewrite). A missing file,
    unreadable JSON, missing key, or a value outside :data:`GOLD_STAGES` all
    return None: the relaxation must be explicitly declared, so every
    undeclared/typo'd stage stays blocking.
    """
    manifest_path = Path(suite_dir) / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        stage = json.loads(manifest_path.read_text(encoding="utf-8")).get("stage")
    except (OSError, json.JSONDecodeError):
        return None
    return stage if stage in GOLD_STAGES else None


def manifest_floor_waiver(suite_dir: Path) -> dict[str, str]:
    """The suite manifest's ``floor_waiver`` map: ``{"<floor name>": "<reason>"}``.

    OI-384. Read raw, defensively, exactly like :func:`manifest_stage` — a
    non-model key rides in ``manifest.json`` without touching ``SuiteManifest``,
    the loader, or any content hash (hashes cover data files, never the
    manifest). Anything that is not a ``str -> str`` mapping returns ``{}``:
    a waiver must be an explicit, readable, per-stratum statement with a
    reason, so a malformed one waives nothing (fail-closed).
    """
    manifest_path = Path(suite_dir) / "manifest.json"
    if not manifest_path.is_file():
        return {}
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8")).get("floor_waiver")
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str) and v.strip()
    }


def floor_enforcement(provenance: str, stage: str | None) -> Literal["blocking", "advisory"]:
    """Whether floor violations block or are advisory for one gold suite.

    Advisory ONLY when the manifest declares BOTH ``provenance ==
    "real-curated"`` AND ``stage`` in :data:`ADVISORY_FLOOR_STAGES` — the
    synthetic/"real" paths and every undeclared or run-stage manifest are
    blocking (fail-closed; see the section comment above for why the loud,
    narrow gating is load-bearing).
    """
    if provenance == "real-curated" and stage in ADVISORY_FLOOR_STAGES:
        return "advisory"
    return "blocking"


class VolumeFloorCheck(BaseModel):
    """One suite's Design-§9 floor outcome as enforced at run.

    ``acceptance_grade`` is about the FLOORS only: True means they were
    enforced blocking (Design §9 as written); False means the manifest's
    declared crawl/walk stage relaxed them to advisory, so the run's results
    must never be cited as acceptance evidence — even when ``violations`` is
    empty, because a crawl/walk gold set is by declaration not the run-stage
    set.
    """

    suite: str
    provenance: str
    stage: str | None  # None = undeclared/unknown (always blocking)
    enforcement: Literal["blocking", "advisory"]
    acceptance_grade: bool  # enforcement == "blocking" AND nothing waived
    counts: dict[str, int]
    #: EVERY unmet floor, waived ones included — a waiver never deletes a violation.
    violations: list[str]
    #: OI-384 — the subset of ``violations`` a manifest ``floor_waiver`` NAMED.
    #: They did not block; they are carried, reasoned, and make the report
    #: non-acceptance-grade.
    waived_violations: list[str] = []
    #: floor name -> the manifest's stated reason (and its discharge).
    waiver_reasons: dict[str, str] = {}
    #: OI-384 / Fable r1 finding 8 — floors the manifest still WAIVES but which are now MET.
    #: A stale waiver is fail-safe for verdicts (it silences nothing) but it is also silent,
    #: so the discharge would never be confirmed and the manifest row would never come out.
    waivers_discharged: dict[str, str] = {}


def check_volume_floors(
    suite: str,
    items: list,
    *,
    provenance: str,
    stage: str | None,
    waiver: Mapping[str, str] | None = None,
    first_class: Collection[str] | None = None,
) -> VolumeFloorCheck:
    """:func:`volume_floor_violations` (numbers unchanged) + the manifest-keyed
    blocking/advisory decision + OI-384's named waivers, as one reportable record.

    ``waiver`` maps a FLOOR NAME (``"pair:ru-en"``) to the reason it is waived.
    A named violation is still reported — it moves into ``waived_violations``
    and costs the report its acceptance grade; it just does not raise.
    ``first_class`` is :func:`extraction_floor_languages`'s argument (OI-853).
    """
    counts, named = _named_floor_violations(suite, items, first_class=first_class)
    enforcement = floor_enforcement(provenance, stage)
    waiver = dict(waiver or {})
    violated_names = {name for name, _ in named}
    waived = [message for name, message in named if name in waiver]
    reasons = {name: waiver[name] for name, _ in named if name in waiver}
    discharged = {name: reason for name, reason in waiver.items() if name not in violated_names}
    return VolumeFloorCheck(
        suite=suite,
        provenance=provenance,
        stage=stage,
        enforcement=enforcement,
        acceptance_grade=enforcement == "blocking" and not waived,
        counts=counts,
        violations=[message for _, message in named],
        waived_violations=waived,
        waiver_reasons=reasons,
        waivers_discharged=discharged,
    )


def unwaived_violations(check: VolumeFloorCheck) -> list[str]:
    """The violations that still BLOCK — every violation the manifest did not name."""
    waived = set(check.waived_violations)
    return [v for v in check.violations if v not in waived]


class FloorAwareSuiteReport(SuiteReport):
    """SuiteReport + the run-time floor check (real-curated suites only;
    synthetic suites keep returning the plain :class:`SuiteReport`)."""

    volume_floors: VolumeFloorCheck | None = None


class SaturationSuiteReport(FloorAwareSuiteReport):
    """SuiteReport + the Part-A saturation gate set (OI-87), for a live extraction run.

    Subclasses :class:`FloorAwareSuiteReport` so a real-curated extraction run carries BOTH its
    ``volume_floors`` and the saturation results in one report; ``volume_floors`` defaults to
    ``None`` for the common synthetic-gold case. ``saturation_gates`` are ran GateResults
    (pass/fail); ``saturation_skips`` are the EXPLICIT unmeasured gates (OI-87/OI-89). Both are
    report-only diagnostics — deliberately separate from ``gates`` so the FR-E2 ``strata_gates``
    writer never sees them.
    """

    saturation_gates: list[GateResult] = []
    saturation_skips: list[GateSkip] = []


class FloorAwareEvalReport(EvalReport):
    """EvalReport + top-level (header) floor-enforcement fields, emitted only
    when at least one suite ran with a run-time floor check — synthetic-only
    runs keep producing the plain :class:`EvalReport`, byte-for-byte."""

    #: Redeclared so :class:`FloorAwareSuiteReport` entries serialize with
    #: their ``volume_floors`` field (the parent's ``list[SuiteReport]``
    #: declaration would silently drop subclass fields at model_dump time).
    suites: list[SerializeAsAny[SuiteReport]]
    #: False = at least one suite's floors were advisory → the whole report is
    #: NOT acceptance-grade, regardless of how its gates read.
    acceptance_grade: bool = True
    advisory_floor_banner: str | None = None


def _advisory_floor_banner(checks: list[VolumeFloorCheck]) -> str:
    """The unmistakable header/terminal banner for a run whose floors did not block.

    TWO mechanisms reach it and they say DIFFERENT things (Fable r1 finding 3) — the banner
    is written to be quoted verbatim into run logs, so stating the wrong mechanism is a
    fabricated citation:

    - a crawl/walk STAGE relaxation, which only ever applies to ``real-curated`` gold and is
      discharged by producing run-stage gold;
    - a manifest FLOOR WAIVER (OI-384), which applies to any floor-checked provenance
      (``real`` included, where enforcement is still ``blocking``) and is discharged by
      MEETING the named floor — not by declaring a stage.

    Both can hold at once, so both clauses are emitted when both apply, each naming its own
    suites and its own discharge.
    """
    advisory = [c for c in checks if c.enforcement == "advisory"]
    waived = [c for c in checks if c.waived_violations]
    clauses: list[str] = []
    if advisory:
        stages = "/".join(sorted({c.stage or "undeclared" for c in advisory}))
        suites = ", ".join(f"{c.suite} ({len(c.violations)} floor violation(s))" for c in advisory)
        clauses.append(
            f"gold manifest(s) declare stage '{stages}' (provenance real-curated), so "
            f"Design-§9 volume floors did NOT block for: {suites}. Acceptance requires a "
            "gold set whose manifest declares stage 'run'."
        )
    if waived:
        rows = "; ".join(
            f"{c.suite}: {name} — {reason}"
            for c in waived
            for name, reason in c.waiver_reasons.items()
        )
        provenances = "/".join(sorted({c.provenance for c in waived}))
        clauses.append(
            f"MANIFEST FLOOR WAIVER(S) in force (provenance {provenances}): {rows}. "
            "Acceptance requires the named floor(s) MET, not waived — the waiver's own "
            "stated discharge is the only route."
        )
    return (
        "*** NOT ACCEPTANCE-GRADE — VOLUME FLOORS DID NOT BLOCK *** "
        + " ".join(clauses)
        + " Do NOT cite this report as acceptance (AC) evidence."
    )


# ---------------------------------------------------------------------------
# km-eval template support (M28 annotation template)
# ---------------------------------------------------------------------------


#: Minimal model-valid placeholders for nested models whose validators reject
#: the all-blank shape (GoldSpan requires a non-empty quote and a non-empty,
#: non-negative span — gate finding G5); the template must stay loadable.
_TEMPLATE_OVERRIDES: dict[type[BaseModel], dict[str, object]] = {
    GoldSpan: {"quote": "?", "char_start": 0, "char_end": 1},
}


def _blank_value(annotation: object) -> object:
    origin = get_origin(annotation)
    if origin is Literal:
        return get_args(annotation)[0]
    if origin in (types.UnionType, Union):
        args = get_args(annotation)
        if type(None) in args:
            return None
        return _blank_value(args[0])
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return _blank_model(annotation)
    if origin is list:
        (inner,) = get_args(annotation)
        if isinstance(inner, type) and issubclass(inner, BaseModel):
            return [_blank_model(inner)]  # show the nested item shape
        return []
    if origin is dict or annotation is dict:
        return {}
    if annotation is bool:
        return False
    if annotation is str:
        return ""
    if annotation is int:
        return 0
    if annotation is float:
        return 0.0
    raise TypeError(f"no blank value for annotation {annotation!r}")  # pragma: no cover


def _blank_model(model: type[BaseModel]) -> dict[str, object]:
    override = _TEMPLATE_OVERRIDES.get(model)
    if override is not None:
        return copy.deepcopy(override)
    out: dict[str, object] = {}
    for name, field in model.model_fields.items():
        if field.default is not PydanticUndefined:
            out[name] = copy.deepcopy(field.default)
        else:
            out[name] = _blank_value(field.annotation)
    return out


def blank_item(suite: str) -> dict[str, object]:
    """A blank (but model-valid) gold item for a suite — the annotation template."""
    return _blank_model(_ITEM_MODELS[suite])


def template_text(suite: str) -> str:
    """Comment header + one blank JSONL line for the suite's item model (M28)."""
    model = _ITEM_MODELS[suite]
    header = (
        f"# km-eval annotation template — suite {suite!r}, item model {model.__name__}\n"
        f"# One JSON object per line (JSONL); Literal fields show their first allowed value.\n"
        f"# Delete these comment lines before adding items under eval/gold/{suite}/.\n"
    )
    return header + json.dumps(blank_item(suite), ensure_ascii=False) + "\n"
