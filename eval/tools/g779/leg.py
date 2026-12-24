"""G-779 checker LEG: one configuration's judge over a units file, at the engine's cap, inside an identity bracket.

    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m g779 leg --units <local-only>/units.jsonl --config A1 \\
        --out-dir <local-only>/legs/A1 [--width K] [--repeat-share 0.15]

A unit is ``{"unit": id, "question": str, "sentence": str, "blocks": [{"id", "title", "text"}, ...]}``. Every unit
is asked once (sending 1); then a REPEAT SLICE (a seeded hash of the unit id, about ``--repeat-share`` of the units)
is asked a second time (sending 2), after all of sending 1.

WRITTEN under ``--out-dir`` (which must sit under a ``local-only`` directory: the rows carry unit ids, and unit ids
of a label round are label ids, LANE.09):
  results.jsonl   one line per attempt: call id, unit, sending, verdict, reply class, error class, milliseconds, the
                  driver's occupancy at submission. NEVER the sentence, a block or the reply text.
  leg.json        the configuration and its sha256, the width and where it came from (PLANE.13), the serve identity
                  at the start and at the end with the bracket verdict (PLANE.24), the counts. No text.
RESUME by running the same command: a call that has a verdict, or an error the reply itself caused, is never sent
again; a call whose only lines are request errors IS sent again.

The fan-out is ``km.common.bounded_run`` (OI-390: no serial driver on a live engine). Its width is the running
dispatcher's cap for the alias (``default_width``) or a smaller ``--width``; every call self-admits through the
shared client (PLANE.06). The gateway ledger rows are tagged ``purpose=g779-checker``.

Exit statuses: 0 the leg closed and the bracket is EQUAL; 3 VOID (the bracket is MOVED or UNREAD; rows written);
4 REFUSED before any call; 5 the leg closed with request errors left (rows written; resume).
"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from g779 import checker as C

REPEAT_SEED = "g779/repeat/v1"
REPEAT_SHARE = 0.15
#: an error the reply itself caused is a property of the call at temperature 0: it is not sent again on resume
SETTLED_ERRORS = ("reply_not_closed", "LLMEmptyAnswer")


def in_repeat_slice(unit_id: str, share: float = REPEAT_SHARE) -> bool:
    h = hashlib.sha256(f"{REPEAT_SEED}\x1f{unit_id}".encode()).hexdigest()
    return int(h[:12], 16) / float(16**12) < share


def read_results(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(x) for x in path.open(encoding="utf-8") if x.strip()]


def settled(row: Mapping[str, Any]) -> bool:
    return row.get("verdict") in ("ok", "mark") or row.get("error_class") in SETTLED_ERRORS


def final_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """call id -> its row of record: the LAST settled line, else the last line."""
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        old = out.get(r["cid"])
        if old is None or settled(r) or not settled(old):
            out[r["cid"]] = dict(r)
    return out


def verdicts(rows: Sequence[Mapping[str, Any]], sending: int = 1) -> dict[str, str]:
    """unit -> verdict of one sending (a call with no settled line is ``error``)."""
    return {
        r["unit"]: (r["verdict"] if r["verdict"] in C.VERDICTS else "error")
        for r in final_rows(rows).values()
        if r["sending"] == sending
    }


def repeat_reading(rows: Sequence[Mapping[str, Any]], n_units: int) -> dict[str, Any]:
    """The repeat slice: its share of the units and the share of it with the same verdict in both sendings."""
    v1, v2 = verdicts(rows, 1), verdicts(rows, 2)
    both = [u for u in v2 if u in v1]
    same = sum(v1[u] == v2[u] for u in both)
    return {
        "repeated": len(both),
        "same": same,
        "repeat_share": round(len(both) / n_units, 4) if n_units else 0.0,
        "repeat_same": round(same / len(both), 4) if both else 0.0,
    }


def counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    fin = [r for r in final_rows(rows).values() if r["sending"] == 1]
    return {
        "units": len(fin),
        "verdicts": dict(sorted(Counter(r["verdict"] for r in fin).items())),
        "reply_classes": dict(sorted(Counter(str(r.get("reply_class")) for r in fin).items())),
        "errors_by_class": dict(
            sorted(
                Counter(str(r.get("error_class")) for r in fin if r["verdict"] == "error").items()
            )
        ),
        "attempt_lines": len(rows),
    }


def run_calls(
    calls: Sequence[tuple[str, Mapping[str, Any], int]],
    cfg: C.Config,
    generate: C.Generate,
    width: int,
    results: Path,
) -> Any:
    """Send ``calls`` (call id, unit, sending) not yet settled in ``results``, at most ``width`` in flight."""
    from km.common.bounded_run import bounded_run

    lock = threading.Lock()
    done = {cid for cid, r in final_rows(read_results(results)).items() if settled(r)}

    def fn(call: tuple[str, Mapping[str, Any], int]) -> dict[str, Any]:
        cid, u, sending = call
        t = time.perf_counter()
        v, rc, err = C.judge_once(cfg, generate, u["question"], u["sentence"], u["blocks"])
        return {
            "cid": cid,
            "unit": u["unit"],
            "sending": sending,
            "verdict": v,
            "reply_class": rc,
            "error_class": err,
            "ms": round(1000 * (time.perf_counter() - t)),
        }

    def append(row: dict[str, Any]) -> None:
        with lock, results.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
        if settled(row):
            done.add(row["cid"])

    return bounded_run(
        calls,
        fn,
        k=width,
        log_append=append,
        decided_ids=lambda: set(done),
        unit_id=lambda c: c[0],
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _live(alias: str, requested: int | None) -> tuple[C.Generate, int, dict[str, Any]]:
    """A seam: the shared client's ``generate``, the width and its reading for the live leg."""
    from km.common.bounded_run import default_width
    from km.common.config import load_config
    from km.common.llm import LLMClient

    cfg = load_config()
    llm = LLMClient(cfg, purpose=C.PURPOSE)
    cap = default_width([alias], dispatch_url=cfg.dispatch_url)
    k = cap.k if requested is None else requested
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= cap.k:
        raise ValueError(f"width {requested!r} is outside 1..{cap.k} (the resolved cap)")
    return llm.generate, k, {"k": k, "cap": cap.k, "source": cap.source, "note": cap.note}


