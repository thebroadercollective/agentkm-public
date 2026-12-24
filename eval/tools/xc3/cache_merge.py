"""XC3 THE MERGE (DESIGN-XC3 r1 3.2; controller D-1521 review point 4, D-1532 (c)): ONE servable Leg S verdict cache
from several caches of the xc2 kit, in the kit's own format. Zero model calls, no database, no network.

WHY. The kit's loader (scripts/xc2/xc2_main.load_cache, the code behind ``xc2_kit.py main-stage --cache``, repeatable)
REFUSES two caches that disagree on a key. Wave 1 staged arms T and X each against the r2 cache, so each round rated
its own copy of every fact both arms emit (the keys new to both arms): their two caches may disagree, and a candidate
round could not be staged against both. This tool writes one cache that the loader accepts.

THE RULE. Inputs are kit cache directories (``<run root>/cache/<namespace>/``: namespace.json + labels.jsonl, as
``xc2.score score`` writes them from a round's finals, or the tracked r2 cache), all of ONE namespace (the whole
validity set; any other refuses). For every (reading, cache key):
  - every input that holds it carries the SAME final  -> ONE row, the FIRST input's (argument order) as it stands:
    its reads (and so how it was settled: the kit derives ``settled_by`` from the reads and the final, at serve time,
    ``xc2_main.served_finals``), its sub-answers, its ``servable`` flag. The kit's loader keeps the first too.
  - two inputs carry DIFFERENT finals                    -> served from NEITHER: left out, so a later round rates it
    again, and listed in the conflict-key file. Any final counts: two decided finals (S vs U; SAME vs DIFFERENT: the
    loader would refuse them) and a decided final against an undecided one (UNRESOLVED / CANNOT_TELL, which the
    loader never serves) alike; both kinds are counted apart.
The count of conflict keys over the keys two or more inputs rated is THE LABEL-NOISE FIGURE (3.2), printed with every
pair of inputs apart (wave 1: inputs r2, T, X; the T-X pair is the figure of record; r2 shares no key with T or X,
since a round never re-rates a key its stage cache served).

CHAINING (wave 2: B against the merged cache, A against merged + B's, C against merged + B's + A's). main-stage's
repeatable ``--cache`` ALREADY covers it, by the kit's own code: ``load_cache`` unions the directories and refuses only
when two SERVABLE finals differ, and a round's new cache rows are only units it RATED, i.e. keys no cache it was
staged against served (``partition_cached`` stages a unit only on a miss; ``score.write_cache`` skips served and
drift rows). So B's rows never meet a servable merged row, A's never meet a servable merged or B row, and the chained
loads cannot refuse. This tool also merges N inputs, so one directory can be made at any point; ``check`` runs the
kit's own main-stage cache door (``xc2_kit.stage_cache``) on one or more directories before a stage.

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -B -m xc3.cache_merge merge --cache D1 [--cache D2 ...] --out ROOT
        [--expect-namespace NS]
    PYTHONPATH=... python -B -m xc3.cache_merge check --kit-root KIT --cache D [--cache D ...] [--merge-json F]

merge writes, once (ROOT must not exist and must lie outside every checkout): ROOT/cache/<namespace>/labels.jsonl +
namespace.json (the kit's bytes: sorted by reading and key, ``json.dumps(sort_keys=True)``; the r2 cache alone comes
out byte-identical), ROOT/local-only/conflict-keys.json ({"schema": "xc3-conflict-keys/1", "keys": [{"reading",
"ckey"}]}: the list xc3.legs_w ``--conflict-keys`` reads; cache keys are label ids, LANE.09) and ROOT/merge.json
(counts, paths and sha256 only). check imports the KIT LANE's xc2_kit from ``--kit-root`` (the copy main-stage runs;
it must carry R-146-46's ``settled_by``) and prints what the loader serves, by reading and by how each served verdict
was settled; with ``--merge-json`` the served count and the labels sha256 must equal the merge's.

Exit codes: 0 done; 2 refused (nothing written; a check whose loader refused); 3 check DIFFERS from the merge record.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

SCHEMA = "xc3-cache-merge/1"
CONFLICT_SCHEMA = "xc3-conflict-keys/1"  # xc3.legs_w.CONFLICT_SCHEMA: the reader of the list
READINGS = ("A", "B")
OK, REFUSED, DIFFERS = 0, 2, 3
#: the stage's "round run root" for a check: no round is staged, so no cache can be this root's own
NO_ROUND_LO = Path("/dev/null/xc3-cache-merge-check/local-only")


class MergeRefused(RuntimeError):
    pass


def sha256_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def write_json(p: Path, obj: Any) -> None:
    """The kit's JSON file form (xc2.score.write_json): indent 1, sorted keys, ASCII, one final newline."""
    p.write_text(
        json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True) + "\n", encoding="ascii"
    )


