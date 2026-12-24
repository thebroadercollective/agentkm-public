"""OI-433 L17 synthetic re-test (owner ruling R-145-36): the REAL-SCAN TRANSFER CHECK.

    python -m oi433_l17syn.transfer envelope --pack-root <pack A> --page-list <tsv> --derived-root <dir> --manifest <json>
    python -m oi433_l17syn.transfer shard    --run-root <real-list run> --derived-root <dir> --manifest <json>
    python -m oi433_l17syn.transfer collect  --run-root <real-list run> --read <r1.jsonl> --read <r2.jsonl> [--read <r3>]
                                             --params <transfer params.json>
    python -m oi433_l17syn.transfer power    --params <transfer params.json>

The synthetic reading says what the switch does to a table whose structure is KNOWN. It transfers to real scans only
if real scans make the reader write its row spans the way the synthetic pages do. Two readings test that, neither of
them a text-quality rating:

``envelope`` (label-free, before any engine output): the page-image statistics (``imgstats``) of the real candidate
pages against the synthetic scanned tiers' range. A real page outside the range on an axis is a page the synthetic
pack does not speak for on that axis. Counts only, split by scan kind (the manifest's ``scan_of`` marks a corpus-made
SIMULATED scan; R-145-36 asks for REAL scans).

``shard`` -> two Opus reads -> ``collect`` (the cheap gold): the real list is captured and replayed by the same chain.
For every table the reader wrote with a merged BODY cell and the grid writer acted on, ONE closed question per emitted
merged cell is put to a reader of the page IMAGE: "how many table rows does this printed cell span?" (an integer; 0 =
no such cell in this table; -1 = cannot judge). That is the whole label: no transcription, no table re-keying, no
quality grade — a few integers per table, the same quantity ``score.span_extent`` computes from the generator's truth
on the synthetic pack (the BRIDGE line of the synthetic report shows which span classes are harmless and which are
not). Two independent reads; a span on which they differ takes a third read; still split = unjudged.

  span class   exact (label = emitted rowspan) / short (label deeper than emitted) / long (label shallower, a label
               of 1 included: the cell is not merged) / phantom (label 0) / unjudged
  table class  HARMFUL if any span is long or phantom (the grid writer copies a label onto rows it does not cover);
               else unjudged if any span is; else short if any is; else exact

THE VETO (one-sided, small-n; thresholds only from the params file): with n judged acted tables,
  TRANSFER UNREAD   n < ``transfer_min_n``
  TRANSFER VETO     harmful >= max(``transfer_veto_min``, ceil(``transfer_veto_share`` x n))
  TRANSFER HOLDS    otherwise (no veto: NOT a proof of transfer — ``power`` prints what an n this small can see)
It is read twice: over REAL scans only (the governing line), and over every scan kind pooled (real, corpus-made
simulated, and pages the manifest does not know); the report names which rung each figure stands on. A veto never turns a synthetic FAIL into anything; it only stops a synthetic PASS from being read as
a statement about real scans.

Units, crops and reads are corpus-derived: they live under ``<run>/local-only/transfer/`` and are never committed
(LANE.09). No model, no network, no database in this module; the two reads are a rater round the controller runs.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from oi433_l17syn import imgstats
from oi433_l17syn import pack as pack_mod
from oi433_l17syn.degrade import SCANNED_TIERS

from km.common.jsonl import jsonl_lines

TRANSFER_KEYS = ("transfer_min_n", "transfer_veto_min", "transfer_veto_share")
DEFAULT_MANIFEST = Path("eval/real/corpus/manifest.json")
CROP_LONG_EDGE = 2000
CROP_MARGIN = 0.06
SPAN_CLASSES = ("exact", "short", "long", "phantom", "unjudged")


def load_params(path: Path | None) -> dict[str, float]:
    if path is None or not path.is_file():
        raise SystemExit("REFUSE: --params <frozen transfer params file> is required")
    p = json.loads(path.read_text(encoding="utf-8"))
    bad = [k for k in TRANSFER_KEYS if k not in p] + [k for k in p if k not in TRANSFER_KEYS]
    if bad:
        raise SystemExit(
            f"REFUSE: transfer params keys must be exactly {list(TRANSFER_KEYS)} (problem: {bad})"
        )
    return {k: float(p[k]) for k in TRANSFER_KEYS}


def scan_kind(manifest: dict[str, dict[str, Any]], sha: str) -> str:
    """``simulated`` (the manifest row names ``scan_of``), ``real`` (a manifest row without it), ``unknown``."""
    row = manifest.get(sha)
    if row is None:
        return "unknown"
    return "simulated" if row.get("scan_of") else "real"


def _manifest(path: Path) -> dict[str, dict[str, Any]]:
    """The corpus manifest (which page is a REAL scan and which a corpus-made simulated one). A manifest that is not
    there is a REFUSAL, never an empty one: every page would read ``unknown`` and the governing REAL-only line would
    silently read no table at all."""
    from oi433_l17.prescreen import load_manifest

    if not path.is_file():
        raise SystemExit(
            f"REFUSE: the corpus manifest {path} is not a file (pass --manifest <checkout>/{DEFAULT_MANIFEST})"
        )
    return load_manifest(path)


# ------------------------------------------------------------------------------------------------- envelope


def envelope(
    pack_rows: list[dict[str, Any]], pages: list[tuple[str, dict[str, float]]]
) -> list[str]:
    """``pages``: (scan kind, image statistics) per real candidate page. Counts only. Two synthetic ranges are read:
    the SCANNED tiers alone (does the page look like the pack's scans?) and every tier, the clean one included (is the
    page anywhere inside what the pack draws?)."""
    kinds = sorted({k for k, _s in pages})
    out = [
        f"L17SYN ENVELOPE candidate pages {len(pages)} "
        + json.dumps(dict(sorted(Counter(k for k, _s in pages).items())), sort_keys=True)
    ]
    for name, syn in (
        ("scanned tiers", [r["image_stats"] for r in pack_rows if r["tier"] in SCANNED_TIERS]),
        ("every tier", [r["image_stats"] for r in pack_rows]),
    ):
        rng = {k: (min(s[k] for s in syn), max(s[k] for s in syn)) for k in imgstats.STAT_KEYS}
        out.append(f"L17SYN ENVELOPE synthetic {name}: pages {len(syn)}")
        for key in imgstats.STAT_KEYS:
            lo, hi = rng[key]
            line = f"L17SYN ENVELOPE {name} {key}: synthetic min/p05/p50/p95/max {imgstats.quantiles([s[key] for s in syn])}"
            for kind in kinds:
                sub = [s[key] for k, s in pages if k == kind]
                line += (
                    f"; {kind} {imgstats.quantiles(sub)} inside the synthetic range "
                    f"{sum(1 for v in sub if lo <= v <= hi)} of {len(sub)}"
                )
            out.append(line)
        for kind in kinds:
            sub = [s for k, s in pages if k == kind]
            inside = sum(
                1 for s in sub if all(rng[k][0] <= s[k] <= rng[k][1] for k in imgstats.STAT_KEYS)
            )
            out.append(
                f"L17SYN ENVELOPE {kind} pages inside the synthetic range of {name} on EVERY axis: {inside} of {len(sub)}"
            )
    return out


def _page_list(path: Path) -> list[tuple[str, int]]:
    out = []
    for i, ln in enumerate(jsonl_lines(path.read_text(encoding="utf-8"))):
        if not ln.strip() or (i == 0 and ln.startswith("sha256")):
            continue
        sha, page = ln.split("\t")[:2]
        out.append((sha, int(page)))
    return out


# ------------------------------------------------------------------------------------------------- shard


def emitted_spans(html: str) -> list[dict[str, Any]]:
    """The emitted merged BODY cells of one table: position, emitted rowspan, text (the label unit's questions)."""
    from bs4 import BeautifulSoup

    from km.evalx.ocr_normalize import _cell_rowspan

    out: list[dict[str, Any]] = []
    trs = BeautifulSoup(html, "html.parser").find_all("tr")
    for i, tr in enumerate(trs):
        if i == 0 or tr.find_parent("thead") is not None:
            continue
        for j, cell in enumerate(tr.find_all(["td", "th"])):
            rs = _cell_rowspan(cell)
            if rs > 1:
                out.append(
                    {
                        # an order number, NOT a position: two cells of one column must not give away the first
                        # one's emitted depth (review r1 m12); "row" and "cell" stay in the unblinded unit only
                        "span_id": f"s{len(out) + 1:02d}",
                        "row": i + 1,
                        "cell": j + 1,
                        "rowspan": rs,
                        "text": cell.get_text(" ", strip=True),
                    }
                )
    return out


def build_units(
    run_root: Path, derived: Path, manifest: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """One unit per table of the real-list run that the reader wrote with a merged body cell AND the grid writer wrote
    as a grid (the switch acted on it). Text-bearing: the caller writes it under local-only/ only."""
    from oi433_l17 import replay as old_replay
    from oi433_l17syn import verdict

    emissions, _rows, _complete = old_replay.load_captures(
        verdict.capture_roots(run_root) or [run_root]
    )
    units = []
    tj = run_root / "local-only" / "replay" / "tables.jsonl"
    for ln in jsonl_lines(tj.read_text(encoding="utf-8")):
        if not ln.strip():
            continue
        t = json.loads(ln)
        if t["stratum"] != "scanned" or not t["merged_body"] or "grid" not in t["keys"]["grid"]:
            continue
        key = (t["sha256"], int(t["page"]))
        els = old_replay.final_dots_elements(emissions[key])
        html = old_replay.table_htmls(els or [])[t["table_index"]]
        units.append(
            {
                "table_id": t["table_id"],
                "sha256": t["sha256"],
                "page": int(t["page"]),
                "table_index": t["table_index"],
                "scan_kind": scan_kind(manifest, t["sha256"]),
                "bbox": t.get("bbox"),
                "image": str(derived / "pages" / t["sha256"] / f"{int(t['page']):04d}.png"),
                "spans": emitted_spans(html),
            }
        )
    return units


def write_crop(unit: dict[str, Any], out: Path) -> bool:
    """The table's region of the page image (a margin around the reader's box), at most ``CROP_LONG_EDGE`` pixels."""
    from PIL import Image

    from km.ingest.dots_geometry import smart_resize

    src = Path(unit["image"])
    if not src.is_file():
        return False
    cap = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = None
    try:
        with Image.open(src) as im:
            im.load()
            w, h = im.size
            box = unit.get("bbox")
            if box and len(box) == 4:
                ch, cw = smart_resize(h, w)
                kx, ky = w / cw, h / ch
                mx, my = CROP_MARGIN * w, CROP_MARGIN * h
                im = im.crop(
                    (
                        max(0, int(box[0] * kx - mx)),
                        max(0, int(box[1] * ky - my)),
                        min(w, int(box[2] * kx + mx)),
                        min(h, int(box[3] * ky + my)),
                    )
                )
            k = CROP_LONG_EDGE / max(im.size)
            if k < 1:
                im = im.resize(
                    (max(1, round(im.width * k)), max(1, round(im.height * k))),
                    Image.Resampling.LANCZOS,
                )
            im.save(out, format="PNG")
    finally:
        Image.MAX_IMAGE_PIXELS = cap
    return True


RUBRIC = """SPAN-EXTENT LABELS (closed schema). You are given table images and, for each, a short list of cells.

For each unit: open the image file named in "crop" with the Read tool. It shows one printed table (with a margin).
For each listed cell ("text" is how a reader transcribed it; the cells are listed in reading order, top to bottom, so
two listed cells with the same text are two different printed cells, in that order) find the printed cell with that
text and answer ONE integer, "rows":
  the number of table rows the PRINTED cell spans from top to bottom. An ordinary cell is 1. A cell merged over the
  three rows beside it is 3. Count the rows of the neighbouring columns the cell stands beside, not the lines of text
  inside it.
  0  = the table in the image has no such cell.
  -1 = you cannot tell (illegible, cut off, or the rows beside it cannot be counted).
Judge the IMAGE only. The listed "rowspan" is NOT shown to you and you must not guess it.
Write one JSON object per line to the output file, exactly: {"table_id": "...", "spans": [{"span_id": "...", "rows": N}]}
One line per unit, every unit, every span, in the given order. No other text. Never copy cell text into the output.
"""


def write_shard(run_root: Path, units: list[dict[str, Any]]) -> dict[str, int]:
    lo = run_root / "local-only" / "transfer"
    (lo / "crops").mkdir(parents=True, exist_ok=True)
    blind = []
    cropped = 0
    for u in units:
        crop = lo / "crops" / f"{u['table_id']}.png"
        if write_crop(u, crop):
            cropped += 1
        blind.append(
            {
                "table_id": u["table_id"],
                "crop": str(crop),
                "spans": [{"span_id": s["span_id"], "text": s["text"]} for s in u["spans"]],
            }
        )
    (lo / "units.jsonl").write_text(
        "".join(json.dumps(u, ensure_ascii=False, sort_keys=True) + "\n" for u in units),
        encoding="utf-8",
    )
    (lo / "units-blind.jsonl").write_text(
        "".join(json.dumps(u, ensure_ascii=False, sort_keys=True) + "\n" for u in blind),
        encoding="utf-8",
    )
    for k in (1, 2, 3):
        (lo / f"prompt-read{k}.txt").write_text(
            RUBRIC + f"\nUNITS: {lo / 'units-blind.jsonl'}\nOUTPUT: {lo / f'read{k}.jsonl'}\n",
            encoding="utf-8",
        )
    return {
        "units": len(units),
        "spans": sum(len(u["spans"]) for u in units),
        "crops_written": cropped,
        **{f"units_{k}": n for k, n in sorted(Counter(u["scan_kind"] for u in units).items())},
    }


# ------------------------------------------------------------------------------------------------- collect


def span_class(emitted: int, label: int | None) -> str:
    if label is None or label < 0:
        return "unjudged"
    if label == 0:
        return "phantom"
    if label == emitted:
        return "exact"
    return "short" if label > emitted else "long"


def table_class(classes: list[str]) -> str:
    if any(c in ("long", "phantom") for c in classes):
        return "harmful"
    if any(c == "unjudged" for c in classes):
        return "unjudged"
    return "short" if any(c == "short" for c in classes) else "exact"


def settle(
    reads: list[dict[tuple[str, str], int]], key: tuple[str, str]
) -> tuple[int | None, bool]:
    """(the settled label or None, the first two reads agreed). Two equal reads settle; else the majority of three."""
    vals = [r[key] for r in reads if key in r]
    if len(vals) >= 2 and vals[0] == vals[1]:
        return vals[0], True
    if len(vals) >= 3:
        top, n = Counter(vals).most_common(1)[0]
        return (top if n >= 2 else None), False
    return None, False


def load_read(path: Path) -> dict[tuple[str, str], int]:
    out: dict[tuple[str, str], int] = {}
    for ln in jsonl_lines(path.read_text(encoding="utf-8")):
        if ln.strip():
            r = json.loads(ln)
            for s in r["spans"]:
                out[(r["table_id"], s["span_id"])] = int(s["rows"])
    return out


def veto(n: int, harmful: int, params: dict[str, float]) -> str:
    if n < params["transfer_min_n"]:
        return "TRANSFER UNREAD"
    k = max(int(params["transfer_veto_min"]), math.ceil(params["transfer_veto_share"] * n))
    return "TRANSFER VETO" if harmful >= k else "TRANSFER HOLDS"


def collect(
    units: list[dict[str, Any]], reads: list[dict[tuple[str, str], int]], params: dict[str, float]
) -> list[str]:
    spans = agree = 0
    span_tally: Counter[str] = Counter()
    tables: list[tuple[str, str]] = []
    for u in units:
        classes = []
        for s in u["spans"]:
            label, agreed = settle(reads, (u["table_id"], s["span_id"]))
            spans += 1
            agree += agreed
            c = span_class(int(s["rowspan"]), label)
            span_tally[c] += 1
            classes.append(c)
        tables.append((u["scan_kind"], table_class(classes)))
    out = [
        f"L17SYN TRANSFER units {len(units)}, spans {spans}; the first two reads agree on {agree} of {spans} spans",
        "L17SYN TRANSFER span classes "
        + json.dumps({k: span_tally.get(k, 0) for k in SPAN_CLASSES}, sort_keys=True),
    ]
    for name, pick in (
        ("REAL scans only", ("real",)),
        ("every scan kind pooled (real, simulated, unknown)", ("real", "simulated", "unknown")),
    ):
        sub = [c for k, c in tables if k in pick]
        judged = [c for c in sub if c != "unjudged"]
        harmful = sum(1 for c in judged if c == "harmful")
        out.append(
            f"L17SYN TRANSFER {name}: tables {len(sub)}, judged {len(judged)}, classes "
            + json.dumps(dict(sorted(Counter(sub).items())), sort_keys=True)
            + f": harmful {harmful} of {len(judged)} -> {veto(len(judged), harmful, params)}"
        )
    return out


# ------------------------------------------------------------------------------------------------- power


def _binom_tail(n: int, k: int, p: float) -> float:
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1))


