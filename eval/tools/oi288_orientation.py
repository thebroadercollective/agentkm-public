#!/usr/bin/env python3
"""OI-288 orientation table — the page-level label the 1b pack builder joins on.

Owner ruling S72 #1 (Option A): the misoriented synthetic scan pages are KEPT and
LABELLED rather than regenerated. This module turns the session-71 investigation's
`flips.json` (the 54 pages whose severe-tier render fell back to
`_severe_fallback_pipeline`, whose `Geometric(randomize=1)` re-drew `fliplr`/`flipud`)
into a deterministic `orientation.jsonl`, and exposes `orientation_for()` — what a pack
builder calls per page to fill an `orientation` column.

Facts this module is built on, all from `flips.json` (see
`eval/reports/session-71/e6/investigations/oi288-flip-stage.md`):

- 54 rows, every one `tier == "severe"`; 42 misoriented, 12 upright by luck.
- The orientation is fully determined by the two flip bits augraphy drew:
  `(1, 1) -> rot180`, `(1, 0) -> mirror_lr`, `(0, 1) -> mirror_ud`, `(0, 0) -> upright`.
  This module DERIVES the label from the bits and cross-checks it against the
  `orientation` the investigation recorded, so a disagreement is a refusal, not a
  silent relabel.
- 50 of the 54 rows are corpus-prep scan-converted pages and carry the rendered
  document's `sha256` (15 documents). The other 4 are `sp-s*` renders under
  `eval/synthetic-run/render/` (gitignored, but present in the main checkout and carried
  in the promoted run manifest); `flips.json` left their sha null as a tabulation
  artefact. `--hash-unkeyed` fills them from `geom.json`'s recorded sha, cross-checked
  against the file's own hash when the file is there. All four are `rot180`, so a table
  built WITHOUT them silently answered `upright` for four flipped pages — round-1 review
  M1. `build_table` now refuses a keyless row outright.

Answers are `(orientation, source)`, never a bare label: the `upright` default only
holds for a document the scan EXAMINED. See `orientation_for`.

Usage (a repo tool; not part of the shipped `km` package):

    python eval/tools/oi288_orientation.py --out eval/reports/session-72/e6/lanes/orientation.jsonl
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
INVESTIGATION = REPO_ROOT / "eval" / "reports" / "session-71" / "e6" / "investigations"
FLIPS_JSON = INVESTIGATION / "flips.json"
#: The investigation's page scan: 1,017 pages over 100 documents, every row sha-keyed.
#: It defines the EXAMINED UNIVERSE — the documents whose geometry was actually read.
GEOM_JSON = INVESTIGATION / "geom.json"
DEFAULT_OUT = REPO_ROOT / "eval" / "reports" / "session-72" / "e6" / "lanes" / "orientation.jsonl"
#: The committed OI-288 option-B regen record (W8-5 lane G): `old_sha256 -> new_sha256` for the
#: 17 renders the promotion `c6e666c5` installed over their original paths. See
#: `oi288_regenerations`.
REGEN_RECORD = (
    REPO_ROOT / "eval" / "reports" / "session-104" / "lane-g" / "regen" / "regen-record.json"
)

#: The four labels a page can carry.
ORIENTATIONS = ("upright", "rot180", "mirror_lr", "mirror_ud")

UPRIGHT = "upright"

#: Where an answer came from (round-1 review M1). `replay` = this page is in the flip
#: table; `by_construction` = the page belongs to an EXAMINED document and the scan found
#: no flip on it, so upright follows from the generator argument; `unexamined` = nobody
#: looked at this document — the answer is `None`, never a silent `upright`.
SOURCES = ("replay", "by_construction", "unexamined")

#: Emitted row keys, in order.
COLUMNS = ("sha256", "page", "orientation", "fliplr", "flipud", "tier", "basename", "path")


class OrientationError(RuntimeError):
    """The table could not be built from the recorded evidence."""


def orientation_from_flips(fliplr: int, flipud: int) -> str:
    """The label implied by augraphy's two coin flips."""
    if fliplr not in (0, 1) or flipud not in (0, 1):
        raise OrientationError(f"flip bits must be 0/1, got fliplr={fliplr!r} flipud={flipud!r}")
    if fliplr and flipud:
        return "rot180"  # a horizontal AND a vertical mirror is a 180° rotation
    if fliplr:
        return "mirror_lr"
    if flipud:
        return "mirror_ud"
    return UPRIGHT


def load_flips(path: Path | str = FLIPS_JSON) -> list[dict]:
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise OrientationError(f"{path}: expected a non-empty list of flip records")
    return rows


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


