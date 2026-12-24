"""The surge driver — plan §4.1 (``bounded_run``), §4.2 (the grading leg) and §4.3 (the
concurrency leg).

Three things live here:

``bounded_run``
    the OI-390 bounded fan-out pattern, reused verbatim by W8-3 lane A. Its own
    ``ThreadPoolExecutor(k)``, submission-order appends on the CALLING thread, resume from the
    log, a halt that DRAINS in-flight work, and an ``on_tick`` that renders in-flight /
    submitted / done / errors at least every 30 s. ``k <= 1`` is byte-identical to a serial
    loop — no pool is built at all.

``run_grading_leg``
    the in-process leg: one ``run_ask`` per item, the FULL outcome frozen into a
    ``SurgeAnswerRecord``. A stated deviation from ``LiveTaskAdapter.answer`` (which discards
    ``status``/``post_check``/``citations``/``warnings``); the adapter's HELPERS are imported by
    ``citecheck``. ``--replay`` substitutes a recorded record per ``unit_id`` and needs neither a
    database nor a model plane — that is the E1 path.

``run_concurrency_leg``
    the HTTP ``/ask`` leg over a second ``km-api`` on a clone DSN, with an INJECTABLE SSE client
    so the whole thing is testable with no server.

Refusals the live grading leg makes BEFORE it touches anything (plan §4.2):

1. a DSN whose database is ``km`` (the live ask path PERSISTS a trace + an answer row);
2. the standing adjudication stage being ON — ``[adjudication].enabled`` or
   ``systemctl is-active km-adjudicate.timer``; BOTH readings are recorded in the run header
   whatever they say;
3. the engine's own ``current_database()``;
4. a missing or disagreeing ``--clone-parity`` record (PREREG §9 refusal 3, E10 finding 6) — a
   committed JSON record of this clone's parity with ``km``, asserting ``utf8`` and naming the
   database the server itself reported. ``--replay`` needs none.

⚠ ``abort_inflight()`` is one-way per ``LLMClient``: a halt here stops SUBMITTING and drains, it
never aborts the shared client.

CLI::

    python -m surge.driver replay --raw tests/fixtures/surge/raw.jsonl \
        --pack tests/fixtures/surge/items.jsonl --run-root out/run1
    python -m surge.driver grade --pack items.jsonl --dsn <clone dsn> --k 8 --run-root out/run1
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import logging
import signal
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

#: ``bounded_run`` and its types were PROMOTED to ``km.common.bounded_run`` in W8-3 lane A so the
#: adjudication campaign driver (``src/km``) can use the same primitive: a worker process's
#: ``sys.path`` carries ``src`` but not ``eval/tools``. This module re-exports them so there is
#: exactly ONE implementation and one behaviour; ``tests/unit/common/test_bounded_run_promotion.py``
#: pins ONE implementation (identity) and its behaviour. ⚠ The Q1 grant said "≤ 5-line
#: re-export"; `ruff format` expands a six-name import to 8 lines and a single long line fails
#: `ruff format --check`, so 8 it is — recorded as a deviation rather than restated as the grant.
from km.common.bounded_run import (  # noqa: F401,E501
    FALLBACK_WIDTH,
    TICK_SECONDS,
    RunStats,
    _default_unit_id,
    _error_row,
    bounded_run,
    default_width,
)
from surge.citecheck import percentile, read_jsonl, sha256_text
from surge.models import CapturedCitation, SurgeAnswerRecord, SurgeItem

LOG = logging.getLogger("surge.driver")

#: The engines the in-process grading leg's ``run_ask`` crosses when the phase's generation alias
#: cannot be resolved (see :func:`grade_aliases`).
GRADE_ALIASES: tuple[str, ...] = ("km-generate", "km-rerank")


def grade_aliases() -> tuple[str, ...]:
    """The engines ``run_ask`` crosses — the phase's generation endpoint (``generate_model``: the
    router + composer) and ``km-rerank`` — the evalx live task adapter's set and MIN rule (OI-428);
    for an ABSENT --k the two agree when every alias is served; on an UNSERVED alias evalx refuses
    while ``default_width`` ignores it and says so, and an explicit --k above the cap passes here
    unchecked where evalx refuses it. Caps are read from km-dispatch at run time (R-109-13,
    OI-419). An unreadable config falls back to :data:`GRADE_ALIASES`."""
    try:
        from km.common.config import generate_model, load_config

        return (generate_model(load_config()), "km-rerank")
    except Exception:  # noqa: BLE001 — a width reading, never a gate
        return GRADE_ALIASES


class SurgeRefusal(RuntimeError):
    """A precondition the leg refuses to run under. Exit code 4, like the OI-341 refusals."""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# -------------------------------------------------------------------------- the grading leg


@dataclass
class LegSummary:
    """The grading leg's partial-leg accounting — the shape lane C's ``surge.json`` carries."""

    n_items: int
    n_items_scored: int
    units_failed: int
    errors: int
    excluded_items: list[str]
    width: int
    raw_log_path: str
    utc_start: str
    utc_end: str
    #: The highest occupancy any unit saw at SUBMISSION — what width the driver actually
    #: achieved, not what it was configured with (OI-390). Equal to ``width`` on a leg that
    #: stayed saturated; lower on one that ran out of units or halted early.
    max_in_flight_at_submit: int = 0
    #: Session 90 (OI-420): the four configuration keys the run header carries, repeated here so
    #: `leg-summary.json` — what `s89-grade-e6.sh prep` reads and what a handoff quotes — names
    #: the instrument, the prompt and the toml WITHOUT reopening `raw.jsonl`. `None` on a replay
    #: leg and on any leg whose config could not be read: a recorded absence, never a guess.
    citation_check_profile: str | None = None
    composer_prompt: dict[str, Any] | None = None
    km_toml_env: str | None = None
    variant_toml_sha256: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "citation_check_profile": self.citation_check_profile,
            "composer_prompt": self.composer_prompt,
            "km_toml_env": self.km_toml_env,
            "variant_toml_sha256": self.variant_toml_sha256,
            "n_items": self.n_items,
            "n_items_scored": self.n_items_scored,
            "units_failed": self.units_failed,
            "errors": self.errors,
            "excluded_items": list(self.excluded_items),
            "width": self.width,
            "raw_log_path": self.raw_log_path,
            "utc_start": self.utc_start,
            "utc_end": self.utc_end,
            "max_in_flight_at_submit": self.max_in_flight_at_submit,
        }


def database_name(dsn: str) -> str:
    """The database a DSN names, in EVERY libpq form the driver can be handed.

    Three forms reach this function and all three must resolve to the same answer, because the
    string check is the cheap first gate on the `km` refusal:

    * ``postgresql://km@host:5432/km_clone?sslmode=disable`` — the path segment;
    * ``postgresql://km@host/?dbname=km`` — the QUERY parameter, a legal libpq DSN that the naive
      path parse read as ``'km@host'`` and waved through (review finding 2);
    * ``dbname=km host=/var/run/postgresql`` — the key/value form.

    Returns ``""`` when no database can be read out of the string, which is never a pass on its
    own: :func:`assert_live_database` re-asks the SERVER.
    """
    text = dsn.strip()
    if not text:
        return ""
    if "://" not in text:  # key/value form
        for token in text.split():
            if token.startswith("dbname="):
                return token.split("=", 1)[1].strip("'\"")
        return ""
    head, _, query = text.partition("?")
    for pair in query.split("&"):
        key, _, value = pair.partition("=")
        if key.strip() == "dbname":
            return unquote(value.strip())
    tail = head.rstrip("/")
    if "/" not in tail.split("://", 1)[1]:
        return ""
    return unquote(tail.rsplit("/", 1)[-1])


def refuse_km_dsn(dsn: str | None) -> None:
    """PREREG-oi341 refusal #4, CHEAP GATE: the live ask path PERSISTS, so `km` is never a target.

    This is the string half. It can only ever refuse, never clear — :func:`assert_live_database`
    is what actually decides, by asking the server which database it opened (OI-372: assert the
    post-state, never the intent).
    """
    if dsn is None:
        return
    if not dsn.strip():
        raise SurgeRefusal("refusing an empty DSN: the grading leg needs a clone of `km`")
    if database_name(dsn) == "km":
        raise SurgeRefusal(
            "refusing DSN naming database `km`: run_ask persists a retrieval trace and an "
            "answers row — the grading leg runs only against a clone (docs/runbooks/restore.md §3)"
        )


def assert_live_database(engine: Any) -> str:
    """Ask the SERVER which database the engine opened; refuse `km`, refuse an unreachable one.

    The string form of a DSN is not evidence (``?dbname=`` fooled the parse once already), and
    ``make_engine`` is lazy, so an unreachable clone would otherwise surface as a thousand error
    rows at width 8 rather than as a refusal. Returns the asserted name, which the caller stamps
    into the run header — the header then records what was CONNECTED TO, not what was asked for.
    """
    from sqlalchemy import text as sql_text

    try:
        with engine.connect() as conn:
            name = conn.execute(sql_text("select current_database()")).scalar()
    except SurgeRefusal:
        raise
    except Exception as exc:  # noqa: BLE001 — any connect/auth/timeout fault is a refusal
        raise SurgeRefusal(
            f"refusing a DSN the grading leg cannot reach: {type(exc).__name__}: {exc}"
        ) from exc
    name = str(name or "")
    if name == "km":
        raise SurgeRefusal(
            "refusing a connection whose current_database() is `km`: run_ask persists a retrieval "
            "trace and an answers row — the grading leg runs only against a clone "
            "(docs/runbooks/restore.md §3)"
        )
    return name


#: The keys a clone-parity record must carry — the shape
#: ``scripts/oi341/clone_parity_record.py`` writes: the substrate counts the surge leg depends on,
#: read off the CLONE side, plus the script's own ``parity`` verdict over every substrate key of
#: ``scripts/oi341/clone_parity.sql`` (documents_all, documents_eligible, chunks_not_marker, pages,
#: sum_pages_current_rev, claims, claims_superseded, entities, tensions). ``review_items`` /
#: ``answers`` / ``max_audit_id`` are informational on both sides and are NOT compared — the SQL
#: header says why. Beside them the encoding assertion (``docs/runbooks/restore.md`` §3: a bare
#: ``createdb`` yields SQL_ASCII, on which the live task adapter dies reading a ``bytes`` server
#: version).
PARITY_KEYS = ("documents", "chunks", "claims", "entities", "pages_current_rev", "parity")

#: The one command that produces a record this driver accepts.
PARITY_RECORDER = "scripts/oi341/clone_parity_record.py"


def read_clone_parity(path: Path | str, *, asserted_database: str) -> dict[str, Any]:
    """PREREG §9 refusal 3, MECHANISED (E10 finding 6): a LIVE grading leg runs only against a
    clone whose parity with ``km`` has been recorded and COMMITTED beside the run.

    The record is the JSON ``scripts/oi341/clone_parity_record.py`` writes: ``documents``,
    ``chunks``, ``claims``, ``entities``, ``pages_current_rev``, ``parity: true``, ``utf8: true``
    and ``database``. ``parity`` is the part that carries the meaning — a record that merely
    CARRIES counts is no evidence the two databases agree, and B2 accepted exactly that (Fable
    finding 2); ``database`` must equal the name the server itself reported for this connection
    (OI-372: assert the post-state, never the intent). Everything here is a refusal — the driver
    never runs the query itself, because a record the driver computed is not a record anybody
    committed.
    """
    p = Path(path)
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SurgeRefusal(
            f"refusing a live grading leg: --clone-parity {p} is unreadable ({exc}). Run "
            f"{PARITY_RECORDER} against `km` and the clone, and commit the record."
        ) from exc
    if not isinstance(payload, dict):
        raise SurgeRefusal(f"refusing a live grading leg: --clone-parity {p} is not an object")
    missing = [k for k in PARITY_KEYS if payload.get(k) is None]
    if missing:
        raise SurgeRefusal(
            f"refusing a live grading leg: --clone-parity {p} carries no {', '.join(missing)} — "
            f"the substrate fingerprint is what parity means ({PARITY_RECORDER}, which runs "
            "scripts/oi341/clone_parity.sql on both sides)"
        )
    if payload.get("parity") is not True:
        named = payload.get("mismatches") or "no mismatch list in the record"
        raise SurgeRefusal(
            f"refusing a live grading leg: --clone-parity {p} does not assert `parity: true` — "
            f"this clone is not at substrate parity with `km`: {named}. Re-clone per "
            f"docs/runbooks/restore.md §3 and re-take the record with {PARITY_RECORDER}"
        )
    if payload.get("utf8") is not True:
        raise SurgeRefusal(
            f"refusing a live grading leg: --clone-parity {p} does not assert `utf8: true`. A "
            "bare `createdb` inherits SQL_ASCII/C from template1 and the live ask path dies on "
            f"it (docs/runbooks/restore.md §3); {PARITY_RECORDER} asserts encoding, collation "
            "and ctype."
        )
    named_db = str(payload.get("database") or "")
    if named_db != asserted_database:
        raise SurgeRefusal(
            f"refusing a live grading leg: --clone-parity {p} was taken on database {named_db!r} "
            f"but this connection's current_database() is {asserted_database!r} — a parity "
            "record for another database is no evidence about this one"
        )
    return payload


def read_composer_reasoning(cfg: Any) -> bool | None:
    """``[composer].reasoning`` as the composer itself reads it — or None if it cannot be read.

    Imported lazily and guarded: the header is metadata, so a config shape this driver cannot
    parse must not take down a leg that is otherwise ready to run. A bad lever VALUE is a
    different matter and is already refused at km-api boot and at the first compose call.
    """
    try:
        from km.retrieval.composer import reasoning_enabled
    except ImportError:  # pragma: no cover - km not importable is already fatal upstream
        return None
    return reasoning_enabled(cfg)


def read_citation_check_profile(cfg: Any) -> str:
    """``[composer].citation_check_profile`` as ``post_checks`` itself reads it (session 90, F1).

    The pc2 lever (lane P) decides WHICH deterministic citation guard produced a run's
    ``citation_strip`` class, so a variant's header must say which instrument it stood on — a
    pc2 arm and a pc1 arm are not the same measurement and a paired report that does not name
    the profile invites reading an instrument change as a model change.

    Read through the production reader when it exists, so the header can never disagree with the
    code that ran. Before lane P lands there is no reader and no lever: the answer is then the
    literal ``"v1 (lever absent)"`` — a recorded absence, never a guessed ``"v1"``.
    """
    try:
        from km.retrieval import post_checks
    except ImportError:  # pragma: no cover - km not importable is already fatal upstream
        return "v1 (lever absent)"
    reader = getattr(post_checks, "citation_check_profile", None)
    if reader is None:
        return "v1 (lever absent)"
    try:
        return str(reader(cfg))
    except Exception as exc:  # noqa: BLE001 - metadata must never take down a ready leg
        return f"unreadable: {exc}"


def read_composer_prompt(cfg: Any) -> dict[str, Any] | None:
    """The composer prompt the registry RESOLVES for this run's generation alias (session 90, §4).

    ``km.common.prompts.resolve_prompt(cfg, role="composer", alias=generate_model(cfg))`` returns
    ``{role, id, path, prompt_sha256, model_root, source, read_utc}`` — an id alone is not a
    content pin (``prompts/composer/v1.md`` was flipped in place once, D-IMPL-166), so the sha is
    what a later reader compares. ``None`` when lane R's module is not present: a recorded
    absence, exactly like ``composer_reasoning`` on a replay leg.
    """
    try:
        from km.common.config import generate_model
        from km.common.prompts import resolve_prompt
    except ImportError:
        return None
    try:
        stamp = resolve_prompt(cfg, role="composer", alias=generate_model(cfg))
    except Exception as exc:  # noqa: BLE001 - metadata must never take down a ready leg
        return {"error": f"unreadable: {exc}"}
    if isinstance(stamp, dict):
        return dict(stamp)
    # The registry's object form carries `path` as a Path; `as_stamp()` is the JSON-safe,
    # repo-relative shape ask.py writes into post_check["prompt"] — one shape, both places.
    as_stamp = getattr(stamp, "as_stamp", None)
    if callable(as_stamp):
        return dict(as_stamp())
    out = {
        k: getattr(stamp, k, None)
        for k in ("role", "id", "path", "prompt_sha256", "model_root", "source", "read_utc")
    }
    if out.get("path") is not None:
        out["path"] = str(out["path"])
    return out


def read_toml_identity() -> dict[str, Any]:
    """WHICH km.toml this leg's configuration came from (session 90 fold F2).

    Every session-90 variant runs under ``KM_TOML=<variant>/km.toml``, a full copy of the shipped
    file with exactly the variant's keys changed — the shipped ``km.toml`` never moves
    (D-IMPL-282). So the run header records the env var as given (``None`` when unset, i.e. the
    shipped file) and the sha256 of the file ``load_config`` would actually open. A sha, not a
    path: a path says which file was named, a sha says which BYTES were read.
    """
    import os

    from km.common.config import DEFAULT_TOML

    env = os.environ.get("KM_TOML") or None
    path = Path(env) if env else Path(DEFAULT_TOML)
    try:
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        sha = None
    return {"km_toml_env": env, "variant_toml_sha256": sha}


def read_adjudication_enabled(cfg: Any = None) -> bool:
    from km.common.config import cfg_value, load_config

    cfg = cfg or load_config()
    return bool(cfg_value(cfg.toml, "adjudication.enabled", False))


def read_adjudicate_timer() -> str:
    """``systemctl is-active km-adjudicate.timer`` — its word, whatever it is."""
    try:
        out = subprocess.run(  # noqa: S603
            ["systemctl", "is-active", "km-adjudicate.timer"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"unreadable: {type(exc).__name__}"
    return (out.stdout or out.stderr).strip() or "unknown"


def refuse_standing_stage(enabled: bool, timer_state: str) -> None:
    if enabled or timer_state == "active":
        raise SurgeRefusal(
            "refusing while the standing adjudication stage is ON "
            f"([adjudication].enabled={enabled}, km-adjudicate.timer={timer_state!r}): "
            "the owner turns it off for the surge window (W8-2)"
        )


_CHUNK_IDENTITY_SQL = """
SELECT c.chunk_id, c.doc_id, c.char_start, c.char_end, c.kind, c.text, d.sha256
  FROM km.chunks c
  JOIN km.documents d ON d.doc_id = c.doc_id
 WHERE c.chunk_id = ANY(:ids)
