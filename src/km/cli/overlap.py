"""OI-1250 F-A operator commands under ``km claims`` (session 147, D-2375). Counts and ids only (LANE.09).

* ``km claims overlap-admitted`` -- list every claim the overlap admission let in (the stamp
  ``chunk_extractions.payload.claims[].overlap_admit``); ``--remove --apply`` removes them in one audited act per
  document (:func:`km.claims.overlap_admit.run_removal`; refused while ``[extraction].overlap_admit`` is on).
* ``km claims overlap-backfill`` -- the model-free backfill from each document's current claim capture
  (:func:`km.claims.overlap_backfill.run_backfill`); dry run by default; names what each written document then needs
  and runs none.
* ``km claims capture-check`` -- the post-ingest check (REVIEW-OI1250-r0 m-1): every extracted document's capture is
  written, error-free, intact and complete; exit 1 when any document fails.

All logic lives in the two modules; this one reads the lever, prints and maps a refusal to an exit code.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import click


def _ext() -> dict:
    """The ``[extraction]`` table of km.toml (a seam for tests)."""
    from km.common.config import load_config

    ext = load_config().toml.get("extraction") or {}
    return dict(ext) if isinstance(ext, dict) else {}


def _check_doc_id(doc_id: str | None) -> None:
    if doc_id is not None:
        try:
            uuid.UUID(doc_id)
        except ValueError as exc:
            raise click.ClickException(f"--doc-id {doc_id!r} is not a uuid") from exc


@click.command("overlap-admitted")
@click.option(
    "--remove", "do_remove", is_flag=True, help="remove the admitted claims (with --apply)"
)
@click.option(
    "--apply", "do_apply", is_flag=True, help="WRITE. Without it this is a dry run (READ ONLY)."
)
@click.option("--actor", default="owner", show_default=True, help="audit actor")
@click.option("--reason", "why", default="", help="why (recorded on every audit row)")
@click.option("--doc-id", default=None, help="limit to one document")
@click.option("--statement-timeout", default="120s", show_default=True)
def overlap_admitted(
    do_remove: bool,
    do_apply: bool,
    actor: str,
    why: str,
    doc_id: str | None,
    statement_timeout: str,
) -> None:
    """OI-1250 F-A: list (and remove) the claims the overlap admission let in.

    \b
    Dry run (default; READ ONLY): the stamped staged claims by document, how many km.claims holds, by origin
        (extract / backfill), and the documents whose pipeline is in flight.
    --remove --apply: per document, ONE transaction: the minted claims torn down at claim scope (tensions flagged
        needs_reeval, never deleted; inbound human supersessions filed as orphan review items; clusters recomputed;
        page regen), every stamped staged record moved out of payload.claims (so a re-resolve never re-mints it),
        contradict requeued, one 'claim.overlap_admit_remove' audit row. A document whose jobs are queued / running is
        REFUSED (exit 3 after the rest). REFUSED outright while [extraction].overlap_admit is on (a re-extract would
        admit them again: switch it off first, owner act) and without --reason.
    """
    from km.claims import overlap_admit as oa
    from km.common.db import get_engine

    _check_doc_id(doc_id)
    if do_apply and not do_remove:
        raise click.ClickException("--apply needs --remove (the list itself never writes)")
    lever_on = oa.enabled(_ext())
    try:
        rep = oa.run_removal(
            get_engine(),
            apply=do_apply,
            actor=actor,
            reason=why,
            lever_on=lever_on,
            doc_id=doc_id,
            statement_timeout=statement_timeout,
        )
    except oa.OverlapAdmitRefused as exc:
        raise click.ClickException(str(exc)) from exc
    vias: dict[str, int] = {}
    for d in rep.by_doc:
        for k, v in d.vias.items():
            vias[k] = vias.get(k, 0) + v
    click.echo(
        f"mode                  : {'remove ' if do_remove else ''}({'APPLY' if do_apply else 'dry-run'})"
    )
    click.echo(f"[extraction].{oa.LEVER_KEY}: {'on' if lever_on else 'off'}")
    click.echo(f"documents with admitted claims: {len(rep.by_doc)}")
    click.echo(f"admitted claims (staged)      : {rep.stamped} {json.dumps(vias, sort_keys=True)}")
    click.echo(f"  minted in km.claims         : {sum(len(d.minted) for d in rep.by_doc)}")
    click.echo(f"  documents in flight         : {sum(1 for d in rep.by_doc if d.jobs_in_flight)}")
    if not do_apply:
        return
    click.echo(f"applied documents     : {rep.documents_applied}")
    click.echo(f"claims removed        : {rep.claims_removed}")
    click.echo(f"staged records moved  : {rep.payload_records_withdrawn}")
    click.echo(f"pointers orphaned     : {rep.pointers_orphaned}")
    click.echo(f"contradict jobs       : {rep.contradict_jobs}")
    if rep.refused_documents:
        click.echo(
            f"REFUSED documents     : {len(rep.refused_documents)} (pipeline in flight): "
            + ", ".join(rep.refused_documents[:10])
        )
        sys.exit(3)


@click.command("overlap-backfill")
@click.option(
    "--apply", "do_apply", is_flag=True, help="WRITE. Without it this is a dry run (READ ONLY)."
)
@click.option("--actor", default="owner", show_default=True, help="audit actor")
@click.option("--reason", "why", default="", help="why (recorded on every audit row)")
@click.option("--doc-id", default=None, help="limit to one document")
@click.option(
    "--limit", default=1_000_000, show_default=True, type=int, help="documents read at most"
)
@click.option(
    "--derived-dir",
    default=None,
    type=click.Path(file_okay=False),
    help="the canon root (default: km.toml [paths].derived)",
)
@click.option(
    "--needs",
    "show_needs",
    is_flag=True,
    help="print each written-to document's next stages as JSON",
)
@click.option("--statement-timeout", default="120s", show_default=True)
def overlap_backfill(
    do_apply: bool,
    actor: str,
    why: str,
    doc_id: str | None,
    limit: int,
    derived_dir: str | None,
    show_needs: bool,
    statement_timeout: str,
) -> None:
    """OI-1250 F-A: admit, from each document's CURRENT claim capture, the overlap-dropped facts whose value the
    document stores nowhere. Model-free.

    \b
    Dry run (default; READ ONLY): per status counts (ok / nothing_held / already / refused:<reason>), the held,
    admitted and not-admitted (by reason) totals. A document is refused when its capture is missing, errored, of another
    sha or run, incomplete, not claimcapture.v2, or no longer exact on canon / the chunking (nothing is written for it).
    --apply: per ok document, ONE transaction: the admitted claims (stamped via=backfill) into their chunk's
        payload.claims, the rest into payload.overlap_held, documents.meta.extract_overlap_admit, one
        'claim.overlap_admit_backfill' audit row. REFUSED while [extraction].overlap_admit is off and without --reason;
        a document in flight or whose staged payloads moved is skipped (exit 3 after the rest).
    It RUNS NO downstream stage: each written document then needs resolve over its touched chunks (with the capture's
    run), relate, contradict and the page regen (--needs prints them).
    """
    from km.claims import overlap_admit as oa
    from km.claims import overlap_backfill as ob
    from km.common.config import load_config
    from km.common.db import get_engine

    _check_doc_id(doc_id)
    cfg = load_config()
    root = Path(derived_dir) if derived_dir else Path(cfg.paths["derived"])
    try:
        rep = ob.run_backfill(
            get_engine(),
            derived_dir=root,
            ext=_ext(),
            apply=do_apply,
            actor=actor,
            reason=why,
            doc_id=doc_id,
            limit=limit,
            statement_timeout=statement_timeout,
        )
    except oa.OverlapAdmitRefused as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"mode                 : {'APPLY' if do_apply else 'dry-run'}")
    click.echo(f"[extraction].{oa.LEVER_KEY}: {'on' if rep.lever_on else 'off'}")
    click.echo(f"documents read       : {len(rep.plans)}")
    for k, v in rep.by_status().items():
        click.echo(f"  {k:<40} {v}")
    click.echo(f"totals               : {json.dumps(rep.totals(), sort_keys=True)}")
    needs = rep.needs()
    click.echo(
        f"documents with an admission: {len(needs)} (each then needs {', '.join(ob.DOWNSTREAM)})"
    )
    if show_needs:
        for n in needs:
            click.echo(json.dumps(n, sort_keys=True))
    if not do_apply:
        return
    click.echo(f"documents written    : {rep.documents_written}")
    click.echo(f"claims admitted      : {rep.claims_admitted_written}")
    if rep.refused_at_write:
        click.echo(
            f"REFUSED at write     : {len(rep.refused_at_write)}: "
            + ", ".join(rep.refused_at_write[:10])
        )
        sys.exit(3)


@click.command("capture-check")
@click.option("--doc-id", default=None, help="limit to one document")
@click.option(
    "--show", default=10, show_default=True, type=int, help="failing document ids shown per reason"
)
@click.option("--statement-timeout", default="120s", show_default=True)
def capture_check(doc_id: str | None, show: int, statement_timeout: str) -> None:
    """OI-1250 m-1 (ii): READ ONLY. Every document with a staged extraction: documents.meta.extract_capture names a path,
    its error is null, the file exists with the recorded sha256 and is complete against the meta. Prints the counts of
    documents failing by reason; exit 1 when any fails."""
    from km.claims import overlap_backfill as ob
    from km.common.db import get_engine

    _check_doc_id(doc_id)
    out = ob.check_captures(get_engine(), doc_id=doc_id, statement_timeout=statement_timeout)
    click.echo(f"documents extracted  : {out.documents}")
    click.echo(f"capture ok           : {out.ok}")
    click.echo(f"capture failing      : {out.n_failing}")
    for reason in sorted(out.failing):
        ids = out.failing_docs[reason]
        click.echo(f"  {reason:<28} {out.failing[reason]}  {' '.join(ids[:show])}")
    if out.n_failing:
        sys.exit(1)
