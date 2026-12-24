"""OI-520 (session 113, lane L-PKD) — the per-labeller SCRATCH mechanism for the OI-341x labelling rounds.

Session 112: the labelling subagents shared ONE session scratchpad; lane 05's hand-rendered copy
(``scratchpad/shard.txt``) was overwritten mid-read by another lane's rendering, exposing ~40 of another shard's
records. A prompt rule ("write scratch files only under a unique dir") is not a mechanism (D-IMPL-191). This kit is:

``mint``    per lane, a FRESH directory ``<scratch-root>/<pass>-lane<NN>-<token>/`` (``os.mkdir`` — fails if it
            exists; mode 0700) holding the lane's readable RENDER of its shard (written ``O_CREAT|O_EXCL`` — never
            overwrites) and a marker ``.lane.json`` (pass, lane, shard / render sha256). The registry
            ``<run-root>/scratch-registry-<pass>.json`` (ORCHESTRATOR path; never inside a lane dir, write-once) maps
            lane -> dir. The dispatch text names the lane's dir the way it names ``<NN>``. REFUSES: a shard outside
            ``<run-root>/local-only/``, a second mint of the same pass, a scratch root inside the run root.
``check``   run before every prepass (the runlines guard): every registered dir exists with its marker and render
            unchanged (sha256), and a CONTENT scan of every file under the scratch root finds
            * no registered ``label_id`` of lane Y inside lane X's dir (``CROSS_LANE``),
            * no registered ``label_id`` in any file OUTSIDE the registered dirs (``FOREIGN_COPY`` — the s112 leak was
              a HAND-NAMED copy, so the scan is on content, never on file names; Fable plan r1 finding 4),
            * no pool-defect report (``oi341x_prepass.POOL_DEFECT_MARKER``) anywhere under the root
              (``POOL_DEFECTS_EXPOSED`` — the flags are orchestrator-side only; Fable r1 finding 5).
            Reports carry ids, lanes, codes and paths only. Exit 2 names the violations.
``regrade`` the blind RE-GRADE shard (OI-521 pass-2 disagreement check): ``n`` pass-1-graded pairs, grade-stratified
            (``rp_topup_requests.relabel_sample``), cut as ONE pass-1 shard for a FRESH lane number; REFUSED when the
            lane number graded any of the SAMPLED originals (sample-scoped: compared with the origin lanes of the pairs
            drawn); the pairs with their original grades go to an orchestrator file.

RESIDUALS (stated, not hidden): labellers sharing one filesystem can still read another dir DELIBERATELY; the kit makes
the ENVIRONMENT failure of s112 (a shared path overwritten) impossible and a copy under the root detectable — EXCEPT inside
a dir minted for ANOTHER pass of the run root, which this pass's check skips (that pass's home; its own check covers it).
True isolation (one scratch root per agent) is a harness property. No database, no model.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oi341_shards import PASS1_FIELDS, PASS2_FIELDS, pass1_records  # noqa: E402
from oi341x_prepass import POOL_DEFECT_MARKER  # noqa: E402

__all__ = ["KitRefused", "check", "mint", "regrade", "regrade_reading", "render"]

PASSES = ("pass1", "pass2", "pass3", "regrade", "topup", "need", "question")
#: authoring passes render every key of their input rows (need / question shards carry no label_id and no grade)
RAW_PASSES = ("need", "question")
LABEL_ID = re.compile(rb"lab-[0-9a-f]{16}")
MARKER = ".lane.json"
SCAN_MAX_BYTES = 64 * 1024 * 1024


class KitRefused(RuntimeError):
    """A pre-condition of the scratch mechanism does not hold; nothing was written."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]


