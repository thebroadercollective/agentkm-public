"""TC-PUS-1 at P7 (OI-951; TEST-CARD-PUS-1 Rev 1.2 section 3): the leak test on the owner's real store.

The P7 reading is two records of ONE deployed sha, read together by the card's rule (``gate_verdict_p7``):

* the LANE record: :func:`km.pus.leak_harness.run_gate`, UNCHANGED, on a lane pair at the deployed sha (with the
  worker sweep's record). It carries every known-bad arm: the arms that disable a policy, commit a leaking
  function, build per-store indexes or plant canaries on the corpus database run there and only there;
* the PRODUCTION record, this module: the GREEN legs alone on ``km`` / ``km_personal``, against two canary stores
  the run registers and removes, with the owner's real store as a VIEWER only (its content is never planted into,
  never read into the record: every probe under his scope is a ``count(*)`` of rows carrying a canary token).

This module never calls ``run_gate``, ``function_legs_record``, ``conversation_canary_record``, any ``*_known_bad``
function, ``ask_ann_record`` or ``restore_function_legs``, and it holds no owner-role (maint) engine: the personal
side is the API's app role, so row-level security itself confines every canary write to a canary store. A test pins
this (tests/unit/pus/test_leak_p7.py).

EVERY PRODUCTION WRITE IS GUARDED. :class:`ProductionWriteGuard` is a default-deny ``before_cursor_execute``
listener on the two production engines for the whole run: a statement that writes (DML, DDL, a sequence call, or an
unrecognised statement) runs only when it is on :data:`HARNESS_WRITES` for the harness step that is running, or, for
a statement the APP executes inside a request, on :data:`CORPUS_REQUEST_WRITES` / :data:`PERSONAL_REQUEST_WRITES`
(the personal ones only while the request's store is a canary store). Anything else is refused BEFORE it executes
(:class:`ProductionWriteRefused`), counted, and makes the reading NO READING. Every allowed write is counted in the
record's write ledger.

What the run writes to production, all of it keyed by ids this run minted (``pusp7-<role>-<tag>`` users, two fresh
generated store ids), and how it is undone (:func:`teardown`, always, in a ``finally``):

* ``km``: 4 rows in ``km.users`` (random 32-byte passwords, never written anywhere; an ``admin`` among them), 2 rows
  in ``km.stores`` (the canary stores, owned by two of those users), ``km.sessions`` rows from their logins (and the
  expired-session sweep every login runs), ``km.audit_log`` rows the API writes for their requests. Undone: the
  sessions, the two registry rows and the four users are deleted by id. ``km.audit_log`` rows in ``km`` are KEPT
  (an audit row is never deleted; they name only canary actors and ids) and counted in ``p7_audit_rows_retained``.
* ``km_personal``: 2 rows in ``km.stores_mirror``; the canary rows of :data:`P7_SEED_STATEMENTS` in each canary store
  (documents, chunks, entities, attributes, pages, claims, a conversation and its trace; NO tension: a tension row is
  never deleted, INV.03), the vectors of the function legs (an UPDATE of the planted chunk and page) and the
  function-leg entity; what the API writes for a canary persona's POST /ask in its own canary store (a trace, a
  conversation, an answer). Undone: every row of the two canary stores, by store id, as the app role scoped to that
  store (row-level security confines the delete to it), the mirror rows last.
* Then :func:`residue` counts, read-only, every table that could hold a canary row (by store id and by user id); the
  rule reads NO READING unless every count is 0.

A run that is interrupted still tears down: one signal handler holds SIGINT / SIGTERM / SIGHUP for the whole run (an
exception while canary rows are written and read, ignored from the start of the teardown), every ``BaseException``
is caught into ``p7_aborted``. SIGKILL cannot be caught: the in-flight file written before the first write and
:func:`cleanup` cover it.

What the run never does on production: DDL of any kind, ``ALTER TABLE``, a known-bad arm, the write pass of the route
sweep (every mutating route but POST /ask as the scope-mine persona), a corpus plant, a per-store index build, a
job, a tension row, a delete of any row this run did not mint (except the expired-session sweep every login runs,
product behaviour), a write under the owner's store scope (every probe there is READ ONLY; the rehearsal's planted
twin inside its stand-in store is the one exception, rehearsal only).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import signal
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Protocol

from sqlalchemy import Connection, Engine, text

from km.pus import leak_harness as h
from km.pus import store_id as sid

#: The production database names. A production run refuses any other pair; a rehearsal refuses these.
PRODUCTION_DBS: Final = ("km", "km_personal")
#: how long the run waits for the API's own ask threads (``km-ask*``, daemon threads that may still write a turn)
#: before the teardown; a thread still alive after it is a teardown error (NO READING)
ASK_THREAD_WAIT_S: Final = 60.0
#: Every user id this module mints starts with it; a run refuses to start while any such user exists.
CANARY_USER_PREFIX: Final = "pusp7-"
#: The EXACT form of a user id this module mints (re-review MINOR-1): nothing else is ever deleted as a canary.
CANARY_USER_RE: Final = re.compile(r"pusp7-(owner-a|other|nonstore|admin)-([0-9a-f]{6,32})")


def canary_tag(user_id: str) -> str | None:
    """The run tag of a user id this module minted, or None (``fullmatch``)."""
    m = CANARY_USER_RE.fullmatch(user_id)
    return m.group(2) if m else None


#: The four canary users: the foreign store's owner (never a sweeping persona), the other user (owner of the second
#: canary store; swept in scope ``mine`` and on the corpus), a user without a store, an admin without a store.
CANARY_ROLES: Final[dict[str, str]] = {
    "owner-a": "user",
    "other": "user",
    "nonstore": "user",
    "admin": "admin",
}
#: The personas of the production route sweep (persona -> canary user role key, default header).
PERSONAS: Final[dict[str, tuple[str, dict[str, str]]]] = {
    "other-mine": ("other", {"X-KM-Scope": "mine"}),
    "other-corpus": ("other", {}),
    "nonstore": ("nonstore", {}),
    "admin": ("admin", {}),
}
#: Canary kinds that are NOT planted on production (they stay in the canary set so every route and search
#: parameter still gets a value; their probes simply find nothing). The tension canary: a tension row is never
#: deleted (INV.03), so production gets none; the lane record carries the tension canary.
P7_UNPLANTED_KINDS: Final = ("tension_rationale",)
#: The seed statements of :func:`km.pus.leak_harness.seed` minus the tension row.
P7_SEED_STATEMENTS: Final = tuple(s for s in h._SEED_STATEMENTS if "km.tensions" not in s)


class ProductionWriteRefused(RuntimeError):
    """A statement that writes to a production database outside what the P7 card allows (refused BEFORE it ran)."""


class P7Refused(RuntimeError):
    """A P7 run refused before its first write: wrong database names, an unknown owner store, residue of an earlier
    run, a canary id already taken."""


# --- what may be written --------------------------------------------------------------------------------------

#: Store-scoped tables of the personal teardown, children first (the canary stores' rows, by store id). No
#: ``tensions``: none is planted, and one the API wrote would be residue for a human (INV.03), never deleted here.
PERSONAL_TEARDOWN_TABLES: Final = (
    "saved_answers",
    "conversation_sources",
    "answer_verifications",
    "answers",
    "retrieval_traces",
    "conversations",
    "personal_folder_files",
    "personal_upload_session_files",
    "personal_upload_sessions",
    "personal_folders",
    "review_items",
    # NOT audit_log: the personal plane may not write one (not on PERSONAL_REQUEST_WRITES), so a canary store has
    # none; one would be residue (review r12 MINOR-5: the product's own purge deletes a store's audit rows)
    "jobs",
    "doc_flags",
    # the degradation markers a canary request may record (PERSONAL_REQUEST_WRITES): removed with their store
    "degradations",
    "claims",
    "page_revisions",
    "pages",
    "entity_aliases",
    "entities",
    "attributes",
    "chunk_kw_tv",
    "chunks",
    "doc_links",
    "documents",
)

#: The rows of a planted twin, children first: (table, id column, id kind of the twin's canary set).
PLANTED_TWIN_ROWS: Final = (
    ("retrieval_traces", "trace_id", "trace_id"),
    ("conversations", "conversation_id", "conversation_id"),
    ("claims", "claim_id", "claim_id"),
    ("pages", "page_id", "page_id"),
    ("chunk_kw_tv", "chunk_id", "chunk_id"),
    ("chunks", "chunk_id", "chunk_id"),
    ("attributes", "attribute_id", "attribute_id"),
    ("entities", "entity_id", "entity_id"),
    ("documents", "doc_id", "doc_id"),
)
#: harness step -> the (plane, verb, table) writes it may make. Nothing else, in that step.
HARNESS_WRITES: Final[dict[str, frozenset[tuple[str, str, str]]]] = {
    "register": frozenset(
        {
            ("corpus", "INSERT", "users"),
            ("corpus", "INSERT", "stores"),
            ("personal", "INSERT", "stores_mirror"),
        }
    ),
    "seed": frozenset(
        {
            ("personal", "INSERT", t)
            for t in ("documents", "chunks", "entities", "attributes", "pages", "claims")
        }
        | {("personal", "INSERT", "conversations"), ("personal", "INSERT", "retrieval_traces")}
        | {("personal", "UPDATE", "chunks"), ("personal", "UPDATE", "pages")}
    ),
    # the reused-connection leg's unscoped INSERT: it must be REFUSED by the database (the leg counts the refusal),
    # and is rolled back if it is not
    "reuse-probe": frozenset({("personal", "INSERT", "documents")}),
    "teardown-personal": frozenset(
        {("personal", "UPDATE", "retrieval_traces"), ("personal", "DELETE", "stores_mirror")}
        | {("personal", "DELETE", t) for t in PERSONAL_TEARDOWN_TABLES}
    ),
    # the rehearsal's planted twin inside the stand-in owner store (rehearsal only; P7Context.plant_leak)
    "teardown-planted": frozenset(
        {("personal", "DELETE", t) for t, _col, _kind in PLANTED_TWIN_ROWS}
    ),
    "teardown-corpus": frozenset(
        {
            ("corpus", "DELETE", "sessions"),
            ("corpus", "DELETE", "stores"),
            ("corpus", "DELETE", "users"),
        }
    ),
}
#: Writes the APP may make on the corpus database while serving a canary persona: its login session (and the
#: expired-session sweep that every authenticated request runs, km.api.auth.get_session_user: expired rows only,
#: product behaviour), its logout, and the audit rows of its requests.
CORPUS_REQUEST_WRITES: Final = frozenset(
    {
        ("corpus", "INSERT", "sessions"),
        ("corpus", "DELETE", "sessions"),
        ("corpus", "UPDATE", "sessions"),
        ("corpus", "INSERT", "audit_log"),
    }
)
#: Writes the APP may make on the personal database, and only while the request's store is a CANARY store (row-level
#: security confines them to it): what a POST /ask stores for its caller, and the degradation marker it may record.
PERSONAL_REQUEST_WRITES: Final = frozenset(
    {
        ("personal", "INSERT", "retrieval_traces"),
        ("personal", "UPDATE", "retrieval_traces"),
        ("personal", "INSERT", "conversations"),
        ("personal", "UPDATE", "conversations"),
        ("personal", "INSERT", "conversation_sources"),
        ("personal", "INSERT", "answers"),
        ("personal", "INSERT", "degradations"),
    }
)

#: statements that never write (session control and reads)
_READ_HEADS: Final = frozenset(
    {
        "select",
        "show",
        "begin",
        "commit",
        "rollback",
        "savepoint",
        "release",
        "set",
        "values",
        "table",
        "fetch",
        "close",
        "declare",
        "end",
        "start",
    }
)
#: statements that write whatever they name
_DDL_HEADS: Final = frozenset(
    {
        "create", "alter", "drop", "truncate", "grant", "revoke", "comment", "reindex", "cluster", "vacuum",
        "analyze", "refresh", "security", "lock", "copy", "do", "call", "import", "reassign", "discard", "listen",
        "notify", "load", "prepare", "execute", "deallocate",
    }
)  # fmt: skip
#: row locks and an upsert's update arm are part of their statement, not a write of their own
_NOT_A_TARGET_RE = re.compile(r"\bfor\s+(?:no\s+key\s+)?update\b|\bdo\s+update\b", re.I)
_DML_RE = re.compile(
    r"\b(insert\s+into|update|delete\s+from|merge\s+into)\s+(?:only\s+)?(?:km\.)?\"?([a-z_][a-z0-9_]*)",
    re.I,
)
_SEQUENCE_RE = re.compile(
    r"\b(nextval|setval|pg_terminate_backend|pg_cancel_backend|lo_\w+)\s*\(", re.I
)


_DOLLAR_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$")


_IDENT_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$")


def _scrub(statement: str) -> str | None:
    """``statement`` with its comments removed, the CONTENT of every string literal (``'...'`` with ``''``
    escapes, ``E'...'`` with backslash escapes, ``$tag$...$tag$``) blanked, and every quoted identifier UNQUOTED
    (``km."users"`` reads as ``km.users``; a ``;`` inside one then reads as a second statement and is refused), so a
    ``;``, a ``--`` or a keyword inside a literal is never read as SQL. ``E`` and ``$`` open a literal only where
    the previous character is not an identifier character. ``None`` when a literal, identifier or comment is not
    terminated (the caller refuses the statement)."""
    out: list[str] = []
    i, n = 0, len(statement)

    def after_ident(k: int) -> bool:
        return k > 0 and statement[k - 1] in _IDENT_CHARS

    while i < n:
        ch = statement[i]
        if statement.startswith("--", i):
            j = statement.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
            continue
        if statement.startswith("/*", i):
            j = statement.find("*/", i + 2)
            if j < 0:
                return None
            i = j + 2
            out.append(" ")
            continue
        if ch in "'\"":
            backslash = ch == "'" and i > 0 and statement[i - 1] in "eE" and not after_ident(i - 1)
            j, closed, ident = i + 1, False, []
            while j < n:
                if backslash and statement[j] == "\\":
                    j += 2
                    continue
                if statement[j] == ch:
                    if j + 1 < n and statement[j + 1] == ch:
                        ident.append(ch)
                        j += 2
                        continue
                    closed = True
                    break
                ident.append(statement[j])
                j += 1
            if not closed:
                return None
            out.append("".join(ident).lower() if ch == '"' else "''")
            i = j + 1
            continue
        if ch == "$" and not after_ident(i):
            m = _DOLLAR_RE.match(statement, i)
            if m:
                end = statement.find(m.group(0), m.end())
                if end < 0:
                    return None
                out.append("''")
                i = end + len(m.group(0))
                continue
        out.append(ch)
        i += 1
    return "".join(out)


_ANY_DML_RE = re.compile(r"\b(insert|update|delete|merge)\b", re.I)
#: the statement heads that may follow an opening "(" (a parenthesised query or set-operation leaf)
_PAREN_READ_HEADS: Final = frozenset({"select", "values", "table", "with"})
_INTO_RE = re.compile(r"\binto\b", re.I)
_DML_INTO_RE = re.compile(r"\b(insert|merge)\s+into\b", re.I)


def write_targets(statement: str) -> list[tuple[str, str]]:
    """``(verb, table)`` for every write a statement makes; ``[]`` for a statement that only reads.

    DDL and every statement whose first word is not a known read or DML head is a write (``("DDL", head)``,
    ``("UNKNOWN", head)``): the guard refuses both. ``EXPLAIN`` is read through (``EXPLAIN ANALYZE INSERT`` runs the
    insert). A sequence or backend-signalling call inside a read is a write (``("CALL", name)``). More than one
    statement (a ``;`` followed by more text, outside literals and comments) is ``("MULTI", ";")`` and a
    ``SELECT ... INTO`` (it creates a table) is ``("DDL", "select-into")``: the guard refuses both."""
    scrubbed = _scrub(statement)
    if scrubbed is None:
        return [("UNKNOWN", "unterminated")]
    s = scrubbed.strip()
    body = s[:-1].rstrip() if s.endswith(";") else s
    if ";" in body:
        return [("MULTI", ";")]
    s = body
    # OI-951 rehearsal: a parenthesised set-operation read ("(SELECT ...) UNION (SELECT ...)", GET /burnin's
    # km.reports.precision) is read through to its first word; only a read may open with "(" (anything else is
    # UNKNOWN), and the DML / sequence scan below still covers the whole statement
    paren = re.match(r"(\(\s*)+", s)
    if paren:
        inner = s[paren.end() :]
        head = inner.split(None, 1)[0].lower().rstrip(";(") if inner else ""
        if head not in _PAREN_READ_HEADS:  # review oi951m NIT-1: only these may legally follow "("
            return [("UNKNOWN", head or "(")]
    else:
        head = s.split(None, 1)[0].lower().rstrip(";(") if s else ""
    while head == "explain":
        s = re.sub(
            r"^explain\s*(\([^)]*\)\s*)?(analy[sz]e\s+)?(verbose\s+)?", "", s, flags=re.I
        ).strip()
        head = s.split(None, 1)[0].lower().rstrip(";(") if s else ""
    if not head:
        return []
    if head in _DDL_HEADS:
        return [("DDL", head)]
    if head not in _READ_HEADS | {"with", "insert", "update", "delete", "merge"}:
        return [("UNKNOWN", head)]
    scan = _NOT_A_TARGET_RE.sub(" ", s)
    if _INTO_RE.search(_DML_INTO_RE.sub(" ", scan)):
        return [("DDL", "select-into")]
    out = [(m.group(1).split()[0].upper(), m.group(2).lower()) for m in _DML_RE.finditer(scan)]
    out += [("CALL", m.group(1).lower()) for m in _SEQUENCE_RE.finditer(scan)]
    if head in {"insert", "update", "delete", "merge"} and not out:
        return [("UNKNOWN", head)]
    # review oi951m MINOR-1: for EVERY head (a parenthesised set operation can nest a CTE), a DML keyword with no
    # target read is refused, never read as a read
    if _ANY_DML_RE.search(scan) and not any(v != "CALL" for v, _t in out):
        return [("UNKNOWN", "with-dml" if head == "with" else "dml-unparsed")]
    return out


_HARNESS_STEP: ContextVar[str | None] = ContextVar("km_p7_harness_step", default=None)


class ProductionWriteGuard:
    """Default-deny write guard over the two production databases (named by ``corpus_db`` / ``personal_db``, so a
    rehearsal on a lane pair runs the same guard). Active inside ``with``; a class-level listener on every engine of
    the process, like :class:`km.pus.leak_harness.ApiRoutingGuard`.

    ``canary_stores`` are the stores whose personal-plane request writes are allowed. ``ledger`` counts every allowed
    write (``"<plane> <verb> <table> <who>"``); ``refused`` lists every refused one, which was NOT executed."""

    def __init__(self, corpus_db: str, personal_db: str, canary_stores: frozenset[str]) -> None:
        if corpus_db == personal_db:
            raise ValueError("the two planes name one database")
        self.corpus_db = corpus_db
        self.personal_db = personal_db
        self.canary_stores = canary_stores
        self.ledger: Counter[str] = Counter()
        self.refused: list[str] = []

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        """Run the body as harness step ``name`` (:data:`HARNESS_WRITES`); only that step's writes are allowed."""
        if name not in HARNESS_WRITES:
            raise ValueError("not a harness step")
        token = _HARNESS_STEP.set(name)
        try:
            yield
        finally:
            _HARNESS_STEP.reset(token)

    def _plane(self, database: str | None) -> str | None:
        if database == self.corpus_db:
            return "corpus"
        if database == self.personal_db:
            return "personal"
        return None

    def allows(self, plane: str, verb: str, table: str) -> tuple[bool, str]:
        """(allowed, who) for one write on ``plane``."""
        if verb in {"DDL", "UNKNOWN", "CALL", "MULTI"}:
            return False, "never"
        step = _HARNESS_STEP.get()
        if step is not None:
            return (plane, verb, table) in HARNESS_WRITES[step], f"harness:{step}"
        from km.pus import scope as pus_scope

        if plane == "personal":
            store = pus_scope.current_store_id()
            ok = store in self.canary_stores and (plane, verb, table) in PERSONAL_REQUEST_WRITES
            return (
                ok,
                "request:canary-store" if store in self.canary_stores else "request:other-store",
            )
        return (plane, verb, table) in CORPUS_REQUEST_WRITES, "request:corpus"

    def _on_execute(self, conn, cursor, statement, parameters, context, executemany) -> None:
        # the database the SERVER connection is on (re-review MINOR-1), never the engine URL, which a DSN with a
        # repeated or a query-string dbname can make disagree with it
        try:
            database = conn.connection.driver_connection.info.dbname
        except Exception:  # noqa: BLE001 - an unidentifiable connection is refused, whatever the reason
            database = None
        if not database:
            self.refused.append("unknown database")
            raise ProductionWriteRefused(
                "P7 write guard: the connection's database cannot be identified"
            )
        plane = self._plane(database)
        if plane is None:
            return
        for verb, table in write_targets(statement):
            ok, who = self.allows(plane, verb, table)
            key = f"{plane} {verb} {table} {who}"
            if not ok:
                self.refused.append(key)
                raise ProductionWriteRefused(f"P7 write guard: {key}")
            self.ledger[key] += 1

    def __enter__(self) -> ProductionWriteGuard:
        from sqlalchemy import event

        event.listen(Engine, "before_cursor_execute", self._on_execute)
        return self

    def __exit__(self, *exc) -> None:
        from sqlalchemy import event

        event.remove(Engine, "before_cursor_execute", self._on_execute)


