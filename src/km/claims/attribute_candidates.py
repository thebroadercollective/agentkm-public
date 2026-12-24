"""The attribute names a document's extraction can be offered, read BY INDEX (OI-1082, child (a) of OI-1328; R-147-279).

``extract.select_known_attributes`` picks the offered list (``[extraction].known_attributes_cap`` names) from registry
rows. It used to be handed EVERY canonical row, a read that grew with the store and was therefore capped
(``known_attributes_registry_read_max``); past the cap the rows kept were uneven by script, so rarely used Cyrillic, Han
and Arabic-script names could no longer be offered. This module hands it only the rows that can reach the list, and the
list it returns is THE SAME, name for name and in order, as from the whole registry: there is nothing left to cap.

WHY THE SMALLER INPUT IS ENOUGH. The selector sorts each language pool by (tier, live facts, name) and never takes a row
past position ``cap`` of a pool. A row's tier is >= 1 only when EVERY token of its name (or of an alias) starts like a
word of the document. So the input is equivalent when it holds

1. every name the document evidences (tier >= 1), and
2. for each pool that may take unevidenced filler, its ``cap`` most used names (:func:`_filler`), read only when the
   evidenced names do not already fill the list.

HOW (1) IS READ. Migration 0100 indexes the first and the last token of a canonical name (6-character prefixes, the
document side's own rule); a name the document evidences has both among the document's prefixes. The index only narrows:
``extract._attr_tier`` still decides, so a name it returns in excess costs time and never changes the list. A name that
could be MISSED is read without the index instead (:func:`_unkeyed_pattern`: a script no active language uses, or a
prefix length below the indexed 6), and so is every name that has an alias.

WHAT STILL GROWS: (1) with the names made of the document's own words; (2) with the live facts, in one index-only count,
on the documents that need filler. Neither drops a name.

``live facts`` keeps the rule of W1-7 / OI-1132: a fact the Farsi safe form recovered (``support.boundary``) is not
counted, and a name ALL of whose facts are recovered ones is left out; a name with no fact at all stays.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.common.lang import KNOWN, SCRIPT_RANGES, active

__all__ = ["FIRST_KEY_SQL", "KEY_LEN", "LAST_KEY_SQL", "UNCOUNTED_SQL", "load_candidates"]

#: The indexed prefix length. ``known_attributes_prefix_len`` >= this is served by the index (a longer shared prefix
#: implies a shared 6); below it every name is read (:func:`_unkeyed_pattern`).
KEY_LEN = 6


def _bracket(ranges: Iterable[tuple[int, int]]) -> str:
    """The inside of a PostgreSQL bracket expression, in ASCII escapes (the schema snapshot's scratch database is
    SQL_ASCII and refuses raw non-ASCII)."""

    def cp(i: int) -> str:
        return f"\\u{i:04X}" if i <= 0xFFFF else f"\\U{i:08X}"

    return "".join(f"{cp(lo)}-{cp(hi)}" for lo, hi in ranges)


#: ``extract._build_attr_token_re``'s class with every script of the registry, whichever languages are active.
_WORD = "0-9" + _bracket(r for ranges in SCRIPT_RANGES.values() for r in ranges)
#: Python lowers U+0130 to "i" + a combining dot, which ends a token; PostgreSQL lowers it to "i" alone.
_LOWERED = r"lower(regexp_replace(canonical_name, '\u0130', 'i ', 'g'))"
#: Migration 0100's two index expressions (tests/integration/test_attr_candidates.py pins them to the migration's text
#: and to a plan that uses the index).
FIRST_KEY_SQL = f"left(substring({_LOWERED} from '[{_WORD}]+'), {KEY_LEN})"
LAST_KEY_SQL = f"left(substring({_LOWERED} from '([{_WORD}]+)[^{_WORD}]*$'), {KEY_LEN})"
#: The facts the live count must leave out or look at again: replaced ones and recovered ones (migration 0100's
#: partial index holds exactly these). ``?`` and not ``-> .. IS NOT NULL``: the same rows (a support record is an
#: object), but the planner takes the latter for nearly every row and reads the whole table.
UNCOUNTED_SQL = "(superseded_by IS NOT NULL OR support ? 'boundary')"

_COLS = "attribute_id, canonical_name, value_type, canonical_unit, aliases"

_KEYED_SQL = text(
    f"SELECT {_COLS} FROM km.attributes WHERE status = 'canonical'"
    f" AND {FIRST_KEY_SQL} = ANY(CAST(:keys AS text[]))"
    f" AND {LAST_KEY_SQL} = ANY(CAST(:keys AS text[]))"
)
_ALIASED_SQL = text(
    f"SELECT {_COLS} FROM km.attributes WHERE status = 'canonical' AND aliases <> '[]'::jsonb"
)
_UNKEYED_SQL = text(
    f"SELECT {_COLS} FROM km.attributes WHERE status = 'canonical'"
    " AND lower(canonical_name) ~ CAST(:pattern AS text)"
)
_LIVE_SQL = text(
    "SELECT attribute_id, count(*) AS n FROM km.claims"
    " WHERE superseded_by IS NULL AND attribute_id = ANY(CAST(:ids AS uuid[])) GROUP BY 1"
)
_UNCOUNTED_GROUPS = (
    "SELECT attribute_id,"
    " count(*) FILTER (WHERE superseded_by IS NULL) AS live_recovered,"
    " bool_and(COALESCE(support ? 'boundary', false)) AS all_recovered"
    f" FROM km.claims WHERE {UNCOUNTED_SQL}"
)
_UNCOUNTED_BY_ID_SQL = text(
    f"{_UNCOUNTED_GROUPS} AND attribute_id = ANY(CAST(:ids AS uuid[])) GROUP BY 1"
)


def _filler_sql(claimless: bool) -> Any:
    """The ``cap`` most used names of each asked pool. The CASE is ``extract._attr_language`` (the patterns are bound
    from its own character sets); the selector labels the rows again. ``claimless`` (a floor below 1) also admits the
    names with no counted fact, so it starts from the names instead of from the counted facts."""
    join = "km.attributes a LEFT JOIN live l" if claimless else "live l JOIN km.attributes a"
    return text(
        "WITH live AS MATERIALIZED (SELECT attribute_id, count(*) AS n FROM km.claims WHERE superseded_by IS NULL"
        " GROUP BY 1 HAVING count(*) >= CAST(:floor AS bigint)),"
        f" uncounted AS MATERIALIZED ({_UNCOUNTED_GROUPS} GROUP BY 1),"
        " named AS (SELECT a.attribute_id, a.canonical_name, a.value_type, a.canonical_unit, a.aliases,"
        " COALESCE(l.n, 0) - COALESCE(u.live_recovered, 0) AS claim_count, u.all_recovered,"
        " CASE WHEN a.canonical_name ~ CAST(:zh AS text) THEN 'zh' WHEN a.canonical_name ~ CAST(:fa AS text) THEN 'fa'"
        " WHEN a.canonical_name ~ CAST(:ru AS text) THEN 'ru' ELSE 'en' END AS pool"
        f" FROM {join} USING (attribute_id) LEFT JOIN uncounted u USING (attribute_id)"
        " WHERE a.status = 'canonical'),"
        " ranked AS (SELECT *, row_number() OVER (PARTITION BY pool ORDER BY claim_count DESC,"
        ' canonical_name COLLATE "C") AS place'
        " FROM named WHERE claim_count >= CAST(:floor AS bigint)"
        " AND (claim_count > 0 OR all_recovered IS NOT TRUE) AND pool = ANY(CAST(:pools AS text[])))"
        f" SELECT {_COLS}, claim_count FROM ranked WHERE place <= CAST(:cap AS bigint)"
    )


_FILLER_SQL = {claimless: _filler_sql(claimless) for claimless in (False, True)}


def _unkeyed_pattern(prefix_len: int) -> str | None:
    """The names the index could MISS, as a pattern over the lowered name, or None when it can miss none.

    The keys are cut with every script of the registry. A script no ACTIVE language uses separates tokens for the
    selector, so a name carrying one is keyed differently from how the selector reads it: those names are read without
    the index. A prefix shorter than the indexed one shares no key: every name is read."""
    if prefix_len < KEY_LEN:
        return ""
    used = {KNOWN[c].script for c in active() if c in KNOWN}
    unused = [r for script, ranges in SCRIPT_RANGES.items() if script not in used for r in ranges]
    return f"[{_bracket(unused)}]" if unused else None


def _pool_patterns() -> dict[str, str]:
    """``extract._attr_language``'s three tests as patterns; a pattern that cannot match when fa is not active."""
    from km.claims.extract import _CYRILLIC_RE, _HAN_RE
    from km.common.fa_fold import ARABIC_LETTER

    letters = sorted(map(ord, ARABIC_LETTER))
    starts = [i for i in letters if i - 1 not in letters]
    ends = [i for i in letters if i + 1 not in letters]
    arabic = _bracket(zip(starts, ends, strict=True))
    return {
        "zh": _HAN_RE.pattern,
        "fa": f"[{arabic}]" if "fa" in active() else "(?!)",
        "ru": _CYRILLIC_RE.pattern,
    }


