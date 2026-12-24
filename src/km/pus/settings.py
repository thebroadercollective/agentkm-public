"""The personal plane's configuration (docs/plans/session-142/pus/CONTRACTS.md C-E, section 5).

Two sources, read here and nowhere else in the personal pipeline:

* the ``[personal]`` section of ``km.toml`` (never seeded into ``km.config``, never admin-editable: one path, so the
  two-path rule holds by construction). Every key has the contract's default EXCEPT ``root``: the personal file
  root is named only by the configuration (and by ``km.pus.store_id``'s owned fragments), so a process with no
  ``[personal].root`` refuses to start rather than invent a directory (fail-closed);
* the environment: ``KM_PERSONAL_MAINT_DATABASE_URL``, the OWNER-role DSN, set only for the DDL instance
  (``km-workers@personal-ddl``) and the backup. ``km.common.config`` is not a PUS lane's file, so the owner-role DSN is
  read here.

No value read here is ever logged.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, make_url

from km.common.config import Config, load_config
from km.common.db import PlaneRoutingError, _build_engine, _to_sqlalchemy_url

#: The owner-role DSN of the personal database (DDL worker, backup, migrations only).
MAINT_DSN_ENV = "KM_PERSONAL_MAINT_DATABASE_URL"

SECTION = "personal"

#: CONTRACTS.md section 5: key -> default (``root`` has none here, see the module docstring).
DEFAULTS: dict[str, int] = {
    "workers": 4,
    "upload_slack_per_file_mb": 1,
    "upload_slack_cap_mb": 16,
    "upload_reservation_ttl_min": 30,
    "upload_max_files": 2000,
    "reconcile_interval_s": 300,
    "default_quota_mb": 1024,
}

#: D-34 (session 142): zero slack is valid (no headroom beyond the quota); negatives stay refused.
ZERO_ALLOWED: frozenset[str] = frozenset({"upload_slack_per_file_mb", "upload_slack_cap_mb"})


class PersonalConfigError(RuntimeError):
    """The ``[personal]`` section or the owner-role DSN is missing or malformed."""


@dataclass(frozen=True)
class PersonalSettings:
    root: Path
    workers: int
    upload_slack_per_file_mb: int
    upload_slack_cap_mb: int
    upload_reservation_ttl_min: int
    upload_max_files: int
    reconcile_interval_s: int
    default_quota_mb: int


def _section(toml: dict[str, Any]) -> dict[str, Any]:
    sec = toml.get(SECTION, {})
    if not isinstance(sec, dict):
        raise PersonalConfigError(f"[{SECTION}] must be a table")
    return sec


def personal_settings(config: Config | dict[str, Any] | None = None) -> PersonalSettings:
    """The ``[personal]`` keys with the contract's defaults. Strict: an int key must be a positive int (a bool or
    a string is refused; the two upload-slack keys also accept 0, D-34), and ``root`` must be an absolute path."""
    if config is None:
        config = load_config()
    toml = config.toml if isinstance(config, Config) else config
    sec = _section(toml)
    unknown = set(sec) - set(DEFAULTS) - {"root"}
    if unknown:
        raise PersonalConfigError(f"[{SECTION}] has unknown keys: {sorted(unknown)}")
    vals: dict[str, int] = {}
    for key, default in DEFAULTS.items():
        v = sec.get(key, default)
        if key in ZERO_ALLOWED:
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise PersonalConfigError(f"[{SECTION}].{key} must be a non-negative integer")
        elif isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise PersonalConfigError(f"[{SECTION}].{key} must be a positive integer")
        vals[key] = v
    raw_root = sec.get("root")
    if not isinstance(raw_root, str) or not raw_root:
        raise PersonalConfigError(
            f"[{SECTION}].root is not set: the personal file root is never defaulted"
        )
    root = Path(raw_root)
    if not root.is_absolute():
        raise PersonalConfigError(f"[{SECTION}].root must be an absolute path")
    return PersonalSettings(root=root, **vals)


def maint_dsn(config: Config | None = None) -> str:
    """The owner-role DSN, from the environment only. Refuses when unset, and when it names the corpus database
    (the same fail-closed rule as ``km.common.db.make_personal_engine``)."""
    dsn = os.environ.get(MAINT_DSN_ENV, "")
    if not dsn:
        raise PersonalConfigError(
            f"{MAINT_DSN_ENV} is not set: only the DDL instance and the backup hold it"
        )
    config = config or load_config()
    db = make_url(_to_sqlalchemy_url(dsn)).database
    if config.database_url and db == make_url(_to_sqlalchemy_url(config.database_url)).database:
        raise PlaneRoutingError(f"{MAINT_DSN_ENV} names the corpus database {db!r}: refused")
    if (
        config.personal_database_url
        and db != make_url(_to_sqlalchemy_url(config.personal_database_url)).database
    ):
        raise PlaneRoutingError(
            f"{MAINT_DSN_ENV} and KM_PERSONAL_DATABASE_URL name different databases: refused"
        )
    return dsn


def make_maint_engine(config: Config | None = None) -> Engine:
    """The DDL worker's ONE engine: the owner role, pool 1/0 (DESIGN section 1.6, the ``+1`` of the DDL worker)."""
    return _build_engine(maint_dsn(config), 1, 0)


__all__ = [
    "DEFAULTS",
    "MAINT_DSN_ENV",
    "PersonalConfigError",
    "PersonalSettings",
    "maint_dsn",
    "make_maint_engine",
    "personal_settings",
]
