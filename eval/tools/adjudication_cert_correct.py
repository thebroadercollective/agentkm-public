"""Owner keystroke corrections to the certification sitting (session 44, 2026-08-21).

The owner IS the gold. Two verdicts were mis-keyed during the 450-item cert sitting and
reported by the owner immediately after it closed, BEFORE any machine verdict was read:

- rank 241 (`bf2b8c27…`, twin_sweep) — recorded `reject`, intended `accept`.
- rank 274 (`6661de70…`, resolver:middle_band) — recorded `accept`, intended `reject`.

Rules of the correction (transparent, reversible, through the real paths):
1. The sitting log is APPEND-ONLY: the original rows stay; a corrected row with a
   `correction_of` note is appended. Every consumer (sit resume, export, scorecard) keys
   verdicts last-wins by item_id, so the corrected row governs — and the original is on
   the record. `corrections.jsonl` journals both states side by side.
2. DB reconciliation uses the reviewed paths only:
   - 274 accept→reject: `unmerge_entities` replays the `entity.merge` audit row (the
     NFR-5-drilled reversal, same code as `km entities unmerge`), then the review item's
     decision is re-labelled `reject` (it stays `decided`; reject has no other effect).
   - 241 reject→accept: the review item is re-opened, then `commit_verdict(accept)` —
     the sit tool's own path — performs the merge and writes the same audit rows a
     first-time accept would.
   Both steps write an `adjudication.gold_verdict_correction` audit row.
3. Preconditions are asserted; any mismatch refuses before writing anything.

Attempt-aware since session 45 (review MF-1). ``--attempt`` selects the gold directory
from ``adjudication_cert_draw.ATTEMPTS`` and is cross-checked against the gold
manifest header's ``attempt`` field; ``--corrections <file.json>`` REPLACES the
hardcoded cert-1 list. ``--attempt cert-s43`` with no ``--corrections`` is byte-identical
to the pre-session-45 tool; any later attempt REQUIRES ``--corrections``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa
from adjudication_cert_draw import ATTEMPTS
from adjudication_gold_sit import SittingVerdict, commit_verdict, load_log

#: Attempt 1's gold. Kept as a module constant: the pre-session-45 default.
GOLD = ATTEMPTS["cert-s43"].out
ACTOR = "owner"

#: The attempt a gold manifest belongs to when its header carries no ``attempt`` key —
#: cert-1's header predates the field, so "missing" means attempt 1, never "any".
DEFAULT_ATTEMPT = "cert-s43"

#: The trailing clause of the correction note when a record carries no ``reason``.
#: This is cert-1's wording; keeping it as the default keeps attempt 1 byte-identical.
DEFAULT_REASON = (
    "reported by the owner immediately after the sitting, before any machine verdict was read"
)

#: Order (review SHOULD-2): 274 first — ONE guarded transaction that cannot half-apply —
#: then 241, whose reopen + commit_verdict span two transactions (the only failure window;
#: recovery = call commit_verdict(accept) directly on the re-opened item).
CORRECTIONS = [
    {
        "rank": 274,
        "item_id": "6661de70-d5e0-496f-b196-e3c57ecf6329",
        "recorded": "accept",
        "intended": "reject",
        "merge_audit_id": 477958,
    },
    {
        "rank": 241,
        "item_id": "bf2b8c27-314a-4d68-93c8-94c9d607b7f0",
        "recorded": "reject",
        "intended": "accept",
    },
]

VERDICTS = {"accept", "reject"}
_PACK_RANK = re.compile(r"^pack-(\d+)-")


class CorrectionError(ValueError):
    """A correction record or file that the tool refuses to act on."""


def gold_dir_for(attempt: str, explicit: Path | None = None) -> Path:
    """The gold directory of ``attempt`` — the pinned ``Attempt.out``, unless overridden."""
    if explicit is not None:
        return explicit
    return ATTEMPTS[attempt].out


def manifest_header(gold: Path) -> dict:
    """The gold manifest's header row (the first ``_header`` line), or ``{}``."""
    for line in (gold / "manifest.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("_header"):
            return row
    return {}


def manifest_attempt(gold: Path) -> str:
    """Which attempt this gold belongs to. A header without ``attempt`` = cert-1."""
    return str(manifest_header(gold).get("attempt") or DEFAULT_ATTEMPT)


def load_corrections(path: Path) -> list[dict]:
    """Parse a ``--corrections`` file: a JSON list of ``{item_id, from, to, reason}``.

    ``merge_audit_id`` is optional in the file but REQUIRED for a ``to: "reject"``
    record (the reversal replays that exact ``entity.merge`` audit row); ``rank`` is
    optional and derived from the manifest's ``pack_file`` when absent.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CorrectionError(f"corrections file not found: {path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise CorrectionError(f"corrections file {path}: {type(exc).__name__}: {exc}") from exc
    if not isinstance(data, list) or not data:
        raise CorrectionError(f"corrections file {path} must be a non-empty JSON list")
    if not all(isinstance(r, dict) for r in data):
        raise CorrectionError(f"corrections file {path}: every record must be an object")
    return data


def resolve_corrections(attempt: str, path: Path | None) -> list[dict]:
    """The correction records to act on: the file's, or cert-1's hardcoded list.

    Only ``cert-s43`` has a hardcoded list; every other attempt MUST pass a file.
    """
    if path is not None:
        return load_corrections(path)
    if attempt != DEFAULT_ATTEMPT:
        raise CorrectionError(f"--corrections is required for attempt {attempt!r}")
    return CORRECTIONS


def normalize_correction(rec: dict, manifest: dict[str, dict]) -> dict:
    """One correction record in the tool's internal shape, validated against the manifest.

    Accepts the file spelling (``from``/``to``/``reason``) and the internal spelling
    (``recorded``/``intended``) interchangeably, so the hardcoded cert-1 list and a
    ``--corrections`` file drive exactly the same records.
    """
    item_id = rec.get("item_id")
    if not item_id or item_id not in manifest:
        raise CorrectionError(f"item_id {item_id!r} is not in this gold's manifest")
    recorded = rec.get("recorded", rec.get("from"))
    intended = rec.get("intended", rec.get("to"))
    if recorded not in VERDICTS or intended not in VERDICTS:
        raise CorrectionError(
            f"{item_id}: from/to must each be one of {sorted(VERDICTS)} "
            f"(got {recorded!r} -> {intended!r})"
        )
    if recorded == intended:
        raise CorrectionError(f"{item_id}: from == to ({recorded!r}) is not a correction")
    pack_file = manifest[item_id].get("pack_file") or ""
    m = _PACK_RANK.match(pack_file)
    rank = rec.get("rank")
    if rank is None:
        if not m:
            raise CorrectionError(f"{item_id}: cannot derive a rank from pack_file {pack_file!r}")
        rank = int(m.group(1))
    merge_audit_id = rec.get("merge_audit_id")
    if intended == "reject" and merge_audit_id is None:
        raise CorrectionError(
            f"{item_id}: an accept->reject correction needs `merge_audit_id` "
            "(the entity.merge audit row the reversal replays)"
        )
    out = {
        "rank": int(rank),
        "item_id": item_id,
        "recorded": recorded,
        "intended": intended,
        "reason": str(rec.get("reason") or DEFAULT_REASON),
    }
    if merge_audit_id is not None:
        out["merge_audit_id"] = merge_audit_id
    return out


def _manifest(gold: Path) -> dict[str, dict]:
    rows = [json.loads(ln) for ln in (gold / "manifest.jsonl").read_text().splitlines() if ln]
    return {r["item_id"]: r for r in rows if not r.get("_header")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--attempt", default=DEFAULT_ATTEMPT, choices=sorted(ATTEMPTS))
    ap.add_argument("--gold", type=Path, default=None, help="defaults to the attempt's gold dir")
    ap.add_argument(
        "--corrections",
        type=Path,
        default=None,
        help="JSON list of {item_id, from, to, reason}; REPLACES the hardcoded cert-1 list "
        "and is REQUIRED for any attempt other than cert-s43",
    )
    ap.add_argument("--apply", action="store_true", help="write; default is a dry-run")
    args = ap.parse_args(argv)

    # Pure resolution + refusals FIRST: nothing here reads the environment or the DB,
    # so an operator error is reported before any connection is opened.
    args.gold = gold_dir_for(args.attempt, args.gold)
    try:
        raw_corrections = resolve_corrections(args.attempt, args.corrections)
    except CorrectionError as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 2
    if not (args.gold / "manifest.jsonl").exists():
        print(f"refusing: {args.gold / 'manifest.jsonl'} does not exist", file=sys.stderr)
        return 2
    found = manifest_attempt(args.gold)
    if found != args.attempt:
        print(
            f"refusing: {args.gold} is attempt {found!r}, not {args.attempt!r} "
            "(the gold and the selected attempt must agree)",
            file=sys.stderr,
        )
        return 2
    manifest = _manifest(args.gold)
    try:
        corrections = [normalize_correction(r, manifest) for r in raw_corrections]
    except CorrectionError as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 2

    dsn = os.environ["KM_DATABASE_URL"]
    if "/km_test" in dsn or "/km_e2e" in dsn:
        print("refusing: corrections apply to production km only", file=sys.stderr)
        return 2
    from km.claims.compare import interval_compare_enabled
    from km.claims.merge import unmerge_entities
    from km.claims.resolve import _polarity_fold_enabled
    from km.common.config import load_config
    from km.graph.contract.levers import graph_levers

    _toml = load_config().toml
    fold = _polarity_fold_enabled(_toml)
    # OI-147: the interval identity flag travels with the fold (see km.claims.merge).
    intervals = interval_compare_enabled(_toml)
    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )
    log_path = args.gold / "verdicts.jsonl"
    log = load_log(log_path)
    corr_path = args.gold / "corrections.jsonl"
    if corr_path.exists():
        print(f"refusing: {corr_path} exists — corrections already applied", file=sys.stderr)
        return 2

    # ---- preconditions (all of them, before any write) -----------------------------
    with engine.connect() as conn:
        conn.execute(sa.text("SET statement_timeout = '30s'"))
        for c in corrections:
            item = manifest[c["item_id"]]
            assert item["pack_file"].startswith(f"pack-{c['rank']:03d}-"), item["pack_file"]
            v = log[c["item_id"]]
            if v.verdict != c["recorded"]:
                print(f"refusing: rank {c['rank']} log says {v.verdict!r}", file=sys.stderr)
                return 2
            st = conn.execute(
                sa.text("SELECT status, decision FROM km.review_items WHERE item_id = :i"),
                {"i": c["item_id"]},
            ).one()
            if st.status != "decided" or st.decision.get("action") != c["recorded"]:
                print(f"refusing: rank {c['rank']} item state {st}", file=sys.stderr)
                return 2
            if c["intended"] == "reject":
                a = conn.execute(
                    sa.text("SELECT action, ref FROM km.audit_log WHERE id = :i"),
                    {"i": c["merge_audit_id"]},
                ).one()
                if a.action != "entity.merge" or {a.ref["winner"], a.ref["loser"]} != {
                    item["left_entity_id"],
                    item["right_entity_id"],
                }:
                    print(f"refusing: audit {c['merge_audit_id']} is not this pair's merge")
                    return 2
                lo = conn.execute(
                    sa.text("SELECT status, merged_into FROM km.entities WHERE entity_id = :e"),
                    {"e": a.ref["loser"]},
                ).one()
                if lo.status != "merged" or str(lo.merged_into) != a.ref["winner"]:
                    print(f"refusing: loser not merged into winner ({lo})", file=sys.stderr)
                    return 2
            else:
                for side in ("left_entity_id", "right_entity_id"):
                    es = conn.execute(
                        sa.text("SELECT status FROM km.entities WHERE entity_id = :e"),
                        {"e": item[side]},
                    ).scalar_one()
                    if es == "merged":
                        print(f"refusing: rank {c['rank']} {side} already merged", file=sys.stderr)
                        return 2
            print(
                f"rank {c['rank']} {c['item_id'][:8]} {item['stratum']} "
                f"signal_class={item['signal_class']} claims={item['combined_claims']}: "
                f"{c['recorded']} -> {c['intended']}  [preconditions OK]"
            )
    if not args.apply:
        print("dry-run: nothing written")
        return 0

    # ---- apply ----------------------------------------------------------------------
    from km.api.deps import audit

    now = datetime.now(UTC).isoformat()
    journal: list[dict] = []
    for c in corrections:
        item = manifest[c["item_id"]]
        original = log[c["item_id"]]
        note = (
            f"OWNER KEYSTROKE CORRECTION {now}: recorded {c['recorded']} at "
            f"{original.decided_at}, intended {c['intended']} ({c['reason']})"
        )
        if c["intended"] == "reject":
            with engine.begin() as conn:
                a = conn.execute(
                    sa.text("SELECT ref FROM km.audit_log WHERE id = :i"),
                    {"i": c["merge_audit_id"]},
                ).one()
                unmerge_entities(
                    conn,
                    audit_ref=dict(a.ref),
                    actor=ACTOR,
                    by="run",  # the controller's ruling: D-2268 O-7, D-2275, D-2287
                    graph=graph_levers(_toml),
                    fold=fold,
                    intervals=intervals,
                )
                conn.execute(
                    sa.text(
                        "UPDATE km.review_items SET decision = decision || :d "
                        "WHERE item_id = :i AND status = 'decided'"
                    ),
                    {
                        "i": c["item_id"],
                        "d": json.dumps(
                            {
                                "action": "reject",
                                "note": f"{ACTOR} (adjudication calibration gold, reject): {note}"[
                                    :500
                                ],
                                "corrected_from": "accept",
                                "unmerged_audit_id": c["merge_audit_id"],
                            }
                        ),
                    },
                )
                audit(
                    conn,
                    actor=ACTOR,
                    action="adjudication.gold_verdict_correction",
                    ref={
                        "item_id": c["item_id"],
                        "pair_key": item["pair_key"],
                        "recorded": "accept",
                        "corrected": "reject",
                        "unmerged_audit_id": c["merge_audit_id"],
                        "note": note,
                    },
                )
            effect = "unmerged+closed"
        else:
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "UPDATE km.review_items SET status = 'open', decision = NULL, "
                        "decided_by = NULL, decided_at = NULL WHERE item_id = :i"
                    ),
                    {"i": c["item_id"]},
                )
                audit(
                    conn,
                    actor=ACTOR,
                    action="adjudication.gold_verdict_correction",
                    ref={
                        "item_id": c["item_id"],
                        "pair_key": item["pair_key"],
                        "recorded": "reject",
                        "corrected": "accept",
                        "step": "reopened for re-decide via the review path",
                        "note": note,
                    },
                )
            effect = commit_verdict(engine, item, "accept", note=note, actor=ACTOR, accepts="apply")
        corrected = SittingVerdict(
            pair_key=item["pair_key"],
            item_id=c["item_id"],
            verdict=c["intended"],
            note=note,
            decided_at=now,
            actor=ACTOR,
            stratum=item["stratum"],
            effect=effect,
        )
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(corrected.to_json() + "\n")
        journal.append(
            {
                "rank": c["rank"],
                "item_id": c["item_id"],
                "pair_key": item["pair_key"],
                "signal_class": item["signal_class"],
                "original": original.__dict__,
                "corrected": corrected.__dict__,
            }
        )
        print(f"rank {c['rank']}: {c['recorded']} -> {c['intended']} applied, effect={effect}")
    with corr_path.open("w", encoding="utf-8") as fh:
        for j in journal:
            fh.write(json.dumps(j, ensure_ascii=False) + "\n")
    print(f"journal -> {corr_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
