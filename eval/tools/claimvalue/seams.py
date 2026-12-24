"""Lane CV seams (PLAN rev 1.2 §B.1 SEAM TARGETS, §B.3): per-THREAD dispatched patches on the bindings run_ask actually calls.

p09 (executed) showed run_ask binds select_synthesis, build_blocks and the tension reader BY NAME in km.retrieval.ask, so
every seam here patches THAT binding (and, for the tension reader, the synth_select binding too — both readers):

  km.retrieval.ask.select_synthesis         pages_off, pages_kw, best1
  km.retrieval.ask.build_blocks             oracle, best1
  km.retrieval.ask._chunk_drop              oracle (the oracle ids join the chunk FLOOR — r1 MAJOR 3)
  km.retrieval.synth_select.build_claim_rows rows_kw_a, rows_kw_b (a module global select_synthesis looks up at call time)
  km.retrieval.synth_select._user_visible_tensions + km.retrieval.ask._user_visible_tensions   tens_none, tens_kw
  km.retrieval.hybrid.run_kg_arm            kg_kw
  km.retrieval.keyword_llm.start_keyword_llm EVERY arm: the question's ONE frozen draw
  km.retrieval.composer.fit_context_v2 / fit_context_point   EVERY arm: CAPTURE the fitted chunk ids (survival)

A thread with no context runs production unchanged. The perturbations are pure functions (tested); nothing writes the DB.
"""

from __future__ import annotations

import dataclasses
import hashlib
import random
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

_CTX = threading.local()


def rng(tag: str, *parts: object) -> random.Random:
    key = "|".join([tag, *map(str, parts)])
    return random.Random(int(hashlib.sha256(key.encode()).hexdigest()[:16], 16))


# ------------------------------------------------------------------------------------------ pure perturbations


def rotate_rows_a(rows: Sequence[Any]) -> tuple[tuple[Any, ...], int]:
    """ROWS-KW-a: every row KEEPS entity + attribute; its value, span (quote + offsets) and document title come from the row
    floor(n/2) ahead (cyclic) whose ATTRIBUTE differs — the first such row scanning forward. Returns (rows, n_moved)."""
    rows = tuple(rows)
    n = len(rows)
    if n < 2:
        return rows, 0
    off = n // 2
    out, moved = [], 0
    for i, r in enumerate(rows):
        donor = None
        for step in range(n - 1):
            cand = rows[(i + off + step) % n]
            if cand is not r and cand.attribute_name != r.attribute_name:
                donor = cand
                break
        if donor is None:
            out.append(r)
            continue
        out.append(
            dataclasses.replace(
                r,
                value_display=donor.value_display,
                span=donor.span,
                doc_title=donor.doc_title,
                supporting_documents=donor.supporting_documents,
                member_doc_ids=donor.member_doc_ids,
            )
        )
        moved += 1
    return tuple(out), moved


def rotate_rows_b(rows: Sequence[Any]) -> tuple[tuple[Any, ...], int]:
    """ROWS-KW-b: every row KEEPS its entity label; value + span + title come from a row of the SAME attribute of a
    DIFFERENT entity (the next such row, cyclic). A row with no such donor in the table stays (counted as not moved)."""
    rows = tuple(rows)
    n = len(rows)
    out, moved = [], 0
    for i, r in enumerate(rows):
        donor = None
        for step in range(1, n):
            cand = rows[(i + step) % n]
            if cand.attribute_name == r.attribute_name and cand.entity_id != r.entity_id:
                donor = cand
                break
        if donor is None:
            out.append(r)
            continue
        out.append(
            dataclasses.replace(
                r,
                value_display=donor.value_display,
                span=donor.span,
                doc_title=donor.doc_title,
                supporting_documents=donor.supporting_documents,
                member_doc_ids=donor.member_doc_ids,
            )
        )
        moved += 1
    return tuple(out), moved


@dataclass(frozen=True)
class DonorPage:
    page_id: str
    entity_id: str
    canonical_name: str
    markdown: str


