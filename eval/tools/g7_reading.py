#!/usr/bin/env python
"""G.7 / OI-52 per-cell reading — the GUARDED verdict rule of the D1 plan (session 131 lane D1B).

Governing plan: eval/reports/session-131/d1p/PLAN-r7.txt (lane D1P) §2 and §3 step A1 (i), registered in
eval/packs/strata-silver/PREREG-g7-w9.txt §3 (§3.6 names this file the code of record). Built against PLAN-r3
(commit e35de3b59); between r3 and r7 the rule's §2 gained only the html/ru policy (§2.3, implemented below) and a
re-simulated on-bar figure. Before this tool the rule lived in the planning probe ``probes/d1p_guard.py`` at that
commit; this tool re-states it as a reusable, tested module (differences are named under "Divergences" below).

WHAT IS PRINTED, IN ORDER (PLAN-r7 §2.2 / §2.3, PREREG-g7-w9 §3.1-§3.4; the raw v1 reading is ALWAYS first):

  1. ``raw v1 reading: PASS | FAIL | writer-skip <reason>`` — the dry ``silver-matched-control-v1`` verdict (the only
     REGISTERED rule, ``km.claims.silver_promote.RULES``) on the scorer's own readings, through the scorer's own
     ``assemble_promotion_rows`` and the rule's own ``threshold_for`` + float32 comparison. Report-only (S117-Q125):
     nothing is written anywhere.
  2. the QUALIFIER — the same rule on three readings (raw v1, formatting-blind v1, S tier-1), each GUARDED by an
     inconclusive band: decisive PASS iff every metric's margin >= +Z x SE_margin, decisive FAIL iff some metric's
     margin <= -Z x SE_margin (Z = 1.645), else inconclusive. QUALIFIED VERDICT = PASS / FAIL iff all three readings
     are decisive and equal; otherwise NO-READING with ONE cause, precedence
        writer (a v1 writer skip on any reading — and any MISMATCH of the skip across the readings is labelled
                writer too, never asserted away) > disagreement (decisive readings that differ) > inconclusive.
     A cell under the html/ru POLICY (``--resolution-limited``, default ``html/ru``; PLAN-r7 §2.3, PREREG-g7-w9 §3.4:
     its qualified verdict is ALWAYS withheld at ANY n, its sample sized for its sibling role) is withheld with cause
     ``planned by resolution`` (the PREREG's own cause name, §3.4 / §6); its row keeps the raw reading, margins, CI and
     MDE, and the qualifier it would otherwise have produced is printed beside it, so nothing is hidden. Turning the
     policy off needs the explicit ``--no-resolution-limited``; an empty ``--resolution-limited`` is refused.
     On a ``fail-report-only`` writer skip (the only reading-dependent skip) the margins the scorer assembled are kept
     and printed with the skip (PREREG-g7-w9 §3.1: both margins and their CI are printed beside the raw reading).

SE_margin = sqrt(SE_target^2 + SE_control^2), a document-cluster ratio-of-sums SE (delta method):
  SE(r) = sqrt(k/(k-1) * sum_i (h_i - r n_i)^2) / sum_i n_i over the k documents of the cell (inf when k < 2).
  matched branch: SE_control = the control cell's own SE.
  median branch: SE_margin = max(sqrt(SE_target^2 + (1.2533 x sqrt(mean member SE^2 / k_pool))^2), the scorer's own
  bootstrap ``margin_se``) — like with like: margin_se IS a margin SE (PLAN-r7 §2.3, its I11). A missing bootstrap SE falls back to the delta SE and
  the row says so (``se_method``).
Printed per metric too: the 90 % CI of the margin (margin +/- Z x SE_margin) and the MDE = (Z + 1.645) x SE_margin
(PREREG-g7-w9 §3.3; the PLAN-r7 §4 tables; D1P p09_r3_design.py).

The three readings (formatting-blind and S tier-1 are computed HERE; raw is the shipped scorer):
  raw     ``silver_strata_score.score_pack`` (matcher ``fable_silver_leg2_pipeline.match_rows``), unchanged;
  loose   a fact / claim counts as matched iff it matches under v1 OR under the formatting-blind test (casefold, every
          non-word character dropped, substring either way on value AND entity, same chunk);
  s_tier1 ``km.claims.fact_match.match_pair`` under policy S with NO embedder and NO judge (both S bands are unpinned,
          so tier 2 abstains — "S tier-1"); used only as an agreement condition.
Denominators are the scorer's (deduped claims; ``kind == fact`` silver rows) in all three, so only hits move.

INPUT is either a scorable pack (``--pack``: sample-chunks / silver-final / pipeline-claims) or a COUNTS-ONLY tallies
file (``--tallies``) this tool wrote with ``--write-tallies`` — the reviewer re-runs the rule from the tallies alone
(PLAN-r7 A6). Documents are keyed by ORDINAL in the tallies file (sorted doc_id order, so the scorer's bootstrap, which
resamples ``sorted(per_doc)``, draws the same documents); no id or text of the corpus is written.

Zero model calls by MECHANISM: ``main`` denies every socket connect before any reading (the S matcher is built with no
embedder; a connect attempt raises and the run fails). Zero database access.

Divergences from probes/d1p_guard.py + p03_frozen_reading.py (recorded in eval/reports/session-131/d1b/REPORT.txt):
  * loose recall: p03 credited a formatting-only fact ONLY when the S matcher had not already matched it (an
    if/elif chain), so a fact that was both S-matched and loose-matched was missing from the loose tally; here loose is
    "v1 OR formatting-blind", independent of S;
  * the median-branch SE takes max(delta, bootstrap) (the guard probe used the delta SE alone);
  * the resolution-limited withholding and the writer-skip equality check are new (A1 (i)).

Usage::

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/g7_reading.py --pack <scorable pack> \\
        [--targets html/en html/ru html/zh other/en] [--resolution-limited html/ru] \\
        [--write-tallies <counts-only.json>] [--json-out <verdicts.json>]
    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/g7_reading.py --tallies <counts-only.json>

Exit codes: 0 ok · 2 refusal (bad input, a tallies file that does not reproduce the scorer) · 3 network attempted.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import re
import socket
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import silver_strata_score as sss  # noqa: E402

from km.claims import silver_promote as sp  # noqa: E402
from km.claims.strata_margin import float32  # noqa: E402

TOOL = "eval/tools/g7_reading.py"
RULE_ID = "silver-matched-control-v1"
#: The band's one-sided z (PLAN-r7 §2.3, PREREG-g7-w9 §3.5): P(wrong PASS) <= 0.05 for a cell exactly on the bar.
Z = 1.645
#: The power z of the MDE (PREREG-g7-w9 §3.3, PLAN-r7 §4, D1P p09_r3_design.py: MDE = (Z + 1.645) x SE).
Z_POWER = 1.645
#: Asymptotic SE of a median of k roughly equal-variance readings = sqrt(pi/2) x SE / sqrt(k).
MEDIAN_SE_FACTOR = 1.2533
READINGS = ("raw", "loose", "s_tier1")
DEFAULT_TARGETS = ("html/en", "html/ru", "html/zh", "other/en")
#: PLAN-r7 §2.3 / PREREG-g7-w9 §3.4: html/ru's qualified verdict is ALWAYS withheld, "planned by resolution".
DEFAULT_RESOLUTION_LIMITED = ("html/ru",)
METRIC_KEYS = {"silver_recall_floor": ("r_hit", "r_n"), "silver_precision": ("p_hit", "p_n")}

CAUSE_WRITER = "writer"
CAUSE_DISAGREEMENT = "disagreement"
CAUSE_INCONCLUSIVE = "inconclusive"
CAUSE_RESOLUTION = "planned by resolution"


class Refusal(Exception):
    """A named refusal (exit 2)."""


class NetworkAttempted(RuntimeError):
    """A socket connect during a zero-plane reading (exit 3)."""


# ----------------------------------------------------------------------------------------- matchers
_LOOSE_RE = re.compile(r"[\W_]+", re.UNICODE)


def loose(s: str | None) -> str:
    """Formatting-blind normalisation: casefold and drop every non-word character (spaces, punctuation,
    digit-group separators, unit spacing)."""
    return _LOOSE_RE.sub("", (s or "").casefold())


def loose_match(silver: dict[str, Any], claim: dict[str, Any]) -> bool:
    """v1's shape (value AND entity, substring either way) on formatting-blind strings."""
    av, ae = loose(silver.get("value_raw")), loose(silver.get("entity_surface"))
    bv, be = loose(claim.get("value_raw")), loose(claim.get("entity_surface"))
    return bool(
        av
        and bv
        and (av == bv or av in bv or bv in av)
        and ae
        and be
        and (ae == be or ae in be or be in ae)
    )


