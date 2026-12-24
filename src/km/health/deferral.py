"""R-142-104 (3) / km-health H1 — the audited DEFERRAL of a health check's FAIL.

WHY. ``lang.spot_check_due`` FAILs whenever a supported language past the chunk threshold has no
current spot-check row. On this box that state is OWNER-DEFERRED (the Spanish spot check moved to
Wave 10 by R-142-95; OI-471 waits on a policy-S pin), so the check FAILed on every run and
``km-health.service`` stayed red — "a unit that is permanently failed is a unit nobody reads" — and
the red hid a genuinely new FAIL (embed.canary, 2026-11-11..14; UNITS-DIAG section 2). The owner
ruled H1: an audited deferral record (ruling + expiry and/or trigger) turns the FAIL into a WARN
while the deferral holds; it FAILs again on expiry or when the trigger fires.

THE RECORD. One append-only ``km.audit_log`` row, ``action = 'health.deferral'``, written ONLY by
``km health-defer`` (dry-run by default, ``--apply`` writes; the actor is required, never
defaulted). ``ref`` carries the check id, the ruling, the reason, the optional expiry date and the
TRIGGER FIGURES: the per-language chunk counts the check read at write time. The newest row per
check wins; a newer row with ``revoked = true`` ends the deferral. Nothing is ever UPDATEd.

WHAT A DEFERRAL HOLDS FOR — and what it never hides:

* only the languages it NAMES, and each only while its live chunk count is <= the recorded figure
  (the trigger: the corpus moved, so the deferral's premise is stale);
* only until the expiry date (inclusive, UTC) when one is recorded;
* never a STALE spot-check row (an extractor flip retires a row — a new condition, not the
  deferred one) and never a language the record does not name.

Anything outside it reads FAIL exactly as before, with the deferral and the reason it lapsed in
the detail. The deferred reading is WARN, never OK: the signal stays visible (``measured``
carries the due set AND the deferral), only the unit's exit code stops carrying it.

The read is index-backed (migration 0072's partial index on the literal action, the 0038/0045
shape): ``km.audit_log`` is ~510k rows, and an unindexed read is the OI-201 cost class.
"""

from __future__ import annotations

import datetime as _dt
import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

__all__ = [
    "DEFERRABLE_CHECKS",
    "DEFERRAL_ACTION",
    "Deferral",
    "DeferralRefused",
    "DeferralVerdict",
    "evaluate",
    "read_deferral",
    "write_deferral",
]

#: The audit action. ⚠ Migration 0072's partial-index predicate is the SAME literal; the reader
#: below inlines it (a bound parameter defeats a partial index — store.py's session-57 finding).
DEFERRAL_ACTION = "health.deferral"

#: The checks a deferral may name. CLOSED, deny by default: a deferral is an owner-ruled carve-out
#: and each check that accepts one must implement :func:`evaluate`'s semantics itself.
DEFERRABLE_CHECKS: tuple[str, ...] = ("lang.spot_check_due",)

_READ_SQL = text(
    "SELECT id, ts, actor, ref FROM km.audit_log"
    " WHERE action = 'health.deferral' AND ref->>'check_id' = :c"
    # REVIEW N1: only a row the audited CLI wrote counts; a hand-INSERTed row is inert.
    " AND ref->>'via' = 'km health-defer'"
    " ORDER BY id DESC LIMIT 1"
)
DEFERRAL_VIA = "km health-defer"
assert DEFERRAL_ACTION == "health.deferral"  # the literal above and 0072's predicate
assert DEFERRAL_VIA in str(_READ_SQL)  # the reader honours only rows the CLI wrote (N1)

_INSERT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref)"
    " VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id"
)


class DeferralRefused(ValueError):
    """The write was refused; the message says why. Nothing was written."""


@dataclass(frozen=True)
class Deferral:
    """The newest ``health.deferral`` row for one check. Data only."""

    audit_id: int
    ts: Any
    actor: str
    check_id: str
    ruling: str
    reason: str
    expires: _dt.date | None
    #: language -> the chunk count recorded at write time (the trigger figure).
    languages: dict[str, int] = field(default_factory=dict)
    revoked: bool = False

    def as_measured(self) -> dict[str, Any]:
        return {
            "audit_id": self.audit_id,
            "ts": self.ts.isoformat() if isinstance(self.ts, _dt.datetime) else self.ts,
            "actor": self.actor,
            "ruling": self.ruling,
            "reason": self.reason,
            "expires": self.expires.isoformat() if self.expires else None,
            "languages": dict(self.languages),
            "revoked": self.revoked,
        }


@dataclass(frozen=True)
class DeferralVerdict:
    """What a deferral does to one reading. ``deferred`` languages read WARN; ``lapsed`` names
    every reason a flagged item is NOT covered (each still FAILs)."""

    deferred: dict[str, int]
    lapsed: list[str]

    @property
    def holds(self) -> bool:
        """True when the deferral covers EVERY flagged item: the check reads WARN."""
        return bool(self.deferred) and not self.lapsed


def _parse_date(value: Any) -> _dt.date | None:
    if value in (None, ""):
        return None
    return _dt.date.fromisoformat(str(value))


