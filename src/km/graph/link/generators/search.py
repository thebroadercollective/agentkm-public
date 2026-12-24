"""THE STORE READS of the name-form generators (lane L3b; DESIGN-KG r1.6 1.5.3): shortlists through the indexes that
exist (trigram over the alias and its stored romanisations, (language, name key), the Farsi key). No column holds a loose
key or a stem, so the index finds rows that look alike and :mod:`km.graph.link.generators.names` says what they share.

DETERMINISTIC ON ANY COPY OF THE STORE (1.11): a probe keeps its best rows by similarity, then by the alias text; where the
cut falls inside a group equal in all of that, the WHOLE group goes (and is counted): which of its rows PostgreSQL would
have kept is not the same on two copies. Reads only."""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, NamedTuple

from sqlalchemy import Connection, text

from km.claims.fa_key import FA_LANGUAGE, alias_key_fa, has_arabic_letter
from km.claims.translit import (
    english_variants,
    fa_romanize_variants,
    han_pinyin,
    has_han,
    translit_variants,
)
from km.common.lang import Script
from km.graph.contract.cells import merge_cell_of
from km.graph.contract.fragments import standing_predicate
from km.graph.contract.vocab import MERGE_CELLS
from km.graph.link.data import LIST_LANGUAGES
from km.graph.link.generators.names import scripts_of

__all__ = [
    "PROBE_ROWS",
    "Hit",
    "Probe",
    "acronym_rows",
    "by_farsi_key",
    "by_name_key",
    "look_alikes",
    "partner_languages",
    "romanised",
    "romanised_probes",
]

#: The rows one probe keeps before the name functions read them.
PROBE_ROWS: Final = 200
#: A longer alias that CONTAINS the probe is read only while it is at most this much longer (a type word, a maker's name, a
#: version), not a sentence about it.
CONTAINED_EXTRA: Final = 48


class Probe(NamedTuple):
    """One text to look for, for one entity of the document. ``form``: the alias it was made from, ``key`` its name key."""

    entity_id: uuid.UUID
    text: str
    language: str
    form: str
    key: str


@dataclass(frozen=True)
class Hit:
    """An alias row of another entity that a probe found."""

    probe: Probe
    entity_id: uuid.UUID
    alias: str
    language: str
    name_key: str
    score: float
    same_stems: bool = False


def partner_languages(language: str) -> tuple[str, ...]:
    """The languages whose entities a pair of this one may have a merge cell with (its own among them)."""
    known = {*LIST_LANGUAGES, "ar", language}
    return tuple(sorted(x for x in known if merge_cell_of(language, x) in MERGE_CELLS))


def _rows(
    conn: Connection,
    sql: str,
    probes: Sequence[Probe],
    dropped: Counter[str],
    label: str,
    *,
    terms: bool,
    **kw: object,
) -> list[Hit]:
    """Run a probe statement. Its rows: n (the probe's place), entity_id, alias, language, name_key, score[, same_stems],
    the best first inside a probe; one more than PROBE_ROWS where there are more."""
    if not probes:
        return []
    params: dict[str, object] = {
        "n": list(range(len(probes))),
        "probes": [p.text for p in probes],
        "languages": [p.language for p in probes],
        "partners": ["|".join(partner_languages(p.language)) for p in probes],
        "entities": [p.entity_id for p in probes],
        "keep": PROBE_ROWS + 1,
        **kw,
    }
    statement = text(sql.replace("{standing}", standing_predicate("e", include_terms=terms)))
    found: dict[int, list[Hit]] = {}
    for r in conn.execute(statement, params):
        hit = Hit(
            probes[r.n],
            r.entity_id,
            r.alias,
            r.language,
            r.name_key,
            float(r.score),
            bool(r.same_stems),
        )
        found.setdefault(r.n, []).append(hit)
    out: list[Hit] = []
    for n in sorted(found):
        hits = found[n]
        if len(hits) > PROBE_ROWS:
            last = hits[-1]
            edge = (last.score, last.alias, last.language)
            hits = [h for h in hits if (h.score, h.alias, h.language) != edge]
            dropped[f"{label}.shortlist_cut"] += 1
        out += hits
    return out


#: A row of another live entity that may be a side, in a language the probe's has a cell with.
_OTHER = (
    " FROM km.entity_aliases a JOIN km.entities e ON e.entity_id = a.entity_id"
    " WHERE a.name_key IS NOT NULL AND a.entity_id <> p.entity_id"
    " AND e.merged_into IS NULL AND e.status <> 'merged' AND {standing}"
)
_PROBES = (
    "WITH p AS MATERIALIZED (SELECT * FROM unnest(CAST(:n AS int[]), CAST(:probes AS text[]),"
    " CAST(:languages AS text[]), CAST(:partners AS text[]), CAST(:entities AS uuid[]))"
    " AS u(n, probe, language, partners, entity_id))"
)
_BEST = ' ORDER BY score DESC, a.alias COLLATE "C", a.language COLLATE "C" LIMIT :keep) h ORDER BY p.n, h.score DESC,'
_BEST += ' h.alias COLLATE "C", h.language COLLATE "C", h.entity_id'

