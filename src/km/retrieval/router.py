"""Query router — point-only vs point+synthesis (Wave 5 Task 9; Design §7, FR-R6/M1).

``route`` classifies a query DETERMINISTICALLY first:

1. **Normalize** the query (NFC + whitespace) — this IS FR-R6's "rewrite" (M1); it is
   the ``normalized_query`` recorded in ``retrieval_traces.router``.
2. **Deterministic match** (no generation call): a trigram alias match at/above
   ``[router].alias_trigram_min`` AND an HNSW ANN probe over ``km.pages`` + ``km.entities``
   (``SET LOCAL hnsw.ef_search`` per the retrieval invariant) at cosine ≥
   ``[router].ann_probe_cosine_min`` populate the matched ``entity_ids`` / ``page_ids``.
3. **Question-shape patterns** — a bilingual (EN/RU) aggregate-phrasing list. A pattern hit
   OR any deterministic match short-circuits to ``point+synthesis`` WITHOUT an LLM call.
4. **LLM fallback** — only when the patterns are silent AND nothing matched, a single
   phase-resolved generation call (``generate_model()``: km-extract-1 during ingestion,
   km-generate during retrieval — OI-122; ``[router].llm_max_tokens``) decides point vs
   synthesis.

``mode`` ALWAYS includes point — there is no synthesis-only path (the point path always
runs). ``signals`` is the dict persisted to ``retrieval_traces.router`` (M1).

E9 B1: ``_QUESTION_SHAPE_PATTERNS`` was DELIBERATELY not extended to Chinese when ``zh`` became
a legal ``query_language`` (D4 §2.6 hazard: a two-character zh pattern fires inside unrelated
compounds, so it would silently over-trigger synthesis). A zh query reaches step 4 like any
other unpatterned query — deferred with a trigger (OI-269: the row filed at the B1
records step, trigger = a B7 zh query log).
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import text

from km.common.config import REPO_ROOT, cfg_value, generate_model
from km.common.llm import thinking_kwargs
from km.ingest.embed import vector_literal
from km.retrieval.qlang import normalize_query
from km.retrieval.types import RouteDecision

if TYPE_CHECKING:  # pragma: no cover
    from km.common.llm import LLMClient
    from km.retrieval.graph import GraphRecord
    from km.retrieval.kg_arm import KgArmResult

__all__ = ["route"]

_PROMPT_PATH = REPO_ROOT / "prompts" / "router" / "v1.md"

#: Bilingual question-shape patterns (casefolded substring match). A hit means the query
#: asks for an aggregate/comparison/overview/contradiction view → point+synthesis, no LLM.
_QUESTION_SHAPE_PATTERNS: tuple[str, ...] = (
    # English
    "everything about",
    "all about",
    "compare",
    "comparison",
    "across",
    "differences between",
    "contradiction",
    "conflicting",
    "overview of",
    # Russian
    "расскажи о",
    "расскажи про",
    "сравни",
    "сравнение",
    "противореч",  # противоречие / противоречия
    "всё о ",
    "все о ",
)


@lru_cache(maxsize=1)
def _system_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8").strip()


def _match_patterns(normalized_query: str) -> tuple[str, ...]:
    """Return the question-shape patterns present in ``normalized_query`` (casefolded)."""
    low = normalized_query.casefold()
    return tuple(p for p in _QUESTION_SHAPE_PATTERNS if p in low)


def _set_probe_session(conn, cfg) -> None:
    """``SET LOCAL hnsw.ef_search`` covering the probe depth (retrieval invariant, M15).

    Must run inside a transaction (SET LOCAL). ef covers ``ann_probe_top_k`` and never
    drops below the configured retrieval ef floor.
    """
    ef = max(
        int(cfg_value(cfg, "router.ann_probe_top_k")),
        int(cfg_value(cfg, "retrieval.hnsw_ef_search", 64)),
    )
    conn.execute(text("SELECT set_config('hnsw.ef_search', :ef, true)"), {"ef": str(ef)})


#: OI-555 (session 132): each arm carries the pg_trgm ``%`` operator so the three GIN trigram indexes
#: (``entity_aliases_alias_trgm`` / ``_translit_trgm`` / ``_translit_en_trgm``) can serve it — the old bare
#: ``similarity(col, :q) >= :min`` is a function call no index can use, so every router call seq-scanned the
#: table. ``%`` is ``similarity >= pg_trgm.similarity_threshold``; :func:`_alias_matches` sets that threshold to
#: ``:min`` for this statement alone. The explicit ``similarity(...) >= :min`` stays beside it, so the result is
#: the old predicate's EVEN IF the threshold were not applied (any effective threshold <= :min only widens the
#: index candidate set; the recheck then decides). A NULL translit column makes its arm NULL (false) as before.
_ALIAS_SQL = text(
    """
    SELECT ea.entity_id AS id,
           max(GREATEST(similarity(ea.alias, :q),
                        similarity(COALESCE(ea.alias_translit, ''), :q),
                        similarity(COALESCE(ea.alias_translit_en, ''), :q))) AS score
      FROM km.entity_aliases ea
      JOIN km.entities e ON e.entity_id = ea.entity_id
     WHERE e.status = 'active'
       AND ((ea.alias % :q AND similarity(ea.alias, :q) >= :min)
            OR (ea.alias_translit % :q AND similarity(ea.alias_translit, :q) >= :min)
            OR (ea.alias_translit_en % :q AND similarity(ea.alias_translit_en, :q) >= :min))
     GROUP BY ea.entity_id
     ORDER BY score DESC, ea.entity_id
     LIMIT :k
    """
)

_TRGM_THRESHOLD_SQL = text("SELECT set_config('pg_trgm.similarity_threshold', :t, true)")
#: Plain SQL savepoint (not ``Connection.begin_nested``) so any object with ``execute`` — the unit tests' fakes,
#: the offline probes — drives the same statements; SQLAlchemy does not track it and does not need to.
_SAVEPOINT_SQL = text("SAVEPOINT km_router_alias")
_ROLLBACK_SAVEPOINT_SQL = text("ROLLBACK TO SAVEPOINT km_router_alias")
_RELEASE_SAVEPOINT_SQL = text("RELEASE SAVEPOINT km_router_alias")

_ANN_ENTITY_SQL = text(
    """
    SELECT entity_id AS id,
           1 - (description_embedding <=> CAST(:qvec AS vector)) AS score
      FROM km.entities
     WHERE status = 'active' AND description_embedding IS NOT NULL
     ORDER BY description_embedding <=> CAST(:qvec AS vector), entity_id
     LIMIT :k
    """
)

_ANN_PAGE_SQL = text(
    """
    SELECT p.page_id AS id,
           1 - (p.embedding <=> CAST(:qvec AS vector)) AS score
      FROM km.pages p
      LEFT JOIN km.entities e ON e.entity_id = p.entity_id
     WHERE p.current_rev >= 1 AND p.embedding IS NOT NULL
       -- OI-197: a page whose backing entity was merged away is not a candidate. Mirrors the
       -- guard km.retrieval.synth_select already applies to the ANSWER path
       -- (synth_select.py:112). Topic pages have entity_id NULL, hence the LEFT JOIN + IS NULL
       -- arm; without it every topic page would drop out of the arm.
       AND (p.entity_id IS NULL
            OR (e.status <> 'merged' AND e.merged_into IS NULL))
     ORDER BY p.embedding <=> CAST(:qvec AS vector), p.page_id
     LIMIT :k
    """
)


#: PUS-P4-H3 (lane E-API-2): the two ANN statements of a PERSONAL request — the functions of overlay 0003 by name
#: (``km.personal_entity_ann`` exact, ``km.personal_page_ann`` on the store's own page index), each putting the
#: caller's store literal into its own statement. Same binds and the same order as the corpus statements above.
_PERSONAL_ANN_ENTITY_SQL = text(
    "SELECT id, score FROM km.personal_entity_ann(CAST(:qvec AS vector), :k) ORDER BY score DESC, id"
)
_PERSONAL_ANN_PAGE_SQL = text(
    "SELECT id, score FROM km.personal_page_ann(CAST(:qvec AS vector), :k) ORDER BY score DESC, id"
)


def ann_statements(personal: bool):
    """(entity ANN, page ANN) for the request: the corpus statements, or the store's functions."""
    if personal:
        return _PERSONAL_ANN_ENTITY_SQL, _PERSONAL_ANN_PAGE_SQL
    return _ANN_ENTITY_SQL, _ANN_PAGE_SQL


