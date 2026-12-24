"""E7 / OI-238 §1.2 — the three WRAPS: degradations, adjudication, serving/infra.

Design §5 delta 1 (MAJOR) governs this file: **`km.health` does not re-implement any
degradation class, any adjudication read, or any probe.** Every number below comes out of a
mechanism that already owns it —

* degradations → :func:`km.common.degradations.report.build_report` (the closed-vocabulary
  catalog whose non-drift property is non-negotiable);
* adjudication → ``km.review.qa_gate``, ``km.claims.adjudication.{campaign,certified,qa}``,
  i.e. the same reads `km status`'s Adjudication block renders;
* infra → the PERSISTED results the existing timers already write (``km.embed_probe``,
  ``host_probe.run`` audit rows, the dump directory, the migration ledger).

**Read, do not re-probe** (design §1.2, "serving/infra: existing probes, read not re-probed").
Nothing here opens a socket to the model plane: a health run must not itself put load on a
plane it is asking about, and a probe result nobody persisted is UNKNOWN, which is the honest
answer rather than a fresh measurement under a different name.
"""

from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any

from sqlalchemy import text

from km.common.degradations.probes import clip_detail
from km.health.context import HealthContext
from km.health.types import FAIL, OK, UNKNOWN, WARN, CheckResult, Status

__all__ = [
    "WRAPPED_DEGRADATION_CLASSES",
    "check_adjudication",
    "check_degradations",
    "check_infra",
]

#: Classes surfaced as their OWN health check, in addition to the roll-up. These are exactly
#: the overlaps the design names (advisory, OCR runaway/near-blank, and the quarantine-adjacent
#: force-accept path): the surfaces where `km.health` would otherwise have been tempted to
#: count something the catalog already counts. Their ids are used VERBATIM as check ids — one
#: vocabulary, so an operator reading an alert and an operator reading `km degradations` are
#: looking at the same name.
WRAPPED_DEGRADATION_CLASSES: tuple[str, ...] = (
    "claims.advisory",
    # OI-182 / D-IMPL-240 A3 (binding A3-8): the strata-gate class gets its own check so the
    # margin guard's `marginal`/`lit`/`by_trust` counts land inside the PERSISTED
    # `health.snapshot` audit row. That row is the deployment marker for A3 and A4 — `km status`
    # renders only the newest persisted snapshot, so a snapshot carrying the new keys is proof
    # the running code is the new code (workers execute what they LOADED, not what is on disk).
    "claims.stratum_gate",
    # OI-576 P1 (session 142, lane psp-nv2): `ingest.ocr_runaway`, `ingest.ocr_near_blank` and
    # `ingest.force_accept` were wrapped here too. They are state-shaped classes with NO probe, so the
    # catalog posts them `unsurfaced` and their checks read UNKNOWN on every run, carrying nothing (S119
    # alerts INVESTIGATION §3.2). DROPPED: each stays in the catalog and on the `km status` line that
    # surfaces it; a class that gains a probe may come back here WITH its HV entry (the W8-5 §F scorer).
    # OI-313 row 1 (owner rulings D-IMPL-307 D1/D2). The cut-free OCR-confidence census gets
    # its own check for the same reason the two OCR classes above do: it is the OCR plane's
    # own reading of itself, and the roll-up can only say "one more warn class". ⚠ Its OK
    # asserts MEASURED, not HEALTHY — the class carries no threshold, because the owner pinned
    # none (nine positives cannot fit one) and the OCR_CONF gate ships OFF on every route.
    "ingest.ocr_conf_census",
)

#: Classes the ROLL-UP names (posture + detail) whenever they are not OK — without a check id of their own. R-131-18
#: (OI-603): the support judge running under an OWNER OVERRIDE of its card refusal, and the live count of its rescued
#: claims, must be readable in the PERSISTED `health.snapshot` (silent-degradation discoverability); a new check id
#: would move the closed W8-5 F-scorer's pre-registered health vector (scripts/w8-5/score_f_w8.py HV), so the class
#: rides the roll-up's `measured.named` and detail instead.
#:
#: OI-792 (session 142, lane ops): `ops.disk_space_low` joins for the SAME reason. A dedicated check id was built
#: first and removed — with it registered, 15 tests of that scorer fail on `id_set_mismatch`
#: (eval/reports/session-142/lanes/ops/gate/g04_variantA_hv_fallout.log).
#:
#: Session 143, lane s143-failmark (D-584): `claims.claim_stage_failed` joins for the same reason — a live document
#: whose claim stage failed terminally must be NAMED in the persisted snapshot's roll-up detail (its own alert entry
#: comes from the generic own-posture branch), and a new check id would move the same HV vector.
#:
#: DESIGN-ATTRIBUTES r1 P0 (session 147, lane s147-attr; owner R-147-283 D2): `claims.attribute_registry_budget` joins
#: for the same reason (the registry read budget; its alert is its own key, ROLLUP_ALERT_CLASSES below).
ROLLUP_NAMED_CLASSES: tuple[str, ...] = (
    "claims.support_judge",
    "ops.disk_space_low",
    "claims.claim_stage_failed",
    "claims.attribute_registry_budget",
)

