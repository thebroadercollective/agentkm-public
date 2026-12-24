"""Quote re-anchoring after a re-ingest — plan §4.4 (decision 4), built and fixture-tested now,
used at W8-6.

A surge item is keyed on document sha256 + canonical char range + verbatim quote, so a re-ingest
that shifts the canonical text moves every offset under every item. This is the state machine that
finds each quote again, or says honestly that it could not:

``exact``        the quote is still at its recorded offsets.
``shifted``      exactly one occurrence elsewhere; the delta is recorded.
``ambiguous``    several occurrences and none is at least ``NEAREST_MARGIN`` (200) characters
                 nearer than every other — EXCLUDED and counted, never silently re-located.
``normalized``   found only after the typography normaliser ran over BOTH sides; reported
                 separately, because a normalisation-only match means the canon changed under
                 the quote.
``document_absent``  the document's sha carries no canon file and no re-sha was supplied.
``unanchored``   none of the above.

``resha`` is a MODIFIER, not a terminal state (plan §4.4: "repeat against the new canon with
``resha`` recorded"): when ``resha_for`` maps the old sha to a new one the whole ladder is re-run
against the NEW canon and the ``resha`` field records ``{"old": …, "new": …}`` beside whichever
terminal state the retry reached.

Typography: ``km.ingest.typography.normalize_typography`` is the pure text rule behind
``km.ingest.pagetext.normalize_pagetext`` (which is a PageText-shaped wrapper around it plus a
provenance guard). It is imported, never re-spelled.

**No database.** A visual (``frame: "chunk"``) span re-anchors by ``chunk_text_sha256`` and then
by substring, through an injected ``chunk_lookup(chunk_id) -> str | None``.

CLI::

    python -m surge.reanchor --pack items.jsonl --derived-root /srv/km/derived \
        --out reanchor-report.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from surge.citecheck import read_jsonl, sha256_text
from surge.models import SurgeEvidence, SurgeItem

#: A nearest occurrence wins only if it is at least this many characters nearer than every other
#: candidate (plan §4.4; the OI-341 ``AmbiguousSpanError`` lesson).
NEAREST_MARGIN = 200

AnchorState = Literal[
    "exact",
    "shifted",
    "ambiguous",
    "normalized",
    "document_absent",
    "unanchored",
]

ANCHOR_STATES: tuple[str, ...] = (
    "exact",
    "shifted",
    "ambiguous",
    "normalized",
    "document_absent",
    "unanchored",
)

#: States whose offsets are usable for a paired comparison — plan §4.5 names exact and shifted
#: ONLY (review finding 9). `normalized` is deliberately NOT here: the typography rule strips soft
#: hyphens and the zero-width family, so it is not length-preserving and a match found in the
#: normalised string carries offsets in the NORMALISED frame, not in the canon the loader verifies
#: against. Such a hit is counted and reported (plan §4.4 "reported separately"), never paired.
ANCHORED_STATES: tuple[str, ...] = ("exact", "shifted")


class AnchorResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    evidence_index: int
    doc_sha256: str
    state: AnchorState
    char_start: int | None = None
    char_end: int | None = None
    delta: int | None = None
    occurrences: int | None = None
    #: Which string the offsets index. "canonical" is a canon coordinate the loader can verify;
    #: "normalized" is NOT — it indexes the typography-normalised text, whose length differs, so
    #: the offsets are recorded for a human and are never scorable (review finding 9).
    offsets_frame: Literal["canonical", "normalized"] = "canonical"
    scorable: bool = True
    resha: dict[str, str] | None = None
    detail: str | None = None


def _occurrences(haystack: str, needle: str) -> list[int]:
    out: list[int] = []
    start = 0
    while True:
        idx = haystack.find(needle, start)
        if idx < 0:
            return out
        out.append(idx)
        start = idx + 1


def _pick(positions: list[int], char_start: int) -> tuple[int | None, str]:
    """The plan's ≥ 200-char rule. Returns ``(position | None, reason)``."""
    if len(positions) == 1:
        return positions[0], "unique"
    ranked = sorted(positions, key=lambda p: (abs(p - char_start), p))
    best, runner_up = ranked[0], ranked[1]
    if abs(runner_up - char_start) - abs(best - char_start) >= NEAREST_MARGIN:
        return best, "nearest"
    return None, "ambiguous"


def _try_text(canon: str, quote: str, char_start: int, char_end: int) -> tuple[str, int | None]:
    """One pass of steps 1–3 over already-prepared text. Returns ``(state, new_start)``."""
    if canon[char_start:char_end] == quote:
        return "exact", char_start
    positions = _occurrences(canon, quote)
    if not positions:
        return "unanchored", None
    picked, _reason = _pick(positions, char_start)
    if picked is None:
        return "ambiguous", None
    return "shifted", picked


