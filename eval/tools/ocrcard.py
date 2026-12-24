"""OCRCARD — the OI-646 OCR-confidence survey tool (session 130, lane OCRBUILD; plan eval/reports/session-130/ocrcard/PLAN.txt
r4 build row B1; owner rulings R-130-4, R-130-10, R-130-15). ZERO model calls: the raters are Claude Code subagents the
CONTROLLER dispatches (runline 05-raters.sh); this tool only builds their blind inputs, meters every dispatch, checks and
resolves their outputs and scores them by the REGISTERED rule ``ocrcard_table`` (moved verbatim from the reviewed probe, sha
pinned in the PREREG). Production ``km`` is read ONLY inside ``BEGIN READ ONLY`` + ``SET LOCAL statement_timeout = '30s'``
(documents / claims / doc_regions by the doc-id index), asserting ``current_database() = 'km'``; nothing is ever written to it.

Subcommands (the runlines under eval/reports/session-130/ocrcard/runlines/ call them):
  verify-pins   --prereg P                       every PIN sha and PARAM of the PREREG holds at this checkout (exit 3 if not)
  verify-rows   --legs L,.. <frozen files>       every pinned page / claim / planted row of the named legs still holds on
                                                 the live store (exit 3 on any moved row; lines carry row indexes, no ids)
  build         --leg pilot|sitting --run-root R <frozen files> --prereg P
                                                 page-image tiles + rater batch files under R/blind/<pack>/ (no claim id,
                                                 document id, language, band or confidence on any tile or batch) and the
                                                 key under R/key/<pack>.json; refuses unless every frozen input matches
                                                 its PREREG pin (exit 3)
  paths         --run-root R --leg L --batch NN --role X   the three paths a dispatch names (rubric, batch, output)
  admit         --meter M --cap 150 --pilot-cap 42 --leg L --batch NN --role X
                                                 appends ONE `check` line BEFORE a dispatch; prints ADMITTED / REFUSED; a
                                                 refusal LATCHES its scope (the pilot cap latches the pilot legs, the hard
                                                 cap latches everything); r6: [--admitted-log L ...] refuses a meter
                                                 behind the 03-admit logs (deleted / truncated), [--closed-copy C]
                                                 refuses every leg once 06-close has copied the meter and closed the run
  frozen-record --plan P --review R              the FROZEN line 01-freeze.sh writes (plan + review sha256 bound)
  frozen-check  --record F --plan P              exit 0 only if F's FROZEN line binds the CURRENT plan and review bytes
  check         --leg L --run-root R             every rater output schema-valid, every batch item rated exactly once
  resolve       --leg L --run-root R             A = B -> label; else PENDING-C (writes the C batch of split items only);
                                                 majority of three, three-way -> UNVERIFIABLE
  score         --leg L --run-root R --prereg P  pilot: SCREEN + catch by kind / language + native verbatim split + tile
                                                 UNVERIFIABLE + TILE EDGE + the whole card rule on the pilot pack (the
                                                 re-fold keys); pilot-rerun: + item agreement with P1 (RERUN);
                                                 sitting: card_verdict + the descriptive table. Deterministic JSON.
  native-verbatim <frozen native files>          per native page: claims whose value is verbatim in their own canonical
                                                 span (the r3 MAJOR-1 re-fold subset; counts only)
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import math
import os
import random
import re
import secrets
import struct
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if str(Path(__file__).resolve().parent) not in sys.path:  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402
import ocrcard_table as tb  # noqa: E402
from ocrcard_render import norm, render  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
PACK_DIR = REPO / "eval" / "packs" / "ocrcard"
PREREG_PATH = PACK_DIR / "PREREG-ocrcard-v1.txt"
RUBRIC_PATH = (
    PACK_DIR / "rubric-ocrcard-v1.2.md"
)  # r6: R-MINOR-A's narrowed SCOPE / MODALITY clause
JUDGE_TEMPLATE = PACK_DIR / "ocrcard-judge.agent-template.md"
ADJ_TEMPLATE = PACK_DIR / "ocrcard-adjudicator.agent-template.md"
DERIVED = Path("/srv/km/derived")
RAW = Path("/srv/km/raw")

SEED = 1304
K = 10
PILOT_CALL_CAP = 42
CALL_CAP = 150
PAGE_W = 2280
TILE_W = 1200
TILE_H = 1500
OVERLAP = 120
BATCH_PAGES = 3
NATIVE_DPI = 200  # [ocr].dpi default: native pages are rendered at the OCR raster scale
MIN_RASTER_SIDE = 1000
MIN_DISTINCT = 3
SCREEN_MIN_VERIFIABLE = 45
SCREEN_FLOOR = tb.SENS_FLOOR
RERUN_FLOOR = 0.85
RERATE_ALLOWANCE = 6  # owner ruling R-130-16: named re-rates only, pilot hard max 42 + 6 = 48
#: r6b (Fable OCRCARD r6 MAJOR-2): a native page is a SCANNED page with an OCR text layer when an image covers at least this
#: share of the page under a non-empty text layer; such a page leaves the native gate POPULATION (report-only there)
SCAN_LAYER_AREA = 0.6
EDGE_MARGIN_PX = 150
EDGE_MIN = 10
EDGE_GAP = 0.20
NATIVE_T_PILOT_NOTE = "report-only count on the pilot's native claims (0.05 of 30 = 1.5 claims), not a pilot gate (r3 MAJOR-1 / NIT-4)"

GRADES = ("CORRECT", "INCORRECT", "UNVERIFIABLE")
KINDS = ("TRANSCRIPTION", "INTERPRETATION", "OTHER")
CODE = {"CORRECT": 0, "INCORRECT": 1, "UNVERIFIABLE": 2}
DISPATCH_LEGS = ("pilot", "pilot-rerun", "sitting")
PILOT_LEGS = ("pilot", "pilot-rerun")
METER_LEGS = (
    *DISPATCH_LEGS,
    "probe",
)  # r1 MINOR-3: the confinement probes are metered (hard cap only)
RERATE_REASONS = ("malformed", "postcheck-failed")
ROLES = ("A", "B", "C")
PACK_OF = {"pilot": "pilot", "pilot-rerun": "pilot", "sitting": "sitting"}
ROW_LEGS = {"pilot": ("pilot", "pilot-native"), "sitting": ("sitting", "sitting-native")}
ALL_ROW_LEGS = ("sitting", "sitting-native", "pilot", "pilot-native")
NATIVE_ROW_LEGS = ("sitting-native", "pilot-native")
_BATCH = re.compile(r"^\d{2}$")
_WSKEY = re.compile(r"[\W_]+")
_D = re.compile(r"\d")
FENCE_OPEN = re.compile(r"^```figure-text[^\n]*$", re.M)
FENCE_CLOSE = re.compile(r"^```\s*$", re.M)
PARAMS = {
    "seed": SEED,
    "k": K,
    "pilot_call_cap": PILOT_CALL_CAP,
    "call_cap": CALL_CAP,
    "page_w": PAGE_W,
    "tile_w": TILE_W,
    "tile_h": TILE_H,
    "overlap": OVERLAP,
    "batch_pages": BATCH_PAGES,
    "native_dpi": NATIVE_DPI,
    "screen_min_verifiable": SCREEN_MIN_VERIFIABLE,
    "rerun_floor": RERUN_FLOOR,
    "edge_margin_px": EDGE_MARGIN_PX,
    "rerate_allowance": RERATE_ALLOWANCE,
    "scan_layer_area": SCAN_LAYER_AREA,
}


class Refused(Exception):
    """A mechanical refusal with its runline exit code."""

    def __init__(self, msg: str, code: int = 3) -> None:
        super().__init__(msg)
        self.code = code


def sha256_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def band_of(conf: float | None) -> str:
    """The plan's bands, as the frame probe p01 assigns them."""
    if conf is None:
        return "none"
    if conf > 0.9:
        return "high"
    if 0.5 < conf < 0.9:
        return "low"
    return "le050" if conf <= 0.5 else "eq090"


def vkey(s: object) -> str:
    """The C3 reference readers' comparison key (p11 ``key``): NFC, markdown-stripped, casefolded, no punctuation."""
    return _WSKEY.sub("", norm(s).casefold())


def _utc() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _jsonl(p: Path | None) -> list[dict[str, Any]]:
    if p is None:
        return []
    return [json.loads(x) for x in Path(p).read_text().splitlines() if x.strip()]


# =================================================================================================== the meter (03-admit)
def _check_dispatch(leg: str, batch: str, role: str, legs: tuple[str, ...] = DISPATCH_LEGS) -> None:
    if leg not in legs:
        raise Refused(f"unknown leg {leg!r}", 2)
    if not _BATCH.match(batch):
        raise Refused(f"batch must be two digits, got {batch!r}", 2)
    if role not in ROLES:
        raise Refused(f"unknown role {role!r}", 2)


