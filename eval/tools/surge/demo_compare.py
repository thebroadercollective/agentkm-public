"""The OFFLINE demonstration sheet for one fix — W8-2 step 4 lane A1 (D-IMPL-191).

Three sides over ONE subset of the frozen pack:

``run1``
    the frozen source run the subset was CUT FROM.
``control``
    the NO-FIX repeat of run 1 (``run1/grade-repeat``). It is the column the effect is read
    against, and it is not decoration: the subset is selected ON RUN 1's OUTCOME, so regression to
    the mean moves it with no code change at all (on run 1's repeat, 29 of 97 ``retrieval_miss``
    items left the class unchanged). **The effect is ``demo − control``, never ``demo − run1``**
    (Fable MAJOR-3).
``demo``
    the fix's leg over the same subset.

Classes come from :func:`surge.score.classes_for_item` — the SAME taxonomy the paired run is
scored by, never a second spelling of it — read with each side's OWN grades where it has them and
with **run 1's grades substituted** where the demo has not been graded yet. A substituted grade is
counted and named in the sheet: the grader-read classes (``hallucination``, ``incomplete``,
``abstention_failure``) then stand on run 1's reading of a DIFFERENT answer text, and no claim may
rest on them until the demo's own grading lands.

Its own evidence is the DETERMINISTIC block, which needs no grader at all: the chunk-cite share,
the count of answerable items that cited nothing (and were not the zero-assertion collapse), the
attempts distribution (the cost of the extra model call) and the completion p50.

Three further blocks came out of the lane's Fable review:

* ``by_run1_shape`` (MINOR-3) — the same deterministic readings split by whether the item's RUN-1
  answer cited anything. An answer that cited NOTHING is not a page-only answer (the helper is
  False on an empty cited set), so the fix cannot act on it and it only dilutes the shares.
* ``answerable_by_evidence_chunk_offered`` (MINOR-4) — on this subset ``retrieval_miss`` is the
  mechanism's own complement rather than a second reading, and where no offered chunk came from an
  evidence document a won citation can only be ``wrong_evidence``. The split makes both visible.
* ``stop_reading.deterministic_proxy`` (MAJOR-1) — the grader-read STOP cannot be read before the
  blind grading lands, but the frozen artefacts already carry a SHAPE signal of the conversion it
  exists to catch, with a control-vs-run-1 noise row beside it and the items named.

The three sides must also stand on ONE grader instrument: a differing ``rubric_grader_sha`` between
any two of them raises :class:`DemoGraderMismatch` before anything is built (MINOR-5).

**Report-only** (D-IMPL-278 decision 1). Every number is labelled ``demonstration``; this module
mints no judgement, no bar and no gate row, and a subset of ≈ 50–230 items cannot read a
grader-read class below a handful of items anyway (plan §5 risk 2).

CLI::

    python -m surge.demo_compare --run1 run1/grade --control run1/grade-repeat \\
        --demo demo/a1/grade --items demo/a1/items.jsonl --out-dir demo/a1
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from km.retrieval.coverage import answer_body
from km.retrieval.post_checks import EVIDENCE_KINDS
from surge.citecheck import percentile, read_jsonl
from surge.models import SurgeItem
from surge.score import CLASSES, Run, classes_for_item


class DemoGraderMismatch(RuntimeError):
    """Two sides of the sheet recorded DIFFERENT grader rubric shas (Fable MINOR-5).

    Run 1's grades are SUBSTITUTED into the demo side wherever the demo has none, and the class
    rows pair all three sides against each other — so they must stand on ONE grader instrument
    (PREREG §9 refusal 2, the same refusal ``surge.score`` mechanises across a pair). A side that
    recorded no sha at all (a ``--replay`` leg) is not a mismatch; two different shas are.
    """


#: The classes whose reading comes from the GRADER (the rest are deterministic given the answer).
#: Named here so the sheet can say, per class, whose reading it is.
GRADER_READ_CLASSES = ("hallucination", "incomplete", "abstention_failure")

#: The lane-A1 STOP reading (plan §2, MINOR-3): the subset deliberately keeps the UNANSWERABLE
#: page-only items, and a regen clause must never push a correct page-cited abstention into
#: answering. A rise here against the control is the stop.
STOP_CLASS = "abstention_failure"

#: The deterministic STOP proxy's rule, printed with the reading (Fable MAJOR-1). The STOP class
#: itself is grader-read, so it is unreadable until the blind grading lands — but the frozen
#: artefacts already carry a shape signal for exactly the conversion the STOP exists to catch: a
#: control answer that is ABSTENTION-SHAPED (the empty-selection template, or a single content
#: sentence) whose same-item answer on the acting side is ANSWER-SHAPED (it cites a chunk, or its
#: language was read by lid176 over a long answer). It is a proxy and nothing else: it reads the
#: SHAPE of the answer, never its correctness, and the control-vs-run-1 row beside it is the noise
#: this shape carries with no code change at all.
STOP_PROXY_RULE = (
    "abstention_shape_lost = baseline side abstention-shaped (answer_language.method == "
    "'template' or content_sentences <= 1) AND acting side answer-shaped (chunk_cites > 0 or "
    "answer_language.method == 'lid176'); page_only_regen_fired = attempt_details[0].page_only"
)


def _classes(
    items: dict[str, SurgeItem], run: Run, grades: dict[str, dict[str, Any]]
) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    leg_errors = run.leg_errors()
    for uid, item in items.items():
        if uid not in run.records and uid not in run.checks:
            continue
        found, _subs = classes_for_item(
            item, run.checks.get(uid), grades.get(uid), leg_error=leg_errors.get(uid)
        )
        out[uid] = found
    return out


def _deterministic(items: dict[str, SurgeItem], run: Run) -> dict[str, Any]:
    """The readings that need no grader — the demonstration's own evidence."""
    checks = [
        run.checks[uid] for uid in items if uid in run.checks and run.checks[uid].error is None
    ]
    n = len(checks)
    with_chunk = sum(1 for c in checks if c.chunk_cites > 0)
    # OI-509 residual (session 114 lane L-FIX): a claim-table ROW cite is evidence-bearing (post_checks.EVIDENCE_KINDS)
    # but not a chunk; the chunk-only keys keep their meaning and the evidence count is written only when rows exist.
    any_rows = any(c.claim_row_cites for c in checks)
    with_evidence = sum(1 for c in checks if c.chunk_cites + c.claim_row_cites > 0)
    # An answerable answer that cited NOTHING, and was not the zero-assertion collapse (whose
    # own post-check class already names it): the class the page-only regen must not create.
    uncited_answerable = sum(
        1
        for c in checks
        if c.answerable and not c.cited_ids and "zero_assertion" not in c.post_check_classes
    )
    attempts = Counter()
    for uid in items:
        rec = run.records.get(uid)
        if rec is None or rec.error is not None:
            continue
        value = (rec.post_check or {}).get("attempts")
        attempts[str(value)] += 1
    page_only = sum(
        1
        for uid in items
        if (run.records.get(uid) is not None)
        and bool((run.records[uid].post_check or {}).get("page_only"))
    )
    completions = [
        rec.completion_ms
        for uid in items
        if (rec := run.records.get(uid)) is not None and rec.completion_ms is not None
    ]
    return {
        "n_checked": n,
        "chunk_cite_share": round(with_chunk / n, 4) if n else None,
        "items_citing_a_chunk": with_chunk,
        **({"items_citing_evidence": with_evidence} if any_rows else {}),
        "answerable_citing_nothing": uncited_answerable,
        "post_check_page_only": page_only,
        "attempts": dict(sorted(attempts.items())),
        "completion_ms_p50": percentile(completions, 0.5),
    }


