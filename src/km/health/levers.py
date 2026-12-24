"""E7 / OI-238 §1.3 — the static undo-lever table.

D-IMPL-200 ruling 5 has two halves and this file is the second one: detectors NOTIFY the
administrator, and *the admin must have the information and the tools to undo damage done
before the decision*. An alert that says "this went wrong" and stops there satisfies half a
ruling.

**These are DOCUMENTED COMMANDS, not actions.** Nothing in this module executes anything, and
nothing may grow the ability to: the design is explicit that the UI renders levers as
copy-paste commands, never as buttons — "the admin decides; we do not build one-click
destruction". Acting stays a deliberate step in the terminal for v1.

Every command below is a surface that EXISTS today, and where one does not exist the entry
says so rather than inventing a plausible-looking one. That rule cost ``force_accept_republish``
its command until session 74: the quarantine force-accept path was a library function with no
CLI, so the lever named the module rather than a command that would fail when pasted (OI-251).
The owner funded the surface (D-IMPL-240 §A12) and ``km ingest force-accept`` now exists, so the
entry names it — and ``tests/integration/test_ingest_force_accept_cli.py`` PASTES that rendered
string into the CLI, which makes "the table names a runnable command" a machine-checked property
of this file rather than a prose promise about it.

**Deploying a change to this table needs a ``km-api`` restart.** ``km.api.health`` imports
``levers`` at module import time and resolves ``undo_hint`` -> ``Lever`` out of the mapping the
process loaded at start-up, so a new or edited entry is invisible to ``GET /health`` until the
service is restarted (``sudo systemctl restart km-api.service``). The same is true of the
workers that write the alerts, but only the API renders levers, so the API is the one that
must be bounced (CLAUDE.md: "workers execute the code they LOADED").
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, fields
from types import MappingProxyType

__all__ = ["LEVERS", "Lever", "for_hint", "get"]

log = logging.getLogger(__name__)

#: DEP.07's restart (OI-1393): the services first, the workers once the dispatcher answers
_RESTART_SCRIPT = (
    "/home/user/source/agentkm/.venv/bin/python "
    "/home/user/source/agentkm/scripts/ops/restart_services.py"
)
_RESTART = f"{_RESTART_SCRIPT} --dry-run\n{_RESTART_SCRIPT}"


@dataclass(frozen=True)
class Lever:
    """One undo affordance. ``command`` is what the admin pastes; ``undo`` is how they back
    OUT of the lever itself — the second-order question an operator asks before running
    anything on a plane that is already misbehaving."""

    id: str
    title: str
    #: What the alert is telling the admin they can do about it.
    command: str
    #: How to reverse the lever. "irreversible" is a legitimate value and is said plainly.
    undo: str
    #: Where the full procedure lives, when there is one.
    reference: str = ""


def _table(*levers: Lever) -> Mapping[str, Lever]:
    return MappingProxyType({lv.id: lv for lv in levers})


LEVERS: Mapping[str, Lever] = _table(
    Lever(
        id="gate_dark",
        title="Darken the machine-adjudication gate",
        command='km adjudicate gate --scope entity_merge_plane --dark --reason "<why>"',
        undo='km adjudicate gate --scope entity_merge_plane --lit --reason "<why>" '
        "(a standing rule-1a breach refuses --lit until acknowledged)",
        reference="docs/runbooks/adjudication-relight.md",
    ),
    Lever(
        id="gate_lit",
        title="Light the machine-adjudication gate",
        command='km adjudicate gate --scope entity_merge_plane --lit --reason "<why>"',
        undo='km adjudicate gate --scope entity_merge_plane --dark --reason "<why>"',
        reference="docs/runbooks/adjudication-relight.md",
    ),
    Lever(
        id="adjudicate_revert",
        title="Revert one machine-adjudication campaign",
        command="km adjudicate revert --campaign <campaign_id>            # dry run\n"
        "km adjudicate revert --campaign <campaign_id> --apply     # write the reversal",
        undo="Not reversible as a batch — the campaign's merges are unmerged newest-first "
        "and its review items reopened; re-running the campaign is a fresh campaign.",
        reference="docs/runbooks/adjudication-relight.md",
    ),
    Lever(
        id="quarantine_rerun",
        title="Quarantine a document (or region) and re-run it after the fix",
        command="POST /admin/quarantine/{doc_id}/rerun    # admin-authed; re-enqueues at "
        "'identify' and audits as admin.quarantine.rerun\n"
        "# region scope: km.doc_regions rows (never quarantine a whole textbook for three "
        "bad chapters)",
        undo="The re-run is itself the undo: it re-evaluates the document from 'identify'. "
        "The prior claims/pages are replaced by the re-ingest, and both acts are audited.",
        reference="src/km/api/admin.py (quarantine dashboard + rerun route)",
    ),
    Lever(
        id="force_accept_republish",
        title="Force-accept a quarantined document (its claims stay advisory) and republish",
        command='km ingest force-accept --doc-id <doc_id> --actor <you> --reason "<why>"'
        "            # preview; writes nothing\n"
        'km ingest force-accept --doc-id <doc_id> --actor <you> --reason "<why>" --apply'
        "    # write it\n"
        "# doc ids: GET /admin/quarantine (the dashboard), or the alert's detail.doc_id.\n"
        "# It marks the doc accepted, stamps advisory_reason 'force_accept' on its claims and "
        "enqueues regen_pages;\n"
        "# a REGION-scope force-accept keeps the doc on the quarantine dashboard (its degraded "
        "region rows); a DOC-scope one leaves it — see the force_accept audit row / km health's "
        "claims.advisory line.",
        undo="POST /admin/quarantine/{doc_id}/rerun — the FR-I13 remedy path. It re-runs the "
        "document from 'identify': the chunk stage tears the claim layer down and re-extraction "
        "inserts fresh claims, stamped 'force_accept' only if the document is STILL 'degraded' "
        "at resolve time. So a re-run that now passes its gates fully reverses the force-accept "
        "(any 'degraded' doc_regions rows survive and keep it on the dashboard), and one "
        "that fails re-quarantines it. What no code path does is remove 'force_accept' from an "
        "EXISTING claim's advisory_reason — the advisory sweep only adds/removes 'stratum_gate' "
        "— so short of a re-run those claims stay advisory. (The separate 'figure_text' reason "
        "has its own clearing step, `km claims recover-figure-text`, once the owner switches "
        "[claims].figure_text_advisory off.)",
        reference="src/km/ingest/quarantine.py (the act) · src/km/api/admin.py (the dashboard)",
    ),
    Lever(
        id="page_regen",
        title="Regenerate a page so it stops citing an id that no longer resolves",
        command="# The SECOND remedy for a pages.lint_spot FAIL (OI-297). Use it when the "
        "cited\n"
        "# document SHOULD stay out of the projection — the page is stale, not the document.\n"
        "# There is no `km pages regen` command; the enqueue is the library writer, and this\n"
        "# is the paste-able form of the call every production site makes:\n"
        "source .venv/bin/activate; set -a; . /etc/km/env; set +a\n"
        "python - <<'PY'\n"
        "from sqlalchemy import text\n"
        "from km.common.db import get_engine\n"
        "from km.synth.regen_pages import enqueue_regen_pages\n"
        "PAGE_ID = \"<page_id from the alert's "
        'measured.breaches[].page_id>"\n'
        "with get_engine().begin() as conn:  # enqueue rides the caller's transaction\n"
        "    row = conn.execute(text(\n"
        '        "SELECT kind, entity_id, topic_slug FROM km.pages WHERE page_id = :p"\n'
        '    ), {"p": PAGE_ID}).mappings().one()\n'
        "    if row['entity_id'] is None:\n"
        "        raise SystemExit(\n"
        "            f\"topic page {row['topic_slug']!r}: enqueue its CONCEPT entity instead \"\n"
        '            "(a topic job is minted from the concept entity, never from the slug)"\n'
        "        )\n"
        "    n = enqueue_regen_pages(conn, [row['entity_id']])\n"
        "    print(f'{n} regen job(s) enqueued' if n else\n"
        "          'enqueued nothing: a queued regen_pages job already covers this entity'\n"
        "          ' (OI-74 coalescing) — wait for km-workers@regen_pages')\n"
        "PY\n"
        "# km-workers@regen_pages picks the job up; the render republishes only if the\n"
        "# projection actually changed (km.synth.revision's claim_set_hash freshness key).",
        undo="Nothing to undo directly: a regen re-projects the CURRENT claim store, which is "
        "the definition of the page. If the page comes back with the SAME broken marker the "
        "regen was the wrong remedy — the cited document is still expected on the page and the "
        "force_accept_republish lever is the other half. A regen that renders an EMPTY "
        "projection retires the page (page_revisions rows are kept, invariant 2) and it "
        "republishes on the next enqueue once the claim store gives it content again.",
        reference="src/km/synth/regen_pages.py (enqueue_regen_pages — the ONE writer) · "
        "src/km/synth/revision.py (prepare/commit_regen)",
    ),
    Lever(
        id="entities_unmerge",
        title="Reverse one entity merge",
        command="km entities unmerge --audit-id <entity.merge audit id> --actor <human>",
        undo="Re-accepting the entity_merge review item (invariant 3: a merge is only ever "
        "created by a human accepting a review item).",
        reference="docs/runbooks/entity-merge.md",
    ),
    Lever(
        id="worker_restart",
        title="Restart the worker pool (workers execute the code they LOADED)",
        command="# read the dry run first; exit 2 = nothing restarted, 3 = the named units are not up\n"
        + _RESTART,
        undo="None needed — a restart is idempotent. The script names every unit that is not up, "
        "a stray extra worker included.",
        reference="CLAUDE.md — Commands / Gotchas",
    ),
    Lever(
        id="timer_disable",
        title="Stop a recurring timer that is doing the damage",
        command="sudo systemctl disable --now <unit>.timer",
        undo="sudo systemctl enable --now <unit>.timer",
        reference="deploy/systemd/README.md",
    ),
    Lever(
        id="lang_activation_lockstep",
        title="Finish (or back out) a language activation",
        command="# The two halves must land TOGETHER (OI-115). Either complete it:\n"
        "#   1. migrations/00NN_<code>_fts.sql  — extend km.lang_regconfig (a stemmer\n"
        "#      language) or add the ELSIF NEW.language = '<code>' arm (a bigram language)\n"
        "#   2. bash deploy/apply-migrations.sh          # NEVER psql -f\n"
        "#   3. bash deploy/schema-snapshot.sh --rebuild # same commit as the migration\n"
        "# ...or back the toml half out:\n"
        "#   edit km.toml [languages].active back to the shipped set, then restart (dry run first):\n"
        + _RESTART
        + "\n"
        "# If the FAIL names the extractor prompt (OI-266 m11): [languages].first_class or\n"
        "# prompts/extractor/v1.md changed the bytes the model sees without a version bump.\n"
        "# Either revert that edit, or bump EXTRACTOR_VERSION AND re-pin\n"
        "# EXTRACTOR_PROMPT_SHA256 in src/km/claims/prompt.py in the SAME commit\n"
        "# (rendered_prompt_sha256() prints the new pin); every spot_check row stamped with\n"
        "# the old version then retires, which is the point — re-run the spot checks.",
        undo="Reverting `[languages].active` in km.toml (plus the restart) restores the "
        "previous posture; chunks already indexed under the wrong arm are re-indexed only "
        "by re-ingesting those documents. Reverting a `first_class`/template edit restores "
        "the pinned prompt bytes; a version bump is reverted by restoring both constants.",
        reference="docs/plans/evolution-2/e8-e9-language-foundation-design.md §A8 / §B1",
    ),
    Lever(
        id="lang_spot_check",
        title="Run (or defer) the silver spot check the ruling calls for",
        command="# The named language is canonical by default with no CURRENT measurement\n"
        "# behind it. Running the check is a session, not a command — the runbook carries\n"
        "# the pre-registered protocol, and it must be read BEFORE the sample is drawn:\n"
        "#   docs/runbooks/language-spot-check.md\n"
        "# The instrument:\n"
        '#   PYTHONPATH="$PWD/src:$PWD/eval/tools" python eval/tools/lang_spot_check.py '
        "sample --language <code> --n \"$(python -c 'from km.common.lang import "
        "spot_check_sample_size as s; print(s())')\"",
        undo="Nothing to undo: neither this check nor the event degrades anything. Deferring "
        "is a decision, not a no-op — the language STAYS supported and the signal stays "
        "visible until a row is recorded (owner ruling 2026-09-02). Raising "
        "`[languages].spot_check_chunk_threshold` silences the notification WITHOUT "
        "measuring anything and is a plan revision, not a remedy.",
        reference="docs/runbooks/language-spot-check.md; "
        "docs/plans/evolution-2/e8-e9-language-foundation-design.md §A6.3",
    ),
    Lever(
        id="disk_free_space",
        title="Free disk space before the km status floor is crossed (OI-792)",
        command="# Nothing has been deleted or stopped for you — the alert only notifies.\n"
        "# 1. See where the space went (the volume is shared with production Postgres):\n"
        "df -h /\n"
        "git -C /home/user/source/agentkm worktree list --porcelain | sed -n 's/^worktree //p'"
        " | xargs -r du -sh 2>/dev/null | sort -h | tail -20\n"
        "# 2. Remove CLOSED lane worktrees — only with the script (it copies every\n"
        "#    local-only/ first and refuses on other ignored data),\n"
        "#    NEVER a bare `git worktree remove`, and never a lane that is still running:\n"
        "bash scripts/records/rm_lane_worktree.sh <worktree-path> /home/user/source/agentkm\n"
        "# 3. List lane test databases and dev clones by size; DROP only the ones whose\n"
        "#    lane is merged or abandoned BY RECORD (owner runline; never km, km_test, km_e2e):\n"
        "set -a; . /etc/km/env; set +a\n"
        'psql "${KM_DATABASE_URL%/km}/postgres" -XAtc "SELECT datname, CASE WHEN'
        " has_database_privilege(datname, 'CONNECT') THEN"
        " pg_size_pretty(pg_database_size(datname)) ELSE '(no access)' END FROM pg_database"
        " WHERE datname LIKE 'km\\_%' ORDER BY 1\"\n"
        "# NEVER deleted or moved by any cleanup: /backup/km/preserved/, the kmeval pack\n"
        "# folder, any local-only/ directory. Dump rotation is deploy/backup.sh's job.",
        undo="Irreversible for whatever is removed: a dropped database and a removed worktree "
        "are gone (the script's local-only/ copy is the only thing kept). That is why the lever "
        "is a list of commands the administrator reads and runs, and why step 2 and step 3 name "
        "what must be true first.",
        reference="scripts/records/rm_lane_worktree.sh; docs/plans/open-items.md OI-792; "
        "docs/runbooks/agent-rules.md (Conventions — lanes)",
    ),
    # The attribute registry read budget (claims.attribute_registry_budget): its limit is gone (OI-1082). The entry stays
    # because the health roll-up maps the class to a lever.
    Lever(
        id="attribute_registry_budget",
        title="Attribute registry read budget (its limit went with OI-1082, so this alert no longer fires)",
        command="# There is nothing to raise and nothing to acknowledge. The line says so:\n"
        "km status | grep 'attribute registry budget'",
        undo="Nothing to undo: the command only reads.",
        reference="km.common.budgets (Budget.retired); D-IMPL-459; OI-1082",
    ),
    # OI-980 / owner R-145-35 (session 145, lane s145-oi980; review M1 (b)): the remedy the
    # ingest.extract_truncated_region alert names. Only a FULL document extract clears a region: a
    # single-chunk re-extract can store the chunk and leave the region (and the alert) standing.
    Lever(
        id="extract_loss_full_reextract",
        title="Re-extract a whole document whose chunk lost its claims (clears its extraction-loss regions)",
        command="# Nothing has been re-run for you — the alert only notifies; recovery is the owner's\n"
        "# decision (OI-980). Document ids: `km degradations --class ingest.extract_truncated_region"
        " --json`\n"
        "# (live) or the alert's measured.docs[].doc_id (as at the alert's opening).\n"
        "# A FULL document re-extract is the targeted act that clears the region; a single-chunk\n"
        "# `km reextract <chunk_id>` can store the chunk and still leave its region (and this alert)"
        " standing.\n"
        "km reextract --doc <doc_id> --actor <you>",
        undo="Not reversible as a batch: the re-extraction replaces the document's claim layer with "
        "a fresh run (resolve, relate and contradict follow as one chain). If the loss recurs, the "
        "run writes a new region and a new claims.extract_chunk_lost row, and the alert stays open.",
        reference="src/km/claims/reextract.py (reextract_doc); src/km/claims/extract.py "
        "(_write_truncated_regions); docs/plans/open-items.md OI-980",
    ),
)


def get(lever_id: str) -> Lever | None:
    """One lever by id; ``None`` for an unknown id (a rendering surface must not crash)."""
    return LEVERS.get(lever_id)


def for_hint(undo_hint: str | None) -> list[Lever]:
    """Resolve a check's ``undo_hint`` — one id, or several comma-separated — to levers.

    Unknown ids are dropped rather than raising: both consumers (``km.api.health`` and
    ``km.health.render``) render PERSISTED alert rows, and a hint written by an older code
    version must still render or ``GET /health`` / ``km status`` fall over on exactly the run
    the operator needs. :func:`km.health.registry.declared_undo_hints` + ``test_levers`` are
    what keep the CODE side from going stale in the first place.

    The drop is LOGGED, though (review m3): a remedy that quietly vanished from an alert is the
    silent-degradation shape the owner ruled against (S46), and the exposure the AST parity test
    cannot close is a persisted row naming a lever that has since been renamed.
    """
    if not undo_hint:
        return []
    out: list[Lever] = []
    for raw in undo_hint.split(","):
        part = raw.strip()
        if not part:
            continue
        lever = LEVERS.get(part)
        if lever is None:
            log.warning(
                "undo_hint %r names unknown lever %r — remedy not rendered", undo_hint, part
            )
            continue
        if lever not in out:
            out.append(lever)
    return out


#: Field names of :class:`Lever`, exported so a UI can render the table generically.
LEVER_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(Lever))