def _alias_matches(conn, cfg, normalized_query: str) -> list[tuple[UUID, float]]:
    """Active entities whose alias (or either transliteration) is trigram-similar to the question (OI-555 form).

    The threshold ``[router].alias_trigram_min`` must lie in (0, 1]: at 0 the ``%`` operator itself still matches every
    row, but the trigram INDEX path cannot return rows that share no trigram with the question, so the result set would
    depend on the plan chosen (Fable r1 MINOR-1, session 132); the GUC refuses values above 1. The transaction-local threshold is set inside a SAVEPOINT that is rolled back after
    the rows are fetched, so the caller's own ``pg_trgm.similarity_threshold`` (the KG arm sets its own) is untouched.
    """
    mn = float(cfg_value(cfg, "router.alias_trigram_min"))
    if not 0.0 < mn <= 1.0:  # NaN fails this too
        raise ValueError(f"[router].alias_trigram_min must be in (0, 1], got {mn!r}")
    conn.execute(_SAVEPOINT_SQL)
    try:
        conn.execute(_TRGM_THRESHOLD_SQL, {"t": repr(mn)})
        rows = conn.execute(
            _ALIAS_SQL,
            {"q": normalized_query, "min": mn, "k": int(cfg_value(cfg, "router.ann_probe_top_k"))},
        ).all()
    finally:
        # Read-only work: the rollback exists to restore the threshold GUC (it also clears an aborted state, so a
        # failed statement here leaves the caller's transaction usable); the release then drops the savepoint.
        conn.execute(_ROLLBACK_SAVEPOINT_SQL)
        conn.execute(_RELEASE_SAVEPOINT_SQL)
    return [(r.id, float(r.score)) for r in rows]


