"""``km tension-adjudicate`` — the machine TENSION adjudicator's operator surface (OI-380, DARK).

Three independent refusals stand between this CLI and a single machine dismissal on a store:

1. the certificate (``km.claims.tension_adjudication.certified``) — EMPTY at landing, so ``apply``
   refuses every certified run with the reason named;
2. the ``tension_plane`` gate (``km.adjudication_gates``; no row = DARK);
3. the serve door — the engine-reported root must be readable, and must match both the shared door
   root and the certificate's own recorded root.

A named REHEARSAL (``apply --rehearsal``) lifts (1) and permits a known-different serve at (3) ONLY on
a database that is not ``km`` (owner ruling R-109-32: no machine dismissal on the E-final store in
Wave 8); its rows carry ``certified: false``. ``score`` and ``canary`` write nothing to a store except
a DARK gate row when a canary halts. Text-bearing outputs (packs, decisions) land under
``<out>/local-only/`` (gitignored under ``eval/reports/**/local-only/``) with their sha256 printed.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import click
from sqlalchemy import text

from km.common.jsonl import jsonl_lines

PURPOSE = "tension_adjudicate"


def _engine():
    from km.common.db import make_engine

    return make_engine()


def _toml() -> dict:
    from km.common.config import load_config

    return dict(load_config().toml)


def _echo(obj) -> None:
    click.echo(json.dumps(obj, indent=2, default=str, ensure_ascii=False))


def _sha_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _database(conn) -> str:
    return str(conn.execute(text("SELECT current_database()")).scalar_one())


@click.group("tension-adjudicate")
def tension_adjudicate() -> None:
    """The machine tension adjudicator (OI-380). DARK: refuses every certified apply today."""


@tension_adjudicate.command("gate")
@click.option("--lit", "lit", is_flag=True)
@click.option("--dark", "dark", is_flag=True)
@click.option("--reason", default="")
@click.option(
    "--actor", default="", help="REQUIRED with --lit/--dark: the person acting (an owner act)"
)
def gate_cmd(lit: bool, dark: bool, reason: str, actor: str) -> None:
    """Read or write the ``tension_plane`` gate. No row = DARK."""
    from km.claims.adjudication import qa as _qa
    from km.claims.tension_adjudication.writeback import GATE_SCOPE, darken
    from km.review import qa_gate

    if lit and dark:
        raise click.UsageError("--lit and --dark are mutually exclusive")
    eng = _engine()
    if not (lit or dark):
        with eng.connect() as conn:
            g = qa_gate.effective(conn, GATE_SCOPE)
            _echo(
                {"scope": GATE_SCOPE, "status": g.status, "reason": g.reason, "at": g.written_at}
                if g
                else {"scope": GATE_SCOPE, "status": "dark", "note": "no gate row — reads DARK"}
            )
        return
    if not reason.strip():
        raise click.UsageError("--reason is required")
    if not actor.strip():
        raise click.UsageError(
            "--actor is required: lighting or darkening the gate is an attributed act"
        )
    with eng.begin() as conn:
        gid = (
            _qa.light_gate(conn, scope=GATE_SCOPE, reason=reason, actor=actor)
            if lit
            else darken(conn, reason=reason, actor=actor)
        )
    _echo({"gate_id": gid, "scope": GATE_SCOPE, "status": "lit" if lit else "dark"})


def _load_packs(ids: list[str]):
    from km.claims.tension_adjudication import packs as P

    out, bad = [], []
    with _engine().connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        for tid in ids:
            try:
                out.append(P.build_pack(conn, tid))
            except P.PackError as exc:
                bad.append({"tension_id": tid, "error": str(exc)})
        conn.execute(text("ROLLBACK"))
    return out, bad


def _open_ids(limit: int | None) -> list[str]:
    sql = (
        "SELECT tension_id::text FROM km.tensions WHERE status = 'open' AND NOT dismissed_spurious"
        # K3 lane L5: what the conflict plane settled, or retracted, is not this plane's to judge again
        " AND machine_state IS NULL AND retracted_at IS NULL"
        " ORDER BY tension_id" + (f" LIMIT {int(limit)}" if limit else "")
    )
    with _engine().connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        ids = [r[0] for r in conn.execute(text(sql))]
        conn.execute(text("ROLLBACK"))
    return ids


def _effective_toml(toml: dict) -> dict:
    """km.toml overlaid with the admin-editable ``km.config`` rows — the view the contradict stage runs
    on (r2 M-2: ``[contradiction].*`` is admin-editable, so the ENGINE identity must hash the effective
    view, not the file on disk). Read-only, bounded."""
    from km.common.config import effective_config

    with _engine().connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        eff = effective_config(conn, toml)
        conn.execute(text("ROLLBACK"))
    return eff


def _stamp(cfg, roots: dict, campaign_id: str, toml: dict) -> dict:
    from km.claims.tension_adjudication.config import producer_sha

    return {
        "campaign_id": campaign_id,
        # r2 MAJOR-1: a lifted door (a root other than the door root) MOVES the stamped identity.
        "config_sha": cfg.stamped_sha(roots),
        "producer_sha": producer_sha(_effective_toml(toml)),
        "phase": cfg.phase,
        "endpoint": cfg.endpoints[0],
        "serve_roots": roots,
    }


def _width(cfg, toml: dict, requested: int | None) -> tuple[int, str]:
    """``(k, dispatcher mode)`` via ``resolve_fanout_width`` (lane T380 row 2f; OI-390): k = the MIN
    dispatcher cap over the aliases touched (one here), ``requested`` may lower it and is REFUSED above
    it. In the retrieval phase the mode is ``observe`` — /acquire caps nothing, so k IS the bound."""
    from km.evalx import adapters_live_retrieval as ALR

    try:
        k, _caps, mode = ALR.resolve_fanout_width(list(cfg.endpoints), toml, requested)
    except (ALR.FanoutWidthError, ALR.FanoutNoCapError) as exc:  # Fable r2 NIT-2
        raise click.ClickException(str(exc)) from exc
    return k, mode


def _darkened_since_start(every_s: float = 30.0):
    """r2 M-5: a ``should_halt`` that DRAINS the scorer when the ``tension_plane`` gate is written DARK
    after the run started (a canary halt mid-W3). Scoring is permitted on a dark gate (it writes no
    store), so the test is "a NEW dark row since start", read at most every ``every_s`` seconds."""
    import time

    from km.claims.tension_adjudication.writeback import GATE_SCOPE
    from km.review import qa_gate

    def newest():
        with _engine().connect() as conn:
            g = qa_gate.effective(conn, GATE_SCOPE)
        return (g.gate_id, g.dark) if g else (0, True)

    start_id = newest()[0]
    state = {"t": time.monotonic(), "halt": False}

    def should_halt() -> bool:
        if state["halt"]:
            return True
        if time.monotonic() - state["t"] >= every_s:
            state["t"] = time.monotonic()
            gid, dark = newest()
            state["halt"] = gid > start_id and dark
        return state["halt"]

    return should_halt


@tension_adjudicate.command("score")
@click.option("--campaign-id", required=True)
@click.option("--out", "out", type=click.Path(path_type=Path), required=True)
@click.option("--tension-ids", type=click.Path(exists=True, path_type=Path), default=None)
@click.option("--all-open", is_flag=True, help="every open, undismissed tension (the W3 leg)")
@click.option("--limit", type=int, default=None)
@click.option("--width", type=int, default=None, help="≤ the dispatcher cap (default: the cap)")
@click.option(
    "--allow-uncertified-endpoint", is_flag=True, help="REHEARSAL only: known-different root"
)
@click.option(
    "--pack-variant",
    type=click.Choice(["v1", "stripped"]),
    default="v1",
    show_default=True,
    help="stripped = the quotes-stripped KNOWN-WORSE arm (a moved scoring sha; never certifiable)",
)
def score_cmd(  # noqa: PLR0913 - one operator surface
    campaign_id: str,
    out: Path,
    tension_ids: Path | None,
    all_open: bool,
    limit: int | None,
    width: int | None,
    allow_uncertified_endpoint: bool,
    pack_variant: str,
) -> None:
    """Score tensions into ``<out>/local-only/decisions.jsonl``. Writes NOTHING to any store."""
    from km.claims.tension_adjudication import campaign as C
    from km.claims.tension_adjudication import packs as P
    from km.claims.tension_adjudication.config import TensionConfig
    from km.common.llm import LLMClient

    if bool(tension_ids) == all_open:
        raise click.UsageError("exactly one of --tension-ids / --all-open")
    from km.claims.tension_adjudication import certified as Z
    from km.claims.tension_adjudication.config import variant_of

    toml = _toml()
    cfg = TensionConfig.load(toml, pack_variant=variant_of(pack_variant))
    if allow_uncertified_endpoint:
        with _engine().connect() as conn:
            db = _database(conn)
        try:  # r2 MAJOR-1: the lifted door is REHEARSAL-only — never on `km`
            Z.assert_rehearsal_database(db, what="score --allow-uncertified-endpoint")
        except Z.NotCertified as exc:
            raise click.ClickException(str(exc)) from exc
    try:
        roots = C.screen_serve(cfg, permitted=allow_uncertified_endpoint)
    except C.ServeRefused as exc:
        raise click.ClickException(str(exc)) from exc
    ids = (
        [line.strip() for line in tension_ids.read_text().splitlines() if line.strip()][:limit]
        if tension_ids
        else _open_ids(limit)
    )
    packs, bad = _load_packs(ids)
    lo = out / "local-only"
    lo.mkdir(parents=True, exist_ok=True)
    pack_path = lo / "packs.jsonl"
    pack_path.write_text(
        "".join(json.dumps(P.snapshot(p), ensure_ascii=False) + "\n" for p in packs),
        encoding="utf-8",
    )
    k, mode = _width(cfg, toml, width)
    click.echo(
        f"scoring {len(packs)} tensions ({len(bad)} unscorable) at width k={k} on "
        f"{cfg.endpoints[0]} (dispatcher mode {mode}; pack variant {cfg.pack_variant})"
    )
    stats = C.score(
        LLMClient(purpose=PURPOSE),
        packs,
        cfg=cfg,
        log_path=lo / "decisions.jsonl",
        width=k,
        stamp=_stamp(cfg, roots, campaign_id, toml),
        log=click.echo,
        should_halt=_darkened_since_start(),
    )
    recs = C.decision_records(lo / "decisions.jsonl")
    _echo(
        {
            "stats": stats,
            "unscorable": bad,
            "actions": dict(Counter(r["action"] for r in recs)),
            "packs_sha256": _sha_file(pack_path),
            "decisions_sha256": _sha_file(lo / "decisions.jsonl"),
        }
    )


@tension_adjudicate.command("canary")
@click.option("--campaign-id", required=True)
@click.option(
    "--packs",
    "packs_path",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="JSONL pack snapshots, each with a `label` of genuine|spurious",
)
@click.option("--out", "out", type=click.Path(path_type=Path), required=True)
@click.option("--actor", default="system:tension-canary", show_default=True)
def canary_cmd(campaign_id: str, packs_path: Path, out: Path, actor: str) -> None:
    """Score the canary pack; a HALT (any known-genuine canary dismissed) darkens the gate."""
    from km.claims.tension_adjudication import campaign as C
    from km.claims.tension_adjudication import packs as P
    from km.claims.tension_adjudication.config import TensionConfig
    from km.claims.tension_adjudication.writeback import darken
    from km.common.llm import LLMClient

    rows = [json.loads(x) for x in jsonl_lines(packs_path.read_text(encoding="utf-8")) if x]
    labels = {r["tension_id"]: r["label"] for r in rows}
    packs = [P.from_snapshot(r) for r in rows]
    toml = _toml()
    cfg = TensionConfig.load(toml)
    try:
        roots = C.screen_serve(cfg)
    except C.ServeRefused as exc:
        raise click.ClickException(str(exc)) from exc
    log_path = out / "local-only" / "canary-decisions.jsonl"
    C.score(
        LLMClient(purpose=PURPOSE),
        packs,
        cfg=cfg,
        log_path=log_path,
        width=_width(cfg, toml, None)[0],
        stamp=_stamp(cfg, roots, campaign_id, toml),
        log=click.echo,
    )
    res = C.evaluate_canaries(C.decision_records(log_path), labels)
    if res["halt"]:
        with _engine().begin() as conn:
            res["gate_id"] = darken(
                conn,
                reason=f"tension canary halt in {campaign_id}: {len(res['false_dismissals'])} "
                "known-genuine canary dismissed or canaries unscored",
                actor=actor,
                evidence={"campaign_id": campaign_id, **res},
            )
    _echo(res)
    if res["halt"]:
        raise SystemExit(3)


@tension_adjudicate.command("apply")
@click.option("--campaign-id", required=True)
@click.option("--decisions", type=click.Path(exists=True, path_type=Path), required=True)
@click.option("--rehearsal", is_flag=True, help="uncertified, NEVER on `km` (R-109-32)")
@click.option("--apply", "do_apply", is_flag=True, help="write; default is a dry run")
def apply_cmd(campaign_id: str, decisions: Path, rehearsal: bool, do_apply: bool) -> None:
    """Apply a decision log's DISMISS records. Refuses without a certificate (today: always)."""
    from km.claims.tension_adjudication import campaign as C
    from km.claims.tension_adjudication import certified as Z
    from km.claims.tension_adjudication import writeback as W
    from km.claims.tension_adjudication.config import TensionConfig, producer_sha

    toml = _toml()
    cfg = TensionConfig.load(toml)
    psha = producer_sha(_effective_toml(toml))
    eng = _engine()
    with eng.connect() as conn:
        db = _database(conn)
    # The certificate first: with none pinned this refuses before any serve read or DB write.
    if not rehearsal:
        try:
            Z.assert_apply_permitted(
                config_sha=cfg.scoring_sha(), live_root="", producer_sha=psha, database=db
            )
        except Z.NotCertified as exc:
            if Z.TENSION_CERTIFIED_CONFIG_SHA is None:
                raise click.ClickException(str(exc)) from exc
    try:
        roots = C.screen_serve(cfg, permitted=rehearsal)
    except C.ServeRefused as exc:
        raise click.ClickException(str(exc)) from exc
    live_root = roots[cfg.endpoints[0]]
    try:
        marker = Z.assert_apply_permitted(
            config_sha=cfg.scoring_sha(),
            live_root=live_root,
            producer_sha=psha,
            database=db,
            rehearsal=rehearsal,
        )
    except Z.NotCertified as exc:
        raise click.ClickException(str(exc)) from exc
    # r2 MAJOR-1: what a record must carry to apply. Certified: scored on the certificate's OWN root under
    # the ordinary identity. Rehearsal: the identity THIS live serve reading stamps (moved when foreign).
    expected_sha = cfg.scoring_sha() if marker == "certified" else cfg.stamped_sha(roots)
    required_root = Z.TENSION_CERTIFIED_ROOT if marker == "certified" else None
    recs = C.decision_records(decisions)
    stats = W.ApplyStats()
    for rec in recs:
        if required_root is not None and Z.record_serve_root(rec) != required_root:
            stats.add(W.SKIP_UNCERTIFIED_SERVE)
            continue
        if rec.get("config_sha") != expected_sha:
            stats.add("skipped_config_sha_mismatch")
            continue
        in_scope = rehearsal or Z.cell_in_scope(rec.get("ttype", ""), rec.get("pair_script", ""))
        with eng.connect() as conn:
            trans = conn.begin()
            try:
                W.require_lit(conn)
                outcome = W.apply_record(
                    conn,
                    rec,
                    campaign_id=campaign_id,
                    marker=marker,
                    config_sha=expected_sha,
                    producer_sha=psha,
                    live_root=live_root,
                    in_scope=in_scope,
                    require_scored_root=required_root,
                )
            except BaseException:
                trans.rollback()
                raise
            if do_apply:
                trans.commit()
            else:
                trans.rollback()
        stats.add(outcome)
    _echo({"database": db, "marker": marker, "applied": do_apply, "outcomes": stats.counts})


