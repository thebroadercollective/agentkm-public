"""E6 validator — loading a frozen, label-bearing probe pack (Task 6).

A "pack" is a directory under ``eval/packs/model-validator/`` holding ``pack.jsonl`` (the
ITEMS — frozen text the probe sends) and, once the blind label lanes and the merge lane have
run, ``labels-final.jsonl`` (the merged labels the scorer reads). The two files are
DELIBERATELY separate artefacts committed by different lanes, and a probe must be runnable
against a pack that has items but no labels yet — that is the state the pack sits in between
Task 4-draw and Task 4c — so ``require_labels`` is a parameter, not an assumption.

Three things this module exists to make impossible:

* **Silently scoring against the wrong labels file.** ``Pack.shas`` carries the sha256 of
  every file read, and every ``scored.json`` prints them. A re-score under a different
  labels file is then visible in the artefact rather than only in someone's memory.
* **Counting a disputed FACT.** The dispute rule (D-IMPL-226 / Fable F11) removes disputed
  labels from the DENOMINATOR, and the merge lane applies it ANCHOR by anchor: an uncertain
  anchor removes the labels overlapping it and leaves the item's other, agreed labels
  standing. ``labels-final.jsonl`` therefore already holds the survivors, and this module
  reads that (plus ``labels-excluded.jsonl``, the merge's record of what it removed and why)
  instead of re-excluding whole items — which would delete facts two labellers agreed on
  because a different sentence in the same item was disputed.
* **Drifting batch composition.** `batches` is a fixed, order-preserving chunking so a
  re-run of the same pack sends the same items in the same request — the pre-registered
  composition the `LOAD_NOTE` describes.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from model_validator.common import read_jsonl, sha256_file

__all__ = [
    "DEFAULT_EXCLUDED",
    "DEFAULT_LABELS",
    "Pack",
    "PackError",
    "batches",
    "claim_quote",
    "load_pack",
    "split_labels",
]

#: The merge lane's output (Task 4c) — the ONLY labels file a measured run may score against.
DEFAULT_LABELS = "labels-final.jsonl"

#: The merge lane's other output: one row per label it REMOVED, with the reason. Read (never
#: re-derived) so ``n_excluded_*`` reports what the merge actually did — the scorer must not
#: re-exclude anything itself.
DEFAULT_EXCLUDED = "labels-excluded.jsonl"


class PackError(RuntimeError):
    """The pack directory is not a usable pack (missing/empty items, missing labels)."""


@dataclass(frozen=True)
class Pack:
    """One frozen pack: its items, its labels, and the shas that identify both."""

    path: Path
    items: list[dict]
    #: ``item_id -> [label, ...]``; an item with no label row is absent, not empty.
    labels: dict[str, list[dict]] = field(default_factory=dict)
    #: ``item_id -> [uncertain anchor, ...]`` — the anchors the merge removed labels around.
    #: ANCHOR-scoped: an item here may still carry surviving `labels`.
    uncertain: dict[str, list] = field(default_factory=dict)
    #: ``filename -> sha256`` for every file actually read.
    shas: dict[str, str] = field(default_factory=dict)
    labels_file: str | None = None
    #: The merge lane's exclusion rows, verbatim (empty when the file is absent).
    excluded: list[dict] = field(default_factory=list)
    excluded_file: str | None = None

    @property
    def by_id(self) -> dict[str, dict]:
        return {str(i["item_id"]): i for i in self.items}

    @property
    def excluded_by_reason(self) -> dict[str, int]:
        """``{reason: n labels the merge removed}`` — read from the merge, never re-derived."""
        out: dict[str, int] = {}
        for row in self.excluded:
            reason = str(row.get("reason") or "unspecified")
            out[reason] = out.get(reason, 0) + 1
        return dict(sorted(out.items()))

    def to_json(self) -> dict:
        """The provenance block every ``scored.json`` embeds."""
        return {
            "dir": str(self.path),
            "n_items": len(self.items),
            "n_labelled_items": len(self.labels),
            "n_labels": sum(len(v) for v in self.labels.values()),
            "n_uncertain_anchor_items": len(self.uncertain),
            "n_items_with_no_surviving_label": len(
                [i for i in self.uncertain if not self.labels.get(i)]
            ),
            "n_excluded_labels": len(self.excluded),
            "excluded_by_reason": self.excluded_by_reason,
            "labels_file": self.labels_file,
            "excluded_file": self.excluded_file,
            "shas": dict(self.shas),
        }


def split_labels(rows: Sequence[dict]) -> tuple[dict[str, list[dict]], dict[str, list]]:
    """``(labels_by_item, uncertain_by_item)`` from label-file rows.

    Exclusion is ANCHOR-SCOPED, not item-scoped (the merge lane's rule): an uncertain anchor
    removes the labels that OVERLAP it, and the merge has already done that removal — the
    ``labels`` a row still carries are the survivors, and the ``uncertain`` block is written
    onto a row to say which anchors were dropped. So an item carrying BOTH keeps its labels;
    dropping them here would silently delete facts two labellers agreed on because a third,
    unrelated sentence in the same item was disputed.

    ``uncertain_by_item`` therefore records the disputed anchors for visibility, and is a
    denominator only for the items where nothing survived. Resolving a dispute by exclusion
    and never by relabeling (D-IMPL-226 / M6) is untouched: this is which UNIT the exclusion
    applies to, not whether it happens.
    """
    labels: dict[str, list[dict]] = {}
    uncertain: dict[str, list] = {}
    for row in rows:
        item_id = str(row.get("item_id") or "")
        if not item_id:
            continue
        unc = list(row.get("uncertain") or [])
        if unc:
            uncertain[item_id] = unc
        rows_labels = [dict(x) for x in (row.get("labels") or [])]
        if rows_labels:
            labels[item_id] = rows_labels
    return labels, uncertain


def load_pack(
    pack_dir: Path | str,
    *,
    items_name: str = "pack.jsonl",
    labels_name: str = DEFAULT_LABELS,
    excluded_name: str = DEFAULT_EXCLUDED,
    require_labels: bool = True,
) -> Pack:
    """Read ``pack_dir`` into a `Pack`, or raise `PackError` saying exactly what is missing."""
    path = Path(pack_dir)
    items_path = path / items_name
    if not items_path.exists():
        raise PackError(f"no {items_name} in {path}")
    items = read_jsonl(items_path)
    if not items:
        raise PackError(f"{items_path} holds no items")
    missing_ids = [i for i in items if not i.get("item_id")]
    if missing_ids:
        raise PackError(f"{items_path}: {len(missing_ids)} row(s) carry no item_id")
    shas = {items_name: sha256_file(items_path)}

    labels_path = path / labels_name
    if not labels_path.exists():
        if require_labels:
            raise PackError(
                f"no {labels_name} in {path} — the pack has items but no merged labels yet "
                "(Task 4c writes it); pass require_labels=False to run the probe unscored"
            )
        return Pack(path=path, items=items, shas=shas)

    shas[labels_name] = sha256_file(labels_path)
    labels, uncertain = split_labels(read_jsonl(labels_path))

    excluded: list[dict] = []
    excluded_file: str | None = None
    excluded_path = path / excluded_name
    if excluded_path.exists():
        excluded = read_jsonl(excluded_path)
        excluded_file = excluded_name
        shas[excluded_name] = sha256_file(excluded_path)

    return Pack(
        path=path,
        items=items,
        labels=labels,
        uncertain=uncertain,
        shas=shas,
        labels_file=labels_name,
        excluded=excluded,
        excluded_file=excluded_file,
    )


def batches[T](items: Sequence[T], size: int = 4) -> list[list[T]]:
    """Fixed-composition batches in pack order (the production batch width is 4)."""
    if size < 1:
        raise ValueError("batch size must be >= 1")
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


def claim_quote(claim: dict[str, Any]) -> str:
    """The evidence quote of a claim, staged shape or raw model shape.

    A STAGED claim (``asdict(StagedClaim)``, extract.py:1481) carries ``quote`` at the top
    level; the model's RAW claim carries ``span.quote`` (prompts/extractor/v1.md:110). Probe
    scorers read raw rows that may hold either, so both are accepted here rather than in
    three scorers.
    """
    quote = claim.get("quote")
    if isinstance(quote, str) and quote:
        return quote
    span = claim.get("span")
    if isinstance(span, dict):
        return str(span.get("quote") or "")
    return ""
