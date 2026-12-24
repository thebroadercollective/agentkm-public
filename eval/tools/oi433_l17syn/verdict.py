"""OI-433 L17 synthetic re-test (owner ruling R-145-36): the VERDICT RULE, its C3 output plants and its simulation.

    python -m oi433_l17syn.verdict score --run-root <run> --pack-root <pack A root> [--pack-root <pack B root>]
        --params <frozen params.json> [--out <report file>] [--rows-out <local rows.jsonl>]
    python -m oi433_l17syn.verdict canary --run-root <run> --pack-root <pack A root>
    python -m oi433_l17syn.verdict split-main --pack-root <pack A root> --out-dir <lists dir>
    python -m oi433_l17syn.verdict retry-list --run-root <run> --pack-root <pack root> [...] --out-dir <lists dir>
    python -m oi433_l17syn.verdict rerun-list --rows <rows.jsonl of score> --pack-root <pack root> [...] --out-dir <dir>
    python -m oi433_l17syn.verdict rerun --run-root <run> --rerun-root <second capture's run> --pack-root <pack root>
        [--pack-root ...] --params <frozen params.json>
    python -m oi433_l17syn.verdict simulate --params <params.json> [--trials 5000] [--set <key>=<value>]
    python -m oi433_l17syn.verdict termd --params <params.json>

``score`` reads the existing chain's outputs under ``<run>`` — the L-433 capture roots (one engine read per page, the
lever forced OFF: the switch never changes what the engine is asked) and ``replay.py``'s per-arm page texts (the
production page loop with the switch off / on over the SAME recorded emission, so the two arms differ by the writer and
by nothing else) — scores every pack page against its KNOWN table (``score.py``) and prints a counts-only report.

PAGE CLASSES (every class the chain can emit has a disposition here, EVAL.33):
  unread:not_captured / unread:capture_error / unread:route:<route> / unread:excluded   never scored; bounded by term N2
  read, not acted        the two arms wrote the same BODY rows: the switch does nothing to this page's body (REACH)
  read, header-only      the two arms differ in header rows only (a header row span repaired, no body row span
                         written): in no body term, floor, reach or stratum; on a gated page it is read in the
                         header-changed set of term (d) when scored, and counted report-only when unscored
  read, acted, unscored  the reader's text anchors under half the printed rows, or the key column or a label column
                         cannot be found under its header in the legacy arm: no reading; bounded by term N3
  read, acted, scored    better / same / worse, and wrong fill or not (``score.pair``)

THE GATED SET is keyed on truth, never on the emission: pack pages whose PRINTED table has a merged body row
(klass ``body``) on the scanned tiers. ``acted`` — the two arms differ in at least one BODY row, the mechanism's own
key restricted to the body (OI-446; review r1 M1) — splits it; the rule reads the acted, scored pages and REPORTS the
reach beside every figure. TERM (d) reads three page sets, each against its bar with its OWN denominator (review r2
N1: no set's share may move with another's count): the registered CONTROL pages, the registered HEADER-ONLY pages
(both on the scanned tiers, read and scored), and the gated pages the switch changed in the HEADER ALONE. A page of
a term (d) set is HARMED when its switch-on text reads worse than its switch-off text or carries a wrong fill
(review r2 X1). The clean stratum is report-only.

THE RULE (``decide_counts``; thresholds only from the frozen params file, never a code default):
  STOP        a SAFETY or KIT defect of the replay (its exit 3 / 4): no verdict.
  NO READING  N1 the capture is incomplete; N2 more than ``route_loss_max_share`` of the gated pages are unread; N3 more
              than ``unscored_max_share`` of the acted gated pages are unscored; N4 fewer than ``acted_min`` acted,
              scored gated pages over every registered pack, or — after pack A — the extension is FUTILE (the acted
              count scaled to both packs stays under ``futility_share`` x ``acted_min``: the reader emits almost no
              row span, and reading pack B would only spend engine time); N5 the C3 checks on the pages this run
              read do not hold (the oracle outputs must PASS, the high-dose planted outputs must FAIL, and no PASS
              may survive the high-dose plant on the run's own outputs); N6 a registered collateral kind was read
              and scored on fewer than ``collateral_min_n`` pages (its bar alone would break on one or two pages,
              or hold on none: the reading would not speak for ordinary tables).
  EXTEND      (the pre-registered next step, never a verdict) pack B is registered and not yet read, and reading it
              is not futile. THE READING IS ONE READING OVER BOTH PACKS (review r1, O6): after pack A no term is
              computed and neither PASS nor FAIL can print, whatever pack A holds. The one stop after pack A reads
              the ACTED COUNT only — never an outcome — so it cannot bias one.
  PASS        all of: (a) WORSE THAN THE SWITCH-OFF PAGE: grid worse on <= ``harm_max_share`` of the acted pages
              (more false assertions than the legacy page, then more gaps; legacy is so wrong on an acted page that
              this term is NOT the guard against a wrong fill — term (c) is); (b) BENEFIT grid better on >=
              ``benefit_min_share``; (c) WRONG FILL on <= ``wrong_fill_max_share``; (d) COLLATERAL, per page set:
              harmed pages under the set's breaking count, ``max(floor(bar x n) + 1, collateral_min_trip)`` — the
              bar is ``collateral_max_share`` for the control and the header-only pages and
              ``header_changed_max_share`` for the gated pages changed in the header alone, whose count is the
              reader's and may be small: under ``header_changed_min_n`` pages that set still breaks at
              ``collateral_min_trip`` harmed pages and a hold is printed as no finding; (e) STRATA no active
              language and no scanned tier with >= ``stratum_min_n`` acted pages has grid worse on more than
              ``stratum_harm_max_share``.
  FAIL        otherwise.

C3 (R-139-13: known-worse = synthesized worse OUTPUTS, never a changed input). :func:`oracle_arms` writes what the
two production writers give from a page's PRINTED table (the known-good pair). :func:`plant` rewrites a grid page text
on a seeded share (the DOSE) of the target pages: ``wrong_label`` puts another group's label on every covered row;
``rotate`` shifts every body row's cells one column to the right; ``no_gain`` writes the legacy page with one row
key in bold (the switch acts and repairs nothing: benefit falls, no other term moves); ``header_shift`` shifts every
header row one column to the right and leaves the body as written (the page reads worse and is not body-acted).
``score`` runs all over the pages THIS RUN READ before a PASS or FAIL is printed (N5): the oracle pair on every read
page must read PASS, and the oracle outputs synthesized worse at ``c3_fail_dose`` must read FAIL — the three body
plants on the gated pages, ``rotate`` on the control pages, ``header_shift`` on the header-only pages and, on the
header-repair base (:func:`header_repair_arms`), ``header_shift`` on the gated pages changed in the header alone;
each term (d) plant must break its own term and no other. That tests the instrument, not the switch, and reads the
same whatever the real reading says. The same plants on the run's OWN grid outputs must not read PASS at
``c3_fail_dose``; the lower doses are printed report-only on both bases.

``simulate`` draws page classes from stated rates on the registered pack plan (pack A, the futility stop, then one
reading over both packs; the collateral pages drawn BY KIND; header repairs on the pages that have a spanned header)
and runs ``decide_counts`` — the same function the real reading runs. ``termd`` prints term (d) both ways per page
set by exact binomial (false FAIL of a known-better reader, wrong hold at 2 x and 3 x the bar).

THE RE-RUN (``rerun-list``, ``rerun``; review r1 M3) reads again every gated page the first run acted on in the body
and as many inert gated pages, and compares page readings and the rule's BODY terms: see :func:`rerun_lines`. Term
(d)'s pages are not read again; a first verdict that broke on term (d) never reads RERUN PASS (exit 6).

No model, no network, no database. Byte-deterministic.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from oi433_l17syn import pack as pack_mod
from oi433_l17syn import score
from oi433_l17syn.degrade import SCANNED_TIERS

from km.common.jsonl import jsonl_lines

PARAM_KEYS = (
    "acted_min",
    "harm_max_share",
    "benefit_min_share",
    "wrong_fill_max_share",
    "collateral_max_share",
    "stratum_min_n",
    "stratum_harm_max_share",
    "route_loss_max_share",
    "unscored_max_share",
    "futility_share",
    "c3_fail_dose",
    "rerun_min_acted",
    "rerun_same_min_share",
    "collateral_min_n",
    "collateral_min_trip",
    "header_changed_max_share",
)
ARMS = ("legacy", "align", "grid")
PLANT_SEED = 4331202
SIM_SEED = 4331203
DOSES = (0.05, 0.15, 0.4)
#: the synthesized outputs (R-139-13): another group's label on covered rows / every body row shifted / no repair
PLANT_KINDS = ("wrong_label", "rotate", "no_gain")
#: the plant that damages a page's HEADER and leaves every body row as written (D-1030 addendum, points 2 and 3): the
#: synthesized known-worse of the header-only pages and of the gated pages the switch changed in the header alone
HEADER_PLANT = "header_shift"
#: the registered collateral page kinds term (d) reads, each against the bar (review r2 N1)
COLLATERAL_KINDS = ("control", "header")
#: every page set term (d) reads, each with its own denominator: the two registered kinds, and the gated pages the
#: switch changed in the header alone (a term of their own: D-1030 addendum, point 3)
D_SETS = (*COLLATERAL_KINDS, "gated_header")
D_NAMES = {
    "control": "CONTROL pages (no row span printed)",
    "header": "HEADER-ONLY pages (row spans in the header alone)",
    "gated_header": "GATED pages the switch changed in the header alone",
}
#: the pack names a reading is made of: a verdict needs every one of them loaded (review r2 n1)
REGISTERED_PACKS = ("A", "B")
EXIT = {"PASS": 0, "FAIL": 1, "NO READING": 2, "STOP": 3, "EXTEND": 5}
#: the re-run's own exit codes (``rerun``): 6 = the gated terms repeat, and the first verdict broke on a term (d)
#: set the re-run does not read again — never a PASS (review r2 n2)
RERUN_EXIT = {"PASS": 0, "FAIL": 1, "NOT READ FOR TERM (d)": 6}


def load_params(path: Path | None) -> dict[str, float]:
    if path is None or not path.is_file():
        raise SystemExit(
            "REFUSE: --params <frozen params file> is required (no code default is a threshold)"
        )
    p = json.loads(path.read_text(encoding="utf-8"))
    missing = [k for k in PARAM_KEYS if k not in p]
    extra = [k for k in p if k not in PARAM_KEYS]
    if missing or extra:
        raise SystemExit(f"REFUSE: params file keys: missing {missing}, unknown {extra}")
    return {k: float(p[k]) for k in PARAM_KEYS}


# ------------------------------------------------------------------------------------------------- loading a run


def capture_roots(run_root: Path) -> list[Path]:
    """Every L-433 capture root under the run root (``<run>/cap-*``), in name order."""
    return sorted(p for p in run_root.glob("cap-*") if (p / "L-433-OCR").is_dir())


def load_run(run_root: Path) -> dict[str, Any]:
    """The chain's outputs: emissions and capture rows (all capture roots), the replayed pages, each arm's page text."""
    from oi433_l17 import replay as old_replay

    from km.ingest.pagetext import read_pagetexts

    roots = capture_roots(run_root)
    emissions, cap_rows, complete = old_replay.load_captures(roots) if roots else ({}, {}, False)
    lo = run_root / "local-only" / "replay"
    replayed: dict[tuple[str, int], dict[str, Any]] = {}
    pj = lo / "pages.jsonl"
    if pj.is_file():
        for ln in jsonl_lines(pj.read_text(encoding="utf-8")):
            if ln.strip():
                r = json.loads(ln)
                replayed[(r["sha256"], int(r["page"]))] = r
    arms: dict[tuple[str, int], dict[str, str]] = {}
    for sha in sorted({k[0] for k in replayed}):
        for a in ARMS:
            for pt in read_pagetexts(lo / a / "derived", sha):
                arms.setdefault((sha, pt.page), {})[a] = pt.markdown
    counts_file = run_root / "replay-counts.json"
    counts = json.loads(counts_file.read_text(encoding="utf-8")) if counts_file.is_file() else {}
    return {
        "emissions": emissions,
        "capture_rows": cap_rows,
        "capture_complete": complete,
        "replayed": replayed,
        "arms": arms,
        "replay_counts": counts,
    }


def page_status(key: tuple[str, int], run: dict[str, Any]) -> str:
    from oi433_l17 import replay as old_replay

    em = run["emissions"].get(key)
    if em is None:
        return "unread:not_captured"
    if old_replay.capture_errored(em, run["capture_rows"].get(key)):
        return "unread:capture_error"
    if em.get("hybrid_route") != "dots":
        return f"unread:route:{em.get('hybrid_route')}"
    if key not in run["replayed"] or not {"legacy", "grid"} <= set(run["arms"].get(key) or {}):
        return "unread:excluded"
    return "read"


def page_rows(
    truth: dict[tuple[str, int], dict[str, Any]], run: dict[str, Any]
) -> list[dict[str, Any]]:
    """One row per pack page: its slot, its status and (read pages) its paired reading. Counts and ids only."""
    from oi433_l17 import replay as old_replay

    out = []
    for key in sorted(truth):
        t = truth[key]
        row: dict[str, Any] = {
            "page_id": t["page_id"],
            "pack": t["pack"],
            "klass": t["truth"]["klass"],
            "shape": t["truth"]["shape"],
            "lang": t["truth"]["lang"],
            "tier": t["tier"],
            "status": page_status(key, run),
        }
        if row["status"] == "read":
            row.update(_reading(t["truth"], run["arms"][key]))
            els = old_replay.final_dots_elements(run["emissions"][key])
            row["span_extent"] = (
                score.span_extent(t["truth"], old_replay.table_htmls(els))
                if els is not None
                else "unreadable"
            )
        out.append(row)
    return out


def _reading(truth: dict[str, Any], arms: dict[str, str]) -> dict[str, Any]:
    p = score.pair(truth, arms)
    return {
        "acted": p["acted"],
        "acted_any": p["acted_any"],
        "acted_header": p["acted_header"],
        "mapped": p["scores"]["legacy"]["required_mapped"],
        "scored": p["scored"],
        "grid": p["grid"],
        "align": p.get("align"),
        "wrong_fill": p["wrong_fill"],
        "grid_reads_less": p["grid_reads_less"],
        "E": {a: p["scores"][a]["E"] for a in p["scores"]},
        "M": {a: p["scores"][a]["M"] for a in p["scores"]},
        "components": {a: p["scores"][a]["components"] for a in p["scores"]},
        "tables": p["scores"]["legacy"]["tables"],
        "anchored_share": p["scores"]["legacy"]["anchored_share"],
        "garbled": p["scores"]["legacy"]["garbled"],
        "unmapped": p["scores"]["legacy"]["unmapped"],
    }


# ------------------------------------------------------------------------------------------------- the rule


def harmed(r: dict[str, Any]) -> bool:
    """A collateral page the switch HARMED: its switch-on text reads worse than its switch-off text, or carries a
    wrong fill (a label or a row key on a row that is not its own: review r2 X1 — on a table with no merged body cell
    a duplicated key drops its row from every count, so only the flag sees it)."""
    return r["grid"] == "worse" or bool(r["wrong_fill"])


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The integers the rule reads, from page rows (the simulation builds the same record directly)."""
    gated = [r for r in rows if r["klass"] == "body" and r["tier"] in SCANNED_TIERS]
    read = [r for r in gated if r["status"] == "read"]
    # M1 (review r1): ``acted`` is the switch acting ON THE BODY. A gated page whose arms differ in header rows only
    # leaves every body term, the floor, the reach and the strata: no such share may move with how often the reader
    # repairs a header.
    # N1 (review r2): the same holds inside term (d). It is read PER PAGE SET, each against the bar with its own
    # denominator: the registered control pages, the registered header-only pages, and — a set of their own, pooled
    # with neither — the gated pages the switch changed in the header alone.
    acted = [r for r in read if r["acted"]]
    scored = [r for r in acted if r["scored"]]
    sets = {
        k: [
            r
            for r in rows
            if r["klass"] == k
            and r["tier"] in SCANNED_TIERS
            and r["status"] == "read"
            and r["scored"]
        ]
        for k in COLLATERAL_KINDS
    }
    sets["gated_header"] = [r for r in read if r["acted_header"] and r["scored"]]
    strata: dict[str, dict[str, int]] = {}
    for r in scored:
        for name in (f"lang:{r['lang']}", f"tier:{r['tier']}"):
            s = strata.setdefault(name, {"n": 0, "worse": 0})
            s["n"] += 1
            s["worse"] += r["grid"] == "worse"
    return {
        "gated": len(gated),
        "read": len(read),
        "acted": len(acted),
        "scored": len(scored),
        "better": sum(1 for r in scored if r["grid"] == "better"),
        "worse": sum(1 for r in scored if r["grid"] == "worse"),
        "wrong_fill": sum(1 for r in scored if r["wrong_fill"]),
        **{k: len(sets[k]) for k in D_SETS},
        **{f"{k}_harmed": sum(1 for r in sets[k] if harmed(r)) for k in D_SETS},
        # report-only: header-changed gated pages the scorer cannot read (no term can see them; printed)
        "gated_header_unscored": sum(1 for r in read if r["acted_header"] and not r["scored"]),
        "strata": strata,
    }


