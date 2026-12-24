#!/usr/bin/env python3
"""FC-2 demonstration scorer (PREREG ``eval/packs/fc2/PREREG-fc2.md``) — CLASS-based, counts only.

Reads a run root written by ``eval/tools/fc2_demo.py``. A run log with a VOID, or a run set
other than the four pre-registered runs (v1a, v2a, v1b, v2b), is REFUSED, never scored.

Per figure and run:
  * ``dlang`` = ``km.ingest.langdetect.caption_language(description)`` — the FC-1 production
    label rule (a classifier LABEL: a language code, ``mixed`` or ``und``). Every code the
    labeller emits is reported by key; a code other than ru/en/mixed/und is reported as
    ``other-<code>``, never merged into one bucket (Fable r1 NIT-1).
  * ``dclass`` = the stage's OWN disposition (``refused:<reason>`` / ``withheld:scaffold`` /
    ``withheld:furniture`` / ``accepted``), carried by the driver.
No LLM output is ever compared with any other text (OI-487).

Readings: (i) dlang per stratum per run; (ii) dclass per stratum per run + the paired transition
tables v1a->v2a, v1b->v2b and the noise pair v1a->v1b; (iii) refusals by reason per run. Report-
only context: finish_reason == "length" per run, description character length (median), C.

Expectation lines X1/X2/X3a/X3b (:func:`rule`), each MET / NOT MET; margins are pre-registered
CONVENTIONS. This is lane FC2 probe p05's arithmetic, pinned equal to it by test.

Usage: python eval/tools/fc2_score.py --run-root DIR [--out DIR/score.json]
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
RUNS = ("v1a", "v1b", "v2a", "v2b")
#: PREREG §3/§5: the EXECUTION order (X3b's noise reasoning rests on it); any other is refused.
PINNED_ORDER = ("v1a", "v2a", "v1b", "v2b")
STRATA = ("A", "B", "C", "D")
REPORTED_LANGS = ("ru", "en", "mixed", "und")


def bars(n: dict[str, int]) -> dict[str, int]:
    return {
        "A_v2_ru_min": math.ceil(0.8 * n["A"]),
        "A_v1_ru_max": math.floor(0.2 * n["A"]),
        "B_v2_ru_min": math.ceil(0.8 * n["B"]),
        "B_v1_ru_max": math.floor(0.2 * n["B"]),
        "D_v2_en_min": n["D"] - 1,
    }


def rule(runs: dict[str, list[dict]], n: dict[str, int]) -> dict[str, bool]:
    """``runs[run]`` = rows {path, stratum, dlang, dclass}; run in v1a v1b v2a v2b."""
    b = bars(n)

    def cnt(run: str, s: str, lang: str) -> int:
        return sum(1 for r in runs[run] if r["stratum"] == s and r["dlang"] == lang)

    def refused(run: str) -> int:
        return sum(1 for r in runs[run] if r["dclass"].startswith("refused:"))

    def diff(x: str, y: str) -> int:
        cx = {r["path"]: r["dclass"] for r in runs[x]}
        return sum(1 for r in runs[y] if cx[r["path"]] != r["dclass"])

    out = {}
    for s in ("A", "B"):
        out[f"X1_{s}"] = all(
            cnt(r, s, "ru") >= b[f"{s}_v2_ru_min"] for r in ("v2a", "v2b")
        ) and all(cnt(r, s, "ru") <= b[f"{s}_v1_ru_max"] for r in ("v1a", "v1b"))
    out["X2_D"] = all(cnt(r, "D", "en") >= b["D_v2_en_min"] for r in ("v2a", "v2b"))
    m1 = (refused("v1a") + refused("v1b")) / 2
    m2 = (refused("v2a") + refused("v2b")) / 2
    out["X3a_refusals"] = m2 <= m1 + max(2, abs(refused("v1a") - refused("v1b")))
    move = (diff("v1a", "v2a") + diff("v1b", "v2b")) / 2
    out["X3b_stability"] = move <= diff("v1a", "v1b") + 3
    return out


def lang_key(code: str) -> str:
    return code if code in REPORTED_LANGS else f"other-{code}"


def label_rows(rows: list[dict], cfg: dict) -> list[dict]:
    from km.ingest.langdetect import caption_language, stage_params

    params = stage_params(cfg)
    return [
        {**r, "dlang": lang_key(caption_language(r.get("description") or "", cfg, params=params))}
        for r in rows
    ]


def transitions(runs: dict[str, list[dict]], x: str, y: str) -> dict[str, int]:
    cx = {r["path"]: r["dclass"] for r in runs[x]}
    return dict(sorted(Counter(f"{cx[r['path']]}->{r['dclass']}" for r in runs[y]).items()))


def score(rows: list[dict], run_log: dict) -> dict[str, Any]:
    """Counts-only score of a labelled run (rows already carry ``dlang``)."""
    if run_log.get("void"):
        raise SystemExit(f"fc2_score: REFUSED — the run is VOID: {run_log['void']}")
    order = [r.get("run") for r in run_log.get("runs", [])]
    if order != list(PINNED_ORDER):
        raise SystemExit(
            f"fc2_score: REFUSED — run order {order} is not the pinned {list(PINNED_ORDER)}"
        )
    runs: dict[str, list[dict]] = {r: [] for r in RUNS}
    for row in rows:
        if row["run"] not in runs:
            raise SystemExit(f"fc2_score: REFUSED — unexpected run {row['run']!r}")
        runs[row["run"]].append(row)
    sizes = {r: len(v) for r, v in runs.items()}
    if len(set(sizes.values())) != 1 or not sizes["v1a"]:
        raise SystemExit(f"fc2_score: REFUSED — run sizes differ or are empty: {sizes}")
    n = dict(Counter(r["stratum"] for r in runs["v1a"]))
    out: dict[str, Any] = {"n_by_stratum": dict(sorted(n.items())), "bars": bars(n)}
    out["i_dlang|run|stratum|lang"] = {
        run: dict(sorted(Counter(f"{r['stratum']}|{r['dlang']}" for r in v).items()))
        for run, v in runs.items()
    }
    out["ii_dclass|run|stratum|class"] = {
        run: dict(sorted(Counter(f"{r['stratum']}|{r['dclass']}" for r in v).items()))
        for run, v in runs.items()
    }
    out["ii_transitions"] = {
        "v1a->v2a": transitions(runs, "v1a", "v2a"),
        "v1b->v2b": transitions(runs, "v1b", "v2b"),
        "v1a->v1b(noise)": transitions(runs, "v1a", "v1b"),
    }
    out["iii_refused|run|reason"] = {
        run: dict(
            sorted(Counter(r["dclass"] for r in v if r["dclass"].startswith("refused:")).items())
        )
        for run, v in runs.items()
    }
    out["report_only"] = {
        "finish_length|run": {
            run: sum(1 for r in v if r.get("finish_reason") == "length") for run, v in runs.items()
        },
        "desc_chars_median|run": {
            run: statistics.median(len(r.get("description") or "") for r in v)
            for run, v in runs.items()
        },
    }
    out["expectation_lines"] = {k: ("MET" if v else "NOT MET") for k, v in rule(runs, n).items()}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    log = json.loads((a.run_root / "run_log.json").read_text())
    if log.get("mode") != "run":
        raise SystemExit("fc2_score: REFUSED — not a demonstration run (rehearsal or other)")
    rows = [
        json.loads(line)
        for line in (a.run_root / "local-only/figures.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    cfg = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    out = score(label_rows(rows, cfg), log)
    text = json.dumps(out, indent=1, sort_keys=True)
    (a.out or a.run_root / "score.json").write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