def admit(
    meter: Path,
    *,
    cap: int,
    pilot_cap: int,
    leg: str,
    batch: str,
    role: str,
    now: str,
    rerate: str | None = None,
    evidence: str | None = None,
    rerate_allowance: int = RERATE_ALLOWANCE,
    admitted_logs: Iterable[Path] = (),
    closed_copy: Path | None = None,
) -> str:
    """Append ONE line to the meter BEFORE a dispatch and return ADMITTED / REFUSED. A `check` line is an admitted
    dispatch; a `refused` line latches its scope: ``pilot`` (the pilot cap — no later plain pilot / pilot-rerun admission),
    ``rerate`` (the re-rate allowance) or ``all`` (the hard cap — no later admission of any leg). A crashed dispatch
    over-counts, never under-counts.

    Leg ``probe`` (r1 MINOR-3): the confinement-probe dispatches, counted toward the hard cap only.
    ``rerate`` (owner ruling R-130-16): a NAMED re-rate of a pilot batch whose output was malformed or whose wave post-check
    failed — ``evidence`` is ``rerate_evidence``'s description of that failure and the batch must have been admitted
    before; up to ``rerate_allowance`` (6) such admissions beyond the planned 42 (pilot hard max 48); never a top-up: a
    plain pilot admission past 42 stays refused.

    r6 (Fable OCRBUILD branch review r2 MAJOR-1): the meter of record must never restart the hard cap. ``closed_copy`` is
    06-close's copy of the meter — once it exists the run is CLOSED and every leg refuses (exit 4). ``admitted_logs`` are the
    03-admit logs (one ``ADMITTED`` line per admitted dispatch, written AFTER the meter line): a meter with fewer ``check``
    lines than they hold ADMITTED lines was deleted or truncated, and admit refuses (exit 4) without writing anything."""
    _check_dispatch(leg, batch, role, METER_LEGS)
    if closed_copy is not None and Path(closed_copy).exists():
        raise Refused(
            f"the run is closed ({closed_copy} exists: 06-close copied the meter and deleted the run root)",
            4,
        )
    lines = _jsonl(meter) if Path(meter).exists() else []
    checks = [x for x in lines if x["event"] == "check"]
    logged = sum(
        ln.startswith("ADMITTED")
        for lp in admitted_logs
        if Path(lp).is_file()
        for ln in Path(lp).read_text(encoding="utf-8").splitlines()
    )
    if logged > len(checks):
        raise Refused(
            f"the meter of record is behind the admission logs ({len(checks)} check lines < {logged} ADMITTED log lines):"
            " it was deleted or truncated — restore it before any admission; nothing admitted",
            4,
        )
    if rerate is not None:
        if rerate not in RERATE_REASONS:
            raise Refused(f"a re-rate must name its reason, one of {RERATE_REASONS}", 2)
        if leg not in PILOT_LEGS:
            raise Refused("no re-rate allowance is ruled outside the pilot legs (R-130-16)", 2)
        if not evidence:
            raise Refused("a re-rate needs the evidence of the named failure (rerate_evidence)", 2)
        if not any((x["leg"], x["batch"], x["role"]) == (leg, batch, role) for x in checks):
            raise Refused(
                f"leg {leg} batch {batch} role {role} was never admitted: nothing to re-rate", 2
            )
    n_all = len(checks)
    n_rerate = sum(bool(x.get("rerate")) for x in checks)
    n_pilot = sum(x["leg"] in PILOT_LEGS and not x.get("rerate") for x in checks)
    latched = {x["scope"] for x in lines if x["event"] == "refused"}
    pilotish = leg in PILOT_LEGS
    why = None
    scope = None
    if "all" in latched:
        why, scope = f"hard cap {cap} latched", "all"
    elif n_all >= cap:
        why, scope = f"hard cap {cap} reached ({n_all} admitted)", "all"
    elif rerate is not None:
        if "rerate" in latched:
            why, scope = f"re-rate allowance {rerate_allowance} latched", "rerate"
        elif n_rerate >= rerate_allowance:
            why, scope = (
                f"re-rate allowance {rerate_allowance} reached (pilot hard max {pilot_cap + rerate_allowance})",
                "rerate",
            )
    elif pilotish and "pilot" in latched:
        why, scope = f"pilot cap {pilot_cap} latched", "pilot"
    elif pilotish and n_pilot >= pilot_cap:
        why, scope = f"pilot cap {pilot_cap} reached ({n_pilot} pilot admitted)", "pilot"
    rec: dict[str, Any] = {
        "event": "refused" if why else "check",
        "leg": leg,
        "batch": batch,
        "role": role,
        "utc": now,
    }
    if rerate is not None:
        rec["rerate"] = rerate
        rec["evidence"] = evidence
    if why:
        rec["scope"] = scope
        rec["why"] = why
    else:
        rec["n"] = n_all + 1
        rec["n_pilot"] = n_pilot + (1 if pilotish and rerate is None else 0)
        rec["n_rerate"] = n_rerate + (1 if rerate is not None else 0)
    with Path(meter).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")
    if why:
        return f"REFUSED: {why}; leg {leg} batch {batch} role {role} (latched: {scope})"
    if rerate is not None:
        return (
            f"ADMITTED re-rate {rec['n_rerate']} of {rerate_allowance} ({evidence}); check {n_all + 1} of hard"
            f" cap {cap}; leg {leg} batch {batch} role {role}"
        )
    return (
        f"ADMITTED check {n_all + 1} of hard cap {cap} (pilot {rec['n_pilot']} of {pilot_cap}); "
        f"leg {leg} batch {batch} role {role}"
    )


def rerate_evidence(
    run_root: Path,
    leg: str,
    nn: str,
    role: str,
    reason: str,
    postcheck_log: Path,
    meter: Path | None = None,
) -> str:
    """The NAMED failure a re-rate admission rests on (R-130-16): ``malformed`` — that batch's output for that role is missing
    or fails the closed schema now; ``postcheck-failed`` — a FAILED wave-post line of that leg lists that member. Anything
    else refuses (exit 2): a valid output, a passed wave, an unknown reason.

    r6 (Fable OCRBUILD branch review r2 MINOR-B): postcheck-failed evidence is CONSUMED — each FAILED wave line licenses
    each member it lists ONCE: a wave whose re-rate of this member already sits in ``meter`` (a check line with
    rerate=postcheck-failed and that wave's evidence) is skipped; with every listed wave consumed the re-rate refuses."""
    _check_dispatch(leg, nn, role)
    if reason == "malformed":
        if not _batch_path(run_root, leg, nn, role).is_file():
            raise Refused(f"no batch file for leg {leg} batch {nn} role {role}", 2)
        labs, pr = _read_output(run_root, leg, nn, role)
        if labs is not None:
            raise Refused("that output is VALID: not a failed batch, no re-rate", 2)
        return "malformed: " + "; ".join(pr)
    if reason == "postcheck-failed":
        log = Path(postcheck_log)
        used = {
            x.get("evidence")
            for x in (_jsonl(meter) if meter is not None and Path(meter).exists() else [])
            if x["event"] == "check"
            and x.get("rerate") == "postcheck-failed"
            and (x["leg"], x["batch"], x["role"]) == (leg, nn, role)
        }
        listed = 0
        for ln in log.read_text(encoding="utf-8").splitlines() if log.is_file() else []:
            parts = ln.split()
            if len(parts) > 3 and parts[0] == "WAVE-POST" and parts[2] == leg and "FAILED" in ln:
                if f"{nn}:{role}" in parts:
                    listed += 1
                    ev = f"postcheck-failed: wave {parts[1]}"
                    if ev not in used:
                        return ev
        if listed:
            raise Refused(
                f"every FAILED wave line naming this member ({listed}) has already licensed its re-rate",
                2,
            )
        raise Refused("no FAILED wave-post line of that leg names this member", 2)
    raise Refused(f"a re-rate must name its reason, one of {RERATE_REASONS}", 2)


# =================================================================================================== FROZEN latch (r3 MINOR-2)
def _review_binding(review: Path, plan: Path) -> str:
    """r1 branch review MAJOR-1: the review must be a test-card review OF THIS PLAN — its `PLAN:` names this plan's path and
    its `PLAN_SHA256:` equals the plan's current bytes (exit 4 otherwise, a non-review file included)."""
    rp = Path(review)
    if not rp.is_file():
        raise Refused("the review file does not exist", 4)
    named = sha = None
    for ln in rp.read_text(encoding="utf-8", errors="replace").splitlines():
        if named is None and ln.startswith("PLAN: "):
            named = ln[len("PLAN: ") :].strip()
        elif sha is None and ln.startswith("PLAN_SHA256: "):
            sha = ln[len("PLAN_SHA256: ") :].strip()
    if named is None or sha is None:
        raise Refused(
            "the review file is not a test-card review (no PLAN: / PLAN_SHA256: lines)", 4
        )
    if sha != sha256_file(plan):
        raise Refused(
            "the review is bound to a different plan sha (a review of another plan version)", 4
        )
    np_ = Path(named)
    if not np_.is_absolute():
        np_ = REPO / np_
    if np_.resolve() != Path(plan).resolve():
        raise Refused("the review names another plan path", 4)
    return sha


def frozen_record_line(plan: Path, review: Path) -> str:
    _review_binding(review, plan)
    return f"FROZEN: plan {sha256_file(plan)} review {review} {sha256_file(review)}"


def frozen_check(record: Path, plan: Path) -> str:
    """The sitting's admission gate: the FIRST line of 01-freeze's record must bind the CURRENT plan bytes and the CURRENT
    bytes of the review it names, and that review must be a review OF this plan (its PLAN: / PLAN_SHA256: lines; r1 MAJOR-1).
    A bare r3-shaped line, a stale plan, an edited review, a non-review file or another plan's review refuses (exit 4)."""
    if not Path(record).is_file():
        raise Refused("no FROZEN record (01-freeze.sh has not passed on this plan)", 4)
    lines = Path(record).read_text(encoding="utf-8").splitlines()
    m = re.match(
        r"^FROZEN: plan ([0-9a-f]{64}) review (\S+) ([0-9a-f]{64})$", lines[0] if lines else ""
    )
    if not m:
        raise Refused("the record's first line is not a plan-bound FROZEN line", 4)
    plan_sha, review_path, review_sha = m.groups()
    if sha256_file(plan) != plan_sha:
        raise Refused(
            "the FROZEN record binds a different plan sha (plan edited after the freeze)", 4
        )
    rp = Path(review_path)
    if not rp.is_absolute():
        rp = REPO / rp
    if not rp.is_file() or sha256_file(rp) != review_sha:
        raise Refused("the FROZEN record's review file is missing or its bytes moved", 4)
    _review_binding(rp, plan)
    return f"FROZEN-OK plan {plan_sha[:12]} review {review_sha[:12]}"


# =================================================================================================== PREREG pins
def verify_pins(prereg: Path, repo: Path = REPO) -> tuple[list[str], list[str]]:
    """Every `PIN <repo-relative path> <sha256>` line holds and every `PARAM <name> <value>` equals the tool's constant."""
    ok: list[str] = []
    problems: list[str] = []
    for ln in Path(prereg).read_text(encoding="utf-8").splitlines():
        parts = ln.split()
        if len(parts) == 3 and parts[0] == "PIN":
            p = repo / parts[1]
            got = sha256_file(p) if p.is_file() else "missing"
            (ok if got == parts[2] else problems).append(
                f"PIN-{'OK' if got == parts[2] else 'MOVED'} {parts[1]}"
            )
        elif len(parts) == 3 and parts[0] == "PARAM":
            want = PARAMS.get(parts[1])
            good = want is not None and str(want) == parts[2]
            (ok if good else problems).append(
                f"PARAM-{'OK' if good else 'MOVED'} {parts[1]} {parts[2]}"
            )
    if not ok and not problems:
        problems.append("no PIN / PARAM lines")
    return ok, problems


