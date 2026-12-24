"""Knowledge-graph arm, part 1 — question -> admitted entities (session 111 lane r3; redesign row 3, RD C.1/C.5).

DARK: nothing in the /ask path calls this unless ``retrieval.redesign.pool_quota_kg`` > 0 (see ``km.retrieval.hybrid``).
Every function takes EXPLICIT parameters (:class:`KgParams`) — only the hybrid integration reads config — so the offline
gate (scripts/s111/r3/kg_reach.py) runs the built code with the PREREG's arms without touching km.toml.

Routes (all run inside the CALLER's read transaction; ``SET LOCAL`` only):
  (a) ``alias``       — every word n-gram of the question (and every Han character n-gram) equal, case-insensitively, to a
                        stored alias in ANY of the four alias columns (alias, GOST translit, BGN translit, pinyin). The
                        per-n-gram ``ILIKE`` is served by each column's GIN trigram index (lane r3 probe p02).
  (a') ``alias_fuzzy`` — n-grams with no exact hit, >= ``fuzzy_min_chars`` characters and at most ``fuzzy_max_words``
                        words, matched by trigram ``%`` at ``pg_trgm.similarity_threshold`` (SET LOCAL, never set_limit()).
  (b) ``ann``         — HNSW over entity description embeddings, BOTH statuses (R-110-13), cosine >= ``ann_cosine_min``.
  (c) ``bridge``      — the question-time cross-script bridge (R-110-16; session 112 lane r3b, km.retrieval.kg_bridge): a
                        caller-supplied callable run INSIDE the seam guard ``_run_bridge_scoped`` (a read-only savepoint,
                        always rolled back, whose four prior values — transaction_read_only, the transaction id, the
                        trigram threshold, this backend's advisory-lock count — must be unchanged after, else
                        BridgeWriteRefused). The guard is here, at the seam, so no bridge author has to remember it.
Translations (RD C.1(c), lane r2) enter as extra ``queries`` — each one runs through route (a).

Admission (the specificity rule, RD C.1(a) rev 3, PREREG-kg-reach section 3): an alias-route entity is admitted iff
1 <= df(e) < ``hub_df`` AND the MATCHED ALIAS is rare: its tsquery is non-empty in english | russian | Han-bigram, the
entities carrying it have >= 1 claim chunk (cc), and its UNCAPPED mention count <= ``rarity_r`` x cc (mentions = 0 admits).
An ANN/bridge entity is admitted iff 1 <= df(e) < ``hub_df``. df = distinct documents over the entity's live claims.
Nothing here writes; ``review_items`` scores are never read (OI-110).

THE LINK (K3 lane L7; DESIGN-KG r1.6 1.10.1 F-1): the same routes with ``KgParams.link`` on, re-based three ways and
nothing else: (i) ADMISSION BY STANDING AND MENTIONS: a row is a candidate only when it passes the standing predicate
(km.graph.contract.fragments: never a 'holder' or a 'retired' row, whatever any lever says), and df / cc count the
documents / chunks of its MENTIONS as well as of its live, visible facts, so a named relation end with no fact of its own
is found; (ii) the Farsi columns join the four: ``alias_translit_fa`` (an ILIKE / trigram leg like the others) and
``alias_key_fa`` (an equality on the Farsi key of each n-gram that carries an Arabic letter, km.claims.fa_key); (iii) the
specificity rule is kept as it is (a rare alias, not a hub), over those counts. With ``link`` off every statement is the
session-111 one, byte for byte.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from uuid import UUID

from sqlalchemy import text

from km.claims.fa_key import fa_key, has_arabic_letter
from km.graph.contract.fragments import hide_predicate, standing_predicate
from km.ingest.embed import vector_literal

__all__ = [
    "ALIAS_COLUMNS",
    "BridgeScopeError",
    "BridgeWriteRefused",
    "DEFAULT_PARAMS",
    "EntityMatch",
    "KgParams",
    "alias_rarity",
    "escape_like",
    "match_entities",
    "ngrams",
]

ALIAS_COLUMNS: tuple[str, ...] = (
    "alias",
    "alias_translit",
    "alias_translit_en",
    "alias_translit_pinyin",
)
#: THE LINK's ILIKE / trigram columns: the four and the Farsi transliteration (its GIN trigram index serves both legs).
LINK_ALIAS_COLUMNS: tuple[str, ...] = (*ALIAS_COLUMNS, "alias_translit_fa")
#: THE LINK's equality column: the Farsi key (btree index entity_aliases_key_fa), matched by the key of an n-gram.
FA_KEY_COLUMN = "alias_key_fa"

ROUTE_ALIAS = "alias"
ROUTE_ALIAS_FUZZY = "alias_fuzzy"
ROUTE_ANN = "ann"
ROUTE_BRIDGE = "bridge"


@dataclass(frozen=True)
class KgParams:
    """Every constant of the arm (PREREG-kg-reach section 3). Defaults = the pinned MAIN arm."""

    statuses: tuple[str, ...] = ("active", "provisional")
    route_alias: bool = True
    route_ann: bool = True
    fuzzy: bool = True
    fuzzy_threshold: float = 0.6
    fuzzy_min_chars: int = 5
    fuzzy_max_words: int = 2
    specificity: bool = True
    hub_df: int = 50
    rarity_r: float = 5.0
    ann_k: int = 10
    ann_cosine_min: float = 0.55
    # part 2 (km.retrieval.kg_arm)
    w_active: float = 1.0
    w_provisional: float = 0.5
    damping: bool = True
    quota: int | None = 20
    per_entity_doc_cap: int = 2
    relation_hop: bool = True
    relation_weight: float = 0.5
    # the cross-script bridge (session 112 lane r3b, km.retrieval.kg_bridge) — read ONLY by the bridge; MAIN is unchanged
    bridge_theta: float = (
        0.6  # trigram threshold of the bridge's fuzzy leg (= fuzzy_threshold at plan time)
    )
    bridge_max_probes: int = 64  # probe cap per question
    bridge_min_trgm_chars: int = 5  # a Latin probe shorter than this never enters the trigram leg
    bridge_min_pinyin_chars: int = (
        6  # a pinyin probe (spaces removed) shorter than this never enters the trigram leg
    )
    bridge_cyr_rarity: bool = (
        True  # the source-script rarity conjunct (n-gram mentions <= R x pooled claim chunks)
    )
    bridge_phi: float | None = (
        None  # BQ-PHI: description cosine to the question vector >= phi (None = off)
    )
    bridge_require_capital: bool = (
        False  # CAP: the n-gram's first token capitalised and not sentence-initial
    )
    # session 113 lane L-BR row 1 (owner finding F-113-1; controller ruling D-BR-1): the ENGLISH-convention forms
    # (km.claims.translit.english_variants) join the Cyrillic candidate set; off = session 112's plan byte for byte
    bridge_english: bool = False
    bridge_min_exact_chars: int = (
        3  # a probe shorter than this never enters the plan (a no-op for today's variants)
    )
    # K3 lane L7 (DESIGN-KG 1.10.1 F-1): THE LINK's re-basing (module docstring); off = every statement as session 111's
    link: bool = False
    # F-3 (DESIGN-KG 1.10.1): with the link, ONE hop over km.relations to at most this many far ends per linked entity
    neighbours_max: int = 5


DEFAULT_PARAMS = KgParams()


@dataclass(frozen=True)
class EntityMatch:
    entity_id: UUID
    status: str
    entity_type: str
    routes: tuple[str, ...]
    match: float  # max over the routes that ADMIT it (over all routes when not admitted)
    df: int
    admitted: bool
    reason: str  # 'admitted' | 'df_zero' | 'df_hub' | 'not_rare' | 'empty_query' | 'no_claims'
    aliases: tuple[str, ...] = field(default=(), compare=False)  # matched stored alias strings


#: ASCII ESCAPES (Fable branch r1 NIT 9 on lane r3b): the same three ranges the pasted-glyph literal carried at b27ba57c9
#: (U+3400-U+4DBF, U+4E00-U+9FFF, U+F900-U+FAFF), written so no NFC pass can move them; pinned by lane r3b's unit test.
_HAN = re.compile("[\\u3400-\\u4dbf\\u4e00-\\u9fff\\uf900-\\ufaff]+")
_EDGE = re.compile(r"^[\W_]+|[\W_]+$")


def ngrams(q: str, *, max_words: int = 4, han_max: int = 12) -> list[str]:
    """Word n-grams (1..max_words) over edge-stripped whitespace tokens, plus Han character n-grams (2..han_max).

    Non-Han n-grams of <= 2 characters are dropped (stated loss: 2-letter Latin names). Order-preserving, deduplicated
    case-insensitively (the lookup is case-insensitive).
    """
    q = " ".join(unicodedata.normalize("NFC", q).split())
    toks = [t for t in (_EDGE.sub("", t) for t in q.split(" ")) if t]
    out: list[str] = []
    for n in range(1, max_words + 1):
        for i in range(len(toks) - n + 1):
            g = " ".join(toks[i : i + n])
            if len(g) > 2:
                out.append(g)
    for run in _HAN.findall(q):
        for n in range(2, han_max + 1):
            for i in range(len(run) - n + 1):
                out.append(run[i : i + n])
    seen: set[str] = set()
    res: list[str] = []
    for g in out:
        k = g.casefold()
        if k not in seen:
            seen.add(k)
            res.append(g)
    return res


def escape_like(s: str) -> str:
    """Escape LIKE metacharacters so ``col ILIKE s`` is a case-insensitive EQUALITY (default escape char ``\\``)."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _standing(link: bool) -> str:
    """THE LINK's admission by standing (1.10.1 F-1 (i)): the standing predicate on the subject row; '' off."""
    return f" AND {standing_predicate('e')}" if link else ""


