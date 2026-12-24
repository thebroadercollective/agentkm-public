"""`km serve-arrangement set|show|open-sitting` and `km dispatch reload` — post-ING-1 (A), owner R-142-98.

The owner's STATED serve (``--max-num-seqs`` per engine) is the cap source for the seq-capped engines
(``km.dispatch.arrangement``). Changing a cap is THREE acts, none of them a commit or a gate (R-142-98, R-142-102 (4)):

  1. ``km serve-arrangement set --alias A [--alias B] --max-num-seqs N --source "<owner words / ruling id>"
     --reason "<why>" [--sitting-file <run-root>/SITTING.json]`` — ONE ``serve.arrangement`` audit row, the old record
     archived, an atomic write, each alias's identity TAKEN FROM THE OWNER'S STATEMENT (the endpoint -> model record,
     OI-1320; no engine is read) and stored as the staleness baseline; the model record is never written here.
     Prints old -> new per alias.
  2. ``km dispatch reload --expect-alias A[,B]`` — a DRY-RUN reload first; refuses (rc 3, nothing applied) unless the
     would-apply set is exactly the cap fields of the named aliases (a pending gpu/url/direct/floors change — direct is
     the gateway bypass — or a restart-only drift is reported and refused as a routine act, REREVIEW m4); then the
     real reload; then the running caps from /status.
  3. read /status (cap, cap_source, arrangement_stated_at, cap_stale) — ``km serve-arrangement show`` prints it.

Workers need no restart: they hold no cap. ``open-sitting`` writes the sitting stamp (SITTING.json) a sitting's S0
opens and ``set --sitting-file`` / the acceptance PRE read.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import click

from km.common import modelmap as mm
from km.common.config import load_config
from km.dispatch import arrangement as darr
from km.dispatch import statements

AUDIT_ACTION = statements.CAP_AUDIT_ACTION


def _arrangement_audit(ref: Mapping[str, Any]) -> AbstractContextManager[Mapping[str, Any]]:
    """The act's ONE audit row (km.dispatch.statements.arrangement_audit) under this command's actor. A TEST SEAM
    (monkeypatched)."""
    return statements.arrangement_audit(ref, actor=_actor())


def _actor() -> str:
    return f"cli:{os.environ.get('USER', 'admin')}"


#: The identity a cap is stated for (the owner's statement; no engine host and no gateway is read). A TEST SEAM.
_read_identity_or_reason = statements.stated_identity_or_reason


def _identity_view(cfg, alias: str, e: darr.ArrangementEntry) -> dict[str, Any]:
    """The cap entry judged against the owner's MODEL statement (OI-1320 follow-up, lane s147-hostreads2; R-147-263 /
    R-147-264): ``{"verdict", "note", "root", "max_model_len", "stated_at"}`` — root / window / time are the
    STATEMENT's (the endpoint -> model record), never an engine read; a legacy entry's stored engine address and
    ``identity_unread`` text are never shown. NO engine host and no gateway is read."""
    if alias not in mm.endpoint_set(cfg):
        return {
            "verdict": darr.VERDICT_NOT_AN_ENDPOINT,
            "note": (
                f"{alias} is not an endpoint of either phase in km.toml: a leftover record entry — no cap is applied "
                "and there is no model to state"
            ),
            "root": None,
            "max_model_len": None,
            "stated_at": None,
        }
    stated = darr.stated_cap_identity(alias, cfg)
    verdict, note = darr.stated_identity_verdict(alias, e, stated)
    return {
        "verdict": verdict,
        "note": note,
        "root": stated["weights"][0] if stated else None,
        "max_model_len": stated.get("max_model_len") if stated else None,
        "stated_at": stated.get("at") if stated else None,
    }


def _record_json(cfg, alias: str, e: darr.ArrangementEntry) -> dict[str, Any]:
    """One alias's ``show --json`` record row. ``identity_status`` / ``identity_note`` are the verdict against the
    owner's statement (:func:`_identity_view`); ``identity`` is the record's own field WITHOUT a legacy ``engine``
    address (an artefact of the retired engine read, R-147-263)."""
    view = _identity_view(cfg, alias, e)
    ident = (
        {k: v for k, v in e.identity.items() if k != "engine"} if e.identity is not None else None
    )
    return {
        "max_num_seqs": e.max_num_seqs,
        "stated_at": e.stated_at,
        "source": e.source,
        "sitting": e.sitting,
        "sitting_kind": e.sitting_kind,
        "identity": ident,
        "identity_status": view["verdict"],
        "identity_note": view["note"],
        "stated_model": view["root"],
        "stated_model_at": view["stated_at"],
    }


def _dispatch_root(cfg) -> str | None:
    from km.dispatch.client import control_root

    url = cfg.dispatch_url or os.environ.get("KM_DISPATCH_URL")
    return control_root(url) if url else None


@click.group("serve-arrangement")
def serve_arrangement() -> None:
    """The owner's stated serve (max-num-seqs per engine) — the cap source for seq-capped engines (R-142-98)."""


