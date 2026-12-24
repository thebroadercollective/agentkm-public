"""Seeded, stratified draws for the OI-380 certification (PLAN rev 1.1 row 2a).

Two draws, both over a FRAME (one record per tension: ``tension_id``, ``ttype``, ``pair_script``,
``same_document``):

* ``pilot_draw`` — ~150 in-scope tensions stratified by cell (ttype x script) and sub-stratum (same-doc /
  cross-doc), plus a thin OUT-OF-SCOPE slice (the abstain reading). Drawn BEFORE any machine verdict.
* ``cert_draw`` — the certification set, SCORE-FIRST from the frozen W3 decision log: per in-scope cell a
  number of machine DISMISSALS and KEEPS, each split across the sub-strata with a floor of ``min_sub`` per
  non-empty sub-stratum (B4's Horvitz-Thompson form is unreadable for a sub-stratum with no judged item)
  and KEEPS oversampled in the cross-document sub-stratum. Every drawn stratum's inclusion probability
  (drawn / population) is written into the manifest so the scorer can weight by the population counts.
  Disjoint from the pilot (asserted); the log must pass ``campaign.assert_log_certifiable`` first.

Cells are the CODE's ``pair_script`` values carried in the frame, never a SQL approximation.
"""

from __future__ import annotations

import hashlib
import random
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

IN_SCOPE_SCRIPTS = ("latin", "cyrillic")
#: governance has 3 tensions on the E-final store: out by construction (PLAN §0).
OUT_OF_SCOPE_TTYPES = ("governance",)
ACTION_KEEP, ACTION_DISMISS = "keep", "dismiss"


def cell_of(rec: Mapping[str, Any]) -> tuple[str, str]:
    return (str(rec["ttype"]), str(rec["pair_script"]))


def in_scope(rec: Mapping[str, Any]) -> bool:
    return rec["pair_script"] in IN_SCOPE_SCRIPTS and rec["ttype"] not in OUT_OF_SCOPE_TTYPES


def substratum(rec: Mapping[str, Any]) -> str:
    return "same" if rec["same_document"] else "cross"


def cell_key(cell: tuple[str, str]) -> str:
    return f"{cell[0]}/{cell[1]}"


def _rng(seed: int, *parts: str) -> random.Random:
    """A per-stratum RNG derived from the seed and the stratum name — so adding a stratum never
    reshuffles another stratum's draw."""
    h = hashlib.sha256(("|".join([str(seed), *parts])).encode()).hexdigest()
    return random.Random(int(h[:16], 16))


def _pick(ids: Sequence[str], k: int, rng: random.Random) -> list[str]:
    pool = sorted(ids)
    return sorted(rng.sample(pool, min(k, len(pool))))


@dataclass
class Draw:
    ids: list[str]
    strata: dict[str, dict[str, Any]] = field(default_factory=dict)

    def manifest(self) -> dict[str, Any]:
        return {
            "n": len(self.ids),
            "ids_sha256": ids_sha(self.ids),
            "strata": self.strata,
        }


