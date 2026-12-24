"""OI-744 step B — the SEAMS (PLAN-oi744-r4 section 5; lane G3SB). Per-THREAD dispatched patches on the bindings run_ask calls
BY NAME in km.retrieval.ask (the claimvalue.seams pattern):

  km.retrieval.ask.build_blocks        EVERY arm: capture tier 1 (the selected chunk ids, the offered blocks' chunk -> doc /
                                       language / raw text) and every tier-3 remainder read; ON-DROP withholds every second
                                       tier-1 chunk block by rerank rank (positions 2, 4, ... — keep-odd, r03 "R03-ONDROP
                                       keep-odd") on the TIER-1 call only (never on the tier-3 read, flagged by ``in_tier3``)
  km.retrieval.ask.run_tier3           EVERY arm: the SHADOW plan (the shipped plan_remainder / plan_batches with the ON arm's
                                       pinned bounds over the PRE-drop tier-1 selection — the arm-independent re-confirmation
                                       of I19, also on OFF / OFF'); capture the mapped ids, the digest chunks, the record;
                                       ON-IRR removes every remainder passage that is NOT labelled irrelevant (labelled
                                       relevant OR unlabelled) from ``result.reranked`` BEFORE the real run_tier3 plans
  km.retrieval.keyword_llm.start_keyword_llm   EVERY arm: the question's ONE frozen keyword draw (claimvalue.seams.FrozenJob)

ON-MISMATCH is not a seam: it is a grading view (tier3read.gradeview). A thread with no context runs production unchanged. The
perturbations are pure functions (tested). Nothing writes the DB.
"""

from __future__ import annotations

import dataclasses
import importlib
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claimvalue.seams import FrozenJob  # noqa: E402

_CTX = threading.local()


# ------------------------------------------------------------------------------------------ pure perturbations


def drop_every_second(ids: Sequence[Any]) -> tuple[list[Any], list[Any]]:
    """ON-DROP: keep rerank positions 1, 3, 5, ... (0-based even), withhold 2, 4, ... -> (kept, withheld)."""
    ids = list(ids)
    return ids[0::2], ids[1::2]


def irr_drop_set(remainder: Sequence[Any], labels: Mapping[str, bool]) -> set[Any]:
    """ON-IRR: the remainder passages to REMOVE — every one not labelled irrelevant (labelled relevant, or unlabelled: an
    unlabelled passage may be relevant, so it never stays)."""
    return {c for c in remainder if labels.get(str(c)) is not False}


def pooled_rotation(
    questions: Sequence[tuple[str, Sequence[str], Mapping[str, str]]],
) -> dict[tuple[str, str], str]:
    """ON-MISMATCH (r03 "R03-ONMISMATCH pooled cross-question rotation"): questions in qid order; passage j of question i
    points at the first passage, from question i+1 onward (cyclic; within a question starting at index j mod n), that is
    neither one of question i's own passages nor from one of its documents. ``questions`` = (qid, passages, {passage: doc}).
    Raises ValueError when a passage has no admissible target (the arm cannot be built)."""
    qs = sorted(questions, key=lambda x: x[0])
    doc: dict[str, str] = {}
    for _q, _p, d in qs:
        doc.update(d)
    out: dict[tuple[str, str], str] = {}
    for i, (qid, mapped, _d) in enumerate(qs):
        own = set(mapped)
        own_docs = {doc[c] for c in mapped}
        for j, c in enumerate(mapped):
            t = None
            for step in range(1, len(qs)):
                nxt = qs[(i + step) % len(qs)][1]
                for k in range(len(nxt)):
                    cand = nxt[(j + k) % len(nxt)]
                    if cand not in own and doc[cand] not in own_docs:
                        t = cand
                        break
                if t is not None:
                    break
            if t is None:
                raise ValueError(
                    f"ON-MISMATCH: no admissible cross-question target for a passage of {qid}"
                )
            out[(qid, c)] = t
    return out


