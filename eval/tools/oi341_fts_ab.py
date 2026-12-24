"""OI-364 — the relaxed-FTS A/B, READ-ONLY, and the PINNED arm-B transformation.

The finding: ``websearch_to_tsquery``'s AND semantics returned **0** candidates on 25 of the 31
live ``/ask`` queries at E-final §G.10 (all 15 RU, both mixed). Bounded AND-vs-OR probes under
the same eligibility predicate: Kherson 0 vs 18, Klyuchevskaya 0 vs 443, Spitak 0 vs 2,926,
Krakatoa 1 vs 248. So "hybrid" retrieval runs dense-dominant and identifier queries get no
lexical candidates at all.

**Arm A** is ``km.retrieval.hybrid.build_fts_sql`` — IMPORTED, never re-implemented.
**Arm B** is that same statement with ONE pinned transformation of the tsquery, applied to the
AND-form's TEXT (``PREREG-oi341.md`` §3 rule 7):

1. remove every negated operand — ``!'lexeme'`` with any trailing ``<->``/``<N>`` phrase
   continuation, and the parenthesised ``!( 'a' <-> 'b' )`` form (both shapes measured on this
   cluster: ``-"big dam"`` emits the second);
2. tidy the ``&`` left dangling by the removal;
3. replace the remaining ``&`` with ``|``. Phrase operators ``<->`` / ``<N>`` are NEVER touched
   (they bind tighter than ``|``, so a quoted phrase stays a phrase).

⚠ **A bare ``replace('&', '|')`` is REFUSED** (re-review B-N1). On
``'kherson' & 'citi' & !'war' & 'big' <-> 'dam'`` it yields ``… | !'war' | …``, and a negated
operand under OR matches every eligible chunk that LACKS the word — effectively the whole
corpus. Arm B's output is POOLED (plan §2.4), so that would flood the pool and hand arm B a fake
zero-candidate advantage.

Stripping (rather than excluding negated queries from the A/B) keeps ONE pool rule for the whole
query set: an excluded class would carry a structurally different pooled-recall denominator and
would go unmeasured in the very leg that exists to measure the lexical arm. The cost is honest
and attributed — arm B stops honouring the user's exclusion, a PRECISION loss visible in
precision@10 and counted per query as ``n_negations_stripped``.

A query whose AND-form is a BARE negation relaxes to the EMPTY tsquery; arm B then contributes
nothing while arm A matches almost everything. Such a query is degenerate for both arms and is
excluded at QUESTION-AUTHORING time (a gold question is never a bare exclusion), not silently
handled here.

⚠ Arm B lives in ``eval/tools/``, never in ``src/km/retrieval/``: nothing about retrieval
behaviour changes in this leg (a code change to ``hybrid.py`` would be a behavioural delta
entering an unrepeatable measurement — D-IMPL-191).

Usage (read-only, bounded — OI-201)::

    PYTHONPATH=$PWD/src python eval/tools/oi341_fts_ab.py --demo \\
        --out eval/reports/session-81/oi341/fts-ab-demonstration.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

__all__ = ["arm_b_sql", "relax_tsquery"]

#: ``!'lexeme'`` plus any trailing phrase continuation (``<->`` / ``<N>`` then another lexeme).
#: Quoted lexemes may contain doubled quotes (``'it''s'``), so the lexeme body is ``(?:[^']|'')*``.
_LEXEME = r"'(?:[^']|'')*'"
_NEG_SIMPLE = re.compile(rf"!\s*{_LEXEME}(?:\s*<(?:->|\d+)>\s*{_LEXEME})*")
#: the parenthesised form ``!( 'a' <-> 'b' )`` — measured, non-nested on this cluster.
_NEG_PAREN = re.compile(r"!\s*\([^()]*\)")

#: The four probe queries OI-364 filed, plus the two negation shapes the plan requires the
#: demonstration to cover (the four probes carry no negation, so a demonstration without these
#: would not have caught the B-N1 trap).
DEMO_QUERIES: list[dict[str, str]] = [
    {"id": "probe-kherson", "query": "Kherson dam collapse", "language": "en"},
    {"id": "probe-klyuchevskaya", "query": "Klyuchevskaya Sopka eruption", "language": "en"},
    {"id": "probe-spitak", "query": "Spitak earthquake 1988", "language": "en"},
    {"id": "probe-krakatoa", "query": "Krakatoa 1883 eruption", "language": "en"},
    {"id": "probe-negated", "query": 'kherson city -war "big dam"', "language": "en"},
    {"id": "probe-negated-phrase", "query": 'kherson -"big dam" city', "language": "en"},
]


def relax_tsquery(and_form: str) -> tuple[str, int]:
    """The PINNED arm-B transformation. Returns ``(relaxed, n_negations_stripped)``.

    Operates on the tsquery TEXT form, not on SQL: the rule is no longer a single substitution,
    so it is a committed, unit-tested pure function (the same discipline PREREG-strata-silver
    applies to ``match_rows``).
    """
    stripped = 0
    text_form = and_form

    def _drop(_match: re.Match[str]) -> str:
        nonlocal stripped
        stripped += 1
        return "\x00"  # a placeholder the tidy step removes with its dangling &

    text_form = _NEG_PAREN.sub(_drop, text_form)
    text_form = _NEG_SIMPLE.sub(_drop, text_form)
    # (2) tidy the ``&`` the removal left dangling. An operand removed from the MIDDLE has a
    # conjunction on both sides and exactly ONE must survive — collapsing both would silently
    # concatenate two operands into an invalid tsquery (``'a' 'c'``), so the three-step order
    # here is load-bearing, not cosmetic.
    text_form = re.sub(r"&\s*\x00\s*&", "&", text_form)
    text_form = re.sub(r"&\s*\x00", "", text_form)
    text_form = re.sub(r"\x00\s*&", "", text_form)
    text_form = text_form.replace("\x00", "")
    # (3) relax the remaining conjunctions. ``<->`` / ``<N>`` are never touched.
    text_form = text_form.replace("&", "|")
    text_form = re.sub(r"\s+", " ", text_form).strip()
    text_form = text_form.strip("|").strip()
    return text_form, stripped


def arm_b_sql(query: str) -> str:
    """Arm A's statement with each ``websearch_to_tsquery`` leg fed a PRE-RELAXED tsquery.

    Built by substitution on the IMPORTED ``build_fts_sql`` output, so everything else — the
    ``_ELIGIBLE`` predicate, ``numnode``, ``ts_rank_cd``, the union-and-``max(score)`` fold and
    ``LIMIT :k`` — is byte-identical to arm A by construction. Each substitution is asserted: a
    change to ``hybrid.py``'s FTS shape breaks this loudly instead of silently measuring
    something else.

    ``unnest(ARRAY[...])`` is the FROM-item wrapper (a bare ``CAST`` is not a legal FROM item);
    it yields the same single ``tsquery`` column the function call did.
    """
    from km.retrieval.hybrid import build_fts_sql

    sql = build_fts_sql(query)
    substitutions = [
        ("websearch_to_tsquery('english', :q)", "unnest(ARRAY[CAST(:tq_en AS tsquery)])"),
        ("websearch_to_tsquery('russian', :q)", "unnest(ARRAY[CAST(:tq_ru AS tsquery)])"),
        (
            "websearch_to_tsquery('simple', km.han_bigrams(:q))",
            "unnest(ARRAY[CAST(:tq_zh AS tsquery)])",
        ),
    ]
    from km.retrieval.hybrid import query_carries_han

    required = 3 if query_carries_han(query) else 2
    done = 0
    for old, new in substitutions:
        if old in sql:
            sql = sql.replace(old, new)
            done += 1
    if done != required:
        raise AssertionError(
            f"arm B could not mirror arm A: {done} of {required} tsquery legs matched — "
            f"km.retrieval.hybrid.build_fts_sql has changed shape"
        )
    return sql


# ---------------------------------------------------------------------------
# the demonstration (read-only, bounded — OI-201)
# ---------------------------------------------------------------------------

#: Belt-and-braces on top of the stack's own predicate (OI-323 / D-IMPL-272: every tally carries
#: it; marker chunks already have retrievable = false).
_NOT_MARKER = " AND NOT c.graphic_dropped"


def _engine(dsn: str):
    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(url, pool_pre_ping=True, future=True)


def and_forms(conn, query: str) -> dict[str, str]:
    """The AND-form tsquery TEXT of each leg, as the server itself renders it."""
    row = conn.execute(
        text(
            "SELECT websearch_to_tsquery('english', :q)::text AS en,"
            "       websearch_to_tsquery('russian', :q)::text AS ru"
        ),
        {"q": query},
    ).one()
    return {"english": row.en, "russian": row.ru}


def _count(conn, sql: str, params: dict[str, Any]) -> int:
    rows = conn.execute(text(sql), params).all()
    return len(rows)


def demonstrate(engine, queries: list[dict[str, str]], *, k: int = 100) -> list[dict[str, Any]]:
    """Per query: the AND-form, the relaxed form, and both arms' candidate counts."""
    from km.retrieval.hybrid import build_fts_sql, query_carries_han
    from km.retrieval.qlang import normalize_query

    out: list[dict[str, Any]] = []
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        conn.execute(text("SET LOCAL work_mem = '32MB'"))
        for item in queries:
            raw = item["query"]
            # m12: the STACK sees the normalized query (the pool builder feeds `nq`), so the
            # committed AND-forms must be the ones the pool will actually use.
            query = normalize_query(raw)
            forms = and_forms(conn, query)
            relaxed: dict[str, str] = {}
            stripped_by_leg: dict[str, int] = {}
            for leg, form in forms.items():
                relaxed_form, n = relax_tsquery(form)
                relaxed[leg] = relaxed_form
                stripped_by_leg[leg] = n
            sql_a = build_fts_sql(query).replace(" AND c.tsv @@ q", _NOT_MARKER + " AND c.tsv @@ q")
            arm_a = _count(conn, sql_a, {"q": query, "k": k})
            params_b: dict[str, Any] = {
                "q": query,
                "k": k,
                "tq_en": relaxed["english"],
                "tq_ru": relaxed["russian"],
            }
            if query_carries_han(query):
                han = conn.execute(
                    text("SELECT websearch_to_tsquery('simple', km.han_bigrams(:q))::text AS z"),
                    {"q": query},
                ).one()
                params_b["tq_zh"], stripped_by_leg["simple"] = relax_tsquery(han.z)
            sql_b = arm_b_sql(query).replace(" AND c.tsv @@ q", _NOT_MARKER + " AND c.tsv @@ q")
            arm_b = _count(conn, sql_b, params_b)
            out.append(
                {
                    "id": item.get("id"),
                    "query": raw,
                    "normalized_query": query,
                    "language": item.get("language"),
                    "and_form": forms,
                    "relaxed_form": relaxed,
                    # m4: PER LEG. Summing EN and RU made one negated term read as 2.
                    "n_negations_stripped_by_leg": stripped_by_leg,
                    "n_negations_stripped": max(stripped_by_leg.values(), default=0),
                    "arm_a_candidates": arm_a,
                    "arm_b_candidates": arm_b,
                    "arm_a_zero": arm_a == 0,
                    "arm_b_zero": arm_b == 0,
                }
            )
        conn.rollback()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--demo", action="store_true", help="run the pre-freeze demonstration")
    ap.add_argument("--queries", type=Path, help="JSONL of {id, query, language} (default: probes)")
    ap.add_argument(
        "--out", type=Path, default=Path("eval/reports/session-81/oi341/fts-ab-demonstration.json")
    )
    ap.add_argument("--k", type=int, default=100)
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    args = ap.parse_args(argv)
    if not args.dsn:
        print("no DSN (set KM_DATABASE_URL or pass --dsn)", file=sys.stderr)
        return 3
    queries = DEMO_QUERIES
    if args.queries:
        queries = [
            json.loads(line)
            for line in args.queries.read_text(encoding="utf-8").split("\n")
            if line.strip()
        ]
    rows = demonstrate(_engine(args.dsn), queries, k=args.k)
    payload = {
        "tool": "eval/tools/oi341_fts_ab.py --demo",
        "generated_utc": datetime.now(UTC).isoformat(),
        "k": args.k,
        "arm_a": "km.retrieval.hybrid.build_fts_sql (imported verbatim) + NOT graphic_dropped",
        "arm_b": (
            "the same statement with each leg's tsquery pre-relaxed by "
            "oi341_fts_ab.relax_tsquery (strip negated operands, tidy, & -> |)"
        ),
        "note": (
            "READ-ONLY demonstration, executed BEFORE the pool is frozen (the pool contains "
            "arm B's output, so a wrong arm B poisons the pack, not just the A/B). No tau, no "
            "arm_weight_fts and no retrieval code path is changed by this leg."
        ),
        "queries": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for r in rows:
        print(
            f"{r['id']:>22}  arm A {r['arm_a_candidates']:>4}  arm B {r['arm_b_candidates']:>4}  "
            f"negations stripped {r['n_negations_stripped']}"
        )
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
