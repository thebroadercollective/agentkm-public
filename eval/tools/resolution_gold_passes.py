"""OI-193 resolution gold — the passes AFTER pass 1 (lane G1PREREG, session 136; PREREG r2 section 5).

Zero model calls and no database: this tool only BUILDS rater inputs / keys / prompt files from pass-1 artefacts and
CHECKS / CONSOLIDATES rater outputs. Raters are confined Fable agents dispatched by the controller (never by this tool).

  second   every pass-1 grade >= 2 DRAWN record, re-graded blind with the pass-1 rubric + 12 canaries (6 SAME /
           6 DIFFERENT) per shard; scored by resolution_gold_draw.check_shard (the pass-1 rule).
  pass2    every graded DRAWN record with its pass-1 label (grade + quote; NO reason) + 12 PLANTED-label canaries per
           shard: 3 SAME + 3 DIFFERENT labelled correctly (OK expected), 3 SAME + 3 DIFFERENT labelled wrongly
           (LABEL_WRONG expected); planted grades come from the pass-1 grade SET and the correct and the wrong group of
           each side share ONE grade multiset, so every grade-only auditor catches exactly 0.5 (PREREG r3, Fable S4
           MAJOR-2); verdicts OK / LABEL_WRONG / SPAN_UNREACHABLE / OTHER (drop-only) + an additions file (0/1 -> 2).
  consolidate   (PREREG r3, Fable S4 MAJOR-4) SAME iff pass-1 >= 2 AND second >= 2 AND pass-2 OK; DIFFERENT iff pass-1
           <= 1 AND pass-2 OK AND no addition; ANY disagreement — a split second grade, a pass-2 flag, an addition, a
           rejected pass-1 quote — is EXCLUDED_DISPUTED (counted); POOL_DEFECT counted; a pass-1 grade >= 2 without a
           second grade REFUSES. There is no pass 3: under this rule an addition can only mark its pair disputed.
  adjudicate-build / adjudicate   (PREREG r4 5.5b, Fable S4r2 MAJOR-N1 fix (a)) ONE blind adjudication shard (pass-1
           rubric, no label shown) over the stage-1 EXCLUDED_DISPUTED pairs + 12 canaries; more than 48 disputed pairs STOP
           (an owner re-ask with the computed cost — R-136-41's 55-run ceiling); each disputed pair is decided by a majority of
           three votes, and only an unresolved pair stays EXCLUDED_DISPUTED.
  false_split_verdict / gated_verdict / guard_survival   the registered three-way reading rule of PREREG r4 8.1 (power
           precondition; PASS / FAIL / INCONCLUSIVE; a PASS that the UNRESOLVED KEPT-APART disputed pairs could overturn reads
           INCONCLUSIVE).

Every pass-1 shard an input is drawn from must have PASSED its check (the CLI re-checks and refuses).
Canaries for the later passes are drawn from the pass-1 canary pool (a fresh lane has seen none of them).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import resolution_gold_draw as G

VERDICTS = ("OK", "LABEL_WRONG", "SPAN_UNREACHABLE", "OTHER")
KINDS = ("second", "pass2", "adjudicate")
#: PREREG r4 (Fable S4r2 MAJOR-N1 fix (a)): ONE adjudication shard of <= 48 disputed pairs keeps the wave at 55 runs, the
#: R-136-41 ceiling; more disputed pairs STOP for an owner re-ask with the computed cost (never run silently).
ADJ_MAX_PAIRS = G.SHARD_ITEMS
#: The gated bar (km.toml [gates] false_split_max; R-136-40) and the Wilson z of PLAN 4.4's convention.
FALSE_SPLIT_BAR = 0.05
Z = 1.959963984540054
SHARD_ITEMS = G.SHARD_ITEMS
CANARIES_PER_SHARD = G.CANARIES_PER_SHARD


def _h(seed: str, *parts: str) -> str:
    return hashlib.sha256("|".join((seed, *parts)).encode()).hexdigest()


def _grade(o: dict[str, Any] | None) -> int | None:
    g = (o or {}).get("grade")
    return g if isinstance(g, int) and not isinstance(g, bool) and g in (0, 1, 2, 3) else None


def canary_pool(
    shard_inputs: list[list[dict[str, Any]]], key: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Every pass-1 canary record (rater view) with its expected class, deduplicated by rid."""
    by = {k["rid"]: k for k in key}
    seen: set[str] = set()
    out = []
    for inp in shard_inputs:
        for r in inp:
            k = by.get(r["rid"], {})
            if k.get("canary") and r["rid"] not in seen:
                seen.add(r["rid"])
                out.append({"record": r, "expected": k["expected"]})
    return out


