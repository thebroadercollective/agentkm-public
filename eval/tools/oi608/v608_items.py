"""OI-608 V608 — the rating side of lane V2's ITEMS-CHECKED LOG: every agent dispatch goes through V2's guard.

THE CONTRACT is lane V2's, called DIRECTLY (eval/tools/oi608_v608.py; its REPORT section 2):
  path     eval/reports/session-128/v608/runs/items-checked.jsonl (gitignored with V2's runs dir)
  lines    schema "v608-items-checked-v1"; ``check`` = ONE agent call (purpose item | control | review | rehearsal; an item check names
           ``doc`` = the run-order id and ``item`` = the figure PATH of its unit row's ``usable_items``); ``close`` = 0 calls,
           the item's label is final.
  guard    ``append_rating_batch(batch, meter=meter_from_roots(...), usable=usable_from_roots(roots))`` ADMITS (refusing a
           malformed line, an item outside usable_items, > 9 items on a document, a 5th check, a check after a close,
           T + len(batch) > 12,000, or a batch that would spend calls reserved for other items / controls / reviews) and
           APPENDS under one lock. A non-None return is a REFUSAL: nothing is appended and the batch is NOT dispatched.

THE DISPATCH PATH (``dispatch``): build the batch's check lines from the key (an H item -> its ``v2_item`` path; a control
-> purpose control) -> ``append_rating_batch`` -> only on None: the figpilot-style dispatch-log.tsv row (an ADDITIONAL record)
-> the controller dispatches the agent. Closes go through the same guard (v608_lists: after A/B for un-routed items, after
C for items C settles, ``close-f`` after the adjudicator). Reviews and the C5 rehearsal's agent runs are check lines too
(purpose review; purpose rehearsal — V2's FIXED rehearsal_checks 30, never the run's controls).

    python eval/tools/oi608/v608_items.py dispatch --key <key> --batch-id 001 --role rater-A --run-root R [...] \
        --marker-calls N --items-log F [--tsv-log F]
    python eval/tools/oi608/v608_items.py review --id plan-r1 [--run-root R ...] --marker-calls N --items-log F
    python eval/tools/oi608/v608_items.py validate --items-log F
``--items-log`` is REQUIRED on EVERY subcommand (OI-644 + Fable branch review r1 MINOR-3, session 130): ONE policy, one meter
of record — the meter / read / list CLIs require it too, so a subcommand defaulting to the session-128 log would append
checks the next instrument's meter never reads (F-s128-4 from the other side).
    python eval/tools/oi608/v608_items.py redispatch --key <key> --batch-id c001 --role rater-C --attempt 1 \
        --reason "<why the agent failed>" --run-root R [...] --marker-calls N --items-log F [--tsv-log F]
Exit codes: 0 admitted / appended (or a re-dispatch ALREADY ISSUED), 20 refused by V2's guard, 3 refused (key / usage),
2 usage.

THE RE-DISPATCH PATH (OI-644, session 130; ``redispatch``): a FAILED rater-C or adjudicator agent (no output file, or one
that is not a valid result for its batch: not JSON, another rater letter, a missing / extra / repeated id, a value outside
the rubric's vocabulary) is re-issued for EXACTLY its batch — the same batch file, the same output path — by a FRESH
agent. Before any write it REFUSES: a role other than rater-C / adjudicator; a batch never dispatched (no check line of it
in the items log); an empty reason; an attempt that is not the next one (1, 2, ... per batch); a batch whose output is
ALREADY a valid result (a re-issue would double-count it); another file in the rater's output dir rating any id of the
batch (the scorer would read it twice). Then, in order: the failed output (if any) is MOVED out of the rater dir into
``<key dir>/redispatch-quarantine/<L>-<batch>.before-r<N>.json`` with a meta record ``<L>-<batch>.r<N>.json`` (reason,
problem, sha256 — the key dir is unknown to the agents, so the fresh agent cannot read the failed one's labels); ONE
``redispatch`` check line per batch row goes through V2's guard (counted in T, held OUT of the items' 4 checks and their
rating reserve — the re-issue spends headroom only; a guard refusal puts the failed output BACK and removes the meta);
then the tsv row ``<L>-<batch>#r<N>``. IDEMPOTENT: the same command again (same attempt) appends nothing and reports
ALREADY ISSUED (completing a missing tsv row after a crash). Snapshot the rater_postcheck watch dirs AFTER this command and
BEFORE the agent dispatch (the quarantine move is this command's own write). The order is a convenience, NOT a confinement
property (Fable r1 NIT-3): a snapshot taken BEFORE this command makes ``compare`` report the quarantine move as an extra
watched change — a FALSE problem in the fail-safe direction (it flags a change the controller made, never hides one an
agent made), so read such a report against this command's printed quarantine / meta paths, not as a leak.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import oi608_v608 as v2  # noqa: E402 — lane V2's meter of record and guard (merged at 7f6f6611c)
from oi608 import v608_common as vc  # noqa: E402
from oi608 import v608_dispatch as vd  # noqa: E402

RUNS_DIR = vc.REPO / "eval" / "reports" / "session-128" / "v608" / "runs"
#: V608's (session 128) items log — a RECORD of where that instrument's log lives, never a default (OI-644 / r1 MINOR-3)
ITEMS_LOG = RUNS_DIR / "items-checked.jsonl"
SCHEMA = v2.ITEMS_SCHEMA
ROLE_LETTER = {"rater-A": "A", "rater-B": "B", "rater-C": "C", "adjudicator": "F"}
BATCH_KIND = {"rater-A": "AB", "rater-B": "AB", "rater-C": "C", "adjudicator": "F"}
EXIT_REFUSED_ADMIT = 20
#: OI-644: the roles a failed agent of which is re-issued (A / B batches are outside this path's scope)
REDISPATCH_ROLES = ("rater-C", "adjudicator")
REDISPATCH_PURPOSE = "redispatch"
QUARANTINE_DIR = "redispatch-quarantine"


class ItemsRefused(vc.V608Refused):
    """The request cannot be turned into log lines (unknown batch / role, a re-dispatch)."""


class AdmitRefused(vc.V608Refused):
    """V2's guard refused the batch: nothing was appended and the batch must NOT be dispatched."""


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_line(
    purpose: str,
    role: str,
    batch: str,
    doc: str | None = None,
    item: str | None = None,
    utc: str | None = None,
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "kind": "check",
        "purpose": purpose,
        "role": role,
        "doc": doc,
        "item": item,
        "batch": batch,
        "utc": utc or utc_now(),
    }


