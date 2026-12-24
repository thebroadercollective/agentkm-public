"""OI-658 (session 131 lane r658): re-overlay km.toml onto the SEEDED admin-editable ``km.config`` rows after a reset.

WHY. ``deploy/reset-dev.sh`` re-runs every migration plus ``deploy/seed-config.sql``, and their literal INSERTs seed
``km.config`` with the values the files carried when they were written — migration 0001 seeds
``retrieval.dense_top_k_visual = 50`` against the owner-ruled km.toml 10 (R-110-8). Seeding is ``ON CONFLICT DO
NOTHING`` and :func:`km.common.config.effective_config` overlays every ``admin_editable`` row onto km.toml, so after a
reset the ``/ask`` path (merged view) silently diverges from every measurement instrument (km.toml only) on each
two-path lever (F-s130-12). Migrations are immutable (their bytes are fingerprinted), so the repair runs AFTER the
seed: every row :func:`effective_config` would overlay whose value differs from km.toml is re-set to km.toml's value.

WHAT IS TOUCHED — exactly the rows that make the two paths diverge AND that a sanctioned writer may set:

* the row is flagged ``admin_editable`` (only those reach the merged view — a ``false`` row is visibility only and is
  never read or written here, so every ``ADMIN_EDITABLE_EXCLUDE`` key and every km.toml-only subtree seeded by
  :func:`km.common.config.seed_config_table` is untouched by construction);
* km.toml carries the key (a migration-only key such as ``authority_tier_by_source_type`` has no km.toml value to
  overlay);
* the values differ — by value OR by JSON class (``value_type_of``): ``10.0`` vs ``10`` and ``0`` vs ``false`` compare
  equal under Python ``==`` but the merged view hands /ask a different type (Fable r1 MINOR-3);
* the CODE calls the key admin-editable (:func:`is_admin_editable`: ``ADMIN_EDITABLE_EXCLUDE`` and the excluded
  subtrees ``retrieval.redesign.``, ``retrieval.rerank_by_model.``, ``prompts.``, ... are not; ``claims.`` and
  ``languages.`` are under no admin-editable prefix at all). A divergent row flagged ``admin_editable`` that the code
  does NOT call admin-editable has no sanctioned writer (the admin PUT 404s on it): that row is REFUSED — left as it
  is and reported — and the remedy is a flag / migration fix or a km.toml change, never a PUT;
* the row was never written by an admin (``updated_by IS NULL``). An admin PUT is M18's authority and is never
  clobbered: it is REPORTED (``kept-admin-edit``), not refused. The rule reads ``km.config.updated_by`` (set by the
  PUT), never the audit log; on a freshly reset database every ``updated_by`` is NULL, so it is live only for the
  standalone CLI run against a database an admin has edited;
* the km.toml value has the row's ``value_type`` (an int into a ``float`` row is allowed). A type mismatch is REFUSED.
  After an int-into-float overlay the row's ``value_type`` tag stays ``float`` while the stored JSON is the km.toml int
  (what /ask then reads — ``effective_config`` does not coerce); the admin PUT on the same row stores ``float(value)``
  (``km.api.config.validate_config_value``). The two sanctioned writers thus leave different JSON classes; not drift.

PER KEY (Fable r1 MINOR-1): the rows are independent levers with no joint invariant, so every sanctioned divergence
is written even when another row is refused; the refused rows are reported and the CLI exits 3. An all-or-nothing
refusal would leave the KNOWN seed literals in place — OI-658's symptom — because of an unrelated row.

Re-overlay rather than refuse-on-divergence: after a reset every divergent row is a seed literal (no admin can have
written it yet) and km.toml is the owner-ruled value, so a refusal would only stop every reset on the known
``dense_top_k_visual`` literal and send the operator to make the same write by hand. Refusal is kept for the cases
where km.toml's value cannot be written by the sanctioned rules.

AUDIT. Each overlaid key is one ``UPDATE`` (compare-and-set on the seeded value) plus one ``km.audit_log`` row
(action ``config.reset_overlay``; ref ``{key, value, previous, note, source}``) in ONE transaction for the whole
plan (a compare-and-set miss or a failed post-state check rolls the whole transaction back, exit 3) — the admin PUT's effect-plus-audit form (``km.api.config.edit_config``). ``updated_by`` stays NULL: the row
still mirrors km.toml (the admin GET's ``source='toml'`` stays true), and a later overlay keeps tracking km.toml.

CLI (dry-run by default): ``python -m km.common.config_overlay --expect-db <name> [--toml <path>] [--apply]``. The
DSN is ``KM_DATABASE_URL``; ``current_database()`` must equal ``--expect-db`` or it refuses (an unset DSN falls back
to ``/etc/km/env``, so the name is asserted, never assumed). Exit 0 = every divergence overlaid (or, dry run, the
plan printed with no refusal); 3 = at least one row refused (every sanctioned row still written under --apply), or a
compare-and-set / post-state failure (nothing written); 9 = wrong database. Run with --apply against a LIVE database
it has an admin PUT's liveness (D-IMPL-74): running workers keep the config they snapshotted at start; a restarted one
reads the new value.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from km.common.config import flatten_toml, is_admin_editable, load_config, value_type_of

#: The audit action of one overlaid key. Distinct from the admin PUT's ``config.edit`` so a reader can tell an
#: operator's edit from the reset's mechanical re-sync.
AUDIT_ACTION = "config.reset_overlay"
#: The actor stamped on the audit row (the ``system:`` namespace that ``km users create`` refuses to mint).
DEFAULT_ACTOR = "system:reset-dev"
DEFAULT_NOTE = "OI-658: re-overlay km.toml onto the seeded admin-editable km.config rows after a reset (F-s130-12)"

OVERLAY = "overlay"
KEPT_ADMIN_EDIT = "kept-admin-edit"
REFUSE_NOT_EDITABLE = "refuse-not-admin-editable"
REFUSE_TYPE = "refuse-type-mismatch"
REFUSALS = frozenset({REFUSE_NOT_EDITABLE, REFUSE_TYPE})

_ROWS_SQL = text(
    "SELECT key, value, value_type, updated_by FROM km.config WHERE admin_editable ORDER BY key"
)
_UPDATE_SQL = text(
    "UPDATE km.config SET value = CAST(:v AS jsonb), updated_at = now()"
    " WHERE key = :k AND admin_editable AND updated_by IS NULL AND value = CAST(:old AS jsonb)"
)
_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb))"
)


class OverlayRefused(RuntimeError):
    """A compare-and-set or post-state check failed; the caller's transaction must roll back (nothing written)."""


