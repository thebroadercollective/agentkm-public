"""``km-eval gold`` — annotation-workflow tooling (Wave 6a, Task B6; addendum M28).

A minimal-but-complete annotator loop over the gold sets that
:mod:`km.evalx.goldset` defines:

- **template-emit** — writes a per-suite JSONL annotation template (the blank,
  model-valid item shape from :func:`km.evalx.runner.template_text`) under a
  target directory; the span-judgment **retrieval** suite additionally gets a
  spreadsheet/CSV template, since its ``{query, lang, judgments:[…]}`` shape is
  naturally tabular. The deeply-nested suites (extraction/contradiction, whose
  items carry claim/entity/relation arrays) stay JSONL-only.
- **convert** — turns a filled annotation file (JSONL, or CSV for retrieval)
  into a loader-clean suite gold set: it schema-validates every item, writes the
  suite's canonical ``*.jsonl`` data file, then writes ``manifest.json`` whose
  ``content_hash`` is exactly :func:`km.evalx.goldset.compute_content_hash` of
  the written suite dir — so ``load_suite`` (which recomputes and compares that
  hash) accepts the result. ``convert`` finishes by calling ``load_suite`` so a
  converted gold is guaranteed loader-clean before it is announced.
- **validate** — schema/format-validates an annotation file WITHOUT writing;
  a malformed annotation is rejected with a clear, located error.

Added Wave 6b (Task T2/1E, OI-33) — build AHEAD of the real corpus, validated
against synthetic fixtures; the real draw/mine/annotate runs happen in Phase 2:

- **double-annotate** / **reconcile** — draws a deterministic ~20% (CLI
  ``--fraction``, ratified default per R2 mandate) blind-annotation sample from a loaded suite (via
  :func:`km.evalx.adapters.strip_gold`, so the second annotator never sees gold
  labels — mirrors Wave-1 Task 16's process), then reconciles a filled-in
  secondary annotation file against the primary gold: inter-annotator agreement
  reuses :func:`km.evalx.scoring.extraction.score_extraction`'s claim-level P/R/F1
  for the extraction suite (the exact Task-16 method) and a generic annotated-
  field exact-match fraction for the rest, and writes the manifest ``annotation``
  block (``double_annotated``/``agreement_*``/``adjudicated``). The design's R2
  recommendation (a ``>=20%`` sample of POSITIVES specifically for real
  contradiction gold) is a documented CLI-usage note, not a separate code path —
  callers pre-filter the positives before sampling and pass that fraction.
- **stratified-draw** — M28-5: a stratified sample of pre-gold CANDIDATE dicts
  (a corpus-manifest scan, a :func:`mine_tensions` candidate pool, or a fixture
  list) by :data:`km.evalx.goldset.STRATUM_FIELDS`, reporting
  :func:`km.evalx.runner.volume_floor_violations` against the drawn subset.
- **mine-tensions** — the design doc's (``docs/plans/wave-6b-real-gold-design.md``
  §4) three-arm candidate generation over a pilot claim-store snapshot: arm (a)
  engine-proposed, arm (b) engine-blocked-but-unfired, arm (c) the
  ENGINE-INDEPENDENT recall arm (SQL-style clustering by canonical
  entity/attribute token + a unit/regex conflict sweep + an optional LLM
  "find two statements that disagree" sub-pass on the phase-resolved generation
  endpoint, :func:`km.common.config.generate_model`). Every arm
  reuses the deployed engine's OWN pure classification helpers
  (:mod:`km.claims.contradict`'s ``_group_by``/``_primary``/``_structured_ttype``,
  :mod:`km.claims.modality_matrix`'s ``classify_pair``) so the type stays derived
  (design D6) and Phase-2 wiring to a real claim-store dump needs no new logic.
  This is candidate generation ONLY — nothing here is auto-accepted as gold.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import tempfile
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime
from itertools import combinations
from pathlib import Path
from typing import Protocol

import click
from pydantic import BaseModel, ValidationError

from km.claims.modality_matrix import classify_pair
from km.claims.si_units import si_recompute
from km.common.config import REPO_ROOT, generate_model
from km.common.jsonl import jsonl_lines
from km.evalx import runner
from km.evalx.adapters import ExtractionPrediction, strip_gold
from km.evalx.goldset import (
    _ITEM_MODELS,
    STRATUM_FIELDS,
    ContradictionPair,
    ExtractionPassage,
    GoldClaim,
    GoldItem,
    GoldSuite,
    GoldValidationError,
    SuiteManifest,
    load_suite,
)
from km.evalx.goldset import SUITES as GOLD_SUITES
from km.evalx.goldset import anomaly_id as _anomaly_id
from km.evalx.goldset import serialize_stratum as _serialize_stratum
from km.evalx.scoring.extraction import score_extraction

__all__ = [
    "DATA_FILENAME",
    "SPREADSHEET_SUITES",
    "convert",
    "double_annotate",
    "emit_templates",
    "gold",
    "mine_tensions",
    "read_annotations",
    "reconcile",
    "sample_double_annotation_ids",
    "score_agreement",
    "stratified_draw",
    "stratified_draw_floor_violations",
    "validate_annotations",
    "write_annotation_block",
]

#: Canonical data-file name each suite's gold lives in (matches what ships under
#: ``eval/gold/<suite>/`` and what ``load_suite`` discovers — any ``*.jsonl``).
DATA_FILENAME: dict[str, str] = {
    "extraction": "passages.jsonl",
    "resolution": "pairs.jsonl",
    "contradiction": "pairs.jsonl",
    "retrieval": "queries.jsonl",
    "task": "questions.jsonl",
    "ocr": "pages.jsonl",
}

#: Suites whose item shape is flat enough for a spreadsheet/CSV round-trip.
SPREADSHEET_SUITES: frozenset[str] = frozenset({"retrieval"})

#: CSV column order for the retrieval span-judgment spreadsheet (one row per
#: judgment; rows sharing an ``id`` fold into that query's ``judgments`` list).
_RETRIEVAL_CSV_COLUMNS = (
    "id",
    "query",
    "language",
    "pair",
    "doc",
    "char_start",
    "char_end",
    "grade",
)
_RETRIEVAL_CSV_INT_COLUMNS = ("char_start", "char_end", "grade")


# ---------------------------------------------------------------------------
# template-emit
# ---------------------------------------------------------------------------


def _retrieval_csv_template() -> str:
    """Header + one placeholder row for the retrieval span-judgment spreadsheet."""
    lines = [
        ",".join(_RETRIEVAL_CSV_COLUMNS),
        "ret-0001,<query text>,en,en-en,docs/<path>.md,0,1,3",
    ]
    return "\n".join(lines) + "\n"


def emit_templates(out_dir: Path, suites: Iterable[str]) -> list[Path]:
    """Write per-suite annotation templates under ``out_dir``; return the paths written.

    Every suite gets ``<suite>.template.jsonl`` (one blank, model-valid item plus
    a comment header from :func:`runner.template_text`). Retrieval additionally
    gets ``retrieval.template.csv``.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for suite in suites:
        if suite not in GOLD_SUITES:
            raise GoldValidationError([f"unknown suite {suite!r}"])
        jsonl = out_dir / f"{suite}.template.jsonl"
        jsonl.write_text(runner.template_text(suite), encoding="utf-8")
        written.append(jsonl)
        if suite in SPREADSHEET_SUITES:
            csv_path = out_dir / f"{suite}.template.csv"
            csv_path.write_text(_retrieval_csv_template(), encoding="utf-8")
            written.append(csv_path)
    return written


# ---------------------------------------------------------------------------
# read annotations (JSONL / CSV) → payload dicts
# ---------------------------------------------------------------------------


