"""Stratified calibration-gold draw for the machine-adjudication plane (P4 §3.1, Lane A).

Draws **270 open `entity_merge` items** across every producer stratum, renders one human
evidence pack per item, and writes a manifest that already carries the reset-survivable
evidence snapshot and content key (§3.4) — so the export after the sitting needs no DB and
the gold keeps working after the backlog dissolves.

**READ-ONLY.** OI-201 discipline throughout: `SET statement_timeout`, bounded `work_mem`,
`LIMIT` on every draw, no vector column touched anywhere. The draw itself inserts nothing;
the owner's sitting (`adjudication_gold_sit.py`) is what writes, through the real review path.

Pack rendering imports `merge_pack_gen`'s functions DIRECTLY (plan §14 **AM-2**): that file
is frozen and read-only, and taking it as-is means the owner sees the format already
ratified in session 37 rather than a re-implementation of it. `packs.py` converges in
Lane B and later replaces the import.

Usage::

    python eval/tools/adjudication_gold_draw.py --dry-run                # stats only
    python eval/tools/adjudication_gold_draw.py \
        --out eval/reports/session-39/adjudication-gold --seed s39-gold

The draw is idempotent given the seed (`ORDER BY md5(item_id||seed)`), and the seed is
recorded in the manifest header.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import sqlalchemy as sa

# merge_pack_gen is FROZEN and imported read-only (AM-2). `eval/tools` is on the
# pyright/pytest extraPath, so the bare-name import resolves.
from merge_pack_gen import ALIAS_SQL, ENTITY_SQL, entity_block, render  # noqa: E402

from km.claims.adjudication.actors import HUMAN_ACTOR_SQL
from km.claims.adjudication.pair_key import pair_key_from_sides

#: Claim samples per side in the reset-survivable snapshot (plan §3.4: "up to 4 claims each").
SNAPSHOT_CLAIMS_PER_SIDE = 4

#: The middle band, split into 9 deciles of 0.02 (session-37 measurement design §Method 1).
MIDDLE_BAND_LO = 0.65
MIDDLE_BAND_HI = 0.83
MIDDLE_BAND_DECILES = 9


@dataclass(frozen=True)
class Stratum:
    """One producer stratum of the draw (plan §3.1 table)."""

    name: str
    n: int
    #: Boolean SQL over the population columns `source`, `path`, `score`.
    predicate: str
    #: When set, the stratum is drawn `per_decile` items from each of the 9 score deciles
    #: rather than uniformly — the middle band is the volume driver and the whole point of
    #: the sample is an accept-rate-BY-SCORE curve, which a pooled draw cannot produce.
    per_decile: int | None = None


#: Plan §3.1. Totals 270. The veto classes are drawn 8/5/2 proportional to their
#: 58/42/17 open populations.
STRATA: tuple[Stratum, ...] = (
    Stratum("middle_band", 180, "path = 'middle_band'", per_decile=20),
    Stratum("two_high_llm", 20, "path = 'two_high_llm'"),
    Stratum("homonym_divert", 20, "path = 'homonym_divert'"),
    Stratum("ann_uncorroborated", 15, "path = 'ann_uncorroborated'"),
    Stratum("twin_sweep", 10, "source = 'twin_sweep'"),
    Stratum("llm_new", 10, "path = 'llm_new'"),
    Stratum("veto_section_label", 8, "path = 'section_label_divert'"),
    Stratum("veto_year", 5, "path = 'year_veto'"),
    Stratum("veto_designator", 2, "path = 'designator_veto'"),
)

GOLD_TOTAL = sum(s.n for s in STRATA)

#: The eligible population (plan §3.1).
#:   - `status='open'` AND `decision IS NULL` — a defer note means a human has touched it
#:     (MF-3); those belong to the human, not to a calibration sample.
#:   - both sides un-merged — the `merge_pack_gen.py:42` guard; a merged side means the pack
#:     would argue about an entity that no longer exists.
POPULATION_SQL = """
SELECT ri.item_id, ri.impact, ri.created_at, ri.ref,
       (ri.ref->>'left_entity_id')::uuid  AS l,
       (ri.ref->>'right_entity_id')::uuid AS r,
       ri.ref->>'source'        AS source,
       ri.ref->>'decision_path' AS path,
       NULLIF(ri.ref->>'score', '')::float AS score,
       el.claim_count + er.claim_count AS combined_claims
  FROM km.review_items ri
  JOIN km.entities el ON el.entity_id = (ri.ref->>'left_entity_id')::uuid
  JOIN km.entities er ON er.entity_id = (ri.ref->>'right_entity_id')::uuid
 WHERE ri.kind = 'entity_merge' AND ri.status = 'open' AND ri.decision IS NULL
   AND el.status <> 'merged' AND er.status <> 'merged'
