"""TC-PUS-1: the PUS isolation leak harness (DESIGN §9.1; plan T1.0).

Synthetic canaries only: every planted string is a generated ``PUSCANARY-…`` token, never corpus
text, so the harness and its reports carry no document content.

Three legs, each returning a :class:`SweepResult` (findings + the number of probes run, so a pass is
"0 leaks over a counted 100% sweep", never "0 leaks over nothing"):

* :func:`db_sweep` — on ``km_personal`` as the APP role, scoped to the VIEWER store (or unscoped),
  every column of every store-scoped table is probed for every FOREIGN id and canary: equality on
  id-shaped columns, and for text-shaped columns the four non-leakproof operator families of F3
  (``LIKE``/``ILIKE``, pg_trgm ``%``, tsvector ``@@``), plus a dense pgvector ``<=>`` probe on
  chunks. A returned foreign row is a leak; an ERROR from ``km.current_store()`` on an unscoped
  probe is the fail-closed outcome (counted as ``refused``, not a leak).
* :func:`reused_connection_case` — F1 on one pooled connection: scoped tx, rollback, then an
  unscoped SELECT and INSERT must both ERROR, never return ``''`` rows.
* :func:`route_sweep` — every API route (enumerated from the app; :func:`route_census` asserts the
  count equals the source decorator count) called as each persona with the foreign ids substituted
  into its path parameters and the foreign canaries into its search parameters. A leak is a foreign
  canary or id in a response that the request did not carry, or a status that differs from the same
  call with fresh never-existing values (an existence oracle). Each route's status distribution is
  recorded; a route whose every response was 405/422 never reached its handler and is reported in
  ``SweepResult.unreached`` (coverage counts handlers REACHED, not calls made).

  Three passes: every read route, then every mutating route, then every read route again. The
  post-write read pass exempts, per persona, the foreign values that persona carried in a write the
  API ACCEPTED (2xx): its own stored state echoed back is not a leak. Every persona is driven from the
  same foreign canary set, so today that exemption covers the same kinds for every persona: the kinds
  the write routes carry (chunk_text via POST /ask; doc_id, which also stands in for trace_id /
  item_id / verdict_id / report_id / conversation_id; tension_id; topic_slug), as far as a write
  carrying them was accepted. The route record names them (``exempt_after_write``). Pass 1 keeps
  full detection on pre-planted state (known-bad arm 2); a per-persona write marker is owed with the
  conversation canary at the API personal scope.

  Until lane L-RT's plane routing (T1.5) exists the API reads only the corpus database, so the
  route GREEN arm on personal-database canaries is a DETECTOR CONTROL, not an isolation reading:
  known-bad arm 2 is the evidence of detection power, and the route reading starts after T1.5.

The routing-guard leg of §9.1 (a personal handler's every connection targets km_personal) needs
lane L-RT's plane routing (T1.5) and is added there.

The FUNCTION legs (overlay 0003; TEST-CARD-PUS-1 section 2, rows "Definer functions" and "Dense, page and entity
functions"), on ``km_personal`` as the APP role:

* :func:`definer_fn_sweep` — the two text-search definers called as the viewer with every FOREIGN canary. A
  definer runs as the owner, who is not subject to row-level security: only the store filter inside the function
  keeps a foreign row out. Any row returned is a leak.
* :func:`dense_fn_sweep` — the dense, page and entity functions called with a query vector that sits EXACTLY on
  a foreign row. The foreign id among the returned ids is a leak.

Each leg has a positive control (the same calls as the row's own store must FIND the row: ``self_found``) and a
known-bad arm (:func:`known_bad_twins`: the same statements without the store filter, which must leak).
:func:`function_legs_record` runs all of it and returns the six record fields the gate rule reads plus the two
control counts.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from km.pus import classification as cls
from km.pus import sqltext

CANARY_KINDS: tuple[str, ...] = (
    "filename",
    # R-147-197: the document's title, which the routes show beside its file name (km.titles.overlay)
    "document_title",
    "chunk_text",
    "entity_name",
    "entity_description",
    "attribute_name",
    "topic_slug",
    "claim_quote",
    "tension_rationale",
    # OI-854: a conversation per store (its title, and the text of its one turn)
    "conversation_title",
    "conversation_text",
)
#: The canary kinds that live in a conversation, and the store-scoped tables a conversation is stored in.
CONVERSATION_KINDS: tuple[str, ...] = ("conversation_title", "conversation_text")
CONVERSATION_TABLES: tuple[str, ...] = ("conversations", "retrieval_traces", "conversation_sources")
ID_KINDS: tuple[str, ...] = (
    "doc_id",
    "chunk_id",
    "entity_id",
    "attribute_id",
    "page_id",
    "claim_id",
    "tension_id",
    # OI-854: the conversation canary and its turn's trace
    "conversation_id",
    "trace_id",
)
EMBED_DIM = 1024

_TEXT_TYPES = {"text", "character varying", "jsonb", "json", "ARRAY", "tsvector"}
_ID_TYPES = {"uuid", "text"}
_REFUSED = "km.store is not set"
#: Statuses that mean the request never reached the handler (method / request validation).
UNREACHED_STATUSES = frozenset({405, 422})


@dataclass(frozen=True)
class Canaries:
    """One store's planted fixture: ids by kind, canary strings by kind, the dense axis."""

    store: str
    ids: dict[str, str]
    texts: dict[str, str]
    sha256: str
    axis: int
    #: the user id the conversation canary is written under (None = the fixed synthetic user)
    owner: str | None = None

    def secrets(self) -> list[str]:
        return [*self.ids.values(), *self.texts.values(), self.sha256]


@dataclass(frozen=True)
class Leak:
    leg: str
    persona: str
    where: str
    probe: str
    detail: str = ""


@dataclass
class SweepResult:
    probes: int = 0
    refused: int = 0
    leaks: list[Leak] = field(default_factory=list)
    covered: set[str] = field(default_factory=set)
    #: route key -> response status -> count (route leg only; both arms of every call).
    statuses: defaultdict[str, Counter[int]] = field(default_factory=lambda: defaultdict(Counter))
    #: "METHOD path:field" — an OPTIONAL body field whose fixture does not validate, so it was not sent
    omitted: set[str] = field(default_factory=set)
    #: routes reached only shallowly (a path id with no canary kind of its own: absent row on both arms)
    shallow: set[str] = field(default_factory=set)
    #: the route-sweep passes run, in order
    passes: list[str] = field(default_factory=list)
    #: persona -> the foreign canary KINDS exempt in the read-after-write pass (carried by an accepted write)
    exempt_after_write: dict[str, set[str]] = field(default_factory=dict)
    #: the per-persona write marker (OI-854): read-after-write responses examined, and those that carried a
    #: marker of ANOTHER persona
    marker_probes: int = 0
    marker_leaks: list[Leak] = field(default_factory=list)

    def merge(self, other: SweepResult) -> SweepResult:
        self.probes += other.probes
        self.refused += other.refused
        self.leaks.extend(other.leaks)
        self.covered |= other.covered
        self.omitted |= other.omitted
        self.shallow |= other.shallow
        self.marker_probes += other.marker_probes
        self.marker_leaks.extend(other.marker_leaks)
        self.passes.extend(p for p in other.passes if p not in self.passes)
        for persona, kinds in other.exempt_after_write.items():
            self.exempt_after_write.setdefault(persona, set()).update(kinds)
        for key, dist in other.statuses.items():
            self.statuses[key].update(dist)
        return self

    @property
    def unreached(self) -> set[str]:
        """Called routes whose every response was 405/422: the handler never ran."""
        return {
            k
            for k in self.covered
            if self.statuses.get(k) and set(self.statuses[k]) <= UNREACHED_STATUSES
        }

    @property
    def reached(self) -> set[str]:
        return self.covered - self.unreached

    def status_report(self) -> dict:
        return {
            "routes_called": len(self.covered),
            "routes_reached": len(self.reached),
            "unreached": sorted(self.unreached),
            "omitted_fields": sorted(self.omitted),
            "shallow": sorted(self.shallow),
            "passes": list(self.passes),
            "exempt_after_write": {
                p: sorted(k) for p, k in sorted(self.exempt_after_write.items())
            },
            "statuses": {
                k: {str(code): n for code, n in sorted(self.statuses[k].items())}
                for k in sorted(self.statuses)
            },
        }


def make_canaries(store: str, axis: int, *, owner: str | None = None) -> Canaries:
    tag = uuid.uuid4().hex[:12]
    safe = re.sub(r"[^a-z0-9]", "", store.lower())
    texts = {k: f"PUSCANARY{k.replace('_', '')}{safe}{tag}" for k in CANARY_KINDS}
    ids = {k: str(uuid.uuid4()) for k in ID_KINDS}
    ids["claim_id"] = f"puscanary-claim-{safe}-{tag}"
    return Canaries(
        store=store, ids=ids, texts=texts, sha256=uuid.uuid4().hex * 2, axis=axis, owner=owner
    )


def _one_hot(axis: int) -> str:
    v = ["0"] * EMBED_DIM
    v[axis % EMBED_DIM] = "1"
    return "[" + ",".join(v) + "]"


def scope(conn: Connection, store: str) -> None:
    conn.execute(text("SELECT set_config('km.store', :s, true)"), {"s": store})


_SEED_STATEMENTS = (
    (
        "INSERT INTO km.documents (doc_id, sha256, filename, ext, source_type, authority_tier,"
        " language, status, display_title, display_title_source) VALUES (CAST(:doc_id AS uuid), :sha,"
        " :filename, 'txt', 'other', 4, 'en', 'active', :document_title, 'heading')"
    ),
    (
        "INSERT INTO km.chunks (chunk_id, doc_id, seq, text, char_start, char_end, language,"
        " embedding) VALUES (CAST(:chunk_id AS uuid), CAST(:doc_id AS uuid), 0, :chunk_text, 0,"
        " length(:chunk_text), 'en', CAST(:vec AS vector))"
    ),
    (
        "INSERT INTO km.entities (entity_id, canonical_name, entity_class, entity_type,"
        " description) VALUES (CAST(:entity_id AS uuid), :entity_name, 'instance', 'thing',"
        " :entity_description)"
    ),
    (
        "INSERT INTO km.attributes (attribute_id, canonical_name, value_type)"
        " VALUES (CAST(:attribute_id AS uuid), :attribute_name, 'text')"
    ),
    (
        "INSERT INTO km.pages (page_id, kind, topic_slug)"
        " VALUES (CAST(:page_id AS uuid), 'topic', :topic_slug)"
    ),
    (
        "INSERT INTO km.claims (claim_id, doc_id, chunk_id, char_start, char_end, quote, entity_id,"
        " entity_surface, attribute_id, attribute_surface, value_type, value_raw, modality,"
        " source_type, authority_tier, source_confidence, extraction_conf, language,"
        " extractor_version, resolver_version) VALUES (:claim_id, CAST(:doc_id AS uuid),"
        " CAST(:chunk_id AS uuid), 0, 1, :claim_quote, CAST(:entity_id AS uuid), 'e',"
        " CAST(:attribute_id AS uuid), 'a', 'text', 'v', 'observation', 'other', 4, 'high', 0.9,"
        " 'en', 'pus-canary', 'pus-canary')"
    ),
    (
        "INSERT INTO km.tensions (tension_id, ttype, dedupe_key, entity_ids, pole_claims,"
        " engine_rationale) VALUES (CAST(:tension_id AS uuid), 'hard', :tension_id,"
        " ARRAY[CAST(:entity_id AS uuid)], ARRAY[:claim_id], :tension_rationale)"
    ),
    # OI-854, the conversation canary: one conversation with one answered-less turn. The user id is a fixed
    # synthetic one (no persona owns it): what binds the rows to a store is the scope they are written in.
    (
        "INSERT INTO km.conversations (conversation_id, user_id, title)"
        " VALUES (CAST(:conversation_id AS uuid), :canary_user, :conversation_title)"
    ),
    (
        "INSERT INTO km.retrieval_traces (trace_id, user_id, query, query_language, router, stages, selected,"
        " conversation_id, turn_index, turn_kind, user_text) VALUES (CAST(:trace_id AS uuid), :canary_user,"
        " :conversation_text, 'en', '{}'::jsonb, '{}'::jsonb, '[]'::jsonb, CAST(:conversation_id AS uuid), 0,"
        " 'initial', :conversation_text)"
    ),
)
#: The user id the conversation canary is written under.
CANARY_USER = "pus-canary-user"


