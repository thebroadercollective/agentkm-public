"""OI-629 — R1 and THE GATE RULE, as PLAN.txt r3 section 2 pins them (one implementation; the reader and the GO script both
import it; tests pin it in LOCKSTEP with the committed simulation probes p12 / p18).

R1: per page delta = CER(arm W) - CER(arm B); m_d = the median delta of document d; T = the MEDIAN of the m_d; p = the exact
one-sided document sign-flip p of T (all 2^k flips). SEPARATES iff p <= ALPHA and T >= DELTA_MIN; DOES-NOT-SEPARATE ("no paired
effect of at least 0.10 CER") iff p > ALPHA and T < DELTA_MIN; INCONCLUSIVE otherwise. A reading below FLOOR_DOCS documents or
FLOOR_PAIRS pairs is REFUSED (no verdict).

THE GATE RULE: the pilot's paired page deltas are the effect pool (drawn doc-clustered, ADDED to the render-null); R1 is simulated
GATE_SIMS times at the realised test page counts for the known-worse case (render-null only) and the known-better case (render-null
+ x1.0 pilot pool). GO iff known-worse P(DNS) >= 0.80 and P(SEP) <= 0.05 AND known-better P(SEP) >= 0.80 and P(DNS) <= 0.05.
"""

from __future__ import annotations

import collections
import itertools
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from oi629 import common as C

_SIGNS: dict[int, np.ndarray] = {}


@dataclass(frozen=True)
class R1Result:
    verdict: str  # "SEP" | "DNS" | "INC"
    t: float
    p: float
    k: int

    def as_dict(self) -> dict[str, object]:
        return {"verdict": self.verdict, "T": self.t, "p": self.p, "k": self.k}


def r1(doc_deltas: Sequence[Sequence[float]]) -> R1Result:
    """R1 on per-document page-delta lists (no floors — see :func:`read`)."""
    m = np.array([float(np.median(np.asarray(d, dtype=float))) for d in doc_deltas])
    k = len(m)
    if k == 0:
        raise ValueError("R1 needs at least one document")
    if k not in _SIGNS:
        _SIGNS[k] = np.array(list(itertools.product((1.0, -1.0), repeat=k)))
    t = float(np.median(m))
    p = float((np.median(_SIGNS[k] * m, axis=1) >= t - 1e-12).mean())
    if p <= C.ALPHA and t >= C.DELTA_MIN:
        v = "SEP"
    elif p > C.ALPHA and t < C.DELTA_MIN:
        v = "DNS"
    else:
        v = "INC"
    return R1Result(v, t, p, k)


def floors(doc_deltas: dict[str, list[float]]) -> list[str]:
    """The refusals R1's floors raise (empty = the reading may be given)."""
    out = []
    k = sum(1 for v in doc_deltas.values() if v)
    n = sum(len(v) for v in doc_deltas.values())
    if k < C.FLOOR_DOCS:
        out.append(f"floor: {k} documents with a paired page < {C.FLOOR_DOCS}")
    if n < C.FLOOR_PAIRS:
        out.append(f"floor: {n} kept pairs < {C.FLOOR_PAIRS}")
    return out


def read(doc_deltas: dict[str, list[float]], *, apply_floors: bool = True) -> dict[str, object]:
    docs = {d: v for d, v in sorted(doc_deltas.items()) if v}
    refusals = floors(docs) if apply_floors else []
    out: dict[str, object] = {
        "documents": len(docs),
        "pairs": sum(len(v) for v in docs.values()),
        "doc_medians": {d: float(np.median(v)) for d, v in docs.items()},
        "refusals": refusals,
    }
    if docs and not refusals:
        out["r1"] = r1(list(docs.values())).as_dict()
    return out


def null_pool(path: Path = C.NULL_ROWS) -> list[list[float]]:
    """The render-null of record: p02's severe-page OLD(s102) - NEW(s126) deltas, grouped by document (p12's nulls())."""
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    by: dict[str, list[float]] = collections.defaultdict(list)
    for r in rows:
        if r["cls"] == "severe":
            by[r["slug"]].append(float(r["old_s102"]) - float(r["new_s126"]))
    return list(by.values())


def cell(
    rng: np.random.Generator,
    page_counts: Sequence[int],
    null: Sequence[Sequence[float]],
    pool: Sequence[Sequence[float]] | None,
    s: float,
    sims: int,
) -> dict[str, float]:
    """P(SEP / DNS / INC) of R1 at ``page_counts`` — p18's cell(), unchanged in arithmetic and draw order."""
    c: collections.Counter[str] = collections.Counter()
    for _ in range(sims):
        docs = []
        for n in page_counts:
            d = rng.choice(np.array(null[rng.integers(len(null))]), size=n, replace=True)
            if pool is not None:
                d = d + s * rng.choice(
                    np.array(pool[rng.integers(len(pool))]), size=n, replace=True
                )
            docs.append(d)
        c[r1(docs).verdict] += 1
    return {k: c[k] / sims for k in ("SEP", "DNS", "INC")}


def gate(
    pilot_pool: Sequence[Sequence[float]],
    page_counts: Sequence[int],
    *,
    null: Sequence[Sequence[float]] | None = None,
    sims: int = C.GATE_SIMS,
    seed: int = C.GATE_SEED,
) -> dict[str, object]:
    """THE GATE RULE. Returns {go, known_worse, known_better, ...}; both cells are always computed (the record shows both)."""
    pool = [list(map(float, d)) for d in pilot_pool if len(d)]
    if not pool:
        raise ValueError("the pilot pool is empty — no GO decision can be made")
    nul = null if null is not None else null_pool()
    rng = np.random.default_rng(seed)
    kw = cell(rng, page_counts, nul, None, 0.0, sims)
    kb = cell(rng, page_counts, nul, pool, 1.0, sims)
    kw_ok = kw["DNS"] >= C.GATE_KW_DNS_MIN and kw["SEP"] <= C.GATE_KW_SEP_MAX
    kb_ok = kb["SEP"] >= C.GATE_KB_SEP_MIN and kb["DNS"] <= C.GATE_KB_DNS_MAX
    return {
        "go": bool(kw_ok and kb_ok),
        "known_worse": kw,
        "known_better_x1": kb,
        "known_worse_ok": kw_ok,
        "known_better_ok": kb_ok,
        "page_counts": list(page_counts),
        "pilot_pool_docs": len(pool),
        "pilot_pool_pairs": sum(len(d) for d in pool),
        "sims": sims,
        "seed": seed,
    }
