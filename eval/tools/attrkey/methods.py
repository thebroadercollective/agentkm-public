"""THE REPLAY: every candidate linking method as a pure function of one language's signal table (plan A3.7, S1, S2).

No model call, no database, no clock, no randomness. The result does not depend on the order of the table's
records (:func:`attrkey.table.build` sorts them, and every rule that looks at OTHER rows is computed on a whole
set at once), so there is no early stop and nothing to resume.

    M1   d3's CONTEXT answer at or above the threshold, label mass at or above the minimum, and no other candidate
         of the row within the gap
    M3   the pack verdict: a confident "same" on all three replicates and on the swap check; any flip abstains.
         Only inside the rows the pack leg covered. Reads no d3 signal.
    then, for M1 and for M3 alike:
         G7   a row with more than one key at or above the bar links to none
         the row-local guards G1, G2, G3, G4, G6 (:mod:`attrkey.guards`): any veto drops the pair
         = the WIDEST SET of that method
         G5, G8 computed ONCE on the widest set: the pairs they hold are dropped
         = the method's FINAL accepts
    M2   a final accept of M1, and d3's NAMES answer at the same threshold, and the key is nearest to the proposal
         by cosine and in the top 5 from the row's own name, and the row is the key's best row in its language
    M4   a final accept of M1 that is also a final accept of M3, on the same key
M2 and M4 therefore lie inside M1, and M4 inside M3, whatever the table holds: they only ever REMOVE pairs from a
final accept set, and they inherit that set's holds.

READINGS OF THE PLAN'S TEXT this module fixes (each on the split side; listed in the lane's REPORT):
  * "within the gap": a pair is dropped when another candidate's CONTEXT answer is within ``gap`` of it,
    equality included; so two candidates with the same answer never link.
  * G7 counts the keys at or above the bar BEFORE the other guards: a row the model accepts for two keys is
    ambiguous whatever a guard says about one of them.
  * a row with a candidate that has no d3 reading gets no M1 accept (bucket ``no_reading``).
  * G5's "existing aliases": the facts of the row's language that already sit under the key with an own-script
    name (:mod:`attrkey.table`, ``alias_incidence``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from attrkey import rule as R
from attrkey import schema as S
from attrkey.guards import ROW_LOCAL_GUARDS
from attrkey.table import SHORTLIST_TOP, Pair, Table

MODEL_METHODS = ("M1", "M3")
#: report-only arms (plan S2): a cosine threshold alone; value agreement on a shared entity alone
ARMS = ("COS", "VAL")
#: which widest set a method's holds come from
HOLDS_FROM = {"M1": ("M1",), "M2": ("M1",), "M3": ("M3",), "M4": ("M1", "M3")}


@dataclass(frozen=True)
class MethodConfig:
    """The numbers the methods read. ``threshold`` is the d3 OPERATING threshold (the fitted grid value plus the
    margin); None means not fitted, and M1, M2 and M4 then accept nothing."""

    threshold: float | None
    mass_min: float
    gap: float
    pack_confidence: float
    cosine_arm: float
    alias_cap: int = 3


@dataclass
class Replay:
    lang: str
    config: MethodConfig
    #: method -> its final accepts, sorted
    accepts: dict[str, list[Pair]]
    #: M1 / M3 -> the widest set (after G7 and the row-local guards, before G5 and G8)
    widest: dict[str, list[Pair]]
    #: M1 / M3 -> pair -> the set-based guards that hold it
    holds: dict[str, dict[Pair, tuple[str, ...]]]
    #: M1 / M3 -> pair the model accepted and a row-local guard vetoed -> the guards that vetoed it
    vetoes: dict[str, dict[Pair, tuple[str, ...]]]
    #: method -> what happened to each covered row (one bucket a row)
    buckets: dict[str, Counter[str]]
    #: method -> the covered rows
    covered: dict[str, list[str]]
    arms: dict[str, list[Pair]] = field(default_factory=dict)


# ------------------------------------------------------------------------------------------------ the model rules
def _m1_row(cands: list[Mapping[str, Any]], cfg: MethodConfig) -> tuple[str, str | None]:
    """(bucket, accepted key or None) for one row under M1's model rule and G7."""
    if cfg.threshold is None:
        return "not_fitted", None
    if not cands:
        return "none", None
    if any(c["context"] is None for c in cands):
        return "no_reading", None
    at_bar = [
        c
        for c in cands
        if c["context"]["p"] >= cfg.threshold and c["context"]["mass"] >= cfg.mass_min
    ]
    if not at_bar:
        return "none", None
    if len(at_bar) > 1:
        return "several", None
    top = at_bar[0]
    if any(c is not top and top["context"]["p"] - c["context"]["p"] <= cfg.gap for c in cands):
        return "gap", None
    return "model", top["key_id"]


