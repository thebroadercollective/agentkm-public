"""Export the 164 session-131 owner-judged Han pairs from the preserved pre-reset dump (R-139-3 / R-139-4).

Procedure (plan §4.3): the dump ``/backup/km/preserved/dump-2026-10-23.fc`` is restored into a THROWAWAY
database ``km_kmeval_han`` (docs/runbooks/restore.md §1-§5 — :func:`restore_runline` prints the exact
commands);
this module then reads it READ-ONLY, renders each owner-judged pair through production code and writes the
pairs
with their owner gold label + trust ``human-gold``; the database is dropped afterwards (:func:`drop_runline`).

Rendering is exactly what the owner judged: production ``qa_sitting.decision_ref`` finds the item's
``adjudication.decision`` audit row (by the manifest's ``decision_audit_id``, item-id checked, else the newest
by
item id) and its ``evidence_snapshot`` is the pack the sitting rendered (``qa_sitting.render_item``). The
row's
``pair_key`` is re-derived from that snapshot (``pair_key_from_sides``) and must equal the verdict's
``pair_key``;
a mismatch or a missing snapshot is counted, never papered over. The review item's producer stratum
(``ref.source`` / ``ref.decision_path``) and the decision row's ``tier`` ride along.

Gold mapping: every one of these verdicts is on the MERGE arm (the machine said merge). ``agree`` ->
``accept``
(same referent), ``disagree`` -> ``reject``; any other verdict string -> ``unsure`` (dropped downstream).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from packbuilder.export_clone import REFUSED_DATABASES, JsonlWriter, dsn_for, ro_connection, ro_engine

HAN_DB = "km_kmeval_han"
DUMP = Path("/backup/km/preserved/dump-2026-10-23.fc")
DUMP_SHA256 = "2d81955b022deca5fd0c25c6ab769ee37c6352f2c05cbde7adee1d4403927210"
QA_DIR = Path("/srv/km/adjudication/archive-20261023T034629Z-reset/qa")
#: The Han sitting files (session 131). The en/ru ``relight-s131-g9-*`` files are NOT this export's.
HAN_SITTINGS: tuple[str, ...] = ("zh-relight-s131-g9-001.jsonl", "zh-relight-s131-g9-002.jsonl")
EXPECTED_OWNER_PAIRS = 164
EXTENSIONS: tuple[str, ...] = ("vector", "pg_trgm", "pg_stat_statements")  # from the dump's own TOC

GOLD_OF_VERDICT = {"agree": "accept", "disagree": "reject"}

_ITEM_SQL = "SELECT ref, status, decision FROM km.review_items WHERE item_id = CAST(:i AS uuid)"

#: restore.md §6 step 4: the six core tables, plus the two this export reads.
ROW_COUNT_TABLES: tuple[str, ...] = (
    "documents",
    "chunks",
    "claims",
    "pages",
    "entities",
    "tensions",
    "review_items",
    "audit_log",
)


def sha256_file(path: Path, bufsize: int = 1 << 22) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(bufsize):
            h.update(chunk)
    return h.hexdigest()


def restore_runline(db: str = HAN_DB, dump: Path = DUMP) -> list[str]:
    """restore.md §3-§5 for the throwaway clone, as plain commands (never ``km``)."""
    if db in REFUSED_DATABASES:
        raise ValueError(f"refusing to restore into {db!r}")
    q = shlex.quote
    create = (
        f"CREATE DATABASE {db} OWNER km TEMPLATE template0 ENCODING 'UTF8' "
        "LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8';"
    )
    verify = (
        "SELECT datname, pg_encoding_to_char(encoding), datcollate, datctype "
        f"FROM pg_database WHERE datname='{db}'"
    )
    ext = " ".join(f'-c "CREATE EXTENSION IF NOT EXISTS {e};"' for e in EXTENSIONS)
    return [
        f"sha256sum {q(str(dump))}   # expect {DUMP_SHA256}",
        f'sudo -u postgres psql -c "{create}"',
        f'sudo -u postgres psql -Atc "{verify}"   # expect {db}|UTF8|C.UTF-8|C.UTF-8',
        f"sudo -u postgres psql -d {db} {ext}",
        f'pg_restore -j 2 --no-comments -d "<km-role DSN for {db}>" {q(str(dump))}'
        "   # stderr must be empty, rc 0",
    ]


def drop_runline(db: str = HAN_DB) -> list[str]:
    if db in REFUSED_DATABASES:
        raise ValueError(f"refusing to drop {db!r}")
    return [
        f'sudo -u postgres psql -c "DROP DATABASE {db};"',
        f"sudo -u postgres psql -Atc \"SELECT count(*) FROM pg_database WHERE datname='{db}'\"   # expect 0",
    ]


def load_owner_verdicts(
    qa_dir: Path = QA_DIR, sittings: Iterable[str] = HAN_SITTINGS
) -> list[dict[str, Any]]:
    """Join each sitting manifest row (decision_audit_id, machine verdict) to its verdict line by ``item_id``,
    checking the two ``pair_key`` copies agree. Returns one dict per owner verdict."""
    out: list[dict[str, Any]] = []
    for name in sittings:
        man = [json.loads(x) for x in (qa_dir / name).read_text(encoding="utf-8").splitlines() if x.strip()]
        rows = {str(r["item_id"]): r for r in man[1:] if "item_id" in r}
        vpath = qa_dir / f"{name}.verdicts.jsonl"
        for line in vpath.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            v = json.loads(line)
            m = rows.get(str(v["item_id"]))
            if m is None:
                raise ValueError(f"{vpath}: verdict for item {v['item_id']} has no manifest row")
            if m.get("pair_key") != v.get("pair_key"):
                raise ValueError(f"{vpath}: pair_key differs between manifest and verdict for {v['item_id']}")
            out.append({**m, **{k: v[k] for k in ("verdict", "note", "decided_at", "actor", "effect")}})
            out[-1]["sitting"] = name
    return out


def render_owner_pair(conn: Connection, v: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """(row, status). status in {ok, no_snapshot, pair_key_mismatch}. Production ``decision_ref`` decides the
    decision row; its ``evidence_snapshot`` is the pack the owner judged."""
    from km.claims.adjudication.pair_key import pair_key_from_sides
    from km.claims.adjudication.qa_sitting import decision_ref

    ref = decision_ref(conn, v)
    snap = (ref or {}).get("evidence_snapshot") or {}
    if not snap.get("left") or not snap.get("right"):
        return None, "no_snapshot"
    key = pair_key_from_sides(snap["left"], snap["right"])
    if key != v["pair_key"]:
        return None, "pair_key_mismatch"
    item = conn.execute(sa.text(_ITEM_SQL), {"i": str(v["item_id"])}).mappings().one_or_none()
    iref: dict[str, Any] = {}
    if item is not None:
        iref = item["ref"] if isinstance(item["ref"], dict) else json.loads(item["ref"])
    source = str(iref.get("source") or "")
    path = iref.get("decision_path")
    gold = GOLD_OF_VERDICT.get(str(v["verdict"]), "unsure")
    return {
        "item_id": str(v["item_id"]),
        "stratum": f"{source}:{path or '-'}" if (source or path) else "",
        "decile": None,
        "score": iref.get("score"),
        "source": source,
        "decision_path": path,
        "tier": ref.get("tier"),
        "machine_verdict": v.get("machine_verdict"),
        "machine_confidence": v.get("confidence"),
        "combined_claims": int(v.get("combined_claims") or 0),
        "language": iref.get("language"),
        "pair_script": v.get("pair_script") or "han",
        "signal_class": v.get("signal_class") or ref.get("signal_class") or "",
        "pair_key": key,
        "left": snap["left"],
        "right": snap["right"],
        "owner_verdict": v["verdict"],
        "owner_effect": v.get("effect"),
        "owner_actor": v.get("actor"),
        "owner_decided_at": v.get("decided_at"),
        "sitting": v.get("sitting"),
        "gold": gold,
        "trust": "human-gold",
    }, "ok"


def row_counts(conn: Connection, tables: Iterable[str] = ROW_COUNT_TABLES) -> dict[str, int]:
    return {t: int(conn.execute(sa.text(f"SELECT count(*) FROM km.{t}")).scalar_one()) for t in tables}


def export_han_owner_pairs(
    engine: Engine,
    out_dir: Path,
    *,
    qa_dir: Path = QA_DIR,
    sittings: Iterable[str] = HAN_SITTINGS,
    refused: Iterable[str] = REFUSED_DATABASES,
    dump: Path | None = DUMP,
) -> dict[str, Any]:
    if "local-only" not in out_dir.resolve().parts:
        raise ValueError(f"{out_dir}: exports carry corpus text and must live under a local-only/ directory")
    out_dir.mkdir(parents=True, exist_ok=True)
    verdicts = load_owner_verdicts(qa_dir, sittings)
    status: Counter[str] = Counter()
    gold: Counter[str] = Counter()
    by_stratum: Counter[str] = Counter()
    w = JsonlWriter(out_dir / "han_owner_pairs.jsonl")
    with ro_connection(engine, refused=refused) as (conn, db):
        counts = row_counts(conn)
        w.write(
            {"_header": True, "producer": "kmeval export_han_dump", "database": db, "trust": "human-gold"}
        )
        for v in verdicts:
            row, st = render_owner_pair(conn, v)
            status[st] += 1
            if row is not None:
                w.write(row)
                gold[row["gold"]] += 1
                by_stratum[f"{row['stratum']}|{row['signal_class']}"] += 1
    w.close()
    result = {
        "database": db,
        "dump": str(dump) if dump else None,
        "dump_sha256": sha256_file(dump) if dump else None,
        "dump_sha256_expected": DUMP_SHA256,
        "restored_row_counts": counts,
        "owner_verdicts": len(verdicts),
        "owner_verdicts_expected": EXPECTED_OWNER_PAIRS,
        "rendered": status["ok"],
        "render_status": dict(status),
        "gold": dict(gold),
        "rendered_by_stratum_signal": dict(sorted(by_stratum.items())),
    }
    (out_dir / "han_owner_meta.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", "utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("runline", help="print the restore + drop commands (restore.md §1-§5, §8)")
    ex = sub.add_parser("export", help="export from an already-restored throwaway clone (read-only)")
    ex.add_argument("--database", default=HAN_DB)
    ex.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.cmd == "runline":
        print("\n".join(["# restore", *restore_runline(), "# after the export", *drop_runline()]))
        return 0
    res = export_han_owner_pairs(ro_engine(dsn_for(args.database)), args.out)
    print(json.dumps(res, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