def swap_pages(
    pages: Sequence[Any], donors: Sequence[DonorPage], exclude_entities: set[str], qid: str
) -> tuple[tuple[Any, ...], int]:
    """PAGES-KW: each ENTITY page's markdown -> a seeded donor page of a different entity (none in ``exclude_entities``),
    the donor's canonical name replaced by the recipient's title. The PageRef keeps the RECIPIENT's page_id, entity_id,
    title and kind (so page-backed entity seeding is unchanged — PLAN B.3)."""
    pool = [d for d in donors if d.entity_id not in exclude_entities]
    out, moved = [], 0
    for p in pages:
        if p.kind != "entity" or not pool:
            out.append(p)
            continue
        d = pool[rng("pages_kw", qid, p.page_id).randrange(len(pool))]
        md = d.markdown.replace(d.canonical_name, p.title) if d.canonical_name else d.markdown
        out.append(dataclasses.replace(p, markdown=md))
        moved += 1
    return tuple(out), moved


def swap_pole_values(
    tensions: Sequence[Any], donor_values: Sequence[tuple[str, str]], qid: str
) -> tuple[tuple[Any, ...], int]:
    """TENS-KW: each pole's rendered VALUE -> a seeded donor pole value of an unrelated tension, same ttype when the pool
    has one (``donor_values`` = [(ttype, value)]); the pole's claim_id (hence its quote in the grader view) is kept."""
    out, moved = [], 0
    for t in tensions:
        same = [v for tt, v in donor_values if tt == t.ttype] or [v for _tt, v in donor_values]
        poles = []
        for p in t.poles:
            choices = [v for v in same if v != p.value_display]
            if not choices:
                poles.append(p)
                continue
            v = choices[rng("tens_kw", qid, t.tension_id, p.claim_id).randrange(len(choices))]
            poles.append(dataclasses.replace(p, value_display=v))
            moved += 1
        out.append(dataclasses.replace(t, poles=tuple(poles)))
    return tuple(out), moved


# ------------------------------------------------------------------------------------------ per-thread context


@dataclass
class Prep:
    """What one question's asks need from the prepass (frozen keyword draw + the seam inputs)."""

    qid: str
    draw: Any = None
    oracle_chunks: tuple[str, ...] = ()
    best_chunk: str | None = None
    kgrand: tuple[str, ...] = ()
    donor_pages: tuple[DonorPage, ...] = ()
    donor_pole_values: tuple[tuple[str, str], ...] = ()


@dataclass
class UnitRecord:
    """Per-ask capture the seams write (read by the driver after run_ask returns)."""

    seam_moved: int = 0
    seam_calls: dict[str, int] = field(default_factory=dict)
    fitted_chunk_ids: list[str] = field(default_factory=list)
    fit_kind: str | None = None
    oracle_offered: list[str] = field(default_factory=list)
    #: (max_tokens, finish_reason) of every km.common.llm generate attempt cycle on this ask, in call order (r2 MAJOR 1)
    gen_calls: list[tuple[int, str | None]] = field(default_factory=list)


def record_generation(max_tokens: int, finish_reason: str | None) -> None:
    """Called by the driver's instrumented client (generate_verbose / _stream_chat) on the asking thread."""
    rec = getattr(_CTX, "rec", None)
    if rec is not None:
        rec.gen_calls.append((int(max_tokens), finish_reason))


def shipped_finish(
    gen_calls: Sequence[tuple[int, str | None]], composer_floor: int
) -> tuple[str | None, bool | None]:
    """The SHIPPED composer attempt = the LAST generate cycle whose budget is >= the composer's (keyword / router calls
    use small budgets). -> (finish_reason, truncated); (None, None) when no such call was recorded = UNREADABLE."""
    comp = [fr for mt, fr in gen_calls if mt >= composer_floor]
    if not comp:
        return None, None
    return comp[-1], (None if comp[-1] is None else comp[-1] == "length")


class ask_context:  # noqa: N801
    def __init__(self, seam: str, prep: Prep) -> None:
        self.seam, self.prep, self.rec = seam, prep, UnitRecord()

    def __enter__(self) -> UnitRecord:
        _CTX.seam, _CTX.prep, _CTX.rec = self.seam, self.prep, self.rec
        return self.rec

    def __exit__(self, *exc: object) -> None:
        _CTX.seam = _CTX.prep = _CTX.rec = None


def _ctx() -> tuple[str | None, Prep | None, UnitRecord | None]:
    return getattr(_CTX, "seam", None), getattr(_CTX, "prep", None), getattr(_CTX, "rec", None)


