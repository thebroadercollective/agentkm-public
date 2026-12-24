"""OI-433 / OI-485 — the REPORT-ONLY arm driver for the synthetic dots pack (session 118, lane DOTS, W9-B T13).

    python eval/tools/oi433_arms.py --run-root <dir> [--legs L-HYB,L-INC,L-KFW,L-REP] [--width 8] [--limit N]
                                   [--page-id ID ...]

Plan: eval/reports/session-118/lanes/dots/PLAN.txt (ROW 1). What it is:

* it REUSES the OI-11 pilot's production-path unit — ``ocr_bakeoff.pilot.transcribe_one`` over
  ``km.ingest.ocr.transcribe_page_trusted`` with the arm set by ``arm_config`` on a DEEP COPY of the loaded toml, every
  call recorded by ``RecordingLLM`` — and ``model_validator.common.self_load`` for the fan-out. ``pilot.py`` and its
  PINNED page-set manifest are never touched: this driver's preflight reads ``eval/synthetic-dots/pilot-manifest.json``;
* legs: ``L-HYB`` (hybrid_enabled true), ``L-INC`` (false), ``L-KFW`` (the OI-485 witness: the production figure stage —
  ``figures.ocr_page_figure`` + ``figure_stage.prepare_figures`` — over a throwaway derived dir whose PageText is marked
  ``ocr_abstained`` as a STATED counterfactual, figure prompt pinned to v1 by sha), ``L-REP`` (a second replicate of
  L-HYB and L-INC, written as ``L-REP-HYB`` / ``L-REP-INC``);
* every leg reads the ENGINE-REPORTED serve identity of km-ocr AND km-ocr-dots at its start and end
  (``km.common.serving.engine_serve_identity``); a moved compared field, or an unreadable read, VOIDS the leg and STOPS
  the chain (OI-488, lane rule 35);
* the dots arm has a certification door (Fable r1 m1): the explicit-``true`` arm skips the ``auto`` door
  (``ocr_hybrid.resolve_hybrid`` returns before its certified read), so this preflight asserts the engine-read dots root
  equals ``[ocr].hybrid_dots_certified_root`` and REFUSES otherwise;
* refusals before any client: no ``KM_DISPATCH_URL``; ``KM_DATABASE_URL`` SET (nothing here may reach a database); a
  page-set sha moved; ``--width`` above the dispatcher's declared cap of an alias the legs touch; identity unreadable;
  the certified-root door.

CORPUS LEGS (session 123, plan RUNAWAY Rev 7 section 2 — eval/reports/session-122/plans/runaway/PLAN.txt), one per
invocation and never mixed with the pack legs:

    python eval/tools/oi433_arms.py --run-root <dir> --legs L-RW [--rw-parts ocr,fig] [--figure-max N] [--limit N]
    python eval/tools/oi433_arms.py --run-root <dir> --legs L-314 --page-list <tsv> [--expect-src <fork src>]
                                    [--expect-identity <BEFORE run root>/L-314-OCR/identity-end.json]
    python eval/tools/oi433_arms.py --run-root <dir> --legs L-608 [--limit N] [--l608-rate-tok-s R]
                                    [--l608-rerun-of <VOID run root> ...]

* ``L-RW`` — the live rehearsal of R1-R3 over REAL E-final renders (read-only under ``--derived-root``): the OCR set
  (the OCR_RUNAWAY pages + the 20 longest healthy km-ocr pages) on the production ``transcribe_page_trusted`` with the
  capture lever pointed at ``<run root>/local-only/cut-bodies/``, then the four figure documents through
  ``prepare_figures(force=True)`` twice — lever OFF, and lever ON with a DRIVER-ONLY approving stub (never shipped).
  Assertions 1-5 per sub-leg into ``assertions.json``; exit 1 on any miss.
* ``L-314`` — the OI-314 arm (R-122-42): the page list on the production path, OCR_RUNAWAY read off the
  driver-constructed PageText through ``_runaway_outcome``; REPORT-ONLY. The BEFORE arm runs THIS file against a
  ``git archive <fork sha> src prompts km.toml`` extract (the config and the OCR prompt resolve relative to the imported
  src's repo root; step 0 refuses a missing km.toml; ``--expect-src`` asserts the src tree); the AFTER arm passes the BEFORE arm's end
  identity (``--expect-identity``), and any move refuses the pair.
* ``L-608`` — plan OI608WIRE W3 (section 3c): the OI-608 (d)'s FRESH held-out harvest over the frozen item list
  ``eval/packs/oi608/heldout-figures-v1.json`` — four passes of the PRODUCTION ``prepare_figures(force=True)`` (H1-r1 and
  H1-r2 at figure_max_tokens 2,048, H2 at 1,024, the EFFECT pass at 4,096), lever OFF, the production figure prompt and the
  production analyzer (registered by figure_stage's own import, never cleared), each pass over FRESH LISTED-ONLY copies
  (every page's PageText carries only its listed Figure rows, figure_text {}, E-final's fences stripped), the capture
  lever pointed at a per-pass / per-document directory under ``<run root>/local-only/cut-bodies/``; every answer's body
  and rater text go to ``<run root>/local-only/bodies/`` (sha256 in the raw log). Doors before any call: the PREREG pins
  (figure prompt sha, analyzer triple, pack sha), the PREREG tag, the production analyzer registered, the 4,096 pass's
  start check. LEG-END ASSERTION: per document and pass the multiset of image paths asked == the listed set (exit 1,
  readings VOID, otherwise). ``--limit N`` is RECORDED in chain.json and makes the root UNSCORABLE (the post-tag
  rehearsal; session-125 r1 review MAJOR-1 / NIT-7). A VOID leg is re-run WHOLE on a FRESH root naming the voided
  roots (``--l608-rerun-of``, at most 2; MINOR-2): only on such a re-run does a CONTENT-refused figure pass the leg-end
  assertion (it is then dropped and counted downstream, never silent).
* ``L-433`` — the OI-433 L17 CAPTURE (session 142, lane s142-l17kit; card
  eval/reports/session-142/lanes/l17kit/L17-CARD.txt): the pre-screened page list (``oi433_l17/prescreen.py``'s
  ``population.tsv`` / ``widening.tsv``, header row skipped, column 3 ignored) on the production
  ``transcribe_page_trusted`` with ``[ocr].dots_structured_tables`` forced FALSE on a deep copy of the toml (EVAL.28: the
  instrument never inherits the lever it measures; the base value is recorded). Each page's FULL call list, bodies
  included (the raw dots layout array), is written to ``<run root>/local-only/emissions/<sha>/<NNNN>.json`` (LANE.09;
  text-bearing) and the raw log keeps body sha256s only, as every corpus leg; the row adds ``result_markdown_sha256``
  (the OCRResult's own markdown, lever off) — the arms builder re-renders the legacy arm from the emission and asserts
  that sha (a wrong emission after an escalate or a retry is caught there). REPORT-ONLY; the arms are rendered
  afterwards, model-free, by ``oi433_l17/replay.py``.
* Step 0 of every corpus leg: both identities readable (full compared set, printed), the certified dots root, the imported src tree
  and its ocr.py sha256 recorded. Raw logs carry NO corpus text (bodies hashed). The identity read is host-direct
  (km.common.serving) — an EXISTING tool's read, listed as a W9-G migration item (R-118-26).

Width: default 8 = the dispatcher's per-engine cap for km-ocr and km-ocr-dots; each request self-admits through the
dispatcher on the client it wraps (no second admission path). Each raw row records the in-flight count when its unit
started and each summary the peak (OI-390). REPORT-ONLY: it judges nothing — ``oi433_score.py`` reads the logs.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import functools
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PACK_DIR = REPO_ROOT / "eval" / "synthetic-dots"
PACK_MANIFEST = PACK_DIR / "pilot-manifest.json"
PAGE_SETS = ("pilot-set-born-digital", "pilot-set-scan-sim")
ALIASES = ("km-ocr", "km-ocr-dots")
#: The serve-identity fields compared start vs end (engine_serve_identity's record).
COMPARED = (
    "root",
    "vllm_version",
    "max_model_len",
    "cache_dtype",
    "block_size",
    "enable_prefix_caching",
)
#: The figure prompt the OI-485 witness is pinned to (lane FC2 may move [ocr].figure_prompt_path to v2). The sha is over
#: the prompt TEXT load_figure_prompt returns (what is sent), not the file bytes.
FIGURE_PROMPT_V1 = "prompts/ocr/figure-v1.md"
FIGURE_PROMPT_V1_SHA = "1c505a55f2baba3b77930f54afe13f580cb12c3f967787c178e9e0397cb096b0"
LEGS = (
    "L-HYB",
    "L-INC",
    "L-KFW",
    "L-REP",
)  # the synthetic-pack legs; the corpus legs are CORPUS_LEGS
DEFAULT_WIDTH = 8
#: Fable r2 NIT-3: what in_flight_peak IS. It is this driver's own counter, never a dispatcher reading.
IN_FLIGHT_NOTE = (
    "in_flight_at_start / in_flight_peak = units in flight DRIVER-side (this driver's InFlight counter over its "
    "self_load pool), not a dispatcher reading; admission = the wrapped client's /acquire ticket per request "
    "(LLMClient._chat), which this counter does not observe"
)

if str(REPO_ROOT / "eval" / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "eval" / "tools"))


# =====================================================================================================================
# preflight
# =====================================================================================================================


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_rows(path: Path) -> list[dict]:
    return [
        json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()
    ]


def preflight(env: dict[str, str] | None = None, pack_dir: Path = PACK_DIR) -> str | None:
    """The first refusal, or None. Builds nothing and calls nothing."""
    env = dict(os.environ if env is None else env)
    if not env.get("KM_DISPATCH_URL"):
        return "KM_DISPATCH_URL is not set: every model request must self-admit through the dispatcher (D-IMPL-217)"
    if env.get("KM_DATABASE_URL"):
        return (
            "KM_DATABASE_URL is set: this driver reaches no database and refuses to run with one configured "
            "(unset it in the runline)"
        )
    manifest = json.loads((pack_dir / "pilot-manifest.json").read_text(encoding="utf-8"))
    for name in PAGE_SETS:
        entry = manifest.get("sets", {}).get(name)
        path = pack_dir / f"{name}.jsonl"
        if entry is None or not path.is_file():
            return f"{name}: not a page set of {pack_dir.name}/pilot-manifest.json"
        if _sha(path) != entry.get("sha256"):
            return (
                f"{name}: page-set sha256 moved (manifest {entry.get('sha256')}, file {_sha(path)})"
            )
        for row in read_rows(path):
            if row.get("in_scored_sample"):
                return f"{name}: row {row.get('page_id')} is in a scored sample — this pack scores nothing"
            if not Path(str(row["image_path"])).is_file():
                return f"{name}: image missing for {row.get('page_id')}: {row['image_path']}"
    return None


def load_pages(pack_dir: Path = PACK_DIR) -> list[dict]:
    rows: list[dict] = []
    for name in PAGE_SETS:
        for row in read_rows(pack_dir / f"{name}.jsonl"):
            rows.append({**row, "set": name})
    return rows


def width_refusal(
    width: int, declared: dict[str, Any], aliases: tuple[str, ...] = ALIASES
) -> str | None:
    """Refuse a width above the dispatcher's declared cap of any alias the legs touch, or an undeclared alias."""
    for alias in aliases:
        row = declared.get(alias)
        if not isinstance(row, dict):
            return f"{alias} is not declared by the dispatcher (engine not served)"
        if row.get("down"):
            return f"{alias} is declared DOWN by the dispatcher"
        cap = row.get("cap")
        if isinstance(cap, int) and width > cap:
            return f"--width {width} exceeds {alias}'s dispatcher cap {cap}"
    return None


# =====================================================================================================================
# serve identity (OI-488) + the certified-root door (Fable r1 m1)
# =====================================================================================================================


def read_identities(
    reader: Callable[[str], dict | None], aliases: tuple[str, ...] = ALIASES
) -> dict[str, dict | None]:
    """``aliases`` defaults to the module's pair; leg L-608P passes ("km-ocr",) (plan s128 o608pilot section 6, Fable
    r1 MINOR-5: an unserved km-ocr-dots must not refuse a leg that never calls it). The reader itself is unchanged."""
    return {alias: reader(alias) for alias in aliases}


def identity_moved(
    before: dict[str, dict | None],
    after: dict[str, dict | None],
    aliases: tuple[str, ...] = ALIASES,
) -> tuple[bool, dict[str, list[str]]]:
    """A moved compared field, or an absent / unreadable read on either side, counts as MOVED (conservative)."""
    detail: dict[str, list[str]] = {}
    for alias in aliases:
        b, a = before.get(alias), after.get(alias)
        if (
            not b
            or not a
            or b.get("unread_fields")
            or a.get("unread_fields")
            or not b.get("root")
            or not a.get("root")
        ):
            detail[alias] = ["unread"]
            continue
        diff = [k for k in COMPARED if b.get(k) != a.get(k)]
        if diff:
            detail[alias] = diff
    return bool(detail), detail


def certified_root(toml: dict) -> str:
    from km.ingest.ocr_hybrid import DEFAULT_DOTS_CERTIFIED_ROOT

    return str(
        (toml.get("ocr") or {}).get("hybrid_dots_certified_root") or DEFAULT_DOTS_CERTIFIED_ROOT
    )


def certification_refusal(identities: dict[str, dict | None], toml: dict) -> str | None:
    want = certified_root(toml)
    got = (identities.get("km-ocr-dots") or {}).get("root")
    if got != want:
        return f"km-ocr-dots engine root {got!r} != [ocr].hybrid_dots_certified_root {want!r} (OI-421 door)"
    return None


# =====================================================================================================================
# the units
# =====================================================================================================================


