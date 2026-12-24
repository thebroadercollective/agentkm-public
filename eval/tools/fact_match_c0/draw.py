#!/usr/bin/env python3
"""W1 C0 — the matcher's CALIBRATION PACK: seeded draw + blind label inputs (OI-487, lane M row M2).

Plan: eval/reports/session-108/lanes/m/PLAN.txt row M2 + folds r1/r2/r3; owner rulings R-108-17 (the pack is
COMMITTED under eval/silver/fact-match-c0/) and R-108-24 (judge option 1b).

Cells drawn here (task x population x language):
  FM-S  fact-match, Fable silver <-> extractor       en, ru, zh, de
  AI-X  attribute identity, extractor <-> extractor  en, ru, zh, de   (half same-chunk re-sightings = W4 shape,
                                                                      half cross-chunk same-entity pairs = W5 shape)
  FM-G  synthetic gold <-> extractor — DEFERRED: the frozen t1diag predictions were produced under lane D's extract
        staging defect (claims ending one past the chunk end dropped); FM-G is drawn from lane D's post-fix re-run
        when it exists (recorded in the manifest). SINCE PREREG revision 3 (session 136): --g-pack (draw_g.py).

Pinned draw rules (PLAN M2, r2 NEW-1/NEW-2):
  * 200 pairs per cell = 40 % MATCH-state / 20 % UNDECIDED-boundary / 40 % NO_MATCH-state;
  * ONE pair per UNIT (FM-S: silver fact; AI-X same-chunk: chunk; AI-X cross-chunk: entity group) and at most ONE
    pair per CHUNK PER STRATUM; anchor-fail (non-overlapping) pairs are never drawn for FM-S;
  * states: FM-S by km.claims.fact_match tier 1 under policy S (no embedder); AI-X by attribute-label cosine
    tertiles of the cell's candidate pool (the prototype tier-2 state) with every qualifier-veto pair NO_MATCH-state;
  * split by sha256 parity of the SPLIT UNIT (km.claims.fact_match.split_side): chunk (FM-S, AI-X same-chunk),
    entity group (AI-X cross-chunk);
  * ~5 % canaries per cell (identical pairs = SAME; foreign-document corruptions of drawn MATCH-state pairs =
    DIFFERENT), flagged in pairs.jsonl, invisible to labellers;
  * the draw REFUSES (named) when a stratum cannot be filled.
Every pair carries its stratum, pool size and inverse-probability weight.

Model calls: attribute-label embeddings for AI-X only, through km.common.llm (km-embed-text-ingestion behind the
engine-root door of km.claims.fact_match.GatewayEmbedder, 62 labels per request, cache busted, FANNED OUT over
--fanout threads with the peak in-flight count printed — OI-390; embeds are dispatcher-exempt). No DB.

Usage:  PYTHONPATH=src:eval/tools python eval/tools/fact_match_c0/draw.py --out eval/silver/fact-match-c0

C1 (PREREG-w1-matcher revision 2; session-117 lane R1 PLAN row R1.1 (c); W9-A item A-11) — the FRESH, ALL-HELD-OUT
FM-S pack the revision-2 S matcher is read on ONCE:
        PYTHONPATH=src:eval/tools python eval/tools/fact_match_c0/draw.py --c1-pack <C1 source dir> --out <C1 pack dir>
  * source = ONE self-contained silver pack directory (sample-chunks.jsonl + pipeline-claims.jsonl + the Fable silver,
    silver-final.jsonl or a pass1/ directory of *.jsonl — the r1 PLAN's "sample-chunks + pipeline-claims + silver");
  * REFUSES (named, nothing written) when the source carries ANY spent passage — through lane C1X's five doors BY IMPORT
    (spent_door; fail-closed: the module must import and be the module of record by sha256): by chunk id, by
    identical text, by a spent quote, by a spent claim span, or as a NEAR-DUPLICATE (symmetric char-12-gram shingle
    containment >= 0.3 with one silver text — C0 ids are mostly dead after re-chunking) — so a C1 pair can never share a
    passage with a spent pair (C0's both halves and every other silver pack are excluded);
  * FM-S only (S needs no embedder, r1 PLAN p08), strata by the SHIPPED revision-2 policy S, seed C1_SEED (!= 108),
    allocation C1_QUOTA per language (100 MATCH / 50 UNDECIDED / 140 NO_MATCH, a revision-2 departure from 40/20/40)
    + C1_CANARIES canaries, one pair per silver fact, at most one pair per chunk per stratum;
  * every pair (canaries included) is stamped split = "heldout" (a revision-2 departure from §2's split_side parity:
    C1 has no dev half); read_calibration / judge_input take --all-heldout and refuse any other split.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from km.claims import fact_match as fm
from km.claims import fact_match_arms as arms

REPO = Path(__file__).resolve().parents[3]
MAIN = Path(
    "/home/user/source/agentkm"
)  # gitignored spot-check / w8-5 pass rows live in the main checkout
SEED = 108
CELL_PAIRS = 200
ALLOCATION = {"MATCH": 0.40, "UNDECIDED": 0.20, "NO_MATCH": 0.40}
STRATA_ORDER = ("MATCH", "NO_MATCH", "UNDECIDED")  # scarcest first
CANARIES_PER_CELL = 10
SHARD_SIZE = 60
PER_UNIT_CAP = 6  # AI-X raw candidates kept per unit before the embedding cap
LANGS = ("en", "ru", "zh", "de")
#: C1 (PREREG-w1-matcher revision 2): seed, per-language stratum quotas and canaries (r1 PLAN R1.1 (c) SIZE)
C1_SEED = 118
C1_QUOTA = {"MATCH": 100, "UNDECIDED": 50, "NO_MATCH": 140}
C1_CANARIES = 10
C0_PACK = REPO / "eval/silver/fact-match-c0"


class DrawRefused(RuntimeError):
    """A named refusal: a stratum could not be filled under the pinned rules."""


@dataclass
class Candidate:
    unit_id: str
    chunk_id: str
    stratum: str
    row_a: dict
    row_b: dict
    source: str
    extra: dict = field(default_factory=dict)
    #: the dev/held-out SPLIT unit (r1 M-1): chunk for FM-S and AI-X same-chunk, entity group for AI-X
    #: cross-chunk; None = the unit itself
    split_unit: str | None = None


@dataclass
class Pair:
    pair_id: str
    cell: str
    task: str
    population: str
    language: str
    stratum: str
    unit_id: str
    split_unit: str
    split: str
    chunk_id: str
    chunk_id_b: str | None
    row_a: dict
    row_b: dict
    source: str
    pool_units: int
    weight: float
    canary: str | None = None
    extra: dict = field(default_factory=dict)


def _pid(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------------------------ the allocation


def quotas(n: int = CELL_PAIRS) -> dict[str, int]:
    q = {s: int(round(n * f)) for s, f in ALLOCATION.items()}
    q["UNDECIDED"] = n - q["MATCH"] - q["NO_MATCH"]
    return q


def allocate(
    cands: Sequence[Candidate],
    rng: random.Random,
    n: int = CELL_PAIRS,
    *,
    per_chunk_per_stratum: bool = True,
    quota: dict[str, int] | None = None,
) -> list[tuple[Candidate, int]]:
    """Pick pairs under the pinned rules: one per unit, at most one per (chunk, stratum), stratum quotas.

    ``per_chunk_per_stratum=False`` only for the AI-X CROSS-CHUNK half, whose independence unit is the ENTITY
    GROUP (one pair per group is already enforced) — a pair spans two chunks there, so the chunk rule has no
    single chunk to bind and would only starve the draw (M2 draw-time finding, recorded in the manifest).

    ``quota`` (C1, PREREG revision 2) replaces the 40/20/40 split of ``n`` by explicit per-stratum counts.

    Returns (candidate, pool_units_of_its_stratum). Refuses when a stratum cannot be filled."""
    by_stratum: dict[str, list[Candidate]] = defaultdict(list)
    for c in cands:
        by_stratum[c.stratum].append(c)
    used_units: set[str] = set()
    out: list[tuple[Candidate, int]] = []
    for stratum in STRATA_ORDER:
        want = (quota if quota is not None else quotas(n))[stratum]
        pool = sorted(by_stratum.get(stratum, []), key=lambda c: (c.unit_id, c.row_b.get("id", "")))
        rng.shuffle(pool)
        pool_units = len({c.unit_id for c in pool})
        used_chunks: set[str] = set()
        got = 0
        for c in pool:
            if got == want:
                break
            if c.unit_id in used_units or (per_chunk_per_stratum and c.chunk_id in used_chunks):
                continue
            used_units.add(c.unit_id)
            used_chunks.add(c.chunk_id)
            out.append((c, pool_units))
            got += 1
        if got < want:
            raise DrawRefused(
                f"stratum {stratum}: {got} of {want} under one-per-unit / one-per-chunk (pool units {pool_units})"
            )
    return out


def make_pairs(
    cell: str,
    task: str,
    population: str,
    language: str,
    picked: list[tuple[Candidate, int]],
    *,
    split: str | None = None,
) -> list[Pair]:
    """``split`` None = §2's sha-parity split_side of the split unit (C0); C1 passes "heldout" (PREREG revision 2)."""
    drawn = Counter(c.stratum for c, _ in picked)
    out = []
    for c, pool_units in picked:
        out.append(
            Pair(
                pair_id=_pid(
                    cell,
                    c.unit_id,
                    c.chunk_id,
                    json.dumps(c.row_a, sort_keys=True),
                    json.dumps(c.row_b, sort_keys=True),
                ),
                cell=cell,
                task=task,
                population=population,
                language=language,
                stratum=c.stratum,
                unit_id=c.unit_id,
                split_unit=c.split_unit or c.unit_id,
                split=split or fm.split_side(c.split_unit or c.unit_id),
                chunk_id=c.chunk_id,
                chunk_id_b=c.extra.get("chunk_id_b"),
                row_a=c.row_a,
                row_b=c.row_b,
                source=c.source,
                pool_units=pool_units,
                weight=round(pool_units / drawn[c.stratum], 6),
                extra={k: v for k, v in c.extra.items() if k != "chunk_id_b"},
            )
        )
    return out


