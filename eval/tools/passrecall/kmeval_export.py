"""Export STORED extract outputs from the model-evaluation instrument's store, for the OI-793 calibration.

The calibration needs real extractions that already exist: two stored runs of the incumbent at a THREE-pass cap
(labels ``run_a`` and ``run_b``: the bar, the known-bad, the rerun) and, for the record, the two stored runs at the
two-pass cap (labels ``twopass_a`` and ``twopass_b``). They sit in the other instrument's SQLite store, on its own
host. This file is the whole export: **standard library only** (it is copied to that host and run there by the
owner), **read only** (every store is opened with ``mode=ro``), and it writes **only under a ``local-only/``
directory** — the exported outputs carry claim text.

    python3 kmeval_export.py --db <store.sqlite> [--db <another.sqlite> ...] \\
        --scoring run_a=<scoring id> --scoring run_b=<scoring id> \\
        [--scoring twopass_a=<scoring id> --scoring twopass_b=<scoring id>] --out <dir>/local-only

For each ``label=<scoring id or unique prefix>`` it finds the one store that holds the scoring, follows it to its run,
and writes

* ``refs.jsonl``        one row per FINISHED extract item: ``{label, scoring_id, run_id, item_id, output}`` — the
                        stored prepare output (the claim set per chunk before resolve), exactly as stored;
* ``judge-rows.jsonl``  one row per scored unit: ``{label, scoring_id, unit_id, judge}`` — that scoring's judge
                        labels per gold fact (the calibration's C1 attribution criterion reads them);
* ``../export-summary.json``  text-free: counts, ids, and what the store says each run WAS — its model name,
                        quantization, candidate model, km_sha, status and pack ids (never its endpoint URL, key
                        reference, name or description), and the scoring's judge id, judge-prompt sha and scorer
                        version. The calibration prints them, so a reading can say whether today's serve and prompt
                        are the stored runs' own.

Exit codes: 0 exported; 2 refused (the output directory is not under ``local-only/``); 3 a scoring was not found, its
prefix matches more than one, or a store could not be read (nothing is written).

The store runs in WAL mode. A read-only open can fail when its ``-shm`` file is missing or not writable by the
caller; the fallback is named in the message: run the export as the store's service user, or export from a copy
made with the sqlite backup command.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

__all__ = ["main", "open_read_only"]

SUITE = "extract"
#: The columns of the store's ``runs`` row that say what the run WAS and carry no text or address.
RUN_FIELDS = ("model_name", "quantization", "candidate_model", "km_sha", "status", "concurrency")
SCORING_FIELDS = ("judge_id", "judge_prompt_sha", "scorer_version")
WAL_FALLBACK = (
    "the store runs in WAL mode and a read-only open needs its -shm file: run this as the store's service user, "
    'or export from a copy made with   sqlite3 <store> ".backup <copy>"   and KMEVAL_DB=<copy>'
)


def open_read_only(path: str | Path) -> sqlite3.Connection:
    """The store, opened so that no statement can write it."""
    conn = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _find(dbs: Sequence[Path], prefix: str) -> list[tuple[Path, str, str]]:
    """Every ``(store, scoring id, run id)`` whose scoring id starts with ``prefix``."""
    hits: list[tuple[Path, str, str]] = []
    for db in dbs:
        conn = open_read_only(db)
        try:
            rows = conn.execute(
                "SELECT id, run_id FROM scorings WHERE id LIKE ? ORDER BY id", (prefix + "%",)
            ).fetchall()
        finally:
            conn.close()
        hits.extend((db, str(r["id"]), str(r["run_id"])) for r in rows)
    return hits


def _loads(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str | bytes) and value else None


def _run_info(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    """The text-free identity of a stored run, or ``None`` when the store holds no ``runs`` row for it."""
    try:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    keys = set(row.keys())
    info: dict[str, Any] = {k: row[k] for k in RUN_FIELDS if k in keys}
    if "pack_ids" in keys:
        info["pack_ids"] = _loads(row["pack_ids"])
    return info


def _scoring_info(conn: sqlite3.Connection, scoring_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM scorings WHERE id = ?", (scoring_id,)).fetchone()
    keys = set(row.keys()) if row is not None else set()
    return {k: (row[k] if k in keys else None) for k in SCORING_FIELDS}


def main(argv: Sequence[str] | None = None) -> int:
    """Parse, export, and turn a store that cannot be read into exit 3 with its fallback (never a traceback)."""
    try:
        return _main(argv)
    except sqlite3.Error as exc:
        print(
            f"NOT EXPORTED: a store could not be read read-only ({exc}); nothing was written. {WAL_FALLBACK}"
        )
        return 3


def _main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kmeval_export", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument(
        "--db", action="append", required=True, help="a store file; repeat for calibration copies"
    )
    ap.add_argument(
        "--scoring",
        action="append",
        required=True,
        help="label=<scoring id or unique prefix>; repeat",
    )
    ap.add_argument(
        "--out", required=True, help="output directory; must be under a local-only/ directory"
    )
    args = ap.parse_args(argv)
    out = Path(args.out)
    if "local-only" not in out.resolve().parts:
        print(
            f"REFUSED: the export carries claim text and must be written under a local-only/ directory: {out}"
        )
        return 2
    dbs = [Path(d) for d in args.db]
    wanted: list[tuple[str, str]] = []
    for spec in args.scoring:
        label, _, prefix = str(spec).partition("=")
        if not label or not prefix:
            print(f"REFUSED: --scoring takes label=<scoring id>, got {spec!r}")
            return 2
        wanted.append((label, prefix))

    resolved: list[tuple[str, Path, str, str]] = []
    for label, prefix in wanted:
        hits = _find(dbs, prefix)
        if len(hits) != 1:
            where = ", ".join(f"{h[1]} in {h[0].name}" for h in hits) or "nowhere"
            print(
                f"NOT EXPORTED: scoring {prefix!r} for label {label!r} was found {len(hits)} times ({where})"
            )
            return 3
        resolved.append((label, *hits[0]))

    refs: list[dict[str, Any]] = []
    judge_rows: list[dict[str, Any]] = []
    summary: dict[str, Any] = {"suite": SUITE, "labels": {}}
    for label, db, scoring_id, run_id in resolved:
        conn = open_read_only(db)
        try:
            items = conn.execute(
                "SELECT item_id, output FROM item_status WHERE run_id = ? AND suite = ? AND status = 'done'"
                " ORDER BY item_id",
                (run_id, SUITE),
            ).fetchall()
            units = conn.execute(
                "SELECT unit_id, judge FROM item_results WHERE scoring_id = ? AND suite = ? ORDER BY unit_id",
                (scoring_id, SUITE),
            ).fetchall()
            not_done = conn.execute(
                "SELECT count(*) FROM item_status WHERE run_id = ? AND suite = ? AND status <> 'done'",
                (run_id, SUITE),
            ).fetchone()[0]
            stored_run = _run_info(conn, run_id)
            scoring = _scoring_info(conn, scoring_id)
        finally:
            conn.close()
        if stored_run is None:
            print(
                f"WARNING: the store holds no runs row for run {run_id} ({label}): its model is NOT recorded"
            )
        for r in items:
            refs.append(
                {
                    "label": label,
                    "scoring_id": scoring_id,
                    "run_id": run_id,
                    "item_id": str(r["item_id"]),
                    "output": _loads(r["output"]),
                }
            )
        for r in units:
            judge_rows.append(
                {
                    "label": label,
                    "scoring_id": scoring_id,
                    "unit_id": str(r["unit_id"]),
                    "judge": _loads(r["judge"]),
                }
            )
        summary["labels"][label] = {
            "db": db.name,
            "scoring_id": scoring_id,
            "run_id": run_id,
            "items": len(items),
            "items_not_done": int(not_done),
            "judge_rows": len(units),
            "stored_run": stored_run,
            "scoring": scoring,
        }
    out.mkdir(parents=True, exist_ok=True)
    (out / "refs.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in refs),
        encoding="utf-8",
    )
    (out / "judge-rows.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in judge_rows),
        encoding="utf-8",
    )
    (out.parent / "export-summary.json").write_text(
        json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    for label, info in summary["labels"].items():
        run = info["stored_run"] or {}
        print(
            f"exported {label}: scoring {info['scoring_id']} run {info['run_id']} from {info['db']}: "
            f"{info['items']} items ({info['items_not_done']} not finished, left out), {info['judge_rows']} judge "
            f"rows; model {run.get('model_name') or 'not recorded'} km_sha {run.get('km_sha') or 'not recorded'}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