def _exact_sql(link: bool = False) -> str:
    legs = [
        (
            f"SELECT n.g AS ngram, '{col}' AS col, ea.alias, e.entity_id, e.status, e.entity_type"
            f"  FROM unnest(CAST(:ng AS text[])) n(g),"
            f"       LATERAL (SELECT entity_id, alias FROM km.entity_aliases WHERE {col} ILIKE n.g) ea"
            f"  JOIN km.entities e ON e.entity_id = ea.entity_id"
            f" WHERE e.status = ANY(CAST(:st AS text[])) AND e.merged_into IS NULL{_standing(link)}"
        )
        for col in (LINK_ALIAS_COLUMNS if link else ALIAS_COLUMNS)
    ]
    return " UNION ALL ".join(legs)


def _fa_key_sql() -> str:
    """THE LINK's Farsi-key leg (1.10.1 F-1 (ii)): each n-gram that carries an Arabic letter, by its Farsi key, against
    ``alias_key_fa`` (an equality, served by entity_aliases_key_fa). Binds ``:ng`` and ``:fk`` (aligned)."""
    return (
        f"SELECT n.g AS ngram, '{FA_KEY_COLUMN}' AS col, ea.alias, e.entity_id, e.status, e.entity_type"
        "  FROM unnest(CAST(:ng AS text[]), CAST(:fk AS text[])) n(g, k),"
        f"       LATERAL (SELECT entity_id, alias FROM km.entity_aliases WHERE {FA_KEY_COLUMN} = n.k) ea"
        "  JOIN km.entities e ON e.entity_id = ea.entity_id"
        f" WHERE e.status = ANY(CAST(:st AS text[])) AND e.merged_into IS NULL{_standing(True)}"
    )


