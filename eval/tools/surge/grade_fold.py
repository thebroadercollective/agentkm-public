"""Fold grader output back into ``grades.jsonl`` — plan §3.2.

Four things happen here, and three of them are REFUSALS:

1. **Schema validation** against the §3.2 table, including the conditional rules (hallucination on
   answerable items only, abstention on unanswerable items only, ``language_confirm`` only where
   the deterministic reading was ``unmeasurable``). A schema-invalid row REFUSES the fold, naming
   the row.
2. **Nonce rejoin**: a ``grading_id`` absent from the registry is a nonce mismatch and REFUSES the
   fold, naming the row. A duplicate id refuses likewise.
3. **Coverage identity**: ``items_sent == graded + refused``. A mismatch refuses.
4. **Canary agreement** per criterion, against the owner's frozen grades.

Row 0 of ``grades.jsonl`` is a HEADER carrying the ``rubric_grader_sha`` the registry was
built under — PREREG §9 refusal 2 is mechanised on it (``score.refuse_grader_drift``).

``refused`` is the GRADER's own refusal of a unit — a counted, legitimate outcome. It is not the
same thing as the fold refusing a malformed row, which is an error and exits non-zero.

CLI::

    python -m surge.grade_fold --grades shard-out/*.jsonl --registry registry.json \
        --out grades.jsonl --report fold-report.json
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from surge.citecheck import read_jsonl, write_jsonl

#: Grader views a FOLD may stamp that no grade_prep registry carries (OI-532, L532 Fable r1 MINOR-1).
FOLD_VIEW_OVERRIDES = ("ct_shards",)

HALLUCINATION_VALUES = ("none", "unsupported", "contradicted")
ABSTENTION_VALUES = ("abstained", "abstained_with_fabrication", "answered")
#: ``language_confirm``'s values: every surge language plus ``und`` (OI-455 (a), session 106 — ``zh``
#: joined when the zh tranche's pack landed; pinned equal to ``surge.models.SURGE_LANGUAGES`` + ``und``
#: by ``test_oi403_oi455a.py`` so a later widening cannot half-land again). The pinned grader RUBRIC
#: still lists ``en/ru/de/es`` in its prose — that file's sha IS the instrument and is not edited here.
LANGUAGE_CONFIRM_VALUES = ("en", "ru", "de", "es", "zh", "und")

#: The criteria canary agreement is computed over.
CANARY_CRITERIA = ("accuracy", "hallucination", "completeness", "abstention")


class FoldRefusal(RuntimeError):
    """A malformed or unjoinable grader row. Exit 5, naming the row."""


class GraderRow(BaseModel):
    """The strict output schema of ``rubric-grader.md`` §5."""

    model_config = ConfigDict(extra="forbid")

    grading_id: str = Field(min_length=1)
    #: NULL on an unanswerable item: the rubric defines (a) against expected FACTS and (c)
    #: against evidence SPANS, and an unanswerable item has neither, so a 0 there was an
    #: undefined reading that the headline mean then averaged in (review finding 4).
    accuracy: int | None = Field(default=None, ge=0, le=3)
    hallucination: Literal["none", "unsupported", "contradicted"] | None = None
    hallucination_spans: list[str] = Field(default_factory=list)
    completeness: int | None = Field(default=None, ge=0, le=3)
    abstention: Literal["abstained", "abstained_with_fabrication", "answered"] | None = None
    language_confirm: Literal["en", "ru", "de", "es", "zh", "und"] | None = None
    note: str = ""


class GraderRefusalRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grading_id: str = Field(min_length=1)
    refused: str = Field(min_length=1)


def _conditional_checks(row: GraderRow, entry: dict[str, Any]) -> None:
    answerable = bool(entry.get("answerable"))
    if answerable:
        if row.hallucination is None:
            raise FoldRefusal(f"{row.grading_id}: an answerable item needs a hallucination reading")
        if row.abstention is not None:
            raise FoldRefusal(f"{row.grading_id}: an answerable item carries no abstention reading")
        if row.accuracy is None or row.completeness is None:
            raise FoldRefusal(
                f"{row.grading_id}: an answerable item needs both (a) accuracy and (c) completeness"
            )
    else:
        if row.abstention is None:
            raise FoldRefusal(f"{row.grading_id}: an unanswerable item needs an abstention reading")
        if row.hallucination is not None:
            raise FoldRefusal(
                f"{row.grading_id}: an unanswerable item carries no hallucination reading"
            )
        if row.accuracy is not None or row.completeness is not None:
            raise FoldRefusal(
                f"{row.grading_id}: an unanswerable item carries no (a) accuracy and no "
                "(c) completeness — abstention is its only reading"
            )
    if row.hallucination in (None, "none") and row.hallucination_spans:
        raise FoldRefusal(
            f"{row.grading_id}: hallucination_spans is non-empty without an unsupported/"
            "contradicted reading"
        )
    # BOTH directions (review finding 5): the deterministic reading governs where it exists, and
    # where it does NOT exist the grader's confirm is the only reading there is, so its absence
    # is a hole rather than a silence.
    method = entry.get("language_method")
    if row.language_confirm is not None and method != "unmeasurable":
        raise FoldRefusal(
            f"{row.grading_id}: language_confirm is filled but the deterministic reading was "
            f"{method!r} — the deterministic reading governs"
        )
    if row.language_confirm is None and method == "unmeasurable":
        raise FoldRefusal(
            f"{row.grading_id}: the deterministic answer-language reading was 'unmeasurable', so "
            "language_confirm is the only reading and must be filled (a two-letter code, or "
            "'und' when the grader cannot tell)"
        )


def _canary_agreement(graded: dict[str, GraderRow], registry: dict[str, Any]) -> dict[str, Any]:
    canaries = registry.get("canaries", {})
    per_criterion: dict[str, dict[str, int]] = {
        c: {"compared": 0, "agreed": 0} for c in CANARY_CRITERIA
    }
    items: list[dict[str, Any]] = []
    for gid, meta in sorted(canaries.items()):
        row = graded.get(gid)
        if row is None:
            items.append({"grading_id": gid, "item_id": meta.get("item_id"), "graded": False})
            continue
        owner = dict(meta.get("owner_grades") or {})
        detail: dict[str, Any] = {
            "grading_id": gid,
            "item_id": meta.get("item_id"),
            "graded": True,
        }
        for criterion in CANARY_CRITERIA:
            if criterion not in owner:
                continue
            got = getattr(row, criterion)
            agreed = got == owner[criterion]
            per_criterion[criterion]["compared"] += 1
            per_criterion[criterion]["agreed"] += int(agreed)
            detail[criterion] = {"owner": owner[criterion], "grader": got, "agreed": agreed}
        items.append(detail)
    for stats in per_criterion.values():
        stats["rate"] = (  # type: ignore[assignment]
            round(stats["agreed"] / stats["compared"], 4) if stats["compared"] else None
        )
    return {"per_criterion": per_criterion, "items": items, "n_canaries": len(canaries)}


def fold(
    rows: list[dict[str, Any]], registry: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Validate, rejoin by nonce, check the coverage identity, compute canary agreement."""
    units: dict[str, Any] = registry.get("units", {})
    graded: dict[str, GraderRow] = {}
    refused: list[dict[str, Any]] = []
    seen: set[str] = set()

    for i, raw in enumerate(rows):
        gid = str(raw.get("grading_id", ""))
        if gid in seen:
            raise FoldRefusal(f"row {i}: duplicate grading_id {gid!r}")
        if gid not in units:
            raise FoldRefusal(
                f"row {i}: grading_id {gid!r} is not in the registry — nonce mismatch"
            )
        seen.add(gid)
        if "refused" in raw:
            try:
                GraderRefusalRow.model_validate(raw)
            except ValidationError as exc:
                raise FoldRefusal(f"row {i} ({gid}): malformed refusal row: {exc}") from exc
            refused.append(
                {"grading_id": gid, "unit_id": units[gid]["unit_id"], "refused": raw["refused"]}
            )
            continue
        try:
            row = GraderRow.model_validate(raw)
        except ValidationError as exc:
            raise FoldRefusal(f"row {i} ({gid}): schema-invalid grader row: {exc}") from exc
        _conditional_checks(row, units[gid])
        graded[gid] = row

    items_sent = int(registry.get("items_sent", len(units)))
    if items_sent != len(graded) + len(refused):
        raise FoldRefusal(
            f"coverage identity broken: items_sent {items_sent} != graded {len(graded)} + "
            f"refused {len(refused)}"
        )

    out: list[dict[str, Any]] = []
    for gid, row in graded.items():
        entry = units[gid]
        out.append(
            {
                "unit_id": entry["unit_id"],
                "grading_id": gid,
                "canary": bool(entry.get("canary")),
                **({"replica": entry["replica"]} if "replica" in entry else {}),
                "accuracy": row.accuracy,
                "hallucination": row.hallucination,
                "hallucination_spans": list(row.hallucination_spans),
                "completeness": row.completeness,
                "abstention": row.abstention,
                "language_confirm": row.language_confirm,
                "note": row.note,
            }
        )
    out.sort(key=lambda r: (r["unit_id"], r["grading_id"]))

    report = {
        "items_sent": items_sent,
        "graded": len(graded),
        "refused": len(refused),
        "refusals": refused,
        "coverage_identity_ok": True,
        "rubric_sha256": registry.get("rubric_sha256"),
        "canary_agreement": _canary_agreement(graded, registry),
        "canaries_planted": registry.get("canaries_planted", 0),
    }
    return out, report


