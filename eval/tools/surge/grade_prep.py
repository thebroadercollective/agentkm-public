"""Blind grading shards — plan §3.2 / r1 finding T-1, r2 finding N-6.

One shard file per grading lane. Each unit carries exactly what the rubric promises and nothing
more: the question, the expected answer + facts, the authored evidence quotes (with the evidence
document's language and source type), the answer AS SHIPPED, and the deterministic ``citecheck``
block. It carries NO arm identity, NO run id, NO model name, NO retrieval trace and NO other
item's grade — the blinding IS the instrument.

**Identity is a nonce.** Every unit's ``grading_id`` is ``mint_grading_id(unit_id, salt=nonce)``
where the nonce is a fresh ``secrets.token_hex(16)`` (the OI-341 ``shard_nonce`` shape). The
nonce's only copy is the REGISTRY, which lanes never see; keeping the registry away from a lane
is an orchestration rule, not something this code can guarantee.

**A canary never shares a lane with its own fresh twin** (E10 finding 8): :func:`shard` places
the canary in a bucket that carries no ordinary unit for the same item, and REFUSES at
``--lanes 1`` naming the item.

**``--canaries`` DEMANDS BOTH COMPANIONS, and they must be RE-KEYED** (OI-406). The triples are
looked up BY ``item_id``; the committed pack carries the ``1.0.0-full`` ids while the run they were
frozen from (the ``0.3.0-pilot`` k1 leg) carries the pilot ids, so passing that run's own
``raw.jsonl`` / ``citecheck.jsonl`` refuses with :class:`CanaryWithoutCheck`. The SUPPORTED path is
the committed pair **``eval/real/gold/surge/canary-source/{canary-raw,canary-citecheck}.jsonl``**,
which covers ALL TWENTY triples and is rebuilt deterministically by
``scripts/w8-2/s87-canary-source-merge.py`` from two frozen sources: run 1's grade dir for the
seventeen already-keyed ids, and ``scripts/w8-2/w8-2-09b-canary-source-rekey.py``'s output (through
the committed map ``canaries-rekey.json``) for the three pilot-answer ids. BOTH scripts ASSERT that
the source row's answer is byte-identical to the frozen triple's — ``plant`` takes the ANSWER from
the triple and the CITATIONS from these rows, so if the two ever named different text the grader
would be shown citations that do not belong to the answer. ⚠ The source rows key it as ``markdown``
and the triples as ``answer_markdown``; that assertion is what stops the drift, and it must never be
dropped.

**Canaries** are frozen ``(item, answer text, owner grades)`` triples (``canaries.jsonl``), planted
into every shard as ADDITIONAL units under their own nonce ids — the run's own fresh answer to the
same item is graded separately as an ordinary unit. With **no canary file this is a LOGGED
no-op, never an error**: that is the W8-1 state (there are no live answers to grade yet).

**The ``cited`` view is what THE ANSWER cited** (OI-532, session 132 lane L532). The pinned rubric
(``rubric-grader.md`` §3 rule 4; its sha is NOT moved by this — the rubric text already says "the chunks and pages
THE ANSWER ITSELF cited") grades hallucination against the answer's own cites, but until OI-532 this module shipped
every block the answer was OFFERED (``record.citations`` is the post-fit shipped set) and a claim-table row as its
HOLDING chunk, which carries no row label — so an uncited block could rescue an unsupported assertion and a rotated
row value was invisible. The default ``--cited-view answer`` ships only the blocks the shown answer's markers name
(``[n]``, plus the list / range / padded shapes the shared parser misses), and a cited row as its own verbatim quote
(``text``) beside its rendered label (``row``: entity / attribute / value). PINNED-RUBRIC NOTE: the rubric's unit
example shows no ``row`` key; the row is shipped as ``kind: "chunk"`` because the rubric knows chunk and page cites
only, and its ``text`` (the quote, the row's grounding) is the support ground the rubric means — the label is shown
so a value the answer copied from it can be checked against that quote. Whether a grader treats the label as
support is NOT demonstrated by this lane (zero model calls). ``--cited-view shipped`` keeps the old view, its
registry byte-identical, so a frozen reading graded under it re-derives; a pairing across views is refused by
``score.refuse_cited_view_drift``.

CLI::

    python -m surge.grade_prep --pack items.jsonl --raw raw.jsonl \
        --citecheck citecheck.jsonl --lanes 4 --seed 83 --out-dir shards/ \
        --registry registry.json [--canaries canaries.jsonl] [--cited-view answer|shipped]
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import logging
import random
import re
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from surge.citecheck import CiteCheck, load_records, raw_header, read_jsonl, write_jsonl
from surge.models import CanaryTriple, CapturedCitation, SurgeAnswerRecord, SurgeItem

LOG = logging.getLogger("surge.grade_prep")

#: The pinned grader prompt. Its sha256 IS the instrument (plan §3.2).
RUBRIC_PATH = Path(__file__).resolve().parents[2] / "packs" / "surge" / "rubric-grader.md"

#: The zh-tranche FORK of the grader prompt (OI-455 (b), R-109-17). The en/ru/de/es pack's rubric
#: is untouched by its existence; see :func:`resolve_grader_rubric`.
RUBRIC_ZH_PATH = Path(__file__).resolve().parents[2] / "packs" / "surge" / "rubric-grader-zh.md"

#: R-132-4 (session 132): the "row label is not support" FORKS of the two pinned grader rubrics.
RUBRIC_R1324_PATH = (
    Path(__file__).resolve().parents[2] / "packs" / "surge" / "rubric-grader-r1324.md"
)
RUBRIC_ZH_R1324_PATH = (
    Path(__file__).resolve().parents[2] / "packs" / "surge" / "rubric-grader-zh-r1324.md"
)


@dataclass(frozen=True)
class RubricFork:
    """A grader-rubric FORK selectable with ``--rubric-fork`` (the pack manifest is frozen and never edited).

    Code-closed, like the zh fork's registration (OI-455 (b) / R-109-17): the fork names its PARENT rubric file, the
    owner ruling that authorised it and the sha256 of its own bytes, pinned here so an edited fork refuses rather than
    grading under an unregistered instrument."""

    path: Path
    parent: Path
    ruling: str
    sha256: str


#: Every registered fork, keyed by its file. A fork is a NEW instrument (its own sha); its parent's sha is what the
#: pack manifest pins, and :func:`resolve_grader_rubric` admits a fork only for a pack pinning that parent.
RUBRIC_FORKS: dict[Path, RubricFork] = {
    RUBRIC_R1324_PATH: RubricFork(
        path=RUBRIC_R1324_PATH,
        parent=RUBRIC_PATH,
        ruling="R-132-4",
        sha256="6bac5ead73088166fce8b872c4dc97fcb2872615c6aaba075488f7b3e782e1aa",
    ),
    RUBRIC_ZH_R1324_PATH: RubricFork(
        path=RUBRIC_ZH_R1324_PATH,
        parent=RUBRIC_ZH_PATH,
        ruling="R-132-4",
        sha256="789a46299beca77849b629655a0f3b19d569781f73968f3d58faf8600a5faa59",
    ),
}

#: The fields a grading unit may carry — anything else is a leak.
UNIT_FIELDS = (
    "grading_id",
    "question",
    "language",
    "answerable",
    "unanswerable_kind",
    "expected_answer",
    "expected_facts",
    "evidence",
    "cited",
    "answer",
    "citecheck",
)

#: The citecheck keys shown to the grader (plan §3.1's output block).
CITECHECK_FIELDS = (
    "cited_ids",
    "chunk_cites",
    "page_cites",
    "raw_span_ok",
    "raw_span_unverified",
    "raw_span_failed",
    "unresolved_refs",
    "canon_mismatch",
    "evidence_hits",
    "evidence_total",
    "citations_off_evidence",
    "citations_wrong_doc",
    "cites_on_evidence_doc",
    "evidence_hit_alternate",
    "post_check_classes",
    "answer_language",
    "language_ok",
)


def grader_rubric_sha(path: Path | str = RUBRIC_PATH) -> str:
    """sha256 of the pinned grader prompt, computed from the FILE (never hard-coded)."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