@tension_adjudicate.command("revert")
@click.option("--campaign-id", required=True)
@click.option("--apply", "do_apply", is_flag=True)
def revert_cmd(campaign_id: str, do_apply: bool) -> None:
    """Un-dismiss a campaign's machine dismissals (skips anything touched later). Dry run default."""
    from km.claims.tension_adjudication import writeback as W

    with _engine().begin() as conn:
        res = W.revert_campaign(conn, campaign_id, apply=do_apply)
    out = dict(res.__dict__)
    if not do_apply:  # N-3: a dry run reverted nothing — name what it WOULD revert
        out["would_revert"] = out.pop("reverted")
    _echo({"applied": do_apply, **out})


@tension_adjudicate.command("reinstate")
@click.option("--tension-id", required=True)
@click.option("--actor", required=True, help="the HUMAN reviewer (a system: actor is refused)")
@click.option("--reason", required=True)
def reinstate_cmd(tension_id: str, actor: str, reason: str) -> None:
    """HUMAN reinstate of one dismissed tension (audited; ends every later machine touch)."""
    from km.claims.tension_adjudication import writeback as W

    try:
        with _engine().begin() as conn:
            aid = W.reinstate(conn, tension_id, actor=actor, reason=reason)
    except W.ReinstateRefused as exc:
        raise click.ClickException(str(exc)) from exc
    _echo({"tension_id": tension_id, "audit_id": aid})


