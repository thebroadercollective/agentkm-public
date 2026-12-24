"""OI-11 / W8-4 step 2b — the bounded OCR pilot / replicate DRIVER (one arm, one page set).

    python -m ocr_bakeoff.pilot --arm incumbent|hybrid --pages <jsonl> [--pages <jsonl> ...] \
        --out <run_dir> [--width 8] [--limit N] [--resume] [--attest] [--allow-scored]

What it is (plan `docs/plans/wave-8/w8-4-session-97-step2b-plan.md` §1 row 2, PREREG-oi11 §2):

* it drives the PRODUCTION path, ``km.ingest.ocr.transcribe_page_trusted`` — the hybrid
  routing rule and the escalate-once policy are the OBJECT UNDER TEST and are never
  re-implemented here;
* the arm is selected by ``[ocr].hybrid_enabled`` in a DEEP COPY of the loaded toml. The
  checkout's ``km.toml`` is never written (a test pins its bytes);
* every ``ocr_page`` call is recorded by :class:`ocr_bakeoff.record_llm.RecordingLLM`, which
  is also where the dots layout JSON is checkpointed — production discards it at
  ``transcribe_page``'s dots return (``src/km/ingest/ocr.py``);
* pages fan out over a ``--width``-wide pool through ``model_validator.common.self_load``
  (the dispatcher admits each request itself, ``llm.py:454``; a serial driver on a live
  engine is a defect, OI-390). NO second admission path is added;
* three REFUSALS fire before any client is built: no ``KM_DISPATCH_URL``; a page-set whose
  sha256 does not match ``eval/packs/ocr-bakeoff/pilot/manifest.json``; a ``hybrid`` (=
  candidate) arm over pages that are IN a scored sample.

``--pages`` may be repeated (the controller runs E2 over the UNION of SET-K/T/F, and the sets
OVERLAP — SET-K ∩ SET-T is 5 pages): rows are de-duplicated by ``page_id`` and each row carries
``sets: [...]``, every set it belongs to, so ``derive.py`` can attribute it to all of them
(plan-review MINOR 7).

**Failures are classified, because two very different things fail here** (plan-review MAJOR 5).
A dots body that is truncated or is not a JSON array RAISES out of the production path
(the dots-body parse / array check in ``transcribe_page``) — that is a CONTENT failure of the candidate arm
(``error_kind: "content"``, ``error_class: "dots_layout_failed"``), a reading about the arm, and
the row keeps the raw dots content plus the dots call's own finish/stop signals. An httpx error,
a dispatcher ``EngineNotServed`` or an ``OCRHybridConfigError`` is a TRANSPORT failure
(``error_kind: "transport"``) and says nothing about the arm. Pooling the two would let a
candidate's content defect read as an outage, or an outage as a candidate defect.

It writes ``<out>/raw.jsonl`` (one row per page, flushed, ``--resume``-able) and
``<out>/summary.json``. It computes nothing and judges nothing — that is ``derive.py``.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx

from km.common.llm import LLMError
from km.dispatch.client import DispatchGroupDown, EngineNotServed
from km.ingest.ocr import OCRHybridConfigError, load_ocr_prompt, transcribe_page_trusted

REPO_ROOT = Path(__file__).resolve().parents[3]
PILOT_DIR = REPO_ROOT / "eval" / "packs" / "ocr-bakeoff" / "pilot"
PILOT_MANIFEST = PILOT_DIR / "manifest.json"
ATTEST_SCRIPT = REPO_ROOT / "scripts" / "w8-4" / "attest_ocr.py"
ATTEST_ALIASES = ("km-ocr", "km-ocr-dots")
#: The five keys of the serving attestation (D-IMPL-248); a move in any of them voids a leg.
ATTEST_KEYS = ("vllm_build", "served_name", "quantization", "max_model_len", "max_tokens_cap")
ARMS = ("incumbent", "hybrid")


# --------------------------------------------------------------------------- the ctx


@dataclass
class PilotCtx:
    """The minimal ``StageContext`` shape ``transcribe_page_trusted`` actually touches.

    It reads ``ctx.config.toml['ocr']`` (the ``[ocr]`` read at the top of ``transcribe_page``), calls ``ctx.llm.ocr_page``, and
    calls ``ctx.heartbeat`` only when it is not None (the guarded beat in ``transcribe_page_trusted``). Nothing else — there
    is no job, no DB and no derived tree in a pilot leg, so none is provided.
    """

    config: Any
    llm: Any
    heartbeat: Any = None


# ------------------------------------------------------------------------ page sets


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_manifest() -> dict:
    return json.loads(PILOT_MANIFEST.read_text(encoding="utf-8"))


def read_pages(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def load_page_sets(paths: list[Path]) -> tuple[list[dict], list[dict]]:
    """``(rows, set records)`` for one or more page sets, de-duplicated by ``page_id``.

    A page in several sets appears ONCE (it is transcribed once) and carries every set it
    belongs to in ``sets`` — SET-K ∩ SET-T is 5 pages, and a reading attributed to only one
    of them would silently drop the other set's evidence (plan-review MINOR 7).
    """
    merged: dict[str, dict] = {}
    order: list[str] = []
    records: list[dict] = []
    for path in paths:
        path = Path(path)
        name = path.stem
        rows = read_pages(path)
        records.append({"set": name, "sha256": sha256_file(path), "n": len(rows)})
        for row in rows:
            page_id = str(row["page_id"])
            if page_id in merged:
                if name not in merged[page_id]["sets"]:
                    merged[page_id]["sets"].append(name)
                continue
            fresh = dict(row)
            fresh["sets"] = [name]
            merged[page_id] = fresh
            order.append(page_id)
    return [merged[p] for p in order], records


def preflight_all(arm: str, pages_paths: list[Path], *, allow_scored: bool) -> str | None:
    """The first refusal over every ``--pages`` set, or None."""
    for path in pages_paths:
        refusal = preflight(arm, Path(path), allow_scored=allow_scored)
        if refusal:
            return refusal
    return None


def preflight(arm: str, pages_path: Path, *, allow_scored: bool) -> str | None:
    """The refusal message, or None when the leg may run. Nothing is constructed here."""
    if arm not in ARMS:
        return f"--arm must be one of {ARMS}, got {arm!r}"
    if not os.environ.get("KM_DISPATCH_URL"):
        return (
            "KM_DISPATCH_URL is not set: every model request must self-admit through the "
            "dispatcher (D-IMPL-217). Source /etc/km/env."
        )
    pages_path = Path(pages_path)
    if not pages_path.exists():
        return f"--pages {pages_path} does not exist"
    set_name = pages_path.stem
    manifest = load_manifest()
    entry = manifest.get("sets", {}).get(set_name)
    if entry is None:
        return (
            f"{set_name!r} is not a pre-registered page set "
            f"({sorted(manifest.get('sets', {}))}); the sets are frozen by "
            f"{PILOT_MANIFEST.relative_to(REPO_ROOT)}"
        )
    actual = sha256_file(pages_path)
    if actual != entry.get("sha256"):
        return (
            f"{set_name}: page-set sha256 moved — manifest {entry.get('sha256')}, "
            f"file {actual}. A set is frozen by its sha (plan §2.1)."
        )
    if arm == "hybrid" and not allow_scored:
        scored = [r["page_id"] for r in read_pages(pages_path) if r.get("in_scored_sample")]
        if scored:
            return (
                f"{set_name}: {len(scored)} rows carry in_scored_sample=true and the "
                "candidate (hybrid) arm may never run over a SCORED page in this window "
                "(plan §1 row 5 'must NOT'). --allow-scored is the explicit override."
            )
    return None


# ------------------------------------------------------------------------ the arm


def arm_config(arm: str, base: Any = None) -> Any:
    """The loaded config with ``[ocr].hybrid_enabled`` set for ``arm``, IN MEMORY.

    ``Config`` is a frozen dataclass, so the copy is a ``dataclasses.replace`` over a
    DEEP-COPIED toml: the process's own loaded config is left untouched, and nothing is
    ever written back to ``km.toml``.
    """
    from km.common.config import load_config

    cfg = load_config() if base is None else base
    toml = copy.deepcopy(cfg.toml)
    toml.setdefault("ocr", {})["hybrid_enabled"] = arm == "hybrid"
    # OI-1336: production's kept OCR text is never an instrument's (it would land in the store's page directories)
    toml["ocr"]["keep_cut_bodies"] = False
    return replace(cfg, toml=toml)


def request_shape(toml: dict, *, prompt: str) -> dict:
    """The ``[ocr]`` keys that define the call (PREREG §2 "pre-registered call shape")."""
    ocr_cfg = dict((toml or {}).get("ocr") or {})
    return {
        "max_tokens": int(ocr_cfg.get("max_tokens", 4096)),
        "max_tokens_escalate": int(ocr_cfg.get("max_tokens_escalate", 8192)),
        "temperature": float(ocr_cfg.get("temperature", 0.1)),
        "repetition_detection": ocr_cfg.get("repetition_detection"),
        "llm_read_timeout_s": ocr_cfg.get("llm_read_timeout_s"),
        "near_blank_min_alnum": int(ocr_cfg.get("near_blank_min_alnum", 10)),
        "prompt_path": str(ocr_cfg.get("prompt_path", "prompts/ocr/v1.md")),
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "hybrid_enabled": bool(ocr_cfg.get("hybrid_enabled", False)),
        "hybrid_dots_model": str(ocr_cfg.get("hybrid_dots_model", "km-ocr-dots")),
    }


# --------------------------------------------------------------------- one page


def _parse_dots(raw: str | None) -> tuple[dict | None, list | None]:
    """``(parse record, elements)`` for a recorded dots response — never raises.

    A response that is not a JSON array is what the dots-body array check in ``transcribe_page``
    routes to the incumbent FALLBACK (W8-4, reason ``dots_layout_not_array``); on the frozen
    pre-fallback run roots such a page landed as an error row, and this keeps the RAW content
    plus the reason so the class is still counted (``dots_json_invalid``) instead of being lost.
    """
    if raw is None:
        return None, None
    from km.ingest.ocr import _strip_json_fence

    try:
        parsed = json.loads(_strip_json_fence(raw))
    except Exception as exc:  # noqa: BLE001
        return {"result": "invalid", "error": f"{type(exc).__name__}: {exc}"[:200]}, None
    if not isinstance(parsed, list):
        return {"result": "invalid", "error": f"not a JSON array ({type(parsed).__name__})"}, None
    return {"result": "list", "n_elements": len(parsed)}, parsed


#: TRANSPORT failures: the plane, the gateway, the dispatcher or the serve identity. They say
#: nothing about the arm under test and are the VOID predicate in ``derive.py``.
#: ``DispatchGroupDown`` joined at session 98 (C0 rehearsal): the dispatcher's DOWN latch on the
#: engine group surfaced as ``unclassified`` on every page — a transport failure by definition.
TRANSPORT_EXCEPTIONS = (
    httpx.HTTPError,
    OCRHybridConfigError,
    EngineNotServed,
    DispatchGroupDown,
    LLMError,
)


def _raised_in(exc: BaseException, suffix: str) -> bool:
    """Did any frame of ``exc``'s traceback come from a file ending in ``suffix``?"""
    tb = exc.__traceback__
    while tb is not None:
        if tb.tb_frame.f_code.co_filename.replace("\\", "/").endswith(suffix):
            return True
        tb = tb.tb_next
    return False


