"""Evidence-pack generator for the entity_merge top slice (triage ruling leg 2).

Owner-ratified 2026-08-18 (session 37 — brief §2.2): generate one markdown
evidence pack per OPEN ``entity_merge`` item in the top slice, selected by
**combined pair claim_count** (not ``impact``, which counts the left side only —
brief §1 caveat), both sides un-merged. Packs follow the NFR-5 drill candidate
format, machine-leaner: entity table, ref summary (score flagged per OI-110 —
score is NOT evidence), per-side claim samples with provenance, alias rows.

Decisions stay HUMAN (invariant 3): a pack argues nothing; it collects what the
reviewer needs so the decision takes seconds, not minutes.

Read-only; OI-201 discipline (statement_timeout, no vector columns).

Usage:
    python eval/tools/merge_pack_gen.py --top 50 --out eval/reports/session-37/merge-packs
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import sqlalchemy as sa

TOP_SLICE_SQL = """
WITH pairs AS (
  SELECT ri.item_id, ri.impact, ri.created_at, ri.ref,
         (ri.ref->>'left_entity_id')::uuid  AS l,
         (ri.ref->>'right_entity_id')::uuid AS r
  FROM km.review_items ri
  WHERE ri.kind = 'entity_merge' AND ri.status = 'open'
)
SELECT p.item_id, p.impact, p.created_at, p.ref, p.l, p.r,
       el.claim_count + er.claim_count AS combined_claims
FROM pairs p
JOIN km.entities el ON el.entity_id = p.l
JOIN km.entities er ON er.entity_id = p.r
WHERE el.status <> 'merged' AND er.status <> 'merged'
  AND el.claim_count + er.claim_count >= :floor
ORDER BY el.claim_count + er.claim_count DESC, p.item_id
LIMIT :top
"""

ENTITY_SQL = """
SELECT entity_id, canonical_name, entity_class::text, entity_type, description,
       identifiers, status, claim_count, merged_from, resolver_version
FROM km.entities WHERE entity_id = :e
"""

ALIAS_SQL = """
SELECT alias, language, seen_count FROM km.entity_aliases
WHERE entity_id = :e ORDER BY seen_count DESC LIMIT 5
"""

CLAIM_SAMPLE_SQL = """
SELECT c.claim_id, c.quote, c.attribute_surface, c.value_raw, c.language,
       c.advisory, c.char_start, c.char_end, d.filename
