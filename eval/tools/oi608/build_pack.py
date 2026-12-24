"""OI-608 (d): build the FROZEN held-out figure list eval/packs/oi608/heldout-figures-v1.json (plan OI608WIRE section 3b).

IDS ONLY — crop paths, image sha256, document ids / shas, strata, the E-final ledger's finish_reason and completion tokens.
No corpus text, no figure image, no label is read or written. Inputs are the FROZEN session-122 local-only files (the
E-final figure ledger rows, the figure inventory, the doc map, the figure-cut item list and the prototype's evaluated
item list — ids, classes and counts only) plus the crop files under the derived root (hashed, never copied).

    PYTHONPATH=$PWD/src python eval/tools/oi608/build_pack.py \
        --s122 /home/user/source/agentkm/eval/reports/session-122 [--derived-root /srv/km/derived] [--out <json>] [--check]

Strata (plan 3a / 3b; the population rules, never a draw after reading anything):
  TUNING docs  = the documents of the 44 evaluable cut items (the set drift_pred_min was revised on).
  STRICT docs  = figure-bearing documents outside TUNING U the 84 good-figure TUNE-half documents U the 13 K1 documents.
  H1 = every E-final cut figure (items.jsonl set "cut") on a non-TUNING document + every E-final STOP answer of 1,536-2,047
       completion tokens on a non-TUNING figure-bearing document (plan probe p01 "[strata] H1 near-cap stop").
  H2 = every E-final STOP answer of 1,024-2,047 completion tokens on a STRICT document.
  A ledger row is mapped to its crop by the session-122 rule (figure-cut-eval/ASSEMBLY.txt section 1: request-body
  overhead exactly 970 or 976 over the crop's base64 length); a row that does not map to EXACTLY one crop REFUSES the build.
  K1 = random.Random(6081).sample(sorted H2 crop paths, 10) — the K1 rater-validity controls (their E-final STORED answer is
       read by build_blind.py at blind-build time, never here); the stored answer must be parsed (refused otherwise).
``--check`` rebuilds and compares with the committed pack byte for byte (exit 1 on a difference). Prints counts only.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
PACK = REPO / "eval" / "packs" / "oi608" / "heldout-figures-v1.json"
PACK_ID = "oi608-heldout-figures-v1"
OVERHEAD = (970, 976)  # ASSEMBLY.txt section 1: the two prompt-variant constants
K1_SEED, K1_N = 6081, 10
H1_NEAR_CAP = (1536, 2048)  # completion tokens [lo, hi)
H2_BAND = (1024, 2048)
#: The L-RW rehearsal's figure documents (eval/tools/oi433_arms.py RW_FIGURE_DOCS): all four are TUNING documents (plan
#: 3a, probe p06), so no other lane reads an H1/H2 body before the labels; the build REFUSES if one is ever listed.
LRW_DOC_PREFIXES = ("fdf647c4", "21f9eb55", "be45b2a4", "16104318")
TUNE_HALF_SETS = ("good:figure_stop:tune", "good:figure_stop_prefix:tune")
INPUTS = (
    "figure-cut-eval/local-only/items.jsonl",
    "figure-cut-eval/local-only/figure_rows.json",
    "figure-cut-eval/local-only/figs_by_doc.json",
    "figure-cut-eval/local-only/docmap.tsv",
    "analyzer/local-only/per_item.jsonl",
)


class BuildRefused(Exception):
    """The frozen inputs do not support the pre-registered construction."""


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def build(s122: Path, derived: Path) -> dict[str, Any]:
    """The pack as a JSON-native dict (deterministic: no timestamps, every list sorted)."""
    for rel in INPUTS:
        if not (s122 / rel).is_file():
            raise BuildRefused(f"missing frozen input {rel} under {s122}")
    fce = s122 / "figure-cut-eval" / "local-only"
    items = _jsonl(fce / "items.jsonl")
    rows: list[dict[str, Any]] = json.loads((fce / "figure_rows.json").read_text(encoding="utf-8"))
    figs: dict[str, list[list[Any]]] = json.loads(
        (fce / "figs_by_doc.json").read_text(encoding="utf-8")
    )
    sha_of: dict[str, str] = {}
    for line in (fce / "docmap.tsv").read_text(encoding="utf-8").splitlines():
        f = line.split("\t")
        if len(f) >= 2:
            sha_of[f[0]] = f[1]
    uuid_of = {v: k for k, v in sha_of.items()}
    per_item = _jsonl(s122 / "analyzer" / "local-only" / "per_item.jsonl")

    cut = [i for i in items if i["set"] == "cut"]
    tuning = {i["doc_id"] for i in cut if i["evaluable"]}
    k1_docs = {i["doc_id"] for i in items if i["set"] == "K1"}
    tune_half = {
        uuid_of[o["doc"]]
        for o in per_item
        if o["set"] in TUNE_HALF_SETS and o.get("doc") in uuid_of
    }
    strict = {d for d in figs if d not in tuning | tune_half | k1_docs}
    nontuning = {d for d in figs if d not in tuning}

    def crop_of(r: dict[str, Any]) -> str:
        hits = [p for p, _pg, b in figs.get(r["doc_id"], []) if r["req_bytes"] - b in OVERHEAD]
        if len(hits) != 1:
            raise BuildRefused(
                f"a ledger row maps to {len(hits)} crops (the ASSEMBLY rule needs exactly one)"
            )
        return str(hits[0])

    figures: dict[str, dict[str, Any]] = {}

    def add(
        path: str, doc_id: str, stratum: str, source: str, finish: str | None, tokens: int | None
    ) -> None:
        f = figures.setdefault(
            path,
            {
                "path": path,
                "doc_id": doc_id,
                "doc_sha256": path.split("/")[1],
                "page": int(path.split("/")[2][:4]),
                "strata": [],
                "sources": [],
                "e_final": {"finish_reason": finish, "completion_tokens": tokens},
            },
        )
        if f["doc_id"] != doc_id:
            raise BuildRefused(f"crop {path[:20]}... is listed under two documents")
        f["strata"] = sorted({*f["strata"], stratum})
        f["sources"] = sorted({*f["sources"], source})

    for i in cut:
        if i["doc_id"] in tuning:
            continue
        path = str(i["image_path"]).split("/srv/km/derived/", 1)[-1]
        add(path, i["doc_id"], "H1", "e_final_cut", "length", int(i["token_length"]))
    for r in rows:
        ct = int(r.get("completion_tokens") or 0)
        if r.get("finish_reason") != "stop":
            continue
        if r["doc_id"] in nontuning and H1_NEAR_CAP[0] <= ct < H1_NEAR_CAP[1]:
            add(crop_of(r), r["doc_id"], "H1", "near_cap_stop", "stop", ct)
        if r["doc_id"] in strict and H2_BAND[0] <= ct < H2_BAND[1]:
            add(crop_of(r), r["doc_id"], "H2", "h2_band_stop", "stop", ct)
    for f in figures.values():
        src = derived / f["path"]
        if not src.is_file():
            raise BuildRefused(f"crop missing under the derived root: {f['path']}")
        f["image_sha256"] = _sha(src)
    h2 = sorted(p for p, f in figures.items() if "H2" in f["strata"])
    k1 = sorted(random.Random(K1_SEED).sample(h2, K1_N))
    for p in k1:
        f = figures[p]
        pt_path = derived / "pagetext" / f["doc_sha256"] / f"{f['page']:04d}.json"
        stored = (
            (json.loads(pt_path.read_text(encoding="utf-8")).get("figure_text") or {}).get(p)
            if pt_path.is_file()
            else None
        )
        if not (stored and stored.get("parsed")):
            raise BuildRefused(f"K1 figure {p[:20]}... has no parsed stored answer")
    listed = sorted(figures.values(), key=lambda f: f["path"])
    if any(f["doc_id"][:8] in LRW_DOC_PREFIXES for f in listed):
        raise BuildRefused("an L-RW rehearsal document is listed (plan 3a disjointness)")
    docs = sorted({(f["doc_id"], f["doc_sha256"]) for f in listed})
    by = collections.Counter(s for f in listed for s in f["strata"])
    return {
        "pack": PACK_ID,
        "plan": "eval/reports/session-123/plans/oi608wire/PLAN.txt section 3b (r4)",
        "note": "ids only: crop paths, image sha256, document ids / shas, strata, E-final ledger finish_reason and "
        "completion tokens. No text, no image, no label.",
        "inputs_sha256": {rel: _sha(s122 / rel) for rel in INPUTS},
        "rules": {
            "overhead": list(OVERHEAD),
            "h1_near_cap_tokens": list(H1_NEAR_CAP),
            "h2_band_tokens": list(H2_BAND),
            "k1_seed": K1_SEED,
            "k1_n": K1_N,
        },
        "counts": {
            "figures": len(listed),
            "H1": by["H1"],
            "H2": by["H2"],
            "both": sum(1 for f in listed if len(f["strata"]) == 2),
            "H1_docs": len({f["doc_id"] for f in listed if "H1" in f["strata"]}),
            "H2_docs": len({f["doc_id"] for f in listed if "H2" in f["strata"]}),
            "docs": len(docs),
            "tuning_docs": len(tuning),
            "strict_docs": len(strict),
        },
        "documents": [{"doc_id": d, "doc_sha256": s} for d, s in docs],
        "figures": listed,
        "k1": k1,
    }


def dumps(pack: dict[str, Any]) -> str:
    return json.dumps(pack, indent=1, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-build-pack", description=__doc__)
    ap.add_argument(
        "--s122",
        required=True,
        help="the session-122 report dir holding the frozen local-only inputs",
    )
    ap.add_argument("--derived-root", default="/srv/km/derived")
    ap.add_argument("--out", default=str(PACK))
    ap.add_argument(
        "--check",
        action="store_true",
        help="compare with the committed pack; exit 1 on a difference",
    )
    args = ap.parse_args(argv)
    try:
        pack = build(Path(args.s122), Path(args.derived_root))
    except BuildRefused as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 2
    text = dumps(pack)
    out = Path(args.out)
    if args.check:
        same = out.is_file() and out.read_text(encoding="utf-8") == text
        print(json.dumps({"check": "identical" if same else "DIFFERS", "counts": pack["counts"]}))
        return 0 if same else 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(
        json.dumps(
            {
                "wrote": str(out),
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "counts": pack["counts"],
            }
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
