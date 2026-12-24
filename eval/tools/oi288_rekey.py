#!/usr/bin/env python3
"""OI-288 option B row 3 (W8-5 lane G) — the SURGICAL re-key after the 17 affected scan-sim documents
were regenerated (plan `docs/plans/wave-8/w8-5/lane-g-plan.md` Row 3).

Input is the regeneration record written by `scripts/w8-5/oi288/verify_regen.py` (old sha, new sha,
the new render's own `DegradeRecord` fields, per document; zero violations required). Outputs:

* `eval/packs/oi288/resha-map.json` — a FLAT `{old_sha256: new_sha256}`, exactly 17 entries, nothing
  else (both consumers — lane P's subset rule `--oi288-regenerated` and `surge.reanchor --resha-map` —
  read it as a flat dict; r1 M3). The per-document record goes to `resha-map.meta.json`.
* the T2 differential registry, written as the SIBLING `eval/real/gold/ocr-differential-oi288/`
  (the original stays byte-frozen for the closed W8-4 bake-off that pins it): scan sha old->new on
  the affected pairs, each `pair_id` recomputed with the builder's own
  `build_pairs.pair_id`, the same ids replaced in the dispositions, `content_hash` recomputed with the
  builder's `suite_manifest`, version suffixed `+oi288`. Its own regenerator crashes at HEAD, so the
  edit is surgical, with an INVERSE check: remapping new->old reproduces the committed documents.
* the T1 synthetic registry (`eval/synthetic-run/gold/ocr-t1/`) the same way with `build_registry`'s
  own functions, and its builder input `eval/synthetic-run/manifest-fragments/D5.json` (sha only).
* STAGED (never written live — the promoted manifest is `[intake].manifest_path`, and the controller
  applies it at the W8-5 promotion): `manifest.rekeyed.json` (paths KEPT: the OI-341 retrieval pack
  joins its judgments by manifest path), and the two render bridges re-keyed.

Nothing the classification FREEZES is touched — the certified adjudication canaries/gold (owner
ruling R-104-3), the surge pack (it takes the map), the RU silver pack (re-labelled into a sibling
at row 4, R-104-4), build records, code literals, history.

Dry run by default; `--apply` writes. Every refusal is an exception naming the cause.

    python eval/tools/oi288_rekey.py --record <regen-record.json> --out-dir <run root> \
        --render-commit <sha> [--apply]
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import importlib.util
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
ORIENT = REPO / "eval/reports/session-72/e6/lanes/orientation.jsonl"
LIVE_MANIFEST = REPO / "eval/real/corpus/manifest.json"
T2 = REPO / "eval/real/gold/ocr-differential"
#: The re-keyed T2 is a SIBLING registry, never an in-place rewrite: the original is pinned by sha
#: and joined by pair_id by the CLOSED W8-4 bake-off instruments (`oi11-pin-bakeoff`,
#: `scripts/oi11/*`, `eval/tools/ocr_bakeoff/*` and their tests — six reds in the lane-G full gate
#: when it was rewritten in place). The E-final §G OCR-differential leg reads the sibling with
#: `score_ocr_differential.py --suite-dir eval/real/gold/ocr-differential-oi288`.
T2_OUT = REPO / "eval/real/gold/ocr-differential-oi288"
T1 = REPO / "eval/synthetic-run/gold/ocr-t1"
D5 = REPO / "eval/synthetic-run/manifest-fragments/D5.json"
PACK = REPO / "eval/packs/oi288"
BRIDGES = {
    "corpus-prep": Path("/home/user/source/corpus-prep/scan-manifest.json"),
    "synthetic-run": Path("/home/user/source/agentkm/eval/synthetic-run/render/scan-manifest.json"),
}
HEX64 = re.compile(r"^[0-9a-f]{64}$")
RESHA_MAP_REL = "eval/packs/oi288/resha-map.json"
VERSION_SUFFIX = "+oi288"

#: The promotion rider's pre-registered post-states (plan §5), asserted on the staged manifest.
EXPECT_TIER_APPLIED = {"A": 4, "C": 11, "D": 4, "ZH": 7}
EXPECT_PROVENANCE = 2
EXPECT_DOCS = 17
#: The affected pairs in each registry (plan probe 14 / the T1 sp-s* set). A second run on an
#: already re-keyed tree finds 0 and REFUSES instead of re-suffixing the version.
EXPECT_T2_PAIRS = 13
EXPECT_T1_PAIRS = 4


T2_README = """# ocr-differential-oi288 — the OI-288 re-keyed sibling of `../ocr-differential/`

