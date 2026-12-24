"""The calibration arms of construct (1): the KNOWN-BAD planted arm and the silver ladder.

Both are synthesized OUTPUTS (owner R-139-13): they are built from the retriever's captured kept lists after the fact.
No query, no retrieval call and no model input is touched.

KNOWN-BAD (``build_known_bad``): in each query's kept list, ``share`` (0.5) of the chunks — positions drawn by a seeded
generator, count rounded half up — are replaced IN PLACE (same rank) by chunks the same retriever returned for a query
about ANOTHER document. A donor chunk is eligible for a recipient query when

* the donor query is not the recipient, and their anchor documents (the documents of their silver judgments) share
  nothing, format twins included (:func:`ctxrel.pack.doc_key`: ``x.txt`` and its scan ``x.pdf`` are one document);
* the donor chunk's own document is none of the recipient's anchor or kept documents (twins included);
* the chunk is not already in the recipient's list, by id or by normalised text.

Donors come from queries of the recipient's own language-pair stratum when that pool is large enough (so a planted
chunk is not detectable by its language alone); otherwise the pool is widened to every stratum and the plant row says
so. A recipient with too few donors REFUSES the arm (it is never planted lighter than the card states).

SILVER LADDER (``build_silver_arm``): each silver-judged chunk (grade 3 or 2) with, beside it, one "random" chunk for
the same question drawn by the donor rule — the known-good ladder grade 3 > grade 2 > random.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ctxrel.pack import KeptChunk, KeptList, doc_key, require_local_only
from ctxrel.view import normalise
from km.common.jsonl import read_jsonl


class ArmRefused(RuntimeError):
    """The arm cannot be built as specified (too few eligible donor chunks)."""


@dataclass(frozen=True)
class Plant:
    """One planted chunk (ids only — the manifest never carries text)."""

    qid: str
    rank: int
    replaced_chunk_id: str
    donor_qid: str
    donor_chunk_id: str
    donor_rank: int
    #: the donor came from another language-pair stratum (the recipient's own had too few eligible chunks)
    widened: bool
    #: the recipient has no anchor document (an owner-bank question): only the kept-document rule screened the donor
    anchor_free: bool = False


def plant_count(k: int, share: float) -> int:
    """How many of ``k`` kept chunks are replaced: ``k * share`` rounded half up."""
    if not 0.0 < share <= 1.0:
        raise ValueError("share must be in (0, 1]")
    return int(math.floor(k * share + 0.5))


def _rng(seed: int, *parts: str) -> random.Random:
    h = hashlib.sha256("|".join([str(seed), *parts]).encode("utf-8")).hexdigest()
    return random.Random(int(h[:16], 16))


def _keys(docs: frozenset[str] | set[str], key: Callable[[str], str] = doc_key) -> set[str]:
    return {key(d) for d in docs}


def donor_pool(
    recipient: KeptList,
    lists: Sequence[KeptList],
    anchors: Mapping[str, frozenset[str]],
    *,
    same_pair: bool,
    key: Callable[[str], str] = doc_key,
) -> list[tuple[str, KeptChunk]]:
    """Every (donor qid, chunk) eligible for ``recipient``, sorted by (qid, chunk id); one entry per chunk id.
    ``key`` is the document identity the rule compares by — :func:`ctxrel.pack.doc_key` for every arm; the exact
    path only in :func:`widening_causes`, to ask what the stem rule itself excluded."""
    r_anchor = _keys(set(anchors.get(recipient.qid, frozenset())), key)
    r_docs = r_anchor | _keys({c.doc for c in recipient.chunks}, key)
    r_ids = {c.chunk_id for c in recipient.chunks}
    r_texts = {normalise(c.text) for c in recipient.chunks}
    out: dict[str, tuple[str, KeptChunk]] = {}
    for d in sorted(lists, key=lambda x: x.qid):
        if d.qid == recipient.qid or (same_pair and d.pair != recipient.pair):
            continue
        if r_anchor & _keys(set(anchors.get(d.qid, frozenset())), key):
            continue
        for c in d.ranked():
            if key(c.doc) in r_docs or c.chunk_id in r_ids or c.chunk_id in out:
                continue
            text = normalise(c.text)
            if not text or text in r_texts:
                continue
            out[c.chunk_id] = (d.qid, c)
    return [out[k] for k in sorted(out, key=lambda k: (out[k][0], k))]


def _draw_donors(
    recipient: KeptList,
    lists: Sequence[KeptList],
    anchors: Mapping[str, frozenset[str]],
    n: int,
    rng: random.Random,
) -> tuple[list[tuple[str, KeptChunk]], bool]:
    pool = donor_pool(recipient, lists, anchors, same_pair=True)
    widened = False
    if len(pool) < n:
        pool = donor_pool(recipient, lists, anchors, same_pair=False)
        widened = True
    if len(pool) < n:
        raise ArmRefused(
            f"{recipient.qid}: {n} donor chunk(s) needed, {len(pool)} eligible (after widening to every stratum)"
        )
    picked: list[tuple[str, KeptChunk]] = []
    seen_text: set[str] = set()
    for qid, c in rng.sample(pool, len(pool)):
        t = normalise(c.text)
        if t in seen_text:
            continue
        seen_text.add(t)
        picked.append((qid, c))
        if len(picked) == n:
            return picked, widened
    raise ArmRefused(f"{recipient.qid}: fewer than {n} donor chunks with distinct text")


def build_known_bad(
    lists: Sequence[KeptList],
    anchors: Mapping[str, frozenset[str]],
    *,
    seed: int,
    share: float = 0.5,
) -> tuple[list[KeptList], list[Plant]]:
    """The planted arm and its manifest. Deterministic in (lists as a set, anchors, seed, share); the output keeps the
    input's list order; what is planted into a query never depends on that order."""
    out: list[KeptList] = []
    plants: list[Plant] = []
    for lst in lists:
        ranked = list(lst.ranked())
        n = plant_count(len(ranked), share)
        if n == 0:
            out.append(lst)
            continue
        rng = _rng(seed, "known-bad", lst.qid)
        positions = sorted(rng.sample(range(len(ranked)), n))
        donors, widened = _draw_donors(lst, lists, anchors, n, rng)
        for pos, (dqid, dc) in zip(positions, donors, strict=True):
            old = ranked[pos]
            ranked[pos] = KeptChunk(chunk_id=dc.chunk_id, doc=dc.doc, rank=old.rank, text=dc.text)
            plants.append(
                Plant(
                    lst.qid,
                    old.rank,
                    old.chunk_id,
                    dqid,
                    dc.chunk_id,
                    dc.rank,
                    widened,
                    anchor_free=not anchors.get(lst.qid),
                )
            )
        by_rank = {c.rank: c for c in ranked}
        out.append(lst.with_chunks([by_rank[c.rank] for c in lst.chunks]))
    return out, plants


