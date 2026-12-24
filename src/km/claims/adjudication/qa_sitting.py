"""The 1c owner sitting (session-46 W2 §3.4, rulings D-IMPL-200 2/5/7/11).

ONE batch, ONE sitting: ~110 confident merges + ~240 confident rejects, ~32 min at the
owner's measured 5.5 s/item. The loop's shape is `eval/tools/adjudication_gold_sit.py`'s,
which is the ratified owner-sitting shape and which works — stable blinded order,
append-and-flush per verdict, resume, injected I/O. Four things differ, each for a reason:

* the keys are **agree / disagree / unsure**, because the owner is judging the MACHINE's
  verdict, not the pair in the abstract ("accept" would be ambiguous over a reject-close);
* the pack is rendered IN PROCESS from the ``adjudication.decision`` ref's
  ``evidence_snapshot`` (§3.1), not from a file — the snapshot is already the durable
  record, and after the merge a live build would render evidence nobody judged;
* each verdict commits through :func:`km.review.qa_gate.record_verdicts` with
  ``remediate_fn=revert.remediate_merge``, in ONE transaction: a reopened-but-still-merged
  item is a lie in both directions;
* live counters (ruling 11), over the MACHINE'S false merges only. A disagree on an item a
  human had already re-decided splits two ways (owner ruling 2026-08-23): if that human
  UPHELD the merge it is a human-vs-human disagreement and counts nowhere; if they had
  already UN-MERGED the pair they agree with the sitter, and it is a confirmed machine false
  merge that counts everywhere — with nothing reversed either way. At 2 confirmed nonsignal
  claim-bearing false merges the tool
  says the margin is gone; at 3 it says rule 1c FAIL is certain — and **continues**, because
  the final rate is the follow-on investigation's first number. **The sitting never stops
  itself.**

Two refusals happen BEFORE the first item is rendered, because both mean the sitting's
verdicts could not be pooled and the owner's time would be spent on nothing: a
``config_sha`` that is not the live configuration's (ruling 4), and a manifest whose items
carry no ``adjudication_qa.drawn`` ledger row (``qa.draw_for_campaign``'s non-transactional
file write — the sitting is the only reader that can turn that silent double-count into a
loud re-draw).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from dataclasses import fields as _dc_fields
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text

from km.claims.adjudication import qa as _qa
from km.claims.adjudication import revert as _revert
from km.claims.adjudication.writeback import DECISION_AUDIT_ACTION, GATE_SCOPE
from km.common.jsonl import append_jsonl_lines, jsonl_lines
from km.review.qa_gate import (
    DRAWN_AUDIT_ACTION,
    EFFECT_CONFIRMED_ALREADY_UNMERGED,
    EFFECT_REFUSED_HUMAN,
    QA_VERDICT_AUDIT_ACTION,
    QaVerdict,
    record_verdicts,
)

DEFAULT_ACTOR = "owner"  # D-IMPL-132 precedent

#: The two refusal effects. They are NOT interchangeable: `chained_merge` rolled its
#: transaction back (no verdict row exists anywhere), while `human_decided` COMMITTED the
#: verdict and only declined to reverse the merge — and the second is stamped on that
#: committed row (`qa_gate.EFFECT_REFUSED_HUMAN`) so the evaluators can screen it out by
#: predicate. NEITHER counts toward the machine plane: `chained_merge` because no reader can
#: see it, `human_decided` because it is a HUMAN-vs-HUMAN disagreement (owner ruling
#: 2026-08-23, session 48, reversing controller ruling I1 / D-IMPL-202 §9.4 item 9). The
#: sitting's counters follow the record, and the record now excludes both.
REFUSED_CHAINED = "refused:chained_merge"
#: Aliased, not re-declared: the string is `km.review.qa_gate`'s, because that is the module
#: that STAMPS it on the verdict row the SQL predicates read.
REFUSED_HUMAN = EFFECT_REFUSED_HUMAN
#: The OTHER human-decided outcome, and NOT a refusal (it does not start with "refused:", and
#: the loop's refusal branch must never catch it): the prior human had already UN-MERGED the
#: pair, so they agree with the sitter and the machine's merge is CONFIRMED wrong. Nothing to
#: reverse, item not reopened — and it counts everywhere a false merge counts (owner ruling
#: 2026-08-23, refining D-IMPL-208 item 2).
CONFIRMED_ALREADY_UNMERGED = EFFECT_CONFIRMED_ALREADY_UNMERGED

KEYS = {"a": "agree", "d": "disagree", "u": "unsure"}
PROMPT = "verdict [a=agree / d=disagree / u=unsure / n=note / s=skip / q=quit]: "

#: OI-340. The pack's closing checklist asks the WORLD question ("Same real-world
#: referent?") while the keys mean agree/disagree WITH THE MACHINE. On the MERGE arm the two
#: coincide; on the REJECT arm they INVERT — and the ``MACHINE SAID`` header sits ~20 lines
#: above the prompt, so the checklist is what the sitter actually reads. At the E-final
#: relight sitting the whole reject arm was recorded upside down (172 CONFIRMATIONS of a
#: machine reject recorded as disagreements, which REOPENED the item). The fix is this
#: ARM-AWARE legend, printed immediately above the prompt, restating what each key means in
#: REFERENT terms for THIS arm. ``Pack.as_markdown`` is deliberately NOT touched: it is the
#: one renderer the gold calibration sitting shares (``packs.py:165``).
ARM_LEGENDS: dict[str, str] = {
    "reject_closes": (
        "KEYS FOR THIS ITEM — MACHINE SAID REJECT: [a]gree = the pair is DIFFERENT "
        "referents (machine right) · [d]isagree = the SAME referent (reopen for a human "
        "merge)"
    ),
    "merges": (
        "KEYS FOR THIS ITEM — MACHINE SAID MERGE: [a]gree = the pair is the SAME referent "
        "(machine right) · [d]isagree = DIFFERENT referents (un-merge now)"
    ),
}


def arm_legend(arm: str, machine_verdict: str = "") -> str:
    """The legend line for ``arm``.

    An unknown arm still gets the machine's verdict spelled out: a missing legend must never
    read as "the keys mean the checklist question above".
    """
    known = ARM_LEGENDS.get(str(arm or ""))
    if known:
        return known
    said = str(machine_verdict or "?").upper()
    return (
        f"KEYS FOR THIS ITEM — MACHINE SAID {said}: [a]gree / [d]isagree are about THE "
        "MACHINE'S DECISION, not about the checklist question above."
    )


@dataclass
class SittingVerdict:
    item_id: str
    pair_key: str
    arm: str
    verdict: str
    note: str = ""
    decided_at: str = ""
    actor: str = DEFAULT_ACTOR
    signal_class: str = ""
    combined_claims: int = 0
    #: W8-5 lane Z: the decision's script (``campaign.pair_script``), so a later correction
    #: (``qa_correct``) can carry it forward from the log alone.
    pair_script: str = ""
    #: R-143-104: the decision's language code (``pair_language``), copied like ``pair_script``.
    pair_language: str = ""
    #: What actually happened: "none" | "reopened" | "unmerged" | "refused:<why>" |
    #: "confirmed:already_unmerged".
    #: "the owner disagreed" and "the merge was undone" are DIFFERENT facts.
    effect: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


class _ChainedMerge(RuntimeError):
    """SF-3: the merge cannot be reversed, so this verdict must not be half-written."""


def load_log(path) -> dict[str, SittingVerdict]:
    """Verdicts already recorded, keyed by item_id — the resume cursor (last line wins)."""
    p = Path(path)
    if not p.exists():
        return {}
    fields = {f.name for f in _dc_fields(SittingVerdict)}
    out: dict[str, SittingVerdict] = {}
    for line in jsonl_lines(p.read_text(encoding="utf-8")):
        if not line.strip():
            continue
        # Unknown keys are DROPPED, never raised on: a log written by a newer build (a
        # field added in a later fix round) must not make the owner's resume impossible —
        # losing the resume cursor costs a whole sitting of owner time, and the fields this
        # module actually reads are all present in every version of the row.
        raw = {k: v for k, v in json.loads(line).items() if k in fields}
        v = SittingVerdict(**raw)
        out[v.item_id] = v
    return out


def db_recorded(conn, rows: list[dict]) -> dict[str, str]:
    """Manifest items that ALREADY carry an ``adjudication_qa.verdict`` row: item -> verdict.

    The log is appended AFTER ``commit_verdict`` returns, so a crash in that gap leaves a
    verdict committed in the database and absent from the log — and a resume driven by the
    log alone would offer the item again, writing a SECOND verdict row for one pair into
    the rule-1c pool. The database is the authority on what was recorded; the log is the
    convenience.

    Screened over ANY verdict row for the item, not only this manifest's: a pair judged in
    some other sitting is a pool entry either way, and re-judging it would double-count it.
    """
    ids = [str(r["item_id"]) for r in rows]
    if not ids:
        return {}
    got = conn.execute(
        text(
            "SELECT ref->>'item_id' AS item_id, ref->>'verdict' AS verdict"
            f" FROM km.audit_log WHERE action = '{QA_VERDICT_AUDIT_ACTION}'"
            " AND ref->>'item_id' = ANY(:i) ORDER BY id"
        ),
        {"i": ids},
    ).mappings()
    return {str(r["item_id"]): str(r["verdict"] or "") for r in got}


def undrawn_items(conn, rows: list[dict]) -> list[str]:
    """The manifest items with NO ``adjudication_qa.drawn`` ledger row.

    ``draw_for_campaign`` writes the manifest FILE inside its caller's transaction, so a
    commit failure after it returns leaves a file on disk whose ledger rows rolled back —
    and a later draw hands those items out again, double-counting the pair in the 1c pool.
    ``mark_drawn`` is idempotent and the manifest seq is derived from committed rows, so the
    repair is simply to re-draw; the sitting only has to REFUSE, which is the one check no
    other reader is in a position to make.

    A point lookup per item through 0034's partial index on
    ``(ref->>'item_id') WHERE action = 'adjudication_qa.drawn'`` — the action is a literal
    for exactly that reason.
    """
    ids = [str(r["item_id"]) for r in rows]
    if not ids:
        return []
    have = {
        str(r[0])
        for r in conn.execute(
            text(
                "SELECT ref->>'item_id' FROM km.audit_log"
                f" WHERE action = '{DRAWN_AUDIT_ACTION}' AND ref->>'item_id' = ANY(:i)"
            ),
            {"i": ids},
        )
    }
    return [i for i in ids if i not in have]


def decision_ref(conn, row: dict) -> dict:
    """The item's ``adjudication.decision`` ref — by audit id when the manifest has one
    (0034's index makes the fallback a point lookup too)."""
    want = str(row["item_id"])
    if row.get("decision_audit_id"):
        got = (
            conn.execute(
                text("SELECT action, ref FROM km.audit_log WHERE id = :i"),
                {"i": row["decision_audit_id"]},
            )
            .mappings()
            .one_or_none()
        )
        # ⚠ The id comes from a FILE. audit_log ids are a sequence, not content — a manifest
        # written before a reset (or edited by hand) can point at a row that is now some
        # other item's decision, and rendering THAT would put a pack for pair B in front of
        # the owner under pair A's question. Both the action and the ref's own item_id must
        # agree before the row is trusted; when they do not, fall through to the keyed
        # lookup, and if that finds nothing the item renders as unjudgeable.
        if got and got["action"] == DECISION_AUDIT_ACTION:
            ref = got["ref"] or {}
            if str(ref.get("item_id") or "") == want:
                return ref
    got = conn.execute(
        text(
            f"SELECT ref FROM km.audit_log WHERE action = '{DECISION_AUDIT_ACTION}'"
            " AND ref->>'item_id' = :i ORDER BY id DESC LIMIT 1"
        ),
        {"i": want},
    ).scalar_one_or_none()
    return got or {}


def _item_language(row: dict, ref: dict | None) -> str:
    """The pair's language code for the sitting header (R-143-104): the manifest row's
    ``pair_language``, else the decision ref's, else ``?`` — the sitter is always told."""
    return str(row.get("pair_language") or (ref or {}).get("pair_language") or "?")


def render_item(conn, row: dict, *, index: int, total: int) -> tuple[str, bool]:
    """The evidence the owner judges: the SAME markdown pack the calibration sitting used,
    rebuilt from the snapshot, plus what the machine said.

    ``Pack.as_markdown`` is the one renderer (``packs.py:165``) — a second layout would mean
    a gold verdict and a QA verdict were answering differently-shaped questions about the
    same pair.

    Returns ``(text, renderable)``, and ``renderable`` is ``bool(snapshot)`` — what was
    ACTUALLY rendered, not what the manifest claimed. The manifest's own ``renderable`` flag
    was computed at draw time from a row this process has not looked at; it is displayed, it
    never decides. A flag that says True over an empty snapshot would otherwise unlock the
    verdict keys on a header with no evidence under it.
    """
    from km.claims.adjudication.packs import Pack, side_from_snapshot

    ref = decision_ref(conn, row)
    snap = (ref or {}).get("evidence_snapshot") or {}
    head = (
        f"\n--- {index}/{total} · arm {row['arm']} · {row.get('signal_class') or '?'} · "
        f"{row.get('combined_claims')} combined claims ---\n"
        f"MACHINE SAID: {str(row.get('machine_verdict') or '?').upper()}"
        f" @ {row.get('confidence')}"
        f"  (tier {ref.get('tier', '?')}, override {ref.get('override') or '-'})\n"
        f"language {_item_language(row, ref)} · script {row.get('pair_script') or '-'}"
        f" · pair_key {row.get('pair_key') or '-'}\n"
    )
    if not snap:
        claimed = row.get("renderable")
        return (
            head
            + "\n⚠ NO EVIDENCE SNAPSHOT on this decision row — it cannot be rendered.\n"
            + "   SKIP it ([s]); it is excluded from the pool rather than judged blind.\n"
            + (
                "   (the manifest row claims renderable=true — the SNAPSHOT decides, and "
                "there is none)\n"
                if claimed
                else ""
            ),
            False,
        )
    pack = Pack(
        item_id=str(row["item_id"]),
        left=side_from_snapshot(snap.get("left") or {}),
        right=side_from_snapshot(snap.get("right") or {}),
    )
    # OI-340: the legend goes AFTER the pack — i.e. immediately above the prompt, which is
    # where the sitter's eye is when they press a key. The `MACHINE SAID` header is ~20
    # lines up by then, and the pack's own checklist asks the OTHER question.
    legend = arm_legend(str(row.get("arm") or ""), str(row.get("machine_verdict") or ""))
    return head + "\n" + pack.as_markdown() + legend + "\n", True


def _verdict_row(row: dict, verdict: str, note: str, actor: str, effect: str) -> SittingVerdict:
    """One log line. The 1c-bearing fields (``signal_class``, ``combined_claims``) are
    stamped here and in the audit ref from the SAME manifest row, so the log and the pool
    can never disagree about which stratum a verdict belonged to."""
    return SittingVerdict(
        item_id=str(row["item_id"]),
        pair_key=row.get("pair_key") or "",
        arm=row.get("arm") or "",
        verdict=verdict,
        note=note,
        decided_at=datetime.now(UTC).isoformat(),
        actor=actor,
        signal_class=row.get("signal_class") or "",
        combined_claims=int(row.get("combined_claims") or 0),
        pair_script=str(row.get("pair_script") or ""),
        pair_language=str(row.get("pair_language") or ""),
        effect=effect,
    )


def _append(log_path, sv: SittingVerdict) -> None:
    """Append-and-flush per verdict: a crash at item 190 must not cost 189 decisions of the
    owner's time (``gold_sit.py:236-240``). OI-1006: the OI-903 torn-tail guard ends a torn last row with LF
    first, so it stays one malformed line and never swallows this verdict."""
    append_jsonl_lines(log_path, [sv.to_json()])


def commit_verdict(
    engine,
    row: dict,
    verdict: str,
    *,
    note: str,
    actor: str,
    manifest: str,
    config_sha: str,
    campaign_id: str,
) -> str:
    """ONE transaction: the audit row, the reopen and the un-merge, or none of them.

    ``record_verdicts`` runs on the caller's connection precisely so this boundary is the
    caller's to choose (§9.2), and ``remediate_merge`` returns False rather than raising when
    the reversal record is not findable — a chained merge is a refusal to report, not a crash.
    """

    def _remediate(conn, item, v) -> None:
        # ⚠ RAISE, do not return. `record_verdicts` ignores the return value and reopens
        # the item unconditionally (qa_gate.py:344-355), so a False here would leave the
        # item OPEN AND STILL MERGED — re-decidable while the damage stands. Raising
        # aborts the whole verdict transaction: no audit row, no reopen, no unmerge.
        if not _revert.remediate_merge(conn, item, v):
            raise _ChainedMerge(str(item.get("item_id")))

    try:
        with engine.begin() as conn:
            res = record_verdicts(
                conn,
                [
                    QaVerdict(
                        item_id=str(row["item_id"]),
                        verdict=verdict,
                        arm=row.get("arm") or "",
                        note=note,
                        campaign_id=campaign_id,
                        extra={
                            "signal_class": row.get("signal_class") or "",
                            "combined_claims": int(row.get("combined_claims") or 0),
                            "config_sha": config_sha,
                            "pair_key": row.get("pair_key") or "",
                            # W8-5 lane Z (R-104-5): the decision's script, carried from the
                            # manifest row, so the per-script pool filters script AND sha.
                            "pair_script": row.get("pair_script") or "",
                            # R-143-104: the decision's language code; the certified rule-1c
                            # pool admits only en/ru verdicts by this stamp.
                            "pair_language": row.get("pair_language") or "",
                            "manifest": manifest,
                        },
                    )
                ],
                scope=GATE_SCOPE,
                actor=actor,
                remediate_fn=_remediate if row.get("arm") == "merges" else None,
                # The direction reader for a human-decided disagree (owner ruling
                # 2026-08-23). Merges only: a reject close has no merge whose standing could
                # be read, and `merge_state` would answer UNKNOWN at the cost of a lookup.
                merge_state_fn=_revert.merge_state if row.get("arm") == "merges" else None,
            )
    except _ChainedMerge:
        # The transaction rolled back. NOTHING was written — that is the point.
        return REFUSED_CHAINED
    if verdict != "disagree":
        return "none"
    # ⚠ ORDER. `confirmed_already_unmerged` is a SUBSET of `skipped_human_decided`, so the
    # subset must be asked first or every (b) item would report the (a) marker.
    if res.confirmed_already_unmerged:
        return CONFIRMED_ALREADY_UNMERGED
    if res.skipped_human_decided:
        return REFUSED_HUMAN
    return "unmerged" if row.get("arm") == "merges" else "reopened"


def run_sitting(  # noqa: PLR0913 - the loop's I/O and identity are all contracts
    engine,
    header: dict,
    rows: list[dict],
    *,
    log_path,
    read,
    write,
    actor: str = DEFAULT_ACTOR,
    config_sha: str = "",
    evaluate: bool = True,
) -> list[SittingVerdict]:
    """The sitting loop. I/O injected so it is drivable from a test with scripted keys."""
    if config_sha and header.get("config_sha") and header["config_sha"] != config_sha:
        raise SystemExit(
            f"REFUSING to sit: this manifest was drawn under config_sha "
            f"{header['config_sha']!r} but the live configuration is {config_sha!r}.\n"
            "Verdicts produced under a different configuration cannot be pooled into rule "
            "1c (the pool is per-config, D-IMPL-195), and the mismatch is itself the "
            "'a relevant change was made' signal (ruling 4).\n"
            "Either restore the certified configuration, or draw a NEW sitting for the "
            "current one: km adjudicate qa-draw --campaign <id>"
        )
    if not header.get("fence_lifted"):
        # R-143-104: an UNLIFTED sitting pools into the certified en/ru rule 1c, whose pool
        # admits only verdicts stamped en/ru. A row outside that scope (a manifest drawn
        # before the scope) would be sat and then silently not counted — refuse first.
        from km.claims.adjudication.certified import (
            ADJUDICATION_LANGUAGES,
            ADJUDICATION_SCOPE_LABEL,
        )

        out = [r for r in rows if str(r.get("pair_language") or "") not in ADJUDICATION_LANGUAGES]
        if out:
            raise SystemExit(
                f"REFUSING to sit: {len(out)} of {len(rows)} manifest items are outside the "
                f"{ADJUDICATION_SCOPE_LABEL} scope (R-143-104; e.g. {out[0].get('item_id')} "
                f"pair_language={out[0].get('pair_language')!r}). Their verdicts could not enter "
                "the certified rule-1c pool. This manifest predates the language scope: revert "
                "its campaign (`km adjudicate revert`) and re-run it."
            )
    with engine.connect() as probe:
        missing = undrawn_items(probe, rows)
        already = db_recorded(probe, rows)
    if missing:
        raise SystemExit(
            f"REFUSING to sit: {len(missing)} of {len(rows)} manifest items carry NO "
            f"'{DRAWN_AUDIT_ACTION}' ledger row (e.g. {missing[0]}).\n"
            "The draw writes its manifest FILE inside its transaction, so this is what a "
            "commit failure after the file write looks like: a manifest on disk whose "
            "drawn rows rolled back. Those items are still UNDRAWN, a later draw will hand "
            "them out again, and sitting them now would double-count the pair in the rule "
            "1c pool.\n"
            "Re-draw — mark_drawn is idempotent and the seq counts committed manifests, so "
            "the re-draw overwrites this same file rather than forking a second sitting:\n"
            f"  km adjudicate qa-draw --campaign {header.get('campaign_id') or '<id>'}"
        )
    done = load_log(log_path)
    #: Recorded in the DATABASE but missing from the log — the commit-then-crash gap. Those
    #: items are already in the 1c pool; re-offering them would write a second verdict row
    #: for one pair. The log stays the resume convenience; the database is the authority.
    unlogged = {i: v for i, v in already.items() if i not in done}
    todo = [r for r in rows if str(r["item_id"]) not in done and str(r["item_id"]) not in already]
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)

    fm_nonsignal = sum(
        1
        for v in done.values()
        if v.verdict == "disagree"
        and v.arm == "merges"
        and v.signal_class == "nonsignal"
        and v.combined_claims > 0
        # BOTH refusals are excluded, for different reasons. `refused:chained_merge` rolled
        # its transaction back, so no verdict row exists and the recorded rule cannot see it
        # either. `refused:human_decided` IS recorded, but a human had already re-decided the
        # item, so the disagreement is HUMAN-vs-HUMAN and is not evidence about the machine
        # plane (owner ruling 2026-08-23, reversing ruling I1) — the recorded rule excludes it
        # by predicate on the verdict row's `effect`, and the resume counter must agree.
        and v.effect not in (REFUSED_CHAINED, REFUSED_HUMAN)
    )
    write(
        f"{len(done)} already recorded · {len(todo)} to go · actor {actor}\n"
        + (
            f"⚠ {len(unlogged)} of this manifest's items carry a verdict in the DATABASE "
            "that is not in the log (a crash between the commit and the append). They are "
            "already in the pool and are NOT re-offered; the log below is short by that "
            "many.\n"
            if unlogged
            else ""
        )
        + f"campaign {header.get('campaign_id')} · manifest seq {header.get('seq')}\n"
        + "keys: [a]gree  [d]isagree  [u]nsure  [n]ote  [s]kip  [q]uit\n"
        "a DISAGREE on a merge UN-MERGES it and reopens the item, in one transaction.\n"
    )
    recorded: list[SittingVerdict] = []
    pending = ""
    #: SF-3 / SF-7: both are things the operator must SEE at the end. A `refused` item is a
    #: merge that still stands; a `skipped` item counts as owed in `unjudged_applied_merges`
    #: forever and eats top-up headroom without contributing a pool item.
    refused_by_reason: dict[str, int] = {}
    skipped = 0
    manifest = str(log_path).removesuffix(".verdicts.jsonl")
    with engine.connect() as probe:
        for n, row in enumerate(todo, 1):
            # ⚠ `renderable` is what was ACTUALLY rendered, never the manifest's claim.
            rendered, renderable = render_item(probe, row, index=n, total=len(todo))
            # End the read transaction BEFORE waiting on a human: the probe's autobegun
            # transaction would otherwise sit "idle in transaction" while the owner reads, and
            # the server's idle_in_transaction_session_timeout (deploy/postgres/km.conf, 10 min)
            # kills the connection mid-sitting (session 131, G.9 O2). Verdicts commit on their
            # own connections (commit_verdict), so nothing here needs the transaction.
            probe.rollback()
            write(rendered)
            while True:
                try:
                    key = (read(PROMPT) or "").strip().lower()[:1]
                except EOFError:
                    # A closed stdin (^D, or a piped script that ran out) is a QUIT, not a
                    # traceback: everything recorded so far is already committed and the
                    # sitting must say where it stopped.
                    key = "q"
                if key == "n":
                    pending = (read("note: ") or "").strip()
                    continue
                if key == "q":
                    write(f"\nstopped — {len(recorded)} recorded; re-run to resume\n")
                    return recorded
                if key == "s":
                    skipped += 1
                    pending = ""
                    break
                if key not in KEYS:
                    write("  ? expected one of a/d/u/n/s/q\n")
                    continue
                if not renderable:
                    # ⚠ SF-4. `render_item` already printed "NO EVIDENCE SNAPSHOT — SKIP
                    # it", but printing advice is not a mechanism: accepting a/d/u here puts
                    # a verdict the owner could not possibly have formed into the 1c pool,
                    # and a `disagree` would un-merge a live entity on no evidence at all.
                    # The one gate rule that matters must be enforced by the loop, not by a
                    # sentence (D-IMPL-191's companion rule: name the NON-MODEL mechanism).
                    write(
                        "  ✗ this item has NO evidence snapshot and cannot be judged. Only "
                        "[s]kip, [n]ote or [q]uit are accepted — it is excluded from the "
                        "pool rather than judged blind.\n"
                    )
                    continue
                verdict = KEYS[key]
                effect = commit_verdict(
                    engine,
                    row,
                    verdict,
                    note=pending,
                    actor=actor,
                    manifest=manifest,
                    config_sha=config_sha or header.get("config_sha", ""),
                    campaign_id=header.get("campaign_id", ""),
                )
                if effect.startswith("refused:"):
                    refused_by_reason[effect] = refused_by_reason.get(effect, 0) + 1
                    if effect == REFUSED_HUMAN:
                        # `record_verdicts` DID commit this verdict row and then refused to
                        # reopen: a person decided the item after the machine did, and THEIR
                        # decision is the current truth (qa_gate.py, by design). The row is
                        # in the database, so it is logged too — with the refusal as its
                        # effect, which `record_verdicts` also stamps on the audit row. It
                        # does NOT count toward any machine-plane number (owner ruling
                        # 2026-08-23, session 48, reversing controller ruling I1): two humans
                        # disagreeing about a pair is not evidence about the machine that
                        # merged it. Where such disagreements go instead is the admin-UI
                        # work (OI-241).
                        sv = _verdict_row(row, verdict, pending, actor, effect)
                        _append(log_path, sv)
                        recorded.append(sv)
                        pending = ""
                        write(
                            "  ✗ NOT REOPENED: a human decided this item after the machine "
                            "did, so their decision stands and nothing was reversed (the QA "
                            "verdict itself WAS recorded). It does NOT count as a confirmed "
                            "false merge — it is a HUMAN-vs-HUMAN disagreement, not evidence "
                            "about the machine plane. Take the pair up as a human review "
                            "item.\n"
                        )
                        fm_nonsignal += _fm_counters(write, sv)
                        _margin_line(write, fm_nonsignal)
                        break
                    # SF-3: the transaction rolled back — NOTHING was written. The verdict
                    # must therefore NOT be appended to the log either, or the resume cursor
                    # would consume an item the database has never heard of.
                    pending = ""
                    write(
                        "  ✗ REFUSED: no reversal record usable (chained merge, or no "
                        "campaign actor / decision ref / prior_state on this item). "
                        "Nothing was written: the merge STANDS and the VERDICT WAS NOT "
                        "RECORDED, because reopening an item that is still merged is the "
                        "one state this posture exists to prevent.\n"
                        "     Replay the later merge first, newest first (D-IMPL-134 "
                        "ordering), then re-run `qa-sit` — this item is re-offered.\n"
                    )
                    break
                sv = _verdict_row(row, verdict, pending, actor, effect)
                _append(log_path, sv)
                recorded.append(sv)
                pending = ""
                write(f"  -> {verdict} ({effect})\n")
                if effect == CONFIRMED_ALREADY_UNMERGED:
                    # Not a refusal — the opposite. Say so, because "nothing was reversed"
                    # reads like the refusal above unless the reason is on the screen.
                    write(
                        "  ✓ NOTHING TO REVERSE: a human had already un-merged this pair, so "
                        "they reached your conclusion first and the machine's merge is "
                        "CONFIRMED wrong. The item is not reopened (their decision stands) "
                        "and this DOES count as a confirmed false merge.\n"
                    )
                fm_nonsignal += _fm_counters(write, sv)
                _margin_line(write, fm_nonsignal)
                break
    write(f"\ndone — {len(recorded)} recorded ({len(done) + len(recorded)} total)\n")
    refused = sum(refused_by_reason.values())
    if skipped or refused:
        reasons = ", ".join(
            f"{k.split(':', 1)[1]} {v}" for k, v in sorted(refused_by_reason.items())
        )
        write(
            f"  {skipped} skipped · {refused} refused ({reasons or 'none'})\n"
            "  ⚠ A skipped item and a chained-merge refusal both still count as merges "
            "OWED a verdict, so both consume the next top-up run's headroom (SF-7). Re-run "
            "`qa-sit` on this manifest to re-offer them BEFORE `run --apply` tops the pool "
            "up; a chained_merge item needs its later merge replayed first (D-IMPL-134 "
            "ordering). A human_decided refusal is already recorded, is NOT re-offered, "
            "and does NOT count toward rule 1c (fm or n): it is a human-vs-human "
            "disagreement, not evidence about the machine plane. (A disagree on a pair a "
            "human had already UN-MERGED is not a refusal at all — it is a confirmed false "
            "merge and it counts.)\n"
        )
    if evaluate:
        lifted = [str(x) for x in (header.get("fence_lifted") or [])]
        _run_evaluation(
            engine,
            write,
            config_sha or header.get("config_sha", ""),
            # W8-5 lane Z (Fable r2 m3): a lifted (Han) sitting reads the Han window and the
            # per-script, seed-free pool — never the en/ru ones.
            script=lifted[0] if len(lifted) == 1 else "",
        )
    return recorded