#: OI-576 P1 / D-110 D1 (c): since session 142 EVERY other owning measured class also carries a class_alerts
#: entry, at its posture (check_degradations); the entries below differ only in reading the MEASURED level.
#: Named classes whose MEASURED level (the probe's `value["level"]`: ok / warn / fail) ALSO rides in the roll-up's
#: `measured.class_alerts`, from which `km.health.store` raises, escalates and clears an alert under the class's
#: OWN key (`store.class_alert_key`). Class id -> the undo lever its alert carries.
#:
#: Why its own key: on a real store the roll-up is WARN most of the time for unrelated classes, and a STANDING
#: alert is never repeated (`store.reconcile_alerts`) — a disk crossing keyed on the roll-up would write no row
#: at all.
#:
#: Why the MEASURED level and not the posture: the catalog row is capped by the class's TIER
#: (`ops.disk_space_low` ships at `warn`, so `km status`'s exit code keeps its 30 GB floor). The alert carries
#: what was measured — WARN below the warn threshold, FAIL below the fail threshold.
#:
#: ⚠ The roll-up's own STATUS is deliberately NOT lifted to FAIL by a class level. Built that way first and
#: withdrawn on the rehearsal (eval/reports/session-142/lanes/ops/probes/p05a_rendered_surfaces_lifted.out): an
#: alert that escalated keeps its worst severity until its key reads OK, and the roll-up almost never reads OK
#: on a real store — so one disk FAIL episode left `degradations.catalog` red long after the disk recovered.
#: The class's own key has a clean life cycle instead (raise, escalate, clear), and no check status moves.
#:
#: A class is carried ONLY when its probe ran and gave a level from the closed set: an unreadable filesystem
#: neither raises nor clears (the UNKNOWN rule, `store._ALERTING` / `_CLEARING`).
#:
#: DESIGN-ATTRIBUTES r1 P0: `claims.attribute_registry_budget` carries its MEASURED level the same way (warn at an
#: unacknowledged step from 70 % of the limit, ok otherwise) plus a `threshold_step`, on which `km.health.store`
#: raises one further alert when the step rises at the same severity (70 % -> 90 % -> over): one notification a step.
ROLLUP_ALERT_CLASSES: dict[str, str] = {
    "ops.disk_space_low": "disk_free_space",
    "claims.attribute_registry_budget": "attribute_registry_budget",
}

#: OI-980 / owner R-145-35 (session 145, lane s145-oi980; review M1 (b)): the lever an alert of the GENERIC own-posture
#: branch carries for a class that has one (every other class carries None, as before). Class id -> lever id
#: (km.health.levers). The extraction-loss alert names the one targeted act that clears it, a FULL document re-extract.
CLASS_UNDO_HINTS: dict[str, str] = {
    "ingest.extract_truncated_region": "extract_loss_full_reextract",
}

_ALERT_LEVELS = ("ok", "warn", "fail")

_POSTURE_TO_STATUS: dict[str, Status] = {
    "ok": OK,
    "warn": WARN,
    "fail": FAIL,
    # A class nobody measures is NOT a class that is fine (the §5.2 rule-3 lie).
    "unsurfaced": UNKNOWN,
}


#: How many fail class ids the roll-up detail names before "+N more" (the measured list is whole).
_FAIL_NAMED_CAP = 5


def _name_list(ids: list[str]) -> str:
    shown = ", ".join(ids[:_FAIL_NAMED_CAP])
    return shown + (f", +{len(ids) - _FAIL_NAMED_CAP} more" if len(ids) > _FAIL_NAMED_CAP else "")


def _posture_status(posture: object) -> Status:
    return _POSTURE_TO_STATUS.get(str(posture), UNKNOWN)


_HOST_PROBE_SQL = text(
    "SELECT id, ts, ref FROM km.audit_log WHERE action = 'host_probe.run' ORDER BY id DESC LIMIT 1"
)


