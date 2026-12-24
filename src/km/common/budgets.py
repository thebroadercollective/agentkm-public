"""Budgets: every cap the administrator must be able to see, follow and move (owner ruling R-147-283 D2).

D2, verbatim: "We cannot predict future corpus size so any cap is a potential issue. That's not to say we can't have one
if necessary, but it must be well thought out and something that the adminsitrator is both fully aware of, can see
progress towards the limit and can adjust as necessary." DESIGN-ATTRIBUTES r1 4.3 turns that into one pattern for every
cap that stays; this module is the pattern and its registry (:data:`BUDGETS`, census-tested like the degradation
catalog). ONE budget is registered today, the attribute registry read limit (P0); other caps the design names (the
contradiction comparison bound, the tension plane's held read, the group caps) are NOT yet registered. OI-1082 rebuilt
that read by index, so this budget is RETIRED (:attr:`Budget.retired`): its line says so, and the pattern stays for the
next cap.

THE PATTERN, per budget:

* SEE (``km status``): one line, the degradation class the budget names (its probe is :func:`probe`): used, the trigger
  count against the limit, the rate per document, the projected crossing in documents, what happens over it, the
  governing limit and where it comes from, the age of the reading, the acknowledged state, how to move it.
* WARN (``km health``): the class rides the degradation roll-up (``km.health.checks.wraps.ROLLUP_ALERT_CLASSES``) at
  its MEASURED level: ``warn`` from 70 % of the limit, again at 90 % and when over (the level carries a
  ``threshold_step``; ``km.health.store`` raises a further alert when the step rises), ``ok`` below 70 % or once the
  administrator has acknowledged the current step for the current limit. An acknowledgement quiets the notification
  only: the status line keeps its WARN. A raise of the limit re-arms it. Nothing here ever blocks an ingest.
* ADJUST: the budget's ONE key is admin-editable (``km.common.config.ADMIN_EDITABLE_KEYS``; its km.config row,
  migration 0097) and is read per document by :func:`resolve_limit`, so a PUT takes effect at the next document. Once
  the row exists it governs over km.toml (M18); the line names the governing value and says when km.toml differs.

THE READING. The count the limit is compared with grows with the store, so it is never re-counted here: the reader that
already runs the aggregate (the extract stage's registry read, ``km.claims.extract._load_known_attributes``) records one
``budget.reading`` audit row a document (:func:`record_reading`, in the stage's commit), and this module reads the
newest rows by the partial index of migration 0097. No reading yet = "not measured" (and no alert level: an unmeasured
class neither raises nor clears).

THE COUNTS of the attribute budget, kept apart (DESIGN-ATTRIBUTES r1 4.3, review m-11):
* ``n_canonical`` -- canonical rows: the loader's TRIGGER today (``n_canonical > limit`` caps the read). The percent,
  the steps and the projection are computed on it, because that is when the cap fires.
* ``n_used`` -- names with a counted fact (a live, not Farsi-recovered fact): what the read can usefully offer. Exact
  when uncapped; when capped it is a lower bound (the capped read cannot count past its limit) and says so.
Whether the trigger should count ``n_used`` instead is an owner / controller question (lane s147-attr hand-back).
"""

from __future__ import annotations

import datetime as _dt
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

__all__ = [
    "ACK_ACTION",
    "BUDGETS",
    "READING_ACTION",
    "REGISTRY_READ",
    "Assessment",
    "Budget",
    "Limit",
    "acknowledge",
    "assess",
    "get",
    "probe",
    "read_acknowledgement",
    "read_readings",
    "record_reading",
    "resolve_limit",
]

#: Audit actions. ⚠ Migration 0097's partial-index predicates are the SAME literals, inlined in every reader below.
READING_ACTION = "budget.reading"
ACK_ACTION = "budget.acknowledged"

#: The warning fractions of the limit (DESIGN-ATTRIBUTES r1 4.3: WARN at 70 % and 90 % and when over).
THRESHOLDS: tuple[float, ...] = (0.70, 0.90)
#: Step names by index: 0 under 70 %, 1 from 70 %, 2 from 90 %, 3 over the limit.
STEPS: tuple[str, ...] = ("under 70 %", "70 %", "90 %", "OVER")
#: How many readings (documents) the rate is taken over.
RATE_WINDOW = 50


