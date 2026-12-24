"""``km adjudicate`` — the machine-adjudication plane's operator surface (Package 4).

The owner has no frontend serving path (OI-221) and consumes commands as script files, so
the CLI is the v1 surface for every one of these: running a campaign, lighting or
darkening the gate, drawing and recording the weekly QA sample, reverting a campaign and
proving it reverted.

Everything here is DARK by default. Two independent switches must both be thrown before a
single machine close happens: ``km.toml [adjudication].enabled`` and a LIT
``km.adjudication_gates`` row for the scope. That is deliberate — a config flag alone has
no evidence attached to it, and a gate row alone can be lit before the code is ready.
"""

from __future__ import annotations

import json
from pathlib import Path

import click

from km.claims.adjudication import actors as _actors
from km.claims.adjudication import campaign as _campaign
from km.claims.adjudication import canary as _canary
from km.claims.adjudication import certified as _certified
from km.claims.adjudication import qa as _qa
from km.claims.adjudication import revert as _revert
from km.claims.adjudication import verdict as V_
from km.claims.adjudication.writeback import GATE_SCOPE

#: Ruling 7, spelled once and shared by both `--apply` paths (named and standing): an
#: unacknowledged rule-1a breach refuses `gate --lit`, and it refuses an apply for the same
#: reason. The acknowledgement is part of the RELIGHT, not of an ordinary run.
_BREACH_REFUSAL = (
    "1a BREACH stands — darken, acknowledge on relight (D-IMPL-200 ruling 7); no applies"
)


def _engine():
    from km.common.db import make_engine

    return make_engine()


def _draw_1c_sitting(**kwargs):
    """Draw one 1c sitting in ONE transaction, leaving no orphan manifest behind.

    ``draw_for_campaign`` writes its manifest FILE inside the caller's transaction, because
    the file has to be readable before the commit. So a commit failure would otherwise leave
    a manifest naming items whose drawn rows rolled back — items a later draw may hand out
    again, double-counting the pair in the 1c pool. The file is unlinked on any failure of
    the transaction, which turns that into a plain re-draw. (Task 7's sitting refuses a
    manifest whose items carry no drawn row, which is the belt to this braces.)
    """
    sample = None
    try:
        with _engine().begin() as conn:
            sample = _qa.draw_for_campaign(conn, **kwargs)
    except _qa.UnclassifiedMergesInTopUp as exc:
        # Owner ruling 2026-08-23 (option B): a LOUD halt, not a traceback. The library
        # already wrote nothing, so there is no manifest to unlink; `ClickException` prints
        # the message and exits 1 from every call site this helper has.
        raise click.ClickException(str(exc)) from exc
    except ValueError as exc:
        # W8-5 lane Z: a LIFTED draw's refusals (a top-up, a non-zero reject ratio, a decision
        # under a foreign sha or script) are raised BEFORE anything is marked drawn or written,
        # so — like the top-up halt — they are a loud exit 1, never a traceback.
        raise click.ClickException(str(exc)) from exc
    except Exception:
        # `sample` is bound whenever the body completed and the COMMIT is what failed —
        # exactly the case that leaves a file on disk with no rows behind it.
        if sample is not None and sample.manifest_path:
            Path(sample.manifest_path).unlink(missing_ok=True)
        raise
    return sample


#: W8-5 lane Z (owner ruling R-104-5): the NAMED campaign's permission to adjudicate a script
#: the certificate does not cover. The choices are validated by `CampaignConfig` against
#: `certified.liftable_scripts()` (today: ``han``); refused under ``--standing``.
_LIFT_HELP = (
    "R-104-5: lift the language-scope fence for ONE script (today only `han`) for THIS NAMED "
    "campaign — it adjudicates ONLY that script, its config_sha MOVES (no row can join the "
    "certified rule-1c pool) and one adjudication.fence_lifted audit row declares it. Refused "
    "under --standing. Development corpus only (invariant 3's dev rule) — never production."
)


def _lift(script: str | None) -> tuple[str, ...]:
    return (script,) if script else ()


def post_run_draw_kwargs(
    cfg: _campaign.CampaignConfig, *, campaign_id: str, topping_up: bool, out_dir
) -> dict:
    """The post-run automatic 1c draw's arguments (the FOURTH sha-stamping QA site).

    Ordinary run: unchanged — km.toml's reject ratio, a top-up when rule 1c is SHORT, the
    certified sha by the library's default.

    LIFTED run (W8-5 lane Z; Fable r1 M2, r2 M1): the lifted sha and script, EVERY undrawn
    applied merge and NO reject-closes (owner ruling R-104-15), ``top_up=False`` whatever
    ``topping_up`` reads — ``draw_for_campaign(top_up=True)`` builds its own nonsignal
    shortfall arm and never reads ``reject_ratio``, so a SHORT second run would otherwise draw
    44 nonsignal merges instead of all of its merges and leave its signal merges owed forever.
    The top-up-sized BUDGET is unaffected; only the DRAW is all-merges.
    """
    if cfg.fence_lifted:
        return {
            "campaign_id": campaign_id,
            "reject_ratio": 0.0,
            "pool_target": cfg.rule_1c_pool_target,
            "top_up": False,
            "out_dir": out_dir,
            "config_sha": cfg.scoring_sha(),
            "lifted_script": cfg.fence_lifted[0],
        }
    return {
        "campaign_id": campaign_id,
        "reject_ratio": cfg.qa_1c_reject_ratio,
        "pool_target": cfg.rule_1c_pool_target,
        "top_up": topping_up,
        "out_dir": out_dir,
    }


def relying_act(cfg: _campaign.CampaignConfig) -> _qa.RelyingAct:
    """The relying act of a POST-DOOR config — THE one builder both relying sites (the standing hold and
    :func:`rule_1c_posture`) and ``cert-bind --verify`` go through (L12 TP-3 / TP-4, r1 m5). It delegates to
    ``qa.relying_act_from_config``: permitted = the door LIFTED a known different root, never the permission alone."""
    return _qa.relying_act_from_config(cfg)


def rule_1c_posture(conn, cfg: _campaign.CampaignConfig, *, campaign_id: str):
    """``(passed, state, r1c, owed_now, global_state)`` for an ``--apply`` run's 1c reads.

    Ordinary run: the GLOBAL record and the certified pool (seed included) and the plane-wide
    budget quantity — unchanged. LIFTED run (W8-5 lane Z): the PER-SCRIPT record for this
    lifted sha, the seed-free script-and-sha pool, and the campaign's OWN unjudged merges.
    ``global_state`` is returned either way: a GLOBAL FAIL still refuses a lifted run — the
    plane has failed.

    L12 (R-146-23, R-146-24; TP-3 / TP-4): ``cfg`` is the POST-DOOR config. A certified act reads the record and the
    pool FOR the root its door read: a PASS earned on another model, or on none, does not count (``passed`` False,
    ``state`` None = "pending"), and the pool counts that root's merges only. A PERMITTED development run (the door
    lifted a known different root) reads both as today — the model is not asked — and its records already name the
    model that answered. ``r1c.root_choice_arg()`` re-passes the same choice to the post-run draw.
    """
    relying = relying_act(cfg)
    # THE ONE ROOT_NOT_ASKED call site outside qa.py (attack (8)): a PERMITTED development run only.
    root = _qa.ROOT_NOT_ASKED if relying.permitted_uncertified else relying.root
    global_state = _qa.rule_1c_state(conn, relying=relying)
    if cfg.fence_lifted:
        script, sha = cfg.fence_lifted[0], cfg.scoring_sha()
        state = _qa.rule_1c_script_state(conn, script=script, config_sha=sha, relying=relying)
        r1c = _qa.evaluate_rule_1c(  # READ-ONLY
            conn,
            final=False,
            root=root,
            pool_target=cfg.rule_1c_pool_target,
            wilson_max=cfg.rule_1c_wilson_max,
            config_sha=sha,
            script=script,
        )
        owed = _campaign.unjudged_applied_merges(conn, actor=_actors.campaign_actor(campaign_id))
        return state == "PASS", state, r1c, owed, global_state
    passed = _qa.rule_1c_passed(conn, relying=relying)
    r1c = _qa.evaluate_rule_1c(  # READ-ONLY
        conn,
        final=False,
        root=root,
        pool_target=cfg.rule_1c_pool_target,
        wilson_max=cfg.rule_1c_wilson_max,
    )
    return passed, global_state, r1c, _campaign.unjudged_applied_merges(conn), global_state


def _pass_not_counting_line(conn, cfg: _campaign.CampaignConfig) -> str:
    """The operator's line when a RECORDED PASS does not count for this run's model (L12 TP-3 step 5), else ``""``."""
    s = _qa.rule_1c_standing(conn, relying=relying_act(cfg))
    if s.recorded_state == "PASS" and not s.counts:
        return f"rule 1c: {s.reason} — it does not count for this run (R-146-23)"
    return ""


def _config_endpoints() -> tuple[str, ...]:
    """``[extraction].endpoints`` as the certificate's leg (c) proved them.

    ⚠ NOT ``load().endpoints`` — since the session-81 ruling that tuple is PHASE-RESOLVED
    and is ``('km-adjudication',)`` in the retrieval phase (``[adjudication].retrieval_endpoint``,
    D-IMPL-289; it was ``km-generate`` before that ruling). The question this answers is what
    the CERTIFICATE covered BY NAME, which no phase changes — and which, since the
    serve-identity door, is no longer the only way an endpoint is accepted:
    ``campaign.screen_serve`` accepts any serve whose ENGINE reports the certified root.
    """
    return _campaign.CampaignConfig.load().extraction_endpoints