SMatch = Callable[[dict[str, Any], dict[str, Any], str], bool]


def s_tier1_matcher() -> SMatch:
    """The SHIPPED revision-2 S matcher, tiers 1-2 with NO embedder and NO judge (both S bands unpinned, so tier 2
    abstains): MATCH only. Cached per (silver, claim, text) key."""
    from km.claims import fact_match as fm

    policy = fm.load_policies()["S"]
    lexicon = fm.load_lexicon()
    cache: dict[tuple[Any, ...], bool] = {}

    def match(x: dict[str, Any], c: dict[str, Any], text: str) -> bool:
        key = (
            x.get("entity_surface"),
            x.get("attribute"),
            x.get("value_raw"),
            x.get("quote"),
            c.get("entity_surface"),
            c.get("attribute_surface"),
            c.get("value_raw"),
            c.get("quote"),
            text,
        )
        hit = cache.get(key)
        if hit is None:
            a = fm.Side(
                x.get("entity_surface") or "",
                x.get("attribute") or "",
                x.get("value_raw") or "",
                quote=x.get("quote") or None,
                producer="silver",
            )
            b = fm.Side(
                c.get("entity_surface") or "",
                c.get("attribute_surface") or "",
                c.get("value_raw") or "",
                quote=c.get("quote") or None,
            )
            try:
                verdict = fm.match_pair(
                    a, b, policy=policy, text=text, embedder=None, lexicon=lexicon
                )
                hit = verdict.verdict == "MATCH"
            except fm.FactMatchError:
                hit = False
            cache[key] = hit
        return hit

    return match