#: Module-level convenience for the manifest / PREREG §1 pin.
GRADER_RUBRIC_SHA = grader_rubric_sha() if RUBRIC_PATH.exists() else ""


class UnknownGraderRubricPin(RuntimeError):
    """A pack manifest names a ``rubric_grader_sha`` this instrument does not recognise."""


#: sha256 -> rubric file, lazily built (session start, not import time — a fork can be added
#: without touching this module). Populated only from files that exist, so a lane worktree
#: missing the zh fork degrades to "unknown pin" rather than a stale entry.
_KNOWN_GRADER_RUBRICS: dict[str, Path] | None = None


def _known_grader_rubrics() -> dict[str, Path]:
    global _KNOWN_GRADER_RUBRICS
    if _KNOWN_GRADER_RUBRICS is None:
        _KNOWN_GRADER_RUBRICS = {
            grader_rubric_sha(path): path
            for path in (RUBRIC_PATH, RUBRIC_ZH_PATH, *RUBRIC_FORKS)
            if path.exists()
        }
    return _KNOWN_GRADER_RUBRICS


def grader_header_required(rubric_sha: str | None) -> bool:
    """Whether ``grade_fold`` must be handed ``grade_local``'s sidecar for a registry pinned to ``rubric_sha``.

    True for the zh fork (N3, session 109) and for every registered :data:`RUBRIC_FORKS` entry (R-132-4): each is a
    rubric a forgotten ``grade_local --rubric`` would silently replace with the EN default."""
    if not rubric_sha:
        return False
    if RUBRIC_ZH_PATH.exists() and rubric_sha == grader_rubric_sha(RUBRIC_ZH_PATH):
        return True
    return any(fork.sha256 == rubric_sha for fork in RUBRIC_FORKS.values())


def resolve_rubric_fork(fork_path: Path | str, parent: Path) -> RubricFork:
    """The registered fork at ``fork_path``, checked against the ``parent`` rubric the pack's manifest resolves to.

    Refuses (:class:`UnknownGraderRubricPin`) a file that is not a registered fork, a fork whose bytes no longer hash
    to its pinned sha (an edited fork is an unregistered instrument), and a fork of ANOTHER parent (the zh fork's fork
    on the EN pack, or the reverse)."""
    resolved = Path(fork_path).resolve()
    fork = next((f for f in RUBRIC_FORKS.values() if f.path.resolve() == resolved), None)
    if fork is None:
        raise UnknownGraderRubricPin(
            f"{fork_path} is not a registered grader-rubric fork ({sorted(str(p) for p in RUBRIC_FORKS)})"
        )
    if not fork.path.exists() or grader_rubric_sha(fork.path) != fork.sha256:
        raise UnknownGraderRubricPin(
            f"{fork_path} does not hash to its registered sha {fork.sha256} - an edited fork is a new, "
            "unregistered instrument"
        )
    if fork.parent.resolve() != Path(parent).resolve():
        raise UnknownGraderRubricPin(
            f"{fork_path} is a fork of {fork.parent.name}, but this pack's manifest resolves to {Path(parent).name}"
        )
    return fork


