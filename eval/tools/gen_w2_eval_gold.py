#!/usr/bin/env python3
"""Deterministic W2 retrieval + task gold generator (session 33, Task 2).

Derives the two missing km-eval suites — ``retrieval`` (340 queries,
:data:`PER_STRATUM` = 85 per language pair since session 35, ``f9477fb4``; the
session-33 build emitted 25 per pair) and ``task`` (30 questions: 10 point / 6
synthesis / 8 contradiction / 6 scaffolding) — from the W2 synthetic run corpus's OWN ground
truth, with **no human and no LLM anywhere in the authoring loop** (R14; the
plan's global constraint is deliberately stronger than R14 requires so the T1
"synthetic-by-construction" label stays trivially auditable).

Inputs, all under ``eval/synthetic-run/``:

* ``worldspec.json`` — facts / entities / attributes / anomalies / documents;
* ``gold/extraction/passages.jsonl`` — the passage gold emitted by
  ``generate_corpus.py`` in the SAME pass that rendered the documents, so its
  claim spans are exact by construction;
* ``gold/crosslingual/twins.jsonl`` — cross-script twin registry, used only to
  PREFER twin-backed facts in the cross-language strata;
* ``manifest-generated.json`` — the 98 ``format:"text"`` corpus documents
  (the frame every judgment and citation is expressed in);
* ``docs/**`` — the raw source files. **All offsets are in the RAW source-file
  frame**, which is what ``km.evalx.goldset`` validates against and what the
  live retrieval adapter re-locates.

Fact -> span binding (the load-bearing step): passage claims carry no fact
ids, so the primary path is a deterministic **surface join** on
``(entity_surface, attribute_surface, value_raw)`` restricted to the fact's
own carrier documents; absolute offsets are ``passage.doc_char_start +
claim.span.char_start/end``. Unjoined facts fall back to a *unique* verbatim
search for ``value_raw`` in the raw doc text and are dropped (with a logged
reason) when that is ambiguous. The run aborts below
:data:`MIN_BIND_RATE` — a silently under-bound gold set would understate
recall for reasons that have nothing to do with the engine.

CLI::

    gen_w2_eval_gold.py --emit retrieval [--root eval/synthetic-run] [--out FILE]
    gen_w2_eval_gold.py --emit task      [--root eval/synthetic-run] [--out FILE]

Output is JSONL on stdout (or ``--out``) in the exact ``RetrievalQuery`` /
``TaskQuestion`` shapes; a summary block (per-stratum counts, bind statistics,
the seed) goes to stderr. Everything is seeded by the in-code constant
:data:`SEED` and carries no wall-clock field, so reruns are byte-identical
(the ``generate_corpus.py`` convention).

**Which packs this emits — and which it does NOT (OI-388).** Its output is
the W2 pair committed under ``eval/synthetic-run/gold/``:
``retrieval/queries.jsonl`` (manifest ``1.1.0-w2``, 340 rows) and
``task/questions.jsonl`` (``1.0.0-w2``, 30 rows). Re-running both ``--emit``
modes with the default ``--root`` reproduces those two files BYTE-IDENTICALLY
(probe ``eval/reports/session-105/lane-x/30-oi388-probe.txt``). It is NOT the
source of ``eval/gold/retrieval/`` (108 rows) or ``eval/gold/task/`` (32 rows):
those are the Wave-1 packs committed 2026-07-06 (``5d7bab63``/``51e23828``),
six weeks before this module existed, judged against the Wave-1 corpus under
``eval/corpus/`` (0 of their judged/cited documents exist under
``eval/synthetic-run/``). Neither those two packs nor this module's two carry
the D-IMPL-228 ``synthetic, Fable-revalidated`` label — D-IMPL-228 revalidated
extraction, contradiction and resolution only. **Never point ``--out`` at
``eval/gold/``**: it would replace the Wave-1 packs with a pack over a
different corpus, and ``tests/unit/eval_tools/test_gen_w2_eval_gold.py``
pins the committed ``eval/gold`` files by round trip, not by regeneration.

Repo script, not part of the shipped ``km`` package. No network (NFR-1), no
database, no model calls.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = REPO_ROOT / "eval" / "synthetic-run"

#: The one seed for every shuffle in this module. Changing it re-draws the gold.
SEED = 20260817

#: Abort below this fact->span bind rate (plan Task 2 step 1).
MIN_BIND_RATE = 0.90

#: Emission order of the retrieval strata and the per-stratum quota.
STRATA: tuple[tuple[str, str], ...] = (
    # (pair, query language) — the pair's second half is the DOC language.
    ("en-en", "en"),
    ("en-ru", "en"),
    ("ru-en", "ru"),
    ("ru-ru", "ru"),
)
PER_STRATUM = 85

#: Task quotas (plan Task 2 step 3).
TASK_QUOTAS: dict[str, int] = {"point": 10, "synthesis": 6, "contradiction": 8, "scaffolding": 6}

#: At most this many grade-2 spans per query (keeps the recall denominator
#: honest and the gold file small; selection is deterministic, not sampled).
MAX_GRADE2 = 4

_SOURCE_TYPE_RU = {
    "chat": "переписка",
    "email": "письмо",
    "contract": "договор",
    "standard": "стандарт",
    "techdoc": "техническая документация",
    "paper": "статья",
    "textbook": "учебник",
    "spreadsheet": "таблица",
    "code": "исходный код",
}
_SOURCE_TYPE_EN = {
    "chat": "watch chat",
    "email": "email thread",
    "contract": "contract",
    "standard": "standard",
    "techdoc": "technical document",
    "paper": "paper",
    "textbook": "textbook",
    "spreadsheet": "spreadsheet",
    "code": "source file",
}


# ---------------------------------------------------------------------------
# world loading
# ---------------------------------------------------------------------------


@dataclass
class World:
    """Every input artifact, plus the derived indexes the builders need."""

    root: Path
    facts: dict[str, dict]
    entities: dict[str, dict]
    attributes: dict[str, dict]
    anomalies: list[dict]
    documents: dict[str, dict]  # worldspec documents, keyed by path
    manifest: dict[str, dict]  # corpus manifest entries (text docs only)
    passages: list[dict]
    twin_fact_ids: set[str]
    _text_cache: dict[str, str] = field(default_factory=dict, repr=False)

    def doc_text(self, doc: str) -> str:
        cached = self._text_cache.get(doc)
        if cached is None:
            cached = (self.root / doc).read_text(encoding="utf-8")
            self._text_cache[doc] = cached
        return cached

    def doc_language(self, doc: str) -> str:
        return str(self.manifest[doc]["language"])

    def text_facts(self) -> list[dict]:
        """Facts wholly carried on ``format:"text"`` corpus documents, id-sorted."""
        out = [
            f
            for f in self.facts.values()
            if f.get("docs") and all(d in self.manifest for d in f["docs"])
        ]
        return sorted(out, key=lambda f: f["id"])

    def fact_languages(self, fact: dict) -> set[str]:
        return {self.doc_language(d) for d in fact["docs"]}

    def entity_surface(self, entity_id: str, language: str) -> str:
        """Display surface for a query/answer in ``language`` (alias-first for RU)."""
        entity = self.entities[entity_id]
        if language == "ru":
            for alias in entity.get("aliases", []):
                if alias.get("language") == "ru":
                    return str(alias["alias"])
        return str(entity["canonical_name"])

    def entity_match_surfaces(self, entity_id: str, language: str) -> set[str]:
        """Normalized surfaces a passage claim may use for this entity."""
        entity = self.entities[entity_id]
        out = {str(entity["canonical_name"])}
        for alias in entity.get("aliases", []):
            if alias.get("language") == language:
                out.add(str(alias["alias"]))
        return {_norm(s) for s in out}

    def attribute_surface(self, attribute: str, language: str) -> str:
        return str(self.attributes[attribute]["surface"][language])

    def unit_tokens(self, attribute: str) -> set[str]:
        """Trailing unit tokens seen for a quantity attribute across languages."""
        if self.attributes[attribute].get("value_type") != "quantity":
            return set()
        tokens = set()
        for fact in self.facts.values():
            if fact["attribute"] != attribute:
                continue
            parts = str(fact["value_raw"]).split()
            if len(parts) >= 2 and not _has_digit(parts[-1]):
                tokens.add(parts[-1])
        return tokens


def _norm(text: str) -> str:
    return " ".join(text.split()).strip().lower()


def _has_digit(text: str) -> bool:
    return any(ch.isdigit() for ch in text)


def load_world(root: Path | str = DEFAULT_ROOT) -> World:
    root = Path(root)
    spec = json.loads((root / "worldspec.json").read_text(encoding="utf-8"))
    manifest_doc = json.loads((root / "manifest-generated.json").read_text(encoding="utf-8"))
    passages = [
        json.loads(line)
        for line in (root / "gold" / "extraction" / "passages.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    twin_fact_ids: set[str] = set()
    twins_path = root / "gold" / "crosslingual" / "twins.jsonl"
    if twins_path.is_file():
        for line in twins_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            twin = json.loads(line)
            for ids in (twin.get("facts") or {}).values():
                twin_fact_ids.update(ids)
    return World(
        root=root,
        facts={f["id"]: f for f in spec["facts"]},
        entities={e["id"]: e for e in spec["entities"]},
        attributes={a["name"]: a for a in spec["attributes"]},
        anomalies=list(spec["anomalies"]),
        documents={d["path"]: d for d in spec["documents"]},
        manifest={d["path"]: d for d in manifest_doc["documents"]},
        passages=passages,
        twin_fact_ids=twin_fact_ids,
    )


# ---------------------------------------------------------------------------
# fact -> span binding
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True)
class Span:
    """An absolute span in a raw corpus file, with the text it must slice out."""

    doc: str
    char_start: int
    char_end: int
    quote: str


def locate_verbatim(text: str, needle: str) -> tuple[int, int] | None:
    """``(start, end)`` of ``needle`` in ``text`` iff it occurs exactly once.

    The uniqueness requirement is not fussiness: an ambiguous span is DROPPED
    by the live retrieval adapter (``AmbiguousSpanError``), so a gold row built
    on one silently loses its judgment at scoring time.
    """
    if not needle:
        return None
    first = text.find(needle)
    if first < 0 or text.find(needle, first + 1) >= 0:
        return None
    return first, first + len(needle)


def bind_facts(world: World) -> tuple[dict[str, list[Span]], dict[str, Any]]:
    """Bind every text-carried worldspec fact to its claim spans.

    Primary path: surface-join the fact onto the extraction-gold claims of its
    own carrier documents on ``(entity_surface, attribute_surface, value_raw)``.
    ``value_raw`` matches exactly or as the substantive tail of a hedged claim
    value ("roughly 6 moves/h" carries the fact's "6 moves/h"). Fallback:
    unique verbatim search. Drops are enumerated in the stats, never silent.
    """
    by_doc: dict[str, list[dict]] = {}
    for passage in world.passages:
        by_doc.setdefault(passage["doc"], []).append(passage)

    bindings: dict[str, list[Span]] = {}
    dropped: list[dict[str, str]] = []
    via_join = 0
    via_fallback = 0
    candidates = world.text_facts()

    for fact in candidates:
        spans: list[Span] = []
        attribute = fact["attribute"]
        value_raw = _norm(str(fact["value_raw"]))
        for doc in fact["docs"]:
            language = world.doc_language(doc)
            want_attr = _norm(world.attribute_surface(attribute, language))
            want_ents = world.entity_match_surfaces(fact["entity"], language)
            for passage in by_doc.get(doc, []):
                for claim in passage.get("claims", []):
                    if _norm(str(claim["attribute_surface"])) != want_attr:
                        continue
                    if _norm(str(claim["entity_surface"])) not in want_ents:
                        continue
                    claim_value = _norm(str(claim["value_raw"]))
                    if claim_value != value_raw:
                        if not claim_value.endswith(value_raw):
                            continue
                        # token boundary: "16 moves/h" must not bind "6 moves/h"
                        if claim_value[-len(value_raw) - 1].isalnum():
                            continue
                    span = claim["span"]
                    start = int(passage["doc_char_start"]) + int(span["char_start"])
                    end = int(passage["doc_char_start"]) + int(span["char_end"])
                    spans.append(Span(doc=doc, char_start=start, char_end=end, quote=span["quote"]))
        if spans:
            via_join += 1
        else:
            for doc in fact["docs"]:
                found = locate_verbatim(world.doc_text(doc), str(fact["value_raw"]))
                if found is not None:
                    spans.append(
                        Span(
                            doc=doc,
                            char_start=found[0],
                            char_end=found[1],
                            quote=str(fact["value_raw"]),
                        )
                    )
            if spans:
                via_fallback += 1
            else:
                dropped.append(
                    {
                        "fact": fact["id"],
                        "reason": "no surface-join claim and no unique verbatim value_raw",
                    }
                )
                continue
        bindings[fact["id"]] = sorted(set(spans))

    considered = len(candidates)
    bound = len(bindings)
    stats: dict[str, Any] = {
        "facts_considered": considered,
        "bound": bound,
        "bound_via_surface_join": via_join,
        "bound_via_verbatim_fallback": via_fallback,
        "dropped": dropped,
        "bind_rate": (bound / considered) if considered else 0.0,
    }
    if stats["bind_rate"] < MIN_BIND_RATE:
        raise RuntimeError(
            f"fact->span bind rate {stats['bind_rate']:.3f} below floor {MIN_BIND_RATE}: "
            f"{len(dropped)} of {considered} facts unbound"
        )
    return bindings, stats


# ---------------------------------------------------------------------------
# retrieval suite
# ---------------------------------------------------------------------------


@dataclass
class Judgment:
    doc: str
    char_start: int
    char_end: int
    grade: int
    quote: str  # generator-side assertion material; NOT part of the gold row

    def row(self) -> dict[str, Any]:
        return {
            "doc": self.doc,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "grade": self.grade,
        }


@dataclass
class RetrievalItem:
    id: str
    query: str
    language: str
    pair: str
    judgments: list[Judgment]
    fact_id: str

    def row(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "query": self.query,
            "language": self.language,
            "pair": self.pair,
            "judgments": [j.row() for j in self.judgments],
        }


# Query templates, keyed by (language, value_type). The variant is chosen by a
# stable hash of the fact id, so 100 queries do not share one stem while the
# emission stays fully deterministic. The RU forms deliberately quote the
# entity in the nominative after a preposition ("для «X»") rather than
# declining it — a wrong case is a retrieval artifact, not a language test.
_TEMPLATES: dict[tuple[str, str], tuple[str, ...]] = {
    ("en", "quantity"): (
        "What is the {attr} of {entity}?",
        "What {attr} is specified for {entity}?",
        "{entity}: what value is recorded for the {attr}?",
    ),
    ("en", "date"): (
        "What is the {attr} of {entity}?",
        "Which date is recorded as the {attr} for {entity}?",
    ),
    ("en", "enum"): (
        "What {attr} is recorded for {entity}?",
        "Which {attr} applies to {entity}?",
    ),
    ("ru", "quantity"): (
        "Какое значение параметра «{attr}» указано для «{entity}»?",
        "Какое значение параметра «{attr}» зафиксировано для «{entity}»?",
        "«{attr}» — какое значение указано для «{entity}»?",
    ),
    ("ru", "date"): (
        "Какая дата указана как «{attr}» для «{entity}»?",
        "Какое значение параметра «{attr}» указано для «{entity}»?",
    ),
    ("ru", "enum"): (
        "Какое значение параметра «{attr}» указано для «{entity}»?",
        "Что зафиксировано в документации как «{attr}» для «{entity}»?",
    ),
}


def _stable_index(key: str, modulus: int) -> int:
    """Deterministic small index from a string (no PYTHONHASHSEED dependence)."""
    total = 0
    for ch in key:
        total = (total * 131 + ord(ch)) % 1_000_003
    return total % modulus


def _query_text(world: World, fact: dict, language: str) -> str:
    attribute = world.attributes[fact["attribute"]]
    value_type = str(attribute.get("value_type") or "quantity")
    variants = _TEMPLATES.get((language, value_type)) or _TEMPLATES[(language, "quantity")]
    template = variants[_stable_index(fact["id"], len(variants))]
    return template.format(
        attr=world.attribute_surface(fact["attribute"], language),
        entity=world.entity_surface(fact["entity"], language),
    )


def _seeded_order(items: Iterable[dict], seed_tag: str) -> list[dict]:
    """Id-sorted then seeded-shuffled — deterministic, but not corpus-ordered."""
    ordered = sorted(items, key=lambda f: f["id"])
    rng = random.Random(f"{SEED}:{seed_tag}")
    rng.shuffle(ordered)
    return ordered


def build_retrieval(world: World) -> tuple[list[RetrievalItem], dict[str, Any]]:
    """The 100-query retrieval suite: 25 per language pair, 0 visual."""
    bindings, bind_stats = bind_facts(world)
    facts = [f for f in world.text_facts() if f["id"] in bindings]

    # Facts on EN-only / RU-only documents. A "pair" is (query language, doc
    # language): the cross strata therefore draw from the OPPOSITE-language
    # pool, which is what makes their judgments cross by construction.
    en_docs = [f for f in facts if world.fact_languages(f) == {"en"}]
    ru_docs = [f for f in facts if world.fact_languages(f) == {"ru"}]

    def take(pool: list[dict], tag: str, prefer_twins: bool, used: set[str]) -> list[dict]:
        ordered = [f for f in _seeded_order(pool, tag) if f["id"] not in used]
        if prefer_twins:
            ordered = [f for f in ordered if f["id"] in world.twin_fact_ids] + [
                f for f in ordered if f["id"] not in world.twin_fact_ids
            ]
        chosen = ordered[:PER_STRATUM]
        if len(chosen) < PER_STRATUM:
            raise RuntimeError(f"stratum {tag}: only {len(chosen)} candidates, need {PER_STRATUM}")
        used.update(f["id"] for f in chosen)
        return chosen

    used: set[str] = set()
    # Cross strata pick first (and twin-first) so the scarcer, more valuable
    # candidates are never consumed by the same-language strata.
    selected: dict[str, list[dict]] = {
        "en-ru": take(ru_docs, "en-ru", True, used),
        "ru-en": take(en_docs, "ru-en", True, used),
        "en-en": take(en_docs, "en-en", False, used),
        "ru-ru": take(ru_docs, "ru-ru", False, used),
    }

    # (entity, attribute) -> facts, for grade-2 neighbours.
    by_key: dict[tuple[str, str], list[dict]] = {}
    for fact in facts:
        by_key.setdefault((fact["entity"], fact["attribute"]), []).append(fact)

    items: list[RetrievalItem] = []
    counter = 0
    for pair, query_language in STRATA:
        doc_language = pair.split("-")[1]
        for fact in selected[pair]:
            counter += 1
            own = [s for s in bindings[fact["id"]] if world.doc_language(s.doc) == doc_language]
            judgments = [Judgment(s.doc, s.char_start, s.char_end, 3, s.quote) for s in sorted(own)]
            seen = {(j.doc, j.char_start, j.char_end) for j in judgments}
            neighbours: list[Span] = []
            for other in sorted(
                by_key.get((fact["entity"], fact["attribute"]), []), key=lambda f: f["id"]
            ):
                if other["id"] == fact["id"]:
                    continue
                for span in bindings[other["id"]]:
                    if world.doc_language(span.doc) != doc_language:
                        continue  # cross strata must never judge a same-language doc
                    if (span.doc, span.char_start, span.char_end) in seen:
                        continue
                    seen.add((span.doc, span.char_start, span.char_end))
                    neighbours.append(span)
            for span in sorted(neighbours)[:MAX_GRADE2]:
                judgments.append(Judgment(span.doc, span.char_start, span.char_end, 2, span.quote))
            items.append(
                RetrievalItem(
                    id=f"ret-{counter:04d}",
                    query=_query_text(world, fact, query_language),
                    language=query_language,
                    pair=pair,
                    judgments=judgments,
                    fact_id=fact["id"],
                )
            )

    strata_counts: dict[str, int] = {}
    for item in items:
        strata_counts[item.pair] = strata_counts.get(item.pair, 0) + 1
    stats: dict[str, Any] = {
        "seed": SEED,
        "strata": strata_counts,
        "queries": len(items),
        "judgments": sum(len(i.judgments) for i in items),
        "grade3_judgments": sum(1 for i in items for j in i.judgments if j.grade == 3),
        "grade2_judgments": sum(1 for i in items for j in i.judgments if j.grade == 2),
        "twin_backed_cross_queries": sum(
            1 for i in items if i.pair in ("en-ru", "ru-en") and i.fact_id in world.twin_fact_ids
        ),
        "bind": bind_stats,
    }
    return items, stats


# ---------------------------------------------------------------------------
# task suite
# ---------------------------------------------------------------------------


def value_regex(value_raw: str, unit_tokens: set[str]) -> str:
    """Case-insensitive regex for a ``value_raw``, tolerant of the ways an
    answer may render it: whitespace runs (``14 500``), the RU decimal comma,
    and the EN/RU unit pair (``6 h`` / ``6 ч``) — the alternation pattern the
    existing ``eval/gold/task`` tree already uses.

    The regex ALWAYS matches its own ``value_raw`` (the goldset validator's
    self-validation rule); the generator asserts that per item as well.
    """
    tokens = str(value_raw).split()
    if not tokens:
        return re.escape(str(value_raw))
    parts: list[str] = []
    for index, token in enumerate(tokens):
        last = index == len(tokens) - 1
        if last and len(unit_tokens) > 1 and not _has_digit(token) and token in unit_tokens:
            alternatives = sorted(unit_tokens)
            parts.append("(?:" + "|".join(re.escape(alt) for alt in alternatives) + ")")
            continue
        escaped = re.escape(token)
        if _has_digit(token):
            # ONE pass: a two-step replace would rewrite the comma it had just
            # inserted ("0\.4" -> "0[.,]4" -> "0[.[.,]]4").
            escaped = re.sub(r"\\\.|,", "[.,]", escaped)
        parts.append(escaped)
    return r"\s*".join(parts)


@dataclass
class _FactView:
    """A fact plus the rendering material every task builder needs."""

    fact: dict
    doc: str
    language: str
    entity: str
    attribute: str
    value: str
    source_type: str


def _view(world: World, fact: dict, doc: str) -> _FactView:
    language = world.doc_language(doc)
    return _FactView(
        fact=fact,
        doc=doc,
        language=language,
        entity=world.entity_surface(fact["entity"], language),
        attribute=world.attribute_surface(fact["attribute"], language),
        value=str(fact["value_raw"]),
        source_type=str(world.manifest[doc]["source_type"]),
    )


def _facts_regex(world: World, views: Iterable[_FactView]) -> list[str]:
    return [value_regex(v.value, world.unit_tokens(v.fact["attribute"])) for v in views]


def _check_self_validating(row: dict[str, Any]) -> dict[str, Any]:
    for rx in row["expected_facts"]:
        if re.compile(rx, re.IGNORECASE | re.DOTALL).search(row["gold_answer"]) is None:
            raise RuntimeError(
                f"{row['id']}: expected_facts {rx!r} does not match its own gold_answer"
            )
    return row


def _point_item(world: World, item_id: str, fact: dict) -> dict[str, Any]:
    view = _view(world, fact, fact["docs"][0])
    if view.language == "en":
        question = (
            f"What is the {view.attribute} of {view.entity} according to the "
            f"{_SOURCE_TYPE_EN.get(view.source_type, view.source_type)}?"
        )
        answer = (
            f"The {_SOURCE_TYPE_EN.get(view.source_type, view.source_type)} records the "
            f"{view.attribute} of {view.entity} as {view.value}."
        )
    else:
        question = (
            f"Какое значение параметра «{view.attribute}» указано для «{view.entity}» "
            f"в документации?"
        )
        answer = (
            f"В документе ({_SOURCE_TYPE_RU.get(view.source_type, view.source_type)}) "
            f"для «{view.entity}» параметр «{view.attribute}» указан как {view.value}."
        )
    return _check_self_validating(
        {
            "id": item_id,
            "question": question,
            "language": view.language,
            "kind": "point",
            "gold_answer": answer,
            "expected_facts": _facts_regex(world, [view]),
            "required_citation_docs": [view.doc],
            "required_tensions": [],
        }
    )


def _synthesis_item(
    world: World, item_id: str, views: list[_FactView], language: str
) -> dict[str, Any]:
    head = views[0]
    entity = world.entity_surface(head.fact["entity"], language)
    attribute = world.attribute_surface(head.fact["attribute"], language)
    if language == "en":
        question = (
            f"Compare the {attribute} values recorded for {entity} across the "
            f"EN and RU documentation."
        )
        listed = "; ".join(
            f"{v.value} in the {v.language.upper()} "
            f"{_SOURCE_TYPE_EN.get(v.source_type, v.source_type)}"
            for v in views
        )
        answer = f"The documentation records {listed} — for the {attribute} of {entity}."
    else:
        question = (
            f"Сравните значения параметра «{attribute}» для «{entity}» "
            f"в русско- и англоязычной документации."
        )
        listed = "; ".join(
            f"{v.value} — {_SOURCE_TYPE_RU.get(v.source_type, v.source_type)} "
            f"({v.language.upper()})"
            for v in views
        )
        answer = f"Для параметра «{attribute}» объекта «{entity}» документация даёт: {listed}."
    return _check_self_validating(
        {
            "id": item_id,
            "question": question,
            "language": language,
            "kind": "synthesis",
            "gold_answer": answer,
            "expected_facts": _facts_regex(world, views),
            "required_citation_docs": sorted({v.doc for v in views}),
            "required_tensions": [],
        }
    )


def _contradiction_item(
    world: World, item_id: str, anomaly: dict, views: list[_FactView], language: str
) -> dict[str, Any]:
    head = views[0]
    entity = world.entity_surface(head.fact["entity"], language)
    attribute = world.attribute_surface(head.fact["attribute"], language)
    tension = str(anomaly.get("expected_tension"))
    if language == "en":
        question = (
            f"The documentation disagrees on the {attribute} of {entity}. "
            f"What are the conflicting values and where do they come from?"
        )
        answer = (
            f"One document states {views[0].value} while the other states {views[1].value} "
            f"for the {attribute} of {entity}"
            + (
                ", across the EN and RU sides of the same requirement — an open contradiction "
                "awaiting human adjudication."
                if anomaly.get("cross_language")
                else " — an open contradiction awaiting human adjudication."
            )
        )
        if tension == "hard":
            answer = answer.replace("an open contradiction", "an open hard contradiction")
    else:
        question = (
            f"Документы расходятся в значении параметра «{attribute}» для «{entity}». "
            f"Какие значения противоречат друг другу и откуда они взяты?"
        )
        answer = (
            f"В одном документе указано {views[0].value}, в другом — {views[1].value} "
            f"для параметра «{attribute}» объекта «{entity}»"
            + (
                "; расхождение проходит между русско- и англоязычной версиями и остаётся "
                "открытым до решения человека."
                if anomaly.get("cross_language")
                else "; противоречие остаётся открытым до решения человека."
            )
        )
    expected = _facts_regex(world, views)
    return _check_self_validating(
        {
            "id": item_id,
            "question": question,
            "language": language,
            "kind": "contradiction",
            "gold_answer": answer,
            "expected_facts": expected,
            # The anomaly's OWN doc set is the authority here (an intra-document
            # contradiction legitimately has one carrier); a pole's docs[0] would
            # under-state a multi-doc pole.
            "required_citation_docs": sorted(set(anomaly["docs"])),
            "required_tensions": [str(anomaly["id"])],
        }
    )


def _scaffolding_item(
    world: World, item_id: str, views: list[_FactView], language: str
) -> dict[str, Any]:
    head = views[0]
    entity = world.entity_surface(head.fact["entity"], language)
    attribute = world.attribute_surface(head.fact["attribute"], language)
    if language == "en":
        question = (
            f"I am new to this operation — what {attribute} should I expect for {entity}, "
            f"and which documents actually state it?"
        )
        listed = "; ".join(
            f"{v.value} in the {_SOURCE_TYPE_EN.get(v.source_type, v.source_type)}" for v in views
        )
        answer = (
            f"The documentation states {listed} for the {attribute} of {entity}. "
            f"The surrounding handover scaffold — nicknames, acknowledgements and shift "
            f"filler — asserts no value and must not be cited as the source."
        )
    else:
        question = (
            f"Я только начинаю разбираться: какое «{attribute}» ожидать для «{entity}» "
            f"и в каких документах это действительно указано?"
        )
        listed = "; ".join(
            f"{v.value} — {_SOURCE_TYPE_RU.get(v.source_type, v.source_type)}" for v in views
        )
        answer = (
            f"Для параметра «{attribute}» объекта «{entity}» документация даёт: {listed}. "
            f"Служебные строки вахтенной переписки (позывные, подтверждения приёма, "
            f"дежурные реплики) не содержат значений и не могут служить источником."
        )
    return _check_self_validating(
        {
            "id": item_id,
            "question": question,
            "language": language,
            "kind": "scaffolding",
            "gold_answer": answer,
            "expected_facts": _facts_regex(world, views),
            "required_citation_docs": sorted({v.doc for v in views}),
            "required_tensions": [],
        }
    )


def _is_specific(fact: dict) -> bool:
    """Does this fact's ``value_raw`` make a DISCRIMINATING ``expected_facts`` regex?

    A bare enum such as "approved" matches almost any answer mentioning the
    entity, which would inflate ``fact_score`` without measuring anything.
    Digit-bearing values (quantities, dates) and quoted RU enums do not. This
    is a *preference*, never a filter — the pools degrade gracefully.
    """
    value = str(fact["value_raw"])
    return _has_digit(value) or "«" in value


def _prefer_specific(facts: list[dict]) -> list[dict]:
    """Stable partition: discriminating values first, order otherwise preserved."""
    return [f for f in facts if _is_specific(f)] + [f for f in facts if not _is_specific(f)]


def _is_sterile(world: World, doc: str) -> bool:
    spec_doc = world.documents.get(doc) or {}
    sterility = ((spec_doc.get("render") or {}).get("scaffold_sterility") or {}).get("mode")
    return sterility == "sterile"


def build_task(world: World) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The 30-question task suite: 10 point / 6 synthesis / 8 contradiction / 6 scaffolding."""
    bindings, bind_stats = bind_facts(world)
    facts = [f for f in world.text_facts() if f["id"] in bindings]
    by_id = {f["id"]: f for f in facts}

    by_key: dict[tuple[str, str], list[dict]] = {}
    for fact in facts:
        by_key.setdefault((fact["entity"], fact["attribute"]), []).append(fact)

    used_facts: set[str] = set()
    rows: list[dict[str, Any]] = []
    counter = 0

    def next_id() -> str:
        nonlocal counter
        counter += 1
        return f"task-{counter:04d}"

    # --- point x10: single-doc facts only. provenance_score is
    # intersection-over-required with no OR semantics, so a multi-doc
    # required_citation_docs deflates the score when one citation is
    # legitimately enough (plan Task 2 fix 6). 5 EN + 5 RU.
    # Anomaly-pole facts are excluded: a point question over a contested pole has
    # two documented answers, so a single gold value is wrong-by-construction
    # (Fable review fix 1; an-f7-002's poles produced byte-identical questions
    # with mutually exclusive gold answers before this filter).
    anomaly_pole_ids = {fid for a in world.anomalies for fid in (a.get("fact_ids") or [])}
    point_pool = [f for f in facts if len(f["docs"]) == 1 and f["id"] not in anomaly_pole_ids]
    for language, quota in (("en", 5), ("ru", 5)):
        pool = [f for f in point_pool if world.doc_language(f["docs"][0]) == language]
        ordered = _prefer_specific(
            [f for f in _seeded_order(pool, f"point-{language}") if f["id"] not in used_facts]
        )
        chosen = ordered[:quota]
        if len(chosen) < quota:
            raise RuntimeError(f"point/{language}: only {len(chosen)} candidates, need {quota}")
        for fact in chosen:
            used_facts.add(fact["id"])
            rows.append(_point_item(world, next_id(), fact))

    # --- synthesis x6: (entity, attribute) keys carried in BOTH languages.
    both_language_keys = [
        key
        for key, group in sorted(by_key.items())
        if {world.doc_language(d) for f in group for d in f["docs"]} == {"en", "ru"}
        and len(group) >= 2
    ]
    key_records = [{"id": f"{k[0]}|{k[1]}", "key": k} for k in both_language_keys]
    ordered_keys = [rec["key"] for rec in _seeded_order(key_records, "synthesis")]
    used_keys: set[tuple[str, str]] = set()
    for language, quota in (("en", 3), ("ru", 3)):
        taken = 0
        for key in ordered_keys:
            if taken == quota:
                break
            if key in used_keys:
                continue
            group = sorted(by_key[key], key=lambda f: f["id"])
            if any(f["id"] in used_facts for f in group):
                continue
            views = [_view(world, f, f["docs"][0]) for f in group]
            if len({v.language for v in views}) < 2:
                continue
            views = sorted(views, key=lambda v: (v.language, v.fact["id"]))[:4]
            used_keys.add(key)
            used_facts.update(v.fact["id"] for v in views)
            rows.append(_synthesis_item(world, next_id(), views, language))
            taken += 1
        if taken < quota:
            raise RuntimeError(f"synthesis/{language}: only {taken} candidates, need {quota}")

    # --- contradiction x8: worldspec anomalies with a real expected tension,
    # both poles on text docs. >=2 cross_language deliberately (expected-dark
    # per D-IMPL-174 — chosen so the report can SAY so, not by accident).
    eligible = [
        a
        for a in world.anomalies
        if a.get("expected_tension") not in (None, "none")
        and a.get("docs")
        and all(d in world.manifest for d in a["docs"])
        and len(a.get("fact_ids") or []) == 2
        and all(fid in by_id for fid in a["fact_ids"])
    ]
    # A pole pair whose magnitudes AGREE is a scope trap, not a "conflicting
    # values" question — W2's an-f7-008/an-f7-014 diverge only in `scope`
    # ("20 min" on both sides), and asking for the conflicting VALUES there
    # would author a question with a false premise. Excluded, and counted.
    suitable = [
        a
        for a in eligible
        if by_id[a["fact_ids"][0]]["value_raw"] != by_id[a["fact_ids"][1]]["value_raw"]
        and by_id[a["fact_ids"][0]].get("value_norm") != by_id[a["fact_ids"][1]].get("value_norm")
    ]
    suitable_ids = {a["id"] for a in suitable}
    excluded_equal_value = [a["id"] for a in eligible if a["id"] not in suitable_ids]

    def _order_anomalies(pool: list[dict], tag: str) -> list[dict]:
        ordered = _seeded_order(pool, tag)
        specific_ids = {
            a["id"] for a in ordered if all(_is_specific(by_id[f]) for f in a["fact_ids"])
        }
        return [a for a in ordered if a["id"] in specific_ids] + [
            a for a in ordered if a["id"] not in specific_ids
        ]

    cross = _order_anomalies(
        [a for a in suitable if a.get("cross_language")], "contradiction-cross"
    )
    same = _order_anomalies(
        [a for a in suitable if not a.get("cross_language")], "contradiction-same"
    )
    if len(cross) < 4 or len(same) < 4:
        raise RuntimeError(
            f"contradiction: {len(cross)} cross-language / {len(same)} same-language anomalies, "
            f"need >= 4 of each"
        )
    cross_count = 0
    for index, anomaly in enumerate(cross[:4] + same[:4]):
        views = [
            _view(world, by_id[fid], by_id[fid]["docs"][0]) for fid in sorted(anomaly["fact_ids"])
        ]
        language = "en" if index % 2 == 0 else "ru"
        used_facts.update(v.fact["id"] for v in views)
        if anomaly.get("cross_language"):
            cross_count += 1
        rows.append(_contradiction_item(world, next_id(), anomaly, views, language))

    # --- scaffolding x6: orientation questions whose correct answer comes from
    # the asserting documents while the sterile scaffold (chat nicks, fillers,
    # acknowledgements — worldspec `render.scaffold_sterility`) asserts nothing
    # and must be declined. Mirrors eval/gold/task's scaffolding pattern.
    scaffold_records = [
        {"id": f"{k[0]}|{k[1]}", "key": k}
        for k, group in sorted(by_key.items())
        if len(group) >= 2
        and any(_is_sterile(world, d) for f in group for d in f["docs"])
        and not any(f["id"] in used_facts for f in group)
    ]
    scaffold_keys = [rec["key"] for rec in _seeded_order(scaffold_records, "scaffolding")]
    for language, quota in (("en", 4), ("ru", 2)):
        taken = 0
        for key in scaffold_keys:
            if taken == quota:
                break
            group = sorted(by_key[key], key=lambda f: f["id"])
            if any(f["id"] in used_facts for f in group):
                continue
            views = [
                _view(world, f, d)
                for f in group
                for d in f["docs"][:1]
                if world.doc_language(d) == language
            ]
            if len(views) < 2:
                continue
            views = sorted(views, key=lambda v: v.fact["id"])[:3]
            used_facts.update(v.fact["id"] for v in views)
            rows.append(_scaffolding_item(world, next_id(), views, language))
            taken += 1
        if taken < quota:
            raise RuntimeError(f"scaffolding/{language}: only {taken} candidates, need {quota}")

    kinds: dict[str, int] = {}
    for row in rows:
        kinds[row["kind"]] = kinds.get(row["kind"], 0) + 1
    if kinds != TASK_QUOTAS:
        raise RuntimeError(f"task quotas not met: {kinds} != {TASK_QUOTAS}")
    stats: dict[str, Any] = {
        "seed": SEED,
        "kinds": kinds,
        "questions": len(rows),
        "languages": {lang: sum(1 for r in rows if r["language"] == lang) for lang in ("en", "ru")},
        "contradiction_cross_language": cross_count,
        "contradiction_excluded_equal_value": excluded_equal_value,
        "required_docs": sum(len(r["required_citation_docs"]) for r in rows),
        "bind": bind_stats,
    }
    return rows, stats


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def render_jsonl(rows: Iterable[dict[str, Any]]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False, sort_keys=False) + "\n" for row in rows)


