"""Lighting and darkening a conflict gate (DESIGN-KG 1.8.4): the rows of km.adjudication_gates, through the one writer
(``km.review.qa_gate.write``), with the certificate's identity on the row. Lighting is an owner-side act behind its own
reading (REV.02); this module only refuses what can never be right:

* a certificate that names no engine root where a model decides;
* ':show' or ':supersede' beside a dark ':act';
* ':show' or ':supersede' where the supply is too small to have been read (R-147-89), unless an owner ruling is named.

A gate that goes dark hides at once what it had allowed (``acts.unshow_cell``), in the same transaction. LIGHTING ':act'
or ':show' takes down, in every cell, what was shown under a certificate its cell no longer has
(``acts.unshow_outlived``): the first gate lit after an edit of the plane must not bring the other cells' old rows back.
LIGHTING ANY GATE queues the cell's pairs already judged genuine: the next run acts on them with the verdict they have, or,
under a new certificate, judges them again (until then they are in no count of replacements: ``supply``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Connection

from km.graph.conflicts import acts, mask, plane, recheck, supply
from km.graph.contract.vocab import ADMIT_CELLS, CONFLICT_GATE_KINDS
from km.review import qa_gate

__all__ = ["SCOPES", "darken", "light", "normal_keys"]

#: Every scope of the plane (``qa_gate.KNOWN_SCOPES`` names them too: the writer refuses any other).
SCOPES: tuple[str, ...] = tuple(
    plane.gate_scope(c, k) for c in ADMIT_CELLS for k in CONFLICT_GATE_KINDS
)


def light(
    conn: Connection,
    cell: str,
    kind: str,
    *,
    actor: str,
    reason: str,
    engine_root: str,
    evidence: dict[str, Any] | None = None,
    property_links: bool = False,
    small_supply_ruling: str | None = None,
    mask_keys: Sequence[str] = (),
) -> int:
    """``mask_keys``: the kinds x languages the gate's reading covered (C-5, ``km.graph.conflicts.mask``); none = none
    read, so nothing is shown (':show') or set aside by the model (':act') under this gate."""
    scope = plane.gate_scope(cell, kind)
    if not engine_root.strip():
        raise ValueError(f"{scope}: a certificate names the engine root it was read on")
    if property_links and kind != "act":
        raise ValueError(f"{scope}: property links belong to the ':act' gate")
    acts.lock_gates(conn, exclusive=True)
    if kind != "act":
        if not plane.read_gates(conn).is_lit(cell, "act"):
            raise ValueError(f"{scope}: the cell's ':act' gate is dark")
        s = supply.count(conn)[cell]
        waits = s.too_small if kind == "show" else s.supersede_waits
        if waits and not small_supply_ruling:
            raise ValueError(
                f"{scope}: {s.raised} raised conflict(s) and {s.replacements} of them a machine replacement; showing needs"
                f" {supply.MIN_RAISED} raised (R-147-89), superseding also {supply.MIN_REPLACEMENTS} replacements"
                " (R-147-135). An owner ruling may be named"
            )
    keys = sorted({_normal_key(scope, k) for k in mask_keys})
    ev = {
        **(evidence or {}),
        mask.EVIDENCE_KEY: keys,
        "config_sha": plane.config_sha(conn),
        "engine_root": engine_root.strip(),
        "property_links": property_links,
    }
    if small_supply_ruling:
        ev["small_supply_ruling"] = small_supply_ruling
    gate = qa_gate.write(conn, scope, qa_gate.STATUS_LIT, reason=reason, actor=actor, evidence=ev)
    if kind != "supersede":
        acts.unshow_outlived(conn, plane.read_gates(conn), trigger=f"gate.{gate}")
    recheck.subjects(conn, recheck.shown_or_held(conn, cell), nonce=f"conflict-gate-{gate}")
    return gate


def _normal_key(scope: str, key: object) -> str:
    """L4 (P1a review): a mask key as the plane reads it, ``<kind>:<language>-<language>`` with the two languages
    sorted (``number:ru-en`` is ``number:en-ru``); anything else is refused rather than lit to match nothing."""
    if not isinstance(key, str) or key.count(":") != 1:
        raise ValueError(f"{scope}: a mask key is '<kind>:<language>-<language>', not {key!r}")
    kind, langs = key.split(":")
    two = langs.split("-")
    if not kind or len(two) != 2 or not all(two):
        raise ValueError(f"{scope}: a mask key is '<kind>:<language>-<language>', not {key!r}")
    a, b = sorted(x.strip().lower() for x in two)
    return f"{kind.strip()}:{a}-{b}"


def normal_keys(cell: str, kind: str, keys: Sequence[str]) -> list[str]:
    """What a gate lit with ``keys`` will read (L4: the command line prints it before anything is written)."""
    scope = plane.gate_scope(cell, kind)
    return sorted({_normal_key(scope, k) for k in keys})


def darken(conn: Connection, cell: str, kind: str, *, actor: str, reason: str) -> tuple[int, int]:
    """``(gate id, pairs un-shown)``. A pointer already set stays (undo it with a revert)."""
    acts.lock_gates(conn, exclusive=True)
    gate = qa_gate.write(
        conn, plane.gate_scope(cell, kind), qa_gate.STATUS_DARK, reason=reason, actor=actor
    )
    hidden = acts.unshow_cell(conn, cell, trigger=f"gate.{gate}") if kind != "supersede" else 0
    return gate, hidden