def _read_jsonl(path: Path) -> list[dict]:
    payloads: list[dict] = []
    violations: list[str] = []
    for lineno, line in enumerate(jsonl_lines(path.read_text(encoding="utf-8")), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError as exc:
            violations.append(f"{path.name}:{lineno}: invalid JSON: {exc}")
            continue
        if not isinstance(payload, dict):
            violations.append(
                f"{path.name}:{lineno}: expected a JSON object, got {type(payload).__name__}"
            )
            continue
        payloads.append(payload)
    if violations:
        raise GoldValidationError(violations)
    return payloads


def _read_retrieval_csv(path: Path) -> list[dict]:
    """Fold judgment rows into ``RetrievalQuery`` payloads (one per distinct id)."""
    violations: list[str] = []
    order: list[str] = []
    by_id: dict[str, dict] = {}
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in _RETRIEVAL_CSV_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise GoldValidationError(
                [f"{path.name}: CSV header missing column(s): {', '.join(missing)}"]
            )
        for rowno, row in enumerate(reader, start=2):  # header is line 1
            qid = (row.get("id") or "").strip()
            if not qid or qid.startswith("#"):
                continue
            judgment: dict[str, object] = {"doc": (row.get("doc") or "").strip()}
            for col in _RETRIEVAL_CSV_INT_COLUMNS:
                raw = (row.get(col) or "").strip()
                try:
                    judgment[col] = int(raw)
                except ValueError:
                    violations.append(
                        f"{path.name}:{rowno}: column {col!r} = {raw!r} is not an integer"
                    )
                    judgment[col] = raw
            query = (row.get("query") or "").strip()
            language = (row.get("language") or "").strip()
            pair = (row.get("pair") or "").strip()
            if qid not in by_id:
                order.append(qid)
                by_id[qid] = {
                    "id": qid,
                    "query": query,
                    "language": language,
                    "pair": pair,
                    "judgments": [],
                }
            else:
                # Rows sharing an id fold into one query; their query/language/pair
                # columns must agree with the first-seen row. A silent drop here would
                # mask an annotator inconsistency (e.g. a typo fix applied to only one
                # of several rows for the same id).
                first = by_id[qid]
                for col, value in (
                    ("query", query),
                    ("language", language),
                    ("pair", pair),
                ):
                    if value != first[col]:
                        violations.append(
                            f"{path.name}:{rowno}: id {qid!r} column {col!r} = {value!r} "
                            f"disagrees with first-seen {first[col]!r}"
                        )
            by_id[qid]["judgments"].append(judgment)
    if violations:
        raise GoldValidationError(violations)
    return [by_id[qid] for qid in order]


def read_annotations(suite: str, input_path: Path) -> list[dict]:
    """Parse an annotation file into raw payload dicts (no schema validation yet).

    JSONL for every suite; ``.csv`` only for the spreadsheet-shaped suites. Raises
    :class:`GoldValidationError` on a malformed/unsupported file with a located
    message.
    """
    if suite not in GOLD_SUITES:
        raise GoldValidationError([f"unknown suite {suite!r}"])
    input_path = Path(input_path)
    if not input_path.is_file():
        raise GoldValidationError([f"annotation file not found: {input_path}"])
    suffix = input_path.suffix.lower()
    if suffix == ".csv":
        if suite not in SPREADSHEET_SUITES:
            raise GoldValidationError(
                [
                    f"{suite}: CSV/spreadsheet input is only supported for "
                    f"{sorted(SPREADSHEET_SUITES)} (nested item shape); use JSONL"
                ]
            )
        return _read_retrieval_csv(input_path)
    return _read_jsonl(input_path)


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------


def _summarize(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}" for err in exc.errors()
    )


def validate_annotations(suite: str, payloads: list[dict]) -> list[dict]:
    """Schema/format-validate every payload against the suite's item model.

    Returns the payloads unchanged when all pass; raises
    :class:`GoldValidationError` (one located violation per bad item) otherwise.
    """
    model: type[BaseModel] = _ITEM_MODELS[suite]
    violations: list[str] = []
    for i, payload in enumerate(payloads):
        item_id = payload.get("id", "<no id>") if isinstance(payload, dict) else "<no id>"
        try:
            model.model_validate(payload)
        except ValidationError as exc:
            violations.append(f"item {i + 1} (id={item_id}): {_summarize(exc)}")
    if violations:
        raise GoldValidationError(violations)
    return payloads


# ---------------------------------------------------------------------------
# convert → suite gold (+ content-hashed manifest)
# ---------------------------------------------------------------------------


