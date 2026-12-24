"""``km claims release-relations`` (OI-1394): bring back relations the check holds. The act: km.claims.relation_release.
Counts and ids only (LANE.09)."""

from __future__ import annotations

import sys
import uuid

import click

_KINDS = ("part_of", "instance_of", "uses", "implements", "conforms_to")
_ANSWERS = ("other way", "another relation", "one thing", "only together", "unread")


@click.command("release-relations")
@click.option("--all", "everything", is_flag=True, help="every held relation, whatever its kind")
@click.option("--kind", "kinds", multiple=True, type=click.Choice(_KINDS), help="only this kind (may be repeated)")  # fmt: skip
@click.option("--answer", "answers", multiple=True, type=click.Choice(_ANSWERS), help="only what the check answered so (may be repeated); default: every answer that holds")  # fmt: skip
@click.option("--doc-id", default=None, help="limit to one document")
@click.option("--apply", "do_apply", is_flag=True, help="WRITE. Without it this is a dry run (READ ONLY).")  # fmt: skip
@click.option("--actor", default="owner", show_default=True, help="audit actor")
@click.option("--reason", "why", default="", help="why (stands in every audit row)")
@click.option("--statement-timeout", default="120s", show_default=True)
def release_relations(everything: bool, kinds: tuple[str, ...], answers: tuple[str, ...], doc_id: str | None, do_apply: bool, actor: str, why: str, statement_timeout: str) -> None:  # fmt: skip
    """OI-1394: store relations that the relation check holds ([extraction].relation_check).

    \b
    Say which: --all, or --kind uses --kind conforms_to.
    Dry run (default; READ ONLY): how many are held, by kind and answer.
    --apply: a document at a time, the chosen ones are marked as released (their answer stays), one
        'relation.check_release' audit row is written, and `relate` is queued, which stores them. No model call checks
        them again. A document with a job queued or running is REFUSED (exit 3 after the rest): run it again later.
    A new extraction of a document asks again and holds again.
    """
    from km.claims.relation_release import release
    from km.common.db import get_engine

    if everything == bool(kinds):
        raise click.ClickException("say which relations: --all, or --kind one or more times")
    if doc_id is not None:
        try:
            uuid.UUID(doc_id)
        except ValueError as exc:
            raise click.ClickException(f"--doc-id {doc_id!r} is not a uuid") from exc
    try:
        rep = release(get_engine(), kinds=kinds, answers=answers, doc_id=doc_id, apply=do_apply, actor=actor, reason=why, statement_timeout=statement_timeout)  # fmt: skip
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"held relations chosen: {rep.chosen.total()} in {rep.documents} document(s) ({'APPLY' if do_apply else 'dry run'})")  # fmt: skip
    for (kind, answer), n in sorted(rep.chosen.items()):
        click.echo(f"  {kind:<12} {answer:<17} {n}")
    if not do_apply:
        return
    click.echo(f"released             : {rep.released} in {rep.documents_done} document(s); relate queued for each")  # fmt: skip
    if rep.refused:
        click.echo(f"REFUSED documents    : {len(rep.refused)} (a job is queued or running): " + ", ".join(rep.refused[:10]))  # fmt: skip
        sys.exit(3)