# ================================================================================================== one input
@dataclass(frozen=True)
class CacheIn:
    dir: Path
    ns: dict[str, Any]
    rows: list[dict[str, Any]]
    labels_sha256: str


def _row_ok(r: Any) -> bool:
    return (
        isinstance(r, dict)
        and r.get("reading") in READINGS
        and isinstance(r.get("ckey"), str)
        and bool(r.get("ckey"))
        and isinstance(r.get("lang"), str)
        and isinstance(r.get("final"), str)
        and isinstance(r.get("reads"), list)
        and isinstance(r.get("servable"), bool)
    )


def read_cache(d: Path) -> CacheIn:
    """One kit cache directory, checked: namespace.json names a namespace and counts labels.jsonl's rows; every row has
    the kit's fields; no (reading, key) twice. Blank lines are skipped, as the kit's loader skips them."""
    # lazy: ``check`` imports km from the kit root, never this tree's first
    from km.common.jsonl import jsonl_lines

    d = Path(d).resolve()
    nsf, lab = d / "namespace.json", d / "labels.jsonl"
    if not nsf.is_file() or not lab.is_file():
        raise MergeRefused(f"{d}: not a kit cache directory (namespace.json and labels.jsonl)")
    ns = json.loads(nsf.read_text(encoding="utf-8"))
    if not isinstance(ns, dict) or not isinstance(ns.get("namespace"), str):
        raise MergeRefused(f"{d}: namespace.json names no namespace")
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for i, line in enumerate(jsonl_lines(lab.read_text(encoding="utf-8")), 1):
        if not line.strip():
            continue
        r = json.loads(line)
        if not _row_ok(r):
            raise MergeRefused(f"{d}: labels.jsonl line {i} is not a kit cache row")
        k = (r["reading"], r["ckey"])
        if k in seen:
            raise MergeRefused(f"{d}: labels.jsonl holds a {k[0]} key twice (line {i})")
        seen.add(k)
        rows.append(r)
    if ns.get("rows") != len(rows):
        raise MergeRefused(
            f"{d}: namespace.json counts {ns.get('rows')!r} rows, labels.jsonl holds {len(rows)}"
        )
    return CacheIn(d, ns, rows, sha256_file(lab))


# ================================================================================================== the merge
def _validity(ns: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in ns.items() if k != "rows"}


