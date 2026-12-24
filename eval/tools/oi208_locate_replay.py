#!/usr/bin/env python3
"""OI-208 — offline replay of the locate cascade over the session-28 A/B gfail records.

WHAT THIS IS. D-IMPL-142 routed the OI-205 quoting gains into a code-only lever: a
punctuation-fold tier in ``_locate_quote``. This tool answers, with numbers and without
touching a model or the database, the two questions that decide whether the lever pays and
whether a v1.3 arm is still worth funding:

1. **Per run-arm** — of the grounding failures captured by ``ab_extract_driver``, how many
   would the NEW tier resolve, how many still fail, and in what classes?
2. **Per floor document** (grand-coulee ``401b3975``, post-quantum ``1e5fdb3c``) — what is
   the implied ``citation_fail_rate`` BEFORE and AFTER, on the deployed baseline (a0×3) and
   on the v1.2 arm (a3-r1)? That is the "does the punctuation tier dissolve the floor
   question" answer.

HOW IT IS SAFE. Read-only: it reads the run ``*.jsonl`` and the canon files under
``/srv/km/derived/canon``; it opens no database connection and calls no endpoint. Each
gfail record carries the attributed chunk's canon frame (``chunk_char_start`` /
``chunk_char_end``, inclusive), so the chunk text is reconstructed as a canon slice and the
PRODUCTION cascade functions are called on it — no re-implementation of the tiers here.

FALSE-RESCUE GUARD. A "rescue" is only counted when, in addition to the tier returning a
span, the recovered slice (a) is byte-exact ``chunk[start:end]``, (b) is UNIQUE in the
chunk under the same fold, and (c) folds to the same text as the model's quote. A span that
fails any of those is counted as a DEFECT, not a rescue, and is reported separately — a
silent false rescue is precisely the failure mode that would corrupt provenance, so it must
be loud. Ten recovered slices are printed with their quote-vs-slice diff for eyeball
verification.

USAGE
    python eval/tools/oi208_locate_replay.py \
        [--runs-root eval/reports/session-28/ab/runs] \
        [--out-dir eval/reports/session-29] [--arms a0-r1,a0-r2,a0-r3,a3-r1]
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "src") not in sys.path:
    sys.path.insert(0, str(REPO / "src"))

from km.claims.extract import (  # noqa: E402
    _punct_fold_locate,
    _punct_fold_view,
    _ws_insensitive_locate,
    _ws_stripped_locate,
)
from km.common.spanmap import read_canon_file  # noqa: E402

CANON_DIR = Path("/srv/km/derived/canon")
DEFAULT_ARMS = ("a0-r1", "a0-r2", "a0-r3", "a3-r1")
#: The two documents whose deployed-CFR floor D-IMPL-142's verdict turned on.
FLOOR_DOCS = {
    "401b3975": "grand-coulee",
    "1e5fdb3c": "post-quantum",
}


# ---------------------------------------------------------------------------------------
# baseline cascade — the CURRENT production ladder, i.e. WITHOUT the OI-208 tier
# ---------------------------------------------------------------------------------------


def _locate_baseline(chunk_text: str, quote: str) -> tuple[int, int] | None:
    """``_locate_quote`` as it stood BEFORE OI-208.

    Written out rather than imported so the replay compares two ladders even after the new
    tier is wired into ``_locate_quote``; the three tiers themselves are the production
    functions, so this cannot drift from them.
    """
    first = chunk_text.find(quote)
    if first != -1 and chunk_text.find(quote, first + 1) == -1:
        return first, first + len(quote)
    located = _ws_insensitive_locate(chunk_text, quote)
    if located is None:
        located = _ws_stripped_locate(chunk_text, quote)
    return located


def _fold_key(s: str) -> str:
    return _punct_fold_view(s)[0].strip()


def _fold_unique_in(chunk_text: str, slice_text: str) -> bool:
    """True iff ``slice_text``'s folded form occurs exactly once in the folded chunk."""
    folded_chunk = _punct_fold_view(chunk_text)[0]
    key = _fold_key(slice_text)
    if not key:
        return False
    first = folded_chunk.find(key)
    return first != -1 and folded_chunk.find(key, first + 1) == -1


def _diff_codepoints(a: str, b: str, limit: int = 6) -> str:
    out: list[str] = []
    for i in range(max(len(a), len(b))):
        ca = a[i] if i < len(a) else None
        cb = b[i] if i < len(b) else None
        if ca != cb:
            sa = f"{ca!r}=U+{ord(ca):04X}({unicodedata.category(ca)})" if ca else "<end>"
            sb = f"{cb!r}=U+{ord(cb):04X}({unicodedata.category(cb)})" if cb else "<end>"
            out.append(f"[{i}] {sa} vs {sb}")
            if len(out) >= limit:
                break
    return " ; ".join(out) if out else "(no positional diff)"


