"""Lane A3 offline demonstration — the DETERMINISTIC readings (W8-2 step 4, D-IMPL-191).

Three readings, each computed over the lane-A3 subset for THREE legs:

* ``run1``   — `eval/reports/session-84/surge/run1/grade` (the selection substrate),
* ``repeat`` — `…/run1/grade-repeat`, the NO-FIX CONTROL (Fable MAJOR-3: the subset was
  selected on run 1's outcome, so regression to the mean is real — **the effect is
  demo − repeat, never demo − run1**),
* ``demo``   — this lane's run of the same items on the composer-v4 bundle.

The readings (plan §2 lane A3):

1. **chunk-cite share on the H1 slice** — the share of items whose answer cites ≥ 1 chunk
   (`citecheck.chunk_cites >= 1`).
2. **evidence coverage on the H3 slice** — pooled `Σ evidence_hits / Σ evidence_total`, and
   the per-item mean of `hits/total`.
3. **the H5 over-abstention proxy on the ANSWERABLE slices (Fable MAJOR-4)** — answerable
   items with `cited_ids == ∅` and NOT `post_check.zero_assertion`. `false_abstention` mints
   only on the byte-template, which a prompt clause cannot cause; a model-worded "the sources
   do not cover this" cites nothing and lands in `retrieval_miss`, so THIS is the reading a
   rise in over-abstention shows up in. A rise on the demo leg against the repeat control is
   the STOP for the H5 clause.

Two folds from the lane's own Fable review:

* **MAJOR-1** — the H1 slice is selected on ``chunk_cites == 0`` with NO answerability
  filter, so it pools items where citing a chunk is not the goal. The H1 reading is
  therefore SPLIT by ``answerable``; the pooled row is kept for continuity, and the
  unanswerable H1 ids are written to the JSON as a named risk row for the controller's
  blind grading.
* **MAJOR-2** — the over-abstention proxy (``cited_ids == ∅``) sits at its floor under
  these arms' real emissions (0-1 of 96): an over-abstaining answer on this stack normally
  states the gap BESIDE a partial cited answer (rule 5). Two additional deterministic rows
  read that shape with the committed non-model predicate
  :func:`km.retrieval.post_checks.has_framing_sentence` — the same ``_is_framing`` that
  exempts a rule-4 sentence from ``citation_strip``.

Plus **MINOR-4**: the plan's third named deterministic reading, the TEMPLATE-abstention
count on the answerable slice (``post_check.empty_selection``, the ``false_abstention``
guard's own minting condition).

Everything here is REPORT-ONLY (D-IMPL-278 decision 1): no bar, no PASS/FAIL, no gate row.
The writer prints the run-1 column and the control column beside every demo number and never
computes a verdict.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.retrieval.post_checks import has_framing_sentence

__all__ = ["LegReadings", "leg_readings", "render_markdown", "main"]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


@dataclass(frozen=True)
class LegReadings:
    """One leg's three readings over the subset. Counts, never verdicts."""

    label: str
    h1_n: int
    h1_with_chunk_cite: int
    h3_n: int
    h3_hits: int
    h3_total: int
    h3_mean_coverage: float | None
    answerable_n: int
    answerable_no_cites: int
    # Fable MAJOR-1: the H1 slice split by answerability
    h1_answerable_n: int
    h1_answerable_with_chunk_cite: int
    h1_unanswerable_n: int
    h1_unanswerable_with_chunk_cite: int
    # Fable MAJOR-2: the framing-sentence rows (the proxy's floor is 0-1/96)
    answerable_with_framing: int
    unanswerable_n: int
    unanswerable_with_framing: int
    unanswerable_with_any_cite: int
    # Fable MINOR-4: the plan's template-abstention reading
    answerable_template_abstentions: int

    @property
    def h1_share(self) -> float | None:
        return None if not self.h1_n else self.h1_with_chunk_cite / self.h1_n

    @property
    def h3_pooled(self) -> float | None:
        return None if not self.h3_total else self.h3_hits / self.h3_total

    @property
    def answerable_no_cites_share(self) -> float | None:
        return None if not self.answerable_n else self.answerable_no_cites / self.answerable_n

    @property
    def h1_answerable_share(self) -> float | None:
        if not self.h1_answerable_n:
            return None
        return self.h1_answerable_with_chunk_cite / self.h1_answerable_n

    @property
    def h1_unanswerable_share(self) -> float | None:
        if not self.h1_unanswerable_n:
            return None
        return self.h1_unanswerable_with_chunk_cite / self.h1_unanswerable_n

    @property
    def answerable_framing_share(self) -> float | None:
        return None if not self.answerable_n else self.answerable_with_framing / self.answerable_n

    @property
    def unanswerable_framing_share(self) -> float | None:
        if not self.unanswerable_n:
            return None
        return self.unanswerable_with_framing / self.unanswerable_n

    @property
    def unanswerable_any_cite_share(self) -> float | None:
        if not self.unanswerable_n:
            return None
        return self.unanswerable_with_any_cite / self.unanswerable_n

    def as_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "h1": {
                "n": self.h1_n,
                "with_chunk_cite": self.h1_with_chunk_cite,
                "share": self.h1_share,
                "answerable": {
                    "n": self.h1_answerable_n,
                    "with_chunk_cite": self.h1_answerable_with_chunk_cite,
                    "share": self.h1_answerable_share,
                },
                "unanswerable": {
                    "n": self.h1_unanswerable_n,
                    "with_chunk_cite": self.h1_unanswerable_with_chunk_cite,
                    "share": self.h1_unanswerable_share,
                },
            },
            "h3": {
                "n": self.h3_n,
                "evidence_hits": self.h3_hits,
                "evidence_total": self.h3_total,
                "pooled_coverage": self.h3_pooled,
                "mean_item_coverage": self.h3_mean_coverage,
            },
            "h5_over_abstention_proxy": {
                "answerable_n": self.answerable_n,
                "cited_ids_empty_not_zero_assertion": self.answerable_no_cites,
                "share": self.answerable_no_cites_share,
                "floor_note": (
                    "structural floor 0-1 of 96 under these arms' real emissions — "
                    "read the framing-sentence rows beside it (Fable MAJOR-2)"
                ),
            },
            "framing_sentences": {
                "answerable_n": self.answerable_n,
                "answerable_with_framing": self.answerable_with_framing,
                "answerable_share": self.answerable_framing_share,
                "unanswerable_n": self.unanswerable_n,
                "unanswerable_with_framing": self.unanswerable_with_framing,
                "unanswerable_share": self.unanswerable_framing_share,
                "unanswerable_with_any_cite": self.unanswerable_with_any_cite,
                "unanswerable_any_cite_share": self.unanswerable_any_cite_share,
            },
            "template_abstentions_answerable": self.answerable_template_abstentions,
        }


