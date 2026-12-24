"""Two graders' readings of the SAME units, side by side — W8-2 step 4 lane C.

The viability question owner ruling 3 asks is: does a self-hosted grader read run 1's frozen
answers the way the Opus lanes read them? This module answers it with COUNTS and nothing else.

**There is no verdict here** (D-IMPL-278 decision 1): no bar, no floor, no PASS/FAIL, no
recommendation, no adjudicating vocabulary in the rendered report. Whether an agreement rate is
good enough is read at a sitting; this sheet's job is to put the two readings in the same units,
under the same definitions, with the CONTROL beside them.

**The control column** (Fable MAJOR-1). ``--control-floor grader-floor.json`` prints lane B's
Opus-vs-Opus per-criterion rates as a labelled control column next to each criterion, with its n,
its replica count and its canary rule, so the sheet never puts a local-vs-Opus rate beside an
Opus-vs-Opus rate computed on a different unit set under a different join. Two mechanics make the
comparison like-for-like:

* ``--join {auto,grading_id,unit_id}`` — every grading registry mints fresh nonces, so two runs of
  the same units share NO grading ids. ``unit_id`` joins on ``unit_id|canary`` exactly as lane B's
  ``fold_majority`` keys its replicas, which also lets THIS script compute an Opus-vs-Opus control
  today (``run1/grade`` vs ``run1/grade-repeat``). ``auto`` falls back to ``unit_id`` when the
  grading-id overlap is empty and records that it did.
* ``--units <file>`` — restrict BOTH sides to one unit-id set (the P6 seeded subset, say); the
  file's sha256 and the matched count go into the sheet.
* ``--canary-rule {exclude,include}`` — ONE rule, applied to every block on both sides and stated
  in the header, beside the control's own rule and whether they agree.

**The comparison is "model + framing"**, never "model". Side A (the Opus lanes) reads a whole
shard as an agent; side B (``grade_local``) sends one unit per request with the rubric as the
system message. The two differences are confounded by construction and the label says so
everywhere the readings are rendered.

Readings:

* coverage — units on each side, shared, one-side-only (recorded, never raised);
* per criterion exact agreement (``accuracy``, ``completeness``, ``hallucination``,
  ``abstention``, ``language_confirm``) over the units BOTH sides read, plus ±1 agreement for the
  two ordinal criteria;
* confusion tables for ``hallucination`` and ``abstention`` (A's value × B's value);
* class-multiset agreement via :func:`surge.score.classes_for_item`, each side's grades against
  the SHARED deterministic ``citecheck`` — so a class difference is a GRADE difference, the
  deterministic half being identical on both sides;
* canary agreement per side against the registry's owner grades;
* the same readings split per item language.

CLI::

    python -m surge.grader_agreement --a run1/grade/grades.jsonl --b local/grades.jsonl \
        --registry run1/grade/registry.json --pack eval/real/gold/surge/items.jsonl \
        --citecheck run1/grade/citecheck.jsonl \
        --out-md agreement.md --out-json agreement.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from surge.citecheck import CiteCheck, read_jsonl
from surge.grade_fold import ABSTENTION_VALUES, HALLUCINATION_VALUES
from surge.models import SurgeItem
from surge.score import CLASSES, classes_for_item

#: The comparison this module reports. Two things differ between the sides at once.
COMPARISON_LABEL = "model + framing"

#: Criteria compared. The two ordinal ones also get a ±1 reading.
CRITERIA = ("accuracy", "completeness", "hallucination", "abstention", "language_confirm")
ORDINAL = ("accuracy", "completeness")

#: Criteria the canary agreement is computed over (the grade_fold set).
CANARY_CRITERIA = ("accuracy", "hallucination", "completeness", "abstention")

NULL = "null"

#: lane B's ``grade_fold.fold_majority`` keys canaries separately (``unit_id|canary``) and so
#: INCLUDES them in the floor. Stated here so the sheet can say when the two rules differ.
CONTROL_CANARY_RULE = "include"


#: How the two sides' rows are joined. ``unit_id`` keys ``unit_id|canary`` — lane B's own key.
JOIN_KEYS = ("auto", "grading_id", "unit_id")


def join_key(row: Mapping[str, Any], join: str) -> str:
    if join == "grading_id":
        return str(row["grading_id"])
    return str(row["unit_id"]) + ("|canary" if row.get("canary") else "")


class Side:
    """One graded side: the folded rows, its header, and whatever names its grader."""

    def __init__(
        self,
        path: Path,
        *,
        label: str,
        model: str | None = None,
        header_path: Path | None = None,
    ) -> None:
        self.path = Path(path)
        self.label = label
        self.header: dict[str, Any] = {}
        self.rows: dict[str, dict[str, Any]] = {}
        self.row_list: list[dict[str, Any]] = []
        for row in read_jsonl(self.path):
            if row.get("kind") == "header":
                self.header = dict(row)
                continue
            self.rows[str(row["grading_id"])] = row
            self.row_list.append(row)
        # `grade_local` writes its own header BESIDE the lane files (a shard file is units only),
        # so the model name may live in a sibling header.json rather than in the fold's row 0.
        # Fable MAJOR-2: under the owner runline the lane files (and their header) sit ONE
        # directory below the folded grades, so the sidecar is searched in both places and may be
        # named outright with --a-header/--b-header.
        self.sidecar: dict[str, Any] = {}
        self.sidecar_path: Path | None = None
        candidates = [Path(header_path)] if header_path is not None else []
        candidates += [self.path.parent / "header.json", self.path.parent / "lanes" / "header.json"]
        for candidate in candidates:
            if not candidate.exists():
                continue
            try:
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            if isinstance(loaded, dict):
                self.sidecar = loaded
                self.sidecar_path = candidate
                break
        self.model = model or self.header.get("grader_model") or self.sidecar.get("grader_model")
        self.model_source = (
            "--model flag (operator assertion)"
            if model
            else "fold header"
            if self.header.get("grader_model")
            else f"sidecar {self.sidecar_path}"
            if self.sidecar.get("grader_model")
            else None
        )

    def keyed(self, join: str) -> dict[str, dict[str, Any]]:
        return {join_key(row, join): row for row in self.row_list}

    def provenance(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "label": self.label,
            "grader_model": self.model,
            "grader_model_source": self.model_source,
            "served_model": self.sidecar.get("served_model"),
            "endpoint_host": self.sidecar.get("endpoint_host"),
            "framing": self.sidecar.get("framing"),
            "code_sha": self.header.get("code_sha") or self.sidecar.get("code_sha"),
            "header_json": str(self.sidecar_path) if self.sidecar_path else None,
            "rubric_grader_sha": self.header.get("rubric_grader_sha")
            or self.sidecar.get("rubric_sha256"),
            "rows": len(self.rows),
        }


def _rate(agreed: int, compared: int) -> float | None:
    return round(agreed / compared, 4) if compared else None


def _criterion_block(
    a_rows: dict[str, dict[str, Any]], b_rows: dict[str, dict[str, Any]], shared: list[str]
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for criterion in CRITERIA:
        compared = agreed = within = one_sided = 0
        for gid in shared:
            va, vb = a_rows[gid].get(criterion), b_rows[gid].get(criterion)
            if va is None and vb is None:
                continue
            if va is None or vb is None:
                one_sided += 1
                continue
            compared += 1
            agreed += int(va == vb)
            if criterion in ORDINAL and isinstance(va, int) and isinstance(vb, int):
                within += int(abs(va - vb) <= 1)
        block: dict[str, Any] = {
            "compared": compared,
            "agreed": agreed,
            "rate": _rate(agreed, compared),
            "one_side_null": one_sided,
        }
        if criterion in ORDINAL:
            block["within_1"] = within
            block["within_1_rate"] = _rate(within, compared)
        out[criterion] = block
    return out


def _confusion(
    a_rows: dict[str, dict[str, Any]],
    b_rows: dict[str, dict[str, Any]],
    shared: list[str],
    criterion: str,
    values: tuple[str, ...],
) -> dict[str, dict[str, int]]:
    labels = (*values, NULL)
    table = {a: {b: 0 for b in labels} for a in labels}
    for gid in shared:
        va = a_rows[gid].get(criterion)
        vb = b_rows[gid].get(criterion)
        if va is None and vb is None:
            continue
        table[str(va) if va is not None else NULL][str(vb) if vb is not None else NULL] += 1
    return table


def _canary_block(side: Side, registry: dict[str, Any]) -> dict[str, Any]:
    """One side's canaries against the owner's frozen grades, keyed by ITS registry's gids."""
    canaries: dict[str, Any] = registry.get("canaries") or {}
    per: dict[str, dict[str, Any]] = {c: {"compared": 0, "agreed": 0} for c in CANARY_CRITERIA}
    items: list[dict[str, Any]] = []
    for gid, meta in sorted(canaries.items()):
        row = side.rows.get(gid)
        detail: dict[str, Any] = {
            "grading_id": gid,
            "item_id": meta.get("item_id"),
            "graded": row is not None,
        }
        owner = dict(meta.get("owner_grades") or {})
        if row is not None:
            for criterion in CANARY_CRITERIA:
                if criterion not in owner:
                    continue
                got = row.get(criterion)
                per[criterion]["compared"] += 1
                per[criterion]["agreed"] += int(got == owner[criterion])
                detail[criterion] = {"owner": owner[criterion], "grader": got}
        items.append(detail)
    for stats in per.values():
        stats["rate"] = _rate(int(stats["agreed"]), int(stats["compared"]))
    return {"per_criterion": per, "items": items, "n_canaries": len(canaries)}