def pinned_sha(prereg: Path, rel: str) -> str | None:
    for ln in Path(prereg).read_text(encoding="utf-8").splitlines():
        parts = ln.split()
        if len(parts) == 3 and parts[0] == "PIN" and parts[1] == rel:
            return parts[2]
    return None


def input_pin_problems(prereg: Path, files: Iterable[Path]) -> list[str]:
    """Each frozen input handed to ``build`` must be byte-equal to the PREREG pin of the committed file of that name."""
    pins = {}
    for ln in Path(prereg).read_text(encoding="utf-8").splitlines():
        parts = ln.split()
        if len(parts) == 3 and parts[0] == "PIN":
            pins[Path(parts[1]).name] = parts[2]
    out = []
    for f in files:
        want = pins.get(Path(f).name)
        if want is None:
            out.append(f"input {Path(f).name} has no PREREG pin")
        elif sha256_file(f) != want:
            out.append(f"input {Path(f).name} differs from its PREREG pin")
    return out


# =================================================================================================== frozen rows + live store
@dataclass
class Frozen:
    pages: dict[str, list[dict[str, Any]]]
    claims: dict[str, list[dict[str, Any]]]
    planted: list[dict[str, Any]]


def load_frozen(
    *,
    draw: Path | None = None,
    claims: Path | None = None,
    native: Path | None = None,
    native_claims: Path | None = None,
    pilot: Path | None = None,
    pilot_claims: Path | None = None,
    planted: Path | None = None,
) -> Frozen:
    pages: dict[str, list[dict[str, Any]]] = {k: [] for k in ALL_ROW_LEGS}
    cl: dict[str, list[dict[str, Any]]] = {k: [] for k in ALL_ROW_LEGS}
    for r in _jsonl(draw):
        pages["sitting"].append({k: r[k] for k in ("doc_id", "page", "band", "lang", "route")})
    for r in _jsonl(native):
        pages["sitting-native"].append(
            {**{k: r[k] for k in ("doc_id", "page", "lang")}, "band": "native", "route": "native"}
        )
    for r in _jsonl(pilot):
        leg = "pilot-native" if r["band"] == "native" else "pilot"
        pages[leg].append({k: r[k] for k in ("doc_id", "page", "band", "lang", "route")})
    for r in _jsonl(claims):
        cl["sitting"].append(r)
    for r in _jsonl(native_claims):
        cl["sitting-native"].append({**r, "band": "native"})
    for r in _jsonl(pilot_claims):
        cl["pilot-native" if r["band"] == "native" else "pilot"].append(r)
    return Frozen(pages=pages, claims=cl, planted=_jsonl(planted))


@dataclass
class Store:
    """What the live store says about the pinned rows (built by ``load_store``; tests construct it directly)."""

    docs: dict[str, dict[str, Any]]
    claims: dict[str, dict[str, Any]]
    pagetext: dict[tuple[str, int], dict[str, Any]]
    raster_min_side: dict[tuple[str, int], int]
    held: set[tuple[str, int]]
    raw_present: dict[str, bool]
    canon: dict[str, str]
    page_span: dict[tuple[str, int], tuple[int, int]]
    _by_page: dict[tuple[str, int], list[dict[str, Any]]] = field(default_factory=dict, repr=False)
    #: r6b: per NATIVE page, the pre-registered scanned-text-layer predicate (``text_layer_scan``) on the raw PDF page
    scan_layer: dict[tuple[str, int], bool] = field(default_factory=dict)

    def page_claims(self, doc: str, page: int) -> list[dict[str, Any]]:
        """Live single-page body claims (outside figure-text fences) of a page, by claim id."""
        return sorted(
            (
                c
                for c in self.claims.values()
                if c["doc_id"] == doc
                and c["live"]
                and c["page0"] == page == c["page1"]
                and not c["in_fence"]
            ),
            key=lambda c: c["claim_id"],
        )


