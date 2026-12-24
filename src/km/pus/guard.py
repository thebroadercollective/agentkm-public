"""Is this connection on a personal database? (PUS T1.4, DESIGN §2.2 / §7.2 r2 #12.)

The marker is the overlay-only table ``km.stores_mirror``: it exists in ``km_personal`` (created by
migrations/personal/0001_store_overlay.sql) and never in ``km``. A name check alone would miss a
lane or restored copy under another name, so corpus-only tools ask the schema, not the name.
"""

from __future__ import annotations

from sqlalchemy import Connection, text

PERSONAL_MARKER = "km.stores_mirror"

_PROBE_SQL = text("SELECT to_regclass(:m) IS NOT NULL")


def is_personal_db(conn: Connection) -> bool:
    return bool(conn.execute(_PROBE_SQL, {"m": PERSONAL_MARKER}).scalar())


def personal_refusal(tool: str, db: str) -> str:
    return (
        f"[{tool}] REFUSED: {db!r} is a personal database ({PERSONAL_MARKER} exists); this tool "
        "is corpus-only (PUS DESIGN §2.2: km_personal reads config and governance from km)"
    )
