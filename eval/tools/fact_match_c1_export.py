#!/usr/bin/env python3
"""W9-A A-10 — the C1 PASSAGE EXPORT for the revision-2 W1 matcher's fresh held-out pack (lane C1X, session 118).

Governing plan: eval/reports/session-117/lanes/r1/PLAN.txt row R1.1 (c) + R1.4 step 2; owner rulings S117-Q123 (OD-R1-1
(a): a NEW Fable silver pass over FRESH passages, four languages) and S117-Q124 (OD-R1-2 (i): a gold-vs-extractor cell in
the same labelling round). Scoping: eval/reports/session-118/scoping/W9A-SCOPE.txt item A-10, F4, F6.

What it does: from the E-final ``km`` store, READ ONLY, for de / en / ru / zh, a seeded, document-round-robin draw of
FRESH extract-eligible, marker-free ``text``/``table`` chunks of ``active``/``degraded`` documents, plus EVERY persisted
claim on the drawn chunks (the row shape ``fable_silver_strata_sample`` exports and ``fact_match_c0.draw.Pack`` reads).
Documents must be in ``[intake].manifest_path`` (the source_type authority; deploy markers are skipped and counted).
"Fresh" is decided by five doors, numbered by KEY everywhere (code, manifest, report):
  1 ids          — the C0 chunks (both sides of every C0 pair, eval/silver/fact-match-c0/pairs.jsonl, count asserted =
                   619) + every UUID-shaped token in every text file under the silver root;
  2 verbatim text — sha256 of every JSON ``text`` value under the silver root (a copied passage under another id);
  3 near-duplicate — SYMMETRIC shingle overlap with one silver text (a re-chunk, or a spent passage swallowed by a longer
                   chunk);
  4 spent quote  — a verbatim silver ``quote`` of >= 40 chars inside the chunk;
  5 spent span   — the chunk's canonical span overlaps a spent pack's claim span in the same document.
Doors 1-2 filter the supply before the draw; 3-5 (``spent_reason``, ONE importable function) run while reading texts in
rank order; door 1 is re-checked after the draw and doors 1-2 on every re-read (a leak refuses; nothing is written). The
export's own out-dir is skipped. A TRANSLATION of a spent passage is not a door (a different passage for fact-match).

SILVER ROOT: ``--silver-root`` defaults to the MAIN checkout's eval/silver (``MAIN``) and MUST stay there — the spent
pass files are gitignored and exist only in the main checkout; a worktree's eval/silver would silently under-exclude.

Size (r1 PLAN R1.1 (c), derived by code, never typed): per language ``budget_chunks`` = max over the silver packs with a
non-zero yield of max(ceil(100 / yield_MATCH), ceil(140 / yield_NO_MATCH)) from the committed probe
eval/reports/session-117/lanes/r1/probes/p10_silver_match_yield.out.txt. The export takes ceil(reserve x budget) chunks
(capped by the fresh supply); every record carries its 1-based ``rank`` and ``budget_prefix`` (rank <= budget). The draw
is a PREFIX draw (``fable_silver_strata_sample.draw_cell``, no per-document cap): the silver pass labels the prefix and
tops up from the reserve in rank order — no top-up is possible from ``km`` after the W9-3 reset.

The FM-G (gold-vs-extractor) cell of the same round needs NOTHING from ``km`` (synthetic gold + lane D's d1/suite raw
records, both committed; r1 PLAN R1.2 (c)); the manifest pins their sha256 so the round's inputs are fixed together.

OI-201: every read opens ``BEGIN READ ONLY`` + ``SET LOCAL statement_timeout = '30s'`` + ``work_mem 16MB`` in the SQL
itself, keyed on indexes (documents status, chunks_doc_idx, chunks_pkey, claims_chunk_idx) in bounded batches; no vector
column is selected. ``--explain-log`` writes EXPLAIN (ANALYZE, BUFFERS) of the first call of every read shape.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/fact_match_c1_export.py \
        --out-dir eval/silver/fact-match-c1 --explain-log <lane>/probes/c1-export-explain.txt

Exit codes: 0 ok · 2 refused (C0 count, exclusion leak, marker / ineligible row in the draw, budget, exporter not equal
to git HEAD — checked on a LIVE run only; --dry-run returns before it) · 3 DB / DSN.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fable_silver_strata_sample import cluster_summary, deduped_claim_count, draw_cell

from km.ingest.manifest import load_manifest

REPO = Path(__file__).resolve().parents[2]
MAIN = Path(
    "/home/user/source/agentkm"
)  # gitignored silver pass files live in the main checkout only
LANGS = ("de", "en", "ru", "zh")
SEED = 118  # r1 PLAN R1.1(c): "Seed != 108"
NEED = {
    "MATCH": 100,
    "NO_MATCH": 140,
}  # r1 PLAN R1.1(c) per-language split units that size the chunk budget
ALLOCATION = {"MATCH": 100, "UNDECIDED": 50, "NO_MATCH": 140, "canaries": 10}
C0_CHUNKS_EXPECTED = 619
RESERVE_FACTOR = 1.5
NEAR_DUP_MIN = 0.3  # door 3: symmetric shingle overlap >= 0.3 with ONE silver text = not fresh
# door 3 reverse arm: only silver texts with >= 5 sampled shingles (~30+ chars). Chosen on probe p06: at 20 (~90 chars)
# 42 C1 chunks still swallowed a shorter p10 sample chunk at >= 0.5; at 5 every p06 check reads 0 and every budget holds.
REVERSE_MIN_SHINGLES = 5
QUOTE_MIN_CHARS = 40  # door 4: verbatim spent quotes of >= 40 chars
# door 5: spent claim spans (canonical offsets) come only from these claim files
CLAIM_FILES = ("pipeline-claims.jsonl", "chunk-claims.jsonl", "parity-chunk-claims.jsonl")
SHINGLE_K = 12
SHINGLE_SAMPLE = 4
P10_REL = "eval/reports/session-117/lanes/r1/probes/p10_silver_match_yield.out.txt"
C0_PAIRS_REL = "fact-match-c0/pairs.jsonl"
TEXT_SUFFIXES = (".json", ".jsonl", ".md", ".txt", ".tsv", ".csv")
INCLUDED_KINDS = ("text", "table")
STATEMENT_TIMEOUT = "30s"
FM_G_INPUTS = (
    "eval/reports/session-108/lanes/d/d1/suite/records.jsonl",
    "eval/reports/session-108/lanes/d/d1/suite/meta.json",
    "eval/gold/extraction/manifest.json",
    "eval/gold/extraction/passages.jsonl",
    "eval/gold/extraction/passages-zh.jsonl",
    "eval/gold/extraction/passages-authored.jsonl",
)
_UUID_RE = re.compile(rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

Reader = Callable[[str, str, dict[str, Any]], list[dict[str, Any]]]


class ExportRefused(RuntimeError):
    """A named refusal; nothing is written."""


# ------------------------------------------------------------------------------------------- budgets


def plan_budgets(
    p10: dict[str, Any], *, langs: Sequence[str] = LANGS, need: dict[str, int] = NEED
) -> dict[str, dict[str, Any]]:
    """r1 PLAN R1.1(c): budget = max over packs (non-zero yield) of max(ceil(need_s / yield_s)) — the worst pack."""
    out: dict[str, dict[str, Any]] = {}
    for lang in langs:
        best: tuple[int, str, str] | None = None
        skipped: list[str] = []
        per_pack: dict[str, dict[str, int]] = {}
        for key, row in p10.items():
            if not isinstance(row, dict) or not key.endswith(f"|{lang}"):
                continue
            pack = key.rsplit("|", 1)[0]
            ys = {s: float(row.get(f"yield_{s}", 0.0)) for s in need}
            if any(v <= 0 for v in ys.values()):
                skipped.append(pack)
                continue
            per_pack[pack] = {s: math.ceil(need[s] / ys[s]) for s in need}
            for s, n in per_pack[pack].items():
                if best is None or n > best[0]:
                    best = (n, pack, s)
        if best is None:
            raise ExportRefused(
                f"{lang}: no usable yield in the p10 probe — the budget cannot be derived"
            )
        out[lang] = {
            "budget_chunks": best[0],
            "binding": {"pack": best[1], "stratum": best[2]},
            "per_pack_chunks_needed": per_pack,
            "packs_skipped_zero_yield": skipped,
        }
    return out


def export_size(budget: int, *, supply: int, reserve_factor: float) -> int:
    return min(supply, math.ceil(budget * reserve_factor))


# ------------------------------------------------------------------------------------ exclusion sets


def text_sha(s: str) -> str:
    """sha256 of the VERBATIM text (silver packs copy chunks.text byte for byte; SQL computes the same)."""
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def c0_chunk_ids(pairs_path: Path, *, expected: int = C0_CHUNKS_EXPECTED) -> set[str]:
    ids: set[str] = set()
    for line in pairs_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        p = json.loads(line)
        ids.add(str(p["chunk_id"]))
        if p.get("chunk_id_b"):
            ids.add(str(p["chunk_id_b"]))
    if len(ids) != expected:
        raise ExportRefused(f"C0 chunk count {len(ids)} != expected {expected} ({pairs_path})")
    return ids


@dataclass
class SilverExclusions:
    ids: set[str]
    text_shas: set[str]
    files_scanned: int
    per_pack_files: dict[str, int] = field(default_factory=dict)
    #: the unique verbatim ``text`` values (door 3, near-duplicate containment)
    texts: list[str] = field(default_factory=list)
    #: verbatim ``quote`` values of >= QUOTE_MIN_CHARS chars anywhere under the silver root (door 4)
    quotes: set[str] = field(default_factory=set)
    #: canonical-offset claim spans of the spent packs' claim files, by document sha256 (door 5)
    spans: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    spans_unmapped: int = 0

    def digest(self) -> str:
        h = hashlib.sha256()
        for i in sorted(self.ids):
            h.update(i.encode() + b"\n")
        h.update(b"--\n")
        for t in sorted(self.text_shas):
            h.update(t.encode() + b"\n")
        return h.hexdigest()


def _dicts(obj: Any) -> Iterable[dict[str, Any]]:
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _dicts(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _dicts(v)


def _texts(obj: Any) -> Iterable[str]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "text" and isinstance(v, str) and v.strip():
                yield v
            else:
                yield from _texts(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _texts(v)


def collect_silver_exclusions(root: Path, *, skip: Sequence[Path] = ()) -> SilverExclusions:
    """Every UUID-shaped token in every text file under ``root`` + sha256 of every JSON ``text`` value.

    Over-inclusive on purpose (claim / doc / pair ids land in the set too): only chunk ids can ever match a chunk, so
    an extra id excludes nothing, while a missed chunk id would leak a labelled passage into C1.
    """
    skip_resolved = [p.resolve() for p in skip]
    ids: set[str] = set()
    shas: set[str] = set()
    texts: set[str] = set()
    quotes: set[str] = set()
    doc_sha: dict[str, str] = {}
    raw_spans: list[tuple[str, int, int]] = []
    n = 0
    per_pack: Counter[str] = Counter()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in TEXT_SUFFIXES:
            continue
        rp = path.resolve()
        if any(rp.is_relative_to(s) for s in skip_resolved):
            continue
        n += 1
        per_pack[path.relative_to(root).parts[0]] += 1
        raw = path.read_bytes()
        ids.update(m.decode() for m in _UUID_RE.findall(raw.lower()))
        if path.suffix in (".json", ".jsonl"):
            body = raw.decode("utf-8", errors="replace")
            docs: list[Any] = []
            try:
                docs = [json.loads(body)] if path.suffix == ".json" else []
            except json.JSONDecodeError:
                docs = []
            if path.suffix == ".jsonl" or not docs:
                for line in body.splitlines():
                    if line.strip():
                        try:
                            docs.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
            is_claims = path.name in CLAIM_FILES
            for d in docs:
                for t in _texts(d):
                    shas.add(text_sha(t))
                    texts.add(t)
                for node in _dicts(d):
                    q = node.get("quote")
                    if isinstance(q, str) and len(q) >= QUOTE_MIN_CHARS:
                        quotes.add(q)
                    did, sha = node.get("doc_id"), node.get("sha256")
                    if isinstance(did, str) and isinstance(sha, str) and len(sha) == 64:
                        doc_sha[did] = sha
                    cs, ce = node.get("char_start"), node.get("char_end")
                    if (
                        is_claims
                        and isinstance(did, str)
                        and isinstance(cs, int)
                        and isinstance(ce, int)
                    ):
                        raw_spans.append((did, cs, ce))
    spans: dict[str, list[tuple[int, int]]] = defaultdict(list)
    unmapped = 0
    for did, cs, ce in raw_spans:
        if did in doc_sha:
            spans[doc_sha[did]].append((cs, ce))
        else:
            unmapped += 1
    return SilverExclusions(
        ids=ids,
        text_shas=shas,
        files_scanned=n,
        per_pack_files=dict(per_pack),
        texts=sorted(texts),
        quotes=quotes,
        spans={k: sorted(v) for k, v in spans.items()},
        spans_unmapped=unmapped,
    )


def shingles(t: str) -> set[int]:
    """Char-``SHINGLE_K``-gram hashes of the whitespace-collapsed, casefolded text, 1 in ``SHINGLE_SAMPLE`` kept."""
    t = " ".join(t.split()).casefold()
    out: set[int] = set()
    for i in range(max(0, len(t) - SHINGLE_K + 1)):
        h = int.from_bytes(
            hashlib.blake2b(t[i : i + SHINGLE_K].encode("utf-8"), digest_size=8).digest(), "big"
        )
        if h % SHINGLE_SAMPLE == 0:
            out.add(h)
    return out


class NearDup:
    """Door 3 index: char-12-gram shingle overlap between a chunk and ONE silver text, in BOTH directions.

    forward = shared / |shingles(chunk)|  — the chunk is (mostly) a copy of a silver text;
    reverse = shared / |shingles(silver text)|, only for silver texts with >= ``REVERSE_MIN_SHINGLES`` sampled shingles
              (short label strings would match trivially) — a spent passage SWALLOWED by a longer re-chunked chunk.
    The C0 chunk ids are mostly NOT live ids in today's store (probe p04), and a re-chunked passage changes both its id
    and its verbatim text — so "never a spent passage" needs content keys that survive re-chunking.
    """

    def __init__(self, texts: Sequence[str], *, reverse_min: int = REVERSE_MIN_SHINGLES) -> None:
        self.reverse_min = reverse_min
        self.inv: dict[int, list[int]] = defaultdict(list)
        self.size: list[int] = []
        for j, t in enumerate(texts):
            sh = shingles(t)
            self.size.append(len(sh))
            for h in sh:
                self.inv[h].append(j)

    def _hits(self, text: str) -> tuple[int, Counter[int]]:
        sh = shingles(text)
        hits: Counter[int] = Counter()
        for h in sh:
            for j in self.inv.get(h, ()):
                hits[j] += 1
        return len(sh), hits

    def containment(self, text: str) -> float:
        """Forward only (kept for the probes and the known-worse test arm)."""
        n, hits = self._hits(text)
        return max(hits.values(), default=0) / n if n else 0.0

    def score(self, text: str) -> float:
        """max(forward, reverse) — the door-3 score."""
        n, hits = self._hits(text)
        if not n:
            return 0.0
        fwd = max(hits.values(), default=0) / n
        rev = max(
            (c / self.size[j] for j, c in hits.items() if self.size[j] >= self.reverse_min),
            default=0.0,
        )
        return max(fwd, rev)


class QuoteIndex:
    """Door 4 index: verbatim spent quotes (>= QUOTE_MIN_CHARS chars), keyed by their first 12 characters."""

    def __init__(self, quotes: Iterable[str]) -> None:
        self.by_head: dict[str, list[str]] = defaultdict(list)
        for q in sorted(set(quotes)):
            self.by_head[q[:12]].append(q)

    def found_in(self, text: str) -> bool:
        for i in range(max(0, len(text) - 11)):
            for q in self.by_head.get(text[i : i + 12], ()):
                if text.startswith(q, i):
                    return True
        return False


@dataclass
class SpentIndex:
    """The content doors 3-5 over the spent (silver) material; build with ``build_spent_index``."""

    near: NearDup
    quotes: QuoteIndex
    spans: dict[str, list[tuple[int, int]]]
    near_dup_min: float = NEAR_DUP_MIN


def build_spent_index(
    silver: SilverExclusions,
    *,
    near_dup_min: float = NEAR_DUP_MIN,
    reverse_min: int = REVERSE_MIN_SHINGLES,
) -> SpentIndex:
    return SpentIndex(
        NearDup(silver.texts, reverse_min=reverse_min),
        QuoteIndex(silver.quotes),
        silver.spans,
        near_dup_min,
    )


def spent_reason(
    text: str,
    spent: SpentIndex,
    *,
    doc_sha256: str | None = None,
    char_start: int | None = None,
    char_end: int | None = None,
) -> str | None:
    """THE content door (importable; lane R1B reuses it): why a passage is SPENT, or None if it is fresh.

    ``"near_duplicate"`` (door 3) — symmetric shingle overlap with one silver text >= ``spent.near_dup_min``;
    ``"spent_quote"`` (door 4) — a verbatim silver ``quote`` of >= QUOTE_MIN_CHARS chars occurs in the text;
    ``"spent_span"`` (door 5) — the passage's canonical span [char_start, char_end) of document ``doc_sha256`` overlaps a
    claim span of a spent pack's claim file in the same document (needs all three coordinates; skipped otherwise).
    Doors 1-2 (ids, verbatim text sha256) are cheaper and run on the supply before this.
    """
    if spent.near.score(text) >= spent.near_dup_min:
        return "near_duplicate"
    if spent.quotes.found_in(text):
        return "spent_quote"
    if doc_sha256 is not None and char_start is not None and char_end is not None:
        for cs, ce in spent.spans.get(doc_sha256, ()):
            if cs < char_end and char_start < ce:
                return "spent_span"
    return None


# --------------------------------------------------------------------------------- the supply filter


def _filter_supply_unchecked(
    rows: Sequence[dict[str, Any]], *, langs: Sequence[str]
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    kept: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["language"] in langs:
            kept[r["language"]].append(r)
    return kept, {}


def filter_supply(
    rows: Sequence[dict[str, Any]],
    *,
    c0: set[str],
    silver: SilverExclusions,
    langs: Sequence[str],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Doors 1-2 on the supply (before the draw): door 1 ids (C0 chunks, silver-pack ids), door 2 verbatim-text sha256;
    rows of a language outside ``langs`` are refused and counted."""
    kept: dict[str, list[dict[str, Any]]] = defaultdict(list)
    stats: dict[str, Any] = {
        lg: {
            "supply_eligible": 0,
            "excluded_c0": 0,
            "excluded_silver_id": 0,
            "excluded_silver_text": 0,
            "supply_fresh": 0,
        }
        for lg in langs
    }
    stats["_foreign_language_rows_refused"] = 0
    for r in rows:
        lg = r["language"]
        if lg not in langs:
            stats["_foreign_language_rows_refused"] += 1
            continue
        s = stats[lg]
        s["supply_eligible"] += 1
        cid = str(r["chunk_id"])
        if cid in c0:
            s["excluded_c0"] += 1
        elif cid in silver.ids:
            s["excluded_silver_id"] += 1
        elif r.get("text_sha256") in silver.text_shas:
            s["excluded_silver_text"] += 1
        else:
            s["supply_fresh"] += 1
            kept[lg].append(r)
    return kept, stats