def select_second(
    pairs: list[tuple[list[dict], list[dict]]], key: list[dict[str, Any]]
) -> list[dict]:
    """DRAWN records whose pass-1 grade is >= 2 (rater view, unchanged)."""
    by = {k["rid"]: k for k in key}
    out = []
    for inputs, outputs in pairs:
        og = {o.get("rid"): o for o in outputs}
        for r in inputs:
            o = og.get(r["rid"])
            g = _grade(o)
            if (
                not by[r["rid"]].get("canary")
                and g is not None
                and g >= 2
                and not G.quote_rejected(r, o)
            ):
                out.append(r)
    return out


def _label(o: dict[str, Any]) -> dict[str, Any]:
    """The label an auditor sees: grade + quote (grade >= 2) — NO reason (a reason can carry a tell; the rubric's pass 2
    judges the label against the evidence and its own quote only)."""
    lab: dict[str, Any] = {"grade": o["grade"]}
    if o["grade"] >= 2:
        lab["quote"] = o.get("quote")
    return lab


def grade_histogram(outputs: list[list[dict[str, Any]]]) -> Counter:
    """The pass-1 grade set (every valid grade written), the source of planted grades."""
    return Counter(g for outs in outputs for o in outs if (g := _grade(o)) is not None)


def select_pass2(
    pairs: list[tuple[list[dict], list[dict]]], key: list[dict[str, Any]]
) -> list[dict]:
    """Every GRADED drawn record (POOL_DEFECT records are counted, not audited) + its pass-1 label."""
    by = {k["rid"]: k for k in key}
    out = []
    for inputs, outputs in pairs:
        og = {o.get("rid"): o for o in outputs}
        for r in inputs:
            o = og.get(r["rid"])
            if (
                not by[r["rid"]].get("canary")
                and _grade(o) is not None
                and not G.quote_rejected(r, o)
            ):
                out.append(dict(r, label=_label(o or {})))
    return out


def _first_quote(rec: dict[str, Any]) -> str:
    for s in ("left", "right"):
        for q in rec[s]["quotes"]:
            if G.quote_problem(rec, q) is None:
                return q
    raise SystemExit(f"canary {rec['rid']} has no quotable evidence")


def _grade_multiset(hist: Counter, side: tuple[int, ...], n: int, seed: str) -> list[int]:
    """n grades from the pass-1 grade set restricted to ``side`` ((2, 3) or (0, 1)), proportional to the histogram
    (largest remainder, seeded tie-break); a side the histogram never used falls back to its nearest grade."""
    w = {g: hist.get(g, 0) for g in side}
    tot = sum(w.values())
    if not tot:
        return [side[0] if side[0] >= 2 else side[-1]] * n
    quota = {g: n * w[g] / tot for g in side}
    base = {g: int(quota[g]) for g in side}
    rest = n - sum(base.values())
    order = sorted(side, key=lambda g: (-(quota[g] - base[g]), _h(seed, str(g))))
    for g in order[:rest]:
        base[g] += 1
    return [g for g in side for _ in range(base[g])]


def _planted(c: dict[str, Any], grade: int, correct: bool) -> tuple[dict, str]:
    """A canary with a PLANTED label of the given grade: correct -> OK expected, wrong -> LABEL_WRONG expected."""
    r = c["record"]
    lab: dict[str, Any] = {"grade": grade}
    if grade >= 2:
        lab["quote"] = _first_quote(r)
    return dict(r, label=lab), "OK" if correct else "LABEL_WRONG"