def _class_block(
    items: dict[str, SurgeItem],
    checks: dict[str, CiteCheck],
    a_rows: dict[str, dict[str, Any]],
    b_rows: dict[str, dict[str, Any]],
    shared: list[str],
) -> tuple[dict[str, Any], dict[str, tuple[set[str], set[str]]]]:
    """Class sets per side on the SHARED deterministic citecheck, and their agreement."""
    per_class = {c: {"both": 0, "a_only": 0, "b_only": 0, "neither": 0} for c in CLASSES}
    per_item: dict[str, tuple[set[str], set[str]]] = {}
    agreed = compared = 0
    a_multiset: dict[str, int] = defaultdict(int)
    b_multiset: dict[str, int] = defaultdict(int)
    skipped: list[str] = []
    for gid in shared:
        row_a, row_b = a_rows[gid], b_rows[gid]
        if row_a.get("canary") or row_b.get("canary"):
            # A canary's unit_id is its item's, so a canary and its twin would be ONE unit_id
            # counted twice. This block therefore always excludes them and says so.
            continue
        unit_id = str(row_a["unit_id"])
        item = items.get(unit_id)
        check = checks.get(unit_id)
        if item is None or check is None:
            skipped.append(unit_id)
            continue
        set_a = set(classes_for_item(item, check, row_a)[0])
        set_b = set(classes_for_item(item, check, row_b)[0])
        per_item[unit_id] = (set_a, set_b)
        compared += 1
        agreed += int(set_a == set_b)
        for cls in CLASSES:
            in_a, in_b = cls in set_a, cls in set_b
            key = "both" if in_a and in_b else "a_only" if in_a else "b_only" if in_b else "neither"
            per_class[cls][key] += 1
        for cls in set_a:
            a_multiset[cls] += 1
        for cls in set_b:
            b_multiset[cls] += 1
    block = {
        "items_compared": compared,
        "class_set_exact_agreement": {
            "compared": compared,
            "agreed": agreed,
            "rate": _rate(agreed, compared),
        },
        "per_class": per_class,
        "multiset_a": {c: a_multiset.get(c, 0) for c in CLASSES},
        "multiset_b": {c: b_multiset.get(c, 0) for c in CLASSES},
        "skipped_no_item_or_citecheck": sorted(skipped),
        "canary_rule": "exclude (a canary's unit_id is its item's — including it double-counts)",
    }
    return block, per_item