def classify_error(
    exc: BaseException, *, calls: list[dict] | None = None, dots_model: str = "km-ocr-dots"
) -> tuple[str, str]:
    """``(error_kind, error_class)`` for a page that raised out of the production path.

    ``dots_layout_failed`` is defined by its SITE, not by an exception type (work review round 1,
    MINOR 3): the dots body is parsed at the dots-body parse in ``transcribe_page`` (``json.JSONDecodeError`` on
    a truncated body) and checked at the dots-body array check in ``transcribe_page`` (``ValueError`` on a non-array),
    and BOTH sit immediately after a SUCCESSFUL ``km-ocr-dots`` call. ``LLMClient._chat`` also
    raises ``json.JSONDecodeError`` — ``resp.json()`` on a non-JSON gateway body, the proxy/502
    class — and on the INCUMBENT arm that is a TRANSPORT failure that must void, not a candidate
    content defect. So the content class is claimed only when the page's recorded calls END with a
    successful dots call; a ``JSONDecodeError`` raised inside ``src/km/common/llm.py`` is
    transport; anything else is ``unclassified`` (counted with transport for the void predicate —
    a failure nobody has classified is not evidence about the arm).

    ⚠ W8-4 (owner decision 2026-09-19): production no longer RAISES on an unusable dots body —
    it falls back to ``km-ocr`` and the page is an ordinary row carrying
    ``hybrid_route = "dots_fallback"``. The ``dots_layout_failed`` class is therefore unreachable
    through ``transcribe_one`` on the current code and is kept for the run roots frozen before
    that change, which the scorer still reads. Fold F1 (round-1 MINOR 2) closes the LAST content
    escape: an array the layout reader cannot read raised ``AttributeError`` and was filed
    ``unclassified`` here (i.e. it VOIDED as transport); it now falls back like the other two.
    """
    if isinstance(exc, TRANSPORT_EXCEPTIONS):
        return "transport", type(exc).__name__
    last = (calls or [])[-1] if calls else None
    after_dots = bool(last and last.get("alias") == dots_model and not last.get("error"))
    if isinstance(exc, json.JSONDecodeError):
        if after_dots:
            return "content", "dots_layout_failed"
        if _raised_in(exc, "km/common/llm.py"):
            return "transport", "JSONDecodeError"
        return "unclassified", "JSONDecodeError"
    if isinstance(exc, ValueError) and "is not a JSON array" in str(exc) and after_dots:
        return "content", "dots_layout_failed"
    return "unclassified", type(exc).__name__