def build_shards(
    records: list[dict[str, Any]],
    pool: list[dict[str, Any]],
    seed: str,
    *,
    kind: str,
    grade_hist: Counter | dict[int, int] | None = None,
) -> tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]:
    """-> (shards, key). Records round-robin into ceil(n / SHARD_ITEMS) shards in seeded order; each shard
    gets 6 SAME + 6 DIFFERENT canaries from the pool, rotating so consecutive shards differ."""
    if kind not in KINDS:
        raise SystemExit(f"unknown kind {kind!r}")
    items = sorted(records, key=lambda r: _h(seed, kind, r["rid"]))
    n = max(1, math.ceil(len(items) / SHARD_ITEMS))
    shards: list[list[dict[str, Any]]] = [[] for _ in range(n)]
    key: list[dict[str, Any]] = []
    for i, r in enumerate(items):
        shards[i % n].append(r)
        key.append({"rid": r["rid"], "shard": i % n, "canary": False})
    same = sorted(
        (c for c in pool if c["expected"] == "SAME"),
        key=lambda c: _h(seed, kind, "c", c["record"]["rid"]),
    )
    diff = sorted(
        (c for c in pool if c["expected"] == "DIFFERENT"),
        key=lambda c: _h(seed, kind, "c", c["record"]["rid"]),
    )
    half = CANARIES_PER_SHARD // 2
    if len(same) < half or len(diff) < half:
        raise SystemExit("canary pool too small")
    taken_rids = {r["rid"] for r in items}
    for sh in range(n):
        picks = [same[(sh * half + j) % len(same)] for j in range(half)]
        picks += [diff[(sh * half + j) % len(diff)] for j in range(half)]
        for j, c in enumerate(picks):
            if c["record"]["rid"] in taken_rids:
                raise SystemExit("a canary rid collides with a drawn record")
            if kind in ("second", "adjudicate"):
                shards[sh].append(c["record"])
                key.append(
                    {
                        "rid": c["record"]["rid"],
                        "shard": sh,
                        "canary": True,
                        "expected": c["expected"],
                    }
                )
            else:
                # j < half: SAME canaries, else DIFFERENT; the first half//2 of each are labelled correctly.
                correct = (j % half) < half // 2
                is_same = j < half
                high = is_same == correct  # SAME labelled SAME, or DIFFERENT labelled SAME (wrong)
                m = half // 2
                hist = Counter(grade_hist or {})
                grades = _grade_multiset(
                    hist, (2, 3) if high else (0, 1), m, f"{seed}|{kind}|{sh}|{high}"
                )
                rec, ev = _planted(c, grades[(j % half) % m], correct)
                shards[sh].append(rec)
                key.append(
                    {
                        "rid": rec["rid"],
                        "shard": sh,
                        "canary": True,
                        "expected": c["expected"],
                        "expected_verdict": ev,
                    }
                )
        shards[sh].sort(key=lambda r: _h(seed, kind, "order", r["rid"]))
    return shards, key


def build_adjudication(
    records: list[dict[str, Any]], pool: list[dict[str, Any]], seed: str
) -> tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]:
    """ONE blind adjudication shard (pass-1 rubric, rater view WITHOUT any label) over the disputed pairs + 12 canaries.
    More than ADJ_MAX_PAIRS disputed pairs -> SystemExit "STOP" with the computed extra cost (an owner re-ask, R-135-2)."""
    if len(records) > ADJ_MAX_PAIRS:
        extra = math.ceil(len(records) / ADJ_MAX_PAIRS) - 1
        raise SystemExit(
            f"STOP: {len(records)} disputed pairs > {ADJ_MAX_PAIRS} (one shard). Adjudicating all needs "
            f"{extra} more Fable run(s) beyond the 55-run ceiling of R-136-41 — re-ask the owner with this cost first."
        )
    clean = [{k: v for k, v in r.items() if k != "label"} for r in records]
    return build_shards(clean, pool, seed, kind="adjudicate")


def _cls(g: int | None) -> str | None:
    return None if g is None else ("SAME" if g >= 2 else "DIFF")


def adjudicate(
    key: list[dict[str, Any]],
    stage1: dict[str, str],
    pass1: dict[str, dict[str, Any]],
    second: dict[str, dict[str, Any]],
    pass2: dict[str, str],
    additions: set[str],
    quote_rejected: set[str],
    adj: dict[str, dict[str, Any]],
) -> dict[str, str]:
    """PREREG r4 5.5b: every EXCLUDED_DISPUTED drawn pair is decided by a MAJORITY OF THREE votes; a tie (a vote without a
    direction) leaves it EXCLUDED_DISPUTED (unresolved). Votes:
      split second grade (pass-1 >= 2, second <= 1): pass-1 SAME, second DIFF, the adjudicator's blind grade;
      pass-1 >= 2 and second >= 2, pass-2 flag: the concurring pair (SAME), the auditor (DIFF on LABEL_WRONG, else no
        direction), the adjudicator;
      pass-1 <= 1 with a pass-2 flag or an addition: pass-1 DIFF, the auditor (SAME on an addition or a LABEL_WRONG on the low
        label, else no direction), the adjudicator;
      a quote-rejected pass-1 call: DIRECTIONLESS (AMENDMENT-A1 S6-1, registered with the PREREG tag — PREREG 5.1 "excludes
        that record", L3 "a wrong quote never enters a label"), no second vote, the adjudicator -> never a majority, so the
        pair stays unresolved (and enters the one-way guard if kept apart).
    No adjudicator grade (not adjudicated, or its quote rejected) -> unresolved."""
    final = dict(stage1)
    for k in key:
        rid = k["rid"]
        if k.get("canary") or stage1.get(rid) != "EXCLUDED_DISPUTED":
            continue
        ga = _cls(_grade(adj.get(rid)))
        g1 = _grade(pass1.get(rid))
        if ga is None or g1 is None:
            continue
        v = pass2.get(rid)
        if rid in quote_rejected:
            votes = [None, None, ga]  # AMENDMENT-A1 S6-1: a rejected-quote vote has no direction
        elif g1 >= 2:
            g2 = _grade(second.get(rid))
            if g2 is not None and g2 <= 1:
                votes = ["SAME", "DIFF", ga]
            else:
                votes = ["SAME", "DIFF" if v == "LABEL_WRONG" else None, ga]
        else:
            dissent = "SAME" if (rid in additions or v == "LABEL_WRONG") else None
            votes = ["DIFF", dissent, ga]
        for c in ("SAME", "DIFF"):
            if votes.count(c) >= 2:
                final[rid] = "SAME" if c == "SAME" else "DIFFERENT"
    return final


