#!/usr/bin/env python
"""The Fable-silver LANE SHARDER — pass-1 / pass-2 / pass-3 input shards (tranche 2, OI-213).

Tranche 1 (E-final §G.6) built its lane shards *inline* in the orchestrator and committed only the
output (``eval/silver/strata-efinal/pass{1,2,3}-input/``). Nothing re-runnable was left behind, so
tranche 2 would otherwise have re-invented the shape by eye. This module is that machinery, made a
committed, tested, deterministic tool. It replaces no existing piece: the DRAW is
``fable_silver_strata_sample.py``, the VALIDATION + CANARY MINTING is ``fable_silver_prepass.py``,
and the MERGE/FINALIZE is ``fable_silver_leg2_pipeline.py``. This file only cuts their artefacts
into lane-sized inputs.

Pure file work — no database, no model, no network.

Protocol (identical to tranche 1, whose files pin it)::

    draw            -> PACK/sample-chunks.jsonl, PACK/pipeline-claims.jsonl, PACK/sample-manifest.json
    pass1 shards    -> PACK/pass1-input/shard-NN.jsonl              [this tool, `pass1`]
    Fable lanes     -> PACK/pass1/shard-NN.jsonl                    (lane output)
    prepass         -> PACK/prepass/{labels-validated.jsonl,canaries.jsonl,canary-registry.json,...}
    pass2 shards    -> PACK/pass2-input/audit-shard-NN.jsonl        [this tool, `pass2`]
    Fable lanes     -> PACK/pass2/{audit-shard-NN.jsonl,additions-shard-NN.jsonl}
    pass3 shards    -> PACK/pass3-input/shard-NN.jsonl              [this tool, `pass3` (+ `--rejudge`)]
    Fable lanes     -> PACK/pass3/shard-NN.jsonl
    merge/finalize  -> PACK/silver-labels.jsonl, PACK/silver-final.jsonl  (leg2 pipeline)

**Pass 1 reproduces tranche 1 byte-for-byte** (``test_pass1_reproduces_tranche_1s_committed_shards``):
a contiguous, ceil-sized split of ``sample-chunks.jsonl`` in file order, projected to the seven
fields a labelling lane may see. Because the draw emits cells in order, a pass-1 lane sees one cell
(or two at a boundary) — deliberate: the labelling rubric is cell-agnostic and a lane that holds a
coherent block of one source type labels more consistently.

**Pass 2 and pass 3 are SHUFFLED, and the shuffle is the blinding.** Tranche 1's pass-2 chunk order
is neither the draw order nor sorted — it was shuffled so an audit lane does not receive the same
contiguous block a pass-1 lane wrote, and so a canary's position inside a chunk's label list carries
no signal. That step was done by un-tested operator tooling parked in a run-report directory
(``eval/reports/session-78/e-final/g6/build_pass2_inputs.py``, ``silver`` mode); ``pass2`` here
ABSORBS it — same serial RNG (``Random(f"{seed}|pass2")``), same sorted-chunk visit order, same
shuffle-labels-then-shuffle-rows sequence — and the proof it absorbed rather than re-invented it is
``test_pass2_reproduces_tranche_1s_committed_audit_shards_byte_for_byte``. Two further properties
are tested rather than asserted in prose: a canary carries the *same key set in the same order* as a
real label, and its index inside the label list moves.

**Canaries never leak.** The shard plan this tool writes records lane → item counts and the item
keys a lane receives; it never names a canary id and never uses the word. The registry
(``PACK/prepass/canary-registry.json``) stays the single carrier, and the merge step
(``fable_silver_leg2_pipeline.py merge``) is the only reader.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/fable_silver_shard.py pass1 \\
        --pack eval/silver/strata-tranche2 --lanes 8
    … Fable pass-1 lanes, then fable_silver_prepass.py …
    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/fable_silver_shard.py pass2 \\
        --pack eval/silver/strata-tranche2 --lanes 8 --seed 81
    … Fable pass-2 lanes …
    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/fable_silver_shard.py pass3 \\
        --pack eval/silver/strata-tranche2 --lanes 3 --seed 81

Exit codes: 0 ok · 3 input error (a missing upstream artefact — never a silent empty shard set).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path
from typing import Any

#: What a PASS-1 labelling lane may see. `doc_id`/`sha256` are pipeline identifiers and are
#: withheld: a lane must label the TEXT, and nothing in the shard should let it look anything up.
PASS1_FIELDS = (
    "chunk_id",
    "filename",
    "source_type",
    "language",
    "section_path",
    "chunk_kind",
    "text",
)

#: One PASS-2 audit row, and the label projection inside it. `note` is withheld from the auditor —
#: it is the pass-1 lane's own prose and judging a label against another lane's commentary is not
#: a blind audit. The key ORDER is part of the blinding (a canary must be byte-shaped like a real
#: label), so both tuples are pinned, not incidental.
PASS2_ROW_FIELDS = ("chunk_id", "text", "labels")
PASS2_LABEL_FIELDS = ("id", "kind", "entity_surface", "attribute", "value_raw", "quote")

#: One PASS-3 item: a single pass-2 ADDITION put back in front of its own chunk text.
PASS3_ITEM_FIELDS = ("id", "chunk_id", "text", "label")
#: `note` is withheld here for the same reason it is withheld from pass 2 — the auditor judges the
#: label against the TEXT, never against the proposing lane's commentary. Tranche 1's committed
#: pass-3 items carry exactly these five keys (pinned by test).
PASS3_LABEL_FIELDS = ("kind", "entity_surface", "attribute", "value_raw", "quote")


# ---------------------------------------------------------------------------
# io
# ---------------------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# the split
# ---------------------------------------------------------------------------


def split_evenly(items: list[Any], lanes: int) -> list[list[Any]]:
    """Contiguous ``ceil(n/lanes)``-sized blocks — tranche 1's shape, reproduced.

    The last lane carries the remainder, so a lane count that does not divide the item count leaves
    ONE short lane rather than spreading the shortfall (which is what tranche 1 did: 10 × 24 + 16).
    Lanes beyond the supply are not emitted — eight lanes over three items is three lanes.
    """
    if lanes < 1:
        raise ValueError(f"lanes must be >= 1, got {lanes}")
    if not items:
        return []
    size = math.ceil(len(items) / lanes)
    return [items[i : i + size] for i in range(0, len(items), size)]


def write_shards(
    out_dir: Path,
    rows: list[dict[str, Any]],
    *,
    lanes: int,
    prefix: str,
    key: str,
) -> dict[str, Any]:
    """Write ``rows`` as ``<prefix>-NN.jsonl`` under ``out_dir`` and return the LANE PLAN.

    The plan is the controller's dispatch sheet: one entry per lane with its file, its item count
    and the identifier of its first item. It deliberately carries no label ids — see the module
    docstring on canary leakage.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    # MINOR-4: a rebuild with FEWER lanes (or with `--cells`) must not leave a wider run's shards
    # behind. A stale `shard-05.jsonl` holding a DROPPED cell's chunks is indistinguishable from a
    # live one to any controller glob, and would be dispatched to a lane.
    for stale in out_dir.glob(f"{prefix}-*.jsonl"):
        stale.unlink()
    parts = split_evenly(rows, lanes)
    plan_lanes: list[dict[str, Any]] = []
    for index, part in enumerate(parts, start=1):
        path = out_dir / f"{prefix}-{index:02d}.jsonl"
        write_jsonl(path, part)
        plan_lanes.append(
            {
                "lane": index,
                "file": str(path),
                "items": len(part),
                "first_item": str(part[0].get(key)) if part else None,
            }
        )
    return {
        "prefix": prefix,
        "lanes_requested": lanes,
        "lanes_written": len(parts),
        "items_total": len(rows),
        "lanes": plan_lanes,
    }