def _echo(obj) -> None:
    click.echo(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


@click.group("adjudicate")
def adjudicate() -> None:
    """Machine adjudication of the entity_merge queue (session-39 Package 4)."""


# ---------------------------------------------------------------------------
# gate
# ---------------------------------------------------------------------------
@adjudicate.command("gate")
@click.option("--scope", default=GATE_SCOPE, show_default=True)
@click.option("--lit", "lit", is_flag=True, help="light the scope (machine closes permitted)")
@click.option("--dark", "dark", is_flag=True, help="darken the scope (machine closes stop)")
@click.option("--reason", default="", help="REQUIRED with --lit/--dark; the only durable why")
@click.option("--actor", default="owner", show_default=True)
@click.option(
    "--acknowledge-breach",
    "acknowledge_breach",
    default="",
    help="cite the D-IMPL record that acknowledges an open 1a breach (ruling 7)",
)
@click.option("--history", is_flag=True, help="print the scope's transitions, newest first")
def gate_cmd(  # noqa: PLR0913 - one operator surface; every option is a distinct act
    scope: str,
    lit: bool,
    dark: bool,
    reason: str,
    actor: str,
    acknowledge_breach: str,
    history: bool,
) -> None:
    """Read or write the persisted darken gate. No row = DARK."""
    from km.review import qa_gate

    if lit and dark:
        raise click.UsageError("--lit and --dark are mutually exclusive")
    if acknowledge_breach.strip() and not lit:
        # An acknowledgement is meaningful only as part of the act it authorises (ruling 7).
        # Accepting it silently on --dark or on a read would let an operator believe a breach
        # had been acknowledged when nothing recorded it.
        raise click.UsageError("--acknowledge-breach is only meaningful with --lit")
    eng = _engine()
    if not (lit or dark):
        with eng.connect() as conn:
            if history:
                _echo(
                    [
                        {
                            "gate_id": g.gate_id,
                            "status": g.status,
                            "reason": g.reason,
                            "by": g.written_by,
                            "at": g.written_at,
                        }
                        for g in qa_gate.history(conn, scope)
                    ]
                )
                return
            _echo(
                [
                    {"scope": g.scope, "status": g.status, "reason": g.reason, "at": g.written_at}
                    for g in qa_gate.all_effective(conn)
                ]
                or {"note": "no gate rows — every scope reads DARK"}
            )
        return
    if not reason.strip():
        raise click.UsageError("--reason is required: a gate row without one is unreviewable")
    with eng.begin() as conn:
        if lit:
            # ⚠ NOT `qa_gate.write(..., "lit", ...)`. Lighting captures the relight epoch and
            # screens for an unacknowledged 1a breach, and both of those live in
            # `qa.light_gate` so the runbook and this command cannot diverge. `--dark` keeps
            # the raw writer: darkening is the safe direction and is never blocked.
            if acknowledge_breach.strip() and not _qa.unacknowledged_breaches(conn, scope):
                # `light_gate` stamps the acknowledgement onto the gate row ONLY when a
                # breach is actually open. Saying nothing here would let the operator read
                # the successful relight as "the breach was acknowledged" when no breach
                # existed and nothing was recorded. It still lights: the flag is not the
                # reason for the relight.
                click.echo(
                    f"note: no unacknowledged 1a breach on {scope!r} — nothing to "
                    "acknowledge; the reference is NOT recorded on the gate row"
                )
            gate_id = _qa.light_gate(
                conn,
                scope=scope,
                reason=reason,
                actor=actor,
                acknowledge_breach=acknowledge_breach,
            )
        else:
            gate_id = qa_gate.write(conn, scope, "dark", reason=reason, actor=actor, evidence={})
    _echo({"gate_id": gate_id, "scope": scope, "status": "lit" if lit else "dark"})


# ---------------------------------------------------------------------------
# campaign / run
# ---------------------------------------------------------------------------
@adjudicate.command("draw")
@click.option("--campaign", "campaign_id", required=True)
@click.option("--n", type=int, default=3000, show_default=True)
@click.option("--seed", default="", help="defaults to the campaign_id (deterministic re-draw)")
@click.option("--out", type=click.Path(path_type=Path), required=True)
@click.option("--exclude", type=click.Path(path_type=Path), help="a manifest whose items to skip")
@click.option("--lift-adjudication-fence", "lift_script", default=None, help=_LIFT_HELP)
def draw_cmd(
    campaign_id: str, n: int, seed: str, out: Path, exclude: Path | None, lift_script: str | None
) -> None:
    """Freeze a campaign's snapshot manifest (§8.2). Read-only against the database.

    Under ``--lift-adjudication-fence`` the draw admits ONLY pairs of that script, reads the
    WHOLE candidate pool before taking ``--n`` (a minority script is otherwise a random
    slice), and records ``fence_lifted`` + the lifted ``config_sha`` in the header. An UNLIFTED
    draw admits only the en/ru language scope (R-143-104, ``certified.scope_refusal``) and
    records ``scope`` in the header.
    """
    from km.claims.adjudication.certified import ADJUDICATION_SCOPE_LABEL
    from km.common.lang import Script

    _actors.campaign_actor(campaign_id)  # validate the id BEFORE a long draw
    lift = _lift(lift_script)
    try:
        cfg = _campaign.CampaignConfig.load(lift=lift)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    skip: set[str] = set()
    if exclude:
        skip = {r.item_id for r in _campaign.read_manifest(exclude)[1]}
    with _engine().connect() as conn:
        rows = _campaign.draw_manifest(
            conn,
            n=n,
            seed=seed or campaign_id,
            exclude=skip,
            lifted=frozenset(Script(x) for x in cfg.fence_lifted),
        )
    header: dict = {
        "campaign_id": campaign_id,
        "seed": seed or campaign_id,
        "drawn": len(rows),
        "n": n,
    }
    if cfg.fence_lifted:
        header["fence_lifted"] = list(cfg.fence_lifted)
        header["config_sha"] = cfg.scoring_sha()
    else:
        header["scope"] = ADJUDICATION_SCOPE_LABEL
    _campaign.write_manifest(out, rows, header=header)
    _echo(
        {"campaign_id": campaign_id, "drawn": len(rows), "manifest": str(out)}
        | (
            {"fence_lifted": list(cfg.fence_lifted)}
            if cfg.fence_lifted
            else {"scope": ADJUDICATION_SCOPE_LABEL}
        )
    )


@adjudicate.command("run")
@click.option("--campaign", "campaign_id", default="")
@click.option("--standing", is_flag=True, help="standing stage: campaign_id = standing-<ISO week>")
@click.option(
    "--manifest",
    type=click.Path(path_type=Path),
    default=None,
    help="required unless --standing — under --standing the path is COMPUTED "
    "(<manifest_dir>/<cid>/manifest.jsonl) and passing one is a usage error (§10)",
)
@click.option(
    "--decisions",
    type=click.Path(path_type=Path),
    default=None,
    help="required unless --standing (which defaults to <manifest_dir>/<cid>/decisions.jsonl)",
)
@click.option("--apply", "apply_", is_flag=True, help="write closes/merges (default: score only)")
@click.option(
    "--endpoint",
    default="",
    help="override the config-resolved endpoint set. THE DOOR SCREENS EVERY RUN, scoring "
    "included: only an endpoint whose ENGINE reports [adjudication].certified_root is "
    "accepted (km-adjudication is; km-generate's 27B is not), and an unreadable root is "
    "refused with no bypass. --allow-uncertified-endpoint is the explicit bypass for a "
    "KNOWN different serve.",
)
@click.option("--n", type=int, default=3000, show_default=True, help="--standing draw size")
@click.option(
    "--allow-uncertified-endpoint",
    "allow_uncertified",
    is_flag=True,
    help="DEV MODE (owner ruling R-D2): let a NAMED campaign run on a serve whose engine "
    "reports a root that is not [adjudication].certified_root — an explicit --endpoint, or "
    "the phase-resolved one. It does NOT cover a root that cannot be READ: permission names "
    "a known serve, and 'could not ask' names nothing. The nine scoring-active fields "
    "must still be the certified ones; the config_sha MOVES so no record can claim the "
    "certified serve produced these merges, and one adjudication.uncertified_endpoint audit "
    "row declares the run. The STANDING stage uses [adjudication].dev_mode instead.",
)
@click.option(
    "--unbounded",
    is_flag=True,
    help="DEV MODE (owner ruling R-D2): disable the qa_1c_merge_budget halt for this run "
    "(unsupervised campaign). The DARK-gate halt, the engine-down refusal, the rule-1c "
    "FAIL refusal and the 1a-breach refusal are NOT lifted.",
)
@click.option(
    "--k",
    "width",
    type=int,
    default=None,
    help=(
        "Fan-out width. Default: the SUM of the resolved engines' km-dispatch caps "
        "(OI-390). May only LOWER it — a value above the dispatcher's own ceiling is "
        "refused, because k bounds the DRIVER and admission belongs to km-dispatch."
    ),
)
@click.option(
    "--offline-packs",
    is_flag=True,
    help="score from the manifest's §3.4 evidence snapshots, no DB pack builds (plan §4.3 — "
    "the post-sitting calibration path; incompatible with --apply)",
)
@click.option("--lift-adjudication-fence", "lift_script", default=None, help=_LIFT_HELP)
@click.option(
    "--qa-out-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="NAMED campaign only: where the post-run 1c sitting manifest goes (default "
    "<manifest_dir>/qa) — a rehearsal on a clone must not write into the live qa directory",
)
def run_cmd(  # noqa: PLR0913 - one operator surface; every option is a distinct contract
    campaign_id: str,
    standing: bool,
    manifest: Path | None,
    decisions: Path | None,
    apply_: bool,
    endpoint: str,
    n: int,
    allow_uncertified: bool,
    unbounded: bool,
    width: int | None,
    offline_packs: bool,
    lift_script: str | None,
    qa_out_dir: Path | None,
) -> None:
    """Score (and optionally apply) a campaign's manifest. Resumable from the decision log.

    Under ``--standing`` the campaign is chosen, not assumed: the NEWEST non-terminal
    ``standing-*`` campaign is resumed if one exists (a `merge_budget` halt is the
    designed outcome of the first relight run, and halts do not respect ISO-week
    boundaries), and only otherwise is the current week drawn. A DARK gate draws nothing
    at all.
    """
    cid = campaign_id or (_campaign.standing_campaign_id() if standing else "")
    if not cid:
        raise click.UsageError("pass --campaign <id> or --standing")
    if offline_packs and apply_:
        raise click.UsageError("--offline-packs never applies — snapshot evidence, no writes")
    if manifest is None and not standing:
        raise click.UsageError("--manifest is required unless --standing")
    if manifest is not None and standing:
        # Silently ignoring it is how an operator ends up believing a run scored the file
        # they named. --decisions IS honoured under --standing (it only relocates the
        # stream); --manifest would have to relocate the POPULATION, which the draw owns.
        raise click.UsageError("--manifest is computed under --standing")
    if decisions is None and not standing:
        raise click.UsageError("--decisions is required unless --standing")
    # ⚠ BEFORE the load, because the flags are refused rather than ignored: a dev-mode flag
    # that silently did nothing would leave the operator believing a constraint was lifted
    # (and, for the endpoint, leave a record that reads "certified serve").
    if allow_uncertified and standing:
        raise click.UsageError(
            "--allow-uncertified-endpoint is a NAMED campaign's flag. The standing stage is "
            "unattended, so its permission is the km.toml-only `[adjudication].dev_mode` — "
            "a flag typed once on one invocation cannot govern a nightly timer."
        )
    if unbounded and not apply_:
        raise click.UsageError(
            "--unbounded only relaxes the APPLY path; a run without --apply writes nothing "
            "and is refused nothing"
        )
    lift = _lift(lift_script)
    if lift and standing:
        raise click.UsageError(
            "--lift-adjudication-fence is a NAMED campaign's flag (R-104-5). The standing "
            "stage never lifts the language-scope fence: it adjudicates exactly the scripts "
            "`certified.ADJUDICATION_READY` covers, and a script joins that table only by a "
            "code change citing its recorded rule-1c PASS."
        )
    if qa_out_dir is not None and standing:
        raise click.UsageError("--qa-out-dir is a NAMED campaign's option")
    if manifest is not None and not standing:
        # R-104-5: the flag and the manifest must agree, in BOTH directions, before anything is
        # read from the plane — a lifted manifest run without the flag would be screened empty,
        # and an ordinary manifest run WITH it would stamp en/ru items with the lifted sha.
        header_lift = sorted(
            str(x) for x in (_campaign.read_manifest(manifest)[0].get("fence_lifted") or [])
        )
        if header_lift != sorted(lift):
            raise click.UsageError(
                f"the manifest header's fence_lifted {header_lift} does not match "
                f"--lift-adjudication-fence {list(lift)} — draw the manifest with the same "
                "permission the run carries (R-104-5)"
            )
    # ⚠ TWO different permissions for the SAME relaxation, because the two runs are attended
    # differently: a named campaign is typed by a person (the flag IS the deliberate act),
    # and the standing stage is a nightly oneshot nobody types (its act is the km.toml key
    # plus the worker restart, which is the same shape as every other lever on this plane).
    dev_mode = _campaign.CampaignConfig.load().dev_mode
    try:
        cfg = _campaign.CampaignConfig.load(
            endpoint=endpoint or None,
            allow_uncertified=allow_uncertified or (standing and dev_mode),
            lift=lift,
        )
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    if lift and manifest is not None:
        # Code review r1 m5: the lifted manifest's config_sha must be the LIVE lifted sha — a
        # drift in the nine between draw and run is refused here, before the plane is asked,
        # rather than discovered at the sitting's recompute.
        header_sha = str(_campaign.read_manifest(manifest)[0].get("config_sha") or "")
        if header_sha != cfg.scoring_sha():
            raise click.UsageError(
                f"the lifted manifest was drawn under config_sha {header_sha[:16]!r}… but the "
                f"live lifted configuration is {cfg.scoring_sha()[:16]}… — re-draw it (R-104-5)"
            )
    uncertified_now = cfg.uncertified_in_use()

    if standing and not cfg.enabled:
        # Loud, and exit 0: a disabled standing stage is the expected posture, not a fault.
        click.echo("[adjudication].enabled is false — standing stage is DARK, doing nothing")
        return
    # THE SERVE-IDENTITY DOOR (OI-421 (a)/(b)), before anything is drawn or scored: the
    # question a name cannot answer is what the ENGINE reports it is serving. The friendly
    # copy is here; `run_campaign` runs the same screen, which is the one that cannot be
    # bypassed. A refusal under --standing is LOUD and exits 0 — an unattended oneshot's
    # non-zero is a different signal, and the administrator is NOTIFIED, never auto-killed.
    try:
        cfg = _campaign.screen_serve(cfg, log=lambda m: click.echo(m, err=True))
    except ValueError as exc:
        if standing:
            click.echo(
                f"{exc}\n\nStanding stage applies NOTHING. Serve the certified adjudication "
                "weights, or set `[adjudication].dev_mode = true` in km.toml + restart the "
                "workers to permit it (R-D2)."
            )
            return
        raise click.ClickException(str(exc)) from exc
    if apply_:
        # ⚠ BEFORE the 1c hold, deliberately: a permanent configuration fault must not
        # hide behind "rule 1c pending" (which exits 0 and would keep the fault invisible
        # for as long as the sitting is owed).
        if uncertified_now and not cfg.uncertified_endpoint and not cfg.serve_certified:
            # The serve is outside what the certificate's leg (c) covered and nobody
            # permitted it. Since the endpoint set is PHASE-RESOLVED this can happen with no
            # --endpoint typed at all — a retrieval-phase run resolves
            # [adjudication].retrieval_endpoint (D-IMPL-289) — so the message names the
            # phase, not only the flag. ⚠ Reachable now only for a serve the door did NOT
            # certify: `serve_certified` is what lets km-adjudication, a name outside
            # [extraction].endpoints, apply. `run_campaign` refuses this
            # too: the CLI is the friendly copy, the library is the screen.
            msg = (
                f"the resolved endpoint set {list(cfg.endpoints)} is outside "
                f"[extraction].endpoints {list(cfg.extraction_endpoints)} (phase "
                f"{cfg.phase!r}) — the certificate (leg (c), D-IMPL-201) proved agreement on "
                "those endpoints only, and the serve is not a scoring-active field the "
                "config sha can see. "
            )
            if standing:
                # Exit 0 and loud: an unattended oneshot's non-zero is a different signal,
                # and this is a posture (the box is on the other set), not a fault.
                click.echo(
                    msg + "Standing stage applies NOTHING. Set `[adjudication].dev_mode = "
                    "true` in km.toml + restart the workers to permit it (R-D2), or run the "
                    "stage while [system].phase = ingestion."
                )
                return
            raise click.UsageError(
                msg + "Score without --apply, run in the ingestion phase, or — on a "
                "development corpus — --allow-uncertified-endpoint (R-D2)."
            )
        if allow_uncertified and not cfg.uncertified_endpoint:
            # The flag is permission, not a label — and permission that lifted nothing is
            # worth ONE line, or a log reader concludes the run was uncertified when the sha
            # says it was the certified serve all along.
            click.echo(
                f"--allow-uncertified-endpoint: the resolved endpoints "
                f"{list(cfg.endpoints)} all serve the certified root "
                f"{cfg.certified_root or 'named in [extraction].endpoints'} — nothing lifted, "
                "config_sha stays certified."
            )
        if cfg.uncertified_endpoint:
            # ONE line, before anything is drawn or scored, naming what moved. The durable
            # record is the `adjudication.uncertified_endpoint` audit row `run_campaign`
            # writes and the moved sha on every decision; this is the operator's copy.
            click.echo(
                f"!! WARN: UNCERTIFIED SERVE (R-D2) — applying on {list(cfg.endpoints)} "
                f"(phase {cfg.phase!r}, permitted by "
                f"{'[adjudication].dev_mode' if standing else '--allow-uncertified-endpoint'}"
                f"), outside [extraction].endpoints {list(cfg.extraction_endpoints)}. "
                f"config_sha {cfg.scoring_sha()[:16]}… != certified "
                f"{_certified.CERTIFIED_CONFIG_SHA[:16]}…; the nine scoring-active fields "
                "are unchanged and are still checked.",
                err=True,
            )
        # THE gap this plan closes: --apply may only ever run the CERTIFIED plane — the
        # nine SCORING-ACTIVE fields, always. `assert_scoring_certified` differs from
        # `assert_certified` only when dev mode marked the endpoint.
        try:
            _certified.assert_scoring_certified(cfg)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
    if standing and apply_:
        # Ruling 10. Exit 0: a pending certificate is the expected posture too, and a
        # non-zero exit from a systemd oneshot is an alert nobody asked for.
        with _engine().connect() as conn:
            # L12 TP-3: the act relying on the record is THIS run, on the root its door read (TP-4).
            relying = relying_act(cfg)
            passed = _qa.rule_1c_passed(conn, relying=relying)
            state = _qa.rule_1c_state(conn, relying=relying)
            breaches = _qa.unacknowledged_breaches(conn)
            not_counting = "" if passed else _pass_not_counting_line(conn, cfg)
        if breaches:
            # Symmetric with `gate --lit`'s refusal (ruling 7): an unacknowledged rule-1a
            # breach is the one finding that says this plane must not keep merging. Exit 0
            # — the oneshot's non-zero is a different signal — but apply NOTHING.
            click.echo(_BREACH_REFUSAL)
            return
        if not passed:
            if state == "FAIL":
                # D-IMPL-200 ruling 2, carried into the SCHEDULED reading: a FAIL is a halt
                # + reset, not "the sitting is still owed". Reported as pending it would look
                # like an ordinary wait every week for as long as nobody re-read the record.
                # Exit 0 all the same — the oneshot's non-zero is a different signal.
                click.echo(
                    "rule 1c FAILED — halt + reset per D-IMPL-200 ruling 2; standing stage "
                    "applies nothing"
                )
                return
            if not_counting:
                click.echo(not_counting)
            click.echo(
                "rule 1c pending (no adjudication.rule_1c PASS record"
                + (" that counts for this run's model" if not_counting else "")
                + ") — standing stage "
                "applies nothing. Complete the 1c sitting "
                "(`km adjudicate qa-sit` -> `km adjudicate qa-evaluate --final`) first."
            )
            return

    # ⚠ SEMANTIC insertion point: AFTER `assert_certified` and after every `--standing`
    # early return above, and BEFORE anything is drawn. The last point at which `apply_`,
    # `cfg` and the engine are all available and no population has been frozen.
    passed_1c, topping_up, budget = False, False, None
    r1c = None
    if apply_:
        # ONE connection for all three questions, and one place that asks them. W1's
        # `_rule_1c_passed_now()` helper opened its own connection per call and is gone:
        # a second reader of `rule_1c_passed` is a second chance for the budget and the
        # post-run hook to disagree about whether the certificate exists.
        with _engine().connect() as conn:
            # ⚠ The BOUND reading, not the module defaults: `pool_target` decides
            # `top_up_needed`, which sizes the top-up budget below, and `wilson_max` decides
            # PASS vs FAIL. A budget computed against 150 while the operator configured 200
            # would stop the run short of the pool it is trying to reach.
            # W8-5 lane Z: a LIFTED run reads its PER-SCRIPT record, the seed-free
            # script-and-sha pool and its OWN unjudged merges (`rule_1c_posture`).
            passed_1c, state_1c, r1c, owed_now, global_1c = rule_1c_posture(
                conn, cfg, campaign_id=cid
            )
            breaches_now = _qa.unacknowledged_breaches(conn)
            not_counting_1c = (
                "" if (passed_1c or cfg.fence_lifted) else _pass_not_counting_line(conn, cfg)
            )
        if global_1c == "FAIL" and cfg.fence_lifted:
            # The PLANE failed rule 1c: no lifted run may apply either.
            raise click.ClickException(
                "rule 1c (en/ru by language code, R-143-104) FAILED — halt + reset per "
                "D-IMPL-200 ruling 2; no lifted "
                "campaign applies either"
            )
        if state_1c == "FAIL":
            # D-IMPL-200 ruling 2. A FAIL is not "not certified yet": read as a plain
            # not-passed it would re-open the full 110-merge budget and owe the owner
            # another ~350-item sitting on a plane the rule has already failed. Exit 1 —
            # unlike the SHORT postures above, this one is a fault.
            raise click.ClickException(
                "rule 1c FAILED — halt + reset per D-IMPL-200 ruling 2; no further applies"
            )
        if breaches_now:
            # Ruling 7, beside the FAIL refusal and for the same reason: an unacknowledged
            # rule-1a breach already refuses `gate --lit`, and an `--apply` that kept
            # running would go on merging under a certificate the owner has not disposed
            # of. Exit 1 — a named run asked for this explicitly.
            raise click.ClickException(_BREACH_REFUSAL)
        if not passed_1c:
            budget = cfg.qa_1c_merge_budget
            if not_counting_1c:
                click.echo(not_counting_1c + "; the not-PASS merge budget applies")
            # The seed THIS reading counted (L12 TP-7, r1 [m3]): a lifted reading is seed-free, and so is a reading for
            # any root but the legacy binding's — a seed-free pool of 1 is topping up (compared with 44 it never was).
            seed_n = r1c.seed_n
            topping_up = r1c.state == "SHORT" and r1c.n > seed_n
            if topping_up:
                # ⚠ SF-7: the budget is compared against `unjudged_applied_merges`, which
                # counts every applied merge with NO VERDICT ROW — and a `s`-skipped
                # sitting item has a DRAWN row but no verdict, so it still counts as owed.
                # A budget of `1.35 x short` alone would already be <= owed before the run
                # starts, halting at record 0 and drawing an EMPTY manifest: an infinite
                # top-up loop that looks like progress. The budget is therefore an ABSOLUTE
                # ceiling anchored at what is already owed.
                #
                # The multiplier: `top_up_needed` counts POOL items (nonsignal merges); the
                # margin covers the signal-class merges the same batch will make and the
                # `unsure` verdicts the sitting will produce. Measured basis — attempt-2
                # produced 44 nonsignal merges over 300 judged items and 1 unsure in 300 —
                # so ~1.35x with a floor of 10 is generous without being a second batch.
                budget = min(
                    cfg.qa_1c_merge_budget,
                    owed_now + max(10, round(r1c.top_up_needed * 1.35)),
                )
                click.echo(
                    f"rule 1c is SHORT by {r1c.top_up_needed} — TOP-UP run: {owed_now} "
                    f"merges already owed a verdict, applying at most {budget - owed_now} "
                    f"more (budget {budget}; ruling 11 reaches the sample, it does not "
                    "extend it). An item skipped with `s` in the sitting counts as owed "
                    "forever — re-sit the manifest FIRST, then re-run."
                )
        if unbounded:
            # ⚠ LAST, after every refusal above. `--unbounded` lifts the merge-BUDGET halt
            # and nothing else: the rule-1c FAIL refusal, the 1a-breach refusal, the
            # certificate check and the DARK-gate halt inside the run all still stand, and
            # each of them raised or returned before this line.
            #
            # After a RECORDED 1c PASS the budget is already `None` (D-IMPL-207 / §3.6), so
            # on the certified posture this flag changes nothing and says so. It exists for
            # the unsupervised dev campaign, where a later SHORT record would otherwise
            # re-impose a 110-merge halt on a 29k-item run.
            if budget is None:
                click.echo(
                    "--unbounded: the merge budget already resolves to None (rule 1c has a "
                    "recorded PASS) — recording the declaration, changing nothing"
                )
            else:
                click.echo(f"!! WARN: --unbounded (R-D2) — dropping the merge budget {budget}")
            budget, topping_up = None, False

    if standing:
        with _engine().connect() as conn:
            if _campaign._is_dark(conn):
                # A dark plane that still DRAWS freezes n items a week into manifests no
                # run will ever finish, and `non_terminal_manifest_items` then withholds
                # them from every future draw. Dark means draw nothing.
                click.echo(
                    "gate DARK — standing stage draws nothing "
                    f"(scope {GATE_SCOPE}; `km adjudicate gate --lit --reason ...` to light it)"
                )
                return
        # ⚠ RESUME BEFORE DRAW, across ISO-week boundaries. A `merge_budget` halt is the
        # DESIGNED outcome of the first relight run; if the next week drew its own
        # campaign instead, the halted week would stay non-terminal forever and its items
        # would be excluded from every later draw, invisibly.
        resumed = _campaign.newest_non_terminal_standing(cfg.manifest_dir)
        if resumed:
            cid = resumed
        manifest_path = Path(cfg.manifest_dir) / cid / "manifest.jsonl"
        if manifest_path.exists():
            # Resume: a standing campaign's population is frozen ONCE per ISO week. Two
            # draws in one week would be two populations under one campaign_id, and the
            # decision log could not resume across them.
            _, rows = _campaign.read_manifest(manifest_path)
            click.echo(f"resuming standing campaign {cid}: {len(rows)} frozen items")
        else:
            with _engine().connect() as conn:
                rows = _campaign.draw_standing_manifest(
                    conn, n=n, seed=cid, manifest_dir=cfg.manifest_dir
                )
            _campaign.write_manifest(
                manifest_path,
                rows,
                header={
                    "campaign_id": cid,
                    "seed": cid,
                    "drawn": len(rows),
                    "n": n,
                    "config_sha": cfg.scoring_sha(),
                    "kind": "standing",
                },
            )
            click.echo(f"standing campaign {cid}: drew {len(rows)} items -> {manifest_path}")
        man_path = manifest_path
        # The stream (and its three journals) live beside the manifest, in the campaign's
        # own directory: a timer-driven oneshot should not need a path argument to know
        # where its own output goes, and the unit named a static file nothing wrote.
        dec_path = decisions or manifest_path.with_name("decisions.jsonl")
    else:
        if manifest is None or decisions is None:  # pragma: no cover - refused above
            raise click.UsageError("--manifest/--decisions are required unless --standing")
        man_path, dec_path = manifest, decisions
        if _campaign.manifest_has_snapshots(man_path) and not offline_packs:
            raise click.UsageError(
                "this manifest carries §3.4 evidence snapshots (a gold-draw manifest) — live "
                "pack builds would render post-merge evidence and silently abstain the "
                "accepted pairs; pass --offline-packs (plan §4.3)"
            )
        _, rows = _campaign.read_manifest(man_path)

    # OI-390, at the boundary where a PERSON typed the alias and the width: resolve the
    # fan-out against km-dispatch's own engine map and refuse by name. `--endpoint` outside
    # the phase's served set has no cap and no placement (the OI-382 hole); `--k` above the
    # cap sum would make the driver a second admission authority.
    if width is not None:
        # ⚠ Scoped to `--k` ON PURPOSE. Naming an out-of-phase alias is a SUPPORTED dev-mode
        # act (`--endpoint km-generate --allow-uncertified-endpoint` scores on a known
        # different serve), so `--endpoint` alone must not be refused here — the door screens
        # the WEIGHTS and that is the check that matters. But a width is different: `--k` on
        # an engine km-dispatch does not model has no ceiling to be checked against, and an
        # unchecked width against an engine with no tally is exactly the "no cap, no
        # placement" hole. That is refused by name, with the phase's served set printed.
        try:
            _campaign.resolve_width(list(cfg.endpoints), requested=width)
        except ValueError as exc:
            raise click.UsageError(str(exc)) from exc

    res = _campaign.run_campaign(
        _engine(),
        campaign_id=cid,
        manifest=rows,
        cfg=cfg,
        log_path=dec_path,
        apply=apply_,
        packs_by_id=_campaign.packs_from_manifest(man_path) if offline_packs else None,
        log=click.echo,
        # §3.6: the budget is enforced ONLY while rule 1c has no PASS record — a named
        # --campaign --apply run does not pass through the standing hold above. `budget` is
        # computed once, above: `None` once 1c has PASSed (W1's behaviour exactly), the full
        # `qa_1c_merge_budget` for the first batch, and the ruling-11 top-up ceiling when
        # the sitting has happened and 1c is still SHORT.
        merge_budget=budget,
        unbounded=unbounded,
        width=width,
    )
    # ⚠ OI-377: this was `if standing:`. A NAMED campaign therefore never wrote the file, so its
    # directory read non-terminal FOREVER and `non_terminal_manifest_items` withheld its ids from
    # every later standing draw — 29,319 ids for `dev-2026-09-11`, i.e. the whole open population,
    # silently. It is now unconditional (work review NOTE-1: no `if True:` left behind).
    # ⚠ THE RELEASE. Without this write the campaign directory reads non-terminal
    # forever and its manifest excludes those items from every later draw — the
    # drawable population would shrink by one week's draw every week, silently.
    #
    # The phase is decided by ONE thing: did the run halt? A halt (dark gate, merge
    # budget) leaves items this same campaign must resume against, so "halted" is
    # non-terminal and correct. A crash raises before this line and writes nothing,
    # which is also non-terminal.
    #
    # ⚠ It deliberately does NOT also require that every manifest id reached the
    # stream: `load_packs` silently skips items whose row vanished or whose side is no
    # longer live (campaign.py:551-570), so a clean run routinely decides fewer ids
    # than it drew. Gating on that would write "halted" on a perfectly good run and
    # exclude the whole week's manifest from every future draw — invisibly.
    #
    # ⚠ OI-377: this used to be `if standing:`. A NAMED campaign therefore never wrote
    # the file, so its directory read non-terminal FOREVER and
    # `non_terminal_manifest_items` withheld its ids from every later standing draw —
    # 29,319 ids for `dev-2026-09-11`, i.e. the whole open population, silently. The
    # session-81 owner wrapper wrote `state.json` by hand, which is why that campaign is
    # covered and the gap was in `run_cmd`.
    #
    # ⚠ WHERE it is written: beside the MANIFEST, not under `cfg.manifest_dir`
    # unconditionally. For a `--standing` run those are the same directory
    # (`<manifest_dir>/<cid>/manifest.jsonl`), so `_phase_of` still finds it. For a named
    # campaign whose manifest lives elsewhere — a run root under `eval/reports/`, say —
    # writing to `manifest_dir` would create a manifest-less directory under the standing
    # stage's own root for `non_terminal_manifest_items` to walk (campaign.py:811-818).
    decided = {r.item_id for r in V_.read_decisions(dec_path)} if dec_path.exists() else set()
    unreachable = sorted({r.item_id for r in rows} - decided)
    _campaign.write_campaign_state(
        cfg.manifest_dir if standing else man_path.parent,
        cid,
        subdir=None if standing else "",
        # ⚠ `errors > 0` is a HALT (MAJOR-1): a run whose batches failed on the model
        # plane must never release as `complete`, or a dead serve looks like a finished
        # campaign and its items are excluded from every later draw.
        phase="complete" if (res.halted == "" and res.errors == 0) else "halted",
        halted_reason=res.halted_reason,
        scored=res.scored,
        applied=res.applied,
        merges_applied=res.merges_applied,
        manifest_items=len(rows),
        decided=len(decided),
        # INFORMATION, not a phase input: ids the run never reached (row gone, side
        # not live). A week where many of these appear is worth looking at.
        unreachable=len(unreachable),
        unreachable_ids=unreachable[:50],
        config_sha=res.config_sha,
        errors=res.errors,
        error_classes=res.error_classes,
        width=res.width,
        max_in_flight=res.max_in_flight,
    )

    qa_manifest = ""
    #: The post-run draw's refusal, re-raised only AFTER the summary is printed (below).
    draw_halt: click.ClickException | None = None
    # Ruling 4: the 1c draw belongs to the RELIGHT, not to every run. --standing never
    # draws (W1's hold above means it only runs at all once 1c has PASSed), and a campaign
    # run after a PASS is ordinary work, not a certification batch. A post-run draw on every
    # --apply run would be recurring human QA by construction — a ~350-item sitting owed
    # every week forever, which is the exact posture the ruling removed.
    if apply_ and not standing and not passed_1c:
        # §3.3(a)/(b): at the merge-budget stop, or when the manifest finished under it.
        # A run that halted DARK draws nothing. Under W1 (D-IMPL-201 deviation 1) a dark
        # gate HALTS the run before journaling the batch, so `halted_reason == "dark"` means
        # the batch is genuinely incomplete and a sitting drawn now would be sized against a
        # truncated pool — and the administrator has just darkened the plane, which is not
        # the moment to owe them 350 items.
        if res.halted_reason in ("", "merge_budget"):
            try:
                s = _draw_1c_sitting(
                    # L12 TP-2 [r1 m2]: a top-up is sized on the pool THIS run read (rule_1c_posture's choice).
                    root=r1c.root_choice_arg() if r1c is not None else None,
                    **post_run_draw_kwargs(
                        cfg,
                        campaign_id=cid,
                        topping_up=topping_up,
                        out_dir=qa_out_dir or _qa.qa_manifest_dir(cfg),
                    ),
                )
            except click.ClickException as exc:
                # ⚠ The applies are ALREADY COMMITTED by the time the draw runs. Letting the
                # refusal propagate here would print `Error: …` and nothing else, so an
                # operator could not tell what this run merged and would re-run to find out.
                # The summary is emitted first (below) with the reason on it, and the
                # exception is re-raised AFTER, so the exit code still says "halted".
                draw_halt = exc
                click.echo(f"\nno QA draw: {draw_halt}")
            else:
                qa_manifest = s.manifest_path
                if qa_manifest:
                    click.echo(
                        f"\nQA SITTING OWED: {s.by_arm.get('merges', 0)} merges + "
                        f"{s.by_arm.get('reject_closes', 0)} rejects -> {qa_manifest}\n"
                        f"  km adjudicate qa-sit {qa_manifest}"
                    )
                else:
                    # Not silence: an empty draw after an --apply run is a real state (every
                    # confident merge is already drawn or judged), and it is also what a
                    # mis-sized top-up looks like. Say which one happened.
                    click.echo("\nno QA draw: 0 undrawn merges")
        elif res.halted_reason:
            click.echo(
                f"\nno QA draw: the run halted ({res.halted_reason}) before completing its "
                "batch — a sitting drawn now would be sized against a truncated pool."
            )
    _echo(
        {
            "campaign_id": res.campaign_id,
            "scored": res.scored,
            "applied": res.applied,
            "merges_applied": res.merges_applied,
            "outcomes": res.outcomes,
            "endpoints": res.endpoints,
            "halted": res.halted,
            "halted_reason": res.halted_reason,
            "config_sha": res.config_sha,
            # OI-390: the fan-out reading. `max_in_flight` is the width the driver ACHIEVED —
            # a serial regression reads 1 here, which is the whole point of printing it.
            "width": res.width,
            "max_in_flight": res.max_in_flight,
            "dispatch_mode": res.dispatch_mode,
            "dispatch_mode_read": res.dispatch_mode_read,
            "errors": res.errors,
            "error_classes": res.error_classes,
            "dropped_after_halt": res.dropped_after_halt,
            "submitted_after_halt": res.submitted_after_halt,
            # Always present, both of them: a key that appears only in dev mode reads as
            # "this run was ordinary" when a log scraper does not find it.
            "endpoint_uncertified": res.endpoint_uncertified,
            "unbounded": res.unbounded,
            "dev_mode_audit_id": res.uncertified_audit_id,
            # W8-5 lane Z (R-104-5): always present, like the dev-mode keys.
            "fence_lifted": list(res.fence_lifted),
            "fenced_at_run": res.fenced_at_run,
            "fence_lifted_audit_id": res.fence_lifted_audit_id,
            "qa_manifest": qa_manifest,
            # "" on every ordinary run; the refusal's own words when the post-run draw
            # halted. A key that is always present is one an operator (and a log scraper)
            # can rely on — an absent key reads as "no draw was attempted".
            "qa_draw_halted": str(draw_halt) if draw_halt is not None else "",
        }
    )
    if res.halted_reason == "engine_error":
        # AFTER the summary, like the draw halt. A dead serve is not a completed run: the
        # standing timer and any operator wrapper must see a non-zero exit, not a green one.
        raise click.ClickException(
            f"the campaign HALTED on the model plane: {res.halted} "
            f"(errors={res.errors} {res.error_classes})"
        )
    if draw_halt is not None:
        # AFTER the summary, and unchanged: exit 1. The work is owed (this campaign cannot
        # reach the 1c pool until its pack-less merges are dealt with) and the re-run is
        # safe, because the draw wrote neither a manifest nor a drawn-ledger row.
        raise draw_halt


@adjudicate.command("report")
@click.argument("decisions", type=click.Path(path_type=Path))
def report_cmd(decisions: Path) -> None:
    """Regenerate the summary block from a decision JSONL (§5.7 disclosure fields)."""
    from km.claims.adjudication import verdict as V

    _echo(_campaign.summarize(V.read_decisions(decisions)))


@adjudicate.command(
    "canary",
    short_help="score the labelled canaries under the configured plane (all configured passes)",
)
@click.option("--canaries", type=click.Path(path_type=Path), required=True)
@click.option("--campaign", "campaign_id", default="canary", show_default=True)
@click.option("--endpoint", default="")
@click.option("--darken/--no-darken", default=True, help="write the gate DARK on a halt")
@click.option(
    "--warn-demoted-distinct",
    type=int,
    default=None,
    help="WARN (never halt) when more labelled-DISTINCT pass-1 merges were demoted by the "
    "later passes than this — default: the certified baseline's count (2 named, "
    "syn-res-0051 + oi149-e1ddc79c, R-143-101), and under that baseline ANY other demoted id "
    "warns too; 1 on a pack that is not the certified one. A verifier that quietly absorbs a "
    "pass-1 regression would otherwise keep the canary green (D-IMPL-206; the administrator "
    "is notified, not auto-acted).",
)
@click.option(
    "--capture-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="where the raw replies of SHORT batches are journaled (OI-682 D1, report-only; "
    "default <manifest_dir>/local-only/canary-short-replies). A reply can quote corpus "
    "names: keep it local-only.",
)
def canary_cmd(
    canaries: Path,
    campaign_id: str,
    endpoint: str,
    darken: bool,
    warn_demoted_distinct: int | None,
    capture_dir: Path | None,
) -> None:
    """Score the labelled canary set under the CONFIGURED plane. SCORED, never APPLIED.

    The pass runs `campaign.seam_kwargs_from_config` — the floors and the payload variant
    the configuration declares — because a canary scored on the BASE plane is a verdict on
    a plane production does not run, and a halt darkens the gate on that basis.

    Runs the CONFIGURED passes after pass 1 — the F4 swap verifier (pass 2) and the
    containment-gated hypernym question (pass 3), exactly as the production `--apply`
    path does — and takes the verdict on the FINAL record (session 47, D-IMPL-206; closes
    the OI-237 residual). The evidence names the passes that ran and every pass-1 merge a
    later pass demoted (`demoted_distinct` = the stack's keep, `demoted_same` = its cost).

    THE CERTIFIED BASELINE (owner ruling R-143-101). On the certified canary pack (by content
    sha), on the certified root and flip rule, the halt excuses exactly the NAMED (pair, outcome)
    exceptions of `canary.CERTIFIED_CANARY_BASELINE`: syn-res-0048 as a false merge or a flip,
    oi149-20bbec90 as a flip. Any other false merge or flip halts and darkens as before; another
    plane gets no allowance.

    ⚠ THE DOOR RUNS HERE TOO (Fable review MINOR-1). A canary halt DARKENS the gate — a
    production-state write — and a green canary is read as plane evidence (the relight
    runbook's pre-flight). Both are claims about the CERTIFIED plane, so a darkening canary
    must be on the certified root: `screen_serve(..., permitted=not darken)`. A
    `--no-darken` canary is a diagnostic and may run permitted (that is how the OI-423 A/B
    ran its 27B canaries), and even then an UNREADABLE root refuses — no permission covers
    "could not ask".
    """
    from km.common import gateway_ledger
    from km.common.llm import LLMClient

    cfg = _campaign.CampaignConfig.load(endpoint=endpoint or None)
    try:
        cfg = _campaign.screen_serve(
            cfg, permitted=not darken, log=lambda m: click.echo(m, err=True)
        )
    except ValueError as exc:
        # A named, non-zero refusal — the canary is an attended command, unlike the standing
        # stage's loud exit 0.
        raise click.ClickException(str(exc)) from exc
    llm = LLMClient(purpose=gateway_ledger.PURPOSE_ADJUDICATE)  # OI-363
    alive = _campaign.probe_endpoints(llm, cfg.endpoints)
    if not alive:
        raise click.ClickException(f"no endpoint answered a probe: {list(cfg.endpoints)}")
    captures: list[dict] = []
    res = _canary.score_canaries(
        llm,
        _canary.load_canaries(canaries),
        cfg=cfg,
        model=alive[0],
        log=click.echo,
        run_configured_passes=True,
        raw_capture=captures,
        **_campaign.seam_kwargs_from_config(cfg),
    )
    if captures:
        _write_canary_captures(captures, capture_dir, cfg=cfg, campaign_id=campaign_id)
    # The roots ride into the evidence so the DARK row names the WEIGHTS that halted, not
    # only the alias they were served under (MINOR-1).
    res.serve_roots = cfg.serve_roots_dict()
    res.serve_read_source = cfg.serve_read_source
    # R-143-101: the named (pair, outcome) baseline applies only on the plane it was read on —
    # the certified pack (content sha), the certified weights (the door's reading, every
    # endpoint's root), the flip rule and the certified scoring sha. A `--no-darken` diagnostic permitted onto other
    # weights, another pack or another flip rule is scored on the raw zero rule.
    res.baseline = (
        _canary.baseline_for(
            canaries,
            roots=res.serve_roots.values(),
            flip_rule=cfg.canary_flip_rule,
            config_sha=cfg.scoring_sha(),
        )
        if cfg.serve_certified
        else None
    )
    if res.baseline is None:
        b = _canary.CERTIFIED_CANARY_BASELINE
        click.echo(
            "note: not the certified canary plane (pack sha "
            f"{b.canaries_sha256[:8]}…, root {b.root}, flip rule {b.flip_rule}, scoring sha "
            f"{b.config_sha[:8]}…) — no baseline "
            "allowance, every false merge and flip halts",
            err=True,
        )
    if res.gate_halt and darken:
        with _engine().begin() as conn:
            _canary.darken_on_halt(conn, res, campaign_id=campaign_id, actor="system:canary")
    if res.demoted_distinct_warning(warn_demoted_distinct):
        named = sorted(res.baseline.demoted_distinct) if res.baseline else []
        bar = (
            warn_demoted_distinct
            if warn_demoted_distinct is not None
            else (len(named) if res.baseline else 1)
        )
        click.echo(
            f"!! WARN: {len(res.demoted_distinct)} labelled-DISTINCT pass-1 merge(s) were "
            f"demoted by the later passes (baseline {bar}"
            + (f", named {named}" if named else "")
            + ") — pass 1 may be regressing behind the verifier; administrator decision "
            f"required: {res.demoted_distinct[:20]}",
            err=True,
        )
    if res.pass2_flips:
        click.echo(
            f"!! second-pass replicate flip(s) on {len(res.pass2_flips)} pair(s) (demoted, "
            f"not a halt — pass-1 flips are the bar): {res.pass2_flips[:20]}",
            err=True,
        )
    _echo({"halt": res.gate_halt, **res.evidence()})
    if res.gate_halt:
        raise SystemExit(1)


def _write_canary_captures(
    captures: list[dict], capture_dir: Path | None, *, cfg, campaign_id: str
) -> Path | None:
    """Journal the canary's short-batch raw replies (OI-682 D1). Report-only: an unwritable
    directory WARNS on stderr and never changes the canary's verdict or exit code."""
    from datetime import UTC, datetime

    base = capture_dir or (Path(cfg.manifest_dir) / "local-only" / "canary-short-replies")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = Path(base) / f"{campaign_id}-{stamp}.jsonl"
    try:
        n = _campaign.append_short_reply_captures(path, captures, campaign_id=campaign_id)
    except OSError as exc:
        click.echo(f"!! WARN: short-reply capture NOT written ({path}): {exc}", err=True)
        return None
    click.echo(f"short-reply capture (OI-682 D1): {n} reply(ies) -> {path}", err=True)
    return path


# ---------------------------------------------------------------------------
# QA
# ---------------------------------------------------------------------------
@adjudicate.command("qa-draw")
@click.option("--campaign", "campaign_id", default="", help="the 1c draw for ONE campaign")
@click.option("--top-up", is_flag=True, help="draw only the merges rule 1c is still short of")
@click.option(
    "--out-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="campaign mode: where the sitting manifest goes (default <manifest_dir>/qa)",
)
@click.option("--n", type=int, default=0, help="weekly n (default: [adjudication].qa_weekly_n)")
@click.option("--seed", default="", help="defaults to <campaign>-qa / the ISO week")
@click.option("--out", type=click.Path(path_type=Path), help="write the drawn item ids as JSON")
@click.option("--lift-adjudication-fence", "lift_script", default=None, help=_LIFT_HELP)
@click.option(
    "--reject-ratio",
    type=float,
    default=None,
    help="LIFTED draws only (R-104-15): 0 = every undrawn applied merge, no reject-closes "
    "(the default under the lift, and the only value accepted). An ordinary draw keeps "
    "km.toml's qa_1c_reject_ratio and refuses this option.",
)
def qa_draw_cmd(  # noqa: PLR0913 - two modes on one command; every option is a contract
    campaign_id: str,
    top_up: bool,
    out_dir: Path | None,
    n: int,
    seed: str,
    out: Path | None,
    lift_script: str | None,
    reject_ratio: float | None,
) -> None:
    """Draw a QA sample. Without replacement, seeded.

    ``--campaign`` is the session-46 1c draw (§3.3): ALL of that campaign's undrawn
    confident merges + 2.2 reject-closes each (rulings 1/6), written as a sitting manifest
    and marked in the drawn ledger in ONE transaction. ``--top-up`` (ruling 11) draws only
    the NONSIGNAL merges rule 1c is still short of — it reaches the sample, it never
    extends it.

    ⚠ ``--top-up`` HALTS (exit 1, writing nothing) when the campaign still carries merges
    applied WITHOUT an evidence pack: they can never enter the 1c pool, and every later
    top-up would halt the same way. The message names the revert-and-re-run path.

    Without ``--campaign`` this is the session-39 weekly stratified draw (§9.2). **Ruling 4
    retired recurring human QA** — no timer runs it; it is kept for a deliberate ad-hoc draw.
    """
    from km.common.config import load_config

    lift = _lift(lift_script)
    if reject_ratio is not None and not lift:
        raise click.UsageError(
            "--reject-ratio is a LIFTED draw's option (R-104-15); an ordinary 1c draw keeps "
            "the ratified km.toml qa_1c_reject_ratio"
        )
    if lift and top_up:
        raise click.UsageError(
            "a lifted qa-draw refuses --top-up (R-104-15): a Han sitting draws EVERY undrawn "
            "applied merge; a nonsignal-shortfall sitting would leave its signal merges owed "
            "forever"
        )
    if lift and not campaign_id:
        raise click.UsageError("--lift-adjudication-fence needs --campaign")
    if campaign_id:
        _actors.campaign_actor(campaign_id)  # validate BEFORE touching the database
        try:
            cfg = _campaign.CampaignConfig.load(lift=lift)  # W1's — it carries every key below
        except ValueError as exc:
            raise click.UsageError(str(exc)) from exc
        if lift:
            sample = _draw_1c_sitting(
                campaign_id=campaign_id,
                reject_ratio=0.0 if reject_ratio is None else reject_ratio,
                seed=seed,
                top_up=False,
                pool_target=cfg.rule_1c_pool_target,
                out_dir=out_dir or _qa.qa_manifest_dir(cfg),
                config_sha=cfg.scoring_sha(),
                lifted_script=cfg.fence_lifted[0],
                root=_qa.ROOT_NEWEST_ATTESTED,
            )
        else:
            sample = _draw_1c_sitting(
                campaign_id=campaign_id,
                reject_ratio=cfg.qa_1c_reject_ratio,
                seed=seed,
                top_up=top_up,
                pool_target=cfg.rule_1c_pool_target,
                out_dir=out_dir or _qa.qa_manifest_dir(cfg),
                # L12 TP-2 [r1 m2]: an operator's top-up has no engine in hand — it is sized on the pool of the root
                # the newest applying run under the sha attested (the root a later --final records for).
                root=_qa.ROOT_NEWEST_ATTESTED,
            )
        _echo(
            {
                "campaign_id": campaign_id,
                "top_up": top_up,
                "drawn": len(sample),
                "by_arm": sample.by_arm,
                "shortfalls": sample.shortfalls,
                "manifest": sample.manifest_path,
                "next": (
                    f"km adjudicate qa-sit {sample.manifest_path}" if sample.manifest_path else None
                ),
            }
        )
        return

    adj = dict(load_config().toml.get("adjudication") or {})
    weekly = n or int(adj.get("qa_weekly_n", 100))
    with _engine().connect() as conn:
        sample = _qa.draw(
            conn,
            arms=_qa.weekly_arms(weekly),
            population_sql=_qa.P4_POPULATION_SQL,
            week_seed=seed or None,
        )
    payload = {
        "seed": sample.seed,
        "drawn": len(sample),
        "by_arm": sample.by_arm,
        "shortfalls": sample.shortfalls,
        "items": [
            {"item_id": str(i.item_id), "arm": i.arm, "producer": i.producer} for i in sample.items
        ],
    }
    if out:
        Path(out).write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    _echo({k: v for k, v in payload.items() if k != "items"} | {"out": str(out) if out else None})


@adjudicate.command("qa-sit")
@click.argument("manifest", type=click.Path(path_type=Path, exists=True))
@click.option(
    "--log",
    "log_path",
    type=click.Path(path_type=Path),
    default=None,
    help="verdict log (default: <manifest>.verdicts.jsonl)",
)
@click.option(
    "--actor",
    default="",
    help='who is sitting (default: qa_sitting.DEFAULT_ACTOR — currently "owner")',
)
@click.option("--limit", type=int, default=None, help="stop after N items (a short sitting)")
@click.option("--no-evaluate", is_flag=True, help="skip the automatic §3.5 evaluation")
def qa_sit_cmd(
    manifest: Path, log_path: Path | None, actor: str, limit: int | None, no_evaluate: bool
) -> None:
    """Sit ONE QA manifest (§3.4). ~350 items ≈ 32 min; resumable, append-only.

    A DISAGREE on a merge UN-MERGES it and reopens the item, in one transaction. An UNSURE
    records the verdict and touches nothing. The sitting never stops itself: at 3 confirmed
    nonsignal claim-bearing false merges it says rule 1c FAIL is certain and CONTINUES, so
    the final rate is known (ruling 11).

    It REFUSES to start on a manifest drawn under a different ``config_sha``, or one whose
    items carry no drawn-ledger row (a draw whose rows rolled back after the file landed).

    ⚠ ``--limit`` truncates the ITEMS OFFERED, never the pool: the rest stay owed and are
    re-offered by the next run.
    """
    import sys

    from km.claims.adjudication import qa_sitting as _sit

    def _write(s: str) -> None:
        sys.stdout.write(s)
        sys.stdout.flush()

    # Resolved HERE, not in the decorator: a decorator default is evaluated at IMPORT time,
    # so every `km` invocation would import the sitting module to render a help string.
    actor = actor or _sit.DEFAULT_ACTOR
    header, rows = _qa.read_sitting_manifest(manifest)
    if limit:
        rows = rows[:limit]
    _sit.run_sitting(
        _engine(),
        header,
        rows,
        log_path=log_path or Path(f"{manifest}.verdicts.jsonl"),
        read=input,
        write=_write,
        actor=actor,
        config_sha=sitting_config_sha(header),
        evaluate=not no_evaluate,
    )


def sitting_config_sha(header: dict) -> str:
    """The LIVE configuration's sha a sitting compares its manifest header against.

    W8-5 lane Z (Fable r2 m4): for a LIFTED (Han) manifest it is RECOMPUTED from the live
    nine plus the header's ``fence_lifted`` — never copied from the header, which would let a
    tampered manifest vouch for itself. ``run_sitting`` keeps the existing refusal when the
    recomputed sha and the header's ``config_sha`` differ.
    """
    lift = tuple(str(x) for x in (header.get("fence_lifted") or []))
    try:
        return _campaign.CampaignConfig.load(lift=lift).scoring_sha()
    except ValueError as exc:
        raise click.ClickException(f"REFUSING to sit: {exc}") from exc


@adjudicate.command("qa-correct")
@click.option(
    "--manifest",
    "manifest",
    type=click.Path(path_type=Path, exists=True),
    required=True,
    help="the sitting manifest (its .verdicts.jsonl sibling is the log unless --log)",
)
@click.option(
    "--log",
    "log_path",
    type=click.Path(path_type=Path),
    default=None,
    help="verdict log (default: <manifest>.verdicts.jsonl)",
)
@click.option("--arm", required=True, help="the arm to invert — only 'reject_closes' is supported")
@click.option("--reason", required=True, help="why (cite OI-340) — recorded on every audit row")
@click.option("--actor", default="", help='who is correcting (default: "owner")')
@click.option("--apply", "apply_", is_flag=True, help="WRITE the correction (default: dry-run)")
@click.option(
    "--plan-only",
    is_flag=True,
    help="print the per-item plan from the LOG alone — no database, no config check",
)
def qa_correct_cmd(  # noqa: PLR0913 - one option per term of the record it writes
    manifest: Path,
    log_path: Path | None,
    arm: str,
    reason: str,
    actor: str,
    apply_: bool,
    plan_only: bool,
) -> None:
    """Invert the REJECT arm of one QA sitting from its verdict log (OI-340 ruling (a)).

    The sitting's pack asked the WORLD question while the keys meant agree/disagree with
    the MACHINE, so on `reject_closes` every answer is upside down. This re-states the arm
    as a re-sit under the fixed renderer would have left it: a `disagree` (recorded effect
    `reopened`) RE-CLOSES the machine's reject, an `agree` REOPENS the item for a human
    merge, an `unsure` is untouched.

    Nothing is judged and no merge is applied — D-IMPL-131 is untouched. DRY-RUN by
    default; `--apply` writes the whole correction in ONE transaction and is idempotent.
    """
    from km.claims.adjudication import qa_correct as _qc

    if arm not in _qc.SUPPORTED_ARMS:
        # UsageError = exit 2: a wrong arm is a mis-typed command, not a refused run.
        raise click.UsageError(
            f"--arm {arm!r} is not supported; only {sorted(_qc.SUPPORTED_ARMS)}. The merge "
            "arm is NOT affected by the OI-340 renderer defect (agree ≡ same referent "
            "there) and inverting it would corrupt a correct record."
        )
    log = log_path or Path(f"{manifest}.verdicts.jsonl")
    actor = actor or "owner"
    try:
        if plan_only:
            plan = _qc.plan_from_log(log, arm)
            click.echo(_qc.render_plan(plan))
            click.echo("PLAN ONLY — the database was not consulted and nothing was written.")
            return
        header, _rows = _qa.read_sitting_manifest(manifest)
        res = _qc.correct(
            _engine(),
            manifest_path=manifest,
            log_path=log,
            arm=arm,
            actor=actor,
            reason=reason,
            config_sha=_campaign.CampaignConfig.load().scoring_sha(),
            header=header,
            apply=apply_,
        )
    except _qc.CorrectionRefused as exc:
        raise click.ClickException(str(exc)) from exc
    for ln in res.lines:
        click.echo(ln)


@adjudicate.command("alert-ack")
@click.option("--alert-id", type=int, required=True, help="the adjudication.alert audit id")
@click.option("--reason", required=True, help="why the alert is disposed of — THE record")
@click.option(
    "--actor",
    required=True,
    help="who is disposing of the alert. REQUIRED, never defaulted: the audit row asserts "
    "this person took the decision, and a default would let a script or an agent assert it "
    "for them (the shape `gate`, `qa-correct` and `force-accept` already have).",
)
@click.option(
    "--scope",
    default="",
    help="default: the scope the ALERT ROW itself names. A mismatch is refused, not "
    "silently corrected — the watermark is keyed on scope, so an acknowledgement under the "
    "wrong one reports success and leaves the real status line red.",
)
@click.option(
    "--apply", "apply_", is_flag=True, help="WRITE the acknowledgement (default: dry-run)"
)
def alert_ack_cmd(alert_id: int, reason: str, actor: str, scope: str, apply_: bool) -> None:
    """Acknowledge ONE detector alert without a new gate epoch (owner ruling R-D1).

    Before this command a tripped detector alert had no close short of darkening and
    re-lighting the plane: the WARN stood for as long as nobody took a gate act, so a
    ruled "NO DARKEN" had nothing to record itself against and the next real alert would
    have arrived into a line that was already red.

    It writes ONE ``adjudication.alert_acknowledged`` audit row naming the alert, the
    reason and the actor. ``km status`` and ``km health``'s ``adjudication.alerts_open``
    then read the alert as closed — and still NAME it ("1 acknowledged (<id>)").

    ⚠ What it does NOT do: change the detector's pooled window (the verdicts stay in it and
    a genuinely new false merge raises a new, unacknowledged alert), and it never touches a
    rule-1a BREACH — that acknowledgement is bound to the relight act (ruling 7) and is
    refused here by name.

    DRY-RUN by default.
    """
    eng = _engine()
    try:
        with eng.begin() as conn:
            res = _qa.acknowledge_alert(
                conn, alert_id=alert_id, reason=reason, actor=actor, scope=scope, apply=apply_
            )
    except _qa.AlertAckRefused as exc:
        raise click.ClickException(str(exc)) from exc
    if res["already_acknowledged"]:
        click.echo(
            f"alert {alert_id} is already acknowledged (watermark "
            f"{res['watermark_before']}) — nothing written"
        )
    elif not apply_:
        click.echo(
            f"DRY-RUN: would acknowledge {res['kind']} alert {alert_id} on "
            f"{res['scope']!r}. "
            "Re-run with --apply."
        )
    _echo(res)


@adjudicate.command("qa-carry-forward")
@click.option(
    "--source",
    required=True,
    help="a CODE-REGISTERED source (km.claims.adjudication.qa.RULE_1C_CARRY_SOURCES), e.g. store-d-s131",
)
@click.option(
    "--reason", required=True, help="why this store carries a PASS it did not sit — THE record"
)
@click.option(
    "--actor",
    required=True,
    help="who is taking the decision. REQUIRED, never defaulted (the shape `alert-ack` and `gate` have)",
)
@click.option(
    "--supersede",
    is_flag=True,
    help="write over an existing rule-1c record (newest-wins). A recorded FAIL is never superseded.",
)
@click.option("--apply", "apply_", is_flag=True, help="WRITE the carried record (default: dry-run)")
def qa_carry_forward_cmd(
    source: str, reason: str, actor: str, supersede: bool, apply_: bool
) -> None:
    """Carry a rule-1c PASS sat on another store of the SAME documents onto this one (owner ruling R-136-12).

    Writes ONE ``adjudication.rule_1c`` audit row, state PASS, naming its source, the ruling, the actor, the reason
    and the dev-corpus rationale. Every reader of the record (the standing stage's ruling-10 hold, the named
    ``--apply`` run's merge budget and post-run 1c draw, ``km status``, ``km health``) then reads a recorded PASS —
    and ``km status`` says it was CARRIED, not sat.

    Refused, writing nothing: an unregistered source; a live config sha that is not the source's AND the certified
    one; a source that does not PASS under this store's own bar (recomputed); an existing rule-1c record without
    --supersede; a recorded FAIL; an unacknowledged rule-1a breach. en/ru only — Han is never carried.

    What it does NOT relax: the dark-gate halt, the engine-down refusal, a later rule-1c FAIL, the 1a-breach refusal.
    DRY-RUN by default. Development corpus only.
    """
    from km.common.config import load_config

    adj = dict(load_config().toml.get("adjudication") or {})
    try:
        live_sha = _campaign.CampaignConfig.load().scoring_sha()
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    try:
        with _engine().begin() as conn:
            res = _qa.carry_forward_rule_1c(
                conn,
                source=source,
                actor=actor,
                reason=reason,
                live_config_sha=live_sha,
                pool_target=int(adj.get("rule_1c_pool_target", _qa.DEFAULT_POOL_TARGET)),
                wilson_max=float(adj.get("rule_1c_wilson_max", _qa.DEFAULT_WILSON_MAX)),
                supersede=supersede,
                apply=apply_,
            )
    except _qa.CarryForwardRefused as exc:
        raise click.ClickException(str(exc)) from exc
    ref = res["ref"]
    if not apply_:
        click.echo(
            f"DRY-RUN: would record rule 1c PASS n={ref['n']} fm={ref['fm']} upper={ref['wilson_upper']} CARRIED "
            f"from {source} under {ref['ruling']}. Re-run with --apply."
        )
    else:
        click.echo(f"RECORDED: carried rule 1c PASS (audit id {res['audit_id']}) from {source}")
    _echo(res)


def _read_only(conn) -> None:
    """The FIRST statement of the transaction: everything after it may only read (a write fails in PostgreSQL)."""
    from sqlalchemy import text

    conn.execute(text("SET TRANSACTION READ ONLY"))


def _certified_act_reading(conn, cfg: _campaign.CampaignConfig, root: str) -> dict:
    """The reading a CERTIFIED relying act on ``root`` would take — through THE wiring the two relying sites use (r1
    m5): a synthesised post-door config (no engine call), :func:`relying_act`, :func:`rule_1c_posture`, and
    ``qa.rule_1c_standing`` for the reason. Read-only."""
    import dataclasses

    post = dataclasses.replace(
        cfg,
        serve_roots=tuple((e, root) for e in cfg.endpoints),
        serve_certified=True,
        uncertified_endpoint="",
    )
    relying = relying_act(post)
    standing = _qa.rule_1c_standing(conn, relying=relying)
    passed, state, r1c, owed, _global = rule_1c_posture(conn, post, campaign_id="cert-bind-verify")
    return {
        "root": root,
        "counts": bool(standing.counts),
        "reason": standing.reason,
        "passed": bool(passed),
        "state": state,
        "pool": {
            "state": r1c.state,
            "n": r1c.n,
            "fm": r1c.fm,
            "seed_n": r1c.seed_n,
            "excluded": dict(r1c.excluded or {}),
            "excluded_fm": dict(r1c.excluded_fm or {}),
            "unattributed_fm_charged": dict(r1c.unattributed_fm_charged or {}),
        },
        "budget": None if passed else cfg.qa_1c_merge_budget,
        "unjudged_applied_merges": int(owed),
    }


def _act_line(label: str, a: dict) -> str:
    p = a["pool"]
    head = (
        f"{label} a certified act on {a['root']}: the recorded PASS COUNTS"
        if a["counts"]
        else f"{label} a certified act on {a['root']}: the recorded PASS does NOT count ({a['reason']}) — pending"
    )
    pool = (
        f"pool for {a['root']}: {p['state']} n={p['n']} fm={p['fm']} seed {p['seed_n']}; excluded {p['excluded']}; "
        f"excluded_fm {p['excluded_fm']}; unattributed_fm_charged {p['unattributed_fm_charged']}"
    )
    budget = (
        ""
        if a["budget"] is None
        else f"; budget {a['budget']} against {a['unjudged_applied_merges']} unjudged applied merges"
        + (
            " — an --apply would halt at record 0"
            if a["unjudged_applied_merges"] >= int(a["budget"])
            else ""
        )
    )
    return f"{head}; {pool}{budget}"


@adjudicate.command("cert-bind")
@click.option(
    "--apply", "apply_", is_flag=True, help="WRITE the one legacy binding row (default: DRY-RUN)"
)
@click.option("--reason", default=None, help="--apply: why (the D-row id) — THE record")
@click.option(
    "--actor",
    default=None,
    help="--apply: who takes the act. REQUIRED with --apply, never defaulted",
)
@click.option(
    "--verify",
    is_flag=True,
    help="READ-ONLY: the binding, the newest record, and what a certified act on R (and on the engine's root now) reads",
)
@click.option(
    "--no-engine-read",
    is_flag=True,
    help="--verify: skip the identity read of the configured endpoints",
)
@click.option(
    "--expect-bound", is_flag=True, help="--verify: exit 3 unless the stored PASS counts for R"
)
@click.option("--json", "as_json", is_flag=True, help="print the result as JSON")
def cert_bind_cmd(
    apply_: bool,
    reason: str | None,
    actor: str | None,
    verify: bool,
    no_engine_read: bool,
    expect_bound: bool,
    as_json: bool,
) -> None:
    """Bind the ROOT-LESS rule-1c records to the model they were earned on — ONCE (owner R-146-23; L12 TP-5).

    DRY-RUN by default (a READ-ONLY transaction): prints N (the highest ROOT-LESS record id), R (the one root the
    records' counted merges were attested on, from serve attestations and registered carry sources ONLY — never
    certified_root or a code constant), the rows read and every attestation as information; writes nothing.

    --apply --actor WHO --reason WHY: one transaction, an advisory lock, the plan re-computed, ONE
    adjudication.legacy_root_binding row, read back. Refused, writing nothing (exit 1): disagreeing roots, a counted
    row with no root, a re-read count other than n minus the seed, a carried PASS whose source names no root, or an
    existing binding — a second binding is never written. Nothing to bind: exit 0, nothing written. No engine read.

    --verify [--no-engine-read] [--expect-bound]: READ-ONLY; through the same functions the two relying sites call.
    """
    if verify and apply_:
        raise click.UsageError("--verify is read-only: it does not combine with --apply")
    if (no_engine_read or expect_bound) and not verify:
        raise click.UsageError("--no-engine-read / --expect-bound belong to --verify")
    if not apply_ and (reason is not None or actor is not None):
        raise click.UsageError("--reason / --actor belong to --apply")
    if apply_ and (not (actor or "").strip() or not (reason or "").strip()):
        raise click.UsageError("--apply needs --actor and --reason (the binding row records both)")
    if verify:
        _cert_bind_verify(no_engine_read=no_engine_read, expect_bound=expect_bound, as_json=as_json)
        return
    if apply_:
        try:
            with _engine().begin() as conn:
                plan, new_id = _qa.write_legacy_binding(conn, actor=str(actor), reason=str(reason))
        except _qa.LegacyBindingRefused as exc:
            click.echo(f"cert-bind --apply: {exc}")
            click.echo(
                "nothing written; every ROOT-LESS record counts for no model (R-146-23, option A)"
            )
            raise SystemExit(1) from exc
        if as_json:
            click.echo(
                json.dumps({**plan.as_dict(), "written_audit_id": new_id}, indent=2, default=str)
            )
        else:
            for line in plan.lines():
                click.echo(line)
            click.echo(
                f"WROTE the legacy binding row {new_id}: N = {plan.through_audit_id}, R = {plan.root}"
                if new_id
                else "nothing written"
            )
        return
    with _engine().connect() as conn:
        _read_only(conn)
        plan = _qa.plan_legacy_binding(conn)
    if as_json:
        click.echo(json.dumps(plan.as_dict(), indent=2, default=str))
    else:
        click.echo("cert-bind DRY-RUN (read-only transaction; nothing written)")
        for line in plan.lines():
            click.echo(line)
    if plan.outcome == "refused":
        raise SystemExit(1)


def _cert_bind_verify(*, no_engine_read: bool, expect_bound: bool, as_json: bool) -> None:
    """``cert-bind --verify``: (1) the binding; (2) the newest record and its root; (3) a certified act on R; (4) a
    certified act on each root the configured endpoints' engines report NOW (the door's own identity reader). READ
    ONLY. ``--expect-bound``: exit 3 unless there is ONE binding and (3) counts."""
    try:
        cfg = _campaign.CampaignConfig.load()
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    with _engine().connect() as conn:
        _read_only(conn)
        binding = _qa.read_legacy_binding(conn)
        rec = _qa.rule_1c_record(conn)
        rec_root = _qa.record_root(rec[1], rec[0], binding) if rec else None
        r = binding.root if binding.bound else None
        act = _certified_act_reading(conn, cfg, r) if r else None
        now: dict | None = None
        if not no_engine_read:
            roots_now = _campaign.read_serve_roots(cfg.endpoints)
            now = {"roots": roots_now, "acts": []}
            for root in sorted(set(roots_now.values())):
                if root and root != _campaign.SERVE_ROOT_UNREADABLE:
                    now["acts"].append(_certified_act_reading(conn, cfg, root))
    doc = {
        "binding": {
            "kind": binding.kind,
            "audit_id": binding.audit_id,
            "through_audit_id": binding.through_audit_id,
            "root": binding.root,
            "ids": list(binding.ids),
        },
        "newest_record": None
        if rec is None
        else {
            "audit_id": rec[0],
            "state": rec[1].get("state"),
            "n": rec[1].get("n"),
            "root_less": _qa.is_root_less(rec[1]),
            "root": rec_root,
        },
        "certified_act": act,
        "engine_now": now,
    }
    if as_json:
        click.echo(json.dumps(doc, indent=2, default=str))
    else:
        b = doc["binding"]
        click.echo("cert-bind --verify (read-only transaction; nothing written)")
        click.echo(
            f"(1) binding: one — audit id {b['audit_id']}, N = {b['through_audit_id']}, R = {b['root']}"
            if binding.bound
            else f"(1) binding: {binding.kind}" + (f" {b['ids']}" if b["ids"] else "")
        )
        if rec is None:
            click.echo("(2) newest record: none")
        else:
            nr = doc["newest_record"]
            click.echo(
                f"(2) newest record {nr['audit_id']}: {nr['state']} n={nr['n']}; "
                + (f"counts for {rec_root}" if rec_root else "counts for no model")
                + (" (ROOT-LESS)" if nr["root_less"] else "")
            )
        click.echo(
            _act_line("(3)", act)
            if act
            else "(3) no binding: there is no R to read for; every ROOT-LESS record counts for no model"
        )
        if now is None:
            click.echo("(4) not read (--no-engine-read)")
        else:
            click.echo(
                "(4) engine roots now: "
                + ", ".join(f"{e}={v}" for e, v in sorted(now["roots"].items()))
            )
            for a in now["acts"]:
                click.echo("    " + _act_line("", a).strip())
    if expect_bound and not (binding.bound and act and act["counts"]):
        raise SystemExit(3)


@adjudicate.command("erosion-sample")
@click.option("--n", type=int, default=0, help="default: 12/week (P3's trip-wire is powered on it)")
@click.option("--seed", default="", help="defaults to the ISO week; also the sample_batch tag")
def erosion_sample_cmd(n: int, seed: str) -> None:
    """Draw + FILE this week's unfiled-ledger erosion sample (Package 3 §6.3, timer-driven).

    The four steps — draw, build the ref, INSERT the review item, mark_sampled — run in ONE
    transaction: a crash between the INSERT and the stamp would either file an item the
    ledger still shows as never drawn, or burn a row that was never filed.
    """
    import datetime as dt

    if not seed:
        iso = dt.date.today().isocalendar()
        seed = f"{iso[0]}-W{iso[1]:02d}"
    with _engine().begin() as conn:
        item_ids = _qa.erosion_draw_fn(conn, n or _qa.EROSION_WEEKLY_N, seed)
    _echo({"seed": seed, "filed": len(item_ids), "item_ids": [str(i) for i in item_ids]})


@adjudicate.command("qa-evaluate")
@click.option("--scope", default=GATE_SCOPE, show_default=True)
@click.option("--window", type=int, default=0, help="default: [adjudication].qa_window_n")
@click.option("--threshold", type=int, default=0, help="default: qa_darken_disagreements")
@click.option("--final", is_flag=True, help="take the rule-1c verdict and RECORD it (ruling 11)")
@click.option(
    "--lift-adjudication-fence",
    "lift_script",
    default=None,
    help="R-104-5: read (and with --final record) the PER-SCRIPT rule 1c of the lifted "
    "campaigns — the seed-free pool under the lifted config_sha and pair_script, recorded as "
    "adjudication.rule_1c_script (never the global record en/ru reads) — and the detector "
    "over that script's verdicts only",
)
@click.option(
    "--supersede-carry",
    is_flag=True,
    help="with --final only: replace a CARRIED rule-1c PASS (R-136-12) with this evaluation's record. Without it "
    "--final REFUSES over a carried PASS (newest-wins would re-impose the hold and the merge budget) — whatever the "
    "live pool reads: this flag is the ONLY way to record a genuine live FAIL over the carry. Needs --reason.",
)
@click.option(
    "--reason", default="", help="why the carried PASS is superseded — written on the new row"
)
def qa_evaluate_cmd(  # noqa: PLR0913 - one operator surface
    scope: str,
    window: int,
    threshold: int,
    final: bool,
    lift_script: str | None,
    supersede_carry: bool,
    reason: str,
) -> None:
    """Run the detector (§3.5(1)) and read rule 1c (§3.5(2)).

    The detector NOTIFIES; it never darkens (ruling 5) — there is nothing to write a gate
    for, which is why the old ``--write/--no-write`` option is gone. ``--final`` is the ONE
    1c evaluation, at the end of the sitting: it writes the ``adjudication.rule_1c`` record.
    Without it both halves are read-only apart from the detector's alert row.

    Exits non-zero on a 1c FAIL or a 1a breach, so a script notices.
    """
    from km.common.config import load_config

    adj = dict(load_config().toml.get("adjudication") or {})
    lift = _lift(lift_script)
    try:
        lifted_sha = _campaign.CampaignConfig.load(lift=lift).scoring_sha() if lift else ""
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    if supersede_carry and not final:
        raise click.UsageError(
            "--supersede-carry only applies to --final (a read writes no record)"
        )
    if supersede_carry and not reason.strip():
        raise click.UsageError("--supersede-carry needs --reason — it is the record of the bypass")
    carry_reason = reason if supersede_carry else None
    try:
        with _engine().begin() as conn:
            if final and not lift:
                # FIRST, before the detector writes anything: a refused --final leaves no row of any kind.
                _qa.carried_rule_1c_guard(conn, supersede_carry=carry_reason)
            dec, r1c = _qa_evaluate_both(
                conn, adj, scope, window, threshold, final, lift, lifted_sha, carry_reason
            )
    except _qa.CarriedRule1cGuard as exc:
        raise click.ClickException(str(exc)) from exc
    _qa_evaluate_report(dec, r1c, final)


def _qa_evaluate_both(conn, adj, scope, window, threshold, final, lift, lifted_sha, carry_reason):  # noqa: PLR0913
    """The detector + rule 1c, in the caller's transaction (qa-evaluate's body, unchanged but for the carry reason)."""
    dec = _qa.evaluate_window(
        conn,
        scope=scope,
        window_n=window or int(adj.get("qa_window_n", _qa.DEFAULT_WINDOW_N)),
        threshold=threshold
        or int(adj.get("qa_darken_disagreements", _qa.DEFAULT_DARKEN_DISAGREEMENTS)),
        scripts=lift or None,
    )
    r1c = _qa.evaluate_rule_1c(
        conn,
        final=final,
        # L12 TP-2 (D12-4): no engine in hand here — the reading (and with --final the record) is for the root the
        # newest applying run under this sha attested; none -> a record for NO model (never a PASS).
        root=_qa.ROOT_NEWEST_ATTESTED,
        pool_target=int(adj.get("rule_1c_pool_target", _qa.DEFAULT_POOL_TARGET)),
        wilson_max=float(adj.get("rule_1c_wilson_max", _qa.DEFAULT_WILSON_MAX)),
        # R-D5: BOTH readings, the per-tier split and the seed-free number on every
        # record this command takes — read and --final alike. Unconditional here on
        # purpose: an operator who has to remember a flag to see the decomposition is
        # an operator who will quote the pooled number alone (OI-365's finding).
        detail=True,
        config_sha=lifted_sha,
        script=lift[0] if lift else "",
        supersede_carry=carry_reason,
    )
    return dec, r1c


def _qa_evaluate_report(dec, r1c, final: bool) -> None:
    """qa-evaluate's output and exit code (unchanged)."""
    for ln in dec.status_lines() + r1c.status_lines():
        click.echo(ln)
    if final:
        # L12 TP-2: which model the record counts for, and the record it outvotes (newest-wins).
        sup = r1c.supersedes
        superseded = (
            f"this supersedes record {sup['audit_id']} ({sup['state']})"
            if sup
            else "no earlier record"
        )
        if r1c.root is None:
            click.echo(
                f"  no attested root under this configuration: recorded {r1c.state} for no model; {superseded}"
            )
        else:
            click.echo(
                f"  recorded {r1c.state} for {r1c.root}; this record counts for that model only; {superseded}"
            )
    if final and r1c.state == "SHORT":
        # `--final` records whatever the arithmetic says, and a SHORT recorded under the
        # word "final" reads like a verdict. It is not one: W1's `rule_1c_passed` treats it
        # as PENDING, and the sitting is not over — say so on the terminal, once.
        click.echo(
            "  ⚠ recorded a SHORT rule_1c row — NOT the verdict; the pool is short and "
            "nothing is decided. Top up and re-run --final."
        )
    _echo({"detector": dec.evidence(), "rule_1c": r1c.evidence()})
    if r1c.state == "FAIL" or dec.breach:
        raise SystemExit(1)


# ---------------------------------------------------------------------------
# revert
# ---------------------------------------------------------------------------
@adjudicate.command("revert")
@click.option("--campaign", "campaign_id", required=True)
@click.option("--apply", "apply_", is_flag=True, help="write the reversal (default: dry-run)")
def revert_cmd(campaign_id: str, apply_: bool) -> None:
    """Revert ONE campaign: unmerge newest-first, reopen its items, write the marker.

    Serial per row — at slice scale budget 15-45 min, at full-queue scale HOURS (AD-2).
    Refuses outright if a later non-campaign entity write sits on a campaign row.
    """
    res = _revert.revert_campaign(_engine(), campaign_id, apply=apply_)
    _echo(
        {
            "campaign_id": res.campaign_id,
            "dry_run": res.dry_run,
            "merges_reverted": res.merges_reverted,
            "items_reopened": res.items_reopened,
            "marker_id": res.marker_id,
            "failures": res.failures,
        }
    )


@adjudicate.command("verify-clean")
@click.option("--campaign", "campaign_id", required=True)
def verify_clean_cmd(campaign_id: str) -> None:
    """Residual probe for one campaign. 0 == fully reverted AND a marker was recorded."""
    total, lines = _revert.verify_clean(_engine(), campaign_id)
    for ln in lines:
        click.echo(f"  {ln}")
    _echo({"campaign_id": campaign_id, "residual": total, "clean": total == 0})
    if total:
        raise SystemExit(1)


# `km adjudicate link ...`: the link stage's cells (K3 lane L3a). The commands above are the filed items'.
from km.graph.link.commands import link as _link  # noqa: E402

adjudicate.add_command(_link)