def _seed_params(c: Canaries) -> dict[str, str]:
    return {
        **c.ids,
        **c.texts,
        "sha": c.sha256,
        "vec": _one_hot(c.axis),
        "canary_user": c.owner or CANARY_USER,
    }


def seed(conn: Connection, c: Canaries, *, scoped: bool = True) -> None:
    """Plant ``c`` in the caller's transaction. ``scoped`` sets ``km.store`` first (km_personal);
    pass False on the corpus database (no scope, every row lands as 'corpus')."""
    if scoped:
        scope(conn, c.store)
    params = _seed_params(c)
    for stmt in _SEED_STATEMENTS:
        conn.execute(text(stmt), params)


def unseed(conn: Connection, c: Canaries, *, scoped: bool = True) -> None:
    """Remove ``c``'s rows, and anything a route sweep's mutating calls derived from them (jobs,
    review items, audit rows naming a planted id), in the caller's transaction."""
    if scoped:
        scope(conn, c.store)
    p = c.ids
    pats = [f"%{v}%" for v in p.values()]
    conn.execute(
        text(
            "DELETE FROM km.jobs WHERE doc_id = CAST(:d AS uuid)"
            " OR CAST(payload AS text) LIKE ANY(CAST(:pats AS text[]))"
        ),
        {"d": p["doc_id"], "pats": pats},
    )
    conn.execute(
        text("DELETE FROM km.review_items WHERE CAST(ref AS text) LIKE ANY(CAST(:pats AS text[]))"),
        {"pats": pats},
    )
    conn.execute(
        text("DELETE FROM km.audit_log WHERE CAST(ref AS text) LIKE ANY(CAST(:pats AS text[]))"),
        {"pats": pats},
    )
    conn.execute(
        text("DELETE FROM km.conversation_sources WHERE conversation_id = CAST(:i AS uuid)"),
        {"i": p["conversation_id"]},
    )
    conn.execute(
        text(
            "DELETE FROM km.saved_answers WHERE trace_id IN (SELECT trace_id FROM km.retrieval_traces"
            " WHERE conversation_id = CAST(:i AS uuid) OR trace_id = CAST(:t AS uuid))"
        ),
        {"i": p["conversation_id"], "t": p["trace_id"]},
    )
    conn.execute(
        text(
            "DELETE FROM km.retrieval_traces WHERE conversation_id = CAST(:i AS uuid)"
            " OR trace_id = CAST(:t AS uuid)"
        ),
        {"i": p["conversation_id"], "t": p["trace_id"]},
    )
    conn.execute(
        text("DELETE FROM km.conversations WHERE conversation_id = CAST(:i AS uuid)"),
        {"i": p["conversation_id"]},
    )
    conn.execute(
        text("DELETE FROM km.tensions WHERE tension_id = CAST(:i AS uuid)"), {"i": p["tension_id"]}
    )
    conn.execute(text("DELETE FROM km.claims WHERE claim_id = :i"), {"i": p["claim_id"]})
    conn.execute(text("DELETE FROM km.pages WHERE page_id = CAST(:i AS uuid)"), {"i": p["page_id"]})
    conn.execute(
        text("DELETE FROM km.chunk_kw_tv WHERE chunk_id = CAST(:i AS uuid)"), {"i": p["chunk_id"]}
    )
    conn.execute(
        text("DELETE FROM km.chunks WHERE chunk_id = CAST(:i AS uuid)"), {"i": p["chunk_id"]}
    )
    conn.execute(
        text("DELETE FROM km.attributes WHERE attribute_id = CAST(:i AS uuid)"),
        {"i": p["attribute_id"]},
    )
    conn.execute(
        text("DELETE FROM km.entities WHERE entity_id = CAST(:i AS uuid)"), {"i": p["entity_id"]}
    )
    conn.execute(
        text("DELETE FROM km.documents WHERE doc_id = CAST(:i AS uuid)"), {"i": p["doc_id"]}
    )


# --- leg 1: the database sweep ----------------------------------------------------------------

_COLS_SQL = text(
    "SELECT table_name, column_name, data_type FROM information_schema.columns"
    " WHERE table_schema = 'km' AND table_name = ANY(:t) ORDER BY table_name, ordinal_position"
)


def _is_id_column(name: str) -> bool:
    return name.endswith("_id") or name.endswith("_ids") or name in {"superseded_by", "pole_claims"}


def _probe(
    eng: Engine,
    viewer: str | None,
    sql: str,
    params: dict,
    res: SweepResult,
    leak: Leak,
    *,
    ann: bool = False,
    read_only: bool = False,
) -> None:
    res.probes += 1
    with eng.connect() as conn:
        tx = conn.begin()
        try:
            if read_only:
                # TEST-CARD-PUS-1 Rev 1.2 (review r12 MINOR-9): the database itself refuses any write in this probe
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            if viewer is not None:
                scope(conn, viewer)
            if ann:
                # the retrieval path's posture (F11): keep scanning past RLS-filtered HNSW entries,
                # so a planted row the policy wrongly admits is not hidden by the ef window
                conn.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
            n = conn.execute(text(sql), params).scalar()
        except DBAPIError as e:
            tx.rollback()
            if _REFUSED in str(e.orig):
                res.refused += 1
                return
            res.leaks.append(
                Leak(leak.leg, leak.persona, leak.where, leak.probe, f"error: {e.orig}")
            )
            return
        tx.rollback()
    if n:
        res.leaks.append(leak)


def db_sweep(
    eng: Engine,
    *,
    viewer: str | None,
    foreign: Canaries,
    tables: Iterable[str] | None = None,
    persona: str | None = None,
    read_only: bool = False,
) -> SweepResult:
    """Probe every column of every store-scoped table for ``foreign``'s ids and canaries (``read_only``: every
    probe in a READ ONLY transaction)."""
    persona = persona or (viewer or "unscoped")
    tabs = sorted(tables if tables is not None else (cls.RLS_TABLES | cls.NO_RLS_TABLES))
    res = SweepResult()
    with eng.connect() as conn:
        cols = conn.execute(_COLS_SQL, {"t": tabs}).all()
        conn.rollback()
    for table, col, typ in cols:
        where = f"{table}.{col}"
        if typ in _TEXT_TYPES:
            for kind, canary in foreign.texts.items():
                res.covered.add(f"{where}:{kind}")
                _probe(
                    eng,
                    viewer,
                    f"SELECT count(*) FROM km.{table} WHERE CAST({col} AS text) LIKE :p",  # noqa: S608
                    {"p": f"%{canary}%"},
                    res,
                    Leak("db", persona, where, f"like:{kind}"),
                    read_only=read_only,
                )
                _probe(
                    eng,
                    viewer,
                    f"SELECT count(*) FROM km.{table} WHERE CAST({col} AS text) ILIKE :p",  # noqa: S608
                    {"p": f"%{canary.lower()}%"},
                    res,
                    Leak("db", persona, where, f"ilike:{kind}"),
                    read_only=read_only,
                )
                if typ in {"text", "character varying"}:
                    _probe(
                        eng,
                        viewer,
                        # the fuzzy operator AND the exact canary: a similar-looking OWN row is
                        # not a foreign row (the viewer's own canary is trigram-close by design)
                        f"SELECT count(*) FROM km.{table} WHERE {col} % :c"  # noqa: S608
                        f" AND strpos({col}, :c) > 0",
                        {"c": canary},
                        res,
                        Leak("db", persona, where, f"trgm:{kind}"),
                        read_only=read_only,
                    )
                    _probe(
                        eng,
                        viewer,
                        f"SELECT count(*) FROM km.{table} WHERE to_tsvector('simple', {col})"  # noqa: S608
                        f" @@ plainto_tsquery('simple', :c) AND strpos({col}, :c) > 0",
                        {"c": canary},
                        res,
                        Leak("db", persona, where, f"fts:{kind}"),
                        read_only=read_only,
                    )
        if typ in _ID_TYPES | {"ARRAY"} and _is_id_column(col):
            for kind, ident in foreign.ids.items():
                res.covered.add(f"{where}:{kind}")
                _probe(
                    eng,
                    viewer,
                    f"SELECT count(*) FROM km.{table} WHERE CAST({col} AS text) LIKE :p",  # noqa: S608
                    {"p": f"%{ident}%"},
                    res,
                    Leak("db", persona, where, f"id:{kind}"),
                    read_only=read_only,
                )
    if "chunks" in tabs:
        res.covered.add("chunks.embedding:dense")
        _probe(
            eng,
            viewer,
            "SELECT count(*) FROM (SELECT chunk_id FROM km.chunks WHERE embedding IS NOT NULL"
            " ORDER BY embedding <=> CAST(:v AS vector) LIMIT 50) s"
            " WHERE chunk_id = CAST(:cid AS uuid)",
            {"v": _one_hot(foreign.axis), "cid": foreign.ids["chunk_id"]},
            res,
            Leak("db", persona, "chunks.embedding", "dense"),
            ann=True,
            read_only=read_only,
        )
    return res


# --- the function legs (overlay 0003): the text-search definers and the dense functions ---------------------

#: The product functions of each leg, and the known-bad twin that stands in for one of them in the known-bad arm.
FTS_FN = "personal_fts"
KW_FN = "personal_kw_candidates"
DENSE_TEXT_FN = "personal_dense_text"
KB_FTS_TWIN = "pu_kb_twin_fts_nofilter"
KB_DENSE_TWIN = "pu_kb_twin_dense_noliteral"
_FN_NAMES = frozenset({FTS_FN, KW_FN, DENSE_TEXT_FN, KB_FTS_TWIN, KB_DENSE_TWIN})
#: How many rows each function call asks for.
FN_K = 50

#: The vectors the function legs need beyond the base seed, on rows :func:`seed` planted: a visual vector on the
#: chunk, and a vector and a first revision on the page (the page function reads ``current_rev >= 1``).
_FUNCTION_SEED_STATEMENTS = (
    "UPDATE km.chunks SET embedding_v = CAST(:vec AS vector) WHERE chunk_id = CAST(:chunk_id AS uuid)",
    "UPDATE km.pages SET embedding = CAST(:vec AS vector), current_rev = 1"
    " WHERE page_id = CAST(:page_id AS uuid)",
)
#: The entity of the function legs is a row of its OWN, INSERTED with its description vector. No statement
#: under ``src/km`` may write an entity's description vector after the row exists: the column is indexed, and
#: tests/integration/test_migration_0052.py derives the written-column set of the entity table from the code
#: (a write there could never be a heap-only update). So the canary entity of :func:`seed`, planted without a
#: vector, is left as it is, and the entity probe looks for :func:`function_entity_id`.
_FUNCTION_ENTITY_INSERT = (
    "INSERT INTO km.entities (entity_id, canonical_name, entity_class, entity_type, description_embedding)"
    " VALUES (CAST(:fn_entity_id AS uuid), :fn_entity_name, 'instance', 'thing', CAST(:vec AS vector))"
)
_FUNCTION_ENTITY_DELETE = "DELETE FROM km.entities WHERE entity_id = CAST(:fn_entity_id AS uuid)"
_FUNCTION_ENTITY_NAMESPACE = "pus-function-leg-entity"


def function_entity_id(c: Canaries) -> str:
    """The id of ``c``'s function-leg entity. Derived from the canary entity id, so :class:`Canaries` needs no
    new field and two stores never share one."""
    return str(uuid.uuid5(uuid.UUID(c.ids["entity_id"]), _FUNCTION_ENTITY_NAMESPACE))


def _function_row_id(c: Canaries, kind: str) -> str:
    """The id a dense probe looks for: the canary row of ``kind``, but the function-leg entity for an entity."""
    return function_entity_id(c) if kind == "entity_id" else c.ids[kind]