@lru_cache(maxsize=4)
def oi288_regenerations(path: Path | str = REGEN_RECORD) -> dict[str, tuple[str, str]]:
    """`old sha256 -> (new sha256, output stem)` from the COMMITTED OI-288 regen record.

    The W8-5 corpus promotion (`c6e666c5`, R-104 context) installed 17 regenerated renders
    OVER the paths this table's examined renders lived at, archiving the originals. The
    table still describes the ORIGINAL bytes (by sha); the record is the content-addressed
    proof that a path now holding different bytes holds exactly the recorded successor of
    the examined file, not an unrelated one. An absent record answers `{}` — no
    supersession is then known and a mismatch stays a refusal.
    """
    p = Path(path)
    if not p.is_file():
        return {}
    out: dict[str, tuple[str, str]] = {}
    for d in json.loads(p.read_text(encoding="utf-8"))["documents"]:
        out[d["old_sha256"]] = (d["new_sha256"], Path(d["output_filename"]).stem)
    return out


def _fill_sha(basename: str, path: str | None, *, geom_path: Path | str = GEOM_JSON) -> str | None:
    """The sha for a keyless flip row: the recorded one from `geom.json`, cross-checked
    against the file's own hash when the file is present locally.

    Recorded evidence is preferred over the filesystem so the table reproduces in a
    checkout where the (gitignored) render tree is absent; a disagreement between the
    two is a refusal, because one of them is then describing a different file — UNLESS
    the committed OI-288 regen record names exactly that pair (recorded sha -> the file's
    sha, same basename): the path then holds the recorded regeneration of the examined
    render, and the table keeps describing the original, whose sha it already carries.
    """
    recorded = geom_sha_by_basename(geom_path).get(basename)
    hashed = _sha256_file(Path(path)) if path and Path(path).is_file() else None
    if recorded and hashed and recorded != hashed:
        if oi288_regenerations().get(recorded) != (hashed, basename):
            raise OrientationError(
                f"{basename}: geometry scan records {recorded} but {path} hashes to {hashed}"
            )
    return recorded or hashed


@lru_cache(maxsize=4)
def geom_sha_by_basename(path: Path | str = GEOM_JSON) -> dict[str, str]:
    """`basename -> sha256` from the investigation's page scan.

    `flips.json` left four `sp-s*` rows keyless, but `geom.json` — the scan those flips
    were tabulated FROM — carries a sha on all 1,017 of its rows, so the null is a
    tabulation artefact, not missing evidence.
    """
    out: dict[str, str] = {}
    for rec in json.loads(Path(path).read_text(encoding="utf-8")):
        sha = rec.get("sha256")
        basename = rec.get("basename")
        if not sha or not basename:
            continue
        prior = out.setdefault(basename, sha)
        if prior != sha:
            raise OrientationError(f"{basename}: two shas in the geometry scan ({prior}, {sha})")
    return out


def build_rows(flips: list[dict], *, hash_unkeyed: bool = False) -> list[dict]:
    """`flips.json` records -> the emitted rows, sorted deterministically.

    Sort key is `(sha256 or "", basename, page)`: stable, and independent of the input
    file's order.
    """
    rows: list[dict] = []
    seen: set[tuple[str | None, str, int]] = set()
    for rec in flips:
        try:
            page = int(rec["page"])
            fliplr = int(rec["fliplr"])
            flipud = int(rec["flipud"])
            basename = str(rec["basename"])
            tier = str(rec["tier"])
        except (KeyError, TypeError, ValueError) as exc:
            raise OrientationError(f"malformed flip record {rec!r}: {exc}") from exc
        derived = orientation_from_flips(fliplr, flipud)
        recorded = rec.get("orientation")
        if recorded is not None and recorded != derived:
            raise OrientationError(
                f"{basename} p{page}: recorded orientation {recorded!r} disagrees with the "
                f"label implied by fliplr={fliplr} flipud={flipud} ({derived!r})"
            )
        sha = rec.get("sha256") or None
        path = rec.get("path")
        if sha is None and hash_unkeyed:
            sha = _fill_sha(basename, path)
        key = (sha, basename, page)
        if key in seen:
            raise OrientationError(f"duplicate page record: {key}")
        seen.add(key)
        rows.append(
            {
                "sha256": sha,
                "page": page,
                "orientation": derived,
                "fliplr": fliplr,
                "flipud": flipud,
                "tier": tier,
                "basename": basename,
                "path": path,
            }
        )
    rows.sort(key=lambda r: (r["sha256"] or "", r["basename"], r["page"]))
    return rows


def rows_to_jsonl(rows: list[dict]) -> str:
    return "".join(
        json.dumps({k: r[k] for k in COLUMNS}, ensure_ascii=False, sort_keys=False) + "\n"
        for r in rows
    )


def write_jsonl(rows: list[dict], out: Path | str) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(rows_to_jsonl(rows), encoding="utf-8")
    return out