@serve_arrangement.command("set")
@click.option("--alias", "aliases", multiple=True, required=True, help="Engine alias (repeatable).")
@click.option(
    "--max-num-seqs",
    type=int,
    required=True,
    help="The owner's stated --max-num-seqs for the alias(es).",
)
@click.option("--source", required=True, help="The owner's words or the ruling id, AS GIVEN.")
@click.option("--reason", required=True, help="Why the record changes (audited).")
@click.option(
    "--sitting-file",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="<run-root>/SITTING.json: stamps the entry with this sitting's id (the sitting gate reads it).",
)
@click.option(
    "--owner-confirmed-out-of-range",
    "owner_ruling",
    default=None,
    help=f"A ruling id allowing --max-num-seqs above {darr.MAX_NUM_SEQS_SANITY} "
    "(a typo guard, not a ruled ceiling).",
)
@click.option("--gpu", default=None, help="Optional: the GPU the owner named (report text).")
@click.option("--host", default=None, help="Optional: the host the owner named (report text).")
def set_cmd(
    aliases: tuple[str, ...],
    max_num_seqs: int,
    source: str,
    reason: str,
    sitting_file: Path | None,
    owner_ruling: str | None,
    gpu: str | None,
    host: str | None,
) -> None:
    """Record the owner's stated max-num-seqs for one or more engines (audited; the old record archived)."""
    cfg = load_config()
    try:
        done = statements.state_cap(
            cfg,
            aliases,
            max_num_seqs=max_num_seqs,
            source=source,
            reason=reason,
            actor=_actor(),
            owner_ruling=owner_ruling,
            sitting=darr.read_sitting(sitting_file) if sitting_file is not None else None,
            gpu=gpu,
            host=host,
            identity_of=_read_identity_or_reason,
            audit=_arrangement_audit,
        )
    except (darr.ArrangementError, mm.ModelMapError) as exc:
        raise click.ClickException(f"REFUSED: {exc}") from exc
    known = done.capabilities
    for alias in done.old:
        why, lacks = done.unread.get(alias), done.incomplete.get(alias)
        if why is not None:
            click.echo(
                f"WARN {alias}: model NOT STATED at write ({why}) — cap_stale will read 'unread' (a sitting refuses); "
                "restate the cap once the model is stated"
            )
        elif lacks is not None:
            click.echo(f"WARN {alias}: identity INCOMPLETE at write ({lacks})")
        click.echo(
            f"{alias}: max_num_seqs {done.old[alias]} -> {done.max_num_seqs} ({known[alias]})"
        )
    if done.notice:
        click.echo(f"NOTICE {done.notice}")
    if any(known[a] not in darr.SEQ_CAPPED_CAPABILITIES for a in done.old):
        click.echo(
            "NOTE: an alias outside the seq-capped set keeps its ruled km.toml cap "
            "(decide/verify take min(ruled, stated); embedders and the reranker ignore the record)"
        )
    click.echo(
        f"written {done.path} (archived {done.archived or 'none'}); audit_id={done.audit_id} db={done.database}"
    )
    # OI-1320 (R-147-264; REVIEW-STATED-MODEL-WORDING-r0 M2): a cap act never writes the endpoint -> model record. The
    # model is written only by the owner's statement (`km models state`); the cap's identity above was TAKEN from it.
    click.echo("model map: not written (the model is stated only by `km models state`, R-147-264)")
    click.echo("NEXT: km dispatch reload --expect-alias " + ",".join(aliases))


