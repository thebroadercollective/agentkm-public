"""The report-only /ask recorders (DESIGN r1 §5, review Q6): route_fallback, query_lang, subfloor_rel, cite_precheck.

They ride transactions /ask ALREADY commits — no added commit, no added connection checkout, no thread:

* :func:`record_trace_sites` inside ``persist_trace``'s transaction (route_fallback, query_lang, subfloor_rel are
  known by then: the router's path, the query language and the rerank pool with the cutoff tau are on the trace
  record);
* :func:`record_answer_sites` inside ``persist_answer``'s transaction (cite_precheck: the delivered citations).

Their d3 input is RE-DERIVED at drain from the trace / answer rows and km.chunks (DESIGN §4: the sub-floor
passages are ``stages.rerank`` entries whose score is below ``stages.cutoff.tau``). Every row carries only hashes
and store ids; nothing here reads or writes text beyond what the trace and answer rows already hold.

Lever off, personal plane: each function returns at its first lines without touching ``conn``. Never raises.
Drops are counted per process and flushed as one throttled event row on its own short transaction
(:func:`flush`, review r1 B3).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from km.decide import hooks as H
from km.decide import sites as S

log = logging.getLogger(__name__)

TRACE_SITES: tuple[str, ...] = ("route_fallback", "query_lang", "subfloor_rel")
ANSWER_SITES: tuple[str, ...] = ("cite_precheck",)


def _toml(cfg: Any) -> Mapping[str, Any] | None:
    toml = getattr(cfg, "toml", cfg)
    return toml if isinstance(toml, Mapping) else None


def _on(cfg: Any, wanted: Sequence[str]) -> dict[str, S.SiteLever]:
    on = H.active_sites(_toml(cfg), wanted)
    if not on:
        return {}
    from km.common.db import current_plane

    return on if current_plane() == "corpus" else {}


def _stamp(site: str) -> tuple[str, str]:
    return S.question_stamp(site)


def _write(conn: Any, levers: S.RecordLevers, by_site: dict[str, list[H.Row]]) -> None:
    """The site batches of ONE /ask transaction. Code review m4 (b): after a batch FAILS (a lock or statement timeout,
    a missing table) the transaction's remaining batches are skipped and counted, so the worst delay a recorder adds
    to one /ask transaction is ONE bounded failure (statement_timeout), never one per site."""
    failed = False
    for site, rows in by_site.items():
        lever = levers.sites.get(site)
        if lever is None or not rows:
            continue
        if failed:
            H.count_process(site, "enqueue_failed", len(rows))
            continue
        res = H.write_site_batch(conn, site, rows, levers, lever)
        H.count_process(site, "refused_full", res.refused_full)
        H.count_process(site, "enqueue_failed", res.enqueue_failed)
        failed = res.enqueue_failed > 0


def _capped(levers: S.RecordLevers, site: str, rows: list[H.Row], cap: int) -> list[H.Row]:
    if len(rows) <= cap:
        return rows
    H.count_process(site, "capped", len(rows) - cap)
    return sorted(rows, key=lambda r: S.unit_hash(levers.seed, "cap", r.subject_key))[:cap]


def trace_rows(cfg: Any, trace_id: Any, rec: Any) -> dict[str, list[H.Row]]:
    """The rows :func:`record_trace_sites` writes (pure: no statement). Empty with every lever off."""
    on = _on(cfg, TRACE_SITES)
    if not on:
        return {}
    levers = S.levers(_toml(cfg))
    query = str(getattr(rec, "query", "") or "")
    qsha = S.sha256_hex(query)
    router = getattr(rec, "router", None) or {}
    stages = getattr(rec, "stages", None) or {}
    out: dict[str, list[H.Row]] = {}
    for site, lever in on.items():
        if not S.in_sample(levers.seed, site, qsha, lever.share):
            # code review m4 (a): sampling is the design, not a drop — never counted into the drop notice
            continue
        qid, qs = _stamp(site)
        base_ids = {"trace_id": str(trace_id)}
        if site == "route_fallback":
            path = str(router.get("path") or "")
            if path not in ("point", "llm"):
                continue  # the deterministic router matched: no fallback decision was taken
            mode = str(router.get("mode") or "")
            prod = (
                f"llm:{'synthesis' if 'synthesis' in mode else 'point'}"
                if path == "llm"
                else "point"
            )
            out[site] = [
                H.Row(
                    site=site,
                    subject_key=S.subject_key(site, qsha),
                    doc_sha256=None,
                    question_id=qid,
                    question_sha256=qs,
                    option_count=None,
                    state_sha256=S.sha256_hex(S.canonical_json([query])),
                    production_outcome=prod,
                    subject_ids=base_ids,
                )
            ]
        elif site == "query_lang":
            out[site] = [
                H.Row(
                    site=site,
                    subject_key=S.subject_key(site, qsha),
                    doc_sha256=None,
                    question_id=qid,
                    question_sha256=qs,
                    option_count=len(S.QUERY_LANG_OPTIONS),
                    state_sha256=S.sha256_hex(S.canonical_json([query])),
                    production_outcome=f"lang:{getattr(rec, 'query_language', '') or ''}",
                    subject_ids=base_ids,
                )
            ]
        elif site == "subfloor_rel":
            tau = (stages.get("cutoff") or {}).get("tau")
            if tau is None:
                continue
            rows: list[H.Row] = []
            for pos, entry in enumerate(stages.get("rerank") or []):
                score = entry.get("score")
                if score is None or float(score) >= float(tau):
                    continue
                chunk_id = str(entry.get("chunk_id"))
                rows.append(
                    H.Row(
                        site=site,
                        subject_key=S.subject_key(site, qsha, chunk_id),
                        doc_sha256=None,
                        question_id=qid,
                        question_sha256=qs,
                        option_count=None,
                        state_sha256=S.sha256_hex(S.canonical_json([query, chunk_id])),
                        production_outcome="dropped",
                        subject_ids={**base_ids, "position": pos, "chunk_id": chunk_id},
                    )
                )
            if rows:
                out[site] = _capped(levers, site, rows, lever.max_per_ask)
    return out


def record_trace_sites(conn: Any, cfg: Any, trace_id: Any, rec: Any) -> None:
    """Inside ``persist_trace``'s transaction (ask.py), after the trace INSERT. Never raises."""
    try:
        by_site = trace_rows(cfg, trace_id, rec)
        if by_site:
            _write(conn, S.levers(_toml(cfg)), by_site)
    except Exception as exc:  # noqa: BLE001 — a recorder never fails /ask
        log.warning("decide recorder: trace sites skipped (swallowed): %s", type(exc).__name__)