def canaries(
    cell: str,
    pairs: Sequence[Pair],
    pool: Sequence[tuple[str, fm.Side]],
    doc_of: dict[str, str],
    corrupt_field: arms.Field,
    rng: random.Random,
    k: int = CANARIES_PER_CELL,
) -> list[Pair]:
    """k/2 identical pairs (known SAME) + k/2 foreign-document corruptions of MATCH-state pairs (known DIFFERENT)."""
    src = sorted((p for p in pairs if p.stratum == "MATCH"), key=lambda p: p.pair_id)
    rng.shuffle(src)
    out = []
    half = k // 2
    for p in src[:half]:
        out.append(
            Pair(
                **{
                    **asdict(p),
                    "pair_id": _pid(p.pair_id, "canary-same"),
                    "row_b": dict(p.row_a),
                    "stratum": "CANARY",
                    "canary": "SAME",
                    "weight": 0.0,
                }
            )
        )
    for p in src[half : 2 * half]:
        side = fm.Side(
            p.row_b["entity"],
            p.row_b["attribute"],
            p.row_b["value_raw"],
            quote=p.row_b.get("quote"),
        )
        bad = arms.foreign(
            side, corrupt_field, pool=pool, doc_id=doc_of.get(p.chunk_id, "?"), rng=rng
        )
        row_b = {
            **p.row_b,
            "entity": bad.entity,
            "attribute": bad.attribute,
            "value_raw": bad.value_raw,
        }
        out.append(
            Pair(
                **{
                    **asdict(p),
                    "pair_id": _pid(p.pair_id, "canary-diff"),
                    "row_b": row_b,
                    "stratum": "CANARY",
                    "canary": "DIFFERENT",
                    "weight": 0.0,
                }
            )
        )
    if len(out) < k:
        raise DrawRefused(f"{cell}: only {len(out)} canaries of {k}")
    return out


