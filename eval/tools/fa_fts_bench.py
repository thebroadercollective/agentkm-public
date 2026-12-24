#!/usr/bin/env python3
"""TC-FA-3 — the Farsi FTS bench harness (session 142, lane fa-search; Farsi inventory FA-07; card
docs/plans/session-142/farsi/TEST-CARD-TC-FA-3.md; the query pack of scripts/fa/gold/build_retrieval.py).

WHAT IT READS. The finalized query pack (``retrieval/queries-fa.jsonl`` of the fa-gold kit, a LOCAL-ONLY file: queries,
answers and anchors are corpus-derived text) and a STORE that holds the Farsi documents (a lane clone, or the working
database when the controller grants that read). Per query it RE-LOCATES the evidence anchor in the store: the document
by its raw sha256, then every eligible chunk whose text holds the anchor, exactly or after the locate fold
(``km.common.fa_fold.DELTA_LOCATE``: F0, the half-space deleted, whitespace dropped, digits folded). A query whose anchor
cannot be re-located is a DROP with its reason, never a miss.

THE ARMS (no model call, one READ ONLY transaction, a statement timeout):
  * ``fa_leg`` — the live FTS arm: ``km.retrieval.hybrid.build_fts_sql`` IMPORTED (with lane fa-search's Farsi leg);
  * ``fork``  — the KNOWN-BAD: the same imported statement with ``hybrid.FA_LEG_SQL`` removed (the english / russian /
    Han legs over the raw query: the query side before FA-06). Shape-checked: an Arabic-bearing statement must carry
    the leg exactly once, or the tool refuses.
  Both at ``TOP_K`` = 20 over ``hybrid.fts_arm``'s parameters; the query is normalised as the point path does
  (``qlang.normalize_query``).

THE BARS (the card's; constants here, never flags):
  (i)   bar: fa->fa recall@20 of ``fa_leg`` >= ``TARGET_FA_FA_RECALL`` (0.60) over the RE-LOCATED fa->fa queries; fewer
        than ``PAIR_FLOOR`` (20) re-located is NO READING (the stop rule);
  (ii)  report-only: the fa->fa queries re-issued with Arabic yeh / kaf and with the half-space as a space;
  (iii) report-only: per-pair hybrid recall@20 through the REAL point path (``--hybrid``; a MODEL-PLANE leg, run only
        under its own GO packet on the retrieval set) — fanned out to the dispatcher's own cap for the path
        (``km.evalx.adapters_live_retrieval.LiveRetrievalAdapter.fanout_width``) through ``km.common.bounded_run``.
  C1 irrelevance pair (report): Persian / Arabic-Indic digits written as ASCII must return the same top-20 set.

OUTPUTS. ``<out>/summary.json`` — counts, ids-free (tracked-safe); ``<out>/local-only/per-query.jsonl`` — one row per
query with its qid, pair, re-location outcome and the rank of the first relevant chunk per arm (no text; qids are kit
ids, so the file stays local-only).

``--self-test`` seeds a SYNTHETIC store and pack inside a rolled-back transaction on a ``km_test*`` database and runs
the whole bench on it: the known-good arm must read PASS and the known-bad arm FAIL, a planted drop must be counted
as a drop, and the C1 pair must hold. Its output is the instrument's own passability evidence; it is not a reading.

Runlines: eval/reports/session-142/lanes/fa-search/runlines/tc-fa-3-*.sh (NOT REHEARSED LIVE).
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text

from km.common import fa_fold as ff
from km.common.jsonl import read_jsonl
from km.retrieval import hybrid
from km.retrieval.qlang import normalize_query

#: Bar (i) (card TC-FA-3, the zh bar): fa->fa recall@20 of the live FTS arm. A module constant, never a flag.
TARGET_FA_FA_RECALL = 0.60
TOP_K = 20
#: The pack's per-pair floor (build_retrieval.py): fewer re-located fa->fa queries is NO READING.
PAIR_FLOOR = 20
PAIRS = ("fa->fa", "en->fa", "fa->en", "fa->ru")
BAR_PAIR = "fa->fa"
ARMS = ("fa_leg", "fork")
STATEMENT_TIMEOUT_MS = 30000
WORKING_DB = "km"

VERDICT_PASS, VERDICT_FAIL, VERDICT_NO_READING = "PASS", "FAIL", "NO READING"

DROP_DOCUMENT_ABSENT = "document_absent"
DROP_ANCHOR_NOT_RELOCATED = "anchor_not_relocated"
DROP_ANCHOR_CHUNK_INELIGIBLE = "anchor_chunk_ineligible"

PERSIAN_YEH, PERSIAN_KAF = "ی", "ک"
ARABIC_YEH, ARABIC_KAF = "ي", "ك"


class BenchError(ValueError):
    """The pack, the store or the statement is not what the bench measures; it refuses."""


# ------------------------------------------------------------------------------------------------------------- pack


@dataclass(frozen=True)
class BenchQuery:
    qid: str
    pair: str
    query: str
    doc_sha256: str
    anchor: str


def parse_pack(rows: Iterable[dict[str, Any]]) -> list[BenchQuery]:
    """The finalize schema of scripts/fa/gold/build_retrieval.py; refuses an unknown pair, a duplicate qid or a row
    without its evidence fields."""
    out: list[BenchQuery] = []
    for n, r in enumerate(rows, start=1):
        try:
            ev = r["evidence"]
            q = BenchQuery(
                str(r["qid"]),
                str(r["pair"]),
                str(r["query"]),
                str(ev["doc_sha256"]),
                str(ev["anchor"]),
            )
        except (KeyError, TypeError) as exc:
            raise BenchError(f"pack row {n}: missing field {exc}") from exc
        if q.pair not in PAIRS:
            raise BenchError(f"pack row {n}: unknown pair {q.pair!r} (one of {PAIRS})")
        if not q.query.strip() or not q.anchor:
            raise BenchError(f"pack row {n}: empty query or anchor")
        out.append(q)
    dupes = sorted(k for k, c in Counter(q.qid for q in out).items() if c > 1)
    if dupes:
        raise BenchError(f"duplicate qid(s): {dupes[:5]}")
    return out


def load_pack(path: Path) -> list[BenchQuery]:
    if not path.is_file():
        raise BenchError(f"pack not found: {path}")
    return parse_pack(read_jsonl(path))


# ------------------------------------------------------------------------------------------------------- variants


def arabic_letters(q: str) -> str:
    """Bar (ii): the Persian yeh / kaf written as the Arabic letters."""
    return q.replace(PERSIAN_YEH, ARABIC_YEH).replace(PERSIAN_KAF, ARABIC_KAF)


def half_space_as_space(q: str) -> str:
    """Bar (ii): the half-space (ZWNJ) written as a space."""
    return q.replace(ff.ZWNJ, " ")


def ascii_digits(q: str) -> str:
    """C1 irrelevance pair: Persian and Arabic-Indic digits written as ASCII."""
    return "".join(ff.DIGIT_TO_ASCII.get(ch, ch) for ch in q)


# --------------------------------------------------------------------------------------------------- re-location


@dataclass(frozen=True)
class Located:
    relevant: frozenset[uuid.UUID]
    how: str | None  # "exact" | "folded" | None (a drop)
    drop: str | None


def _locate_view(s: str) -> str:
    return ff.fold_view(s, ff.DELTA_LOCATE)[0]


def relocate(conn: Any, q: BenchQuery) -> Located:
    """The anchor's chunks in the store: eligible chunks of the document (raw sha256) that hold the anchor."""
    rows = conn.execute(
        text(
            "SELECT c.chunk_id, c.text, (c.retrievable AND d.status IN ('active', 'degraded')) AS eligible"
            "  FROM km.documents d JOIN km.chunks c USING (doc_id)"
            " WHERE d.sha256 = :s ORDER BY c.seq"
        ),
        {"s": q.doc_sha256},
    ).all()
    if not rows:
        return Located(frozenset(), None, DROP_DOCUMENT_ABSENT)
    for how, view in (("exact", lambda s: s), ("folded", _locate_view)):
        needle = view(q.anchor)
        if not needle:
            continue
        holding = [r for r in rows if needle in view(r.text)]
        eligible = frozenset(r.chunk_id for r in holding if r.eligible)
        if eligible:
            return Located(eligible, how, None)
        if holding:
            return Located(frozenset(), None, DROP_ANCHOR_CHUNK_INELIGIBLE)
    return Located(frozenset(), None, DROP_ANCHOR_NOT_RELOCATED)