def build_table(flips: list[dict], *, hash_unkeyed: bool = False) -> dict[tuple[str, int], str]:
    """`(sha256, page) -> orientation`.

    A row without a sha256 is a **refusal**, not a dropped row (round-1 review M1):
    silently dropping the four `sp-s*` rows made `orientation_for` answer `upright` for
    four pages that are `rot180` and whose shas a pack builder does hold.
    """
    rows = build_rows(flips, hash_unkeyed=hash_unkeyed)
    keyless = [f"{r['basename']} p{r['page']}" for r in rows if not r["sha256"]]
    if keyless:
        raise OrientationError(
            f"{len(keyless)} row(s) carry no sha256 ({', '.join(keyless)}) — build the "
            "table with hash_unkeyed=True (CLI --hash-unkeyed); a keyless row would "
            "silently answer 'upright' for a page that may be flipped"
        )
    return {(r["sha256"], r["page"]): r["orientation"] for r in rows}


@lru_cache(maxsize=4)
def _default_table(path: str) -> dict[tuple[str, int], str]:
    return build_table(load_flips(path), hash_unkeyed=True)


@lru_cache(maxsize=4)
def examined_pages(path: Path | str = GEOM_JSON) -> dict[str, int]:
    """`sha256 -> number of pages the scan read for that document`.

    Round-2 review r3: the scan enumerated every page of every document it examined, so
    a page number outside `1..n` for an examined document is a CALLER bug, not a data
    gap — and answering it `upright` would be a confident label for a page that does not
    exist.
    """
    counts: collections.Counter[str] = collections.Counter()
    for rec in json.loads(Path(path).read_text(encoding="utf-8")):
        sha = rec.get("sha256")
        if sha:
            counts[sha] += 1
    if not counts:
        raise OrientationError(f"{path}: no sha256 in the geometry scan")
    return dict(counts)


@lru_cache(maxsize=4)
def examined_sha256s(path: Path | str = GEOM_JSON) -> frozenset[str]:
    """The document shas the investigation's page scan actually covered (100 documents).

    Outside this set nothing was measured, so no orientation can be asserted.
    """
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    shas = {r.get("sha256") for r in rows if r.get("sha256")}
    if not shas:
        raise OrientationError(f"{path}: no sha256 in the geometry scan")
    return frozenset(shas)


#: Module-level convenience view of the examined universe (round-1 review M1 item 3).
EXAMINED_SHA256S: frozenset[str] = examined_sha256s()


def orientation_for(
    sha256: str,
    page: int,
    table: dict[tuple[str, int], str] | None = None,
    *,
    flips_path: Path | str = FLIPS_JSON,
    examined: frozenset[str] | None = None,
    pages: dict[str, int] | None = None,
) -> tuple[str | None, str]:
    """`(orientation, source)` for one page — the pack builder's two columns.

    - `(label, "replay")` — the page is in the flip table, the label is the replayed
      geometry.
    - `("upright", "by_construction")` — the document WAS examined and this page carries
      no flip record; `_severe_fallback_pipeline` is the only producer of a flip and the
      scan covered every page of this document, so upright follows.
    - `(None, "unexamined")` — nobody looked at this document. A page rendered after the
      `randomize=0` commit belongs here too, and its truth is the renderer's own
      `degrade_fallback_pages`, not this table. Never answered `upright`.

    For an EXAMINED document a page outside `1..n` raises (round-2 review r3): the scan
    read every page of it, so a nonexistent page is a caller bug, and `by_construction`
    would be a confident label for a page that does not exist. Page counts for an
    UNexamined document are unknown, so `unexamined` is returned without a bound.
    """
    if table is None:
        table = _default_table(str(flips_path))
    if examined is None:
        examined = EXAMINED_SHA256S
    hit = table.get((sha256, int(page)))
    if hit is not None:
        return hit, "replay"
    if sha256 in examined:
        if pages is None:
            pages = examined_pages()
        n = pages.get(sha256)
        if n is not None and not 1 <= int(page) <= n:
            raise OrientationError(
                f"{sha256[:12]} has {n} page(s); page {page} does not exist — the scan "
                "read every page of this document, so this is a caller bug"
            )
        return UPRIGHT, "by_construction"
    return None, "unexamined"


def summarise(rows: list[dict]) -> dict[str, object]:
    by_orientation = collections.Counter(r["orientation"] for r in rows)
    return {
        "pages": len(rows),
        "misoriented": sum(1 for r in rows if r["orientation"] != UPRIGHT),
        "by_orientation": {k: by_orientation[k] for k in ORIENTATIONS if by_orientation[k]},
        "documents_with_sha256": len({r["sha256"] for r in rows if r["sha256"]}),
        "rows_without_sha256": sum(1 for r in rows if not r["sha256"]),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--flips", type=Path, default=FLIPS_JSON)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument(
        "--hash-unkeyed",
        action="store_true",
        help="fill sha256 for the keyless sp-s* rows from geom.json (cross-checked against "
        "the file hash when the render tree is present) — required for a usable table",
    )
    args = ap.parse_args(argv)

    rows = build_rows(load_flips(args.flips), hash_unkeyed=args.hash_unkeyed)
    write_jsonl(rows, args.out)
    print(json.dumps(summarise(rows), indent=2))
    print(f"-> {args.out}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