def reanchor_span(
    evidence: SurgeEvidence,
    *,
    canon_for: Callable[[str], str | None],
    chunk_lookup: Callable[[str], str | None] | None = None,
    resha_for: Callable[[str], str | None] | None = None,
    item_id: str = "",
    evidence_index: int = 0,
) -> AnchorResult:
    """Re-anchor ONE evidence span. ``canon_for(sha) -> canonical text | None``."""
    from km.ingest.typography import normalize_typography

    def _visual() -> AnchorResult:
        chunk_id = evidence.chunk_id or ""
        text = chunk_lookup(chunk_id) if chunk_lookup is not None else None
        if text is None:
            return AnchorResult(
                item_id=item_id,
                evidence_index=evidence_index,
                doc_sha256=evidence.doc_sha256,
                state="unanchored",
                detail="visual chunk not found",
            )
        if sha256_text(text) == evidence.chunk_text_sha256:
            return AnchorResult(
                item_id=item_id,
                evidence_index=evidence_index,
                doc_sha256=evidence.doc_sha256,
                state="exact",
                char_start=evidence.char_start,
                char_end=evidence.char_end,
                delta=0,
            )
        if evidence.quote in text:
            return AnchorResult(
                item_id=item_id,
                evidence_index=evidence_index,
                doc_sha256=evidence.doc_sha256,
                state="shifted",
                char_start=evidence.char_start,
                char_end=evidence.char_end,
                detail=f"chunk text re-sha {sha256_text(text)}",
            )
        return AnchorResult(
            item_id=item_id,
            evidence_index=evidence_index,
            doc_sha256=evidence.doc_sha256,
            state="unanchored",
            detail="visual quote absent from the chunk transcription",
        )

    if evidence.frame == "chunk":
        return _visual()

    quote = evidence.quote
    length = len(quote)

    def _ladder(sha: str, resha: dict[str, str] | None) -> AnchorResult | None:
        canon = canon_for(sha)
        if canon is None:
            return None
        state, pos = _try_text(canon, quote, evidence.char_start, evidence.char_end)
        occurrences = len(_occurrences(canon, quote))
        if state in ("exact", "shifted"):
            assert pos is not None
            return AnchorResult(
                item_id=item_id,
                evidence_index=evidence_index,
                doc_sha256=sha,
                state=state,  # type: ignore[arg-type]
                char_start=pos,
                char_end=pos + length,
                delta=pos - evidence.char_start,
                occurrences=occurrences,
                resha=resha,
            )
        if state == "ambiguous":
            return AnchorResult(
                item_id=item_id,
                evidence_index=evidence_index,
                doc_sha256=sha,
                state="ambiguous",
                occurrences=occurrences,
                resha=resha,
                detail=f"{occurrences} occurrences, none {NEAREST_MARGIN} chars nearer",
            )
        # (4) normalised retry — BOTH sides through the writer's own typography rule
        norm_canon = normalize_typography(canon)
        norm_quote = normalize_typography(quote)
        n_state, n_pos = _try_text(norm_canon, norm_quote, evidence.char_start, evidence.char_end)
        if n_state in ("exact", "shifted"):
            assert n_pos is not None
            return AnchorResult(
                item_id=item_id,
                evidence_index=evidence_index,
                doc_sha256=sha,
                state="normalized",
                char_start=n_pos,
                char_end=n_pos + len(norm_quote),
                delta=n_pos - evidence.char_start,
                occurrences=len(_occurrences(norm_canon, norm_quote)),
                resha=resha,
                offsets_frame="normalized",
                scorable=False,
                detail=(
                    f"matched after typography normalisation ({n_state}); offsets index the "
                    "NORMALISED string and are not canon coordinates"
                ),
            )
        if n_state == "ambiguous":
            return AnchorResult(
                item_id=item_id,
                evidence_index=evidence_index,
                doc_sha256=sha,
                state="ambiguous",
                occurrences=len(_occurrences(norm_canon, norm_quote)),
                resha=resha,
                detail="ambiguous after typography normalisation",
            )
        return AnchorResult(
            item_id=item_id,
            evidence_index=evidence_index,
            doc_sha256=sha,
            state="unanchored",
            occurrences=0,
            resha=resha,
        )

    result = _ladder(evidence.doc_sha256, None)
    if result is not None:
        return result

    # (5) the document is not under its old sha — retry under a new one if the caller knows it
    new_sha = resha_for(evidence.doc_sha256) if resha_for is not None else None
    if new_sha:
        retried = _ladder(new_sha, {"old": evidence.doc_sha256, "new": new_sha})
        if retried is not None:
            return retried
    return AnchorResult(
        item_id=item_id,
        evidence_index=evidence_index,
        doc_sha256=evidence.doc_sha256,
        state="document_absent",
        detail="no canonical text for this sha256",
    )


class ReanchorReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    n_items: int
    n_spans: int
    states: dict[str, int]
    #: EVERY span anchored `exact`/`shifted` — the only items a paired comparison may use.
    items_anchored: list[str]
    #: NO span anchored — excluded and reported, never scored as a miss (plan §4.4).
    items_unanchored: list[str]
    #: SOME spans anchored: neither of the above, and previously it vanished from the paired set
    #: without being counted anywhere (review finding 13).
    items_partial: list[str]
    #: Items EVERY one of whose unanchored spans is a VISUAL (chunk-frame) one reached with no
    #: chunk lookup — a tooling gap, not re-ingest loss, and a sitting must be able to tell the
    #: two apart. An item that also lost a canonical span is NOT here: it is real loss.
    items_visual_unlooked: list[str]
    spans: list[AnchorResult]


def reanchor_pack(
    items: list[SurgeItem],
    *,
    canon_for: Callable[[str], str | None],
    chunk_lookup: Callable[[str], str | None] | None = None,
    resha_for: Callable[[str], str | None] | None = None,
) -> ReanchorReport:
    """Re-anchor every span of every item.

    An item ALL of whose evidence is unanchored is reported under ``items_unanchored`` and is
    EXCLUDED from a paired comparison — never scored as a miss (plan §4.4). An unanswerable item
    carries no evidence and is neither anchored nor unanchored.
    """
    spans: list[AnchorResult] = []
    unanchored: list[str] = []
    anchored: list[str] = []
    partial: list[str] = []
    visual_unlooked: list[str] = []
    looked_up = chunk_lookup is not None
    for item in items:
        if not item.evidence:
            continue
        per_item: list[AnchorResult] = []
        for idx, ev in enumerate(item.evidence):
            per_item.append(
                reanchor_span(
                    ev,
                    canon_for=canon_for,
                    chunk_lookup=chunk_lookup,
                    resha_for=resha_for,
                    item_id=item.id,
                    evidence_index=idx,
                )
            )
        spans.extend(per_item)
        ok = [r.state in ANCHORED_STATES for r in per_item]
        if all(ok):
            anchored.append(item.id)
        elif not any(ok):
            unanchored.append(item.id)
        else:
            partial.append(item.id)
        # A tooling gap, not re-ingest loss — and it may be claimed ONLY when EVERY span this
        # item failed to anchor is a chunk-frame (visual) span reached with no lookup (N-2). An
        # item with one visual span and one genuinely lost canonical span is re-ingest loss and
        # must not be described as a tooling gap.
        unanchored_spans = [ev for ev, ok_one in zip(item.evidence, ok, strict=True) if not ok_one]
        if (
            not looked_up
            and unanchored_spans
            and all(ev.frame == "chunk" for ev in unanchored_spans)
        ):
            visual_unlooked.append(item.id)
    counts = Counter(r.state for r in spans)
    return ReanchorReport(
        n_items=len(items),
        n_spans=len(spans),
        states={s: counts.get(s, 0) for s in ANCHOR_STATES},
        items_anchored=anchored,
        items_unanchored=unanchored,
        items_partial=partial,
        items_visual_unlooked=visual_unlooked,
        spans=spans,
    )


def canon_reader(derived_root: Path | str) -> Callable[[str], str | None]:
    """``canon_for`` over a derived root (``<root>/canon/<sha>.txt``)."""
    from km.common.spanmap import canon_paths, read_canon_file

    def _read(sha: str) -> str | None:
        txt_path, _ = canon_paths(Path(derived_root), sha)
        try:
            return read_canon_file(txt_path)
        except OSError:
            return None

    return _read


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.reanchor",
        description="Re-anchor a surge pack's evidence quotes against a derived root (no database).",
    )
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument("--derived-root", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path, help="reanchor-report.json")
    ap.add_argument(
        "--chunk-text-map",
        type=Path,
        default=None,
        help="JSON {chunk_id: text} for the VISUAL spans. W8-6 MUST pass it (E10 minor 16): "
        "without the map a visual span has nothing to re-anchor against, is reported "
        "`unanchored`, and its item is EXCLUDED from every paired comparison across the reset. "
        "Produce it before re-anchoring with one bounded read-only query over km.chunks for the "
        "pack's visual chunk_ids (OI-201 posture: index-backed, LIMITed, statement_timeout set)",
    )
    ap.add_argument(
        "--resha-map",
        type=Path,
        default=None,
        help="optional JSON {old_sha: new_sha} for documents re-acquired under a new sha256",
    )
    args = ap.parse_args(argv)

    items = [SurgeItem.model_validate(r) for r in read_jsonl(args.pack)]
    chunk_text: dict[str, str] = {}
    if args.chunk_text_map is not None:
        chunk_text = json.loads(args.chunk_text_map.read_text(encoding="utf-8"))
    resha: dict[str, str] = {}
    if args.resha_map is not None:
        resha = json.loads(args.resha_map.read_text(encoding="utf-8"))
    report = reanchor_pack(
        items,
        canon_for=canon_reader(args.derived_root),
        chunk_lookup=(lambda cid: chunk_text.get(cid)) if chunk_text else None,
        resha_for=(lambda sha: resha.get(sha)) if resha else None,
    )
    payload: dict[str, Any] = report.model_dump()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"n_spans": report.n_spans, "states": report.states}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