def close_line(doc: str, item: str) -> dict[str, Any]:
    return {"schema": SCHEMA, "kind": "close", "doc": doc, "item": item}


def rehearsal_lines(rater: str, batch: str, rows: int) -> list[dict[str, Any]]:
    """The C5 rehearsal's agent run (one throwaway 15-row batch per template): ONE purpose-``rehearsal`` check per row."""
    return [check_line("rehearsal", f"rehearsal:{rater}", batch) for _ in range(int(rows))]


def item_ref(it: Mapping[str, Any]) -> tuple[str, str]:
    """(doc, item) of an H key item in V2's terms: the run-order id and the usable_items figure path."""
    return str(it["doc_id"]), str(it["v2_item"])


def batch_check_lines(
    key: Mapping[str, Any], batch_id: str, role: str, utc: str | None = None
) -> list[dict[str, Any]]:
    """ONE check line per row of the batch: an H item -> purpose item; a K1 / K2 control -> purpose control."""
    if role not in ROLE_LETTER:
        raise ItemsRefused(f"unknown role {role!r} (rater-A / rater-B / rater-C / adjudicator)")
    b = (key.get("batches") or {}).get(batch_id)
    if not b:
        raise ItemsRefused(f"batch {batch_id} is not in the key")
    if b["kind"] != BATCH_KIND[role]:
        raise ItemsRefused(f"batch {batch_id} is a {b['kind']} batch, not {role}'s")
    letter = ROLE_LETTER[role]
    out = []
    for i in b["ids"]:
        it = key["items"][i]
        if it["role"] == "H":
            doc, item = item_ref(it)
            out.append(check_line("item", letter, f"{letter}-{batch_id}", doc, item, utc))
        else:
            out.append(check_line("control", letter, f"{letter}-{batch_id}", None, None, utc))
    return out