def merge(inputs: Sequence[CacheIn], expect_namespace: str | None = None) -> dict[str, Any]:
    """(served rows sorted as the kit writes them, conflict keys, counts). Refuses inputs of two validity sets, the same
    directory twice, or one key given two languages."""
    if not inputs:
        raise MergeRefused("no input cache")
    dirs = [c.dir for c in inputs]
    if len(set(dirs)) != len(dirs):
        raise MergeRefused("the same cache directory is given twice")
    base = _validity(inputs[0].ns)
    for i, c in enumerate(inputs[1:], 1):
        if _validity(c.ns) != base:
            raise MergeRefused(
                f"input {i} ({c.dir}) is namespace {c.ns.get('namespace')!r} / another validity set than input 0's "
                f"{base['namespace']!r}: a verdict never crosses a namespace (PREREG section 9)"
            )
    if expect_namespace is not None and base["namespace"] != expect_namespace:
        raise MergeRefused(
            f"the inputs are namespace {base['namespace']!r}, not the expected {expect_namespace!r}"
        )
    by_key: dict[tuple[str, str], list[tuple[int, dict[str, Any]]]] = {}
    for i, c in enumerate(inputs):
        for r in c.rows:
            by_key.setdefault((r["reading"], r["ckey"]), []).append((i, r))
    out: list[dict[str, Any]] = []
    conflicts: list[tuple[str, str]] = []
    taken: Counter[int] = Counter()
    shared: Counter[str] = Counter()  # per reading|language: keys two or more inputs rated
    differ: Counter[str] = Counter()  # ... of them, the conflict keys
    kinds: Counter[str] = Counter()
    pair: dict[tuple[int, int], list[int]] = {
        (i, j): [0, 0] for i in range(len(inputs)) for j in range(i + 1, len(inputs))
    }
    for k in sorted(by_key):
        entries = by_key[k]
        langs = {r["lang"] for _i, r in entries}
        if len(langs) > 1:
            raise MergeRefused(
                f"a {k[0]} key ({k[1][:12]}...) carries two languages across the inputs"
            )
        cell = f"{k[0]}|{entries[0][1]['lang']}"
        for a in range(len(entries)):
            for b in range(a + 1, len(entries)):
                (ia, ra), (ib, rb) = entries[a], entries[b]
                pair[(ia, ib)][0] += 1
                pair[(ia, ib)][1] += ra["final"] != rb["final"]
        if len(entries) > 1:
            shared[cell] += 1
        if len({r["final"] for _i, r in entries}) > 1:
            conflicts.append(k)
            differ[cell] += 1
            kinds["decided" if all(r["servable"] for _i, r in entries) else "undecided"] += 1
            continue
        i0, r0 = entries[0]
        out.append(r0)
        taken[i0] += 1
    return {
        "namespace": base,
        "rows": out,
        "conflicts": conflicts,
        "counts": {
            "inputs": [
                {
                    "index": i,
                    "dir": str(c.dir),
                    "labels_sha256": c.labels_sha256,
                    "rows": len(c.rows),
                    "servable_rows": sum(1 for r in c.rows if r["servable"]),
                }
                for i, c in enumerate(inputs)
            ],
            "rows_out": len(out),
            "servable_out": sum(1 for r in out if r["servable"]),
            "taken_from_input": {str(i): taken[i] for i in range(len(inputs))},
            "noise": {
                "keys_rated_by_two_or_more_inputs": sum(shared.values()),
                "conflict_keys": len(conflicts),
                "conflict_both_decided": kinds["decided"],
                "conflict_with_an_undecided_final": kinds["undecided"],
                "by_reading_language": {c: [differ[c], shared[c]] for c in sorted(shared)},
            },
            "pairs": [
                {"inputs": [i, j], "rated_by_both": v[0], "different_finals": v[1]}
                for (i, j), v in sorted(pair.items())
            ],
        },
    }


def _inside_checkout(p: Path) -> Path | None:
    for q in (p, *p.parents):
        if (q / ".git").exists():
            return q
    return None


