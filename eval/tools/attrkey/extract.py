"""THE ONE READ OF THE CLONE: the population, the key pool and their facts, written as files (plan A2, A3.1).

The only module of the kit that talks to a database, and it only reads: one READ ONLY transaction, a statement
timeout, and a door before any query: the database must be a clone by NAME (``km_clone_p3...``, the names
scripts/store-p/p3-restore.sh makes) and by ``current_database()`` (MIG.12, MIG.13). It can never be pointed at
production: that name does not pass the door. The kit writes NOTHING to any database, on the clone as well (a
departure from the plan's A5, which gave the tool its own schema there for SQL joins; the joins are done here and
in Python, so the clone stays byte-for-byte the restore). The registry snapshot (:func:`snapshot`) is therefore a
record, taken before the pass and after it (BG.14).

POPULATION, per language (ru, zh, fa): live rows (not merged) whose name is in the script of that language, whose
``attribute.mint_canonical`` audit row names a chunk of that language, used by at least one live fact on a chunk
of that language and by no live fact on an English chunk. Rows that meet everything but have no mint row are
counted and left out. KEY POOL: live rows with a Latin-script name used by at least one live fact on an English
chunk. "Live fact" = a claim that is not superseded.

Value agreement on a shared entity (guard G6) is decided here, with the store's own comparison
(``km.claims.compare.values_conflict`` under the key's tolerance), and written as two counts a pair.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import text

from attrkey import guards as G
from attrkey import population as P
from attrkey import schema as S
from attrkey.legs import write_counts

CLONE_RE = re.compile(r"^km_clone_p3[a-z0-9_]{0,30}$")
SCRIPT = {"ru": "[Ѐ-ӿ]", "zh": "[㐀-䶿一-鿿]", "fa": "[؀-ۿݐ-ݿﭐ-﷿ﹰ-ﻼ]"}
NONLATIN = "[Ѐ-ӿ؀-ۿݐ-ݿﭐ-﷿ﹰ-ﻼ㐀-䶿一-鿿]"
LATIN = "[A-Za-z]"
STATEMENT_TIMEOUT = "1800s"
SHARED_TABLE = 5
assert (
    "\ufeff" not in SCRIPT["fa"] + NONLATIN
)  # the Arabic presentation range ends at U+FEFC: no BOM in it


class ExtractRefused(RuntimeError):
    """The door did not open. No query ran."""


SQL_ROWS = """
WITH mint AS (
    SELECT DISTINCT (al.ref->>'attribute_id')::uuid AS attribute_id
      FROM km.audit_log al JOIN km.chunks mc ON mc.chunk_id = (al.ref->>'chunk_id')::uuid
     WHERE al.action = 'attribute.mint_canonical' AND al.ref->>'chunk_id' IS NOT NULL AND mc.language = :lang
), used AS (
    SELECT x.attribute_id,
           count(*) FILTER (WHERE ch.language = :lang) AS n_lang,
           count(*) FILTER (WHERE ch.language = 'en') AS n_en
      FROM km.claims x JOIN km.chunks ch ON ch.chunk_id = x.chunk_id
      JOIN km.attributes a ON a.attribute_id = x.attribute_id
     WHERE x.superseded_by IS NULL AND a.status <> 'merged' AND a.merged_into IS NULL
       AND a.canonical_name ~ :script
     GROUP BY 1
)
SELECT a.attribute_id::text AS row_id, a.canonical_name AS name, a.value_type, u.n_lang AS n_facts,
       (m.attribute_id IS NOT NULL) AS minted_here
  FROM used u JOIN km.attributes a ON a.attribute_id = u.attribute_id
  LEFT JOIN mint m ON m.attribute_id = u.attribute_id
 WHERE u.n_lang > 0 AND u.n_en = 0
 ORDER BY 1
"""
SQL_ROW_FACTS = """
SELECT x.attribute_id::text AS row_id, x.entity_id::text AS entity_id, x.doc_id::text AS doc_id,
       e.canonical_name AS entity, e.entity_type, x.value_raw, x.value_norm->>'si_dimension' AS dim
  FROM km.claims x JOIN km.chunks ch ON ch.chunk_id = x.chunk_id
  JOIN km.entities e ON e.entity_id = x.entity_id
 WHERE x.superseded_by IS NULL AND ch.language = :lang AND x.attribute_id = ANY(CAST(:ids AS uuid[]))
 ORDER BY x.attribute_id, x.claim_id
