"""Leg R's DATASET (TASKPLAN-XB2 r2 XB2-B, contract 3.3; milestone B0): the one-shot FREEZE, the DOOR and the C2
ITEM AUDIT of the real documents the extraction-prompt test runs whole.

LAYOUT (LANE.09: everything with an id or a byte of text is under ``local-only/``):
  <out>/local-only/LEGR-MANIFEST.json   schema "xp-legr/1": the seed, the DRAW BLOCK (embedded) and its sha256, the
                                        store's identity at the draw (current_database, migration head, the
                                        snapshot's isolation and read-only reading), the deployed km.toml's sha256,
                                        the exclusion records, the C2 counts, the fidelity counts, per document: doc
                                        id, language, source type, n_chunks, n_batches, bytes, the chunk languages,
                                        the chunk texts' sha256, file + sha256 of docs/ and stored/, its block and
                                        order; the run order (canary, main, three sweeps); every file's sha256.
  <out>/local-only/docs/<doc id>.json   what production's reader ``load_extract_doc`` returned (chunks with section
                                        paths, the known-attribute list and its meta, the known-concepts block or
                                        null) + the canonical text production's stage reads beside it.
  <out>/local-only/stored/<doc id>.json the document's STORED ``km.chunk_extractions`` rows (source [S] of D#10.5).
  <out>/LEGR-TWIN.txt                   the committed twin: counts and sha256 only (no id, no text).

THE FREEZE (:func:`freeze`) is ONE-SHOT (m14, K-6): it refuses an output directory that holds anything; every
refusal (the draw block, the exclusion doors, a language that cannot fill, a reader that returns another document
than the candidate read counted, a round trip that does not give back the reader's object) happens BEFORE a byte is
written; it writes into a temporary sibling and renames it, then runs the door on what it wrote. A crash therefore
leaves the one shot unconsumed, and a written manifest is a passed door.

THE DOOR (:func:`load`): every listed file exists with its sha256, no unlisted file, the embedded draw block
recomputes to its sha256 and is a rule this code implements, the order recomputes from the picks, each document file
is the document the manifest lists (id, chunk count, chunk text sha256, canonical text sha256). Anything else
refuses (:class:`LegRRefused`, exit 2). ``load(manifest, rules=...)`` also refuses when the rules file's draw block
is not the frozen one. The manifest's own sha256 (:attr:`LegR.manifest_sha256`) is what a run stamps.

Zero model calls. The only store read is the freeze's (``legr_draw.DbStore``).
"""

from __future__ import annotations

import json
import os
import shutil
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from xprompt import legr_draw as LD

SCHEMA = "xp-legr/1"
DOC_SCHEMA = "xp-legr-doc/1"
STORED_SCHEMA = "xp-legr-stored/1"
LOCAL = "local-only"
MANIFEST_NAME = "LEGR-MANIFEST.json"
TWIN_NAME = "LEGR-TWIN.txt"
DOCS_DIR = "docs"
STORED_DIR = "stored"


class LegRRefused(RuntimeError):
    """The Leg R dataset door (or the freeze) refused (exit 2)."""


def file_bytes(obj: Any) -> bytes:
    """The one serialisation of every frozen file (sorted keys, UTF-8, no NaN)."""
    return (
        json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
    )


# ------------------------------------------------------------------------------------------------ ExtractDoc <-> JSON
_CHUNK_FIELDS = (
    "chunk_id",
    "seq",
    "kind",
    "language",
    "section",
    "text",
    "char_start",
    "char_end",
    "token_count",
    "page",
    "plurality",
)


def doc_to_json(doc: Any) -> dict[str, Any]:
    """An ``ExtractDoc`` as JSON-native data (ids as text). A value json cannot carry raises (no ``default=``)."""
    return {
        "doc_id": str(doc.doc_id),
        "sha256": doc.sha256,
        "source_type": doc.source_type,
        "reference_plane": bool(doc.reference_plane),
        "chunks": [
            {f: (str(getattr(c, f)) if f == "chunk_id" else getattr(c, f)) for f in _CHUNK_FIELDS}
            for c in doc.chunks
        ],
        "known_attributes": [dict(a) for a in doc.known_attributes],
        "known_concepts": None if doc.known_concepts is None else list(doc.known_concepts),
        "known_attributes_meta": dict(doc.known_attributes_meta),
    }


def doc_from_json(d: Mapping[str, Any]) -> Any:
    """The ``ExtractDoc`` back (production's own dataclasses)."""
    import uuid

    from km.claims.extract import ExtractChunk, ExtractDoc

    chunks = [
        ExtractChunk(
            **{
                f: (uuid.UUID(c["chunk_id"]) if f == "chunk_id" else c.get(f))
                for f in _CHUNK_FIELDS
            }
        )
        for c in d["chunks"]
    ]
    return ExtractDoc(
        doc_id=uuid.UUID(d["doc_id"]),
        sha256=d["sha256"],
        source_type=d["source_type"],
        reference_plane=bool(d["reference_plane"]),
        chunks=chunks,
        known_attributes=[dict(a) for a in d["known_attributes"]],
        known_concepts=None if d["known_concepts"] is None else list(d["known_concepts"]),
        known_attributes_meta=dict(d["known_attributes_meta"]),
    )


def _doc_file(doc: Any, canon_text: str, canon_path: str | None) -> dict[str, Any]:
    return {
        "schema": DOC_SCHEMA,
        "reader": "km.claims.extract.load_extract_doc (job payload {}: the whole document)",
        "doc": doc_to_json(doc),
        "canon_text": canon_text,
        "canon_sha256": LD.sha256_bytes(canon_text.encode("utf-8")),
        "canon_path": canon_path,
    }


