"""OI-757 (Wave 10 RB16 R2.8): the STORE-W labelled retrieval POOL re-keyed onto a new store, and the gap count of a
fresh capture against it (lane s145-rekey).

OI-757's signed trigger: «the first Wave 10 search re-read that uses the re-keyed test pool: before it, a fresh capture
on the new store is compared with the pool, the unjudged gaps counted, any label top-up sized, and every consumer
re-pointed». The pool's labels (``silver-final.jsonl``: qid, chunk_id, grade) are keyed by chunk ids that died at the
reset. This tool:

``rekey``  maps every pool chunk (``pool-frozen.jsonl`` candidates: doc path, pack-time sha256, kind, text) to the new
           store by the conversational re-key's own core (:mod:`convask.rekey`: candidate documents by basename + the
           excerpts ``derived_from`` a replaced parent; the chunk TEXT located verbatim, uniquely, in the new canon; the
           span mapped to the RETRIEVABLE chunks overlapping it: ``cover`` / ``split`` (primary = largest overlap) /
           ``no_chunk``). A visual chunk (its text is not canon) maps to the one retrievable visual chunk of a candidate
           document with byte-identical text (``visual_exact``), else ``visual_absent`` / ``ambiguous``. Writes the map
           (ids, classes, sha256, offsets; NO text) and the re-keyed labels (qid, new chunk id, grade, map class)
           under a ``local-only/`` directory, and prints counts.
``gaps``   reads an ``rp_capture`` capture (one row per question: per arm ``reranked`` [[chunk_id, score]]) and the
           re-keyed labels, and counts, per arm and head size, the head chunks with NO label for the question:
           ``judged`` (a label whose old chunk maps to this chunk as cover / visual_exact), ``judged_split`` (the
           primary of a split old chunk), ``partial`` (only a split's secondary overlap), ``unjudged`` (none). The unjudged pairs are the top-up's size; their ids are
           written local-only, the counts printed. No model call; no DB.

COLLAPSE RULE (review m2): several old chunks can map to ONE new chunk (a heading merged with its body, identical-text
spans), so one (qid, new chunk) key may carry several label rows, possibly with different grades. ``labels-rekeyed.jsonl``
keeps every row (nothing is silently dropped); a SCORING consumer must take the MAX grade per (qid, new chunk) and print
the conflict count, which ``rekey``'s summary records (``judged_keys_with_conflicting_grades``). ``gaps`` uses roles only.

``provenance`` (review m5): before a capture, the clone must be a copy of the store the labels were keyed on: every
distinct new chunk id of ``labels-rekeyed.jsonl`` must be a RETRIEVABLE chunk of an ACTIVE document on ``--expect-db``
(one READ ONLY transaction, 30 s); otherwise exit 2 (PROVENANCE-REFUSED) — a wrong or stale clone would read ~all unjudged.

km is read only by ``rekey`` and ``provenance``, through :func:`convask.rekey.db_read` (one READ ONLY transaction, 30 s statement cap,
``current_database()`` asserted, LIMIT-bounded).
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from convask.rekey import (  # noqa: E402
    GoldMap,
    RekeyRefusal,
    StoreDoc,
    candidate_shas,
    checked_canon_reader,
    db_read,
    map_gold,
    require_local_only,
)

TOOL_VERSION = "oi757-pool-v1"
JUDGED_MAPS = frozenset({"cover", "split", "visual_exact"})


def _jsonl(path: Path) -> list[dict[str, Any]]:
    from km.common.jsonl import jsonl_lines

    return [json.loads(x) for x in jsonl_lines(path.read_text(encoding="utf-8")) if x.strip()]


def _dump(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pool_chunks(pool_rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """old chunk id -> its pool candidate (the first; every copy of one chunk carries the same text and document)."""
    out: dict[str, dict[str, Any]] = {}
    for row in pool_rows:
        for c in row["candidates"]:
            out.setdefault(str(c["chunk_id"]), dict(c))
    return out


def map_visual(
    old_id: str, text: str, cands: Sequence[str], store: Mapping[str, StoreDoc]
) -> GoldMap:
    present = [s for s in cands if s in store and store[s].status == "active"]
    gm = GoldMap(old_id=old_id, locate="no_doc", candidates=len(present))
    if not present:
        return gm
    hits = [
        (s, c)
        for s in present
        for c in store[s].chunks
        if c.kind == "visual" and c.retrievable and c.text == text
    ]
    gm.occurrences = len(hits)
    if not hits:
        gm.locate, gm.map = "not_found", "visual_absent"
        return gm
    if len(hits) > 1:
        gm.locate = "ambiguous"
        return gm
    sha, c = hits[0]
    gm.locate, gm.map, gm.sha256, gm.canon_sha256 = (
        "located",
        "visual_exact",
        sha,
        store[sha].canon_sha256,
    )
    gm.char_start, gm.char_end, gm.new_id = c.char_start, c.char_end, c.chunk_id
    return gm


def rekey_pool(
    chunks: Mapping[str, Mapping[str, Any]],
    manifest_rows: Sequence[Mapping[str, Any]],
    older_rows: Sequence[Mapping[str, Any]],
    store: Mapping[str, StoreDoc],
    canon_for: Callable[[str], str | None],
) -> dict[str, GoldMap]:
    out: dict[str, GoldMap] = {}
    for cid in sorted(chunks):
        c = chunks[cid]
        cands = candidate_shas(os.path.basename(str(c["doc"])), manifest_rows, older_rows)
        text = str(c.get("text") or "")
        if c.get("kind") == "visual":
            out[cid] = map_visual(cid, text, cands, store)
        else:
            out[cid] = map_gold(cid, text, cands, store, canon_for)
    return out


def rekey_labels(
    labels: Sequence[Mapping[str, Any]], pmap: Mapping[str, GoldMap]
) -> tuple[list[dict[str, Any]], collections.Counter[str]]:
    """Every label -> one row per new chunk it touches: the primary / cover / visual target ``role=judged``, each split
    secondary ``role=partial``; a label whose chunk did not map is counted by class and carried nowhere."""
    rows: list[dict[str, Any]] = []
    lost: collections.Counter[str] = collections.Counter()
    for lab in labels:
        m = pmap.get(str(lab["chunk_id"]))
        if m is None:
            lost["not_in_pool"] += 1
            continue
        if m.map not in JUDGED_MAPS or m.new_id is None:
            lost[m.map or m.locate] += 1
            continue
        base = {
            "qid": lab["qid"],
            "grade": lab["grade"],
            "old_chunk_id": lab["chunk_id"],
            "map": m.map,
        }
        rows.append({**base, "chunk_id": m.new_id, "role": "judged"})
        rows.extend({**base, "chunk_id": o, "role": "partial"} for o in m.others)
    return rows, lost


def count_gaps(
    capture: Sequence[Mapping[str, Any]],
    labels: Sequence[Mapping[str, Any]],
    heads: Sequence[int],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Per arm and head size: judged / judged_split / partial / unjudged head chunks (module doc). ``judged_split`` is
    a label's PRIMARY new chunk when its old chunk was split (the label judged a passage only part of which is this
    chunk): counted apart so a top-up can be sized both with and without them. A pair takes its strongest role
    (judged > judged_split > partial). Returns (counts, unjudged pairs at the largest head)."""
    rank_of = {"judged": 0, "judged_split": 1, "partial": 2}
    role: dict[tuple[str, str], str] = {}
    for r in labels:
        k = (str(r["qid"]), str(r["chunk_id"]))
        got = str(r["role"])
        if got == "judged" and r.get("map") == "split":
            got = "judged_split"
        if k not in role or rank_of[got] < rank_of[role[k]]:
            role[k] = got
    counts: dict[str, Any] = {}
    pairs: dict[tuple[str, str], dict[str, Any]] = {}
    top = max(heads)
    for row in capture:
        qid = str(row["qid"])
        for arm, a in sorted((row.get("arms") or {}).items()):
            ranked = [str(x[0]) for x in (a.get("reranked") or [])]
            for h in heads:
                c = counts.setdefault(arm, {}).setdefault(
                    f"head{h}",
                    {"judged": 0, "judged_split": 0, "partial": 0, "unjudged": 0, "questions": 0},
                )
                c["questions"] += 1
                for cid in ranked[:h]:
                    c[role.get((qid, cid), "unjudged")] += 1
            for rank, cid in enumerate(ranked[:top], start=1):
                if (qid, cid) not in role:
                    p = pairs.setdefault((qid, cid), {"qid": qid, "chunk_id": cid, "arms": {}})
                    p["arms"][arm] = rank
    return counts, [pairs[k] for k in sorted(pairs)]