# ---------------------------------------------------------------------------------------------------------- arms


def arm_sql(nq: str, arm: str) -> str:
    """The statement of ``arm`` for the normalised query: the imported live statement, or it minus the fa leg."""
    sql = hybrid.build_fts_sql(nq)
    if arm == "fa_leg":
        return sql
    if arm != "fork":
        raise BenchError(f"unknown arm {arm!r}")
    if hybrid.query_carries_arabic(nq):
        if sql.count(hybrid.FA_LEG_SQL) != 1:
            raise BenchError(
                "km.retrieval.hybrid.build_fts_sql has changed shape: the fa leg is not there exactly once"
            )
        return sql.replace(hybrid.FA_LEG_SQL, "")
    return sql


def fts_ranking(conn: Any, query: str, arm: str, k: int = TOP_K) -> list[uuid.UUID]:
    nq = normalize_query(query)
    return [r.chunk_id for r in conn.execute(text(arm_sql(nq, arm)), {"q": nq, "k": k}).all()]


def first_rank(ranking: Sequence[uuid.UUID], relevant: frozenset[uuid.UUID]) -> int | None:
    return next((i + 1 for i, c in enumerate(ranking) if c in relevant), None)


# ------------------------------------------------------------------------------------------------------- scoring


def verdict(
    hits: int, n: int, *, target: float = TARGET_FA_FA_RECALL, floor: int = PAIR_FLOOR
) -> str:
    """Bar (i) on integers: NO READING under the floor; PASS iff hits / n >= target (100 * hits >= 100 * target * n)."""
    if n < floor:
        return VERDICT_NO_READING
    return VERDICT_PASS if 100 * hits >= round(100 * target) * n else VERDICT_FAIL


@dataclass
class QueryRow:
    qid: str
    pair: str
    located: str | None
    drop: str | None
    n_relevant: int
    rank: dict[str, int | None] = field(default_factory=dict)
    variants: dict[str, int | None] = field(default_factory=dict)
    c1_digits_same_set: bool | None = None
    #: C1 ATTRIBUTION (lane s142-c-ret): why a fa->fa query missed on the bar arm (``attribute_miss``); None on a hit.
    miss_cause: str | None = None


#: C1 ATTRIBUTION classes of a fa->fa miss on the bar arm (lane s142-c-ret; card TC-FA-3 section 3, point 3).
MISS_RANKING = (
    "ranking_beyond_20"  # some leg's tsquery MATCHES a relevant chunk: it ranked below the top 20
)
MISS_AND = "and_of_unquoted_question"  # no leg matches, but a relevant chunk holds SOME folded query lexemes
MISS_LEXICAL_GAP = (
    "no_shared_folded_word"  # a relevant chunk holds NONE of them (paraphrase, or a fold miss)
)
MISS_CLASSES = (MISS_RANKING, MISS_AND, MISS_LEXICAL_GAP)