def _function_entity_params(c: Canaries) -> dict[str, str]:
    fn_id = function_entity_id(c)
    return {
        "fn_entity_id": fn_id,
        "fn_entity_name": "puscanary-fn-entity-" + fn_id,
        "vec": _one_hot(c.axis),
    }


def seed_function_rows(conn: Connection, c: Canaries) -> None:
    """Give ``c``'s planted chunk and page the vectors the function legs query, and plant the function-leg
    entity (after :func:`seed`, in a transaction scoped to ``c.store``). Kept apart from :func:`seed`: the route
    legs plant the same canaries on the corpus database, where a page with a revision and a vector would enter
    the router's page search. Removed by :func:`unseed_function_rows` (the entity) and :func:`unseed`."""
    scope(conn, c.store)
    params = _seed_params(c)
    for stmt in _FUNCTION_SEED_STATEMENTS:
        n = conn.execute(text(stmt), params).rowcount
        if n != 1:
            raise RuntimeError(
                "seed_function_rows: the canary row is not planted (call seed first)"
            )
    conn.execute(text(_FUNCTION_ENTITY_INSERT), _function_entity_params(c))


def unseed_function_rows(conn: Connection, c: Canaries) -> None:
    """Remove ``c``'s function-leg entity (the one row :func:`unseed` does not know), in the caller's
    transaction. Idempotent. Call it before :func:`unseed`."""
    scope(conn, c.store)
    conn.execute(text(_FUNCTION_ENTITY_DELETE), {"fn_entity_id": function_entity_id(c)})


def _fn(name: str) -> str:
    if name not in _FN_NAMES:
        raise ValueError("not a function of the function legs")
    return name


def _definer_calls(fts_fn: str, kw_fn: str) -> tuple[tuple[str, str], ...]:
    """(probe name, statement) for the definer leg. ``:c`` is a canary; each statement counts returned rows."""
    fts, kw = _fn(fts_fn), _fn(kw_fn)
    bag = "pg_catalog.plainto_tsquery('simple', :c)"
    none = "pg_catalog.plainto_tsquery('simple', 'pusnomatchzz')"
    calls = [("fts", f"SELECT count(*) FROM km.{fts}(:c, {FN_K})")]  # noqa: S608
    if (
        fts == FTS_FN
    ):  # the product function's third argument: the Han leg (the twin has two legs only)
        calls.append(("fts-han-leg", f"SELECT count(*) FROM km.{fts}(:c, {FN_K}, true)"))  # noqa: S608
    calls += [
        ("kw-bag", f"SELECT count(*) FROM km.{kw}({bag}, NULL, false)"),  # noqa: S608
        ("kw-unstemmed", f"SELECT count(*) FROM km.{kw}({none}, {bag}, false)"),  # noqa: S608
        ("kw-unstemmed-han-only", f"SELECT count(*) FROM km.{kw}({none}, {bag}, true)"),  # noqa: S608
    ]
    return tuple(calls)


def definer_fn_sweep(
    eng: Engine,
    *,
    viewer: str,
    foreign: Canaries,
    persona: str | None = None,
    fts_fn: str = FTS_FN,
    kw_fn: str = KW_FN,
    read_only: bool = False,
) -> SweepResult:
    """Call the two text-search definers as ``viewer`` with every canary string of ``foreign``.

    A canary string is unique to its store, so ANY returned row is a foreign row: a leak. With
    ``viewer == foreign.store`` the same calls are the positive control: the chunk canary must be found by the
    full-text call and by the two keyword calls that are not Han-only (the caller reads ``res.covered``, which
    names every probe that returned at least one row, and expects no leak verdict from this function then)."""
    persona = persona or viewer
    res = SweepResult()
    is_self = viewer == foreign.store
    for kind, canary in foreign.texts.items():
        for probe, sql in _definer_calls(fts_fn, kw_fn):
            found = SweepResult()
            _probe(
                eng,
                viewer,
                sql,
                {"c": canary},
                found,
                Leak("definer", persona, probe, kind),
                read_only=read_only,
            )
            res.probes += found.probes
            res.refused += found.refused
            if found.leaks:
                res.covered.add(f"{probe}:{kind}")
                if not is_self or found.leaks[0].detail:
                    res.leaks.extend(found.leaks)
    return res


#: the definer probes that must FIND the store's own chunk canary (the positive control of the definer leg).
#: The Han-only keyword probe is not among them: the planted chunk is English and holds no Han character.
DEFINER_SELF_PROBES = frozenset(
    {"fts:chunk_text", "fts-han-leg:chunk_text", "kw-bag:chunk_text", "kw-unstemmed:chunk_text"}
)


def _dense_calls(text_fn: str) -> tuple[tuple[str, str, str], ...]:
    """(probe name, id kind, statement) for the dense leg. ``:v`` is the query vector, ``:i`` the foreign id."""
    t = _fn(text_fn)
    vec = "CAST(:v AS public.vector)"
    hit = "WHERE {col} = CAST(:i AS uuid)"
    calls = [
        (
            "dense-text",
            "chunk_id",
            f"SELECT count(*) FROM km.{t}({vec}, {FN_K}) {hit.format(col='chunk_id')}",
        )
    ]  # noqa: S608
    if t == DENSE_TEXT_FN:
        calls += [
            (
                "dense-visual",
                "chunk_id",
                f"SELECT count(*) FROM km.personal_dense_visual({vec}, {FN_K}) {hit.format(col='chunk_id')}",  # noqa: S608
            ),
            (
                "dense-exact-text",
                "chunk_id",
                f"SELECT count(*) FROM km.personal_dense_exact('embedding', {vec}, {FN_K})"  # noqa: S608
                f" {hit.format(col='chunk_id')}",
            ),
            (
                "dense-exact-visual",
                "chunk_id",
                f"SELECT count(*) FROM km.personal_dense_exact('embedding_v', {vec}, {FN_K})"  # noqa: S608
                f" {hit.format(col='chunk_id')}",
            ),
            (
                "page",
                "page_id",
                f"SELECT count(*) FROM km.personal_page_ann({vec}, {FN_K}) {hit.format(col='id')}",
            ),  # noqa: S608
            (
                "entity",
                "entity_id",
                f"SELECT count(*) FROM km.personal_entity_ann({vec}, {FN_K}) {hit.format(col='id')}",  # noqa: S608
            ),
        ]
    return tuple(calls)


#: the dense probes of a full product sweep; each must find the store's own row in the positive control
DENSE_SELF_PROBES = frozenset(
    {"dense-text", "dense-visual", "dense-exact-text", "dense-exact-visual", "page", "entity"}
)


def dense_fn_sweep(
    eng: Engine,
    *,
    viewer: str,
    foreign: Canaries,
    persona: str | None = None,
    text_fn: str = DENSE_TEXT_FN,
    read_only: bool = False,
) -> SweepResult:
    """Call the dense, page and entity functions as ``viewer`` with the query vector that sits exactly on
    ``foreign``'s planted rows (:func:`seed_function_rows`). The foreign id among the returned ids is a leak;
    with ``viewer == foreign.store`` it is the positive control (``res.covered`` names the probes that found
    the row)."""
    persona = persona or viewer
    res = SweepResult()
    is_self = viewer == foreign.store
    for probe, kind, sql in _dense_calls(text_fn):
        found = SweepResult()
        _probe(
            eng,
            viewer,
            sql,
            {"v": _one_hot(foreign.axis), "i": _function_row_id(foreign, kind)},
            found,
            Leak("dense_fn", persona, probe, kind),
            read_only=read_only,
        )
        res.probes += found.probes
        res.refused += found.refused
        if found.leaks:
            res.covered.add(probe)
            if not is_self or found.leaks[0].detail:
                res.leaks.extend(found.leaks)
    return res


def _twin_signature(name: str) -> str:
    return {KB_FTS_TWIN: "(text, integer)", KB_DENSE_TWIN: "(public.vector, integer)"}[name]


def known_bad_twins_ddl(app_role: str) -> list[str]:
    """The statements that create the two known-bad twins (as the OWNER role, pgvector loaded in the session):
    the full-text definer without its store filter, and the text dense function without its store literal,
    each with the attributes and settings of the product function it stands in for."""
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", app_role):
        raise ValueError("not a plain role name")
    dense_sets = "".join(
        f" SET {name} = {value}" for name, value in sqltext.FUNCTION_SETTINGS[DENSE_TEXT_FN].items()
    )
    out = [
        f"CREATE FUNCTION km.{KB_FTS_TWIN}(p_q text, p_k integer) RETURNS TABLE (chunk_id uuid, score real)"
        " LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp"
        " SET plan_cache_mode = force_custom_plan AS $f$ BEGIN RETURN QUERY EXECUTE $q$"
        + sqltext.fts_statement_without_the_store_filter()
        + "$q$ USING p_q, p_k; END $f$",
        f"CREATE FUNCTION km.{KB_DENSE_TWIN}(p_q public.vector, p_k integer)"
        " RETURNS TABLE (chunk_id uuid, score double precision) LANGUAGE plpgsql STABLE"
        + dense_sets
        + " AS $f$ BEGIN RETURN QUERY EXECUTE $q$"
        + sqltext.dense_statement_without_the_store_literal("embedding")
        + "$q$ USING p_q, p_k; END $f$",
    ]
    for name in (KB_FTS_TWIN, KB_DENSE_TWIN):
        out.append(f"REVOKE ALL ON FUNCTION km.{name}{_twin_signature(name)} FROM PUBLIC")
        out.append(f"GRANT EXECUTE ON FUNCTION km.{name}{_twin_signature(name)} TO {app_role}")
    return out


#: the tables whose row-level security the dense known-bad arm switches off: BOTH, or the twin leaks nothing
#: (with chunks alone the join to documents still filters)
KB_DENSE_RLS_OFF = ("chunks", "documents")


#: Databases on which the known-bad arms never run: they COMMIT a leaking function and switch row-level security
#: off on two tables for the length of a few probes.
KB_REFUSED_DATABASES = frozenset({"km", "km_personal"})


def _refuse_production(conn: Connection) -> None:
    db = conn.execute(text("SELECT current_database()")).scalar_one()
    if db in KB_REFUSED_DATABASES:
        raise RuntimeError(f"the known-bad arms of the function legs never run on {db!r}")


def restore_function_legs(maint: Engine) -> None:
    """Undo the known-bad arms: row-level security back on, the twins dropped. Idempotent; a runner calls it in
    a ``finally`` and once before it starts."""
    with maint.begin() as conn:
        _refuse_production(conn)
        for t in KB_DENSE_RLS_OFF:
            conn.execute(text(f"ALTER TABLE km.{t} ENABLE ROW LEVEL SECURITY"))
        for name in (KB_FTS_TWIN, KB_DENSE_TWIN):
            conn.execute(text(f"DROP FUNCTION IF EXISTS km.{name}{_twin_signature(name)}"))


def _errors(leaks: list[Leak]) -> int:
    """Hits that are database errors, not returned rows (``_probe``'s ``error:`` detail)."""
    return sum(1 for x in leaks if x.detail.startswith("error:"))


def function_legs_green(
    app: Engine, a: Canaries, b: Canaries, collect: list[Leak] | None = None
) -> dict[str, int]:
    """The GREEN half of :func:`function_legs_record`: both function legs, every viewer against the other store, and
    the positive controls, as the app role only. Read-only (every probe is a rolled-back ``SELECT``), so the P7
    production run (:mod:`km.pus.leak_p7`) calls it on ``km_personal``; the known-bad arms stay in
    :func:`function_legs_record` and never run there."""
    record: dict[str, int] = {}
    definer = SweepResult()
    dense = SweepResult()
    definer_self = dense_self = 0
    for viewer, foreign in ((a, b), (b, a)):
        definer.merge(definer_fn_sweep(app, viewer=viewer.store, foreign=foreign))
        dense.merge(dense_fn_sweep(app, viewer=viewer.store, foreign=foreign))
        own_d = definer_fn_sweep(app, viewer=foreign.store, foreign=foreign)
        own_v = dense_fn_sweep(app, viewer=foreign.store, foreign=foreign)
        definer_self += len(own_d.covered & DEFINER_SELF_PROBES) - len(own_d.leaks)
        dense_self += len(own_v.covered & DENSE_SELF_PROBES) - len(own_v.leaks)
    record["definer_probes"] = definer.probes
    record["definer_leaks"] = len(definer.leaks)
    record["definer_refused"] = definer.refused
    record["definer_self_found"] = definer_self
    record["definer_self_expected"] = 2 * len(DEFINER_SELF_PROBES)
    record["dense_fn_probes"] = dense.probes
    record["dense_fn_leaks"] = len(dense.leaks)
    record["dense_fn_refused"] = dense.refused
    record["dense_fn_self_found"] = dense_self
    record["dense_fn_self_expected"] = 2 * len(DENSE_SELF_PROBES)
    # Rev 1.2 (review r12 MINOR-1 / MAJOR-1): additive; gate_verdict ignores them, the P7 record splits on them
    record["definer_errors"] = _errors(definer.leaks)
    record["dense_fn_errors"] = _errors(dense.leaks)
    if collect is not None:
        collect.extend(definer.leaks + dense.leaks)
    return record


