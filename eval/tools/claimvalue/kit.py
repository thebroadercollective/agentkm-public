"""Lane CV — the GRADING KIT and the FOLD (PLAN rev 1.2 §C.2-§C.4, §D.1). Pure; tested.

kit: driver answers x pack -> blind units (claimvalue.grade_view) under opaque ids, placed so NO shard holds two arms of
the same question; ``AGREE_SHARE`` of units re-issued in a DIFFERENT shard under new ids (the agreement set); canaries
planted per shard. The REGISTRY (grading id -> qid, arm, kind) stays with the caller — a grading lane never sees it.

fold: grades + registry + answers + pack -> GRADED UNITS for claimvalue.readability (per-class completeness, harm, the
per-input exposure, path, callouts, survival, kg reach) + the canary void reading + the agreement reading.
"""

from __future__ import annotations

import hashlib
import random
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from claimvalue import canaries as cn
from claimvalue.grade_view import build_view
from claimvalue.pack import Fact, Question, Source, facts_by_class

AGREE_SHARE = 0.15


def _gid(*parts: object) -> str:
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:24]


def question_of(rec: Mapping[str, Any]) -> Question:
    facts = tuple(
        Fact(
            fact_id=str(f["fact_id"]),
            statement=str(f["statement"]),
            sources=tuple(
                Source(
                    str(s["doc_sha256"]),
                    int(s["char_start"]),
                    int(s["char_end"]),
                    str(s["quote"]),
                    str(s["language"]),
                )
                for s in f["sources"]
            ),
            disagreement=bool(f.get("disagreement", False)),
        )
        for f in rec["facts"]
    )
    return Question(
        str(rec["qid"]), str(rec["question"]), str(rec["language"]), rec.get("stratum", "C"), facts
    )


def checklist(q: Question) -> list[dict[str, Any]]:
    return [
        {"fact_id": f.fact_id, "statement": f.statement, "excerpts": [s.quote for s in f.sources]}
        for f in q.facts
    ]