#: The bar arm's four legs, as (regconfig, the SQL expression the leg feeds websearch_to_tsquery). Read from the live
#: statement's own text so a leg added there without one here refuses (``_check_attribution_legs``).
_ATTRIBUTION_LEGS: tuple[tuple[str, str], ...] = (
    ("english", ":q"),
    ("russian", ":q"),
    ("simple", "km.fa_fold(km.strip_bidi(:q))"),
    ("simple", "km.fa_fold_solid(km.strip_bidi(:q))"),
)


def _check_attribution_legs(nq: str) -> tuple[tuple[str, str], ...]:
    """The legs of :data:`_ATTRIBUTION_LEGS` the live statement runs for ``nq`` (the fa legs only for an Arabic-block
    query); refuses a statement with a leg the attribution does not know (the statement changed shape)."""
    sql = hybrid.build_fts_sql(nq)
    legs = tuple(
        (cfg, expr)
        for cfg, expr in _ATTRIBUTION_LEGS
        if f"websearch_to_tsquery('{cfg}', {expr})" in sql
    )
    if not legs or sql.count("websearch_to_tsquery(") != len(legs):
        raise BenchError("the live statement has a leg the attribution does not know")
    return legs


def attribute_miss(conn: Any, query: str, relevant: frozenset[uuid.UUID]) -> str:
    """One class of :data:`MISS_CLASSES` for a query whose relevant chunks are NOT in the bar arm's top 20.

    Matching is read off the real operator (``tsv @@ websearch_to_tsquery(...)``, the leg's own expression); the
    some-versus-none split is read off lexeme overlap: the lexemes of ``to_tsvector(<cfg>, <leg expression>)`` against
    the relevant chunk's stored ``tsv``. Deterministic, read-only, bounded to the relevant chunk ids."""
    nq = normalize_query(query)
    legs = _check_attribution_legs(nq)
    ids = [str(c) for c in sorted(relevant)]
    matched = False
    shared = 0
    for cfg, expr in legs:
        row = conn.execute(
            text(
                f"SELECT bool_or(numnode(q) > 0 AND c.tsv @@ q) AS m,"
                f"       max((SELECT count(*) FROM unnest(tsvector_to_array(to_tsvector('{cfg}', {expr}))) l"
                f"            WHERE l = ANY (tsvector_to_array(c.tsv)))) AS shared"
                f"  FROM km.chunks c, websearch_to_tsquery('{cfg}', {expr}) q"
                f" WHERE c.chunk_id = ANY (CAST(:ids AS uuid[]))"
            ),
            {"q": nq, "ids": ids},
        ).one()
        matched = matched or bool(row.m)
        shared = max(shared, int(row.shared or 0))
    if matched:
        return MISS_RANKING
    return MISS_AND if shared > 0 else MISS_LEXICAL_GAP


def score_query(conn: Any, q: BenchQuery) -> tuple[QueryRow, frozenset[uuid.UUID]]:
    loc = relocate(conn, q)
    row = QueryRow(q.qid, q.pair, loc.how, loc.drop, len(loc.relevant))
    if loc.drop is not None:
        return row, loc.relevant
    for arm in ARMS:
        row.rank[arm] = first_rank(fts_ranking(conn, q.query, arm), loc.relevant)
    if q.pair == BAR_PAIR:
        for name, fn in (
            ("arabic_letters", arabic_letters),
            ("half_space_as_space", half_space_as_space),
        ):
            v = fn(q.query)
            row.variants[name] = (
                first_rank(fts_ranking(conn, v, "fa_leg"), loc.relevant)
                if v != q.query
                else row.rank["fa_leg"]
            )
        d = ascii_digits(q.query)
        if d != q.query:
            row.c1_digits_same_set = set(fts_ranking(conn, d, "fa_leg")) == set(
                fts_ranking(conn, q.query, "fa_leg")
            )
        if row.rank["fa_leg"] is None:
            row.miss_cause = attribute_miss(conn, q.query, loc.relevant)
    return row, loc.relevant


def summarise(
    rows: Sequence[QueryRow], hybrid_ranks: dict[str, int | None] | None = None
) -> dict[str, Any]:
    """Counts only: per pair, re-located / dropped by reason / hits per arm; bar (i) per arm; (ii) and C1 counts."""
    out: dict[str, Any] = {
        "top_k": TOP_K,
        "target_fa_fa_recall": TARGET_FA_FA_RECALL,
        "pair_floor": PAIR_FLOOR,
    }
    pairs: dict[str, Any] = {}
    for p in PAIRS:
        pr = [r for r in rows if r.pair == p]
        kept = [r for r in pr if r.drop is None]
        entry: dict[str, Any] = {
            "queries": len(pr),
            "relocated": len(kept),
            "relocated_exact": sum(1 for r in kept if r.located == "exact"),
            "relocated_folded": sum(1 for r in kept if r.located == "folded"),
            "dropped": dict(sorted(Counter(r.drop for r in pr if r.drop is not None).items())),
            "hits": {a: sum(1 for r in kept if r.rank.get(a) is not None) for a in ARMS},
        }
        if hybrid_ranks is not None:
            entry["hits"]["hybrid"] = sum(1 for r in kept if hybrid_ranks.get(r.qid) is not None)
        if p == BAR_PAIR:
            entry["bar_i"] = {a: verdict(entry["hits"][a], len(kept)) for a in ARMS}
            entry["bar_ii_hits"] = {
                v: sum(1 for r in kept if r.variants.get(v) is not None)
                for v in ("arabic_letters", "half_space_as_space")
            }
            entry["bar_ii_lost_vs_original"] = {
                v: sum(
                    1
                    for r in kept
                    if r.rank.get("fa_leg") is not None and r.variants.get(v) is None
                )
                for v in ("arabic_letters", "half_space_as_space")
            }
            c1 = [r.c1_digits_same_set for r in kept if r.c1_digits_same_set is not None]
            entry["c1_digit_pairs"] = {"pairs": len(c1), "same_top20_set": sum(1 for x in c1 if x)}
            entry["miss_attribution"] = {
                c: sum(1 for r in kept if r.miss_cause == c) for c in MISS_CLASSES
            }
        pairs[p] = entry
    out["pairs"] = pairs
    return out