@serve_arrangement.command("show")
@click.option(
    "--json", "as_json", is_flag=True, help="Print the record and the running caps as JSON."
)
def show_cmd(as_json: bool) -> None:
    """The record, and the RUNNING dispatcher's caps per engine (cap, cap_source, stated_at, cap_stale)."""
    from km.dispatch.status import fetch_status

    cfg = load_config()
    try:
        path = darr.arrangement_path(cfg.toml)
        arr = darr.load_arrangement(path)
        err = None
    except darr.ArrangementError as exc:
        path, arr, err = None, None, str(exc)
    root = _dispatch_root(cfg)
    snap = fetch_status(root) if root else None
    running = {
        n: {
            k: e.get(k)
            for k in ("cap", "cap_source", "arrangement_stated_at", "cap_stale", "cap_note")
        }
        for n, e in ((snap or {}).get("engines") or {}).items()
    }
    if as_json:
        click.echo(
            json.dumps(
                {
                    "path": str(path) if path else None,
                    "error": err,
                    "record": {
                        a: _record_json(cfg, a, e) for a, e in (arr.engines.items() if arr else [])
                    },
                    "running": running if snap else None,
                },
                indent=1,
                sort_keys=True,
                default=str,
            )
        )
        return
    click.echo(
        f"record: {path} " + ("MALFORMED: " + err if err else ("(missing)" if arr is None else ""))
    )
    for a, e in sorted(arr.engines.items() if arr else []):
        click.echo(
            f"  {a}: max_num_seqs={e.max_num_seqs} stated_at={e.stated_at} sitting={e.sitting} "
            f"({e.sitting_kind}) source={e.source!r}"
        )
        # OI-1320 follow-up (lane s147-hostreads2): the cap against the owner's MODEL statement; no engine address.
        view = _identity_view(cfg, a, e)
        if view["verdict"] == darr.VERDICT_STATED:
            click.echo(
                f"  {a}: identity=stated root={view['root']} max_model_len={view['max_model_len']} "
                f"(the model statement of {view['stated_at']}, R-147-264)"
            )
        else:
            label = {
                darr.VERDICT_NOT_STATED: "NOT STATED",
                darr.VERDICT_NOT_AN_ENDPOINT: "NOT AN ENDPOINT",
            }.get(view["verdict"], view["verdict"].upper())
            click.echo(f"  {a}: identity={label} ({view['note']})")
    if snap is None:
        click.echo("running: km-dispatch /status unread")
        return
    click.echo(f"running ({snap.get('phase')}/{snap.get('mode')}):")
    for n, r in sorted(running.items()):
        click.echo(
            f"  {n}: cap={r['cap']} cap_source={r['cap_source']} stated_at={r['arrangement_stated_at']} "
            f"cap_stale={r['cap_stale']}" + (f" NOTE {r['cap_note']}" if r.get("cap_note") else "")
        )


@serve_arrangement.command("open-sitting")
@click.option(
    "--out",
    type=click.Path(path_type=Path, dir_okay=False),
    required=True,
    help="<run-root>/SITTING.json",
)
@click.option("--kind", type=click.Choice(darr.SITTING_KINDS), default="sitting", show_default=True)
def open_sitting_cmd(out: Path, kind: str) -> None:
    """Write the sitting stamp (refuses if it exists): {sitting_id, opened_at, kind}. A live rehearsal opens its own
    (kind=rehearsal) on its throwaway root; the real sitting's PRE refuses a rehearsal's statement."""
    if out.exists():
        raise click.ClickException(f"REFUSED: {out} exists (a sitting opens once)")
    doc = darr.new_sitting(kind)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "x", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    click.echo(f"{doc['kind']} {doc['sitting_id']} opened_at={doc['opened_at']} -> {out}")