def write_merge(res: Mapping[str, Any], out: Path) -> dict[str, Any]:
    """ROOT/cache/<ns>/{labels.jsonl, namespace.json}, ROOT/local-only/conflict-keys.json, ROOT/merge.json."""
    ns = res["namespace"]
    cdir = out / "cache" / ns["namespace"]
    lo = out / "local-only"
    cdir.mkdir(parents=True)
    lo.mkdir(mode=0o700)
    lab = cdir / "labels.jsonl"
    lab.write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in res["rows"]), encoding="ascii"
    )
    write_json(cdir / "namespace.json", ns | {"rows": len(res["rows"])})
    ck = lo / "conflict-keys.json"
    write_json(
        ck,
        {
            "schema": CONFLICT_SCHEMA,
            "keys": [{"reading": r, "ckey": k} for r, k in res["conflicts"]],
        },
    )
    rec = {
        "schema": SCHEMA,
        "utc": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool_sha256": sha256_file(Path(__file__)),
        "namespace": ns["namespace"],
        "inputs": res["counts"]["inputs"],
        "output": {
            "dir": str(cdir),
            "labels_sha256": sha256_file(lab),
            "namespace_sha256": sha256_file(cdir / "namespace.json"),
            "rows": res["counts"]["rows_out"],
            "servable_rows": res["counts"]["servable_out"],
            "taken_from_input": res["counts"]["taken_from_input"],
        },
        "conflict_keys": {
            "file": str(ck),
            "sha256": sha256_file(ck),
            "count": len(res["conflicts"]),
        },
        "noise": res["counts"]["noise"],
        "pairs": res["counts"]["pairs"],
    }
    write_json(out / "merge.json", rec)
    return rec


def cmd_merge(a: argparse.Namespace) -> int:
    out = Path(a.out).resolve()
    try:
        if out.exists():
            raise MergeRefused(f"{out} exists (the merge writes once: a new --out)")
        top = _inside_checkout(out)
        if top is not None:
            raise MergeRefused(f"{out} lies inside the checkout {top} (LANE.09: outputs outside)")
        res = merge([read_cache(Path(d)) for d in a.cache], a.expect_namespace)
    except (MergeRefused, OSError, ValueError) as e:
        print(f"REFUSED: {e}", flush=True)
        return REFUSED
    rec = write_merge(res, out)
    nz, o = rec["noise"], rec["output"]
    print(
        f"XC3-MERGE-OK namespace={rec['namespace']} inputs={len(rec['inputs'])} "
        f"rows_in={[c['rows'] for c in rec['inputs']]} rows_out={o['rows']} servable_out={o['servable_rows']} "
        f"taken_from_input={[o['taken_from_input'][str(i)] for i in range(len(rec['inputs']))]} "
        f"labels_sha256={o['labels_sha256']} cache={o['dir']}",
        flush=True,
    )
    print(
        f"XC3-MERGE-NOISE conflict_keys={nz['conflict_keys']} of {nz['keys_rated_by_two_or_more_inputs']} keys rated "
        f"by two or more inputs (both finals decided {nz['conflict_both_decided']}, against an undecided final "
        f"{nz['conflict_with_an_undecided_final']}); by reading|language [conflict, rated by two or more] "
        f"{nz['by_reading_language']}",
        flush=True,
    )
    for p in rec["pairs"]:
        print(
            f"XC3-MERGE-PAIR inputs={p['inputs'][0]},{p['inputs'][1]} rated_by_both={p['rated_by_both']} "
            f"different_finals={p['different_finals']}",
            flush=True,
        )
    print(
        f"XC3-MERGE-CONFLICT-KEYS count={rec['conflict_keys']['count']} file={rec['conflict_keys']['file']} "
        f"sha256={rec['conflict_keys']['sha256']} record={out / 'merge.json'}",
        flush=True,
    )
    return OK


# ================================================================================================== the check
def _under(f: Any, root: Path) -> bool:
    return root in Path(str(f)).resolve().parents


