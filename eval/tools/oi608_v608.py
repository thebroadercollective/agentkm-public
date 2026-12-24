"""OI-608 figure-cut VALIDATION (pair A), leg L-608V — the PURE half (session 128, lane V2; plan
eval/reports/session-128/v608/PLAN.txt r1 build row V2, Fable r1 MINOR-1 / MINOR-3). No model call, no database, no network.
The leg itself (parse -> the largest-K PageTexts -> the production ``prepare_figures`` with cut-body capture ON) lives in
``eval/tools/oi433_arms.py`` (``run_l608v_chain``), which REUSES leg L-608P's document unit; this module holds what the leg,
the runline and the rating lane (V3) share:

* the RUN ORDER (plan s3): the 41 S128O pilot documents (o608pilot/CANDIDATES.txt, PRIMARY then SPARES — sha-pinned through
  ``oi608_pilot``) then batch 1 (CANDIDATES-v608.txt's seeded RUN line, sha-pinned HERE). Positions 1..333; ``--from/--to``
  slice it into chunks. Groups are read from the lists (G1..G4); the PUBLISHER of a row is its URL's registrable domain;
* the ONE METER OF RECORD (plan s3 + Fable r1 MINOR-1), ``V608Meter``:
      T = every gateway attempt in every L-608V run root's ledger (final AND non-final records — a 429 refusal record
          INCLUDED, R-128-2 counts every gateway call) + every ``check`` line of the rating lane's items-checked log (one
          call per ITEM CHECKED, R-128-2) + the production marker's calls (passed in).
      A document STARTS only if
          T + open reservations + 6 x asked + 36 + rating reserve of every document already run + fixed calls still owed
          <= 12,000
      (6 x asked = oi608_pilot.reservation_for: 2 calls x 3 gateway attempts per asked figure; 36 = this document's own
      rating reserve, 9 rateable cuts x 4 checks A + B + C + Fable; the rating reserve of a run document = 4 per rateable cut
      not yet seen in the log + (4 - checks so far) per logged item not yet CLOSED). A refusal is PER DOCUMENT and LATCHES:
      no later document starts (the HARD STOP); the rating of every document already run always fits inside the reserve.
* the read phase (counts only): per group FIRST, then per PUBLISHER (MINOR-3), the capture-parity totals, the meter.

THE ITEMS-CHECKED LOG (contract with lane V3; schema ``v608-items-checked-v1``; JSON lines, append-only, gitignored under the
runs dir): every line is an object with ``"schema": "v608-items-checked-v1"`` and ``"kind"``:
  ``check`` — ONE agent call (R-128-2 unit): ``purpose`` "item" | "control" | "review"; ``role`` (str, e.g. A / B / C / F);
              ``batch`` (str); ``utc`` (str); for purpose "item" ``doc`` (a run-order candidate id) and ``item`` (str) are
              REQUIRED; for control / review they may be null.
  ``close`` — 0 calls: item ``item`` of document ``doc`` will receive no further check (its label is final); its remaining
              reserve is released.
A malformed line, an unknown schema / kind / purpose, an item check without doc / item, an unknown doc id, or a close of an
item never checked REFUSES the meter (it admits nothing it cannot read).
THE RATING LANE MUST (Fable branch r1 MINOR-1): before EVERY batch call ``append_rating_batch(batch, meter=..., usable=...)``
(``admit_rating_batch`` + the append, under one lock) and dispatch NOTHING when it returns a refusal; the lines are appended
BEFORE dispatch (a crashed batch over-counts, never under-counts); items are only a document's ``usable_items`` paths
(``usable_from_roots``), at most 9 per document and 4 checks per item.

    python eval/tools/oi608_v608.py order [--from N --to M]
    python eval/tools/oi608_v608.py meter --run-root R [--run-root R2 ...] --items-log F [--marker-calls N]
    python eval/tools/oi608_v608.py read --run-root R [...] --items-log F [--marker-calls N] --out DIR
``--items-log`` is REQUIRED on both (OI-644, session 130: a default of None counted no rating items — the F-s128-4 shape);
a path that does not exist yet still reads as an EMPTY log (no rating yet) and is NOTED on stderr.
"""

from __future__ import annotations

import argparse
import collections
import copy
import fcntl
import hashlib
import json
import os
import re
import sys
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import oi608_pilot as ps

REPO_ROOT = Path(__file__).resolve().parents[2]
BATCH1 = REPO_ROOT / "eval" / "reports" / "session-128" / "v608" / "CANDIDATES-v608.txt"
#: CANDIDATES-v608.txt as reviewed (V608 plan r1, Fable r1 READY WITH NITS; merged at 4588c080d) — a moved list refuses.
BATCH1_SHA256 = "2358a36da71f0c6ad2bce48c03cd2e815f051dbbf867ebc661b4dee442fa6b2f"
PILOT = ps.CANDIDATES
PILOT_SHA256 = ps.CANDIDATES_SHA256