#: G-TRGM, G-STEM, G-LOOSE, G-SUBSET, G-VERSION, G-PERSON: the aliases that look like the probe, or contain it.
#: ``same_stems``: both sides give the same words under the language's own text-search configuration, the keyword leg's
#: (km.lang_regconfig; NULL for zh: no rule).
_LOOK_ALIKES_SQL = (
    _PROBES + " SELECT p.n, h.* FROM p CROSS JOIN LATERAL ("
    "SELECT a.entity_id, a.alias, a.language, a.name_key, similarity(a.alias, p.probe) AS score,"
    " (a.language = p.language AND km.lang_regconfig(a.language) IS NOT NULL"
    "  AND tsvector_to_array(to_tsvector(km.lang_regconfig(a.language), a.alias)) <> '{}'"
    "  AND tsvector_to_array(to_tsvector(km.lang_regconfig(a.language), a.alias))"
    "    = tsvector_to_array(to_tsvector(km.lang_regconfig(p.language), p.probe))) AS same_stems"
    + _OTHER
    + " AND (a.alias % p.probe OR (a.alias %> p.probe AND length(a.alias) <= length(p.probe) + :extra))"
    " AND a.language = ANY(string_to_array(p.partners, '|'))" + _BEST
)


def look_alikes(
    conn: Connection, probes: Sequence[Probe], dropped: Counter[str], *, terms: bool
) -> list[Hit]:
    return _rows(
        conn, _LOOK_ALIKES_SQL, probes, dropped, "name_probe", terms=terms, extra=CONTAINED_EXTRA
    )


_COLUMNS: Final = (
    "alias",
    "alias_translit",
    "alias_translit_en",
    "alias_translit_fa",
    "alias_translit_pinyin",
)


def _romanised_sql(column: str) -> str:
    # spacing is no part of a romanisation ('zheng zhou', 'Zhengzhou'): equal letters score 1
    return (
        _PROBES + " SELECT p.n, h.* FROM p CROSS JOIN LATERAL ("
        "SELECT a.entity_id, a.alias, a.language, a.name_key, false AS same_stems,"
        f" CASE WHEN replace(lower(a.{column}), ' ', '') = replace(lower(p.probe), ' ', '') THEN 1.0::real"
        f"  ELSE similarity(a.{column}, p.probe) END AS score"
        + _OTHER
        + f" AND a.{column} % p.probe AND a.language = ANY(string_to_array(p.partners, '|'))"
        + _BEST
    )


def romanised_probes(
    entity_id: uuid.UUID, form: str, language: str, key: str
) -> list[tuple[str, Probe]]:
    """(column, probe) of one name: a Cyrillic, Han or Farsi name by its romanisations against Latin-script names; a
    Latin-script name against the stored romanisations of the others. The romanisers are the stored columns' own."""
    scripts = scripts_of([form])

    def probe(t: str) -> Probe:
        return Probe(entity_id, t, language, form, key)

    if Script.CYRILLIC in scripts:
        spelled = sorted({*translit_variants(form), *english_variants(form, cap=4)})
        return [("alias", probe(v)) for v in spelled if v.strip()]
    if has_han(form):
        pinyin = han_pinyin(form) or ""
        # stored a syllable a word ('zheng zhou'); a Latin text writes one word
        return [("alias", probe(v)) for v in sorted({pinyin, pinyin.replace(" ", "")}) if v]
    if has_arabic_letter(form):
        if language != FA_LANGUAGE:
            return []  # the table is Farsi's: an Arabic name is not read by it
        return [("alias", probe(v)) for v in fa_romanize_variants(form)]
    if Script.LATIN in scripts:
        return [(c, probe(form)) for c in _COLUMNS if c != "alias"]
    return []


