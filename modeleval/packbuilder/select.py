"""Seeded, deterministic pack selection over a chunk table (plan Rev 2 §4 item 5; DESIGN §4.1, §4.3).

Input chunk table: a list of dicts, one per chunk, with at least
``chunk_id, doc_id, doc_sha256, language, kind, quoted, extract_eligible, retrievable,
token_count, text`` (+ ``seq``; optional ``page`` / ``on_ocr_page``). The real table is lane
L2-export's clone export; ``packbuilder.corpus estimate`` writes an offline replay with the same
shape for the pre-export feasibility count. Input doc table: ``corpus-candidates.json`` ``docs``
(keyed by ``doc_sha256``; ``candidate``, ``language``, ``topic``, ``group``, ``flags``).

Determinism: every ordering is a sort by ``sha256(seed | key)``: no ``random`` state, no set
iteration order, no dependence on input order. Same inputs + seed -> same selection, byte for byte.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

LANGUAGES = ("en", "ru", "zh")
TOPIC_ORDER = ("hydro", "seismo", "software")
DEFAULT_SPLIT = {"hydro": 0.35, "seismo": 0.20, "software": 0.45}
ELIGIBLE_KINDS = ("text", "table")  # km.claims.extract.ELIGIBLE_KINDS
INELIGIBLE_SOURCE_TYPES = ("code", "spreadsheet")  # km.claims.extract.INELIGIBLE_SOURCE_TYPES
PASSES = 2  # DESIGN D2: saturation capped at exactly 2 passes (phases 0 and 1)
BOILERPLATE_THRESHOLD = 0.5
MIN_TOKENS_NORMAL = 60
MIN_TOKENS_EMPTY = 20

Planner = Callable[..., tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]]


def _h(seed: str, *parts: object) -> str:
    return hashlib.sha256("|".join([seed, *map(str, parts)]).encode()).hexdigest()


def largest_remainder(
    n: int, split: Mapping[str, float], order: Iterable[str] = TOPIC_ORDER
) -> dict[str, int]:
    """Hamilton apportionment: floors of n*w, the leftover seats go to the largest fractional
    parts, ties broken by ``order`` (hydro, seismo, software). 24 -> 8/5/11; 2 -> 1/0/1; 30 -> 11/6/13."""
    order = [t for t in order if t in split]
    tot = sum(split.values())
    exact = {t: Decimal(str(n)) * Decimal(str(split[t])) / Decimal(str(tot)) for t in order}
    out = {t: int(exact[t]) for t in order}
    left = n - sum(out.values())
    for t in sorted(order, key=lambda t: (-(exact[t] - out[t]), order.index(t)))[:left]:
        out[t] += 1
    return out


def round_half_up(x: float) -> int:
    return int(Decimal(str(x)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


# ------------------------------------------------------------------------------- boilerplate score

_NAV_KW = re.compile(
    r"\b(contents|navigation|references|see also|external links|retrieved|isbn|copyright|all rights reserved|"
    r"privacy policy|terms of use|edit this page|table of contents|next|previous|home)\b|"
    r"©|содержание|примечания|литература|ссылки|см\. также|навигация|"
    r"目录|参考文献|参考资料|版权|外部链接|导航|上一页|下一页|编辑此页",
    re.IGNORECASE,
)
_TERM = re.compile(r"[.!?。！？;；]")


def boilerplate_score(text: str) -> float:
    """0..1: how navigation / boilerplate-like a chunk looks (an EMPTY-EXPECTED candidate).

    Four signals, each 0..1: the share of short lines (< 40 chars; link lists, menus, TOCs);
    navigation / reference keywords (en/ru/zh; two hits saturate); LOW prose density (sentence
    terminators per 150 chars, inverted); URL density (three saturate). Weighted .35/.25/.25/.15.
    A heuristic for CANDIDATES only: the P3 key-fact authors confirm each one as empty-expected
    (W-X3), and an unconfirmed one is replaced from the reserve."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return 1.0
    short = sum(1 for ln in lines if len(ln) < 40) / len(lines)
    kw = min(1.0, len(_NAV_KW.findall(text)) / 2)
    prose = min(1.0, len(_TERM.findall(text)) / max(1.0, len(text) / 150))
    url = min(1.0, (text.count("http") + text.count("www.")) / 3)
    return round(0.35 * short + 0.25 * kw + 0.25 * (1 - prose) + 0.15 * url, 4)