LEG = "L-608V"
METER_CAP = (
    12000  # R-128-7 (5): the whole validation <= ~12,000 model calls, metered with a hard stop
)
RATEABLE_PER_DOC = 9  # plan s1: rating capped at 9 usable cuts per document (4 loops + 5 goods)
CHECKS_PER_ITEM = 4  # A + B + C + Fable at most (plan s3)
DOC_RATING_RESERVE = (
    RATEABLE_PER_DOC * CHECKS_PER_ITEM
)  # 36 (Fable r1 MINOR-1: the NEXT document's rating)
#: plan s3 FIXED 129 — the calls still OWED are held out of every admission
#: Fable branch r2: "rehearsal_checks" 30 = plan C5's one 15-item K1 / K2 batch through BOTH templates, logged with purpose
#: "rehearsal" (the THROWAWAY reading of the V608 plan review's NIT-5 — not 30 of the 45 controls), so FIXED is 159.
FIXED: dict[str, int] = {
    "controls": 45,
    "reviews": 30,
    "rehearsal": 4,
    "rehearsal_checks": 30,
    "marker": 50,
}
ITEMS_SCHEMA = "v608-items-checked-v1"
#: "redispatch" (OI-644, session 130): ONE agent call re-issued for a FAILED C / F batch (``v608_items.redispatch``) — it
#: counts in T like every check (R-128-2) but NOT toward an item's 4 checks or its rating reserve: a re-issue spends
#: HEADROOM only, so it can never eat calls reserved for other items, controls or reviews.
ITEM_PURPOSES = ("item", "control", "review", "rehearsal", "redispatch")
ID_RE = re.compile(r"^[a-z]\d{2,3}$")  # pilot ids are 2 digits (r01), batch-1 ids 3 (r001)
#: Fable branch review r1 MAJOR-1: run-order documents that may NOT be run, each with its reason. The row KEEPS its position
#: (the seeded, sha-pinned order never moves), carries ``excluded`` = the reason, and ``select_chunk`` SKIPS it; the S128V
#: fragment carries no row for it. Pinned both ways: the excluded sha IS in the live manifest (the reason still holds).
EXCLUDED: dict[str, str] = {
    "n149": (
        "byte-identical to S128FC c15 (USGS Mineral Commodity Summaries 2024): promoted into the live manifest at 20a8b5495 "
        "and ingested into km (2026-10-11T03:23Z), after lane V608's screen and lane V2's base ece76cc29 — a km document, "
        "so not held-out (plan s5 screen, s8 F-s125-6)"
    ),
}
GROUP_LABELS: dict[str, str] = {
    "G1": "G1 TI datasheets",
    "G2": "G2 other techdoc",
    "G3": "G3 Russian reports",
    "G4": "G4 norm / yearbook / report",
}

COUNTING_RULE = (
    "COUNTING (R-128-2): plane calls one per GATEWAY CALL — every eval ledger record of every L-608V root, retried "
    "(final=false) and 429-refused attempts included; agent judgements one per ITEM CHECKED (the items-checked log); "
    f"fixed {sum(FIXED.values())} held until spent; hard stop {METER_CAP} (R-128-7 (5)); a document starts only if "
    f"T + open + 6 x asked + {DOC_RATING_RESERVE} + rating reserve + fixed owed <= {METER_CAP}"
)

_B1_ROW = re.compile(
    r"^([a-z]\d{3}) \| (\w+) \| (\w+) \| (\d+) \| (\d+) \| (\d+) \| (\d+) \| (G\d) \| ([0-9a-f]{64})$"
)


# =====================================================================================================================
# the lists and the run order
# =====================================================================================================================


def list_refusal(path: Path, want: str, label: str) -> str | None:
    if not Path(path).is_file():
        return f"{path} missing"
    got = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    if got != want:
        return f"{label} sha256 {got} != the reviewed list's {want}"
    return None


def publisher_of(url: str) -> str:
    """The registrable domain of ``url`` (``www.ti.com`` -> ``ti.com``; ``www.bankofengland.co.uk`` -> ``bankofengland.co.uk``;
    ``unstats.un.org`` -> ``un.org``). Deterministic, read from the list's URL — never a hand map."""
    m = re.match(r"^[a-z]+://([^/:]+)", url.strip().lower())
    host = m.group(1) if m else "unknown"
    labels = host.split(".")
    if (
        len(labels) >= 3
        and len(labels[-1]) == 2
        and labels[-2] in ("co", "gov", "org", "ac", "com", "edu", "net")
    ):
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def load_batch1(path: Path = BATCH1, want: str = BATCH1_SHA256) -> list[dict[str, Any]]:
    """Batch 1 in its pre-registered RUN order (the list's ``RUN:`` line, random.Random(6080)). Refuses (ValueError) on a moved
    file, a RUN id without a row, a row not in RUN, or a duplicate."""
    refusal = list_refusal(path, want, "CANDIDATES-v608.txt")
    if refusal:
        raise ValueError(refusal)
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    run = next((ln.split(": ", 1)[1].split() for ln in lines if ln.startswith("RUN: ")), None)
    if not run:
        raise ValueError("CANDIDATES-v608.txt carries no RUN: line")
    rows: dict[str, dict[str, Any]] = {}
    for i, ln in enumerate(lines):
        m = _B1_ROW.match(ln)
        if not m:
            continue
        cid = m.group(1)
        if cid in rows:
            raise ValueError(f"{cid}: two rows")
        url = lines[i + 1].strip() if i + 1 < len(lines) else ""
        rows[cid] = {
            "id": cid,
            "lang": m.group(2),
            "source_type": m.group(3),
            "pages": int(m.group(4)),
            "ocr_pages": int(m.group(5)),
            "figures": int(m.group(6)),
            "asked_listed": int(m.group(7)),
            "group": m.group(8),
            "sha256": m.group(9),
            "url": url,
            "title": lines[i + 2].strip() if i + 2 < len(lines) else "",
        }
    if len(set(run)) != len(run):
        raise ValueError("RUN: carries a duplicate id")
    missing = [c for c in run if c not in rows]
    extra = sorted(set(rows) - set(run))
    if missing or extra:
        raise ValueError(f"RUN vs rows: missing rows {missing[:5]}, rows not in RUN {extra[:5]}")
    return [{**rows[c], "list": "batch1", "role": "batch1"} for c in run]