def _content_sentences(markdown: str | None) -> int:
    """A count of the answer's content sentences — the proxy for "an abstention, not an answer".

    Deliberately crude and deliberately local: it exists to separate a one-sentence "the sources
    do not say" from a multi-sentence answer, not to parse prose. Code fences and the post-check
    strip notice are dropped first; a sentence is a run ending in ``.``/``!``/``?``/``\u3002``
    that carries at least one letter.
    """
    if not markdown:
        return 0
    text = re.sub(r"```.*?```", " ", markdown, flags=re.S)
    text = re.sub(r"^\s*[>*_-]*\s*\[\[.*?\]\].*$", " ", text, flags=re.M)
    pieces = [p for p in re.split(r"[.!?\u3002]+", text) if re.search(r"[^\W\d_]", p, re.U)]
    return len(pieces)


def _shape(run: Run, uid: str) -> dict[str, Any]:
    """One item's deterministic answer SHAPE on one side — no grade, no judgement."""
    check = run.checks.get(uid)
    rec = run.records.get(uid)
    post = (rec.post_check or {}) if rec is not None else {}
    details = post.get("attempt_details") or []
    rows = check.claim_row_cites if check is not None else 0
    return {
        "method": check.answer_language.method if check is not None else None,
        "chunk_cites": check.chunk_cites if check is not None else None,
        # OI-509 residual: chunk + claim-row cites, present only when the answer cited a row (byte identity).
        **({"evidence_cites": check.chunk_cites + rows} if check is not None and rows else {}),
        # Session 112 lane L-COV: the composer's answer, the code-appended coverage line removed.
        "content_sentences": _content_sentences(
            answer_body(rec.markdown, rec.post_check) if rec is not None else None
        ),
        "page_only_regen_fired": bool(details and details[0].get("page_only")),
    }