FROM km.claims c JOIN km.documents d ON d.doc_id = c.doc_id
WHERE c.entity_id = :e AND c.superseded_by IS NULL
ORDER BY c.authority_tier, c.extraction_conf DESC LIMIT :n
"""


def esc(s: str | None, n: int = 90) -> str:
    if not s:
        return ""
    s = s.replace("|", "\\|").replace("\n", " ")
    return s[:n] + ("…" if len(s) > n else "")


def entity_block(conn: sa.Connection, eid) -> dict:
    e = conn.execute(sa.text(ENTITY_SQL), {"e": eid}).one()._asdict()
    e["aliases"] = [dict(a._mapping) for a in conn.execute(sa.text(ALIAS_SQL), {"e": eid})]
    e["claims"] = [
        dict(c._mapping) for c in conn.execute(sa.text(CLAIM_SAMPLE_SQL), {"e": eid, "n": 4})
    ]
    return e


def render(item, left: dict, right: dict, rank: int) -> str:
    ref = item.ref if isinstance(item.ref, dict) else json.loads(item.ref)
    lines = [
        f"# merge pack {rank:03d} — «{esc(left['canonical_name'], 40)}» vs "
        f"«{esc(right['canonical_name'], 40)}»",
        "",
        f"- **review item**: `{item.item_id}` (open, created {item.created_at:%Y-%m-%d %H:%M}Z)",
        f"- **combined claims**: {item.combined_claims} · impact (left-only): {item.impact}",
        f"- **ref**: source `{ref.get('source')}` · path `{ref.get('decision_path')}` · "
        f"score {ref.get('score')} — ⚠ score is NOT evidence (OI-110); judge from the rows below",
        "",
        "## The two entities",
        "",
        "| | LEFT | RIGHT |",
        "|---|---|---|",
        f"| entity_id | `{left['entity_id']}` | `{right['entity_id']}` |",
        f"| canonical_name | {esc(left['canonical_name'])} | {esc(right['canonical_name'])} |",
        f"| type / class | {left['entity_type']} / {left['entity_class']} "
        f"| {right['entity_type']} / {right['entity_class']} |",
        f"| status | {left['status']} | {right['status']} |",
        f"| claim_count | {left['claim_count']} | {right['claim_count']} |",
        f"| identifiers | {esc(json.dumps(left['identifiers'], ensure_ascii=False), 60)} "
        f"| {esc(json.dumps(right['identifiers'], ensure_ascii=False), 60)} |",
        f"| description | {esc(left['description'])} | {esc(right['description'])} |",
    ]
    same_desc = bool(left["description"]) and left["description"] == right["description"]
    if same_desc:
        lines.append("")
        lines.append(
            "⚠ **descriptions are byte-identical** — the enumerated-list artifact class; "
            "the similarity score largely reflects this, not entity identity."
        )
    for side, e in (("LEFT", left), ("RIGHT", right)):
        lines += ["", f"## {side} aliases + claim sample", ""]
        if e["aliases"]:
            lines.append(
                "aliases: "
                + ", ".join(
                    f"«{esc(a['alias'], 30)}» ({a['language']}, seen {a['seen_count']})"
                    for a in e["aliases"]
                )
            )
        lines += ["", "| quote | attribute | value | doc |", "|---|---|---|---|"]
        for c in e["claims"]:
            lines.append(
                f"| {esc(c['quote'], 70)} | {esc(c['attribute_surface'], 30)} "
                f"| {esc(c['value_raw'], 30)} | {esc(c['filename'], 35)} |"
            )
    lines += [
        "",
        "## Decision checklist (human)",
        "",
        "- Same real-world referent? (types match: "
        f"{'YES' if left['entity_type'] == right['entity_type'] else '**NO — ' + left['entity_type'] + ' vs ' + right['entity_type'] + '**'})",
        "- Split-over-merge: when in doubt, REJECT (false merge ≈ 0 is the invariant).",
        "- Rejecting permanently burns this pair from machine re-filing (ANY-status dedupe).",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=50)
    ap.add_argument("--floor", type=int, default=50, help="min combined claim_count")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    dsn = os.environ["KM_DATABASE_URL"]
    if "/km_test" in dsn or "/km_e2e" in dsn:
        print("refusing: production km only", file=sys.stderr)
        return 2
    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )
    args.out.mkdir(parents=True, exist_ok=True)

    index = ["# entity_merge evidence packs — top slice by combined claim_count", ""]
    with engine.connect() as conn:
        conn.execute(sa.text("SET statement_timeout = '120s'"))
        conn.execute(sa.text("SET work_mem = '64MB'"))
        items = conn.execute(sa.text(TOP_SLICE_SQL), {"top": args.top, "floor": args.floor}).all()
        for rank, item in enumerate(items, 1):
            left = entity_block(conn, item.l)
            right = entity_block(conn, item.r)
            fname = f"pack-{rank:03d}-{str(item.item_id)[:8]}.md"
            (args.out / fname).write_text(render(item, left, right, rank), encoding="utf-8")
            index.append(
                f"- [{rank:03d}]({fname}) `{esc(left['canonical_name'], 30)}` vs "
                f"`{esc(right['canonical_name'], 30)}` — combined {item.combined_claims} claims"
            )
    (args.out / "INDEX.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    print(f"wrote {len(items)} packs + INDEX.md to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