class InFlight:
    """Counts units in flight; each row records the count it started at, the summary the peak (OI-390)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.now = 0
        self.peak = 0

    def enter(self) -> int:
        with self._lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
            return self.now

    def leave(self) -> None:
        with self._lock:
            self.now -= 1


def _page_fields(row: dict) -> dict:
    return {
        "filename": row.get("filename"),
        "image_path": row.get("image_path"),
        "language": row.get("language"),
        "set": row.get("set"),
        "weakness_classes": row.get("weakness_classes"),
    }


def transcribe_unit(row: dict, ctx: Any, prompt: str, arm: str, flight: InFlight) -> dict:
    from ocr_bakeoff.pilot import transcribe_one

    started_at = flight.enter()
    try:
        out = transcribe_one(row, ctx, prompt, arm=arm)
    finally:
        flight.leave()
    return {**out, **_page_fields(row), "in_flight_at_start": started_at, "arm": arm}


@dataclass
class FigureCtx:
    """The StageContext shape prepare_figures touches: config, llm, derived_dir, heartbeat (None)."""

    config: Any
    llm: Any
    derived_dir: Path
    heartbeat: Any = None


def figure_config(base: Any) -> Any:
    """The loaded config with [ocr].figure_prompt_path pinned to v1 on a DEEP COPY; refuses on a sha move."""
    import copy
    from dataclasses import replace

    toml = copy.deepcopy(base.toml)
    toml.setdefault("ocr", {})["figure_prompt_path"] = FIGURE_PROMPT_V1
    # OI-1336: production's kept OCR text is never an instrument's (it would land in the store's page directories)
    toml["ocr"]["keep_cut_bodies"] = False
    from km.ingest.figure_stage import load_figure_prompt

    got = hashlib.sha256(
        load_figure_prompt(toml).encode("utf-8")
    ).hexdigest()  # the text SENT, as p04 hashed it
    if got != FIGURE_PROMPT_V1_SHA:
        raise SystemExit(f"REFUSE: {FIGURE_PROMPT_V1} sha {got} != pinned {FIGURE_PROMPT_V1_SHA}")
    return replace(base, toml=toml)


def witness_unit(row: dict, cfg: Any, llm: Any, flight: InFlight, scratch: Path) -> dict:
    """OI-485's witness for one page: the production figure stage's transcription of the OI-45 whole-page figure, over a
    throwaway derived dir laid out as production lays it (``<derived>/pages/<sha256>/<NNNN>.png``), the PageText marked
    ``ocr_abstained`` (the counterfactual) with an EMPTY figures list, so ``ocr_page_figure`` itself mints the figure."""
    from km.ingest.figure_stage import prepare_figures
    from km.ingest.figures import FigureExporter, ocr_page_figure
    from km.ingest.pagetext import PageText, read_pagetexts, write_pagetext

    sha = str(row["sha256"])
    pno = int(row["page"])
    pid = str(row["page_id"])
    derived = scratch / pid
    render = derived / "pages" / sha / f"{pno:04d}.png"
    render.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(str(row["image_path"]), render)
    pt = PageText(page=pno, source="ocr", markdown="", ocr_abstained=True)
    harvest = ocr_page_figure(pt, FigureExporter(sha, derived, cfg.toml))
    blocks = "\n\n".join(block for _key, block in harvest.blocks if block)
    base = {
        **_page_fields(row),
        "page_id": pid,
        "sha256": sha,
        "page": pno,
        "tier": row.get("tier"),
    }
    if not harvest.figures:
        return {
            **base,
            "witness": "",
            "witness_class": "no_figure_minted",
            "calls": [],
            "in_flight_at_start": None,
        }
    write_pagetext(
        derived, sha, pt.model_copy(update={"figures": harvest.figures, "markdown": blocks})
    )
    started_at = flight.enter()
    try:
        with llm.begin_page(pid):
            prep = prepare_figures(sha, FigureCtx(config=cfg, llm=llm, derived_dir=derived))
    finally:
        flight.leave()
    calls = llm.take(pid)
    path = harvest.figures[0].path
    stored = {p.page: p for p in read_pagetexts(derived, sha)}[pno].figure_text.get(path)
    refused = {r["path"]: r.get("reason") for r in prep.refused}
    if path in refused:
        cls = f"refused:{refused[path]}"
    elif any(str(s["path"]) == path for s in prep.scaffold_only):
        cls = "scaffold_only"
    elif any(str(s["path"]) == path for s in prep.furniture_only):
        cls = "furniture_only"
    elif stored is not None and stored.parsed and stored.transcription:
        cls = "accepted"
    else:
        cls = "not_accepted"
    witness = stored.transcription if (cls == "accepted" and stored is not None) else ""
    return {
        **base,
        "witness": witness,
        "witness_class": cls,
        "description": (stored.description if stored is not None else None),
        "figure_calls": prep.calls,
        "calls": calls,
        "in_flight_at_start": started_at,
    }


# =====================================================================================================================
# legs
# =====================================================================================================================


def _utc() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def leg_ledger_report(since: float, until: float) -> dict[str, Any]:
    """OI-650 (session 130 lane TOOLS): THIS process's gateway-ledger attempts inside the leg window, per engine
    (``x-km-endpoint``): attempts, non-OK by class, the longest no-OK gap and OUTAGE lines (``eval/tools/ledger_outage``).
    The serve-identity bracket cannot see an engine restarted inside the leg on the same weights; the ledger can.
    REPORT-ONLY: never raises, never a void / STOP / verdict input. The buffer is flushed first (the read sees every
    attempt the leg made); the read is filtered to this pid (the default ledger root is shared with the workers)."""
    import ledger_outage as lo

    from km.common import gateway_ledger

    if not gateway_ledger.enabled():
        return {
            "skipped": "the gateway ledger is OFF in this process",
            "lines": ["LEDGER REPORT-ONLY skipped: the gateway ledger is OFF in this process"],
        }
    gateway_ledger.flush()
    return lo.leg_report(gateway_ledger.ledger_dir(), since=since, until=until, pids=[os.getpid()])


def run_leg(
    leg: str,
    rows: list[dict],
    out: Path,
    *,
    width: int,
    work: Callable[[dict], dict],
    identity_reader: Callable[[str], dict | None],
    header: dict,
    pack: str | None = None,
    trust_label: str = "synthetic (report-only diagnostic, OI-433; never pooled with the OI-11 packs)",
    aliases: tuple[str, ...] = ALIASES,
    load_note: str | None = None,
) -> dict:
    """Identity at start -> fan-out -> identity at end; summary.json; returns the summary (``void`` set on a move).
    ``aliases`` = the engines whose identity brackets the leg (default the module pair; L-608P: km-ocr only).
    Session 130 (OI-650, LANE-RULES 18): the leg end also reads the gateway LEDGER for attempt-level non-OK outcomes and
    no-OK gaps per engine (``leg_ledger_report``) — summary ``ledger_outage`` + ``<out>/ledger-outage.txt``, REPORT-ONLY:
    the identity bracket alone sets ``void``."""
    from model_validator.common import open_raw_log, self_load

    out.mkdir(parents=True, exist_ok=True)
    leg_t0 = time.time()
    start = read_identities(identity_reader, aliases)
    (out / "identity-start.json").write_text(json.dumps(start, indent=1) + "\n", encoding="utf-8")
    log = open_raw_log(
        out,
        probe=f"oi433-{leg}",
        endpoints=list(aliases),
        pack=pack if pack is not None else str(PACK_DIR.relative_to(REPO_ROOT)),
        trust_label=trust_label,
        load_note=load_note
        or f"width {width}: pages fanned out at the dispatcher's per-engine cap. {IN_FLIGHT_NOTE}",
    )
    log.append(
        {"kind": "oi433_header", "leg": leg, "width": width, "n_requested": len(rows), **header}
    )
    t0 = time.monotonic()
    self_load(rows, work, width=width, log=log, unit_id=lambda r: str(r["page_id"]))
    wall = time.monotonic() - t0
    end = read_identities(identity_reader, aliases)
    (out / "identity-end.json").write_text(json.dumps(end, indent=1) + "\n", encoding="utf-8")
    moved, detail = identity_moved(start, end, aliases)
    ledger_outage = leg_ledger_report(leg_t0, time.time())
    (out / "ledger-outage.txt").write_text(
        "\n".join(ledger_outage["lines"]) + "\n", encoding="utf-8"
    )
    units = [r for r in log.rows if r.get("unit_id")]
    errors = [r for r in units if r.get("error")]
    peak = max((int(r.get("in_flight_at_start") or 0) for r in units), default=0)
    summary = {
        "leg": leg,
        "n_requested": len(rows),
        "n_done": len(units) - len(errors),
        "n_errors": len(errors),
        "error_kinds": sorted({str(r.get("error_kind") or "unclassified") for r in errors}),
        "width": width,
        "in_flight_peak": peak,
        "in_flight_note": IN_FLIGHT_NOTE,
        "wall_s": round(wall, 2),
        "ended_utc": _utc(),
        "identity_moved": moved,
        "identity_detail": detail,
        "void": moved,
        "ledger_outage": ledger_outage,  # REPORT-ONLY (OI-650): never read by the void
        **header,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    log.close()
    return summary


def _witness_work(row: dict, *, cfg: Any, llm: Any, flight: InFlight, scratch: Path) -> dict:
    return witness_unit(row, cfg, llm, flight, scratch)


def _transcribe_work(row: dict, *, ctx: Any, prompt: str, arm: str, flight: InFlight) -> dict:
    return transcribe_unit(row, ctx, prompt, arm, flight)


def run_chain(
    run_root: Path,
    *,
    legs: list[str],
    width: int,
    rows: list[dict],
    client_factory: Callable[[Any], Any],
    identity_reader: Callable[[str], dict | None],
    base_config: Any = None,
) -> dict:
    """The legs in the given order; a VOID leg stops the chain. ``client_factory(cfg)`` builds the model client."""
    from ocr_bakeoff.pilot import PilotCtx, arm_config, request_shape
    from ocr_bakeoff.record_llm import RecordingLLM

    from km.common.config import load_config
    from km.ingest.ocr import load_ocr_prompt

    base = base_config or load_config()
    start_ids = read_identities(identity_reader)
    refusal = certification_refusal(start_ids, base.toml)
    if refusal:
        raise SystemExit(f"REFUSE: {refusal}")
    if any(not v or not v.get("root") for v in start_ids.values()):
        raise SystemExit(
            f"REFUSE: serve identity unreadable at chain start: {sorted(k for k, v in start_ids.items() if not v)}"
        )
    # Fable r2 NIT-4: the figure-prompt sha door runs HERE, before the first plane call of any leg (it refuses an edited
    # figure-v1.md before L-HYB / L-INC spend their calls, not when L-KFW is built).
    fig_cfg = figure_config(base)
    run_root.mkdir(parents=True, exist_ok=True)
    chain: dict[str, Any] = {
        "started_utc": _utc(),
        "legs": {},
        "certified_root": certified_root(base.toml),
    }
    plan: list[tuple[str, str]] = []
    for leg in legs:
        plan += (
            [("L-REP-HYB", "hybrid"), ("L-REP-INC", "incumbent")] if leg == "L-REP" else [(leg, "")]
        )
    for name, rep_arm in plan:
        arm = rep_arm or {"L-HYB": "hybrid", "L-INC": "incumbent", "L-KFW": "witness"}[name]
        flight = InFlight()
        if arm == "witness":
            cfg = fig_cfg
            llm = RecordingLLM(client_factory(cfg))
            scratch_ctx = tempfile.TemporaryDirectory(prefix="oi433-kfw-")
            scratch = Path(scratch_ctx.name)

            work: Callable[[dict], dict] = functools.partial(
                _witness_work, cfg=cfg, llm=llm, flight=flight, scratch=scratch
            )

            header = {
                "arm": "witness",
                "figure_prompt_path": FIGURE_PROMPT_V1,
                "figure_prompt_sha256": FIGURE_PROMPT_V1_SHA,
                "counterfactual": "PageText.ocr_abstained = true on every page (km-ocr does not abstain on this pack)",
            }
        else:
            cfg = arm_config(arm, base)
            prompt = load_ocr_prompt(cfg.toml)
            ctx = PilotCtx(config=cfg, llm=RecordingLLM(client_factory(cfg)), heartbeat=None)

            work = functools.partial(
                _transcribe_work, ctx=ctx, prompt=prompt, arm=arm, flight=flight
            )

            header = {"arm": arm, "request_shape": request_shape(cfg.toml, prompt=prompt)}
            scratch_ctx = None
        try:
            summary = run_leg(
                name,
                rows,
                run_root / name,
                width=width,
                work=work,
                identity_reader=identity_reader,
                header={**header, "certified_root": certified_root(base.toml)},
            )
        finally:
            if scratch_ctx is not None:
                scratch_ctx.cleanup()
        chain["legs"][name] = {
            k: summary[k] for k in ("n_done", "n_errors", "in_flight_peak", "void", "wall_s")
        }
        if summary["void"]:
            chain["stopped_at"] = name
            chain["stop_reason"] = (
                f"serve identity moved or unreadable: {summary['identity_detail']}"
            )
            break
    chain["ended_utc"] = _utc()
    (run_root / "chain.json").write_text(json.dumps(chain, indent=1) + "\n", encoding="utf-8")
    return chain


# =====================================================================================================================
# plan RUNAWAY (session 122, Rev 7) section 2 — the CORPUS legs: L-RW (the live rehearsal of R1-R3) and L-314 (the
# OI-314 runaway-rate arm, R-122-42). They read REAL E-final renders under a derived root (read-only), never the
# synthetic pack, and they are run from THIS file even when the L-314 BEFORE arm imports the FORK's src (a `git archive`
# extract first on PYTHONPATH): so — IMPORT RULE (Rev 4 NIT-1, s123-r2 NIT-6) — every src symbol NEW in the runaway
# branch (km.ingest.cut_capture, figure_stage.CUT_ANALYZERS / register_cut_analyzer, the new OCRResult / PageText screen
# fields) is reached ONLY inside the leg body that needs it, by a function-local import or a getattr with a default.
# The raw logs carry NO corpus text (bodies are hashed; the capture lever writes them under <run root>/local-only/).
# =====================================================================================================================

CORPUS_LEGS = ("L-RW", "L-314", "L-608", "L-608P", "L-608V", "L-433")
DEFAULT_DERIVED = Path("/srv/km/derived")
RUNAWAY_INPUTS = REPO_ROOT / "eval" / "tools" / "runaway" / "inputs"
#: L-RW's figure documents (plan section 2: 144 figures, 26 E-final cut calls; 324733ef excluded for cost).
RW_FIGURE_DOCS = ("fdf647c4", "21f9eb55", "be45b2a4", "16104318")
RW_HEALTHY_N = 20
#: The figure-retry stub the L-RW lever-ON run registers in THIS process only. It rehearses the retry PATH; it is never
#: shipped, and the production lever still refuses without a validated analyzer (OI-608, R-123-2).
RW_STUB_NOTE = "driver-only approving stub (L-RW lever-ON rehearsal of the retry path; never shipped; OI-608 owns the analyzer)"
#: Plan OI608WIRE W2 (2f): since OI-608's wiring the figure stage's start check ALSO refuses a lever-ON run unless the
#: registered fn is the production analyzer at a VALIDATED triple (figure_stage.analyzer_door_refusal). The L-RW lever-ON
#: sub-leg rehearses the retry PATH with the stub above, so — in THIS process only, for that sub-leg only, restored in the
#: same finally — the door is substituted by a driver-local pass-through. Same standing as the stub: never production.
RW_DOOR_NOTE = (
    "driver-only door pass-through (L-RW lever-ON sub-leg only; figure_stage.analyzer_door_refusal substituted in this "
    "process and restored after the leg; the production door still refuses an unvalidated analyzer, OI-608 / R-123-2)"
)
FIRST_BUDGET_KEYS = {"km-ocr-dots": "dots", "km-ocr": "kmocr"}


def corpus_preflight(env: dict[str, str] | None = None) -> str | None:
    """The corpus legs' refusals before any client: no dispatcher, or a configured database (nothing here may reach one —
    the DSN guard: an unset KM_DATABASE_URL is what the runline must leave)."""
    env = dict(os.environ if env is None else env)
    if not env.get("KM_DISPATCH_URL"):
        return "KM_DISPATCH_URL is not set: every model request must self-admit through the dispatcher (D-IMPL-217)"
    if env.get("KM_DATABASE_URL"):
        return "KM_DATABASE_URL is set: the corpus legs reach no database (unset it in the runline)"
    return None


def src_identity() -> dict[str, str | None]:
    """Which src tree this process imports, and which km.toml / OCR prompt its config resolves to (the L-314 BEFORE arm
    asserts the fork extract at step 0). ``km.common.config`` and the prompt loaders resolve km.toml and prompts/
    RELATIVE TO THE IMPORTED src's repo root — so a fork extract needs the fork's km.toml and prompts/ beside its src
    (``git archive <fork> src prompts km.toml``), or the config silently loads EMPTY (found by the first-plane-call
    proof of this build: the BEFORE arm read no km.toml and refused only at the prompt read)."""
    import km.ingest.ocr as ocr_mod
    from km.common.config import DEFAULT_TOML

    path = Path(ocr_mod.__file__).resolve()
    toml_path = Path(os.environ.get("KM_TOML") or DEFAULT_TOML).resolve()
    return {
        "km_ingest_ocr": str(path),
        "ocr_py_sha256": _sha(path),
        "km_toml": str(toml_path),
        "km_toml_sha256": _sha(toml_path) if toml_path.is_file() else None,
    }


def page_row(sha: str, page: int, doc_id: str, derived: Path) -> dict:
    return {
        "page_id": f"{sha[:12]}-p{page:04d}",
        "sha256": sha,
        "page": page,
        "doc_id": doc_id,
        "image_path": str(derived / "pages" / sha / f"{page:04d}.png"),
    }


def load_l433_pages(path: Path, derived: Path) -> list[dict]:
    """L-433: ``oi433_l17/prescreen.py``'s list (header ``sha256 \t page [\t ...]``) -> page rows, list order kept."""
    rows = []
    for i, ln in enumerate(Path(path).read_text(encoding="utf-8").splitlines()):
        if not ln.strip() or (i == 0 and ln.startswith("sha256")):
            continue
        sha, page = ln.split("\t")[:2]
        rows.append(page_row(sha, int(page), "", derived))
    return rows


def l433_rendered_refusal(derived: Path, counts: Path | None) -> str | None:
    """L-433 on the RENDERED list (D-225 m3): a derived root holding ``rendered.tsv`` is the rendered list's; the rendered
    capture refuses unless png_tree_sha256 of its pages equals the registered value (``rendered-counts.json``
    ``pages_png_sha256``; a rebuild re-lays one xlsx page, so only the registered files may be captured). None = go."""
    if not (derived / "rendered.tsv").is_file():
        return None
    if counts is None or not counts.is_file():
        return "L-433 on the rendered list needs --rendered-counts <the registered rendered-counts.json>"
    want = json.loads(counts.read_text(encoding="utf-8")).get("pages_png_sha256")
    from oi433_l17.rendered import png_tree_sha256

    got = png_tree_sha256(derived / "pages")
    if not want or got != want:
        return (
            f"L-433 rendered pages' png_tree_sha256 {got[:12]}... is not the registered value "
            f"{str(want)[:12]}... (rebuilt or changed pages are never captured)"
        )
    return None


def write_emission(emissions: Path, row: dict, calls: list[dict], result: Any) -> Path:
    """L-433: one page's FULL call list (bodies included) under ``<run root>/local-only/emissions/`` (text-bearing)."""
    dest = emissions / row["sha256"] / f"{int(row['page']):04d}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    keep = (
        "seq",
        "alias",
        "max_tokens",
        "raw_content",
        "conf",
        "finish_reason",
        "stop_reason",
        "error",
    )
    body = {
        "page_id": row["page_id"],
        "sha256": row["sha256"],
        "page": int(row["page"]),
        "hybrid_route": getattr(result, "hybrid_route", None),
        "calls": [{k: c.get(k) for k in keep} for c in calls],
    }
    dest.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return dest


def load_page_list(path: Path, derived: Path) -> list[dict]:
    """``sha256 \t page \t doc_id`` rows (eval/tools/runaway/oi314_population.py --emit-pages) -> page rows."""
    rows = []
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        if ln.strip():
            sha, page, doc = (ln.split("\t") + ["", ""])[:3]
            rows.append(page_row(sha, int(page), doc, derived))
    return rows