def pack_same(pack: Mapping[str, Any] | None, floor: float) -> bool:
    """A confident "same" on every replicate and on the swap check."""
    if pack is None:
        return False
    readings = [*pack["replicates"], pack["swap"]]
    return len(pack["replicates"]) == 3 and all(
        r is not None and r["verdict"] == "same" and r["confidence"] >= floor for r in readings
    )


def _m3_row(cands: list[Mapping[str, Any]], cfg: MethodConfig) -> tuple[str, str | None]:
    read = [c for c in cands if c["pack"] is not None]
    if not read:
        return "none", None
    same = [c for c in read if pack_same(c["pack"], cfg.pack_confidence)]
    if len(same) > 1:
        return "several", None
    if same:
        return "model", same[0]["key_id"]

    def any_same(c: Mapping[str, Any]) -> bool:
        return any(
            r is not None and r["verdict"] == "same"
            for r in [*c["pack"]["replicates"], c["pack"]["swap"]]
        )

    return ("flip" if any(any_same(c) for c in read) else "none"), None


# ------------------------------------------------------------------------------------------------ the set guards
def set_holds(table: Table, widest: Iterable[Pair], alias_cap: int) -> dict[Pair, tuple[str, ...]]:
    """G5 and G8 over one widest set, computed for the whole set at once.

    G8: a key that would carry more than ``alias_cap`` aliases of the language in total (the ones it has and the
    ones this set would add) has ALL its pairs held. G5: within one key, a row is held when it sits on one entity
    in one document with another row of the set for that key, or with an alias of this language the key already
    has; both rows of such a pair are held.
    """
    by_key: dict[str, list[str]] = {}
    for row_id, key_id in widest:
        by_key.setdefault(key_id, []).append(row_id)
    out: dict[Pair, list[str]] = {}
    for key_id, row_ids in by_key.items():
        key = table.keys[key_id]
        if key["n_aliases"] + len(row_ids) > alias_cap:
            for r in row_ids:
                out.setdefault((r, key_id), []).append("G8")
        alias_places = set(key["alias_incidence"])
        places = {r: set(table.rows[r]["incidence"]) for r in row_ids}
        n_rows_at: Counter[str] = Counter(x for inc in places.values() for x in inc)
        for r, inc in places.items():
            if any(x in alias_places or n_rows_at[x] >= 2 for x in inc):
                out.setdefault((r, key_id), []).append("G5")
    return {p: tuple(sorted(g)) for p, g in out.items()}


def g5_blind(table: Table, widest: Iterable[Pair]) -> set[Pair]:
    """The pairs G5 had nothing to compare for: the key's only row in the set, and the key has no alias place."""
    n_rows = Counter(k for _, k in widest)
    return {(r, k) for r, k in widest if n_rows[k] == 1 and not table.keys[k]["alias_incidence"]}


