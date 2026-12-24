"""The request scope of Personal User Stores: ONE mechanism for every API route (PUS-T4.1;
docs/plans/session-142/pus/CONTRACTS.md C-C, section 3.1).

A scoped request is either on the corpus (``X-KM-Scope: corpus``, the default) or on the caller's OWN personal
store (``X-KM-Scope: mine``). The store is never named by the request: it is read from the registry (``km.stores``,
on the CORPUS engine) for the session user. This module holds the three parts every scoped route shares:

* the registry read and its two refusals (:func:`read_store`, :func:`usable_store`);
* the request binding (:func:`store_scope`): the request PLANE of ``km.common.db`` (so ``get_engine`` returns the
  ``km_personal`` engine) plus the request STORE, a ContextVar of this module;
* the engine side (:func:`personal_engine`): the API's ``km_personal`` engine with a ``begin`` listener that sets
  ``km.store`` for every transaction from the request store (``set_config(…, true)``: transaction-local, bound as a
  parameter). So a route's SQL is unchanged: on the personal plane row-level security scopes it to the caller's
  store, and a transaction begun with NO request store is refused by ``km.current_store()`` (fail closed).

A pool thread does not inherit a ContextVar: work handed to an executor on the request path is wrapped in
:func:`bind_request_scope`, which carries the plane AND the store (PUS-P4-H1). A thread that carries the plane but
not the store reaches ``km_personal`` unscoped and is refused there; it can never read another store.

Nothing here writes the store id into SQL text; the id travels as a bind parameter.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal

from sqlalchemy import Connection, Engine, event, text

from km.common import db
from km.common.config import cfg_value
from km.pus.store_id import is_store_id, store_dir

__all__ = [
    "DETAIL_NOT_ENABLED",
    "DETAIL_SWITCHED_OFF",
    "PAGE_IMAGE_PREFIX",
    "SCOPES",
    "SCOPE_HEADER",
    "ScopeRefused",
    "StoreRow",
    "bind_request_scope",
    "current_store_id",
    "parse_scope_header",
    "personal_engine",
    "read_store",
    "scope_engine_listener",
    "store_scope",
    "personal_root",
    "store_tree",
    "usable_store",
]

ScopeName = Literal["corpus", "mine"]

#: The request header that carries the scope (CONTRACTS 3.1). Never a body field, a query string or a path.
SCOPE_HEADER: Final = "X-KM-Scope"
SCOPES: Final[tuple[ScopeName, ...]] = ("corpus", "mine")
#: The two fixed 403 bodies of CONTRACTS 3.1.
DETAIL_NOT_ENABLED: Final = "personal store is not enabled"
DETAIL_SWITCHED_OFF: Final = "your personal store is switched off"

#: The always-personal page-image family (CONTRACTS 3.3): ``<prefix>/{sha256}/{page}.png``.
PAGE_IMAGE_PREFIX: Final = "/me/store/pages"

_STORE: ContextVar[str | None] = ContextVar("km_request_store", default=None)

_SET_STORE_SQL: Final = "SELECT set_config('km.store', %s, true)"


class ScopeRefused(Exception):
    """The caller may not enter scope ``mine``: ``detail`` is one of the two fixed bodies."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class StoreRow:
    """One registry row (``km.stores``), read on the corpus engine."""

    store_id: str
    owner_user_id: str
    enabled: bool
    quota_mb: int
    created_at: datetime | None
    frozen_at: datetime | None
    purge_requested_at: datetime | None
    purged_at: datetime | None

    @property
    def frozen(self) -> bool:
        return self.frozen_at is not None or not self.enabled

    @property
    def purge_requested(self) -> bool:
        return self.purge_requested_at is not None

    @property
    def usable(self) -> bool:
        """Enabled, not frozen, no purge requested: the only state in which scope ``mine`` is entered."""
        return not self.frozen and not self.purge_requested and self.purged_at is None


_READ_STORE_SQL = text(
    "SELECT store_id, owner_user_id, enabled, quota_mb, created_at, frozen_at, purge_requested_at, purged_at"
    "  FROM km.stores WHERE owner_user_id = :u"
)


def read_store(corpus_conn: Connection, user_id: str) -> StoreRow | None:
    """The user's registry row, or None. ``corpus_conn`` is a connection of the CORPUS engine: the registry is a
    corpus-global table (``km_personal`` carries it empty). One user has at most one row (migration 0073)."""
    row = corpus_conn.execute(_READ_STORE_SQL, {"u": user_id}).mappings().one_or_none()
    if row is None:
        return None
    return StoreRow(
        store_id=row["store_id"],
        owner_user_id=row["owner_user_id"],
        enabled=bool(row["enabled"]),
        quota_mb=int(row["quota_mb"]),
        created_at=row["created_at"],
        frozen_at=row["frozen_at"],
        purge_requested_at=row["purge_requested_at"],
        purged_at=row["purged_at"],
    )


