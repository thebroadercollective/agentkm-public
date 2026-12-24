"""F-CENSUS read B2 — the per-FIGURE sampling frame of the labelled figure census, its seeded draw and the labeller
kit (design: CENSUS-DESIGN.md, section 5; rater round 9). MUST RUN BEFORE THE WAVE 10 RESET, after ``d3census.store``.

    python -m d3census.figures_frame --store-dir <the store read's local-only directory> \
        --derived <derived root> --out <file> [--draw [--kit <a local-only directory>]] [--replace]

Inputs: the two local-only files the store census wrote (per-document counters; one row per listed figure with its
crop path and reason code) and a NAMES-ONLY listing of ``<derived>/pages/<sha256>/`` for the documents of the counter
file (a figure crop is ``pages/<sha>/<page>-f<nn>.png``). Building the frame and drawing open no file. Only
``--kit`` reads crops: it copies each DRAWN crop, byte for byte and without decoding it, to a blind name.

Per-figure stratum (the per-document counters cannot say which stratum a figure is in):
    refused_empty       listed as refused with the reason code "empty": the answer met the contract and labelled
                        nothing as printed text (the model's own "no text" answer; by far the largest refusal code
                        in the store read of 2026-11-11, and not a stratum of its own in the design)
    refused_absence     listed as refused with the reason code of the absence-statement guard
    refused_other       listed as refused with any other reason code
    scaffold_only       listed as scaffold only
    furniture_only      listed as furniture only
    analyzer_withheld   listed as withheld by the analyzer
    accepted            an exported crop of the document that is on NONE of its lists — ONLY for a document none of
                        whose lists is past its cap (past the cap an unlisted crop may be a withheld one)

Stated limits: (1) the lists are capped per document, so a document past the cap gives only its LISTED figures to the
six withheld strata and nothing to ``accepted``; (2) ``accepted`` means "exported and not listed as withheld": a crop
the stage never sent to the model also lands there; (3) a cut answer has no per-figure record, so there is no "cut"
stratum; (4) a listed figure whose crop file is not under the derived tree cannot be labelled and is never drawn.

Tracked output: counts only. The frame, the drawn sample (crop paths) and the kit go under ``local-only``.

A run never empties the answer key (verify r2, N1). It refuses before it reads or writes anything when the tracked
output, the frame or the sample of an earlier run exists, unless ``--replace`` is given; a ``--derived`` that is not a
directory is a usage error; and a ``--draw`` that draws no crop (a derived tree without the crops, as after a reset
that removes them) STOPs with exit status 3 before the first write, with or without ``--replace``. So the kit is made
in the ONE run that makes the frame and the draw, while the crops exist: a copy of the key cannot make a later kit,
because a kit is only ever copied from a fresh draw over crops that exist.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import statistics
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from km.common.jsonl import read_jsonl

__all__ = [
    "COUNTER_KEYS",
    "PER_DOC",
    "SAMPLE",
    "SIDE_FILES",
    "STRATA",
    "Frame",
    "FrameRow",
    "build",
    "dir_lister",
    "draw",
    "main",
]

#: the writer's crop name (src/km/ingest/figures.py figure_rel_path: {page:04d}-f{fig_no:02d}.png), which widens above
#: page 9999 or figure 99 (review r2, NIT 13)
CROP = re.compile(r"^\d{4,}-f\d{2,}\.png$")
LISTS = (
    "figure_refused",
    "figure_scaffold_only",
    "figure_furniture_only",
    "figure_analyzer_withheld",
)
COUNTER_KEYS = (
    "figure_refused_n",
    "figure_scaffold_only_n",
    "figure_furniture_only_n",
    "figure_cut_kept_n",
    "figure_cut_retry_n",
    "figure_calls_unrecorded_n",
    "figure_analyzer_cut_blocked_n",
    "figure_analyzer_stop_blocked_n",
    "figure_analyzer_error_n",
    "figure_analyzer_withheld_n",
)
STRATA = (
    "accepted",
    "refused_empty",
    "refused_absence",
    "refused_other",
    "scaffold_only",
    "furniture_only",
    "analyzer_withheld",
)
#: the reason code of an answer that met the contract and labelled nothing as printed text
EMPTY_REASON = "empty"
#: the reason code of the absence-statement guard (the model wrote a sentence that says "no text")
ABSENCE_REASON = "empty_paraphrase"
#: the sample: 120 accepted + 48 of each withheld stratum (the design's sizes; the store read of 2026-11-11 added the
#: stratum refused_empty and showed three withheld strata smaller than 48, which are then taken whole)
SAMPLE: dict[str, int] = {"accepted": 120, **{s: 48 for s in STRATA[1:]}}
#: no stratum may be one document: at most this many crops of one document per stratum
PER_DOC = 4
SEED = "s142-figure-census"
#: the local-only files a run writes beside its tracked output (the frame, and with --draw the answer key)
SIDE_FILES = ("figure-frame.jsonl", "figure-sample.jsonl")


@dataclass(frozen=True)
class FrameRow:
    doc_id: str
    source_type: str
    language: str
    path: str
    stratum: str
    exported: bool

    @property
    def crop_id(self) -> str:
        """The blind name a labeller sees: it names no document, page or stratum."""
        return hashlib.sha256(f"{SEED}|id|{self.path}".encode()).hexdigest()[:20]

    def order(self, seed: str) -> str:
        return hashlib.sha256(f"{seed}|{self.path}".encode()).hexdigest()


@dataclass
class Frame:
    rows: list[FrameRow] = field(default_factory=list)
    documents: int = 0
    missing_dir: int = 0
    past_cap: int = 0
    listed_not_exported: int = 0
    malformed: int = 0
    exported: list[int] = field(default_factory=list)
    counters: Counter[str] = field(default_factory=Counter)

    def strata(self) -> dict[str, int]:
        by = Counter(r.stratum for r in self.rows)
        return {s: by.get(s, 0) for s in STRATA}


def dir_lister(derived: Path) -> Callable[[str], list[str] | None]:
    """A names-only listing of one document's page directory (``None`` when there is none). Opens no file."""

    def crops_of(sha256: str) -> list[str] | None:
        try:
            return sorted(f for f in os.listdir(derived / "pages" / sha256) if CROP.match(f))
        except OSError:
            return None

    return crops_of


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _stratum(list_name: str, reason: object) -> str:
    if list_name == "figure_refused":
        if reason == EMPTY_REASON:
            return "refused_empty"
        return "refused_absence" if reason == ABSENCE_REASON else "refused_other"
    return list_name.removeprefix("figure_")