@dataclass(frozen=True)
class Budget:
    #: The budget's id IS its one admin-editable key (dotted ``section.key``).
    id: str
    title: str
    #: What "used" counts, and what the limit is compared with (the trigger).
    counts: str
    trigger: str
    #: What happens over the limit, and what raising it costs. Plain words, no unreviewed figure.
    over: str
    raise_cost: str
    #: The degradation class whose probe renders the line and whose level alerts.
    degradation_class: str
    #: ``module:function`` that records the readings.
    reader: str
    #: Why the limit no longer exists ("" while it does). A retired budget is ``ok`` with this sentence on its line,
    #: raises no alert and takes no acknowledgement; its key is read by nothing.
    retired: str = ""

    @property
    def section(self) -> str:
        return self.id.split(".", 1)[0]

    @property
    def toml_key(self) -> str:
        return self.id.split(".", 1)[1]


REGISTRY_READ = Budget(
    id="extraction.known_attributes_registry_read_max",
    title="attribute registry read limit",
    counts="attribute names with a counted fact (what the extractor's registry read can offer)",
    trigger="canonical attribute rows (the read is capped when they exceed the limit)",
    over=(
        "over it the read keeps only the limit's most-used names (by live fact count, then code-point order), so the"
        " rest can no longer be offered to the extractor; that drop is uneven by script; its effect on naming is not"
        " shown"
    ),
    raise_cost="raising it costs read time per document, which grows with names and facts",
    degradation_class="claims.attribute_registry_budget",
    reader="km.claims.extract:_load_known_attributes",
    retired=(
        "since migration 0100 (OI-1082) the attribute names offered to the extractor are read by index, never the"
        " whole registry, so nothing is left out as it grows; this setting is not read"
    ),
)

BUDGETS: tuple[Budget, ...] = (REGISTRY_READ,)


def get(budget_id: str) -> Budget:
    for b in BUDGETS:
        if b.id == budget_id:
            return b
    raise KeyError(f"no budget {budget_id!r} (registered: {', '.join(b.id for b in BUDGETS)})")


# ------------------------------------------------------------------------------------------------ the limit


@dataclass(frozen=True)
class Limit:
    value: int
    #: ``admin`` (a person's PUT), ``seed`` (the migration's mirror row, unedited) or ``km.toml`` (no row).
    source: str
    #: km.toml's value as the caller knows it (None when the caller has none).
    toml_value: int | None
    edited_by: str | None = None
    edited_at: str | None = None

    @property
    def differs_from_toml(self) -> bool:
        return (
            self.toml_value is not None
            and self.source != "km.toml"
            and self.value != self.toml_value
        )

    def describe(self) -> str:
        if self.source == "admin":
            src = f"admin setting by {self.edited_by}" + (
                f" at {self.edited_at}" if self.edited_at else ""
            )
        elif self.source == "seed":
            src = "km.config row (unedited)"
        else:
            src = "km.toml (no km.config row)"
        out = f"limit {self.value:,} ({src})"
        if self.differs_from_toml:
            out += (
                f"; ⚠ km.toml says {self.toml_value:,} but the km.config row governs (M18): apply km.toml's with"
                " config_overlay --apply (an unedited row) or an admin PUT"
            )
        return out


_LIMIT_ROW_SQL = text(
    "SELECT value, updated_by, updated_at FROM km.config WHERE key = :k AND admin_editable"
)


def _positive_int(v: Any) -> int | None:
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        return None
    return v


