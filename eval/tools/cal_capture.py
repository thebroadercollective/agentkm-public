"""Session 112 lane L-CAL (OI-516) — the CAPTURE driver of the Qwen3 tau / keep_top calibration DIAGNOSTIC.

PLAN: eval/reports/session-112/lanes/cal/PLAN.txt rev 2 (row 1). REPORT-ONLY (owner ruling D-IMPL-278 decision 1): no
verdict, no threshold, no strata-gate row; nothing here moves tau or keep_top.

Two subcommands:

``chunk-map``  (no model call) for every chunk-frame (visual) evidence span of the surge packs, today's VISUAL chunks on
               the span's own document; a quote occurring as a substring in EXACTLY ONE of them maps
               ``{old chunk_id: that chunk's text}``; more than one -> ``ambiguous``; none -> ``quote_absent``; a document
               with no visual chunk -> ``document_absent``. The map (TEXT: local-only) is what the pack's own re-anchor CLI
               takes as ``--chunk-text-map`` (Fable plan r1-1) — the substring rule is the tool's, this only supplies the
               lookup its ``chunk_id`` key can no longer find (the recorded ids did not survive the re-ingest).
``capture``    per item of the packs: production :func:`km.retrieval.hybrid.run_point_path` ONCE — the function /ask calls,
               never /ask itself (which persists a trace) — and a PK-bounded read of each pool candidate's identity
               (doc sha256, char span, kind, text sha256; never the text). Output: local-only JSONL.

Guards (PLAN row 1): g1 a server-side read-only engine (``default_transaction_read_only=on``) and ``current_database()``
== the expected name, both asserted by :func:`assert_session` as the FIRST query of each subcommand (it refuses unless
``transaction_read_only`` reads ``on``); g2 a CLASS-LEVEL SQLAlchemy write guard that refuses AND COUNTS every non-read
statement in the process (the degradation writer builds its own pool and swallows errors, so only a count makes a
refusal visible). Session 146 CAPFIX (D-1228): g2 also admits the savepoint transaction control of the LLM keyword leg
(``conn.begin_nested()`` in keyword_llm.run_tiered_guarded) in EXACT forms only — ``SAVEPOINT <ident>``,
``RELEASE [SAVEPOINT] <ident>``, ``ROLLBACK TO [SAVEPOINT] <ident>`` and the bare ``ROLLBACK`` (ASCII whitespace and
case folding only). ON THE CAPTURE'S OWN ENGINE (:func:`read_only_engine`) THE SERVER-SIDE READ ONLY TRANSACTION (g1)
REMAINS THE WRITE BARRIER: a savepoint is permitted inside a read-only transaction and any write issued inside one is
refused by the server (lane CAPFIX probes p01 / p03, /home/user/km-runs/s146/capfix/probes/). Any OTHER engine the process
builds (the degradation writer's own pool) is not read-only: for it g2 is the statement barrier and g3 the backstop;
g3 a before/after census (index-backed maxima; foreign writers named, not assumed away); g4 the reranker identity
(Qwen3 root + the km.toml tau) on every result — ONE km-rerank slot per question is only right for Qwen3's ``original``
query mode, so any other root refuses; g5 langdetect warmed on the calling thread; g6 engine pool >= k + 2; g7
text- or path-bearing outputs only under ``local-only/``. Every model call goes through the cache-busted
``_NoCacheLLM`` (asserted, OI-57); the width is ``resolve_fanout_width``'s k over :func:`fanout_aliases` (the two query
embeds, km-rerank, and the generate alias when the LLM keyword leg runs: RV-CAPFIX m4) with the peak in-flight logged
(OI-390). ``main`` uninstalls every write guard it installed on the way out (a refusal included).

THE POOL READ (session 146 lane CAPFIX; owner R-146-9, path P2). The capture reads the pool ``run_point_path`` builds
from km.toml's ``[retrieval.redesign]`` table, so a capture states WHICH pool it read. By default (``pool="today"``) it
reads today's pool as configured: it admits the answer-side ``coverage_line`` and the NINE keys of
:data:`TODAY_POOL_REDESIGN_KEYS`, pinned BY NAME (their values are read as configured), and refuses any other key — a
new lever is a new pool, so it refuses until this list is changed by a reviewed commit. ``--s113-pool`` keeps the
session-113 rule unchanged (every key refuses but ``coverage_line``). Either way the whole table (every key and value)
and its sha256 go into the capture report and the refusal record, and the pool name with the sha into every captured
row (``redesign_stamp`` / ``row_stamp``), so the CAPTURE'S OWN OUTPUTS can never be mistaken for the session-113 pool;
a reading built from them carries the stamp only through ``cal_readings`` (which refuses mixed or missing stamps and an
arm pair whose stamps differ). The report also names the code commit of the imported checkout (``code_identity``, m8:
under ``pool_mode = "union_quotas"`` the quotas are code defaults, so the table alone does not state the pool).
Under today's ``keyword_mode = "llm_terms"`` each item also makes the LLM keyword leg's km-generate call(s); the leg's
fall-open is recorded per row as codes and counts only (``keyword_record``; EVAL.16) and counted in the report.

Exit codes: 0 ok · 2 refused before any model call · 4 an item errored (``--allow-errors`` to accept) · 5 the write
guard counted a refusal or the census moved on a table this path could write · 6 the reranker identity moved.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, ClassVar

__all__ = [
    "ANSWER_SIDE_REDESIGN_KEYS",
    "FOREIGN_AUDIT_ACTIONS",
    "PACKS",
    "PARITY_KEYS",
    "POOL_MODES",
    "POOL_S113",
    "POOL_TODAY",
    "QWEN3_ROOT",
    "TODAY_POOL_REDESIGN_KEYS",
    "CaptureRefused",
    "WriteGuard",
    "build_parser",
    "candidate_rows",
    "census_refusal",
    "code_identity",
    "config_parity",
    "fanout_aliases",
    "identity_refusal",
    "is_read_statement",
    "keyword_fallback_counts",
    "keyword_record",
    "load_pack_items",
    "redesign_refusal",
    "redesign_stamp",
    "row_stamp",
    "text_path_refusal",
    "visual_chunk_map",
]

PACKS: tuple[str, ...] = ("eval/real/gold/surge", "eval/real/gold/surge-zh")
QWEN3_ROOT = "Qwen/Qwen3-Reranker-4B"

#: The retrieval keys /ask reads through km.config and every instrument reads from km.toml (R-110-8 divergence rule).
PARITY_KEYS: tuple[str, ...] = (
    "retrieval.fused_top_k",
    "retrieval.dense_top_k_text",
    "retrieval.dense_top_k_visual",
    "retrieval.fts_top_k",
    "retrieval.rerank_keep_top",
    "retrieval.rrf_k",
    "retrieval.arm_weight_dense_text",
    "retrieval.arm_weight_dense_visual",
    "retrieval.arm_weight_fts",
    "retrieval.hnsw_ef_search",
    "retrieval.hnsw_iterative_scan",
)

#: audit_log actions written by OTHER processes on this host every minute or hour (the dispatcher snapshot, the budget
#: and host-probe timers, the embed canary/pin tools) — read 2026-09-28 by a PK-bounded census. The point path writes
#: none of them; a NEW action outside this set during the run is treated as ours and voids the run (g3).
FOREIGN_AUDIT_ACTIONS: frozenset[str] = frozenset(
    {
        "dispatch.snapshot",
        "budget_sample",
        "host_probe.run",
        "embed.sentinel_repin",
        "embed.sentinel_stamp_identity",
        "embed_probe.run",
        # Fable r2-4: also legitimate foreign writers on this host (census of 2026-09-28) — the owner's UI login, the
        # 02:30 UTC twin sweep and the 06:00 UTC weekly report. Our process emits NO audit action (the point path has no
        # audit writer), so widening this set can only prevent a false void, never admit a write of ours.
        "auth.login",
        "twin_sweep.run",
        "report.weekly.generate",
    }
)


class CaptureRefused(RuntimeError):
    """A pre-condition does not hold; nothing (more) was captured."""


# ---------------------------------------------------------------------------------------------------------- pure pieces

_READ = re.compile(r"^\s*(SELECT|SET|SHOW|WITH|BEGIN|COMMIT|RESET|EXPLAIN)\b", re.IGNORECASE)
_WRITE_WORD = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|TRUNCATE|CREATE|ALTER|DROP|COPY|GRANT|REVOKE|NOTIFY|LOCK|VACUUM|CLUSTER)\b",
    re.IGNORECASE,
)
#: ONE unquoted identifier that is not the keyword SAVEPOINT itself ("RELEASE SAVEPOINT" names no savepoint).
_SAVEPOINT_NAME = r"(?!SAVEPOINT\b)[A-Za-z_][A-Za-z0-9_]*"
#: CAPFIX (D-1228): the transaction control the keyword leg's ``conn.begin_nested()`` issues (keyword_llm.py
#: run_tiered_guarded: SAVEPOINT, then RELEASE on success or ROLLBACK TO on an error), and the bare ROLLBACK admitted
#: since session 112 — EXACT, anchored forms, one identifier, nothing else on the statement (no ``;``, no trailing text).
#: Any other ROLLBACK form (``ROLLBACK x``, ``ROLLBACK PREPARED``, ``ROLLBACK; …``) is refused.
_TXN_CONTROL = re.compile(
    rf"^\s*(?:SAVEPOINT\s+{_SAVEPOINT_NAME}|RELEASE\s+(?:SAVEPOINT\s+)?{_SAVEPOINT_NAME}"
    rf"|ROLLBACK\s+TO\s+(?:SAVEPOINT\s+)?{_SAVEPOINT_NAME}|ROLLBACK)\s*$",
    # RV-CAPFIX m1 (C1): ASCII \s and ASCII-only case folding, as the PostgreSQL lexer reads whitespace and keywords
    re.IGNORECASE | re.ASCII,
)


def is_read_statement(statement: str) -> bool:
    """True for a statement the capture may issue. A ``WITH`` carrying a data-modifying word is NOT a read. The savepoint
    forms of :data:`_TXN_CONTROL` are admitted as transaction control: they write nothing, and on the capture's own
    engine the server-side READ ONLY transaction (g1) stays the write barrier for anything issued inside a savepoint (on
    any other engine in the process this function IS the statement barrier)."""
    if _TXN_CONTROL.match(statement):
        return True
    if not _READ.match(statement):
        return False
    head = statement.lstrip()[:4].upper()
    if head == "WITH" and _WRITE_WORD.search(statement):
        return False
    if head == "EXPL" and _WRITE_WORD.search(statement):
        return False
    return True


class WriteGuard:
    """A CLASS-LEVEL ``Engine`` listener: every SQLAlchemy engine in the process (including the degradation writer's own
    ``get_engine`` pool) passes through it. A non-read statement is REFUSED (raises) and COUNTED — the count is the
    instrument, because ``km.common.degradations.record.record`` swallows the exception. Every installed guard is
    registered so :meth:`uninstall_all` (``main``'s exit, RV-CAPFIX m6) never leaves a listener on the Engine class."""

    _live: ClassVar[list[WriteGuard]] = []

    def __init__(self) -> None:
        self.refused: list[str] = []
        self._lock = threading.Lock()
        self._installed = False

    def check(self, statement: str) -> None:
        if is_read_statement(statement):
            return
        word = (statement.split() or ["<empty>"])[0].upper()
        with self._lock:
            self.refused.append(word)
        raise PermissionError(f"L-CAL write guard: non-read statement refused ({word})")

    def install(self) -> WriteGuard:
        if self._installed:
            return self
        from sqlalchemy import event
        from sqlalchemy.engine import Engine

        def _listener(conn, cursor, statement, params, context, executemany):  # noqa: ARG001 - SQLAlchemy signature
            self.check(statement)

        event.listen(Engine, "before_cursor_execute", _listener)
        self._listener = _listener
        self._installed = True
        WriteGuard._live.append(self)
        return self

    def uninstall(self) -> None:
        if not self._installed:
            return
        from sqlalchemy import event
        from sqlalchemy.engine import Engine

        event.remove(Engine, "before_cursor_execute", self._listener)
        self._installed = False
        if self in WriteGuard._live:
            WriteGuard._live.remove(self)

    @classmethod
    def uninstall_all(cls) -> None:
        for guard in list(cls._live):
            guard.uninstall()


def config_toml_path() -> Path:
    """The km.toml ``load_config()`` reads — it follows the CHECKOUT whose ``src`` is imported (Fable r2-1)."""
    from km.common import config as _cfg

    return Path(os.environ.get("KM_TOML") or _cfg.DEFAULT_TOML)


def code_identity() -> dict[str, Any]:
    """RV-CAPFIX m8: the checkout whose ``km`` package this process imported — its git HEAD and whether a TRACKED file
    differs from it. Under ``pool_mode = "union_quotas"`` the quotas are code defaults (km.retrieval.pool.POOL_SOURCES),
    so the redesign table states the configuration and this states the code. Never raises: an unreadable HEAD is
    recorded as None with the error's type name."""
    import km

    root = Path(km.__file__).resolve().parents[2]
    out: dict[str, Any] = {"km_checkout": str(root), "head": None, "dirty": None}
    try:
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        out["error"] = type(exc).__name__
        return out
    out.update(head=head, dirty=bool(status.strip()))
    return out


def fanout_aliases(toml: Mapping[str, Any]) -> list[str]:
    """RV-CAPFIX m4 (PLANE.13 / OI-390): every engine ONE item holds a slot on — the two query embeds and km-rerank, plus
    the generate alias when the LLM keyword leg runs (``keyword_mode = "llm_terms"``: one km-generate call at a time per
    item, keyword then translation). ``resolve_fanout_width`` takes k as the min cap over them. A keyword config the
    production resolver refuses raises its ``ConfigError`` (the capture turns it into a refusal)."""
    from km.common.config import embed_text_model, embed_visual_model, generate_model
    from km.retrieval.hybrid import RERANK_MODEL
    from km.retrieval.keyword_langs import resolve_keyword_plan

    t = dict(toml)
    aliases = [embed_text_model(t), embed_visual_model(t), RERANK_MODEL]
    if resolve_keyword_plan(t).llm_terms:
        aliases.append(generate_model(t))
    return aliases


def refused_report_path(report: Path) -> Path:
    """``capture-report.json`` -> ``capture-report.refused.json`` (Fable r3-2)."""
    report = Path(report)
    return report.with_name(f"{report.stem}.refused.json")


def write_refusal_report(report: Path, payload: Mapping[str, Any]) -> Path:
    """Write a refusal record BESIDE the capture report, never over it."""
    out = refused_report_path(report)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(payload, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    return out


def text_path_refusal(path: Path, what: str) -> str | None:
    """A text- or path-bearing output must live under a ``local-only/`` directory (gitignored, NFR-1)."""
    if "local-only" not in Path(path).parts:
        return f"{what} {path} carries corpus text or chunk identities — write it under a local-only/ directory"
    return None


def config_parity(toml: Mapping[str, Any], seeded: Mapping[str, Any]) -> dict[str, Any]:
    """Every PARITY_KEYS value /ask would read (km.config when seeded) equals km.toml's."""
    from km.common.config import cfg_value

    rows: dict[str, Any] = {}
    for key in PARITY_KEYS:
        t = cfg_value(dict(toml), key, None)
        equal = key not in seeded or json.dumps(t) == json.dumps(seeded[key])
        rows[key] = {"km_toml": t, "km_config": seeded.get(key, "<not seeded>"), "equal": equal}
    return {"all_equal": all(r["equal"] for r in rows.values()), "keys": rows}


ANSWER_SIDE_REDESIGN_KEYS = frozenset({"coverage_line"})

#: The ``[retrieval.redesign]`` keys of TODAY's pool (session 146 lane CAPFIX, owner R-146-9 path P2): the nine keys the
#: committed km.toml carries besides ``coverage_line`` at main 13a660889 (R-114-4 the LLM keyword leg and its levers,
#: R-114-7 the keyword translation, R-133-3 its budget, R-137-12 the proximity window, R-142-23 fa, session 115 the
#: union_quotas pool, R-136-54 claim_table_mode off, R-136-99 tier 3). Pinned BY NAME only: their VALUES are read as
#: configured and stamped (:func:`redesign_stamp`). A key outside this set (a selection_mode, a pool quota, the kg arm, a
#: new lever) is a different pool and refuses until this set is changed by a reviewed commit.
TODAY_POOL_REDESIGN_KEYS: frozenset[str] = frozenset(
    {
        "claim_table_mode",
        "keyword_languages",
        "keyword_llm_budget_ms",
        "keyword_llm_top_k",
        "keyword_llm_translate",
        "keyword_mode",
        "keyword_proximity_window",
        "pool_mode",
        "tier3_mode",
    }
)
POOL_TODAY = "today"
POOL_S113 = "s113"
POOL_MODES: tuple[str, ...] = (POOL_TODAY, POOL_S113)


def _admitted_redesign_keys(pool: str) -> frozenset[str]:
    if pool == POOL_TODAY:
        return ANSWER_SIDE_REDESIGN_KEYS | TODAY_POOL_REDESIGN_KEYS
    if pool == POOL_S113:
        return ANSWER_SIDE_REDESIGN_KEYS
    raise ValueError(f"unknown pool mode {pool!r} — one of {POOL_MODES!r}")


def redesign_table(toml: Mapping[str, Any]) -> dict[str, Any]:
    """km.toml's whole ``[retrieval.redesign]`` table (every key, ``coverage_line`` included), keys sorted."""
    from km.common.config import cfg_value

    table = cfg_value(dict(toml), "retrieval.redesign", {}) or {}
    return {k: table[k] for k in sorted(table)}


def redesign_refusal(toml: Mapping[str, Any], *, pool: str) -> str | None:
    """The reading is conditional on the pool the capture reads, so the caller NAMES it (no default).

    ``pool="s113"`` (``--s113-pool``): the session-113 rule — any ``[retrieval.redesign]`` key refuses except the
    ANSWER-SIDE keys in :data:`ANSWER_SIDE_REDESIGN_KEYS` (the R-110-12 coverage line, ON since session 112), which append
    text after every post-check and never touch the pool, the rerank scores or the selection this capture reads.
    ``pool="today"``: today's pool as configured — the answer-side keys and :data:`TODAY_POOL_REDESIGN_KEYS` (pinned by
    name) are admitted, any other key refuses. An unknown pool mode raises ``ValueError``."""
    admitted = _admitted_redesign_keys(pool)
    red = sorted(k for k in redesign_table(toml) if k not in admitted)
    if not red:
        return None
    if pool == POOL_S113:
        return (
            f"km.toml carries [retrieval.redesign] keys {red!r} — --s113-pool reads the session-113 pool only "
            "(no redesign key but coverage_line)"
        )
    return (
        f"km.toml carries [retrieval.redesign] keys {red!r} outside the pinned list of today's pool "
        "(TODAY_POOL_REDESIGN_KEYS) — a new lever is a new pool: change the list by a reviewed commit"
    )


def redesign_stamp(toml: Mapping[str, Any], *, pool: str) -> dict[str, Any]:
    """What pool the capture read: the mode, every ``[retrieval.redesign]`` key and value as read (a refused key too),
    the keys the mode admits, and the sha256 of the table's canonical JSON (sorted keys, compact, UTF-8)."""
    admitted = _admitted_redesign_keys(pool)
    table = redesign_table(toml)
    canon = json.dumps(
        table, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return {
        "pool": pool,
        "redesign": table,
        "admitted_keys": sorted(admitted),
        "redesign_sha256": hashlib.sha256(canon.encode("utf-8")).hexdigest(),
    }


def row_stamp(stamp: Mapping[str, Any]) -> dict[str, str]:
    """The per-row form of :func:`redesign_stamp`: the pool mode and the table's sha256."""
    return {"pool": str(stamp["pool"]), "redesign_sha256": str(stamp["redesign_sha256"])}


def keyword_record(rec: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The LLM keyword leg's fall-open for one item (EVAL.16: excluded on the RECORDED flag): ``fallback`` (None = the leg
    ran; else its code: a type name, ``Timeout``, ``Unparseable``, ``StatementTimeout`` or ``empty``),
    ``translate_failure`` and ``n_keywords``. Codes and counts only — never the terms, the statement or a prompt. None when
    the leg did not run (``keyword_mode`` absent)."""
    if rec is None:
        return None
    return {
        "fallback": rec.get("fallback"),
        "translate_failure": rec.get("translate_failure"),
        "n_keywords": rec.get("n_keywords"),
    }


def keyword_fallback_counts(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Over the CAPTURED rows (those with a pool): how many ran without the leg, and the fallback / translate-failure
    codes (``none`` = no fallback / no failure)."""
    captured = [r for r in rows if "pool" in r]
    ran = [r["keyword_llm"] for r in captured if r.get("keyword_llm") is not None]
    return {
        "captured": len(captured),
        "leg_not_run": len(captured) - len(ran),
        "fallback": dict(Counter(str(k.get("fallback") or "none") for k in ran)),
        "translate_failure": dict(Counter(str(k.get("translate_failure") or "none") for k in ran)),
    }


def identity_refusal(stamp: Mapping[str, Any] | None, toml: Mapping[str, Any]) -> str | None:
    """g4: the result was scored by Qwen3 with the km.toml Qwen3 row's tau and query mode ``original``."""
    from km.common.rerank_profiles import rerank_settings

    if not stamp:
        return "no rerank_model stamp on the result (empty pool?)"
    root = stamp.get("model_root")
    if root != QWEN3_ROOT:
        return f"km-rerank root {root!r} != {QWEN3_ROOT!r} (the width assumes one rerank slot per question)"
    want = rerank_settings(dict(toml), QWEN3_ROOT)
    if stamp.get("tau") != want.tau:
        return f"stamped tau {stamp.get('tau')!r} != km.toml Qwen3 tau {want.tau!r}"
    if stamp.get("query_mode") != want.query_mode or want.query_mode != "original":
        return f"query_mode {stamp.get('query_mode')!r} (km.toml {want.query_mode!r}) — one slot per question needs 'original'"
    return None


def census_refusal(
    before: Mapping[str, Any], after: Mapping[str, Any], new_audit_actions: Mapping[str, int]
) -> str | None:
    """g3: the tables the point path could write did not move; audit rows written meanwhile are all FOREIGN."""
    for key in ("degradations_max_id", "retrieval_traces_max_ts"):
        if before.get(key) != after.get(key):
            return f"census {key} moved {before.get(key)!r} -> {after.get(key)!r}"
    ours = sorted(a for a in new_audit_actions if a not in FOREIGN_AUDIT_ACTIONS)
    if ours:
        return f"new km.audit_log actions outside the foreign-writer set: {ours!r}"
    return None


def load_pack_items(pack_dirs: Sequence[str | Path]) -> list[tuple[str, Any]]:
    """``[(pack name, SurgeItem)]`` read with the pack's own model — NOT ``load_surge_pack`` (its offset check refuses
    both packs on today's corpus; the readings re-anchor instead, PLAN P2)."""
    from surge.citecheck import read_jsonl
    from surge.models import SurgeItem

    out: list[tuple[str, Any]] = []
    for d in pack_dirs:
        name = Path(d).name
        for row in read_jsonl(Path(d) / "items.jsonl"):
            out.append((name, SurgeItem.model_validate(row)))
    return out


def visual_chunk_map(
    spans: Iterable[tuple[str, int, str, str | None, str, str | None]],
    visual_texts_by_doc: Mapping[str, Sequence[str]],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """``spans`` = (item_id, evidence_index, doc_sha256, old chunk_id, quote, recorded chunk_text_sha256).

    The rungs follow the re-anchor tool's own ladder (sha THEN substring, Fable r2-3): (1) a visual chunk on the same
    document whose ``sha256_text`` equals the RECORDED sha maps (``unique_by_sha`` — byte-identical copies are one text,
    and the tool will read it ``exact``); (2) else a quote occurring in exactly one visual chunk maps (``unique``); more
    than one -> ``ambiguous``; none -> ``quote_absent``; no visual chunk on the document -> ``document_absent``. These
    are the MAP's states; a span absent from the map reads ``unanchored`` in the tool (Fable r2-6).

    Returns ({old chunk_id: today's text}, per-span rows {item_id, evidence_index, state, hits}). A chunk_id seen twice
    with two different mapped texts is withdrawn and both spans read ``ambiguous``."""
    from surge.citecheck import sha256_text

    rows: list[dict[str, Any]] = []
    mapping: dict[str, str] = {}
    clash: set[str] = set()
    for item_id, idx, sha, chunk_id, quote, recorded in spans:
        texts = visual_texts_by_doc.get(sha)
        if not texts:
            rows.append(
                {"item_id": item_id, "evidence_index": idx, "state": "document_absent", "hits": 0}
            )
            continue
        hits = [t for t in texts if quote and quote in t]
        by_sha = [t for t in texts if recorded and sha256_text(t) == recorded]
        if by_sha and chunk_id:
            if chunk_id in mapping and mapping[chunk_id] != by_sha[0]:
                clash.add(chunk_id)
            mapping[chunk_id] = by_sha[0]
            state = "unique_by_sha"
        elif len(hits) == 1 and chunk_id:
            if chunk_id in mapping and mapping[chunk_id] != hits[0]:
                clash.add(chunk_id)
            mapping[chunk_id] = hits[0]
            state = "unique"
        elif len(hits) > 1:
            state = "ambiguous"
        elif len(hits) == 1:
            state = "no_chunk_id"
        else:
            state = "quote_absent"
        rows.append(
            {
                "item_id": item_id,
                "evidence_index": idx,
                "state": state,
                "hits": len(hits),
                "chunk_id": chunk_id,
            }
        )
    for cid in clash:
        mapping.pop(cid, None)
    for r in rows:
        if r.get("chunk_id") in clash:
            r["state"] = "ambiguous"
    for r in rows:
        r.pop("chunk_id", None)
    return mapping, rows


def candidate_rows(
    reranked: Sequence[Any], meta: Mapping[Any, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Every pool candidate in reranked order: chunk_id, score, and its identity (no text)."""
    out: list[dict[str, Any]] = []
    for r in reranked:
        m = meta.get(r.chunk_id)
        if m is None:
            raise CaptureRefused(f"pool candidate {r.chunk_id} has no chunk row")
        out.append(
            {
                "chunk_id": str(r.chunk_id),
                "score": float(r.rerank_score),
                "sha256": m["sha256"],
                "char_start": m["char_start"],
                "char_end": m["char_end"],
                "kind": m["kind"],
                "text_sha256": m["text_sha256"],
            }
        )
    return out


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------------------------------------- live wiring


def read_only_engine(dsn: str, pool_size: int = 5, max_overflow: int = 10):
    """g1: an engine whose EVERY transaction is read-only on the server, with a 30 s statement timeout."""
    from sqlalchemy import create_engine

    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=30000"},
    )


def assert_session(engine, expect_db: str) -> dict[str, str]:
    from sqlalchemy import text

    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT current_database() AS db, current_setting('transaction_read_only') AS ro")
        ).one()
        conn.rollback()
    if row.ro != "on":
        raise CaptureRefused(f"transaction not read-only: {row.ro!r}")
    if row.db != expect_db:
        raise CaptureRefused(f"current_database() {row.db!r} != --expect-db {expect_db!r}")
    return {"db": row.db, "transaction_read_only": row.ro}


def read_census(engine) -> dict[str, Any]:
    """Index-backed maxima (OI-201): degradations/audit_log by PK, retrieval_traces by its ts index."""
    from sqlalchemy import text

    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT (SELECT max(id) FROM km.degradations) AS max_deg, (SELECT max(id) FROM km.audit_log) AS max_audit,"
                " (SELECT max(ts) FROM km.retrieval_traces) AS max_trace_ts"
            )
        ).one()
        conn.rollback()
    return {
        "degradations_max_id": row.max_deg,
        "audit_log_max_id": row.max_audit,
        "retrieval_traces_max_ts": str(row.max_trace_ts),
    }


def new_audit_actions(engine, after_id: int | None, upto_id: int | None) -> dict[str, int]:
    from sqlalchemy import text

    if after_id is None or upto_id is None or upto_id <= after_id:
        return {}
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT action, count(*) AS n FROM km.audit_log WHERE id > :a AND id <= :b GROUP BY action"
            ),
            {"a": after_id, "b": upto_id},
        ).all()
        conn.rollback()
    return {r.action: int(r.n) for r in rows}


def seeded_config(engine) -> dict[str, Any]:
    from sqlalchemy import bindparam, text

    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT key, value FROM km.config WHERE key IN :k").bindparams(
                bindparam("k", expanding=True)
            ),
            {"k": list(PARITY_KEYS)},
        ).all()
        conn.rollback()
    return {r[0]: r[1] for r in rows}


def chunk_meta(engine, chunk_ids: list[Any]) -> dict[Any, dict[str, Any]]:
    """PK-bounded identity read of the pool (no vector column, no text returned — only its sha256)."""
    from sqlalchemy import text

    if not chunk_ids:
        return {}
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.chunk_id, d.sha256, c.char_start, c.char_end, c.kind::text AS kind,"
                " encode(sha256(convert_to(c.text, 'UTF8')), 'hex') AS text_sha256"
                " FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id WHERE c.chunk_id = ANY(:ids)"
            ),
            {"ids": chunk_ids},
        ).all()
        conn.rollback()
    return {
        r.chunk_id: {
            "sha256": r.sha256,
            "char_start": r.char_start,
            "char_end": r.char_end,
            "kind": r.kind,
            "text_sha256": r.text_sha256,
        }
        for r in rows
    }


def _no_cache_llm():
    from km.common.llm import LLMClient
    from km.evalx.adapters_live_claims import _NoCacheLLM

    llm = _NoCacheLLM(LLMClient())
    if type(llm).__name__ != "_NoCacheLLM":
        raise CaptureRefused("refusing to call the gateway without cache busting (OI-57)")
    return llm


def cmd_chunk_map(args: argparse.Namespace) -> int:
    from sqlalchemy import text

    for p in (args.out,):
        guard = text_path_refusal(p, "chunk-map --out")
        if guard:
            raise CaptureRefused(guard)
    wg = WriteGuard().install()
    engine = read_only_engine(os.environ["KM_DATABASE_URL"])
    session = assert_session(engine, args.expect_db)
    spans = [
        (it.id, n, ev.doc_sha256, ev.chunk_id, ev.quote, ev.chunk_text_sha256)
        for _pack, it in load_pack_items(args.pack)
        for n, ev in enumerate(it.evidence)
        if ev.frame == "chunk"
    ]
    docs = sorted({s[2] for s in spans})
    by_doc: dict[str, list[str]] = {}
    with engine.connect() as conn:
        for row in conn.execute(
            text(
                "SELECT d.sha256, c.text FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id"
                " WHERE d.sha256 = ANY(:s) AND c.kind = 'visual'"
            ),
            {"s": docs},
        ):
            by_doc.setdefault(row.sha256, []).append(row.text)
        conn.rollback()
    mapping, rows = visual_chunk_map(spans, by_doc)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(mapping, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8"
    )
    report = {
        "session": session,
        "visual_spans": len(spans),
        "documents": len(docs),
        "visual_chunks_scanned": sum(len(v) for v in by_doc.values()),
        "states": dict(Counter(r["state"] for r in rows)),
        "map_entries": len(mapping),
        "spans": rows,
        "map_sha256_local_only": _sha(args.out),
        "write_guard_refused": wg.refused,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {"visual_spans": len(spans), "states": report["states"], "map_entries": len(mapping)}
        )
    )
    return 5 if wg.refused else 0


def cmd_capture(args: argparse.Namespace) -> int:  # noqa: PLR0915 - one driver, one place
    from km.common.config import ConfigError, load_config
    from km.evalx.adapters_live_retrieval import (
        _warm_langdetect,
        fanout_pool_capacity,
        resolve_fanout_width,
    )
    from km.retrieval.hybrid import run_point_path

    for p, what in ((args.out, "capture --out"),):
        guard = text_path_refusal(p, what)
        if guard:
            raise CaptureRefused(guard)
    wg = WriteGuard().install()
    toml = load_config().toml
    pool_stamp = redesign_stamp(toml, pool=args.pool)
    code = code_identity()
    print(
        f"cal_capture: pool={pool_stamp['pool']} redesign_sha256={pool_stamp['redesign_sha256']} "
        f"[retrieval.redesign]={json.dumps(pool_stamp['redesign'], sort_keys=True, default=str)} "
        f"code={json.dumps(code, sort_keys=True)}",
        file=sys.stderr,
        flush=True,
    )
    refusal = redesign_refusal(toml, pool=args.pool)
    if refusal:
        # CAPFIX: the refusal record names the pool and the whole table, like the parity refusal below
        write_refusal_report(
            args.report, {"refused": refusal, "pool_config": pool_stamp, "code": code}
        )
        raise CaptureRefused(refusal)
    try:
        aliases = fanout_aliases(toml)
        k, caps, mode = resolve_fanout_width(aliases, dict(toml), args.fanout_k)
    except (
        ValueError,
        ConfigError,
    ) as exc:  # FanoutWidthError / FanoutNoCapError / a refused keyword plan
        raise CaptureRefused(str(exc)) from exc
    engine = read_only_engine(os.environ["KM_DATABASE_URL"], pool_size=k + 2, max_overflow=4)
    pool_capacity = fanout_pool_capacity(engine)
    if pool_capacity is None or pool_capacity < k + 2:
        raise CaptureRefused(f"engine pool {pool_capacity} < k + 2 = {k + 2}")
    session = assert_session(engine, args.expect_db)
    parity = config_parity(toml, seeded_config(engine))
    dtv = parity["keys"]["retrieval.dense_top_k_visual"]
    print(
        f"cal_capture: config read from {config_toml_path()} — dense_top_k_visual km_toml={dtv['km_toml']!r} "
        f"km_config={dtv['km_config']!r}",
        file=sys.stderr,
        flush=True,
    )
    if not parity["all_equal"]:
        # Fable r2-1: the eleven knobs are recorded UNCONDITIONALLY — a refusal writes them too.
        # Fable r3-2: a refusal writes <report>.refused.json — it never overwrites an existing capture report.
        write_refusal_report(
            args.report,
            {
                "refused": "km.config / km.toml diverge",
                "config_parity": parity,
                "session": session,
                "pool_config": pool_stamp,
                "code": code,
            },
        )
        raise CaptureRefused(
            f"km.config / km.toml diverge: {json.dumps(parity['keys'], default=str)}"
        )
    items = load_pack_items(args.pack)
    if args.items:
        wanted = set(args.items)
        items = [(p, it) for p, it in items if it.id in wanted]
        missing = wanted - {it.id for _p, it in items}
        if missing:
            raise CaptureRefused(f"--items not in the packs: {sorted(missing)}")
    if args.limit is not None:
        items = items[: args.limit]
    llm = _no_cache_llm()
    _warm_langdetect()
    census_before = read_census(engine)
    lock, infl = threading.Lock(), {"now": 0, "peak": 0}
    identity_errors: list[str] = []
    print(
        f"cal_capture: fan-out k={k} caps={json.dumps(caps)} dispatcher_mode={mode} pool_capacity={pool_capacity} "
        f"items={len(items)} cache_busting=_NoCacheLLM",
        file=sys.stderr,
        flush=True,
    )

    rstamp = row_stamp(pool_stamp)

    def one(pair: tuple[str, Any]) -> dict[str, Any]:
        pack, it = pair
        row: dict[str, Any] = {
            "id": it.id,
            "pack": pack,
            "language": it.language,
            "answerable": it.answerable,
            "unanswerable_kind": it.unanswerable_kind,
            "multi_doc": it.multi_doc,
            "visual": it.visual,
            "redesign_stamp": dict(rstamp),
        }
        if identity_errors:
            row["error"] = "skipped: identity refusal earlier in the run"
            return row
        with lock:
            infl["now"] += 1
            infl["peak"] = max(infl["peak"], infl["now"])
        try:
            t0 = time.perf_counter()
            res = run_point_path(engine, toml, llm, it.question)
            row["wall_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        except Exception as exc:  # noqa: BLE001 - recorded per item, never retried silently
            row["error"] = type(exc).__name__
            return row
        finally:
            with lock:
                infl["now"] -= 1
        stamp = res.rerank_model or {}
        bad = identity_refusal(stamp, toml) if res.reranked else None
        if bad:
            with lock:
                identity_errors.append(f"{it.id}: {bad}")
            row["error"] = "identity"
            return row
        meta = chunk_meta(engine, [r.chunk_id for r in res.reranked])
        row.update(
            {
                "query_language": res.query_language,
                "tau": res.tau,
                "identity": {
                    x: stamp.get(x) for x in ("model_root", "template_sha256", "tau", "query_mode")
                },
                "truncated": len(stamp.get("truncated") or []),
                "fused_size": len(res.fused),
                "selected": len(res.selected),
                "timings_ms": {a: round(b, 1) for a, b in res.timings_ms.items()},
                "keyword_llm": keyword_record(res.keyword_llm),
                "pool": candidate_rows(res.reranked, meta),
            }
        )
        return row

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=k) as ex:
        rows = list(ex.map(one, items))
    seconds = round(time.time() - t0, 1)
    census_after = read_census(engine)
    audit_new = new_audit_actions(
        engine, census_before["audit_log_max_id"], census_after["audit_log_max_id"]
    )
    census_bad = census_refusal(census_before, census_after, audit_new)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8"
    )
    errors = {r["id"]: r["error"] for r in rows if "error" in r}
    report = {
        "session": session,
        "fanout": {
            "k": k,
            "aliases": aliases,
            "caps": caps,
            "dispatcher_mode": mode,
            "peak_in_flight": infl["peak"],
            "requested": args.fanout_k,
        },
        "pool_capacity": pool_capacity,
        "cache_busting": "_NoCacheLLM asserted",
        "config_parity_all_equal": parity["all_equal"],
        "config_parity": parity,
        "config_toml_path": str(config_toml_path()),
        "pool_config": pool_stamp,
        "code": code,
        "keyword_llm": keyword_fallback_counts(rows),
        "items": len(rows),
        "captured": sum(1 for r in rows if "pool" in r),
        "errors": errors,
        "identity_errors": identity_errors,
        "rerank_roots": sorted({str(r["identity"]["model_root"]) for r in rows if "identity" in r}),
        "pool_sizes": dict(Counter(len(r["pool"]) for r in rows if "pool" in r)),
        "write_guard_refused": wg.refused,
        "census_before": census_before,
        "census_after": census_after,
        "census_new_audit_actions": audit_new,
        "census_refusal": census_bad,
        "seconds": seconds,
        "out_sha256_local_only": _sha(args.out),
        "inputs_sha256": {f"{p}/items.jsonl": _sha(Path(p) / "items.jsonl") for p in args.pack},
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "items": len(rows),
                "captured": report["captured"],
                "errors": len(errors),
                "peak": infl["peak"],
            }
        )
    )
    if wg.refused or census_bad:
        return 5
    if identity_errors:
        return 6
    if errors and not args.allow_errors:
        return 4
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("chunk-map")
    m.add_argument(
        "--pack",
        action="append",
        default=None,
        help="pack dir (repeatable); default both surge packs",
    )
    m.add_argument(
        "--out", type=Path, required=True, help="the {chunk_id: text} map (TEXT: under local-only/)"
    )
    m.add_argument("--report", type=Path, required=True)
    m.add_argument("--expect-db", default="km")
    c = sub.add_parser("capture")
    c.add_argument("--pack", action="append", default=None)
    c.add_argument(
        "--out",
        type=Path,
        required=True,
        help="capture JSONL (chunk identities: under local-only/)",
    )
    c.add_argument("--report", type=Path, required=True)
    c.add_argument("--fanout-k", type=int, default=None)
    c.add_argument("--expect-db", default="km")
    c.add_argument(
        "--items", nargs="*", default=None, help="restrict to these item ids (the rehearsal)"
    )
    c.add_argument("--limit", type=int, default=None)
    c.add_argument("--allow-errors", action="store_true")
    c.add_argument(
        "--s113-pool",
        dest="pool",
        action="store_const",
        const=POOL_S113,
        default=POOL_TODAY,
        help="the session-113 rule: refuse every [retrieval.redesign] key but coverage_line (default: today's pool, "
        "the pinned TODAY_POOL_REDESIGN_KEYS admitted and every key stamped)",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.pack:
        args.pack = list(PACKS)
    try:
        return cmd_chunk_map(args) if args.cmd == "chunk-map" else cmd_capture(args)
    except CaptureRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    finally:
        WriteGuard.uninstall_all()  # RV-CAPFIX m6: no class-level listener outlives the subcommand


if __name__ == "__main__":
    raise SystemExit(main())
