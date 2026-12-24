"""The quota of a personal store (PUS-T4.2; docs/plans/session-142/pus/CONTRACTS.md C-C section 3.3 and C-E).

Rule, unchanged from the design: reserve under the per-store advisory lock, cap the stream, re-check at commit,
all in ``km_personal``.

* usage = the bytes of every document row the store holds (a personal store keeps ONE version of a file, so
  every counted byte belongs to a row the user can see and delete) plus the bytes of open, unexpired
  reservations;
* slack = min(per-file slack x declared files, the slack cap);
* the mirror's ``bytes_used`` is RECOMPUTED as the sum of the store's document bytes, never incremented (C-D 4.5).

Every function takes a connection that is already inside a transaction scoped to the store (``km.pus.scope``):
row-level security restricts the sums to the caller's own store. The two tables without row-level security that
are touched here (the mirror, and the advisory lock key) name the store explicitly, as a bind parameter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from sqlalchemy import Connection, text

from km.common.config import cfg_value

__all__ = [
    "MB",
    "STORE_LOCK_NAMESPACE",
    "Limits",
    "Usage",
    "limits",
    "lock_store",
    "recompute_mirror_bytes",
    "reserved_bytes",
    "slack_bytes",
    "usage",
    "used_bytes",
]

MB: Final = 1024 * 1024


@dataclass(frozen=True)
class Limits:
    """The upload keys of ``[personal]`` (CONTRACTS C-E; defaults are the contract's) and the per-file cap."""

    upload_limit_bytes: int
    max_files: int
    slack_per_file_bytes: int
    slack_cap_bytes: int
    reservation_ttl_min: int


def limits(effective_toml: dict) -> Limits:
    """``effective_toml`` is the config-table-merged view read from the CORPUS (``intake.upload_limit_mb`` is
    admin-editable; one lever governs both planes)."""
    return Limits(
        upload_limit_bytes=int(cfg_value(effective_toml, "intake.upload_limit_mb", default=500))
        * MB,
        max_files=int(cfg_value(effective_toml, "personal.upload_max_files", default=2000)),
        slack_per_file_bytes=int(
            cfg_value(effective_toml, "personal.upload_slack_per_file_mb", default=1)
        )
        * MB,
        slack_cap_bytes=int(cfg_value(effective_toml, "personal.upload_slack_cap_mb", default=16))
        * MB,
        reservation_ttl_min=int(
            cfg_value(effective_toml, "personal.upload_reservation_ttl_min", default=30)
        ),
    )


def slack_bytes(declared_files: int, per_file_bytes: int, cap_bytes: int) -> int:
    """min(per-file slack x declared files, the cap): the per-file allowance covers client size rounding, the cap
    stops a large folder from over-spooling by its file count."""
    return max(0, min(per_file_bytes * max(0, declared_files), cap_bytes))


#: The per-store lock's namespace: lane pus-del's key (DELETE-SIGNATURE.txt of s142-pus-del at af135bce4,
#: part A, ``km.pus.delete.STORE_LOCK_NAMESPACE``). ONE lock for everything that recomputes the store's byte
#: usage: the reserve, the commit, the document delete and the purge.
STORE_LOCK_NAMESPACE: Final = "km.pus.store"


def lock_store(conn: Connection, store_id: str) -> None:
    """The per-store advisory lock, held to the end of the caller's transaction:
    ``pg_advisory_xact_lock(hashtext('km.pus.store'), hashtext(<store id>))``, the key lane pus-del's
    ``lock_store`` takes. Reserve, commit and the document delete all take it, so two parallel sessions of one
    store serialise, nobody slips under the limit, and a commit never interleaves with a delete or a purge."""
    conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:ns), hashtext(:s))"),
        {"ns": STORE_LOCK_NAMESPACE, "s": store_id},
    )


def used_bytes(conn: Connection) -> int:
    """The bytes of the store's document rows (row-level security scopes the sum)."""
    return int(conn.execute(text("SELECT COALESCE(sum(bytes), 0) FROM km.documents")).scalar_one())


def reserved_bytes(conn: Connection, *, exclude: UUID | None = None) -> int:
    """The bytes of the store's open, unexpired reservations, optionally without one session."""
    return int(
        conn.execute(
            text(
                "SELECT COALESCE(sum(reserved_bytes), 0) FROM km.personal_upload_sessions"
                " WHERE status = 'open' AND expires_at > now()"
                "   AND (CAST(:x AS uuid) IS NULL OR upload_id <> CAST(:x AS uuid))"
            ),
            {"x": exclude},
        ).scalar_one()
    )


@dataclass(frozen=True)
class Usage:
    quota_bytes: int
    used_bytes: int
    reserved_bytes: int

    @property
    def remaining_bytes(self) -> int:
        return max(0, self.quota_bytes - self.used_bytes - self.reserved_bytes)


def usage(conn: Connection, quota_mb: int, *, exclude: UUID | None = None) -> Usage:
    return Usage(
        quota_bytes=quota_mb * MB,
        used_bytes=used_bytes(conn),
        reserved_bytes=reserved_bytes(conn, exclude=exclude),
    )


def recompute_mirror_bytes(conn: Connection, store_id: str) -> int:
    """Set the mirror's ``bytes_used`` to the sum of the store's document bytes, in the caller's transaction
    (under the per-store lock). The mirror has no row-level security: the store is named explicitly."""
    total = used_bytes(conn)
    conn.execute(
        text("UPDATE km.stores_mirror SET bytes_used = :b WHERE store_id = :s"),
        {"b": total, "s": store_id},
    )
    return total