def resolve_limit(conn: Any, budget: Budget, fallback: Any) -> Limit:
    """The governing limit, read NOW (one primary-key read; the loader calls it per document, so an admin PUT takes
    effect at the next document without a restart). The admin-editable km.config row governs when it exists (M18);
    otherwise ``fallback`` (the caller's km.toml / ``[extraction]`` value). Corpus-global: on the personal plane the
    row is read through :func:`km.common.db.allowlist_read`. A row holding no positive integer is refused LOUDLY (the
    admin PUT never writes one; a hand-written row would otherwise cap the read at nothing)."""
    from km.common.config import ConfigError
    from km.common.db import allowlist_read

    toml_value = _positive_int(fallback)
    with allowlist_read(conn) as c:
        row = c.execute(_LIMIT_ROW_SQL, {"k": budget.id}).mappings().first()
    if row is None:
        if toml_value is None:
            raise ConfigError(f"{budget.id}: {fallback!r} is not a positive integer")
        return Limit(toml_value, "km.toml", toml_value)
    value = _positive_int(row["value"])
    if value is None:
        raise ConfigError(
            f"km.config {budget.id} = {row['value']!r} is not a positive integer: fix the row by PUT"
        )
    edited_at = (
        row["updated_at"].isoformat(timespec="seconds")
        if row["updated_by"] and row["updated_at"]
        else None
    )
    return Limit(
        value,
        "admin" if row["updated_by"] else "seed",
        toml_value,
        edited_by=row["updated_by"],
        edited_at=edited_at,
    )


# ------------------------------------------------------------------------------------------------ readings and acks

_INSERT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
)
_READINGS_SQL = text(
    "SELECT id, ts, ref FROM km.audit_log WHERE action = 'budget.reading' AND ref ->> 'budget' = :b"
    " ORDER BY id DESC LIMIT :n"
)
_ACK_SQL = text(
    "SELECT id, ts, actor, ref FROM km.audit_log WHERE action = 'budget.acknowledged' AND ref ->> 'budget' = :b"
    " ORDER BY id DESC LIMIT 1"
)


def record_reading(conn: Any, budget: Budget, *, actor: str, reading: Mapping[str, Any]) -> int:
    """One ``budget.reading`` row on the caller's connection (the extract stage's commit: a reading exists exactly when
    the document's extraction committed). ``reading`` carries the budget's counts and the limit it was read under."""
    ref = {"budget": budget.id, **{k: v for k, v in reading.items() if k != "budget"}}
    return int(
        conn.execute(
            _INSERT_SQL,
            {"a": actor, "ac": READING_ACTION, "r": json.dumps(ref, sort_keys=True, default=str)},
        ).scalar_one()
    )


def read_readings(conn: Any, budget: Budget, n: int = RATE_WINDOW + 1) -> list[dict[str, Any]]:
    """The newest ``n`` readings, newest first (index-backed: migration 0097)."""
    return [
        {"id": int(r.id), "ts": r.ts, **dict(r.ref or {})}
        for r in conn.execute(_READINGS_SQL, {"b": budget.id, "n": int(n)}).all()
    ]


def read_acknowledgement(conn: Any, budget: Budget) -> dict[str, Any] | None:
    row = conn.execute(_ACK_SQL, {"b": budget.id}).first()
    if row is None:
        return None
    return {"id": int(row.id), "ts": row.ts, "actor": row.actor, **dict(row.ref or {})}


# ------------------------------------------------------------------------------------------------ the assessment


@dataclass(frozen=True)
class Assessment:
    measured: bool
    #: 0 under 70 %, 1 from 70 %, 2 from 90 %, 3 over (STEPS); -1 when not measured.
    step: int
    acknowledged: bool
    #: The status line's posture (``ok`` / ``warn``): WARN from 70 % whatever the acknowledgement.
    posture: str
    #: The alert level ``km health`` reads (``ok`` / ``warn``), or None when not measured (neither raises nor clears).
    level: str | None
    detail: str
    value: dict[str, Any]


def step_of(trigger_count: int, limit: int) -> int:
    if trigger_count > limit:
        return 3
    frac = trigger_count / limit
    return sum(1 for t in THRESHOLDS if frac >= t)


def _age(ts: Any, now: _dt.datetime) -> str:
    if not isinstance(ts, _dt.datetime):
        return "age unknown"
    secs = max(0.0, (now - ts).total_seconds())
    if secs < 3600:
        return f"{int(secs // 60)} min ago"
    if secs < 172800:
        return f"{secs / 3600:.1f} h ago"
    return f"{secs / 86400:.1f} d ago"