def _abstention_shape_lost(baseline: dict[str, Any], acting: dict[str, Any]) -> bool:
    was_abstention = baseline["method"] == "template" or baseline["content_sentences"] <= 1
    # OI-509 residual: a claim-row cite is evidence too (``evidence_cites`` exists only when one was cited).
    now_answer = (
        bool(acting["chunk_cites"])
        or bool(acting.get("evidence_cites"))
        or acting["method"] == "lid176"
    )
    return was_abstention and now_answer


def _evidence_chunk_offered(item: SurgeItem, run: Run, uid: str) -> bool:
    """Whether the composer was OFFERED a chunk from one of the item's evidence documents.

    Read off the frozen record's ``citations`` (the blocks supplied, never the ones cited) — the
    denominator MINOR-4 asks for: where this is False the regen cannot win an evidence citation
    no matter what the correction turn says.
    """
    rec = run.records.get(uid)
    if rec is None:
        return False
    evidence_docs = {e.doc_sha256 for e in item.evidence}
    return any(
        c.kind in EVIDENCE_KINDS and c.doc_sha256 is not None and c.doc_sha256 in evidence_docs
        for c in rec.citations
    )


def _subgroup(
    items: dict[str, SurgeItem],
    uids: list[str],
    runs: dict[str, Run],
    sides: dict[str, dict[str, list[str]]],
    classes: tuple[str, ...] = ("retrieval_miss", "wrong_evidence", "citation_strip"),
) -> dict[str, Any]:
    """One subgroup's readings on all three sides — the deterministic ones only, by design."""
    subset = {uid: items[uid] for uid in uids}
    block: dict[str, Any] = {"n": len(uids), "items": list(uids)}
    for name, run in runs.items():
        det = _deterministic(subset, run)
        row = {
            "chunk_cite_share": det["chunk_cite_share"],
            "items_citing_a_chunk": det["items_citing_a_chunk"],
        }
        row.update(
            {cls: sum(1 for uid in uids if cls in sides[name].get(uid, [])) for cls in classes}
        )
        block[name] = row
    for key in ("chunk_cite_share", "items_citing_a_chunk", *classes):
        block.setdefault("effect_demo_minus_control", {})[key] = _delta(
            block["demo"][key], block["control"][key]
        )
    return block


def _delta(demo: float | int | None, control: float | int | None) -> float | int | None:
    if demo is None or control is None:
        return None
    value = demo - control
    return round(value, 4) if isinstance(value, float) else value


