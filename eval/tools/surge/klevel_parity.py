"""k-level parity reading for the W8-2 surge pilot — plan §3.2, REPORT-ONLY.

The pilot runs the surge grading leg at widths k = 1 (twice), 2, 4 and 8 over the SAME 28-item
pack, same clone, no re-clone between levels. This module reads the run roots those legs wrote
(files only — no database, no model plane) and reports, per level against a reference level, the
five agreements of §3.2:

1. ``status`` equality (item-level);
2. citation-set agreement — the per-item set of ``(doc_sha256, char_start, char_end)``, exact-set
   equality count and mean Jaccard;
3. ``citecheck`` class-multiset agreement (exact equality count), ``null`` when either root has no
   ``citecheck.jsonl``;
4. answer-text agreement — exact equality count and a mean normalised similarity;
5. driver error rows and ``concurrency_failure``-class counts per level, the per-level
   ``max_in_flight_at_submit`` read from the records (the OI-390 width evidence) and the per-level
   ``units_failed``.

**Nothing here is a bar.** No threshold, no verdict, no PASS/FAIL token: the surge instrument is
report-only by owner charter (D-IMPL-278 decision 1). Greedy decoding is not batch-invariant on
this stack (OI-69), so answer text legitimately moves with batch composition — the reading wanted
is structural, and a diff is not a defect. The k = 1 repeat (``k1b``) is the noise floor every
higher level is read against.

CLI::

    python -m surge.klevel_parity --reference <run-root k1> \\
        --levels k1b=<root> k2=<root> k4=<root> k8=<root> \\
        --out <json> [--md <markdown>]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from km.retrieval.coverage import answer_body

#: The per-item citation identity this module compares. Deliberately NOT ``chunk_id`` — the
#: reading wanted is which raw span the answer stands on, which survives a re-chunk.
CITATION_KEY_FIELDS = ("doc_sha256", "char_start", "char_end")

#: How the answer-text similarity is computed, named in the output so no reader has to guess.
SIMILARITY_METHOD = (
    "difflib.SequenceMatcher(None, a, b).ratio() over whitespace-collapsed answer markdown"
)

#: The driver error class the concurrency leg mints when a unit exhausts its 429 retry budget.
CONCURRENCY_FAILURE_CLASS = "concurrency_failure"

CitationKey = tuple[str, int, int]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Every non-blank JSON line of ``path``, in file order."""
    rows: list[dict[str, Any]] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def normalise_text(text: str | None) -> str:
    """Whitespace-collapsed answer text — the form both text axes compare."""
    return " ".join((text or "").split())


def citation_key_set(record: dict[str, Any]) -> set[CitationKey]:
    """The ``(doc_sha256, char_start, char_end)`` set a record's citations carry."""
    keys: set[CitationKey] = set()
    for cite in record.get("citations") or []:
        if not isinstance(cite, dict):
            continue
        sha = cite.get("doc_sha256")
        start = cite.get("char_start")
        end = cite.get("char_end")
        if sha is None or start is None or end is None:
            continue
        keys.add((str(sha), int(start), int(end)))
    return keys


def status_of(record: dict[str, Any]) -> str | None:
    """The item's status, with an error row reading ``error`` (§3.2 axis 1's own enumeration)."""
    if record.get("error"):
        return "error"
    status = record.get("status")
    return None if status is None else str(status)


def error_class_of(record: dict[str, Any]) -> str | None:
    """The class name on a driver error row, ``None`` on a record that carried no error."""
    err = record.get("error")
    if not err:
        return None
    if isinstance(err, dict):
        return str(err.get("class") or "unknown")
    return "unknown"


def class_multiset(check: dict[str, Any]) -> tuple[str, ...]:
    """A citecheck row's ``post_check_classes`` as an order-insensitive multiset."""
    return tuple(sorted(str(c) for c in (check.get("post_check_classes") or [])))


def jaccard(a: set[CitationKey], b: set[CitationKey]) -> float:
    """Jaccard index, with two empty sets reading 1.0 (they agree exactly)."""
    if not a and not b:
        return 1.0
    union = a | b
    return len(a & b) / len(union)


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 6) if denominator else None