# ---------------------------------------------------------------------------
# degradations
# ---------------------------------------------------------------------------
def check_degradations(ctx: HealthContext) -> list[CheckResult]:
    """The OI-29 catalog, folded into the health registry.

    One roll-up plus the named overlap classes. The class set is FIXED rather than
    "whatever is non-OK this run": a check that disappears from the payload when it recovers
    can never write its ``health.clear`` row, and the alert would stay open forever.
    """
    ctx.bound()
    report = ctx.degradation_report()
    if not report:
        unknown = CheckResult(
            check_id="degradations.catalog",
            plane="degradations",
            status=UNKNOWN,
            measured={"error": ctx.degradation_error},
            evidence="km.common.degradations.report.build_report (unavailable)",
            detail=f"degradation catalog unavailable: {ctx.degradation_error}",
        )
        return [unknown] + [
            CheckResult(
                check_id=cls_id,
                plane="degradations",
                status=UNKNOWN,
                measured={},
                evidence="km.common.degradations.report.build_report (unavailable)",
                detail="catalog unavailable",
            )
            for cls_id in WRAPPED_DEGRADATION_CLASSES
        ]

    by_id = {c["id"]: c for c in report.get("classes", [])}
    summary = report.get("summary", {})
    n_fail = int(summary.get("fail", 0))
    n_warn = int(summary.get("warn", 0))
    # OI-792: the alert-carrying named classes, read at their MEASURED level (see ROLLUP_ALERT_CLASSES).
    class_alerts: dict[str, dict[str, Any]] = {}
    for cid, lever in ROLLUP_ALERT_CLASSES.items():
        row = by_id.get(cid)
        if row is None:
            continue
        if row.get("probe_ok") is False:
            # D-110 D1 (c): the roll-up no longer WARNs on a failed probe, so an unreadable filesystem
            # is carried at warn under the class's own key — it can RAISE (never silent, OI-29) but,
            # below a standing FAIL, it writes nothing, and it can never CLEAR (only a measured ok does).
            class_alerts[cid] = {
                "level": "warn",
                "detail": str(row.get("detail") or "probe FAILED"),
                "undo_hint": lever,
                "value": {},
            }
            continue
        if row.get("probe_ok") is not True:
            continue  # not measured: neither an alert nor a clear
        value = dict(row.get("value") or {})
        level = str(value.get("level") or "")
        if level not in _ALERT_LEVELS:
            continue  # a payload this code does not understand must not read as "ok"
        class_alerts[cid] = {
            "level": level,
            "detail": str(row.get("detail") or ""),
            "undo_hint": lever,
            "value": value,
        }
    flagged = sorted(cid for cid, a in class_alerts.items() if a["level"] in ("warn", "fail"))
    # OI-576 P1, controller D-110 D1 option (c) (session 142, lane psp-nv2): every OTHER measured class
    # carries its own alert entry at its POSTURE, keyed `degradations.catalog:<class>` by the store — the
    # disk class's mechanism generalised — so the roll-up can be FAIL-ONLY without any warn class going
    # silent (OI-29). Owning classes, plus the covered classes of a SPLIT event line (below); a covered
    # class on an un-split line shares its owner's posture and line and carries nothing; the
    # wrapped classes alert as their own check ids; an unsurfaced class has no posture and carries
    # nothing. A FAILED probe posts posture warn (probe_ok false): carried at warn, never silent.
    #
    # OI-956 / OI-1079 (R-142-295): a COVERED class on a SPLIT event line (`posture_scope` "class") has its OWN
    # posture, so it carries its own entry too — an event is raised under the class that FIRED, not under the
    # line owner's key and title, and the owner's key reads the owner's own posture (it clears when the owner
    # did not fire). A covered class on an un-split line still shares its owner's line and carries nothing.
    for cid, row in by_id.items():
        if cid in class_alerts or cid in ROLLUP_ALERT_CLASSES or cid in WRAPPED_DEGRADATION_CLASSES:
            continue
        posture = str(row.get("posture") or "")
        own_line = row.get("rendered_by", cid) == cid
        if posture not in _ALERT_LEVELS or not (own_line or row.get("posture_scope") == "class"):
            continue
        class_alerts[cid] = {
            "level": posture,
            "detail": clip_detail(str(row.get("detail") or "")),
            "undo_hint": CLASS_UNDO_HINTS.get(cid),
            "value": dict(row.get("value") or {}),
        }
    # FAIL-ONLY (D-110 D1 (c)): a warn class no longer makes the roll-up WARN — its own key alerts; the
    # warn count stays in `measured` and the detail. The status is still never lifted by a disk level.
    rollup_status = FAIL if n_fail else OK
    # OI-721 / R-121-10: probes that READ in the snapshot envelope but ran past their km status
    # budget. Reported (measured + detail), never a posture change.
    over_budget = [str(c) for c in (report.get("over_status_budget") or [])]
    # OI-956: WHICH classes fail, in the persisted snapshot (it held counts only, so one event read as N).
    fail_classes = sorted(cid for cid, row in by_id.items() if row.get("posture") == "fail")
    split_refused = {str(k): str(v) for k, v in (report.get("split_refused") or {}).items()}
    named = {
        cid: {
            "posture": by_id[cid].get("posture"),
            # the MEASURED level, for an alert-carrying class only (its posture is tier-capped)
            **({"level": class_alerts[cid]["level"]} if cid in class_alerts else {}),
            "detail": str(by_id[cid].get("detail") or ""),
        }
        for cid in ROLLUP_NAMED_CLASSES
        if cid in by_id and by_id[cid].get("posture") != "ok"
    }
    results = [
        CheckResult(
            check_id="degradations.catalog",
            plane="degradations",
            status=rollup_status,
            measured={
                **{k: int(v) for k, v in summary.items()},
                "window_hours": report.get("window_hours"),
                # >0 means the ledger is INCOMPLETE for the window and every count above it is
                # a lower bound. Carried, never silently absorbed (§3.5 rule 1).
                "counts_are_lower_bounds": bool(report.get("counts_are_lower_bounds", True)),
                "named": named,
                # OI-792: level + detail + lever + value per alert-carrying class that was MEASURED
                # this run (an `ok` entry is what lets a standing alert clear).
                "class_alerts": class_alerts,
                "snapshot_timeout_ms": report.get("snapshot_timeout_ms"),
                "over_status_budget": over_budget,
                "fail_classes": fail_classes,
                # OI-956: shared event lines whose per-class split the conservation guard refused (their
                # classes kept the shared posture); carried so the fallback is never silent.
                "split_refused": split_refused,
            },
            evidence="km.common.degradations.report.build_report — the OI-29 catalog",
            detail=(
                f"{summary.get('classes', 0)} classes: {n_fail} fail / {n_warn} warn / "
                f"{summary.get('unsurfaced', 0)} unsurfaced"
                + (f"; fail: {_name_list(fail_classes)}" if fail_classes else "")
                + "".join(
                    f"; {cid} {v.get('level') or v['posture']}: {clip_detail(v['detail'], 160)}"
                    for cid, v in named.items()
                )
                + (
                    f"; per-class split refused on {', '.join(sorted(split_refused))} (shared posture kept)"
                    if split_refused
                    else ""
                )
                + (
                    f"; {len(over_budget)} probe(s) read past their km status budget "
                    f"(report-only, OI-721): {', '.join(over_budget)}"
                    if over_budget
                    else ""
                )
            ),
            # Literals on purpose: `registry.declared_undo_hints` harvests them from this
            # expression. `worker_restart` answers a FAILING CLASS (n_fail), never a disk reading.
            undo_hint=(
                "worker_restart,disk_free_space"
                if (n_fail and flagged)
                else "disk_free_space"
                if flagged
                else "worker_restart"
                if n_fail
                else None
            ),
        )
    ]

    for cls_id in WRAPPED_DEGRADATION_CLASSES:
        row = by_id.get(cls_id)
        if row is None:
            results.append(
                CheckResult(
                    check_id=cls_id,
                    plane="degradations",
                    status=UNKNOWN,
                    evidence="km.common.degradations.report.build_report (class not registered)",
                    detail="class not in the catalog",
                )
            )
            continue
        results.append(
            CheckResult(
                check_id=cls_id,
                plane=str(row.get("plane") or "degradations"),
                status=_posture_status(row.get("posture")),
                measured={
                    "value": row.get("value") or {},
                    "event_summary": row.get("event_summary") or {},
                    "probe_ok": row.get("probe_ok"),
                },
                evidence=f"km.common.degradations catalog class {cls_id} — "
                f"persists: {row.get('persists') or 'n/a'}",
                # OI-117 (ii): the same 200-char cap, but ruling 25's label is never cut.
                detail=clip_detail(str(row.get("detail") or row.get("title") or "")),
                undo_hint="quarantine_rerun" if cls_id.startswith("ingest.") else None,
            )
        )
    return results


