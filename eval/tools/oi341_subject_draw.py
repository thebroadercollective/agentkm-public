"""OI-341 §1.3 — the SEEDED subject draw (and ``--census``) for the retrieval/task pack.

Modelled directly on ``eval/tools/fable_silver_strata_sample.py``: bounded ``READ ONLY``
transactions, ``SET LOCAL statement_timeout``, conservative ``work_mem``, every read keyed on
``doc_id``/``chunk_id``, **no vector column is ever selected** (OI-201), and determinism by
sorting documents by ``sha256`` and chunks by ``(seq, chunk_id)`` BEFORE any seeded shuffle — so
DB row order never reaches the sample.

Two predicates, and conflating them breaks the visual pair (plan §1.3, review r1 M3):

* the **POOL** predicate is the retrieval stack's own (``hybrid._ELIGIBLE`` + ``NOT
  graphic_dropped``) and lives in ``oi341_pool_build.py``;
* the **SUBJECT-DRAW** predicate here may be stricter, because a seed has to be a good question
  subject:

  - text/table seeds: ``retrievable AND extract_eligible AND NOT graphic_dropped AND kind IN
    ('text','table') AND length(text) BETWEEN 400 AND 4000``;
  - visual seeds: ``retrievable AND NOT graphic_dropped AND kind = 'visual' AND embedding_v IS
    NOT NULL`` — ``extract_eligible`` is deliberately ABSENT: a caption chunk the extractor may
    not read is still a perfectly good RETRIEVAL subject, and the D-IMPL-269 searchable-only
    seam is exactly what the visual pair should reach.

⚠ the column is ``kind`` (``migrations/0001``), values ``text | table | visual``. There is no
``chunk_kind`` column anywhere in the tree.

**Refusals are data.** A seed is refused — with a reason, counted in the draw manifest — when:

``no_manifest_row``
    the chunk's document has no ``files[]`` entry (the two ``eml_attachment_children``, 671
    ingested = 669 manifest files + 2). The sha frame cannot name it, the adapter emits
    ``unmapped:<doc_id>`` and the judgment could not exist (plan §2.1.1).
``language_mismatch``
    ``chunks.language`` — the PINNED authority for the second half of ``pair`` (r1 m9) — is not
    in ``{en, ru}`` or disagrees with ``documents.language``. Without this a ``mixed``/``und``
    document's EN chunk would produce a mislabelled ``ru-*`` query.

The CENSUS (``--census``) is the authority for the corpus's cell shape, not any hand-typed table
in the plan: it reads the DB's DETECTED language (``km.documents.language``) and takes
``source_type`` from the manifest (the ``source_type`` authority, OI-66 / D-IMPL-89).

Usage::

    PYTHONPATH=$PWD/src python eval/tools/oi341_subject_draw.py --census \\
        --manifest eval/real/corpus/manifest.json --out-dir eval/silver/retrieval-oi341/draw
    PYTHONPATH=$PWD/src python eval/tools/oi341_subject_draw.py --seed 81 \\
        --manifest eval/real/corpus/manifest.json --out-dir eval/silver/retrieval-oi341/draw

**Top-up flags (W8-1 lane F, session 83).** ``--target <pair>=<n>`` overrides ``PAIR_TARGETS``
for the named pair, RESTRICTS the run to the named pairs and SKIPS the task-subject draw entirely
(no ``task-seeds.jsonl``, no ``task_*`` manifest keys); ``--qid-start <n>`` mints
``ret-{qid_start + i - 1:04d}`` without changing WHICH seeds are drawn; ``--exclude-docs
<seeds.jsonl>`` removes every document the named (already shipped) draw used — keyed on
**sha256**, never on the instance-minted ``doc_id``, and refusing (exit 3) if any exclusion key
matches no document — counting them as ``excluded_shipped_doc``. Without these three flags the tool behaves as before: the seeds are
unaffected and the manifest's key set AND order are unchanged (pinned by a golden key-list test). ⚠ a targeted run's per-pair ``meets_floor`` is the POOL's Design-§9 floor, not the
draw's target — a top-up of 8 prints ``false`` and that is expected (``meets_floor_note``)::

    PYTHONPATH=$PWD/src python eval/tools/oi341_subject_draw.py --seed 84 --target ru-en=8 \\
        --qid-start 123 --exclude-docs eval/silver/retrieval-oi341/draw/subject-seeds.jsonl \\
        --out-dir eval/silver/retrieval-oi341/topup-ru-en/draw

Exit codes: 0 ok · 2 assertion failure (a marker chunk in the draw, or a bad flag) ·
3 DB/manifest/exclusion file unavailable.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import bindparam, create_engine, text

#: Target pairs and their plan §1.3 counts (report-only cell targets are computed separately).
#:
#: ⚠ **Corrected from the plan, loudly** (session 81 lane J). Plan §1.3 asks for
#: ``30 / 30 / 30 / 18 / 12`` and states they are "all above the floors" — but the Design-§9
#: floor for ``ru-en`` is **20** (``runner._RETRIEVAL_PAIR_FLOORS``), which is BLOCKING for
#: real-curated gold: an 18-query ``ru-en`` stratum would fail ``check_volume_floors`` before
#: any adapter ran. ``ru-en`` is therefore drawn at **20**, not 18. The draw is prefix-stable
#: under its seed (tested), so the first 18 seeds are byte-identical to what the plan's number
#: would have produced — the correction ADDS two, it does not re-draw. Recorded in the lane
#: report as a plan defect for the controller to fold into the plan/PREREG.
PAIR_TARGETS = {"en-en": 30, "ru-ru": 30, "en-ru": 30, "ru-en": 20, "visual": 12}

#: Design-§9 volume floors for the SCORED strata (``runner.py`` enforces these at run time).
PAIR_FLOORS = {"en-en": 20, "en-ru": 20, "ru-en": 20, "ru-ru": 20, "visual": 8}

#: Every NON-visual pair the gold loader accepts (``km.evalx.goldset.RetrievalQuery.pair``) —
#: OI-502 / PREREG-oi341x (session 111 lane PK) widened it by the zh pairs' draw entries and
#: en-es / es-en / es-es / en-de. The two maps below are DERIVED from it (``q-d``), never
#: re-spelled, and pinned equal to the loader's Literal by test. ``PAIR_TARGETS`` (the OI-341
#: default run) is deliberately NOT widened: the oi341x strata live in ``oi341x_draw.py``.
DRAWABLE_PAIRS = (
    "en-en",
    "en-ru",
    "ru-en",
    "ru-ru",
    "zh-zh",
    "en-zh",
    "zh-en",
    "en-es",
    "es-en",
    "es-es",
    "en-de",
)
#: Query language of each pair (the pair is query-language × answering-document language).
PAIR_QUERY_LANGUAGE = {p: p.split("-")[0] for p in DRAWABLE_PAIRS}
#: Answering-document language of each pair.
PAIR_DOC_LANGUAGE = {p: p.split("-")[1] for p in DRAWABLE_PAIRS}
#: The OI-341 default draw's seed languages (``refusal_for``'s default — unchanged).
DEFAULT_SEED_LANGUAGES = ("en", "ru")

#: Seed chunk length window (plan §1.3) — short enough to anchor a question in, long enough to
#: carry an answer.
MIN_SEED_CHARS = 400
MAX_SEED_CHARS = 4000

#: Queries per document, so no document dominates a pair.
DEFAULT_DOC_CAP = 2

TRUST_LABEL = "Fable-silver (machine, real-corpus, retrieval/task subjects — OI-341 §1.3)"


# ---------------------------------------------------------------------------
# determinism helpers
# ---------------------------------------------------------------------------


def _rng(seed: int, *parts: str) -> random.Random:
    return random.Random("|".join([str(seed), *parts]))


def load_manifest(path: Path) -> dict[str, dict[str, Any]]:
    """sha256 → manifest entry. RAISES rather than degrading to ``{}``.

    The promoted manifest holds its entries under ``files``; a pre-flight that cannot read the
    manifest it was asked about has established nothing (the ``km.evalx.membership`` rule).
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = data.get("files") or data.get("documents") or data.get("entries") or []
    index = {e["sha256"]: e for e in entries if isinstance(e, dict) and e.get("sha256")}
    if not index:
        raise ValueError(f"corpus manifest carries no sha256-keyed entries: {path}")
    return index


