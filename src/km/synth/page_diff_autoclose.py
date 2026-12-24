"""2c — forward-only, flag-gated auto-close of magnitude-zero ``diff_gate`` page_diffs.

Session-39 Package 2 §4. **Scope is deliberately tiny.** The republished-clean leg is already
live and untouched (``commit_regen``'s publish branch closes every open page_diff on the page,
``regen_pages.commit`` closes on ``target_not_projectable`` — OI-112). 2c's entire content is
the NON-REPUBLISHING population: pages whose open item never gets superseded because the page
never publishes again.

Within that population it closes ``basis='diff_gate'`` items ONLY. Lint items are REAL failures
(no valid render exists); machine-closing one hides a defect and heals nothing, so they stay
human items and their volume is attacked by the 2b render floor and the generator-bump healing
path instead.

Three fences, all structural rather than procedural:

1. **Forward-only.** The population predicate requires a persisted ``claim_delta`` (§4.2), a key
   only items filed AFTER that change carry. The pre-existing backlog is therefore excluded by
   the predicate itself — the owner's no-backlog-policy directive cannot be violated by
   forgetting it. The backlog leg is report-only (``eval/tools/page_diff_backlog_report.py``).
2. **Pre-registered thresholds — THREE, conjunctive (OI-226).** ``claim_delta <=
   [synth].page_diff_autoclose_max_claim_delta`` (default 0) **AND** ``relation_delta <=
   [synth].page_diff_autoclose_max_relation_delta`` (default 0) **AND** ``cosine >=
   [synth].page_diff_autoclose_min_cosine`` (default 0.70).

   v1 used claim_delta alone and was RELATION-BLIND: ``contributing_claim_ids`` excludes relation
   edges (a ``RelationView`` carries no claim id), so a revision whose semantic change is an
   added, dropped or re-predicated EDGE has claim_delta 0 and read as "prose only". The
   session-39 pre-registered 50-item sample failed **14/50** against a ``>=48/50`` bound on
   exactly that class. ``ref.relation_delta`` (``km.synth.diff_gate.relation_delta``, persisted
   by ``_file_page_diff``) is the missing term, and the cosine — persisted but ungating in v1 —
   now gates too: below the floor the revision is a wholesale rewrite, not a reword.

   With all three satisfied the flagged revision differs from the published one by PROSE ONLY
   over an identical claim set and an identical edge set, which is what makes keep-prior
   definitionally evidence-safe. Every UNKNOWN (absent key, JSON null) fails the population
   predicate, so it can only ever keep an item human.
3. **Flag + darken gate.** ``[synth].page_diff_autoclose_enabled`` ships false, and the pass
   hard-refuses while the QA darken gate says dark. AM-3: the gate import is GUARDED —
   module-absent OR gate-row-absent both read as DARK (fail-safe), so this module never
   depends on Package 4 having landed.

Invariant 3 is preserved by construction: closes carry ``status='auto_resolved'`` (never
``'decided'``) + ``decided_by='system:page_diff_autoclose'`` + an audited
``page_diff.autoclose_run`` row whose bounded item_id list is the revert key. The flagged
revision stays UNPUBLISHED (FR-K7: flagged, never auto-published) — this closes the review
item, it does not accept the revision.

No churn by construction: the widened page_diff probes (2d site 5) make a closed item keep
covering its ``(page_id, claim_set_hash)``, so nothing re-renders or re-files until the hash or
the generator changes.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import text

from km.common.config import cfg_value

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.engine import Connection

    from km.common.config import Config

log = logging.getLogger(__name__)

#: The machine actor. Fenced from human decisions and from every other system closer
#: (`system:regen`, `system:review-hygiene`) so each population stays separately countable.
ACTOR = "system:page_diff_autoclose"

#: The QA darken-gate scope Package 4 keys its gate row on (§4.6 interface).
QA_GATE_SCOPE = "page_diff_autoclose"

#: Bound on the audit row's item_id list — the same shape `auto_resolve_page_diffs` uses.
_AUDIT_ID_CAP = 200

#: OI-226 pre-registered bars, defaults for `[synth].page_diff_autoclose_*`.
#:
#: `max_relation_delta = 0` is not a tunable in spirit: `relation_delta` is a CHANGED-INDICATOR
#: (0 or 1, see `km.synth.diff_gate.relation_delta`), so anything above 0 admits every
#: relation-changed item and restores the exact defect this fixes.
#:
#: `min_cosine = 0.70` is the new gating bar (§4.3 v1 reported cosine without gating on it). The
#: diff gate fires below `[synth].diff_cosine_min` = 0.85; between 0.70 and 0.85 the revision is
#: a moderate prose swing over a provably identical claim set AND edge set, which is what makes
#: keep-prior evidence-safe. Below 0.70 it is a wholesale rewrite — same evidence or not, the
#: generator may have dropped material, and that stays a human read.
DEFAULT_MAX_RELATION_DELTA = 0
DEFAULT_MIN_COSINE = 0.70


class AutocloseGateDark(RuntimeError):
    """The QA darken gate is dark (or unavailable): the pass refuses to close anything."""


@dataclass
class AutocloseResult:
    """What one pass did (or would do, in dry-run)."""

    examined: int = 0
    closed: int = 0
    dry_run: bool = False
    max_claim_delta: int = 0
    max_relation_delta: int = DEFAULT_MAX_RELATION_DELTA
    min_cosine: float = DEFAULT_MIN_COSINE
    item_ids: list[str] = field(default_factory=list)
    audit_id: int | None = None


#: The forward-only population. `jsonb_typeof(... ) = 'number'` is doing the load-bearing work:
#: it admits ONLY items whose ref carries a real persisted metric, i.e. items filed after
#: §4.2 (claim_delta/cosine) and OI-226 (relation_delta) deployed. (It is also written this way
#: rather than with the `?` existence operator, which collides with the DBAPI's parameter
#: marker.) Every UNKNOWN — an absent key, a JSON null, an older worker's ref — fails the
#: `jsonb_typeof` test and keeps the item human. That is the whole safety argument: the three
#: conditions are conjunctive and none of them can be satisfied by a missing value.
_POPULATION_SQL = text(
    """
    SELECT item_id, ref
      FROM km.review_items
     WHERE kind = 'page_diff'
       AND status = 'open'
       AND ref->>'basis' = 'diff_gate'
       AND jsonb_typeof(ref->'claim_delta') = 'number'
       AND (ref->>'claim_delta')::int <= :max_delta
       AND jsonb_typeof(ref->'relation_delta') = 'number'
       AND (ref->>'relation_delta')::int <= :max_relation_delta
       AND jsonb_typeof(ref->'cosine') = 'number'
       AND (ref->>'cosine')::float8 >= :min_cosine
     ORDER BY created_at, item_id
    """
)

_CLOSE_SQL = text(
    """
    UPDATE km.review_items
       SET status = 'auto_resolved', decided_by = :by, decided_at = now(),
           decision = CAST(:d AS jsonb)
     WHERE item_id = :i AND status = 'open'
    """
)

#: The revert: reopen exactly the items one audited run closed, and only if they still carry
#: THIS actor's close (a human decision made afterwards is never clobbered).
_REVERT_SQL = text(
    """
    UPDATE km.review_items
       SET status = 'open', decided_by = NULL, decided_at = NULL, decision = NULL
     WHERE item_id = ANY(CAST(:ids AS uuid[]))
       AND status = 'auto_resolved' AND decided_by = :by
     RETURNING item_id
    """
)


def gate_is_dark(conn: Connection) -> bool:
    """Is the QA darken gate dark for this pass? **Fail-safe: unknown reads as DARK** (AM-3).

    Package 4 owns ``km.review.qa_gate`` (the sampler + the persisted gate row). Until it
    lands, the import fails and this returns True — consistent with
    ``page_diff_autoclose_enabled`` shipping false. A gate row that is absent, or an
    ``is_dark`` that raises, is treated identically: dark. Only an explicit ``False`` is
    read as "lit". This is the module's SINGLE call site into P4; if the entry point is
    renamed, adapt here.
    """
    try:
        from km.review import qa_gate  # type: ignore[import-not-found]
    except Exception:  # pragma: no cover - exercised via monkeypatched sys.modules
        log.info("page_diff_autoclose: km.review.qa_gate unavailable -> treating gate as DARK")
        return True
    try:
        return qa_gate.is_dark(conn, QA_GATE_SCOPE) is not False
    except Exception:
        log.warning(
            "page_diff_autoclose: qa_gate.is_dark(%s) failed -> treating gate as DARK",
            QA_GATE_SCOPE,
            exc_info=True,
        )
        return True


def autoclose_page_diffs(
    conn: Connection, cfg: Config | dict, *, dry_run: bool = False
) -> AutocloseResult:
    """Run one auto-close pass. Returns what it did (or, in dry-run, what it WOULD do).

    Raises :class:`AutocloseGateDark` when the flag is on but the QA gate is dark — loudly, so
    a scheduled invocation fails visibly rather than silently closing nothing. A dry run is
    ALWAYS permitted (it writes nothing) so the would-close set can be inspected before a flip.
    """
    toml = cfg if isinstance(cfg, dict) else cfg.toml
    enabled = bool(cfg_value(toml, "synth.page_diff_autoclose_enabled", False))
    max_delta = int(cfg_value(toml, "synth.page_diff_autoclose_max_claim_delta", 0))
    max_relation_delta = int(
        cfg_value(toml, "synth.page_diff_autoclose_max_relation_delta", DEFAULT_MAX_RELATION_DELTA)
    )
    min_cosine = float(cfg_value(toml, "synth.page_diff_autoclose_min_cosine", DEFAULT_MIN_COSINE))

    if not enabled and not dry_run:
        log.info("page_diff_autoclose: [synth].page_diff_autoclose_enabled is false — no-op")
        return AutocloseResult(dry_run=False, max_claim_delta=max_delta)

    if not dry_run and gate_is_dark(conn):
        raise AutocloseGateDark(
            "the page_diff_autoclose QA gate is dark (or km.review.qa_gate is unavailable); "
            "refusing to close. Dry-run with --dry-run to inspect the would-close set."
        )

    rows = (
        conn.execute(
            _POPULATION_SQL,
            {
                "max_delta": max_delta,
                "max_relation_delta": max_relation_delta,
                "min_cosine": min_cosine,
            },
        )
        .mappings()
        .all()
    )
    result = AutocloseResult(
        examined=len(rows),
        dry_run=dry_run,
        max_claim_delta=max_delta,
        max_relation_delta=max_relation_delta,
        min_cosine=min_cosine,
        item_ids=[str(r["item_id"]) for r in rows],
    )
    if dry_run:
        return result

    for row in rows:
        ref = row["ref"] or {}
        decision = {
            "action": "auto_resolved",
            "reason": "below_magnitude",
            "claim_delta": ref.get("claim_delta"),
            "relation_delta": ref.get("relation_delta"),
            "cosine": ref.get("cosine"),
            "max_claim_delta": max_delta,
            "max_relation_delta": max_relation_delta,
            "min_cosine": min_cosine,
        }
        result.closed += conn.execute(
            _CLOSE_SQL, {"by": ACTOR, "d": json.dumps(decision), "i": row["item_id"]}
        ).rowcount

    # ALWAYS audited, even at closed == 0 — this row is the deploy marker for the lever.
    result.audit_id = conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"
            " RETURNING id"
        ),
        {
            "a": ACTOR,
            "ac": "page_diff.autoclose_run",
            "r": json.dumps(
                {
                    "examined": result.examined,
                    "closed": result.closed,
                    "max_claim_delta": max_delta,
                    "max_relation_delta": max_relation_delta,
                    "min_cosine": min_cosine,
                    "basis": "diff_gate",
                    "item_ids": result.item_ids[:_AUDIT_ID_CAP],
                    "item_ids_truncated": len(result.item_ids) > _AUDIT_ID_CAP,
                }
            ),
        },
    ).scalar_one()
    return result


def revert_autoclose_run(conn: Connection, audit_id: int) -> int:
    """Reopen the items one ``page_diff.autoclose_run`` closed. Returns the count reopened.

    Refuses any other audit action. Only rows still carrying THIS actor's close are reopened,
    so a human decision taken after the close is never clobbered. A run whose item_id list was
    truncated reverts only what the audit row records — the truncation flag says so, and the
    honest remedy is a narrower run, not a wider revert.
    """
    row = (
        conn.execute(
            text("SELECT actor, action, ref FROM km.audit_log WHERE id = :i"), {"i": audit_id}
        )
        .mappings()
        .first()
    )
    if row is None or row["action"] != "page_diff.autoclose_run":
        raise ValueError(f"audit id {audit_id} is not a page_diff.autoclose_run row")
    ids = list((row["ref"] or {}).get("item_ids") or [])
    if not ids:
        return 0
    reopened = conn.execute(_REVERT_SQL, {"ids": ids, "by": ACTOR}).fetchall()
    conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"),
        {
            "a": ACTOR,
            "ac": "page_diff.autoclose_revert",
            "r": json.dumps(
                {
                    "reverted_audit_id": audit_id,
                    "reopened": len(reopened),
                    "requested": len(ids),
                }
            ),
        },
    )
    return len(reopened)


# --------------------------------------------------------------------------- CLI (AM-2)
# The command FUNCTION lives here, in this module's own file; `src/km/cli/main.py` is
# orchestrator-only, and the orchestrator wires the registration:
#
#     from km.synth.page_diff_autoclose import page_diff_autoclose_cmd
#     cli.add_command(page_diff_autoclose_cmd)
#
# No systemd timer in v1: dev runs it manually the moment its input data is ready (the
# run-when-ready cadence rule). A timer is a one-line follow-up once the QA gate exists.


def _build_command():
    import click

    @click.command("page-diff-autoclose")
    @click.option(
        "--dry-run",
        is_flag=True,
        help="print the would-close set and write nothing (always permitted, gate or no gate).",
    )
    @click.option(
        "--revert",
        "revert_flag",
        is_flag=True,
        help="reopen the items closed by one run; requires --audit-id.",
    )
    @click.option("--audit-id", type=int, default=None, help="the page_diff.autoclose_run id.")
    def page_diff_autoclose_cmd(dry_run: bool, revert_flag: bool, audit_id: int | None) -> None:
        """2c: machine-close magnitude-zero diff_gate page_diffs (forward-only, flag-gated).

        Closes ONLY items filed after the metrics-persistence change (they are the only ones
        carrying `claim_delta`), so the pre-existing backlog is structurally excluded. Refuses
        loudly while the QA darken gate is dark or unavailable.
        """
        from km.common.config import load_config
        from km.common.db import get_engine

        cfg = load_config()
        engine = get_engine()

        if revert_flag:
            if audit_id is None:
                raise click.UsageError("--revert requires --audit-id")
            with engine.begin() as conn:
                reopened = revert_autoclose_run(conn, audit_id)
            click.echo(f"page-diff-autoclose: reopened {reopened} item(s) from audit {audit_id}")
            return

        try:
            if dry_run:
                with engine.connect() as conn:
                    res = autoclose_page_diffs(conn, cfg, dry_run=True)
            else:
                with engine.begin() as conn:
                    res = autoclose_page_diffs(conn, cfg, dry_run=False)
        except AutocloseGateDark as exc:
            raise click.ClickException(str(exc)) from exc

        verb = "would close" if res.dry_run else "closed"
        click.echo(
            f"page-diff-autoclose: examined {res.examined}, {verb} {res.closed if not res.dry_run else res.examined}"
            f" (claim_delta <= {res.max_claim_delta}, relation_delta <= {res.max_relation_delta},"
            f" cosine >= {res.min_cosine}"
            + (f", audit id {res.audit_id}" if res.audit_id is not None else "")
            + ")"
        )
        for item_id in res.item_ids[:20]:
            click.echo(f"  {item_id}")
        if len(res.item_ids) > 20:
            click.echo(f"  … and {len(res.item_ids) - 20} more")

    return page_diff_autoclose_cmd


#: The click command the orchestrator registers on `cli` (see AM-2 note above).
page_diff_autoclose_cmd = _build_command()