def resolve_grader_rubric(pack_path: Path | str, *, fork: Path | str | None = None) -> Path:
    """Pick the grader rubric FILE a pack's own manifest pins (OI-455 (b) / R-109-17).

    ``pack_path`` is the ``--pack`` items.jsonl; its sibling ``manifest.json`` (same directory)
    carries ``rubric_grader_sha`` — the pin ``build_pack.py`` writes — and this function's job is
    to HONOUR that pin, never to infer a rubric from the pack's name, path or language.

    * **No sibling manifest.json** (a bare test fixture, or a hand-built pack with none): falls
      back to :data:`RUBRIC_PATH`, the en/ru/de/es default — UNCHANGED from the behaviour before
      this function existed (every existing caller that never pointed at a real pack directory
      keeps grading under the same rubric it always did).
    * **A sibling manifest.json with no `rubric_grader_sha` key**: same fallback (an older or
      report-only pack that never pinned one).
    * **A sibling manifest.json whose `rubric_grader_sha` matches a KNOWN rubric file's own sha**
      (today: the default rubric or the zh fork, `_known_grader_rubrics()`): returns that file.
    * **A pin matching NEITHER known file**: REFUSES (:class:`UnknownGraderRubricPin`) rather than
      silently falling back to the default — a stale or hand-edited pin must not silently grade a
      pack under the wrong prompt.
    * **``fork``** (R-132-4): a registered :data:`RUBRIC_FORKS` file whose PARENT is the rubric the manifest
      resolves to is returned instead (:func:`resolve_rubric_fork` refuses anything else). The manifest is frozen;
      the fork is the operator's explicit, registered choice, and its own sha travels in every carrier.
    """
    parent = _manifest_rubric(pack_path)
    if fork is None:
        return parent
    return resolve_rubric_fork(fork, parent).path


def _manifest_rubric(pack_path: Path | str) -> Path:
    manifest_path = Path(pack_path).parent / "manifest.json"
    if not manifest_path.exists():
        return RUBRIC_PATH
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pinned_sha = manifest.get("rubric_grader_sha")
    if pinned_sha is None:
        return RUBRIC_PATH
    registry = _known_grader_rubrics()
    try:
        return registry[pinned_sha]
    except KeyError:
        raise UnknownGraderRubricPin(
            f"{manifest_path} pins rubric_grader_sha {pinned_sha!r}, which matches none of the "
            f"known grader rubrics ({sorted(registry)}) — a stale pin or an unregistered fork"
        ) from None


def shard_nonce() -> str:
    """A fresh per-run mint NONCE, recorded in the registry and in no shard.

    A NAMESPACE with defence in depth, not a cryptographic seal (the OI-341 wording, and the
    lesson: a nonce derived from a committed seed is recomputable from the worktree alone).
    """
    return secrets.token_hex(16)


def mint_grading_id(unit_id: str, *, salt: str = "", tag: str = "") -> str:
    digest = hashlib.sha256(f"{unit_id}\x1f{tag}\x1f{salt}".encode()).hexdigest()
    return f"gr-{digest[:16]}"


def _evidence_view(item: SurgeItem) -> list[dict[str, Any]]:
    """The item's AUTHORED evidence — the ground for criterion (c) completeness."""
    return [
        {"quote": e.quote, "doc_language": e.doc_language, "source_type": e.source_type}
        for e in item.evidence
    ]


def _cited_view(record: SurgeAnswerRecord) -> list[dict[str, Any]]:
    """The text of the chunks the ANSWER actually cited — the ground for criterion (b).

    Controller ruling on review finding 7: hallucination is judged against what the answer cited,
    not against what the author happened to pick, or else an answer correctly supported by a
    sibling paragraph reads as a hallucination and the criterion moves with pack authorship
    rather than with the system. A PAGE cite ships the rendered markdown of the synthesis page it
    resolved to (OI-399, owner ruling session 84) — the system's own projection of its claims, to
    be graded exactly as a chunk; ``text`` is null only when the run-time page read did not
    resolve, and ``page_text_truncated`` declares a page cut at the driver's length cap.

    ⚠ OI-532: this is the ``shipped`` view — despite the wording above, ``record.citations`` is every block the answer
    was OFFERED (post-fit), not the ones it cited, and a claim row ships as its HOLDING chunk. It is kept unchanged as
    ``--cited-view shipped``; the default is :func:`_answer_cited_view`.
    """
    return [_block_view(cite) for cite in record.citations]


def _block_view(cite: CapturedCitation) -> dict[str, Any]:
    """One chunk / page entry of the grader view (a claim row here is its holding chunk — the shipped view's rule)."""
    if cite.kind == "page":
        # Review MINOR 5: the page markdown carries the renderer's own footer
        # `_Generated by synth-v6 · N contributing claims …` (synth/render.py). That string is
        # a CODE CONSTANT, identical across arms and carrying no run, arm, date or model
        # identity — it is not a tell, and rubric §3 rule 1 already tells the grader to ignore
        # a named system.
        return {
            "cite_id": cite.cite_id,
            "kind": "page",
            "text": cite.page_text,
            "page_text_truncated": bool(cite.page_text_truncated),
        }
    return {
        "cite_id": cite.cite_id,
        "kind": "chunk",
        "visual": bool(cite.visual),
        "text": cite.chunk_text,
    }


