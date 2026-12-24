"""BR4 — the judgement DISPATCH LOG and the BATCH BUILDER (plan PLAN.txt r4 sections 4, 5 M4, 7b BR4).

THE DISPATCH LOG (run/dispatch-log.tsv, gitignored): one row per dispatched batch, columns ``common.DISPATCH_COLUMNS``,
appended BEFORE the dispatch and only after ``meter.py check --add <items>`` returned 0; ``api_requests`` is ``pending``
until :func:`record_requests` fills it from the finished run (NIT-3: API requests are INFORMATION, the counted unit is
``items_checked``, R-128-2). A REVIEW run is ONE item checked.

THE BUILDER writes BLIND batch files (what an agent reads) and KEY files (what the scorer reads) under ``local-only/``:
* every batch is ONE modality, at most BATCH_SIZE items, ordered by a SEEDED hash (blind mixing: natural known-wrong,
  synthetic and known-correct items are indistinguishable in a batch file — the SYNTHETIC flag lives in the KEY only);
* a source and its synthetic twin are NEVER in the same batch of any labeller or rater (:func:`form_batches` places by
  twin group and :func:`assert_twins_separated` REFUSES a violation). Each batch is a FRESH agent run with no memory of
  another batch (r3 NIT-1) — which is what makes per-batch separation sufficient;
* raters A and B get the same items in separate batches (A ``source_first``, B ``claim_first``); C gets the items whose
  3-class A/B readings disagree (built after A and B are scored).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from figpilot import common as C

BATCH_SIZE = {"J0-datamap": 4, "J1-truth": 10, "J2-check": 10, "label": 15, "rater": 15}
SEED = "figpilot-s128-batches-v1"
BLIND = C.LOCAL_ONLY / "blind"
KEYS: Path | None = (
    None  # tests / rehearsals may pin it; else keys_root() = local-only/keys-<nonce>/
)


def keys_root() -> Path:
    """Where KEY files live: ``local-only/keys-<16-hex nonce>/`` (branch r1 MINOR-2) — the nonce lives only in the state file."""
    return KEYS if KEYS is not None else C.LOCAL_ONLY / f"keys-{C.keys_nonce()}"


KC_INTO_C = 25  # up to 25 confirmed known-correct items per modality enter C (section 4 J3)


class TwinCoBatched(ValueError):
    pass


# ---- the dispatch log ---------------------------------------------------------------------------------------------------
def append_dispatch(
    role: str,
    batch_id: str,
    items_checked: int,
    meter_total_before: float,
    log: Path = C.DISPATCH_LOG,
    utc: str | None = None,
) -> dict[str, str]:
    base = role[len(C.REHEARSAL_PREFIX) :] if role.startswith(C.REHEARSAL_PREFIX) else role
    if base not in C.ROLE_MODEL:
        raise ValueError(f"unknown role {role!r}")
    if items_checked < 1:
        raise ValueError("items_checked must be >= 1 (a review run is ONE item)")
    if base == "review" and items_checked != 1:
        raise ValueError("a review run counts ONE item checked (R-128-2)")
    rows = C.read_tsv(log) if log.exists() else []
    if any(r["batch_id"] == batch_id for r in rows):
        raise ValueError(
            f"batch {batch_id} is already in the dispatch log (a re-dispatch takes a NEW batch id)"
        )
    row = {
        "utc": utc or C.utc_now(),
        "role": role,
        "model": C.ROLE_MODEL[base],
        "batch_id": batch_id,
        "items_checked": str(items_checked),
        "api_requests": "pending",
        "meter_total_before": f"{meter_total_before:.0f}",
    }
    _write_log(rows + [row], log)
    return row


def log_reviews(
    count: int, ids: list[str], meter_total_before: float, log: Path = C.DISPATCH_LOG
) -> list[dict[str, str]]:
    """Branch r1 MINOR-3: the review runs ALREADY spent on this pilot (plan reviews, branch reviews) as ``review`` rows,
    ONE item checked each (R-128-2). ``ids`` names them (else review-pre-<i>); a name already logged REFUSES (no double count)."""
    if count < 0 or (ids and len(ids) != count):
        raise ValueError(f"--count {count} does not match {len(ids)} ids")
    names = ids or [f"review-pre-{i}" for i in range(1, count + 1)]
    have = {r["batch_id"] for r in C.read_tsv(log)} if log.exists() else set()
    dup = [n for n in names if n in have]
    if dup:
        raise ValueError(f"already logged: {dup}")
    return [append_dispatch("review", n, 1, meter_total_before, log) for n in names]


def record_requests(batch_id: str, api_requests: int, log: Path = C.DISPATCH_LOG) -> None:
    rows = C.read_tsv(log)
    hit = [r for r in rows if r["batch_id"] == batch_id]
    if len(hit) != 1:
        raise ValueError(f"batch {batch_id}: {len(hit)} rows in the dispatch log")
    if api_requests < 0:
        raise ValueError("api_requests must be >= 0")
    hit[0]["api_requests"] = str(api_requests)
    _write_log(rows, log)


def _write_log(rows: list[dict[str, str]], log: Path) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    tmp = log.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(
            fh, fieldnames=list(C.DISPATCH_COLUMNS), delimiter="\t", lineterminator="\n"
        )
        w.writeheader()
        w.writerows(rows)
    tmp.replace(log)


# ---- batch formation ----------------------------------------------------------------------------------------------------
def twin_group(item: dict[str, Any]) -> str:
    return str(item.get("source_item_key") or item["item_key"])


def form_batches(
    items: list[dict[str, Any]], size: int, seed: str = SEED
) -> list[list[dict[str, Any]]]:
    """Seeded order, then greedy placement: an item never joins a batch that already holds its twin group."""
    order = sorted(items, key=lambda it: C.sha256_hex(f"{seed}:{it['item_id']}"))
    batches: list[list[dict[str, Any]]] = []
    groups: list[set[str]] = []
    for it in order:
        g = twin_group(it)
        for b, gs in zip(batches, groups, strict=True):
            if len(b) < size and g not in gs:
                b.append(it)
                gs.add(g)
                break
        else:
            batches.append([it])
            groups.append({g})
    assert_twins_separated(batches)
    return batches


def assert_twins_separated(batches: Iterable[list[dict[str, Any]]]) -> None:
    for i, b in enumerate(batches):
        gs = [twin_group(it) for it in b]
        if len(gs) != len(set(gs)):
            raise TwinCoBatched(f"batch {i}: a source and its synthetic twin share a batch")


# ---- what an agent sees ---------------------------------------------------------------------------------------------------
def blind_item(
    it: dict[str, Any], role: str, extra: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The BLIND view: no claim id, no synthetic flag, no bucket, no truth — only the item id, the claim, the referent."""
    out: dict[str, Any] = {
        "item_id": it["item_id"],
        "modality": it["modality"],
        "claim": {
            k: it["claim"].get(k)
            for k in ("entity", "attribute", "value_raw", "unit", "scope", "effective_at")
        },
    }
    if it["modality"] == "image":
        out["figure_path"] = it.get("figure_path")
    else:
        out["text_path"] = it.get("text_path")
    if extra:
        out.update(extra)
    return out


