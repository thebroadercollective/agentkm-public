"""Load a frozen pack, or refuse it.

A pack is a committed manifest (GOLD-SPECS.md section 0 rule 1: "The split, the counts and the sha256 of every
file go into a pack manifest that is committed; text-bearing files stay under a local-only directory") and one
JSONL items file it pins by sha256::

    {"pack": "CITE-CAL-v1", "trial": "T1", "store": "corpus",
     "items": {"path": "local-only/items.jsonl", "sha256": "<64 hex>"},
     "splits": {"dev": 239, "heldout": 450}, "reader_agreement": 0.94}

A pack is refused (:class:`PackRefused`) when: no pin is given for the manifest, or the manifest's sha256 is not
the pin; its name or trial is not the card's; its items file is outside the pack root or its bytes are not the
pinned ones; it is not a corpus pack or an item carries another store (each card, section 7: the Wave 9 reading
uses a frozen CORPUS pack only); an item lacks a field, repeats an id, sits in a split the trial does not have, or
carries labels the card does not know; the split counts are not the manifest's; a cluster (an answer for T1, a
question for T2) sits in more than one split (card T1 section 3, "The two share no answer"; GOLD-SPECS.md rule 1
splits by cluster id).

WHAT A READING IS BOUND TO. The manifest pin is required at every load, but the manifest changes between the
stages of a staged trial: T1's held-out split is built only after the stage-A fit, and T2's held-out pairs are
graded only after the DEV fit (each card, section 5). So the DEV fit, the plan of a run root and every call id are
bound to what must not change, never to the whole-manifest hash: the pack's name, :meth:`Pack.split_sha256` of the
DEV split (the digest of its items, each in canonical JSON, by id) and, per call, :func:`item_sha256` of its item. A
stage-A manifest holds the DEV split only; the stage-B manifest adds the held-out split and leaves every DEV item
byte-identical in content, or the frozen fit is refused.

``reader_agreement`` (the held-out gold's two readers, share agreeing on the items both read) is carried into the
reading context; a manifest without it leaves it missing, and the card's guard then trips.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from d3trials.spec import Item, TrialSpec
from km.common.jsonl import read_jsonl

_HEX64 = re.compile(r"[0-9a-f]{64}")


class PackRefused(ValueError):
    """The pack is not the card's pack, or not frozen as its manifest says."""


def item_sha256(item: Item) -> str:
    """The digest of one item: sha256 of its canonical JSON (sorted keys, compact, non-ASCII as written)."""
    blob = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Pack:
    name: str
    trial: str
    manifest_sha256: str
    items_sha256: str
    reader_agreement: float | None
    items: tuple[Item, ...]

    def split(self, name: str) -> list[Item]:
        return [it for it in self.items if it["split"] == name]

    def split_sha256(self, name: str) -> str:
        """The digest of one split: sha256 over its items' digests, one per line, in id order (an empty split has
        the digest of no line). What a DEV fit is bound to."""
        lines = "".join(
            item_sha256(it) + "\n" for it in sorted(self.split(name), key=lambda it: it["id"])
        )
        return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_pack(spec: TrialSpec, manifest_path: Path, pack_root: Path, manifest_sha256: Any) -> Pack:
    if not isinstance(manifest_sha256, str) or not _HEX64.fullmatch(manifest_sha256):
        raise PackRefused(
            f"{spec.trial}: no manifest pin (64 lower-case hex) was given: a reading reads a FROZEN pack only"
        )
    mbytes = Path(manifest_path).read_bytes()
    got = hashlib.sha256(mbytes).hexdigest()
    if got != manifest_sha256:
        raise PackRefused(
            f"{spec.trial}: manifest sha256 {got} is not the pinned {manifest_sha256}"
        )
    man = json.loads(mbytes.decode("utf-8"))
    if man.get("pack") != spec.pack_name:
        raise PackRefused(
            f"{spec.trial}: pack name {man.get('pack')!r} is not the card's {spec.pack_name!r}"
        )
    if man.get("trial") != spec.trial:
        raise PackRefused(f"{spec.trial}: the manifest is for trial {man.get('trial')!r}")
    if man.get("store") != "corpus":
        raise PackRefused(
            f"{spec.trial}: store {man.get('store')!r}: the Wave 9 reading uses a frozen corpus pack only"
        )
    root = Path(pack_root).resolve()
    ent = man.get("items") or {}
    ipath = (root / str(ent.get("path", ""))).resolve()
    if root not in ipath.parents:
        raise PackRefused(
            f"{spec.trial}: the items path {ent.get('path')!r} is outside the pack root"
        )
    isha = sha256_file(ipath)
    if isha != ent.get("sha256"):
        raise PackRefused(
            f"{spec.trial}: items file sha256 {isha} is not the manifest's {ent.get('sha256')}"
        )
    ra = man.get("reader_agreement")
    if ra is not None and (isinstance(ra, bool) or not isinstance(ra, int | float)):
        raise PackRefused(f"{spec.trial}: reader_agreement {ra!r} is not a number")
    items = [dict(x) for x in read_jsonl(ipath)]
    _check_items(spec, items, man.get("splits"))
    return Pack(
        name=spec.pack_name,
        trial=spec.trial,
        manifest_sha256=got,
        items_sha256=isha,
        reader_agreement=None if ra is None else float(ra),
        items=tuple(items),
    )


def _check_items(spec: TrialSpec, items: list[Item], splits: Any) -> None:
    need = ("id", "split", "lang", *spec.item_fields)
    seen: set[str] = set()
    counts: dict[str, int] = {}
    cluster_split: dict[Any, str] = {}
    for n, it in enumerate(items, 1):
        missing = [f for f in need if f not in it]
        if missing:
            raise PackRefused(f"{spec.trial}: item {n} lacks {', '.join(missing)}")
        iid = it["id"]
        if not isinstance(iid, str) or not iid:
            raise PackRefused(f"{spec.trial}: item {n} has no string id")
        if iid in seen:
            raise PackRefused(f"{spec.trial}: duplicate item id at item {n}")
        seen.add(iid)
        if it.get("store", "corpus") != "corpus":
            raise PackRefused(
                f"{spec.trial}: item {n} carries a personal or other store: never read, sent or recorded"
            )
        if it["split"] not in spec.splits:
            raise PackRefused(
                f"{spec.trial}: item {n} is in split {it['split']!r}; the trial has {spec.splits}"
            )
        why = spec.item_check(it)
        if why:
            raise PackRefused(f"{spec.trial}: item {n}: {why}")
        counts[it["split"]] = counts.get(it["split"], 0) + 1
        if "cluster" in spec.item_fields:
            prev = cluster_split.setdefault(it["cluster"], it["split"])
            if prev != it["split"]:
                raise PackRefused(
                    f"{spec.trial}: item {n}: its cluster sits in split {prev!r} and in {it['split']!r}; "
                    "the splits share no cluster"
                )
    if not isinstance(splits, dict) or {k: v for k, v in splits.items() if v} != counts:
        raise PackRefused(f"{spec.trial}: split counts {counts} are not the manifest's {splits}")