def assert_fresh(chunk_ids: Iterable[str], *, c0: set[str], silver: SilverExclusions) -> None:
    """Re-check of door 1 after the draw (not a door of its own): any C0 or silver id in the drawn set refuses the export."""
    ids = set(chunk_ids)
    if ids & c0:
        raise ExportRefused(f"{len(ids & c0)} C0 chunk(s) in the C1 draw")
    if ids & silver.ids:
        raise ExportRefused(f"{len(ids & silver.ids)} silver-pack chunk(s) in the C1 draw")


# -------------------------------------------------------------------------------------------- reads

Q_DOCS = (
    "SELECT doc_id::text AS doc_id, sha256, filename, source_type::text AS source_type"
    "  FROM km.documents WHERE status IN ('active', 'degraded') ORDER BY sha256"
)
Q_SUPPLY = (
    "SELECT c.chunk_id::text AS chunk_id, c.doc_id::text AS doc_id, c.seq, c.kind, c.language,"
    "       encode(sha256(convert_to(c.text, 'UTF8')), 'hex') AS text_sha256"
    "  FROM km.chunks c"
    " WHERE c.doc_id = ANY(%(doc_ids)s::uuid[]) AND c.language = ANY(%(langs)s::text[])"
    "   AND c.kind = ANY(%(kinds)s::text[]) AND c.extract_eligible AND NOT c.graphic_dropped"
    "   AND length(btrim(c.text)) > 0"
)
Q_TEXT = (
    "SELECT chunk_id::text AS chunk_id, doc_id::text AS doc_id, seq, kind, language, section_path,"
    "       char_start, char_end, extract_eligible, graphic_dropped, text"
    "  FROM km.chunks WHERE chunk_id = ANY(%(ids)s::uuid[])"
)
Q_CLAIMS = (
    "SELECT claim_id::text AS claim_id, doc_id::text AS doc_id, chunk_id::text AS chunk_id,"
    "       entity_surface, attribute_surface, value_raw, quote, modality::text AS modality,"
    "       polarity::text AS polarity, char_start, char_end, language"
    "  FROM km.claims WHERE chunk_id = ANY(%(ids)s::uuid[]) ORDER BY chunk_id, claim_id"
)