@dataclass(frozen=True)
class OverlayItem:
    key: str
    toml_value: Any
    config_value: Any
    value_type: str
    action: str


def _type_ok(toml_value: Any, row_type: str) -> bool:
    got = value_type_of(toml_value)
    return got == row_type or (row_type == "float" and got == "int")


def plan_overlay(conn: Connection, toml: dict) -> list[OverlayItem]:
    """Every merged-view row whose value differs from km.toml, classified (see the module docstring). Reads only."""
    flat = flatten_toml(toml)
    out: list[OverlayItem] = []
    for r in conn.execute(_ROWS_SQL).all():
        if r.key not in flat or (
            flat[r.key] == r.value and value_type_of(flat[r.key]) == value_type_of(r.value)
        ):
            continue
        tv = flat[r.key]
        if not is_admin_editable(r.key):
            action = REFUSE_NOT_EDITABLE
        elif r.updated_by is not None:
            action = KEPT_ADMIN_EDIT
        elif not _type_ok(tv, r.value_type):
            action = REFUSE_TYPE
        else:
            action = OVERLAY
        out.append(OverlayItem(r.key, tv, r.value, r.value_type, action))
    return out


def apply_overlay(
    conn: Connection,
    plan: list[OverlayItem],
    *,
    actor: str = DEFAULT_ACTOR,
    note: str = DEFAULT_NOTE,
) -> int:
    """Write every ``overlay`` item + its audit row on the caller's transaction; refused / kept items are skipped (the
    caller reports them). Raises :class:`OverlayRefused` on a compare-and-set miss (the caller rolls back)."""
    n = 0
    for i in plan:
        if i.action != OVERLAY:
            continue
        res = conn.execute(
            _UPDATE_SQL,
            {"k": i.key, "v": json.dumps(i.toml_value), "old": json.dumps(i.config_value)},
        )
        if res.rowcount != 1:
            raise OverlayRefused(
                f"{i.key}: compare-and-set matched {res.rowcount} rows (row changed under the plan)"
            )
        conn.execute(
            _AUDIT_SQL,
            {
                "actor": actor,
                "action": AUDIT_ACTION,
                "ref": json.dumps(
                    {
                        "key": i.key,
                        "value": i.toml_value,
                        "previous": i.config_value,
                        "note": note,
                        "source": "km.toml",
                    }
                ),
            },
        )
        n += 1
    return n