def build(
    counters: Sequence[object],
    listed: Sequence[object],
    crops_of: Callable[[str], list[str] | None],
) -> Frame:
    frame = Frame()
    by_doc: dict[str, list[Mapping[str, object]]] = {}
    for e in listed:
        if (
            not isinstance(e, dict)
            or not isinstance(e.get("path"), str)
            or e.get("list") not in LISTS
            or not isinstance(e.get("doc_id"), str)
        ):
            frame.malformed += 1
            continue
        by_doc.setdefault(e["doc_id"], []).append(e)
    docs: dict[str, Mapping[str, object]] = {}
    for d in counters:
        if (
            not isinstance(d, dict)
            or not isinstance(d.get("doc_id"), str)
            or not isinstance(d.get("sha256"), str)
        ):
            frame.malformed += 1
            continue
        docs[d["doc_id"]] = d
    for doc_id, d in sorted(docs.items()):
        frame.documents += 1
        sha = str(d["sha256"])
        names = crops_of(sha)
        if names is None:
            frame.missing_dir += 1
            names = []
        exported = {f"pages/{sha}/{n}" for n in names}
        frame.exported.append(len(exported))
        cap = _int(d.get("list_cap"))
        for key in COUNTER_KEYS:
            frame.counters[key] += _int(d.get(key))
        over = bool(cap) and any(_int(d.get(k + "_n")) > cap for k in LISTS)
        frame.past_cap += int(over)
        base = (doc_id, str(d.get("source_type") or ""), str(d.get("language") or ""))
        seen: set[str] = set()
        for e in by_doc.get(doc_id, []):
            path = str(e["path"])
            if path in seen:
                continue
            seen.add(path)
            frame.listed_not_exported += int(path not in exported)
            frame.rows.append(
                FrameRow(*base, path, _stratum(str(e["list"]), e.get("reason")), path in exported)
            )
        if not over:
            frame.rows += [FrameRow(*base, p, "accepted", True) for p in sorted(exported - seen)]
    return frame


def draw(
    rows: Sequence[FrameRow],
    sample: Mapping[str, int] = SAMPLE,
    per_doc: int = PER_DOC,
    seed: str = SEED,
) -> tuple[list[FrameRow], dict[str, int]]:
    """The seeded draw: per stratum, in the hash order of the crop path, at most ``per_doc`` crops of one document;
    only crops whose file exists. A stratum that cannot reach its size is returned in the second value with what it
    got — never topped up from another."""
    out: list[FrameRow] = []
    short: dict[str, int] = {}
    for stratum, need in sample.items():
        taken: Counter[str] = Counter()
        got = 0
        for r in sorted(
            (r for r in rows if r.stratum == stratum and r.exported), key=lambda r: r.order(seed)
        ):
            if got == need:
                break
            if taken[r.doc_id] >= per_doc:
                continue
            taken[r.doc_id] += 1
            out.append(r)
            got += 1
        if got < need:
            short[stratum] = got
    return out, short


