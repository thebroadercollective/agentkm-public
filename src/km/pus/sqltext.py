"""The Python constants that the SQL text of the personal store plane is pinned to
(``migrations/personal/0003_s4pu_store_plane.sql``, and ``0004_fa_fts_legs.sql`` for the full-text pair;
docs/plans/session-142/pus/CONTRACTS.md C-B, sections 2.3, 2.5).

The overlay file is frozen SQL: a ledgered overlay is never edited, and a later change is a NEW overlay file. The
search functions it creates carry copies of the corpus search statements with the store filter added, so the two
can drift apart silently: a leg added to the corpus full-text builder would be missing from a personal search and
nothing would fail. This module is the pin against that. It holds, as Python:

* the status vocabulary and the stage lists the status function reads (derived from the stage order by position);
* the eligibility predicate and the Han gate, as the corpus search code spells them;
* every function's frozen settings (the GUC set of the spike's GO) and who may execute it;
* the exact statement each search function builds for a store.

Two tests hold it in place. tests/unit/pus/test_sqltext.py reduces each statement here to its corpus form by a
short, stated list of rewrites and compares it with the corpus builder: a corpus change fails there until a new
overlay file follows. tests/integration/test_pus_overlay.py and test_pus_dense_functions.py read each live
function's statement and settings from the catalog and compare them with this module.

Nothing here executes SQL, and nothing here is a caller of the functions: retrieval calls them by name with bind
parameters. A store id reaches text only through :func:`km.pus.store_id.store_literal`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from km.pus.store_id import store_literal

# --- the document status (CONTRACTS section 3.2; overlay section 5) ------------------------------------------

#: The status values in decision order: the first rule that holds wins.
STATUS_VOCABULARY: Final[tuple[str, ...]] = (
    "failed",
    "waiting_for_ocr",
    "queued",
    "figures_pending",
    "searchable",
    "fully_processed",
)
#: A job is OPEN in these states.
OPEN_JOB_STATUSES: Final[tuple[str, ...]] = ("queued", "running", "blocked")
#: The stage whose open job reads "waiting for OCR".
STATUS_OCR_STAGE: Final = "ocr"
#: The last stage a document must have behind it to be searchable.
STATUS_LAST_PRE_STAGE: Final = "embed"
#: The last stage of a document's own chain: done there, with nothing open, is "fully processed".
STATUS_LAST_STAGE: Final = "contradict"
#: The stages up to and including ``embed``, without ``ocr``: an open one reads "queued".
STATUS_PRE_STAGES: Final[tuple[str, ...]] = (
    "identify",
    "parse",
    "figure",
    "normalize",
    "langdetect",
    "chunk",
    "embed",
)
#: The claim stages of a document's own chain: an open one reads "searchable". Session 147 K3 lane L1a: ``admit`` and
#: ``link`` (the new graph's stages, between relate and contradict) join it; overlay personal/0005 re-creates the
#: status function with this list (overlay 0003 is frozen by sha).
STATUS_CLAIM_STAGES: Final[tuple[str, ...]] = (
    "extract",
    "resolve",
    "relate",
    "admit",
    "link",
    "contradict",
)


def derive_status_stages(all_stages: Sequence[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(pre stages, claim stages)`` derived from a stage order BY POSITION: everything up to and including
    ``embed`` except ``ocr``, then everything after ``embed`` up to and including ``contradict``.

    The unit test compares the result for ``km.orchestrator.stages.ALL_STAGES`` with the two constants above, so
    a stage added to the order fails there until a new overlay file re-creates the status function."""
    stages = list(all_stages)
    i = stages.index(STATUS_LAST_PRE_STAGE)
    j = stages.index(STATUS_LAST_STAGE)
    if j <= i:
        raise ValueError("the stage order does not place the claim stages after embed")
    pre = tuple(s for s in stages[: i + 1] if s != STATUS_OCR_STAGE)
    return pre, tuple(stages[i + 1 : j + 1])


def sql_in_list(values: Sequence[str]) -> str:
    """``('a', 'b')`` for plain lowercase words (stage and status names); anything else is refused."""
    for v in values:
        if not v.replace("_", "").isalpha() or not v.islower():
            raise ValueError("not a plain lowercase word")
    return "(" + ", ".join("'" + v + "'" for v in values) + ")"


