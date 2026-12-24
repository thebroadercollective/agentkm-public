"""Cross-arm BLIND grading view + sharding — lane L-CT, session 115 (the composer demonstration, OI-509 / ledger row 5 B1).

Report-only instrument plumbing (D-IMPL-278 decision 1): no bar, no verdict, no gate row.

WHY (Fable plan review r1 MAJOR 1, r2 MINOR 1; probe eval/reports/session-115/lanes/ct/probes/p17_grader_view_leak.log).
``grade_prep`` builds each unit's ``cited`` view from EVERY block the answer was offered (``record.citations`` is the
shipped set, not the cited one), shipping a claim row as a ``"chunk"`` entry of its holding chunk. A rows-on answer
therefore reaches the grader with up to 60 extra entries, cite ids far past the chunks, and citecheck counts
(``cited_ids`` vs ``chunk_cites`` + ``page_cites``) that a rows-off answer cannot produce — the ARM is readable from the
unit. :func:`blind_unit` rebuilds every arm's unit the SAME way:

* the ``cited`` view keeps only the blocks the ANSWER references (the ``[n]`` markers in the shipped answer text) —
  the pinned rubric's own definition ("the chunks and pages the answer itself cited"), not ``grade_prep``'s code;
* cite ids are renumbered 1..k by FIRST APPEARANCE in the answer, consistently in the answer text and the view;
* blocks with identical (kind, text) collapse onto ONE id (a row and its holding chunk; two twin-document chunks —
  arm-alike, OFF included); a block whose text is ``None`` never collapses;
* a marker that resolves to no block stays unresolved under a fresh id after the resolved ones, and citecheck's
  ``unresolved_refs`` is remapped to it;
* two or more identical markers separated by nothing or whitespace collapse to one ("[1][1]" -> "[1]");
* the citecheck view KEEPS ONLY :data:`KEPT_CITECHECK_FIELDS` — evidence_hits, evidence_total, unresolved_refs
  (REMAPPED to the new ids), post_check_classes, answer_language, language_ok — for every arm. DROPPED today: cited_ids,
  chunk_cites, page_cites, raw_span_ok, raw_span_unverified, raw_span_failed, canon_mismatch, citations_off_evidence,
  citations_wrong_doc, cites_on_evidence_doc, evidence_hit_alternate, and the row-only claim_row_cites /
  claim_span_ok / claim_span_failed / claim_span_unverified: every PER-CITE count, because citecheck counts over the
  PRE-collapse chunk + claim_row set and the arm would read by subtraction (branch review r1 MAJOR 1). The pinned rubric
  reads none of them (it grades against ``cited`` text and ``evidence``).
* NOT renumbered (recorded, not folded — branch r1 NIT 1): list / range dialect markers ("[1, 2]", "[12-15]"); their rate
  is counted per pass. post_check_classes is an ANSWER property, arm-alike by construction (branch r1 NIT 2).

⚠ NON-COMPARABILITY: a grade read off these units is graded against the CITED blocks only. Every earlier graded surge
reading (sessions 84 / 112 / 114) was graded against every OFFERED block, so no hallucination / completeness figure from
this lane may be compared with them.

:func:`cross_arm_shards` places the blinded units of several arms into lanes so that NO lane holds two arms of the same
item (the canary-twin rule of ``grade_prep.shard`` applied to arms), lanes are balanced to within one unit, and the
arm/unit registry stays with the caller (controller side — a grading lane never sees it).

CLI::

    python -m surge.ct_shards --arm off=<grade_prep shards dir>:<registry.json> --arm rows=... \\
        --lanes 8 --seed 115 --out-dir <dir> --registry <ct-registry.json>
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from surge.citecheck import read_jsonl, write_jsonl
from surge.grade_prep import CITECHECK_FIELDS

#: The same token km.evalx.adapters_live_task._CITE_RE / citecheck read.
MARKER = re.compile(r"\[(\d+)\]")
#: Two or more IDENTICAL markers separated by nothing or by whitespace only ("[1][1]", "[1] [1]"): after renumbering
#: they are a blinding artefact (a row collapsed onto its holding chunk), never composer prose (branch r1 MAJOR 1 (ii)).
ADJACENT_DUP = re.compile(r"(\[(\d+)\])(?:\s*\[\2\])+")
#: The ONLY citecheck-view fields a blinded unit keeps (an ALLOW-list, branch r1 MAJOR 1 (i)): the per-evidence and
#: answer-level readings. Every PER-CITE count is dropped — citecheck computes them over the PRE-collapse
#: chunk + claim_row set, so the arm would read by subtraction — and so is any field grade_prep adds later.
KEPT_CITECHECK_FIELDS: tuple[str, ...] = (
    "evidence_hits",
    "evidence_total",
    "unresolved_refs",
    "post_check_classes",
    "answer_language",
    "language_ok",
)
#: What the allow-list drops TODAY (grade_prep.CITECHECK_FIELDS minus the allow-list) plus the row-only keys citecheck
#: writes when rows exist. Informational and pinned by test; the filter is the allow-list.
DROPPED_CITECHECK_FIELDS: tuple[str, ...] = tuple(
    f for f in CITECHECK_FIELDS if f not in KEPT_CITECHECK_FIELDS
) + ("claim_row_cites", "claim_span_ok", "claim_span_failed", "claim_span_unverified")


class ArmsInOneLane(RuntimeError):
    """Fewer lanes than arms for some item: two arms of one item would share a lane."""


def blind_unit(unit: Mapping[str, Any]) -> dict[str, Any]:
    """The arm-blind copy of one grade_prep unit (see the module docstring). The input is not mutated."""
    out = copy.deepcopy(dict(unit))
    if any("row" in c for c in out.get("cited") or []):
        # OI-532 (session 132 lane L532): this blinder is built for grade_prep's SHIPPED view (a row as its holding
        # chunk). An answer-cited unit ships a cited row's LABEL under `row`, which a rows-off arm can never carry —
        # the arm would read off the unit — so it refuses rather than leak.
        raise ValueError(
            f"{out.get('grading_id')}: an answer-cited grade_prep unit (a `row` label in `cited`) cannot be "
            "arm-blinded by ct_shards; build its arms with grade_prep --cited-view shipped"
        )
    answer = str(out.get("answer") or "")
    by_old = {int(c["cite_id"]): c for c in out.get("cited") or []}
    order: list[int] = []
    for m in MARKER.findall(answer):
        n = int(m)
        if n not in order:
            order.append(n)
    new_of: dict[int, int] = {}
    view: list[dict[str, Any]] = []
    by_key: dict[tuple[str, str], int] = {}
    for old in order:
        block = by_old.get(old)
        if block is None:
            continue
        text = block.get("text")
        key = (str(block.get("kind")), text) if text is not None else None
        if key is not None and key in by_key:
            new_of[old] = by_key[key]
            continue
        new = len(view) + 1
        new_of[old] = new
        if key is not None:
            by_key[key] = new
        entry = {k: v for k, v in block.items() if "claim" not in k}
        entry["cite_id"] = new
        view.append(entry)
    nxt = len(view)
    for old in order:
        if old not in new_of:  # unresolved: a fresh id past every resolved one
            nxt += 1
            new_of[old] = nxt
    renumbered = MARKER.sub(lambda m: f"[{new_of[int(m.group(1))]}]", answer)
    out["answer"] = ADJACENT_DUP.sub(r"\1", renumbered)
    out["cited"] = view
    cc = {k: v for k, v in dict(out.get("citecheck") or {}).items() if k in KEPT_CITECHECK_FIELDS}
    if "unresolved_refs" in cc:
        cc["unresolved_refs"] = sorted(
            {new_of[int(r)] for r in cc["unresolved_refs"] or [] if int(r) in new_of}
        )
    out["citecheck"] = cc
    return out


def cross_arm_shards(
    arms: Mapping[str, Sequence[tuple[str, Mapping[str, Any]]]],
    *,
    lanes: int,
    seed: int,
) -> tuple[list[list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """``arms`` = ``{arm: [(unit_id, grade_prep unit), ...]}`` -> ``(lanes of BLINDED units, registry)`` where the
    registry maps ``grading_id -> {"arm", "unit_id"}``. No lane holds two units of one ``unit_id``."""
    registry: dict[str, dict[str, Any]] = {}
    by_item: dict[str, list[dict[str, Any]]] = {}
    for arm in sorted(arms):
        for unit_id, unit in arms[arm]:
            gid = str(unit["grading_id"])
            if gid in registry:
                raise ValueError(
                    f"grading_id {gid!r} appears twice (arms {registry[gid]['arm']!r}, {arm!r})"
                )
            registry[gid] = {"arm": arm, "unit_id": unit_id}
            by_item.setdefault(unit_id, []).append(blind_unit(unit))
    worst = max((len(v) for v in by_item.values()), default=0)
    if worst > lanes:
        raise ArmsInOneLane(f"{worst} units of one item need >= {worst} lanes, got {lanes}")
    rng = random.Random(f"ct-shards|{seed}")
    items = sorted(by_item)
    rng.shuffle(items)
    out: list[list[dict[str, Any]]] = [[] for _ in range(lanes)]
    for unit_id in items:
        units = sorted(by_item[unit_id], key=lambda u: str(u["grading_id"]))
        rng.shuffle(units)
        # least-loaded distinct lanes, ties broken by a seeded rotation
        rot = rng.randrange(lanes)
        chosen = sorted(range(lanes), key=lambda i: (len(out[i]), (i - rot) % lanes))[: len(units)]
        for lane, unit in zip(chosen, units, strict=True):
            out[lane].append(unit)
    for lane in out:
        rng.shuffle(lane)
    return out, registry


def split_grades(
    rows: Sequence[Mapping[str, Any]], ct_registry: Mapping[str, Mapping[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """Route grader rows (from the cross-arm ct lanes) back to their ARM, by ``grading_id`` through the ct registry.

    Branch review r2 NIT 3: ``grade_fold`` reads ``answerable`` / ``language_method`` / ``items_sent`` from its
    ``--registry``, and only the PER-ARM ``grade_prep`` registries carry them (under the same grading_ids); the ct
    registry carries ``{arm, unit_id}`` alone. So the fold runs ONCE PER ARM: this split, then
    ``grade_fold --grades <arm rows> --registry <that arm's grade_prep registry.json> --cited-view ct_shards`` (OI-532:
    the stamp makes ``score`` refuse to pair these grades with either grade_prep view; L-CT's session-115 grades
    predate it and carry no stamp, so ``score`` cannot tell them from shipped-view grades). A grading_id outside the ct
    registry refuses (never silently dropped)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        gid = str(row.get("grading_id", ""))
        entry = ct_registry.get(gid)
        if entry is None:
            raise ValueError(f"grading_id {gid!r} is not in the ct registry")
        out.setdefault(str(entry["arm"]), []).append(dict(row))
    return out


