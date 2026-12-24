"""Load and VERIFY a surge pack — plan §2.1/§2.2 (W8-1 lane A).

Deliberately NOT registered in ``km.evalx.goldset.SUITES`` (r1 finding K-5): the surge has its
own loader, its own scorer and its own pack directory; ``km-eval`` never sees it.

What loading checks, in order, all of them refusals (never a repair):

1. the manifest parses and carries the keys the pack contract names;
2. ``content_hash`` equals ``sha256`` over the RAW BYTES of ``items.jsonl`` — the frozen
   question set (exit criterion E4);
3. every item parses as :class:`surge.models.SurgeItem` (which already enforces the strata /
   multi-doc / ``expected_facts`` shape);
4. item ids are unique;
5. every ``frame: "canonical"`` evidence quote is byte-equal to
   ``canon[char_start:char_end)`` of ``<derived_root>/canon/<doc_sha256>.txt`` — a mismatch is a
   :class:`SurgeLoadError` NAMING the item and the span, never a silent re-location (the
   PREREG-oi341 rule 1 discipline, and ``goldset._validate_retrieval_canonical``'s rule
   replicated here by importing :func:`km.claims.grounding.ground_claim` and
   :func:`km.common.spanmap.canon_paths` rather than re-spelling either);
6. ``frame: "chunk"`` evidence is accepted only as the model accepts it (visual chunks; its
   quote is the VLM transcription, which does not occur in canon — so it is NOT offset-checked
   here, exactly as the OI-341 loader does);
7. every item's ``rubric_sha`` equals the manifest's ``rubric_authoring_sha``;
8. the manifest's ``cells`` table is RE-COUNTED from the items and must match :func:`cell_table`.

With ``amendment=<path>`` (a registered re-anchor amendment, :mod:`surge.amendment`, owner ruling
R-132-3) the amendment is validated against the FROZEN items and applied BEFORE check 5: re-keyed
spans are offset-checked at their NEW coordinates, excluded spans are dropped, and an answerable
item left with no span is EXCLUDED (``SurgePack.excluded_items``) - never scored as a miss. Checks
2, 7 and 8 still read the frozen bytes / items, so the pack's identity does not move.

No database, no model plane: a pack must validate on a machine with neither.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from km.claims.grounding import ground_claim
from km.common.spanmap import canon_paths, read_canon_file
from surge.amendment import AmendmentError, apply_amendment, read_amendment
from surge.models import SurgeItem

__all__ = ["SurgeLoadError", "SurgePack", "cell_table", "load_surge_pack"]

#: Manifest keys the pack contract requires (plan §2.1). ``rubric_grader_sha`` may be null
#: until lane B's grader rubric lands; the KEY must still be present, so its absence is a
#: pack defect rather than an invisible omission.
REQUIRED_MANIFEST_KEYS = (
    "suite",
    "version",
    "provenance",
    "gold_frame",
    "content_hash",
    "item_count",
    "cells",
    "created",
    "rubric_authoring_sha",
    "rubric_grader_sha",
    "corpus_manifest_sha256",
    "census_sha256",
    "anchor_membership",
    "probe_summary",
)


class SurgeLoadError(Exception):
    """A pack that does not verify. Carries every violation, not just the first."""

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__("; ".join(violations))


@dataclass(frozen=True)
class SurgePack:
    """A verified pack: the items, the manifest as read, and what it was verified against."""

    pack_dir: Path
    derived_root: Path
    items: list[SurgeItem]
    manifest: dict[str, Any]
    content_hash: str
    #: The applied amendment (ruling, policy, file sha256), or None for the frozen pack as-is.
    amendment: dict[str, Any] | None = None
    #: Answerable items the amendment left with no evidence span - excluded, never a miss.
    excluded_items: tuple[str, ...] = ()
    #: (item_id, evidence_index) of every span the amendment excluded.
    excluded_spans: tuple[tuple[str, int], ...] = ()

    @property
    def item_count(self) -> int:
        return len(self.items)


def cell_table(items: list[SurgeItem]) -> dict[str, Any]:
    """The plan §2.2 cell table, COUNTED from the items (never hand-typed).

    Shape::

        {"by_language": {"en": {"answerable": {"same_language": n, "other_language": n,
                                               "both": n},
                                "unanswerable": {"topic_adjacent": n, "off_topic": n},
                                "total": n, "multi_doc": n, "visual": n}, …},
         "total": n, "answerable": n, "unanswerable": n, "multi_doc": n, "visual": n}

    Languages with no items are omitted, so an empty pack gives an empty ``by_language``.
    """
    by_language: dict[str, dict[str, Any]] = {}
    for item in items:
        row = by_language.setdefault(
            item.language,
            {
                "answerable": {"same_language": 0, "other_language": 0, "both": 0},
                "unanswerable": {"topic_adjacent": 0, "off_topic": 0},
                "total": 0,
                "multi_doc": 0,
                "visual": 0,
            },
        )
        row["total"] += 1
        if item.answerable:
            assert item.evidence_strata is not None  # model-enforced
            row["answerable"][item.evidence_strata] += 1
            if item.multi_doc:
                row["multi_doc"] += 1
            if item.visual:
                row["visual"] += 1
        else:
            assert item.unanswerable_kind is not None  # model-enforced
            row["unanswerable"][item.unanswerable_kind] += 1
    return {
        "by_language": {lang: by_language[lang] for lang in sorted(by_language)},
        "total": len(items),
        "answerable": sum(1 for i in items if i.answerable),
        "unanswerable": sum(1 for i in items if not i.answerable),
        "multi_doc": sum(1 for i in items if i.multi_doc),
        "visual": sum(1 for i in items if i.visual),
    }


def content_hash_of(items_path: Path) -> str:
    """sha256 over the RAW BYTES of the items file — the frozen question set (E4)."""
    return hashlib.sha256(items_path.read_bytes()).hexdigest()


def _canon_text(derived_root: Path, sha256: str, cache: dict[str, str | None]) -> str | None:
    if sha256 not in cache:
        canon_file, _ = canon_paths(derived_root, sha256)
        try:
            cache[sha256] = read_canon_file(canon_file)
        except OSError:
            cache[sha256] = None
    return cache[sha256]


def load_surge_pack(
    pack_dir: str | Path,
    *,
    derived_root: str | Path,
    amendment: str | Path | None = None,
) -> SurgePack:
    """Load ``<pack_dir>/{manifest.json,items.jsonl}`` or raise :class:`SurgeLoadError`."""
    pack_dir = Path(pack_dir)
    derived_root = Path(derived_root)
    manifest_path = pack_dir / "manifest.json"
    items_path = pack_dir / "items.jsonl"
    violations: list[str] = []

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SurgeLoadError([f"manifest unreadable ({manifest_path}): {exc}"]) from exc
    if not isinstance(manifest, dict):
        raise SurgeLoadError([f"manifest is not an object: {manifest_path}"])
    for key in REQUIRED_MANIFEST_KEYS:
        if key not in manifest:
            violations.append(f"manifest: missing key {key!r}")

    try:
        raw = items_path.read_bytes()
    except OSError as exc:
        raise SurgeLoadError([f"items unreadable ({items_path}): {exc}"]) from exc
    digest = hashlib.sha256(raw).hexdigest()
    if manifest.get("content_hash") != digest:
        violations.append(
            f"content_hash: manifest says {manifest.get('content_hash')!r}, items.jsonl "
            f"hashes to {digest!r} — the question set is not the frozen one"
        )

    items: list[SurgeItem] = []
    seen: set[str] = set()
    for lineno, line in enumerate(raw.decode("utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = SurgeItem.model_validate_json(line)
        except ValidationError as exc:
            violations.append(f"items.jsonl:{lineno}: {exc.error_count()} error(s): {exc}")
            continue
        if item.id in seen:
            violations.append(f"items.jsonl:{lineno}: duplicate item id {item.id!r}")
            continue
        seen.add(item.id)
        items.append(item)

    authoring_sha = manifest.get("rubric_authoring_sha")
    for item in items:
        # F-7: the item states the rubric it was authored under; a pack whose items disagree with
        # its own manifest was assembled from two authoring rounds.
        if item.rubric_sha != authoring_sha:
            violations.append(
                f"{item.id}: rubric_sha {item.rubric_sha!r} disagrees with the manifest's "
                f"rubric_authoring_sha {authoring_sha!r}"
            )

    frozen_items = items
    amendment_info: dict[str, Any] | None = None
    excluded_items: list[str] = []
    excluded_spans: list[tuple[str, int]] = []
    if amendment is not None:
        try:
            amend, amend_sha = read_amendment(amendment)
            items, excluded_items, excluded_spans = apply_amendment(
                items, amend, content_hash=digest
            )
            amendment_info = {
                "path": str(amendment),
                "sha256": amend_sha,
                "ruling": amend.ruling,
                "policy": amend.policy,
                "rows": len(amend.spans),
            }
        except AmendmentError as exc:
            violations.extend(exc.violations)
        except (OSError, ValueError) as exc:
            violations.append(f"amendment unreadable ({amendment}): {exc}")

    canon_cache: dict[str, str | None] = {}
    for item in items:
        for i, ev in enumerate(item.evidence):
            if ev.frame == "chunk":
                # The visual rule (OI-341 / plan §2.1): the quote is the VLM transcription, which
                # does not occur in the canonical text. Identity is the chunk + its text sha,
                # checked by the driver at run time; there is nothing to verify here offline.
                continue
            canon = _canon_text(derived_root, ev.doc_sha256, canon_cache)
            if canon is None:
                violations.append(
                    f"{item.id}: evidence[{i}] canonical text not readable "
                    f"({canon_paths(derived_root, ev.doc_sha256)[0]})"
                )
                continue
            if ev.char_end > len(canon):
                violations.append(
                    f"{item.id}: evidence[{i}] char_end {ev.char_end} is beyond the canonical "
                    f"text length {len(canon)} of {ev.doc_sha256}"
                )
                continue
            if not ground_claim(canon, ev.char_start, ev.char_end, ev.quote):
                violations.append(
                    f"{item.id}: evidence[{i}] quote does not verify at canonical offsets "
                    f"[{ev.char_start}, {ev.char_end}) of {ev.doc_sha256} — a pack is never "
                    f"silently re-located; re-anchor it and re-freeze"
                )

    counted = cell_table(frozen_items)
    if manifest.get("cells") != counted:
        violations.append(
            f"manifest cells disagree with the items: manifest {json.dumps(manifest.get('cells'), sort_keys=True)} "
            f"vs counted {json.dumps(counted, sort_keys=True)}"
        )
    if manifest.get("item_count") != len(frozen_items):
        violations.append(
            f"manifest item_count {manifest.get('item_count')!r} != {len(frozen_items)} items loaded"
        )

    if violations:
        raise SurgeLoadError(violations)
    return SurgePack(
        pack_dir=pack_dir,
        derived_root=derived_root,
        items=items,
        manifest=manifest,
        content_hash=digest,
        amendment=amendment_info,
        excluded_items=tuple(excluded_items),
        excluded_spans=tuple(excluded_spans),
    )