"""
SQL_KEYS = """
SELECT a.attribute_id::text AS key_id, a.canonical_name AS name, a.value_type, a.aliases, a.tolerance,
       count(*) AS n_facts,
       mode() WITHIN GROUP (ORDER BY x.value_norm->>'si_dimension') AS dimension,
       array_agg(DISTINCT e.entity_type ORDER BY e.entity_type) AS entity_types
  FROM km.attributes a JOIN km.claims x ON x.attribute_id = a.attribute_id
  JOIN km.chunks ch ON ch.chunk_id = x.chunk_id
  JOIN km.entities e ON e.entity_id = x.entity_id
 WHERE x.superseded_by IS NULL AND ch.language = 'en' AND a.status <> 'merged' AND a.merged_into IS NULL
   AND a.canonical_name ~ :latin AND a.canonical_name !~ :nonlatin
 GROUP BY a.attribute_id, a.canonical_name, a.value_type, a.aliases, a.tolerance
 ORDER BY 1
"""
SQL_KEY_EXAMPLES = """
SELECT key_id, entity, value_raw FROM (
    SELECT x.attribute_id::text AS key_id, e.canonical_name AS entity, x.value_raw,
           row_number() OVER (PARTITION BY x.attribute_id ORDER BY x.claim_id) AS rn
      FROM km.claims x JOIN km.chunks ch ON ch.chunk_id = x.chunk_id
      JOIN km.entities e ON e.entity_id = x.entity_id
     WHERE x.superseded_by IS NULL AND ch.language = 'en' AND x.attribute_id = ANY(CAST(:ids AS uuid[]))
) t WHERE rn <= :n ORDER BY key_id, rn
"""
SQL_ALIAS_PLACES = """
SELECT DISTINCT x.attribute_id::text AS key_id, ch.language, x.entity_id::text AS entity_id, x.doc_id::text AS doc_id
  FROM km.claims x JOIN km.chunks ch ON ch.chunk_id = x.chunk_id
 WHERE x.superseded_by IS NULL AND ch.language = ANY(:langs) AND x.attribute_surface ~ :nonlatin
   AND x.attribute_id = ANY(CAST(:ids AS uuid[]))
 ORDER BY 1, 2, 3, 4
"""
SQL_SHARED = """
SELECT r.attribute_id::text AS row_id, k.attribute_id::text AS key_id, e.canonical_name AS entity,
       r.value_raw AS row_value, r.value_norm AS row_norm, k.value_raw AS key_value, k.value_norm AS key_norm
  FROM km.claims r JOIN km.chunks rc ON rc.chunk_id = r.chunk_id
  JOIN km.claims k ON k.entity_id = r.entity_id
  JOIN km.chunks kc ON kc.chunk_id = k.chunk_id
  JOIN km.attributes ra ON ra.attribute_id = r.attribute_id
  JOIN km.attributes ka ON ka.attribute_id = k.attribute_id
  JOIN km.entities e ON e.entity_id = r.entity_id
 WHERE r.superseded_by IS NULL AND k.superseded_by IS NULL AND rc.language = :lang AND kc.language = 'en'
   AND r.attribute_id = ANY(CAST(:rows AS uuid[])) AND k.attribute_id = ANY(CAST(:keys AS uuid[]))
   AND ka.value_type = ra.value_type
 ORDER BY 1, 2, 3, r.claim_id, k.claim_id
"""
SQL_SNAPSHOT = """
SELECT (SELECT count(*) FROM km.attributes) AS attributes,
       (SELECT count(*) FROM km.attributes WHERE status = 'merged' OR merged_into IS NOT NULL) AS merged,
       (SELECT coalesce(sum(jsonb_array_length(aliases)), 0) FROM km.attributes) AS aliases,
       (SELECT count(*) FROM km.review_items) AS review_items,
       (SELECT count(*) FROM km.audit_log) AS audit_rows,
       (SELECT count(*) FROM km.claims WHERE superseded_by IS NULL) AS live_claims