# ------------------------------------------------------------------------------------------------- the database


def database_name(dsn: str) -> str:
    """The database a postgresql:// URL names; "" for anything else (a key=value DSN is not parsed, so it refuses)."""
    u = urlsplit(dsn)
    return u.path.lstrip("/") if u.scheme.startswith("postgres") else ""


def refuse_database(dsn: str, *, allow_working_db: bool, self_test: bool) -> None:
    """Refuse by the NAME --dsn gives (a first gate; :func:`assert_reached` asserts the database actually reached)."""
    name = database_name(dsn)
    if not name:
        raise BenchError(
            "--dsn must be a postgresql:// URL naming its database (review r1 m6: a key=value DSN is not read)"
        )
    refuse_name(name, allow_working_db=allow_working_db)
    if self_test and not name.startswith("km_test"):
        raise BenchError(
            f"--self-test writes (and rolls back) synthetic rows: a km_test* database only, not {name!r}"
        )


def refuse_name(name: str, *, allow_working_db: bool) -> None:
    if name == WORKING_DB and not allow_working_db:
        raise BenchError(
            "the working database needs --allow-working-db (a production read: the controller's grant)"
        )
    if name == "km_e2e":
        raise BenchError("km_e2e is never a bench store")


def assert_reached(conn: Any, dsn: str, *, allow_working_db: bool) -> str:
    """``current_database()`` on the connection the reading goes through must be the database --dsn names, and passes
    the same refusals (review r1 M2 / m6: assert the database REACHED, never the variable set). Returns its name."""
    got = str(conn.execute(text("SELECT current_database()")).scalar())
    want = database_name(dsn)
    if got != want:
        raise BenchError(f"reached database {got!r}, but --dsn names {want!r}: refused")
    refuse_name(got, allow_working_db=allow_working_db)
    return got


def open_read_only(conn: Any) -> None:
    """First statements of the bench's ONE transaction: READ ONLY, a statement timeout; asserted, not assumed."""
    conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(
        text("SELECT set_config('statement_timeout', :v, true)"), {"v": f"{STATEMENT_TIMEOUT_MS}ms"}
    )
    if conn.execute(text("SELECT current_setting('transaction_read_only')")).scalar() != "on":
        raise BenchError("the bench transaction is not READ ONLY")


def run_bench(
    conn: Any, pack: Sequence[BenchQuery]
) -> tuple[list[QueryRow], dict[str, frozenset[uuid.UUID]]]:
    """Every query scored inside the caller's transaction; also returns the re-located chunk ids per kept qid."""
    rows: list[QueryRow] = []
    relevant: dict[str, frozenset[uuid.UUID]] = {}
    for q in pack:
        row, rel = score_query(conn, q)
        rows.append(row)
        if row.drop is None:
            relevant[q.qid] = rel
    return rows, relevant


# -------------------------------------------------------------------------------- (iii) the hybrid leg (model plane)


def hybrid_leg(
    pack: Sequence[BenchQuery],
    relevant: dict[str, frozenset[uuid.UUID]],
    *,
    ranking_of: Callable[[str], list[uuid.UUID]],
    k: int,
    pairs: Sequence[str] = PAIRS,
) -> tuple[dict[str, int | None], dict[str, Any]]:
    """Bar (iii): the first relevant rank in the point path's final ranking per re-located query, at width ``k``
    (the dispatcher's cap for the path, resolved by the caller). ``ranking_of(query)`` runs on WORKER threads and
    opens its own connections (the live adapter's ``retrieve`` shape, ``db_on_workers=True``)."""
    from km.common.bounded_run import bounded_run

    units = [q for q in pack if q.qid in relevant and q.pair in pairs]
    got: dict[str, int | None] = {}
    errors: list[str] = []

    def one(q: BenchQuery) -> dict[str, Any]:
        return {"rank": first_rank(ranking_of(q.query)[:TOP_K], relevant[q.qid])}

    def append(row: dict[str, Any]) -> None:
        if row.get("error"):
            errors.append(str(row["error"].get("class")))
        else:
            got[row["unit_id"]] = row["rank"]

    stats = bounded_run(
        units,
        one,
        k=k,
        log_append=append,
        decided_ids=set,
        db_on_workers=True,
        unit_id=lambda q: q.qid,
    )
    if errors:
        # a failed unit is never read as a miss (the timeout principle): the leg refuses with the error classes
        raise BenchError(f"hybrid leg: {len(errors)} unit(s) failed: {dict(Counter(errors))}")
    return got, stats.as_dict()


def fanout_store_engine(dsn: str, k: int) -> Any:
    """An engine on the --dsn store whose pool carries ``k`` worker threads + 2 (``fanout_engine``'s own check)."""
    from sqlalchemy import create_engine

    # TC-FA-3 r2 (review r1, "check the hybrid leg's read-only path by execution"): every session of the hybrid leg is
    # opened READ ONLY by the server; a write anywhere on the point path raises instead of landing.
    return create_engine(
        _sqlalchemy_url(dsn),
        pool_size=k + 2,
        max_overflow=0,
        connect_args={"options": "-c default_transaction_read_only=on"},
    )