def decide_counts(
    c: dict[str, Any],
    params: dict[str, float],
    *,
    active_languages: tuple[str, ...],
    capture_complete: bool = True,
    safety_defects: int = 0,
    extension_gated: int = 0,
    c3_ok: bool | None = None,
) -> dict[str, Any]:
    """THE RULE over the aggregated integers. Returns the verdict, its cause and every term. ``extension_gated`` is
    the number of gated pages the registered extension pack would still add (0 = none left)."""
    out: dict[str, Any] = {
        "counts": {k: v for k, v in c.items() if k != "strata"},
        "terms": {},
        "cause": None,
    }

    def done(verdict: str, cause: str | None = None) -> dict[str, Any]:
        out["verdict"], out["cause"] = verdict, cause
        return out

    if safety_defects:
        return done("STOP", "safety_or_kit_defect")
    if not capture_complete:
        return done("NO READING", "N1 capture incomplete")
    if c["gated"] == 0 or (c["gated"] - c["read"]) > params["route_loss_max_share"] * c["gated"]:
        return done("NO READING", "N2 route loss")
    if c["acted"] and (c["acted"] - c["scored"]) > params["unscored_max_share"] * c["acted"]:
        return done("NO READING", "N3 unscored")
    if extension_gated:
        # the reading is over EVERY registered pack (review r1, O6): after pack A there is no verdict, only the
        # count-keyed futility stop — never an outcome in the key
        projected = c["scored"] * (c["gated"] + extension_gated) / c["gated"]
        out["projected_acted_with_extension"] = round(projected, 1)
        if projected < params["futility_share"] * params["acted_min"]:
            return done("NO READING", "N4 acted floor, extension futile")
        return done("EXTEND", "the extension pack is not read yet")
    if c["scored"] < params["acted_min"]:
        return done("NO READING", "N4 acted floor")
    short = [k for k in COLLATERAL_KINDS if c[k] < params["collateral_min_n"]]
    if short:
        # a registered collateral kind read on too few pages: term (d) could trip on two or three pages, or hold on
        # none at all — the reading does not speak for ordinary tables (D-1030 addendum, point 1)
        out["collateral_short"] = short
        return done("NO READING", "N6 collateral pages under the minimum")
    if c3_ok is False:
        return done("NO READING", "N5 c3 on the pages read")
    out["terms"], out["strata_failing"] = rule_terms(c, params, active_languages)
    # what a PASS does not speak for: an active language or a scanned tier with too few acted pages to be read alone
    out["strata_unread"] = sorted(
        name
        for name in [f"lang:{a}" for a in active_languages] + [f"tier:{t}" for t in SCANNED_TIERS]
        if c["strata"].get(name, {"n": 0})["n"] < params["stratum_min_n"]
    )
    return done("PASS" if all(out["terms"].values()) else "FAIL")


def d_bar(k: str, params: dict[str, float]) -> float:
    """The bar of a term (d) set: ``collateral_max_share`` for the registered kinds, ``header_changed_max_share`` for
    the gated pages the switch changed in the header alone."""
    return params["header_changed_max_share" if k == "gated_header" else "collateral_max_share"]


def d_trip(k: str, n: int, params: dict[str, float]) -> int:
    """How many harmed pages BREAK the term (d) set ``k`` at ``n`` pages: one more than its bar allows, and never fewer
    than ``collateral_min_trip`` — two pages are not evidence at any share."""
    return max(math.floor(d_bar(k, params) * n + 1e-9) + 1, int(params["collateral_min_trip"]))


def header_changed_min_n(params: dict[str, float]) -> int:
    """THE MINIMUM COUNT of the header-changed set (D-1030 addendum, point 3), derived, not picked: the first count at
    which the BAR, not the page floor, sets the breaking count. Under it the term still breaks at
    ``collateral_min_trip`` harmed pages — a reader that damages the headers it changes still FAILs — and a HOLD is
    not a finding (the report says so). It is not NO READING: no such page reads cleanly, so one such page voiding the
    run would be a cliff."""
    n = 1
    while d_trip("gated_header", n, params) <= params["collateral_min_trip"]:
        n += 1
    return n


def rule_terms(
    c: dict[str, Any], params: dict[str, float], active_languages: tuple[str, ...]
) -> tuple[dict[str, bool], list[str]]:
    """The PASS terms over the aggregated integers — (a), (b), (c), (d) per page set, (e) — and the failing strata.
    No count gate lives here. Term (d) reads three sets, each against the bar with its own denominator: no set's
    share moves with another's count (review r2 N1)."""
    n = c["scored"]
    strata_bad = sorted(
        name
        for name, s in c["strata"].items()
        if (name.startswith("tier:") or name.split(":", 1)[1] in active_languages)
        and s["n"] >= params["stratum_min_n"]
        and s["worse"] > params["stratum_harm_max_share"] * s["n"]
    )
    terms = {
        "a_harm": c["worse"] <= params["harm_max_share"] * n,
        "b_benefit": c["better"] >= params["benefit_min_share"] * n,
        "c_wrong_fill": c["wrong_fill"] <= params["wrong_fill_max_share"] * n,
        **{f"d_{k}": c[f"{k}_harmed"] < d_trip(k, c[k], params) for k in D_SETS},
        "e_strata": not strata_bad,
    }
    return terms, strata_bad


def decide(rows: list[dict[str, Any]], params: dict[str, float], **kw: Any) -> dict[str, Any]:
    return decide_counts(aggregate(rows), params, **kw)


# ------------------------------------------------------------------------------------------------- C3: output plants