def check_audit(
    inputs: list[dict[str, Any]],
    outputs: list[dict[str, Any]],
    additions: list[dict[str, Any]],
    key: list[dict[str, Any]],
) -> dict[str, Any]:
    """Score ONE pass-2 shard. PASS / FAIL with reasons (counts only). A structurally invalid addition (unknown rid, on a
    SAME-labelled record, grade other than 2) FAILs the shard; an addition whose QUOTE is rejected is DROPPED (counted)
    and the shard FAILs only above G.quote_allowance(additions) (PREREG r3, the pass-1 quote rule)."""
    by_rid = {r["rid"]: r for r in inputs}
    keyed = {k["rid"]: k for k in key}
    reasons: list[str] = []
    seen = Counter(o.get("rid") for o in outputs)
    dup = sum(1 for v in seen.values() if v > 1)
    unknown = sum(1 for r in seen if r not in by_rid)
    missing = sum(1 for r in by_rid if r not in seen)
    bad_verdict = caught = scorable = 0
    hist: Counter = Counter()
    for o in outputs:
        rid = o.get("rid")
        if rid not in by_rid or seen[rid] > 1:
            continue
        v = o.get("verdict")
        if v not in VERDICTS:
            bad_verdict += 1
            continue
        hist[v] += 1
        k = keyed.get(rid, {})
        if k.get("canary"):
            scorable += 1
            want_ok = k["expected_verdict"] == "OK"
            caught += (v == "OK") if want_ok else (v == "LABEL_WRONG")
    add_bad: Counter = Counter()
    dropped = 0
    for a in additions:
        rid = a.get("rid")
        rec = by_rid.get(rid)
        if rec is None:
            add_bad["unknown_rid"] += 1
        elif rec["label"]["grade"] >= 2:
            add_bad["on_same_label"] += 1
        elif a.get("grade") != 2:
            add_bad["grade_not_2"] += 1
        else:
            dropped += G.quote_problem(rec, a.get("quote")) is not None
    rate = caught / scorable if scorable else None
    if dup or unknown or missing:
        reasons.append(f"coverage dup={dup} unknown={unknown} missing={missing}")
    if bad_verdict:
        reasons.append(f"bad_verdict={bad_verdict}")
    if add_bad:
        reasons.append("additions " + " ".join(f"{k}={v}" for k, v in sorted(add_bad.items())))
    if dropped > G.quote_allowance(len(additions)):
        reasons.append(
            f"addition quote_rejected {dropped} > allowance {G.quote_allowance(len(additions))}"
        )
    if scorable < G.CANARY_MIN_SCORABLE:
        reasons.append(f"canaries scorable {scorable} < {G.CANARY_MIN_SCORABLE}")
    elif rate is not None and rate < G.CANARY_CATCH_FLOOR:
        reasons.append(f"canary catch {rate:.3f} < {G.CANARY_CATCH_FLOOR}")
    return {
        "verdict": "FAIL" if reasons else "PASS",
        "reasons": reasons,
        "records_in": len(inputs),
        "records_out": len(outputs),
        "verdict_histogram": dict(sorted(hist.items())),
        "additions": len(additions),
        "additions_dropped_quote": dropped,
        "canaries_scorable": scorable,
        "canaries_caught": caught,
        "canary_catch_rate": None if rate is None else round(rate, 4),
    }


FINALS = ("SAME", "DIFFERENT", "EXCLUDED_DISPUTED", "POOL_DEFECT", "MISSING")


