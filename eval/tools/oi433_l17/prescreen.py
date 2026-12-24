"""OI-433 L17 kit item (1): the MODEL-FREE pre-screen (session 142, lane s142-l17kit; card
eval/reports/session-142/lanes/l17kit/L17-CARD.txt; Fable FULL design review r1 MAJOR-2 (a); D-120 / D-137 / D-151;
owner ruling R-142-167: any language).

    python eval/tools/oi433_l17/prescreen.py --run-root <dir> [--pagetext-root /srv/km/derived/pagetext]
        [--manifest eval/real/corpus/manifest.json] [--expect-key <l17-prescreen-key.tsv>]

What it is. The legacy-slide FINGERPRINT over stored dots-route PageText markdown — a PORT of the design review's probe
p6 (``scratchpad oi433/p6.py``), rule unchanged: a GFM pipe table (a run of >= 2 pipe lines) with >= 3 non-separator
rows is a fingerprint table when its header row's last cell is set, at least one later row of the header's width has its
first cell set and its LAST cell empty (what the legacy writer leaves when a covered row's cells slide left), and at
least one later row of that width is full. It PICKS WHICH PAGES ARE CAPTURED; it is never the population key (the key is
read off the captured emission: a Table element with a rowspan > 1 cell). Its precision is low (n = 7 in the review).

Outputs (fixed order, pre-registered — the order is (sha256, page) ascending, the list's sha256 is the anchor):
* ``<run-root>/local-only/prescreen/population.tsv``   the fingerprint pages: sha256 TAB page TAB fingerprint_tables
* ``<run-root>/local-only/prescreen/widening.tsv``     THE WIDENING RULE's list: every OTHER dots-route page whose stored
  markdown holds a pipe table, ordered by the page's rank within its document, then (sha256, page) (MINOR-9). The rule (card, language-neutral, fixed before the
  capture; D-190): capture the widening pages IN THIS ORDER in blocks of ``WIDENING_BLOCK``, re-count after each block;
  the widening continues until the KEY counts reach the stop AND the preflight reads >= 0.95, or the list is exhausted
  (``verdict.py preflight``); exhausted with a key floor or the preflight unmet -> NO READING, declared before any rater
  dispatch. ``--emit-block K`` writes block K's page list (``widening-block-KK.tsv``) for its own L-433 capture root.
* ``<run-root>/prescreen-counts.json``                 COUNTS ONLY + each list's sha256 + the per-language split
  (report-only, R-142-167) — safe to commit. No page text, no file names beyond the sha256 ids in the local-only lists.

The ids (sha256 + page) are held local-only like the review's key file (D-137), never on the card. ``--expect-key``
compares the population list row for row with an existing key (the review's 73 pages / 33 documents / 76 tables): a
difference is REPORTED as drift (exit 1), never silently re-derived. Read-only over the PageText store; no model, no
network, no database.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

DEFAULT_PAGETEXT_ROOT = Path("/srv/km/derived/pagetext")
#: The page renders the capture reads (``<pages>/<sha>/<NNNN>.png``) — counted per list, the C2 pre-capture item check.
DEFAULT_PAGES_ROOT = Path("/srv/km/derived/pages")
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_MANIFEST = REPO_ROOT / "eval" / "real" / "corpus" / "manifest.json"
#: The widening rule's block size [P:] (frozen in the PREREG): pages captured between two floor re-counts.
WIDENING_BLOCK = 25

# ---- the p6 rule, verbatim (only the file walk moved behind a seam) ----
_ROW = re.compile(r"^\s*\|.*\|\s*$")
_SEP = re.compile(r"^\s*\|(\s*:?-{3,}:?\s*\|)+\s*$")


def pipe_tables(md: str) -> list[list[str]]:
    """Runs of >= 2 consecutive pipe lines (p6 ``tables``)."""
    cur: list[str] = []
    out: list[list[str]] = []
    for ln in md.split("\n"):
        if _ROW.match(ln):
            cur.append(ln)
        else:
            if len(cur) >= 2:
                out.append(cur)
            cur = []
    if len(cur) >= 2:
        out.append(cur)
    return out


def cells(ln: str) -> list[str]:
    """p6 ``cells``: split on unescaped pipes, drop the outer two."""
    return [x.strip() for x in re.split(r"(?<!\\)\|", ln.strip())[1:-1]]


def table_fingerprint(table: list[str]) -> tuple[bool, int]:
    """(is a legacy-slide fingerprint table, its count of slid rows) — p6's rule."""
    rows = [cells(ln) for ln in table if not _SEP.match(ln)]
    if len(rows) < 3:
        return False, 0
    w = len(rows[0])
    slid = [r for r in rows[1:] if len(r) == w and r[-1] == "" and r[0] != ""]
    full = [r for r in rows[1:] if len(r) == w and r[-1] != ""]
    return bool(rows[0][-1] != "" and slid and full), len(slid)