# --- the predicates shared with the corpus search code -----------------------------------------------------

#: The eligibility predicate. Equal to ``km.retrieval.hybrid._ELIGIBLE`` and ``km.retrieval.keyword_llm.ELIGIBLE``.
ELIGIBLE: Final = "c.retrievable AND d.status IN ('active', 'degraded')"
#: The Han character class. Equal to ``km.retrieval.keyword_llm.HAN_CLASS`` (migration 0040's spelling).
HAN_CLASS: Final = (
    "[\\U00003400-\\U00004DBF\\U00004E00-\\U00009FFF\\U0000F900-\\U0000FAFF\\U00020000-\\U0002FA1F]"
)

# --- the functions: settings and grants (CONTRACTS section 2.3) -----------------------------------------------

_DEFINER_PATH: Final = "pg_catalog, pg_temp"
_FORCE: Final = "force_custom_plan"


def _dense(ef_search: int) -> dict[str, str]:
    return {
        "search_path": _DEFINER_PATH,
        "plan_cache_mode": _FORCE,
        "enable_sort": "off",
        "hnsw.ef_search": str(ef_search),
        "hnsw.iterative_scan": "strict_order",
    }


#: Every function of the store plane -> its function-scoped settings, exactly as the catalog holds them. The three
#: dense sets are the frozen set of the spike's GO (eval/reports/session-141b/pus/spike-v3/PREREG-T1.7c.txt).
FUNCTION_SETTINGS: Final[dict[str, dict[str, str]]] = {
    "current_store": {"search_path": "pg_catalog"},
    "_pu_doc_status_of": {"search_path": "pg_catalog"},
    "store_stats": {"search_path": "pg_catalog, km, pg_temp"},
    "store_failures": {"search_path": "pg_catalog, km, pg_temp"},
    "_pu_fts_sql": {"search_path": _DEFINER_PATH},
    "personal_fts": {"search_path": _DEFINER_PATH, "plan_cache_mode": _FORCE},
    "personal_kw_candidates": {"search_path": _DEFINER_PATH, "plan_cache_mode": _FORCE},
    "personal_dense_text": _dense(400),
    "personal_dense_visual": _dense(250),
    "personal_page_ann": _dense(120),
    "personal_dense_exact": {"search_path": _DEFINER_PATH, "plan_cache_mode": _FORCE},
    "personal_entity_ann": {"search_path": _DEFINER_PATH, "plan_cache_mode": _FORCE},
}
#: The functions that run with their OWNER's rights (the owner is not subject to row-level security).
SECURITY_DEFINER: Final[frozenset[str]] = frozenset(
    {"store_stats", "store_failures", "personal_fts", "personal_kw_candidates"}
)
#: The functions the app role may execute: all but the statement builder, which only the owner calls.
APP_EXECUTE: Final[frozenset[str]] = frozenset(FUNCTION_SETTINGS) - {"_pu_fts_sql"}
#: The one function PUBLIC may execute: the scope helper keeps the right it has had since overlay 0001 (it
#: returns nothing but the caller's own setting).
PUBLIC_EXECUTE: Final[frozenset[str]] = frozenset({"current_store"})
#: The functions that take a store ARGUMENT (CONTRACTS section 1.3): caller-pinned by a lint test.
STORE_ARGUMENT_FUNCTIONS: Final[frozenset[str]] = frozenset(
    {"store_stats", "store_failures", "_pu_doc_status_of"}
)
#: The dense columns the exact route accepts.
DENSE_COLUMNS: Final[tuple[str, ...]] = ("embedding", "embedding_v")

# --- the statements (what each function executes for one store) -------------------------------------------------
# Bind parameters are positional, as inside the functions: $1 is the query (text, tsquery or vector), $2 the
# limit (or the unstemmed tsquery of the keyword scan), $3 the keyword scan's Han-only flag.


def _fts_leg(config: str, query: str, lit: str) -> str:
    return (
        "  SELECT c.chunk_id, pg_catalog.ts_rank_cd(c.tsv, q) AS score"
        "    FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id,"
        "         pg_catalog.websearch_to_tsquery('" + config + "'::regconfig, " + query + ") q"
        "   WHERE c.store_id = "
        + lit
        + " AND d.store_id = "
        + lit
        + " AND pg_catalog.numnode(q) > 0"
        " AND c.tsv @@ q"
        "     AND " + ELIGIBLE
    )


