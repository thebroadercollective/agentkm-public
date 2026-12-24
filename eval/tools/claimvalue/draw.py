"""Lane CV — the population DRAW (PLAN rev 1.2 §A.1, §A.6, §D.1b). READ ONLY on a CLONE; deterministic; manifests carry
ids + sha256 only (the authoring passages are written under ``local-only/``).

Strata: C = >= 3-FAMILY entity x attribute cells (family = claimvalue.family, r1 MAJOR 1); R = a hash-ordered retrievable
text chunk whose 30 nearest dense neighbours from OTHER documents span >= 3 families at cosine >= 0.7 (no claim-store read).

DISJOINT SETS (r1 MAJOR 4, controller ruling): every seed key hashes to a bucket 0-9 — PILOT = {0}, RE-PILOT = {1},
MAIN = {2..9}; :func:`assert_disjoint` refuses overlapping manifests before anything is authored.

Pilot preferences (§A.6): >= 60 % of pilot C seeds on entities with >= 4 open tensions in the fixture frame and >= 60 %
on entities with a published page — the predicted exposure that lets R1 read (a preference order, never a filter on
answers).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SALT = "s116-cv-draw"
BUCKETS = {"pilot": frozenset({0}), "repilot": frozenset({1}), "main": frozenset(range(2, 10))}
PER_ENTITY = 2
FAMILY_SHARE = 0.15
MIN_FAMILIES = 3
#: R-116-7 ("≥ 4-doc evidence pinned at build") + Fable r2: the MAIN pack draws >= 4-family evidence; pilot / re-pilot keep 3
MIN_FAMILIES_BY_TARGET = {"pilot": 3, "repilot": 3, "main": 4}
PILOT_EXPOSURE_SHARE = 0.60


def bucket(key: str, salt: str = SALT) -> int:
    return int(hashlib.md5(f"{salt}|{key}".encode()).hexdigest(), 16) % 10  # noqa: S324 — an ordering hash, not security


def order_key(key: str, salt: str = SALT) -> str:
    return hashlib.sha256(f"{salt}|order|{key}".encode()).hexdigest()


def entity_of_key(key: str) -> str | None:
    """The entity id of a C seed key ``C|<entity>|<attribute>``; None for an R key."""
    parts = key.split("|")
    return parts[1] if parts[0] == "C" and len(parts) == 3 else None


@dataclass(frozen=True)
class Cell:
    entity_id: str
    attribute_id: str
    doc_shas: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"C|{self.entity_id}|{self.attribute_id}"


def select_cells(
    cells: Sequence[Cell],
    family_of: Callable[[str], str],
    *,
    target: str,
    n: int,
    prefer: Callable[[Cell], int] | None = None,
    exclude: frozenset[str] = frozenset(),
) -> list[Cell]:
    """>= 3-family cells in ``target``'s buckets, hash-ordered (``prefer`` descending first), <= PER_ENTITY per entity,
    <= FAMILY_SHARE of the draw carrying any one family.

    ``exclude`` (lane A1MAIN, session 136 — the REGISTERED top-up draw): seed keys of an earlier draw are skipped and the
    entities of its C keys pre-count toward PER_ENTITY, so the top-up continues the same hash order without re-drawing a
    seed or exceeding the per-entity cap across both draws (the family cap is the top-up's own, from its ``n``)."""
    if (
        n <= 0
    ):  # lane A1MAIN: an R-only top-up / supplement asks n_c 0 — the loop below would otherwise never stop at n
        return []
    buckets = BUCKETS[target]
    elig = [
        c
        for c in cells
        if bucket(c.key) in buckets
        and c.key not in exclude
        and len({family_of(s) for s in c.doc_shas}) >= MIN_FAMILIES_BY_TARGET[target]
    ]
    elig.sort(key=lambda c: (-(prefer(c) if prefer else 0), order_key(c.key)))
    per_ent: Counter[str] = Counter(e for e in map(entity_of_key, exclude) if e is not None)
    per_fam: Counter[str] = Counter()
    cap = max(1, int(FAMILY_SHARE * n))
    out: list[Cell] = []
    for c in elig:
        fams = {family_of(s) for s in c.doc_shas}
        if per_ent[c.entity_id] >= PER_ENTITY or any(per_fam[f] >= cap for f in fams):
            continue
        out.append(c)
        per_ent[c.entity_id] += 1
        for f in fams:
            per_fam[f] += 1
        if len(out) == n:
            break
    return out


def r_candidate_limit(n_r: int, n_excluded_r: int = 0) -> int:
    """The R candidate list's LIMIT (a prefix of the md5 hash order, so a longer list never reorders it). Lane A1MAIN (R-136-36):
    an R supplement / top-up skips every R key of the earlier draws AND re-reads the candidates they already rejected, so a limit
    of 40 x n_r alone (the original rule) can be exhausted before reaching a NEW candidate (live: 21 asked, 0 drawn, 527 tried).
    The limit grows with the excluded R keys; with none excluded it is the original 40 x n_r (the recorded draws reproduce)."""
    return 40 * max(1, n_r + n_excluded_r)


def r_seed_ok(
    seed_sha: str,
    neighbours: Sequence[tuple[str, float]],
    family_of: Callable[[str], str],
    cos_min: float = 0.7,
    min_families: int = MIN_FAMILIES,
) -> bool:
    sf = family_of(seed_sha)
    return (
        len({family_of(s) for s, c in neighbours if c >= cos_min and family_of(s) != sf})
        >= min_families - 1
    )


def exposure_summary(
    seeds: Sequence[Mapping[str, Any]],
    tens: Mapping[str, int],
    paged: set[str],
    kg_entities: set[str],
) -> dict[str, Any]:
    """PREDICTED exposure per seed from its entity set E (A.6; never an answer): >= 4 open tensions on an E entity (I4),
    a published entity page for an E entity (I2), an E entity with >= 3-family claims the KG arm can admit (I3)."""
    n = len(seeds)
    t = sum(1 for s in seeds if any(tens.get(e, 0) >= 4 for e in s["entities"]))
    p = sum(1 for s in seeds if any(e in paged for e in s["entities"]))
    k = sum(1 for s in seeds if any(e in kg_entities for e in s["entities"]))
    share = lambda x: round(x / n, 3) if n else None  # noqa: E731
    return {
        "seeds": n,
        "tension_ge4": t,
        "published_page": p,
        "kg_admittable": k,
        "shares": {"I4": share(t), "I2": share(p), "I3": share(k)},
        "meets_0.60": {
            key: (v is not None and v >= PILOT_EXPOSURE_SHARE)
            for key, v in (("I4", share(t)), ("I2", share(p)), ("I3", share(k)))
        },
    }


def assert_disjoint(*manifests: Mapping[str, Any]) -> None:
    seen: dict[str, str] = {}
    for m in manifests:
        for k in m["seed_keys"]:
            if k in seen:
                raise ValueError(
                    f"seed {k} is in both {seen[k]!r} and {m['target']!r} — sets must be disjoint"
                )
            seen[k] = m["target"]


def manifest(target: str, keys: Sequence[str], extra: Mapping[str, Any]) -> dict[str, Any]:
    body = "\n".join(keys)
    return {
        "target": target,
        "salt": SALT,
        "buckets": sorted(BUCKETS[target]),
        "seed_keys": list(keys),
        "n": len(keys),
        "keys_sha256": hashlib.sha256(body.encode()).hexdigest(),
        **extra,
    }


# ------------------------------------------------------------------------------------------------ live (READ ONLY)

_CELLS_SQL = (
    "SELECT c.entity_id::text, c.attribute_id::text, array_agg(DISTINCT d.sha256) FROM km.claims c"
    " JOIN km.documents d ON d.doc_id = c.doc_id AND d.status IN ('active','degraded')"
    " JOIN km.entities e ON e.entity_id = c.entity_id AND e.status <> 'merged'"
    " WHERE c.superseded_by IS NULL GROUP BY 1, 2 HAVING count(DISTINCT c.doc_id) >= 3 LIMIT 20000"
)


_R_CAND_SQL = (
    "SELECT c.chunk_id::text, d.sha256 FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
    " AND d.status IN ('active','degraded') WHERE c.retrievable AND NOT c.graphic_dropped AND c.kind = 'text'"
    " AND c.embedding IS NOT NULL ORDER BY md5(:salt || c.chunk_id::text) LIMIT :lim"
)
_R_NB_SQL = (
    "SELECT c2.chunk_id::text, d2.sha256, 1 - (c2.embedding <=> s.embedding) FROM km.chunks s, LATERAL ("
    " SELECT x.chunk_id, x.doc_id, x.embedding FROM km.chunks x WHERE x.retrievable AND x.embedding IS NOT NULL"
    " AND x.doc_id <> s.doc_id ORDER BY x.embedding <=> s.embedding LIMIT 30) c2"
    " JOIN km.documents d2 ON d2.doc_id = c2.doc_id WHERE s.chunk_id = CAST(:cid AS uuid)"
)
_C_PASSAGES_SQL = (
    "SELECT DISTINCT ON (ch.chunk_id) ch.chunk_id::text, d.sha256, ch.char_start, ch.language, ch.text,"
    " COALESCE(NULLIF(d.meta->>'title', ''), d.filename) FROM km.claims c JOIN km.chunks ch ON ch.chunk_id = c.chunk_id"
    " AND ch.retrievable JOIN km.documents d ON d.doc_id = c.doc_id AND d.status IN ('active','degraded')"
    " WHERE c.entity_id = CAST(:e AS uuid) AND c.attribute_id = CAST(:a AS uuid) AND c.superseded_by IS NULL LIMIT 40"
)
_CHUNKS_SQL = (
    "SELECT ch.chunk_id::text, d.sha256, ch.char_start, ch.language, ch.text, COALESCE(NULLIF(d.meta->>'title', ''), d.filename)"
    " FROM km.chunks ch JOIN km.documents d ON d.doc_id = ch.doc_id WHERE ch.chunk_id = ANY(CAST(:ids AS uuid[])) LIMIT 64"
)
PASSAGES_PER_FAMILY = 2
MAX_PASSAGES = 10


def pick_passages(
    rows: Sequence[tuple], family_of: Callable[[str], str], key: str
) -> list[dict[str, Any]]:
    """<= PASSAGES_PER_FAMILY per family, <= MAX_PASSAGES, hash-ordered — the authoring input for one seed."""
    per: Counter[str] = Counter()
    out = []
    for r in sorted(rows, key=lambda r: order_key(f"{key}|{r[0]}")):
        f = family_of(r[1])
        if per[f] >= PASSAGES_PER_FAMILY:
            continue
        per[f] += 1
        out.append(
            {
                "passage_id": f"p{len(out) + 1}",
                "chunk_id": r[0],
                "family": f,
                "doc_sha256": r[1],
                "char_start": int(r[2]),
                "language": r[3],
                "text": r[4],
                "title": r[5],
            }
        )
        if len(out) == MAX_PASSAGES:
            break
    return out


def _refuse(conn: Any, expect: str) -> str:  # pragma: no cover
    from sqlalchemy import text

    cur = str(conn.execute(text("SELECT current_database()")).scalar())
    if cur != expect or cur in ("km", "km_test"):
        raise SystemExit(
            f"claimvalue.draw: REFUSED: current_database() {cur!r} != {expect!r} (a clone)"
        )
    return cur


def main(
    argv: list[str] | None = None,
) -> int:  # pragma: no cover - live (executed on the clone by the runline)
    from sqlalchemy import text

    from claimvalue.family import load_family_fn
    from km.common.db import get_engine

    ap = argparse.ArgumentParser(prog="claimvalue.draw")
    ap.add_argument("--expect-db", required=True)
    ap.add_argument("--target", choices=sorted(BUCKETS), required=True)
    ap.add_argument("--n-c", type=int, required=True)
    ap.add_argument("--n-r", type=int, required=True)
    ap.add_argument("--out", required=True, help="manifest path (ids + sha only; committed)")
    ap.add_argument(
        "--passages",
        required=True,
        help="local-only JSONL: the authoring input per seed (corpus text)",
    )
    ap.add_argument(
        "--family-map",
        default=None,
        help="family map JSON (sha256 -> family id); default the merged v1.1 map (lane A1MAIN: the STORE-W census)",
    )
    ap.add_argument(
        "--exclude-manifest",
        action="append",
        default=[],
        help="an earlier draw manifest whose seed keys are excluded (the registered top-up draw); repeatable",
    )
    a = ap.parse_args(argv)
    if "local-only" not in Path(a.passages).parts:
        print("claimvalue.draw: REFUSED: --passages must be under local-only/", file=sys.stderr)
        return 4
    fam = load_family_fn(Path(a.family_map)) if a.family_map else load_family_fn()
    excl = frozenset(
        k for m in a.exclude_manifest for k in json.loads(Path(m).read_text())["seed_keys"]
    )
    eng = get_engine("api")
    with eng.connect() as conn:
        cur = _refuse(conn, a.expect_db)
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        conn.execute(text("SET LOCAL hnsw.ef_search = 120"))
        cells = [Cell(r[0], r[1], tuple(r[2])) for r in conn.execute(text(_CELLS_SQL)).all()]
        tens = Counter(
            r[0]
            for r in conn.execute(
                text(
                    "SELECT unnest(entity_ids)::text FROM km.tensions WHERE status = 'open' AND NOT dismissed_spurious LIMIT 100000"
                )
            ).all()
        )
        paged = {
            r[0]
            for r in conn.execute(
                text(
                    "SELECT entity_id::text FROM km.pages WHERE kind = 'entity' AND current_rev >= 1 LIMIT 200000"
                )
            ).all()
        }
        prefer = (
            (lambda c: int(tens[c.entity_id] >= 4) + int(c.entity_id in paged))
            if a.target == "pilot"
            else None
        )
        chosen = select_cells(cells, fam, target=a.target, n=a.n_c, prefer=prefer, exclude=excl)
        seeds: list[dict[str, Any]] = []
        for c in chosen:
            rows = conn.execute(
                text(_C_PASSAGES_SQL), {"e": c.entity_id, "a": c.attribute_id}
            ).all()
            seeds.append(
                {
                    "seed_key": c.key,
                    "stratum": "C",
                    "entity_id": c.entity_id,
                    "passages": pick_passages([tuple(r) for r in rows], fam, c.key),
                }
            )
        r_tried = 0
        for cid, sha in conn.execute(
            text(_R_CAND_SQL),
            {
                "salt": SALT,
                "lim": r_candidate_limit(a.n_r, sum(1 for k in excl if k.startswith("R|"))),
            },
        ).all():
            key = f"R|{cid}"
            if bucket(key) not in BUCKETS[a.target] or key in excl:
                continue
            if sum(1 for s in seeds if s["stratum"] == "R") >= a.n_r:
                break
            r_tried += 1
            nbs = conn.execute(text(_R_NB_SQL), {"cid": cid}).all()
            if not r_seed_ok(
                sha,
                [(r[1], float(r[2])) for r in nbs],
                fam,
                min_families=MIN_FAMILIES_BY_TARGET[a.target],
            ):
                continue
            ids = [cid, *[r[0] for r in nbs if float(r[2]) >= 0.7]]
            rows = conn.execute(text(_CHUNKS_SQL), {"ids": ids}).all()
            seeds.append(
                {
                    "seed_key": key,
                    "stratum": "R",
                    "passages": pick_passages([tuple(r) for r in rows], fam, key),
                }
            )
        # r2 MINOR 1: the question entity set E per seed = the seed entity UNION the entities of live claims held by the
        # seed's authoring passages (a superset of the plan's "claims whose chunk holds a checklist span": the checklist
        # quotes are copied from these passages) — fixed before any answer; it feeds claimvalue.fixture --entities.
        for s in seeds:
            ids = [p["chunk_id"] for p in s["passages"]]
            ents = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT DISTINCT entity_id::text FROM km.claims WHERE chunk_id = ANY(CAST(:ids AS uuid[]))"
                        " AND superseded_by IS NULL LIMIT 2000"
                    ),
                    {"ids": ids},
                ).all()
            }
            s["entities"] = sorted(ents | ({s["entity_id"]} if s.get("entity_id") else set()))
        fam_counts: dict[str, set[str]] = {}
        for c in cells:
            fam_counts.setdefault(c.entity_id, set()).update(fam(x) for x in c.doc_shas)
        kg_entities = {e for e, fs in fam_counts.items() if len(fs) >= 3}
        conn.rollback()
    Path(a.passages).parent.mkdir(parents=True, exist_ok=True)
    with Path(a.passages).open("w", encoding="utf-8") as fh:
        for s in seeds:
            fh.write(json.dumps(s, ensure_ascii=False, sort_keys=True) + "\n")
    m = manifest(
        a.target,
        [s["seed_key"] for s in seeds],
        {
            "database": cur,
            "cells_read": len(cells),
            "r_candidates_tried": r_tried,
            "by_stratum": dict(Counter(s["stratum"] for s in seeds)),
            "predicted_exposure": exposure_summary(seeds, tens, paged, kg_entities),
            "min_families": MIN_FAMILIES_BY_TARGET[a.target],
            "family_map_sha256": (
                hashlib.sha256(Path(a.family_map).read_bytes()).hexdigest()
                if a.family_map
                else None
            ),
            "excluded_seed_keys": len(excl),
            "passages_sha256": hashlib.sha256(Path(a.passages).read_bytes()).hexdigest(),
        },
    )
    ents_path = Path(a.passages).with_name(Path(a.passages).stem + ".entities.json")
    all_e = sorted({e for s in seeds for e in s["entities"]})
    ents_path.write_text(json.dumps(all_e) + "\n")
    m["entities_file"] = {
        "path_name": ents_path.name,
        "n": len(all_e),
        "sha256": hashlib.sha256(ents_path.read_bytes()).hexdigest(),
    }
    Path(a.out).write_text(json.dumps(m, indent=1) + "\n")
    print(json.dumps({k: v for k, v in m.items() if k != "seed_keys"}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
