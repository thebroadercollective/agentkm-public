"""The 3k score-only slice DRAW (session-42 plan §1 + Fable review **MF-2**).

Draws a uniform, seeded sample of **open ``entity_merge`` items** from the live ``km``
queue, freezes a §3.4 evidence SNAPSHOT for each side at draw time, computes the durable
``pair_key`` at draw time, and writes a manifest that
:func:`km.claims.adjudication.campaign.packs_from_manifest` can consume with **zero DB
contact** afterwards.

Why not ``km adjudicate draw`` (the plan's §1.1 as written) — three verified defects, all
named in the review:

1. ``campaign.draw_manifest`` rows carry **no evidence snapshot**, and
   ``packs_from_manifest`` *raises* on such a row — the scoring phase could not run offline
   at all;
2. its rows carry **no pair_key** (``ManifestRow.pair_key`` defaults ``""``), so the plan's
   own "zero intersection with ``scored-keys.txt``" assert is uncomputable from its own
   artifact;
3. its ``--exclude`` is **item_id**-level, and the program requires exclusion by
   **pair_key** ("the certification draw excludes, by pair_key, everything the loop ever
   scored").

Amendment carried (MF-2): the design's "live packs (read-only)" is superseded by
**snapshot-at-draw**. Three arms scored over ~3 h against a queue with 45 active workers
would judge a moving evidence surface, and ``load_packs`` silently drops vanished items —
the denominators themselves would drift. Snapshot-at-draw is §8.2's manifest semantics
extended to the evidence, and ``manifest_has_snapshots`` then structurally forces the
offline path.

**READ-ONLY.** OI-201 discipline throughout: ``SET statement_timeout``, bounded
``work_mem``, index-backed point queries for the snapshots, ``LIMIT`` on the population
draw, no vector column touched anywhere. The draw inserts nothing.

Usage::

    # smoke (a handful of items, no commitment)
    python eval/tools/adjudication_slice_draw.py --limit 5 --out /tmp/slice-smoke

    # the real draw
    python eval/tools/adjudication_slice_draw.py \\
        --campaign loop-slice-s42 --n 3000 \\
        --out eval/reports/session-42/slice-3k

The draw is deterministic given the seed (``ORDER BY md5(item_id||seed)``), and the seed,
the exclusions and the git sha are recorded in ``draw-journal.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa

# The gold draw owns this machinery and is already pinned by its own tests. Reuse by
# IMPORT, never by copy: a second population predicate or a second snapshot shape would
# make the slice's numbers incommensurable with the dev/holdout forecasts scored on the
# gold's snapshots (review A-4).
from adjudication_gold_draw import (
    POPULATION_SQL,
    SNAPSHOT_CLAIMS_PER_SIDE,
    _side_snapshot,
    human_touched_item_ids,
)

from km.claims.adjudication.pair_key import pair_key_from_sides

#: The campaign/slice id. Doubles as the default seed — one string, nothing to desync.
DEFAULT_CAMPAIGN = "loop-slice-s42"
DEFAULT_N = 3000
DEFAULT_OUT = Path("eval/reports/session-42/slice-3k")
#: Every pair_key the candidate loop has ever scored (dev, holdout, canaries). Excluded
#: BEFORE truncation to n, so the slice is exactly n items and none of them is a pair some
#: candidate was already tuned against.
DEFAULT_EXCLUDE_KEYS = Path("eval/reports/session-41/candidate-loop/scored-keys.txt")

#: Extra candidate rows fetched beyond ``n`` so the pair_key exclusion can drop rows
#: without the draw coming up short. The expected intersection is ~0 (gold/holdout items
#: are decided, canaries are synthetic and not in ``review_items``), so this is slack, not
#: a plan.
MIN_OVERDRAW = 200


@dataclass
class SliceItem:
    """One drawn item — the manifest row shape ``packs_from_manifest`` consumes.

    ``stratum`` is ``source:decision_path``, i.e. exactly what ``packs.build_pack`` writes
    for a live pack (packs.py), so the per-stratum readouts are production-shaped.
    ``item_id``/``entity_id`` are NON-DURABLE; ``pair_key`` is the content key that
    survives a reset.
    """

    item_id: str
    stratum: str
    source: str
    decision_path: str | None
    producer: str
    score: float | None
    impact: float
    combined_claims: int
    left_entity_id: str
    right_entity_id: str
    pair_key: str
    left: dict[str, Any]
    right: dict[str, Any]


@dataclass
class SliceDraw:
    campaign: str
    seed: str
    n: int
    drawn_at: str
    items: list[SliceItem] = field(default_factory=list)
    #: How many candidate rows the seeded order actually produced.
    candidates_fetched: int = 0
    human_touched_excluded: int = 0
    scored_keys_loaded: int = 0
    #: Rows skipped because their pair_key is in ``scored-keys.txt`` (pre-truncation).
    excluded_by_scored_key: list[str] = field(default_factory=list)
    #: Rows skipped because a side vanished between the population read and the snapshot.
    snapshot_failures: list[str] = field(default_factory=list)
    shortfall: int = 0
    by_stratum: dict[str, int] = field(default_factory=dict)
    population_census: list[dict[str, Any]] = field(default_factory=list)


def load_scored_keys(path: Path | None) -> set[str]:
    """The loop's accumulated scored pair_keys. A missing file is EMPTY, loudly at the CLI."""
    if path is None or not Path(path).exists():
        return set()
    return {ln.strip() for ln in Path(path).read_text(encoding="utf-8").split() if ln.strip()}