def _ann_matches(conn, cfg, sql, qvec: list[float]) -> list[tuple[UUID, float]]:
    cos_min = float(cfg_value(cfg, "router.ann_probe_cosine_min"))
    rows = conn.execute(
        sql,
        {"qvec": vector_literal(qvec), "k": int(cfg_value(cfg, "router.ann_probe_top_k"))},
    ).all()
    # Filter in Python: a NaN cosine (e.g. degenerate embedding) sorts as > any number in
    # Postgres, so the threshold check MUST reject it here rather than in SQL.
    return [(r.id, float(r.score)) for r in rows if float(r.score) >= cos_min]


def _graph_pages(
    conn,
    graph: GraphRecord,
    *,
    kg: KgArmResult | None,
    selected_chunk_ids: tuple[UUID, ...],
    probe_pages: tuple[UUID, ...],
) -> tuple[tuple[UUID, ...], dict]:
    """H-PAGE (DESIGN-KG 1.10.2): the link's pages first, then its one-hop neighbours' (F-3), then F-5's, at most
    ``pages_max`` together, then the probe's pages that are not among them (one page per entity: an entity page is
    unique per entity, so by page id)."""
    from km.retrieval.graph_reads import entity_pages, f5_entities
    from km.retrieval.kg_match import DEFAULT_PARAMS

    arms = graph.arms
    cap = arms.pages_max
    linked = [m.entity_id for m in kg.admitted] if (kg is not None and arms.link) else []
    hop = [e for e in (kg.neighbours if (kg is not None and arms.link) else ()) if e not in linked]
    with graph.step("pages"):
        by_link = entity_pages(conn, linked, limit=cap)
        by_hop = entity_pages(conn, hop, limit=cap - len(by_link)) if len(by_link) < cap else []
    got = len(by_link) + len(by_hop)
    by_f5: list[tuple[UUID, UUID]] = []
    if arms.f5 and got < cap:
        with graph.step("f5"):
            have = {e for _p, e in (*by_link, *by_hop)}
            named = [
                e
                for e in f5_entities(conn, selected_chunk_ids, hub_df=DEFAULT_PARAMS.hub_df)
                if e not in have
            ]
            by_f5 = entity_pages(conn, named, limit=cap - got)
    first = [p for p, _e in (*by_link, *by_hop, *by_f5)]
    seen = set(first)
    ordered = (*first, *(p for p in probe_pages if p not in seen))
    sig = {"pages_link": len(by_link), "pages_hop": len(by_hop), "pages_f5": len(by_f5)}
    for k, v in sig.items():
        graph.count(k, v)
    return ordered, sig


def _ordered_ids(scored: dict[UUID, float]) -> tuple[UUID, ...]:
    """Deterministic id order: best cosine/similarity first, ties by uuid text."""
    return tuple(eid for eid, _ in sorted(scored.items(), key=lambda kv: (-kv[1], str(kv[0]))))


