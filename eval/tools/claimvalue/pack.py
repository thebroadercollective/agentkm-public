"""Lane CV pack model: a broad multi-family question and its CHECKLIST (PLAN rev 1.2 §A.2-A.5).

Pure functions only (tested without a database or the model plane):

* :class:`Fact` / :class:`Question` — the authored record (text-bearing: lives under ``local-only/``);
* :func:`verify_fact_span` — the VERBATIM-AGAINST-SOURCE check of a fact's quote at its canonical span (the legitimate
  OI-487 class: a deterministic comparison with the SOURCE, never with LLM output);
* :func:`priority_class` / :func:`fact_class` — the R-114-5/6/8/9 language-pair class per FACT (§A.3), with the
  pre-registered multi-language rule (the highest-priority class among the passages the author cited);
* :func:`s1_screen` — the deterministic "not answerable from one passage" refusal (§A.5 S1): the facts span >= 3 families
  and no single chunk holds the spans of more than floor(K/2) of the K facts.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

FIRST_CLASS_RETRIEVAL = frozenset(
    {"en", "ru", "zh", "es"}
)  # R-110-4 / R-114-5: the retrieval first-class set
PClass = Literal["P1", "P2", "P3"]
_RANK: dict[str, int] = {"P1": 1, "P2": 2, "P3": 3}
MIN_FAMILIES = (
    3  # the PILOT floor; the MAIN pack's per-question evidence floor is 4 families (R-116-7, r2)
)
MIN_FAMILIES_MAIN = 4
MIN_FACTS, MAX_FACTS = 3, 8


@dataclass(frozen=True)
class Source:
    """One passage the author cited for a fact: document sha256, canonical span, the quoted text, its language."""

    doc_sha256: str
    char_start: int
    char_end: int
    quote: str
    language: str


@dataclass(frozen=True)
class Fact:
    fact_id: str
    statement: str
    sources: tuple[Source, ...]
    disagreement: bool = False


@dataclass(frozen=True)
class Question:
    qid: str
    question: str
    language: str
    stratum: Literal["C", "R"]
    facts: tuple[Fact, ...]
    seed_ids: tuple[str, ...] = field(default=())


class PackError(ValueError):
    """An authored record the pack refuses (counted by class, never silently dropped)."""


def verify_fact_span(src: Source, canon_text: str) -> bool:
    """True iff the canonical text holds ``src.quote`` EXACTLY at ``[char_start, char_end)`` (code-point offsets)."""
    if src.char_start < 0 or src.char_end <= src.char_start or src.char_end > len(canon_text):
        return False
    return canon_text[src.char_start : src.char_end] == src.quote


def priority_class(question_language: str, evidence_language: str) -> PClass:
    """R-114-5/6/8/9: P1 en question x first-class evidence; P2 en question x other/und/mixed evidence, and a non-en
    question x non-en evidence; P3 a non-en question x English evidence."""
    if question_language == "en":
        return "P1" if evidence_language in FIRST_CLASS_RETRIEVAL else "P2"
    return "P3" if evidence_language == "en" else "P2"


def fact_class(question_language: str, fact: Fact) -> PClass:
    """The HIGHEST-priority class among the fact's cited passages (PLAN §A.3, pre-registered)."""
    if not fact.sources:
        raise PackError(f"fact {fact.fact_id} has no source")
    return min(
        (priority_class(question_language, s.language) for s in fact.sources), key=_RANK.__getitem__
    )


def facts_by_class(q: Question) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for f in q.facts:
        out.setdefault(fact_class(q.language, f), []).append(f.fact_id)
    return out


@dataclass(frozen=True)
class S1Result:
    ok: bool
    reason: str
    families: int
    max_facts_in_one_chunk: int
    k: int


def s1_screen(
    q: Question,
    family_of: Callable[[str], str],
    holding_chunks: Mapping[tuple[str, int, int], Sequence[str]],
    *,
    min_families: int = MIN_FAMILIES,
) -> S1Result:
    """§A.5 S1. ``holding_chunks`` maps (doc_sha256, char_start, char_end) of a source span -> the ids of every chunk
    whose canonical range CONTAINS it (read READ ONLY from the clone by the caller). A fact is "in" a chunk when ANY of
    its sources lies inside that chunk."""
    k = len(q.facts)
    if not MIN_FACTS <= k <= MAX_FACTS:
        return S1Result(False, f"facts {k} outside [{MIN_FACTS}, {MAX_FACTS}]", 0, 0, k)
    fams = {family_of(s.doc_sha256) for f in q.facts for s in f.sources}
    per_chunk: Counter[str] = Counter()
    for f in q.facts:
        chunks = {
            c
            for s in f.sources
            for c in holding_chunks.get((s.doc_sha256, s.char_start, s.char_end), ())
        }
        for c in chunks:
            per_chunk[c] += 1
    worst = max(per_chunk.values(), default=0)
    if len(fams) < min_families:
        return S1Result(False, f"families {len(fams)} < {min_families}", len(fams), worst, k)
    if worst > k // 2:
        return S1Result(
            False, f"one chunk holds {worst} of {k} facts (> {k // 2})", len(fams), worst, k
        )
    return S1Result(True, "ok", len(fams), worst, k)
