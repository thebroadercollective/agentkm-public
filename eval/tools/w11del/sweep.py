"""The RESIDUE SWEEP: one generated read a table, over every id-bearing column (the leak-harness idea of
src/km/pus/leak_harness.py, turned on a removal).

Given the ids a removal removed (the document, its passages, facts and relations, and what the scope predicts goes
with them), the sweep counts, table by table, the rows that still carry one of them in ANY column that can hold an
id: uuid, uuid[], text, text[], json and jsonb. It does not know which column is the key: a leftover is found in a
column nobody registered. Reads only; no id is returned, only counts and hashes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Connection

#: an id as the store writes it: a 64-hex fact id (or file hash) or a hyphenated lower-case uuid
ID_RE = "([0-9a-f]{64}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"

UUID_TYPES = frozenset({"uuid"})
UUID_ARRAY_TYPES = frozenset({"_uuid"})
TEXT_TYPES = frozenset({"text", "varchar", "bpchar"})
TEXT_ARRAY_TYPES = frozenset({"_text", "_varchar"})
JSON_TYPES = frozenset({"json", "jsonb"})
#: a vector contributes its NULL-ness only to a content hash (MIG.06: a vector column is never aggregated or cast)
VECTOR_TYPES = frozenset({"vector", "halfvec", "sparsevec"})


def qident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise ValueError(f"not a plain identifier: {name!r}")
    return f'"{name}"'


def column_predicate(column: str, udt: str, alias: str = "t") -> str | None:
    """The SQL test "this column carries a removed id", or None when the type cannot hold an id.

    Binds: ``:u`` the removed uuids (text[] cast to uuid[]), ``:t`` every removed id as text (uuids included)."""
    q = f"{alias}.{qident(column)}"
    if udt in UUID_TYPES:
        return f"{q} = ANY(CAST(:u AS uuid[]))"
    if udt in UUID_ARRAY_TYPES:
        return f"{q} && CAST(:u AS uuid[])"
    if udt in TEXT_ARRAY_TYPES:
        return f"CAST({q} AS text[]) && CAST(:t AS text[])"
    if udt in TEXT_TYPES:
        return (
            f"(length({q}) >= 36 AND EXISTS (SELECT 1 FROM regexp_matches({q}, '{ID_RE}', 'g') m"
            f" WHERE m[1] = ANY(CAST(:t AS text[]))))"
        )
    if udt in JSON_TYPES:
        return (
            f"EXISTS (SELECT 1 FROM regexp_matches(CAST({q} AS text), '{ID_RE}', 'g') m"
            f" WHERE m[1] = ANY(CAST(:t AS text[])))"
        )
    return None


@dataclass(frozen=True)
class TableShape:
    table: str
    columns: tuple[tuple[str, str], ...]  # (column, udt_name)
    pk: tuple[str, ...]

    def has(self, column: str) -> bool:
        return any(c == column for c, _ in self.columns)


def live_schema(conn: Connection, schema: str = "km") -> dict[str, TableShape]:
    """Every BASE table of the schema with its columns and primary key, read from the catalogue."""
    cols: dict[str, list[tuple[str, str]]] = {}
    for table, column, udt in conn.execute(
        text(
            "SELECT c.table_name, c.column_name, c.udt_name FROM information_schema.columns c"
            " JOIN information_schema.tables tb ON tb.table_schema = c.table_schema"
            " AND tb.table_name = c.table_name"
            " WHERE c.table_schema = :s AND tb.table_type = 'BASE TABLE'"
            " ORDER BY c.table_name, c.ordinal_position"
        ),
        {"s": schema},
    ):
        cols.setdefault(str(table), []).append((str(column), str(udt)))
    pks: dict[str, list[str]] = {}
    for table, column in conn.execute(
        text(
            "SELECT tc.table_name, kcu.column_name FROM information_schema.table_constraints tc"
            " JOIN information_schema.key_column_usage kcu ON kcu.constraint_name = tc.constraint_name"
            " AND kcu.table_schema = tc.table_schema AND kcu.table_name = tc.table_name"
            " WHERE tc.table_schema = :s AND tc.constraint_type = 'PRIMARY KEY'"
            " ORDER BY tc.table_name, kcu.ordinal_position"
        ),
        {"s": schema},
    ):
        pks.setdefault(str(table), []).append(str(column))
    return {t: TableShape(t, tuple(c), tuple(pks.get(t, ()))) for t, c in sorted(cols.items())}


def table_predicate(shape: TableShape, alias: str = "t") -> str | None:
    """ "Some column of this row carries a removed id" (None: the table has no id-bearing column)."""
    preds = [p for c, u in shape.columns if (p := column_predicate(c, u, alias)) is not None]
    return "(" + " OR ".join(preds) + ")" if preds else None


def store_predicate(shape: TableShape, store_id: str | None, alias: str = "t") -> str:
    """The personal store's own rows only (a table with no store_id column is read whole)."""
    if store_id is not None and shape.has("store_id"):
        return f" AND {alias}.store_id = :s"
    return ""