def live_ranking_and_width(
    requested: int | None, *, dsn: str, allow_working_db: bool
) -> tuple[Callable[[str], list[uuid.UUID]], int, dict[str, Any]]:
    """The live point path ON THE --dsn STORE and the width it may run at: ``LiveRetrievalAdapter.fanout_width`` = the
    min dispatcher cap over the engines the path touches (km-rerank at its query mode's slots per unit), never above it.
    Review r1 M2: the adapter is HANDED an engine built from --dsn (its lazy default reads KM_DATABASE_URL of the
    process, which the later-leg runlines set to production), and the database it reaches is asserted before the
    first unit."""
    from km.evalx.adapters_live_retrieval import LiveRetrievalAdapter
    from km.retrieval.hybrid import run_point_path

    sizing = LiveRetrievalAdapter(corpus_root=Path("eval/real/corpus"))
    k, caps, mode = sizing.fanout_width(requested)
    adapter = LiveRetrievalAdapter(
        corpus_root=Path("eval/real/corpus"),
        engine=fanout_store_engine(dsn, k),
        cfg=sizing.cfg,
    )
    adapter.prepare_fanout(k)
    with adapter.engine.connect() as conn:
        db = assert_reached(conn, dsn, allow_working_db=allow_working_db)
        if (
            conn.execute(text("SELECT current_setting('default_transaction_read_only')")).scalar()
            != "on"
        ):
            raise BenchError("the hybrid leg's sessions are not read-only")

    def ranking_of(query: str) -> list[uuid.UUID]:
        return adapter.final_ranking(
            run_point_path(adapter.engine, adapter.cfg, adapter.llm, query)
        )

    return ranking_of, k, {"k": k, "caps": caps, "dispatcher_mode": mode, "database": db}


# --------------------------------------------------------------------------------------------------- self-test


#: The self-test's SYNTHETIC store: Persian text in the standard spelling (no corpus text).
_SELF_DOCS = {
    "st-doc-1": "در این کتاب تاریخی، شیر فشار باید هر سال بررسی شود. قیمت ۱۲۵ دلار است.",
    "st-doc-2": "مهندسان می" + ff.ZWNJ + "خواهند کیفیت آب را بهتر کنند.",
    "st-doc-3": "کارکنان یک گزارش کوتاه درباره ایمنی کار نوشتند.",
}


def self_test_pack(n_copies: int = 8) -> tuple[list[BenchQuery], dict[str, str]]:
    """``n_copies`` fa->fa queries per document, written with Arabic yeh / kaf (the fork misses them), plus one
    planted DROP (an anchor that is in no chunk) and one en->fa query; returns the pack and {sha: text}."""
    shas = {f"selftest-{k}": v for k, v in _SELF_DOCS.items()}
    ask = {
        "selftest-st-doc-1": ("شیر فشار بررسی", "شیر فشار باید"),
        "selftest-st-doc-2": ("کیفیت آب", "کیفیت آب"),
        "selftest-st-doc-3": ("گزارش ایمنی", "گزارش کوتاه"),
    }
    pack: list[BenchQuery] = []
    for i in range(n_copies):
        for sha, (q, anchor) in ask.items():
            pack.append(BenchQuery(f"st-{sha[-1]}-{i}", BAR_PAIR, arabic_letters(q), sha, anchor))
    for i in range(
        2
    ):  # the C1 digit pair: Persian digits in the query, the fold meets them as ASCII
        pack.append(
            BenchQuery(
                f"st-digits-{i}",
                BAR_PAIR,
                arabic_letters("قیمت ۱۲۵"),
                "selftest-st-doc-1",
                "قیمت ۱۲۵",
            )
        )
    pack.append(
        BenchQuery("st-drop", BAR_PAIR, "کتاب", "selftest-st-doc-1", "این جمله در هیچ بخشی نیست")
    )
    pack.append(BenchQuery("st-en", "en->fa", "pressure valve", "selftest-st-doc-1", "شیر فشار"))
    return pack, shas


def seed_self_test(conn: Any, shas: dict[str, str]) -> None:
    for sha, body in shas.items():
        doc = conn.execute(
            text(
                "INSERT INTO km.documents (sha256, filename, ext, source_type, authority_tier, language, status)"
                " VALUES (:s, :f, 'txt', 'techdoc', 3, 'fa', CAST('active' AS km.doc_status)) RETURNING doc_id"
            ),
            {"s": sha, "f": f"{sha}.txt"},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO km.chunks (doc_id, seq, char_start, char_end, text, language)"
                " VALUES (:d, 0, 0, :n, :t, 'fa')"
            ),
            {"d": doc, "n": len(body), "t": body},
        )


def self_test(engine: Any) -> dict[str, Any]:
    """The whole bench on the synthetic store, rolled back. Decisive: fa_leg PASS, fork FAIL, one drop, C1 holds."""
    pack, shas = self_test_pack()
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            db = conn.execute(text("SELECT current_database()")).scalar()
            if not str(db).startswith("km_test"):
                raise BenchError(f"self-test on {db!r}")
            seed_self_test(conn, shas)
            rows, _rel = run_bench(conn, pack)
        finally:
            tx.rollback()
    s = summarise(rows)
    bar = s["pairs"][BAR_PAIR]
    s["self_test"] = {
        "database": db,
        "known_good_fa_leg": bar["bar_i"]["fa_leg"],
        "known_bad_fork": bar["bar_i"]["fork"],
        "planted_drop_counted": bar["dropped"].get(DROP_ANCHOR_NOT_RELOCATED, 0) == 1,
        "decisive": bar["bar_i"]["fa_leg"] == VERDICT_PASS and bar["bar_i"]["fork"] == VERDICT_FAIL,
    }
    return s


# ------------------------------------------------------------------- TC-FA-3 r2: the gate (hybrid, product path)