# ------------------------------------------------------------------------------------- eligibility


def production_eligible(c: Mapping[str, Any]) -> bool:
    """The production extract filter (extract.py load_extract_doc): kind text|table, NOT quoted,
    extract_eligible, retrievable."""
    return c["kind"] in ELIGIBLE_KINDS and not c["quoted"] and c["extract_eligible"] and c["retrievable"]


def _on_ocr_page(c: Mapping[str, Any], doc: Mapping[str, Any]) -> bool:
    if c.get("on_ocr_page"):
        return True
    page = c.get("page")
    return page is not None and page in set(doc.get("flags", {}).get("ocr_pages") or [])


def scorable(c: Mapping[str, Any], doc: Mapping[str, Any]) -> bool:
    """A chunk that may be SCORED: production-eligible, the doc's own language (the balanced unit
    is the chunk language), not on an OCR-routed page (DESIGN §4.1 exclusions)."""
    return production_eligible(c) and c["language"] == doc["language"] and not _on_ocr_page(c, doc)


def doc_ok(doc: Mapping[str, Any], topics: Iterable[str]) -> bool:
    return bool(doc.get("candidate")) and doc["topic"] in set(topics) and doc["language"] in LANGUAGES


# ------------------------------------------------------------------------------- production batches


def load_ext(km_toml: Path | None = None) -> dict[str, Any]:
    import tomllib

    p = km_toml or Path(__file__).resolve().parents[2] / "km.toml"
    return dict(tomllib.loads(p.read_text(encoding="utf-8"))["extraction"])


def _km_planner() -> Planner:
    from km.claims.extract import _plan_batches  # pyright: ignore[reportPrivateUsage]

    return _plan_batches


def production_batches(
    doc_chunks: Sequence[Mapping[str, Any]],
    ext: Mapping[str, Any],
    *,
    head_len: int = 0,
    passes: int = PASSES,
    planner: Planner | None = None,
) -> list[list[list[str]]]:
    """Per pass (phase 0..passes-1), the production batch plan over the document's full
    production-eligible chunk list in ``seq`` order, as chunk-id lists.

    Uses the PRODUCTION planner ``km.claims.extract._plan_batches`` (greedy, ``batch_chunks_max``
    = 4, token-budgeted; phase p left-rotates the list by p). ``head_len`` is the system prompt +
    KNOWN_ATTRIBUTES length in chars; it only matters when a batch nears the token budget
    (~4 x 8000-token chunks), so 0 is a safe pre-export default and publish re-plans with the real
    KNOWN_ATTRIBUTES before freezing."""
    plan = planner or _km_planner()
    rows = [
        {"id": c["chunk_id"], "text": c["text"], "token_count": c["token_count"]}
        for c in sorted(doc_chunks, key=lambda c: c["seq"])
    ]
    out = []
    for phase in range(passes):
        batches, overflow = plan(rows, head_len, dict(ext), phase=phase)
        if overflow:
            raise ValueError(f"production plan drops {len(overflow)} over-budget chunk(s)")
        out.append([[str(c["id"]) for c in b] for b in batches])
    return out


def context_plan(
    scored: Iterable[str], plans: list[list[list[str]]]
) -> tuple[list[str], list[list[list[str]]]]:
    """CONTEXT chunks = every chunk that shares a production batch with a scored chunk in either
    pass. Extraction is per-chunk independent but batch composition changes model output (OI-69),
    so the pack freezes, per pass, exactly the production batches that hold a scored chunk; those
    batches' other members ride along unscored. Returns (context ids, frozen plans)."""
    s = set(scored)
    frozen = [[b for b in batches if s & set(b)] for batches in plans]
    ctx = sorted({cid for batches in frozen for b in batches for cid in b} - s)
    return ctx, frozen


# ------------------------------------------------------------------------------------ extract