def _fuzzy_sql(link: bool = False) -> str:
    legs = [
        (
            f"SELECT n.g AS ngram, '{col}' AS col, ea.alias, e.entity_id, e.status, e.entity_type,"
            f"       ea.sim"
            f"  FROM unnest(CAST(:ng AS text[])) n(g),"
            f"       LATERAL (SELECT entity_id, alias, similarity({col}, n.g) AS sim"
            f"                  FROM km.entity_aliases WHERE {col} % n.g) ea"
            f"  JOIN km.entities e ON e.entity_id = ea.entity_id"
            f" WHERE e.status = ANY(CAST(:st AS text[])) AND e.merged_into IS NULL{_standing(link)}"
        )
        for col in (LINK_ALIAS_COLUMNS if link else ALIAS_COLUMNS)
    ]
    return " UNION ALL ".join(legs)


def fa_key_grams(grams: Sequence[str]) -> tuple[list[str], list[str]]:
    """The n-grams that carry an Arabic letter and their Farsi keys (whitespace collapsed, as the column's writer
    stores it: km.claims.fa_key.alias_key_fa), aligned; an n-gram whose key is empty is dropped."""
    ng: list[str] = []
    fk: list[str] = []
    for g in grams:
        if has_arabic_letter(g):
            k = " ".join(fa_key(g).split())
            if k:
                ng.append(g)
                fk.append(k)
    return ng, fk


