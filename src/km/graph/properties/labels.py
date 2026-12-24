"""THE CONFIRMED WORDINGS (OI-1208; CARD-PROPLABEL r1.2 6.2, D-1928; R-147-67): per (kind, language) the list of property
wordings two blind readers agreed belong to a hide kind. The ONLY thing the hide for a property can act on
(:mod:`km.graph.properties.hide`); standing here hides nothing by itself, the hide list does.

IMPORTED FROM THE CHECK'S OWN TWO FILES: the wordings (its local-only LISTS file) and the counts record that says, cell by
cell, what the check's word is. A cell is taken only when that word is LIST-LICENSED and the two files agree on how many
wordings it holds: a list the check held back is in the first file too. A named cell REPLACES what stood for it; an empty
replacement takes it back.

EXACT RETURN. A confirmed wording's row stands over the machine's. What stood there before is kept in the audit row of the
import, by the hash of its key and without its text, for EVERY wording that stands confirmed, so that the newest row alone
is enough to undo. Released, a wording gets that machine row back, or none if it had none."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from km.graph.errors import ContractViolation
from km.graph.properties import wordmap
from km.graph.properties.categories import LIST_VERSION
from km.graph.properties.hide import QUANTITY_VETO
from km.graph.properties.wording import WordingKey, fits, key_sha, normal_wording

__all__ = [
    "ACTION",
    "CELLS",
    "Cell",
    "ConfirmedList",
    "checked_cell",
    "put",
    "read_lists",
    "standing",
]

ACTION = "property.label"
#: the check's kinds (its cell names) and the categories they are
KINDS: dict[str, str] = {
    "REC": "CITATION_RECORD",
    "NUM": "DOC_NUMBERING",
    "NOT": "NOTATION_SYMBOL",
    "CMP": "COMPLETENESS",
}
#: the languages the check reads; a wording of any other is confirmed by nothing
LANGUAGES: tuple[str, ...] = ("en", "ru", "zh", "fa")
CELLS: tuple[str, ...] = tuple(f"{k}-{lang}" for k in KINDS for lang in LANGUAGES)
LICENSED = "LIST-LICENSED"


@dataclass(frozen=True)
class Cell:
    category: str
    language: str

    @classmethod
    def of(cls, name: str) -> Cell:
        if name not in CELLS:
            raise ContractViolation("a cell is <kind>-<language>, as the labelled check names it")
        kind, _, lang = name.partition("-")
        return cls(KINDS[kind], lang)


def checked_cell(name: str) -> str:
    Cell.of(name)
    return name


@dataclass(frozen=True)
class ConfirmedList:
    """The cells to replace, with their wordings, and where they were read."""

    cells: Mapping[str, tuple[WordingKey, ...]]
    source_sha256: str


def read_lists(lists: Path, record: Path, cells: Iterable[str] | None = None) -> ConfirmedList:
    """The licensed cells of one run of the check (all of them, or the named ones). A refusal never quotes a wording."""
    raw, word = lists.read_bytes(), record.read_bytes()
    try:
        texts, words = json.loads(raw), json.loads(word)["lists"]
    except (ValueError, KeyError, TypeError):
        raise ContractViolation("not the labelled check's list file and counts record") from None
    if not isinstance(texts, dict) or not isinstance(words, dict):
        raise ContractViolation("not the labelled check's list file and counts record")
    named = tuple(cells) if cells is not None else None
    out: dict[str, tuple[WordingKey, ...]] = {}
    for name in named if named is not None else sorted(words):
        cell = Cell.of(name)
        said = words.get(name) or {}
        if said.get("word") != LICENSED:
            if named is None:
                continue
            raise ContractViolation(f"{name}: the check's word is not {LICENSED}")
        keys = []
        for item in texts.get(name) or []:
            key = WordingKey(cell.language, str(item["wording"]), str(item["vt"]))
            if key.norm_surface != normal_wording(key.norm_surface) or not fits(key):
                raise ContractViolation(f"{name}: a wording is not in the table's own form")
            if key.value_type == "quantity" and cell.category in QUANTITY_VETO:
                raise ContractViolation(f"{name}: a quantity is never confirmed for this kind")
            keys.append(key)
        if len(set(keys)) != len(keys) or len(keys) != said.get("confirmed"):
            raise ContractViolation(f"{name}: the list and the check's own count differ")
        out[name] = tuple(sorted(keys))
    if not out:
        raise ContractViolation("no cell of this record is licensed")
    return ConfirmedList(out, hashlib.sha256(raw + word).hexdigest())


def standing(conn: Connection) -> dict[WordingKey, wordmap.MapRow]:
    return {k: r for k, r in wordmap.read_all(conn).items() if r.method == wordmap.LABEL}


def _image(row: wordmap.MapRow) -> list[Any]:
    at = row.mapped_at.isoformat() if row.mapped_at is not None else None
    return [row.outcome, row.category_id, row.method, row.version, row.confidence, at]


def _last_images(conn: Connection) -> dict[str, list[Any] | None]:
    """Nothing from before the last forgetting: a machine's decision that was forgotten comes back on no road (D-2246)."""
    ref = conn.execute(
        text(
            "SELECT ref FROM km.audit_log WHERE action = :a"
            " AND id > COALESCE((SELECT max(id) FROM km.audit_log WHERE action = :f), 0) ORDER BY id DESC LIMIT 1"
        ),
        {"a": ACTION, "f": wordmap.FORGET_ACTION},
    ).scalar()
    return dict((ref or {}).get("before") or {})