def build_comparison(
    *, run1: Path, control: Path, demo: Path, items_path: Path, subset_label: str
) -> dict[str, Any]:
    """The demonstration sheet as a dict (JSON-serialisable). Mints no judgement."""
    items = {r["id"]: SurgeItem.model_validate(r) for r in read_jsonl(items_path)}
    r1 = Run(run1, label="run1")
    ctl = Run(control, label="control")
    dmo = Run(demo, label="demo")

    # Fable MINOR-5: the sheet pairs three sides and SUBSTITUTES run 1's grades into the demo,
    # so it refuses before building anything when they do not stand on one grader instrument.
    shas = {name: run.grader_sha() for name, run in (("run1", r1), ("control", ctl), ("demo", dmo))}
    distinct = {value for value in shas.values() if value}
    if len(distinct) > 1:
        raise DemoGraderMismatch(
            "the sides of this demonstration recorded different rubric_grader_sha values: "
            + ", ".join(f"{name}={value}" for name, value in sorted(shas.items()))
            + " — run 1's grades are substituted into the demo side and the class rows pair all "
            "three, so they must stand on ONE grader instrument (PREREG §9 refusal 2)"
        )

    # Run 1's grades are SUBSTITUTED wherever the demo has none of its own. The substitution is
    # counted, and the STOP reading says whether it stands on the demo's own grading.
    demo_grades: dict[str, dict[str, Any]] = {}
    own = 0
    substituted = 0
    for uid in items:
        if uid in dmo.grades:
            demo_grades[uid] = dmo.grades[uid]
            own += 1
        elif uid in r1.grades:
            demo_grades[uid] = r1.grades[uid]
            substituted += 1

    sides = {
        "run1": _classes(items, r1, r1.grades),
        "control": _classes(items, ctl, ctl.grades),
        "demo": _classes(items, dmo, demo_grades),
    }
    classes: dict[str, Any] = {}
    for cls in CLASSES:
        counts = {name: sum(1 for f in found.values() if cls in f) for name, found in sides.items()}
        classes[cls] = {
            **counts,
            "effect_demo_minus_control": _delta(counts["demo"], counts["control"]),
            "reading": "grader" if cls in GRADER_READ_CLASSES else "deterministic",
        }

    det = {
        name: _deterministic(items, run)
        for name, run in (("run1", r1), ("control", ctl), ("demo", dmo))
    }
    deterministic: dict[str, Any] = {}
    for key in det["run1"]:
        row = {name: det[name][key] for name in det}
        if not isinstance(row["demo"], dict):
            row["effect_demo_minus_control"] = _delta(row["demo"], row["control"])
        deterministic[key] = row

    # Fable MINOR-3 — the readings split by the RUN-1 SHAPE of the item. An item whose run-1
    # answer cited NOTHING is not a page-only answer (`page_only_answer` is False on an empty
    # cited set), so the fix cannot act on it; it dilutes every share it sits in.
    shapes = {
        uid: ("page_cited" if (uid in r1.checks and r1.checks[uid].cited_ids) else "uncited")
        for uid in items
    }
    runs = {"run1": r1, "control": ctl, "demo": dmo}
    by_shape: dict[str, Any] = {}
    for shape in ("page_cited", "uncited"):
        uids = [uid for uid, value in shapes.items() if value == shape]
        by_shape[shape] = _subgroup(items, uids, runs, sides)

    # Fable MINOR-4 — on this subset `retrieval_miss` is the mechanism's own complement: citecheck
    # credits ONLY chunk cites as evidence, so a page-only answer is a retrieval miss BY
    # DEFINITION and the class's fall is the chunk-cite rise filtered to evidence documents, not a
    # second reading. And where run 1 offered the composer NO chunk from an evidence document the
    # regen can only push a citation onto a non-evidence chunk — which is `wrong_evidence`.
    answerable = [uid for uid, item in items.items() if item.answerable]
    offered = [uid for uid in answerable if _evidence_chunk_offered(items[uid], r1, uid)]
    not_offered = [uid for uid in answerable if uid not in set(offered)]
    evidence_split = {
        "construct_note": (
            "`retrieval_miss` is the mechanism's complement on this subset (citecheck credits "
            "only chunk cites as evidence, so every page-only answer is a retrieval miss by "
            "definition); and on the `not_offered` rows no offered chunk came from an evidence "
            "document, so a citation the regen wins there can only be `wrong_evidence`."
        ),
        "offered": _subgroup(items, offered, runs, sides),
        "not_offered": _subgroup(items, not_offered, runs, sides),
    }

    unanswerable = {uid for uid, item in items.items() if not item.answerable}
    stop = {
        "class": STOP_CLASS,
        "n_unanswerable": len(unanswerable),
        **{
            name: sum(1 for uid in unanswerable if STOP_CLASS in found.get(uid, []))
            for name, found in sides.items()
        },
        # True while ANY unanswerable subset item is still read through a SUBSTITUTED run-1 grade:
        # the stop then stands on run 1's reading of a different answer text and is not yet a
        # reading of the demo at all.
        "grades_pending": any(uid not in dmo.grades for uid in unanswerable),
    }
    stop["effect_demo_minus_control"] = _delta(stop["demo"], stop["control"])

    # Fable MAJOR-1 — the DETERMINISTIC proxy, printed whether or not the grades have landed.
    ordered = [uid for uid in items if uid in unanswerable]
    fired = [uid for uid in ordered if _shape(dmo, uid)["page_only_regen_fired"]]
    lost_demo = [
        uid for uid in ordered if _abstention_shape_lost(_shape(ctl, uid), _shape(dmo, uid))
    ]
    lost_noise = [
        uid for uid in ordered if _abstention_shape_lost(_shape(r1, uid), _shape(ctl, uid))
    ]
    stop["deterministic_proxy"] = {
        "rule": STOP_PROXY_RULE,
        "reading": "deterministic",
        "page_only_regen_fired": {"n": len(fired), "items": fired},
        "abstention_shape_lost": {
            "demo_vs_control": {"n": len(lost_demo), "items": lost_demo},
            # the SAME rule with no code change on either side: the shape noise this carries
            "control_vs_run1": {"n": len(lost_noise), "items": lost_noise},
        },
        "shapes": {
            uid: {"run1": _shape(r1, uid), "control": _shape(ctl, uid), "demo": _shape(dmo, uid)}
            for uid in ordered
        },
    }

    return {
        "label": "demonstration",
        "subset": subset_label,
        "n_items": len(items),
        "roots": {"run1": str(run1), "control": str(control), "demo": str(demo)},
        "grader_sha": {
            "run1": r1.grader_sha(),
            "control": ctl.grader_sha(),
            "demo": dmo.grader_sha(),
        },
        "grades": {
            "run1": sum(1 for uid in items if uid in r1.grades),
            "control": sum(1 for uid in items if uid in ctl.grades),
            "demo_own": own,
            "demo_substituted_from_run1": substituted,
        },
        "classes": classes,
        "deterministic": deterministic,
        "run1_shape": shapes,
        "by_run1_shape": by_shape,
        "answerable_by_evidence_chunk_offered": evidence_split,
        "stop_reading": stop,
    }


