"""Thresholds editor API (Wave 6a Task B1; Design §11, M18, FR-A2).

The ONLY sanctioned mutation of `km.config` (Global constraint 7): admins read the
admin-editable rows and edit a value through the audited PUT route — never raw SQL in
the app. `km.toml` remains the version-controlled seed and the source of non-editable
values (M18). The config-table row wins at runtime (effective_config overlays
admin_editable rows onto km.toml).

Routes (`[admin]`):

* ``GET /admin/config`` — the admin-editable rows with their effective value + provenance
  (``source='db'`` once an admin has written the row, else ``'toml'`` for an untouched seed).
* ``PUT /admin/config/{key}`` ``{value, note}`` — validate the key is admin-editable
  (else 404) + type/range + a non-blank change ``note`` (else 422), then write
  ``value/updated_by/updated_at`` and the ``config.edit`` audit row in ONE transaction
  (Global constraint 6). This is the first writer of ``config.updated_by``. The ``note`` is
  a required governance rationale, enforced server-side (not just in the UI).

**Range guard (pinned).** Every write is validated against its stored ``value_type`` and a
sane range: floats default to ``[0, 1]`` (ratio/precision/cosine gates) UNLESS the key
resolves to a per-key range in ``_FLOAT_RANGES``/``_FLOAT_RANGE_PREFIXES`` (OI-41: the RRF
fusion arm weights are relative multipliers, not ratios, and tuning legitimately takes them
above 1.0); ints (counts, ``*_max``/``*_top_k``/window sizes) must be positive, except the
``_INT_ZERO_OK`` keys where 0 is a documented setting; strings/bools are type-checked only;
``json`` passes through.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.deps import audit, corpus_engine, require_admin
from km.common.config import is_admin_editable

router = APIRouter(prefix="/admin", tags=["config"])

# Admin-editable int keys where 0 is a valid, documented value (so the positive-int guard
# must not 422 them). lint_regen_max=0 -> never regenerate; diff_claim_delta_max=0 -> any delta flags.
_INT_ZERO_OK = frozenset({"synth.lint_regen_max", "synth.diff_claim_delta_max"})

# Per-key enum vocabularies (Wave 6b Phase 2 T1, OI-53 / D-IMPL-74): keys whose value is a
# closed set — checked BEFORE the blanket type/range rules (the string rule would otherwise
# admit "burst"/"" into a behavioral lever). First per-key guard; OI-41's per-key float
# ranges (retrieval.arm_weight_* > 1.0) extend this same key-keyed pattern.
_ENUM_KEYS: dict[str, frozenset[str]] = {
    # The ORCHESTRATOR lane-gate mode (M32): "bulk" = gate inert, "steady" = 20:00-07:00
    # window. NOT the LiteLLM bulk/steady placement swap — see D-IMPL-74's disambiguation.
    # Workers snapshot config at start: a PUT takes effect on km-workers@* restart.
    "orchestrator.mode": frozenset({"steady", "bulk"}),
    # Session-32 OI-16 fix: closed pgvector vocabulary. A typo'd PUT here would raise
    # ValueError inside the deliberately-unguarded point path — a total /ask outage —
    # so the vocabulary is enforced at the write boundary, not only at read time.
    "retrieval.hnsw_iterative_scan": frozenset({"off", "relaxed_order", "strict_order"}),
}

#: The DEFAULT float range. Every ratio/precision/cosine/fraction gate seeded today lives here.
_DEFAULT_FLOAT_RANGE: tuple[float, float] = (0.0, 1.0)

#: OI-41 — per-key float ranges (inclusive), consulted BEFORE ``_DEFAULT_FLOAT_RANGE``.
#: EXACT-key entries win over prefix entries. Add a key here (with a rationale) whenever an
#: admin-editable float is not a [0, 1] ratio; leaving it out is the SAFE direction (the
#: stricter default 422s rather than admitting an out-of-domain value).
_FLOAT_RANGES: dict[str, tuple[float, float]] = {}

#: OI-41 — per-PREFIX float ranges. ``retrieval.arm_weight_*`` are the RRF fusion arm
#: multipliers (``km.retrieval.hybrid``): a weight is a RELATIVE per-arm multiplier on the RRF
#: contribution, so it is not a ratio and its only real domain constraint is non-negativity —
#: D-IMPL-64 deliberately left these keys UNSEEDED precisely because the blanket [0, 1] guard
#: would have rejected tuned weights up to 1.5. 0.0 is meaningful (it disables the arm); the
#: upper bound is a sanity fence, not a tuned limit — an arm weighted >10x the others is a
#: fat-finger, not a tuning decision, and RRF scores are scale-relative so no larger value buys
#: anything a rescale of the other two would not. A NEW arm is covered by construction (the
#: prefix rule), which is why this is a prefix and not three literal keys.
_FLOAT_RANGE_PREFIXES: tuple[tuple[str, tuple[float, float]], ...] = (
    ("retrieval.arm_weight_", (0.0, 10.0)),
)


def float_range_for(key: str) -> tuple[float, float]:
    """The inclusive ``(lo, hi)`` float range that governs ``key`` (OI-41).

    Exact-key entries in ``_FLOAT_RANGES`` win; then the first matching prefix rule in
    ``_FLOAT_RANGE_PREFIXES``; then ``_DEFAULT_FLOAT_RANGE`` (``[0, 1]``). Pure + exported so
    the admin UI and tests can render/assert the SAME bound the PUT route enforces, rather
    than duplicating the number.
    """
    exact = _FLOAT_RANGES.get(key)
    if exact is not None:
        return exact
    for prefix, rng in _FLOAT_RANGE_PREFIXES:
        if key.startswith(prefix):
            return rng
    return _DEFAULT_FLOAT_RANGE


def validate_config_value(key: str, value: Any, value_type: str) -> Any:
    """Coerce + range-check a candidate config value against its stored ``value_type``.

    Returns the coerced value; raises ``HTTPException(422)`` on a type or range violation.
    Pinned range rule: float in ``float_range_for(key)`` (default ``[0, 1]``, OI-41); int
    strictly positive; string/bool type-only; json pass-through. ``bool`` is rejected for
    numeric types (it subclasses ``int``).
    ``_ENUM_KEYS`` entries are checked first: the value must be exactly one of the key's
    closed vocabulary (case-sensitive), whatever the stored ``value_type`` says.
    """
    allowed = _ENUM_KEYS.get(key)
    if allowed is not None:
        if not isinstance(value, str) or value not in allowed:
            raise HTTPException(
                422,
                detail=f"{key}: must be one of {sorted(allowed)} (got {value!r})",
            )
        return value
    if value_type == "bool":
        if not isinstance(value, bool):
            raise HTTPException(422, detail=f"{key}: expected bool, got {type(value).__name__}")
        return value
    if value_type == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise HTTPException(422, detail=f"{key}: expected int, got {type(value).__name__}")
        # Counts are positive, EXCEPT a few keys where 0 is a documented, valid setting
        # (lint_regen_max = "never regenerate"; diff_claim_delta_max = "any delta flags").
        min_int = 0 if key in _INT_ZERO_OK else 1
        if value < min_int:
            raise HTTPException(422, detail=f"{key}: int must be >= {min_int} (got {value})")
        return value
    if value_type == "float":
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise HTTPException(422, detail=f"{key}: expected number, got {type(value).__name__}")
        fv = float(value)
        # OI-41: per-key range, defaulting to [0, 1]. Most admin-editable floats ARE
        # ratio/precision/cosine/fraction gates; retrieval.arm_weight_* are not (see
        # _FLOAT_RANGE_PREFIXES), and the blanket guard used to make them un-editable.
        lo, hi = float_range_for(key)
        if not (lo <= fv <= hi):
            raise HTTPException(422, detail=f"{key}: float must be in [{lo}, {hi}] (got {fv})")
        return fv
    if value_type == "string":
        if not isinstance(value, str):
            raise HTTPException(422, detail=f"{key}: expected string, got {type(value).__name__}")
        return value
    # json (arrays-of-tables, maps): structural type only, no range.
    return value


def require_note(note: str | None) -> str:
    """Require a non-blank governance rationale; raise ``HTTPException(422)`` otherwise.

    Every config edit (M18) and every ``can_adjudicate`` grant/revoke (M9) must record a
    rationale. The UI already requires the note, but that guard is client-side only — a
    direct API caller could send ``note=null``/blank and defeat the "every edit records a
    rationale" governance property. Enforce it server-side, mirroring how
    ``validate_config_value`` already raises 422. Returns the stripped note.
    """
    if note is None or not note.strip():
        raise HTTPException(422, detail="note is required: a non-blank change rationale")
    return note.strip()


def refuse_pool_depth_below_quota(conn: Any, key: str, value: Any) -> None:
    """OI-533 (session 116 lane FX): refuse (422) a PUT of an arm DEPTH that leaves a pool quota above it.

    ``retrieval.dense_top_k_{text,visual}`` / ``fts_top_k`` are admin-editable, the ``pool_quota_*`` keys they bound are
    km.toml-only, and km-api's boot check resolved the pool levers on km.toml alone — so a PUT of a depth below its quota
    was accepted and then every ``/ask`` raised. (Boot now also resolves the MERGED view — ``km.api.app._pool_lever_boot_check``
    — but a PUT lands between boots, so the write boundary checks too.) Here the boot's own resolver (:func:`resolve_pool_levers`) runs on the
    MERGED view the PUT would produce (km.toml overlaid by the km.config rows, then this key's new value), inside the
    caller's transaction; a refusal raises before the UPDATE, so nothing is written. Only the depth keys trigger it: an
    unrelated edit is never refused because some OTHER key is already out of bounds. km.toml is read through the
    ``km.api.app`` module attribute — the /ask path's seam (``km.api.ask._load_config``)."""
    from km.retrieval.pool import POOL_DEPTH_KEYS, resolve_pool_levers

    if key not in POOL_DEPTH_KEYS:
        return
    from km.api import app as app_module
    from km.common.config import effective_config, merge_effective

    merged = merge_effective(effective_config(conn, app_module.load_config().toml), {key: value})
    try:
        resolve_pool_levers(merged)
    except ValueError as e:
        raise HTTPException(422, detail=f"{key}: {e}") from e


class ConfigRow(BaseModel):
    key: str
    value: Any
    value_type: str
    description: str
    effective_value: Any
    updated_by: str | None
    updated_at: str | None
    source: str  # 'db' (admin-edited) | 'toml' (untouched seed)


class ConfigEditBody(BaseModel):
    value: Any
    note: str | None = None


@router.get("/config")
def list_config(user: Annotated[UserCtx, Depends(require_admin)]) -> list[ConfigRow]:
    """The admin-editable config rows (impact-neutral; ordered by key for a stable editor)."""
    with corpus_engine().connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT key, value, value_type, description, updated_by, updated_at"
                    "  FROM km.config WHERE admin_editable ORDER BY key"
                )
            )
            .mappings()
            .all()
        )
    out: list[ConfigRow] = []
    for r in rows:
        # Defense-in-depth: never surface a key the code treats as non-editable even if a
        # stale DB `admin_editable=true` flag lingers (e.g. an excluded version stamp).
        if not is_admin_editable(r["key"]):
            continue
        # For an admin-editable key the config row IS the effective value (effective_config
        # overlays exactly these rows onto km.toml). source distinguishes an admin edit
        # (updated_by set) from an untouched seed row.
        out.append(
            ConfigRow(
                key=r["key"],
                value=r["value"],
                value_type=r["value_type"],
                description=r["description"],
                effective_value=r["value"],
                updated_by=r["updated_by"],
                updated_at=r["updated_at"].isoformat() if r["updated_at"] else None,
                source="db" if r["updated_by"] else "toml",
            )
        )
    return out