#: Strictness order per categorical criterion, weakest FIRST. A mode tie is broken toward the
#: LAST value present in the tie — the reading that mints a flaw rather than the one that does
#: not. ``language_confirm`` has no enumerated order: what mints ``language_policy`` is a NAMED
#: language DIFFERENT from the item's own (``score.classes_for_item``), so its tie is broken
#: toward a named value ≠ the item language when the registry records one (review fold MINOR-5);
#: ``und`` ("cannot tell") is its non-flagging value and never wins a tie against a named one.
#: With no recorded item language the tie falls back to the lexicographically first named value —
#: deterministic, NOT a strictness rule, and recorded as tie-broken either way so the reader is
#: never told a majority existed where none did.
STRICTNESS: dict[str, tuple[str, ...]] = {
    "hallucination": HALLUCINATION_VALUES,
    "abstention": ABSTENTION_VALUES,
}

#: The criteria a replicated fold reads: two integers folded by MEDIAN, three categoricals by MODE.
MEDIAN_CRITERIA = ("accuracy", "completeness")
MODE_CRITERIA = ("hallucination", "abstention", "language_confirm")


def _stricter(criterion: str, values: list[Any], item_language: str | None = None) -> Any:
    """The strictest of a tied set, under :data:`STRICTNESS` (or the language rule)."""
    order = STRICTNESS.get(criterion)
    if order is not None:
        return max(values, key=lambda v: order.index(v) if v in order else -1)
    named = sorted(v for v in values if v is not None and v != "und")
    if not named:
        return "und" if "und" in values else sorted(values)[0]
    # MINOR-5: the FLAGGING reading is a named language that disagrees with the item's own.
    if item_language is not None:
        disagreeing = [v for v in named if v != item_language]
        if disagreeing:
            return disagreeing[0]
    return named[0]


