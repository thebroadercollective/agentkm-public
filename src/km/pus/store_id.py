"""The personal store id: its grammar, its minting, and the ONE checked path by which it reaches SQL text, an
index name or a directory name (docs/plans/session-142/pus/CONTRACTS.md C-A, sections 1.1, 1.3 and 1.4).

A store id is GENERATED, never derived from the user id: ``u:`` followed by exactly 32 lowercase hexadecimal
characters. That grammar is the isolation boundary the spike measured: the per-store partial indexes need the
store id as a CONSTANT in the statement, so a store id is the one value of the personal plane that is written into
SQL text instead of travelling as a bind parameter. Every character of a valid id is in ``[0-9a-f:u]``, so no
valid id can end a quoted literal; the grammar check below is what makes a quoting mistake unreachable.

Rules this module carries (a lint test, tests/unit/pus/test_store_id.py, enforces the second):

* the grammar is applied with ``fullmatch``, never with ``match`` and a ``$`` anchor: in Python ``$`` also matches
  before a trailing newline;
* NO other module under ``src/km`` builds a store literal, a per-store index name or a store path. Code that needs
  one calls this module; code that only filters by store binds the id as a parameter.

The index names and the index DDL are the spike's, unchanged (``scripts/pus/spike/spikelib.py``; owner ruling
R-141b-28): the measured layout is one partial index per store and kind. A refused value is never echoed in the
error text: it may be anything, a user id included.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from typing import Final

#: The frozen grammar. Apply it with ``fullmatch`` only (see the module docstring).
STORE_ID_RE: Final = re.compile(r"u:[0-9a-f]{32}")
#: The same grammar as the SQL side spells it (migration 0073's CHECK, overlay 0003's ``km.current_store()``).
#: In a POSIX regular expression ``$`` matches only at the very end of the string, so the anchored form is exact.
STORE_ID_SQL_REGEX: Final = "^u:[0-9a-f]{32}$"
#: The corpus keeps this literal wherever a store is named (the dispatcher owner key, the 0067 defaults). It is
#: NOT a store id: the grammar refuses it.
CORPUS_SENTINEL: Final = "corpus"

#: The four per-store partial indexes, in creation order: text HNSW, visual HNSW, tsv GIN (all on ``km.chunks``)
#: and the page HNSW (on ``km.pages``).
INDEX_KINDS: Final[tuple[str, ...]] = ("hnsw", "hnswv", "gin", "phnsw")
_INDEX_PREFIX: Final[dict[str, str]] = {
    "hnsw": "chunks_pu_hnsw_",
    "hnswv": "chunks_pu_hnswv_",
    "gin": "chunks_pu_gin_",
    "phnsw": "pages_pu_phnsw_",
}
#: Any per-store index name, whatever its store (full match). The catalog side of the same shape is
#: :data:`PER_STORE_INDEX_NAME_SQL_REGEX` (the lockstep check reads the catalog with it).
PER_STORE_INDEX_NAME_RE: Final = re.compile(
    r"(?:chunks_pu_(?:hnsw|hnswv|gin)|pages_pu_phnsw)_[0-9a-f]{16}"
)
PER_STORE_INDEX_NAME_SQL_REGEX: Final = "^(chunks_pu_(hnsw|hnswv|gin)|pages_pu_phnsw)_[0-9a-f]{16}$"

_REFUSAL: Final = "not a personal store id"


def mint_store_id() -> str:
    """A fresh store id: 128 random bits. Minted at store enable, inside the transaction that inserts the
    registry row; the primary key refuses a collision and the caller retries with a fresh id."""
    return "u:" + secrets.token_hex(16)


def is_store_id(value: object) -> bool:
    """True only for a string that is, in full, a store id."""
    return isinstance(value, str) and STORE_ID_RE.fullmatch(value) is not None


def _checked(store_id: str) -> str:
    if not is_store_id(store_id):
        raise ValueError(_REFUSAL)
    return store_id


def store_literal(store_id: str) -> str:
    """The quoted SQL literal of a store id. Raises ``ValueError`` on anything outside the grammar."""
    return "'" + _checked(store_id) + "'"


def store_dir(store_id: str) -> str:
    """The store's directory name under the personal file root: the 32 hexadecimal characters (the ``u:``
    prefix is dropped, so no path component holds a colon)."""
    return _checked(store_id)[2:]


def _digest16(store_id: str) -> str:
    return hashlib.md5(_checked(store_id).encode("ascii")).hexdigest()[:16]


def store_index_name(kind: str, store_id: str) -> str:
    """The name of one per-store partial index: the kind's prefix + the first 16 hexadecimal characters of
    md5(store id). ``kind`` is one of :data:`INDEX_KINDS`."""
    digest = _digest16(store_id)
    prefix = _INDEX_PREFIX.get(kind)
    if prefix is None:
        raise ValueError("not a per-store index kind")
    return prefix + digest


def store_index_names(store_id: str) -> tuple[str, ...]:
    """The store's four index names, in :data:`INDEX_KINDS` order."""
    return tuple(store_index_name(kind, store_id) for kind in INDEX_KINDS)