def _format(item: OverlayItem) -> str:
    return f"{item.action} key={item.key} toml={item.toml_value!r} config={item.config_value!r} type={item.value_type}"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m km.common.config_overlay",
        description="OI-658: re-overlay km.toml onto seeded admin-editable km.config rows",
    )
    p.add_argument(
        "--expect-db", required=True, help="the database name current_database() must report"
    )
    p.add_argument(
        "--toml",
        type=Path,
        default=None,
        help="km.toml path (default: KM_TOML or the repo km.toml)",
    )
    p.add_argument("--apply", action="store_true", help="write (default: dry run)")
    p.add_argument("--actor", default=DEFAULT_ACTOR)
    p.add_argument("--note", default=DEFAULT_NOTE)
    a = p.parse_args(argv)

    from km.common.db import get_engine

    cfg = load_config(toml_path=a.toml)
    eng = get_engine()
    with eng.connect() as conn:
        trans = conn.begin()
        db = conn.execute(text("SELECT current_database()")).scalar_one()
        if db != a.expect_db:
            trans.rollback()
            print(
                f"[config-overlay] REFUSED: current_database()={db!r}, expected {a.expect_db!r}",
                file=sys.stderr,
            )
            return 9
        from km.pus.guard import is_personal_db, personal_refusal

        if is_personal_db(conn):
            # PUS T1.4: km_personal's km.config is global-empty by construction (§7.2); the
            # two-path config rule reads only km.config in km. Seeding it here would make a
            # mis-routed personal config read succeed silently instead of failing visibly.
            trans.rollback()
            print(personal_refusal("config-overlay", db), file=sys.stderr)
            return 9
        plan = plan_overlay(conn, cfg.toml)
        refused = [i for i in plan if i.action in REFUSALS]
        print(f"[config-overlay] database={db} divergent={len(plan)} apply={a.apply}")
        for item in plan:
            print(f"[config-overlay] {_format(item)}")
        if not a.apply:
            trans.rollback()
            print("[config-overlay] DRY RUN: nothing written (pass --apply)")
            return 3 if refused else 0
        try:
            n = apply_overlay(conn, plan, actor=a.actor, note=a.note)
            after = [i for i in plan_overlay(conn, cfg.toml) if i.action == OVERLAY]
            if after:
                raise OverlayRefused(
                    f"post-state: {len(after)} row(s) still divergent after the overlay"
                )
        except OverlayRefused as e:
            trans.rollback()
            print(f"[config-overlay] FAILED (rolled back, nothing written): {e}", file=sys.stderr)
            return 3
        trans.commit()
    print(
        f"[config-overlay] APPLIED overlaid={n} audit_rows={n} refused={len(refused)}"
        " remaining_divergent_overlayable=0"
    )
    if refused:
        for i in refused:
            print(f"[config-overlay] REFUSED (left as is) {_format(i)}", file=sys.stderr)
        print(
            "[config-overlay] REFUSED rows have no sanctioned writer (the admin PUT 404s on a not-admin-editable key);"
            " fix the row's admin_editable flag by migration or change km.toml, then re-run",
            file=sys.stderr,
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
