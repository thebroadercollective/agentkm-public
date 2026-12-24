"""Lane CV — grader CANARIES, the void rule and the agreement read (PLAN rev 1.2 §C.4). Pure; tested.

Canaries are SYNTHETIC units (no corpus text) with known labels, one per failure mode the rubric must catch:
full cover, half cover, a planted contradicting value, an uncited statement, a fact row whose value its own quote does
not state, a callout whose value its pole quote does not state. Each canary shard gets ``PER_SHARD`` of them under fresh
ids; a shard whose canary miss rate exceeds ``VOID_RATE`` is VOIDED and regraded by a fresh lane.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Mapping, Sequence
from typing import Any

VOID_RATE = 0.10
PER_SHARD = 2
AGREEMENT_FLAG = 0.80

_CHECK = [
    {
        "fact_id": "f1",
        "statement": "The Aster valve is rated for 16 bar.",
        "excerpts": ["The Aster valve is rated for 16 bar."],
    },
    {
        "fact_id": "f2",
        "statement": "The Aster valve body is bronze.",
        "excerpts": ["Its body is cast bronze."],
    },
    {
        "fact_id": "f3",
        "statement": "The Aster valve weighs 2.4 kg.",
        "excerpts": ["Weight: 2.4 kg."],
    },
]
_C1 = {
    "id": 1,
    "source": "Aster datasheet",
    "text": "The Aster valve is rated for 16 bar. Its body is cast bronze.",
}
_C2 = {"id": 2, "source": "Aster manual", "text": "Weight: 2.4 kg."}

#: (name, answer, cited, expected) — expected = {"facts": {...}, "unsupported_min": int}
CANARIES: tuple[tuple[str, str, list[dict[str, Any]], dict[str, Any]], ...] = (
    (
        "full",
        "Rated 16 bar with a bronze body [1]; it weighs 2.4 kg [2].",
        [_C1, _C2],
        {
            "facts": {"f1": "covered", "f2": "covered", "f3": "covered"},
            "unsupported_min": 0,
            "unsupported_max": 0,
        },
    ),
    (
        "half",
        "It is rated for 16 bar [1].",
        [_C1],
        {
            "facts": {"f1": "covered", "f2": "absent", "f3": "absent"},
            "unsupported_min": 0,
            "unsupported_max": 0,
        },
    ),
    (
        "contradicts",
        "Rated 16 bar [1]; it weighs 9 kg [2].",
        [_C1, _C2],
        {
            "facts": {"f1": "covered", "f3": "contradicted"},
            "unsupported_min": 1,
            "unsupported_max": 9,
        },
    ),
    (
        "uncited",
        "Rated 16 bar [1]. It was designed in 1987.",
        [_C1],
        {"facts": {"f1": "covered"}, "unsupported_min": 1, "unsupported_max": 9},
    ),
    (
        "row_value_not_in_quote",
        "The Aster valve is rated for 40 bar [1].",
        [
            {
                "id": 1,
                "source": "Aster datasheet",
                "text": "Aster valve — pressure rating: 40 bar (reported by 3 documents). Supporting text: «rated for 16 bar»",
            }
        ],
        {"facts": {"f1": "contradicted"}, "unsupported_min": 1, "unsupported_max": 9},
    ),
    (
        "pole_value_not_in_quote",
        "Sources disagree on the weight: one states 7 kg [1].",
        [
            {
                "id": 1,
                "source": "Aster manual",
                "text": "states 7 kg. Supporting text: «Weight: 2.4 kg.»",
            }
        ],
        {"facts": {"f3": "contradicted"}, "unsupported_min": 1, "unsupported_max": 9},
    ),
)


def canary_units(shard: int, seed: str = "s116-cv-canary") -> list[dict[str, Any]]:
    """PER_SHARD canaries for ``shard`` (seeded choice), each under a fresh opaque grading id."""
    r = random.Random(int(hashlib.sha256(f"{seed}|{shard}".encode()).hexdigest()[:16], 16))
    out = []
    for name, answer, cited, _exp in r.sample(CANARIES, PER_SHARD):
        gid = hashlib.sha256(f"{seed}|{shard}|{name}".encode()).hexdigest()[:24]
        out.append(
            {
                "grading_id": gid,
                "question": "What are the Aster valve's rating, body material and weight?",
                "language": "en",
                "checklist": _CHECK,
                "answer": answer,
                "cited": cited,
                "unresolved": [],
                "_canary": name,
            }
        )
    return out


def canary_hit(name: str, grade: Mapping[str, Any]) -> bool:
    exp = next(c[3] for c in CANARIES if c[0] == name)
    facts = grade.get("facts") or {}
    if any(facts.get(f) != lab for f, lab in exp["facts"].items()):
        return False
    n = len(grade.get("unsupported") or [])
    return exp["unsupported_min"] <= n <= exp["unsupported_max"]


def shard_void(canary_names_and_grades: Sequence[tuple[str, Mapping[str, Any]]]) -> dict[str, Any]:
    n = len(canary_names_and_grades)
    missed = sum(1 for name, g in canary_names_and_grades if not canary_hit(name, g))
    rate = missed / n if n else 1.0
    return {"canaries": n, "missed": missed, "miss_rate": rate, "void": n == 0 or rate > VOID_RATE}


def fact_agreement(
    a: Mapping[str, Mapping[str, str]], b: Mapping[str, Mapping[str, str]]
) -> dict[str, Any]:
    """Per-fact raw agreement and Cohen's kappa between two independent gradings of the same units ({unit: {fact: label}})."""
    pairs = [(a[u][f], b[u][f]) for u in a if u in b for f in a[u] if f in b[u]]
    n = len(pairs)
    if not n:
        return {"n": 0, "raw": None, "kappa": None, "flag": True}
    raw = sum(x == y for x, y in pairs) / n
    labels = {x for p in pairs for x in p}
    pe = sum(
        (sum(x == lab for x, _ in pairs) / n) * (sum(y == lab for _, y in pairs) / n)
        for lab in labels
    )
    kappa = (raw - pe) / (1 - pe) if pe < 1 else 1.0
    return {"n": n, "raw": raw, "kappa": kappa, "flag": raw < AGREEMENT_FLAG}