def render(frame: Frame, drawn: tuple[list[FrameRow], dict[str, int]] | None) -> list[str]:
    with_fig = [n for n in frame.exported if n]
    by_src = Counter((r.stratum, r.source_type) for r in frame.rows)
    lines = [
        f"census-frame documents | {frame.documents} live documents read from the counter file; with an exported "
        f"figure crop {len(with_fig)}; page directory missing {frame.missing_dir}; past a list cap {frame.past_cap} "
        f"(their unlisted crops are in no stratum); malformed store rows {frame.malformed}",
        f"census-frame figures per document | exported crops total {sum(frame.exported)}; per figure-bearing "
        f"document median {statistics.median(with_fig) if with_fig else 0} max {max(with_fig) if with_fig else 0}",
        "census-frame strata | " + json.dumps(frame.strata()),
        "census-frame strata by source type | "
        + json.dumps({f"{s}/{t}": n for (s, t), n in sorted(by_src.items())}),
        f"census-frame listed crops without an exported file | {frame.listed_not_exported} (they cannot be "
        "labelled and are never drawn)",
        "census-frame per-document counters beside the frame | "
        + json.dumps(dict(sorted(frame.counters.items()))),
    ]
    if drawn is not None:
        sample, short = drawn
        for stratum, need in SAMPLE.items():
            mine = [r for r in sample if r.stratum == stratum]
            lines.append(
                f"census-frame draw {stratum} | {len(mine)} of {need} crops from "
                f"{len({r.doc_id for r in mine})} documents (at most {PER_DOC} per document; seed {SEED})"
            )
        lines.append(
            f"census-frame draw total | {len(sample)} crops; strata short of their size "
            f"{json.dumps(short) if short else 'none'}"
        )
    return lines


def _row(r: FrameRow) -> dict[str, object]:
    return {"crop_id": r.crop_id, **asdict(r)}


def _write(path: Path, rows: Sequence[Mapping[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True) + "\n")


def write_kit(sample: Sequence[FrameRow], derived: Path, kit: Path) -> int:
    """The labeller kit: a byte copy of every drawn crop under its blind name, and an empty label sheet. The sheet
    names no path, no document and no stratum."""
    kit.mkdir(parents=True, exist_ok=True)
    ordered = sorted(sample, key=lambda r: r.crop_id)
    for r in ordered:
        shutil.copyfile(derived / r.path, kit / f"{r.crop_id}.png")
    _write(
        kit / "sheet.jsonl",
        [{"crop_id": r.crop_id, "label": None, "needs_text": None} for r in ordered],
    )
    return len(ordered)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--store-dir", type=Path, required=True)
    ap.add_argument("--derived", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--draw", action="store_true", help="also write the seeded sample")
    ap.add_argument(
        "--kit",
        type=Path,
        help="with --draw: copy the drawn crops to blind names in this directory",
    )
    ap.add_argument(
        "--replace",
        action="store_true",
        help="replace the tracked output, frame and sample of an earlier run (refused without it)",
    )
    ns = ap.parse_args(argv)
    out = ns.out.resolve()  # the output path is resolved before anything else
    if ns.kit is not None and (not ns.draw or "local-only" not in ns.kit.resolve().parts):
        ap.error(
            "--kit needs --draw and a directory under a local-only folder (crops are corpus content)"
        )
    if not ns.derived.is_dir():
        ap.error(f"--derived is not a directory: {ns.derived}")
    side = out.parent / "local-only"
    existing = [p for p in (out, *(side / n for n in SIDE_FILES)) if p.exists()]
    if existing and not ns.replace:
        # before any read or write: a re-run after the reset must never replace the answer key silently
        raise SystemExit(
            f"refusing: {len(existing)} output file(s) of an earlier run exist ({', '.join(p.name for p in existing)}); "
            "pass --replace to replace them"
        )
    frame = build(
        read_jsonl(ns.store_dir / "figure-counters-per-document.jsonl"),
        read_jsonl(ns.store_dir / "figure-lists-per-document.jsonl"),
        dir_lister(ns.derived),
    )
    drawn = draw(frame.rows) if ns.draw else None
    if drawn is not None and not drawn[0]:
        # with or without --replace: an empty draw is never written over a key, nor written as one
        print(
            f"STOP: the draw is empty ({len(frame.rows)} figures in the frame, none with a crop under "
            f"{ns.derived}); nothing was written"
        )
        return 3
    _write(side / "figure-frame.jsonl", [_row(r) for r in frame.rows])
    if drawn is not None:
        _write(side / "figure-sample.jsonl", [_row(r) for r in drawn[0]])
        if ns.kit is not None:
            write_kit(drawn[0], ns.derived, ns.kit.resolve())
    out.write_text("\n".join(render(frame, drawn)) + "\n", encoding="utf-8")
    print("CENSUS-FRAME-DONE", len(frame.rows), "figures in the frame")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
