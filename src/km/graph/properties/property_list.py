"""THE PROPERTY LIST (DESIGN-ATTRIBUTES r1.1 3.1, 3.5; R-147-288): the base list of standard properties beside which a
fact's own wording is placed. Product data in the package; nothing reads it yet and nothing is switched on.

data/property_list.jsonl, one property a line: id, category (one of :mod:`km.graph.properties.categories`), unit family,
one-sentence definition, a label in English and at most one in each of ru, zh, fa. A LABEL THE REVIEW WITHHELD IS ABSENT: that
language then has none for the property, never an empty string and never another language's in its place. THE GRAIN: the kind
of information, without a part, a condition or an extreme ("pressure", never "rated pressure"). Written from the category
definitions and general knowledge only: no store, corpus or question set was read (R-147-202), so nothing in it may be changed
for a frequency found in one.

AN ID NEVER CHANGES ITS MEANING. A label, a definition or a category may be corrected (LIST_VERSION rises); a property
that goes is listed in RETIRED_IDS and its id is never given again. The four there are the same information as an entry that
stays (decision_taken, obligation, period_covered, effectiveness); a special property beside its general one is no duplicate
(blood pressure and pressure).

data/property_alternates.jsonl holds other names in use for a listed property. THEY ARE THE AUTHOR'S AND NOT REVIEWED (the
list review reads labels only): no placement may match on them before somebody has read them. The file names no id that is
gone, and no name twice."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.claims.attribute_lint import lint_attribute_name, property_name
from km.common.jsonl import jsonl_lines
from km.graph.errors import ContractViolation
from km.graph.properties.categories import CATEGORY_IDS
from km.graph.properties.wording import normal_wording

__all__ = [
    "ALTERNATES_PATH",
    "LABEL_LANGUAGES",
    "LIST_PATH",
    "LIST_VERSION",
    "NO_ENTRY",
    "RETIRED_IDS",
    "UNIT_FAMILIES",
    "Property",
    "load_alternates",
    "load_property_list",
]

LIST_VERSION = 3
LIST_PATH = Path(__file__).resolve().parent / "data" / "property_list.jsonl"
ALTERNATES_PATH = LIST_PATH.with_name("property_alternates.jsonl")

LABEL_LANGUAGES: tuple[str, ...] = ("en", "ru", "zh", "fa")
#: "none" = the values are not quantities; "other" = a quantity of another kind than the ones named.
UNIT_FAMILIES: tuple[str, ...] = tuple(
    "none count ratio length area volume mass time temperature pressure energy power voltage current resistance"
    " frequency speed acceleration force torque density flow angle data data_rate money concentration other".split()
)
#: By their own definitions these two are no property at the grain.
NO_ENTRY: frozenset[str] = frozenset({"GENERIC_PLACEHOLDER", "VERBAL_PREDICATE"})
RETIRED_IDS: frozenset[str] = frozenset(
    {"court_ruling", "reporting_obligation", "reporting_period", "therapeutic_efficacy"}
)

_ID = re.compile(r"[a-z][a-z0-9_]{1,47}")
_FIELDS = {"id", "category", "unit_family", "definition", "labels"}


@dataclass(frozen=True)
class Property:
    property_id: str
    category: str
    unit_family: str
    definition: str
    #: in LABEL_LANGUAGES' order; "en" always, another language only where it has a label
    labels: dict[str, str]


def _lines(path: Path) -> Iterator[tuple[str, dict[str, Any]]]:
    for n, line in enumerate(jsonl_lines(path.read_text(encoding="utf-8")), 1):
        where = f"{path.name}:{n}"
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ContractViolation(f"{where}: not a JSON object") from exc
        if not isinstance(row, dict):
            raise ContractViolation(f"{where}: not a JSON object")
        yield where, row


class _Names:
    """Every name of a language belongs to one property, compared as the wording key compares (half-space ignored)."""

    def __init__(self) -> None:
        self._owner: dict[tuple[str, str], str] = {}

    def add(self, where: str, language: str, name: object, property_id: str) -> str:
        if not isinstance(name, str) or not lint_attribute_name(name, None).ok:
            raise ContractViolation(f"{where}: {language} name is not shaped like a name")
        if any(c.isdigit() for c in name):
            raise ContractViolation(f"{where}: {language} name holds a digit")
        key = (language, normal_wording(property_name(name)))
        if key in self._owner:
            raise ContractViolation(
                f"{where}: {language} name stands twice ({self._owner[key]}, {property_id})"
            )
        self._owner[key] = property_id
        return name


def _load(path: Path) -> tuple[dict[str, Property], _Names]:
    out: dict[str, Property] = {}
    names = _Names()
    for where, row in _lines(path):
        if set(row) != _FIELDS:
            raise ContractViolation(f"{where}: fields {sorted(row)}")
        pid, labels, definition = row["id"], row["labels"], row["definition"]
        if not isinstance(pid, str) or not _ID.fullmatch(pid) or pid in RETIRED_IDS or pid in out:
            raise ContractViolation(f"{where}: id malformed, retired or given twice")
        if row["category"] not in CATEGORY_IDS or row["category"] in NO_ENTRY:
            raise ContractViolation(f"{where}: unknown category")
        if row["unit_family"] not in UNIT_FAMILIES:
            raise ContractViolation(f"{where}: unknown unit family")
        if not isinstance(definition, str) or not 10 <= len(definition) <= 200:
            raise ContractViolation(f"{where}: definition missing or not 10 to 200 characters")
        if not isinstance(labels, dict) or not {"en"} <= set(labels) <= set(LABEL_LANGUAGES):
            raise ContractViolation(
                f"{where}: an English label, others only in {', '.join(LABEL_LANGUAGES)}"
            )
        named = {x: names.add(where, x, labels[x], pid) for x in LABEL_LANGUAGES if x in labels}
        out[pid] = Property(pid, row["category"], row["unit_family"], definition, named)
    if not out:
        raise ContractViolation(f"{path.name}: empty list")
    return out, names


def load_property_list(path: Path = LIST_PATH) -> dict[str, Property]:
    """The list by id, in file order. Any malformed line refuses the whole list (ContractViolation)."""
    return _load(path)[0]


def load_alternates(
    list_path: Path = LIST_PATH, path: Path = ALTERNATES_PATH
) -> dict[str, dict[str, tuple[str, ...]]]:
    """Other names in use, by property id and language. NOT REVIEWED: see the module's note before matching on one."""
    listed, names = _load(list_path)
    out: dict[str, dict[str, tuple[str, ...]]] = {}
    for where, row in _lines(path):
        pid, alternates = row.get("id"), row.get("alternates")
        if set(row) != {"id", "alternates"} or pid not in listed or pid in out:
            raise ContractViolation(
                f"{where}: other names of a property that is gone or not listed, or given twice"
            )
        if (
            not isinstance(alternates, dict)
            or not alternates
            or not set(alternates) <= set(LABEL_LANGUAGES)
            or not all(isinstance(xs, list) and xs for xs in alternates.values())
        ):
            raise ContractViolation(f"{where}: unknown language, or one with no list of names")
        out[pid] = {
            x: tuple(names.add(where, x, n, pid) for n in alternates[x]) for x in alternates
        }
    return out