# ---------------------------------------------------------------------------------------
# per-document replay
# ---------------------------------------------------------------------------------------


@dataclass
class DocResult:
    run_tag: str
    doc: str
    doc_id: str
    doc_sha256: str
    raw_claims: int = 0
    grounding_failures_counter: int = 0
    cfr_reported: float = 0.0
    gfails_examined: int = 0
    already_resolved_by_current: int = 0
    rescued: int = 0
    defects: int = 0
    still_failing: int = 0
    rescued_by_class: Counter = field(default_factory=Counter)
    still_by_class: Counter = field(default_factory=Counter)
    still_reason: Counter = field(default_factory=Counter)
    samples: list[dict] = field(default_factory=list)
    defect_samples: list[dict] = field(default_factory=list)

    @property
    def cfr_after(self) -> float:
        gf = self.grounding_failures_counter - self.rescued
        return gf / self.raw_claims if self.raw_claims else 0.0


def _load_canon(sha: str, cache: dict[str, str]) -> str | None:
    if sha in cache:
        return cache[sha]
    path = CANON_DIR / f"{sha}.txt"
    if not path.exists():
        return None
    cache[sha] = read_canon_file(path)  # verbatim bytes (OI-641)
    return cache[sha]


def replay_doc(
    path: Path, canon_cache: dict[str, str], classes: set[str] | None
) -> DocResult | None:
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    if not records or records[0].get("record") != "manifest":
        return None
    man = records[0]
    canon = _load_canon(man["doc_sha256"], canon_cache)
    if canon is None:
        return None
    counters = man.get("counters", {})
    res = DocResult(
        run_tag=man["run_tag"],
        doc=path.stem,
        doc_id=man["doc_id"],
        doc_sha256=man["doc_sha256"],
        raw_claims=int(counters.get("raw_claims", 0)),
        grounding_failures_counter=int(counters.get("grounding_failures", 0)),
        cfr_reported=float(counters.get("citation_fail_rate", 0.0)),
    )
    for rec in records:
        if rec.get("record") != "gfail":
            continue
        cls = rec["cls"]
        if classes is not None and cls not in classes:
            continue
        quote = rec["quote"]
        # ``chunk_char_end`` is INCLUSIVE (extract.py's crosses-check uses ``cend + 1``).
        chunk_text = canon[rec["chunk_char_start"] : rec["chunk_char_end"] + 1]
        res.gfails_examined += 1
        if _locate_baseline(chunk_text, quote) is not None:
            # The chunk frame reconstructed from canon differs from the one the model saw
            # (should not happen — the chunker slices canon). Counted, never a rescue.
            res.already_resolved_by_current += 1
            continue
        located = _punct_fold_locate(chunk_text, quote)
        if located is None:
            res.still_failing += 1
            res.still_by_class[cls] += 1
            folded_chunk = _punct_fold_view(chunk_text)[0]
            key = _fold_key(quote)
            if not key:
                res.still_reason["folds-to-empty"] += 1
            elif folded_chunk.find(key) == -1:
                res.still_reason["absent-after-fold"] += 1
            else:
                res.still_reason["non-unique-after-fold"] += 1
            continue
        start, end = located
        recovered = chunk_text[start:end]
        # ---- false-rescue guard (all three must hold) -----------------------------
        exact = chunk_text[start:end] == recovered
        unique = _fold_unique_in(chunk_text, recovered)
        same_text = _fold_key(recovered) == _fold_key(quote)
        if not (exact and unique and same_text):
            res.defects += 1
            if len(res.defect_samples) < 10:
                res.defect_samples.append(
                    {
                        "cls": cls,
                        "quote": quote,
                        "recovered": recovered,
                        "byte_exact": exact,
                        "unique": unique,
                        "same_folded_text": same_text,
                    }
                )
            continue
        res.rescued += 1
        res.rescued_by_class[cls] += 1
        if len(res.samples) < 10:
            res.samples.append(
                {
                    "cls": cls,
                    "quote": quote,
                    "recovered_slice": recovered,
                    "canon_start": rec["chunk_char_start"] + start,
                    "canon_end": rec["chunk_char_start"] + end,
                    "codepoint_diff": _diff_codepoints(quote, recovered),
                }
            )
    return res


# ---------------------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------------------


def _fmt_counter(c: Counter) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(c.items(), key=lambda kv: -kv[1])) or "—"


