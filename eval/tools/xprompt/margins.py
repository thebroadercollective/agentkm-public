"""XPROMPT — THE ONE RULES LOADER and THE MARGINS RULE (TASKPLAN-XB2 r2 XB2-D; CARD-XPROMPT section 5; K-7).

THE RULES DATA (plan 3.4, m9). Every bar, multiple, ceiling, ladder and level the read tools apply lives in ONE file,
``eval/tools/xprompt/rules/xp-rules.json`` (schema "xp-rules/1"), a byte copy of the card's appendix A. No tool holds a
value of its own: a value a tool needs that the file does not hold REFUSES naming the key (``get``), and the file is
UNPINNED while its ``status`` starts with "DRAFT" (``unpinned``): every tool of record refuses an unpinned file unless
``--not-a-reading`` is passed. The DRAW BLOCK's canonical sha256 (what the Leg R manifest pins) is XB2-B's
``xprompt.legr_draw.draw_block_sha256``: one definition, not repeated here. A PROSE value that states a rule this
code implements is pinned verbatim in ``IMPLEMENTED_PROSE`` (the pattern of legr_draw): a card that rewords a rule
makes the tools refuse until the code follows, never a silent divergence. Numbers are never read out of prose.

THE MARGINS RULE (card section 5). A floor-relative figure f is a RATIO OF SUMS over clusters (Leg R: documents;
Leg S: passages), given per cluster as [numerator, denominator] for runs T1 and T2 (and X, read by ``verdict``):

  FLOOR   max(|lo|, |hi|) of the 95 % interval of f(T1) - f(T2) from ``xc2.score._boot_ratio_diff`` (imported, never
          copied; its resample count is xc2.score's own ``BOOT_N``, so the rules' ``bootstrap.n`` must equal it, and
          the seed is the rules' ``bootstrap.seed``). Never an observed count (EVAL.29).
  MARGIN  max(abs_min, floor_multiple x floor); abs_min per figure (``figures.<f>.abs_min``, or ``rel_min`` x
          f(T-bar) where the figure states a relative minimum).
  T-BAR   T1 and T2 pooled: numerators and denominators summed per cluster (K-7 "pooled", the only combination the
          card pins; a rules file stating another refuses through ``IMPLEMENTED_PROSE``).
  BLIND   floor_multiple x floor >= the room on a side the figure reads (``room_above`` = 1 - f(T-bar),
          ``room_below`` = f(T-bar), each present only when the figure states it): the rule cannot fire there and its
          silence is NO READING (N6).
  SCOPE   G2 and the floor-relative H rules (H3, H3d, H4) only (``margin.scope``): G1 and X1 read by THE EXCHANGE
          KEY below (DESIGN-G1, D-1374), so margins.json holds no block for a figure only they read.
  UNREADABLE a null interval end (a zero denominator in every resample, or no shared cluster): N6.

THE EXCHANGE KEY (``exchange``; G1, X1 and the window's two-label pairs): d = f(X) - f(T-bar), ratio of sums; for
every document any of its runs may be the one called X and the others T; EVERY assignment is counted (no sampling,
no seed: an exact count on a dense unsigned 64-bit array over the BOX of the X side's reachable integer sums, which
fix the T side's because a document's runs sum to a constant; DESIGN-S6B B6: three labels at up to 40 documents, two
at up to 63; UNREADABLE only past 2^64 assignments or a box over EXCHANGE_STATE_CAP cells); an assignment with a zero
denominator on either side is dropped and counted. p_above = the
share with d* >= d (the observed one included), p_below = the share with d* <= d; p_min_above / p_min_below = the
share at the largest / smallest d*. ``exchange_three`` (T1, T2, X per document) and ``exchange_two`` (the window's
two labels a document) build the per-document options; ``exchange`` counts them.

M9's floor pair maps onto the same form: T1 = [|U(T1) & U(T2)|, |U(T1)|], T2 = [|U(T1) & U(T2)|, |U(T2)|], so that
T-bar = [2 |U(T1) & U(T2)|, |U(T1)| + |U(T2)|] = c_TT (card 6.1 H3); XB2-C writes those rows.

CLI (plan 3.5; ``--detail`` is the per-cluster file the floor needs, contract gap G-1):

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -m xprompt.margins --measures measures.json --rules RULES \\
        --out margins.json [--detail <measures stem>-detail.json] [--not-a-reading]

margins.json (schema "xp-margins/1"): per Leg R floor-relative figure and language the block ``figure_margin``
returns, the sha256 of the rules file, of measures.json and of the detail's T1 / T2 rows it read (``verdict`` and
``c3c4 window`` check them). Text-free, byte-deterministic (sorted keys, rounded floats, no clock). No model, no DB.
Exit codes: 0 done, 2 refused.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

RULES_SCHEMA = "xp-rules/1"
MARGINS_SCHEMA = "xp-margins/1"
RULES_DEFAULT = Path(__file__).resolve().parent / "rules" / "xp-rules.json"
#: float rounding of every written figure (byte-determinism across platforms; EVAL.06)
ND = 6


class Refused(RuntimeError):
    """A door refused (exit 2): a moved schema, a missing value, an unpinned file of record, a wrong input."""


# ------------------------------------------------------------------------------------------------- the rules data
def sha256_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def sha256_json(obj: Any) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def load_rules(path: Path | str = RULES_DEFAULT) -> dict[str, Any]:
    """The rules data (refuses another schema). The caller records ``rules_sha256(path)`` beside every output."""
    p = Path(path)
    try:
        rules = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"rules data {p}: unreadable ({type(e).__name__})") from e
    if not isinstance(rules, dict) or rules.get("schema") != RULES_SCHEMA:
        raise Refused(f"rules data {p}: schema is not {RULES_SCHEMA!r}")
    return rules


def rules_sha256(path: Path | str = RULES_DEFAULT) -> str:
    return sha256_file(Path(path))


def get(rules: Mapping[str, Any], *path: str) -> Any:
    """The value at ``path`` (each element one key: figure names hold dots); an absent key REFUSES, naming it."""
    obj: Any = rules
    for i, part in enumerate(path):
        if not isinstance(obj, Mapping) or part not in obj:
            raise Refused(
                f"rules data: no value at {'/'.join(path[: i + 1])} (a value the card has not filed is never "
                "defaulted in code)"
            )
        obj = obj[part]
    return obj


def number(rules: Mapping[str, Any], *path: str) -> float:
    v = get(rules, *path)
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise Refused(f"rules data: {'/'.join(path)} is not a number")
    return float(v)


def unpinned(rules: Mapping[str, Any]) -> str | None:
    """Why the file is not pinned (its status starts with "DRAFT"), or None."""
    status = str(rules.get("status") or "")
    if status.upper().startswith("DRAFT"):
        return "the rules data's status is DRAFT (values the controller has not fixed)"
    return None


def door(rules: Mapping[str, Any], not_a_reading: bool) -> list[str]:
    """The of-record door of every read tool: an unpinned file refuses unless --not-a-reading (then a note)."""
    why = unpinned(rules)
    if why is None:
        return []
    if not not_a_reading:
        raise Refused(f"{why}: refused of record (pass --not-a-reading for the C3 / C4 harness)")
    return [f"NOT A READING: {why}"]


def option_b_door(rules: Mapping[str, Any]) -> None:
    """Option (b) (arm X twice on Leg R: four runs) is NOT BUILT in these read tools: ``option_b.enabled`` must be
    false (an absent key is the default, false). A true value refuses until the four-run mode is built."""
    ob = rules.get("option_b")
    if isinstance(ob, Mapping) and ob.get("enabled") is not False:
        raise Refused(
            "rules data: option_b.enabled is not false: the four-run mode (X1, X2) is not built in margins / verdict"
        )


def languages(rules: Mapping[str, Any], which: str) -> list[str]:
    """``languages.<which>`` ("all", "cells", "printed", "apart"), or the literal list a rule names."""
    v = get(rules, "languages", which)
    if not isinstance(v, list):
        raise Refused(f"rules data: languages/{which} is not a list")
    return [str(x) for x in v]


def boot_seed(rules: Mapping[str, Any]) -> int:
    """The bootstrap seed; refuses when the rules' resample count is not xc2.score's own (the imported function
    reads its module constant, a guarded file: the two must agree)."""
    from xc2 import score as S

    n = int(number(rules, "bootstrap", "n"))
    if n != S.BOOT_N:
        raise Refused(
            f"rules data: bootstrap/n {n} is not xc2.score.BOOT_N {S.BOOT_N} (the imported resampler uses its own)"
        )
    return int(number(rules, "bootstrap", "seed"))


#: the PROSE of the rules data that states a rule this module implements, verbatim (path -> text). A card that
#: rewords one of these changes the rule: the tools refuse until the code follows (the legr_draw pattern).
IMPLEMENTED_PROSE: dict[tuple[str, ...], str] = {
    ("margin", "form"): (
        "margin = max(abs_min, floor_multiple * floor); floor = max(|lo|, |hi|) of the 95 % paired cluster interval "
        "of f(T1) - f(T2)"
    ),
    (
        "margin",
        "t_reference",
    ): "T-bar = T1 and T2 pooled (numerators and denominators summed per cluster)",
    ("margin", "k7_combination"): (
        "pooled: X is read ONCE against T-bar, never against T1 and T2 apart (each X - T1, X - T2 difference is "
        "printed, no act); Leg S: T-bar = S-T rep 0 and rep 1 pooled, X = S-X rep 0 and rep 1 pooled, floor from "
        "S-T rep 0 against rep 1"
    ),
    ("margin", "above"): "f(X) - f(T-bar) > margin",
    ("margin", "below"): "f(T-bar) - f(X) > margin",
    ("margin", "blind"): (
        "floor_multiple * floor >= the room the figure has on the side the rule reads: noise alone closes the room, "
        "the rule cannot fire and its silence is NO READING (N6)"
    ),
    ("margin", "ceiling_case"): (
        "G1 only: the room 1 - f(T-bar) <= abs_min (T-bar within abs_min of 1): the rule is sighted and reads NO "
        "GAIN, reason 'no headroom'"
    ),
    ("margin", "scope"): (
        "the floor-relative H rules H3 and H4, and the printed (no act) G2 and H3d figures; NOT G1 and X1, which "
        "read by the exchange key (DESIGN-G1, D-1374)"
    ),
    ("exchange", "unit"): "the document (the language's complete documents)",
    (
        "exchange",
        "statistic",
    ): "d = f(X) - f(T-bar), ratio of sums; T-bar = T1 and T2 pooled (K-7 unchanged)",
    ("exchange", "assignments"): (
        "for every document any of its runs may be the one called X, the others are T: all 3^D assignments "
        "are counted exactly (6,561 at D = 8; 3,486,784,401 at D = 20), by an exact count over the reachable "
        "sums, never by listing and never by sampling; an assignment with a zero denominator on either side "
        "is dropped and counted; no seed"
    ),
    ("exchange", "guard"): (
        "UNREADABLE (N6; never approximated) only when the box of reachable sums exceeds 250,000,000 cells, "
        "or D exceeds 40 with three labels or 63 with two; the programme must read every Leg R cell of the "
        "draw exactly (three labels at up to 27 documents of 30 chunks, two labels at up to 56); X4 prints "
        "the documents, the box and the read time of every exchange cell of the manifest-size composites, and "
        "a box over a quarter of the guard is an EVAL.32 stop"
    ),
    (
        "exchange",
        "p",
    ): "the share of assignments with d* >= d, the observed one included (X1: d* <= d)",
    (
        "exchange",
        "p_min",
    ): "the share of assignments with d* equal to the largest d* (X1: the smallest)",
    ("exchange", "holds"): "d > abs_min AND p <= alpha_one_sided",
    (
        "exchange",
        "below",
    ): "d < -abs_min AND the share of assignments with d* <= d is <= alpha_one_sided",
    ("exchange", "blind_by_size"): "p_min > alpha_one_sided: the rule cannot fire: NO READING (N6)",
    ("exchange", "window_pairs"): "two labels a document: 2^D exact",
    ("exchange", "documents"): (
        "D = the complete documents with at least one chunk of the cell's CHUNK language, whatever the document's "
        "own language; a document with no relation in that language in any run multiplies the assignments without "
        "changing any d*, so p and p_min do not depend on whether it is counted"
    ),
    ("bootstrap", "cluster_membership"): (
        "a language's clusters are the complete documents that hold at least one chunk of that CHUNK language (their "
        "own-language documents and any other document with such a chunk); legr_size counts documents by DOCUMENT "
        "language"
    ),
    ("figures", "M9.coverage_docnoun", "units_min_counts"): (
        "the denominator of T-bar: |U(T1)| + |U(T2)| of the population"
    ),
    ("margin", "floor_unreadable"): (
        "lo or hi null (a zero denominator in a resample) = NO READING for that figure and language"
    ),
    ("bootstrap", "function"): "xc2.score._boot_ratio_diff (imported, never copied)",
    ("figures", "M8.located_share", "room_above"): "1 - f(T-bar)",
    ("figures", "M8.located_share", "room_below"): "f(T-bar)",
    ("figures", "M8.located_per_chunk", "rel_min_to_margin"): "abs_min = rel_min * f(T-bar)",
    ("figures", "M8.located_per_chunk", "room_below"): "f(T-bar)",
    ("figures", "M9.coverage", "room_below"): "tt (X's coverage can fall to 0)",
    ("figures", "M9.coverage_docnoun", "room_below"): "tt",
    ("figures", "S.reading_a_bounds", "room_below"): "LOWER(T-bar)",
}
#: the room each stated side has (``room_above`` = 1 - f(T-bar); every ``room_below`` text above is f(T-bar) of the
#: figure: tt for M9, LOWER for the Leg S bound)
ROOM_KEYS = ("room_above", "room_below")


def prose_problems(
    rules: Mapping[str, Any], table: Mapping[tuple[str, ...], str] = IMPLEMENTED_PROSE
) -> list[str]:
    """Where the rules data's prose differs from the rule the code implements (empty = it states this code's rule).
    A figure key ``room_*`` or ``rel_min_to_margin`` that the table does not hold is a problem too."""
    out: list[str] = []
    for path, text in table.items():
        try:
            got = get(rules, *path)
        except Refused:
            out.append(f"{'/'.join(path)}: missing")
            continue
        if got != text:
            out.append(
                f"{'/'.join(path)}: the stated rule differs from the rule this code implements"
            )
    if table is IMPLEMENTED_PROSE:
        for fig, body in (rules.get("figures") or {}).items():
            for k in body if isinstance(body, Mapping) else ():
                if (k.startswith("room_") or k == "rel_min_to_margin") and (
                    "figures",
                    fig,
                    k,
                ) not in table:
                    out.append(f"figures/{fig}/{k}: a room this code does not implement")
    return out


def check_prose(
    rules: Mapping[str, Any], table: Mapping[tuple[str, ...], str] = IMPLEMENTED_PROSE
) -> None:
    probs = prose_problems(rules, table)
    if probs:
        raise Refused("rules data: " + "; ".join(probs[:6]))


def incomplete_cause(run_json: Mapping[str, Any]) -> str | None:
    """D-1393: a run the runtime call ceiling cut (run.json ``incomplete`` true, written by legr_run and xc2.run) is
    NO READING in any leg, never a reading on partial data. Returns the cause from the run's own ``call_ceiling``
    block ("call ceiling reached: <total> of <approved>"), None for a complete run."""
    if not run_json.get("incomplete"):
        return None
    cc = run_json.get("call_ceiling") or {}
    total = cc.get("total")
    if total is None and cc.get("spent_before") is not None and cc.get("used") is not None:
        total = int(cc["spent_before"]) + int(cc["used"])
    approved = cc.get("approved")
    if total is None or approved is None:
        return "call ceiling reached: the count is not in run.json's call_ceiling"
    return f"call ceiling reached: {int(total):,} of {int(approved):,}"


# ------------------------------------------------------------------------------------------------- figure maths
Rows = Mapping[str, Sequence[float]]


def rnd(x: float | None) -> float | None:
    return None if x is None else round(float(x), ND)


def ratio(rows: Rows, clusters: Sequence[str]) -> float | None:
    """sum(num) / sum(den) over ``clusters`` (None when the denominator is 0)."""
    num = sum(float(rows[c][0]) for c in clusters)
    den = sum(float(rows[c][1]) for c in clusters)
    return None if den == 0 else num / den


def pooled(a: Rows, b: Rows) -> dict[str, list[float]]:
    """T-bar: numerators and denominators summed per cluster (clusters of both)."""
    return {
        c: [float(a[c][0]) + float(b[c][0]), float(a[c][1]) + float(b[c][1])]
        for c in sorted(set(a) & set(b))
    }


def figure_margin(
    rules: Mapping[str, Any], figure: str, t1: Rows, t2: Rows, seed: int | None = None
) -> dict[str, Any]:
    """The margins block of one figure in one language from its T1 / T2 per-cluster rows (card section 5)."""
    fig = get(rules, "figures", figure)
    check_prose(rules)
    mult = number(rules, "margin", "floor_multiple")
    if seed is None:
        seed = boot_seed(rules)
    shared = sorted(set(t1) & set(t2))
    out: dict[str, Any] = {
        "figure": figure,
        "n_clusters": len(shared),
        "clusters_t1_only": len(set(t1) - set(t2)),
        "clusters_t2_only": len(set(t2) - set(t1)),
        "floor_multiple": mult,
    }
    tbar = pooled(t1, t2)
    f_t1, f_t2, f_tbar = ratio(t1, shared), ratio(t2, shared), ratio(tbar, shared)
    out |= {"f_t1": rnd(f_t1), "f_t2": rnd(f_t2), "f_tbar": rnd(f_tbar)}
    out["den_tbar"] = rnd(sum(tbar[c][1] for c in shared))
    from xc2 import score as S

    boot = (
        S._boot_ratio_diff(
            {c: list(t1[c]) for c in shared}, {c: list(t2[c]) for c in shared}, 0, 1, seed=seed
        )
        if shared
        else {"delta": None, "lo": None, "hi": None, "n_passages": 0}
    )
    lo, hi = boot["lo"], boot["hi"]
    out |= {"delta_t1_t2": boot["delta"], "lo": lo, "hi": hi}
    if lo is None or hi is None or f_tbar is None:
        out |= {"unreadable": True, "floor": None, "margin": None, "abs_min": None}
        for side in ("above", "below"):
            if f"room_{side}" in fig:
                out[f"room_{side}"] = None
                out[f"blind_{side}"] = None
        return out
    floor = max(abs(float(lo)), abs(float(hi)))
    if "abs_min" in fig:
        abs_min = number(rules, "figures", figure, "abs_min")
        out["abs_min_source"] = "abs_min"
    elif "rel_min" in fig:
        abs_min = number(rules, "figures", figure, "rel_min") * f_tbar
        out["abs_min_source"] = "rel_min x f_tbar"
    else:
        raise Refused(f"rules data: figure {figure} states neither abs_min nor rel_min")
    margin = max(abs_min, mult * floor)
    out |= {
        "unreadable": False,
        "floor": rnd(floor),
        "abs_min": rnd(abs_min),
        "margin": rnd(margin),
    }
    rooms = {"above": 1.0 - f_tbar, "below": f_tbar}
    for side in ("above", "below"):
        if f"room_{side}" not in fig:
            continue
        room = rooms[side]
        out[f"room_{side}"] = rnd(room)
        out[f"blind_{side}"] = mult * floor >= room
    return out


def side_reading(block: Mapping[str, Any], f_x: float | None, side: str) -> str:
    """ABOVE / BELOW / WITHIN of f(X) against T-bar by the block's margin on ONE side, or BLIND / UNREADABLE when
    the side cannot be read. ``side`` is "above" or "below"."""
    if block.get("unreadable") or f_x is None or block.get("f_tbar") is None:
        return "UNREADABLE"
    if block.get(f"blind_{side}"):
        return "BLIND"
    d = float(f_x) - float(block["f_tbar"])
    m = float(block["margin"])
    if side == "above":
        return "ABOVE" if d > m else "WITHIN"
    return "BELOW" if -d > m else "WITHIN"


# ------------------------------------------------------------------------------------------------- the exchange key
#: the guard of the exact count (DESIGN-S6B B6, H17 unchanged in meaning): the count runs on a dense array over the BOX
#: of reachable (numerator, denominator) sums of the X side; a box over this many cells, or an assignment count that
#: reaches 2^64 (the counts are exact unsigned 64-bit: D <= 40 at three labels, D <= 63 at two), is UNREADABLE, said.
#: Memory (REVIEW-XB2F m6): two arrays of the box (8 bytes a cell: 4 GB at the guard) PLUS the post-processing, which
#: scales with the REACHABLE cells (the nonzero counts: indices, sums, the d* numerators and denominators, masks; about
#: 130 bytes a reachable cell; measured 5.91 GB at a 235.7M-cell box with 45.6M reachable). A dense fill near the guard
#: can therefore pass a MemoryMax 8G scope (BG.19) before it reads UNREADABLE; realistic boxes sit far inside (X4 stops
#: at a quarter of the guard, 62.5M cells: 1.95 GB measured). No guard on reachable cells: exchange.guard names the
#: box and D only.
EXCHANGE_STATE_CAP = 250_000_000
#: the assignment count the unsigned 64-bit counts hold exactly
EXCHANGE_COUNT_LIMIT = 2**64
Option = tuple[
    int, int, int, int
]  # (x_num, x_den, t_num, t_den) of one document under one label assignment


def _int(v: float, what: str) -> int:
    f = float(v)
    if not f.is_integer():
        raise Refused(f"exchange: {what} is not a count ({v!r}); the exact test reads counts")
    return int(f)


def exchange_three(
    rows: Mapping[str, Mapping[str, Sequence[float]]],
) -> tuple[list[list[Option]], list[int]]:
    """Per document (rows: doc -> {T1, T2, X} = [num, den]) the three assignments (the run called X is T1, T2 or X;
    the other two are pooled as T) and the observed one (X)."""
    opts: list[list[Option]] = []
    for doc in sorted(rows):
        r = rows[doc]
        v = {
            k: (_int(r[k][0], f"{doc} {k}"), _int(r[k][1], f"{doc} {k}")) for k in ("T1", "T2", "X")
        }
        doc_opts = []
        for xr in ("T1", "T2", "X"):
            others = [k for k in ("T1", "T2", "X") if k != xr]
            doc_opts.append(
                (v[xr][0], v[xr][1], sum(v[k][0] for k in others), sum(v[k][1] for k in others))
            )
        opts.append(doc_opts)
    return opts, [2] * len(opts)


def exchange_two(
    x_rows: Mapping[str, Sequence[float]], t_rows: Mapping[str, Sequence[float]]
) -> tuple[list[list[Option]], list[int]]:
    """The window's pairs (``exchange.window_pairs``): two labels a document, the planted run X and the reference
    T; the observed assignment is (X, T). Documents in both only."""
    opts: list[list[Option]] = []
    for doc in sorted(set(x_rows) & set(t_rows)):
        xn, xd = _int(x_rows[doc][0], doc), _int(x_rows[doc][1], doc)
        tn, td = _int(t_rows[doc][0], doc), _int(t_rows[doc][1], doc)
        opts.append([(xn, xd, tn, td), (tn, td, xn, xd)])
    return opts, [0] * len(opts)


def _exact_box(
    options: Sequence[Sequence[Option]],
) -> tuple[Any, int, int] | str:
    """The exact count of assignments over the BOX of the X side's reachable sums (DESIGN-S6B B6): each document's
    options are offset by its smallest numerator and denominator, and the count array (unsigned 64-bit, exact while
    the assignment count is under 2^64) takes each document's shifted copies. Returns (counts, base_num, base_den),
    or the reason the guard refuses."""
    import numpy as np

    n_assign = 1
    for doc_opts in options:
        n_assign *= len(doc_opts)
    if n_assign >= EXCHANGE_COUNT_LIMIT:
        return f"the assignment count {n_assign} reaches 2^64 (the exact unsigned 64-bit count's bound)"
    mins = [(min(o[0] for o in d), min(o[1] for o in d)) for d in options]
    wid = [
        (max(o[0] for o in d) - mn, max(o[1] for o in d) - md)
        for d, (mn, md) in zip(options, mins, strict=True)
    ]
    w_n = sum(w[0] for w in wid) + 1
    w_d = sum(w[1] for w in wid) + 1
    if w_n * w_d > EXCHANGE_STATE_CAP:
        return (
            f"the exact count's box of {w_n * w_d} cells exceeds its guard of {EXCHANGE_STATE_CAP}"
        )
    cur = np.zeros((w_n, w_d), dtype=np.uint64)
    nxt = np.zeros((w_n, w_d), dtype=np.uint64)
    cur[0, 0] = 1
    cn = cd = 1
    for d, (mn, md), (wn, wd) in zip(options, mins, wid, strict=True):
        nn, nd = cn + wn, cd + wd
        nxt[:nn, :nd] = 0
        for o in d:
            a, b = o[0] - mn, o[1] - md
            nxt[a : a + cn, b : b + cd] += cur[:cn, :cd]
        cur, nxt = nxt, cur
        cn, cd = nn, nd
    return cur[:cn, :cd], sum(m[0] for m in mins), sum(m[1] for m in mins)


def _extreme(num: Any, den: Any, fl: Any, cnt: Any, top: bool) -> int:
    """The count of assignments at the exact largest (``top``) or smallest d*: a float prefilter, then Fractions."""
    from fractions import Fraction

    import numpy as np

    m = float(fl.max() if top else fl.min())
    tol = 1e-9 * max(1.0, abs(m))
    cand = np.nonzero(fl >= m - tol if top else fl <= m + tol)[0]
    fr = {int(k): Fraction(int(num[k]), int(den[k])) for k in cand}
    ext = max(fr.values()) if top else min(fr.values())
    return sum(int(cnt[k]) for k, v in fr.items() if v == ext)


def exchange(options: Sequence[Sequence[Option]], observed: Sequence[int]) -> dict[str, Any]:
    """The exact exchange distribution of d = f(X) - f(T) over every assignment (``exchange.assignments``): an exact
    count over the reachable sums (``_exact_box``, DESIGN-S6B B6), never listed and never sampled; every comparison
    with d is exact in integers (a float prefilter decides only what lies clear of d by far more than its error)."""
    from fractions import Fraction

    import numpy as np

    if not options:
        return {"documents": 0, "readable": False, "why": "no document"}
    n_tot = d_tot = 0
    for doc_opts in options:
        tot = {(o[0] + o[2], o[1] + o[3]) for o in doc_opts}
        if len(tot) != 1:
            raise Refused(
                "exchange: a document's runs do not sum to one total under every assignment"
            )
        a, b = tot.pop()
        n_tot += a
        d_tot += b
    box = _exact_box(options)
    if isinstance(box, str):
        return {"documents": len(options), "readable": False, "why": box}
    counts, base_n, base_d = box
    obs = (
        sum(o[i][0] for o, i in zip(options, observed, strict=True)),
        sum(o[i][1] for o, i in zip(options, observed, strict=True)),
    )
    o_tn, o_td = n_tot - obs[0], d_tot - obs[1]
    d_obs = None if obs[1] == 0 or o_td == 0 else Fraction(obs[0], obs[1]) - Fraction(o_tn, o_td)
    ii, jj = np.nonzero(counts)
    cnt = counts[ii, jj]
    big = max(abs(n_tot), abs(d_tot), abs(base_n), abs(base_d)) >= 2**31
    dt = object if big else np.int64
    xn = ii.astype(dt) + base_n
    xd = jj.astype(dt) + base_d
    tn, td = n_tot - xn, d_tot - xd
    ok = (xd != 0) & (td != 0)
    total = int(cnt.sum(dtype=np.uint64))
    valid = int(cnt[ok].sum(dtype=np.uint64))
    dropped = total - valid
    out: dict[str, Any] = {
        "documents": len(options),
        "assignments": total,
        "dropped_zero_denominator": dropped,
        "valid": valid,
    }
    if d_obs is None or not valid:
        return out | {
            "readable": False,
            "why": "the observed assignment has a zero denominator",
            "d": None,
        }
    xn, xd, tn, td, cv = xn[ok], xd[ok], tn[ok], td[ok], cnt[ok]
    num = xn * td - tn * xd  # d* = num / den, den > 0
    den = xd * td
    fl = np.asarray(num, dtype=np.float64) / np.asarray(den, dtype=np.float64)
    p_, q_ = d_obs.numerator, d_obs.denominator
    df = p_ / q_
    tol = 1e-9 * max(1.0, abs(df))
    above, below = fl > df + tol, fl < df - tol
    ge = int(cv[above].sum(dtype=np.uint64))
    le = int(cv[below].sum(dtype=np.uint64))
    for k in np.nonzero(~(above | below))[0]:
        lhs, rhs = int(num[k]) * q_, p_ * int(den[k])
        ge += int(cv[k]) if lhs >= rhs else 0
        le += int(cv[k]) if lhs <= rhs else 0
    n_hi = _extreme(num, den, fl, cv, True)
    n_lo = _extreme(num, den, fl, cv, False)
    return out | {
        "readable": True,
        "d": rnd(float(d_obs)),
        "f_x": rnd(obs[0] / obs[1]),
        "f_t": rnd(o_tn / o_td),
        "p_above": rnd(ge / valid),
        "p_below": rnd(le / valid),
        "p_min_above": rnd(n_hi / valid),
        "p_min_below": rnd(n_lo / valid),
        # integers for the decision (review m7): verdict decides on these, the rounded figures above are printed
        "exact": {
            "d": [d_obs.numerator, d_obs.denominator],
            "f_t": [o_tn, o_td],
            "ge": ge,
            "le": le,
            "valid": valid,
            "n_hi": n_hi,
            "n_lo": n_lo,
        },
    }


# ------------------------------------------------------------------------------------------------- measures adapter
#: the rules that read by the exchange key, not the margins rule (``margin.scope``, pinned verbatim above)
EXCHANGE_RULES = ("G1", "X1")


def legr_figures(rules: Mapping[str, Any]) -> list[str]:
    """The floor-relative figures margins computes: every figure a Leg R rule in the margins scope reads."""
    out: set[str] = set()
    for rid, r in get(rules, "rules").items():
        if rid in EXCHANGE_RULES:
            continue
        if isinstance(r, Mapping) and r.get("figure") and list(r.get("legs") or []) == ["R"]:
            if r["figure"] not in get(rules, "figures"):
                raise Refused(
                    f"rules data: rule {rid} reads figure {r['figure']} the figures block lacks"
                )
            out.add(str(r["figure"]))
    return sorted(out)


def detail_rows(
    detail: Mapping[str, Any], lang: str, figure: str
) -> dict[str, dict[str, list[float]]]:
    """{"T1": rows, "T2": rows, "X": rows} of one figure and language from measures-detail.json (each: cluster ->
    [num, den]; a cluster appears under a run only when its row holds that run).

    ADAPTER (XB2-C's measures-detail.json, schema "xp-measures-detail/1"): ``by_language.<lang>.<figure>.<cluster>``
    is a row whose keys ``T1``, ``T2``, ``X`` hold [num, den] (ratio figures by role; coverage figures carry the
    card's rows under the same names, XB2-C writes them for the roles T1, T2, X). Other keys (``pop``, ``cov``) are
    not read here."""
    try:
        rows = detail["by_language"][lang][figure]
    except (KeyError, TypeError) as e:
        raise Refused(f"measures detail: no rows for {figure} in {lang}") from e
    if not isinstance(rows, Mapping):
        raise Refused(f"measures detail: rows of {figure} / {lang} are not a mapping")
    out: dict[str, dict[str, list[float]]] = {"T1": {}, "T2": {}, "X": {}}
    for cid in sorted(rows):
        row = rows[cid]
        if not isinstance(row, Mapping):
            raise Refused(f"measures detail: a row of {figure} / {lang} is not a mapping")
        for run in ("T1", "T2", "X"):
            v = row.get(run)
            if v is None:
                continue
            if not (isinstance(v, list | tuple) and len(v) == 2):
                raise Refused(f"measures detail: {figure} / {lang} {run} is not [num, den]")
            out[run][str(cid)] = [float(v[0]), float(v[1])]
    if not out["T1"] or not out["T2"]:
        raise Refused(f"measures detail: {figure} / {lang} holds no T1 / T2 rows")
    return out


def tt_block_sha256(detail: Mapping[str, Any], figures: Sequence[str]) -> str:
    """sha256 of the T1 / T2 rows margins read (verdict and the window check that the margins are of these runs)."""
    block = {}
    for lang in sorted(detail.get("by_language") or {}):
        for fig in figures:
            try:
                rows = detail_rows(detail, lang, fig)
            except Refused:
                continue
            block[f"{lang}|{fig}"] = {"T1": rows["T1"], "T2": rows["T2"]}
    return sha256_json(block)


def build(
    rules: Mapping[str, Any],
    measures: Mapping[str, Any],
    detail: Mapping[str, Any],
    not_a_reading: bool,
) -> dict[str, Any]:
    notes = door(rules, not_a_reading)
    option_b_door(rules)
    if not measures.get("of_record", False) and not not_a_reading:
        raise Refused(
            "measures.json is not of record (a stub, synth, adapted or limited input): pass --not-a-reading"
        )
    seed = boot_seed(rules)
    figs = legr_figures(rules)
    out: dict[str, Any] = {"by_language": {}}
    for lang in languages(rules, "all"):
        for fig in figs:
            try:
                rows = detail_rows(detail, lang, fig)
            except Refused:
                out["by_language"].setdefault(lang, {})[fig] = {"figure": fig, "absent": True}
                continue
            out["by_language"].setdefault(lang, {})[fig] = figure_margin(
                rules, fig, rows["T1"], rows["T2"], seed
            )
    out["figures"] = figs
    out["tt_rows_sha256"] = tt_block_sha256(detail, figs)
    out["notes"] = notes
    out["of_record"] = not not_a_reading
    if not_a_reading:
        out["stamp"] = "NOT A READING"
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xprompt.margins", description=__doc__.split("\n\n")[0])
    ap.add_argument("--measures", required=True, type=Path)
    ap.add_argument("--detail", type=Path, default=None)
    ap.add_argument("--rules", type=Path, default=RULES_DEFAULT)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--not-a-reading", action="store_true")
    a = ap.parse_args(argv)
    try:
        rules = load_rules(a.rules)
        measures = json.loads(a.measures.read_text(encoding="utf-8"))
        dpath = a.detail or a.measures.with_name(f"{a.measures.stem}-detail.json")
        detail = json.loads(dpath.read_text(encoding="utf-8"))
        out = build(rules, measures, detail, a.not_a_reading)
    except (Refused, OSError, ValueError) as e:
        print(f"XP-MARGINS REFUSED: {e}", file=sys.stderr)
        return 2
    out |= {
        "schema": MARGINS_SCHEMA,
        "rules_sha256": rules_sha256(a.rules),
        "measures_sha256": sha256_file(a.measures),
    }
    write_json(a.out, out)
    blind = sorted(
        f"{lang}:{fig}:{side}"
        for lang, figs in out["by_language"].items()
        for fig, b in figs.items()
        for side in ("above", "below")
        if b.get(f"blind_{side}")
    )
    print(
        f"XP-MARGINS-OK out={a.out} figures={len(out['figures'])} blind={blind} of_record={out['of_record']}"
    )
    return 0


def write_json(p: Path, obj: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True) + "\n", encoding="ascii"
    )


if __name__ == "__main__":
    raise SystemExit(main())
