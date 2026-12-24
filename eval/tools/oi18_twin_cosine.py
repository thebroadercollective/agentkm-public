"""OI-18 / OI-71 — read-only live measurement of the 24 planted cross-script twins.

Bounded + OI-201-safe:
  * one seq-scan-free-of-vectors query over km.claims restricted to a fixed surface list;
  * PK (entity_id = ANY(...)) fetch of description_embedding for the <=100 resulting entities;
  * every cosine computed in PYTHON. No ORDER BY / GROUP BY / DISTINCT on a vector column.
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import sys

import psycopg

ROOT = str(pathlib.Path(__file__).resolve().parents[2])


def names_for(ent: dict) -> list[str]:
    out = [ent["canonical_name"]]
    for a in ent.get("aliases") or []:
        out.append(a["alias"] if isinstance(a, dict) else a)
    return [n for n in out if n]


def main() -> int:
    an = json.load(open(f"{ROOT}/eval/synthetic-run/gold/anomalies.json"))
    ws = json.load(open(f"{ROOT}/eval/synthetic-run/worldspec-w2.json"))
    ents = {e["id"]: e for e in ws["entities"]}
    twins = [a for a in an["anomalies"] if a.get("kind") == "cross_script_twin"]

    plan: list[dict] = []
    all_names: set[str] = set()
    for a in twins:
        for eid in a.get("entities") or []:
            e = ents.get(eid)
            if not e:
                continue
            ns = names_for(e)
            plan.append({"anomaly": a["id"], "ws_entity": eid, "names": ns})
            all_names.update(n.lower() for n in ns)

    dsn = os.environ["KM_DATABASE_URL"]
    with psycopg.connect(dsn) as conn:
        conn.read_only = True
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('statement_timeout','120000',true)")
            cur.execute("SELECT set_config('work_mem','16MB',true)")
            cur.execute(
                "SELECT lower(entity_surface) AS s, entity_id, count(*) AS n "
                "  FROM km.claims WHERE lower(entity_surface) = ANY(%s) "
                " GROUP BY 1,2",
                (sorted(all_names),),
            )
            surf_rows = cur.fetchall()
            by_surface: dict[str, dict[str, int]] = {}
            for s, eid, n in surf_rows:
                by_surface.setdefault(s, {})[str(eid)] = n

            eids = sorted({eid for v in by_surface.values() for eid in v})
            print(
                f"surfaces hit: {len(by_surface)}  distinct live entities: {len(eids)}",
                file=sys.stderr,
            )
            emb: dict[str, list[float]] = {}
            meta: dict[str, dict] = {}
            for i in range(0, len(eids), 50):  # PK-keyed, bounded batches
                chunk = eids[i : i + 50]
                cur.execute(
                    "SELECT entity_id, canonical_name, status, "
                    "       coalesce(length(description),0) AS dlen, "
                    "       description_embedding::text AS v "
                    "  FROM km.entities WHERE entity_id = ANY(%s::uuid[])",
                    (chunk,),
                )
                for eid, cn, st, dlen, v in cur.fetchall():
                    meta[str(eid)] = {"canonical_name": cn, "status": st, "desc_len": dlen}
                    if v:
                        emb[str(eid)] = [float(x) for x in v.strip("[]").split(",")]

    def cos(a: list[float], b: list[float]) -> float:
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(x * x for x in b))
        if na == 0 or nb == 0:
            return float("nan")
        return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)

    def has_cyr(s: str) -> bool:
        return any("Ѐ" <= ch <= "ӿ" for ch in s)

    results = []
    for p in plan:
        live: dict[str, list[str]] = {}
        for n in p["names"]:
            live[n] = sorted(by_surface.get(n.lower(), {}))
        observed = sorted({x for v in live.values() for x in v})
        # Script is a property of the SURFACE that minted/bound the entity, not of
        # canonical_name: every RU surface in this corpus stored a GOST-romanized
        # canonical_name, so a canonical_name test finds zero cross-script pairs.
        cyr_ids = {x for n, v in live.items() if has_cyr(n) for x in v}
        lat_ids = {x for n, v in live.items() if not has_cyr(n) for x in v}
        both = cyr_ids & lat_ids
        pairs = []
        for i in range(len(observed)):
            for j in range(i + 1, len(observed)):
                a, b = observed[i], observed[j]
                ca = meta.get(a, {}).get("canonical_name", "")
                cb = meta.get(b, {}).get("canonical_name", "")
                if a in both or b in both:
                    kind = "shared_surface"
                elif (a in cyr_ids) != (b in cyr_ids):
                    kind = "cross_script"
                else:
                    kind = "same_script"
                c = cos(emb[a], emb[b]) if a in emb and b in emb else None
                pairs.append(
                    {
                        "a": a,
                        "b": b,
                        "a_name": ca,
                        "b_name": cb,
                        "kind": kind,
                        "cosine": None if c is None else round(c, 4),
                        "a_desc_len": meta.get(a, {}).get("desc_len"),
                        "b_desc_len": meta.get(b, {}).get("desc_len"),
                    }
                )
        results.append(
            {
                "anomaly": p["anomaly"],
                "ws_entity": p["ws_entity"],
                "names": p["names"],
                "live_by_surface": live,
                "distinct_live_entities": len(observed),
                "status": (
                    "unobserved"
                    if not observed
                    else "already_merged"
                    if len(observed) == 1
                    else "split"
                ),
                "pairs": pairs,
            }
        )

    json.dump(
        {"twins": results, "entity_meta": meta},
        open(sys.argv[1], "w"),
        ensure_ascii=False,
        indent=1,
    )
    xs = [
        pr["cosine"]
        for r in results
        for pr in r["pairs"]
        if pr["kind"] == "cross_script" and pr["cosine"] is not None
    ]
    print(f"cross-script twin pairs: {len(xs)}", file=sys.stderr)
    if xs:
        xs.sort()
        print(f"min {xs[0]}  p50 {xs[len(xs) // 2]}  max {xs[-1]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