def cmd_rekey(a: argparse.Namespace) -> int:
    require_local_only(a.out_dir)
    if a.out_dir.exists():
        raise RekeyRefusal(f"{a.out_dir} exists: a re-key writes a NEW directory")
    chunks = pool_chunks(_jsonl(a.pool))
    labels = _jsonl(a.labels)
    man = json.loads(a.manifest.read_text())["files"]
    older = [r for m in a.older_manifest for r in json.loads(m.read_text())["files"]]
    shas = sorted(
        {
            s
            for c in chunks.values()
            for s in candidate_shas(os.path.basename(str(c["doc"])), man, older)
        }
    )
    db, store = db_read(os.environ["KM_DATABASE_URL"], shas, expect_db=a.expect_db)

    canon_refused: collections.Counter[str] = collections.Counter()
    canon_for = checked_canon_reader(a.derived_root, store, canon_refused)
    pmap = rekey_pool(chunks, man, older, store, canon_for)
    rows, lost = rekey_labels(labels, pmap)
    a.out_dir.mkdir(parents=True)
    _dump(a.out_dir / "pool-map.jsonl", [m.row() for m in pmap.values()])
    _dump(a.out_dir / "labels-rekeyed.jsonl", rows)
    by_kind: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for cid, m in pmap.items():
        by_kind[str(chunks[cid].get("kind"))][m.map or m.locate] += 1
    judged = [r for r in rows if r["role"] == "judged"]
    # review m2: several old chunks may land on ONE new chunk (heading + body merged, identical-text spans)
    olds_per_new: dict[str, set[str]] = collections.defaultdict(set)
    for cid, m in pmap.items():
        if m.map in JUDGED_MAPS and m.new_id:
            olds_per_new[m.new_id].add(cid)
    grades: dict[tuple[str, str], set[int]] = collections.defaultdict(set)
    for r in judged:
        grades[(str(r["qid"]), str(r["chunk_id"]))].add(int(r["grade"]))
    judged_keys = set(grades)
    conflicts = sum(1 for g in grades.values() if len(g) > 1)
    summary = {
        "tool": TOOL_VERSION,
        "database": db,
        "pool_sha256": _sha(a.pool),
        "labels_sha256": _sha(a.labels),
        "manifest_sha256": _sha(a.manifest),
        "pool_chunks": len(chunks),
        "pool_map_by_kind": {k: dict(sorted(v.items())) for k, v in sorted(by_kind.items())},
        "labels_in": len(labels),
        "labels_carried_by_old_id": len({(r["qid"], r["old_chunk_id"]) for r in judged}),
        "judged_keys_distinct": len(judged_keys),
        "collapsed_new_chunks": sum(1 for v in olds_per_new.values() if len(v) > 1),
        "collapsed_old_ids": sum(len(v) for v in olds_per_new.values() if len(v) > 1),
        "judged_keys_with_conflicting_grades": conflicts,
        "canon_reads_refused": dict(sorted(canon_refused.items())),
        "labels_lost_by_class": dict(sorted(lost.items())),
        "labels_carried_by_grade": dict(
            sorted(collections.Counter(str(r["grade"]) for r in judged).items())
        ),
        "partial_rows": sum(1 for r in rows if r["role"] == "partial"),
        "map_sha256": _sha(a.out_dir / "pool-map.jsonl"),
        "labels_rekeyed_sha256": _sha(a.out_dir / "labels-rekeyed.jsonl"),
    }
    (a.out_dir / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0


def cmd_gaps(a: argparse.Namespace) -> int:
    require_local_only(a.out)
    heads = sorted({int(h) for h in a.heads.split(",")})
    counts, pairs = count_gaps(_jsonl(a.capture), _jsonl(a.labels), heads)
    _dump(a.out, pairs)
    print(
        json.dumps(
            {
                "tool": TOOL_VERSION,
                "capture_sha256": _sha(a.capture),
                "labels_sha256": _sha(a.labels),
                "heads": heads,
                "by_arm": counts,
                "unjudged_pairs_at_largest_head": len(pairs),
                "unjudged_questions": len({p["qid"] for p in pairs}),
            },
            indent=1,
            sort_keys=True,
        )
    )
    return 0


def cmd_provenance(a: argparse.Namespace) -> int:
    import psycopg

    ids = sorted({str(r["chunk_id"]) for r in _jsonl(a.labels)})
    dsn = os.environ["KM_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(dsn, autocommit=False) as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '30s'")
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
        db = str(row[0]) if row else ""
        if db != a.expect_db:
            raise RekeyRefusal(f"current_database() = {db!r}, expected {a.expect_db!r}")
        cur.execute(
            "SELECT count(*) FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id "
            "WHERE c.chunk_id = ANY(%s::uuid[]) AND c.retrievable AND d.status = 'active'",
            (ids,),
        )
        got = cur.fetchone()
        present = int(got[0]) if got else 0
        cur.execute("SELECT count(*) FROM km.documents WHERE status = 'active'")
        got = cur.fetchone()
        active = int(got[0]) if got else 0
        conn.rollback()
    line = f"database={db} labels_sha256={_sha(a.labels)} label_chunks={len(ids)} present_retrievable={present} active_documents={active}"
    if present != len(ids):
        print(f"PROVENANCE-REFUSED {line}")
        return 2
    print(f"PROVENANCE-OK {line}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rekey")
    r.add_argument("--pool", type=Path, required=True)
    r.add_argument("--labels", type=Path, required=True)
    r.add_argument("--manifest", type=Path, default=Path("eval/real/corpus/manifest.json"))
    r.add_argument("--older-manifest", type=Path, action="append", default=[])
    r.add_argument("--derived-root", type=Path, default=Path("/srv/km/derived"))
    r.add_argument("--expect-db", default="km")
    r.add_argument("--out-dir", type=Path, required=True)
    g = sub.add_parser("gaps")
    g.add_argument("--capture", type=Path, required=True)
    g.add_argument("--labels", type=Path, required=True, help="labels-rekeyed.jsonl of `rekey`")
    g.add_argument("--heads", default="10,38")
    g.add_argument("--out", type=Path, required=True)
    v = sub.add_parser("provenance")
    v.add_argument("--labels", type=Path, required=True)
    v.add_argument("--expect-db", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "provenance":
            return cmd_provenance(a)
        return cmd_rekey(a) if a.cmd == "rekey" else cmd_gaps(a)
    except RekeyRefusal as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