#: The grader views ``build_units`` can build (OI-532). ``answer`` is the default and the FIX: only the blocks the
#: answer's own markers reference, a claim row shown as its own quote + rendered label. ``shipped`` is the
#: pre-OI-532 instrument (every block the answer was OFFERED, a row as its holding chunk) — kept, selectable by
#: ``--cited-view shipped``, so a frozen reading graded under it re-derives byte-for-byte (its registry carries no
#: ``cited_view`` key, exactly as before).
CITED_VIEWS = ("answer", "shipped")
DEFAULT_CITED_VIEW = "answer"

#: The marker shapes the answer view reads. ``[n]`` is the shared parser's (``cited_marker_ids``); the list
#: ``[1, 2]``, range ``[3-4]`` and padded ``[ 5 ]`` shapes are the three bracket forms that parser does NOT read
#: (``km.evalx.adapters_live_task._UNPARSED_MARKER_RES`` rows 1-3, OI-487 E8). They are citations the answer MADE, so
#: dropping their blocks would grade a parser gap as a hallucination. Full-width and footnote forms stay unread.
_LIST_MARKER = re.compile(r"\[\s*(\d+\s*(?:[,;]\s*\d+\s*)+)\]")
_RANGE_MARKER = re.compile(r"\[\s*(\d+)\s*[-–]\s*(\d+)\s*\]")
_PADDED_MARKER = re.compile(r"\[\s+(\d+)\s*\]|\[\s*(\d+)\s+\]")
#: A range wider than this is a runaway, not a citation list: only its two endpoints count.
MAX_RANGE_EXPANSION = 20


def answer_cited_ids(text: str) -> list[int]:
    """Distinct cite ids the answer TEXT references, ascending (see the marker shapes above).

    Known parser limit (L532 Fable r1 NIT-1): a bracketed number that is NOT a citation ("[3]" inside a quoted passage,
    a "[2020-2024]" range) is read as one. The view intersects with the CAPTURED cite ids, so it over-matches only when
    such a number COINCIDES with a shipped block's id — 0 occurrences over 2,975 frozen answers (s84/s85/s86, the
    review's marker census); the production post-check reads ``[n]`` with the same regex."""
    from km.evalx.adapters_live_task import cited_marker_ids

    ids = set(cited_marker_ids(text))
    for m in _LIST_MARKER.finditer(text):
        ids.update(int(x) for x in re.split(r"[,;]", m.group(1)))
    for m in _RANGE_MARKER.finditer(text):
        lo, hi = sorted((int(m.group(1)), int(m.group(2))))
        ids.update(range(lo, hi + 1) if hi - lo <= MAX_RANGE_EXPANSION else (lo, hi))
    for m in _PADDED_MARKER.finditer(text):
        ids.add(int(m.group(1) or m.group(2)))
    return sorted(ids)


class RowCiteWithoutLabel(RuntimeError):
    """A CITED claim row whose rendered label / quote was not captured (a pre-OI-532 log), or whose captured quote
    does not hash to the run-time ``claim_quote_sha256``. The answer view would have to fall back to the holding
    chunk — the exact defect it exists to remove — so it refuses; ``--cited-view shipped`` re-derives such a log under
    the instrument it was graded with."""


def _row_view(unit_id: str, cite: CapturedCitation) -> dict[str, Any]:
    """A cited claim row AS THE COMPOSER SAW IT: ``text`` = its verbatim quote (the row's grounding — the support the
    pinned rubric's ``cited`` text means), ``row`` = its rendered label (entity / attribute / value). Kind ``chunk``:
    the pinned rubric knows chunk and page cites only, and a row is raw-document text plus a label."""
    from surge.citecheck import sha256_text

    if cite.claim_row_quote is None or cite.claim_row_value is None:
        raise RowCiteWithoutLabel(
            f"{unit_id}: cited claim row [{cite.cite_id}] carries no captured label/quote — the record predates "
            "the OI-532 row capture. Re-drive the leg, or re-derive its frozen reading with --cited-view shipped."
        )
    if (
        cite.claim_quote_sha256 is not None
        and sha256_text(cite.claim_row_quote) != cite.claim_quote_sha256
    ):
        raise RowCiteWithoutLabel(
            f"{unit_id}: cited claim row [{cite.cite_id}]'s captured quote does not match its claim_quote_sha256"
        )
    return {
        "cite_id": cite.cite_id,
        "kind": "chunk",
        "visual": bool(cite.visual),
        "text": cite.claim_row_quote,
        "row": {
            "entity": cite.claim_row_entity,
            "attribute": cite.claim_row_attribute,
            "value": cite.claim_row_value,
        },
    }


def _answer_cited_view(
    unit_id: str, record: SurgeAnswerRecord, answer_text: str
) -> list[dict[str, Any]]:
    """OI-532: the blocks THE ANSWER ITSELF cited — the pinned rubric's own definition of ``cited``
    (``rubric-grader.md`` §3 rule 4, sha ``b84d4f0a…`` unchanged). ``answer_text`` is the text the grader is shown
    (``answer_body``), so the view and the answer agree marker for marker. A marker naming no captured block adds
    nothing (citecheck's ``unresolved_refs`` names it). Chunk and page entries are exactly the shipped view's."""
    wanted = set(answer_cited_ids(answer_text))
    return [
        _row_view(unit_id, cite) if cite.kind == "claim_row" else _block_view(cite)
        for cite in record.citations
        if cite.cite_id in wanted
    ]


def _citecheck_view(check: CiteCheck | None) -> dict[str, Any]:
    if check is None:
        return {}
    dumped = check.model_dump()
    return {k: dumped[k] for k in CITECHECK_FIELDS if k in dumped}