@dataclass
class ExtractSelection:
    seed: str
    quotas: dict[str, dict[str, int]]  # language -> topic -> n scored
    empty_quotas: dict[str, dict[str, int]]
    picks: list[dict[str, Any]] = field(default_factory=list)  # one per scored chunk
    reserve: list[dict[str, Any]] = field(default_factory=list)  # next-in-order replacements
    docs: dict[str, dict[str, Any]] = field(default_factory=dict)  # doc_sha256 -> scored/context/plans
    shortfall: dict[str, int] = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        c = Counter(
            f"{p['language']}/{p['topic']}/{'empty' if p['empty_expected'] else 'normal'}" for p in self.picks
        )
        return dict(sorted(c.items()))


def select_extract(
    chunks: Sequence[Mapping[str, Any]],
    docs: Mapping[str, Mapping[str, Any]],
    *,
    seed: str,
    per_language: int = 24,
    split: Mapping[str, float] = DEFAULT_SPLIT,
    max_per_doc: int = 3,
    empty_share: float = 0.10,
    reserve_per_cell: int = 4,
    ext: Mapping[str, Any] | None = None,
    head_len: int = 0,
    planner: Planner | None = None,
    with_context: bool = True,
) -> ExtractSelection:
    """The extract pack's scored chunks (DESIGN §4.3: 24 per language).

    Per language the same topic quotas (largest remainder over ``split``: 24 -> hydro 8 /
    seismo 5 / software 11) and the same empty-expected quota (round-half-up(24 x 0.10) = 2,
    apportioned by the same split -> hydro 1 / software 1). Within a (language, topic) cell the
    documents are visited round-robin in seeded order, one chunk per document per round, so the
    cell uses as many DISTINCT documents as it can; no document gives more than ``max_per_doc``
    scored chunks. Empty-expected slots are filled first, from chunks whose boilerplate score is
    >= 0.5 (``boilerplate_score``); normal slots from chunks scoring below it with >= 60 tokens.
    A cell with too few empty candidates fills the gap with normal chunks (recorded in
    ``shortfall``). Every scored chunk is ``scorable``; every doc is a corpus candidate (kept
    member of its exclusion group), and the no-shared-group assertion runs on the result."""
    by_doc: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for c in chunks:
        by_doc[str(c["doc_sha256"])].append(c)
    n_empty = round_half_up(per_language * empty_share)
    quotas = {lg: largest_remainder(per_language, split) for lg in LANGUAGES}
    equotas = {lg: largest_remainder(n_empty, split) for lg in LANGUAGES}
    sel = ExtractSelection(seed=seed, quotas=quotas, empty_quotas=equotas)
    topics = [t for t in TOPIC_ORDER if t in split]
    for lg in LANGUAGES:
        for t in topics:
            cell_docs = sorted(
                (
                    s
                    for s, d in docs.items()
                    if doc_ok(d, [t])
                    and d["language"] == lg
                    and s in by_doc
                    and d["source_type"] not in INELIGIBLE_SOURCE_TYPES
                ),
                key=lambda s: _h(seed, "doc", lg, t, s),
            )
            pools: dict[str, dict[str, list[Mapping[str, Any]]]] = {}
            for s in cell_docs:
                ok = sorted(
                    (c for c in by_doc[s] if scorable(c, docs[s])),
                    key=lambda c: _h(seed, "chunk", c["chunk_id"]),
                )
                pools[s] = {
                    "empty": [
                        c
                        for c in ok
                        if c["token_count"] >= MIN_TOKENS_EMPTY
                        and boilerplate_score(str(c["text"])) >= BOILERPLATE_THRESHOLD
                    ],
                    "normal": [
                        c
                        for c in ok
                        if c["token_count"] >= MIN_TOKENS_NORMAL
                        and boilerplate_score(str(c["text"])) < BOILERPLATE_THRESHOLD
                    ],
                }
            used: Counter[str] = Counter()
            cell: list[tuple[Mapping[str, Any], bool]] = []

            def take(
                kind: str, want: int, cell_docs: list[str] = cell_docs, pools=pools, used=used, cell=cell
            ) -> int:
                # level-wise round-robin: a doc gives its (L+1)-th chunk only after every doc
                # that can still give an L-th one has (across both kinds), so distinct docs come first
                got = 0
                for level in range(max_per_doc):
                    for s in cell_docs:
                        if got >= want:
                            return got
                        if used[s] == level and pools[s][kind]:
                            cell.append((pools[s][kind].pop(0), kind == "empty"))
                            used[s] += 1
                            got += 1
                return got

            e_want = equotas[lg][t]
            e_got = take("empty", e_want)
            if e_got < e_want:
                sel.shortfall[f"{lg}/{t}/empty"] = e_want - e_got
            n_want = quotas[lg][t] - e_got
            n_got = take("normal", n_want)
            if n_got < n_want:
                sel.shortfall[f"{lg}/{t}/normal"] = n_want - n_got
            for c, empty in cell:
                sel.picks.append(_pick(c, docs, t, empty))
            # reserve: the next chunks in order from docs still under the cap (normal + empty)
            res = 0
            for kind in ("empty", "normal"):
                for s in cell_docs:
                    if used[s] < max_per_doc:
                        for c in pools[s][kind][: max(0, reserve_per_cell - res)]:
                            sel.reserve.append(_pick(c, docs, t, kind == "empty"))
                            res += 1
    assert_no_shared_group({p["doc_sha256"] for p in sel.picks}, docs)
    if with_context:
        ext = ext if ext is not None else load_ext()
        for s in sorted({p["doc_sha256"] for p in sel.picks}):
            scored = sorted(p["chunk_id"] for p in sel.picks if p["doc_sha256"] == s)
            doc_chunks = [c for c in by_doc[s] if production_eligible(c)]
            plans = production_batches(doc_chunks, ext, head_len=head_len, planner=planner)
            ctx, frozen = context_plan(scored, plans)
            sel.docs[s] = {
                "doc_id": str(by_doc[s][0]["doc_id"]),
                "scored_chunk_ids": scored,
                "context_chunk_ids": ctx,
                "frozen_batches": frozen,
                "doc_eligible_chunks": len(doc_chunks),
            }
    return sel