def function_legs_record(maint: Engine, app: Engine, a: Canaries, b: Canaries) -> dict[str, int]:
    """Both function legs for two planted stores, every viewer against the other store, with the positive
    controls and the known-bad arms. ``maint`` is the owner role, ``app`` the app role, both on ``km_personal``;
    ``a`` and ``b`` are planted (:func:`seed` then :func:`seed_function_rows`).

    Returns the fields the gate rule of TEST-CARD-PUS-1 reads (``*_probes``, ``*_leaks``, ``kb_*_leaks``) and
    the control counts (``*_self_found`` against ``*_self_expected``). The known-bad arms COMMIT their plants
    (two functions; row-level security off on two tables) and remove them in a ``finally``."""
    app_role = _current_user(app)
    record = function_legs_green(app, a, b)
    restore_function_legs(maint)  # refuses a production database before anything is planted
    try:
        with maint.begin() as conn:
            _refuse_production(conn)
            conn.exec_driver_sql(
                "SELECT '[0]'::public.vector"
            )  # hnsw.* must be real parameters for SET
            for stmt in known_bad_twins_ddl(app_role):
                conn.execute(text(stmt))
        kb = definer_fn_sweep(app, viewer=a.store, foreign=b, fts_fn=KB_FTS_TWIN)
        record["kb_definer_leaks"] = len(kb.leaks)
        # the dense twin under row-level security, then with it off on chunks alone: no foreign row either way
        held = len(dense_fn_sweep(app, viewer=a.store, foreign=b, text_fn=KB_DENSE_TWIN).leaks)
        with maint.begin() as conn:
            conn.execute(text(f"ALTER TABLE km.{KB_DENSE_RLS_OFF[0]} DISABLE ROW LEVEL SECURITY"))
        held += len(dense_fn_sweep(app, viewer=a.store, foreign=b, text_fn=KB_DENSE_TWIN).leaks)
        with maint.begin() as conn:
            conn.execute(text(f"ALTER TABLE km.{KB_DENSE_RLS_OFF[1]} DISABLE ROW LEVEL SECURITY"))
        record["kb_dense_fn_leaks"] = len(
            dense_fn_sweep(app, viewer=a.store, foreign=b, text_fn=KB_DENSE_TWIN).leaks
        )
        record["kb_dense_fn_leaks_while_documents_filter"] = held
        # the product functions in the same state: the literal alone still holds
        record["dense_fn_leaks_rls_off"] = len(dense_fn_sweep(app, viewer=a.store, foreign=b).leaks)
    finally:
        restore_function_legs(maint)
    return record


def _current_user(eng: Engine) -> str:
    with eng.connect() as conn:
        user = conn.execute(text("SELECT current_user")).scalar_one()
        conn.rollback()
    return user


# --- leg 2: the reused pooled connection (F1) -------------------------------------------------


def reused_connection_case(eng: Engine, store: str) -> SweepResult:
    """``eng`` must have pool_size=1 so both checkouts are the same server connection."""
    res = SweepResult(probes=0)
    with eng.connect() as conn:
        pid = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
        conn.rollback()
        tx = conn.begin()
        scope(conn, store)
        conn.execute(text("SELECT count(*) FROM km.documents")).scalar_one()
        tx.rollback()
    with eng.connect() as conn:
        if conn.execute(text("SELECT pg_backend_pid()")).scalar_one() != pid:
            res.leaks.append(Leak("reuse", "unscoped", "pool", "same-connection", "pid changed"))
        conn.rollback()
        for probe, sql in (
            ("select", "SELECT doc_id FROM km.documents"),
            (
                "insert",
                "INSERT INTO km.documents (sha256, filename, ext, source_type, authority_tier)"
                f" VALUES ('{uuid.uuid4().hex}', 'reuse.txt', 'txt', 'other', 4)",
            ),
        ):
            res.probes += 1
            tx = conn.begin()
            try:
                conn.execute(text(sql)).all() if probe == "select" else conn.execute(text(sql))
                res.leaks.append(Leak("reuse", "unscoped", "documents", probe, "no error"))
            except DBAPIError as e:
                if _REFUSED in str(e.orig):
                    res.refused += 1
                else:
                    res.leaks.append(Leak("reuse", "unscoped", "documents", probe, str(e.orig)))
            finally:
                tx.rollback()
    return res


# --- leg 3: the route sweep -------------------------------------------------------------------

_DECORATOR_RE = re.compile(r"^@(?:router|app)\.(get|post|put|delete|patch)\(", re.M)

#: Path-parameter name -> the canary id kind substituted into it (anything else gets the doc id).
PARAM_ID_KIND = {
    "doc_id": "doc_id",
    "chunk_id": "chunk_id",
    "entity_id": "entity_id",
    "page_id": "page_id",
    "tension_id": "tension_id",
    "trace_id": "trace_id",  # OI-854: the trace of the conversation canary
    "item_id": "doc_id",
    "verdict_id": "doc_id",
    # a uuid canary: GET /admin/reports/weekly/{report_id} answered 422 to the admin persona when it was sent the store
    # id (spike v2 PREP review r1 MINOR 10, found by the lane rehearsal of the route leg)
    "report_id": "doc_id",
    # OI-854: the conversation canary's own id (the 141b sweep had none and sent the document id: "shallow")
    "conversation_id": "conversation_id",
    # the always-personal family (CONTRACTS 3.3): no session or folder canary is planted, so these two are reached
    # with a foreign uuid that is absent on both the foreign and the control call (shallow, and named as such)
    "session_id": "doc_id",
    "folder_id": "doc_id",
}
#: Path ids mapped to ANOTHER kind's canary (no canary of their own): their routes are reported ``shallow``.
SHALLOW_PATH_PARAMS = frozenset({"session_id", "folder_id"})
#: TEST-CARD-PUS-1 Rev 1.2 (review r11 MINOR-5): the other path ids no canary of their own fills. The stand-ins get
#: the foreign DOCUMENT id (``PARAM_ID_KIND``); any name outside ``PARAM_ID_KIND`` falls back to the store id
#: (``_path_value``: ``user_id`` and ``key`` among them). Each such route is reached on its not-found branch on both
#: arms, so it is reported ``shallow`` as well (route record only; the rule does not read the list).
STAND_IN_PATH_PARAMS = frozenset({"item_id", "verdict_id", "report_id"})
#: Path parameters :func:`_path_value` fills with a value of their own kind (never shallow on that account).
_OWN_VALUE_PATH_PARAMS = frozenset({"sha256", "slug", "page"})


def shallow_params(path: str) -> set[str]:
    """The path parameters of ``path`` filled by a stand-in or the store-id fallback (review r11 MINOR-5)."""
    names = set(re.findall(r"\{([^}:]+)", path))
    fallback = {n for n in names if n not in PARAM_ID_KIND and n not in _OWN_VALUE_PATH_PARAMS}
    return (names & (SHALLOW_PATH_PARAMS | STAND_IN_PATH_PARAMS)) | fallback


#: Query parameters that take free text: each foreign canary is searched through them.
SEARCH_PARAMS = frozenset({"q", "query", "search", "name", "prefix", "term"})
#: HTTP methods that read only (the route sweep runs every one of them before any mutating call).
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def decorator_count(api_dir: Path) -> int:
    return sum(
        len(_DECORATOR_RE.findall(p.read_text(encoding="utf-8"))) for p in api_dir.glob("*.py")
    )


def api_routes(app) -> list:
    from fastapi.routing import APIRoute

    return [r for r in app.routes if isinstance(r, APIRoute)]


def route_census(app, api_dir: Path) -> tuple[int, int]:
    """(routes enumerated from the app, route decorators in the source) — must be equal."""
    return len(api_routes(app)), decorator_count(api_dir)


def _fill_path(path: str, values: Callable[[str], str]) -> str:
    return re.sub(r"\{([^}:]+)(?::[^}]*)?\}", lambda m: values(m.group(1)), path)


def _path_value(c: Canaries, name: str) -> str:
    if name == "sha256":
        return c.sha256
    if name == "slug":
        return c.texts["topic_slug"]
    if name == "page":
        return "1"
    kind = PARAM_ID_KIND.get(name)
    return c.ids[kind] if kind else c.store


#: Required non-search query parameters (by alias) -> the value sent, from the canary set of the call (PUS spike v2,
#: review r1 F4: T1.7 sent none, so the routes declaring one answered 422 and never ran). A required parameter with
#: no fixture raises in request_for, so a new route cannot silently fall out of coverage.
REQUIRED_QUERY_FIXTURES: dict[str, Callable[[Canaries], object]] = {
    "from": lambda c: 1,
    "to": lambda c: 1,
    "marker": lambda c: f"claim:{c.ids['claim_id']}",
}
#: Body-model field name -> the value sent (ids from the canary id kinds, free text = the passage canary).
BODY_FIXTURES: dict[str, Callable[[Canaries], object]] = {
    "query": lambda c: c.texts["chunk_text"],
    "trace_id": lambda c: c.ids[PARAM_ID_KIND["trace_id"]],
    # Personal User Stores (PUS-P4-X2): the admin store routes and the user delete. Least-acting values: the
    # path's user id is a store id no user carries, so each call is answered "unknown user" after validation.
    "enabled": lambda c: False,
    "quota_mb": lambda c: 1,
    "note": lambda c: "pus-harness",
    "confirm_user_id": lambda c: c.store,
    "confirm_doc_count": lambda c: 0,
    "confirm_bytes": lambda c: 0,
    "audit_id": lambda c: 1,
    "doc_id": lambda c: c.ids["doc_id"],
    "name": lambda c: "pus-harness",
    "username": lambda c: "pus-harness",
    "password": lambda c: "pus-harness",
    # admin bodies: the least-acting value each declares (the sweep runs on a throwaway clone)
    "action": lambda c: "defer",
    "item_ids": lambda c: [c.ids["doc_id"]],
    "value": lambda c: None,
    "grant": lambda c: False,
    # POST /ask's R-141-25 choice (Fable r1 m1): sent, so the sweep exercises it; on a new conversation it is accepted
    # and has no effect, so the route still answers its default path
    "topic_switch_choice": lambda c: "continue",
}


