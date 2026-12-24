"""Reset-survivable export of the calibration gold and the weekly QA verdicts (P4 §3.4).

The owner's testing-artifacts directive: DB content is a testing artifact and the backlog
is expected to dissolve at the next reset. So everything that must outlive that gets
exported under `eval/`, keyed by CONTENT (doc sha256 + surfaces), never by a bare DB UUID.

Two modes:

* **gold** (default) — the calibration gold. Joins the draw manifest (which already carries
  the per-side evidence snapshot) to the sitting's verdict log and writes
  `eval/gold/resolution/adjudication/gold-YYYY-MM/{items,verdicts}.jsonl` + `README.md`.
  Needs NO database: the manifest is the snapshot. After a reset the gold is re-keyed by
  `pair_key`, and anything that does not re-key is still usable OFFLINE — the calibration
  scorer reads these files and never touches a DB (§4.3).

* **qa** — the weekly human QA verdicts (P3 §6.3 item 3), read from the
  `adjudication_qa.verdict` audit rows and written to
  `eval/reports/qa/adjudication/<ISO-year-week>.jsonl`. Content keys are resolved from the
  live registry where possible; where a side has since been merged away the row is written
  with `content_key_resolved: false` rather than a fabricated key.

Sibling note: the synthetic `eval/gold/resolution/pairs.jsonl` (146 rows) is a DIFFERENT
set and is not touched by this tool.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from adjudication_gold_draw import load_manifest
from adjudication_gold_sit import load_log

from km.claims.adjudication.pair_key import pair_key_from_sides
from km.review.qa_gate import QA_VERDICT_AUDIT_ACTION

#: Fields of the per-item evidence snapshot that go into the export. `item_id` and
#: `entity_id` ride along ONLY as informational, explicitly non-durable pointers.
NON_DURABLE_NOTE = (
    "item_id and entity_id are LIVE-DB pointers and do NOT survive a reset. pair_key is "
    "the durable content key; match on it and nothing else."
)


def build_gold_export(
    manifest_items: list[dict[str, Any]],
    verdicts: dict[str, Any],
) -> tuple[list[dict], list[dict], dict[str, int]]:
    """Join the draw manifest to the sitting log. Returns (items, verdict rows, stats)."""
    items: list[dict] = []
    rows: list[dict] = []
    stats = {"drawn": len(manifest_items), "adjudicated": 0, "unadjudicated": 0}
    for m in manifest_items:
        v = verdicts.get(m["item_id"])
        if v is None:
            stats["unadjudicated"] += 1
            continue
        stats["adjudicated"] += 1
        # Recompute the key from the snapshot rather than trusting the manifest's copy: the
        # export is what everything downstream matches on, so it must be derivable from the
        # evidence that ships with it.
        key = pair_key_from_sides(m["left"], m["right"])
        items.append(
            {
                "pair_key": key,
                "stratum": m["stratum"],
                "decile": m.get("decile"),
                "score": m.get("score"),
                "decision_path": m.get("decision_path"),
                "source": m.get("source"),
                "combined_claims": m.get("combined_claims"),
                "left": m["left"],
                "right": m["right"],
                "item_id": m["item_id"],
                "_non_durable": ["item_id", "left.entity_id", "right.entity_id"],
            }
        )
        rows.append(
            {
                "pair_key": key,
                "verdict": v.verdict,
                "note": v.note,
                "decided_at": v.decided_at,
                "actor": v.actor,
                "effect": v.effect,
                "item_id": m["item_id"],
            }
        )
    return items, rows, stats


def render_readme(header: dict, stats: dict, out_name: str) -> str:
    return (
        "\n".join(
            [
                f"# adjudication calibration gold — `{out_name}`",
                "",
                "Human ground truth for the machine-adjudication plane (session-39 Package 4 §3.4).",
                "Reset-survivable by construction: every row carries its own evidence snapshot and",
                "is keyed by content, so this directory keeps working after the dev-era backlog",
                "dissolves.",
                "",
                "## Provenance",
                "",
                f"- draw seed: `{header.get('seed')}` · drawn {header.get('drawn_at')}",
                f"- drawn {stats['drawn']} · adjudicated {stats['adjudicated']} · "
                f"not adjudicated {stats['unadjudicated']}",
                f"- strata: `{json.dumps(header.get('by_stratum', {}))}`",
                f"- shortfalls at draw time: `{json.dumps(header.get('shortfalls', {}))}`",
                f"- human-touched items excluded from the population: "
                f"{header.get('human_touched_excluded')}",
                "",
                "**Supersession.** This gold was drawn POST-OI-190, so it supersedes the pre-batch",
                "population assumed by the ratified session-37 band-retuning design. The population",
                "census at draw time is in `population_census` below.",
                "",
                "## Files",
                "",
                "- `items.jsonl` — one row per gold pair: `pair_key`, producer stratum, decile,",
                "  score, and the full per-side evidence snapshot (canonical name, class/type,",
                "  status, claim_count, aliases, up to 4 claims with `doc_sha256` + filename +",
                "  quote + attribute surface + raw value).",
                "- `verdicts.jsonl` — `pair_key`, human verdict (`accept`/`reject`/`unsure`), note,",
                "  `decided_at`, actor, and `effect` (what actually happened in the DB — an",
                "  `accept` recorded under `--accepts=defer` did NOT merge).",
                "",
                f"⚠ {NON_DURABLE_NOTE}",
                "",
                "## Re-keying after a reset",
                "",
                "1. Re-run the plane over the new queue; its decision stream carries `pair_key`.",
                "2. Match gold to decisions on `pair_key` — `eval/tools/adjudication_calibrate.py`",
                "   does exactly this and reports unmatched gold as MISSING EVIDENCE, never as",
                "   agreement.",
                "3. Gold that does not re-key stays usable OFFLINE: the snapshots here are enough",
                "   to score a model with no database at all.",
                "",
                "## Population census at draw time",
                "",
                "```json",
                json.dumps(header.get("population_census", []), indent=2, default=str),
                "```",
            ]
        )
        + "\n"
    )


def export_gold(gold_dir: Path, out: Path, *, log_path: Path | None = None) -> dict[str, int]:
    header, manifest_items = load_manifest(gold_dir / "manifest.jsonl")
    verdicts = load_log(log_path or (gold_dir / "verdicts.jsonl"))
    items, rows, stats = build_gold_export(manifest_items, verdicts)
    out.mkdir(parents=True, exist_ok=True)
    _write_jsonl(out / "items.jsonl", items)
    _write_jsonl(out / "verdicts.jsonl", rows)
    (out / "README.md").write_text(render_readme(header, stats, out.name), encoding="utf-8")
    return stats


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")


# --------------------------------------------------------------------------- QA export
QA_AUDIT_SQL = f"""
SELECT al.id, al.ts, al.actor, al.ref
  FROM km.audit_log al
 WHERE al.action = '{QA_VERDICT_AUDIT_ACTION}'
   AND al.ts >= :since AND al.ts < :until
 ORDER BY al.id