# ---------------------------------------------------------------------------
# adjudication
# ---------------------------------------------------------------------------
def rule_1c_measured(qa: object) -> dict[str, Any]:
    """The RECORDED rule-1c fields of ``adjudication.alerts_open``'s measured block.

    ``recorded_rule_1c_carried_from`` (R-136-12) names the registered source of a CARRIED PASS, or ``None`` for a
    verdict sat on this store — the persisted snapshot must not read a carried certificate as a sitting. L12 (TP-6)
    adds the record's root, whether it counts for the written certified_root, and the legacy binding's audit id.
    """
    ref = dict(getattr(qa, "recorded_ref", None) or {})
    src = dict(ref.get("carried_from") or {}) if ref.get("carried") else {}
    return {
        "recorded_rule_1c_state": getattr(qa, "recorded_state", None),
        "recorded_rule_1c_carried_from": src.get("source_id") or None,
        # L12 TP-6 (R-146-23): the model the recorded verdict counts for, whether it counts for the root WRITTEN in
        # [adjudication].certified_root (None when the record is not a PASS), and the legacy binding row. Display
        # fields only — read by `km status` and by km-api's derived rule-1c row; no engine read (DEP.15).
        "recorded_rule_1c_root": getattr(qa, "recorded_root", None),
        "recorded_rule_1c_counts_for_certified_root": getattr(
            qa, "counts_for_certified_root", None
        ),
        "legacy_binding_audit_id": getattr(qa, "binding_audit_id", None),
    }


def check_adjudication(ctx: HealthContext) -> list[CheckResult]:
    """The machine-adjudication plane's posture, read through the existing seed.

    A DARK gate is WARN, never FAIL — dark is the SAFE posture and must not turn a green
    pre-flight red — but it must be VISIBLE: a plane that has quietly stopped closing is
    exactly the silent degradation this project keeps paying for.
    """
    ctx.bound()
    from km.claims.adjudication import certified as _cert
    from km.claims.adjudication.campaign import CampaignConfig
    from km.claims.adjudication.qa import read_qa_status
    from km.review import qa_gate

    results: list[CheckResult] = []

    config_sha, is_certified, config_error = "", False, ""
    campaign_cfg = None
    try:
        campaign_cfg = CampaignConfig.load(ctx.cfg.toml)
        config_sha, is_certified = campaign_cfg.scoring_sha(), _cert.is_certified(campaign_cfg)
    except (ValueError, KeyError, OSError) as exc:
        config_error = str(exc).splitlines()[0][:200]

    results.append(
        CheckResult(
            check_id="adjudication.config_certified",
            plane="adjudication",
            status=OK if is_certified else WARN,
            measured={"config_sha": config_sha, "certified": is_certified, "error": config_error},
            evidence="km.claims.adjudication.campaign.CampaignConfig.scoring_sha() vs "
            "km.claims.adjudication.certified.CERTIFIED_CONFIG_SHA",
            undo_hint=None if is_certified else "gate_dark",
            detail=(
                f"certified ({config_sha[:16]}…)"
                if is_certified
                else (
                    f"config UNLOADABLE — {config_error}"
                    if config_error
                    else f"DIFFERS from certified (sha {config_sha[:16]}…) — a QA sitting is owed"
                )
            ),
        )
    )

    try:
        gates = qa_gate.all_effective(ctx.conn)
    except Exception as exc:  # noqa: BLE001 — an unreadable gate table is the finding
        gates = None
        gate_error = str(exc).splitlines()[0][:200]
    else:
        gate_error = ""

    if gates is None:
        results.append(
            CheckResult(
                check_id="adjudication.gate_state",
                plane="adjudication",
                status=UNKNOWN,
                measured={"error": gate_error},
                evidence="km.review.qa_gate.all_effective (unreadable)",
                detail=f"gate table unreadable: {gate_error}",
            )
        )
    else:
        dark = [g.scope for g in gates if g.dark]
        by_scope = {
            g.scope: {"status": g.status, "dark": g.dark, "reason": g.reason} for g in gates
        }
        results.append(
            CheckResult(
                check_id="adjudication.gate_state",
                plane="adjudication",
                status=WARN if (dark or not gates) else OK,
                measured={"scopes": by_scope, "dark": dark},
                evidence="km.review.qa_gate.all_effective — km.adjudication_gates",
                undo_hint="gate_lit" if dark else None,
                detail=(
                    "no gate rows — every scope reads DARK (nothing certified yet)"
                    if not gates
                    else (f"DARK: {', '.join(dark)}" if dark else f"{len(gates)} scope(s) lit")
                ),
            )
        )

    try:
        qa = read_qa_status(
            ctx.conn,
            pool_target=getattr(campaign_cfg, "rule_1c_pool_target", 150),
            wilson_max=getattr(campaign_cfg, "rule_1c_wilson_max", 0.05),
            config_sha=config_sha,
        )
    except Exception as exc:  # noqa: BLE001
        results.append(
            CheckResult(
                check_id="adjudication.alerts_open",
                plane="adjudication",
                status=UNKNOWN,
                measured={"error": str(exc).splitlines()[0][:200]},
                evidence="km.claims.adjudication.qa.read_qa_status (unreadable)",
                detail="QA status unreadable",
            )
        )
    else:
        alert_kind = getattr(qa, "alert_kind", None)
        # R-D1 (session 81): an alert the administrator has ACKNOWLEDGED
        # (`km adjudicate alert-ack`) is disposed of, so the check is green — and the
        # alert is still NAMED in `measured` and in the detail. A disposal that hid the
        # finding would read as "nothing ever tripped"; what was ruled is "a human decided
        # about this one", which is a different sentence.
        acked = bool(alert_kind) and bool(getattr(qa, "alert_acknowledged", False))
        alert_open = bool(alert_kind) and not acked
        alert_id = int(getattr(qa, "alert_id", 0) or 0)
        results.append(
            CheckResult(
                check_id="adjudication.alerts_open",
                plane="adjudication",
                status=WARN if alert_open else OK,
                measured={
                    "alert_kind": alert_kind,
                    "alert_id": alert_id or None,
                    "alert_acknowledged": acked,
                    **rule_1c_measured(qa),
                    "sitting_pending": getattr(qa, "sitting_pending", {}),
                    # OI-461: sittings of any OTHER (script, sha) scope — a lifted Han
                    # sitting — named beside the live-scope one, never folded into it.
                    "sitting_pending_other": getattr(qa, "sitting_pending_other", {}),
                    # Fable r1 MINOR: WHERE each other-scope sitting's manifest is.
                    "sitting_manifest_other": getattr(qa, "sitting_manifest_other", {}),
                },
                evidence="km.claims.adjudication.qa.read_qa_status — READ-ONLY (it reads the "
                "alert stream; it never re-runs the detector or records a 1c verdict)",
                undo_hint="adjudicate_revert" if alert_open else None,
                detail=(
                    f"open adjudication alert: {alert_kind}"
                    if alert_open
                    else (
                        f"no open adjudication alert — 1 acknowledged ({alert_id})"
                        if acked
                        else "no open adjudication alert"
                    )
                ),
            )
        )

    # design §1.2 + §4: the certificate-identity gap. WARN-shaped question, UNKNOWN answer,
    # until the validator program's RECORDING act lands — at which point this becomes FAIL on
    # mismatch. Rendered rather than omitted, because "we cannot yet check this" is itself the
    # thing an operator needs to know.
    results.append(
        CheckResult(
            check_id="adjudication.identity",
            plane="adjudication",
            status=UNKNOWN,
            measured={"config_sha": config_sha},
            evidence="validator design §2.6 — no recording act exists yet, so there is nothing "
            "to compare the running certificate against",
            detail="certificate-identity check not yet recordable (design §1.2 / §4) — "
            "UNKNOWN by construction, not by failure",
        )
    )
    return results


