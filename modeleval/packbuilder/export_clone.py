"""Read-only export of the kmeval source inputs from the clone database ``km_ui`` (plan §4.2, R-139-4).

What it exports, into a ``local-only`` staging directory (every file here carries corpus text):

* ``docs.jsonl`` — the candidate documents (born-digital, non-synthetic, en/ru/zh, present in the clone);
* ``chunks.jsonl`` — EVERY chunk of those documents with every eligibility flag production reads
  (``load_extract_doc``: kind in ``ELIGIBLE_KINDS``, NOT quoted, extract_eligible, retrievable), exported,
  never
  pre-filtered; ``production_extract_eligible`` is the conjunction, computed here for convenience;
* ``known_attributes.jsonl`` — the per-document KNOWN_ATTRIBUTES block + its meta, by km's own reader
  (``attribute_candidates.load_candidates``, OI-1369) and selector; see :func:`known_attributes_for_doc`;
* ``pages.jsonl`` — the published entity/topic pages whose current revision cites a claim from a candidate
doc,
  loaded through production ``synth_select._matched_pages`` (the composer's ``PageRef`` loader);
* ``han_queue.jsonl`` — the Han ``entity_merge`` review queue as gold-draw manifest rows whose
``left``/``right``
  snapshots are production ``packs.pack_snapshot(packs.build_pack(...))`` (``campaign.packs_from_manifest``
  reads
  the file directly), stratified by producer path x signal class.

Database discipline: the DSN is built for ``km_ui`` (never ``km``); every transaction is ``READ ONLY`` with a
60 s statement timeout; ``current_database()`` is asserted after connecting and ``km`` is refused.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

REFUSED_DATABASES: frozenset[str] = frozenset({"km"})
DEFAULT_CLONE_DB = "km_ui"
ENV_FILE = Path("/etc/km/env")
STATEMENT_TIMEOUT = "60s"
LANGS: tuple[str, ...] = ("en", "ru", "zh")
DEFAULT_HAN_CAP = 600
HAN_SEED = "kmeval-s139-han-queue"
_BATCH_DOCS = 40
_PAGE_BATCH = 400  # synth_select._MAX_ROWS is 500: stay under it so no page is LIMITed away


class ProductionRefused(RuntimeError):
    """Raised when a connection reaches (or a DSN names) a refused database."""


# ----------------------------------------------------------------------------------------------- connection


def _base_dsn(env_file: Path = ENV_FILE) -> str:
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("KM_DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError(f"{env_file}: no KM_DATABASE_URL line")


def dsn_for(database: str, *, base: str | None = None, env_file: Path = ENV_FILE) -> str:
    """The server DSN of ``base`` (default: ``/etc/km/env``'s) with its database replaced by ``database``.

    Refuses a refused database name BEFORE any connection exists."""
    if database in REFUSED_DATABASES:
        raise ProductionRefused(f"refusing to build a DSN for database {database!r}")
    raw = base or _base_dsn(env_file)
    parts = urlsplit(raw)
    scheme = "postgresql+psycopg" if parts.scheme in ("postgresql", "postgres") else parts.scheme
    return urlunsplit(parts._replace(scheme=scheme, path="/" + database))


def ro_engine(dsn: str) -> Engine:
    """An engine whose every session defaults to read-only with the statement timeout (belt), on top of the
    per-transaction ``SET TRANSACTION READ ONLY`` in :func:`ro_connection` (braces)."""
    return sa.create_engine(
        dsn,
        pool_pre_ping=False,
        connect_args={
            "options": f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT}",
            "application_name": "kmeval-export",
        },
    )


def guard_database(conn: Connection, refused: Iterable[str] = REFUSED_DATABASES) -> str:
    """Assert the database the connection REACHED is not refused (never trust the DSN alone)."""
    got = str(conn.execute(sa.text("SELECT current_database()")).scalar_one())
    if got in set(refused):
        raise ProductionRefused(f"connected to {got!r}: refused (kmeval exports never read production)")
    return got


@contextmanager
def ro_connection(
    engine: Engine, *, refused: Iterable[str] = REFUSED_DATABASES
) -> Iterator[tuple[Connection, str]]:
    """``BEGIN READ ONLY`` + ``SET statement_timeout`` + the database guard; always rolled back."""
    with engine.connect() as conn:
        conn.execute(sa.text("SET TRANSACTION READ ONLY"))  # first statement of the autobegun transaction
        conn.execute(sa.text(f"SET statement_timeout = '{STATEMENT_TIMEOUT}'"))
        try:
            db = guard_database(conn, refused)
            ro = conn.execute(sa.text("SHOW transaction_read_only")).scalar_one()
            if ro != "on":
                raise ProductionRefused(f"transaction_read_only={ro!r}; refusing to export")
            yield conn, db
        finally:
            conn.rollback()


# ----------------------------------------------------------------------------------------------- documents


def born_digital_non_synthetic(row: dict[str, Any]) -> bool:
    """The manifest predicate for a candidate document (recorded verbatim in export_meta.json).

    Born-digital: not a scan (no ``scan_of``, ``pair_role`` != ``scan``, no ``scan`` in ``provenance``).
    Non-synthetic: ``synthetic`` not in ``provenance`` and the bucket is not a synthetic bucket (D, T4)."""
    prov = str(row.get("provenance") or "").lower()
    if row.get("scan_of") or row.get("pair_role") == "scan" or "scan" in prov:
        return False
    if "synthetic" in prov or str(row.get("bucket") or "") in ("D", "T4"):
        return False
    return True


CANDIDATE_PREDICATE = (
    "manifest row: no scan_of, pair_role != 'scan', 'scan' not in provenance, 'synthetic' not in provenance, "
    "bucket not in (D, T4); language (manifest, else km.documents.language) in (en, ru, zh); "
    "sha256 present in "
    "the clone's km.documents"
)


def manifest_candidates(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """sha256 -> manifest row for every born-digital non-synthetic row (language: decided after the join)."""
    out: dict[str, dict[str, Any]] = {}
    for row in manifest.get("files") or []:
        if born_digital_non_synthetic(row):
            out[str(row["sha256"])] = row
    return out


_DOCS_SQL = """
SELECT doc_id::text AS doc_id, sha256, canon_sha256, source_type::text AS source_type, status::text AS status,
       language, filename, ext, page_count
  FROM km.documents WHERE sha256 = ANY(:shas)
"""


def select_documents(conn: Connection, candidates: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    from km.claims.extract import ELIGIBLE_DOC_STATUSES, INELIGIBLE_SOURCE_TYPES

    rows = conn.execute(sa.text(_DOCS_SQL), {"shas": sorted(candidates)}).mappings().all()
    docs: list[dict[str, Any]] = []
    for r in rows:
        m = candidates[r["sha256"]]
        lang = m.get("language") or r["language"]
        if lang not in LANGS:
            continue
        docs.append(
            {
                "doc_id": r["doc_id"],
                "sha256": r["sha256"],
                "canon_sha256": r["canon_sha256"],
                "source_type": r["source_type"],
                "status": r["status"],
                "language": lang,
                "db_language": r["language"],
                "manifest_language": m.get("language"),
                "filename": r["filename"],
                "ext": r["ext"],
                "page_count": r["page_count"],
                "bucket": m.get("bucket"),
                "provenance": m.get("provenance"),
                "manifest_source_type": m.get("source_type"),
                "scanned_pages": m.get("scanned_pages"),
                # load_extract_doc's document-level gate (status + source_type), exported, not applied
                "doc_extract_eligible": r["status"] in ELIGIBLE_DOC_STATUSES
                and r["source_type"] not in INELIGIBLE_SOURCE_TYPES,
            }
        )
    docs.sort(key=lambda d: (d["language"], d["sha256"]))
    return docs


# ----------------------------------------------------------------------------------------------- chunks

_CHUNKS_SQL = """
SELECT chunk_id::text AS chunk_id, doc_id::text AS doc_id, seq, kind, language, section_path, text,
       char_start, char_end, token_count, page, quoted, extract_eligible, retrievable, graphic_dropped,
       code_share
  FROM km.chunks WHERE doc_id = ANY(CAST(:ids AS uuid[])) ORDER BY doc_id, seq
"""


def chunk_record(r: dict[str, Any], doc_sha: str) -> dict[str, Any]:
    from km.claims.extract import ELIGIBLE_KINDS

    flags = {
        "kind_eligible": str(r["kind"]) in ELIGIBLE_KINDS,
        "quoted": bool(r["quoted"]),
        "extract_eligible": bool(r["extract_eligible"]),
        "retrievable": bool(r["retrievable"]),
    }
    return {
        "chunk_id": r["chunk_id"],
        "doc_id": r["doc_id"],
        "doc_sha256": doc_sha,
        "seq": int(r["seq"]),
        "kind": str(r["kind"]),
        "section": r["section_path"],
        "language": r["language"],
        "text": r["text"],
        "char_start": int(r["char_start"]),
        "char_end": int(r["char_end"]),
        "token_count": r["token_count"],
        "page": r["page"],
        **flags,
        "graphic_dropped": bool(r["graphic_dropped"]),
        "code_share": float(r["code_share"] or 0.0),
        # load_extract_doc's chunk predicate: kind = ANY(ELIGIBLE_KINDS) AND NOT quoted AND extract_eligible
        # AND retrievable (extract.py load_extract_doc). The document-level gate is on the doc row.
        "production_extract_eligible": flags["kind_eligible"]
        and not flags["quoted"]
        and flags["extract_eligible"]
        and flags["retrievable"],
    }


def iter_chunks(conn: Connection, docs: Sequence[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    sha_of = {d["doc_id"]: d["sha256"] for d in docs}
    ids = [d["doc_id"] for d in docs]
    for i in range(0, len(ids), _BATCH_DOCS):
        batch = ids[i : i + _BATCH_DOCS]
        for r in conn.execute(sa.text(_CHUNKS_SQL), {"ids": batch}).mappings():
            yield chunk_record(dict(r), sha_of[r["doc_id"]])


# ----------------------------------------------------------------------------------------------- known attrib


def known_attributes_for_doc(
    conn: Connection, eligible_chunks: Sequence[dict[str, Any]], ext: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``extract._load_known_attributes`` over the chunks ``load_extract_doc`` would hand it: km's own
    registry read and km's own selector, no copy of either (OI-1369). The loader itself is not called: when it
    falls back to the English filler it records that through ``get_engine()``, a WRITE to whatever
    ``KM_DATABASE_URL`` names. The meta's ``first_class_fallback`` says it instead."""
    from km.claims.attribute_candidates import load_candidates
    from km.claims.extract import select_known_attributes

    texts = [c["text"] for c in eligible_chunks]
    langs = [c["language"] for c in eligible_chunks]
    rows, read = load_candidates(conn, ext, texts, langs)
    selected, meta = select_known_attributes(rows, texts, langs, ext)
    return selected, {**meta, **read}


# ----------------------------------------------------------------------------------------------- pages

_PAGE_IDS_SQL = """
SELECT p.page_id::text AS page_id, c.doc_id::text AS doc_id, count(*) AS n
  FROM km.pages p
  JOIN km.page_revisions pr ON pr.page_id = p.page_id AND pr.rev = p.current_rev
  CROSS JOIN LATERAL unnest(pr.contributing_claim_ids) AS cid(claim_id)
  JOIN km.claims c ON c.claim_id = cid.claim_id
 WHERE p.current_rev >= 1 AND c.doc_id = ANY(CAST(:ids AS uuid[]))
 GROUP BY 1, 2
"""
_PAGE_META_SQL = """
SELECT p.page_id::text AS page_id, cardinality(pr.contributing_claim_ids) AS n_claims
  FROM km.pages p JOIN km.page_revisions pr ON pr.page_id = p.page_id AND pr.rev = p.current_rev
 WHERE p.page_id = ANY(CAST(:ids AS uuid[]))
"""


def page_citations(conn: Connection, docs: Sequence[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """page_id -> {candidate doc sha256 -> n contributing claims from it}."""
    sha_of = {d["doc_id"]: d["sha256"] for d in docs}
    ids = [d["doc_id"] for d in docs]
    out: dict[str, dict[str, int]] = defaultdict(dict)
    for i in range(0, len(ids), _BATCH_DOCS):
        for r in conn.execute(sa.text(_PAGE_IDS_SQL), {"ids": ids[i : i + _BATCH_DOCS]}).mappings():
            out[r["page_id"]][sha_of[r["doc_id"]]] = int(r["n"])
    return dict(out)


def iter_pages(conn: Connection, cites: dict[str, dict[str, int]]) -> Iterator[dict[str, Any]]:
    """PageRef fields exactly as production loads them (``synth_select._matched_pages``) + citation counts."""
    from uuid import UUID

    from km.retrieval.synth_select import _matched_pages

    ids = sorted(cites)
    for i in range(0, len(ids), _PAGE_BATCH):
        batch = ids[i : i + _PAGE_BATCH]
        totals = {
            r["page_id"]: int(r["n_claims"] or 0)
            for r in conn.execute(sa.text(_PAGE_META_SQL), {"ids": batch}).mappings()
        }
        for ref in _matched_pages(conn, tuple(UUID(x) for x in batch)):
            pid = str(ref.page_id)
            yield {
                "page_id": pid,
                "kind": ref.kind,
                "title": ref.title,
                "markdown": ref.markdown,
                "rev": ref.rev,
                "entity_id": str(ref.entity_id) if ref.entity_id else None,
                "topic_slug": ref.topic_slug,
                "cited_doc_sha256s": cites[pid],
                "n_contributing_claims": totals.get(pid, 0),
            }


# ----------------------------------------------------------------------------------------------- Han queue

_HAN_POP_SQL = """
SELECT ri.item_id::text AS item_id, ri.ref, ri.impact,
       el.canonical_name AS l_name, er.canonical_name AS r_name,
       el.claim_count + er.claim_count AS combined_claims
  FROM km.review_items ri
  JOIN km.entities el ON el.entity_id = (ri.ref->>'left_entity_id')::uuid
  JOIN km.entities er ON er.entity_id = (ri.ref->>'right_entity_id')::uuid
 WHERE ri.kind = 'entity_merge' AND ri.status = 'open' AND ri.decision IS NULL
   AND el.status <> 'merged' AND er.status <> 'merged'
"""

#: Producer decision paths whose candidate was put to an LLM (plan §4.5's "tier-2 LLM-decided" population).
LLM_PATHS: frozenset[str] = frozenset({"two_high_llm", "llm_new", "llm_accept_veto"})


@dataclass(frozen=True)
class HanCandidate:
    item_id: str
    ref: dict[str, Any]
    impact: float
    l_name: str
    r_name: str
    combined_claims: int
    source: str
    decision_path: str | None
    signal: bool

    @property
    def stratum(self) -> str:
        return f"{self.source}:{self.decision_path or '-'}"

    @property
    def llm_decided(self) -> bool:
        return (self.decision_path or "") in LLM_PATHS


def han_population(conn: Connection) -> list[HanCandidate]:
    """Open, undecided, both-sides-live entity_merge items whose production ``pair_script`` is Han."""
    from km.claims.adjudication.campaign import pair_script
    from km.claims.adjudication.signal_class import name_blanket_containment
    from km.common.lang import Script

    out: list[HanCandidate] = []
    for r in conn.execute(sa.text(_HAN_POP_SQL)).mappings():
        ref = r["ref"] if isinstance(r["ref"], dict) else json.loads(r["ref"])
        names = (r["l_name"] or "", r["r_name"] or "")
        if pair_script(ref, names=names) is not Script.HAN:
            continue
        out.append(
            HanCandidate(
                item_id=r["item_id"],
                ref=ref,
                impact=float(r["impact"] or 0.0),
                l_name=names[0],
                r_name=names[1],
                combined_claims=int(r["combined_claims"] or 0),
                source=str(ref.get("source") or ""),
                decision_path=ref.get("decision_path"),
                signal=name_blanket_containment(names[0], names[1]),
            )
        )
    return out


def _seed_order(item_id: str, seed: str) -> str:
    return hashlib.md5((item_id + seed).encode()).hexdigest()


def _largest_remainder(sizes: dict[str, int], quota: int, floor: int) -> dict[str, int]:
    """Allocate ``quota`` across strata proportionally to ``sizes`` (largest remainder), each stratum first
    getting ``min(size, floor)``; never more than a stratum holds."""
    alloc = {k: min(v, floor) for k, v in sizes.items()}
    left = quota - sum(alloc.values())
    if left <= 0:
        return alloc
    room = {k: sizes[k] - alloc[k] for k in sizes}
    while left > 0 and any(room.values()):
        total = sum(room.values())
        shares = {k: left * room[k] / total for k in room if room[k]}
        give = {k: min(room[k], int(s)) for k, s in shares.items()}
        if not any(give.values()):
            k = max(shares, key=lambda x: (shares[x] - int(shares[x]), x))
            give = {k: 1}
        for k, g in give.items():
            alloc[k] += g
            room[k] -= g
            left -= g
    return alloc


def stratified_han_draw(
    pop: Sequence[HanCandidate], *, cap: int = DEFAULT_HAN_CAP, seed: str = HAN_SEED, floor: int = 10
) -> tuple[list[HanCandidate], dict[str, Any]]:
    """The seeded over-draw: a third of the cap reserved for signal pairs, a third for LLM-decided nonsignal
    pairs, the rest for the other nonsignal pairs; within each group strata = producer stratum, allocated
    proportionally (largest remainder) with a per-stratum floor. Everything when the population fits.
    """
    groups: dict[str, list[HanCandidate]] = {"signal": [], "llm_nonsignal": [], "other_nonsignal": []}
    for c in pop:
        g = "signal" if c.signal else ("llm_nonsignal" if c.llm_decided else "other_nonsignal")
        groups[g].append(c)
    if len(pop) <= cap:
        chosen = list(pop)
        group_quota = {g: len(v) for g, v in groups.items()}
    else:
        third = cap // 3
        group_quota = {g: min(len(groups[g]), third) for g in ("signal", "llm_nonsignal")}
        group_quota["other_nonsignal"] = min(len(groups["other_nonsignal"]), cap - sum(group_quota.values()))
        spare = cap - sum(group_quota.values())
        for g in ("llm_nonsignal", "signal"):  # back-fill a short group's slack, LLM first
            add = min(spare, len(groups[g]) - group_quota[g])
            group_quota[g] += add
            spare -= add
        chosen = []
        for g, members in groups.items():
            by_stratum: dict[str, list[HanCandidate]] = defaultdict(list)
            for c in members:
                by_stratum[c.stratum].append(c)
            alloc = _largest_remainder({k: len(v) for k, v in by_stratum.items()}, group_quota[g], floor)
            for k, v in sorted(by_stratum.items()):
                v.sort(key=lambda c: _seed_order(c.item_id, seed))
                chosen.extend(v[: alloc[k]])
    chosen.sort(key=lambda c: _seed_order(c.item_id, seed))
    census = {
        "population": len(pop),
        "population_by_stratum_signal": dict(
            sorted(Counter(f"{c.stratum}|{'signal' if c.signal else 'nonsignal'}" for c in pop).items())
        ),
        "group_population": {g: len(v) for g, v in groups.items()},
        "group_quota": group_quota,
        "cap": cap,
        "seed": seed,
        "floor_per_stratum": floor,
    }
    return chosen, census


def han_manifest_row(conn: Connection, c: HanCandidate) -> dict[str, Any]:
    """A gold-draw manifest row whose snapshots are production ``pack_snapshot(build_pack(...))``."""
    from km.claims.adjudication.packs import build_pack, pack_snapshot
    from km.claims.adjudication.pair_key import pair_key_from_sides
    from km.claims.adjudication.signal_class import signal_class

    pack = build_pack(conn, {"item_id": c.item_id, "ref": c.ref})
    snap = pack_snapshot(pack)
    return {
        "item_id": c.item_id,
        "stratum": c.stratum,
        "decile": None,
        "score": c.ref.get("score"),
        "source": c.source,
        "decision_path": c.decision_path,
        "llm_decided": c.llm_decided,
        "impact": c.impact,
        "combined_claims": c.combined_claims,
        "language": c.ref.get("language"),
        "pair_script": "han",
        "signal_class": signal_class(c.l_name, c.r_name),
        "left_entity_id": str(c.ref["left_entity_id"]),
        "right_entity_id": str(c.ref["right_entity_id"]),
        "pair_key": pair_key_from_sides(snap["left"], snap["right"]),
        "left": snap["left"],
        "right": snap["right"],
        "trust": "unlabelled",
    }


# ----------------------------------------------------------------------------------------------- writer


class JsonlWriter:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.n = 0
        self._fh = path.open("w", encoding="utf-8")

    def write(self, rec: dict[str, Any]) -> None:
        self._fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True, default=str) + "\n")
        self.n += 1

    def close(self) -> None:
        self._fh.close()


def _ext_cfg() -> dict[str, Any]:
    from km.claims.extract import _ext_cfg as ext_cfg
    from km.common.config import load_config

    return ext_cfg(load_config())


def export_clone(
    engine: Engine,
    manifest_path: Path,
    out_dir: Path,
    *,
    han_cap: int = DEFAULT_HAN_CAP,
    refused: Iterable[str] = REFUSED_DATABASES,
) -> dict[str, Any]:
    """Run the whole export into ``out_dir`` (which must be under ``local-only/``). Returns counts only."""
    if "local-only" not in out_dir.resolve().parts:
        raise ValueError(f"{out_dir}: exports carry corpus text and must live under a local-only/ directory")
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    candidates = manifest_candidates(manifest)
    ext = _ext_cfg()
    counts: dict[str, Any] = {"manifest_candidates": len(candidates)}

    with ro_connection(engine, refused=refused) as (conn, db):
        docs = select_documents(conn, candidates)
        dw = JsonlWriter(out_dir / "docs.jsonl")
        for d in docs:
            dw.write(d)
        dw.close()

        cw = JsonlWriter(out_dir / "chunks.jsonl")
        kw = JsonlWriter(out_dir / "known_attributes.jsonl")
        per_lang: dict[str, Counter[str]] = defaultdict(Counter)
        lang_of = {d["doc_id"]: d["language"] for d in docs}
        doc_by_id = {d["doc_id"]: d for d in docs}
        cur_doc: str | None = None
        cur: list[dict[str, Any]] = []
        fallback_docs = 0

        def flush(doc_id: str, chunks: list[dict[str, Any]]) -> None:
            nonlocal fallback_docs
            d = doc_by_id[doc_id]
            elig = [c for c in chunks if c["production_extract_eligible"]]
            rec: dict[str, Any] = {"doc_id": doc_id, "doc_sha256": d["sha256"], "language": d["language"]}
            if not d["doc_extract_eligible"] or not elig:
                rec.update(
                    known_attributes=None, known_attributes_meta=None, reason="no extract (doc/chunk gate)"
                )
            else:
                sel, meta = known_attributes_for_doc(conn, elig, ext)
                fallback_docs += bool(meta.get("first_class_fallback"))
                rec.update(known_attributes=sel, known_attributes_meta=meta, reason=None)
            kw.write(rec)
            pl = per_lang[d["language"]]
            pl["docs_with_chunks"] += 1
            pl["eligible_chunks"] += len(elig)
            pl["docs_extractable"] += int(bool(d["doc_extract_eligible"] and elig))

        for ch in iter_chunks(conn, docs):
            if ch["doc_id"] != cur_doc:
                if cur_doc is not None:
                    flush(cur_doc, cur)
                cur_doc, cur = ch["doc_id"], []
            cur.append(ch)
            cw.write(ch)
            per_lang[lang_of[ch["doc_id"]]]["chunks"] += 1
        if cur_doc is not None:
            flush(cur_doc, cur)
        cw.close()
        kw.close()
        for d in docs:
            per_lang[d["language"]]["docs"] += 1

        cites = page_citations(conn, docs)
        pw = JsonlWriter(out_dir / "pages.jsonl")
        page_langs: dict[str, Counter[str]] = defaultdict(Counter)
        lang_of_sha = {d["sha256"]: d["language"] for d in docs}
        for p in iter_pages(conn, cites):
            pw.write(p)
            for lang in {lang_of_sha[s] for s in p["cited_doc_sha256s"]}:
                page_langs[lang][p["kind"]] += 1
        pw.close()

        pop = han_population(conn)
        chosen, census = stratified_han_draw(pop, cap=han_cap)
        hw = JsonlWriter(out_dir / "han_queue.jsonl")
        hw.write({"_header": True, "producer": "kmeval export_clone", "database": db, **census})
        drawn: Counter[str] = Counter()
        for c in chosen:
            row = han_manifest_row(conn, c)
            hw.write(row)
            drawn[f"{row['stratum']}|{row['signal_class']}"] += 1
        hw.close()

    counts.update(
        database=db,
        docs=len(docs),
        per_language={k: dict(v) for k, v in sorted(per_lang.items())},
        pages=pw.n,
        pages_by_language_kind={k: dict(v) for k, v in sorted(page_langs.items())},
        pages_cited_but_unpublished_or_dropped=len(cites) - pw.n,
        known_attributes_first_class_fallback_docs=fallback_docs,
        han_census=census,
        han_drawn=hw.n - 1,
        han_drawn_by_stratum_signal=dict(sorted(drawn.items())),
    )
    meta = {
        "producer": "modeleval/packbuilder/export_clone.py",
        "exported_at": datetime.now(UTC).isoformat(),
        "database": db,
        "manifest_path": str(manifest_path),
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "candidate_predicate": CANDIDATE_PREDICATE,
        "extraction_cfg_sha256": hashlib.sha256(
            json.dumps(ext, sort_keys=True, default=str).encode()
        ).hexdigest(),
        "counts": counts,
    }
    (out_dir / "export_meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--database", default=DEFAULT_CLONE_DB)
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--han-cap", type=int, default=DEFAULT_HAN_CAP)
    args = ap.parse_args(argv)
    engine = ro_engine(dsn_for(args.database))
    counts = export_clone(engine, args.manifest, args.out, han_cap=args.han_cap)
    print(json.dumps(counts, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