@dataclass(frozen=True)
class Residue:
    """What the sweep reads of one table: rows that carry a removed id, with two hashes over those rows."""

    rows: int
    content_md5: str  # the rows' content, the scrub columns left out
    pk_md5: str  # the rows' primary keys
    scrub_nonnull: int  # rows among them with a scrub column still set
    current: int  # page_revisions only: rows that are some page's CURRENT revision


def _binds(removed_uuids: Sequence[str], removed_text: Sequence[str], store_id: str | None) -> dict:
    b: dict[str, object] = {"u": list(removed_uuids), "t": list(removed_text)}
    if store_id is not None:
        b["s"] = store_id
    return b


def _pk_expr(shape: TableShape) -> str:
    """A row's key as text: its primary key, or (a table with none) the hash of the whole row."""
    if shape.pk:
        return "concat_ws('|', " + ", ".join(f"CAST(t.{qident(c)} AS text)" for c in shape.pk) + ")"
    return "md5(CAST(to_jsonb(t) AS text))"


def residue_sql(shape: TableShape, scrub: Sequence[str], store_id: str | None) -> str | None:
    pred = table_predicate(shape)
    if pred is None:
        return None
    drop = [c for c in scrub if shape.has(c)]
    pk_expr = _pk_expr(shape)
    scrub_expr = (
        "(" + " OR ".join(f"t.{qident(c)} IS NOT NULL" for c in drop) + ")" if drop else "false"
    )
    current_expr = (
        "EXISTS (SELECT 1 FROM km.pages p WHERE p.page_id = t.page_id AND p.current_rev = t.rev)"
        if shape.table == "page_revisions"
        else "false"
    )
    return (
        "SELECT count(*),"
        " coalesce(md5(string_agg(h, '' ORDER BY h)), ''),"
        " coalesce(md5(string_agg(k, '' ORDER BY k)), ''),"
        " count(*) FILTER (WHERE scrubbed), count(*) FILTER (WHERE is_current)"
        " FROM (SELECT md5(CAST(to_jsonb(t) - CAST(:drop AS text[]) AS text)) AS h,"
        f" md5({pk_expr}) AS k, {scrub_expr} AS scrubbed, {current_expr} AS is_current"
        f" FROM km.{qident(shape.table)} t WHERE {pred}{store_predicate(shape, store_id)}) x"
    )


def read_residue(
    conn: Connection,
    shape: TableShape,
    removed_uuids: Sequence[str],
    removed_text: Sequence[str],
    scrub: Sequence[str] = (),
    store_id: str | None = None,
) -> Residue:
    sql = residue_sql(shape, scrub, store_id)
    if sql is None or not removed_text:
        return Residue(0, "", "", 0, 0)
    b = _binds(removed_uuids, removed_text, store_id)
    b["drop"] = [c for c in scrub if shape.has(c)]
    n, content, pk, scrubbed, current = conn.execute(text(sql), b).one()
    return Residue(int(n), str(content), str(pk), int(scrubbed), int(current))


def sweep(
    conn: Connection,
    schema: Mapping[str, TableShape],
    removed_uuids: Sequence[str],
    removed_text: Sequence[str],
    scrub_by_table: Mapping[str, Sequence[str]],
    store_id: str | None = None,
) -> dict[str, Residue]:
    """The sweep over every table of the live schema, in name order."""
    return {
        name: read_residue(
            conn, shape, removed_uuids, removed_text, scrub_by_table.get(name, ()), store_id
        )
        for name, shape in sorted(schema.items())
    }


def pk_expr(shape: TableShape, alias: str = "t") -> str:
    """A row's key as text (its primary key columns)."""
    return (
        "concat_ws('|', " + ", ".join(f"CAST({alias}.{qident(c)} AS text)" for c in shape.pk) + ")"
    )


def content_expr(
    shape: TableShape,
    drop: Sequence[str] = (),
    transforms: Mapping[str, str] | None = None,
    alias: str = "t",
) -> str:
    """md5 of a row's CONTENT: every column but ``drop``, a NULL told from an empty value, a vector by its NULL-ness
    only. ``transforms`` replaces a column by an expression over it (``{q}`` = the quoted column)."""
    parts: list[str] = []
    for c, udt in shape.columns:
        if c in drop:
            continue
        q = f"{alias}.{qident(c)}"
        if transforms and c in transforms:
            parts.append(transforms[c].format(q=q))
        elif udt in VECTOR_TYPES:
            parts.append(f"CASE WHEN {q} IS NULL THEN 'v0' ELSE 'v1' END")
        else:
            parts.append(f"coalesce(CAST({q} AS text), chr(9216))")
    if not parts:
        return "md5('')"
    groups = [parts[i : i + 40] for i in range(0, len(parts), 40)]
    inner = ["concat_ws(chr(31), " + ", ".join(g) + ")" for g in groups]
    return "md5(" + " || chr(30) || ".join(inner) + ")"