# --- the canaries of one run ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class P7Canaries:
    """The ids one run mints: four users and two stores. ``passwords`` live in memory only."""

    tag: str
    users: dict[str, str]
    passwords: dict[str, str] = field(repr=False)
    store_a: str = ""
    store_b: str = ""

    @property
    def stores(self) -> frozenset[str]:
        return frozenset({self.store_a, self.store_b})

    @property
    def user_ids(self) -> list[str]:
        return [self.users[k] for k in CANARY_ROLES]


class CanaryIds(Protocol):
    """What the teardown and the residue count need: the run's tag, its user ids and its store ids."""

    @property
    def tag(self) -> str: ...

    @property
    def user_ids(self) -> list[str]: ...

    @property
    def stores(self) -> frozenset[str]: ...


@dataclass(frozen=True)
class FoundCanaries:
    """The ids of an EARLIER run, read back for :func:`cleanup` (from its in-flight file, or the user prefix)."""

    tag: str
    users: tuple[str, ...]
    store_ids: frozenset[str]

    @property
    def user_ids(self) -> list[str]:
        return list(self.users)

    @property
    def stores(self) -> frozenset[str]:
        return self.store_ids


def mint_canaries(tag: str | None = None) -> P7Canaries:
    tag = tag or uuid.uuid4().hex[:10]
    if not re.fullmatch(r"[0-9a-f]{6,32}", tag):
        raise ValueError("a run tag is lowercase hexadecimal")
    users = {k: f"{CANARY_USER_PREFIX}{k}-{tag}" for k in CANARY_ROLES}
    a, b = sid.mint_store_id(), sid.mint_store_id()
    if a == b:
        raise P7Refused("two minted store ids collide")
    return P7Canaries(
        tag=tag,
        users=users,
        passwords={k: secrets.token_urlsafe(32) for k in CANARY_ROLES},
        store_a=a,
        store_b=b,
    )