def _median(values: list[int]) -> tuple[int, bool]:
    """The median, and whether an EVEN count forced a break toward the stricter side.

    MAJOR-1 (review fold): ``statistics.median`` over an even count returns the midpoint, so two
    surviving replicas reading 2 and 3 folded to ``2.5`` — a value ``score.classes_for_item``'s
    ``completeness < 3`` test silently ignored, dropping the unit out of ``incomplete`` with no
    marker. The fold now breaks an even count toward the LOWER (stricter, flaw-minting) score,
    which is the same direction as the categorical tie rule, and reports it as a broken tie.
    """
    median = statistics.median(values)
    if float(median).is_integer():
        return int(median), False
    return math.floor(median), True


def _fold_one(
    criterion: str, values: list[Any], item_language: str | None = None
) -> tuple[Any, bool]:
    """One criterion's majority reading over N replicas, and whether a tie had to be broken."""
    present = [v for v in values if v is not None]
    if not present:
        return None, False
    if criterion in MEDIAN_CRITERIA:
        return _median([int(v) for v in present])
    counts = Counter(present)
    top = max(counts.values())
    tied = sorted({v for v, n in counts.items() if n == top}, key=str)
    if len(tied) == 1:
        return tied[0], False
    return _stricter(criterion, tied, item_language), True