# ---------------------------------------------------------------------------
# database (OI-201 posture)
# ---------------------------------------------------------------------------


def _engine(dsn: str):
    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(url, pool_pre_ping=True, future=True)


def _read(engine, sql: str, params: dict[str, Any], expanding: tuple[str, ...] = ()):
    stmt = text(sql)
    for name in expanding:
        stmt = stmt.bindparams(bindparam(name, expanding=True))
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        conn.execute(text("SET LOCAL work_mem = '32MB'"))
        rows = conn.execute(stmt, params).mappings().all()
        conn.rollback()
    return [dict(r) for r in rows]


def fetch_documents(engine) -> list[dict[str, Any]]:
    """Every active/degraded document with its DETECTED language, ordered by sha256."""
    return _read(
        engine,
        "SELECT doc_id, sha256, filename, language, status FROM km.documents"
        " WHERE status IN ('active','degraded') ORDER BY sha256",
        {},
    )


def fetch_seed_chunks(
    engine, doc_ids: list[str], *, visual: bool, batch: int = 25
) -> dict[str, list[dict[str, Any]]]:
    """Eligible SEED chunks per document, ordered by ``(seq, chunk_id)``.

    ``embedding_v IS NOT NULL`` is evaluated in SQL; the vector itself is never selected.
    """
    if visual:
        where = (
            "retrievable AND NOT graphic_dropped AND kind = 'visual' AND embedding_v IS NOT NULL"
        )
    else:
        where = (
            "retrievable AND extract_eligible AND NOT graphic_dropped"
            " AND kind IN ('text','table')"
            f" AND length(text) BETWEEN {MIN_SEED_CHARS} AND {MAX_SEED_CHARS}"
        )
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for i in range(0, len(doc_ids), batch):
        window = doc_ids[i : i + batch]
        rows = _read(
            engine,
            "SELECT chunk_id, doc_id, seq, kind, language, section_path, char_start, char_end,"
            "       text FROM km.chunks"
            f" WHERE doc_id IN :doc_ids AND {where}"
            " ORDER BY doc_id, seq, chunk_id",
            {"doc_ids": window},
            expanding=("doc_ids",),
        )
        for r in rows:
            out[str(r["doc_id"])].append(r)
    return out


def assert_no_markers(engine, chunk_ids: list[str]) -> int:
    """The §G.6.1 pattern: re-assert on the DRAWN ids in a second read."""
    if not chunk_ids:
        return 0
    rows = _read(
        engine,
        "SELECT count(*) AS n FROM km.chunks WHERE chunk_id IN :ids AND graphic_dropped",
        {"ids": chunk_ids},
        expanding=("ids",),
    )
    return int(rows[0]["n"]) if rows else 0


# ---------------------------------------------------------------------------
# the draw (pure — the DB reads above are its only input)
# ---------------------------------------------------------------------------