def key_item(it: dict[str, Any], truth: str | None = None) -> dict[str, Any]:
    return {
        "item_id": it["item_id"],
        "item_key": it["item_key"],
        "label": it.get("label"),
        "modality": it["modality"],
        "synthetic": bool(it.get("synthetic")),
        "source_item_key": it.get("source_item_key"),
        "bucket": it.get("bucket"),
        "d": it.get("d"),
        "truth": truth,
        "page_class": it.get("page_class"),
        "language": it.get("language"),
    }


def write_batches(
    role: str,
    batches: list[list[dict[str, Any]]],
    *,
    rubric: str,
    tag: str,
    blind_root: Path | None = None,
    key_root: Path | None = None,
    extra: dict[str, dict[str, Any]] | None = None,
    truth: dict[str, str] | None = None,
    order: str | None = None,
) -> list[str]:
    blind_root = (
        blind_root or BLIND
    )  # resolved at CALL time (a test or a rehearsal re-points the module roots)
    key_root = key_root or keys_root()
    ids: list[str] = []
    for i, b in enumerate(batches, start=1):
        bid = f"{role}-{tag}-{i:03d}"
        blind = {
            "batch_id": bid,
            "role": role,
            "rubric": rubric,
            "presentation_order": order,
            "items": [blind_item(it, role, (extra or {}).get(it["item_id"])) for it in b],
        }
        key = {
            "batch_id": bid,
            "role": role,
            "items": [key_item(it, (truth or {}).get(it["item_key"])) for it in b],
        }
        for root, obj in ((blind_root, blind), (key_root, key)):
            p = root / role / f"{bid}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(
                json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
            )
        ids.append(bid)
    return ids