Written by `eval/tools/oi288_rekey.py` (W8-5 lane G; owner ruling B-DEFERRED-TO-W8-5, addendum R40 (i)).
The 17 misoriented scan-sim renders were REGENERATED with the fixed renderer, so their sha256 moved
(`eval/packs/oi288/resha-map.json`, the one authority for "the OI-288 documents"). This directory is
`../ocr-differential/` with {pairs} pairs' scan sha replaced old->new, each `pair_id` recomputed with
`../ocr-differential/build_pairs.py`'s own `pair_id`, the same ids replaced in `dispositions.json`, the
version suffixed `+oi288`, and `content_hash` {old:.12}… -> {new:.12}… recomputed with that builder's own
rule. An inverse remap reproduces the original's bytes exactly.

**Why a sibling and not an in-place rewrite:** the original is pinned by sha and joined by `pair_id` by
the CLOSED W8-4 OCR bake-off (`oi11-pin-bakeoff`); rewriting it reddens those closed instruments. The
original stays byte-frozen as their record; this sibling is what reads the post-reset corpus:

    python eval/tools/score_ocr_differential.py --suite-dir eval/real/gold/ocr-differential-oi288 ...

Reference text is referenced by path into `corpus-prep/scan-transcripts/` exactly as in the original;
the regenerated renders' transcripts are byte-identical to the originals (lane G R2b).
"""


T1_NOTE = """
## 2026-09-23 — OI-288 option B re-key, IN PLACE (W8-5 lane G; `eval/tools/oi288_rekey.py`)

