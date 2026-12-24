"""OI-608 (d): the BLIND rater batches over an L-608 run root (plan OI608WIRE section 3d, r4).

    PYTHONPATH=$PWD/src python eval/tools/oi608/build_blind.py --run-root <L-608 run root> \
        [--blind-parent <dir>] [--key-parent <dir>] [--derived-root /srv/km/derived]

A fork of the session-122 figure-cut-eval/blind_build.py construction, with the r2 MINOR-1 / NIT-5 / MINOR-4 changes:
  * the rated items (every rule in eval/tools/oi608/heldout_common.py, shared with the scorer): every H1 SCORED item (r1
    if it ended length, else r2); every H2 length answer that survives the G-side document cap (5 per document, the
    excess dropped H2-first by random.Random(608)); every EFFECT-pass answer with text (report-only); K1 = the E-final
    STORED transcriptions of the pack's 10 K1 figures; K2 = 5 synthetic loops (the session-122 recipe) over parsed H2
    cut answers drawn by random.Random(6082);
  * every rater text is in the stage's STORED form (the transcription half after parse + normalize_typography; the
    normalized raw body when the parse failed) — K1's stored text is that form already, so no format cue separates sets;
  * opaque ids from a per-run NONCE (secrets), and an opaque IMAGE COPY per item: a PIL re-save of the decoded pixels with
    every ancillary chunk dropped and a per-run nonce tEXt chunk, so neither the path nor a hash maps a copy to the pack;
  * batches of at most 8 rows, no two rows of one image in a batch, rows carrying ONLY {id, image_path, text_path}.
Session-125 r1 review MAJOR-2: the BLIND DIRECTORY and the KEY are written OUTSIDE the run root (and outside the
repository), each in its OWN random-named directory (``secrets.token_hex``) under ``--blind-parent`` / ``--key-parent``
(both REQUIRED, r2 review MINOR-1: a DURABLE non-repo parent, never the boot-emptied temp dir) — neither path is derivable from the run root or any tracked constant, and the raters'
tools (Read + Write, no Bash / Glob) cannot list a directory. Each rater's OUTPUT directory is a further random-named
directory inside the blind dir. The key records the run root, its chain.json sha and the blind dir it belongs to. The
summary (stdout, counts + the three paths for the CONTROLLER's runline only) is never written into the run root.
Refuses when the leg's chain did not finish with every assertion met (its readings would be VOID), when it ran with
``--limit`` (MAJOR-1), when any pass's answered set != the pack's pinned stratum set (MAJOR-1's coverage door; a
content-refused figure is accepted only on a re-run root and is then dropped and counted — MINOR-2 (b)), and when the
K1 stored transcriptions' aggregate sha != the PREREG pin (NIT-5).
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import io
import json
import math
import random
import secrets
import sys
import tempfile
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi608 import heldout_common as hc  # noqa: E402

ROW_KEYS = ("id", "image_path", "text_path")


class BlindRefused(Exception):
    pass


def opaque_png(src: bytes, nonce: str) -> bytes:
    """A PIL re-save of the decoded pixels: every ancillary chunk of the source dropped, a nonce tEXt chunk added."""
    from PIL import Image, PngImagePlugin

    im = Image.open(io.BytesIO(src))
    im.load()
    if im.mode not in ("RGB", "RGBA", "L", "LA"):
        im = im.convert("RGBA")
    clean = Image.new(im.mode, im.size)
    clean.paste(im)
    info = PngImagePlugin.PngInfo()
    info.add_text("n", nonce)
    out = io.BytesIO()
    clean.save(out, format="PNG", pnginfo=info)
    return out.getvalue()


def _body_text(run_root: Path, answer: dict[str, Any]) -> str:
    body = json.loads((run_root / answer["body_file"]).read_text(encoding="utf-8"))
    text = body["rater_text"]
    if hc.sha256_text(text) != answer["rater_text_sha256"]:
        raise BlindRefused("a body file's rater text != the leg's rater_text_sha256")
    return text


def _stored_k1(derived: Path, fig: dict[str, Any]) -> str:
    pt = derived / "pagetext" / fig["doc_sha256"] / f"{fig['page']:04d}.json"
    stored = (json.loads(pt.read_text(encoding="utf-8")).get("figure_text") or {}).get(fig["path"])
    if not (stored and stored.get("parsed") and stored.get("transcription")):
        raise BlindRefused("a K1 figure has no parsed stored transcription")
    return str(stored["transcription"])


def k1_stored_sha256(derived: Path, pack: dict[str, Any]) -> str:
    """NIT-5: ONE sha256 over the K1 figures' stored transcriptions (sorted K1 path order, each text's own sha joined by
    newlines) — a pin that is not text, so a re-transcription of a K1 page between the tag and the blind build REFUSES."""
    figs = {f["path"]: f for f in pack["figures"]}
    return hc.sha256_text(
        "\n".join(hc.sha256_text(_stored_k1(derived, figs[p])) for p in sorted(pack["k1"]))
    )


def select(
    run_root: Path, pack: dict[str, Any], derived: Path, chain: dict[str, Any] | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(items, selection record). Every item: role, pass, path, replicate, text. Pure over the leg's files. REFUSES a
    run root whose answered set per pass != the pack's pinned stratum set (MAJOR-1's coverage door). Two DISTINCT drop
    sets, never one name (F-s125-3: a re-bound ``dropped`` sorted the G-cap dicts as the content-refused paths):
    ``refused`` = the content-refused paths (``hc.coverage``), ``dropped`` = the G-cap drop rows (``hc.apply_doc_cap``)."""
    chain = hc.read_chain(run_root) if chain is None else chain
    try:
        refused, cov = hc.coverage(hc.load_answers(run_root), pack, chain)
    except ValueError as exc:
        raise BlindRefused(str(exc)) from None
    ans = hc.drop_paths(hc.load_answers(run_root), refused)
    figs = {f["path"]: f for f in pack["figures"]}
    doc_of = {p: f["doc_id"] for p, f in figs.items()}
    h1_paths = [p for p, f in figs.items() if "H1" in f["strata"] and p not in refused]
    h1 = hc.scored_h1(ans["h1_r1"], ans["h1_r2"], h1_paths)
    kept, dropped = hc.apply_doc_cap(hc.g_candidates(h1, ans["h2"], doc_of))
    h2_kept = sorted(c["path"] for c in kept if c["stratum"] == "H2")
    items: list[dict[str, Any]] = []
    for p, (rep, a) in sorted(h1.items()):
        items.append(
            {
                "role": "H1",
                "pass": f"h1_{rep}",
                "path": p,
                "replicate": rep,
                "text": _body_text(run_root, a),
            }
        )
    for p in h2_kept:
        items.append(
            {
                "role": "H2",
                "pass": "h2",
                "path": p,
                "replicate": None,
                "text": _body_text(run_root, ans["h2"][p]),
            }
        )
    for p, a in sorted(ans["effect"].items()):
        if a.get("body_sha256"):
            items.append(
                {
                    "role": "EFFECT",
                    "pass": "effect",
                    "path": p,
                    "replicate": None,
                    "text": _body_text(run_root, a),
                }
            )
    for p in pack["k1"]:
        items.append(
            {
                "role": "K1",
                "pass": "k1",
                "path": p,
                "replicate": None,
                "text": _stored_k1(derived, figs[p]),
            }
        )
    k2 = hc.k2_sources(h2_kept, h1, ans["h2"])
    for p, src_role in k2:
        src = ans[src_role][p]
        items.append(
            {
                "role": "K2",
                "pass": "k2",
                "path": p,
                "replicate": None,
                "k2_source_pass": src_role,
                "text": hc.k2_loop(_body_text(run_root, src)),
            }
        )
    record = {
        "coverage": cov,
        "content_refused_dropped": sorted(refused),
        "h1_scored": len(h1),
        "h1_scored_by_replicate": dict(collections.Counter(rep for rep, _a in h1.values())),
        "g_candidates": len(kept) + len(dropped),
        "g_kept": len(kept),
        "g_dropped": sorted(c["path"] for c in dropped),
        "g_dropped_by_stratum": dict(collections.Counter(c["stratum"] for c in dropped)),
        "k2_sources": [{"path": p, "pass": r} for p, r in k2],
    }
    return items, record