def build_report(results: list[DocResult]) -> tuple[dict[str, Any], str]:
    by_arm: dict[str, list[DocResult]] = defaultdict(list)
    for r in results:
        by_arm[r.run_tag].append(r)

    payload: dict[str, Any] = {
        "tool": "eval/tools/oi208_locate_replay.py",
        "arms": {},
        "floor_docs": {},
    }
    lines: list[str] = [
        "# OI-208 — punctuation-fold locate tier: offline replay evidence",
        "",
        "Offline re-adjudication of every grounding failure captured by the session-28 A/B",
        "runs under (a) the CURRENT production cascade and (b) current + the OI-208",
        "punctuation-fold tier. No endpoints, no DB. Chunk frames are reconstructed from",
        "`/srv/km/derived/canon/<doc_sha256>.txt`; the tiers themselves are the production",
        "functions in `src/km/claims/extract.py`.",
        "",
        "A rescue is counted ONLY if the recovered span is byte-exact, unique under the fold,",
        "and folds to the same text as the model's quote. Anything else is a DEFECT (loud).",
        "",
        "## Per run-arm",
        "",
        "| arm | gfails examined | rescued by new tier | still failing | defects | rescue rate |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for arm in sorted(by_arm):
        docs = by_arm[arm]
        ex = sum(d.gfails_examined for d in docs)
        rs = sum(d.rescued for d in docs)
        sf = sum(d.still_failing for d in docs)
        df = sum(d.defects for d in docs)
        lines.append(
            f"| {arm} | {ex} | {rs} | {sf} | {df} | {rs / ex:.1%} |"
            if ex
            else f"| {arm} | 0 | 0 | 0 | 0 | — |"
        )
        rc: Counter = Counter()
        sc: Counter = Counter()
        sr: Counter = Counter()
        for d in docs:
            rc.update(d.rescued_by_class)
            sc.update(d.still_by_class)
            sr.update(d.still_reason)
        payload["arms"][arm] = {
            "docs": len(docs),
            "gfails_examined": ex,
            "rescued": rs,
            "still_failing": sf,
            "defects": df,
            "already_resolved_by_current_cascade": sum(d.already_resolved_by_current for d in docs),
            "rescued_by_class": dict(rc),
            "still_failing_by_class": dict(sc),
            "still_failing_reason": dict(sr),
        }
    lines += ["", "### Per-class breakdown", ""]
    for arm in sorted(by_arm):
        a = payload["arms"][arm]
        lines += [
            f"**{arm}** — rescued: {_fmt_counter(Counter(a['rescued_by_class']))}",
            f"  · still failing: {_fmt_counter(Counter(a['still_failing_by_class']))}",
            f"  · why still failing: {_fmt_counter(Counter(a['still_failing_reason']))}",
            "",
        ]

    # ---- floor documents ---------------------------------------------------------
    lines += [
        "## Floor documents — implied per-doc citation_fail_rate",
        "",
        "`cfr_after = (grounding_failures - rescued) / raw_claims`, using the arm's own",
        "doc counters. D-IMPL-142's floor rule compared the v1.2 arm's CFR against the",
        "deployed baseline band; both sides move here, so read the DELTA, not one column.",
        "",
        "| doc | arm | raw_claims | gfails | CFR before | rescued | CFR after | Δ |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for key, name in FLOOR_DOCS.items():
        rows = [r for r in results if key in r.doc or r.doc_id.startswith(key)]
        payload["floor_docs"][name] = []
        for r in sorted(rows, key=lambda r: r.run_tag):
            before = r.cfr_reported
            after = r.cfr_after
            lines.append(
                f"| {name} | {r.run_tag} | {r.raw_claims} | {r.grounding_failures_counter} | "
                f"{before:.4f} | {r.rescued} | {after:.4f} | {after - before:+.4f} |"
            )
            payload["floor_docs"][name].append(
                {
                    "arm": r.run_tag,
                    "doc": r.doc,
                    "raw_claims": r.raw_claims,
                    "grounding_failures": r.grounding_failures_counter,
                    "cfr_before": before,
                    "rescued": r.rescued,
                    "cfr_after": after,
                    "delta": after - before,
                    "gfails_examined": r.gfails_examined,
                    "still_failing": r.still_failing,
                    "defects": r.defects,
                    "still_failing_reason": dict(r.still_reason),
                }
            )
    # baseline band vs v1.2, after the tier
    lines += ["", "### Verdict inputs", ""]
    for key, name in FLOOR_DOCS.items():
        rows = [r for r in results if key in r.doc or r.doc_id.startswith(key)]
        base = [r for r in rows if r.run_tag.startswith("a0")]
        arm = [r for r in rows if r.run_tag == "a3-r1"]
        if base and arm:
            b_before = [r.cfr_reported for r in base]
            b_after = [r.cfr_after for r in base]
            a_before = arm[0].cfr_reported
            a_after = arm[0].cfr_after
            lines.append(
                f"- **{name}** — baseline band {min(b_before):.4f}–{max(b_before):.4f} → "
                f"{min(b_after):.4f}–{max(b_after):.4f}; v1.2 {a_before:.4f} → {a_after:.4f}; "
                f"crossing after tier: **{'YES' if a_after > max(b_after) else 'NO'}**"
            )
            payload["floor_docs"][name + "_verdict"] = {
                "baseline_band_before": [min(b_before), max(b_before)],
                "baseline_band_after": [min(b_after), max(b_after)],
                "v12_before": a_before,
                "v12_after": a_after,
                "still_crosses_floor_after_tier": bool(a_after > max(b_after)),
            }

    # ---- spot checks -------------------------------------------------------------
    lines += ["", "## Spot check — 10 recovered slices (quote vs byte-exact canon slice)", ""]
    shown = 0
    payload["spot_checks"] = []
    for r in results:
        for s in r.samples:
            if shown >= 10:
                break
            lines += [
                f"{shown + 1}. `{r.run_tag}` / {r.doc} / class `{s['cls']}`",
                f"   - quote : `{s['quote'][:180]}`",
                f"   - slice : `{s['recovered_slice'][:180]}`",
                f"   - diff  : {s['codepoint_diff']}",
            ]
            payload["spot_checks"].append({"run_tag": r.run_tag, "doc": r.doc, **s})
            shown += 1
        if shown >= 10:
            break

    all_defects = [d for r in results for d in r.defect_samples]
    payload["defect_samples"] = all_defects
    lines += ["", "## Defects (false rescues) — must be zero", ""]
    if not all_defects:
        lines.append("None. Every rescue was byte-exact, unique under the fold, and folded to the")
        lines.append("same text as the model's quote.")
    else:
        for d in all_defects[:10]:
            lines.append(f"- {d}")
    lines.append("")
    return payload, "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs-root", default=str(REPO / "eval/reports/session-28/ab/runs"))
    ap.add_argument("--arms", default=",".join(DEFAULT_ARMS))
    ap.add_argument("--out-dir", default=str(REPO / "eval/reports/session-29"))
    # ⚠ This default PREDATES the session-59 OI-162 precedence fix in
    # `eval/tools/ab_extract_driver.py`. Post-fix runs no longer label a canon-located
    # mis-attribution `table-region(not-located)`; they classify it `cross-chunk`, which this
    # default filter SKIPS. Historical replays are unaffected — this tool reads the persisted
    # `cls` off an existing run and never re-classifies — but pass `--classes all` (or add
    # `cross-chunk`) when replaying a post-fix run, or the class silently drops out.
    ap.add_argument(
        "--classes",
        default="not-in-canon,table-region(not-located)",
        help="comma-separated gfail classes to examine; 'all' for every class",
    )
    args = ap.parse_args(argv)

    classes = None if args.classes == "all" else set(args.classes.split(","))
    canon_cache: dict[str, str] = {}
    results: list[DocResult] = []
    for arm in args.arms.split(","):
        root = Path(args.runs_root) / arm
        if not root.is_dir():
            print(f"WARN: missing run dir {root}", file=sys.stderr)
            continue
        for path in sorted(root.glob("*.jsonl")):
            if path.name.startswith("campaign"):
                continue
            res = replay_doc(path, canon_cache, classes)
            if res is None:
                print(f"WARN: skipped {path} (no manifest or no canon)", file=sys.stderr)
                continue
            results.append(res)

    payload, md = build_report(results)
    payload["inputs"] = {
        "runs_root": args.runs_root,
        "arms": args.arms.split(","),
        "classes": sorted(classes) if classes else "all",
        "docs_replayed": len(results),
    }
    payload["per_doc"] = [
        {
            "run_tag": r.run_tag,
            "doc": r.doc,
            "gfails_examined": r.gfails_examined,
            "rescued": r.rescued,
            "still_failing": r.still_failing,
            "defects": r.defects,
            "cfr_before": r.cfr_reported,
            "cfr_after": r.cfr_after,
        }
        for r in results
    ]
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "oi208-replay.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    (out / "oi208-replay.md").write_text(md)
    print(md)
    total_defects = sum(r.defects for r in results)
    if total_defects:
        print(f"\nFAIL: {total_defects} false rescues — see the report.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