def plant(
    truth: dict[tuple[str, int], dict[str, Any]],
    arms: dict[tuple[str, int], dict[str, str]],
    targets: list[tuple[str, int]],
    dose: float,
    kind: str,
    seed: int = PLANT_SEED,
) -> tuple[dict[tuple[str, int], dict[str, str]], int]:
    """A copy of ``arms`` whose GRID page text is synthesized WORSE on a seeded ``dose`` share of ``targets``
    (R-139-13). Returns (arms, pages actually changed): a page with nothing to worsen is skipped, counted by the gap."""
    if kind not in (*PLANT_KINDS, HEADER_PLANT):
        raise ValueError(kind)
    order = sorted(targets)
    random.Random(f"{seed}:{kind}:{dose}").shuffle(order)
    want = math.ceil(dose * len(order))
    out = {k: dict(v) for k, v in arms.items()}
    hit = 0
    for key in order:
        if hit >= want:
            break
        t = truth[key]["truth"]
        new = (
            _no_gain(t, out[key]["legacy"])
            if kind == "no_gain"
            else _worsen(t, out[key]["grid"], kind)
        )
        if new is not None and new != out[key]["grid"]:
            out[key]["grid"] = new
            hit += 1
    return out, hit


def _no_gain(t: dict[str, Any], legacy: str) -> str | None:
    """A switch that ACTS and repairs nothing: the legacy page text with one body row's key set in bold. The body
    differs in bytes (the page is acted), every association is the legacy one (the page reads ``same``): the one
    synthesized output that lowers BENEFIT and no other term (review r1, REV.10 (d) of term b)."""
    loc = score.locate(t, legacy)
    if not loc.anchors:
        return None
    keys = {score.fold(r["key"]): i for i, r in enumerate(t["rows"])}
    tables = [[list(r) for r in rows] for rows in loc.tables]
    (ti, ri), _r = min(loc.anchors.items())
    for j, x in enumerate(tables[ti][ri]):
        if score.best(score.fold(x), keys) is not None:
            tables[ti][ri][j] = f"**{x}**"
            return _replace_tables(legacy, tables)
    return None


def _worsen(t: dict[str, Any], markdown: str, kind: str) -> str | None:
    loc = score.locate(t, markdown)
    label_cols = list(t["label_cols"])
    changed = False
    tables = [[list(r) for r in rows] for rows in loc.tables]
    if kind == HEADER_PLANT:
        # every header row of every table that carries a row key, shifted one column to the right: each column then
        # stands under its neighbour's header. No body row changes, so the page stays out of the body-acted set.
        for ti, first in sorted(loc.first_body.items()):
            for ri in range(first):
                cells = tables[ti][ri]
                if len(cells) > 1 and len(set(cells)) > 1:
                    tables[ti][ri] = cells[-1:] + cells[:-1]
                    changed = True
        return _replace_tables(markdown, tables) if changed else None
    for (ti, ri), r in sorted(loc.anchors.items()):
        row = t["rows"][r]
        cmap = loc.colmap.get(ti, {})
        cells = tables[ti][ri]
        if (
            kind == "rotate"
        ):  # EVERY body row: a defect the legacy writer never makes, so never "same as legacy"
            if len(cells) > 1 and len(set(cells)) > 1:
                tables[ti][ri] = cells[-1:] + cells[:-1]
                changed = True
            continue
        covered = [c for c in label_cols if not row["own"][c] and c in cmap]
        if not covered:
            continue
        for c in covered:
            others = sorted(
                {
                    x["cells"][c]
                    for x in t["rows"]
                    if x["cells"][c] and x["cells"][c] != row["cells"][c]
                }
            )
            j = cmap[c]
            if others and j < len(cells):
                cells[j] = others[(r + c) % len(others)]
                changed = True
    if not changed:
        return None
    return _replace_tables(markdown, tables)


def _replace_tables(markdown: str, tables: list[list[list[str]]]) -> str:
    """The page text with its pipe tables replaced, in order, by ``tables`` re-rendered."""
    out: list[str] = []
    block: list[str] = []
    it = iter(tables)

    def flush() -> None:
        if block:
            if score.gfm_tables("\n".join(block)):
                out.append(score.render_gfm(next(it)))
            else:
                out.extend(block)
            block.clear()

    for line in markdown.split("\n"):
        if score._ROW.match(line):
            block.append(line)
        else:
            flush()
            out.append(line)
    flush()
    return "\n".join(out)


def oracle_arms(truth_row: dict[str, Any]) -> dict[str, str]:
    """The known-good pair of one page: the PRINTED table (the pack's stored oracle emission, written from the
    generator's spec) through the two production writers."""
    from km.evalx.ocr_normalize import html_table_to_gfm, html_table_to_grid_gfm

    html = truth_row["oracle_html"]
    legacy = html_table_to_gfm(html)
    return {"legacy": legacy, "grid": html_table_to_grid_gfm(html) or legacy}


def header_repair_arms(truth_row: dict[str, Any]) -> dict[str, str]:
    """The known-good pair of a HEADER REPAIR on a gated page: the printed table with its header row spans written
    and its body row spans not (each merged body cell once, its covered rows empty — the common reading), through
    the two production writers. The switch then changes the header and no body row."""
    from oi433_l17syn import (
        dryrun,
    )  # the one emission writer of the kit (imported here: dryrun imports this module)

    from km.evalx.ocr_normalize import html_table_to_gfm, html_table_to_grid_gfm

    html = dryrun.emission_html(truth_row, "header_only")
    legacy = html_table_to_gfm(html)
    return {"legacy": legacy, "grid": html_table_to_grid_gfm(html) or legacy}


def c3_checks(
    truth: dict[tuple[str, int], dict[str, Any]],
    rows: list[dict[str, Any]],
    run: dict[str, Any],
    params: dict[str, float],
    active: tuple[str, ...],
) -> dict[str, Any]:
    """C3 ON THE PAGES THIS RUN READ. The instrument is tested apart from the switch, so the check does not depend on
    what the real reading says:
    (1) KNOWN-GOOD: every read page (gated, collateral, clean) given its ORACLE pair must read PASS — and so must the
        HEADER-REPAIR base: the same, with the header-repair pair on the read gated pages that have a spanned header;
    (2) KNOWN-WORSE: the oracle outputs with the grid text synthesized worse on ``c3_fail_dose`` of the target pages
        must read FAIL — the three plant kinds on the read GATED pages; the row-shift plant on the read CONTROL
        pages; the header-shift plant on the read HEADER-ONLY pages; and, on the header-repair base, the header-shift
        plant on the gated pages changed in the header alone. Every term (d) set has a synthesized known-worse the
        kit runs (review r2 N1; EVAL.32), and each of the three must break ITS OWN term and no other;
    (3) KNOWN-WORSE ON THIS RUN'S OWN OUTPUTS: the run's grid texts synthesized worse the same ways — on the acted
        pages, on the control pages, on the header-only pages, and on the gated pages the run changed in the header
        alone — must NOT read PASS;
    (4) report-only: the dose response at the lower doses, on both bases.
    A term (d) plant is CHECKED only where the dose can reach the set's breaking count (``d_trip``); where the set
    is too small for that the line is printed report-only and says so. The registered kinds are always in play:
    under ``collateral_min_n`` pages the verdict is NO READING before any plant."""
    by_id = {t["page_id"]: k for k, t in truth.items()}

    def keys(pred: Any, base: list[dict[str, Any]] = rows) -> list[tuple[str, int]]:
        return [by_id[r["page_id"]] for r in base if r["status"] == "read" and pred(r)]

    def scanned(r: dict[str, Any], klass: str) -> bool:
        return r["klass"] == klass and r["tier"] in SCANNED_TIERS

    def changed_in_header(r: dict[str, Any]) -> bool:
        return scanned(r, "body") and r["acted_header"] and r["scored"]

    def rescore(
        base_rows: list[dict[str, Any]],
        arms: dict[tuple[str, int], dict[str, str]],
        only: list[tuple[str, int]],
    ) -> list[dict[str, Any]]:
        want = set(only)
        out = []
        for r in base_rows:
            k = by_id[r["page_id"]]
            if k in want and k in arms:
                out.append({**r, **_reading(truth[k]["truth"], arms[k])})
            else:
                out.append(r)
        return out

    read = keys(lambda r: True)
    oracle = {k: oracle_arms(truth[k]) for k in read}
    oracle_rows = rescore(rows, oracle, read)
    # the header-repair base: the oracle pair everywhere, the header-repair pair on the gated pages with a spanned
    # header (the only gated pages the switch can change in the header alone)
    spanned = [
        k for k in keys(lambda r: scanned(r, "body")) if truth[k]["truth"].get("shape") == "both"
    ]
    repair = {**oracle, **{k: header_repair_arms(truth[k]) for k in spanned}}
    repair_rows = rescore(oracle_rows, repair, spanned)
    v_oracle = decide(oracle_rows, params, active_languages=active)
    v_repair = decide(repair_rows, params, active_languages=active)
    result: dict[str, Any] = {
        "oracle": v_oracle["verdict"],
        "oracle_cause": v_oracle["cause"],
        "oracle_counts": v_oracle["counts"],
        "repair": v_repair["verdict"],
        "repair_counts": v_repair["counts"],
        "doses": [],
    }
    ok = v_oracle["verdict"] == "PASS" and v_repair["verdict"] == "PASS"
    dose_hi = params["c3_fail_dose"]
    # (base name, its arms, its rows, the target set, the plant kinds, the target pages)
    plans: list[tuple[str, Any, list[dict[str, Any]], str, tuple[str, ...], list[Any]]] = [
        ("oracle", oracle, oracle_rows, "gated", PLANT_KINDS, keys(lambda r: scanned(r, "body"))),
        (
            "oracle",
            oracle,
            oracle_rows,
            "control",
            ("rotate",),
            keys(lambda r: scanned(r, "control")),
        ),
        (
            "oracle",
            oracle,
            oracle_rows,
            "header",
            (HEADER_PLANT,),
            keys(lambda r: scanned(r, "header")),
        ),
        (
            "oracle",
            repair,
            repair_rows,
            "gated_header",
            (HEADER_PLANT,),
            keys(changed_in_header, repair_rows),
        ),
        (
            "real",
            run["arms"],
            rows,
            "gated",
            PLANT_KINDS,
            keys(lambda r: scanned(r, "body") and r["acted"] and r["scored"]),
        ),
        (
            "real",
            run["arms"],
            rows,
            "control",
            ("rotate",),
            keys(lambda r: scanned(r, "control") and r["scored"]),
        ),
        (
            "real",
            run["arms"],
            rows,
            "header",
            (HEADER_PLANT,),
            keys(lambda r: scanned(r, "header") and r["scored"]),
        ),
        ("real", run["arms"], rows, "gated_header", (HEADER_PLANT,), keys(changed_in_header)),
    ]
    for base_name, base, base_rows, where, kinds, targets in plans:
        checked = where == "gated" or math.ceil(dose_hi * len(targets)) >= d_trip(
            where, len(targets), params
        )
        for kind in kinds:
            for dose in sorted({*DOSES, dose_hi}):
                planted, hit = plant(truth, base, targets, dose, kind)
                v = decide(rescore(base_rows, planted, targets), params, active_languages=active)
                vc = v["counts"]
                broken = sorted(k for k, held in v["terms"].items() if not held)
                result["doses"].append(
                    {
                        "base": base_name,
                        "where": where,
                        "kind": kind,
                        "dose": dose,
                        "checked": checked,
                        "pages_planted": hit,
                        "verdict": v["verdict"],
                        "cause": v["cause"],
                        "broken": broken,
                        "worse": vc["worse"],
                        "better": vc["better"],
                        "wrong_fill": vc["wrong_fill"],
                        "scored": vc["scored"],
                        **{k: vc[k] for k in D_SETS},
                        **{f"{k}_harmed": vc[f"{k}_harmed"] for k in D_SETS},
                    }
                )
                if not checked or dose != dose_hi:
                    continue
                if base_name == "oracle":
                    # the instrument: FAIL, and for a term (d) set on its own term alone
                    if v["verdict"] != "FAIL" or (where != "gated" and broken != [f"d_{where}"]):
                        ok = False
                elif v["verdict"] == "PASS":
                    ok = False
    result["ok"] = ok
    return result