def leg_readings(
    *,
    label: str,
    citecheck: list[dict[str, Any]],
    raw: list[dict[str, Any]],
    h1_ids: set[str],
    h3_ids: set[str],
    answerable_ids: set[str],
    unanswerable_ids: set[str] | None = None,
) -> LegReadings:
    cc = {c["unit_id"]: c for c in citecheck if c.get("unit_id")}
    raw_by_id = {r["unit_id"]: r for r in raw if r.get("unit_id")}
    zero_assertion = {
        u: bool((r.get("post_check") or {}).get("zero_assertion")) for u, r in raw_by_id.items()
    }
    template = {
        u: bool((r.get("post_check") or {}).get("empty_selection")) for u, r in raw_by_id.items()
    }

    def framing(unit_id: str) -> bool:
        rec = raw_by_id.get(unit_id)
        return bool(rec) and has_framing_sentence(rec.get("markdown") or "")

    h1 = [cc[u] for u in sorted(h1_ids) if u in cc]
    h3 = [cc[u] for u in sorted(h3_ids) if u in cc]
    ans = [u for u in sorted(answerable_ids) if u in cc]
    unans = [u for u in sorted(unanswerable_ids or ()) if u in cc]

    h1_ans = [u for u in sorted(h1_ids) if u in cc and u in answerable_ids]
    h1_unans = [u for u in sorted(h1_ids) if u in cc and u not in answerable_ids]

    def has_chunk_cite(unit_id: str) -> bool:
        return (cc[unit_id].get("chunk_cites") or 0) >= 1

    covs = [
        (c.get("evidence_hits") or 0) / c["evidence_total"]
        for c in h3
        if (c.get("evidence_total") or 0) > 0
    ]
    no_cites = sum(
        1 for u in ans if not (cc[u].get("cited_ids") or []) and not zero_assertion.get(u, False)
    )
    return LegReadings(
        label=label,
        h1_n=len(h1),
        h1_with_chunk_cite=sum(1 for c in h1 if (c.get("chunk_cites") or 0) >= 1),
        h3_n=len(h3),
        h3_hits=sum(c.get("evidence_hits") or 0 for c in h3),
        h3_total=sum(c.get("evidence_total") or 0 for c in h3),
        h3_mean_coverage=(sum(covs) / len(covs)) if covs else None,
        answerable_n=len(ans),
        answerable_no_cites=no_cites,
        h1_answerable_n=len(h1_ans),
        h1_answerable_with_chunk_cite=sum(1 for u in h1_ans if has_chunk_cite(u)),
        h1_unanswerable_n=len(h1_unans),
        h1_unanswerable_with_chunk_cite=sum(1 for u in h1_unans if has_chunk_cite(u)),
        answerable_with_framing=sum(1 for u in ans if framing(u)),
        unanswerable_n=len(unans),
        unanswerable_with_framing=sum(1 for u in unans if framing(u)),
        unanswerable_with_any_cite=sum(1 for u in unans if cc[u].get("cited_ids")),
        answerable_template_abstentions=sum(1 for u in ans if template.get(u, False)),
    )


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x:.4f}"