# ------------------------------------------------------------------------------------------------ the replay
def best_rows(table: Table) -> dict[str, str | None]:
    """key -> the row of the language with the highest CONTEXT answer among ALL rows that shortlist it; None on a
    tie at the top (then no row is the key's best row)."""
    top: dict[str, tuple[float, str | None]] = {}
    for s in table.signals:
        if s["context"] is None:
            continue
        p, k = s["context"]["p"], s["key_id"]
        if k not in top or p > top[k][0]:
            top[k] = (p, s["row_id"])
        elif p == top[k][0]:
            top[k] = (p, None)
    return {k: r for k, (_, r) in top.items()}


def replay(table: Table, cfg: MethodConfig) -> Replay:
    by_row = table.by_row()
    sig = table.signal()
    covered = {
        "M1": sorted(table.rows),
        "M3": sorted(r for r, row in table.rows.items() if row["pack_covered"]),
    }
    covered["M2"], covered["M4"] = covered["M1"], covered["M3"]
    buckets: dict[str, Counter[str]] = {m: Counter() for m in R.METHODS}
    widest: dict[str, list[Pair]] = {}
    vetoes: dict[str, dict[Pair, tuple[str, ...]]] = {}
    holds: dict[str, dict[Pair, tuple[str, ...]]] = {}
    accepts: dict[str, list[Pair]] = {}
    row_bucket: dict[str, dict[str, str]] = {"M1": {}, "M3": {}}
    for method, rule in (("M1", _m1_row), ("M3", _m3_row)):
        wide: list[Pair] = []
        veto: dict[Pair, tuple[str, ...]] = {}
        for row_id in covered[method]:
            bucket, key_id = rule(by_row[row_id], cfg)
            if key_id is not None:
                pair = (row_id, key_id)
                hit = tuple(g for g in ROW_LOCAL_GUARDS if sig[pair]["guards"][g] is True)
                if hit:
                    veto[pair], bucket = hit, "vetoed"
                else:
                    wide.append(pair)
            row_bucket[method][row_id] = bucket
        held = set_holds(table, wide, cfg.alias_cap)
        for (row_id, _), _g in held.items():
            row_bucket[method][row_id] = "held"
        final = sorted(p for p in wide if p not in held)
        for row_id, _ in final:
            row_bucket[method][row_id] = "accepted"
        widest[method], vetoes[method], holds[method], accepts[method] = (
            sorted(wide),
            veto,
            held,
            final,
        )
        buckets[method].update(row_bucket[method].values())

    best = best_rows(table)
    m2: list[Pair] = []
    m1_final = set(accepts["M1"])
    m1_of_row = dict(accepts["M1"])  # one key a row: G7
    for row_id in covered["M2"]:
        pair = (row_id, m1_of_row[row_id]) if row_id in m1_of_row else None
        if pair is None:
            buckets["M2"]["not_m1"] += 1
            continue
        s = sig[pair]
        if s["names"] is None or cfg.threshold is None or s["names"]["p"] < cfg.threshold:
            buckets["M2"]["names"] += 1
        elif s["rank_prop"] != 1:
            buckets["M2"]["proposal_not_nearest"] += 1
        elif s["rank_own"] is None or s["rank_own"] > SHORTLIST_TOP:
            buckets["M2"]["own_name_not_top"] += 1
        elif best.get(pair[1]) != row_id:
            buckets["M2"]["not_best_row"] += 1
        else:
            buckets["M2"]["accepted"] += 1
            m2.append(pair)
    accepts["M2"] = sorted(m2)
    m3_final = set(accepts["M3"])
    accepts["M4"] = sorted(m1_final & m3_final)
    m4_rows = {r for r, _ in accepts["M4"]}
    for row_id in covered["M4"]:
        buckets["M4"]["accepted" if row_id in m4_rows else "not_both"] += 1

    arms: dict[str, list[Pair]] = {"COS": [], "VAL": []}
    for row_id, cands in by_row.items():
        scored = sorted(
            ((max(c["cos_own"] or 0.0, c["cos_prop"] or 0.0), c["key_id"]) for c in cands),
            reverse=True,
        )
        if (
            scored
            and scored[0][0] >= cfg.cosine_arm
            and (len(scored) == 1 or scored[1][0] < scored[0][0])
        ):
            arms["COS"].append((row_id, scored[0][1]))
        agree = [
            c["key_id"]
            for c in cands
            if c["signals"]["n_comparable"] > 0 and c["signals"]["n_conflict"] == 0
        ]
        if len(agree) == 1:
            arms["VAL"].append((row_id, agree[0]))
    return Replay(
        lang=table.lang,
        config=cfg,
        accepts=accepts,
        widest=widest,
        holds=holds,
        vetoes=vetoes,
        buckets=buckets,
        covered=covered,
        arms={a: sorted(v) for a, v in arms.items()},
    )


