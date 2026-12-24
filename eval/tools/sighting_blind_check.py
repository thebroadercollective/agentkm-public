"""R-108-22 blind "is this claim true?" cross-check — builder and scorer (session 109, lane T0 row 4). RECORD-ONLY.

build  Draw ~per_group eligible claims per group under a re-sighting key (the interim key, controller call C-3), at most
       max_per_doc per document per group, allocated across languages in proportion to what each language can supply;
       add `plants` FALSE claims (a real, undrawn eligible claim whose value is replaced by a HARD donor: same language
       and value_type, a parseable quantity keeps its unit token, from another chunk, and value_agree()s neither the
       claim's own value nor any silver fact value of its chunk — false by the pack's own labels, checked by code).
       Writes BLINDED shards (item_id, language, chunk_text, claim{entity_surface, attribute_surface, value_raw,
       modality, polarity} — no quote, no ids, no group, no votes) and a KEY file under a local-only directory
       (corpus text: never committed); prints the sha256 of every file and a manifest of COUNTS only.
score  Joins labels-NN.jsonl to the key and calls sighting_precision.blind_check_row (partial = not supported, the
       partial-as-supported reading beside it, VOID above 10 % plant "yes"), overall and per language (description).
Deterministic given --seed and --salt: ordering is by sha256, never by RNG state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import sighting_precision as sp

from km.claims.identity import recompute_value

CLAIM_VIEW = ("entity_surface", "attribute_surface", "value_raw", "modality", "polarity")
ITEM_FIELDS = ("item_id", "language", "chunk_text", "claim")


def _h(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _unit(value_type: str, value_raw: str | None) -> str:
    rv = recompute_value(value_type, value_raw) if value_type == "quantity" else None
    return str(rv[-1]) if isinstance(rv, tuple) else ""


def allocate(capacity: Mapping[str, int], total: int) -> dict[str, int]:
    """Largest-remainder allocation of ``total`` across keys in proportion to ``capacity``, never above capacity."""
    cap_sum = sum(capacity.values())
    if cap_sum <= total:
        return dict(capacity)
    raw = {k: total * v / cap_sum for k, v in capacity.items()}
    out = {k: min(int(raw[k]), capacity[k]) for k in capacity}
    for k in sorted(capacity, key=lambda k: (-(raw[k] - int(raw[k])), k)):
        if sum(out.values()) >= total:
            break
        if out[k] < capacity[k]:
            out[k] += 1
    return out


def draw(
    elig: Sequence[Mapping[str, Any]],
    groups: Mapping[str, bool],
    *,
    per_group: int,
    max_per_doc: int,
    seed: str,
) -> list[Mapping[str, Any]]:
    """<= max_per_doc per (document, group), per_group per group split across languages by drawable capacity."""
    out: list[Mapping[str, Any]] = []
    for single in (True, False):
        pool = sorted(
            (r for r in elig if groups[r["claim_id"]] is single),
            key=lambda r: _h(seed, r["claim_id"]),
        )
        per_doc: Counter[str] = Counter()
        capped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for r in pool:
            if per_doc[r["doc_id"]] < max_per_doc:
                per_doc[r["doc_id"]] += 1
                capped[r["language"]].append(r)
        quota = allocate({lang: len(v) for lang, v in capped.items()}, per_group)
        for lang in sorted(capped):
            out.extend(capped[lang][: quota[lang]])
    return out


def make_plants(
    elig: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    drawn_ids: set[str],
    silver_by_chunk: Mapping[str, list[Mapping[str, Any]]],
    *,
    n: int,
    real: Sequence[Mapping[str, Any]],
    seed: str,
) -> list[tuple[Mapping[str, Any], str]]:
    """``n`` (claim, false value) pairs; (language, value_type) mix proportional to the real draw."""
    donors: dict[tuple[str, str, str], list[tuple[str, str]]] = defaultdict(list)
    for r in records:
        key = (r["language"], r["value_type"], _unit(r["value_type"], r["value_raw"]))
        donors[key].append((r["chunk_id"], r["value_raw"]))
    mix = Counter((r["language"], r["value_type"]) for r in real)
    quota = allocate(dict(mix), n) if sum(mix.values()) > n else dict(mix)
    cands = sorted(
        (r for r in elig if r["claim_id"] not in drawn_ids),
        key=lambda r: _h(seed, "plant", r["claim_id"]),
    )
    used: Counter[tuple[str, str]] = Counter()
    per_doc: Counter[str] = Counter()
    out: list[tuple[Mapping[str, Any], str]] = []
    for r in cands:
        cell = (r["language"], r["value_type"])
        if used[cell] >= quota.get(cell, 0) or per_doc[r["doc_id"]] >= 1:
            continue
        vt = r["value_type"]
        pool = donors[(r["language"], vt, _unit(vt, r["value_raw"]))]
        ok = sorted(
            {
                v
                for ch, v in pool
                if ch != r["chunk_id"]
                and v
                and not sp.value_agree(vt, v, r["value_raw"])
                and not any(
                    sp.value_agree(vt, v, s.get("value_raw"))
                    for s in silver_by_chunk.get(r["chunk_id"], [])
                )
            },
            key=lambda v: _h(seed, "donor", r["claim_id"], v),
        )
        if not ok:
            continue
        out.append((r, ok[0]))
        used[cell] += 1
        per_doc[r["doc_id"]] += 1
        if len(out) >= n:
            break
    return out


def display_signature(item: Mapping[str, Any]) -> str:
    """What the labeller SEES for an item (chunk text + the claim view): two items with the same signature are
    indistinguishable to the labeller even when they are distinct claims (session 109: the extractor stores the same
    fact more than once as distinct claim rows)."""
    return _h(json.dumps([item["chunk_text"], item["claim"]], sort_keys=True, ensure_ascii=False))


def duplicate_census(
    items: Sequence[Mapping[str, Any]], key: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """Counts only. item_id / claim duplicates are a BUILDER DEFECT (refused in build); display-identical distinct
    claims are a property of the population, counted here (within a group and across groups)."""
    ids = Counter(i["item_id"] for i in items)
    claims = Counter((key[i]["claim_id"], key[i]["plant"]) for i in ids)
    groups: dict[str, list[str]] = defaultdict(list)
    for i in items:
        groups[display_signature(i)].append(i["item_id"])
    multi = [v for v in groups.values() if len(v) > 1]
    return {
        "items": len(items),
        "duplicate_item_ids": sum(n - 1 for n in ids.values() if n > 1),
        "duplicate_claims": sum(n - 1 for n in claims.values() if n > 1),
        "display_identical_groups": len(multi),
        "display_identical_items": sum(len(v) for v in multi),
        "display_identical_cross_group": sum(
            1 for v in multi if len({key[x]["group"] for x in v}) > 1
        ),
        "display_identical_extra_by_group": dict(
            sorted(Counter(key[x]["group"] for v in multi for x in sorted(v)[1:]).items())
        ),
    }


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
        encoding="utf-8",
    )


def build(
    *,
    pack: Path,
    frame_dir: Path,
    out_dir: Path,
    key_spec: str,
    silver_mode: str,
    per_group: int,
    max_per_doc: int,
    plants: int,
    shards: int,
    seed: str,
    salt: str,
) -> dict[str, Any]:
    frame, _, fsha = sp.read_frame(frame_dir)
    records = sp.join_pack(frame, pack)
    by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_chunk[r["chunk_id"]].append(r)
    groups, _ = sp.assign_groups(records, sp.votes_for(records, by_chunk, sp.resolve_key(key_spec)))
    elig = [r for r in records if r["claim_id"] in groups]
    silver_by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in sp.load_silver(pack, silver_mode):
        silver_by_chunk[s["chunk_id"]].append(s)
    chunk_text = {c["chunk_id"]: c["text"] for c in sp._read_jsonl(pack / "sample-chunks.jsonl")}
    real = draw(elig, groups, per_group=per_group, max_per_doc=max_per_doc, seed=seed)
    planted = make_plants(
        elig,
        records,
        {r["claim_id"] for r in real},
        silver_by_chunk,
        n=plants,
        real=real,
        seed=seed,
    )
    items, key = [], []
    for r in real:
        iid = _h(salt, r["claim_id"])[:12]
        items.append(
            {
                "item_id": iid,
                "language": r["language"],
                "chunk_text": chunk_text[r["chunk_id"]],
                "claim": {k: r.get(k) for k in CLAIM_VIEW},
            }
        )
        key.append(
            {
                "item_id": iid,
                "claim_id": r["claim_id"],
                "doc_id": r["doc_id"],
                "language": r["language"],
                "value_type": r["value_type"],
                "group": "single" if groups[r["claim_id"]] else "corr",
                "plant": False,
            }
        )
    for r, false_value in planted:
        iid = _h(salt, r["claim_id"], "plant")[:12]
        view = {k: r.get(k) for k in CLAIM_VIEW} | {"value_raw": false_value}
        items.append(
            {
                "item_id": iid,
                "language": r["language"],
                "chunk_text": chunk_text[r["chunk_id"]],
                "claim": view,
            }
        )
        key.append(
            {
                "item_id": iid,
                "claim_id": r["claim_id"],
                "doc_id": r["doc_id"],
                "language": r["language"],
                "value_type": r["value_type"],
                "group": "plant",
                "plant": True,
                "original_value": r.get("value_raw"),
                "planted_value": false_value,
            }
        )
    if len({i["item_id"] for i in items}) != len(items):
        raise RuntimeError("item_id collision")
    if len({(k["claim_id"], k["plant"]) for k in key}) != len(key):
        raise RuntimeError("a claim was drawn twice")
    census = duplicate_census(items, {k["item_id"]: k for k in key})
    items.sort(key=lambda i: _h(i["item_id"]))
    out_dir.mkdir(parents=True, exist_ok=True)
    shas: dict[str, str] = {}
    size = -(-len(items) // shards)
    for k in range(shards):
        f = out_dir / f"shard-{k + 1:02d}.jsonl"
        _write_jsonl(f, items[k * size : (k + 1) * size])
        shas[f.name] = _sha(f)
    kf = out_dir / "key.jsonl"
    _write_jsonl(kf, sorted(key, key=lambda r: r["item_id"]))
    (out_dir / "salt.txt").write_text(salt + "\n", encoding="utf-8")
    shas[kf.name] = _sha(kf)
    return {
        "status": "RECORD-ONLY (R-108-22) - blind-check build manifest; counts and shas only, no corpus text",
        "frame_sha256": fsha,
        "draw_key": key_spec,
        "silver_mode_for_plant_check": silver_mode,
        "seed": seed,
        "items": len(items),
        "shards": shards,
        "real_by_group_language": dict(
            sorted(Counter(f"{r['group']}:{r['language']}" for r in key if not r["plant"]).items())
        ),
        "real_max_per_doc_per_group": max(
            Counter((r["doc_id"], r["group"]) for r in key if not r["plant"]).values()
        ),
        "plants": len(planted),
        "plants_by_language_value_type": dict(
            sorted(Counter(f"{r['language']}:{r['value_type']}" for r in key if r["plant"]).items())
        ),
        "real_value_type_mix": dict(
            sorted(Counter(r["value_type"] for r in key if not r["plant"]).items())
        ),
        "duplicates": census,
        "sha256": shas,
    }


def score(
    *,
    key_path: Path,
    labels: Sequence[Path],
    matcher_delta: float,
    shards: Sequence[Path] = (),
) -> dict[str, Any]:
    """The pre-registered row: EVERY drawn claim counts once (the unit is the claim; no claim is drawn twice — build
    refuses it). With ``shards``, the duplicate census and a SENSITIVITY row that collapses display-identical items
    within a group to one (the labeller could not tell them apart, so they are one judgement)."""
    key = {r["item_id"]: r for r in sp._read_jsonl(key_path)}
    lab: dict[str, str] = {}
    for f in labels:
        for r in sp._read_jsonl(f):
            if r["item_id"] in lab:
                raise ValueError(f"item {r['item_id']} labelled twice")
            lab[r["item_id"]] = str(r["label"]).strip().lower()
    missing = sorted(set(key) - set(lab))
    body: dict[str, Any] = {
        "status": "RECORD-ONLY (R-108-22); never enters the R-108-21 rule",
        "unlabelled": len(missing),
        "unknown_labelled_items": len(set(lab) - set(key)),
        "labels_by_group": {
            g: dict(
                sorted(
                    Counter(lab[i] for i, r in key.items() if r["group"] == g and i in lab).items()
                )
            )
            for g in ("single", "corr", "plant")
        },
    }
    body.update(_rows(key, lab, matcher_delta, set(key)))
    body["void"] = body["all"]["void"]
    if shards:
        items = [i for f in shards for i in sp._read_jsonl(f)]
        body["duplicates"] = duplicate_census(items, key)
        keep: dict[tuple[str, str], str] = {}
        for i in sorted(items, key=lambda i: i["item_id"]):
            keep.setdefault((key[i["item_id"]]["group"], display_signature(i)), i["item_id"])
        sens = _rows(key, lab, matcher_delta, set(keep.values()))
        body["sensitivity_display_dedupe_within_group"] = {"all": sens["all"]}
    return body


def _rows(
    key: Mapping[str, Mapping[str, Any]],
    lab: Mapping[str, str],
    matcher_delta: float,
    use: set[str],
) -> dict[str, Any]:
    body: dict[str, Any] = {}
    for scope in ["all", *sorted({r["language"] for r in key.values()})]:
        rows = [
            r
            for r in key.values()
            if r["item_id"] in lab
            and r["item_id"] in use
            and (scope == "all" or r["language"] == scope)
        ]
        body[scope] = sp.blind_check_row(
            labels=[(r["group"], lab[r["item_id"]]) for r in rows if not r["plant"]],
            plants=[lab[r["item_id"]] for r in rows if r["plant"]],
            matcher_delta=matcher_delta,
        ) | {
            "n_single": sum(1 for r in rows if r["group"] == "single"),
            "n_corr": sum(1 for r in rows if r["group"] == "corr"),
            "n_plants": sum(1 for r in rows if r["plant"]),
        }
    return body


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--pack", required=True)
    b.add_argument("--frame", required=True)
    b.add_argument("--out-dir", required=True, help="a local-only directory (corpus text)")
    b.add_argument("--key", default="interim_t1")
    b.add_argument(
        "--silver", default="prefinal", choices=["final", "prefinal", "prefinal+additions"]
    )
    b.add_argument("--per-group", type=int, default=250)
    b.add_argument("--max-per-doc", type=int, default=3)
    b.add_argument("--plants", type=int, default=60)
    b.add_argument("--shards", type=int, default=8)
    b.add_argument("--seed", default="r108-22")
    b.add_argument(
        "--salt", default=None, help="default: 16 random bytes, written to <out-dir>/salt.txt"
    )
    s = sub.add_parser("score")
    s.add_argument("--key-file", required=True)
    s.add_argument("--labels", nargs="+", required=True)
    s.add_argument(
        "--matcher-delta", type=float, required=True, help="the reading's delta_stratified"
    )
    s.add_argument(
        "--shards", nargs="*", default=[], help="the blinded shards: duplicate census + sensitivity"
    )
    s.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "build":
        if "local-only" not in Path(a.out_dir).parts:
            print(
                "refused: --out-dir must be a local-only directory (corpus text)", file=sys.stderr
            )
            return 2
        m = build(
            pack=Path(a.pack),
            frame_dir=Path(a.frame),
            out_dir=Path(a.out_dir),
            key_spec=a.key,
            silver_mode=a.silver,
            per_group=a.per_group,
            max_per_doc=a.max_per_doc,
            plants=a.plants,
            shards=a.shards,
            seed=a.seed,
            salt=a.salt or os.urandom(16).hex(),
        )
        print(json.dumps(m, indent=2, sort_keys=True))
        return 0
    body = score(
        key_path=Path(a.key_file),
        labels=[Path(x) for x in a.labels],
        matcher_delta=a.matcher_delta,
        shards=[Path(x) for x in a.shards],
    )
    Path(a.out).write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": body["status"], "void": body["void"], "out": a.out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
