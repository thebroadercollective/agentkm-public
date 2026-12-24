"""R-136-27 (owner, session 136: option B) — the FM-G REPORT-ONLY class: pairs graded SEPARATELY, beside the result and
outside pass/fail (PREREG-w1-matcher revision 3 §5).

THE RULE (registered before any label; label-free): a real (non-canary) MATCH-stratum pair is report-only when BOTH sides'
value_raw carry a numeral and exactly ONE side carries a unit — `unit_one_side_only` — the predicate of lane TRACKB's
fold_probes._classify (eval/reports/session-136/lanes/trackb/fold_probes.py), pinned equal by
tests/unit/eval_tools/test_fact_match_report_only.py. Its subject is finding F-1 (value_state never checks a unit absent on
one side). The DRAW (draw_g.py) stamps `extra.report_only = RULE_ID` on each such pair in pairs.jsonl and lists the pair ids in
draw-manifest.json "report_only"; the READ (read_calibration.py) RE-DERIVES the set from the rows and REFUSES unless the
rows, the per-pair stamps and the manifest list all agree (a hand-edited flag refuses), then keeps the set out of every
gated table and prints their grades as a report-only sub-cell.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable

from fact_match_c0 import calib as c
from km.claims import fact_match as fm

RULE_ID = "unit_one_side_only"
STRATUM = "MATCH"


def _unit(v: str | None) -> str | None:
    q = fm._parse_quantity_raw(v or "")
    return (q[1] or "").strip().casefold() if q else None


def unit_one_side_only(a: str | None, b: str | None) -> bool:
    if not (fm.numbers(a or "") and fm.numbers(b or "")):
        return False
    return bool(_unit(a)) != bool(_unit(b))


def is_report_only(pair: dict) -> bool:
    return (
        not pair.get("canary")
        and pair.get("stratum") == STRATUM
        and unit_one_side_only(pair["row_a"].get("value_raw"), pair["row_b"].get("value_raw"))
    )


def flag_pairs(pairs: Iterable[dict]) -> list[str]:
    return sorted(p["pair_id"] for p in pairs if is_report_only(p))


def manifest_record(pairs: list[dict]) -> dict:
    ids = flag_pairs(pairs)
    by = {p["pair_id"]: p["language"] for p in pairs}
    langs = sorted({p["language"] for p in pairs})
    cnt = Counter(by[i] for i in ids)
    return {
        "rule": RULE_ID,
        "stratum": STRATUM,
        "ruling": "R-136-27 (owner, option B): graded separately, beside the result, outside pass/fail",
        "pair_ids": ids,
        "by_language": {lg: cnt.get(lg, 0) for lg in langs},
    }


def check_pack(pairs: list[dict], manifest: dict) -> set[str]:
    """The set of report-only pair ids, re-derived from the rows; REFUSES unless the per-pair stamps and the manifest
    list both equal it (and the rule id is the registered one)."""
    rec = manifest.get("report_only")
    if not isinstance(rec, dict) or rec.get("rule") != RULE_ID:
        raise c.CalibError(f"report-only: draw-manifest carries no {RULE_ID} record")
    derived = set(flag_pairs(pairs))
    stamped = {p["pair_id"] for p in pairs if (p.get("extra") or {}).get("report_only") == RULE_ID}
    listed = set(rec.get("pair_ids") or [])
    if stamped != derived:
        raise c.CalibError(
            f"report-only: pairs.jsonl stamps {len(stamped)} pairs but the rule derives {len(derived)} "
            f"(differ: {sorted(stamped ^ derived)[:3]})"
        )
    if listed != derived:
        raise c.CalibError(
            f"report-only: draw-manifest lists {len(listed)} pairs but the rule derives {len(derived)} "
            f"(differ: {sorted(listed ^ derived)[:3]})"
        )
    return derived


def split(pairs: list[dict], flagged: set[str]) -> tuple[list[dict], list[dict]]:
    gated = [p for p in pairs if p["pair_id"] not in flagged]
    held = [p for p in pairs if p["pair_id"] in flagged]
    return gated, held


def sub_cell(held: list[dict], labels: dict[str, dict], bars: dict) -> dict:
    """The report-only sub-cell: each held pair's binary-collapsed grade AND its raw same_fact grade (SAME / PARTIAL /
    DIFFERENT / CANNOT_TELL — Fable r4 MINOR-1: the PARTIAL share is what R-136-27 is about), per language — no bar, no
    verdict word."""
    by: dict[str, Counter] = defaultdict(Counter)
    raw: dict[str, Counter] = defaultdict(Counter)
    for p in held:
        lab = labels.get(p["pair_id"])
        by[p["language"]][c.collapse(p["task"], lab, bars)] += 1
        raw[p["language"]][str((lab or {}).get("same_fact"))] += 1
    return {
        "rule": RULE_ID,
        "gated": False,
        "n": len(held),
        "by_language": {lg: dict(v) for lg, v in sorted(by.items())},
        "same_fact_by_language": {lg: dict(v) for lg, v in sorted(raw.items())},
    }