def figure_fences(text: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    pos = 0
    while True:
        m = FENCE_OPEN.search(text, pos)
        if not m:
            return out
        c = FENCE_CLOSE.search(text, m.end())
        end = c.end() if c else len(text)
        out.append((m.start(), end))
        pos = end


def png_min_side(p: Path) -> int:
    if not p.is_file():
        return 0
    with p.open("rb") as fh:
        head = fh.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return 0
    w, h = struct.unpack(">II", head[16:24])
    return int(min(w, h))


def _dsn() -> str:
    url = os.environ.get("KM_DATABASE_URL")
    if not url:
        for line in Path("/etc/km/env").read_text().splitlines():
            if line.startswith("KM_DATABASE_URL="):
                url = line.split("=", 1)[1].strip().strip('"')
    if not url:
        raise Refused("no KM_DATABASE_URL", 2)
    return url.replace("postgresql+psycopg://", "postgresql://")


def raw_path(sha: str, ext: str, raw: Path = RAW) -> Path:
    return raw / sha[:2] / f"{sha}.{ext}"


def load_store(
    frozen: Frozen, legs: Iterable[str], derived: Path = DERIVED, raw: Path = RAW
) -> Store:
    """READ ONLY: the pinned documents' rows on production km + their on-disk artefacts (pagetext, spanmap, canon, raster)."""
    import psycopg

    from km.common.spanmap import read_canon_text, read_spanmap

    legs = list(legs)
    wanted = {(r["doc_id"], r["page"]) for leg in legs for r in frozen.pages[leg]}
    wanted |= {(r["doc_id"], r["page"]) for leg in legs for r in frozen.claims[leg]}
    wanted |= {(r["doc_id"], r["page"]) for r in frozen.planted if r["leg"] in legs}
    doc_ids = sorted({d for d, _p in wanted})
    with psycopg.connect(_dsn()) as conn:
        conn.execute("BEGIN READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '30s'")
        row = conn.execute("SELECT current_database()").fetchone()
        if row is None or row[0] != "km":
            raise Refused(f"the pinned rows live on km, not {row[0] if row else None!r}", 2)
        docs = {
            d: {"sha256": s, "status": st, "ext": e}
            for d, s, st, e in conn.execute(
                "SELECT doc_id::text, sha256, status::text, ext FROM km.documents WHERE doc_id = ANY(%s::uuid[])",
                (doc_ids,),
            ).fetchall()
        }
        cur = conn.execute(
            "SELECT claim_id, doc_id::text, char_start, char_end, entity_surface, attribute_surface, value_raw,"
            " value_type::text, polarity::text, modality::text, scope, superseded_by IS NULL"
            " FROM km.claims WHERE doc_id = ANY(%s::uuid[])",
            (doc_ids,),
        )
        crow = cur.fetchall()
        regions = conn.execute(
            "SELECT doc_id::text, page_start, page_end FROM km.doc_regions"
            " WHERE doc_id = ANY(%s::uuid[]) AND quarantine_code IS NOT NULL",
            (doc_ids,),
        ).fetchall()
        conn.execute("ROLLBACK")
    canon: dict[str, str] = {}
    spans: dict[tuple[str, int], tuple[int, int]] = {}
    maps: dict[str, Any] = {}
    fences: dict[str, list[tuple[int, int]]] = {}
    for d, meta in docs.items():
        try:
            sm = read_spanmap(derived, meta["sha256"])
            canon[d] = read_canon_text(derived, meta["sha256"])
        except FileNotFoundError:
            continue
        maps[d] = sm
        fences[d] = figure_fences(canon[d])
        for s in sm.segments:
            a, b = spans.get((d, s.page), (s.canon_start, s.canon_end))
            spans[(d, s.page)] = (min(a, s.canon_start), max(b, s.canon_end))
    claims: dict[str, dict[str, Any]] = {}
    for cid, d, cs, ce, es, at, vr, vt, pol, mod, scope, live in crow:
        sm = maps.get(d)
        p0 = p1 = None
        if sm is not None:
            try:
                p0 = sm.resolve(cs)[0]
                p1 = sm.resolve(max(cs, ce - 1))[0]
            except ValueError:
                p0 = p1 = None
        claims[cid] = {
            "claim_id": cid,
            "doc_id": d,
            "char_start": cs,
            "char_end": ce,
            "entity_surface": es,
            "attribute_surface": at,
            "value_raw": vr,
            "value_type": vt,
            "polarity": pol,
            "modality": mod,
            "scope": scope,
            "live": bool(live),
            "page0": p0,
            "page1": p1,
            "in_fence": any(f0 <= cs < f1 for f0, f1 in fences.get(d, [])),
        }
    held: set[tuple[str, int]] = set()
    for d, ps, pe in regions:
        for dd, pp in wanted:
            if dd == d and (ps is None or ps <= pp <= (pe if pe is not None else ps)):
                held.add((dd, pp))
    pagetext: dict[tuple[str, int], dict[str, Any]] = {}
    rmin: dict[tuple[str, int], int] = {}
    for d, p in wanted:
        meta = docs.get(d)
        if meta is None:
            continue
        f = derived / "pagetext" / meta["sha256"] / f"{p:04d}.json"
        if f.is_file():
            o = json.loads(f.read_text())
            pagetext[(d, p)] = {k: o.get(k) for k in ("source", "ocr_conf", "hybrid_route")}
        rmin[(d, p)] = png_min_side(derived / "pages" / meta["sha256"] / f"{p:04d}.png")
    raw_ok = {d: raw_path(m["sha256"], m["ext"], raw).is_file() for d, m in docs.items()}
    scan: dict[tuple[str, int], bool] = {}
    native_pages = {
        (r["doc_id"], r["page"])
        for leg in legs
        if leg in NATIVE_ROW_LEGS
        for r in frozen.pages[leg]
    }
    for d, p in sorted(native_pages):
        meta = docs.get(d)
        if meta is None or str(meta["ext"]).lower() != "pdf":
            continue
        rp = raw_path(meta["sha256"], meta["ext"], raw)
        if rp.is_file():
            import pymupdf

            with pymupdf.open(str(rp)) as pdf:
                scan[(d, p)] = text_layer_scan(pdf[p - 1])
    return Store(
        docs=docs,
        claims=claims,
        pagetext=pagetext,
        raster_min_side=rmin,
        held=held,
        raw_present=raw_ok,
        canon=canon,
        page_span=spans,
        scan_layer=scan,
    )


def text_layer_scan(page: Any) -> bool:
    """r6b (Fable OCRCARD r6 MAJOR-2), pre-registered: True when the PDF page carries an image covering >= SCAN_LAYER_AREA of
    the page UNDER a non-empty text layer — a SCANNED page with a machine OCR text layer, where a claim verbatim in its own
    canonical span is verbatim in that machine layer (not in the printed glyphs), so a TRANSCRIPTION tag there may be a
    CORRECT judge reading. Such pages leave the native gross guard's population (report-only on them)."""
    from km.common.mupdf import page_image_info, page_text, rect_area

    area = rect_area(page.rect)
    big = any(
        (b[2] - b[0]) * (b[3] - b[1]) >= SCAN_LAYER_AREA * area
        for info in page_image_info(page)
        for b in [info["bbox"]]
    )
    return bool(big and page_text(page).strip())


def _distinct(store: Store, doc: str, page: int) -> int:
    return len({render(c) for c in store.page_claims(doc, page)})


def _claim_problem(store: Store, cid: str, doc: str, page: int) -> str | None:
    c = store.claims.get(cid)
    if c is None:
        return "claim no longer exists"
    if not c["live"]:
        return "claim superseded"
    if c["doc_id"] != doc:
        return "claim moved document"
    if c["page0"] != page or c["page1"] != page:
        return "claim no longer resolves (both ends) to its pinned page"
    if c["in_fence"]:
        return "claim now inside a figure-text fence"
    return None


def verify_rows(
    store: Store, frozen: Frozen, legs: Iterable[str]
) -> tuple[list[str], dict[str, dict[str, int]]]:
    """Every pinned row of the named legs re-verified against the live store (plan section 8, r2 MINOR-3)."""
    problems: list[str] = []
    counts: dict[str, dict[str, int]] = {}
    for leg in legs:
        if leg not in ALL_ROW_LEGS:
            raise Refused(f"unknown row leg {leg!r}", 2)
        native = leg in NATIVE_ROW_LEGS
        for i, r in enumerate(frozen.pages[leg]):
            d, p = r["doc_id"], r["page"]
            why: list[str] = []
            doc = store.docs.get(d)
            pt = store.pagetext.get((d, p)) or {}
            if doc is None or doc["status"] != "active":
                why.append("document not active")
            if (d, p) in store.held:
                why.append("page held by a quarantined region")
            if _distinct(store, d, p) < MIN_DISTINCT:
                why.append(f"fewer than {MIN_DISTINCT} distinct claims")
            if native:
                if pt.get("source") != "native":
                    why.append("page is no longer a native text-layer page")
                if doc is not None and (doc["ext"] != "pdf" or not store.raw_present.get(d)):
                    why.append("raw pdf missing")
            else:
                if pt.get("source") != "ocr":
                    why.append("page is no longer an OCR page")
                if band_of(pt.get("ocr_conf")) != r["band"]:
                    why.append("page left its pinned band")
                if (pt.get("hybrid_route") or "none") != r["route"]:
                    why.append("page route moved")
                if store.raster_min_side.get((d, p), 0) < MIN_RASTER_SIDE:
                    why.append(f"raster missing or under {MIN_RASTER_SIDE} px")
            problems += [f"MOVED {leg} page row {i}: {w}" for w in why]
        for i, r in enumerate(frozen.claims[leg]):
            w = _claim_problem(store, r["claim_id"], r["doc_id"], r["page"])
            if w:
                problems.append(f"MOVED {leg} claim row {i}: {w}")
        n_pl = 0
        for i, r in enumerate(frozen.planted):
            if r["leg"] != leg:
                continue
            n_pl += 1
            w = _claim_problem(store, r["claim_id"], r["doc_id"], r["page"])
            if w is None:
                c = store.claims[r["claim_id"]]
                v = str(c["value_raw"] or "")
                if r["kind"] == "DIGIT":
                    pos = int(r["pos"])
                    if not (0 <= pos < len(v) and v[pos].isdigit() and v[pos] != r["new"]):
                        w = "DIGIT recipe no longer applies (position is not a digit)"
                elif r["kind"] == "SWAP":
                    w = _claim_problem(store, r["other"], r["doc_id"], r["page"])
                    if w is None and vkey(store.claims[r["other"]]["value_raw"]) == vkey(v):
                        w = "SWAP donor value now equals the source value"
                    w = None if w is None else f"SWAP donor: {w}"
                elif r["kind"] == "POLARITY":
                    if str(c["polarity"]) not in ("affirms", "negates"):
                        w = "POLARITY recipe no longer applies"
                else:
                    w = "unknown planted kind"
            if w:
                problems.append(f"MOVED {leg} planted row {i}: {w}")
        counts[leg] = {
            "pages": len(frozen.pages[leg]),
            "claims": len(frozen.claims[leg]),
            "planted": n_pl,
        }
    return problems, counts


# =================================================================================================== items and tiles
def shown_for(planted: Mapping[str, Any], store: Store) -> dict[str, Any]:
    """The corrupted claim a rater is shown, rebuilt from the frozen id-only recipe (p11 ``corrupt``)."""
    c = dict(store.claims[planted["claim_id"]])
    v = str(c["value_raw"] or "")
    kind = planted["kind"]
    if kind == "DIGIT":
        pos = int(planted["pos"])
        c["value_raw"] = v[:pos] + str(planted["new"]) + v[pos + 1 :]
    elif kind == "SWAP":
        c["value_raw"] = store.claims[planted["other"]]["value_raw"]
    elif kind == "POLARITY":
        c["polarity"] = {"affirms": "negates", "negates": "affirms"}[str(c["polarity"])]
    else:
        raise Refused(f"unknown planted kind {kind!r}")
    return c


def _cuts(length: int, tile: int) -> list[tuple[int, int]]:
    if length <= tile:
        return [(0, length)]
    n = 1 + math.ceil((length - tile) / (tile - OVERLAP))
    starts = [i * (tile - OVERLAP) for i in range(n)]
    starts[-1] = length - tile  # the last tile sits flush with the page edge
    return [(s, s + tile) for s in starts]


def p07_n_tiles(w: int, h: int) -> int:
    """The tile count exactly as the reviewed planning probe p07 computes it."""
    scale = min(1.0, PAGE_W / w)

    def cuts(length: int, tile: int) -> int:
        return 1 if length <= tile else 1 + math.ceil((length - tile) / (tile - OVERLAP))

    return cuts(math.ceil(w * scale), TILE_W) * cuts(math.ceil(h * scale), TILE_H)


def tile_grid(w: int, h: int) -> tuple[int, int, list[tuple[int, int, int, int, int, int]]]:
    """Scale (never up) to width PAGE_W, then TILE_W x TILE_H tiles overlapping by OVERLAP: (sw, sh, boxes)."""
    scale = min(1.0, PAGE_W / w)
    sw, sh = math.ceil(w * scale), math.ceil(h * scale)
    boxes = []
    for r, (y0, y1) in enumerate(_cuts(sh, TILE_H)):
        for c, (x0, x1) in enumerate(_cuts(sw, TILE_W)):
            boxes.append((x0, y0, x1, y1, r, c))
    return sw, sh, boxes


def _edge(store: Store, claim: Mapping[str, Any], sh: int) -> bool:
    """TILE EDGE position proxy (no layout boxes persisted): the claim's canonical offset within its page, mapped to the
    scaled page height, lies within EDGE_MARGIN_PX of an internal horizontal tile boundary."""
    s0, s1 = store.page_span.get((claim["doc_id"], claim["page0"]), (0, 0))
    if s1 <= s0:
        return False
    y = (claim["char_start"] - s0) / (s1 - s0) * sh
    bounds = {b for y0, y1 in _cuts(sh, TILE_H) for b in (y0, y1)} - {0, sh}
    return any(abs(y - b) < EDGE_MARGIN_PX for b in bounds)


def _verbatim(store: Store, c: Mapping[str, Any]) -> bool:
    v = vkey(c["value_raw"])
    span = vkey(store.canon.get(c["doc_id"], "")[c["char_start"] : c["char_end"]])
    return bool(v) and v in span


def page_image(store: Store, leg: str, doc: str, page: int) -> Any:
    """The image the OCR read (OCR legs) or the native page rendered at the OCR raster scale (native legs)."""
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = 400_000_000
    sha = store.docs[doc]["sha256"]
    if leg in NATIVE_ROW_LEGS:
        import io

        import pymupdf

        from km.common.mupdf import page_pixmap

        with pymupdf.open(str(raw_path(sha, store.docs[doc]["ext"]))) as pdf:
            pix = page_pixmap(pdf[page - 1], dpi=NATIVE_DPI)
            return Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    return Image.open(DERIVED / "pages" / sha / f"{page:04d}.png").convert("RGB")


def placement_refusal(
    run_root: Path,
    repo: Path = REPO,
    *,
    allow_volatile: bool = False,
    volatile_root: Path | None = None,
) -> str | None:
    """The run root (blind + key) lies outside the repository, and outside the boot-emptied temp dir unless a dry run says
    so (``--allow-volatile``)."""
    r = Path(run_root).resolve()
    if r.is_relative_to(Path(repo).resolve()):
        return f"run root {r} lies inside the repository"
    tmp = Path(volatile_root or tempfile.gettempdir()).resolve()
    if r.is_relative_to(tmp) and not allow_volatile:
        return f"run root {r} lies under the volatile temp dir {tmp} (pass --allow-volatile for a dry run only)"
    return None


def _opaque(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in (SEED, *parts)).encode()).hexdigest()[:16]


