"""Lane CV — the R-116-3 tension FIXTURE (PLAN rev 1.2 §B.3a). A test fixture on a throwaway CLONE only: production and
the adjudication record are never touched; no tension row is ever deleted (invariant 3).

Frame: open, non-dismissed tensions whose entity_ids overlap the pack's question entity set E (fixed BEFORE any answer).
Sample: uniform p per tension with a PER-ENTITY CAP (r1 MAJOR 2: one entity carries up to 800 open tensions), seeded.
Act: ``UPDATE km.tensions SET visibility = 'user'`` for the sampled ids — refused unless ``current_database()`` is the named
fixture clone; post-state asserted (user count == sample size, total rows unchanged).

CLI::

    python -m claimvalue.fixture --expect-db km_s116cv_t --entities <E.json> --out <run-root>/local-only/fixture.json [--apply]

DRY-RUN by default (prints the sample and its ttype mix); ``--apply`` writes, on the clone only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SEED = "s116-cv-tens"
P_DEFAULT = 0.5
CAP_DEFAULT = 3
BAND = (1, 6)  # the stated callouts-per-exposed-answer band (PLAN B.3a)


@dataclass(frozen=True)
class FrameRow:
    tension_id: str
    ttype: str
    entity_ids: tuple[str, ...]


def _u(tag: str, *parts: object) -> float:
    h = hashlib.sha256("|".join([tag, *map(str, parts)]).encode()).hexdigest()
    return int(h[:15], 16) / float(16**15)


def sample(
    frame: Sequence[FrameRow],
    entities: set[str],
    *,
    p: float = P_DEFAULT,
    cap: int = CAP_DEFAULT,
    seed: str = SEED,
) -> list[str]:
    """Uniform-p Bernoulli per tension (hash-seeded, order-free), then per entity in ``entities`` at most ``cap`` promoted
    tensions touch it — the kept ones are the lowest hash draws. Deterministic; returns sorted tension ids."""
    drawn = sorted(
        (_u(seed, "draw", r.tension_id), r) for r in frame if _u(seed, "p", r.tension_id) < p
    )
    per: Counter[str] = Counter()
    kept: list[str] = []
    for _h, r in drawn:
        touched = [e for e in r.entity_ids if e in entities]
        if any(per[e] >= cap for e in touched):
            continue
        for e in touched:
            per[e] += 1
        kept.append(r.tension_id)
    return sorted(kept)


def describe(
    frame: Sequence[FrameRow], chosen: Sequence[str], entities: set[str]
) -> dict[str, Any]:
    by_id = {r.tension_id: r for r in frame}
    ttypes = Counter(by_id[t].ttype for t in chosen)
    per_entity: dict[str, int] = defaultdict(int)
    for t in chosen:
        for e in by_id[t].entity_ids:
            if e in entities:
                per_entity[e] += 1
    exposed = [n for n in per_entity.values() if n > 0]
    return {
        "frame_n": len(frame),
        "sampled_n": len(chosen),
        "ttype_mix": dict(sorted(ttypes.items())),
        "entities_exposed": len(exposed),
        "per_entity_hist": dict(sorted(Counter(exposed).items())),
        "sample_sha256": hashlib.sha256("\n".join(chosen).encode()).hexdigest(),
    }


class FixtureRefused(RuntimeError):
    pass


def refuse_db(current_db: str, expect_db: str) -> None:
    if current_db in ("km", "km_test") or current_db != expect_db or not expect_db.endswith("_t"):
        raise FixtureRefused(
            f"current_database() {current_db!r} is not the named fixture clone {expect_db!r} (*_t)"
        )


def main(
    argv: list[str] | None = None,
) -> int:  # pragma: no cover - live (executed on the clone by the runline)
    from sqlalchemy import text

    from km.common.db import get_engine

    ap = argparse.ArgumentParser(prog="claimvalue.fixture")
    ap.add_argument("--expect-db", required=True)
    ap.add_argument(
        "--entities", required=True, help="JSON list of the pack's question entity ids (E)"
    )
    ap.add_argument("--out", required=True)
    ap.add_argument("--p", type=float, default=P_DEFAULT)
    ap.add_argument("--cap", type=int, default=CAP_DEFAULT)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    if "local-only" not in Path(a.out).parts:
        print("fixture: --out must be under local-only/ (ids)", file=sys.stderr)
        return 4
    ents = set(json.loads(Path(a.entities).read_text()))
    try:
        return _run(a, ents, get_engine("api"), text)
    except FixtureRefused as exc:  # r2 NIT: a refusal exits 4 like the driver's
        print(f"claimvalue.fixture: REFUSED: {exc}", file=sys.stderr)
        return 4


def _run(
    a: argparse.Namespace, ents: set[str], eng: Any, text: Any
) -> int:  # pragma: no cover - live
    with eng.begin() as conn:
        refuse_db(str(conn.execute(text("SELECT current_database()")).scalar()), a.expect_db)
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        rows = conn.execute(
            text(
                "SELECT tension_id::text, ttype::text, entity_ids::text[] FROM km.tensions"
                " WHERE status = 'open' AND NOT dismissed_spurious AND visibility = 'admin'"
                " AND entity_ids && CAST(:e AS uuid[]) LIMIT 50000"
            ),
            {"e": sorted(ents)},
        ).all()
        frame = [FrameRow(r[0], r[1], tuple(r[2])) for r in rows]
        chosen = sample(frame, ents, p=a.p, cap=a.cap)
        info = {
            **describe(frame, chosen, ents),
            "p": a.p,
            "cap": a.cap,
            "seed": SEED,
            "applied": False,
        }
        if a.apply:
            total_before = conn.execute(text("SELECT count(*) FROM km.tensions")).scalar()
            users_before = conn.execute(
                text("SELECT count(*) FROM km.tensions WHERE visibility = 'user'")
            ).scalar()
            if users_before:
                raise FixtureRefused(
                    f"{users_before} user-visible tensions already on the clone — not a fresh fixture"
                )
            conn.execute(
                text(
                    "UPDATE km.tensions SET visibility = 'user' WHERE tension_id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"ids": chosen},
            )
            users = conn.execute(
                text("SELECT count(*) FROM km.tensions WHERE visibility = 'user'")
            ).scalar()
            total = conn.execute(text("SELECT count(*) FROM km.tensions")).scalar()
            if users != len(chosen) or total != total_before:
                raise FixtureRefused(
                    f"post-state: user {users} != {len(chosen)} or rows {total} != {total_before}"
                )
            info.update(
                applied=True, post_user_visible=users, rows_before=total_before, rows_after=total
            )
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps({"tension_ids": chosen, **info}, indent=1) + "\n")
    print(json.dumps(info, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