def live_reader(dsn: str, *, explain_log: Path | None = None) -> Reader:
    """A psycopg reader: every call is its own ``BEGIN READ ONLY`` transaction, rolled back."""
    import psycopg
    from psycopg.rows import dict_row

    url = dsn.replace("postgresql+psycopg://", "postgresql://", 1)
    conn = psycopg.connect(url, autocommit=True, row_factory=dict_row)
    explained: set[str] = set()

    def read(shape: str, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        with conn.cursor() as cur:
            cur.execute("BEGIN READ ONLY")
            try:
                cur.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")
                cur.execute("SET LOCAL work_mem = '16MB'")
                if explain_log is not None and shape not in explained:
                    explained.add(shape)
                    cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, params)
                    plan = "\n".join(str(next(iter(r.values()))) for r in cur.fetchall())
                    with explain_log.open("a", encoding="utf-8") as fh:
                        fh.write(f"=== shape {shape} (first call)\n{plan}\n\n")
                cur.execute(sql, params)
                rows = [dict(r) for r in cur.fetchall()] if cur.description else []
            finally:
                cur.execute("ROLLBACK")
        return rows

    return read


# ------------------------------------------------------------------------------------------- export


@dataclass
class ExportResult:
    records: list[dict[str, Any]]
    claims: list[dict[str, Any]]
    per_language: dict[str, dict[str, Any]]
    foreign_language_rows_refused: int
    documents_not_in_manifest: int
    documents_active: int