# ---------------------------------------------------------------------------
# serving / infra
# ---------------------------------------------------------------------------
def _age_h(ts: Any, now: _dt.datetime) -> float | None:
    if ts is None:
        return None
    if not isinstance(ts, _dt.datetime):
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=_dt.UTC)
    return (now - ts).total_seconds() / 3600.0


def _recovery_measured(recovery: dict[str, Any] | None) -> dict[str, Any] | None:
    """The JSON-safe snapshot form of an ``embed_health.canary_recovery`` reading."""
    if recovery is None:
        return None
    out = dict(recovery)
    at = out.get("recovered_at")
    if isinstance(at, _dt.datetime):
        out["recovered_at"] = at.isoformat()
    return out


def check_infra(ctx: HealthContext) -> list[CheckResult]:
    """``embed.canary`` / ``host.probe`` / ``backup.offhost`` / ``migrations.ledger``."""
    ctx.bound()
    t = ctx.thresholds
    results: list[CheckResult] = []

    # --- embed canary: the PERSISTED probe ledger, filtered by kind ---------------------
    # The kind filter is not cosmetic (OI-185): km.embed_probe is a SHARED ledger, and scoring
    # `NOT passed` without naming kinds reports one subsystem's verdict under another's label.
    # CANARY_REPORTED_KINDS is imported rather than re-declared so there is ONE such filter.
    # OI-368: and the CANARY kind is scoped to the aliases the CURRENT `[system].phase` serves.
    # `km.embed_probe` holds rows for BOTH phases' aliases and only one phase is served at a
    # time, so a phase swap painted a 24 h FAIL with nothing wrong (S2 read `12 of 596` with
    # every served alias clean). Out-of-phase canary rows are DISCLOSED, not dropped — the
    # detail names the count, the aliases and the resolved phase, and `measured` carries both.
    # `inline_failed`/`inline_recovered` are NEVER demoted: an out-of-phase inline row is a real
    # failed embed from a process still driving the old alias (see embed_health._RECENT_SQL).
    #
    # The phase is resolved BEFORE the ledger read, with its own except: `system_phase` raises
    # on a value outside SYSTEM_PHASES, and diagnosing that as "ledger unreadable" would send a
    # reader to the wrong place. Same fallback as `km status`: score everything and say so.
    scope_note = ""
    try:
        from km.common.embed_health import phase_scope

        phase, unserved = phase_scope(ctx.cfg)
    except Exception as exc:  # noqa: BLE001 — a bad phase must not cost the check
        phase, unserved = None, ()
        scope_note = (
            f"; phase scope unavailable ({str(exc).splitlines()[0][:120]}) — every alias scored"  # noqa: E501
        )
    try:
        from km.cli.main import CANARY_REPORTED_KINDS
        from km.common.embed_health import recent_events

        ev = recent_events(
            ctx.conn,
            int(t.embed_canary_window_h),
            kinds=CANARY_REPORTED_KINDS,
            unserved_models=unserved,
        )
    except Exception as exc:  # noqa: BLE001
        results.append(
            CheckResult(
                check_id="embed.canary",
                plane="infra",
                status=UNKNOWN,
                measured={"error": str(exc).splitlines()[0][:200]},
                evidence="km.embed_probe via km.common.embed_health.recent_events (unreadable)",
                detail="embed-probe ledger unreadable",
            )
        )
    else:
        from km.cli.main import CANARY_SCORING_KINDS
        from km.common.embed_health import (
            canary_recovery,
            scored_failure_summary,
            unserved_recovery_note,
        )

        age_h = _age_h(ev.get("last_ts"), ctx.now)
        # OI-185 on THIS surface too: `selftest` rows are REPORTED, never scored (they record
        # passed=false BY DESIGN); `ev`'s top-level numbers include them, so score the sum
        # over CANARY_SCORING_KINDS — the same split `km status` renders.
        summ = scored_failure_summary(ev, CANARY_SCORING_KINDS)
        # R-131-10 (OI-481 (d)) — FAIL only while the latest probes fail. Asked only when a
        # scored failure is in the window and the phase scope resolved (fail-safe: an unknown
        # served set never recovers). A failed read costs the WARN, never the check.
        recovery: dict[str, Any] | None = None
        if summ["n_failed"] and phase is not None:
            try:
                from km.common.embed_health import served_phase_models

                with ctx.conn.begin_nested():
                    recovery = canary_recovery(
                        ctx.conn,
                        int(t.embed_canary_window_h),
                        served_phase_models(ctx.cfg),
                        summ["last_failed_ts"],
                    )
            except Exception as exc:  # noqa: BLE001 — the reading stays FAIL
                recovery = {"error": str(exc).splitlines()[0][:200]}
        # OI-519 — the newest canary row per served alias, read ONCE: the serve-identity notes
        # below render it, and R-142-104's not-applicable test asks whether EVERY served
        # alias's newest row found no answering endpoint (REVIEW M6). A failed read costs the
        # notes and that one clause, never the check.
        latest: dict[str, dict[str, Any]] | None = None
        latest_error: str | None = None
        try:
            from km.common.embed_health import latest_canary_rows, served_phase_models

            # A savepoint: a failed read must not abort the enclosing transaction the
            # remaining infra checks share (the runner's own savepoint wraps the whole group).
            with ctx.conn.begin_nested():
                latest = latest_canary_rows(
                    ctx.conn, int(t.embed_canary_window_h), served_phase_models(ctx.cfg)
                )
        except Exception as exc:  # noqa: BLE001
            latest_error = str(exc).splitlines()[0][:120]
        # R-142-104 (4): rows that found NO ANSWERING ENDPOINT are split out by recent_events
        # and never scored. NOT APPLICABLE (OK, never FAIL, never "stale") when such a row is
        # FRESH (REVIEW M5: a stopped probe timer still reads stale), no scored row failed, and
        # either the scored rows are absent/stale or every served alias's NEWEST row is
        # unanswered (the owner stopped serving). One alias served and clean beside an
        # unanswered one is the normal OK line plus the disclosure (REVIEW M6). It reads OK
        # (not UNKNOWN) so an alert raised before the rule clears. The wording names both
        # causes (REVIEW M1): the set includes 5xx, which a served engine can also return.
        n_unavailable = int(ev.get("n_total_unavailable", 0) or 0)
        last_unavailable = ev.get("last_unavailable_ts")
        unavailable_age_h = _age_h(last_unavailable, ctx.now)
        newest_all_unavailable = bool(latest) and all(
            r.get("unavailable") is True for r in (latest or {}).values()
        )
        not_applicable = bool(
            n_unavailable
            and not summ["n_failed"]
            and unavailable_age_h is not None
            and unavailable_age_h <= t.embed_canary_stale_h
            and (
                summ["n_total"] == 0
                or age_h is None
                or age_h > t.embed_canary_stale_h
                or newest_all_unavailable
            )
        )
        if not_applicable:
            status, detail = (
                OK,
                f"not applicable — no embed endpoint answered (not served, or a serving error): "
                f"{n_unavailable} canary probe(s) in the last {int(t.embed_canary_window_h)} h "
                f"got no answer (newest {last_unavailable}); an unanswered probe is never a "
                f"FAIL (R-142-104)",
            )
        elif summ["n_total"] == 0 or age_h is None or age_h > t.embed_canary_stale_h:
            status, detail = (
                UNKNOWN,
                (
                    "no canary result in the window — km-embed-probe.timer is the writer"
                    if summ["n_total"] == 0
                    else f"newest canary result {age_h:.1f}h old (stale > {t.embed_canary_stale_h}h)"
                ),
            )
        elif summ["n_failed"] and recovery and recovery.get("recovered"):
            status, detail = (
                WARN,
                f"recovered at {recovery.get('recovered_at')}; {summ['n_failed']} of "
                f"{summ['n_total']} canary probes FAILED in the last "
                f"{int(t.embed_canary_window_h)} h — every served alias completed "
                f"{recovery.get('k')} consecutive clean canary run(s) since (R-131-10)"
                + unserved_recovery_note(recovery),
            )
        elif summ["n_failed"]:
            status, detail = FAIL, f"{summ['n_failed']} of {summ['n_total']} canary probes FAILED"
        else:
            status, detail = OK, f"{summ['n_total']} canary probes, none failed"
        if n_unavailable and not not_applicable:
            detail += (
                f"; no answer: {n_unavailable} canary row(s) found no answering endpoint "
                f"(not served, or a serving error; newest {last_unavailable}) — NOT scored "
                f"(R-142-104)"
            )
        if ev.get("n_total_unserved"):
            where = ", ".join(unserved) or "the other phase's aliases"
            where += f" (phase {phase})" if phase else ""
            detail += (
                f"; out-of-phase: {ev['n_failed_unserved']} of {ev['n_total_unserved']} canary "
                f"row(s) failed on {where} — not served, NOT scored (OI-368)"
            )
        # OI-519 — the SAME reader + formatter as `km status`'s canary line (lockstep): the
        # newest canary row per served alias, rendered into the C2b-miss classification or the
        # passing-but-stale `--stamp-identity` hint. Never changes the status.
        identity: dict[str, Any] = {}
        if latest is None:
            notes = [f"serve-identity notes unavailable ({latest_error})"]
        else:
            try:
                from km.common.embed_health import serve_identity_notes

                notes = serve_identity_notes(latest)
                for model, row in latest.items():
                    d = row.get("detail") or {}
                    chk = d.get("serve_identity_check")
                    identity[model] = {
                        "passed": row.get("passed"),
                        "verdict": chk.get("verdict") if isinstance(chk, dict) else None,
                        "serve_changed": d.get("serve_changed"),
                        "serve_identity_stale": d.get("serve_identity_stale"),
                    }
            except Exception as exc:  # noqa: BLE001 — a failed render costs the notes only
                notes = [f"serve-identity notes unavailable ({str(exc).splitlines()[0][:120]})"]
        if notes:
            detail += "; " + "; ".join(notes)
        detail += scope_note
        results.append(
            CheckResult(
                check_id="embed.canary",
                plane="infra",
                status=status,
                measured={
                    "n_total": summ["n_total"],
                    "n_failed": summ["n_failed"],
                    "age_h": age_h,
                    "by_kind": {k: v["n_failed"] for k, v in (ev.get("by_kind") or {}).items()},
                    # OI-368 — the out-of-phase rows, carried in the snapshot so a reader can
                    # always see what the scope excluded.
                    "n_total_unserved": ev.get("n_total_unserved", 0),
                    "n_failed_unserved": ev.get("n_failed_unserved", 0),
                    # R-142-104 — canary rows that got no answer (not served, or a serving error;
                    # never scored), and whether the reading is "not applicable".
                    "n_total_unavailable": n_unavailable,
                    "last_unavailable_ts": (
                        last_unavailable.isoformat()
                        if isinstance(last_unavailable, _dt.datetime)
                        else last_unavailable
                    ),
                    "not_applicable": not_applicable,
                    # …and WHAT the scope resolved to, so the snapshot can be audited later.
                    "phase": phase,
                    "unserved_models": list(unserved),
                    # OI-519 — the newest canary row's serve-identity reading per served alias.
                    "serve_identity": identity,
                    # R-131-10 — the recovered-state reading (None when no scored failure is
                    # in the window or the phase scope did not resolve).
                    "recovery": _recovery_measured(recovery),
                },
                evidence="km.embed_probe (persisted; kinds=CANARY_REPORTED_KINDS per OI-185; "
                "canary rows scored on the aliases the resolved [system].phase serves, inline "
                "rows always scored, per OI-368; FAIL only while the latest probes fail, WARN "
                "once every served alias completed K consecutive clean canary runs since, per "
                "R-131-10, or (takedown-only failures) its newest row got no answer; canary rows that got no answer (not served, or a serving error) are "
                "disclosed and never scored, per R-142-104) — READ, not re-probed",
                undo_hint="worker_restart" if status == FAIL else None,
                detail=detail,
            )
        )

    # --- host probe: the dispatcher tally verifier's own audit rows ---------------------
    try:
        row = ctx.conn.execute(_HOST_PROBE_SQL).mappings().first()
    except Exception as exc:  # noqa: BLE001
        row = None
        probe_error = str(exc).splitlines()[0][:200]
    else:
        probe_error = ""
    age_h = _age_h(row["ts"], ctx.now) if row else None
    if row is None or age_h is None or age_h > t.host_probe_stale_h:
        results.append(
            CheckResult(
                check_id="host.probe",
                plane="infra",
                status=UNKNOWN,
                measured={"age_h": age_h, "error": probe_error},
                evidence="km.audit_log action='host_probe.run' (newest row) — READ, not re-probed",
                detail=(
                    "no host_probe.run row — km-host-probe.timer is the writer"
                    if row is None
                    else f"newest host probe {age_h:.1f}h old (stale > {t.host_probe_stale_h}h)"
                ),
            )
        )
    elif (row["ref"] or {}).get("host_reads") == "off":
        # OI-1320 (R-147-263): the verifier ran and read nothing because engine host reads are off by setting — a
        # stated posture, not a fault; the detail says so (never silent).
        results.append(
            CheckResult(
                check_id="host.probe",
                plane="infra",
                status=OK,
                measured={"age_h": age_h, "engines": 0, "host_reads": "off"},
                evidence="km.audit_log action='host_probe.run' (newest row) — READ, not re-probed",
                detail="engine host reads are off ([models].engine_reads): the tally is not verified against engines",
            )
        )
    else:
        engines = dict((row["ref"] or {}).get("engines") or {})
        breaches = {
            alias: {
                "running": agg.get("running"),
                "cap": agg.get("cap"),
                "over_cap": bool(agg.get("over_cap")),
                "sustained": bool(agg.get("sustained")),
            }
            for alias, agg in engines.items()
            if agg.get("over_cap") or agg.get("sustained")
        }
        results.append(
            CheckResult(
                check_id="host.probe",
                plane="infra",
                status=WARN if breaches else OK,
                measured={"age_h": age_h, "engines": len(engines), "breaches": breaches},
                evidence="km.audit_log action='host_probe.run' (newest row) — READ, not re-probed",
                undo_hint="worker_restart" if breaches else None,
                detail=(
                    f"{len(engines)} engine(s) within cap"
                    if not breaches
                    else "over cap / sustained waiting: " + ", ".join(sorted(breaches))
                ),
            )
        )

    # --- backups: POSTURE + dump freshness ONLY (design §5 delta 8) --------------------
    results.append(_backup_check(ctx))

    # --- migrations ledger + schema fingerprint ---------------------------------------
    results.append(_migrations_check(ctx))
    return results


