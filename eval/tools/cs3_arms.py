"""Codesplit Row 3-2 (session 130, lane CSBUILD; PLAN eval/reports/session-130/card3/PLAN-r5.txt Row 3-2, r3.2 2a-2d): the ARM
STORES on a restore-recipe CLONE of km (``km_codesplit``, docs/runbooks/restore.md section 3), built by the REAL chunk + embed
stage code with a per-arm cfg built IN PROCESS, snapshotted to a side schema, and SWAPPED into ``km.chunks`` per Row 4 leg.

NEVER ON km: every subcommand asserts ``current_database()`` == ``--expect-db`` (default ``km_codesplit``) and refuses ``km``
outright; the embed stage's own reads go through ``km.common.db.get_engine`` (``KM_DATABASE_URL``), so the CLI also asserts
that engine's database before the first write (an unset or empty KM_DATABASE_URL falls back to /etc/km/env = production).

Arms (the lever under test is ``[chunk] fence_split``; km.toml is never edited — the cfg is laid over IN PROCESS):
  OFF   the clone's STORED rows of the affected set, snapshotted at ``init`` (no build; report-only code drift)
  AA    rebuilt, fence_split false (today's chunker on today's code) — the contrast base
  AAp   AA' — rebuilt again, identical cfg: the BUILD replicate (re-embed, HNSW insert order)
  ON    fence_split true, T 256, carry 128 (the lever as it would ship)
  KW1   fence_split true, T 256, carry 0 (no prose carried; the in-process-only instrument shape, chunk.py
        ``require_valid_fence_split_toml`` refuses it in km.toml)
  KW2   fence_split true, T 1 (the floor ``fence_split_settings`` accepts: every code fence splits — PLAN "T 0"), carry 128
  T128  fence_split true, T 128, carry 128
  KW0   no build: ON's rows swapped in with ``retrievable`` FALSE on every chunk that overlaps a large fence (>= 256) of its
        document (the lists' ``big`` spans) — the lever's known-worse by construction (PLAN-r5 2.2b)

Subcommands (one transaction each unless stated):
  init      create schema ``codesplit_arms`` (chunks / arms / state), snapshot OFF, record the BASE checksum (every chunk row
            OUTSIDE the affected set + every document's status) — refuses if the schema exists
  superset  READ ONLY census: active non-code documents with a code fence >= --min-tokens BGE-M3 tokens (what KW2 / T128
            would re-chunk in production — a read-only RECORD; no build reads it since MAJOR-1)
  build     one arm over the AFFECTED SET ONLY (Fable csrow3 pre-exec r1 MAJOR-1: the ``--docs`` superset option is
            REMOVED — a build over a document outside the affected set re-chunks it in the live store with fresh chunk_ids,
            which moves the BASE checksum recorded at ``init``, so every later ``swap`` refuses): per document the
            production ``ChunkHandler`` prepare + commit (its own transaction, claims torn down as the stage does), then
            ``EmbedHandler`` prepare + commit (its own transaction), then the document's rows snapshotted under the arm in a
            SEPARATE, later transaction on the shard connection (MINOR-1: NOT atomic with the embed commit — a crash between
            the two leaves the document embedded but unsnapshotted; the rebuild's ``begin_arm`` deletes the partial arm and
            re-does every document). Documents run SERIALLY:
            R-122-24 admits one embed request in flight per ingestion embed engine, so the width is pinned
            ``BUILD_FANOUT_K`` = 1 (resolve_fanout_width's reading is logged beside it; OI-390 class S with that reason);
            the peak in-flight is logged. METER: every embed request (text batch / visual
            group) is counted; before a document's embed its PLANNED requests are checked against ``--hard-stop`` (PLAN-r5
            section 5: Row 3 = 3-2 + 4d + 4e = 7,350) minus ``--meter`` (the requests already spent) — over => REFUSE before
            the request. A document whose status moves (a gate quarantined it) REFUSES the arm. ``--rehearse``: the first
            document to its FIRST embed request, then stop (D-IMPL-285); nothing is snapshotted.
            METER ROWS (MINOR-2): each invocation appends a ``start`` row (calls 0, its pid + run id) BEFORE the first request
            and an ``end`` row (the CLIENT request count) in ``finally``. SIGKILL / OOM skips ``finally``: that run's start
            row stays UNSETTLED and the next ``build`` REFUSES until ``reconcile`` books the run's calls from the gateway
            ledger. The meter counts CLIENT requests (one ``embed_texts`` call = 1 whatever ``_post`` retried); the
            ledger's ATTEMPT count is the figure of record for the owner's "calls" — the build output prints both
            (``ledger_calls`` / ``ledger_attempts``, this pid's records). There is no per-document resume: a re-run
            re-builds (and re-spends) the whole arm.
  swap     one transaction: base checksum == the recorded one (else REFUSE, nothing written; ``--rehearse-refusal`` perturbs
            the RECORDED value in memory to show the refusal), claims torn down, the affected set's rows replaced by the
            arm's snapshot (same chunk_ids every swap, so labels by chunk stay valid), KW0's flip, the live checksum ==
            the side checksum (else REFUSE), state updated. Then ``VACUUM (ANALYZE) km.chunks`` (outside the transaction:
            dead HNSW / GIN entries of the replaced rows never crowd a later leg's ANN read).
  classkey  PLAN-r5 4b: the class key of every authored question on the AA store (read only; refuses another store)
  verify    the live affected-set checksum vs an arm's side checksum: PASS / FAIL (read only)
  state     the swap state (read only): what the capture driver's leg guard reads
  meter     the meter file (no database): calls spent, settled runs, UNSETTLED runs; ``--require-settled`` exits 3 on any
  reconcile book an UNSETTLED run (``--run-id``) from the gateway ledger (that run's pid, since its start row): one
            ``reconcile`` row with the ledger's call + attempt counts; ``--dry-run`` prints them only (no database)
Exit codes: 0 ok | 2 usage | 3 REFUSED. Counts only on stdout (no doc ids, no text).
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.engine import Connection

SCHEMA = "codesplit_arms"
#: arm -> the [chunk] fence_split* keys it is BUILT with (laid over km.toml in process)
ARM_LEVERS: dict[str, dict[str, Any]] = {
    "AA": {"fence_split": False},
    "AAp": {"fence_split": False},
    "ON": {"fence_split": True, "fence_split_min_tokens": 256, "fence_split_carry_tokens": 128},
    "KW1": {"fence_split": True, "fence_split_min_tokens": 256, "fence_split_carry_tokens": 0},
    "KW2": {"fence_split": True, "fence_split_min_tokens": 1, "fence_split_carry_tokens": 128},
    "T128": {"fence_split": True, "fence_split_min_tokens": 128, "fence_split_carry_tokens": 128},
}
SWAP_ARMS = ("OFF", *ARM_LEVERS, "KW0")
#: PLAN-r5 section 5 HARD STOPS: Row 3 (3-2 + 4d + 4e) 7,350 requests
ROW3_HARD_STOP = 7350
#: R-122-24 one embed request in flight per ingestion engine: the arm build runs serially (Fable csbuild r1 MINOR-3)
BUILD_FANOUT_K = 1
REFUSED_DBS = ("km",)


class ArmsRefused(RuntimeError):
    """A pre-condition does not hold; nothing (more) was written."""


class Stages(Protocol):
    def chunk(self, doc_id: str) -> Mapping[str, Any]: ...

    def embed(self, doc_id: str, stop_after: int | None = None) -> int: ...


# ---------------------------------------------------------------------------------------------------------------------
# pure pieces
# ---------------------------------------------------------------------------------------------------------------------


def arm_toml(toml: Mapping[str, Any], arm: str) -> dict[str, Any]:
    """km.toml (as the stage reads it) with ONLY the arm's [chunk] fence_split* keys laid over; never mutates ``toml``."""
    if arm not in ARM_LEVERS:
        raise ArmsRefused(
            f"arm {arm!r} is not a built arm ({sorted(ARM_LEVERS)}); OFF / KW0 are swap-only"
        )
    cfg = copy.deepcopy(dict(toml))
    cfg.setdefault("chunk", {})
    cfg["chunk"] = {**cfg["chunk"], **ARM_LEVERS[arm]}
    return cfg