def consolidate(
    key: list[dict[str, Any]],
    pass1: dict[str, dict[str, Any]],
    second: dict[str, dict[str, Any]],
    pass2: dict[str, str],
    additions: set[str],
    quote_rejected: set[str],
) -> tuple[dict[str, str], dict[tuple[str, str, str], Counter]]:
    """Final label per DRAWN rid + counts by (draw, stratum, outcome); ANY disagreement -> EXCLUDED_DISPUTED. Refuses
    (SystemExit) when an admitted pass-1 grade >= 2 has no second-grade record."""
    final: dict[str, str] = {}
    lacking = 0
    for k in key:
        if k.get("canary"):
            continue
        rid = k["rid"]
        o1 = pass1.get(rid)
        if o1 is None:
            final[rid] = "MISSING"
            continue
        if o1.get("pool_defect"):
            final[rid] = "POOL_DEFECT"
            continue
        g1 = _grade(o1)
        v = pass2.get(rid)
        if g1 is None:
            final[rid] = "MISSING"
        elif rid in quote_rejected:
            final[rid] = "EXCLUDED_DISPUTED"
        elif g1 >= 2:
            if rid not in second:
                lacking += 1
                continue
            g2 = _grade(second[rid])
            final[rid] = "SAME" if g2 is not None and g2 >= 2 and v == "OK" else "EXCLUDED_DISPUTED"
        else:
            final[rid] = "DIFFERENT" if v == "OK" and rid not in additions else "EXCLUDED_DISPUTED"
    if lacking:
        raise SystemExit(f"refusing: {lacking} pass-1 grade >= 2 record(s) without a second grade")
    counts: dict[tuple[str, str, str], Counter] = defaultdict(Counter)
    for k in key:
        if not k.get("canary") and k["rid"] in final:
            counts[(k.get("draw", "-"), k.get("stratum", "-"), k.get("outcome", "-"))][
                final[k["rid"]]
            ] += 1
    return final, counts


def wilson(k: int, n: int) -> tuple[float, float]:
    """Two-sided Wilson 95 % interval (PLAN 4.4's convention)."""
    p = k / n
    den = 1 + Z * Z / n
    centre = p + Z * Z / (2 * n)
    half = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n))
    return (centre - half) / den, (centre + half) / den


def min_readable_n(bar: float = FALSE_SPLIT_BAR) -> int:
    """The power precondition: the smallest n whose zero-error Wilson upper bound is below the bar (73 at 0.05)."""
    n = 1
    while wilson(0, n)[1] >= bar:
        n += 1
    return n


def false_split_verdict(k: int, n: int, bar: float = FALSE_SPLIT_BAR) -> str:
    """PREREG r3 8.1 (Fable S4 MAJOR-3): NO READING only below the power precondition (n gold-SAME < min_readable_n);
    then PASS if the Wilson upper < bar, FAIL if the Wilson lower >= bar or the point rate >= bar, else INCONCLUSIVE."""
    if n < min_readable_n(bar):
        return "NO READING"
    lo, hi = wilson(k, n)
    if hi < bar:
        return "PASS"
    if lo >= bar or k / n >= bar:
        return "FAIL"
    return "INCONCLUSIVE"


def gated_verdict(k: int, n: int, unresolved_kept_apart: int, bar: float = FALSE_SPLIT_BAR) -> str:
    """The verdict on the decided frozen pairs (adjudication included), made one-way conservative over the pairs that stay
    EXCLUDED_DISPUTED after adjudication AND that the resolver KEPT APART (only those can be false splits; PREREG r4, Fable
    S4r2 MAJOR-N1): a PASS that would not survive counting every one of them as a false split reads INCONCLUSIVE."""
    base = false_split_verdict(k, n, bar)
    d = unresolved_kept_apart
    if base == "PASS" and d and false_split_verdict(k + d, n + d, bar) != "PASS":
        return "INCONCLUSIVE"
    return base


def guard_survival(n: int, bar: float = FALSE_SPLIT_BAR) -> int:
    """How many unresolved kept-apart pairs a ZERO-error PASS at n decided gold-SAME pairs survives (-1: no PASS at n)."""
    if false_split_verdict(0, n, bar) != "PASS":
        return -1
    d = 0
    while false_split_verdict(d + 1, n + d + 1, bar) == "PASS":
        d += 1
    return d


# ---------------------------------------------------------------------------
# prompts
# ---------------------------------------------------------------------------
ADJ_TEMPLATE = G.PROMPT_TEMPLATE.replace(
    "PASS 1 RATER PROMPT",
    "ADJUDICATION RATER PROMPT (pass-1 rubric; blind — no earlier grade is shown)",
)
SECOND_TEMPLATE = G.PROMPT_TEMPLATE.replace(
    "PASS 1 RATER PROMPT", "SECOND-GRADE RATER PROMPT (pass-1 rubric)"
)

