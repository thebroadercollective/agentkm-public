"""Synthesized arms on REAL outputs (owner ruling R-139-13: a known-worse is synthesized from real outputs with
realistic, graded changes — never made by manipulating the model's input).

Every function takes a text-free unit capture and returns a changed COPY, tagged ``arm``. None touches a model.

* ``drop_class``        every claim of the chunks of one class removed — what an extraction that stops reading that
                        kind of text would deliver;
* ``truncate_to_pass``  the capture as it stood after a given valid pass — what a lower pass cap would have stored;
* ``recover_missed``    a graded share of the facts the capture MISSED (by either leg of the rule), each covered by
                        one planted claim first sighted at a given pass — what later passes would add if they
                        recovered that share of the misses. Which missed facts are recovered is a seeded hash of
                        the fact id (order-free, repeatable).
* ``recarve_wide``      every claim whose span covers two or more gold anchors duplicated under a NEW key in each of
                        a range of later passes — what later passes add when they only re-carve already-claimed
                        text into new tuples (review r1, finding M1). A known-WORSE: no new text is claimed, so the
                        whole rule must not read it better than its source.
"""

from __future__ import annotations

import copy
import hashlib
from collections.abc import Mapping
from typing import Any

from passrecall import match
from passrecall.pack import CHUNK_CLASSES, PackItem, chunk_class, facts_by_chunk

__all__ = ["drop_class", "every_fact", "recarve_wide", "recover_missed", "truncate_to_pass"]


def every_fact(item: PackItem) -> dict[str, Any]:
    """A capture built from the PACK alone: each gold fact quoted by its own claim, exactly at its anchor, in pass 1.
    What each leg of the rule reads on it is that leg's CEILING on this pack."""
    by_chunk = facts_by_chunk(item)
    chunks = {
        c.chunk_id: {
            "valid": True,
            "claims": [
                {"key": f"gold-{f.fact_id}", "s": f.anchor_start, "e": f.anchor_end, "passes": [1]}
                for f in by_chunk.get(c.chunk_id, [])
            ],
        }
        for c in item.chunks
    }
    return {
        "item_id": item.item_id,
        "replicate": 1,
        "n_passes": 1,
        "chunks": chunks,
        "error_class": None,
        "arm": "every-fact",
    }


def drop_class(unit: Mapping[str, Any], item: PackItem, cls: str) -> dict[str, Any]:
    """A copy of ``unit`` with the claims of every chunk of class ``cls`` removed; tagged ``arm``."""
    if cls not in CHUNK_CLASSES or cls == "empty":
        raise ValueError(f"unknown or empty chunk class {cls!r} (choose from {CHUNK_CLASSES[:-1]})")
    by_chunk = facts_by_chunk(item)
    out = copy.deepcopy(dict(unit))
    dropped = 0
    for c in item.chunks:
        got = out.get("chunks", {}).get(c.chunk_id)
        if got is None or chunk_class(c, by_chunk.get(c.chunk_id, [])) != cls:
            continue
        dropped += len(got.get("claims") or [])
        got["claims"] = []
    out["arm"] = f"drop-class:{cls}"
    out["arm_dropped_claims"] = dropped
    return out


def truncate_to_pass(unit: Mapping[str, Any], pass_no: int) -> dict[str, Any]:
    """A copy of ``unit`` holding only what was sighted in a valid pass ``<= pass_no``."""
    if pass_no < 1:
        raise ValueError(f"pass_no must be at least 1, got {pass_no}")
    out = copy.deepcopy(dict(unit))
    for got in out.get("chunks", {}).values():
        kept = []
        for claim in got.get("claims") or []:
            passes = [int(p) for p in (claim.get("passes") or [1]) if int(p) <= pass_no]
            if passes:
                kept.append(dict(claim, passes=passes))
        got["claims"] = kept
    if isinstance(out.get("n_passes"), int):
        out["n_passes"] = min(int(out["n_passes"]), pass_no)
    out["arm"] = f"truncated-to-pass:{pass_no}"
    return out