def _summary(emit: str, stats: dict[str, Any]) -> str:
    bind = stats["bind"]
    lines = [
        f"# gen_w2_eval_gold --emit {emit}",
        f"#   seed: {SEED}",
    ]
    if emit == "retrieval":
        strata = stats["strata"]
        lines.append(
            "#   strata: " + ", ".join(f"{k}={strata[k]}" for k, _ in STRATA) + ", visual=0"
        )
        lines.append(
            f"#   queries: {stats['queries']}  judgments: {stats['judgments']} "
            f"(grade3={stats['grade3_judgments']}, grade2={stats['grade2_judgments']})"
        )
        lines.append(
            f"#   twin-backed cross queries: {stats['twin_backed_cross_queries']}/{PER_STRATUM * 2}"
        )
    else:
        kinds = stats["kinds"]
        lines.append("#   kinds: " + ", ".join(f"{k}={kinds[k]}" for k in TASK_QUOTAS))
        lines.append(
            f"#   questions: {stats['questions']}  languages: {stats['languages']}  "
            f"cross-language contradictions: {stats['contradiction_cross_language']}"
        )
    lines.append(
        f"#   bound: {bind['bound']}/{bind['facts_considered']} facts "
        f"({bind['bind_rate']:.3f}; join={bind['bound_via_surface_join']}, "
        f"verbatim-fallback={bind['bound_via_verbatim_fallback']}, "
        f"dropped={len(bind['dropped'])}; floor {MIN_BIND_RATE})"
    )
    for drop in bind["dropped"]:
        lines.append(f"#   DROPPED {drop['fact']}: {drop['reason']}")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Deterministic W2 retrieval/task gold generator (session 33)."
    )
    parser.add_argument("--emit", choices=("retrieval", "task"), required=True)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="eval/synthetic-run dir")
    parser.add_argument("--out", type=Path, default=None, help="JSONL output (default: stdout)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    world = load_world(args.root)
    emit: Literal["retrieval", "task"] = args.emit
    rows: list[dict[str, Any]]
    if emit == "retrieval":
        items, stats = build_retrieval(world)
        rows = [item.row() for item in items]
    else:
        rows, stats = build_task(world)
    payload = render_jsonl(rows)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
    else:
        sys.stdout.write(payload)
    sys.stderr.write(_summary(emit, stats))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    raise SystemExit(main())