#: A Latin name of one word against the stored pinyin of one syllable a word: 'zheng zhou' and 'Zhengzhou' share too few
#: trigrams where the syllables are short. One read of the Han rows a document, no index.
_PINYIN_SQL = (
    _PROBES
    + " SELECT p.n, a.entity_id, a.alias, a.language, a.name_key, 1.0::real AS score, false AS same_stems"
    " FROM p JOIN km.entity_aliases a ON a.alias_translit_pinyin IS NOT NULL"
    "  AND replace(a.alias_translit_pinyin, ' ', '') = replace(lower(p.probe), ' ', '')"
    " JOIN km.entities e ON e.entity_id = a.entity_id"
    " WHERE a.name_key IS NOT NULL AND a.entity_id <> p.entity_id"
    " AND a.language = ANY(string_to_array(p.partners, '|'))"
    " AND e.merged_into IS NULL AND e.status <> 'merged' AND {standing} AND CAST(:keep AS int) > 0"
    ' ORDER BY p.n, a.alias COLLATE "C", a.language COLLATE "C", a.entity_id'
)


def romanised(
    conn: Connection, probes: Sequence[tuple[str, Probe]], dropped: Counter[str], *, terms: bool
) -> list[Hit]:
    of_pinyin = [p for c, p in probes if c == "alias_translit_pinyin"]
    out = _rows(conn, _PINYIN_SQL, of_pinyin, dropped, "translit_probe", terms=terms)
    for column in _COLUMNS:
        of_column = [p for c, p in probes if c == column]
        out += _rows(
            conn, _romanised_sql(column), of_column, dropped, "translit_probe", terms=terms
        )
    return out


_FA_KEY_SQL = (
    _PROBES
    + " SELECT p.n, a.entity_id, a.alias, a.language, a.name_key, 1.0::real AS score, false AS same_stems"
    " FROM p JOIN km.entity_aliases a ON a.alias_key_fa = p.probe JOIN km.entities e ON e.entity_id = a.entity_id"
    " WHERE a.name_key IS NOT NULL AND a.entity_id <> p.entity_id"
    " AND e.merged_into IS NULL AND e.status <> 'merged' AND {standing} AND CAST(:keep AS int) > 0"
    ' ORDER BY p.n, a.alias COLLATE "C", a.language COLLATE "C", a.entity_id'
)


def by_farsi_key(
    conn: Connection, probes: Sequence[Probe], dropped: Counter[str], *, terms: bool
) -> list[Hit]:
    """Farsi names equal but for the half-space, the marks and the Arabic letter forms (alias_key_fa)."""
    keyed = [p._replace(text=k) for p in probes if (k := alias_key_fa(p.form, p.language))]
    return _rows(conn, _FA_KEY_SQL, keyed, dropped, "fa_key_probe", terms=terms)


_NAME_KEY_SQL = text(
    "SELECT DISTINCT a.entity_id, a.alias, a.language, a.name_key FROM km.entity_aliases a"
    " JOIN km.entities e ON e.entity_id = a.entity_id"
    " WHERE a.language = ANY(CAST(:languages AS text[])) AND a.name_key = ANY(CAST(:keys AS text[]))"
    " AND e.merged_into IS NULL AND e.status <> 'merged'"
)


def by_name_key(
    conn: Connection, keys: Iterable[str], languages: Iterable[str]
) -> dict[str, list[tuple[uuid.UUID, str, str]]]:
    """{name key: (entity, alias, language)} of the live entities that hold one of these keys."""
    wanted = {"keys": sorted(set(keys)), "languages": sorted(set(languages))}
    out: dict[str, list[tuple[uuid.UUID, str, str]]] = {}
    if wanted["keys"] and wanted["languages"]:
        for e, alias, language, key in conn.execute(_NAME_KEY_SQL, wanted):
            out.setdefault(key, []).append((e, alias, language))
    return out


_ACRONYM_ROWS_SQL = text(
    "SELECT a.entity_id, a.alias, a.language, a.name_key FROM km.entity_aliases a"
    " JOIN km.entities e ON e.entity_id = a.entity_id"
    " WHERE a.language = ANY(CAST(:languages AS text[])) AND a.name_key IS NOT NULL AND a.alias ~ '\\s'"
    " AND (left(a.name_key, 1) = ANY(CAST(:first AS text[])) OR left(a.name_key, 1) !~ '[a-zа-я]')"
    " AND e.merged_into IS NULL AND e.status <> 'merged'"
)


def acronym_rows(
    conn: Connection, acronyms: Mapping[str, object], languages: Iterable[str]
) -> list[tuple[uuid.UUID, str, str, str]]:
    """The names of two or more words that start with the first letter of one of ``acronyms`` (or with a marked one, 'É',
    whose fold the caller reads): the only read without an index, made once a document and only where the document has
    a short form."""
    first = sorted({a[0] for a in acronyms})
    if not first:
        return []
    rows = conn.execute(_ACRONYM_ROWS_SQL, {"languages": sorted(set(languages)), "first": first})
    return [(r.entity_id, r.alias, r.language, r.name_key) for r in rows]