def convert(
    suite: str,
    input_path: Path,
    gold_root: Path,
    *,
    version: str = "1.0.0-draft",
    provenance: str = "real",
    created: str | None = None,
    corpus_root: Path | None = None,
) -> GoldSuite:
    """Convert a filled annotation file into a loader-clean suite gold set.

    Reads + schema-validates the annotations, writes the suite's canonical data
    file plus a ``manifest.json`` whose derived fields (``content_hash``,
    ``item_count``, ``strata_counts``) are recomputed from disk via the same
    helpers ``load_suite``/``km-eval hash`` use, then loads the result to prove
    it is clean. Nothing is written if validation fails.
    """
    if suite not in GOLD_SUITES:
        raise GoldValidationError([f"unknown suite {suite!r}"])
    payloads = read_annotations(suite, input_path)
    validate_annotations(suite, payloads)  # raises before any write on malformed input

    data_name = DATA_FILENAME[suite]
    gold_root = Path(gold_root)
    gold_root.mkdir(parents=True, exist_ok=True)

    # Stage the whole write (data file + manifest) under a temp gold root on the
    # SAME filesystem as ``gold_root`` (so the final move is an atomic ``os.replace``),
    # run the full loader validation against the staging copy, and only publish into
    # the real ``suite_dir`` once it is proven loader-clean. This keeps the docstring's
    # "Nothing is written if validation fails" true even for the SEMANTIC invariants
    # (span validity, grounding, grade floor) that only ``load_suite`` checks — a prior
    # valid suite is never clobbered by a single bad annotation.
    suite_dir = gold_root / suite
    staging_root = Path(tempfile.mkdtemp(dir=gold_root, prefix=".convert-tmp-"))
    try:
        # Mirror any pre-existing suite dir into staging first (e.g. ocr ``images/``,
        # which fold into the content hash) so the staged copy is a faithful preview of
        # the published dir, then overwrite the data file + manifest with the new content.
        staging_suite_dir = staging_root / suite
        if suite_dir.exists():
            shutil.copytree(suite_dir, staging_suite_dir)
        else:
            staging_suite_dir.mkdir(parents=True)
        (staging_suite_dir / data_name).write_text(
            "\n".join(json.dumps(p, ensure_ascii=False) for p in payloads) + "\n",
            encoding="utf-8",
        )

        computed = runner._recompute_manifest_fields(staging_suite_dir, suite)
        manifest = {
            "suite": suite,
            "version": version,
            "provenance": provenance,
            "content_hash": computed["content_hash"],
            "item_count": computed["item_count"],
            "strata_counts": computed["strata_counts"],
            "annotation": {},
            "created": created or datetime.now(UTC).date().isoformat(),
        }
        (staging_suite_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        # Prove the staged gold is loader-clean (recomputes + compares the hash, runs
        # the per-suite semantic validators). Raises GoldValidationError on any residual
        # problem — e.g. an extraction grounding-invariant miss — with nothing yet
        # written to the real suite dir. ``corpus_root`` is resolved independently of the
        # staging location, so the semantic checks see the real corpus.
        gold_suite = load_suite(staging_root, suite, corpus_root=corpus_root)

        # Validation passed: atomically publish the staged files into the real suite dir.
        # Everything else in staging is a byte-identical copy of what is already there, so
        # only the changed data file + manifest need to move.
        suite_dir.mkdir(parents=True, exist_ok=True)
        os.replace(staging_suite_dir / data_name, suite_dir / data_name)
        os.replace(staging_suite_dir / "manifest.json", suite_dir / "manifest.json")
        return gold_suite
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


# ---------------------------------------------------------------------------
# double-annotation sampler + reconcile (Wave 6b Task T2/1E, OI-33)
# ---------------------------------------------------------------------------

#: Fields DERIVED (not annotator-transcribed) per suite — excluded from the generic
#: field-agreement comparison. Contradiction's ``expected`` is a pure function of
#: ``classify_pair`` over the transcribed inputs (design D6): two annotators who
#: transcribe identical inputs always agree on the derived type, so a real
#: disagreement never shows up there — comparing it would silently inflate
#: agreement instead of measuring what the annotators actually did independently.
_AGREEMENT_EXCLUDED_FIELDS: dict[str, frozenset[str]] = {
    "contradiction": frozenset({"expected"}),
}

#: In-vocabulary sentinel for the blanked ``modality`` field (T2 review Fix 1). It is a
#: required ``Literal`` — it cannot be blanked to ``""``/``None`` like a plain str/dict
#: field — so, mirroring :data:`km.evalx.adapters._GOLD_LABEL_BLANKS`'s sentinel
#: convention, it gets a fixed, documented in-vocabulary placeholder the second
#: annotator is expected to overwrite. ``"observation"`` is the broadest/most neutral
#: modality value.
_REANNOTATION_MODALITY_SENTINEL = "observation"


def _blank_claim_for_reannotation(claim: GoldClaim) -> GoldClaim:
    """Blank a :class:`GoldClaim`'s structured TRANSCRIPTION fields for blind
    double-annotation (T2 review Fix 1, CRITICAL).

    ``entity_surface``/``attribute_surface``/``value_raw``/``value_norm``/
    ``modality``/``polarity``/``scope``/``source_confidence`` are exactly what the
    adjudication SOP (``docs/plans/wave-6b-real-gold-design.md`` §5 step 2) requires
    the second annotator to independently RE-DERIVE from the raw source span — never
    read off the primary annotator's output. ``claim.span`` (the raw quote +
    char_start/char_end) is left UNCHANGED: it is the source-span reference the
    second annotator transcribes FROM, not an answer. Required ``Literal`` fields
    that cannot be blanked to an empty/``None`` value get documented in-vocabulary
    sentinels (mirrors :data:`km.evalx.adapters._GOLD_LABEL_BLANKS`): ``modality``
    uses :data:`_REANNOTATION_MODALITY_SENTINEL`; ``polarity``/``source_confidence``
    are reset to their own pydantic defaults (``"affirms"``/``"asserted"``).
    """
    return claim.model_copy(
        update={
            "entity_surface": "",
            "attribute_surface": "",
            "value_raw": "",
            "value_norm": None,
            "modality": _REANNOTATION_MODALITY_SENTINEL,
            "polarity": "affirms",
            "scope": {},
            "source_confidence": "asserted",
        }
    )


def _blank_for_reannotation(suite: str, item: GoldItem) -> GoldItem:
    """Blank a gold item for a genuinely BLIND double-annotation sample.

    This is DELIBERATELY separate from :func:`km.evalx.adapters.strip_gold` (T2
    review Fix 1): ``strip_gold``'s purpose is to hide the gold LABEL from a live
    eval-scoring adapter, so its per-suite blanks are pinned to what each suite's
    prediction model actually needs (e.g. contradiction only needs
    ``expected``/``anomaly_id`` blanked — a live adapter is handed the claim inputs
    on purpose, since ``classify(pair)`` reads them). Double-annotation's purpose
    differs: the second annotator must re-derive the annotated INPUTS themselves
    from the raw source, not just avoid seeing the derived judgment — extending
    ``strip_gold`` to also blank claim-transcription fields would silently change
    what live contradiction adapters are handed (they need entity/attribute/value to
    classify), which is exactly the eval-adapter regression this fix must not cause.

    For every suite EXCEPT contradiction, the existing gold-label blank
    (:func:`strip_gold`) already blanks the WHOLE annotated output (e.g. extraction's
    ``entities``/``relations``/``claims`` all go to ``[]``; resolution's ``label``
    sentinel leaves only the pre-existing mention/context INPUT visible) — there is no
    partially-retained transcription to leak, so this delegates unchanged. Only
    contradiction's ``ContradictionClaimRef`` bundles the raw span reference AND the
    primary's structured transcription in one object, so it alone needs a dedicated
    per-field blank (:func:`_blank_claim_for_reannotation`) on top of the pair-level
    ``expected``/``anomaly_id`` blank ``strip_gold`` already applies.
    """
    if suite != "contradiction":
        return strip_gold(suite, item)
    assert isinstance(item, ContradictionPair)  # noqa: S101 - internal invariant, not user input
    blanked_a = item.a.model_copy(update={"claim": _blank_claim_for_reannotation(item.a.claim)})
    blanked_b = item.b.model_copy(update={"claim": _blank_claim_for_reannotation(item.b.claim)})
    return item.model_copy(
        update={"a": blanked_a, "b": blanked_b, "expected": "none", "anomaly_id": None}
    )


def sample_double_annotation_ids(item_ids: Sequence[str], fraction: float = 0.20) -> list[str]:
    """Deterministic, seed-free ``fraction`` sample of ``item_ids`` (M28, Task 16 pattern).

    ``k = round(len(item_ids) * fraction)`` ids are drawn, evenly spaced over the
    (caller-supplied) id order — mirrors the Wave-1 Task 16 sample's "ids stride by
    10" convention, generalized to an arbitrary fraction with no RNG/seed to manage.
    The default 0.20 (20%) is the ratified R2 mandate for blind double-annotation.
    Returns ``[]`` for ``k <= 0``; the full input (deduped, sorted-index order) when
    ``k >= len(item_ids)``.
    """
    ids = list(item_ids)
    n = len(ids)
    k = round(n * fraction)
    if k <= 0 or n == 0:
        return []
    if k >= n:
        return ids
    step = n / k
    idxs: list[int] = sorted({int(i * step) for i in range(k)})
    # rounding can undershoot k by a couple of indices when step isn't integral;
    # top up deterministically from the tail (highest index first) so the result
    # is always exactly k and reproducible.
    i = n - 1
    while len(idxs) < k and i >= 0:
        if i not in idxs:
            idxs.append(i)
        i -= 1
    idxs = sorted(idxs)[:k]
    return [ids[i] for i in idxs]


def _extraction_agreement(primary: list[dict], secondary: list[dict]) -> dict[str, float]:
    """Claim-level P/R/F1 agreement via :func:`score_extraction` — annotator-B-as-
    prediction against the primary gold (the exact Wave-1 Task 16 method)."""
    gold_items = [ExtractionPassage.model_validate(p) for p in primary]
    preds = {
        s["id"]: ExtractionPrediction(
            entities=s.get("entities", []),
            relations=s.get("relations", []),
            claims=s.get("claims", []),
        )
        for s in secondary
    }
    scores = score_extraction(gold_items, preds)
    return {
        "claim_precision": scores.metrics.get("precision", 0.0),
        "claim_recall": scores.metrics.get("recall", 0.0),
        "claim_f1": scores.metrics.get("f1", 0.0),
    }


def score_agreement(suite: str, primary: list[dict], secondary: list[dict]) -> dict[str, float]:
    """Inter-annotator agreement over ALIGNED (same order, same id) payload lists.

    ``extraction`` reuses :func:`score_extraction`'s pinned claim-level P/R/F1
    alignment (the Wave-1 Task 16 method); every other suite computes a generic
    item-level exact-match fraction over the annotator-INPUT fields (``id`` and
    each suite's :data:`_AGREEMENT_EXCLUDED_FIELDS` are excluded). Identical
    primary/secondary payloads always score 1.0; any planted disagreement scores
    below 1.0.
    """
    if len(primary) != len(secondary):
        raise GoldValidationError(
            [
                f"score_agreement: primary has {len(primary)} item(s), secondary has "
                f"{len(secondary)} — must be aligned 1:1"
            ]
        )
    for p, s in zip(primary, secondary, strict=True):
        if p.get("id") != s.get("id"):
            raise GoldValidationError(
                [
                    f"score_agreement: id mismatch {p.get('id')!r} (primary) != "
                    f"{s.get('id')!r} (secondary) — primary/secondary must be aligned by id"
                ]
            )
    if suite == "extraction":
        return _extraction_agreement(primary, secondary)
    excluded = {"id"} | _AGREEMENT_EXCLUDED_FIELDS.get(suite, frozenset())
    total = len(primary)
    if total == 0:
        return {"field_match": 1.0}
    matched = 0
    for p, s in zip(primary, secondary, strict=True):
        pn, sn = _normalize(suite, p), _normalize(suite, s)
        keys = (set(pn) | set(sn)) - excluded
        if all(pn.get(k) == sn.get(k) for k in keys):
            matched += 1
    return {"field_match": matched / total}


def _normalize(suite: str, payload: dict) -> dict:
    """Round-trip a payload through the suite's item model so BOTH sides of a
    field-by-field comparison have the same default-filled shape — otherwise a raw
    hand-written fixture dict (missing an optional field a pydantic ``model_dump``
    always materializes, e.g. ``attribute_hint: null``) would register as a spurious
    disagreement against an equivalent model-derived payload."""
    return _ITEM_MODELS[suite].model_validate(payload).model_dump(mode="json")


def _count_disagreements(suite: str, primary: list[dict], secondary: list[dict]) -> int:
    """Items where primary/secondary differ on any annotated (non-derived) field —
    a computable DEFAULT for the manifest's ``adjudicated`` count; ``reconcile``'s
    ``--adjudicated`` CLI option overrides it once a human has actually adjudicated
    (the count of items a human FIXED can differ from the count that merely
    disagreed — e.g. a disagreement adjudicated as "gold-correct")."""
    excluded = {"id"} | _AGREEMENT_EXCLUDED_FIELDS.get(suite, frozenset())
    n = 0
    for p, s in zip(primary, secondary, strict=True):
        pn, sn = _normalize(suite, p), _normalize(suite, s)
        keys = (set(pn) | set(sn)) - excluded
        if any(pn.get(k) != sn.get(k) for k in keys):
            n += 1
    return n


def write_annotation_block(gold_root: Path, suite: str, annotation: dict) -> dict:
    """Overwrite ``<gold_root>/<suite>/manifest.json``'s ``annotation`` block in place.

    Every other manifest field (``content_hash``/``item_count``/``strata_counts``/
    ``version``/``provenance``/``created``) is preserved byte-for-value unchanged
    (mirrors :func:`km.evalx.runner.refresh_manifest`'s "only rewrite what changed"
    contract). The whole manifest is re-validated against
    :class:`~km.evalx.goldset.SuiteManifest` before writing — a malformed block
    never lands on disk. Returns the written manifest dict.
    """
    suite_dir = Path(gold_root) / suite
    manifest_path = suite_dir / "manifest.json"
    if not manifest_path.is_file():
        raise GoldValidationError([f"{suite}: manifest.json missing in {suite_dir}"])
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GoldValidationError([f"{manifest_path}: invalid JSON: {exc}"]) from exc
    raw["annotation"] = annotation
    try:
        SuiteManifest.model_validate(raw)
    except ValidationError as exc:
        raise GoldValidationError([f"{manifest_path}: {_summarize(exc)}"]) from exc
    manifest_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return raw


def double_annotate(
    gold_root: Path,
    suite: str,
    out_dir: Path,
    *,
    fraction: float = 0.20,
    corpus_root: Path | None = None,
) -> dict:
    """Draw a blind double-annotation sample and write it for a second annotator.

    Loads the suite's current gold, draws :func:`sample_double_annotation_ids` of
    its item ids, and writes ``<out_dir>/sample.jsonl`` holding the SAMPLED items
    with the primary annotator's answer blanked (:func:`_blank_for_reannotation` —
    the second annotator must never see the answer, gate finding G19's rule applied
    to human annotation, not just live adapters). For contradiction this blanks the
    STRUCTURED TRANSCRIPTION fields on both sides (entity_surface/attribute_surface/
    value_raw/value_norm/modality/polarity/scope/source_confidence) while RETAINING
    the source-span reference (span quote + char_start/char_end, doc, source_type,
    authority_tier) — genuinely blind re-transcription from the raw span (SOP §5
    step 2), not a rubber-stamp of a pre-filled file (T2 review Fix 1, CRITICAL: the
    prior ``strip_gold``-only blank left the primary's claim inputs fully visible).
    Every other suite delegates to :func:`~km.evalx.adapters.strip_gold`, which
    already blanks the whole annotated output for those suites. Returns
    ``{"suite", "fraction", "sample_ids", "sample_path"}``. The default fraction
    0.20 (20%) implements the R2 mandate for blind double-annotation.
    """
    gold = load_suite(gold_root, suite, corpus_root=corpus_root)
    ordered_ids = sorted(item.id for item in gold.items)
    sample_ids = sample_double_annotation_ids(ordered_ids, fraction)
    sample_set = set(sample_ids)
    blind_by_id = {
        item.id: _blank_for_reannotation(suite, item)
        for item in gold.items
        if item.id in sample_set
    }
    ordered_blind = [blind_by_id[i] for i in sample_ids]

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    sample_path = out_dir / "sample.jsonl"
    sample_path.write_text(
        "\n".join(
            json.dumps(item.model_dump(mode="json"), ensure_ascii=False) for item in ordered_blind
        )
        + ("\n" if ordered_blind else ""),
        encoding="utf-8",
    )
    return {
        "suite": suite,
        "fraction": fraction,
        "sample_ids": sample_ids,
        "sample_path": sample_path,
    }


def reconcile(
    gold_root: Path,
    suite: str,
    secondary_path: Path,
    *,
    corpus_root: Path | None = None,
    adjudicated: int | None = None,
    write: bool = False,
) -> dict:
    """Reconcile a filled-in secondary annotation against the primary gold.

    ``secondary_path`` covers whichever ids the second annotator annotated (every
    id must exist in the primary gold — a stray id is a violation, not a silent
    drop). Computes :func:`score_agreement`, and — unless the caller passes an
    explicit ``adjudicated`` count from the actual human adjudication step —
    defaults it to :func:`_count_disagreements`. Returns the manifest ``annotation``
    block (``double_annotated``/``agreement_*``/``adjudicated``); with
    ``write=True`` it is also persisted via :func:`write_annotation_block`.
    """
    gold = load_suite(gold_root, suite, corpus_root=corpus_root)
    secondary_payloads = read_annotations(suite, secondary_path)
    validate_annotations(suite, secondary_payloads)
    secondary_by_id = {p["id"]: p for p in secondary_payloads}
    sampled_ids = sorted(secondary_by_id)

    primary_by_id = {item.id: item for item in gold.items}
    missing = [i for i in sampled_ids if i not in primary_by_id]
    if missing:
        raise GoldValidationError(
            [
                f"reconcile: secondary id {i!r} not found in the primary {suite} gold"
                for i in missing
            ]
        )

    primary_payloads = [primary_by_id[i].model_dump(mode="json") for i in sampled_ids]
    secondary_ordered = [secondary_by_id[i] for i in sampled_ids]
    agreement = score_agreement(suite, primary_payloads, secondary_ordered)
    disagreements = _count_disagreements(suite, primary_payloads, secondary_ordered)

    block = {
        "double_annotated": len(sampled_ids),
        **{f"agreement_{k}": v for k, v in agreement.items()},
        "adjudicated": adjudicated if adjudicated is not None else disagreements,
    }
    if write:
        write_annotation_block(gold_root, suite, block)
    return block


# ---------------------------------------------------------------------------
# M28-5 stratified gold-passage draw (Wave 6b Task T2/1E, OI-33)
# ---------------------------------------------------------------------------


class _FloorView:
    """Attribute-access shim over a pre-gold CANDIDATE dict for
    :func:`km.evalx.runner.volume_floor_violations`, which reads ``GoldItem``
    attributes. A bare candidate need not carry every field a fully-annotated
    item would (e.g. extraction ``tags`` are often assigned during annotation,
    not known at draw time) — those default to the floor-check's "nothing here
    yet" value so the SAME Design-§9 floor numbers run pre- and post-annotation
    without duplicating them.
    """

    def __init__(self, cand: dict) -> None:
        self.source_type = cand.get("source_type", "")
        self.language = cand.get("language", "")
        self.tags = cand.get("tags", [])
        self.trap = cand.get("trap", "")
        self.expected = cand.get("expected", "none")
        self.cross_language = bool(cand.get("cross_language", False))
        self.pair = cand.get("pair", "")
        self.kind = cand.get("kind", "")
        self.stratum = cand.get("stratum", "")


def stratified_draw(
    suite: str,
    candidates: list[dict],
    *,
    target_counts: dict[str, int] | None = None,
) -> tuple[list[dict], dict[str, int]]:
    """Deterministic stratified sample of pre-gold CANDIDATE dicts (M28-5).

    ``candidates`` need only carry the suite's :data:`STRATUM_FIELDS` keys (plus
    whatever else the caller wants to carry through) — this runs over a
    passage/pair candidate POOL (a corpus-manifest scan, a :func:`mine_tensions`
    candidate pool, or a synthetic fixture list) BEFORE full annotation, not over
    already-loaded gold. ``target_counts`` maps a serialized stratum (same shape
    as ``SuiteManifest.strata_counts`` keys) to how many are wanted from it; a
    stratum absent from ``target_counts`` draws NONE (an explicit target list is
    an allow-list); ``target_counts=None`` draws every candidate. Returns
    ``(drawn, counts)`` — ``drawn`` preserves candidate order, ``counts`` is the
    per-stratum drawn count.
    """
    if suite not in GOLD_SUITES:
        raise GoldValidationError([f"unknown suite {suite!r}"])
    fields = STRATUM_FIELDS[suite]
    drawn: list[dict] = []
    counts: dict[str, int] = {}
    for cand in candidates:
        stratum = {f: str(cand.get(f, "")) for f in fields}
        key = _serialize_stratum(suite, stratum)
        if target_counts is not None and counts.get(key, 0) >= target_counts.get(key, 0):
            continue
        drawn.append(cand)
        counts[key] = counts.get(key, 0) + 1
    return drawn, counts


def stratified_draw_floor_violations(
    suite: str, drawn: list[dict]
) -> tuple[dict[str, int], list[str]]:
    """:func:`km.evalx.runner.volume_floor_violations` over a stratified-draw result
    (wraps each candidate in :class:`_FloorView` first)."""
    return runner.volume_floor_violations(suite, [_FloorView(c) for c in drawn])


# ---------------------------------------------------------------------------
# mine-tensions: three-arm candidate generation (Wave 6b Task T2/1E, OI-33)
#
# docs/plans/wave-6b-real-gold-design.md §4 is the authoritative spec. Every arm
# reuses the DEPLOYED engine's own pure classification helpers so the type stays
# derived (design D6) and this tool can never drift from what actually ships:
#   - arms (a)/(b) group claims by the engine's (entity_id, attribute_id) —
#     km.claims.contradict._group_by/_primary/_structured_ttype, unchanged;
#   - arm (c) groups the SAME claims by CANONICAL (entity_key, attribute_key)
#     tokens instead — independent of entity_id/attribute_id, so a resolution
#     split that hid a contradiction from arms (a)/(b) is exposed here (§4 arm c
#     rationale) — then classifies candidate pairs with the SAME
#     _structured_ttype, so the derived type is identical machinery either way.
# ---------------------------------------------------------------------------

#: Dedup priority when two arms find the SAME underlying anomaly (design §4):
#: "the same underlying anomaly found by two arms records the strongest
#: provenance (c > b > a)". Arm (b) candidates are always negatives in THIS
#: miner (see module note below) so they never win a dedup contest against a
#: positive from (a) or (c); the value is kept for completeness/documentation.
_ARM_STRENGTH: dict[str | None, int] = {"c": 3, "b": 2, "a": 1, None: 0}

_NUMERIC_RE = re.compile(r"[-+]?\d+(?:[.,]\d+)?")

_LLM_MINE_PROMPT = (
    "You are auditing two source passages for a factual disagreement about the SAME "
    "real-world entity and attribute. Read both passages carefully. If they assert "
    "conflicting values or statements about the same entity+attribute, reply with JSON "
    "ONLY (no prose, no markdown fences): "
    '{"conflict": true, "quote_a": "<verbatim span copied from passage A>", '
    '"quote_b": "<verbatim span copied from passage B>", "rationale": "<one line>"}. '
    'If they do NOT conflict, reply exactly {"conflict": false}. '
    "quote_a/quote_b MUST be verbatim substrings of their own passage — never paraphrase, "
    "never invent a quote that is not literally present in the passage text."
)


def _parse_date(value: object) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _norm_token(s: str) -> str:
    return " ".join(s.split()).casefold()


def _canonical_key(rec: dict, field: str) -> str:
    """The record's canonical ``<field>_key`` when the claim-store carries one
    (the language-policy English/SI canonical token), else a normalized fallback
    over ``<field>_surface`` — used ONLY by arm (c), never by arms (a)/(b), which
    group on the engine's own resolved ``entity_id``/``attribute_id`` instead."""
    key = rec.get(f"{field}_key")
    if key:
        return str(key)
    return _norm_token(str(rec.get(f"{field}_surface", "")))


def _si(rec: dict) -> float | None:
    vn = rec.get("value_norm")
    if isinstance(vn, dict):
        si = vn.get("si")
        if isinstance(si, int | float) and not isinstance(si, bool):
            return float(si)
    return None


def _regex_magnitude(value_raw: str) -> float | None:
    m = _NUMERIC_RE.search(str(value_raw).replace(",", "."))
    return float(m.group()) if m else None


_UNIT_SUFFIX_RE = re.compile(r"^\s*[-+]?\d+(?:[.,]\d+)?\s*(\S.*)$")


def _regex_unit_raw(value_raw: str) -> str | None:
    """Best-effort trailing-unit token, whitespace-collapsed but **case-PRESERVING**
    (e.g. ``"8 B"`` -> ``"B"``). This is the token :func:`_regex_si_equivalent`
    resolves: :mod:`km.claims.si_units` is deliberately case-SENSITIVE (``b``/``B``
    = bit/byte, ``t``/``T``, ``Mt``/``mt``) and casefolding costs real coverage
    (``ГВт`` resolves, ``гвт`` abstains). ``None`` when no non-numeric suffix
    follows the leading magnitude (e.g. a bare number)."""
    m = _UNIT_SUFFIX_RE.match(str(value_raw))
    if not m:
        return None
    unit = " ".join(m.group(1).split())
    return unit or None


def _regex_unit(value_raw: str) -> str | None:
    """:func:`_regex_unit_raw` casefolded (via :func:`_norm_token`) — used ONLY for
    the same-spelling fast path / equality, never for SI lookup."""
    raw = _regex_unit_raw(value_raw)
    return _norm_token(raw) if raw is not None else None


def _regex_si_equivalent(value_raw: str) -> tuple[float, str] | None:
    """``(magnitude in the dimension's base unit, dimension)`` or None (skip).

    OI-37: generalized from the hand-rolled flow-rate-only ``_FLOW_RATE_TO_LPS`` to the
    dimension-aware table in :mod:`km.claims.si_units` — the same table ``compare.py`` uses,
    so the miner and the engine can no longer disagree about what a unit means. The
    conservative-by-construction property T2 review Fix 3 shipped is PRESERVED exactly:
    ``si_recompute`` ABSTAINS (returns None) on any label it does not know, and the caller
    skips rather than guessing. The family key is now the canonical DIMENSION string, so
    cross-family pairs are refused by dimension equality instead of a lookup table.
    """
    magnitude = _regex_magnitude(value_raw)
    unit_raw = _regex_unit_raw(value_raw)  # NOT casefolded — si_units is case-sensitive
    if magnitude is None or unit_raw is None:
        return None
    rec = si_recompute(magnitude, unit_raw)
    return None if rec is None else (rec.value, rec.dimension)


def _regex_conflict(value_raw_a: str, value_raw_b: str, *, rel_tol: float) -> bool | None:
    """Unit-aware magnitude conflict verdict for the regex sweep (Fix 3, T2 review).

    Identically-spelled unit pairs (or pairs where a unit token can't be resolved
    on either side — the pre-fix behavior) take the FAST PATH: compare the bare
    regex-extracted magnitudes directly. Pairs with two DIFFERING, resolvable
    unit tokens are converted into a common DIMENSION base
    (:func:`_regex_si_equivalent` → :mod:`km.claims.si_units`) before comparing —
    this is what lets a genuinely-equivalent cross-unit pair (e.g. ``"120 L/s"``
    vs ``"432 m³/h"``) correctly score as NO conflict instead of misfiring on the
    raw numbers (120 vs 432). A cross-unit pair whose units are NOT both
    resolvable, or resolve to different dimensions, returns ``None`` (skip —
    never fabricate a verdict by comparing incompatible units).
    Returns ``None`` when a magnitude can't be extracted from either side.

    OI-37 note: the "do the units differ?" test is on the **case-preserving** raw
    token, not the casefolded one. ``"8 b"`` (bits) and ``"8 B"`` (bytes) are
    different units and must NOT take the fast path; casefolding them together
    would silently declare them equal. Casefolded equality survives only as the
    FALLBACK when SI resolution abstains on both sides (``"5 Widgets"`` vs ``"5
    widgets"`` is still one unit), which is exactly the pre-OI-37 behaviour for
    unresolvable labels.
    """
    ma, mb = _regex_magnitude(value_raw_a), _regex_magnitude(value_raw_b)
    if ma is None or mb is None:
        return None
    unit_a, unit_b = _regex_unit_raw(value_raw_a), _regex_unit_raw(value_raw_b)
    if unit_a is not None and unit_b is not None and unit_a != unit_b:
        si_a, si_b = _regex_si_equivalent(value_raw_a), _regex_si_equivalent(value_raw_b)
        if si_a is not None and si_b is not None:
            if si_a[1] != si_b[1]:
                return None  # cross-dimension pair -- clean skip
            ma, mb = si_a[0], si_b[0]
        elif _norm_token(unit_a) != _norm_token(unit_b):
            return None  # unresolvable, genuinely different labels -- clean skip
    denom = max(abs(ma), abs(mb), 1e-9)
    return abs(ma - mb) / denom >= rel_tol


def _to_engine_claim(rec: dict):
    """The engine's in-memory ``_Claim`` (:mod:`km.claims.contradict`) built from a
    mine-tensions claim-store record — mirrors ``adapters_live_claims._mk_claim``
    (only the classification-relevant fields matter; ids may be bare strings,
    ``_Claim`` does not runtime-enforce its ``uuid.UUID`` type hints)."""
    from km.claims.contradict import _Claim

    span = rec.get("span") or {}
    return _Claim(
        claim_id=rec["claim_id"],
        entity_id=rec["entity_id"],
        attribute_id=rec["attribute_id"],
        value_type=rec["value_type"],
        value_norm=rec.get("value_norm"),
        modality=rec["modality"],
        polarity=rec.get("polarity", "affirms"),
        scope=rec.get("scope") or {},
        cluster_id=rec.get("cluster_id"),
        authority_tier=rec.get("authority_tier", 2),
        asserted_at=_parse_date(rec.get("asserted_at")),
        created_at=_parse_date(rec.get("created_at")),
        quote=span.get("quote", rec.get("value_raw", "")),
        value_raw=rec["value_raw"],
        doc_id=rec.get("doc", ""),
        char_start=span.get("char_start", 0),  # OI-109 span fields (inert on this classify path)
        char_end=span.get("char_end", 0),
        doc_title=rec.get("doc", ""),
        tolerance=rec.get("tolerance") or {},
    )


def _pair_to_claim_ref(rec: dict) -> dict:
    """A ``ContradictionClaimRef``-shaped dict from a claim-store record."""
    span = rec.get("span") or {}
    return {
        "claim": {
            "entity_surface": rec.get("entity_surface", ""),
            "attribute_surface": rec.get("attribute_surface", ""),
            "attribute_hint": None,
            "value_type": rec["value_type"],
            "value_raw": rec["value_raw"],
            "value_norm": rec.get("value_norm"),
            "modality": rec["modality"],
            "polarity": rec.get("polarity", "affirms"),
            "scope": rec.get("scope") or {},
            "source_confidence": rec.get("source_confidence", "asserted"),
            "span": {
                "quote": span.get("quote", rec.get("value_raw", "")),
                "char_start": span.get("char_start", 0),
                "char_end": span.get("char_end", len(span.get("quote", rec.get("value_raw", "")))),
            },
        },
        "source_type": rec.get("source_type", "techdoc"),
        "authority_tier": rec.get("authority_tier", 2),
        "doc": rec["doc"],
    }


def _candidate(
    rec_a: dict,
    rec_b: dict,
    *,
    expected: str,
    scope_compatible: bool,
    bounds_exceeded: bool,
    mining_arm: str | None,
    negative_reason: str | None,
    entity_key: str | None = None,
    attribute_key: str | None = None,
) -> dict:
    ek = entity_key if entity_key is not None else _canonical_key(rec_a, "entity")
    ak = attribute_key if attribute_key is not None else _canonical_key(rec_a, "attribute")
    lang_a, lang_b = rec_a.get("language"), rec_b.get("language")
    return {
        "a": _pair_to_claim_ref(rec_a),
        "b": _pair_to_claim_ref(rec_b),
        "scope_compatible": scope_compatible,
        "bounds_exceeded": bounds_exceeded,
        "expected": expected,
        "cross_language": bool(lang_a and lang_b and lang_a != lang_b),
        "anomaly_id": _anomaly_id(ek, ak, rec_a["doc"], rec_b["doc"]),
        "mining_arm": mining_arm,
        "negative_reason": negative_reason,
    }


def _mine_arms_ab(claims: list[dict], cfg: dict | None) -> tuple[list[dict], list[dict]]:
    """Arms (a)/(b): group by the engine's (entity_id, attribute_id), classify
    cluster-primary pairs with the SAME ``_structured_ttype`` the deployed engine
    uses. A pair the classifier fires on is arm (a); a pair that shares the block
    but does NOT fire is arm (b) — the near-miss/tolerance frontier (design §4).
    Arm (b) candidates are always ``expected="none"`` by construction (that is
    the definition of "did not fire"), so ``negative_reason`` defaults to
    ``"same_value_within_tolerance"`` (the design's own description of the
    typical arm-b case) — a PROVISIONAL tag a human curator confirms/overrides
    during adjudication (SOP §5), never auto-accepted as gold.
    """
    from km.claims.contradict import _group_by, _primary, _structured_ttype

    cfg = cfg or {}
    by_id = {c["claim_id"]: c for c in claims}
    engine_claims = [_to_engine_claim(c) for c in claims]
    arm_a: list[dict] = []
    arm_b: list[dict] = []
    groups = _group_by(engine_claims, lambda c: (c.entity_id, c.attribute_id))
    for group_key in sorted(groups, key=lambda k: (str(k[0]), str(k[1]))):
        group = groups[group_key]
        by_cluster = _group_by(
            [c for c in group if c.value_type != "text" and c.cluster_id is not None],
            lambda c: c.cluster_id,
        )
        reps = sorted(
            (_primary(members) for members in by_cluster.values()), key=lambda c: c.claim_id
        )
        for ra, rb in combinations(reps, 2):
            ttype = _structured_ttype(ra, rb, cfg)
            rec_a, rec_b = by_id[ra.claim_id], by_id[rb.claim_id]
            if ttype is not None:
                arm_a.append(
                    _candidate(
                        rec_a,
                        rec_b,
                        expected=ttype,
                        scope_compatible=(ttype != "scope_mismatch"),
                        bounds_exceeded=(ttype == "bounds_anomaly"),
                        mining_arm="a",
                        negative_reason=None,
                    )
                )
            else:
                arm_b.append(
                    _candidate(
                        rec_a,
                        rec_b,
                        expected="none",
                        scope_compatible=True,
                        bounds_exceeded=False,
                        mining_arm=None,
                        negative_reason="same_value_within_tolerance",
                    )
                )
    return arm_a, arm_b


def _mine_arm_c_structural(claims: list[dict], cfg: dict | None) -> list[dict]:
    """Arm (c) sub-1: SQL-clustering equivalent — group by CANONICAL
    ``(entity_key, attribute_key)`` (never ``entity_id``/``attribute_id``), flag
    groups with >=2 distinct ``value_norm.si``, classify pairs via the same
    ``_structured_ttype`` (so the derived type never drifts from arms a/b)."""
    from km.claims.contradict import _structured_ttype

    cfg = cfg or {}
    groups: dict[tuple[str, str], list[dict]] = {}
    for rec in claims:
        if rec.get("value_type") == "text":
            continue
        key = (_canonical_key(rec, "entity"), _canonical_key(rec, "attribute"))
        groups.setdefault(key, []).append(rec)
    candidates: list[dict] = []
    for key in sorted(groups):
        members = sorted(groups[key], key=lambda r: r["claim_id"])
        si_values = {_si(rec) for rec in members if _si(rec) is not None}
        if len(si_values) < 2:
            continue
        for rec_a, rec_b in combinations(members, 2):
            ea, eb = _to_engine_claim(rec_a), _to_engine_claim(rec_b)
            ttype = _structured_ttype(ea, eb, cfg)
            if ttype is None:
                continue
            candidates.append(
                _candidate(
                    rec_a,
                    rec_b,
                    expected=ttype,
                    scope_compatible=(ttype != "scope_mismatch"),
                    bounds_exceeded=(ttype == "bounds_anomaly"),
                    mining_arm="c",
                    negative_reason=None,
                    entity_key=key[0],
                    attribute_key=key[1],
                )
            )
    return candidates


def _mine_arm_c_regex_sweep(
    claims: list[dict], cfg: dict | None, *, rel_tol: float = 0.05
) -> list[dict]:
    """Arm (c) sub-2: unit/regex conflict sweep — catches same-(entity_key,
    attribute_key) pairs whose ``value_norm.si`` is unavailable (extraction
    didn't normalize, or the claim-store snapshot omits it) by comparing a
    regex-extracted, unit-aware magnitude from ``value_raw`` directly
    (:func:`_regex_conflict` — Fix 3, T2 review: cross-unit pairs in the
    design-named flow-rate family are CONVERTED to a common base before
    comparing, never bare-compared; a pair already caught by
    :func:`_mine_arm_c_structural` (both sides have SI) is skipped here.

    The conflict verdict here does NOT go through the engine's
    ``_structured_ttype``/``values_conflict`` (those require ``value_norm.si`` on
    both sides — exactly what this population lacks by construction, so that
    path can never fire for it). Once the regex/unit comparison establishes a
    conflict, the tension TYPE is classified the same way the LLM sub-pass does
    (:func:`km.claims.modality_matrix.classify_pair` directly, gated by the
    engine's own :func:`km.claims.compare.scope_compatibility`) — so the
    derived-type invariant (design D6) still holds without needing SI.
    ``bounds_exceeded`` is always ``False`` here (a principle-envelope check
    needs a numeric bound this SI-less population can't supply either); a
    bounds-anomaly the regex sweep would otherwise surface stays with arms
    (a)/(b)/sub-1, which have SI to check it against.
    """
    from km.claims.compare import scope_compatibility

    groups: dict[tuple[str, str], list[dict]] = {}
    for rec in claims:
        if rec.get("value_type") == "text" or _si(rec) is not None:
            continue
        key = (_canonical_key(rec, "entity"), _canonical_key(rec, "attribute"))
        groups.setdefault(key, []).append(rec)
    candidates: list[dict] = []
    for key in sorted(groups):
        members = sorted(groups[key], key=lambda r: r["claim_id"])
        for rec_a, rec_b in combinations(members, 2):
            conflict = _regex_conflict(rec_a["value_raw"], rec_b["value_raw"], rel_tol=rel_tol)
            if not conflict:  # None (unparseable / unmapped cross-unit) or False -> skip
                continue
            scope_compat = (
                scope_compatibility(rec_a.get("scope") or {}, rec_b.get("scope") or {})
                == "comparable"
            )
            ttype = classify_pair(
                rec_a["modality"], rec_b["modality"], scope_compatible=scope_compat
            )
            candidates.append(
                _candidate(
                    rec_a,
                    rec_b,
                    expected=ttype,
                    scope_compatible=(ttype != "scope_mismatch"),
                    bounds_exceeded=False,
                    mining_arm="c",
                    negative_reason=None,
                    entity_key=key[0],
                    attribute_key=key[1],
                )
            )
    return candidates


def _llm_pair_to_claim_record(pair: dict, *, side: str, quote: str) -> dict:
    """Build the claim-store-shaped record for one side of an LLM-found conflict.

    T2 review Fix 2: ``start`` is computed relative to ``text_{side}`` (the passage
    TEXT as supplied), then anchored to the DOC-canonical offset via the optional
    ``doc_char_start_{side}`` key on ``pair`` (the passage's own offset into the
    full corpus doc text — the SAME convention as
    :class:`~km.evalx.goldset.ExtractionPassage.doc_char_start`). Contract
    (documented on ``--passages`` in the CLI help + the module docstring): if
    ``doc_char_start_{side}`` is present, ``text_{side}`` may be an EXCERPT and the
    emitted span is ``doc_char_start_{side} + local_offset`` — doc-canonical, so it
    grounds against the real doc text under the OI-15 anchor check
    (``goldset._validate_contradiction``). If it is ABSENT, ``text_{side}`` is
    assumed to BE the full canonical doc text starting at char 0 (offset defaults to
    0) — feeding an excerpt without the anchor silently produces a passage-relative
    (not doc-canonical) span that a real corpus load will reject.
    """
    text = pair[f"text_{side}"]
    local_start = text.index(quote)
    anchor = pair.get(f"doc_char_start_{side}", 0)
    start = anchor + local_start
    return {
        "claim_id": f"llm::{pair[f'doc_{side}']}::{start}",
        "entity_id": pair.get(f"entity_id_{side}", f"llm-entity-{side}"),
        "entity_key": pair.get("entity_key"),
        "entity_surface": pair.get(f"entity_surface_{side}", ""),
        "attribute_id": pair.get(f"attribute_id_{side}", f"llm-attribute-{side}"),
        "attribute_key": pair.get("attribute_key"),
        "attribute_surface": pair.get(f"attribute_surface_{side}", ""),
        "value_type": "text",
        "value_raw": quote,
        "value_norm": None,
        "modality": "observation",
        "polarity": "affirms",
        "scope": {},
        "source_type": pair.get(f"source_type_{side}", "techdoc"),
        "authority_tier": pair.get(f"authority_tier_{side}", 3),
        "doc": pair[f"doc_{side}"],
        "language": pair.get(f"language_{side}"),
        "span": {"quote": quote, "char_start": start, "char_end": start + len(quote)},
    }


class _TextGenerator(Protocol):
    """Structural type of the arm-(c) generator — ``km.common.llm.LLMClient`` satisfies it.

    Kept structural (rather than importing ``LLMClient``) so this module never pulls the LLM
    client in at import time: the offline arms must run without it, and callers import it
    lazily at the one call site that needs a live endpoint."""

    def generate(
        self,
        messages: list[dict],
        *,
        model: str = ...,
        max_tokens: int = ...,
        temperature: float = ...,
        extra_body: dict | None = ...,
    ) -> str: ...


def _mine_arm_c_llm(
    passages: list[dict], llm: _TextGenerator, cfg: dict | None = None
) -> list[dict]:
    """Arm (c) sub-3: an LLM "find two statements that disagree" pass over raw
    passage pairs, via ``km.common.llm.LLMClient.generate`` (LiteLLM stable name
    only, NFR-1 Locality). The endpoint is PHASE-RESOLVED through
    :func:`km.common.config.generate_model` — ``km-generate`` in the retrieval
    phase, ``[extraction].endpoint`` (default ``km-extract-1``) during ingestion.
    Hard-coding ``km-generate`` made this arm unusable in the ingestion phase,
    where that alias is not served. ``passages`` is a list of
    ``{"doc_a","text_a","doc_b","text_b", ...}`` dicts (a caller-prefiltered
    candidate pool — this makes one LLM call per pair, so callers should bound
    the pool). The LLM is a candidate GENERATOR ONLY (design §4) — its output
    becomes a candidate for human adjudication, never accepted as gold; a
    candidate is only emitted when the model's quotes are verbatim substrings of
    their own passage (never a fabricated span — OI-15 / "don't fabricate gold").
    A response that isn't parseable JSON, or whose quotes don't ground, is
    silently skipped (fail-soft candidate generation — never raises).

    Span anchoring contract (T2 review Fix 2): each passage dict MAY carry
    ``doc_char_start_a``/``doc_char_start_b`` — the passage's offset into the full
    canonical doc text (mirrors ``ExtractionPassage.doc_char_start``). Supply it
    whenever ``text_a``/``text_b`` are EXCERPTS, not the full doc text, so the
    emitted candidate spans are doc-canonical and ground against the real corpus
    (OI-15 anchor check). Omitting it defaults the offset to 0, i.e. ``text_a``/
    ``text_b`` are assumed to BE the full canonical doc text (see
    :func:`_llm_pair_to_claim_record`).
    """
    # LAZY on purpose: this module must stay importable without the LLM client (see
    # _TextGenerator's docstring) — the offline arms run with no endpoint at all.
    from km.common.llm import thinking_kwargs

    candidates: list[dict] = []
    model = generate_model(cfg or {})
    for pair in passages:
        text_a, text_b = pair["text_a"], pair["text_b"]
        messages = [
            {"role": "system", "content": _LLM_MINE_PROMPT},
            {
                "role": "user",
                "content": (
                    f"Passage A ({pair.get('doc_a', '')}):\n{text_a}\n\n"
                    f"Passage B ({pair.get('doc_b', '')}):\n{text_b}"
                ),
            },
        ]
        try:
            raw = llm.generate(
                messages,
                model=model,
                max_tokens=300,
                temperature=0.0,
                # Owner ruling 2026-09-14: a 300-token JSON candidate, parsed by json.loads
                # and fail-soft on any exception — a reasoning trace would starve the budget
                # and silently empty the candidate set. See km.common.llm.thinking_kwargs.
                extra_body=thinking_kwargs(False),
            )
            parsed = json.loads(raw)
        except Exception:  # noqa: BLE001 - candidate gen is fail-soft, never raises
            continue
        if not isinstance(parsed, dict) or not parsed.get("conflict"):
            continue
        quote_a, quote_b = parsed.get("quote_a") or "", parsed.get("quote_b") or ""
        if not quote_a or not quote_b or quote_a not in text_a or quote_b not in text_b:
            continue  # never fabricate a span (OI-15)
        rec_a = _llm_pair_to_claim_record(pair, side="a", quote=quote_a)
        rec_b = _llm_pair_to_claim_record(pair, side="b", quote=quote_b)
        expected = classify_pair("observation", "observation", scope_compatible=True)
        candidates.append(
            _candidate(
                rec_a,
                rec_b,
                expected=expected,
                scope_compatible=True,
                bounds_exceeded=False,
                mining_arm="c",
                negative_reason=None,
            )
        )
    return candidates


def mine_tensions(
    claims: list[dict],
    *,
    passages: list[dict] | None = None,
    llm: _TextGenerator | None = None,
    cfg: dict | None = None,
) -> dict:
    """Three-arm candidate mining (design §4) over a pilot claim-store snapshot.

    ``claims`` is a list of claim-store records (see module docstring for the
    shape); ``passages``/``llm`` are optional and only feed arm (c)'s LLM
    sub-pass (:func:`_mine_arm_c_llm`) — omit them to keep this call fully
    offline (SQL-clustering + regex-sweep only). ``cfg`` is the merged km.toml
    dict; besides the arm-(a)/(b) thresholds it also resolves the generation
    endpoint for the arm-(c) LLM sub-pass (:func:`km.common.config.generate_model`,
    phase-aware), so pass it whenever ``llm`` is supplied. Dedup: candidates are
    keyed by the anomaly content-hash id (:func:`km.evalx.goldset.anomaly_id`); when two
    arms find the SAME underlying anomaly, the STRONGEST provenance wins
    (:data:`_ARM_STRENGTH`, c > b > a — design §4). Returns
    ``{"candidates", "counts", "dedup_dropped"}``.
    """
    arm_a, arm_b = _mine_arms_ab(claims, cfg)
    arm_c = _mine_arm_c_structural(claims, cfg) + _mine_arm_c_regex_sweep(claims, cfg)
    if llm is not None and passages:
        arm_c = arm_c + _mine_arm_c_llm(passages, llm, cfg)

    by_key: dict[str, dict] = {}
    dedup_dropped = 0
    counts = {"a": 0, "b": 0, "c": 0}
    for arm_name, arm_items in (("a", arm_a), ("b", arm_b), ("c", arm_c)):
        for cand in arm_items:
            counts[arm_name] += 1
            key = cand["anomaly_id"]
            existing = by_key.get(key)
            if existing is None:
                by_key[key] = cand
                continue
            dedup_dropped += 1
            if _ARM_STRENGTH[cand["mining_arm"]] > _ARM_STRENGTH[existing["mining_arm"]]:
                by_key[key] = cand
    candidates = [by_key[k] for k in sorted(by_key)]
    return {"candidates": candidates, "counts": counts, "dedup_dropped": dedup_dropped}


# ---------------------------------------------------------------------------
# click command group (mounted on the km-eval CLI in km.evalx.cli)
# ---------------------------------------------------------------------------


def _default_template_dir() -> Path:
    return REPO_ROOT / "eval" / "gold" / "templates"


def _expand(suite: str) -> list[str]:
    return list(GOLD_SUITES) if suite == "all" else [suite]


@click.group("gold")
def gold() -> None:
    """Annotation-workflow tooling for the eval gold sets (M28)."""


@gold.command("template-emit")
@click.option("--suite", type=click.Choice((*GOLD_SUITES, "all")), default="all", show_default=True)
@click.option("--out", "out", type=click.Path(path_type=Path), default=None)
def template_emit_cmd(suite: str, out: Path | None) -> None:
    """Write per-suite annotation templates (JSONL + retrieval CSV) to a directory."""
    out_dir = out if out is not None else _default_template_dir()
    written = emit_templates(out_dir, _expand(suite))
    for path in written:
        click.echo(f"wrote {path}")


@gold.command("validate")
@click.option("--suite", type=click.Choice(GOLD_SUITES), required=True)
@click.option("--input", "input_path", type=click.Path(path_type=Path), required=True)
def validate_cmd(suite: str, input_path: Path) -> None:
    """Schema/format-validate an annotation file (no output written)."""
    try:
        payloads = read_annotations(suite, input_path)
        validate_annotations(suite, payloads)
    except GoldValidationError as exc:
        for violation in exc.violations:
            click.echo(f"violation: {violation}", err=True)
        click.echo(f"{len(exc.violations)} violation(s)", err=True)
        raise SystemExit(1) from exc
    click.echo(f"{suite}: {len(payloads)} annotation(s) valid")


@gold.command("convert")
@click.option("--suite", type=click.Choice(GOLD_SUITES), required=True)
@click.option("--input", "input_path", type=click.Path(path_type=Path), required=True)
@click.option("--gold", "gold_root", type=click.Path(path_type=Path), default=None)
@click.option("--corpus", "corpus", type=click.Path(path_type=Path), default=None)
@click.option("--version", default="1.0.0-draft", show_default=True)
@click.option(
    "--provenance",
    type=click.Choice(("synthetic", "real", "real-curated")),
    default="real",
    show_default=True,
)
def convert_cmd(
    suite: str,
    input_path: Path,
    gold_root: Path | None,
    corpus: Path | None,
    version: str,
    provenance: str,
) -> None:
    """Convert a filled annotation file into a suite gold set + content-hashed manifest."""
    root = gold_root if gold_root is not None else REPO_ROOT / "eval" / "gold"
    corpus_root = corpus if corpus is not None else runner.corpus_root_for(root)
    try:
        gold_suite = convert(
            suite, input_path, root, version=version, provenance=provenance, corpus_root=corpus_root
        )
    except GoldValidationError as exc:
        for violation in exc.violations:
            click.echo(f"violation: {violation}", err=True)
        click.echo(f"{len(exc.violations)} violation(s)", err=True)
        raise SystemExit(1) from exc
    for warning in gold_suite.warnings:
        click.echo(f"warning: {warning}")
    click.echo(
        f"{suite}: wrote {gold_suite.manifest.item_count} item(s) to {root / suite} "
        f"(content_hash={gold_suite.manifest.content_hash})"
    )


# ---------------------------------------------------------------------------
# double-annotate / reconcile (Wave 6b Task T2/1E, OI-33)
# ---------------------------------------------------------------------------


@gold.command("double-annotate")
@click.option("--suite", type=click.Choice(GOLD_SUITES), required=True)
@click.option("--gold", "gold_root", type=click.Path(path_type=Path), default=None)
@click.option("--corpus", "corpus", type=click.Path(path_type=Path), default=None)
@click.option("--out", "out", type=click.Path(path_type=Path), required=True)
@click.option(
    "--fraction",
    type=float,
    default=0.20,
    show_default=True,
    help=(
        "Sample fraction of the suite for blind double annotation. The default 0.20 (20%) "
        "is the ratified R2 mandate. For contradiction gold, ensure this is applied to "
        "POSITIVES specifically: pre-filter the suite to its positive pairs (expected != 'none') "
        "before running this command to satisfy the R2 requirement."
    ),
)
def double_annotate_cmd(
    suite: str, gold_root: Path | None, corpus: Path | None, out: Path, fraction: float
) -> None:
    """Draw a blind double-annotation sample; writes <out>/sample.jsonl (gold labels blanked)."""
    root = gold_root if gold_root is not None else REPO_ROOT / "eval" / "gold"
    corpus_root = corpus if corpus is not None else runner.corpus_root_for(root)
    try:
        result = double_annotate(root, suite, out, fraction=fraction, corpus_root=corpus_root)
    except GoldValidationError as exc:
        for violation in exc.violations:
            click.echo(f"violation: {violation}", err=True)
        click.echo(f"{len(exc.violations)} violation(s)", err=True)
        raise SystemExit(1) from exc
    click.echo(
        f"{suite}: sampled {len(result['sample_ids'])} of {suite} for blind double "
        f"annotation (fraction={fraction}) -> {result['sample_path']}"
    )


@gold.command("reconcile")
@click.option("--suite", type=click.Choice(GOLD_SUITES), required=True)
@click.option("--gold", "gold_root", type=click.Path(path_type=Path), default=None)
@click.option("--corpus", "corpus", type=click.Path(path_type=Path), default=None)
@click.option("--secondary", "secondary_path", type=click.Path(path_type=Path), required=True)
@click.option(
    "--adjudicated",
    type=int,
    default=None,
    help="Count of items a human actually adjudicated/fixed; defaults to the computed "
    "disagreement count when omitted.",
)
@click.option(
    "--write/--no-write",
    default=False,
    show_default=True,
    help="Persist the computed block into the suite's manifest.json annotation block.",
)
def reconcile_cmd(
    suite: str,
    gold_root: Path | None,
    corpus: Path | None,
    secondary_path: Path,
    adjudicated: int | None,
    write: bool,
) -> None:
    """Compute inter-annotator agreement for a double-annotation sample; optionally write it."""
    root = gold_root if gold_root is not None else REPO_ROOT / "eval" / "gold"
    corpus_root = corpus if corpus is not None else runner.corpus_root_for(root)
    try:
        block = reconcile(
            root,
            suite,
            secondary_path,
            corpus_root=corpus_root,
            adjudicated=adjudicated,
            write=write,
        )
    except GoldValidationError as exc:
        for violation in exc.violations:
            click.echo(f"violation: {violation}", err=True)
        click.echo(f"{len(exc.violations)} violation(s)", err=True)
        raise SystemExit(1) from exc
    click.echo(json.dumps(block, ensure_ascii=False, indent=2, sort_keys=True))
    if write:
        click.echo(f"{suite}: wrote annotation block to {root / suite / 'manifest.json'}")


# ---------------------------------------------------------------------------
# stratified-draw (Wave 6b Task T2/1E, OI-33 / M28-5)
# ---------------------------------------------------------------------------


@gold.command("stratified-draw")
@click.option("--suite", type=click.Choice(GOLD_SUITES), required=True)
@click.option(
    "--candidates",
    "candidates_path",
    type=click.Path(path_type=Path),
    required=True,
    help="JSONL of pre-gold candidate dicts carrying the suite's stratum fields.",
)
@click.option("--out", "out_path", type=click.Path(path_type=Path), required=True)
@click.option(
    "--target-counts",
    "target_counts_path",
    type=click.Path(path_type=Path),
    default=None,
    help="JSON {stratum_key: count} allow-list; omit to draw every candidate.",
)
def stratified_draw_cmd(
    suite: str, candidates_path: Path, out_path: Path, target_counts_path: Path | None
) -> None:
    """Stratified sample of a candidate pool; reports Design-§9 volume floor violations."""
    candidates = [
        json.loads(line)
        for line in jsonl_lines(Path(candidates_path).read_text(encoding="utf-8"))
        if line.strip()
    ]
    target_counts = None
    if target_counts_path is not None:
        target_counts = json.loads(Path(target_counts_path).read_text(encoding="utf-8"))
    drawn, counts = stratified_draw(suite, candidates, target_counts=target_counts)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in drawn) + ("\n" if drawn else ""),
        encoding="utf-8",
    )
    _, violations = stratified_draw_floor_violations(suite, drawn)
    click.echo(
        f"{suite}: drew {len(drawn)} candidate(s) -> {out_path}; "
        f"strata: {json.dumps(counts, ensure_ascii=False, sort_keys=True)}"
    )
    for violation in violations:
        click.echo(f"violation: {violation}", err=True)
    if violations:
        click.echo(
            f"{len(violations)} volume floor violation(s) — draw more before curating "
            "(informational; not a hard gate at draw time)",
            err=True,
        )