def refusal_for(
    doc: dict[str, Any],
    chunk: dict[str, Any],
    manifest: dict[str, dict[str, Any]],
    *,
    visual: bool,
    languages: tuple[str, ...] = DEFAULT_SEED_LANGUAGES,
) -> str | None:
    """``None`` when the seed is usable, else the pre-registered refusal reason.

    ``languages`` (OI-502): the seed languages a draw admits — ``{en, ru}`` for the OI-341
    default and task draws (unchanged), the oi341x draw passes its own set.
    """
    if doc["sha256"] not in manifest:
        return "no_manifest_row"
    if visual:
        return None
    chunk_lang = chunk.get("language")
    if chunk_lang not in languages or chunk_lang != doc.get("language"):
        return "language_mismatch"
    return None


def draw_pair(
    pair: str,
    docs: list[dict[str, Any]],
    chunks_by_doc: dict[str, list[dict[str, Any]]],
    manifest: dict[str, dict[str, Any]],
    *,
    seed: int,
    want: int,
    doc_cap: int = DEFAULT_DOC_CAP,
    exclude_doc_ids: frozenset[str] = frozenset(),
    languages: tuple[str, ...] = DEFAULT_SEED_LANGUAGES,
    family_of: dict[str, str] | None = None,
    family_cap: int | None = None,
    rng_tag: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Draw ``want`` seeds for one ``pair``; returns ``(seeds, refusal counts)``.

    OI-502 (oi341x) parameters, all defaulting to the OI-341 behaviour byte for byte:
    ``languages`` is passed to :func:`refusal_for`; ``family_of`` (document sha256 -> parallel
    FAMILY key, by acquisition identity) with ``family_cap`` caps the seeds per family — a
    family's source and scan twin are one family, so the cap counts across them — and stamps
    ``family`` on each seed; ``rng_tag`` (default ``pair``) names the RNG stream, so a sub-draw
    over a disjoint document subset gets its own stream.

    Documents are visited in a seeded order; each visit takes that document's next eligible
    chunk (its own seeded order) until ``doc_cap`` or ``want``. A refused chunk does not consume
    the document's cap — the draw simply advances, exactly as plan §1.3 step 4 says.

    ``exclude_doc_ids`` (W8-1 lane F) removes documents an EARLIER draw already shipped, so a
    top-up draw cannot re-subject a document the pack already carries. An excluded document that
    would otherwise have been eligible is counted as ``excluded_shipped_doc`` — a refusal reason
    of the DRAW, not of the seed.
    """
    visual = pair == "visual"
    doc_language = PAIR_DOC_LANGUAGE.get(pair)
    eligible_docs = [
        d
        for d in docs
        if (visual or d.get("language") == doc_language) and chunks_by_doc.get(str(d["doc_id"]))
    ]
    excluded = [d for d in eligible_docs if str(d["doc_id"]) in exclude_doc_ids]
    eligible_docs = [d for d in eligible_docs if str(d["doc_id"]) not in exclude_doc_ids]
    ordered = sorted(eligible_docs, key=lambda d: d["sha256"])
    # ⚠ every RNG key here is content-addressed (sha256), never a DB-minted doc_id (review m6):
    # keying on doc_id would make the draw reproducible only against THIS database instance,
    # while the manifest claims it is reproducible from the seed.
    tag = rng_tag or pair
    _rng(seed, tag, "docs").shuffle(ordered)
    refusals: dict[str, int] = defaultdict(int)
    if excluded:
        refusals["excluded_shipped_doc"] = len(excluded)
    seeds: list[dict[str, Any]] = []
    cursors: dict[str, int] = defaultdict(int)
    taken: dict[str, int] = defaultdict(int)
    family_taken: dict[str, int] = defaultdict(int)
    shuffled: dict[str, list[dict[str, Any]]] = {}
    for d in ordered:
        did = str(d["doc_id"])
        candidates = sorted(chunks_by_doc[did], key=lambda c: (c["seq"], str(c["chunk_id"])))
        _rng(seed, tag, d["sha256"]).shuffle(candidates)
        shuffled[did] = candidates

    def _family(d: dict[str, Any]) -> str | None:
        return (family_of or {}).get(str(d["sha256"]))

    progressed = True
    while len(seeds) < want and progressed:
        progressed = False
        for d in ordered:
            if len(seeds) >= want:
                break
            did = str(d["doc_id"])
            if taken[did] >= doc_cap:
                continue
            fam = _family(d)
            if fam is not None and family_cap is not None and family_taken[fam] >= family_cap:
                continue
            while cursors[did] < len(shuffled[did]):
                chunk = shuffled[did][cursors[did]]
                cursors[did] += 1
                progressed = True
                reason = refusal_for(d, chunk, manifest, visual=visual, languages=languages)
                if reason is not None:
                    refusals[reason] += 1
                    if reason == "no_manifest_row":
                        break  # the whole document is out of the pack's reach
                    continue
                record = seed_record(pair, d, chunk, manifest)
                if family_of is not None:
                    record["family"] = fam
                seeds.append(record)
                taken[did] += 1
                if fam is not None:
                    family_taken[fam] += 1
                break
    return seeds, dict(refusals)


def seed_record(
    pair: str,
    doc: dict[str, Any],
    chunk: dict[str, Any],
    manifest: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    entry = manifest[doc["sha256"]]
    return {
        "pair": pair,
        "query_language": PAIR_QUERY_LANGUAGE.get(pair, "en"),
        "doc_language": chunk.get("language"),
        "chunk_id": str(chunk["chunk_id"]),
        "doc_id": str(doc["doc_id"]),
        "sha256": doc["sha256"],
        # PINNED (plan §2.1.1): the gold `doc` string is the manifest `path`, never a sha,
        # never a filename — this is the key the live adapter emits for a real-corpus chunk.
        "doc": entry["path"],
        "source_type": entry.get("source_type"),
        "manifest_language": entry.get("language"),
        "cell": {"source_type": entry.get("source_type"), "language": doc.get("language")},
        "kind": chunk.get("kind"),
        "seq": chunk.get("seq"),
        "section_path": chunk.get("section_path"),
        "char_start": chunk.get("char_start"),
        "char_end": chunk.get("char_end"),
        "text": chunk.get("text"),
    }


# ---------------------------------------------------------------------------
# task subjects (plan §1.2-1.3) — point / synthesis / scaffolding / contradiction
# ---------------------------------------------------------------------------

#: Plan §1.3 task targets and the Design-§9 BLOCKING floors (``runner._TASK_KIND_FLOORS``).
TASK_TARGETS = {"point": 16, "synthesis": 12, "scaffolding": 8, "contradiction": 8}
TASK_FLOORS = {"contradiction": 8, "scaffolding": 6}
#: total >= 25 (runner.py) — the pack is refused below it.
TASK_TOTAL_FLOOR = 25

#: ``section_path`` is a " > " -joined breadcrumb on this corpus (measured); "3 deep" is two
#: separators. There is no numeric section numbering to count.
SCAFFOLDING_MIN_SEPARATORS = 2


def fetch_synthesis_subjects(engine, limit: int = 4000) -> list[dict[str, Any]]:
    """Entities with >= 5 claims spanning >= 2 documents, with one representative chunk.

    Bounded: the aggregate is capped by ``LIMIT`` and ordered by a stable key
    (``entity_id``) so the DB's row order never reaches the seeded shuffle.
    """
    return _read(
        engine,
        "WITH e AS ("
        "  SELECT entity_id, count(*) AS n_claims, count(DISTINCT doc_id) AS n_docs,"
        "         min(chunk_id::text) AS chunk_id, min(doc_id::text) AS doc_id"
        "    FROM km.claims WHERE entity_id IS NOT NULL"
        "   GROUP BY entity_id"
        "  HAVING count(*) >= 5 AND count(DISTINCT doc_id) >= 2"
        ")"
        " SELECT e.entity_id, e.n_claims, e.n_docs, e.chunk_id, e.doc_id, en.canonical_name"
        "   FROM e JOIN km.entities en USING (entity_id)"
        "  ORDER BY e.entity_id LIMIT :lim",
        {"lim": limit},
    )


def fetch_contradiction_subjects(engine, limit: int = 2000) -> list[dict[str, Any]]:
    """Open, non-``dismissed_spurious`` tensions.

    ⚠ ``required_tensions`` stays EMPTY in the pack regardless (plan §1.3): a tension is
    answer-visible only at ``visibility = 'user'``, a human act. These rows only tell an authoring
    lane WHERE a real disagreement sits, so the question can be scored on ``expected_facts``.
    """
    return _read(
        engine,
        "SELECT tension_id, ttype, visibility, entity_ids, pole_claims, impact"
        "  FROM km.tensions WHERE status = 'open' AND NOT dismissed_spurious"
        " ORDER BY tension_id LIMIT :lim",
        {"lim": limit},
    )


def fetch_scaffolding_subjects(engine, limit: int = 4000) -> list[dict[str, Any]]:
    """Chunks whose ``section_path`` is at least three levels deep."""
    return _read(
        engine,
        "SELECT c.chunk_id, c.doc_id, c.seq, c.kind, c.language, c.section_path,"
        "       c.char_start, c.char_end, c.text"
        "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
        " WHERE c.retrievable AND c.extract_eligible AND NOT c.graphic_dropped"
        "   AND c.kind IN ('text','table') AND d.status IN ('active','degraded')"
        f"  AND length(c.text) BETWEEN {MIN_SEED_CHARS} AND {MAX_SEED_CHARS}"
        "   AND c.section_path IS NOT NULL"
        "   AND (length(c.section_path) - length(replace(c.section_path, '>', ''))) >= :sep"
        " ORDER BY c.chunk_id LIMIT :lim",
        {"sep": SCAFFOLDING_MIN_SEPARATORS, "lim": limit},
    )


def fetch_claim_chunks(engine, claim_ids: list[str]) -> dict[str, dict[str, Any]]:
    """``claim_id -> {chunk_id, doc_id}`` (bounded, pkey-keyed)."""
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(claim_ids), 100):
        rows = _read(
            engine,
            "SELECT claim_id, chunk_id, doc_id FROM km.claims WHERE claim_id IN :ids",
            {"ids": claim_ids[i : i + 100]},
            expanding=("ids",),
        )
        for r in rows:
            out[str(r["claim_id"])] = r
    return out


def substrate_fingerprint(engine) -> dict[str, Any]:
    """What the draw/pool was taken against — plan §11.3's freeze-time assertion.

    A quarantine act between the freeze and the run silently changes the denominator, so both
    ends record this and a diff voids the reading.
    """
    rows = _read(
        engine,
        "SELECT (SELECT max(id) FROM km.audit_log) AS max_audit_id,"
        "       (SELECT count(*) FROM km.documents) AS documents,"
        "       (SELECT count(*) FROM km.documents WHERE status IN ('active','degraded'))"
        "           AS documents_eligible,"
        "       (SELECT count(*) FROM km.doc_regions) AS doc_regions,"
        "       (SELECT count(*) FROM km.chunks c JOIN km.documents d USING (doc_id)"
        "         WHERE c.retrievable AND d.status IN ('active','degraded')"
        "           AND NOT c.graphic_dropped) AS eligible_chunks",
        {},
    )
    return dict(rows[0]) if rows else {}


def claims_chunks(engine, chunk_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Chunk rows for a set of claim-derived chunk ids (bounded, pkey-keyed)."""
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(chunk_ids), 100):
        rows = _read(
            engine,
            "SELECT chunk_id, doc_id, seq, kind, language, section_path, char_start, char_end,"
            "       text FROM km.chunks WHERE chunk_id IN :ids",
            {"ids": chunk_ids[i : i + 100]},
            expanding=("ids",),
        )
        for r in rows:
            out[str(r["chunk_id"])] = r
    return out


