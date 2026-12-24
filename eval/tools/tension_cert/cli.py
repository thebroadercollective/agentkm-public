"""Operator glue for the OI-380 certification instruments (PLAN rev 1.1 rows 2a-2e, 2h). Pure over files.

    python -m tension_cert.cli floor-canaries --out RR
    python -m tension_cert.cli pilot-draw     --out RR --frame RR/local-only/frame-packs.jsonl --seed S
    python -m tension_cert.cli labelpack      --out RR --pass N --ids IDS --frame F --windows W
                                              [--canaries C.jsonl ...] --salt SALT --seed S
    python -m tension_cert.cli ingest         --out RR --pass N --labels DIR [--reruns DIR]
    python -m tension_cert.cli real-canaries  --out RR --p1 P1.json --p2 P2.json --frame F
    python -m tension_cert.cli cert-draw      --out RR --frame F --decisions D --pilot-ids IDS --design J --seed S
    python -m tension_cert.cli score          --out RR --gold G --decisions D --frame F [--params J]
    python -m tension_cert.cli separation     --out RR --gold G --decisions D --frame F --random-rate R [--params J]

Committed outputs (under RR/): manifests with COUNTS and sha256 only. Everything carrying corpus text,
tension ids or labels goes to RR/local-only/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from tension_cert import canary as CN
from tension_cert import draw as D
from tension_cert import labelpack as LP
from tension_cert import labels as L
from tension_cert import scorecard as SC

REPO = Path(__file__).resolve().parents[3]


def _jsonl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _write(p: Path, obj: Any) -> str:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _frame(p: Path) -> dict[str, dict[str, Any]]:
    return {s["tension_id"]: s for s in _jsonl(p)}


def _decisions(p: Path) -> list[dict[str, Any]]:
    from km.claims.tension_adjudication.campaign import decision_records

    return decision_records(p)


def _params(p: Path | None) -> SC.Params:
    return SC.Params(**json.loads(p.read_text())) if p else SC.Params()


def cmd_floor(a) -> dict:
    pairs = _jsonl(REPO / "eval/gold/contradiction/pairs.jsonl")
    snaps = CN.floor_snapshots(pairs, seed=a.seed)
    lo = a.out / "local-only" / "floor-canaries.jsonl"
    lo.parent.mkdir(parents=True, exist_ok=True)
    lo.write_text(
        "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in snaps), encoding="utf-8"
    )
    kinds: dict[str, int] = {}
    for s in snaps:
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
    return {
        "floor_canaries": kinds,
        "sha256": hashlib.sha256(lo.read_bytes()).hexdigest(),
        "ttype_notes": sorted({s["ttype_note"] for s in snaps}),
    }


def cmd_pilot(a) -> dict:
    fr = list(_frame(a.frame).values())
    d = D.pilot_draw(fr, n=a.n, out_of_scope_n=a.oos, seed=a.seed)
    sha = _write(a.out / "local-only" / "pilot-ids.json", d.ids)
    return {"pilot": d.manifest(), "pilot_ids_file_sha256": sha, "seed": a.seed}


def cmd_labelpack(a) -> dict:
    fr = _frame(a.frame)
    ids = json.loads(a.ids.read_text())
    windows = json.loads(a.windows.read_text()) if a.windows else {}
    items = [fr[t] for t in ids]
    cans: list[dict[str, Any]] = []
    for c in a.canaries or []:
        cans += _jsonl(c)
    batches, keymap = LP.build_batches(
        items, cans, windows, salt=a.salt, seed=a.seed, batch_size=a.batch_size
    )
    m = LP.write_pass(a.out, a.pass_no, batches, keymap)
    m["items_sent"] = {b: [it["item_id"] for it in its] for b, its in batches}
    _write(a.out / "local-only" / f"pass-{a.pass_no}" / "sent.json", m.pop("items_sent"))
    return m


def cmd_ingest(a) -> dict:
    d = a.out / "local-only" / f"pass-{a.pass_no}"
    keymap = json.loads((d / "keymap.json").read_text())
    sent = json.loads((d / "sent.json").read_text())
    got = {
        b: json.loads((a.labels / f"{b}.json").read_text())
        for b in sent
        if (a.labels / f"{b}.json").exists()
    }
    reruns = None
    if a.reruns:
        reruns = {
            b: json.loads((a.reruns / f"{b}.json").read_text())
            for b in sent
            if (a.reruns / f"{b}.json").exists()
        }
    r = L.ingest_pass(got, sent, keymap, reruns=reruns)
    sha = _write(d / "labels.json", {"labels": r.labels, "canary_labels": r.canary_labels})
    return {
        "pass": a.pass_no,
        "items": len(r.labels),
        "canaries": len(r.canary_labels),
        "void_batches": len(r.void_batches),
        "unsure_by_void": r.unsure_by_void,
        "labels_sha256": sha,
    }


def cmd_real(a) -> dict:
    p1 = json.loads(a.p1.read_text())["labels"]
    p2 = json.loads(a.p2.read_text())["labels"]
    fr = _frame(a.frame)
    sel = CN.select_real(p1, p2, fr, per_cell=a.per_cell, cap=a.cap, seed=a.seed)
    snaps = []
    for t, lab in sorted(sel["canaries"].items()):
        s = dict(fr[t])
        s["label"] = lab
        s["kind"] = "canary_genuine" if lab == "genuine" else "canary_spurious"
        snaps.append(s)
    lo = a.out / "local-only" / "real-canaries.jsonl"
    lo.write_text(
        "".join(json.dumps(s, ensure_ascii=False) + "\n" for s in snaps), encoding="utf-8"
    )
    return {
        "real_canaries": len(snaps),
        "per_cell": sel["per_cell"],
        "cells_without": sel["cells_without"],
        "sha256": hashlib.sha256(lo.read_bytes()).hexdigest(),
        "labels": "PROVISIONAL (Fable-unanimous)",
    }


def cmd_cert(a) -> dict:
    import tomllib

    from km.claims.tension_adjudication.campaign import assert_log_certifiable
    from km.claims.tension_adjudication.config import TensionConfig

    cfg = TensionConfig.load(tomllib.loads((REPO / "km.toml").read_text()))
    fr = list(_frame(a.frame).values())
    dec = _decisions(a.decisions)
    d = D.cert_draw(
        fr,
        dec,
        pilot_ids=json.loads(a.pilot_ids.read_text()),
        design=json.loads(a.design.read_text()),
        seed=a.seed,
        min_sub=a.min_sub,
        keep_cross_weight=a.keep_cross_weight,
        certifiable=lambda recs: assert_log_certifiable(
            recs, door_root=cfg.door_root, config_sha=cfg.scoring_sha()
        ),
    )
    sha = _write(a.out / "local-only" / "cert-ids.json", d.ids)
    return {
        "cert": d.manifest(),
        "cert_ids_file_sha256": sha,
        "seed": a.seed,
        "decisions_sha256": hashlib.sha256(a.decisions.read_bytes()).hexdigest(),
    }


def cmd_spot(a) -> dict:
    """R-116-10: the owner's spot-check set + its BLIND packet (labelpack, no canary marking)."""
    fr = _frame(a.frame)
    acts = {r["tension_id"]: r["action"] for r in _decisions(a.decisions)}
    p1 = json.loads(a.p1.read_text())["labels"]
    p2 = json.loads(a.p2.read_text())["labels"]
    cans = [c["tension_id"] for c in _jsonl(a.canaries)] if a.canaries else []
    d = D.spotcheck_draw(
        cert_ids=json.loads(a.cert_ids.read_text()),
        actions=acts,
        p1=p1,
        p2=p2,
        canary_ids=cans,
        min_total=a.min_total,
        seed=a.seed,
    )
    sha = _write(a.out / "local-only" / "spotcheck-ids.json", d.ids)
    windows = json.loads(a.windows.read_text()) if a.windows else {}
    # every spot-check item is sent as a plain item: the owner cannot tell a canary from an item.
    batches, keymap = LP.build_batches(
        [fr[t] for t in d.ids], [], windows, salt=a.salt, seed=a.seed, batch_size=max(1, len(d.ids))
    )
    m = LP.write_pass(a.out, "spot", batches, keymap)
    return {
        "spotcheck": d.manifest(),
        "spotcheck_ids_file_sha256": sha,
        "packet": m,
        "rule": "R-116-10",
    }