def transcribe_one(row: dict, ctx: PilotCtx, prompt: str, *, arm: str) -> dict:
    """One page through the production path; the raw row for ``raw.jsonl``."""
    ocr_cfg = dict((ctx.config.toml or {}).get("ocr") or {})
    dots_model = str(ocr_cfg.get("hybrid_dots_model", "km-ocr-dots"))
    base_tokens = int(ocr_cfg.get("max_tokens", 4096))
    escalate_tokens = int(ocr_cfg.get("max_tokens_escalate", 8192))

    page_id = str(row["page_id"])
    result = None
    reason: str | None = None
    error: str | None = None
    error_kind: str | None = None
    error_class: str | None = None
    raised: BaseException | None = None
    with ctx.llm.begin_page(page_id):
        try:
            result, reason = transcribe_page_trusted(Path(str(row["image_path"])), ctx, prompt)
        except Exception as exc:  # noqa: BLE001 - an error ROW beats a dead leg
            error = f"{type(exc).__name__}: {exc}"[:500]
            raised = exc
    calls = ctx.llm.take(page_id)
    if raised is not None:
        # Classified AFTER the calls are in hand: the class is defined by the SITE, which only
        # the recorder can witness (MINOR 3).
        error_kind, error_class = classify_error(raised, calls=calls, dots_model=dots_model)

    # The LAST dots call is the body the production path parsed (session 98: a dots call cut at
    # max_tokens is retried ONCE at [ocr].hybrid_dots_max_tokens_escalate — reading the FIRST call
    # reported `dots_parse = invalid` / `dots_raw_finish = length` on a page that completed).
    dots_calls = [c for c in calls if c["alias"] == dots_model]
    dots_call = dots_calls[-1] if dots_calls else None
    dots_raw = dots_call["raw_content"] if dots_call else None
    dots_parse, elements = _parse_dots(dots_raw)
    return {
        "dots_calls_n": len(dots_calls),
        "dots_escalated": len(dots_calls) > 1,
        "dots_raw_finish_first": dots_calls[0].get("finish_reason") if dots_calls else None,
        "page_id": page_id,
        "sha256": row.get("sha256"),
        "page": row.get("page"),
        "pack": row.get("pack"),
        "substrate": row.get("substrate"),
        "layout_class": row.get("layout_class"),
        "quality_tier": row.get("quality_tier"),
        "tier": row.get("tier"),
        "sets": list(row.get("sets") or []),
        "markdown": getattr(result, "markdown", None),
        "conf": getattr(result, "conf", None),
        #: What ``_runaway_reason`` returned on the RENDERED markdown. On the hybrid path
        #: production returns ``OCRResult(markdown=…, conf=dots.conf)`` with finish/stop
        #: reasons None (``transcribe_page``'s dots return (``src/km/ingest/ocr.py``)), so only the markdown-based classes can fire there —
        #: which is exactly why the dots call's OWN signals are recorded beside it and the two
        #: are never pooled (plan-review MAJOR 5).
        "runaway_reason": reason,
        #: W8-4 (owner decision 2026-09-19). Which hybrid leg production took for this page,
        #: read OFF THE RETURNED RESULT rather than inferred from the recorder: a dots call
        #: with no error followed by a km-ocr call is a `Picture` re-route AND a fallback,
        #: and the two are not distinguishable from the call list alone. ``None`` on the
        #: incumbent arm and on any page whose call raised (``result`` is then None).
        "hybrid_route": getattr(result, "hybrid_route", None),
        "hybrid_fallback_reason": getattr(result, "hybrid_fallback_reason", None),
        "hybrid_dots_finish_reason": getattr(result, "hybrid_dots_finish_reason", None),
        "dots_raw_finish": (dots_call or {}).get("finish_reason"),
        "dots_raw_stop": (dots_call or {}).get("stop_reason"),
        "calls": calls,
        "escalated": _escalated(calls, arm, dots_model, base_tokens, escalate_tokens),
        "dots_layout_json": dots_raw,
        "dots_parse": dots_parse,
        "picture_flagged": bool(
            elements is not None
            and any(isinstance(el, dict) and el.get("category") == "Picture" for el in elements)
        ),
        "page_wall_ms": sum(float(c["wall_ms"]) for c in calls),
        "error": error,
        "error_kind": error_kind,
        "error_class": error_class,
    }