def content_rows(
    conn: Connection,
    shape: TableShape,
    where: str,
    binds: Mapping[str, object],
    classes: Sequence[tuple[str, Sequence[str] | None]] = (),
    volatile: Sequence[str] = (),
    transforms: Mapping[str, str] | None = None,
    store_id: str | None = None,
) -> dict[str, list[str]]:
    """For the rows matching ``where``: md5 of each key and the hash of its content, as two aligned lists sorted by
    key hash. ``classes`` = (predicate, columns that may move) in order, first match wins; ``None`` columns = the
    whole row is free. A row outside every class is hashed whole (less ``volatile``). Never a key or a value."""
    full = content_expr(shape, volatile, transforms)
    if classes:
        whens = " ".join(
            f"WHEN {pred} THEN "
            + ("'free'" if cols is None else content_expr(shape, [*volatile, *cols], transforms))
            for pred, cols in classes
        )
        expr = f"CASE {whens} ELSE {full} END"
    else:
        expr = full
    b = dict(binds)
    if store_id is not None and shape.has("store_id"):
        b["s"] = store_id
    rows = conn.execute(
        text(
            f"SELECT md5({pk_expr(shape)}), {expr} FROM km.{qident(shape.table)} t"
            f" WHERE {where}{store_predicate(shape, store_id)} ORDER BY 1"
        ),
        b,
    ).all()
    return {"pk": [str(r[0]) for r in rows], "h": [str(r[1]) for r in rows]}


DANGLING_SQL_PATH = Path(__file__).resolve().parent / "sql" / "dangling_key.sql"


def dangling_key(
    conn: Connection, schema: Mapping[str, TableShape], store_id: str | None
) -> dict[str, int]:
    """THE DANGLING KEY over every published page of the store (sql/dangling_key.sql): counts by kind."""
    sql = "\n".join(
        ln
        for ln in DANGLING_SQL_PATH.read_text(encoding="utf-8").splitlines()
        if not ln.startswith("--")
    )
    binds: dict[str, object] = {}
    if store_id is not None and schema["pages"].has("store_id"):
        sql = sql.replace("WHERE p.current_rev > 0", "WHERE p.current_rev > 0 AND p.store_id = :s")
        binds["s"] = store_id
    row = conn.execute(text(sql), binds).mappings().one()
    return {k: int(v) for k, v in row.items()}


def row_keys(
    conn: Connection,
    shape: TableShape,
    removed_uuids: Sequence[str],
    removed_text: Sequence[str],
    scrub: Sequence[str] = (),
    store_id: str | None = None,
) -> dict[str, list[str]]:
    """For the rows that carry a removed id NOW: the hash of each row's key, and of its key with its content (the
    scrub columns left out). Kept history is compared by these, row by row, after the act."""
    pred = table_predicate(shape)
    if pred is None or not removed_text:
        return {"pk": [], "row": []}
    drop = [c for c in scrub if shape.has(c)]
    b = _binds(removed_uuids, removed_text, store_id)
    b["drop"] = drop
    rows = conn.execute(
        text(
            f"SELECT md5({_pk_expr(shape)}), md5({_pk_expr(shape)} || '|' ||"
            " md5(CAST(to_jsonb(t) - CAST(:drop AS text[]) AS text)))"
            f" FROM km.{qident(shape.table)} t WHERE {pred}{store_predicate(shape, store_id)}"
        ),
        b,
    ).all()
    return {"pk": sorted(str(r[0]) for r in rows), "row": sorted(str(r[1]) for r in rows)}


def rows_still_equal(
    conn: Connection,
    shape: TableShape,
    keys: Mapping[str, Sequence[str]],
    scrub: Sequence[str] = (),
) -> tuple[int, int]:
    """(rows of the snapshot still present, rows of the snapshot still present AND byte-equal)."""
    if not keys.get("pk"):
        return (0, 0)
    drop = [c for c in scrub if shape.has(c)]
    present, equal = conn.execute(
        text(
            "SELECT count(*), count(*) FILTER (WHERE md5(k || '|' || h) = ANY(CAST(:rows AS text[]))) FROM"
            f" (SELECT {_pk_expr(shape)} AS k, md5(CAST(to_jsonb(t) - CAST(:drop AS text[]) AS text)) AS h"
            f" FROM km.{qident(shape.table)} t WHERE md5({_pk_expr(shape)}) = ANY(CAST(:pks AS text[]))) x"
        ),
        {"rows": list(keys["row"]), "pks": list(keys["pk"]), "drop": drop},
    ).one()
    return (int(present), int(equal))
