"""THE DRAW of T (card 2.3): a fixed rule, run and frozen before any author is dispatched.

STORE   the K0 clone (or the capture copy, for the audit's re-run), by NAME, in one READ ONLY transaction with a statement
        timeout (MIG.06, MIG.12, MIG.13); every executed statement is recorded (Q11: the list names no entity-store
        table; the recorder, not a typed list).
FRAME   active documents with a manifest row (eval/real/corpus/manifest.json: not quarantined, not a deploy marker, not
        an e-mail child), K0 document language in CELLS, raw sha256 in the kept raw manifest, canonical text in the
        kept tree.
ORDER   sha256("trial-t-v1|" + class + "|" + key); key = the document's raw sha256 (entity), the seed chunk id
        (broad); no bucket and no other salt. Per class and cell the order is the pack order; positions in
        const.BPRIME_SLOTS take the next seed of the cell's B' sub-frame stream, every other position the next seed of
        its whole-frame stream (a B' document is in both: CHOICE_BPRIME_IN_WHOLE_STREAM); a seed already taken is
        skipped. Every cell draws independently (DUP-DRAW per cell), so a cell's order is PREFIX-STABLE: its first n
        seeds are the same whatever is staged after them (the reserves are M's first seeds).
QUOTAS  per class of 15, proportional to the frame's documents per cell by largest remainder (ties: cell order);
        staged a cell: 2k (entity), k + 2 (broad).
ENTITY  one DOCUMENT a seed: its text chunks (retrievable, not dropped as graphic) in document order, each classed by
        oi791s1.seedq.passage_class (floor, cite, nav, signup, repeat) and DUP-SEED (one copy of a repeated text);
        eligible with ENTITY_MIN_CHUNKS survivors; rendered as the survivors up to ENTITY_SEED_BYTES, from a start
        fixed by the same order hash among the starts whose window still holds ENTITY_MIN_CHUNKS chunks.
BROAD   the S1 document-seeded draw as revised at r4 (oi791s1.seedq.assemble and claimvalue.draw.r_seed_ok /
        pick_passages, imported): the seed chunk's 30 nearest stored-vector neighbours from OTHER documents (read
        EXACT, index scans off, chunk-id tie-break: CHOICE_EXACT_NEIGHBOURS), kept in the frame
        (CHOICE_NEIGHBOURS_IN_FRAME), three families at cosine 0.7, every passage filtered before the seed is assembled.
EXCLUDED a seed whose document seeded an accepted question of the S1 document-seeded pack, and every seed key of that
        draw (CHOICE_EXCLUDE_AS_SEED_ONLY).

Pure parts (quotas, streams, the cell loop, the entity window) are tested without a database; ``live_draw`` is the
one live function."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import const as C
from .util import Refused, hkey, sha_file, sha_text

# ------------------------------------------------------------------------------------------------ statements (live)
#: the S1 stratum-R candidate WHERE clause unchanged; the order is the card's (sha256, in Python), so no ORDER / LIMIT
CAND_SQL = (
    "SELECT c.chunk_id::text, d.sha256 FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
    " AND d.status IN ('active','degraded') WHERE c.retrievable AND NOT c.graphic_dropped AND c.kind = 'text'"
    " AND c.embedding IS NOT NULL"
)
#: claimvalue.draw._R_NB_SQL with a chunk-id tie-break (read EXACT: index scans are off in the transaction)
NB_SQL = (
    "SELECT c2.chunk_id::text, d2.sha256, 1 - (c2.embedding <=> s.embedding) FROM km.chunks s, LATERAL ("
    " SELECT x.chunk_id, x.doc_id, x.embedding FROM km.chunks x WHERE x.retrievable AND x.embedding IS NOT NULL"
    " AND x.doc_id <> s.doc_id ORDER BY x.embedding <=> s.embedding, x.chunk_id LIMIT 30) c2"
    " JOIN km.documents d2 ON d2.doc_id = c2.doc_id WHERE s.chunk_id = CAST(:cid AS uuid)"
    " ORDER BY 3 DESC, 1"
)
DOCS_SQL = "SELECT d.doc_id::text, d.sha256, d.language, d.status::text FROM km.documents d"
DOC_CHUNKS_SQL = (
    "SELECT ch.chunk_id::text, d.sha256, ch.char_start, ch.language, ch.text,"
    " COALESCE(NULLIF(d.meta->>'title', ''), d.filename), ch.char_end FROM km.chunks ch"
    " JOIN km.documents d ON d.doc_id = ch.doc_id WHERE d.sha256 = :sha AND ch.kind = 'text' AND ch.retrievable"
    " AND NOT ch.graphic_dropped ORDER BY ch.seq, ch.char_start LIMIT 5000"
)
CHUNK_DOCS_SQL = (
    "SELECT c.chunk_id::text, d.sha256 FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
    " WHERE c.chunk_id = ANY(CAST(:ids AS uuid[]))"
)
PGVECTOR_SQL = "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
_TABLE = re.compile(r"\bkm\.([a-z_][a-z0-9_]*)")


def tables_of(statements: Iterable[str]) -> list[str]:
    return sorted({t for s in statements for t in _TABLE.findall(s)})


# ------------------------------------------------------------------------------------------------ the frame (pure)
@dataclass(frozen=True)
class Doc:
    doc_id: str
    sha256: str
    language: str | None
    status: str


@dataclass
class Frame:
    """Every input of the frame, and the frame itself (raw sha256 -> language)."""

    docs: dict[str, Doc]
    manifest_rows: frozenset[str]
    raw_kept: frozenset[str]
    canon_kept: frozenset[str]
    bprime: frozenset[str]
    synthetic: frozenset[str] = frozenset()
    members: dict[str, str] = field(default_factory=dict)
    left_out: dict[str, int] = field(default_factory=dict)
    #: THE FRAME (planted rows in): the sweep's 15 % non-selective share counts it; ``members`` is THE SEED FRAME
    frame_all: dict[str, str] = field(default_factory=dict)
    planted_outside: dict[str, int] = field(default_factory=dict)

    def build(self) -> Frame:
        eligible = {
            s: str(d.language)
            for s, d in sorted(self.docs.items())
            if d.status == "active"
            and s in self.manifest_rows
            and d.language in C.CELLS
            and s in self.raw_kept
            and s in self.canon_kept
        }
        self.frame_all = eligible
        self.members = {s: lang for s, lang in eligible.items() if s not in self.synthetic}
        n = Counter(lang for s, lang in eligible.items() if s in self.synthetic)
        self.left_out = {c: n[c] for c in C.CELLS}
        # the planted rows outside THE FRAME, by the first frame rule each fails (counted beside the left-out rows)
        why: Counter[str] = Counter()
        for s in sorted(self.synthetic - set(eligible)):
            d = self.docs.get(s)
            why[
                "not on the store read"
                if d is None
                else "not active"
                if d.status != "active"
                else "no manifest row"
                if s not in self.manifest_rows
                else "language outside the cells"
                if d.language not in C.CELLS
                else "not in the kept raw tree"
                if s not in self.raw_kept
                else "not in the kept canon tree"
            ] += 1
        self.planted_outside = dict(sorted(why.items()))
        return self

    def by_cell(self) -> dict[str, int]:
        n = Counter(self.members.values())
        return {c: n[c] for c in C.CELLS}

    def bprime_by_cell(self) -> dict[str, int]:
        n = Counter(lang for s, lang in self.members.items() if s in self.bprime)
        return {c: n[c] for c in C.CELLS}


def quotas(by_cell: Mapping[str, int], total: int = C.PER_CLASS) -> dict[str, int]:
    """Largest remainder: floors of total x share, then +1 to the largest remainders (ties: cell order)."""
    n = sum(by_cell.values())
    if n <= 0:
        raise Refused("the frame is empty")
    exact = {c: total * by_cell.get(c, 0) / n for c in C.CELLS}
    q = {c: int(exact[c]) for c in C.CELLS}
    rest = total - sum(q.values())
    for c in sorted(C.CELLS, key=lambda c: (-(exact[c] - q[c]), C.CELLS.index(c)))[:rest]:
        q[c] += 1
    return q


def staged(cls: str, k: int) -> int:
    op, v = C.OVERDRAW[cls]
    return k * v if op == "mul" else k + v


def order_hash(cls: str, key: str) -> str:
    return hkey(C.ORDER_SALT, cls, key)


def seed_key(cls: str, key: str) -> str:
    """The seed's key in the manifest: E|<raw sha256> or R|<chunk id> (S1's own R-key form)."""
    return ("E|" if cls == "entity" else "R|") + key


# ------------------------------------------------------------------------------------------------ the cell loop (pure)
@dataclass(frozen=True)
class Cand:
    key: str  # raw sha256 (entity) or chunk id (broad)
    doc: str  # the seed document's raw sha256
    bprime: bool


TrySeed = Callable[[Cand, set[str]], tuple[dict[str, Any] | None, str, list[str]]]


def draw_cell(cls: str, n_staged: int, cands: Sequence[Cand], try_seed: TrySeed) -> dict[str, Any]:
    """One cell's staged seeds, position by position. ``cands`` are in the cell's order. ``try_seed(cand, used)``
    returns (seed or None, outcome, the normalised hashes of the seed's passages). ``used`` is this cell's DUP-DRAW set
    (read by try_seed, grown here)."""
    whole = list(cands)
    bp = [c for c in whole if c.bprime]
    ptr = {"whole": 0, "bprime": 0}
    taken: set[str] = set()
    used: set[str] = set()
    seeds: list[dict[str, Any]] = []
    outcomes: dict[str, Counter[str]] = {"whole": Counter(), "bprime": Counter()}
    short: Counter[str] = Counter()
    fallback = 0

    def next_from(stream: str) -> dict[str, Any] | None:
        src = bp if stream == "bprime" else whole
        while ptr[stream] < len(src):
            c = src[ptr[stream]]
            ptr[stream] += 1
            if c.key in taken:
                continue
            seed, outcome, hashes = try_seed(c, used)
            outcomes[stream][outcome] += 1
            if seed is None:
                continue
            taken.add(c.key)
            used.update(hashes)
            return seed
        return None

    for pos in range(1, n_staged + 1):
        stream = "bprime" if pos in C.BPRIME_SLOTS else "whole"
        seed = next_from(stream)
        if seed is None and stream == "bprime" and C.BPRIME_FALLBACK:
            # review C.2 (iii): the slot takes the next seed of the whole-frame order (counted)
            seed = next_from("whole")
            if seed is not None:
                fallback += 1
                stream = "bprime-fallback-whole"
        if seed is None:
            short[stream] += 1
            continue
        seeds.append({**seed, "class": cls, "position": pos, "stream": stream})
    return {
        "seeds": seeds,
        "supply": {"whole": len(whole), "bprime": len(bp)},
        "short": dict(short),
        "bprime_fallback": fallback,
        "outcomes": {k: dict(sorted(v.items())) for k, v in outcomes.items()},
        "read": dict(ptr),
    }


# ------------------------------------------------------------------------------------------------ entity seeds (pure)
def entity_window(sizes: Sequence[int], h: str) -> tuple[int, int] | None:
    """[start, end) of the surviving chunks rendered for one entity seed: all of them when they fit the cap; else a
    start fixed by the hash ``h`` among the starts whose window (chunks from the start while the bytes fit) holds
    ENTITY_MIN_CHUNKS or more. None when no start does."""
    n = len(sizes)
    if n < C.ENTITY_MIN_CHUNKS:
        return None
    if sum(sizes) <= C.ENTITY_SEED_BYTES:
        return 0, n

    def end_of(i: int) -> int:
        tot, j = 0, i
        while j < n and tot + sizes[j] <= C.ENTITY_SEED_BYTES:
            tot += sizes[j]
            j += 1
        return j

    starts = [(i, end_of(i)) for i in range(n)]
    ok = [(i, j) for i, j in starts if j - i >= C.ENTITY_MIN_CHUNKS]
    if not ok:
        return None
    return ok[int(h, 16) % len(ok)]


def entity_seed(
    cand: Cand,
    rows: Sequence[Sequence[Any]],
    family_of: Callable[[str], str],
    used: Collection[str] = frozenset(),
) -> tuple[dict[str, Any] | None, str, list[str], Counter[str]]:
    """One entity candidate from its document's chunk rows (chunk_id, sha256, char_start, language, text, title,
    char_end) in document order. Returns (seed, outcome, the hashes of EVERY chunk the seed keeps, rows by class).
    DUP-DRAW (card r1 2.3, L-12: CHOICE_ENTITY_DUP_DRAW struck by the controller, D-1954): a chunk whose normalised
    text an earlier entity seed of the cell holds (``used``: every chunk that seed kept, not only its rendered window)
    is dropped; a candidate under ENTITY_MIN_CHUNKS after the drops is skipped, and the next document of the order
    takes its place. It is COUNTED as a copy ("entity_dup_draw") only if it held ENTITY_MIN_CHUNKS or more distinct
    chunks BEFORE the DUP-DRAW drops (controller D-1966); one already short is "entity_chunks" as without DUP-DRAW."""
    from oi791s1 import seedq

    kept: list[Sequence[Any]] = []
    seen: set[str] = set()
    held: set[str] = set()  # distinct chunk texts dropped by DUP-DRAW
    by: Counter[str] = Counter()
    for r in rows:
        cls = seedq.passage_class(str(r[4]))
        h = seedq.text_hash(str(r[4]))
        if cls is None and h in used:
            cls = seedq.DUP_DRAW
            held.add(h)
        elif cls is None and h in seen:
            cls = seedq.DUP_SEED
        by[cls or "kept"] += 1
        if cls is not None:
            continue
        seen.add(h)
        kept.append(r)
    if len(kept) < C.ENTITY_MIN_CHUNKS:
        copy = len(kept) + len(held) >= C.ENTITY_MIN_CHUNKS
        return None, "entity_dup_draw" if copy else "entity_chunks", [], by
    win = entity_window(
        [len(str(r[4]).encode("utf-8")) for r in kept], order_hash("entity", cand.key)
    )
    if win is None:
        return None, "entity_window", [], by
    a, b = win
    passages = [
        {
            "passage_id": f"p{i + 1}",
            "chunk_id": str(r[0]),
            "family": family_of(str(r[1])),
            "doc_sha256": str(r[1]),
            "char_start": int(r[2]),
            "char_end": int(r[6]),
            "language": r[3],
            "text": str(r[4]),
            "title": r[5],
        }
        for i, r in enumerate(kept[a:b])
    ]
    seed = {"seed_key": seed_key("entity", cand.key), "doc_sha256": cand.doc, "passages": passages}
    return seed, "accepted", sorted(seen), by


# ------------------------------------------------------------------------------------------------ exclusions
def s1_exclusions(run: Path) -> dict[str, Any]:
    """The S1 document-seeded pack's seed documents and its draw's seed keys, read from run-r4 (pins checked)."""
    from oi791s1 import pins as S1

    pack_p = run / "local-only" / "pack-planned.jsonl"
    if sha_file(pack_p) != C.S1_PACK_SHA256:
        raise Refused("the S1 pack's sha256 is not the pinned one")
    man = json.loads((run / "doc-draw-manifest.json").read_text(encoding="utf-8"))
    keys = [str(k) for k in man["seed_keys"]]
    if (
        man["keys_sha256"] != C.S1_DRAW_KEYS_SHA256
        or sha_text("\n".join(keys)) != C.S1_DRAW_KEYS_SHA256
    ):
        raise Refused("the S1 draw's keys sha256 is not the pinned one")
    reg: dict[str, Any] = {}
    for p in sorted((run / "local-only" / "registry-doc").glob("*.json")):
        reg.update(json.loads(p.read_text(encoding="utf-8"))["registry"])
    docs: set[str] = set()
    unresolved: list[str] = []
    for row in S1.read_jsonl(pack_p):
        if row.get("stratum") != "DOC":
            continue
        entry = reg[str(row["qid"])]
        cid = str(entry["seed_key"]).split("|", 1)[1]
        hit = [
            str(p["doc_sha256"]) for p in entry["passages"].values() if str(p["chunk_id"]) == cid
        ]
        if hit:
            docs.add(hit[0])
        else:
            unresolved.append(cid)
    return {"docs": docs, "keys": frozenset(keys), "unresolved_cids": unresolved}


# ------------------------------------------------------------------------------------------------ the kept trees
def manifest_lines(p: Path, want_sha: str, want_n: int) -> dict[str, str]:
    """{path: sha256} of a kept manifest (``<sha>  <path>`` lines), its own sha256 and count checked."""
    if sha_file(p) != want_sha:
        raise Refused(f"{p.name}: its sha256 is not the pinned one")
    out: dict[str, str] = {}
    for ln in p.read_text(encoding="utf-8").split("\n"):
        if ln.strip():
            sha, path = ln.split(None, 1)
            out[path.strip()] = sha
    if len(out) != want_n:
        raise Refused(f"{p.name}: {len(out)} files, {want_n} pinned")
    return out


def raw_kept() -> frozenset[str]:
    m = manifest_lines(C.RAW_MANIFEST, C.RAW_MANIFEST_SHA256, C.RAW_MANIFEST_FILES)
    return frozenset(sha for sha in m.values())


def canon_files() -> dict[str, str]:
    """{raw sha256: the canon .txt file's sha256} of the kept derived tree."""
    m = manifest_lines(C.DERIVED_MANIFEST, C.DERIVED_MANIFEST_SHA256, C.DERIVED_MANIFEST_FILES)
    out: dict[str, str] = {}
    for path, sha in m.items():
        if path.startswith("canon/") and path.endswith(".txt"):
            out[path[len("canon/") : -len(".txt")]] = sha
    return out


def bprime_set() -> frozenset[str]:
    if sha_file(C.BPRIME_LIST) != C.BPRIME_SHA256:
        raise Refused("the B' list's sha256 is not the pinned one")
    return frozenset(
        ln.strip() for ln in C.BPRIME_LIST.read_text(encoding="utf-8").split("\n") if ln.strip()
    )


def corpus_manifest_rows(repo: Path) -> frozenset[str]:
    man = json.loads((repo / C.CORPUS_MANIFEST_REL).read_text(encoding="utf-8"))
    return frozenset(str(f["sha256"]) for f in man["files"])


def synthetic_reasons(repo: Path) -> dict[str, str]:
    """The manifest rows LEFT OUT of the seed frame, by reason: the planted bucket-D world and the synthetic-t4 rows
    (review C.1 (a)), and the rows flagged ``"synthetic": true`` (code review n-1, D-1970). The sweep still reads
    them all."""
    man = json.loads((repo / C.CORPUS_MANIFEST_REL).read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    for f in man["files"]:
        if f.get("bucket") in C.SYNTHETIC_BUCKETS:
            out[str(f["sha256"])] = f"bucket {f['bucket']}"
        elif f.get(C.SYNTHETIC_FLAG) is True:
            out[str(f["sha256"])] = f"synthetic: true (bucket {f.get('bucket')})"
    return dict(sorted(out.items()))


def synthetic_rows(repo: Path) -> frozenset[str]:
    return frozenset(synthetic_reasons(repo))


def input_shas(repo: Path) -> dict[str, str]:
    """n-3: the sha256 of the draw's file inputs (the corpus manifest, the family map)."""
    return {k: sha_file(repo / rel) for k, rel in sorted(C.DRAW_INPUT_FILES.items())}


def moved_inputs(man: Mapping[str, Any], now: Mapping[str, str]) -> list[str]:
    """The draw inputs whose sha256 differs from the frozen manifest's (or that the manifest does not record)."""
    was = man.get("inputs_sha256")
    if not isinstance(was, Mapping):
        return sorted(now)
    return sorted(k for k in set(now) | set(was) if was.get(k) != now.get(k))


# ------------------------------------------------------------------------------------------------ the live draw
class Recorder:
    """Every statement the connection executes (Q11), by a SQLAlchemy engine event."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    def attach(self, engine: Any) -> None:
        from sqlalchemy import event

        @event.listens_for(engine, "before_cursor_execute")
        def _rec(
            _conn: Any, _cur: Any, statement: str, *_a: Any
        ) -> None:  # pragma: no cover - live
            self.statements.append(" ".join(str(statement).split()))


def live_draw(
    conn: Any,
    expect_db: str,
    frame_inputs: Mapping[str, Any],
    exclusions: Mapping[str, Any],
    family_of: Callable[[str], str],
) -> dict[str, Any]:
    """The whole draw on one READ ONLY transaction. ``frame_inputs``: manifest_rows, raw_kept, canon_kept, bprime."""
    from claimvalue import draw as D
    from d3cap.common import assert_read_only
    from oi791s1 import seedq
    from sqlalchemy import text

    assert_read_only(conn, expect_db)
    conn.execute(text(f"SET LOCAL statement_timeout = '{C.STATEMENT_TIMEOUT}'"))
    if C.CHOICE_EXACT_NEIGHBOURS:
        conn.execute(text("SET LOCAL enable_indexscan = off"))
        conn.execute(text("SET LOCAL enable_bitmapscan = off"))
    pgv = conn.execute(text(PGVECTOR_SQL)).scalar()
    docs = {
        str(r[1]): Doc(str(r[0]), str(r[1]), r[2], str(r[3]))
        for r in conn.execute(text(DOCS_SQL)).all()
    }
    frame = Frame(
        docs,
        frozenset(frame_inputs["manifest_rows"]),
        frozenset(frame_inputs["raw_kept"]),
        frozenset(frame_inputs["canon_kept"]),
        frozenset(frame_inputs["bprime"]),
        frozenset(frame_inputs.get("synthetic", frozenset())),
    ).build()
    excl_docs = set(exclusions["docs"])
    unresolved = list(exclusions["unresolved_cids"])
    if unresolved:
        for _cid, sha in conn.execute(text(CHUNK_DOCS_SQL), {"ids": unresolved}).all():
            excl_docs.add(str(sha))
    s1_cids = [k.split("|", 1)[1] for k in exclusions["keys"]]
    s1_on_store = len(conn.execute(text(CHUNK_DOCS_SQL), {"ids": s1_cids}).all())
    q = quotas(frame.by_cell())
    cand_rows = [(str(c), str(s)) for c, s in conn.execute(text(CAND_SQL)).all()]

    nb_cache: dict[str, list[tuple[str, str, float]]] = {}
    rows_cache: dict[tuple[str, ...], list[tuple[Any, ...]]] = {}
    row_classes: Counter[str] = Counter()
    nb_out_of_frame = Counter[str]()

    def neighbours(cid: str) -> list[tuple[str, str, float]]:
        if cid not in nb_cache:
            got = [
                (str(r[0]), str(r[1]), float(r[2]))
                for r in conn.execute(text(NB_SQL), {"cid": cid}).all()
            ]
            if C.CHOICE_NEIGHBOURS_IN_FRAME:
                nb_out_of_frame["rows"] += sum(1 for _i, s, _c in got if s not in frame.members)
                got = [g for g in got if g[1] in frame.members]
            nb_cache[cid] = got
        return nb_cache[cid]

    def chunk_rows(ids: list[str]) -> list[tuple[Any, ...]]:
        k = tuple(ids)
        if k not in rows_cache:
            rows_cache[k] = [
                tuple(r) for r in conn.execute(text(D._CHUNKS_SQL), {"ids": ids}).all()
            ]
        return rows_cache[k]

    def try_broad(c: Cand, used: set[str]) -> tuple[dict[str, Any] | None, str, list[str]]:
        nbs = neighbours(c.key)
        if not D.r_seed_ok(
            c.doc, [(s, cos) for _i, s, cos in nbs], family_of, min_families=C.BROAD_MIN_FAMILIES
        ):
            return None, "prescreen_families", []
        rows = chunk_rows([c.key, *[i for i, _s, cos in nbs if cos >= C.NEIGHBOUR_COS]])
        key = seed_key("broad", c.key)
        passages, outcome, drop = seedq.assemble(key, c.key, rows, family_of, used)
        for (_lang, cls), n in drop.items():
            row_classes[f"broad:{cls}"] += n
        if passages is None:
            return None, outcome, []
        seed = {"seed_key": key, "doc_sha256": c.doc, "passages": passages}
        return seed, outcome, [seedq.text_hash(p["text"]) for p in passages]

    def try_entity(c: Cand, used: set[str]) -> tuple[dict[str, Any] | None, str, list[str]]:
        rows = [tuple(r) for r in conn.execute(text(DOC_CHUNKS_SQL), {"sha": c.key}).all()]
        seed, outcome, hashes, by = entity_seed(c, rows, family_of, used)
        for cls, n in by.items():
            row_classes[f"entity:{cls}"] += n
        return seed, outcome, hashes

    cells: dict[str, dict[str, Any]] = {}
    for cls in C.CLASSES:
        for cell in C.CELLS:
            if cls == "entity":
                pool = [
                    Cand(s, s, s in frame.bprime)
                    for s, lang in frame.members.items()
                    if lang == cell and s not in excl_docs
                ]
            else:
                pool = [
                    Cand(cid, sha, sha in frame.bprime)
                    for cid, sha in cand_rows
                    if frame.members.get(sha) == cell
                    and sha not in excl_docs
                    and seed_key("broad", cid) not in exclusions["keys"]
                ]
            pool.sort(key=lambda c, cls=cls: order_hash(cls, c.key))
            res = draw_cell(
                cls, staged(cls, q[cell]), pool, try_entity if cls == "entity" else try_broad
            )
            res["k"] = q[cell]
            res["staged"] = staged(cls, q[cell])
            cells[f"{cls}:{cell}"] = res
    conn.rollback()
    return {
        "store": expect_db,
        "pgvector": str(pgv),
        "frame": frame,
        "quotas": q,
        "excluded_docs": len(excl_docs),
        "excluded_docs_in_frame": sum(1 for s in excl_docs if s in frame.members),
        "s1_seed_cids_unresolved": len(unresolved),
        "s1_keys": len(exclusions["keys"]),
        "s1_keys_on_store": s1_on_store,
        "candidates_broad": len(cand_rows),
        "cells": cells,
        "row_classes": dict(sorted(row_classes.items())),
        "neighbour_rows_out_of_frame": nb_out_of_frame["rows"],
        # D-1966: THE one language source of Q8 at acceptance and at item-audit (raw sha256 -> language code)
        "doc_languages": doc_languages(docs),
        "left_out_by_reason": dict(
            sorted(
                Counter(
                    str(frame_inputs.get("synthetic_reasons", {}).get(s, "planted"))
                    for s in frame.frame_all
                    if s in frame.synthetic
                ).items()
            )
        ),
        "inputs_sha256": dict(frame_inputs.get("inputs_sha256", {})),
    }


# ------------------------------------------------------------------------------------------------ the frozen outputs
def ordered_seeds(cells: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Every staged seed in the global order: class, then cell, then position."""
    out: list[dict[str, Any]] = []
    for cls in C.CLASSES:
        for cell in C.CELLS:
            for s in cells[f"{cls}:{cell}"]["seeds"]:
                out.append({**s, "cell": cell})
    return out


def keys_sha(seeds: Sequence[Mapping[str, Any]]) -> str:
    return sha_text("\n".join(str(s["seed_key"]) for s in seeds))


def doc_languages(docs: Mapping[str, Doc]) -> dict[str, str | None]:
    """Every document the draw read, by raw sha256, with its language code as the store labels it (no text)."""
    return {
        sha: (None if d.language is None else str(d.language)) for sha, d in sorted(docs.items())
    }


def languages_sha(langs: Mapping[str, str | None]) -> str:
    return sha_text(json.dumps(dict(sorted(langs.items())), sort_keys=True))


def manifest_record(
    res: Mapping[str, Any],
    seeds: Sequence[Mapping[str, Any]],
    passages_sha: str,
    statements: Sequence[str],
) -> dict[str, Any]:
    """The draw manifest: ids, positions and sha256 only (no text)."""
    return {
        "card_sha256": C.CARD_SHA256,
        "store": res["store"],
        "pgvector": res["pgvector"],
        "order_salt": C.ORDER_SALT,
        "quotas": res["quotas"],
        "staged": {k: v["staged"] for k, v in res["cells"].items()},
        "keys_sha256": keys_sha(seeds),
        "passages_sha256": passages_sha,
        "seeds": [
            {
                "seed_key": s["seed_key"],
                "class": s["class"],
                "cell": s["cell"],
                "position": s["position"],
                "stream": s["stream"],
                "doc_sha256": s["doc_sha256"],
                "passages": [
                    {
                        "passage_id": p["passage_id"],
                        "chunk_id": p["chunk_id"],
                        "doc_sha256": p["doc_sha256"],
                    }
                    for p in s["passages"]
                ],
            }
            for s in seeds
        ],
        "statements": list(dict.fromkeys(statements)),
        "tables_read": tables_of(statements),
        "choices": choices(),
        # D-1966: the K0 document languages FROZEN at the draw (by raw sha256 and language code only): acceptance and
        # the item-audit read Q8's languages here, never from the store named by --expect-db
        "doc_languages": dict(res["doc_languages"]),
        "doc_languages_sha256": languages_sha(res["doc_languages"]),
        # n-3: the draw's file inputs, compared by redraw-check and item-audit
        "inputs_sha256": dict(res.get("inputs_sha256", {})),
    }


def choices() -> dict[str, bool]:
    got = {
        n[len("CHOICE_") :].lower(): bool(getattr(C, n))
        for n in sorted(dir(C))
        if n.startswith("CHOICE_")
    }
    got["bprime_fallback"] = C.BPRIME_FALLBACK
    got["synthetic_out_of_seed_frame"] = bool(C.SYNTHETIC_BUCKETS)
    got["synthetic_flag_out_of_seed_frame"] = bool(C.SYNTHETIC_FLAG)
    return got


def seed_item_audit(
    seeds: Sequence[Mapping[str, Any]],
    frame: Frame,
    canon_of: Callable[[str], str | None],
    excluded_docs: set[str] | frozenset[str],
    excluded_keys: frozenset[str],
) -> dict[str, Any]:
    """C2 ITEM AUDIT of every drawn seed: its document active in the frame, raw sha256 in the kept raw manifest, canon
    in the kept tree, every passage equal to its kept canon slice and outside the seed-quality classes, not excluded."""
    from oi791s1 import seedq

    problems: Counter[str] = Counter()
    ok = 0
    for s in seeds:
        bad = False
        doc = str(s["doc_sha256"])
        if doc not in frame.members:
            problems["seed document not in the frame"] += 1
            bad = True
        if doc in excluded_docs or str(s["seed_key"]) in excluded_keys:
            problems["seed shared with the excluded pack"] += 1
            bad = True
        for p in s["passages"]:
            sha = str(p["doc_sha256"])
            if sha not in frame.raw_kept:
                problems["passage document not in the kept raw manifest"] += 1
                bad = True
            canon = canon_of(sha)
            a = int(p["char_start"])
            if canon is None or canon[a : a + len(str(p["text"]))] != str(p["text"]):
                problems["passage not equal to its kept canon slice"] += 1
                bad = True
            if seedq.passage_class(str(p["text"])) is not None:
                problems["passage in a seed-quality class"] += 1
                bad = True
        ok += 0 if bad else 1
    return {"audited": len(seeds), "clean": ok, "problems": dict(sorted(problems.items()))}


def draw_lines(
    res: Mapping[str, Any],
    seeds: Sequence[Mapping[str, Any]],
    item: Mapping[str, Any],
    statements: Sequence[str],
    identity_sha: str,
    kit_sha: str,
    passages_sha: str,
) -> list[str]:
    """DRAW-T.out: counts, sha256 and verdict only (no text, no id). The two evidence keys are data-driven."""
    frame: Frame = res["frame"]
    q = res["quotas"]
    cells = res["cells"]
    tabs = tables_of(statements)
    bad_tabs = [t for t in tabs if t not in C.DRAW_TABLES]
    store_tabs = [t for t in tabs if t in C.ENTITY_STORE_TABLES]
    short_cells = [k for k, v in cells.items() if len(v["seeds"]) < v["staged"]]
    n_staged = sum(v["staged"] for v in cells.values())
    shared = Counter(
        seedq_hash
        for cell in C.CELLS
        for seedq_hash in {
            _h(p)
            for s in seeds
            if s["cell"] == cell and s["class"] == "broad"
            for p in s["passages"]
        }
    )
    lines = [
        f"DRAW-T store {res['store']} identity {identity_sha[:16]} | pgvector {res['pgvector']} | card "
        f"{C.CARD_SHA256[:16]} ({C.CARD_REV}) | kit {kit_sha[:16]}",
        "DRAW-T frame documents "
        + str(len(frame.members))
        + " | by cell "
        + " ".join(f"{c} {n}" for c, n in frame.by_cell().items())
        + " | B' sub-frame "
        + " ".join(f"{c} {n}" for c, n in frame.bprime_by_cell().items())
        + " | planted and synthetic rows (bucket D, T4; synthetic: true) left out of the seed frame "
        + str(sum(frame.left_out.values()))
        + " ("
        + " ".join(f"{c} {n}" for c, n in frame.left_out.items())
        + f") of {len(frame.synthetic)} such manifest rows | outside the frame "
        + str(sum(frame.planted_outside.values()))
        + " "
        + json.dumps(frame.planted_outside, sort_keys=True),
        "DRAW-T rows left out of the seed frame by reason (C.1; code review n-1, D-1970) "
        + json.dumps(res.get("left_out_by_reason", {}), sort_keys=True),
        "DRAW-T draw inputs sha256 (n-3; redraw-check and item-audit compare them) "
        + " | ".join(f"{k} {v}" for k, v in sorted(res.get("inputs_sha256", {}).items())),
        f"DRAW-T excluded: S1 pack seed documents {res['excluded_docs']} ({res['excluded_docs_in_frame']} in the "
        f"frame; seed chunks read from the store {res['s1_seed_cids_unresolved']}) | S1 draw keys "
        f"{res['s1_keys']} ({res['s1_keys_on_store']} of their chunk ids on this store)",
        "DRAW-T quotas a class (largest remainder over the frame's documents) "
        + " ".join(f"{c} {q[c]}" for c in C.CELLS),
        "DRAW-T staged "
        + " | ".join(
            f"{cls} " + " ".join(f"{c} {cells[f'{cls}:{c}']['staged']}" for c in C.CELLS)
            for cls in C.CLASSES
        )
        + f" | total {n_staged}",
    ]
    for key in sorted(
        cells, key=lambda k: (C.CLASSES.index(k.split(":")[0]), C.CELLS.index(k.split(":")[1]))
    ):
        v = cells[key]
        lines.append(
            f"DRAW-T cell {key} supply whole {v['supply']['whole']} B' {v['supply']['bprime']} | staged "
            f"{v['staged']} drawn {len(v['seeds'])} (B' slots {sum(1 for s in v['seeds'] if s['stream'] == 'bprime')}, "
            f"B' slots filled from the whole frame {v['bprime_fallback']}) | "
            f"short {json.dumps(v['short'], sort_keys=True)} | read {json.dumps(v['read'], sort_keys=True)} | outcomes "
            f"{json.dumps(v['outcomes'], sort_keys=True)}"
        )
    lines += [
        f"DRAW-T COUNTS cells with supply under the staged seeds {len(short_cells)} | seeds drawn "
        f"{len(seeds)} of {n_staged} staged | B' slots filled from the whole frame "
        f"{sum(v['bprime_fallback'] for v in cells.values())}",
        "DRAW-T entity DUP-DRAW per cell (L-12, D-1954): candidates skipped as copies of an earlier entity seed "
        + " ".join(
            f"{c} {sum(o.get('entity_dup_draw', 0) for o in cells[f'entity:{c}']['outcomes'].values())}"
            for c in C.CELLS
        )
        + f" | chunks dropped as held by an earlier entity seed {res['row_classes'].get('entity:dup_draw', 0)}",
        f"DRAW-T document languages frozen (D-1966; Q8's one source): documents {len(res['doc_languages'])} | "
        f"first-class {sum(1 for v in res['doc_languages'].values() if v in C.CELLS)} | sha256 "
        f"{languages_sha(res['doc_languages'])}",
        f"DRAW-T rows by class {json.dumps(res['row_classes'], sort_keys=True)} | neighbour rows outside the frame "
        f"{res['neighbour_rows_out_of_frame']} | broad passages in more than one cell "
        f"{sum(1 for n in shared.values() if n > 1)}",
    ]
    if item["audited"] == len(seeds) and item["clean"] == len(seeds):
        lines.append(
            f"DRAW-T seeds audited equals seeds drawn: {item['audited']} = {len(seeds)} | problems 0"
        )
    else:
        lines.append(
            f"DRAW-T seed audit: audited {item['audited']} | clean {item['clean']} of {len(seeds)} drawn | problems "
            f"{json.dumps(item['problems'], sort_keys=True)}"
        )
    lines += [
        "DRAW-T statements read tables "
        + (", ".join(tabs) or "none")
        + " | entity-store tables "
        + (", ".join(store_tabs) or "none")
        + f" | statements {len(set(statements))}",
        "DRAW-T choices " + " | ".join(f"{k} {'yes' if v else 'no'}" for k, v in choices().items()),
        f"DRAW-T keys sha256 {keys_sha(seeds)} | passages sha256 {passages_sha}",
    ]
    go = not short_cells and not bad_tabs and item["clean"] == len(seeds) == item["audited"]
    lines.append(
        "DRAW-T verdict "
        + (
            "GO: freeze by D-row before the advisor is switched off"
            if go
            else "STOP: nothing is frozen"
        )
    )
    return lines


def _h(p: Mapping[str, Any]) -> str:
    from oi791s1 import seedq

    return seedq.text_hash(str(p["text"]))
