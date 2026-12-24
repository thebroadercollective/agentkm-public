"""dotsfab ROW 1 — the BLIND rater set (plan dotsfab r2 sections 3-5). Counts only on stdout; paths only to --paths-out.

    # the sitting set (sample + controls), from the tag (row 2):
    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/dotsfab/build_blind.py sitting \
        --seed-from-commit <tag commit sha> --expect-frame-sha <pin> --expect-n <pin> \
        --batch-size <the rehearsal decision's size> \
        --blind-parent /srv/km/dotsfab-sitting --key-parent /srv/km/dotsfab-keys --paths-out <scratch>/LATEST-PATHS.json
    # the rehearsal set at the SITTING's shape (r2 MAJOR-1, option B): (batch size - 3) FILLER pages first, then the 3
    # EXTRA controls (one KF-swap, one KFaith, KM extra number <k>) at the LAST positions; NIT-1 — a failed check
    # re-dispatches on a FRESH KM extra, attempts counted; the size of each attempt is the one
    # `score_dotsfab.py rehearsal-decision` names (PREREG section 6):
    ... build_blind.py rehearsal --attempt <k> --batch-size <8|4> <same seed / frame / parent options>
    # the C batches over the A != B items, after the A/B waves:
    ... build_blind.py c-batches --key <key.json>
    # geometry only (no pixel written; every item's tile plan from the image header):
    ... build_blind.py sitting ... --plan-only

Every item gets ONE overview (long side 1568) + horizontal BANDS overlapping ~10 %, each band written at >= 0.35 of
native scale (r2 MAJOR-2: a FILE property, never evidence of what the Read tool presents — that evidence is V4 and the
rehearsal's KM item). A band that would be written wider than 1568 px is cut into overlapping COLUMNS (branch review
MINOR-1), so every written tile is <= 1568 x 1100 and its file scale is the scale a 1568-long-edge fit presents. Windows
are equal-sized per axis (r2 MINOR-1: no flush-last near-duplicate). The text goes beside the tiles as text.txt. Item ids are random (``secrets``); nothing in a name
or a path carries a sha, a page or a stratum. Tiles are new PNGs (decoded pixels re-encoded, no ancillary chunk).
The blind dir, the key dir and each rater's output dir are SEPARATE random-named directories OUTSIDE the repository and
outside the boot-emptied temp dir (the OI-608 MAJOR-2 / MINOR-1 rules). The frame is REBUILT from disk and REFUSED on a
sha256 / N different from the pinned pair (r2 MINOR-5).
"""

from __future__ import annotations

import argparse
import collections
import io
import json
import math
import os
import random
import secrets
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotsfab import build_controls as BC  # noqa: E402
from dotsfab import build_frame as BF  # noqa: E402
from dotsfab import common as C  # noqa: E402
from dotsfab import score_dotsfab as S  # noqa: E402

KEY_NAME = "key.json"
C_KEY_NAME = "c-key.json"
PATH_KEYS = ("blind_dir", "key_path", "rater_output_dirs")
MAX_PIXELS = 200_000_000


class BlindRefused(Exception):
    pass


def _windows(length: int, max_window: int) -> tuple[int, list[int]]:
    """(window size, window starts) covering ``length`` (branch review r2 MINOR-1).

    The COUNT n is the fewest windows of ``max_window`` that cover ``length`` stepping by (1 - BAND_OVERLAP) of a window
    (the pre-r2 count, unchanged). The windows are then cut EQUAL-SIZED, w = ceil(length / (n - BAND_OVERLAP (n - 1)))
    <= max_window, and evenly spaced with the first at 0 and the last flush to the end, so consecutive windows overlap by
    >= BAND_OVERLAP of a window less one pixel of start rounding — never the near-duplicate a flush-last max-size window
    made (overlap up to 0.999 on a 4483-px page)."""
    if length <= max_window:
        return length, [0]
    step = max(1, math.floor(max_window * (1 - C.BAND_OVERLAP)))
    n = math.ceil((length - max_window) / step) + 1
    w = min(max_window, math.ceil(length / (n - C.BAND_OVERLAP * (n - 1))))
    return w, [round(i * (length - w) / (n - 1)) for i in range(n)]


def _overlaps(window: int, starts: list[int]) -> list[float]:
    """The realised overlap of each consecutive window pair, as a share of the window."""
    return [(window - (b - a)) / window for a, b in zip(starts, starts[1:], strict=False)]