def _chosen(seed: int, fact_id: str, share: float) -> bool:
    digest = hashlib.sha256(f"{seed}|{fact_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64 < share


def recover_missed(
    unit: Mapping[str, Any],
    item: PackItem,
    *,
    share: float,
    at_pass: int,
    seed: int,
    theta: float = match.DEFAULT_THETA,
) -> dict[str, Any]:
    """A copy of ``unit`` in which a seeded ``share`` of the facts it missed are each covered by one planted claim
    (quoting exactly the fact's anchor) first sighted at ``at_pass``. A fact is MISSED when one maximum matching of
    either leg (assertions, span islands) leaves it uncovered, so the arm is a better extraction by both."""
    if not (0.0 <= share <= 1.0):
        raise ValueError(f"share must be in [0, 1], got {share}")
    by_chunk = facts_by_chunk(item)
    out = copy.deepcopy(dict(unit))
    planted = missed = 0
    for c in item.chunks:
        facts = by_chunk.get(c.chunk_id, [])
        got = out.setdefault("chunks", {}).setdefault(c.chunk_id, {"valid": True, "claims": []})
        records = got.get("claims") or []
        anchors = [(f.anchor_start, f.anchor_end) for f in facts]
        by_assertion = match.assignment_wide_by_island(anchors, records, None, theta)
        by_island = match.assignment_islands(anchors, records, None, theta)
        for f, hit_a, hit_i in zip(facts, by_assertion, by_island, strict=True):
            if hit_a and hit_i:
                continue
            missed += 1
            if _chosen(seed, f.fact_id, share):
                planted += 1
                got["claims"] = [
                    *(got.get("claims") or []),
                    {
                        "key": f"planted-{f.fact_id}",
                        "s": f.anchor_start,
                        "e": f.anchor_end,
                        "passes": [at_pass],
                    },
                ]
    if isinstance(out.get("n_passes"), int):
        out["n_passes"] = max(int(out["n_passes"]), at_pass)
    out["arm"] = f"recover-missed:{share}"
    out["arm_missed_facts"] = missed
    out["arm_planted_claims"] = planted
    return out


def recarve_wide(
    unit: Mapping[str, Any],
    item: PackItem,
    *,
    from_pass: int,
    to_pass: int,
    theta: float = match.DEFAULT_THETA,
) -> dict[str, Any]:
    """A copy of ``unit`` in which every claim whose span covers two or more gold anchors of its chunk is duplicated
    under a new key in each pass ``from_pass`` … ``to_pass`` (same span, first sighted in that pass); tagged ``arm``."""
    if not (1 <= from_pass <= to_pass):
        raise ValueError(f"need 1 <= from_pass <= to_pass, got {from_pass} and {to_pass}")
    by_chunk = facts_by_chunk(item)
    out = copy.deepcopy(dict(unit))
    wide = added = 0
    for c in item.chunks:
        got = out.get("chunks", {}).get(c.chunk_id)
        if got is None:
            continue
        anchors = [(f.anchor_start, f.anchor_end) for f in by_chunk.get(c.chunk_id, [])]
        copies: list[dict[str, Any]] = []
        for claim in got.get("claims") or []:
            span = (int(claim["s"]), int(claim["e"]))
            if match.anchors_covered(span, anchors, theta) < match.WIDE_MIN_ANCHORS:
                continue
            wide += 1
            for p in range(from_pass, to_pass + 1):
                copies.append(
                    {
                        "key": f"recarve-{p}-{claim['key']}",
                        "s": span[0],
                        "e": span[1],
                        "passes": [p],
                    }
                )
        added += len(copies)
        if copies:
            got["claims"] = [*(got.get("claims") or []), *copies]
    if isinstance(out.get("n_passes"), int) and added:
        out["n_passes"] = max(int(out["n_passes"]), to_pass)
    out["arm"] = f"recarve-wide:{from_pass}-{to_pass}"
    out["arm_wide_claims"] = wide
    out["arm_recarved_claims"] = added
    return out