def _gold_actions(a):
    gold = json.loads(a.gold.read_text())
    gold = gold.get("gold", gold)
    acts = {r["tension_id"]: r["action"] for r in _decisions(a.decisions)}
    return gold, acts, _frame(a.frame)


def cmd_score(a) -> dict:
    gold, acts, fr = _gold_actions(a)
    return SC.score(gold, acts, fr, SC.population_counts(fr, acts), _params(a.params))


def cmd_sep(a) -> dict:
    gold, acts, fr = _gold_actions(a)
    return SC.separation(gold, acts, fr, _params(a.params), random_rate=a.random_rate)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="OI-380 certification instruments")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, *args):
        p = sub.add_parser(name)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--seed", type=int, default=380)
        for spec in args:
            p.add_argument(*spec[0], **spec[1])
        p.set_defaults(fn=fn)

    P = lambda *n, **k: (n, {"type": Path, **k})  # noqa: E731
    add("floor-canaries", cmd_floor)
    add(
        "pilot-draw",
        cmd_pilot,
        P("--frame", required=True),
        (("--n",), {"type": int, "default": 150}),
        (("--oos",), {"type": int, "default": 10}),
    )
    add(
        "labelpack",
        cmd_labelpack,
        (("--pass",), {"dest": "pass_no", "type": int, "required": True}),
        P("--ids", required=True),
        P("--frame", required=True),
        P("--windows"),
        (("--canaries",), {"type": Path, "action": "append"}),
        (("--salt",), {"required": True}),
        (("--batch-size",), {"type": int, "default": 25}),
    )
    add(
        "ingest",
        cmd_ingest,
        (("--pass",), {"dest": "pass_no", "type": int, "required": True}),
        P("--labels", required=True),
        P("--reruns"),
    )
    add(
        "real-canaries",
        cmd_real,
        P("--p1", required=True),
        P("--p2", required=True),
        P("--frame", required=True),
        (("--per-cell",), {"type": int, "default": 2}),
        (("--cap",), {"type": int, "default": 30}),
    )
    add(
        "cert-draw",
        cmd_cert,
        P("--frame", required=True),
        P("--decisions", required=True),
        P("--pilot-ids", required=True),
        P("--design", required=True),
        (("--min-sub",), {"type": int, "default": 10}),
        (("--keep-cross-weight",), {"type": float, "default": 2.0}),
    )
    add(
        "score",
        cmd_score,
        P("--gold", required=True),
        P("--decisions", required=True),
        P("--frame", required=True),
        P("--params"),
    )
    add(
        "separation",
        cmd_sep,
        P("--gold", required=True),
        P("--decisions", required=True),
        P("--frame", required=True),
        P("--params"),
        (("--random-rate",), {"type": float, "required": True}),
    )
    a = ap.parse_args(argv)
    res = a.fn(a)
    _write(a.out / f"{a.cmd}.json", res)
    print(json.dumps(res, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