def planned_requests(n_text: int, n_visual: int, batch: int, group: int) -> int:
    """The embed requests one document costs: ceil(text / batch) + ceil(visual / group) (embed.py's request shapes)."""
    return -(-n_text // max(1, batch)) + -(-n_visual // max(1, group))


def overlaps_big(start: int, end: int, big: Sequence[Sequence[int]]) -> bool:
    return any(max(int(start), int(s)) < min(int(end), int(e)) for s, e, *_ in big)


# ---------------------------------------------------------------------------------------------------------------------
# database pieces (every function runs inside the CALLER's transaction; the CLI commits)
# ---------------------------------------------------------------------------------------------------------------------


def assert_db(conn: Connection, expect_db: str) -> None:
    db = str(conn.execute(text("SELECT current_database()")).scalar_one())
    if db in REFUSED_DBS or expect_db in REFUSED_DBS:
        raise ArmsRefused(
            f"current_database() {db!r}: the arm stores are built on a CLONE, never on km"
        )
    if db != expect_db:
        raise ArmsRefused(f"current_database() {db!r} != --expect-db {expect_db!r}")


def _cols(conn: Connection) -> list[str]:
    rows = conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'km' AND table_name = 'chunks'"
            " AND is_generated = 'NEVER' ORDER BY ordinal_position"
        )
    ).all()
    return [str(r[0]) for r in rows]


def _schema_exists(conn: Connection) -> bool:
    return bool(
        conn.execute(
            text("SELECT count(*) FROM pg_namespace WHERE nspname = :s"), {"s": SCHEMA}
        ).scalar_one()
    )


_ROW = (
    "concat_ws(',', c.chunk_id, c.doc_id, c.seq, c.kind, c.char_start, c.char_end, {retr}, c.extract_eligible,"
    " md5(c.text), md5(coalesce(c.embedding::text, '')), md5(coalesce(c.embedding_v::text, '')))"
)


def base_checksum(conn: Connection, affected: Sequence[str]) -> str:
    """Every chunk row OUTSIDE the affected set (ids, spans, flags, text md5, embedded_at, vector presence) + every
    document's status: what no swap may move."""
    aff = [uuid.UUID(str(d)) for d in affected]
    rows = conn.execute(
        text(
            "SELECT md5(coalesce(string_agg(concat_ws(',', c.chunk_id, c.doc_id, c.seq, c.char_start, c.char_end,"
            " c.retrievable, c.extract_eligible, md5(c.text), c.embedded_at, c.embedding IS NULL,"
            " c.embedding_v IS NULL), '|' ORDER BY c.chunk_id), '')) FROM km.chunks c"
            " WHERE NOT (c.doc_id = ANY(:aff))"
        ),
        {"aff": aff},
    ).scalar_one()
    docs = conn.execute(
        text(
            "SELECT md5(coalesce(string_agg(d.doc_id::text || ':' || d.status::text, '|' ORDER BY d.doc_id), ''))"
            " FROM km.documents d"
        )
    ).scalar_one()
    return f"{rows}:{docs}"