def _pick(
    c: Mapping[str, Any], docs: Mapping[str, Mapping[str, Any]], topic: str, empty: bool
) -> dict[str, Any]:
    s = str(c["doc_sha256"])
    return {
        "chunk_id": str(c["chunk_id"]),
        "doc_id": str(c["doc_id"]),
        "doc_sha256": s,
        "language": docs[s]["language"],
        "topic": topic,
        "kind": c["kind"],
        "token_count": c["token_count"],
        "empty_expected": empty,
        "boilerplate_score": boilerplate_score(str(c["text"])),
        "group": docs[s].get("group"),
    }


def assert_no_shared_group(doc_shas: Iterable[str], docs: Mapping[str, Mapping[str, Any]]) -> None:
    """Requirement 8: no two DISTINCT selected docs share an exclusion group (and every one is a
    corpus candidate, i.e. the kept member of its group)."""
    seen: dict[str, str] = {}
    for s in sorted(set(doc_shas)):
        d = docs[s]
        if not d.get("candidate"):
            raise ValueError(f"selected doc {s[:12]} is not a corpus candidate: {d.get('exclusion_reasons')}")
        g = d.get("group")
        if g is None:
            continue
        if g in seen:
            raise ValueError(f"docs {seen[g][:12]} and {s[:12]} share exclusion group {g}")
        seen[g] = s


# ------------------------------------------------------------------------- extract, batch items (Rev 3.1)

#: DESIGN §4.4a: 6 batches per language, hydro 2 / seismo 1 / software 3.
EXTRACT_BATCH_QUOTAS: dict[str, int] = {"hydro": 2, "seismo": 1, "software": 3}
BATCH_MIN_CHUNKS = 2
BATCH_MAX_CHUNKS = 4
REFERENCE_PLANE_SOURCE_TYPES = ("textbook", "paper")  # km.toml [extraction].reference_plane_source_types
ELIGIBLE_DOC_STATUSES = ("active", "degraded")  # km.claims.extract.ELIGIBLE_DOC_STATUSES


def is_empty_candidate(c: Mapping[str, Any]) -> bool:
    """A chunk that LOOKS empty-expected (navigation / boilerplate): the select_extract rule."""
    return (c["token_count"] or 0) >= MIN_TOKENS_EMPTY and boilerplate_score(
        str(c["text"])
    ) >= BOILERPLATE_THRESHOLD