def _with_counts(conn: Connection, rows: Mapping[Any, Mapping[str, Any]]) -> dict[Any, dict]:
    """``rows`` with their counted live facts, without the names all of whose facts are recovered ones."""
    if not rows:
        return {}
    ids = {"ids": [str(i) for i in rows]}
    live = {r.attribute_id: int(r.n) for r in conn.execute(_LIVE_SQL, ids)}
    uncounted = {r.attribute_id: r for r in conn.execute(_UNCOUNTED_BY_ID_SQL, ids)}
    out: dict[Any, dict] = {}
    for i, row in rows.items():
        u = uncounted.get(i)
        # never below 0: a fact replaced between the two reads is missing from the first and counted in the second
        n = max(0, live.get(i, 0) - (int(u.live_recovered) if u is not None else 0))
        if n == 0 and u is not None and u.all_recovered:
            continue
        out[i] = {**row, "claim_count": n}
    return out


def load_candidates(
    conn: Connection,
    ext: Mapping[str, Any],
    chunk_texts: Sequence[str],
    chunk_languages: Sequence[str],
) -> tuple[list[dict], dict]:
    """The registry rows to hand ``extract.select_known_attributes`` for this document (module docstring), and
    ``{"n_evidenced", "filler_read"}``. Rows carry canonical_name, value_type, canonical_unit, aliases, claim_count."""
    from km.claims import extract as x

    cap = int(ext["known_attributes_cap"])
    prefix_len = int(ext["known_attributes_prefix_len"])
    if cap <= 0:
        return [], {"n_evidenced": 0, "filler_read": False}
    toks: set[str] = set()
    for txt in chunk_texts:
        toks.update(x._ATTR_TOKEN_RE.findall(txt.lower()))
    prefs = {t[:prefix_len] for t in toks}

    read = [conn.execute(_KEYED_SQL, {"keys": sorted({t[:KEY_LEN] for t in toks})})]
    read.append(conn.execute(_ALIASED_SQL))
    pattern = _unkeyed_pattern(prefix_len)
    if pattern is not None:
        read.append(conn.execute(_UNKEYED_SQL, {"pattern": pattern}))
    found = {
        r["attribute_id"]: dict(r)
        for result in read
        for r in result.mappings()
        if any(
            x._attr_tier(str(n), toks, prefs, prefix_len)
            for n in (r["canonical_name"], *(r["aliases"] or []))
        )
    }
    rows = _with_counts(conn, found)
    evidenced = len(rows)

    pools = x._attr_filler_pools(list(chunk_languages))
    have = dict.fromkeys(x._ATTR_POOL_LANGS, 0)
    for r in rows.values():
        have[x._attr_language(r["canonical_name"])] += 1
    need = _pools_short_of_names(have, pools, list(chunk_languages), cap, ext)
    if need:
        floor = int(ext.get("known_attributes_min_claims_tier0", 0))
        filler = conn.execute(
            _FILLER_SQL[floor < 1], {"floor": floor, "cap": cap, "pools": need, **_pool_patterns()}
        )
        for r in filler.mappings():
            rows.setdefault(r["attribute_id"], dict(r))
    return list(rows.values()), {"n_evidenced": evidenced, "filler_read": bool(need)}


def _pools_short_of_names(
    have: Mapping[str, int],
    pools: Sequence[str],
    chunk_languages: list[str],
    cap: int,
    ext: Mapping[str, Any],
) -> list[str]:
    """The filler pools to read, or [] when no filler can reach the list: every pool that may take filler already has a
    name (so which pools share the quota is settled) and every quota is met by evidenced names."""
    from km.claims import extract as x

    short = [p for p in pools if have[p] < cap]
    if any(not have[p] for p in pools):
        return short
    quotas = x._attr_quotas([p for p in x._ATTR_POOL_LANGS if have[p]], chunk_languages, cap, ext)
    return short if any(quotas[p] > have[p] for p in quotas) else []