#: Priority class of each pair (EVAL.13; the language-pair rule: P1 en->en/ru/zh/es — en->fa is P1-relevant once fa is
#: first-class; P2 other; P3 non-en->en). Read and reported in this order; a higher-class loss is never offset.
PAIR_CLASS = {"en->fa": "P1-relevant", "fa->fa": "P2", "fa->en": "P3", "fa->ru": "P2"}
#: The GATED pairs of the hybrid leg (r2): the product path a user gets. fa->en is report-only, fa->ru NOT READ.
GATE_PAIRS = ("en->fa", "fa->fa")
REPORT_ONLY_PAIRS = ("fa->en",)
NOT_READ_PAIRS = {
    "fa->ru": "NOT READ in Wave 9: owner ruling R-142-106 (Q41 dropped); its evidence is in no store"
}
#: Graded severities of the synthesized known-bad (R-139-13): the fraction of a pair's real hits turned into misses.
KNOWN_BAD_SEVERITIES = (0.25, 0.5, 1.0)


def _binom_ge(n: int, k: int, p: float) -> float:
    from math import comb

    return sum(comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1))


def decisive_band(n: int, target: float = TARGET_FA_FA_RECALL) -> dict[str, Any]:
    """At ``n`` items: the hits a PASS needs, the smallest true recall at which P(PASS) >= 0.95 and the largest at which
    P(FAIL) >= 0.95 (grid 0.01). A reading is DECISIVE only as a statement about those true-recall regions."""
    need = next(h for h in range(n + 1) if 100 * h >= round(100 * target) * n)
    grid = [i / 100 for i in range(101)]
    good = min(r for r in grid if _binom_ge(n, need, r) >= 0.95)
    bad = max(r for r in grid if 1 - _binom_ge(n, need, r) >= 0.95)
    return {
        "n": n,
        "pass_needs": need,
        "decisive_pass_at_true_recall_ge": good,
        "decisive_fail_at_true_recall_le": bad,
    }


def synthesize_known_bad(ranks: dict[str, int | None], severity: float) -> dict[str, int | None]:
    """R-139-13: a worse OUTPUT synthesized from the real one — the first ceil(severity x hits) hit queries (by sha256 of
    the qid, a fixed order) lose their relevant chunk from the top 20. Scored by the unchanged ``verdict``."""
    import hashlib
    import math

    hits = sorted(
        (q for q, r in ranks.items() if r is not None),
        key=lambda q: hashlib.sha256(q.encode()).hexdigest(),
    )
    drop = set(hits[: math.ceil(severity * len(hits))])
    return {q: (None if q in drop else r) for q, r in ranks.items()}


def gate_decision(rows: Sequence[QueryRow], hybrid_ranks: dict[str, int | None]) -> dict[str, Any]:
    """The verdict of record (r2), computed here, never by hand: per gated pair, hybrid recall@20 against the bar at
    its re-located n, the decisive band at that n, and the synthesized known-bad at each severity; then the whole."""
    out: dict[str, Any] = {"pairs": {}, "not_read": dict(NOT_READ_PAIRS)}
    for p in (*GATE_PAIRS, *REPORT_ONLY_PAIRS):
        kept = [r.qid for r in rows if r.pair == p and r.drop is None]
        ranks = {q: hybrid_ranks.get(q) for q in kept if q in hybrid_ranks}
        hits = sum(1 for v in ranks.values() if v is not None)
        n = len(ranks)
        v = verdict(hits, n)
        kb = {
            str(sev): verdict(
                sum(1 for x in synthesize_known_bad(ranks, sev).values() if x is not None), n
            )
            for sev in KNOWN_BAD_SEVERITIES
        }
        entry: dict[str, Any] = {
            "class": PAIR_CLASS[p],
            "gated": p in GATE_PAIRS,
            "n": n,
            "hits": hits,
            "verdict": v,
            "known_bad": kb,
            "known_bad_trips": kb["1.0"] == VERDICT_FAIL,
        }
        if n:
            band = decisive_band(n)
            entry["band"] = band
            obs = hits / n
            entry["observed_in_not_decisive_band"] = (
                band["decisive_fail_at_true_recall_le"]
                < obs
                < band["decisive_pass_at_true_recall_ge"]
            )
        out["pairs"][p] = entry
    gated = [out["pairs"][p] for p in GATE_PAIRS]
    if any(e["verdict"] == VERDICT_NO_READING for e in gated):
        whole = VERDICT_NO_READING
        why = "a gated pair re-located fewer than the floor"
    elif not all(e["known_bad_trips"] for e in gated):
        whole, why = (
            VERDICT_NO_READING,
            "the synthesized known-bad did not FAIL (instrument suspect)",
        )
    elif all(e["verdict"] == VERDICT_PASS for e in gated):
        whole, why = VERDICT_PASS, "both gated pairs at or above the bar"
    else:
        whole, why = (
            VERDICT_FAIL,
            "a gated pair below the bar (a higher-class loss is never offset)",
        )
    out["verdict_of_record"] = whole
    out["why"] = why
    out["not_decisive_pairs"] = [
        p for p in GATE_PAIRS if out["pairs"][p].get("observed_in_not_decisive_band")
    ]
    return out


def gate_lines(g: dict[str, Any]) -> list[str]:
    lines = []
    for p in (*GATE_PAIRS, *REPORT_ONLY_PAIRS):
        e = g["pairs"][p]
        b = e.get("band", {})
        lines.append(
            f"FA-FTS-BENCH GATE pair={p} class={e['class']} gated={int(e['gated'])} n={e['n']} hits={e['hits']}"
            f" verdict={e['verdict']} pass_needs={b.get('pass_needs')} decisive_pass_ge={b.get('decisive_pass_at_true_recall_ge')}"
            f" decisive_fail_le={b.get('decisive_fail_at_true_recall_le')} not_decisive={int(bool(e.get('observed_in_not_decisive_band')))}"
            f" known_bad={e['known_bad']}"
        )
    for p, why in g["not_read"].items():
        lines.append(f"FA-FTS-BENCH GATE pair={p} NOT READ: {why}")
    lines.append(
        f"FA-FTS-BENCH VERDICT OF RECORD {g['verdict_of_record']}: {g['why']}; not decisive: {g['not_decisive_pairs'] or 'none'}"
    )
    return lines