def pass0_batches(
    doc_chunks: Sequence[Mapping[str, Any]],
    ext: Mapping[str, Any],
    *,
    head_len: int,
    planner: Planner | None = None,
) -> list[list[str]]:
    """The production pass-0 batch plan (``_plan_batches`` phase 0) over the doc's production-eligible
    chunks in ``seq`` order: the same list ``load_extract_doc`` hands the stage."""
    elig = [c for c in doc_chunks if production_eligible(c)]
    return production_batches(elig, ext, head_len=head_len, passes=1, planner=planner)[0]


def batch_reject_reason(
    batch: Sequence[Mapping[str, Any]], doc: Mapping[str, Any], *, min_chunks: int = BATCH_MIN_CHUNKS
) -> str | None:
    """Why a production batch cannot be an extract item (None = it can). Every chunk must be ``scorable``
    (production-eligible text/table, the doc's language, not on an OCR-routed page) and the batch must hold
    ``min_chunks``..4 chunks."""
    if not min_chunks <= len(batch) <= BATCH_MAX_CHUNKS:
        return "size"
    for c in batch:
        if not production_eligible(c):
            return "ineligible"
        if _on_ocr_page(c, doc):
            return "ocr_page"
        if c["language"] != doc["language"]:
            return "language"
    return None


@dataclass
class BatchSelection:
    seed: str
    quotas: dict[str, int]  # topic -> batches per language
    picks: list[dict[str, Any]] = field(default_factory=list)  # one per selected batch
    reserve: list[dict[str, Any]] = field(default_factory=list)
    shortfall: dict[str, int] = field(default_factory=dict)
    census: Counter[str] = field(default_factory=Counter)  # counts-only: docs/batches seen and rejected

    def counts(self) -> dict[str, Any]:
        per: dict[str, Counter[str]] = defaultdict(Counter)
        for p in self.picks:
            k = f"{p['language']}/{p['topic']}"
            per[k]["batches"] += 1
            per[k]["chunks"] += p["size"]
            per[k]["empty_candidates"] += len(p["empty_candidates"])
            per[k]["table_chunks"] += p["table_chunks"]
            per[p["language"]]["batches"] += 1
            per[p["language"]]["chunks"] += p["size"]
            per[p["language"]]["empty_candidates"] += len(p["empty_candidates"])
            per[p["language"]]["table_chunks"] += p["table_chunks"]
        return {k: dict(sorted(v.items())) for k, v in sorted(per.items())}