def ids_sha(ids: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()


def _allocate(total: int, sizes: Mapping[str, int]) -> dict[str, int]:
    """Split ``total`` over the non-empty keys: equal shares first (capped at the stratum size), the
    remainder to the largest strata. Deterministic."""
    keys = sorted(k for k, v in sizes.items() if v > 0)
    out = dict.fromkeys(keys, 0)
    left = total
    while left > 0:
        open_ = [k for k in keys if out[k] < sizes[k]]
        if not open_:
            break
        share = max(1, left // len(open_))
        for k in sorted(open_, key=lambda k: (-sizes[k], k)):
            take = min(share, sizes[k] - out[k], left)
            out[k] += take
            left -= take
            if left == 0:
                break
    return out


def pilot_draw(
    frame: Sequence[Mapping[str, Any]], *, n: int = 150, out_of_scope_n: int = 10, seed: int
) -> Draw:
    by: dict[tuple[str, str], dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    oos: list[str] = []
    for r in frame:
        if in_scope(r):
            by[cell_of(r)][substratum(r)].append(str(r["tension_id"]))
        else:
            oos.append(str(r["tension_id"]))
    cells = {cell_key(c): sum(len(v) for v in subs.values()) for c, subs in by.items()}
    alloc = _allocate(n, cells)
    ids: list[str] = []
    strata: dict[str, dict[str, Any]] = {}
    for c, subs in sorted(by.items()):
        k = alloc.get(cell_key(c), 0)
        sub_alloc = _allocate(k, {s: len(v) for s, v in subs.items()})
        for s, v in sorted(subs.items()):
            got = _pick(v, sub_alloc.get(s, 0), _rng(seed, "pilot", cell_key(c), s))
            ids += got
            strata[f"{cell_key(c)}|{s}"] = {
                "population": len(v),
                "drawn": len(got),
                "pi": len(got) / len(v) if v else 0.0,
            }
    got = _pick(oos, out_of_scope_n, _rng(seed, "pilot", "out-of-scope"))
    ids += got
    strata["out-of-scope"] = {
        "population": len(oos),
        "drawn": len(got),
        "pi": len(got) / len(oos) if oos else 0.0,
    }
    return Draw(ids=sorted(ids), strata=strata)


class DrawRefused(ValueError):
    pass


def cert_draw(  # noqa: PLR0913 - every argument is a recorded term of the draw
    frame: Sequence[Mapping[str, Any]],
    decisions: Sequence[Mapping[str, Any]],
    *,
    pilot_ids: Iterable[str],
    design: Mapping[str, Mapping[str, int]],
    seed: int,
    min_sub: int = 10,
    keep_cross_weight: float = 2.0,
    certifiable: Any = None,
) -> Draw:
    """``design`` = ``{"ttype/script": {"dismiss": n_d, "keep": n_k}}`` over in-scope cells.

    ``certifiable`` = a callable raising on a log that is not certifiable (the CLI passes
    ``campaign.assert_log_certifiable`` bound to the door root and the ordinary sha). Pilot items and
    ABSTAIN records are never drawn; the abstain count per cell is reported.
    """
    if certifiable is not None:
        certifiable(decisions)
    pilot = set(pilot_ids)
    fr = {str(r["tension_id"]): r for r in frame}
    pools: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    abstain: dict[str, int] = defaultdict(int)
    for d in decisions:
        tid = str(d["tension_id"])
        r = fr.get(tid)
        if r is None:
            raise DrawRefused(f"decision for {tid} has no frame record — frame and log disagree")
        if not in_scope(r) or tid in pilot:
            continue
        act = d["action"]
        if act not in (ACTION_KEEP, ACTION_DISMISS):
            abstain[cell_key(cell_of(r))] += 1
            continue
        pools[(cell_key(cell_of(r)), act, substratum(r))].append(tid)
    ids: list[str] = []
    strata: dict[str, dict[str, Any]] = {}
    for ck, per_action in sorted(design.items()):
        for act, total in sorted(per_action.items()):
            if act not in (ACTION_KEEP, ACTION_DISMISS):
                raise DrawRefused(f"design action {act!r} is not keep/dismiss")
            sizes = {s: len(pools.get((ck, act, s), [])) for s in ("same", "cross")}
            alloc = _sub_alloc(
                total, sizes, min_sub=min_sub, cross_w=keep_cross_weight if act == "keep" else 1.0
            )
            for s in ("same", "cross"):
                pool = pools.get((ck, act, s), [])
                got = _pick(pool, alloc[s], _rng(seed, "cert", ck, act, s))
                ids += got
                strata[f"{ck}|{act}|{s}"] = {
                    "population": len(pool),
                    "drawn": len(got),
                    "pi": len(got) / len(pool) if pool else 0.0,
                }
        strata[f"{ck}|abstain"] = {"population": abstain.get(ck, 0), "drawn": 0, "pi": 0.0}
    if pilot & set(ids):
        raise DrawRefused(
            "certification draw overlaps the pilot"
        )  # pragma: no cover - guarded above
    return Draw(ids=sorted(ids), strata=strata)


def _sub_alloc(
    total: int, sizes: Mapping[str, int], *, min_sub: int, cross_w: float
) -> dict[str, int]:
    """Floor ``min_sub`` per non-empty sub-stratum (capped at its size), then the rest in proportion
    to population x weight (cross-doc weighted by ``cross_w``), capped at each size."""
    out = {s: min(min_sub, n) for s, n in sizes.items()}
    left = max(0, total - sum(out.values()))
    weights = {s: n * (cross_w if s == "cross" else 1.0) for s, n in sizes.items() if n > out[s]}
    while left > 0 and weights:
        wsum = sum(weights.values())
        progressed = False
        for s in sorted(weights, key=lambda s: -weights[s]):
            take = min(max(1, round(left * weights[s] / wsum)), sizes[s] - out[s], left)
            if take > 0:
                out[s] += take
                left -= take
                progressed = True
            if left == 0:
                break
        weights = {s: w for s, w in weights.items() if out[s] < sizes[s]}
        if not progressed:
            break
    return out


def spotcheck_draw(  # noqa: PLR0913
    *,
    cert_ids: Iterable[str],
    actions: Mapping[str, str],
    p1: Mapping[str, str],
    p2: Mapping[str, str],
    canary_ids: Iterable[str],
    min_total: int = 40,
    seed: int,
) -> Draw:
    """The OWNER's spot-check set, R-116-10 ("Rule, >=40"): EVERY certification item the machine
    DISMISSED on which the two Fable passes split (answered differently) ∪ EVERY canary / tripwire ∪ a
    seeded random fill from the remaining certification items up to at least ``min_total`` (the set may
    exceed it). Deterministic by seed; the strata record how many came from each arm of the rule."""
    cert = sorted(set(cert_ids))
    split = sorted(t for t in cert if actions.get(t) == ACTION_DISMISS and p1.get(t) != p2.get(t))
    cans = sorted(set(canary_ids))
    chosen = set(split) | set(cans)
    rest = sorted(set(cert) - chosen)
    need = max(0, min_total - len(chosen))
    fill = _pick(rest, need, _rng(seed, "spotcheck", "fill"))
    ids = sorted(chosen | set(fill))
    return Draw(
        ids=ids,
        strata={
            "dismissed_and_split": {"population": len(split), "drawn": len(split), "pi": 1.0},
            "canaries": {"population": len(cans), "drawn": len(cans), "pi": 1.0},
            "random_fill": {
                "population": len(rest),
                "drawn": len(fill),
                "pi": len(fill) / len(rest) if rest else 0.0,
            },
        },
    )