_ALIAS_ENTITIES_SQL = text(
    "SELECT DISTINCT e.entity_id FROM km.entity_aliases ea JOIN km.entities e USING (entity_id)"
    " WHERE ea.alias ILIKE :a AND e.status = ANY(CAST(:st AS text[])) AND e.merged_into IS NULL"
)
_CLAIM_CHUNKS_SQL = text(
    "SELECT count(DISTINCT c.chunk_id) FROM km.claims c"
    f" WHERE c.entity_id = ANY(CAST(:ids AS uuid[])) AND c.superseded_by IS NULL AND {hide_predicate('c')}"
)
_NONEMPTY_SQL = text(
    "SELECT numnode(websearch_to_tsquery('english', :a)) > 0"
    "    OR numnode(websearch_to_tsquery('russian', :a)) > 0"
    "    OR numnode(websearch_to_tsquery('simple', km.han_bigrams(:a))) > 0"
)
#: UNCAPPED mention count (RD rev 3 structural limit 1: a capped count saturates the test). Index-backed on chunks_tsv_idx.
_MENTIONS_SQL = text(
    "SELECT count(*) FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id,"
    " LATERAL (SELECT websearch_to_tsquery('english', :a) AS qe, websearch_to_tsquery('russian', :a) AS qr,"
    "                 websearch_to_tsquery('simple', km.han_bigrams(:a)) AS qz) q"
    " WHERE c.retrievable AND d.status IN ('active', 'degraded') AND NOT c.graphic_dropped"
    "   AND ((numnode(q.qe) > 0 AND c.tsv @@ q.qe) OR (numnode(q.qr) > 0 AND c.tsv @@ q.qr)"
    "        OR (numnode(q.qz) > 0 AND c.tsv @@ q.qz))"
)
_DF_SQL = text(
    "SELECT c.entity_id, count(DISTINCT c.doc_id) AS df FROM km.claims c"
    f" WHERE c.entity_id = ANY(CAST(:ids AS uuid[])) AND c.superseded_by IS NULL AND {hide_predicate('c')}"
    " GROUP BY c.entity_id"
)
_ANN_SQL = text(
    "SELECT entity_id, status, entity_type,"
    "       1 - (description_embedding <=> CAST(:qvec AS vector)) AS cos"
    "  FROM km.entities"
    " WHERE status = ANY(CAST(:st AS text[])) AND merged_into IS NULL AND description_embedding IS NOT NULL"
    " ORDER BY description_embedding <=> CAST(:qvec AS vector), entity_id"
    " LIMIT :k"
)
_ENTITY_SQL = text(
    "SELECT entity_id, status, entity_type FROM km.entities"
    " WHERE entity_id = ANY(CAST(:ids AS uuid[])) AND merged_into IS NULL"
)

# --- THE LINK's admission statements (1.10.1 F-1 (i)); none runs with KgParams.link off ---------------------------------

#: the subject rows that carry a stored alias, as _ALIAS_ENTITIES_SQL, passing the standing predicate
_LINK_ALIAS_ENTITIES_SQL = text(
    "SELECT DISTINCT e.entity_id FROM km.entity_aliases ea JOIN km.entities e USING (entity_id)"
    " WHERE ea.alias ILIKE :a AND e.status = ANY(CAST(:st AS text[])) AND e.merged_into IS NULL"
    f" AND {standing_predicate('e')}"
)
#: the passages of these rows: their live, visible facts' chunks AND the chunks that name them (the mention map)
_LINK_CC_SQL = text(
    "SELECT count(DISTINCT x.chunk_id) FROM ("
    "SELECT c.chunk_id FROM km.claims c WHERE c.entity_id = ANY(CAST(:ids AS uuid[])) AND c.superseded_by IS NULL"
    f" AND {hide_predicate('c')}"
    " UNION SELECT m.chunk_id FROM km.entity_mentions m WHERE m.entity_id = ANY(CAST(:ids AS uuid[]))) x"
)
#: df over the same: the documents of a row's live, visible facts and of its mentions. A row the standing predicate stops
#: (a 'holder', a 'retired' row) or a merged row has NO row here, so it reads df 0 and is never admitted, whatever route
#: (alias, ANN, the bridge) proposed it.
_LINK_DF_SQL = text(
    "SELECT e.entity_id, count(DISTINCT x.doc_id) AS df FROM km.entities e JOIN ("
    "SELECT c.entity_id, c.doc_id FROM km.claims c WHERE c.entity_id = ANY(CAST(:ids AS uuid[]))"
    f" AND c.superseded_by IS NULL AND {hide_predicate('c')}"
    " UNION SELECT m.entity_id, m.doc_id FROM km.entity_mentions m WHERE m.entity_id = ANY(CAST(:ids AS uuid[]))"
    ") x ON x.entity_id = e.entity_id"
    " WHERE e.entity_id = ANY(CAST(:ids AS uuid[])) AND e.merged_into IS NULL"
    f" AND {standing_predicate('e')}"
    " GROUP BY e.entity_id"
)
#: the description probe (F-4 inside the link) over rows with standing
_LINK_ANN_SQL = text(
    "SELECT entity_id, status, entity_type,"
    "       1 - (description_embedding <=> CAST(:qvec AS vector)) AS cos"
    "  FROM km.entities e"
    " WHERE status = ANY(CAST(:st AS text[])) AND merged_into IS NULL AND description_embedding IS NOT NULL"
    f" AND {standing_predicate('e')}"
    " ORDER BY description_embedding <=> CAST(:qvec AS vector), entity_id"
    " LIMIT :k"
)


