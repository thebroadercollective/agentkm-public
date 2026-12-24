"""OI-433 L17 synthetic re-test (owner ruling R-145-36): BUILD and VERIFY a pack of synthetic scanned table pages.

    PYTHONPATH=<checkout>/src:<checkout>/eval/tools python -m oi433_l17syn.pack build --pack A --out <root>
    PYTHONPATH=... python -m oi433_l17syn.pack verify --root <root> [--expect <registered pack-counts.json>]

A pack is a RENDERED ROOT in the shape the existing capture leg already reads (``oi433_arms.py --legs L-433``), so the
engine reads these pages through the reviewed driver and no new model-plane driver exists:

    <root>/rendered/rendered.tsv            sha256 TAB page TAB language TAB "synthetic" TAB truth-rowspan-tables TAB truth-body-span-tables
    <root>/rendered/pages/<sha256>/0001.png one page = one "document"; sha256 is the PNG's own
    <root>/rendered-counts.json             {"pages_png_sha256": ...}: the capture REFUSES a tree that hashes otherwise
    <root>/truth.jsonl                      one line per page: ids, slot, style, degradation parameters, image statistics
                                            and the KNOWN table (gen.TableSpec.truth()) — the scorer's only truth
    <root>/pack-counts.json                 COUNTS ONLY (safe to commit): composition, tree and list sha256, kit bytes

PACKS (the slot plan is a pure function of the pack name and the seed; ``PACKS`` below):
* ``A``   the first stage: 360 merged-row (body span) pages on the scanned tiers, 36 header-only span pages, 60 control
          pages with no row span, and a clean stratum (40 merged-row + 8 control pages, never degraded): 504 pages.
* ``B``   the pre-registered EXTENSION, read only when A's acted count is under the floor (``verdict.py``): 840
          merged-row, 30 header-only, 30 control pages on the scanned tiers: 900 pages.
* ``dry`` 32 pages for the dry run and the tests.
Languages per slot kind: en, ru, zh, fa two shares each, es and ar one share each. Tiers: light, medium, heavy in equal
thirds. Shapes by ``BODY_SHAPE_SHARES``. Each margin is balanced exactly; the crossing is a seeded shuffle.

``build`` REFUSES when km.toml ``[languages].active`` names a language the lexicon lacks, when a font is missing, or
when ``--out`` exists. Pages are built in a process pool (``--jobs``); every page is a pure function of (seed, pack,
slot index), so the pool size never changes a byte. Invented content only: nothing is read from the corpus; no model,
no network, no database.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

from oi433_l17syn import degrade, draw, gen, imgstats
from oi433_l17syn.lexicon import LANGS

from km.common.jsonl import jsonl_lines

DEFAULT_SEED = 20261202
KIT_FILES = ("lexicon.py", "gen.py", "draw.py", "degrade.py", "imgstats.py", "pack.py")
PACKS: dict[str, dict[str, int]] = {
    "A": {"body": 360, "header": 36, "control": 60, "clean_body": 40, "clean_control": 8},
    "B": {"body": 840, "header": 30, "control": 30, "clean_body": 0, "clean_control": 0},
    "dry": {"body": 18, "header": 3, "control": 6, "clean_body": 3, "clean_control": 2},
}
LANG_SHARES = (("en", 2), ("ru", 2), ("zh", 2), ("fa", 2), ("es", 1), ("ar", 1))
BODY_SHAPE_SHARES = (("group", 8), ("nested", 3), ("mid", 2), ("tail", 2), ("long", 2), ("both", 3))
CONTROL_SHAPE_SHARES = (("plain", 3), ("colspan", 2))
SIZE_CUTS = (0, 2, 4, 6, 8, 10, 12)
ROW_CAPS = (40, 24, 16, 10, 6)


class Refusal(Exception):
    """A refusal before anything is written (exit 2)."""


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def kit_sha256() -> dict[str, str]:
    here = Path(__file__).resolve().parent
    return {f: _sha_bytes((here / f).read_bytes()) for f in KIT_FILES}


def environment() -> dict[str, Any]:
    """What a byte-equal rebuild depends on besides the kit: the imaging libraries and the font files (recorded in
    ``pack-counts.json``; when a rebuild does not reproduce the registered tree, this is where to look first)."""
    import numpy
    import PIL
    from PIL import features

    fonts: dict[str, str] = {}
    for fam in draw.FONTS.values():
        for reg, bold, _i, _l in fam:
            for rel in (reg, bold):
                for d in draw.FONT_DIRS:
                    f = Path(d) / rel
                    if f.is_file():
                        fonts[rel] = _sha_bytes(f.read_bytes())
                        break
    return {
        "pillow": PIL.__version__,
        "numpy": numpy.__version__,
        "raqm": str(features.version("raqm")),
        "fonts_sha256": dict(sorted(fonts.items())),
    }


def _balanced(n: int, shares: tuple[tuple[str, int], ...], rng: random.Random) -> list[str]:
    """``n`` labels with the shares' proportions (largest remainder), in a seeded order."""
    total = sum(w for _k, w in shares)
    base = [(k, n * w // total, (n * w) % total) for k, w in shares]
    out = [k for k, q, _r in base for _ in range(q)]
    short = n - len(out)
    for k, _q, _r in sorted(base, key=lambda x: (-x[2], x[0]))[:short]:
        out.append(k)
    rng.shuffle(out)
    return out


def slots(pack: str, seed: int = DEFAULT_SEED) -> list[dict[str, Any]]:
    """The pack's slot plan: one dict per page (index, kind, lang, shape, tier), a pure function of (pack, seed)."""
    if pack not in PACKS:
        raise Refusal(f"unknown pack {pack!r} (one of {sorted(PACKS)})")
    plan = PACKS[pack]
    out: list[dict[str, Any]] = []
    tiers3 = tuple((t, 1) for t in degrade.SCANNED_TIERS)
    for kind, n, shape_shares, tier_shares in (
        ("body", plan["body"], BODY_SHAPE_SHARES, tiers3),
        ("header", plan["header"], (("header", 1),), tiers3),
        ("control", plan["control"], CONTROL_SHAPE_SHARES, tiers3),
        ("clean_body", plan["clean_body"], BODY_SHAPE_SHARES, (("clean", 1),)),
        ("clean_control", plan["clean_control"], CONTROL_SHAPE_SHARES, (("clean", 1),)),
    ):
        rng = random.Random(f"slots:{seed}:{pack}:{kind}")
        langs = _balanced(n, LANG_SHARES, rng)
        shapes = _balanced(n, shape_shares, rng)
        tiers = _balanced(n, tier_shares, rng)
        for i in range(n):
            out.append({"kind": kind, "lang": langs[i], "shape": shapes[i], "tier": tiers[i]})
    for i, s in enumerate(out):
        s["index"] = i
        s["seed"] = int(hashlib.sha256(f"{seed}:{pack}:{i}".encode()).hexdigest()[:12], 16)
    return out


def build_page(slot: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    """One page: (PNG bytes, its truth row without the sha256). A pure function of the slot."""
    seed = slot["seed"]
    style = draw.make_style(random.Random(f"style:{seed}"), slot["lang"], slot["tier"])
    dp = degrade.draw_params(slot["tier"], seed)
    if dp.get("binarise"):
        style = replace(style, rule_grey=min(style.rule_grey, degrade.BITONAL_RULE_GREY_MAX))
    latin = draw.font_has_latin(slot["lang"], style.font)
    last: Exception | None = None
    for cap in ROW_CAPS:
        spec = gen.make_table(
            seed, slot["lang"], slot["shape"], latin_keys=latin, max_body_rows=cap
        )
        for cut in SIZE_CUTS:
            try:
                img, bbox = draw.render_page(spec, style, seed, size_cut=cut)
            except draw.Overflow as exc:
                last = exc
                continue
            page, params = degrade.degrade(img, slot["tier"], seed)
            buf = io.BytesIO()
            page.save(buf, format="PNG", optimize=False, compress_level=6)
            row = {
                "index": slot["index"],
                "kind": slot["kind"],
                "tier": slot["tier"],
                "seed": seed,
                "size_cut": cut,
                "row_cap": cap,
                "style": style.as_dict(),
                "degrade": params,
                "table_bbox": list(bbox),
                "page_px": list(page.size),
                "image_stats": imgstats.stats_of_image(page),
                "truth": spec.truth(),
                "oracle_html": spec.to_html(),
                "cells": [[c.row, c.col, c.rowspan, c.colspan, c.text] for c in spec.cells],
            }
            return buf.getvalue(), row
    raise Refusal(f"slot {slot['index']} never fits a page: {last}")


def active_languages() -> list[str]:
    from km.common.config import load_config

    return list((load_config().toml.get("languages") or {}).get("active") or [])


def tree_sha256(pages: Path) -> str:
    """The same value as ``oi433_l17.rendered.png_tree_sha256`` (the capture's own check), computed here so a pack can
    be verified without the old kit on the path."""
    lines = [
        f"{f.relative_to(pages).as_posix()}\t{_sha_bytes(f.read_bytes())}"
        for f in sorted(pages.rglob("*.png"))
    ]
    return hashlib.sha256(("\n".join(lines) + "\n").encode("utf-8")).hexdigest()


def build(pack: str, out: Path, seed: int = DEFAULT_SEED, jobs: int = 8) -> dict[str, Any]:
    missing = [a for a in active_languages() if a not in LANGS]
    if missing:
        raise Refusal(
            f"km.toml [languages].active names {missing}: the lexicon has no such language"
        )
    lost = draw.fonts_missing()
    if lost:
        raise Refusal(f"fonts not installed: {lost}")
    if out.exists():
        raise Refusal(f"{out} exists: a pack is built once into a fresh root")
    plan = slots(pack, seed)
    pages_dir = out / "rendered" / "pages"
    pages_dir.mkdir(parents=True)
    rows: list[dict[str, Any]] = []
    if jobs > 1:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            built = list(pool.map(build_page, plan, chunksize=4))
    else:
        built = [build_page(s) for s in plan]
    seen: set[str] = set()
    for png, row in built:
        sha = _sha_bytes(png)
        if sha in seen:
            raise Refusal("two slots drew the same page bytes")
        seen.add(sha)
        d = pages_dir / sha
        d.mkdir()
        (d / "0001.png").write_bytes(png)
        t = row["truth"]
        rows.append({"sha256": sha, "page": 1, "page_id": f"{sha[:12]}-p0001", "pack": pack, **row})
        if gen.KLASS[t["shape"]] != t["klass"]:
            raise Refusal("truth klass drift")
    with (out / "truth.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    lines = ["sha256\tpage\tlang\tformat\tsource_in\tsource_mb"]
    for r in rows:
        t = r["truth"]
        n_in = 1 if t["spans"] else 0
        n_mb = 1 if any(not s["header"] for s in t["spans"]) else 0
        lines.append(f"{r['sha256']}\t1\t{t['lang']}\tsynthetic\t{n_in}\t{n_mb}")
    tsv = "\n".join(lines) + "\n"
    (out / "rendered" / "rendered.tsv").write_text(tsv, encoding="utf-8")
    canary = canary_ids(rows)
    for name, keep in (("canary.tsv", True), ("main.tsv", False)):
        body = [ln for ln in lines[1:] if (ln.split("\t")[0] in canary) == keep]
        (out / "rendered" / name).write_text("\n".join([lines[0], *body]) + "\n", encoding="utf-8")
    counts = pack_counts(
        pack, seed, rows, tree_sha256(pages_dir), _sha_bytes(tsv.encode("utf-8")), out
    )
    (out / "rendered-counts.json").write_text(
        json.dumps({"pages_png_sha256": counts["pages_png_sha256"], "pages": len(rows)}, indent=1)
        + "\n",
        encoding="utf-8",
    )
    (out / "pack-counts.json").write_text(
        json.dumps(counts, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return counts


#: the content canary's pages: (kind, tier, how many of the pack's first such pages)
CANARY_PLAN = (("clean_body", "clean", 12), ("clean_control", "clean", 4), ("body", "light", 8))


def canary_ids(rows: list[dict[str, Any]]) -> set[str]:
    """The sha256 of the CANARY pages: read first, checked for content, never re-read by the main capture
    (``rendered/canary.tsv`` and ``rendered/main.tsv`` split ``rendered.tsv``)."""
    out: set[str] = set()
    for kind, tier, n in CANARY_PLAN:
        picked = [
            r
            for r in sorted(rows, key=lambda r: r["index"])
            if r["kind"] == kind and r["tier"] == tier
        ][:n]
        out |= {r["sha256"] for r in picked}
    return out


def pack_counts(
    pack: str, seed: int, rows: list[dict[str, Any]], tree: str, list_sha: str, root: Path
) -> dict[str, Any]:
    def tally(key: Any) -> dict[str, int]:
        return dict(sorted(Counter(key(r) for r in rows).items()))

    truth_sha = _sha_bytes((root / "truth.jsonl").read_bytes())
    stats = {
        tier: {
            k: imgstats.quantiles([r["image_stats"][k] for r in rows if r["tier"] == tier])
            for k in imgstats.STAT_KEYS
        }
        for tier in degrade.TIER_NAMES
        if any(r["tier"] == tier for r in rows)
    }
    return {
        "instrument": "oi433_l17syn.pack",
        "pack": pack,
        "seed": seed,
        "pages": len(rows),
        "canary_pages": len(canary_ids(rows)),
        "pages_png_sha256": tree,
        "rendered_tsv_sha256": list_sha,
        "truth_jsonl_sha256": truth_sha,
        "kit_sha256": kit_sha256(),
        "environment": environment(),
        "by_kind": tally(lambda r: r["kind"]),
        "by_klass": tally(lambda r: r["truth"]["klass"]),
        "by_tier": tally(lambda r: r["tier"]),
        "by_lang": tally(lambda r: r["truth"]["lang"]),
        "by_shape": tally(lambda r: r["truth"]["shape"]),
        "by_klass_tier": tally(lambda r: f"{r['truth']['klass']}/{r['tier']}"),
        "by_klass_lang": tally(lambda r: f"{r['truth']['klass']}/{r['truth']['lang']}"),
        "body_rows_quantiles": imgstats.quantiles(
            [float(r["truth"]["n_rows"] - r["truth"]["header_rows"]) for r in rows]
        ),
        "columns_quantiles": imgstats.quantiles([float(r["truth"]["n_cols"]) for r in rows]),
        "rowspan_quantiles": imgstats.quantiles(
            [float(s["rowspan"]) for r in rows for s in r["truth"]["spans"] if not s["header"]]
        ),
        "body_spans_per_table_quantiles": imgstats.quantiles(
            [
                float(sum(1 for s in r["truth"]["spans"] if not s["header"]))
                for r in rows
                if r["truth"]["klass"] == "body"
            ]
        ),
        "span_text_chars_quantiles": imgstats.quantiles(
            [float(len(s["text"])) for r in rows for s in r["truth"]["spans"] if not s["header"]]
        ),
        "rtl_pages": sum(1 for r in rows if r["truth"]["lang"] in ("fa", "ar")),
        "bitonal_pages": sum(1 for r in rows if r["degrade"].get("binarise")),
        "jpeg_pages": sum(1 for r in rows if r["degrade"].get("jpeg_quality")),
        "font_size_cut_pages": sum(1 for r in rows if r["size_cut"]),
        "row_cap_pages": sum(1 for r in rows if r["row_cap"] != ROW_CAPS[0]),
        "image_stats_quantiles_by_tier_min_p05_p50_p95_max": stats,
    }


def load_truth(root: Path) -> dict[tuple[str, int], dict[str, Any]]:
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for ln in jsonl_lines((root / "truth.jsonl").read_text(encoding="utf-8")):
        if ln.strip():
            r = json.loads(ln)
            out[(r["sha256"], int(r["page"]))] = r
    return out


def audit_rows(rows: list[dict[str, Any]]) -> dict[str, int]:
    """The C2 ITEM AUDIT over a built pack's truth: every page's table rebuilt from its slot and checked against the
    generator's guarantees and against the stored truth; the page image present is checked by ``verify``."""
    bad_guarantee = drift = 0
    for r in rows:
        latin = draw.font_has_latin(r["truth"]["lang"], r["style"]["font"])
        spec = gen.make_table(
            r["seed"],
            r["truth"]["lang"],
            r["truth"]["shape"],
            latin_keys=latin,
            max_body_rows=r["row_cap"],
        )
        if gen.audit_spec(spec):
            bad_guarantee += 1
        if spec.truth() != r["truth"]:
            drift += 1
    return {"pages": len(rows), "guarantee_broken": bad_guarantee, "truth_drift": drift}


def verify(root: Path, expect: Path | None = None) -> tuple[bool, dict[str, Any]]:
    """The pack on disk against its own counts and (``expect``) the REGISTERED counts file: tree, list and truth
    sha256, one PNG per truth row, the item audit. (ok, report)."""
    counts = json.loads((root / "pack-counts.json").read_text(encoding="utf-8"))
    truth = load_truth(root)
    pages = root / "rendered" / "pages"
    report: dict[str, Any] = {
        "pack": counts["pack"],
        "pages": len(truth),
        "png_missing": sum(1 for sha, p in truth if not (pages / sha / f"{p:04d}.png").is_file()),
        "png_sha_mismatch": sum(
            1
            for sha, p in truth
            if (pages / sha / f"{p:04d}.png").is_file()
            and _sha_bytes((pages / sha / f"{p:04d}.png").read_bytes()) != sha
        ),
        "tree_matches_counts": tree_sha256(pages) == counts["pages_png_sha256"],
        "tree_matches_capture_file": json.loads(
            (root / "rendered-counts.json").read_text(encoding="utf-8")
        )["pages_png_sha256"]
        == counts["pages_png_sha256"],
        "list_matches_counts": _sha_bytes((root / "rendered" / "rendered.tsv").read_bytes())
        == counts["rendered_tsv_sha256"],
        "truth_matches_counts": _sha_bytes((root / "truth.jsonl").read_bytes())
        == counts["truth_jsonl_sha256"],
        "audit": audit_rows(list(truth.values())),
    }
    ok = (
        report["png_missing"] == 0
        and report["png_sha_mismatch"] == 0
        and report["tree_matches_counts"]
        and report["tree_matches_capture_file"]
        and report["list_matches_counts"]
        and report["truth_matches_counts"]
        and report["audit"]["guarantee_broken"] == 0
        and report["audit"]["truth_drift"] == 0
    )
    if expect is not None:
        want = json.loads(expect.read_text(encoding="utf-8"))
        keys = (
            "pack",
            "seed",
            "pages",
            "pages_png_sha256",
            "rendered_tsv_sha256",
            "truth_jsonl_sha256",
            "kit_sha256",
        )
        report["registered_mismatch"] = [k for k in keys if want.get(k) != counts.get(k)]
        ok = ok and not report["registered_mismatch"]
    return ok, report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi433_l17syn.pack", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--pack", required=True, choices=sorted(PACKS))
    b.add_argument("--out", required=True, type=Path)
    b.add_argument("--seed", type=int, default=DEFAULT_SEED)
    b.add_argument("--jobs", type=int, default=8)
    v = sub.add_parser("verify")
    v.add_argument("--root", required=True, type=Path)
    v.add_argument("--expect", type=Path, default=None)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "build":
            counts = build(a.pack, a.out.resolve(), a.seed, a.jobs)
            print(
                "PACK-BUILT "
                + json.dumps(
                    {
                        k: counts[k]
                        for k in (
                            "pack",
                            "seed",
                            "pages",
                            "pages_png_sha256",
                            "rendered_tsv_sha256",
                            "truth_jsonl_sha256",
                        )
                    },
                    sort_keys=True,
                )
            )
            print(
                "PACK-COMPOSITION "
                + json.dumps(
                    {
                        k: counts[k]
                        for k in ("by_kind", "by_klass", "by_tier", "by_lang", "by_shape")
                    },
                    sort_keys=True,
                )
            )
            return 0
        ok, report = verify(a.root.resolve(), a.expect)
        print(("PACK-VERIFIED " if ok else "PACK-REFUSED ") + json.dumps(report, sort_keys=True))
        return 0 if ok else 1
    except Refusal as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