# ----------------------------------------------------------------------------------------- tallies
def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _zero() -> dict[str, int]:
    return {"r_hit": 0, "r_n": 0, "p_hit": 0, "p_n": 0}


def pack_tallies(pack: Path, *, s_match: SMatch | None = None) -> dict[str, Any]:
    """COUNTS ONLY: per cell, per document ordinal, the (r_hit, r_n, p_hit, p_n) tally of each of the three readings.

    The raw tallies ARE the scorer's ``cluster_tallies`` (re-keyed by ordinal); the function refuses if the raw
    reading rebuilt from them does not reproduce ``score_pack``'s per-cell numbers exactly.
    """
    pack = Path(pack)
    s_match = s_match or s_tier1_matcher()
    scores = sss.score_pack(pack)
    chunks = _read_jsonl(pack / sss.PACK_CHUNKS_FILE)
    claims = _read_jsonl(pack / sss.PACK_CLAIMS_FILE)
    silver = [
        x for x in _read_jsonl(pack / sss.PACK_SILVER_FILE) if x.get("kind") == sss.SCORED_KIND
    ]
    cell_of = {c["chunk_id"]: f"{c['source_type']}/{c['language']}" for c in chunks}
    doc_of = {c["chunk_id"]: str(c.get("doc_id") or c["chunk_id"]) for c in chunks}
    text_of = {c["chunk_id"]: c.get("text") or "" for c in chunks}
    # the scorer's own sighting dedupe (silver_strata_score.score_pack)
    seen: set[tuple[str, str, str]] = set()
    dedup: list[dict[str, Any]] = []
    for c in claims:
        k = (c["chunk_id"], sss._norm(c["entity_surface"]), sss._norm(c["value_raw"]))
        if k not in seen:
            seen.add(k)
            dedup.append(c)
    claims_by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in dedup:
        claims_by_chunk[c["chunk_id"]].append(c)
    silver_by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for x in silver:
        silver_by_chunk[x["chunk_id"]].append(x)

    tallies: dict[str, dict[str, dict[str, dict[str, int]]]] = {
        r: defaultdict(lambda: defaultdict(_zero)) for r in ("loose", "s_tier1")
    }
    for x in silver:
        cell, doc, cid = cell_of[x["chunk_id"]], doc_of[x["chunk_id"]], x["chunk_id"]
        cands = claims_by_chunk.get(cid, [])
        v1 = any(sss._matches(x, c) for c in cands)
        lo = v1 or any(loose_match(x, c) for c in cands)
        sm = any(s_match(x, c, text_of[cid]) for c in cands)
        for r, hit in (("loose", lo), ("s_tier1", sm)):
            t = tallies[r][cell][doc]
            t["r_n"] += 1
            t["r_hit"] += int(hit)
    for c in dedup:
        cid = c["chunk_id"]
        cell = cell_of.get(cid)
        if cell is None:
            continue
        doc = doc_of[cid]
        ss = silver_by_chunk.get(cid, [])
        v1 = any(sss._matches(x, c) for x in ss)
        lo = v1 or any(loose_match(x, c) for x in ss)
        sm = any(s_match(x, c, text_of[cid]) for x in ss)
        for r, hit in (("loose", lo), ("s_tier1", sm)):
            t = tallies[r][cell][doc]
            t["p_n"] += 1
            t["p_hit"] += int(hit)

    raw = scores["cluster_tallies"]
    out_cells: dict[str, Any] = {}
    for key in sorted(raw):
        docs = sorted(raw[key])
        cell = scores["cells"][key]
        out_cells[key] = {
            "source_type": cell["source_type"],
            "language": cell["language"],
            "chunks": int(cell.get("chunks") or 0),
            "docs": [
                {
                    r: dict(_zero(), **(raw[key][d] if r == "raw" else tallies[r][key].get(d, {})))
                    for r in READINGS
                }
                for d in docs
            ],
        }
        for r in ("loose", "s_tier1"):
            extra = set(tallies[r][key]) - set(docs)
            if extra:
                raise Refusal(
                    f"{key}: the {r} reading tallied documents the scorer did not ({len(extra)})"
                )
            for i, d in enumerate(docs):  # denominators must be the scorer's
                got, want = out_cells[key]["docs"][i][r], raw[key][d]
                if (got["r_n"], got["p_n"]) != (want["r_n"], want["p_n"]):
                    raise Refusal(f"{key}: the {r} reading's denominators differ from the scorer's")
    result = {
        "tool": TOOL,
        "kind": "g7-tallies",
        "note": "COUNTS ONLY: per cell, per document ORDINAL (sorted doc_id order), the raw / loose / s_tier1 tallies",
        "pack_sha256": scores["pack_sha256"],
        "cells": out_cells,
    }
    check_reproduces(result, scores)
    return result