#: The router's closed reply set (P6, session 116 lane SW3): the decoding constraint the
#: ``[router] llm_fallback_choice_grammar`` lever sends, and the exact-match parse under it.
ROUTER_CHOICES: tuple[str, str] = ("point", "synthesis")


def choice_grammar_enabled(cfg) -> bool:
    """``[router] llm_fallback_choice_grammar`` — km.toml-only, default OFF (read like
    ``resolve.disambiguator_choice_enabled``: the raw toml when handed a Config, else the dict).
    A non-boolean refuses loudly."""
    toml = getattr(cfg, "toml", cfg)
    if not isinstance(toml, dict):
        return False
    value = (toml.get("router") or {}).get("llm_fallback_choice_grammar", False)
    if not isinstance(value, bool):
        raise ValueError(f"[router].llm_fallback_choice_grammar must be a boolean, got {value!r}")
    return value


def classify_messages(normalized_query: str) -> list[dict]:
    """The classification call's messages (shared with the P6 offline harness)."""
    return [
        {"role": "system", "content": _system_prompt()},
        {"role": "user", "content": f"<question>\n{normalized_query}\n</question>"},
    ]


def parse_verdict(out: str, *, grammar: bool) -> str:
    """Map the model's reply to a verdict. Lever OFF: today's substring rule (a hedged "not
    synthesis" reads synthesis; a Russian "синтез" reads point). Lever ON: the reply must BE one
    of ROUTER_CHOICES (whitespace-trimmed); anything else — a grammar that did not bind — fails
    toward point, the cheaper error the prompt names, never a substring guess."""
    if grammar:
        v = out.strip()
        return v if v in ROUTER_CHOICES else "point"
    return "synthesis" if "synth" in out.casefold() else "point"


def classify_extra_body(cfg) -> dict:
    """The classification call's extra_body WITHOUT the thinking flag (shared with the P6 offline
    harness; each call site adds ``thinking_kwargs(False)`` itself, where the pin test reads it)."""
    # OI-57: bust the LiteLLM response cache. This body is byte-identical for a repeated query,
    # so a cached hit would pin a stale point/synthesis verdict across a serving-side change
    # behind the same alias (model swap, restart, retune). The streaming twin
    # (`generate_stream`) and rerank/embed/OCR bust unconditionally.
    body: dict = {"cache": {"no-cache": True}}
    if choice_grammar_enabled(cfg):
        body["structured_outputs"] = {"choice": list(ROUTER_CHOICES)}
    return body


def _classify(llm: LLMClient, cfg, normalized_query: str) -> str:
    """Single phase-resolved generation classification call -> 'point' | 'synthesis' (OI-122)."""
    body = classify_extra_body(cfg)
    out = llm.generate(
        classify_messages(normalized_query),
        model=generate_model(cfg),
        max_tokens=int(cfg_value(cfg, "router.llm_max_tokens")),
        temperature=0.0,
        extra_body={
            **body,
            # Owner rulings 2026-09-13/14 (S86 window-2 prep plan §1 rule 9): the serve THINKS
            # BY DEFAULT — an ABSENT `chat_template_kwargs` is `enable_thinking=true`, so the
            # model spends its whole budget on `reasoning_content` and returns EMPTY `content`.
            # Against this call site's 16-token verdict budget that is a certain
            # `finish_reason='length'` with no content: the D-IMPL-13 retry doubles to 32, is
            # empty again, and `LLMEmptyAnswer` is raised — which `ask._route_decision` degrades
            # to point-only (74 of 992 surge run-3 items, 74 again in the repeat, 0 in run 2's
            # pre-parser serve). A point/synthesis verdict is a single word: no trace, ever.
            # This is NOT the composer's `[composer].reasoning` lever (a different call site
            # whose 8192-token budget asks for the trace on purpose).
            **thinking_kwargs(False),
        },
    )
    return parse_verdict(out, grammar="structured_outputs" in body)