def _load_arm(spec: str) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
    arm, _, rest = spec.partition("=")
    shards_dir, _, reg_path = rest.partition(":")
    reg = json.loads(Path(reg_path).read_text(encoding="utf-8"))
    index = reg["units"]
    units: list[tuple[str, dict[str, Any]]] = []
    for p in sorted(Path(shards_dir).glob("grade-shard-*.jsonl")):
        for u in read_jsonl(p):
            units.append((str(index[u["grading_id"]]["unit_id"]), u))
    return arm, units


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.ct_shards", description=__doc__.splitlines()[0]
    )
    ap.add_argument(
        "--arm", action="append", required=True, help="<arm>=<shards dir>:<registry.json>"
    )
    ap.add_argument("--lanes", type=int, required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--registry", type=Path, required=True)
    args = ap.parse_args(argv)
    arms = dict(_load_arm(s) for s in args.arm)
    try:
        lanes, registry = cross_arm_shards(arms, lanes=args.lanes, seed=args.seed)
    except (ArmsInOneLane, ValueError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 6
    args.out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, lane in enumerate(lanes, 1):
        path = args.out_dir / f"ct-shard-{i:02d}.jsonl"
        write_jsonl(path, lane)
        paths.append(str(path))
    args.registry.parent.mkdir(parents=True, exist_ok=True)
    args.registry.write_text(
        json.dumps(
            {"units": registry, "shards": paths, "seed": args.seed}, indent=2, sort_keys=True
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"units": len(registry), "lanes": len(paths)}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