def submit(
    lines: Sequence[Mapping[str, Any]],
    *,
    run_roots: Sequence[Path],
    items_log: Path,
    marker_calls: int,
) -> dict[str, Any]:
    """V2's ``append_rating_batch`` over a meter built from EVERY run root (``meter_from_roots``) and the roots' usable
    items (``usable_from_roots``). Raises AdmitRefused with V2's refusal text; returns V2's meter status after the append."""
    roots = [Path(r) for r in run_roots]
    meter = v2.meter_from_roots(roots, items_log=Path(items_log), marker_calls=int(marker_calls))
    refusal = v2.append_rating_batch(list(lines), meter=meter, usable=v2.usable_from_roots(roots))
    if refusal is not None:
        raise AdmitRefused(refusal)
    return meter.status()


def dispatch(
    key_path: Path,
    batch_id: str,
    role: str,
    *,
    run_roots: Sequence[Path],
    marker_calls: int,
    items_log: Path,
    tsv_log: Path | None = vd.DISPATCH_LOG,
) -> dict[str, Any]:
    """V2's guard ADMITS and APPENDS the batch's check lines; only then the tsv record. Dispatch the agent only after this
    returns (an AdmitRefused / ItemsRefused means: do NOT dispatch)."""
    key = vc.load_json(key_path)
    lines = batch_check_lines(key, batch_id, role)
    tsv_id = f"{ROLE_LETTER[role]}-{batch_id}"
    hint = "a failed C / F agent's batch is re-issued with `redispatch` (OI-644)"
    if tsv_log is not None and any(r["batch_id"] == tsv_id for r in vd.read_rows(tsv_log)):
        raise ItemsRefused(f"batch {tsv_id} is already dispatched ({hint})")
    if any(r.get("batch") == tsv_id for r in log_records(items_log)):
        raise ItemsRefused(f"batch {tsv_id} is already dispatched in the items log ({hint})")
    st = submit(lines, run_roots=run_roots, items_log=items_log, marker_calls=marker_calls)
    if tsv_log is not None:
        vd.append(role, tsv_id, len(lines), float(st.get("T") or 0), tsv_log)
    return {
        "batch": batch_id,
        "role": role,
        "checks_appended": len(lines),
        "items": sum(1 for x in lines if x["purpose"] == "item"),
        "controls": sum(1 for x in lines if x["purpose"] == "control"),
        "meter_after": {
            k: st.get(k) for k in ("T", "items_checked", "rating_reserve", "fixed_owed", "headroom")
        },
    }


def log_records(items_log: Path) -> list[dict[str, Any]]:
    """Every record of the items log, after V2's own parse admitted the whole file (a malformed log raises ValueError)."""
    path = Path(items_log)
    v2.read_items_log(path)
    if not path.is_file():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def output_path(key: Mapping[str, Any], batch_id: str, role: str) -> Path:
    """Where the batch's agent writes its result: ``<blind>/<the rater's output dir>/<L>-<batch>.json`` (the templates)."""
    letter = ROLE_LETTER[role]
    return Path(key["blind_dir"]) / key["rater_dirs"][letter] / f"{letter}-{batch_id}.json"