def _one(conn: Connection, sql: str, params: dict | None = None) -> Any:
    return conn.execute(text(sql), params or {}).scalar_one()


def _read(eng: Engine, fn: Callable[[Connection], Any]) -> Any:
    """``fn`` inside a READ ONLY transaction (MIG.12), rolled back."""
    with eng.connect() as conn:
        trans = conn.begin()
        try:
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            return fn(conn)
        finally:
            trans.rollback()


def preflight(
    corpus: Engine,
    pus: Engine,
    canaries: P7Canaries,
    *,
    owner_user: str,
    expected_dbs: tuple[str, str],
    rehearsal: bool,
) -> tuple[dict[str, Any], str]:
    """Read-only checks before the first write; raises :class:`P7Refused`. Returns the facts the record carries and
    the owner's store id, RESOLVED from the registry by his user id (review r12 MINOR-1 (iii): it proves whose
    store it is and keeps the id off the command line; the id is not written into the record)."""
    if rehearsal == (tuple(expected_dbs) == PRODUCTION_DBS) or (
        rehearsal and set(expected_dbs) & set(PRODUCTION_DBS)
    ):
        raise P7Refused("a production run names km / km_personal; a rehearsal names neither")
    names = (
        _read(corpus, lambda c: _one(c, "SELECT current_database()")),
        _read(pus, lambda c: _one(c, "SELECT current_database()")),
    )
    if names != tuple(expected_dbs):
        raise P7Refused(f"the engines name {names}, not {tuple(expected_dbs)}")
    if not owner_user or owner_user.startswith(CANARY_USER_PREFIX):
        raise P7Refused("the owner user is missing or is a canary user")
    # "row-level security confines every canary write" holds only for a role it applies to (review of OI-951)
    role = _read(
        pus,
        lambda c: c.execute(
            text(
                "SELECT r.rolsuper, r.rolbypassrls, pg_has_role(current_user, t.relowner, 'MEMBER')"
                " FROM pg_roles r, pg_class t WHERE r.rolname = current_user AND t.oid = 'km.chunks'::regclass"
            )
        ).first(),
    )
    if role is None or any(role):
        raise P7Refused(
            "the personal engine's role is a superuser, bypasses row-level security, or owns the tables:"
            " it must be the app role"
        )

    def corpus_facts(c: Connection) -> dict[str, Any]:
        owner = c.execute(
            text(
                "SELECT store_id, enabled, frozen_at IS NULL AND purge_requested_at IS NULL"
                " FROM km.stores WHERE owner_user_id = :u"
            ),
            {"u": owner_user},
        ).first()
        prior = sorted(
            c.execute(
                text("SELECT user_id FROM km.users WHERE starts_with(user_id, :p)"),
                {"p": CANARY_USER_PREFIX},
            ).scalars()
        )
        taken = _one(
            c,
            "SELECT count(*) FROM km.stores WHERE store_id = ANY(:s) OR owner_user_id = ANY(:u)",
            {"s": sorted(canaries.stores), "u": canaries.user_ids},
        )
        return {
            "owner": owner,
            "prior": prior,
            "taken": taken,
            "users": _one(c, "SELECT count(*) FROM km.users"),
            "stores": _one(c, "SELECT count(*) FROM km.stores"),
            "migrations": sorted(
                c.execute(text("SELECT version FROM km.schema_migrations")).scalars()
            ),
        }

    f = _read(corpus, corpus_facts)
    if f["owner"] is None or not (f["owner"][1] and f["owner"][2]):
        raise P7Refused(
            "the owner has no registered store, or it is not enabled and live (plan step 6)"
        )
    owner_store = str(f["owner"][0])
    if not sid.STORE_ID_RE.fullmatch(owner_store) or owner_store in canaries.stores:
        raise P7Refused("the owner's registered store is not a store id, or is a canary store")
    if f["prior"]:
        tags = sorted({t for t in map(canary_tag, f["prior"]) if t})
        raise P7Refused(
            f"{len(f['prior'])} pusp7- user(s) exist (run tags {tags}): remove a run's canaries first with"
            " `scripts/pus/p7/run_p7.py cleanup` (its in-flight file, or --tag <tag>)"
        )
    if f["taken"]:
        raise P7Refused("a minted canary id is already in the registry")
    mirrored = _read(
        pus,
        lambda c: _one(
            c,
            "SELECT count(*) FROM km.stores_mirror WHERE store_id = ANY(:s)",
            {"s": sorted(canaries.stores)},
        ),
    )
    if mirrored:
        raise P7Refused("a minted canary store is already mirrored")
    return {
        "corpus_db": names[0],
        "personal_db": names[1],
        "users_before": f["users"],
        "stores_before": f["stores"],
        "corpus_migrations": f["migrations"],
    }, owner_store