@dataclass
class _Acc:
    status: str
    entity_type: str
    route_scores: dict[str, float] = field(default_factory=dict)
    aliases: set[str] = field(default_factory=set)


def _add(
    acc: dict[UUID, _Acc], eid: UUID, status: str, etype: str, route: str, score: float
) -> _Acc:
    a = acc.get(eid)
    if a is None:
        a = acc[eid] = _Acc(status=status, entity_type=etype)
    if score > a.route_scores.get(route, float("-inf")):
        a.route_scores[route] = score
    return a


class BridgeWriteRefused(RuntimeError):
    """A bridge tried to write, or moved the connection's state (xid / GUC / advisory locks) — a code defect."""


class BridgeScopeError(RuntimeError):
    """The bridge was handed a connection with no open DATABASE transaction (the guard cannot scope it)."""


#: the guard's four prior values, read in ONE round trip before the savepoint and again after it
_SCOPE_STATE_SQL = text(
    "SELECT current_setting('transaction_read_only') AS ro,"
    "       pg_current_xact_id_if_assigned()::text AS xid,"
    "       current_setting('pg_trgm.similarity_threshold', true) AS trgm,"
    "       (SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()) AS adv"
)
_PSYCOPG_INTRANS = 2  # psycopg.pq.TransactionStatus.INTRANS


def _driver_in_transaction(conn) -> bool:
    """The DRIVER's view (p07 G3b: SQLAlchemy's autobegin flag is True on an AUTOCOMMIT conn with no DB transaction)."""
    try:
        status = conn.connection.driver_connection.info.transaction_status
    except Exception:  # noqa: BLE001 — anything unreadable is "not provably inside a transaction"
        return False
    return int(status) == _PSYCOPG_INTRANS


def _scope_state(conn) -> tuple:
    r = conn.execute(_SCOPE_STATE_SQL).one()
    return (r.ro, r.xid, r.trgm, int(r.adv))


def _run_bridge_scoped(
    conn, bridge: Callable[[object, list[EntityMatch]], list[EntityMatch]], found: list[EntityMatch]
) -> list[EntityMatch]:
    """THE SEAM GUARD (lane r3b PLAN rev 3 row 1b; probes p01/p07). Read-only savepoint, ALWAYS rolled back; the four
    prior values must be unchanged afterwards. A write (SQLSTATE 25006), a moved value, or a savepoint the plug broke
    (a COMMIT / RELEASE inside it) raises BridgeWriteRefused, chained to the plug's own exception when it raised one.
    A caller that has executed nothing yet reads IDLE at the driver and is refused (the /ask path never is: three arms
    ran first). No guard can undo a COMMIT — that is why the AST pin forbids it in the bridge module (p07 G6)."""
    if not conn.in_transaction() or not _driver_in_transaction(conn):
        raise BridgeScopeError("the bridge must run inside the caller's open database transaction")
    before = _scope_state(conn)
    conn.exec_driver_sql("SAVEPOINT kg_bridge")
    conn.exec_driver_sql("SET LOCAL transaction_read_only = on")
    plug_error: BaseException | None = None
    result: list[EntityMatch] = []
    try:
        result = list(bridge(conn, found))
    except BaseException as e:  # noqa: BLE001 — re-raised below, after the savepoint is undone
        plug_error = e
    try:
        conn.exec_driver_sql("ROLLBACK TO SAVEPOINT kg_bridge")
        conn.exec_driver_sql("RELEASE SAVEPOINT kg_bridge")
    except Exception as undo:
        msg = f"the bridge broke the guard's savepoint (a COMMIT / RELEASE inside it?): {undo}"
        raise BridgeWriteRefused(msg) from (plug_error or undo)
    if plug_error is not None:
        orig = getattr(plug_error, "orig", None)
        if getattr(orig, "sqlstate", None) == "25006":  # read_only_sql_transaction
            raise BridgeWriteRefused(str(orig).splitlines()[0]) from plug_error
        raise plug_error
    after = _scope_state(conn)
    if after != before:
        raise BridgeWriteRefused(
            f"the bridge moved the connection state: before {before} after {after}"
        )
    return result