def _escalated(
    calls: list[dict], arm: str, dots_model: str, base_tokens: int, escalate_tokens: int
) -> bool:
    """Did ``transcribe_page_trusted`` take its escalate-once retry? Read off the recorder.

    The primary rule is the plan's: a call AFTER the first made at
    ``[ocr].max_tokens_escalate`` is the retry (on a hybrid `Picture` page the retry is two
    calls, dots then km-ocr, both at the escalated budget). When the two budgets are equal
    — a configuration in which the escalation changes nothing observable in the body — the
    rule falls back to COUNTING rounds: a second dots call for the hybrid arm, a second
    call at all for the incumbent. Named in the lane report as a rule the plan left open.
    """
    if not calls:
        return False
    if escalate_tokens != base_tokens:
        return any(c.get("max_tokens") == escalate_tokens for c in calls[1:])
    if arm == "hybrid":
        return sum(1 for c in calls if c["alias"] == dots_model) > 1
    return len(calls) > 1


# ------------------------------------------------------------------- attestation


def attest_quantization() -> dict[str, str]:
    """``{alias: quantization}`` from the env the controller sets, or a refusal.

    ``scripts/w8-4/attest_ocr.py`` REFUSES (exit 2) without a ``--quantization`` per alias —
    quantization is the one attestation key that cannot be read off a vLLM engine and is
    owner-attested. So ``--attest`` refuses here rather than producing an attestation with a
    hole in it (plan-review MINOR 8).
    """
    values = {
        "km-ocr": os.environ.get("ATTEST_QUANT_OCR", "").strip(),
        "km-ocr-dots": os.environ.get("ATTEST_QUANT_DOTS", "").strip(),
    }
    missing = [
        f"ATTEST_QUANT_{'OCR' if a == 'km-ocr' else 'DOTS'}" for a, v in values.items() if not v
    ]
    if missing:
        raise SystemExit(
            f"REFUSE: --attest needs {', '.join(missing)} in the environment "
            "(the owner-attested quantization key; attest_ocr.py refuses without it)"
        )
    return values