def load_pilot() -> list[dict[str, Any]]:
    """The 41 S128O pilot documents in the pilot's run order (PRIMARY then SPARES; sha-pinned by oi608_pilot)."""
    out = []
    for c in ps.load_candidates(PILOT):
        code = str(c["group"]).split()[0]
        if code not in GROUP_LABELS:
            raise ValueError(f"{c['id']}: pilot group {c['group']!r} has no G-code")
        out.append({**c, "group": code, "list": "s128o"})
    return out


def run_order(
    *, pilot: list[dict[str, Any]] | None = None, batch1: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Plan s3 RUN ORDER: the 41 pilot documents, then batch 1 — positions 1..N, ids unique and matching ``ID_RE``, sha256s
    unique. Every row carries id / pos / list / group / group_label / publisher / lang / source_type / sha256 / url /
    asked_listed, and ``excluded`` (the EXCLUDED reason, else None) — an excluded row keeps its position."""
    rows = (load_pilot() if pilot is None else pilot) + (
        load_batch1() if batch1 is None else batch1
    )
    out: list[dict[str, Any]] = []
    for pos, r in enumerate(rows, start=1):
        if not ID_RE.match(str(r["id"])):
            raise ValueError(f"{r['id']!r} is not a candidate id ([a-z] + 2-3 digits)")
        if r["group"] not in GROUP_LABELS:
            raise ValueError(f"{r['id']}: group {r['group']!r} is not one of {list(GROUP_LABELS)}")
        out.append(
            {
                **r,
                "pos": pos,
                "group_label": GROUP_LABELS[r["group"]],
                "publisher": publisher_of(str(r.get("url") or "")),
                "excluded": EXCLUDED.get(str(r["id"])),
            }
        )
    ids = [r["id"] for r in out]
    stale = sorted(set(EXCLUDED) - set(ids))
    if stale:
        raise ValueError(f"EXCLUDED names ids outside the run order: {stale}")
    if len(set(ids)) != len(ids):
        raise ValueError("run order: duplicate id across the two lists")
    shas = [r["sha256"] for r in out]
    if len(set(shas)) != len(shas):
        raise ValueError("run order: duplicate sha256 across the two lists")
    return out


def select_chunk(
    order: list[dict[str, Any]], frm: int, to: int, ids: Iterable[str] | None = None
) -> list[dict[str, Any]]:
    """Positions ``frm``..``to`` (1-based, inclusive) of the run order, EXCLUDED rows SKIPPED (``skipped_in`` names them);
    ``ids`` (a re-run) narrows by id instead and must all be in the run order and not excluded. Refuses an empty or
    out-of-range slice."""
    if ids is not None:
        want = [i for i in ids if i]
        known = {r["id"] for r in order}
        bad = [i for i in want if i not in known]
        if bad or not want:
            raise ValueError(f"unknown or empty re-run id(s): {bad or want}")
        excl = [r["id"] for r in order if r["id"] in set(want) and r.get("excluded")]
        if excl:
            raise ValueError(f"excluded document(s) never run: {excl}")
        return [r for r in order if r["id"] in set(want)]
    if not (1 <= int(frm) <= int(to) <= len(order)):
        raise ValueError(
            f"--from {frm} --to {to}: positions must satisfy 1 <= from <= to <= {len(order)}"
        )
    return [r for r in order[int(frm) - 1 : int(to)] if not r.get("excluded")]


def skipped_in(order: list[dict[str, Any]], frm: int, to: int) -> list[dict[str, Any]]:
    """The EXCLUDED rows inside positions ``frm``..``to`` — id, position and reason (recorded in the chunk's chain.json)."""
    return [
        {"id": r["id"], "pos": r["pos"], "reason": r["excluded"]}
        for r in order[max(0, int(frm) - 1) : int(to)]
        if r.get("excluded")
    ]


# =====================================================================================================================
# the items-checked log (contract with lane V3)
# =====================================================================================================================


@dataclass
class ItemsState:
    checks: int = 0
    by_purpose: collections.Counter[str] = field(default_factory=collections.Counter)
    by_role: collections.Counter[str] = field(default_factory=collections.Counter)
    #: doc -> item -> checks so far (purpose "item" only)
    items: dict[str, dict[str, int]] = field(default_factory=dict)
    closed: set[tuple[str, str]] = field(default_factory=set)
    checks_after_close: int = 0
    over_four: int = 0
    lines: int = 0


def apply_line(st: ItemsState, rec: Any, n: int, known: set[str] | None) -> None:
    """Apply ONE parsed log record to ``st``; raises ValueError on anything the contract does not admit."""
    if not isinstance(rec, dict) or rec.get("schema") != ITEMS_SCHEMA:
        raise ValueError(f"items log line {n}: schema is not {ITEMS_SCHEMA}")
    kind = rec.get("kind")
    doc, item = rec.get("doc"), rec.get("item")
    if kind == "check":
        purpose = rec.get("purpose")
        if purpose not in ITEM_PURPOSES:
            raise ValueError(f"items log line {n}: purpose {purpose!r} not in {ITEM_PURPOSES}")
        if purpose == "redispatch":
            if not isinstance(rec.get("batch"), str) or not rec.get("batch"):
                raise ValueError(f"items log line {n}: a redispatch check needs its batch")
            if (doc is None) != (item is None):
                raise ValueError(
                    f"items log line {n}: a redispatch check names doc AND item, or neither"
                )
            if doc is not None:
                if not isinstance(doc, str) or not isinstance(item, str) or not doc or not item:
                    raise ValueError(f"items log line {n}: a redispatch check needs doc and item")
                if known is not None and doc not in known:
                    raise ValueError(f"items log line {n}: doc {doc!r} is not in the run order")
                if item not in st.items.get(doc, {}):
                    raise ValueError(
                        f"items log line {n}: redispatch of {doc}/{item}, never checked"
                    )
                if (doc, item) in st.closed:
                    raise ValueError(
                        f"items log line {n}: redispatch of {doc}/{item} after its close"
                    )
        st.checks += 1
        st.by_purpose[str(purpose)] += 1
        st.by_role[str(rec.get("role"))] += 1
        if purpose == "item":
            if not isinstance(doc, str) or not isinstance(item, str) or not doc or not item:
                raise ValueError(f"items log line {n}: an item check needs doc and item")
            if known is not None and doc not in known:
                raise ValueError(f"items log line {n}: doc {doc!r} is not in the run order")
            per = st.items.setdefault(doc, {})
            per[item] = per.get(item, 0) + 1
            if (doc, item) in st.closed:
                st.checks_after_close += 1
            if per[item] == CHECKS_PER_ITEM + 1:
                st.over_four += 1
    elif kind == "close":
        if not isinstance(doc, str) or not isinstance(item, str):
            raise ValueError(f"items log line {n}: a close needs doc and item")
        if item not in st.items.get(doc, {}):
            raise ValueError(f"items log line {n}: close of {doc}/{item}, never checked")
        st.closed.add((doc, item))
    else:
        raise ValueError(f"items log line {n}: kind {kind!r} is not check | close")


def read_items_log(path: Path | None, known_docs: Iterable[str] | None = None) -> ItemsState:
    """Parse the items-checked log; an absent file is an empty log (no rating yet). Raises ValueError on any line the
    contract does not admit (the meter then refuses)."""
    st = ItemsState()
    if path is None or not Path(path).is_file():
        return st
    known = set(known_docs) if known_docs is not None else None
    for n, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        st.lines += 1
        try:
            rec = json.loads(raw)
        except json.JSONDecodeError:
            raise ValueError(f"items log line {n}: not JSON") from None
        apply_line(st, rec, n, known)
    return st


def doc_rating_reserve(rateable: int, items: Mapping[str, int], closed_items: set[str]) -> int:
    """4 per rateable cut not yet logged + (4 - checks so far) per logged item not CLOSED; a closed item holds 0."""
    held = sum(max(0, CHECKS_PER_ITEM - n) for item, n in items.items() if item not in closed_items)
    return held + CHECKS_PER_ITEM * max(0, int(rateable) - len(items))


# =====================================================================================================================
# the meter of record
# =====================================================================================================================


class V608Meter:
    """Thread-safe; the interface leg L-608P's document unit drives (``running`` / ``stopped`` / ``open_total`` /
    ``reserve`` / ``settle`` / ``settle_from_ledger``) plus ``set_rateable``.

    ``reserve(doc, n)`` (n = 6 x asked) re-reads the items-checked log and REFUSES — latching ``stopped`` — when
    ``T + open + n + 36 + rating reserve + fixed owed > cap``. ``prior_rateable`` carries the rateable cuts of documents run
    in earlier roots (their rating reserve is held from the first admission on)."""

    def __init__(
        self,
        cap: int = METER_CAP,
        *,
        ledger_prior: int = 0,
        rehearsal_attempts: int = 0,
        marker_calls: int = 0,
        items_log: Path | None = None,
        known_docs: Iterable[str] | None = None,
        prior_rateable: Mapping[str, int] | None = None,
        fixed: Mapping[str, int] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.cap = int(cap)
        self.stop = self.cap
        self.ledger_prior = int(ledger_prior)
        self.ledger_this = 0
        self.rehearsal_attempts = int(rehearsal_attempts)
        self.marker_calls = int(marker_calls)
        self.items_log = Path(items_log) if items_log is not None else None
        self.known_docs = list(known_docs) if known_docs is not None else None
        self.rateable: dict[str, int] = {
            k: min(int(v), RATEABLE_PER_DOC) for k, v in (prior_rateable or {}).items()
        }
        self.fixed = dict(FIXED if fixed is None else fixed)
        self.open: dict[str, int] = {}
        self.pending_rating: dict[str, int] = {}
        self.stopped = False
        self.stop_reason: str | None = None
        self.settled: dict[str, dict[str, Any]] = {}
        self.last: dict[str, Any] = {}
        #: called ONCE with the reason the moment the stop latches (the leg writes a METER_STOPPED marker: Fable r1 NIT-2)
        self.on_stop: Callable[[str], None] | None = None
        #: called at every admission with (doc, gateway reservation, rating hold) — the leg writes <root>/OPEN.json so ANOTHER
        #: process's meter (the rating lane's) sees the reservation in flight (Fable branch r2 MINOR-2)
        self.on_open: Callable[[str, int, int], None] | None = None
        try:
            self._items = read_items_log(self.items_log, self.known_docs)
        except (
            ValueError
        ) as exc:  # an unreadable log REFUSES every admission (status() reports the error)
            self._items = ItemsState()
            self.stopped, self.stop_reason = True, f"items log unreadable: {exc}"

    # ---- readings ---------------------------------------------------------------------------------------------------
    def _refresh(self) -> None:
        self._items = read_items_log(self.items_log, self.known_docs)

    def _latch(self, reason: str) -> None:
        """LATCH the stop and call ``on_stop`` ONCE (every latch path: a refused admission AND an unreadable log — Fable
        branch r2 NIT-1, so the leg's METER_STOPPED marker is written for both)."""
        first = not self.stopped
        self.stopped, self.stop_reason = True, reason
        if first and self.on_stop is not None:
            self.on_stop(reason)

    def _refresh_or_latch(self) -> None:
        """Re-read the log for a READING (T); an unreadable log keeps the last reading and LATCHES the stop."""
        try:
            self._refresh()
        except ValueError as exc:
            self._latch(f"items log unreadable: {exc}")

    def _fixed_owed(self, st: ItemsState | None = None) -> int:
        st = self._items if st is None else st
        spent = {
            "controls": st.by_purpose.get("control", 0),
            "reviews": st.by_purpose.get("review", 0),
            "rehearsal": self.rehearsal_attempts,
            "rehearsal_checks": st.by_purpose.get("rehearsal", 0),
            "marker": self.marker_calls,
        }
        return sum(max(0, int(b) - int(spent.get(k, 0))) for k, b in self.fixed.items())

    def _rating_reserve(self, st: ItemsState | None = None) -> int:
        st = self._items if st is None else st
        total = sum(self.pending_rating.values())
        for doc, k in self.rateable.items():
            closed = {i for d, i in st.closed if d == doc}
            total += doc_rating_reserve(k, st.items.get(doc, {}), closed)
        return total

    def _total(self, st: ItemsState | None = None) -> int:
        st = self._items if st is None else st
        return self.ledger_prior + self.ledger_this + st.checks + self.marker_calls

    @property
    def running(self) -> int:
        """T — every call spent so far (gateway attempts + items checked + marker), the log RE-READ (a stale count would
        under-report the spend; an unreadable log keeps the last reading and latches the stop)."""
        with self._lock:
            self._refresh_or_latch()
            return self._total()

    @property
    def open_total(self) -> int:
        with self._lock:
            return sum(self.open.values())

    def status(self) -> dict[str, Any]:
        with self._lock:
            try:
                self._refresh()
            except ValueError as exc:
                return {"error": str(exc), "cap": self.cap, "stopped": self.stopped}
            t, res, owed = self._total(), self._rating_reserve(), self._fixed_owed()
            open_ = sum(self.open.values())
            return {
                "T": t,
                "ledger_attempts": self.ledger_prior + self.ledger_this,
                "items_checked": self._items.checks,
                "items_by_purpose": dict(sorted(self._items.by_purpose.items())),
                "marker_calls": self.marker_calls,
                "open": open_,
                "rating_reserve": res,
                "fixed_owed": owed,
                "committed": t + open_ + res + owed,
                "headroom": self.cap - (t + open_ + res + owed),
                "cap": self.cap,
                "stopped": self.stopped,
                "stop_reason": self.stop_reason,
                "checks_after_close": self._items.checks_after_close,
                "items_over_four_checks": self._items.over_four,
            }

    # ---- admission ----------------------------------------------------------------------------------------------------
    def reserve(self, doc: str, n: int) -> bool:
        with self._lock:
            if doc in self.open:
                raise ValueError(f"{doc}: a reservation is already open")
            if self.stopped:
                return False
            try:
                self._refresh()
            except ValueError as exc:
                self._latch(f"items log unreadable: {exc}")
                return False
            prev = self.rateable.pop(doc, None)  # a re-run supersedes its earlier reading
            t, res, owed = self._total(), self._rating_reserve(), self._fixed_owed()
            open_ = sum(self.open.values())
            need = t + open_ + int(n) + DOC_RATING_RESERVE + res + owed
            self.last = {
                "doc": doc,
                "T": t,
                "open": open_,
                "reservation": int(n),
                "doc_rating": DOC_RATING_RESERVE,
                "rating_reserve": res,
                "fixed_owed": owed,
                "need": need,
                "cap": self.cap,
            }
            if need > self.cap:
                if prev is not None:
                    self.rateable[doc] = prev
                self._latch(f"{doc}: need {need} > {self.cap}")
                return False
            self.open[doc] = int(n)
            self.pending_rating[doc] = DOC_RATING_RESERVE
            if self.on_open is not None:
                self.on_open(doc, int(n), DOC_RATING_RESERVE)
            return True

    def _close(self, doc: str, calls: int, how: str) -> int:
        with self._lock:
            if doc not in self.open:
                raise ValueError(f"{doc}: no open reservation to settle")
            reserved = self.open.pop(doc)
            self.ledger_this += int(calls)
            self.settled[doc] = {
                "reserved": reserved,
                "calls": int(calls),
                "how": how,
                "over_reservation": int(calls) > reserved,
            }
            self._refresh_or_latch()
            return self._total()

    def settle(self, doc: str, calls: int) -> int:
        """Close the gateway reservation with the document's exact attempts; its 36 stays held until ``set_rateable``."""
        return self._close(doc, calls, "prep.calls + non-final")

    def settle_from_ledger(self, doc: str, n: int) -> int:
        """A RAISED document: close with its ledger delta (final + non-final); nothing of it is rateable."""
        running = self._close(doc, n, "ledger")
        self.set_rateable(doc, 0)
        return running

    def set_rateable(self, doc: str, k: int) -> None:
        """Replace the document's held 36 by 4 per rateable cut (k capped at 9)."""
        with self._lock:
            self.pending_rating.pop(doc, None)
            self.rateable[doc] = min(max(0, int(k)), RATEABLE_PER_DOC)


# =====================================================================================================================
# run roots (unit rows, ledgers) — shared by the leg's seeding and the read phase
# =====================================================================================================================


def unit_rows(run_root: Path) -> list[dict[str, Any]]:
    raw = Path(run_root) / LEG / "raw.jsonl"
    if not raw.is_file():
        return []
    rows = [json.loads(x) for x in raw.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [r for r in rows if r.get("unit_id")]


def root_attempts(run_root: Path) -> int:
    c = ps.ledger_counts(ps.root_ledger(run_root))
    return c["calls"] + c["attempts_nonfinal"]


def rateable_from_roots(run_roots: Iterable[Path]) -> dict[str, int]:
    """doc -> rateable cuts of its LAST completed unit over the roots in order (an errored unit reads 0)."""
    out: dict[str, int] = {}
    for root in run_roots:
        for u in unit_rows(root):
            doc = str(u.get("doc") or u.get("unit_id"))
            if u.get("meter_stop") or u.get("engine_stop") or u.get("capture_stop"):
                continue
            out[doc] = int(u.get("rateable") or 0) if u.get("records") is not None else 0
    return out


def usable_from_roots(run_roots: Iterable[Path]) -> dict[str, set[str]]:
    """doc -> the figure paths of its LAST completed unit's ``usable_items`` (the only items the rating lane may check;
    rehearsal roots never contribute)."""
    out: dict[str, set[str]] = {}
    for root in run_roots:
        if is_rehearsal(root):
            continue
        for u in unit_rows(root):
            if u.get("records") is None:
                continue
            out[str(u.get("doc"))] = {str(it["path"]) for it in (u.get("usable_items") or [])}
    return out


def admit_rating_batch(
    batch: Sequence[Mapping[str, Any]], *, meter: V608Meter, usable: Mapping[str, Iterable[str]]
) -> str | None:
    """THE RATING-SIDE GUARD (Fable branch r1 MINOR-1; the contract lane V3 MUST call before every batch). ``batch`` = the
    log records the batch will append (``check`` lines, one per agent call, and any ``close`` lines). Returns a REFUSAL
    (str) or None. Refused when: a record the log contract does not admit; an item outside its document's
    ``usable_items``; more than 9 items on a document; an item past its 4th check or checked after its close; or the log
    with the batch applied would leave T + open + rating reserve + fixed owed above the cap (which also refuses
    T + len(batch) > 12,000) — so a batch never eats calls reserved for other items, controls or reviews."""
    with meter._lock:
        try:
            meter._refresh()
        except ValueError as exc:
            return f"items log unreadable: {exc}"
        st = copy.deepcopy(meter._items)
        known = set(meter.known_docs) if meter.known_docs is not None else None
        before_after_close = st.checks_after_close
        allowed = {d: set(v) for d, v in usable.items()}
        for n, rec in enumerate(batch, start=1):
            try:
                apply_line(st, rec, n, known)
            except ValueError as exc:
                return f"batch record {n}: {exc}"
            if rec.get("kind") == "check" and rec.get("purpose") == "item":
                doc, item = str(rec["doc"]), str(rec["item"])
                if item not in allowed.get(doc, set()):
                    return f"batch record {n}: {doc}/{item} is not in the document's usable_items"
                if len(st.items[doc]) > RATEABLE_PER_DOC:
                    return f"batch record {n}: {doc} would carry more than {RATEABLE_PER_DOC} rated items"
                if st.items[doc][item] > CHECKS_PER_ITEM:
                    return f"batch record {n}: {doc}/{item} past its {CHECKS_PER_ITEM}th check"
                if st.checks_after_close > before_after_close:
                    return f"batch record {n}: {doc}/{item} checked after its close"
        t = meter._total(st)
        if t > meter.cap:
            return f"T + len(batch) = {t} > {meter.cap}"
        committed = t + sum(meter.open.values()) + meter._rating_reserve(st) + meter._fixed_owed(st)
        if committed > meter.cap:
            return f"the batch would spend reserved calls: committed {committed} > {meter.cap}"
        return None


def append_rating_batch(
    batch: Sequence[Mapping[str, Any]], *, meter: V608Meter, usable: Mapping[str, Iterable[str]]
) -> str | None:
    """Admit (``admit_rating_batch``) and APPEND the batch's lines to the meter's items log BEFORE any dispatch, under an
    exclusive lock held across both (a crashed batch over-counts, never under-counts). Returns the refusal or None."""
    if meter.items_log is None:
        return "the meter has no items log"
    path = Path(meter.items_log)
    path.parent.mkdir(parents=True, exist_ok=True)
    # the lock is a SIDECAR file (Fable branch r2 NIT-2): a refused batch never creates or touches the log itself
    with open(path.with_name(path.name + ".lock"), "a", encoding="utf-8") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            refusal = admit_rating_batch(batch, meter=meter, usable=usable)
            if refusal is not None:
                return refusal
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(dict(r), sort_keys=True) + "\n" for r in batch))
                fh.flush()
                os.fsync(fh.fileno())
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)
    return None


def note_absent_items_log(path: Path | None) -> bool:
    """OI-644: an items-log PATH that does not exist reads as an EMPTY log (correct before the first rating batch, and
    the F-s128-4 shape after it) — NOTE it on stderr so a typo'd path is visible. Returns True when noted."""
    if path is not None and not Path(path).is_file():
        print(
            f"NOTE: items log {path} does not exist: read as an EMPTY log (0 rating items checked) — correct only "
            "before the first rating batch",
            file=sys.stderr,
        )
        return True
    return False


def is_rehearsal(run_root: Path) -> bool:
    ch = Path(run_root) / "chain.json"
    return ch.is_file() and bool(json.loads(ch.read_text(encoding="utf-8")).get("rehearsal"))


def meter_from_roots(
    run_roots: Iterable[Path],
    *,
    items_log: Path | None,
    marker_calls: int,
    known_docs: Iterable[str] | None = None,
    cap: int = METER_CAP,
) -> V608Meter:
    roots = [Path(r) for r in run_roots]
    m = V608Meter(
        cap,
        ledger_prior=sum(root_attempts(r) for r in roots),
        rehearsal_attempts=sum(root_attempts(r) for r in roots if is_rehearsal(r)),
        marker_calls=marker_calls,
        items_log=items_log,
        known_docs=known_docs,
        prior_rateable=rateable_from_roots(roots),
    )
    for r in roots:  # Fable branch r2 MINOR-2: a document IN FLIGHT in a leg holds its whole reservation here too
        x = inflight(r)
        if x is not None:
            m.open[f"inflight:{r.name}:{x['doc']}"] = int(x["reservation"]) + int(x["rating_hold"])
    return m


OPEN_FILE = "OPEN.json"


def inflight(run_root: Path) -> dict[str, Any] | None:
    """The live in-flight reservation of a leg root: <root>/OPEN.json ({doc, reservation, rating_hold}) whose document has NO
    completed unit row in that root yet (once its row is written, the ledger and the rateable count carry it — the leg also
    removes the file at chain end). A crashed leg's stale OPEN.json keeps holding its reservation: conservative by design."""
    f = Path(run_root) / OPEN_FILE
    if not f.is_file():
        return None
    x = json.loads(f.read_text(encoding="utf-8"))
    done = {str(u.get("doc")) for u in unit_rows(run_root)}
    return None if str(x.get("doc")) in done else x


# =====================================================================================================================
# counts (no text): per group, per publisher — the chunk COUNTS line (MINOR-3) and the read phase
# =====================================================================================================================

_COUNT_KEYS = ("docs", "docs_with_cut", "docs_with_usable", "cuts", "usable", "rateable")


def fold_counts(units: Iterable[Mapping[str, Any]], key: str) -> dict[str, dict[str, int]]:
    """``key`` "group" | "publisher": docs run (a FigureCall reading exists), docs with a cut / a usable cut, cuts, usable
    cuts, rateable cuts (<= 9 per document). Errored / stopped units are not run documents."""
    out: dict[str, dict[str, int]] = {}
    for u in units:
        if u.get("records") is None:
            continue
        rc = u["records"]
        a = out.setdefault(str(u.get(key) or "unknown"), dict.fromkeys(_COUNT_KEYS, 0))
        a["docs"] += 1
        a["docs_with_cut"] += 1 if rc.get("cuts") else 0
        a["docs_with_usable"] += 1 if rc.get("usable_cuts") else 0
        a["cuts"] += int(rc.get("cuts") or 0)
        a["usable"] += int(rc.get("usable_cuts") or 0)
        a["rateable"] += int(u.get("rateable") or 0)
    return dict(sorted(out.items()))


def counts_line(label: str, units: list[Mapping[str, Any]]) -> list[str]:
    """The per-chunk COUNTS lines (plan V2 + Fable r1 MINOR-3): by GROUP, then by PUBLISHER — cut-document yield per
    publisher, so a batch-2 list (if ever needed) is drawn toward the publishers that cut."""

    def fmt(d: Mapping[str, Mapping[str, int]]) -> str:
        return "; ".join(
            f"{k} docs {v['docs']} cut-docs {v['docs_with_cut']} usable-docs {v['docs_with_usable']} "
            f"usable {v['usable']} rateable {v['rateable']}"
            for k, v in d.items()
        )

    return [
        f"== COUNTS {label} BY GROUP: {fmt(fold_counts(units, 'group'))}",
        f"== COUNTS {label} BY PUBLISHER: {fmt(fold_counts(units, 'publisher'))}",
    ]


def read_roots(
    run_roots: list[Path], *, items_log: Path | None, marker_calls: int
) -> dict[str, Any]:
    """Every root in order: the LAST completed unit of each document is its reading; spend over every root."""
    latest: dict[str, dict[str, Any]] = {}
    stops: list[dict[str, str]] = []
    roots: list[dict[str, Any]] = []
    capture = collections.Counter()
    for root in run_roots:
        units = unit_rows(root)
        led = ps.ledger_counts(ps.root_ledger(root))
        metered = sum(int(u.get("calls_metered") or 0) for u in units)
        final = sum(int(u.get("calls_final") or 0) for u in units)
        roots.append(
            {
                "root": Path(root).name,
                "rehearsal": is_rehearsal(root),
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
            for k in ("meter_stop", "engine_stop", "capture_stop"):
                if u.get(k):
                    stops.append({"root": Path(root).name, "doc": doc, "kind": k})
            if u.get("records") is not None:
                latest[doc] = u
    for u in latest.values():
        cap = u.get("capture") or {}
        capture["documents"] += 1
        capture["parity_ok"] += 1 if cap.get("parity_ok") else 0
        for k in ("first_cuts", "first_captured", "retry_cuts", "retry_captured"):
            capture[k] += int(cap.get(k) or 0)
    units_latest = list(latest.values())
    meter = meter_from_roots(run_roots, items_log=items_log, marker_calls=marker_calls)
    return {
        "counting_rule": COUNTING_RULE,
        "by_group": fold_counts(units_latest, "group"),
        "by_publisher": fold_counts(units_latest, "publisher"),
        "capture": dict(capture),
        "meter": meter.status(),
        "stops": stops,
        "roots": roots,
        "ledger_cross_check_ok": all(r["ledger_equals_meter"] for r in roots),
        "capture_parity_ok": capture["documents"] == capture["parity_ok"],
    }


def render(reading: Mapping[str, Any]) -> str:
    out = [
        "OI-608 VALIDATION (pair A) — LEG L-608V READING (COUNTS ONLY; the verdict is score_v608's, not this)",
        reading["counting_rule"],
        "",
        "PER DOCUMENT GROUP",
    ]
    for g, a in reading["by_group"].items():
        out.append(f"  {g}: " + "  ".join(f"{k} {a[k]}" for k in _COUNT_KEYS))
    out += ["", "PER PUBLISHER (Fable r1 MINOR-3)"]
    for p, a in reading["by_publisher"].items():
        out.append(f"  {p}: " + "  ".join(f"{k} {a[k]}" for k in _COUNT_KEYS))
    m = reading["meter"]
    out += [
        "",
        f"CAPTURE {reading['capture']}  parity on every document: {reading['capture_parity_ok']}",
        f"METER {json.dumps(m, sort_keys=True)}",
        f"stops {len(reading['stops'])} {[s['doc'] + ':' + s['kind'] for s in reading['stops']]}",
        "LEDGER CROSS-CHECK (per root): "
        + ("OK" if reading["ledger_cross_check_ok"] else "MISMATCH (reported, never reconciled)"),
    ]
    for r in reading["roots"]:
        out.append(
            f"  {r['root']}: rehearsal {r['rehearsal']} units {r['units']} final {r['calls_final']} attempts metered "
            f"{r['gateway_attempts_metered']} ledger {r['ledger']} equal {r['ledger_equals_meter']}"
        )
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608_v608", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("order")
    o.add_argument("--from", dest="frm", type=int, default=1)
    o.add_argument("--to", type=int, default=0)
    for name in ("meter", "read"):
        p = sub.add_parser(name)
        p.add_argument("--run-root", action="append", default=[])
        p.add_argument(
            "--items-log",
            required=True,
            help="the rating lane's items-checked log (REQUIRED, OI-644: no default — a meter without it counts no "
            "rating items)",
        )
        p.add_argument("--marker-calls", type=int, default=0)
        if name == "read":
            p.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "order":
        order = run_order()
        for r in select_chunk(order, args.frm, args.to or len(order)):
            print(
                f"{r['pos']}\t{r['id']}\t{r['list']}\t{r['group']}\t{r['publisher']}\t{r['sha256']}"
            )
        return 0
    roots = [Path(x) for x in args.run_root]
    items = Path(args.items_log)
    note_absent_items_log(items)
    if args.cmd == "meter":
        st = meter_from_roots(
            roots,
            items_log=items,
            marker_calls=args.marker_calls,
            known_docs=[r["id"] for r in run_order()],
        ).status()
        print(json.dumps(st, sort_keys=True))
        if "error" in st:
            return 2
        return 3 if st["headroom"] < 0 else 0  # 3 = over-committed: V3 dispatches nothing
    reading = read_roots(roots, items_log=items, marker_calls=args.marker_calls)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "reading.json").write_text(json.dumps(reading, indent=1) + "\n", encoding="utf-8")
    text = render(reading)
    (out / "READING.txt").write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if reading["ledger_cross_check_ok"] and reading["capture_parity_ok"] else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
