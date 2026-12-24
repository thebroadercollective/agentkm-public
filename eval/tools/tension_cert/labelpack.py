"""Blinded LABELLER packets (PLAN rev 1.1 row 2b).

A labeller item carries, per pole: entity, attribute, raw + normalised value, modality, polarity, scope,
language, the VERBATIM quote and a CANON WINDOW around it (a stronger instrument than the machine's
quote-only pack). It carries NO machine verdict, NO ttype (a producer hint that would anchor "conflict"),
NO engine_rationale, document title, source_type or same-document flag, and an ``item_id`` that is a salted
hash — it reveals nothing. Real canaries are indistinguishable from items by form; gold-floor canaries
have no canon, so their ``context`` is their quote (recorded as weak evidence, fold MAJOR-1).

Everything text-bearing goes under ``<run-root>/local-only/``; the committed manifest is counts + shas.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

POLE_FIELDS = (
    "entity_name",
    "attribute",
    "value_raw",
    "value_norm",
    "modality",
    "polarity",
    "scope",
    "language",
    "quote",
)
FORBIDDEN_KEYS = (
    "ttype",
    "tension_type",
    "action",
    "verdict",
    "engine_rationale",
    "same_document",
    "source_type",
    "doc_id",
    "title",
    "tension_id",
)


def item_id(salt: str, tension_id: str) -> str:
    return "x" + hashlib.sha256(f"{salt}|{tension_id}".encode()).hexdigest()[:12]


def labeller_item(snap: Mapping[str, Any], windows: Mapping[str, str], salt: str) -> dict[str, Any]:
    def pole(p: Mapping[str, Any]) -> dict[str, Any]:
        d = {k: p.get(k) for k in POLE_FIELDS}
        d["context"] = windows.get(p["claim_id"]) or p.get("quote") or ""
        return d

    return {
        "item_id": item_id(salt, snap["tension_id"]),
        "claim_a": pole(snap["poles"][0]),
        "claim_b": pole(snap["poles"][1]),
    }


def build_batches(  # noqa: PLR0913
    items: Sequence[Mapping[str, Any]],
    canaries: Sequence[Mapping[str, Any]],
    windows: Mapping[str, str],
    *,
    salt: str,
    seed: int,
    batch_size: int = 25,
) -> tuple[list[tuple[str, list[dict[str, Any]]]], dict[str, dict[str, str]]]:
    """``(batches, keymap)``. ``canaries`` carry ``kind`` (``canary_genuine``/``canary_spurious``/
    ``floor_genuine``/``floor_spurious``); they are spread round-robin over the batches and every batch
    is shuffled by the seed. ``keymap`` = ``{item_id: {tension_id, kind}}`` (LOCAL-ONLY)."""
    rng = random.Random(f"{seed}|labelpack")
    its = sorted(items, key=lambda s: s["tension_id"])
    rng.shuffle(its)
    n_b = max(1, -(-len(its) // batch_size))
    groups: list[list[Mapping[str, Any]]] = [its[i::n_b] for i in range(n_b)]
    cans = sorted(canaries, key=lambda s: s["tension_id"])
    rng.shuffle(cans)
    for j, c in enumerate(cans):
        groups[j % n_b].append(c)
    keymap: dict[str, dict[str, str]] = {}
    batches = []
    for b, g in enumerate(groups):
        payload = []
        for s in g:
            it = labeller_item(s, windows, salt)
            if it["item_id"] in keymap:
                raise ValueError("item id collision — the same tension twice in one pass")
            keymap[it["item_id"]] = {"tension_id": s["tension_id"], "kind": s.get("kind", "item")}
            payload.append(it)
        rng.shuffle(payload)
        batches.append((f"b{b:03d}", payload))
    return batches, keymap


def assert_blind(batches: Sequence[tuple[str, Sequence[Mapping[str, Any]]]]) -> None:
    """Refuse a packet carrying any forbidden key at any depth (the blindness pin)."""

    def walk(x: Any) -> None:
        if isinstance(x, Mapping):
            bad = set(x) & set(FORBIDDEN_KEYS)
            if bad:
                raise ValueError(f"labeller packet is not blind: carries {sorted(bad)}")
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    for _, items in batches:
        walk(list(items))


def write_pass(out: Path, pass_no: int, batches, keymap) -> dict[str, Any]:
    """Write a pass under ``out/local-only/pass-<n>/``; return the COUNTS-ONLY manifest (+ shas)."""
    assert_blind(batches)
    d = out / "local-only" / f"pass-{pass_no}"
    d.mkdir(parents=True, exist_ok=True)
    shas = {}
    for bid, items in batches:
        p = d / f"{bid}.json"
        p.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        shas[bid] = hashlib.sha256(p.read_bytes()).hexdigest()
    kp = d / "keymap.json"
    kp.write_text(json.dumps(keymap, sort_keys=True), encoding="utf-8")
    kinds: dict[str, int] = {}
    for v in keymap.values():
        kinds[v["kind"]] = kinds.get(v["kind"], 0) + 1
    return {
        "pass": pass_no,
        "batches": len(batches),
        "per_kind": dict(sorted(kinds.items())),
        "batch_sha256": shas,
        "keymap_sha256": hashlib.sha256(kp.read_bytes()).hexdigest(),
    }