def render_markdown(legs: list[LegReadings], *, meta: dict[str, Any]) -> str:
    run1, repeat, demo = legs
    lines = [
        "# Lane A3 — offline demonstration, the DETERMINISTIC readings",
        "",
        "**Report-only** (D-IMPL-278 decision 1): no bar, no PASS/FAIL, no `km.strata_gates` row.",
        "Labelled `demonstration`, never a paired run (§1 rule 4): the subset is selected on",
        "run 1's outcome and scored against run 1's own grades for the same items.",
        "",
        "**Read the CONTROL column, not run 1** (Fable MAJOR-3): the subset was selected on run 1's",
        "outcome, so regression to the mean is real. The effect of the fix is `demo − repeat`.",
        "",
        f"- subset: `{meta['subset_path']}` (n = {meta['subset_n']}; "
        f"H1 {meta['counts']['h1_page_only']} / H3 {meta['counts']['h3_multi_doc']} / "
        f"H5 {meta['counts']['h5_unanswerable']}, unioned and deduped)",
        f"- run 1: `{meta['run1_root']}` · control: `{meta['repeat_root']}` · "
        f"demo: `{meta['demo_root']}`",
        f"- pack sha256 `{meta['pack_sha256']}` · subset sha256 `{meta['subset_sha256']}`",
        f"- written {meta['utc']}",
        "",
        "| reading | run 1 | repeat (control) | demo (v4) | demo − repeat |",
        "|---|---|---|---|---|",
    ]

    def row(name: str, get, fmt=_pct) -> str:
        a, b, c = get(run1), get(repeat), get(demo)
        delta = "—" if (b is None or c is None) else f"{c - b:+.4f}"
        return f"| {name} | {fmt(a)} | {fmt(b)} | {fmt(c)} | {delta} |"

    lines.append(
        row(
            f"**H1 chunk-cite share, ANSWERABLE (n = {demo.h1_answerable_n})**",
            lambda leg: leg.h1_answerable_share,
        )
    )
    lines.append(
        row(
            f"H1 chunk-cite share, UNANSWERABLE (n = {demo.h1_unanswerable_n})",
            lambda leg: leg.h1_unanswerable_share,
        )
    )
    lines.append(row(f"H1 chunk-cite share, pooled (n = {demo.h1_n})", lambda leg: leg.h1_share))
    lines.append(
        row(
            f"H3 pooled evidence coverage (n = {demo.h3_n})",
            lambda leg: leg.h3_pooled,
        )
    )
    lines.append(row("H3 mean per-item coverage", lambda leg: leg.h3_mean_coverage))
    lines.append(
        row(
            f"H5 proxy: answerable with no cites, share (n = {demo.answerable_n})",
            lambda leg: leg.answerable_no_cites_share,
        )
    )
    lines.append(
        row(
            f"**H5: answerable with a rule-4 FRAMING sentence (n = {demo.answerable_n})**",
            lambda leg: leg.answerable_framing_share,
        )
    )
    lines.append(
        row(
            f"H5: unanswerable with a rule-4 FRAMING sentence (n = {demo.unanswerable_n})",
            lambda leg: leg.unanswerable_framing_share,
        )
    )
    lines.append(
        row(
            f"H5: unanswerable citing anything (n = {demo.unanswerable_n})",
            lambda leg: leg.unanswerable_any_cite_share,
        )
    )
    lines += [
        "",
        "Raw counts:",
        "",
        "| reading | run 1 | repeat (control) | demo (v4) |",
        "|---|---|---|---|",
        f"| H1 items citing ≥ 1 chunk | {run1.h1_with_chunk_cite}/{run1.h1_n} | "
        f"{repeat.h1_with_chunk_cite}/{repeat.h1_n} | {demo.h1_with_chunk_cite}/{demo.h1_n} |",
        f"| H3 Σ evidence_hits / Σ evidence_total | {run1.h3_hits}/{run1.h3_total} | "
        f"{repeat.h3_hits}/{repeat.h3_total} | {demo.h3_hits}/{demo.h3_total} |",
        f"| H1 items citing ≥ 1 chunk, ANSWERABLE | "
        f"{run1.h1_answerable_with_chunk_cite}/{run1.h1_answerable_n} | "
        f"{repeat.h1_answerable_with_chunk_cite}/{repeat.h1_answerable_n} | "
        f"{demo.h1_answerable_with_chunk_cite}/{demo.h1_answerable_n} |",
        f"| H1 items citing ≥ 1 chunk, UNANSWERABLE | "
        f"{run1.h1_unanswerable_with_chunk_cite}/{run1.h1_unanswerable_n} | "
        f"{repeat.h1_unanswerable_with_chunk_cite}/{repeat.h1_unanswerable_n} | "
        f"{demo.h1_unanswerable_with_chunk_cite}/{demo.h1_unanswerable_n} |",
        f"| H5 proxy count (`cited_ids == ∅` ∧ ¬zero-assertion) | {run1.answerable_no_cites} | "
        f"{repeat.answerable_no_cites} | {demo.answerable_no_cites} |",
        f"| answerable answers carrying a rule-4 framing sentence | "
        f"{run1.answerable_with_framing}/{run1.answerable_n} | "
        f"{repeat.answerable_with_framing}/{repeat.answerable_n} | "
        f"{demo.answerable_with_framing}/{demo.answerable_n} |",
        f"| unanswerable answers carrying a rule-4 framing sentence | "
        f"{run1.unanswerable_with_framing}/{run1.unanswerable_n} | "
        f"{repeat.unanswerable_with_framing}/{repeat.unanswerable_n} | "
        f"{demo.unanswerable_with_framing}/{demo.unanswerable_n} |",
        f"| unanswerable answers citing anything | "
        f"{run1.unanswerable_with_any_cite}/{run1.unanswerable_n} | "
        f"{repeat.unanswerable_with_any_cite}/{repeat.unanswerable_n} | "
        f"{demo.unanswerable_with_any_cite}/{demo.unanswerable_n} |",
        f"| TEMPLATE abstentions on the answerable slice (`empty_selection`) | "
        f"{run1.answerable_template_abstentions} | {repeat.answerable_template_abstentions} | "
        f"{demo.answerable_template_abstentions} |",
        "",
        "**The H1 reading is the ANSWERABLE row** (Fable MAJOR-1). The H1 slice is selected on",
        "`chunk_cites == 0` with no answerability filter, so it also contains unanswerable",
        "`topic_adjacent` items where citing a chunk is at best neutral and is the RISK direction",
        "(a correct page-cited abstention pushed into answering). The pooled row is kept only for",
        "continuity with the pre-fold sheet; the unanswerable H1 ids are listed in the JSON under",
        "`risk_rows.h1_unanswerable_ids` and go to the controller's blind grading as a named risk",
        "row (their abstention verdicts, `abstained_with_fabrication` counted separately).",
        "",
        "**The STOP rule for the H5 clause** (Fable MAJOR-4/MAJOR-2). The over-abstention PROXY",
        "(`cited_ids == ∅` ∧ ¬zero-assertion) is at its structural FLOOR on this pack: an",
        "over-abstaining answer on this stack normally states the gap BESIDE a partial cited",
        "answer (rule 5), and the proxy only fires on a PURE uncited abstention — so it cannot",
        'separate "the clause induced over-abstention" from "it did not" (construct rule (c)/(d)).',
        "The STOP reading is therefore the ANSWERABLE FRAMING row: a rise there, against the",
        "control, is the signal to split the H5 clause out and land rule 3 + the multi-document",
        "rule alone. The unanswerable framing row is the DESIRED direction and is read beside the",
        "grader's abstention verdicts, never instead of them. The grader-read half (abstention",
        "verdicts on the unanswerable items, `completeness == 0` on the answerable ones) is graded",
        "blind by the controller and is NOT computed here.",
        "",
        "Subset noise (plan §5 risk 2): at n ≈ 50–250 the grader-read classes cannot be read below a",
        "handful of items; these three DETERMINISTIC readings are the demonstration's evidence.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.demo_a3_readings",
        description="Lane A3 deterministic demonstration readings (report-only).",
    )
    ap.add_argument("--selection", required=True, type=Path, help="subset_a3's selection.json")
    ap.add_argument("--pack", required=True, type=Path, help="the subset items.jsonl")
    ap.add_argument("--run1", required=True, type=Path, help="run1/grade root")
    ap.add_argument("--control", required=True, type=Path, help="run1/grade-repeat root")
    ap.add_argument("--demo", required=True, type=Path, help="demo/a3/grade root")
    ap.add_argument("--out", required=True, type=Path, help="deterministic.md to write")
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args(argv)

    selection = json.loads(args.selection.read_text(encoding="utf-8"))
    subset = read_jsonl(args.pack)
    h1 = set(selection["rules"]["h1_page_only"])
    h3 = set(selection["rules"]["h3_multi_doc"])
    answerable = {i["id"] for i in subset if i.get("answerable")}
    unanswerable = {i["id"] for i in subset if not i.get("answerable")}

    legs: list[LegReadings] = []
    for label, root in (
        ("run1", args.run1),
        ("repeat", args.control),
        ("demo", args.demo),
    ):
        legs.append(
            leg_readings(
                label=label,
                citecheck=read_jsonl(root / "citecheck.jsonl"),
                raw=read_jsonl(root / "raw.jsonl"),
                h1_ids=h1,
                h3_ids=h3,
                answerable_ids=answerable,
                unanswerable_ids=unanswerable,
            )
        )

    from datetime import UTC, datetime

    meta = {
        "subset_path": str(args.pack),
        "subset_n": len(subset),
        "counts": selection["counts"],
        "pack_sha256": selection["pack_sha256"],
        "subset_sha256": selection["subset_sha256"],
        "run1_root": str(args.run1),
        "repeat_root": str(args.control),
        "demo_root": str(args.demo),
        "utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_markdown(legs, meta=meta) + "\n", encoding="utf-8")
    payload = {
        "meta": meta,
        "legs": [leg.as_dict() for leg in legs],
        # Fable MAJOR-1: the named risk row handed to the controller's blind grading.
        "risk_rows": {
            "h1_unanswerable_ids": sorted(h1 & unanswerable),
            "note": (
                "H1 items that are UNANSWERABLE: citing a chunk here is at best neutral and is "
                "the risk direction; grade their abstention verdicts and count "
                "abstained_with_fabrication separately."
            ),
        },
    }
    (args.json_out or args.out.with_suffix(".json")).write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(payload["legs"], indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    raise SystemExit(main())