def read_units_filter(path: Path) -> tuple[set[str], str, int]:
    """A unit-id set from a plain list or a jsonl carrying ``unit_id``; plus the file's sha256."""
    raw = Path(path).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    ids: set[str] = set()
    for line in raw.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and obj.get("unit_id"):
                ids.add(str(obj["unit_id"]))
            continue
        ids.add(line)
    return ids, sha, len(ids)


def control_block(path: Path) -> dict[str, Any]:
    """Lane B's Opus-vs-Opus floor, rendered as a CONTROL column (Fable MAJOR-1).

    It is copied, never recomputed: the floor is produced by ``grade_fold.fold_majority`` over
    replicas of one grader and this sheet has no business re-deriving it. What this function does
    add is the label a reader needs to know what the column IS — n, replicas, grader, canary rule.
    """
    floor = json.loads(Path(path).read_text(encoding="utf-8"))
    per: dict[str, dict[str, Any]] = {}
    for criterion, block in (floor.get("per_criterion") or {}).items():
        per[criterion] = {
            "pairs": block.get("pairs"),
            "rate": block.get("rate"),
            "within_1_rate": block.get("rate_within_1"),
        }
    n_units = floor.get("n_units")
    grader = floor.get("grader_model")
    return {
        "path": str(path),
        "label": f"{grader or 'same grader'} vs itself (lane B floor), n={n_units}",
        "grader_model": grader,
        "replicas": floor.get("replicas"),
        "n_units": n_units,
        "rubric_sha256": floor.get("rubric_sha256"),
        "canary_rule": CONTROL_CANARY_RULE,
        "join": "unit_id",
        "per_criterion": per,
    }


