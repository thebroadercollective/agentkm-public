"""THE REMOVAL RULE of the property tables (km.graph.contract.removal, P-1 .. P-9; DESIGN-KG 1.9). Imported by W11-DEL's
registry by path.

SHARED: nothing to do. The two claim columns go with the fact, the clusters are the core's own rule (through
km.claims.cluster_ops:recompute_cluster, AL-4.1), and the wording table keeps its rows: a wording is not a document's.
PERSONAL: a wording no remaining fact of the store uses goes. The row holds the document's own words, and the table is the
store's own."""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Connection, text

from km.graph.contract.removal import RemovalPolicy, RemovalScope, RuleResult
from km.graph.properties.wording import WordingKey, key_of

__all__ = ["properties_read", "properties_rule"]

_TABLE = "property_map"


def _unused(conn: Connection, store: str) -> list[WordingKey]:
    rows = conn.execute(
        text("SELECT language, norm_surface, value_type FROM km.property_map WHERE store_id = :s"),
        {"s": store},
    ).all()
    if not rows:
        return []
    used = {
        key_of(r.language, r.attribute_surface, r.value_type)
        for r in conn.execute(
            text(
                "SELECT DISTINCT language, attribute_surface, value_type FROM km.claims WHERE store_id = :s"
            ),
            {"s": store},
        )
    }
    return sorted({WordingKey(*r) for r in rows} - used)


def properties_rule(conn: Connection, scope: RemovalScope) -> RuleResult:
    if scope.policy is not RemovalPolicy.PERSONAL or scope.store is None:
        return RuleResult(table=_TABLE)
    gone = _unused(conn, scope.store)
    if gone:
        conn.execute(
            text(
                "DELETE FROM km.property_map m USING unnest(CAST(:l AS text[]), CAST(:w AS text[]),"
                " CAST(:v AS text[])) AS k(language, norm_surface, value_type) WHERE m.store_id = :s"
                " AND (m.language, m.norm_surface, m.value_type) = (k.language, k.norm_surface, k.value_type)"
            ),
            {
                "s": scope.store,
                "l": [k.language for k in gone],
                "w": [k.norm_surface for k in gone],
                "v": [k.value_type for k in gone],
            },
        )
    return RuleResult(table=_TABLE, counts={_TABLE: len(gone)})


def properties_read(conn: Connection, scope: RemovalScope) -> Mapping[str, int]:
    """After a personal removal: the store's wordings that no fact uses (0)."""
    if scope.policy is not RemovalPolicy.PERSONAL or scope.store is None:
        return {}
    return {f"{_TABLE}.unused": len(_unused(conn, scope.store))}