def _attest(out_dir: Path, tag: str) -> dict[str, dict]:
    """Run ``scripts/w8-4/attest_ocr.py`` and read back the per-alias records."""
    quant = attest_quantization()
    dest = out_dir / "attest"
    cmd = [sys.executable, str(ATTEST_SCRIPT)]
    for alias, value in quant.items():
        cmd += ["--quantization", f"{alias}={value}"]
    cmd += ["--out", str(dest), "--tag", tag]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / f"attest-{tag}.log").write_text(
        f"$ {' '.join(cmd)}\nrc={proc.returncode}\n{proc.stdout}\n{proc.stderr}", encoding="utf-8"
    )
    records: dict[str, dict] = {}
    for alias in ATTEST_ALIASES:
        path = dest / f"attestation-{alias}-{tag}.json"
        if path.exists():
            try:
                records[alias] = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
    return {"records": records, "rc": proc.returncode}


def _incomplete(record: dict | None) -> bool:
    """An attestation with ``complete: false`` or a falsy value in any of the five keys.

    ``scripts/w8-4/attest_ocr.py:55-60`` writes exactly that record (and exits 1) when an engine
    does not answer. Comparing it key by key against an equally incomplete record reads
    ``None == None`` — an UNMOVED identity from two blind reads (work review round 1, MINOR 2).
    """
    if record is None:
        return True
    if record.get("complete") is False:
        return True
    return any(not record.get(key) for key in ATTEST_KEYS)