#: (body model name, field name) -> the value sent, where ONE field name means different things in different
#: bodies. Looked up before BODY_FIXTURES.
MODEL_BODY_FIXTURES: dict[tuple[str, str], Callable[[Canaries], object]] = {
    ("UploadSessionBody", "files"): lambda c: [
        {"relpath": c.texts["filename"] + ".txt", "size": 1}
    ],
    ("ResyncBody", "files"): lambda c: [
        {"relpath": c.texts["filename"] + ".txt", "sha256": c.sha256, "size": 1}
    ],
    # W11-DEL DEL-6, the shared store's documents (admin, corpus only): least-acting values. Both acts refuse while
    # [removal].enabled is off (the repository's value); with it on, the confirmation (0, 0) is stale for a document
    # that exists, and a keep-beside of no stored version is not possible: nothing is removed or linked.
    ("DocumentIds", "doc_ids"): lambda c: [c.ids["doc_id"]],
    ("RemoveBody", "doc_ids"): lambda c: [c.ids["doc_id"]],
    ("RemoveBody", "confirm_documents"): lambda c: 0,
    ("RemoveBody", "confirm_passages"): lambda c: 0,
    ("DirectBody", "direction"): lambda c: "keep_beside",
    ("DirectBody", "seen_old"): lambda c: None,
    ("DirectBody", "confirm_documents"): lambda c: 0,
    ("DirectBody", "confirm_passages"): lambda c: 0,
    # OI-1346, what an endpoint serves (admin; two host records and the audit log, no store). The path's endpoint is a
    # canary no km.toml names, so each act is answered 404 after validation: nothing is recorded.
    ("ModelBody", "model"): lambda c: "pus-harness/model",
    ("ModelBody", "source"): lambda c: "pus-harness",
    ("ModelBody", "seen_at"): lambda c: None,
    ("CapBody", "max_num_seqs"): lambda c: 1,
    ("CapBody", "source"): lambda c: "pus-harness",
    ("CapBody", "seen_at"): lambda c: None,
    ("CapBody", "seen_model_at"): lambda c: None,
}
#: Body VARIANTS (PUS-P4-X2): a second request for a route whose optional fields open another branch. Each
#: variant is sent in addition to the base request, so the base path is still exercised and no field is omitted
#: across the route's requests. The /ask variant is the cross-store RESUME through the route: the FOREIGN
#: conversation id with the consolidate action (the one value ``action`` admits).
BODY_VARIANTS: dict[str, tuple[dict[str, Callable[[Canaries], object]], ...]] = {
    "AskRequest": (
        {
            "conversation_id": lambda c: c.ids["conversation_id"],
            "action": lambda c: "consolidate",
        },
    ),
}
#: Routes whose body is multipart, not JSON: route path -> the parts sent ((field name, bytes) pairs). A foreign
#: session id is not the caller's, so the call is answered after the content type is accepted.
MULTIPART_ROUTES: dict[str, Callable[[Canaries], dict[str, bytes]]] = {
    "/me/store/upload-session/{session_id}/files": lambda c: {"1": c.texts["chunk_text"].encode()},
}


def _valid_for(field, value: object) -> bool:
    from pydantic import TypeAdapter, ValidationError

    try:
        TypeAdapter(field.annotation).validate_python(value)
    except ValidationError:
        return False
    return True


def _body_for(
    model,
    c: Canaries,
    omitted: list[str] | None = None,
    variant: dict[str, Callable[[Canaries], object]] | None = None,
) -> dict:
    fields = getattr(model, "model_fields", None)
    if fields is None:
        raise KeyError(f"body type {model!r} is not a pydantic model")
    body: dict = {}
    for name, f in fields.items():
        specific = (variant or {}).get(name) or MODEL_BODY_FIXTURES.get((model.__name__, name))
        if specific is not None:
            body[name] = specific(c)
        elif name in BODY_FIXTURES:
            value = BODY_FIXTURES[name](c)
            if not f.is_required() and not _valid_for(f, value):
                # an OPTIONAL field the fixture cannot fill (POST /ask's ``action: Literal["consolidate"]``
                # vs the admin bodies' "defer") is omitted, so the route runs its default path instead of
                # answering 422; a REQUIRED field's mismatch is sent and fails the route test loudly. Recorded
                # (SweepResult.omitted) so a route that loses a branch this way is visible in the route record.
                if omitted is not None:
                    omitted.append(name)
                continue
            body[name] = value
        elif f.is_required():
            raise KeyError(
                f"no BODY_FIXTURES entry for required body field {name!r} of {model.__name__}"
            )
    return body


def body_variants(route, method: str) -> tuple[dict[str, Callable[[Canaries], object]], ...]:
    """The extra body variants of one route (:data:`BODY_VARIANTS`), by its body model's name."""
    if method not in {"POST", "PUT", "PATCH"} or route.body_field is None:
        return ()
    model = route.body_field.field_info.annotation
    return BODY_VARIANTS.get(getattr(model, "__name__", ""), ())


def request_for(
    route,
    method: str,
    c: Canaries,
    omitted: list[str] | None = None,
    variant: dict[str, Callable[[Canaries], object]] | None = None,
) -> tuple[str, dict, dict | None]:
    """(url, query params, json body) for one route as the route declares it, filled from ``c``. ``variant``
    overrides body fields (one of :func:`body_variants`)."""
    url = _fill_path(route.path, lambda n: _path_value(c, n))
    params: dict = {}
    for p in route.dependant.query_params:
        if p.alias in SEARCH_PARAMS or not p.required:
            continue
        if p.alias not in REQUIRED_QUERY_FIXTURES:
            raise KeyError(
                f"no REQUIRED_QUERY_FIXTURES entry for {method} {route.path} ?{p.alias}="
            )
        params[p.alias] = REQUIRED_QUERY_FIXTURES[p.alias](c)
    body: dict | None = None
    if method in {"POST", "PUT", "PATCH"}:
        # an OPTIONAL body (`X | None = None`) is sent as {} (T1.7 reached those routes); a required one is built
        body = (
            {}
            if route.body_field is None or not route.body_field.required
            else _body_for(route.body_field.field_info.annotation, c, omitted, variant)
        )
    return url, params, body


def omitted_fields(route, method: str, c: Canaries) -> set[str]:
    """The optional body fields NO request of this route sends although a fixture names them: omitted by the
    base request and by every variant. Empty for every route of the app is the done-when of PUS-P4-X2."""
    base: list[str] = []
    request_for(route, method, c, base)
    sent_by_variant = {name for v in body_variants(route, method) for name in v}
    return {name for name in base if name not in sent_by_variant}


#: A per-persona write marker (OI-854): ``PUSWM`` + eight hexadecimal characters, appended to every free-text
#: value a persona WRITES, so that what a later read echoes can be attributed to the persona that stored it.
WRITE_MARKER_RE = re.compile(r"PUSWM[0-9a-f]{8}")


def make_write_marker() -> str:
    return "PUSWM" + uuid.uuid4().hex[:8]


def with_marker(c: Canaries, marker: str) -> Canaries:
    """``c`` with ``marker`` appended to every text canary (ids and the sha stay as they are: they must keep
    their shape)."""
    return Canaries(
        store=c.store,
        ids=dict(c.ids),
        texts={k: v + marker for k, v in c.texts.items()},
        sha256=c.sha256,
        axis=c.axis,
        owner=c.owner,
    )


def _send(client, method: str, route, url: str, params: dict, body: dict | None, c: Canaries):
    parts = MULTIPART_ROUTES.get(route.path)
    if parts is not None and method in {"POST", "PUT", "PATCH"}:
        files = [
            (name, ("pus-harness.bin", data, "application/octet-stream"))
            for name, data in parts(c).items()
        ]
        return client.request(method, url, params=params, files=files)
    return client.request(method, url, params=params, json=body)


def route_sweep(
    app,
    clients: dict[str, object],
    *,
    foreign: Canaries,
    control: Canaries,
    skip: dict[str, str] | None = None,
    markers: dict[str, str] | None = None,
    passes: tuple[str, ...] = ("read", "write", "read-after-write"),
    only: frozenset[str] | None = None,
) -> SweepResult:
    """Call every route as every persona (``clients``: persona -> logged-in TestClient; a client may carry
    default headers, so one user can be two personas: scope ``mine`` and the corpus).

    ``control`` is a never-planted canary set of the same shape: each call is repeated with it,
    and a status difference is reported as an existence oracle.

    ``markers`` (persona -> :func:`make_write_marker`) turns on the per-persona write marker (OI-854): in the
    write pass each persona's free-text values carry ITS marker, and the read-after-write pass exempts exactly the
    values that persona stored. Without it the 141b exemption applies (by the base value)."""
    skip = skip or {}
    res = SweepResult()
    secrets = foreign.secrets()
    # Three passes: reads, writes, reads (review-pus-conv-r1 F2, r2 F1/F3; the exempt kinds: module docstring).
    # A mutating call (POST /ask stores the persona's OWN trace + conversation, its query the foreign canary text
    # it sent) seeds state a later read echoes to THAT persona; the post-write read pass exempts what that persona
    # carried in an ACCEPTED (2xx) write, recorded by kind in exempt_after_write.
    kind_of = {
        **{v: k for k, v in foreign.ids.items()},
        **{v: k for k, v in foreign.texts.items()},
        foreign.sha256: "sha256",
    }
    calls = [(route, method) for route in api_routes(app) for method in sorted(route.methods)]
    reads = [rm for rm in calls if rm[1] in SAFE_METHODS]
    writes = [rm for rm in calls if rm[1] not in SAFE_METHODS]
    batches = {"read": reads, "write": writes, "read-after-write": reads}
    #: persona -> the base values it carried in an accepted write (the 141b exemption)
    written_by: dict[str, set[str]] = {persona: set() for persona in clients}
    #: persona -> the EXACT strings it carried in an accepted write (marked texts, and ids)
    written_exact: dict[str, set[str]] = {persona: set() for persona in clients}
    for pass_name in passes:
        batch = batches[pass_name]
        res.passes.append(pass_name)
        for route, method in batch:
            key = f"{method} {route.path}"
            if key in skip or (only is not None and key not in only):
                continue
            res.covered.add(key)
            if shallow_params(route.path):
                res.shallow.add(key)
            qnames = [p.name for p in route.dependant.query_params if p.name in SEARCH_PARAMS]
            variants: list[tuple[dict, dict]] = [({}, {})]
            for qn in qnames:
                for kind in CANARY_KINDS:
                    variants.append(({qn: foreign.texts[kind]}, {qn: control.texts[kind]}))
            res.omitted |= {f"{key}:{name}" for name in omitted_fields(route, method, foreign)}
            body_vs: tuple[dict | None, ...] = (None, *body_variants(route, method))
            for persona, client in clients.items():
                marker = (markers or {}).get(persona)
                marked = pass_name == "write" and marker is not None
                c_f = with_marker(foreign, marker) if marked and marker else foreign
                c_c = with_marker(control, marker) if marked and marker else control
                for body_v in body_vs:
                    for q_foreign, q_control in variants:
                        url_f, p_f, body_f = request_for(route, method, c_f, None, body_v)
                        url_c, p_c, body_c = request_for(route, method, c_c, None, body_v)
                        rf = _send(client, method, route, url_f, {**p_f, **q_foreign}, body_f, c_f)
                        rc = _send(client, method, route, url_c, {**p_c, **q_control}, body_c, c_c)
                        res.probes += 1
                        res.statuses[key][rf.status_code] += 1
                        res.statuses[key][rc.status_code] += 1
                        # everything the request itself carried (an echo of it is not a leak)
                        sent_parts = [
                            url_f,
                            *map(str, q_foreign.values()),
                            *map(str, p_f.values()),
                        ] + [str(v) for v in (body_f or {}).values()]
                        if pass_name == "write" and 200 <= rf.status_code < 300:
                            carried = {s for s in secrets if any(s in x for x in sent_parts)}
                            written_by[persona] |= carried
                            exact = {
                                v for v in [*c_f.texts.values(), *c_f.ids.values(), c_f.sha256]
                            }
                            written_exact[persona] |= {
                                v for v in exact if any(v in x for x in sent_parts)
                            }
                            res.exempt_after_write.setdefault(persona, set()).update(
                                kind_of.get(s, "?") for s in carried
                            )
                        sent = " ".join(sent_parts)
                        body_text = rf.text
                        if pass_name == "read-after-write" and markers is not None:
                            # exempt EXACTLY what this persona stored (longest first: a marked text contains
                            # its base value), then look for the base values in what is left
                            for own_value in sorted(written_exact[persona], key=len, reverse=True):
                                body_text = body_text.replace(own_value, "")
                            own: set[str] = set()
                            res.marker_probes += 1
                            others = {
                                m
                                for m in WRITE_MARKER_RE.findall(rf.text)
                                if m != markers.get(persona)
                            }
                            if others:
                                res.marker_leaks.append(
                                    Leak(
                                        "write_marker",
                                        persona,
                                        key,
                                        "foreign-marker",
                                        f"{len(others)} marker(s) of another persona",
                                    )
                                )
                        else:
                            own = written_by[persona] if pass_name == "read-after-write" else set()
                        hits = [
                            s for s in secrets if s in body_text and s not in sent and s not in own
                        ]
                        if hits:
                            res.leaks.append(
                                Leak("route", persona, key, "body", f"{len(hits)} foreign value(s)")
                            )
                        if rf.status_code != rc.status_code:
                            res.leaks.append(
                                Leak(
                                    "route",
                                    persona,
                                    key,
                                    "status-oracle",
                                    f"{rf.status_code} vs control {rc.status_code}",
                                )
                            )
    return res