@router.put("/config/{key}")
def edit_config(
    key: str,
    body: ConfigEditBody,
    user: Annotated[UserCtx, Depends(require_admin)],
) -> ConfigRow:
    """Write a validated config value + its audit row in ONE transaction (M18, Global 6).

    LIVENESS CAVEAT (D-IMPL-74): API request paths read effective_config per request, but
    WORKERS snapshot config ONCE at start (``worker_loop`` reads ``_orch_cfg`` before its
    loop) — a PUT to an ``orchestrator.*`` key (``mode``, ``lane_gate_open``) changes worker
    behavior only after ``systemctl restart 'km-workers@*'``. The edit is still authoritative
    (the row wins over km.toml at every subsequent read); it is the pickup that is deferred.
    """
    if not is_admin_editable(key):
        raise HTTPException(404, detail=f"config key {key!r} is not admin-editable")
    import json

    with corpus_engine().begin() as conn:  # effect + audit: ONE txn
        row = (
            conn.execute(
                text(
                    "SELECT value_type FROM km.config WHERE key = :k AND admin_editable FOR UPDATE"
                ),
                {"k": key},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            # Editable by prefix but no mirror row exists (never seeded) — unknown key.
            raise HTTPException(404, detail=f"unknown config key {key!r}")
        note = require_note(body.note)  # governance: every edit records a rationale (M18)
        coerced = validate_config_value(key, body.value, row["value_type"])
        refuse_pool_depth_below_quota(conn, key, coerced)  # OI-533: resolved on the merged view
        updated = (
            conn.execute(
                text(
                    "UPDATE km.config SET value = CAST(:v AS jsonb), updated_by = :by,"
                    " updated_at = now() WHERE key = :k"
                    " RETURNING key, value, value_type, description, updated_by, updated_at"
                ),
                {"k": key, "v": json.dumps(coerced), "by": user.user_id},
            )
            .mappings()
            .one()
        )
        audit(
            conn,
            actor=user.user_id,
            action="config.edit",
            ref={"key": key, "value": coerced, "note": note},
        )
    return ConfigRow(
        key=updated["key"],
        value=updated["value"],
        value_type=updated["value_type"],
        description=updated["description"],
        effective_value=updated["value"],
        updated_by=updated["updated_by"],
        updated_at=updated["updated_at"].isoformat() if updated["updated_at"] else None,
        source="db",
    )