def _fm_counters(write, sv: SittingVerdict) -> int:
    """Returns 1 when this verdict is a confirmed NONSIGNAL claim-bearing false merge."""
    if sv.verdict != "disagree" or sv.arm != "merges" or sv.combined_claims <= 0:
        return 0
    if sv.effect in (REFUSED_CHAINED, REFUSED_HUMAN):
        # `chained_merge`: the transaction rolled back, no verdict row exists, the recorded
        # rule cannot see it, and neither may the margin ruling 11's counters are reporting.
        # `human_decided`: the verdict row IS committed, but a human had already re-decided
        # the item — the disagreement is HUMAN-vs-HUMAN and is not evidence about the machine
        # plane, so the recorded rule excludes it and this counter must agree (owner ruling
        # 2026-08-23, session 48, reversing controller ruling I1). It is not a 1a breach
        # either: same reasoning, and the breach line below must not fire on it.
        return 0
    if sv.signal_class == "signal":
        # Ruling 7. This is not a 1c data point at all — it is a rule-1a BREACH, and it
        # changes what re-lighting requires.
        write(
            "\n  ‼ 1a BREACH — a confirmed claim-bearing FALSE MERGE on a SIGNAL-class "
            "pair. It is un-merged. Re-lighting the plane must cite an acknowledging "
            "record: the certified rule 1a is 'zero signal claim-bearing false merges'.\n"
        )
        return 0
    return 1