# ------------------------------------------------------------------------------ labeller inputs


def _missing(chunk_id: str) -> str:
    raise DrawRefused(f"chunk {chunk_id} has no text in the pack")


def label_shards(
    pairs: Sequence[Pair], chunks: dict[str, str], labeller: str, seed: int
) -> list[list[dict]]:
    """Blind shards for ONE labeller: neutral A/B rows (order swapped per pair, per labeller), the chunk id(s)
    whose text is in chunks.jsonl (kept out of the shards to hold the pack small), the task — never the stratum,
    state, canary flag, producer or split."""
    rng = random.Random(f"{seed}-{labeller}")
    order = sorted(pairs, key=lambda p: p.pair_id)
    rng.shuffle(order)
    rows = []
    for p in order:
        a, b = (p.row_a, p.row_b) if rng.random() < 0.5 else (p.row_b, p.row_a)
        strip = lambda r: {k: r.get(k) for k in ("entity", "attribute", "value_raw", "quote")}  # noqa: E731
        row: dict[str, Any] = {
            "pair_id": p.pair_id,
            "task": p.task,
            "language": p.language,
            "chunk_id": p.chunk_id if p.chunk_id in chunks else _missing(p.chunk_id),
            "row_A": strip(a),
            "row_B": strip(b),
        }
        if p.chunk_id_b:
            row["chunk_id_B"] = p.chunk_id_b if p.chunk_id_b in chunks else _missing(p.chunk_id_b)
        rows.append(row)
    return [rows[i : i + SHARD_SIZE] for i in range(0, len(rows), SHARD_SIZE)]


# ------------------------------------------------------------------------------ loaders


