"""OI-341 — the FOLD: silver judgment records → gold ``RelevanceJudgment`` rows.

This is the ONLY place a silver record's ``chunk_id`` becomes a gold ``doc`` string, and
getting that wrong reproduces E-final §G.10 exactly — except that, with the R2 loader/adapter
riders landed, it would now read as a clean SKIP, which is WORSE than a loud zero. The
identity is PINNED by the plan §2.1.1 and pre-registered in ``PREREG-oi341.md`` §2:

===============  ============================================================
field            derivation
===============  ============================================================
``doc``          the corpus-manifest ``path`` (an ABSOLUTE path for most of this
                 corpus): ``chunks.doc_id`` → ``documents.sha256`` →
                 ``manifest.files[].sha256`` → that entry's ``path``. Never a
                 relative name, never a sha, never a filename — the live adapter
                 emits exactly this key for a real-corpus chunk
                 (``sha_to_gold[r.sha256]``).
``char_start``   ``chunks.char_start`` + the offset of ``quote`` INSIDE the chunk
                 text. ``chunks.char_start`` already indexes the canonical text
                 (``/srv/km/derived/canon/<sha256>.txt``).
``char_end``     ``char_start + len(quote)``.
``quote``        the SOURCE-verbatim span — it is what R2's verify-at-offsets reads. The
                 rater's quote is located by ``oi341_quote_match`` (exact, or exact up to
                 whitespace CODEPOINTS and run length only — session 133 lane QWS); on an
                 exact match it is carried through byte for byte, otherwise the chunk's
                 own characters at the located span are written (counted in the census as
                 ``quote_ws_canon``), never the rater's spelling.
``grade``        pass-1's grade (pass 2 may only DROP, never re-grade).
===============  ============================================================

A chunk whose document has no manifest ``sha256`` row (the two ``eml_attachment_children``,
671 ingested = 669 manifest files + 2) cannot be a judgment: the sha frame cannot name it and
the adapter emits ``unmapped:<doc_id>``. Such records are DROPPED with reason
``no_manifest_row`` and counted — the fold never invents a ``doc`` string.

Pure: no database, no model calls. The caller supplies the chunk rows (read bounded and
READ ONLY under OI-201) and the manifest index.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oi341_quote_match import count_quote, locate_quote  # noqa: E402
from oi341_subject_draw import PAIR_DOC_LANGUAGE  # noqa: E402

__all__ = [
    "PAIR_DOC_LANGUAGE",
    "CanaryLane",
    "ChunkRow",
    "FoldOutcome",
    "RestrictionOutcome",
    "expand_need_groups",
    "fold_judgments",
    "fold_passes",
    "judgment_from_silver",
    "lane_maps_from_registry",
    "merge_canary_registries",
    "pool_pairs",
    "restrict_inputs",
]

#: Pass-2 / pass-3 verdict vocabulary (plan §2.2). Only ``OK`` keeps a label.
VERDICTS = ("OK", "LABEL_WRONG", "SPAN_UNREACHABLE", "OTHER")

#: Document-language values that cannot decide a pair (OI-385, Fable r1 finding 4). They are
#: NOT off-pair — "the labeller could not say" and "it says the other language" are different
#: facts, and folding them together hides how big the class is: the frozen OI-341 pool carries
#: 567 ``und`` + 142 ``mixed`` candidates. They get their own drop reason and counter so the
#: W8-2 step-5 PREREG can RULE on them with the number in front of it, instead of inheriting
#: this module's default. ⚠ The rule itself (drop / keep / re-label) is NOT settled here.
UNLABELLED_DOC_LANGUAGES = (None, "", "und", "mixed")


@dataclass(frozen=True)
class ChunkRow:
    """The chunk facts the fold needs, as read from ``km.chunks`` / ``km.documents``."""

    chunk_id: str
    sha256: str
    char_start: int
    text: str
    #: ``chunks.kind`` — ``visual`` switches the judgment to the CHUNK frame (M1).
    kind: str = "text"
    #: ``chunks.char_end`` — a chunk-frame judgment records the chunk's own extent.
    char_end: int | None = None
    #: ``chunks.language`` as frozen in the POOL. RECORDED, but NOT the pair authority
    #: (Fable r1 finding 4): it is the key the OI-385 spot-check measured on (43 of 244),
    #: so it is kept for the W8-2 step-5 comparison.
    language: str | None = None
    #: ``documents.language`` as frozen in the POOL — **the pair authority** (OI-385).
    #: ``PAIR_DOC_LANGUAGE`` is what the DRAW selects DOCUMENTS by
    #: (``oi341_subject_draw.draw_pair``: ``d.get("language") == doc_language``), so the
    #: fold must filter by the same field or it filters by a different predicate than the
    #: one that defines the stratum. ``None``/``und``/``mixed`` = unusable, and that is a
    #: SEPARATE outcome from off-pair (see :data:`UNLABELLED_DOC_LANGUAGES`).
    doc_language: str | None = None


@dataclass
class FoldOutcome:
    """Folded judgments plus the drop census — both are reported, never swallowed."""

    judgments: list[dict[str, Any]] = field(default_factory=list)
    drops: list[dict[str, Any]] = field(default_factory=list)
    #: grade 0/1 records — graded, kept in the silver, deliberately not gold judgments
    not_relevant: int = 0
    #: quote occurring more than once inside its own chunk (first occurrence taken)
    ambiguous_in_chunk: int = 0
    #: relevant records whose DOCUMENT language the pool could not decide (OI-385). Counted
    #: SEPARATELY from the off-pair drops so the step-5 PREREG can rule on the class.
    unlabelled_language: int = 0
    #: OI-502 keep-off-pair mode ONLY (``None`` otherwise, so the default census is unchanged):
    #: judgments KEPT that a pair-only reading excludes, by the reason the default fold would
    #: have dropped them.
    pair_reading_excludes: dict[str, int] | None = None
    #: session 133 lane QWS: kept judgments whose rater quote matched ONLY up to whitespace codepoints (the
    #: judgment carries the chunk's own span). Emitted in the census only when non-zero, so every earlier
    #: reading re-derives byte for byte.
    quote_ws_canon: int = 0

    def as_dict(self) -> dict[str, Any]:
        by_reason: dict[str, int] = {}
        for d in self.drops:
            by_reason[d["reason"]] = by_reason.get(d["reason"], 0) + 1
        out: dict[str, Any] = {
            "judgments": len(self.judgments),
            "not_relevant": self.not_relevant,
            "drops": len(self.drops),
            "drops_by_reason": by_reason,
            "quote_ambiguous_in_chunk": self.ambiguous_in_chunk,
            "unlabelled_chunk_language": self.unlabelled_language,
        }
        if self.pair_reading_excludes is not None:
            out["pair_reading_excludes"] = dict(sorted(self.pair_reading_excludes.items()))
        if self.quote_ws_canon:
            out["quote_ws_canon"] = self.quote_ws_canon
        return out


def judgment_from_silver(
    record: Mapping[str, Any],
    chunk: ChunkRow,
    sha_to_path: Mapping[str, str],
    *,
    expected_doc_language: str | None = None,
    keep_off_pair: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    """One silver record → one gold judgment dict, or ``(None, reason)``.

    Reasons, all pre-registered: ``no_manifest_row`` (the chunk's document has no
    ``files[]`` entry), ``quote_not_in_chunk`` (the prepass's substring assertion should
    have caught it; a fold must still refuse), ``quote_missing`` (a grade ≥ 2 record with
    no carrier), ``off_pair_language`` and ``unlabelled_chunk_language`` (OI-385).

    ``expected_doc_language`` is the ANSWERING-DOCUMENT language the query's ``pair``
    pins (``PAIR_DOC_LANGUAGE``). The draw seeds the pair from the seed DOCUMENT's
    language, but the fold used to admit every relevant chunk of the pool regardless —
    so a per-``pair`` row was a query-language row wearing a cross-language name (43 of
    244 non-visual judgments off-pair, two queries wholly off-pair).

    The predicate reads ``chunk.doc_language`` — the DRAW's own authority — never
    ``chunk.language`` (Fable r1 finding 4). A document the pool could not label
    (:data:`UNLABELLED_DOC_LANGUAGES`) is a THIRD outcome, ``unlabelled_chunk_language``,
    not an off-pair one: the two facts are different, and the step-5 PREREG has to rule on
    the unlabelled class separately. A VISUAL chunk is EXEMPT: the visual stratum has no
    document language (the draw does not select visual seeds by language) and a VLM
    transcription's language is the figure's, not the document's. ``None`` imposes no
    expectation — the pre-OI-385 behaviour, byte for byte.

    ``keep_off_pair`` (OI-502, PREREG-oi341x; PK PLAN rev 3 row 1 item 3): an off-pair or
    ``und``/``mixed`` judgment is KEPT instead of dropped (a ``None``/``''`` document language is
    still DROPPED, controller ruling r1), and EVERY returned judgment is stamped with
    ``chunk_language``, ``doc_language`` and ``chunk_kind`` — the scorer re-applies this same
    predicate at score time for the pair reading (``km.evalx.scoring.retrieval._on_pair``,
    parity pinned by test), and the cells read the full set. A kept judgment that a pair reading excludes carries the
    private key ``_pair_excluded`` (the reason), which :func:`fold_judgments` pops and counts.
    """
    path = sha_to_path.get(chunk.sha256)
    if path is None:
        return None, "no_manifest_row"
    grade = int(record["grade"])
    if grade < 2:
        # Only RELEVANT judgments (grade >= 2, the scorer's rule) enter the gold pack: a
        # canonical-frame judgment is VERIFIED at its offsets against its quote, and a
        # grade-0/1 record carries no quote by the rubric (§2.1). Emitting one would make
        # the pack unverifiable and would drag `gold_located_fraction` — the MEMBERSHIP
        # bar — down over records nothing scores. The full graded set (all four grades)
        # stays in `silver-final.jsonl`, which is what precision@k is computed against.
        return None, "not_relevant"
    # ⚠ ORDER (Fable r1 finding 6): the pair test sits AFTER the relevance return. OI-385's
    # number (43 of 244) is over RELEVANT judgments; testing first would file every grade-0/1
    # record on an off-pair chunk as a DROP, shifting `not_relevant` down by the same amount
    # and making the census incomparable to the measurement it exists to reproduce.
    pair_excluded: str | None = None
    if expected_doc_language is not None and chunk.kind != "visual":
        if chunk.doc_language in UNLABELLED_DOC_LANGUAGES:
            pair_excluded = "unlabelled_chunk_language"
        elif chunk.doc_language != expected_doc_language:
            pair_excluded = "off_pair_language"
    # Controller ruling (Fable r1 finding 1): on a chunk the pair test APPLIES to (non-visual,
    # a pair with an expectation), a document language the stamp cannot carry (None / '') is
    # DROPPED in keep mode too, with the default fold's reason — a None stamp would read as
    # "unstamped" at score time and be COUNTED. A VISUAL-kind chunk is exempt here and in the
    # scorer, so it may be kept with a None stamp (parity holds). und/mixed ARE kept (stamped;
    # the scorer excludes them from the pair reading, the cells read them).
    if pair_excluded is not None and (not keep_off_pair or not chunk.doc_language):
        return None, pair_excluded
    judgment, reason = _judgment_body(record, chunk, path, grade)
    if judgment is not None and "second_grade" in record:
        # PREREG-oi341x R3.9 A1 (session 133, lane RCB): the blind second grade rides beside the pass-1 grade, which is
        # never changed (Bar 1 reads ``grade``; the oi341x reader keeps the MIN). Absent = the old judgment, byte for byte.
        judgment["second_grade"] = record["second_grade"]
    if judgment is not None and keep_off_pair:
        judgment["chunk_language"] = chunk.language
        judgment["doc_language"] = chunk.doc_language
        # the scorer exempts visual-kind chunks from the pair test exactly as above
        judgment["chunk_kind"] = chunk.kind
        if pair_excluded is not None:
            judgment["_pair_excluded"] = pair_excluded
    return judgment, reason


def _judgment_body(
    record: Mapping[str, Any], chunk: ChunkRow, path: str, grade: int
) -> tuple[dict[str, Any] | None, str | None]:
    """The quote-carrying half of :func:`judgment_from_silver` (split out for OI-502; the quote is located by the
    shared ``oi341_quote_match`` matcher since session 133 lane QWS, so the fold agrees with the prepass)."""
    quote = record.get("quote") or ""
    if not quote:
        return None, "quote_missing"
    span = locate_quote(quote, chunk.text)
    if span is None:
        return None, "quote_not_in_chunk"
    # the SOURCE-verbatim span (== the rater's quote on an exact match; the chunk's own whitespace otherwise)
    offset, end, _mode = span
    quote = chunk.text[offset:end]
    if chunk.kind == "visual":
        # M1 (controller ruling, session 81): a visual chunk's text is the VLM TRANSCRIPTION and
        # does not occur in canon — canon carries the [[FIGURE …]] placeholder. Measured on the
        # committed draw: all 12 visual seeds fail `canon[start:end] == chunks.text` and the
        # transcription is nowhere in the canon file. So the judgment is identified by the CHUNK
        # (id + sha256 of its text at freeze time), verified by re-reading it, and its recorded
        # span is the chunk's OWN extent so the scorer's overlap rule still matches. Emitting a
        # canonical offset here would produce a judgment that fails validation for the whole pack
        # (or silently misses at scoring time) — the visual pair would be unmeasurable.
        if chunk.char_end is None:
            return None, "visual_chunk_extent_unknown"
        return {
            "doc": path,
            "char_start": chunk.char_start,
            "char_end": chunk.char_end,
            "grade": grade,
            "quote": quote,
            "frame": "chunk",
            "chunk_id": chunk.chunk_id,
            "chunk_kind": "visual",
            "chunk_text_sha256": hashlib.sha256(chunk.text.encode("utf-8")).hexdigest(),
        }, None
    start = chunk.char_start + offset
    return {
        "doc": path,
        "char_start": start,
        "char_end": start + len(quote),
        "grade": grade,
        "quote": quote,
        "frame": "canonical",
    }, None


def fold_judgments(
    records: Iterable[Mapping[str, Any]],
    chunks: Mapping[str, ChunkRow],
    sha_to_path: Mapping[str, str],
    query_pairs: Mapping[str, str] | None = None,
    chunks_by_pair: Mapping[tuple[str, str], ChunkRow] | None = None,
    *,
    keep_off_pair: bool = False,
) -> FoldOutcome:
    """Fold every silver record, keeping the drop census.

    ``query_pairs`` maps ``qid -> pair``; OI-385 resolves each record's expected
    answering-document language through :data:`PAIR_DOC_LANGUAGE` (IMPORTED from
    ``oi341_subject_draw``, never re-spelled here — a second spelling of the pair
    vocabulary is how the stratum drifts). A pair the map does not know (``visual``)
    imposes no expectation.

    ``chunks_by_pair`` (W8-2 lane F, Fable MAJOR-2) keys the substrate on
    ``(qid, chunk_id)`` instead of ``chunk_id`` alone. Keyed on the chunk alone, a record
    whose ``(qid, chunk_id)`` is NOT in the pool still folds — against a row the pool
    carries under ANOTHER query — so a pair that left the pool could enter the pack as a
    judgment for a query that never pooled it. Supplied, a record with no pooled pair is a
    ``pair_not_in_pool`` drop (counted, never silent). Omitted, the pre-W8-2 behaviour
    stands byte for byte.

    ``keep_off_pair`` (OI-502): see :func:`judgment_from_silver`; the kept-but-pair-excluded
    judgments are counted in ``pair_reading_excludes`` and never in ``drops``.
    """
    out = FoldOutcome(pair_reading_excludes={} if keep_off_pair else None)
    for record in records:
        if chunks_by_pair is not None:
            chunk = chunks_by_pair.get((str(record.get("qid")), str(record["chunk_id"])))
            if chunk is None:
                out.drops.append({"record": dict(record), "reason": "pair_not_in_pool"})
                continue
        else:
            chunk = chunks.get(str(record["chunk_id"]))
        if chunk is None:
            out.drops.append({"record": dict(record), "reason": "chunk_not_found"})
            continue
        quote = record.get("quote") or ""
        if quote and count_quote(quote, chunk.text) > 1:
            out.ambiguous_in_chunk += 1
        pair = (query_pairs or {}).get(str(record.get("qid")))
        judgment, reason = judgment_from_silver(
            record,
            chunk,
            sha_to_path,
            expected_doc_language=PAIR_DOC_LANGUAGE.get(pair) if pair else None,
            keep_off_pair=keep_off_pair,
        )
        if judgment is not None and out.pair_reading_excludes is not None:
            excluded = judgment.pop("_pair_excluded", None)
            if excluded is not None:
                out.pair_reading_excludes[excluded] = out.pair_reading_excludes.get(excluded, 0) + 1
        if judgment is None:
            if reason == "not_relevant":
                out.not_relevant += 1
            else:
                if reason == "unlabelled_chunk_language":
                    out.unlabelled_language += 1
                out.drops.append({"record": dict(record), "reason": reason})
            continue
        judgment["qid"] = record["qid"]
        if judgment.get("quote") != quote:
            out.quote_ws_canon += 1
        out.judgments.append(judgment)
    return out


def expand_need_groups(
    by_unit: Mapping[str, list[dict[str, Any]]], need_groups: Mapping[str, list[str]]
) -> dict[str, list[dict[str, Any]]]:
    """Copy each NEED unit's judgments to every qid of the unit (OI-502, paired seeds).

    PK PLAN rev 3 row 2: an en-zh / zh-zh (en-es / es-es) seed is ONE grading unit — its pool is
    the union of both questions' pools and pass 1 grades each candidate ONCE against the need —
    so both questions carry the SAME relevant set and the paired gap never differs in it. The
    silver records of such a unit are keyed by the need id (``need-NNNN``) in their ``qid`` field;
    this expands them. A qid named by two units REFUSES (the relevant set would be ambiguous).
    Keys not named by any unit pass through unchanged.
    """
    owner: dict[str, str] = {}
    for unit, qids in need_groups.items():
        for qid in qids:
            if qid in owner:
                raise ValueError(f"{qid} is in more than one need unit ({owner[qid]}, {unit})")
            owner[qid] = unit
    out: dict[str, list[dict[str, Any]]] = {
        k: list(v) for k, v in by_unit.items() if k not in need_groups
    }
    for unit, qids in need_groups.items():
        for qid in qids:
            out[qid] = [dict(j) for j in by_unit.get(unit, [])]
    return out


def fold_passes(
    pass1: Iterable[Mapping[str, Any]],
    pass2_verdicts: Mapping[str, str],
    additions: Iterable[Mapping[str, Any]],
    pass3_verdicts: Mapping[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The pre-registered fold rule (plan §2.3), as code.

    A pass-1 label SURVIVES iff pass 2 says ``OK``; a pass-2 ADDITION enters iff pass 3
    says ``OK``. Everything else lands in the disputed list with its verdict and is counted
    in the pack manifest — the dispute rate is a reported quality statistic of the silver
    itself, not a footnote. The final grade is always pass-1's: pass 2 may only drop, never
    re-grade (re-grading is a different instrument and would owe its own construct-validity
    argument).

    Returns ``(surviving, disputed)``. Verdict maps are keyed by the record's ``label_id``.
    """
    surviving: list[dict[str, Any]] = []
    disputed: list[dict[str, Any]] = []
    for record in pass1:
        verdict = pass2_verdicts.get(str(record["label_id"]))
        if verdict == "OK":
            surviving.append(dict(record))
        else:
            disputed.append({**dict(record), "pass": 1, "verdict": verdict or "MISSING"})
    for record in additions:
        verdict = pass3_verdicts.get(str(record["label_id"]))
        if verdict == "OK":
            surviving.append({**dict(record), "_addition": True})
        else:
            disputed.append({**dict(record), "pass": 2, "verdict": verdict or "MISSING"})
    return surviving, disputed