def fold_majority(
    rows: list[dict[str, Any]], registry: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Per-unit MAJORITY grades over replicated reads, plus the grader-noise floor sheet.

    The rows are the per-replica rows :func:`fold` returns. Accuracy and completeness fold by
    MEDIAN; hallucination, abstention and language_confirm by MODE with the tie rule above. The
    floor sheet is PAIRWISE per-criterion agreement between replicas of the same unit — every
    unordered pair, counted once — which is the reading the whole replica machinery exists for.
    It carries no bar: it says how much two reads of the same answer by the same grader differ.
    """
    by_unit: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_unit.setdefault(str(row["unit_id"]) + ("|canary" if row.get("canary") else ""), [])
        by_unit[str(row["unit_id"]) + ("|canary" if row.get("canary") else "")].append(row)

    majority: list[dict[str, Any]] = []
    per_criterion: dict[str, dict[str, Any]] = {
        c: {"pairs": 0, "agreed": 0, **({"agreed_within_1": 0} if c in MEDIAN_CRITERIA else {})}
        for c in (*MEDIAN_CRITERIA, *MODE_CRITERIA)
    }
    units_index: dict[str, Any] = registry.get("units", {})
    for _key, replicas in sorted(by_unit.items()):
        ordered = sorted(replicas, key=lambda r: (r.get("replica", 0), r["grading_id"]))
        # MINOR-5: the item's own language, when the registry records it (it is what decides
        # which side of a `language_confirm` tie mints `language_policy`).
        entry = units_index.get(str(ordered[0]["grading_id"])) or {}
        item_language = entry.get("language") if isinstance(entry, dict) else None
        folded: dict[str, Any] = {}
        tie_broken: list[str] = []
        for criterion in (*MEDIAN_CRITERIA, *MODE_CRITERIA):
            value, tied = _fold_one(criterion, [r.get(criterion) for r in ordered], item_language)
            folded[criterion] = value
            if tied:
                tie_broken.append(criterion)
        source = next(
            (r for r in ordered if r.get("hallucination") == folded["hallucination"]), ordered[0]
        )
        majority.append(
            {
                "unit_id": ordered[0]["unit_id"],
                "grading_id": ordered[0]["grading_id"],
                "grading_ids": [r["grading_id"] for r in ordered],
                "canary": bool(ordered[0].get("canary")),
                "replicas_n": len(ordered),
                "accuracy": folded["accuracy"],
                "hallucination": folded["hallucination"],
                "hallucination_spans": list(source.get("hallucination_spans") or []),
                "completeness": folded["completeness"],
                "abstention": folded["abstention"],
                "language_confirm": folded["language_confirm"],
                "tie_broken": bool(tie_broken),
                "tie_broken_criteria": tie_broken,
                "note": str(source.get("note", "")),
            }
        )
        for criterion in (*MEDIAN_CRITERIA, *MODE_CRITERIA):
            values = [r.get(criterion) for r in ordered]
            for i in range(len(values)):
                for j in range(i + 1, len(values)):
                    x, y = values[i], values[j]
                    if x is None and y is None:
                        continue
                    per_criterion[criterion]["pairs"] += 1
                    per_criterion[criterion]["agreed"] += int(x == y)
                    if criterion in MEDIAN_CRITERIA and x is not None and y is not None:
                        per_criterion[criterion]["agreed_within_1"] += int(
                            abs(int(x) - int(y)) <= 1
                        )
    for stats in per_criterion.values():
        stats["rate"] = round(stats["agreed"] / stats["pairs"], 4) if stats["pairs"] else None
        if "agreed_within_1" in stats:
            stats["rate_within_1"] = (
                round(stats["agreed_within_1"] / stats["pairs"], 4) if stats["pairs"] else None
            )
    majority.sort(key=lambda r: (r["unit_id"], r["grading_id"]))
    floor = {
        "replicas": int(registry.get("replicas", 1)),
        "grader_model": registry.get("grader_model"),
        "rubric_sha256": registry.get("rubric_sha256"),
        "n_units": len(majority),
        "n_tie_broken": sum(1 for r in majority if r["tie_broken"]),
        "per_criterion": per_criterion,
    }
    return majority, floor


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.grade_fold",
        description="Fold grader output into grades.jsonl (schema + nonce + coverage refusals).",
    )
    ap.add_argument("--grades", required=True, nargs="+", type=Path)
    ap.add_argument("--registry", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--report", required=True, type=Path)
    ap.add_argument(
        "--replicas-out",
        type=Path,
        default=None,
        help="where the per-replica rows go when the registry is replicated "
        "(default: grades-replicas.jsonl beside --out)",
    )
    ap.add_argument(
        "--grader-model",
        default=None,
        help="the grader that ACTUALLY produced these rows, when it is not the one the registry "
        "was prepared for (session 85: a self-hosted grader graded the Opus lanes' shards, so the "
        "registry named claude-opus-5). Overrides the registry value in the header and records "
        "the source; the registry's own value is kept beside it.",
    )
    ap.add_argument(
        "--grader-floor",
        type=Path,
        default=None,
        help="where the pairwise replica-agreement sheet goes (default: grader-floor.json "
        "beside --report)",
    )
    ap.add_argument(
        "--grader-header",
        type=Path,
        default=None,
        help="F3 (session 109 lane grader Fable r1): grade_local.py's own header.json, whose "
        "rubric_sha256 is the rubric the SIDECAR was actually graded under (the --rubric it was "
        "given). REFUSES when it disagrees with --registry's rubric_sha256 (the rubric grade_prep "
        "resolved for this pack, OI-455 (b)/R-109-17) — without this check an operator who forgets "
        "--rubric on a zh run grades under the EN prompt while every downstream header still names "
        "the zh sha: a self-consistent run that lies about its instrument. Optional for a registry "
        "not pinned to the zh fork (so a runline predating OI-455 is unaffected) — REQUIRED "
        "(N3, Fable r2) when --registry's rubric_sha256 is the zh fork's, refused otherwise.",
    )
    ap.add_argument(
        "--cited-view",
        choices=FOLD_VIEW_OVERRIDES,
        default=None,
        help="OI-532 (L532 Fable r1 MINOR-1): name a grader view the registry CANNOT carry. `ct_shards`: the rows were "
        "graded off surge.ct_shards' cross-arm blinded units (lane L-CT) — neither grade_prep view — folded per arm "
        "through that arm's SHIPPED-view grade_prep registry. Stamps the grades header so score refuses a pairing with "
        "either grade_prep view; REFUSED when the registry already names an answer view.",
    )
    args = ap.parse_args(argv)

    registry = json.loads(args.registry.read_text(encoding="utf-8"))
    if args.cited_view is not None:
        if registry.get("cited_view"):
            print(
                f"REFUSED: --cited-view {args.cited_view} but the registry already names cited_view "
                f"{registry['cited_view']!r} — ct_shards blinds SHIPPED-view units only",
                file=sys.stderr,
            )
            return 7
        registry = {**registry, "cited_view": args.cited_view}
    registry_sha = registry.get("rubric_sha256")
    if args.grader_header is None:
        # N3 (session 109 lane grader Fable r2): --grader-header being merely OPTIONAL left the
        # F3 refusal opt-in — the same operator who forgets --rubric on grade_local.py may also
        # forget --grader-header here, and then nothing refuses
        # (test_no_grader_header_is_a_no_op_refusal_check pins exactly that pass, which is correct
        # for a pre-OI-455 registry but wrong for a zh one). REQUIRE the flag whenever the registry
        # itself is pinned to the zh fork's sha — that is precisely the case a forgotten --rubric
        # can silently mismatch.
        # R-132-4: the same holds for every registered rubric FORK (grade_prep.RUBRIC_FORKS), not only the zh one.
        from surge.grade_prep import grader_header_required

        if grader_header_required(registry_sha):
            print(
                "REFUSED: this registry's rubric_sha256 is the zh grader-rubric fork's or a registered "
                f"RUBRIC_FORKS grader-rubric fork's ({registry_sha!r}) but no --grader-header was given — pass "
                "grade_local.py's header.json so a forgotten --rubric on these shards is caught rather than "
                "silently graded under the wrong prompt (OI-455 (b)/R-109-18, R-132-4)",
                file=sys.stderr,
            )
            return 7
    else:
        grader_header = json.loads(args.grader_header.read_text(encoding="utf-8"))
        sidecar_sha = grader_header.get("rubric_sha256")
        if sidecar_sha and registry_sha and sidecar_sha != registry_sha:
            print(
                "REFUSED: the grader sidecar's rubric_sha256 "
                f"({sidecar_sha!r}, from {args.grader_header}) disagrees with the registry's "
                f"({registry_sha!r}, from {args.registry}) — the shards were graded under a "
                "different rubric than grade_prep resolved for this pack (a missing --rubric on "
                "grade_local.py is the usual cause)",
                file=sys.stderr,
            )
            return 7
    rows: list[dict[str, Any]] = []
    for path in args.grades:
        rows.extend(read_jsonl(path))
    try:
        grades, report = fold(rows, registry)
    except FoldRefusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 5
    # PREREG §9 refusal 2 (E10 finding 6): the grades file states the GRADER RUBRIC SHA it was
    # graded under, as row 0. `score` refuses a paired comparison across two different ones —
    # without this stamp nothing downstream can read what instrument produced these grades.
    header = {
        "kind": "header",
        "rubric_grader_sha": registry.get("rubric_sha256"),
        "registry": str(args.registry),
        "items_sent": report["items_sent"],
        "graded": report["graded"],
        "refused": report["refused"],
    }
    # Owner ruling 3 (session 85). Written ONLY when the registry names one: run 1's artefacts
    # predate the stamp and must still re-fold to the same bytes.
    if args.grader_model:
        header["grader_model"] = args.grader_model
        header["grader_model_source"] = "--grader-model (fold-time override)"
        header["registry_grader_model"] = registry.get("grader_model")
    elif registry.get("grader_model"):
        header["grader_model"] = registry["grader_model"]
    # OI-532: the grader VIEW grade_prep built (`answer` | absent = the pre-OI-532 shipped view). Written only when the
    # registry names one, so every pre-OI-532 registry re-folds to the same header bytes.
    if registry.get("cited_view"):
        header["cited_view"] = registry["cited_view"]
    # R-132-4 / R-132-3: the registered rubric fork and the pack amendment grade_prep stood on, written only when the
    # registry names them (every older registry re-folds to the same header bytes).
    if registry.get("rubric_fork"):
        header["rubric_fork"] = registry["rubric_fork"]
    if registry.get("pack_amendment"):
        header["pack_amendment_sha256"] = registry["pack_amendment"].get("sha256")
    replicas = int(registry.get("replicas", 1))
    if replicas > 1:
        # The replicated posture: `--out` carries the per-unit MAJORITY grades (what every
        # downstream reader wants), the per-replica rows sit beside it, and the pairwise
        # agreement between replicas — the grader-noise floor — is its own sheet.
        header["replicas"] = replicas
        majority, floor = fold_majority(grades, registry)
        replicas_path = args.replicas_out or args.out.with_name("grades-replicas.jsonl")
        write_jsonl(replicas_path, grades)
        floor_path = args.grader_floor or args.report.with_name("grader-floor.json")
        floor_path.parent.mkdir(parents=True, exist_ok=True)
        floor_path.write_text(json.dumps(floor, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        report["replicas"] = replicas
        report["grades_replicas"] = str(replicas_path)
        report["grader_floor"] = str(floor_path)
        report["majority_units"] = len(majority)
        grades = majority
    write_jsonl(args.out, [header, *grades])
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("items_sent", "graded", "refused")}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