def render(records: Iterable[Mapping[str, Any]], pass_name: str) -> str:
    """The readable form of a shard: one block per record, the pass's own fields only (nothing else can leak)."""
    rows = list(records)
    if pass_name in RAW_PASSES:
        fields: tuple[str, ...] = tuple(dict.fromkeys(k for r in rows for k in r))
    else:
        fields = PASS1_FIELDS if pass_name in ("pass1", "regrade", "topup") else PASS2_FIELDS
    out: list[str] = []
    for i, r in enumerate(rows, start=1):
        out.append(f"===== record {i} / {len(rows)} =====")
        for k in fields:
            if k in r:
                v = r[k]
                out.append(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}")
    return "\n".join(out) + "\n"


def _write_excl(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def mint(
    run_root: Path,
    pass_name: str,
    shards: Mapping[str, Path],
    scratch_root: Path,
    *,
    token: str | None = None,
) -> dict[str, Any]:
    """Create one fresh dir + render per lane; write the orchestrator registry. See the module doc."""
    if pass_name not in PASSES:
        raise KitRefused(f"unknown pass {pass_name!r}")
    run_root, scratch_root = run_root.resolve(), scratch_root.resolve()
    if not scratch_root.is_dir():
        raise KitRefused(f"scratch root {scratch_root} is not a directory")
    if scratch_root == run_root or run_root in scratch_root.parents:
        raise KitRefused(
            "the scratch root may not sit inside the run root (the registry and outputs live there)"
        )
    registry_path = run_root / f"scratch-registry-{pass_name}.json"
    if registry_path.exists():
        raise KitRefused(f"{registry_path} exists: a pass is minted ONCE (write-once)")
    local = (run_root / "local-only").resolve()
    lanes: dict[str, Any] = {}
    plan: list[tuple[str, Path, Path]] = []
    for lane, shard_path in sorted(shards.items()):
        sp = shard_path.resolve()
        if local not in sp.parents:
            raise KitRefused(f"lane {lane}: shard {sp} is not under {local}")
        d = scratch_root / f"{pass_name}-lane{lane}-{token or secrets.token_hex(8)}"
        if d == scratch_root or any(d == x for _l, _s, x in plan):
            raise KitRefused(f"lane {lane}: resolves to a directory another lane holds")
        plan.append((lane, sp, d))
    for lane, shard_path, d in plan:
        try:
            os.mkdir(d, 0o700)
        except FileExistsError as exc:
            raise KitRefused(
                f"lane {lane}: {d} already exists — a lane dir is always FRESH"
            ) from exc
        shard_bytes = shard_path.read_bytes()
        rendered = render(_read_jsonl(shard_path), pass_name).encode("utf-8")
        render_path = d / f"render-{pass_name}-lane{lane}.txt"
        _write_excl(render_path, rendered)
        marker = {
            "pass": pass_name,
            "lane": lane,
            "shard": str(shard_path.resolve()),
            "shard_sha256": _sha(shard_bytes),
            "render_sha256": _sha(rendered),
        }
        _write_excl(d / MARKER, (json.dumps(marker, sort_keys=True) + "\n").encode("utf-8"))
        lanes[lane] = {**marker, "dir": str(d), "render": str(render_path)}
    registry = {
        "tool": "eval/tools/oi341x_labelkit.py mint",
        "pass": pass_name,
        "scratch_root": str(scratch_root),
        "lanes": lanes,
    }
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    _write_excl(
        registry_path, (json.dumps(registry, indent=1, sort_keys=True) + "\n").encode("utf-8")
    )
    return registry


def _ids(data: bytes) -> set[str]:
    return {m.decode() for m in LABEL_ID.findall(data)}


def check(run_root: Path, pass_name: str, *, allow: Iterable[Path] = ()) -> dict[str, Any]:
    """Verify the minted dirs and CONTENT-scan the scratch root (ids / lanes / codes / paths only in the report)."""
    registry_path = run_root.resolve() / f"scratch-registry-{pass_name}.json"
    if not registry_path.is_file():
        raise KitRefused(f"no registry {registry_path}: this pass was never minted")
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    scratch_root = Path(registry["scratch_root"])
    allowed = {p.resolve() for p in allow}
    violations: list[dict[str, Any]] = []
    lane_ids: dict[str, set[str]] = {}
    lane_dirs: dict[Path, str] = {}
    for lane, rec in sorted(registry["lanes"].items()):
        d = Path(rec["dir"])
        lane_dirs[d] = lane
        shard = Path(rec["shard"])
        if not shard.is_file() or _sha(shard.read_bytes()) != rec["shard_sha256"]:
            violations.append({"lane": lane, "code": "SHARD_CHANGED"})
            continue
        lane_ids[lane] = _ids(shard.read_bytes())
        marker = d / MARKER
        render_path = Path(rec["render"])
        if not d.is_dir() or not marker.is_file():
            violations.append({"lane": lane, "code": "DIR_OR_MARKER_MISSING"})
            continue
        m = json.loads(marker.read_text(encoding="utf-8"))
        if (
            m.get("shard_sha256") != rec["shard_sha256"]
            or m.get("render_sha256") != rec["render_sha256"]
        ):
            violations.append({"lane": lane, "code": "MARKER_CHANGED"})
        if not render_path.is_file() or _sha(render_path.read_bytes()) != rec["render_sha256"]:
            violations.append({"lane": lane, "code": "RENDER_CHANGED", "path": str(render_path)})
    owner_of: dict[str, str] = {i: lane for lane, ids in lane_ids.items() for i in ids}
    # dirs minted for OTHER passes of this run root are their own homes (checked by their own pass's check): a
    # re-grade shard legitimately carries pass-1 ids, a pass-2 render the same (qid, chunk) under salted ids
    other_dirs = {
        Path(rec["dir"])
        for reg_path in sorted(run_root.resolve().glob("scratch-registry-*.json"))
        if reg_path != registry_path
        for rec in json.loads(reg_path.read_text(encoding="utf-8")).get("lanes", {}).values()
    }
    scanned = 0
    for dirpath, _dirnames, filenames in os.walk(scratch_root):
        for name in filenames:
            path = Path(dirpath) / name
            if path.resolve() in allowed or path.is_symlink():
                continue
            if any(d == path.parent or d in path.parents for d in other_dirs):
                continue
            try:
                if path.stat().st_size > SCAN_MAX_BYTES:
                    violations.append({"code": "UNSCANNED_LARGE_FILE", "path": str(path)})
                    continue
                data = path.read_bytes()
            except OSError:
                continue
            scanned += 1
            if POOL_DEFECT_MARKER.encode() in data:
                violations.append({"code": "POOL_DEFECTS_EXPOSED", "path": str(path)})
            found = _ids(data) & set(owner_of)
            if not found:
                continue
            home = next(
                (lane for d, lane in lane_dirs.items() if d == path.parent or d in path.parents),
                None,
            )
            foreign = sorted({owner_of[i] for i in found if owner_of[i] != home})
            if home is None:
                violations.append(
                    {"code": "FOREIGN_COPY", "path": str(path), "lanes": foreign, "ids": len(found)}
                )
            elif foreign:
                violations.append(
                    {"code": "CROSS_LANE", "path": str(path), "home": home, "lanes": foreign}
                )
    return {
        "tool": "eval/tools/oi341x_labelkit.py check",
        "pass": pass_name,
        "lanes": sorted(registry["lanes"]),
        "files_scanned": scanned,
        "violations": violations,
        "clean": not violations,
    }


def regrade(
    pool: list[dict[str, Any]],
    pass1_dir: Path,
    *,
    lane: str,
    n: int,
    seed: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """(shard lines, relabel pool rows, pairs with ORIGINAL grades). Refuses a lane that graded any original."""
    from rp_topup_requests import relabel_sample

    grades: dict[tuple[str, str], int] = {}
    origin: dict[tuple[str, str], str] = {}
    for path in sorted(pass1_dir.glob("pass1-lane*.jsonl")):
        m = re.search(r"-lane(\d+)\.jsonl$", path.name)
        if not m:
            continue
        for r in _read_jsonl(path):
            key = (str(r["qid"]), str(r["chunk_id"]))
            grades[key] = int(r["grade"])
            origin[key] = m.group(1)
    rows, pairs = relabel_sample(pool, grades, n=n, seed=seed)
    lanes_of_originals = sorted({origin[(p["qid"], p["chunk_id"])] for p in pairs})
    if lane in lanes_of_originals:
        raise KitRefused(
            f"regrade lane {lane} graded originals in this sample (lanes {lanes_of_originals}) — the re-grade must be "
            "blind to its own pass-1 grade: choose a lane number no pass-1 lane used"
        )
    for p in pairs:
        p["origin_lane"] = origin[(p["qid"], p["chunk_id"])]
    lines = pass1_records(rows, seed=seed)
    return lines, rows, pairs


def regrade_reading(
    pairs: list[Mapping[str, Any]],
    regrade_records: list[Mapping[str, Any]],
    pass2_lines: list[Mapping[str, Any]],
    pass2_verdicts: Mapping[str, str],
) -> dict[str, Any]:
    """REPORT-ONLY (PREREG Rev 1 §B): (i) the blind re-grade's relevance agreement (grade >= 2 vs < 2) with the
    original pass-1 grade; (ii) ``pass2_contested_catch`` = of the pairs the re-grade FLIPS, the share whose pass-2
    audit was non-OK (the pass-2 record found by (qid, chunk_id) — its label_id is salted per shard), with n each.
    A rubber-stamp pass 2 reads 0 here whatever its canary catch."""
    orig = {(str(p["qid"]), str(p["chunk_id"])): int(p["original_grade"]) for p in pairs}
    regrade = {(str(r["qid"]), str(r["chunk_id"])): int(r["grade"]) for r in regrade_records}
    p2_id = {(str(x["qid"]), str(x["chunk_id"])): str(x["label_id"]) for x in pass2_lines}
    both = sorted(set(orig) & set(regrade))
    agree = sum(1 for k in both if (orig[k] >= 2) == (regrade[k] >= 2))
    flipped = [k for k in both if (orig[k] >= 2) != (regrade[k] >= 2)]
    audited = [k for k in flipped if p2_id.get(k) in pass2_verdicts]
    caught = sum(1 for k in audited if pass2_verdicts[p2_id[k]] != "OK")
    return {
        "n_pairs": len(pairs),
        "n_regraded": len(both),
        "relevance_agreement": round(agree / len(both), 4) if both else None,
        "binary_flips": len(flipped),
        "binary_flips_lenient": sum(1 for k in flipped if regrade[k] >= 2),
        "binary_flips_strict": sum(1 for k in flipped if regrade[k] < 2),
        "flips_with_a_pass2_verdict": len(audited),
        "pass2_contested_catch": round(caught / len(audited), 4) if audited else None,
        "note": "report-only with its n; no floor is pinned at this n (PREREG Rev 1 §B)",
    }


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    path.write_text(data, encoding="utf-8")
    return _sha(data.encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mint")
    m.add_argument("--run-root", type=Path, required=True)
    m.add_argument("--pass", dest="pass_name", choices=PASSES, required=True)
    m.add_argument(
        "--shards", type=Path, nargs="+", required=True, help="<prefix>-laneNN.jsonl files"
    )
    m.add_argument("--scratch-root", type=Path, required=True)
    c = sub.add_parser("check")
    c.add_argument("--run-root", type=Path, required=True)
    c.add_argument("--pass", dest="pass_name", choices=PASSES, required=True)
    c.add_argument(
        "--allow", type=Path, nargs="*", default=[], help="orchestrator files the scan may skip"
    )
    c.add_argument("--report", type=Path, required=True)
    g = sub.add_parser("regrade")
    g.add_argument("--pool", type=Path, required=True, help="the round's labelling pool")
    g.add_argument("--pass1", type=Path, required=True, help="the round's pass-1 OUTPUT dir")
    g.add_argument("--lane", required=True, help="two-digit lane number no pass-1 lane used")
    g.add_argument("--n", type=int, default=40)
    g.add_argument("--seed", type=int, default=113)
    g.add_argument(
        "--out-dir", type=Path, required=True, help="local-only dir for the regrade shard + pool"
    )
    g.add_argument(
        "--pairs-out", type=Path, required=True, help="orchestrator file: pairs + original grades"
    )
    g.add_argument("--report", type=Path, required=True)
    rr = sub.add_parser("regrade-read")
    rr.add_argument("--pairs", type=Path, required=True)
    rr.add_argument(
        "--regrade", type=Path, nargs="+", required=True, help="the regrade lane's pass-1 output"
    )
    rr.add_argument("--pass2-shards", type=Path, required=True, help="the pass-2 input dir")
    rr.add_argument(
        "--pass2", type=Path, required=True, help="the pass-2 output dir (audit-lane*.jsonl)"
    )
    rr.add_argument("--report", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "mint":
            shards = {}
            for p in args.shards:
                mm = re.search(r"-lane(\d+)\.jsonl$", p.name)
                if not mm:
                    raise KitRefused(f"{p}: not a <prefix>-laneNN.jsonl shard")
                shards[mm.group(1)] = p
            reg = mint(args.run_root, args.pass_name, shards, args.scratch_root)
            for lane, rec in sorted(reg["lanes"].items()):
                print(f"lane {lane}: {rec['dir']}")
            return 0
        if args.cmd == "check":
            rep = check(args.run_root, args.pass_name, allow=args.allow)
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(rep, indent=1) + "\n", encoding="utf-8")
            print(
                json.dumps(
                    {k: rep[k] for k in ("pass", "files_scanned", "clean")}
                    | {"violations": len(rep["violations"])}
                )
            )
            return 0 if rep["clean"] else 2
        if args.cmd == "regrade-read":
            lines2 = [
                r
                for p in sorted(args.pass2_shards.glob("pass2-lane*.jsonl"))
                for r in _read_jsonl(p)
            ]
            verdicts = {
                str(r["label_id"]): str(r.get("verdict"))
                for p in sorted(args.pass2.glob("audit-lane*.jsonl"))
                for r in _read_jsonl(p)
            }
            rep = regrade_reading(
                _read_jsonl(args.pairs),
                [r for p in args.regrade for r in _read_jsonl(p)],
                lines2,
                verdicts,
            )
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(rep, indent=1) + "\n", encoding="utf-8")
            print(json.dumps(rep))
            return 0
        lines, rows, pairs = regrade(
            _read_jsonl(args.pool), args.pass1, lane=args.lane, n=args.n, seed=args.seed
        )
        shard_sha = _write_jsonl(args.out_dir / f"pass1-lane{args.lane}.jsonl", lines)
        pool_sha = _write_jsonl(args.out_dir / "regrade-pool.jsonl", rows)
        pairs_sha = _write_jsonl(args.pairs_out, pairs)
        by_grade: dict[str, int] = {}
        for p in pairs:
            by_grade[str(p["original_grade"])] = by_grade.get(str(p["original_grade"]), 0) + 1
        rep = {
            "tool": "eval/tools/oi341x_labelkit.py regrade",
            "lane": args.lane,
            "n": len(pairs),
            "by_original_grade": dict(sorted(by_grade.items())),
            "origin_lanes": sorted({p["origin_lane"] for p in pairs}),
            "shard_sha256": shard_sha,
            "pool_sha256": pool_sha,
            "pairs_sha256": pairs_sha,
        }
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(rep, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(rep))
        return 0
    except KitRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
