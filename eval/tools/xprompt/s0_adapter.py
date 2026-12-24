"""XPROMPT — S0's two live seed-146 runs as SIDE-LAYER material for the pre-tag C3 / C4 (session 146; TASKPLAN-XB2 r2
XB2-E, K-3, K-4; the card's section 8 "C3's FLOOR").

S0 (D-1348, D-1365) ran both arms twice on the same 24 draw rows (4 chunks each, 96 chunks) of THIS serve:
``/home/user/km-runs/s146/xb1/s0-20261207T061045Z/out`` (run A) and ``.../s0-20261207T081054Z/out`` (run B). Each run
keeps, per draw row and arm, production's STORED payloads (``local-only/payloads/<nnn>-<T|X>.json``: claims,
relations, entities per chunk; doc_counters; the relation step's record; the calls with their finish / stop reasons)
and a manifest of the draw (``local-only/manifest.json``: per row n, language, doc_id, chunk_ids, chunk_text_sha256).
This adapter writes one of those (run, arm) halves as a run directory in the shape of TASKPLAN-XB2 3.2, read and
written through ``xprompt.sidefile``:

  <run id>.side.jsonl   ``xp-side/1``, one row a draw row (unit_id ``s0-<nnn>``, leg R, the arm, the run label given),
                        ``adapter: s0-adapted``; with the chunk texts (below) the rows are built by
                        ``sidefile.side_row`` itself, so every stored fact carries its unit number by production's own
                        unit builder from its STORED offsets (``sidefile.fact_unit``; no text join, EVAL.12)
  <run id>.calls.jsonl  one row a recorded call (no text): the ledger unit, class, schema name, finish / stop reason,
                        guard, completion and max tokens (M10 / H2 "from each run's own ledger")
  run.json              adapter s0-adapted, of_record false, the arm, the run label, the S0 identity before / after,
                        the source files' sha256, and ``units_mapped`` (facts with / without a unit number)

There is NO raw layer and NO derived file: S0 kept no raw answers, so every measure on the raw layer (H1's distinct
drops, the unit verdicts) reads NO READING on this material, by construction (the card's RERUN names them absent).

THE CHUNK TEXTS. S0's local-only files hold no chunk text (checked: the manifest keeps text sha256 only). H3 / H3d
(unit coverage) need each stored fact's unit, and G1 / G2 / X1 (production's locator) and KG1 (quote snapping) need
the chunk text. This module READS NO STORE (TASKPLAN-XB2 XB2-E). It takes an optional chunk-text file
(``--texts``, local-only, schema ``xp-s0-texts/1``: ``{"units": {"s0-<nnn>": [chunk dict, ...]}}``, each chunk dict
= ``ExtractChunk.as_dict()`` of production's reader ``load_extract_doc`` for that row's chunk ids, JSON-safe) and
verifies every chunk's text sha256 against S0's manifest (a moved byte refuses). ``plan-texts`` prints the read the
file needs (row -> chunk ids; ids only, under local-only). Without the file the side rows carry ``n_units`` null and
every fact ``unit`` null (``unit_how: no-text``): the unit-keyed and text-keyed rules are then NOT on the S0 pair,
which K0 r2 (K-9) names an EVAL.32 stop before the tag, not a fallback to the stub.

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -m xprompt.s0_adapter adapt --s0 <run>/out --arm T|X \\
        --run T1|T2|X --out <dir>/local-only/s0 [--texts F] [--run-id ID]
    PYTHONPATH=... python -m xprompt.s0_adapter plan-texts --s0 <run>/out --out <dir>/local-only/s0-texts-plan.json
    PYTHONPATH=... python -m xprompt.s0_adapter frames --s0 <run>/out --texts F --out <dir>/local-only/s0-frames.json

Exit codes: 0 done, 2 refused. Output on stdout: counts and paths only.

No model, no database, no network.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import types
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

TEXTS_SCHEMA = "xp-s0-texts/1"
ADAPTER = "s0-adapted"
ARMS = ("T", "X")
RUN_LABELS = ("T1", "T2", "X")


class AdapterRefused(RuntimeError):
    """The S0 material or the text file does not pass a door (exit 2)."""


def sha_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def sha_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def unit_id_of(n: int) -> str:
    """The unit id of S0 draw row ``n``: stable across run A and run B (their manifests are byte-identical), never a
    document id (two ids sit under two languages in S0's draw)."""
    return f"s0-{int(n):03d}"


def load_manifest(s0_out: Path) -> list[dict[str, Any]]:
    p = Path(s0_out) / "local-only" / "manifest.json"
    if not p.is_file():
        raise AdapterRefused(f"{p}: no S0 manifest")
    rows = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise AdapterRefused(f"{p}: not a list of draw rows")
    for r in rows:
        if len(r.get("chunk_ids") or []) != len(r.get("chunk_text_sha256") or []):
            raise AdapterRefused(
                f"{p}: row {r.get('n')} has chunk ids and text sha256 of different lengths"
            )
    return rows


def load_texts(
    path: Path, manifest: Sequence[Mapping[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """The chunk-text file, door-checked: every manifest row present with exactly its chunk ids, each text hashing to
    the manifest's sha256; nothing else in the file."""
    obj = json.loads(Path(path).read_text(encoding="utf-8"))
    if obj.get("schema") != TEXTS_SCHEMA:
        raise AdapterRefused(f"{path}: schema {obj.get('schema')!r}, not {TEXTS_SCHEMA}")
    units = obj.get("units")
    if not isinstance(units, Mapping):
        raise AdapterRefused(f"{path}: no units map")
    want = {unit_id_of(r["n"]): r for r in manifest}
    extra = sorted(set(units) - set(want))
    if extra:
        raise AdapterRefused(f"{path}: {len(extra)} units the S0 manifest does not list")
    out: dict[str, list[dict[str, Any]]] = {}
    for uid, row in want.items():
        chunks = units.get(uid)
        if not isinstance(chunks, list):
            raise AdapterRefused(f"{path}: unit {uid} missing")
        by_id = {str(c.get("chunk_id") or c.get("id")): c for c in chunks}
        ids = [str(x) for x in row["chunk_ids"]]
        if sorted(by_id) != sorted(ids):
            raise AdapterRefused(f"{path}: unit {uid} chunk ids differ from the S0 manifest")
        ordered = []
        for seq, (cid, sha) in enumerate(zip(ids, row["chunk_text_sha256"], strict=True)):
            c = dict(by_id[cid])
            if sha_text(str(c.get("text") or "")) != sha:
                raise AdapterRefused(
                    f"{path}: unit {uid} chunk {seq}: text sha256 differs from the S0 manifest"
                )
            missing = [k for k in ("char_start", "char_end", "language", "section") if k not in c]
            if missing:
                raise AdapterRefused(
                    f"{path}: unit {uid} chunk {seq}: no {missing} (ExtractChunk.as_dict() keys)"
                )
            c["chunk_id"] = cid
            c["id"] = cid
            c.setdefault("seq", seq)
            ordered.append(c)
        out[uid] = ordered
    return out


def chunks_s0(
    texts_path: Path, s0_out: Path | None = None
) -> Callable[[str], list[dict[str, Any]]]:
    """unit_id -> the chunk dicts of the S0 text file (the chunk source shape of ``sidefile.chunks_legr``). With
    ``s0_out`` the file is door-checked against that run's manifest first."""
    if s0_out is not None:
        units = load_texts(texts_path, load_manifest(s0_out))
    else:
        obj = json.loads(Path(texts_path).read_text(encoding="utf-8"))
        units = {str(k): [dict(c) for c in v] for k, v in (obj.get("units") or {}).items()}

    def of(unit_id: str) -> list[dict[str, Any]]:
        if unit_id not in units:
            raise AdapterRefused(f"unit {unit_id} is not in the S0 text file")
        return [dict(c) for c in units[unit_id]]

    return of


FRAMES_SCHEMA = "xp-frames/1"


def frames_doc(texts_path: Path, s0_out: Path) -> dict[str, Any]:
    """The scorer's chunk frames of the S0 draw (``legr_score.load_frames``' ``xp-frames/1``): one document per draw
    row (``s0-<nnn>``) with its chunks' text and canonical offsets, door-checked against the S0 manifest."""
    manifest = load_manifest(s0_out)
    units = load_texts(texts_path, manifest)
    lang = {unit_id_of(r["n"]): r.get("language") for r in manifest}
    keys = ("chunk_id", "seq", "language", "section", "text", "char_start", "char_end", "plurality")
    return {
        "schema": FRAMES_SCHEMA,
        "source": "s0_adapter frames: the S0 draw's chunks by production's reader (xp-s0-texts/1), sha-checked",
        "documents": {
            uid: {"language": lang[uid], "chunks": [{k: c.get(k) for k in keys} for c in chunks]}
            for uid, chunks in sorted(units.items())
        },
    }


# ================================================================================================== rows


def _prep(payload_file: Mapping[str, Any]) -> types.SimpleNamespace:
    """The parts of production's ExtractPrep that ``sidefile.side_row`` reads, from one S0 payload file (S0 kept no
    pass records)."""
    return types.SimpleNamespace(
        payloads={str(k): v for k, v in (payload_file.get("payloads") or {}).items()},
        doc_counters=payload_file.get("doc_counters") or {},
        relation_step=payload_file.get("relation_step"),
        pass_records=[],
        n_passes=0,
        stop_reason=None,
    )


def _textless_row(
    *, arm: str, run: str, uid: str, row: Mapping[str, Any], prep: types.SimpleNamespace
) -> dict[str, Any]:
    """The side row WITHOUT chunk text: sidefile's keys, n_units null, every fact's unit null (``no-text``)."""
    from xc2.run import harness_claim, staging

    from xprompt import sidefile

    chunks = []
    for seq, (cid, sha) in enumerate(zip(row["chunk_ids"], row["chunk_text_sha256"], strict=True)):
        payload = prep.payloads.get(str(cid))
        rec: dict[str, Any] = {
            "chunk_id": str(cid),
            "seq": seq,
            "language": row.get("language"),
            "text_sha256": sha,
            "char_start": None,
            "n_units": None,
            "has_payload": payload is not None,
            "entities": [],
            "relations": [],
            "claims": [],
        }
        if payload is not None:
            rec["entities"] = [sidefile._entity(e) for e in payload.get("entities") or []]
            rec["relations"] = [sidefile._relation(r) for r in payload.get("relations") or []]
            claims = []
            for c in payload.get("claims") or []:
                out = harness_claim(c)
                out.update(
                    claim_id=c.get("claim_id"),
                    sighting_passes=sorted(int(x) for x in c.get("sighting_passes") or []),
                    support=c.get("support"),
                    language=c.get("language"),
                    unit=None,
                    unit_how="no-text",
                )
                claims.append(out)
            claims.sort(key=sidefile.canonical)
            rec["claims"] = claims
            rec["extractor_version"] = payload.get("extractor_version")
        chunks.append(rec)
    counters = sidefile._numeric(prep.doc_counters)
    return {
        "schema": sidefile.SIDE_SCHEMA,
        "leg": "R",
        "arm": arm,
        "run": run,
        "unit_id": uid,
        "language": row.get("language"),
        "source_type": None,
        "adapter": ADAPTER,
        "chunks": chunks,
        "doc_counters": counters,
        "relation_step": json.loads(sidefile.canonical(prep.relation_step))
        if prep.relation_step
        else None,
        "pass_records": [],
        "n_passes": 0,
        "stop_reason": None,
        "staging": staging(counters, sum(len(c["claims"]) for c in chunks)),
        "error": None,
        "cut": None,
    }


def call_rows(
    payload_file: Mapping[str, Any], uid: str, run: str, start: int
) -> list[dict[str, Any]]:
    """The recorded calls of one (row, arm) as calls rows (no text). A raised call keeps a row (ok false)."""
    from xc2.run import call_class

    out = []
    n = start
    for c in payload_file.get("calls") or []:
        out.append(
            {
                "call_no": n,
                "unit_id": uid,
                "run": run,
                "unit": c.get("unit"),
                "call_unit": c.get("unit"),
                "class": call_class(c.get("unit")),
                "schema_name": c.get("name"),
                "system_sha256": c.get("system_sha256"),
                "finish_reason": c.get("finish"),
                "stop_reason": c.get("stop"),
                "guard_sent": c.get("guard"),
                "completion_tokens": c.get("completion_tokens"),
                "max_tokens": c.get("max_tokens"),
                "prompt_tokens": None,
                "latency_ms": None,
                "ok": True,
                "error": None,
            }
        )
        n += 1
    for c in payload_file.get("calls_raised") or []:
        cc = c if isinstance(c, Mapping) else {"error": str(c)}
        out.append(
            {
                "call_no": n,
                "unit_id": uid,
                "run": run,
                "unit": cc.get("unit"),
                "call_unit": cc.get("unit"),
                "class": call_class(cc.get("unit")),
                "ok": False,
                "raised": True,
                "error": cc.get("error") or cc.get("class"),
            }
        )
        n += 1
    return out


def adapt(
    s0_out: Path, arm: str, run: str, *, texts: Path | None = None, run_id: str | None = None
) -> tuple[str, dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """(run id, run.json, side rows, calls rows) of one S0 (run, arm) half. Refuses an arm or run label outside the
    contract, a missing payload file, or a text file that fails its door."""
    from xprompt import sidefile

    if arm not in ARMS:
        raise AdapterRefused(f"arm {arm!r} not in {ARMS}")
    if run not in RUN_LABELS:
        raise AdapterRefused(f"run label {run!r} not in {RUN_LABELS}")
    s0_out = Path(s0_out)
    manifest = load_manifest(s0_out)
    chunk_texts = load_texts(texts, manifest) if texts is not None else None
    side: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    sources: dict[str, str] = {"manifest.json": sha_file(s0_out / "local-only" / "manifest.json")}
    mapped = unmapped = 0
    for row in sorted(manifest, key=lambda r: int(r["n"])):
        uid = unit_id_of(row["n"])
        pf = s0_out / "local-only" / "payloads" / f"{int(row['n']):03d}-{arm}.json"
        if not pf.is_file():
            raise AdapterRefused(f"{pf}: missing")
        sources[pf.name] = sha_file(pf)
        payload_file = json.loads(pf.read_text(encoding="utf-8"))
        prep = _prep(payload_file)
        if chunk_texts is not None:
            r = sidefile.side_row(
                leg="R",
                arm=arm,
                run=run,
                unit_id=uid,
                language=row.get("language"),
                chunks=chunk_texts[uid],
                prep=prep,
                adapter=ADAPTER,
            )
        else:
            r = _textless_row(arm=arm, run=run, uid=uid, row=row, prep=prep)
        for ch in r["chunks"]:
            for c in ch["claims"]:
                if c.get("unit") is None:
                    unmapped += 1
                else:
                    mapped += 1
        side.append(r)
        calls.extend(call_rows(payload_file, uid, run, len(calls)))
    s0 = (
        json.loads((s0_out / "s0.json").read_text(encoding="utf-8"))
        if (s0_out / "s0.json").is_file()
        else {}
    )
    ident = s0.get("identity") or {}
    alias = str(s0.get("alias") or (ident.get("before") or {}).get("alias") or "unknown")
    rid = run_id or f"s0-{s0_out.parent.name.removeprefix('s0-')}-{arm}-{run}"
    rj: dict[str, Any] = {
        "schema": "xp-run/1",
        "run_id": rid,
        "leg": "R",
        "arm": arm,
        "run": run,
        "adapter": ADAPTER,
        "of_record": False,
        "void": False,
        "limit_units": None,
        "prompt_variant": "xp1" if arm == "X" else None,
        "identity_start": {alias: ident.get("before")} if ident.get("before") else {},
        "identity_end": {alias: ident.get("after")} if ident.get("after") else {},
        "s0_source": {"dir": str(s0_out), "sha256": sources, "verdict": s0.get("verdict")},
        "texts": None if texts is None else {"path": str(texts), "sha256": sha_file(Path(texts))},
        "units_mapped": {
            "with_unit": mapped,
            "without_unit": unmapped,
            "by": "sidefile.fact_unit" if texts else "no-text",
        },
        "raw_layer": "absent (S0 kept no raw answers): H1's distinct drops and the unit verdicts read NO READING",
        "calls_untagged": {
            "count": sum(1 for c in calls if c.get("unit") is None),
            "of": len(calls),
            "note": "a recorded call with no ledger unit tag has no M10 group: H2 is NOT READ on S0 material "
            "(card 6.1: H2 by arithmetic; D-1390)",
        },
        "note": "S0 run material adapted for the pre-tag C3 / C4 (TASKPLAN-XB2 K-3): NOT A READING",
    }
    return rid, rj, side, calls


def write_adapted(
    out_root: Path,
    rid: str,
    rj: dict[str, Any],
    side: list[dict[str, Any]],
    calls: list[dict[str, Any]],
) -> Path:
    from xprompt import sidefile

    d = Path(out_root) / rid
    if d.exists():
        raise AdapterRefused(f"{d}: exists")
    d.mkdir(parents=True)
    names = sidefile.file_names(rid)
    rj = dict(rj)
    rj["files"] = {"side": names["side"], "calls": names["calls"]}
    rj["sha256"] = {
        "side": sidefile.write_jsonl(d / names["side"], side),
        "calls": sidefile.write_jsonl(d / names["calls"], calls),
    }
    (d / "run.json").write_text(
        json.dumps(rj, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return d


def _local_only(p: Path) -> bool:
    return "local-only" in Path(p).resolve().parts


def cmd_adapt(a: argparse.Namespace) -> int:
    if not _local_only(a.out):
        print(
            "XP-S0ADAPT REFUSED: --out must be under a local-only directory (LANE.09)",
            file=sys.stderr,
        )
        return 2
    try:
        rid, rj, side, calls = adapt(Path(a.s0), a.arm, a.run, texts=a.texts, run_id=a.run_id)
        d = write_adapted(Path(a.out), rid, rj, side, calls)
    except AdapterRefused as exc:
        print(f"XP-S0ADAPT REFUSED: {exc}", file=sys.stderr)
        return 2
    um = rj["units_mapped"]
    print(
        f"XP-S0ADAPT OK run={rid} arm={a.arm} label={a.run} units={len(side)} calls={len(calls)} "
        f"facts_with_unit={um['with_unit']} facts_without_unit={um['without_unit']} by={um['by']} "
        f"calls_untagged={rj['calls_untagged']['count']} out={d}",
        flush=True,
    )
    return 0


def cmd_plan_texts(a: argparse.Namespace) -> int:
    if not _local_only(a.out):
        print(
            "XP-S0ADAPT REFUSED: --out must be under a local-only directory (LANE.09)",
            file=sys.stderr,
        )
        return 2
    try:
        manifest = load_manifest(Path(a.s0))
    except AdapterRefused as exc:
        print(f"XP-S0ADAPT REFUSED: {exc}", file=sys.stderr)
        return 2
    plan = {
        "schema": "xp-s0-texts-plan/1",
        "reader": "km.claims.extract.load_extract_doc(conn, Job(stage='extract', doc_id=<doc_id>, payload={'only_chunks': "
        "<chunk_ids>}), cfg), read-only on km (MIG.06, MIG.12); write ExtractChunk.as_dict() per chunk under units",
        "units": {
            unit_id_of(r["n"]): {"doc_id": r["doc_id"], "chunk_ids": list(r["chunk_ids"])}
            for r in manifest
        },
    }
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(plan, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    n = sum(len(r["chunk_ids"]) for r in manifest)
    print(f"XP-S0ADAPT PLAN-TEXTS units={len(manifest)} chunks={n} out={out}", flush=True)
    return 0


def cmd_frames(a: argparse.Namespace) -> int:
    if not _local_only(a.out):
        print(
            "XP-S0ADAPT REFUSED: --out must be under a local-only directory (LANE.09)",
            file=sys.stderr,
        )
        return 2
    out = Path(a.out)
    if out.exists():
        print(f"XP-S0ADAPT REFUSED: {out} exists", file=sys.stderr)
        return 2
    try:
        doc = frames_doc(Path(a.texts), Path(a.s0))
    except AdapterRefused as exc:
        print(f"XP-S0ADAPT REFUSED: {exc}", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    n = sum(len(d["chunks"]) for d in doc["documents"].values())
    print(
        f"XP-S0ADAPT FRAMES documents={len(doc['documents'])} chunks={n} sha256={sha_file(out)} out={out}",
        flush=True,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m xprompt.s0_adapter")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("adapt", help="one S0 (run, arm) half as a side-layer run directory")
    p.add_argument("--s0", required=True, help="an S0 run's out/ directory")
    p.add_argument("--arm", required=True, choices=ARMS)
    p.add_argument("--run", required=True, choices=RUN_LABELS)
    p.add_argument("--out", required=True)
    p.add_argument(
        "--texts",
        type=Path,
        default=None,
        help="the S0 chunk-text file (xp-s0-texts/1, local-only)",
    )
    p.add_argument("--run-id", default=None)
    p.set_defaults(func=cmd_adapt)
    q = sub.add_parser("plan-texts", help="the store read the chunk-text file needs (ids only)")
    q.add_argument("--s0", required=True)
    q.add_argument("--out", required=True)
    q.set_defaults(func=cmd_plan_texts)
    f = sub.add_parser(
        "frames", help="the scorer's chunk frames (xp-frames/1) of the S0 draw, from the text file"
    )
    f.add_argument("--s0", required=True)
    f.add_argument("--texts", required=True)
    f.add_argument("--out", required=True)
    f.set_defaults(func=cmd_frames)
    a = ap.parse_args(argv)
    return int(a.func(a))


if __name__ == "__main__":
    sys.exit(main())