def answer_rows(
    cfg: Any, trace_id: Any, answer_id: Any, markdown: str, citations: Sequence[Mapping[str, Any]]
) -> dict[str, list[H.Row]]:
    """The rows :func:`record_answer_sites` writes (pure). Empty with every lever off."""
    on = _on(cfg, ANSWER_SITES)
    lever = on.get("cite_precheck")
    if lever is None:
        return {}
    levers = S.levers(_toml(cfg))
    msha = S.sha256_hex(markdown or "")
    if not S.in_sample(levers.seed, "cite_precheck", msha, lever.share):
        # code review m4 (a): sampled out is not a drop
        return {}
    qid, qs = _stamp("cite_precheck")
    rows: list[H.Row] = []
    for cite in citations:
        cite_id = cite.get("cite_id")
        ref_id = cite.get("ref_id") or cite.get("chunk_id")
        if cite_id is None or ref_id is None or cite.get("kind") not in (None, "chunk"):
            continue
        rows.append(
            H.Row(
                site="cite_precheck",
                subject_key=S.subject_key("cite_precheck", msha, cite_id),
                doc_sha256=None,
                question_id=qid,
                question_sha256=qs,
                option_count=None,
                state_sha256=S.sha256_hex(S.canonical_json([msha, str(cite_id), str(ref_id)])),
                production_outcome="unverified",
                subject_ids={
                    "trace_id": str(trace_id),
                    "answer_id": str(answer_id),
                    "cite_id": cite_id,
                    "chunk_id": str(ref_id),
                },
            )
        )
    return (
        {"cite_precheck": _capped(levers, "cite_precheck", rows, lever.max_per_ask)} if rows else {}
    )


def record_answer_sites(
    conn: Any,
    cfg: Any,
    trace_id: Any,
    answer_id: Any,
    markdown: str,
    citations: Sequence[Mapping[str, Any]],
) -> None:
    """Inside ``persist_answer``'s transaction (ask.py), after the answer INSERT. Never raises."""
    try:
        by_site = answer_rows(cfg, trace_id, answer_id, markdown, citations)
        if by_site:
            _write(conn, S.levers(_toml(cfg)), by_site)
    except Exception as exc:  # noqa: BLE001
        log.warning("decide recorder: answer sites skipped (swallowed): %s", type(exc).__name__)


def flush(engine: Any = None) -> None:
    """Flush accumulated drop counts (own short transaction, throttled). A no-op with nothing counted."""
    H.flush_process_counts(engine=engine)


def answer_sites_on(cfg: Any) -> bool:
    """True when the cite_precheck recorder is on (config only) — the guard ask.py reads before building payloads."""
    return bool(_on(cfg, ANSWER_SITES))
