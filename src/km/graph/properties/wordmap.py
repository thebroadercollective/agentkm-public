"""THE WORDING TABLE (km.property_map, MG-5; DESIGN-KG 1.7): what every property wording was found to name, one row a
wording, and the only source of claims.property_category.

THREE KINDS OF ROW, by ``method``: 'rule' and 'mapper:<endpoint>' are MACHINE decisions; :data:`LABEL` is a wording the
labelled check confirmed (km.graph.properties.labels). A label row stands over the machine's and no machine run writes it.

A HIT COSTS NOTHING, whatever method wrote it (1.7 step (1)): only a wording with no row, or with a machine row of an older
category list, is decided. Two documents that meet one new wording at once keep ONE answer: the first row stands and both
read it back.

``outcome``: 'category' with its id; 'ambiguous'; 'unclassed', whose ``category_id`` then says which way no category was
found (NONE_FITS, NOT_A_PROPERTY, or UNCLASSED by the rule tier). claims.property_category carries the same word, so that
NULL means one thing only: not mapped yet.

The rows are a store's own: the statements name no store, the table's default and row security do (CONTRACT-K3 2.2, C-3)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, text

from km.graph.errors import ContractViolation
from km.graph.properties.categories import (
    AMBIGUOUS,
    CATEGORY_IDS,
    LIST_VERSION,
    NOT_CATEGORIES,
)
from km.graph.properties.wording import WordingKey, fits, key_sha

__all__ = [
    "FORGET_ACTION",
    "LABEL",
    "MapRow",
    "audit",
    "claim_value",
    "insert_machine_rows",
    "is_hit",
    "labels_digest",
    "machine_row",
    "read_all",
    "read_rows",
]

#: km.property_map.method of a wording the labelled check confirmed.
LABEL = "label"
#: the audit row of a scratch copy's forgetting (km.graph.properties.fill:forget)
FORGET_ACTION = "property.forget"


@dataclass(frozen=True)
class MapRow:
    key: WordingKey
    outcome: str
    category_id: str | None
    method: str
    version: int
    confidence: float | None = None
    mapped_at: datetime | None = None


def _split(option: str) -> tuple[str, str | None]:
    if option in CATEGORY_IDS:
        return "category", option
    if option == AMBIGUOUS:
        return "ambiguous", None
    if option in NOT_CATEGORIES:
        return "unclassed", option
    raise ContractViolation("a wording is mapped to one of the list's options")


def machine_row(key: WordingKey, option: str, *, method: str, confidence: float | None) -> MapRow:
    outcome, category = _split(option)
    return MapRow(key, outcome, category, method, LIST_VERSION, confidence)


def claim_value(row: MapRow | None) -> str | None:
    """claims.property_category for a claim whose wording has this row."""
    if row is None:
        return None
    return AMBIGUOUS if row.outcome == "ambiguous" else row.category_id


def is_hit(row: MapRow | None) -> bool:
    return row is not None and (row.method == LABEL or row.version >= LIST_VERSION)


_COLUMNS = (
    "m.language, m.norm_surface, m.value_type, m.outcome, m.category_id, m.method, m.version, m.confidence,"
    " m.mapped_at"
)


def _row(r: Any) -> MapRow:
    return MapRow(
        WordingKey(r.language, r.norm_surface, r.value_type),
        r.outcome,
        r.category_id,
        r.method,
        int(r.version),
        None if r.confidence is None else float(r.confidence),
        r.mapped_at,
    )


def _arrays(keys: Sequence[WordingKey]) -> dict[str, list[str]]:
    return {
        "l": [k.language for k in keys],
        "w": [k.norm_surface for k in keys],
        "v": [k.value_type for k in keys],
    }


def read_rows(conn: Connection, keys: Iterable[WordingKey]) -> dict[WordingKey, MapRow]:
    ks = sorted({k for k in keys if fits(k)})
    if not ks:
        return {}
    rows = conn.execute(
        text(
            f"SELECT {_COLUMNS} FROM unnest(CAST(:l AS text[]), CAST(:w AS text[]), CAST(:v AS text[]))"
            " AS k(language, norm_surface, value_type)"
            " JOIN km.property_map m USING (language, norm_surface, value_type)"
        ),
        _arrays(ks),
    )
    return {r.key: r for r in map(_row, rows)}


def read_all(conn: Connection) -> dict[WordingKey, MapRow]:
    rows = conn.execute(text(f"SELECT {_COLUMNS} FROM km.property_map m"))
    return {r.key: r for r in map(_row, rows)}


def insert_machine_rows(conn: Connection, rows: Iterable[MapRow], *, replace: bool = False) -> int:
    """Write machine decisions; the number written. A row that stands is left, unless it is a machine row of an older
    list, or any machine row with ``replace``; a label row always stands. In key order, so that two transactions take the
    index entries alike and cannot deadlock (OI-1071)."""
    n = 0
    for r in sorted(rows, key=lambda r: r.key):
        if r.method == LABEL or not fits(r.key):
            raise ContractViolation(
                "a machine row carries a machine's method and a key the table can hold"
            )
        n += conn.execute(
            text(
                "INSERT INTO km.property_map AS m (language, norm_surface, value_type, outcome, category_id, method,"
                " version, confidence) VALUES (:l, :w, :v, :o, :c, :m, :ver, :conf)"
                " ON CONFLICT (store_id, language, norm_surface, value_type) DO UPDATE SET outcome = EXCLUDED.outcome,"
                " category_id = EXCLUDED.category_id, method = EXCLUDED.method, version = EXCLUDED.version,"
                " confidence = EXCLUDED.confidence, mapped_at = now()"
                " WHERE m.method <> :label AND (m.version < EXCLUDED.version OR :replace)"
            ),
            {
                "l": r.key.language,
                "w": r.key.norm_surface,
                "v": r.key.value_type,
                "o": r.outcome,
                "c": r.category_id,
                "m": r.method,
                "ver": r.version,
                "conf": r.confidence,
                "label": LABEL,
                "replace": replace,
            },
        ).rowcount
    return n


def labels_digest(conn: Connection) -> tuple[int, str]:
    """(how many wordings are confirmed, one hash of them and their categories): what a recompute ran under."""
    rows = conn.execute(
        text(f"SELECT {_COLUMNS} FROM km.property_map m WHERE m.method = :label"), {"label": LABEL}
    )
    lines = sorted(f"{key_sha(r.key)}:{r.category_id}" for r in map(_row, rows))
    return len(lines), hashlib.sha256("\n".join(lines).encode()).hexdigest()


def audit(conn: Connection, *, actor: str, action: str, ref: Mapping[str, Any]) -> int:
    """One audit row: ids, counts, closed words and key hashes, never a wording (LANE.09)."""
    return int(
        conn.execute(
            text(
                "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
            ),
            {"a": actor, "ac": action, "r": json.dumps(dict(ref), sort_keys=True)},
        ).scalar_one()
    )