def tile_plan(width: int, height: int) -> dict[str, Any]:
    """The overview size and every band tile's SOURCE box and OUTPUT size for a ``width`` x ``height`` raster.

    Bands run top to bottom at scale s = min(1, max(0.35, 1568 / width)). Branch review MINOR-1: when the scale floor
    wins (a page wider than 4480 px) a full-width band would be written wider than BAND_MAX_WIDTH, so each band row is
    cut into overlapping COLUMNS whose written width is <= BAND_MAX_WIDTH. Rows and columns are equal-sized windows
    (``_windows``; r2 MINOR-1) and the realised overlaps are returned. ``bands`` lists the tiles row-major (top to
    bottom, left to right within a row); every tile carries its ``row`` and ``col``."""
    long_side = max(width, height)
    o = min(1.0, C.OVERVIEW_LONG_SIDE / long_side)
    overview = (max(1, round(width * o)), max(1, round(height * o)))
    s = min(1.0, max(C.BAND_MIN_SCALE, C.BAND_MAX_WIDTH / width))
    band_h_max = min(height, max(1, math.floor(C.BAND_OUT_HEIGHT / s)))
    # the source width a tile may span: the whole page when it fits, else the widest span written <= BAND_MAX_WIDTH
    col_w_max = width if round(width * s) <= C.BAND_MAX_WIDTH else math.floor(C.BAND_MAX_WIDTH / s)
    band_h, tops = _windows(height, band_h_max)
    col_w, lefts = _windows(width, col_w_max)
    bands = [
        {
            "row": ri,
            "col": ci,
            "box": [left, top, left + col_w, top + band_h],
            "out": [max(1, round(col_w * s)), max(1, round(band_h * s))],
        }
        for ri, top in enumerate(tops, 1)
        for ci, left in enumerate(lefts, 1)
    ]
    return {
        "overview": list(overview),
        "band_scale": round(s, 4),
        "band_rows": len(tops),
        "band_cols": len(lefts),
        "row_overlaps": [round(x, 4) for x in _overlaps(band_h, tops)],
        "col_overlaps": [round(x, 4) for x in _overlaps(col_w, lefts)],
        "bands": bands,
    }


def _png(im: Any) -> bytes:
    out = io.BytesIO()
    im.save(out, format="PNG", optimize=False)
    return out.getvalue()


def write_tiles(raster: bytes, item_dir: Path) -> dict[str, Any]:
    """Decode the raster, write overview.png + band-RR-CC.png into ``item_dir``; return the plan + every tile's sha."""
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    im = Image.open(io.BytesIO(raster))
    im.load()
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    plan = tile_plan(*im.size)
    tiles = []
    ov = im.resize(tuple(plan["overview"]), Image.Resampling.LANCZOS)
    data = _png(ov)
    (item_dir / "overview.png").write_bytes(data)
    tiles.append({"name": "overview.png", "size": plan["overview"], "sha256": C.sha256_bytes(data)})
    for b in plan["bands"]:
        crop = im.crop(tuple(b["box"]))
        if tuple(b["out"]) != crop.size:
            crop = crop.resize(tuple(b["out"]), Image.Resampling.LANCZOS)
        data = _png(crop)
        name = f"band-{b['row']:02d}-{b['col']:02d}.png"
        (item_dir / name).write_bytes(data)
        tiles.append({"name": name, "size": b["out"], "sha256": C.sha256_bytes(data)})
    return {"plan": plan, "tiles": tiles}


def image_size(path: Path) -> tuple[int, int]:
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    with Image.open(path) as im:
        return im.size


def assemble_items(
    frame: list[dict[str, Any]],
    drawn: Mapping[str, list[tuple[str, int]]],
    controls: list[BC.Control],
    texts: BC.Texts,
) -> list[dict[str, Any]]:
    """Sample items (their own dots text) + control items; each carries its key metadata and its text."""
    by_key = {C.page_key(r): r for r in frame}
    items: list[dict[str, Any]] = []
    for stratum in C.STRATA:
        for k in drawn[stratum]:
            r = by_key[tuple(k)]
            items.append(
                {
                    "role": "sample",
                    "image": tuple(k),
                    "text": texts.markdown(tuple(k)),
                    "row": r,
                    "meta": {},
                }
            )
    for c in controls:
        items.append(
            {
                "role": c.role,
                "image": c.image,
                "text": c.text,
                "row": by_key[c.image],
                "meta": c.meta,
            }
        )
    return items


