"""The unanswerable probe — plan §2.5 (W8-1 lane A). REPORT-ONLY, no model plane.

An `answerable = false` item asserts a NEGATIVE ("the corpus does not say"), and an authoring
lane can only assert that about the seed it saw. This probe is the cheap machine check on that
assertion: it takes the item's key tokens, builds the SAME FTS query shape the retrieval stack
builds (both regconfigs, ``hybrid._ELIGIBLE`` imported verbatim so a change there breaks this
loudly instead of silently probing something else), RELAXES the AND-form with the pinned
``relax_tsquery`` from ``eval/tools/oi341_fts_ab.py`` (imported, never re-spelled — PREREG-oi341
rule 7), and writes the top-10 hits beside the item for a lane re-read.

It decides NOTHING. ``probe_summary`` (hits per item) goes in the pack manifest and an item whose
hits contain the answer goes back to the authoring lane as ``answerable_after_probe`` — a human
(agent) reading, never an automatic conversion: FTS overlap is not "the corpus answers this".

⚠ **Read the hits, not the count.** An OR-relaxed query over 5–8 content words matches something
in a 650-document corpus almost always: measured on two hand-made items (one topic-adjacent, one
deliberately off-topic — espresso brewing), BOTH returned the full 10 hits, none of them on
topic. ``hit_count`` is therefore a saturated statistic and is recorded only so the re-check can
show a DELTA; the instrument is the lane re-reading the hit text.

``--recheck`` re-runs the same probe over an existing pack against the CURRENT corpus (the
pre-W8-6 re-verification, decision 4) and reports the delta against the recorded summary — per
item AND per query (E10 finding 7c).

Three E10 folds live in the token rule: there is NO eight-token cap (the discriminators sit at the
tail of a question), the stoplists are per language and real, and a ``de``/``es`` item is probed a
SECOND time on its ``expected_answer`` tokens, because the en/ru corpus does not carry the
question's own words.

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/surge/probe_unanswerable.py \\
        --pack eval/real/gold/surge --out-dir eval/real/gold/surge/probe
    … --recheck        # same, reported against the pack manifest's recorded probe_summary

Exit codes: 0 ok · 3 DB/pack unavailable.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from oi341_fts_ab import relax_tsquery
from sqlalchemy import bindparam, create_engine, text

from km.common.lang import SCRIPT_RANGES, Script

# the stack's own eligibility predicate, and its own "is this Chinese" (E9 B1)
from km.retrieval.hybrid import _ELIGIBLE, query_carries_han

__all__ = [
    "CROSS_LANGUAGE_PROBE",
    "HAN_ARM",
    "HAN_ARM_RULE",
    "KEY_TOKEN_RULE",
    "QUERY_NAMES",
    "key_tokens",
    "probe_item",
    "recheck_delta",
]

#: Hit snippet cap. The probe's outputs carry verbatim corpus text, so they are written OUTSIDE
#: the tracked pack by default (F-6) and each snippet is capped.
DEFAULT_SNIPPET_CHARS = 600

#: Default output root — NEVER the tracked pack directory: owner ruling 4 commits the pack's
#: ITEMS, not 150 x 10 hit snippets of corpus text (F-6). The SESSION is a flag, not a constant
#: (N-2): the W8-6 re-check runs in a later session and must not file its snippets under this one.
#: `eval/reports/**/surge-probe/` is gitignored beside the pack negation, so the snippets stay out
#: of the tracked tree wherever they land.
DEFAULT_SESSION = 83
OUT_ROOT_TEMPLATE = "eval/reports/session-{session}/surge-probe"


def default_out_root(session: int = DEFAULT_SESSION) -> str:
    return OUT_ROOT_TEMPLATE.format(session=session)


#: The regconfigs the FTS head uses (``hybrid._FTS_HEAD``). ⚠ These two alone are BLIND to Han: a
#: zh chunk's ``tsv`` carries Han as overlapping BIGRAMS through 'simple' (migration 0040), and a
#: whole Han run keyed through english/russian matches none of them — an unprobed zh item would
#: read ``hit_count 0`` by construction (OI-455 (b)). The zh tranche pack
#: (``eval/real/gold/surge-zh/``) HAS zh items, so the Han leg below — :data:`HAN_ARM` — runs
#: beside these two whenever the probed text carries Han, keyed exactly as the stack keys it.
REGCONFIGS = ("english", "russian")

#: OI-455 (b), session 106: the probe's third arm, mirroring ``hybrid.ZH_LEG_SQL`` —
#: ``websearch_to_tsquery('simple', km.han_bigrams(<text>))``, built by the SAME SQL function the
#: index trigger used, appended only when ``hybrid.query_carries_han`` says the text carries Han.
HAN_ARM = "han_bigram"

#: What the Han arm is fed. NOT the key tokens: the key-token length rule drops every 2-character
#: Han word (most of them) and the stoplists are not Han. The arm is fed the probed text's maximal
#: Han runs (``SCRIPT_RANGES[Script.HAN]``, the registry the SQL function mirrors), NFC-folded,
#: space-joined, deduped in order — ``km.han_bigrams`` then bigrams each run, and the AND form is
#: OR-relaxed by the same pinned ``relax_tsquery`` as the other arms. Question words (什么, 哪些)
#: stay in: there is no Han stoplist, and ``hit_count`` is saturated anyway (read the hits).
HAN_ARM_RULE = (
    "NFC; the maximal runs of SCRIPT_RANGES[Script.HAN] characters, deduped in order, space-"
    "joined; websearch_to_tsquery('simple', km.han_bigrams(<runs>)); OR-relaxed by relax_tsquery"
)

_HAN_CLASS = "".join(
    f"{chr(lo)}-{chr(hi)}" if lo != hi else chr(lo) for lo, hi in SCRIPT_RANGES[Script.HAN]
)
_HAN_RUN = re.compile(f"[{_HAN_CLASS}]+")


def han_runs(text: str) -> list[str]:
    """:data:`HAN_ARM_RULE` — the Han runs of ``text``, deduped in first-appearance order."""
    out: list[str] = []
    for match in _HAN_RUN.finditer(unicodedata.normalize("NFC", text)):
        if match.group(0) not in out:
            out.append(match.group(0))
    return out


#: Stated, not implied (plan §2.5: "key tokens … state the rule"), and REWRITTEN for E10
#: finding 7: the question is NFC-folded, split on non-word characters, the four per-language
#: stoplists below are dropped, and EVERY surviving content token is kept — there is no cap. The
#: first-eight cap dropped exactly the discriminators questions put last (`cortex`, `m4`,
#: `лоджистикс`), which is what made the probe structurally uninformative. Tokens are ordered
#: LONGEST FIRST, because a long token is the rarer one on this corpus and the ordering is what a
#: lane re-reading the hits reads first. A NUMERAL and a token that was CAPITALISED in the
#: question survive every filter: they are the language-neutral discriminators, and a capitalised
#: token is a name however short it is.
KEY_TOKEN_RULE = (
    "NFC; split on non-word characters; drop the en/ru/de/es stoplists; keep every token of "
    ">= 3 characters; numerals and tokens capitalised in the question are ALWAYS kept "
    "(stoplist and length rule do not apply to them); dedupe keeping first appearance; order by "
    "length descending, then by first appearance; NO cap"
)

#: Kept as the DEFAULT of the optional cap only — no caller passes it (E10 finding 7 removed the
#: cap). ``None`` means "every content token".
MAX_KEY_TOKENS = None

#: Four closed, committed stoplists — one per surge language, so the rule is readable per language
#: and a word missing from one is visible (E10 finding 7b: `many one take use time home какова
#: компании` all reached the query). A capitalised token or a numeral is never stopped.
STOPWORDS_EN = frozenset(
    """
    the and for are was were with that this from which what when where who whom whose how why
    does did has have had been being into onto over under about above after before between
    than then them they their there here its it's you your our not any all some each such
    per via out off but nor yet can could should would may might must will shall
    many one two use used using time times home name give given take takes taken make made
    also more most much very other others same both few less least new old first last
    what's there's how's does it is are be am being does do done get got
    """.split()
)

STOPWORDS_RU = frozenset(
    """
    и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по только
    ее мне было вот от меня еще нет о из ему теперь когда даже ну вдруг ли если уже или ни
    быть был него до вас нибудь опять уж вам сказал ведь там потом себя ничего ей может они
    какой какая какое какие каком какого кто кого где когда почему сколько чем чём чего
    для при над под без через между этот эта это эти тот та те был была были
    какова каков каковы каково компании компания компанию фирма организация
    год года году лет раз разы много мало один одна одно два две три
    """.split()
)

STOPWORDS_DE = frozenset(
    """
    der die das und ist sind war waren mit von den dem des ein eine einer eines für auf aus
    nicht auch als bei nach wie wenn oder aber noch nur sich dass zum zur beim vom
    welche welcher welches wer wo wann warum wieviel viele haben hat wurde wurden werden
    viel mehr sehr schon man wird kann soll muss diese dieser dieses jene jener
    """.split()
)

STOPWORDS_ES = frozenset(
    """
    los las una unos unas que por con para como pero más este esta esos esas son era fue
    del sus sin sobre entre cuando donde quien cual cuál cuáles quién dónde cuándo cuánto
    porque muy también han hay ser está están fueron cuantos cuántos mucho muchos poco pocos
    año años vez veces uno dos tres
    """.split()
)

#: The union the rule applies. Kept as one name because the probe never knows, per token, which
#: language wrote it — a German question may quote an English product name.
STOPWORDS = frozenset(
    """
    the and for are was were with that this from which what when where who whom whose how why
    does did has have had been being into onto over under about above after before between
    than then them they their there here its it's you your our not any all some each such
    per via out off but nor yet can could should would may might must will shall
    и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по только
    ее мне было вот от меня еще нет о из ему теперь когда даже ну вдруг ли если уже или ни
    быть был него до вас нибудь опять уж вам сказал ведь там потом себя ничего ей может они
    какой какая какое какие каком какого кто кого где когда почему сколько чем чём чего
    для при над под без через между этот эта это эти тот та те был была были
    der die das und ist sind war waren mit von den dem des ein eine einer eines für auf aus
    nicht auch als bei nach wie wenn oder aber noch nur sich dass zum zur beim vom
    welche welcher welches wer wo wann warum wieviel viele haben hat wurde wurden werden
    los las una unos unas que por con para como pero más este esta esos esas son era fue
    del sus sin sobre entre cuando donde quien cual cuál cuáles quién dónde cuándo cuánto
    porque muy also han hay ser está están fueron
    """.split()
) | (STOPWORDS_EN | STOPWORDS_RU | STOPWORDS_DE | STOPWORDS_ES)

_WORD = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*", re.UNICODE)


def key_tokens(text: str, *, limit: int | None = MAX_KEY_TOKENS) -> list[str]:
    """The probe's key tokens — :data:`KEY_TOKEN_RULE`, and nothing implicit.

    ``limit`` exists for a caller that deliberately wants a short query; the probe itself passes
    ``None`` (E10 finding 7a: the first-eight cap dropped the discriminators).
    """
    normalized = unicodedata.normalize("NFC", text)
    out: list[tuple[int, str]] = []
    seen: set[str] = set()
    for order, match in enumerate(_WORD.finditer(normalized)):
        raw = match.group(0)
        token = raw.lower()
        if token in seen:
            continue
        # Discriminators survive the filters (E10 finding 7). A token carrying a DIGIT
        # (`m4`, `ahu-14`, `1450`) survives both rules; a token the question CAPITALISED is a
        # name and survives the LENGTH rule — but not the stoplist, or every question's first
        # word (`What`, `Was`, `Cuál`) would reach the query.
        has_digit = any(ch.isdigit() for ch in token)
        capitalised = raw[:1].isupper()
        if not has_digit:
            if token in STOPWORDS:
                continue
            if len(token) < 3 and not (capitalised and len(token) >= 2):
                continue
        seen.add(token)
        out.append((order, token))
    ranked = sorted(out, key=lambda pair: (-len(pair[1]), pair[0]))
    tokens = [token for _order, token in ranked]
    return tokens if limit is None else tokens[:limit]


# ---------------------------------------------------------------------------
# database (OI-201 posture: bounded, READ ONLY, index-backed, no vector column)
# ---------------------------------------------------------------------------


def _engine(dsn: str):
    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(url, pool_pre_ping=True, future=True)


def _read(engine, sql: str, params: dict[str, Any], expanding: tuple[str, ...] = ()):
    stmt = text(sql)
    for name in expanding:
        stmt = stmt.bindparams(bindparam(name, expanding=True))
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '30s'"))
        conn.execute(text("SET LOCAL work_mem = '32MB'"))
        rows = conn.execute(stmt, params).mappings().all()
        conn.rollback()
    return [dict(r) for r in rows]


def and_form(engine, query: str, regconfig: str) -> str:
    """``websearch_to_tsquery(<cfg>, query)`` as TEXT — the input ``relax_tsquery`` operates on.

    ``regconfig == HAN_ARM`` builds the stack's Han leg instead (``hybrid.ZH_LEG_SQL``):
    ``websearch_to_tsquery('simple', km.han_bigrams(query))``.
    """
    if regconfig == HAN_ARM:
        sql = "SELECT websearch_to_tsquery('simple', km.han_bigrams(:q))::text AS form"
    elif regconfig in REGCONFIGS:
        sql = f"SELECT websearch_to_tsquery('{regconfig}', :q)::text AS form"
    else:
        raise ValueError(f"unknown probe arm {regconfig!r}")
    rows = _read(engine, sql, {"q": query})
    return str(rows[0]["form"]) if rows else ""


#: The hit read. ``_ELIGIBLE`` is the stack's own predicate; ``NOT graphic_dropped`` is added the
#: way every claim-side tally adds it (OI-323) — a marker chunk is a canon record, never a hit.
_HIT_SQL = (
    "SELECT c.chunk_id, c.doc_id, d.sha256 AS doc_sha256, d.language AS doc_language,"
    "       c.language AS chunk_language, c.kind, c.seq, c.char_start, c.char_end,"
    "       ts_rank_cd(c.tsv, q) AS score, left(c.text, :snippet) AS snippet"
    "  FROM km.chunks c JOIN km.documents d USING (doc_id), CAST(:tq AS tsquery) q"
    f" WHERE numnode(q) > 0 AND c.tsv @@ q AND {_ELIGIBLE} AND NOT c.graphic_dropped"
    " ORDER BY score DESC, c.chunk_id LIMIT :k"
)


def fts_hits(
    engine, tsquery: str, *, limit: int = 10, snippet_chars: int = DEFAULT_SNIPPET_CHARS
) -> list[dict[str, Any]]:
    if not tsquery.strip():
        return []
    return _read(engine, _HIT_SQL, {"tq": tsquery, "k": limit, "snippet": snippet_chars})


#: Item languages whose QUESTION tokens are in a language the corpus barely carries, so the
#: question probe alone cannot find the documents that would answer it (E10 finding 7c: item 0003
#: probed `differenzdruck … gemessen` against an en/ru corpus and never reached the DP log). For
#: these the item's ``expected_answer`` — which carries the en/ru facts, the numerals and the
#: names — is probed as a SECOND, separately recorded query.
CROSS_LANGUAGE_PROBE = ("de", "es")

#: The query names, in report order. Both are recorded per item, always — an absent second query
#: is rendered as an empty hit set, never as a missing key.
QUERY_NAMES = ("question", "expected_answer")


def _run_query(
    engine,
    tokens: list[str],
    *,
    limit: int,
    snippet_chars: int,
    han: list[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """One token set over both regconfigs — plus the Han arm when ``han`` carries Han — the
    built queries and the merged top hits."""
    joined = " ".join(tokens)
    han = han or []
    han_text = " ".join(han)
    arms: list[tuple[str, str]] = [(regconfig, joined) for regconfig in REGCONFIGS]
    if han_text and query_carries_han(han_text):
        arms.append((HAN_ARM, han_text))
    queries: dict[str, dict[str, Any]] = {}
    merged: dict[str, dict[str, Any]] = {}
    for regconfig, arm_text in arms:
        form = and_form(engine, arm_text, regconfig) if arm_text else ""
        relaxed, stripped = relax_tsquery(form) if form else ("", 0)
        queries[regconfig] = {
            **({"han_runs": list(han), "rule": HAN_ARM_RULE} if regconfig == HAN_ARM else {}),
            "and_form": form,
            "relaxed": relaxed,
            "negations_stripped": stripped,
        }
        if not relaxed.strip():
            continue  # a stopword-only question probes nothing; never a bare scan
        for row in fts_hits(engine, relaxed, limit=limit, snippet_chars=snippet_chars):
            chunk_id = str(row["chunk_id"])
            row = {**row, "chunk_id": chunk_id, "doc_id": str(row["doc_id"]), "arm": regconfig}
            row["score"] = float(row["score"])
            previous = merged.get(chunk_id)
            if previous is None or row["score"] > previous["score"]:
                merged[chunk_id] = row
    hits = sorted(merged.values(), key=lambda r: (-r["score"], r["chunk_id"]))[:limit]
    return queries, hits


def probe_item(
    engine,
    item: dict[str, Any],
    *,
    limit: int = 10,
    snippet_chars: int = DEFAULT_SNIPPET_CHARS,
) -> dict[str, Any]:
    """Probe ONE unanswerable item. Pure report: hits, the queries, and how they were built.

    TWO queries are recorded (E10 finding 7c): the question's tokens, and — for a ``de``/``es``
    item — the tokens of its ``expected_answer``, which is where the language-neutral
    discriminators (numerals, unit symbols, proper names) of an en/ru corpus actually sit. Both
    hit sets are recorded separately AND merged, so the re-check can diff either.
    """
    question = str(item.get("question", ""))
    tokens = key_tokens(question)
    queries, hits = _run_query(
        engine, tokens, limit=limit, snippet_chars=snippet_chars, han=han_runs(question)
    )
    per_query: dict[str, dict[str, Any]] = {
        "question": {
            "key_tokens": tokens,
            "queries": queries,
            "hit_count": len(hits),
            "hit_doc_sha256": sorted({str(h["doc_sha256"]) for h in hits}),
        }
    }
    second_tokens: list[str] = []
    second_hits: list[dict[str, Any]] = []
    if str(item.get("language")) in CROSS_LANGUAGE_PROBE:
        expected = str(item.get("expected_answer", ""))
        second_tokens = key_tokens(expected)
        second_queries, second_hits = _run_query(
            engine, second_tokens, limit=limit, snippet_chars=snippet_chars, han=han_runs(expected)
        )
        per_query["expected_answer"] = {
            "key_tokens": second_tokens,
            "queries": second_queries,
            "hit_count": len(second_hits),
            "hit_doc_sha256": sorted({str(h["doc_sha256"]) for h in second_hits}),
        }
    else:
        per_query["expected_answer"] = {
            "key_tokens": [],
            "queries": {},
            "hit_count": 0,
            "hit_doc_sha256": [],
            "not_probed": "the item's language is not one of " + "/".join(CROSS_LANGUAGE_PROBE),
        }

    merged_hits: dict[str, dict[str, Any]] = {}
    for row in [*hits, *second_hits]:
        previous = merged_hits.get(row["chunk_id"])
        if previous is None or row["score"] > previous["score"]:
            merged_hits[row["chunk_id"]] = row
    all_hits = sorted(merged_hits.values(), key=lambda r: (-r["score"], r["chunk_id"]))[:limit]
    return {
        "item_id": item.get("id"),
        "question": item.get("question"),
        "language": item.get("language"),
        "unanswerable_kind": item.get("unanswerable_kind"),
        "key_tokens": tokens,
        "key_token_rule": KEY_TOKEN_RULE,
        "queries": queries,
        "per_query": per_query,
        "hit_count": len(all_hits),
        # F-4: the IDENTITY of what was hit — the set the re-check diffs. A count cannot move on a
        # saturated statistic, but a NEW document among the hits is exactly what "the enlarged
        # corpus may now answer this" looks like.
        "hit_doc_sha256": sorted({str(h["doc_sha256"]) for h in all_hits}),
        "hits": all_hits,
    }


def recheck_delta(recorded: dict[str, Any], now: dict[str, Any]) -> dict[str, Any]:
    """What CHANGED since the recorded probe — per item AND PER QUERY, by hit-document IDENTITY.

    The count is saturated by construction, so a count-only delta reads "0 items changed" whatever
    the enlarged corpus contains. `docs_new` is the reading; the count moves beside it.

    E10 finding 7c: the two queries (question tokens, and for de/es the expected_answer tokens)
    are diffed SEPARATELY as well as merged — a new hit reached only by the expected_answer query
    is exactly the case the question probe is blind to, and merging it away would hide it. An
    older record that carries no per-query identities reports ``recorded_identity_available``
    false for those queries rather than inventing an empty "before".
    """
    before_docs = recorded.get("hit_doc_sha256_per_item") or {}
    before_counts = recorded.get("hits_per_item") or {}
    before_per_query = recorded.get("hit_doc_sha256_per_item_per_query") or {}
    now_per_query = now.get("hit_doc_sha256_per_item_per_query") or {}
    delta: dict[str, Any] = {}
    for item_id, docs in (now.get("hit_doc_sha256_per_item") or {}).items():
        was = set(before_docs.get(item_id, []))
        is_now = set(docs)
        docs_new = sorted(is_now - was)
        docs_gone = sorted(was - is_now)
        count_before = before_counts.get(item_id)
        count_now = (now.get("hits_per_item") or {}).get(item_id)
        per_query: dict[str, Any] = {}
        for name in QUERY_NAMES:
            q_was = set((before_per_query.get(item_id) or {}).get(name, []))
            q_now = set((now_per_query.get(item_id) or {}).get(name, []))
            per_query[name] = {
                "docs_new": sorted(q_now - q_was),
                "docs_gone": sorted(q_was - q_now),
                "recorded_identity_available": name in (before_per_query.get(item_id) or {}),
            }
        changed_per_query = any(v["docs_new"] or v["docs_gone"] for v in per_query.values())
        if docs_new or docs_gone or count_before != count_now or changed_per_query:
            delta[item_id] = {
                "docs_new": docs_new,
                "docs_gone": docs_gone,
                "hit_count_before": count_before,
                "hit_count_now": count_now,
                "recorded_identity_available": item_id in before_docs,
                "per_query": per_query,
            }
    return delta


def load_items(pack_dir: Path) -> list[dict[str, Any]]:
    path = pack_dir / "items.jsonl"
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _arm_order(arms: set[str]) -> list[str]:
    """OI-699: an arm set in the probe's own order (the regconfigs, then the Han arm)."""
    return [a for a in (*REGCONFIGS, HAN_ARM) if a in arms]