@dataclass(frozen=True)
class IndexShape:
    """What one kind of per-store index IS: its table (in schema ``km``), its access method, its one key
    column, the key clause as the statement spells it, and whether its predicate also carries ``retrievable``."""

    table: str
    method: str
    column: str
    key_clause: str
    retrievable: bool


#: The shape of each kind. :func:`per_store_index_ddl` builds its statements from this table and the lockstep
#: check (``km.pus.lockstep``) compares a live index with it, so the two cannot disagree. The two chunk HNSW
#: predicates keep the corpus index's ``retrievable`` condition (migration 0060).
INDEX_SHAPES: Final[dict[str, IndexShape]] = {
    "hnsw": IndexShape(
        "chunks",
        "hnsw",
        "embedding",
        "(embedding vector_cosine_ops) WITH (m = 16, ef_construction = 200)",
        True,
    ),
    "hnswv": IndexShape(
        "chunks",
        "hnsw",
        "embedding_v",
        "(embedding_v vector_cosine_ops) WITH (m = 16, ef_construction = 200)",
        True,
    ),
    "gin": IndexShape("chunks", "gin", "tsv", "(tsv)", False),
    "phnsw": IndexShape("pages", "hnsw", "embedding", "(embedding vector_cosine_ops)", False),
}


def per_store_index_ddl(store_id: str, *, concurrently: bool = False) -> list[tuple[str, str]]:
    """``(index name, CREATE INDEX statement)`` for the store's four partial indexes.

    Each index is partial on the store LITERAL, so the planner can match it against a statement that carries the
    same literal. The two chunk HNSW predicates keep the corpus index's ``retrievable`` condition (migration
    0060): the personal dense statement filters on ``c.retrievable`` and so implies them.

    ``concurrently`` adds the keyword and nothing else: the DDL worker builds the indexes of a live store with it
    (``CREATE INDEX CONCURRENTLY`` cannot run inside a transaction). The default is the spike's statement, byte
    for byte.
    """
    lit = store_literal(store_id)
    create = (
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS" if concurrently else "CREATE INDEX IF NOT EXISTS"
    )
    out: list[tuple[str, str]] = []
    for kind in INDEX_KINDS:
        shape = INDEX_SHAPES[kind]
        name = store_index_name(kind, store_id)
        stmt = (
            create
            + " "
            + name
            + " ON km."
            + shape.table
            + " USING "
            + shape.method
            + " "
            + shape.key_clause
            + " WHERE store_id = "
            + lit
        )
        out.append((name, stmt + " AND retrievable" if shape.retrievable else stmt))
    return out


def per_store_drop_ddl(store_id: str, *, concurrently: bool = False) -> list[str]:
    """``DROP INDEX`` for the store's four partial indexes (``concurrently``: as for the create form)."""
    drop = "DROP INDEX CONCURRENTLY IF EXISTS" if concurrently else "DROP INDEX IF EXISTS"
    return [drop + " km." + name for name in store_index_names(store_id)]


__all__ = [
    "CORPUS_SENTINEL",
    "INDEX_KINDS",
    "INDEX_SHAPES",
    "IndexShape",
    "PER_STORE_INDEX_NAME_RE",
    "PER_STORE_INDEX_NAME_SQL_REGEX",
    "STORE_ID_RE",
    "STORE_ID_SQL_REGEX",
    "is_store_id",
    "mint_store_id",
    "per_store_drop_ddl",
    "per_store_index_ddl",
    "store_dir",
    "store_index_name",
    "store_index_names",
    "store_literal",
]