AUDIT_TEMPLATE = """OI-193 RESOLUTION GOLD — {title} PROMPT — shard {shard:02d} of {n_shards}
(lane G1PREREG, session 136; NOT TO BE DISPATCHED before the OI-193 authoring PREREG tag)

You are one stateless {who}. Read ONLY the two files named below. Write ONLY the output file(s) named below.

RUBRIC (the instrument; read it fully; follow its "The target", "The grades" and "{section}" sections):
  {rubric}
  sha256 {rubric_sha}

INPUT ({n_records} records, one JSON object per line):
  {input}
  sha256 {input_sha}

Input record shape: the pass-1 record ({{"rid", "left": SIDE, "right": SIDE}}) plus "label": {{"grade": 0-3, "quote" (grade >= 2)}}
— the label you audit. You do not know who wrote it. Some records are planted checks.

OUTPUT — exactly one JSON object per input line, in any order, to:
  {output}
  {{"rid": "<copy>", "verdict": "OK" | "LABEL_WRONG" | "SPAN_UNREACHABLE" | "OTHER", "note": "<optional, <= 1 sentence>"}}
  Drop-only: never re-grade.
{additions_block}
HAND BACK COUNTS ONLY: lines received, records written, the verdict histogram{additions_count}. Never an rid, a verdict for a
named record, a quote or any input text.
"""

ADDITIONS_BLOCK = """ADDITIONS — a record whose label grade is 0 or 1 that you believe is genuinely the SAME entity: also write one line to
  {additions}
  {{"rid": "<copy>", "grade": 2, "quote": "<verbatim substring of that record's context/quotes, >= {qmin} characters, never a
  bare name>", "reason": "<= 1 sentence"}}
  Write the file even if it stays empty. An addition whose quote is rejected is dropped; more than max(3, 10 % of your
  additions) rejected addition quotes fail this WHOLE shard. An addition on a label graded 2 or 3 fails the shard.
"""