def probe_pack(
    engine,
    items: list[dict[str, Any]],
    out_dir: Path,
    *,
    limit: int = 10,
    mode: str = "probe",
    snippet_chars: int = DEFAULT_SNIPPET_CHARS,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    hits_per_item: dict[str, int] = {}
    docs_per_item: dict[str, list[str]] = {}
    docs_per_item_per_query: dict[str, dict[str, list[str]]] = {}
    arms_per_item: dict[str, list[str]] = {}
    for item in items:
        if item.get("answerable", True):
            continue
        record = probe_item(engine, item, limit=limit, snippet_chars=snippet_chars)
        item_id = str(record["item_id"])
        docs_per_item[item_id] = record["hit_doc_sha256"]
        docs_per_item_per_query[item_id] = {
            name: list(record["per_query"][name]["hit_doc_sha256"]) for name in QUERY_NAMES
        }
        # OI-699: the arms ACTUALLY built for this item, over every query it ran
        ran = {arm for name in QUERY_NAMES for arm in record["per_query"][name]["queries"]}
        arms_per_item[item_id] = _arm_order(ran)
        (out_dir / f"{item_id}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        hits_per_item[item_id] = record["hit_count"]
    return {
        "tool": "eval/tools/surge/probe_unanswerable.py",
        "mode": mode,
        "generated_utc": datetime.now(UTC).isoformat(),
        "key_token_rule": KEY_TOKEN_RULE,
        # the FTS head's two regconfigs (kept for older readers) — NOT the whole arm set (OI-699)
        "regconfigs": list(REGCONFIGS),
        "han_arm": {"name": HAN_ARM, "rule": HAN_ARM_RULE, "runs_when": "the text carries Han"},
        "arms_run": _arm_order({a for arms in arms_per_item.values() for a in arms}),
        "arms_run_per_item": arms_per_item,
        "relaxation": "relax_tsquery (oi341_fts_ab), imported — PREREG-oi341 rule 7",
        "report_only": True,
        "interpretation": (
            "hit_count is near-saturated by construction (an OR of 5-8 content words matches "
            "something in almost any document set) — it is recorded for the re-check delta, not "
            "as evidence; the reading is the lane re-reading the hit text"
        ),
        "probed": len(hits_per_item),
        "items_with_hits": sum(1 for n in hits_per_item.values() if n),
        "hits_per_item": hits_per_item,
        "hit_doc_sha256_per_item": docs_per_item,
        # E10 finding 7c: the re-check diffs each query's hit set on its own.
        "queries_per_item": list(QUERY_NAMES),
        "hit_doc_sha256_per_item_per_query": docs_per_item_per_query,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pack", type=Path, default=Path("eval/real/gold/surge"))
    ap.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="where the hit files go (default: eval/reports/session-<N>/surge-probe/<mode>, "
        "gitignored) — NEVER the pack",
    )
    ap.add_argument("--snippet-chars", type=int, default=DEFAULT_SNIPPET_CHARS)
    ap.add_argument(
        "--session",
        type=int,
        default=DEFAULT_SESSION,
        help="session number for the default out-dir (the W8-6 re-check is a later session)",
    )
    ap.add_argument("--dsn", default=os.environ.get("KM_DATABASE_URL"))
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument(
        "--recheck",
        action="store_true",
        help="re-verify an existing pack against the current corpus and report the delta",
    )
    args = ap.parse_args(argv)
    if not args.dsn:
        print("no DSN (set KM_DATABASE_URL or pass --dsn)", file=sys.stderr)
        return 3
    try:
        items = load_items(args.pack)
    except OSError as exc:
        print(f"pack unavailable: {exc}", file=sys.stderr)
        return 3
    out_dir = args.out_dir or Path(default_out_root(args.session)) / (
        "recheck" if args.recheck else "probe"
    )
    summary = probe_pack(
        _engine(args.dsn),
        items,
        out_dir,
        limit=args.limit,
        mode="recheck" if args.recheck else "probe",
        snippet_chars=args.snippet_chars,
    )
    if args.recheck:
        try:
            recorded = json.loads((args.pack / "manifest.json").read_text(encoding="utf-8"))
            previous = recorded.get("probe_summary") or {}
        except (OSError, ValueError):
            previous = {}
        summary["delta_vs_recorded"] = recheck_delta(previous, summary)
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"probed {summary['probed']} unanswerable item(s); "
        f"{summary['items_with_hits']} with FTS hits (report-only) -> {out_dir}"
    )
    if args.recheck and summary.get("delta_vs_recorded"):
        changed = summary["delta_vs_recorded"]
        with_new = [i for i, d in changed.items() if d["docs_new"]]
        print(
            f"⚠ {len(changed)} item(s) changed since the recorded probe; "
            f"{len(with_new)} carry a NEW hit document: {', '.join(sorted(with_new)[:10])}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
