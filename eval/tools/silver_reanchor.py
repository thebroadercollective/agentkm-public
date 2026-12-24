"""Re-anchor a Fable-silver pack onto a RE-INGESTED store — by document sha256 + text, never by chunk_id.

Session 108, lane S row S.3b (OI-487 fix plan, Wave 9 opening act W9-1 / W9-8). A silver pack is keyed
by ``chunk_id`` (``sample-chunks.jsonl`` + the label rows), and a reset + re-ingest mints new chunk ids for
the same bytes. The canonical text file is keyed by the document's sha256
(``km.common.spanmap.canon_paths``) and every chunk's text IS the canonical slice
``canon[char_start:char_end]`` (lane S probe p03: 403 of 403 on the G.6a pack) — so a chunk is found
again by searching OUR chunker's text in OUR canonicaliser's new text of the same bytes (code vs code).

Two subcommands:

``snapshot`` (W9-1, BEFORE the reset — ``reset-dev.sh`` wipes ``/srv/km/derived/canon``): per pack chunk
  its offsets, the OCCURRENCE ORDINAL of its text in the canon (5 of 403 G.6a chunk texts occur more than
  once) and the canon file's sha256. Offsets and hashes only — NO corpus text, so it is committable. It
  REFUSES a pack whose labelling merge has not run (``silver-labels.jsonl`` absent), so that the pack that is
  snapshotted is the pack that is later anchored. (Label ids are content hashes of the COMMITTED rows —
  chunk_id + five label fields, ``fable_silver_leg2_pipeline.mint_id`` / the prepass — and read no DB, so a late
  merge would mint the SAME ids; the ordering constraint is this snapshot itself, which reads the E-final
  chunk offsets and ``/srv/km/derived/canon`` that the reset wipes.) ``--rehearsal`` lifts that refusal for a
  live rehearsal only and stamps the output so ``anchor`` refuses it.

``anchor`` (W9-8, on the re-ingested store): per old chunk, one class —
  ``canon_identical`` (the canon file's sha256 is unchanged: offsets carry over), ``text_found`` (the text
  occurs exactly once, or at the snapshot's ordinal when the occurrence count is unchanged),
  ``ambiguous`` (several occurrences and no usable ordinal — NEVER "take the first"), ``chunk_changed``,
  ``doc_missing``, ``canon_missing``. Every anchored span is POST-CHECKED (``new_canon[s:e] == old text``);
  a mismatch raises. Facts ride their chunk; a fact in a chunk that did not anchor is located by its QUOTE
  in the SAME document's new canon, accepted only when it occurs EXACTLY ONCE (``quote_anchored``, its own
  class, never pooled into the chunk-anchored headline; ``quote_ambiguous`` / ``unanchored`` otherwise).
  The quote route is the SOURCE-VERBATIM class (every G.6a quote is a verified exact substring of its
  chunk's text), not an LLM-reproduction key; its measured failure rate is lane S p09 arm C.
  Label ids are carried VERBATIM (``mint_id`` is never called); ``chunk_id_efinal`` keeps the old id and
  ``chunk_id`` is replaced only when the span maps to exactly one new chunk.

The label file anchored is ``--labels-file`` (default ``silver-labels.jsonl``, the pass-1 CORE only). For the
W9-8 score pass ``--labels-file silver-final.jsonl`` (core + pass-3 additions + re-judged labels): the scorer
reads ``silver-final.jsonl``. Either merged file requires the merge (``require_merged``).

Outputs of ``anchor`` (``--out``): the labels under the INPUT's basename (``silver-final.jsonl`` in,
``silver-final.jsonl`` out — so ``--out`` is a scorable pack) and ``sample-chunks.jsonl`` with an ``anchor``
block per row (TEXT-BEARING — write them under a ``local-only/`` run root unless they are the pack
itself), ``pipeline-claims.jsonl`` re-drawn for the new chunk ids through the sampler's own
``fetch_claims`` (reused, not copied), and ``reanchor-report.json`` (COUNTS ONLY, per cell and total).

READ-ONLY on the database: every read runs in a ``SET TRANSACTION READ ONLY`` transaction (the sampler's
``_read``), and the tool refuses to run unless ``current_database()`` equals ``--db``.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/silver_reanchor.py snapshot \\
        --pack eval/silver/strata-w8-5 --db km --out <run-root>/anchors.json
    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/silver_reanchor.py anchor \\
        --pack eval/silver/strata-w8-5 --anchors <run-root>/anchors.json --db km --out <dir>

Exit codes: 0 ok · 2 refusal (unmerged pack, rehearsal snapshot, wrong database, bad input) · 3 DB.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

TOOL = "eval/tools/silver_reanchor.py"
CANON_DIR_DEFAULT = Path("/srv/km/derived/canon")
LABELS_FILE = "silver-labels.jsonl"
FINAL_FILE = "silver-final.jsonl"
MERGED_FILES = frozenset({LABELS_FILE, FINAL_FILE})
CHUNKS_FILE = "sample-chunks.jsonl"

#: The per-chunk classes, each reported as its own count (never folded into another).
CHUNK_CLASSES = (
    "canon_identical",
    "text_found",
    "ambiguous",
    "chunk_changed",
    "doc_missing",
    "canon_missing",
)
ANCHORED_CHUNK_CLASSES = frozenset({"canon_identical", "text_found"})
#: The per-fact classes.
FACT_CLASSES = ("chunk_anchored", "quote_anchored", "quote_ambiguous", "unanchored", "no_quote")

#: Keys a snapshot entry may carry — an allow-list, so no text can ride into a committable file.
SNAPSHOT_CHUNK_KEYS = frozenset(
    {"sha256", "char_start", "char_end", "ordinal", "n_occurrences", "text_sha256"}
)


class Refusal(Exception):
    """A named refusal (exit 2)."""


class AnchorPostCheckError(AssertionError):
    """An anchored span whose new canonical slice is not the old chunk text — a bug, never a class."""


# --------------------------------------------------------------------------- pure helpers
def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def occurrences(haystack: str, needle: str) -> list[int]:
    """Every start offset of ``needle`` in ``haystack`` (overlapping occurrences included)."""
    if not needle:
        return []
    out: list[int] = []
    at = haystack.find(needle)
    while at >= 0:
        out.append(at)
        at = haystack.find(needle, at + 1)
    return out


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows),
        encoding="utf-8",
    )


class CanonReader:
    """Reads ``<canon_dir>/<sha256>.txt`` (the ``km.common.spanmap.canon_paths`` layout), cached."""

    def __init__(self, canon_dir: Path) -> None:
        self.canon_dir = Path(canon_dir)
        self._cache: dict[str, str | None] = {}

    def get(self, sha: str) -> str | None:
        if sha not in self._cache:
            p = self.canon_dir / f"{sha}.txt"
            self._cache[sha] = p.read_text(encoding="utf-8") if p.exists() else None
        return self._cache[sha]


# --------------------------------------------------------------------------- the store
class Store(Protocol):
    def chunk_offsets(self, chunk_ids: list[str]) -> dict[str, dict[str, Any]]: ...
    def docs_by_sha(self, shas: list[str]) -> dict[str, str]: ...
    def chunks_of_docs(self, doc_ids: list[str]) -> list[dict[str, Any]]: ...
    def claims(self, chunk_ids: list[str]) -> list[dict[str, Any]]: ...


class SqlStore:
    """READ-ONLY reads through the sampler's own ``_read`` (a ``SET TRANSACTION READ ONLY``
    transaction, statement_timeout, work_mem) — index-backed on chunk_id / sha256 / doc_id."""

    def __init__(self, engine: Any) -> None:
        import fable_silver_strata_sample as sample  # eval/tools on PYTHONPATH

        self._sample = sample
        self._engine = engine

    def _read(self, sql: str, params: dict[str, Any], expanding: tuple[str, ...]) -> list[dict]:
        return self._sample._read(self._engine, sql, params, expanding=expanding)

    def current_database(self) -> str:
        return str(self._read("SELECT current_database() AS db", {}, ())[0]["db"])

    def chunk_offsets(self, chunk_ids: list[str]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(chunk_ids), 200):
            rows = self._read(
                "SELECT c.chunk_id::text AS chunk_id, c.char_start, c.char_end, d.sha256"
                "  FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
                " WHERE c.chunk_id IN :ids",
                {"ids": chunk_ids[i : i + 200]},
                ("ids",),
            )
            out.update({r["chunk_id"]: r for r in rows})
        return out

    def docs_by_sha(self, shas: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for i in range(0, len(shas), 200):
            rows = self._read(
                "SELECT sha256, doc_id::text AS doc_id FROM km.documents WHERE sha256 IN :s",
                {"s": shas[i : i + 200]},
                ("s",),
            )
            out.update({r["sha256"]: r["doc_id"] for r in rows})
        return out

    def chunks_of_docs(self, doc_ids: list[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i in range(0, len(doc_ids), 25):
            out += self._read(
                "SELECT chunk_id::text AS chunk_id, doc_id::text AS doc_id, seq, char_start,"
                "       char_end, language, graphic_dropped"
                "  FROM km.chunks WHERE doc_id IN :ids ORDER BY doc_id, seq",
                {"ids": doc_ids[i : i + 25]},
                ("ids",),
            )
        return out

    def claims(self, chunk_ids: list[str]) -> list[dict[str, Any]]:
        return self._sample.fetch_claims(self._engine, chunk_ids)


# --------------------------------------------------------------------------- snapshot
def require_merged(pack: Path) -> None:
    if not (pack / LABELS_FILE).exists():
        raise Refusal(
            f"{pack}/{LABELS_FILE} is absent — the labelling MERGE has not run. Label ids are "
            "minted at merge from the chunk_id (fable_silver_leg2_pipeline.mint_id); snapshot "
            "and re-anchor only a MERGED pack (W9-1 step 0), or pass --rehearsal for a rehearsal."
        )


def build_snapshot(
    pack: Path, store: Store, canon: CanonReader, *, db: str, rehearsal: bool = False
) -> dict[str, Any]:
    if not rehearsal:
        require_merged(pack)
    chunks = read_jsonl(pack / CHUNKS_FILE)
    live = store.chunk_offsets([c["chunk_id"] for c in chunks])
    entries: dict[str, dict[str, Any]] = {}
    canon_sha: dict[str, str] = {}
    problems: Counter[str] = Counter()
    for c in chunks:
        row = live.get(c["chunk_id"])
        if row is None:
            problems["chunk_not_in_store"] += 1
            continue
        if row["sha256"] != c["sha256"]:
            raise Refusal(f"chunk {c['chunk_id']}: store sha256 differs from the pack's")
        text = canon.get(c["sha256"])
        if text is None:
            problems["canon_missing"] += 1
            continue
        cs, ce = int(row["char_start"]), int(row["char_end"])
        if text[cs:ce] != c["text"]:
            raise Refusal(f"chunk {c['chunk_id']}: canon[{cs}:{ce}] is not the pack's chunk text")
        occ = occurrences(text, c["text"])
        entries[c["chunk_id"]] = {
            "sha256": c["sha256"],
            "char_start": cs,
            "char_end": ce,
            "ordinal": occ.index(cs),
            "n_occurrences": len(occ),
            "text_sha256": sha256_text(c["text"]),
        }
        canon_sha[c["sha256"]] = sha256_text(text)
    labels = pack / LABELS_FILE
    return {
        "tool": TOOL,
        "kind": "silver-reanchor-snapshot",
        "rehearsal": bool(rehearsal),
        "pack": str(pack),
        "db": db,
        "created_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "labels_sha256": (
            hashlib.sha256(labels.read_bytes()).hexdigest() if labels.exists() else None
        ),
        "chunks_in_pack": len(chunks),
        "problems": dict(problems),
        "chunks": entries,
        "canon_sha256": canon_sha,
    }


# --------------------------------------------------------------------------- anchor
@dataclass
class ChunkAnchor:
    chunk_id: str
    cls: str
    doc_id: str | None = None
    char_start: int | None = None
    char_end: int | None = None
    chunk_ids_new: tuple[str, ...] = ()
    #: "same" = a new chunk with IDENTICAL offsets exists (it alone is ``chunk_ids_new``);
    #: "re_cut" = no such chunk, ``chunk_ids_new`` = every new chunk overlapping the span;
    #: "" = not anchored. Chunks on this store OVERLAP their neighbours (measured: 130 of 403 G.6a
    #: spans overlap a second chunk on the SAME store), so overlap alone is never read as a split.
    boundaries: str = ""
    chunk_ids_overlap: tuple[str, ...] = ()
    cell_drift: bool = False

    def block(self) -> dict[str, Any]:
        return {
            "anchor_class": self.cls,
            "doc_id": self.doc_id,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "chunk_ids_new": list(self.chunk_ids_new),
            "boundaries": self.boundaries,
            "chunk_ids_overlap": list(self.chunk_ids_overlap),
            "cell_drift": self.cell_drift,
        }


def _locate(
    chunk: dict[str, Any], text: str, snap: dict[str, Any] | None, canon_sha_old: str | None
) -> tuple[str, int | None]:
    """(class, new start offset) for one chunk whose document and canon exist.

    A text occurring EXACTLY ONCE in the new canon is ``text_found`` even when the snapshot recorded
    several occurrences (a twin edited away): the text is identical and the post-check still holds,
    so the recorded ordinal is only needed while several occurrences remain (then it must match the
    recorded occurrence COUNT, else ``ambiguous``). Branch review r1 NIT-2. The overlap set in
    :func:`anchor_chunks` includes ``graphic_dropped`` chunks and may be EMPTY for a ``re_cut``
    span (no new chunk covers it) — ``chunk_ids_new`` is then ``[]`` and no pipeline claim is drawn.
    """
    old = chunk["text"]
    if snap is not None and canon_sha_old is not None and sha256_text(text) == canon_sha_old:
        return "canon_identical", int(snap["char_start"])
    occ = occurrences(text, old)
    if not occ:
        return "chunk_changed", None
    if len(occ) == 1:
        return "text_found", occ[0]
    if snap is not None and snap.get("n_occurrences") == len(occ):
        return "text_found", occ[int(snap["ordinal"])]
    return "ambiguous", None


def anchor_chunks(
    chunks: list[dict[str, Any]],
    store: Store,
    canon: CanonReader,
    snapshot: dict[str, Any] | None,
) -> dict[str, ChunkAnchor]:
    snaps = (snapshot or {}).get("chunks", {})
    canon_old = (snapshot or {}).get("canon_sha256", {})
    doc_of = store.docs_by_sha(sorted({c["sha256"] for c in chunks}))
    new_chunks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in store.chunks_of_docs(sorted(set(doc_of.values()))):
        new_chunks[str(r["doc_id"])].append(r)
    out: dict[str, ChunkAnchor] = {}
    for c in chunks:
        cid, sha = c["chunk_id"], c["sha256"]
        doc_id = doc_of.get(sha)
        if doc_id is None:
            out[cid] = ChunkAnchor(cid, "doc_missing")
            continue
        text = canon.get(sha)
        if text is None:
            out[cid] = ChunkAnchor(cid, "canon_missing", doc_id=doc_id)
            continue
        cls, start = _locate(c, text, snaps.get(cid), canon_old.get(sha))
        if start is None:
            out[cid] = ChunkAnchor(cid, cls, doc_id=doc_id)
            continue
        end = start + len(c["text"])
        if text[start:end] != c["text"]:  # the post-check: never a silent anchor
            raise AnchorPostCheckError(
                f"chunk {cid}: new canon[{start}:{end}] is not the old chunk text ({cls})"
            )
        over = [
            r
            for r in new_chunks.get(doc_id, [])
            if int(r["char_start"]) < end and int(r["char_end"]) > start
        ]
        exact = [r for r in over if int(r["char_start"]) == start and int(r["char_end"]) == end]
        chosen = exact[:1] if exact else over
        drift = any(str(r.get("language")) != str(c.get("language")) for r in chosen)
        out[cid] = ChunkAnchor(
            cid,
            cls,
            doc_id=doc_id,
            char_start=start,
            char_end=end,
            chunk_ids_new=tuple(str(r["chunk_id"]) for r in chosen),
            boundaries="same" if exact else "re_cut",
            chunk_ids_overlap=tuple(str(r["chunk_id"]) for r in over),
            cell_drift=drift,
        )
    return out


def anchor_facts(
    labels: list[dict[str, Any]],
    chunk_of: dict[str, dict[str, Any]],
    anchors: dict[str, ChunkAnchor],
    canon: CanonReader,
) -> list[dict[str, Any]]:
    """Each label row re-emitted with its ``id`` VERBATIM and an ``anchor`` block."""
    out: list[dict[str, Any]] = []
    for lab in labels:
        row = dict(lab)
        old_cid = lab.get("chunk_id")
        ca = anchors.get(old_cid) if old_cid else None
        chunk = chunk_of.get(old_cid) if old_cid else None
        q = lab.get("quote") or ""
        block: dict[str, Any] = {"fact_class": "unanchored", "doc_id": None}
        if ca is not None and ca.cls in ANCHORED_CHUNK_CLASSES and ca.char_start is not None:
            block = {"fact_class": "chunk_anchored", **ca.block()}
            if q and chunk is not None:
                inner = occurrences(chunk["text"], q)
                if len(inner) == 1:
                    block["quote_start"] = ca.char_start + inner[0]
                    block["quote_end"] = ca.char_start + inner[0] + len(q)
        elif not q:
            block = {"fact_class": "no_quote", "doc_id": ca.doc_id if ca else None}
        elif ca is not None and ca.doc_id is not None and chunk is not None:
            text = canon.get(chunk["sha256"])
            hits = occurrences(text, q) if text is not None else []
            if len(hits) == 1:
                block = {
                    "fact_class": "quote_anchored",
                    "doc_id": ca.doc_id,
                    "quote_start": hits[0],
                    "quote_end": hits[0] + len(q),
                    "chunk_class": ca.cls,
                }
            else:
                block = {
                    "fact_class": "quote_ambiguous" if hits else "unanchored",
                    "doc_id": ca.doc_id,
                    "chunk_class": ca.cls,
                }
        elif ca is not None:
            block = {"fact_class": "unanchored", "doc_id": ca.doc_id, "chunk_class": ca.cls}
        row["chunk_id_efinal"] = old_cid
        if (
            block["fact_class"] == "chunk_anchored"
            and ca is not None
            and len(ca.chunk_ids_new) == 1
        ):
            row["chunk_id"] = ca.chunk_ids_new[0]
        row["anchor"] = block
        out.append(row)
    return out


def report(
    chunks: list[dict[str, Any]],
    anchors: dict[str, ChunkAnchor],
    facts: list[dict[str, Any]],
    *,
    pack: Path,
    snapshot: dict[str, Any] | None,
) -> dict[str, Any]:
    cell_of = {c["chunk_id"]: f"{c.get('source_type')}/{c.get('language')}" for c in chunks}
    per_cell: dict[str, Counter[str]] = defaultdict(Counter)
    total: Counter[str] = Counter()
    for cid, a in anchors.items():
        for bucket in (per_cell[cell_of[cid]], total):
            bucket["chunk:" + a.cls] += 1
            if a.cell_drift:
                bucket["chunk:cell_drift"] += 1
            if a.cls in ANCHORED_CHUNK_CLASSES:
                bucket[f"chunk:boundaries={a.boundaries}"] += 1
    for f in facts:
        cell = cell_of.get(f.get("chunk_id_efinal") or "", "unknown")
        for bucket in (per_cell[cell], total):
            bucket["fact:" + f["anchor"]["fact_class"]] += 1
    return {
        "tool": TOOL,
        "kind": "silver-reanchor-report",
        "pack": str(pack),
        "snapshot": None if snapshot is None else snapshot.get("created_utc"),
        "created_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "note": (
            "COUNTS ONLY. chunk classes: "
            + ", ".join(CHUNK_CLASSES)
            + "; fact classes: "
            + ", ".join(FACT_CLASSES)
            + ". quote_anchored is its OWN class — never pooled into the chunk-anchored "
            "headline. boundaries=same: a new chunk has the identical span; boundaries=re_cut: "
            "none does, and the span is covered by the overlapping new chunks. cell_drift: the "
            "chosen new chunk's language differs from the pack's recorded cell (the cell is kept)."
        ),
        "total": dict(sorted(total.items())),
        "per_cell": {k: dict(sorted(v.items())) for k, v in sorted(per_cell.items())},
    }


def run_anchor(
    pack: Path,
    store: Store,
    canon: CanonReader,
    snapshot: dict[str, Any] | None,
    out: Path,
    *,
    labels_file: str = LABELS_FILE,
    allow_rehearsal_snapshot: bool = False,
) -> dict[str, Any]:
    if snapshot is not None and snapshot.get("rehearsal") and not allow_rehearsal_snapshot:
        raise Refusal("the snapshot is a REHEARSAL snapshot (unmerged pack) — not for anchoring")
    if Path(labels_file).name in MERGED_FILES:
        require_merged(pack)
        if not (pack / labels_file).exists():
            raise Refusal(f"{pack}/{labels_file} is absent — finalize has not run")
    chunks = read_jsonl(pack / CHUNKS_FILE)
    anchors = anchor_chunks(chunks, store, canon, snapshot)
    labels = read_jsonl(pack / labels_file)
    chunk_of = {c["chunk_id"]: c for c in chunks}
    facts = anchor_facts(labels, chunk_of, anchors, canon)
    new_ids = sorted({i for a in anchors.values() for i in a.chunk_ids_new})
    out.mkdir(parents=True, exist_ok=True)
    write_jsonl(out / Path(labels_file).name, facts)
    write_jsonl(
        out / CHUNKS_FILE,
        [{**c, "anchor": anchors[c["chunk_id"]].block()} for c in chunks],
    )
    write_jsonl(out / "pipeline-claims.jsonl", store.claims(new_ids) if new_ids else [])
    rep = report(chunks, anchors, facts, pack=pack, snapshot=snapshot)
    (out / "reanchor-report.json").write_text(
        json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return rep


# --------------------------------------------------------------------------- CLI
def assert_database(actual: str, expected: str) -> None:
    if actual != expected:
        raise Refusal(f"current_database() is {actual!r}, not the named --db {expected!r}")


def _sql_store(db: str) -> SqlStore:
    import fable_silver_strata_sample as sample

    dsn = os.environ.get("KM_DATABASE_URL")
    if not dsn:
        raise Refusal("KM_DATABASE_URL is not set")
    store = SqlStore(sample._engine(dsn))
    assert_database(store.current_database(), db)
    return store


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot", help="W9-1, before the reset: offsets + hashes, no text")
    s.add_argument("--pack", type=Path, required=True)
    s.add_argument("--db", required=True)
    s.add_argument("--canon-dir", type=Path, default=CANON_DIR_DEFAULT)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--rehearsal", action="store_true")
    a = sub.add_parser("anchor", help="W9-8, on the re-ingested store")
    a.add_argument("--pack", type=Path, required=True)
    a.add_argument("--anchors", type=Path, help="the W9-1 snapshot (omit only for an older pack)")
    a.add_argument("--db", required=True)
    a.add_argument("--canon-dir", type=Path, default=CANON_DIR_DEFAULT)
    a.add_argument("--out", type=Path, required=True)
    a.add_argument("--labels-file", default=LABELS_FILE)
    a.add_argument("--allow-rehearsal-snapshot", action="store_true")
    args = ap.parse_args(argv)
    try:
        store = _sql_store(args.db)
        canon = CanonReader(args.canon_dir)
        if args.cmd == "snapshot":
            snap = build_snapshot(args.pack, store, canon, db=args.db, rehearsal=args.rehearsal)
            for entry in snap["chunks"].values():
                assert set(entry) <= SNAPSHOT_CHUNK_KEYS
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(snap, indent=1) + "\n", encoding="utf-8")
            print(
                f"snapshot: {len(snap['chunks'])} of {snap['chunks_in_pack']} chunks, "
                f"problems {snap['problems']} → {args.out}"
            )
            return 0
        snapshot = json.loads(args.anchors.read_text(encoding="utf-8")) if args.anchors else None
        rep = run_anchor(
            args.pack,
            store,
            canon,
            snapshot,
            args.out,
            labels_file=args.labels_file,
            allow_rehearsal_snapshot=args.allow_rehearsal_snapshot,
        )
        print(json.dumps(rep["total"], indent=1))
        return 0
    except Refusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 — a DB/driver failure is exit 3
        if type(exc).__module__.startswith(("sqlalchemy", "psycopg")):
            print(f"DB ERROR: {exc}", file=sys.stderr)
            return 3
        raise


if __name__ == "__main__":
    raise SystemExit(main())