def _mkdir700(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    p.chmod(0o700)
    return p


ImageFor = Callable[[Store, str, str, int], Any]


def build_pack(
    pack: str,
    frozen: Frozen,
    store: Store,
    run_root: Path,
    *,
    image_for: ImageFor = page_image,
    allow_volatile: bool = False,
    volatile_root: Path | None = None,
) -> dict[str, Any]:
    """Write the blind pack: tiles + per-(leg, role) batch files under run_root/blind/<pack>/, the key under
    run_root/key/<pack>.json. Returns counts only."""
    from PIL import Image

    if pack not in ROW_LEGS:
        raise Refused(f"unknown pack {pack!r}", 2)
    refusal = placement_refusal(
        run_root, allow_volatile=allow_volatile, volatile_root=volatile_root
    )
    if refusal:
        raise Refused(refusal, 2)
    blind = _mkdir700(Path(run_root) / "blind" / pack)
    keydir = _mkdir700(Path(run_root) / "key")
    tiles_dir = _mkdir700(blind / "tiles")
    pages: list[tuple[str, dict[str, Any]]] = [
        (leg, r) for leg in ROW_LEGS[pack] for r in frozen.pages[leg]
    ]
    items: dict[str, dict[str, Any]] = {}
    texts: dict[str, str] = {}
    page_tiles: dict[tuple[str, int], list[dict[str, Any]]] = {}
    max_tiles = 0
    for leg, r in pages:
        d, p = r["doc_id"], r["page"]
        im = image_for(store, leg, d, p)
        w, h = im.size
        sw, sh, boxes = tile_grid(w, h)
        if (sw, sh) != (w, h):
            im = im.resize((sw, sh), Image.Resampling.LANCZOS)
        tl = []
        for x0, y0, x1, y1, row, col in boxes:
            name = f"t{_opaque('tile', pack, d, p, row, col)}.png"
            im.crop((x0, y0, x1, y1)).save(tiles_dir / name, format="PNG")
            tl.append({"path": str((tiles_dir / name).resolve()), "row": row + 1, "col": col + 1})
        page_tiles[(d, p)] = tl
        max_tiles = max(max_tiles, len(tl))
        control = "native" if leg in NATIVE_ROW_LEGS else "genuine"
        for cr in frozen.claims[leg]:
            if (cr["doc_id"], cr["page"]) != (d, p):
                continue
            c = store.claims[cr["claim_id"]]
            iid = "i" + _opaque("item", pack, control, c["claim_id"])
            items[iid] = {
                "doc_id": d,
                "page": p,
                "band": r["band"],
                "lang": r["lang"],
                "route": r["route"],
                "leg": leg,
                "control": control,
                "kind": None,
                "claim_id": c["claim_id"],
                "edge": _edge(store, c, sh),
                "verbatim": _verbatim(store, c) if control == "native" else None,
                # r6b (MAJOR-2): the page's scanned-text-layer predicate (native items only)
                "scan_layer": bool(store.scan_layer.get((d, p), False))
                if control == "native"
                else None,
            }
            texts[iid] = render(c)
        for pr in frozen.planted:
            if pr["leg"] != leg or (pr["doc_id"], pr["page"]) != (d, p):
                continue
            c = store.claims[pr["claim_id"]]
            iid = "i" + _opaque("item", pack, "planted", c["claim_id"], pr["kind"])
            items[iid] = {
                "doc_id": d,
                "page": p,
                "band": r["band"],
                "lang": r["lang"],
                "route": r["route"],
                "leg": leg,
                "control": "planted",
                "kind": pr["kind"],
                "claim_id": c["claim_id"],
                "edge": _edge(store, c, sh),
                "verbatim": None,
            }
            texts[iid] = render(shown_for(pr, store))
    order = sorted((r["doc_id"], r["page"]) for _leg, r in pages)
    random.Random(f"{SEED}|batches|{pack}").shuffle(order)
    batches = {
        f"{i // BATCH_PAGES + 1:02d}": order[i : i + BATCH_PAGES]
        for i in range(0, len(order), BATCH_PAGES)
    }
    legs = [x for x in DISPATCH_LEGS if PACK_OF[x] == pack]
    outdirs = {
        leg: {role: str(_mkdir700(blind / f"o-{secrets.token_hex(6)}").resolve()) for role in ROLES}
        for leg in legs
    }
    batch_items: dict[str, list[str]] = {}
    for nn, bpages in batches.items():
        batch_items[nn] = sorted(
            i for i, v in items.items() if (v["doc_id"], v["page"]) in set(bpages)
        )
        for leg in legs:
            for role in ("A", "B"):
                _write_batch(
                    blind, leg, role, nn, bpages, batch_items[nn], texts, page_tiles, items, outdirs
                )
    key = {
        "pack": pack,
        "items": items,
        "batches": {nn: [list(x) for x in v] for nn, v in batches.items()},
        "batch_items": batch_items,
        "outdirs": outdirs,
        "rubric": str(RUBRIC_PATH),
        "rubric_sha256": sha256_file(RUBRIC_PATH) if RUBRIC_PATH.is_file() else None,
    }
    kp = keydir / f"{pack}.json"
    kp.write_text(json.dumps(key, sort_keys=True, indent=1))
    kp.chmod(0o600)
    # the C texts are needed later by resolve: kept beside the key, never in the blind dir
    tp = keydir / f"{pack}.texts.json"
    tp.write_text(
        json.dumps(
            {"texts": texts, "page_tiles": {f"{d}|{p}": v for (d, p), v in page_tiles.items()}},
            sort_keys=True,
        )
    )
    tp.chmod(0o600)
    ctr = collections.Counter(v["control"] for v in items.values())
    return {
        "pack": pack,
        "pages": len(pages),
        "tiles": sum(len(v) for v in page_tiles.values()),
        "max_tiles_per_page": max_tiles,
        "items": dict(sorted(ctr.items())),
        "planted_by_kind": dict(
            sorted(collections.Counter(v["kind"] for v in items.values() if v["kind"]).items())
        ),
        "edge_items": sum(bool(v["edge"]) for v in items.values()),
        "native_verbatim": sum(bool(v["verbatim"]) for v in items.values()),
        "batches": len(batches),
        "dispatch_legs": legs,
        "batch_files": len(batches) * len(legs) * 2,
    }


def _write_batch(
    blind: Path,
    leg: str,
    role: str,
    nn: str,
    bpages: list[tuple[str, int]],
    ids: list[str],
    texts: Mapping[str, str],
    page_tiles: Mapping[tuple[str, int], list[dict[str, Any]]],
    items: Mapping[str, Mapping[str, Any]],
    outdirs: Mapping[str, Mapping[str, str]],
) -> Path:
    rr = random.Random(f"{SEED}|order|{leg}|{role}|{nn}")
    porder = list(bpages)
    rr.shuffle(porder)
    label = {pg: f"P{i + 1}" for i, pg in enumerate(porder)}
    iorder = list(ids)
    rr.shuffle(iorder)
    obj = {
        "batch": nn,
        "pages": [{"page": label[pg], "tiles": list(page_tiles[pg])} for pg in porder],
        "items": [
            {"item": i, "page": label[(items[i]["doc_id"], items[i]["page"])], "claim": texts[i]}
            for i in iorder
        ],
        "output": str(Path(outdirs[leg][role]) / f"batch-{nn}.json"),
    }
    f = blind / f"batch-{nn}.{leg}.{role}.json"
    f.write_text(json.dumps(obj, ensure_ascii=False, indent=1))
    f.chmod(0o600)
    return f


# =================================================================================================== outputs: check + resolve
def validate_output(obj: Any, batch: Mapping[str, Any]) -> list[str]:
    """The closed rater-output schema: {"batch", "labels": [{"item", "grade", "kind", "tile"}]}; every batch item once."""
    p: list[str] = []
    if not isinstance(obj, dict) or set(obj) != {"batch", "labels"}:
        return ["top level is not exactly {batch, labels}"]
    if obj["batch"] != batch["batch"]:
        p.append("batch id differs")
    labels = obj["labels"]
    if not isinstance(labels, list):
        return p + ["labels is not a list"]
    want = [i["item"] for i in batch["items"]]
    tiles = {Path(t["path"]).name for pg in batch["pages"] for t in pg["tiles"]}
    seen: list[str] = []
    for lab in labels:
        if not isinstance(lab, dict) or set(lab) != {"item", "grade", "kind", "tile"}:
            p.append("a label is not exactly {item, grade, kind, tile}")
            continue
        seen.append(lab["item"])
        if lab["grade"] not in GRADES:
            p.append("a grade outside CORRECT / INCORRECT / UNVERIFIABLE")
        if lab["grade"] == "INCORRECT" and lab["kind"] not in KINDS:
            p.append("an INCORRECT label without an ERROR-KIND")
        if lab["grade"] != "INCORRECT" and lab["kind"] is not None:
            p.append("an ERROR-KIND on a label that is not INCORRECT")
        if lab["tile"] is not None and lab["tile"] not in tiles:
            p.append("a tile name not in the batch")
    if sorted(seen) != sorted(want):
        p.append(
            f"items rated != batch items (rated {len(seen)}, distinct {len(set(seen))}, batch {len(want)})"
        )
    return p


#: the PRE-REGISTERED tie rule for the ERROR-KIND of an INCORRECT label (r1 branch review MINOR-1): the majority of the
#: INCORRECT voters' kinds; a tie goes to the FIRST of this order — TRANSCRIPTION first is the conservative direction for the
#: native TRANSCRIPTION gross guard (a tie can only make that gate fire more). Never rater order.
KIND_PRECEDENCE = ("TRANSCRIPTION", "INTERPRETATION", "OTHER")


def resolve_kind(kinds: list[str]) -> tuple[str, bool]:
    """(kind, split): the majority kind among the INCORRECT voters, ties broken by KIND_PRECEDENCE; split = the voters
    disagreed on the kind."""
    if not kinds:
        raise ValueError("no INCORRECT voter")
    c = collections.Counter(kinds)
    top = max(c.values())
    kind = next(k for k in KIND_PRECEDENCE if c.get(k) == top)
    return kind, len(c) > 1


def adjudicate(a: str, b: str, c: str | None) -> str:
    if a == b:
        return a
    if c is None:
        raise ValueError("A and B disagree: a third rating is needed")
    return a if c == a else (b if c == b else "UNVERIFIABLE")


def _key(run_root: Path, pack: str) -> dict[str, Any]:
    p = Path(run_root) / "key" / f"{pack}.json"
    if not p.is_file():
        raise Refused(f"no key for pack {pack} (run 02-build-blind first)", 2)
    return json.loads(p.read_text())


def _batch_path(run_root: Path, leg: str, nn: str, role: str) -> Path:
    return Path(run_root) / "blind" / PACK_OF[leg] / f"batch-{nn}.{leg}.{role}.json"


def _read_output(
    run_root: Path, leg: str, nn: str, role: str
) -> tuple[dict[str, Any] | None, list[str]]:
    bp = _batch_path(run_root, leg, nn, role)
    if not bp.is_file():
        return None, ["no batch file"]
    batch = json.loads(bp.read_text())
    op = Path(batch["output"])
    if not op.is_file():
        return None, ["missing"]
    try:
        obj = json.loads(op.read_text())
    except json.JSONDecodeError:
        return None, ["not JSON"]
    pr = validate_output(obj, batch)
    return (None, pr) if pr else ({x["item"]: x for x in obj["labels"]}, [])


def check_leg(run_root: Path, leg: str) -> tuple[list[str], dict[str, Any]]:
    key = _key(run_root, PACK_OF[leg])
    problems: list[str] = []
    counts: dict[str, Any] = {}
    for role in ROLES:
        c = collections.Counter()
        for nn in sorted(key["batches"]):
            if role == "C" and not _batch_path(run_root, leg, nn, "C").is_file():
                continue
            labs, pr = _read_output(run_root, leg, nn, role)
            if labs is not None:
                c["valid"] += 1
            elif pr == ["missing"] and role == "C":
                c["pending"] += 1
            else:
                c["malformed" if pr != ["missing"] else "missing"] += 1
                problems.append(f"{leg} role {role} batch {nn}: {'; '.join(pr)}")
        counts[role] = dict(sorted(c.items()))
    return problems, counts


def resolve_leg(run_root: Path, leg: str) -> tuple[list[str], dict[str, Any]]:
    """A = B -> label; else the batch's split items go to role C (its batch file written here); majority of three."""
    pack = PACK_OF[leg]
    key = _key(run_root, pack)
    side = json.loads((Path(run_root) / "key" / f"{pack}.texts.json").read_text())
    texts = side["texts"]
    page_tiles = {tuple(k.rsplit("|", 1)): v for k, v in side["page_tiles"].items()}
    page_tiles = {(d, int(p)): v for (d, p), v in page_tiles.items()}
    pending: list[str] = []
    resolved: dict[str, dict[str, Any]] = {}
    n_split = n_three = n_ksplit = 0
    for nn in sorted(key["batches"]):
        la, pa = _read_output(run_root, leg, nn, "A")
        lb, pb = _read_output(run_root, leg, nn, "B")
        if la is None or lb is None:
            raise Refused(f"batch {nn}: A or B output not valid ({pa or pb}); run check", 7)
        split = sorted(i for i in key["batch_items"][nn] if la[i]["grade"] != lb[i]["grade"])
        n_split += len(split)
        lc: dict[str, Any] | None = None
        if split:
            cp = _batch_path(run_root, leg, nn, "C")
            if not cp.is_file():
                bpages = [tuple(x) for x in key["batches"][nn]]
                bpages = [
                    (str(d), int(p))
                    for d, p in bpages
                    if any(
                        (key["items"][i]["doc_id"], key["items"][i]["page"]) == (d, p)
                        for i in split
                    )
                ]
                _write_batch(
                    Path(run_root) / "blind" / pack,
                    leg,
                    "C",
                    nn,
                    bpages,
                    split,
                    texts,
                    page_tiles,
                    key["items"],
                    key["outdirs"],
                )
            lc, pc = _read_output(run_root, leg, nn, "C")
            if lc is None:
                pending.append(nn)
                continue
        for i in key["batch_items"][nn]:
            a, b = la[i], lb[i]
            c = lc.get(i) if lc else None
            g = adjudicate(a["grade"], b["grade"], c["grade"] if c else None)
            n_three += (
                g == "UNVERIFIABLE"
                and c is not None
                and len({a["grade"], b["grade"], c["grade"]}) == 3
            )
            kind, ksplit = None, False
            if g == "INCORRECT":
                kind, ksplit = resolve_kind(
                    [x["kind"] for x in (a, b, c) if x is not None and x["grade"] == "INCORRECT"]
                )
            n_ksplit += ksplit
            resolved[i] = {
                "grade": g,
                "kind": kind,
                "kind_split": ksplit,
                "a": a["grade"],
                "b": b["grade"],
                "a_kind": a["kind"],
                "b_kind": b["kind"],
                "c": c["grade"] if c else None,
            }
    summary = {
        "items": len(resolved),
        "split": n_split,
        "three_way": int(n_three),
        "kind_split": int(n_ksplit),
        "pending_c_batches": len(pending),
    }
    if not pending:
        out = Path(run_root) / "key" / f"{leg}.resolved.json"
        out.write_text(json.dumps(resolved, sort_keys=True, indent=1))
        out.chmod(0o600)
    return pending, summary


# =================================================================================================== scoring
def _pages(
    items: Mapping[str, Mapping[str, Any]], labels: Mapping[str, str], ids: Iterable[str]
) -> list[tb.Page]:
    per: dict[tuple[str, int], list[int]] = collections.defaultdict(list)
    for i in ids:
        per[(items[i]["doc_id"], items[i]["page"])].append(CODE[labels[i]])
    return [(d, g.count(1), len(g) - g.count(2), len(g)) for (d, _p), g in sorted(per.items())]


def _share(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def _catch(
    items: Mapping[str, Mapping[str, Any]],
    res: Mapping[str, Mapping[str, Any]],
    ids: list[str],
    by: str,
) -> dict[str, dict[str, int]]:
    out: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for i in ids:
        g = res[i]["grade"]
        out[str(items[i][by])][
            "caught" if g == "INCORRECT" else ("unverifiable" if g == "UNVERIFIABLE" else "missed")
        ] += 1
    return {k: dict(sorted(v.items())) for k, v in sorted(out.items())}


def _crosstab(
    items: Mapping[str, Mapping[str, Any]], res: Mapping[str, Mapping[str, Any]], pl: list[str]
) -> dict[str, dict[str, int]]:
    """r1 MINOR-2: planted corruption kind x the judge's ERROR-KIND on the CAUGHT planted items (a DIGIT plant should read
    TRANSCRIPTION, a SWAP / POLARITY plant INTERPRETATION) — the direct read of the kind tag's fidelity (a re-fold key)."""
    out: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for i in pl:
        if res[i]["grade"] == "INCORRECT":
            out[str(items[i]["kind"])][str(res[i]["kind"])] += 1
    return {k: dict(sorted(v.items())) for k, v in sorted(out.items())}


def _rule_inputs(
    items: Mapping[str, Mapping[str, Any]],
    res: Mapping[str, Mapping[str, Any]],
    ocr_legs: tuple[str, ...],
) -> tuple[tuple[Any, ...], dict[str, Any]]:
    gen = sorted(i for i, v in items.items() if v["control"] == "genuine" and v["leg"] in ocr_legs)
    pl = sorted(i for i, v in items.items() if v["control"] == "planted")
    nat = sorted(i for i, v in items.items() if v["control"] == "native")
    adj = {i: res[i]["grade"] for i in res}
    ra = {i: res[i]["a"] for i in res}
    rb = {i: res[i]["b"] for i in res}

    def band(ids: list[str], b: str) -> list[str]:
        return [i for i in ids if items[i]["band"] == b]

    lo, hi = band(gen, "low"), band(gen, "high")
    d_lo = tb.ab_disagreement([CODE[ra[i]] for i in lo], [CODE[rb[i]] for i in lo])
    d_hi = tb.ab_disagreement([CODE[ra[i]] for i in hi], [CODE[rb[i]] for i in hi])
    r_lo = tb.single_incorrect_share([CODE[ra[i]] for i in lo], [CODE[rb[i]] for i in lo])
    r_hi = tb.single_incorrect_share([CODE[ra[i]] for i in hi], [CODE[rb[i]] for i in hi])
    s1 = tb.single_incorrect_share([CODE[ra[i]] for i in pl], [CODE[rb[i]] for i in pl])
    plg = [adj[i] for i in pl]
    dg = [adj[i] for i in pl if items[i]["kind"] == "DIGIT"]
    # r6 (Fable OCRCARD r3 MAJOR-1 (a)): the step-1 native gross guard reads ONLY the native claims whose value is VERBATIM
    # in their own canonical span — there a TRANSCRIPTION-kind INCORRECT (a character-level difference between the printed
    # and the shown value) is a judge error by construction; the non-verbatim remainder, where a true extraction error looks
    # exactly like a misread, prints report-only in the score's `native` block and never enters the rule.
    # r6b (Fable OCRCARD r6 MAJOR-2): ... and NOT on a scanned page with an OCR text layer (``text_layer_scan``), where
    # "verbatim" means verbatim in a machine layer; those pages print report-only too.
    nat_v = _gate_population(items, nat)
    natg = [adj[i] for i in nat_v]
    nat_t = sum(1 for i in nat_v if adj[i] == "INCORRECT" and res[i]["kind"] == "TRANSCRIPTION")
    args = (
        _pages(items, adj, lo),
        _pages(items, adj, hi),
        _pages(items, ra, lo),
        _pages(items, ra, hi),
        _pages(items, rb, lo),
        _pages(items, rb, hi),
        d_lo,
        d_hi,
        r_lo,
        r_hi,
        s1,
        plg.count("INCORRECT"),
        sum(g != "UNVERIFIABLE" for g in plg),
        len(plg),
        dg.count("INCORRECT"),
        sum(g != "UNVERIFIABLE" for g in dg),
        natg.count("INCORRECT"),
        nat_t,
        sum(g != "UNVERIFIABLE" for g in natg),
    )
    return args, {"genuine": gen, "planted": pl, "native": nat, "low": lo, "high": hi}


def _native_split(
    items: Mapping[str, Mapping[str, Any]], res: Mapping[str, Mapping[str, Any]], nat: list[str]
) -> dict[str, Any]:
    def part(ids: list[str]) -> dict[str, Any]:
        g = [res[i]["grade"] for i in ids]
        inc = [i for i in ids if res[i]["grade"] == "INCORRECT"]
        t = sum(res[i]["kind"] == "TRANSCRIPTION" for i in inc)
        return {
            "claims": len(ids),
            "verifiable": sum(x != "UNVERIFIABLE" for x in g),
            "incorrect": len(inc),
            "incorrect_transcription": t,
            "transcription_share_of_incorrect": _share(t, len(inc)),
        }

    verb = [i for i in nat if items[i]["verbatim"]]
    nonv = [i for i in nat if not items[i]["verbatim"]]
    scan = [i for i in nat if items[i].get("scan_layer")]
    # r6b: the per-page split (counts only, no id: pages ordered by language, then an opaque sorted key)
    pages: dict[tuple[str, str, int], list[str]] = collections.defaultdict(list)
    for i in nat:
        pages[(items[i]["lang"], items[i]["doc_id"], items[i]["page"])].append(i)
    by_page = []
    for (lang, _d, _p), ids in sorted(pages.items()):
        pt = part(ids)
        by_page.append(
            {
                "lang": lang,
                "scan_layer": bool(items[ids[0]].get("scan_layer")),
                "claims": pt["claims"],
                "verbatim": sum(bool(items[i]["verbatim"]) for i in ids),
                "verifiable": pt["verifiable"],
                "incorrect": pt["incorrect"],
                "incorrect_transcription": pt["incorrect_transcription"],
            }
        )
    return {
        "claims": len(nat),
        **{k: v for k, v in part(nat).items() if k != "claims"},
        "verbatim": part(verb),
        "non_verbatim": part(nonv),
        "scan_layer": part(scan),
        "gate": part(_gate_population(items, nat)),
        "by_page": by_page,
    }


def _gate_population(items: Mapping[str, Mapping[str, Any]], nat: list[str]) -> list[str]:
    """The native gross guard's population: verbatim native claims NOT on a scanned-text-layer page (r6 / r6b)."""
    return [i for i in nat if items[i]["verbatim"] and not items[i].get("scan_layer")]


def _tile_edge(
    items: Mapping[str, Mapping[str, Any]], res: Mapping[str, Mapping[str, Any]], pl: list[str]
) -> dict[str, Any]:
    ed = [i for i in pl if items[i]["edge"] and res[i]["grade"] != "UNVERIFIABLE"]
    inn = [i for i in pl if not items[i]["edge"] and res[i]["grade"] != "UNVERIFIABLE"]
    ce = sum(res[i]["grade"] == "INCORRECT" for i in ed)
    ci = sum(res[i]["grade"] == "INCORRECT" for i in inn)
    se, si = _share(ce, len(ed)), _share(ci, len(inn))
    gap = round(si - se, 4) if se is not None and si is not None else None
    if len(ed) < EDGE_MIN:
        flag = f"not estimable (< {EDGE_MIN} verifiable edge planted items)"
    else:
        flag = "EDGE DEFICIT" if gap is not None and gap >= EDGE_GAP else "no edge deficit"
    return {
        "edge_verifiable": len(ed),
        "edge_caught": ce,
        "interior_verifiable": len(inn),
        "interior_caught": ci,
        "gap": gap,
        "tile_edge_reading": flag,
    }


def score_leg(
    key: Mapping[str, Any],
    res: Mapping[str, Mapping[str, Any]],
    leg: str,
    prior: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deterministic score of one leg from the key + adjudicated labels (no ids, no text in the output)."""
    items = key["items"]
    missing = sorted(set(items) - set(res))
    if missing:
        raise Refused(f"{len(missing)} items have no adjudicated label", 7)
    ocr_legs = ("sitting",) if leg == "sitting" else ("pilot",)
    args, ids = _rule_inputs(items, res, ocr_legs)
    verdict, why, m = tb.card_verdict(*args)
    pl, nat = ids["planted"], ids["native"]
    plg = [res[i]["grade"] for i in pl]
    out: dict[str, Any] = {
        "leg": leg,
        "rule_sha256": sha256_file(Path(tb.__file__)),
        "rubric_sha256": key.get("rubric_sha256"),
        "items": dict(sorted(collections.Counter(v["control"] for v in items.values()).items())),
        "planted_by_kind": _catch(items, res, pl, "kind"),
        "planted_by_lang": _catch(items, res, pl, "lang"),
        "planted_kind_by_judged_kind": _crosstab(items, res, pl),
        "native": {
            **_native_split(items, res, nat),
            "gate_population": "verbatim native claims only (r6, Fable OCRCARD r3 MAJOR-1 (a)); the non-verbatim"
            " remainder is report-only",
            "note": NATIVE_T_PILOT_NOTE
            if leg != "sitting"
            else "native INCORRECT share report-only; the VERBATIM native claims' TRANSCRIPTION share = the step-1 gross"
            " guard",
        },
        "unverifiable_share": {
            "genuine_low": _share(
                sum(res[i]["grade"] == "UNVERIFIABLE" for i in ids["low"]), len(ids["low"])
            ),
            "genuine_high": _share(
                sum(res[i]["grade"] == "UNVERIFIABLE" for i in ids["high"]), len(ids["high"])
            ),
            "planted": _share(plg.count("UNVERIFIABLE"), len(plg)),
            "native": _share(sum(res[i]["grade"] == "UNVERIFIABLE" for i in nat), len(nat)),
            "all": _share(sum(v["grade"] == "UNVERIFIABLE" for v in res.values()), len(res)),
        },
        "tile_edge": _tile_edge(items, res, pl),
        "ab": {
            "split_items": sum(v["a"] != v["b"] for v in res.values()),
            "third_rated_items": sum(v["c"] is not None for v in res.values()),
            "kind_split_items": sum(bool(v.get("kind_split")) for v in res.values()),
            "disagreement_low_high": m["ab_disagreement"],
        },
    }
    if leg in PILOT_LEGS:
        pv = sum(g != "UNVERIFIABLE" for g in plg)
        pi = plg.count("INCORRECT")
        share = pi / pv if pv else 0.0
        out["screen"] = {
            "planted": len(plg),
            "verifiable": pv,
            "incorrect": pi,
            "share": round(share, 4),
            "min_verifiable": SCREEN_MIN_VERIFIABLE,
            "floor": SCREEN_FLOOR,
            "screen_verdict": "PASSED"
            if pv >= SCREEN_MIN_VERIFIABLE and share >= SCREEN_FLOOR
            else "FAILED",  # r6: the card's C0 FAIL action (PLAN 5.3); r5 printed REFUSED
        }
        out["card_rule_on_pilot"] = {
            "card_verdict_on_pilot": verdict,
            "first_reason": why,
            "measures": m,
            "note": "the WHOLE registered rule on the 21-page pilot pack: every step it can exercise is read; SIZE "
            "(>= 150 verifiable per band, >= 30 DIGIT) cannot be met by a pilot and is named, not a pilot verdict",
        }
        out["pooled_row_not_a_reading"] = tb.table_row(
            args[0], args[1], np.random.default_rng(SEED)
        )
    if leg == "pilot-rerun":
        if prior is None:
            raise Refused("pilot-rerun scoring needs the pilot leg's resolved labels", 7)
        common = sorted(set(prior) & set(res))
        agree = sum(prior[i]["grade"] == res[i]["grade"] for i in common)
        sh = agree / len(common) if common else 0.0
        out["rerun"] = {
            "items": len(common),
            "agree": agree,
            "share": round(sh, 4),
            "floor": RERUN_FLOOR,
            "rerun_verdict": "PASSED"
            if common and len(common) == len(items) and sh >= RERUN_FLOOR
            else "FAILED",
        }
    if leg == "sitting":
        out["card_verdict"] = verdict
        out["first_reason"] = why
        out["measures"] = m
        out["table"] = _table(items, res, args)
    return out


def _table(
    items: Mapping[str, Mapping[str, Any]],
    res: Mapping[str, Mapping[str, Any]],
    args: tuple[Any, ...],
) -> dict[str, Any]:
    adj = {i: res[i]["grade"] for i in res}
    gen = [i for i, v in items.items() if v["control"] == "genuine"]
    langs = sorted({items[i]["lang"] for i in gen})
    nat = [i for i, v in items.items() if v["control"] == "native"]
    nat_v = [i for i in nat if adj[i] != "UNVERIFIABLE"]
    spec = 1.0 - (sum(adj[i] == "INCORRECT" for i in nat_v) / len(nat_v)) if nat_v else None
    rows: dict[str, Any] = {}

    def row(sel: Callable[[str], bool]) -> dict[str, Any]:
        lo = [i for i in gen if sel(items[i]["lang"]) and items[i]["band"] == "low"]
        hi = [i for i in gen if sel(items[i]["lang"]) and items[i]["band"] == "high"]
        r = tb.table_row(
            _pages(items, adj, lo), _pages(items, adj, hi), np.random.default_rng(SEED)
        )
        pl = [i for i, v in items.items() if v["control"] == "planted" and sel(v["lang"])]
        plv = [i for i in pl if adj[i] != "UNVERIFIABLE"]
        inc = sum(adj[i] == "INCORRECT" for i in plv)
        sens = inc / len(plv) if plv else None
        r["planted_sensitivity"] = round(sens, 4) if sens is not None else None
        r["planted_verifiable"] = len(plv)
        r["planted_n_ocr"] = sum(items[i]["leg"] == "sitting" for i in pl)
        r["planted_n_native"] = sum(items[i]["leg"] == "sitting-native" for i in pl)
        r["row_fitness"] = tb.row_fitness(inc, len(plv)) if plv else tb.row_fitness(0, 0)
        # r6b (Fable OCRCARD r6 MAJOR-1): REPORT-ONLY by-kind sensitivity beside the registered (kind-pooled) annotation —
        # DIGIT is the construct-critical kind; SWAP / POLARITY are gross. The annotation itself is unchanged.
        for tag, kinds in (("digit", ("DIGIT",)), ("swap_polarity", ("SWAP", "POLARITY"))):
            kv = [i for i in plv if items[i]["kind"] in kinds]
            ki = sum(adj[i] == "INCORRECT" for i in kv)
            r[f"{tag}_verifiable"] = len(kv)
            r[f"{tag}_sensitivity"] = round(ki / len(kv), 4) if kv else None
        for b, ids in (("low", lo), ("high", hi)):
            incs = [i for i in ids if adj[i] == "INCORRECT"]
            r[f"transcription_kind_share_{b}"] = _share(
                sum(res[i]["kind"] == "TRANSCRIPTION" for i in incs), len(incs)
            )
            r[f"route_mix_{b}"] = dict(
                sorted(collections.Counter(str(items[i].get("route")) for i in ids).items())
            )
            rate = r.get(f"rate_{b}")
            if rate is not None and sens is not None and spec is not None and sens + spec - 1 > 0:
                r[f"judge_corrected_rate_{b}_report_only"] = round(
                    min(1.0, max(0.0, (rate + spec - 1) / (sens + spec - 1))), 4
                )
        return r

    rows["pooled"] = row(lambda _l: True)
    for lang in langs:
        rows[lang] = row(lambda x, lang=lang: x == lang)
        rows[f"pooled-minus-{lang}"] = row(lambda x, lang=lang: x != lang)
    return rows


# =================================================================================================== CLI
def _frozen_args(ap: argparse.ArgumentParser) -> None:
    for name in ("draw", "claims", "native", "native-claims", "pilot", "pilot-claims", "planted"):
        ap.add_argument(f"--{name}", type=Path)


def _frozen_from(a: argparse.Namespace) -> Frozen:
    return load_frozen(
        draw=a.draw,
        claims=a.claims,
        native=a.native,
        native_claims=a.native_claims,
        pilot=a.pilot,
        pilot_claims=a.pilot_claims,
        planted=a.planted,
    )


def _frozen_files(a: argparse.Namespace) -> list[Path]:
    return [
        p
        for p in (a.draw, a.claims, a.native, a.native_claims, a.pilot, a.pilot_claims, a.planted)
        if p is not None
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="ocrcard", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    vp = sub.add_parser("verify-pins")
    vp.add_argument("--prereg", type=Path, default=PREREG_PATH)
    vr = sub.add_parser("verify-rows")
    _frozen_args(vr)
    vr.add_argument("--legs", required=True)
    bd = sub.add_parser("build")
    _frozen_args(bd)
    bd.add_argument("--leg", required=True, choices=sorted(ROW_LEGS))
    bd.add_argument("--run-root", type=Path, required=True)
    bd.add_argument("--prereg", type=Path, default=PREREG_PATH)
    bd.add_argument("--allow-volatile", action="store_true")
    pa = sub.add_parser("paths")
    pa.add_argument("--run-root", type=Path, required=True)
    pa.add_argument("--leg", required=True)
    pa.add_argument("--batch", required=True)
    pa.add_argument("--role", required=True)
    ad = sub.add_parser("admit")
    ad.add_argument("--meter", type=Path, required=True)
    ad.add_argument("--cap", type=int, required=True)
    ad.add_argument("--pilot-cap", type=int, required=True)
    ad.add_argument("--leg", required=True)
    ad.add_argument("--batch", required=True)
    ad.add_argument("--role", required=True)
    ad.add_argument(
        "--rerate", choices=RERATE_REASONS, help="R-130-16: a NAMED re-rate of a failed pilot batch"
    )
    ad.add_argument("--run-root", type=Path, help="with --rerate: where the failed output lives")
    ad.add_argument(
        "--postcheck-log", type=Path, help="with --rerate postcheck-failed: 05-postcheck.out"
    )
    ad.add_argument(
        "--admitted-log",
        type=Path,
        action="append",
        default=[],
        help="r6: a 03-admit log; the meter refuses when it holds fewer check lines than these hold ADMITTED lines",
    )
    ad.add_argument(
        "--closed-copy",
        type=Path,
        help="r6: 06-close's meter copy; once it exists every leg refuses",
    )
    fr = sub.add_parser("frozen-record")
    fr.add_argument("--plan", type=Path, required=True)
    fr.add_argument("--review", type=Path, required=True)
    fc = sub.add_parser("frozen-check")
    fc.add_argument("--record", type=Path, required=True)
    fc.add_argument("--plan", type=Path, required=True)
    for name in ("check", "resolve"):
        s = sub.add_parser(name)
        s.add_argument("--leg", required=True, choices=DISPATCH_LEGS)
        s.add_argument("--run-root", type=Path, required=True)
    sc = sub.add_parser("score")
    sc.add_argument("--leg", required=True, choices=DISPATCH_LEGS)
    sc.add_argument("--run-root", type=Path, required=True)
    sc.add_argument("--prereg", type=Path, default=PREREG_PATH)
    nv = sub.add_parser("native-verbatim")
    _frozen_args(nv)
    a = ap.parse_args(argv)
    try:
        return _run(a)
    except Refused as e:
        print(f"REFUSED: {e}")
        return e.code


def _run(a: argparse.Namespace) -> int:
    if a.cmd == "verify-pins":
        ok, problems = verify_pins(a.prereg)
        for x in ok + problems:
            print(x)
        print(f"PINS: {len(ok)} hold, {len(problems)} moved")
        return 3 if problems else 0
    if a.cmd == "verify-rows":
        legs = [x for x in a.legs.split(",") if x]
        frozen = _frozen_from(a)
        problems, counts = verify_rows(load_store(frozen, legs), frozen, legs)
        for leg, c in counts.items():
            print(f"ROWS {leg}: pages {c['pages']} claims {c['claims']} planted {c['planted']}")
        for x in problems:
            print(x)
        print(
            f"ROWS: {len(problems)} moved"
            + (" — REFUSED" if problems else " — every pinned row holds")
        )
        return 3 if problems else 0
    if a.cmd == "build":
        bad = input_pin_problems(a.prereg, _frozen_files(a))
        if bad:
            raise Refused("; ".join(bad), 3)
        frozen = _frozen_from(a)
        legs = list(ROW_LEGS[a.leg])
        store = load_store(frozen, legs)
        problems, _c = verify_rows(store, frozen, legs)
        if problems:
            raise Refused(f"{len(problems)} pinned rows moved (run verify-rows)", 3)
        summary = build_pack(a.leg, frozen, store, a.run_root, allow_volatile=a.allow_volatile)
        print(json.dumps(summary, sort_keys=True))
        return 0
    if a.cmd == "paths":
        _check_dispatch(a.leg, a.batch, a.role)
        bp = _batch_path(a.run_root, a.leg, a.batch, a.role)
        if not bp.is_file():
            raise Refused(f"no batch file for leg {a.leg} batch {a.batch} role {a.role}", 2)
        print(f"RUBRIC {RUBRIC_PATH}")
        print(f"BATCH {bp}")
        print(f"OUTPUT {json.loads(bp.read_text())['output']}")
        return 0
    if a.cmd == "admit":
        out = admit(
            a.meter,
            cap=a.cap,
            pilot_cap=a.pilot_cap,
            leg=a.leg,
            batch=a.batch,
            role=a.role,
            now=_utc(),
            rerate=a.rerate,
            evidence=(
                rerate_evidence(
                    a.run_root,
                    a.leg,
                    a.batch,
                    a.role,
                    a.rerate,
                    a.postcheck_log or Path("/nonexistent"),
                    meter=a.meter,
                )
                if a.rerate and a.run_root
                else None
            ),
            admitted_logs=a.admitted_log,
            closed_copy=a.closed_copy,
        )
        print(out)
        return 0 if out.startswith("ADMITTED") else 4
    if a.cmd == "frozen-record":
        print(frozen_record_line(a.plan, a.review))
        return 0
    if a.cmd == "frozen-check":
        print(frozen_check(a.record, a.plan))
        return 0
    if a.cmd == "check":
        problems, counts = check_leg(a.run_root, a.leg)
        for role, c in counts.items():
            print(
                f"CHECK {a.leg} role {role}: "
                + (", ".join(f"{k} {v}" for k, v in c.items()) or "none")
            )
        for x in problems:
            print(f"MALFORMED {x}")
        return 7 if problems else 0
    if a.cmd == "resolve":
        pending, s = resolve_leg(a.run_root, a.leg)
        for nn in pending:
            print(f"PENDING-C batch {nn}")
        print(f"RESOLVED {a.leg}: " + ", ".join(f"{k} {v}" for k, v in s.items()))
        return 0
    if a.cmd == "score":
        ok, problems = verify_pins(a.prereg)
        if problems:
            raise Refused(f"PREREG pins moved: {problems}", 3)
        key = _key(a.run_root, PACK_OF[a.leg])
        res = json.loads((a.run_root / "key" / f"{a.leg}.resolved.json").read_text())
        prior = None
        if a.leg == "pilot-rerun":
            prior = json.loads((a.run_root / "key" / "pilot.resolved.json").read_text())
        print(json.dumps(score_leg(key, res, a.leg, prior), sort_keys=True, indent=1))
        return 0
    if a.cmd == "native-verbatim":
        frozen = _frozen_from(a)
        legs = [x for x in NATIVE_ROW_LEGS if frozen.pages[x]]
        store = load_store(frozen, legs)
        for leg in legs:
            tot = verb = gate = scanned = 0
            for i, r in enumerate(frozen.pages[leg]):
                cs = [
                    store.claims[c["claim_id"]]
                    for c in frozen.claims[leg]
                    if (c["doc_id"], c["page"]) == (r["doc_id"], r["page"])
                ]
                v = sum(_verbatim(store, c) for c in cs)
                sc = bool(store.scan_layer.get((r["doc_id"], r["page"]), False))
                tot += len(cs)
                verb += v
                gate += 0 if sc else v
                scanned += sc
                print(
                    f"NATIVE-VERBATIM {leg} page row {i} ({r['lang']}): {v} of {len(cs)} claims verbatim in their own span"
                )
                print(
                    f"NATIVE-SCAN {leg} page row {i} ({r['lang']}): scanned text layer {'YES' if sc else 'no'}"
                    f" -> {0 if sc else v} claims in the gate population"
                )
            print(f"NATIVE-VERBATIM {leg} total: {verb} of {tot}")
            print(
                f"NATIVE-GATE {leg} population: {gate} of {tot} claims (verbatim and not on one of the {scanned}"
                f" scanned-text-layer pages)"
            )
        return 0
    raise Refused(f"unknown command {a.cmd}", 2)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
