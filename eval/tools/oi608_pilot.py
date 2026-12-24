"""OI-608 held-out batch PILOT (session 128, lane BUILDO; plan eval/reports/session-128/o608pilot/PLAN.txt r3, rows B2-B5):
the PURE half of leg L-608P — no model call, no database, no network. The leg itself (parse -> the largest-K PageTexts ->
the production ``prepare_figures``) lives in ``eval/tools/oi433_arms.py``; this module holds what the leg and the runline's
``read`` phase share:

* the approved document list (CANDIDATES.txt, sha-pinned; owner R-128-4) and the FIXED document groups of plan section 9;
* the call METER of plan section 5 (Fable r1 MAJOR-2 / r2 MINOR-2): ``reserve`` is ATOMIC and refuses when the running total
  + the sum of ALL open reservations + this one would exceed the stop (1,450); ``settle`` closes a reservation with the exact
  calls (``prep.calls``); ``settle_from_ledger`` closes a RAISED document's reservation with its ledger count;
* the gateway-ledger record PREDICATE of the end cross-check (Fable r2 MINOR-3): calls = records with ``final`` true and
  ``purpose`` "eval" (one record per ATTEMPT, src/km/common/gateway_ledger.py record_attempt; ``final`` marks the attempt whose
  result the caller got) — read ONLY from the given root (this run root's ``KM_GATEWAY_LEDGER_DIR``);
* the READ phase: per DOCUMENT GROUP first (R-128-4 / Fable r1 MAJOR-1), pooled after (report-only). Counts only.

Counting rule (owner R-128-2, written into every run-log header): plane calls count one per gateway call; an agent judgement
counts ONE call per ITEM CHECKED; 20 calls are reserved for agent reviews; the plane meter stops at 1,450 of the 1,500 cap.

    python eval/tools/oi608_pilot.py read --run-root R [--run-root R2 ...] --out DIR
    python eval/tools/oi608_pilot.py docs [--set primary|spares|all]
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
import sys
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
CANDIDATES = REPO_ROOT / "eval" / "reports" / "session-128" / "o608pilot" / "CANDIDATES.txt"
#: CANDIDATES.txt as APPROVED (R-128-4: branch worktree-agent-af31bf01c75651ef3 @ 3822b1e70) — a moved list refuses.
CANDIDATES_SHA256 = "34d73f440bc849178fbc85c02734ddf7e0ed73bdb7e06d5d439fdbbef0f6162d"

PILOT_CAP = 1500  # R-127-10: <= 1,500 model calls in total, agent judgements included
AGENT_RESERVE = 20  # R-128-4: reserved for agent reviews, counted one per item checked (R-128-2)
METER_STOP = 1450  # plan section 3: 1,500 - 20 agent reserve - 30 margin for the ledger cross-check
RESERVE_PER_FIGURE = 2  # one first call + at most ONE retry per asked figure (P09 identity)
#: LLMClient._post: x3 TOTAL attempts per call on 5xx/timeouts (src/km/common/llm.py "POST with ×3 attempts"). RESIDUAL,
#: stated: in DISPATCHED mode a gateway 429 (the gateway cooling an engine — no decode) writes a non-final ledger record
#: WITHOUT spending one of the three (bounded only by [dispatch].hold_s), so a 429 storm can exceed 6 x asked RECORDS. The
#: meter still COUNTS every such record at settle (and stops the next document); `ledger_counts` reports them apart as
#: `rejected_429` so the reading can tell a refused request from an engine call.
ATTEMPTS_PER_CALL = 3
K_LARGEST = 30  # plan section 1/6: the 30 largest figures by PNG bytes

COUNTING_RULE = (
    "COUNTING (R-128-2): plane calls count one per GATEWAY CALL — every ledger record of purpose=eval, a retried "
    "(final=false) attempt included; "
    "agent judgements count one per item checked; reserved 20 for agent reviews; "
    f"plane meter stop {METER_STOP} of the {PILOT_CAP} cap (R-127-10, R-128-4)"
)

#: Plan section 9 — FIXED before any call. Spares join their group.
GROUPS: dict[str, tuple[str, ...]] = {
    "G1 TI datasheets": (
        "e04 e07 e08 e09 e16 e17 e18 e21 e22 e23 e25 e27 e28 e31 e32 e33 e34 e35 e37 e39 e40 e29 e38"
    ).split(),
    "G2 other techdoc": "e13 z05 z01 z03 z04 z11".split(),
    "G3 Russian yearbooks / reports": "r01 r03 r05 r06 r07 r02 r04 r08".split(),
    "G4 norm / yearbook / summary": "s01 s06 e10 s02".split(),
}
GROUP_OF: dict[str, str] = {d: g for g, ids in GROUPS.items() for d in ids}

_ROW = re.compile(
    r"^([a-z]\d\d) \| (\w+) \| (\w+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| [\d.]+ \| ([0-9a-f]{64})$"
)


# =====================================================================================================================
# the approved list
# =====================================================================================================================


def candidates_refusal(path: Path = CANDIDATES) -> str | None:
    if not path.is_file():
        return f"{path} missing"
    got = hashlib.sha256(path.read_bytes()).hexdigest()
    if got != CANDIDATES_SHA256:
        return f"CANDIDATES.txt sha256 {got} != the approved list's {CANDIDATES_SHA256} (R-128-4)"
    return None


def load_candidates(path: Path = CANDIDATES) -> list[dict[str, Any]]:
    """PRIMARY then SPARES (CANDIDATES.txt order), each {id, role, lang, source_type, pages, ocr_pages, figures, asked_listed,
    sha256, url, group}. Refuses (ValueError) on a moved file, an id without a row, or an id outside the fixed groups."""
    refusal = candidates_refusal(path)
    if refusal:
        raise ValueError(refusal)
    lines = path.read_text(encoding="utf-8").splitlines()
    order: dict[str, list[str]] = {}
    rows: dict[str, dict[str, Any]] = {}
    for i, ln in enumerate(lines):
        for role in ("PRIMARY", "SPARES"):
            if ln.startswith(f"{role}: "):
                order[role.lower()] = ln.split(": ", 1)[1].split()
        m = _ROW.match(ln)
        if m:
            cid = m.group(1)
            rows[cid] = {
                "id": cid,
                "lang": m.group(2),
                "source_type": m.group(3),
                "pages": int(m.group(4)),
                "ocr_pages": int(m.group(5)),
                "figures": int(m.group(6)),
                "asked_listed": int(m.group(7)),
                "sha256": m.group(8),
                "url": lines[i + 1].strip() if i + 1 < len(lines) else "",
            }
    out: list[dict[str, Any]] = []
    for role in ("primary", "spares"):
        for cid in order.get(role, []):
            if cid not in rows:
                raise ValueError(f"{cid}: listed under {role.upper()} without a row")
            if cid not in GROUP_OF:
                raise ValueError(f"{cid}: in no fixed group (plan section 9)")
            out.append({**rows[cid], "role": role, "group": GROUP_OF[cid]})
    return out


def select_docs(
    cands: list[dict[str, Any]], *, which: str = "all", ids: Iterable[str] | None = None
) -> list[dict[str, Any]]:
    """``which`` primary | spares | all (PRIMARY then SPARES); ``ids`` (in list order) narrows it; an unknown id refuses."""
    if which not in ("primary", "spares", "all"):
        raise ValueError(f"--set {which!r}: primary | spares | all")
    pool = [c for c in cands if which == "all" or c["role"] == which]
    if ids is None:
        return pool
    want = list(ids)
    known = {c["id"] for c in pool}
    bad = [i for i in want if i not in known]
    if bad:
        raise ValueError(f"unknown document id(s) for --set {which}: {bad}")
    return [c for c in pool if c["id"] in set(want)]


def pdf_index(pdf_dir: Path) -> dict[str, Path]:
    """sha256 -> path over every regular file directly under ``pdf_dir`` (the staged / downloaded names never matter)."""
    out: dict[str, Path] = {}
    for p in sorted(Path(pdf_dir).iterdir()):
        if p.is_file():
            out.setdefault(hashlib.sha256(p.read_bytes()).hexdigest(), p)
    return out


# =====================================================================================================================
# the meter (plan section 5)
# =====================================================================================================================


class Meter:
    """Thread-safe call meter: ``running`` = calls settled (prior roots included), ``open`` = reservations not yet settled.

    ``reserve(doc, n)`` is ATOMIC: it REFUSES (returns False, and LATCHES ``stopped`` — METER STOP ends the pilot) when
    ``running + sum(open) + n > stop``. Summing EVERY open reservation is the point (Fable r1 MAJOR-2): a meter that tests
    only its own reservation admits two documents that each fit alone while together they cross the stop."""

    def __init__(self, stop: int = METER_STOP, running: int = 0) -> None:
        self._lock = threading.Lock()
        self.stop = int(stop)
        self.running = int(running)
        self.prior = int(running)
        self.open: dict[str, int] = {}
        self.stopped = False
        self.settled: dict[str, dict[str, Any]] = {}

    @property
    def open_total(self) -> int:
        with self._lock:
            return sum(self.open.values())

    def reserve(self, doc: str, n: int) -> bool:
        with self._lock:
            if doc in self.open:
                raise ValueError(f"{doc}: a reservation is already open")
            if self.stopped or self.running + sum(self.open.values()) + int(n) > self.stop:
                self.stopped = True
                return False
            self.open[doc] = int(n)
            return True

    def _close(self, doc: str, calls: int, how: str) -> int:
        with self._lock:
            if doc not in self.open:
                raise ValueError(f"{doc}: no open reservation to settle")
            reserved = self.open.pop(doc)
            self.running += int(calls)
            self.settled[doc] = {
                "reserved": reserved,
                "calls": int(calls),
                "how": how,
                "over_reservation": int(calls) > reserved,
            }
            return self.running

    def settle(self, doc: str, calls: int) -> int:
        """Close ``doc``'s reservation with its exact gateway attempts (``prep.calls`` + its non-final ledger records,
        Fable branch r1 MAJOR-1); returns the running total."""
        return self._close(doc, calls, "prep.calls + non-final")

    def settle_from_ledger(self, doc: str, n: int) -> int:
        """A RAISED document (no ``prep.calls``; Fable r2 MINOR-2): close its reservation with ``n`` = its final +
        non-final eval ledger records, so ``running`` never under-counts the partial calls or their retried attempts."""
        return self._close(doc, n, "ledger")


def reservation_for(asked: int) -> int:
    """ADMISSION on the WORST CASE (Fable branch r2 MINOR-1; owner cap R-127-10 "no more than 1500" is HARD): every asked
    figure may take its first call AND its one retry, and every call may take ATTEMPTS_PER_CALL gateway attempts — so a
    document admitted at running + 6 x asked <= 1,450 can never end above 1,450. Settling stays on the ACTUAL attempts."""
    return RESERVE_PER_FIGURE * ATTEMPTS_PER_CALL * int(asked)


# =====================================================================================================================
# the ledger predicate (plan section 5, Fable r2 MINOR-3)
# =====================================================================================================================


def ledger_counts(root: Path) -> dict[str, int]:
    """Counts over the JSONL records under ``root`` ONLY (``gateway_ledger.read``: ``<root>/<day>/*.jsonl``).

    calls             = records with ``final`` true AND ``purpose`` "eval" — one per call the leg made, a failed or
                        timed-out call's final attempt included;
    attempts_nonfinal = records with ``final`` false AND ``purpose`` "eval" (retried attempts; reported beside);
    other_purpose     = records under this root with any other purpose (none expected; a non-zero is a finding);
    rejected_429      = of the eval records, those with status 429 (a gateway refusal, no decode) — a SUBSET reported
                        beside, never subtracted (R-128-2 counts every gateway call)."""
    from km.common import gateway_ledger

    calls = nonfinal = other = r429 = 0
    for rec in gateway_ledger.read(root):
        if rec.get("purpose") != gateway_ledger.PURPOSE_EVAL:
            other += 1
            continue
        if rec.get("status") == 429:
            r429 += 1
        if rec.get("final") is True:
            calls += 1
        elif rec.get("final") is False:
            nonfinal += 1
    return {
        "calls": calls,
        "attempts_nonfinal": nonfinal,
        "other_purpose": other,
        "rejected_429": r429,
    }


def root_ledger(run_root: Path) -> Path:
    return Path(run_root) / "local-only" / "ledger"


# =====================================================================================================================
# per-document records -> counts (no text)
# =====================================================================================================================

FIVE_COUNTERS = (
    "figure_cut_kept_n",
    "figure_cut_retry_n",
    "figure_analyzer_cut_blocked_n",
    "figure_analyzer_stop_blocked_n",
    "figure_analyzer_error_n",
)


def counters_from_prep(prep: Any) -> dict[str, int]:
    """The FigurePrep fields the commit phase would write to documents.meta (src/km/ingest/figure_stage.py
    _figure_meta_payload) — read off ``prep``; the pilot never commits."""
    return {
        "figure_cut_kept_n": int(prep.cut_kept),
        "figure_cut_retry_n": int(prep.cut_retry),
        "figure_analyzer_cut_blocked_n": int(prep.analyzer_cut_blocked),
        "figure_analyzer_stop_blocked_n": int(prep.analyzer_stop_blocked),
        "figure_analyzer_error_n": int(prep.analyzer_error),
        "figure_calls_unrecorded_n": int(prep.calls_unrecorded),
    }


def record_counts(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts off the FigureCall records (``model_dump(mode="json")``): CUT = first answer finish ``length``; USABLE CUT =
    a cut with ``screen`` None (plan section 1); the retry identity's expected extra calls = cuts with screen None AND a
    first-answer verdict ``approve`` (P09)."""
    recs = list(records)
    first_cut = [r for r in recs if (r.get("first") or {}).get("finish_reason") == "length"]
    usable = [r for r in first_cut if r.get("screen") is None]
    retries = [r.get("retry") for r in recs if r.get("retry")]

    def verdict(m: Any) -> str:
        if not isinstance(m, Mapping):
            return "none"
        v = str(m.get("verdict"))
        return f"{v}+error" if "error" in m else v

    return {
        "records": len(recs),
        "cuts": len(first_cut),
        "usable_cuts": len(usable),
        "expected_retries": sum(1 for r in usable if verdict(r.get("analyzer")) == "approve"),
        "retries": len(retries),
        "retry_outcomes": dict(collections.Counter(str(x.get("outcome")) for x in retries)),
        "retry_analyzer_verdicts": dict(
            collections.Counter(verdict(x.get("analyzer")) for x in retries)
        ),
        "first_analyzer_verdicts": dict(
            collections.Counter(verdict(r.get("analyzer")) for r in recs)
        ),
        "cut_analyzer_verdicts": dict(
            collections.Counter(verdict(r.get("analyzer")) for r in first_cut)
        ),
        "decisions": dict(collections.Counter(str(r.get("decision")) for r in recs)),
    }


def log_line(
    i: int,
    n: int,
    doc: str,
    asked: int,
    calls: int,
    cuts: int,
    usable: int,
    running: int,
    agent: int,
    attempts: int | None = None,
) -> str:
    """Plan section 5's per-document run-log line + the gateway attempts the meter settled (MAJOR-1)."""
    return (
        f"{i}/{n} {doc} asked {asked} calls {calls} attempts {calls if attempts is None else attempts} cuts {cuts} "
        f"usable {usable} running {running}/{PILOT_CAP} (agent {agent})"
    )


# =====================================================================================================================
# the READ phase — per document group FIRST (R-128-4)
# =====================================================================================================================

_SUM_KEYS = ("asked", "calls", "cuts", "usable_cuts", "retries", *FIVE_COUNTERS)


def _unit_rows(run_root: Path) -> list[dict[str, Any]]:
    raw = Path(run_root) / "L-608P" / "raw.jsonl"
    if not raw.is_file():
        return []
    rows = [json.loads(x) for x in raw.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [r for r in rows if r.get("unit_id")]


def _add(dst: dict[str, Any], src: Mapping[str, Any]) -> None:
    for k, v in src.items():
        dst[k] = dst.get(k, 0) + int(v)


def read_roots(run_roots: list[Path]) -> dict[str, Any]:
    """Fold every run root's units (in the order given: rehearsal, run, re-runs). A document's READINGS come from its LAST
    completed unit (a re-run supersedes an errored run); its CALLS (final records) and GATEWAY ATTEMPTS (final + non-final,
    the R-128-2 spend) are summed over every root (rehearsal and failed attempts cost calls). Per group first, then pooled
    (report-only); cost per usable cut is on gateway attempts."""
    latest: dict[str, dict[str, Any]] = {}
    group_of: dict[str, str] = {}
    calls_by_doc: collections.Counter[str] = collections.Counter()
    attempts_by_doc: collections.Counter[str] = collections.Counter()
    stops: list[dict[str, Any]] = []
    engine_stops: list[
        dict[str, Any]
    ] = []  # Fable branch r2 NIT-1: documents an ENGINE STOP left un-run
    errors: list[dict[str, Any]] = []
    roots: list[dict[str, Any]] = []
    for root in run_roots:
        units = _unit_rows(root)
        led = ledger_counts(root_ledger(root))
        metered = sum(int(u.get("calls_metered") or 0) for u in units)
        final = sum(int(u.get("calls_final", u.get("calls_metered")) or 0) for u in units)
        roots.append(
            {
                "root": Path(root).name,
                "units": len(units),
                "calls_final": final,
                "gateway_attempts_metered": metered,
                "ledger": led,
                "ledger_equals_meter": led["calls"] == final
                and led["calls"] + led["attempts_nonfinal"] == metered,
            }
        )
        for u in units:
            doc = str(u.get("doc") or u.get("unit_id"))
            group_of[doc] = str(u.get("group") or GROUP_OF.get(doc) or "ungrouped")
            calls_by_doc[doc] += int(u.get("calls_final", u.get("calls_metered")) or 0)
            attempts_by_doc[doc] += int(u.get("calls_metered") or 0)
            if u.get("meter_stop"):
                stops.append({"root": Path(root).name, "doc": doc})
            elif u.get("engine_stop"):
                engine_stops.append({"root": Path(root).name, "doc": doc})
            elif u.get("error_kind"):
                errors.append({"root": Path(root).name, "doc": doc, "error_kind": u["error_kind"]})
            elif u.get("records") is not None:
                latest[doc] = u

    def fold(docs: list[str]) -> dict[str, Any]:
        agg: dict[str, Any] = {k: 0 for k in _SUM_KEYS}
        agg["calls"] = 0
        cnt: dict[str, collections.Counter[str]] = {
            k: collections.Counter()
            for k in (
                "retry_outcomes",
                "retry_analyzer_verdicts",
                "first_analyzer_verdicts",
                "cut_analyzer_verdicts",
                "refused_by_reason",
            )
        }
        with_cut = 0
        for d in docs:
            u = latest.get(d)
            if u is None:
                continue
            rc = u["records"]
            _add(agg, {"asked": u.get("asked", 0)})
            _add(agg, {k: rc.get(k, 0) for k in ("cuts", "usable_cuts", "retries")})
            _add(agg, {k: (u.get("counters") or {}).get(k, 0) for k in FIVE_COUNTERS})
            with_cut += 1 if rc.get("cuts") else 0
            for k in cnt:
                cnt[k].update(rc.get(k) or u.get(k) or {})
        agg["calls"] = sum(calls_by_doc[d] for d in docs)
        agg["gateway_attempts"] = sum(attempts_by_doc[d] for d in docs)
        agg["documents"] = sum(1 for d in docs if d in latest)
        agg["documents_with_a_cut"] = with_cut
        for k, c in cnt.items():
            agg[k] = dict(sorted(c.items()))
        agg["cost_per_usable_cut"] = (
            round(agg["gateway_attempts"] / agg["usable_cuts"], 2) if agg["usable_cuts"] else None
        )
        return agg

    seen = set(calls_by_doc) | set(latest)
    names = list(GROUPS) + sorted(set(group_of.values()) - set(GROUPS))
    groups = {g: fold(sorted(d for d in seen if group_of.get(d) == g)) for g in names}
    pooled = fold(sorted(seen))
    total_calls = sum(calls_by_doc.values())
    total_attempts = sum(attempts_by_doc.values())
    return {
        "counting_rule": COUNTING_RULE,
        "groups": groups,
        "pooled_report_only": pooled,
        "plane_calls_total": total_calls,
        "plane_gateway_attempts_total": total_attempts,
        "meter_stops": stops,
        "engine_stops": engine_stops,
        "errors": errors,
        "roots": roots,
        "ledger_cross_check_ok": all(r["ledger_equals_meter"] for r in roots),
    }


def render(reading: Mapping[str, Any]) -> str:
    out = [
        "OI-608 HELD-OUT BATCH PILOT — READING (leg L-608P; COUNTS ONLY; report-only, no verdict)",
        reading["counting_rule"],
        "",
        "PER DOCUMENT GROUP (the PRIMARY reading, R-128-4)",
    ]
    for g, a in reading["groups"].items():
        out.append(f"  {g}")
        out.append(
            f"    documents {a['documents']}  asked {a['asked']}  calls {a['calls']}  gateway attempts "
            f"{a['gateway_attempts']}  cuts {a['cuts']}  "
            f"usable cuts {a['usable_cuts']}  documents with a cut {a['documents_with_a_cut']}  "
            f"cost per usable cut {a['cost_per_usable_cut']}"
        )
        out.append("    counters " + "  ".join(f"{k} {a[k]}" for k in FIVE_COUNTERS))
        out.append(
            f"    FigureCallRetry.analyzer verdicts {a['retry_analyzer_verdicts']}  "
            f"retry outcomes {a['retry_outcomes']}"
        )
        out.append(
            f"    first-answer verdicts (all) {a['first_analyzer_verdicts']}  (cuts) {a['cut_analyzer_verdicts']}  "
            f"refusals {a['refused_by_reason']}"
        )
    p = reading["pooled_report_only"]
    out += [
        "",
        "POOLED (REPORT-ONLY: the list's mix is not E-final's — plan ledger row 3)",
        f"  documents {p['documents']}  asked {p['asked']}  calls {p['calls']}  gateway attempts "
        f"{p['gateway_attempts']}  cuts {p['cuts']}  usable cuts "
        f"{p['usable_cuts']}  documents with a cut {p['documents_with_a_cut']}  cost per usable cut "
        f"{p['cost_per_usable_cut']}",
        "  counters " + "  ".join(f"{k} {p[k]}" for k in FIVE_COUNTERS),
        f"  FigureCallRetry.analyzer verdicts {p['retry_analyzer_verdicts']}",
        "",
        f"PLANE GATEWAY ATTEMPTS {reading['plane_gateway_attempts_total']} / {PILOT_CAP} (R-128-2 unit; final calls "
        f"{reading['plane_calls_total']} + non-final attempts "
        f"{reading['plane_gateway_attempts_total'] - reading['plane_calls_total']}; meter stop {METER_STOP})",
        f"meter stops {len(reading['meter_stops'])}  engine stops {len(reading['engine_stops'])} "
        f"{[e['doc'] for e in reading['engine_stops']]}  errored units {len(reading['errors'])} "
        f"{[e['doc'] + ':' + e['error_kind'] for e in reading['errors']]}",
        "LEDGER CROSS-CHECK (per root: final=true eval records == units' final calls AND all eval records == metered "
        "gateway attempts): "
        + ("OK" if reading["ledger_cross_check_ok"] else "MISMATCH (reported, never reconciled)"),
    ]
    for r in reading["roots"]:
        out.append(
            f"  {r['root']}: units {r['units']} final {r['calls_final']} attempts metered "
            f"{r['gateway_attempts_metered']} ledger {r['ledger']} "
            f"equal {r['ledger_equals_meter']}"
        )
    out.append(
        f"OI-608 MONITORING: first live cuts {p['cuts']} / retries {p['retries']} came from the PILOT route (L-608P), "
        "not a production ingest"
    )
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608_pilot", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("read")
    r.add_argument("--run-root", action="append", required=True)
    r.add_argument("--out", required=True)
    d = sub.add_parser("docs")
    d.add_argument("--set", default="all")
    args = ap.parse_args(argv)
    if args.cmd == "docs":
        for c in select_docs(load_candidates(), which=args.set):
            print(f"{c['id']}\t{c['role']}\t{c['group']}\t{c['sha256']}")
        return 0
    reading = read_roots([Path(x) for x in args.run_root])
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "reading.json").write_text(json.dumps(reading, indent=1) + "\n", encoding="utf-8")
    text = render(reading)
    (out / "READING.txt").write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if reading["ledger_cross_check_ok"] else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
