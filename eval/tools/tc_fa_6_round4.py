#!/usr/bin/env python3
"""TC-FA-6 rater round 14 (designed as round 4) — kit pieces (lane fa-read; PREREG-TC-FA-6 r3-fold1 -> r5; D-176,
D-177; D-234 folds: m1 the canary's 30-chunk cap, m4 the rubric bytes checked at prompt time, the NITs).

REPORT-ONLY helpers around the PINNED scorer (eval/tools/tc_fa_6_score.py is not changed by this module):

* :func:`union_with_undecided_marks` (D-176 m3): replays the pinned union loop, marks the ADDED lane-B rows whose best
  view pairing with a kept row is UNDECIDED (by solid-view merge key), and refuses unless its marks equal the pinned
  function's ``b_added_undecided`` and its union equals the pinned union. :func:`without_marked` gives the step-6
  report-only silver with those rows left out (printed beside the verdict, never read as the verdict).
* :func:`per_arm_union_counts` and :func:`silver_density` (step 8(g)): the union counts per arm, the silver facts per
  1,000 characters.
* :func:`build_canary` (re-review binding line 4): the FULL-SIZE G-4 canary shard — the 5 + 5 draw chunks, then FIT
  chunks in a seeded order up to 45,000 characters, at least half of them Persian by characters.
* :func:`prompt_text`: every round-4 prompt (pass 1 lanes A and B, pass 2, pass 3) on the pinned rubrics with the
  D-146 tools line.

No database, no model, no network. The run script that wires these to the draw is eval/tools/tc_fa_6_round14_run.py.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import lang_spot_check as L
import tc_fa_6_score as T

CANARY_CAP = 45_000
#: the session-131 batch rule: a shard holds at most 30 chunks (and at most 45,000 characters) — D-234 m1.
CANARY_MAX_CHUNKS = 30
#: D-234 NIT: the step-6 report-only silver leaves out ONLY the union's lane-B rows added with an UNDECIDED best
#: pairing; pass-2 additions, rows a pass-2 audit rejected and lane-A rows are untouched — printed with that reading.
WITHOUT_MARKED_NOTE = (
    "report-only: the union's lane-B rows added with an UNDECIDED best pairing are left out; nothing else is "
    "(pass-2 additions, rejections and lane-A rows stand); never read as the verdict"
)
#: The round-4 rubric pins (PREREG-TC-FA-6 r3-fold1): pass 1 since D-163, passes 2 and 3 since D-146.
RUBRIC_SHA256: dict[str, str] = {
    "1": "885725cc85282f3215c5191f73fe0406c32f92a9d9422b0cd4d057951bd0ce4f",
    "2": "ac04024b905e985d411227d7406f483678d72e779390f33a735185a891119b74",
    "3": "fb800ac7e1ebd288bfa554dc0e1cdd0948562be99d5b3b053518746f273fe7aa",
}
AGENT = "tcfa6-spot-rater-fable"


def solid_key(r: Mapping) -> tuple[str, str, str, str]:
    """The TC-FA-6 lane-merge key (the shipped key under the solid view), as union_pass1 and merge_lanes_fa use it."""
    return (
        str(r["chunk_id"]),
        T._fa_norm(r.get("entity_surface")),
        T._fa_norm(r.get("attribute")),
        T._fa_norm(r.get("value_raw")),
    )


def _fact(r: Mapping) -> L.SilverFact:
    return L.SilverFact(
        str(r["chunk_id"]),
        str(r.get("entity_surface", "")),
        str(r.get("attribute", "")),
        str(r.get("value_raw", "")),
        str(r.get("quote", "")),
    )


def _claim(r: Mapping) -> L.SampledClaim:
    return L.SampledClaim(
        claim_id="-",
        doc_id="-",
        sha256="-",
        chunk_id=str(r["chunk_id"]),
        source_type="-",
        kind="text",
        language="",
        entity_surface=str(r.get("entity_surface", "")),
        attribute=str(r.get("attribute", "")),
        value_raw=str(r.get("value_raw", "")),
        quote=str(r.get("quote", "")),
        char_start=0,
        char_end=0,
    )


def union_with_undecided_marks(
    lane_a: list[dict], lane_b: list[dict], texts: dict[str, str]
) -> tuple[list[dict], dict[str, int], set[tuple[str, str, str, str]]]:
    """(the pinned union, its counts, the solid keys of the added rows whose best pairing is UNDECIDED).

    Replays the pinned loop of :func:`tc_fa_6_score.union_pass1` (same order, same key, same pairing) and REFUSES
    (ValueError) when the replay's union or its mark count differs from the pinned function's output."""
    union, counts = T.union_pass1(lane_a, lane_b, texts)
    kept: list[dict] = []
    keys: set[tuple[str, str, str, str]] = set()
    by_chunk: dict[str, list[dict]] = {}
    for r in lane_a:
        if solid_key(r) not in keys:
            keys.add(solid_key(r))
            kept.append(r)
            by_chunk.setdefault(str(r["chunk_id"]), []).append(r)
    marked: set[tuple[str, str, str, str]] = set()
    cache: dict = {}
    for r in lane_b:
        if solid_key(r) in keys:
            continue
        cid = str(r["chunk_id"])
        best = L._best(
            T.view_pair(_fact(k), _claim(r), texts[cid], cache) for k in by_chunk.get(cid, [])
        )
        if best == "MATCH":
            continue
        keys.add(solid_key(r))
        kept.append(r)
        by_chunk.setdefault(cid, []).append(r)
        if best == "UNDECIDED":
            marked.add(solid_key(r))
    if kept != union:
        raise ValueError("the replayed union differs from tc_fa_6_score.union_pass1's")
    if len(marked) != counts["b_added_undecided"]:
        raise ValueError(
            f"the replay marks {len(marked)} rows; tc_fa_6_score.union_pass1 counts b_added_undecided "
            f"{counts['b_added_undecided']}"
        )
    return union, counts, marked


def without_marked(rows: Iterable[dict], marked: set[tuple[str, str, str, str]]) -> list[dict]:
    """The step-6 REPORT-ONLY silver input: the union with the UNDECIDED-paired added rows left out."""
    return [r for r in rows if solid_key(r) not in marked]


def per_arm_union_counts(
    lane_a: list[dict], lane_b: list[dict], texts: dict[str, str], arm_of_chunk: Mapping[str, str]
) -> dict[str, dict[str, int]]:
    """Step 8(g): the union counts per arm (the union is per chunk, so splitting by chunk is exact)."""
    out: dict[str, dict[str, int]] = {}
    for arm in sorted(set(arm_of_chunk.values())):
        a = [r for r in lane_a if arm_of_chunk[str(r["chunk_id"])] == arm]
        b = [r for r in lane_b if arm_of_chunk[str(r["chunk_id"])] == arm]
        out[arm] = T.union_pass1(a, b, texts)[1]
    return out


def silver_density(
    facts: Iterable[Mapping], texts: Mapping[str, str], chunks: Sequence[str]
) -> dict:
    """Step 8(g): silver facts per 1,000 characters of an arm's chunks (chunk ids counted once; D-234 NIT)."""
    chunks = list(dict.fromkeys(chunks))
    chunk_set = set(chunks)
    n = sum(1 for f in facts if str(f["chunk_id"]) in chunk_set)
    chars = sum(len(texts[c]) for c in chunks)
    return {
        "chunks": len(chunks),
        "characters": chars,
        "silver_facts": n,
        "per_1000_characters": round(1000 * n / chars, 4) if chars else None,
    }


