"""The question-time CROSS-SCRIPT NAME BRIDGE of the knowledge-graph arm (session 112 lane r3b; OI-513, R-110-16; DARK).

The gap it closes (lane r3b PLAN rev 3 F1): a Latin question already reaches a Cyrillic-only entity through route (a) over
the stored transliteration columns, but a CYRILLIC (or Han) question naming an entity whose aliases are all LATIN misses --
Latin aliases carry no transliteration. The bridge transliterates the QUESTION's Cyrillic n-grams (GOST, BGN, exonyms,
surname endings -- km.claims.translit.translit_variants) and romanises its Han n-grams (tone-less pinyin, spaced and
spaceless), and probes the base ``alias`` column of LATIN-ONLY entities (no alias in the n-gram's own script): exact
case-insensitive first, then trigram at ``bridge_theta`` for eligible probes with no exact hit.

A bridged entity must pass, conjunctively (non-model; PLAN M1):
  (1) lane r3's LATIN-side specificity rule on the matched Latin alias (km.retrieval.kg_match.alias_rarity);
  (2) the SOURCE-SCRIPT conjunct (``bridge_cyr_rarity``): the question n-gram's mention count in the russian leg (Cyrillic)
      or the Han-bigram leg (Han) <= rarity_r x the DISTINCT claim chunks pooled across every Latin-only entity that
      n-gram's probes reached -- INCLUDING entities the other routes already found (by spec, r2 fold 6: the pool is the
      name's footprint in the graph, so it eases admission for a name route (a) also reached); an EMPTY tsquery on the
      leg (a Russian stopword, e.g. the word for "volume") REFUSES (empty_query); cc = 0 refuses;
  (3) optional BQ-PHI (``bridge_phi``): description cosine to the question's text vector >= phi;
  (4) optional CAP (``bridge_require_capital``): the Cyrillic n-gram's first token capitalised and not sentence-initial;
and then the seam's own df bar (km.retrieval.kg_match.match_entities).

WRITE-FREE: the bridge is only ever CALLED through the seam guard in km.retrieval.kg_match (a read-only savepoint, always
rolled back, four prior values asserted) -- THAT runtime guard is the load-bearing mechanism. The static pin in
tests/unit/retrieval/test_kg_bridge_unit.py is DEFENCE IN DEPTH (import allow-list with no aliases, no connection
escape hatches or reflective builtins, every SQL a module-level constant, a word-boundary token list over every string
constant in the module and over the kg_match statements alias_rarity runs, EXECUTED_KG_MATCH_SQL): it keeps a COMMIT
out of reviewed code, but reviewed code is its only scope.

Probe ORDER (Fable branch r1 finding 3): whole whitespace TOKENS first (a single Russian word; a whole Han run), then the
remaining n-grams by n DESCENDING (words, then characters) -- so a long Han name is probed before the capped budget fills
with 2-character homophones, and single Russian words come before any multi-word n-gram (an ORDER, not a promise
that all of them fit under bridge_max_probes -- that depends on translit_variants' fan-out).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from km.claims.translit import (
    english_variants,
    han_pinyin,
    has_cyrillic,
    has_han,
    translit_variants,
)
from km.ingest.embed import vector_literal
from km.retrieval.kg_match import (
    _CLAIM_CHUNKS_SQL,
    _LINK_CC_SQL,
    EntityMatch,
    KgParams,
    alias_rarity,
    escape_like,
    ngrams,
)

__all__ = [
    "EXECUTED_KG_MATCH_SQL",
    "MODE_TRANSLIT",
    "MODE_TRANSLIT_EN",
    "ProbePlan",
    "TranslitBridge",
    "probe_plan",
]

MODE_TRANSLIT = "translit"
MODE_TRANSLIT_EN = "translit_en"  # session 113 lane L-BR row 1: + the English-convention forms
#: the kg_match statements alias_rarity executes on the bridge's behalf (the static pin applies its token list to them)
EXECUTED_KG_MATCH_SQL = (
    "_NONEMPTY_SQL",
    "_ALIAS_ENTITIES_SQL",
    "_CLAIM_CHUNKS_SQL",
    "_MENTIONS_SQL",
    # K3 lane L7: THE LINK's two (KgParams.link: admission by standing and mentions)
    "_LINK_ALIAS_ENTITIES_SQL",
    "_LINK_CC_SQL",
)

#: the regex a TARGET entity must have NO alias matching (the n-gram's own script), bound per leg. ASCII ESCAPES ONLY
#: (Fable branch r1 finding 1: a pasted-glyph class was NFC-mangled in the commit -- U+F900 became U+8C48, swallowing
#: Hangul, Cyrillic Ext-B, Latin Ext-D and the PUA). The ranges are km.common.lang.SCRIPT_RANGES' HAN and CYRILLIC rows,
#: pinned equal by test_script_re_literals_are_ascii_escapes_of_the_registry_ranges. The Cyrillic class is WIDER than
#: km.claims.translit.has_cyrillic (the Russian alphabet only): the filter is wider than the detector, the safe side.
_SCRIPT_RE = {
    "cyr": "[\u0400-\u052f\ua640-\ua69f]",
    "han": "[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f]",
}
#: edge punctuation of a token (quotes incl. guillemets, brackets, sentence marks, ellipsis, em dash, hyphen) and the
#: closing marks before a sentence end -- ASCII escapes only (branch r2 NIT 7: one convention per file)
_EDGE_PUNCT = "\"'\u00ab\u00bb()[]{}.,;:!?\u2026\u2014-"
_CLOSE_PUNCT = "\"'\u00bb)"
_SENTENCE_END = (".", "!", "?", "\u2026")

#: `OFFSET 0` inside each LATERAL is an OPTIMISATION FENCE (session 114 lane L-BR, OI-529): without it the planner flattens the
#: subquery into the outer join and evaluates the alias match as a nested-loop JOIN FILTER over every Latin-only alias x probe
#: (4-20 s per call on the corpus, km plans it the same way); fenced, the trigram GIN index drives one probe at a time. It is
#: result-neutral only while no LIMIT / ORDER BY / DISTINCT sits in these statements (tests/unit/retrieval/test_kg_bridge_fence.py;
#: identity on real Postgres: tests/integration/retrieval/test_kg_bridge_fence_db.py).
_EXACT_SQL = text(
    "SELECT n.g AS probe, ea.alias, e.entity_id, e.status, e.entity_type, 1.0 AS sim"
    "  FROM unnest(CAST(:ng AS text[])) n(g),"
    "       LATERAL (SELECT a.entity_id, a.alias FROM km.entity_aliases a WHERE a.alias ILIKE n.g OFFSET 0) ea"
    "  JOIN km.entities e ON e.entity_id = ea.entity_id"
    " WHERE e.status = ANY(CAST(:st AS text[])) AND e.merged_into IS NULL"
    "   AND ea.alias ~ '[A-Za-z]' AND ea.alias !~ :no_script"
    "   AND NOT EXISTS (SELECT 1 FROM km.entity_aliases x WHERE x.entity_id = e.entity_id AND x.alias ~ :no_script)"
)
_TRGM_SQL = text(
    "SELECT n.g AS probe, ea.alias, e.entity_id, e.status, e.entity_type, ea.sim"
    "  FROM unnest(CAST(:ng AS text[])) n(g),"
    "       LATERAL (SELECT a.entity_id, a.alias, similarity(a.alias, n.g) AS sim"
    "                  FROM km.entity_aliases a WHERE a.alias % n.g OFFSET 0) ea"
    "  JOIN km.entities e ON e.entity_id = ea.entity_id"
    " WHERE e.status = ANY(CAST(:st AS text[])) AND e.merged_into IS NULL"
    "   AND ea.alias ~ '[A-Za-z]' AND ea.alias !~ :no_script"
    "   AND NOT EXISTS (SELECT 1 FROM km.entity_aliases x WHERE x.entity_id = e.entity_id AND x.alias ~ :no_script)"
)
_THETA_SQL = text("SELECT set_config('pg_trgm.similarity_threshold', :t, true)")
_RU_MENTIONS_SQL = text(
    "SELECT numnode(q.q) > 0 AS nonempty,"
    "       (SELECT count(*) FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
    "         WHERE numnode(q.q) > 0 AND c.retrievable AND d.status IN ('active', 'degraded')"
    "           AND NOT c.graphic_dropped AND c.tsv @@ q.q) AS n"
    "  FROM (SELECT websearch_to_tsquery('russian', :w) AS q) q"
)
_HAN_MENTIONS_SQL = text(
    "SELECT numnode(q.q) > 0 AS nonempty,"
    "       (SELECT count(*) FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
    "         WHERE numnode(q.q) > 0 AND c.retrievable AND d.status IN ('active', 'degraded')"
    "           AND NOT c.graphic_dropped AND c.tsv @@ q.q) AS n"
    "  FROM (SELECT websearch_to_tsquery('simple', km.han_bigrams(:w)) AS q) q"
)
_PHI_SQL = text(
    "SELECT entity_id, 1 - (description_embedding <=> CAST(:qvec AS vector)) AS cos FROM km.entities"
    " WHERE entity_id = ANY(CAST(:ids AS uuid[])) AND description_embedding IS NOT NULL"
)


@dataclass(frozen=True)
class ProbePlan:
    """What the bridge will probe for one question (pure; no DB)."""

    probes: list[str]  # ordered, deduplicated case-insensitively, capped at bridge_max_probes
    sources: dict[str, set[str]]  # probe -> the question n-grams it came from
    script_of: dict[str, str]  # n-gram -> 'cyr' | 'han'
    trigram_probes: list[str]  # the probes eligible for the trigram leg (length rules)
    capped: bool = False


def _medial_capitals(question: str) -> set[str]:
    """Tokens (edge-stripped, as ngrams() strips them) that start upper-case and are NOT sentence-initial."""
    q = " ".join(unicodedata.normalize("NFC", question).split())
    raw = q.split(" ")
    out: set[str] = set()
    for i, tok in enumerate(raw):
        core = tok.strip(_EDGE_PUNCT)
        if not core or not core[0].isupper():
            continue
        if i == 0 or raw[i - 1].rstrip(_CLOSE_PUNCT).endswith(_SENTENCE_END):
            continue
        out.add(core)
    return out


def _ordered_grams(question: str) -> list[str]:
    """ngrams() re-ordered: whole whitespace tokens first (in question order), then n DESCENDING (word count, then
    length), ties in ngrams() order. Pure; the cap in probe_plan consumes this order."""
    grams = ngrams(question)
    toks = {
        t.casefold() for t in " ".join(unicodedata.normalize("NFC", question).split()).split(" ")
    }
    toks |= {_edge_strip(t).casefold() for t in toks}
    keyed = sorted(
        enumerate(grams),
        key=lambda ig: (
            0 if ig[1].casefold() in toks else 1,
            -len(ig[1].split(" ")),
            -len(ig[1]),
            ig[0],
        ),
    )
    return [g for _i, g in keyed]


def _edge_strip(t: str) -> str:
    """Edge punctuation stripped as ngrams() strips it (kg_match's edge rule: non-word / underscore runs)."""
    i, j = 0, len(t)
    while i < j and not (t[i].isalnum()):
        i += 1
    while j > i and not (t[j - 1].isalnum()):
        j -= 1
    return t[i:j]


def probe_plan(question: str, params: KgParams) -> ProbePlan:
    capitals = _medial_capitals(question) if params.bridge_require_capital else None
    probes: list[str] = []
    seen: dict[str, str] = {}
    sources: dict[str, set[str]] = {}
    script_of: dict[str, str] = {}
    trigram: list[str] = []
    capped = False
    for g in _ordered_grams(question):
        if has_cyrillic(g):
            script = "cyr"
            if capitals is not None and g.split(" ")[0] not in capitals:
                continue
            cands = sorted(v for v in translit_variants(g) if not has_cyrillic(v))
            if params.bridge_english:
                # today's variants first, then the English forms in their rule-priority order (lane L-BR row 1)
                have_ci = {c.casefold() for c in cands}
                cands += [v for v in english_variants(g) if v.casefold() not in have_ci]
        elif has_han(g):
            script = "han"
            py = han_pinyin(g)
            cands = sorted({py, py.replace(" ", "")}) if py else []
        else:
            continue
        for p in cands:
            if len(p) < params.bridge_min_exact_chars:
                continue
            key = p.casefold()
            if key in seen:
                sources[seen[key]].add(g)
                script_of[g] = script
                continue
            if len(probes) >= params.bridge_max_probes:
                capped = True
                break
            seen[key] = p
            probes.append(p)
            sources[p] = {g}
            script_of[g] = script
            if script == "cyr":
                if (
                    len(p) >= params.bridge_min_trgm_chars
                    and len(p.split(" ")) <= params.fuzzy_max_words
                ):
                    trigram.append(p)
            elif " " not in p and len(p) >= params.bridge_min_pinyin_chars:
                trigram.append(p)
        if capped:
            break
    return ProbePlan(probes, sources, script_of, trigram, capped)


@dataclass
class _Hit:
    status: str
    entity_type: str
    sim: float
    aliases: set[str] = field(default_factory=set)
    grams: set[str] = field(default_factory=set)


class TranslitBridge:
    """The `bridge` callable for km.retrieval.kg_match.match_entities. ``stats`` holds the last call's counts."""

    mode = MODE_TRANSLIT

    def __init__(
        self, question: str, params: KgParams, qvec: Sequence[float] | None = None
    ) -> None:
        self.question = question
        self.params = params
        self.mode = MODE_TRANSLIT_EN if params.bridge_english else MODE_TRANSLIT
        self.qvec = qvec
        self.stats: dict[str, Any] = {}

    def plan(self) -> ProbePlan:
        """What this bridge probes (pure). A subclass with another candidate generator may return its own plan whose
        ``script_of`` maps every question n-gram it reached to 'cyr' | 'han' (admit() reads only that)."""
        return probe_plan(self.question, self.params)

    def __call__(self, conn, found: list[EntityMatch]) -> list[EntityMatch]:
        plan = self.plan()
        st: dict[str, Any] = {
            "mode": self.mode, "probes_n": len(plan.probes), "capped": plan.capped, "hits_n": 0, "fired_n": 0,
            "rejected_by_rarity_n": 0, "rejected_by_cyr_rarity_n": 0, "rejected_by_phi_n": 0, "cyr_reasons": {},
        }  # fmt: skip
        self.stats = st
        self.last_hits: dict[Any, _Hit] = {}
        if not plan.probes:
            return []
        hits = self.candidates(conn, plan)
        self.last_hits = hits
        st["hits_n"] = len(hits)
        return self.admit(conn, plan, hits, {m.entity_id for m in found})

    def candidates(self, conn, plan: ProbePlan) -> dict[Any, _Hit]:
        """The TRANSLITERATION candidate generator: exact ILIKE, then trigram at bridge_theta, over the base alias of
        Latin-only entities (session 112 lane r3b). Session 113 lane L-BR split it from admit() (behaviour unchanged) so a
        second generator reuses the SAME admission."""
        p = self.params
        hits: dict[Any, _Hit] = {}
        statuses = list(p.statuses)

        def add(r, script: str) -> None:
            h = hits.get(r.entity_id)
            if h is None:
                h = hits[r.entity_id] = _Hit(r.status, r.entity_type, float(r.sim))
            h.sim = max(h.sim, float(r.sim))
            h.aliases.add(r.alias)
            h.grams |= {g for g in plan.sources.get(r.probe, ()) if plan.script_of.get(g) == script}

        exact_hit: set[str] = set()
        for script in ("cyr", "han"):
            ps = [
                x for x in plan.probes if any(plan.script_of[g] == script for g in plan.sources[x])
            ]
            if not ps:
                continue
            esc = {escape_like(x): x for x in ps}
            for r in conn.execute(
                _EXACT_SQL, {"ng": list(esc), "st": statuses, "no_script": _SCRIPT_RE[script]}
            ).all():
                probe: str = esc[r.probe] if r.probe in esc else str(r.probe)
                add(_Row(probe, r.alias, r.entity_id, r.status, r.entity_type, 1.0), script)
                exact_hit.add(probe)
            fz = [x for x in plan.trigram_probes if x in ps and x not in exact_hit]
            if fz:
                conn.execute(_THETA_SQL, {"t": str(p.bridge_theta)})
                for r in conn.execute(
                    _TRGM_SQL, {"ng": fz, "st": statuses, "no_script": _SCRIPT_RE[script]}
                ).all():
                    add(r, script)
        return hits

    def admit(self, conn, plan: ProbePlan, hits: dict[Any, _Hit], have: set) -> list[EntityMatch]:
        """The conjunctive, non-model admission (PLAN M1): (1) the Latin-side alias rarity, (2) the source-script rarity
        (bridge_cyr_rarity), (3) optional BQ-PHI. Entities another route already found (``have``) are skipped."""
        p = self.params
        st = self.stats
        # (2)'s denominator: DISTINCT claim chunks pooled across every Latin-only entity each n-gram's probes reached
        gram_entities: dict[str, list[str]] = {}
        for eid, h in hits.items():
            for g in h.grams:
                gram_entities.setdefault(g, []).append(str(eid))
        rarity_cache: dict[str, tuple[bool, str]] = {}
        gram_cache: dict[str, tuple[bool, str]] = {}
        out: list[EntityMatch] = []
        cos = self._cosines(conn, [eid for eid in hits if eid not in have])
        for eid, h in sorted(hits.items(), key=lambda kv: str(kv[0])):
            if eid in have:
                continue
            for al in sorted(h.aliases):
                if al not in rarity_cache:
                    rarity_cache[al] = alias_rarity(conn, al, p)
            if not any(rarity_cache[al][0] for al in h.aliases):
                st["rejected_by_rarity_n"] += 1
                continue
            if p.bridge_cyr_rarity:
                verdicts = []
                for g in sorted(h.grams):
                    if g not in gram_cache:
                        gram_cache[g] = self._source_rarity(
                            conn, g, plan.script_of[g], gram_entities[g]
                        )
                    verdicts.append(gram_cache[g])
                if not any(v for v, _ in verdicts):
                    st["rejected_by_cyr_rarity_n"] += 1
                    why = verdicts[0][1] if verdicts else "no_gram"
                    st["cyr_reasons"][why] = st["cyr_reasons"].get(why, 0) + 1
                    continue
            if p.bridge_phi is not None and not (eid in cos and cos[eid] >= p.bridge_phi):
                st["rejected_by_phi_n"] += 1
                continue
            out.append(
                EntityMatch(
                    eid, h.status, h.entity_type, (), h.sim, 0, False, "", tuple(sorted(h.aliases))
                )
            )
        st["fired_n"] = len(out)
        return out

    def _cosines(self, conn, ids: list) -> dict:
        if self.params.bridge_phi is None or self.qvec is None or not ids:
            return {}
        rows = conn.execute(
            _PHI_SQL, {"qvec": vector_literal(list(self.qvec)), "ids": [str(i) for i in ids]}
        ).all()
        return {r.entity_id: float(r.cos) for r in rows}

    def _source_rarity(
        self, conn, gram: str, script: str, entity_ids: list[str]
    ) -> tuple[bool, str]:
        sql = _RU_MENTIONS_SQL if script == "cyr" else _HAN_MENTIONS_SQL
        r = conn.execute(sql, {"w": gram}).one()
        if not r.nonempty:
            return False, "empty_query"
        # inside THE LINK (KgParams.link) the passages are counted as the link counts them: facts AND mentions, so a
        # named relation end with no fact of its own (DESIGN-KG 1.10.1 F-1 (i)) is not refused as "no_claims"
        cc_sql = _LINK_CC_SQL if self.params.link else _CLAIM_CHUNKS_SQL
        cc = int(conn.execute(cc_sql, {"ids": entity_ids}).scalar() or 0)
        if cc < 1:
            return False, "no_claims"
        if int(r.n) > self.params.rarity_r * cc:
            return False, "not_rare"
        return True, "admitted"


@dataclass(frozen=True)
class _Row:
    probe: str
    alias: str
    entity_id: Any
    status: str
    entity_type: str
    sim: float