def _backup_check(ctx: HealthContext) -> CheckResult:
    """``backup.offhost`` — the persisted surface only.

    Design §5 delta 8, said plainly in the evidence field so nobody reads more into a green
    line than it carries: this verifies the off-host TARGET is configured and that the dump
    series is fresh and hole-free. Whether last night's copy actually LANDED on the target
    lives in the nightly journal, which is out of v1's reach.

    The posture itself is computed by ``km.cli.main._backup_posture`` — the same function
    `km status` renders — imported lazily so `km.health` stays importable on its own.
    """
    import os

    from km.common.config import DEFAULT_ENV_FILE, _parse_env_file

    try:
        from km.cli.main import _DEFAULT_DUMPS_DIR, _backup_posture
        from km.cli.main import OK as _CLI_OK

        env_file = _parse_env_file(DEFAULT_ENV_FILE)
        raw_dir = os.environ.get("KM_BACKUP_DIR")
        dumps = Path(raw_dir) / "dumps" if raw_dir else _DEFAULT_DUMPS_DIR
        posture, detail = _backup_posture(env_file, os.environ, backup_dir=dumps)
        # `km status`'s OK marker is PADDED ("OK  "); compare against the constant, never the
        # literal, or every backup line silently renders WARN.
        posture_ok = posture == _CLI_OK
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            check_id="backup.offhost",
            plane="infra",
            status=UNKNOWN,
            measured={"error": str(exc).splitlines()[0][:200]},
            evidence="km.cli.main._backup_posture (unavailable)",
            detail="backup posture unreadable",
        )
    return CheckResult(
        check_id="backup.offhost",
        plane="infra",
        # `km status` renders this WARN-or-OK; the health engine keeps that severity split —
        # an accepted local-only posture must not turn a run red.
        status=OK if posture_ok else WARN,
        measured={"posture": detail},
        evidence="KM_BACKUP_HOST + the dump-*.fc series under the backup dir (POSTURE AND "
        "FRESHNESS ONLY — whether the off-host copy landed lives in the nightly journal, "
        "which v1 does not read)",
        undo_hint=None,
        detail=detail,
    )


