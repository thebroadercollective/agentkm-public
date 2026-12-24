"""OI-608 V608 — the BLIND rater batches over L-608V run roots (plan eval/reports/session-128/v608/PLAN.txt r1 s6 row V3;
a fork of eval/tools/oi608/build_blind.py for the figure-only leg's CAPTURED cut bodies).

    # the FIRST build (after chunk 1): makes the random-named blind dir + key dir, adds the 15 controls once
    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/oi608/v608_blind.py build --run-root <L-608V root> \
        --blind-parent <durable dir> --key-parent <durable dir> --paths-out <controller scratch file>
    # every LATER chunk: the same blind dir + key, new items only, new batch numbers
    ... v608_blind.py build --run-root <root> [--run-root <root2>] --key <the key path> --paths-out <file>

THE RATED ITEMS (plan s1 / s4; review NIT-3): per document of the run, every FIRST-CALL capture
``<run root>/local-only/cut-bodies/<doc id>/<doc sha256>-p<figure stem>-figure-2048.json`` (lane V2's layout) whose RECORD is a guard-passing cut
(call figure, completion_budget 2,048, finish_reason length, screen None — ``v608_common.usable``). A retry re-cut at
4,096 writes ``-figure-4096.json`` and is NEVER an item. At most 9 per document (``v608_common.rate_cap``: seeded over the
sorted file names — blind). The item text is the RATER-TEXT form of the captured body (``heldout_common.rater_text``: the
stage's stored transcription half, else the normalized raw body); the image is the figure PNG the leg asked
(``<run root>/local-only/derived/<doc id>/pages/<doc sha256>/<stem>.png``), copied OPAQUE (``build_blind.opaque_png``).
THE CONTROLS (once, at the first build holding >= 5 parsed items): K1 = the v1 pack's 10 K1 figures' E-final STORED
transcriptions (pin ``k1_stored_sha256``); K2 = 5 synthetic loops (``heldout_common.k2_loop``) over parsed items drawn by
``random.Random(6082)``. Controls and items are mixed in 15-row batches (``v608_common.assign_batches_capped``: no two rows of one
image in a batch), opaque ids from a per-key NONCE.

BLINDNESS: the builder never reads a capture's ``analyzer`` field (nothing here imports the analyzer); the KEY (outside the
run root and the repository, its own random-named dir) is the only id -> item map. Counts only on stdout; the three paths go
ONLY to ``--paths-out`` (a controller scratch file outside the run root).
Exit codes: 0 built, 3 refused, 2 usage.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import random
import secrets
import sys
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi608 import build_blind as bb  # noqa: E402
from oi608 import heldout_common as hc  # noqa: E402
from oi608 import v608_common as vc  # noqa: E402

CAPTURE_SUBDIR = Path("local-only") / "cut-bodies"
DERIVED_SUBDIR = Path("local-only") / "derived"
PATH_KEYS = ("blind_dir", "key_path", "rater_output_dirs")


# ===================================================================================================== the run root


#: V2's per-unit stop flags (eval/tools/oi608_v608.py ``rateable_from_roots`` skips the same three)
UNIT_STOP_FLAGS = ("meter_stop", "engine_stop", "capture_stop")


def run_root_refusal(root: Path, pins: dict[str, Any] | None = None) -> str | None:
    """The run-root door: a chain.json naming an L-608V leg that is not a rehearsal. ``stopped_at`` (V2 writes it for three
    stops, eval/tools/oi433_arms.py ``run_l608v_chain``): the serve-identity VOID ("L-608V") and a CAPTURE failure refuse the
    WHOLE root; an ENGINE fault ("engine") does NOT — its completed documents stay rateable and only its engine_stop / errored
    units are skipped (``rateable_docs``; branch review r1 MINOR-2). With ``pins`` (the PREREG's), the figure prompt the leg
    RECORDED (chain doors.figure_prompt_sha256 — V2's leg records it, it does not assert it) must equal the pin (NIT-2)."""
    chain = hc.read_chain(root)
    if not chain:
        return f"{root.name}: no chain.json"
    if chain.get("leg") != "L-608V":
        return f"{root.name}: chain leg {chain.get('leg')!r} is not L-608V"
    if chain.get("rehearsal"):
        return f"{root.name}: a rehearsal root is never rated"
    stopped = chain.get("stopped_at")
    if stopped and stopped != "engine":
        return f"{root.name}: chain stopped_at {stopped!r} (identity void / capture failure) — not a rateable run root"
    if pins is not None:
        got = (chain.get("doors") or {}).get("figure_prompt_sha256")
        if got != pins.get("figure_prompt_sha256"):
            return f"{root.name}: the leg's recorded figure prompt sha {got} != the PREREG pin"
    return None


def rateable_docs(root: Path) -> set[str]:
    """Doc ids whose LAST unit row completed (records present) with no stop flag — V2's ``rateable_from_roots`` rule."""
    import oi608_v608 as v2

    last: dict[str, dict[str, Any]] = {}
    for u in v2.unit_rows(root):
        last[str(u.get("doc") or u.get("unit_id"))] = u
    return {
        d
        for d, u in last.items()
        if u.get("records") is not None and not any(u.get(k) for k in UNIT_STOP_FLAGS)
    }


def doc_rows(root: Path) -> dict[str, dict[str, Any]]:
    """doc sha256 -> {doc_id, group} from the leg's per-document raw rows (``L-608V*/raw.jsonl``, a row with ``doc`` and
    ``sha256``)."""
    out: dict[str, dict[str, Any]] = {}
    for raw in sorted(root.glob("L-608V*/raw.jsonl")):
        for row in hc.read_jsonl(raw):
            if row.get("doc") and isinstance(row.get("sha256"), str) and len(row["sha256"]) == 64:
                out[row["sha256"]] = {"doc_id": row["doc"], "group": row.get("group")}
    return out


def figure_png(root: Path, doc_id: str, sha: str, stem: str) -> Path:
    p = root / DERIVED_SUBDIR / doc_id / "pages" / sha / f"{stem}.png"
    if not p.is_file():
        raise vc.V608Refused("a captured cut has no figure image under the run root's derived dir")
    return p


def harvest(root: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(items, counts) — the rated H items of ONE run root, rate-capped per document. Pure over the root's files. V2's
    layout: captures under ``local-only/cut-bodies/<doc id>/`` (``l608v_capture_dir``); a document's usable set must equal
    the ``usable_items`` its unit row recorded (V2's capture-parity reading, the population V2's meter reserves for)."""
    import oi608_v608 as v2

    docs = doc_rows(root)
    ok_docs = rateable_docs(root)
    recorded: dict[
        str, dict[str, str]
    ] = {}  # doc id -> capture name -> V2's item id (the usable_items figure path)
    for u in v2.unit_rows(root):
        if str(u.get("doc")) in ok_docs and u.get("records") is not None:
            recorded[str(u.get("doc"))] = {
                str(x["capture"]): str(x["path"]) for x in u.get("usable_items") or []
            }
    cap_dir = root / CAPTURE_SUBDIR
    files = sorted(cap_dir.rglob("*.json")) if cap_dir.is_dir() else []
    first = [f for f in files if vc.is_first_call_capture(f.name)]
    by_doc: dict[str, list[str]] = collections.defaultdict(list)
    rel: dict[tuple[str, str], Path] = {}
    counts: collections.Counter[str] = collections.Counter()
    counts["capture_files"] = len(files)
    counts["first_call_captures"] = len(first)
    counts["retry_or_other_captures_skipped"] = len(files) - len(first)
    for f in first:
        c = vc.capture_name(f.name) or {}
        if (
            c["sha"] not in docs
        ):  # NIT-3: a crash between the capture and the unit row — skipped, counted
            counts["captures_without_unit_row"] += 1
            continue
        if docs[c["sha"]]["doc_id"] not in ok_docs:  # MINOR-2: an engine-stopped / errored unit
            counts["captures_of_unrateable_docs"] += 1
            continue
        if f.parent.name != docs[c["sha"]]["doc_id"]:
            raise vc.V608Refused(
                "a capture is not under its document's cut-bodies/<doc id>/ dir (V2's layout)"
            )
        rec = vc.load_json(f)
        if vc.sha256_text(rec.get("body") or "") != rec.get("body_sha256"):
            raise vc.V608Refused("a capture's body_sha256 != the sha of its body")
        if vc.usable(rec):
            by_doc[c["sha"]].append(f.name)
            rel[(c["sha"], f.name)] = f.relative_to(root)
        else:
            counts["guard_refused_or_not_cut"] += 1
    for sha, doc in docs.items():
        if doc["doc_id"] not in ok_docs:
            counts["unrateable_docs"] += 1
            continue
        if set(by_doc.get(sha, [])) != set(recorded.get(doc["doc_id"], {})):
            raise vc.V608Refused(
                "a document's usable captures != the usable_items its unit row recorded"
            )
        counts["usable_items_checked_docs"] += doc["doc_id"] in recorded
    items: list[dict[str, Any]] = []
    for sha in sorted(by_doc):
        kept = vc.rate_cap(by_doc[sha], sha)
        counts["usable"] += len(by_doc[sha])
        counts["rate_capped_out"] += len(by_doc[sha]) - len(kept)
        for n in kept:
            c = vc.capture_name(n) or {}
            rec = vc.load_json(root / rel[(sha, n)])
            text, parsed = hc.rater_text(rec["body"])
            doc = docs[sha]
            items.append(
                {
                    "role": "H",
                    "doc": sha,
                    "doc_id": doc["doc_id"],
                    "group": doc["group"],
                    "run_root": str(root.resolve()),
                    "capture": str(rel[(sha, n)]),
                    "stem": c["stem"],
                    "image_key": f"{sha}/{c['stem']}",
                    "image": str(figure_png(root, doc["doc_id"], sha, c["stem"])),
                    "body_sha256": rec["body_sha256"],
                    "v2_item": recorded[doc["doc_id"]][n],
                    "parsed": parsed,
                    "text": text,
                }
            )
    counts["rated"] = len(items)
    counts["cut_documents"] = len({(vc.capture_name(f.name) or {}).get("sha") for f in first})
    counts["documents_with_rated_items"] = len(by_doc)
    return items, dict(counts)


def controls(h_items: list[dict[str, Any]], k1_derived: Path, prereg: Path) -> list[dict[str, Any]]:
    """The 15 controls: K1 (the v1 pack's 10 STORED transcriptions, sha-pinned) + K2 (5 loops over parsed items)."""
    pack = json.loads(vc.K1_PACK_PATH.read_text(encoding="utf-8"))
    want = vc.read_pins(prereg).get("k1_stored_sha256")
    if not want or bb.k1_stored_sha256(k1_derived, pack) != want:
        raise vc.V608Refused("the K1 stored transcriptions' sha256 != the PREREG pin")
    figs = {f["path"]: f for f in pack["figures"]}
    out: list[dict[str, Any]] = []
    for p in sorted(pack["k1"]):
        out.append(
            {
                "role": "K1",
                "doc": f"k1:{figs[p]['doc_id']}",
                "image_key": f"k1:{p}",
                "image": str(k1_derived / p),
                "text": bb._stored_k1(k1_derived, figs[p]),  # noqa: SLF001 - the v1 builder's own K1 reader
                "pack_path": p,
            }
        )
    parsed = {it["image_key"]: it for it in h_items if it["parsed"]}
    for key in vc.k2_pick(list(parsed)):
        src = parsed[key]
        out.append(
            {
                "role": "K2",
                "doc": src["doc"],
                "image_key": src["image_key"],
                "image": src["image"],
                "text": hc.k2_loop(src["text"]),
                "k2_source": key,
            }
        )
    return out


# ===================================================================================================== build


def _item_key(it: dict[str, Any]) -> str:
    if it["role"] == "H":
        return f"H|{it['run_root']}|{it['capture']}"
    return f"{it['role']}|{it['image_key']}"


def build(
    run_roots: list[Path],
    *,
    key_path: Path | None = None,
    blind_parent: Path | None = None,
    key_parent: Path | None = None,
    k1_derived: Path = Path("/srv/km/derived"),
    prereg: Path = vc.PREREG_PATH,
    nonce: str | None = None,
) -> dict[str, Any]:
    pins = vc.read_pins(prereg)
    for r in run_roots:
        refusal = run_root_refusal(r, pins)
        if refusal:
            raise vc.V608Refused(refusal)
    if key_path is None:
        if blind_parent is None or key_parent is None:
            raise vc.V608Refused("a FIRST build needs --blind-parent and --key-parent")
        for r in run_roots:
            refusal = bb._placement_refusal(r, Path(blind_parent) / "x", Path(key_parent) / "y")  # noqa: SLF001
            if refusal:
                raise vc.V608Refused(refusal)
        blind = bb._random_dir(Path(blind_parent))  # noqa: SLF001
        key_dir = bb._random_dir(Path(key_parent))  # noqa: SLF001
        rater_dirs = {r: secrets.token_hex(8) for r in vc.RATERS_ALL}
        for name in rater_dirs.values():
            (blind / name).mkdir(mode=0o700)
        (blind / "images").mkdir()
        (blind / "texts").mkdir()
        key: dict[str, Any] = {
            "nonce": nonce or secrets.token_hex(16),
            "blind_dir": str(blind.resolve()),
            "rater_dirs": rater_dirs,
            "run_roots": {},
            "items": {},
            "batches": {},
            "builds": [],
            "controls_added": False,
            "c_items": None,
            "f_items": None,
        }
        key_path = key_dir / vc.KEY_NAME
    else:
        key = vc.load_json(key_path)
        if key.get("c_items") is not None:
            raise vc.V608Refused(
                "the C list is already built — no item is added after adjudication starts"
            )
        blind = Path(key["blind_dir"])
    for r in run_roots:
        refusal = bb._placement_refusal(r, blind, Path(key_path).parent)  # noqa: SLF001
        if refusal:
            raise vc.V608Refused(refusal)
    have = {it["item_key"] for it in key["items"].values()}
    root_of_doc = {
        it["doc_id"]: it["run_root"] for it in key["items"].values() if it["role"] == "H"
    }
    new: list[dict[str, Any]] = []
    counts: dict[str, dict[str, Any]] = {}
    for r in run_roots:
        items, c = harvest(r)
        counts[r.name] = c
        key["run_roots"][str(r.resolve())] = {"chain_sha256": vc.sha256_file(r / "chain.json")}
        for it in items:
            prev = root_of_doc.setdefault(it["doc_id"], it["run_root"])
            if prev != it["run_root"]:
                raise vc.V608Refused(
                    f"document {it['doc_id']} has rated items from two run roots (a re-run root)"
                )
        new += [it for it in items if _item_key(it) not in have]
    if not key["controls_added"] and sum(1 for it in new if it["parsed"]) >= vc.K2_N:
        new += controls(new, k1_derived, prereg)
        key["controls_added"] = True
    build_no = len(key["builds"]) + 1
    for it in new:
        it["item_key"] = _item_key(it)
        it["id"] = (
            "v" + hashlib.sha256(f"{key['nonce']}|{it['item_key']}".encode()).hexdigest()[:11]
        )
        it["path"] = it["image_key"]  # assign_batches_capped keys image identity on "path"
    ids = [it["id"] for it in new]
    if len(set(ids)) != len(ids) or set(ids) & set(key["items"]):
        raise vc.V608Refused("opaque id collision")
    order = sorted(new, key=lambda it: it["id"])
    random.Random(f"{key['nonce']}:{build_no}").shuffle(order)
    batches = vc.assign_batches_capped(order, size=vc.BATCH_SIZE)
    pack_text = vc.K1_PACK_PATH.read_text(encoding="utf-8")
    for it in order:
        img = bb.opaque_png(Path(it["image"]).read_bytes(), f"{key['nonce']}-{it['id']}")
        img_sha = hashlib.sha256(img).hexdigest()
        if img_sha in pack_text:
            raise vc.V608Refused("an opaque copy's sha256 appears in the pack")
        (blind / "images" / f"{it['id']}.png").write_bytes(img)
        (blind / "texts" / f"{it['id']}.txt").write_text(it["text"], encoding="utf-8")
        key["items"][it["id"]] = {
            k: it.get(k)
            for k in (
                "id",
                "role",
                "doc",
                "doc_id",
                "group",
                "run_root",
                "capture",
                "image_key",
                "body_sha256",
                "pack_path",
                "k2_source",
                "v2_item",
                "item_key",
            )
            if it.get(k) is not None
        } | {
            "text_sha256": vc.sha256_text(it["text"]),
            "image_copy_sha256": img_sha,
            "build": build_no,
        }
    first = len(key["batches"]) + 1
    names: list[str] = []
    for j, b in enumerate(batches):
        bid = f"{first + j:03d}"
        write_batch(blind, bid, [it["id"] for it in b])
        key["batches"][bid] = {"kind": "AB", "ids": sorted(it["id"] for it in b)}
        names.append(bid)
    key["builds"].append({"build": build_no, "items": len(new), "batches": names})
    key_path.write_text(json.dumps(key, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "build": build_no,
        "items_added": len(new),
        "by_role": dict(collections.Counter(it["role"] for it in new)),
        "items_total": len(key["items"]),
        "controls_added": key["controls_added"],
        "batches_added": len(names),
        "batch_sizes": [len(b) for b in batches],
        "per_root": counts,
        "key_sha256": vc.sha256_file(key_path),
        "blind_dir": str(blind),
        "key_path": str(key_path),
        "rater_output_dirs": {r: str(blind / n) for r, n in key["rater_dirs"].items()},
    }


def write_batch(blind: Path, bid: str, ids: list[str]) -> Path:
    """One batch file: rows of ONLY {id, image_path, text_path} (what the rater template reads)."""
    rows = [
        {
            "id": i,
            "image_path": str(blind / "images" / f"{i}.png"),
            "text_path": str(blind / "texts" / f"{i}.txt"),
        }
        for i in sorted(ids)
    ]
    p = blind / f"batch-{bid}.json"
    if p.exists():
        raise vc.V608Refused(f"batch {bid} already exists")
    p.write_text(json.dumps({"batch": bid, "rows": rows}, indent=1) + "\n", encoding="utf-8")
    return p


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-v608-blind", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--run-root", action="append", required=True)
    b.add_argument(
        "--key", default=None, help="a LATER build: the key path the first build printed"
    )
    b.add_argument("--blind-parent", default=None)
    b.add_argument("--key-parent", default=None)
    b.add_argument("--k1-derived-root", default="/srv/km/derived")
    b.add_argument("--paths-out", required=True)
    a = ap.parse_args(argv)
    roots = [Path(r) for r in a.run_root]
    paths_out = Path(a.paths_out)
    refusal = None
    if a.key is None:
        if not (a.blind_parent and a.key_parent):
            ap.error("a first build needs --blind-parent and --key-parent")
        refusal = bb.volatile_refusal(Path(a.blind_parent), Path(a.key_parent))
    if not refusal and any(paths_out.resolve().is_relative_to(r.resolve()) for r in roots):
        refusal = "--paths-out lies inside a run root"
    if refusal:
        print(f"REFUSE: {refusal}", file=sys.stderr)
        return 3
    try:
        summary = build(
            roots,
            key_path=Path(a.key) if a.key else None,
            blind_parent=Path(a.blind_parent) if a.blind_parent else None,
            key_parent=Path(a.key_parent) if a.key_parent else None,
            k1_derived=Path(a.k1_derived_root),
        )
    except vc.V608Refused as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    paths_out.write_text(
        json.dumps({k: summary[k] for k in PATH_KEYS}, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps({k: v for k, v in summary.items() if k not in PATH_KEYS}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