#: The two Farsi fold legs (overlay 0004; the corpus ``km.retrieval.hybrid.FA_LEG_SQL``): the split and the solid
#: spelling the index folds a Farsi chunk into (migration 0065).
FA_LEG_QUERIES: Final[tuple[str, ...]] = (
    "km.fa_fold(km.strip_bidi($1))",
    "km.fa_fold_solid(km.strip_bidi($1))",
)


def fts_statement(store: str, *, han: bool, fa: bool = False) -> str:
    """The statement of the full-text function: the english and russian legs, the Han bigram leg when ``han``,
    and the two Farsi fold legs when ``fa`` (overlay 0004). Mirrors ``km.retrieval.hybrid.build_fts_sql`` leg by
    leg, in its order."""
    lit = store_literal(store)
    legs = [_fts_leg("english", "$1", lit), _fts_leg("russian", "$1", lit)]
    if han:
        legs.append(_fts_leg("simple", "km.han_bigrams($1)", lit))
    if fa:
        legs.extend(_fts_leg("simple", q, lit) for q in FA_LEG_QUERIES)
    return (
        "WITH hits AS ("
        + "  UNION ALL".join(legs)
        + ") SELECT chunk_id, max(score) AS score FROM hits GROUP BY chunk_id"
        " ORDER BY score DESC, chunk_id LIMIT $2"
    )


def kw_candidates_statement(store: str) -> str:
    """The statement of the keyword candidate scan. Mirrors the ``cand`` CTE of
    ``km.retrieval.keyword_llm.tiered_sql``: the bag query ``$1``, or the unstemmed bag ``$2`` (on Han-bearing
    chunks only when ``$3``)."""
    lit = store_literal(store)
    return (
        "SELECT c.chunk_id, pg_catalog.ts_rank_cd(c.tsv, $1) AS flat_rank"
        "  FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
        " WHERE c.store_id = "
        + lit
        + " AND d.store_id = "
        + lit
        + "   AND pg_catalog.numnode($1) > 0"
        "   AND (c.tsv @@ $1"
        "        OR ($2 IS NOT NULL AND pg_catalog.numnode($2) > 0 AND c.tsv @@ $2"
        "            AND (NOT COALESCE($3, false) OR c.language = 'zh'"
        "                 OR c.text ~ '" + HAN_CLASS + "')))"
        "   AND " + ELIGIBLE
    )


def _dense_column(column: str) -> str:
    if column not in DENSE_COLUMNS:
        raise ValueError("not a dense column")
    return column


def dense_statement(store: str, column: str) -> str:
    """The statement of the text (``embedding``) and visual (``embedding_v``) dense functions: the corpus dense
    statement, unchanged, with the store literal on chunks and on documents."""
    lit = store_literal(store)
    col = _dense_column(column)
    return (
        "SELECT c.chunk_id, (1 - (c."
        + col
        + " OPERATOR(public.<=>) $1))::double precision AS score"
        "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
        " WHERE " + ELIGIBLE + " AND c." + col + " IS NOT NULL"
        "   AND c.store_id = "
        + lit
        + " AND d.store_id = "
        + lit
        + " ORDER BY c."
        + col
        + " OPERATOR(public.<=>) $1"
        " LIMIT $2"
    )


def dense_exact_statement(store: str, column: str) -> str:
    """The statement of the exact dense route: the dense statement ordered by distance ``+ 0`` (no index can
    supply that order) with the chunk id as the tie-break."""
    lit = store_literal(store)
    col = _dense_column(column)
    return (
        "SELECT c.chunk_id, (1 - (c."
        + col
        + " OPERATOR(public.<=>) $1))::double precision AS score"
        "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
        " WHERE " + ELIGIBLE + " AND c." + col + " IS NOT NULL"
        "   AND c.store_id = "
        + lit
        + " AND d.store_id = "
        + lit
        + " ORDER BY (c."
        + col
        + " OPERATOR(public.<=>) $1) + 0, c.chunk_id"
        " LIMIT $2"
    )