def scores_from_tallies(tallies: dict[str, Any], reading: str) -> dict[str, Any]:
    """A scores dict (cells + cluster_tallies, no stored controls) for ONE reading — the shape
    ``assemble_promotion_rows`` reads. Rounding is the scorer's (4 places)."""
    if reading not in READINGS:
        raise Refusal(f"unknown reading {reading!r}")
    cells: dict[str, Any] = {}
    ct: dict[str, dict[str, dict[str, int]]] = {}
    for key, cell in tallies["cells"].items():
        per_doc = {f"d{i:05d}": dict(d[reading]) for i, d in enumerate(cell["docs"])}
        ct[key] = per_doc
        rn = sum(t["r_n"] for t in per_doc.values())
        rh = sum(t["r_hit"] for t in per_doc.values())
        pn = sum(t["p_n"] for t in per_doc.values())
        ph = sum(t["p_hit"] for t in per_doc.values())
        cells[key] = {
            "source_type": cell["source_type"],
            "language": cell["language"],
            "n_silver": rn,
            "n_claims": pn,
            "silver_recall_floor": round(rh / rn, 4) if rn else None,
            "silver_precision": round(ph / pn, 4) if pn else None,
            "chunks": int(cell.get("chunks") or 0),
        }
    return {"cells": cells, "cluster_tallies": ct}