"""

#: The human-touched screen (MF-3 + §14 AM-4), run ONCE for the whole draw. `km.audit_log`
#: has no (action, ts) index and is a 263 MB seq scan (P3 MJ-4), so this must never be a
#: correlated subquery inside a per-stratum draw.
HUMAN_TOUCHED_SQL = f"""
SELECT DISTINCT ref->>'item_id' AS item_id
  FROM km.audit_log
 WHERE action LIKE 'review.%%' AND ref ? 'item_id' AND {HUMAN_ACTOR_SQL}
"""

SNAPSHOT_CLAIM_SQL = """
SELECT c.quote, c.attribute_surface, c.value_raw, c.language, c.advisory,
       d.sha256 AS doc_sha256, d.filename
  FROM km.claims c JOIN km.documents d ON d.doc_id = c.doc_id
 WHERE c.entity_id = :e AND c.superseded_by IS NULL
 ORDER BY c.authority_tier, c.extraction_conf DESC LIMIT :n
"""


@dataclass
class DrawnItem:
    item_id: str
    stratum: str
    decile: int | None
    score: float | None
    source: str
    decision_path: str | None
    impact: float
    combined_claims: int
    left_entity_id: str
    right_entity_id: str
    pair_key: str
    left: dict[str, Any]
    right: dict[str, Any]
    pack_file: str = ""


@dataclass
class DrawResult:
    seed: str
    drawn_at: str
    items: list[DrawnItem] = field(default_factory=list)
    by_stratum: dict[str, int] = field(default_factory=dict)
    shortfalls: dict[str, int] = field(default_factory=dict)
    human_touched_excluded: int = 0
    population_census: list[dict[str, Any]] = field(default_factory=list)


def decile_bounds(i: int) -> tuple[float, float]:
    """Bounds of decile ``i`` (0-based) of [0.65, 0.83)."""
    step = (MIDDLE_BAND_HI - MIDDLE_BAND_LO) / MIDDLE_BAND_DECILES
    lo = MIDDLE_BAND_LO + i * step
    return lo, lo + step


def human_touched_item_ids(conn) -> set[str]:
    """Item ids any HUMAN has ever decided/deferred on. One bounded scan, per §8.2."""
    return {r[0] for r in conn.execute(sa.text(HUMAN_TOUCHED_SQL)) if r[0]}


def _draw(conn, *, predicate: str, n: int, seed: str, exclude: set[str]) -> list[Any]:
    params: dict[str, Any] = {"seed": seed, "lim": n}
    where = [f"({predicate})"]
    if exclude:
        where.append("pop.item_id::text <> ALL(:excl)")
        params["excl"] = sorted(exclude)
    sql = (
        f"WITH pop AS ({POPULATION_SQL}) SELECT * FROM pop WHERE {' AND '.join(where)}"
        " ORDER BY md5(pop.item_id::text || :seed) LIMIT :lim"
    )
    return conn.execute(sa.text(sql), params).mappings().all()


def _side_snapshot(conn, entity_id) -> dict[str, Any]:
    """Reset-survivable evidence snapshot for one side (plan §3.4)."""
    e = conn.execute(sa.text(ENTITY_SQL), {"e": entity_id}).mappings().one()
    aliases = [dict(a) for a in conn.execute(sa.text(ALIAS_SQL), {"e": entity_id}).mappings()]
    claims = [
        dict(c)
        for c in conn.execute(
            sa.text(SNAPSHOT_CLAIM_SQL), {"e": entity_id, "n": SNAPSHOT_CLAIMS_PER_SIDE}
        ).mappings()
    ]
    return {
        # Informational and explicitly NON-DURABLE — the pair_key is the durable id.
        "entity_id": str(e["entity_id"]),
        "canonical_name": e["canonical_name"],
        "entity_class": e["entity_class"],
        "entity_type": e["entity_type"],
        "status": e["status"],
        "claim_count": e["claim_count"],
        "description": e["description"],
        "identifiers": e["identifiers"],
        "aliases": [{"alias": a["alias"], "language": a["language"]} for a in aliases],
        "claims": [
            {
                "doc_sha256": c["doc_sha256"],
                "filename": c["filename"],
                "quote": c["quote"],
                "attribute_surface": c["attribute_surface"],
                "value_raw": c["value_raw"],
            }
            for c in claims
        ],
    }


def draw_gold(
    conn,
    *,
    seed: str,
    strata: tuple[Stratum, ...] = STRATA,
    screen_human_touched: bool = True,
) -> DrawResult:
    """Draw the stratified gold sample. READ-ONLY; writes nothing anywhere."""
    result = DrawResult(seed=seed, drawn_at=datetime.now(UTC).isoformat())
    excluded = human_touched_item_ids(conn) if screen_human_touched else set()
    result.human_touched_excluded = len(excluded)
    taken: set[str] = set(excluded)

    for st in strata:
        rows: list[Any] = []
        if st.per_decile:
            for i in range(MIDDLE_BAND_DECILES):
                lo, hi = decile_bounds(i)
                got = _draw(
                    conn,
                    predicate=f"({st.predicate}) AND score >= {lo:.4f} AND score < {hi:.4f}",
                    n=st.per_decile,
                    seed=seed,
                    exclude=taken,
                )
                for r in got:
                    rows.append((i, r))
                taken.update(str(r["item_id"]) for r in got)
        else:
            got = _draw(conn, predicate=st.predicate, n=st.n, seed=seed, exclude=taken)
            rows.extend((None, r) for r in got)
            taken.update(str(r["item_id"]) for r in got)

        for decile, r in rows:
            left = _side_snapshot(conn, r["l"])
            right = _side_snapshot(conn, r["r"])
            result.items.append(
                DrawnItem(
                    item_id=str(r["item_id"]),
                    stratum=st.name,
                    decile=decile,
                    score=r["score"],
                    source=r["source"],
                    decision_path=r["path"],
                    impact=float(r["impact"]),
                    combined_claims=int(r["combined_claims"]),
                    left_entity_id=str(r["l"]),
                    right_entity_id=str(r["r"]),
                    pair_key=pair_key_from_sides(left, right),
                    left=left,
                    right=right,
                )
            )
        result.by_stratum[st.name] = len(rows)
        if len(rows) < st.n:
            result.shortfalls[st.name] = st.n - len(rows)
    return result


def census(conn) -> list[dict[str, Any]]:
    """The population the sample was drawn from — recorded in the manifest header so the
    gold's representativeness can be re-checked after the queue has moved on."""
    rows = conn.execute(
        sa.text(
            f"WITH pop AS ({POPULATION_SQL})"
            " SELECT source, path, count(*) AS n, round(avg(score)::numeric, 3) AS avg_score"
            " FROM pop GROUP BY 1, 2 ORDER BY 3 DESC"
        )
    ).mappings()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# rendering (AM-2: through the frozen merge_pack_gen)