def _batched(xs: Sequence[str], n: int) -> Iterable[list[str]]:
    for i in range(0, len(xs), n):
        yield list(xs[i : i + n])


def export(
    read: Reader,
    *,
    langs: Sequence[str],
    seed: int,
    budgets: dict[str, int],
    reserve_factor: float,
    c0: set[str],
    silver: SilverExclusions,
    spent: SpentIndex | None = None,
    manifest_shas: set[str] | None = None,
    doc_batch: int = 25,
    id_batch: int = 100,
) -> ExportResult:
    docs = read("docs", Q_DOCS, {})
    doc_by_id = {str(d["doc_id"]): d for d in docs}
    supply: list[dict[str, Any]] = []
    for window in _batched(sorted(doc_by_id), doc_batch):
        supply.extend(
            read(
                "supply",
                Q_SUPPLY,
                {"doc_ids": window, "langs": list(langs), "kinds": list(INCLUDED_KINDS)},
            )
        )
    # eligibility: a document must be in [intake].manifest_path (the source_type authority) — deploy markers are not
    not_in_manifest: Counter[str] = Counter()
    docs_not_in_manifest: set[str] = set()
    if manifest_shas is not None:
        in_manifest = []
        for r in supply:
            if str(doc_by_id[str(r["doc_id"])]["sha256"]) in manifest_shas:
                in_manifest.append(r)
            else:
                not_in_manifest[str(r["language"])] += 1
                docs_not_in_manifest.add(str(r["doc_id"]))
        supply = in_manifest
    kept, stats = filter_supply(supply, c0=c0, silver=silver, langs=langs)

    records: list[dict[str, Any]] = []
    claims: list[dict[str, Any]] = []
    per_language: dict[str, dict[str, Any]] = {}
    for lang in langs:
        rows = kept.get(lang, [])
        by_doc: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            # draw_cell skips blank text; the SQL already refused blank text, so a sentinel stands in for it here
            by_doc[str(r["doc_id"])].append({**r, "text": "x"})
        lang_docs = [doc_by_id[d] for d in by_doc]
        want = export_size(budgets[lang], supply=len(rows), reserve_factor=reserve_factor)
        # the FULL seeded order of the doors-1-2-fresh supply; the content doors 3-5 drop chunks in rank order, which keeps
        # the prefix property (dropping preserves relative order, truncation takes a prefix)
        order = draw_cell(
            lang_docs, by_doc, seed=seed, cell=("c1", lang), want=len(rows), doc_cap=10**9
        )
        assert_fresh(
            [str(c["chunk_id"]) for c in order], c0=c0, silver=silver
        )  # re-check of door 1
        picked: list[dict[str, Any]] = []
        full: dict[str, dict[str, Any]] = {}
        read_n = 0
        spent_n: Counter[str] = Counter()
        pos = 0
        while len(picked) < want and pos < len(order):
            window = order[pos : pos + id_batch]
            pos += len(window)
            got = {
                str(r["chunk_id"]): r
                for r in read("text", Q_TEXT, {"ids": [str(c["chunk_id"]) for c in window]})
            }
            for c in window:
                i = str(c["chunk_id"])
                f = got.get(i)
                read_n += 1
                if (
                    f is None
                    or f["graphic_dropped"]
                    or not f["extract_eligible"]
                    or f["language"] != lang
                    or text_sha(f["text"] or "") in silver.text_shas
                ):
                    raise ExportRefused(f"{lang}: a drawn chunk failed the re-read assertion")
                reason = (
                    spent_reason(
                        f["text"] or "",
                        spent,
                        doc_sha256=str(c["_doc"]["sha256"]),
                        char_start=f.get("char_start"),
                        char_end=f.get("char_end"),
                    )
                    if spent is not None
                    else None
                )
                if reason is not None:
                    spent_n[reason] += 1
                    continue
                full[i] = f
                picked.append(c)
                if len(picked) >= want:
                    break
        ids = [str(c["chunk_id"]) for c in picked]
        lang_claims: list[dict[str, Any]] = []
        for w in _batched(ids, id_batch):
            lang_claims.extend(read("claims", Q_CLAIMS, {"ids": w}))
        for rank, c in enumerate(picked, start=1):
            f = full[str(c["chunk_id"])]
            d = c["_doc"]
            records.append(
                {
                    "chunk_id": str(c["chunk_id"]),
                    "doc_id": str(d["doc_id"]),
                    "sha256": str(d["sha256"]),
                    "filename": d.get("filename"),
                    "source_type": d.get("source_type"),
                    "language": lang,
                    "section_path": f.get("section_path"),
                    "chunk_kind": f.get("kind"),
                    "seq": f.get("seq"),
                    "char_start": f.get("char_start"),
                    "char_end": f.get("char_end"),
                    "rank": rank,
                    "budget_prefix": rank <= budgets[lang],
                    "text": f.get("text"),
                }
            )
        claims.extend(lang_claims)
        prefix_ids = set(ids[: budgets[lang]])
        per_language[lang] = {
            **stats[lang],
            "documents_with_fresh_supply": len(by_doc),
            "budget_chunks": budgets[lang],
            "reserve_factor": reserve_factor,
            "chunks_wanted": want,
            "chunks_read_in_rank_order": read_n,
            "excluded_not_in_manifest": not_in_manifest.get(lang, 0),
            "excluded_near_duplicate": spent_n.get("near_duplicate", 0),
            "excluded_spent_quote": spent_n.get("spent_quote", 0),
            "excluded_spent_span": spent_n.get("spent_span", 0),
            "chunks_exported": len(picked),
            "budget_prefix_chunks": min(len(picked), budgets[lang]),
            "budget_met_by_supply": len(picked) >= budgets[lang],
            "table_chunks_exported": sum(1 for c in picked if c.get("kind") == "table"),
            "claim_rows_exported": len(lang_claims),
            "claim_rows_in_budget_prefix": sum(
                1 for x in lang_claims if x["chunk_id"] in prefix_ids
            ),
            "n_claims_deduped": deduped_claim_count(lang_claims),
            "chunks_with_zero_claims": len(set(ids) - {x["chunk_id"] for x in lang_claims}),
            "source_type_counts": dict(
                sorted(Counter(str(c["_doc"].get("source_type")) for c in picked).items())
            ),
            **cluster_summary(picked),
            "budget_prefix_clusters": cluster_summary(picked[: budgets[lang]]),
        }
    return ExportResult(
        records=records,
        claims=claims,
        per_language=per_language,
        foreign_language_rows_refused=int(stats["_foreign_language_rows_refused"]),
        documents_not_in_manifest=len(docs_not_in_manifest),
        documents_active=len(docs),
    )