def check_reproduces(tallies: dict[str, Any], scores: dict[str, Any]) -> None:
    """The raw reading rebuilt from the tallies must equal the scorer's per-cell numbers EXACTLY."""
    rebuilt = scores_from_tallies(tallies, "raw")["cells"]
    fields = ("n_silver", "n_claims", "silver_recall_floor", "silver_precision")
    for key, cell in scores["cells"].items():
        mine = rebuilt.get(key)
        if mine is None or any(mine[f] != cell.get(f) for f in fields):
            raise Refusal(f"{key}: the raw tallies do not reproduce score_pack's reading")
    if set(rebuilt) != set(scores["cells"]):
        raise Refusal("the tallies' cell set differs from score_pack's")


# ----------------------------------------------------------------------------------------- the rule
def ratio_se(per_doc: dict[str, dict[str, int]], metric: str) -> float:
    """Document-cluster ratio-of-sums SE (delta method); inf with fewer than two documents or no denominator."""
    hk, nk = METRIC_KEYS[metric]
    docs = list(per_doc.values())
    tot_n = sum(d[nk] for d in docs)
    k = len(docs)
    if k < 2 or tot_n == 0:
        return math.inf
    r = sum(d[hk] for d in docs) / tot_n
    s = sum((d[hk] - r * d[nk]) ** 2 for d in docs)
    return math.sqrt(k / (k - 1) * s) / tot_n


#: The one writer skip whose margins EXIST (the scorer assembled both rows, then dropped the cell because the FAIL
#: direction is report-only on a thin pool): PREREG-g7-w9 §3.1 prints them beside the raw reading.
SKIP_WITH_MARGINS = "fail-report-only"


