"""Authored records → the committed surge pack (plan §2.1, W8-1 lane A).

Input: the draw's ``seeds.jsonl`` + one or more authoring lanes' items/refusals files (the shapes
are defined, for the lanes, in ``eval/packs/surge/rubric-authoring.md`` — this module is the other
half of that contract). Output: ``items.jsonl`` + ``manifest.json`` under ``--out-dir``.

What it does, and every step of it is a refusal rather than a repair:

1. joins each authored record to its seed by ``seed_id`` (an off-topic record has no seed and
   joins by ``item_slot``);
2. LOCATES each quote inside the seed chunk's text — exactly once, or the item is refused — and
   converts the local offset to a CANONICAL offset (``char_start + local``, the
   ``km.claims.grounding.to_canonical_span`` rule, imported);
3. verifies the converted span against ``<derived_root>/canon/<sha>.txt`` (``ground_claim``), so
   an item that would fail at load time never reaches the pack;
4. builds a :class:`surge.models.SurgeItem`, which enforces the strata/multi-doc shape and that
   every ``expected_facts`` regex matches ``expected_answer`` — a mismatch is a refusal here, not
   a warning later;
5. fills each cell with the first N ACCEPTED items in draw order (over-drawn spares become
   ``surplus``), and reports any cell that is SHORT (exit 5) rather than shipping a thin cell;
6. mints ``surge-NNNN`` ids in a stable order (cell key, then rank, then seed id);
6b. records, per evidence span, the ``alternate_doc_sha256`` of every OTHER manifest document
   whose canonical text carries the same quote verbatim (E10 finding 3) — a bounded one-pass scan
   over the derived canon root, no database;
7. writes the manifest — ``content_hash`` over the items file's raw bytes, the cell table counted
   by :func:`surge.loader.cell_table`, the rubric shas, the corpus-manifest sha, the census sha,
   the anchor-membership fractions and the probe summary — and then LOADS THE PACK BACK through
   :func:`surge.loader.load_surge_pack` before returning success.

A visual item's evidence keeps the CHUNK frame (``chunk_id`` + ``sha256(chunks.text)`` + the
chunk's own span): a visual chunk's text is the VLM transcription and does not occur in canon.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/surge/build_pack.py \\
        --seeds <draw>/seeds.jsonl --authored lane-*/items.jsonl --refusals lane-*/refusals.jsonl \\
        --census <draw>/census.json --out-dir eval/real/gold/surge \\
        --derived-root /srv/km/derived --corpus-manifest eval/real/corpus/manifest.json

Exit codes: 0 ok · 3 an input is unavailable · 5 a cell is short (the pack is still written) ·
6 the written pack does not load.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from km.claims.grounding import ground_claim, to_canonical_span
from km.common.spanmap import canon_paths, read_canon_file
from surge.draw import (
    FULL_CELLS,
    PILOT_CELLS,
    ZH_TRANCHE_CELLS,
    CellTableError,
    allocate_slots,
    check_cells,
)
from surge.loader import SurgeLoadError, cell_table, load_surge_pack
from surge.models import SURGE_LANGUAGES, SurgeItem

__all__ = [
    "CorpusManifestUnreadable",
    "alternates_for_items",
    "build_items",
    "cell_key_for",
    "manifest_shas",
    "rubric_sha",
    "table_diff",
]

PACK_VERSION = "0.1.0-pilot"


def rubric_sha(path: Path) -> str:
    """sha256 of a rubric file with its own ``rubric_sha256:`` line EXCLUDED.

    Recording a file's sha inside the file would otherwise change it; the rule is stated in the
    rubric's own header and this is its one implementation.
    """
    body = "".join(
        line
        for line in path.read_text(encoding="utf-8").splitlines(keepends=True)
        if not line.startswith("rubric_sha256:")
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_jsonl(paths: list[Path]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in paths:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except ValueError as exc:
                raise ValueError(f"{path}:{lineno}: not JSON: {exc}") from exc
    return out


class Refusal(Exception):
    """An authored record that cannot become an item. Carries the pre-registered reason."""

    def __init__(self, reason: str, detail: str) -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}")


def _canon(derived_root: Path, sha256: str, cache: dict[str, str | None]) -> str | None:
    if sha256 not in cache:
        canon_file, _ = canon_paths(derived_root, sha256)
        try:
            cache[sha256] = read_canon_file(canon_file)
        except OSError:
            cache[sha256] = None
    return cache[sha256]


def _evidence_for(
    record: dict[str, Any],
    seed: dict[str, Any],
    *,
    derived_root: Path,
    canon_cache: dict[str, str | None],
) -> list[dict[str, Any]]:
    chunks = {str(c["chunk_id"]): c for c in seed.get("chunks", [])}
    evidence: list[dict[str, Any]] = []
    for entry in record.get("evidence", []):
        chunk_id = str(entry.get("seed_chunk_id", ""))
        chunk = chunks.get(chunk_id)
        if chunk is None:
            raise Refusal(
                "quote_not_in_seed",
                f"evidence names chunk {chunk_id!r}, which is not in seed {seed['seed_id']}",
            )
        quote = entry.get("quote") or ""
        body = chunk.get("text") or ""
        occurrences = body.count(quote)
        if not quote or occurrences == 0:
            raise Refusal("quote_not_in_seed", f"quote is not a substring of chunk {chunk_id}")
        if occurrences > 1:
            raise Refusal(
                "quote_ambiguous_in_seed",
                f"quote occurs {occurrences} times in chunk {chunk_id} — it cannot be anchored",
            )
        local = body.index(quote)
        source_type = chunk.get("source_type")
        if not source_type:
            # `other` is the value that silently disables strata-gate, authority-tier and
            # citation_rollup_anchor machinery (OI-66 / D-IMPL-89) — never a default.
            raise Refusal(
                "seed_missing_source_type",
                f"chunk {chunk_id} carries no source_type; the manifest row is the authority and "
                f"defaulting to 'other' would silently disable the strata machinery",
            )
        span = {
            "doc_sha256": chunk["doc_sha256"],
            "doc": chunk["doc"],
            "doc_language": chunk["doc_language"],
            "source_type": source_type,
            "quote": quote,
        }
        if chunk.get("kind") == "visual":
            # The chunk frame (OI-341 / plan §2.1): identity is the chunk + sha256(chunks.text);
            # the recorded span stays the chunk's own, so the overlap rule still works.
            span.update(
                {
                    "char_start": int(chunk["char_start"]),
                    "char_end": int(chunk["char_end"]),
                    "frame": "chunk",
                    "chunk_id": chunk_id,
                    "chunk_text_sha256": chunk.get("chunk_text_sha256"),
                    "chunk_kind": "visual",
                }
            )
            evidence.append(span)
            continue
        char_start, char_end = to_canonical_span(
            int(chunk["char_start"]), local, local + len(quote)
        )
        canon = _canon(derived_root, str(chunk["doc_sha256"]), canon_cache)
        if canon is None:
            raise Refusal(
                "canon_unreadable",
                f"canonical text for {chunk['doc_sha256']} is not readable under {derived_root}",
            )
        if not ground_claim(canon, char_start, char_end, quote):
            raise Refusal(
                "quote_not_in_canon",
                f"the quote does not verify at canonical [{char_start}, {char_end}) of "
                f"{chunk['doc_sha256']} — the chunk's own span may be stale (re-ingest?)",
            )
        span.update({"char_start": char_start, "char_end": char_end, "frame": "canonical"})
        evidence.append(span)
    return evidence


def _item_payload(
    record: dict[str, Any], seed: dict[str, Any] | None, evidence: list[dict[str, Any]]
) -> dict[str, Any]:
    cell = (seed or {}).get("cell", {})
    answerable = bool(record.get("answerable", cell.get("answerable", True)))
    payload: dict[str, Any] = {
        "id": "surge-0000",  # replaced at minting
        "question": record.get("question") or "",
        "language": record.get("language") or cell.get("language"),
        "answerable": answerable,
        "expected_answer": record.get("expected_answer") or "",
        "seed_ids": [record["seed_id"]] if record.get("seed_id") else [],
        "authored_by": record.get("authored_by", "opus"),
    }
    if answerable:
        payload.update(
            {
                "multi_doc": len({e["doc_sha256"] for e in evidence}) > 1,
                "visual": any(e.get("frame") == "chunk" for e in evidence),
                "evidence": evidence,
                "expected_facts": record.get("expected_facts") or [],
                "facts_report_only": bool(record.get("facts_report_only", False)),
                "evidence_strata": _strata(
                    str(payload["language"]), [str(e["doc_language"]) for e in evidence]
                ),
            }
        )
    else:
        payload["unanswerable_kind"] = record.get("unanswerable_kind") or cell.get(
            "unanswerable_kind"
        )
    return payload


def cell_key_for(payload: dict[str, Any]) -> str:
    """The cell an ITEM actually belongs to, derived from what the lane quoted (F-2).

    The seed's cell key is a REQUEST; this is the answer. A `both` seed answered with one quote is
    a `same_language`/`other_language` single-doc item, and a record that changes `language` is an
    item of another language entirely — both used to be counted into the requested cell, which is
    the one step that enforces the pinned §2.2 table.
    """
    language = payload.get("language")
    if not payload.get("answerable", True):
        return f"{language}:unanswerable:{payload.get('unanswerable_kind')}"
    if payload.get("multi_doc"):
        seed_kind = "multi_doc"
    elif payload.get("visual"):
        seed_kind = "visual"
    else:
        seed_kind = "single_doc"
    return f"{language}:answerable:{payload.get('evidence_strata')}:{seed_kind}"


def _strata(language: str, evidence_languages: list[str]) -> str | None:
    langs = set(evidence_languages)
    if not langs:
        return None
    if langs == {language}:
        return "same_language"
    if language not in langs:
        return "other_language"
    return "both"


def build_items(
    authored: list[dict[str, Any]],
    seeds: list[dict[str, Any]],
    *,
    derived_root: Path,
    cells: dict[str, dict[str, int]],
    authoring_sha: str | None = None,
) -> tuple[list[SurgeItem], list[dict[str, Any]], dict[str, Any]]:
    """``(items, refusals, report)``. Pure apart from reading canon files."""
    check_cells(cells)
    by_seed = {str(s["seed_id"]): s for s in seeds}
    by_slot = {str(s["item_slot"]): s for s in seeds}
    canon_cache: dict[str, str | None] = {}
    refusals: list[dict[str, Any]] = []
    accepted: dict[str, list[tuple[int, str, dict[str, Any]]]] = defaultdict(list)

    for record in authored:
        seed = by_seed.get(str(record.get("seed_id"))) or by_slot.get(str(record.get("item_slot")))
        if seed is None:
            refusals.append(
                {
                    "seed_id": record.get("seed_id"),
                    "item_slot": record.get("item_slot"),
                    "reason": "unknown_seed",
                    "detail": "no seed with this seed_id / item_slot in the draw",
                }
            )
            continue
        try:
            evidence = _evidence_for(
                record, seed, derived_root=derived_root, canon_cache=canon_cache
            )
            payload = _item_payload(record, seed, evidence)
            # validated here (with a placeholder id) so a shape defect is a REFUSAL at build
            # time, never a load failure on a frozen pack; the real id is minted below.
            SurgeItem.model_validate({**payload, "id": "surge-0001"})
            built_key = cell_key_for(payload)
            if built_key != str(seed["cell"]["key"]):
                raise Refusal(
                    "cell_mismatch",
                    f"the item built from this record belongs to {built_key!r}, not to the cell "
                    f"it was drawn for ({seed['cell']['key']!r}) — a multi_doc seed answered with "
                    f"one quote is the rubric's not_genuinely_multi_doc, and a record that changes "
                    f"`language` is an item of another cell",
                )
        except Refusal as exc:
            refusals.append(
                {
                    "seed_id": seed["seed_id"],
                    "item_slot": seed["item_slot"],
                    "reason": exc.reason,
                    "detail": exc.detail,
                }
            )
            continue
        except ValidationError as exc:
            refusals.append(
                {
                    "seed_id": seed["seed_id"],
                    "item_slot": seed["item_slot"],
                    "reason": "item_shape",
                    "detail": str(exc).replace("\n", " ")[:600],
                }
            )
            continue
        cell_key = str(seed["cell"]["key"])
        accepted[cell_key].append((int(seed.get("rank", 0)), str(seed["seed_id"]), payload))

    # doc_counts is a PRESENCE map here, not a supply reading: `build_items` re-derives the slot
    # TARGETS from the table and never draws, so every surge language is declared present (the draw
    # itself is where a missing evidence language is a refusal). Read from SURGE_LANGUAGES so a
    # widening (zh, W8-4 row 4d) cannot leave this tuple behind.
    slots = allocate_slots(cells, doc_counts={code: 1 for code in SURGE_LANGUAGES})
    targets: dict[str, int] = defaultdict(int)
    for slot in slots:
        targets[slot.cell_key] += 1

    items: list[SurgeItem] = []
    surplus: list[str] = []
    short: dict[str, dict[str, int]] = {}
    minted = 0
    for cell_key in sorted(set(accepted) | set(targets)):
        ordered = sorted(accepted.get(cell_key, []), key=lambda row: (row[0], row[1]))
        target = targets.get(cell_key, 0)
        for i, (_rank, seed_id, payload) in enumerate(ordered):
            if i >= target:
                surplus.append(seed_id)
                continue
            minted += 1
            items.append(
                SurgeItem.model_validate(
                    {**payload, "id": f"surge-{minted:04d}", "rubric_sha": authoring_sha}
                )
            )
        if len(ordered) < target:
            short[cell_key] = {"target": target, "accepted": len(ordered)}
    report = {
        "authored_records": len(authored),
        "items": len(items),
        "refusals": len(refusals),
        "refusals_by_reason": dict(
            sorted(
                {
                    r["reason"]: sum(1 for x in refusals if x["reason"] == r["reason"])
                    for r in refusals
                }.items()
            )
        ),
        "surplus_seeds": surplus,
        "short_cells": short,
        "refusal_rate": round(len(refusals) / max(len(authored), 1), 4),
    }
    return items, refusals, report


class CorpusManifestUnreadable(RuntimeError):
    """A CONFIGURED corpus manifest that cannot be read is a refusal, never an empty reading.

    CLAUDE.md (OI-66 / D-IMPL-89): "a configured but unreadable/invalid manifest RAISES". E10
    minor 6: this returned ``[]`` and the build went on to ship every evidence span with an
    empty ``alternate_doc_sha256`` — a field the pack's own docstring calls a measured reading,
    and the field ``citecheck`` reads as "no twin of this document exists". The deliberate way
    to build without the scan is ``--no-alternates``, which RECORDS the omission.
    """


def manifest_shas(corpus_manifest: Path | None) -> list[str]:
    """Every document sha256 in the corpus RUN manifest — the scan's bound (E10 finding 3).

    The manifest is the source_type authority (OI-66 / D-IMPL-89) and the active document set;
    scanning the whole derived root instead would read files of documents no longer in the corpus.

    ``None`` (no manifest configured at all) is the only empty reading this returns; an
    unreadable file, invalid JSON and a manifest carrying no ``sha256`` row each raise
    :class:`CorpusManifestUnreadable`.
    """
    if corpus_manifest is None:
        return []
    try:
        raw = corpus_manifest.read_text(encoding="utf-8")
    except OSError as exc:
        raise CorpusManifestUnreadable(
            f"corpus manifest unreadable ({corpus_manifest}): {exc}"
        ) from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise CorpusManifestUnreadable(
            f"corpus manifest is not valid JSON ({corpus_manifest}): {exc}"
        ) from exc
    rows = data.get("files") or data.get("documents") or [] if isinstance(data, dict) else []
    shas = sorted({str(r["sha256"]) for r in rows if isinstance(r, dict) and r.get("sha256")})
    if not shas:
        raise CorpusManifestUnreadable(
            f"corpus manifest {corpus_manifest} carries no sha256 row — the twin scan would "
            "read nothing and every alternate_doc_sha256 would ship empty"
        )
    return shas


def alternates_for_items(
    items: list[SurgeItem],
    *,
    derived_root: Path,
    doc_shas: list[str],
) -> dict[str, int]:
    """Fill every evidence span's ``alternate_doc_sha256`` — the corpus's byte-identical TWINS.

    E10 finding 3: this corpus repeats whole paragraphs across documents (the synthetic
    corpus-prep families), so a correct, fully-cited answer drawn from a sibling document would
    mint ``retrieval_miss`` — a class reading "retrieval flaw" that was moved by pack authorship
    rather than by retrieval. The twins are recorded ON THE PACK so ``citecheck`` can credit such
    a cite deterministically.

    A bounded ONE-PASS scan over ``<derived_root>/canon/<sha>.txt`` for the manifest's shas: each
    canonical text is read once, matched against every authored quote, and released. No database.
    Returns ``{item id: twin spans found}``, and mutates the items in place.
    """
    quotes: list[tuple[SurgeItem, Any, str]] = [
        (item, ev, ev.quote) for item in items for ev in item.evidence if ev.frame == "canonical"
    ]
    for _item, ev, _quote in quotes:
        ev.alternate_doc_sha256 = []
    found: dict[str, int] = {}
    for sha in doc_shas:
        candidates = [(item, ev, q) for item, ev, q in quotes if ev.doc_sha256 != sha]
        if not candidates:
            continue
        canon_file, _ = canon_paths(derived_root, sha)
        try:
            canon = read_canon_file(canon_file)
        except OSError:
            continue
        for item, ev, quote in candidates:
            if quote in canon:
                ev.alternate_doc_sha256 = sorted({*ev.alternate_doc_sha256, sha})
                found[item.id] = found.get(item.id, 0) + 1
    return found


def table_diff(counted: dict[str, Any], pinned: dict[str, dict[str, int]]) -> list[str]:
    """Per-language lines where the COUNTED cell table differs from the pinned §2.2 table."""
    lines: list[str] = []
    by_language = counted.get("by_language", {})
    for language in sorted(set(by_language) | set(pinned)):
        row = pinned.get(language, {})
        got = by_language.get(language, {})
        want_total = row.get("total", 0)
        got_total = got.get("total", 0)
        parts = []
        if want_total != got_total:
            parts.append(f"total {got_total} vs {want_total}")
        for stratum in ("same_language", "other_language", "both"):
            if got.get("answerable", {}).get(stratum, 0) != row.get(stratum, 0):
                parts.append(
                    f"{stratum} {got.get('answerable', {}).get(stratum, 0)} vs {row.get(stratum, 0)}"
                )
        for kind in ("topic_adjacent", "off_topic"):
            if got.get("unanswerable", {}).get(kind, 0) != row.get(kind, 0):
                parts.append(
                    f"{kind} {got.get('unanswerable', {}).get(kind, 0)} vs {row.get(kind, 0)}"
                )
        for key in ("multi_doc", "visual"):
            if got.get(key, 0) != row.get(key, 0):
                parts.append(f"{key} {got.get(key, 0)} vs {row.get(key, 0)}")
        if parts:
            lines.append(f"CELL TABLE {language}: counted vs pinned — {', '.join(parts)}")
    return lines


def _anchor_membership(items: list[SurgeItem], corpus_manifest: Path | None) -> dict[str, Any]:
    anchors = sorted({e.doc for i in items for e in i.evidence})
    present = 0
    paths: set[str] = set()
    if corpus_manifest is not None:
        try:
            data = json.loads(corpus_manifest.read_text(encoding="utf-8"))
            paths = {
                str(e.get("path"))
                for e in (data.get("files") or data.get("documents") or [])
                if isinstance(e, dict)
            }
        except (OSError, ValueError):
            paths = set()
        present = sum(1 for a in anchors if a in paths)
    return {
        "anchor_documents": len(anchors),
        "present_in_corpus_manifest": present,
        "membership_fraction": round(present / len(anchors), 4) if anchors else None,
        "corpus_manifest": str(corpus_manifest) if corpus_manifest else None,
    }


def write_pack(
    items: list[SurgeItem],
    out_dir: Path,
    *,
    rubric_authoring: Path,
    rubric_grader: Path | None,
    corpus_manifest: Path | None,
    census: Path | None,
    probe_summary: dict[str, Any],
    alternates: str = "scanned",
    version: str = PACK_VERSION,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    items_path = out_dir / "items.jsonl"
    body = "".join(item.model_dump_json(exclude_none=False) + "\n" for item in items).encode(
        "utf-8"
    )
    items_path.write_bytes(body)
    manifest = {
        "suite": "surge",
        "version": version,
        "provenance": "real",
        "gold_frame": "canonical",
        "content_hash": hashlib.sha256(body).hexdigest(),
        "item_count": len(items),
        "cells": cell_table(items),
        # a full UTC timestamp, not a date: the --full budget gate requires a registered_utc that
        # POST-DATES this, and a date let a same-day registration pass (F-9)
        "created": datetime.now(UTC).isoformat(),
        "rubric_authoring_sha": rubric_sha(rubric_authoring),
        "rubric_grader_sha": rubric_sha(rubric_grader) if rubric_grader else None,
        "corpus_manifest_sha256": _sha256_file(corpus_manifest) if corpus_manifest else None,
        "census_sha256": _sha256_file(census) if census else None,
        "anchor_membership": _anchor_membership(items, corpus_manifest),
        # E10 minor 6: "scanned" or "skipped" — whether the byte-identical TWIN scan was taken.
        # An empty alternate_doc_sha256 under "skipped" is an OMISSION, not a measured "no twin".
        "alternates": alternates,
        "probe_summary": probe_summary,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0911
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--seeds", type=Path, required=True)
    ap.add_argument("--authored", type=Path, nargs="+", required=True)
    ap.add_argument("--refusals", type=Path, nargs="*", default=[])
    ap.add_argument("--out-dir", type=Path, default=Path("eval/real/gold/surge"))
    ap.add_argument("--derived-root", type=Path, default=Path("/srv/km/derived"))
    ap.add_argument("--rubric", type=Path, default=Path("eval/packs/surge/rubric-authoring.md"))
    ap.add_argument("--grader-rubric", type=Path, default=None)
    ap.add_argument("--corpus-manifest", type=Path, default=Path("eval/real/corpus/manifest.json"))
    ap.add_argument("--census", type=Path, default=None)
    ap.add_argument("--probe-summary", type=Path, default=None)
    ap.add_argument(
        "--cells",
        choices=("pilot", "full", "zh-tranche"),
        default="pilot",
        help=(
            "which cell table the authored records are minted against. 'zh-tranche' is the W8-4 "
            "row-4d table (a SEPARATE pack under eval/real/gold/surge-zh/, report-only); it is "
            "never combined with pilot/full"
        ),
    )
    ap.add_argument(
        "--no-alternates",
        action="store_true",
        help="skip the byte-identical TWIN scan (E10 finding 3). The scan reads one canonical "
        "text per manifest document once; skipping it leaves every alternate_doc_sha256 empty, "
        "which citecheck then reads as 'no twin exists'",
    )
    ap.add_argument("--version", default=PACK_VERSION)
    args = ap.parse_args(argv)

    try:
        seeds = _read_jsonl([args.seeds])
        authored = _read_jsonl(list(args.authored))
        lane_refusals = _read_jsonl(list(args.refusals)) if args.refusals else []
    except (OSError, ValueError) as exc:
        print(f"input unavailable: {exc}", file=sys.stderr)
        return 3

    cells = {"full": FULL_CELLS, "zh-tranche": ZH_TRANCHE_CELLS}.get(args.cells, PILOT_CELLS)
    try:
        items, refusals, report = build_items(
            authored,
            seeds,
            derived_root=args.derived_root,
            cells=cells,
            authoring_sha=rubric_sha(args.rubric),
        )
    except CellTableError as exc:  # F-14: exit 4 like draw.py, never a traceback
        print(f"cell table refused: {exc}", file=sys.stderr)
        return 4
    except OSError as exc:
        print(f"rubric unavailable: {exc}", file=sys.stderr)
        return 3
    alternates = "skipped" if args.no_alternates else "scanned"
    if args.no_alternates:
        report["alternate_scan"] = {"alternates": "skipped", "reason": "--no-alternates"}
        print(
            "twin scan SKIPPED (--no-alternates): every alternate_doc_sha256 ships empty and "
            "citecheck will read 'no twin' on every item — recorded as alternates: skipped"
        )
    else:
        try:
            if args.corpus_manifest is None:
                raise CorpusManifestUnreadable(
                    "no --corpus-manifest given: the twin (alternate_doc_sha256) scan has no "
                    "document set to scan — pass --corpus-manifest, or --no-alternates to "
                    "record the omission deliberately"
                )
            shas = manifest_shas(args.corpus_manifest)
        except CorpusManifestUnreadable as exc:
            print(f"corpus manifest refused: {exc}", file=sys.stderr)
            return 3
        twins = alternates_for_items(items, derived_root=args.derived_root, doc_shas=shas)
        report["alternate_scan"] = {
            "alternates": "scanned",
            "documents_scanned": len(shas),
            "spans_with_twins": sum(twins.values()),
            "items_with_twins": sorted(twins),
        }
        print(
            f"twin scan: {len(shas)} document(s) scanned, "
            f"{sum(twins.values())} evidence span(s) carry a byte-identical twin"
        )

    probe_summary: dict[str, Any] = {}
    if args.probe_summary and args.probe_summary.exists():
        probe_summary = json.loads(args.probe_summary.read_text(encoding="utf-8"))

    manifest = write_pack(
        items,
        args.out_dir,
        rubric_authoring=args.rubric,
        rubric_grader=args.grader_rubric,
        corpus_manifest=args.corpus_manifest,
        census=args.census,
        probe_summary=probe_summary,
        alternates=alternates,
        version=args.version,
    )
    report["lane_refusals"] = len(lane_refusals)
    (args.out_dir / "build-report.json").write_text(
        json.dumps({**report, "builder_refusals": refusals}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"wrote {manifest['item_count']} items -> {args.out_dir} "
        f"(refused {report['refusals']}, surplus {len(report['surplus_seeds'])})"
    )
    # F-2: the COUNTED table beside the pinned one, so a leak between cells is visible even when
    # every cell reports full.
    for line in table_diff(manifest["cells"], cells):
        print(line, file=sys.stderr)
    try:
        load_surge_pack(args.out_dir, derived_root=args.derived_root)
    except SurgeLoadError as exc:
        print(f"THE WRITTEN PACK DOES NOT LOAD: {exc}", file=sys.stderr)
        return 6
    if report["short_cells"]:
        for cell_key, counts in sorted(report["short_cells"].items()):
            print(
                f"SHORT: {cell_key} has {counts['accepted']} of {counts['target']} items",
                file=sys.stderr,
            )
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
