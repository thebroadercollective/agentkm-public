"""The read side of the d3 recorders: the degradation probe (km status / km health) and the export (DESIGN r1 §3,
§10; review MAJOR-1 c, r1 m5).

* OFF (no ``[decide.record]`` table, ``enabled = false``, every site off): one line, NO query.
* ON: per site with a lever on — open rows against the stated bound, the oldest pending age, terminal counts,
  the recent rate and median wall, whether a drainer holds the singleton lock (a pg_locks read on THIS database,
  not a unit probe: DEP.15). WARN at once when rows are pending and no drainer holds the lock (code review m5);
  WARN "recorder not draining" when the oldest pending row is older than 2 × the site's max_age_s, or when rows
  are pending and NOTHING was recorded over the last max_age_s (an alive-but-paused or latched drainer, review r1
  m5). The class's alert rides the km health roll-up (OI-29: discoverable and alertable; no auto-kill).
* A missing table (a merge before migration 0074 is applied, DEP.05) reads WARN, never a crash.

Every statement is index-backed (decide_records_open_idx, decide_records_site_outcome_idx,
decide_records_site_drained_idx) and declared in :data:`EXPLAIN_SPECS` for the cost gate.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import text

from km.decide import sites as S
from km.decide.drainer import LOCK_HELD_SQL

TABLE_SQL = text("SELECT to_regclass('km.decide_records') IS NOT NULL")
OPEN_SQL = text(
    "SELECT count(*) FILTER (WHERE outcome = 'pending') AS pending, "
    "count(*) FILTER (WHERE outcome = 'running') AS running, "
    "min(enqueued_at) FILTER (WHERE outcome = 'pending') AS oldest "
    "FROM km.decide_records WHERE site = :site AND outcome IN ('pending', 'running')"
)
TOTALS_SQL = text(
    "SELECT outcome, count(*) AS n FROM km.decide_records WHERE site = :site GROUP BY outcome"
)
RECENT_SQL = text(
    "SELECT count(*) AS n, percentile_cont(0.5) WITHIN GROUP (ORDER BY wall_s) AS p50 "
    "FROM km.decide_records WHERE site = :site AND drained_at > clock_timestamp() - make_interval(secs => :secs) "
    "AND outcome = 'recorded'"
)
NOW_SQL = text("SELECT clock_timestamp()")
LOCK_SQL = text(LOCK_HELD_SQL)

#: The cost gate's declared statements (km.common.degradations.probes.explain_specs).
EXPLAIN_SPECS: list[tuple[Any, dict[str, Any]]] = [
    (TABLE_SQL, {}),
    (OPEN_SQL, {"site": "disambig"}),
    (TOTALS_SQL, {"site": "disambig"}),
    (RECENT_SQL, {"site": "disambig", "secs": 900.0}),
    (NOW_SQL, {}),
    (LOCK_SQL, {}),
]

OK, WARN = "ok", "warn"


def _toml() -> Mapping[str, Any] | None:
    try:
        from km.common.config import load_config

        return load_config().toml
    except Exception:  # noqa: BLE001
        return None


def true_bound(lever: S.SiteLever, concurrency: int | None) -> str:
    """The stated bound of open rows (DESIGN r1 §7.1): hard_max + per-commit cap × the commits in flight."""
    per = lever.max_per_ask if lever.site in S.RETRIEVAL_SITES else lever.max_per_doc
    if concurrency is None:
        return f"{lever.hard_max_pending} + {per} x C"
    return str(lever.hard_max_pending + per * concurrency)


def _pool_of(toml: Mapping[str, Any] | None, site: str) -> int | None:
    stage = {"disambig": "resolve", "support": "extract", "figure_gate": "figure"}.get(site)
    if stage is None:
        return None
    try:
        pools = ((toml or {}).get("orchestrator") or {}).get("pools") or {}
        v = pools.get(stage)
        return int(v) if v is not None else None
    except Exception:  # noqa: BLE001
        return None


def reading(conn: Any, toml: Mapping[str, Any] | None) -> tuple[str, str, dict[str, Any]]:
    """``(posture, detail, value)`` — the probe body, with the toml handed in (tests)."""
    lv = S.levers(toml)
    on = {s: lv.sites[s] for s in S.SITES if lv.site(s) is not None}
    if not on:
        extra = f"; {len(lv.invalid)} lever row(s) invalid" if lv.invalid else ""
        return (WARN if lv.invalid else OK), f"off (no recorder lever on){extra}", {"on": False}
    if not conn.execute(TABLE_SQL).scalar():
        return (
            WARN,
            "recorder lever ON but km.decide_records is absent (migration 0074 not applied)",
            {"on": True},
        )
    now = conn.execute(NOW_SQL).scalar()
    held = bool(conn.execute(LOCK_SQL).scalar())
    posture = OK
    parts: list[str] = []
    value: dict[str, Any] = {"on": True, "drainer_lock_held": held, "sites": {}}
    for site, lever in on.items():
        o = conn.execute(OPEN_SQL, {"site": site}).mappings().one()
        totals = {str(r.outcome): int(r.n) for r in conn.execute(TOTALS_SQL, {"site": site})}
        recent = (
            conn.execute(RECENT_SQL, {"site": site, "secs": float(lever.max_age_s)})
            .mappings()
            .one()
        )
        oldest = o["oldest"]
        age = (now - oldest).total_seconds() if oldest is not None else None
        pending = int(o["pending"] or 0)
        stalled = age is not None and age > 2 * lever.max_age_s
        not_recording = (
            pending > 0 and int(recent["n"] or 0) == 0 and age is not None and age > lever.max_age_s
        )
        if stalled or not_recording:
            posture = WARN
        bound = true_bound(lever, _pool_of(toml, site))
        flag = " NOT DRAINING" if stalled else (" NOT RECORDING" if not_recording else "")
        parts.append(
            f"{site}: open {pending + int(o['running'] or 0)}/{bound}"
            + (f" oldest {age:.0f}s" if age is not None else "")
            + f" recorded {totals.get('recorded', 0)}"
            + f" stale {totals.get('dropped_stale', 0)} thinned {totals.get('dropped_thinned', 0)}"
            + f" mismatch {totals.get('state_mismatch', 0)} rejected {totals.get('rejected', 0)}"
            + f" lost {totals.get('lost', 0)} pin_disabled {totals.get('pin_disabled', 0)}"
            + flag
        )
        value["sites"][site] = {
            "pending": pending,
            "running": int(o["running"] or 0),
            "oldest_pending_s": age,
            "bound": bound,
            "totals": totals,
            "recent_recorded": int(recent["n"] or 0),
            "recent_p50_wall_s": float(recent["p50"]) if recent["p50"] is not None else None,
            "stalled": stalled,
            "not_recording": not_recording,
        }
    # code review m5 (D-513): a lever on, rows pending and NO drainer holding the singleton is a WARN at once — not
    # only after 2 x max_age_s, while the queue fills toward its bound and batches are refused.
    any_pending = any(v["pending"] > 0 for v in value["sites"].values())
    if not held and any_pending:
        posture = WARN
    value["no_drainer_with_pending"] = (not held) and any_pending
    detail = ("drainer running; " if held else "NO drainer holds the lock; ") + " | ".join(parts)
    value["level"] = posture
    return posture, detail, value


def probe(conn: Any, hours: int) -> tuple[str, str, dict[str, Any]]:
    """The degradation-catalog probe ``decide_recorder`` (km.common.degradations.probes)."""
    del hours  # state-shaped: the windows are the sites' own max_age_s
    return reading(conn, _toml())


#: The ALLOW-LIST of exported columns (review Q3 (v)): never "all but state".
EXPORT_COLUMNS: tuple[str, ...] = (
    "record_id",
    "site",
    "subject_key",
    "doc_sha256",
    "question_id",
    "question_sha256",
    "option_count",
    "state_sha256",
    "content_sha256",
    "production_outcome",
    # migration 0075 (R-143-61): closed text-free codes of what production did after the decision point
    "production_detail",
    "subject_ids",
    # since the pin split (EVAL.34; migration 0077's deploy) the MODEL digest; earlier rows keep a full-pin digest,
    # which km.common.config.decide_pin_canon maps
    "pin_digest",
    # migration 0077 (R-146-32): the engine build the recorder's identity check read (NULL before 0077's code)
    "engine_build",
    "pin_checked_at",
    "p",
    "answer",
    "label_mass",
    "argmax_is_label",
    "wall_s",
    "outcome",
    "cause",
    "attempts",
    "void",
    "enqueued_at",
    "claimed_at",
    "drained_at",
)


#: Allow-listed columns a database may not have yet (a clone or a deploy window before migration 0077, review m5):
#: exported when present, and their KEY is absent from every row when not (a reader reads an absent build as
#: "unrecorded"). Every other allow-listed column is required: its absence fails the export loudly.
OPTIONAL_EXPORT_COLUMNS: tuple[str, ...] = ("engine_build",)
COLUMNS_SQL = text(
    "SELECT column_name FROM information_schema.columns "
    "WHERE table_schema = 'km' AND table_name = 'decide_records'"
)


def export_columns(conn: Any) -> tuple[str, ...]:
    """:data:`EXPORT_COLUMNS` minus any :data:`OPTIONAL_EXPORT_COLUMNS` this database's table does not carry."""
    present = {str(r[0]) for r in conn.execute(COLUMNS_SQL)}
    return tuple(c for c in EXPORT_COLUMNS if c in present or c not in OPTIONAL_EXPORT_COLUMNS)


