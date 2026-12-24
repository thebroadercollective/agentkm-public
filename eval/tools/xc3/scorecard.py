"""XC3 AGGREGATE SCORECARD (B-CARD; DESIGN-XC3 r1 sections 4.1-4.7 and 4.9; owner R-146-46; controller D-1516,
D-1526). No automatic threshold: every figure is information and the owner chooses.

Reads ONLY the figure files of DESIGN-XC3 2.8 (the names scorer's rows and figures), 3.1 (legr_score's measures and
measures-detail per arm) and 3.3 (legs_w.py's weighted Leg S rows per arm), named in a CONFIG JSON (``--config``; the
format is ``CONFIG_SCHEMA`` below and in RUNBOOK-XC3-CARD). The pre-declared weights are the FROZEN file
(xc3-weights.json; ``FROZEN_WEIGHTS_SHA256``): any other byte refuses. The scorecard refuses unless XC3-DOOR (door.py)
read OPEN on THIS code and THIS weights file (``door`` in the config: the door must pass before any candidate figure
enters the scorecard, RV-XC3D-R1 n3).

THE ARITHMETIC (4.3): per (arm, measure m, language L) a share f between 0 and 1 (higher is better), a ratio of sums
over clusters of weighted rows [k1, k3, n1, n3] (k = k1 + w3 k3, n = n1 + w3 n3; FS and NC are 1 - k / n);
D = 100 (f(arm) - f(T)); S_L = SUM_m W_m D over the language's cells (a missing cell's weight re-scaled away, 4.4);
S = 1/2 S_en + 1/2 S_ru; S4 = 5/14 S_en + 5/14 S_ru + 2/14 S_zh + 2/14 S_fa; BENEFIT / REGRESSION = the positive /
negative terms of a score. T = T1 and T2 pooled (Leg R), the two reps pooled (Leg S). The 95 % ranges: 2,000 cluster
draws (seed 20261130), per language documents (Leg R: one draw for FK, NC, NK, RC) and passages (Leg S: one draw for
FR, FS) drawn apart; every range (arm - T, arm - X, top - arm, the yardstick) reads the SAME draws (paired). A draw in
which a cell has no denominator is dropped from every statistic that reads it, and counted.

Outputs (``--out`` DIR, written once): scorecard.json (figures, words, counts; no id, no text) and scorecard.txt (the
table, the score lines, the readings, the plain words, the recommendation's figures, the limits). Byte-deterministic:
no clock, sorted keys, rounded floats.

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -m xc3.scorecard score --config C --out DIR
    python -m xc3.scorecard config --out C --door F --names-dir D --legs-w ARM=DIR ... --legr ARM=MEAS,DETAIL ...
        [--absent ARM=REASON] [--unit-prompt-bytes ARM=N] [--health ARM=FILE] [--not-of-record]
                                                              writes the CONFIG JSON (every frozen arm by --legs-w
                                                              or --absent; RV-XC3CARD m4)
    python -m xc3.scorecard check-weights [--weights F]       prints the weights file's sha256 against the frozen one

No model, no network, no DB. Exit codes: 0 done, 2 refused.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
WEIGHTS_DEFAULT = HERE / "xc3-weights.json"
#: the pre-declared weights of DESIGN-XC3 r1 4.9 (with RV-XC3D-R1's nits; lane s146-xc3card 37a9f9a92). A changed
#: weight, measure, map, w3 or reading is a new revision of the design and a new constant here.
FROZEN_WEIGHTS_SHA256 = "4d2be980fa3b81f6bbf5a26202b941315079629fddab527b617da575dd7a078b"
SCHEMA = "xc3-scorecard/1"
CONFIG_SCHEMA = "xc3-card-config/1"
DOOR_SCHEMA = "xc3-door/1"
LEGS_W_SCHEMA = "xc3-legs-w/1"
LEGS_W_ROWS_SCHEMA = "xc3-legs-w-rows/1"
LANGS = ("en", "ru", "zh", "fa")
MEASURES = ("FR", "FS", "FK", "NC", "NK", "RC")
LEG = {"FR": "S", "FS": "S", "FK": "R", "NC": "R", "NK": "R", "RC": "R"}
#: the shares read as 1 - k / n (FS = 1 - the U share; NC = 1 - FH)
COMPLEMENT = frozenset({"FS", "NC"})
NAMES_MEASURES = ("NC", "NK")
#: the yardstick's two halves of today's prompt (T1 / rep 0 and T2 / rep 1)
HALVES = ("T1h", "T2h")
ND = 4
X13 = (
    "X13: A, B and C were written after their author read xp1's lost and false names on these same 148 chunks: "
    "their names figures on block S are IN-SAMPLE and a candidate's lead over X there is an upper estimate; block H "
    "(R8) is held out BY CHUNK (the 56 documents are shared with block S), the fairer reading of it"
)
X14 = (
    "X14: zh and fa hold 8 documents and 84 / 70 key facts each: their terms of S4 are noisy and S4's range shows it; "
    "S leaves them out for that reason alone"
)
LIMITS = (
    "X1: no WEIGHT was set on a figure of A, B, C or on any Leg S label; the weights' author knew the rough sign of X "
    "against T in FK, NC, NK, RC (R6, equal weights, stands beside)",
    "X2: the weights are a judgement of what matters, not a measurement; R6 shows whether the order depends on them",
    "X3: T has two Leg R runs, every other arm one: single-run arms are noisier; the ranges show it",
    "X4: A, B, C ran later than T and X, one at a time beside a production ingest; the identity is pinned, batch "
    "composition is not; duration, redo and transport counts are not comparable between the sittings",
    "X5: the names pool holds one prompt family four times and today's prompt twice; ONLY prints, per arm, the names "
    "only that arm listed",
    "X8: Leg S is 560 passages (key facts en 215, ru 171, zh 84, fa 70): a fact loss under 5-8 points (en, ru) or "
    "13-18 (zh, fa) is inside its noise",
    "X9: FK sees a loss of a tenth of the fact units and misses a twentieth, and is ONE-SIDED (a loss against T, never "
    "a gain); RC reads the citable share, not the volume; Leg R has no key",
    "X12: picking the best of four arms favours a lucky run: a lead smaller than its range is not a lead, and the best "
    "of four looks better than it is by about the noise",
    X13,
    X14,
    "X15 (D-1540; RV-XC3MERGE m4): in the merged cache a key that T and X agree on is served with T's reads, so its "
    "3.3 weight can be w3 even where X's own two reads agreed: a small, symmetric effect on cached rows; FR / FS are "
    "printed with and without the merge's conflict keys",
)
CHANCE_NOTE = (
    "with 6 measures x 4 languages x 4 arms about 5 BETTER / WORSE words appear by chance alone; the words are for "
    "the reader, nothing follows from them"
)
#: O1 (RV-XC3CARD; D-1537): how 4.7's preference reads, printed with the recommendation's figures; no rule changes
PREFERENCE_WORDS = (
    "4.7's preference is read on |REGRESSION| as an exact number first: today's prompt T has REGRESSION 0 by "
    "construction, so T is named whenever it is not separated from the top arm; the later keys (no WORSE cell in zh "
    "or fa, then X, then the shorter unit prompt) act only on an exact tie of every key before them; these are "
    "figures, and the owner chooses (R-146-46)"
)
#: the keys of 4.7's preference, in order (the last, the frozen arm order, only makes the order total)
PREFERENCE_KEYS = (
    "abs_regression",
    "worse_cell_in_zh_or_fa",
    "is_X",
    "unit_prompt_bytes",
    "arm_order",
)


class CardRefused(RuntimeError):
    """A door of the scorecard refused (exit 2)."""


Cell = list[float]  # [k1, k3, n1, n3]
Rows = dict[str, Cell]  # cluster id -> cell


# ================================================================================================== small helpers
def sha256_file(p: Path | str) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def rnd(x: float | None, nd: int = ND) -> float | None:
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return None
    return round(float(x), nd)


def read_json(p: Path | str) -> Any:
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CardRefused(f"{p}: unreadable ({type(e).__name__})") from e


def dump(obj: Any) -> str:
    return json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True) + "\n"


def frac(x: Any) -> float:
    return float(Fraction(str(x)))


def cell4(v: Sequence[Any]) -> Cell:
    """A row as [k1, k3, n1, n3]; a two-number row [k, n] is weight-1 only ([k, 0, n, 0])."""
    if len(v) == 4:
        return [float(v[0]), float(v[1]), float(v[2]), float(v[3])]
    if len(v) == 2:
        return [float(v[0]), 0.0, float(v[1]), 0.0]
    raise CardRefused(f"a row of {len(v)} numbers (wanted [k, n] or [k1, k3, n1, n3])")


def add_rows(a: Mapping[str, Cell], b: Mapping[str, Cell]) -> Rows:
    out: Rows = {}
    for c in sorted(set(a) | set(b)):
        x, y = a.get(c, [0.0] * 4), b.get(c, [0.0] * 4)
        out[c] = [x[i] + y[i] for i in range(4)]
    return out


def kn(rows: Mapping[str, Cell], w3: float) -> tuple[float, float]:
    k = n = 0.0
    for c in sorted(rows):
        r = rows[c]
        k += r[0] + w3 * r[1]
        n += r[2] + w3 * r[3]
    return k, n


def share(measure: str, k: float, n: float) -> float | None:
    if n <= 0:
        return None
    v = k / n
    return 1.0 - v if measure in COMPLEMENT else v


# ================================================================================================== the weights
@dataclass(frozen=True)
class Reading:
    rid: str
    w3: float
    names_variant: str  # "R0" or the reading id whose names rows it reads
    equal: bool


@dataclass(frozen=True)
class Weights:
    raw: Mapping[str, Any]
    sha256: str
    W: Mapping[str, float]
    lang_weights: Mapping[str, Mapping[str, float]]  # "S" / "S4" -> language -> weight
    w3: float
    arms: tuple[str, ...]
    variants: Mapping[str, str | None]
    draws: int
    seed: int
    readings: tuple[Reading, ...]


def load_weights(
    path: Path | str = WEIGHTS_DEFAULT, *, frozen: str | None = FROZEN_WEIGHTS_SHA256
) -> Weights:
    """The pre-declared weights (DESIGN-XC3 4.9). ``frozen`` None = a synthesized weights file (tests only)."""
    p = Path(path)
    sha = sha256_file(p)
    if frozen is not None and sha != frozen:
        raise CardRefused(
            f"the weights file's sha256 {sha[:12]}... is not the frozen one {frozen[:12]}... (DESIGN-XC3 4.9: a "
            "changed weight is a new revision of the design)"
        )
    raw = read_json(p)
    if raw.get("schema") != "xc3-weights/1":
        raise CardRefused("weights: schema is not xc3-weights/1")
    W = {m["id"]: frac(m["weight"]) for m in raw["measures"]}
    if tuple(W) != MEASURES:
        raise CardRefused(f"weights: the measures are {tuple(W)}, the scorecard reads {MEASURES}")
    if sum(Fraction(str(m["weight"])) for m in raw["measures"]) != 1:
        raise CardRefused("weights: the measure weights do not sum to 1")
    lw: dict[str, dict[str, float]] = {}
    for sid in ("S", "S4"):
        ws = raw["scores"][sid]["weights"]
        if sum(Fraction(str(v)) for v in ws.values()) != 1 or any(lg not in LANGS for lg in ws):
            raise CardRefused(
                f"weights: score {sid}'s language weights do not sum to 1 over {LANGS}"
            )
        lw[sid] = {lg: frac(v) for lg, v in ws.items()}
    w3 = frac(raw["w3"]["primary"])
    rds: list[Reading] = []
    for r in raw["readings"]:
        rid = str(r["id"])
        if r.get("is") == "S4":
            continue  # R7 IS S4: printed on the score lines, not in the readings table
        variant = "R0"
        if r.get("map") == "strict" and rid != "R0":
            variant = rid
        if r.get("handle") == "every_record" and rid != "R0":
            variant = rid
        if r.get("labels") == "ROUND2":
            variant = rid
        if r.get("names_block") == "H":
            variant = rid
        rds.append(
            Reading(
                rid=rid,
                w3=frac(r["w3"]) if "w3" in r else w3,
                names_variant=variant,
                equal=r.get("measure_weights") == "equal",
            )
        )
    if not rds or rds[0].rid != "R0":
        raise CardRefused("weights: the first reading is not R0")
    arms = tuple(raw["arms"]["order"])
    if arms[0] != "T" or "X" not in arms:
        raise CardRefused("weights: the arm order must start with T and hold X")
    return Weights(
        raw=raw,
        sha256=sha,
        W=W,
        lang_weights=lw,
        w3=w3,
        arms=arms,
        variants=dict(raw["arms"]["variants"]),
        draws=int(raw["bootstrap"]["draws"]),
        seed=int(raw["bootstrap"]["seed"]),
        readings=tuple(rds),
    )


# ================================================================================================== the card's input
@dataclass
class CardInput:
    """Everything the arithmetic reads, in memory (built from the config's files, or by the door from synthesized
    material). rows[variant][measure][language][arm] = per-cluster rows; variant "R0" is the primary; the names
    readings' own rows sit under their reading id (R3, R4, R5, R8); "conflict_out" holds FR / FS with the Leg S
    merge's conflict keys left out (printed only). halves[measure][language][T1h | T2h] = the yardstick's rows."""

    arms: list[str]
    absent: dict[str, str] = field(default_factory=dict)
    rows: dict[str, dict[str, dict[str, dict[str, Rows]]]] = field(default_factory=dict)
    halves: dict[str, dict[str, dict[str, Rows]]] = field(default_factory=dict)
    withheld: dict[tuple[str, str], str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    shown: dict[str, Any] = field(default_factory=dict)
    unit_prompt_bytes: dict[str, int | None] = field(default_factory=dict)
    first_lines: list[str] = field(default_factory=list)

    def put(
        self, variant: str, measure: str, lang: str, arm: str, rows: Mapping[str, Cell]
    ) -> None:
        self.rows.setdefault(variant, {}).setdefault(measure, {}).setdefault(lang, {})[arm] = {
            str(c): cell4(v) for c, v in rows.items()
        }

    def get(self, variant: str, measure: str, lang: str, arm: str) -> Rows | None:
        return ((self.rows.get(variant) or {}).get(measure) or {}).get(lang, {}).get(arm)


def rows_variant(rd: Reading, measure: str) -> str:
    return rd.names_variant if measure in NAMES_MEASURES else "R0"


# ================================================================================================== one reading
def compute_reading(card: CardInput, wt: Weights, rd: Reading) -> dict[str, Any]:
    """Point figures of one reading: f, the missing cells, D, S_L, S, S4, BENEFIT, REGRESSION and the terms."""
    arms = card.arms
    f: dict[str, dict[str, dict[str, float | None]]] = {a: {m: {} for m in MEASURES} for a in arms}
    raw: dict[str, dict[str, dict[str, list[float]]]] = {a: {m: {} for m in MEASURES} for a in arms}
    missing: dict[str, str] = {}
    for m in MEASURES:
        var = rows_variant(rd, m)
        for lg in LANGS:
            why = card.withheld.get((m, lg))
            for a in arms:
                r = card.get(var, m, lg, a)
                if r is None:
                    why = why or f"no rows for arm {a}" + (
                        f" (reading {var})" if var != "R0" else ""
                    )
                    f[a][m][lg] = None
                    continue
                k, n = kn(r, rd.w3)
                raw[a][m][lg] = [k, n]
                v = share(m, k, n)
                f[a][m][lg] = v
                if v is None:
                    why = why or f"arm {a} has no denominator"
            if why:
                missing[f"{m}|{lg}"] = why
    Wb = {m: (1.0 / len(MEASURES) if rd.equal else wt.W[m]) for m in MEASURES}
    D: dict[str, dict[str, dict[str, float | None]]] = {a: {m: {} for m in MEASURES} for a in arms}
    SL: dict[str, dict[str, float | None]] = {a: {} for a in arms}
    wl: dict[str, dict[str, float]] = {}
    for lg in LANGS:
        avail = [m for m in MEASURES if f"{m}|{lg}" not in missing]
        tot = sum(Wb[m] for m in avail)
        wl[lg] = {m: Wb[m] / tot for m in avail} if tot > 0 else {}
        for a in arms:
            for m in MEASURES:
                fa, ft = f[a][m].get(lg), f["T"][m].get(lg)
                D[a][m][lg] = (
                    100.0 * (fa - ft)
                    if (fa is not None and ft is not None and m in wl[lg])
                    else None
                )
            SL[a][lg] = (
                sum(wl[lg][m] * float(D[a][m][lg] or 0.0) for m in wl[lg]) if wl[lg] else None
            )
    scores: dict[str, dict[str, Any]] = {}
    for sid, lws in wt.lang_weights.items():
        unread = [lg for lg in lws if not wl[lg]]
        per: dict[str, Any] = {}
        for a in arms:
            if unread:
                per[a] = {"score": None, "why": f"no cell in {unread}"}
                continue
            terms = {
                f"{m}|{lg}": lws[lg] * wl[lg][m] * float(D[a][m][lg] or 0.0)
                for lg in sorted(lws)
                for m in wl[lg]
            }
            ben = sum(v for v in terms.values() if v > 0)
            reg = sum(v for v in terms.values() if v < 0)
            per[a] = {"score": ben + reg, "benefit": ben, "regression": reg, "terms": terms}
        scores[sid] = per
    return {
        "reading": rd.rid,
        "w3": rd.w3,
        "f": f,
        "kn": raw,
        "missing": missing,
        "lang_measure_weights": wl,
        "D": D,
        "S_L": SL,
        "scores": scores,
    }


# ================================================================================================== the ranges
def _series(
    card: CardInput, rd: Reading, r8: Reading | None
) -> list[tuple[str, str, str, str, Rows]]:
    """(series id, leg, language, measure, rows) of every row set the draws read: R0's arms and halves, and R8's names
    rows (the Against X lines' block H)."""
    out: list[tuple[str, str, str, str, Rows]] = []
    for m in MEASURES:
        for lg in LANGS:
            for a in card.arms:
                r = card.get("R0", m, lg, a)
                if r is not None:
                    out.append((f"R0|{m}|{lg}|{a}", LEG[m], lg, m, r))
            for h in HALVES:
                r = ((card.halves.get(m) or {}).get(lg) or {}).get(h)
                if r is not None:
                    out.append((f"half|{m}|{lg}|{h}", LEG[m], lg, m, r))
            if r8 is not None and m in NAMES_MEASURES:
                for a in card.arms:
                    r = card.get(r8.names_variant, m, lg, a)
                    if r is not None:
                        out.append((f"R8|{m}|{lg}|{a}", LEG[m], lg, m, r))
    return out


def draw_values(card: CardInput, wt: Weights, rd: Reading, r8: Reading | None) -> dict[str, Any]:
    """Every series' share in each of the ``wt.draws`` cluster draws (numpy arrays; NaN = no denominator)."""
    import numpy as np

    series = _series(card, rd, r8)
    clusters: dict[tuple[str, str], list[str]] = {}
    acc: dict[tuple[str, str], set[str]] = {}
    for _sid, leg, lg, _m, rows in series:
        acc.setdefault((lg, leg), set()).update(rows)
    for key, cs in acc.items():
        clusters[key] = sorted(cs)
    rng = np.random.default_rng(wt.seed)
    counts = {key: np.zeros((wt.draws, len(cs)), dtype=float) for key, cs in clusters.items()}
    for b in range(wt.draws):
        for lg in LANGS:
            for leg in ("R", "S"):
                key = (lg, leg)
                if key not in clusters or not clusters[key]:
                    continue
                n = len(clusters[key])
                idx = rng.integers(0, n, n)
                counts[key][b] = np.bincount(idx, minlength=n)
    vals: dict[str, Any] = {}
    point: dict[str, float | None] = {}
    for sid, leg, lg, m, rows in series:
        cs = clusters[(lg, leg)]
        K = np.asarray([rows.get(c, [0.0] * 4)[0] + rd.w3 * rows.get(c, [0.0] * 4)[1] for c in cs])
        N = np.asarray([rows.get(c, [0.0] * 4)[2] + rd.w3 * rows.get(c, [0.0] * 4)[3] for c in cs])
        sk, sn = counts[(lg, leg)] @ K, counts[(lg, leg)] @ N
        with np.errstate(divide="ignore", invalid="ignore"):
            v = np.where(sn > 0, sk / np.where(sn > 0, sn, 1.0), np.nan)
        vals[sid] = 1.0 - v if m in COMPLEMENT else v
        k, n = kn(rows, rd.w3)
        point[sid] = share(m, k, n)
    return {
        "vals": vals,
        "point": point,
        "clusters": {f"{lg}|{leg}": len(cs) for (lg, leg), cs in sorted(clusters.items())},
    }


def pct(arr: Any) -> dict[str, Any]:
    import numpy as np

    a = np.asarray(arr, dtype=float)
    fin = a[np.isfinite(a)]
    if not fin.size:
        return {"lo": None, "hi": None, "draws_used": 0}
    lo, hi = np.percentile(fin, 2.5), np.percentile(fin, 97.5)
    return {"lo": rnd(float(lo)), "hi": rnd(float(hi)), "draws_used": int(fin.size)}


def word(rng: Mapping[str, Any] | None) -> str:
    if not rng or rng.get("lo") is None or rng.get("hi") is None:
        return "NOT READ"
    if rng["lo"] > 0:
        return "BETTER"
    if rng["hi"] < 0:
        return "WORSE"
    return "NO CLEAR DIFFERENCE"


def ranges(
    card: CardInput, wt: Weights, pt: Mapping[str, Any], r8: Reading | None
) -> dict[str, Any]:
    """The 95 % ranges of R0 (4.3): every cell's D against T, each score, each arm's score minus X's, top minus each
    arm, the yardstick; and R8's names cells against X (the Against X lines)."""
    import numpy as np

    rd = wt.readings[0]
    dv = draw_values(card, wt, rd, r8)
    vals = dv["vals"]
    arms = card.arms
    wl = pt["lang_measure_weights"]
    nan = np.full(wt.draws, np.nan)

    def v(sid: str) -> Any:
        return vals.get(sid, nan)

    Db: dict[str, dict[str, dict[str, Any]]] = {a: {m: {} for m in MEASURES} for a in arms}
    out_D: dict[str, dict[str, dict[str, Any]]] = {a: {m: {} for m in MEASURES} for a in arms}
    for a in arms:
        for m in MEASURES:
            for lg in LANGS:
                if m not in wl[lg]:
                    continue
                d = 100.0 * (v(f"R0|{m}|{lg}|{a}") - v(f"R0|{m}|{lg}|T"))
                Db[a][m][lg] = d
                out_D[a][m][lg] = (
                    pct(d) if a != "T" else {"lo": 0.0, "hi": 0.0, "draws_used": wt.draws}
                )

    def score_draws(a: str, sid: str) -> Any:
        tot = np.zeros(wt.draws)
        for lg, lw in wt.lang_weights[sid].items():
            if not wl[lg]:
                return nan
            for m, w in wl[lg].items():
                tot = tot + lw * w * Db[a][m][lg]
        return tot

    sb = {sid: {a: score_draws(a, sid) for a in arms} for sid in wt.lang_weights}
    out_S: dict[str, Any] = {}
    for sid, per in sb.items():
        blk: dict[str, Any] = {"score": {}, "minus_X": {}, "top_minus": {}}
        for a in arms:
            blk["score"][a] = (
                pct(per[a]) if a != "T" else {"lo": 0.0, "hi": 0.0, "draws_used": wt.draws}
            )
            if a != "X" and "X" in per:
                blk["minus_X"][a] = pct(per[a] - per["X"])
        pts = {a: pt["scores"][sid][a]["score"] for a in arms}
        if all(x is not None for x in pts.values()):
            top = max(arms, key=lambda a: (pts[a], -arms.index(a)))
            blk["top"] = top
            for a in arms:
                if a != top:
                    blk["top_minus"][a] = pct(per[top] - per[a])
        out_S[sid] = blk
    # the yardstick: T's first half minus its second half, each against pooled T
    yard: dict[str, Any] = {}
    for sid, lws in wt.lang_weights.items():
        tot_b = np.zeros(wt.draws)
        tot_p = 0.0
        ok = True
        for lg, lw in lws.items():
            for m, w in wl[lg].items():
                h1, h2 = f"half|{m}|{lg}|T1h", f"half|{m}|{lg}|T2h"
                if (
                    h1 not in vals
                    or h2 not in vals
                    or dv["point"][h1] is None
                    or dv["point"][h2] is None
                ):
                    ok = False
                    continue
                tot_b = tot_b + lw * w * 100.0 * (vals[h1] - vals[h2])
                tot_p += lw * w * 100.0 * (float(dv["point"][h1]) - float(dv["point"][h2]))
        yard[sid] = (
            {"point": rnd(tot_p), **pct(tot_b)}
            if ok
            else {"point": None, "why": "a half of today's prompt has no rows for a cell"}
        )
    # R8's names cells against X (block H), for the Against X lines
    r8x: dict[str, Any] = {}
    if r8 is not None:
        for a in arms:
            if a in ("T", "X"):
                continue
            for m in NAMES_MEASURES:
                for lg in LANGS:
                    s1, s2 = f"R8|{m}|{lg}|{a}", f"R8|{m}|{lg}|X"
                    if s1 in vals and s2 in vals:
                        p1, p2 = dv["point"][s1], dv["point"][s2]
                        r8x.setdefault(a, {}).setdefault(m, {})[lg] = {
                            "point": rnd(100.0 * (p1 - p2))
                            if p1 is not None and p2 is not None
                            else None,
                            **pct(100.0 * (vals[s1] - vals[s2])),
                        }
    # each cell against X on block S (R0), for the Against X lines
    r0x: dict[str, Any] = {}
    for a in arms:
        if a in ("T", "X"):
            continue
        for m in MEASURES:
            for lg in LANGS:
                if m in wl[lg]:
                    r0x.setdefault(a, {}).setdefault(m, {})[lg] = pct(Db[a][m][lg] - Db["X"][m][lg])
    return {
        "D": out_D,
        "scores": out_S,
        "yardstick": yard,
        "against_x_R0": r0x,
        "against_x_R8": r8x,
        "clusters": dv["clusters"],
        "draws": wt.draws,
        "seed": wt.seed,
    }


# ================================================================================================== the recommendation
def worse_cells(rg: Mapping[str, Any], arm: str) -> list[str]:
    return sorted(
        f"{m} {lg}"
        for m, by in (rg["D"].get(arm) or {}).items()
        for lg, r in by.items()
        if word(r) == "WORSE"
    )


def recommendation(
    card: CardInput,
    wt: Weights,
    pt: Mapping[str, Any],
    rg: Mapping[str, Any],
    order_stable: Mapping[str, Any],
) -> dict[str, Any]:
    """4.7's FIGURES (the controller words the recommendation): per score the top arm, every arm not separated from
    it (the paired range of top minus arm includes 0), the preference order (|REGRESSION|, no WORSE cell in zh or
    fa, X, the shorter unit prompt) and the arm it names; then whether S and S4 name the same arm."""
    out: dict[str, Any] = {}
    named: dict[str, str | None] = {}
    for sid in wt.lang_weights:
        blk = rg["scores"][sid]
        top = blk.get("top")
        if top is None:
            out[sid] = {"named": None, "why": "a score is not read for every arm"}
            named[sid] = None
            continue
        tied = [
            a
            for a, r in sorted(blk["top_minus"].items())
            if r["lo"] is not None and r["lo"] <= 0 <= r["hi"]
        ]
        group = [top, *[a for a in card.arms if a in tied]]

        def key(a: str, sid: str = sid) -> tuple[Any, ...]:
            reg = abs(float(pt["scores"][sid][a].get("regression") or 0.0))
            zf = any(c.endswith((" zh", " fa")) for c in worse_cells(rg, a))
            ub = card.unit_prompt_bytes.get(a)
            return (
                round(reg, 9),
                zf,
                a != "X",
                ub if ub is not None else math.inf,
                card.arms.index(a),
            )

        pref = sorted(group, key=key)
        # O1: which key of 4.7 put the named arm before the next (an exact tie of every key before it)
        if len(pref) == 1:
            decided = "the top arm alone (no arm is not separated from it)"
        else:
            k0, k1 = key(pref[0]), key(pref[1])
            decided = next(PREFERENCE_KEYS[i] for i in range(len(k0)) if k0[i] != k1[i])
        words: list[str] = []
        if pref[0] == "T" and top != "T":
            words.append(
                f"{sid}: today's prompt T is named: it is not separated from the top arm {top} and its REGRESSION is "
                "0 by construction"
            )
        if len(pref) > 1 and decided != "abs_regression":
            words.append(
                f"{sid}: {pref[0]} and {pref[1]} tie exactly on every key before {decided}; {decided} names {pref[0]}"
            )
        out[sid] = {
            "decided_by": decided,
            "words": words,
            "top": top,
            "top_score": rnd(pt["scores"][sid][top]["score"]),
            "not_separated_from_top": {a: blk["top_minus"][a] for a in tied},
            "separated_from_top": {
                a: r for a, r in sorted(blk["top_minus"].items()) if a not in tied
            },
            "preference_order": [
                {
                    "arm": a,
                    "abs_regression": rnd(
                        abs(float(pt["scores"][sid][a].get("regression") or 0.0))
                    ),
                    "worse_cell_in_zh_or_fa": any(
                        c.endswith((" zh", " fa")) for c in worse_cells(rg, a)
                    ),
                    "is_X": a == "X",
                    "unit_prompt_bytes": card.unit_prompt_bytes.get(a),
                }
                for a in pref
            ],
            "named": pref[0],
            "worse_cells_of_named": worse_cells(rg, pref[0]),
        }
        named[sid] = pref[0]
    same = named.get("S") is not None and named.get("S") == named.get("S4")
    diff: dict[str, Any] = {}
    diff_fa: float | None = None
    if not same and named.get("S") and named.get("S4"):
        a, b = named["S"], named["S4"]
        for lg in LANGS:
            sa, sb_ = pt["S_L"][a].get(lg), pt["S_L"][b].get(lg)
            d = rnd(sa - sb_) if sa is not None and sb_ is not None else None
            # 4.2 (INV.05d; R-143-38; RV-XC3CARD m6): fa apart, never beside another language's figure
            if lg == "fa":
                diff_fa = d
            else:
                diff[lg] = d
    cand_r8 = order_stable.get("R8_against_X") or {}
    return {
        "per_score": out,
        "S_and_S4_name_the_same_arm": same,
        "named": sorted({x for x in named.values() if x}),
        "language_score_difference_S_named_minus_S4_named": diff,
        "language_score_difference_fa_read_alone": diff_fa,
        "preference_words": PREFERENCE_WORDS,
        "order_stable": {sid: order_stable.get(sid) for sid in wt.lang_weights},
        "R8_place_against_X": {
            a: cand_r8.get(a) for a in named.values() if a and a not in ("T", "X")
        },
        "note": "choosing a prompt is not deploying it: the variant is dark and lane-only; adoption is its own FULL-tier "
        "production change, after the owner's choice",
    }


# ================================================================================================== the readings
def order_of(per: Mapping[str, Any], arms: Sequence[str]) -> list[str] | None:
    pts = {a: per[a]["score"] for a in arms}
    if any(v is None for v in pts.values()):
        return None
    return sorted(arms, key=lambda a: (-round(float(pts[a]), 9), arms.index(a)))


def readings_table(card: CardInput, wt: Weights) -> tuple[dict[str, Any], dict[str, Any]]:
    """S and S4 of every arm under every reading (R0-R6, R8; R7 is S4 itself), the order of the arms, whether it is
    the same under every reading, and each candidate's place against X under R8."""
    tab: dict[str, Any] = {}
    for rd in wt.readings:
        avail = (
            all(
                card.get(rd.names_variant, m, lg, a) is not None
                for m in NAMES_MEASURES
                for lg in LANGS
                for a in card.arms
            )
            or rd.names_variant == "R0"
        )
        if not avail:
            tab[rd.rid] = {"available": False, "why": f"no names rows for reading {rd.rid}"}
            continue
        pr = compute_reading(card, wt, rd)
        tab[rd.rid] = {
            "available": True,
            "missing": pr["missing"],
            **{
                sid: {a: rnd(pr["scores"][sid][a]["score"]) for a in card.arms}
                for sid in wt.lang_weights
            },
            "order": {sid: order_of(pr["scores"][sid], card.arms) for sid in wt.lang_weights},
        }
    stable: dict[str, Any] = {}
    for sid in wt.lang_weights:
        orders = {r: t["order"][sid] for r, t in tab.items() if t.get("available")}
        base = orders.get("R0")
        stable[sid] = {
            "same_under_every_reading": all(o == base for o in orders.values()) if base else None,
            "differs_under": sorted(r for r, o in orders.items() if o != base),
            "not_available": sorted(r for r, t in tab.items() if not t.get("available")),
        }
    r8x: dict[str, Any] = {}
    if tab.get("R8", {}).get("available") and tab.get("R0", {}).get("available"):
        for a in card.arms:
            if a in ("T", "X"):
                continue
            r8x[a] = {}
            for sid in wt.lang_weights:
                p0, p8 = tab["R0"][sid], tab["R8"][sid]
                if None in (p0.get(a), p0.get("X"), p8.get(a), p8.get("X")):
                    r8x[a][sid] = None
                    continue
                s0 = (p0[a] > p0["X"]) - (p0[a] < p0["X"])
                s8 = (p8[a] > p8["X"]) - (p8[a] < p8["X"])
                r8x[a][sid] = {
                    "R0_minus_X": rnd(p0[a] - p0["X"]),
                    "R8_minus_X": rnd(p8[a] - p8["X"]),
                    "holds": s0 == s8,
                }
    stable["R8_against_X"] = r8x
    return tab, stable


# ================================================================================================== the whole card
def score_card(card: CardInput, wt: Weights) -> dict[str, Any]:
    """The scorecard document (scorecard.json): R0's figures, its ranges and words, the readings, the
    recommendation's figures. Pure: the same input gives the same bytes."""
    if card.arms[:1] != ["T"] or "X" not in card.arms:
        raise CardRefused("the card needs arm T first and arm X")
    for a in card.arms:
        if a not in wt.arms:
            raise CardRefused(f"arm {a} is not in the frozen arm list {wt.arms}")
    rd0 = wt.readings[0]
    r8 = next((r for r in wt.readings if r.names_variant == "R8"), None)
    if r8 is not None and not any(
        card.get("R8", m, lg, "X") is not None for m in NAMES_MEASURES for lg in LANGS
    ):
        r8 = None
    pt = compute_reading(card, wt, rd0)
    rg = ranges(card, wt, pt, r8)
    tab, stable = readings_table(card, wt)
    rec = recommendation(card, wt, pt, rg, stable)
    cells: dict[str, Any] = {}
    for lg in LANGS:
        for m in MEASURES:
            for a in card.arms:
                fa = pt["f"][a][m].get(lg)
                k, n = (pt["kn"][a][m].get(lg) or [None, None])[:2]
                r = rg["D"][a][m].get(lg)
                cells.setdefault(lg, {}).setdefault(m, {})[a] = {
                    "value": rnd(fa),
                    "k": rnd(k),
                    "n": rnd(n),
                    "D": rnd(pt["D"][a][m].get(lg)),
                    "range": r,
                    "word": word(r) if a != "T" else "-",
                }
    conflict: dict[str, Any] = {}
    for m in ("FR", "FS"):
        for lg in LANGS:
            for a in card.arms:
                r = card.get("conflict_out", m, lg, a)
                if r is not None:
                    k, n = kn(r, rd0.w3)
                    conflict.setdefault(m, {}).setdefault(lg, {})[a] = rnd(share(m, k, n))
    scores = {
        sid: {
            a: {
                "score": rnd(pt["scores"][sid][a].get("score")),
                "benefit": rnd(pt["scores"][sid][a].get("benefit")),
                "regression": rnd(pt["scores"][sid][a].get("regression")),
                "range": rg["scores"][sid]["score"].get(a),
                "minus_X": rg["scores"][sid]["minus_X"].get(a),
                "why": pt["scores"][sid][a].get("why"),
            }
            for a in card.arms
        }
        for sid in wt.lang_weights
    }
    return {
        "schema": SCHEMA,
        "weights_sha256": wt.sha256,
        "design": wt.raw.get("design"),
        "arms": card.arms,
        "absent_arms": card.absent,
        "first_lines": card.first_lines,
        "missing_cells": pt["missing"],
        "language_measure_weights": {
            lg: {m: rnd(w, 6) for m, w in ws.items()}
            for lg, ws in pt["lang_measure_weights"].items()
        },
        "cells": cells,
        "language_scores": {a: {lg: rnd(v) for lg, v in pt["S_L"][a].items()} for a in card.arms},
        "scores": scores,
        "yardstick": rg["yardstick"],
        "against_x": {"R0_block_S": rg["against_x_R0"], "R8_block_H": rg["against_x_R8"]},
        "readings": tab,
        "order": stable,
        "recommendation_figures": rec,
        "conflict_keys_out": conflict,
        "bootstrap": {"draws": rg["draws"], "seed": rg["seed"], "clusters": rg["clusters"]},
        "notes": card.notes,
        "shown": card.shown,
        "limits": list(LIMITS),
        "chance_note": CHANCE_NOTE,
    }


# ================================================================================================== the text
def _pc(x: float | None) -> str:
    return "-" if x is None else f"{100 * x:.1f} %"


def _pts(x: float | None) -> str:
    return "-" if x is None else f"{x:+.2f}"


def _rg(r: Mapping[str, Any] | None) -> str:
    if not r or r.get("lo") is None:
        return "[not read]"
    return f"[{r['lo']:+.2f}, {r['hi']:+.2f}]"


NAMES_SHOWN = (
    "NN_all",
    "FH",
    "LH",
    "NR",
    "HR",
    "GAP_named_only",
    "GAP_mixed",
    "GAP_generic_only",
    "GAP_not_listed",
    "NK_T",
    "ONLY",
    "MIX",
    "TA",
)


def _rate_of(x: Any) -> str:
    if isinstance(x, Mapping) and "rate" in x:
        r = x["rate"]
        return "-" if r is None else f"{100 * float(r):.1f} %"
    if isinstance(x, Mapping) and "k" in x:
        return f"{x['k']:g}"
    return "none" if isinstance(x, str) else "-"


def _count_of(fig: str, x: Any) -> str:
    """ONLY and MIX are COUNTS (2.7; RV-XC3CARD m1), not the names scorer's rate: ONLY = the names only this arm's
    group listed (raw_k; its rate is 1 by construction, so the count alone); MIX = the mixed entries (raw_n) and the
    names among them (raw_k), the rate beside."""
    if not isinstance(x, Mapping):
        return "none" if isinstance(x, str) else "-"
    k, n = x.get("raw_k"), x.get("raw_n")
    if k is None or n is None:
        return "-"
    if fig == "ONLY":
        return f"{k:g}"
    return f"{n:g} mixed, {k:g} names ({_rate_of(x)})"


def names_shown_lines(doc: Mapping[str, Any], lang: str) -> list[str]:
    """4.5's rows under NC / NK, as the names scorer wrote them (names.json figures[block][set][w3][arm][lang]): on
    block S the detail rows on both maps; NC (1 - FH) and NK (HR) on blocks S, H and pooled. Shown, not scored."""
    figs = (doc.get("shown") or {}).get("names_figures")
    if not isinstance(figs, Mapping):
        return []
    arms = doc["arms"]

    def get(block: str, arm: str, mp: str | None, fig: str) -> Any:
        try:
            blk = figs[block]["PRIMARY"]["w3=0.5"][arm][lang]
        except (KeyError, TypeError):
            return None
        return blk.get(fig) if mp is None else (blk.get(mp) or {}).get(fig)

    out: list[str] = []
    for mp in ("clause", "strict"):
        for fig in NAMES_SHOWN:
            if fig == "TA" and mp == "strict":
                continue
            m = None if fig == "TA" else mp
            show = (lambda x, f=fig: _count_of(f, x)) if fig in ("ONLY", "MIX") else _rate_of
            out.append(
                f"      names S {mp:<6} {fig:<16} "
                + " | ".join(show(get("S", a, m, fig)) for a in arms)
            )
    for block in ("S", "H", "pooled"):
        nc = []
        for a in arms:
            fh = get(block, a, "clause", "FH")
            r = fh.get("rate") if isinstance(fh, Mapping) else None
            nc.append("-" if r is None else f"{100 * (1 - float(r)):.1f} %")
        out.append(f"      NC on block {block:<6} " + " | ".join(nc))
        out.append(
            f"      NK on block {block:<6} "
            + " | ".join(_rate_of(get(block, a, "clause", "HR")) for a in arms)
        )
    return out


def plain_words(doc: Mapping[str, Any]) -> list[str]:
    """4.6's template, one block an arm (numbers always given; words are not rules)."""
    out = [f"PLAIN WORDS ({doc['chance_note']})"]
    arms = doc["arms"]
    cells = doc["cells"]
    for a in arms:
        if a == "T":
            continue
        s, s4 = doc["scores"]["S"][a], doc["scores"]["S4"][a]
        out.append(
            f"  {a}: S {_pts(s['score'])} {_rg(s['range'])}; S4 {_pts(s4['score'])} {_rg(s4['range'])}"
        )
        for block, langs in (
            ("", ("en", "ru")),
            ("Chinese: ", ("zh",)),
            ("Farsi (read alone): ", ("fa",)),
        ):
            better, worse, none = [], [], []
            for lg in langs:
                for m in MEASURES:
                    c = cells[lg][m][a]
                    t = cells[lg][m]["T"]
                    txt = f"{m} {lg} from {_pc(t['value'])} to {_pc(c['value'])} ({_pts(c['D'])} points)"
                    if c["word"] == "BETTER":
                        better.append(txt)
                    elif c["word"] == "WORSE":
                        worse.append(txt)
                    elif c["D"] is not None:
                        none.append(f"{m} {lg}")
            pre = f"    {block}" if block else "    "
            out.append(f"{pre}Better: {'; '.join(better) or 'none'}")
            out.append(f"{pre}Worse: {'; '.join(worse) or 'none'}")
            out.append(f"{pre}No clear difference: {', '.join(none) or 'none'}")
        vol = (doc.get("shown") or {}).get("volume") or {}
        for lg in LANGS:
            va, vt = (vol.get(a) or {}).get(lg), (vol.get("T") or {}).get(lg)
            if va or vt:
                out.append(
                    f"    Volume {lg}: {a} {json.dumps(va, sort_keys=True)} against T {json.dumps(vt, sort_keys=True)}"
                )
        hl = ((doc.get("shown") or {}).get("health_words") or {}).get(a)
        out.append(f"    Health: {hl or 'no comparable count differs from T'}")
        if a in ("A", "B", "C"):
            ax = doc["against_x"]
            # 4.2 / 4.6 (INV.05d; R-143-38; RV-XC3CARD m6): fa's cells on a line of their own
            for head, langs in (
                ("Against X", ("en", "ru", "zh")),
                ("Against X (Farsi, read alone)", ("fa",)),
            ):
                parts = []
                for m in ("NK", "NC", "FR", "FS", "FK", "RC"):
                    for lg in langs:
                        r0 = ((ax["R0_block_S"].get(a) or {}).get(m) or {}).get(lg)
                        if r0 is None:
                            continue
                        txt = f"{m} {lg} block S {word(r0)} {_rg(r0)}"
                        if m in NAMES_MEASURES:
                            r8 = ((ax["R8_block_H"].get(a) or {}).get(m) or {}).get(lg)
                            txt += f", block H {word(r8)} {_rg(r8)}" if r8 else ", block H not read"
                        parts.append(txt)
                out.append(f"    {head}: {'; '.join(parts) or 'not read'}")
            out.append(f"      {X13}")
    rec = doc.get("recommendation_figures") or {}
    out.append(f"  How the recommendation reads (4.7, O1): {PREFERENCE_WORDS}")
    for sid, r in (rec.get("per_score") or {}).items():
        for w in r.get("words") or []:
            out.append(f"    {w}")
        if r.get("named") is not None:
            out.append(f"    {sid} names {r['named']}: decided by {r.get('decided_by')}")
    return out


def card_lines(doc: Mapping[str, Any]) -> list[str]:
    """scorecard.txt: the first block, the table (en, ru, zh; fa apart), the score lines, the readings table, the
    plain words, the recommendation's figures and the limits."""
    out: list[str] = [
        "XC3 SCORECARD (DESIGN-XC3 r1 4.5; owner R-146-46: no threshold, the owner chooses)"
    ]
    out.append("FIRST BLOCK")
    for ln in doc["first_lines"]:
        out.append(f"  {ln}")
    if doc["missing_cells"]:
        for k, why in sorted(doc["missing_cells"].items()):
            out.append(
                f"  MISSING CELL {k}: {why} (missing for every arm; that language's weights re-scaled)"
            )
    else:
        out.append("  no missing cell")
    for a, why in sorted(doc["absent_arms"].items()):
        out.append(f"  ARM {a}: {why}")
    out.append(f"  {X13}")
    dc = (doc.get("shown") or {}).get("documents_complete_in_all_runs")
    if dc:
        out.append(
            "  documents complete in every run (Leg R; every figure is on them): "
            + json.dumps(dc, sort_keys=True)
        )
    out.append(
        "  S  = 1/2 S_en + 1/2 S_ru: the two languages in which this test can separate prompts"
    )
    out.append(
        "  S4 = 5/14 S_en + 5/14 S_ru + 2/14 S_zh + 2/14 S_fa: all four, each by its share of the 56 documents"
    )
    out.append(f"  weights sha256 {doc['weights_sha256']}")
    arms = doc["arms"]
    out.append(
        "TABLE (value | D against T in points [95 % range]; columns " + " | ".join(arms) + ")"
    )
    for lg in LANGS:
        out.append(f"  [{lg}]" + ("  (Farsi: its own block, read alone)" if lg == "fa" else ""))
        for m in MEASURES:
            row = []
            for a in arms:
                c = doc["cells"][lg][m][a]
                row.append(
                    f"{_pc(c['value'])}"
                    + ("" if a == "T" else f" {_pts(c['D'])} {_rg(c['range'])}")
                )
            out.append(f"    {m:<3} " + " | ".join(row))
        out += names_shown_lines(doc, lg)
        vol = (doc.get("shown") or {}).get("volume") or {}
        out.append(
            "      volume (facts / relations / citable relations a chunk; T1 and T2 apart) "
            + " | ".join(json.dumps((vol.get(a) or {}).get(lg), sort_keys=True) for a in arms)
        )
        ls = (doc.get("shown") or {}).get("leg_s") or {}
        uop = []
        for a in arms:
            f = (((ls.get(a) or {}).get("all") or {}).get(lg) or {}).get("UorP") or {}
            v = ((f.get("w3=0.5") or {}).get("pooled") or {}).get("value")
            uop.append("-" if v is None else f"{100 * float(v):.1f} %")
        out.append("      U-or-P (weighted, reps pooled) " + " | ".join(uop))
        out.append(
            "    S_" + lg + " " + " | ".join(_pts(doc["language_scores"][a].get(lg)) for a in arms)
        )
    shown = doc.get("shown") or {}
    for a in arms:
        dr = (shown.get("drift") or {}).get(a)
        if dr is not None:
            out.append(
                f"  drift of arm {a}'s label round (FS's reader drift): {json.dumps(dr, sort_keys=True)}"
            )
    hl = shown.get("health") or {}
    if hl:
        out.append(
            "HEALTH (counts; all languages pooled, then per language, one language a line, fa apart; window-ended, "
            "guard-caught and documents dropped are pooled only in legr_score's files)"
        )
        for a in arms:
            h = hl.get(a) or {}
            out.append(f"  {a} comparable: {json.dumps(h.get('comparable'), sort_keys=True)}")
            if h.get("not_comparable"):
                out.append(
                    f"  {a} NOT COMPARABLE BETWEEN SITTINGS: "
                    + json.dumps(h.get("not_comparable"), sort_keys=True)
                )
        for lg in LANGS:
            for a in arms:
                by = ((hl.get(a) or {}).get("by_language") or {}).get(lg)
                if not by:
                    continue
                out.append(
                    f"  [{lg}] {a} comparable: {json.dumps(by.get('comparable'), sort_keys=True)}"
                    + (
                        f"; NOT COMPARABLE BETWEEN SITTINGS: {json.dumps(by.get('not_comparable'), sort_keys=True)}"
                        if by.get("not_comparable")
                        else ""
                    )
                )
    out.append(
        "SCORE LINES (S and S4 side by side: score [range], BENEFIT, REGRESSION; minus X [range])"
    )
    for a in arms:
        s, s4 = doc["scores"]["S"][a], doc["scores"]["S4"][a]
        out.append(
            f"  {a}: S {_pts(s['score'])} {_rg(s['range'])} B {_pts(s['benefit'])} R {_pts(s['regression'])}"
            f" -X {_rg(s['minus_X'])}  ||  S4 {_pts(s4['score'])} {_rg(s4['range'])} B {_pts(s4['benefit'])}"
            f" R {_pts(s4['regression'])} -X {_rg(s4['minus_X'])}"
        )
    for sid in ("S", "S4"):
        y = doc["yardstick"].get(sid) or {}
        out.append(
            f"  yardstick {sid} (T1 / rep 0 minus T2 / rep 1, each against pooled T): {_pts(y.get('point'))} "
            f"{_rg(y)}"
        )
    out.append(
        "  a lead smaller than the range is not a lead; the best of four looks better than it is by about the noise"
    )
    out.append("READINGS (S / S4 per arm; R7 is S4 itself)")
    for rid, t in doc["readings"].items():
        if not t.get("available"):
            out.append(f"  {rid}: not available ({t.get('why')})")
            continue
        out.append(
            f"  {rid}: S "
            + " ".join(f"{a} {_pts(t['S'][a])}" for a in arms)
            + " | S4 "
            + " ".join(f"{a} {_pts(t['S4'][a])}" for a in arms)
        )
    for sid in ("S", "S4"):
        o = doc["order"][sid]
        out.append(
            f"  ORDER {sid}: same under every reading: {o['same_under_every_reading']}; differs under "
            f"{o['differs_under'] or 'none'}; not available {o['not_available'] or 'none'}"
        )
    for a, by in (doc["order"].get("R8_against_X") or {}).items():
        out.append(
            f"  R8 (block H, held out by chunk): {a}'s place against X: {json.dumps(by, sort_keys=True)}"
        )
    out += plain_words(doc)
    out.append(
        "RECOMMENDATION FIGURES (4.7; the controller words the recommendation; the owner chooses)"
    )
    rec = doc["recommendation_figures"]
    for sid, r in rec["per_score"].items():
        out.append(f"  {sid}: {json.dumps(r, sort_keys=True)}")
    out.append(
        f"  S and S4 name the same arm: {rec['S_and_S4_name_the_same_arm']}; named {rec['named']}; language "
        f"differences {json.dumps(rec['language_score_difference_S_named_minus_S4_named'], sort_keys=True)}"
    )
    out.append(
        "  language difference, Farsi read alone: "
        + _pts(rec.get("language_score_difference_fa_read_alone"))
    )
    out.append(f"  {rec['preference_words']}")
    out.append(f"  {rec['note']}")
    out.append("LIMITS")
    for ln in doc["limits"]:
        out.append(f"  {ln}")
    for ln in doc["notes"]:
        out.append(f"  NOTE {ln}")
    return out


# ================================================================================================== the config reader
def _get_path(obj: Any, path: Sequence[str]) -> Any:
    for p in path:
        if not isinstance(obj, Mapping) or p not in obj:
            return None
        obj = obj[p]
    return obj


def _legr_paths(spec: Any) -> tuple[Path, Path]:
    if isinstance(spec, str):
        d = Path(spec)
        return d / "measures.json", d / "measures-detail.json"
    if isinstance(spec, Mapping):
        return Path(spec["measures"]), Path(spec["detail"])
    raise CardRefused("an arm's legr is neither a directory nor {measures, detail}")


def _detail_rows(detail: Mapping[str, Any], figure: str, lang: str, role: str) -> Rows:
    blk = ((detail.get("by_language") or {}).get(lang) or {}).get(figure) or {}
    return {str(c): cell4(v[role]) for c, v in blk.items() if role in v}


def load_config(path: Path | str, wt: Weights) -> tuple[CardInput, dict[str, Any]]:
    """The CONFIG JSON (``CONFIG_SCHEMA``) -> the card's input and the input record (paths and sha256 only)."""
    cfg = read_json(path)
    if cfg.get("schema") != CONFIG_SCHEMA:
        raise CardRefused(f"config: schema is not {CONFIG_SCHEMA}")
    if cfg.get("weights_sha256") not in (None, wt.sha256):
        raise CardRefused("config: weights_sha256 is not the weights file's")
    inputs: dict[str, Any] = {"config_sha256": sha256_file(path)}
    of_record = cfg.get("of_record") is not False
    not_of_record: list[str] = []
    arms_cfg = cfg.get("arms") or {}
    unknown = sorted(a for a in arms_cfg if a not in wt.arms)
    if unknown:
        raise CardRefused(f"config: arms {unknown} are not in the frozen arm list {wt.arms}")
    present = [a for a in wt.arms if a in arms_cfg and not arms_cfg[a].get("absent")]
    absent = {
        a: str(arms_cfg[a]["absent"])
        for a in wt.arms
        if a in arms_cfg and arms_cfg[a].get("absent")
    }
    # RV-XC3CARD m4 (1.5: never a silent drop): a frozen arm the config does not name is listed as absent
    for a in wt.arms:
        if a not in arms_cfg:
            absent[a] = "not in the config"
    if present[:1] != ["T"] or "X" not in present:
        raise CardRefused("config: arms T and X must be present")
    card = CardInput(arms=present, absent=absent)
    card.unit_prompt_bytes = {a: arms_cfg[a].get("unit_prompt_bytes") for a in present}
    given = [a for a in present if card.unit_prompt_bytes[a] is not None]
    if given and len(given) != len(present):
        raise CardRefused(
            "config: unit_prompt_bytes for arms "
            f"{given} but not for {[a for a in present if a not in given]}: the last tie-break of 4.7 reads one "
            "measure (the rendered unit prompt) for every arm, T included (D-1532 (b); RV-XC3CARD m7)"
        )
    # ---- Leg S (3.3): legs_w per arm
    outside: dict[str, dict[str, Any]] = {}
    for a in present:
        d = Path(arms_cfg[a]["legs_w"])
        doc = read_json(d / "legs-w.json")
        rows = read_json(d / "local-only" / "legs-w-rows.json")
        if doc.get("schema") != LEGS_W_SCHEMA or rows.get("schema") != LEGS_W_ROWS_SCHEMA:
            raise CardRefused(f"arm {a}: legs_w files of another schema")
        if (doc.get("door") or {}).get("word") != "EQUAL":
            raise CardRefused(f"arm {a}: legs_w's regression door did not read EQUAL (3.3)")
        if doc.get("of_record") is not True:
            not_of_record.append(
                f"legs_w of arm {a} ("
                + ("no of-record stamp" if "of_record" not in doc else "stamped not of record")
                + ")"
            )
        # RV-XC3CARD m11: Leg S passages of a language outside the four (wave 1: "mixed") are not in FR / FS
        for lg, by_m in sorted(((rows.get("rows") or {}).get("all") or {}).items()):
            if lg in LANGS:
                continue
            outside.setdefault(a, {})[lg] = {
                what: [
                    int(sum(v[2] + v[3] for v in by_rep.values()))
                    for _rep, by_rep in sorted(((by_m or {}).get(m) or {}).items())
                ]
                for what, m in (("key_facts", "FR"), ("model_facts", "FS"))
            }
        want = wt.variants.get(a)
        got = doc.get("prompt_variant")
        if got != want:
            raise CardRefused(
                f"arm {a}: the Leg S run's prompt_variant {got!r} is not {want!r} (1.3)"
            )
        inputs.setdefault("legs_w", {})[a] = {
            "legs_w_sha256": sha256_file(d / "legs-w.json"),
            "rows_sha256": sha256_file(d / "local-only" / "legs-w-rows.json"),
            "kit_score_sha256": doc.get("kit_score_sha256"),
            "run_id": doc.get("run_id"),
        }
        for cell in doc.get("withheld_cells") or []:
            reading, lg = str(cell).split("|", 1)
            m = "FR" if reading == "A" else "FS"
            card.withheld[(m, lg)] = f"withheld by the kit's guard in arm {a}'s round ({cell})"
        for variant, key in (("R0", "all"), ("conflict_out", "conflict_out")):
            for lg in LANGS:
                blk = ((rows.get("rows") or {}).get(key) or {}).get(lg) or {}
                for m in ("FR", "FS"):
                    reps = blk.get(m) or {}
                    if not reps:
                        continue
                    pooled: Rows = {}
                    for rep in sorted(reps):
                        pooled = add_rows(pooled, {c: cell4(v) for c, v in reps[rep].items()})
                    card.put(variant, m, lg, a, pooled)
                    if a == "T" and variant == "R0":
                        for h, rep in zip(HALVES, sorted(reps), strict=False):
                            card.halves.setdefault(m, {}).setdefault(lg, {})[h] = {
                                c: cell4(v) for c, v in reps[rep].items()
                            }
        card.shown.setdefault("leg_s", {})[a] = doc.get("figures")
        dr = doc.get("drift")
        if isinstance(dr, Mapping):
            card.shown.setdefault("drift", {})[a] = {
                "directional_shift": dr.get("directional_shift"),
                "stop": dr.get("stop"),
                "strata": {
                    k: {x: (v or {}).get(x) for x in ("n", "agreement_on_collapse")}
                    for k, v in (dr.get("strata") or {}).items()
                },
            }
    check_arm_rows(card, ("FR", "FS"), "its legs_w rows file")
    if outside:
        card.shown["leg_s_outside_the_four_languages"] = outside
        card.first_lines.append(
            "LEG S OUTSIDE THE FOUR LANGUAGES (RV-XC3CARD m11): passages of language "
            + ", ".join(sorted({lg for by in outside.values() for lg in by}))
            + " are outside en, ru, zh, fa and enter no FR / FS cell, as the design's key-fact counts leave them "
            "out; per arm, key facts and model facts by rep: "
            + "; ".join(
                f"{a} {lg} key facts {by['key_facts']} model facts {by['model_facts']}"
                for a, per in sorted(outside.items())
                for lg, by in sorted(per.items())
            )
        )
    # ---- Leg R label-free (3.1): FK, RC per arm; T from the files' T1 / T2 roles
    t_rows: dict[tuple[str, str], tuple[Rows, Rows]] = {}
    common: dict[str, set[str]] = {}
    details: dict[str, Any] = {}
    for a in present:
        if a == "T":
            continue
        mpath, dpath = _legr_paths(arms_cfg[a]["legr"])
        meas, det = read_json(mpath), read_json(dpath)
        if det.get("leg") != "R":
            raise CardRefused(f"arm {a}: the measures detail is not Leg R's")
        roles = set(det.get("roles") or [])
        if not {"T1", "T2", "X"} <= roles:
            raise CardRefused(
                f"arm {a}: the measures detail lacks roles T1, T2, X ({sorted(roles)})"
            )
        # RV-XC3CARD m5: an arm (or T's roles) with no rows at all in its legr file is an inconsistent input; left in,
        # the common-document filter would blank FK and RC for every arm
        for role, who in (("X", f"arm {a}"), ("T1", "T1"), ("T2", "T2")):
            if not any(
                _detail_rows(det, fig, lg, role)
                for fig in ("M9.coverage", "M8.located_share")
                for lg in LANGS
            ):
                raise CardRefused(
                    f"arm {a}'s legr detail holds no rows at all for {who} (role {role}): an inconsistent input, "
                    "not 4.4's missing cell"
                )
        details[a] = (meas, det)
        if meas.get("of_record") is not True or det.get("of_record") is False:
            not_of_record.append(f"legr of arm {a} (measures of_record {meas.get('of_record')!r})")
        inputs.setdefault("legr", {})[a] = {
            "measures_sha256": sha256_file(mpath),
            "detail_sha256": sha256_file(dpath),
            "of_record": meas.get("of_record"),
            "runs": {r: (v or {}).get("run_id") for r, v in (meas.get("runs") or {}).items()},
        }
        for lg in LANGS:
            cs = set(((det.get("by_language") or {}).get(lg) or {}).get("M9.coverage") or {})
            common[lg] = cs if lg not in common else common[lg] & cs
    for lg in LANGS:
        keep = common.get(lg, set())
        for a, (_meas, det) in details.items():
            for m, fig in (("FK", "M9.coverage"), ("RC", "M8.located_share")):
                x = {c: v for c, v in _detail_rows(det, fig, lg, "X").items() if c in keep}
                card.put("R0", m, lg, a, x)
                t1 = {c: v for c, v in _detail_rows(det, fig, lg, "T1").items() if c in keep}
                t2 = {c: v for c, v in _detail_rows(det, fig, lg, "T2").items() if c in keep}
                prev = t_rows.get((m, lg))
                if prev is not None and (prev[0] != t1 or prev[1] != t2):
                    raise CardRefused(
                        f"the T1 / T2 rows of {m} {lg} differ between the arms' measures files: not one T"
                    )
                t_rows[(m, lg)] = (t1, t2)
        for m in ("FK", "RC"):
            if (m, lg) not in t_rows:
                continue
            t1, t2 = t_rows[(m, lg)]
            card.put("R0", m, lg, "T", add_rows(t1, t2))
            # the yardstick's halves: FK of a half is its coverage of the OTHER half's units (4.3): the T1 half
            # covers T2's units = the T2 row; RC of a half is its own row
            h1, h2 = (t2, t1) if m == "FK" else (t1, t2)
            card.halves.setdefault(m, {}).setdefault(lg, {})["T1h"] = h1
            card.halves.setdefault(m, {}).setdefault(lg, {})["T2h"] = h2
    card.shown["documents_complete_in_all_runs"] = {lg: len(common.get(lg, set())) for lg in LANGS}
    keep_docs = set().union(*common.values()) if common else set()
    card.shown["volume"], card.shown["health"] = volume_health(details, cfg, present)
    card.shown["health_words"] = health_words(card.shown["health"], present)
    # ---- the names (2.8)
    names_cfg = cfg.get("names") or {}
    load_names(card, names_cfg, keep_docs, inputs, wt)
    check_arm_rows(card, NAMES_MEASURES, "names-rows.json")
    if inputs["names"].get("of_record") is not True:
        not_of_record.append(f"names.json (of_record {inputs['names'].get('of_record')!r})")
    # RV-XC3CARD m9: an of-record card refuses an input not stamped of record; a card typed not of record names each
    if not_of_record and of_record:
        raise CardRefused(
            "an of-record config reads inputs not stamped of record: "
            + "; ".join(not_of_record)
            + " (type --not-of-record for a rehearsal)"
        )
    for x in not_of_record:
        card.first_lines.append(f"INPUT NOT OF RECORD: {x}")
    if cfg.get("first_lines"):
        card.first_lines += [str(x) for x in cfg["first_lines"]]
    return card, inputs


def check_arm_rows(card: CardInput, measures: Sequence[str], where: str) -> None:
    """RV-XC3CARD m5: a PRESENT arm with no rows at all for ``measures`` (any language, R0) is an inconsistent input
    and refuses; 4.4's missing cell (missing for every arm) is for a cell an instrument withholds or without a
    denominator, not for an arm absent from an input file."""
    for a in card.arms:
        if all(card.get("R0", m, lg, a) is None for m in measures for lg in LANGS):
            raise CardRefused(
                f"arm {a} has no rows at all for {'/'.join(measures)} in {where}: an inconsistent input (left in, "
                "it would make those cells missing for every arm)"
            )


def check_names_blocks(blocks: Any, wt: Weights) -> None:
    """The names round's REALIZED blocks (names.json inputs.blocks: units.json's per-language [start, end) of S and H)
    must equal what xc3-weights.json declares (S [0, 37), H [40, 77)); the names kit holds them as constants, not
    read from the weights (controller, B-NAMES 792b52ac3)."""
    nb = wt.raw["names_blocks"]
    want = {"S": list(nb["S"]["slice"]), "H": list(nb["H"]["slice"])}
    if not isinstance(blocks, Mapping) or set(blocks) != set(want):
        raise CardRefused("names.json carries no block record of S and H (inputs.blocks)")
    for b, by in sorted(blocks.items()):
        for lg, v in sorted(by.items()):
            if list(v) != want[b]:
                raise CardRefused(
                    f"the names round's block {b} in {lg} is {list(v)}, the weights declare {want[b]} (DESIGN-XC3 4.9)"
                )


def load_names(
    card: CardInput, nc: Mapping[str, Any], keep_docs: set[str], inputs: dict[str, Any], wt: Weights
) -> None:
    """The names rows (names-rows.json) through the config's LAYOUT (no default: B-NAMES's file shape is stated by
    the controller): ``layout.path`` lists the keys from the file's root to a per-document rows map, with the slots
    {set}, {block} (optional), {lang}, {arm}, {map}, {fig}; ``layout.sets`` / ``blocks`` / ``maps`` / ``figs`` map the
    scorecard's names (PRIMARY, ROUND2; S, H; concept_clause, strict; FH|any_record, HR|any_record, FH|every_record,
    HR|every_record) to the file's keys."""
    if not nc:
        raise CardRefused("config: no names block")
    rows_doc = read_json(nc["rows"])
    names_json = read_json(nc["json"])
    lay = nc.get("layout")
    if not lay:
        raise CardRefused(
            "config: names.layout is required (the controller states B-NAMES's file shape)"
        )
    inputs["names"] = {
        "rows_sha256": sha256_file(nc["rows"]),
        "json_sha256": sha256_file(nc["json"]),
        "rows_schema": rows_doc.get("schema"),
        "json_schema": names_json.get("schema"),
        "of_record": names_json.get("of_record"),
    }
    if (names_json.get("regression_door") or {}).get("word") != "EQUAL":
        raise CardRefused("the names scorer's regression door did not read EQUAL (2.7)")
    check_names_blocks((names_json.get("inputs") or {}).get("blocks"), wt)
    path = list(lay["path"])
    has_block = "{block}" in path
    prim_by = dict(names_json.get("primary_set_by_language") or {})
    for lg, s in sorted(prim_by.items()):
        if s not in ("PRIMARY", lay["sets"].get("PRIMARY")):
            card.first_lines.append(
                f"NAMES {lg}: ROUND-2 is the primary label set (2.5's pre-declared remedy: consistency under 0.90)"
            )

    def fetch(set_: str, block: str, lg: str, arm: str, map_: str, fig: str) -> Rows | None:
        slots = {
            "{set}": lay["sets"][set_],
            "{block}": (lay.get("blocks") or {}).get(block, block),
            "{lang}": lg,
            "{arm}": arm,
            "{map}": lay["maps"][map_],
            "{fig}": lay["figs"][fig],
        }
        keys = [slots.get(p, p) for p in path]
        got = _get_path(rows_doc, keys)
        if got is None:
            return None
        return {str(c): cell4(v) for c, v in got.items() if not keep_docs or str(c) in keep_docs}

    def prim(lg: str) -> str:
        s = prim_by.get(lg)
        return "ROUND2" if s and s not in ("PRIMARY", lay["sets"].get("PRIMARY")) else "PRIMARY"

    variants = {
        "R0": lambda lg: (prim(lg), "S", "concept_clause", "any_record"),
        "R3": lambda lg: (prim(lg), "S", "strict", "any_record"),
        "R4": lambda lg: (prim(lg), "S", "concept_clause", "every_record"),
        "R5": lambda lg: ("ROUND2", "S", "concept_clause", "any_record"),
        "R8": lambda lg: ("PRIMARY", "H", "concept_clause", "any_record"),
    }
    for var, spec in variants.items():
        if var == "R8" and not has_block:
            card.notes.append("R8 not read: the names rows carry no block H")
            continue
        for lg in LANGS:
            set_, block, map_, rule = spec(lg)
            for a in [*card.arms, "T1", "T2"]:
                for m, fig in (("NC", "FH"), ("NK", "HR")):
                    r = fetch(set_, block, lg, a, map_, f"{fig}|{rule}")
                    if r is None and a == "T":
                        r1 = fetch(set_, block, lg, "T1", map_, f"{fig}|{rule}")
                        r2 = fetch(set_, block, lg, "T2", map_, f"{fig}|{rule}")
                        r = add_rows(r1, r2) if r1 is not None and r2 is not None else None
                    if r is None:
                        continue
                    if a in ("T1", "T2"):
                        if var == "R0":
                            card.halves.setdefault(m, {}).setdefault(lg, {})[
                                "T1h" if a == "T1" else "T2h"
                            ] = r
                        continue
                    card.put(var, m, lg, a, r)
    card.shown["names_figures"] = names_json.get("figures")
    card.shown["names_consistency"] = names_json.get("consistency")


def volume_health(
    details: Mapping[str, tuple[Mapping[str, Any], Mapping[str, Any]]],
    cfg: Mapping[str, Any],
    present: Sequence[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Volume (facts, relations, citable relations a chunk; T1 and T2 apart) and the health rows per arm, from each
    arm's measures.json (role X) and T's roles; plus the config's per-arm ``health`` counts (the canary's not-stop
    count, lost work; and, NOT COMPARABLE between sittings, calls of 300 s or more, redos, transport losses,
    production jobs seen), pooled and, under the file's optional ``by_language``, per language (4.5; RV-XC3CARD m8).
    Per language from measures.json: the unrecovered dropped facts (M7); documents dropped and M10's window-ended /
    guard-caught calls are pooled only there."""
    vol: dict[str, Any] = {}
    hl: dict[str, Any] = {}

    def one(meas: Mapping[str, Any], role: str) -> tuple[dict[str, Any], dict[str, Any]]:
        v: dict[str, Any] = {}
        for lg in LANGS:
            b = (meas.get("by_language") or {}).get(lg) or {}
            m8, m9 = b.get("M8") or {}, b.get("M9") or {}
            v[lg] = {
                "facts_a_chunk": rnd((m9.get("facts_per_chunk") or {}).get(role), 2),
                "relations_a_chunk": rnd((m8.get("relations_per_chunk") or {}).get(role), 2),
                "citable_relations_a_chunk": rnd(
                    (
                        ((m8.get("located_per_chunk") or {}).get("per_run") or {}).get(role) or {}
                    ).get("rate"),
                    2,
                ),
            }
        h: dict[str, Any] = {"comparable": {}, "not_comparable": {}, "by_language": {}}
        docs = meas.get("documents") or {}
        h["comparable"]["documents_dropped"] = sum(
            int(x) for x in ((docs.get("dropped") or {}).get(role) or {}).values()
        )
        unrec = 0
        for lg in LANGS:
            m7 = ((meas.get("by_language") or {}).get(lg) or {}).get("M7") or {}
            k = int(((m7.get("unrecovered_rate") or {}).get(role) or {}).get("k") or 0)
            unrec += k
            h["by_language"][lg] = {
                "comparable": {"unrecovered_dropped_facts": k},
                "not_comparable": {},
            }
        h["comparable"]["unrecovered_dropped_facts"] = unrec
        m10 = ((meas.get("M10") or {}).get("per_run") or {}).get(role) or {}
        for cls, c in sorted(m10.items()):
            if isinstance(c, Mapping):
                h["comparable"][f"{cls}.window_ended"] = int(c.get("window_ended") or 0)
                h["comparable"][f"{cls}.guard_caught"] = int(c.get("guard_caught") or 0)
        return v, h

    for a, (meas, _det) in sorted(details.items()):
        vol[a], hl[a] = one(meas, "X")
        if "T" not in vol:
            v1, h1 = one(meas, "T1")
            v2, h2 = one(meas, "T2")
            vol["T"] = {lg: {"T1": v1[lg], "T2": v2[lg]} for lg in LANGS}
            hl["T"] = {
                "comparable": {
                    k: h1["comparable"].get(k, 0) + h2["comparable"].get(k, 0)
                    for k in sorted(set(h1["comparable"]) | set(h2["comparable"]))
                },
                "not_comparable": {},
                "by_language": {
                    lg: {
                        "comparable": {
                            "unrecovered_dropped_facts": h1["by_language"][lg]["comparable"][
                                "unrecovered_dropped_facts"
                            ]
                            + h2["by_language"][lg]["comparable"]["unrecovered_dropped_facts"]
                        },
                        "not_comparable": {},
                    }
                    for lg in LANGS
                },
            }
    for a in present:
        extra = ((cfg.get("arms") or {}).get(a) or {}).get("health")
        if not extra:
            continue
        e = read_json(extra) if isinstance(extra, str) else dict(extra)
        blk = hl.setdefault(a, {"comparable": {}, "not_comparable": {}, "by_language": {}})
        put_health(blk, e)
        for lg, el in sorted((e.get("by_language") or {}).items()):
            if lg not in LANGS or not isinstance(el, Mapping):
                continue
            put_health(
                blk.setdefault("by_language", {}).setdefault(
                    lg, {"comparable": {}, "not_comparable": {}}
                ),
                el,
            )
    return vol, hl


#: the health file's counts (``--health ARM=FILE``; 4.5): comparable, and NOT comparable between sittings (review m4)
HEALTH_COMPARABLE = ("canary_not_stop", "lost_work", "raises")
HEALTH_NOT_COMPARABLE = ("calls_300s_or_more", "redos", "transport_losses", "production_jobs_seen")


def put_health(blk: dict[str, Any], e: Mapping[str, Any]) -> None:
    for k in HEALTH_COMPARABLE:
        if k in e:
            blk["comparable"][k] = e[k]
    for k in HEALTH_NOT_COMPARABLE:
        if k in e:
            blk["not_comparable"][k] = e[k]


def health_words(hl: Mapping[str, Any], present: Sequence[str]) -> dict[str, str]:
    """ "Health:" per arm: any COMPARABLE count that differs from T's (T's two runs summed are halved to one run's
    scale); the rows marked not comparable stay out of the words."""
    out: dict[str, str] = {}
    t = (hl.get("T") or {}).get("comparable") or {}
    for a in present:
        if a == "T":
            continue
        c = (hl.get(a) or {}).get("comparable") or {}
        diffs = [
            f"{k} {c[k]} (T {t[k] / 2:g} a run)"
            for k in sorted(c)
            if k in t and isinstance(c[k], int | float) and float(c[k]) != float(t[k]) / 2
        ]
        if diffs:
            out[a] = "; ".join(diffs)
    return out


# ================================================================================================== the door binding
def code_sha256() -> str:
    return sha256_file(Path(__file__))


def door_binding(cfg_door: Any, wt: Weights) -> dict[str, Any]:
    """RV-XC3D-R1 n3: XC3-DOOR must have read OPEN on THIS scorecard code and THIS weights file before any candidate
    figure enters the scorecard."""
    if not cfg_door:
        raise CardRefused(
            "config: no door (XC3-DOOR's door.json must read OPEN before the scorecard reads a figure)"
        )
    d = read_json(cfg_door)
    if d.get("schema") != DOOR_SCHEMA or d.get("word") != "OPEN":
        raise CardRefused("XC3-DOOR did not read OPEN")
    if d.get("scorecard_sha256") != code_sha256():
        raise CardRefused("XC3-DOOR read another scorecard code: run the door again at this code")
    if d.get("weights_sha256") != wt.sha256:
        raise CardRefused("XC3-DOOR read another weights file")
    return {"door_sha256": sha256_file(cfg_door), "word": d["word"]}


# ================================================================================================== CLI
def cmd_score(a: argparse.Namespace) -> int:
    try:
        wt = load_weights(a.weights)
        cfg = read_json(a.config)
        door = door_binding(cfg.get("door"), wt)
        card, inputs = load_config(a.config, wt)
        if cfg.get("of_record") is False:
            card.first_lines.insert(
                0, "NOT OF RECORD: a rehearsal on the inputs named in the config"
            )
        doc = score_card(card, wt)
        doc["inputs"] = inputs | {"door": door, "scorecard_sha256": code_sha256()}
        out = Path(a.out)
        if out.exists() and any(out.iterdir()):
            raise CardRefused(f"--out {out} is not empty (written once)")
        out.mkdir(parents=True, exist_ok=True)
        (out / "scorecard.json").write_text(dump(doc), encoding="ascii")
        (out / "scorecard.txt").write_text("\n".join(card_lines(doc)) + "\n", encoding="utf-8")
    except (CardRefused, KeyError, OSError, ValueError) as e:
        print(f"XC3-SCORECARD REFUSED: {type(e).__name__}: {e}", flush=True)
        return 2
    print(
        f"XC3-SCORECARD-OK {Path(a.out) / 'scorecard.txt'} arms={','.join(card.arms)} "
        f"missing={len(doc['missing_cells'])} named={doc['recommendation_figures']['named']}",
        flush=True,
    )
    return 0


#: B-NAMES's names-rows.json (schema xc3-names-rows/2, lane s146-xc3 792b52ac3): rows[block][set][lang][arm][map][fig]
#: = {document: [k1, k3, n1, n3]}; FH / HR are R0's any-record rule, FH_R4 / HR_R4 the card's every-record rule
NAMES_ROWS_V2 = "xc3-names-rows/2"
NAMES_LAYOUT_V2: dict[str, Any] = {
    "path": ["rows", "{block}", "{set}", "{lang}", "{arm}", "{map}", "{fig}"],
    "sets": {"PRIMARY": "PRIMARY", "ROUND2": "ROUND-2"},
    "blocks": {"S": "S", "H": "H"},
    "maps": {"concept_clause": "clause", "strict": "strict"},
    "figs": {
        "FH|any_record": "FH",
        "HR|any_record": "HR",
        "FH|every_record": "FH_R4",
        "HR|every_record": "HR_R4",
    },
}


def _pairs(vals: Sequence[str] | None, what: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for v in vals or []:
        arm, sep, rest = v.partition("=")
        if not sep or not arm or not rest:
            raise CardRefused(f"--{what} {v!r} is not ARM=VALUE")
        out[arm] = rest
    return out


def cmd_config(a: argparse.Namespace) -> int:
    """Writes the CONFIG JSON from named paths (no hand-written JSON): --legs-w ARM=DIR, --legr ARM=MEASURES,DETAIL,
    --absent ARM=REASON, --unit-prompt-bytes ARM=N (the byte size of the arm's RENDERED unit prompt, by the
    production renderer: T's render included, the same measure for every arm; D-1532 (b), RV-XC3CARD m7), --health
    ARM=FILE (4.5's health counts; RV-XC3CARD m8), --names-dir D (names.json and names-rows.json, B-NAMES's layout
    v2), --door F. Every frozen arm is named by --legs-w or --absent, never both; an arm another option names has
    --legs-w (RV-XC3CARD m4: never a silent drop)."""
    try:
        wt = load_weights()
        lw = _pairs(a.legs_w, "legs-w")
        lr = _pairs(a.legr, "legr")
        ab = _pairs(a.absent, "absent")
        upb = _pairs(a.unit_prompt_bytes, "unit-prompt-bytes")
        hf = _pairs(a.health, "health")
        named = set(lw) | set(lr) | set(ab) | set(upb) | set(hf)
        unknown = sorted(x for x in named if x not in wt.arms)
        if unknown:
            raise CardRefused(f"arms {unknown} are not in the frozen arm list {wt.arms}")
        both = sorted(set(lw) & set(ab))
        if both:
            raise CardRefused(f"arms {both} are given both --legs-w and --absent")
        for opt, by in (("legr", lr), ("unit-prompt-bytes", upb), ("health", hf)):
            stray = sorted(x for x in by if x not in lw)
            if stray:
                raise CardRefused(
                    f"--{opt} names arms {stray} that have no --legs-w"
                    + (" (they are --absent)" if set(stray) & set(ab) else "")
                    + ": never a silent drop (DESIGN-XC3 1.5)"
                )
        silent = [x for x in wt.arms if x not in lw and x not in ab]
        if silent:
            raise CardRefused(
                f"frozen arms {silent} are named by neither --legs-w nor --absent: never a silent drop (DESIGN-XC3 "
                "1.5)"
            )
        ub: dict[str, int] = {}
        for x, v in upb.items():
            if not v.isdigit() or int(v) <= 0:
                raise CardRefused(f"--unit-prompt-bytes {x}={v!r} is not a positive byte count")
            ub[x] = int(v)
        if ub and set(ub) != set(lw):
            raise CardRefused(
                f"--unit-prompt-bytes for {sorted(ub)} but not for {sorted(set(lw) - set(ub))}: one measure for every "
                "present arm, T included"
            )
        nd = Path(a.names_dir)
        rows_p, json_p = nd / "names-rows.json", nd / "names.json"
        schema = read_json(rows_p).get("schema")
        if schema != NAMES_ROWS_V2:
            raise CardRefused(
                f"names-rows.json is {schema!r}: the layout of {NAMES_ROWS_V2} only is known here"
            )
        arms: dict[str, Any] = {}
        for arm in sorted(set(lw) | set(ab)):
            if arm in ab:
                arms[arm] = {"absent": ab[arm]}
                continue
            blk: dict[str, Any] = {"legs_w": str(Path(lw[arm]).resolve())}
            if arm in lr:
                m, _sep, d = lr[arm].partition(",")
                blk["legr"] = {"measures": str(Path(m).resolve()), "detail": str(Path(d).resolve())}
            elif arm != "T":
                raise CardRefused(f"arm {arm}: no --legr")
            if arm in ub:
                blk["unit_prompt_bytes"] = ub[arm]
            if arm in hf:
                hp = Path(hf[arm]).resolve()
                if not isinstance(read_json(hp), Mapping):
                    raise CardRefused(f"--health {arm}: the file is not a JSON object")
                blk["health"] = str(hp)
            arms[arm] = blk
        cfg = {
            "schema": CONFIG_SCHEMA,
            "of_record": not a.not_of_record,
            "weights_sha256": FROZEN_WEIGHTS_SHA256,
            "door": str(Path(a.door).resolve()),
            "arms": arms,
            "names": {
                "rows": str(rows_p.resolve()),
                "json": str(json_p.resolve()),
                "layout": NAMES_LAYOUT_V2,
            },
        }
        out = Path(a.out)
        if out.exists():
            raise CardRefused(f"--out {out} exists (written once)")
        out.write_text(dump(cfg), encoding="ascii")
    except (CardRefused, OSError, ValueError) as e:
        print(f"XC3-CONFIG REFUSED: {type(e).__name__}: {e}", flush=True)
        return 2
    print(
        f"XC3-CONFIG WROTE {out} arms={','.join(sorted(arms))} sha256={sha256_file(out)}",
        flush=True,
    )
    return 0


def cmd_check_weights(a: argparse.Namespace) -> int:
    sha = sha256_file(a.weights)
    ok = sha == FROZEN_WEIGHTS_SHA256
    print(
        f"XC3-WEIGHTS sha256 {sha} frozen {FROZEN_WEIGHTS_SHA256} {'EQUAL' if ok else 'DIFFERS'}",
        flush=True,
    )
    return 0 if ok else 2


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="xc3.scorecard", description=(__doc__ or "").split("\n", 1)[0]
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("score")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--weights", type=Path, default=WEIGHTS_DEFAULT)
    p.set_defaults(fn=cmd_score)
    p = sub.add_parser("config")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--door", type=Path, required=True)
    p.add_argument("--names-dir", type=Path, required=True)
    p.add_argument("--legs-w", action="append", default=None)
    p.add_argument("--legr", action="append", default=None)
    p.add_argument("--absent", action="append", default=None)
    p.add_argument("--unit-prompt-bytes", action="append", default=None)
    p.add_argument("--health", action="append", default=None)
    p.add_argument("--not-of-record", action="store_true")
    p.set_defaults(fn=cmd_config)
    p = sub.add_parser("check-weights")
    p.add_argument("--weights", type=Path, default=WEIGHTS_DEFAULT)
    p.set_defaults(fn=cmd_check_weights)
    a = ap.parse_args(list(argv) if argv is not None else None)
    return int(a.fn(a))


if __name__ == "__main__":
    sys.exit(main())