def widening_causes(
    lists: Sequence[KeptList], anchors: Mapping[str, frozenset[str]], plants: Sequence[Plant]
) -> dict[str, Any]:
    """Why each widened recipient's own language-pair pool was too small (review r1, finding 16).

    ``document_key_rule`` — under the EXACT document paths the same-pair pool would have held enough donors, so the
    stem rule (:func:`ctxrel.pack.doc_key`: format twins, but also unrelated documents that are merely named alike,
    ``index.html``) is what emptied it; ``small_stratum`` — the pool is too small even then. Counts of recipients."""
    need: dict[str, int] = {}
    for pl in plants:
        if pl.widened:
            need[pl.qid] = need.get(pl.qid, 0) + 1
    by_q = {x.qid: x for x in lists}
    causes = {"document_key_rule": 0, "small_stratum": 0}
    for qid in sorted(need):
        exact = donor_pool(by_q[qid], lists, anchors, same_pair=True, key=str)
        causes["document_key_rule" if len(exact) >= need[qid] else "small_stratum"] += 1
    return {
        "recipients_widened": len(need),
        "plants_widened": sum(need.values()),
        "by_cause": causes,
    }


def doc_key_audit(
    lists: Sequence[KeptList], anchors: Mapping[str, frozenset[str]]
) -> dict[str, int]:
    """How often the document key (the file stem) stands for more than one path among the kept and anchor
    documents, and how often those paths share the whole file NAME — which a format twin never does (a twin differs
    in its extension), so that count is alike-named unrelated documents the donor rule treats as one."""
    paths: dict[str, set[str]] = {}
    for d in {c.doc for x in lists for c in x.chunks} | {d for v in anchors.values() for d in v}:
        paths.setdefault(doc_key(d), set()).add(d)
    several = {k: v for k, v in paths.items() if len(v) > 1}
    same_name = 0
    for v in several.values():
        names = [PurePosixPath(d).name.lower() for d in v]
        same_name += int(len(set(names)) < len(names))
    return {
        "doc_keys": len(paths),
        "keys_with_several_paths": len(several),
        "keys_with_one_file_name_on_several_paths": same_name,
    }


# ------------------------------------------------------------------------------------------------ the silver ladder


@dataclass(frozen=True)
class SilverChunk:
    """A silver-judged chunk with its text resolved (the calibration's capture step joins the pack's judgment to the
    chunk it sits in).

    ``span_whole`` is the capture's record of whether the silver judgment's SPAN sits whole inside this one chunk
    (True), is split over a chunk boundary (False), or was not recorded (None). The silver grade was made on the
    span, not on the chunk: where the span is split, the chunk may truly deserve a lower grade than the silver one,
    so ``plan`` counts the three cases and the card names the threat (review r1, finding 10)."""

    qid: str
    grade: int
    chunk_id: str
    doc: str
    text: str
    span_whole: bool | None = None