def export(conn: Any, out: Path) -> dict[str, int]:
    """Write every TERMINAL row's allow-listed columns to ``out`` (JSONL) and a marker ``out``.done with the counts.
    ``out`` must sit under a ``local-only/`` directory (LANE.09: store ids). Returns the per-outcome counts."""
    if "local-only" not in out.parts:
        raise ValueError("the export goes under a local-only/ directory (LANE.09)")
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = export_columns(conn)
    sql = text(
        "SELECT " + ", ".join(cols) + " FROM km.decide_records "
        "WHERE outcome NOT IN ('pending', 'running') ORDER BY record_id"
    )
    counts: dict[str, int] = {}
    with out.open("w", encoding="utf-8") as fh:
        for r in conn.execute(sql).mappings():
            row = {k: r[k] for k in cols}
            counts[str(row["outcome"])] = counts.get(str(row["outcome"]), 0) + 1
            fh.write(json.dumps(row, default=str, sort_keys=True) + "\n")
    out.with_name(out.name + ".done").write_text(
        json.dumps(counts, sort_keys=True) + "\n", encoding="utf-8"
    )
    return counts


# ------------------------------------------------------------------------------------------- the pin door (review m3)

#: Every distinct stored pin digest and its row count (one READ ONLY transaction; a scan of the table: a deploy-time
#: act, never a probe — it is not in :data:`EXPLAIN_SPECS`).
PIN_DIGESTS_SQL = text(
    "SELECT pin_digest, count(*) AS n FROM km.decide_records WHERE pin_digest IS NOT NULL "
    "GROUP BY pin_digest ORDER BY pin_digest"
)
PIN_DOOR_PASS, PIN_DOOR_UNCOVERED, PIN_DOOR_REFUSED = 0, 1, 2