def assess(
    budget: Budget,
    limit: Limit,
    readings: Sequence[Mapping[str, Any]],
    ack: Mapping[str, Any] | None,
    *,
    now: _dt.datetime,
) -> Assessment:
    """PURE. The line, the posture and the alert level from the newest readings (newest first), the governing limit
    and the newest acknowledgement."""
    adjust = f"adjust: admin PUT {budget.id} (read per document)"
    if not readings:
        return Assessment(
            measured=False,
            step=-1,
            acknowledged=False,
            posture="ok",
            level=None,
            detail=(
                f"not measured: no document extracted since readings began (the extract stage records one per"
                f" document); {limit.describe()}; {adjust}"
            ),
            value={
                "budget": budget.id,
                "measured": False,
                "limit": limit.value,
                "limit_source": limit.source,
            },
        )
    new = readings[0]
    n_canonical = int(new.get("n_canonical") or 0)
    n_used = new.get("n_used")
    used_exact = bool(new.get("used_exact", True))
    lim = limit.value
    step = step_of(n_canonical, lim)
    pct = n_canonical / lim
    rate: float | None = None
    if len(readings) >= 2:
        old = readings[-1]
        rate = (n_canonical - int(old.get("n_canonical") or 0)) / (len(readings) - 1)
    if step == 3:
        projection = "n/a (over)"
    elif rate is None:
        projection = "not measured (one reading)"
    elif rate <= 0:
        projection = "none at the current rate"
    else:
        projection = f"in about {math.ceil((lim - n_canonical) / rate):,} documents"
    acked = bool(
        ack is not None
        and step >= 1
        and _positive_int(ack.get("limit")) == lim
        and isinstance(ack.get("step"), int)
        and int(ack["step"]) >= step
    )
    posture = "warn" if step >= 1 else "ok"
    level = "warn" if step >= 1 and not acked else "ok"
    used_txt = (
        "not counted"
        if n_used is None
        else (f"{int(n_used):,}" if used_exact else f"≥{int(n_used):,}")
    )
    rate_txt = (
        "not measured (one reading)"
        if rate is None
        else f"{rate:+,.1f} a document over {len(readings) - 1}"
    )
    parts = [
        f"{STEPS[step]}: {n_canonical:,} canonical names of {limit.describe()} ({pct:.0%})",
        f"used {used_txt} names with a counted fact",
        f"rate {rate_txt}",
        f"projected crossing {projection}",
    ]
    if step == 3:
        parts.append(budget.over)
    if new.get("limit") is not None and _positive_int(new.get("limit")) != lim:
        parts.append(
            f"the last document was read under {int(new['limit']):,}; the next reads {lim:,}"
        )
    if step >= 1:
        parts.append(
            f"acknowledged by {ack.get('actor')} at this step: notification quiet until the next step"
            if acked and ack is not None
            else "unacknowledged: km budget-ack quiets it until the next step"
        )
    parts.append(f"as of {_age(new.get('ts'), now)}")
    parts.append(f"{adjust}; {budget.raise_cost}")
    value = {
        "budget": budget.id,
        "measured": True,
        "level": level,
        "threshold_step": step,
        "step": STEPS[step],
        "n_canonical": n_canonical,
        "n_used": None if n_used is None else int(n_used),
        "used_exact": used_exact,
        "limit": lim,
        "limit_source": limit.source,
        "limit_differs_from_toml": limit.differs_from_toml,
        "toml_value": limit.toml_value,
        "pct": round(pct, 4),
        "rate_per_document": None if rate is None else round(rate, 3),
        "rate_documents": len(readings) - 1,
        "projection": projection,
        "acknowledged": acked,
        "reading_id": new.get("id"),
        "reading_ts": new["ts"].isoformat()
        if isinstance(new.get("ts"), _dt.datetime)
        else new.get("ts"),
    }
    return Assessment(True, step, acked, posture, level, "; ".join(parts), value)


#: (km.toml path, mtime, size) -> the parsed toml: a probe in a long-lived process parses km.toml once per edit.
_TOML_CACHE: dict[tuple[Any, ...], Mapping[str, Any]] = {}