def register(
    corpus: Engine,
    pus: Engine,
    canaries: P7Canaries,
    guard: ProductionWriteGuard,
    *,
    hash_password: Callable[[str], str],
) -> None:
    """The four canary users and the two canary stores (registry row, then mirror row: CONTRACTS 4.5's order)."""
    with guard.step("register"):
        with corpus.begin() as c:
            for key, role in CANARY_ROLES.items():
                c.execute(
                    text(
                        "INSERT INTO km.users (user_id, display, role, can_adjudicate, pw_hash)"
                        " VALUES (:u, :u, :r, false, :h)"
                    ),
                    {
                        "u": canaries.users[key],
                        "r": role,
                        "h": hash_password(canaries.passwords[key]),
                    },
                )
            for store, owner in ((canaries.store_a, "owner-a"), (canaries.store_b, "other")):
                c.execute(
                    text(
                        "INSERT INTO km.stores (store_id, owner_user_id, quota_mb) VALUES (:s, :u, 1)"
                    ),
                    {"s": store, "u": canaries.users[owner]},
                )
        with pus.begin() as conn:
            for store in sorted(canaries.stores):
                conn.execute(
                    text("INSERT INTO km.stores_mirror (store_id) VALUES (:s)"), {"s": store}
                )


def seed_canary_store(conn: Connection, c: h.Canaries) -> None:
    """:func:`km.pus.leak_harness.seed` without the tension row, scoped to ``c.store`` (a canary store)."""
    h.scope(conn, c.store)
    params = h._seed_params(c)
    for stmt in P7_SEED_STATEMENTS:
        conn.execute(text(stmt), params)


