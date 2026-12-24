"""OI-512 / D-RP-2 — the TOP-UP labelling round for the PK pilot (session 112 lane PKL).

Controller ruling D-RP-2 (relayed to lane PKL): the frozen pilot pool is NOT re-pooled before pass
1. Candidates the pool never judged — the S_kg / S_tr arms' hits and the selected-but-unjudged
chunks of the row-1 / row-4 captures — enter through ONE later TOP-UP round with the SAME
instruments (rubric-pass1-oi341x.md, the prepass, blind pass 2 with canaries, pass 3). This module
is that round's pool side. Three subcommands:

``build``
    an arbitrary ``(qid, chunk_id)`` request list (JSONL ``{qid, chunk_id, source}``) -> a top-up
    pool in the labelling pool's row shape. A PAIRED question's request is re-keyed to its NEED
    unit (the unit is graded once, against the need — PK PLAN rev 3 row 2), anything ALREADY
    JUDGED (present in the main labelling pool or in an earlier top-up) is EXCLUDED and counted,
    duplicates collapse (their sources unioned), an unknown qid REFUSES. Chunk text is joined from
    ``km`` through ``oi341_pool_build.chunk_records`` (imported, never re-spelled) inside ONE
    ``READ ONLY`` transaction with a statement timeout, keyed by the chunks' primary key; a chunk
    that is absent, a ``graphic_dropped`` marker, or outside ``oi341_pool_build.pool_predicate()``
    (not retrievable today) is EXCLUDED and counted — never graded. The query text of a row is
    copied from the main labelling pool row (a need unit keeps its NEED block).
``merge-pool``
    main labelling pool + top-up pool(s) -> ONE pool for the fold, every candidate stamped
    ``labelling_round`` (``main`` or the top-up's round name). A ``(qid, chunk_id)`` in two rounds
    REFUSES (a pair is judged once); a top-up qid absent from the main pool REFUSES.
``rounds``
    after the fold: per round, the pooled pairs, pass-1 records, surviving silver records and
    grade >= 2 records — the provenance census (keys only, no text).

How main and top-up labels stay DISTINGUISHABLE: (1) the pairs are disjoint by construction
(``build`` excludes judged pairs, ``merge-pool`` refuses an overlap), so ``(qid, chunk_id)`` names
exactly one round, and the merged pool's ``labelling_round`` stamp is the lookup; (2) the top-up's
pass-1 records sit in their own directory and its pass-2 lanes are numbered disjointly
(``oi341_shards --lane-offset``; the fold's ``merge_canary_registries`` REFUSES a duplicate lane id
or nonce), with its own canary registry; (3) the fold is run TWICE — main-only (the main pool, the
main passes) and merged — so every reading exists with and without the top-up labels.

Pure except ``build``'s one bounded read. No model call.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

__all__ = ["main", "merge_pools", "plan_topup", "round_census"]

MAIN_ROUND = "main"
#: the request's own label for why the pair is being judged (recorded as the candidate's source)
DEFAULT_SOURCE = "topup"

Fetch = Callable[[list[str]], dict[str, dict[str, Any]]]


def _key_map(need_groups: Mapping[str, list[str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for unit, qids in need_groups.items():
        for q in qids:
            out[q] = unit
    return out


def plan_topup(
    requests: Iterable[Mapping[str, Any]],
    main_pool: list[Mapping[str, Any]],
    *,
    prior_topups: Iterable[Mapping[str, Any]] = (),
    need_groups: Mapping[str, list[str]],
    fetch: Fetch,
    sha_to_manifest: Mapping[str, Mapping[str, Any]],
    round_name: str,
    frozen_pools: Iterable[Iterable[Mapping[str, Any]]] = (),
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Requests -> top-up pool rows + a census. ``fetch`` returns chunk rows keyed by chunk_id,
    ALREADY restricted to the pool-eligible universe (``build`` passes the DB read).

    DRIFT GUARD (Fable r1 MINOR 3): the row-4 scorer scores against the FROZEN per-question pool's
    ``(doc, char_start, char_end)``, while a top-up row is joined from the LIVE store. Where a requested
    chunk_id also occurs in a frozen pool (``main_pool`` + ``frozen_pools``, e.g. ``pool.jsonl``), its
    live ``(sha256, char_start, char_end)`` must equal the frozen one; a mismatch is EXCLUDED and
    counted (``excluded_drift`` + ``drifted_chunk_ids``), never silently graded against moved text."""
    if round_name == MAIN_ROUND:
        raise ValueError(f"the top-up round cannot be named {MAIN_ROUND!r}")
    prior = list(prior_topups)
    frozen: dict[str, tuple[str, int, int]] = {}
    for rows in (main_pool, *frozen_pools):
        for r in rows:
            for c in r.get("candidates", []):
                if c.get("sha256") is not None and c.get("char_start") is not None:
                    frozen[str(c["chunk_id"])] = (
                        str(c["sha256"]),
                        int(c["char_start"]),
                        int(c.get("char_end") or 0),
                    )
    rows_by_key = {str(r["qid"]): r for r in main_pool}
    judged = {
        (str(r["qid"]), str(c["chunk_id"]))
        for rows in (main_pool, prior)
        for r in rows
        for c in r.get("candidates", [])
    }
    to_unit = _key_map(need_groups)
    wanted: dict[tuple[str, str], list[str]] = {}
    census: dict[str, Any] = {
        "round": round_name,
        "requests": 0,
        "rekeyed_to_need_unit": 0,
        "already_judged": 0,
        "duplicate_requests": 0,
    }
    unknown: set[str] = set()
    for req in requests:
        census["requests"] += 1
        qid, cid = str(req["qid"]), str(req["chunk_id"])
        key = to_unit.get(qid, qid)
        if key != qid:
            census["rekeyed_to_need_unit"] += 1
        if key not in rows_by_key:
            unknown.add(qid)
            continue
        if (key, cid) in judged:
            census["already_judged"] += 1
            continue
        source = str(req.get("source") or DEFAULT_SOURCE)
        if (key, cid) in wanted:
            census["duplicate_requests"] += 1
            if source not in wanted[(key, cid)]:
                wanted[(key, cid)].append(source)
            continue
        wanted[(key, cid)] = [source]
    if unknown:
        raise ValueError(
            f"REFUSED: request qid(s) in no main labelling-pool row: {sorted(unknown)}"
        )
    records = fetch(sorted({cid for _, cid in wanted}))
    absent = marker = unmapped = 0
    drifted: list[str] = []
    out_rows: dict[str, dict[str, Any]] = {}
    for (key, cid), sources in sorted(wanted.items()):
        record = records.get(cid)
        if record is None:
            absent += 1
            continue
        if record.get("graphic_dropped"):
            marker += 1
            continue
        pinned = frozen.get(cid)
        live = (
            str(record.get("sha256")),
            int(record.get("char_start") or 0),
            int(record.get("char_end") or 0),
        )
        if pinned is not None and pinned != live:
            drifted.append(cid)
            continue
        entry = sha_to_manifest.get(str(record.get("sha256") or ""))
        unmapped += int(entry is None)
        base = rows_by_key[key]
        row = out_rows.setdefault(
            key,
            {
                k: base.get(k)
                for k in (
                    "qid",
                    "query",
                    "language",
                    "pair",
                    "need_id",
                    "member_qids",
                    "member_queries",
                )
                if k in base
            }
            | {"labelling_round": round_name, "candidates": []},
        )
        row["candidates"].append(
            {
                **record,
                "doc": entry.get("path") if entry else None,
                "source_type": entry.get("source_type") if entry else None,
                "no_manifest_row": entry is None,
                "sources": sources,
                "labelling_round": round_name,
            }
        )
    rows = [out_rows[k] for k in sorted(out_rows)]
    for row in rows:
        row["pool_size"] = len(row["candidates"])
    census.update(
        pairs_written=sum(r["pool_size"] for r in rows),
        rows_written=len(rows),
        excluded_absent_or_ineligible=absent,
        excluded_graphic_dropped=marker,
        excluded_drift=len(drifted),
        drifted_chunk_ids=sorted(set(drifted)),
        candidates_without_manifest_row=unmapped,
    )
    return rows, census