def select_extract_batches(
    chunks: Sequence[Mapping[str, Any]],
    docs: Mapping[str, Mapping[str, Any]],
    *,
    seed: str,
    ext: Mapping[str, Any],
    head_len_of: Callable[[str], int] | None = None,
    quotas: Mapping[str, int] = EXTRACT_BATCH_QUOTAS,
    empty_batches_per_language: int = 1,
    table_batch: bool = True,
    min_chunks: int = BATCH_MIN_CHUNKS,
    allow_reference_plane: bool = False,
    reserve_per_cell: int = 2,
    planner: Planner | None = None,
) -> BatchSelection:
    """DESIGN §4.4a: the extract pack's items = production pass-0 batches.

    Per language and topic, ``quotas[topic]`` batches from DISTINCT documents (a doc gives at most one
    batch). A doc's batches are its production pass-0 plan (:func:`pass0_batches`, with
    ``head_len_of(doc_sha)`` = the system prompt + its real KNOWN_ATTRIBUTES head); a batch qualifies when
    :func:`batch_reject_reason` is None. Preference, in order: more chunks (4 first, so every language
    lands on exactly 24 chunks when it can), fewer empty-expected candidates, then the seeded hash.
    First, per language, ``empty_batches_per_language`` batch(es) holding >= 1 empty-expected candidate
    (:func:`is_empty_candidate`) are taken (largest, then fewest candidates, then seeded; any topic with
    quota), so boilerplate over-extraction is measured; W-X3 confirms or rejects each candidate. Then, when
    ``table_batch`` and no pick yet holds a ``kind: table`` chunk, one table-bearing batch is taken the
    same way (the C2 audit needs >= 1 table-borne fact per language).

    Doc gate: corpus candidate, pack topic, production doc gate (status active/degraded, source type
    not code/spreadsheet, ``doc_extract_eligible`` when present). Reference-plane documents (textbook,
    paper) are skipped unless ``allow_reference_plane``: production passes them a KNOWN_CONCEPTS list
    read from the store's reference entities, which the source bundle does not carry."""
    head_len_of = head_len_of or (lambda _s: 0)
    by_doc: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for c in chunks:
        by_doc[str(c["doc_sha256"])].append(c)
    sel = BatchSelection(seed=seed, quotas=dict(quotas))
    topics = [t for t in TOPIC_ORDER if t in quotas]
    for lg in LANGUAGES:
        # cell -> [(doc, [(batch_index, chunk rows)] qualifying)], docs in seeded order
        cells: dict[str, list[tuple[str, list[tuple[int, list[Mapping[str, Any]]]]]]] = {}
        for t in topics:
            cell: list[tuple[str, list[tuple[int, list[Mapping[str, Any]]]]]] = []
            for s in sorted(
                (s for s, d in docs.items() if doc_ok(d, [t]) and d["language"] == lg),
                key=lambda s: _h(seed, "bdoc", lg, t, s),
            ):
                d = docs[s]
                if s not in by_doc:
                    sel.census["doc_no_chunks"] += 1
                    continue
                if (
                    d["source_type"] in INELIGIBLE_SOURCE_TYPES
                    or d.get("status", "active") not in ELIGIBLE_DOC_STATUSES
                    or d.get("doc_extract_eligible") is False
                ):
                    sel.census["doc_gate"] += 1
                    continue
                if d["source_type"] in REFERENCE_PLANE_SOURCE_TYPES and not allow_reference_plane:
                    sel.census["doc_reference_plane_skipped"] += 1
                    continue
                rows = {str(c["chunk_id"]): c for c in by_doc[s]}
                try:
                    plan = pass0_batches(by_doc[s], ext, head_len=head_len_of(s), planner=planner)
                except ValueError:  # production would drop an over-budget chunk: not a clean item source
                    sel.census["doc_plan_overflow"] += 1
                    continue
                ok: list[tuple[int, list[Mapping[str, Any]]]] = []
                for bi, ids in enumerate(plan):
                    b = [rows[i] for i in ids]
                    why = batch_reject_reason(b, d, min_chunks=min_chunks)
                    sel.census[f"batch_{why or 'ok'}"] += 1
                    if why is None:
                        ok.append((bi, b))
                sel.census["doc_considered"] += 1
                if ok:
                    cell.append((s, ok))
            cells[t] = cell

        def pref(s: str, bi: int, b: list[Mapping[str, Any]]) -> tuple[int, int, str]:
            return (-len(b), sum(map(is_empty_candidate, b)), _h(seed, "batch", s, bi))

        need = {t: int(quotas[t]) for t in topics}
        used: set[str] = set()
        picks: list[dict[str, Any]] = []
        # 1. the empty-expected-bearing batch(es)
        eb = sorted(
            (
                (-len(b), sum(map(is_empty_candidate, b)), _h(seed, "ebatch", lg, s, bi), t, s, bi, b)
                for t in topics
                if need[t] > 0
                for s, ok in cells[t]
                for bi, b in ok
                if any(map(is_empty_candidate, b))
            ),
            key=lambda x: x[:3],
        )
        for *_k, t, s, bi, b in eb:
            if len([p for p in picks if p["empty_slot"]]) >= empty_batches_per_language:
                break
            if s in used or need[t] <= 0:
                continue
            picks.append(_batch_pick(s, bi, b, docs, t, empty_slot=True))
            used.add(s)
            need[t] -= 1
        if len(picks) < empty_batches_per_language:
            sel.shortfall[f"{lg}/empty_batch"] = empty_batches_per_language - len(picks)
        # 1b. a table-bearing batch (C2: >= 1 table-borne fact per language), unless one is already in
        if table_batch and not any(p["table_chunks"] for p in picks):
            tb = sorted(
                (
                    (-len(b), sum(map(is_empty_candidate, b)), _h(seed, "tbatch", lg, s, bi), t, s, bi, b)
                    for t in topics
                    if need[t] > 0
                    for s, ok in cells[t]
                    if s not in used
                    for bi, b in ok
                    if any(c["kind"] == "table" for c in b)
                ),
                key=lambda x: x[:3],
            )
            if tb:
                *_k, t, s, bi, b = tb[0]
                picks.append(_batch_pick(s, bi, b, docs, t, empty_slot=False))
                used.add(s)
                need[t] -= 1
            else:
                sel.shortfall[f"{lg}/table_batch"] = 1
        # 2. the normal batches: each doc's best batch, docs ranked by that batch's preference
        for t in topics:
            ranked: list[tuple[tuple[int, int, str], str, tuple[int, list[Mapping[str, Any]]]]] = []
            for s, ok in cells[t]:
                if s in used:
                    continue
                best = min(ok, key=lambda x, s=s: pref(s, *x))
                ranked.append((pref(s, *best), s, best))
            ranked.sort(key=lambda r: (r[0], r[1]))
            taken = 0
            for _p, s, (bi, b) in ranked:
                if taken >= need[t]:
                    break
                picks.append(_batch_pick(s, bi, b, docs, t, empty_slot=False))
                used.add(s)
                taken += 1
            if taken < need[t]:
                sel.shortfall[f"{lg}/{t}"] = need[t] - taken
            for _p, s, (bi, b) in [r for r in ranked if r[1] not in used][:reserve_per_cell]:
                sel.reserve.append(_batch_pick(s, bi, b, docs, t, empty_slot=False))
        picks.sort(key=lambda p: (topics.index(p["topic"]), p["doc_sha256"]))
        sel.picks.extend(picks)
    assert_no_shared_group({p["doc_sha256"] for p in sel.picks}, docs)
    return sel