# ------------------------------------------------------------------------------------------------- the report


def _share(k: int, n: int) -> str:
    return f"{k} of {n}" + (f" ({k / n:.3f})" if n else "")


def upper_bound(k: int, n: int, conf: float = 0.95) -> float:
    """The exact one-sided (Clopper-Pearson) upper bound on a share seen as k of n: the largest true share under which
    k or fewer of n still has probability 1 - conf. What a reading of n pages can and cannot rule out (review r1 m3)."""
    if n <= 0 or k >= n:
        return 1.0
    lo, hi = k / n, 1.0
    for _ in range(50):
        mid = (lo + hi) / 2
        cdf = sum(math.comb(n, i) * mid**i * (1 - mid) ** (n - i) for i in range(k + 1))
        lo, hi = (mid, hi) if cdf > 1 - conf else (lo, mid)
    return round(hi, 3)


def _median(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0.0


def anchor_lines(tag: str, rows: list[dict[str, Any]]) -> list[str]:
    """How much of the printed table the scorer could join, by tier and by language (review r1 m9: a digit-only row
    key joins exactly or not at all, and the loss falls on some languages first). Read pages given."""
    out = []
    for dim in ("tier", "lang"):
        cells = {}
        for name in sorted({r[dim] for r in rows}):
            sub = [r for r in rows if r[dim] == name]
            cells[name] = {
                "read": len(sub),
                "median_anchored": _median([r["anchored_share"] for r in sub]),
                "all_rows_anchored": sum(1 for r in sub if r["anchored_share"] >= 1),
                "key_and_label_columns_mapped": sum(1 for r in sub if r["mapped"]),
            }
        out.append(f"{tag} ANCHORED by {dim} " + json.dumps(cells, sort_keys=True))
    return out


def report_lines(
    rows: list[dict[str, Any]],
    d: dict[str, Any],
    c3: dict[str, Any] | None,
    params: dict[str, float],
) -> list[str]:
    """The counts-only report. Every figure carries its denominator; nothing here is page text."""
    c = d["counts"]
    out = [
        f"L17SYN VERDICT {d['verdict']}" + (f" ({d['cause']})" if d["cause"] else ""),
        "L17SYN PARAMS " + json.dumps(params, sort_keys=True),
        f"L17SYN GATED merged-row pages on the scanned tiers {c['gated']}; read on the dots route {_share(c['read'], c['gated'])}",
        f"L17SYN REACH the switch changed BODY rows on {_share(c['acted'], c['read'])} read gated pages; scored {_share(c['scored'], c['acted'])}",
        f"L17SYN HEADER-CHANGED the switch changed header rows only on {c['gated_header']} read, scored gated "
        f"pages: in no body term, floor, reach or stratum and in no other set's share; read as a set of their own in "
        f"term (d), {c['gated_header_harmed']} of them harmed. Changed in the header alone and UNSCORED (the "
        f"switch-off text cannot be read: in no term, report-only): {c.get('gated_header_unscored', 0)}",
        f"L17SYN COLLATERAL registered pages read and scored: control {c['control']}, header-only {c['header']} "
        f"(minimum {int(params['collateral_min_n'])} each; under it NO READING, N6)",
    ]
    if d["terms"] and c["gated_header"]:
        m = c["scored"] + c["gated_header"]
        out.append(
            "L17SYN HEADER-ONLY NOT THE RULE (review r1 M1; shown so the size of the correction is on the page): with "
            f"those pages counted as acted the wrong-fill share would read {_share(c['wrong_fill'], m)} and the "
            f"worse share {_share(c['worse'], m)}"
        )
    if d["terms"]:
        n = c["scored"]
        out += [
            f"L17SYN TERM (a) WORSE THAN THE SWITCH-OFF PAGE (more false assertions, then more gaps; NOT the wrong-fill guard) grid worse {_share(c['worse'], n)} bar <= {params['harm_max_share']}: {'holds' if d['terms']['a_harm'] else 'BREAKS'}",
            f"L17SYN TERM (b) BENEFIT grid better {_share(c['better'], n)} bar >= {params['benefit_min_share']}: {'holds' if d['terms']['b_benefit'] else 'BREAKS'}",
            f"L17SYN TERM (c) WRONG FILL {_share(c['wrong_fill'], n)} bar <= {params['wrong_fill_max_share']}: {'holds' if d['terms']['c_wrong_fill'] else 'BREAKS'}",
            *(
                f"L17SYN TERM (d) {D_NAMES[k]}: harmed (grid worse, or a wrong fill) "
                f"{_share(c[f'{k}_harmed'], c[k])} read, scored pages; bar <= {d_bar(k, params)}, "
                f"breaks at {d_trip(k, c[k], params)} pages: {'holds' if d['terms'][f'd_{k}'] else 'BREAKS'}"
                + (
                    f" — UNDER THIS SET'S MINIMUM of {header_changed_min_n(params)} pages: it breaks at "
                    f"{int(params['collateral_min_trip'])} harmed pages whatever the share, and a hold here is NOT A "
                    "FINDING about header changes"
                    if k == "gated_header"
                    and 0 < c[k] < header_changed_min_n(params)
                    and d["terms"][f"d_{k}"]
                    else ""
                )
                for k in D_SETS
            ),
            f"L17SYN TERM (e) STRATA failing {d.get('strata_failing') or 'none'}; NOT READ ALONE (an active language "
            f"or tier under {int(params['stratum_min_n'])} acted pages) {d.get('strata_unread') or 'none'}: "
            f"{'holds' if d['terms']['e_strata'] else 'BREAKS'}",
            f"L17SYN RESOLUTION at {n} acted, scored pages the exact one-sided 95% upper bound on the true share is: "
            f"worse {upper_bound(c['worse'], n)}, wrong fill {upper_bound(c['wrong_fill'], n)}, not better "
            f"{upper_bound(n - c['better'], n)}; harmed, per term (d) set: "
            + ", ".join(
                f"{k} {upper_bound(c[f'{k}_harmed'], c[k])} at {c[k]} pages" for k in D_SETS if c[k]
            ),
        ]
        broke = [k for k, v in d["terms"].items() if not v]
        if broke:
            only_heavy = broke == ["e_strata"] and d.get("strata_failing") == ["tier:heavy"]
            out.append(
                f"L17SYN FAIL breaking terms {broke}; carried by the heavy tier alone (pages beyond anything the "
                f"corpus holds): {only_heavy}"
            )
    status = Counter(r["status"] for r in rows)
    out.append("L17SYN STATUS " + json.dumps(dict(sorted(status.items())), sort_keys=True))
    read = [r for r in rows if r["status"] == "read"]
    gated_read = [r for r in read if r["klass"] == "body" and r["tier"] in SCANNED_TIERS]
    out += anchor_lines("L17SYN", gated_read)
    inert = [r for r in gated_read if not r["acted"]]
    out.append(
        "L17SYN INERT read gated pages the switch did not change in the body "
        + _share(len(inert), len(gated_read))
        + "; by the reader's emitted row spans "
        + json.dumps(dict(sorted(Counter(r["span_extent"] for r in inert).items())), sort_keys=True)
        + f"; legacy already wrong (E > 0) on {sum(1 for r in inert if r['scored'] and r['E']['legacy'] > 0)} of them"
    )
    for dim in ("tier", "lang", "shape"):
        cells: dict[str, Counter[str]] = {}
        for r in gated_read:
            cc = cells.setdefault(r[dim], Counter())
            cc["read"] += 1
            if r["acted"]:
                cc["acted"] += 1
                if r["scored"]:
                    cc[r["grid"]] += 1
                    cc["wrong_fill"] += r["wrong_fill"]
                else:
                    cc["unscored"] += 1
        for name in sorted(cells):
            out.append(
                f"L17SYN BY {dim} {name}: "
                + json.dumps(dict(sorted(cells[name].items())), sort_keys=True)
            )
    worse = [r for r in gated_read if r["acted"] and r["scored"] and r["grid"] == "worse"]
    out.append(
        "L17SYN ATTRIBUTION (report-only) grid-worse pages by the reader's emitted row spans "
        + json.dumps(dict(sorted(Counter(r["span_extent"] for r in worse).items())), sort_keys=True)
    )
    bridge: dict[str, Counter[str]] = {}
    for r in gated_read:
        if r["acted"] and r["scored"]:
            bridge.setdefault(r["span_extent"], Counter())[r["grid"]] += 1
    out.append(
        "L17SYN BRIDGE (report-only; what the real-scan span labels measure) paired class by emitted span extent "
        + json.dumps(
            {k: dict(sorted(v.items())) for k, v in sorted(bridge.items())}, sort_keys=True
        )
    )
    for name, pick in (
        ("collateral header-only", lambda r: r["klass"] == "header" and r["tier"] in SCANNED_TIERS),
        ("collateral control", lambda r: r["klass"] == "control" and r["tier"] in SCANNED_TIERS),
        ("clean merged-row (report-only)", lambda r: r["klass"] == "body" and r["tier"] == "clean"),
        ("clean control (report-only)", lambda r: r["klass"] == "control" and r["tier"] == "clean"),
    ):
        sub = [r for r in read if pick(r)]
        cc = Counter()
        for r in sub:
            cc["read"] += 1
            cc["acted_body"] += r["acted"]
            cc["acted_header_only"] += r["acted_header"]
            if r["acted_any"] and r["scored"]:
                cc[r["grid"]] += 1
                cc["wrong_fill"] += r["wrong_fill"]
        out.append(f"L17SYN SET {name}: " + json.dumps(dict(sorted(cc.items())), sort_keys=True))
    ho = Counter()
    for r in gated_read:
        if r["acted_header"]:
            ho["pages"] += 1
            ho[r["grid"] if r["scored"] else "unscored"] += 1
    out.append(
        "L17SYN SET gated pages changed in header rows only (their own set of term d, in no body term): "
        + json.dumps(dict(sorted(ho.items())), sort_keys=True)
    )
    comp: dict[str, Counter[str]] = {a: Counter() for a in ARMS}
    for r in gated_read:
        if r["acted"] and r["scored"]:
            for a in ARMS:
                if a in r["components"]:
                    comp[a].update(r["components"][a])
    for a in ARMS:
        out.append(
            f"L17SYN COMPONENTS acted gated pages, arm {a}: "
            + json.dumps(dict(sorted(comp[a].items())), sort_keys=True)
        )
    acted_scored = [r for r in gated_read if r["acted"] and r["scored"]]
    out.append(
        "L17SYN NON-TARGET (in neither arm's error count) on the acted, scored gated pages: garbled cells (text that "
        f"matches nothing printed: a misread) {sum(r['garbled'] for r in acted_scored)}, cells under a header the "
        f"scorer could not map {sum(r['unmapped'] for r in acted_scored)}, pages with a printed row not anchored "
        f"{sum(1 for r in acted_scored if r['anchored_share'] < 1)} of {len(acted_scored)}, pages written as more "
        f"than one table {sum(1 for r in acted_scored if r['tables'] > 1)}"
    )
    out.append(
        "L17SYN ARM ASYMMETRY (report-only; review r2 n5) acted, scored gated pages where the switch-on text lacks the "
        "key or a label column the switch-off text has, or anchors fewer rows: "
        f"{sum(1 for r in acted_scored if r['grid_reads_less'])} of {len(acted_scored)}"
    )
    al = Counter(r["align"] for r in gated_read if r["acted"] and r["scored"] and r.get("align"))
    out.append(
        "L17SYN ALIGN ARM (report-only; the switch without the label fill) vs legacy "
        + json.dumps(dict(sorted(al.items())), sort_keys=True)
    )
    if c3 is not None:
        out.append(
            "L17SYN C3 KNOWN-GOOD oracle outputs on every page this run read: verdict "
            + c3["oracle"]
            + (f" ({c3['oracle_cause']})" if c3["oracle_cause"] else "")
            + f"; the same with the header-repair pair on the read gated pages that have a spanned header "
            f"({c3['repair_counts']['gated_header']} then changed in the header alone, "
            f"{c3['repair_counts']['gated_header_harmed']} harmed): verdict {c3['repair']}"
        )
        for x in c3["doses"]:
            tag = (
                "KNOWN-WORSE oracle outputs synthesized worse"
                if x["base"] == "oracle"
                else "this run's own grid outputs synthesized worse"
            )
            if x["dose"] != params["c3_fail_dose"] or not x["checked"]:
                tag = "report-only: " + tag
            if x["where"] == "gated":
                out.append(
                    f"L17SYN C3 {tag}, {x['kind']} dose {x['dose']}: pages planted {x['pages_planted']}, worse "
                    f"{x['worse']}, better {x['better']}, wrong fill {x['wrong_fill']} of {x['scored']}: verdict "
                    f"{x['verdict']}"
                )
            else:
                k = x["where"]
                out.append(
                    f"L17SYN C3 {tag} ON {D_NAMES[k]}, {x['kind']} dose {x['dose']}: pages planted "
                    f"{x['pages_planted']}, harmed {x[f'{k}_harmed']} of {x[k]}: verdict {x['verdict']}"
                    + (f" ({x['cause']})" if x["cause"] else f", terms broken {x['broken']}")
                    + (
                        ""
                        if x["checked"]
                        else " — too few such pages for this dose to break the term: not a check"
                    )
                )
        out.append(f"L17SYN C3 checks hold: {c3['ok']}")
    return out


# ------------------------------------------------------------------------------------------------- the canary


def canary(rows: list[dict[str, Any]], label: str = "") -> tuple[bool, list[str]]:
    """THE CONTENT CANARY (the first pages, before the main capture spends): the pages must have reached the route under
    test and the reader must have written a table the scorer can anchor — else the main capture is not started. How
    many clean merged-row pages carry an emitted row span is PRINTED, not a stop: at the lowest reach the design can
    read (0.08) a dozen pages show none about one time in three; the rule's futility stop after pack A is the gate
    for a reader that emits no row span at all. ``label`` names a later look over more pages (the first block of the
    main list: every scanned tier and page kind, review r1 m4) in every line it prints."""
    tag = "L17SYN CANARY" + (f" [{label}]" if label else "")
    got = [r for r in rows if r["status"] != "unread:not_captured"]
    read = [r for r in got if r["status"] == "read"]
    clean_mb = [r for r in read if r["klass"] == "body" and r["tier"] == "clean"]
    anchored = sorted(r["anchored_share"] for r in read)
    med = anchored[len(anchored) // 2] if anchored else 0.0
    checks = {
        "pages_captured": len(got) >= 8,
        "dots_route_share>=0.8": bool(got) and len(read) >= 0.8 * len(got),
        "table_written_share>=0.8": bool(read)
        and sum(1 for r in read if r["tables"] >= 1) >= 0.8 * len(read),
        "median_rows_anchored>=0.8": med >= 0.8,
        "key_and_label_columns_mapped_share>=0.8": bool(read)
        and sum(1 for r in read if r["mapped"]) >= 0.8 * len(read),
    }
    lines = [
        f"{tag} pages captured {len(got)}, read on the dots route {len(read)}, median anchored share {med}",
        f"{tag} status "
        + json.dumps(dict(sorted(Counter(r["status"] for r in got).items())), sort_keys=True),
        f"{tag} clean merged-row pages by emitted span "
        + json.dumps(
            dict(sorted(Counter(r["span_extent"] for r in clean_mb).items())), sort_keys=True
        ),
        f"{tag} switch changed body rows on "
        + _share(sum(1 for r in read if r["acted"]), len(read))
        + f"; header rows only on {sum(1 for r in read if r['acted_header'])}",
        *(
            f"{tag} status by {dim} "
            + json.dumps(
                {
                    t: dict(sorted(Counter(r["status"] for r in got if r[dim] == t).items()))
                    for t in sorted({r[dim] for r in got})
                },
                sort_keys=True,
            )
            for dim in ("tier", "klass")
        ),
        *anchor_lines(tag, read),
    ]
    for k, v in checks.items():
        lines.append(f"{tag} CHECK {k}: {'ok' if v else 'STOP'}")
    ok = all(checks.values())
    lines.append(f"{tag} " + ("GO" if ok else "STOP: do not start the main capture"))
    return ok, lines


# ------------------------------------------------------------------------------------------------- the simulation


def plan_cells(packs: tuple[str, ...], seed: int = pack_mod.DEFAULT_SEED) -> dict[str, Any]:
    """The registered packs' gated cells (language x tier counts), how many of each cell's pages carry header row
    spans as well (the ``both`` shape: the only gated pages a header repair can act on) and the collateral pages BY
    KIND (review r2 N1: term (d) reads each kind against the bar)."""
    cells: Counter[tuple[str, str]] = Counter()
    both: Counter[tuple[str, str]] = Counter()
    kinds: Counter[str] = Counter()
    for p in packs:
        for s in pack_mod.slots(p, seed):
            if s["kind"] == "body":
                cells[(s["lang"], s["tier"])] += 1
                both[(s["lang"], s["tier"])] += s["shape"] == "both"
            elif s["kind"] in COLLATERAL_KINDS:
                kinds[s["kind"]] += 1
    return {"cells": dict(cells), "both": dict(both), **{k: kinds[k] for k in COLLATERAL_KINDS}}


def simulate(
    params: dict[str, float],
    scenario: dict[str, Any],
    *,
    active: tuple[str, ...],
    trials: int = 5000,
    seed: int = SIM_SEED,
) -> dict[str, Any]:
    """P(verdict) of the WHOLE rule under a scenario — pack A, the count-keyed futility stop, then ONE reading over
    both packs. Scenario: ``route_loss``, ``reach`` (the share of read gated pages the switch acts on IN THE BODY),
    ``unscored``, ``better``, ``worse`` (shares of the acted, scored pages; the rest are ``same``), ``wrong_fill``;
    per registered collateral kind ``<kind>_acted`` (the share of its read pages the switch changes) and
    ``<kind>_harmed`` (the share of those that are harmed); ``header_repair`` (the share of the gated pages with header
    row spans, not acted in the body, whose header the switch changes: a term (d) set of their own) and
    ``header_repair_harmed`` (the share of those that are harmed); and optional per-language overrides
    ``{"lang": {"fa": {"worse": 0.4, "better": 0.5}}}``."""
    import hashlib

    import numpy as np

    digest = hashlib.sha256(f"{seed}:{json.dumps(scenario, sort_keys=True)}".encode()).hexdigest()
    rng = np.random.default_rng(int(digest[:16], 16))
    stage_a, stage_ab = plan_cells(("A",)), plan_cells(("A", "B"))
    tally: Counter[str] = Counter()
    h = float(scenario.get("header_repair", 0.0))
    keys = ("gated", "read", "acted", "scored", "better", "worse", "wrong_fill", "gated_header")

    def binom(n: int, p: float) -> int:
        return int(rng.binomial(n, min(1.0, max(0.0, p)))) if n > 0 else 0

    def draw(
        plan: dict[str, Any], prior: dict[tuple[str, str], dict[str, int]] | None
    ) -> tuple[dict[str, Any], Any]:
        c: dict[str, Any] = {**dict.fromkeys(keys, 0), "strata": {}}
        kept: dict[tuple[str, str], dict[str, int]] = {}
        for (lang, tier), n in sorted(plan["cells"].items()):
            done = (prior or {}).get((lang, tier))
            n_new = n - (done["gated"] if done else 0)
            both_new = plan["both"].get((lang, tier), 0) - (done["both"] if done else 0)
            o = (scenario.get("lang") or {}).get(lang, {})
            read = binom(n_new, 1 - scenario["route_loss"])
            acted = binom(read, scenario["reach"])
            scored = binom(acted, 1 - scenario["unscored"])
            worse = binom(scored, o.get("worse", scenario["worse"]))
            better = binom(
                scored - worse,
                min(
                    1.0,
                    o.get("better", scenario["better"])
                    / max(1e-9, 1 - o.get("worse", scenario["worse"])),
                ),
            )
            wf = binom(scored, o.get("wrong_fill", scenario["wrong_fill"]))
            # header repairs: of the cell's read pages NOT acted in the body, those of the ``both`` shape, times h
            ho = binom(binom(read - acted, both_new / n_new if n_new else 0.0), h)
            cell = {
                "gated": n_new,
                "both": both_new,
                "read": read,
                "acted": acted,
                "scored": scored,
                "better": better,
                "worse": worse,
                "wrong_fill": wf,
                "gated_header": ho,
            }
            if done:
                cell = {k: cell[k] + done[k] for k in cell}
            kept[(lang, tier)] = cell
            for k in keys:
                c[k] += cell[k]
            for name in (f"lang:{lang}", f"tier:{tier}"):
                s = c["strata"].setdefault(name, {"n": 0, "worse": 0})
                s["n"] += cell["scored"]
                s["worse"] += cell["worse"]
        return c, kept

    def kinds(plan: dict[str, Any], prior: dict[str, int] | None) -> dict[str, int]:
        """The registered collateral pages of the plan not yet drawn, by kind: read, and harmed."""
        out: dict[str, int] = {}
        for k in COLLATERAL_KINDS:
            n_read = binom(
                plan[k] - (prior[f"{k}_planned"] if prior else 0), 1 - scenario["route_loss"]
            )
            bad = binom(binom(n_read, scenario[f"{k}_acted"]), scenario[f"{k}_harmed"])
            out[k] = n_read + (prior[k] if prior else 0)
            out[f"{k}_harmed"] = bad + (prior[f"{k}_harmed"] if prior else 0)
            out[f"{k}_planned"] = plan[k]
        return out

    def with_kinds(c: dict[str, Any], kd: dict[str, int]) -> dict[str, Any]:
        c.update({k: v for k, v in kd.items() if not k.endswith("_planned")})
        c["gated_header_harmed"] = binom(c["gated_header"], scenario["header_repair_harmed"])
        return c

    for _ in range(trials):
        c, kept = draw(stage_a, None)
        kd = kinds(stage_a, None)
        ext = sum(stage_ab["cells"].values()) - sum(stage_a["cells"].values())
        d = decide_counts(with_kinds(c, kd), params, active_languages=active, extension_gated=ext)
        if d["verdict"] == "EXTEND":
            c, _k = draw(stage_ab, kept)
            d = decide_counts(
                with_kinds(c, kinds(stage_ab, kd)),
                params,
                active_languages=active,
                extension_gated=0,
            )
            tally["extended"] += 1
        tally[d["verdict"]] += 1
        if d["verdict"] == "FAIL":
            for k, v in d["terms"].items():
                tally[f"breaks:{k}"] += not v
    out: dict[str, Any] = {
        k: round(tally[k] / trials, 4) for k in ("PASS", "FAIL", "NO READING", "extended")
    }
    # P(two INDEPENDENT runs read the same verdict; NO READING is a verdict of its own). A real re-run re-reads the
    # SAME pages, so its page outcomes are positively correlated with the first run's: this is the lower bound.
    out["same"] = round(sum((tally[k] / trials) ** 2 for k in ("PASS", "FAIL", "NO READING")), 4)
    out["breaks"] = {
        k.split(":", 1)[1]: round(v / trials, 4)
        for k, v in sorted(tally.items())
        if k.startswith("breaks:")
    }
    return out


GOOD = {
    "better": 0.9,
    "worse": 0.02,
    "wrong_fill": 0.02,
    "unscored": 0.03,
    # per registered collateral kind: the switch changes 3 pages in 10 and harms 2 in 100 of those (0.006 a page)
    "control_acted": 0.3,
    "control_harmed": 0.02,
    "header_acted": 0.3,
    "header_harmed": 0.02,
    # of the gated pages the switch changes in the header alone, 2 in 100 harmed
    "header_repair_harmed": 0.02,
}


def scenarios(params: dict[str, float]) -> tuple[tuple[str, str, dict[str, Any], str], ...]:
    """(name, the verdict a correct instrument gives, the rates that differ from GOOD, "design" | "resolution").
    A term (d) set is put at 3 x its bar (a DESIGN class) and at 2 x its bar (a RESOLUTION row: the registered page
    counts cannot separate that from the bar at 0.95 — the exact figures are ``termd_lines``' — so it is printed,
    counted apart, and put to the owner). The shares are computed from the params, never typed."""
    bar, hbar = params["collateral_max_share"], params["header_changed_max_share"]

    def kind_rows(kind: str) -> list[tuple[str, str, dict[str, Any], str]]:
        out = []
        for times, role in ((3, "design"), (2, "resolution")):
            share = round(times * bar, 4)
            for h in (0.0, 0.5, 0.8):
                out.append(
                    (
                        f"known-worse {kind.upper()} PAGES harmed on {share:g} of them ({times} x the bar)"
                        + (f" under HEADER REPAIRS (h {h})" if h else ""),
                        "FAIL",
                        # the switch changes half of the kind's pages and harms the stated share of all of them
                        {
                            f"{kind}_acted": 0.5,
                            f"{kind}_harmed": share / 0.5,
                            **({"header_repair": h} if h else {}),
                        },
                        role,
                    )
                )
        return out

    return (
        ("known-better", "PASS", {}, "design"),
        ("known-better with HEADER REPAIRS (h 0.5)", "PASS", {"header_repair": 0.5}, "design"),
        ("known-better with HEADER REPAIRS (h 0.8)", "PASS", {"header_repair": 0.8}, "design"),
        *(
            (
                f"known-better with HEADER REPAIRS (h {h}), NONE of them harmed (what every header fault tried "
                "through the production writers gave)",
                "PASS",
                {"header_repair": h, "header_repair_harmed": 0.0},
                "design",
            )
            for h in (0.5, 0.8)
        ),
        (
            "known-worse HARM (worse 0.15)",
            "FAIL",
            {"worse": 0.15, "better": 0.8, "wrong_fill": 0.1},
            "design",
        ),
        (
            "known-worse HARM (worse 0.25)",
            "FAIL",
            {"worse": 0.25, "better": 0.7, "wrong_fill": 0.2},
            "design",
        ),
        ("known-worse NO BENEFIT (better 0.5)", "FAIL", {"better": 0.5}, "design"),
        ("known-worse WRONG FILL (0.18, not worse by E)", "FAIL", {"wrong_fill": 0.18}, "design"),
        (
            "known-worse WRONG FILL (0.18) under HEADER REPAIRS (h 0.5)",
            "FAIL",
            {"wrong_fill": 0.18, "header_repair": 0.5},
            "design",
        ),
        (
            "known-worse NO BENEFIT (better 0.5) under HEADER REPAIRS (h 0.8)",
            "FAIL",
            {"better": 0.5, "header_repair": 0.8},
            "design",
        ),
        (
            "known-worse ONE LANGUAGE (fa worse 0.45)",
            "FAIL",
            {"lang": {"fa": {"worse": 0.45, "better": 0.5}}},
            "design",
        ),
        *kind_rows("control"),
        *kind_rows("header"),
        *(
            (
                f"known-worse HEADER-CHANGED GATED PAGES harmed on {round(times * hbar, 4):g} of them "
                f"({times} x the bar; h {h})",
                "FAIL",
                {"header_repair": h, "header_repair_harmed": round(times * hbar, 4)},
                role,
            )
            for times, role in ((3, "design"), (2, "resolution"))
            for h in (0.5, 0.8)
        ),
    )


#: the known-worse class the design is sized for (every class is printed, and the weakest row of all)
DESIGN_WORSE = ("known-worse HARM (worse 0.25)",)
REACHES = (0.08, 0.12, 0.2, 0.35, 0.6)
ROUTE_LOSSES = (0.03, 0.15)
ROLE_NAMES = {
    "design": "design rows",
    "resolution": "resolution rows (a term (d) set at 2 x its bar)",
    "under": "rows where the header-changed set is expected under its minimum count",
}


def simulation_report(
    params: dict[str, float], active: tuple[str, ...], trials: int = 5000
) -> list[str]:
    """Every scenario x reach x route loss through the whole rule. Per row: P(each verdict), P(correct) and P(WRONG)
    (a PASS on a known-worse row, a FAIL on a known-better row; NO READING is no verdict and is printed apart). The
    summary keeps three kinds of row apart: DESIGN rows, RESOLUTION rows (a term (d) set at 2 x its bar), and rows
    where the header-changed set is EXPECTED UNDER ITS MINIMUM COUNT (sorted by the expected count, never by which
    rows fail). The weakest row of all is over every row."""
    a, ab = plan_cells(("A",)), plan_cells(("A", "B"))
    both = sum(ab["both"].values())
    min_n = header_changed_min_n(params)
    out = [
        "L17SYN SIM the whole rule (decide_counts): pack A, the futility stop, then ONE reading over both packs; "
        f"trials {trials} per row; seed {SIM_SEED}; params " + json.dumps(params, sort_keys=True),
        f"L17SYN SIM plan gated pages A {sum(a['cells'].values())}, A+B {sum(ab['cells'].values())} "
        f"(with header row spans as well: {both}); control pages A {a['control']}, "
        f"A+B {ab['control']}; header-only pages A {a['header']}, A+B {ab['header']}; the header-changed set's "
        f"minimum count {min_n}",
        "L17SYN SIM base rates " + json.dumps(GOOD, sort_keys=True),
    ]
    correct: dict[str, float] = {}
    wrong: dict[str, float] = {}
    unread: dict[str, float] = {}
    same: dict[str, float] = {}
    weakest: tuple[float, str] = (1.0, "")
    under: Counter[str] = Counter()
    total: Counter[str] = Counter()
    for route in ROUTE_LOSSES:
        for reach in REACHES:
            for name, want, over, role0 in scenarios(params):
                sc = {**GOOD, **over, "reach": reach, "route_loss": route}
                role = role0
                expected = both * (1 - route) * (1 - reach) * sc.get("header_repair", 0.0)
                if "header_repair_harmed" in over and want == "FAIL" and expected < min_n:
                    role = "under"
                r = simulate(params, sc, active=active, trials=trials)
                bad = r["FAIL"] if want == "PASS" else r["PASS"]
                where = f"at reach >= {REACHES[1]}" if reach >= REACHES[1] else f"at reach {reach}"
                group = (
                    "known-better "
                    if want == "PASS"
                    else "known-worse (every DESIGN class) "
                    if role == "design"
                    else "known-worse RESOLUTION rows (a term (d) set at 2 x its bar) "
                    if role == "resolution"
                    else "known-worse rows with the HEADER-CHANGED SET EXPECTED UNDER ITS MINIMUM COUNT "
                )
                tags = [group + where]
                if name in DESIGN_WORSE:
                    tags.append(f"{name} {where}")
                if want == "PASS":
                    tags.append(
                        (
                            "known-better WITH header repairs "
                            if "header_repair" in over
                            else "known-better WITHOUT header repairs "
                        )
                        + ("(none harmed) " if over.get("header_repair_harmed") == 0.0 else "")
                        + where
                    )
                for tag in tags:
                    correct[tag] = min(correct.get(tag, 1.0), r[want])
                    wrong[tag] = max(wrong.get(tag, 0.0), bad)
                    unread[tag] = max(unread.get(tag, 0.0), r["NO READING"])
                    same[tag] = min(same.get(tag, 1.0), r["same"])
                total[role] += 1
                under[role] += r["same"] < 0.95
                under[f"correct:{role}"] += r[want] < 0.95
                weakest = min(weakest, (r["same"], f"{name}, reach {reach}, route loss {route}"))
                out.append(
                    f"L17SYN SIM route loss {route} reach {reach} {name}: P(PASS) {r['PASS']} P(FAIL) {r['FAIL']} "
                    f"P(NO READING) {r['NO READING']} extended {r['extended']} -> P({want}) {r[want]} "
                    f"P(wrong verdict) {bad} P(same verdict twice) {r['same']}"
                    + (
                        f"; of all runs, FAIL with the term broken {json.dumps(r['breaks'], sort_keys=True)}"
                        if want == "PASS"
                        else ""
                    )
                    + (
                        f"; header-changed pages expected {expected:.0f}, under the minimum {min_n}"
                        if role == "under"
                        else ""
                    )
                )
    for tag in sorted(correct):
        out.append(
            f"L17SYN SIM WORST ROW {tag}: P(correct verdict) {correct[tag]}, P(wrong verdict) {wrong[tag]}, "
            f"P(NO READING) {unread[tag]}, P(same verdict twice) {same[tag]}"
        )
    n_all = sum(total.values())
    out.append(
        f"L17SYN SIM WEAKEST ROW OF ALL {n_all} ({weakest[1]}): P(same verdict twice) {weakest[0]}; rows with "
        "P(same verdict twice) under 0.95 / with P(correct verdict) under 0.95, of all: "
        + "; ".join(
            f"{ROLE_NAMES[k]} {under[k]} / {under[f'correct:{k}']} of {total[k]}"
            for k in ROLE_NAMES
        )
    )
    return out


# ------------------------------------------------------------------------------------------------- CLI


def active_languages() -> tuple[str, ...]:
    return tuple(pack_mod.active_languages())


def _pmf(n: int, p: float) -> list[float]:
    return [math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(n + 1)]


def _p_at_least(k: int, *draws: tuple[int, float]) -> float:
    """P(the sum of independent binomial draws (n, p) is at least k) — exact."""
    pmf = [1.0]
    for n, p in draws:
        if n <= 0:
            continue
        nxt = [0.0] * (len(pmf) + n)
        for i, a in enumerate(pmf):
            for j, b in enumerate(_pmf(n, p)):
                nxt[i + j] += a * b
        pmf = nxt
    return max(0.0, min(1.0, sum(pmf[k:]))) if k < len(pmf) else 0.0


def termd_lines(params: dict[str, float]) -> list[str]:
    """TERM (d) BOTH WAYS, per page set, by exact binomial (D-1030 addendum, point 1): how many pages a set has, how
    many harmed pages break its term, the false-FAIL chance of a known-better reader and the wrong-hold chance at 2 x
    and 3 x the bar; the header-changed set at the params file's bar (the owner's, R-145-52) AND at the bar term (a)
    applies to changed pages (equal to it since R-145-52, O11 (ii)); and the two aggregations NOT taken, at their worst over the count range. Term (d)
    alone: the whole-rule figures are ``simulate``'s."""
    plan = plan_cells(REGISTERED_PACKS)
    bar = params["collateral_max_share"]
    lo = GOOD["control_acted"] * GOOD["control_harmed"]
    hg = GOOD["header_repair_harmed"]
    both = sum(plan["both"].values())
    trip_min = int(params["collateral_min_trip"])
    out = [
        "L17SYN TERMD term (d) alone, exact binomial; params "
        + json.dumps(
            {k: params[k] for k in PARAM_KEYS if k.startswith(("collateral_", "header_changed_"))},
            sort_keys=True,
        )
        + f"; a set of n pages breaks at max(floor(bar x n) + 1, {trip_min}) harmed pages (harmed = the switch-on "
        "text reads worse, or carries a wrong fill)",
        f"L17SYN TERMD registered pages: control {plan['control']}, header-only {plan['header']}. A registered kind "
        f"read on fewer than {int(params['collateral_min_n'])} pages is NO READING (N6): under that count its bar "
        f"alone would break on fewer than {trip_min} pages. From {int(params['collateral_min_n'])} pages up it breaks "
        f"on {d_trip('control', int(params['collateral_min_n']), params)} or more",
        f"L17SYN TERMD gated pages with a spanned header (the only ones the switch can change in the header alone): "
        f"{both}. That set's count is the READER's, not the pack's: its minimum is "
        f"{header_changed_min_n(params)} pages (the first count where the bar, not the {trip_min}-page floor, sets "
        f"the breaking count); under it the term still breaks at {trip_min} harmed pages and a hold is not a finding",
    ]

    def line(
        tag: str, k: str, n: int, rates: tuple[tuple[str, float], ...], p: dict[str, float]
    ) -> str:
        trip = d_trip(k, n, p)
        cells = "; ".join(f"{name} {_p_at_least(trip, (n, x)):.3f}" for name, x in rates)
        return (
            f"L17SYN TERMD {tag}: {n} pages read, breaks at {trip} harmed pages; P(the term BREAKS) when the "
            f"share of its pages harmed is — {cells}"
        )

    for k in COLLATERAL_KINDS:
        for loss in (*ROUTE_LOSSES, params["route_loss_max_share"]):
            out.append(
                line(
                    f"{k} pages, route loss {loss}",
                    k,
                    round(plan[k] * (1 - loss)),
                    (
                        (f"{lo:.3f} (the simulation's known-better: a false FAIL)", lo),
                        ("0.02 (a known-better three times as careless: a false FAIL)", 0.02),
                        (f"{2 * bar:g} (2 x the bar: a right FAIL)", 2 * bar),
                        (f"{3 * bar:g} (3 x the bar: a right FAIL)", 3 * bar),
                    ),
                    params,
                )
            )
    counts = (3, 10, 20, 30, 40, 59, 60, 79, 99, 139, 170)
    for tag, hbar in (
        ("at the params file's bar (R-145-52)", params["header_changed_max_share"]),
        (
            "at the bar term (a) applies to changed pages (the bar O11 (ii) took, R-145-52)",
            params["harm_max_share"],
        ),
    ):
        alt = {**params, "header_changed_max_share": hbar}
        out.append(
            f"L17SYN TERMD header-changed gated pages {tag}: bar {hbar}, minimum count {header_changed_min_n(alt)}"
        )
        for n in counts:
            out.append(
                line(
                    f"header-changed gated pages, bar {hbar}",
                    "gated_header",
                    n,
                    (
                        (
                            "0 (what every header fault tried through the production writers gave)",
                            0.0,
                        ),
                        (f"{hg:g} (the simulation's known-better: a false FAIL)", hg),
                        (f"{2 * hbar:g} (2 x the bar: a right FAIL)", 2 * hbar),
                        (f"{3 * hbar:g} (3 x the bar: a right FAIL)", 3 * hbar),
                        ("1 (every changed header damaged: a right FAIL)", 1.0),
                    ),
                    alt,
                )
            )
        worst = max(
            (_p_at_least(d_trip("gated_header", n, alt), (n, hg)), n) for n in range(1, both + 1)
        )
        out.append(
            f"L17SYN TERMD header-changed gated pages, bar {hbar}: the WORST false FAIL of a known-better reader "
            f"({hg:g} of them harmed) over 1..{both} pages is {worst[0]:.3f}, at {worst[1]} pages"
        )
    # the two aggregations NOT taken, for the record (review r2 N1; revision 2's own side run)
    n_c, n_h = round(plan["control"] * 0.97), round(plan["header"] * 0.97)
    for h in (0.0, 0.5, 0.8):
        n_g = round(both * 0.97 * 0.92 * h)
        pooled_n = n_c + n_h + n_g
        hold = [
            1 - _p_at_least(math.floor(bar * pooled_n) + 1, (n_c, p), (n_h, lo), (n_g, 0.0))
            for p in (2 * bar, 3 * bar)
        ]
        kind = [
            1 - _p_at_least(d_trip("control", n_c, params), (n_c, p)) for p in (2 * bar, 3 * bar)
        ]
        out.append(
            f"L17SYN TERMD NOT TAKEN, h {h} ({n_g} clean header-changed gated pages): ONE POOLED SHARE (revision 2) "
            f"holds with control pages harmed at {2 * bar:g} / {3 * bar:g} in {hold[0]:.3f} / {hold[1]:.3f} of runs; "
            f"per set (the rule) in {kind[0]:.3f} / {kind[1]:.3f}, whatever h"
        )
    reg = 1 - (1 - _p_at_least(d_trip("control", n_c, params), (n_c, lo))) * (
        1 - _p_at_least(d_trip("header", n_h, params), (n_h, lo))
    )
    num = max(
        (_p_at_least(math.floor(bar * (n_c + n_h)) + 1, (n_c + n_h, lo), (n, hg)), n)
        for n in range(both + 1)
    )
    ours = max(
        (1 - (1 - reg) * (1 - _p_at_least(d_trip("gated_header", n, params), (n, hg))), n)
        for n in range(both + 1)
    )
    out.append(
        "L17SYN TERMD NOT TAKEN: header-changed gated pages in the NUMERATOR ALONE of one registered share — a "
        f"known-better reader ({hg:g} of them harmed) breaks term (d), at worst over 0..{both} such pages, in "
        f"{num[0]:.3f} of runs (at {num[1]} pages); per set (the rule: any of the three sets breaking) at worst in "
        f"{ours[0]:.3f} (at {ours[1]} pages). The 'about 4 runs in 100' of revision 2 was the WHOLE rule "
        "(a side run of 1000 trials): this term alone plus the other terms' own false FAIL"
    )
    return out


RERUN_SEED = 4331204


def _is_gated(r: dict[str, Any]) -> bool:
    return r["klass"] == "body" and r["tier"] in SCANNED_TIERS


def rerun_pages(rows: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """THE RE-RUN POPULATION (review r1 M3 / O8), keyed on the acted flag and on nothing else — never an outcome:
    (every gated page of the first run the switch acted on in the body, an equal number of read gated pages it did
    not act on — a seeded draw, so a second read can also show a page turning acted). Page ids."""
    import hashlib

    gated = [r for r in rows if _is_gated(r) and r["status"] == "read"]
    acted = sorted(r["page_id"] for r in gated if r["acted"])
    inert = sorted(
        (r["page_id"] for r in gated if not r["acted"]),
        key=lambda pid: hashlib.sha256(f"{RERUN_SEED}:{pid}".encode()).hexdigest(),
    )
    return acted, sorted(inert[: len(acted)])


def page_lists(
    pack_roots: list[Path], page_ids: set[str], out_dir: Path, name: str
) -> dict[str, int]:
    """One capture page list per pack (``<out_dir>/<name>-<pack>.tsv``, the pack's own rendered.tsv rows for the
    chosen pages): the capture leg reads one pack's tree at a time. A pack with no chosen page gets no file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, int] = {}
    for root in pack_roots:
        truth = pack_mod.load_truth(root)
        shas = {k[0] for k, t in truth.items() if t["page_id"] in page_ids}
        pack = next(iter(truth.values()))["pack"]
        lines = jsonl_lines((root / "rendered" / "rendered.tsv").read_text(encoding="utf-8"))
        keep = [ln for ln in lines[1:] if ln.split("\t", 1)[0] in shas]
        f = out_dir / f"{name}-{pack}.tsv"
        if f.exists():
            f.unlink()
        if keep:
            f.write_text("\n".join([lines[0], *keep]) + "\n", encoding="utf-8")
        written[pack] = len(keep)
    return written


def rerun_lines(
    first: list[dict[str, Any]],
    second: list[dict[str, Any]],
    params: dict[str, float],
    active: tuple[str, ...],
) -> tuple[str, list[str]]:
    """THE C4 RE-RUN (review r1 M3): the first run's body-acted pages and as many inert gated pages, read a second
    time into their own run root, scored again. Counts only. Returns (state, lines); the state is a key of
    ``RERUN_EXIT``. PASS needs BOTH:
      (i)  the same reading (acted, scored, paired class, wrong-fill flag) on at least ``rerun_same_min_share`` of
           EVERY gated page the first run acted on in the body — a page the second run did not capture, or could
           not read, is NOT the same reading, so a re-run that stopped half-way cannot pass on the half that ran —
           and at least ``rerun_min_acted`` such pages;
      (ii) the rule's BODY terms — (a), (b), (c), (e) — computed over the re-read pages from the second reads, hold or
           break exactly as they do over the same pages from the first reads. The terms only: the count gates of the
           rule (floor, route loss, unscored) are not applied to this subset — condition (i) bounds its losses.
    An inert page reading the same proves nothing and is in neither count; how many inert pages turned acted is
    printed. TERM (d) IS NOT RE-READ (review r2 n2): the control pages, the header-only pages and the gated pages
    changed in the header alone are not in the re-run list. When the first verdict broke on a term (d) set the last
    line says so and is never PASS: the re-run does not speak for that FAIL."""
    b = {r["page_id"]: r for r in second if r["status"] != "unread:not_captured"}
    acted_first = [r for r in first if _is_gated(r) and r["status"] == "read" and r["acted"]]
    sub1 = [r for r in first if r["page_id"] in b and _is_gated(r)]
    sub2 = [b[r["page_id"]] for r in sub1]

    def reading(r: dict[str, Any]) -> tuple[Any, ...]:
        if r["status"] != "read":
            return (r["status"],)
        full = r["acted"] and r["scored"]
        return (
            "read",
            r["acted"],
            r["scored"],
            r["grid"] if full else None,
            r["wrong_fill"] if full else None,
        )

    def name(r: dict[str, Any]) -> str:
        if r["status"] != "read":
            return r["status"]
        if not r["acted"]:
            return "inert"
        return (
            (r["grid"] + ("+wrong_fill" if r["wrong_fill"] else "")) if r["scored"] else "unscored"
        )

    def body_terms(rows: list[dict[str, Any]]) -> dict[str, bool]:
        t, _s = rule_terms(aggregate(rows), params, active)
        return {k: v for k, v in t.items() if not k.startswith("d_")}

    again = [(x, b[x["page_id"]]) for x in acted_first if x["page_id"] in b]
    inert = [
        (x, y) for x, y in zip(sub1, sub2, strict=True) if x["status"] == "read" and not x["acted"]
    ]
    same = sum(1 for x, y in again if reading(x) == reading(y))
    need = math.ceil(params["rerun_same_min_share"] * len(acted_first))
    ok_pages = len(acted_first) >= params["rerun_min_acted"] and same >= need
    t1, t2 = body_terms(sub1), body_terms(sub2)
    ok_terms = bool(sub1) and t1 == t2
    ok = ok_pages and ok_terms
    full_terms, _s = rule_terms(aggregate(first), params, active)
    broke_d = sorted(k for k, v in full_terms.items() if k.startswith("d_") and not v)
    state = "FAIL" if not ok else "NOT READ FOR TERM (d)" if broke_d else "PASS"
    turned = sum(1 for _x, y in inert if y["status"] == "read" and y["acted"])
    moved = Counter(f"{name(x)}->{name(y)}" for x, y in again if reading(x) != reading(y))
    last = {
        "PASS": "L17SYN RERUN PASS (both conditions; an inert page reading the same counts for nothing)",
        "FAIL": "L17SYN RERUN FAIL (both conditions; an inert page reading the same counts for nothing)",
        "NOT READ FOR TERM (d)": "L17SYN RERUN NOT READ FOR TERM (d): both conditions hold for the body terms, and "
        f"the first verdict broke on {broke_d}, whose pages this re-run does not read again — it does not speak for "
        "that FAIL",
    }[state]
    return state, [
        f"L17SYN RERUN the first run acted in the body on {len(acted_first)} gated pages (minimum "
        f"{int(params['rerun_min_acted'])}); captured again {len(again)} of {len(acted_first)}; the same reading on "
        f"{same} (needed {need} of {len(acted_first)}; a page not captured again is not the same): "
        f"{'holds' if ok_pages else 'BREAKS'}",
        "L17SYN RERUN readings that moved (first->second) "
        + json.dumps(dict(sorted(moved.items())), sort_keys=True),
        f"L17SYN RERUN first-run inert pages captured again {len(inert)}: turned acted on the second read {turned}",
        "L17SYN RERUN the rule's body terms over the re-read pages (no count gate), first reads "
        + json.dumps(t1, sort_keys=True)
        + ", second reads "
        + json.dumps(t2, sort_keys=True)
        + f": {'the same' if ok_terms else 'DIFFERENT'}; term (d): not re-read (its pages are not in the re-run list)",
        last,
    ]


def split_main(pack_root: Path, out_dir: Path, per_cell: dict[str, int]) -> dict[str, Any]:
    """The main list of a pack cut in two for the sitting (review r1 m4): ``main-first.tsv`` — per page kind and
    scanned tier, the first ``per_cell[kind]`` pages in list order, so the first block the engine reads holds every
    tier and every page kind the canary lacks — and ``main-rest.tsv``, every other page. Keyed on the pack's own
    design (kind, tier, list order) and on nothing a reader does."""
    truth = {k[0]: t for k, t in pack_mod.load_truth(pack_root).items()}
    lines = jsonl_lines((pack_root / "rendered" / "main.tsv").read_text(encoding="utf-8"))
    taken: Counter[tuple[str, str]] = Counter()
    first, rest = [], []
    for ln in lines[1:]:
        t = truth[ln.split("\t", 1)[0]]
        cell = (t["kind"], t["tier"])
        if t["tier"] in SCANNED_TIERS and taken[cell] < per_cell.get(t["kind"], 0):
            taken[cell] += 1
            first.append(ln)
        else:
            rest.append(ln)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "main-first.tsv").write_text("\n".join([lines[0], *first]) + "\n", encoding="utf-8")
    (out_dir / "main-rest.tsv").write_text("\n".join([lines[0], *rest]) + "\n", encoding="utf-8")
    return {
        "first": len(first),
        "rest": len(rest),
        "first_by_kind_tier": {f"{k}/{t}": n for (k, t), n in sorted(taken.items())},
    }


#: main-first.tsv: pages per scanned tier, by page kind (3 tiers: 36 merged-row + 12 header-only + 12 control = 60)
FIRST_BLOCK = {"body": 12, "header": 4, "control": 4}


def kit_line() -> str:
    """The scorer's own bytes (what a PREREG freezes beside the params file and the registered pack counts)."""
    import hashlib

    here = Path(__file__).resolve().parent
    shas = {
        f: hashlib.sha256((here / f).read_bytes()).hexdigest()[:16]
        for f in (
            "score.py",
            "verdict.py",
            "dryrun.py",
        )  # dryrun: the header-repair base of C3 is written by it
    }
    return "L17SYN KIT " + json.dumps(shas, sort_keys=True)


def score_run(
    run_root: Path,
    pack_roots: list[Path],
    params: dict[str, float],
    *,
    registered: tuple[str, ...] = REGISTERED_PACKS,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Score a run root. A verdict needs EVERY registered pack loaded, by pack NAME (review r2 n1): a pack root given
    twice, or one registered pack alone, leaves the extension unread and can only read EXTEND or NO READING. A pack
    that is not registered is refused."""
    truth: dict[tuple[str, int], dict[str, Any]] = {}
    for p in pack_roots:
        truth.update(pack_mod.load_truth(p))
    loaded = {t["pack"] for t in truth.values()}
    if loaded - set(registered):
        raise SystemExit(
            f"REFUSE: pack(s) {sorted(loaded - set(registered))} are not of the registered set {list(registered)}"
        )
    missing = [p for p in registered if p not in loaded]
    run = load_run(run_root)
    rows = page_rows(truth, run)
    active = active_languages()
    rc = run["replay_counts"]
    defects = int(rc.get("safety_defects", 0)) + int(rc.get("kit_defects", 0)) if rc else 0
    pre = decide(
        rows,
        params,
        active_languages=active,
        capture_complete=bool(run["capture_complete"]) and bool(rc),
        safety_defects=defects,
        extension_gated=sum(pack_mod.PACKS[p]["body"] for p in missing),
    )
    c3 = None
    d = pre
    if pre["verdict"] in ("PASS", "FAIL"):
        c3 = c3_checks(truth, rows, run, params, active)
        d = decide(
            rows,
            params,
            active_languages=active,
            capture_complete=True,
            safety_defects=defects,
            extension_gated=0,
            c3_ok=c3["ok"],
        )
    return d, rows, [kit_line(), *report_lines(rows, d, c3, params)]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi433_l17syn.verdict", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("--run-root", required=True, type=Path)
    s.add_argument("--pack-root", required=True, type=Path, action="append")
    s.add_argument("--params", type=Path, default=None)
    s.add_argument("--out", type=Path, default=None)
    s.add_argument("--rows-out", type=Path, default=None)
    c = sub.add_parser("canary")
    c.add_argument("--run-root", required=True, type=Path)
    c.add_argument("--pack-root", required=True, type=Path)
    c.add_argument(
        "--label", default="", help="names a later look (e.g. first-block) in every line"
    )
    rr = sub.add_parser("rerun")
    rr.add_argument("--run-root", required=True, type=Path)
    rr.add_argument("--rerun-root", required=True, type=Path)
    rr.add_argument("--pack-root", required=True, type=Path, action="append")
    rr.add_argument("--params", type=Path, default=None)
    rl = sub.add_parser("rerun-list")
    rl.add_argument(
        "--rows", required=True, type=Path, help="the rows file `score --rows-out` wrote"
    )
    rl.add_argument("--pack-root", required=True, type=Path, action="append")
    rl.add_argument("--out-dir", required=True, type=Path)
    sm = sub.add_parser("split-main")
    sm.add_argument("--pack-root", required=True, type=Path)
    sm.add_argument("--out-dir", required=True, type=Path)
    rt = sub.add_parser("retry-list")
    rt.add_argument("--run-root", required=True, type=Path)
    rt.add_argument("--pack-root", required=True, type=Path, action="append")
    rt.add_argument("--out-dir", required=True, type=Path)
    td = sub.add_parser("termd")
    td.add_argument("--params", type=Path, default=None)
    m = sub.add_parser("simulate")
    m.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="read the simulation with one frozen value replaced (an owner option; the first line prints the params)",
    )
    m.add_argument("--params", type=Path, default=None)
    m.add_argument("--trials", type=int, default=5000)
    m.add_argument("--out", type=Path, default=None)
    a = ap.parse_args(argv)
    if a.cmd == "simulate":
        sim_params = load_params(a.params)
        head = []
        for kv in a.set:
            key, _eq, value = kv.partition("=")
            if key not in PARAM_KEYS:
                raise SystemExit(f"REFUSE: --set {key}: not a params key")
            sim_params[key] = float(value)
            head.append(
                f"L17SYN SIM OPTION read with {key} = {float(value)} in place of the params file's value"
            )
        lines = [*head, *simulation_report(sim_params, active_languages(), a.trials)]
        text = "\n".join(lines) + "\n"
        if a.out:
            a.out.write_text(text, encoding="utf-8")
        sys.stdout.write(text)
        return 0
    if a.cmd == "termd":
        print("\n".join(termd_lines(load_params(a.params))))
        return 0
    if a.cmd == "rerun":
        truth = {}
        for root in a.pack_root:
            truth.update(pack_mod.load_truth(root))
        state, lines = rerun_lines(
            page_rows(truth, load_run(a.run_root)),
            page_rows(truth, load_run(a.rerun_root)),
            load_params(a.params),
            active_languages(),
        )
        print("\n".join(lines))
        return RERUN_EXIT[state]
    if a.cmd == "rerun-list":
        rows = [json.loads(x) for x in jsonl_lines(a.rows.read_text(encoding="utf-8")) if x.strip()]
        acted, inert = rerun_pages(rows)
        got = page_lists(a.pack_root, {*acted, *inert}, a.out_dir, "rerun")
        print(
            f"L17SYN RERUN LIST first-run body-acted gated pages {len(acted)}, inert gated pages drawn {len(inert)}; "
            "pages listed per pack " + json.dumps(got, sort_keys=True)
        )
        return 0 if acted else 1
    if a.cmd == "split-main":
        got = split_main(a.pack_root, a.out_dir, FIRST_BLOCK)
        print("L17SYN SPLIT main list " + json.dumps(got, sort_keys=True))
        return 0 if got["first"] and got["rest"] else 1
    if a.cmd == "retry-list":
        truth = {}
        for root in a.pack_root:
            truth.update(pack_mod.load_truth(root))
        run = load_run(a.run_root)
        errored = {
            t["page_id"] for k, t in truth.items() if page_status(k, run) == "unread:capture_error"
        }
        got = page_lists(a.pack_root, errored, a.out_dir, "retry")
        print(
            f"L17SYN RETRY LIST errored pages {len(errored)}; pages listed per pack "
            + json.dumps(got, sort_keys=True)
        )
        return 0
    if a.cmd == "canary":
        run = load_run(a.run_root)
        ok, lines = canary(page_rows(pack_mod.load_truth(a.pack_root), run), a.label)
        print("\n".join(lines))
        return 0 if ok else 1
    params = load_params(a.params)
    d, rows, lines = score_run(a.run_root, a.pack_root, params)
    text = "\n".join(lines) + "\n"
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    if a.rows_out:
        a.rows_out.write_text(
            "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8"
        )
    sys.stdout.write(text)
    return EXIT[d["verdict"]]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