_PUT = text(
    "INSERT INTO km.property_map (language, norm_surface, value_type, outcome, category_id, method, version,"
    " confidence, mapped_at) VALUES (:l, :w, :v, :o, :c, :m, :ver, :conf, COALESCE(CAST(:at AS timestamptz), now()))"
    " ON CONFLICT (store_id, language, norm_surface, value_type) DO UPDATE SET outcome = EXCLUDED.outcome,"
    " category_id = EXCLUDED.category_id, method = EXCLUDED.method, version = EXCLUDED.version,"
    " confidence = EXCLUDED.confidence, mapped_at = EXCLUDED.mapped_at"
)


def _write(conn: Connection, key: WordingKey, image: list[Any]) -> None:
    outcome, category, method, version, confidence, at = image
    conn.execute(
        _PUT,
        {
            "l": key.language,
            "w": key.norm_surface,
            "v": key.value_type,
            "o": outcome,
            "c": category,
            "m": method,
            "ver": version,
            "conf": confidence,
            "at": at,
        },
    )


def put(conn: Connection, confirmed: ConfirmedList, *, actor: str, reason: str) -> dict[str, Any]:
    """Replace the named cells' lists. In the caller's transaction; the claims follow with a recompute, which the command
    runs next. Counts only."""
    from km.common.db import current_plane

    if current_plane() != "corpus":
        raise ContractViolation(
            "the check was read on the shared store: its lists stand there only"
        )
    if not actor.strip() or not reason.strip():
        raise ContractViolation("a list is put in place by somebody, for a reason")
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('km.graph.properties.labels'))"))
    now, images = standing(conn), _last_images(conn)
    replaced = {(Cell.of(n).language, Cell.of(n).category) for n in confirmed.cells}
    want: dict[WordingKey, str] = {}
    for name, keys in confirmed.cells.items():
        for k in keys:
            if k in want:
                raise ContractViolation(f"{name}: a wording is confirmed for two kinds")
            want[k] = Cell.of(name).category
    for k, r in now.items():
        if k in want and (k.language, str(r.category_id)) not in replaced:
            raise ContractViolation("a wording already stands confirmed for another kind")
    release = [
        k for k, r in now.items() if (k.language, str(r.category_id)) in replaced and k not in want
    ]
    unknown = 0
    for k in sorted(release):
        image = images.pop(key_sha(k), None)
        if image is None:
            conn.execute(
                text(
                    "DELETE FROM km.property_map"
                    " WHERE language = :l AND norm_surface = :w AND value_type = :v AND method = :m"
                ),
                {"l": k.language, "w": k.norm_surface, "v": k.value_type, "m": wordmap.LABEL},
            )
            unknown += 1
        else:
            _write(conn, k, image)
    machine = wordmap.read_rows(conn, [k for k in want if k not in now])
    added = 0
    for k, category in sorted(want.items()):
        old = now.get(k)
        if old is not None and old.category_id == category:
            continue
        if old is None:
            images[key_sha(k)] = _image(machine[k]) if k in machine else None
            added += 1
        _write(conn, k, ["category", category, wordmap.LABEL, LIST_VERSION, None, None])
    held = {key_sha(k) for k in standing(conn)}
    out = {
        "actor": actor,
        "reason": reason,
        "source_sha256": confirmed.source_sha256,
        "cells": {n: len(v) for n, v in sorted(confirmed.cells.items())},
        "added": added,
        "released": len(release),
        "released_without_an_earlier_row": unknown,
        "standing": len(held),
    }
    before = {s: image for s, image in images.items() if s in held}
    wordmap.audit(conn, actor=actor, action=ACTION, ref={**out, "before": before})
    return out