@dataclass
class RunRoot:
    """One level's run root, read from FILES only."""

    name: str
    path: Path
    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    citecheck: dict[str, dict[str, Any]] | None = None
    leg_summary: dict[str, Any] | None = None

    @property
    def has_citecheck(self) -> bool:
        return self.citecheck is not None

    def max_in_flight_at_submit(self) -> int | None:
        """The widest occupancy any unit saw at SUBMISSION — read from the records (OI-390)."""
        seen = [
            int(r["in_flight_at_submit"])
            for r in self.records.values()
            if r.get("in_flight_at_submit") is not None
        ]
        return max(seen) if seen else None

    def units_failed(self) -> int | None:
        """``units_failed`` as the leg wrote it; ``None`` when no ``leg-summary.json`` exists."""
        if self.leg_summary is None:
            return None
        value = self.leg_summary.get("units_failed")
        return None if value is None else int(value)

    def error_classes(self) -> dict[str, int]:
        counts = Counter(
            cls for r in self.records.values() if (cls := error_class_of(r)) is not None
        )
        return dict(sorted(counts.items()))


def load_run_root(path: Path | str, name: str | None = None) -> RunRoot:
    """Load ``raw.jsonl`` (header row skipped) plus, when present, citecheck and leg summary."""
    root = Path(path)
    raw_path = root / "raw.jsonl"
    if not raw_path.exists():
        raise FileNotFoundError(f"no raw.jsonl in run root {root}")
    records: dict[str, dict[str, Any]] = {}
    for row in read_jsonl(raw_path):
        if row.get("kind") == "header":
            continue
        unit_id = row.get("unit_id")
        if unit_id is None:
            continue
        records[str(unit_id)] = row

    citecheck: dict[str, dict[str, Any]] | None = None
    citecheck_path = root / "citecheck.jsonl"
    if citecheck_path.exists():
        citecheck = {
            str(row["unit_id"]): row
            for row in read_jsonl(citecheck_path)
            if row.get("unit_id") is not None
        }

    leg_summary: dict[str, Any] | None = None
    leg_path = root / "leg-summary.json"
    if leg_path.exists():
        leg_summary = json.loads(leg_path.read_text(encoding="utf-8"))

    return RunRoot(
        name=name or root.name,
        path=root,
        records=records,
        citecheck=citecheck,
        leg_summary=leg_summary,
    )


def level_counts(root: RunRoot) -> dict[str, Any]:
    """Axis 5 — the per-level counts, which need no reference to read."""
    classes = root.error_classes()
    return {
        "n_items": len(root.records),
        "error_rows": sum(classes.values()),
        "error_classes": classes,
        "concurrency_failure_rows": classes.get(CONCURRENCY_FAILURE_CLASS, 0),
        "max_in_flight_at_submit": root.max_in_flight_at_submit(),
        "units_failed": root.units_failed(),
    }