# ------------------------------------------------------------------------------------------ per-thread context


@dataclass
class Prep:
    """What one question's asks need: the frozen keyword draw and (ON-IRR) the question's L1 labels {chunk id: relevant}."""

    qid: str
    draw: Any = None
    labels: Mapping[str, bool] = field(default_factory=dict)


@dataclass
class UnitRecord:
    """Per-ask capture (read by the driver after run_ask returns). Text lives only in ``raw_text`` (local-only rows)."""

    seam_calls: dict[str, int] = field(default_factory=dict)
    in_tier3: bool = False
    tier1_selected: list[str] = field(default_factory=list)
    tier1_offered: list[str] = field(default_factory=list)
    withheld: list[str] = field(default_factory=list)
    chunk_meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    raw_text: dict[str, str] = field(default_factory=dict)
    shadow: dict[str, Any] = field(default_factory=dict)
    irr: dict[str, int] = field(default_factory=dict)
    mapped: list[str] = field(default_factory=list)
    digest_chunks: list[str] = field(default_factory=list)
    tier3_record: dict | None = None
    gen_calls: list[tuple[int, str | None]] = field(default_factory=list)


def record_generation(max_tokens: int, finish_reason: str | None) -> None:
    rec = getattr(_CTX, "rec", None)
    if rec is not None:
        rec.gen_calls.append((int(max_tokens), finish_reason))


class ask_context:  # noqa: N801
    def __init__(self, seam: str, prep: Prep, bounds: Mapping[str, int]) -> None:
        self.seam, self.prep, self.bounds, self.rec = seam, prep, dict(bounds), UnitRecord()

    def __enter__(self) -> UnitRecord:
        _CTX.seam, _CTX.prep, _CTX.bounds, _CTX.rec = self.seam, self.prep, self.bounds, self.rec
        return self.rec

    def __exit__(self, *exc: object) -> None:
        _CTX.seam = _CTX.prep = _CTX.bounds = _CTX.rec = None


def _ctx() -> tuple[str | None, Prep | None, dict | None, UnitRecord | None]:
    return (
        getattr(_CTX, "seam", None),
        getattr(_CTX, "prep", None),
        getattr(_CTX, "bounds", None),
        getattr(_CTX, "rec", None),
    )


def _bump(rec: UnitRecord | None, key: str) -> None:
    if rec is not None:
        rec.seam_calls[key] = rec.seam_calls.get(key, 0) + 1


def _capture(rec: UnitRecord, blocks: Sequence[Any]) -> None:
    for b in blocks:
        cid = str(b.chunk_id)
        rec.chunk_meta[cid] = {
            "doc_id": str(b.doc_id),
            "language": str(b.language or "und"),
            "title": str(b.doc_title or ""),
        }
        rec.raw_text[cid] = str(b.text or "")


TARGETS: tuple[tuple[str, str], ...] = (
    ("km.retrieval.ask", "build_blocks"),
    ("km.retrieval.ask", "run_tier3"),
    ("km.retrieval.keyword_llm", "start_keyword_llm"),
)