def read_deferral(conn: Any, check_id: str) -> Deferral | None:
    """The newest deferral row for ``check_id``, or None. Read-only; raises on a DB error (the
    caller decides — the check treats an unreadable deferral as NO deferral: fail-safe)."""
    row = conn.execute(_READ_SQL, {"c": check_id}).mappings().first()
    if row is None:
        return None
    ref = row["ref"]
    if isinstance(ref, str):
        ref = json.loads(ref)
    ref = ref if isinstance(ref, dict) else {}
    trigger = ref.get("trigger")
    langs_raw = trigger.get("languages") if isinstance(trigger, dict) else None
    languages = (
        {str(k): int(v) for k, v in langs_raw.items()} if isinstance(langs_raw, dict) else {}
    )
    return Deferral(
        audit_id=int(row["id"]),
        ts=row["ts"],
        actor=str(row["actor"] or ""),
        check_id=str(ref.get("check_id") or check_id),
        ruling=str(ref.get("ruling") or ""),
        reason=str(ref.get("reason") or ""),
        expires=_parse_date(ref.get("expires")),
        languages=languages,
        revoked=bool(ref.get("revoked")),
    )


def evaluate(
    deferral: Deferral | None,
    due: dict[str, int],
    stale: dict[str, Any],
    today: _dt.date,
) -> DeferralVerdict:
    """Apply ``deferral`` to a ``due_languages`` reading (PURE).

    A language in ``due`` is deferred iff the deferral is live (present, not revoked, not past its
    expiry), names it, and its live count is <= the recorded figure. Every other flagged item —
    a due language not named or grown past its figure, and EVERY stale language — is a lapse.
    """
    if deferral is None:
        return DeferralVerdict(deferred={}, lapsed=[])
    if deferral.revoked:
        return DeferralVerdict(
            deferred={}, lapsed=[f"deferral {deferral.ruling} revoked (audit {deferral.audit_id})"]
        )
    if deferral.expires is not None and today > deferral.expires:
        return DeferralVerdict(
            deferred={},
            lapsed=[f"deferral {deferral.ruling} expired on {deferral.expires.isoformat()}"],
        )
    deferred: dict[str, int] = {}
    lapsed: list[str] = []
    for code, n in sorted(due.items()):
        recorded = deferral.languages.get(code)
        if recorded is None:
            lapsed.append(f"{code} not named by deferral {deferral.ruling}")
        elif n > recorded:
            lapsed.append(
                f"{code} grew past its recorded {recorded} chunks (now {n}) — trigger fired"
            )
        else:
            deferred[code] = n
    for code in sorted(stale):
        lapsed.append(f"{code} STALE — a deferral never covers a stale spot-check row")
    return DeferralVerdict(deferred=deferred, lapsed=lapsed)


def write_deferral(
    conn: Any,
    *,
    check_id: str,
    ruling: str,
    reason: str,
    actor: str,
    due: dict[str, int],
    expires: _dt.date | None = None,
    languages: list[str] | None = None,
    revoke: bool = False,
    today: _dt.date | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Build (and with ``apply`` write) ONE ``health.deferral`` row. Returns the row's ``ref``
    plus ``audit_id`` (None on a dry run).

    ``due`` is the check's LIVE reading at write time (``due_languages(...).due``); the trigger
    figures are taken from it, never typed. ``languages`` restricts the deferral to a subset
    (default: every due language). Refusals raise :class:`DeferralRefused` before any write.
    """
    if check_id not in DEFERRABLE_CHECKS:
        raise DeferralRefused(
            f"{check_id!r} accepts no deferral (deferrable: {', '.join(DEFERRABLE_CHECKS)})"
        )
    for name, value in (("ruling", ruling), ("reason", reason), ("actor", actor)):
        if not (value and value.strip()):
            raise DeferralRefused(f"--{name} is required and may not be blank")
    today = today or _dt.datetime.now(_dt.UTC).date()
    if revoke:
        figures: dict[str, int] = {}
        if expires is not None or languages:
            raise DeferralRefused("--revoke takes no --expires or --language")
    else:
        if expires is not None and expires < today:
            raise DeferralRefused(f"--expires {expires.isoformat()} is in the past")
        if not due:
            raise DeferralRefused(
                f"{check_id} names no due language right now — there is nothing to defer"
            )
        wanted = sorted(set(languages)) if languages else sorted(due)
        missing = [c for c in wanted if c not in due]
        if missing:
            raise DeferralRefused(
                f"not due right now, so not deferrable: {', '.join(missing)} "
                f"(due: {', '.join(sorted(due)) or 'none'})"
            )
        figures = {c: int(due[c]) for c in wanted}
    ref: dict[str, Any] = {
        "check_id": check_id,
        "ruling": ruling.strip(),
        "reason": reason.strip(),
        "expires": expires.isoformat() if expires else None,
        "trigger": {"kind": "chunk_count_growth", "languages": figures},
        "revoked": bool(revoke),
        "via": DEFERRAL_VIA,
    }
    audit_id = None
    if apply:
        audit_id = int(
            conn.execute(
                _INSERT_SQL,
                {"actor": actor.strip(), "action": DEFERRAL_ACTION, "ref": json.dumps(ref)},
            ).scalar_one()
        )
    return {**ref, "audit_id": audit_id, "actor": actor.strip()}