def live_checksum(conn: Connection, affected: Sequence[str]) -> tuple[str, int]:
    aff = [uuid.UUID(str(d)) for d in affected]
    row = conn.execute(
        text(
            f"SELECT md5(coalesce(string_agg({_ROW.format(retr='c.retrievable')}, '|' ORDER BY c.chunk_id), '')),"
            " count(*) FROM km.chunks c WHERE c.doc_id = ANY(:aff)"
        ),
        {"aff": aff},
    ).one()
    return str(row[0]), int(row[1])


def side_checksum(conn: Connection, src: str, drop: Sequence[str] = ()) -> tuple[str, int]:
    retr = "CASE WHEN c.chunk_id = ANY(:drop) THEN false ELSE c.retrievable END"
    row = conn.execute(
        text(
            f"SELECT md5(coalesce(string_agg({_ROW.format(retr=retr)}, '|' ORDER BY c.chunk_id), '')), count(*)"
            f" FROM {SCHEMA}.chunks c WHERE c.arm = :a"
        ),
        {"a": src, "drop": [uuid.UUID(str(x)) for x in drop]},
    ).one()
    return str(row[0]), int(row[1])


def read_state(conn: Connection) -> dict[str, Any]:
    if not _schema_exists(conn):
        raise ArmsRefused(f"schema {SCHEMA} does not exist: run `init` first")
    row = conn.execute(
        text(
            f"SELECT arm, base_checksum, live_checksum, affected, updated_at::text FROM {SCHEMA}.state WHERE id = 1"
        )
    ).one()
    built = [
        str(r[0]) for r in conn.execute(text(f"SELECT arm FROM {SCHEMA}.arms ORDER BY arm")).all()
    ]
    return {
        "arm": str(row[0]),
        "base_checksum": str(row[1]),
        "live_checksum": str(row[2]),
        "affected": list(row[3]),
        "updated_at": str(row[4]),
        "built": built,
    }


def init_store(conn: Connection, lists: Mapping[str, Any], *, expect_db: str) -> dict[str, Any]:
    assert_db(conn, expect_db)
    if _schema_exists(conn):
        raise ArmsRefused(
            f"schema {SCHEMA} already initialised on this clone (drop the clone to restart)"
        )
    affected = sorted(str(d) for d in lists["affected"])
    conn.execute(text(f"CREATE SCHEMA {SCHEMA}"))
    conn.execute(
        text(f"CREATE TABLE {SCHEMA}.chunks (arm text NOT NULL, LIKE km.chunks INCLUDING DEFAULTS)")
    )
    conn.execute(text(f"CREATE INDEX ON {SCHEMA}.chunks (arm, doc_id)"))
    conn.execute(
        text(
            f"CREATE TABLE {SCHEMA}.arms (arm text PRIMARY KEY, built_at timestamptz NOT NULL DEFAULT now(),"
            " documents int NOT NULL, chunks int NOT NULL, requests int NOT NULL, cfg jsonb NOT NULL,"
            " side_checksum text NOT NULL)"
        )
    )
    conn.execute(
        text(
            f"CREATE TABLE {SCHEMA}.state (id int PRIMARY KEY CHECK (id = 1), arm text NOT NULL,"
            " base_checksum text NOT NULL, live_checksum text NOT NULL, affected jsonb NOT NULL,"
            " updated_at timestamptz NOT NULL DEFAULT now())"
        )
    )
    n = _snapshot(conn, "OFF", affected)
    side, _ = side_checksum(conn, "OFF")
    conn.execute(
        text(
            f"INSERT INTO {SCHEMA}.arms (arm, documents, chunks, requests, cfg, side_checksum)"
            " VALUES ('OFF', :d, :n, 0, CAST(:cfg AS jsonb), :s)"
        ),
        {"d": len(affected), "n": n, "cfg": json.dumps({"stored": True}), "s": side},
    )
    base = base_checksum(conn, affected)
    live, _ = live_checksum(conn, affected)
    conn.execute(
        text(
            f"INSERT INTO {SCHEMA}.state (id, arm, base_checksum, live_checksum, affected)"
            " VALUES (1, 'OFF', :b, :l, CAST(:a AS jsonb))"
        ),
        {"b": base, "l": live, "a": json.dumps(affected)},
    )
    return {"affected": len(affected), "off_chunks": n, "base_checksum": base}


def _snapshot(conn: Connection, arm: str, docs: Sequence[str]) -> int:
    cols = ", ".join(_cols(conn))
    res = conn.execute(
        text(
            f"INSERT INTO {SCHEMA}.chunks (arm, {cols}) SELECT :a, {cols} FROM km.chunks WHERE doc_id = ANY(:d)"
        ),
        {"a": arm, "d": [uuid.UUID(str(x)) for x in docs]},
    )
    return int(res.rowcount or 0)


def _status(conn: Connection, doc_id: str) -> str:
    return str(
        conn.execute(
            text("SELECT status::text FROM km.documents WHERE doc_id = CAST(:d AS uuid)"),
            {"d": doc_id},
        ).scalar_one()
    )


class Meter:
    """The Row 3 request meter, shared by every document shard of a build (thread-safe): a document's PLANNED requests are
    RESERVED before its first request and settled to the actual count after; a reservation past the stop REFUSES."""

    def __init__(self, spent: int, stop: int) -> None:
        self._lock = threading.Lock()
        self.spent, self.stop, self.reserved = int(spent), int(stop), 0
        self.this_build = 0

    def reserve(self, n: int) -> None:
        with self._lock:
            if self.spent + self.reserved + n > self.stop:
                raise ArmsRefused(
                    f"hard stop: {self.spent} spent + {self.reserved} reserved + {n} planned > {self.stop}"
                    " — no request sent"
                )
            self.reserved += n

    def settle(self, reserved: int, actual: int) -> None:
        with self._lock:
            self.reserved -= reserved
            self.spent += actual
            self.this_build += actual