def _wrappers(
    orig: Mapping[tuple[str, str], Callable[..., Any]],
) -> dict[tuple[str, str], Callable[..., Any]]:
    from km.retrieval import tier3 as T3

    def build_blocks(conn, chunk_ids):
        seam, _prep, _b, rec = _ctx()
        ids = list(chunk_ids)
        if rec is None:
            return orig[("km.retrieval.ask", "build_blocks")](conn, ids)
        if rec.in_tier3:
            _bump(rec, "tier3_read")
            blocks = orig[("km.retrieval.ask", "build_blocks")](conn, ids)
            _capture(rec, blocks)
            return blocks
        _bump(rec, "tier1")
        rec.tier1_selected = [str(i) for i in ids]
        if seam == "drop":
            ids, withheld = drop_every_second(ids)
            rec.withheld = [str(i) for i in withheld]
            _bump(rec, "drop")
        blocks = orig[("km.retrieval.ask", "build_blocks")](conn, ids)
        rec.tier1_offered = [str(b.chunk_id) for b in blocks]
        _capture(rec, blocks)
        return blocks

    def run_tier3(*, llm, cfg, result, tier1_blocks, read_blocks, resolve_prompt):
        seam, prep, bounds, rec = _ctx()
        real = orig[("km.retrieval.ask", "run_tier3")]
        if rec is None:
            return real(
                llm=llm,
                cfg=cfg,
                result=result,
                tier1_blocks=tier1_blocks,
                read_blocks=read_blocks,
                resolve_prompt=resolve_prompt,
            )
        pool_docs = getattr(result, "pool_docs", None)
        tau = getattr(result, "tau", None)
        if pool_docs is None or tau is None:
            rec.shadow = {"reason": "no_pool"}
        else:
            doc_of = {c: d for c, (d, _t) in pool_docs.items()}
            sel = [
                c for c in (getattr(s, "chunk_id", None) for s in result.selected) if c is not None
            ]
            rem = T3.plan_remainder(result.reranked, tau=tau, doc_of=doc_of, represented=sel)
            bb, unmapped = T3.plan_batches(
                rem.chunk_ids,
                batch_passages=int((bounds or {})["tier3_map_batch_passages"]),
                max_calls=int((bounds or {})["tier3_max_map_calls"]),
            )
            rec.shadow = {
                "triggered": rem.triggered,
                "remainder_documents": len(rem.documents),
                "mapped": [str(c) for b in bb for c in b],
                "unmapped": len(unmapped),
                "doc_of_mapped": {str(c): str(doc_of[c]) for b in bb for c in b},
            }
            if seam == "irr":
                live = T3.plan_remainder(
                    result.reranked,
                    tau=tau,
                    doc_of=doc_of,
                    represented=[b.chunk_id for b in tier1_blocks],
                )
                drop = irr_drop_set(live.chunk_ids, (prep.labels if prep else {}))
                rec.irr = {
                    "remainder": len(live.chunk_ids),
                    "removed": len(drop),
                    "kept": len(live.chunk_ids) - len(drop),
                }
                _bump(rec, "irr")
                result = dataclasses.replace(
                    result, reranked=[r for r in result.reranked if r.chunk_id not in drop]
                )

        def rb(ids):
            rec.mapped = [str(i) for i in ids]
            rec.in_tier3 = True
            try:
                return read_blocks(ids)
            finally:
                rec.in_tier3 = False

        out = real(
            llm=llm,
            cfg=cfg,
            result=result,
            tier1_blocks=tier1_blocks,
            read_blocks=rb,
            resolve_prompt=resolve_prompt,
        )
        if out is not None:
            rec.digest_chunks = [str(b.chunk_id) for b in out.blocks]
            rec.tier3_record = dict(out.record)
        return out

    def start_keyword_llm(llm, cfg, nq, qlang, plan):
        _seam, prep, _b, rec = _ctx()
        if prep is None or prep.draw is None:
            return orig[("km.retrieval.keyword_llm", "start_keyword_llm")](
                llm, cfg, nq, qlang, plan
            )
        _bump(rec, "frozen_draw")
        return FrozenJob(prep.draw)

    return {
        ("km.retrieval.ask", "build_blocks"): build_blocks,
        ("km.retrieval.ask", "run_tier3"): run_tier3,
        ("km.retrieval.keyword_llm", "start_keyword_llm"): start_keyword_llm,
    }


@dataclass
class Installed:
    restore: dict[tuple[str, str], Callable[..., Any]]


def install() -> Installed:
    orig = {(m, n): getattr(importlib.import_module(m), n) for m, n in TARGETS}
    for (m, n), fn in _wrappers(orig).items():
        setattr(importlib.import_module(m), n, fn)
    return Installed(restore=orig)


def uninstall(inst: Installed) -> None:
    for (m, n), fn in inst.restore.items():
        setattr(importlib.import_module(m), n, fn)