"""

Conflict = Callable[[str, Any, Any, Any], "bool | None"]


def store_conflict() -> Conflict:
    """The store's own value comparison under the store's configuration."""
    from km.claims.compare import values_conflict
    from km.common.config import load_config

    cfg = load_config()
    return lambda value_type, a, b, tolerance: values_conflict(
        value_type, a, b, tolerance or {}, cfg
    )


def snapshot(conn: Any) -> dict[str, int]:
    """The registry's sizes: the same before and after a pass that writes nothing."""
    return {k: int(v) for k, v in conn.execute(text(SQL_SNAPSHOT)).mappings().one().items()}


def _examples(facts: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for f in facts:
        pair = (str(f["entity"]), str(f["value_raw"]))
        if pair not in seen and all(pair):
            seen.add(pair)
            out.append({"entity": pair[0], "value": pair[1]})
        if len(out) == S.PANEL_EXAMPLES:
            break
    return out


def collect(
    conn: Any, langs: Sequence[str], conflict: Conflict
) -> tuple[dict[str, list[dict]], list[dict], dict]:
    """(rows a language, keys, counts) from one connection. Reads only."""
    counts: dict[str, Any] = {"languages": {}}
    key_rows = [
        dict(r)
        for r in conn.execute(text(SQL_KEYS), {"latin": LATIN, "nonlatin": NONLATIN}).mappings()
    ]
    key_ids = [k["key_id"] for k in key_rows]
    examples: dict[str, list[dict]] = {}
    for r in conn.execute(
        text(SQL_KEY_EXAMPLES), {"ids": key_ids, "n": 3 * S.PANEL_EXAMPLES}
    ).mappings():
        examples.setdefault(r["key_id"], []).append(dict(r))
    places: dict[tuple[str, str], list[str]] = {}
    for r in conn.execute(
        text(SQL_ALIAS_PLACES), {"langs": list(langs), "nonlatin": NONLATIN, "ids": key_ids}
    ).mappings():
        places.setdefault((r["key_id"], r["language"]), []).append(
            f"{r['entity_id']}|{r['doc_id']}"
        )
    tolerance = {k["key_id"]: k["tolerance"] for k in key_rows}
    keys = []
    for k in key_rows:
        ex = _examples(examples.get(k["key_id"], []))
        if not ex:
            continue  # a key none of whose English facts has an entity name and a value cannot be shown or judged
        aliases = {}
        for lang in langs:
            script = re.compile(SCRIPT[lang])
            n = len(
                {G.fold(a) for a in (k["aliases"] or []) if isinstance(a, str) and script.search(a)}
            )
            inc = places.get((k["key_id"], lang), [])
            if n or inc:
                aliases[lang] = {"n": n, "incidence": inc}
        keys.append(
            {
                "key_id": k["key_id"],
                "name": k["name"],
                "value_type": k["value_type"],
                "n_facts": int(k["n_facts"]),
                "dimension": k["dimension"],
                "examples": ex,
                "entity_types": list(k["entity_types"] or []),
                "aliases": aliases,
            }
        )
    counts["keys"] = len(keys)
    counts["keys_left_out_no_example"] = len(key_rows) - len(keys)
    kept_keys = [k["key_id"] for k in keys]
    rows_by_lang: dict[str, list[dict]] = {}
    for lang in langs:
        pop = [
            dict(r)
            for r in conn.execute(text(SQL_ROWS), {"lang": lang, "script": SCRIPT[lang]}).mappings()
        ]
        minted = [r for r in pop if r["minted_here"]]
        ids = [r["row_id"] for r in minted]
        facts: dict[str, list[dict]] = {}
        for r in conn.execute(text(SQL_ROW_FACTS), {"lang": lang, "ids": ids}).mappings():
            facts.setdefault(r["row_id"], []).append(dict(r))
        shared: dict[str, dict[str, dict[str, Any]]] = {}
        value_type_of = {x["row_id"]: x["value_type"] for x in minted}
        for r in conn.execute(
            text(SQL_SHARED), {"lang": lang, "rows": ids, "keys": kept_keys}
        ).mappings():
            cell = shared.setdefault(r["row_id"], {}).setdefault(
                r["key_id"],
                {"key_id": r["key_id"], "n_comparable": 0, "n_conflict": 0, "table": []},
            )
            verdict = conflict(
                value_type_of[r["row_id"]], r["row_norm"], r["key_norm"], tolerance[r["key_id"]]
            )
            if verdict is not None:
                cell["n_comparable"] += 1
                cell["n_conflict"] += bool(verdict)
            if len(cell["table"]) < SHARED_TABLE and r["row_value"] and r["key_value"]:
                cell["table"].append(
                    {
                        "entity": r["entity"],
                        "row_value": r["row_value"],
                        "key_value": r["key_value"],
                    }
                )
        recs, no_example = [], 0
        for r in minted:
            fs = facts.get(r["row_id"], [])
            ex = _examples(fs)
            if not ex:
                no_example += 1
                continue
            recs.append(
                {
                    "row_id": r["row_id"],
                    "lang": lang,
                    "name": r["name"],
                    "value_type": r["value_type"],
                    "n_facts": int(r["n_facts"]),
                    "dimension": G.dominant(f["dim"] for f in fs),
                    "incidence": sorted({f"{f['entity_id']}|{f['doc_id']}" for f in fs}),
                    "examples": ex,
                    "entity_types": sorted({f["entity_type"] for f in fs if f["entity_type"]}),
                    "shared": [shared[r["row_id"]][k] for k in sorted(shared.get(r["row_id"], {}))],
                }
            )
        rows_by_lang[lang] = recs
        strata = Counter(S.stratum_of(r["n_facts"]) for r in recs)
        counts["languages"][lang] = {
            "rows": len(recs),
            "rows_left_out_no_mint_row_of_this_language": len(pop) - len(minted),
            "rows_left_out_no_example": no_example,
            "head_rows": strata[S.STRATUM_HEAD],
            "tail_rows": strata[S.STRATUM_TAIL],
            "facts": sum(r["n_facts"] for r in recs),
            "text_valued_rows": sum(r["value_type"] == "text" for r in recs),
            "rows_with_a_dimension": sum(r["dimension"] is not None for r in recs),
            "rows_with_a_shared_key": sum(bool(r["shared"]) for r in recs),
            "shared_pairs": sum(len(r["shared"]) for r in recs),
        }
    return rows_by_lang, keys, counts


def check_clone_name(name: str) -> None:
    if not CLONE_RE.fullmatch(name or ""):
        raise ExtractRefused(
            f"{name!r} is not a clone name (km_clone_p3...): the extract reads a clone and nothing else"
        )


def _engine_connect() -> Callable[[], Any]:
    """The store's engine, refused BEFORE any connection when KM_DATABASE_URL is not set: unset, the engine would
    fall back to the production database (MIG.13), and a door that connects there first is no door."""
    if not os.environ.get("KM_DATABASE_URL"):
        raise ExtractRefused(
            "KM_DATABASE_URL is not set: export it at the clone; nothing was connected to"
        )
    from km.common.db import make_engine

    return make_engine().connect


def run(root: Path, expect_db: str, *, connect: Callable[[], Any] | None = None) -> dict[str, Any]:
    """Read the clone named ``expect_db`` and write the extract and ``counts/extract.json``."""
    check_clone_name(expect_db)
    cfg = P.load_config(root)
    connect = connect or _engine_connect()
    with connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
        db = conn.execute(text("SELECT current_database()")).scalar_one()
        if db != expect_db:
            raise ExtractRefused(
                "the connection is to another database than the clone named: nothing was read"
            )
        before = snapshot(conn)
        rows, keys, counts = collect(conn, cfg.langs, store_conflict())
        conn.rollback()
    shas = P.write_extract(root, rows, keys)
    out = {
        **counts,
        "database": db,
        "registry_before": before,
        "files_sha256": shas,
        "config_sha256": cfg.sha256(),
    }
    write_counts(root, "extract", out)
    return out


def run_snapshot(
    root: Path, expect_db: str, name: str, *, connect: Callable[[], Any] | None = None
) -> dict[str, Any]:
    """Take the registry snapshot again (after the pass) and say whether it equals the extract's."""
    check_clone_name(expect_db)
    connect = connect or _engine_connect()
    with connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        if conn.execute(text("SELECT current_database()")).scalar_one() != expect_db:
            raise ExtractRefused(
                "the connection is to another database than the clone named: nothing was read"
            )
        now = snapshot(conn)
        conn.rollback()
    before = json.loads((root / "counts" / "extract.json").read_text(encoding="utf-8"))[
        "registry_before"
    ]
    out = {
        "database": expect_db,
        "registry": now,
        "registry_before": before,
        "unchanged": now == before,
    }
    write_counts(root, f"snapshot-{name}", out)
    return out