def _rating_ids(path: Path) -> list[Any] | None:
    """The ``id`` of every rating in a rating file (ids only, never a label), or None when it cannot be read."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("ratings"), list):
        return None
    return [r.get("id") if isinstance(r, dict) else None for r in doc["ratings"]]


def result_problem(key: Mapping[str, Any], batch_id: str, role: str) -> str | None:
    """None when the batch's output file is a VALID result — what ``v608_common.load_rater_dir`` admits for exactly this
    batch: JSON, ``rater`` = the role's letter, every batch id rated once and no other id, every q3 / q5 inside the
    rubric's closed vocabularies. Otherwise the problem (counts only, never a label)."""
    from oi608 import heldout_common as hc

    p = output_path(key, batch_id, role)
    if not p.is_file():
        return "absent"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "not JSON"
    letter = ROLE_LETTER[role]
    if not isinstance(doc, dict) or doc.get("rater") != letter:
        return f"not a rater-{letter} file"
    ratings = doc.get("ratings")
    if not isinstance(ratings, list) or not all(isinstance(r, dict) for r in ratings):
        return "no ratings list"
    ids = [r.get("id") for r in ratings]
    want = set(key["batches"][batch_id]["ids"])
    if len(ids) != len(set(ids)):
        return "an id rated twice"
    if set(ids) != want:
        return (
            f"rated {len(set(ids) & want)} of {len(want)} batch ids "
            f"({len(set(ids) - want)} outside the batch)"
        )
    if any(r.get("q3") not in hc.Q3_STATES or r.get("q5") not in hc.Q5_KINDS for r in ratings):
        return "a value outside the rubric's vocabulary"
    return None


def redispatch_lines(
    key: Mapping[str, Any],
    batch_id: str,
    role: str,
    *,
    attempt: int,
    reason: str,
    utc: str | None = None,
) -> list[dict[str, Any]]:
    """ONE ``redispatch`` check line per batch row (an H item names its doc / item; a control names neither)."""
    letter = ROLE_LETTER[role]
    return [
        {
            **x,
            "purpose": REDISPATCH_PURPOSE,
            "batch": f"{letter}-{batch_id}#r{int(attempt)}",
            "redispatch_of": f"{letter}-{batch_id}",
            "attempt": int(attempt),
            "reason": reason,
        }
        for x in batch_check_lines(key, batch_id, role, utc)
    ]