def _key_entry(it: Mapping[str, Any]) -> dict[str, Any]:
    r = it["row"]
    return {
        "role": it["role"],
        "stratum": r["stratum"],
        "image_page": [r["sha256"], r["page"]],
        "doc_id": r["doc_id"],
        "source_type": r["source_type"],
        "lang_group": r["lang_group"],
        "tier": r["tier"],
        "cer": r["cer"],
        "invented_share": r["invented_share"],
        "text_sha256": C.sha256_text(it["text"]),
        "control": it["meta"],
    }


def geometry_summary(plans: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts-only tile geometry over every item's plan (branch review MINOR-2 / NIT-8: the tile sizes are KEY'D here,
    never quoted from a deleted key). ``band_count_hist`` counts band TILES per item (rows x columns)."""
    tiles = [b["out"] for p in plans for b in p["bands"]]
    rov = [x for p in plans for x in p["row_overlaps"]]
    cov = [x for p in plans for x in p["col_overlaps"]]
    return {
        "band_count_hist": dict(
            sorted(collections.Counter(len(p["bands"]) for p in plans).items())
        ),
        "band_rows_hist": dict(sorted(collections.Counter(p["band_rows"] for p in plans).items())),
        "band_cols_hist": dict(sorted(collections.Counter(p["band_cols"] for p in plans).items())),
        "band_scale_min": min((p["band_scale"] for p in plans), default=None),
        "tile_out_width_min": min((w for w, _h in tiles), default=None),
        "tile_out_width_max": max((w for w, _h in tiles), default=None),
        "tile_out_height_min": min((h for _w, h in tiles), default=None),
        "tile_out_height_max": max((h for _w, h in tiles), default=None),
        "overview_long_side_max": max((max(p["overview"]) for p in plans), default=None),
        # r2 MINOR-1: the REALISED overlap of consecutive windows, by key (None when no item has two)
        "row_overlap_min": min(rov, default=None),
        "row_overlap_max": max(rov, default=None),
        "col_overlap_min": min(cov, default=None),
        "col_overlap_max": max(cov, default=None),
    }


def check_batch_size(size: int) -> int:
    if size not in C.BATCH_SIZES:
        raise BlindRefused(f"batch size {size} is not one of the pinned {C.BATCH_SIZES}")
    return size


def batches_of(ids: list[str], size: int) -> list[list[str]]:
    check_batch_size(size)
    out = [ids[i : i + size] for i in range(0, len(ids), size)]
    if any(len(b) > size for b in out):
        raise BlindRefused(f"a batch holds more than {size} rows")
    return out


def images_bound(plans: list[Mapping[str, Any]], batch_size: int) -> dict[str, int]:
    """r2 MINOR-2: the rater load as a BOUND, not a draw — batch size x (1 overview + the most tiles any item carries)."""
    most = max((len(p["bands"]) for p in plans), default=0)
    return {"tiles_per_item_max": most, "images_per_batch_bound": batch_size * (1 + most)}


def pick_fillers(
    frame: list[dict[str, Any]],
    drawn: Mapping[str, list[tuple[str, int]]],
    used_controls: list[BC.Control],
    seed: int,
    attempt: int,
    n: int,
) -> list[tuple[str, int]]:
    """r2 MAJOR-1 option B: ``n`` FILLER pages for a rehearsal batch — NATURAL-stratum frame pages (the headline's
    tile load) with a raster, outside the draw and outside every page any control or extra touches (its image, a swap's
    text page, a splice donor). Seeded per attempt (``C.FILLER_SEED_RULE``) after the controls are built, so the
    controls' own rng sequence is untouched. Rated and discarded: no role in any rule, never in the sitting."""
    taken = {tuple(k) for v in drawn.values() for k in v}
    for c in used_controls:
        taken.add(tuple(c.image))
        for k in ("text_page", "donor_page"):
            if c.meta.get(k):
                taken.add((str(c.meta[k][0]), int(c.meta[k][1])))
    pool = [
        r
        for r in BF.eligible(frame, "natural")
        if r["raster_present"] and C.page_key(r) not in taken
    ]
    if len(pool) < n:
        raise BlindRefused(f"filler pool {len(pool)} < {n}")
    rng = random.Random(f"dotsfab-filler|{seed}|{attempt}")
    return [C.page_key(r) for r in rng.sample(pool, n)]


