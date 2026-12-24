"""Owner sitting tool for the calibration gold (Package 4 §3.2, Lane A / D8).

A terminal loop, because the owner has no frontend serving path (OI-221) and consumes
commands as script files. For each drawn item it prints a six-line digest plus the pack
path, and takes one keystroke:

    a  accept   — the two entities are the SAME referent
    r  reject   — they are DIFFERENT referents
    d  defer    — unsure; recorded as `unsure` gold, item stays open with the note
    n  note     — attach a note to the next verdict
    s  skip     — no verdict at all (not gold, not touched)
    q  quit     — stop; re-running resumes exactly where it left off

**Every verdict goes through the REAL review path** — `_fetch_item(lock=True)` →
`_require_open` → `apply_one_decision` (the single decide route's own effect) → audit, one
transaction per item, with `actor='owner'`. That is what makes the sitting double as real
backlog work rather than a side ledger. A **reject** is his decision that the two differ and,
with `[graph].enabled` on, is recorded as one (OI-1278): no machine joins them again.

**An `accept` performs a REAL merge** (contract §7 Package 4 ruling (1); the sitting is
sequenced after 2b so the merge fan-out — loser page retired, winner page regenerated —
has a render floor to land on). The owner's fallback stays available at the sitting:
``--accepts=defer`` records the accept as gold but writes only a decision note, leaving
the merge for a second confirmation pass.

Resumable and idempotent: an item that already carries a verdict in the local log, or that
is no longer open, is skipped.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from adjudication_gold_draw import load_manifest

#: Human verdict vocabulary of the gold. `unsure` is FIRST-CLASS: the calibration treats a
#: machine abstain on an unsure item as agreement, and excludes a confident machine verdict
#: there from the agreement denominator (§4.1). Coercing unsure into reject would silently
#: manufacture reject-agreement, which is the one rate the gate is strictest about.
VERDICT_ACCEPT = "accept"
VERDICT_REJECT = "reject"
VERDICT_UNSURE = "unsure"

#: D-IMPL-132 precedent, and the single existing `owner`-decided review row.
DEFAULT_ACTOR = "owner"

_KEY_TO_VERDICT = {"a": VERDICT_ACCEPT, "r": VERDICT_REJECT, "d": VERDICT_UNSURE}
#: review action per verdict. `unsure` -> defer: the item STAYS OPEN carrying the note.
_VERDICT_TO_ACTION = {
    VERDICT_ACCEPT: "accept",
    VERDICT_REJECT: "reject",
    VERDICT_UNSURE: "defer",
}


@dataclass
class SittingVerdict:
    pair_key: str
    item_id: str
    verdict: str
    note: str = ""
    decided_at: str = ""
    actor: str = DEFAULT_ACTOR
    stratum: str = ""
    #: What actually happened in the DB — 'merged', 'closed', 'deferred', or
    #: 'accept_deferred' under --accepts=defer. Recorded because "the owner said accept"
    #: and "the merge happened" are different facts and the scorecard needs both.
    effect: str = ""

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)


def digest(item: dict[str, Any], pack_dir: Path) -> str:
    """Six lines: enough to recognise the pair, never enough to decide from."""
    left, right = item["left"], item["right"]
    score = item.get("score")
    return "\n".join(
        [
            f"  LEFT  «{left['canonical_name']}»  [{left['entity_type']}/{left['entity_class']}]"
            f"  {left['status']}  {left['claim_count']} claims",
            f"  RIGHT «{right['canonical_name']}»  [{right['entity_type']}/{right['entity_class']}]"
            f"  {right['status']}  {right['claim_count']} claims",
            f"  stratum {item['stratum']}"
            + (f" · decile {item['decile'] + 1}/9" if item.get("decile") is not None else "")
            + f" · score {score} (⚠ NOT evidence — OI-110)",
            f"  aliases L: {', '.join(a['alias'] for a in left['aliases'][:4]) or '—'}",
            f"  aliases R: {', '.join(a['alias'] for a in right['aliases'][:4]) or '—'}",
            f"  pack: {pack_dir / item['pack_file']}",
        ]
    )


def load_log(path: Path) -> dict[str, SittingVerdict]:
    """Existing verdicts keyed by item_id — the resume cursor."""
    if not path.exists():
        return {}
    out: dict[str, SittingVerdict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            v = SittingVerdict(**json.loads(line))
            out[v.item_id] = v
    return out


def item_is_open(conn, item_id: str) -> bool:
    row = conn.execute(
        sa.text("SELECT status FROM km.review_items WHERE item_id = :i"), {"i": item_id}
    ).scalar_one_or_none()
    return row == "open"


def commit_verdict(
    engine,
    item: dict[str, Any],
    verdict: str,
    *,
    note: str = "",
    actor: str = DEFAULT_ACTOR,
    accepts: str = "apply",
    tell: Callable[[str], None] | None = None,
) -> str:
    """Commit ONE verdict through the real review path. Returns what actually happened.

    ``tell`` is given, once it is committed, what he must know of his own merge: each record of 'these two are
    different' that still stands, its effect and the command that lifts it (D-2799). Never called where none does.

    One transaction per item — the `POST /admin/review/batch` per-item isolation contract.
    The `FOR UPDATE` in `_fetch_item` is what closes the double-decide race, so it is taken
    here for exactly the same reason a concurrent human decide would take it.
    """
    from km.api.deps import audit
    from km.api.review import DecideBody, _fetch_item, _require_open, apply_one_decision

    action = _VERDICT_TO_ACTION[verdict]
    effect = {"accept": "merged", "reject": "closed", "defer": "deferred"}[action]
    if verdict == VERDICT_ACCEPT and accepts == "defer":
        # AD-D fallback: record the gold verdict, do NOT perform the merge yet.
        action, effect = "defer", "accept_deferred"

    full_note = f"{actor} (adjudication calibration gold, {verdict}): {note}".strip()[:500]
    with engine.begin() as conn:
        db_item = _fetch_item(conn, uuid.UUID(item["item_id"]), lock=True)
        _require_open(db_item)
        body = DecideBody(action=action, note=full_note)
        standing = apply_one_decision(conn, db_item, body, actor=actor)
        audit(
            conn,
            actor=actor,
            action="review.decide",
            ref={
                "item_id": item["item_id"],
                "kind": db_item["kind"],
                "action": action,
                "note": body.note,
            },
        )
        audit(
            conn,
            actor=actor,
            action="adjudication.gold_verdict",
            ref={
                "item_id": item["item_id"],
                "pair_key": item["pair_key"],
                "stratum": item["stratum"],
                "verdict": verdict,
                "effect": effect,
                "note": note,
                "prior_state": {
                    "left": item["left_entity_id"],
                    "right": item["right_entity_id"],
                    "left_status": item["left"]["status"],
                    "right_status": item["right"]["status"],
                },
            },
        )
    for n in standing if tell is not None else ():
        tell(n["message"])
    return effect


def run_sitting(
    engine,
    items: list[dict[str, Any]],
    *,
    pack_dir: Path,
    log_path: Path,
    read: Callable[[str], str],
    write: Callable[[str], None],
    actor: str = DEFAULT_ACTOR,
    accepts: str = "apply",
) -> list[SittingVerdict]:
    """The sitting loop, with I/O injected so it is testable without a terminal."""
    done = load_log(log_path)
    pending = ""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with engine.connect() as probe:
        todo = [i for i in items if i["item_id"] not in done and item_is_open(probe, i["item_id"])]

    write(
        f"{len(done)} already recorded · {len(todo)} to go · actor {actor} · accepts={accepts}\n"
        "keys: [a]ccept  [r]eject  [d]efer/unsure  [n]ote  [s]kip  [q]uit\n"
    )
    recorded: list[SittingVerdict] = []
    for n, item in enumerate(todo, 1):
        write(f"\n--- {n}/{len(todo)} ---\n{digest(item, pack_dir)}\n")
        while True:
            key = (read("verdict [a/r/d/n/s/q]: ") or "").strip().lower()[:1]
            if key == "n":
                pending = read("note: ").strip()
                continue
            if key == "q":
                write(f"\nstopped — {len(recorded)} recorded this session; re-run to resume\n")
                return recorded
            if key == "s":
                break
            if key in _KEY_TO_VERDICT:
                verdict = _KEY_TO_VERDICT[key]
                effect = commit_verdict(
                    engine,
                    item,
                    verdict,
                    note=pending,
                    actor=actor,
                    accepts=accepts,
                    tell=lambda m: write(f"  !! {m}\n"),
                )
                sv = SittingVerdict(
                    pair_key=item["pair_key"],
                    item_id=item["item_id"],
                    verdict=verdict,
                    note=pending,
                    decided_at=datetime.now(UTC).isoformat(),
                    actor=actor,
                    stratum=item["stratum"],
                    effect=effect,
                )
                # Append-and-flush per verdict: a crash at item 190 must not cost 189
                # decisions of the owner's time.
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(sv.to_json() + "\n")
                    fh.flush()
                recorded.append(sv)
                pending = ""
                write(f"  -> {verdict} ({effect})\n")
                break
            write("  ? expected one of a/r/d/n/s/q\n")
    write(f"\ndone — {len(recorded)} recorded this session ({len(done) + len(recorded)} total)\n")
    return recorded


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gold", type=Path, default=Path("eval/reports/session-39/adjudication-gold"))
    ap.add_argument(
        "--log", type=Path, default=None, help="verdict log (default: <gold>/verdicts.jsonl)"
    )
    ap.add_argument("--actor", default=DEFAULT_ACTOR)
    ap.add_argument(
        "--accepts",
        choices=("apply", "defer"),
        default="apply",
        help="apply = an accept performs the REAL merge (ratified default); "
        "defer = record the gold verdict and leave the merge to a confirmation pass",
    )
    ap.add_argument("--limit", type=int, default=None, help="stop after N items (a short sitting)")
    args = ap.parse_args(argv)

    _, items = load_manifest(args.gold / "manifest.jsonl")
    if args.limit:
        items = items[: args.limit]
    dsn = os.environ["KM_DATABASE_URL"]
    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    )
    run_sitting(
        engine,
        items,
        pack_dir=args.gold,
        log_path=args.log or (args.gold / "verdicts.jsonl"),
        read=input,
        write=lambda s: (sys.stdout.write(s), sys.stdout.flush()) and None,
        actor=args.actor,
        accepts=args.accepts,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