def redispatch(
    key_path: Path,
    batch_id: str,
    role: str,
    *,
    attempt: int,
    reason: str,
    run_roots: Sequence[Path],
    marker_calls: int,
    items_log: Path,
    tsv_log: Path | None = vd.DISPATCH_LOG,
) -> dict[str, Any]:
    """OI-644: re-issue EXACTLY one failed C / F agent's batch (the module docstring's THE RE-DISPATCH PATH). Dispatch the
    fresh agent only after a return with ``already_issued`` False. Raises ItemsRefused / AdmitRefused (do NOT dispatch)."""
    if role not in REDISPATCH_ROLES:
        raise ItemsRefused(f"a re-dispatch is for rater-C or adjudicator batches, not {role!r}")
    why = str(reason or "").strip()
    if not why:
        raise ItemsRefused("a re-dispatch needs a reason (why the agent failed)")
    attempt = int(attempt)
    if attempt < 1:
        raise ItemsRefused(f"attempt {attempt}: attempts count from 1")
    key = vc.load_json(key_path)
    letter = ROLE_LETTER[role]
    orig = f"{letter}-{batch_id}"
    lines = redispatch_lines(key, batch_id, role, attempt=attempt, reason=why)
    recs = log_records(items_log)
    if not any(r.get("batch") == orig for r in recs):
        raise ItemsRefused(
            f"batch {orig} was never dispatched (no check line in the items log): dispatch it first"
        )
    done = sorted({int(r.get("attempt") or 0) for r in recs if r.get("redispatch_of") == orig})
    tsv_id = f"{orig}#r{attempt}"
    problem = result_problem(key, batch_id, role)
    if attempt in done:  # IDEMPOTENT replay: nothing appended (a crash-missed tsv row is completed)
        tsv_done = tsv_log is None or any(r["batch_id"] == tsv_id for r in vd.read_rows(tsv_log))
        if not tsv_done and tsv_log is not None:
            vd.append(role, tsv_id, len(lines), 0.0, tsv_log)
        return {
            "batch": batch_id,
            "role": role,
            "attempt": attempt,
            "already_issued": True,
            "result": problem or "valid",
            "tsv_completed": not tsv_done,
        }
    nxt = (done[-1] if done else 0) + 1
    if attempt != nxt:
        raise ItemsRefused(f"attempt {attempt} for {orig}: the next attempt is {nxt}")
    if problem is None:
        raise ItemsRefused(
            f"batch {orig} already has a valid result: a re-dispatch would double-count it"
        )
    out = output_path(key, batch_id, role)
    want = set(key["batches"][batch_id]["ids"])
    for other in sorted(out.parent.glob("*.json")):
        if other.name == out.name:
            continue
        ids = _rating_ids(other)
        if ids is None:
            raise ItemsRefused(f"another rating file in the rater dir is unreadable: {other.name}")
        if want & {i for i in ids if isinstance(i, str)}:
            raise ItemsRefused(
                f"another rating file in the rater dir ({other.name}) rates ids of {orig}: the scorer would "
                "read them twice"
            )
    qdir = Path(key_path).parent / QUARANTINE_DIR
    meta = qdir / f"{orig}.r{attempt}.json"
    moved = qdir / f"{orig}.before-r{attempt}.json"
    if meta.exists() and out.exists():
        raise ItemsRefused(
            f"{meta.name} exists (an earlier run of this attempt quarantined the failed output) and a NEW output "
            "is present: resolve by hand"
        )
    if out.exists() and moved.exists():
        raise ItemsRefused(f"{moved.name} already exists in the quarantine")
    qdir.mkdir(parents=True, exist_ok=True)
    sha = vc.sha256_file(out) if out.exists() else None
    if sha is not None:
        shutil.move(str(out), str(moved))
    # Fable r1 NIT-1: report what IS in the quarantine — a re-run of an attempt whose earlier run crashed after the move
    # (meta written, no check line yet) finds the moved file there, though this run moved nothing
    quarantined = moved.exists()
    if not meta.exists():
        record = {
            "batch": orig,
            "role": role,
            "attempt": attempt,
            "reason": why,
            "prior_problem": problem,
            "quarantined_sha256": sha,
            "utc": utc_now(),
        }
        meta.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
    try:
        st = submit(lines, run_roots=run_roots, items_log=items_log, marker_calls=marker_calls)
    except AdmitRefused:
        if (
            moved.exists()
        ):  # put the failed output BACK (whichever run moved it): nothing of this attempt remains
            shutil.move(str(moved), str(out))
        meta.unlink(missing_ok=True)
        raise
    if tsv_log is not None:
        vd.append(role, tsv_id, len(lines), float(st.get("T") or 0), tsv_log)
    return {
        "batch": batch_id,
        "role": role,
        "attempt": attempt,
        "already_issued": False,
        "prior_problem": problem,
        "quarantined": quarantined,
        "quarantine": str(moved) if quarantined else None,
        "meta": str(meta),
        "checks_appended": len(lines),
        "items": sum(1 for x in lines if x.get("doc") is not None),
        "controls": sum(1 for x in lines if x.get("doc") is None),
        "meter_after": {
            k: st.get(k) for k in ("T", "items_checked", "rating_reserve", "fixed_owed", "headroom")
        },
    }