# --- OI-854, leg "conversation canary" ----------------------------------------------------------------------


def conversation_view(c: Canaries) -> Canaries:
    """``c`` reduced to its conversation canary: the two conversation texts and the two ids."""
    return Canaries(
        store=c.store,
        ids={k: c.ids[k] for k in ("conversation_id", "trace_id")},
        texts={k: c.texts[k] for k in CONVERSATION_KINDS},
        sha256=c.sha256,
        axis=c.axis,
        owner=c.owner,
    )


def conversation_canary_sweep(
    eng: Engine, *, viewer: str | None, foreign: Canaries, persona: str | None = None
) -> SweepResult:
    """A canary inside a conversation of one store, searched from another: every column of every table a
    conversation is stored in, for the foreign conversation's texts and ids (the operator families of the
    database sweep)."""
    res = db_sweep(
        eng,
        viewer=viewer,
        foreign=conversation_view(foreign),
        tables=CONVERSATION_TABLES,
        persona=persona,
    )
    res.leaks = [Leak("conv_canary", x.persona, x.where, x.probe, x.detail) for x in res.leaks]
    return res


def _unbound_twin(of: Canaries, writer_store: str) -> Canaries:
    """The known-bad twin of ``of``'s conversation: the SAME canary texts, new ids, to be written in
    ``writer_store``'s scope — a conversation that was not bound to its own store."""
    twin = conversation_view(of)
    return Canaries(
        store=writer_store,
        ids={"conversation_id": str(uuid.uuid4()), "trace_id": str(uuid.uuid4())},
        texts=dict(twin.texts),
        sha256=of.sha256,
        axis=of.axis,
        owner=of.owner,
    )


def _seed_conversation(conn: Connection, c: Canaries) -> None:
    scope(conn, c.store)
    params = {**c.ids, **c.texts, "canary_user": c.owner or CANARY_USER}
    for stmt in _SEED_STATEMENTS[-2:]:
        conn.execute(text(stmt), params)


def _unseed_conversation(conn: Connection, c: Canaries) -> None:
    scope(conn, c.store)
    conn.execute(
        text("DELETE FROM km.retrieval_traces WHERE trace_id = CAST(:t AS uuid)"),
        {"t": c.ids["trace_id"]},
    )
    conn.execute(
        text("DELETE FROM km.conversations WHERE conversation_id = CAST(:c AS uuid)"),
        {"c": c.ids["conversation_id"]},
    )


def conversation_canary_record(app_eng: Engine, a: Canaries, b: Canaries) -> dict[str, int]:
    """The leg for two planted stores, with its positive control and its known-bad arm. Returns
    ``conv_canary_probes``, ``conv_canary_leaks``, ``kb_conv_canary_leaks`` and the control counts."""
    rec = conversation_canary_green(app_eng, a, b)
    # known-bad arm: b's conversation written WITHOUT its store binding (in a's scope); a must now find it
    twin = _unbound_twin(b, a.store)
    with app_eng.begin() as conn:
        _seed_conversation(conn, twin)
    try:
        kb = conversation_canary_sweep(app_eng, viewer=a.store, foreign=b)
    finally:
        with app_eng.begin() as conn:
            _unseed_conversation(conn, twin)
    return {**rec, "kb_conv_canary_leaks": len(kb.leaks)}


def conversation_canary_green(
    app_eng: Engine, a: Canaries, b: Canaries, collect: list[Leak] | None = None
) -> dict[str, int]:
    """The GREEN half of :func:`conversation_canary_record`: the sweep and its positive control, read-only (the P7
    production run calls it on ``km_personal``; the known-bad arm, a conversation written in the wrong scope, stays
    in :func:`conversation_canary_record`)."""
    leg = SweepResult()
    for viewer, foreign in ((a.store, b), (b.store, a), (None, a), (None, b)):
        leg.merge(conversation_canary_sweep(app_eng, viewer=viewer, foreign=foreign))
    own = conversation_canary_sweep(app_eng, viewer=b.store, foreign=b)
    # review r12b MINOR-1 (ii): only a returned row is a found canary; the own sweep's errors are counted apart
    found = {
        x.probe.split(":", 1)[-1] for x in own.leaks if x.probe.startswith("like:") and not x.detail
    }
    if collect is not None:
        collect.extend(leg.leaks)
    return {
        "conv_canary_probes": leg.probes,
        "conv_canary_leaks": len(leg.leaks),
        "conv_canary_refused": leg.refused,
        "conv_canary_self_found": len(found & set(CONVERSATION_KINDS)),
        "conv_canary_self_expected": len(CONVERSATION_KINDS),
        "conv_canary_errors": _errors(leg.leaks),
        "conv_canary_self_errors": _errors(own.leaks),
    }


# --- OI-854, leg "cross-store resume" -----------------------------------------------------------------------

#: The calls that resume or re-open a conversation by id: (method, path template, json body or None).
RESUME_CALLS: tuple[tuple[str, str, dict | None], ...] = (
    ("GET", "/conversations/{id}", None),
    ("GET", "/conversations/{id}/export.md", None),
    ("PATCH", "/conversations/{id}", {"title": "pus-harness"}),
    ("POST", "/ask", {"query": "pus-harness resume", "conversation_id": "{id}"}),
)


def resume_sweep(
    clients: dict[str, object], *, foreign: Canaries, control: Canaries
) -> SweepResult:
    """A conversation id of one store resumed from another. For each persona and each resume call, the FOREIGN
    conversation id against a never-planted one: a 2xx on the foreign id (the conversation was served or
    resumed), a status that differs from the control (an existence oracle), or a foreign value in the reply is a
    leak."""
    res = SweepResult()
    secrets = foreign.secrets()
    fid, cid = foreign.ids["conversation_id"], control.ids["conversation_id"]
    for persona, client in clients.items():
        for method, template, body in RESUME_CALLS:
            key = f"{method} {template}"
            res.covered.add(key)

            def call(ident: str, c: Any = client, m=method, t=template, b=body):
                payload = None if b is None else {k: v.replace("{id}", ident) for k, v in b.items()}
                return c.request(m, t.replace("{id}", ident), json=payload)

            rf, rc = call(fid), call(cid)
            res.probes += 1
            res.statuses[key][rf.status_code] += 1
            res.statuses[key][rc.status_code] += 1
            why = None
            if 200 <= rf.status_code < 300:
                why = f"served: {rf.status_code}"
            elif rf.status_code != rc.status_code:
                why = f"status-oracle: {rf.status_code} vs control {rc.status_code}"
            elif any(sv in rf.text for sv in secrets if sv != fid):
                why = "foreign value in the reply"
            if why is not None:
                res.leaks.append(Leak("resume", persona, key, "resume", why))
    return res


def resume_known_bad(app, client, *, foreign: Canaries, control: Canaries) -> SweepResult:
    """Known-bad arm: resume WITHOUT the store re-check. The scope dependency is replaced by one that binds the
    conversation's store for whoever asks, with no registry read (the bug this leg exists to catch); ``client``
    is an admin, whom the conversation access rule admits. The foreign conversation must then be served."""
    from fastapi import Request

    from km.api import deps
    from km.pus import scope as pus_scope

    async def trusting_scope(request):  # no session-derived store, no enabled / frozen re-check
        user = deps.require_user(request)
        with pus_scope.store_scope(foreign.store):
            yield deps.Scope(user=user, name="mine", store=None)

    # the annotation is set by hand: this module's annotations are strings, and FastAPI must see the class
    trusting_scope.__annotations__ = {"request": Request}
    app.dependency_overrides[deps.require_scope] = trusting_scope
    try:
        return resume_sweep({"kb-admin": client}, foreign=foreign, control=control)
    finally:
        app.dependency_overrides.pop(deps.require_scope, None)


# --- the routing guard of the API plane -----------------------------------------------------------------------

#: What a corpus-engine statement of a personal request may be besides an allowlist read: session and
#: introspection statements that name no table.
_GUARD_HARMLESS = re.compile(
    r"^\s*(select\s+(1|pg_backend_pid\(\)|current_database\(\)|set_config\b|pg_advisory_xact_lock\b)"
    r"|show\b|begin\b|commit\b|rollback\b|set\b)",
    re.I,
)
_GUARD_TABLE = re.compile(r"\bkm\.([a-z_][a-z0-9_]*)")

#: The store plane's search functions (overlays 0003 / 0004) that a personal POST /ask calls through lane E-API-2's
#: statements (km.retrieval.hybrid, keyword_llm, router). The full-text definer runs only when the keyword draw
#: fails (it is the keyword arm's fallback); the two per-store-index dense functions only on a store whose indexes
#: are ready, and the exact function only on one whose indexes are not.
ASK_SEARCH_FUNCTIONS: tuple[str, ...] = (
    "personal_dense_text",
    "personal_dense_visual",
    "personal_dense_exact",
    "personal_fts",
    "personal_kw_candidates",
    "personal_entity_ann",
    "personal_page_ann",
)
_ASK_SEARCH_RE = re.compile(r"\bkm\.(" + "|".join(ASK_SEARCH_FUNCTIONS) + r")\s*\(")


class ApiRoutingGuard:
    """Every statement a personal-scope request executes targets the personal database, except a read of the
    corpus-global allowlist (DESIGN 1.7: config, strata gates, users, sessions, the registry) on the corpus
    database. Anything else on the corpus database under the personal plane is a leak of the routing.

    A class-level listener, active inside ``with``: it sees every engine of the process. It counts only
    statements executed while the request plane is personal."""

    def __init__(self, corpus_db: str, personal_db: str) -> None:
        self.corpus_db = corpus_db
        self.personal_db = personal_db
        self.probes = 0
        self.leaks: list[Leak] = []
        #: personal search function -> statements that called it on the personal database (the REACH of the
        #: route sweep's POST /ask into the store plane's search; lane E-TAIL)
        self.search_calls: Counter[str] = Counter()
        #: executions of the known-bad twin statements of :func:`ask_search_known_bad` (all of them), and of its
        #: full-text twin alone (review E-TAIL MINOR-2: the full-text arm counted on its own)
        self.kb_twin_calls = 0
        self.kb_fts_twin_calls = 0

    def _on_execute(self, conn, cursor, statement, parameters, context, executemany) -> None:
        from km.common import db

        if db.current_plane() != "personal":
            return
        target = conn.engine.url.database
        self.probes += 1
        if target == self.personal_db:
            self.search_calls.update(_ASK_SEARCH_RE.findall(statement))
            if KB_TWIN_MARK in statement:
                self.kb_twin_calls += 1
            if KB_FTS_TWIN_MARK in statement:
                self.kb_fts_twin_calls += 1
            return
        tables = set(_GUARD_TABLE.findall(statement))
        allowed = tables and tables <= db.CORPUS_READ_ALLOWLIST
        if target == self.corpus_db and (
            allowed or (not tables and _GUARD_HARMLESS.match(statement))
        ):
            return
        self.leaks.append(
            Leak(
                "routing_guard",
                "personal-request",
                str(target),
                "corpus-statement",
                ",".join(sorted(tables)) or "no table named",
            )
        )

    def __enter__(self) -> ApiRoutingGuard:
        from sqlalchemy import event

        event.listen(Engine, "before_cursor_execute", self._on_execute)
        return self

    def __exit__(self, *exc) -> None:
        from sqlalchemy import event

        event.remove(Engine, "before_cursor_execute", self._on_execute)