def merge_pools(
    main_pool: list[Mapping[str, Any]], topups: list[list[Mapping[str, Any]]]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """ONE pool for the fold, every candidate stamped with its ``labelling_round``."""
    merged: dict[str, dict[str, Any]] = {}
    seen: dict[tuple[str, str], str] = {}
    counts: dict[str, int] = {}

    def _add(row: Mapping[str, Any], round_name: str, *, new_row_ok: bool) -> None:
        qid = str(row["qid"])
        if qid not in merged:
            if not new_row_ok:
                raise ValueError(f"REFUSED: top-up qid {qid} has no main labelling-pool row")
            merged[qid] = {**row, "candidates": []}
        for c in row.get("candidates", []):
            pair = (qid, str(c["chunk_id"]))
            if pair in seen:
                raise ValueError(
                    f"REFUSED: {pair} is in round {seen[pair]!r} and round {round_name!r} — a "
                    "pair is judged once"
                )
            seen[pair] = round_name
            merged[qid]["candidates"].append({**c, "labelling_round": round_name})
            counts[round_name] = counts.get(round_name, 0) + 1

    for row in main_pool:
        _add(row, MAIN_ROUND, new_row_ok=True)
    for pool in topups:
        for row in pool:
            _add(row, str(row.get("labelling_round") or "topup"), new_row_ok=False)
    out = list(merged.values())
    for row in out:
        row["pool_size"] = len(row["candidates"])
    return out, counts


def round_census(
    merged_pool: list[Mapping[str, Any]],
    pass1: list[Mapping[str, Any]],
    silver: list[Mapping[str, Any]],
) -> dict[str, dict[str, int]]:
    """Per labelling round: pooled pairs, pass-1 records, surviving silver, grade >= 2."""
    round_of = {
        (str(r["qid"]), str(c["chunk_id"])): str(c.get("labelling_round") or MAIN_ROUND)
        for r in merged_pool
        for c in r.get("candidates", [])
    }
    out: dict[str, dict[str, int]] = {}

    def _row(name: str) -> dict[str, int]:
        return out.setdefault(
            name,
            {"pooled_pairs": 0, "pass1_records": 0, "silver_records": 0, "silver_grade_ge2": 0},
        )

    for name in round_of.values():
        _row(name)["pooled_pairs"] += 1
    for rec in pass1:
        _row(round_of.get((str(rec.get("qid")), str(rec.get("chunk_id"))), "(not pooled)"))[
            "pass1_records"
        ] += 1
    for rec in silver:
        row = _row(round_of.get((str(rec.get("qid")), str(rec.get("chunk_id"))), "(not pooled)"))
        row["silver_records"] += 1
        row["silver_grade_ge2"] += int(int(rec.get("grade", 0)) >= 2)
    return dict(sorted(out.items()))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_jsonl(paths: Iterable[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in paths:
        rows += [json.loads(x) for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]
    return rows


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows)
    path.write_text(data, encoding="utf-8")
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def db_fetch(dsn: str) -> Fetch:
    """``chunk_records`` restricted to the pool predicate, in ONE bounded READ ONLY read."""

    def _fetch(chunk_ids: list[str]) -> dict[str, dict[str, Any]]:
        from oi341_pool_build import _engine, chunk_records, pool_predicate
        from sqlalchemy import bindparam, text

        if not chunk_ids:
            return {}
        engine = _engine(dsn)
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            eligible = {
                str(r[0])
                for r in conn.execute(
                    text(
                        "SELECT c.chunk_id FROM km.chunks c JOIN km.documents d USING (doc_id)"
                        f" WHERE c.chunk_id IN :ids AND {pool_predicate()}"
                    ).bindparams(bindparam("ids", expanding=True)),
                    {"ids": chunk_ids},
                )
            }
            rows = chunk_records(conn, sorted(eligible))
            conn.rollback()
        return rows

    return _fetch


def _sha_to_manifest(manifest_path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    return {e["sha256"]: e for e in data.get("files", []) if e.get("sha256")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--requests", type=Path, required=True)
    b.add_argument("--labelling-pool", type=Path, required=True)
    b.add_argument("--prior-topup", type=Path, nargs="*", default=[])
    b.add_argument(
        "--run-pool", type=Path, help="the frozen per-question pool (drift guard reads its offsets)"
    )
    b.add_argument("--need-groups", type=Path, required=True)
    b.add_argument("--manifest", type=Path, required=True)
    b.add_argument("--round", required=True, help="e.g. topup-1")
    src = b.add_mutually_exclusive_group(required=True)
    src.add_argument("--dsn", help="the km DSN (READ ONLY read)")
    src.add_argument(
        "--records-from",
        type=Path,
        help="a JSONL of chunk rows standing in for the DB read (synthetic rehearsal / tests)",
    )
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--report", type=Path, required=True)
    m = sub.add_parser("merge-pool")
    m.add_argument("--main", type=Path, required=True)
    m.add_argument("--topup", type=Path, nargs="+", required=True)
    m.add_argument("--out", type=Path, required=True)
    m.add_argument("--report", type=Path, required=True)
    r = sub.add_parser("rounds")
    r.add_argument("--merged", type=Path, required=True)
    r.add_argument("--pass1", type=Path, nargs="+", required=True)
    r.add_argument("--silver", type=Path, required=True)
    r.add_argument("--report", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "build":
            if args.records_from:
                stand_in = {str(x["chunk_id"]): x for x in _read_jsonl([args.records_from])}

                def fetch(ids: list[str]) -> dict[str, dict[str, Any]]:
                    return {i: stand_in[i] for i in ids if i in stand_in}
            else:
                fetch = db_fetch(str(args.dsn))
            rows, report = plan_topup(
                _read_jsonl([args.requests]),
                _read_jsonl([args.labelling_pool]),
                prior_topups=_read_jsonl(args.prior_topup),
                need_groups=json.loads(args.need_groups.read_text(encoding="utf-8")),
                fetch=fetch,
                sha_to_manifest=_sha_to_manifest(args.manifest),
                round_name=args.round,
                frozen_pools=[_read_jsonl([args.run_pool])] if args.run_pool else [],
            )
            report["out_sha256"] = _write_jsonl(args.out, rows)
        elif args.cmd == "merge-pool":
            merged, counts = merge_pools(
                _read_jsonl([args.main]), [_read_jsonl([p]) for p in args.topup]
            )
            report = {"pairs_by_round": counts, "out_sha256": _write_jsonl(args.out, merged)}
        else:
            report = {
                "rounds": round_census(
                    _read_jsonl([args.merged]),
                    _read_jsonl(
                        sorted(p for d in args.pass1 for p in Path(d).glob("pass1-lane*.jsonl"))
                    ),
                    _read_jsonl([args.silver]),
                )
            }
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 3
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