The 4 `sp-s*` synthetic scans were REGENERATED with the fixed renderer, so their sha256 moved
(`eval/packs/oi288/resha-map.json`). {pairs} pairs had their scan sha replaced old->new and their
`pair_id` recomputed with this directory's own `pair_id`; the version gained `+oi288`; `content_hash`
{old:.12}… -> {new:.12}… by this directory's own rule; an inverse remap reproduces the previous bytes.
In place (not a sibling, unlike `eval/real/gold/ocr-differential-oi288/`): no pin or closed
instrument reads this registry by sha (no red in the lane-G full gate is attributable to it). The transcripts are
byte-identical to the pre-regeneration ones.
"""


class RekeyError(RuntimeError):
    """A refusal."""


# --------------------------------------------------------------------------- pure helpers


def assert_flat(mapping: object, expected_keys: set[str]) -> list[str]:
    """The pinned map shape: a flat object, 64-hex -> 64-hex, keys == the affected OLD shas."""
    if not isinstance(mapping, dict):
        return [f"not an object: {type(mapping).__name__}"]
    bad = []
    for k, v in mapping.items():
        if not (isinstance(k, str) and HEX64.match(k)):
            bad.append(f"key {k!r} is not a 64-hex sha")
        if not (isinstance(v, str) and HEX64.match(v)):
            bad.append(f"value for {str(k)[:12]} is {type(v).__name__}, not a 64-hex sha")
    if set(mapping) != expected_keys:
        bad.append(f"keys are not exactly the {len(expected_keys)} affected OLD shas")
    return bad


def remap(obj: Any, mapping: dict[str, str]) -> tuple[Any, int]:
    """Replace every string VALUE and dict KEY exactly equal to a mapping key. Substrings never move."""
    count = 0

    def walk(o: Any) -> Any:
        nonlocal count
        if isinstance(o, str):
            if o in mapping:
                count += 1
                return mapping[o]
            return o
        if isinstance(o, list):
            return [walk(x) for x in o]
        if isinstance(o, dict):
            out = {}
            for k, v in o.items():
                if k in mapping:
                    count += 1
                    k = mapping[k]
                out[k] = walk(v)
            return out
        return o

    return walk(obj), count


def detect_format(raw: str, data: Any) -> dict:
    """The serialisation a file round-trips through; refuse if none of the known ones does."""
    for indent in (1, 2, 4):
        for ea in (False, True):
            if json.dumps(data, indent=indent, ensure_ascii=ea) + "\n" == raw:
                return {"indent": indent, "ensure_ascii": ea}
    raise RekeyError("file does not round-trip through any known json.dumps serialisation")


def dumps(data: Any, fmt: dict) -> str:
    return json.dumps(data, indent=fmt["indent"], ensure_ascii=fmt["ensure_ascii"]) + "\n"


def pair_map(
    pairs_doc: dict, resha: dict[str, str], pair_id: Callable[[str, str], str]
) -> dict[str, str]:
    """old pair_id -> new pair_id for every pair whose scan half is re-keyed (second-order key)."""
    out = {}
    for p in pairs_doc["pairs"]:
        scan = p["scan"]["sha256"]
        if scan not in resha:
            continue
        digital = p["digital"]["sha256"]
        if pair_id(digital, scan) != p["pair_id"]:
            raise RekeyError(f"committed pair_id {p['pair_id'][:12]} does not recompute")
        out[p["pair_id"]] = pair_id(digital, resha[scan])
    return out


def rekey_manifest(
    manifest: dict,
    resha: dict[str, str],
    entries: dict[str, dict],
    pairs: dict[str, str],
    *,
    render_commit: str,
) -> tuple[dict, dict]:
    """The staged manifest: sha old->new; the NEW render's tier_applied/degrade_fallback_pages;
    the RECOVERED-record provenance block dropped; `oi288_regenerated`; `differential_pair` moved on
    both halves. Every other row is returned unchanged (the same dict content)."""
    shas = [r["sha256"] for r in manifest["files"]]
    missing = sorted(set(resha) - set(shas))
    if missing:
        raise RekeyError(
            f"{len(missing)} OLD shas are not manifest rows: {[m[:12] for m in missing]}"
        )
    clash = sorted(set(resha.values()) & set(shas))
    if clash:
        raise RekeyError(
            f"{len(clash)} NEW shas are already manifest rows: {[c[:12] for c in clash]}"
        )
    out_rows = []
    touched = collections.Counter()
    for r in manifest["files"]:
        old = r["sha256"]
        if old in resha:
            r = json.loads(json.dumps(r))
            sp = r.get("scan_params")
            if not isinstance(sp, dict):
                raise RekeyError(f"{old[:12]}: an affected row without scan_params")
            e = entries[old]
            r["sha256"] = resha[old]
            sp["tier_applied"] = e["tier_applied"]
            sp["degrade_fallback_pages"] = e["degrade_fallback_pages"]
            sp.pop("degrade_fallback_provenance", None)
            # lineage lives in the resha map (keyed by the NEW sha's old key), never as the OLD sha
            # string inside the row: R3c asserts ZERO old shas anywhere in the staged manifest
            sp["oi288_regenerated"] = {"resha_map": RESHA_MAP_REL, "render_commit": render_commit}
            touched["rekeyed"] += 1
        if r.get("differential_pair") in pairs:
            if old not in resha:
                r = json.loads(json.dumps(r))
            r["differential_pair"] = pairs[r["differential_pair"]]
            touched["differential_pair"] += 1
        out_rows.append(r)
    return {**manifest, "files": out_rows}, dict(touched)


def post_state(manifest: dict, resha: dict[str, str]) -> dict:
    rows = manifest["files"]
    sp = [(r, r["scan_params"]) for r in rows if isinstance(r.get("scan_params"), dict)]
    shas = collections.Counter(r["sha256"] for r in rows)
    return {
        "files": len(rows),
        "duplicate_shas": sum(1 for n in shas.values() if n > 1),
        "tier_applied_by_bucket": dict(
            sorted(
                collections.Counter(r.get("bucket") for r, s in sp if "tier_applied" in s).items()
            )
        ),
        "degrade_fallback_provenance": sum(1 for _, s in sp if "degrade_fallback_provenance" in s),
        "old_shas_present": sum(1 for s in resha if s in shas),
        "old_shas_anywhere_in_text": sum(1 for s in resha if s in json.dumps(manifest)),
        "new_shas_present": sum(1 for s in resha.values() if s in shas),
        "oi288_regenerated": sum(1 for _, s in sp if "oi288_regenerated" in s),
    }


# --------------------------------------------------------------------------- registries


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RekeyError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _rekey_doc(
    raw: str, mapping: dict[str, str], dumps_fn: Callable[[Any], str]
) -> tuple[Any, int]:
    """Remap a registry document, with a round-trip and an INVERSE check."""
    doc = json.loads(raw)
    if dumps_fn(doc) != raw:
        raise RekeyError("registry file does not round-trip through its builder's serialiser")
    new, n = remap(doc, mapping)
    back, _ = remap(new, {v: k for k, v in mapping.items()})
    if dumps_fn(back) != raw:
        raise RekeyError("inverse remap does not reproduce the committed bytes")
    return new, n


def rekey_t2(resha: dict[str, str]) -> tuple[dict[str, str], dict[str, str], dict]:
    bp = _load_module("build_pairs", T2 / "build_pairs.py")
    raw_p = (T2 / "pairs.json").read_text(encoding="utf-8")
    raw_d = (T2 / "dispositions.json").read_text(encoding="utf-8")
    raw_m = (T2 / "manifest.json").read_text(encoding="utf-8")
    pmap = pair_map(json.loads(raw_p), resha, bp.pair_id)
    mapping = {**resha, **pmap}
    pairs, n_p = _rekey_doc(raw_p, mapping, bp.dumps)
    disp, n_d = _rekey_doc(raw_d, mapping, bp.dumps)
    man = json.loads(raw_m)
    before = bp.suite_manifest(json.loads(raw_p), json.loads(raw_d), created=man["created"])
    if before["content_hash"] != man["content_hash"]:
        raise RekeyError("T2 committed content_hash does not recompute from the committed files")
    pairs["version"] = pairs["version"] + VERSION_SUFFIX
    new_hash = bp.suite_manifest(pairs, disp, created=man["created"])["content_hash"]
    fmt = detect_format(raw_m, man)
    man_new = {**man, "version": man["version"] + VERSION_SUFFIX, "content_hash": new_hash}
    files = {
        "pairs.json": bp.dumps(pairs),
        "dispositions.json": bp.dumps(disp),
        "manifest.json": dumps(man_new, fmt),
    }
    report = {
        "affected_pairs": len(pmap),
        "strings_replaced": {"pairs.json": n_p, "dispositions.json": n_d},
        "content_hash": {"old": man["content_hash"], "new": new_hash},
    }
    return files, pmap, report


def rekey_t1(resha: dict[str, str]) -> tuple[dict[str, str], dict[str, str], dict]:
    br = _load_module("build_registry", T1 / "build_registry.py")
    raw_p = (T1 / "pairs.json").read_bytes()
    raw_d = (T1 / "dispositions.json").read_bytes()
    raw_m = (T1 / "manifest.json").read_text(encoding="utf-8")
    man = json.loads(raw_m)
    if br.content_hash(raw_p, raw_d) != man["content_hash"]:
        raise RekeyError("T1 committed content_hash does not recompute from the committed files")
    pmap = pair_map(json.loads(raw_p), resha, br.pair_id)
    mapping = {**resha, **pmap}

    def ser(doc: Any) -> str:
        return br.serialize(doc).decode("utf-8")

    pairs, n_p = _rekey_doc(raw_p.decode("utf-8"), mapping, ser)
    disp, n_d = _rekey_doc(raw_d.decode("utf-8"), mapping, ser)
    pairs["version"] = pairs["version"] + VERSION_SUFFIX
    pb, db = br.serialize(pairs), br.serialize(disp)
    new_hash = br.content_hash(pb, db)
    fmt = detect_format(raw_m, man)
    man_new = {**man, "version": man["version"] + VERSION_SUFFIX, "content_hash": new_hash}
    files = {
        "pairs.json": pb.decode("utf-8"),
        "dispositions.json": db.decode("utf-8"),
        "manifest.json": dumps(man_new, fmt),
    }
    report = {
        "affected_pairs": len(pmap),
        "strings_replaced": {"pairs.json": n_p, "dispositions.json": n_d},
        "content_hash": {"old": man["content_hash"], "new": new_hash},
    }
    return files, pmap, report


def rekey_d5(resha: dict[str, str]) -> tuple[str, int]:
    raw = D5.read_text(encoding="utf-8")
    data = json.loads(raw)
    fmt = detect_format(raw, data)
    new, n = remap(data, resha)
    back, _ = remap(new, {v: k for k, v in resha.items()})
    if dumps(back, fmt) != raw:
        raise RekeyError("D5 inverse remap does not reproduce the committed bytes")
    return dumps(new, fmt), n


def rekey_bridge(path: Path, resha: dict[str, str], entries: dict[str, dict]) -> tuple[str, int]:
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    fmt = detect_format(raw, data)
    n = 0
    for e in data["documents"]:
        old = e.get("output_sha256")
        if old in resha:
            new = entries[old]
            e["output_sha256"] = resha[old]
            e["tier_applied"] = new["tier_applied"]
            e["degrade_fallback_pages"] = new["degrade_fallback_pages"]
            e["degrade_retries_total"] = new["degrade_retries_total"]
            e.pop("degrade_fallback_provenance", None)
            e["oi288_regenerated"] = {"resha_map": RESHA_MAP_REL}
            n += 1
    return dumps(data, fmt), n


# --------------------------------------------------------------------------- CLI


def sha256_text(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--record", type=Path, required=True, help="verify_regen.py's record")
    ap.add_argument("--out-dir", type=Path, required=True, help="where the STAGED files go")
    ap.add_argument("--render-commit", required=True)
    ap.add_argument("--manifest", type=Path, default=LIVE_MANIFEST, help="read-only input")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)

    orient = [json.loads(x) for x in ORIENT.read_text().splitlines() if x.strip()]
    affected = {r["sha256"] for r in orient if r["orientation"] != "upright"}
    rec = json.loads(args.record.read_text(encoding="utf-8"))
    if rec["violating_documents"] != 0 or len(rec["documents"]) != EXPECT_DOCS:
        raise RekeyError(
            f"the regeneration record is not clean: {rec['violating_documents']} violating, "
            f"{len(rec['documents'])} documents"
        )
    docs = {d["old_sha256"]: d for d in rec["documents"]}
    resha = {old: d["new_sha256"] for old, d in sorted(docs.items())}
    shape = assert_flat(resha, affected)
    if shape:
        raise RekeyError(f"resha-map shape: {shape}")
    entries = {
        old: {
            "tier_applied": d["tier_applied"],
            "degrade_fallback_pages": d["degrade_fallback_pages"],
            "degrade_retries_total": d["degrade_retries_total"],
        }
        for old, d in docs.items()
    }

    t2_files, t2_pairs, t2_rep = rekey_t2(resha)
    t1_files, t1_pairs, t1_rep = rekey_t1(resha)
    if len(t2_pairs) != EXPECT_T2_PAIRS or len(t1_pairs) != EXPECT_T1_PAIRS:
        raise RekeyError(
            f"affected pairs T2 {len(t2_pairs)} (expect {EXPECT_T2_PAIRS}), T1 {len(t1_pairs)} "
            f"(expect {EXPECT_T1_PAIRS}) — already re-keyed, or the registries moved"
        )
    d5_text, d5_n = rekey_d5(resha)

    raw_m = args.manifest.read_text(encoding="utf-8")
    man = json.loads(raw_m)
    fmt = detect_format(raw_m, man)
    staged, touched = rekey_manifest(
        man, resha, entries, {**t2_pairs, **t1_pairs}, render_commit=args.render_commit
    )
    ps = post_state(staged, resha)
    expect = {
        "files": len(man["files"]),
        "duplicate_shas": 0,
        "tier_applied_by_bucket": EXPECT_TIER_APPLIED,
        "degrade_fallback_provenance": EXPECT_PROVENANCE,
        "old_shas_present": 0,
        "old_shas_anywhere_in_text": 0,
        "new_shas_present": EXPECT_DOCS,
        "oi288_regenerated": EXPECT_DOCS,
    }
    wrong = {k: (ps[k], v) for k, v in expect.items() if ps[k] != v}
    # untouched rows byte-identical (as serialised rows) to the input
    old_rows = {json.dumps(r, sort_keys=True) for r in man["files"]}
    unchanged = sum(1 for r in staged["files"] if json.dumps(r, sort_keys=True) in old_rows)
    staged_text = dumps(staged, fmt)
    bridges = {name: rekey_bridge(p, resha, entries) for name, p in BRIDGES.items() if p.exists()}

    meta = {
        "render_commit": args.render_commit,
        "record": str(args.record),
        "documents": {
            old: {
                "new_sha256": d["new_sha256"],
                "output_filename": d["output_filename"],
                "staged_pdf": d["staged_pdf"],
                "degrade_fallback_pages": d["degrade_fallback_pages"],
                "recorded_fallback_pages": d["recorded_fallback_pages"],
                "orientation_before": {
                    str(r["page"]): r["orientation"] for r in orient if r["sha256"] == old
                },
            }
            for old, d in sorted(docs.items())
        },
    }
    map_text = json.dumps(resha, indent=1) + "\n"
    meta["resha_map_sha256"] = sha256_text(map_text)
    report = {
        "resha_map_entries": len(resha),
        "t2": t2_rep,
        "t1": t1_rep,
        "d5_strings_replaced": d5_n,
        "manifest_touched": touched,
        "manifest_rows_unchanged": unchanged,
        "manifest_post_state": ps,
        "manifest_post_state_mismatches": wrong,
        "staged_manifest_sha256": sha256_text(staged_text),
        "input_manifest_sha256": sha256_text(raw_m),
        "bridges_entries_rekeyed": {k: v[1] for k, v in bridges.items()},
        # r1 code-review M1: the install's swap phase refuses unless each live bridge still hashes
        # to the input it was staged from (a writer in between is refused, never reverted)
        "input_bridge_sha256": {
            k: hashlib.sha256(BRIDGES[k].read_bytes()).hexdigest() for k in bridges
        },
        "staged_bridge_sha256": {k: sha256_text(v[0]) for k, v in bridges.items()},
        "resha_map_sha256": meta["resha_map_sha256"],
    }
    print(json.dumps(report, indent=1))
    if wrong:
        raise RekeyError(f"staged manifest post-state differs from the pre-registered: {wrong}")
    if not args.apply:
        print("DRY RUN — nothing written. Re-run with --apply.")
        return 0
    PACK.mkdir(parents=True, exist_ok=True)
    (PACK / "resha-map.json").write_text(map_text, encoding="utf-8")
    (PACK / "resha-map.meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    T2_OUT.mkdir(parents=True, exist_ok=True)
    for name, text in t2_files.items():
        (T2_OUT / name).write_text(text, encoding="utf-8")
    (T2_OUT / "README.md").write_text(
        T2_README.format(**t2_rep["content_hash"], pairs=t2_rep["affected_pairs"]), encoding="utf-8"
    )
    for name, text in t1_files.items():
        (T1 / name).write_text(text, encoding="utf-8")
    readme = T1 / "README.md"
    note = T1_NOTE.format(**t1_rep["content_hash"], pairs=t1_rep["affected_pairs"])
    if note.splitlines()[1] not in readme.read_text(encoding="utf-8"):
        readme.write_text(
            readme.read_text(encoding="utf-8").rstrip("\n") + "\n" + note, encoding="utf-8"
        )
    D5.write_text(d5_text, encoding="utf-8")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "manifest.rekeyed.json").write_text(staged_text, encoding="utf-8")
    for name, (text, _) in bridges.items():
        (args.out_dir / f"bridge-{name}.rekeyed.json").write_text(text, encoding="utf-8")
    (args.out_dir / "rekey-report.json").write_text(
        json.dumps(report, indent=1) + "\n", encoding="utf-8"
    )
    print(f"APPLIED — repo files rewritten; staged files in {args.out_dir}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RekeyError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        sys.exit(2)