# --------------------------------------------------------------------- FTS ceiling probe (report-only leg, r2)


def fts_ceiling(conn: Any, pack: Sequence[BenchQuery]) -> dict[str, Any]:
    """Document-level UPPER BOUND of the FTS arm per pair: a re-located query can be an FTS hit only if its document's
    concatenated chunk text matches some leg's tsquery (the chunk index reads chunk text only). Counts only."""
    out: dict[str, Any] = {}
    for p in PAIRS:
        n = can = 0
        for q in (x for x in pack if x.pair == p):
            loc = relocate(conn, q)
            if loc.drop is not None:
                continue
            n += 1
            nq = normalize_query(q.query)
            legs = _check_attribution_legs(nq)
            hit = False
            for cfg, expr in legs:
                dexpr = expr.replace(":q", "t.d")
                m = conn.execute(
                    text(
                        f"SELECT numnode(q) > 0 AND to_tsvector('{cfg}', {dexpr}) @@ q"
                        f"  FROM websearch_to_tsquery('{cfg}', {expr}) q,"
                        "       (SELECT string_agg(c.text, ' ' ORDER BY c.seq) AS d"
                        "          FROM km.documents d JOIN km.chunks c USING (doc_id) WHERE d.sha256 = :s) t"
                    ),
                    {"q": nq, "s": q.doc_sha256},
                ).scalar()
                hit = hit or bool(m)
            can += int(hit)
        out[p] = {"relocated": n, "fts_matchable_at_document_level": can}
    return out


#: The attribution self-test's planted store (synthetic Persian, no corpus text): one target document per class, and
#: 25 decoy chunks that out-rank the ranking target ("گزارش ایمنی" adjacent and repeated).
_ATTR_DOCS = {
    "attr-and": "مهندسان می" + ff.ZWNJ + "خواهند کیفیت آب را بهتر کنند.",
    "attr-gap": "در این کتاب تاریخی، شیر فشار باید هر سال بررسی شود.",
    "attr-rank": "کارکنان یک گزارش کوتاه درباره ایمنی کار نوشتند.",
}
_ATTR_DECOY = "گزارش ایمنی. گزارش ایمنی. گزارش ایمنی. گزارش ایمنی."
_ATTR_CASES = (  # (qid, query, target, expected class)
    ("attr-and-1", "کیفیت آب دریا", "attr-and", MISS_AND),
    ("attr-gap-1", "باران سیل", "attr-gap", MISS_LEXICAL_GAP),
    ("attr-rank-1", "گزارش ایمنی", "attr-rank", MISS_RANKING),
)


def self_test_attribution(engine: Any) -> dict[str, Any]:
    """The C1 ATTRIBUTION classes on a planted synthetic store, rolled back: each planted miss gets its class."""
    shas = {f"selftest-{k}": v for k, v in _ATTR_DOCS.items()}
    shas.update({f"selftest-attr-decoy-{i:02d}": _ATTR_DECOY for i in range(25)})
    out: dict[str, Any] = {"cases": {}}
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            db = conn.execute(text("SELECT current_database()")).scalar()
            if not str(db).startswith("km_test"):
                raise BenchError(f"self-test on {db!r}")
            seed_self_test(conn, shas)
            for qid, query, target, want in _ATTR_CASES:
                anchor = _ATTR_DOCS[target][:12]
                q = BenchQuery(qid, BAR_PAIR, query, f"selftest-{target}", anchor)
                row, _rel = score_query(conn, q)
                out["cases"][qid] = {
                    "expected": want,
                    "got": row.miss_cause,
                    "rank_fa_leg": row.rank.get("fa_leg"),
                }
        finally:
            tx.rollback()
    out["database"] = db
    out["all_as_planted"] = all(c["got"] == c["expected"] for c in out["cases"].values())
    return out


# ---------------------------------------------------------------------------------------------------------- CLI


def _sqlalchemy_url(dsn: str) -> str:
    return (
        dsn.replace("postgresql://", "postgresql+psycopg://", 1)
        if dsn.startswith("postgresql://")
        else dsn
    )


