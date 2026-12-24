"""OI-487 W13 (session 108, lane D) — the CLASS-EXAMPLE HOLD at resolve's claim-staging choke point.

**The class this exists for.** A source states a requirement or value for a CLASS of things
("the efficiency of equipment of class «centrifugal pump» shall be 70 %", "任何离心泵的效率约 85 %")
and mentions a specific product only as an ILLUSTRATION ("В качестве примера здесь
рассматривается насос Насос-3000"). The extractor sometimes pins the class statement on the
illustrative instance, storing a FALSE fact about a real entity — which can then mint a false
tension against that entity's real value. It was the only class in the session-108 T1 classifier
sample that stores a false fact (``eval/reports/session-108/t1diag/classifier/REPORT.txt``,
T1D-029/030 REAL_ERROR major, T1D-051 SPURIOUS).

**The rule — SOURCE text only** (``never key on LLM free text``, CLAUDE.md session 108). A claim is
HELD iff, reading the claim's chunk text:

  1. its entity surface OCCURS in the chunk (casefold containment — the surface is only LOCATED
     in the source, never compared to anything for equality; a surface that is not found is
     "not evaluable" and passes, counted);
  2. EVERY chunk sentence that carries the entity carries an EXAMPLE marker; and
  3. some sentence of the claim's quote that does NOT carry the entity carries a CLASS marker.

**Disposition: HOLD ADVISORY, never re-attach** (split over merge, invariant 4 — re-attaching would
change the claim's identity on a lexicon's say-so). Advisory claims are excluded from the structured
contradiction join (``km.claims.contradict``), so a held claim cannot mint a tension.

**It ships DARK** (``[claims].write_time_class_example_hold``, km.toml-only, code default FALSE).
The verdict is computed in EVERY lever state and a census row is written per resolved document, so
the first deploy shows what the guard WOULD hold. The lexicons below are fitted to the synthetic
extraction gold's template and their real-text miss / false-hold rates are READINGS owed by the
lane-D D4 label read (eval/reports/session-108/lanes/d/PLAN.txt) — the switch is the owner's act on
that packet, never a default.

**What it cannot reach.** The mint is ``INSERT … ON CONFLICT (claim_id) DO NOTHING``: a claim a
previous resolve already minted is not re-stamped by a re-resolve, so the guard acts on FRESH mints
(the Wave 9 re-ingest, ``km reextract``).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from km.common.config import cfg_value

#: The km.toml key, dotted. Outside the admin-editable key/prefix sets (``claims.``), and resolve
#: reads the RAW toml — so km.toml + a full restart is the only path, like every claims.* lever.
CONFIG_KEY = "claims.write_time_class_example_hold"
CONFIG_KEYS = (CONFIG_KEY,)

#: Code default: DARK.
HOLD_DEFAULT: bool = False

#: Stamped into the audit ref so a row says which rule wrote it.
VERSION = "class-example-hold-v1.2"

#: The audit action — ONE row per resolved document, in every lever state.
AUDIT_ACTION = "claim.class_example_hold"

#: The advisory_reason value a held claim carries (``km.claims.advisory_reason`` is a free text[]).
ADVISORY_REASON = "class_example"

#: Bounded examples on the audit row.
MAX_EXAMPLES = 6

# --------------------------------------------------------------------------- the lexicon

#: EXAMPLE markers — the sentence introduces its entity as an illustration. en / ru / zh.
EXAMPLE_TERMS: tuple[str, ...] = (
    r"в качестве примера",
    r"для наглядности",
    r"например",
    r"к примеру",
    r"на примере",
    r"в качестве иллюстрации",
    r"for example",
    r"for instance",
    r"e\.g\.",
    r"as an example",
    r"for illustration",
    r"illustrated against",
    r"is illustrated",
    # v1.1 (lane D phase 2): the en gold template the W12 fix newly lets through — read on the
    # recovered-claims list (eval/reports/session-108/lanes/d/d1/recovered_list.txt #17/#43/#68).
    r"worked example",
    r"serves as (?:the|an?) example",
    r"used as (?:the|an?) example",
    r"为例",
    r"例如",
    r"比如",
    r"举例",
)

#: CLASS markers — the sentence states something about a class / "any" / "all" members.
CLASS_TERMS: tuple[str, ...] = (
    r"класса\s*«",
    r"класса\s+\"",
    r"типа\s*«",
    r"оборудовани[яе]\s+класса",
    r"для\s+(?:любого|любой|любых|всех)\b",
    r"любо[йгм]\w*\b",
    r"\bany\b",
    r"\ball\s+\w+\s+of\s+(?:class|type)\b",
    r"\bof\s+(?:class|type)\s+[\"«']",
    r"\bclass\s+of\b",
    r"\b(?:of|for)\s+the\s+[\w\s-]{1,40}?\bclass\b",
    r"\bof\s+this\s+class\b",
    r"任何",
    r"所有",
    r"一切",
    r"凡是",
    r"各类",
    r"各种",
)

_EXAMPLE_RE = re.compile("(" + "|".join(EXAMPLE_TERMS) + ")", re.IGNORECASE)
_CLASS_RE = re.compile("(" + "|".join(CLASS_TERMS) + ")", re.IGNORECASE)

#: Sentence boundaries: CJK terminal punctuation; ``.!?`` FOLLOWED BY WHITESPACE unless the word
#: before the dot is a known abbreviation; a newline. A dot inside a token ("2.5", "15.11.2024")
#: is never a boundary (the v0 prototype's ``[^.!?]+`` class cut inside 117 of 476 gold passages,
#: eval/reports/session-108/lanes/d/probes/p07_splitter_smoke.v0.out.txt).
ABBREVIATIONS: frozenset[str] = frozenset(
    {
        "e.g",
        "i.e",
        "etc",
        "vs",
        "fig",
        "no",
        "т.е",
        "т.д",
        "т.п",
        "т.н",
        "г",
        "см",
        "рис",
        "стр",
        "табл",
        "др",
    }
)
_BOUND_RE = re.compile(r"[。！？]|[.!?](?=\s)|\n")
_TAIL_WORD_RE = re.compile(r"([\w.]+)$")


def lexicon_sha256() -> str:
    """Digest of the lexicons + abbreviation list — an edit is visible in the ledger."""
    body = "\n".join((*EXAMPLE_TERMS, "--", *CLASS_TERMS, "--", *sorted(ABBREVIATIONS)))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def enabled(cfg: dict) -> bool:
    return bool(cfg_value(cfg, CONFIG_KEY, HOLD_DEFAULT))


# --------------------------------------------------------------------------- the decision


def sentences(text: str) -> list[tuple[int, int]]:
    """(start, end) of each non-blank sentence of ``text``."""
    out: list[tuple[int, int]] = []
    start = 0
    for m in _BOUND_RE.finditer(text):
        end = m.end()
        if m.group() == ".":
            word = _TAIL_WORD_RE.search(text[start : m.start()])
            if word and word.group(1).casefold() in ABBREVIATIONS:
                continue
        if text[start:end].strip():
            out.append((start, end))
        start = end
    if text[start:].strip():
        out.append((start, len(text)))
    return out


def _occurrences(text: str, needle: str) -> list[int]:
    t, n = text.casefold(), needle.casefold().strip()
    if not n:
        return []
    out: list[int] = []
    i = t.find(n)
    while i != -1:
        out.append(i)
        i = t.find(n, i + 1)
    return out


@dataclass(frozen=True, slots=True)
class Verdict:
    hold: bool
    reason: str


REASONS = (
    "hold_class_statement_on_example_entity",
    "entity_not_in_chunk",
    "quote_not_in_chunk",
    "entity_sentence_unresolved",
    "class_marked_but_entity_not_example_only",
    "no_class_marked_entity_free_sentence",
)


def decide(chunk_text: str, quote: str, entity_surface: str) -> Verdict:
    """The pure rule (module docstring). Never raises.

    ONE string (branch review F2): the entity occurrences, the quote position, the sentence spans
    and the marker searches all run on ``chunk_text.casefold()``. casefold is NOT length-preserving
    (the ``ﬁ`` ligature → ``fi``, ``ß`` → ``ss``, ``İ`` → ``i̇``), so an index taken on the casefolded
    text and used against spans of the original drifts into the wrong sentence and flips the
    verdict. Every rule input is case-insensitive already, so reading the casefolded string alone
    changes no verdict on text where casefold preserves length. A quote occurring twice is located
    at its FIRST occurrence (the grounded span is not threaded in; stated, not hidden).
    """
    cf = chunk_text.casefold()
    occ = _occurrences(cf, entity_surface or "")
    if not occ:
        return Verdict(False, "entity_not_in_chunk")
    q = (quote or "").casefold()
    qs = cf.find(q) if q else -1
    if qs == -1:
        return Verdict(False, "quote_not_in_chunk")
    qe = qs + len(q)
    sents = sentences(cf)
    ent_sents = {i for i, (s, e) in enumerate(sents) for o in occ if s <= o < e}
    if not ent_sents:
        return Verdict(False, "entity_sentence_unresolved")
    example_only = all(_EXAMPLE_RE.search(cf[sents[i][0] : sents[i][1]]) for i in ent_sents)
    class_free = [
        i
        for i, (s, e) in enumerate(sents)
        if s < qe and e > qs and i not in ent_sents and _CLASS_RE.search(cf[s:e])
    ]
    if class_free and example_only:
        return Verdict(True, "hold_class_statement_on_example_entity")
    if class_free:
        return Verdict(False, "class_marked_but_entity_not_example_only")
    return Verdict(False, "no_class_marked_entity_free_sentence")


# --------------------------------------------------------------------------- the census


@dataclass
class ClassExampleReport:
    """Per-document tally → the ``claim.class_example_hold`` audit ref. Pure and DB-free."""

    seen: int = 0
    would_hold: int = 0
    held: int = 0
    by_reason: dict[str, int] = field(default_factory=dict)
    examples: list[dict] = field(default_factory=list)
    flags: dict[str, bool] = field(default_factory=dict)

    def configure(self, *, hold: bool) -> None:
        self.flags = {"hold": bool(hold)}

    def record(self, claim: dict, verdict: Verdict, *, applied: bool) -> None:
        self.seen += 1
        self.by_reason[verdict.reason] = self.by_reason.get(verdict.reason, 0) + 1
        if verdict.hold:
            self.would_hold += 1
            if applied:
                self.held += 1
            if len(self.examples) < MAX_EXAMPLES:
                self.examples.append(
                    {
                        "claim_id": str(claim.get("claim_id")),
                        "chunk_id": str(claim.get("chunk_id")),
                        "applied": bool(applied),
                    }
                )

    def should_audit(self) -> bool:
        """ALWAYS — one row per resolved document (the dense-marker lesson of OI-430 review F5:
        the class is rare, so a row keyed on ``would_hold > 0`` would fall out of the probe's
        window and read a standing WARN with the guard on and working)."""
        return True

    def audit_ref(self, *, doc_id: Any, run_id: Any, rv: str) -> dict:
        return {
            "doc_id": str(doc_id),
            "run_id": str(run_id) if run_id else None,
            "resolver_version": rv,
            "class_example_hold_version": VERSION,
            "lexicon_sha256": lexicon_sha256(),
            "flags": dict(self.flags),
            "seen": self.seen,
            "would_hold": self.would_hold,
            "held": self.held,
            "by_reason": dict(self.by_reason),
            "examples": list(self.examples),
        }


#: The staging-record key the mint reads (never persisted as a column; it becomes the reason).
RECORD_KEY = "class_example_hold"


def apply_to_staged(
    staged_claims: list[dict],
    chunk_texts: dict[str, str],
    *,
    hold_enabled: bool,
    report: ClassExampleReport,
) -> None:
    """Decide every staged claim IN PLACE: set ``rec[RECORD_KEY] = True`` on a held claim when the
    lever is on; always record the verdict. A claim whose chunk text is unavailable is recorded as
    ``quote_not_in_chunk`` (not evaluable) and never held."""
    report.configure(hold=hold_enabled)
    for rec in staged_claims:
        text = chunk_texts.get(str(rec.get("chunk_id")))
        if text is None:
            verdict = Verdict(False, "quote_not_in_chunk")
        else:
            verdict = decide(
                text, str(rec.get("quote") or ""), str(rec.get("entity_surface") or "")
            )
        applied = bool(verdict.hold and hold_enabled)
        if applied:
            rec[RECORD_KEY] = True
        report.record(rec, verdict, applied=applied)
