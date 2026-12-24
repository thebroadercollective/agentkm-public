"""Delta-sitting draw (session 43) — decision packet §5 step 6.

A CENSUS of the certification candidate's verdict delta on the frozen 3k slice:
every pair where `f7-stack`'s slice verdict differs from the prior winner's s42
verdict (the M6/M7 demotions plus any residual traffic), EXCLUDING pairs the owner
already judged in the diag-80 sitting — those verdicts are REUSED, never re-asked.

Deterministic (no sampling, no seed): the delta is what it is. Presentation order is
a stable shuffle keyed on pair_key sha so the owner cannot infer mechanism from
grouping. Packs render through the frozen D8 path; the sitting runs through the
existing `adjudication_gold_sit.py`. DIAGNOSTIC gold — never a certification
denominator.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from adjudication_gold_draw import DrawnItem, render_pack

CONFIDENT = {"merge", "reject"}


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def load_decisions(path: Path) -> dict[str, dict]:
    return {r["pair_key"]: r for r in load_jsonl(path)}


def compute_delta(
    manifest: dict[str, dict],
    new_arm: dict[str, dict],
    old_arm: dict[str, dict],
    judged_pair_keys: set[str],
) -> tuple[list[dict], list[dict]]:
    """-> (unjudged delta rows, already-judged delta rows [reused verdicts])."""
    delta: list[dict] = []
    reused: list[dict] = []
    for k in sorted(manifest):
        new_a, old_a = new_arm[k]["action"], old_arm[k]["action"]
        if new_a == old_a:
            continue
        row = {
            **manifest[k],
            "delta": {
                "old_action": old_a,
                "new_action": new_a,
                "new_override": new_arm[k].get("override") or "",
            },
        }
        (reused if k in judged_pair_keys else delta).append(row)
    return delta, reused


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--slice-manifest",
        type=Path,
        default=Path("eval/reports/session-42/slice-3k/manifest.jsonl"),
    )
    ap.add_argument(
        "--new-decisions",
        type=Path,
        default=Path("eval/reports/session-43/slice-f7/f7-stack/decisions.jsonl"),
    )
    ap.add_argument(
        "--old-decisions",
        type=Path,
        default=Path("eval/reports/session-42/slice-3k/f6-f2-m3-verifier-stack/decisions.jsonl"),
    )
    ap.add_argument(
        "--diag-gold", type=Path, default=Path("eval/reports/session-43/diag-sitting/gold")
    )
    ap.add_argument("--out", type=Path, default=Path("eval/reports/session-43/delta-sitting/gold"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-any-db", action="store_true")
    args = ap.parse_args(argv)

    dsn = os.environ["KM_DATABASE_URL"]
    if not args.allow_any_db and ("/km_test" in dsn or "/km_e2e" in dsn):
        print("refusing: the delta draw runs against production km only", file=sys.stderr)
        return 2
    if args.out.exists() and any(args.out.iterdir()):
        print(f"refusing: {args.out} exists and is not empty", file=sys.stderr)
        return 2

    manifest: dict[str, dict] = {}
    with args.slice_manifest.open(encoding="utf-8") as fh:
        header = json.loads(fh.readline())
        if not header.get("_header"):
            raise ValueError("slice manifest: first line must be the header")
        for line in fh:
            if line.strip():
                r = json.loads(line)
                manifest[r["pair_key"]] = r

    new_arm = load_decisions(args.new_decisions)
    old_arm = load_decisions(args.old_decisions)
    if set(new_arm) != set(manifest) or set(old_arm) != set(manifest):
        raise ValueError("arm decisions do not cover the manifest's pair_keys exactly")

    diag_items = load_jsonl(args.diag_gold / "manifest.jsonl")[1:]
    diag_verdicts = {v["item_id"]: v for v in load_jsonl(args.diag_gold / "verdicts.jsonl")}
    judged = {it["pair_key"] for it in diag_items if it["item_id"] in diag_verdicts}
    verdict_by_pair = {
        it["pair_key"]: diag_verdicts[it["item_id"]]["verdict"]
        for it in diag_items
        if it["item_id"] in diag_verdicts
    }

    delta, reused = compute_delta(manifest, new_arm, old_arm, judged)
    trans: dict[str, int] = {}
    for row in delta + reused:
        t = f"{row['delta']['old_action']}->{row['delta']['new_action']}"
        trans[t] = trans.get(t, 0) + 1
    print(
        f"delta census: {len(delta) + len(reused)} pairs "
        f"({len(reused)} already owner-judged, reused; {len(delta)} to sit) · {json.dumps(trans)}"
    )
    for row in reused:
        print(
            f"  reused: «{row['left']['canonical_name'][:30]}» ↔ "
            f"«{row['right']['canonical_name'][:30]}» owner={verdict_by_pair[row['pair_key']]}"
        )
    if args.dry_run:
        return 0

    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )
    substitutions: list[dict] = []
    kept: list[dict] = []
    with engine.connect() as conn:
        conn.execute(sa.text("SET statement_timeout = '30s'"))
        for row in delta:
            ok = conn.execute(
                sa.text(
                    "SELECT (SELECT status FROM km.review_items WHERE item_id = :i) AS st,"
                    " (SELECT count(*) FROM km.entities"
                    "  WHERE entity_id IN (:l, :r) AND status <> 'merged') AS ents"
                ),
                {"i": row["item_id"], "l": row["left_entity_id"], "r": row["right_entity_id"]},
            ).one()
            if ok.st == "open" and ok.ents == 2:
                kept.append(row)
            else:
                substitutions.append(
                    {"pair_key": row["pair_key"], "status": ok.st, "entities_present": ok.ents}
                )
        order = sorted(
            kept, key=lambda r: hashlib.sha256(("delta:" + r["pair_key"]).encode()).hexdigest()
        )
        args.out.mkdir(parents=True, exist_ok=True)
        items: list[DrawnItem] = []
        for rank, row in enumerate(order, 1):
            item = DrawnItem(
                item_id=row["item_id"],
                stratum=row["stratum"],
                decile=None,
                score=row.get("score"),
                source=row.get("source") or row.get("producer") or "",
                decision_path=row.get("decision_path"),
                impact=float(row.get("impact") or 0.0),
                combined_claims=int(row.get("combined_claims") or 0),
                left_entity_id=row["left_entity_id"],
                right_entity_id=row["right_entity_id"],
                pair_key=row["pair_key"],
                left=row["left"],
                right=row["right"],
            )
            item.pack_file = f"pack-{rank:03d}-{item.item_id[:8]}.md"
            (args.out / item.pack_file).write_text(render_pack(conn, item, rank), encoding="utf-8")
            items.append(item)

    header_out = {
        "_header": True,
        "kind": "delta-sitting",
        "drawn_at": datetime.now(UTC).isoformat(),
        "total": len(items),
        "transitions": trans,
        "reused_judged": len(reused),
        "dropped_not_open": len(substitutions),
        "note": (
            "CENSUS of the f7-stack-vs-prior-winner slice verdict delta, minus diag-80 "
            "judged pairs (verdicts reused). DIAGNOSTIC gold; blinding: packs do not "
            "disclose the transition or mechanism (delta metadata is scoring-only)."
        ),
    }
    delta_of = {r["pair_key"]: r["delta"] for r in kept}
    with (args.out / "manifest.jsonl").open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(header_out, ensure_ascii=False, default=str) + "\n")
        for item in items:
            d = dict(item.__dict__)
            d["delta"] = delta_of[item.pair_key]
            fh.write(json.dumps(d, ensure_ascii=False, default=str) + "\n")
    (args.out / "draw-journal.json").write_text(
        json.dumps(
            {
                "transitions": trans,
                "reused": [
                    {
                        "pair_key": r["pair_key"],
                        "delta": r["delta"],
                        "owner_verdict": verdict_by_pair[r["pair_key"]],
                    }
                    for r in reused
                ],
                "dropped_not_open": substitutions,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {len(items)} packs + manifest under {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