def _jl(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _dir(d: Path) -> list[dict]:
    out: list[dict] = []
    for p in sorted(d.glob("*.jsonl")):
        out.extend(_jl(p))
    return out


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@dataclass
class Pack:
    name: str
    chunks: dict[str, dict]  # chunk_id -> {text, language, doc_id}
    silver: list[dict]
    claims: list[dict]
    files: list[Path]


def load_packs() -> list[Pack]:
    s = REPO / "eval/silver"
    packs = []
    for name in ("fable-real", "strata-efinal", "strata-tranche2"):
        files = [
            s / name / f
            for f in ("sample-chunks.jsonl", "silver-final.jsonl", "pipeline-claims.jsonl")
        ]
        ch = {c["chunk_id"]: c for c in _jl(files[0])}
        packs.append(Pack(name, ch, _jl(files[1]), _jl(files[2]), files))
    # zh needs strata-w8-5 (G.6a, pass-1 rows only; its score is held) and the zh spot pack; de the de spot pack
    w85 = s / "strata-w8-5"
    ch85 = {c["chunk_id"]: c for c in _jl(w85 / "sample-chunks.jsonl")}
    ch85 = {k: v for k, v in ch85.items() if v.get("language") == "zh"}
    packs.append(
        Pack(
            "strata-w8-5(zh,pass1)",
            ch85,
            _dir(MAIN / "eval/silver/strata-w8-5/pass1"),
            _jl(w85 / "pipeline-claims.jsonl"),
            [w85 / "sample-chunks.jsonl", w85 / "pipeline-claims.jsonl"],
        )
    )
    for sc, lang in (("de-2026-09-10", "de"), ("zh-2026-09-22", "zh")):
        b = MAIN / "eval/silver/spot-check" / sc
        ch = {c["chunk_id"]: {**c, "language": lang} for c in _dir(b / "pass1-input")}
        claims = [c for c in _jl(b / "chunk-claims.jsonl") if c["chunk_id"] in ch]
        packs.append(
            Pack(f"spot-{lang}(pass1)", ch, _dir(b / "pass1"), claims, [b / "chunk-claims.jsonl"])
        )
    return packs


def _row(r: dict, rid: str) -> dict:
    return {
        "id": rid,
        "entity": r.get("entity_surface") or "",
        "attribute": r.get("attribute_surface") or r.get("attribute") or "",
        "value_raw": r.get("value_raw") or "",
        "quote": r.get("quote") or "",
    }


def _side(r: dict) -> fm.Side:
    return fm.Side(r["entity"], r["attribute"], r["value_raw"], quote=r["quote"] or None)


# ------------------------------------------------------------------------------ FM-S candidates


def fm_s_candidates(packs: Iterable[Pack], lang: str) -> list[Candidate]:
    pol = fm.load_policies()["S"]
    out: list[Candidate] = []
    for pk in packs:
        by_chunk: dict[str, list[tuple[int, dict]]] = defaultdict(list)
        for i, c in enumerate(pk.claims):
            if c["chunk_id"] in pk.chunks:
                by_chunk[c["chunk_id"]].append((i, c))
        for si, s in enumerate(pk.silver):
            ch = pk.chunks.get(s.get("chunk_id") or "")
            if ch is None or ch.get("language") != lang:
                continue
            text = ch["text"]
            a = _row(s, f"{pk.name}:silver:{si}")
            sa = _side(a)
            for ci, c in by_chunk.get(s["chunk_id"], []):
                b = _row(c, f"{pk.name}:claim:{c.get('claim_id', ci)}")
                if fm.anchor_state(sa, _side(b), text) != "overlap":
                    continue  # anchor-fail pairs are never drawn (r2 NEW-1)
                v = fm.match_pair(sa, _side(b), policy=pol, text=text)
                out.append(
                    Candidate(
                        unit_id=f"{pk.name}:silver:{si}",
                        split_unit=f"chunk:{s['chunk_id']}",
                        chunk_id=s["chunk_id"],
                        stratum=v.verdict,
                        row_a={**a, "producer": "fable"},
                        row_b={**b, "producer": "extractor"},
                        source=pk.name,
                        extra={
                            "state": {
                                "anchor": v.anchor,
                                "value": v.value,
                                "entity": v.entity,
                                "veto": v.veto,
                            }
                        },
                    )
                )
    return out


# ------------------------------------------------------------------------------ AI-X candidates


def ai_x_raw(
    packs: Iterable[Pack], lang: str, rng: random.Random, cap: int = 3000
) -> tuple[list, list]:
    """(same-chunk, cross-chunk) raw candidate pairs of extractor claims, seeded-capped before embedding."""
    same, cross = [], []
    by_ent: dict[str, list[tuple[str, dict, str]]] = defaultdict(list)
    for pk in packs:
        by_chunk: dict[str, list[dict]] = defaultdict(list)
        for i, c in enumerate(pk.claims):
            ch = pk.chunks.get(c["chunk_id"])
            if ch is None or ch.get("language") != lang:
                continue
            r = _row(c, f"{pk.name}:claim:{c.get('claim_id', i)}")
            by_chunk[c["chunk_id"]].append(r)
            if fm._norm(r["entity"]) and fm._norm(r["attribute"]):
                by_ent[fm._norm(r["entity"])].append((c["chunk_id"], r, pk.name))
        for cid, rows in by_chunk.items():
            text = pk.chunks[cid]["text"]
            for i in range(len(rows)):
                for j in range(i + 1, len(rows)):
                    a, b = rows[i], rows[j]
                    if fm._norm(a["attribute"]) == fm._norm(b["attribute"]):
                        continue
                    if fm.anchor_state(_side(a), _side(b), text) != "overlap":
                        continue
                    if fm.value_state(a["value_raw"], b["value_raw"], text=text) != "agree":
                        continue
                    same.append((cid, cid, a, b, pk.name, f"chunk:{cid}"))
    for ent, items in sorted(by_ent.items()):
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                (ca, a, pa), (cb, b, _pb) = items[i], items[j]
                if ca == cb or fm._norm(a["attribute"]) == fm._norm(b["attribute"]):
                    continue
                cross.append((ca, cb, a, b, pa, f"entity:{lang}:{ent}"))
    capped = []
    for lst in (same, cross):
        lst.sort(key=lambda t: (t[5], t[2]["id"], t[3]["id"]))
        rng.shuffle(lst)
        # keep UNIT diversity before the global cap: a few large entity groups / chunks would otherwise fill
        # the whole cap and starve the one-pair-per-unit draw
        per_unit: Counter = Counter()
        kept = []
        for t in lst:
            if per_unit[t[5]] < PER_UNIT_CAP:
                per_unit[t[5]] += 1
                kept.append(t)
        capped.append(kept[:cap])
    return capped[0], capped[1]


def ai_x_candidates(raw: list, cosine: Callable[[str, str], float]) -> list[Candidate]:
    """Strata by attribute-cos tertiles of THIS pool; every qualifier-veto pair is NO_MATCH-state."""
    scored = [(t, cosine(t[2]["attribute"], t[3]["attribute"])) for t in raw]
    cs = sorted(c for _t, c in scored)
    if not cs:
        return []
    lo, hi = cs[len(cs) // 3], cs[(2 * len(cs)) // 3]
    out = []
    for (ca, cb, a, b, src, unit), c in scored:
        veto = fm.qualifier_veto(a["attribute"], b["attribute"])
        stratum = "NO_MATCH" if (veto or c < lo) else "MATCH" if c >= hi else "UNDECIDED"
        out.append(
            Candidate(
                unit_id=unit,
                chunk_id=ca,
                stratum=stratum,
                row_a={**a, "producer": "extractor"},
                row_b={**b, "producer": "extractor"},
                source=src,
                extra={
                    "chunk_id_b": cb if cb != ca else None,
                    "attribute_cos": round(c, 6),
                    "veto": veto,
                    "tertiles": [round(lo, 6), round(hi, 6)],
                },
            )
        )
    return out


# ------------------------------------------------------------------------------ main


def run(out_dir: Path, *, embedder: Any = None) -> dict:
    rng = random.Random(SEED)
    packs = load_packs()
    chunks: dict[str, str] = {}
    doc_of: dict[str, str] = {}
    doc_kind: dict[str, str] = {}
    for pk in packs:
        for cid, c in pk.chunks.items():
            chunks[cid] = c["text"]
            doc_of[cid] = str(c.get("doc_id") or c.get("title") or cid)
            doc_kind[cid] = (
                "doc_id" if c.get("doc_id") else "title" if c.get("title") else "chunk_id"
            )
    pool: list[tuple[str, fm.Side]] = [
        (
            doc_of.get(c["chunk_id"], "?"),
            fm.Side(
                c.get("entity_surface") or "",
                c.get("attribute_surface") or c.get("attribute") or "",
                c.get("value_raw") or "",
            ),
        )
        for pk in packs
        for c in pk.claims
    ]
    pairs: list[Pair] = []
    manifest: dict = {
        "seed": SEED,
        "cell_pairs": CELL_PAIRS,
        "allocation": ALLOCATION,
        "canaries_per_cell": CANARIES_PER_CELL,
        "cells": {},
        "refusals": {},
        # R-109-34: one cross-passage pair per named thing; the cross-chunk half is scored under policy A (it spans
        # two passages, so policy X's anchor cannot apply — session-109 lane M F-3 / E-1)
        "scoring_policy_by_half": {"same_chunk": "X", "cross_chunk": "A"},
        "ai_x_cross_chunk_rule": "one pair per ENTITY GROUP (the unit); the one-per-chunk-per-stratum "
        "rule applies to FM-S and the AI-X same-chunk half only (a cross-chunk pair spans two chunks)",
        "fm_g": "DEFERRED — drawn from lane D's post-fix t1diag re-run (the frozen runs predate the "
        "extract staging slice-clamp fix); census of gold claims with an overlapping prediction",
        "module_sha": {
            p: _sha(REPO / p)
            for p in (
                "src/km/claims/fact_match.py",
                "src/km/claims/fact_match_arms.py",
                "src/km/claims/data/fact_match/policy.toml",
                "src/km/claims/data/fact_match/qualifiers.toml",
            )
        },
        "sources": {
            str(f.relative_to(MAIN) if f.is_relative_to(MAIN) else f.relative_to(REPO)): _sha(f)
            for pk in packs
            for f in pk.files
        },
    }
    for lang in LANGS:
        cell = f"FM-S/{lang}"
        try:
            cands = fm_s_candidates(packs, lang)
            picked = allocate(cands, rng)
            ps = make_pairs(cell, "fact_match", "S", lang, picked)
            ps += canaries(cell, ps, pool, doc_of, "value", rng)
            pairs += ps
            manifest["cells"][cell] = {
                "candidates": len(cands),
                "pool_by_stratum": dict(Counter(c.stratum for c in cands)),
                "drawn": dict(Counter(p.stratum for p in ps)),
            }
        except (DrawRefused, fm.FactMatchError) as e:
            manifest["refusals"][cell] = str(e)
    if embedder is not None:
        for lang in LANGS:
            cell = f"AI-X/{lang}"
            try:
                same, cross = ai_x_raw(packs, lang, rng)
                getattr(embedder, "prefetch", lambda _t: None)(
                    {t[2]["attribute"] for t in same + cross}
                    | {t[3]["attribute"] for t in same + cross}
                )
                ps = []
                counts = {}
                for half, raw in (("same_chunk", same), ("cross_chunk", cross)):
                    cands = ai_x_candidates(raw, embedder.cosine)
                    try:
                        picked = allocate(
                            cands,
                            rng,
                            n=CELL_PAIRS // 2,
                            per_chunk_per_stratum=half == "same_chunk",
                        )
                    except DrawRefused as e:
                        raise DrawRefused(f"{half}: {e}") from e
                    hp = make_pairs(
                        cell,
                        "attribute_identity",
                        "X" if half == "same_chunk" else "A",
                        lang,
                        picked,
                    )
                    for p in hp:
                        p.extra["half"] = half
                    ps += hp
                    counts[half] = {
                        "candidates": len(cands),
                        "pool_by_stratum": dict(Counter(c.stratum for c in cands)),
                    }
                ps += canaries(cell, ps, pool, doc_of, "attribute", rng)
                pairs += ps
                manifest["cells"][cell] = {
                    **counts,
                    "drawn": dict(Counter(p.stratum for p in ps)),
                    "embedder_root": getattr(embedder, "root", None),
                }
            except (DrawRefused, fm.FactMatchError, fm.EmbedderRefused) as e:
                manifest["refusals"][cell] = str(e)
    else:
        manifest["refusals"]["AI-X/*"] = "no embedder (run without --embed)"
    write(out_dir, pairs, chunks, manifest, doc_of=doc_of, doc_kind=doc_kind)
    return manifest


def write(
    out_dir: Path,
    pairs: list[Pair],
    chunks: dict[str, str],
    manifest: dict,
    *,
    doc_of: dict[str, str] | None = None,
    doc_kind: dict[str, str] | None = None,
    seed: int = SEED,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    used = sorted({p.chunk_id for p in pairs} | {p.chunk_id_b for p in pairs if p.chunk_id_b})
    body = "".join(
        json.dumps(asdict(p), ensure_ascii=False, sort_keys=True) + "\n"
        for p in sorted(pairs, key=lambda p: (p.cell, p.pair_id))
    )
    (out_dir / "pairs.jsonl").write_text(body, encoding="utf-8")
    (out_dir / "chunks.jsonl").write_text(
        "".join(
            json.dumps({"chunk_id": c, "text": chunks[c]}, ensure_ascii=False) + "\n" for c in used
        ),
        encoding="utf-8",
    )
    if doc_of is not None:
        # chunk -> document key (doc_id, else title — a proxy, else chunk id), so the foreign arms need no host-bound
        # rebuild from gitignored sources (session-109 lane M, r1 NIT-1 / PLAN "design defect")
        (out_dir / "chunk-docs.jsonl").write_text(
            "".join(
                json.dumps(
                    {"chunk_id": c, "doc": doc_of[c], "kind": (doc_kind or {}).get(c, "?")},
                    ensure_ascii=False,
                )
                + "\n"
                for c in used
            ),
            encoding="utf-8",
        )
    for lab in ("A", "B"):
        d = out_dir / "label-input" / f"labeller-{lab}"
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob("shard-*.jsonl"):
            old.unlink()
        for i, shard in enumerate(label_shards(pairs, chunks, lab, seed), 1):
            (d / f"shard-{i:02d}.jsonl").write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in shard), encoding="utf-8"
            )
    manifest["counts"] = {
        "pairs": len(pairs),
        "chunks": len(used),
        "by_cell_split": {
            k: v for k, v in sorted(Counter(f"{p.cell}|{p.split}" for p in pairs).items())
        },
    }
    (out_dir / "draw-manifest.json").write_text(
        json.dumps(manifest, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8"
    )
    shas = {
        str(p.relative_to(out_dir)): _sha(p)
        for p in sorted(out_dir.rglob("*.jsonl")) + [out_dir / "draw-manifest.json"]
    }
    (out_dir / "SHA256SUMS.txt").write_text(
        "".join(f"{v}  {k}\n" for k, v in shas.items()), encoding="utf-8"
    )


# ------------------------------------------------------------------------------ C1 (PREREG revision 2)


#: the silver root C1X's spent index scans: the MAIN checkout's eval/silver (its pass files are gitignored there)
SILVER_ROOT = MAIN / "eval/silver"
C1X_MODULE = "fact_match_c1_export"
#: THE DOOR OF RECORD (PREREG-w1-matcher revision 2 §2): eval/tools/fact_match_c1_export.py as squash-merged to main at
#: 94924ea50 (lane C1X tip 439ae2ce6) — the draw refuses any other bytes
C1X_MODULE_SHA256 = "f6adbe3cd64ffb29bc1b679804b7fafe16efce67a448d113cfdf0b96ab8d4a66"


def _c1x() -> Any:
    """Lane C1X's exporter module, FAIL-CLOSED (Fable r1 MINOR-3): not importable, or bytes other than the module of
    record, REFUSES — the draw never falls back to another door."""
    import importlib

    try:
        mod = importlib.import_module(C1X_MODULE)
    except ImportError as e:
        raise DrawRefused(
            f"{C1X_MODULE} (eval/tools/fact_match_c1_export.py) is not importable — run the draw with "
            "PYTHONPATH=src:eval/tools"
        ) from e
    got = _sha(Path(str(mod.__file__)))
    if got != C1X_MODULE_SHA256:
        raise DrawRefused(
            f"{mod.__file__}: sha256 {got} is not the module of record {C1X_MODULE_SHA256} (PREREG rev 2 §2)"
        )
    return mod


_DOOR_WORDS = {
    "c0_id": "by C0 chunk id",
    "silver_id": "by silver chunk id",
    "verbatim_text": "by identical text",
    "near_duplicate": "by near-duplicate",
    "spent_quote": "by spent quote",
    "spent_span": "by spent span",
}


def spent_door(
    pk: Pack,
    *,
    skip: Sequence[Path],
    c0_pack: Path = C0_PACK,
    silver_root: Path | None = None,
    c1x: Any | None = None,
) -> dict:
    """THE C1 "fresh" door (session-118 controller rulings): lane C1X's five doors BY IMPORT — door 1 chunk ids (C0's 619
    via ``c0_chunk_ids`` + every silver pack's ids), door 2 verbatim-text sha256, then ``spent_reason`` for door 3
    (symmetric char-12 shingle near-duplicate), door 4 (spent quote) and door 5 (spent claim span, from the chunk's
    ``sha256`` / ``char_start`` / ``char_end``) — over ``silver_root`` (default SILVER_ROOT) minus ``skip`` (the C1 source
    and output). ``c1x`` is a TEST SEAM only (main() never passes it); the production path imports the module of record.
    Returns {door, module_file, module_sha256, hits}; REFUSES (nothing written) on any hit."""
    mod = c1x if c1x is not None else _c1x()
    root = silver_root if silver_root is not None else SILVER_ROOT
    silver = mod.collect_silver_exclusions(root, skip=list(skip))
    spent = mod.build_spent_index(silver)
    c0 = mod.c0_chunk_ids(c0_pack / "pairs.jsonl")
    hits = dict.fromkeys(_DOOR_WORDS, 0)
    for cid, ch in pk.chunks.items():
        text = ch.get("text") or ""
        if cid in c0:
            why = "c0_id"
        elif cid in silver.ids:
            why = "silver_id"
        elif mod.text_sha(text) in silver.text_shas:
            why = "verbatim_text"
        else:
            why = mod.spent_reason(
                text,
                spent,
                doc_sha256=ch.get("sha256"),
                char_start=ch.get("char_start"),
                char_end=ch.get("char_end"),
            )
        if why is not None:
            hits[why] += 1
    door = {
        "door": f"{C1X_MODULE}: ids (C0 + silver), verbatim text sha256, spent_reason (symmetric near-duplicate, "
        "spent quote, spent span)",
        "silver_root": str(root),
        "module_file": str(getattr(mod, "__file__", "?")),
        "module_sha256": _sha(Path(str(mod.__file__)))
        if Path(str(getattr(mod, "__file__", ""))).is_file()
        else None,
        "hits": hits,
    }
    if any(hits.values()):
        raise DrawRefused(
            f"C1 source {pk.name} carries spent passages: "
            + ", ".join(f"{v} {_DOOR_WORDS[k]}" for k, v in hits.items())
            + " — a C1 pair may never share a passage with a spent pair"
        )
    return door


def load_c1_pack(src: Path, silver: Path | None = None) -> Pack:
    """ONE self-contained silver pack: sample-chunks.jsonl (chunk_id, text, language, doc_id) + pipeline-claims.jsonl
    + the silver rows (``silver`` file or directory; default silver-final.jsonl, else pass1/*.jsonl)."""
    files = [src / "sample-chunks.jsonl", src / "pipeline-claims.jsonl"]
    for f in files:
        if not f.is_file():
            raise DrawRefused(f"C1 source {src}: missing {f.name}")
    if silver is None:
        silver = (
            src / "silver-final.jsonl" if (src / "silver-final.jsonl").is_file() else src / "pass1"
        )
    if silver.is_dir():
        srows = _dir(silver)
        files += sorted(silver.glob("*.jsonl"))
    elif silver.is_file():
        srows = _jl(silver)
        files.append(silver)
    else:
        raise DrawRefused(f"C1 source {src}: no silver rows at {silver}")
    if not srows:
        raise DrawRefused(f"C1 source {src}: the silver ({silver}) is empty")
    ch = {c["chunk_id"]: c for c in _jl(files[0])}
    claims = [c for c in _jl(files[1]) if c.get("chunk_id") in ch]
    return Pack("c1", ch, srows, claims, files)


def run_c1(
    out_dir: Path,
    src: Path,
    *,
    silver: Path | None = None,
    seed: int = C1_SEED,
    quota: dict[str, int] | None = None,
    canaries_per_cell: int = C1_CANARIES,
    c0_pack: Path = C0_PACK,
    langs: Sequence[str] = LANGS,
    silver_root: Path | None = None,
    c1x: Any | None = None,
) -> dict:
    """The C1 draw. FM-S only; every pair held-out; refuses a spent passage before anything is drawn or written. A pack
    whose manifest carries any cell refusal (exit 3) is never committed or labelled (PREREG rev 2 §2)."""
    if seed == SEED:
        raise DrawRefused(f"C1 seed must differ from C0's {SEED}")
    quota = dict(quota or C1_QUOTA)
    pk = load_c1_pack(src, silver)
    door = spent_door(pk, skip=[src, out_dir], c0_pack=c0_pack, silver_root=silver_root, c1x=c1x)
    rng = random.Random(seed)
    chunks = {cid: c["text"] for cid, c in pk.chunks.items()}
    doc_of = {cid: str(c.get("doc_id") or c.get("title") or cid) for cid, c in pk.chunks.items()}
    doc_kind = {
        cid: "doc_id" if c.get("doc_id") else "title" if c.get("title") else "chunk_id"
        for cid, c in pk.chunks.items()
    }
    pool: list[tuple[str, fm.Side]] = [
        (
            doc_of.get(c["chunk_id"], "?"),
            fm.Side(
                c.get("entity_surface") or "",
                c.get("attribute_surface") or c.get("attribute") or "",
                c.get("value_raw") or "",
            ),
        )
        for c in pk.claims
    ]
    pol = fm.load_policies()["S"]
    manifest: dict = {
        "c1": True,
        "all_heldout": True,
        "prereg": "eval/packs/fact-match/PREREG-w1-matcher-r2.txt",
        "seed": seed,
        "quota_per_language": quota,
        "canaries_per_cell": canaries_per_cell,
        "split_rule": "every pair heldout (PREREG revision 2 departure from §2 split_side parity)",
        "policy_S_value_extent_min_ratio": pol.value_extent_min_ratio,
        "policy_sha": pol.sha256,
        "spent_exclusion": {
            "c0_sha256sums": _sha(c0_pack / "SHA256SUMS.txt")
            if (c0_pack / "SHA256SUMS.txt").is_file()
            else None,
            "door_run": door,
        },
        "cells": {},
        "refusals": {},
        "fm_g": "out of scope for C1 (r1 PLAN R1.2)",
        "ai_x": "out of scope for C1 (population S only)",
        "module_sha": {
            p: _sha(REPO / p)
            for p in (
                "src/km/claims/fact_match.py",
                "src/km/claims/fact_match_arms.py",
                "src/km/claims/data/fact_match/policy.toml",
                "src/km/claims/data/fact_match/qualifiers.toml",
            )
        },
        "sources": {str(f): _sha(f) for f in pk.files},
    }
    pairs: list[Pair] = []
    for lang in langs:
        cell = f"FM-S/{lang}"
        try:
            cands = fm_s_candidates([pk], lang)
            picked = allocate(cands, rng, n=sum(quota.values()), quota=quota)
            ps = make_pairs(cell, "fact_match", "S", lang, picked, split="heldout")
            ps += canaries(cell, ps, pool, doc_of, "value", rng, k=canaries_per_cell)
            pairs += ps
            manifest["cells"][cell] = {
                "candidates": len(cands),
                "pool_by_stratum": dict(Counter(c.stratum for c in cands)),
                "drawn": dict(Counter(p.stratum for p in ps)),
            }
        except (DrawRefused, fm.FactMatchError) as e:
            manifest["refusals"][cell] = str(e)
    if any(p.split != "heldout" for p in pairs):  # by construction; the door the read re-checks
        raise DrawRefused("C1: a non-held-out pair was drawn")
    write(out_dir, pairs, chunks, manifest, doc_of=doc_of, doc_kind=doc_kind, seed=seed)
    return manifest


class _FanoutEmbedder:
    """GatewayEmbedder's door and cache with the OI-390 fanned-out prefetch of freeze_cosines.Fanout — the SAME batch
    composition (sorted texts, 62 per request) as GatewayEmbedder.prefetch, only concurrent."""

    def __init__(self, g: fm.GatewayEmbedder, fanout: int = 8) -> None:
        from fact_match_c0.freeze_cosines import Fanout

        self.g = g
        self.root = g.root
        self.fan = Fanout(g, max(1, fanout))

    def prefetch(self, texts: Iterable[str]) -> None:
        self.fan.prefetch(set(texts))

    def cosine(self, a: str, b: str) -> float:
        return self.g.cosine(a, b)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--embed", action="store_true", help="draw the AI-X cells (needs the text embedder)"
    )
    ap.add_argument("--fanout", type=int, default=8, help="concurrent embed requests (OI-390)")
    ap.add_argument(
        "--c1-pack", type=Path, default=None, help="draw C1 (PREREG rev 2) from this source dir"
    )
    ap.add_argument("--silver", type=Path, default=None, help="C1: the silver file or directory")
    ap.add_argument(
        "--g-pack",
        type=Path,
        default=None,
        help="draw FM-G (PREREG rev 3) from this predictions file (draw_g.py)",
    )
    ap.add_argument(
        "--records",
        type=Path,
        default=None,
        help="FM-G: lane D's d1/suite records for the restage re-check (default: the pinned path)",
    )
    ap.add_argument(
        "--module-pin",
        type=Path,
        default=None,
        help="the module-pin JSON the running instrument must equal (FM-G default: PREREG r3's pin; C1: revision 2.1's)",
    )
    ap.add_argument(
        "--no-restage-dry-run",
        action="store_true",
        help="FM-G: skip the restage re-check - a DRY RUN, never the pack of record",
    )
    a = ap.parse_args(argv)
    if a.g_pack is not None:
        if a.embed or a.c1_pack is not None:
            ap.error("--g-pack draws FM-G only; --embed / --c1-pack do not apply")
        from fact_match_c0 import draw_g

        try:
            m = draw_g.run_g(
                a.out,
                a.g_pack,
                records=None if a.no_restage_dry_run else (a.records or draw_g.G_RECORDS),
                module_pin=a.module_pin or draw_g.G_MODULE_PIN,
            )
        except DrawRefused as e:
            print(f"REFUSED: {e}", file=sys.stderr)
            return 2
        print(
            json.dumps(
                {
                    "census": m["census"],
                    "restage_check": m["restage_check"],
                    "refusals": m["refusals"],
                    "counts": m["counts"],
                },
                indent=1,
            )
        )
        return 0
    if a.c1_pack is not None:
        if a.embed:
            ap.error("--c1-pack draws FM-S only (no embedder); --embed does not apply")
        if (
            a.module_pin is not None
        ):  # Fable r3 MINOR-2 on lane TRACKB: the pin is honoured, never silently ignored
            from fact_match_c0 import calib, pins

            try:
                pins.check_module_pin(a.module_pin)
            except calib.CalibError as e:
                print(f"REFUSED: {e}", file=sys.stderr)
                return 2
        try:
            m = run_c1(a.out, a.c1_pack, silver=a.silver)
        except DrawRefused as e:
            print(f"REFUSED: {e}", file=sys.stderr)
            return 2
        print(
            json.dumps(
                {
                    "cells": {k: v.get("drawn") for k, v in m["cells"].items()},
                    "refusals": m["refusals"],
                    "counts": m["counts"],
                },
                indent=1,
            )
        )
        return 0 if not m["refusals"] else 3
    if a.module_pin is not None:
        ap.error(
            "--module-pin applies to --g-pack and --c1-pack only (the C0 draw is frozen history)"
        )
    emb = None
    if a.embed:
        from km.common.config import load_config
        from km.common.llm import LLMClient

        emb = _FanoutEmbedder(
            fm.GatewayEmbedder(
                LLMClient(load_config()),
                alias="km-embed-text-ingestion",
                pinned_root=fm.embedder_settings()["root"],
            ),
            fanout=a.fanout,
        )
    m = run(a.out, embedder=emb)
    if emb is not None:
        print(
            f"plane: requests={emb.fan.requests} peak_inflight={emb.fan.peak} fanout={emb.fan.fanout} "
            f"root={emb.root}",
            flush=True,
        )
    print(
        json.dumps(
            {
                "cells": {k: v.get("drawn") for k, v in m["cells"].items()},
                "refusals": m["refusals"],
                "counts": m["counts"],
            },
            indent=1,
        )
    )
    return 0 if not m["refusals"] else 3


if __name__ == "__main__":
    sys.exit(main())