def _migrations_check(ctx: HealthContext) -> CheckResult:
    """``migrations.ledger`` — OI-115's two detectors, reusing ``km.common.schema_check``.

    BEHIND the repo (a missing ledger row or a missing schema object) is FAIL: that is the
    direction that breaks stage transactions. AHEAD is WARN — invariant 7 explicitly permits
    housekeeping additions.
    """
    from km.common.schema_check import (
        fingerprint_diff,
        ledger_drift,
        ledger_versions,
        live_schema_lines,
        load_expected_schema,
        migration_files,
        migrations_dir,
        migrations_sha256,
    )

    try:
        mdir = migrations_dir()
        files = migration_files(mdir)
        drift = ledger_drift(files, ledger_versions(ctx.conn))
        measured: dict[str, Any] = {
            "files": len(files),
            "recorded": len(files) - len(drift.missing),
            "missing": list(drift.missing),
            "unknown": list(drift.unknown),
        }
        golden = mdir / "expected-schema.txt"
        fp_note = "golden absent"
        if golden.exists():
            header, body = load_expected_schema(golden)
            if header.get("migrations_sha256") != migrations_sha256(mdir):
                fp_note = "golden STALE (migrations changed since it was generated)"
            else:
                fpd = fingerprint_diff(body, live_schema_lines(ctx.conn))
                measured["schema_missing"] = list(fpd.missing)[:10]
                measured["schema_extra"] = list(fpd.extra)[:10]
                fp_note = "schema matches expected-schema.txt" if fpd.ok else "schema DIFFERS"
        measured["fingerprint"] = fp_note
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            check_id="migrations.ledger",
            plane="infra",
            status=UNKNOWN,
            measured={"error": str(exc).splitlines()[0][:200]},
            evidence="km.common.schema_check (unavailable)",
            detail="migration health unreadable",
        )

    behind = bool(measured["missing"]) or bool(measured.get("schema_missing"))
    ahead = bool(measured["unknown"]) or bool(measured.get("schema_extra"))
    status = (
        FAIL if behind else (WARN if (ahead or "STALE" in fp_note or "absent" in fp_note) else OK)
    )
    return CheckResult(
        check_id="migrations.ledger",
        plane="infra",
        status=status,
        measured=measured,
        evidence="km.common.schema_check — migrations/ vs km.schema_migrations AND the live "
        "schema vs migrations/expected-schema.txt (the OI-115 pair `km status` runs)",
        undo_hint=None,
        detail=(
            f"{measured['recorded']}/{measured['files']} recorded, {fp_note}"
            + (f" — MISSING: {', '.join(measured['missing'])}" if measured["missing"] else "")
        ),
    )