def rw_ocr_pages(derived: Path, n_healthy: int = RW_HEALTHY_N) -> list[dict]:
    """L-RW's OCR set: the OCR_RUNAWAY pages of inputs/ocr_runaway_pages.tsv, then the ``n_healthy`` LONGEST healthy
    km-ocr-produced OCR pages of the store (plan probe p07 arm C's population: source ocr, not runaway, route not dots),
    ties by (sha, page) — deterministic for a given store."""
    runaway = []
    for ln in (RUNAWAY_INPUTS / "ocr_runaway_pages.tsv").read_text(encoding="utf-8").splitlines():
        if ln.strip():
            doc, sha, page = ln.split("\t")[:3]
            runaway.append(page_row(sha, int(page), doc, derived))
    taken = {(r["sha256"], r["page"]) for r in runaway}
    healthy: list[tuple[int, str, int]] = []
    for p in sorted((derived / "pagetext").glob("*/*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("source") != "ocr" or d.get("ocr_runaway") or d.get("hybrid_route") == "dots":
            continue
        key = (p.parent.name, int(d["page"]))
        if key not in taken:
            healthy.append((-len(d.get("markdown") or ""), key[0], key[1]))
    healthy.sort()
    return runaway + [page_row(sha, page, "", derived) for _n, sha, page in healthy[:n_healthy]]


def _strip_call(c: dict) -> dict:
    """A RecordingLLM row without its body: the body's sha256 + length only (corpus text never reaches the raw log)."""
    body = c.get("raw_content")
    out = {k: v for k, v in c.items() if k != "raw_content"}
    out["body_sha256"] = (
        hashlib.sha256(body.encode("utf-8")).hexdigest() if isinstance(body, str) else None
    )
    out["body_chars"] = len(body) if isinstance(body, str) else None
    return out


def construct_pagetext(result: Any, runaway_reason: str | None, page: int, toml: dict) -> Any:
    """The PageText the OCR page loop would build from ``transcribe_page_trusted``'s return (src/km/ingest/ocr.py
    ``ocr_document``: normalize, the [NO_TEXT] sentinel, the near-blank floor, the OI-472 selection rule under its
    lever, then the field copy) — WITHOUT the figure assembly (no exporter here). Lives in the DRIVER so the L-314
    BEFORE arm (the fork's src) can use it; the screen fields are copied only when the imported PageText has them.
    A branch unit test pins it equal to the production page loop's artifact on a fixture."""
    from km.evalx.ocr_normalize import normalize_ocr_markdown
    from km.ingest import ocr as ocr_mod
    from km.ingest.pagetext import PageText

    ocr_cfg = toml.get("ocr", {}) or {}
    floor = int(ocr_cfg.get("near_blank_min_alnum", ocr_mod.NEAR_BLANK_MIN_ALNUM_DEFAULT))
    markdown = normalize_ocr_markdown(result.markdown or "")
    markdown, sentinel = ocr_mod.apply_no_text_sentinel(markdown)
    near_blank, near_blank_text = False, ""
    if markdown and sentinel is None and ocr_mod.alnum_count(markdown) < floor:
        near_blank, near_blank_text, markdown = True, ocr_mod.scrub_near_blank_text(markdown), ""
    conf, route = result.conf, result.hybrid_route
    selected = selected_runaway = None
    if ocr_mod.dots_select_enabled(toml) and result.hybrid_route == "picture_reroute":
        picked = ocr_mod.dots_selection(
            kmocr_abstained=sentinel == "abstained",
            kmocr_near_blank=near_blank,
            kmocr_runaway=runaway_reason is not None,
            kmocr_text=markdown,
            dots_markdown=result.hybrid_dots_markdown,
            near_blank_min_alnum=floor,
        )
        if picked is not None:
            selected, markdown = picked
            selected_runaway, runaway_reason = runaway_reason, None
            sentinel, near_blank, near_blank_text = None, False, ""
            conf, route = result.hybrid_dots_conf, ocr_mod.DOTS_SELECTED_ROUTE
    fields: dict[str, Any] = {
        "page": page,
        "source": "ocr",
        "markdown": markdown,
        "ocr_conf": conf,
        "ocr_abstained": sentinel == "abstained",
        "ocr_sentinel_inline": sentinel == "inline",
        "ocr_near_blank": near_blank,
        "ocr_near_blank_text": near_blank_text,
        "ocr_runaway": runaway_reason is not None,
        "ocr_runaway_reason": runaway_reason or "",
        "ocr_runaway_finish_reason": result.finish_reason if runaway_reason else None,
        "ocr_runaway_stop_reason": result.stop_reason if runaway_reason else None,
        "hybrid_route": route,
        "hybrid_fallback_reason": result.hybrid_fallback_reason,
        "hybrid_dots_finish_reason": result.hybrid_dots_finish_reason,
        "hybrid_dots_stop_reason": result.hybrid_dots_stop_reason,
        "hybrid_dots_markdown": result.hybrid_dots_markdown,
        "hybrid_dots_selected": selected,
        "hybrid_dots_selected_runaway_reason": selected_runaway,
    }
    for name in (
        "hybrid_dots_cut_screen",
        "ocr_escalation_screen",
    ):  # branch-new: absent on the fork's src
        if name in PageText.model_fields:
            fields[name] = getattr(result, name, None)
    return PageText(**fields)


def _attempt_split(calls: list[dict], escalate_budget: int) -> tuple[list[dict], list[dict]]:
    """(attempt-1 calls, F6-retry calls) of one page's call log: the retry starts at the first call made at
    ``[ocr].max_tokens_escalate`` (attempt 1 asks at ``max_tokens`` and, after a dots length cut, at the dots escalate
    budget — never at the F6 escalate budget)."""
    idx = next(
        (i for i, c in enumerate(calls) if c.get("max_tokens") == escalate_budget), len(calls)
    )
    return calls[:idx], calls[idx:]


def ocr_page_checks(
    row: dict, calls: list[dict], out: dict, toml: dict, capture: Path | None
) -> dict[str, bool | None]:
    """L-RW assertions 1-3 for ONE page, from its own records (``None`` = not applicable on this page)."""
    ocr_cfg = toml.get("ocr", {}) or {}
    first_budget = int(ocr_cfg.get("max_tokens", 4096))
    dots_cap = int(ocr_cfg.get("hybrid_dots_max_tokens_escalate", 16384))
    attempt1, retry = _attempt_split(calls, int(ocr_cfg.get("max_tokens_escalate", 8192)))
    # attempt 1's route came from km-ocr (picture_reroute / dots_fallback) exactly when attempt 1 called km-ocr
    kmocr_route = any(c["alias"] == "km-ocr" for c in attempt1) and any(
        c["alias"] == "km-ocr-dots" for c in attempt1
    )
    checks: dict[str, bool | None] = {}
    # 1. zero km-ocr-dots calls inside any F6 retry of a picture_reroute / dots_fallback page
    checks["a1_no_dots_in_kmocr_retry"] = (
        (not any(c["alias"] == "km-ocr-dots" for c in retry)) if kmocr_route and retry else None
    )
    # 2. no dots call above the dots cap; no dots call after a dots call at the cap; at most one dots call in a retry
    dots = [c for c in calls if c["alias"] == "km-ocr-dots"]
    after_cap = any(
        c["alias"] == "km-ocr-dots"
        and prev["alias"] == "km-ocr-dots"
        and prev.get("max_tokens") == dots_cap
        for prev, c in zip(calls, calls[1:], strict=False)
    )
    checks["a2_dots_never_nest"] = (
        all(int(c.get("max_tokens") or 0) <= dots_cap for c in dots)
        and not after_cap
        and sum(1 for c in retry if c["alias"] == "km-ocr-dots") <= 1
    )
    # 3. every first-call cut has a capture file; screen verdicts map to their carriers; a verdict-less cut escalated
    if capture is not None:
        firsts = [
            c
            for c in calls
            if c.get("max_tokens") == first_budget
            and c.get("finish_reason") == "length"
            and c["alias"] in FIRST_BUDGET_KEYS
        ]
        names = {
            f"{row['sha256']}-p{row['page']:04d}-{FIRST_BUDGET_KEYS[c['alias']]}-{first_budget}.json"
            for c in firsts
        }
        checks["a3_capture_files"] = all((capture / n).is_file() for n in names) if names else None
        verdicts = []
        for n in names:
            if (capture / n).is_file():
                verdicts.append(json.loads((capture / n).read_text(encoding="utf-8")))
        esc_ok = True
        for v in verdicts:
            if v.get("screen") is None and v.get("decision") == "escalate":
                alias = "km-ocr-dots" if v["call"] == "dots" else "km-ocr"
                esc_ok &= any(
                    c["alias"] == alias and int(c.get("max_tokens") or 0) > first_budget
                    for c in calls
                )
        checks["a3_verdictless_cut_escalated"] = esc_ok if verdicts else None
    if out.get("hybrid_dots_cut_screen") is not None:
        checks["a3_dots_screen_maps_to_degenerate"] = (
            out.get("hybrid_fallback_reason") == "dots_layout_degenerate"
        )
    if out.get("ocr_escalation_screen") is not None:
        checks["a3_kmocr_screen_maps_to_region"] = (out.get("runaway_detail") or {}).get(
            "escalation_screen"
        ) == out["ocr_escalation_screen"]
    return checks


def corpus_ocr_unit(
    row: dict,
    ctx: Any,
    prompt: str,
    flight: InFlight,
    capture: Path | None,
    assert_rw: bool,
    emissions: Path | None = None,
) -> dict:
    """One corpus page through the PRODUCTION ``transcribe_page_trusted`` + the driver-constructed PageText; returns the
    page's verdicts, its stripped call log, and (L-RW) its assertion results. No text."""
    from km.ingest import ocr as ocr_mod

    started_at = flight.enter()
    try:
        with ctx.llm.begin_page(row["page_id"]):
            try:
                result, reason = ocr_mod.transcribe_page_trusted(
                    Path(row["image_path"]), ctx, prompt
                )
                error = None
            except Exception as exc:  # noqa: BLE001 - an error ROW beats a dead leg
                result, reason, error = None, None, f"{type(exc).__name__}"
        calls = ctx.llm.take(row["page_id"])
    finally:
        flight.leave()
    out: dict[str, Any] = {
        "page_id": row["page_id"],
        "sha256": row["sha256"],
        "page": row["page"],
        "doc_id": row.get("doc_id"),
        "in_flight_at_start": started_at,
        "error_kind": error,
        "calls": [_strip_call(c) for c in calls],
        "n_calls": len(calls),
    }
    if emissions is not None:
        write_emission(emissions, row, calls, result)
        md = getattr(result, "markdown", None)
        out["result_markdown_sha256"] = (
            hashlib.sha256(md.encode("utf-8")).hexdigest() if isinstance(md, str) else None
        )
    if result is not None:
        pt = construct_pagetext(result, reason, int(row["page"]), ctx.config.toml)
        out.update(
            {
                "runaway_reason": reason,
                "ocr_runaway": pt.ocr_runaway,
                "runaway_detail": (ocr_mod._runaway_outcome(pt).detail if pt.ocr_runaway else None),
                "hybrid_route": pt.hybrid_route,
                "hybrid_fallback_reason": pt.hybrid_fallback_reason,
                "hybrid_dots_cut_screen": getattr(result, "hybrid_dots_cut_screen", None),
                "ocr_escalation_screen": getattr(result, "ocr_escalation_screen", None),
                "ocr_near_blank": pt.ocr_near_blank,
                "ocr_abstained": pt.ocr_abstained,
                "markdown_sha256": hashlib.sha256(pt.markdown.encode("utf-8")).hexdigest(),
                "markdown_chars": len(pt.markdown),
            }
        )
        if assert_rw:
            out["checks"] = ocr_page_checks(row, calls, out, ctx.config.toml, capture)
    return out


def rw_figure_docs(derived: Path, prefixes: tuple[str, ...] = RW_FIGURE_DOCS) -> list[dict]:
    """The L-RW figure documents, sha by doc-id prefix from inputs/fig_cut_shas.tsv."""
    rows = []
    for ln in (RUNAWAY_INPUTS / "fig_cut_shas.tsv").read_text(encoding="utf-8").splitlines():
        doc, sha = ln.split("\t")[:2]
        if doc[:8] in prefixes:
            rows.append(
                {
                    "page_id": f"{sha[:12]}-doc",
                    "sha256": sha,
                    "doc_id": doc,
                    "derived": str(derived),
                }
            )
    return sorted(rows, key=lambda r: prefixes.index(r["doc_id"][:8]))


def corpus_figure_unit(
    row: dict, cfg: Any, llm: Any, flight: InFlight, scratch: Path, lever_on: bool, figure_max: int
) -> dict:
    """One document's figures through the PRODUCTION ``prepare_figures`` over a THROWAWAY derived dir: its PageTexts and
    figure images are COPIED from the read-only store and the stage is run with ``force=True`` (decision recorded: the
    E-final artifacts carry accepted figure text, which the idempotence skip would otherwise never re-ask).
    ``figure_max`` > 0 keeps only the document's first N figures (the first-plane-call proof; recorded in the header).
    Assertion 4 is read off the returned FigurePrep and the written ``figure_calls`` records. No text returned."""
    from km.ingest.figure_stage import prepare_figures
    from km.ingest.pagetext import read_pagetexts, write_pagetext

    sha, src = row["sha256"], Path(row["derived"])
    derived = scratch / row["page_id"] / ("on" if lever_on else "off")
    asked = 0
    for pt in read_pagetexts(src, sha):
        if not pt.figures:
            continue
        figs = pt.figures[: max(0, figure_max - asked)] if figure_max else pt.figures
        if not figs:
            continue
        for fig in figs:
            dst = derived / fig.path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / fig.path, dst)
        asked += len(figs)
        write_pagetext(derived, sha, pt.model_copy(update={"figures": figs}))
    started_at = flight.enter()
    try:
        with llm.begin_page(row["page_id"]):
            prep = prepare_figures(
                sha, FigureCtx(config=cfg, llm=llm, derived_dir=derived), force=True
            )
    finally:
        flight.leave()
    # prepare_figures fans its figures out on its OWN threads, where the recorder's thread-local page is unset: those
    # rows land under UNBOUND_PAGE — one document runs at a time (the figure sub-legs run at width 1), so they are its.
    from ocr_bakeoff.record_llm import UNBOUND_PAGE

    calls = llm.take(row["page_id"]) + llm.take(UNBOUND_PAGE)
    records: list[dict] = []
    for pt in read_pagetexts(derived, sha):
        for rec in (getattr(pt, "figure_calls", None) or {}).values():
            records.append(rec.model_dump(mode="json"))
    cut_first = [r for r in records if (r.get("first") or {}).get("finish_reason") == "length"]
    undispositioned = [
        r
        for r in records
        if (
            (r.get("first") or {}).get("finish_reason") == "length"
            or (r.get("retry") or {}).get("finish_reason") == "length"
        )
        and r.get("decision") == "accepted"
        and r.get("cut_at") is None
        and (r.get("retry") or {}).get("finish_reason") != "stop"
    ]
    expected_extra = sum(
        1
        for r in cut_first
        if r.get("screen") is None and (r.get("analyzer") or {}).get("verdict") == "approve"
    )
    checks = {
        "a4_every_cut_dispositioned": not undispositioned,
        "a4_calls_match_lever": (prep.calls == asked + expected_extra)
        if lever_on
        else (prep.calls == asked),
        "a4_no_flagged_cut_retried": not any(r.get("screen") and r.get("retry") for r in cut_first),
    }
    return {
        "page_id": row["page_id"],
        "sha256": sha,
        "doc_id": row["doc_id"],
        "lever_on": lever_on,
        "in_flight_at_start": started_at,
        "figures_asked": asked,
        "figure_calls": prep.calls,
        "accepted": prep.accepted,
        "refused": len(prep.refused),
        "refused_by_reason": dict(collections.Counter(r["reason"] for r in prep.refused)),
        "cut_kept": getattr(prep, "cut_kept", None),
        "cut_retry": getattr(prep, "cut_retry", None),
        "records": records,
        "calls": [_strip_call(c) for c in calls],
        "checks": checks,
    }


def _leg_checks(out: Path) -> dict[str, Any]:
    """Fold every unit's ``checks`` into one assertions record: a check FAILS when any unit read False."""
    rows = [
        json.loads(x)
        for x in (out / "raw.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    units = [r for r in rows if r.get("unit_id")]
    agg: dict[str, dict[str, int]] = {}
    for r in units:
        for k, v in (r.get("checks") or {}).items():
            cell = agg.setdefault(k, {"pass": 0, "fail": 0, "n/a": 0})
            cell["pass" if v is True else "fail" if v is False else "n/a"] += 1
    errors = sum(1 for r in units if r.get("error") or r.get("error_kind"))
    return {
        "checks": agg,
        "unit_errors": errors,
        "ok": all(c["fail"] == 0 for c in agg.values()) and errors == 0,
    }


def run_corpus_chain(
    run_root: Path,
    *,
    leg: str,
    width: int,
    ocr_rows: list[dict],
    figure_rows: list[dict],
    client_factory: Callable[[Any], Any],
    identity_reader: Callable[[str], dict | None],
    base_config: Any = None,
    figure_max: int = 0,
    expect_identity: dict[str, dict | None] | None = None,
    l608_rows: dict[str, list[dict]] | None = None,
    l608_rate_tok_s: float | None = None,
    l608_tag_check: Callable[[], str | None] | None = None,
    l608_sleep: Callable[[float], None] = time.sleep,
    l608_limit: int = 0,
    l608_rerun_of: Sequence[Path] = (),
) -> dict:
    """L-RW or L-314. Step 0: both serve identities readable (full compared set), the certified dots root, the src tree
    recorded; then the sub-legs, each bracketed by the identity read; a moved / unreadable identity VOIDS and STOPS.
    ``expect_identity`` (the L-314 AFTER arm): the BEFORE arm's END identity — a start identity that differs voids the
    pair. L-RW asserts 1-5 into ``assertions.json`` (``ok`` False on any miss); L-314 asserts only the identity."""
    import copy
    from dataclasses import replace

    from ocr_bakeoff.pilot import PilotCtx, arm_config, request_shape
    from ocr_bakeoff.record_llm import RecordingLLM

    from km.common.config import load_config
    from km.ingest.ocr import load_ocr_prompt

    base = base_config or load_config()
    run_root.mkdir(parents=True, exist_ok=True)
    start_ids = read_identities(identity_reader)
    (run_root / "identity-step0.json").write_text(
        json.dumps(start_ids, indent=1) + "\n", encoding="utf-8"
    )
    unread = sorted(
        k for k, v in start_ids.items() if not v or not v.get("root") or v.get("unread_fields")
    )
    if unread:
        raise SystemExit(f"REFUSE: step 0 — serve identity unreadable for {unread}")
    refusal = certification_refusal(start_ids, base.toml)
    if refusal:
        raise SystemExit(f"REFUSE: {refusal}")
    if expect_identity is not None:
        moved, detail = identity_moved(expect_identity, start_ids)
        if moved:
            raise SystemExit(
                f"REFUSE: the AFTER arm's start identity != the BEFORE arm's end identity: {detail}"
            )
    src = src_identity()
    local_only = run_root / "local-only"
    chain: dict[str, Any] = {
        "leg": leg,
        "started_utc": _utc(),
        "src": src,
        "legs": {},
        "certified_root": certified_root(base.toml),
    }
    plan: list[tuple[str, str]] = [(f"{leg}-OCR", "ocr")]
    if leg == "L-RW":
        plan += [("L-RW-FIG-OFF", "fig-off"), ("L-RW-FIG-ON", "fig-on")]
    l608_doors: dict[str, Any] = {}
    if leg == "L-608":
        # plan OI608WIRE 3c: every door BEFORE the first plane call of any pass (a refusal spends nothing)
        l608_doors = l608_preflight(base, tag_check=l608_tag_check)
        from oi608 import heldout_common as hc

        refusal = hc.rerun_refusal(run_root, l608_rerun_of)
        if refusal:
            raise SystemExit(f"REFUSE: {refusal}")
        chain["l608_doors"] = l608_doors
        # session-125 r1 review MAJOR-1: the limit is RECORDED (a limited root is never scorable) and MINOR-2: the voided
        # roots this one re-runs. Written BEFORE the first call, so a root that dies mid-leg still reads as VOID.
        chain["limit"] = int(l608_limit)
        chain["rerun_of"] = [
            {"root": str(Path(r).resolve()), "chain_sha256": _sha(Path(r) / "chain.json")}
            for r in l608_rerun_of
        ]
        (run_root / "chain.json").write_text(json.dumps(chain, indent=1) + "\n", encoding="utf-8")
        plan += [(name, f"l608:{role}") for name, _stratum, _budget, role in _l608_passes()]
    for name, kind in plan:
        flight = InFlight()
        tap: L608Tap | None = None
        if kind == "ocr":
            if not ocr_rows:
                continue
            cfg = arm_config("hybrid", base)
            capture = None
            emissions = None
            lever_note: dict[str, Any] = {}
            if leg == "L-433":
                # EVAL.28: the capture never inherits the lever it measures — forced OFF on a deep copy, base recorded
                toml = copy.deepcopy(cfg.toml)
                lever_note = {
                    "dots_structured_tables_base": (base.toml.get("ocr") or {}).get(
                        "dots_structured_tables"
                    ),
                    "dots_structured_tables_capture": False,
                }
                toml.setdefault("ocr", {})["dots_structured_tables"] = False
                cfg = replace(cfg, toml=toml)
                emissions = local_only / "emissions"
            if leg == "L-RW":
                capture = local_only / "cut-bodies" / name
                toml = copy.deepcopy(cfg.toml)
                toml.setdefault("ocr", {})["capture_cut_bodies_dir"] = str(capture)
                cfg = replace(cfg, toml=toml)
            prompt = load_ocr_prompt(cfg.toml)
            ctx = PilotCtx(config=cfg, llm=RecordingLLM(client_factory(cfg)), heartbeat=None)
            work: Callable[[dict], dict] = functools.partial(
                corpus_ocr_unit,
                ctx=ctx,
                prompt=prompt,
                flight=flight,
                capture=capture,
                assert_rw=leg == "L-RW",
                emissions=emissions,
            )
            rows = ocr_rows
            leg_width = width
            header = {
                "arm": "hybrid",
                "request_shape": request_shape(cfg.toml, prompt=prompt),
                "src": src,
                **lever_note,
            }
            scratch_ctx = None
            snap = None
            door_prev = None
        elif kind.startswith("l608:"):
            role = kind.split(":", 1)[1]
            rows = (l608_rows or {}).get(role) or []
            if not rows:
                continue
            budget = {r: b for _n, _s, b, r in _l608_passes()}[role]
            scratch_ctx = tempfile.TemporaryDirectory(prefix="oi433-l608-")
            snap = None
            door_prev = None
            tap = L608Tap(client_factory(base))
            work = functools.partial(
                l608_figure_unit,
                base=base,
                tap=tap,
                flight=flight,
                scratch=Path(scratch_ctx.name),
                local_only=local_only,
                pass_name=name,
                budget=budget,
                sleep=l608_sleep,
            )
            leg_width = (
                width  # documents concurrently; every figure request self-admits at the dispatcher
            )
            header = {
                "arm": f"l608-{role}",
                **l608_pass_header(base.toml, budget, l608_rate_tok_s),
                **l608_doors,
                "lever": "figure_cut_retry false (deep copy); capture per pass / document under local-only/cut-bodies/",
                "construction": L608_CONSTRUCTION_NOTE,
                "in_flight_calls_note": L608_TAP_NOTE,
                "src": src,
            }
        else:
            if not figure_rows:
                continue
            lever_on = kind == "fig-on"
            toml = copy.deepcopy(base.toml)
            toml.setdefault("ocr", {})["figure_cut_retry"] = lever_on
            toml["ocr"]["figure_cut_withhold"] = (
                False  # lane W5 (R-123-3): L-RW measures the retry, never the withhold
            )
            toml["ocr"]["capture_cut_bodies_dir"] = str(local_only / "cut-bodies" / name)
            toml["ocr"]["keep_cut_bodies"] = False  # OI-1336: the run's own directory only
            cfg = replace(base, toml=toml)
            llm = RecordingLLM(client_factory(cfg))
            scratch_ctx = tempfile.TemporaryDirectory(prefix="oi433-rw-fig-")
            snap = None
            door_prev = None
            if lever_on:
                from km.ingest import (
                    figure_stage,
                )  # branch-new symbols: CUT_ANALYZERS (IMPORT RULE)

                snap = figure_stage.CUT_ANALYZERS.snapshot()
                figure_stage.CUT_ANALYZERS.clear()
                figure_stage.CUT_ANALYZERS.register(_rw_stub_analyzer)
                door_prev = _install_rw_door(figure_stage)
            work = functools.partial(
                corpus_figure_unit,
                cfg=cfg,
                llm=llm,
                flight=flight,
                scratch=Path(scratch_ctx.name),
                lever_on=lever_on,
                figure_max=figure_max,
            )
            rows = figure_rows
            leg_width = 1  # one DOCUMENT at a time; its figures fan out inside prepare_figures (CAPTION_FANOUT_K)
            header = {
                "arm": f"figure-{'on' if lever_on else 'off'}",
                "figure_prompt_path": (toml.get("ocr") or {}).get("figure_prompt_path"),
                "figure_max": figure_max,
                "force": True,
                "stub": RW_STUB_NOTE if lever_on else None,
                "door": RW_DOOR_NOTE if lever_on else None,
                "src": src,
            }
        try:
            summary = run_leg(
                name,
                rows,
                run_root / name,
                width=leg_width,
                work=work,
                identity_reader=identity_reader,
                header={**header, "certified_root": certified_root(base.toml)},
                pack=f"real corpus ({leg}; plan RUNAWAY section 2)",
                trust_label="real corpus, report-only rehearsal / arm (no gold; plan RUNAWAY Rev 7)",
            )
        finally:
            if scratch_ctx is not None:
                scratch_ctx.cleanup()
            if snap is not None or kind == "fig-on":
                from km.ingest import figure_stage

                figure_stage.CUT_ANALYZERS.restore(snap)
                _restore_rw_door(figure_stage, door_prev)
        assertions = _leg_checks(run_root / name)
        if kind.startswith("l608:"):
            role = kind.split(":", 1)[1]
            listed = l608_pass_listed_check(
                run_root / name,
                (l608_rows or {}).get(role) or [],
                allow_content_refused=bool(l608_rerun_of),
            )
            assertions["a608_pass_listed"] = listed
            assertions["ok"] = assertions["ok"] and listed["ok"]
            summary["in_flight_calls_peak"] = tap.peak if tap is not None else None
        assertions["identity_unchanged"] = not summary["void"]
        assertions["ok"] = assertions["ok"] and not summary["void"]
        (run_root / name / "assertions.json").write_text(
            json.dumps(assertions, indent=1) + "\n", encoding="utf-8"
        )
        chain["legs"][name] = {
            **{k: summary[k] for k in ("n_done", "n_errors", "in_flight_peak", "void", "wall_s")},
            "assertions_ok": assertions["ok"],
        }
        if kind.startswith("l608:"):
            chain["legs"][name]["in_flight_calls_peak"] = tap.peak if tap is not None else None
            chain["legs"][name]["listed_per_document"] = assertions["a608_pass_listed"][
                "per_document"
            ]
        if summary["void"]:
            chain["stopped_at"] = name
            chain["stop_reason"] = (
                f"serve identity moved or unreadable: {summary['identity_detail']}"
            )
            break
    chain["ended_utc"] = _utc()
    (run_root / "chain.json").write_text(json.dumps(chain, indent=1) + "\n", encoding="utf-8")
    return chain


def _rw_stub_analyzer(text: str, kind: str, finish_reason: str | None) -> dict[str, str]:
    """The L-RW lever-ON stub: APPROVES every cut (rehearses the retry path only)."""
    return {"verdict": "approve", "stub": "driver-only"}


def _rw_door_pass_through(fn: object) -> None:
    """The L-RW lever-ON door substitute (RW_DOOR_NOTE): lets the stub reach the retry path in this process only."""
    return None


def _install_rw_door(figure_stage: Any) -> Any:
    """Substitute the figure stage's door for the L-RW lever-ON sub-leg; returns what was there (``None`` on a src
    without the door — IMPORT RULE: the symbol is reached by getattr, never imported at module top)."""
    prev = getattr(figure_stage, "analyzer_door_refusal", None)
    if prev is not None:
        figure_stage.analyzer_door_refusal = _rw_door_pass_through
    return prev


def _restore_rw_door(figure_stage: Any, prev: Any) -> None:
    if prev is not None:
        figure_stage.analyzer_door_refusal = prev


# =====================================================================================================================
# plan OI608WIRE W3 (section 3c) — leg L-608: the OI-608 (d)'s FRESH held-out harvest. Everything src-side is reached by
# a function-local import (the IMPORT RULE above); the shared selection rules live in eval/tools/oi608/heldout_common.py.
# =====================================================================================================================

L608_PACK = REPO_ROOT / "eval" / "packs" / "oi608" / "heldout-figures-v1.json"
#: The km-ocr full-load decode rate the timeout header reads when the rehearsal's own reading is not passed: E-final
#: km-ocr full>=0.75 p10 (eval/reports/session-122/plans/timeout/probes/fullload_rates.out, on record — plan 3c).
L608_RATE_DEFAULT = 7.0
#: A document whose prepare_figures RAISED (transport / admission / timeout — never a content refusal) is re-asked on a
#: FRESH copy under the SAME budget (R-122-21/22/29: a timeout is never a figure fault and a budget is never shrunk);
#: only the final attempt's calls are its answers. Still failing -> a unit error -> the leg-end assertion VOIDS the leg.
L608_ATTEMPTS = 3
L608_BACKOFF_S = (60.0, 300.0)
L608_CONSTRUCTION_NOTE = (
    "listed-only: per document, pass and attempt a FRESH derived dir whose PageText for every page carries ONLY that "
    "page's listed Figure rows and figure_text {} (markdown = apply_figure_text(md, {}): E-final's fences stripped); "
    "only listed crops copied; prepare_figures(force=True)"
)
L608_TAP_NOTE = (
    "in_flight_calls_at_start / in_flight_calls_peak = figure REQUESTS in flight DRIVER-side (this driver's L608Tap, "
    "counted from the call into the client — it includes time waiting in the dispatcher's /acquire); admission = the "
    "wrapped client's /acquire ticket per request"
)


def _l608_passes() -> tuple[tuple[str, str, int, str], ...]:
    from oi608.heldout_common import PASSES

    return PASSES


class L608Tap:
    """A transparent client wrapper recording EVERY ``ocr_page`` call WITH its image path (RecordingLLM's rows carry no
    path, and the leg-end assertion is over paths) and the request-level in-flight count. Thread-safe: rows are keyed by
    nothing thread-local — each unit filters by its own derived dir, so documents may run concurrently."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self._rows: list[dict] = []
        self.now = 0
        self.peak = 0

    def __getattr__(self, name: str) -> Any:
        try:
            inner = object.__getattribute__(self, "_inner")
        except AttributeError:  # pragma: no cover - construction-order guard
            raise AttributeError(name) from None
        return getattr(inner, name)

    def ocr_page(
        self, image_path: Path, *, prompt: str, model: str = "km-ocr", **kwargs: Any
    ) -> Any:
        with self._lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
            at_start = self.now
        result, error = None, None
        try:
            result = self._inner.ocr_page(image_path, prompt=prompt, model=model, **kwargs)
            return result
        except (
            Exception
        ) as exc:  # recorded by CLASS (a message can quote model text), then re-raised unchanged
            error = type(exc).__name__
            raise
        finally:
            row = {
                "image": str(image_path),
                "alias": model,
                "max_tokens": kwargs.get("max_tokens"),
                "in_flight_calls_at_start": at_start,
                "raw_content": getattr(result, "markdown", None),
                "finish_reason": getattr(result, "finish_reason", None),
                "stop_reason": getattr(result, "stop_reason", None),
                "error": error,
            }
            with self._lock:
                self.now -= 1
                self._rows.append(row)

    def take(self, under: Path) -> list[dict]:
        """The rows whose image lies under ``under``, removed from the tap (call order)."""
        prefix = str(under).rstrip("/") + "/"
        with self._lock:
            mine = [r for r in self._rows if r["image"].startswith(prefix)]
            self._rows = [r for r in self._rows if not r["image"].startswith(prefix)]
        return mine


def l608_rows(pack: dict, derived: Path) -> dict[str, list[dict]]:
    """role -> the documents of that pass, each with its LISTED crop paths (the frozen pack's strata, plan 3b/3c)."""
    out: dict[str, list[dict]] = {}
    for _name, stratum, _budget, role in _l608_passes():
        by_doc: dict[tuple[str, str], list[str]] = {}
        for f in pack["figures"]:
            if stratum in f["strata"]:
                by_doc.setdefault((f["doc_id"], f["doc_sha256"]), []).append(f["path"])
        out[role] = [
            {
                "page_id": f"{sha[:12]}-{role}",
                "sha256": sha,
                "doc_id": doc,
                "derived": str(derived),
                "listed": sorted(paths),
            }
            for (doc, sha), paths in sorted(by_doc.items(), key=lambda kv: kv[0][1])
        ]
    return out


def l608_construct(src: Path, dst: Path, sha: str, listed: set[str]) -> list[str]:
    """The LISTED-ONLY copy (plan 3c, r2 MAJOR-1 + r3 NIT-2): every page of the document, each PageText carrying only
    its listed Figure rows, ``figure_text`` {} and NO figure_calls, the markdown with every figure-text fence stripped
    back to its bare token line (``apply_figure_text(md, {})``); only the listed crops are copied. Returns the paths
    copied (== the figures prepare_figures will ask)."""
    from km.ingest.figure_stage import apply_figure_text
    from km.ingest.pagetext import read_pagetexts, write_pagetext

    asked: list[str] = []
    for pt in read_pagetexts(src, sha):
        figs = [f for f in pt.figures if f.path in listed]
        for f in figs:
            target = dst / f.path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / f.path, target)
            asked.append(f.path)
        update: dict[str, Any] = {
            "figures": figs,
            "figure_text": {},
            "markdown": apply_figure_text(pt.markdown, {}),
        }
        if "figure_calls" in type(pt).model_fields:
            update["figure_calls"] = None
        write_pagetext(dst, sha, pt.model_copy(update=update))
    return asked


def l608_pass_config(base: Any, budget: int, capture: Path) -> Any:
    """The pass's config on a DEEP COPY: figure_max_tokens = the pass budget, the retry lever OFF, the capture lever
    pointed at ``capture``; the production figure prompt and everything else unchanged (the shipped retry budget key is
    left as it is — W2's F22 change keeps a lever-OFF 4,096 pass runnable)."""
    import copy
    from dataclasses import replace

    toml = copy.deepcopy(base.toml)
    ocr = toml.setdefault("ocr", {})
    ocr["figure_max_tokens"] = int(budget)
    ocr["figure_cut_retry"] = False
    ocr["figure_cut_withhold"] = (
        False  # lane W5 (R-123-3): pinned, never inherited from the shipped km.toml
    )
    ocr["capture_cut_bodies_dir"] = str(capture)
    ocr["keep_cut_bodies"] = False  # OI-1336: the run's own directory only
    return replace(base, toml=toml)


def l608_preflight(
    base: Any, *, tag_check: Callable[[], str | None] | None = None
) -> dict[str, Any]:
    """Plan 3c's L-608 doors, BEFORE any plane call; SystemExit("REFUSE: ...") on the first that fails. Returns the
    pinned identities for the header."""
    from oi608 import heldout_common as hc

    from km.ingest import figure_stage, response_analyzer

    pins = hc.read_pins()
    got_prompt = hashlib.sha256(
        figure_stage.load_figure_prompt(base.toml).encode("utf-8")
    ).hexdigest()
    if got_prompt != pins["figure_prompt_sha256"]:
        raise SystemExit(
            f"REFUSE: figure prompt sha {got_prompt} != the PREREG's {pins['figure_prompt_sha256']}"
        )
    refusal = hc.triple_refusal(pins)
    if refusal:
        raise SystemExit(f"REFUSE: {refusal}")
    pack_sha = _sha(L608_PACK)
    if pack_sha != pins["pack_sha256"]:
        raise SystemExit(f"REFUSE: pack sha {pack_sha} != the PREREG's {pins['pack_sha256']}")
    refusal = (tag_check or hc.prereg_tag_refusal)()
    if refusal:
        raise SystemExit(
            f"REFUSE: {refusal} — L-608's answers are FRESH only when generated after the tag (plan 3a)"
        )
    if figure_stage.CUT_ANALYZERS.get() is not response_analyzer.figure_cut_verdict:
        raise SystemExit(
            "REFUSE: the production analyzer is not the registered seam fn (shadow verdicts would be absent)"
        )
    for _name, _stratum, budget, _role in _l608_passes():
        try:  # the start check every pass will run (the 4,096 pass needs W2's F22 change)
            figure_stage.figure_cut_retry_config(
                l608_pass_config(base, budget, Path("/nonexistent")).toml
            )
        except (ValueError, RuntimeError) as exc:
            raise SystemExit(
                f"REFUSE: the figure stage's start check refuses the {budget} pass: {exc}"
            ) from None
    return {
        "figure_prompt_path": (base.toml.get("ocr") or {}).get("figure_prompt_path"),
        "figure_prompt_sha256": got_prompt,
        "analyzer_triple": hc.loaded_triple(),
        "pack_sha256": pack_sha,
        "prereg_tag": hc.PREREG_TAG,
    }


def l608_pass_header(toml: dict, budget: int, rate: float | None) -> dict[str, Any]:
    """Plan 3c BUDGET / RATE CHECK (r3 NIT-5), REPORT-ONLY — never a refusal; a timeout is a configuration alert or an
    engine fault, never a figure fault (R-122-21/22/29). Session-125 r1 review NIT-8: with ``[llm.deadline] enabled``
    the client DERIVES each dispatched attempt's read timeout from the grant's full-load rate (km.common.llm
    ``_limits``), falling back to the FIXED [ocr].llm_read_timeout_s only when cold / no rate — so the header prints the
    lever state, names the fixed value as the FALLBACK, and points at the ledger rows' ``deadline_kind`` for the timeout
    each attempt actually ran on."""
    r = float(rate if rate is not None else L608_RATE_DEFAULT)
    limit = (toml.get("ocr") or {}).get("llm_read_timeout_s")
    deadline = ((toml.get("llm") or {}).get("deadline") or {}).get("enabled")
    expected = budget / r if r > 0 else None
    return {
        "budget": budget,
        "rate_tok_s": r,
        "rate_source": "passed"
        if rate is not None
        else "E-final km-ocr full>=0.75 p10 (on record)",
        "expected_full_budget_s": round(expected, 1) if expected is not None else None,
        "llm_deadline_enabled": deadline is True,
        "read_timeout_source": (
            "DERIVED per dispatched attempt from the grant rate ([llm.deadline] enabled); the fixed value below is the "
            "cold / no-rate fallback; the gateway ledger rows carry deadline_kind"
            if deadline is True
            else "FIXED [ocr].llm_read_timeout_s ([llm.deadline] not enabled)"
        ),
        "fixed_read_timeout_s": limit,
        "fixed_headroom": round(float(limit) / expected, 2)
        if expected and isinstance(limit, int | float)
        else None,
    }


def l608_figure_unit(
    row: dict,
    *,
    base: Any,
    tap: L608Tap,
    flight: InFlight,
    scratch: Path,
    local_only: Path,
    pass_name: str,
    budget: int,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """ONE document's LISTED figures through the PRODUCTION prepare_figures at the pass budget, lever OFF. Writes every
    answer's normalized raw body + rater text under ``local_only/bodies/<pass>/`` (text) and returns hashes, the
    recorded per-figure disposition and the checks (no text)."""
    from oi608 import heldout_common as hc

    from km.evalx.ocr_normalize import normalize_ocr_markdown
    from km.ingest.figure_stage import prepare_figures
    from km.ingest.pagetext import read_pagetexts

    sha, src = row["sha256"], Path(row["derived"])
    listed = set(row["listed"])
    attempt_errors: list[str] = []
    reasked = 0
    started_at = flight.enter()
    try:
        attempt = 1
        while True:
            tag = f"{sha[:12]}-a{attempt}"
            derived = scratch / pass_name / tag
            capture = local_only / "cut-bodies" / pass_name / tag
            copied = l608_construct(src, derived, sha, listed)
            cfg = l608_pass_config(base, budget, capture)
            try:
                prep = prepare_figures(
                    sha, FigureCtx(config=cfg, llm=tap, derived_dir=derived), force=True
                )
                break
            except Exception as exc:  # noqa: BLE001 - transport / admission / timeout: re-asked, never a figure fault
                attempt_errors.append(type(exc).__name__)
                reasked += len(tap.take(derived))
                if attempt >= L608_ATTEMPTS:
                    raise
                sleep(L608_BACKOFF_S[min(attempt - 1, len(L608_BACKOFF_S) - 1)])
                attempt += 1
    finally:
        flight.leave()
    calls = tap.take(derived)
    records = {
        path: rec.model_dump(mode="json")
        for pt in read_pagetexts(derived, sha)
        for path, rec in ((getattr(pt, "figure_calls", None) or {}).items())
    }
    asked = collections.Counter(str(Path(c["image"]).relative_to(derived)) for c in calls)
    answers: list[dict] = []
    bodies = local_only / "bodies" / pass_name
    bodies.mkdir(parents=True, exist_ok=True)
    capture_parity = True
    for path in sorted(listed):
        mine = [c for c in calls if str(Path(c["image"]).relative_to(derived)) == path]
        rec = records.get(path)
        a: dict[str, Any] = {"path": path, "pass": pass_name, "budget": budget, "record": rec}
        if len(mine) == 1 and mine[0].get("raw_content") is not None:
            c = mine[0]
            raw = normalize_ocr_markdown(c["raw_content"] or "")
            text, parsed = hc.rater_text(raw)
            body_file = bodies / f"{Path(path).parent.name[:12]}-{Path(path).stem}.json"
            body_file.write_text(
                json.dumps(
                    {
                        "path": path,
                        "pass": pass_name,
                        "raw": raw,
                        "rater_text": text,
                        "parsed": parsed,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
            a.update(
                {
                    "finish_reason": c.get("finish_reason"),
                    "body_sha256": hc.sha256_text(raw),
                    "rater_text_sha256": hc.sha256_text(text),
                    "parsed": parsed,
                    "body_file": str(body_file.relative_to(local_only.parent)),
                    "in_flight_calls_at_start": c.get("in_flight_calls_at_start"),
                    "capture": None,
                }
            )
            if c.get("finish_reason") == "length":
                cap = capture / f"{sha}-p{Path(path).stem}-figure-{budget}.json"
                if cap.is_file():
                    a["capture"] = str(cap.relative_to(local_only.parent))
                    cj = json.loads(cap.read_text(encoding="utf-8"))
                    capture_parity &= cj.get("body_sha256") == a["body_sha256"] and cj.get(
                        "analyzer"
                    ) == ((rec or {}).get("analyzer"))
                else:
                    capture_parity = False
        answers.append(a)
    with_text = [a for a in answers if a.get("body_sha256")]
    # a CONTENT-refused figure (refused:image_rejected / image_unreadable, no body) may have been asked once or not at
    # all (an unreadable image can fail before the client); every other listed figure is asked exactly once
    cref = {a["path"] for a in answers if hc.content_refused(a)}
    checks = {
        "a608_calls_equal_listed": collections.Counter(
            {p: n for p, n in asked.items() if p not in cref}
        )
        == collections.Counter(sorted(listed - cref))
        and all(asked[p] <= 1 for p in cref)
        and set(copied) == listed,
        "a608_record_every_listed": all(a["record"] is not None for a in answers),
        "a608_capture_every_length": all(
            a.get("capture") for a in with_text if a.get("finish_reason") == "length"
        ),
        "a608_capture_parity": capture_parity,
        "a608_shadow_verdict_every_answer": all(
            (a["record"] or {}).get("analyzer") for a in with_text
        ),
    }
    return {
        "page_id": row["page_id"],
        "sha256": sha,
        "doc_id": row["doc_id"],
        "pass": pass_name,
        "budget": budget,
        "in_flight_at_start": started_at,
        "attempts": len(attempt_errors) + 1,
        "attempt_errors": attempt_errors,
        "reasked_calls": reasked,
        "figures_listed": len(listed),
        "figure_calls": prep.calls,
        # the figure-v2 per-page target-language resolver's picks (plan 3c residual: its first execution is this leg)
        "prompt_targets": dict(
            collections.Counter(f"{t['target']}|step{t['step']}" for t in prep.prompt_targets)
        ),
        "answers": answers,
        "calls": [_strip_call(c) for c in calls],
        "checks": checks,
    }


def l608_pass_listed_check(
    out: Path, rows: list[dict], *, allow_content_refused: bool = False
) -> dict[str, Any]:
    """The LEG-END ASSERTION at pass level (plan 3c): every listed document has a unit row with answers, and the
    answered paths per document == its listed set. A missing document (an errored unit) fails it. On a RE-RUN root
    (``allow_content_refused``; session-125 r1 review MINOR-2 (b)) a figure whose RECORDED decision is a content-shaped
    refusal counts as "answered without text" — counted per document, dropped downstream, never silent."""
    from oi608 import heldout_common as hc

    got: dict[str, set[str]] = {}
    refused: dict[str, set[str]] = {}
    for r in [
        json.loads(x)
        for x in (out / "raw.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]:
        if r.get("unit_id") and r.get("answers") is not None:
            got[r["unit_id"]] = {a["path"] for a in r["answers"] if a.get("body_sha256")}
            refused[r["unit_id"]] = {a["path"] for a in r["answers"] if hc.content_refused(a)}
    per_doc = {
        row["page_id"]: {
            "listed": len(row["listed"]),
            "answered": len(got.get(row["page_id"], set())),
            "content_refused": len(refused.get(row["page_id"], set())),
        }
        for row in rows
    }

    def covered(row: dict) -> bool:
        pid = row["page_id"]
        if pid not in got:
            return False
        extra = refused[pid] if allow_content_refused else set()
        return got[pid] | extra == set(row["listed"]) and not got[pid] & extra

    ok = all(covered(row) for row in rows)
    return {"ok": ok, "allow_content_refused": allow_content_refused, "per_document": per_doc}


# =====================================================================================================================
# session 128 — leg L-608P: the OI-608 held-out batch PILOT, FIGURE STEP ONLY (plan eval/reports/session-128/o608pilot/
# PLAN.txt r3 section 6, build rows B2/B3; owner R-128-4 "A: List + figure-only", R-128-2 counting unit). Per document:
# the PRODUCTION parse (parse_pdf, no model call) into <run root>/local-only/derived/<id>, the PageTexts rewritten by
# write_pagetext keeping only the K largest figures (PNG bytes), then the PRODUCTION prepare_figures with the SHIPPED
# km.toml (retry lever ON, the registered analyzer at a validated triple — both asserted before any call), no force flag.
# Documents run at WIDTH 1 (refused otherwise); each document's figures fan out inside prepare_figures at
# CAPTION_FANOUT_K, every request self-admitting through km-dispatch /acquire on the wrapped LLMClient (OI-390), and
# LLMClient.ocr_page busts the gateway cache on every call (OI-57). The pure half (list, groups, Meter, ledger predicate,
# the read phase) is eval/tools/oi608_pilot.py. The serve-identity read is the EXISTING host-direct reader
# (live_identity_reader -> km.common.serving.engine_serve_identity), reused UNCHANGED for km-ocr only — a W9-G row
# ("oi433_arms serve-identity read, legs L-608 / L-608P: host-direct, R-118-26").
# =====================================================================================================================

L608P = "L-608P"
L608P_ALIASES = ("km-ocr",)
L608P_LOAD_NOTE = (
    "width 1: ONE document in flight (refused otherwise, plan section 5); its K figures fan out inside prepare_figures at "
    "CAPTION_FANOUT_K, admitted per request by km-dispatch (km-ocr cap). in_flight_at_start = documents in flight."
)


def l608p_preflight(base: Any, *, width: int) -> dict[str, Any]:
    """Plan section 6 (c) + section 5: every door BEFORE any plane call; SystemExit("REFUSE: ...") on the first failing.
    WIDTH 1 only; the shipped retry lever ON (the stage's own start check, figure_cut_retry_config, run here); the
    registered analyzer IS the production fn and passes THE DOOR (analyzer_door_refusal). Returns the header record."""
    from km.ingest import figure_analyzer_validated as fav
    from km.ingest import figure_stage, response_analyzer

    if width != 1:
        raise SystemExit(
            f"REFUSE: {L608P} runs documents at WIDTH 1 only (plan section 5, Fable r1 MAJOR-2): --width {width}"
        )
    try:
        retry_on, retry_budget = figure_stage.figure_cut_retry_config(base.toml)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"REFUSE: the figure stage's start check refuses: {exc}") from None
    if retry_on is not True:
        raise SystemExit(
            f"REFUSE: [ocr].figure_cut_retry is OFF — {L608P} measures the SHIPPED retry ON (R-128-4)"
        )
    fn = figure_stage.CUT_ANALYZERS.get()
    if fn is not response_analyzer.figure_cut_verdict:
        raise SystemExit(
            f"REFUSE: the registered cut analyzer {fn!r} is not the production figure_cut_verdict"
        )
    door = figure_stage.analyzer_door_refusal(fn)
    if door:
        raise SystemExit(f"REFUSE: {door}")
    entry = fav.VALIDATED.get(fav.ANALYZER)
    prompt = figure_stage.load_figure_prompt(base.toml)
    return {
        "figure_prompt_path": (base.toml.get("ocr") or {}).get("figure_prompt_path"),
        "figure_prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "figure_max_tokens": figure_stage._figure_max_tokens(base.toml),
        "figure_cut_retry": retry_on,
        "figure_cut_retry_max_tokens": retry_budget,
        "analyzer_triple": [fav.ANALYZER, fav.THRESHOLDS_SHA, fav.CODE_SHA],
        "analyzer_waiver": bool(getattr(entry, "waiver", None)),
        "force": False,
    }


def l608p_ledger_refusal(run_root: Path) -> str | None:
    """The cross-check reads ONLY this run root's ledger (Fable r2 MINOR-3): the process's gateway ledger must be ON and
    resolve to <run root>/local-only/ledger (the runline exports KM_GATEWAY_LEDGER_DIR before the process starts)."""
    from oi608_pilot import root_ledger

    from km.common import gateway_ledger

    if not gateway_ledger.enabled():
        return "the gateway ledger is OFF in this process (KM_GATEWAY_LEDGER): the cross-check would read nothing"
    want = root_ledger(run_root).resolve()
    got = Path(gateway_ledger.ledger_dir()).resolve()
    if got != want:
        return f"KM_GATEWAY_LEDGER_DIR resolves to {got}, not this run root's {want}"
    return None


class _NoDatabase:
    """Plan section 6 (f): km.common.db.get_engine patched to RAISE for the whole leg (every route site imports it
    function-locally, so the patch reaches parse, figure_stage and langdetect). Restored on exit."""

    def __enter__(self) -> _NoDatabase:
        import km.common.db as db

        self._db = db
        self._prev = db.get_engine

        def _refuse(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError(f"{L608P} reaches no database (plan section 6 (f))")

        db.get_engine = _refuse
        return self

    def __exit__(self, *_exc: object) -> None:
        self._db.get_engine = self._prev


def l608p_largest(pagetexts: Sequence[Any], derived: Path, k: int) -> set[str]:
    """The K LARGEST exported figures by PNG bytes (plan section 6 (b)); ties broken by path (deterministic)."""
    paths = [f.path for pt in pagetexts for f in pt.figures]
    ranked = sorted(paths, key=lambda p: (-(derived / p).stat().st_size, p))
    return set(ranked[: max(0, int(k))])


class _DocTap:
    """A transparent per-DOCUMENT client wrapper counting ``ocr_page`` requests in flight. After a RAISED
    prepare_figures, run_fanout returns while already-started requests may still run (src/km/common/fanout.py
    ``pool.shutdown(wait=False, cancel_futures=True)``): the leg then calls the client's ``abort_inflight`` (the job
    containment path) and WAITS until this count is 0 before it reads the document's ledger delta, so no straggler's
    record lands after the settle."""

    def __init__(self, inner: Any, *, record: bool = False) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self.now = 0
        self.total = 0
        # leg L-608V (session 128 lane V2): ``record`` keeps ONE row per call — image, budget, finish, and the sha256 of the
        # body exactly as figure_stage._ask normalises it (the body the capture file hashes) — for the capture-parity
        # check. A hash, never the text.
        self.record = record
        self.rows: list[dict[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        try:
            inner = object.__getattribute__(self, "_inner")
        except AttributeError:  # pragma: no cover - construction-order guard
            raise AttributeError(name) from None
        return getattr(inner, name)

    def ocr_page(self, image_path: Path, **kwargs: Any) -> Any:
        with self._lock:
            self.now += 1
            self.total += 1
        result, error = None, None
        try:
            result = self._inner.ocr_page(image_path, **kwargs)
            return result
        except (
            Exception
        ) as exc:  # recorded by CLASS (a message can quote model text), re-raised unchanged
            error = type(exc).__name__
            raise
        finally:
            row = None
            if self.record:
                from km.evalx.ocr_normalize import normalize_ocr_markdown

                digest = None
                if result is not None:
                    try:  # the tap may never fail a call: an unhashable body reads None (parity then fails, reported)
                        body = normalize_ocr_markdown(getattr(result, "markdown", None) or "")
                        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
                    except Exception:  # noqa: BLE001
                        digest = None
                row = {
                    "image": str(image_path),
                    "max_tokens": kwargs.get("max_tokens"),
                    "finish_reason": getattr(result, "finish_reason", None),
                    "body_sha256": digest,
                    "error": error,
                }
            with self._lock:
                self.now -= 1
                if row is not None:
                    self.rows.append(row)

    def contain(self, sleep: Callable[[float], None] = time.sleep) -> float:
        """abort_inflight (when the client has it) then wait for 0 in flight; returns the seconds waited."""
        abort = getattr(self._inner, "abort_inflight", None)
        if callable(abort):
            abort()
        t0 = time.monotonic()
        while True:
            with self._lock:
                if self.now == 0:
                    return round(time.monotonic() - t0, 2)
            sleep(0.5)


def _ledger_now(root: Path) -> tuple[int, int]:
    """(final calls, non-final attempts) of purpose eval under ``root``, after a flush. Fable branch r1 MAJOR-1: under
    R-128-2 every GATEWAY ATTEMPT counts (LLMClient._post retries 429/5xx/timeouts, one ledger record each), so the meter
    settles on BOTH; the P09 identity and the final-record cross-check stay on final records."""
    from oi608_pilot import ledger_counts

    from km.common import gateway_ledger

    gateway_ledger.flush()
    c = ledger_counts(root)
    return c["calls"], c["attempts_nonfinal"]


#: Fable branch r1 MINOR-1: a RAISED document whose ledger delta is 0 and whose class is one of these never reached the
#: gateway — the engine (or the dispatcher) is down. Outside a job the acquire hold is NOT job-bound (no DispatchContext:
#: `_acquire_unbound` raises after [dispatch].hold_s), so the leg STOPS rather than parse, reserve and hold on every
#: remaining document (R-122-21: a timeout / outage is never a document fault).
#: Fable branch r2 NIT-3: keyed on class NAMES by design (a message can quote model text; a class name cannot). httpx's
#: ReadTimeout / WriteError / ReadError are DELIBERATELY ABSENT: they mean a forward happened (a final ledger record
#: exists, the engine may have decoded), so the leg goes on — never "complete" the set with them, or a timed-out forward
#: becomes an engine stop. The delta-0 test is the other half of the rule.
L608P_ENGINE_FAULTS = frozenset(
    {
        "DispatchGroupDown",
        "DispatcherUnavailable",
        "EngineNotServed",
        "ClientAborted",
        "ConnectionError",
        "ConnectError",
        "ConnectTimeout",
        "RemoteProtocolError",
    }
)


def l608p_document_unit(
    row: dict,
    *,
    base: Any,
    client_factory: Callable[[Any], Any],
    meter: Any,
    local_only: Path,
    k: int,
    agent_calls: int,
    ledger_root: Path,
    flight: InFlight,
    emit: Callable[[str], None],
    halt: dict[str, Any] | None = None,
    config_for: Callable[[dict], Any] | None = None,
    tap_record: bool = False,
    after: Callable[..., dict] | None = None,
    line: Callable[..., str] | None = None,
) -> dict:
    """ONE document: parse -> largest-K PageTexts -> reserve 2 x asked -> prepare_figures -> settle. A refused
    reservation is a METER STOP (no call; every later document is refused too — the meter latches). The meter settles
    on GATEWAY ATTEMPTS: prep.calls + this document's non-final ledger records (Fable branch r1 MAJOR-1). A RAISED
    prepare_figures (transport / admission — never a figure fault) settles from this document's ledger delta, final +
    non-final (width 1 makes the delta its own); one with delta 0 and an engine-fault class sets ``halt["engine"]`` and
    every later document is an ENGINE STOP (MINOR-1). Returns COUNTS only (no text).

    Leg L-608V (session 128 lane V2) reuses this unit through four hooks, each ABSENT for L-608P (behaviour unchanged):
    ``config_for(row)`` the per-document config handed to prepare_figures (L-608V: the capture lever set on a deep copy);
    ``tap_record`` the per-call body-hash rows; ``after(row=, prep=, derived=, tap=, cfg=, records=, rc=)`` -> extra unit
    fields, run after the settle (L-608V: capture parity + the rateable count; it may set ``halt["capture"]``); ``line``
    the per-document log line (L-608V prints its own cap). A ``halt["capture"]`` makes every later document a CAPTURE
    STOP row, as an engine fault does."""
    import uuid

    import oi608_pilot as ps

    from km.ingest.figure_stage import prepare_figures
    from km.ingest.pagetext import read_pagetexts, write_pagetext
    from km.ingest.parse import DocInfo, parse_pdf

    doc, sha, n = str(row["id"]), str(row["sha256"]), int(row["n"])
    head = {
        "doc": doc,
        "group": row["group"],
        "role": row["role"],
        "lang": row["lang"],
        "source_type": row["source_type"],
        "sha256": sha,
        **{k: row[k] for k in ("pos", "list", "publisher") if k in row},
    }
    log_line = line or ps.log_line

    def stop_row(asked: int | None) -> dict:
        emit(f"{row['i']}/{n} {doc} METER STOP {meter.running}")
        return {
            **head,
            "meter_stop": True,
            "asked": asked,
            "calls_metered": 0,
            "running": meter.running,
        }

    halt = halt if halt is not None else {}
    if halt.get("engine"):
        emit(f"{row['i']}/{n} {doc} ENGINE STOP ({halt['engine']}) running {meter.running}")
        return {
            **head,
            "engine_stop": True,
            "asked": None,
            "calls_metered": 0,
            "running": meter.running,
        }
    if halt.get("capture"):
        emit(f"{row['i']}/{n} {doc} CAPTURE STOP ({halt['capture']}) running {meter.running}")
        return {
            **head,
            "capture_stop": True,
            "asked": None,
            "calls_metered": 0,
            "running": meter.running,
        }
    if meter.stopped:
        return stop_row(None)
    # L-608V: the per-document config FIRST — a capture refusal raises here, before any reservation or client
    cfg = config_for(row) if config_for is not None else base
    derived = local_only / "derived" / doc
    if derived.exists():
        shutil.rmtree(derived)
    pdf = Path(row["pdf"])
    parsed = parse_pdf(
        pdf,
        DocInfo(
            doc_id=uuid.uuid5(uuid.NAMESPACE_URL, f"oi608-s128/{sha}"),
            sha256=sha,
            ext="pdf",
            source_type=str(row["source_type"]),
            meta={},
            filename=pdf.name,
        ),
        derived,
        base.toml,
        lambda: None,
    )
    keep = l608p_largest(parsed.pagetexts, derived, k)
    for pt in parsed.pagetexts:
        write_pagetext(
            derived,
            sha,
            pt.model_copy(update={"figures": [f for f in pt.figures if f.path in keep]}),
        )
    asked = len(keep)
    reserved = ps.reservation_for(asked)
    figures_exported = sum(len(pt.figures) for pt in parsed.pagetexts)
    shape = {
        **head,
        "pages": parsed.page_count,
        "ocr_pages": len(parsed.ocr_pages),
        "figures_exported": figures_exported,
        "asked": asked,
        "reserved": reserved,
    }
    if not meter.reserve(doc, reserved):
        return {**stop_row(asked), **shape, "meter_stop": True, "calls_metered": 0}
    before_final, before_nonfinal = _ledger_now(ledger_root)
    # one client per document, as one per job in production
    tap = _DocTap(client_factory(base), record=tap_record)
    started_at = flight.enter()
    try:
        try:
            prep = prepare_figures(sha, FigureCtx(config=cfg, llm=tap, derived_dir=derived))
        except Exception as exc:  # noqa: BLE001 - transport / admission: settled from the ledger, never a figure fault
            waited = tap.contain()
            now_final, now_nonfinal = _ledger_now(ledger_root)
            d_final, d_nonfinal = now_final - before_final, now_nonfinal - before_nonfinal
            spent = d_final + d_nonfinal
            running = meter.settle_from_ledger(doc, spent)
            kind = type(exc).__name__  # by CLASS only: a message can quote model text
            engine_fault = spent == 0 and kind in L608P_ENGINE_FAULTS
            if engine_fault:
                halt["engine"] = kind
            emit(
                log_line(row["i"], n, doc, asked, d_final, 0, 0, running, agent_calls, spent)
                + f" ERROR {kind} (settled from the ledger)"
                + (" ENGINE FAULT: the leg stops" if engine_fault else "")
            )
            return {
                **shape,
                "error": kind,
                "error_kind": kind,
                "engine_fault": engine_fault,
                "calls_final": d_final,
                "attempts_nonfinal": d_nonfinal,
                "gateway_attempts": spent,
                "calls_metered": spent,
                "settled_by": "ledger",
                "requests_started": tap.total,
                "straggler_wait_s": waited,
                "running": running,
                "in_flight_at_start": started_at,
            }
    finally:
        flight.leave()
    now_final, now_nonfinal = _ledger_now(ledger_root)
    led, d_nonfinal = now_final - before_final, now_nonfinal - before_nonfinal
    attempts = prep.calls + d_nonfinal
    running = meter.settle(doc, attempts)
    records = [
        rec.model_dump(mode="json")
        for pt in read_pagetexts(derived, sha)
        for rec in (getattr(pt, "figure_calls", None) or {}).values()
    ]
    rc = ps.record_counts(records)
    extra = (
        after(row=row, prep=prep, derived=derived, tap=tap, cfg=cfg, records=records, rc=rc)
        if after is not None
        else {}
    )
    emit(
        log_line(
            row["i"],
            n,
            doc,
            asked,
            prep.calls,
            rc["cuts"],
            rc["usable_cuts"],
            running,
            agent_calls,
            attempts,
        )
    )
    return {
        **shape,
        "calls_final": prep.calls,
        "attempts_nonfinal": d_nonfinal,
        "gateway_attempts": attempts,
        "calls_metered": attempts,
        "settled_by": "prep.calls + non-final ledger attempts",
        "running": running,
        "ledger_delta": led,
        "ledger_delta_equals_calls": led == prep.calls,
        "requests_started": tap.total,
        # P09's identity, report-only: calls == asked + (cut AND screen None AND approve)
        "meter_identity": prep.calls == asked + rc["expected_retries"],
        "accepted": prep.accepted,
        "refused_by_reason": dict(collections.Counter(r["reason"] for r in prep.refused)),
        "scaffold_only_n": len(prep.scaffold_only),
        "furniture_only_n": len(prep.furniture_only),
        "counters": ps.counters_from_prep(prep),
        "records": rc,
        "prompt_targets": dict(
            collections.Counter(f"{t['target']}|step{t['step']}" for t in prep.prompt_targets)
        ),
        "in_flight_at_start": started_at,
        **extra,
    }


def run_l608p_chain(
    run_root: Path,
    *,
    docs: list[dict],
    width: int,
    client_factory: Callable[[Any], Any],
    identity_reader: Callable[[str], dict | None],
    base_config: Any = None,
    k: int = 30,
    prior_roots: Sequence[Path] = (),
    agent_calls: int = 0,
    meter_stop: int | None = None,
    emit: Callable[[str], None] | None = None,
) -> dict:
    """Leg L-608P end to end: doors -> ledger guard -> prior spend -> step-0 identity (km-ocr) -> the documents at width
    1 under the Meter and the DB guard -> the ledger cross-check. ``docs`` rows carry id / sha256 / group / role / lang /
    source_type / pdf. ``prior_roots``: earlier L-608P roots (the rehearsal, a first run) whose LEDGER calls seed the
    meter, so the stop holds across invocations."""
    import oi608_pilot as ps

    from km.common import gateway_ledger
    from km.common.config import load_config

    say = emit or (lambda s: print(s, flush=True))
    base = base_config or load_config()
    run_root = Path(run_root)
    doors = l608p_preflight(base, width=width)
    run_root.mkdir(parents=True, exist_ok=True)
    refusal = l608p_ledger_refusal(run_root)
    if refusal:
        raise SystemExit(f"REFUSE: {refusal}")
    prior: list[dict[str, Any]] = []
    for r in prior_roots:
        r = Path(r)
        if r.resolve() == run_root.resolve():
            raise SystemExit("REFUSE: --prior-run-root names this run root")
        ch = r / "chain.json"
        if not ch.is_file() or json.loads(ch.read_text(encoding="utf-8")).get("leg") != L608P:
            raise SystemExit(f"REFUSE: prior root {r} is not an {L608P} run root (no chain.json)")
        c = ps.ledger_counts(ps.root_ledger(r))
        prior.append({"root": str(r), **c, "gateway_attempts": c["calls"] + c["attempts_nonfinal"]})
    spent_before = sum(
        p["gateway_attempts"] for p in prior
    )  # MAJOR-1: every gateway attempt counts
    meter = ps.Meter(stop=ps.METER_STOP if meter_stop is None else meter_stop, running=spent_before)
    start_ids = read_identities(identity_reader, L608P_ALIASES)
    (run_root / "identity-step0.json").write_text(
        json.dumps(start_ids, indent=1) + "\n", encoding="utf-8"
    )
    unread = sorted(
        a for a, v in start_ids.items() if not v or not v.get("root") or v.get("unread_fields")
    )
    if unread:
        raise SystemExit(f"REFUSE: step 0 — serve identity unreadable for {unread}")
    rows = [{**d, "page_id": d["id"], "i": i, "n": len(docs)} for i, d in enumerate(docs, start=1)]
    chain: dict[str, Any] = {
        "leg": L608P,
        "started_utc": _utc(),
        "src": src_identity(),
        "doors": doors,
        "k": int(k),
        "width": width,
        "documents": [d["id"] for d in docs],
        "candidates_sha256": ps.CANDIDATES_SHA256,
        "prior_roots": prior,
        "spent_before": spent_before,
        "meter_stop": meter.stop,
        "agent_calls": int(agent_calls),
        "counting_rule": ps.COUNTING_RULE,
    }
    (run_root / "chain.json").write_text(json.dumps(chain, indent=1) + "\n", encoding="utf-8")
    say(f"== {L608P} {ps.COUNTING_RULE}")
    say(
        f"== documents {len(docs)}  K {k}  width {width}  spent before {spent_before}  stop {meter.stop}  "
        f"agent {agent_calls}  identity km-ocr root {start_ids['km-ocr'].get('root')}"
    )
    hold_s = (base.toml.get("dispatch") or {}).get("hold_s")
    say(
        f"== the acquire hold is NOT job-bound (no DispatchContext): an engine outage raises after [dispatch].hold_s "
        f"{hold_s} s; the leg STOPS at the first document that raises with no ledger record and an engine-fault class"
    )
    flight = InFlight()
    halt: dict[str, Any] = {}
    ledger_root = ps.root_ledger(run_root)
    work = functools.partial(
        l608p_document_unit,
        base=base,
        client_factory=client_factory,
        meter=meter,
        local_only=run_root / "local-only",
        k=k,
        agent_calls=agent_calls,
        ledger_root=ledger_root,
        flight=flight,
        emit=say,
        halt=halt,
    )
    with _NoDatabase():
        summary = run_leg(
            L608P,
            rows,
            run_root / L608P,
            width=1,
            work=work,
            identity_reader=identity_reader,
            header={**doors, "k": int(k), "counting_rule": ps.COUNTING_RULE},
            pack="eval/reports/session-128/o608pilot/CANDIDATES.txt (approved R-128-4)",
            trust_label="real documents (OI-608 pilot), REPORT-ONLY counts; no rater, no verdict",
            aliases=L608P_ALIASES,
            load_note=L608P_LOAD_NOTE,
        )
    gateway_ledger.flush()
    for s in summary["ledger_outage"][
        "lines"
    ]:  # OI-650: REPORT-ONLY, never a stop (the void is the identity bracket's)
        say(s)
    led = ps.ledger_counts(ledger_root)
    metered = meter.running - spent_before
    raw_units = [
        json.loads(x)
        for x in (run_root / L608P / "raw.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    final_metered = sum(int(u.get("calls_final") or 0) for u in raw_units if u.get("unit_id"))
    gateway_attempts = led["calls"] + led["attempts_nonfinal"]
    chain.update(
        {
            "ended_utc": _utc(),
            "summary": {
                k2: summary[k2]
                for k2 in ("n_done", "n_errors", "void", "wall_s", "identity_detail")
            },
            "meter": {
                "running": meter.running,
                "metered_this_root": metered,
                "stopped": meter.stopped,
                "open_after": meter.open_total,
            },
            # final records == the units' final calls (the P09-side predicate, plan r2 MINOR-3) AND gateway attempts
            # (final + non-final) == what the meter settled this root (R-128-2 unit, Fable branch r1 MAJOR-1)
            "ledger_cross_check": {
                **led,
                "gateway_attempts": gateway_attempts,
                "calls_final_metered": final_metered,
                "metered_this_root": metered,
                "equal": led["calls"] == final_metered,
                "attempts_equal": gateway_attempts == metered,
            },
            "gateway_attempts": gateway_attempts,
        }
    )
    if summary["void"]:
        chain["stopped_at"] = L608P
        chain["stop_reason"] = f"serve identity moved or unreadable: {summary['identity_detail']}"
    elif halt.get("engine"):
        chain["stopped_at"] = "engine"
        chain["stop_reason"] = (
            f"engine fault {halt['engine']} with no ledger record (MINOR-1): fix the engine, then O608_RERUN_DOC=<ids>"
        )
    (run_root / "chain.json").write_text(json.dumps(chain, indent=1) + "\n", encoding="utf-8")
    ok = led["calls"] == final_metered and gateway_attempts == metered
    say(
        f"== LEDGER CROSS-CHECK calls {led['calls']} vs units {final_metered}; gateway attempts {gateway_attempts} "
        f"(attempts_nonfinal {led['attempts_nonfinal']}, other_purpose {led['other_purpose']}) vs metered {metered}: "
        f"{'OK' if ok else 'MISMATCH'}"
    )
    say(
        f"== running {meter.running}/{ps.PILOT_CAP} gateway attempts (agent {agent_calls})"
        + ("  METER STOPPED" if meter.stopped else "")
        + (f"  ENGINE STOP {halt['engine']}" if halt.get("engine") else "")
    )
    return chain


def l608p_main(args: argparse.Namespace) -> int:
    """CLI for L-608P (corpus_main dispatches here after corpus_preflight and the km.toml check)."""
    import oi608_pilot as ps

    from km.ingest.ocr_hybrid import declared_engines

    try:
        cands = ps.load_candidates()
        ids = [x for x in (args.docs or "").split(",") if x.strip()] or None
        docs = ps.select_docs(cands, which=args.set, ids=ids)
    except ValueError as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 2
    if args.limit:
        docs = docs[: args.limit]
    if args.width != 1:
        print(
            f"REFUSE: {L608P} runs documents at WIDTH 1 only: --width {args.width}", file=sys.stderr
        )
        return 2
    if not args.pdf_dir or not Path(args.pdf_dir).is_dir():
        print(f"REFUSE: {L608P} needs --pdf-dir (a directory): {args.pdf_dir!r}", file=sys.stderr)
        return 2
    idx = ps.pdf_index(Path(args.pdf_dir))
    missing = [d["id"] for d in docs if d["sha256"] not in idx]
    if missing:
        print(
            f"REFUSE: no file with the listed sha256 under {args.pdf_dir}: {missing}",
            file=sys.stderr,
        )
        return 2
    docs = [{**d, "pdf": str(idx[d["sha256"]])} for d in docs]
    refusal = width_refusal(
        args.width, declared_engines(os.environ["KM_DISPATCH_URL"]), L608P_ALIASES
    )
    if refusal:
        print(f"REFUSE: {refusal}", file=sys.stderr)
        return 2
    k = args.limit_figures or ps.K_LARGEST
    if args.preflight_only:
        from km.common.config import load_config

        try:
            doors = l608p_preflight(load_config(), width=args.width)
        except SystemExit as exc:
            print(str(exc), file=sys.stderr)
            return 2
        refusal = l608p_ledger_refusal(Path(args.run_root))
        if refusal:
            print(f"REFUSE: {refusal}", file=sys.stderr)
            return 2
        print(
            json.dumps(
                {"preflight": "OK", "documents": len(docs), "k": k, "doors": doors}, sort_keys=True
            )
        )
        return 0
    chain = run_l608p_chain(
        Path(args.run_root),
        docs=docs,
        width=args.width,
        client_factory=live_client_factory,
        identity_reader=live_identity_reader,
        k=k,
        prior_roots=[Path(r) for r in args.prior_run_root],
        agent_calls=args.agent_calls,
    )
    if chain.get("stopped_at"):
        return 1
    x = chain["ledger_cross_check"]
    return 0 if x["equal"] and x["attempts_equal"] and not chain["summary"]["n_errors"] else 1


# =====================================================================================================================
# session 128 — leg L-608V: the OI-608 figure-cut VALIDATION's figure-only leg (plan eval/reports/session-128/v608/PLAN.txt
# r1 build row V2; owner R-128-7 / R-128-8 pair A; R-128-2 counting). It REUSES leg L-608P's document unit
# (l608p_document_unit: production parse, the K largest figures, the PRODUCTION prepare_figures with the SHIPPED km.toml,
# retry lever ON, no force flag, width 1, the DB guard, the per-document client tap and ledger settle) and adds:
# * CUT-BODY CAPTURE ON and REQUIRED — the per-document config is a DEEP COPY whose [ocr].capture_cut_bodies_dir is
#   <run root>/local-only/cut-bodies/<id> (src/km/ingest/cut_capture.py); a config on which the lever does not resolve to
#   that directory REFUSES before any call; after each document every CUT answer (first call AND retry) must have exactly
#   one capture file whose body re-hashes to its sha, whose recorded analyzer / screen equal the FigureCall record's, whose
#   analyzer RE-RUN on the captured body (0 calls) equals the recorded verdict, and whose body sha equals the tap's hash of
#   the answer the client returned. One failure = a CAPTURE STOP: no later document starts.
# * the one meter of record (oi608_v608.V608Meter: 12,000, the items-checked log, the rating reserve, the fixed calls owed);
# * --from / --to over the RUN ORDER (oi608_v608.run_order) and a per-chunk COUNTS line by group and by PUBLISHER.
# Serve identity: the EXISTING host-direct reader, km-ocr only — the same W9-G row as L-608P (R-118-26).
# =====================================================================================================================

L608V = "L-608V"
L608V_LOAD_NOTE = L608P_LOAD_NOTE


def l608v_capture_dir(run_root: Path, doc: str) -> Path:
    return Path(run_root).resolve() / "local-only" / "cut-bodies" / doc


def l608v_config(base: Any, capture: Path) -> Any:
    """The per-document config: a DEEP COPY of ``base.toml`` with ``[ocr].capture_cut_bodies_dir`` = ``capture`` (absolute);
    everything else — the figure prompt, the cap, the retry lever and budget — unchanged."""
    import copy
    from dataclasses import replace

    toml = copy.deepcopy(base.toml)
    toml.setdefault("ocr", {})["capture_cut_bodies_dir"] = str(Path(capture).resolve())
    toml["ocr"]["keep_cut_bodies"] = False  # OI-1336: the run's own directory only
    return replace(base, toml=toml)


def l608v_capture_refusal(cfg: Any, want: Path) -> str | None:
    """CAPTURE REQUIRED: the lever must resolve (through the production reader) to exactly ``want``."""
    from km.ingest import cut_capture

    got = cut_capture.capture_dir(cfg.toml)
    if got is None:
        return "cut-body capture is OFF on the leg's config ([ocr].capture_cut_bodies_dir unset) — L-608V requires it"
    if Path(got).resolve() != Path(want).resolve():
        return f"cut-body capture resolves to {got}, not this document's {want}"
    return None


def l608v_capture_check(*, sha: str, derived: Path, capture: Path, tap_rows: list[dict]) -> dict:
    """CAPTURE PARITY over every CUT answer of the document (no text returned). ``usable_items`` = the first-call cuts the
    existing check did not flag (screen None) with their 2,048-budget capture file — the rating population (Fable r1 NIT-3:
    the FIRST call's capture only); ``rateable`` = min(usable, 9)."""
    import oi608_v608 as v

    from km.ingest import figure_stage
    from km.ingest.pagetext import read_pagetexts

    recs = {
        path: rec.model_dump(mode="json")
        for pt in read_pagetexts(derived, sha)
        for path, rec in ((getattr(pt, "figure_calls", None) or {}).items())
    }
    caps: dict[tuple[str, int], list[tuple[Path, dict]]] = {}
    files = sorted(Path(capture).glob("*.json")) if Path(capture).is_dir() else []
    for f in files:
        j = json.loads(f.read_text(encoding="utf-8"))
        caps.setdefault((str(j.get("page")), int(j.get("completion_budget") or 0)), []).append(
            (f, j)
        )
    taps: dict[tuple[str, int], list[dict]] = {}
    for t in tap_rows:
        try:
            rel = str(Path(t["image"]).relative_to(derived))
        except ValueError:
            rel = str(t["image"])
        taps.setdefault((rel, int(t.get("max_tokens") or 0)), []).append(t)
    fn = figure_stage.CUT_ANALYZERS.get()
    fails: collections.Counter[str] = collections.Counter()
    n = {"first_cuts": 0, "first_captured": 0, "retry_cuts": 0, "retry_captured": 0}
    used: set[Path] = set()
    usable: list[dict] = []
    for path, rec in sorted(recs.items()):
        for which in ("first", "retry"):
            p = rec.get(which)
            if not isinstance(p, dict) or p.get("finish_reason") != "length":
                continue
            n[f"{which}_cuts"] += 1
            budget = int(p.get("budget") or 0)
            analyzer = rec.get("analyzer") if which == "first" else p.get("analyzer")
            screen = rec.get("screen") if which == "first" else p.get("screen")
            hits = caps.get((Path(path).stem, budget), [])
            if len(hits) != 1:
                fails["capture_missing" if not hits else "capture_ambiguous_stem"] += 1
                continue
            f, j = hits[0]
            used.add(f)
            n[f"{which}_captured"] += 1
            body = j.get("body") or ""
            if hashlib.sha256(body.encode("utf-8")).hexdigest() != j.get("body_sha256"):
                fails["body_sha"] += 1
            if (
                j.get("finish_reason") != "length"
                or j.get("call") != "figure"
                or j.get("sha256") != sha
            ):
                fails["record_shape"] += 1
            if j.get("analyzer") != analyzer:
                fails["analyzer_recorded"] += 1
            if j.get("screen") != screen:
                fails["screen"] += 1
            if figure_stage._seam_verdict(fn, body, "length") != analyzer:
                fails["analyzer_rerun"] += 1
            t = taps.get((path, budget), [])
            if len(t) != 1 or t[0].get("body_sha256") != j.get("body_sha256"):
                fails["tap_body"] += 1
            if which == "first" and screen is None:
                usable.append({"path": path, "capture": f.name, "budget": budget})
    orphans = [f for f in files if f not in used]
    if orphans:
        fails["capture_orphan"] += len(orphans)
    return {
        "capture": {
            **n,
            "files": len(files),
            "failures": dict(sorted(fails.items())),
            "parity_ok": not fails,
        },
        "usable_items": usable,
        "rateable": min(len(usable), v.RATEABLE_PER_DOC),
    }


def l608v_preflight(base: Any, run_root: Path, *, expect_analyzer: str | None) -> dict[str, Any]:
    """L-608P's doors (width 1, the shipped retry lever ON, the production analyzer at THE DOOR) + the analyzer the run must
    carry (``expect_analyzer``, e.g. oi608-ra@3 — the PREREG's triple; None = recorded only) + CAPTURE REQUIRED on the
    leg's own config builder. SystemExit("REFUSE: ...") on the first failing."""
    doors = l608p_preflight(base, width=1)
    got = doors["analyzer_triple"][0]
    if expect_analyzer is not None and got != expect_analyzer:
        raise SystemExit(f"REFUSE: the loaded analyzer is {got}, not {expect_analyzer}")
    want = l608v_capture_dir(run_root, "door-probe")
    refusal = l608v_capture_refusal(l608v_config(base, want), want)
    if refusal:
        raise SystemExit(f"REFUSE: {refusal}")
    return {**doors, "capture": "required", "expect_analyzer": expect_analyzer}


def run_l608v_chain(
    run_root: Path,
    *,
    docs: list[dict],
    client_factory: Callable[[Any], Any],
    identity_reader: Callable[[str], dict | None],
    base_config: Any = None,
    k: int = 30,
    prior_roots: Sequence[Path] = (),
    items_log: Path | None = None,
    marker_calls: int = 0,
    known_docs: Sequence[str] | None = None,
    rehearsal: bool = False,
    chunk: str = "",
    skipped: Sequence[Mapping[str, Any]] = (),
    expect_analyzer: str | None = None,
    cap: int | None = None,
    config_builder: Callable[[Any, Path], Any] | None = None,
    emit: Callable[[str], None] | None = None,
) -> dict:
    """Leg L-608V end to end: doors -> ledger guard -> the meter seeded from every prior L-608V root -> step-0 identity
    (km-ocr) -> the chunk's documents at width 1 under the meter, the DB guard and capture -> the ledger cross-check -> the
    COUNTS lines (this chunk, then every root so far). ``docs`` rows come from ``oi608_v608.select_chunk``.
    ``config_builder`` exists for the known-worse capture test only (default ``l608v_config``)."""
    import oi608_pilot as ps
    import oi608_v608 as v

    from km.common import gateway_ledger
    from km.common.config import load_config

    say = emit or (lambda s: print(s, flush=True))
    base = base_config or load_config()
    run_root = Path(run_root)
    build_cfg = config_builder or l608v_config
    doors = l608v_preflight(base, run_root, expect_analyzer=expect_analyzer)
    run_root.mkdir(parents=True, exist_ok=True)
    refusal = l608p_ledger_refusal(run_root)
    if refusal:
        raise SystemExit(f"REFUSE: {refusal}")
    prior: list[dict[str, Any]] = []
    for r in prior_roots:
        r = Path(r)
        if r.resolve() == run_root.resolve():
            raise SystemExit("REFUSE: --prior-run-root names this run root")
        ch = r / "chain.json"
        cj = json.loads(ch.read_text(encoding="utf-8")) if ch.is_file() else {}
        if cj.get("leg") != L608V:
            raise SystemExit(f"REFUSE: prior root {r} is not an {L608V} run root (no chain.json)")
        if (cj.get("meter") or {}).get("stopped") or (r / "METER_STOPPED").exists():
            # the HARD STOP latches ACROSS chunks: a fresh meter could otherwise admit a smaller document later. The
            # METER_STOPPED marker is written THE MOMENT the stop latches (Fable r1 NIT-2: a leg killed before its
            # end-of-run chain.json would otherwise lose the latch)
            raise SystemExit(
                f"REFUSE: prior root {r} METER STOPPED — no document starts after the hard stop"
            )
        prior.append({"root": str(r), "gateway_attempts": v.root_attempts(r)})
    meter = v.meter_from_roots(
        [Path(p["root"]) for p in prior],
        items_log=items_log,
        marker_calls=marker_calls,
        known_docs=known_docs,
        cap=v.METER_CAP if cap is None else cap,
    )

    def _latched(reason: str) -> None:
        (run_root / "METER_STOPPED").write_text(reason + "\n", encoding="utf-8")

    meter.on_stop = _latched

    def _opened(
        doc: str, reservation: int, rating_hold: int
    ) -> None:  # Fable r2 MINOR-2: the reservation, visible
        (run_root / v.OPEN_FILE).write_text(
            json.dumps({"doc": doc, "reservation": reservation, "rating_hold": rating_hold}) + "\n",
            encoding="utf-8",
        )

    meter.on_open = _opened
    st0 = meter.status()
    if "error" in st0:
        raise SystemExit(f"REFUSE: the meter cannot read its inputs: {st0['error']}")
    start_ids = read_identities(identity_reader, L608P_ALIASES)
    (run_root / "identity-step0.json").write_text(
        json.dumps(start_ids, indent=1) + "\n", encoding="utf-8"
    )
    unread = sorted(
        a for a, x in start_ids.items() if not x or not x.get("root") or x.get("unread_fields")
    )
    if unread:
        raise SystemExit(f"REFUSE: step 0 — serve identity unreadable for {unread}")
    rows = [{**d, "page_id": d["id"], "i": i, "n": len(docs)} for i, d in enumerate(docs, start=1)]
    chain: dict[str, Any] = {
        "leg": L608V,
        "rehearsal": bool(rehearsal),
        "chunk": chunk,
        # EXCLUDED run-order rows inside this chunk's positions — never run, recorded (Fable r1 MAJOR-1)
        "skipped_excluded": [dict(x) for x in skipped],
        "started_utc": _utc(),
        "src": src_identity(),
        "doors": doors,
        "k": int(k),
        "width": 1,
        "documents": [d["id"] for d in docs],
        "positions": [d.get("pos") for d in docs],
        "lists_sha256": {"s128o": v.PILOT_SHA256, "batch1": v.BATCH1_SHA256},
        "prior_roots": prior,
        "items_log": str(items_log) if items_log else None,
        "marker_calls": int(marker_calls),
        "meter_start": st0,
        "counting_rule": v.COUNTING_RULE,
    }
    (run_root / "chain.json").write_text(json.dumps(chain, indent=1) + "\n", encoding="utf-8")
    say(f"== {L608V} {v.COUNTING_RULE}")
    say(
        f"== chunk {chunk or '-'}  documents {len(docs)}  K {k}  width 1  rehearsal {bool(rehearsal)}  T {st0['T']}  "
        f"rating reserve {st0['rating_reserve']}  fixed owed {st0['fixed_owed']}  cap {st0['cap']}  "
        f"identity km-ocr root {start_ids['km-ocr'].get('root')}  skipped (EXCLUDED) "
        f"{[x['id'] + '@' + str(x['pos']) for x in skipped]}"
    )
    hold_s = (base.toml.get("dispatch") or {}).get("hold_s")
    say(
        f"== the acquire hold is NOT job-bound (no DispatchContext): an engine outage raises after [dispatch].hold_s "
        f"{hold_s} s; the leg STOPS at the first document that raises with no ledger record and an engine-fault class; "
        "CAPTURE is REQUIRED: one parity failure stops the leg"
    )
    flight = InFlight()
    halt: dict[str, Any] = {}
    ledger_root = ps.root_ledger(run_root)

    def config_for(row: dict) -> Any:
        cap_dir = l608v_capture_dir(run_root, str(row["id"]))
        if cap_dir.exists():
            shutil.rmtree(cap_dir)
        cfg = build_cfg(base, cap_dir)
        refusal = l608v_capture_refusal(cfg, cap_dir)
        if refusal:  # REQUIRED: never a call without capture (raised BEFORE the client is built)
            halt["capture"] = "capture-off"
            raise RuntimeError(f"{L608V}: {refusal}")
        return cfg

    def after(*, row: dict, derived: Path, tap: Any, **_kw: Any) -> dict:
        out = l608v_capture_check(
            sha=str(row["sha256"]),
            derived=derived,
            capture=l608v_capture_dir(run_root, str(row["id"])),
            tap_rows=list(tap.rows),
        )
        meter.set_rateable(str(row["id"]), out["rateable"])
        if not out["capture"]["parity_ok"]:
            halt["capture"] = "parity"
        return out

    def line(i, n, doc, asked, calls, cuts, usable, running, _agent, attempts=None) -> str:
        st = meter.status()
        return (
            f"{i}/{n} {doc} asked {asked} calls {calls} attempts {calls if attempts is None else attempts} cuts {cuts} "
            f"usable {usable} T {running}/{meter.cap} (reserve {st.get('rating_reserve')}, owed "
            f"{st.get('fixed_owed')}, items {st.get('items_checked')})"
            + (
                ""
                if not halt.get("capture")
                else f" CAPTURE {halt['capture'].upper()} FAIL: the leg stops"
            )
        )

    work = functools.partial(
        l608p_document_unit,
        base=base,
        client_factory=client_factory,
        meter=meter,
        local_only=run_root / "local-only",
        k=k,
        agent_calls=0,
        ledger_root=ledger_root,
        flight=flight,
        emit=say,
        halt=halt,
        config_for=config_for,
        tap_record=True,
        after=after,
        line=line,
    )
    with _NoDatabase():
        summary = run_leg(
            L608V,
            rows,
            run_root / L608V,
            width=1,
            work=work,
            identity_reader=identity_reader,
            header={**doors, "k": int(k), "chunk": chunk, "counting_rule": v.COUNTING_RULE},
            pack="eval/reports/session-128/v608/CANDIDATES-v608.txt + o608pilot/CANDIDATES.txt (R-128-7)",
            trust_label="real documents (OI-608 validation, pair A), the figure step only; the verdict is score_v608's",
            aliases=L608P_ALIASES,
            load_note=L608V_LOAD_NOTE,
        )
    gateway_ledger.flush()
    for s in summary["ledger_outage"][
        "lines"
    ]:  # OI-650: REPORT-ONLY, never a stop (the void is the identity bracket's)
        say(s)
    (run_root / v.OPEN_FILE).unlink(
        missing_ok=True
    )  # every unit row is written: nothing of this root is in flight
    led = ps.ledger_counts(ledger_root)
    units = v.unit_rows(run_root)
    final_metered = sum(int(u.get("calls_final") or 0) for u in units)
    metered = sum(int(u.get("calls_metered") or 0) for u in units)
    gateway_attempts = led["calls"] + led["attempts_nonfinal"]
    st1 = meter.status()
    chain.update(
        {
            "ended_utc": _utc(),
            "summary": {
                k2: summary[k2]
                for k2 in ("n_done", "n_errors", "void", "wall_s", "identity_detail")
            },
            "meter": {**st1, "open_after": meter.open_total, "last_admission": meter.last},
            "ledger_cross_check": {
                **led,
                "gateway_attempts": gateway_attempts,
                "calls_final_metered": final_metered,
                "metered_this_root": metered,
                "equal": led["calls"] == final_metered,
                "attempts_equal": gateway_attempts == metered,
            },
            "capture_parity_ok": all(
                (u.get("capture") or {}).get("parity_ok")
                for u in units
                if u.get("records") is not None
            ),
            "gateway_attempts": gateway_attempts,
        }
    )
    if summary["void"]:
        chain["stopped_at"] = L608V
        chain["stop_reason"] = f"serve identity moved or unreadable: {summary['identity_detail']}"
    elif halt.get("capture"):
        chain["stopped_at"] = "capture"
        chain["stop_reason"] = (
            f"capture {halt['capture']} failure: the instrument is broken — fix it before any later chunk"
        )
    elif halt.get("engine"):
        chain["stopped_at"] = "engine"
        chain["stop_reason"] = (
            f"engine fault {halt['engine']} with no ledger record: fix the engine, then V608_RERUN_DOC=<ids>"
        )
    (run_root / "chain.json").write_text(json.dumps(chain, indent=1) + "\n", encoding="utf-8")
    ok = led["calls"] == final_metered and gateway_attempts == metered
    say(
        f"== LEDGER CROSS-CHECK calls {led['calls']} vs units {final_metered}; gateway attempts {gateway_attempts} "
        f"(attempts_nonfinal {led['attempts_nonfinal']}, rejected_429 {led['rejected_429']}, other_purpose "
        f"{led['other_purpose']}) vs metered {metered}: {'OK' if ok else 'MISMATCH'}"
    )
    for s in v.counts_line(f"chunk {chunk or '-'}", units):
        say(s)
    every = [u for r in [*[Path(p["root"]) for p in prior], run_root] for u in v.unit_rows(r)]
    latest = {str(u.get("doc")): u for u in every if u.get("records") is not None}
    for s in v.counts_line("ALL ROOTS SO FAR", list(latest.values())):
        say(s)
    say(
        f"== T {st1['T']}/{meter.cap} (gateway attempts {st1['ledger_attempts']}, items checked {st1['items_checked']}, "
        f"marker {st1['marker_calls']}); rating reserve {st1['rating_reserve']}; fixed owed {st1['fixed_owed']}; "
        f"headroom {st1['headroom']}"
        + ("  METER STOPPED" if meter.stopped else "")
        + (f"  ENGINE STOP {halt['engine']}" if halt.get("engine") else "")
        + (f"  CAPTURE STOP {halt['capture']}" if halt.get("capture") else "")
    )
    return chain


def l608v_main(args: argparse.Namespace) -> int:
    """CLI for L-608V (corpus_main dispatches here after corpus_preflight and the km.toml check)."""
    import oi608_pilot as ps
    import oi608_v608 as v

    from km.ingest.ocr_hybrid import declared_engines

    try:
        order = v.run_order()
        rerun = [x for x in (args.docs or "").split(",") if x.strip()] or None
        if rerun is None and not (args.from_pos and args.to_pos):
            raise ValueError(
                "--from and --to (run-order positions) are required, or --docs for a re-run"
            )
        docs = v.select_chunk(order, args.from_pos, args.to_pos, ids=rerun)
        skipped = [] if rerun else v.skipped_in(order, args.from_pos, args.to_pos)
    except ValueError as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 2
    if args.width != 1:
        print(
            f"REFUSE: {L608V} runs documents at WIDTH 1 only: --width {args.width}", file=sys.stderr
        )
        return 2
    pdf_dirs = [Path(p) for p in (args.pdf_dir_v or [])]
    if not pdf_dirs or not all(p.is_dir() for p in pdf_dirs):
        print(f"REFUSE: {L608V} needs --pdf-dir (directories): {args.pdf_dir_v!r}", file=sys.stderr)
        return 2
    idx: dict[str, Path] = {}
    for p in pdf_dirs:
        for sha, path in ps.pdf_index(p).items():
            idx.setdefault(sha, path)
    missing = [d["id"] for d in docs if d["sha256"] not in idx]
    if missing:
        print(
            f"REFUSE: no file with the listed sha256 under {pdf_dirs}: {missing}", file=sys.stderr
        )
        return 2
    docs = [{**d, "pdf": str(idx[d["sha256"]])} for d in docs]
    refusal = width_refusal(
        args.width, declared_engines(os.environ["KM_DISPATCH_URL"]), L608P_ALIASES
    )
    if refusal:
        print(f"REFUSE: {refusal}", file=sys.stderr)
        return 2
    if not args.items_log:
        # OI-644 (session 130): the L-608V meter holds every document's RATING reserve against the items-checked log; a
        # default of None counted no rating items (the F-s128-4 shape) — the log is REQUIRED (an absent file is empty)
        print(
            f"REFUSE: {L608V} needs --items-log (the rating lane's items-checked log; one meter of record)",
            file=sys.stderr,
        )
        return 2
    k = args.limit_figures or ps.K_LARGEST
    items = Path(args.items_log)
    v.note_absent_items_log(items)
    if args.preflight_only:
        from km.common.config import load_config

        try:
            doors = l608v_preflight(
                load_config(), Path(args.run_root), expect_analyzer=args.expect_analyzer
            )
        except SystemExit as exc:
            print(str(exc), file=sys.stderr)
            return 2
        refusal = l608p_ledger_refusal(Path(args.run_root))
        if refusal:
            print(f"REFUSE: {refusal}", file=sys.stderr)
            return 2
        st = v.meter_from_roots(
            [Path(r) for r in args.prior_run_root],
            items_log=items,
            marker_calls=args.marker_calls,
            known_docs=[r["id"] for r in order],
        ).status()
        if "error" in st:
            print(f"REFUSE: the meter cannot read its inputs: {st['error']}", file=sys.stderr)
            return 2
        print(
            json.dumps(
                {"preflight": "OK", "documents": len(docs), "k": k, "doors": doors, "meter": st},
                sort_keys=True,
            )
        )
        return 0
    chain = run_l608v_chain(
        Path(args.run_root),
        docs=docs,
        client_factory=live_client_factory,
        identity_reader=live_identity_reader,
        k=k,
        prior_roots=[Path(r) for r in args.prior_run_root],
        items_log=items,
        marker_calls=args.marker_calls,
        known_docs=[r["id"] for r in order],
        rehearsal=args.rehearsal,
        chunk="rerun:" + args.docs if args.docs else f"{args.from_pos}-{args.to_pos}",
        skipped=skipped,
        expect_analyzer=args.expect_analyzer,
    )
    if chain.get("stopped_at"):
        return 1
    x = chain["ledger_cross_check"]
    return (
        0
        if x["equal"]
        and x["attempts_equal"]
        and chain["capture_parity_ok"]
        and not chain["summary"]["n_errors"]
        else 1
    )


# =====================================================================================================================
# the live wiring
# =====================================================================================================================


def live_client_factory(cfg: Any) -> Any:
    from km.common import gateway_ledger
    from km.common.llm import LLMClient

    return LLMClient(cfg, purpose=gateway_ledger.PURPOSE_EVAL)


def live_identity_reader(alias: str) -> dict | None:
    from km.common.serving import engine_serve_identity

    return engine_serve_identity(
        alias, base_url=os.environ.get("KM_LLM_BASE_URL"), api_key=os.environ.get("KM_LLM_API_KEY")
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi433_arms", description=__doc__)
    ap.add_argument("--run-root", required=True)
    ap.add_argument("--legs", default=",".join(LEGS))
    ap.add_argument("--width", type=int, default=DEFAULT_WIDTH)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--page-id", action="append", default=None)
    # plan RUNAWAY section 2 — the corpus legs (L-RW, L-314); one corpus leg per invocation, never mixed with pack legs
    ap.add_argument("--derived-root", default=str(DEFAULT_DERIVED))
    ap.add_argument(
        "--page-list",
        default=None,
        help="L-314: sha256<TAB>page<TAB>doc_id rows (oi314_population.py)",
    )
    ap.add_argument("--rw-parts", default="ocr,fig", help="L-RW: which sub-legs (ocr, fig)")
    ap.add_argument(
        "--rendered-counts",
        default=None,
        help="L-433 on the rendered list: the registered rendered-counts.json (its pages_png_sha256 is checked)",
    )
    ap.add_argument(
        "--figure-max",
        type=int,
        default=0,
        help="L-RW: first N figures per document (0 = all; proof runs)",
    )
    ap.add_argument(
        "--expect-src",
        default=None,
        help="refuse unless km.ingest.ocr is imported from under this dir",
    )
    ap.add_argument(
        "--expect-identity",
        default=None,
        help="L-314 AFTER arm: the BEFORE arm's identity-end.json",
    )
    ap.add_argument(
        "--l608-rate-tok-s",
        type=float,
        default=None,
        help="L-608: the km-ocr full-load decode rate read at the rehearsal (timeout header; report-only)",
    )
    ap.add_argument(
        "--l608-rerun-of",
        action="append",
        default=[],
        help="L-608: a VOID run root this FRESH root re-runs whole (repeat per voided root; at most 2 — PREREG §3)",
    )
    # session 128 — leg L-608P (the OI-608 held-out batch pilot, figure step only; plan s128 o608pilot section 6)
    ap.add_argument("--pdf-dir", default=None, help="L-608P: the staged PDFs (matched by sha256)")
    ap.add_argument(
        "--set", default="all", help="L-608P: primary | spares | all (PRIMARY then SPARES)"
    )
    ap.add_argument(
        "--docs", default=None, help="L-608P: comma-separated candidate ids (list order kept)"
    )
    ap.add_argument(
        "--limit-figures", type=int, default=0, help="L-608P: K (default 30; the rehearsal: 2)"
    )
    ap.add_argument(
        "--prior-run-root",
        action="append",
        default=[],
        help="L-608P: an earlier L-608P root whose ledger calls seed the meter (repeat)",
    )
    ap.add_argument(
        "--agent-calls",
        type=int,
        default=0,
        help="L-608P: agent judgements so far (R-128-2 unit; printed)",
    )
    ap.add_argument(
        "--preflight-only",
        action="store_true",
        help="L-608P / L-608V: run every door, no identity read, no call",
    )
    # session 128 lane V2 — leg L-608V (the OI-608 validation's figure-only leg; plan s128 v608 build row V2)
    ap.add_argument(
        "--v608-pdf-dir",
        dest="pdf_dir_v",
        action="append",
        default=[],
        help="L-608V: a directory of staged PDFs matched by sha256 (repeat: the pilot's and batch 1's)",
    )
    ap.add_argument(
        "--from", dest="from_pos", type=int, default=0, help="L-608V: first RUN-ORDER position"
    )
    ap.add_argument(
        "--to", dest="to_pos", type=int, default=0, help="L-608V: last RUN-ORDER position"
    )
    ap.add_argument(
        "--items-log",
        default=None,
        help="L-608V: the rating lane's items-checked log (one meter; REQUIRED for L-608V, OI-644)",
    )
    ap.add_argument(
        "--marker-calls", type=int, default=0, help="L-608V: the ra@3 production marker's calls"
    )
    ap.add_argument(
        "--rehearsal", action="store_true", help="L-608V: this root is the live rehearsal"
    )
    ap.add_argument(
        "--expect-analyzer",
        default=None,
        help="L-608V: refuse unless the loaded analyzer is this (e.g. oi608-ra@3)",
    )
    args = ap.parse_args(argv)
    legs = [x.strip() for x in args.legs.split(",") if x.strip()]
    if any(x in CORPUS_LEGS for x in legs):
        return corpus_main(args, legs)
    bad = [x for x in legs if x not in LEGS]
    if bad:
        print(f"REFUSE: unknown legs {bad}; known {LEGS}", file=sys.stderr)
        return 2
    refusal = preflight()
    if refusal:
        print(f"REFUSE: {refusal}", file=sys.stderr)
        return 2
    from km.ingest.ocr_hybrid import declared_engines

    refusal = width_refusal(args.width, declared_engines(os.environ["KM_DISPATCH_URL"]))
    if refusal:
        print(f"REFUSE: {refusal}", file=sys.stderr)
        return 2
    rows = load_pages()
    if args.page_id:
        missing = sorted(set(args.page_id) - {r["page_id"] for r in rows})
        if missing:
            print(f"REFUSE: --page-id not in the pack: {missing}", file=sys.stderr)
            return 2
        rows = [r for r in rows if r["page_id"] in set(args.page_id)]
    if args.limit:
        rows = rows[: args.limit]
    chain = run_chain(
        Path(args.run_root),
        legs=legs,
        width=args.width,
        rows=rows,
        client_factory=live_client_factory,
        identity_reader=live_identity_reader,
    )
    print(json.dumps(chain))
    return 1 if chain.get("stopped_at") else 0


def corpus_main(args: argparse.Namespace, legs: list[str]) -> int:
    if len(legs) != 1:
        print(
            f"REFUSE: one corpus leg per invocation ({CORPUS_LEGS}), never mixed: {legs}",
            file=sys.stderr,
        )
        return 2
    leg = legs[0]
    refusal = corpus_preflight()
    if refusal:
        print(f"REFUSE: {refusal}", file=sys.stderr)
        return 2
    src = src_identity()
    print(json.dumps({"step0_src": src}))
    if src["km_toml_sha256"] is None:
        print(
            f"REFUSE: no km.toml at {src['km_toml']} — the config would load EMPTY", file=sys.stderr
        )
        return 2
    if args.expect_src and not src["km_ingest_ocr"].startswith(
        str(Path(args.expect_src).resolve())
    ):
        print(
            f"REFUSE: km.ingest.ocr imported from {src['km_ingest_ocr']}, not under {args.expect_src}",
            file=sys.stderr,
        )
        return 2
    if leg == L608P:
        return l608p_main(args)
    if leg == L608V:
        return l608v_main(args)
    from km.ingest.ocr_hybrid import declared_engines

    refusal = width_refusal(args.width, declared_engines(os.environ["KM_DISPATCH_URL"]))
    if refusal:
        print(f"REFUSE: {refusal}", file=sys.stderr)
        return 2
    derived = Path(args.derived_root)
    parts = {x.strip() for x in args.rw_parts.split(",") if x.strip()}
    l608: dict[str, list[dict]] | None = None
    if leg == "L-608":
        ocr_rows, figure_rows = [], []
        l608 = l608_rows(json.loads(L608_PACK.read_text(encoding="utf-8")), derived)
        if args.limit:  # a proof run: the first N documents of every pass
            l608 = {role: rows[: args.limit] for role, rows in l608.items()}
        missing = [
            p
            for rows in l608.values()
            for r in rows
            for p in r["listed"]
            if not (derived / p).is_file()
        ]
        if missing:
            print(f"REFUSE: L-608 crop missing under {derived} ({len(missing)})", file=sys.stderr)
            return 2
    elif leg == "L-433":
        if not args.page_list:
            print(
                "REFUSE: L-433 needs --page-list (oi433_l17/prescreen.py population.tsv / widening.tsv)",
                file=sys.stderr,
            )
            return 2
        why = l433_rendered_refusal(
            derived, Path(args.rendered_counts) if args.rendered_counts else None
        )
        if why:
            print(f"REFUSE: {why}", file=sys.stderr)
            return 2
        ocr_rows, figure_rows = load_l433_pages(Path(args.page_list), derived), []
    elif leg == "L-314":
        if not args.page_list:
            print(
                "REFUSE: L-314 needs --page-list (eval/tools/runaway/oi314_population.py --emit-pages)",
                file=sys.stderr,
            )
            return 2
        ocr_rows, figure_rows = load_page_list(Path(args.page_list), derived), []
    else:
        ocr_rows = rw_ocr_pages(derived) if "ocr" in parts else []
        figure_rows = rw_figure_docs(derived) if "fig" in parts else []
    if args.page_id:
        ocr_rows = [r for r in ocr_rows if r["page_id"] in set(args.page_id)]
    if args.limit and leg != "L-608":
        ocr_rows, figure_rows = ocr_rows[: args.limit], figure_rows[: args.limit]
    missing = [r["page_id"] for r in ocr_rows if not Path(r["image_path"]).is_file()]
    if missing:
        print(
            f"REFUSE: page render missing for {missing[:5]} (+{max(0, len(missing) - 5)})",
            file=sys.stderr,
        )
        return 2
    expect = (
        json.loads(Path(args.expect_identity).read_text(encoding="utf-8"))
        if args.expect_identity
        else None
    )
    chain = run_corpus_chain(
        Path(args.run_root),
        leg=leg,
        width=args.width,
        ocr_rows=ocr_rows,
        figure_rows=figure_rows,
        client_factory=live_client_factory,
        identity_reader=live_identity_reader,
        figure_max=args.figure_max,
        expect_identity=expect,
        l608_rows=l608,
        l608_rate_tok_s=args.l608_rate_tok_s,
        l608_limit=args.limit if leg == "L-608" else 0,
        l608_rerun_of=[Path(r) for r in args.l608_rerun_of],
    )
    print(json.dumps(chain))
    if chain.get("stopped_at"):
        return 1
    return (
        0
        if leg in ("L-314", "L-433") or all(v.get("assertions_ok") for v in chain["legs"].values())
        else 1
    )


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