"""


#: The cited synthesis page's rendered markdown is shipped to the grader (OI-399); a page can be
#: long, and a grading unit carries several, so the text is capped and the cut is DECLARED.
PAGE_TEXT_CAP = 6000

_PAGE_IDENTITY_SQL = """
SELECT p.page_id, p.current_rev, r.markdown
  FROM km.pages p
  JOIN km.page_revisions r ON r.page_id = p.page_id AND r.rev = p.current_rev
 WHERE p.page_id = ANY(:ids)
"""


def _cap_page_text(markdown: str) -> tuple[str, bool]:
    """``(text, truncated)`` — the cap is on CHARACTERS, and a cut says so in the text itself so
    the grader (rubric §3 rule 4) can see it judged a partial page."""
    n = len(markdown)
    if n <= PAGE_TEXT_CAP:
        return markdown, False
    return f"{markdown[:PAGE_TEXT_CAP]}\n[… truncated at {PAGE_TEXT_CAP} of {n} chars]", True


def fetch_page_identity(conn: Any, page_ids: Sequence[Any]) -> dict[str, dict[str, Any]]:
    """ONE bounded ``page_id = ANY(:ids)`` read of the CURRENT revision of every cited page.

    OI-399 (owner ruling, session 84): a ``page`` cite used to reach the grader as ``text: null``,
    which rubric §3 rule 4 told the grader to read as no support — so criterion (b) hallucination
    was graded blind to the synthesis pages, 163 of the pilot's 401 citations. The page markdown is
    a PROJECTION of the claim store (invariant 2), not raw provenance, and it is read here at run
    time because nothing persists what an answer cited.

    OI-201 posture: primary-key-bounded, one statement, a local statement timeout — the
    ``fetch_chunk_identity`` shape.
    """
    from sqlalchemy import text as sql_text

    from km.synth.types import plain_links

    if not page_ids:
        return {}
    conn.execute(sql_text("SET LOCAL statement_timeout = '30s'"))
    rows = conn.execute(sql_text(_PAGE_IDENTITY_SQL), {"ids": [str(p) for p in page_ids]}).all()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        markdown = plain_links(row.markdown or "")  # as the composer reads it (OI-1390)
        text_capped, truncated = _cap_page_text(markdown)
        out[str(row.page_id)] = {
            "page_rev": row.current_rev,
            "page_text": text_capped,
            # the sha is over the UNTRUNCATED text: it identifies the page revision's text,
            # not the excerpt the grader happened to be shown.
            "page_text_sha256": sha256_text(markdown),
            "page_text_truncated": truncated,
        }
    return out


def record_page_cite_warning(row: dict[str, Any], caps: Sequence[CapturedCitation]) -> None:
    """OI-399: the two page-read readings ride the record's existing ``warnings`` carrier, so a
    reader of ``raw.jsonl`` can see how much cited page text the grader was NOT shown.

    The entry is APPENDED to whatever warnings the row already carries (never replacing them), and
    is written only when there is something to say. The same two counts are rolled up run-level by
    ``citecheck`` (review MAJOR 3); this is the per-record carrier.
    """
    truncated = sum(1 for c in caps if c.kind == "page" and c.page_text_truncated)
    unresolved = sum(1 for c in caps if c.kind == "page" and c.page_text is None)
    if not (truncated or unresolved):
        return
    warnings = list(row.get("warnings") or [])
    warnings.append(
        {
            "class": "surge.page_cite_text",
            "page_cites_truncated": truncated,
            "page_cites_unresolved": unresolved,
            "cap": PAGE_TEXT_CAP,
        }
    )
    row["warnings"] = warnings


def fetch_chunk_identity(conn: Any, chunk_ids: Sequence[Any]) -> dict[str, dict[str, Any]]:
    """ONE bounded ``chunk_id = ANY(:ids)`` read (the ``realcorpus_leg.fetch_offsets`` shape).

    A chunk ``CiteBlockV2`` carries no span (a claim_row block carries its CLAIM's span, never the
    holding chunk's), so the driver captures the cited chunk's identity ITSELF at run time — citations are never
    persisted by the system. The chunk sha is computed in PYTHON from ``c.text``, and the TEXT
    itself is carried too: criterion (b) hallucination is graded against the CITED evidence
    (controller ruling on review finding 7), and the grader cannot read a sha.

    OI-201 posture: primary-key-bounded, one statement, a local statement timeout.
    """
    from sqlalchemy import text as sql_text

    if not chunk_ids:
        return {}
    conn.execute(sql_text("SET LOCAL statement_timeout = '30s'"))
    rows = conn.execute(sql_text(_CHUNK_IDENTITY_SQL), {"ids": [str(c) for c in chunk_ids]}).all()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        out[str(row.chunk_id)] = {
            "doc_id": str(row.doc_id),
            "doc_sha256": row.sha256,
            "char_start": row.char_start,
            "char_end": row.char_end,
            "chunk_kind": row.kind,
            "chunk_text_sha256": sha256_text(row.text or ""),
            "chunk_text": row.text,
        }
    return out


def captured_citations(
    citations: Sequence[Any],
    identity: dict[str, dict[str, Any]],
    page_identity: dict[str, dict[str, Any]] | None = None,
) -> list[CapturedCitation]:
    """``AskOutcome.citations`` (``CiteBlock`` or ``CiteBlockV2``) + the chunk read + the PAGE read
    → the frozen citation records. The block helpers are imported, never re-spelled."""
    from km.evalx.adapters_live_task import _block_kind

    pages = page_identity or {}
    out: list[CapturedCitation] = []
    for block in citations:
        kind = _block_kind(block)
        if kind == "page":
            page_id = _page_id_of(block)
            meta = pages.get(page_id, {}) if page_id is not None else {}
            db_sha = meta.get("page_text_sha256")
            # Review MINOR 6: the text shipped to the grader is what the COMPOSER SAW —
            # ``CiteBlockV2.text`` (``composer.py``: ``text: str  # page markdown | chunk text``,
            # filled from the matched page revision's markdown) — never a second read of the
            # store. The run-time read stays for the REVISION (``page_rev``) and for
            # ``page_text_db_match``, which RECORDS whether the two agreed instead of assuming it:
            # byte-identity holds by construction on a frozen clone, and rests on environmental
            # facts the capture cannot check anywhere else. An old point-path ``CiteBlock`` has no
            # ``text`` — the DB text is the fallback there, and ``page_text_db_match`` stays None
            # because nothing independent was compared. None on both sides is the genuinely
            # unresolved case: the unit then shows `text: null` and the rubric's unresolved rule
            # applies (OI-399).
            block_text = getattr(block, "text", None)
            if block_text is not None:
                page_text, page_truncated = _cap_page_text(str(block_text))
                page_sha: str | None = sha256_text(str(block_text))
                db_match = None if db_sha is None else db_sha == page_sha
            else:
                page_text = meta.get("page_text")
                page_sha = db_sha
                page_truncated = bool(meta.get("page_text_truncated", False))
                db_match = None
            out.append(
                CapturedCitation(
                    cite_id=int(block.cite_id),
                    kind="page",
                    page=getattr(block, "page", None),
                    visual=bool(getattr(block, "visual", False)),
                    page_id=page_id,
                    page_text=page_text,
                    page_text_sha256=page_sha,
                    page_rev=meta.get("page_rev"),
                    page_text_truncated=page_truncated,
                    page_text_db_match=db_match,
                )
            )
            continue
        chunk_id = _chunk_id_of(block)
        meta = identity.get(str(chunk_id), {}) if chunk_id is not None else {}
        row = kind == "claim_row"
        # OI-509 residual (session 114 lane L-FIX): a row block's char_start/char_end are its CLAIM's canonical
        # offsets, never the holding chunk's — so they are captured in the claim_* fields and never fall back into
        # the chunk-offset fields (a mixed-frame record at base, probe p02 S3b).
        block_start = None if row else getattr(block, "char_start", None)
        block_end = None if row else getattr(block, "char_end", None)
        block_text = getattr(block, "text", None)
        out.append(
            CapturedCitation(
                cite_id=int(block.cite_id),
                # OI-509 (session 113 lane L-FIX): a claim-table row keeps its OWN kind (it was relabelled "chunk");
                # its identity is the holding chunk's (ref_id), read exactly as a chunk cite's.
                kind="claim_row" if row else "chunk",
                chunk_id=None if chunk_id is None else str(chunk_id),
                doc_id=meta.get("doc_id") or _str_or_none(getattr(block, "doc_id", None)),
                doc_sha256=meta.get("doc_sha256"),
                char_start=meta.get("char_start", block_start),
                char_end=meta.get("char_end", block_end),
                chunk_kind=meta.get("chunk_kind"),
                chunk_text_sha256=meta.get("chunk_text_sha256"),
                chunk_text=meta.get("chunk_text"),
                page=getattr(block, "page", None),
                visual=bool(getattr(block, "visual", False)),
                claim_id=_str_or_none(getattr(block, "claim_id", None)) if row else None,
                claim_char_start=getattr(block, "char_start", None) if row else None,
                claim_char_end=getattr(block, "char_end", None) if row else None,
                claim_quote_sha256=(
                    sha256_text(str(block_text)) if row and block_text is not None else None
                ),
                # OI-532 (session 132 lane L532): the row's rendered label and quote, as the composer saw them.
                claim_row_entity=_str_or_none(getattr(block, "entity", None)) if row else None,
                claim_row_attribute=(
                    _str_or_none(getattr(block, "attribute", None)) if row else None
                ),
                claim_row_value=_str_or_none(getattr(block, "value", None)) if row else None,
                claim_row_quote=_str_or_none(block_text) if row else None,
            )
        )
    return out


def _str_or_none(value: Any) -> str | None:
    return None if value is None else str(value)


def _existing_header(run_root: Path | str) -> dict[str, Any]:
    """Row 0 of an existing ``raw.jsonl`` when it is a header, else ``{}``."""
    path = Path(run_root) / "raw.jsonl"
    try:
        first = path.read_text(encoding="utf-8").split("\n", 1)[0]
        header = json.loads(first) if first.strip() else {}
    except (OSError, ValueError):
        return {}
    return header if isinstance(header, dict) and header.get("kind") == "header" else {}


def existing_run_id(run_root: Path | str) -> str | None:
    """The ``run_id`` on row 0 of an existing ``raw.jsonl``, or ``None`` if there is no log yet.

    Read BEFORE the log is opened, because a resume has to adopt the run id it is continuing and
    the header is written at open time.
    """
    path = Path(run_root) / "raw.jsonl"
    try:
        first = path.read_text(encoding="utf-8").split("\n", 1)[0]
    except OSError:
        return None
    if not first.strip():
        return None
    try:
        header = json.loads(first)
    except ValueError:
        return None
    if header.get("kind") != "header":
        return None
    value = header.get("run_id")
    return None if value is None else str(value)


#: The repository this driver's code lives in — the root `git rev-parse` is asked about.
REPO_ROOT = Path(__file__).resolve().parents[3]


#: What `code_identity` reads when git cannot answer — a recorded absence, never a guess.
_NO_CODE_IDENTITY: dict[str, Any] = {
    "code_sha": None,
    "worktree_clean": None,
    "tracked_clean": None,
    "untracked_n": None,
}


def code_identity(repo_root: Path | str | None = None) -> dict[str, Any]:
    """The code that produced this run: sha + three readings of the worktree state (MINOR-6).

    The FREEZE names a CODE SHA and run 1's header carries none, so every run from here on says
    which code produced it and whether that code was the committed code. Every value reads
    ``None`` when git cannot answer (no repository, no git binary) — a recorded absence, never a
    guess. A worktree is a repository, so a lane's run stamps the lane's own HEAD.

    Three separate readings, because ``git status --porcelain`` alone answers a different
    question than the FREEZE asks (review fold MINOR-1): on the main checkout it reads dirty
    purely because untracked report artefacts exist, so the stamp would carry no information
    there. ``tracked_clean`` (``--untracked-files=no``) is "``code_sha`` IS the code that ran";
    ``untracked_n`` keeps a stray untracked ``.py`` visible; ``worktree_clean`` is kept for
    readers that already have it, and stays the strict both-clean reading.
    """
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        tracked = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return dict(_NO_CODE_IDENTITY)
    if sha.returncode != 0 or status.returncode != 0 or tracked.returncode != 0:
        return dict(_NO_CODE_IDENTITY)
    all_lines = [ln for ln in status.stdout.splitlines() if ln.strip()]
    tracked_lines = [ln for ln in tracked.stdout.splitlines() if ln.strip()]
    return {
        "code_sha": sha.stdout.strip() or None,
        "worktree_clean": not all_lines,
        "tracked_clean": not tracked_lines,
        "untracked_n": sum(1 for ln in all_lines if ln.startswith("??")),
    }


def _open_log(run_root: Path, *, pack: str, resume: bool, header_extra: dict[str, Any]) -> Any:
    """The E6 raw log, unchanged, so ``unresolved_units`` reads it (r1 finding I-2)."""
    from model_validator.common import open_raw_log

    log = open_raw_log(
        run_root,
        probe="surge-grading-leg",
        endpoints=["km-generate", "km-rerank", "km-embed-text-retrieval"],
        routes=["/chat/completions"],
        resume=resume,
        pack=pack,
        trust_label="surge instrument (report-only, no bar)",
        load_note=header_extra.get("load_note", "surge grading leg"),
    )
    extra = {k: v for k, v in header_extra.items() if k != "load_note"}
    fresh = not resume and len(log.rows) == 1 and log.rows[0].get("kind") == "header"
    if fresh:
        # ``open_raw_log`` has already flushed its header line, and the surge's own header keys
        # (run id, width, the two adjudication readings, the replay path) have to be ON DISK, not
        # only in memory. The log holds exactly one line at this point, so rewriting it is one
        # write; the handle is then reopened in append mode and the log behaves normally.
        log.rows[0].update(extra)
        log._fh.close()  # noqa: SLF001 — the only way to restate a header the helper just wrote
        log.path.write_text(json.dumps(log.rows[0], ensure_ascii=False) + "\n", encoding="utf-8")
        log._fh = log.path.open("a", encoding="utf-8")  # noqa: SLF001
    return log


def run_grading_leg(
    items: Sequence[SurgeItem],
    *,
    dsn: str | None,
    k: int,
    run_root: Path | str,
    derived_root: Path | str,
    replay: Path | str | None = None,
    resume: bool = False,
    should_halt: Callable[[], bool] | None = None,
    on_tick: Callable[[dict[str, Any]], None] | None = None,
    adjudication_enabled_reader: Callable[[], bool] | None = None,
    adjudicate_timer_reader: Callable[[], str] | None = None,
    engine_factory: Callable[[str], Any] | None = None,
    llm_factory: Callable[[], Any] | None = None,
    ask: Callable[..., Any] | None = None,
    user_id: str = "surge",
    run_id: str | None = None,
    pack_path: Path | str | None = None,
    clone_parity: Path | str | None = None,
    width_reading: Mapping[str, Any] | None = None,
    pack_amendment: Mapping[str, Any] | None = None,
    grader_rubric_fork: Path | str | None = None,
) -> LegSummary:
    """One answer per item, frozen into ``<run_root>/raw.jsonl``. Plan §4.2.

    The ``*_reader`` / ``*_factory`` / ``ask`` parameters are INJECTION SEAMS for the unit tests
    and for the E1 dry-run; every one of them defaults to the real thing. ``pack_path`` is stamped
    into the header (path + sha256) so a paired comparison can refuse two runs made over different
    packs. Everything before them is the interface lane C builds on.

    Refusal ORDER, and it is load-bearing: the DSN string check, then the standing adjudication
    stage, then the engine's own ``current_database()``, then the committed ``clone_parity``
    record — all four BEFORE the fastText warm, the LLM client and the first ``run_ask``. A
    ``--replay`` leg opens no database and needs no parity record.

    ``pack_amendment`` (R-132-3; :func:`surge.amendment.load_chain_items`'s stamp) is recorded in the header BESIDE
    ``pack_sha256``, which stays the FROZEN items file's sha (LSV wiring rule (a)); ``items`` is then the amended set.
    A ``--resume`` under a different amendment than the log's header names REFUSES. ``grader_rubric_fork`` (R-132-4)
    stamps a registered fork's sha as ``rubric_grader_sha`` so the run's three sha carriers agree.
    """
    run_root = Path(run_root)
    run_root.mkdir(parents=True, exist_ok=True)
    utc_start = utc_now()
    resumed_from = existing_run_id(run_root) if resume else None
    if resumed_from is not None:
        # A resume CONTINUES a run; it does not start one. Without this the rows appended on the
        # second pass carried a fresh `surge-<now>` while row 0 kept the original, so one log's
        # `SurgeAnswerRecord.run_id` disagreed with its own header and nothing said why (N-3).
        if run_id is not None and run_id != resumed_from:
            raise SurgeRefusal(
                f"--resume was given run_id {run_id!r} but {run_root / 'raw.jsonl'} was written "
                f"under {resumed_from!r}: a resume continues the run in the log, so either drop "
                "the explicit run id or resume into a different run root"
            )
        run_id = resumed_from
        logged_amendment = (_existing_header(run_root).get("pack_amendment") or {}).get("sha256")
        given_amendment = (pack_amendment or {}).get("sha256")
        if logged_amendment != given_amendment:
            raise SurgeRefusal(
                f"--resume under pack amendment {given_amendment!r} but {run_root / 'raw.jsonl'} was written under "
                f"{logged_amendment!r}: one run reads one item set"
            )
    run_id = run_id or f"surge-{utc_start}"

    # ---- refusal 1: the DSN. Before anything else, replay included.
    refuse_km_dsn(dsn)

    replay_records: dict[str, SurgeAnswerRecord] = {}
    if replay is not None:
        for row in read_jsonl(replay):
            if row.get("kind") == "header":
                continue
            rec = SurgeAnswerRecord.model_validate(row)
            replay_records[rec.unit_id] = rec
        adjudication_reading: dict[str, Any] = {
            "enabled": "not read (replay)",
            "timer": "not read (replay)",
        }
    else:
        # ---- refusal 2: the standing adjudication stage. BOTH readings are recorded.
        enabled_reader = adjudication_enabled_reader or read_adjudication_enabled
        timer_reader = adjudicate_timer_reader or read_adjudicate_timer
        enabled = bool(enabled_reader())
        timer_state = str(timer_reader())
        adjudication_reading = {"enabled": enabled, "timer": timer_state}
        refuse_standing_stage(enabled, timer_state)
        if dsn is None:
            raise SurgeRefusal("a live grading leg needs a DSN (a clone of `km`)")

    engine: Any = None
    cfg: Any = None
    llm: Any = None
    asserted_database: str | None = None
    parity_reading: dict[str, Any] | None = None
    if replay is None:
        assert dsn is not None
        if engine_factory is not None:
            engine = engine_factory(dsn)
            from km.common.config import load_config

            cfg = load_config()
        else:
            import dataclasses

            from km.common.config import load_config
            from km.common.db import make_engine

            cfg = dataclasses.replace(load_config(), database_url=dsn)
            if cfg.api_pool_size + cfg.api_pool_max_overflow < k + 2:
                raise SurgeRefusal(
                    f"api-role pool {cfg.api_pool_size}+{cfg.api_pool_max_overflow} cannot carry "
                    f"width {k} (needs >= k + 2): the worker-role 2/0 default stalls any fan-out"
                )
            engine = make_engine(cfg, role="api")
        # ---- refusal 3: ASK THE SERVER. The DSN string is not evidence (`?dbname=km` parses as a
        # host), and make_engine is lazy, so an unreachable clone would otherwise become a leg's
        # worth of error rows instead of a refusal. Before the warm, before the client.
        asserted_database = assert_live_database(engine)
        # ---- refusal 4 (PREREG §9 refusal 3): the COMMITTED clone-parity record, read against
        # the database the server just named. Before the warm, before the client.
        if clone_parity is None:
            raise SurgeRefusal(
                "refusing a live grading leg with no --clone-parity record: PREREG §9 refusal 3 "
                f"requires {PARITY_RECORDER} to have been run against `km` and this clone, and "
                "its record committed with the run (a --replay leg needs none)"
            )
        parity_record = read_clone_parity(clone_parity, asserted_database=asserted_database)
        parity_reading = {
            "path": str(clone_parity),
            "sha256": hashlib.sha256(Path(clone_parity).read_bytes()).hexdigest(),
            **{k: parity_record.get(k) for k in PARITY_KEYS},
            "utf8": parity_record.get("utf8"),
            "database": parity_record.get("database"),
        }
        # fastText's lid.176 singleton is unguarded — warm it on the MAIN thread.
        from km.ingest.langdetect import predict_top_label

        predict_top_label("warming the lid.176 singleton before the fan-out")
        if llm_factory is not None:
            llm = llm_factory()
        else:
            from km.common import gateway_ledger
            from km.common.llm import LLMClient
            from km.evalx.adapters_live_claims import _NoCacheLLM

            llm = _NoCacheLLM(
                LLMClient(purpose=gateway_ledger.PURPOSE_EVAL)
            )  # never abort_inflight() — one-way per client

    if ask is None and replay is None:
        from km.retrieval.ask import run_ask as ask  # noqa: PLW0127

    pack_sha256 = None
    if pack_path is not None and Path(pack_path).exists():
        pack_sha256 = hashlib.sha256(Path(pack_path).read_bytes()).hexdigest()

    from surge.grade_prep import GRADER_RUBRIC_SHA, UnknownGraderRubricPin, resolve_grader_rubric
    from surge.grade_prep import grader_rubric_sha as _grader_rubric_sha_of

    # F3 (session 109 lane grader Fable r1): the header sha must be the rubric THIS pack's own
    # manifest pins (OI-455 (b) / R-109-17), never unconditionally the EN constant — a zh run
    # driven through here would otherwise stamp the EN sha into raw.jsonl while grade_prep's
    # registry (and grades.jsonl, the fold report) carry the zh fork's, and `score.Run.grader_sha`
    # raises `WithinRunGraderDrift` on the disagreement. `pack_path=None` (no pack file on this
    # leg) falls back to the pre-existing constant, unchanged.
    if pack_path is not None:
        # N4 (session 109 lane grader Fable r2): a stale/unregistered manifest pin must refuse
        # BY NAME, before the log opens (the same posture every other refusal in this function
        # takes) — not an uncaught traceback from resolve_grader_rubric.
        try:
            grader_rubric_sha = (
                _grader_rubric_sha_of(resolve_grader_rubric(pack_path, fork=grader_rubric_fork))
                or None
            )
        except UnknownGraderRubricPin as exc:
            raise SurgeRefusal(f"refusing a live grading leg: {exc}") from exc
    elif grader_rubric_fork is not None:
        raise SurgeRefusal(
            "--rubric-fork needs the pack path: a fork is checked against the pack's own pin"
        )
    else:
        grader_rubric_sha = GRADER_RUBRIC_SHA or None
    toml_identity = read_toml_identity()

    log = _open_log(
        run_root,
        pack=str(pack_path) if pack_path is not None else "eval/real/gold/surge",
        resume=resume,
        header_extra={
            "run_id": run_id,
            "width": k,
            # R-109-13 / OI-419: where the width came from (explicit / dispatch / fallback) — only
            # when the CLI resolved it, so a programmatic caller's header is unchanged
            **({"width_reading": dict(width_reading)} if width_reading is not None else {}),
            # a replay leg opens no database at all, so the declaration must say so
            "db_on_workers": replay is None,
            "replay": None if replay is None else str(replay),
            "derived_root": str(derived_root),
            # what was CONNECTED TO, not what was asked for (OI-372). The parsed string is kept
            # beside it so a disagreement between the two is visible rather than silent.
            "dsn_database": asserted_database,
            "dsn_database_parsed": None if dsn is None else database_name(dsn),
            "pack_path": None if pack_path is None else str(pack_path),
            "pack_sha256": pack_sha256,
            # R-132-3: the registered amendment the item set was read through, BESIDE the frozen sha (only when one
            # was given, so a frozen-pack header is byte-identical to before)
            **({"pack_amendment": dict(pack_amendment)} if pack_amendment is not None else {}),
            **({"rubric_fork": str(grader_rubric_fork)} if grader_rubric_fork is not None else {}),
            # PREREG §9 refusal 2 is mechanised in `score.refuse_grader_drift`, which needs the
            # sha the run STOOD ON: read from the file at run time, never hard-coded.
            "rubric_grader_sha": grader_rubric_sha,
            # MINOR-6: WHICH code produced this run, and whether it was the committed code.
            **code_identity(),
            # W8-2 lane A4: WHICH SERVING MODE produced it. Run 3 differs from run 2 by
            # `[composer].reasoning` and nothing else, so the reading is taken from the
            # EFFECTIVE config this driver loaded — not from a flag an operator retyped. None
            # on a replay leg, which loads no config at all: a recorded absence, never a guess.
            "composer_reasoning": None if cfg is None else read_composer_reasoning(cfg),
            # Session 90 (OI-420): the other two axes a variant moves. `citation_check_profile`
            # names WHICH deterministic citation guard produced this run's `citation_strip`
            # class (fold F1) and `composer_prompt` names the RESOLVED prompt file + its sha
            # (plan §4). Both None on a replay leg, which loads no config at all.
            "citation_check_profile": None if cfg is None else read_citation_check_profile(cfg),
            "composer_prompt": None if cfg is None else read_composer_prompt(cfg),
            # Fold F2: WHICH km.toml this leg read. Recorded on a replay leg too — a replay
            # loads no config, but the file the process WOULD have read is still a fact about
            # the environment, and its absence here was how a variant run could be mistaken for
            # a shipped-configuration run.
            **toml_identity,
            "clone_parity": parity_reading,
            "resumed_utc": utc_start if resumed_from is not None else None,
            "adjudication": adjudication_reading,
            "load_note": f"surge grading leg, width {k}, self-admitting at km-dispatch /acquire",
        },
    )

    in_flight = {"n": 0}
    in_flight_lock = threading.Lock()

    def one(item: SurgeItem) -> dict[str, Any]:
        if replay is not None:
            recorded = replay_records.get(item.id)
            if recorded is None:
                raise SurgeRefusal(f"--replay log carries no record for {item.id}")
            return recorded.model_dump()
        with in_flight_lock:
            in_flight["n"] += 1
        try:
            first_token: dict[str, float] = {}
            started = time.perf_counter()

            # Fold F8: the driver's own stream_cb receives EXACTLY the attempt-1 deltas
            # (`ask.run_ask`: "stream_cb receives DRAFT tokens only", ask.py:222 — a regen
            # composes with `stream_cb=None`). Accumulating them is the only place the attempt-1
            # DRAFT can be captured: `ask` persists the delivered answer plus at most
            # `uncited_sentences[:10]` truncated to 400 chars, so every counterfactual over a
            # frozen log before this fold was partial by construction (review MAJOR-4).
            draft: list[str] = []

            def stream_cb(_delta: str) -> None:
                first_token.setdefault("t", time.perf_counter())
                draft.append(_delta)

            assert ask is not None
            outcome = ask(
                engine, cfg, llm, query=item.question, user_id=user_id, stream_cb=stream_cb
            )
            completion_ms = round((time.perf_counter() - started) * 1000.0, 3)
            ft = first_token.get("t")
            ttft_ms = None if ft is None else round((ft - started) * 1000.0, 3)
            chunk_ids = [
                cid for cid in (_chunk_id_of(b) for b in outcome.citations) if cid is not None
            ]
            page_ids = [
                pid for pid in (_page_id_of(b) for b in outcome.citations) if pid is not None
            ]
            record = SurgeAnswerRecord(
                unit_id=item.id,
                utc=utc_now(),
                run_id=run_id,
                trace_id=_str_or_none(outcome.trace_id),
                answer_id=_str_or_none(outcome.answer_id),
                status=outcome.status,
                markdown=outcome.markdown,
                post_check=dict(outcome.post_check or {}),
                citations=[],
                query_language=outcome.query_language,
                composer_version=outcome.composer_version,
                warnings=list(outcome.warnings or []),
                ttft_ms=ttft_ms,
                completion_ms=completion_ms,
                # stamped by bounded_run on the CALLING thread at submission (N-1); a worker
                # cannot read its own submit-time occupancy without racing the pool.
                in_flight_at_submit=None,
                # "" (streamed, empty) and None (never streamed) are different facts; a
                # non-streaming compose path leaves the list empty and reads None.
                draft_markdown="".join(draft) if draft else None,
            )
            row = record.model_dump()
            row["_citation_blocks"] = outcome.citations
            row["_chunk_ids"] = chunk_ids
            row["_page_ids"] = page_ids
            return row
        finally:
            with in_flight_lock:
                in_flight["n"] -= 1

    def append(row: dict[str, Any]) -> None:
        blocks = row.pop("_citation_blocks", None)
        chunk_ids = row.pop("_chunk_ids", None)
        page_ids = row.pop("_page_ids", None)
        if blocks is not None:
            identity: dict[str, dict[str, Any]] = {}
            page_identity: dict[str, dict[str, Any]] = {}
            if (chunk_ids or page_ids) and engine is not None:
                with engine.begin() as conn:  # the CALLING thread, bounded reads
                    if chunk_ids:
                        identity = fetch_chunk_identity(conn, chunk_ids)
                    if page_ids:
                        page_identity = fetch_page_identity(conn, page_ids)
            caps = captured_citations(blocks, identity, page_identity)
            row["citations"] = [c.model_dump() for c in caps]
            record_page_cite_warning(row, caps)
        if row.get("error"):
            # ``E6RawLog.append`` deliberately leaves an ERROR row unstamped, and
            # ``SurgeAnswerRecord`` requires ``utc`` + ``run_id`` unconditionally — so one
            # DispatchGroupDown row used to leave a raw.jsonl that citecheck, grade_prep and
            # score all REFUSED to open (review finding 1). Stamp them here, on the calling
            # thread, before the row is written. E6 readers ignore extra keys, so
            # ``unresolved_units`` is unaffected.
            row.setdefault("utc", utc_now())
            row.setdefault("run_id", run_id)
        log.append(row)

    try:
        stats = bounded_run(
            list(items),
            one,
            k=k,
            log_append=append,
            decided_ids=lambda: set(log.done),
            should_halt=should_halt,
            on_tick=on_tick,
            db_on_workers=replay is None,
            unit_id=lambda i: i.id,
        )
    finally:
        # rows are flushed per append, so a KeyboardInterrupt already leaves a resumable log —
        # closing the handle in a finally makes that explicit rather than incidental.
        log.close()

    from model_validator.common import unresolved_units

    rows = [r for r in log.rows if r.get("kind") != "header"]
    holes = unresolved_units(rows)
    scored = {str(r["unit_id"]) for r in rows if r.get("unit_id") and not r.get("error")}
    return LegSummary(
        n_items=len(items),
        n_items_scored=len(scored),
        units_failed=len(holes),
        errors=stats.errors,
        excluded_items=sorted(holes),
        width=k,
        raw_log_path=str(log.path),
        utc_start=utc_start,
        utc_end=utc_now(),
        max_in_flight_at_submit=stats.max_in_flight_at_submit,
        citation_check_profile=None if cfg is None else read_citation_check_profile(cfg),
        composer_prompt=None if cfg is None else read_composer_prompt(cfg),
        km_toml_env=toml_identity["km_toml_env"],
        variant_toml_sha256=toml_identity["variant_toml_sha256"],
    )


def _chunk_id_of(block: Any) -> str | None:
    from km.evalx.adapters_live_task import _block_chunk_id, _block_kind

    if _block_kind(block) == "page":
        return None
    cid = _block_chunk_id(block)
    return None if cid is None else str(cid)


def _page_id_of(block: Any) -> str | None:
    """The ``page_id`` of a PAGE block — ``CiteBlockV2.ref_id`` (composer.py: ``ref_id`` is the
    ``page_id`` when ``kind == 'page'``). ``km.evalx.adapters_live_task`` has no page-id helper, so
    this is the driver's, written the same way and ``getattr``-tolerant of the old point-path
    ``CiteBlock``, which has no ``ref_id`` and is never a page."""
    from km.evalx.adapters_live_task import _block_kind

    if _block_kind(block) != "page":
        return None
    ref = getattr(block, "page_id", None)
    if ref is None:
        ref = getattr(block, "ref_id", None)
    return None if ref is None else str(ref)


# ---------------------------------------------------------------------- the concurrency leg


@dataclass
class SSEOutcome:
    """One ``/ask`` attempt, as the injectable client reports it."""

    status_code: int = 200
    retry_after_s: float | None = None
    ttft_s: float | None = None
    ttft_flagged: bool = False
    final_s: float | None = None
    total_s: float | None = None
    answer_status: str | None = None
    error: str | None = None


@dataclass
class ConcurrencyItemResult:
    unit_id: str
    level: int
    attempts: int = 0
    rejected_429: int = 0
    admitted: bool = False
    exhausted: bool = False
    ttft_s: float | None = None
    ttft_flagged: bool = False
    completion_s: float | None = None
    answer_status: str | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


#: Per-item 429 retry budget (plan §4.3, r1 finding T-5).
RETRY_BUDGET_429 = 3


def session_cookie(cookie_jar: str | None = None) -> str:
    """The ``km_session`` value from a curl cookie jar — ``ask_sse_driver._session_cookie``'s
    convention, reused rather than re-spelled (the owner creates the jar with a ``read -s``
    scratchpad script; passwords never reach a transcript).

    ``KM_API_COOKIES`` is set only for the duration of the read and restored afterwards: a driver
    that permanently rewrites its own process environment is a side effect nobody asked for
    (review finding 14).
    """
    import os

    from ask_sse_driver import _session_cookie

    if cookie_jar is None:
        return _session_cookie()
    previous = os.environ.get("KM_API_COOKIES")
    os.environ["KM_API_COOKIES"] = str(cookie_jar)
    try:
        return _session_cookie()
    finally:
        if previous is None:
            os.environ.pop("KM_API_COOKIES", None)
        else:
            os.environ["KM_API_COOKIES"] = previous


def parse_retry_after(value: str | None, *, now: float | None = None) -> float | None:
    """RFC 9110 ``Retry-After``: delta-seconds (int, and tolerate a float) OR an HTTP-date.

    The float-only parse silently dropped the HTTP-date form onto the 5 s default (review finding
    14). A date in the past, or anything unparseable, returns ``None`` so the caller's own default
    applies; a negative delta is clamped to 0.
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    from email.utils import parsedate_to_datetime

    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    reference = datetime.now(UTC).timestamp() if now is None else now
    return max(0.0, when.timestamp() - reference)


def _httpx_sse_client(
    api_base: str, cookie: str
) -> Callable[[str], SSEOutcome]:  # pragma: no cover
    """The real SSE client. Exercised only against a live second ``km-api`` (W8-2)."""
    import httpx

    def _ask(query: str) -> SSEOutcome:
        t0 = time.monotonic()
        ttft: float | None = None
        final_s: float | None = None
        answer_status: str | None = None
        event: str | None = None
        with httpx.Client(timeout=httpx.Timeout(connect=10, read=600, write=30, pool=10)) as c:
            with c.stream(
                "POST",
                f"{api_base.rstrip('/')}/ask",
                json={"query": query},
                headers={"Cookie": f"km_session={cookie}"},
            ) as resp:
                if resp.status_code == 429:
                    resp.read()
                    return SSEOutcome(
                        status_code=429,
                        retry_after_s=parse_retry_after(resp.headers.get("Retry-After")),
                        total_s=time.monotonic() - t0,
                    )
                if resp.status_code >= 400:
                    resp.read()
                    return SSEOutcome(
                        status_code=resp.status_code,
                        error=f"http {resp.status_code}",
                        total_s=time.monotonic() - t0,
                    )
                for line in resp.iter_lines():
                    if line.startswith("event:"):
                        event = line.split(":", 1)[1].strip()
                    elif line.startswith("data:"):
                        if event == "token" and ttft is None:
                            ttft = time.monotonic() - t0
                        elif event == "final":
                            final_s = time.monotonic() - t0
                            try:
                                answer_status = json.loads(line.split(":", 1)[1]).get("status")
                            except (ValueError, AttributeError):
                                answer_status = None
                        elif event == "error":
                            # an error frame AFTER tokens: the TTFT already measured is a real
                            # reading and is kept (review finding 14)
                            return SSEOutcome(
                                status_code=200,
                                ttft_s=ttft,
                                ttft_flagged=ttft is None,
                                error=line.split(":", 1)[1].strip(),
                                total_s=time.monotonic() - t0,
                            )
        flagged = ttft is None
        return SSEOutcome(
            status_code=200,
            ttft_s=final_s if flagged else ttft,
            ttft_flagged=flagged,
            final_s=final_s,
            total_s=time.monotonic() - t0,
            answer_status=answer_status,
        )

    return _ask


#: The E1 dry-run's offline SSE client: a deterministic stand-in that needs no server. An item
#: whose question begins with this marker always 429s, which is how the fixture exercises the
#: per-item retry budget and the ``concurrency_failure`` class with no km-api running.
FIXTURE_429_MARKER = "CONCURRENCY-FIXTURE:"


def fixture_sse_client(*, retry_after_s: float = 0.0) -> Callable[[str], SSEOutcome]:
    """An offline, deterministic ``/ask`` stand-in for the E1 dry-run and for tests."""

    def _ask(query: str) -> SSEOutcome:
        if query.startswith(FIXTURE_429_MARKER):
            return SSEOutcome(status_code=429, retry_after_s=retry_after_s, total_s=0.01)
        seed = int(hashlib.sha256(query.encode("utf-8")).hexdigest()[:6], 16)
        ttft = 0.30 + (seed % 400) / 1000.0
        final = ttft + 1.10 + (seed % 700) / 1000.0
        streams = seed % 5 != 0  # one answer in five is a non-confirmed final: no token frames
        return SSEOutcome(
            status_code=200,
            ttft_s=ttft if streams else final,
            ttft_flagged=not streams,
            final_s=final,
            total_s=final,
            answer_status="confirmed" if streams else "flagged",
        )

    return _ask


def run_concurrency_leg(
    items: Sequence[SurgeItem],
    *,
    api_base: str,
    cookie_jar: str | None,
    levels: Sequence[int] = (1, 2, 4, 8),
    sample_seed: int,
    sample_n: int,
    run_root: Path | str,
    sse_client: Callable[[str], SSEOutcome] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    pack_amendment: Mapping[str, Any] | None = None,
    pack_sha256: str | None = None,
) -> dict[str, Any]:
    """The HTTP ``/ask`` leg at each level of ``levels`` over a seeded item sample (plan §4.3).

    ``pack_amendment`` / ``pack_sha256`` (R-132-3, lane G10 r2): when the CLI read the items through a registered
    amendment, ``concurrency.json`` records the amendment stamp and the FROZEN items file's sha beside it, so a run on
    the amended set is distinguishable from one on the frozen set. Both keys are written only when given.

    The per-item 429 budget is ``RETRY_BUDGET_429`` and it HONOURS ``Retry-After``. At
    ``ask_max_concurrent = 2`` / ``ask_admission_timeout_s = 0`` levels 4 and 8 are EXPECTED to
    reject most submissions — that IS the reading, not a fault. TTFT is the first ``token``
    frame; a non-``confirmed`` final never streams tokens, so TTFT falls back to the final-frame
    time and is FLAGGED (the ``ask_sse_driver`` convention).
    """
    import random

    run_root = Path(run_root)
    run_root.mkdir(parents=True, exist_ok=True)
    pool = sorted(items, key=lambda i: i.id)
    n = min(int(sample_n), len(pool))
    sample = random.Random(sample_seed).sample(pool, n) if n else []
    client = sse_client or _httpx_sse_client(api_base, session_cookie(cookie_jar))

    def one(item: SurgeItem, level: int) -> ConcurrencyItemResult:
        result = ConcurrencyItemResult(unit_id=item.id, level=level)
        for _attempt in range(RETRY_BUDGET_429 + 1):
            result.attempts += 1
            outcome = client(item.question)
            if outcome.status_code == 429:
                result.rejected_429 += 1
                if result.rejected_429 > RETRY_BUDGET_429:
                    break
                sleep(outcome.retry_after_s if outcome.retry_after_s is not None else 5.0)
                continue
            result.admitted = True
            result.ttft_s = outcome.ttft_s
            result.ttft_flagged = outcome.ttft_flagged
            result.completion_s = (
                outcome.final_s if outcome.final_s is not None else outcome.total_s
            )
            result.answer_status = outcome.answer_status
            result.error = outcome.error
            return result
        result.exhausted = True
        return result

    by_level: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    for level in levels:
        results: list[ConcurrencyItemResult] = []
        if level <= 1:
            results = [one(i, level) for i in sample]
        else:
            with ThreadPoolExecutor(max_workers=level, thread_name_prefix="surge-http") as ex:
                results = list(ex.map(lambda i, lv=level: one(i, lv), sample))
        rows.extend(r.as_dict() for r in results)
        ttfts = [r.ttft_s for r in results if r.ttft_s is not None]
        comps = [r.completion_s for r in results if r.completion_s is not None]
        by_level[str(level)] = {
            "level": level,
            "n_items": len(results),
            "admitted": sum(1 for r in results if r.admitted),
            "rejected_429": sum(r.rejected_429 for r in results),
            "concurrency_failures": sum(1 for r in results if r.exhausted),
            "errors": sum(1 for r in results if r.error),
            "ttft_flagged": sum(1 for r in results if r.ttft_flagged),
            "ttft_p50_s": percentile(ttfts, 0.50),
            "ttft_p95_s": percentile(ttfts, 0.95),
            "ttft_mean_s": round(statistics.fmean(ttfts), 4) if ttfts else None,
            "completion_p50_s": percentile(comps, 0.50),
            "completion_p95_s": percentile(comps, 0.95),
        }
    summary = {
        "api_base": api_base,
        "levels": list(levels),
        "sample_seed": sample_seed,
        "sample_n": n,
        "sample_ids": [i.id for i in sample],
        "retry_budget_429": RETRY_BUDGET_429,
        "by_level": by_level,
        "utc": utc_now(),
    }
    if pack_amendment is not None:
        summary["pack_amendment"] = dict(pack_amendment)
        summary["pack_sha256"] = pack_sha256
    (run_root / "concurrency.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (run_root / "concurrency-items.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8"
    )
    return summary


# ------------------------------------------------------------------------------------ CLI


def _load_pack(path: Path) -> list[SurgeItem]:
    return [SurgeItem.model_validate(r) for r in read_jsonl(path)]


def _load_pack_amended(path: Path, amendment: Path) -> tuple[list[SurgeItem], dict[str, Any]]:
    """The pack's items through a registered amendment (R-132-3), and the amendment's stamp."""
    from surge.amendment import load_chain_items

    chain = load_chain_items(path, amendment)
    assert chain.amendment is not None
    return chain.items, chain.amendment


def make_halt(halt_file: Path | str | None) -> Callable[[], bool]:
    """``should_halt`` for the CLI: a HALT FILE appearing, or one SIGINT.

    Plan §4.1 pins both. A second SIGINT is left to Python's default so an operator can always
    get out; the first one asks the run to drain, which is what "in-flight work DRAINED" means.
    """
    state = {"signalled": False}

    def _on_sigint(_sig: int, _frame: Any) -> None:
        if state["signalled"]:
            signal.default_int_handler(_sig, _frame)
        state["signalled"] = True
        print("\nSIGINT: halting after the work in flight drains (send again to abort)", flush=True)

    with contextlib.suppress(ValueError):  # not the main thread -> no handler, file still works
        signal.signal(signal.SIGINT, _on_sigint)

    path = Path(halt_file) if halt_file is not None else None

    def _halt() -> bool:
        return state["signalled"] or (path is not None and path.exists())

    return _halt


def _tick_printer() -> Callable[[dict[str, Any]], None]:
    last = {"t": 0.0}

    def _tick(stats: dict[str, Any]) -> None:
        now = time.monotonic()
        if now - last["t"] < 5.0 and not stats.get("halted"):
            return
        last["t"] = now
        print(
            f"[{utc_now()}] in_flight={stats['in_flight']} submitted={stats['submitted']} "
            f"done={stats['done']} errors={stats['errors']}",
            flush=True,
        )

    return _tick


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.driver",
        description="The surge driver: bounded fan-out, the in-process grading leg, --replay, "
        "and the HTTP concurrency leg.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    grade = sub.add_parser("grade", help="the in-process grading leg (needs a CLONE dsn)")
    grade.add_argument("--pack", required=True, type=Path)
    grade.add_argument("--dsn", default=None)
    grade.add_argument(
        "--k",
        type=int,
        default=None,
        help="driver width. Absent = DERIVED at run time (owner ruling R-109-13, OI-419): the MIN "
        "of the running km-dispatch's per-engine caps over the phase's generation endpoint + "
        f"km-rerank (GET /status), or {FALLBACK_WIDTH} when the dispatcher does not answer or "
        "serves neither; an explicit --k wins. The reading is printed and stamped into the run "
        "header.",
    )
    grade.add_argument("--run-root", required=True, type=Path)
    grade.add_argument("--derived-root", default="/srv/km/derived")
    grade.add_argument("--resume", action="store_true")
    grade.add_argument(
        "--clone-parity",
        type=Path,
        default=None,
        help="REQUIRED for a live leg (PREREG §9 refusal 3): the committed JSON parity record "
        f"of this clone against `km` — the record {PARITY_RECORDER} writes, carrying "
        "`database`, `documents`, `chunks`, `claims`, `entities`, `pages_current_rev`, "
        "`parity: true` and `utf8: true`",
    )
    grade.add_argument(
        "--rubric-fork",
        type=Path,
        default=None,
        help="a REGISTERED grader-rubric fork (grade_prep.RUBRIC_FORKS, R-132-4) whose sha the header "
        "records as rubric_grader_sha; refused unless it is a fork of the rubric the pack's manifest pins",
    )
    grade.add_argument(
        "--halt-file",
        type=Path,
        default=None,
        help="halt when this path exists; SIGINT halts too. Both DRAIN the work in flight.",
    )

    replay = sub.add_parser("replay", help="substitute a recorded raw.jsonl (no DB, no plane)")
    replay.add_argument("--pack", required=True, type=Path)
    replay.add_argument("--raw", required=True, type=Path)
    replay.add_argument("--run-root", required=True, type=Path)
    replay.add_argument("--derived-root", default="/srv/km/derived")
    replay.add_argument("--k", type=int, default=1)
    replay.add_argument(
        "--rubric-fork",
        type=Path,
        default=None,
        help="as for `grade`: a re-grade of a frozen run under a registered fork replays it under the "
        "fork's sha",
    )

    conc = sub.add_parser("concurrency", help="the HTTP /ask leg against a second km-api")
    conc.add_argument("--pack", required=True, type=Path)
    conc.add_argument("--api-base", required=True)
    conc.add_argument("--cookie-jar", default=None)
    conc.add_argument("--levels", default="1,2,4,8")
    conc.add_argument("--sample-seed", type=int, required=True)
    conc.add_argument("--sample-n", type=int, default=60)
    conc.add_argument("--run-root", required=True, type=Path)
    conc.add_argument(
        "--fake-client",
        action="store_true",
        help="use the deterministic offline SSE stand-in (the E1 dry-run path; no server, no "
        "cookie jar, no model plane)",
    )

    for sp in (grade, replay, conc):
        sp.add_argument(
            "--amendment",
            type=Path,
            default=None,
            help="a registered re-anchor amendment of the pack (R-132-3, surge.amendment): only the items "
            "it keeps are asked; pack_sha256 stays the frozen file's sha and the amendment's sha is "
            "recorded beside it. REFUSED (rc 4) when it was written for another pack.",
        )

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    pack_amendment: dict[str, Any] | None = None
    if args.amendment is None:
        items = _load_pack(args.pack)
    else:
        try:
            items, pack_amendment = _load_pack_amended(args.pack, args.amendment)
        except (OSError, ValueError) as exc:
            print(f"REFUSED: amendment: {exc}", file=sys.stderr)
            return 4

    try:
        if args.cmd == "concurrency":
            summary = run_concurrency_leg(
                items,
                api_base=args.api_base,
                cookie_jar=args.cookie_jar,
                levels=tuple(int(x) for x in args.levels.split(",") if x.strip()),
                sample_seed=args.sample_seed,
                sample_n=args.sample_n,
                run_root=args.run_root,
                sse_client=fixture_sse_client() if args.fake_client else None,
                sleep=(lambda _s: None) if args.fake_client else time.sleep,
                pack_amendment=pack_amendment,
                pack_sha256=(
                    None
                    if pack_amendment is None
                    else hashlib.sha256(Path(args.pack).read_bytes()).hexdigest()
                ),
            )
            print(json.dumps(summary["by_level"], indent=2, sort_keys=True))
            return 0
        width = None
        k = args.k
        if args.cmd == "grade":
            # resolved in the COMMAND BODY, never as an argparse default: `--help` and the other
            # subcommands must not touch the network
            width = default_width(grade_aliases(), requested=args.k)
            k = width.k
            print(f"width: {json.dumps(width.as_dict(), sort_keys=True)}", flush=True)
        summary = run_grading_leg(
            items,
            dsn=None if args.cmd == "replay" else args.dsn,
            k=k,
            width_reading=None if width is None else width.as_dict(),
            run_root=args.run_root,
            derived_root=args.derived_root,
            replay=args.raw if args.cmd == "replay" else None,
            resume=getattr(args, "resume", False),
            should_halt=(make_halt(args.halt_file) if args.cmd == "grade" else None),
            on_tick=_tick_printer(),
            pack_path=args.pack,
            clone_parity=getattr(args, "clone_parity", None),
            pack_amendment=pack_amendment,
            grader_rubric_fork=getattr(args, "rubric_fork", None),
        ).as_dict()
    except SurgeRefusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 4
    (Path(args.run_root) / "leg-summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