def alias_rarity(conn, alias: str, params: KgParams) -> tuple[bool, str]:
    """PUBLIC name of the pinned specificity rule (lane r3) for the bridge (lane r3b); no logic of its own."""
    return _alias_rarity(conn, alias, params)


def _alias_rarity(conn, alias: str, params: KgParams) -> tuple[bool, str]:
    """(rare, reason) for one stored alias string — the PREREG's specificity rule, per MATCHED ALIAS."""
    if not conn.execute(_NONEMPTY_SQL, {"a": alias}).scalar():
        return False, "empty_query"
    ents_sql, cc_sql = (
        (_LINK_ALIAS_ENTITIES_SQL, _LINK_CC_SQL)
        if params.link
        else (_ALIAS_ENTITIES_SQL, _CLAIM_CHUNKS_SQL)
    )
    ids = [
        str(r[0])
        for r in conn.execute(
            ents_sql, {"a": escape_like(alias), "st": list(params.statuses)}
        ).all()
    ]
    cc = int(conn.execute(cc_sql, {"ids": ids}).scalar() or 0) if ids else 0
    if cc < 1:
        return False, "no_claims"
    mentions = int(conn.execute(_MENTIONS_SQL, {"a": alias}).scalar() or 0)
    if mentions > params.rarity_r * cc:
        return False, "not_rare"
    return True, "admitted"


def match_entities(
    conn,
    queries: Sequence[str],
    qvec: Sequence[float] | None,
    params: KgParams = DEFAULT_PARAMS,
    *,
    bridge: Callable[[object, list[EntityMatch]], list[EntityMatch]] | None = None,
) -> list[EntityMatch]:
    """Every candidate entity with its admission verdict, admitted first, then by match desc, entity_id.

    ``queries[0]`` is the original question; further entries (lane r2's translations) add n-grams only — the original is
    never replaced. ``qvec`` is the ORIGINAL question's text embedding (route (b)); None skips route (b). ``bridge`` is
    lane r3b's seam: it receives this call's matches and returns EXTRA ones (route 'bridge'), which then pass the df bar.
    """
    acc: dict[UUID, _Acc] = {}
    st = list(params.statuses)
    grams: list[str] = []
    seen: set[str] = set()
    for q in queries:
        for g in ngrams(q):
            if g.casefold() not in seen:
                seen.add(g.casefold())
                grams.append(g)
    df_sql = _LINK_DF_SQL if params.link else _DF_SQL
    if params.route_alias and grams:
        hit_grams: set[str] = set()
        rows = list(
            conn.execute(
                text(_exact_sql(params.link)), {"ng": [escape_like(g) for g in grams], "st": st}
            ).all()
        )
        if params.link:
            fa_ng, fa_k = fa_key_grams(grams)
            if fa_ng:
                rows.extend(
                    conn.execute(text(_fa_key_sql()), {"ng": fa_ng, "fk": fa_k, "st": st}).all()
                )
        for r in rows:
            a = _add(acc, r.entity_id, r.status, r.entity_type, ROUTE_ALIAS, 1.0)
            a.aliases.add(r.alias)
            # the fa-key leg reports the n-gram itself; the ILIKE legs its escaped form
            hit_grams.add(r.ngram if r.col != FA_KEY_COLUMN else escape_like(r.ngram))
        if params.fuzzy:
            fz = [
                g
                for g in grams
                if escape_like(g) not in hit_grams
                and len(g) >= params.fuzzy_min_chars
                and len(g.split(" ")) <= params.fuzzy_max_words
            ]
            if fz:
                conn.execute(
                    text("SELECT set_config('pg_trgm.similarity_threshold', :t, true)"),
                    {"t": str(params.fuzzy_threshold)},
                )
                for r in conn.execute(text(_fuzzy_sql(params.link)), {"ng": fz, "st": st}).all():
                    a = _add(
                        acc, r.entity_id, r.status, r.entity_type, ROUTE_ALIAS_FUZZY, float(r.sim)
                    )
                    a.aliases.add(r.alias)
    if params.route_ann and qvec is not None:
        for r in conn.execute(
            _LINK_ANN_SQL if params.link else _ANN_SQL,
            {"qvec": vector_literal(list(qvec)), "st": st, "k": params.ann_k},
        ).all():
            cos = float(r.cos)
            if cos == cos and cos >= params.ann_cosine_min:  # NaN-safe (router's rule)
                _add(acc, r.entity_id, r.status, r.entity_type, ROUTE_ANN, cos)

    ids = [str(e) for e in acc]
    df = {r.entity_id: int(r.df) for r in conn.execute(df_sql, {"ids": ids}).all()} if ids else {}
    rarity: dict[str, tuple[bool, str]] = {}
    out: list[EntityMatch] = []
    for eid, a in acc.items():
        out.append(_verdict(conn, eid, a, df.get(eid, 0), params, rarity))

    if bridge is not None:
        t0 = time.perf_counter()
        bridged = _run_bridge_scoped(conn, bridge, list(out))
        # the ONE bridge timing (branch r1 NIT 5): GUARD-INCLUSIVE — probe planning, the bridge's SQL, and the guard's
        # state reads / savepoint round trips; written into the bridge's own stats dict (the only object it mutates)
        stats = getattr(bridge, "stats", None)
        if isinstance(stats, dict):
            stats["ms"] = (time.perf_counter() - t0) * 1000.0
        extra = [m for m in bridged if m.entity_id not in acc]
        if extra:
            bids = [str(m.entity_id) for m in extra]
            bdf = {r.entity_id: int(r.df) for r in conn.execute(df_sql, {"ids": bids}).all()}
            for m in extra:
                d = bdf.get(m.entity_id, 0)
                ok, why = _df_ok(d, params)
                out.append(replace(m, routes=(ROUTE_BRIDGE,), df=d, admitted=ok, reason=why))

    out.sort(key=lambda m: (not m.admitted, -m.match, str(m.entity_id)))
    return out