@dataclass(frozen=True)
class SilverItem:
    """One ladder unit: a question and a passage of class ``g3`` / ``g2`` / ``random``."""

    qid: str
    query: str
    language: str
    pair: str
    cls: str
    source_chunk_id: str
    text: str


def build_silver_arm(
    silver_chunks: Sequence[SilverChunk],
    lists: Sequence[KeptList],
    anchors: Mapping[str, frozenset[str]],
    *,
    seed: int,
) -> list[SilverItem]:
    """The ladder: every grade-3 / grade-2 silver chunk, and per silver chunk ONE random chunk for the same question
    (the donor rule of the planted arm, so a random chunk is never from the question's own documents). Sorted by
    (qid, class, chunk id)."""
    by_q = {lst.qid: lst for lst in lists}
    items: list[SilverItem] = []
    per_q: dict[str, list[SilverChunk]] = {}
    for sc in silver_chunks:
        if sc.grade not in (2, 3):
            raise ValueError(f"{sc.qid}: a silver ladder chunk is grade 2 or 3, got {sc.grade}")
        if sc.qid not in by_q:
            raise ValueError(f"{sc.qid}: a silver chunk for a query with no kept list")
        per_q.setdefault(sc.qid, []).append(sc)
    for qid in sorted(per_q):
        lst = by_q[qid]
        mine = sorted(per_q[qid], key=lambda s: (s.chunk_id, s.grade))
        seen: set[str] = set()
        kept_silver: list[SilverChunk] = []
        for sc in mine:
            t = normalise(sc.text)
            if not t or t in seen:
                continue
            seen.add(t)
            kept_silver.append(sc)
            items.append(
                SilverItem(
                    qid, lst.query, lst.language, lst.pair, f"g{sc.grade}", sc.chunk_id, sc.text
                )
            )
        # the question's own silver chunks are part of "its documents" for the donor rule
        shadow = lst.with_chunks(
            [
                *lst.chunks,
                *(
                    KeptChunk(sc.chunk_id, sc.doc, 10_000 + i, sc.text)
                    for i, sc in enumerate(kept_silver)
                    if sc.chunk_id not in {c.chunk_id for c in lst.chunks}
                ),
            ]
        )
        rng = _rng(seed, "silver-random", qid)
        donors, _ = _draw_donors(shadow, lists, anchors, len(kept_silver), rng)
        for _, dc in donors:
            items.append(
                SilverItem(qid, lst.query, lst.language, lst.pair, "random", dc.chunk_id, dc.text)
            )
    return sorted(items, key=lambda it: (it.qid, it.cls, it.source_chunk_id))


# ------------------------------------------------------------------------------------------------ files


def _read_rows(path: Path) -> list[dict[str, Any]]:
    """Every row of a JSONL file. A row ends at "\\n" and nowhere else (``km.common.jsonl``, OI-740): corpus text
    written with ``ensure_ascii=False`` carries U+2028 / U+2029 / U+0085 raw inside a string value."""
    return read_jsonl(path)


def _write_rows(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def dump_silver_chunks(path: Path, chunks: Sequence[SilverChunk]) -> None:
    """Silver chunks carry corpus text: ``local-only`` paths only."""
    require_local_only(path)
    _write_rows(path, [asdict(c) for c in chunks])


def load_silver_chunks(path: Path) -> list[SilverChunk]:
    return [
        SilverChunk(
            str(r["qid"]),
            int(r["grade"]),
            str(r["chunk_id"]),
            str(r["doc"]),
            str(r["text"]),
            None if r.get("span_whole") is None else bool(r["span_whole"]),
        )
        for r in _read_rows(path)
    ]


def dump_ladder(path: Path, items: Sequence[SilverItem]) -> None:
    require_local_only(path)
    _write_rows(path, [asdict(it) for it in items])


def load_ladder(path: Path) -> list[SilverItem]:
    return [SilverItem(**{k: str(v) for k, v in r.items()}) for r in _read_rows(path)]


def dump_plants(path: Path, plants: Sequence[Plant]) -> None:
    """The plant manifest holds ids and ranks only (no text), so it may sit beside the run's reports."""
    _write_rows(path, [asdict(p) for p in plants])


def load_plants(path: Path) -> list[Plant]:
    return [
        Plant(
            str(r["qid"]),
            int(r["rank"]),
            str(r["replaced_chunk_id"]),
            str(r["donor_qid"]),
            str(r["donor_chunk_id"]),
            int(r["donor_rank"]),
            bool(r["widened"]),
            bool(r.get("anchor_free", False)),
        )
        for r in _read_rows(path)
    ]