# ---------------------------------------------------------------------------
# the PACK ASSEMBLER (M6) — plan §9 step 5; the fold tool CREATES eval/real/gold/retrieval/
# ---------------------------------------------------------------------------


def read_jsonl(paths: Iterable[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in paths:
        for line in Path(path).read_text(encoding="utf-8").split("\n"):
            if line.strip():
                rows.append(json.loads(line))
    return rows


def chunks_from_pool(pool: list[dict[str, Any]]) -> tuple[dict[str, ChunkRow], int]:
    """``chunk_id -> ChunkRow`` from the FROZEN pool, plus the marker-row count.

    The pool is the substrate the labels were made against, so it — not a fresh DB read — is
    what the fold must key on: re-reading the DB would silently fold labels against text that
    has changed since the freeze.
    """
    rows: dict[str, ChunkRow] = {}
    markers = 0
    for entry in pool:
        for c in entry.get("candidates", []):
            if c.get("graphic_dropped"):
                markers += 1
            rows[str(c["chunk_id"])] = _chunk_row(c)
    return rows, markers


def _chunk_row(candidate: Mapping[str, Any]) -> ChunkRow:
    """One pooled candidate → its :class:`ChunkRow` (ONE spelling, two indexes)."""
    return ChunkRow(
        chunk_id=str(candidate["chunk_id"]),
        sha256=str(candidate.get("sha256") or ""),
        char_start=int(candidate.get("char_start") or 0),
        text=str(candidate.get("text") or ""),
        kind=str(candidate.get("kind") or "text"),
        char_end=(int(candidate["char_end"]) if candidate.get("char_end") is not None else None),
        language=(str(candidate["language"]) if candidate.get("language") else None),
        doc_language=(str(candidate["doc_language"]) if candidate.get("doc_language") else None),
    )


def chunks_from_pool_by_pair(pool: list[dict[str, Any]]) -> dict[tuple[str, str], ChunkRow]:
    """``(qid, chunk_id) -> ChunkRow`` — the pool's own key (W8-2 lane F, MAJOR-2)."""
    rows: dict[tuple[str, str], ChunkRow] = {}
    for entry in pool:
        qid = str(entry.get("qid"))
        for c in entry.get("candidates", []):
            rows[(qid, str(c["chunk_id"]))] = _chunk_row(c)
    return rows


def pool_pairs(pool: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """Every ``(qid, chunk_id)`` the pool carries — the re-pool's membership test."""
    return {
        (str(entry.get("qid")), str(c["chunk_id"]))
        for entry in pool
        for c in entry.get("candidates", [])
    }


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _manifest_index(path: Path) -> dict[str, str]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = data.get("files") or data.get("documents") or data.get("entries") or []
    index = {e["sha256"]: e["path"] for e in entries if e.get("sha256") and e.get("path")}
    if not index:
        raise ValueError(f"corpus manifest carries no sha256-keyed entries: {path}")
    return index


def second_grade_map(records: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], int]:
    """PREREG-oi341x R3.9 A1 (session 133, lane RCB; PLAN-W9F43 S1 (b)): the A1 lane's blind re-grades (labelkit
    ``regrade`` shards graded by a FRESH lane — pass-1-shaped records) as ``(qid, chunk_id) -> grade``. Refuses (ValueError)
    an unreadable grade (missing, null, bool, non-integer, outside 0..3) and one pair re-graded twice with DIFFERENT grades —
    the reader's min must never depend on which line was read last."""
    out: dict[tuple[str, str], int] = {}
    for r in records:
        qid, cid = r.get("qid"), r.get("chunk_id")
        if qid is None or cid is None or str(qid) == "" or str(cid) == "":
            # lane RCF (Fable review of RCB r1 NIT-2): refuse BY NAME, never key the record as ("None", ...)
            raise ValueError(
                "REFUSED (A1): a malformed A1 record — it carries no qid or no chunk_id (every A1 record is keyed by "
                "(qid, chunk_id))"
            )
        key = (str(qid), str(cid))
        g = r.get("grade")
        if isinstance(g, bool) or not isinstance(g, int) or not 0 <= g <= 3:
            raise ValueError(
                f"REFUSED (A1): an unreadable second grade {g!r} — every A1 record needs an integer grade 0..3"
            )
        if key in out and out[key] != g:
            raise ValueError(
                f"REFUSED (A1): one (qid, chunk_id) pair carries two different second grades ({out[key]}, {g})"
            )
        out[key] = g
    return out


def stamp_second_grades(
    surviving: list[dict[str, Any]], second: Mapping[tuple[str, str], int]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Stamp ``second_grade`` on every surviving grade >= 2 record whose (qid, chunk_id) the A1 map carries; a grade 0/1
    record needs none (it never enters the pack). Returns the records and the census (counts only): ``stamped``,
    ``missing_pass1`` / ``missing_additions`` (grade >= 2 survivors with no A1 grade, by class) and ``unmatched_pairs`` (A1
    pairs no grade >= 2 survivor carries)."""
    out: list[dict[str, Any]] = []
    census = {"stamped": 0, "missing_pass1": 0, "missing_additions": 0}
    used: set[tuple[str, str]] = set()
    for r in surviving:
        rec = dict(r)
        if int(rec.get("grade", 0)) >= 2:
            key = (str(rec.get("qid")), str(rec.get("chunk_id")))
            if key in second:
                rec["second_grade"] = second[key]
                census["stamped"] += 1
                used.add(key)
            elif rec.get("_addition"):
                census["missing_additions"] += 1
            else:
                census["missing_pass1"] += 1
        out.append(rec)
    census["unmatched_pairs"] = len(set(second) - used)
    return out, census


def assemble(  # noqa: PLR0913 - a pack assembler names its inputs
    *,
    pool: list[dict[str, Any]],
    queries: list[dict[str, Any]],
    pass1: list[dict[str, Any]],
    pass2_verdicts: dict[str, str],
    additions: list[dict[str, Any]],
    pass3_verdicts: dict[str, str],
    sha_to_path: dict[str, str],
    canary_source_ids: set[str],
    verdict_id_map: dict[str, str] | None = None,
    lanes: list[CanaryLane] | None = None,
    keep_off_pair: bool = False,
    need_groups: dict[str, list[str]] | None = None,
    second_grades: Mapping[tuple[str, str], int] | None = None,
) -> dict[str, Any]:
    """Fold the passes and build the retrieval pack's items + statistics.

    ``second_grades`` (PREREG-oi341x R3.9 A1, session 133): the A1 lane's blind re-grades
    (:func:`second_grade_map`); each surviving grade >= 2 record is stamped (:func:`stamp_second_grades`)
    and its judgment carries ``second_grade``. Given, a grade >= 2 survivor WITHOUT one REFUSES
    (the reader would refuse the pack anyway — fail at the fold, before anything is written).
    ``None`` = the old fold, byte for byte.

    ``keep_off_pair`` / ``need_groups`` (OI-502, PREREG-oi341x): see
    :func:`judgment_from_silver` and :func:`expand_need_groups`. For a need unit the pool and
    the silver records are keyed by the unit id, and its pair expectation is its members' shared
    answering-document pair (the draw pairs en-zh with zh-zh, en-es with es-es — same document
    language by construction; a unit whose members disagree REFUSES). Both default to the
    pre-OI-502 behaviour, byte for byte.

    ``verdict_id_map`` translates the SEALED pass-2/pass-3 ``label_id`` back to the pass-1 id
    (the shards re-mint every id under a per-shard secret — re-review M4); ``canary_source_ids``
    are the pass-1 ids a canary REPLACED, which are dropped as ``canary_replaced`` and counted.

    ⚠ Both halves are the re-review NEW-1 repair. Before it, canaries were minted fresh ids that
    never occur in pass-1 output, so ``canaries_excluded`` was always 0 while the replaced source
    — having no verdict under its own id — was filed as a ``MISSING`` dispute: on a rubber-stamped
    e2e run 36 of 36 disputes were canary sources, 15 real grade-3 labels were lost from the gold,
    and the dispute rate (a REPORTED quality statistic of the silver) was fabricated.

    ``lanes`` (W8-2 lane F round 2) makes that exclusion PER LANE — the rule PREREG §2.3 already
    states, since a verdict from a lane where the record was NOT replaced IS a pass-2 verdict:

    * a lane's canary verdict is discarded for the record it replaced (it is the CANARY's);
    * a record survives on a verdict from ANY lane that did not replace it (a non-``OK`` from
      such a lane WINS over an ``OK`` from another — a rejection is a real dispute);
    * it is ``canary_replaced`` only when EVERY lane that audited it IN PASS 2 replaced it (a
      pass-3 verdict audits an ADDITION, not the record — round-3 MINOR-2). A record NO lane
      audited keeps its ``MISSING`` dispute — being unaudited is not being replaced.

    Without ``lanes`` the flat behaviour above stands, byte for byte.
    """
    chunks, markers = chunks_from_pool(pool)
    # PREREG §5 refusal 3: a graphic_dropped chunk may never be in the pack.
    if markers:
        raise ValueError(f"REFUSED: {markers} graphic_dropped chunk(s) in the frozen pool")
    if lanes is not None:
        # PER-LANE translation: each verdict is placed in the lane whose namespace minted it, a
        # canary's own verdict is discarded there, and the record is excluded only if no lane
        # audited it WITHOUT replacing it.
        pass2_verdicts, audited2 = _translate_verdicts_per_lane(pass2_verdicts, lanes)
        # ⚠ round-3 MINOR-2: the pass-3 audit is DROPPED from this term. A pass-3 verdict audits
        # an ADDITION, not the pass-1 record, so "a lane audited it without replacing it" is a
        # PASS-2 property; counting pass 3 would let a record whose only pass-2 audit replaced it
        # escape `canary_replaced` into a MISSING dispute on the strength of an addition.
        pass3_verdicts, _ = _translate_verdicts_per_lane(pass3_verdicts, lanes)
        additions, canary_additions = _translate_additions_per_lane(additions, lanes)
        union_sources: set[str] = set()
        for lane in lanes:
            union_sources |= lane.source_ids
        excluded_ids = union_sources - audited2
    else:
        translate = verdict_id_map or {}
        pass2_verdicts = {translate.get(k, k): v for k, v in pass2_verdicts.items()}
        pass3_verdicts = {translate.get(k, k): v for k, v in pass3_verdicts.items()}
        # ⚠ re-review NEW-A: the addition RECORDS carry the SALTED pass-2 id too — the rubric
        # tells the lane to copy `label_id` verbatim — so they must be translated on the same map
        # as the verdicts. Translating only the verdicts looked a salted key up in an unsalted map
        # and filed EVERY addition as a MISSING dispute: 12 sent, 12 pass-3 OK, 0 in the silver.
        additions = [
            {**r, "label_id": translate.get(str(r.get("label_id")), str(r.get("label_id")))}
            for r in additions
        ]
        excluded_ids = set(canary_source_ids)
        canary_additions = 0
    real_pass1 = [r for r in pass1 if str(r.get("label_id")) not in excluded_ids]
    real_additions = [r for r in additions if str(r.get("label_id")) not in excluded_ids]
    canaries_excluded = (
        (len(pass1) - len(real_pass1)) + (len(additions) - len(real_additions)) + canary_additions
    )
    real_additions, refused_additions = _admissible_additions(real_additions, real_pass1)
    # A canary's verdict belongs to the canary, never to the record it replaced.
    pass2_verdicts = {k: v for k, v in pass2_verdicts.items() if k not in excluded_ids}
    pass3_verdicts = {k: v for k, v in pass3_verdicts.items() if k not in excluded_ids}
    surviving, disputed = fold_passes(real_pass1, pass2_verdicts, real_additions, pass3_verdicts)
    # PINNED (the rule the NEW-A translation makes reachable): an ADDITION is an UPGRADE of the
    # pass-1 record for the same (qid, chunk_id) — after translation they share a `label_id`. The
    # addition SUPERSEDES it in the gold; the superseded pass-1 record leaves the silver and is
    # written to `superseded.jsonl` (PREREG rule 5b, amended).
    #
    # ⚠ re-review NEW-E: keyed on the additions that ENTERED (pass-3 `OK`), never on the additions
    # SENT. Keying on presence meant a REJECTED — or simply unaudited — addition still deleted the
    # pass-1 record it named, from the gold AND the silver AND the disputes, while
    # `additions_entered` read 0: a pass-2 lane could silently remove a correct grade-3 label that
    # pass 2 itself said `OK` to, with no pass-3 `OK` anywhere. A rejected addition now lands in
    # the disputes and leaves its pass-1 record standing on its own pass-2 verdict.
    entered_ids = {str(r["label_id"]) for r in surviving if r.get("_addition")}
    superseded = [
        r for r in surviving if str(r.get("label_id")) in entered_ids and not r.get("_addition")
    ]
    surviving = [
        r for r in surviving if r.get("_addition") or str(r.get("label_id")) not in entered_ids
    ]
    second_census: dict[str, int] | None = None
    if second_grades is not None:
        surviving, second_census = stamp_second_grades(surviving, second_grades)
        if second_census["missing_pass1"] or second_census["missing_additions"]:
            raise ValueError(
                f"REFUSED (A1): {second_census['missing_pass1']} pass-1 and "
                f"{second_census['missing_additions']} pass-2-addition grade >= 2 survivor(s) carry no "
                "blind second grade — the A1 lane must re-grade every one"
            )
    # OI-385: the pair is the query's, so the expectation is resolved per RECORD from the
    # query it belongs to — never from the chunk (which is the thing under suspicion).
    query_pairs = {str(q["qid"]): str(q["pair"]) for q in queries if q.get("pair")}
    for unit, members in (need_groups or {}).items():
        absent = [m for m in members if m not in query_pairs]
        if not members or absent:
            raise ValueError(
                f"REFUSED: need unit {unit} names member qid(s) absent from the queries: "
                f"{absent or '(none listed)'}"
            )
        doc_langs = {PAIR_DOC_LANGUAGE.get(query_pairs[m]) for m in members}
        if len(doc_langs) != 1:
            raise ValueError(
                f"REFUSED: need unit {unit} mixes answering-document languages {doc_langs}"
            )
        query_pairs[unit] = query_pairs[members[0]]
    outcome = fold_judgments(
        surviving,
        chunks,
        sha_to_path,
        query_pairs=query_pairs,
        # W8-2 lane F (MAJOR-2): the substrate is keyed on the POOL's own (qid, chunk_id),
        # never on the chunk alone — a record the pool does not carry under THIS query is a
        # counted `pair_not_in_pool` drop, not a judgment folded against another query's row.
        chunks_by_pair=chunks_from_pool_by_pair(pool),
        keep_off_pair=keep_off_pair,
    )
    by_qid: dict[str, list[dict[str, Any]]] = {}
    for judgment in outcome.judgments:
        by_qid.setdefault(str(judgment.pop("qid")), []).append(judgment)
    if need_groups:
        by_qid = expand_need_groups(by_qid, need_groups)
    items: list[dict[str, Any]] = []
    unanchored: list[str] = []
    for q in queries:
        qid = str(q["qid"])
        judgments = by_qid.get(qid, [])
        if not any(int(j["grade"]) >= 2 for j in judgments):
            # the loader refuses such a query outright (recall denominator would be zero), so it
            # is dropped HERE with its id recorded rather than breaking the whole pack.
            unanchored.append(qid)
            continue
        item = {
            "id": qid,
            "query": q["query"],
            "language": q["language"],
            "pair": q["pair"],
            "judgments": judgments,
        }
        if q.get("cell"):
            item["cell"] = q["cell"]
        items.append(item)
    disputed = [*disputed, *refused_additions]
    return {
        "items": items,
        "silver": surviving,
        "superseded": superseded,
        "disputed": disputed,
        "fold": outcome.as_dict(),
        "unanchored_queries": unanchored,
        "canary_replaced": canaries_excluded,
        "additions_entered": len([r for r in surviving if r.get("_addition")]),
        "additions_refused": _verdict_census(refused_additions),
        "pass1_records_superseded_by_an_addition": len(superseded),
        "disputes_by_verdict": _verdict_census(disputed),
        **({"second_grade": second_census} if second_census is not None else {}),
    }


def _lane_of(label_id: str, lanes: list[CanaryLane]) -> tuple[CanaryLane, str] | None:
    """``(the lane whose namespace minted this id, the unsalted id)``, or ``None``."""
    for lane in lanes:
        plain = lane.id_map.get(label_id)
        if plain is not None:
            return lane, plain
    return None


def _translate_verdicts_per_lane(
    verdicts: Mapping[str, str], lanes: list[CanaryLane]
) -> tuple[dict[str, str], set[str]]:
    """``(pass-1 id -> verdict, the ids a NON-REPLACING lane audited)``.

    A verdict minted in a lane that REPLACED the record is the canary's and is discarded. When
    two lanes both audited a record, a non-``OK`` WINS: "survives iff pass 2 says OK" cannot mean
    "iff some lane says OK". An id no lane's namespace minted is carried through untouched (the
    unsalted path) and is not evidence that anything was audited.
    """
    out: dict[str, str] = {}
    audited: set[str] = set()
    for key, verdict in verdicts.items():
        placed = _lane_of(str(key), lanes)
        if placed is None:
            out.setdefault(str(key), verdict)
            continue
        lane, plain = placed
        if plain in lane.source_ids:
            continue
        audited.add(plain)
        if out.get(plain) in (None, "OK"):
            out[plain] = verdict
    return out, audited


def _translate_additions_per_lane(
    additions: list[dict[str, Any]], lanes: list[CanaryLane]
) -> tuple[list[dict[str, Any]], int]:
    """``(additions with unsalted ids, the count a canary lane's own addition contributed)``."""
    kept: list[dict[str, Any]] = []
    canary_owned = 0
    for record in additions:
        label_id = str(record.get("label_id"))
        placed = _lane_of(label_id, lanes)
        if placed is None:
            kept.append({**record})
            continue
        lane, plain = placed
        if plain in lane.source_ids:
            canary_owned += 1  # the CANARY's addition, not the replaced record's
            continue
        kept.append({**record, "label_id": plain})
    return kept, canary_owned


def _mint(qid: str, chunk_id: str) -> str:
    """``oi341_shards.mint_label_id`` — the UNSALTED pass-1 mint (imported, never re-implemented)."""
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
    from oi341_shards import mint_label_id

    return mint_label_id(qid, chunk_id)


def _admissible_additions(
    additions: list[dict[str, Any]], pass1: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(admissible, refused)`` — the rubric's bounds on an addition, enforced by CODE.

    An addition displaces a pass-1 record, so every way it can be wrong is a way to lose a label
    silently. Three refusals, each measured by the re-review:

    ``addition_label_id_mismatch`` (NEW-F)
        the translated ``label_id`` is not ``mint(qid, chunk_id)``. A lane mis-copying an id made
        the fold drop a DIFFERENT grade-3 record (neither silver nor disputed) and put the
        addition's key in the silver twice. The pass-1 ids are the unsalted mint, so the check is
        exact.
    ``addition_would_regrade`` (NEW-G)
        the pass-1 record it names is already grade ≥ 2. "Pass 2 may only drop, never re-grade"
        (plan §2.3) was enforceable everywhere EXCEPT through the additions door: an addition on a
        grade-3 record replaced it with grade 2 and the addition's quote, and pass 3 never saw the
        grade it was overriding. The rubric says additions are for records graded 0/1; this makes
        the rubric a rule.
    ``duplicate_addition`` (NEW-H)
        a second addition for the same ``(qid, chunk_id)``. Both entered, the key landed twice in
        the silver and the gold pack carried a DUPLICATE ``(doc, char_start, char_end)`` judgment.
        First wins.

    A refused addition is DISPUTED (visible, counted), never silently dropped, and it supersedes
    nothing.
    """
    by_id = {str(r["label_id"]): r for r in pass1}
    admissible: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in additions:
        label_id = str(record.get("label_id"))
        qid, chunk_id = str(record.get("qid")), str(record.get("chunk_id"))
        source = by_id.get(label_id)
        reason: str | None = None
        if label_id != _mint(qid, chunk_id):
            reason = "addition_label_id_mismatch"
        elif source is not None and int(source.get("grade", 0)) >= 2:
            reason = "addition_would_regrade"
        elif label_id in seen:
            reason = "duplicate_addition"
        if reason is not None:
            refused.append({**dict(record), "pass": 2, "verdict": f"REFUSED:{reason}"})
            continue
        seen.add(label_id)
        admissible.append(record)
    return admissible, refused


def _verdict_census(disputed: list[dict[str, Any]]) -> dict[str, int]:
    """The dispute rate is a REPORTED quality statistic — say what the verdicts actually were.

    A non-zero ``MISSING`` count now means a genuinely un-audited label, not a canary artefact.
    """
    census: dict[str, int] = {}
    for row in disputed:
        verdict = str(row.get("verdict", "MISSING"))
        census[verdict] = census.get(verdict, 0) + 1
    return census


@dataclass
class RestrictionOutcome:
    """What `--restrict-to-pool` kept, and what it moved out of the fold's way."""

    pass1: list[dict[str, Any]] = field(default_factory=list)
    pass2_verdicts: dict[str, str] = field(default_factory=dict)
    additions: list[dict[str, Any]] = field(default_factory=list)
    pass3_verdicts: dict[str, str] = field(default_factory=dict)
    #: the pass-1 records whose pair LEFT the pool — written to `superseded-by-repool.jsonl`
    pass1_outside: list[dict[str, Any]] = field(default_factory=list)
    #: the ADDITIONS whose pair left — written to `superseded-by-repool-additions.jsonl`
    #: (Fable r1 MINOR-2: rule 5 says written AND counted, for every record class)
    additions_outside_records: list[dict[str, Any]] = field(default_factory=list)
    additions_outside: int = 0
    pass2_outside: int = 0
    pass3_outside: int = 0


def restrict_inputs(
    *,
    pool: list[dict[str, Any]],
    pass1: list[dict[str, Any]],
    pass2_verdicts: Mapping[str, str],
    additions: list[dict[str, Any]],
    pass3_verdicts: Mapping[str, str],
    verdict_id_map: Mapping[str, str],
    secrets: Iterable[str] = (),
) -> RestrictionOutcome:
    """Filter every labelling input to the pairs the NEW pool carries (Fable MAJOR-2).

    A re-pool keeps a ``(qid, chunk_id)`` that is still pooled and RE-LABELS the pairs that
    are new; a pair that LEFT is not a labelling failure and must not be reported as one.
    Left as it was, the fold looks that pair's pass-2 verdict up on a map rebuilt over the
    NEW pool only (:func:`verdict_id_map_from_registry`), finds nothing, and files the
    record as ``pass: 1, verdict: MISSING`` in ``excluded-disputed.jsonl`` — inflating the
    dispute rate, which is a REPORTED quality statistic of the silver (PREREG §2.3).

    So the filter runs BEFORE the id map is consumed and before :func:`fold_passes`:

    * ``pass1`` and ``additions`` carry ``qid``/``chunk_id`` and are filtered on the pair;
    * the verdict maps are keyed by ``label_id`` ALONE, so a verdict is dropped only when it
      is POSITIVELY identified as belonging to a record that left: its key, its translation
      through ``verdict_id_map``, or — the REAL shape — the mint of an outside pair under one
      of the lane nonces in ``secrets``. ⚠ Fable r1 MAJOR-1: every real pass-2/pass-3 id is
      SALTED, and ``verdict_id_map`` is rebuilt over the NEW pool only, so a left pair's
      salted id is never a key of it. Without the nonces the two outside counters were 0 by
      construction (765 left verdicts on the real re-pool, reported as 0). The nonces are in
      hand — the merged registry is loaded before this runs — so the placement is exact.
      A canary keeps the id of the record it replaced, so a canary on a KEPT pair is never
      touched. An id minted under no known nonce is LEFT ALONE: ``fold_passes`` iterates
      records, never verdicts, so an unmatched verdict is inert, and guessing would silently
      drop a kept record's audit.

    Counts, not silence: every filtered pass-1 record comes back in ``pass1_outside`` and
    every filtered addition in ``additions_outside_records``.
    """
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
    from oi341_shards import mint_label_id

    pairs = pool_pairs(pool)

    def _in_pool(record: Mapping[str, Any]) -> bool:
        return (str(record.get("qid")), str(record.get("chunk_id"))) in pairs

    pass1_outside = [r for r in pass1 if not _in_pool(r)]
    kept_additions = [r for r in additions if _in_pool(r)]
    additions_outside = [r for r in additions if not _in_pool(r)]
    outside_records = (*pass1_outside, *additions_outside)
    outside_pairs = {(str(r.get("qid")), str(r.get("chunk_id"))) for r in outside_records}
    outside_ids = {str(r.get("label_id")) for r in outside_records}
    outside_ids |= {mint_label_id(qid, chunk_id) for qid, chunk_id in outside_pairs}
    # …and the SALTED mint under every lane nonce — the shape every real verdict carries.
    outside_ids |= {
        mint_label_id(qid, chunk_id, salt=str(secret))
        for secret in secrets
        for qid, chunk_id in outside_pairs
    }

    def _verdicts(verdicts: Mapping[str, str]) -> tuple[dict[str, str], int]:
        kept = {
            k: v
            for k, v in verdicts.items()
            if str(verdict_id_map.get(k, k)) not in outside_ids and str(k) not in outside_ids
        }
        return kept, len(verdicts) - len(kept)

    kept_pass2, pass2_outside = _verdicts(pass2_verdicts)
    kept_pass3, pass3_outside = _verdicts(pass3_verdicts)
    return RestrictionOutcome(
        pass1=[r for r in pass1 if _in_pool(r)],
        pass2_verdicts=kept_pass2,
        additions=kept_additions,
        pass3_verdicts=kept_pass3,
        pass1_outside=pass1_outside,
        additions_outside_records=additions_outside,
        additions_outside=len(additions_outside),
        pass2_outside=pass2_outside,
        pass3_outside=pass3_outside,
    )


def merge_canary_registries(registries: list[dict[str, Any]]) -> dict[str, Any]:
    """Concatenate the ``lanes`` of several canary registries (Fable MAJOR-3).

    The re-pool folds the S81 labels (whose pass-2 ids are salted with the SESSION-81 lane
    nonces) together with the session-86 ones, so both registries must reach
    :func:`verdict_id_map_from_registry`. Two refusals, because both would be silent:

    ``duplicate lane id``
        two lanes claiming the same id — the session-86 shards must be numbered disjointly
        from the session-81 ones, or a reader cannot say which lane a canary belongs to.
    ``duplicate nonce``
        two lanes sharing a ``secret`` — the nonce is the id NAMESPACE, so a shared one makes
        two lanes' salted ids collide and a verdict can land on the wrong lane's record.
    """
    lanes: list[dict[str, Any]] = []
    seen_ids: dict[str, int] = {}
    seen_secrets: dict[str, int] = {}
    for i, registry in enumerate(registries):
        for lane in registry.get("lanes", []):
            lane_id = lane.get("lane")
            if lane_id is not None:
                if str(lane_id) in seen_ids:
                    raise ValueError(
                        f"REFUSED: duplicate canary lane id {lane_id!r} "
                        f"(registry {seen_ids[str(lane_id)]} and {i}) — number the new "
                        f"shards disjointly from the session-81 lanes"
                    )
                seen_ids[str(lane_id)] = i
            secret = str(lane.get("secret", ""))
            if secret:
                if secret in seen_secrets:
                    raise ValueError(
                        f"REFUSED: two canary lanes share a nonce "
                        f"(registry {seen_secrets[secret]} and {i}) — the nonce is the "
                        f"label_id namespace, so their ids would collide"
                    )
                seen_secrets[secret] = i
            lanes.append(lane)
    return {"lanes": lanes}


@dataclass(frozen=True)
class CanaryLane:
    """One pass-2 lane's OWN id namespace and OWN canary sources (W8-2 lane F round 2).

    A canary REPLACES a record inside the lane that planted it; every other lane audited the
    record itself. Collapsing the lanes into one ``canary_source_ids`` set therefore throws away
    real pass-2 verdicts — measured on the re-pool fold: the 88 S81 canary-replaced records were
    dropped again although session-86 lanes 9–11 audited all of them, and on the 78-record
    top-up shard the 12 transplants consumed every one of its 5 genuine grade-3 records (a
    transplant can only target a grade-3 record), leaving the top-up queries unanchored.
    """

    index: int
    lane_id: str | None
    #: this lane's SEALED id -> the unsalted pass-1 id, over the pooled pairs
    id_map: dict[str, str]
    #: the pass-1 ids THIS lane replaced with a canary
    source_ids: set[str]


def lane_maps_from_registry(
    registry: dict[str, Any], pool: list[dict[str, Any]]
) -> list[CanaryLane]:
    """One :class:`CanaryLane` per registry lane — the per-lane form of the id map."""
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
    from oi341_shards import mint_label_id

    pairs = [
        (str(entry["qid"]), str(c["chunk_id"]))
        for entry in pool
        for c in entry.get("candidates", [])
    ]
    lanes: list[CanaryLane] = []
    for i, lane in enumerate(registry.get("lanes", [])):
        secret = str(lane.get("secret", ""))
        id_map = {
            mint_label_id(qid, chunk_id, salt=secret): mint_label_id(qid, chunk_id)
            for qid, chunk_id in pairs
        }
        sources = {
            str(canary.get("source_label_id", canary["label_id"]))
            for canary in lane.get("canaries", [])
        }
        lane_id = lane.get("lane")
        lanes.append(
            CanaryLane(
                index=i,
                lane_id=(str(lane_id) if lane_id is not None else None),
                id_map=id_map,
                source_ids=sources,
            )
        )
    return lanes


#: PREREG-oi341 refusal 7's floor, used when a registry lane names none. A lane written by
#: ``oi341_shards.plant_canaries`` ALWAYS carries ``catch_rate_floor``; a lane without one was not
#: written by the shard maker, so it is reported and NOT enforced (never silently assumed to pass).
DEFAULT_CATCH_RATE_FLOOR = 0.70


def canary_catch_census(
    registry_lanes: Iterable[Mapping[str, Any]], pass2_verdicts: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Per-lane canary catch, computed IN THE FOLD (round-3 MINOR-3 / PREREG refusal 7).

    The catch rate used to be a controller habit computed AFTER the fold, so the rule "REFUSE a
    pass-2 lane whose canary catch rate is below its floor" had no code carrier at all — and
    D-IMPL-191 is explicit that a zero-tolerance rule must name a NON-MODEL mechanism. The fold
    already reads both inputs: each registry lane's PLANTED canary ids and that lane's audit
    verdicts (the raw pass-2 map, before any pool restriction — a canary planted on a pair that
    later left the pool was still a test the lane either passed or failed).

    A canary is CAUGHT when the lane returned a NON-``OK`` verdict for it: a planted grade
    inflation or quote transplant that comes back ``OK`` is the lane failing to catch it, and a
    MISSING verdict is not a catch either. ``passed`` is ``None`` for a lane that declares no
    floor (reported, not enforced) and for a lane with no realised canary.
    """
    census: list[dict[str, Any]] = []
    for i, lane in enumerate(registry_lanes):
        canaries = list(lane.get("canaries", []))
        caught = ok = missing = 0
        for canary in canaries:
            verdict = pass2_verdicts.get(str(canary.get("label_id")))
            if verdict is None:
                missing += 1
            elif verdict == "OK":
                ok += 1
            else:
                caught += 1
        floor_raw = lane.get("catch_rate_floor")
        floor = float(floor_raw) if floor_raw is not None else None
        rate = (caught / len(canaries)) if canaries else None
        census.append(
            {
                "lane": (str(lane["lane"]) if lane.get("lane") is not None else f"#{i}"),
                "planted": len(canaries),
                "caught": caught,
                "ok": ok,
                "missing": missing,
                "rate": rate,
                "floor": floor,
                "passed": (None if (floor is None or rate is None) else bool(rate >= floor)),
            }
        )
    return census


def canary_catch_refusal(census: list[dict[str, Any]]) -> str | None:
    """The refusal message for the lanes below their floor, or ``None``."""
    failed = [row for row in census if row["passed"] is False]
    if not failed:
        return None
    detail = ", ".join(
        f"lane {row['lane']}: caught {row['caught']}/{row['planted']} "
        f"= {row['rate']:.2f} < floor {row['floor']:.2f}"
        for row in failed
    )
    return (
        "REFUSED (PREREG refusal 7): a pass-2 lane is below its canary catch floor — "
        f"{detail}. Such a lane is DISCARDED and re-run; it is never folded."
    )


def verdict_id_map_from_registry(
    registry: dict[str, Any], pool: list[dict[str, Any]]
) -> tuple[dict[str, str], set[str]]:
    """``(sealed pass-2 id -> pass-1 id, canary SOURCE ids)`` from the canary registry.

    The UNION view, kept for the callers that only need "is this id a canary source anywhere"
    (`restrict_inputs`'s nonce list, the report). :func:`lane_maps_from_registry` is the one
    spelling underneath — the fold itself reads the PER-LANE form.

    The map is rebuilt deterministically: for every pooled ``(qid, chunk_id)`` and every lane's
    nonce, ``mint(qid, chunk_id, salt=nonce) -> mint(qid, chunk_id)``. The nonce is a NAMESPACE,
    not a seal (re-review NEW-B): what protects the canaries is that a canary keeps the id of the
    record it replaced. Only the orchestrator holds the registry, and that is an orchestration
    rule rather than a property this code enforces.
    """
    id_map: dict[str, str] = {}
    source_ids: set[str] = set()
    for lane in lane_maps_from_registry(registry, pool):
        id_map.update(lane.id_map)
        source_ids |= lane.source_ids
    return id_map, source_ids


def write_retrieval_pack(
    out_dir: Path,
    items: list[dict[str, Any]],
    *,
    anchor_statement: dict[str, Any],
    version: str,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write ``queries.jsonl`` + ``manifest.json`` (``gold_frame: "canonical"``).

    ``extra`` adds the re-pool's own statements (``repool_of``,
    ``pass1_records_outside_pool``) — non-model keys the loader tolerates and drops, and
    present ONLY on a re-pooled fold, so a plain fold's manifest is unchanged byte for byte.
    """
    from km.evalx.goldset import compute_content_hash

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "queries.jsonl").write_text(
        "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8"
    )
    strata: dict[str, int] = {}
    for item in items:
        strata[item["pair"]] = strata.get(item["pair"], 0) + 1
    manifest = {
        "suite": "retrieval",
        "version": version,
        "provenance": "real",
        # M1: the PACK frame is canonical; visual judgments override it per judgment with
        # frame: "chunk" (the VLM transcription has no canonical offset).
        "gold_frame": "canonical",
        "content_hash": compute_content_hash(out_dir),
        "item_count": len(items),
        "strata_counts": strata,
        **dict(extra or {}),
        "created": datetime.now(UTC).date().isoformat(),
        "anchor_membership": anchor_statement,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def task_report_only_counts(items: list[dict[str, Any]]) -> dict[str, Any]:
    """PREREG rule 4's two counts + the report-only question ids, for the task manifest.

    A question with an empty ``required_citation_docs`` has no provenance reading at all
    (OI-387): it is excluded from the membership denominator by the adapter and from the
    ``provenance_score`` macro by the scorer. The pack must SAY which questions those are
    — the counts alone let a reader recompute the denominator, the id list lets them
    check it.
    """
    report_only = [str(i["id"]) for i in items if not i.get("required_citation_docs")]
    return {
        "questions_with_required_docs": len(items) - len(report_only),
        "questions_report_only_no_required_docs": len(report_only),
        "report_only_question_ids": report_only,
    }


def write_task_pack(
    out_dir: Path,
    questions: list[dict[str, Any]],
    *,
    anchor_statement: dict[str, Any],
    version: str,
) -> dict[str, Any]:
    """Write ``questions.jsonl`` + ``manifest.json`` for the task half."""
    from km.evalx.goldset import compute_content_hash

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    items = [
        {
            "id": q["task_id"],
            "question": q["question"],
            "language": q["language"],
            "kind": q["kind"],
            "gold_answer": q["gold_answer"],
            "expected_facts": q["expected_facts"],
            "required_citation_docs": q.get("required_citation_docs", []),
            # plan §1.3: ALWAYS empty — a tension is answer-visible only at visibility 'user',
            # which is a human act, so requiring one scores a structural zero (the Wave-5 trap).
            "required_tensions": [],
        }
        for q in questions
    ]
    (out_dir / "questions.jsonl").write_text(
        "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8"
    )
    strata: dict[str, int] = {}
    for item in items:
        strata[item["kind"]] = strata.get(item["kind"], 0) + 1
    manifest = {
        "suite": "task",
        "version": version,
        "provenance": "real",
        "gold_frame": "canonical",
        "content_hash": compute_content_hash(out_dir),
        "item_count": len(items),
        "strata_counts": strata,
        # PREREG rule 4 (OI-387): a question with no required citation document is
        # carried and marked REPORT-ONLY, and BOTH counts go in the pack manifest. They
        # never were: 22 of 44 questions were vacuous for provenance, which left the
        # GATED task_membership_fraction denominator undefined to any reader and
        # inflated the report-only provenance_score (0.9545 quoted, 0.9091 honest).
        # Non-model keys — SuiteManifest tolerates and drops them, so no content_hash
        # moves (hashes cover data files, never the manifest).
        **task_report_only_counts(items),
        "created": datetime.now(UTC).date().isoformat(),
        "anchor_membership": anchor_statement,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0915 - one linear assembly sequence
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pool", type=Path, required=True, help="the FROZEN pool.jsonl")
    ap.add_argument("--pool-sha", help="PREREG §5 refusal 1: the pre-registered pool sha256")
    ap.add_argument("--queries", type=Path, required=True, help="the authored queries JSONL")
    ap.add_argument("--pass1", type=Path, nargs="+", required=True)
    ap.add_argument("--pass2", type=Path, nargs="+", required=True, help="pass-2 AUDIT files")
    ap.add_argument("--additions", type=Path, nargs="*", default=[])
    ap.add_argument("--pass3", type=Path, nargs="*", default=[])
    ap.add_argument(
        "--canary-registry",
        type=Path,
        nargs="+",
        help=(
            "canary label_ids, excluded from the pack. Several files are concatenated "
            "(lane ids and nonces must not collide) so a re-pool can fold the session-81 "
            "labels together with the new ones"
        ),
    )
    ap.add_argument(
        "--restrict-to-pool",
        action="store_true",
        help=(
            "RE-POOL: keep only the labelling inputs whose (qid, chunk_id) is in --pool. "
            "The filtered pass-1 records are written to superseded-by-repool.jsonl and "
            "counted, instead of being folded as MISSING disputes"
        ),
    )
    ap.add_argument(
        "--old-pool-sha",
        help="the sha256 of the pool the filtered records were labelled against "
        "(REQUIRED with --restrict-to-pool)",
    )
    ap.add_argument("--manifest", type=Path, required=True, help="the corpus manifest")
    ap.add_argument("--out", type=Path, required=True, help="eval/real/gold/retrieval")
    ap.add_argument("--silver-out", type=Path, required=True, help="where the silver is written")
    ap.add_argument("--task-questions", type=Path, help="the authored task questions JSONL")
    ap.add_argument("--task-out", type=Path, help="eval/real/gold/task")
    ap.add_argument("--version", default="1.0.0-oi341-silver")
    ap.add_argument(
        "--keep-off-pair",
        action="store_true",
        help=(
            "OI-502 / PREREG-oi341x: KEEP off-pair and unlabelled-language judgments, stamped "
            "with chunk_language + doc_language (the scorer filters the pair reading at score "
            "time); the fold census reports them under pair_reading_excludes"
        ),
    )
    ap.add_argument(
        "--need-groups",
        type=Path,
        help=(
            "OI-502 paired seeds: JSON {need_id: [qid, ...]} — the pool and the silver are keyed "
            "by the need id and its judgments are copied to every member qid"
        ),
    )
    ap.add_argument(
        "--second-grade",
        type=Path,
        nargs="+",
        help=(
            "PREREG-oi341x R3.9 A1: the A1 lane's blind re-grade output(s) (pass-1-shaped records keyed by qid + "
            "chunk_id); each grade >= 2 judgment carries second_grade beside its unchanged grade, and a grade >= 2 "
            "survivor without one REFUSES"
        ),
    )
    args = ap.parse_args(argv)

    if args.restrict_to_pool and not args.old_pool_sha:
        print(
            "REFUSED: --restrict-to-pool needs --old-pool-sha — every superseded record has "
            "to name the pool it was labelled against",
            file=sys.stderr,
        )
        return 2
    pool_sha = sha256_file(args.pool)
    if args.pool_sha and pool_sha != args.pool_sha:
        print(
            f"REFUSED (PREREG §5 refusal 1): pool sha256 {pool_sha[:12]}… != pre-registered "
            f"{args.pool_sha[:12]}…",
            file=sys.stderr,
        )
        return 2
    try:
        sha_to_path = _manifest_index(args.manifest)
    except (OSError, ValueError) as exc:
        print(f"manifest unavailable: {exc}", file=sys.stderr)
        return 3
    pool = read_jsonl([args.pool])
    canary_source_ids: set[str] = set()
    verdict_id_map: dict[str, str] = {}
    canary_lanes: list[CanaryLane] | None = None
    registry_lanes: list[dict[str, Any]] = []
    lane_secrets: list[str] = []
    if args.canary_registry:
        try:
            registry = merge_canary_registries(
                [json.loads(p.read_text(encoding="utf-8")) for p in args.canary_registry]
            )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        verdict_id_map, canary_source_ids = verdict_id_map_from_registry(registry, pool)
        # the PER-LANE view (round 2): a canary replaces a record in ITS lane only
        canary_lanes = lane_maps_from_registry(registry, pool)
        registry_lanes = list(registry.get("lanes", []))
        # the nonces every real pass-2/pass-3 id is salted with (Fable r1 MAJOR-1)
        lane_secrets = [str(lane.get("secret", "")) for lane in registry.get("lanes", [])]

    queries = read_jsonl([args.queries])
    pass1 = read_jsonl(args.pass1)
    pass1_read = len(pass1)
    pass2 = {str(r["label_id"]): str(r["verdict"]) for r in read_jsonl(args.pass2)}
    additions = read_jsonl(args.additions) if args.additions else []
    pass3 = (
        {str(r["label_id"]): str(r["verdict"]) for r in read_jsonl(args.pass3)}
        if args.pass3
        else {}
    )
    # PREREG refusal 7, in CODE (round-3 MINOR-3): the catch is read off the RAW pass-2 map,
    # before any pool restriction — a canary planted on a pair that later left the pool was
    # still a test the lane either passed or failed. A failing lane is refused here, so nothing
    # is written.
    catch_census = canary_catch_census(registry_lanes, pass2)
    refusal = canary_catch_refusal(catch_census)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 2
    # ⚠ ORDER (Fable MAJOR-2): the restriction runs BEFORE the id map is consumed and before
    # fold_passes, so a pair that LEFT the pool never reaches the dispute census.
    restriction: RestrictionOutcome | None = None
    if args.restrict_to_pool:
        restriction = restrict_inputs(
            pool=pool,
            pass1=pass1,
            pass2_verdicts=pass2,
            additions=additions,
            pass3_verdicts=pass3,
            verdict_id_map=verdict_id_map,
            secrets=lane_secrets,
        )
        pass1, pass2 = restriction.pass1, restriction.pass2_verdicts
        additions, pass3 = restriction.additions, restriction.pass3_verdicts
    try:
        second = second_grade_map(read_jsonl(args.second_grade)) if args.second_grade else None
        built = assemble(
            pool=pool,
            queries=queries,
            pass1=pass1,
            pass2_verdicts=pass2,
            additions=additions,
            pass3_verdicts=pass3,
            sha_to_path=sha_to_path,
            canary_source_ids=canary_source_ids,
            verdict_id_map=verdict_id_map,
            lanes=canary_lanes,
            keep_off_pair=args.keep_off_pair,
            need_groups=(
                json.loads(args.need_groups.read_text(encoding="utf-8"))
                if args.need_groups
                else None
            ),
            second_grades=second,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    second_report: dict[str, int] | None = None
    if second is not None:  # counts only (no qid, no grade)
        second_report = {
            "files": len(args.second_grade),
            "pairs": len(second),
            **built["second_grade"],
        }

    silver_dir = Path(args.silver_out)
    silver_dir.mkdir(parents=True, exist_ok=True)
    silver_path = silver_dir / "silver-final.jsonl"
    silver_path.write_text(
        "".join(
            json.dumps({k: v for k, v in r.items() if k != "_addition"}, ensure_ascii=False) + "\n"
            for r in built["silver"]
        ),
        encoding="utf-8",
    )
    silver_sha = sha256_file(silver_path)
    (silver_dir / "silver-final.sha256").write_text(
        f"{silver_sha}  silver-final.jsonl\n", encoding="utf-8"
    )
    (silver_dir / "superseded.jsonl").write_text(
        "".join(
            json.dumps({**r, "superseded_by_addition": True}, ensure_ascii=False) + "\n"
            for r in built["superseded"]
        ),
        encoding="utf-8",
    )
    if restriction is not None:
        # NEVER deleted from the silver directory (plan §1 rule 5): a pair that left the pool
        # keeps its label here, stamped with the pool it was made against.
        (silver_dir / "superseded-by-repool.jsonl").write_text(
            "".join(
                json.dumps(
                    {
                        **r,
                        "superseded_by_repool": True,
                        "old_pool_sha256": str(args.old_pool_sha),
                    },
                    ensure_ascii=False,
                )
                + "\n"
                for r in restriction.pass1_outside
            ),
            encoding="utf-8",
        )
        # MINOR-2: an ADDITION whose pair left is written too, never only counted.
        (silver_dir / "superseded-by-repool-additions.jsonl").write_text(
            "".join(
                json.dumps(
                    {
                        **r,
                        "pass": 2,
                        "superseded_by_repool": True,
                        "old_pool_sha256": str(args.old_pool_sha),
                    },
                    ensure_ascii=False,
                )
                + "\n"
                for r in restriction.additions_outside_records
            ),
            encoding="utf-8",
        )
    (silver_dir / "excluded-disputed.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in built["disputed"]),
        encoding="utf-8",
    )

    anchors = sorted({j["doc"] for item in built["items"] for j in item["judgments"]})
    anchor_statement = {
        "anchor_documents": len(anchors),
        "present_in_corpus_manifest": sum(1 for a in anchors if a in set(sha_to_path.values())),
        "corpus_manifest": str(args.manifest),
        "note": (
            "Every judgment's doc is a corpus-manifest path by construction (the fold drops a "
            "chunk with no manifest row as no_manifest_row and counts it) — this statement is "
            "the pack's own assertion of that, read by the R5 pre-flight at run time."
        ),
    }
    manifest = write_retrieval_pack(
        args.out,
        built["items"],
        anchor_statement=anchor_statement,
        version=args.version,
        extra={
            # §5.1 PACK IDENTITY (lane H2 `[OPEN-10]`): the pack NAMES the pool it was drawn
            # from and the silver it was folded from, on EVERY fold — a reader of the pack alone
            # can tie it to both. Non-model keys; `content_hash` covers the data file only.
            "pool_sha256": pool_sha,
            "silver_sha256": silver_sha,
            **(
                {
                    "repool_of": str(args.old_pool_sha),
                    "pass1_records_outside_pool": len(restriction.pass1_outside),
                    # round-1 MINOR-1/MINOR-3: the drop census and the unanchored queries are
                    # pack facts — the OI-385 `off_pair_language` losses and any
                    # `pair_not_in_pool` drop are visible to a reader of the PACK, not only in
                    # the silver's fold-report.
                    "drops_by_reason": built["fold"]["drops_by_reason"],
                    "unanchored_queries": built["unanchored_queries"],
                }
                if restriction is not None
                else {}
            ),
            # OI-502: a keep-off-pair pack says so, with what a pair reading excludes.
            **(
                {
                    "fold_mode": "keep_off_pair",
                    "pair_reading_excludes": built["fold"].get("pair_reading_excludes", {}),
                }
                if args.keep_off_pair
                else {}
            ),
            # PREREG-oi341x R3.9 A1: a pack whose judgments carry the blind second grade says so (counts only).
            **({"second_grade": second_report} if second_report is not None else {}),
        },
    )
    task_manifest = None
    if args.task_questions and args.task_out:
        task_manifest = write_task_pack(
            args.task_out,
            read_jsonl([args.task_questions]),
            anchor_statement=anchor_statement,
            version=args.version,
        )

    (silver_dir / "fold-report.json").write_text(
        json.dumps(
            {
                "tool": "eval/tools/oi341_gold_fold.py",
                "generated_utc": datetime.now(UTC).isoformat(),
                "pool_sha256": pool_sha,
                "silver_sha256": silver_sha,
                "fold": built["fold"],
                "disputed": len(built["disputed"]),
                "dispute_rate": (
                    len(built["disputed"]) / (len(built["silver"]) + len(built["disputed"]))
                    if (built["silver"] or built["disputed"])
                    else 0.0
                ),
                "canary_replaced": built["canary_replaced"],
                # PREREG refusal 7's carrier: the per-lane catch the fold ENFORCED (a lane below
                # its floor never reaches this file — the run refused at exit 2).
                "canary_catch": catch_census,
                "additions_entered": built["additions_entered"],
                "additions_refused": built["additions_refused"],
                "label_conservation": (
                    "pass1 - canary_replaced + additions_entered == judgments + not_relevant "
                    "+ drops + superseded + disputes_from_pass1 + superseded_by_repool"
                ),
                "pass1_records_read": pass1_read,
                "pass1_records_outside_pool": (
                    len(restriction.pass1_outside) if restriction is not None else 0
                ),
                "restrict_to_pool": (
                    {
                        "old_pool_sha256": str(args.old_pool_sha),
                        "additions_outside_pool": restriction.additions_outside,
                        "pass2_verdicts_outside_pool": restriction.pass2_outside,
                        "pass3_verdicts_outside_pool": restriction.pass3_outside,
                        "superseded_by_repool_files": [
                            "superseded-by-repool.jsonl",
                            "superseded-by-repool-additions.jsonl",
                        ],
                    }
                    if restriction is not None
                    else None
                ),
                "pass1_records_superseded_by_an_addition": built[
                    "pass1_records_superseded_by_an_addition"
                ],
                "disputes_by_verdict": built["disputes_by_verdict"],
                "unanchored_queries": built["unanchored_queries"],
                **({"second_grade": second_report} if second_report is not None else {}),
                "retrieval_manifest": manifest,
                "task_manifest": task_manifest,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(
        f"pack: {manifest['item_count']} queries, {len(built['silver'])} silver records, "
        f"{len(built['disputed'])} disputed {built['disputes_by_verdict']}, "
        f"{built['canary_replaced']} canary_replaced, "
        f"{built['additions_entered']} additions ({built['additions_refused']} refused), "
        f"{built['pass1_records_superseded_by_an_addition']} superseded, "
        f"{built['fold']['drops']} drops "
        f"{built['fold']['drops_by_reason']}"
    )
    if restriction is not None:
        print(
            f"restrict-to-pool: {len(restriction.pass1_outside)} pass-1 records outside the "
            f"pool superseded (old pool {str(args.old_pool_sha)[:12]}…), "
            f"{restriction.additions_outside} additions, {restriction.pass2_outside} pass-2 "
            f"and {restriction.pass3_outside} pass-3 verdicts dropped"
        )
    if built["unanchored_queries"]:
        print(f"dropped (no grade>=2 judgment): {built['unanchored_queries']}")
    print(f"pool sha256 {pool_sha[:12]}…  silver sha256 {silver_sha[:12]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
