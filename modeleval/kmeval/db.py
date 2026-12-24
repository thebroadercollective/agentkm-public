"""kmeval SQLite store (DESIGN §8.3; plan Rev 2 §2 P1a.4, §10 cuts, §13 NEW-m5).

One file, WAL mode, migrations by ``PRAGMA user_version``. Raw calls are the record; scorings are
re-runnable versions over them. A run's progress is a JSON column the UI polls (no SSE).
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE runs (
        id            TEXT PRIMARY KEY,
        created_at    REAL NOT NULL,
        status        TEXT NOT NULL CHECK (status IN
                        ('draft','preflight','queued','running','paused','scoring','complete','failed','cancelled')),
        model_name    TEXT NOT NULL,
        quantization  TEXT NOT NULL,
        endpoint_url  TEXT NOT NULL,
        candidate_model TEXT NOT NULL,          -- the model name AT the candidate URL
        key_ref       TEXT,                     -- name of the root-only key file; never the key itself
        suites        TEXT NOT NULL,            -- JSON list
        pack_ids      TEXT NOT NULL,            -- JSON {suite: pack_id}
        km_sha        TEXT NOT NULL,
        concurrency   INTEGER NOT NULL DEFAULT 8,
        preflight     TEXT,                     -- JSON report
        deviations    TEXT,                     -- JSON list (pack + per-run, e.g. D9)
        progress      TEXT,                     -- JSON per suite: stage, done, total, tokens, issues
        saved         INTEGER NOT NULL DEFAULT 0,
        name          TEXT,
        description   TEXT,
        error         TEXT,
        started_at    REAL,
        finished_at   REAL
    );
    CREATE TABLE calls (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id        TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        suite         TEXT NOT NULL,
        item_id       TEXT NOT NULL,
        step          TEXT NOT NULL,            -- classified from alias + system-prompt sha
        seq           INTEGER NOT NULL,         -- order within (run, suite, item)
        alias         TEXT NOT NULL,            -- the production alias km sent
        request       TEXT NOT NULL,            -- JSON body as km built it (pre-rewrite model kept in alias)
        response      TEXT,                     -- JSON body as received
        status_code   INTEGER,
        error         TEXT,
        prompt_tokens INTEGER,
        completion_tokens INTEGER,
        reasoning_tokens INTEGER,
        finish_reason TEXT,
        native_finish TEXT,
        started_at    REAL NOT NULL,
        ended_at      REAL,
        superseded    INTEGER NOT NULL DEFAULT 0  -- partial rows of an interrupted item (NEW-m5)
    );
    CREATE INDEX calls_item ON calls(run_id, suite, item_id, superseded);
    CREATE TABLE item_status (
        run_id   TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        suite    TEXT NOT NULL,
        item_id  TEXT NOT NULL,
        status   TEXT NOT NULL CHECK (status IN ('pending','running','done','failed')),
        output   TEXT,                          -- JSON: the delivered artefact
        error    TEXT,
        updated_at REAL NOT NULL,
        PRIMARY KEY (run_id, suite, item_id)
    );
    CREATE TABLE scorings (
        id         TEXT PRIMARY KEY,
        run_id     TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        judge_id   TEXT,
        judge_prompt_sha TEXT,
        scorer_version TEXT NOT NULL,
        created_at REAL NOT NULL,
        current    INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE item_results (
        scoring_id TEXT NOT NULL REFERENCES scorings(id) ON DELETE CASCADE,
        suite      TEXT NOT NULL,
        item_id    TEXT NOT NULL,
        unit_id    TEXT NOT NULL,               -- chunk / question / pair (the bootstrap unit)
        language   TEXT NOT NULL,
        topic      TEXT,
        family     TEXT,
        metrics    TEXT NOT NULL,               -- JSON deterministic metrics
        judge      TEXT,                        -- JSON judge labels
        score      REAL,                        -- the per-unit headline score
        PRIMARY KEY (scoring_id, suite, unit_id)
    );
    CREATE TABLE run_metrics (
        scoring_id TEXT NOT NULL REFERENCES scorings(id) ON DELETE CASCADE,
        suite      TEXT NOT NULL,
        language   TEXT NOT NULL,               -- en | ru | zh | all
        metric     TEXT NOT NULL,
        value      REAL,
        ci_lo      REAL,
        ci_hi      REAL,
        n          INTEGER,
        PRIMARY KEY (scoring_id, suite, language, metric)
    );
    CREATE TABLE issues (
        scoring_id TEXT NOT NULL REFERENCES scorings(id) ON DELETE CASCADE,
        suite      TEXT NOT NULL,
        issue_id   TEXT NOT NULL,
        severity   TEXT NOT NULL CHECK (severity IN ('critical','major','minor')),
        count      INTEGER NOT NULL,
        rates      TEXT NOT NULL,               -- JSON {lang: rate, all: rate}
        examples   TEXT NOT NULL,               -- JSON list of unit ids
        PRIMARY KEY (scoring_id, suite, issue_id)
    );
    CREATE TABLE judgements (
        cache_key  TEXT PRIMARY KEY,            -- sha256(judge id, prompt sha, item id, canonical output)
        judge_id   TEXT NOT NULL,
        prompt_sha TEXT NOT NULL,
        verdict    TEXT NOT NULL,               -- JSON
        usage      TEXT,
        created_at REAL NOT NULL
    );
    """,
    # v2: {suite: fingerprint sha} of the packs a run was made on (kmeval.fingerprint)
    "ALTER TABLE runs ADD COLUMN suite_fingerprints TEXT;",
]

DESCRIPTION_MAX_WORDS = 100


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    migrate(conn)
    return conn


def _version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection) -> int:
    """Bring the store to the newest version. The API and the runner start together after a publish, so each
    step takes the write lock first and looks again whether the other process has done it meanwhile."""
    while (ver := _version(conn)) < len(MIGRATIONS):
        with tx(conn):  # BEGIN IMMEDIATE
            if _version(conn) != ver:
                continue
            statement = ""
            for line in MIGRATIONS[ver].splitlines(keepends=True):  # executescript would commit first
                statement += line
                if sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
            conn.execute(f"PRAGMA user_version={ver + 1}")
    return len(MIGRATIONS)


@contextmanager
def tx(conn: sqlite3.Connection) -> Generator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def word_count(text: str) -> int:
    return len(text.split())


def validate_save(name: str, description: str) -> None:
    if not name or not name.strip():
        raise ValueError("a saved evaluation needs a name")
    if len(name) > 120:
        raise ValueError("name is limited to 120 characters")
    if word_count(description) > DESCRIPTION_MAX_WORDS:
        raise ValueError(f"description is limited to {DESCRIPTION_MAX_WORDS} words")


def now() -> float:
    return time.time()


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)