def usable_store(row: StoreRow | None) -> StoreRow:
    """``row`` when scope ``mine`` may be entered with it, else :class:`ScopeRefused` with the fixed body."""
    if row is None:
        raise ScopeRefused(DETAIL_NOT_ENABLED)
    if not row.usable:
        raise ScopeRefused(DETAIL_SWITCHED_OFF)
    return row


def store_tree(toml: dict, store_id: str) -> Path:
    """The directory of one store's files: ``<[personal].root>/<the 32 hexadecimal characters>`` (CONTRACTS 1.4).
    Below it the corpus layout (``raw/``, ``derived/``) and the upload spool (``spool/``). The directory name
    comes only from ``km.pus.store_id.store_dir``, which refuses anything outside the grammar.

    ``[personal].root`` has NO default here: a personal path is never guessed. The key is part of the
    ``[personal]`` section the integration-branch owner applies with train T3 (CONTRACTS C-E); without it this
    raises ``ConfigError`` and nothing is read or written."""
    return personal_root(toml) / store_dir(store_id)


def personal_root(toml: dict) -> Path:
    """``[personal].root``, the root every store's directory is under (what lane E-DEL's file removal takes).
    No default: see :func:`store_tree`."""
    return Path(str(cfg_value(toml, "personal.root")))


def parse_scope_header(value: str | None) -> ScopeName:
    """The scope a request names: absent = ``corpus``; anything but the two values raises ``ValueError``."""
    if value is None:
        return "corpus"
    if value == "corpus":
        return "corpus"
    if value == "mine":
        return "mine"
    raise ValueError("unknown scope")


def current_store_id() -> str | None:
    """The store of the current request, or None on the corpus (and outside a request)."""
    return _STORE.get()


@contextmanager
def store_scope(store_id: str) -> Iterator[None]:
    """Run the body as a personal request on ``store_id``: the request plane becomes ``personal`` and the request
    store is set, for THIS context only. A value outside the store-id grammar is refused before anything is set
    (the refused value is not echoed)."""
    if not is_store_id(store_id):
        raise ValueError("not a personal store id")
    with db.request_plane("personal"):
        token = _STORE.set(store_id)
        try:
            yield
        finally:
            _STORE.reset(token)


def bind_request_scope[T, R](fn: Callable[[T], R]) -> Callable[[T], R]:
    """Wrap ``fn`` so it runs under the CALLER's request plane AND request store on whatever thread executes it
    (PUS-P4-H1). On the corpus plane with no store it returns ``fn`` unchanged, as ``bind_request_plane`` does."""
    store = _STORE.get()
    planed = db.bind_request_plane(fn)
    if store is None:
        return planed

    def bound(item: T) -> R:
        token = _STORE.set(store)
        try:
            return planed(item)
        finally:
            _STORE.reset(token)

    return bound


def scope_engine_listener(conn: Any) -> None:
    """The ``begin`` listener of the API's personal engine: set ``km.store`` for the transaction that is starting.

    Runs on the DBAPI connection (the SQLAlchemy connection is mid-begin), so the statement opens the driver's
    implicit transaction and the setting is local to it: it ends with the commit or the rollback, and a pooled
    connection carries nothing to its next user. With no request store nothing is set, and every store-scoped
    read or write of that transaction is refused by ``km.current_store()``."""
    store = _STORE.get()
    if store is None:
        return
    cursor = conn.connection.cursor()
    try:
        cursor.execute(_SET_STORE_SQL, (store,))
    finally:
        cursor.close()


def personal_engine() -> Engine:
    """The API's ``km_personal`` engine (app role, pool 3 and 2) with the scope listener installed once.

    Refused outside the personal plane: a corpus-scope request has no business on ``km_personal``."""
    if db.current_plane() != "personal":
        raise db.PlaneRoutingError(
            "personal_engine() outside a personal request: enter scope 'mine' first"
        )
    engine = db.get_engine("api")
    # Personal content never reaches a log (briefs section 4): a failed statement's text names no bound
    # parameter, so neither the traceback the server logs after a re-raised exception nor a worker thread's
    # log.exception carries the user's content (review r1 F3). A constraint violation's own DETAIL line can still
    # quote a column value: hide_parameters does not cover the server's message text.
    engine.hide_parameters = True
    if not event.contains(engine, "begin", scope_engine_listener):
        event.listen(engine, "begin", scope_engine_listener)
    return engine