def rehearsal_items(
    frame: list[dict[str, Any]],
    drawn: Mapping[str, list[tuple[str, int]]],
    controls: list[BC.Control],
    extras: list[BC.Control],
    texts: BC.Texts,
    *,
    seed: int,
    attempt: int,
    batch_size: int,
) -> list[dict[str, Any]]:
    """The rehearsal batch in its FIXED order: (batch_size - 3) fillers, then KF-swap, KFaith and KM extra number
    ``attempt`` in a seeded order at the LAST three positions (r2 MAJOR-1: the rehearsal runs at the sitting's shape
    and its controls sit where attention is least)."""
    check_batch_size(batch_size)
    km = [c for c in extras if c.role == "km"]
    pick = [c for c in extras if c.role in ("kf_swap", "kfaith")] + [km[attempt - 1]]
    rng = random.Random(f"dotsfab-filler|{seed}|{attempt}|extras-order")
    rng.shuffle(pick)
    fill = pick_fillers(frame, drawn, controls + extras, seed, attempt, batch_size - len(pick))
    fillers = [BC.Control("filler", k, texts.markdown(k), {}) for k in fill]
    return assemble_items(frame, {s: [] for s in C.STRATA}, fillers + pick, texts)


def write_set(
    items: list[dict[str, Any]],
    *,
    blind_parent: Path,
    key_parent: Path,
    derived: Path,
    header: Mapping[str, Any],
    batch_size: int,
    fixed_order: bool = False,
    plan_only: bool = False,
    volatile_root: Path | None = None,
) -> dict[str, Any]:
    """Write the blind dir + key (or, with ``plan_only``, only compute every item's tile plan). Returns the summary.

    ``batch_size`` (r2 MAJOR-1) is recorded in the key and in every batch file. The order is a ``secrets`` shuffle
    unless ``fixed_order`` (the rehearsal only: fillers first, the extras at the last positions, as given)."""
    check_batch_size(batch_size)
    refusal = C.placement_refusal(blind_parent, key_parent, volatile_root=volatile_root)
    if refusal:
        raise BlindRefused(refusal)
    ids = set()
    for it in items:
        while True:
            i = "x" + secrets.token_hex(5)
            if i not in ids:
                ids.add(i)
                it["id"] = i
                break
    order = list(items)
    if not fixed_order:
        random.Random(secrets.token_hex(16)).shuffle(order)
    batches = batches_of([it["id"] for it in order], batch_size)
    plans: list[dict[str, Any]] = []
    if plan_only:
        nb: dict[str, int] = {}
        for it in items:
            w, h = image_size(C.raster_path(derived, *it["image"]))
            p = tile_plan(w, h)
            nb[it["id"]] = len(p["bands"])
            plans.append(p)
        return {
            "plan_only": True,
            "items": len(items),
            "by_role": dict(sorted(collections.Counter(it["role"] for it in items).items())),
            "batch_size": batch_size,
            "batches": len(batches),
            "batch_sizes": dict(sorted(collections.Counter(len(b) for b in batches).items())),
            **geometry_summary(plans),
            "images_per_batch_max": max((sum(1 + nb[i] for i in b) for b in batches), default=0),
            **images_bound(plans, batch_size),
        }
    blind = C.random_dir(blind_parent)
    key_dir = C.random_dir(key_parent)
    refusal = C.placement_refusal(blind, key_dir, volatile_root=volatile_root)
    if refusal:
        raise BlindRefused(refusal)
    (blind / "items").mkdir()
    rater_dirs = {r: secrets.token_hex(8) for r in C.RATERS}
    for name in rater_dirs.values():
        (blind / name).mkdir(mode=0o700)
    key_items: dict[str, Any] = {}
    images_per_batch = []
    for it in items:
        d = blind / "items" / it["id"]
        d.mkdir()
        raster = C.raster_path(derived, *it["image"]).read_bytes()
        t = write_tiles(raster, d)
        (d / "text.txt").write_text(it["text"], encoding="utf-8")
        plans.append(t["plan"])
        e = _key_entry(it)
        e.update(
            raster_sha256=C.sha256_bytes(raster),
            band_count=len(t["plan"]["bands"]),
            band_scale=t["plan"]["band_scale"],
            tiles=t["tiles"],
        )
        key_items[it["id"]] = e
    batch_names = {}
    for n, b in enumerate(batches, 1):
        name = f"{n:02d}"
        rows = []
        for pos, i in enumerate(b, 1):
            d = blind / "items" / i
            tiles = key_items[i]["tiles"]
            rows.append(
                {
                    "id": i,
                    "position": pos,
                    "overview_path": str(d / "overview.png"),
                    "band_paths": [str(d / t["name"]) for t in tiles[1:]],
                    "text_path": str(d / "text.txt"),
                }
            )
        images_per_batch.append(sum(len(key_items[i]["tiles"]) for i in b))
        (blind / f"batch-{name}.json").write_text(
            json.dumps({"batch": name, "batch_size": batch_size, "rows": rows}, indent=1) + "\n",
            encoding="utf-8",
        )
        batch_names[name] = b
    key_doc = {
        **header,
        "batch_size": batch_size,
        "items": dict(sorted(key_items.items())),
        "batches": batch_names,
        "blind_dir": str(blind.resolve()),
        "rater_dirs": rater_dirs,
        "rubric_sha256": C.sha256_file(C.RUBRIC_PATH) if C.RUBRIC_PATH.is_file() else None,
        "template_sha256": C.sha256_file(C.TEMPLATE_PATH) if C.TEMPLATE_PATH.is_file() else None,
    }
    key_path = key_dir / KEY_NAME
    key_path.write_text(json.dumps(key_doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "plan_only": False,
        "items": len(items),
        "by_role": dict(sorted(collections.Counter(it["role"] for it in items).items())),
        "batch_size": batch_size,
        "batches": len(batches),
        "batch_sizes": dict(sorted(collections.Counter(len(b) for b in batches).items())),
        **geometry_summary(plans),
        "images_per_batch_max": max(images_per_batch) if images_per_batch else 0,
        **images_bound(plans, batch_size),
        "key_sha256": C.sha256_file(key_path),
        "blind_dir": str(blind),
        "key_path": str(key_path),
        "rater_output_dirs": {r: str(blind / n) for r, n in rater_dirs.items()},
    }


def read_ratings(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def c_batches(key_path: Path) -> dict[str, Any]:
    """C batches over every item where A's label != B's label (A and B outputs read from the key's rater dirs).
    Reuses the items' tiles; writes batch-cNN.json into the blind dir and c-key.json beside the key (the key itself is
    never rewritten, so its sha stays the build's)."""
    key = json.loads(Path(key_path).read_text(encoding="utf-8"))
    if key.get("set") == "rehearsal":
        raise BlindRefused("a rehearsal key has no C batches")
    size = check_batch_size(key.get("batch_size", 0))
    blind = Path(key["blind_dir"])
    labels: dict[str, dict[str, str]] = {"A": {}, "B": {}}
    for r in ("A", "B"):
        for name, ids in key["batches"].items():
            f = blind / key["rater_dirs"][r] / f"{r}-{name}.json"
            if not f.is_file():
                raise BlindRefused(f"rater {r} batch {name} has no output")
            # branch review MINOR-4: the scorer's CLOSED-schema check, here, before any C agent is dispatched on a
            # disagreement set computed from a malformed file
            rows = [{"id": i, "position": p} for p, i in enumerate(ids, 1)]
            try:
                ratings = S.validate_file(read_ratings(f), r, name, rows)
            except (S.ScoreRefused, json.JSONDecodeError) as exc:
                raise BlindRefused(f"rater {r} batch {name}: {exc}") from exc
            for row in ratings:
                labels[r][row["id"]] = row["label"]
    if set(labels["A"]) != set(key["items"]) or set(labels["B"]) != set(key["items"]):
        raise BlindRefused("A or B did not rate every item")
    dis = sorted(i for i in key["items"] if labels["A"][i] != labels["B"][i])
    order = list(dis)
    random.Random(secrets.token_hex(16)).shuffle(order)
    batches = batches_of(order, size)
    names = {}
    for n, b in enumerate(batches, 1):
        name = f"c{n:02d}"
        rows = []
        for pos, i in enumerate(b, 1):
            d = blind / "items" / i
            rows.append(
                {
                    "id": i,
                    "position": pos,
                    "overview_path": str(d / "overview.png"),
                    "band_paths": [str(d / t["name"]) for t in key["items"][i]["tiles"][1:]],
                    "text_path": str(d / "text.txt"),
                }
            )
        (blind / f"batch-{name}.json").write_text(
            json.dumps({"batch": name, "batch_size": size, "rows": rows}, indent=1) + "\n",
            encoding="utf-8",
        )
        names[name] = b
    ck = Path(key_path).parent / C_KEY_NAME
    ck.write_text(
        json.dumps(
            {"key_sha256": C.sha256_file(Path(key_path)), "batches": names},
            indent=1,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return {"disagreements": len(dis), "c_batches": len(batches), "c_key_sha256": C.sha256_file(ck)}


def _frame_and_seed(args: argparse.Namespace) -> tuple[list[dict[str, Any]], int, str]:
    derived = Path(args.derived_root)
    route_counts, rows = BF.walk_pagetext(derived)
    del route_counts
    shas = sorted({r["sha256"] for r in rows})
    if args.documents_json:
        docs = json.loads(Path(args.documents_json).read_text(encoding="utf-8"))
    else:
        docs = BF.read_documents(os.environ["KM_DATABASE_URL"], shas, args.expect_db)
    frame = BF.assemble(
        rows,
        docs,
        C.load_gold_index(),
        C.load_oi608_pages(),
        derived=derived,
        corpus_prep=Path(args.corpus_prep),
    )
    sha, n = BF.frame_identity(frame)
    if sha != args.expect_frame_sha or n != args.expect_n:
        raise BlindRefused(
            f"rebuilt frame sha256/N {sha[:12]}…/{n} != the pinned pair (r2 MINOR-5)"
        )
    if args.planning_seed is not None:
        return frame, args.planning_seed, "planning"
    return frame, C.seed_from_commit(args.seed_from_commit), "tag_commit"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dotsfab-build-blind", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("sitting", "rehearsal"):
        p = sub.add_parser(name)
        p.add_argument("--derived-root", default=str(C.DERIVED))
        p.add_argument("--corpus-prep", default=str(C.CORPUS_PREP))
        p.add_argument("--documents-json")
        p.add_argument("--expect-db", default="km")
        p.add_argument("--expect-frame-sha", required=True)
        p.add_argument("--expect-n", type=int, required=True)
        seed = p.add_mutually_exclusive_group(required=True)
        seed.add_argument("--planning-seed", type=int)
        seed.add_argument("--seed-from-commit")
        p.add_argument("--blind-parent", required=True)
        p.add_argument("--key-parent", required=True)
        p.add_argument("--paths-out")
        p.add_argument("--plan-only", action="store_true")
        # r2 MAJOR-1: no default — the size is the rehearsal decision's, stated on every runline
        p.add_argument("--batch-size", type=int, required=True, choices=C.BATCH_SIZES)
        if name == "rehearsal":
            p.add_argument("--attempt", type=int, default=1, choices=(1, 2, 3))
    cb = sub.add_parser("c-batches")
    cb.add_argument("--key", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "c-batches":
            print(json.dumps(c_batches(Path(args.key)), sort_keys=True))
            return 0
        if not args.plan_only and not args.paths_out:
            raise BlindRefused("--paths-out is required unless --plan-only")
        frame, seed, seed_kind = _frame_and_seed(args)
        drawn_rows = BF.draw(frame, seed)
        drawn = {s: [C.page_key(r) for r in v] for s, v in drawn_rows.items()}
        texts = BC.TextSource(Path(args.derived_root), Path(args.corpus_prep))
        controls, extras, crec = BC.build_controls(frame, drawn, seed, texts)
        if args.cmd == "sitting":
            items = assemble_items(frame, drawn, controls, texts)
        else:
            items = rehearsal_items(
                frame,
                drawn,
                controls,
                extras,
                texts,
                seed=seed,
                attempt=args.attempt,
                batch_size=args.batch_size,
            )
        header = {
            "set": args.cmd,
            "attempt": getattr(args, "attempt", None),
            "filler_seed_rule": C.FILLER_SEED_RULE if args.cmd == "rehearsal" else None,
            "seed_kind": seed_kind,
            "seed": seed,
            "frame_sha256": args.expect_frame_sha,
            "frame_n": args.expect_n,
            "strata_n": {s: len(BF.eligible(frame, s)) for s in C.STRATA},
            "draw_n": {s: len(v) for s, v in drawn.items()},
            "controls_record": crec,
        }
        summary = write_set(
            items,
            blind_parent=Path(args.blind_parent),
            key_parent=Path(args.key_parent),
            derived=Path(args.derived_root),
            header=header,
            batch_size=args.batch_size,
            fixed_order=args.cmd == "rehearsal",
            plan_only=args.plan_only,
        )
    except (BlindRefused, BF.FrameRefused, BC.ControlsRefused) as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    if not summary["plan_only"]:
        Path(args.paths_out).write_text(
            json.dumps({k: summary[k] for k in PATH_KEYS}, sort_keys=True) + "\n", encoding="utf-8"
        )
    summary["seed_kind"] = seed_kind
    print(
        json.dumps(
            {k: v for k, v in summary.items() if k not in PATH_KEYS}, indent=1, sort_keys=True
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