def assembled_rows(scores: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """The rows ``assemble_promotion_rows`` builds for ONE cell BEFORE any skip — same control derivation
    (``resolve_controls`` over the whole scores file; these scores carry no stored controls), same bar (the registered
    rule's ``threshold_for``), same rounding of the margin and the same bootstrap ``margin_se``. Used only to keep the
    margins of a ``fail-report-only`` cell; a test pins it equal to the scorer's rows on a written cell."""
    control = sss.resolve_controls(scores)[key]
    if control.get("skip"):
        return []
    cell = scores["cells"][key]
    threshold_for = sp.RULES[RULE_ID].threshold_for
    rows: list[dict[str, Any]] = []
    for m in sp.PROMOTION_METRICS:
        measured = float(cell[m])
        ctl = float(control["control"][m])
        bar = threshold_for({"control": ctl})
        if bar is None:
            raise Refusal(f"{key}: the registered rule gave no bar for a finite control")
        rows.append(
            {
                "source_type": cell["source_type"],
                "language": cell["language"],
                "metric": m,
                "measured": measured,
                "control": ctl,
                "control_source": control["control_source"],
                "control_branch": control["control_branch"],
                "control_cell": control["control_cell"],
                "control_pool": control["control_pool"],
                "margin": round(measured - bar, 6),
                "margin_se": sss.margin_se(scores, key, m, control),
            }
        )
    return rows


def _metrics(
    scores: dict[str, Any], key: str, rows: list[dict[str, Any]]
) -> tuple[dict[str, Any], bool]:
    """Per-metric margin, SE_margin, CI, MDE from the scorer's rows; and whether the raw point rule passes."""
    threshold_for = sp.RULES[RULE_ID].threshold_for
    tallies = scores["cluster_tallies"]
    metrics: dict[str, Any] = {}
    point_ok = True
    for r in rows:
        m = r["metric"]
        bar = threshold_for({"control": r["control"]})
        if bar is None:
            raise Refusal(f"{key}: the registered rule gave no bar for a row the scorer assembled")
        passing = float32(r["measured"]) >= float32(bar)
        point_ok = point_ok and passing
        se_t = ratio_se(tallies[key], m)
        if r["control_source"] == sss.CONTROL_MATCHED:
            se_c = ratio_se(tallies[r["control_cell"]], m)
            se = math.sqrt(se_t**2 + se_c**2)
            method = "delta-matched"
        else:
            ses = [ratio_se(tallies[p["cell"]], m) for p in r["control_pool"]]
            se_c = MEDIAN_SE_FACTOR * math.sqrt(sum(s * s for s in ses) / len(ses) / len(ses))
            delta = math.sqrt(se_t**2 + se_c**2)
            boot = r.get("margin_se")
            if boot is None:
                se, method = delta, "delta-median(bootstrap-absent)"
            else:
                se = max(delta, float(boot))
                method = "max(delta,bootstrap)-median"
        margin = float(r["margin"])
        metrics[m] = {
            "measured": float(r["measured"]),
            "control": float(r["control"]),
            "bar": float(bar),
            "margin": margin,
            "se_margin": se,
            "se_method": method,
            "ci90": [margin - Z * se, margin + Z * se],
            "mde": (Z + Z_POWER) * se,
            "branch": r["control_branch"],
            "control_cell": r["control_cell"],
            "control_pool": [p["cell"] for p in r["control_pool"]],
            "passing_point": passing,
        }
    return metrics, point_ok


def read_one(scores: dict[str, Any], key: str) -> dict[str, Any]:
    """ONE reading of ONE cell: the dry v1 point verdict (or writer skip), per-metric margins, SE_margin, CI, MDE and
    the guarded verdict. A ``fail-report-only`` skip keeps its margins (``metrics``); every other skip has none."""
    if key not in scores["cells"]:
        return {"point": "writer-skip", "skip": "absent", "guarded": "NO-READING", "metrics": {}}
    rows, skipped = sss.assemble_promotion_rows(scores, rule_id=RULE_ID, cells=[key])
    mine_skip = [s for s in skipped if s["cell"] == key]
    if mine_skip:
        reason = mine_skip[0]["reason"]
        metrics: dict[str, Any] = {}
        if reason == SKIP_WITH_MARGINS:
            metrics, _ = _metrics(scores, key, assembled_rows(scores, key))
        return {"point": "writer-skip", "skip": reason, "guarded": "NO-READING", "metrics": metrics}
    mine = [r for r in rows if f"{r['source_type']}/{r['language']}" == key]
    metrics, point_ok = _metrics(scores, key, mine)
    if not metrics:
        return {"point": "writer-skip", "skip": "absent", "guarded": "NO-READING", "metrics": {}}
    pass_all = all(v["margin"] >= Z * v["se_margin"] for v in metrics.values())
    fail_any = any(v["margin"] <= -Z * v["se_margin"] for v in metrics.values())
    guarded = "PASS" if pass_all else ("FAIL" if fail_any else "NO-READING")
    return {
        "point": "PASS" if point_ok else "FAIL",
        "skip": None,
        "guarded": guarded,
        "metrics": metrics,
    }


def qualify(
    readings: dict[str, dict[str, Any]], key: str, *, resolution_limited: Iterable[str] = ()
) -> dict[str, Any]:
    """The qualifier over the three readings of one cell: final verdict + ONE cause (PLAN-r7 §2.3)."""
    skips = {r: readings[r]["skip"] for r in READINGS}
    writer_skip_equal = len(set(skips.values())) == 1
    gs = tuple(readings[r]["guarded"] for r in READINGS)
    detail = ""
    if any(s is not None for s in skips.values()):
        final, cause = "NO-READING", CAUSE_WRITER
        detail = (
            f"writer-skip {skips['raw']}"
            if writer_skip_equal
            else "writer-skip-mismatch " + " ".join(f"{r}={skips[r] or '-'}" for r in READINGS)
        )
    elif gs[0] in ("PASS", "FAIL") and gs[0] == gs[1] == gs[2]:
        final, cause = gs[0], ""
    elif len({g for g in gs if g != "NO-READING"}) > 1:
        final, cause = "NO-READING", CAUSE_DISAGREEMENT
    else:
        final, cause = "NO-READING", CAUSE_INCONCLUSIVE
    out = {
        "cell": key,
        "raw_v1_reading": readings["raw"]["point"],
        "raw_skip": readings["raw"]["skip"],
        "qualifier_computed": final,
        "qualifier_computed_cause": cause,
        "final": final,
        "cause": cause,
        "detail": detail,
        "writer_skip_equal": writer_skip_equal,
        "guarded": dict(zip(READINGS, gs, strict=True)),
        "readings": readings,
    }
    if key in set(resolution_limited):
        out["final"], out["cause"] = "NO-READING", CAUSE_RESOLUTION
        out["detail"] = "html/ru policy, PLAN-r7 §2.3 / PREREG-g7-w9 §3.4"
    return out


def g7_reading(
    tallies: dict[str, Any],
    targets: Sequence[str] = DEFAULT_TARGETS,
    *,
    resolution_limited: Iterable[str] = DEFAULT_RESOLUTION_LIMITED,
) -> list[dict[str, Any]]:
    """Every target's verdict, in target order. Pure (no DB, no model, no file)."""
    rl = tuple(resolution_limited)
    scores = {r: scores_from_tallies(tallies, r) for r in READINGS}
    return [
        qualify({r: read_one(scores[r], key) for r in READINGS}, key, resolution_limited=rl)
        for key in targets
    ]


# ----------------------------------------------------------------------------------------- output
def _f(x: float) -> str:
    return "inf" if math.isinf(x) else f"{x:.4f}"


def format_verdict(v: dict[str, Any]) -> list[str]:
    """The packet lines for one cell. The raw v1 reading is the FIRST line, always."""
    raw = v["readings"]["raw"]
    if raw["skip"] is not None:
        first = f"G7 {v['cell']} raw v1 reading: writer-skip {raw['skip']}"
        if raw["metrics"]:
            first += " margins " + " ".join(
                f"{k.replace('silver_', '')}={x['margin']:+.4f} ci90=[{_f(x['ci90'][0])},{_f(x['ci90'][1])}]"
                for k, x in sorted(raw["metrics"].items())
            )
    else:
        ms = " ".join(
            f"{k.replace('silver_', '')}={x['margin']:+.4f}"
            for k, x in sorted(raw["metrics"].items())
        )
        first = f"G7 {v['cell']} raw v1 reading: {raw['point']} margins {ms}"
    if v["final"] in ("PASS", "FAIL"):
        second = f"G7 {v['cell']} raw says {v['raw_v1_reading']}; qualified {v['final']}"
    else:
        second = f"G7 {v['cell']} raw says {v['raw_v1_reading']}; withheld because {v['cause']}" + (
            f" ({v['detail']})" if v["detail"] else ""
        )
    lines = [first, second]
    if v["cause"] == CAUSE_RESOLUTION:
        lines.append(
            f"G7 {v['cell']} qualifier_computed={v['qualifier_computed']} cause={v['qualifier_computed_cause'] or '-'}"
        )
    lines.append(f"G7 {v['cell']} writer_skip_equal={v['writer_skip_equal']}")
    for r in READINGS:
        rd = v["readings"][r]
        parts = [f"G7 {v['cell']} reading={r} point={rd['point']} guarded={rd['guarded']}"]
        if rd["skip"] is not None:
            parts.append(f"skip={rd['skip']}")
        for k, x in sorted(rd["metrics"].items()):
            parts.append(
                f"{k.replace('silver_', '')}: measured={x['measured']:.4f} bar={x['bar']:.4f} "
                f"margin={x['margin']:+.4f} se={_f(x['se_margin'])} ci90=[{_f(x['ci90'][0])},{_f(x['ci90'][1])}] "
                f"mde={_f(x['mde'])} branch={x['branch']} control={x['control_cell'] or 'median'} "
                f"se_method={x['se_method']}"
            )
        lines.append(" | ".join(parts))
    return lines


def canonical_sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


# ----------------------------------------------------------------------------------------- CLI
@contextlib.contextmanager
def deny_network() -> Iterator[dict[str, int]]:
    """Deny every socket connect for the duration (restored on exit); counts the attempts."""
    attempts = {"n": 0}

    def deny(*_a: Any, **_k: Any) -> Any:
        attempts["n"] += 1
        raise NetworkAttempted("g7_reading: network denied (zero-plane reading)")

    saved = (socket.socket.connect, socket.create_connection)
    socket.socket.connect = deny  # type: ignore[method-assign]
    socket.create_connection = deny  # type: ignore[assignment]
    try:
        yield attempts
    finally:
        socket.socket.connect, socket.create_connection = saved  # type: ignore[method-assign]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--pack", type=Path, help="a scorable silver pack directory")
    src.add_argument(
        "--tallies", type=Path, help="a counts-only tallies file written by --write-tallies"
    )
    ap.add_argument("--targets", nargs="+", default=list(DEFAULT_TARGETS))
    rl = ap.add_mutually_exclusive_group()
    rl.add_argument("--resolution-limited", nargs="+", default=list(DEFAULT_RESOLUTION_LIMITED))
    rl.add_argument(
        "--no-resolution-limited",
        action="store_true",
        help="turn the registered html/ru policy OFF (explicit; never the default)",
    )
    ap.add_argument("--write-tallies", type=Path)
    ap.add_argument("--json-out", type=Path)
    args = ap.parse_args(argv)
    with deny_network() as attempts:
        return _run(args, attempts)


def _run(args: argparse.Namespace, attempts: dict[str, int]) -> int:
    try:
        if args.pack is not None:
            tallies = pack_tallies(args.pack)
        else:
            tallies = json.loads(args.tallies.read_text(encoding="utf-8"))
            if tallies.get("kind") != "g7-tallies":
                raise Refusal(f"{args.tallies} is not a g7-tallies file")
        if args.write_tallies is not None:
            args.write_tallies.parent.mkdir(parents=True, exist_ok=True)
            args.write_tallies.write_text(
                json.dumps(tallies, indent=1, sort_keys=True) + "\n", encoding="utf-8"
            )
        verdicts = g7_reading(
            tallies,
            args.targets,
            resolution_limited=() if args.no_resolution_limited else args.resolution_limited,
        )
    except Refusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    except NetworkAttempted as exc:
        print(f"NETWORK ATTEMPTED: {exc}", file=sys.stderr)
        return 3
    print(
        f"G7 pack_sha256={tallies.get('pack_sha256')} tallies_sha256={canonical_sha(tallies)} rule={RULE_ID} z={Z}"
    )
    for v in verdicts:
        for line in format_verdict(v):
            print(line)
    print(f"G7 verdicts_sha256={canonical_sha(verdicts)} socket_connect_attempts={attempts['n']}")
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(verdicts, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
        )
    return 0 if attempts["n"] == 0 else 3


if __name__ == "__main__":
    raise SystemExit(main())