# ---------------------------------------------------------------------------
def render_pack(conn, item: DrawnItem, rank: int) -> str:
    """One owner-facing markdown pack, in the ratified session-37 format + a gold header."""
    shim = SimpleNamespace(
        item_id=item.item_id,
        impact=item.impact,
        created_at=datetime.now(UTC),
        ref={
            "source": item.source,
            "decision_path": item.decision_path,
            "score": item.score,
        },
        combined_claims=item.combined_claims,
    )
    body = render(
        shim,
        entity_block(conn, item.left_entity_id),
        entity_block(conn, item.right_entity_id),
        rank,
    )
    decile = "" if item.decile is None else f" · decile {item.decile + 1}/9"
    header = (
        f"<!-- gold item {rank:03d} · stratum {item.stratum}{decile} · "
        f"pair_key {item.pair_key[:16]}… -->\n"
    )
    return header + body


def write_deliverables(conn, result: DrawResult, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    # Presentation order is impact-descending (session-37 §Method 1, "impact-ordered within
    # the sample") so a sitting cut short still covered the items that matter most. SELECTION
    # stays seeded-uniform — an impact-ORDERED selection would bias the sample toward large
    # entities and destroy the accept-rate-by-band estimate the gold exists to produce.
    ordered = sorted(result.items, key=lambda i: (-i.impact, i.item_id))
    index = [
        "# adjudication calibration gold — owner sitting index",
        "",
        f"- seed `{result.seed}` · drawn {result.drawn_at} · {len(ordered)} items",
        f"- strata: {json.dumps(result.by_stratum)}",
        f"- shortfalls: {json.dumps(result.shortfalls) or '{}'}",
        "- ordered by impact (descending): if the sitting is cut short, what is done first",
        "  is what matters most. Selection within each stratum/decile was seeded-uniform.",
        "- ⚠ `score` is NOT evidence (OI-110). Judge from the rows in each pack.",
        "",
    ]
    for rank, item in enumerate(ordered, 1):
        fname = f"pack-{rank:03d}-{item.item_id[:8]}.md"
        item.pack_file = fname
        (out / fname).write_text(render_pack(conn, item, rank), encoding="utf-8")
        index.append(
            f"- [{rank:03d}]({fname}) `{item.stratum}` score {item.score} · "
            f"{item.combined_claims} combined claims — "
            f"«{item.left['canonical_name']}» vs «{item.right['canonical_name']}»"
        )
    (out / "INDEX.md").write_text("\n".join(index) + "\n", encoding="utf-8")

    header = {
        "_header": True,
        "seed": result.seed,
        "drawn_at": result.drawn_at,
        "total": len(ordered),
        "by_stratum": result.by_stratum,
        "shortfalls": result.shortfalls,
        "human_touched_excluded": result.human_touched_excluded,
        "population_census": result.population_census,
        "note": (
            "Drawn POST-OI-190, so this supersedes the pre-batch population assumed by the "
            "ratified session-37 design. item_id/entity_id are NON-DURABLE; pair_key is the "
            "content key that survives a reset (§3.4)."
        ),
    }
    with (out / "manifest.jsonl").open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(header, ensure_ascii=False, default=str) + "\n")
        for item in ordered:
            fh.write(json.dumps(item.__dict__, ensure_ascii=False, default=str) + "\n")