def _engine(dsn: str) -> Any:
    from sqlalchemy import create_engine

    return create_engine(_sqlalchemy_url(dsn))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--dsn", required=True, help="the bench store (never printed)")
    ap.add_argument("--pack", type=Path, help="the finalized queries-fa.jsonl (local-only)")
    ap.add_argument(
        "--out", type=Path, required=True, help="output folder (summary.json + local-only/)"
    )
    ap.add_argument(
        "--self-test",
        action="store_true",
        help="synthetic store + pack, rolled back; km_test* only",
    )
    ap.add_argument(
        "--self-test-attribution",
        action="store_true",
        help="the C1 attribution classes on a planted synthetic store, rolled back; km_test* only",
    )
    ap.add_argument(
        "--allow-working-db", action="store_true", help="the controller granted a read of km"
    )
    ap.add_argument(
        "--hybrid", action="store_true", help="bar (iii): the MODEL-PLANE leg (its own GO packet)"
    )
    ap.add_argument(
        "--fanout-k", type=int, default=None, help="may LOWER the hybrid width, never raise it"
    )
    ap.add_argument(
        "--hybrid-pairs",
        default=",".join((*GATE_PAIRS, *REPORT_ONLY_PAIRS)),
        help="pairs the hybrid leg runs (comma list); the gate is computed only when every gated pair ran",
    )
    ap.add_argument(
        "--fts-ceiling",
        action="store_true",
        help="counts only: the document-level upper bound of the FTS arm per pair, then exit",
    )
    a = ap.parse_args(argv)
    a.hybrid_pairs = tuple(x for x in a.hybrid_pairs.split(",") if x)
    bad = [x for x in a.hybrid_pairs if x not in PAIRS or x in NOT_READ_PAIRS]
    if bad:
        raise BenchError(f"--hybrid-pairs: {bad} not runnable")
    refuse_database(
        a.dsn, allow_working_db=a.allow_working_db, self_test=a.self_test or a.self_test_attribution
    )
    a.out.mkdir(parents=True, exist_ok=True)
    engine = _engine(a.dsn)
    if a.self_test_attribution:
        st = self_test_attribution(engine)
        (a.out / "attribution-self-test.json").write_text(
            json.dumps(st, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        for qid, c in st["cases"].items():
            print(
                f"FA-FTS-BENCH ATTRIBUTION SELF-TEST {qid}: planted={c['expected']} got={c['got']}"
                f" rank_fa_leg={c['rank_fa_leg']}"
            )
        print(
            f"FA-FTS-BENCH ATTRIBUTION SELF-TEST db={st['database']} all_as_planted={int(st['all_as_planted'])}"
        )
        return 0 if st["all_as_planted"] else 1
    if a.self_test:
        s = self_test(engine)
        (a.out / "summary.json").write_text(
            json.dumps(s, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        st = s["self_test"]
        bar = s["pairs"][BAR_PAIR]
        n = bar["relocated"]
        # one verdict per line (the card lint reads one verdict word per evidence key)
        print(
            f"FA-FTS-BENCH SELF-TEST db={st['database']} fa->fa relocated={n} dropped={bar['dropped']}"
        )
        print(
            f"FA-FTS-BENCH SELF-TEST KNOWN-GOOD arm=fa_leg hits={bar['hits']['fa_leg']}/{n} bar_i={st['known_good_fa_leg']}"
        )
        print(
            f"FA-FTS-BENCH SELF-TEST KNOWN-BAD arm=fork hits={bar['hits']['fork']}/{n} bar_i={st['known_bad_fork']}"
        )
        print(
            f"FA-FTS-BENCH SELF-TEST C1 digit pairs={bar['c1_digit_pairs']['pairs']} "
            f"same_top20_set={bar['c1_digit_pairs']['same_top20_set']}"
        )
        print(
            f"FA-FTS-BENCH SELF-TEST CHECKS planted_drop_counted={int(st['planted_drop_counted'])} "
            f"decisive={int(st['decisive'])}"
        )
        return 0 if st["decisive"] and st["planted_drop_counted"] else 1
    if a.pack is None:
        raise BenchError("--pack is required unless --self-test")
    pack = load_pack(a.pack)
    if a.fts_ceiling:
        with engine.connect() as conn, conn.begin():
            open_read_only(conn)
            assert_reached(conn, a.dsn, allow_working_db=a.allow_working_db)
            ceil = fts_ceiling(conn, pack)
        (a.out / "fts-ceiling.json").write_text(
            json.dumps(ceil, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        for p, c in ceil.items():
            print(
                f"FA-FTS-BENCH FTS CEILING pair={p} relocated={c['relocated']}"
                f" fts_matchable_at_document_level={c['fts_matchable_at_document_level']}"
            )
        return 0
    with engine.connect() as conn, conn.begin():
        open_read_only(conn)
        assert_reached(conn, a.dsn, allow_working_db=a.allow_working_db)
        rows, relevant = run_bench(conn, pack)
    hyb: dict[str, int | None] | None = None
    hyb_run: dict[str, Any] | None = None
    if a.hybrid:
        ranking_of, k, width = live_ranking_and_width(
            a.fanout_k, dsn=a.dsn, allow_working_db=a.allow_working_db
        )
        print(
            f"FA-FTS-BENCH hybrid leg width k={width['k']} caps={width['caps']} mode={width['dispatcher_mode']}"
            f" db={width['database']}"
        )
        hyb, hyb_run = hybrid_leg(pack, relevant, ranking_of=ranking_of, k=k, pairs=a.hybrid_pairs)
        hyb_run = {**width, **hyb_run}
    s = summarise(rows, hyb)
    if hyb_run is not None:
        s["hybrid_run"] = hyb_run
    s["pack_queries"] = len(pack)
    (a.out / "summary.json").write_text(
        json.dumps(s, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    lo = a.out / "local-only"
    lo.mkdir(exist_ok=True)
    with (lo / "per-query.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            rec = asdict(r)
            if hyb is not None:
                rec["rank"]["hybrid"] = hyb.get(r.qid)
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    bar = s["pairs"][BAR_PAIR]
    print(f"FA-FTS-BENCH REPORT-ONLY fa->fa miss_attribution={bar['miss_attribution']}")
    print(
        f"FA-FTS-BENCH REPORT-ONLY (FTS leg, r2) bar_i fa_leg={bar['bar_i']['fa_leg']} hits={bar['hits']['fa_leg']}/{bar['relocated']} "
        f"fork={bar['bar_i']['fork']} hits={bar['hits']['fork']}/{bar['relocated']} dropped={bar['dropped']}"
    )
    if hyb is not None and all(p in a.hybrid_pairs for p in GATE_PAIRS):
        g = gate_decision(rows, hyb)
        s["gate"] = g
        (a.out / "summary.json").write_text(
            json.dumps(s, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        print("\n".join(gate_lines(g)))
        return {VERDICT_PASS: 0, VERDICT_FAIL: 1}.get(g["verdict_of_record"], 4)
    for p, why in NOT_READ_PAIRS.items():
        print(f"FA-FTS-BENCH pair={p} NOT READ: {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