def compare(reference: RunRoot, level: RunRoot) -> dict[str, Any]:
    """The five §3.2 agreements of ``level`` against ``reference``, over the id intersection."""
    ref_ids = set(reference.records)
    lvl_ids = set(level.records)
    shared = sorted(ref_ids & lvl_ids)
    n = len(shared)

    status_equal = sum(
        1 for uid in shared if status_of(reference.records[uid]) == status_of(level.records[uid])
    )

    cite_exact = 0
    jaccards: list[float] = []
    for uid in shared:
        a = citation_key_set(reference.records[uid])
        b = citation_key_set(level.records[uid])
        if a == b:
            cite_exact += 1
        jaccards.append(jaccard(a, b))

    if reference.has_citecheck and level.has_citecheck:
        ref_check = reference.citecheck or {}
        lvl_check = level.citecheck or {}
        check_shared = [uid for uid in shared if uid in ref_check and uid in lvl_check]
        check_equal = sum(
            1
            for uid in check_shared
            if class_multiset(ref_check[uid]) == class_multiset(lvl_check[uid])
        )
        citecheck_axis: dict[str, Any] | None = {
            "n_compared": len(check_shared),
            "multiset_equal": check_equal,
            "multiset_equal_rate": _rate(check_equal, len(check_shared)),
        }
    else:
        citecheck_axis = None

    answer_exact = 0
    similarities: list[float] = []
    for uid in shared:
        # Session 112 lane L-COV: compare the COMPOSER's answers; the code-appended coverage line differs with the pool.
        ra, rb = reference.records[uid], level.records[uid]
        a = normalise_text(answer_body(ra.get("markdown"), ra.get("post_check")))
        b = normalise_text(answer_body(rb.get("markdown"), rb.get("post_check")))
        if a == b:
            answer_exact += 1
        similarities.append(SequenceMatcher(None, a, b).ratio())

    return {
        "n_reference_items": len(ref_ids),
        "n_level_items": len(lvl_ids),
        "n_compared": n,
        "only_in_reference": len(ref_ids - lvl_ids),
        "only_in_level": len(lvl_ids - ref_ids),
        "only_in_reference_ids": sorted(ref_ids - lvl_ids),
        "only_in_level_ids": sorted(lvl_ids - ref_ids),
        "status": {
            "equal": status_equal,
            "equal_rate": _rate(status_equal, n),
        },
        "citations": {
            "exact_set_equal": cite_exact,
            "exact_set_equal_rate": _rate(cite_exact, n),
            "mean_jaccard": _mean(jaccards),
        },
        "citecheck_classes": citecheck_axis,
        "answer_text": {
            "exact_equal": answer_exact,
            "exact_equal_rate": _rate(answer_exact, n),
            "mean_similarity": _mean(similarities),
        },
        "counts": level_counts(level),
    }