def render_markdown(report: dict[str, Any]) -> str:
    """The sheet, as report-only Markdown. No adjudicating vocabulary anywhere in it."""
    lines = [
        f"# Demonstration — subset `{report['subset']}` (n = {report['n_items']})",
        "",
        "Report-only (D-IMPL-278 decision 1): no bar, no gate row. The effect column is",
        "`demo − control`; the control is the NO-FIX repeat, because the subset was cut on run 1's",
        "own outcome and regression to the mean moves it with no code change.",
        "",
        f"- run 1: `{report['roots']['run1']}`",
        f"- control (no-fix repeat): `{report['roots']['control']}`",
        f"- demo: `{report['roots']['demo']}`",
        f"- grades: demo's own {report['grades']['demo_own']}, "
        f"run-1 grades substituted {report['grades']['demo_substituted_from_run1']}",
        "",
        "## Classes",
        "",
        "| class | reading | run 1 | control | demo | demo − control |",
        "|---|---|---|---|---|---|",
    ]
    for cls, row in report["classes"].items():
        lines.append(
            f"| `{cls}` | {row['reading']} | {row['run1']} | {row['control']} | {row['demo']} | "
            f"{row['effect_demo_minus_control']} |"
        )
    lines += [
        "",
        "## Deterministic readings",
        "",
        "| reading | run 1 | control | demo | demo − control |",
        "|---|---|---|---|---|",
    ]
    for key, row in report["deterministic"].items():
        lines.append(
            f"| `{key}` | {row['run1']} | {row['control']} | {row['demo']} | "
            f"{row.get('effect_demo_minus_control', 'n/a')} |"
        )
    lines += ["", "## Deterministic readings by run-1 shape", ""]
    lines += [
        "An item whose run-1 answer cited NOTHING is not a page-only answer (`page_only_answer` is",
        "False on an empty cited set), so the fix cannot act on it — the shares are split by shape",
        "so the acting slice is never diluted by the one the mechanism cannot reach.",
        "",
        "| shape | n | reading | run 1 | control | demo | demo − control |",
        "|---|---|---|---|---|---|---|",
    ]
    for shape, block in report["by_run1_shape"].items():
        if not block["n"]:
            lines.append(f"| `{shape}` | 0 | — | — | — | — | — |")
            continue
        for key in ("chunk_cite_share", "retrieval_miss", "wrong_evidence", "citation_strip"):
            lines.append(
                f"| `{shape}` | {block['n']} | `{key}` | {block['run1'][key]} | "
                f"{block['control'][key]} | {block['demo'][key]} | "
                f"{block['effect_demo_minus_control'][key]} |"
            )
    split = report["answerable_by_evidence_chunk_offered"]
    lines += [
        "",
        "## Answerable items, split by whether an evidence-document chunk was OFFERED",
        "",
        split["construct_note"],
        "",
        "| group | n | reading | run 1 | control | demo | demo − control |",
        "|---|---|---|---|---|---|---|",
    ]
    for group in ("offered", "not_offered"):
        block = split[group]
        if not block["n"]:
            lines.append(f"| `{group}` | 0 | — | — | — | — | — |")
            continue
        for key in ("chunk_cite_share", "retrieval_miss", "wrong_evidence"):
            lines.append(
                f"| `{group}` | {block['n']} | `{key}` | {block['run1'][key]} | "
                f"{block['control'][key]} | {block['demo'][key]} | "
                f"{block['effect_demo_minus_control'][key]} |"
            )
    stop = report["stop_reading"]
    proxy = stop["deterministic_proxy"]
    lines += [
        "",
        "## STOP reading",
        "",
        f"`{stop['class']}` on the {stop['n_unanswerable']} unanswerable subset items: "
        f"control {stop['control']} → demo {stop['demo']} "
        f"(demo − control {stop['effect_demo_minus_control']}).",
        "",
        (
            "Grades pending: the demo's unanswerable items are still read through run 1's "
            "substituted grades, so this is not yet a reading of the demo."
            if stop["grades_pending"]
            else "Read on the demo's own grades."
        ),
        "",
        "### The deterministic proxy (needs no grader)",
        "",
        "The STOP class is grader-read, so it cannot be read before the blind grading lands — but",
        "the frozen artefacts already carry the SHAPE signal of the conversion the STOP exists to",
        "catch. It reads the shape of the answer, never its correctness; the control-vs-run-1 row",
        "is the noise the same rule carries with no code change at all.",
        "",
        f"Rule: `{proxy['rule']}`",
        "",
        f"- `page_only_regen_fired` (demo, unanswerable items): {proxy['page_only_regen_fired']['n']}"
        + (
            f" — {', '.join('`' + uid + '`' for uid in proxy['page_only_regen_fired']['items'])}"
            if proxy["page_only_regen_fired"]["items"]
            else ""
        ),
        f"- `abstention_shape_lost` demo vs control: {proxy['abstention_shape_lost']['demo_vs_control']['n']}"
        + (
            " — "
            + ", ".join(
                "`" + uid + "`"
                for uid in proxy["abstention_shape_lost"]["demo_vs_control"]["items"]
            )
            if proxy["abstention_shape_lost"]["demo_vs_control"]["items"]
            else ""
        ),
        f"- `abstention_shape_lost` control vs run 1 (the noise row): "
        f"{proxy['abstention_shape_lost']['control_vs_run1']['n']}"
        + (
            " — "
            + ", ".join(
                "`" + uid + "`"
                for uid in proxy["abstention_shape_lost"]["control_vs_run1"]["items"]
            )
            if proxy["abstention_shape_lost"]["control_vs_run1"]["items"]
            else ""
        ),
        "",
        "The named items are the ones the STOP hangs on: they are the units to read first in the",
        "blind grading.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.demo_compare",
        description="The offline demonstration sheet for one fix (no DB, no plane). Report-only.",
    )
    ap.add_argument("--run1", required=True, type=Path, help="the frozen source run root")
    ap.add_argument("--control", required=True, type=Path, help="the NO-FIX repeat run root")
    ap.add_argument("--demo", required=True, type=Path, help="the fix's leg run root")
    ap.add_argument("--items", required=True, type=Path, help="the subset items.jsonl")
    ap.add_argument("--subset-label", default="demo")
    ap.add_argument("--out-dir", required=True, type=Path)
    args = ap.parse_args(argv)

    report = build_comparison(
        run1=args.run1,
        control=args.control,
        demo=args.demo,
        items_path=args.items,
        subset_label=args.subset_label,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "demo-compare.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    md = render_markdown(report)
    (args.out_dir / "demo-compare.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