@tension_adjudicate.command("verify-clean")
@click.option("--campaign-id", required=True)
def verify_clean_cmd(campaign_id: str) -> None:
    """Exit 1 while any tension is still dismissed by this campaign."""
    from km.claims.tension_adjudication import writeback as W

    with _engine().connect() as conn:
        left = W.verify_clean(conn, campaign_id)
    _echo({"campaign_id": campaign_id, "still_dismissed": left, "n": len(left)})
    if left:
        raise SystemExit(1)


def _require_alert_index() -> None:
    """Fable code r2 MINOR-1: before migration 0058 lands on a store, every alert read is a seq scan of the whole audit
    log — the drift acts REFUSE and name the migration (the operator act is to apply it, never to scan)."""
    from km.claims.tension_adjudication import status as S

    with _engine().connect() as conn:
        conn.execute(text("BEGIN READ ONLY"))
        ok = S.alert_index_present(conn)
        conn.execute(text("ROLLBACK"))
    if not ok:
        raise click.ClickException(
            f"the pole-drift alert stream's index {S.ALERT_INDEX} is absent on this database — apply migration 0058 "
            "(deploy/apply-migrations.sh) before running drift / drift --record / drift-ack"
        )


@tension_adjudicate.command("drift")
@click.option(
    "--record",
    "do_record",
    is_flag=True,
    help="PERSIST every not-yet-recorded drift as one idempotent tension_plane.pole_drift_alert audit row",
)
@click.option("--actor", default="", help="REQUIRED with --record: who ran the detector")
def drift_cmd(do_record: bool, actor: str) -> None:
    """THE POLE-DRIFT DETECTOR (OI-380 T4.2): list machine-held dismissals whose live poles moved since
    the machine judged them. Without --record: read-only (BEGIN READ ONLY). With --record: one transaction that
    writes one alert row per drift not yet recorded (idempotent) and nothing else. NOTIFIES only — exit 1 while any
    drift is listed. Remedies (each audited, each clears the live row): keep it (a human dismiss-spurious),
    ``reinstate``, or ``revert`` the campaign; an alert is disposed of by ``drift-ack``."""
    from km.claims.tension_adjudication import status as S

    if do_record and not actor.strip():
        raise click.UsageError("--record needs --actor")
    new_ids: list[int] = []
    _require_alert_index()
    if do_record:
        try:
            with _engine().begin() as conn:
                conn.execute(text("SET LOCAL statement_timeout = '30s'"))
                db = _database(conn)
                new_ids = S.record_drift(conn, actor=actor)
                held = S.machine_held(conn)
                alerts = S.drift_alerts(conn)
                acked = S.acknowledged_alert_ids(conn)
        except (S.DriftActRefused, S.HeldCapExceeded) as exc:
            raise click.ClickException(str(exc)) from exc
    else:
        with _engine().connect() as conn:
            conn.execute(text("BEGIN READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            db = _database(conn)
            try:
                held = S.machine_held(conn)
            except S.HeldCapExceeded as exc:
                raise click.ClickException(str(exc)) from exc
            alerts = S.drift_alerts(conn)
            acked = S.acknowledged_alert_ids(conn)
            conn.execute(text("ROLLBACK"))
    drifted = [h for h in held if h.drifted]
    _echo(
        {
            "database": db,
            "machine_held": len(held),
            "drifted": len(drifted),
            "recorded_now_ids": new_ids,
            "alerts_n": len(alerts),
            "alerts_unacknowledged_ids": [i for i, _ in alerts if i not in acked],
            "rows": [
                {
                    "tension_id": h.tension_id,
                    "campaign_id": h.campaign_id,
                    "dismiss_audit_id": h.audit_id,
                    "certified": h.certified,
                    "pole_hash_at_dismiss": h.pole_hash_at_dismiss,
                    "live_pole_hash": h.live_pole_hash,
                }
                for h in drifted
            ],
        }
    )
    if drifted:
        raise SystemExit(1)


@tension_adjudicate.command("drift-ack")
@click.option("--alert-id", type=int, required=True)
@click.option("--actor", required=True, help="the HUMAN administrator (a system: actor is refused)")
@click.option("--reason", required=True)
@click.option(
    "--apply", "do_apply", is_flag=True, help="write the acknowledgement (dry run by default)"
)
def drift_ack_cmd(alert_id: int, actor: str, reason: str, do_apply: bool) -> None:
    """Dispose of ONE pole-drift alert (audited HUMAN act; dry run by default). The alert row stays."""
    from km.claims.tension_adjudication import status as S

    _require_alert_index()
    try:
        with _engine().begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            out = S.acknowledge_drift_alert(
                conn, alert_id=alert_id, actor=actor, reason=reason, apply=do_apply
            )
    except S.DriftActRefused as exc:
        raise click.ClickException(str(exc)) from exc
    _echo(out)


@tension_adjudicate.command("report")
@click.option("--decisions", type=click.Path(exists=True, path_type=Path), required=True)
def report_cmd(decisions: Path) -> None:
    """Action counts by ttype × pair script (+ replicate flips). Pure file read."""
    from km.claims.tension_adjudication import campaign as C
    from km.claims.tension_adjudication import verdicts as V

    recs = C.decision_records(decisions)
    cells: Counter = Counter((r["ttype"], r["pair_script"], r["action"]) for r in recs)
    flips = sum(1 for r in recs if len({V.action_of(v) for v in r.get("verdicts") or []}) > 1)
    _echo(
        {
            "n": len(recs),
            "flips": flips,
            "cells": [
                {"ttype": t, "script": s, "action": a, "n": n}
                for (t, s, a), n in sorted(cells.items())
            ],
        }
    )
