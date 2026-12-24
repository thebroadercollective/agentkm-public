"""OI-149 first action — read-only sample + classification input for the 2-surface class.

Bounded / OI-201-safe: no vector column is read, aggregated, sorted or grouped anywhere.
"""

from __future__ import annotations

import json
import os
import random
import re
import sys
import unicodedata

import psycopg

PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
WS = re.compile(r"\s+")


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).casefold()
    s = PUNCT.sub(" ", s)
    return WS.sub(" ", s).strip()


def main() -> int:
    with psycopg.connect(os.environ["KM_DATABASE_URL"]) as conn:
        conn.read_only = True
        cur = conn.cursor()
        cur.execute("SELECT set_config('statement_timeout','300000',true)")
        cur.execute("SELECT set_config('work_mem','32MB',true)")
        cur.execute(
            """
            WITH s AS (
              SELECT entity_id, count(DISTINCT entity_surface) AS n, count(*) AS claims
                FROM km.claims WHERE entity_id IS NOT NULL GROUP BY entity_id
            )
            SELECT c.entity_id, array_agg(DISTINCT c.entity_surface) AS surfaces,
                   max(s.claims) AS claims
              FROM km.claims c JOIN s USING (entity_id)
             WHERE s.n = 2
             GROUP BY c.entity_id
            """
        )
        rows = cur.fetchall()
        two = []
        for eid, surfaces, claims in rows:
            a, b = sorted(surfaces)
            two.append(
                {
                    "entity_id": str(eid),
                    "surfaces": [a, b],
                    "claims": int(claims),
                    "variant": norm(a) == norm(b),
                }
            )
        nonvariant = [t for t in two if not t["variant"]]
        print(
            f"2-surface entities {len(two)} (claims {sum(t['claims'] for t in two)}); "
            f"NON-VARIANT {len(nonvariant)} (claims {sum(t['claims'] for t in nonvariant)})",
            file=sys.stderr,
        )

        rng = random.Random(20260807)
        sample = rng.sample(nonvariant, 30)
        ids = [t["entity_id"] for t in sample]

        cur.execute(
            "SELECT entity_id, canonical_name, entity_type, entity_class, status, "
            "       coalesce(description,'') AS description "
            "  FROM km.entities WHERE entity_id = ANY(%s::uuid[])",
            (ids,),
        )
        meta = {
            str(r[0]): dict(
                zip(
                    ["canonical_name", "entity_type", "entity_class", "status", "description"],
                    r[1:],
                    strict=True,
                )
            )
            for r in cur.fetchall()
        }

        cur.execute(
            "SELECT ref->>'entity_id' AS eid, action, ref "
            "  FROM km.audit_log "
            " WHERE action IN ('resolver.bind','resolver.hard_id_bind','resolver.mint',"
            "                  'resolver.mint_provisional','relate.mint','relate.mint_provisional',"
            "                  'resolver.year_veto','resolver.section_label_divert') "
            "   AND ref->>'entity_id' = ANY(%s)",
            (ids,),
        )
        audit: dict[str, list] = {i: [] for i in ids}
        for eid, action, ref in cur.fetchall():
            if eid in audit:
                audit[eid].append({"action": action, "ref": ref})

        cur.execute(
            "SELECT entity_id, alias, language FROM km.entity_aliases "
            " WHERE entity_id = ANY(%s::uuid[])",
            (ids,),
        )
        aliases: dict[str, list] = {i: [] for i in ids}
        for eid, alias, lang in cur.fetchall():
            aliases[str(eid)].append({"alias": alias, "language": lang})

        # per-surface claim counts + one example doc, bounded to the 30 sampled entities
        cur.execute(
            "SELECT entity_id, entity_surface, count(*) AS n, count(DISTINCT doc_id) AS docs "
            "  FROM km.claims WHERE entity_id = ANY(%s::uuid[]) "
            " GROUP BY 1,2",
            (ids,),
        )
        per_surface: dict[str, list] = {i: [] for i in ids}
        for eid, surf, n, docs in cur.fetchall():
            per_surface[str(eid)].append({"surface": surf, "claims": int(n), "docs": int(docs)})

    out = {
        "population": {
            "two_surface_entities": len(two),
            "two_surface_claims": sum(t["claims"] for t in two),
            "non_variant_entities": len(nonvariant),
            "non_variant_claims": sum(t["claims"] for t in nonvariant),
        },
        "sample_seed": 20260807,
        "sample": [
            {
                **t,
                "meta": meta.get(t["entity_id"], {}),
                "aliases": aliases.get(t["entity_id"], []),
                "per_surface": sorted(
                    per_surface.get(t["entity_id"], []), key=lambda r: -r["claims"]
                ),
                "audit": audit.get(t["entity_id"], []),
            }
            for t in sample
        ],
    }
    json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False, indent=1, default=str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
