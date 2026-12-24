"""Certification gold draw — the prereg §1, D-IMPL-195 / D-IMPL-197 (c).

Draws a yield-sized certification gold, snapshot-at-draw, from open entity_merge pairs
that were NEVER loop/slice-scored and never human-touched. The size, the output
directory, the seed and the predicate pin are NOT CLI values: they are constants on an
``Attempt`` row in ``ATTEMPTS``, selected by ``--campaign``.

  * ``cert-s43``          — attempt 1 (session 43): 450 = 158 signal + 292 nonsignal.
  * ``cert-s45-attempt2`` — attempt 2 (session 45): 300 = 60 signal + 240 nonsignal,
    rule 1 only (D-IMPL-197 (c)), with attempt 1's 450 pair_keys excluded explicitly.

Reuses the reviewed machinery whole: `adjudication_slice_draw.draw_slice` (pooled
seeded draw + snapshots + pair_key exclusion + human-touched screen) for a LARGE
pool, then stratifies locally by the PINNED signal predicate
(`candidate_floors.name_blanket_containment` @ the prereg's recorded sha) and
renders owner packs through the frozen D8 path. Class labels are journaled on every
row AT DRAW TIME — the 1a/1b denominators exist before any verdict does.

Exclusions: `--exclude-keys` (scored-keys.txt) ∪ the 54 holdout keys ∪ the attempt's
extra exclusion manifests ∪ human-touched
(all prior sittings land there via the real review path).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from adjudication_gold_draw import DrawnItem, render_pack
from adjudication_slice_draw import draw_slice, load_scored_keys
from candidate_floors import name_blanket_containment

#: MF-3: the prereg's predicate pin — sha256 of candidate_floors.py content. The draw
#: REFUSES to run if the working-tree predicate file drifted from the pinned content.
PREDICATE_FILE = Path("eval/tools/candidate_floors.py")

POOL = 3500  # ~16% signal share measured on the slice → ~560 signal candidates
HOLDOUT_KEYS = Path("eval/gold/resolution/adjudication/gold-2026-08-holdout/holdout.keys")


@dataclass(frozen=True)
class Attempt:
    """One pre-registered certification draw. Every field is a PIN, never a CLI value.

    Adding an attempt = adding a row here in the same commit as its pre-registration
    document; the CLI only *selects* a row (``--campaign``), so no invocation can move
    a target, a predicate sha, or an output directory.
    """

    campaign: str
    predicate_sha16: str
    predicate_pin_text: str
    targets: dict[str, int]
    out: Path
    pool: int = POOL
    #: Belt-and-braces exclusion: earlier attempts' manifests, read for their pair_keys.
    #: These keys are already in scored-keys.txt; loading them explicitly makes the
    #: never-reused property independent of that file's upkeep.
    extra_exclusion_manifests: tuple[Path, ...] = ()

    @property
    def total(self) -> int:
        return sum(self.targets.values())


ATTEMPTS: dict[str, Attempt] = {
    # Attempt 1 (session 43, D-IMPL-195). Frozen: its scorecard must stay reproducible.
    "cert-s43": Attempt(
        campaign="cert-s43",
        predicate_sha16="3a8940e72d840c83",
        predicate_pin_text="candidate_floors.name_blanket_containment @ caf5403acbdc",
        targets={"signal": 158, "nonsignal": 292},
        out=Path("eval/reports/session-43/cert/gold"),
    ),
    # Attempt 2 (session 45, D-IMPL-197 (c)): a SHORT fresh gold for rule 1 only, on
    # f8-attempt2. 300 = 60 signal + 240 nonsignal — the pre-execution review's MF-3,
    # accepted: total stays 300, mass moves to nonsignal (1b's denominator is the
    # nonsignal-merge count, so the n<30 "attempt consumed" tail shrinks).
    "cert-s45-attempt2": Attempt(
        campaign="cert-s45-attempt2",
        predicate_sha16="7b5f10d1fca3493f",
        predicate_pin_text=(
            "candidate_floors.name_blanket_containment @ d974512 (sha 7b5f10d1fca3493f)"
        ),
        targets={"signal": 60, "nonsignal": 240},
        out=Path("eval/reports/session-45/cert-attempt-2/gold"),
        extra_exclusion_manifests=(Path("eval/reports/session-43/cert/gold/manifest.jsonl"),),
    ),
}

#: Back-compat alias: attempt 1's quotas, the value this module exported before the
#: registry existed. The live code paths read ``attempt.targets``.
TARGET = ATTEMPTS["cert-s43"].targets


def manifest_pair_keys(path: Path) -> set[str]:
    """pair_keys of a cert manifest's non-header rows (the header carries none)."""
    keys: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("_header"):
            continue
        if row.get("pair_key"):
            keys.add(row["pair_key"])
    return keys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--campaign", default="cert-s43", choices=sorted(ATTEMPTS))
    ap.add_argument("--seed", default=None, help="defaults to the campaign (the pinned seed)")
    ap.add_argument(
        "--exclude-keys",
        type=Path,
        default=Path("eval/reports/session-41/candidate-loop/scored-keys.txt"),
    )
    ap.add_argument("--out", type=Path, default=None, help="defaults to the attempt's pinned dir")
    ap.add_argument("--pool", type=int, default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-any-db", action="store_true")
    args = ap.parse_args(argv)

    attempt = ATTEMPTS[args.campaign]
    targets = attempt.targets
    if args.seed is None:
        args.seed = attempt.campaign
    if args.out is None:
        args.out = attempt.out
    if args.pool is None:
        args.pool = attempt.pool

    dsn = os.environ["KM_DATABASE_URL"]
    if not args.allow_any_db and ("/km_test" in dsn or "/km_e2e" in dsn):
        print("refusing: the certification gold is drawn from production km only", file=sys.stderr)
        return 2
    if args.out.exists() and any(args.out.iterdir()):
        print(f"refusing: {args.out} exists and is not empty (ONE attempt)", file=sys.stderr)
        return 2

    actual = hashlib.sha256(PREDICATE_FILE.read_bytes()).hexdigest()[:16]
    if actual != attempt.predicate_sha16:
        print(
            f"refusing: candidate_floors.py sha {actual} != pinned {attempt.predicate_sha16} "
            "(MF-3 — the class predicate drifted from the prereg's pin)",
            file=sys.stderr,
        )
        return 2
    scored = load_scored_keys(args.exclude_keys)
    holdout = {k.strip() for k in HOLDOUT_KEYS.read_text().splitlines() if k.strip()}
    extra: dict[str, int] = {}
    extra_keys: set[str] = set()
    for man in attempt.extra_exclusion_manifests:
        got = manifest_pair_keys(man)
        extra[str(man)] = len(got)
        extra_keys |= got
    exclude = scored | holdout | extra_keys

    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )
    with engine.connect() as conn:
        conn.execute(sa.text("SET statement_timeout = '180s'"))
        pool = draw_slice(
            conn,
            campaign=args.campaign,
            seed=args.seed,
            n=args.pool,
            scored_keys=exclude,
            screen_human_touched=True,
        )
        by_class: dict[str, list] = {"signal": [], "nonsignal": []}
        for it in pool.items:
            cls = (
                "signal"
                if name_blanket_containment(it.left["canonical_name"], it.right["canonical_name"])
                else "nonsignal"
            )
            by_class[cls].append(it)
        rng = random.Random(args.seed + ":stratify")
        picked: list[tuple[str, object]] = []
        shortfalls: dict[str, int] = {}
        shuffled: dict[str, list] = {}
        for cls in ("signal", "nonsignal"):
            cand = list(by_class[cls])
            rng.shuffle(cand)
            shuffled[cls] = cand
            take = cand[: targets[cls]]
            if len(take) < targets[cls]:
                shortfalls[cls] = targets[cls] - len(take)
            picked += [(cls, it) for it in take]
        # prereg §1: a signal shortfall is FILLED from nonsignal and journaled —
        # class labels, not the quota, define the denominators. Review MF-1: the fill
        # comes from the SHUFFLED remainder (disjoint from the taken slice by
        # construction), never the unshuffled pool.
        if shortfalls.get("signal"):
            fill = shuffled["nonsignal"][targets["nonsignal"] :][: shortfalls["signal"]]
            picked += [("nonsignal", it) for it in fill]
        ids = [it.item_id for _, it in picked]
        keys = [it.pair_key for _, it in picked]
        if len(set(ids)) != len(ids) or len(set(keys)) != len(keys):
            raise SystemExit("duplicate item_id/pair_key in the cert draw — refusing (MF-1/S-3)")
        # S-4: the extra-exclusion manifests are belt-and-braces over scored-keys.txt.
        # `absent from scored-keys` is the diagnostic: 0 = scored-keys already covered
        # every earlier-attempt key (expected); >0 = scored-keys upkeep has a hole and
        # this explicit exclusion is the only thing keeping the draw never-reused.
        extra_absent = len(extra_keys - scored)
        print(
            f"pool {len(pool.items)} (fetched {pool.candidates_fetched}, "
            f"human-touched excluded {pool.human_touched_excluded}, "
            f"scored-key excluded {len(pool.excluded_by_scored_key)}) → "
            f"extra-excluded {len(extra_keys)} keys from {len(extra)} manifest(s) "
            f"(absent from scored-keys {extra_absent}, expected 0) → "
            f"classes signal {len(by_class['signal'])} / nonsignal {len(by_class['nonsignal'])} → "
            f"picked {len(picked)} · shortfalls {shortfalls or '{}'}"
        )
        if args.dry_run:
            return 0
        if len(picked) < attempt.total:
            print(
                f"refusing: cannot fill {attempt.total} items — investigate before drawing",
                file=sys.stderr,
            )
            return 2

        order = list(picked)
        random.Random(args.seed + ":presentation").shuffle(order)
        args.out.mkdir(parents=True, exist_ok=True)
        items: list[tuple[str, DrawnItem]] = []
        for rank, (cls, it) in enumerate(order, 1):
            item = DrawnItem(
                item_id=it.item_id,
                stratum=it.stratum,
                decile=None,
                score=it.score,
                source=it.source,
                decision_path=it.decision_path,
                impact=it.impact,
                combined_claims=it.combined_claims,
                left_entity_id=it.left_entity_id,
                right_entity_id=it.right_entity_id,
                pair_key=it.pair_key,
                left=it.left,
                right=it.right,
            )
            item.pack_file = f"pack-{rank:03d}-{item.item_id[:8]}.md"
            (args.out / item.pack_file).write_text(render_pack(conn, item, rank), encoding="utf-8")
            items.append((cls, item))

    header = {
        "_header": True,
        "kind": "certification-gold",
        "campaign": args.campaign,
        "attempt": attempt.campaign,
        "seed": args.seed,
        "drawn_at": datetime.now(UTC).isoformat(),
        "total": len(items),
        "targets": targets,
        "shortfalls": shortfalls,
        "predicate_pin": attempt.predicate_pin_text,
        "predicate_sha16": attempt.predicate_sha16,
        "extra_excluded": extra,
        "note": (
            "Fresh never-scored certification gold (prereg §1, D-IMPL-195). signal_class "
            "is journaled AT DRAW, pre-verdict — it defines the 1a/1b denominators. "
            "Packs/digests never disclose the class."
        ),
    }
    with (args.out / "manifest.jsonl").open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(header, ensure_ascii=False, default=str) + "\n")
        for cls, item in items:
            d = dict(item.__dict__)
            d["signal_class"] = cls
            fh.write(json.dumps(d, ensure_ascii=False, default=str) + "\n")
    (args.out / "draw-journal.json").write_text(
        json.dumps(
            {
                "attempt": attempt.campaign,
                "seed": args.seed,
                "predicate_sha16": attempt.predicate_sha16,
                "targets": targets,
                "pool_fetched": pool.candidates_fetched,
                "pool_items": len(pool.items),
                "human_touched_excluded": pool.human_touched_excluded,
                "excluded_by_scored_key": len(pool.excluded_by_scored_key),
                "holdout_keys_in_exclusion": len(holdout),
                "extra_excluded": extra,
                "extra_excluded_total": len(extra_keys),
                "extra_excluded_absent_from_scored_keys": extra_absent,
                "class_pool": {c: len(v) for c, v in by_class.items()},
                "shortfalls": shortfalls,
                "snapshot_failures": pool.snapshot_failures,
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