"""

_SIDE_SQL = """
SELECT e.canonical_name, e.entity_class::text AS entity_class, e.status,
       (SELECT array_agg(a.alias ORDER BY a.seen_count DESC, a.alias)
          FROM (SELECT alias, seen_count FROM km.entity_aliases WHERE entity_id = e.entity_id
                 ORDER BY seen_count DESC, alias LIMIT 5) a) AS aliases
  FROM km.entities e WHERE e.entity_id = :e
"""


def _side_for_key(conn, entity_id) -> dict | None:
    row = conn.execute(sa.text(_SIDE_SQL), {"e": entity_id}).mappings().one_or_none()
    if row is None:
        return None
    return {
        "canonical_name": row["canonical_name"],
        "entity_class": row["entity_class"],
        "aliases": list(row["aliases"] or []),
        "claims": [],
    }


def export_qa(conn, *, since: dt.datetime, until: dt.datetime) -> list[dict]:
    """Content-key the week's QA verdicts. Best-effort keys, honestly flagged."""
    out: list[dict] = []
    for r in conn.execute(sa.text(QA_AUDIT_SQL), {"since": since, "until": until}).mappings():
        ref = r["ref"] or {}
        row: dict[str, Any] = {
            "ts": r["ts"],
            "actor": r["actor"],
            "item_id": ref.get("item_id"),
            "kind": ref.get("kind"),
            "scope": ref.get("scope"),
            "arm": ref.get("arm"),
            "campaign_id": ref.get("campaign_id"),
            "producer": ref.get("producer"),
            "verdict": ref.get("verdict"),
            "note": ref.get("note"),
            "closed_by": ref.get("closed_by"),
            # ⚠ Carried, never collapsed into `verdict`. A `refused:human_decided` disagree
            # is a HUMAN-vs-HUMAN disagreement — the machine plane's counts exclude it
            # (owner ruling 2026-08-23) — and exporting it as a plain `disagree` label would
            # put it back into whatever downstream reads this file as machine evidence.
            # "" on every row written before the marker existed, and on every ordinary one.
            "effect": ref.get("effect", ""),
            "pair_key": None,
            "content_key_resolved": False,
        }
        item = conn.execute(
            sa.text("SELECT ref FROM km.review_items WHERE item_id = :i"),
            {"i": ref.get("item_id")},
        ).scalar_one_or_none()
        if item and item.get("left_entity_id") and item.get("right_entity_id"):
            left = _side_for_key(conn, item["left_entity_id"])
            right = _side_for_key(conn, item["right_entity_id"])
            if left and right:
                row["pair_key"] = pair_key_from_sides(left, right)
                row["content_key_resolved"] = True
                row["left"], row["right"] = left, right
        out.append(row)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=("gold", "qa"), default="gold")
    ap.add_argument("--gold", type=Path, default=Path("eval/reports/session-39/adjudication-gold"))
    ap.add_argument("--log", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--days", type=int, default=7, help="qa mode: window ending now")
    args = ap.parse_args(argv)

    if args.mode == "gold":
        out = args.out or Path(f"eval/gold/resolution/adjudication/gold-{dt.date.today():%Y-%m}")
        stats = export_gold(args.gold, out, log_path=args.log)
        print(f"exported {stats['adjudicated']}/{stats['drawn']} adjudicated gold rows -> {out}")
        return 0

    until = dt.datetime.now(dt.UTC)
    since = until - dt.timedelta(days=args.days)
    y, w, _ = until.date().isocalendar()
    out = args.out or Path(f"eval/reports/qa/adjudication/{y}-W{w:02d}.jsonl")
    dsn = os.environ["KM_DATABASE_URL"]
    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )
    with engine.connect() as conn:
        conn.execute(sa.text("SET statement_timeout = '120s'"))
        rows = export_qa(conn, since=since, until=until)
    out.parent.mkdir(parents=True, exist_ok=True)
    _write_jsonl(out, rows)
    unresolved = sum(1 for r in rows if not r["content_key_resolved"])
    print(f"exported {len(rows)} QA verdicts -> {out} ({unresolved} without a content key)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