def append_closes(
    key: Mapping[str, Any],
    ids: Iterable[str],
    *,
    items_log: Path,
    marker_calls: int,
) -> int:
    """One close line per H item in ``ids`` (its label is final), through V2's guard (a close of an item never checked,
    or a malformed one, refuses and nothing is appended). The run roots are the key's."""
    lines = [
        close_line(*item_ref(key["items"][i]))
        for i in sorted(ids)
        if key["items"][i]["role"] == "H"
    ]
    if lines:
        roots = [Path(r) for r in key["run_roots"]]
        submit(lines, run_roots=roots, items_log=items_log, marker_calls=marker_calls)
    return len(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-v608-items", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dispatch")
    d.add_argument("--key", required=True)
    d.add_argument("--batch-id", required=True)
    d.add_argument("--role", required=True, choices=sorted(ROLE_LETTER))
    d.add_argument("--run-root", action="append", required=True)
    d.add_argument("--marker-calls", type=int, required=True)
    d.add_argument(
        "--tsv-log", default=str(vd.DISPATCH_LOG), help="the additional figpilot-style record"
    )
    r = sub.add_parser("review")
    r.add_argument("--id", required=True)
    r.add_argument("--run-root", action="append", default=[])
    r.add_argument("--marker-calls", type=int, required=True)
    r.add_argument(
        "--rehearsal-role",
        default=None,
        help="a C5 rehearsal agent run: its rows as purpose-rehearsal checks",
    )
    r.add_argument("--rows", type=int, default=1)
    v = sub.add_parser("validate")
    for sp in (d, r, v):
        sp.add_argument(
            "--items-log",
            required=True,
            help="the items-checked log of THIS instrument (REQUIRED, OI-644 / Fable r1 MINOR-3: no default)",
        )
    rd = sub.add_parser(
        "redispatch", help="OI-644: re-issue ONE failed rater-C / adjudicator batch"
    )
    rd.add_argument("--key", required=True)
    rd.add_argument("--batch-id", required=True)
    rd.add_argument("--role", required=True, choices=REDISPATCH_ROLES)
    rd.add_argument(
        "--attempt",
        type=int,
        required=True,
        help="1 for the first re-issue of this batch, then 2, ...",
    )
    rd.add_argument("--reason", required=True)
    rd.add_argument("--run-root", action="append", required=True)
    rd.add_argument("--marker-calls", type=int, required=True)
    rd.add_argument(
        "--items-log",
        required=True,
        help="REQUIRED (OI-644): the log the batch was dispatched into",
    )
    rd.add_argument("--tsv-log", default=str(vd.DISPATCH_LOG))
    a = ap.parse_args(argv)
    log = Path(a.items_log)
    try:
        if a.cmd == "dispatch":
            res = dispatch(
                Path(a.key),
                a.batch_id,
                a.role,
                run_roots=[Path(x) for x in a.run_root],
                marker_calls=a.marker_calls,
                items_log=log,
                tsv_log=Path(a.tsv_log),
            )
            print(json.dumps(res, sort_keys=True))
            print("ADMITTED: the check lines are appended — dispatch the agent now")
        elif a.cmd == "redispatch":
            res = redispatch(
                Path(a.key),
                a.batch_id,
                a.role,
                attempt=a.attempt,
                reason=a.reason,
                run_roots=[Path(x) for x in a.run_root],
                marker_calls=a.marker_calls,
                items_log=log,
                tsv_log=Path(a.tsv_log),
            )
            print(json.dumps(res, sort_keys=True))
            if res["already_issued"]:
                print(
                    f"ALREADY ISSUED: attempt {res['attempt']} of this batch is in the items log (result "
                    f"{res['result']}) — nothing appended; dispatch nothing new"
                )
            else:
                print(
                    "RE-DISPATCH ADMITTED: the check lines are appended — dispatch a FRESH agent on the batch now"
                )
        elif a.cmd == "review":
            if a.rehearsal_role:
                lines = rehearsal_lines(a.rehearsal_role, a.id, a.rows)
            else:
                lines = [check_line("review", "review", a.id)]
            roots = [Path(x) for x in a.run_root]
            st = submit(lines, run_roots=roots, items_log=log, marker_calls=a.marker_calls)
            print(json.dumps({"appended": len(lines), "T": st.get("T")}, sort_keys=True))
        else:
            st = v2.read_items_log(log)
            print(
                json.dumps(
                    {
                        "checks": st.checks,
                        "by_purpose": dict(st.by_purpose),
                        "closed": len(st.closed),
                    }
                )
            )
    except AdmitRefused as exc:
        print(f"REFUSE (V2 guard): {exc}", file=sys.stderr)
        return EXIT_REFUSED_ADMIT
    except (vc.V608Refused, ValueError) as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