def route(
    conn,
    llm: LLMClient,
    cfg,
    *,
    query: str,
    query_language: str,
    kg: KgArmResult | None = None,
    graph: GraphRecord | None = None,
    selected_chunk_ids: tuple[UUID, ...] = (),
) -> RouteDecision:
    """Classify ``query`` as point-only or point+synthesis (Fixed interfaces, Task 9).

    ``kg`` (session 111 redesign row 3, DARK — present only when retrieval.redesign.pool_quota_kg > 0): the point path's
    knowledge-graph arm already matched the question's entities (names INSIDE the question on four alias columns + the
    description ANN over BOTH statuses). Its ADMITTED matches REPLACE the whole-question alias SQL and the active-only
    entity ANN — no double lookup — and its question embedding feeds the page ANN (no second embed). ``matched_by``
    records ``"kg"``. Under the lever the entity set therefore carries provisional and n-gram-matched entities, so more
    questions route point+synthesis (quantified offline by lane r3's gate, report-only). ``kg=None`` is today's path.

    ``graph`` (K3 lane L7, DESIGN-KG 1.10.4; passed only when the ask is not today's, so a lever-off call is the
    pre-lane call byte for byte): its arms turn today's probes off (A0: no entity probe, no page probe; the route is the
    patterns and the model fallback alone) and add the GRAPH'S PAGES (H-PAGE): the published pages of the link's admitted
    entities, then F-5's (the entities ``selected_chunk_ids`` name), at most ``pages_max``, placed BEFORE the probe's pages,
    one page per entity. ``signals.graph`` then counts them.
    """
    from km.retrieval.hybrid import personal_request

    nq = normalize_query(query)
    patterns = _match_patterns(nq)
    # PUS-P4-H3: decided once (a personal plane with no request store refuses here)
    ent_sql, page_sql = ann_statements(personal_request())

    arms = graph.arms if graph is not None else None
    entity_probe = arms is None or arms.entity_probe
    page_probe = arms is None or arms.page_probe
    # Deterministic arms run ALWAYS so the matched ids are populated even on a pattern hit.
    _set_probe_session(conn, cfg)
    qvec: list[float] | None
    if kg is None:
        if entity_probe:
            alias = _alias_matches(conn, cfg, nq)
            qvec = llm.embed_texts([nq])[0]
            ann_ent = _ann_matches(conn, cfg, ent_sql, qvec)
        else:  # K3 L7 A0: no entity probe (and no embed unless the page probe runs)
            alias, ann_ent = [], []
            qvec = llm.embed_texts([nq])[0] if page_probe else None
        kg_ent: list[tuple[UUID, float]] = []
    else:
        alias, ann_ent = [], []
        kg_ent = [(m.entity_id, float(m.match)) for m in kg.admitted]
        qvec = list(kg.qvec_text) if kg.qvec_text is not None else llm.embed_texts([nq])[0]
    ann_page = _ann_matches(conn, cfg, page_sql, qvec) if page_probe and qvec is not None else []

    entity_scores: dict[UUID, float] = {}
    for eid, score in [*alias, *ann_ent, *kg_ent]:
        if score > entity_scores.get(eid, float("-inf")):
            entity_scores[eid] = score
    page_scores = {pid: score for pid, score in ann_page}

    entity_ids = _ordered_ids(entity_scores)
    page_ids = _ordered_ids(page_scores)
    graph_signals: dict | None = None
    if graph is not None and arms is not None and arms.pages_max > 0:
        page_ids, graph_signals = _graph_pages(
            conn, graph, kg=kg, selected_chunk_ids=selected_chunk_ids, probe_pages=page_ids
        )

    matched_by: list[str] = []
    if patterns:
        matched_by.append("pattern")
    if alias:
        matched_by.append("alias")
    if ann_ent:
        matched_by.append("ann_entity")
    if kg_ent:
        matched_by.append("kg")
    if ann_page:
        matched_by.append("ann_page")
    if graph_signals is not None and sum(graph_signals.values()):
        matched_by.append("graph_pages")

    synthesis = bool(patterns) or bool(entity_ids) or bool(page_ids)
    path = "deterministic" if synthesis else "point"

    if not synthesis and bool(cfg_value(cfg, "router.llm_fallback")):
        matched_by.append("llm")
        path = "llm"
        if _classify(llm, cfg, nq) == "synthesis":
            synthesis = True

    signals = {
        "normalized_query": nq,
        "query_language": query_language,
        "path": path,
        "matched_by": matched_by,
        "patterns": list(patterns),
        "probe_hits": {"entities": len(entity_ids), "pages": len(page_ids)},
    }
    if graph is not None:
        signals["graph"] = graph_signals or {"pages_link": 0, "pages_hop": 0, "pages_f5": 0}
    return RouteDecision(
        mode="point+synthesis" if synthesis else "point",
        entity_ids=entity_ids,
        page_ids=page_ids,
        normalized_query=nq,
        signals=signals,
    )