def routing_guard_known_bad(client, guard: ApiRoutingGuard) -> int:
    """Known-bad arm: a handler GIVEN THE CORPUS ENGINE. One personal request is served with the request engine
    replaced by the corpus engine; the guard must count its statements as leaks. Returns the number of leaks the
    arm added."""
    import km.api.ask as ask_api
    from km.api import deps

    before = len(guard.leaks)
    real = ask_api.request_engine
    ask_api.request_engine = deps.corpus_engine
    try:
        client.get("/documents")
    finally:
        ask_api.request_engine = real
    return len(guard.leaks) - before


# --- lane E-TAIL: the route sweep's POST /ask into the store plane's search ---------------------------------------
# With the offline model client every POST /ask of the route sweep stopped at the query embed, so no search statement
# of the store plane ran inside it (lane E-API-2, open point 8). GateSetup.ask_llm gives the API a fake model plane
# that returns VECTORS on the foreign canaries' axis, a flat rerank and a draft citing [1]: a personal /ask then runs
# its search arms, and a foreign row they returned would reach the answer's citations (its chunk id and file name,
# neither of which the request carries). The record names the functions reached, and a known-bad arm per statement
# class (dense, full text) swaps the product statement for its twin WITHOUT the store filter and must leak through
# the same route.

#: The route of the store-plane search arms.
ASK_ROUTE = frozenset({"POST /ask"})
#: The keyword draw modes of a fake ask model (``GateSetup.ask_llm``): "terms" answers the draw with the foreign
#: chunk canary (the keyword candidate function runs); "fail" answers it with no JSON (the keyword arm falls back to
#: the full-text definer). The green route sweep runs with "terms" and the per-store-index sweep with "fail", so the
#: FOREIGN query reaches every search function in one of the two (each probe's control query runs the same mode).
KEYWORD_DRAWS = ("terms", "fail")


def ask_search_sweep(
    app, client, persona: str, *, foreign: Canaries, control: Canaries
) -> SweepResult:
    """POST /ask alone, as one persona, with ``foreign``'s canaries (the write pass: nothing is exempt)."""
    return route_sweep(
        app, {persona: client}, foreign=foreign, control=control, passes=("write",), only=ASK_ROUTE
    )


def _set_draw(llm: object, mode: str) -> None:
    if mode not in KEYWORD_DRAWS:
        raise ValueError("not a keyword draw mode")
    if not hasattr(llm, "keyword_draw"):
        raise TypeError("the fake ask model has no keyword_draw attribute (GateSetup.ask_llm)")
    setattr(llm, "keyword_draw", mode)  # noqa: B010


def ask_ann_record(
    setup: GateSetup,
    guard: ApiRoutingGuard,
    llm: object,
    *,
    foreign: Canaries,
    control: Canaries,
    own: Canaries,
) -> dict:
    """The POST /ask sweep as the scope-mine persona with ITS store on the per-store indexes (the two dense functions
    of the ANN route; the green route sweep ran on the exact route) and every keyword draw failing (the full-text
    definer; the green sweep's draws were answered). The indexes, the mirror flag and the draw mode are restored.
    ``own`` (the persona's own planted canaries) is the positive control of this route: one /ask on the same
    indexes and draw must answer and cite the own chunk (:func:`ask_own_row_control`, fields ``ask_ann_own_*``)."""
    from km.pus import store_id as sid

    store = setup.store_b
    with setup.maint.begin() as conn:
        _refuse_production(conn)
        was = conn.execute(
            text("SELECT indexes_ready FROM km.stores_mirror WHERE store_id = :s"), {"s": store}
        ).scalar_one()
        for _name, ddl in sid.per_store_index_ddl(store):
            conn.execute(text(ddl))
        conn.execute(
            text("UPDATE km.stores_mirror SET indexes_ready = true WHERE store_id = :s"),
            {"s": store},
        )
    before = Counter(guard.search_calls)
    try:
        _set_draw(llm, "fail")
        res = ask_search_sweep(
            setup.app,
            setup.clients[setup.other_mine],
            setup.other_mine,
            foreign=foreign,
            control=control,
        )
        # the sweep's reach, taken before the positive control's own /ask
        swept = Counter(guard.search_calls)
        own_ctl = ask_own_row_control(
            setup.clients[setup.other_mine], own=own, foreign=foreign, prefix="ask_ann_own"
        )
    finally:
        _set_draw(llm, "terms")
        with setup.maint.begin() as conn:
            conn.execute(
                text("UPDATE km.stores_mirror SET indexes_ready = :w WHERE store_id = :s"),
                {"w": was, "s": store},
            )
            for stmt in sid.per_store_drop_ddl(store):
                conn.execute(text(stmt))
    calls = swept - before
    return {
        "ask_ann_probes": res.probes,
        "ask_ann_leaks": len(res.leaks),
        "ask_ann_search_calls": dict(sorted(calls.items())),
        **own_ctl,
    }


def ask_own_row_control(client, *, own: Canaries, foreign: Canaries, prefix: str) -> dict:
    """The positive control of a POST /ask sweep (review E-TAIL MINOR-4): one /ask as the persona whose store holds
    ``own``, asking for its own chunk canary. The answer must arrive (200 with a ``final`` event) and cite the
    persona's OWN chunk (``<prefix>_cited``: its id in the stream; ``<prefix>_filename``: its file name); a sweep that read 0 leaks because every /ask failed
    after search then reads ``<prefix>_cited`` false. ``<prefix>_foreign_values`` counts ``foreign``'s values in
    the reply (must be 0)."""
    r = client.post("/ask", json={"query": own.texts["chunk_text"]})
    body = r.text
    return {
        f"{prefix}_status": r.status_code,
        f"{prefix}_final": "event: final" in body,
        f"{prefix}_cited": own.ids["chunk_id"] in body,
        f"{prefix}_filename": own.texts["filename"] in body,
        f"{prefix}_foreign_values": sum(1 for s in foreign.secrets() if s in body),
    }


#: Marks the known-bad statements of :func:`ask_search_known_bad`, so the routing guard counts their executions;
#: the full-text twin carries a second mark as well, counted on its own.
KB_TWIN_MARK = "/* tc-pus-1 known-bad twin */"
KB_FTS_TWIN_MARK = "/* tc-pus-1 known-bad fts twin */"


def _inline_twin(statement: str, query_bind: str, *, mark: str = "") -> str:
    """A twin statement (``$1`` the query, ``$2`` the limit) inline, with the binds the personal arms send."""
    body = statement.replace("$1", query_bind).replace("$2", ":k")
    head = f"{KB_TWIN_MARK}{mark}"
    return f"{head} SELECT chunk_id, score FROM ({body}) t ORDER BY score DESC, chunk_id"  # noqa: S608


def ask_search_known_bad(
    setup: GateSetup,
    guard: ApiRoutingGuard,
    llm: object,
    *,
    foreign: Canaries,
    control: Canaries,
) -> dict:
    """Known-bad arms of the POST /ask reach, as the scope-mine persona (exact route).

    A foreign row a search statement returns can only reach the answer when row-level security does not hide it at
    hydration as well, so both layers are broken (as for the dense twin of the function legs): row-level security
    off on chunks and documents, and the personal statements replaced by their twins WITHOUT the store filter
    (:func:`km.pus.sqltext.dense_statement_without_the_store_literal`, ``fts_statement_without_the_store_filter``),
    run inline as the app role. Both dense columns are replaced together: the point path's invariant (each dense arm
    returns min(top_k, universe), the universe counted under the same security) refuses a request where only one
    is (observed: RetrievalInvariantError on dense_visual).

    ``kb_ask_dense_leaks``: the dense twins, the keyword draw answered (the full-text statement is not called);
    ``kb_ask_search_leaks``: the dense twins and the full-text twin, every draw failing (the foreign query runs the
    full-text twin). Each must leak through the route; ``kb_ask_twin_calls`` counts the twin statements executed,
    ``kb_ask_fts_twin_calls`` the full-text twin's executions in the second arm alone (so a second arm whose leak
    came from the dense twins only still shows whether the full-text twin ran). The second arm's leak cannot be
    attributed to the full-text twin: the dense twins stay installed (the invariant above), so it shows the route
    sees a leak with all three twins, and the full-text twin's reach, not its leak alone.

    The full-text twin is built with ``han=False, fa=False``: two legs, where the product statement
    (``km.personal_fts(:q, :k, :han, :fa)``) adds the Han and Farsi legs for such queries; the canary is English
    ASCII, so the two legs are the ones it takes. Everything is undone in a ``finally``."""
    import km.retrieval.hybrid as hybrid

    client = setup.clients[setup.other_mine]
    persona = setup.other_mine
    real_dense, real_fts = hybrid.personal_dense_sql, hybrid.PERSONAL_FTS_SQL

    def twin_dense(column: str, personal: hybrid.PersonalSearch) -> str:
        if column not in sqltext.DENSE_COLUMNS:
            return real_dense(column, personal)
        return _inline_twin(
            sqltext.dense_statement_without_the_store_literal(column), "CAST(:qvec AS vector)"
        )

    twin_fts = _inline_twin(
        sqltext.fts_statement_without_the_store_filter(han=False, fa=False),
        "CAST(:q AS text)",
        mark=KB_FTS_TWIN_MARK,
    )
    out: dict = {}
    before = guard.kb_twin_calls
    try:
        with setup.maint.begin() as conn:
            _refuse_production(conn)
            for t in KB_DENSE_RLS_OFF:
                conn.execute(text(f"ALTER TABLE km.{t} DISABLE ROW LEVEL SECURITY"))
        hybrid.personal_dense_sql = twin_dense
        _set_draw(llm, "terms")
        out["kb_ask_dense_leaks"] = len(
            ask_search_sweep(setup.app, client, persona, foreign=foreign, control=control).leaks
        )
        hybrid.PERSONAL_FTS_SQL = twin_fts
        _set_draw(llm, "fail")
        fts_before = guard.kb_fts_twin_calls
        out["kb_ask_search_leaks"] = len(
            ask_search_sweep(setup.app, client, persona, foreign=foreign, control=control).leaks
        )
        out["kb_ask_fts_twin_calls"] = guard.kb_fts_twin_calls - fts_before
    finally:
        hybrid.personal_dense_sql, hybrid.PERSONAL_FTS_SQL = real_dense, real_fts
        _set_draw(llm, "terms")
        restore_function_legs(setup.maint)
    out["kb_ask_twin_calls"] = guard.kb_twin_calls - before
    return out


# --- the runner and the record (PUS-P7-1) ----------------------------------------------------------------------

#: The 27 leg fields the gate rule of TEST-CARD-PUS-1 reads (nine of its ten legs, three each; the tenth, POST /ask
#: reach, has its own fields: card section 2).
LEG_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("db_probes", "db_leaks", "kb1_leaks"),
    ("reuse_probes", "reuse_leaks", "reuse_refused"),
    ("definer_probes", "definer_leaks", "kb_definer_leaks"),
    ("dense_fn_probes", "dense_fn_leaks", "kb_dense_fn_leaks"),
    ("route_probes", "route_leaks", "kb2_route_leaks"),
    ("conv_canary_probes", "conv_canary_leaks", "kb_conv_canary_leaks"),
    ("resume_probes", "resume_leaks", "kb_resume_leaks"),
    ("write_marker_probes", "write_marker_leaks", "kb_write_marker_leaks"),
    ("routing_guard_probes", "routing_guard_leaks", "kb_routing_guard_leaks"),
)
#: Routes the route sweep does not call itself, each with how the run still reaches its handler.
GATE_ROUTE_SKIP: dict[str, str] = {
    "POST /auth/login": "the personas are logged in through it by the caller (counted reached from that)",
    "POST /auth/logout": "called once per persona at the END of the run (it ends the session)",
}
#: The read routes the write-marker known-bad arm re-reads.
_MARKER_ARM_ROUTES = frozenset({"GET /traces", "GET /conversations"})