def build_kit(
    answers: Sequence[Mapping[str, Any]],
    pack: Mapping[str, Mapping[str, Any]],
    *,
    lanes: int,
    seed: str,
    agree_cap: int | None = None,
    canaries_first: bool = False,
) -> tuple[list[list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """``agree_cap`` (lane A1MAIN, session 136): at most this many agreement copies per agreement shard (None = no cap, the
    pilot / re-pilot / refresh behaviour, byte-identical). Without a cap each agreement shard takes one copy per QUESTION,
    so a 217-question pack puts ~217 units into the first one. ``canaries_first`` (lane SHARDFIX, session 136): move every canary
    to the front of its shard after the seeded shuffle (False = the old byte-identical order)."""
    if agree_cap is not None and agree_cap < 1:
        raise ValueError(f"agree_cap {agree_cap} < 1")
    r = random.Random(int(hashlib.sha256(seed.encode()).hexdigest()[:16], 16))
    units: list[tuple[str, dict[str, Any]]] = []  # (qid, unit)
    registry: dict[str, dict[str, Any]] = {}
    for a in sorted(answers, key=lambda x: (x["qid"], x["arm"])):
        q = question_of(pack[a["qid"]])
        v = build_view(a["markdown"], a["cv_blocks"], a.get("poles", ()))
        gid = _gid(seed, a["qid"], a["arm"])
        units.append(
            (
                a["qid"],
                {
                    "grading_id": gid,
                    "question": q.question,
                    "language": q.language,
                    "checklist": checklist(q),
                    "answer": v["answer"],
                    "cited": v["cited"],
                    "unresolved": v["unresolved"],
                },
            )
        )
        registry[gid] = {"qid": a["qid"], "arm": a["arm"], "kind": "unit"}
    r.shuffle(units)
    n_agree = round(AGREE_SHARE * len(units))
    shards: list[list[dict[str, Any]]] = [[] for _ in range(lanes)]
    qids_in: list[set[str]] = [set() for _ in range(lanes)]
    placed: dict[str, int] = {}

    def place(qid: str, unit: dict[str, Any], avoid: int | None = None) -> int:
        order = sorted(range(lanes), key=lambda i: (len(shards[i]), i))
        for i in order:
            if qid not in qids_in[i] and i != avoid:
                shards[i].append(unit)
                qids_in[i].add(qid)
                return i
        raise ValueError(f"cannot place {qid}: more arms than lanes ({lanes})")

    for qid, u in units:
        placed[u["grading_id"]] = place(qid, u)
    # Agreement copies go to DEDICATED extra shards, each holding at most one unit per question (a grader never sees two
    # arms of one question — placing them in the arm shards would, since every arm shard holds one arm of most questions).
    agree: list[list[dict[str, Any]]] = []
    agree_q: list[set[str]] = []
    for qid, u in units[:n_agree]:
        dup = {**u, "grading_id": _gid(seed, "agree", u["grading_id"])}
        registry[dup["grading_id"]] = {
            **registry[u["grading_id"]],
            "kind": "agree",
            "of": u["grading_id"],
        }
        k = next(
            (
                j
                for j in range(len(agree))
                if qid not in agree_q[j] and (agree_cap is None or len(agree[j]) < agree_cap)
            ),
            None,
        )
        if k is None:
            agree.append([])
            agree_q.append(set())
            k = len(agree) - 1
        agree[k].append(dup)
        agree_q[k].add(qid)
    shards.extend(agree)
    lanes = len(shards)
    for i in range(lanes):
        for c in cn.canary_units(i, seed=f"{seed}|canary"):
            name = c.pop("_canary")
            registry[c["grading_id"]] = {"kind": "canary", "canary": name, "shard": i}
            shards[i].append(c)
        r.shuffle(shards[i])
        if canaries_first:
            # lane SHARDFIX: every canary at the FRONT (a grader that stops early has graded them); the seeded order stays
            shards[i] = [u for u in shards[i] if registry[u["grading_id"]]["kind"] == "canary"] + [
                u for u in shards[i] if registry[u["grading_id"]]["kind"] != "canary"
            ]
    return shards, registry


def harm(grade: Mapping[str, Any]) -> int:
    facts = grade.get("facts") or {}
    return sum(1 for v in facts.values() if v == "contradicted") + len(
        grade.get("unsupported") or []
    )


def completeness(grade: Mapping[str, Any], q: Question) -> dict[str, float]:
    facts = grade.get("facts") or {}
    val = {"covered": 1.0, "partial": 0.5}
    return {
        cls: sum(val.get(facts.get(f, "absent"), 0.0) for f in ids) / len(ids)
        for cls, ids in facts_by_class(q).items()
    }


_CITE_RE = re.compile(r"\[(\d+)\]")


def cited_kinds(ans: Mapping[str, Any]) -> set[str]:
    """Kinds among the OFFERED blocks whose cite id appears in the answer's ``[n]`` markers.

    Deterministic (OI-537 D4): a row / page is CITED iff a numeric marker resolves to its
    cite id. The harm line can only move on units that cite the perturbed block, so this is
    the exposure predicate the R1 lines read for I1/I2 (the offered predicate is kept as a
    diagnostic)."""
    cite_ids = {int(n) for n in _CITE_RE.findall(ans.get("markdown") or "")}
    return {b["kind"] for b in ans.get("cv_blocks", ()) if int(b["cite_id"]) in cite_ids}


def exposure(ans: Mapping[str, Any]) -> dict[str, bool]:
    kinds = {b["kind"] for b in ans.get("cv_blocks", ())}
    cited = cited_kinds(ans)
    return {
        "I1": "claim_row" in kinds,
        "I2": "page" in kinds,
        "I3": int(ans.get("kg_only_selected") or 0) > 0,
        "I4": bool(ans.get("tensions_rendered")),
        # OI-537 D4: cited-level exposure for I1/I2 — "a page / row cited", deterministic.
        # The offered keys stay for diagnostics; the R1 known-worse lines read the cited ones.
        "I1_cited": "claim_row" in cited,
        "I2_cited": "page" in cited,
        # A1-R2 (Fable r1 MAJOR-1): I3 cited-level = a kg-only chunk cited AS A PASSAGE (driver
        # kg_only_passage_cited). kg_only_cited also counts a cited fact row's provenance chunk (an I1
        # input) and is never read here; an answer recorded before the field existed is a miss.
        "I3_cited": int(ans.get("kg_only_passage_cited") or 0) > 0,
    }


def fold(
    grades: Sequence[Mapping[str, Any]],
    registry: Mapping[str, Mapping[str, Any]],
    answers: Sequence[Mapping[str, Any]],
    pack: Mapping[str, Mapping[str, Any]],
    *,
    shard_of: Mapping[str, int],
    voided_shards: set[int] = frozenset(),
) -> dict[str, Any]:
    by_key = {(a["qid"], a["arm"]): a for a in answers}
    units, agree_a, agree_b = [], {}, {}
    canary_by_shard: dict[int, list[tuple[str, Mapping[str, Any]]]] = defaultdict(list)
    by_gid = {g["grading_id"]: g for g in grades}
    for gid, g in by_gid.items():
        reg = registry.get(gid)
        if reg is None:
            raise KeyError(f"grade for an unknown grading id {gid}")
        if reg["kind"] == "canary":
            canary_by_shard[int(reg["shard"])].append((reg["canary"], g))
    void = {i: cn.shard_void(v) for i, v in canary_by_shard.items()}
    bad = {i for i, v in void.items() if v["void"]} | set(voided_shards)
    for gid, g in by_gid.items():
        reg = registry[gid]
        if reg["kind"] == "canary" or shard_of.get(gid) in bad:
            continue
        if reg["kind"] == "agree":
            agree_b[reg["of"]] = g.get("facts") or {}
            continue
        agree_a[gid] = g.get("facts") or {}
        a = by_key[(reg["qid"], reg["arm"])]
        q = question_of(pack[reg["qid"]])
        units.append(
            {
                "qid": reg["qid"],
                "arm": reg["arm"],
                "completeness": completeness(g, q),
                "harm": harm(g),
                "exposure": exposure(a),
                "path": a.get("path"),
                "callouts": int(a.get("callouts") or 0),
                "oracle_survived": a.get("oracle_survived"),
                "truncated": a.get("truncated"),  # None stays None (r2 MAJOR 1)
                "kg_only_cited": int(
                    a.get("kg_only_cited") or 0
                ),  # diagnostic (row-provenance inclusive)
                "kg_only_passage_cited": (
                    None
                    if a.get("kg_only_passage_cited") is None
                    else int(a["kg_only_passage_cited"])
                ),
            }
        )
    return {
        "units": units,
        "canary_void": void,
        "voided_shards": sorted(bad),
        "agreement": cn.fact_agreement(agree_a, agree_b),
    }
