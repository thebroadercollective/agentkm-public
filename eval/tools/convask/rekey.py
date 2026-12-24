"""Re-key the conversational-Ask pack's gold chunk ids onto a new store by DOCUMENT HASH + CANON OFFSETS
(Wave 10 RB16 R2.8, the conversational pack first; lane s145-rekey).

The frozen pack (``pack-v1.jsonl``, session 141) names its gold sources by chunk UUID; chunk ids are
``gen_random_uuid()``, so every reset kills them. The durable key is the gold chunk's TEXT inside its document's
canon. The pack's seed file (``seeds-all.jsonl``, the authoring input) carries, per old chunk, its text and its
document's file name. For each old gold chunk this tool:

1. builds the CANDIDATE documents: current-manifest rows whose basename equals the file name, plus current-manifest
   rows ``derived_from`` a parent with that basename in the current or an older manifest (the R-142-30/31 excerpts
   that replaced over-cap parents at the reset);
2. LOCATES the old chunk text verbatim in each candidate's canon (``read_canon_file``, CRLF kept): exactly one
   occurrence over all candidates = ``located``; more = ``ambiguous``; none = ``not_found``; no candidate in the
   store = ``no_doc``;
3. MAPS the located span ``[s, e)`` to the new store's chunks of that document that overlap it (retrievable only):
   the primary (largest overlap) covering the whole span = ``cover`` (neighbours that only overlap are recorded);
   the span really cut across chunks = ``split`` (the PRIMARY is the chunk with the
   largest overlap, ties to the lower ``seq``; the others are recorded in the map, never added to the gold list, so
   a turn keeps its gold-list length and ``gold_cited_share`` its meaning); none = ``no_chunk``.

An item is KEPT (the strict pack) only when every gold id of every turn maps (``cover`` or ``split``) and every
checklist excerpt verifies in the NEW texts at the same scope it held in the OLD texts: a fact whose excerpt sat in
its own turn's old gold chunks must sit in that turn's new primary gold chunks; one that sat only in the item's
old gold chunks must sit in the item's new ones (a fact that sat in neither, read in the baseline, stays
unchecked and is counted). ``focus_gold_source`` is re-keyed by the same map (it is always an earlier turn's gold,
so it stays one). Nothing else in an item changes. The partial count (items with at least one mapped gold) is
reported beside the strict count; no ruling sets a partial policy, so only the strict pack is written.

Outputs (``--out-dir`` must be under a ``local-only/`` directory: the pack carries corpus text, LANE.09):
``<stem>.jsonl`` + ``<stem>.meta.jsonl`` (the frozen meta's rows of the kept items, unchanged), ``rekey-map.jsonl``
(old id -> class, sha256, canon_sha256, offsets, new ids; NO text), ``summary.json`` (counts only). The summary is
the one file meant to be copied out of ``local-only/``.

km is read only through :func:`db_read`: ONE READ ONLY transaction, ``statement_timeout`` 30 s, index-backed
(``documents_sha256_key``, ``chunks_doc_idx``) and LIMIT-bounded (a read that returns its cap refuses). No model,
no network, no write.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TOOL_VERSION = "convask-rekey-v1"

#: the located-span classes and the chunk-map classes (module doc)
LOCATE_CLASSES = ("located", "ambiguous", "not_found", "no_doc")
MAP_CLASSES = ("cover", "split", "no_chunk")
MAPPED = frozenset({"cover", "split"})


class RekeyRefusal(RuntimeError):
    """A precondition failed: nothing is written."""


@dataclass(frozen=True)
class NewChunk:
    chunk_id: str
    seq: int
    kind: str
    char_start: int | None
    char_end: int | None
    retrievable: bool
    text: str


@dataclass(frozen=True)
class StoreDoc:
    sha256: str
    doc_id: str
    status: str
    canon_sha256: str | None
    chunks: tuple[NewChunk, ...]


@dataclass
class GoldMap:
    old_id: str
    locate: str
    map: str | None = None
    sha256: str | None = None
    canon_sha256: str | None = None
    char_start: int | None = None
    char_end: int | None = None
    new_id: str | None = None
    others: list[str] = field(default_factory=list)
    candidates: int = 0
    occurrences: int = 0

    @property
    def mapped(self) -> bool:
        return self.map in MAPPED

    def row(self) -> dict[str, Any]:
        return {
            "old_id": self.old_id,
            "locate": self.locate,
            "map": self.map,
            "sha256": self.sha256,
            "canon_sha256": self.canon_sha256,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "new_id": self.new_id,
            "others": self.others,
            "candidates": self.candidates,
            "occurrences": self.occurrences,
        }


# ---------------------------------------------------------------------------------------------
# pure core
# ---------------------------------------------------------------------------------------------


def _occurrences(haystack: str, needle: str) -> list[int]:
    out: list[int] = []
    if not needle:
        return out
    i = haystack.find(needle)
    while i != -1:
        out.append(i)
        i = haystack.find(needle, i + 1)
    return out


def candidate_shas(
    title: str,
    manifest_rows: Sequence[Mapping[str, Any]],
    older_rows: Sequence[Mapping[str, Any]] = (),
) -> list[str]:
    """The current-manifest shas that may hold a chunk of document ``title`` (module doc step 1), sorted."""
    base = os.path.basename
    parents = {
        str(r["sha256"]) for r in (*manifest_rows, *older_rows) if base(str(r["path"])) == title
    }
    out = {str(r["sha256"]) for r in manifest_rows if base(str(r["path"])) == title}
    out |= {str(r["sha256"]) for r in manifest_rows if str(r.get("derived_from") or "") in parents}
    return sorted(out)


def map_span(
    chunks: Iterable[NewChunk], start: int, end: int
) -> tuple[str, NewChunk | None, list[NewChunk]]:
    """``[start, end)`` -> (class, primary, others) over the RETRIEVABLE chunks with canon offsets (module doc step 3)."""
    hits: list[tuple[int, NewChunk]] = []
    for c in chunks:
        if not c.retrievable or c.char_start is None or c.char_end is None:
            continue
        ov = min(end, c.char_end) - max(start, c.char_start)
        if ov > 0:
            hits.append((ov, c))
    if not hits:
        return "no_chunk", None, []
    hits.sort(key=lambda h: (-h[0], h[1].seq, h[1].chunk_id))
    primary = hits[0][1]
    others = sorted((c for _, c in hits[1:]), key=lambda c: (c.seq, c.chunk_id))
    # review m3: COVER whenever the primary contains the whole span, even if a neighbour also overlaps it (the chunker's
    # trailing-sentence overlap); the neighbours are still recorded as ``others``. SPLIT is kept for a true cut.
    if primary.char_start is not None and primary.char_end is not None:
        if primary.char_start <= start and end <= primary.char_end:
            return "cover", primary, others
    return "split", primary, others


def map_gold(
    old_id: str,
    old_text: str,
    cands: Sequence[str],
    store: Mapping[str, StoreDoc],
    canon_for: Callable[[str], str | None],
) -> GoldMap:
    """One old gold chunk -> its :class:`GoldMap` (module doc steps 2-3)."""
    present = [s for s in cands if s in store and store[s].status == "active"]
    gm = GoldMap(old_id=old_id, locate="no_doc", candidates=len(present))
    if not present:
        return gm
    found: list[tuple[str, int]] = []
    for s in present:
        canon = canon_for(s)
        if canon is None:
            continue
        found.extend((s, p) for p in _occurrences(canon, old_text))
    gm.occurrences = len(found)
    if not found:
        gm.locate = "not_found"
        return gm
    if len(found) > 1:
        gm.locate = "ambiguous"
        return gm
    sha, pos = found[0]
    doc = store[sha]
    gm.locate = "located"
    gm.sha256, gm.canon_sha256 = sha, doc.canon_sha256
    gm.char_start, gm.char_end = pos, pos + len(old_text)
    cls, primary, others = map_span(doc.chunks, pos, pos + len(old_text))
    gm.map = cls
    if primary is not None:
        gm.new_id = primary.chunk_id
        gm.others = [c.chunk_id for c in others]
    return gm


def _scope(excerpt: str, turn_texts: Sequence[str], item_texts: Sequence[str]) -> str:
    if any(excerpt in t for t in turn_texts):
        return "turn"
    if any(excerpt in t for t in item_texts):
        return "item"
    return "none"


@dataclass
class ItemResult:
    item_id: str
    kept: bool
    any_mapped: bool
    row: dict[str, Any] | None
    reasons: list[str]
    facts_by_scope: dict[str, int]
    facts_failed: int
    facts_failed_but_in_split_others: int = 0


def rekey_item(
    item: Mapping[str, Any],
    gmap: Mapping[str, GoldMap],
    old_text: Mapping[str, str],
    new_text: Mapping[str, str],
) -> ItemResult:
    """One pack row -> its strict re-keyed row (or a refusal with reason classes; module doc)."""
    iid = str(item["item_id"])
    turns = list(item["turns"])
    golds = [list(t.get("gold_sources") or []) for t in turns]
    all_gold = [g for gs in golds for g in gs]
    reasons: list[str] = []
    unmapped = [g for g in all_gold if not gmap[g].mapped]
    if unmapped:
        reasons.extend(sorted({f"gold_{gmap[g].map or gmap[g].locate}" for g in unmapped}))
    # review m1: two old ids of ONE turn landing on one new chunk would shrink gold_cited_share's denominator: refused
    collapsed_turns = 0
    for gs in golds:
        new = [gmap[g].new_id for g in gs if gmap[g].mapped]
        if len(set(new)) < len(new):
            collapsed_turns += 1
    if collapsed_turns:
        reasons.append("gold_collapsed")
    any_mapped = any(gmap[g].mapped for g in all_gold)
    scopes: collections.Counter[str] = collections.Counter()
    failed = rescued = 0

    def _texts(ids: Sequence[str], *, union: bool) -> list[str]:
        out: list[str] = []
        for g in ids:
            m = gmap[g]
            if m.mapped and m.new_id:
                out.append(new_text[m.new_id])
                if union:
                    out.extend(new_text[o] for o in m.others)
        return out

    old_item = [old_text[g] for g in all_gold]
    new_item, union_item = _texts(all_gold, union=False), _texts(all_gold, union=True)
    for k, t in enumerate(turns):
        old_turn = [old_text[g] for g in golds[k]]
        new_turn, union_turn = _texts(golds[k], union=False), _texts(golds[k], union=True)
        for f in t.get("checklist") or ():
            ex = str(f["excerpt"])
            sc = _scope(ex, old_turn, old_item)
            scopes[sc] += 1
            miss = (sc == "turn" and not any(ex in x for x in new_turn)) or (
                sc == "item" and not any(ex in x for x in new_item)
            )
            if miss:
                failed += 1
                pool = union_turn if sc == "turn" else union_item
                rescued += int(any(ex in x for x in pool))
    if failed:
        reasons.append("excerpt_not_in_new_gold")
    if reasons:
        return ItemResult(
            iid, False, any_mapped, None, sorted(set(reasons)), dict(scopes), failed, rescued
        )
    new_turns: list[dict[str, Any]] = []
    for t in turns:
        nt = dict(t)
        nt["gold_sources"] = [gmap[g].new_id for g in t.get("gold_sources") or []]
        if t.get("focus_gold_source"):
            nt["focus_gold_source"] = gmap[str(t["focus_gold_source"])].new_id
        new_turns.append(nt)
    row = {**dict(item), "turns": new_turns}
    return ItemResult(iid, True, any_mapped, row, [], dict(scopes), 0)


def rekey(
    items: Sequence[Mapping[str, Any]],
    seed_chunks: Mapping[str, Mapping[str, Any]],
    manifest_rows: Sequence[Mapping[str, Any]],
    older_rows: Sequence[Mapping[str, Any]],
    store: Mapping[str, StoreDoc],
    canon_for: Callable[[str], str | None],
) -> dict[str, Any]:
    """The whole re-key (pure): ``{"items": [kept rows], "map": [GoldMap rows], "results": [...], "summary": {...}}``."""
    gold = sorted({g for it in items for t in it["turns"] for g in (t.get("gold_sources") or [])})
    missing = [g for g in gold if g not in seed_chunks]
    if missing:
        raise RekeyRefusal(f"{len(missing)} gold ids have no seed chunk (first {missing[0]})")
    gmap: dict[str, GoldMap] = {}
    for g in gold:
        c = seed_chunks[g]
        cands = candidate_shas(str(c["title"]), manifest_rows, older_rows)
        gmap[g] = map_gold(g, str(c["text"]), cands, store, canon_for)
    old_text = {g: str(seed_chunks[g]["text"]) for g in gold}
    new_text = {c.chunk_id: c.text for d in store.values() for c in d.chunks}
    results = [rekey_item(it, gmap, old_text, new_text) for it in items]
    kept = [r.row for r in results if r.kept and r.row is not None]
    by_reason: collections.Counter[str] = collections.Counter()
    for r in results:
        by_reason.update(r.reasons)
    scopes: collections.Counter[str] = collections.Counter()
    for r in results:
        scopes.update(r.facts_by_scope)
    split_extra = sum(len(m.others) for m in gmap.values())
    summary = {
        "tool": TOOL_VERSION,
        "items_in": len(items),
        "items_kept_strict": len(kept),
        "items_with_any_mapped_gold": sum(1 for r in results if r.any_mapped),
        "items_dropped_by_reason": dict(sorted(by_reason.items())),
        "dropped_item_ids": sorted(r.item_id for r in results if not r.kept),
        "gold_ids": len(gold),
        "gold_locate": dict(sorted(collections.Counter(m.locate for m in gmap.values()).items())),
        "gold_map": dict(
            sorted(collections.Counter(m.map for m in gmap.values() if m.map).items())
        ),
        "split_other_chunks": split_extra,
        "gold_documents_located": len({m.sha256 for m in gmap.values() if m.sha256}),
        "facts_by_baseline_scope": dict(sorted(scopes.items())),
        "facts_failed_in_new_gold": sum(r.facts_failed for r in results),
        "items_gold_collapsed": by_reason.get("gold_collapsed", 0),
        "facts_failed_but_in_split_others": sum(
            r.facts_failed_but_in_split_others for r in results
        ),
        "items_dropped_only_by_excerpt": sum(
            1 for r in results if not r.kept and r.reasons == ["excerpt_not_in_new_gold"]
        ),
    }
    return {
        "items": kept,
        "map": [gmap[g].row() for g in gold],
        "results": [
            {
                "item_id": r.item_id,
                "kept": r.kept,
                "reasons": r.reasons,
                "facts_failed": r.facts_failed,
            }
            for r in results
        ],
        "summary": summary,
    }


def checked_canon_reader(
    derived_root: Path, store: Mapping[str, StoreDoc], mismatched: collections.Counter[str]
) -> Callable[[str], str | None]:
    """``canon_for`` that reads ``<derived>/canon/<sha>.txt`` VERBATIM (``read_canon_file``, CRLF kept) and returns None
    — the document then reads ``not_found``, never a location — when the file's sha256 is not the store's
    ``documents.canon_sha256`` (review m6: offsets mean something only on the canon the chunks were cut from). Each
    refusal is counted in ``mismatched`` (``canon_sha_mismatch`` / ``canon_missing``)."""
    from km.common.spanmap import read_canon_file

    def _read(sha: str) -> str | None:
        path = Path(derived_root) / "canon" / f"{sha}.txt"
        try:
            raw = path.read_bytes()
        except OSError:
            mismatched["canon_missing"] += 1
            return None
        want = store[sha].canon_sha256 if sha in store else None
        if want is None or hashlib.sha256(raw).hexdigest() != want:
            mismatched["canon_sha_mismatch"] += 1
            return None
        return read_canon_file(path)

    return _read


def verify_rekeyed(
    rows: Sequence[Mapping[str, Any]], chunk_ids: Mapping[str, tuple[bool, str]]
) -> list[str]:
    """A re-keyed pack's own check: every gold / focus id is a RETRIEVABLE chunk of an ACTIVE document on the store
    (``chunk_ids``: id -> (retrievable, document status)). Returns problems (empty = PASS); ids only, no text."""
    p: list[str] = []
    for it in rows:
        for k, t in enumerate(it["turns"]):
            ids = list(t.get("gold_sources") or [])
            if t.get("focus_gold_source"):
                ids.append(str(t["focus_gold_source"]))
            for g in ids:
                got = chunk_ids.get(str(g))
                if got is None:
                    p.append(f"{it['item_id']} turn {k}: {g} not on the store")
                elif not got[0] or got[1] != "active":
                    p.append(f"{it['item_id']} turn {k}: {g} retrievable={got[0]} status={got[1]}")
    return p


# ---------------------------------------------------------------------------------------------
# IO
# ---------------------------------------------------------------------------------------------

DOC_LIMIT = 2000
CHUNK_LIMIT = 200000
DOC_SQL = (
    "SELECT doc_id::text, sha256, status::text, canon_sha256 FROM km.documents "
    f"WHERE sha256 = ANY(%(shas)s::text[]) LIMIT {DOC_LIMIT}"
)
CHUNK_SQL = (
    "SELECT chunk_id::text, doc_id::text, seq, kind, char_start, char_end, retrievable, text FROM km.chunks "
    f"WHERE doc_id = ANY(%(ids)s::uuid[]) LIMIT {CHUNK_LIMIT}"
)


def db_read(dsn: str, shas: Sequence[str], *, expect_db: str) -> tuple[str, dict[str, StoreDoc]]:
    """ONE READ ONLY transaction, 30 s statement cap, the database name asserted; refuses a capped read."""
    import psycopg

    with psycopg.connect(dsn, autocommit=False) as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '30s'")
        cur.execute("SELECT current_database()")
        row = cur.fetchone()
        db = str(row[0]) if row else ""
        if db != expect_db:
            raise RekeyRefusal(f"current_database() = {db!r}, expected {expect_db!r}")
        cur.execute(DOC_SQL, {"shas": list(shas)})
        docs = cur.fetchall()
        cur.execute(CHUNK_SQL, {"ids": [d[0] for d in docs]})
        chunks = cur.fetchall()
        conn.rollback()
    if len(docs) >= DOC_LIMIT or len(chunks) >= CHUNK_LIMIT:
        raise RekeyRefusal(f"a read hit its LIMIT ({len(docs)} documents, {len(chunks)} chunks)")
    by_doc: dict[str, list[NewChunk]] = collections.defaultdict(list)
    for cid, did, seq, kind, s, e, retr, text in chunks:
        by_doc[did].append(NewChunk(cid, int(seq), str(kind), s, e, bool(retr), str(text or "")))
    store = {
        sha: StoreDoc(sha, did, st, canon, tuple(sorted(by_doc[did], key=lambda c: c.seq)))
        for did, sha, st, canon in docs
    }
    return db, store


def _jsonl(path: Path) -> list[dict[str, Any]]:
    from km.common.jsonl import jsonl_lines

    return [json.loads(x) for x in jsonl_lines(path.read_text(encoding="utf-8")) if x.strip()]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dump_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=False) + "\n" for r in rows),
        encoding="utf-8",
    )


def require_local_only(path: Path) -> None:
    if "local-only" not in path.resolve().parts:
        raise RekeyRefusal(
            f"{path}: a text-bearing output goes under a local-only/ directory (LANE.09)"
        )


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--pack", type=Path, required=True, help="the frozen pack (pack-v1.jsonl)")
    ap.add_argument(
        "--seeds", type=Path, required=True, help="the authoring seeds (seeds-all.jsonl)"
    )
    ap.add_argument("--manifest", type=Path, default=Path("eval/real/corpus/manifest.json"))
    ap.add_argument("--older-manifest", type=Path, action="append", default=[])
    ap.add_argument("--derived-root", type=Path, default=Path("/srv/km/derived"))
    ap.add_argument("--expect-db", default="km")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--stem", default="pack-v1-rekeyed")
    a = ap.parse_args(argv)

    from convask.pack_schema import load_pack, meta_path, parse_items

    try:
        require_local_only(a.out_dir)
        if a.out_dir.exists():
            raise RekeyRefusal(f"{a.out_dir} exists: a re-key writes a NEW directory")
        frozen = load_pack(a.pack)  # the frozen pack must load before anything is read
        items = _jsonl(a.pack)
        seeds: dict[str, dict[str, Any]] = {}
        for s in _jsonl(a.seeds):
            for c in s["chunks"]:
                seeds[str(c["chunk_id"])] = c
        man = json.loads(a.manifest.read_text())["files"]
        older = [r for m in a.older_manifest for r in json.loads(m.read_text())["files"]]
        gold = {g for it in items for t in it["turns"] for g in (t.get("gold_sources") or [])}
        shas = sorted(
            {
                s
                for g in gold
                if g in seeds
                for s in candidate_shas(str(seeds[g]["title"]), man, older)
            }
        )
        db, store = db_read(os.environ["KM_DATABASE_URL"], shas, expect_db=a.expect_db)

        canon_refused: collections.Counter[str] = collections.Counter()
        canon_for = checked_canon_reader(a.derived_root, store, canon_refused)
        out = rekey(items, seeds, man, older, store, canon_for)
        status = {c.chunk_id: (c.retrievable, d.status) for d in store.values() for c in d.chunks}
        verify = verify_rekeyed(out["items"], status)
        if verify:
            raise RekeyRefusal(f"the re-keyed pack fails its own store check: {verify[:3]}")
        parse_items(out["items"])  # every kept row stays a valid pack item
    except RekeyRefusal as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    a.out_dir.mkdir(parents=True)
    pack_out = a.out_dir / f"{a.stem}.jsonl"
    _dump_jsonl(pack_out, out["items"])
    kept_ids = {r["item_id"] for r in out["items"]}
    mp = meta_path(a.pack)
    if mp.exists():
        _dump_jsonl(meta_path(pack_out), [m for m in _jsonl(mp) if m.get("item_id") in kept_ids])
    reloaded = load_pack(pack_out)
    _dump_jsonl(a.out_dir / "rekey-map.jsonl", out["map"])
    summary = {
        **out["summary"],
        "database": db,
        "frozen_pack_sha256": _sha(a.pack),
        "frozen_items": len(frozen),
        "seeds_sha256": _sha(a.seeds),
        "manifest_sha256": _sha(a.manifest),
        "rekeyed_pack_sha256": _sha(pack_out),
        "rekeyed_items_reloaded": len(reloaded),
        "store_check_problems": 0,
        "canon_reads_refused": dict(sorted(canon_refused.items())),
        "results": out["results"],
    }
    (a.out_dir / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(
        json.dumps({k: v for k, v in summary.items() if k != "results"}, indent=1, sort_keys=True)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