def _df_ok(d: int, params: KgParams) -> tuple[bool, str]:
    if d < 1:
        return False, "df_zero"
    if d >= params.hub_df:
        return False, "df_hub"
    return True, "admitted"


def _verdict(
    conn, eid: UUID, a: _Acc, d: int, params: KgParams, cache: dict[str, tuple[bool, str]]
) -> EntityMatch:
    """Admission per route: the df bar for every route; the rarity rule (any matched alias rare) for the alias routes."""
    ok_df, why = _df_ok(d, params)
    admitting: dict[str, float] = {}
    if ok_df:
        alias_verdicts: list[tuple[bool, str]] = []
        if params.specificity and (a.route_scores.keys() & {ROUTE_ALIAS, ROUTE_ALIAS_FUZZY}):
            for al in sorted(a.aliases):
                if al not in cache:
                    cache[al] = _alias_rarity(conn, al, params)
                alias_verdicts.append(cache[al])
        alias_ok = (not params.specificity) or any(v for v, _ in alias_verdicts)
        for route, score in a.route_scores.items():
            if route in (ROUTE_ALIAS, ROUTE_ALIAS_FUZZY) and not alias_ok:
                continue
            admitting[route] = score
        if not admitting:
            why = next((w for _v, w in alias_verdicts), "not_rare")
    admitted = bool(admitting)
    scores = admitting if admitted else a.route_scores
    return EntityMatch(
        entity_id=eid,
        status=a.status,
        entity_type=a.entity_type,
        routes=tuple(sorted(a.route_scores)),
        match=max(scores.values()),
        df=d,
        admitted=admitted,
        reason="admitted" if admitted else why,
        aliases=tuple(sorted(a.aliases)),
    )


def entity_rows(conn, ids: Sequence[UUID]) -> dict[UUID, tuple[str, str]]:
    """{entity_id: (status, entity_type)} for live (unmerged) entities — used by the gate's replacement arms."""
    if not ids:
        return {}
    return {
        r.entity_id: (r.status, r.entity_type)
        for r in conn.execute(_ENTITY_SQL, {"ids": [str(i) for i in ids]}).all()
    }