# --------------------------------------------------------------------------------------------- main


def _sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _repo_rel(p: Path) -> str:
    try:
        return str(p.relative_to(REPO))
    except ValueError:
        return str(p.resolve())


def _intake_manifest_path() -> Path:
    import tomllib

    raw = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))["intake"]["manifest_path"]
    p = Path(raw)
    return p if p.is_absolute() else REPO / p


def _tool_matches_head() -> bool:
    try:
        r = subprocess.run(
            [
                "git",
                "-C",
                str(REPO),
                "diff",
                "--quiet",
                "HEAD",
                "--",
                "eval/tools/fact_match_c1_export.py",
            ],
            capture_output=True,
        )
    except OSError:
        return False
    return r.returncode == 0


def _git_head() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--out-dir", type=Path, default=REPO / "eval/silver/fact-match-c1")
    ap.add_argument("--silver-root", type=Path, default=MAIN / "eval/silver")
    ap.add_argument("--p10", type=Path, default=REPO / P10_REL)
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--reserve-factor", type=float, default=RESERVE_FACTOR)
    ap.add_argument("--langs", nargs="+", default=list(LANGS))
    ap.add_argument("--near-dup-min", type=float, default=NEAR_DUP_MIN)
    ap.add_argument("--reverse-min-shingles", type=int, default=REVERSE_MIN_SHINGLES)
    ap.add_argument(
        "--intake-manifest",
        type=Path,
        default=None,
        help="default: km.toml [intake].manifest_path, resolved against the km.toml directory",
    )
    ap.add_argument("--explain-log", type=Path)
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    ap.add_argument("--dry-run", action="store_true", help="budgets + exclusion sets only; no DB")
    args = ap.parse_args(argv)
    if args.seed == 108:
        print("REFUSED: seed 108 is C0's (r1 PLAN R1.1(c): seed != 108)", file=sys.stderr)
        return 2
    try:
        # the probe output is a JSON object followed by its "rc=0" line
        p10, _ = json.JSONDecoder().raw_decode(args.p10.read_text(encoding="utf-8"))
        budgets = plan_budgets(p10, langs=args.langs)
        c0 = c0_chunk_ids(args.silver_root / C0_PAIRS_REL)
        silver = collect_silver_exclusions(args.silver_root, skip=[args.out_dir])
        manifest_path = args.intake_manifest or _intake_manifest_path()
        manifest_shas = set(load_manifest(manifest_path))
    except ExportRefused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    print(
        f"budgets {json.dumps({k: v['budget_chunks'] for k, v in budgets.items()})}; C0 chunks {len(c0)};"
        f" silver files {silver.files_scanned} ids {len(silver.ids)} text_shas {len(silver.text_shas)}"
    )
    if args.dry_run:
        return 0
    head = _git_head()
    if not _tool_matches_head():
        print(
            "REFUSED: the exporter differs from git HEAD — commit it first so the manifest's git_head is the"
            " exporting commit",
            file=sys.stderr,
        )
        return 2
    if not args.dsn:
        print("no DSN", file=sys.stderr)
        return 3
    if args.explain_log:
        args.explain_log.parent.mkdir(parents=True, exist_ok=True)
        args.explain_log.write_text("", encoding="utf-8")
    try:
        read = live_reader(args.dsn, explain_log=args.explain_log)
        dbname = read("dbname", "SELECT current_database() AS db", {})[0]["db"]
        res = export(
            read,
            langs=args.langs,
            seed=args.seed,
            budgets={k: v["budget_chunks"] for k, v in budgets.items()},
            reserve_factor=args.reserve_factor,
            c0=c0,
            silver=silver,
            spent=build_spent_index(
                silver, near_dup_min=args.near_dup_min, reverse_min=args.reverse_min_shingles
            ),
            manifest_shas=manifest_shas,
        )
    except ExportRefused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 — DB / driver failure
        print(f"DB: {type(e).__name__}: {e}", file=sys.stderr)
        return 3

    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    (out / "sample-chunks.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in res.records), encoding="utf-8"
    )
    (out / "pipeline-claims.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in res.claims),
        encoding="utf-8",
    )
    data_files = ("sample-chunks.jsonl", "pipeline-claims.jsonl")
    manifest = {
        "tool": "eval/tools/fact_match_c1_export.py",
        "tool_sha256": _sha_file(Path(__file__)),
        "git_head": head,
        "git_head_note": "the exporting commit: the run refuses unless the exporter equals its HEAD blob",
        "generated_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "database": dbname,
        "governing": "r1 PLAN R1.1(c) + R1.4 step 2; S117-Q123 (a), S117-Q124 (i); W9A-SCOPE A-10/F4/F6",
        "seed": args.seed,
        "languages": list(args.langs),
        "allocation_per_language": ALLOCATION,
        "budget_rule": "max over packs with non-zero yield of max(ceil(100/yield_MATCH), ceil(140/yield_NO_MATCH))",
        "budget_source": {"path": P10_REL, "sha256": _sha_file(args.p10)},
        "budgets": budgets,
        "reserve_factor": args.reserve_factor,
        "draw": "fable_silver_strata_sample.draw_cell, cell=('c1', lang), no per-document cap (round-robin);"
        " rank = draw order; budget_prefix = rank <= budget_chunks (prefix property: top up in rank order)",
        "eligibility": "documents.status in (active, degraded) AND documents.sha256 in [intake].manifest_path;"
        " chunks.kind in (text, table); extract_eligible; NOT graphic_dropped; non-blank text; chunks.language in"
        " languages — re-asserted on the drawn ids",
        "intake_manifest": {
            # repo-relative (a worktree path is a symlink that dies with the worktree); the sha256 is the pin
            "path": _repo_rel(manifest_path),
            "sha256": _sha_file(manifest_path),
            "documents_not_in_manifest_skipped": res.documents_not_in_manifest,
        },
        "exclusions": {
            "c0_pairs": {"path": f"eval/silver/{C0_PAIRS_REL}", "chunks": len(c0)},
            "silver_root": str(args.silver_root),
            "silver_files_scanned": silver.files_scanned,
            "silver_files_per_pack": silver.per_pack_files,
            "silver_uuid_tokens": len(silver.ids),
            "silver_text_sha256s": len(silver.text_shas),
            "exclusion_set_sha256": silver.digest(),
            "out_dir_skipped": True,
            "doors": {
                "1_ids": "the 619 C0 chunk ids + every UUID token in any text file under the silver root",
                "2_verbatim_text": "sha256(chunks.text) equal to sha256 of any JSON 'text' value under the silver root",
                "3_near_duplicate": f"max(forward, reverse) char-{SHINGLE_K}-gram shingle overlap (casefolded,"
                f" whitespace-collapsed, 1 in {SHINGLE_SAMPLE} sampled by blake2b) with ONE silver JSON text >="
                f" {args.near_dup_min}; forward = shared/|chunk|; reverse = shared/|silver text| only for silver texts"
                f" with >= {args.reverse_min_shingles} sampled shingles",
                "4_spent_quote": f"a verbatim JSON 'quote' value of >= {QUOTE_MIN_CHARS} chars under the silver root"
                " occurs in the chunk text",
                "5_spent_span": f"the chunk's canonical span overlaps a claim span of a spent claim file {CLAIM_FILES}"
                " in the same document (doc_id -> sha256 via the packs' own records)",
                "order": "doors 1-2 on the supply; 3-5 while reading texts in rank order; door 1 re-checked after"
                " the draw, doors 1-2 re-checked on each re-read",
                "function": "fact_match_c1_export.spent_reason (doors 3-5)",
            },
            "silver_texts_unique": len(silver.texts),
            "silver_quotes_ge_min": len(silver.quotes),
            "silver_claim_spans_mapped": sum(len(v) for v in silver.spans.values()),
            "silver_claim_spans_unmapped_doc": silver.spans_unmapped,
            "why_content_doors": "C0 chunk ids are mostly not live ids in this store (probe p04); a re-chunked"
            " passage changes both its id and its verbatim text, and a longer chunk can swallow a spent passage",
            "not_a_door_cross_language": "a TRANSLATION of a spent passage is not excluded: a fact-match pair joins"
            " silver and extractor claims on the SAME passage, so a translated copy is a different passage (A-11"
            " should not re-discover this; de is mostly parallel-translation html)",
        },
        "documents_active_or_degraded": res.documents_active,
        "foreign_language_rows_refused": res.foreign_language_rows_refused,
        "per_language": res.per_language,
        "total_chunks": len(res.records),
        "total_claim_rows": len(res.claims),
        "fm_g_inputs": {
            "note": "FM-G (gold vs extractor, S117-Q124 (i)) reads synthetic gold + lane D d1/suite raw records;"
            " nothing from km. Pinned here so the round's inputs are fixed together.",
            "files": {
                p: (_sha_file(REPO / p) if (REPO / p).is_file() else None) for p in FM_G_INPUTS
            },
        },
        "files": {f: _sha_file(out / f) for f in data_files},
    }
    (out / "export-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    sums = "".join(f"{_sha_file(out / f)}  {f}\n" for f in (*data_files, "export-manifest.json"))
    (out / "SHA256SUMS.txt").write_text(sums, encoding="utf-8")
    for lang, st in res.per_language.items():
        print(
            f"{lang}: fresh {st['supply_fresh']} budget {st['budget_chunks']} exported {st['chunks_exported']}"
            f" claims {st['claim_rows_exported']} docs {st['clusters_document_level']}"
        )
    print(f"wrote {len(res.records)} chunks, {len(res.claims)} claim rows -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
