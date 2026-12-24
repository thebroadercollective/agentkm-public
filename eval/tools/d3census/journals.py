"""F-CENSUS read A2 — the adjudication campaign journals (design: CENSUS-DESIGN.md, section 3).

    python -m d3census.journals --root <manifest root> --out <file>

Discovery is BY FILE NAME, never by directory: every file whose name ends in ``decisions.jsonl`` under the root, to
depth 3, is a decision journal. That covers the three layouts the manifest root holds:

    <root>/<campaign>/decisions.jsonl                          "dir"      (the standing weeks)
    <root>/<campaign>-decisions.jsonl                          "flat"     (a campaign logged into the root itself)
    <root>/archive-<stamp>/.../[<campaign>-]decisions.jsonl    "archive"

Sibling journals and the capture file are found by the WRITER's own path rules, restated here (this tool imports
nothing from the adjudication package; tests/unit/eval_tools/test_d3census_journals.py pins the restatement against
the writer's functions).

Bounded: at most ``--max-journals`` decision journals, depth 3, counters only. It never prints an item id, a pair
key, a name or a reply: the short-reply capture file (which can quote corpus names) is only LINE-COUNTED, never
parsed, and a file or directory name is printed only when it is a code-shaped token. Every ``*.jsonl`` within the
depth bound that matched no shape is counted and listed, and the directories the walk did not enter at the depth
bound are counted on the first output line (a journal below them is not read, but it is not missed silently: review
r2, finding 8). A manifest root that is not a directory is refused, never read as an empty census. A
record that cannot be read is counted and skipped, never fatal (registry row OI-903); a journal line is split on
the newline character only, so a text that holds U+2028 stays one record.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from km.common.jsonl import jsonl_lines

from . import NON_CODE, code

__all__ = [
    "NON_CODE",
    "Result",
    "census",
    "journal_path",
    "main",
    "render",
    "run",
    "short_reply_capture_path",
]

#: the suffixes the campaign passes to its journal-path rule
SIBLING_SUFFIXES = ("firstpass", "verifier", "hypernym")
MAX_DEPTH = 3
MAX_UNMATCHED_LISTED = 50


def journal_path(log: Path, suffix: str) -> Path:
    """The campaign's sibling-journal rule, restated: ``<stem>-<suffix><ext>`` beside the log."""
    return log.with_name(f"{log.stem}-{suffix}{log.suffix}")


def short_reply_capture_path(log: Path) -> Path:
    """The campaign's capture-file rule, restated: ``local-only/<stem>-short-replies<ext>`` beside the log."""
    return log.parent / "local-only" / f"{log.stem}-short-replies{log.suffix}"


def count_lines(path: Path) -> int:
    """The number of newline-terminated lines; the file is never decoded and never parsed."""
    n = 0
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            n += chunk.count(b"\n")
    return n


def walk(root: Path) -> tuple[list[Path], int]:
    """Every ``*.jsonl`` under ``root`` at depth MAX_DEPTH at most, plus the ``local-only`` directory beside such a
    file (the capture files); sorted. Also the number of directories the walk did not enter at the depth bound."""
    out: list[Path] = []
    pruned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        depth = len(here.relative_to(root).parts)
        if here.name == "local-only":
            dirnames[:] = []
        elif depth >= MAX_DEPTH - 1:
            pruned += sum(1 for d in dirnames if d != "local-only")
            dirnames[:] = [d for d in dirnames if d == "local-only"]
        dirnames.sort()
        out += [here / f for f in sorted(filenames) if f.endswith(".jsonl")]
    return out, pruned


def shape_of(root: Path, log: Path) -> str:
    rel = log.relative_to(root).parts
    if any(p.startswith("archive") for p in rel[:-1]):
        return "archive"
    return "flat" if len(rel) == 1 else "dir"


def _safe_rel(root: Path, path: Path) -> str:
    """A path under the root with every part that is not a code-shaped token replaced."""
    return "/".join(code(p) or NON_CODE for p in path.relative_to(root).parts)


def campaign_label(root: Path, log: Path) -> str:
    rel = log.relative_to(root)
    stem = log.stem.removesuffix("decisions").rstrip("-")
    parts = [code(p) or NON_CODE for p in rel.parts[:-1]]
    if stem:
        parts.append(code(stem) or NON_CODE)
    return "/".join(parts)