# ---------------------------------------------------------------------------
# pass 1
# ---------------------------------------------------------------------------


def pass1_record(chunk: dict[str, Any]) -> dict[str, Any]:
    return {field: chunk.get(field) for field in PASS1_FIELDS}


def select_cells(
    chunks: list[dict[str, Any]],
    cells: list[tuple[str, str]] | None,
) -> list[dict[str, Any]]:
    """Narrow a pack's chunks to the named ``(source_type, language)`` cells, in DRAW ORDER.

    A pack may be drawn wider than it is LABELLED — tranche 2 drew six cells and owner ruling RE
    (2026-09-11) then scoped the labelling to two. The draw file stays the evidence of what was
    drawn; this is what narrows the scope, so there is never a second, edited copy of the pack for a
    reader to mistake for the draw.

    A named cell the pack does not hold RAISES: a typo that silently shards nothing would look
    exactly like a cell that was correctly dropped.
    """
    if cells is None:
        return chunks
    wanted = set(cells)
    present = {(str(c.get("source_type")), str(c.get("language"))) for c in chunks}
    missing = sorted(wanted - present)
    if missing:
        raise ValueError(
            f"cell(s) not present in the pack: {', '.join(f'{st}/{lang}' for st, lang in missing)}"
        )
    return [c for c in chunks if (str(c.get("source_type")), str(c.get("language"))) in wanted]