def _bump(rec: UnitRecord | None, key: str, moved: int = 0) -> None:
    if rec is not None:
        rec.seam_calls[key] = rec.seam_calls.get(key, 0) + 1
        rec.seam_moved += moved


class FrozenJob:
    def __init__(self, draw: Any) -> None:
        self._draw = draw

    def collect(self) -> Any:
        return self._draw

    def cancel(self) -> None:
        return None


TARGETS: tuple[tuple[str, str], ...] = (
    ("km.retrieval.ask", "select_synthesis"),
    ("km.retrieval.ask", "build_blocks"),
    ("km.retrieval.ask", "_chunk_drop"),
    ("km.retrieval.ask", "_user_visible_tensions"),
    ("km.retrieval.synth_select", "build_claim_rows"),
    ("km.retrieval.synth_select", "_user_visible_tensions"),
    ("km.retrieval.hybrid", "run_kg_arm"),
    ("km.retrieval.keyword_llm", "start_keyword_llm"),
    ("km.retrieval.composer", "fit_context_v2"),
    ("km.retrieval.composer", "fit_context_point"),
)


def _wrappers(
    orig: dict[tuple[str, str], Callable[..., Any]],
) -> dict[tuple[str, str], Callable[..., Any]]:
    from km.retrieval.types import SynthContext

    def select_synthesis(conn, cfg, *, decision, query_embedding, chunk_entity_ids):
        ctx = orig[("km.retrieval.ask", "select_synthesis")](
            conn,
            cfg,
            decision=decision,
            query_embedding=query_embedding,
            chunk_entity_ids=chunk_entity_ids,
        )
        seam, prep, rec = _ctx()
        if seam == "pages_off":
            _bump(rec, "pages_off", len(ctx.pages))
            return dataclasses.replace(ctx, pages=())
        if seam == "pages_kw" and prep is not None:
            excl = {str(e) for e in decision.entity_ids} | {
                str(p.entity_id) for p in ctx.pages if p.entity_id
            }
            pages, moved = swap_pages(ctx.pages, prep.donor_pages, excl, prep.qid)
            _bump(rec, "pages_kw", moved)
            return dataclasses.replace(ctx, pages=pages)
        if seam == "best1":
            _bump(rec, "best1_synth_empty")
            return SynthContext(
                pages=(), clusters=(), tensions=(), scaffold_topic_pages=(), scaffold_advisory=True
            )
        return ctx

    def build_blocks(conn, chunk_ids):
        seam, prep, rec = _ctx()
        ids = list(chunk_ids)
        if seam == "oracle" and prep is not None:
            import uuid as _uuid

            have = {str(c) for c in ids}
            add = [_uuid.UUID(c) for c in prep.oracle_chunks if c not in have]
            if rec is not None:
                rec.oracle_offered = list(prep.oracle_chunks)
            _bump(rec, "oracle", len(add))
            ids = ids + add
        elif seam == "best1" and prep is not None and prep.best_chunk:
            import uuid as _uuid

            _bump(rec, "best1")
            ids = [_uuid.UUID(prep.best_chunk)]
        return orig[("km.retrieval.ask", "build_blocks")](conn, ids)

    def chunk_drop(result, blocks, *rest, **kw):
        # session 136 lane A1REFRESH: production's _chunk_drop gained tier3_ids (lane g3, dbfa09cd8) — every argument is
        # forwarded, so the wrapper never narrows the production signature (pinned by test_wrappers_accept_production_signatures)
        seam, prep, rec = _ctx()
        order, floor = orig[("km.retrieval.ask", "_chunk_drop")](result, blocks, *rest, **kw)
        if seam == "oracle" and prep is not None and blocks:
            ids = [b.chunk_id for b in blocks]
            orc = {str(c) for c in prep.oracle_chunks}
            keep = frozenset({ids[0], *(i for i in ids if str(i) in orc)} | set(floor or ()))
            _bump(rec, "oracle_floor", len(keep))
            base = list(reversed(ids)) if order is None else list(order)
            # r2 MINOR 2: oracle ids LAST in the drop order (the point path drops in this order; the v2 plan keeps the floor)
            return [i for i in base if str(i) not in orc] + [i for i in base if str(i) in orc], keep
        return order, floor

    def tensions(which: str) -> Callable[..., Any]:
        def reader(conn, entity_ids):
            seam, prep, rec = _ctx()
            if seam == "tens_none":
                _bump(rec, "tens_none")
                return ()
            out = orig[(which, "_user_visible_tensions")](conn, entity_ids)
            if seam == "tens_kw" and prep is not None:
                out, moved = swap_pole_values(out, prep.donor_pole_values, prep.qid)
                _bump(rec, "tens_kw", moved)
            return out

        return reader

    def build_claim_rows(conn, entity_clusters, *, max_rows):
        table = orig[("km.retrieval.synth_select", "build_claim_rows")](
            conn, entity_clusters, max_rows=max_rows
        )
        seam, _prep, rec = _ctx()
        if seam in ("rows_kw_a", "rows_kw_b"):
            rows, moved = (rotate_rows_a if seam == "rows_kw_a" else rotate_rows_b)(table.rows)
            _bump(rec, seam, moved)
            return dataclasses.replace(table, rows=rows)
        return table

    def run_kg_arm(conn, queries, qvec, params, **kw):
        seam, prep, rec = _ctx()
        if seam == "kg_ew":
            # OI-499 equal-weight arm (R-133-14): w_provisional 1.0 beside the ruled 0.5
            params = dataclasses.replace(params, w_provisional=1.0)
        res = orig[("km.retrieval.hybrid", "run_kg_arm")](conn, queries, qvec, params, **kw)
        if seam == "kg_kw" and prep is not None:
            import uuid as _uuid

            from km.retrieval.types import ArmCandidate

            ids = list(prep.kgrand)
            cands = [
                ArmCandidate(chunk_id=_uuid.UUID(c), score=float(len(ids) - i), rank=i + 1)
                for i, c in enumerate(ids)
            ]
            _bump(rec, "kg_kw", len(cands))
            return dataclasses.replace(res, candidates=cands, hits=())
        return res

    def start_keyword_llm(llm, cfg, nq, qlang, plan):
        _seam, prep, rec = _ctx()
        if prep is None or prep.draw is None:
            return orig[("km.retrieval.keyword_llm", "start_keyword_llm")](
                llm, cfg, nq, qlang, plan
            )
        _bump(rec, "frozen_draw")
        return FrozenJob(prep.draw)

    def fit(which: str) -> Callable[..., Any]:
        def wrapped(*a, **kw):
            out = orig[("km.retrieval.composer", which)](*a, **kw)
            _seam, _prep, rec = _ctx()
            if rec is not None:
                rec.fit_kind = which
                rec.fitted_chunk_ids = [str(getattr(c, "chunk_id", "")) for c in out.chunks]
            return out

        return wrapped

    return {
        ("km.retrieval.ask", "select_synthesis"): select_synthesis,
        ("km.retrieval.ask", "build_blocks"): build_blocks,
        ("km.retrieval.ask", "_chunk_drop"): chunk_drop,
        ("km.retrieval.ask", "_user_visible_tensions"): tensions("km.retrieval.ask"),
        ("km.retrieval.synth_select", "build_claim_rows"): build_claim_rows,
        ("km.retrieval.synth_select", "_user_visible_tensions"): tensions(
            "km.retrieval.synth_select"
        ),
        ("km.retrieval.hybrid", "run_kg_arm"): run_kg_arm,
        ("km.retrieval.keyword_llm", "start_keyword_llm"): start_keyword_llm,
        ("km.retrieval.composer", "fit_context_v2"): fit("fit_context_v2"),
        ("km.retrieval.composer", "fit_context_point"): fit("fit_context_point"),
    }


@dataclass
class Installed:
    restore: dict[tuple[str, str], Callable[..., Any]]


def install() -> Installed:
    import importlib

    orig = {(m, n): getattr(importlib.import_module(m), n) for m, n in TARGETS}
    for (m, n), fn in _wrappers(orig).items():
        setattr(importlib.import_module(m), n, fn)
    return Installed(restore=orig)


def uninstall(inst: Installed) -> None:
    import importlib

    for (m, n), fn in inst.restore.items():
        setattr(importlib.import_module(m), n, fn)