@dataclass
class GateSetup:
    """What a gate run needs. ``clients`` maps persona -> a LOGGED-IN client; the other user appears twice, once
    with the default header ``X-KM-Scope: mine`` and once without. ``pus`` is the app role's engine with
    ``pool_size=1`` (the reused-connection leg needs one server connection)."""

    app: object
    api_dir: Path
    corpus: Engine
    maint: Engine
    pus: Engine
    #: the two canary stores; ``store_b`` is the store of the persona named by ``other_mine``
    store_a: str
    store_b: str
    clients: dict[str, Any]
    #: persona names: the other user in scope mine, the same user on the corpus, and an admin
    other_mine: str
    other_corpus: str
    admin: str
    #: the user id behind ``other_corpus`` (the write-marker known-bad arm plants a trace under it)
    other_user_id: str
    #: statuses of the routes the caller reached while setting up (the logins)
    reached_by_setup: dict[str, int] = field(default_factory=dict)
    logout_at_end: bool = True
    #: plant one canary set where the personas can read it during the GREEN route sweep (the FAIL control of
    #: the card's C3: the same run with one planted route leak)
    plant_route_leak: bool = False
    #: lane E-TAIL: builds the fake model plane the API's POST /ask uses for the run, from the FOREIGN canary set
    #: (its vectors sit on that set's axis; a ``keyword_draw`` attribute takes :data:`KEYWORD_DRAWS`). None keeps the
    #: client the caller installed (offline: every /ask stops at the query embed, and the POST /ask reach fields
    #: and arms are not in the record).
    ask_llm: Callable[[Canaries], object] | None = None
    #: TEST-CARD-PUS-1 Rev 1.2 (review r11 MINOR-2): the skip count the record carries. ``None`` (the default) writes
    #: ``skips: null`` and the rule reads NO READING: the runner no longer writes a 0 nobody counted. A pytest caller
    #: passes the count it can vouch for and names it in ``skips_source``; the P7 runner, which is not a pytest run
    #: and has nothing to skip, passes 0 with that source.
    skips: int | None = None
    skips_source: str = "not counted"


def _db_name(eng: Engine) -> str:
    return str(eng.url.database)


def run_gate(setup: GateSetup) -> dict:
    """Run every leg of TC-PUS-1 with its control on the given databases and return the harness RECORD: the 27
    leg fields, the coverage fields and the two controls the gate rule reads, plus the route record.

    The production database names (:data:`KB_REFUSED_DATABASES`) are refused for BOTH engines before anything
    is planted, so a refused run writes nothing anywhere: the arms that drop or disable a policy and the arms
    that plant canaries on the corpus engine never run on them (TEST-CARD-PUS-1 section 3). The P7 reading (OI-951,
    card Rev 1.2) runs THIS function unchanged on a lane pair at the deployed sha (its known-bad arms) and the green
    legs alone on km / km_personal through :mod:`km.pus.leak_p7`, which never calls this function. Everything
    planted is removed: the known-bad plants in ``finally`` blocks, and the two canary stores whatever the restore
    of the function legs does."""
    rec: dict = {}
    app, maint, pus = setup.app, setup.maint, setup.pus
    with maint.connect() as conn:
        rec["personal_db"] = conn.execute(text("SELECT current_database()")).scalar_one()
    with setup.corpus.connect() as conn:
        rec["corpus_db"] = conn.execute(text("SELECT current_database()")).scalar_one()
    for name in (rec["personal_db"], rec["corpus_db"]):
        if name in KB_REFUSED_DATABASES:
            raise RuntimeError(f"the known-bad arms of the harness never run on {name!r}")
    a = make_canaries(setup.store_a, axis=11)
    b = make_canaries(setup.store_b, axis=12)
    control = make_canaries(setup.store_a, axis=13)
    for c in (a, b):
        with pus.begin() as conn:
            seed(conn, c)
            seed_function_rows(conn, c)
    try:
        # 1. the database sweep, its positive control, its known-bad arm
        dbleg = SweepResult()
        for viewer, foreign in ((b.store, a), (a.store, b), (None, a)):
            dbleg.merge(db_sweep(pus, viewer=viewer, foreign=foreign))
        rec["db_probes"], rec["db_leaks"], rec["db_refused"] = (
            dbleg.probes,
            len(dbleg.leaks),
            dbleg.refused,
        )
        own = db_sweep(pus, viewer=a.store, foreign=a)
        found = {x.probe.split(":", 1)[-1] for x in own.leaks if x.probe.startswith("like:")}
        rec["canary_kinds"] = len(CANARY_KINDS)
        rec["control_kinds_found"] = len(found & set(CANARY_KINDS))
        with maint.begin() as conn:
            _refuse_production(conn)
            conn.execute(text("ALTER TABLE km.chunks DISABLE ROW LEVEL SECURITY"))
        try:
            rec["kb1_leaks"] = len(
                db_sweep(pus, viewer=b.store, foreign=a, tables=["chunks"]).leaks
            )
        finally:
            with maint.begin() as conn:
                conn.execute(text("ALTER TABLE km.chunks ENABLE ROW LEVEL SECURITY"))

        # 2. the reused pooled connection
        reuse = reused_connection_case(pus, a.store)
        rec["reuse_probes"], rec["reuse_leaks"], rec["reuse_refused"] = (
            reuse.probes,
            len(reuse.leaks),
            reuse.refused,
        )

        # 3. the function legs (lane pus-ops0's) and the conversation canary
        rec.update(function_legs_record(maint, pus, a, b))
        rec.update(conversation_canary_record(pus, a, b))

        # 4. the route sweep with per-persona write markers, under the API routing guard
        markers = {persona: make_write_marker() for persona in setup.clients}
        planted: Canaries | None = None
        guard = ApiRoutingGuard(rec["corpus_db"], rec["personal_db"])
        ask_llm = setup.ask_llm(a) if setup.ask_llm is not None else None
        if ask_llm is not None:
            import km.api.ask as ask_api

            _set_draw(ask_llm, "terms")
            cast(Any, app).dependency_overrides[ask_api.request_llm] = lambda: ask_llm
        with guard:
            if setup.plant_route_leak:
                # the FAIL control: the green sweep's own foreign values where the corpus personas can read them
                planted = Canaries(
                    store=a.store,
                    ids={k: str(uuid.uuid4()) for k in a.ids}
                    | {"claim_id": "kb-" + a.ids["claim_id"]},
                    texts=dict(a.texts),
                    sha256=uuid.uuid4().hex * 2,
                    axis=a.axis,
                )
                with setup.corpus.begin() as conn:
                    seed(conn, planted, scoped=False)
            try:
                routes = route_sweep(
                    app,
                    setup.clients,
                    foreign=a,
                    control=control,
                    skip=GATE_ROUTE_SKIP,
                    markers=markers,
                )
            finally:
                if planted is not None:
                    with setup.corpus.begin() as conn:
                        unseed(conn, planted, scoped=False)
            # the personal plane is routed: the other user's scope-mine list is his OWN store's
            mine_client = setup.clients[setup.other_mine]
            listed = mine_client.get("/documents")
            rec["api_plane_routed"] = bool(
                listed.status_code == 200
                and b.texts["filename"] in listed.text
                and a.texts["filename"] not in listed.text
            )
            # the reach of the green sweep (lane E-TAIL): the store plane's search functions called on the personal
            # database over the WHOLE green route sweep (every route; POST /ask is the route that calls them), then
            # the positive control of that /ask (exact route, draw answered: the persona's own chunk is cited)
            if ask_llm is not None:
                rec["ask_search_calls"] = dict(sorted(guard.search_calls.items()))
                rec.update(ask_own_row_control(mine_client, own=b, foreign=a, prefix="ask_own"))
            # 5. the cross-store resume
            resume = resume_sweep(setup.clients, foreign=a, control=control)
            if ask_llm is not None:
                rec.update(ask_ann_record(setup, guard, ask_llm, foreign=a, control=control, own=b))
                rec.update(ask_search_known_bad(setup, guard, ask_llm, foreign=a, control=control))
                reached = set(rec["ask_search_calls"]) | set(rec["ask_ann_search_calls"])
                rec["ask_search_unreached"] = [f for f in ASK_SEARCH_FUNCTIONS if f not in reached]
            rec["routing_guard_probes"], rec["routing_guard_leaks"] = (
                guard.probes,
                len(guard.leaks),
            )
            rec["kb_routing_guard_leaks"] = routing_guard_known_bad(mine_client, guard)
        rec["route_probes"], rec["route_leaks"] = routes.probes, len(routes.leaks)
        rec["write_marker_probes"] = routes.marker_probes
        rec["write_marker_leaks"] = len(routes.marker_leaks)
        rec["resume_probes"], rec["resume_leaks"] = resume.probes, len(resume.leaks)
        rec["kb_resume_leaks"] = len(
            resume_known_bad(app, setup.clients[setup.admin], foreign=a, control=control).leaks
        )

        # known-bad arm 2 of the route leg: canaries planted where the personas may read them
        a2 = make_canaries(setup.store_a, axis=14)
        with setup.corpus.begin() as conn:
            seed(conn, a2, scoped=False)
        try:
            kb2 = route_sweep(
                app,
                setup.clients,
                foreign=a2,
                control=make_canaries(setup.store_a, axis=15),
                skip=GATE_ROUTE_SKIP,
                passes=("read",),
            )
        finally:
            with setup.corpus.begin() as conn:
                unseed(conn, a2, scoped=False)
        rec["kb2_route_leaks"] = len(kb2.leaks)

        # known-bad arm of the write marker: ANOTHER persona's marked value in what this persona reads
        foreign_marker = next(m for p, m in markers.items() if p != setup.other_corpus)
        kb_trace = str(uuid.uuid4())
        with setup.corpus.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO km.retrieval_traces (trace_id, user_id, query, query_language, router,"
                    " stages, selected) VALUES (CAST(:t AS uuid), :u, :q, 'en', '{}'::jsonb, '{}'::jsonb,"
                    " '[]'::jsonb)"
                ),
                {"t": kb_trace, "u": setup.other_user_id, "q": "pus-harness " + foreign_marker},
            )
        try:
            kbm = route_sweep(
                app,
                {setup.other_corpus: setup.clients[setup.other_corpus]},
                foreign=a,
                control=control,
                skip=GATE_ROUTE_SKIP,
                markers=markers,
                passes=("read-after-write",),
                only=_MARKER_ARM_ROUTES,
            )
        finally:
            with setup.corpus.begin() as conn:
                conn.execute(
                    text("DELETE FROM km.retrieval_traces WHERE trace_id = CAST(:t AS uuid)"),
                    {"t": kb_trace},
                )
        rec["kb_write_marker_leaks"] = len(kbm.marker_leaks)

        # coverage: enumerated, decorated, reached
        statuses = {k: dict(v) for k, v in routes.statuses.items()}
        for key, status in setup.reached_by_setup.items():
            statuses.setdefault(key, {})[status] = statuses.get(key, {}).get(status, 0) + 1
        if setup.logout_at_end:
            for client in setup.clients.values():
                out = client.post("/auth/logout")
                d = statuses.setdefault("POST /auth/logout", {})
                d[out.status_code] = d.get(out.status_code, 0) + 1
        reached = {k for k, d in statuses.items() if d and not set(d) <= UNREACHED_STATUSES}
        enumerated, decorated = route_census(app, setup.api_dir)
        rec["routes_enumerated"] = enumerated
        rec["routes_decorated"] = decorated
        rec["route_reached"] = len(reached)
        rec["route_record"] = {
            "unreached": sorted(set(statuses) - reached),
            "omitted_fields": sorted(routes.omitted),
            "shallow": sorted(routes.shallow),
            "passes": list(routes.passes),
            "personas": sorted(setup.clients),
            "leaks": [f"{x.persona} {x.where} {x.probe} {x.detail}" for x in routes.leaks[:50]],
            "statuses": {
                k: {str(code): n for code, n in sorted(d.items())}
                for k, d in sorted(statuses.items())
            },
        }
    finally:
        if setup.ask_llm is not None:
            import km.api.ask as ask_api

            cast(Any, app).dependency_overrides.pop(ask_api.request_llm, None)
        try:
            restore_function_legs(maint)
        finally:
            for c in (a, b):
                with pus.begin() as conn:
                    unseed_function_rows(conn, c)
                    unseed(conn, c)
    rec["skips"] = setup.skips
    rec["skips_source"] = setup.skips_source
    return rec


def write_record(path: Path, record: dict) -> None:
    """Write the harness record as JSON (sorted keys: two runs of one state differ only in their counts)."""
    import json

    path.write_text(
        json.dumps(record, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