def begin_arm(conn: Connection, arm: str, *, expect_db: str) -> None:
    assert_db(conn, expect_db)
    if arm not in ARM_LEVERS:
        raise ArmsRefused(f"arm {arm!r} is not a built arm")
    if conn.execute(
        text(f"SELECT count(*) FROM {SCHEMA}.arms WHERE arm = :a"), {"a": arm}
    ).scalar_one():
        raise ArmsRefused(f"arm {arm} is already built on this clone")
    conn.execute(
        text(f"DELETE FROM {SCHEMA}.chunks WHERE arm = :a"), {"a": arm}
    )  # a partial earlier build


def build_docs(
    conn: Connection,
    arm: str,
    docs: Sequence[str],
    *,
    stages: Stages,
    meter: Meter,
    rehearse: bool = False,
    commit: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """One shard of an arm build: per document chunk -> reserve its planned requests -> embed -> status check -> snapshot."""
    rep: dict[str, Any] = {"documents": 0, "requests": 0}
    for doc in docs:
        before = _status(conn, doc)
        commit()  # end the read so the stage's own transactions see a fresh snapshot
        planned = int(stages.chunk(doc).get("requests_planned", 0))
        meter.reserve(planned)
        n = 0
        try:
            n = stages.embed(doc, stop_after=1) if rehearse else stages.embed(doc)
        finally:
            meter.settle(planned, n)
        rep["requests"] += n
        if rehearse:
            rep["rehearsal"] = "stopped after the first embed request"
            return rep
        after = _status(conn, doc)
        if after != before:
            raise ArmsRefused(
                f"a document's status moved {before} -> {after} during the {arm} build"
            )
        _snapshot(conn, arm, [doc])
        commit()
        rep["documents"] += 1
    return rep


def finish_arm(conn: Connection, arm: str, *, documents: int, requests: int) -> dict[str, Any]:
    side, n = side_checksum(conn, arm)
    conn.execute(
        text(
            f"INSERT INTO {SCHEMA}.arms (arm, documents, chunks, requests, cfg, side_checksum)"
            " VALUES (:a, :d, :n, :r, CAST(:cfg AS jsonb), :s)"
        ),
        {
            "a": arm,
            "d": documents,
            "n": n,
            "r": requests,
            "cfg": json.dumps(ARM_LEVERS[arm]),
            "s": side,
        },
    )
    return {
        "arm": arm,
        "documents": documents,
        "chunks": n,
        "requests": requests,
        "side_checksum": side,
    }


def build_arm(
    conn: Connection,
    arm: str,
    docs: Sequence[str],
    *,
    stages: Stages,
    expect_db: str,
    meter_used: int,
    hard_stop: int,
    rehearse: bool = False,
    commit: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """Serial build of one arm (the CLI runs ``build_docs`` over document shards in parallel). See the module docstring."""
    begin_arm(conn, arm, expect_db=expect_db)
    commit()
    meter = Meter(meter_used, hard_stop)
    rep = build_docs(conn, arm, docs, stages=stages, meter=meter, rehearse=rehearse, commit=commit)
    if rehearse:
        return {"arm": arm, **rep}
    out = finish_arm(conn, arm, documents=rep["documents"], requests=rep["requests"])
    commit()
    return out


def kw0_drop(conn: Connection, lists: Mapping[str, Any]) -> list[str]:
    """ON's snapshot chunks that overlap a large fence of their document (the lists' ``big`` spans)."""
    big = {str(k): v for k, v in (lists.get("big") or {}).items()}
    rows = conn.execute(
        text(
            f"SELECT chunk_id::text, doc_id::text, char_start, char_end FROM {SCHEMA}.chunks WHERE arm = 'ON'"
        )
    ).all()
    return sorted(
        str(r[0]) for r in rows if overlaps_big(int(r[2]), int(r[3]), big.get(str(r[1]), []))
    )


def swap(
    conn: Connection,
    arm: str,
    *,
    expect_db: str,
    lists: Mapping[str, Any] | None = None,
    rehearse_refusal: bool = False,
) -> dict[str, Any]:
    assert_db(conn, expect_db)
    if arm not in SWAP_ARMS:
        raise ArmsRefused(f"arm {arm!r} not in {SWAP_ARMS}")
    st = read_state(conn)
    src = "ON" if arm == "KW0" else arm
    if src not in st["built"]:
        raise ArmsRefused(f"arm {src} is not built on this clone (built: {st['built']})")
    drop: list[str] = []
    if arm == "KW0":
        if not lists or not lists.get("big"):
            raise ArmsRefused("KW0 needs the lists' large-fence spans (--lists)")
        drop = kw0_drop(conn, lists)
    recorded = st["base_checksum"] + (":rehearsal-perturbed" if rehearse_refusal else "")
    now = base_checksum(conn, st["affected"])
    if now != recorded:
        raise ArmsRefused(
            "base checksum differs from the recorded one: the store outside the affected set moved"
        )
    from km.claims.reextract import teardown_doc_claims

    for d in st["affected"]:
        teardown_doc_claims(conn, uuid.UUID(str(d)), actor="system:cs3-swap")
    aff = [uuid.UUID(str(d)) for d in st["affected"]]
    conn.execute(text("DELETE FROM km.chunks WHERE doc_id = ANY(:aff)"), {"aff": aff})
    cols = ", ".join(_cols(conn))
    conn.execute(
        text(f"INSERT INTO km.chunks ({cols}) SELECT {cols} FROM {SCHEMA}.chunks WHERE arm = :a"),
        {"a": src},
    )
    if drop:
        conn.execute(
            text("UPDATE km.chunks SET retrievable = false WHERE chunk_id = ANY(:ids)"),
            {"ids": [uuid.UUID(x) for x in drop]},
        )
    live, n = live_checksum(conn, st["affected"])
    side, n_side = side_checksum(conn, src, drop)
    if (live, n) != (side, n_side):
        raise ArmsRefused(
            f"after the swap the live checksum ({n} rows) != the {arm} snapshot's ({n_side} rows)"
        )
    if base_checksum(conn, st["affected"]) != st["base_checksum"]:
        raise ArmsRefused("the swap moved a row outside the affected set")
    conn.execute(
        text(
            f"UPDATE {SCHEMA}.state SET arm = :a, live_checksum = :l, updated_at = now() WHERE id = 1"
        ),
        {"a": arm, "l": live},
    )
    return {
        "verdict": "PASS",
        "arm": arm,
        "chunks": n,
        "kw0_unreachable": len(drop),
        "live_checksum": live,
    }


def verify(conn: Connection, arm: str, lists: Mapping[str, Any] | None = None) -> str:
    st = read_state(conn)
    src = "ON" if arm == "KW0" else arm
    drop = kw0_drop(conn, lists or {}) if arm == "KW0" else []
    live = live_checksum(conn, st["affected"])
    side = side_checksum(conn, src, drop)
    return "PASS" if live == side and side[1] > 0 else "FAIL"


FIRST_CLASS_EVIDENCE = ("en", "ru", "zh", "es")


def class_key(qlang: str, langs: Sequence[str]) -> str:
    """PLAN-r5 4b (R-129-10, pinned): the evidence language = the STORED chunk language of the chunks carrying the gold CODE
    span (the majority; a tie, ``mixed``, ``und`` or none -> P2), then R-114-5/6/8/9: en -> {en, ru, zh, es} = P1; en ->
    anything else = P2; non-en -> non-en = P2; non-en -> en = P3."""
    from collections import Counter

    counts = Counter(str(x) for x in langs)
    if not counts:
        return "P2"
    top = counts.most_common()
    if len(top) > 1 and top[0][1] == top[1][1]:
        return "P2"
    ev = top[0][0]
    if ev in ("mixed", "und"):
        return "P2"
    if qlang == "en":
        return "P1" if ev in FIRST_CLASS_EVIDENCE else "P2"
    return "P3" if ev == "en" else "P2"


def class_keys(
    conn: Connection, pack: Sequence[Mapping[str, Any]], *, expect_db: str
) -> dict[str, str]:
    """The class key of every pack question, computed ONCE on the AA store (the swap state must read AA)."""
    assert_db(conn, expect_db)
    st = read_state(conn)
    if st["arm"] != "AA":
        raise ArmsRefused(
            f"the class key is computed on the AA store; the clone has {st['arm']!r} swapped in"
        )
    out: dict[str, str] = {}
    for item in pack:
        langs: list[str] = []
        for j in item.get("judgments", []):
            if int(j.get("grade", 0)) < 2 or j.get("need_kind") != "code":
                continue
            rows = conn.execute(
                text(
                    "SELECT coalesce(language, 'und') FROM km.chunks WHERE doc_id = CAST(:d AS uuid)"
                    " AND char_start < :e AND char_end > :s AND retrievable AND NOT graphic_dropped"
                ),
                {"d": str(j["doc_id"]), "s": int(j["char_start"]), "e": int(j["char_end"])},
            ).all()
            langs += [str(r[0]) for r in rows]
        qlang = str(item.get("pair") or "").partition("-")[0]
        out[str(item["id"])] = class_key(qlang, langs)
    return out


# ---------------------------------------------------------------------------------------------------------------------
# the production stages (the live path: exercised to its first plane call by the Row 3-2 rehearsal, never by a test)
# ---------------------------------------------------------------------------------------------------------------------


class RehearsalStop(RuntimeError):
    """Raised by the counting client after the rehearsal's first embed request returned."""


class CountingLLM:
    """Wraps the cache-busting-irrelevant embed client: counts every embed REQUEST (one ``embed_texts`` outer batch = one
    request since plan EMBEDCAP; one ``embed_visual_images`` group = one request) and the peak in flight (OI-390)."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self.requests = 0
        self.in_flight = 0
        self.peak = 0
        self.stop_after: dict[int, int] = {}
        #: Fable csbuild r1 MINOR-3: the CALLING thread's own request count — a document's settle reads this, never the
        #: global counter (which at k > 1 absorbs the other shards' requests and inflates the meter ~k-fold)
        self._local = threading.local()

    def thread_requests(self) -> int:
        return int(getattr(self._local, "n", 0))

    def _count(self, fn: Callable[..., Any], *a: Any, **kw: Any) -> Any:
        with self._lock:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
        try:
            out = fn(*a, **kw)
        finally:
            with self._lock:
                self.in_flight -= 1
                self.requests += 1
            self._local.n = self.thread_requests() + 1
        tid = threading.get_ident()
        if tid in self.stop_after:
            self.stop_after[tid] -= 1
            if self.stop_after[tid] <= 0:
                raise RehearsalStop("rehearsal: stopped after the first embed request")
        return out

    def embed_texts(self, *a: Any, **kw: Any) -> Any:
        kw.pop("on_slice", None)
        return self._count(self._inner.embed_texts, *a, **kw)

    def embed_visual_images(self, *a: Any, **kw: Any) -> Any:
        return self._count(self._inner.embed_visual_images, *a, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class ProdStages:
    """The production ``chunk`` and ``embed`` handlers with the arm's cfg (``arm_toml``), each in its OWN committed
    transaction on the clone (the embed stage's prepare reads the committed chunk rows through ``get_engine``)."""

    def __init__(self, engine: Any, cfg: Any, llm: CountingLLM) -> None:
        from km.orchestrator.core import StageContext

        self.engine, self.cfg, self.llm = engine, cfg, llm
        paths = cfg.paths or {}
        self.ctx = StageContext(
            config=cfg,
            llm=llm,  # pyright: ignore[reportArgumentType]
            derived_dir=Path(paths.get("derived", "/srv/km/derived")),
            raw_dir=Path(paths.get("raw", "/srv/km/raw")),
            heartbeat=lambda: None,
        )

    def _job(self, stage: str, doc_id: str) -> Any:
        from km.orchestrator.core import Job

        return Job(
            job_id=0, stage=stage, doc_id=uuid.UUID(doc_id), payload={}, attempts=1, priority=5
        )

    def chunk(self, doc_id: str) -> Mapping[str, Any]:
        from km.common.llm import (
            VISUAL_EMBED_GROUP,
            configured_embed_batch,
            embed_request_payload,
            embed_text_sentinels,
        )
        from km.ingest.chunk import ChunkHandler

        h, job = ChunkHandler(), self._job("chunk", doc_id)
        prep = h.prepare(job, self.ctx)
        with self.engine.begin() as conn:
            res = h.commit(conn, job, self.ctx, prep)
        if res.reason_code:
            raise ArmsRefused(
                f"the chunk stage returned {res.reason_code} (a gate fired) on a document of the set"
            )
        drafts = [d for d in prep.drafts if not d.graphic_dropped]
        n_vis = sum(1 for d in drafts if d.kind == "visual")
        batch = embed_request_payload(
            configured_embed_batch(self.cfg), embed_text_sentinels(self.cfg)
        )
        return {"requests_planned": planned_requests(len(drafts), n_vis, batch, VISUAL_EMBED_GROUP)}

    def embed(self, doc_id: str, stop_after: int | None = None) -> int:
        from km.ingest.embed import EmbedHandler

        h, job = EmbedHandler(), self._job("embed", doc_id)
        tid = threading.get_ident()
        before = self.llm.thread_requests()
        if stop_after:
            self.llm.stop_after[tid] = stop_after
        try:
            prep = h.prepare(job, self.ctx)
        except RehearsalStop:
            return self.llm.thread_requests() - before
        finally:
            self.llm.stop_after.pop(tid, None)
        with self.engine.begin() as conn:
            res = h.commit(conn, job, self.ctx, prep)
        if res.reason_code:
            raise ArmsRefused(
                f"the embed stage returned {res.reason_code} (Gate D) on a document of the set"
            )
        return self.llm.thread_requests() - before


def superset_census(
    conn: Connection, cfg_toml: Mapping[str, Any], derived: Path, min_tokens: int
) -> list[str]:
    """READ ONLY: active non-code documents with >= 1 CODE fence of >= ``min_tokens`` BGE-M3 tokens (c2_corpus_r5's
    affected predicate at another threshold)."""
    from km.common.config import count_tokens, get_tokenizer
    from km.common.spanmap import canon_paths, read_canon_file
    from km.ingest.fences import scan_fences

    tok = get_tokenizer(dict(cfg_toml))
    out: list[str] = []
    last = "00000000-0000-0000-0000-000000000000"
    while True:
        rows = conn.execute(
            text(
                "SELECT doc_id::text, sha256, source_type::text, status::text FROM km.documents"
                " WHERE doc_id > CAST(:last AS uuid) ORDER BY doc_id LIMIT 50"
            ),
            {"last": last},
        ).all()
        if not rows:
            return out
        for doc_id, sha, st, status in rows:
            last = str(doc_id)
            if status != "active" or st == "code":
                continue
            cp, _ = canon_paths(derived, str(sha))
            if not cp.exists():
                continue
            canon = read_canon_file(cp)
            if any(
                f.kind == "code" and count_tokens(canon[f.start : f.end], tok) >= min_tokens
                for f in scan_fences(canon)
            ):
                out.append(str(doc_id))


# ---------------------------------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------------------------------


def _engine(expect_db: str) -> Any:
    from km.common.db import get_engine

    eng = get_engine()
    with eng.connect() as c:
        assert_db(c, expect_db)
    return eng


def _read_only(conn: Connection, expect_db: str) -> None:
    conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
    assert_db(conn, expect_db)


def _lists(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _meter(path: Path) -> int:
    if not path.is_file():
        return 0
    return sum(
        int(json.loads(ln).get("calls", 0)) for ln in path.read_text().splitlines() if ln.strip()
    )


def _meter_add(path: Path, row: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(row), sort_keys=True) + "\n")


def meter_status(path: Path) -> dict[str, Any]:
    """The meter file read whole (no database): calls spent, settled runs, and the UNSETTLED runs — a ``start`` row whose
    ``run_id`` has no ``end`` / ``reconcile`` row (the invocation died before its ``finally``: SIGKILL / OOM). Rows written
    before the start/end protocol carry no ``phase`` and count as settled."""
    rows = (
        [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        if path.is_file()
        else []
    )
    starts = {str(r["run_id"]): r for r in rows if r.get("phase") == "start"}
    closed = {str(r["run_id"]) for r in rows if r.get("phase") in ("end", "reconcile")}
    open_runs = [
        {k: starts[i].get(k) for k in ("run_id", "pid", "utc", "step")}
        for i in sorted(starts)
        if i not in closed
    ]
    return {
        "calls": sum(int(r.get("calls", 0)) for r in rows),
        "rows": len(rows),
        "settled": sum(1 for r in rows if r.get("phase") in ("end", "reconcile")),
        "unsettled": open_runs,
    }


def require_settled(path: Path) -> None:
    st = meter_status(path)
    if st["unsettled"]:
        r = st["unsettled"][0]
        raise ArmsRefused(
            f"the meter has {len(st['unsettled'])} UNSETTLED run(s) (a build died before its settle row: SIGKILL / OOM) —"
            f" run_id {r['run_id']} pid {r['pid']} ({r['step']}): book it from the gateway ledger first:"
            f" cs3_arms.py reconcile --meter {path} --run-id {r['run_id']}"
        )


def ledger_counts(records: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """One pid's gateway-ledger records -> CALLS (an attempt that ended its call: ``ok``, or ``final``) and ATTEMPTS
    (every record, retries included — the figure of record for the owner's "calls", Fable csrow3 r1 MINOR-2)."""
    calls = sum(1 for r in records if r.get("outcome") == "ok" or bool(r.get("final")))
    return {"ledger_calls": calls, "ledger_attempts": len(records)}


def reconcile_run(
    path: Path, run_id: str, *, ledger_root: Path, dry_run: bool = False
) -> dict[str, Any]:
    """Book an UNSETTLED run from the gateway ledger (its pid, from its start row's utc on)."""
    from ledger_outage import read_records

    st = meter_status(path)
    hit = [r for r in st["unsettled"] if str(r["run_id"]) == run_id]
    if not hit:
        raise ArmsRefused(f"run_id {run_id} is not an UNSETTLED run of {path}")
    run = hit[0]
    recs = read_records(ledger_root, since=float(run["utc"]), pids=[int(run["pid"])])
    counts = ledger_counts(recs)
    row = {
        "step": f"{run['step']} RECONCILED from the gateway ledger",
        "phase": "reconcile",
        "run_id": run_id,
        "pid": run["pid"],
        "calls": counts["ledger_calls"],
        "attempts": counts["ledger_attempts"],
        "utc": round(time.time(), 1),
    }
    if not dry_run:
        _meter_add(path, row)
    return {
        **row,
        "dry_run": dry_run,
        "ledger": str(ledger_root),
        "note": "a LOWER bound when the run died with ledger records still buffered (gateway_ledger FLUSH_EVERY)",
    }


def cmd_build(a: argparse.Namespace) -> int:
    import dataclasses
    import os
    from concurrent.futures import ThreadPoolExecutor

    from km.common import gateway_ledger
    from km.common.config import effective_config, embed_text_model, embed_visual_model, load_config
    from km.common.llm import LLMClient
    from km.evalx.adapters_live_retrieval import resolve_fanout_width

    eng = _engine(a.expect_db)
    base_cfg = load_config()
    with eng.connect() as c:
        toml = effective_config(c, base_cfg.toml)
    phase = str((toml.get("system") or {}).get("phase", "ingestion"))
    if phase != "ingestion":
        raise ArmsRefused(
            f"[system].phase is {phase!r}: the arm stores embed with the INGESTION embed aliases"
        )
    cfg = dataclasses.replace(base_cfg, toml=arm_toml(toml, a.arm))
    lists = _lists(a.lists)
    # MAJOR-1: the AFFECTED set only — a document outside it would move the base checksum every swap refuses on
    docs = sorted(map(str, lists["affected"]))
    meter_path = Path(a.meter)
    require_settled(
        meter_path
    )  # MINOR-2: a run that died unsettled is booked from the ledger before any new spend
    llm = CountingLLM(LLMClient(cfg, purpose=gateway_ledger.PURPOSE_EVAL))
    aliases = [embed_text_model(cfg.toml), embed_visual_model(cfg.toml)]
    k_resolved, caps, mode = resolve_fanout_width(aliases, dict(cfg.toml), a.fanout_k)
    # the ruled ingestion embed caps admit ONE request in flight per engine (R-122-24): the build is serial, k pinned to 1;
    # the resolved width is logged beside it (the per-thread settle is correct at k > 1 too — MINOR-3)
    k = BUILD_FANOUT_K
    meter = Meter(_meter(meter_path), a.hard_stop)
    pid, run_id = os.getpid(), uuid.uuid4().hex[:12]
    step = f"3-2 build {a.arm}{' rehearsal' if a.rehearse else ''}"
    print(
        f"cs3_arms build {a.arm}: documents {len(docs)} | fanout k {k} (pinned; resolve_fanout_width read {k_resolved}) caps {caps} mode {mode}"
        f" | meter spent {meter.spent} | hard stop {a.hard_stop} | rehearse {a.rehearse} | pid {pid} run_id {run_id}",
        flush=True,
    )
    stages = ProdStages(eng, cfg, llm)
    with eng.connect() as conn:
        begin_arm(conn, a.arm, expect_db=a.expect_db)
        conn.commit()
    shards = [docs[:1]] if a.rehearse else [docs[i::k] for i in range(k)]
    t0 = time.time()
    _meter_add(
        meter_path,
        {"step": step, "phase": "start", "calls": 0, "pid": pid, "run_id": run_id, "utc": round(t0, 1)},
    )  # fmt: skip

    def run_shard(shard: list[str]) -> dict[str, Any]:
        with eng.connect() as conn:
            assert_db(conn, a.expect_db)
            return build_docs(
                conn,
                a.arm,
                shard,
                stages=stages,
                meter=meter,
                rehearse=a.rehearse,
                commit=conn.commit,
            )

    try:
        with ThreadPoolExecutor(max_workers=k) as ex:
            reports = list(ex.map(run_shard, shards))
    finally:
        _meter_add(
            meter_path,
            {"step": step, "phase": "end", "calls": llm.requests, "pid": pid, "run_id": run_id,
             "utc": round(time.time(), 1)},
        )  # fmt: skip
    out: dict[str, Any] = {
        "arm": a.arm,
        "documents": sum(r["documents"] for r in reports),
        "requests": llm.requests,
        "peak_in_flight": llm.peak,
        "fanout_k": k,
        "seconds": round(time.time() - t0, 1),
    }
    if a.rehearse:
        out["rehearsal"] = "stopped after the first embed request"
    else:
        with eng.begin() as conn:
            out.update(finish_arm(conn, a.arm, documents=out["documents"], requests=llm.requests))
    if gateway_ledger.enabled():
        from ledger_outage import leg_report, read_records

        gateway_ledger.flush()
        t1 = time.time()
        out["ledger_outage_lines"] = leg_report(
            gateway_ledger.ledger_dir(), since=t0, until=t1, pids=[pid]
        )["lines"]
        # MINOR-2 (b): the client count beside the ledger's (attempts = the figure of record for the owner's "calls")
        out.update(
            ledger_counts(read_records(gateway_ledger.ledger_dir(), since=t0, until=t1, pids=[pid]))
        )
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    pm = sub.add_parser("meter")
    pm.add_argument("--meter", required=True)
    pm.add_argument("--require-settled", action="store_true")
    pr = sub.add_parser("reconcile")
    pr.add_argument("--meter", required=True)
    pr.add_argument("--run-id", required=True)
    pr.add_argument(
        "--ledger",
        default="",
        help="the gateway ledger root (default: gateway_ledger.ledger_dir())",
    )
    pr.add_argument("--dry-run", action="store_true")
    for name in ("init", "superset", "build", "swap", "verify", "state", "classkey"):
        p = sub.add_parser(name)
        p.add_argument("--expect-db", default="km_codesplit")
        if name in ("init", "build", "swap", "verify"):
            p.add_argument("--lists", required=name in ("init", "build"), default="")
        if name in ("build", "swap", "verify"):
            p.add_argument("--arm", required=True)
        if name == "build":
            p.add_argument("--fanout-k", type=int, default=None)
            p.add_argument(
                "--meter", required=True, help="<run root>/local-only/meter.jsonl (append-only)"
            )
            p.add_argument("--hard-stop", type=int, default=ROW3_HARD_STOP)
            p.add_argument("--rehearse", action="store_true")
        if name == "swap":
            p.add_argument("--rehearse-refusal", action="store_true")
            p.add_argument("--no-vacuum", action="store_true")
        if name == "superset":
            p.add_argument("--min-tokens", type=int, required=True)
            p.add_argument("--out", required=True)
        if name == "classkey":
            p.add_argument("--pack", required=True, help="the authored pack (JSONL)")
            p.add_argument("--out", required=True, help="a local-only JSON {qid: P1|P2|P3}")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "meter":
            st = meter_status(Path(a.meter))
            print(json.dumps(st, sort_keys=True))
            if a.require_settled:
                require_settled(Path(a.meter))
            return 0
        if a.cmd == "reconcile":
            from km.common import gateway_ledger

            root = Path(a.ledger) if a.ledger else gateway_ledger.ledger_dir()
            rep = reconcile_run(Path(a.meter), a.run_id, ledger_root=root, dry_run=a.dry_run)
            print(json.dumps(rep, sort_keys=True))
            return 0
        if a.cmd == "build":
            return cmd_build(a)
        eng = _engine(a.expect_db)
        if a.cmd == "init":
            with eng.begin() as conn:
                print(
                    json.dumps(
                        init_store(conn, _lists(a.lists), expect_db=a.expect_db), sort_keys=True
                    )
                )
            return 0
        if a.cmd == "swap":
            with eng.begin() as conn:
                rep = swap(conn, a.arm, expect_db=a.expect_db, lists=_lists(a.lists) if a.lists else None,
                           rehearse_refusal=a.rehearse_refusal)  # fmt: skip
            if not a.no_vacuum:
                with eng.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                    conn.execute(text("VACUUM (ANALYZE) km.chunks"))
                rep["vacuum"] = "VACUUM (ANALYZE) km.chunks done"
            print(json.dumps(rep, sort_keys=True))
            return 0
        with eng.connect() as conn:
            _read_only(conn, a.expect_db)
            if a.cmd == "verify":
                print(
                    f"VERIFY {a.arm}: {verify(conn, a.arm, _lists(a.lists) if a.lists else None)}"
                )
            elif a.cmd == "classkey":
                out = Path(a.out)
                if "local-only" not in out.parts:
                    raise ArmsRefused(
                        "--out carries question ids: write it under a local-only/ directory"
                    )
                pack = [
                    json.loads(x)
                    for x in Path(a.pack).read_text(encoding="utf-8").splitlines()
                    if x.strip()
                ]
                keys = class_keys(conn, pack, expect_db=a.expect_db)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(keys, sort_keys=True) + "\n", encoding="utf-8")
                by = {k: sum(1 for v in keys.values() if v == k) for k in ("P1", "P2", "P3")}
                print(f"CLASSKEY on the AA store: questions {len(keys)} | by class {by}")
            elif a.cmd == "state":
                st = read_state(conn)
                st["affected"] = len(st["affected"])
                print(json.dumps(st, sort_keys=True))
            else:
                from km.common.config import load_config

                cfg = load_config()
                derived = Path((cfg.paths or {}).get("derived", "/srv/km/derived"))
                ids = superset_census(conn, cfg.toml, derived, a.min_tokens)
                out = Path(a.out)
                if "local-only" not in out.parts:
                    raise ArmsRefused(
                        "--out carries doc ids: write it under a local-only/ directory"
                    )
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps(ids) + "\n", encoding="utf-8")
                print(f"SUPERSET min_tokens {a.min_tokens}: documents {len(ids)}")
            conn.rollback()
        return 0
    except ArmsRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