def identity_moved(before: dict[str, dict], after: dict[str, dict]) -> tuple[bool, dict]:
    """``(moved, {alias: [keys that differ, or ["unread"]]})`` over the five attestation keys.

    An alias whose attestation is ABSENT, unreadable or INCOMPLETE on either side counts as
    MOVED: a leg whose serve identity cannot be read is exactly as unusable as one whose
    identity changed, and the conservative reading is the one that voids it.
    """
    detail: dict[str, list[str]] = {}
    aliases = set(before) | set(after)
    if not aliases:
        return True, {"attestation": ["unread"]}
    for alias in sorted(aliases):
        b, a = before.get(alias), after.get(alias)
        if _incomplete(b) or _incomplete(a):
            detail[alias] = ["unread"]
            continue
        diff = [k for k in ATTEST_KEYS if b.get(k) != a.get(k)]
        if diff:
            detail[alias] = diff
    return (bool(detail), detail)


# ------------------------------------------------------------------------- the leg


def _utc() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def select_page_ids(rows: list[dict], page_ids: list[str]) -> list[dict]:
    """Restrict a pre-registered set to the named ``page_id``s, in the set's own order
    (session-98 plan §2.6 / round-3 N8: the C0 coordinate-space confirmation reads ONE
    rule-chosen page of a registered set; a one-row jsonl would not pass ``preflight``).
    Every named id must be in the set — a missing id is a refusal, never a silent shrink."""
    wanted = set(page_ids)
    present = {r["page_id"] for r in rows}
    missing = sorted(wanted - present)
    if missing:
        raise SystemExit(f"REFUSE: --page-id not in the registered set(s): {missing}")
    return [r for r in rows if r["page_id"] in wanted]