def _batch_pick(
    s: str,
    bi: int,
    batch: Sequence[Mapping[str, Any]],
    docs: Mapping[str, Mapping[str, Any]],
    topic: str,
    *,
    empty_slot: bool,
) -> dict[str, Any]:
    d = docs[s]
    return {
        "item_id": f"x-{d['language']}-{topic}-{s[:12]}-b{bi:03d}",
        "doc_sha256": s,
        "doc_id": str(batch[0]["doc_id"]),
        "language": d["language"],
        "topic": topic,
        "source_type": d["source_type"],
        "group": d.get("group"),
        "batch_index": bi,
        "size": len(batch),
        "chunk_ids": [str(c["chunk_id"]) for c in batch],
        "seqs": [int(c["seq"]) for c in batch],
        "table_chunks": sum(1 for c in batch if c["kind"] == "table"),
        "empty_candidates": [str(c["chunk_id"]) for c in batch if is_empty_candidate(c)],
        "empty_slot": empty_slot,
    }


# ------------------------------------------------------------------------------------ generate


def select_generate_pools(
    chunks: Sequence[Mapping[str, Any]],
    docs: Mapping[str, Mapping[str, Any]],
    *,
    seed: str,
    split: Mapping[str, float] = DEFAULT_SPLIT,
    min_chunks: int = 3,
) -> dict[str, list[dict[str, Any]]]:
    """Evidence pools for question authoring, keyed ``"<language>/<topic>"``: WHOLE documents
    (candidates only), each with its count of retrievable text/table chunks in the doc's language
    (>= ``min_chunks``), in seeded order. Authors draw point items from one doc and synthesis
    items from 2+ docs of one pool; the no-shared-group assertion covers each pool."""
    n: Counter[str] = Counter()
    tok: Counter[str] = Counter()
    for c in chunks:
        s = str(c["doc_sha256"])
        d = docs.get(s)
        if d is None:
            continue
        if (
            c["kind"] in ELIGIBLE_KINDS
            and c["retrievable"]
            and c["language"] == d["language"]
            and not _on_ocr_page(c, d)
        ):
            n[s] += 1
            tok[s] += int(c["token_count"] or 0)
    first_id = {str(c["doc_sha256"]): str(c["doc_id"]) for c in chunks}
    pools: dict[str, list[dict[str, Any]]] = {}
    for lg in LANGUAGES:
        for t in (t for t in TOPIC_ORDER if t in split):
            members = sorted(
                (s for s, d in docs.items() if doc_ok(d, [t]) and d["language"] == lg and n[s] >= min_chunks),
                key=lambda s: _h(seed, "pool", lg, t, s),
            )
            assert_no_shared_group(members, docs)
            pools[f"{lg}/{t}"] = [
                {"doc_sha256": s, "doc_id": first_id[s], "retrievable_chunks": n[s], "tokens": tok[s]}
                for s in members
            ]
    return pools