# ---------------------------------------------------------------------------
# mine-tensions (Wave 6b Task T2/1E, OI-33 / design §4)
# ---------------------------------------------------------------------------


@gold.command("mine-tensions")
@click.option(
    "--claims",
    "claims_path",
    type=click.Path(path_type=Path),
    required=True,
    help="JSONL claim-store snapshot (see km.evalx.goldtool module docstring for the shape).",
)
@click.option("--out", "out_path", type=click.Path(path_type=Path), required=True)
@click.option(
    "--passages",
    "passages_path",
    type=click.Path(path_type=Path),
    default=None,
    help="JSONL raw passage pairs for the arm-(c) LLM sub-pass "
    "({doc_a,text_a,doc_b,text_b,...}). Span-anchoring contract (T2 review Fix 2): "
    "if text_a/text_b are EXCERPTS (not the full canonical doc text), each pair MUST "
    "also carry doc_char_start_a/doc_char_start_b (the excerpt's offset into the doc "
    "— mirrors ExtractionPassage.doc_char_start), or the emitted candidate spans will "
    "be passage-relative, not doc-canonical, and get rejected by the OI-15 anchor "
    "check once loaded against the real corpus. Omitting doc_char_start_{a,b} is only "
    "correct when text_a/text_b ARE the full doc text (offset 0).",
)
@click.option(
    "--llm/--no-llm",
    "run_llm",
    default=False,
    show_default=True,
    help="Run the arm-(c) LLM 'find two statements that disagree' sub-pass over --passages "
    "(live LiteLLM call on the PHASE-RESOLVED generation endpoint — km-generate in the "
    "retrieval phase, [extraction].endpoint during ingestion; needs "
    "KM_LLM_BASE_URL/KM_LLM_API_KEY).",
)
def mine_tensions_cmd(
    claims_path: Path, out_path: Path, passages_path: Path | None, run_llm: bool
) -> None:
    """Three-arm contradiction-candidate mining over a claim-store snapshot (design §4)."""
    claims = [
        json.loads(line)
        for line in jsonl_lines(Path(claims_path).read_text(encoding="utf-8"))
        if line.strip()
    ]
    llm = None
    passages = None
    if run_llm and passages_path is None:
        # T2 review Fix 4 (Minor): --llm with no --passages has nothing to run the
        # sub-pass over — warn instead of silently no-opping (the offline arms still
        # run below; only the arm-(c) LLM sub-pass is skipped).
        click.echo(
            "warning: --llm was passed without --passages — the arm-(c) LLM "
            "sub-pass has no passage pairs to run over and will be skipped "
            "(no model call made); pass --passages to actually run it",
            err=True,
        )
    elif run_llm and passages_path is not None:
        from km.common import gateway_ledger
        from km.common.llm import LLMClient

        llm = LLMClient(purpose=gateway_ledger.PURPOSE_EVAL)  # OI-363
        passages = [
            json.loads(line)
            for line in jsonl_lines(Path(passages_path).read_text(encoding="utf-8"))
            if line.strip()
        ]
    result = mine_tensions(claims, passages=passages, llm=llm)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in result["candidates"])
        + ("\n" if result["candidates"] else ""),
        encoding="utf-8",
    )
    counts = result["counts"]
    click.echo(
        f"mine-tensions: {len(result['candidates'])} candidate(s) -> {out_path} "
        f"(a={counts['a']} b={counts['b']} c={counts['c']}, "
        f"dedup_dropped={result['dedup_dropped']})"
    )