def _margin_line(write, fm: int) -> None:
    """Ruling 11's live counters. The sitting NEVER stops itself."""
    if fm == 2:
        write("  ⚠ 2 confirmed nonsignal claim-bearing false merges — ZERO MARGIN left.\n")
    elif fm == 3:
        write(
            "  ‼ 3 confirmed — rule 1c FAIL is now certain. CONTINUE TO COMPLETION anyway: "
            "the final rate (3/150 vs 15/150) is the follow-on investigation's first "
            "number.\n"
        )
    elif fm > 3:
        write(f"  ‼ {fm} confirmed nonsignal claim-bearing false merges (FAIL certain).\n")


def _run_evaluation(engine, write, config_sha: str, *, script: str = "") -> None:
    """§3.4: at the end, §3.5 runs — the detector, then a READ of rule 1c.

    ⚠ ``final=False``. Taking the 1c verdict is the owner's separate act
    (``km adjudicate qa-evaluate --final``, ruling 11): it writes the ``adjudication.rule_1c``
    record and flips W1's ``rule_1c_passed``, and a sitting that recorded it as a side effect
    of its last keystroke would decide the certification before the owner had read a number.
    The detector still runs — it NOTIFIES (ruling 5) and its alert row is idempotent.

    ⚠ The window parameters come from ``km.toml``, exactly as ``qa-evaluate`` reads them.
    Calling ``evaluate_window(conn)`` bare would silently use the module DEFAULTS
    (400 / 14), so the sitting's automatic evaluation and the operator's later
    ``km adjudicate qa-evaluate`` could reach different conclusions on the same data —
    the class of divergence this project has paid for twice.
    """
    from km.common.config import load_config

    adj = dict(load_config().toml.get("adjudication") or {})
    with engine.begin() as conn:
        dec = _qa.evaluate_window(
            conn,
            window_n=int(adj.get("qa_window_n", _qa.DEFAULT_WINDOW_N)),
            threshold=int(adj.get("qa_darken_disagreements", _qa.DEFAULT_DARKEN_DISAGREEMENTS)),
            scripts=(script,) if script else None,
        )
        r1c = _qa.evaluate_rule_1c(
            conn,
            final=False,
            # L12 TP-2: the sitting's READ is for the root the newest applying run under this sha attested — the
            # root a later `qa-evaluate --final` will record for (no engine read here either).
            root=_qa.ROOT_NEWEST_ATTESTED,
            pool_target=int(adj.get("rule_1c_pool_target", _qa.DEFAULT_POOL_TARGET)),
            wilson_max=float(adj.get("rule_1c_wilson_max", _qa.DEFAULT_WILSON_MAX)),
            config_sha=config_sha,
            script=script,
        )
    write("\n" + "\n".join(dec.status_lines()) + "\n")
    write("\n".join(r1c.status_lines()) + "\n")
    write(
        "\nThis is a READ. Take the rule-1c verdict yourself when the pool is complete:\n"
        + (
            f"  km adjudicate qa-evaluate --lift-adjudication-fence {script} --final\n"
            if script
            else "  km adjudicate qa-evaluate --final\n"
        )
    )