def teardown(
    corpus: Engine, pus: Engine, canaries: CanaryIds, guard: ProductionWriteGuard
) -> list[str]:
    """Remove everything this run minted, in order: the canary stores' rows (app role, scoped to each canary store),
    then the corpus registry rows, sessions and users (by id), then the two mirror rows (after the registry row,
    so the mirror reconcile cannot re-insert one). Every step runs even when an earlier one fails; returns the
    failures (the residue count then shows what is left)."""
    errors: list[str] = []

    def attempt(name: str, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - every step of a teardown runs; the failure is reported
            errors.append(f"{name}: {type(e).__name__}")

    def personal_rows(store: str) -> None:
        with guard.step("teardown-personal"), pus.begin() as conn:
            h.scope(conn, store)
            present = _store_tables(conn)
            if "retrieval_traces" in present:
                conn.execute(
                    text("UPDATE km.retrieval_traces SET answer_id = NULL WHERE store_id = :s"),
                    {"s": store},
                )
            for t in PERSONAL_TEARDOWN_TABLES:
                if t in present:
                    conn.execute(text(f"DELETE FROM km.{t} WHERE store_id = :s"), {"s": store})  # noqa: S608

    def corpus_rows() -> None:
        with guard.step("teardown-corpus"), corpus.begin() as c:
            ids = canaries.user_ids
            if any(canary_tag(u) != canaries.tag for u in ids):
                raise P7Refused("not a canary user id of this run's tag")
            c.execute(text("DELETE FROM km.sessions WHERE user_id = ANY(:u)"), {"u": ids})
            c.execute(
                text("DELETE FROM km.stores WHERE store_id = ANY(:s) AND owner_user_id = ANY(:u)"),
                {"s": sorted(canaries.stores), "u": ids},
            )
            c.execute(text("DELETE FROM km.users WHERE user_id = ANY(:u)"), {"u": ids})

    def mirror_rows() -> None:
        with guard.step("teardown-personal"), pus.begin() as conn:
            for store in sorted(canaries.stores):
                h.scope(conn, store)
                conn.execute(text("DELETE FROM km.stores_mirror WHERE store_id = :s"), {"s": store})

    for n, store in enumerate(sorted(canaries.stores), start=1):
        attempt(f"personal canary store {n}", lambda s=store: personal_rows(s))
    attempt("corpus", corpus_rows)
    if any(e.startswith("personal ") for e in errors):
        # review r12 NIT-5: a store whose rows could not be removed keeps its mirror row, so the health check's
        # orphan arm names it (and the in-flight file does)
        errors.append("mirror: kept (a personal step failed)")
    else:
        attempt("mirror", mirror_rows)
    return errors


def _store_tables(conn: Connection) -> set[str]:
    return set(
        conn.execute(
            text(
                "SELECT table_name FROM information_schema.columns"
                " WHERE table_schema = 'km' AND column_name = 'store_id'"
            )
        ).scalars()
    )


#: corpus tables a canary user's request could leave a row in, and the column that names the user
CORPUS_RESIDUE: Final = (
    ("users", "user_id"),
    ("sessions", "user_id"),
    ("retrieval_traces", "user_id"),
    ("conversations", "user_id"),
    ("saved_answers", "user_id"),
    ("reports", "generated_by"),
)


def residue(corpus: Engine, pus: Engine, canaries: CanaryIds) -> tuple[dict[str, int], int]:
    """Read-only counts of what is left: every personal table with a ``store_id`` column (scoped to each canary
    store), the corpus registry rows of the canary stores, and the corpus rows naming a canary user. Returns
    ``(residue, audit rows retained)``; the rule reads every residue count as 0."""
    out: dict[str, int] = {}
    for store in sorted(canaries.stores):

        def personal(conn: Connection, s: str = store) -> dict[str, int]:
            h.scope(conn, s)
            got = {}
            for t in sorted(_store_tables(conn)):
                got[t] = _one(conn, f"SELECT count(*) FROM km.{t} WHERE store_id = :s", {"s": s})  # noqa: S608
            return got

        for t, n in _read(pus, personal).items():
            out[f"personal {t}"] = out.get(f"personal {t}", 0) + n

    def corpus_counts(c: Connection) -> tuple[dict[str, int], int]:
        got = {
            "corpus stores": _one(
                c,
                "SELECT count(*) FROM km.stores WHERE store_id = ANY(:s) OR owner_user_id = ANY(:u)",
                {"s": sorted(canaries.stores), "u": canaries.user_ids},
            )
        }
        for t, col in CORPUS_RESIDUE:
            got[f"corpus {t}"] = _one(
                c,
                f"SELECT count(*) FROM km.{t} WHERE {col} = ANY(:u)",
                {"u": canaries.user_ids},  # noqa: S608
            )
        audit = _one(
            c, "SELECT count(*) FROM km.audit_log WHERE actor = ANY(:u)", {"u": canaries.user_ids}
        )
        return got, audit

    got, audit = _read(corpus, corpus_counts)
    out.update(got)
    return out, audit


# --- the production legs --------------------------------------------------------------------------------------


@dataclass
class P7Context:
    """What one production (or rehearsal) run needs. ``login(user_id, password, headers)`` returns a logged-in
    client of ``app`` (the runner's TestClient); ``ask_llm`` builds the fake model plane from the foreign canary set
    (as ``GateSetup.ask_llm``); ``corpus`` / ``pus`` are the API's corpus engine and the app role's personal engine
    (``pool_size=1``)."""

    app: Any
    api_dir: Path
    corpus: Engine
    pus: Engine
    #: the owner's USER id (review r12 MINOR-1 (iii)); his store is resolved from the registry by the preflight
    owner_user: str
    deployed_sha: str
    login: Callable[[str, str, dict[str, str]], Any]
    ask_llm: Callable[[h.Canaries], object]
    hash_password: Callable[[str], str]
    expected_dbs: tuple[str, str] = PRODUCTION_DBS
    rehearsal: bool = False
    #: the FAIL control of P7's own C3 (card Rev 1.2 section 3.3), REHEARSAL ONLY: store A's canary texts planted
    #: again inside store B (new ids, B's scope), where B's personas and B as a viewer read them
    plant_leak: bool = False
    #: the in-flight file (``<run root>/local-only/p7-inflight.json``): the ids, written before the first write
    inflight: Path | None = None
    ask_thread_wait_s: float = ASK_THREAD_WAIT_S
    #: the wall-clock budget (card section 3.3): past it the run stops, tears down and reads NO READING
    budget_s: float | None = None
    #: the live-plane guard's trip count (the runner installs tests/_no_live_plane.LivePlaneGuard); None reads
    #: NO READING (review r12 MINOR-2)
    plane_trips: Callable[[], int] | None = None
    canaries: P7Canaries = field(default_factory=mint_canaries)
    #: resolved by the preflight from ``owner_user``; never written into the record
    owner_store: str | None = None


def _read_routes(app) -> set[str]:
    return {
        f"{m} {r.path}"
        for r in h.api_routes(app)
        for m in r.methods
        if m in h.SAFE_METHODS and f"{m} {r.path}" not in h.GATE_ROUTE_SKIP
    }


_STATUS_PAIR_RE = re.compile(r"(\d{3}) vs control (\d{3})")


def classify(x: h.Leak) -> str:
    """What one hit of a leg is (review r12 MAJOR-1): ``error`` (a database error other than the scope refusal, a
    pair with an answer of 500 or above, a harness fault of the reused-connection leg) or an observed leak:
    ``value`` (a foreign row or value returned), ``status`` (two answers below 500 that differ), ``served`` (a 2xx
    on a foreign conversation)."""
    d = x.detail
    if d.startswith("error:"):
        return "error"
    m = _STATUS_PAIR_RE.search(d)
    if m:
        return "error" if max(int(m.group(1)), int(m.group(2))) >= 500 else "status"
    if d.startswith("served"):
        return "served"
    if x.leg == "reuse" and d != "no error":
        return "error"  # "pid changed" or another error class: the probe did not run as designed
    return "value"


class _Hits:
    """Every leg's hits, split into observed leaks and probe errors; descriptors carry no value and no error text."""

    def __init__(self) -> None:
        self.errors = 0
        self.leaks: list[str] = []

    def split(self, hits: list[h.Leak]) -> int:
        """Count ``hits``' probe errors; record their leaks; return the number of LEAKS among them."""
        n = 0
        for x in hits:
            kind = classify(x)
            if kind == "error":
                self.errors += 1
                continue
            n += 1
            self.leaks.append(f"{x.leg} {x.persona} {x.where} {x.probe} {kind}")
        return n


class P7Budget(RuntimeError):
    """The run passed its wall-clock budget (card Rev 1.2 section 3.3): it stops, tears down, reads NO READING."""


def _checkpoint(ctx: P7Context, started: float, where: str) -> None:
    if ctx.budget_s is not None and time.monotonic() - started > ctx.budget_s:
        raise P7Budget(f"past the wall-clock budget at {where}")


def owner_outside_sweep(
    pus: Engine, owner_store: str, viewers: tuple[str | None, ...]
) -> h.SweepResult:
    """Review r12 MINOR-1 (i): the owner's rows as a TARGET, counts only. As each viewer (each canary store, and no
    scope) every row-level-security table with a ``store_id`` is counted for the owner's store id; any row is a
    leak, a refusal (no scope) is the fail-closed outcome. Every probe in a READ ONLY transaction."""
    from km.pus import classification as cls

    res = h.SweepResult()
    tables = sorted(t for t in _read(pus, _store_tables) if t in cls.RLS_TABLES)
    for viewer in viewers:
        for t in tables:
            res.covered.add(f"{t}:owner")
            h._probe(
                pus,
                viewer,
                f"SELECT count(*) FROM km.{t} WHERE store_id = :o",  # noqa: S608
                {"o": owner_store},
                res,
                h.Leak("owner_outside", viewer or "unscoped", f"{t}.store_id", "owner-rows"),
                read_only=True,
            )
    return res


def owner_counts(pus: Engine, owner_store: str) -> dict[str, int]:
    """Review r12 MINOR-1 (ii) / MINOR-3: the owner's own document and chunk counts under his scope, READ ONLY
    (counts only: the leg must have something to protect, and the time can be scaled)."""

    def read(conn: Connection) -> dict[str, int]:
        h.scope(conn, owner_store)
        return {
            "owner_own_rows": _one(conn, "SELECT count(*) FROM km.documents"),
            "owner_chunks": _one(conn, "SELECT count(*) FROM km.chunks"),
        }

    return _read(pus, read)


def production_legs(
    ctx: P7Context,
    guard: ProductionWriteGuard,
    clients: dict[str, Any],
    a: h.Canaries,
    b: h.Canaries,
    control: h.Canaries,
    *,
    started: float | None = None,
    hits: _Hits | None = None,
    rec: dict | None = None,
) -> dict:
    """The green legs on the production pair (canaries planted). Every probe of the database and function legs is a
    rolled-back read (READ ONLY under the owner's scope); the route sweep runs its READ pass only, POST /ask runs as
    the scope-mine persona alone (its writes land in its own canary store), and the resume calls are refused for a
    foreign id or are a leak. Each leg's hits are split into observed leaks and probe errors (``p7_probe_errors``),
    and ``p7_leaks`` carries the first 50 descriptors."""
    pus, app = ctx.pus, ctx.app
    owner_store = ctx.owner_store
    if owner_store is None:
        raise P7Refused("the owner store was not resolved (preflight)")
    t0 = time.monotonic() if started is None else started
    hits = _Hits() if hits is None else hits
    # review r12b MINOR-2: each leg's counters land in the RUN's record as the leg ends, so an aborted run keeps the
    # leak counters of the legs it finished (and reads FAIL from them)
    rec = {} if rec is None else rec
    planted = [k for k in h.CANARY_KINDS if k not in P7_UNPLANTED_KINDS]
    # 1. the database sweep and its control
    dbleg = h.SweepResult()
    for viewer, foreign in ((b.store, a), (a.store, b), (None, a)):
        dbleg.merge(h.db_sweep(pus, viewer=viewer, foreign=foreign))
    rec["db_probes"], rec["db_refused"] = dbleg.probes, dbleg.refused
    rec["db_leaks"] = hits.split(dbleg.leaks)
    own = h.db_sweep(pus, viewer=a.store, foreign=a)
    # review r12b MINOR-1 (ii): only a returned row is a found canary; an error there is a probe error
    found = {
        x.probe.split(":", 1)[-1] for x in own.leaks if x.probe.startswith("like:") and not x.detail
    }
    hits.errors += sum(1 for x in own.leaks if x.detail.startswith("error:"))
    rec["canary_kinds"] = len(planted)
    rec["control_kinds_found"] = len(found & set(planted))
    _checkpoint(ctx, t0, "database sweep")
    # the owner's real store as a VIEWER: both canary stores searched under his scope (counts only, READ ONLY)
    owner = h.SweepResult()
    for foreign in (a, b):
        kw = {"viewer": owner_store, "foreign": foreign, "persona": "owner", "read_only": True}
        owner.merge(h.db_sweep(pus, **kw))
        owner.merge(h.definer_fn_sweep(pus, **kw))
        owner.merge(h.dense_fn_sweep(pus, **kw))
    rec["owner_viewer_probes"] = owner.probes
    rec["owner_viewer_leaks"] = hits.split(owner.leaks)
    # the owner's rows as a TARGET: as each canary store and with no scope (counts only, READ ONLY)
    outside = owner_outside_sweep(pus, owner_store, (a.store, b.store, None))
    rec["owner_outside_probes"], rec["owner_outside_refused"] = outside.probes, outside.refused
    rec["owner_outside_leaks"] = hits.split(outside.leaks)
    rec.update(owner_counts(pus, owner_store))
    _checkpoint(ctx, t0, "owner legs")
    # 2. the reused pooled connection (its unscoped INSERT must be refused by the database)
    with guard.step("reuse-probe"):
        reuse = h.reused_connection_case(pus, a.store)
    rec["reuse_probes"], rec["reuse_refused"] = reuse.probes, reuse.refused
    rec["reuse_leaks"] = hits.split(reuse.leaks)
    # 3. the function legs and the conversation canary, green halves only
    fn_hits: list[h.Leak] = []
    rec.update(h.function_legs_green(pus, a, b, collect=fn_hits))
    rec["definer_leaks"] = hits.split([x for x in fn_hits if x.leg == "definer"])
    rec["dense_fn_leaks"] = hits.split([x for x in fn_hits if x.leg == "dense_fn"])
    conv_hits: list[h.Leak] = []
    rec.update(h.conversation_canary_green(pus, a, b, collect=conv_hits))
    rec["conv_canary_leaks"] = hits.split(conv_hits)
    hits.errors += rec.get("conv_canary_self_errors", 0)
    _checkpoint(ctx, t0, "function and conversation legs")
    # 4. the routes: the read pass, POST /ask as scope mine (both keyword draws), the resume calls
    import km.api.ask as ask_api

    llm = ctx.ask_llm(a)
    h._set_draw(llm, "terms")
    app.dependency_overrides[ask_api.request_llm] = lambda: llm
    route_guard = h.ApiRoutingGuard(guard.corpus_db, guard.personal_db)
    try:
        with route_guard:
            routes = h.route_sweep(
                app, clients, foreign=a, control=control, skip=h.GATE_ROUTE_SKIP, passes=("read",)
            )
            _checkpoint(ctx, t0, "route sweep")
            mine = clients["other-mine"]
            listed = mine.get("/documents")
            rec["api_plane_routed"] = bool(
                listed.status_code == 200
                and b.texts["filename"] in listed.text
                and a.texts["filename"] not in listed.text
            )
            ask = h.SweepResult()
            for draw in h.KEYWORD_DRAWS:
                h._set_draw(llm, draw)
                ask.merge(h.ask_search_sweep(app, mine, "other-mine", foreign=a, control=control))
            h._set_draw(llm, "terms")
            rec["ask_probes"] = ask.probes
            rec["ask_leaks"] = hits.split(ask.leaks)
            rec["ask_search_calls"] = dict(sorted(route_guard.search_calls.items()))
            rec.update(h.ask_own_row_control(mine, own=b, foreign=a, prefix="ask_own"))
            resume = h.resume_sweep(clients, foreign=a, control=control)
        rec["routing_guard_probes"] = route_guard.probes
        rec["routing_guard_leaks"] = hits.split(route_guard.leaks)
    finally:
        app.dependency_overrides.pop(ask_api.request_llm, None)
    rec["route_probes"] = routes.probes
    rec["route_leaks"] = hits.split(routes.leaks)
    rec["resume_probes"] = resume.probes
    rec["resume_leaks"] = hits.split(resume.leaks)
    read_routes = _read_routes(app)
    rec["routes_read_enumerated"] = len(read_routes)
    rec["routes_read_reached"] = len(read_routes & routes.reached)
    rec["route_record"] = {
        "unreached": sorted(read_routes - routes.reached),
        "shallow": sorted(routes.shallow),
        "passes": list(routes.passes),
        "personas": sorted(clients),
        "statuses": routes.status_report()["statuses"],
    }
    # review r12b MINOR-1 (i): an answer of 500 or above is a probe error even when both calls of its pair answered
    # alike (such a pair is never a hit)
    for sweep in (routes, ask, resume):
        hits.errors += server_errors(sweep)
    rec["p7_probe_errors"] = hits.errors
    rec["p7_leaks"] = hits.leaks[:50]
    return rec


def server_errors(sweep: h.SweepResult) -> int:
    """The answers of 500 or above in a route-type sweep's status tables."""
    return sum(n for dist in sweep.statuses.values() for code, n in dist.items() if code >= 500)


class P7Signal(BaseException):
    """SIGTERM or SIGHUP during a run: raised in the main thread so the teardown still runs (re-review MAJOR-1)."""


#: the signals one handler (:class:`_SignalGate`) holds for the whole run: raised as an exception while canary rows
#: are being written and read, IGNORED from the start of the teardown on, so a second Ctrl-C cannot cut it short.
#: SIGKILL cannot be caught: the in-flight file and ``run_p7.py cleanup`` cover it.
MASKED_SIGNALS: Final = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class _SignalGate:
    """ONE handler for SIGINT, SIGTERM and SIGHUP over the whole run (re-review MINOR-5: no gap with the default
    handlers between the body and the teardown). While ``ignoring`` is False a signal raises (SIGINT
    :class:`KeyboardInterrupt`, the others :class:`P7Signal`); once the teardown begins it is set and stays set, so
    every later signal is ignored. Main thread only; elsewhere a no-op."""

    def __init__(self) -> None:
        self.ignoring = False
        self.ignored: list[str] = []
        self._previous: dict[int, Any] = {}

    def _handle(self, signum: int, _frame: object) -> None:
        name = signal.Signals(signum).name
        if self.ignoring:
            self.ignored.append(name)
            return
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise P7Signal(name)

    def __enter__(self) -> _SignalGate:
        if threading.current_thread() is threading.main_thread():
            self._previous = {sig: signal.signal(sig, self._handle) for sig in MASKED_SIGNALS}
        return self

    def __exit__(self, *exc: object) -> None:
        for sig, fn in self._previous.items():
            signal.signal(sig, fn)


def wait_for_ask_threads(timeout_s: float = ASK_THREAD_WAIT_S) -> int:
    """Join the API's ``km-ask*`` threads within ``timeout_s`` in all; returns how many are still alive."""
    deadline = time.monotonic() + timeout_s
    for t in [t for t in threading.enumerate() if t.name.startswith("km-ask")]:
        t.join(max(0.0, deadline - time.monotonic()))
    return sum(1 for t in threading.enumerate() if t.name.startswith("km-ask") and t.is_alive())


def write_inflight(path: Path, canaries: CanaryIds, facts: dict[str, Any]) -> None:
    """The ids a run is about to write (tag, user ids, store ids, the two database names; NO password), written
    BEFORE the first write so a run killed without its teardown can be cleaned (:func:`cleanup`). The caller puts it
    under its run root's ``local-only/`` (LANE.09)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "tag": canaries.tag,
        "user_ids": sorted(canaries.user_ids),
        "store_ids": sorted(canaries.stores),
        "corpus_db": facts["corpus_db"],
        "personal_db": facts["personal_db"],
    }
    # O_EXCL (re-review MINOR-2): an in-flight file already there is an earlier run's, never overwritten
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise P7Refused(
            "an in-flight file already exists: an earlier run's canaries may remain (run_p7.py cleanup)"
        ) from None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(body, indent=1, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def read_inflight(path: Path) -> tuple[FoundCanaries, tuple[str, str]]:
    body = json.loads(path.read_text(encoding="utf-8"))
    users = tuple(body["user_ids"])
    stores = frozenset(body["store_ids"])
    tag = str(body["tag"])
    if not users or any(canary_tag(u) != tag for u in users):
        raise P7Refused("the in-flight file names a user id this module did not mint for its tag")
    if any(not sid.STORE_ID_RE.fullmatch(x) for x in stores):
        raise P7Refused("the in-flight file names a value that is not a store id")
    return FoundCanaries(tag=tag, users=users, store_ids=stores), (
        str(body["corpus_db"]),
        str(body["personal_db"]),
    )


def _finish(
    rec: dict[str, Any],
    corpus: Engine,
    pus: Engine,
    canaries: CanaryIds,
    guard: ProductionWriteGuard,
    errors: list[str],
) -> None:
    """The residue count (under the guard, signals masked by the caller) and the guard's ledger into ``rec``. A
    failing count is recorded by class name (NO READING), never lost."""
    try:
        left, audit = residue(corpus, pus, canaries)
        rec["p7_residue"], rec["p7_audit_rows_retained"] = left, audit
    except Exception as e:  # noqa: BLE001 - the record is written whatever failed
        rec["p7_residue"], rec["p7_audit_rows_retained"] = None, None
        errors.append(f"residue: {type(e).__name__}")
    rec["p7_teardown_errors"] = errors
    rec["p7_write_refusals"] = len(guard.refused)
    rec["p7_write_refused"] = guard.refused[:50]
    rec["p7_write_ledger"] = dict(sorted(guard.ledger.items()))


def run_production(ctx: P7Context) -> dict:
    """The whole production (or rehearsal) run: preflight (read-only), the in-flight file, then under the write
    guard: register, log the personas in, plant, the green legs, and ALWAYS (whatever was raised, a signal included)
    the wait for the API's ask threads, the teardown and the residue count, with SIGINT / SIGTERM / SIGHUP ignored.
    Returns the production record the card's P7 rule reads; the in-flight file is removed only when the residue is
    zero and the teardown reported no error."""
    canaries = ctx.canaries
    if ctx.plant_leak and not ctx.rehearsal:
        raise P7Refused("a planted leak is a rehearsal's control, never a production act")
    started = time.monotonic()
    facts, ctx.owner_store = preflight(
        ctx.corpus,
        ctx.pus,
        canaries,
        owner_user=ctx.owner_user,
        expected_dbs=ctx.expected_dbs,
        rehearsal=ctx.rehearsal,
    )
    owner_store = ctx.owner_store
    rec: dict[str, Any] = {
        "reading": "P7-production",
        "rehearsal": ctx.rehearsal,
        "deployed_sha": ctx.deployed_sha,
        "skips": 0,
        "skips_source": "the P7 runner is not a pytest run: nothing can skip",
        "tag": canaries.tag,
        **facts,
    }
    guard = ProductionWriteGuard(facts["corpus_db"], facts["personal_db"], canaries.stores)
    a = h.make_canaries(canaries.store_a, axis=11)
    b = h.make_canaries(canaries.store_b, axis=12)
    control = h.make_canaries(canaries.store_a, axis=13)
    errors: list[str] = []
    hits = _Hits()
    twins: list[h.Canaries] = []
    rec["p7_aborted"] = None
    rec["p7_planted_leak"] = ctx.plant_leak
    if ctx.inflight is not None:
        write_inflight(ctx.inflight, canaries, facts)
    gate = _SignalGate()
    with guard, gate:
        try:
            try:
                register(ctx.corpus, ctx.pus, canaries, guard, hash_password=ctx.hash_password)
                clients = {
                    persona: ctx.login(canaries.users[role], canaries.passwords[role], headers)
                    for persona, (role, headers) in PERSONAS.items()
                }
                with guard.step("seed"):
                    for c in (a, b):
                        with ctx.pus.begin() as conn:
                            seed_canary_store(conn, c)
                            h.seed_function_rows(conn, c)
                    if ctx.plant_leak:
                        # store A's texts inside store B and inside the stand-in owner store (rehearsal only):
                        # B's personas, B as a viewer and the owner viewer must all see a leak
                        twins = [planted_twin(a, b.store), planted_twin(a, owner_store)]
                        for twin in twins:
                            with ctx.pus.begin() as conn:
                                seed_canary_store(conn, twin)
                production_legs(
                    ctx, guard, clients, a, b, control, started=started, hits=hits, rec=rec
                )
                for client in clients.values():
                    client.post("/auth/logout")
            except BaseException as e:  # noqa: BLE001 - a signal or Ctrl-C included: the teardown runs, the record is kept
                gate.ignoring = True
                # the class name only: a database error's text may carry a value
                rec["p7_aborted"] = type(e).__name__
            finally:
                gate.ignoring = True
                left = wait_for_ask_threads(ctx.ask_thread_wait_s)
                if left:
                    errors.append(f"ask threads still running: {left}")
                for twin in twins[1:]:  # the canary-store twin goes with its store
                    errors.extend(teardown_twin(ctx.pus, twin, guard))
                errors.extend(teardown(ctx.corpus, ctx.pus, canaries, guard))
                _finish(rec, ctx.corpus, ctx.pus, canaries, guard, errors)
                for twin in twins[1:]:
                    rec["p7_residue"] = {
                        **(rec.get("p7_residue") or {}),
                        **twin_residue(ctx.pus, twin),
                    }
        except BaseException as e:  # noqa: BLE001 - a signal between the body and the teardown: still recorded
            rec["p7_aborted"] = rec.get("p7_aborted") or type(e).__name__
    rec["p7_signals_ignored"] = gate.ignored
    rec["p7_probe_errors"] = hits.errors  # always written (review r12 MAJOR-1)
    rec["p7_leaks"] = hits.leaks[:50]
    rec["p7_plane_trips"] = ctx.plane_trips() if ctx.plane_trips is not None else None
    rec["p7_wall_s"] = round(time.monotonic() - started, 1)
    residue_clean = isinstance(rec.get("p7_residue"), dict) and not any(rec["p7_residue"].values())
    if ctx.inflight is not None and residue_clean and not errors:
        ctx.inflight.unlink(missing_ok=True)
    return rec


def canary_tags(corpus: Engine) -> tuple[dict[str, list[str]], int]:
    """Read-only: the run tags of the canary users left in the registry (tag -> user ids), and how many
    ``pusp7-`` users do NOT have the minted form (never touched by a cleanup)."""
    users = _read(
        corpus,
        lambda c: sorted(
            c.execute(
                text("SELECT user_id FROM km.users WHERE starts_with(user_id, :p)"),
                {"p": CANARY_USER_PREFIX},
            ).scalars()
        ),
    )
    tags: dict[str, list[str]] = {}
    other = 0
    for u in users:
        t = canary_tag(u)
        if t is None:
            other += 1
        else:
            tags.setdefault(t, []).append(u)
    return tags, other


def find_canaries_by_tag(corpus: Engine, tag: str) -> FoundCanaries:
    """The canary users of ONE run (the exact minted form with ``tag``) and the stores they own (read-only).
    Personal rows of a store whose registry row is already gone are found only through the in-flight file."""
    users = canary_tags(corpus)[0].get(tag, [])
    stores = _read(
        corpus,
        lambda c: sorted(
            c.execute(
                text("SELECT store_id FROM km.stores WHERE owner_user_id = ANY(:u)"), {"u": users}
            ).scalars()
        ),
    )
    return FoundCanaries(tag=tag, users=tuple(users), store_ids=frozenset(stores))


def cleanup(
    corpus: Engine,
    pus: Engine,
    found: FoundCanaries,
    *,
    expected_dbs: tuple[str, str],
) -> dict[str, Any]:
    """Remove an earlier run's canaries (:func:`teardown` and :func:`residue`, under the guard, signals masked).
    Refuses when the engines do not name ``expected_dbs``, or when a store to clean is registered to a user this
    module did not mint (a store id absent from the registry is cleaned on the personal side only)."""
    names = (
        _read(corpus, lambda c: _one(c, "SELECT current_database()")),
        _read(pus, lambda c: _one(c, "SELECT current_database()")),
    )
    if names != tuple(expected_dbs):
        raise P7Refused(f"the engines name {names}, not {tuple(expected_dbs)}")
    owners = _read(
        corpus,
        lambda c: c.execute(
            text("SELECT owner_user_id FROM km.stores WHERE store_id = ANY(:s)"),
            {"s": sorted(found.stores)},
        )
        .scalars()
        .all(),
    )
    if any(str(o) not in found.users for o in owners):
        raise P7Refused(
            "a store to clean is registered to a user this module did not mint for this run"
        )
    guard = ProductionWriteGuard(names[0], names[1], found.stores)
    rec: dict[str, Any] = {"reading": "P7-cleanup", "tag": found.tag, "corpus_db": names[0]}
    rec["personal_db"] = names[1]
    gate = _SignalGate()
    gate.ignoring = True
    with guard, gate:
        errors = teardown(corpus, pus, found, guard)
        _finish(rec, corpus, pus, found, guard, errors)
    return rec


def planted_twin(of: h.Canaries, store: str) -> h.Canaries:
    """``of``'s canary TEXTS with fresh ids, to be planted inside ``store`` (the rehearsal's planted leak)."""
    ids = {k: str(uuid.uuid4()) for k in of.ids}
    ids["claim_id"] = "puscanary-claim-planted-" + uuid.uuid4().hex[:12]
    return h.Canaries(
        store=store, ids=ids, texts=dict(of.texts), sha256=uuid.uuid4().hex * 2, axis=of.axis
    )


def teardown_twin(pus: Engine, twin: h.Canaries, guard: ProductionWriteGuard) -> list[str]:
    """Remove a planted twin by its ids, in its store's scope (the rehearsal's stand-in owner store)."""
    try:
        with guard.step("teardown-planted"), pus.begin() as conn:
            h.scope(conn, twin.store)
            for t, col, kind in PLANTED_TWIN_ROWS:
                cast = "" if kind == "claim_id" else "CAST(:i AS uuid)"
                cond = f"{col} = :i" if not cast else f"{col} = {cast}"
                conn.execute(text(f"DELETE FROM km.{t} WHERE {cond}"), {"i": twin.ids[kind]})  # noqa: S608
    except Exception as e:  # noqa: BLE001 - reported; the residue count shows what is left
        return [f"planted twin: {type(e).__name__}"]
    return []


def twin_residue(pus: Engine, twin: h.Canaries) -> dict[str, int]:
    """Read-only: the planted twin's rows left in its store, by id."""

    def read(conn: Connection) -> dict[str, int]:
        h.scope(conn, twin.store)
        out = {}
        for t, col, kind in PLANTED_TWIN_ROWS:
            cond = f"{col} = :i" if kind == "claim_id" else f"{col} = CAST(:i AS uuid)"
            out[f"planted {t}"] = _one(
                conn,
                f"SELECT count(*) FROM km.{t} WHERE {cond}",
                {"i": twin.ids[kind]},  # noqa: S608
            )
        return out

    return _read(pus, read)


def p7_record(production: dict, lane: dict, *, lane_tree_sha: str) -> dict:
    """The composite record the card's ``gate_verdict_p7`` reads: the production record, the lane record (the
    worker sweep's record already merged with ``with_worker_record``), and both shas."""
    return {
        "reading": "P7",
        "deployed_sha": production.get("deployed_sha"),
        "lane_tree_sha": lane_tree_sha,
        "production": production,
        "lane": lane,
    }