def assign_batches(
    order: list[dict[str, Any]], size: int = hc.BATCH_SIZE
) -> list[list[dict[str, Any]]]:
    """Greedy over the (already shuffled) order: each item to the SMALLEST batch holding no item of its image (ties:
    lowest index). The batch count is ceil(n / size), raised to the largest per-image item count. REFUSES a batch above
    ``size`` (r1 review NIT-8 / N4: the pre-registered "at most 8" is asserted, not assumed)."""
    per_image = collections.Counter(it["path"] for it in order)
    n_batches = max(math.ceil(len(order) / size), max(per_image.values(), default=1), 1)
    batches: list[list[dict[str, Any]]] = [[] for _ in range(n_batches)]
    for it in order:
        free = [i for i, b in enumerate(batches) if all(x["path"] != it["path"] for x in b)]
        batches[min(free, key=lambda i: (len(batches[i]), i))].append(it)
    if any(len(b) > size for b in batches):
        raise BlindRefused(f"a batch holds more than {size} rows")
    return batches


def _random_dir(parent: Path) -> Path:
    """A NEW directory under ``parent`` whose name is 24 random hex characters (mode 0700)."""
    parent.mkdir(parents=True, exist_ok=True)
    d = parent / secrets.token_hex(12)
    d.mkdir(mode=0o700)
    return d