def census(log: Path) -> Counter[str]:
    """The counters of one decision journal and of its sibling and capture files."""
    c: Counter[str] = Counter()
    for line in jsonl_lines(log.read_text(encoding="utf-8", errors="replace")):
        if not line.strip():
            c["blank_lines"] += 1
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            c["malformed.not_json"] += 1
            continue
        if not isinstance(rec, dict):
            c["malformed.not_object"] += 1
            continue
        reps = rec.get("replicates")
        if reps is None:
            reps = []
        if not isinstance(reps, list) or not all(isinstance(x, dict) for x in reps):
            c["malformed.bad_replicates"] += 1
            continue
        c["records"] += 1
        c[f"action.{code(rec.get('action'))}"] += 1
        c[f"tier.{code(rec.get('tier'))}"] += 1
        fallbacks = sum(1 for x in reps if x.get("fallback") is True)
        acts = {code(x.get("action")) for x in reps}
        c["replicate_verdicts"] += len(reps)
        c["replicate_fallbacks"] += fallbacks
        c["records_with_a_fallback"] += int(fallbacks > 0)
        c["replicate_flips"] += int(rec.get("replicate_flip") is True)
        c["records_replicates_disagree"] += int(len(acts) > 1)
        c["records_all_replicates_agree"] += int(len(reps) > 1 and len(acts) == 1)
    for suffix in SIBLING_SUFFIXES:
        sibling = journal_path(log, suffix)
        if sibling.is_file():
            c[f"journal.{suffix}.lines"] = count_lines(sibling)
    capture = short_reply_capture_path(log)
    if capture.is_file():
        c["short_reply_captures"] = count_lines(capture)
    return c


@dataclass
class Result:
    found: int = 0
    read: int = 0
    shapes: dict[str, int] = field(default_factory=dict)
    total: Counter[str] = field(default_factory=Counter)
    campaigns: list[tuple[str, str, dict[str, int]]] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    pruned: int = 0

    @property
    def complete(self) -> bool:
        return self.read == self.found


def run(root: Path, max_journals: int) -> Result:
    root = root.resolve()
    files, pruned = walk(root)
    logs = [
        f for f in files if f.name.endswith("decisions.jsonl") and f.parent.name != "local-only"
    ]
    known = set(logs)
    for log in logs:
        known |= {journal_path(log, s) for s in SIBLING_SUFFIXES}
        known.add(short_reply_capture_path(log))
    res = Result(
        found=len(logs),
        unmatched=[_safe_rel(root, f) for f in files if f not in known],
        pruned=pruned,
    )
    shapes: Counter[str] = Counter()
    for log in logs[:max_journals]:
        row = census(log)
        res.total.update(row)
        shape = shape_of(root, log)
        shapes[shape] += 1
        res.campaigns.append((campaign_label(root, log), shape, dict(sorted(row.items()))))
        res.read += 1
    res.shapes = dict(shapes)
    return res


def render(res: Result) -> list[str]:
    head = [
        f"census-journal all campaigns | {res.read} decision journals read of {res.found} found under the "
        f"manifest root to depth {MAX_DEPTH} (complete {res.complete}); directories below the depth bound not "
        f"entered {res.pruned} (a journal below them is not read); by layout "
        f"{json.dumps(dict(sorted(res.shapes.items())))}; {json.dumps(dict(sorted(res.total.items())))}",
        f"census-journal unmatched jsonl files | {len(res.unmatched)} file(s) under the root are neither a "
        "decision journal, nor a sibling journal, nor a capture file: "
        + (", ".join(res.unmatched[:MAX_UNMATCHED_LISTED]) or "none"),
    ]
    return head + [
        f"census-journal campaign {i:03d} {label} [{shape}] | {json.dumps(row)}"
        for i, (label, shape, row) in enumerate(res.campaigns)
    ]


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--max-journals", type=int, default=400)
    ns = ap.parse_args(argv)
    out = ns.out.resolve()  # the output path is resolved before anything else
    if not ns.root.is_dir():
        ap.error(f"--root is not a directory: {ns.root}")
    res = run(ns.root, ns.max_journals)
    out.write_text("\n".join(render(res)) + "\n", encoding="utf-8")
    print("CENSUS-JOURNALS-DONE", res.read, "journals", len(res.unmatched), "unmatched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