def load_manifest(path: Path) -> tuple[dict, list[dict]]:
    """Read a manifest written by :func:`write_deliverables` -> (header, items)."""
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not lines or not lines[0].get("_header"):
        raise ValueError(f"{path}: first line must be the manifest header")
    return lines[0], lines[1:]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=Path("eval/reports/session-39/adjudication-gold"))
    ap.add_argument("--seed", default="s39-adjudication-gold")
    ap.add_argument("--dry-run", action="store_true", help="print stats; write nothing")
    ap.add_argument(
        "--allow-any-db",
        action="store_true",
        help="permit a non-production DSN (tests only)",
    )
    args = ap.parse_args(argv)

    dsn = os.environ["KM_DATABASE_URL"]
    if not args.allow_any_db and ("/km_test" in dsn or "/km_e2e" in dsn):
        print("refusing: the calibration gold is drawn from production km only", file=sys.stderr)
        return 2
    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )
    with engine.connect() as conn:
        conn.execute(sa.text("SET statement_timeout = '180s'"))
        conn.execute(sa.text("SET work_mem = '32MB'"))
        result = draw_gold(conn, seed=args.seed)
        result.population_census = census(conn)

        print(f"seed {args.seed} · drawn {len(result.items)}/{GOLD_TOTAL}")
        for name, n in result.by_stratum.items():
            short = result.shortfalls.get(name)
            print(f"  {name:22s} {n:4d}" + (f"   (SHORT by {short})" if short else ""))
        print(
            f"  human-touched items excluded from the population: {result.human_touched_excluded}"
        )
        if args.dry_run:
            print("--dry-run: nothing written")
            return 0
        write_deliverables(conn, result, args.out)
    print(f"wrote {len(result.items)} packs + INDEX.md + manifest.jsonl to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
