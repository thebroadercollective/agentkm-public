"""R-110-17 (b') onboarding: propose and approve a deployment's keyword-language set (session 111, lane r2 row 4).

The ENABLED set = ``[retrieval.redesign] keyword_languages`` (the first-class retrieval set, R-110-4) ∪
``keyword_languages_extra`` (the deployment's corpus-driven additions). This module PROPOSES the additions from the
deployment's own corpus census and RECORDS an admin's approval in ``km.audit_log``. It never edits km.toml (the
approved set's only runtime source — decision D-r2-1 option (a)); the approver applies the km.toml line the command
prints, and km-api's boot check (``resolve_keyword_plan``) refuses an unrecognisable set.

PROPOSAL = the first-class set ∪ {capability-tier-1 codes outside it whose active-or-degraded documents >= threshold}.
Tier-2/3 codes clearing the threshold are listed as DEVELOPMENT WORK, never proposed. Threshold: a PRE-REGISTERED default
of 20 documents (RD H D6's example; probe q02: no language sits between 8 and 22 documents today, so any threshold in
(8, 22] proposes exactly {de}); km.toml-only override ``[retrieval.redesign] keyword_extra_min_documents``.

GERMAN is the untreated control of the first-class keyword optimisation (RD D6, R-110-17 item 3): it is proposed when it
clears the threshold, flagged, and must not be approved before lane PK's en->de control reading. ``approve`` refuses it
without ``--control-read``.

Change-triggered, never a timer (D-IMPL-200): run at onboarding and on a corpus-language change.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from km.common.config import cfg_value
from km.retrieval.keyword_langs import capability_table, resolve_keyword_plan

DEFAULT_MIN_DOCUMENTS = 20
APPROVAL_ACTION = "retrieval.keyword_languages_approved"
#: Codes whose enabling spends an UNTREATED control of the first-class keyword optimisation (RD D6 / R-110-17 item 3).
UNTREATED_CONTROLS: dict[str, str] = {
    "de": "untreated control (RD D6 / R-110-17 item 3): do NOT approve before lane PK's en->de control reading",
}


def min_documents(cfg: dict) -> int:
    v = cfg_value(
        cfg, "retrieval.redesign.keyword_extra_min_documents", default=DEFAULT_MIN_DOCUMENTS
    )
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise ValueError(
            f"retrieval.redesign.keyword_extra_min_documents={v!r} — must be an int >= 1"
        )
    return v


def read_census(conn: Any) -> dict[str, dict[str, int]]:
    """Per-language document and eligible-chunk counts, inside a READ ONLY transaction the caller opened.

    Two small GROUP BYs (km.documents ~1k rows; chunks by the pinned eligibility predicate) — no vector column."""
    ro = conn.execute(text("SELECT current_setting('transaction_read_only')")).scalar()
    if ro != "on":
        raise RuntimeError("read_census must run inside a READ ONLY transaction (OI-201)")
    conn.execute(text("SET LOCAL statement_timeout = '30s'"))
    return census_counts(conn)


def census_counts(conn: Any) -> dict[str, dict[str, int]]:
    """The census statements themselves (``read_census`` guards them; tests call this on a seeded rolled-back txn)."""
    out: dict[str, dict[str, int]] = {}
    for r in conn.execute(
        text(
            "SELECT language, count(*) FILTER (WHERE status IN ('active', 'degraded')) AS docs"
            "  FROM km.documents GROUP BY language"
        )
    ).all():
        out.setdefault(str(r.language), {"docs": 0, "chunks": 0})["docs"] = int(r.docs)
    for r in conn.execute(
        text(
            "SELECT c.language, count(*) AS chunks FROM km.chunks c JOIN km.documents d USING (doc_id)"
            " WHERE c.retrievable AND NOT c.graphic_dropped AND d.status IN ('active', 'degraded')"
            " GROUP BY c.language"
        )
    ).all():
        out.setdefault(str(r.language), {"docs": 0, "chunks": 0})["chunks"] = int(r.chunks)
    return dict(sorted(out.items()))


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Proposal:
    first_class: tuple[str, ...]
    first_class_from_km_toml: bool
    proposed_extra: tuple[str, ...]
    development_work: tuple[str, ...]
    flags: dict[str, str]
    threshold: int
    census: dict[str, dict[str, int]]
    table: dict[str, dict[str, Any]]
    current_extra: tuple[str, ...]

    @property
    def census_sha256(self) -> str:
        return _sha(self.census)

    @property
    def table_sha256(self) -> str:
        return _sha(self.table)


#: R-110-4's ruled first-class retrieval set (fa later). The proposal's REFERENCE when km.toml does not yet carry
#: ``keyword_languages`` (the lever lands OFF), so the owner's four are never proposed as corpus-driven "extras".
RULED_FIRST_CLASS: tuple[str, ...] = ("en", "ru", "zh", "es")
#: Codes RULED into the first-class keyword set that go on WITH their first-class change, never as a corpus extra
#: (session 142 lane fa-search; FA-FC-A item 6). The proposal flags such a code once it clears the threshold and proposes
#: nothing for it; an approval naming it is refused. Not added to RULED_FIRST_CLASS: that is the reference set while
#: km.toml carries no keyword_languages, and the first-class change writes keyword_languages itself.
RULED_WITH_FIRST_CLASS: dict[str, str] = {
    "fa": (
        "ruled into the first-class keyword set by R-142-23: it goes on in keyword_languages WITH the first-class "
        "change ([languages].first_class), never as a corpus-driven extra"
    ),
}


def propose(cfg: dict, census: dict[str, dict[str, int]]) -> Proposal:
    plan = resolve_keyword_plan(cfg)
    table = capability_table(cfg)
    threshold = min_documents(cfg)
    first = plan.languages or RULED_FIRST_CLASS
    cleared = [c for c, n in census.items() if n["docs"] >= threshold and c not in first]
    ruled = [c for c in cleared if c in RULED_WITH_FIRST_CLASS]
    clearing = [c for c in cleared if c not in RULED_WITH_FIRST_CLASS]
    proposed = tuple(sorted(c for c in clearing if table.get(c, {}).get("tier") == 1))
    dev = tuple(sorted(c for c in clearing if c in table and table[c]["tier"] != 1))
    flags = {c: UNTREATED_CONTROLS[c] for c in proposed if c in UNTREATED_CONTROLS}
    flags.update({c: RULED_WITH_FIRST_CLASS[c] for c in sorted(ruled)})
    return Proposal(
        first_class=first,
        first_class_from_km_toml=bool(plan.languages),
        proposed_extra=proposed,
        development_work=dev,
        flags=flags,
        threshold=threshold,
        census=census,
        table=table,
        current_extra=plan.extra,
    )


def latest_approval(conn: Any) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT id, ts, actor, ref FROM km.audit_log WHERE action = :a ORDER BY id DESC LIMIT 1"
        ),
        {"a": APPROVAL_ACTION},
    ).one_or_none()
    if row is None:
        return None
    return {"id": int(row.id), "ts": str(row.ts), "actor": row.actor, "ref": row.ref}


def approval_refusal(p: Proposal, codes: tuple[str, ...], *, control_read: bool) -> str | None:
    for c in codes:
        if c in RULED_WITH_FIRST_CLASS:
            return f"{c!r}: {RULED_WITH_FIRST_CLASS[c]}"
        tier = p.table.get(c, {}).get("tier")
        if tier != 1:
            return f"{c!r} is not keyword-capable (capability tier {tier}); it is development work, not a deployment act"
        if not p.table[c]["recognisable"]:
            return (
                f"{c!r} is capable but NOT recognisable by query detection under this km.toml (add it to "
                "[languages].query_detect_extra first): km-api's boot check would refuse the approved set"
            )
        if c in p.first_class:
            return f"{c!r} is already in keyword_languages (the first-class set) — the extra set holds ADDITIONS only"
        if c in UNTREATED_CONTROLS and not control_read:
            return f"{c!r}: {UNTREATED_CONTROLS[c]} (pass --control-read once that reading exists)"
    if len(set(codes)) != len(codes):
        return "duplicate code in --codes"
    return None


def write_approval(
    conn: Any, p: Proposal, codes: tuple[str, ...], *, actor: str, reason: str, control_read: bool
) -> int:
    """ONE audit row recording the approved extra set and everything it was decided on."""
    ref = {
        "approved_extra": list(codes),
        "proposal": list(p.proposed_extra),
        "first_class": list(p.first_class),
        "km_toml_extra_at_approval": list(p.current_extra),
        "threshold_min_documents": p.threshold,
        "census": p.census,
        "census_sha256": p.census_sha256,
        "capability_tiers": {c: r["tier"] for c, r in p.table.items()},
        "capability_table_sha256": p.table_sha256,
        "control_read": control_read,
        "reason": reason,
        "via": "cli",
    }
    return int(
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
            ),
            {"a": actor, "ac": APPROVAL_ACTION, "r": json.dumps(ref, sort_keys=True)},
        ).scalar_one()
    )


def km_toml_line(codes: tuple[str, ...]) -> str:
    return "keyword_languages_extra = [" + ", ".join(f'"{c}"' for c in codes) + "]"