def write_prompts(
    out: Path, kind: str, shard_paths: list[Path], rubric: Path, repo_root: Path, deploy_root: Path
) -> list[Path]:
    pdir = out / "prompts"
    pdir.mkdir(parents=True, exist_ok=True)
    rub_rel = rubric.resolve().relative_to(repo_root.resolve())
    written = []
    for i, sp in enumerate(sorted(shard_paths)):
        rel_in = sp.resolve().relative_to(repo_root.resolve())
        out_rel = rel_in.with_name(rel_in.name.replace(".input.jsonl", ".output.jsonl"))
        common = {
            "shard": i,
            "n_shards": len(shard_paths),
            "rubric": deploy_root / rub_rel,
            "rubric_sha": G.sha256_file(rubric),
            "input": deploy_root / rel_in,
            "input_sha": G.sha256_file(sp),
            "n_records": sum(1 for x in sp.read_text(encoding="utf-8").splitlines() if x.strip()),
            "output": deploy_root / out_rel,
        }
        if kind in ("second", "adjudicate"):
            tpl = SECOND_TEMPLATE if kind == "second" else ADJ_TEMPLATE
            text = tpl.format(seed="-", qmin=G.QUOTE_MIN_CHARS, **common)
        else:
            add_rel = rel_in.with_name(rel_in.name.replace(".input.jsonl", ".additions.jsonl"))
            text = AUDIT_TEMPLATE.format(
                title="PASS 2 BLIND AUDIT",
                who="pass-2 auditor",
                section="Pass 2 — blind audit",
                additions_block=ADDITIONS_BLOCK.format(
                    additions=deploy_root / add_rel, qmin=G.QUOTE_MIN_CHARS
                ),
                additions_count=", the additions count",
                **common,
            )
        p = pdir / f"{kind}-shard-{i:02d}.prompt.txt"
        p.write_text(text, encoding="utf-8")
        written.append(p)
    return written


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _read(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _write(p: Path, rows: list[dict[str, Any]]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
        encoding="utf-8",
    )


def _out_of(inp: Path, suffix: str) -> Path:
    return inp.with_name(inp.name.replace(".input.jsonl", suffix))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--kind", choices=("second", "pass2"), required=True)
    b.add_argument(
        "--pass1-inputs",
        type=Path,
        nargs="+",
        required=True,
        help="pass-1 shard inputs (canary pool)",
    )
    b.add_argument("--pass1-keys", type=Path, nargs="+", required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--seed", default="s136-oi193-passes")
    b.add_argument("--rubric", type=Path, required=True)
    b.add_argument("--repo-root", type=Path, default=Path.cwd())
    b.add_argument("--deploy-root", type=Path, default=Path("/home/user/source/agentkm"))
    c = sub.add_parser("check")
    c.add_argument("--kind", choices=("pass2",), required=True)
    c.add_argument("--input", type=Path, required=True)
    c.add_argument("--key", type=Path, required=True)

    def _stage_args(k: argparse.ArgumentParser) -> None:
        k.add_argument("--pass1-inputs", type=Path, nargs="+", required=True)
        k.add_argument("--pass1-keys", type=Path, nargs="+", required=True)
        k.add_argument("--draw-names", nargs="+", required=True, help="one per --pass1-keys file")
        k.add_argument("--draw-seeds", nargs="+", required=True, help="one per --pass1-keys file")
        k.add_argument("--second-inputs", type=Path, nargs="*", default=[])
        k.add_argument("--second-key", type=Path, default=None)
        k.add_argument("--pass2-inputs", type=Path, nargs="*", default=[])
        k.add_argument("--pass2-key", type=Path, default=None)
        k.add_argument("--out", type=Path, required=True)

    k = sub.add_parser("consolidate")
    _stage_args(k)
    k.add_argument("--adjudication-input", type=Path, default=None)
    k.add_argument("--adjudication-key", type=Path, default=None)
    ab = sub.add_parser(
        "adjudicate-build",
        help="ONE blind adjudication shard over the disputed pairs (PREREG r4 5.5b)",
    )
    _stage_args(ab)
    ab.add_argument("--seed", default="s136-oi193-adjudicate")
    ab.add_argument("--rubric", type=Path, required=True)
    ab.add_argument("--repo-root", type=Path, default=Path.cwd())
    ab.add_argument("--deploy-root", type=Path, default=Path("/home/user/source/agentkm"))
    args = ap.parse_args(argv)

    if args.cmd == "check":
        inp, key = _read(args.input), _read(args.key)
        outs = _read(_out_of(args.input, ".output.jsonl"))
        add_p = _out_of(args.input, ".additions.jsonl")
        adds = _read(add_p) if add_p.exists() else []
        res = check_audit(inp, outs, adds, key)
        print(json.dumps(res, sort_keys=True))
        print(f"{args.kind.upper()} CHECK: {res['verdict']}")
        return 0 if res["verdict"] == "PASS" else 1

    key1 = [r for p in args.pass1_keys for r in _read(p)]
    p1_inputs = [_read(p) for p in args.pass1_inputs]

    def _pass1_pairs() -> list[tuple[list[dict], list[dict]]]:
        pairs = []
        for p, inp in zip(args.pass1_inputs, p1_inputs, strict=True):
            outs = _read(_out_of(p, ".pass1.output.jsonl"))
            res = G.check_shard(inp, outs, key1)
            if res["verdict"] != "PASS":
                raise SystemExit(
                    f"refusing: pass-1 shard {p.name} did not PASS ({'; '.join(res['reasons'])})"
                )
            pairs.append((inp, outs))
        return pairs

    if args.cmd == "build":
        pool = canary_pool(p1_inputs, key1)
        pairs = _pass1_pairs()
        recs = select_second(pairs, key1) if args.kind == "second" else select_pass2(pairs, key1)
        hist = grade_histogram([outs for _inp, outs in pairs])
        shards, key = build_shards(recs, pool, args.seed, kind=args.kind, grade_hist=hist)
        lo = args.out.resolve() / "local-only" / args.kind
        paths = []
        for i, sh in enumerate(shards):
            sp = lo / f"{args.kind}-shard-{i:02d}.input.jsonl"
            _write(sp, sh)
            paths.append(sp)
        _write(lo / f"{args.kind}-key.jsonl", key)
        ps = write_prompts(
            args.out.resolve(), args.kind, paths, args.rubric, args.repo_root, args.deploy_root
        )
        print(
            f"{args.kind} build shards {len(shards)} records {len(recs)} canaries "
            f"{sum(1 for x in key if x['canary'])} prompts {len(ps)}"
        )
        return 0

    # consolidate / adjudicate-build — every second-grade and pass-2 shard must have PASSED its check
    if not (len(args.draw_names) == len(args.draw_seeds) == len(args.pass1_keys)):
        raise SystemExit("refusing: --draw-names / --draw-seeds must align with --pass1-keys")
    pairs = _pass1_pairs()
    pass1 = {o["rid"]: o for _inp, outs in pairs for o in outs}
    rec_by = {r["rid"]: r for inp, _o in pairs for r in inp}
    quote_rej = {
        rid for rid, o in pass1.items() if rid in rec_by and G.quote_rejected(rec_by[rid], o)
    }
    second: dict[str, dict[str, Any]] = {}
    if args.second_inputs:
        k2 = _read(args.second_key)
        keyed = {x["rid"]: x for x in k2}
        for p in args.second_inputs:
            inp, outs = _read(p), _read(_out_of(p, ".output.jsonl"))
            if G.check_shard(inp, outs, k2)["verdict"] != "PASS":
                raise SystemExit(f"refusing: second-grade shard {p.name} did not PASS")
            by_in = {r["rid"]: r for r in inp}
            for o in outs:
                if not keyed.get(o["rid"], {}).get("canary"):
                    # a second grade whose quote is rejected cannot confirm SAME (it reads as a disagreement)
                    second[o["rid"]] = {"grade": 1} if G.quote_rejected(by_in[o["rid"]], o) else o
    pass2: dict[str, str] = {}
    additions: set[str] = set()
    if args.pass2_inputs:
        k3 = _read(args.pass2_key)
        keyed3 = {x["rid"]: x for x in k3}
        for p in args.pass2_inputs:
            inp, outs = _read(p), _read(_out_of(p, ".output.jsonl"))
            adds = _read(_out_of(p, ".additions.jsonl"))
            if check_audit(inp, outs, adds, k3)["verdict"] != "PASS":
                raise SystemExit(f"refusing: pass-2 shard {p.name} did not PASS")
            for o in outs:
                if not keyed3.get(o["rid"], {}).get("canary"):
                    pass2[o["rid"]] = o["verdict"]
            additions |= {a["rid"] for a in adds if not keyed3.get(a["rid"], {}).get("canary")}
    draw_of: dict[str, str] = {}
    identity = []
    for kp, name, seed in zip(args.pass1_keys, args.draw_names, args.draw_seeds, strict=True):
        rows = _read(kp)
        identity.append(
            {"draw": name, "seed": seed, "key_sha256": G.sha256_file(kp), "rows": len(rows)}
        )
        draw_of |= {r["rid"]: name for r in rows}
    key = [dict(k, draw=draw_of[k["rid"]]) for k in key1]
    stage1, _counts1 = consolidate(key, pass1, second, pass2, additions, quote_rej)
    out = args.out.resolve()
    if args.cmd == "adjudicate-build":
        disputed = [rec_by[r] for r in sorted(stage1) if stage1[r] == "EXCLUDED_DISPUTED"]
        shards, akey = build_adjudication(disputed, canary_pool(p1_inputs, key1), args.seed)
        lo = out / "local-only" / "adjudicate"
        sp = lo / "adjudicate-shard-00.input.jsonl"
        _write(sp, shards[0])
        _write(lo / "adjudicate-key.jsonl", akey)
        ps = write_prompts(out, "adjudicate", [sp], args.rubric, args.repo_root, args.deploy_root)
        print(
            f"adjudicate build disputed {len(disputed)} shards 1 canaries "
            f"{sum(1 for x in akey if x['canary'])} prompts {len(ps)}"
        )
        return 0
    final = stage1
    adjudicated = 0
    if args.adjudication_input:
        ka = _read(args.adjudication_key)
        inp, outs = (
            _read(args.adjudication_input),
            _read(_out_of(args.adjudication_input, ".output.jsonl")),
        )
        if G.check_shard(inp, outs, ka)["verdict"] != "PASS":
            raise SystemExit("refusing: the adjudication shard did not PASS")
        by_in = {r["rid"]: r for r in inp}
        keyed_a = {x["rid"]: x for x in ka}
        adj = {
            o["rid"]: o
            for o in outs
            if not keyed_a.get(o["rid"], {}).get("canary")
            and not G.quote_rejected(by_in[o["rid"]], o)
        }
        adjudicated = len(adj)
        final = adjudicate(key, stage1, pass1, second, pass2, additions, quote_rej, adj)
    counts: dict[tuple[str, str, str], Counter] = defaultdict(Counter)
    for kr in key:
        if not kr.get("canary") and kr["rid"] in final:
            counts[(kr["draw"], kr.get("stratum", "-"), kr.get("outcome", "-"))][
                final[kr["rid"]]
            ] += 1
    _write(
        out / "local-only" / "final-labels.jsonl",
        [{"rid": r, "final": f} for r, f in sorted(final.items())],
    )
    manifest = {
        "identity": identity,
        "stage1_disputed": sum(1 for v in stage1.values() if v == "EXCLUDED_DISPUTED"),
        "adjudicated_with_grade": adjudicated,
        "counts": {"|".join(k): dict(v) for k, v in sorted(counts.items())},
        "totals": dict(Counter(final.values())),
    }
    (out / "pack-manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        "consolidate "
        + " ".join(f"{f} {Counter(final.values()).get(f, 0)}" for f in FINALS)
        + f" (stage-1 disputed {manifest['stage1_disputed']}, adjudicated {adjudicated})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