def _identity(alias: str) -> dict[str, Any] | None:
    """A seam: the engine's serve identity, read fresh (the route driver's reader, reused)."""
    from d3trials.kmgen_route import _read_identity

    return _read_identity(alias)


def _bracket(start: dict[str, Any] | None, end: dict[str, Any] | None) -> dict[str, Any]:
    from d3trials.kmgen_route import bracket

    return bracket(start, end)


def load_units(path: Path) -> list[dict[str, Any]]:
    units = [json.loads(x) for x in path.open(encoding="utf-8") if x.strip()]
    ids = [u.get("unit") for u in units]
    if len(set(ids)) != len(ids) or any(not isinstance(i, str) or not i for i in ids):
        raise ValueError("unit ids missing or repeated")
    for u in units:
        if not str(u.get("sentence") or "").strip() or not u.get("blocks"):
            raise ValueError(f"unit {u.get('unit')}: no sentence or no block")
    return units


def run_leg(
    units: Sequence[Mapping[str, Any]],
    cfg: C.Config,
    out_dir: Path,
    *,
    width: int | None = None,
    repeat_share: float = REPEAT_SHARE,
    say: Callable[[str], None] = print,
) -> int:
    out_dir = out_dir.resolve()
    if "local-only" not in out_dir.parts:
        say("REFUSED: --out-dir must sit under a local-only directory (unit ids are label ids)")
        return 4
    if cfg.prompt is None:
        say("REFUSED: a number-test-only configuration needs no leg")
        return 4
    try:
        generate, k, wrec = _live(cfg.alias, width)
    except ValueError as e:
        say(f"REFUSED: {e}")
        return 4
    out_dir.mkdir(parents=True, exist_ok=True)
    results, legf = out_dir / "results.jsonl", out_dir / "leg.json"
    sha = C.config_sha256(cfg)
    if legf.is_file():
        old = json.loads(legf.read_text(encoding="utf-8"))
        if old.get("config_sha256") != sha:
            say("REFUSED: --out-dir holds another configuration's leg")
            return 4
    started_at = _now()
    start = _identity(cfg.alias)
    if start is None or start.get("unread_fields"):
        say("REFUSED: the serve identity could not be read at the start: no call made")
        return 4
    say(
        f"g779 leg | config {cfg.name} sha {sha[:12]} alias {cfg.alias} thinking {cfg.thinking} width {wrec['k']} "
        f"cap {wrec['cap']} source {wrec['source']} | units {len(units)} | root {start.get('root')}"
    )
    first = [(f"{u['unit']}#1", u, 1) for u in units]
    second = [(f"{u['unit']}#2", u, 2) for u in units if in_repeat_slice(u["unit"], repeat_share)]
    s1 = run_calls(first, cfg, generate, k, results)
    s2 = run_calls(second, cfg, generate, k, results)
    end = _identity(cfg.alias)
    rows = read_results(results)
    br = _bracket(start, end)
    rec = {
        "config": asdict(cfg),
        "config_sha256": sha,
        "purpose": C.PURPOSE,
        "started_at": started_at,
        "ended_at": _now(),
        "width": wrec,
        "max_in_flight_at_submit": max(
            getattr(s1, "max_in_flight_at_submit", 0), getattr(s2, "max_in_flight_at_submit", 0)
        ),
        "start": start,
        "end": end,
        "bracket": br,
        "counts": counts(rows),
        "repeat": repeat_reading(rows, len(units)),
    }
    legf.write_text(json.dumps(rec, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    say(f"g779 leg | counts {rec['counts']} | repeat {rec['repeat']} | bracket {br['verdict']}")
    if br["verdict"] != "EQUAL":
        return 3
    left = [r for r in final_rows(rows).values() if not settled(r)]
    return 5 if left else 0


def main_leg(
    units_path: str, cfg: C.Config, out_dir: str, width: int | None, repeat_share: float
) -> int:
    try:
        units = load_units(Path(units_path))
    except (OSError, ValueError, json.JSONDecodeError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 4
    return run_leg(units, cfg, Path(out_dir), width=width, repeat_share=repeat_share)
