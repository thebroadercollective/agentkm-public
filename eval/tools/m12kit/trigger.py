"""M12 KIT: THE THIRD-READ TRIGGER (B2; CONTRACT-S3A section 4.5; CARD-XPROMPT 7.1 MAP; controller D-1389).

A third read of a surface is spent ONLY when reads 1 and 2 split on what the concept clause reads: the strict collapse
(the pinned ``m12.strict``), the N-or-G letter group (the pinned ``m12.LETTER_GROUP`` / ``m12.CONCEPT_GROUP``), or
concept against non-concept type (``m12.CONCEPT``). Any other split (two non-concept types; H against V; ...) spends
nothing and is COUNTED as a disagreement (that surface's type is then unresolved for the type-agreement figure: the
pinned ``m12.final_label`` consolidates it to UNRESOLVED). The kit uses this trigger and no other; the rules data's
prose of it is pinned verbatim in IMPLEMENTED_PROSE (a reworded rule refuses: the pattern of m12.IMPLEMENTED_PROSE).

  needs_third(rules, read1, read2) -> bool
  split_class(rules, read1, read2) -> "agree" | "third" | "disagreement"

A read is {"kind": one of m12.label.kind, "type": one of m12.label.type} (collect.parse_line's output form). No model,
no I/O beyond the pinned modules' sha check.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping
from types import ModuleType
from typing import Any

from m12kit import pins
from m12kit.common import Refused

#: the prose of the rules data this module implements, verbatim (path -> text)
IMPLEMENTED_PROSE: dict[tuple[str, ...], str] = {
    ("m12", "third_read_trigger"): (
        "a third read is spent only when the two reads would give DIFFERENT outputs of the concept clause: they "
        "split on the strict collapse, on the N-or-G letter group, or on concept against non-concept type, as the "
        "clause reads them (controller D-1389); a split between two non-concept types, or any split the clause's "
        "output does not see, spends nothing and is printed as a disagreement count; S3A's kit uses this trigger "
        "and no other"
    ),
}
AGREE, THIRD, DISAGREEMENT = "agree", "third", "disagreement"


@functools.cache
def m12() -> ModuleType:
    """The pinned xprompt.m12 (sha checked once a process)."""
    return pins.module("m12")


@functools.cache
def margins() -> ModuleType:
    """The pinned xprompt.margins (sha checked once a process)."""
    return pins.module("margins")


def pinned_rules() -> dict[str, Any]:
    """The lane's rules data, read through its pin (a moved byte refuses)."""
    return json.loads(pins.text("rules"))


def check(rules: Mapping[str, Any]) -> None:
    """Refuses when the rules data's trigger prose is not the rule this module implements."""
    probs = margins().prose_problems(rules, IMPLEMENTED_PROSE)
    if probs:
        raise Refused("rules data: " + "; ".join(probs))


def _types(rules: Mapping[str, Any]) -> list[str]:
    try:
        return [str(t) for t in margins().get(rules, "m12", "label", "type")]
    except margins().Refused as exc:
        raise Refused(str(exc)) from exc


def _parts(
    rules: Mapping[str, Any], read: Mapping[str, Any], types: list[str]
) -> tuple[str, bool, bool]:
    """(strict collapse, letter in the N-or-G group, type is concept) of one read, as the concept clause reads it."""
    M = m12()
    kind, typ = read.get("kind"), read.get("type")
    if typ not in types:
        raise Refused(f"trigger: a read's type {typ!r} is not one of m12.label.type")
    if kind not in M.LETTER_GROUP:
        raise Refused(f"trigger: a read's kind {kind!r} is not one of the ROWS letters")
    try:
        strict = str(M.strict(rules, kind))
    except margins().Refused as exc:
        raise Refused(str(exc)) from exc
    return strict, M.LETTER_GROUP[str(kind)] == M.CONCEPT_GROUP, typ == M.CONCEPT


def needs_third(
    rules: Mapping[str, Any], read1: Mapping[str, Any], read2: Mapping[str, Any]
) -> bool:
    """D-1389 exactly: a split on the strict collapse, on the N-or-G letter group, or on concept against non-concept
    type. Nothing else."""
    check(rules)
    types = _types(rules)
    return _parts(rules, read1, types) != _parts(rules, read2, types)


def split_class(
    rules: Mapping[str, Any], read1: Mapping[str, Any], read2: Mapping[str, Any]
) -> str:
    """agree (same letter and type) | third (needs_third) | disagreement (any other split: counted, spends nothing)."""
    if needs_third(rules, read1, read2):
        return THIRD
    if (read1.get("kind"), read1.get("type")) == (read2.get("kind"), read2.get("type")):
        return AGREE
    return DISAGREEMENT