def _order(seed: str, rows: Iterable[Mapping]) -> list[Mapping]:
    return sorted(
        rows,
        key=lambda r: (
            hashlib.sha256(f"{seed}\x1f{r['chunk_id']}".encode()).hexdigest(),
            r["chunk_id"],
        ),
    )


def build_canary(
    draw_fa: Sequence[Mapping],
    draw_en: Sequence[Mapping],
    pool_fa: Sequence[Mapping],
    pool_en: Sequence[Mapping],
    *,
    seed: str,
    cap: int = CANARY_CAP,
    max_chunks: int = CANARY_MAX_CHUNKS,
) -> list[Mapping]:
    """The FULL-SIZE G-4 canary: the 5 + 5 draw chunks, then FIT chunks from the two pools in a seeded order — a
    Persian chunk next while Persian holds under half the characters, else an English one that keeps the shard at
    least half Persian with it (PREREG r10, D-433) — skipping a chunk that
    would pass ``cap``, until neither pool has a chunk that fits or the shard holds ``max_chunks`` chunks (D-234 m1).
    A chunk id is taken once (D-234 NIT). Refuses (ValueError) when the draw chunks alone pass the cap or the chunk
    limit, or the shard ends under half Persian by characters."""
    if len(draw_fa) + len(draw_en) > max_chunks:
        raise ValueError(
            f"the draw chunks alone are {len(draw_fa) + len(draw_en)} chunks, over the limit {max_chunks}"
        )
    shard: list[Mapping] = []
    seen: set = set()
    for c in list(draw_fa) + list(draw_en):
        if c["chunk_id"] not in seen:
            seen.add(c["chunk_id"])
            shard.append(c)
    total = sum(len(c["text"]) for c in shard)
    fa_ids = {c["chunk_id"] for c in draw_fa}
    fa = sum(
        len(c["text"]) for c in shard if c["chunk_id"] in fa_ids
    )  # after the de-dup (D-244 NIT)
    if total > cap:
        raise ValueError(f"the draw chunks alone hold {total} characters, over the cap {cap}")
    qfa = [
        c
        for c in _order(seed + "|fa", {c["chunk_id"]: c for c in pool_fa}.values())
        if c["chunk_id"] not in seen
    ]
    qen = [
        c
        for c in _order(seed + "|en", {c["chunk_id"]: c for c in pool_en}.values())
        if c["chunk_id"] not in seen
    ]
    while len(shard) < max_chunks:
        fits_fa = [c for c in qfa if total + len(c["text"]) <= cap]
        # PREREG r10 (D-433): an English chunk is taken only while the shard stays at least half Persian WITH it, so a
        # binding character cap can never leave the last filler English under half (r9's builder refused at 0.490 on
        # the round's real lengths: run log 6.6).
        fits_en = [
            c for c in qen if total + len(c["text"]) <= cap and fa * 2 >= total + len(c["text"])
        ]
        if not fits_fa and not fits_en:
            break
        take_fa = bool(fits_fa) and (fa * 2 < total or not fits_en)
        c = fits_fa[0] if take_fa else fits_en[0]
        (qfa if take_fa else qen).remove(c)
        (qen if take_fa else qfa)[:] = [
            x for x in (qen if take_fa else qfa) if x["chunk_id"] != c["chunk_id"]
        ]
        shard.append(c)
        total += len(c["text"])
        fa += len(c["text"]) if take_fa else 0
    if fa * 2 < total:
        raise ValueError(f"the canary holds {fa} Persian characters of {total}: under half")
    return shard