def build_report(reference_root: Path | str, levels: dict[str, Path | str]) -> dict[str, Any]:
    """The whole report: the reference's own counts plus one comparison block per level."""
    reference = load_run_root(reference_root, name="reference")
    return {
        "instrument": "klevel_parity",
        "report_only": True,
        "reference": {
            "path": str(Path(reference_root)),
            "counts": level_counts(reference),
            "has_citecheck": reference.has_citecheck,
        },
        "levels": {
            name: {
                "path": str(Path(path)),
                **compare(reference, load_run_root(path, name=name)),
            }
            for name, path in levels.items()
        },
        "method": {
            "citation_key": list(CITATION_KEY_FIELDS),
            "citation_set_similarity": "Jaccard over citation keys; two empty sets read 1.0",
            "citecheck_axis": (
                "order-insensitive multiset of citecheck post_check_classes; null when either "
                "root has no citecheck.jsonl"
            ),
            "answer_similarity": SIMILARITY_METHOD,
            "status_axis": "record status, with a driver error row reading 'error'",
            "units_failed_source": "leg-summary.json units_failed (null when absent)",
            "max_in_flight_source": "max in_flight_at_submit over the run root's records (OI-390)",
            "comparison_domain": "the intersection of unit ids present in both roots",
            "note": (
                "Report-only by owner charter (D-IMPL-278 decision 1): no bar, no threshold, no "
                "verdict. Greedy decoding is not batch-invariant on this stack (OI-69), so answer "
                "text legitimately moves with batch composition; a diff is not a defect."
            ),
        },
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def render_markdown(report: dict[str, Any]) -> str:
    """A compact table per axis. No verdict column exists, by charter."""
    levels: dict[str, Any] = report["levels"]
    names = list(levels)
    lines: list[str] = [
        "# k-level parity — surge pilot (REPORT-ONLY)",
        "",
        f"Reference run root: `{report['reference']['path']}`",
        "",
        "No number below is a bar and no diff below is a defect: this instrument is report-only "
        "(D-IMPL-278 decision 1). Answer text moves with batch composition on this stack (OI-69).",
        "",
        "## Coverage",
        "",
        "| level | compared | only in reference | only in level |",
        "|---|---|---|---|",
    ]
    for name in names:
        b = levels[name]
        lines.append(
            f"| {name} | {b['n_compared']} | {b['only_in_reference']} | {b['only_in_level']} |"
        )

    lines += [
        "",
        "## 1. Status agreement",
        "",
        "| level | equal | rate |",
        "|---|---|---|",
    ]
    for name in names:
        s = levels[name]["status"]
        lines.append(f"| {name} | {s['equal']} | {_fmt(s['equal_rate'])} |")

    lines += [
        "",
        "## 2. Citation-set agreement `(doc_sha256, char_start, char_end)`",
        "",
        "| level | exact-set equal | rate | mean Jaccard |",
        "|---|---|---|---|",
    ]
    for name in names:
        c = levels[name]["citations"]
        lines.append(
            f"| {name} | {c['exact_set_equal']} | {_fmt(c['exact_set_equal_rate'])} | "
            f"{_fmt(c['mean_jaccard'])} |"
        )

    lines += [
        "",
        "## 3. citecheck class-multiset agreement",
        "",
        "| level | compared | multiset equal | rate |",
        "|---|---|---|---|",
    ]
    for name in names:
        cc = levels[name]["citecheck_classes"]
        if cc is None:
            lines.append(f"| {name} | n/a | n/a | n/a |")
        else:
            lines.append(
                f"| {name} | {cc['n_compared']} | {cc['multiset_equal']} | "
                f"{_fmt(cc['multiset_equal_rate'])} |"
            )

    lines += [
        "",
        f"## 4. Answer-text agreement — similarity method: {SIMILARITY_METHOD}",
        "",
        "| level | exact equal | rate | mean similarity |",
        "|---|---|---|---|",
    ]
    for name in names:
        a = levels[name]["answer_text"]
        lines.append(
            f"| {name} | {a['exact_equal']} | {_fmt(a['exact_equal_rate'])} | "
            f"{_fmt(a['mean_similarity'])} |"
        )

    lines += [
        "",
        "## 5. Per-level counts (the reference row is the reference root itself)",
        "",
        "| level | items | error rows | concurrency_failure rows | units_failed | "
        "max_in_flight_at_submit | error classes |",
        "|---|---|---|---|---|---|---|",
    ]
    rows: list[tuple[str, dict[str, Any]]] = [("reference", report["reference"]["counts"])]
    rows += [(name, levels[name]["counts"]) for name in names]
    for name, counts in rows:
        classes = counts["error_classes"]
        rendered = ", ".join(f"{k}={v}" for k, v in classes.items()) if classes else "—"
        lines.append(
            f"| {name} | {counts['n_items']} | {counts['error_rows']} | "
            f"{counts['concurrency_failure_rows']} | {_fmt(counts['units_failed'])} | "
            f"{_fmt(counts['max_in_flight_at_submit'])} | {rendered} |"
        )
    lines.append("")
    return "\n".join(lines)


def parse_levels(pairs: list[str]) -> dict[str, Path]:
    """``name=path`` pairs, in the order given."""
    levels: dict[str, Path] = {}
    for pair in pairs:
        name, sep, path = pair.partition("=")
        if not sep or not name or not path:
            raise ValueError(f"--levels expects name=path, got {pair!r}")
        if name in levels:
            raise ValueError(f"--levels names {name!r} twice")
        levels[name] = Path(path)
    return levels


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.klevel_parity",
        description=(
            "Report-only k-level parity over surge pilot run roots (plan §3.2). "
            "No bar, no threshold, no verdict."
        ),
    )
    ap.add_argument("--reference", required=True, type=Path, help="the k = 1 run root")
    ap.add_argument(
        "--levels",
        required=True,
        nargs="+",
        metavar="NAME=ROOT",
        help="one name=run-root per level, e.g. k1b=… k2=… k4=… k8=…",
    )
    ap.add_argument("--out", required=True, type=Path, help="the JSON report to write")
    ap.add_argument("--md", type=Path, default=None, help="optional markdown report to write")
    args = ap.parse_args(argv)

    report = build_report(args.reference, dict(parse_levels(args.levels)))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    markdown = render_markdown(report)
    if args.md is not None:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(markdown + "\n", encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    sys.exit(main())