# ------------------------------------------------------------------------------- feasibility


def feasibility(
    chunks: Sequence[Mapping[str, Any]],
    docs: Mapping[str, Mapping[str, Any]],
    *,
    seed: str,
    per_language: int = 24,
    gen_per_language: int = 30,
    max_per_doc: int = 3,
    split: Mapping[str, float] = DEFAULT_SPLIT,
) -> dict[str, Any]:
    """Counts-only proof that the quotas fit a chunk table: per (language, topic) the docs, the
    scorable normal / empty-candidate chunks, the cap-limited ceiling sum(min(cap, n_doc)), the
    quota and margin = ceiling / quota; plus the generate pool sizes against the per-topic question
    counts; plus an actual seeded ``select_extract`` run and its shortfall."""
    by_doc: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for c in chunks:
        by_doc[str(c["doc_sha256"])].append(c)
    q = largest_remainder(per_language, split)
    gq = largest_remainder(gen_per_language, split)
    cells: dict[str, Any] = {}
    for lg in LANGUAGES:
        for t in (t for t in TOPIC_ORDER if t in split):
            ds = [
                s
                for s, d in docs.items()
                if doc_ok(d, [t])
                and d["language"] == lg
                and s in by_doc
                and d["source_type"] not in INELIGIBLE_SOURCE_TYPES
            ]
            normal = empty = ceiling = 0
            for s in ds:
                ok = [c for c in by_doc[s] if scorable(c, docs[s])]
                ne = sum(
                    1
                    for c in ok
                    if c["token_count"] >= MIN_TOKENS_EMPTY
                    and boilerplate_score(str(c["text"])) >= BOILERPLATE_THRESHOLD
                )
                nn = sum(
                    1
                    for c in ok
                    if c["token_count"] >= MIN_TOKENS_NORMAL
                    and boilerplate_score(str(c["text"])) < BOILERPLATE_THRESHOLD
                )
                normal += nn
                empty += ne
                ceiling += min(max_per_doc, nn + ne)
            cells[f"{lg}/{t}"] = {
                "docs": len(ds),
                "scorable_normal": normal,
                "empty_candidates": empty,
                "cap_ceiling": ceiling,
                "extract_quota": q[t],
                "extract_margin": round(ceiling / q[t], 2) if q[t] else None,
            }
    pools = select_generate_pools(chunks, docs, seed=seed, split=split)
    for k, v in pools.items():
        t = k.split("/")[1]
        cells[k].update(
            pool_docs=len(v),
            pool_chunks=sum(x["retrievable_chunks"] for x in v),
            generate_questions=gq[t],
        )
    sel = select_extract(
        chunks,
        docs,
        seed=seed,
        per_language=per_language,
        split=split,
        max_per_doc=max_per_doc,
        with_context=False,
    )
    return {
        "seed": seed,
        "extract_quotas": q,
        "empty_quotas": sel.empty_quotas["en"],
        "generate_question_quotas": gq,
        "cells": cells,
        "selection_counts": sel.counts(),
        "selection_distinct_docs": dict(
            sorted(
                Counter(
                    f"{p['language']}/{p['topic']}" for p in {p["doc_sha256"]: p for p in sel.picks}.values()
                ).items()
            )
        ),
        "selection_shortfall": sel.shortfall,
    }


def _load_chunks(p: Path) -> list[dict[str, Any]]:
    with p.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="packbuilder.select")
    ap.add_argument("cmd", choices=["feasibility"])
    ap.add_argument("--candidates", type=Path, required=True)
    ap.add_argument("--chunks", type=Path, required=True)
    ap.add_argument("--seed", default="kmeval-v1")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    docs = {d["doc_sha256"]: d for d in json.loads(a.candidates.read_text(encoding="utf-8"))["docs"]}
    res = feasibility(_load_chunks(a.chunks), docs, seed=a.seed)
    a.out.write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
    json.dump(res, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