def by_modality(items: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {"image": [], "text": []}
    for it in items:
        out[it["modality"]].append(it)
    return out


def systematic(items: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """Up to ``n`` items, a systematic pick over the items ordered by sha256(item_key)."""
    order = sorted(items, key=lambda it: C.sha256_hex(it["item_key"]))
    if n >= len(order):
        return order
    return [order[min(len(order) - 1, round((i + 0.5) * len(order) / n - 0.5))] for i in range(n)]


def load_jsonl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in open(p, encoding="utf-8") if ln.strip()]


def load_outputs(out_dir: Path) -> dict[str, dict[str, Any]]:
    """``{item_id: output row}`` over every output file in a role's output dir (one row per item, else RAISES)."""
    rows: dict[str, dict[str, Any]] = {}
    for f in sorted(out_dir.glob("*.json")):
        for r in json.loads(f.read_text(encoding="utf-8"))["items"]:
            if r["item_id"] in rows:
                raise ValueError(f"{f}: item {r['item_id']} answered twice")
            rows[r["item_id"]] = r
    return rows


# ---- CLI ---------------------------------------------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="figpilot.batches")
    sub = ap.add_subparsers(dest="cmd", required=True)
    lg = sub.add_parser(
        "log", help="append ONE dispatch row (after meter.py check --add N returned 0)"
    )
    lg.add_argument("--role", required=True)
    lg.add_argument("--batch-id", required=True)
    lg.add_argument("--items", type=int, required=True)
    lg.add_argument("--meter-total-before", type=float, required=True)
    lg.add_argument("--log", default=str(C.DISPATCH_LOG))
    lr = sub.add_parser(
        "log-reviews",
        help="charge review runs ALREADY spent on this pilot (R-128-2: ONE call each)",
    )
    lr.add_argument("--count", type=int, required=True)
    lr.add_argument(
        "--ids", default="", help="comma list of review names (batch ids); default review-pre-<i>"
    )
    lr.add_argument("--meter-total-before", type=float, required=True)
    lr.add_argument("--log", default=str(C.DISPATCH_LOG))
    rq = sub.add_parser("record", help="fill api_requests for a finished batch")
    rq.add_argument("--batch-id", required=True)
    rq.add_argument("--api-requests", type=int, required=True)
    rq.add_argument("--log", default=str(C.DISPATCH_LOG))
    for name in ("j1", "labels", "raters"):
        sp = sub.add_parser(name)
        sp.add_argument(
            "--set",
            required=True,
            help="the item set (jsonl: candidates, or C from score.py set-c)",
        )
        sp.add_argument("--tag", required=True)
        sp.add_argument(
            "--data-map", default=None, help="j1: {label:cut_page -> [csv paths]} json (datamap.py)"
        )
    a = ap.parse_args(argv)
    if a.cmd == "log-reviews":
        try:
            rows = log_reviews(
                a.count, [x for x in a.ids.split(",") if x], a.meter_total_before, Path(a.log)
            )
        except ValueError as e:
            print(f"[dispatch-log] REFUSED: {e}", file=sys.stderr)
            return C.EXIT_USAGE
        print(
            f"[dispatch-log] log-reviews appended={len(rows)} items_checked={len(rows)} (one per review run)"
        )
        return 0
    if a.cmd in ("log", "record"):
        try:
            if a.cmd == "log":
                row = append_dispatch(
                    a.role, a.batch_id, a.items, a.meter_total_before, Path(a.log)
                )
                print(f"[dispatch-log] appended {json.dumps(row, sort_keys=True)}")
            else:
                record_requests(a.batch_id, a.api_requests, Path(a.log))
                print(f"[dispatch-log] {a.batch_id} api_requests={a.api_requests}")
        except ValueError as e:
            print(f"[dispatch-log] REFUSED: {e}", file=sys.stderr)
            return C.EXIT_USAGE
        return 0
    items = load_jsonl(Path(a.set))
    truth = {
        it["item_key"]: it["truth"] for it in items if it.get("truth")
    }  # C's known class -> the KEY only
    n = 0
    if a.cmd == "j1":
        dmap = json.loads(Path(a.data_map).read_text("utf-8")) if a.data_map else {}
        extra = {
            it["item_id"]: {"data_csvs": dmap.get(f"{it['label']}:{it['cut_page']}", [])}
            for it in items
        }
        for mod, its in by_modality(items).items():
            ids = write_batches(
                "J1-truth",
                form_batches(its, BATCH_SIZE["J1-truth"]),
                rubric="rubric-j1-truth.txt",
                tag=f"{a.tag}-{mod}",
                extra=extra,
            )
            n += len(ids)
    elif a.cmd == "labels":
        for role in ("L1-labeller", "L2-labeller"):
            for mod, its in by_modality(items).items():
                n += len(
                    write_batches(
                        role,
                        form_batches(its, BATCH_SIZE["label"], seed=f"{SEED}:{role}"),
                        rubric="rubric-label.txt",
                        truth=truth,
                        tag=f"{a.tag}-{mod}",
                    )
                )
    else:
        for role, order in (("RA-rater", "source_first"), ("RB-rater", "claim_first")):
            for mod, its in by_modality(items).items():
                n += len(
                    write_batches(
                        role,
                        form_batches(its, BATCH_SIZE["rater"], seed=f"{SEED}:{role}"),
                        rubric="rubric-rater.txt",
                        truth=truth,
                        tag=f"{a.tag}-{mod}",
                        order=order,
                    )
                )
    print(f"[batches] {a.cmd} items={len(items)} batches={n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