def build_report(
    *,
    a_path: Path,
    b_path: Path,
    registry_path: Path,
    pack_path: Path,
    citecheck_path: Path,
    canaries_path: Path | None = None,
    b_registry_path: Path | None = None,
    a_header: Path | None = None,
    b_header: Path | None = None,
    a_label: str = "a",
    b_label: str = "b",
    a_model: str | None = None,
    b_model: str | None = None,
    join: str = "auto",
    units_path: Path | None = None,
    control_floor_path: Path | None = None,
    canary_rule: str = "exclude",
) -> dict[str, Any]:
    from datetime import UTC, datetime

    side_a = Side(Path(a_path), label=a_label, model=a_model, header_path=a_header)
    side_b = Side(Path(b_path), label=b_label, model=b_model, header_path=b_header)
    registry = json.loads(Path(registry_path).read_text(encoding="utf-8"))
    b_registry = (
        json.loads(Path(b_registry_path).read_text(encoding="utf-8"))
        if b_registry_path is not None
        else registry
    )
    items = {r["id"]: SurgeItem.model_validate(r) for r in read_jsonl(Path(pack_path))}
    checks = {
        str(r["unit_id"]): CiteCheck.model_validate(r) for r in read_jsonl(Path(citecheck_path))
    }

    # ---- the join (Fable MAJOR-1) -------------------------------------------------------
    gid_overlap = len(set(side_a.rows) & set(side_b.rows))
    join_auto_reason: str | None = None
    if join == "auto":
        join = "grading_id" if gid_overlap else "unit_id"
        join_auto_reason = f"grading-id overlap {gid_overlap}; " + (
            "the two sides share a registry, so the nonce-keyed ids join directly"
            if gid_overlap
            else "every registry mints fresh nonces, so the sides share NO grading ids and "
            "the join falls back to unit_id|canary — lane B's own replica key"
        )
    a_rows = side_a.keyed(join)
    b_rows = side_b.keyed(join)
    shared_all = sorted(set(a_rows) & set(b_rows))

    # ---- the unit filter (Fable MAJOR-1: read the control's own units) ------------------
    units_filter: dict[str, Any] | None = None
    if units_path is not None:
        wanted, sha, n_requested = read_units_filter(Path(units_path))
        shared_all = [k for k in shared_all if str(a_rows[k]["unit_id"]) in wanted]
        units_filter = {
            "path": str(units_path),
            "sha256": sha,
            "requested": n_requested,
            "matched": len({str(a_rows[k]["unit_id"]) for k in shared_all}),
        }

    # ---- ONE canary rule, on both sides, stated ----------------------------------------
    if canary_rule not in ("exclude", "include"):
        raise ValueError(f"--canary-rule must be exclude|include, got {canary_rule!r}")
    compared_keys = (
        shared_all
        if canary_rule == "include"
        else [k for k in shared_all if not (a_rows[k].get("canary") or b_rows[k].get("canary"))]
    )

    classes, per_item = _class_block(items, checks, a_rows, b_rows, shared_all)

    per_language: dict[str, Any] = {}
    by_language: dict[str, list[str]] = defaultdict(list)
    for key in compared_keys:
        item = items.get(str(a_rows[key]["unit_id"]))
        if item is not None:
            by_language[item.language].append(key)
    for language, keys in sorted(by_language.items()):
        lang_items = [str(a_rows[k]["unit_id"]) for k in keys]
        agreed = sum(
            1 for uid in lang_items if uid in per_item and per_item[uid][0] == per_item[uid][1]
        )
        compared = sum(1 for uid in lang_items if uid in per_item)
        per_language[language] = {
            "items": len(keys),
            "per_criterion": _criterion_block(a_rows, b_rows, keys),
            "class_set_exact_agreement": {
                "compared": compared,
                "agreed": agreed,
                "rate": _rate(agreed, compared),
            },
        }

    canaries_block: dict[str, Any] = {
        "a": _canary_block(side_a, registry),
        "b": _canary_block(side_b, b_registry),
        "b_registry": str(b_registry_path or registry_path),
    }
    if canaries_path is not None:
        file_ids = {str(r.get("item_id")) for r in read_jsonl(Path(canaries_path))}
        registry_ids = {
            str(meta.get("item_id")) for meta in (registry.get("canaries") or {}).values()
        }
        canaries_block["file_item_ids_match_registry"] = file_ids == registry_ids
        canaries_block["file_item_ids"] = sorted(file_ids)

    sha_a = side_a.provenance()["rubric_grader_sha"]
    sha_b = side_b.provenance()["rubric_grader_sha"]

    control = control_block(Path(control_floor_path)) if control_floor_path else None
    if control is not None:
        control["canary_rule_matches_this_sheet"] = control["canary_rule"] == canary_rule
        control["join_matches_this_sheet"] = control["join"] == join
        control["n_matches_this_sheet"] = control["n_units"] == len(compared_keys)

    return {
        "utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "comparison": COMPARISON_LABEL,
        "comparison_note": (
            "side A and side B differ in grader MODEL and in FRAMING (whole-shard agent read vs "
            "one unit per request); the two are confounded by construction"
        ),
        "sides": {"a": side_a.provenance(), "b": side_b.provenance()},
        "join": join,
        "join_auto_reason": join_auto_reason,
        "grading_id_overlap": gid_overlap,
        "canary_rule": canary_rule,
        "units_filter": units_filter,
        "control": control,
        "rubric_sha_match": bool(sha_a and sha_b and sha_a == sha_b),
        "registry": str(registry_path),
        "pack": str(pack_path),
        "coverage": {
            "a_rows": len(a_rows),
            "b_rows": len(b_rows),
            "shared": len(shared_all),
            "a_only": len(set(a_rows) - set(b_rows)),
            "b_only": len(set(b_rows) - set(a_rows)),
            "compared_under_canary_rule": len(compared_keys),
            "registry_items_sent": registry.get("items_sent"),
        },
        "per_criterion": _criterion_block(a_rows, b_rows, compared_keys),
        "confusion": {
            "hallucination": _confusion(
                a_rows, b_rows, compared_keys, "hallucination", HALLUCINATION_VALUES
            ),
            "abstention": _confusion(
                a_rows, b_rows, compared_keys, "abstention", ABSTENTION_VALUES
            ),
        },
        "classes": classes,
        "canaries": canaries_block,
        "per_language": per_language,
    }