def power_lines(params: dict[str, float]) -> list[str]:
    out = [
        "L17SYN TRANSFER POWER the veto rule by exact binomial; params "
        + json.dumps(params, sort_keys=True)
    ]
    for n in (3, 5, 7, 10, 15, 20, 30, 40):
        if n < params["transfer_min_n"]:
            out.append(f"L17SYN TRANSFER POWER n {n}: UNREAD (under the minimum)")
            continue
        k = max(int(params["transfer_veto_min"]), math.ceil(params["transfer_veto_share"] * n))
        out.append(
            f"L17SYN TRANSFER POWER n {n}: veto at harmful >= {k}; P(veto) at true harmful share "
            + ", ".join(
                f"{p}: {_binom_tail(n, k, p):.3f}"
                for p in (0.02, 0.05, 0.08, 0.2, 0.3, 0.4, 0.5, 0.6)
            )
        )
    return out


# ------------------------------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi433_l17syn.transfer", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("envelope")
    e.add_argument("--pack-root", required=True, type=Path)
    e.add_argument("--page-list", required=True, type=Path, action="append")
    e.add_argument("--derived-root", required=True, type=Path)
    e.add_argument("--manifest", required=True, type=Path)
    s = sub.add_parser("shard")
    s.add_argument("--run-root", required=True, type=Path)
    s.add_argument("--derived-root", required=True, type=Path)
    s.add_argument("--manifest", required=True, type=Path)
    c = sub.add_parser("collect")
    c.add_argument("--run-root", required=True, type=Path)
    c.add_argument("--read", required=True, type=Path, action="append")
    c.add_argument("--params", type=Path, default=None)
    p = sub.add_parser("power")
    p.add_argument("--params", type=Path, default=None)
    a = ap.parse_args(argv)
    if a.cmd == "power":
        print("\n".join(power_lines(load_params(a.params))))
        return 0
    if a.cmd == "envelope":
        man = _manifest(a.manifest)
        pages = []
        missing = 0
        for lst in a.page_list:
            for sha, page in _page_list(lst):
                f = a.derived_root / "pages" / sha / f"{page:04d}.png"
                if not f.is_file():
                    missing += 1
                    continue
                pages.append((scan_kind(man, sha), imgstats.stats(f)))
        lines = envelope(list(pack_mod.load_truth(a.pack_root).values()), pages)
        print("\n".join(lines + [f"L17SYN ENVELOPE page images missing {missing}"]))
        return 0
    if a.cmd == "shard":
        units = build_units(a.run_root, a.derived_root, _manifest(a.manifest))
        print("L17SYN TRANSFER SHARD " + json.dumps(write_shard(a.run_root, units), sort_keys=True))
        return 0
    params = load_params(a.params)
    lo = a.run_root / "local-only" / "transfer"
    units = [
        json.loads(ln)
        for ln in jsonl_lines((lo / "units.jsonl").read_text(encoding="utf-8"))
        if ln.strip()
    ]
    print("\n".join(collect(units, [load_read(r) for r in a.read], params)))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