def run_leg(args: argparse.Namespace) -> int:
    from model_validator.common import open_raw_log, self_load

    from km.common import gateway_ledger
    from km.common.llm import LLMClient
    from ocr_bakeoff import collapse_by_unit, ever_error_units
    from ocr_bakeoff.record_llm import RecordingLLM

    pages_paths = [Path(p) for p in args.pages]
    rows, set_records = load_page_sets(pages_paths)
    if getattr(args, "page_id", None):
        rows = select_page_ids(rows, list(args.page_id))
    if args.limit:
        rows = rows[: int(args.limit)]
    quant = attest_quantization() if args.attest else {}

    cfg = arm_config(args.arm)
    prompt = load_ocr_prompt(cfg.toml)
    shape = request_shape(cfg.toml, prompt=prompt)
    ctx = PilotCtx(
        config=cfg,
        llm=RecordingLLM(LLMClient(cfg, purpose=gateway_ledger.PURPOSE_EVAL)),
        heartbeat=None,
    )

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    endpoints = ["km-ocr"] if args.arm == "incumbent" else [shape["hybrid_dots_model"], "km-ocr"]
    log = open_raw_log(
        out,
        probe=f"oi11-pilot-{args.arm}",
        endpoints=endpoints,
        resume=bool(args.resume),
        pack=", ".join(
            str(p.relative_to(REPO_ROOT)) if p.is_relative_to(REPO_ROOT) else str(p)
            for p in pages_paths
        ),
        trust_label="none (report-only pilot; no silver on SET-K/T/F)",
        load_note=f"width {int(args.width)}: pages fanned out to the dispatcher's per-engine cap",
    )
    started = _utc()
    if not any(r.get("kind") == "pilot_header" for r in log.rows):
        log.append(
            {
                "kind": "pilot_header",
                "arm": args.arm,
                "set": "+".join(r["set"] for r in set_records),
                "sets": set_records,
                "set_sha256": (set_records[0]["sha256"] if len(set_records) == 1 else None),
                "request_shape": shape,
                "width": int(args.width),
                "n_requested": len(rows),
                "started_utc": started,
                "allow_scored": bool(args.allow_scored),
                "quantization_attested": quant,
            }
        )

    prior = {}
    prior_path = out / "summary.json"
    if args.resume and prior_path.exists():
        try:
            prior = json.loads(prior_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - a corrupt summary is not a reason to lose the leg
            prior = {}
    before_block = _attest(out, "before") if args.attest else {}
    before = before_block.get("records", {}) if args.attest else {}
    t0 = time.monotonic()
    self_load(
        rows,
        lambda row: transcribe_one(row, ctx, prompt, arm=args.arm),
        width=int(args.width),
        log=log,
        unit_id=lambda r: str(r["page_id"]),
    )
    wall_s = time.monotonic() - t0
    after_block = _attest(out, "after") if args.attest else {}
    after = after_block.get("records", {}) if args.attest else {}
    moved, moved_detail = identity_moved(before, after) if args.attest else (None, {})

    # MAJOR 1: RawLog keeps an errored unit's row and retries it on --resume, so the log can
    # hold two rows for one page. Every count reads the LAST row per unit; the superseded rows
    # survive as their own keys so "any transport error, ever" stays computable.
    page_rows, superseded = collapse_by_unit([r for r in log.rows if r.get("unit_id")])
    errors = [r for r in page_rows if r.get("error")]
    invocations = int(prior.get("invocations") or 0) + 1
    wall_s_total = float(prior.get("wall_s_total") or 0.0) + wall_s
    summary = {
        "arm": args.arm,
        "set": "+".join(r["set"] for r in set_records),
        "sets": set_records,
        "n_requested": len(rows),
        "n_done": len([r for r in page_rows if not r.get("error")]),
        "n_errors": len(errors),
        "n_errors_transport": len([r for r in errors if r.get("error_kind") == "transport"]),
        "n_errors_content": len([r for r in errors if r.get("error_kind") == "content"]),
        "n_errors_unclassified": len(
            [r for r in errors if r.get("error_kind") not in ("transport", "content")]
        ),
        "errors_transport_ever": ever_error_units(
            page_rows, superseded, ("transport", "unclassified")
        ),
        "errors_content_ever": ever_error_units(page_rows, superseded, ("content",)),
        "resumed_after_error": sorted(
            unit for unit, rows in superseded.items() if any(r.get("error") for r in rows)
        ),
        "units_recorded": len(page_rows),
        "units_failed": len(errors),
        "units_superseded_by_resume": sum(len(v) for v in superseded.values()),
        "width": int(args.width),
        "started_utc": prior.get("started_utc") or started,
        "started_utc_this_invocation": started,
        "ended_utc": _utc(),
        "wall_s": wall_s,
        "wall_s_total": wall_s_total,
        "invocations": invocations,
        "resumed": invocations > 1,
        "identity_moved": moved,
        "identity_detail": moved_detail,
        "attest_rc_before": before_block.get("rc") if args.attest else None,
        "attest_rc_after": after_block.get("rc") if args.attest else None,
        "request_shape": shape,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    log.close()
    print(json.dumps({k: summary[k] for k in ("arm", "set", "n_done", "n_errors", "wall_s")}))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ocr_bakeoff.pilot", description=__doc__)
    ap.add_argument("--arm", required=True, choices=list(ARMS))
    ap.add_argument(
        "--pages",
        action="append",
        required=True,
        help="a pre-registered page-set jsonl; repeat for a UNION run (rows dedupe by page_id)",
    )
    ap.add_argument("--out", required=True)
    ap.add_argument("--width", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument(
        "--page-id",
        action="append",
        default=None,
        help="restrict the registered set(s) to these page_ids (C0 confirmation); a missing id refuses",
    )
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--attest", action="store_true")
    ap.add_argument(
        "--allow-scored",
        action="store_true",
        help="run the candidate arm over SCORED pages (never used in this window)",
    )
    args = ap.parse_args(argv)
    refusal = preflight_all(args.arm, [Path(p) for p in args.pages], allow_scored=args.allow_scored)
    if refusal:
        print(f"REFUSE: {refusal}", file=sys.stderr)
        return 2
    return run_leg(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