def iter_pagetexts(root: Path) -> Iterator[tuple[str, int, dict[str, Any] | None]]:
    """(sha256, page, parsed PageText or None if unreadable) for every ``<root>/<sha>/<NNNN>.json``, sorted."""
    for d in sorted(os.scandir(root), key=lambda e: e.name):
        if not d.is_dir():
            continue
        for f in sorted(os.scandir(d.path), key=lambda e: e.name):
            if not f.name.endswith(".json"):
                continue
            try:
                page = int(f.name[: -len(".json")])
            except ValueError:
                continue
            try:
                with open(f.path, encoding="utf-8") as fh:
                    pt = json.load(fh)
            except (OSError, json.JSONDecodeError):
                yield d.name, page, None
                continue
            yield d.name, page, pt if isinstance(pt, dict) else None


def census(pages: Iterable[tuple[str, int, dict[str, Any] | None]]) -> dict[str, Any]:
    """The pre-screen over a PageText walk: counts + the population and widening lists (fixed order)."""
    c: collections.Counter[str] = collections.Counter()
    population: list[tuple[str, int, int]] = []
    widening: list[tuple[str, int]] = []
    for sha, page, pt in pages:
        if pt is None:
            c["unreadable"] += 1
            continue
        route = pt.get("hybrid_route")
        c["pages"] += 1
        c[f"route:{route}"] += 1
        if route != "dots":
            continue
        ts = pipe_tables(pt.get("markdown") or "")
        if not ts:
            continue
        c["dots_table_pages"] += 1
        c["dots_tables"] += len(ts)
        n_fp = 0
        for t in ts:
            hit, n_slid = table_fingerprint(t)
            if hit:
                n_fp += 1
                c["dots_tables_slide_fingerprint"] += 1
                c["slide_tables_ge6_slid_rows"] += n_slid >= 6
        if n_fp:
            c["dots_pages_slide_fingerprint"] += 1
            population.append((sha, page, n_fp))
        else:
            widening.append((sha, page))
    population.sort()
    widening = widening_order(widening)
    return {
        "counts": dict(sorted(c.items())),
        "documents_slide_fingerprint": len({s for s, _, _ in population}),
        "population": population,
        "widening": widening,
    }


