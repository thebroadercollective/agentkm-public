"""THE SIGNAL TABLE of one language: what the pass records and every method replays (plan A1, A5).

Three files under ``<run root>/local-only/table/``, written once by the pass (:mod:`attrkey.legs`), read by the
replay, the sampler and the scorer. They hold property names and example values: never committed (LANE.09).

  rows-<lang>.jsonl      one line per foreign row of the population (:data:`ROW_KEYS`)
  keys-<lang>.jsonl      one line per English key some row of the language shortlists (:data:`KEY_KEYS`)
  signals-<lang>.jsonl   one line per (row, candidate key) (:data:`SIGNAL_KEYS`)

ROW      row_id, lang, name, value_type, n_facts, dimension (the dominant SI dimension of its facts, or None),
         split, stratum (:mod:`attrkey.schema`), proposal (the English name the generation engine suggested; a
         recorded suggestion, never a row), pack_covered (the pack leg reached this row), incidence (the
         "entity|document" pairs the row has facts on), examples (up to 20 ``{entity, value}``), entity_types
KEY      key_id, name, value_type, n_facts, dimension, n_aliases (aliases of THIS language the key already
         carries), alias_incidence (the "entity|document" pairs on which a fact of this language already sits
         under the key with an own-script name), examples, entity_types
SIGNAL   row_id, key_id, routes (which shortlist routes found the key: own, prop, shared), cos_own, cos_prop,
         rank_own, rank_prop (1 = nearest; None = not in that route's top 5), names (d3's answer to the NAMES
         question: ``{p, mass}`` or None), context (the same for CONTEXT), pack (None when the pack leg did not
         read the pair, else ``{replicates: [{verdict, confidence} x3], swap: {verdict, confidence}}``), guards
         (the row-local guard facts, :func:`attrkey.guards.row_local`), signals (report-only: entity_types,
         text_shape, wordlist, n_comparable, n_conflict)

A table is ORDER-FREE: :func:`load` sorts every file by id, so nothing downstream can depend on the order the
legs happened to write in.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from attrkey import schema as S

ROW_KEYS = (
    "row_id",
    "lang",
    "name",
    "value_type",
    "n_facts",
    "dimension",
    "split",
    "stratum",
    "proposal",
    "pack_covered",
    "incidence",
    "examples",
    "entity_types",
)
KEY_KEYS = (
    "key_id",
    "name",
    "value_type",
    "n_facts",
    "dimension",
    "n_aliases",
    "alias_incidence",
    "examples",
    "entity_types",
)
SIGNAL_KEYS = (
    "row_id",
    "key_id",
    "routes",
    "cos_own",
    "cos_prop",
    "rank_own",
    "rank_prop",
    "names",
    "context",
    "pack",
    "guards",
    "signals",
)
ROUTES = ("own", "prop", "shared")
VERDICTS = ("same", "different", "unsure")
SHORTLIST_TOP = 5

Pair = tuple[str, str]


class TableError(ValueError):
    """The table is not what the replay can read. Nothing is repaired."""


def table_dir(root: Path) -> Path:
    return root / "local-only" / "table"


def paths(root: Path, lang: str) -> dict[str, Path]:
    d = table_dir(root)
    return {name: d / f"{name}-{lang}.jsonl" for name in ("rows", "keys", "signals")}


@dataclass(frozen=True)
class Table:
    lang: str
    rows: Mapping[str, Mapping[str, Any]]
    keys: Mapping[str, Mapping[str, Any]]
    signals: tuple[Mapping[str, Any], ...]

    def by_row(self) -> dict[str, list[Mapping[str, Any]]]:
        out: dict[str, list[Mapping[str, Any]]] = {r: [] for r in self.rows}
        for s in self.signals:
            out[s["row_id"]].append(s)
        return out

    def signal(self) -> dict[Pair, Mapping[str, Any]]:
        return {(s["row_id"], s["key_id"]): s for s in self.signals}


def _check(what: str, rec: Any, keys: tuple[str, ...]) -> None:
    if not isinstance(rec, dict) or tuple(rec) != keys:
        raise TableError(f"{what}: keys must be exactly {keys} in that order")


def build(lang: str, rows: Iterable[dict], keys: Iterable[dict], signals: Iterable[dict]) -> Table:
    """Validate and sort. Refuses a repeated id, a signal of an unknown row or key, a row of another language."""
    row_map: dict[str, dict] = {}
    for r in rows:
        _check("row", r, ROW_KEYS)
        if (
            r["lang"] != lang
            or r["split"] not in S.SPLITS
            or r["stratum"] != S.stratum_of(r["n_facts"])
        ):
            raise TableError(
                f"row of language {r['lang']!r}: wrong language, split or stratum for table {lang}"
            )
        if r["row_id"] in row_map:
            raise TableError("a row id repeats")
        row_map[r["row_id"]] = r
    key_map: dict[str, dict] = {}
    for k in keys:
        _check("key", k, KEY_KEYS)
        if k["key_id"] in key_map:
            raise TableError("a key id repeats")
        key_map[k["key_id"]] = k
    sigs: dict[Pair, dict] = {}
    for s in signals:
        _check("signal", s, SIGNAL_KEYS)
        if s["row_id"] not in row_map or s["key_id"] not in key_map:
            raise TableError("a signal names a row or a key the table does not hold")
        if not s["routes"] or any(r not in ROUTES for r in s["routes"]):
            raise TableError("a signal needs at least one known shortlist route")
        if (s["row_id"], s["key_id"]) in sigs:
            raise TableError("a (row, key) pair repeats")
        sigs[(s["row_id"], s["key_id"])] = s
    return Table(
        lang=lang,
        rows=dict(sorted(row_map.items())),
        keys=dict(sorted(key_map.items())),
        signals=tuple(sigs[p] for p in sorted(sigs)),
    )


def read_lines(path: Path) -> list[dict]:
    return [json.loads(ln) for ln in S.split_lines(path.read_text(encoding="utf-8")) if ln.strip()]


def load(root: Path, lang: str) -> Table:
    p = paths(root, lang)
    for f in p.values():
        if not f.is_file():
            raise TableError(f"the table of {lang} is not complete: {f.name} is missing")
    return build(lang, read_lines(p["rows"]), read_lines(p["keys"]), read_lines(p["signals"]))


def write(root: Path, table: Table) -> dict[str, str]:
    """Write the three files in id order; returns ``{file name: sha256}`` for the committed counts."""
    p = paths(root, table.lang)
    table_dir(root).mkdir(parents=True, exist_ok=True)
    out: dict[str, str] = {}
    for name, records in (
        ("rows", table.rows.values()),
        ("keys", table.keys.values()),
        ("signals", table.signals),
    ):
        text = S.lines_text(records)
        p[name].write_text(text, encoding="utf-8")
        out[p[name].name] = S.sha256_text(text)
    return out