def _placement_refusal(run_root: Path, blind: Path, key: Path) -> str | None:
    """MAJOR-2: neither the blind dir nor the key dir may sit inside the run root or the repository (a tracked tree a
    rater can Read), nor contain the run root, and neither may sit inside the other."""
    root = run_root.resolve()
    a, b = blind.resolve(), key.resolve()
    for r in (a, b):
        if r.is_relative_to(root) or root.is_relative_to(r):
            return "a blind / key directory overlaps the run root"
        if r.is_relative_to(hc.REPO.resolve()):
            return "a blind / key directory lies inside the repository"
    if a.is_relative_to(b) or b.is_relative_to(a):
        return "the blind dir and the key dir overlap"
    return None


def build(
    run_root: Path,
    pack_path: Path,
    derived: Path,
    nonce: str | None = None,
    *,
    blind_parent: Path,
    key_parent: Path,
    prereg: Path = hc.PREREG_PATH,
) -> dict[str, Any]:
    chain = hc.read_chain(run_root)
    refusal = hc.chain_refusal(chain)
    if refusal:
        raise BlindRefused(refusal)
    pack = json.loads(pack_path.read_text(encoding="utf-8"))
    pack_text = pack_path.read_text(encoding="utf-8")
    want_k1 = hc.read_pins(prereg).get("k1_stored_sha256")
    if not want_k1 or k1_stored_sha256(derived, pack) != want_k1:
        raise BlindRefused("the K1 stored transcriptions' sha256 != the PREREG pin (NIT-5)")
    items, record = select(run_root, pack, derived, chain)
    bparent, kparent = Path(blind_parent), Path(key_parent)
    refusal = _placement_refusal(run_root, bparent / "x", kparent / "y")
    if refusal:
        raise BlindRefused(refusal)
    nonce = nonce or secrets.token_hex(16)
    rng = random.Random(nonce)
    for it in items:
        it["id"] = (
            "x"
            + hashlib.sha256(
                f"{nonce}|{it['role']}|{it['pass']}|{it['path']}".encode()
            ).hexdigest()[:10]
        )
    if len({it["id"] for it in items}) != len(items):
        raise BlindRefused("opaque id collision")
    order = sorted(items, key=lambda it: it["id"])
    rng.shuffle(order)
    batches = assign_batches(order)
    out = _random_dir(bparent)
    key_dir = _random_dir(kparent)
    refusal = _placement_refusal(run_root, out, key_dir)
    if refusal:
        raise BlindRefused(refusal)
    (out / "images").mkdir()
    (out / "texts").mkdir()
    rater_dirs = {r: secrets.token_hex(8) for r in hc.RATERS}
    for name in rater_dirs.values():
        (out / name).mkdir(mode=0o700)
    key: dict[str, dict[str, Any]] = {}
    for it in order:
        img = opaque_png((derived / it["path"]).read_bytes(), f"{nonce}-{it['id']}")
        img_sha = hashlib.sha256(img).hexdigest()
        if img_sha in pack_text:
            raise BlindRefused("an opaque copy's sha256 appears in the pack")
        (out / "images" / f"{it['id']}.png").write_bytes(img)
        (out / "texts" / f"{it['id']}.txt").write_text(it["text"], encoding="utf-8")
        key[it["id"]] = {
            "id": it["id"],
            "role": it["role"],
            "pass": it["pass"],
            "path": it["path"],
            "replicate": it["replicate"],
            "text_sha256": hc.sha256_text(it["text"]),
            "image_copy_sha256": img_sha,
            **({"k2_source_pass": it["k2_source_pass"]} if "k2_source_pass" in it else {}),
        }
    for i, b in enumerate(batches, 1):
        rows = [
            {
                "id": it["id"],
                "image_path": str(out / "images" / f"{it['id']}.png"),
                "text_path": str(out / "texts" / f"{it['id']}.txt"),
            }
            for it in sorted(b, key=lambda x: x["id"])
        ]
        (out / f"batch-{i:02d}.json").write_text(
            json.dumps({"batch": f"{i:02d}", "rows": rows}, indent=1) + "\n", encoding="utf-8"
        )
    key_doc = {
        "nonce": nonce,
        "items": dict(sorted(key.items())),
        "selection": record,
        "run_root": str(run_root.resolve()),
        "chain_sha256": hc.sha256_file(run_root / "chain.json"),
        "pack_sha256": hc.sha256_file(pack_path),
        "blind_dir": str(out.resolve()),
        "rater_dirs": rater_dirs,
    }
    key_path = key_dir / hc.KEY_NAME
    key_path.write_text(json.dumps(key_doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    mix = [collections.Counter(it["role"] for it in b) for b in batches]
    return {
        "items": len(items),
        "by_role": dict(collections.Counter(it["role"] for it in items)),
        "batches": len(batches),
        "batch_sizes": [len(b) for b in batches],
        "batches_single_role": sum(1 for m in mix if len(m) == 1),
        "batches_with_duplicate_image": sum(
            1 for b in batches if len({x["path"] for x in b}) < len(b)
        ),
        "selection_counts": {k: (len(v) if isinstance(v, list) else v) for k, v in record.items()},
        "key_sha256": hc.sha256_file(key_path),
        "row_keys": list(ROW_KEYS),
        # for the CONTROLLER's runline only (never written into the run root): the dispatch names one batch file and
        # the rater's output dir; the scorer takes --blind-dir and --key
        "blind_dir": str(out),
        "key_path": str(key_path),
        "rater_output_dirs": {r: str(out / name) for r, name in rater_dirs.items()},
    }


#: the summary keys that are PATHS (r2 review NIT-4): written ONLY to --paths-out, never to stdout (a `| tee` into the run
#: root would otherwise put the key path beside the leg's files)
PATH_KEYS = ("blind_dir", "key_path", "rater_output_dirs")


def volatile_refusal(*dirs: Path) -> str | None:
    """r2 review MINOR-1: the key is the ONLY id -> item map; a parent under the system temp dir (emptied at boot on this
    host) would lose it and the ratings together. The CLI refuses such a parent."""
    tmp = Path(tempfile.gettempdir()).resolve()
    for d in dirs:
        if Path(d).resolve().is_relative_to(tmp):
            return f"{d} lies under the volatile temp dir {tmp} — use a DURABLE parent (PREREG section 4)"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-build-blind", description=__doc__)
    ap.add_argument("--run-root", required=True)
    ap.add_argument("--pack", default=str(hc.PACK_PATH))
    ap.add_argument("--derived-root", default="/srv/km/derived")
    ap.add_argument(
        "--blind-parent",
        required=True,
        help="DURABLE non-repo dir where the random-named blind dir is made (PREREG section 4)",
    )
    ap.add_argument(
        "--key-parent",
        required=True,
        help="DURABLE non-repo dir where the random-named key dir is made (PREREG section 4)",
    )
    ap.add_argument(
        "--paths-out",
        required=True,
        help="a controller scratch file (outside the run root) that receives the blind dir, key and output-dir paths",
    )
    args = ap.parse_args(argv)
    paths_out = Path(args.paths_out)
    refusal = volatile_refusal(Path(args.blind_parent), Path(args.key_parent))
    if not refusal and paths_out.resolve().is_relative_to(Path(args.run_root).resolve()):
        refusal = "--paths-out lies inside the run root"
    if refusal:
        print(f"REFUSE: {refusal}", file=sys.stderr)
        return 3
    try:
        summary = build(
            Path(args.run_root),
            Path(args.pack),
            Path(args.derived_root),
            blind_parent=Path(args.blind_parent),
            key_parent=Path(args.key_parent),
        )
    except BlindRefused as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    paths_out.write_text(
        json.dumps({k: summary[k] for k in PATH_KEYS}, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps({k: v for k, v in summary.items() if k not in PATH_KEYS}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