def _deployed_toml() -> Mapping[str, Any]:
    import os
    from pathlib import Path

    from km.common import config as config_mod

    path = Path(os.environ.get("KM_TOML") or config_mod.DEFAULT_TOML)
    try:
        st = path.stat()
        key: tuple[Any, ...] = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(path), None, None)
    hit = _TOML_CACHE.get(key)
    if hit is None:
        hit = config_mod.load_config().toml
        _TOML_CACHE.clear()
        _TOML_CACHE[key] = hit
    return hit


def _toml_value(budget: Budget, toml: Mapping[str, Any] | None) -> Any:
    section = (toml if toml is not None else _deployed_toml()).get(budget.section) or {}
    return section.get(budget.toml_key) if isinstance(section, Mapping) else None


def read_assessment(
    conn: Any,
    budget: Budget,
    *,
    toml: Mapping[str, Any] | None = None,
    now: _dt.datetime | None = None,
) -> Assessment:
    limit = resolve_limit(conn, budget, _toml_value(budget, toml))
    return assess(
        budget,
        limit,
        read_readings(conn, budget),
        read_acknowledgement(conn, budget),
        now=now or _dt.datetime.now(_dt.UTC),
    )


def probe(conn: Any, budget: Budget | None = None) -> tuple[str, str, dict[str, Any]]:
    """The degradation probe body: three index-backed reads (the km.config row by key, the newest readings and the
    newest acknowledgement of this budget, migration 0097's partial indexes) and one km.toml read. Returns the probe
    triple; ``value["level"]`` is the alert level ``km health`` reads (absent when not measured)."""
    budget = budget or REGISTRY_READ
    if budget.retired:
        value = {"budget": budget.id, "measured": False, "retired": True, "level": "ok"}
        return "ok", f"no limit: {budget.retired}", value
    a = read_assessment(conn, budget)
    value = dict(a.value)
    if a.level is None:
        value.pop("level", None)
    return a.posture, a.detail, value


# ------------------------------------------------------------------------------------------------ the acknowledgement


def acknowledge(
    conn: Any,
    budget: Budget,
    *,
    actor: str,
    reason: str,
    apply: bool = False,
    toml: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The administrator's acknowledgement of the CURRENT step under the CURRENT limit (a HUMAN act, audited, with a
    reason). Dry-run unless ``apply``. It quiets the notification until the next step or a change of the limit; the
    status line and the reading are untouched. Refuses, before any write: a machine actor, an empty reason, an
    unmeasured budget, a budget under 70 %."""
    from km.claims.adjudication.actors import is_machine_actor

    if not actor or is_machine_actor(actor):
        raise ValueError(f"budget-ack is a HUMAN act: refusing actor {actor!r}")
    if not (reason or "").strip():
        raise ValueError("--reason is required: an acknowledgement without one is unreviewable")
    if budget.retired:
        raise ValueError(f"{budget.id}: there is no limit to acknowledge: {budget.retired}")
    a = read_assessment(conn, budget, toml=toml)
    if not a.measured:
        raise ValueError(f"{budget.id}: not measured yet, nothing to acknowledge")
    if a.step < 1:
        raise ValueError(f"{budget.id}: under 70 % of its limit, nothing to acknowledge")
    out: dict[str, Any] = {
        "budget": budget.id,
        "step": a.step,
        "step_name": STEPS[a.step],
        "limit": a.value["limit"],
        "n_canonical": a.value["n_canonical"],
        "already_acknowledged": a.acknowledged,
        "applied": False,
        "audit_id": None,
    }
    if a.acknowledged or not apply:
        return out
    ref = {
        "budget": budget.id,
        "step": a.step,
        "limit": a.value["limit"],
        "n_canonical": a.value["n_canonical"],
        "reading_id": a.value["reading_id"],
        "reason": reason.strip(),
    }
    out["audit_id"] = int(
        conn.execute(
            _INSERT_SQL, {"a": actor, "ac": ACK_ACTION, "r": json.dumps(ref, sort_keys=True)}
        ).scalar_one()
    )
    out["applied"] = True
    return out