def pin_door(counts: Mapping[str, int], model_digest: str) -> tuple[int, list[str]]:
    """THE PRECONDITION OF THE PIN SPLIT'S DEPLOY (DESIGN-DPOL section 7 step 1; review m3 (i)), as a door: every
    distinct non-null ``pin_digest`` of ``km.decide_records`` is either a key of the closed legacy table
    (:data:`km.common.config.DECIDE_LEGACY_PINS`) or the CONFIGURED model digest. A digest that is neither would read
    as a second model in every pooled reader (never mis-pooled, but a defect): rc 1 names it, and the fix is to add
    its FULL-pin digest's pin to the legacy table before the deploy goes on. A DEPLOY-TIME door for this split only:
    after a later root or setting move, rows at the previous MODEL digest read UNCOVERED too, and rightly (they are
    another model; a model digest never joins the legacy table). Pure: ``counts`` is ``{digest: rows}``.

    Returns ``(rc, lines)``: one ``PIN-DOOR <digest> rows=<n> <class>`` line per digest, then the verdict line."""
    from km.common.config import DECIDE_LEGACY_PINS

    lines: list[str] = []
    uncovered: list[str] = []
    for digest, n in sorted(counts.items()):
        if digest == model_digest:
            cls = "model (the configured pin's model digest)"
        elif digest in DECIDE_LEGACY_PINS:
            model, build = DECIDE_LEGACY_PINS[digest]
            same = "the configured model" if model == model_digest else f"ANOTHER model {model}"
            cls = f"legacy build={build} -> {same}"
        else:
            cls = "UNCOVERED (neither a legacy key nor the configured model digest)"
            uncovered.append(digest)
        lines.append(f"PIN-DOOR {digest} rows={int(n)} {cls}")
    rc = PIN_DOOR_UNCOVERED if uncovered else PIN_DOOR_PASS
    lines.append(
        f"PIN-DOOR verdict={'FAIL' if uncovered else 'PASS'} digests={len(counts)} "
        f"uncovered={len(uncovered)} model={model_digest}"
    )
    return rc, lines


def read_pin_digests(conn: Any, *, timeout_s: int = 60) -> dict[str, int]:
    """``{digest: rows}`` in ONE READ ONLY transaction with a statement timeout (MIG.06 / MIG.12); refuses
    (RuntimeError) unless the server says the transaction is read only or when the table is absent. Rolls back."""
    conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text(f"SET LOCAL statement_timeout = '{int(timeout_s)}s'"))
    try:
        if conn.execute(text("SHOW transaction_read_only")).scalar() != "on":
            raise RuntimeError("the pin read is not READ ONLY")
        if not conn.execute(TABLE_SQL).scalar_one():
            raise RuntimeError("km.decide_records is absent (migration 0074 not applied)")
        return {str(r.pin_digest): int(r.n) for r in conn.execute(PIN_DIGESTS_SQL)}
    finally:
        conn.rollback()