def build_pass1(
    chunks_path: Path,
    out_dir: Path,
    *,
    lanes: int,
    cells: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    chunks = select_cells(read_jsonl(chunks_path), cells)
    rows = [pass1_record(c) for c in chunks]
    return write_shards(out_dir, rows, lanes=lanes, prefix="shard", key="chunk_id")


# ---------------------------------------------------------------------------
# pass 2
# ---------------------------------------------------------------------------


def _rng(seed: int, *parts: str) -> random.Random:
    return random.Random("|".join([str(seed), *parts]))


def pass2_rows(
    chunks: list[dict[str, Any]],
    labels: list[dict[str, Any]],
    canaries: list[dict[str, Any]],
    *,
    seed: int,
) -> list[dict[str, Any]]:
    """Build the blind-audit rows: one per chunk that carries at least one auditable label.

    ``empty`` labels are not audited (there is nothing to judge), and a chunk whose labels are all
    ``empty`` is not shown to an auditor at all — which is exactly tranche 1's 212 rows over 256
    chunks. Canaries are merged into their own chunk's list and the whole list is shuffled, so the
    audit lane cannot recover which entries were planted.
    """
    text_by_chunk = {str(c["chunk_id"]): str(c.get("text") or "") for c in chunks}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for label in [lab for lab in labels if str(lab.get("kind")) != "empty"] + list(canaries):
        chunk_id = str(label.get("chunk_id"))
        if chunk_id not in text_by_chunk:
            continue
        grouped.setdefault(chunk_id, []).append(label)

    # ONE serial RNG, chunks visited in sorted order, labels shuffled then rows shuffled — the
    # exact sequence tranche 1's operator script used, so seed 78 over the tranche-1 pack rebuilds
    # its committed audit shards byte-for-byte (that reproduction is the test).
    rng = random.Random(f"{seed}|pass2")
    rows: list[dict[str, Any]] = []
    for chunk_id in sorted(grouped):
        members = [
            {field: lab.get(field) for field in PASS2_LABEL_FIELDS} for lab in grouped[chunk_id]
        ]
        rng.shuffle(members)
        rows.append({"chunk_id": chunk_id, "text": text_by_chunk[chunk_id], "labels": members})
    rng.shuffle(rows)
    return rows


def build_pass2(
    pack: Path,
    out_dir: Path,
    *,
    lanes: int,
    seed: int,
    require_canaries: bool = True,
) -> dict[str, Any]:
    """Build the blind-audit shards. **Refuses an UNBLINDED audit by default** (MINOR-6(a)).

    A prepass run without ``--canaries`` (its default is 0) leaves no ``canaries.jsonl``, and the
    audit would then be a plain review: nothing measures whether the lane rubber-stamped, and
    ``fable_silver_leg2_pipeline merge`` would print a meaningless ``canary_catch=0/0`` long after the
    lanes were spent. ``require_canaries=False`` is the explicit opt-out for a deliberately
    un-blinded run (the CLI's ``--no-canaries``).
    """
    chunks = read_jsonl(pack / "sample-chunks.jsonl")
    labels = read_jsonl(pack / "prepass" / "labels-validated.jsonl")
    canary_path = pack / "prepass" / "canaries.jsonl"
    canaries = read_jsonl(canary_path) if canary_path.exists() else []
    if require_canaries and not canaries:
        raise ValueError(
            f"no canaries at {canary_path} — the pass-2 audit would be UNBLINDED. Re-run "
            "fable_silver_prepass.py with --canaries N, or pass --no-canaries deliberately."
        )
    rows = pass2_rows(chunks, labels, canaries, seed=seed)
    return write_shards(out_dir, rows, lanes=lanes, prefix="audit-shard", key="chunk_id")


# ---------------------------------------------------------------------------
# pass 3
# ---------------------------------------------------------------------------


def pass3_items(
    chunks: list[dict[str, Any]],
    additions_by_file: dict[str, list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """One audit item per pass-2 addition, keyed ``<pass-2 file stem>-NNN``.

    ⚠ **The position is ZERO-BASED, and that is a contract with a reader, not a style choice.**
    ``fable_silver_leg2_pipeline.cmd_finalize`` folds a pass-3 verdict back onto its addition with
    ``verdicts[f"{f.stem}-{i:03d}"]`` over ``enumerate(...)`` — i.e. ``-000`` first — and tranche 1's
    committed ``pass3-additions-verdicts.jsonl`` ids run ``-000…-043``. A 1-based id would make
    ``finalize`` raise ``KeyError`` on the first file *after* the pass-3 lanes had already been spent,
    and a hand "fix" that shifted by one would apply every verdict to the wrong addition. Pinned by
    ``test_pass3_ids_match_the_ids_finalize_looks_up``.

    The id names the file the addition came from and its position in it, so a pass-3 verdict is
    traceable to the audit lane that proposed the fact without that lane's identity being visible in
    the payload.

    Returns ``(items, dropped)``. An addition whose ``chunk_id`` is not in the pack is DROPPED —
    never silently audited against the wrong text — and returned in ``dropped`` rather than
    swallowed: ``cmd_finalize`` enumerates the same file and would ``KeyError`` on the missing
    position, so a drop is a hard problem for the caller, not a detail (the CLI refuses on it).
    """
    text_by_chunk = {str(c["chunk_id"]): str(c.get("text") or "") for c in chunks}
    items: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for filename in sorted(additions_by_file):
        for position, addition in enumerate(additions_by_file[filename]):
            chunk_id = str(addition.get("chunk_id"))
            ident = f"{Path(filename).stem}-{position:03d}"
            if chunk_id not in text_by_chunk:
                dropped.append({"id": ident, "chunk_id": chunk_id, "file": filename})
                continue
            items.append(
                {
                    "id": ident,
                    "chunk_id": chunk_id,
                    "text": text_by_chunk[chunk_id],
                    "label": {
                        field: addition.get(field)
                        for field in PASS3_LABEL_FIELDS
                        if addition.get(field) is not None
                    },
                }
            )
    return items, dropped


def rejudge_items(
    chunks: list[dict[str, Any]], pending: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """One pass-3 item per PENDING re-judged pass-1 label (the s108 re-key, session 116 lane G6A).

    What a lane sees is exactly an addition's shape: the four ``PASS3_ITEM_FIELDS`` — the label's EXISTING prepass
    ``id`` (12 hex; ``finalize`` folds the verdict back by it and never re-mints), its ``chunk_id``, the chunk
    ``text`` and the five ``PASS3_LABEL_FIELDS``. Nothing of its history rides along: no pass-2 verdict or reason,
    no ``note``, no overlay predicate. (The id's SHAPE differs from an addition's ``additions-shard-NN-iii``, so a
    lane can tell the two classes apart; both are judged by the same rubric against their own text.)
    Returns ``(items, dropped)`` — a label whose chunk is off the pack is dropped and returned, never swallowed.
    """
    text_by_chunk = {str(c["chunk_id"]): str(c.get("text") or "") for c in chunks}
    items: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for lab in pending:
        chunk_id = str(lab.get("chunk_id"))
        if chunk_id not in text_by_chunk:
            dropped.append({"id": str(lab.get("id")), "chunk_id": chunk_id, "file": "rejudge"})
            continue
        items.append(
            {
                "id": str(lab["id"]),
                "chunk_id": chunk_id,
                "text": text_by_chunk[chunk_id],
                "label": {f: lab.get(f) for f in PASS3_LABEL_FIELDS if lab.get(f) is not None},
            }
        )
    return items, dropped


def build_pass3(
    pack: Path, out_dir: Path, *, lanes: int, seed: int, rejudge: Path | None = None
) -> dict[str, Any]:
    chunks = read_jsonl(pack / "sample-chunks.jsonl")
    additions = {
        path.name: read_jsonl(path)
        for path in sorted((pack / "pass2").glob("additions-shard-*.jsonl"))
    }
    if not additions:
        raise FileNotFoundError(f"no additions-shard-*.jsonl under {pack / 'pass2'}")
    items, dropped = pass3_items(chunks, additions)
    n_rejudge = 0
    if rejudge is not None:
        extra, dropped_rj = rejudge_items(chunks, read_jsonl(rejudge))
        items += extra
        dropped += dropped_rj
        n_rejudge = len(extra)
    if dropped:
        # MINOR-6(b): never silent. `cmd_finalize` enumerates the SAME file and would KeyError on
        # the missing position, so a drop must stop the run BEFORE the pass-3 lanes are spent.
        raise ValueError(
            f"{len(dropped)} pass-2 addition(s) name a chunk that is not in the pack "
            f"(first: {dropped[0]['id']} -> {dropped[0]['chunk_id']}); finalize would KeyError on "
            "that position. Fix the pass-2 output before sharding pass 3."
        )
    _rng(seed, "pass3", "items").shuffle(items)
    plan = write_shards(out_dir, items, lanes=lanes, prefix="shard", key="id")
    if rejudge is not None:
        plan["rejudge_items"] = n_rejudge  # a COUNT only — the plan never names a re-judged id
    return plan


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=(__doc__ or "").splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("pass_name", choices=("pass1", "pass2", "pass3"))
    ap.add_argument("--pack", type=Path, required=True, help="the pack directory")
    ap.add_argument("--lanes", type=int, default=8)
    ap.add_argument("--seed", type=int, default=81)
    ap.add_argument("--out-dir", type=Path, default=None, help="default: <pack>/<pass>-input")
    ap.add_argument(
        "--cells",
        nargs="+",
        default=None,
        help="pass1 only: shard ONLY these source_type/language cells (a pack drawn wider than it "
        "is labelled). Omit to shard the whole draw.",
    )
    ap.add_argument(
        "--rejudge",
        type=Path,
        default=None,
        help="pass3 only: also put these PENDING re-judged pass-1 labels (fable_silver_leg2_pipeline.py rekey -> "
        "merge -> pending-rejudge.jsonl) in front of the pass-3 lanes, with their existing ids",
    )
    ap.add_argument(
        "--no-canaries",
        action="store_true",
        help="pass2 only: build an UNBLINDED audit deliberately (default: refuse when the prepass "
        "planted none)",
    )
    args = ap.parse_args(argv)

    pack = args.pack
    out_dir = args.out_dir or pack / f"{args.pass_name}-input"
    if args.rejudge is not None and args.pass_name != "pass3":
        print("--rejudge applies to pass3 only", file=sys.stderr)
        return 3
    if args.cells and args.pass_name != "pass1":
        print("--cells applies to pass1 only", file=sys.stderr)
        return 3
    cells = None
    if args.cells:
        cells = []
        for spec in args.cells:
            st, _, lang = spec.partition("/")
            if not st or not lang:
                print(f"cell must be source_type/language, got {spec!r}", file=sys.stderr)
                return 3
            cells.append((st, lang))
    try:
        if args.pass_name == "pass1":
            plan = build_pass1(pack / "sample-chunks.jsonl", out_dir, lanes=args.lanes, cells=cells)
        elif args.pass_name == "pass2":
            plan = build_pass2(
                pack,
                out_dir,
                lanes=args.lanes,
                seed=args.seed,
                require_canaries=not args.no_canaries,
            )
        else:
            plan = build_pass3(
                pack, out_dir, lanes=args.lanes, seed=args.seed, rejudge=args.rejudge
            )
    except (OSError, json.JSONDecodeError) as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 3
    except ValueError as exc:
        # An UNBLINDED audit (MINOR-6a) or a pass-2 addition off the pack (MINOR-6b): both are
        # problems the controller must fix BEFORE lanes are spent, never warnings to scroll past.
        print(f"refused: {exc}", file=sys.stderr)
        return 3

    plan["pack"] = str(pack)
    plan["cells"] = [f"{st}/{lang}" for st, lang in cells] if cells else None
    plan["seed"] = args.seed if args.pass_name != "pass1" else None
    plan["item_fields"] = list(
        {"pass1": PASS1_FIELDS, "pass2": PASS2_ROW_FIELDS, "pass3": PASS3_ITEM_FIELDS}[
            args.pass_name
        ]
    )
    (out_dir / "shard-plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"{args.pass_name}: {plan['items_total']} items -> {plan['lanes_written']} lane file(s) in {out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