class PageCiteWithoutIdentity(RuntimeError):
    """A LIVE run's page cite carrying no ``page_id`` — the record predates the OI-399 page-text
    capture, and grading it would describe it to the grader WRONGLY.

    Review MAJOR 1. Before OI-399 the driver captured a page cite as identity-free, so every such
    cite loads today with ``page_text = None``; ``_cited_view`` then ships ``text: null``, which
    rubric §3 rule 4 now defines as "did not resolve at run time and is no support". For the five
    pilot legs (163 page cites each) that is false — they resolved, the driver of the day simply
    did not read them. The repair is to RE-DRIVE the leg, never to re-grade the old log, so this
    is a refusal rather than a warning.

    A ``--replay`` log is NOT refused: a replay leg substitutes recorded answers, opens no
    database and reads no page, so an absent page identity there is the replayed log's own
    property and not a claim about a run that happened (the E1 fixture's ``surge-0007`` carries
    exactly one such page cite, and the dry-run must keep running). Liveness is read from the raw
    log's HEADER — ``replay is None`` — never guessed from the records.

    Scope is the run's OWN records. A planted CANARY's cites come from the frozen source run named
    by ``--canary-raw`` and carry that run's provenance; they are not this run's reading.
    """


class CanaryWithoutCheck(RuntimeError):
    """A canary with no frozen citecheck block would be the ONE unit in the shard with an empty
    one — a tell that defeats the canary. Refused rather than planted (review finding 6)."""


def _refuse_pre_capture_page_cites(unit_id: str, record: SurgeAnswerRecord) -> None:
    """Review MAJOR 1 — see :class:`PageCiteWithoutIdentity`."""
    blind = [c.cite_id for c in record.citations if c.kind == "page" and c.page_id is None]
    if blind:
        raise PageCiteWithoutIdentity(
            f"{unit_id}: page cite(s) {blind} carry no page_id — this record predates the "
            "page-text capture (OI-399), so the grader would be told a page that DID resolve is "
            "unresolved and no support. Re-drive the leg; do not re-grade it. (A --replay log is "
            "exempt: liveness is read from the raw header's `replay`.)"
        )