def load_kit(kit_root: Path) -> tuple[ModuleType, ModuleType]:
    """The label-kit lane's xc2_kit and xc2_main, imported from ``kit_root`` (refuses a kit module already imported from
    elsewhere, and a kit without R-146-46's ``settled_by``)."""
    root = Path(kit_root).resolve()
    xdir = root / "scripts" / "xc2"
    if not (xdir / "xc2_kit.py").is_file():
        raise MergeRefused(f"--kit-root {root}: no scripts/xc2/xc2_kit.py")
    for name in ("xc2_kit", "xc2_main", "xc2_lib", "xc2"):
        mod = sys.modules.get(name)
        if mod is not None and not _under(getattr(mod, "__file__", ""), root):
            raise MergeRefused(f"{name} is already imported from outside the kit root")
    for p in (root / "src", root / "eval" / "tools", xdir):
        if str(p) not in sys.path:
            sys.path.insert(0, str(p))
    kit = importlib.import_module("xc2_kit")
    main = kit.M
    for mod in (kit, main, kit.L, kit.S):
        if not _under(mod.__file__, root):
            raise MergeRefused(f"{mod.__name__} did not load from the kit root")
    if not callable(getattr(main, "settled_by", None)):
        raise MergeRefused(
            f"the kit at {root} has no xc2_main.settled_by (owner R-146-46): not the label kit of record"
        )
    return kit, main


def cmd_check(a: argparse.Namespace) -> int:
    try:
        kit, main = load_kit(Path(a.kit_root))
    except (MergeRefused, OSError, ImportError) as e:
        print(f"REFUSED: {e}", flush=True)
        return REFUSED
    dirs = [Path(d).resolve() for d in a.cache]
    try:  # main-stage's own cache door: the namespace from the kit's rubrics, manifest and rendering; load_cache
        stamp = {
            "dataset_manifest_sha256": main.MANIFEST_SHA256,
            "rendering_sha256": main.rendering_sha(),
        }
        served, block = kit.stage_cache(dirs, stamp, NO_ROUND_LO)
    except (kit.Refused, main.StageRefused, OSError, ValueError, KeyError) as e:
        print(f"REFUSED: the kit's main-stage cache door: {e}", flush=True)
        return REFUSED
    by_reading = Counter(r for r, _k in served)
    settled: Counter[str] = Counter()
    for (r, _k), row in served.items():
        reads = [*list(row.get("reads") or []), None, None, None]
        settled[f"{r}|{main.settled_by(reads[0], reads[1], reads[2], row['final'])}"] += 1
    word = "not read (no --merge-json)"
    rc = OK
    if a.merge_json is not None:
        rec = json.loads(Path(a.merge_json).read_text(encoding="utf-8"))
        o = rec["output"]
        same = (
            len(dirs) == 1
            and Path(o["dir"]).resolve() == dirs[0]
            and sha256_file(dirs[0] / "labels.jsonl") == o["labels_sha256"]
            and len(served) == o["servable_rows"]
        )
        word = "EQUAL" if same else "DIFFERS"
        rc = OK if same else DIFFERS
    print(
        f"XC3-MERGE-CHECK{'-OK' if rc == OK else ' DIFFERS'} caches={len(dirs)} namespace={block['namespace']} "
        f"served={len(served)} (A {by_reading['A']}, B {by_reading['B']}) settled_by={dict(sorted(settled.items()))} "
        f"merge_record={word} kit_main_sha256={sha256_file(Path(main.__file__))}",
        flush=True,
    )
    return rc


# ================================================================================================== the CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xc3.cache_merge", description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("merge", help="one servable cache from several (conflicting keys left out)")
    m.add_argument(
        "--cache", type=Path, action="append", required=True, help="a kit cache dir (repeatable)"
    )
    m.add_argument("--out", type=Path, required=True, help="a NEW root outside every checkout")
    m.add_argument("--expect-namespace", default=None)
    m.set_defaults(fn=cmd_merge)
    c = sub.add_parser("check", help="the kit's main-stage cache door on one or more cache dirs")
    c.add_argument("--kit-root", type=Path, required=True)
    c.add_argument("--cache", type=Path, action="append", required=True)
    c.add_argument("--merge-json", type=Path, default=None)
    c.set_defaults(fn=cmd_check)
    a = ap.parse_args(argv)
    return int(a.fn(a))


if __name__ == "__main__":
    sys.exit(main())