_TITLES = {
    "1a": "PASS-1 LABELLING (lane A)",
    "1b": "PASS-1 LABELLING (lane B, an independent lane)",
    "2": "PASS-2 BLIND AUDIT",
    "3": "PASS-3 AUDIT OF ADDITIONS",
}
_ROWS = {
    "1": 'Every row: {"chunk_id", "kind": "fact", "entity_surface", "attribute", "value_raw", "quote"}; no other keys.',
    "2": 'Every echo row: the six label fields copied from your INPUT plus "verdict" ("confirm" | "reject") and, on a '
    'reject, "reason"; every addition: the six fields plus "added": true and no verdict.',
    "3": 'Every echo row: the six label fields copied from your INPUT plus "verdict" ("confirm" | "reject") and, on a '
    'reject, "reason".',
}
_REPLY = {
    "1": "chunks processed, facts written, chunks left empty",
    "2": "labels audited, confirmed, rejected, additions",
    "3": "confirmed, rejected",
}


def prompt_text(p: str, rubric: Path, inp: Path, out: Path, *, shard: int, of: int) -> str:
    """One round-14 prompt file (pass ``1a`` / ``1b`` / ``2`` / ``3``) on the pinned rubric, with the D-146 tools
    line. The rubric FILE named is hashed and must equal the pin (D-234 m4). The dispatch is this file's absolute path
    only (LANE.05)."""
    if p not in _TITLES:
        raise ValueError(f"pass {p!r}: want one of {sorted(_TITLES)}")
    k = p[0]
    got = hashlib.sha256(Path(rubric).read_bytes()).hexdigest()
    if got != RUBRIC_SHA256[k]:
        raise ValueError(
            f"{rubric}: sha256 {got[:12]}… is not the pinned pass-{k} rubric {RUBRIC_SHA256[k][:12]}…"
        )
    return (
        f"TC-FA-6 ROUND-14 RATER PROMPT — {_TITLES[p]} — shard {shard:02d} of {of} (rule tc-fa-6-r2; REPORT-ONLY, "
        "R-131-13).\n"
        "You are one stateless Fable-silver rater for agentkm. Every path below is absolute. This file is your whole "
        "task; the rubric file it names is your whole instrument.\n\n"
        f"RUBRIC: {rubric} sha256 {RUBRIC_SHA256[k]}\n"
        f"INPUT: {inp}\n"
        f"OUTPUT: {out}\n\n"
        "1. Read the RUBRIC file and follow it exactly.\n"
        "2. Read the INPUT file — your ONE input. Read nothing else: no other batch, no earlier attempt, no other "
        "pack, nothing under eval/silver/, no pipeline output.\n"
        "3. Write exactly ONE file, at the OUTPUT path, with the Write tool: JSONL only (one JSON object per line, no "
        "markdown, no code fence). With nothing to write, still Write the file with empty content (a zero-byte file).\n"
        f"   {_ROWS[k]}\n"
        "4. Tools: Read of the RUBRIC and the INPUT, ONE Write of the OUTPUT, and the hand-back — nothing else. Do NOT "
        "call the advisor or any other server or model tool; no gateway, database, service, git or shell. Do NOT read "
        "the OUTPUT back after writing it. Do not read, list or write anything outside the three paths named here "
        "(D-146).\n"
        f"5. Reply with COUNTS ONLY — {_REPLY[k]}. No ids, no labels, no quotes, no text from the input.\n"
    )