def widening_order(pages: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """MINOR-9: the widening order — by the page's RANK within its document (every document's first table page, then
    every second, ...), then sha256, then page — so a block spreads over documents instead of draining one."""
    by_doc: dict[str, list[int]] = collections.defaultdict(list)
    for s, p in pages:
        by_doc[s].append(p)
    ranked = [(rank, s, p) for s, ps in by_doc.items() for rank, p in enumerate(sorted(ps))]
    return [(s, p) for _rank, s, p in sorted(ranked)]


def tables_per_document(population: list[tuple[str, int, int]]) -> dict[str, int]:
    """MINOR-9, REPORT-ONLY: how many documents hold k fingerprint tables (no ids)."""
    per: collections.Counter[str] = collections.Counter()
    for s, _p, n in population:
        per[s] += n
    return {str(k): v for k, v in sorted(collections.Counter(per.values()).items())}


def population_tsv(population: list[tuple[str, int, int]]) -> str:
    return "sha256\tpage\tfingerprint_tables\n" + "".join(
        f"{s}\t{p}\t{n}\n" for s, p, n in population
    )


def widening_tsv(widening: list[tuple[str, int]]) -> str:
    return "sha256\tpage\n" + "".join(f"{s}\t{p}\n" for s, p in widening)


def read_key(path: Path) -> list[tuple[str, int, int]]:
    rows = []
    for i, ln in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if i == 0 or not ln.strip():
            continue
        s, p, n = ln.split("\t")[:3]
        rows.append((s, int(p), int(n)))
    return sorted(rows)


def key_drift(population: list[tuple[str, int, int]], key: list[tuple[str, int, int]]) -> dict:
    a, b = set(population), set(key)
    return {"only_in_store": len(a - b), "only_in_key": len(b - a), "equal": a == b}


def language_of(manifest_rows: dict[str, dict[str, Any]], sha: str) -> str:
    """The per-language report label (R-142-167, REPORT-ONLY): the manifest language, else ``projected-<x>`` from
    language_projected, else ``und`` (the oi433b lane's census labels)."""
    row = manifest_rows.get(sha) or {}
    lang = row.get("language")
    if lang and lang != "und":
        return str(lang)
    proj = row.get("language_projected")
    if proj and proj != "und":
        return f"projected-{proj}"
    return "und"


def load_manifest(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        r["sha256"]: r for r in data.get("files", []) if isinstance(r, dict) and r.get("sha256")
    }


def per_language(
    population: list[tuple[str, int, int]], manifest_rows: dict[str, dict[str, Any]]
) -> dict[str, dict[str, int]]:
    docs: dict[str, set[str]] = collections.defaultdict(set)
    tables: collections.Counter[str] = collections.Counter()
    for s, _p, n in population:
        lab = language_of(manifest_rows, s)
        docs[lab].add(s)
        tables[lab] += n
    return {k: {"documents": len(docs[k]), "fingerprint_tables": tables[k]} for k in sorted(docs)}


def render_path(pages_root: Path, sha: str, page: int) -> Path:
    return pages_root / sha / f"{page:04d}.png"


def _sha_text(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def run(
    run_root: Path,
    pagetext_root: Path,
    manifest: Path | None,
    expect_key: Path | None = None,
    pages_root: Path | None = None,
) -> tuple[dict[str, Any], int]:
    res = census(iter_pagetexts(pagetext_root))
    pop_t, wid_t = population_tsv(res["population"]), widening_tsv(res["widening"])
    lo = run_root / "local-only" / "prescreen"
    lo.mkdir(parents=True, exist_ok=True)
    (lo / "population.tsv").write_text(pop_t, encoding="utf-8")
    (lo / "widening.tsv").write_text(wid_t, encoding="utf-8")
    mrows = load_manifest(manifest) if manifest and manifest.is_file() else {}
    pop_docs = {s for s, _, _ in res["population"]}
    out: dict[str, Any] = {
        "instrument": "oi433_l17.prescreen (p6 rule port)",
        "pagetext_root": str(pagetext_root),
        "counts": res["counts"],
        "population_pages": len(res["population"]),
        "population_documents": res["documents_slide_fingerprint"],
        "population_tables": sum(n for _, _, n in res["population"]),
        "population_tsv_sha256": _sha_text(pop_t),
        "widening_pages": len(res["widening"]),
        "widening_documents": len({s for s, _ in res["widening"]}),
        "widening_tsv_sha256": _sha_text(wid_t),
        "widening_block": WIDENING_BLOCK,
        "order": "(sha256, page) ascending; population first, then widening in blocks",
        "manifest_rows_matched": sum(1 for s in pop_docs if s in mrows),
        "per_language_report_only": per_language(res["population"], mrows),
        "documents_by_fingerprint_tables_report_only": tables_per_document(res["population"]),
    }
    if pages_root is not None:
        out["renders_present"] = {
            "population": sum(
                1 for s, p, _ in res["population"] if render_path(pages_root, s, p).is_file()
            ),
            "widening": sum(
                1 for s, p in res["widening"] if render_path(pages_root, s, p).is_file()
            ),
        }
    rc = 0
    if expect_key is not None:
        drift = key_drift(res["population"], read_key(expect_key))
        out["expect_key"] = {
            "path_sha256": _sha_text(expect_key.read_text(encoding="utf-8")),
            **drift,
        }
        rc = 0 if drift["equal"] else 1
    (run_root / "prescreen-counts.json").write_text(
        json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return out, rc


def widening_block(run_root: Path, k: int) -> Path:
    """THE WIDENING RULE's k-th block (1-based): widening pages [(k-1) x WIDENING_BLOCK, k x WIDENING_BLOCK) in the list's
    order, as an L-433 page list under local-only/ (one capture root per block)."""
    lo = run_root / "local-only" / "prescreen"
    lines = (lo / "widening.tsv").read_text(encoding="utf-8").splitlines()
    head, rows = lines[0], lines[1:]
    part = rows[(k - 1) * WIDENING_BLOCK : k * WIDENING_BLOCK]
    if k < 1 or not part:
        raise SystemExit(f"REFUSE: widening block {k} is empty ({len(rows)} pages in the list)")
    dest = lo / f"widening-block-{k:02d}.tsv"
    dest.write_text(head + "\n" + "\n".join(part) + "\n", encoding="utf-8")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--run-root", required=True, type=Path)
    ap.add_argument("--pagetext-root", type=Path, default=DEFAULT_PAGETEXT_ROOT)
    ap.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    ap.add_argument("--expect-key", type=Path, default=None)
    ap.add_argument("--pages-root", type=Path, default=DEFAULT_PAGES_ROOT)
    ap.add_argument(
        "--emit-block",
        type=int,
        default=None,
        help="write widening block K's page list (no store scan)",
    )
    a = ap.parse_args(argv)
    run_root = a.run_root.resolve()
    if a.emit_block is not None:
        dest = widening_block(run_root, a.emit_block)
        n = len(dest.read_text(encoding="utf-8").splitlines()) - 1
        print(
            f"WIDENING-BLOCK {a.emit_block} pages {n} sha256 {_sha_text(dest.read_text(encoding='utf-8'))}"
        )
        return 0
    if not a.pagetext_root.is_dir():
        print(f"REFUSE: no PageText store at {a.pagetext_root}", file=sys.stderr)
        return 2
    out, rc = run(
        run_root,
        a.pagetext_root,
        a.manifest,
        a.expect_key,
        a.pages_root if a.pages_root.is_dir() else None,
    )
    summary = {k: out[k] for k in ("population_pages", "population_documents", "population_tables")}
    summary.update(
        widening_pages=out["widening_pages"],
        dots_route_pages=out["counts"].get("route:dots", 0),
        dots_table_pages=out["counts"].get("dots_table_pages", 0),
        dots_tables=out["counts"].get("dots_tables", 0),
    )
    print("PRESCREEN " + json.dumps(summary, sort_keys=True))
    if "renders_present" in out:
        print("PRESCREEN-RENDERS " + json.dumps(out["renders_present"], sort_keys=True))
    if "expect_key" in out:
        print("PRESCREEN-KEY " + json.dumps(out["expect_key"], sort_keys=True))
    return rc


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