def _table(rows: list[list[str]], head: list[str]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join(["---"] * len(head)) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return out


def render_markdown(report: dict[str, Any]) -> str:
    a = report["sides"]["a"]
    b = report["sides"]["b"]
    control = report.get("control")
    lines = [
        "# Grader agreement — two readings of the same units",
        "",
        f"Generated {report['utc']}. Comparison: **{report['comparison']}**.",
        f"{report['comparison_note']}.",
        "",
        "Counts only — this sheet carries no bar and no outcome (D-IMPL-278 decision 1).",
        "",
        f"Join: **{report['join']}**"
        + (f" ({report['join_auto_reason']})" if report.get("join_auto_reason") else "")
        + f". Canary rule: **{report['canary_rule']}**, applied identically to both sides.",
        "",
        *(
            [
                f"Unit filter: `{report['units_filter']['path']}` "
                f"(sha256 `{report['units_filter']['sha256'][:12]}`, "
                f"{report['units_filter']['matched']} of "
                f"{report['units_filter']['requested']} unit ids matched).",
                "",
            ]
            if report.get("units_filter")
            else []
        ),
        "## Sides",
        "",
        *_table(
            [
                [
                    side["label"],
                    str(side["grader_model"]),
                    str(side["grader_model_source"]),
                    str(side["served_model"]),
                    str(side["endpoint_host"]),
                    str(side["framing"]),
                    str(side["rubric_grader_sha"])[:12],
                    str(side["code_sha"])[:12],
                    str(side["rows"]),
                ]
                for side in (a, b)
            ],
            [
                "side",
                "grader_model",
                "named by",
                "served_model",
                "endpoint host",
                "framing",
                "rubric sha",
                "code sha",
                "rows",
            ],
        ),
        "",
        f"Rubric sha identical on both sides: `{report['rubric_sha_match']}`.",
        "",
        "## Coverage",
        "",
        *_table(
            [[k, str(v)] for k, v in report["coverage"].items()],
            ["reading", "n"],
        ),
        "",
        f"## Per-criterion agreement (units both sides read, canaries {report['canary_rule']}d)",
        "",
        *(
            [
                f"Control column: **{control['label']}** — {control['replicas']} replicas, "
                f"join `{control['join']}`, canaries `{control['canary_rule']}`, from "
                f"`{control['path']}`.",
                "",
                "Same-units caveats: canary rule same as this sheet "
                f"`{control['canary_rule_matches_this_sheet']}`, join same "
                f"`{control['join_matches_this_sheet']}`, n same "
                f"`{control['n_matches_this_sheet']}`.",
                "",
            ]
            if control
            else [
                "No control column: `--control-floor` was not given, so nothing on this sheet "
                "says how much ONE grader disagrees with itself on these units.",
                "",
            ]
        ),
        *_table(
            [
                [
                    criterion,
                    str(block["compared"]),
                    str(block["agreed"]),
                    str(block["rate"]),
                    str(block.get("within_1", "—")),
                    str(block.get("within_1_rate", "—")),
                    str(block["one_side_null"]),
                    str((control["per_criterion"].get(criterion) or {}).get("rate", "—"))
                    if control
                    else "—",
                    str((control["per_criterion"].get(criterion) or {}).get("within_1_rate", "—"))
                    if control
                    else "—",
                ]
                for criterion, block in report["per_criterion"].items()
            ],
            [
                "criterion",
                "compared",
                "exact",
                "exact rate",
                "±1",
                "±1 rate",
                "one side null",
                "control rate",
                "control ±1 rate",
            ],
        ),
        "",
    ]
    for criterion in ("hallucination", "abstention"):
        table = report["confusion"][criterion]
        cols = list(next(iter(table.values())).keys())
        lines += [
            f"## Confusion — {criterion} (rows = side A, columns = side B)",
            "",
            *_table(
                [[row, *[str(table[row][c]) for c in cols]] for row in table],
                ["A \\ B", *cols],
            ),
            "",
        ]
    classes = report["classes"]
    lines += [
        "## Class sets (each side's grades over the SHARED deterministic citecheck)",
        "",
        f"Items compared: {classes['items_compared']}. "
        f"Class set identical on both sides: {classes['class_set_exact_agreement']['agreed']} "
        f"(rate {classes['class_set_exact_agreement']['rate']}).",
        "",
        *_table(
            [
                [
                    cls,
                    str(classes["multiset_a"][cls]),
                    str(classes["multiset_b"][cls]),
                    str(classes["per_class"][cls]["both"]),
                    str(classes["per_class"][cls]["a_only"]),
                    str(classes["per_class"][cls]["b_only"]),
                ]
                for cls in CLASSES
            ],
            ["class", "A total", "B total", "both", "A only", "B only"],
        ),
        "",
        "## Canaries (each side against the owner's frozen grades)",
        "",
        *_table(
            [
                [
                    side,
                    criterion,
                    str(block["per_criterion"][criterion]["compared"]),
                    str(block["per_criterion"][criterion]["agreed"]),
                    str(block["per_criterion"][criterion]["rate"]),
                ]
                for side, block in (("a", report["canaries"]["a"]), ("b", report["canaries"]["b"]))
                for criterion in CANARY_CRITERIA
            ],
            ["side", "criterion", "compared", "agreed", "rate"],
        ),
        "",
        "## Per language",
        "",
        *_table(
            [
                [
                    language,
                    str(block["items"]),
                    str(block["per_criterion"]["accuracy"]["rate"]),
                    str(block["per_criterion"]["completeness"]["rate"]),
                    str(block["per_criterion"]["hallucination"]["rate"]),
                    str(block["per_criterion"]["abstention"]["rate"]),
                    str(block["class_set_exact_agreement"]["rate"]),
                ]
                for language, block in report["per_language"].items()
            ],
            [
                "language",
                "items",
                "accuracy",
                "completeness",
                "hallucination",
                "abstention",
                "class set",
            ],
        ),
        "",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.grader_agreement",
        description="Agreement between two graders' readings of the same surge units. "
        "Counts only — no verdict.",
    )
    ap.add_argument("--a", required=True, type=Path, help="side A grades.jsonl (folded)")
    ap.add_argument("--b", required=True, type=Path, help="side B grades.jsonl (folded)")
    ap.add_argument("--registry", required=True, type=Path)
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument(
        "--citecheck",
        required=True,
        type=Path,
        help="the run's citecheck.jsonl — the deterministic half is SHARED by both sides",
    )
    ap.add_argument("--canaries", type=Path, default=None)
    ap.add_argument(
        "--b-registry",
        type=Path,
        default=None,
        help="side B's own registry when it was graded under a different nonce set "
        "(its canaries are keyed by ITS grading ids)",
    )
    ap.add_argument("--a-header", type=Path, default=None, help="side A's grade_local header.json")
    ap.add_argument("--b-header", type=Path, default=None, help="side B's grade_local header.json")
    ap.add_argument(
        "--join",
        choices=JOIN_KEYS,
        default="auto",
        help="how the two sides' rows are joined; unit_id keys `unit_id|canary` (lane B's key). "
        "auto falls back to unit_id when the grading-id overlap is 0",
    )
    ap.add_argument(
        "--units",
        type=Path,
        default=None,
        help="restrict BOTH sides to these unit ids (one per line, or jsonl with unit_id)",
    )
    ap.add_argument(
        "--control-floor",
        type=Path,
        default=None,
        help="lane B's grader-floor.json — printed as a labelled CONTROL column",
    )
    ap.add_argument("--canary-rule", choices=("exclude", "include"), default="exclude")
    ap.add_argument("--a-label", default="a")
    ap.add_argument("--b-label", default="b")
    ap.add_argument("--a-model", default=None)
    ap.add_argument("--b-model", default=None)
    ap.add_argument("--out-md", required=True, type=Path)
    ap.add_argument("--out-json", required=True, type=Path)
    args = ap.parse_args(argv)

    report = build_report(
        a_path=args.a,
        b_path=args.b,
        registry_path=args.registry,
        pack_path=args.pack,
        citecheck_path=args.citecheck,
        canaries_path=args.canaries,
        a_label=args.a_label,
        b_label=args.b_label,
        a_model=args.a_model,
        b_model=args.b_model,
        b_registry_path=args.b_registry,
        a_header=args.a_header,
        b_header=args.b_header,
        join=args.join,
        units_path=args.units,
        control_floor_path=args.control_floor,
        canary_rule=args.canary_rule,
    )
    # Fable MAJOR-2: the sheet that goes to the sitting must NAME the grader it read. A missing
    # name is loud on stderr; the exit code does not move (that would be a bar).
    for key in ("a", "b"):
        side = report["sides"][key]
        if not side["grader_model"]:
            print(
                f"WARNING: side {key} ({side['label']}) names no grader_model — no fold header, "
                f"no header.json beside {side['path']} or in its lanes/ subdirectory, and no "
                f"--{key}-model given. The sheet will record it as null.",
                file=sys.stderr,
            )
    if not report.get("control"):
        print(
            "WARNING: no --control-floor given — this sheet carries no Opus-vs-Opus column, so "
            "its agreement rates stand beside nothing.",
            file=sys.stderr,
        )
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_md.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    args.out_md.write_text(render_markdown(report), encoding="utf-8")
    print(
        json.dumps(
            {
                "join": report["join"],
                "shared": report["coverage"]["shared"],
                "compared": report["coverage"]["compared_under_canary_rule"],
                "per_criterion": {k: v["rate"] for k, v in report["per_criterion"].items()},
                "class_set": report["classes"]["class_set_exact_agreement"]["rate"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