# ------------------------------------------------------------------------------------------------ label-free counts
def facts(table: Table, row_ids: Iterable[str]) -> int:
    return sum(table.rows[r]["n_facts"] for r in set(row_ids))


def yield_share(table: Table, rep: Replay, method: str) -> float:
    """Facts under the method's accepted rows over facts under the rows its legs covered (plan S4.3), so the pack
    cap does not make M3 and M4 look small."""
    under = facts(table, rep.covered[method])
    return facts(table, (r for r, _ in rep.accepts[method])) / under if under else 0.0


def blind_accepts(table: Table, rep: Replay, method: str) -> int:
    """Final accepts no non-model guard had anything to compare on (plan S1, WHAT NO GUARD SEES): G2, G3, G4 and
    G6 all had nothing, and G5 could not check the link in any widest set the method inherits."""
    sig = table.signal()
    g5 = [g5_blind(table, rep.widest[m]) for m in HOLDS_FROM[method]]
    return sum(
        all(sig[p]["guards"][g] is None for g in ("G2", "G3", "G4", "G6"))
        and all(p in b for b in g5)
        for p in rep.accepts[method]
    )


def by_cell(table: Table, pairs: Iterable[Pair]) -> dict[str, dict[str, int]]:
    out = {split: dict.fromkeys((S.STRATUM_HEAD, S.STRATUM_TAIL), 0) for split in S.SPLITS}
    for row_id, _ in pairs:
        row = table.rows[row_id]
        out[row["split"]][row["stratum"]] += 1
    return out


def counts(table: Table, rep: Replay) -> dict[str, Any]:
    """Everything label-free the plan's C2 reads, for one language. Counts only: committable."""
    sets = {m: set(rep.accepts[m]) for m in R.METHODS}
    names = list(R.METHODS)
    return {
        "lang": table.lang,
        "rows": by_cell(table, ((r, "") for r in table.rows)),
        "pairs": len(table.signals),
        "keys": len(table.keys),
        "covered_rows": {m: len(rep.covered[m]) for m in R.METHODS},
        "accepts": {m: by_cell(table, rep.accepts[m]) for m in R.METHODS},
        "accepts_total": {m: len(rep.accepts[m]) for m in R.METHODS},
        "yield_share": {m: round(yield_share(table, rep, m), 6) for m in R.METHODS},
        "overlap": {
            f"{a}&{b}": len(sets[a] & sets[b]) for i, a in enumerate(names) for b in names[i + 1 :]
        },
        "buckets": {m: dict(sorted(rep.buckets[m].items())) for m in R.METHODS},
        "guard_vetoes": {
            m: {g: sum(g in hit for hit in rep.vetoes[m].values()) for g in ROW_LOCAL_GUARDS}
            for m in MODEL_METHODS
        },
        "holds": {
            m: {g: sum(g in hit for hit in rep.holds[m].values()) for g in ("G5", "G8")}
            for m in MODEL_METHODS
        },
        "blind_accepts": {m: blind_accepts(table, rep, m) for m in R.METHODS},
        "arms": {a: len(v) for a, v in rep.arms.items()},
    }
