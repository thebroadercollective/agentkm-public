"""Diagnostic-sitting draw (session 43) — program design §4 item 3, D-IMPL-193.

Draws the ~80-item DIAGNOSTIC gold from the frozen session-42 3k slice:

  slot 1 (30) — disputes: every cross-arm confident-action change (winner-vs-runner-up
                both-confident, winner-vs-baseline both-confident, winner-new-confident)
                plus baseline-confident -> winner-abstain demotions, allocated
                largest-remainder across demotion mechanism cells;
  slot 2 (30) — winner confident merges: half from containment/URI-signal-bearing
                pairs (rule 3's error class, sampled where it would hide), half from
                the rest;
  slot 3 (20) — random anchor: seeded-uniform winner confident verdicts.

Selection is seeded and deterministic from the slice artifacts alone; the only live
reads are the open-status/entity-presence check (point-indexed, OI-201) and the pack
render through the frozen D8 path (``adjudication_gold_draw.render_pack``). Blinding:
packs and digests never disclose an arm's verdict, the slot, or the mechanism —
presentation order is a seeded shuffle; ``diag_slot``/``diag_cell`` live only in the
manifest for post-sitting scoring.

This gold is DIAGNOSTIC (selected on machine behavior): it sizes the risk and picks
the final winner. It NEVER enters a certification denominator.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from adjudication_gold_draw import DrawnItem, render_pack
from candidate_floors import _tokens, is_uri_literal

CONFIDENT = {"merge", "reject"}
WINNER = "f6-f2-m3-verifier-stack"
RUNNER_UP = "f6-m3-verifier-stack"
BASELINE = "baseline-production"
SLOTS = {"disputes": 30, "winner_merges": 30, "random_anchor": 20}


def load_decisions(slice_dir: Path, arm: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    with (slice_dir / arm / "decisions.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                r = json.loads(line)
                out[r["pair_key"]] = r
    return out


def load_slice_manifest(slice_dir: Path) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    with (slice_dir / "manifest.jsonl").open(encoding="utf-8") as fh:
        header = json.loads(fh.readline())
        if not header.get("_header"):
            raise ValueError("slice manifest: first line must be the header")
        for line in fh:
            if line.strip():
                r = json.loads(line)
                rows[r["pair_key"]] = r
    return rows


def has_signal(row: dict) -> bool:
    """Blanket containment (either direction) or URI-literal asymmetry on canonical names."""
    ln = row["left"]["canonical_name"]
    rn = row["right"]["canonical_name"]
    lt, rt = set(_tokens(ln)), set(_tokens(rn))
    contain = bool(lt) and bool(rt) and (lt < rt or rt < lt)
    return contain or (is_uri_literal(ln) != is_uri_literal(rn))


def demotion_cell(w: dict, b: dict) -> str:
    """Mechanism cell for a baseline-confident -> winner-abstain demotion."""
    extra = w.get("extra") or {}
    vp = extra.get("verifier_pass") or {}
    if b["action"] == "reject":
        return "reject_to_abstain"
    if vp.get("demoted"):
        return "verifier_merge"
    if w.get("override"):
        return "m3_merge"
    return "other_merge"


def largest_remainder(pools: dict[str, int], total: int) -> dict[str, int]:
    """Allocate `total` across cells proportionally to pool size (deterministic)."""
    pop = sum(pools.values())
    if pop <= total:
        return dict(pools)
    quotas = {k: total * v / pop for k, v in pools.items()}
    alloc = {k: int(q) for k, q in quotas.items()}
    for k in sorted(pools, key=lambda k: (-(quotas[k] - alloc[k]), k)):
        if sum(alloc.values()) >= total:
            break
        if alloc[k] < pools[k]:
            alloc[k] += 1
    return alloc


def build_pools(
    manifest: dict[str, dict], W: dict[str, dict], R: dict[str, dict], B: dict[str, dict]
) -> tuple[dict[str, list[str]], list[str], list[str], list[str], list[str]]:
    """-> (slot-1 demotion cells, forced, wr_boundary, signal merges, winner-confident)."""
    keys = sorted(manifest)
    if set(keys) != set(W) or set(keys) != set(R) or set(keys) != set(B):
        raise ValueError("slice manifest and arm decisions do not cover the same pair_keys")
    forced: list[str] = []
    cells: dict[str, list[str]] = {
        "m3_merge": [],
        "verifier_merge": [],
        "other_merge": [],
        "reject_to_abstain": [],
    }
    wr_boundary: list[str] = []
    # Cells are MUTUALLY EXCLUSIVE (one classification per pair, priority order below) —
    # a pair can be both a W-vs-R boundary dispute AND a W-vs-B demotion; it is drawn
    # once, under the higher-priority label. Scoring reads the arms' actions directly,
    # so no analysis loses the pair.
    for k in keys:
        w, r, b = W[k]["action"], R[k]["action"], B[k]["action"]
        if w in CONFIDENT and r in CONFIDENT and w != r:
            forced.append(k)  # winner-vs-runner-up both-confident
        elif w in CONFIDENT and b in CONFIDENT and w != b:
            forced.append(k)  # winner-vs-baseline both-confident
        elif w in CONFIDENT and b not in CONFIDENT:
            forced.append(k)  # winner-new-confident
        elif w != r:
            # review MUST-FIX 3: every remaining winner-vs-runner-up action difference
            # is a live dispute between the two finalists — forced in, not slot-3 chance.
            wr_boundary.append(k)
        elif b in CONFIDENT and w not in CONFIDENT:
            cells[demotion_cell(W[k], B[k])].append(k)
    merges = [k for k in keys if W[k]["action"] == "merge"]
    signal = [k for k in merges if has_signal(manifest[k])]
    confident = [k for k in keys if W[k]["action"] in CONFIDENT]
    return cells, forced, wr_boundary, signal, confident


def draw(
    manifest: dict[str, dict],
    W: dict[str, dict],
    R: dict[str, dict],
    B: dict[str, dict],
    seed: str,
) -> tuple[list[dict], dict[tuple[str, str], int]]:
    """-> (candidate lists per slot cell, planned n per cell); selection = the DB check."""
    rng = random.Random(seed)
    cells, forced, wr_boundary, signal, confident = build_pools(manifest, W, R, B)

    plan: list[dict] = []  # [{pair_key, slot, cell, order}] candidates in priority order
    cell_plan: dict[tuple[str, str], int] = {}
    taken: set[str] = set()

    def add_cell(slot: str, cell: str, pool: list[str], n: int) -> None:
        cell_plan[(slot, cell)] = n
        pool = [k for k in pool if k not in taken]
        rng.shuffle(pool)
        for i, k in enumerate(pool):
            plan.append({"pair_key": k, "slot": slot, "cell": cell, "wanted": i < n})
        for k in pool[:n]:
            taken.add(k)

    # slot 1: forced disputes + forced winner-vs-runner-up boundary + largest-remainder demotions
    add_cell("disputes", "confident_change", sorted(forced), len(forced))
    add_cell("disputes", "wr_boundary", sorted(wr_boundary), len(wr_boundary))
    alloc = largest_remainder(
        {c: len(v) for c, v in cells.items()},
        SLOTS["disputes"] - len(forced) - len(wr_boundary),
    )
    for cell in sorted(cells):
        add_cell("disputes", cell, sorted(cells[cell]), alloc.get(cell, 0))
    # slot 2: 15 signal + 15 rest of winner confident merges
    merges = [k for k in confident if W[k]["action"] == "merge"]
    n_sig = min(SLOTS["winner_merges"] // 2, len([k for k in signal if k not in taken]))
    add_cell("winner_merges", "signal", sorted(signal), n_sig)
    add_cell(
        "winner_merges",
        "nonsignal",
        sorted(set(merges) - set(signal)),
        SLOTS["winner_merges"] - n_sig,
    )
    # slot 3: random anchor over all winner-confident verdicts
    add_cell("random_anchor", "uniform", sorted(confident), SLOTS["random_anchor"])
    return plan, cell_plan


def select_open(
    conn,
    plan: list[dict],
    cell_plan: dict[tuple[str, str], int],
    manifest: dict[str, dict],
) -> tuple[list[dict], list[dict]]:
    """Walk each cell's seeded order, keeping the first n OPEN items; journal substitutions."""
    selected: list[dict] = []
    substitutions: list[dict] = []
    chosen: set[str] = set()
    by_cell: dict[tuple[str, str], list[dict]] = {(sc): [] for sc in cell_plan}
    for c in plan:
        by_cell[(c["slot"], c["cell"])].append(c)
    for (slot, cell), cands in by_cell.items():
        n = cell_plan[(slot, cell)]
        kept = 0
        for c in cands:
            if kept >= n:
                break
            k = c["pair_key"]
            if k in chosen:
                continue
            row = manifest[k]
            ok = conn.execute(
                sa.text(
                    "SELECT (SELECT status FROM km.review_items WHERE item_id = :i) AS st,"
                    " (SELECT count(*) FROM km.entities"
                    "  WHERE entity_id IN (:l, :r) AND status <> 'merged') AS ents"
                ),
                {"i": row["item_id"], "l": row["left_entity_id"], "r": row["right_entity_id"]},
            ).one()
            if ok.st == "open" and ok.ents == 2:
                selected.append({"pair_key": k, "slot": slot, "cell": cell})
                chosen.add(k)
                kept += 1
            else:
                substitutions.append(
                    {
                        "pair_key": k,
                        "slot": slot,
                        "cell": cell,
                        "status": ok.st,
                        "entities_present": ok.ents,
                        "wanted": bool(c["wanted"]),
                    }
                )
        if kept < n:
            substitutions.append({"slot": slot, "cell": cell, "shortfall": n - kept})
    return selected, substitutions


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--slice-dir", type=Path, default=Path("eval/reports/session-42/slice-3k"))
    ap.add_argument("--out", type=Path, default=Path("eval/reports/session-43/diag-sitting/gold"))
    ap.add_argument("--seed", default="diag-s43")
    ap.add_argument("--dry-run", action="store_true", help="print stats; write nothing")
    ap.add_argument("--allow-any-db", action="store_true", help="permit a non-production DSN")
    args = ap.parse_args(argv)

    dsn = os.environ["KM_DATABASE_URL"]
    if not args.allow_any_db and ("/km_test" in dsn or "/km_e2e" in dsn):
        print("refusing: the diagnostic draw runs against production km only", file=sys.stderr)
        return 2
    if args.out.exists() and any(args.out.iterdir()):
        print(f"refusing: {args.out} exists and is not empty (no silent re-draw)", file=sys.stderr)
        return 2

    manifest = load_slice_manifest(args.slice_dir)
    W = load_decisions(args.slice_dir, WINNER)
    R = load_decisions(args.slice_dir, RUNNER_UP)
    B = load_decisions(args.slice_dir, BASELINE)
    plan, cell_plan = draw(manifest, W, R, B, args.seed)

    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )
    with engine.connect() as conn:
        conn.execute(sa.text("SET statement_timeout = '30s'"))
        selected, substitutions = select_open(conn, plan, cell_plan, manifest)

        by_slot: dict[str, int] = {}
        by_cell: dict[str, int] = {}
        for s in selected:
            by_slot[s["slot"]] = by_slot.get(s["slot"], 0) + 1
            by_cell[f"{s['slot']}:{s['cell']}"] = by_cell.get(f"{s['slot']}:{s['cell']}", 0) + 1
        print(f"selected {len(selected)} · slots {json.dumps(by_slot)}")
        print(f"cells {json.dumps(by_cell)}")
        real_subs = [s for s in substitutions if "shortfall" not in s]
        shortfalls = [s for s in substitutions if "shortfall" in s]
        print(f"substituted {len([s for s in real_subs if s['wanted']])} · shortfalls {shortfalls}")
        if args.dry_run:
            return 0

        # presentation order: seeded shuffle over the selected set (blinding)
        order = list(selected)
        random.Random(args.seed + ":presentation").shuffle(order)

        args.out.mkdir(parents=True, exist_ok=True)
        items: list[DrawnItem] = []
        snapshot_drift: list[dict] = []
        for rank, sel in enumerate(order, 1):
            row = manifest[sel["pair_key"]]
            # advisory 7: the arms judged the frozen snapshot; the owner judges live
            # entity_block state. Journal any name/claim-count drift between the two.
            for side in ("left", "right"):
                snap = row[side]
                live = conn.execute(
                    sa.text(
                        "SELECT canonical_name, claim_count FROM km.entities WHERE entity_id = :e"
                    ),
                    {"e": row[f"{side}_entity_id"]},
                ).one()
                if (
                    live.canonical_name != snap["canonical_name"]
                    or live.claim_count != snap["claim_count"]
                ):
                    snapshot_drift.append(
                        {
                            "pair_key": row["pair_key"],
                            "side": side,
                            "snapshot": {
                                "canonical_name": snap["canonical_name"],
                                "claim_count": snap["claim_count"],
                            },
                            "live": {
                                "canonical_name": live.canonical_name,
                                "claim_count": live.claim_count,
                            },
                        }
                    )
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

    header = {
        "_header": True,
        "kind": "diagnostic-sitting",
        "seed": args.seed,
        "drawn_at": datetime.now(UTC).isoformat(),
        "total": len(items),
        "by_slot": by_slot,
        "by_cell": by_cell,
        "slice_dir": str(args.slice_dir),
        "note": (
            "DIAGNOSTIC gold (design §4 item 3): selected on machine behavior; sizes risk "
            "and picks the final winner; NEVER a certification denominator. diag_slot/"
            "diag_cell are scoring metadata — packs and digests stay blind to them."
        ),
    }
    slot_of = {s["pair_key"]: s for s in selected}
    with (args.out / "manifest.jsonl").open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(header, ensure_ascii=False, default=str) + "\n")
        for item in items:
            d = dict(item.__dict__)
            d["diag_slot"] = slot_of[item.pair_key]["slot"]
            d["diag_cell"] = slot_of[item.pair_key]["cell"]
            fh.write(json.dumps(d, ensure_ascii=False, default=str) + "\n")
    (args.out / "draw-journal.json").write_text(
        json.dumps(
            {
                "seed": args.seed,
                "substitutions": substitutions,
                "snapshot_drift": snapshot_drift,
                "pools": {
                    "forced_disputes": len([c for c in plan if c["cell"] == "confident_change"]),
                    "winner_confident_merges": len([k for k in W if W[k]["action"] == "merge"]),
                    "winner_confident": len([k for k in W if W[k]["action"] in CONFIDENT]),
                },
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