# ---------------------------------------------------------------------------------------------------------------------
# km dispatch reload
# ---------------------------------------------------------------------------------------------------------------------


def expect_alias_problems(answer: dict, aliases: set[str]) -> list[str]:
    """Why a DRY-RUN reload answer is not a routine cap restatement of ``aliases`` (``[]`` = it is). PURE."""
    from km.dispatch.config import CAP_FIELDS

    out: list[str] = [f"restart-only drift: {r}" for r in (answer.get("refused") or [])]
    for name, delta in sorted((answer.get("would_apply") or {}).items()):
        if name not in aliases:
            out.append(f"{name}: a pending change on an alias not named ({sorted(delta)})")
            continue
        other = sorted(set(delta) - CAP_FIELDS)
        if other:
            out.append(
                f"{name}: pending non-cap change(s) {other} (gpu/url/direct/floors are not a routine act)"
            )
    return out


def _post(url: str, *, params: dict | None = None) -> tuple[int, dict]:
    """POST and decode. A TEST SEAM."""
    import httpx

    r = httpx.post(url, params=params, timeout=30.0)
    try:
        body = r.json()
    except ValueError:
        body = {"error": r.text[:300]}
    return r.status_code, body if isinstance(body, dict) else {"body": body}


def reload_cmd_impl(root: str, expect: set[str] | None) -> int:
    """The reload act. rc 0 applied (or nothing pending), 3 refused before anything was applied, 4 the reload
    itself refused (400/409) or applied something other than the dry run said."""
    from km.dispatch.status import fetch_status

    url = root.rstrip("/") + "/reload"
    if expect is not None:
        code, dry = _post(url, params={"dry_run": "true"})
        if code != 200 or not dry.get("dry_run"):
            click.echo(f"REFUSED: the dry-run reload answered {code}: {dry}")
            return 3
        probs = expect_alias_problems(dry, expect)
        if probs:
            for p in probs:
                click.echo(f"REFUSED: {p}")
            click.echo("nothing was applied (the dry run decides BEFORE the reload)")
            return 3
        if not dry.get("would_apply"):
            click.echo(
                f"no change pending for {sorted(expect)} (already applied?) — nothing to reload"
            )
            return 0
        would = dry["would_apply"]
    else:
        would = None
    code, body = _post(url)
    click.echo(f"reload -> {code}: {json.dumps(body, sort_keys=True, default=str)}")
    if code != 200 or not body.get("reloaded"):
        return 4
    if would is not None and body.get("applied") != would:
        click.echo(
            "STOP: the applied set differs from the dry run's (the file changed in between) — read /status"
        )
        return 4
    snap = fetch_status(root)
    for n, e in sorted(((snap or {}).get("engines") or {}).items()):
        if expect is None or n in expect:
            click.echo(
                f"  {n}: cap={e.get('cap')} cap_source={e.get('cap_source')} "
                f"stated_at={e.get('arrangement_stated_at')} cap_stale={e.get('cap_stale')}"
            )
    return 0


@click.command("reload")
@click.option(
    "--expect-alias",
    "expect",
    default=None,
    help="Comma list: refuse (nothing applied) unless the pending change is exactly the cap of these aliases.",
)
def dispatch_reload(expect: str | None) -> None:
    """POST km-dispatch /reload (OI-590) — the operator act after `km serve-arrangement set`. Never automatic."""
    cfg = load_config()
    root = _dispatch_root(cfg)
    if not root:
        raise click.ClickException("KM_DISPATCH_URL is not configured")
    names = {a.strip() for a in expect.split(",") if a.strip()} if expect else None
    raise SystemExit(reload_cmd_impl(root, names))