def draw_task_kind(
    kind: str,
    candidates: list[dict[str, Any]],
    docs_by_id: dict[str, dict[str, Any]],
    manifest: dict[str, dict[str, Any]],
    *,
    seed: int,
    want: int,
    doc_cap: int = DEFAULT_DOC_CAP,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Seeded draw over already-filtered task candidates; same refusal vocabulary as §1.3."""
    ordered = sorted(candidates, key=lambda c: str(c["chunk_id"]))
    _rng(seed, "task", kind).shuffle(ordered)
    refusals: dict[str, int] = defaultdict(int)
    taken: dict[str, int] = defaultdict(int)
    seeds: list[dict[str, Any]] = []
    for chunk in ordered:
        if len(seeds) >= want:
            break
        did = str(chunk["doc_id"])
        doc = docs_by_id.get(did)
        if doc is None:
            refusals["document_not_eligible"] += 1
            continue
        if taken[did] >= doc_cap:
            continue
        reason = refusal_for(doc, chunk, manifest, visual=False)
        if reason is not None:
            refusals[reason] += 1
            continue
        record = seed_record("task", doc, chunk, manifest)
        record["task_kind"] = kind
        record.pop("pair", None)
        record["query_language"] = chunk.get("language")
        for extra in ("entity_id", "canonical_name", "n_claims", "n_docs", "tension_id", "ttype"):
            if extra in chunk:
                value = chunk[extra]
                # DB-native types (UUID, enums) never reach the JSONL: the artefact must be
                # readable by a lane with no database.
                record[extra] = value if isinstance(value, int | float | str) else str(value)
        seeds.append(record)
        taken[did] += 1
    return seeds, dict(refusals)


def census(
    docs: list[dict[str, Any]],
    manifest: dict[str, dict[str, Any]],
    seed_supply: dict[str, int],
) -> list[dict[str, Any]]:
    """The AUTHORITY for the corpus's ``source_type × language`` cell shape.

    ``source_type`` from the manifest (OI-66), ``language`` from the DB's DETECTED
    ``km.documents.language``. Documents with no manifest row are counted under
    ``source_type: null`` so the 671 = 669 + 2 gap is visible rather than silently absorbed.
    """
    cells: dict[tuple[str | None, str | None], dict[str, Any]] = {}
    for d in docs:
        entry = manifest.get(d["sha256"])
        key = (entry.get("source_type") if entry else None, d.get("language"))
        cell = cells.setdefault(
            key,
            {
                "source_type": key[0],
                "language": key[1],
                "documents": 0,
                "documents_without_manifest_row": 0,
                "seed_chunk_supply": 0,
            },
        )
        cell["documents"] += 1
        if entry is None:
            cell["documents_without_manifest_row"] += 1
        cell["seed_chunk_supply"] += seed_supply.get(str(d["doc_id"]), 0)
    return sorted(
        cells.values(),
        key=lambda c: (-c["documents"], str(c["source_type"]), str(c["language"])),
    )


# ---------------------------------------------------------------------------
# W8-1 lane F — top-up flags (session 83)
# ---------------------------------------------------------------------------


def parse_targets(values: list[str] | None) -> dict[str, int]:
    """``["ru-en=8"] -> {"ru-en": 8}``. RAISES ``ValueError`` on anything else.

    A ``--target`` OVERRIDES ``PAIR_TARGETS`` for the named pair and RESTRICTS the run to the
    named pairs — a top-up draw of one pair must not re-draw the other four.
    """
    out: dict[str, int] = {}
    for value in values or []:
        pair, sep, count = value.partition("=")
        if not sep or pair not in PAIR_TARGETS or not count.isdigit() or int(count) < 1:
            raise ValueError(f"--target expects <pair>=<n>, n >= 1, pair in {sorted(PAIR_TARGETS)}")
        if pair in out:
            raise ValueError(f"--target {pair} given twice")
        out[pair] = int(count)
    return out


def load_exclude_keys(path: Path) -> tuple[frozenset[str], frozenset[str]]:
    """``(sha256s, doc_id fallbacks)`` of an already-shipped seeds JSONL.

    ⚠ the key is the document's **sha256**, never its ``doc_id`` (review F1, and the same
    review-m6 reason the draw's own RNG is content-addressed): a ``doc_id`` is minted by THIS
    database instance, so after a reset every shipped id is dead, the exclusion set would be empty
    and the top-up would silently re-subject the documents the shipped pack already carries — the
    exact failure this flag exists to prevent. A row with no ``sha256`` falls back to its
    ``doc_id``; both sets are then resolved against the fetched documents and an UNMATCHED key is
    a hard stop (exit 3), never a silent no-op.

    RAISES rather than degrading to empty sets, the ``load_manifest`` discipline.
    """
    shas: set[str] = set()
    doc_ids: set[str] = set()
    for line in Path(path).read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        row = json.loads(line)
        sha = row.get("sha256")
        if sha:
            shas.add(str(sha))
        elif row.get("doc_id"):
            doc_ids.add(str(row["doc_id"]))
    if not shas and not doc_ids:
        raise ValueError(f"--exclude-docs file carries no sha256 and no doc_id: {path}")
    return frozenset(shas), frozenset(doc_ids)


def resolve_exclude_doc_ids(
    docs: list[dict[str, Any]], shas: frozenset[str], doc_ids: frozenset[str]
) -> tuple[frozenset[str], dict[str, Any]]:
    """Resolve exclusion keys against the FETCHED documents; return ``(doc_ids, counts)``.

    ``unmatched`` is the number of exclusion keys that named no document of this corpus. The
    caller refuses on a non-zero count: an exclusion file written against another substrate
    excludes the wrong set, and a draw that proceeded would be silently wrong.
    """
    by_sha: dict[str, list[str]] = defaultdict(list)
    known_doc_ids: set[str] = set()
    for d in docs:
        by_sha[str(d["sha256"])].append(str(d["doc_id"]))
        known_doc_ids.add(str(d["doc_id"]))
    matched_shas = sorted(s for s in shas if s in by_sha)
    matched_ids = sorted(i for i in doc_ids if i in known_doc_ids)
    resolved = {i for s in matched_shas for i in by_sha[s]} | set(matched_ids)
    counts = {
        "sha256_keys": len(shas),
        "doc_id_fallback_keys": len(doc_ids),
        "matched": len(matched_shas) + len(matched_ids),
        "unmatched": (len(shas) - len(matched_shas)) + (len(doc_ids) - len(matched_ids)),
        "documents_excluded": len(resolved),
    }
    return frozenset(resolved), counts


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--seed", type=int, default=81)
    ap.add_argument("--doc-cap", type=int, default=DEFAULT_DOC_CAP)
    ap.add_argument("--manifest", type=Path, default=Path("eval/real/corpus/manifest.json"))
    ap.add_argument("--out-dir", type=Path, default=Path("eval/silver/retrieval-oi341/draw"))
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    ap.add_argument("--census", action="store_true", help="write the cell census and stop")
    ap.add_argument(
        "--pair",
        action="append",
        choices=sorted(PAIR_TARGETS),
        help="restrict the draw to these pairs (default: all five)",
    )
    ap.add_argument(
        "--target",
        action="append",
        metavar="PAIR=N",
        help=(
            "override the pair's PAIR_TARGETS count AND restrict the run to the named pairs; "
            "SKIPS the task-subject draw entirely (no task-seeds.jsonl, no task_* manifest keys)"
        ),
    )
    ap.add_argument(
        "--qid-start",
        type=int,
        default=1,
        help="mint ret-{qid_start + i - 1:04d} (default 1); the draw itself is unaffected",
    )
    ap.add_argument(
        "--exclude-docs",
        type=Path,
        default=None,
        metavar="SEEDS.JSONL",
        help=(
            "exclude every document whose sha256 appears in this shipped seeds file "
            "(doc_id only as a fallback); an unmatched key refuses the draw"
        ),
    )
    args = ap.parse_args(argv)
    try:
        targets = parse_targets(args.target)
    except ValueError as exc:
        ap.error(str(exc))
    if targets and args.pair:
        ap.error("--target already restricts the run; do not also pass --pair")
    if args.qid_start < 1:
        ap.error("--qid-start must be >= 1")
    exclude_doc_ids: frozenset[str] = frozenset()
    if not args.dsn:
        print("no DSN (set KM_DATABASE_URL or pass --dsn)", file=sys.stderr)
        return 3
    try:
        manifest = load_manifest(args.manifest)
    except (OSError, ValueError) as exc:
        print(f"manifest unavailable: {exc}", file=sys.stderr)
        return 3
    exclude_shas: frozenset[str] = frozenset()
    exclude_fallback_ids: frozenset[str] = frozenset()
    if args.exclude_docs is not None:
        try:
            exclude_shas, exclude_fallback_ids = load_exclude_keys(args.exclude_docs)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"--exclude-docs unavailable: {exc}", file=sys.stderr)
            return 3

    engine = _engine(args.dsn)
    fingerprint = substrate_fingerprint(engine)
    docs = fetch_documents(engine)
    exclude_counts: dict[str, Any] = {}
    if args.exclude_docs is not None:
        exclude_doc_ids, exclude_counts = resolve_exclude_doc_ids(
            docs, exclude_shas, exclude_fallback_ids
        )
        if exclude_counts["unmatched"]:
            print(
                f"--exclude-docs: {exclude_counts['unmatched']} of "
                f"{exclude_counts['sha256_keys'] + exclude_counts['doc_id_fallback_keys']} "
                f"exclusion keys matched no document of this corpus — refusing rather than "
                f"drawing against a different substrate",
                file=sys.stderr,
            )
            return 3
    doc_ids = [str(d["doc_id"]) for d in docs]
    text_chunks = fetch_seed_chunks(engine, doc_ids, visual=False)
    visual_chunks = fetch_seed_chunks(engine, doc_ids, visual=True)

    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    supply = {k: len(v) for k, v in text_chunks.items()}
    cells = census(docs, manifest, supply)
    census_payload = {
        "tool": "eval/tools/oi341_subject_draw.py --census",
        "generated_utc": datetime.now(UTC).isoformat(),
        "manifest": str(args.manifest),
        "documents_active_or_degraded": len(docs),
        "documents_without_manifest_row": sum(
            c["documents_without_manifest_row"] for c in census(docs, manifest, supply)
        ),
        "text_seed_supply": sum(supply.values()),
        "visual_seed_supply": sum(len(v) for v in visual_chunks.values()),
        "language_source": "km.documents.language (DETECTED); source_type from the manifest",
        "substrate_fingerprint": fingerprint,
        "cells": cells,
    }
    (out / "cell-census.json").write_text(
        json.dumps(census_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"census: {len(docs)} documents, {len(cells)} cells, "
        f"{census_payload['text_seed_supply']} text/table seed chunks, "
        f"{census_payload['visual_seed_supply']} visual seed chunks -> {out}/cell-census.json"
    )
    if args.census:
        return 0

    pairs = list(targets) if targets else (args.pair or list(PAIR_TARGETS))
    want_for = {**PAIR_TARGETS, **targets}
    seeds: list[dict[str, Any]] = []
    per_pair: list[dict[str, Any]] = []
    for pair in pairs:
        by_doc = visual_chunks if pair == "visual" else text_chunks
        drawn, refusals = draw_pair(
            pair,
            docs,
            by_doc,
            manifest,
            seed=args.seed,
            want=want_for[pair],
            doc_cap=args.doc_cap,
            exclude_doc_ids=exclude_doc_ids,
        )
        markers = assert_no_markers(engine, [s["chunk_id"] for s in drawn])
        if markers:
            print(f"ASSERTION FAILED: {markers} graphic_dropped row(s) in {pair}", file=sys.stderr)
            return 2
        seeds.extend(drawn)
        per_pair.append(
            {
                "pair": pair,
                "target": want_for[pair],
                "floor": PAIR_FLOORS[pair],
                "drawn": len(drawn),
                "documents_drawn": len({s["doc_id"] for s in drawn}),
                "meets_target": len(drawn) >= want_for[pair],
                "meets_floor": len(drawn) >= PAIR_FLOORS[pair],
                "refusals": refusals,
                "marker_rows_in_draw": markers,
            }
        )
        print(
            f"{pair}: drawn {len(drawn)}/{want_for[pair]} "
            f"(floor {PAIR_FLOORS[pair]}), refusals {refusals}"
        )

    # M2: the draw MINTS the qid the whole chain joins on. Without it the pool builder's
    # `--seeds` join found nothing and the frozen pool would silently carry no subject seed and
    # no same-document negatives — the "≥ 1 anchor per query by construction" guarantee of plan
    # §2.4 would be void and nothing would refuse. ONE identity scheme: draw mints, authoring
    # copies, pool joins, fold keys.
    for i, record in enumerate(seeds, start=1):
        record["qid"] = f"ret-{args.qid_start + i - 1:04d}"

    # `--target` is a TOP-UP draw of named pairs (W8-1 lane F): the task-subject draw is
    # skipped entirely — no task-seeds.jsonl, no task_* manifest keys.
    task_seeds: list[dict[str, Any]] = []
    per_task: list[dict[str, Any]] = []
    if not targets:
        # --- task subjects (plan §1.2-1.3), same tool, same seed -------------------------
        docs_by_id = {str(d["doc_id"]): d for d in docs}

        point_pool = [c for cs in text_chunks.values() for c in cs]
        synthesis_rows = fetch_synthesis_subjects(engine)
        synth_chunk_ids = [str(r["chunk_id"]) for r in synthesis_rows]
        synth_chunks = claims_chunks(engine, synth_chunk_ids)
        synthesis_pool = [
            {
                **synth_chunks[str(r["chunk_id"])],
                **{k: r[k] for k in ("entity_id", "canonical_name", "n_claims", "n_docs")},
            }
            for r in synthesis_rows
            if str(r["chunk_id"]) in synth_chunks
        ]
        tension_rows = fetch_contradiction_subjects(engine)
        pole_ids = [str(p) for r in tension_rows for p in (r.get("pole_claims") or [])[:1]]
        pole_chunks = fetch_claim_chunks(engine, pole_ids)
        contradiction_pool: list[dict[str, Any]] = []
        wanted_chunk_ids: list[str] = []
        tension_by_chunk: dict[str, dict[str, Any]] = {}
        for r in tension_rows:
            poles = [str(p) for p in (r.get("pole_claims") or [])[:1]]
            for claim_id in poles:
                claim = pole_chunks.get(claim_id)
                if claim is None:
                    continue
                cid = str(claim["chunk_id"])
                wanted_chunk_ids.append(cid)
                tension_by_chunk[cid] = r
        tension_chunks = claims_chunks(engine, wanted_chunk_ids)
        for cid, row in tension_chunks.items():
            tension = tension_by_chunk.get(cid, {})
            contradiction_pool.append(
                {**row, "tension_id": str(tension.get("tension_id")), "ttype": tension.get("ttype")}
            )
        scaffolding_pool = fetch_scaffolding_subjects(engine)

        task_pools = {
            "point": point_pool,
            "synthesis": synthesis_pool,
            "scaffolding": scaffolding_pool,
            "contradiction": contradiction_pool,
        }
        for kind, target in TASK_TARGETS.items():
            drawn, refusals = draw_task_kind(
                kind,
                task_pools[kind],
                docs_by_id,
                manifest,
                seed=args.seed,
                want=target,
                doc_cap=args.doc_cap,
            )
            markers = assert_no_markers(engine, [s["chunk_id"] for s in drawn])
            if markers:
                print(f"ASSERTION FAILED: {markers} marker row(s) in task/{kind}", file=sys.stderr)
                return 2
            task_seeds.extend(drawn)
            per_task.append(
                {
                    "task_kind": kind,
                    "target": target,
                    "floor": TASK_FLOORS.get(kind),
                    "candidate_supply": len(task_pools[kind]),
                    "drawn": len(drawn),
                    "meets_target": len(drawn) >= target,
                    "meets_floor": len(drawn) >= TASK_FLOORS.get(kind, 0),
                    "refusals": refusals,
                    "marker_rows_in_draw": markers,
                }
            )
            print(
                f"task/{kind}: drawn {len(drawn)}/{target} from {len(task_pools[kind])} candidates, "
                f"refusals {refusals}"
            )
        for i, record in enumerate(task_seeds, start=1):
            record["qid"] = f"task-{i:04d}"

    (out / "subject-seeds.jsonl").write_text(
        "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in seeds), encoding="utf-8"
    )
    if not targets:
        (out / "task-seeds.jsonl").write_text(
            "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in task_seeds), encoding="utf-8"
        )
    manifest_payload = {
        "tool": "eval/tools/oi341_subject_draw.py",
        "trust_label": TRUST_LABEL,
        "generated_utc": datetime.now(UTC).isoformat(),
        "seed": args.seed,
        "doc_cap": args.doc_cap,
        "corpus_manifest": str(args.manifest),
        "predicates": {
            "text_table_seed": (
                "retrievable AND extract_eligible AND NOT graphic_dropped AND "
                f"kind IN ('text','table') AND length(text) BETWEEN {MIN_SEED_CHARS} "
                f"AND {MAX_SEED_CHARS}; documents status IN ('active','degraded')"
            ),
            "visual_seed": (
                "retrievable AND NOT graphic_dropped AND kind = 'visual' AND "
                "embedding_v IS NOT NULL; documents status IN ('active','degraded')"
            ),
            "marker_assertion": "NOT graphic_dropped in SQL + re-asserted on the drawn ids",
        },
        "seed_language_authority": (
            "km.chunks.language, required in {en, ru} and equal to km.documents.language "
            "(plan §1.3 step 5) — otherwise refused as language_mismatch"
        ),
        "qid_scheme": (
            "the DRAW mints ret-NNNN / task-NNNN; question authoring COPIES it verbatim and the "
            "pool builder JOINS on it (review M2 — one identity scheme end to end)"
        ),
        "visual_query_language_rule": (
            "every `visual` seed carries query_language 'en' (review m13): the pair's query "
            "language is not derived from the figure's document, because a visual chunk's "
            "language is the transcription's, and two of the twelve sit on `und` documents. "
            "Report-only consequence: RU visual questions are not drawn by this rule."
        ),
        "task_kinds__": per_task,
        "task_targets__": TASK_TARGETS,
        "task_floors__": {**TASK_FLOORS, "total": TASK_TOTAL_FLOOR},
        "task_predicates__": {
            "synthesis": "entities with >= 5 claims spanning >= 2 documents (km.claims, bounded)",
            "contradiction": (
                "km.tensions status='open' AND NOT dismissed_spurious, anchored on the first "
                "pole claim's chunk; required_tensions stays EMPTY in the pack regardless"
            ),
            "scaffolding": (
                f"section_path with >= {SCAFFOLDING_MIN_SEPARATORS} '>' separators "
                "(the corpus's breadcrumb form) under the text/table seed predicate"
            ),
            "point": "the text/table seed predicate",
        },
        "substrate_fingerprint": fingerprint,
        "pairs": per_pair,
        "total_seeds": len(seeds),
        "total_task_seeds__": len(task_seeds),
        "documents_in_two_pairs": len(
            {s["doc_id"] for s in seeds}
        ),  # vs total_seeds: the doc cap is PER PAIR (review n5)
    }
    # A `--target` run carries NO task key at all; a default run keeps the original key order, so
    # its artefacts stay byte-identical to the pre-lane-F tool (W8-1 lane F).
    manifest_payload = {
        k[:-2] if k.endswith("__") else k: v
        for k, v in manifest_payload.items()
        if not (targets and k.endswith("__"))
    }
    # Flag-only keys, absent from a default run by construction.
    if targets:
        # ⚠ `meets_floor` on a per-pair row is the POOL's Design-§9 floor, not this draw's target:
        # a top-up of 8 prints `false` and that is EXPECTED — the floor is met by the shipped pack
        # plus this top-up, never by the top-up alone (plan §8, [r2 N-4]).
        manifest_payload["meets_floor_note"] = (
            "`meets_floor` compares this DRAW against the POOL's Design-§9 volume floor "
            "(PAIR_FLOORS). A targeted top-up draw is expected to print false: the floor is a "
            "property of the shipped pack + this top-up, never of the top-up alone."
        )
        manifest_payload["targets"] = targets
    if args.qid_start != 1:
        manifest_payload["qid_start"] = args.qid_start
    if exclude_doc_ids:
        manifest_payload["excluded_docs"] = {
            "source": str(args.exclude_docs),
            **exclude_counts,
            "rule": (
                "a document whose sha256 appears in the shipped seeds file (doc_id only as a "
                "fallback for a row carrying no sha) is removed from the eligible set BEFORE the "
                "seeded shuffle and counted as excluded_shipped_doc; any UNMATCHED exclusion key "
                "refuses the draw (exit 3)"
            ),
        }
    (out / "draw-manifest.json").write_text(
        json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if targets:
        print(f"wrote {len(seeds)} subject seeds (task draw SKIPPED by --target) -> {out}")
        return 0
    print(f"wrote {len(seeds)} subject seeds + {len(task_seeds)} task seeds -> {out}")
    if len(task_seeds) < TASK_TOTAL_FLOOR:
        print(
            f"⚠ task seeds {len(task_seeds)} < the blocking total floor {TASK_TOTAL_FLOOR}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