def _candidate_rows(conn, *, seed: str, limit: int, exclude_ids: set[str]) -> list[Any]:
    """The seeded-uniform candidate order over the pack-buildable population.

    One stratum, uniform: the slice measures the plane's behavior on the queue AS IT IS,
    so any stratification here would be a thumb on the scale of the very rates (coverage,
    confident-merge) the gate reads.
    """
    params: dict[str, Any] = {"seed": seed, "lim": limit}
    where = ""
    if exclude_ids:
        where = " WHERE pop.item_id::text <> ALL(:excl)"
        params["excl"] = sorted(exclude_ids)
    sql = (
        f"WITH pop AS ({POPULATION_SQL}) SELECT * FROM pop{where}"
        " ORDER BY md5(pop.item_id::text || :seed) LIMIT :lim"
    )
    return conn.execute(sa.text(sql), params).mappings().all()


def draw_slice(
    conn,
    *,
    campaign: str,
    seed: str,
    n: int,
    scored_keys: set[str],
    screen_human_touched: bool = True,
    overdraw: int | None = None,
) -> SliceDraw:
    """Draw ``n`` items, snapshot both sides, exclude scored pair_keys BEFORE truncation.

    READ-ONLY. The exclusion order matters and is the review's MF-2: excluding after
    truncation would either shrink the slice below n or require a second, differently
    seeded top-up draw — both of which make "n = 3000" a claim rather than a fact.
    """
    res = SliceDraw(campaign=campaign, seed=seed, n=n, drawn_at=datetime.now(UTC).isoformat())
    res.scored_keys_loaded = len(scored_keys)
    touched = human_touched_item_ids(conn) if screen_human_touched else set()
    res.human_touched_excluded = len(touched)

    slack = MIN_OVERDRAW if overdraw is None else overdraw
    limit = n + max(slack, len(scored_keys))
    rows = _candidate_rows(conn, seed=seed, limit=limit, exclude_ids=touched)
    res.candidates_fetched = len(rows)

    for r in rows:
        if len(res.items) >= n:
            break
        try:
            left = _side_snapshot(conn, r["l"])
            right = _side_snapshot(conn, r["r"])
        except Exception:  # noqa: BLE001 - a vanished side is data, not an error to raise
            res.snapshot_failures.append(str(r["item_id"]))
            continue
        key = pair_key_from_sides(left, right)
        if key in scored_keys:
            res.excluded_by_scored_key.append(key)
            continue
        source = r["source"] or ""
        path = r["path"]
        ref = r["ref"] or {}
        res.items.append(
            SliceItem(
                item_id=str(r["item_id"]),
                stratum=f"{source}:{path}" if (source or path) else "",
                source=source,
                decision_path=path,
                producer=str(ref.get("producer") or ""),
                score=r["score"],
                impact=float(r["impact"]),
                combined_claims=int(r["combined_claims"]),
                left_entity_id=str(r["l"]),
                right_entity_id=str(r["r"]),
                pair_key=key,
                left=left,
                right=right,
            )
        )
    res.shortfall = max(0, n - len(res.items))
    for it in res.items:
        res.by_stratum[it.stratum] = res.by_stratum.get(it.stratum, 0) + 1
    return res


def census(conn) -> list[dict[str, Any]]:
    """The population the slice was drawn from, so representativeness stays checkable
    after the queue has moved on. Grouped on two small text columns — no vector column,
    no per-row sort of anything wide (OI-201)."""
    rows = conn.execute(
        sa.text(
            f"WITH pop AS ({POPULATION_SQL})"
            " SELECT source, path, count(*) AS n, round(avg(score)::numeric, 3) AS avg_score"
            " FROM pop GROUP BY 1, 2 ORDER BY 3 DESC"
        )
    ).mappings()
    return [dict(r) for r in rows]