def build_units(
    items: dict[str, SurgeItem],
    records: dict[str, SurgeAnswerRecord],
    checks: dict[str, CiteCheck],
    *,
    nonce: str,
    live: bool,
    canaries: list[CanaryTriple] | None = None,
    canary_checks: dict[str, CiteCheck] | None = None,
    canary_records: dict[str, SurgeAnswerRecord] | None = None,
    nonces: list[str] | None = None,
    grader_model: str | None = None,
    rubric_path: Path | str = RUBRIC_PATH,
    cited_view: str = DEFAULT_CITED_VIEW,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Grading units + the registry. Items with an ERROR record are not gradable and are skipped
    (they are counted by the driver's ``LegSummary`` as holes, never graded as bad answers).

    ``rubric_path`` (OI-455 (b) / R-109-17) is the grader rubric FILE this run's registry pins —
    defaults to :data:`RUBRIC_PATH` (the en/ru/de/es rubric), UNCHANGED from before this parameter
    existed. ``main()`` resolves it PER PACK via :func:`resolve_grader_rubric` before calling here;
    a direct caller (a test, a script) that wants a different rubric passes it explicitly instead
    of relying on a name or a path guess.

    ``live`` is REQUIRED and is the raw log's header reading (``replay is None``), not a guess: on
    a live run a page cite with no ``page_id`` predates the OI-399 capture and raises
    :class:`PageCiteWithoutIdentity`. It is required rather than defaulted for the ``shard``
    lesson (E10 minor 8) — a caller that omits it would silently get one posture or the other.

    **Replicas** (step-4 plan §2 lane B item 4). ``nonces`` carries ONE nonce per replica: every
    unit is planted once under each, so the same answer reaches N lanes under N unlinkable ids
    and the spread between those N reads IS the grader-noise floor. ``nonces=None`` (or a single
    nonce) is the single-read posture and is byte-identical to the call that predates the option:
    no ``replica`` key on a registry entry, no ``replicas``/``nonces`` keys on the registry.

    ``cited_view`` (OI-532) picks the grader's ``cited`` ground: ``"answer"`` (default — the blocks the answer's own
    markers cite, a claim row as its quote + rendered label; registry stamped ``cited_view: "answer"``) or
    ``"shipped"`` (the pre-OI-532 view — every offered block; registry byte-identical to the pre-lane call, no
    ``cited_view`` key). Anything else is a ``ValueError``.
    """
    # Session 112 lane L-COV: the grader grades the COMPOSER's answer; the code-appended coverage line (present iff
    # post_check carries "coverage") is stripped so its input stays the pre-flip instrument's.
    from km.retrieval.coverage import answer_body

    if cited_view not in CITED_VIEWS:
        raise ValueError(f"cited_view must be one of {CITED_VIEWS}, got {cited_view!r}")

    def view_of(unit_id: str, record: SurgeAnswerRecord, shown_answer: str) -> list[dict[str, Any]]:
        if cited_view == "shipped":
            return _cited_view(record)
        return _answer_cited_view(unit_id, record, shown_answer)

    all_nonces = list(nonces) if nonces else [nonce]
    replicated = len(all_nonces) > 1
    units: list[dict[str, Any]] = []
    registry: dict[str, Any] = {
        "nonce": all_nonces[0],
        "rubric_sha256": grader_rubric_sha(rubric_path),
        "units": {},
        "canaries": {},
        "skipped_error_records": [],
    }
    if replicated:
        registry["replicas"] = len(all_nonces)
        registry["nonces"] = all_nonces
    if cited_view != "shipped":
        # OI-532: the grader VIEW is part of the instrument (grade_fold carries it into the grades header and
        # `score.refuse_cited_view_drift` refuses a pairing across views). Absent = the pre-OI-532 shipped view.
        registry["cited_view"] = cited_view
    if grader_model is not None:
        # Owner ruling 3 (session 85): grader identity travels with the grades, so `grade_fold`
        # can stamp the `grades.jsonl` header and `score` can refuse a pairing across two readers.
        registry["grader_model"] = grader_model
    for unit_id, record in sorted(records.items()):
        item = items.get(unit_id)
        if item is None:
            continue
        if record.error is not None or record.markdown is None:
            registry["skipped_error_records"].append(unit_id)
            continue
        if live:
            _refuse_pre_capture_page_cites(unit_id, record)
        shown = answer_body(record.markdown, record.post_check)
        cited = view_of(unit_id, record, shown)
        for replica, salt in enumerate(all_nonces):
            gid = mint_grading_id(unit_id, salt=salt)
            units.append(
                {
                    "grading_id": gid,
                    "question": item.question,
                    "language": item.language,
                    "answerable": item.answerable,
                    "unanswerable_kind": item.unanswerable_kind,
                    "expected_answer": item.expected_answer,
                    "expected_facts": list(item.expected_facts),
                    "evidence": _evidence_view(item),
                    "cited": copy.deepcopy(cited),
                    "answer": shown,
                    "citecheck": _citecheck_view(checks.get(unit_id)),
                }
            )
            registry["units"][gid] = {
                "unit_id": unit_id,
                "answerable": item.answerable,
                "canary": False,
                "language": item.language,
                "language_method": (
                    checks[unit_id].answer_language.method if unit_id in checks else "unmeasurable"
                ),
                **({"replica": replica} if replicated else {}),
            }

    planted = 0
    canary_units = 0
    for triple in canaries or []:
        item = items.get(triple.item_id)
        if item is None:
            LOG.warning("canary %s names an item outside the pack — skipped", triple.item_id)
            continue
        frozen = (canary_checks or {}).get(triple.item_id)
        frozen_record = (canary_records or {}).get(triple.item_id)
        if frozen is None or frozen_record is None:
            raise CanaryWithoutCheck(
                f"canary {triple.item_id} (run {triple.source_run_id}) has no frozen citecheck "
                "block and cited texts: every ordinary unit ships both, so an empty block would "
                "mark the canary out in its own shard. Pass --canary-raw and --canary-citecheck "
                "naming the run the canary answer was frozen FROM."
            )
        canary_shown = answer_body(triple.answer_markdown, frozen_record.post_check)
        canary_cited = view_of(triple.item_id, frozen_record, canary_shown)
        for replica, salt in enumerate(all_nonces):
            gid = mint_grading_id(triple.item_id, salt=salt, tag="canary")
            units.append(
                {
                    "grading_id": gid,
                    "question": item.question,
                    "language": item.language,
                    "answerable": item.answerable,
                    "unanswerable_kind": item.unanswerable_kind,
                    "expected_answer": item.expected_answer,
                    "expected_facts": list(item.expected_facts),
                    "evidence": _evidence_view(item),
                    "cited": copy.deepcopy(canary_cited),
                    "answer": canary_shown,
                    "citecheck": _citecheck_view(frozen),
                }
            )
            registry["units"][gid] = {
                "unit_id": triple.item_id,
                "answerable": item.answerable,
                "canary": True,
                "language": item.language,
                "language_method": frozen.answer_language.method,
                **({"replica": replica} if replicated else {}),
            }
            registry["canaries"][gid] = {
                "item_id": triple.item_id,
                "source_run_id": triple.source_run_id,
                "owner_grades": dict(triple.owner_grades),
                "graded_utc": triple.graded_utc,
            }
            canary_units += 1
        planted += 1
    if not canaries:
        LOG.info("no canary file: planting is a no-op (the W8-1 state — no live answers exist yet)")
    # NOTE-1 (review fold): `canaries_planted` counts canary ITEMS, so a replicated registry does
    # not silently read 3x; `canary_units` counts the units those items were planted as. They are
    # equal under --replicas 1, which is what keeps the single-read registry byte-identical.
    registry["canaries_planted"] = planted
    registry["canary_units"] = canary_units
    registry["items_sent"] = len(units)
    return units, registry


class CanaryTwinInOneLane(RuntimeError):
    """A canary and the run's OWN fresh answer to the same item cannot be graded by one lane.

    E10 finding 8: the two units carry an identical ``question``, and under greedy decoding
    possibly an identical ``answer``. Rubric rule 2 ("never compare two items") is then broken by
    the shard's own construction, and the duplicate is a tell that defeats the canary. With one
    lane there is nowhere to put the twin, so this is a refusal rather than a re-shuffle.
    """


class ReplicasInOneLane(RuntimeError):
    """Two REPLICAS of one unit cannot be graded by one lane (step-4 plan §2 lane B item 4).

    The replicas exist to be N INDEPENDENT reads of the same answer; two of them in one lane are
    one read of a duplicated unit, which also breaks rubric rule 2 ("never compare two items")
    by the shard's own construction. Raised when the lane count cannot separate them — grade with
    at least as many lanes as there are units for one item (replicas, plus the canary's).
    """


def shard(
    units: list[dict[str, Any]],
    lanes: int,
    *,
    seed: int,
    unit_index: dict[str, dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    """Seeded shuffle, then round-robin — so no lane becomes "the RU lane" or "the canary lane".

    ``unit_index`` is the registry's ``units`` map (``grading_id -> {unit_id, canary}``) and is
    REQUIRED (E10 minor 8): it used to default to ``None``, and a caller that omitted it got
    plain round-robin back — E10 finding 8's separation silently lost, with no refusal and no
    log line. An EMPTY index is still the round-robin placement, but now only a caller that
    passes ``{}`` gets it, and that is a statement rather than an omission.

    A CANARY is never placed in a bucket that already holds — or will hold — the run's own fresh
    unit for the same item: the canary is moved to the first bucket carrying no twin. With
    ``lanes == 1`` and a planted canary there is no such bucket and the call REFUSES, naming the
    item.
    """
    if lanes < 1:
        raise ValueError("lanes must be >= 1")
    ordered = list(units)
    random.Random(f"surge-shard|{seed}").shuffle(ordered)
    index = unit_index

    def meta(unit: dict[str, Any]) -> tuple[str, bool]:
        entry = index.get(str(unit.get("grading_id")), {})
        return str(entry.get("unit_id", "")), bool(entry.get("canary"))

    buckets: list[list[dict[str, Any]]] = [[] for _ in range(lanes)]
    # ordinary units first, so every canary sees the final placement of its twin
    ordinary = [u for u in ordered if not meta(u)[1]]
    canaries = [u for u in ordered if meta(u)[1]]
    twin_lanes: dict[str, set[int]] = {}
    for i, unit in enumerate(ordinary):
        item_id = meta(unit)[0]
        # An EMPTY index names no item, so there is no replica to separate (E10 minor 8's
        # explicit "{}" caller) — such a shard is plain round-robin, as it was before replicas.
        occupied = twin_lanes.get(item_id, set()) if item_id else set()
        preferred = i % lanes
        # With one unit per item this IS plain round-robin (`occupied` is always empty), so a
        # single-replica shard is byte-identical to the placement that predates replicas.
        lane = next(
            (
                (preferred + step) % lanes
                for step in range(lanes)
                if (preferred + step) % lanes not in occupied
            ),
            None,
        )
        if lane is None:
            raise ReplicasInOneLane(
                f"the replicas of {item_id!r} cannot be separated at --lanes {lanes}: every lane "
                "already grades that unit once. Grade with at least as many lanes as replicas."
            )
        buckets[lane].append(unit)
        if item_id:
            twin_lanes.setdefault(item_id, set()).add(lane)
    if not canaries:
        return buckets
    start = len(ordinary)
    for offset, unit in enumerate(canaries):
        item_id, _ = meta(unit)
        occupied = twin_lanes.get(item_id, set())
        preferred = (start + offset) % lanes
        lane = next(
            (
                (preferred + step) % lanes
                for step in range(lanes)
                if (preferred + step) % lanes not in occupied
            ),
            None,
        )
        if lane is None:
            raise CanaryTwinInOneLane(
                f"canary for {item_id!r} cannot be separated from the run's own fresh answer to "
                f"the same item at --lanes {lanes}: both units carry an identical question and "
                "would be graded side by side. Grade with >= 2 lanes, or drop the canary."
            )
        buckets[lane].append(unit)
        twin_lanes.setdefault(item_id, set()).add(lane)
    return buckets


def write_shards(buckets: list[list[dict[str, Any]]], out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for i, bucket in enumerate(buckets, 1):
        path = out_dir / f"grade-shard-{i:02d}.jsonl"
        write_jsonl(path, [{k: u.get(k) for k in UNIT_FIELDS} for u in bucket])
        paths.append(path)
    return paths


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.grade_prep",
        description="Build blind, nonce-keyed grading shards from a frozen run.",
    )
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument("--raw", required=True, type=Path)
    ap.add_argument("--citecheck", required=True, type=Path)
    ap.add_argument("--lanes", type=int, default=1)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument("--registry", required=True, type=Path)
    ap.add_argument("--canaries", type=Path, default=None)
    ap.add_argument(
        "--grader-model",
        default=None,
        help="the grader this run's lanes are read by (e.g. claude-opus-5). Recorded in the "
        "registry and, by grade_fold, in the grades.jsonl header; `score` refuses a pairing "
        "across two different ones (owner ruling 3, session 85). Self-attested: nothing here "
        "can check which model actually read a shard.",
    )
    ap.add_argument(
        "--replicas",
        type=int,
        default=1,
        help="plant every unit N times, under N different nonces, in N different lanes. The "
        "spread between the N reads is the grader-noise floor (grade_fold writes it). 1 is the "
        "single-read posture and is byte-identical to the call that predates this option.",
    )
    ap.add_argument(
        "--canary-raw",
        type=Path,
        default=None,
        help="raw.jsonl of the run the canary answers were FROZEN from, RE-KEYED to THIS pack's "
        "item ids; its stored citations become the canary unit's `cited` texts. The supported "
        "path is the committed pair eval/real/gold/surge/canary-source/canary-raw.jsonl, "
        "regenerated deterministically by scripts/w8-2/w8-2-09b-canary-source-rekey.py. Passing "
        "the pilot run's own files instead REFUSES with CanaryWithoutCheck: the triples carry "
        "1.0.0-full ids and the pilot run carries 0.3.0-pilot ids (OI-406)",
    )
    ap.add_argument(
        "--canary-citecheck",
        type=Path,
        default=None,
        help="citecheck.jsonl of the run the canary answers were FROZEN from, RE-KEYED to THIS "
        "pack's item ids; a canary unit ships that block so it is not the one row in the shard "
        "with an empty one. Its companion is --canary-raw and BOTH are required with --canaries; "
        "the committed pair is eval/real/gold/surge/canary-source/ (OI-406)",
    )
    ap.add_argument(
        "--nonce",
        default=None,
        help="PIN the mint nonce instead of drawing a fresh one. Only for the E1 dry-run and "
        "the unit fixtures, whose hand-written grader output has to carry stable ids; a real "
        "run always draws a fresh secrets.token_hex(16).",
    )
    ap.add_argument(
        "--cited-view",
        choices=CITED_VIEWS,
        default=DEFAULT_CITED_VIEW,
        help="the grader's `cited` ground (OI-532). `answer` (default): the blocks the answer's own markers cite, a "
        "claim row as its own quote + rendered label — the pinned rubric's definition. `shipped`: the pre-OI-532 "
        "view (every block the answer was offered, a row as its holding chunk), kept ONLY to re-derive a frozen "
        "reading graded under it; its registry is byte-identical to the pre-OI-532 one.",
    )
    ap.add_argument(
        "--rubric-fork",
        type=Path,
        default=None,
        help="grade under a REGISTERED fork of the rubric the pack's manifest pins (RUBRIC_FORKS; R-132-4: "
        "eval/packs/surge/rubric-grader-r1324.md for the EN pack, rubric-grader-zh-r1324.md for zh). The registry's "
        "rubric_sha256 is the fork's; an unregistered, edited or wrong-parent fork REFUSES (rc 6).",
    )
    ap.add_argument(
        "--amendment",
        type=Path,
        default=None,
        help="a registered re-anchor amendment of the pack (R-132-3, surge.amendment): only the items it keeps are "
        "graded, and the registry records its sha256 as pack_amendment. REFUSED (rc 6) when it was written for "
        "another pack.",
    )
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

    from surge.amendment import load_chain_items

    try:
        chain = load_chain_items(args.pack, args.amendment)
    except (OSError, ValueError) as exc:
        print(f"REFUSED: amendment: {exc}", file=sys.stderr)
        return 6
    items = {item.id: item for item in chain.items}
    try:
        rubric_path = resolve_grader_rubric(args.pack, fork=args.rubric_fork)
    except UnknownGraderRubricPin as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 6
    records = {r.unit_id: r for r in load_records(args.raw)}
    # Review MAJOR 1: a LIVE leg is one whose header declares no `--replay` substitution. Read
    # from the log, never inferred from the records — an absent `replay` key reads LIVE, which is
    # the safe side: a pre-OI-399 log written before the key existed is exactly what is refused.
    live = raw_header(args.raw).get("replay") is None
    checks = {r["unit_id"]: CiteCheck.model_validate(r) for r in read_jsonl(args.citecheck)}
    canaries: list[CanaryTriple] | None = None
    if args.canaries is not None and args.canaries.exists():
        canaries = [CanaryTriple.model_validate(r) for r in read_jsonl(args.canaries)]
    elif args.canaries is not None:
        LOG.info("canary file %s absent — planting is a no-op", args.canaries)

    canary_checks: dict[str, CiteCheck] | None = None
    if args.canary_citecheck is not None and args.canary_citecheck.exists():
        canary_checks = {
            r["unit_id"]: CiteCheck.model_validate(r) for r in read_jsonl(args.canary_citecheck)
        }
    canary_records: dict[str, SurgeAnswerRecord] | None = None
    if args.canary_raw is not None and args.canary_raw.exists():
        canary_records = {r.unit_id: r for r in load_records(args.canary_raw)}

    if args.replicas < 1:
        print("REFUSED: --replicas must be >= 1", file=sys.stderr)
        return 6
    if args.replicas > 1 and args.nonce:
        # a pinned nonce is one nonce; replicas need N unlinkable ones
        print(
            "REFUSED: --nonce pins ONE nonce and --replicas needs one per replica", file=sys.stderr
        )
        return 6
    nonce = args.nonce or shard_nonce()
    nonces = [nonce] + [shard_nonce() for _ in range(args.replicas - 1)]
    try:
        units, registry = build_units(
            items,
            records,
            checks,
            nonce=nonce,
            live=live,
            canaries=canaries,
            canary_checks=canary_checks,
            canary_records=canary_records,
            nonces=nonces,
            grader_model=args.grader_model,
            rubric_path=rubric_path,
            cited_view=args.cited_view,
        )
    except (CanaryWithoutCheck, PageCiteWithoutIdentity, RowCiteWithoutLabel) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 6
    try:
        buckets = shard(units, args.lanes, seed=args.seed, unit_index=registry["units"])
    except (CanaryTwinInOneLane, ReplicasInOneLane) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 6
    paths = write_shards(buckets, args.out_dir)
    registry["shards"] = [str(p) for p in paths]
    registry["seed"] = args.seed
    # Both stamps are written ONLY when the option was given, so a call without them is byte-identical to before.
    if args.rubric_fork is not None:
        fork = RUBRIC_FORKS[next(p for p in RUBRIC_FORKS if p.resolve() == rubric_path.resolve())]
        registry["rubric_fork"] = {
            "path": str(args.rubric_fork),
            "ruling": fork.ruling,
            "parent_sha256": grader_rubric_sha(fork.parent),
        }
    if chain.amendment is not None:
        registry["pack_amendment"] = {
            **chain.amendment,
            "records_not_graded": sorted(set(records) & set(chain.excluded_items)),
        }
    args.registry.parent.mkdir(parents=True, exist_ok=True)
    args.registry.write_text(
        json.dumps(registry, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "items_sent": registry["items_sent"],
                "canaries_planted": registry["canaries_planted"],
                "cited_view": args.cited_view,
                "shards": len(paths),
                "replicas": args.replicas,
                "grader_model": args.grader_model,
                "rubric_sha256": registry["rubric_sha256"],
                "rubric_path": str(rubric_path),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