def _stored_file(doc_id: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {"schema": STORED_SCHEMA, "doc_id": doc_id, "rows": [dict(r) for r in rows]}


def _chunk_text_shas(doc_json: Mapping[str, Any]) -> list[str]:
    return [LD.sha256_bytes(str(c["text"]).encode("utf-8")) for c in doc_json["chunks"]]


def _chunk_languages(doc_json: Mapping[str, Any]) -> dict[str, int]:
    return dict(sorted(Counter(str(c["language"]) for c in doc_json["chunks"]).items()))


# ------------------------------------------------------------------------------------------------ the freeze
def _refuse_existing(out_dir: Path) -> None:
    lo = out_dir / LOCAL
    for p in (lo, out_dir / TWIN_NAME, out_dir / f".{LOCAL}.tmp-freeze"):
        if p.exists() and (p.is_file() or any(p.iterdir())):
            raise LegRRefused(
                f"{p} exists: the freeze is ONE-SHOT (m14, K-6); a second freeze needs a D-row and a new directory"
            )


def freeze(
    *,
    rules_path: Path,
    out_dir: Path,
    closed_list_arg: str | None,
    s0_manifest: Path,
    cfg: Any,
    store: Any = None,
    deployed_toml: Path | None = None,
    log: Any = print,
) -> dict[str, Any]:
    """The one-shot freeze. Returns the text-free summary (also written to the twin). ``store`` is a seam (a fake in
    tests); by default :class:`legr_draw.DbStore` on production ``km``. A :class:`legr_draw.KeptCopyStore` (S0-8;
    owner R-147-107 route (d)) freezes from a NAMED KEPT COPY of the pre-reset store with the keep's canonical text,
    each document's canon checked by hash; its identity (and identity door) is the manifest's ``store.kept_copy``.
    Any other store whose database is not ``km`` serves the read-only SQL check only and never writes a manifest."""
    from km.claims.extract import ELIGIBLE_KINDS, _ext_cfg

    out_dir = Path(out_dir).resolve()
    _refuse_existing(out_dir)
    rules_bytes = Path(rules_path).read_bytes()
    rules = json.loads(rules_bytes.decode("utf-8"))
    block = LD.draw_block(rules)
    problems = LD.check_draw_block(block)
    if problems:
        raise LegRRefused("the draw block refused: " + "; ".join(problems))
    s0 = LD.s0_exclusion(Path(s0_manifest), block)
    closed = LD.closed_list(
        closed_list_arg, LD.ruled_closed_list(rules) if closed_list_arg else None
    )
    batch_max = int(_ext_cfg(cfg)["batch_chunks_max"])
    store = store if store is not None else LD.DbStore(cfg)
    kept = getattr(store, "kept_copy", False) is True
    langs = list(block["languages.all"])
    loaded: dict[str, LD.Loaded] = {}
    with store.snapshot() as snap:
        identity = snap.identity()
        rows = snap.candidate_rows(langs)
        if store.expect_db != "km" and not kept:
            # the read-only SQL check on a lane database: counts only, never a manifest
            _cands, c = LD.candidates(rows, block)
            log(
                f"LEGR FREEZE SQL-CHECK db={identity['current_database']} documents={len(rows)} "
                f"funnel={json.dumps(c['funnel'], sort_keys=True)}"
            )
            raise LegRRefused(
                f"--expect-db {store.expect_db}: a SQL check only; the freeze reads km and nothing else"
            )
        draw = LD.pick(rows, block, s0.ids, closed.ids)
        for lang in langs:
            for r in draw.picks[lang]:
                loaded[r.doc_id] = snap.load(r.doc_id)
        degradations = dict(sorted(store.degradations.counts.items()))
    # ---- every door before a byte is written
    picks = {lang: [r.doc_id for r in draw.picks[lang]] for lang in langs}
    by_id = {r.doc_id: r for lang in langs for r in draw.picks[lang]}
    if any(d in s0.ids or d in closed.ids for d in by_id):
        raise LegRRefused("a picked document is in an exclusion set")
    outside = [r.doc_id for r in by_id.values() if LD.predicate_problem(r, block) is not None]
    if outside:
        raise LegRRefused(f"{len(outside)} picked document(s) outside the candidate predicate")
    files: dict[str, bytes] = {}
    entries: list[dict[str, Any]] = []
    order = LD.legr_order(picks, block)
    for lang in langs:
        for rank, doc_id in enumerate(picks[lang]):
            row, got = by_id[doc_id], loaded[doc_id]
            if got.doc is None:
                raise LegRRefused(
                    f"{lang}#{rank + 1}: production's reader returned no document inside the snapshot"
                )
            if str(got.doc.doc_id) != doc_id:
                raise LegRRefused(f"{lang}#{rank + 1}: the reader returned another document")
            dj = doc_to_json(got.doc)
            if len(dj["chunks"]) != row.n_chunks or _chunk_languages(dj) != dict(
                row.chunk_languages
            ):
                raise LegRRefused(
                    f"{lang}#{rank + 1}: the reader's chunks ({len(dj['chunks'])}) are not the candidate read's "
                    f"({row.n_chunks}) in the same snapshot"
                )
            if got.canon_text is None:
                raise LegRRefused(
                    f"{lang}#{rank + 1}: no canonical text file (production's stage would fail too)"
                )
            doc_obj = _doc_file(got.doc, got.canon_text, got.canon_path)
            dbytes = file_bytes(doc_obj)
            back = doc_from_json(json.loads(dbytes.decode("utf-8"))["doc"])
            if back != got.doc:
                raise LegRRefused(
                    f"{lang}#{rank + 1}: the frozen bytes do not give back the reader's ExtractDoc"
                )
            sbytes = file_bytes(_stored_file(doc_id, got.stored))
            drel, srel = f"{DOCS_DIR}/{doc_id}.json", f"{STORED_DIR}/{doc_id}.json"
            files[drel], files[srel] = dbytes, sbytes
            chunk_ids = {c["chunk_id"] for c in dj["chunks"]}
            stored_ids = {str(s["chunk_id"]) for s in got.stored}
            entries.append(
                {
                    "doc_id": doc_id,
                    "label": f"{lang}#{rank + 1}",
                    "language": lang,
                    "pick_rank": rank,
                    "source_type": row.source_type,
                    "status": row.status,
                    "claim_eligible": row.claim_eligible,
                    "n_chunks": row.n_chunks,
                    "n_own_language": int(row.chunk_languages.get(lang, 0)),
                    "own_language_share": round(row.own_share, 6),
                    "chunk_languages": dict(row.chunk_languages),
                    "n_batches": LD.n_batches(row.n_chunks, batch_max),
                    "bytes": sum(len(str(c["text"]).encode("utf-8")) for c in dj["chunks"]),
                    "chunk_text_sha256": _chunk_text_shas(dj),
                    "doc_sha256": got.doc.sha256,
                    "canon_sha256": doc_obj["canon_sha256"],
                    "reference_plane": bool(got.doc.reference_plane),
                    "n_known_attributes": len(got.doc.known_attributes),
                    "known_concepts": None
                    if got.doc.known_concepts is None
                    else len(got.doc.known_concepts),
                    "n_stored_rows": len(got.stored),
                    "n_chunks_with_stored": len(chunk_ids & stored_ids),
                    "n_stored_not_in_doc": len(stored_ids - chunk_ids),
                    "file": drel,
                    "sha256": LD.sha256_bytes(dbytes),
                    "stored_file": srel,
                    "stored_sha256": LD.sha256_bytes(sbytes),
                    "block": "canary" if doc_id in order["canary"] else "main",
                    "latin_row": order["latin_row"].get(doc_id),
                }
            )
    manifest = {
        "schema": SCHEMA,
        "frozen_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seed": block["legr_draw"]["seed"],
        "draw_block": block,
        "draw_block_sha256": LD.draw_block_sha256(block),
        "rules": {"path": str(rules_path), "file_sha256_at_freeze": LD.sha256_bytes(rules_bytes)},
        "store": identity,
        "deployed_toml": None
        if deployed_toml is None
        else {
            "path": str(deployed_toml),
            "sha256": LD.sha256_bytes(Path(deployed_toml).read_bytes()),
        },
        "reader": {
            "function": "km.claims.extract.load_extract_doc",
            "eligible_kinds": list(ELIGIBLE_KINDS),
            "batch_chunks_max": batch_max,
            "canon": (
                "km.common.spanmap.canon_paths(<the keep's canon root>, doc.sha256) + read_canon_file; its "
                "sha256 equal to the keep's canon manifest line (S0-8, R-147-107 (d))"
                if kept
                else "km.common.spanmap.canon_paths(<paths.derived>, doc.sha256) + read_canon_file"
            ),
            "degradation_writes_neutralised": degradations,
        },
        "exclusions": {"s0_draws": s0.record, "controller_closed_list": closed.record},
        "counts": c2_counts(entries, draw.counts, langs, order),
        "fidelity": fidelity(entries),
        "documents": entries,
        "order": {k: order[k] for k in ("canary", "main", "sweeps")},
        "files": {rel: LD.sha256_bytes(b) for rel, b in sorted(files.items())},
    }
    # ---- write into a temporary sibling (0700), run the door AND the C2 item audit on it, only then rename: a
    # refusing door leaves no local-only/ behind (the temporary copy is removed)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / f".{LOCAL}.tmp-freeze"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    os.chmod(tmp, 0o700)
    for rel, b in files.items():
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
    (tmp / MANIFEST_NAME).write_bytes(
        json.dumps(manifest, sort_keys=True, ensure_ascii=False, indent=1).encode() + b"\n"
    )
    try:
        rep = audit(load(tmp / MANIFEST_NAME, rules_path=Path(rules_path)))
        if rep["problems"]:
            raise LegRRefused(
                "the C2 item audit refused the frozen bytes: " + "; ".join(rep["problems"][:5])
            )
    except LegRRefused:
        shutil.rmtree(tmp)
        raise
    lo = out_dir / LOCAL
    if lo.exists():
        lo.rmdir()  # empty (checked above)
    tmp.rename(lo)
    legr = load(lo / MANIFEST_NAME, rules_path=Path(rules_path))
    twin = twin_text(legr)
    (out_dir / TWIN_NAME).write_text(twin, encoding="utf-8")
    return {
        "manifest": str(lo / MANIFEST_NAME),
        "manifest_sha256": legr.manifest_sha256,
        "twin": twin,
    }


#: the size bands CARD-REPEAT r1 3.2 tabulates stratum F's documents by (eligible chunks)
SIZE_BANDS = ((1, 5), (6, 15), (16, 30), (31, 60), (61, 120), (121, 10**9))


def _band_name(lo: int, hi: int) -> str:
    return f"{lo}+" if hi >= 10**9 else f"{lo}-{hi}"


def check_copy(
    *,
    rules_path: Path,
    store: Any,
    flagged_band: tuple[int, int] = (1, 60),
    reader_probe: bool = False,
    d1_min: int | None = None,
) -> dict[str, Any]:
    """S0-8's FIRMING CHECKS on a kept copy (controller D-2059; CARD-REPEAT r1 3.1, 3.2), text-free, ONE READ ONLY
    snapshot, NOTHING written anywhere, no seed drawn:

      * the SOURCE: the kept copy's identity and identity door (:class:`legr_draw.KeptCopyStore`);
      * STRATUM C (the freeze's SQL-check mode): per language of the rules' draw block, the candidate funnel of the
        draw rule (exclusions not applied: CARD-REPEAT 3.1 states both exclusion sources empty), the candidates
        against ``documents_per_language``, and whether the first walk (the source-type cap) fills it alone (that is
        seed-free: it fills iff the sum over source types of min(candidates, cap) reaches the count);
      * STRATUM F (card 3.2): the store-marked documents (documents.meta.extract_gate), by status and language, the
        active ones in ``flagged_band`` eligible chunks, their soft codes, the size bands, the overlap with stratum C's
        candidates; with ``d1_min`` the in-band count is printed against it (report-only: the card's disposition);
      * THE CANON (by hash): for every stratum-C candidate and every in-band stratum-F document, its canonical text
        and span map present under the keep's canon root, listed in the keep's manifest and equal to it by sha256;
      * with ``reader_probe``: production's reader (``load_extract_doc``) on each of those documents inside the same
        snapshot: a document returned, the reader's chunks equal to the candidate read's, the canon read and its hash
        door passed, the frozen serialisation giving back the reader's object (what the freeze would refuse on).

    ``problems`` (non-empty = the copy cannot serve the freeze as the card needs): a stratum-C language short of its
    count, a canonical text missing / unlisted / different, a reader probe that is not OK. A store that is not a kept
    copy REFUSES."""
    if getattr(store, "kept_copy", False) is not True:
        raise LegRRefused("the kept-copy check reads a kept copy only (legr_draw.KeptCopyStore)")
    lo_f, hi_f = int(flagged_band[0]), int(flagged_band[1])
    if not 0 < lo_f <= hi_f:
        raise LegRRefused("the stratum-F chunk band is not 0 < low <= high")
    rules = json.loads(Path(rules_path).read_bytes().decode("utf-8"))
    block = LD.draw_block(rules)
    problems = LD.check_draw_block(block)
    if problems:
        raise LegRRefused("the draw block refused: " + "; ".join(problems))
    langs = list(block["languages.all"])
    want = LD.documents_per_language(block)
    cap = int(block["legr_draw"]["max_per_source_type"])
    out_problems: list[str] = []
    reader: dict[str, Any] | None = None
    with store.snapshot() as snap:
        identity = snap.identity()
        rows = snap.candidate_rows(langs)
        cands, funnel = LD.candidates(rows, block)
        flagged = snap.flagged_rows()
        f_band = [f for f in flagged if f.row.status == "active" and lo_f <= f.row.n_chunks <= hi_f]
        probe_rows: dict[str, LD.DocRow] = {r.doc_id: r for r in cands}
        for f in f_band:
            probe_rows.setdefault(f.row.doc_id, f.row)
        shas = snap.doc_sha256s(sorted(probe_rows))
        canon = store.canon_check(shas)
        if reader_probe:
            reader = _reader_probe(snap, probe_rows)
        degradations = dict(sorted(store.degradations.counts.items()))
    # ---- stratum C
    stratum_c: dict[str, Any] = {}
    for lang in langs:
        mine = [r for r in cands if r.language == lang]
        by_type = Counter(r.source_type for r in mine)
        under_cap = sum(min(n, cap) for n in by_type.values())
        stratum_c[lang] = {
            "funnel": funnel["funnel"][lang],
            "candidates": len(mine),
            "need": want[lang],
            "fills": len(mine) >= want[lang],
            "fills_under_cap": under_cap >= want[lang],
            "candidate_chunks": sum(r.n_chunks for r in mine),
            "source_types": dict(sorted(by_type.items())),
        }
        if len(mine) < want[lang]:
            out_problems.append(f"stratum C {lang}: {len(mine)} candidates for {want[lang]}")
    # ---- stratum F
    c_ids = {r.doc_id for r in cands}
    per_f: dict[str, dict[str, int]] = {}
    for f in flagged:
        p = per_f.setdefault(
            f.row.language,
            {
                "flagged": 0,
                "active": 0,
                "in_band": 0,
                "in_band_chunks": 0,
                "over_band": 0,
                "under_band": 0,
                "overlap_with_c_candidates": 0,
            },
        )
        p["flagged"] += 1
        if f.row.status != "active":
            continue
        p["active"] += 1
        n = f.row.n_chunks
        if n > hi_f:
            p["over_band"] += 1
        elif n < lo_f:
            p["under_band"] += 1
        else:
            p["in_band"] += 1
            p["in_band_chunks"] += n
            p["overlap_with_c_candidates"] += int(f.row.doc_id in c_ids)
    active_f = [f for f in flagged if f.row.status == "active"]
    stratum_f = {
        "band": [lo_f, hi_f],
        "flagged_documents": len(flagged),
        "by_status": dict(sorted(Counter(f.row.status for f in flagged).items())),
        "per_language": dict(sorted(per_f.items(), key=lambda kv: (-kv[1]["in_band"], kv[0]))),
        "in_band_documents": len(f_band),
        "in_band_chunks": sum(f.row.n_chunks for f in f_band),
        "in_band_languages": len({f.row.language for f in f_band}),
        "in_band_codes_primary": dict(sorted(Counter(str(f.code) for f in f_band).items())),
        "in_band_codes_member": dict(
            sorted(Counter(c for f in f_band for c in set(f.codes)).items())
        ),
        "in_band_not_claim_eligible": sum(1 for f in f_band if not f.row.claim_eligible),
        "active_size_bands": {
            _band_name(lo, hi): sum(1 for f in active_f if lo <= f.row.n_chunks <= hi)
            for lo, hi in SIZE_BANDS
        },
        "active_zero_chunks": sum(1 for f in active_f if f.row.n_chunks == 0),
        "overlap_with_c_candidates": sum(1 for f in f_band if f.row.doc_id in c_ids),
        "d1_min": d1_min,
        "against_d1_min": None
        if d1_min is None
        else ("AT-OR-ABOVE" if len(f_band) >= d1_min else "UNDER"),
    }
    # ---- the canon and the reader
    if len(shas) != len(probe_rows):
        out_problems.append(f"{len(probe_rows) - len(shas)} document(s) with no sha256 row")
    for k in ("txt_missing", "txt_not_listed", "txt_differs"):
        if canon.get(k):
            out_problems.append(f"canon {k} {canon[k]}")
    if reader is not None:
        bad = {k: v for k, v in reader["outcomes"].items() if k != "ok" and v}
        if bad:
            out_problems.append(f"reader probe {json.dumps(bad, sort_keys=True)}")
    return {
        "identity": identity,
        "draw_block_sha256": LD.draw_block_sha256(block),
        "languages": langs,
        "stratum_c": stratum_c,
        "stratum_f": stratum_f,
        "distinct_documents": len(probe_rows),
        "distinct_chunks": sum(r.n_chunks for r in probe_rows.values()),
        "canon": canon,
        "reader": reader,
        "degradation_writes_neutralised": degradations,
        "problems": out_problems,
        "verdict": "CHECK-OK" if not out_problems else "CHECK-PROBLEMS",
    }


def _reader_probe(snap: Any, probe_rows: Mapping[str, LD.DocRow]) -> dict[str, Any]:
    """Production's reader on every probed document inside the snapshot (counts only; nothing kept or written)."""
    outcomes: Counter[str] = Counter()
    per_lang: dict[str, Counter[str]] = {}
    fidelity_c: Counter[str] = Counter()
    for doc_id in sorted(probe_rows):
        row = probe_rows[doc_id]
        try:
            got = snap.load(doc_id)
        except LD.DrawRefused:
            outcome = "canon_door_refused"
        else:
            outcome = _probe_outcome(got, row)
            if outcome == "ok":
                fidelity_c["chunks"] += row.n_chunks
                fidelity_c["stored_rows"] += len(got.stored)
                fidelity_c["reference_plane"] += int(bool(got.doc.reference_plane))
                fidelity_c["with_known_attributes"] += int(bool(got.doc.known_attributes))
                fidelity_c["with_known_concepts_block"] += int(got.doc.known_concepts is not None)
        outcomes[outcome] += 1
        per_lang.setdefault(row.language, Counter())[outcome] += 1
    names = (
        "ok",
        "reader_none",
        "chunks_differ",
        "canon_missing",
        "round_trip_differs",
        "canon_door_refused",
    )
    return {
        "probed": len(probe_rows),
        "outcomes": {k: int(outcomes.get(k, 0)) for k in names},
        "per_language": {k: dict(sorted(v.items())) for k, v in sorted(per_lang.items())},
        "fidelity": dict(sorted(fidelity_c.items())),
    }


def _probe_outcome(got: LD.Loaded, row: LD.DocRow) -> str:
    if got.doc is None:
        return "reader_none"
    dj = doc_to_json(got.doc)
    if len(dj["chunks"]) != row.n_chunks or _chunk_languages(dj) != dict(row.chunk_languages):
        return "chunks_differ"
    if got.canon_text is None:
        return "canon_missing"
    if doc_from_json(json.loads(file_bytes(dj).decode("utf-8"))) != got.doc:
        return "round_trip_differs"
    return "ok"


def check_lines(rep: Mapping[str, Any]) -> list[str]:
    """The check's text-free report lines (counts, sha256, paths; no doc id, no text)."""
    ident = dict(rep["identity"])
    kept = ident.pop("kept_copy", None) or {}
    lines = [
        "LEGR CHECK SOURCE " + json.dumps(ident, sort_keys=True),
        "LEGR CHECK KEPT-COPY " + json.dumps(kept, sort_keys=True),
        f"LEGR CHECK DRAW-BLOCK sha256={rep['draw_block_sha256']} languages={','.join(rep['languages'])}",
    ]
    for lang, v in rep["stratum_c"].items():
        lines.append(
            f"LEGR CHECK STRATUM-C {lang} candidates={v['candidates']} need={v['need']} "
            f"fills={'yes' if v['fills'] else 'NO'} fills_under_cap={'yes' if v['fills_under_cap'] else 'no'} "
            f"candidate_chunks={v['candidate_chunks']} funnel={json.dumps(v['funnel'], sort_keys=True)} "
            f"source_types={json.dumps(v['source_types'], sort_keys=True)}"
        )
    f = rep["stratum_f"]
    for lang, v in f["per_language"].items():
        lines.append(f"LEGR CHECK STRATUM-F {lang or '-'} " + json.dumps(v, sort_keys=True))
    lines.append(
        "LEGR CHECK STRATUM-F total "
        + json.dumps({k: v for k, v in f.items() if k != "per_language"}, sort_keys=True)
    )
    lines.append(
        f"LEGR CHECK SAMPLE distinct_documents={rep['distinct_documents']} "
        f"distinct_chunks={rep['distinct_chunks']} (every stratum-C candidate + every in-band stratum-F document)"
    )
    lines.append("LEGR CHECK CANON " + json.dumps(rep["canon"], sort_keys=True))
    if rep["reader"] is None:
        lines.append("LEGR CHECK READER not probed (--reader-probe)")
    else:
        r = rep["reader"]
        lines.append(
            f"LEGR CHECK READER probed={r['probed']} outcomes={json.dumps(r['outcomes'], sort_keys=True)} "
            f"fidelity={json.dumps(r['fidelity'], sort_keys=True)}"
        )
        for lang, v in r["per_language"].items():
            lines.append(f"LEGR CHECK READER {lang or '-'} " + json.dumps(v, sort_keys=True))
    lines.append(
        "LEGR CHECK DEGRADATION-WRITES-NEUTRALISED "
        + json.dumps(rep["degradation_writes_neutralised"], sort_keys=True)
    )
    for p in rep["problems"]:
        lines.append(f"LEGR CHECK PROBLEM {p}")
    lines.append(f"LEGR {rep['verdict']} problems={len(rep['problems'])}")
    return lines


def c2_counts(
    entries: Sequence[Mapping[str, Any]],
    draw_counts: Mapping[str, Any],
    langs: Sequence[str],
    order: Mapping[str, Any],
) -> dict[str, Any]:
    """The C2 counts (K0 1 'C2 COUNTS'; text-free)."""
    per: dict[str, Any] = {}
    cross: dict[str, dict[str, int]] = {}
    for lang in langs:
        mine = [e for e in entries if e["language"] == lang]
        per[lang] = {
            **dict(draw_counts["per_language"][lang]),
            "chunks": sum(int(e["n_chunks"]) for e in mine),
            "batches": sum(int(e["n_batches"]) for e in mine),
            "bytes": sum(int(e["bytes"]) for e in mine),
            "canary_chunks": next(
                (int(e["n_chunks"]) for e in mine if e["doc_id"] in order["canary"]), 0
            ),
        }
        acc: Counter[str] = Counter()
        for e in mine:
            acc.update({k: int(v) for k, v in e["chunk_languages"].items()})
        cross[lang] = dict(sorted(acc.items()))
    return {
        "funnel": draw_counts["funnel"],
        "per_language": per,
        "document_language_x_chunk_language": cross,
        "documents": len(entries),
        "chunks": sum(int(e["n_chunks"]) for e in entries),
        "batches": sum(int(e["n_batches"]) for e in entries),
        "per_document": [
            {
                "label": e["label"],
                "n_chunks": e["n_chunks"],
                "own_language_share": e["own_language_share"],
                "n_batches": e["n_batches"],
                "block": e["block"],
            }
            for e in entries
        ],
    }


def fidelity(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """D#10.3's fidelity statement by executed count: what of the reader's context the frozen documents carry."""
    return {
        "documents": len(entries),
        "with_known_attributes": sum(1 for e in entries if e["n_known_attributes"]),
        "known_attributes_total": sum(int(e["n_known_attributes"]) for e in entries),
        "reference_plane": sum(1 for e in entries if e["reference_plane"]),
        "with_known_concepts_block": sum(1 for e in entries if e["known_concepts"] is not None),
        "known_concepts_lengths": sorted(
            {int(e["known_concepts"]) for e in entries if e["known_concepts"] is not None}
        ),
        "chunks_with_stored_payload": sum(int(e["n_chunks_with_stored"]) for e in entries),
        "chunks": sum(int(e["n_chunks"]) for e in entries),
    }


# ------------------------------------------------------------------------------------------------ the door
@dataclass(frozen=True)
class LegR:
    ds_dir: Path
    manifest: dict[str, Any]
    manifest_sha256: str
    documents: tuple[dict[str, Any], ...]
    _cache: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)
    #: every listed file's bytes as the door read and hashed them (read ONCE: no lazy re-read after the sha check, so
    #: a file moved during a multi-hour leg is never what the leg runs; review RV1 m8)
    _bytes: dict[str, bytes] = field(default_factory=dict, repr=False, compare=False)

    def _verified(self, rel: str) -> bytes:
        got = self._bytes.get(rel)
        if got is None:
            raise LegRRefused(f"{rel}: not a file the door read and verified")
        return got

    @property
    def block(self) -> dict[str, Any]:
        return self.manifest["draw_block"]

    @property
    def order(self) -> dict[str, Any]:
        return self.manifest["order"]

    def entry(self, doc_id: str) -> dict[str, Any]:
        for e in self.documents:
            if e["doc_id"] == doc_id:
                return e
        raise KeyError(doc_id)

    def label(self, doc_id: str) -> str:
        return str(self.entry(doc_id)["label"])

    def by_language(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for e in sorted(self.documents, key=lambda e: (e["language"], e["pick_rank"])):
            out.setdefault(e["language"], []).append(e["doc_id"])
        return out

    def _doc_file(self, doc_id: str) -> dict[str, Any]:
        key = f"doc:{doc_id}"
        if key not in self._cache:
            self._cache[key] = json.loads(
                self._verified(str(self.entry(doc_id)["file"])).decode("utf-8")
            )
        return self._cache[key]

    def extract_doc(self, doc_id: str) -> Any:
        return doc_from_json(self._doc_file(doc_id)["doc"])

    def canon(self, doc_id: str) -> str:
        return str(self._doc_file(doc_id)["canon_text"])

    def job(self, doc_id: str) -> Any:
        import uuid

        from km.orchestrator.core import Job

        return Job(
            job_id=0, stage="extract", doc_id=uuid.UUID(doc_id), payload={}, attempts=1, priority=5
        )

    def stored(self, doc_id: str) -> list[dict[str, Any]]:
        return list(
            json.loads(self._verified(str(self.entry(doc_id)["stored_file"])).decode("utf-8"))[
                "rows"
            ]
        )


def load(manifest_path: Path, rules_path: Path | None = None) -> LegR:
    """THE DOOR (see the module docstring)."""
    mpath = Path(manifest_path)
    if not mpath.is_file():
        raise LegRRefused(f"{mpath}: no manifest")
    ds_dir = mpath.parent
    mbytes = mpath.read_bytes()
    manifest = json.loads(mbytes.decode("utf-8"))
    if manifest.get("schema") != SCHEMA:
        raise LegRRefused(f"{mpath}: schema {manifest.get('schema')!r}, this loader reads {SCHEMA}")
    block = manifest.get("draw_block") or {}
    if LD.draw_block_sha256(block) != manifest.get("draw_block_sha256"):
        raise LegRRefused(
            "the embedded draw block does not hash to the manifest's draw_block_sha256"
        )
    problems = LD.check_draw_block(block)
    if problems:
        raise LegRRefused(
            "the frozen draw block is not a rule this code implements: " + "; ".join(problems)
        )
    if rules_path is not None:
        rules = json.loads(Path(rules_path).read_bytes().decode("utf-8"))
        if LD.draw_block_sha256(LD.draw_block(rules)) != manifest["draw_block_sha256"]:
            raise LegRRefused(f"the rules file {rules_path}'s draw block is not the frozen one")
    listed: dict[str, str] = dict(manifest.get("files") or {})
    present = {
        p.relative_to(ds_dir).as_posix() for p in ds_dir.rglob("*") if p.is_file() and p != mpath
    }
    extra, missing = sorted(present - set(listed)), sorted(set(listed) - present)
    if extra or missing:
        raise LegRRefused(
            f"{ds_dir}: {len(extra)} unlisted file(s), {len(missing)} missing file(s)"
        )
    blobs = {
        rel: (ds_dir / rel).read_bytes() for rel in sorted(listed)
    }  # read ONCE; hashed and parsed below
    moved = [rel for rel, want in sorted(listed.items()) if LD.sha256_bytes(blobs[rel]) != want]
    if moved:
        raise LegRRefused(f"{len(moved)} file(s) moved since the freeze (sha256 differs)")
    docs = list(manifest.get("documents") or [])
    ids = [e["doc_id"] for e in docs]
    if len(set(ids)) != len(ids):
        raise LegRRefused("a document is listed twice")
    langs = list(block["languages.all"])
    try:
        want = LD.documents_per_language(
            block
        )  # CN-10: an int or {language: int} over languages.all
    except LD.DrawRefused as exc:
        raise LegRRefused(str(exc)) from exc
    per_lang = Counter(e["language"] for e in docs)
    if any(per_lang.get(lang, 0) != want[lang] for lang in langs) or set(per_lang) - set(langs):
        raise LegRRefused(
            f"the manifest's documents per language {dict(per_lang)} are not the draw's {want}"
        )
    for e in docs:
        if (
            listed.get(e["file"]) != e["sha256"]
            or listed.get(e["stored_file"]) != e["stored_sha256"]
        ):
            raise LegRRefused(f"{e.get('label')}: its files are not the listed ones")
        dfile = json.loads(blobs[e["file"]].decode("utf-8"))
        if dfile.get("schema") != DOC_SCHEMA or dfile["doc"]["doc_id"] != e["doc_id"]:
            raise LegRRefused(f"{e.get('label')}: the document file is not this document")
        if (
            len(dfile["doc"]["chunks"]) != int(e["n_chunks"])
            or _chunk_text_shas(dfile["doc"]) != e["chunk_text_sha256"]
        ):
            raise LegRRefused(
                f"{e.get('label')}: chunk count or chunk text sha256 differ from the manifest"
            )
        if LD.sha256_bytes(str(dfile["canon_text"]).encode("utf-8")) != e["canon_sha256"]:
            raise LegRRefused(
                f"{e.get('label')}: the canonical text's sha256 differs from the manifest"
            )
        sfile = json.loads(blobs[e["stored_file"]].decode("utf-8"))
        if sfile.get("schema") != STORED_SCHEMA or sfile.get("doc_id") != e["doc_id"]:
            raise LegRRefused(f"{e.get('label')}: the stored file is not this document's")
        if len(sfile.get("rows") or []) != int(e["n_stored_rows"]):
            raise LegRRefused(f"{e.get('label')}: stored row count differs from the manifest")
    picks = {
        lang: [
            e["doc_id"]
            for e in sorted(
                (x for x in docs if x["language"] == lang), key=lambda x: x["pick_rank"]
            )
        ]
        for lang in langs
    }
    order = LD.legr_order(picks, block)
    if {k: order[k] for k in ("canary", "main", "sweeps")} != manifest.get("order"):
        raise LegRRefused(
            "the run order does not recompute from the picks and the frozen draw block"
        )
    return LegR(
        ds_dir=ds_dir,
        manifest=manifest,
        manifest_sha256=LD.sha256_bytes(mbytes),
        documents=tuple(docs),
        _bytes=blobs,
    )


# ------------------------------------------------------------------------------------------------ the C2 item audit
def audit(legr: LegR) -> dict[str, Any]:
    """C2 ITEM AUDIT (m13), per document BY COUNT; text-free. ``problems`` non-empty = the audit refuses."""
    from km.claims.extract import ELIGIBLE_KINDS

    block = legr.block
    d = block["legr_draw"]
    lo, hi = int(d["chunks_min"]), int(d["chunks_max"])
    share_min = float(d["own_language_share_min"])
    problems: list[str] = []
    rows: list[dict[str, Any]] = []
    ex = legr.manifest["exclusions"]
    s0_ids: frozenset[str] = frozenset()
    s0p = Path(ex["s0_draws"]["path"])
    s0b = (
        s0p.read_bytes() if s0p.is_file() else None
    )  # read once: the hashed bytes are the parsed bytes
    if s0b is not None and LD.sha256_bytes(s0b) == ex["s0_draws"]["sha256"]:
        s0_ids = frozenset(str(r["doc_id"]) for r in json.loads(s0b.decode("utf-8")))
    else:
        problems.append("the S0 manifest is gone or moved: the exclusion cannot be re-checked")
    closed_ids: frozenset[str] = frozenset()
    cl = ex["controller_closed_list"]
    if cl.get("kind") == "file":
        try:
            got = LD.closed_list(cl["path"])
            if got.record.get("sha256") != cl.get("sha256"):
                problems.append("the closed list moved since the freeze")
            closed_ids = got.ids
        except LD.DrawRefused:
            problems.append("the closed list is gone: the exclusion cannot be re-checked")
    for e in legr.documents:
        doc = legr._doc_file(e["doc_id"])["doc"]
        stored = legr.stored(e["doc_id"])
        chunks = doc["chunks"]
        n = len(chunks)
        own = sum(1 for c in chunks if c["language"] == e["language"])
        by_chunk = {str(s["chunk_id"]): s for s in stored}
        empty_text = sum(1 for c in chunks if not str(c["text"]).strip())
        not_eligible_kind = sum(1 for c in chunks if c["kind"] not in ELIGIBLE_KINDS)
        with_stored = sum(1 for c in chunks if c["chunk_id"] in by_chunk)

        def _thin(s: Mapping[str, Any] | None) -> bool:
            p = (s or {}).get("payload") or {}
            return not (p.get("relations") or []) and len(p.get("claims") or []) < 2

        degenerate = sum(
            1 for c in chunks if c["chunk_id"] in by_chunk and _thin(by_chunk[c["chunk_id"]])
        )
        row = {
            "label": e["label"],
            "n_chunks": n,
            "in_bounds": lo <= n <= hi,
            "own_language_share": round(own / n, 6) if n else 0.0,
            "language_agrees": e["language"] in block["languages.all"]
            and n > 0
            and own / n >= share_min,
            "empty_text_chunks": empty_text,
            "not_eligible_kind_chunks": not_eligible_kind,
            "source_type_excluded": e["source_type"] in d["source_type_excluded"],
            "status_ok": e["status"] in d["status"],
            "claim_eligible": bool(e["claim_eligible"]),
            "chunks_with_stored_payload": with_stored,
            "stored_rows_not_in_doc": len(set(by_chunk) - {c["chunk_id"] for c in chunks}),
            "excluded_population": e["doc_id"] in s0_ids or e["doc_id"] in closed_ids,
            "degenerate_share": round(degenerate / n, 6) if n else 0.0,
        }
        rows.append(row)
        bad = [
            k for k in ("in_bounds", "language_agrees", "status_ok", "claim_eligible") if not row[k]
        ]
        bad += [k for k in ("source_type_excluded", "excluded_population") if row[k]]
        bad += [k for k in ("empty_text_chunks", "not_eligible_kind_chunks") if row[k]]
        if bad:
            problems.append(f"{e['label']}: {', '.join(bad)}")
    return {
        "documents": len(rows),
        "rows": rows,
        "chunks_without_stored_payload": sum(
            r["n_chunks"] - r["chunks_with_stored_payload"] for r in rows
        ),
        "problems": problems,
        "verdict": "AUDIT-PASS" if not problems else "AUDIT-REFUSED",
    }


def twin_text(legr: LegR) -> str:
    """The committed twin: counts and sha256 only (no doc id, no text; LANE.09)."""
    m = legr.manifest
    lines = [
        f"LEGR-TWIN {SCHEMA} (TASKPLAN-XB2 XB2-B; counts and sha256 only)",
        f"manifest_sha256 {legr.manifest_sha256}",
        f"draw_block_sha256 {m['draw_block_sha256']}",
        f"seed {m['seed']}",
        f"frozen_at {m['frozen_at']}",
        f"store {json.dumps(m['store'], sort_keys=True)}",
        f"deployed_toml_sha256 {(m.get('deployed_toml') or {}).get('sha256')}",
        f"exclusions s0_draws sha256 {m['exclusions']['s0_draws']['sha256']} rows "
        f"{m['exclusions']['s0_draws']['rows']} distinct {m['exclusions']['s0_draws']['distinct_doc_ids']}",
        "exclusions controller_closed_list "
        + json.dumps(
            {k: v for k, v in m["exclusions"]["controller_closed_list"].items() if k != "path"},
            sort_keys=True,
        ),
        "reader_degradation_writes_neutralised "
        + json.dumps(m["reader"]["degradation_writes_neutralised"]),
        "fidelity " + json.dumps(m["fidelity"], sort_keys=True),
        "funnel " + json.dumps(m["counts"]["funnel"], sort_keys=True),
    ]
    for lang, v in m["counts"]["per_language"].items():
        lines.append(f"per_language {lang} " + json.dumps(v, sort_keys=True))
    lines.append(
        "document_language_x_chunk_language "
        + json.dumps(m["counts"]["document_language_x_chunk_language"], sort_keys=True)
    )
    for row in m["counts"]["per_document"]:
        lines.append("document " + json.dumps(row, sort_keys=True))
    lines.append(
        f"totals documents {m['counts']['documents']} chunks {m['counts']['chunks']} "
        f"batches {m['counts']['batches']}"
    )
    files_sha = LD.sha256_bytes(json.dumps(m["files"], sort_keys=True).encode("utf-8"))
    lines.append(f"files {len(m['files'])} files_map_sha256 {files_sha}")
    return "\n".join(lines) + "\n"