def manifest_lines(res: SliceDraw) -> list[str]:
    """Header + one row per item, in the gold-draw manifest convention."""
    header = {
        "_header": True,
        "campaign": res.campaign,
        "seed": res.seed,
        "n": res.n,
        "drawn": len(res.items),
        "drawn_at": res.drawn_at,
        "snapshot_claims_per_side": SNAPSHOT_CLAIMS_PER_SIDE,
        "by_stratum": res.by_stratum,
        "human_touched_excluded": res.human_touched_excluded,
        "scored_keys_loaded": res.scored_keys_loaded,
        "excluded_by_scored_key": len(res.excluded_by_scored_key),
        "shortfall": res.shortfall,
        "note": (
            "Snapshot-at-draw (Fable review MF-2). item_id/entity_id are NON-DURABLE; "
            "pair_key is the content key that survives a reset. Scoring this manifest "
            "makes ZERO database contact."
        ),
    }
    out = [json.dumps(header, ensure_ascii=False, sort_keys=True, default=str)]
    out += [
        json.dumps(asdict(it), ensure_ascii=False, sort_keys=True, default=str) for it in res.items
    ]
    return out


def write_manifest(res: SliceDraw, path: Path) -> str:
    """Write the manifest and return its sha256 (the journal's join key)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(manifest_lines(res)) + "\n"
    path.write_text(body, encoding="utf-8")
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def journal(
    res: SliceDraw,
    *,
    manifest: Path,
    manifest_sha256: str,
    smoke: bool,
    accepted_shortfall: bool = False,
) -> dict:
    """Everything needed to re-derive, audit or re-run this draw."""
    return {
        "campaign": res.campaign,
        "seed": res.seed,
        "requested_n": res.n,
        "drawn": len(res.items),
        "shortfall": res.shortfall,
        # MF-B: a manifest frozen SHORT says so in its own journal, permanently.
        "accepted_shortfall": bool(accepted_shortfall and res.shortfall),
        "smoke": smoke,
        "drawn_at": res.drawn_at,
        "git_sha": git_sha(),
        "manifest": str(manifest),
        "manifest_sha256": manifest_sha256,
        "counts": {
            "candidates_fetched": res.candidates_fetched,
            "human_touched_excluded": res.human_touched_excluded,
            "scored_keys_loaded": res.scored_keys_loaded,
            "excluded_by_scored_key": len(res.excluded_by_scored_key),
            "snapshot_failures": len(res.snapshot_failures),
        },
        "exclusions_applied": [
            "human_touched (review.% audit rows by a HUMAN actor) + decision IS NULL"
            " + status='open' + both sides un-merged (gold-draw POPULATION_SQL)",
            "pair_key in scored-keys.txt, applied BEFORE truncation to n",
        ],
        "excluded_pair_keys": sorted(set(res.excluded_by_scored_key)),
        "snapshot_failure_item_ids": res.snapshot_failures,
        "by_stratum": res.by_stratum,
        "population_census": res.population_census,
    }


def assert_no_scored_key_intersection(manifest: Path, scored_keys: set[str]) -> None:
    """The plan's §1.2 belt-and-braces assert, computed from the artifact itself.

    MF-2 makes this cheap and it must stay: the draw-time filter and this check read the
    manifest through different code paths, so a pair_key bug that fooled one would have to
    fool the other too.
    """
    keys = set()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        data = json.loads(line)
        if data.get("_header"):
            continue
        if not data.get("pair_key"):
            raise ValueError(f"manifest row {data.get('item_id')!r} has no pair_key")
        keys.add(data["pair_key"])
    overlap = keys & scored_keys
    if overlap:
        raise ValueError(
            f"{len(overlap)} manifest pair_key(s) are already in scored-keys.txt "
            f"{sorted(overlap)[:5]} — the slice must exclude everything the loop scored"
        )


#: Exit codes ``main`` uses for the two freeze guards, so a wrapper script can tell a
#: refusal apart from a crash.
EXIT_REFUSED = 2
EXIT_SHORTFALL = 4


def assert_writable(out: Path, *, smoke: bool, force: bool) -> None:
    """The two freeze guards on the manifest artifact (Fable code review **MF-A**).

    1. A ``--limit`` SMOKE draw may not write into the real slice dir. ``--out`` defaults
       to the frozen slice's own directory, so a post-freeze ``--limit 5`` without
       ``--out`` would replace a 3,000-item manifest with a 5-item one — and the runner
       would then score whatever file is on disk (a fresh arm pins its ``state.json`` to
       the CLOBBERED sha, so the resume guard does not catch it).
    2. An existing ``manifest.jsonl`` is never overwritten without ``--force``. A frozen
       manifest is the population every number in the program is denominated by; replacing
       it must be a thing someone typed, not a thing a re-run did.
    """
    out = Path(out)
    if smoke and out.resolve() == DEFAULT_OUT.resolve():
        raise ValueError(
            f"refusing a --limit SMOKE draw into the real slice dir {out}: it would "
            "overwrite the frozen manifest with a toy one. Pass --out <scratch dir>."
        )
    manifest = out / "manifest.jsonl"
    if manifest.exists() and not force:
        raise ValueError(
            f"{manifest} already exists — refusing to overwrite a frozen manifest. Pass "
            "--force if you really mean to re-freeze this slice (and expect every arm's "
            "state.json to refuse to resume against the new population)."
        )


def git_sha() -> str:
    try:
        return subprocess.run(  # noqa: S603,S607 - fixed argv, no shell, repo-local
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:
        return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--campaign", default=DEFAULT_CAMPAIGN)
    ap.add_argument("--seed", default="", help="defaults to the campaign id")
    ap.add_argument("--n", type=int, default=DEFAULT_N)
    ap.add_argument(
        "--limit",
        type=int,
        default=0,
        help="SMOKE path: draw this many items instead of --n and flag the journal",
    )
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--exclude-keys", type=Path, default=DEFAULT_EXCLUDE_KEYS)
    ap.add_argument("--no-census", action="store_true", help="skip the population census")
    ap.add_argument("--dry-run", action="store_true", help="print stats; write nothing")
    ap.add_argument(
        "--force", action="store_true", help="overwrite an existing manifest.jsonl (MF-A)"
    )
    ap.add_argument(
        "--accept-shortfall",
        action="store_true",
        help="freeze a manifest with FEWER than n items anyway (MF-B; say why in the commit)",
    )
    ap.add_argument("--statement-timeout", default="180s")
    ap.add_argument(
        "--allow-any-db", action="store_true", help="permit a non-production DSN (tests only)"
    )
    args = ap.parse_args(argv)

    seed = args.seed or args.campaign
    smoke = bool(args.limit)
    n = args.limit or args.n

    dsn = os.environ["KM_DATABASE_URL"]
    if not args.allow_any_db and ("/km_test" in dsn or "/km_e2e" in dsn):
        print("refusing: the slice is drawn from the production km queue only", file=sys.stderr)
        return EXIT_REFUSED
    if not args.dry_run:
        # BEFORE the DB work, not after it: a refusal the operator only learns about once
        # the draw has already run is a refusal they are tempted to --force past.
        try:
            assert_writable(args.out, smoke=smoke, force=args.force)
        except ValueError as exc:
            print(f"refusing: {exc}", file=sys.stderr)
            return EXIT_REFUSED
    scored_keys = load_scored_keys(args.exclude_keys)
    if not scored_keys:
        print(f"! no scored pair_keys loaded from {args.exclude_keys} — is that right?")

    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )
    with engine.connect() as conn:
        # OI-201: every ad-hoc read against the live box is timeout- and memory-bounded.
        conn.execute(sa.text(f"SET statement_timeout = '{args.statement_timeout}'"))
        conn.execute(sa.text("SET work_mem = '32MB'"))
        res = draw_slice(conn, campaign=args.campaign, seed=seed, n=n, scored_keys=scored_keys)
        if not args.no_census and not smoke:
            res.population_census = census(conn)

    print(
        f"campaign {res.campaign} · seed {seed} · drawn {len(res.items)}/{n}"
        + (" (SMOKE)" if smoke else "")
    )
    print(f"  candidates fetched            {res.candidates_fetched}")
    print(f"  human-touched excluded        {res.human_touched_excluded}")
    print(f"  excluded by scored pair_key   {len(res.excluded_by_scored_key)}")
    print(f"  snapshot failures (skipped)   {len(res.snapshot_failures)}")
    if res.shortfall:
        print(f"  ! SHORT by {res.shortfall} — the population did not yield {n} items")
    if args.dry_run:
        print("--dry-run: nothing written")
        return 0
    if res.shortfall and not smoke and not args.accept_shortfall:
        # MF-B: a short draw freezes just as cleanly as a full one, and the D-IMPL-193
        # denominator would shrink silently. The most likely cause is a burst of snapshot
        # failures (which also swallow statement timeouts, i.e. a DB-side problem reading
        # as "vanished sides"), so this is a stop, not a warning.
        print(
            f"REFUSING TO FREEZE: the draw came up {res.shortfall} short of {n} "
            f"({len(res.items)} drawn, {len(res.snapshot_failures)} snapshot failures). "
            "A short manifest silently shrinks the coverage denominator — investigate, or "
            "re-run with --accept-shortfall if the smaller population is the real one.",
            file=sys.stderr,
        )
        return EXIT_SHORTFALL

    manifest = args.out / "manifest.jsonl"
    sha = write_manifest(res, manifest)
    assert_no_scored_key_intersection(manifest, scored_keys)
    (args.out / "draw-journal.json").write_text(
        json.dumps(
            journal(
                res,
                manifest=manifest,
                manifest_sha256=sha,
                smoke=smoke,
                accepted_shortfall=args.accept_shortfall,
            ),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {manifest} (sha256 {sha[:16]}…) + draw-journal.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
