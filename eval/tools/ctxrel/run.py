"""Requests, the seeded judging order, deterministic shards and resume (construct (1)).

* :func:`build_requests` — one request per (template, distinct view): the same (question, passage) pair in two arms is
  ONE request.
* :func:`judging_order` — a seeded shuffle keyed by (seed, namespace, template, view id): the order a judge sees the
  views in carries nothing about rank, query or arm, and differs per replicate ("order shuffled per repeat").
* :func:`shard_index` — a request's shard is a pure function of its template and view id (never of the list's length
  or order), so N processes given ``shard=(i, N)`` partition the work with no coordination and a re-run of one shard
  touches only that shard.
* :func:`run_judging` — skips every request the store already holds an ``ok`` row for (resume), judges the rest in
  batches (the judge fans a batch out), writes each batch before the next starts, and reads the judge's
  engine-reported identity at the start and after every batch: on a change it VOIDS every key this run wrote and stops
  (:class:`JudgeIdentityChanged`). It also PAUSES (:class:`JudgeFailing`) when the judge is failing: a batch of at
  least ``min_attempts`` judgements, or the run so far, with more than ``max_failed_share`` failed closed. A failed
  judgement can be a dead engine, a wrong keyword or a budget too small for a thinking judge — none is a reason to
  write a whole namespace of failed rows. The rows written stay as a record; resume retries every failed row, so a
  pause costs nothing (a timeout is a dead engine or a wrong value, never a fault of the item: CLAUDE.md rule 13).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ctxrel.judge import GradeRequest, Judge
from ctxrel.store import JudgementStore, judgement_key
from ctxrel.templates import Template, render
from ctxrel.view import ChunkView


class JudgeIdentityChanged(RuntimeError):
    """The judge's engine-reported identity changed during a leg: the leg's judgements are void."""


class JudgeFailing(RuntimeError):
    """Too large a share of judgements failed closed: the run is paused (rows stay; resume retries the failed)."""


#: the stop gate's bar: more than this share of at least ``MIN_ATTEMPTS`` judgements failed closed
MAX_FAILED_SHARE = 0.20
MIN_ATTEMPTS = 20


@dataclass(frozen=True)
class RunReport:
    judge_id: str
    namespace: str
    requested: int  # distinct requests offered
    in_shard: int  # of those, the ones in this run's shard
    cached: int  # already ok in the store
    judged: int  # judgements attempted by this run
    failed: int  # of those, the ones that failed closed


def build_requests(views: Iterable[ChunkView], templates: Sequence[Template]) -> list[GradeRequest]:
    seen: set[str] = set()
    out: list[GradeRequest] = []
    for v in views:
        if v.view_id in seen:
            continue
        seen.add(v.view_id)
        for t in templates:
            out.append(GradeRequest(v.view_id, t.template_id, t.sha, tuple(render(t, v))))
    return out


def _h(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def judging_order(
    requests: Sequence[GradeRequest], *, seed: int, namespace: str
) -> list[GradeRequest]:
    return sorted(requests, key=lambda r: _h("order", seed, namespace, r.template_sha, r.view_id))


def shard_index(request: GradeRequest, n_shards: int) -> int:
    if n_shards < 1:
        raise ValueError("n_shards must be >= 1")
    return int(_h("shard", request.template_sha, request.view_id)[:12], 16) % n_shards


def run_judging(
    judge: Judge,
    store: JudgementStore,
    requests: Sequence[GradeRequest],
    *,
    namespace: str,
    seed: int,
    shard: tuple[int, int] | None = None,
    batch: int = 64,
    max_failed_share: float = MAX_FAILED_SHARE,
    min_attempts: int = MIN_ATTEMPTS,
) -> RunReport:
    if batch < 1:
        raise ValueError("batch must be >= 1")
    if not 0.0 < max_failed_share <= 1.0 or min_attempts < 1:
        raise ValueError("max_failed_share must be in (0, 1] and min_attempts >= 1")
    judge_id = judge.identity()
    if not judge_id:
        raise ValueError(
            "the judge reports no engine identity — refused (an alias is never its own identity)"
        )
    mine = [r for r in requests if shard is None or shard_index(r, shard[1]) == shard[0]]
    order = judging_order(mine, seed=seed, namespace=namespace)

    def key_of(r: GradeRequest) -> str:
        return judgement_key(namespace, judge_id, r.template_sha, r.view_id)

    todo = [r for r in order if not store.done(key_of(r))]
    written: list[str] = []
    failed = 0
    for i in range(0, len(todo), batch):
        part = todo[i : i + batch]
        results = judge.grade(part)
        if len(results) != len(part):
            raise RuntimeError("the judge returned a different number of results than requests")
        rows = []
        batch_failed = 0
        for req, res in zip(part, results, strict=True):
            if (res.view_id, res.template_id) != (req.view_id, req.template_id):
                raise RuntimeError("the judge returned results out of request order")
            batch_failed += 0 if res.ok else 1
            rows.append(
                {
                    "key": key_of(req),
                    "namespace": namespace,
                    "judge_id": judge_id,
                    "template_id": req.template_id,
                    "template_sha": req.template_sha,
                    "view_id": req.view_id,
                    "ok": res.ok,
                    "grade": res.grade,
                    "error": res.error,
                    "repaired": res.repaired,
                }
            )
        store.put_many(rows)
        written.extend(r["key"] for r in rows)
        now = judge.identity()
        if now != judge_id:
            store.void(written, f"judge identity changed during the leg: {judge_id!r} -> {now!r}")
            raise JudgeIdentityChanged(
                f"{judge_id!r} -> {now!r}; {len(written)} judgement(s) voided"
            )
        failed += batch_failed
        attempted = i + len(part)
        for what, k, n in (("this batch", batch_failed, len(part)), ("the run", failed, attempted)):
            if n >= min_attempts and k / n > max_failed_share:
                errors = sorted({str(r["error"]) for r in rows if not r["ok"]})[:3]
                raise JudgeFailing(
                    f"paused: {k} of {n} judgement(s) of {what} failed closed (bar {max_failed_share:.0%} of at "
                    f"least {min_attempts}); {attempted} attempted in namespace {namespace!r}, the rows stay and "
                    f"resume retries the failed ones; error kinds seen: {errors}"
                )
    return RunReport(
        judge_id=judge_id,
        namespace=namespace,
        requested=len(requests),
        in_shard=len(mine),
        cached=len(mine) - len(todo),
        judged=len(todo),
        failed=failed,
    )
