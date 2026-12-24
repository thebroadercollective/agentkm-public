"""Registered re-anchor AMENDMENT of a frozen surge pack (owner ruling R-132-3, session 132).

The pack is frozen (D-IMPL-278 ruling 4): ``items.jsonl`` is never edited and its ``content_hash``
never moves. After a re-ingest the canon under the pack moves, and PREREG-w8-surge §8 already
registers the re-anchoring LADDER (:mod:`surge.reanchor`). This module turns one re-anchor reading
into an AMENDMENT FILE the loader applies on top of the frozen bytes — keyed by item id + evidence
index, carrying the old and the new ``(doc_sha256, char_start, char_end)``, the ladder state that
justified it and the owner ruling that authorised it.

Policy ``strict-plan-4.4-unique`` (R-132-3, the only registered policy):

* ``exact``                     — unchanged, not listed;
* ``shifted`` with ONE occurrence (a unique exact match of the frozen quote, the document's own sha
  or the ``resha`` the reading recorded)            -> ``rekey``;
* ``shifted`` picked as the NEAREST of several     -> ``exclude`` (``nearest_pick``) — the ruling
  excludes the >= 200-char nearest rule's picks;
* ``ambiguous`` / ``normalized`` / ``unanchored`` / ``document_absent`` -> ``exclude``;
* a visual (``frame: "chunk"``) span is never re-keyed: it is KEPT only when its
  ``chunk_text_sha256`` is among the chunk text shas the caller read from the store (the driver's
  identity rule, ``surge.citecheck``), otherwise ``exclude`` (image retrieval read as absent).

The quote is never changed (no REQUOTE rung). An answerable item left with no span is EXCLUDED and
reported by the loader — never scored as a miss (PREREG §8).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from surge.models import SurgeItem
from surge.reanchor import ReanchorReport

__all__ = [
    "AMENDMENT_VERSION",
    "ChainPack",
    "ITEM_INVALID",
    "MULTI_DOC_INCOMPLETE",
    "POLICIES",
    "REGISTERED_RULINGS",
    "Amendment",
    "AmendmentError",
    "SpanAmendment",
    "SpanRef",
    "apply_amendment",
    "build_amendment",
    "dump_amendment",
    "load_chain_items",
    "read_amendment",
    "reanchor_view",
]

AMENDMENT_VERSION = 1
#: Code-closed: an amendment names an owner ruling that authorised it; any other id refuses.
#: R-132-3 (session 132): the strict re-anchor for STORE-D. R-134-2 (session 134): the same strict re-anchor
#: registered as a PER-RE-INGEST step - rebuilt after every re-ingest (first: STORE-W, session 136); same policy.
REGISTERED_RULINGS: frozenset[str] = frozenset({"R-132-3", "R-134-2"})
POLICIES: frozenset[str] = frozenset({"strict-plan-4.4-unique"})
MULTI_DOC_INCOMPLETE = (
    "multi_doc_incomplete: PREREG-w8-surge section 3 rule 3 (every span required)"
)
ITEM_INVALID = "item_invalid_after_amendment: surviving spans fail the SurgeItem contract"


class AmendmentError(ValueError):
    """An amendment that does not apply to this pack. Carries every violation."""

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__("; ".join(violations))


class SpanRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_sha256: str
    char_start: int
    char_end: int


class SpanAmendment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    evidence_index: int
    action: Literal["rekey", "exclude", "keep_visual"]
    reason: str
    frame: Literal["canonical", "chunk"]
    old: SpanRef
    new: SpanRef | None = None
    reanchor_state: str | None = None
    occurrences: int | None = None
    resha: dict[str, str] | None = None


class Amendment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amendment_version: Literal[1]
    ruling: str
    policy: str
    pack_content_hash: str
    reanchor_report_sha256: str
    derived_root: str
    note: str = ""
    spans: list[SpanAmendment]


def build_amendment(
    items: list[SurgeItem],
    report: ReanchorReport,
    *,
    ruling: str,
    pack_content_hash: str,
    reanchor_report_sha256: str,
    derived_root: str,
    present_chunk_shas: Iterable[str] = (),
    policy: str = "strict-plan-4.4-unique",
    note: str = "",
) -> Amendment:
    """One amendment row per non-``exact`` canonical span and per visual span."""
    if ruling not in REGISTERED_RULINGS:
        raise AmendmentError([f"ruling {ruling!r} is not registered"])
    if policy not in POLICIES:
        raise AmendmentError([f"policy {policy!r} is not registered"])
    present = set(present_chunk_shas)
    by_key = {(r.item_id, r.evidence_index): r for r in report.spans}
    rows: list[SpanAmendment] = []
    for item in items:
        for i, ev in enumerate(item.evidence):
            old = SpanRef(doc_sha256=ev.doc_sha256, char_start=ev.char_start, char_end=ev.char_end)
            if ev.frame == "chunk":
                keep = ev.chunk_text_sha256 is not None and ev.chunk_text_sha256 in present
                rows.append(
                    SpanAmendment(
                        item_id=item.id,
                        evidence_index=i,
                        action="keep_visual" if keep else "exclude",
                        reason=(
                            "chunk_text_sha256 present in the store"
                            if keep
                            else "visual: no current chunk carries the pack's chunk_text_sha256 "
                            "(read as absent)"
                        ),
                        frame="chunk",
                        old=old,
                    )
                )
                continue
            r = by_key.get((item.id, i))
            if r is None:
                raise AmendmentError([f"{item.id}: evidence[{i}] has no re-anchor reading"])
            if r.state == "exact" and r.resha is None:
                continue
            action: Literal["rekey", "exclude"]
            new: SpanRef | None = None
            if r.state == "exact" or (r.state == "shifted" and r.occurrences == 1):
                assert r.char_start is not None and r.char_end is not None
                action = "rekey"
                reason = f"{r.state}: unique exact match of the frozen quote"
                new = SpanRef(doc_sha256=r.doc_sha256, char_start=r.char_start, char_end=r.char_end)
            elif r.state == "shifted":
                action = "exclude"
                reason = f"nearest_pick: {r.occurrences} occurrences (excluded by {ruling})"
            else:
                action = "exclude"
                reason = f"reanchor state {r.state}"
            rows.append(
                SpanAmendment(
                    item_id=item.id,
                    evidence_index=i,
                    action=action,
                    reason=reason,
                    frame="canonical",
                    old=old,
                    new=new,
                    reanchor_state=r.state,
                    occurrences=r.occurrences,
                    resha=r.resha,
                )
            )
    rows = _whole_item_rules(items, rows)
    return Amendment(
        amendment_version=AMENDMENT_VERSION,
        ruling=ruling,
        policy=policy,
        pack_content_hash=pack_content_hash,
        reanchor_report_sha256=reanchor_report_sha256,
        derived_root=derived_root,
        note=note,
        spans=rows,
    )


def _whole_item_rules(items: list[SurgeItem], rows: list[SpanAmendment]) -> list[SpanAmendment]:
    """Exclude a WHOLE item when its surviving spans would break the pack's own item contract.

    * ``multi_doc`` and ANY span excluded -> every span excluded (PREREG-w8-surge section 3 rule 3:
      every span of a multi-doc item is required for completeness; ``SurgeItem`` refuses a multi-doc
      item with < 2 distinct documents) - reason ``MULTI_DOC_INCOMPLETE``;
    * otherwise, a partially kept item that no longer validates as a :class:`SurgeItem` -> every span
      excluded - reason ``ITEM_INVALID``.
    """
    by_item: dict[str, dict[int, SpanAmendment]] = {}
    for r in rows:
        by_item.setdefault(r.item_id, {})[r.evidence_index] = r
    out: list[SpanAmendment] = []
    for item in items:
        mine = by_item.get(item.id, {})
        if not mine:
            continue
        excluded = [i for i, r in mine.items() if r.action == "exclude"]
        whole: str | None = None
        if excluded and len(excluded) < len(item.evidence):
            if item.multi_doc:
                whole = MULTI_DOC_INCOMPLETE
            else:
                kept = [ev for i, ev in enumerate(item.evidence) if i not in excluded]
                try:
                    SurgeItem.model_validate(
                        {**item.model_dump(), "evidence": [e.model_dump() for e in kept]}
                    )
                except ValueError:
                    whole = ITEM_INVALID
        for i, ev in enumerate(item.evidence):
            r = mine.get(i)
            if whole is None or (r is not None and r.action == "exclude"):
                if r is not None:
                    out.append(r)
                continue
            out.append(
                SpanAmendment(
                    item_id=item.id,
                    evidence_index=i,
                    action="exclude",
                    reason=whole,
                    frame=ev.frame,
                    old=SpanRef(
                        doc_sha256=ev.doc_sha256, char_start=ev.char_start, char_end=ev.char_end
                    ),
                    reanchor_state=r.reanchor_state if r is not None else "exact",
                    occurrences=r.occurrences if r is not None else None,
                    resha=r.resha if r is not None else None,
                )
            )
    return out


def read_amendment(path: str | Path) -> tuple[Amendment, str]:
    """Parse an amendment file; returns it with the sha256 of its bytes."""
    raw = Path(path).read_bytes()
    return Amendment.model_validate_json(raw), hashlib.sha256(raw).hexdigest()


def apply_amendment(
    items: list[SurgeItem], amendment: Amendment, *, content_hash: str
) -> tuple[list[SurgeItem], list[str], list[tuple[str, int]]]:
    """Apply ``amendment`` to the FROZEN items. Returns ``(items, excluded_items, excluded_spans)``.

    Refusals (all collected): an unregistered ruling or policy, a pack hash that is not this pack's,
    an amendment row naming an item / span the pack lacks, an ``old`` that is not the frozen span,
    a duplicate row, a ``rekey`` without ``new`` (or another action with one), a ``keep_visual`` /
    ``exclude`` on the wrong frame, a ``multi_doc`` item left with some but not all of its spans, and
    any amended item that does not RE-VALIDATE as a :class:`SurgeItem`. The returned items are new
    validated objects; the frozen ones are untouched.
    """
    v: list[str] = []
    if amendment.ruling not in REGISTERED_RULINGS:
        v.append(f"amendment: ruling {amendment.ruling!r} is not registered")
    if amendment.policy not in POLICIES:
        v.append(f"amendment: policy {amendment.policy!r} is not registered")
    if amendment.pack_content_hash != content_hash:
        v.append(
            f"amendment: written for pack {amendment.pack_content_hash!r}, this pack is "
            f"{content_hash!r}"
        )
    by_id = {it.id: it for it in items}
    rows: dict[tuple[str, int], SpanAmendment] = {}
    for row in amendment.spans:
        key = (row.item_id, row.evidence_index)
        if key in rows:
            v.append(f"amendment: duplicate row {row.item_id} evidence[{row.evidence_index}]")
            continue
        rows[key] = row
        item = by_id.get(row.item_id)
        if item is None or not 0 <= row.evidence_index < len(item.evidence):
            v.append(f"amendment: {row.item_id} evidence[{row.evidence_index}] is not in the pack")
            continue
        ev = item.evidence[row.evidence_index]
        frozen = SpanRef(doc_sha256=ev.doc_sha256, char_start=ev.char_start, char_end=ev.char_end)
        if row.old != frozen:
            v.append(
                f"amendment: {row.item_id} evidence[{row.evidence_index}] old span is not the frozen span"
            )
        if row.frame != ev.frame:
            v.append(f"amendment: {row.item_id} evidence[{row.evidence_index}] frame mismatch")
        if (row.action == "rekey") != (row.new is not None):
            v.append(
                f"amendment: {row.item_id} evidence[{row.evidence_index}] rekey needs new (only)"
            )
        if row.action == "rekey" and row.frame != "canonical":
            v.append(
                f"amendment: {row.item_id} evidence[{row.evidence_index}] a visual span is never re-keyed"
            )
        if row.action == "keep_visual" and row.frame != "chunk":
            v.append(
                f"amendment: {row.item_id} evidence[{row.evidence_index}] keep_visual on a canonical span"
            )
    if v:
        raise AmendmentError(v)

    out: list[SurgeItem] = []
    excluded_items: list[str] = []
    excluded_spans: list[tuple[str, int]] = []
    for item in items:
        new_ev = []
        for i, ev in enumerate(item.evidence):
            row = rows.get((item.id, i))
            if row is None or row.action == "keep_visual":
                new_ev.append(ev)
            elif row.action == "rekey":
                assert row.new is not None
                new_ev.append(
                    ev.model_copy(
                        update={
                            "doc_sha256": row.new.doc_sha256,
                            "char_start": row.new.char_start,
                            "char_end": row.new.char_end,
                            # the new sha may have been a listed twin; never carry itself
                            "alternate_doc_sha256": [
                                s for s in ev.alternate_doc_sha256 if s != row.new.doc_sha256
                            ],
                        }
                    )
                )
            else:
                excluded_spans.append((item.id, i))
        if item.evidence and not new_ev:
            excluded_items.append(item.id)
            continue
        if not item.evidence:
            out.append(item)
            continue
        if item.multi_doc and len(new_ev) < len(item.evidence):
            v.append(
                f"amendment: {item.id} is multi_doc and loses {len(item.evidence) - len(new_ev)} "
                "span(s) but not all (PREREG section 3 rule 3: every span is required)"
            )
            continue
        try:
            # re-VALIDATE (never model_copy alone): an amended item must still be a SurgeItem
            out.append(
                SurgeItem.model_validate(
                    {**item.model_dump(), "evidence": [e.model_dump() for e in new_ev]}
                )
            )
        except ValueError as exc:
            v.append(f"amendment: {item.id} is not a valid SurgeItem after amendment: {exc}")
    if v:
        raise AmendmentError(v)
    return out, excluded_items, excluded_spans


def dump_amendment(amendment: Amendment) -> str:
    """Deterministic serialisation (sorted keys, one trailing newline)."""
    return json.dumps(amendment.model_dump(mode="json"), indent=1, sort_keys=True) + "\n"


def reanchor_view(
    items: list[SurgeItem], amendment: Amendment, *, content_hash: str, amendment_sha256: str
) -> dict[str, object]:
    """The scorer's ``--reanchor`` input DERIVED FROM the amendment (never the raw ladder reading).

    ``score.py`` restricts a paired reading to ``items_anchored``; deriving that set from the
    amendment makes the restriction equal the loader's kept set: an item is anchored iff it has
    evidence and survives the amendment, unanchored iff the amendment excluded it, and partial is
    empty by construction (a partially kept item is refused by :func:`apply_amendment`).
    """
    kept, excluded, excluded_spans = apply_amendment(items, amendment, content_hash=content_hash)
    actions: dict[str, int] = {"exact_unlisted": 0, "rekey": 0, "keep_visual": 0, "exclude": 0}
    listed = {(r.item_id, r.evidence_index): r.action for r in amendment.spans}
    n_spans = 0
    for item in items:
        for i in range(len(item.evidence)):
            n_spans += 1
            actions[listed.get((item.id, i), "exact_unlisted")] += 1
    return {
        "derived_from_amendment_sha256": amendment_sha256,
        "ruling": amendment.ruling,
        "pack_content_hash": content_hash,
        "n_items": len(items),
        "n_spans": n_spans,
        "states": actions,
        "items_anchored": [i.id for i in kept if i.evidence],
        "items_partial": [],
        "items_unanchored": list(excluded),
        "items_visual_unlooked": [],
        "excluded_spans": [list(k) for k in excluded_spans],
    }


@dataclass(frozen=True)
class ChainPack:
    """The items one G.10 chain step reads (driver / citecheck / grade_prep / score), with the pack identity it stamps.

    ``frozen_sha256`` is the sha256 of the FROZEN ``items.jsonl`` bytes - the pack's ``content_hash`` - and is what every
    ``pack_sha256`` stamp keeps (LSV REPORT section 8 WIRING rule (a)): an amended items file is never written and
    re-hashed. ``amendment`` is ``None`` for the frozen pack as-is, else the stamp recorded BESIDE ``pack_sha256``.
    """

    items: list[SurgeItem]
    frozen_sha256: str
    amendment: dict[str, object] | None = None
    excluded_items: tuple[str, ...] = ()


def load_chain_items(items_path: str | Path, amendment_path: str | Path | None = None) -> ChainPack:
    """Read a pack's FROZEN ``items.jsonl`` and, with ``amendment_path``, apply the registered amendment.

    Refuses (:class:`AmendmentError`, every violation) an amendment written for another pack - its
    ``pack_content_hash`` must equal the sha256 of these frozen bytes - and every other :func:`apply_amendment`
    refusal. The canonical-offset re-check of re-keyed spans is :func:`surge.loader.load_surge_pack`'s, run once
    before the chain (it needs the derived root); this helper never edits or re-hashes the frozen file.
    """
    raw = Path(items_path).read_bytes()
    frozen_sha = hashlib.sha256(raw).hexdigest()
    items = [
        SurgeItem.model_validate_json(line)
        for line in raw.decode("utf-8").splitlines()
        if line.strip()
    ]
    if amendment_path is None:
        return ChainPack(items=items, frozen_sha256=frozen_sha)
    amendment, amendment_sha = read_amendment(amendment_path)
    kept, excluded_items, excluded_spans = apply_amendment(
        items, amendment, content_hash=frozen_sha
    )
    stamp: dict[str, object] = {
        "path": str(amendment_path),
        "sha256": amendment_sha,
        "ruling": amendment.ruling,
        "policy": amendment.policy,
        "pack_content_hash": amendment.pack_content_hash,
        "rows": len(amendment.spans),
        "n_items_frozen": len(items),
        "n_items_kept": len(kept),
        "n_excluded_items": len(excluded_items),
        "n_excluded_spans": len(excluded_spans),
    }
    return ChainPack(
        items=kept, frozen_sha256=frozen_sha, amendment=stamp, excluded_items=tuple(excluded_items)
    )
