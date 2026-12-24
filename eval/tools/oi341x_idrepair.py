"""R-136-30 — the passage-id NEAR-COPY repair for OI-341x rater outputs (session 136, lane IDREPAIR).

Owner ruling R-136-30 (eval/reports/session-136/owner-rulings.txt): "when the label ID and question match the input
exactly and the passage ID differs by a typo, take the passage ID from the input and log it ... applies to later
passes too. Keeps the grade."

A confined rater's output files must stay the exact bytes its transcript wrote (the confinement audit,
``rrun_kit.py cmd_audit``, compares each output's sha256 with the transcript's last Write), so this tool NEVER edits an
output in place. It writes a CANONICAL COPY of a pass's output directory into a fresh directory, and every downstream
reader (the prepass, the shard makers, the census, the A1 shard, the regrade read, the fold) reads that copy; the audit
and ``supersede`` keep reading the raw outputs.

Per pass (the record shapes are the rubrics' — ``eval/packs/retrieval-silver/rubric-pass{1,2,3}-oi341x.md`` — and the
A1 regrade is pass-1 shaped, ``rrun_kit.py cmd_a1`` -> ``oi341_shards.pass1_records``):

``pass1`` / ``regrade``
    ``pass1-lane<NN>.jsonl`` against the SAME lane's shard ``pass1-lane<NN>.jsonl`` (records are lane-bound, as the
    prepass checks them). ``label_id`` is the UNSALTED mint, so a repair also requires
    ``mint_label_id(qid, shard_chunk_id) == label_id``.
``pass2``
    ``additions-lane<NN>.jsonl`` against the lane's ``pass2-lane<NN>.jsonl`` (salted ids — the shard line's own
    ``label_id`` + ``qid`` decide; no mint check is possible). ``audit-lane<NN>.jsonl`` records are
    ``{label_id, verdict, reason}``: no reader keys them by ``(qid, chunk_id)``, so they are copied byte-identical and
    never repaired.
``pass3``
    ``pass3-lane<NN>.jsonl`` records are ``{label_id, verdict, reason}``: copied byte-identical, never repaired.

A record is REPAIRED only if ALL hold: its ``label_id`` is a line of its lane's shard; its ``qid`` equals that line's;
its ``chunk_id`` differs from the line's; both are UUID-shaped (so same length, same dash positions); they differ in at
most :data:`MAX_HAMMING` characters; the written ``chunk_id`` is not the ``chunk_id`` of ANY line of the pass's shard
set (no collision); the mint check above where the ids are unsalted; and the raw line carries exactly one
``"chunk_id": "<written>"`` pair. The repair replaces ONLY that value's bytes within that one line — every other byte
of the file is unchanged, and the re-parsed line must equal the record with only ``chunk_id`` changed. Anything else is
copied untouched, so the prepass still flags it. A record matching a shard line but failing the rule is listed under
``not_repaired`` with its reason; an unknown-label / malformed record is copied untouched WITHOUT a not_repaired entry
(the prepass flags it on its own).

The report carries counts, lanes, label ids, distances, reasons and file sha256s — never a quote, a reason text or
chunk text. Pure: no database, no model, no network. Exit 0 done, 2 refused (non-empty / same out dir), 3 input error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oi341_shards import mint_label_id  # noqa: E402

__all__ = ["MAX_HAMMING", "PASSES", "main", "repair_lane_bytes", "run"]

#: The near-copy bound the owner's "differs by a typo" is read as (lane 27's slip was one nibble).
MAX_HAMMING = 2

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_LANE_RE = re.compile(r"-lane(\d+)\.jsonl$")


class Refused(Exception):
    pass


#: pass -> (shard prefix, {output prefix: repairable?}, unsalted mint?)
PASSES: dict[str, tuple[str, dict[str, bool], bool]] = {
    "pass1": ("pass1", {"pass1": True}, True),
    "regrade": ("pass1", {"pass1": True}, True),
    "pass2": ("pass2", {"audit": False, "additions": True}, False),
    "pass3": ("pass3", {"pass3": False}, False),
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hamming(a: str, b: str) -> int:
    return sum(1 for x, y in zip(a, b, strict=True) if x != y)


def _lanes(directory: Path, prefix: str) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for path in sorted(directory.glob(f"{prefix}-lane*.jsonl")):
        m = _LANE_RE.search(path.name)
        if m and path.is_file():
            out[m.group(1)] = path
    return out


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()
    ]


def _verdict(
    rec: Any,
    by_id: dict[str, dict[str, Any]],
    all_chunk_ids: set[str],
    unsalted: bool,
) -> tuple[str | None, str | None, int]:
    """(None, None, 0) = not a chunk-id mismatch at all; (reason, None, d) = a mismatch left alone;
    (None, shard_chunk_id, d) = repair."""
    if not isinstance(rec, dict):
        return None, None, 0
    lid, qid, cid = rec.get("label_id"), rec.get("qid"), rec.get("chunk_id")
    if not isinstance(lid, str) or not isinstance(cid, str):
        return None, None, 0
    line = by_id.get(lid)
    if line is None:
        return None, None, 0  # UNKNOWN_LABEL is the prepass's business; nothing to repair against
    want = str(line["chunk_id"])
    if cid == want:
        return None, None, 0
    if qid != str(line["qid"]):
        return "qid_differs", None, 0
    if len(cid) != len(want) or not _UUID.fullmatch(cid) or not _UUID.fullmatch(want):
        return "shape_differs", None, 0
    d = _hamming(cid, want)
    if d > MAX_HAMMING:
        return "hamming_over_bound", None, d
    if cid in all_chunk_ids:
        return "collides_with_shard_chunk", None, d
    if unsalted and mint_label_id(qid, want) != lid:
        return "mint_mismatch", None, d
    return None, want, d


def repair_lane_bytes(
    data: bytes,
    shard: list[dict[str, Any]],
    all_chunk_ids: set[str],
    *,
    unsalted: bool,
) -> tuple[bytes, list[dict[str, Any]], list[dict[str, Any]]]:
    """One lane output file's bytes -> (canonical bytes, repairs, not_repaired). Lines are split on ``\\n`` only (byte-exact;
    the prepass reads with universal newlines), so every byte outside a repaired value survives."""
    by_id = {str(x["label_id"]): x for x in shard}
    lines = data.split(b"\n")
    repairs: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    for i, raw in enumerate(lines):
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue  # malformed: the prepass reads it (and fails) on its own terms
        reason, want, d = _verdict(rec, by_id, all_chunk_ids, unsalted)
        lid = rec.get("label_id") if isinstance(rec, dict) else None
        if reason is not None:
            refused.append({"label_id": lid, "reason": reason, "hamming": d})
            continue
        if want is None:
            continue
        cid = str(rec["chunk_id"])
        pat = re.compile(rb'("chunk_id"\s*:\s*")' + re.escape(cid.encode()) + rb'"')
        hits = pat.findall(raw)
        if len(hits) != 1:
            refused.append({"label_id": lid, "reason": "chunk_id_pair_not_unique", "hamming": d})
            continue
        fixed = want.encode()
        new = pat.sub(lambda m, f=fixed: m.group(1) + f + b'"', raw, count=1)
        expect = dict(rec)
        expect["chunk_id"] = want
        if json.loads(new.decode("utf-8")) != expect or len(new) != len(raw):
            refused.append({"label_id": lid, "reason": "reparse_differs", "hamming": d})
            continue
        lines[i] = new
        repairs.append({"label_id": lid, "hamming": d})
    return b"\n".join(lines), repairs, refused


def run(pass_name: str, shards_dir: Path, outputs_dir: Path, out_dir: Path) -> dict[str, Any]:
    if pass_name not in PASSES:
        raise ValueError(f"unknown pass {pass_name}")
    shard_prefix, out_prefixes, unsalted = PASSES[pass_name]
    if not shards_dir.is_dir() or not outputs_dir.is_dir():
        raise FileNotFoundError(f"shards {shards_dir} / outputs {outputs_dir} must be directories")
    if out_dir.resolve() in (outputs_dir.resolve(), shards_dir.resolve()):
        raise Refused("the canonical dir must differ from the outputs and shard dirs")
    if out_dir.exists() and any(out_dir.iterdir()):
        raise Refused(f"{out_dir} is not empty — a canonical copy is written into a fresh dir")
    shard_paths = _lanes(shards_dir, shard_prefix)
    if not shard_paths:
        raise FileNotFoundError(f"no {shard_prefix}-lane*.jsonl under {shards_dir}")
    shards = {lane: _read_jsonl(p) for lane, p in shard_paths.items()}
    all_chunk_ids = {str(x["chunk_id"]) for lines in shards.values() for x in lines}
    out_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict[str, Any]] = {}
    repairs: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    for prefix, repairable in out_prefixes.items():
        for lane, path in _lanes(outputs_dir, prefix).items():
            data = path.read_bytes()
            new = data
            if repairable and lane in shards:
                new, rep, ref = repair_lane_bytes(
                    data, shards[lane], all_chunk_ids, unsalted=unsalted
                )
                repairs += [{"lane": lane, "file": path.name, **r} for r in rep]
                refused += [{"lane": lane, "file": path.name, **r} for r in ref]
            (out_dir / path.name).write_bytes(new)
            files[path.name] = {"raw_sha256": _sha(data), "canonical_sha256": _sha(new)}
    return {
        "tool": "eval/tools/oi341x_idrepair.py",
        "ruling": "R-136-30",
        "pass": pass_name,
        "shards": str(shards_dir),
        "outputs": str(outputs_dir),
        "canonical": str(out_dir),
        "max_hamming": MAX_HAMMING,
        "unsalted_mint_check": unsalted,
        "files_copied": len(files),
        "files_changed": sum(1 for f in files.values() if f["raw_sha256"] != f["canonical_sha256"]),
        "repaired": len(repairs),
        "not_repaired": len(refused),
        "repairs": repairs,
        "not_repaired_records": refused,
        "files": dict(sorted(files.items())),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("pass_name", choices=tuple(PASSES))
    ap.add_argument("--shards", type=Path, required=True, help="the shard dir the lanes were given")
    ap.add_argument(
        "--outputs", type=Path, required=True, help="the RAW output dir (never written)"
    )
    ap.add_argument("--out", type=Path, required=True, help="a fresh dir for the canonical copy")
    ap.add_argument("--report", type=Path, required=True, help="the repairs JSON (ids/counts only)")
    args = ap.parse_args(argv)
    try:
        report = run(args.pass_name, args.shards, args.outputs, args.out)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError) as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 3
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(
        f"IDREPAIR pass={args.pass_name} files={report['files_copied']} "
        f"changed={report['files_changed']} repaired={report['repaired']} "
        f"not_repaired={report['not_repaired']} "
        f"repairs={[(r['lane'], r['label_id'], r['hamming']) for r in report['repairs']]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
