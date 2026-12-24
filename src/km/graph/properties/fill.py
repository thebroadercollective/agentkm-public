"""THE STORE-WIDE ACTS (DESIGN-KG 1.7, 2.2): map the wordings no document's job mapped, bring every fact's two columns to
what the table and the hide levers say, and forget the machine's decisions before a run is made again.

RECOMPUTE is the one act after a change of the hide list, of the confirmed wordings or of a mapping. It walks the store's
subjects in batches, one short transaction each (entity locks, the two columns, the clusters, the queued pages), reads the
facts as they stand, and changes only what differs: stopped anywhere it is run again, and run twice it changes nothing. A
merge can move a fact onto a subject the walk has already left, so it closes with a second walk over the facts by their own
ids, which no act changes (nor does any change a fact's language, wording, value type or value, all that the two columns
depend on). Two audit rows hold the policy it ran under, one at the start and one at the end: the newest says ``finished``,
and `km status` says when it is not, or when the levers or the confirmed wordings have moved since. It calls no model.

FORGET is for a run on a scratch copy that must replay no earlier decision (controller D-2246): the machine's rows go, the
confirmed wordings stay (they are the labelled check's, an input and not a decision of the run). It refuses on ``km``."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Connection, Engine, text

from km.graph.contract.levers import graph_levers
from km.graph.errors import ContractViolation
from km.graph.properties import hide, step, wordmap
from km.graph.properties.categories import LIST_VERSION
from km.graph.properties.mapper import Calls
from km.graph.properties.wording import WordingKey, fits, key_of

__all__ = ["FORGET_ACTION", "MAP_ACTION", "RECOMPUTE_ACTION", "forget", "map_store", "recompute"]

MAP_ACTION = "property.map_store"
RECOMPUTE_ACTION = "property.recompute"
FORGET_ACTION = wordmap.FORGET_ACTION
#: subjects a transaction; wordings between two commits of a model run
ENTITY_BATCH = 200
WORDING_BATCH = 800
#: facts a transaction of the closing walk
CLAIM_BATCH = 1000
_LOCK = "km.graph.properties"


@contextmanager
def _alone(conn: Connection) -> Iterator[None]:
    """One store-wide act at a time (a session lock: it spans the act's many transactions)."""
    got = conn.execute(text("SELECT pg_try_advisory_lock(hashtext(:k))"), {"k": _LOCK}).scalar_one()
    conn.commit()
    if not got:
        raise ContractViolation("another store-wide property act is running")
    try:
        yield
    finally:
        conn.rollback()
        conn.execute(text("SELECT pg_advisory_unlock(hashtext(:k))"), {"k": _LOCK})
        conn.commit()


def _personal() -> bool:
    from km.common.db import current_plane

    return current_plane() == "personal"


def recompute_on(
    conn: Connection, config: Any, *, actor: str, apply: bool, run: str, heartbeat: Any = None
) -> dict[str, Any]:
    """:func:`recompute` on a connection the caller opened with nothing in flight; it commits batch by batch."""
    levers = graph_levers(config.toml)
    policy = hide.hide_policy(levers, personal=_personal())
    table = wordmap.read_all(conn)
    labels, digest = wordmap.labels_digest(conn)
    conn.rollback()
    ran_under = {
        "run": run,
        "applied": apply,
        "hide": policy.record(),
        "labels": {"wordings": labels, "sha256": digest},
        "list_version": LIST_VERSION,
    }

    def say(finished: bool, **more: Any) -> dict[str, Any]:
        out = {**ran_under, "finished": finished, **more}
        if apply:
            with conn.begin():
                wordmap.audit(conn, actor=actor, action=RECOMPUTE_ACTION, ref=out)
        return out

    say(False)

    def rows(keys: Any) -> Mapping[WordingKey, wordmap.MapRow]:
        # a job may have mapped a wording, and written its facts, since the table was read
        table.update(wordmap.read_rows(conn, [k for k in keys if k not in table]))
        return table

    total = hide.Changes()

    def batch(where: str, params: dict[str, Any], nonce: str) -> None:
        with conn.begin():
            ch = hide.rewrite_claims(
                conn, where=where, params=params, rows=rows, policy=policy, apply=apply
            )
            if apply and ch.entities:
                ch.jobs = hide.queue_surfaces(conn, ch, levers, nonce=nonce)
        total.add(ch)
        if heartbeat is not None:
            heartbeat()

    ids = list(
        conn.execute(text("SELECT DISTINCT entity_id FROM km.claims ORDER BY entity_id")).scalars()
    )
    conn.rollback()
    for i in range(0, len(ids), ENTITY_BATCH):
        batch(hide.WHERE_ENTITIES, {"e": ids[i : i + ENTITY_BATCH]}, f"property-{run}")
    if apply:  # THE CLOSING WALK (module docstring)
        total.claims = total.unmapped = 0  # how many there are, not how often they were read
        after = ""
        while (last := _claim_after(conn, after)) is not None:
            batch(hide.WHERE_CLAIMS, {"a": after, "b": last}, f"property-{run}-close")
            after = last
    return say(apply, map_rows=len(table), facts=total.counts())


def _claim_after(conn: Connection, after: str) -> str | None:
    """The last fact of the closing walk's next batch, in id order; None at the end."""
    last = conn.execute(
        text(
            "SELECT max(x.claim_id) FROM (SELECT claim_id FROM km.claims WHERE claim_id > :a"
            " ORDER BY claim_id LIMIT :n) x"
        ),
        {"a": after, "n": CLAIM_BATCH},
    ).scalar()
    conn.rollback()
    return last


def recompute(engine: Engine, config: Any, *, actor: str, apply: bool) -> dict[str, Any]:
    with engine.connect() as conn, _alone(conn):
        return recompute_on(conn, config, actor=actor, apply=apply, run=str(uuid.uuid4()))


# --- the mapping of a whole store ---------------------------------------------------------------------------------------


def _store_wordings(conn: Connection) -> dict[WordingKey, int]:
    """Every wording in use and how many facts carry it."""
    out: dict[WordingKey, int] = {}
    for r in conn.execute(
        text(
            "SELECT language, attribute_surface, value_type, count(*) AS n FROM km.claims GROUP BY 1, 2, 3"
        )
    ):
        k = key_of(r.language, r.attribute_surface, r.value_type)
        out[k] = out.get(k, 0) + int(r.n)
    return out


def map_store(
    engine: Engine,
    config: Any,
    *,
    actor: str,
    apply: bool,
    remap: bool = False,
    llm: Any = None,
    progress: Callable[[dict[str, int]], None] | None = None,
) -> dict[str, Any]:
    """Map every wording in use that has no row (``remap``: every one whose row is the machine's), by the lever's method,
    committed :data:`WORDING_BATCH` wordings at a time, then recompute. Dry: what would be asked, by tier. Its audit row is
    the run record: the method, the counts, the calls made and that none of them could be answered from a cache."""
    method = step.method_of(config, personal=_personal())
    if not method.on:
        raise ContractViolation("[graph.property].method is off: nothing maps a wording")
    run, calls = str(uuid.uuid4()), Calls()
    with engine.connect() as conn, _alone(conn):
        used = _store_wordings(conn)
        have = wordmap.read_rows(conn, used)
        conn.rollback()
        todo = sorted(
            k
            for k in used
            if fits(k)
            and (
                not wordmap.is_hit(have.get(k))
                or (remap and (row := have.get(k)) is not None and row.method != wordmap.LABEL)
            )
        )
        rules_sha = None
        done = {"rule": 0, "model": 0, "unanswered": 0}
        for i in range(0, len(todo), WORDING_BATCH):
            part = todo[i : i + WORDING_BATCH]
            if apply:
                rows, counts, rules = step.answer(part, method, config=config, llm=llm, calls=calls)
                with conn.begin():
                    wordmap.insert_machine_rows(conn, rows, replace=remap)
            else:
                dry = step.Method(rules=method.rules)
                rows, counts, rules = step.answer(part, dry, config=config, llm=None)
                if method.mapper is not None:
                    named = 0
                    if rules is not None:
                        named = sum(
                            rules.read(k.norm_surface, k.language, k.value_type).named for k in part
                        )
                    counts = {"rule": named, "model": len(part) - named, "unanswered": 0}
            rules_sha = rules.sha256 if rules else None
            for name, n in counts.items():
                done[name] += n
            if progress is not None:
                progress(dict(done))
        out: dict[str, Any] = {
            "run": run,
            "applied": apply,
            "method": graph_levers(config.toml).property_method,
            "remap": remap,
            "list_version": LIST_VERSION,
            "rules_sha256": rules_sha,
            "wordings": {
                "in_use": len(used),
                "too_long_or_empty": sum(not fits(k) for k in used),
                "from_table": len(used) - len(todo) - sum(not fits(k) for k in used),
                **done,
            },
            "model_calls": calls.record(),
        }
        if apply:
            with conn.begin():
                wordmap.audit(conn, actor=actor, action=MAP_ACTION, ref=out)
            out["recompute"] = recompute_on(conn, config, actor=actor, apply=True, run=run)
    return out


# --- a run made again on a fresh copy -------------------------------------------------------------------------------------


def forget(engine: Engine, config: Any, *, actor: str, apply: bool) -> dict[str, Any]:
    """Take the machine's decisions out of the wording table of a SCRATCH copy, then recompute the claims' columns."""
    with engine.connect() as conn, _alone(conn):
        name = conn.execute(text("SELECT current_database()")).scalar_one()
        conn.rollback()
        if name in ("km", "km_personal"):
            raise ContractViolation(
                "the machine's mappings are forgotten on a scratch copy, never on the store of record"
            )
        where = {"l": wordmap.LABEL}
        out: dict[str, Any] = {"applied": apply, "database": name}
        with conn.begin():
            out["labels_kept"] = conn.execute(
                text("SELECT count(*) FROM km.property_map WHERE method = :l"), where
            ).scalar_one()
            out["rows"] = conn.execute(
                text("SELECT count(*) FROM km.property_map WHERE method <> :l"), where
            ).scalar_one()
            if apply:
                conn.execute(text("DELETE FROM km.property_map WHERE method <> :l"), where)
                wordmap.audit(conn, actor=actor, action=FORGET_ACTION, ref=out)
        if apply:
            run = str(uuid.uuid4())
            out["recompute"] = recompute_on(conn, config, actor=actor, apply=True, run=run)
    return out