def page_ann_statement(store: str) -> str:
    """The statement of the page function: the router's page statement with the store literal."""
    lit = store_literal(store)
    return (
        "SELECT p.page_id AS id, (1 - (p.embedding OPERATOR(public.<=>) $1))::double precision AS score"
        "  FROM km.pages p LEFT JOIN km.entities e ON e.entity_id = p.entity_id"
        " WHERE p.current_rev >= 1 AND p.embedding IS NOT NULL"
        "   AND (p.entity_id IS NULL OR (e.status <> 'merged' AND e.merged_into IS NULL))"
        "   AND p.store_id = " + lit + " ORDER BY p.embedding OPERATOR(public.<=>) $1, p.page_id"
        " LIMIT $2"
    )


def entity_ann_statement(store: str) -> str:
    """The statement of the entity function: the router's entity statement, exact, with the store literal."""
    lit = store_literal(store)
    return (
        "SELECT e.entity_id AS id, (1 - (e.description_embedding OPERATOR(public.<=>) $1))::double precision"
        " AS score"
        "  FROM km.entities e"
        " WHERE e.status = 'active' AND e.description_embedding IS NOT NULL AND e.store_id = "
        + lit
        + " ORDER BY (e.description_embedding OPERATOR(public.<=>) $1) + 0, e.entity_id"
        " LIMIT $2"
    )


# --- the known-bad twins (for the leak harness and the tests; never for a product path) ------------------------
# A leg that reports "no foreign row" proves nothing unless the same leg reports a leak when the barrier is
# removed. These two builders return a product statement WITHOUT its store filter. They take no store: the
# statement they return names none.

_TWIN_PROBE_STORE: Final = "u:" + "0" * 32


def fts_statement_without_the_store_filter(*, han: bool = False, fa: bool = False) -> str:
    """KNOWN-BAD: the full-text statement with the store filter removed from every leg. A SECURITY DEFINER
    function that runs it returns every store's matches (a definer is not subject to row-level security)."""
    lit = store_literal(_TWIN_PROBE_STORE)
    filt = "c.store_id = " + lit + " AND d.store_id = " + lit + " AND "
    full = fts_statement(_TWIN_PROBE_STORE, han=han, fa=fa)
    twin = full.replace(filt, "")
    legs = 2 + (1 if han else 0) + (len(FA_LEG_QUERIES) if fa else 0)
    if full.count(filt) != legs or "store_id" in twin or _TWIN_PROBE_STORE in twin:
        raise AssertionError(
            "the full-text statement no longer carries its store filter in the pinned form"
        )
    return twin


def dense_statement_without_the_store_literal(column: str) -> str:
    """KNOWN-BAD: the dense statement without the store literal. As a SECURITY INVOKER function it is still
    held by row-level security; it returns foreign rows only once that is off on chunks AND on documents."""
    lit = store_literal(_TWIN_PROBE_STORE)
    filt = "   AND c.store_id = " + lit + " AND d.store_id = " + lit
    full = dense_statement(_TWIN_PROBE_STORE, column)
    twin = full.replace(filt, "")
    if full.count(filt) != 1 or "store_id" in twin or _TWIN_PROBE_STORE in twin:
        raise AssertionError(
            "the dense statement no longer carries its store literal in the pinned form"
        )
    return twin


__all__ = [
    "APP_EXECUTE",
    "DENSE_COLUMNS",
    "ELIGIBLE",
    "FA_LEG_QUERIES",
    "FUNCTION_SETTINGS",
    "HAN_CLASS",
    "OPEN_JOB_STATUSES",
    "PUBLIC_EXECUTE",
    "SECURITY_DEFINER",
    "STATUS_CLAIM_STAGES",
    "STATUS_LAST_PRE_STAGE",
    "STATUS_LAST_STAGE",
    "STATUS_OCR_STAGE",
    "STATUS_PRE_STAGES",
    "STATUS_VOCABULARY",
    "STORE_ARGUMENT_FUNCTIONS",
    "dense_exact_statement",
    "dense_statement",
    "dense_statement_without_the_store_literal",
    "derive_status_stages",
    "entity_ann_statement",
    "fts_statement",
    "fts_statement_without_the_store_filter",
    "kw_candidates_statement",
    "page_ann_statement",
    "sql_in_list",
]
