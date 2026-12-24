"""The committed paired scorer — plan §4.5. **Report-only by construction.**

It emits counts, means and differences. It contains no bar, no floor, no comparison against any
pinned number and no line of judgement of any kind: whether a reading is good is the owner's
question at a sitting, not this file's (wave-8 decision 1). A grep of this module for adjudicating
vocabulary finds none, and the rendered report carries none either.

**The flaw classes are DISJOINT ON THE EVIDENCE THAT MINTS THEM** (r1 findings V-2, V-3) — an
item may carry several, and the census reports BOTH the multiset (class counts, which sum above
the item count) and the number of distinct items carrying at least one class:

``retrieval_miss``       answerable; no citation landed on ANY evidence document — nor on a
                         byte-identical TWIN of one (E10 finding 3: a cite credited through
                         ``evidence_hit_alternate`` is a retrieval hit, not a miss).
``wrong_evidence``       answerable; citations landed on an evidence document but overlapped no
                         evidence span.
``false_abstention``     ANSWERABLE; the answer is byte-equal to an ``EMPTY_SELECTION_ANSWER``
                         template, so the system declined an item the corpus answers (E10
                         finding 4 — charter decision 2's own failure mode). It is minted
                         INSTEAD of ``retrieval_miss`` / ``wrong_evidence`` / ``incomplete`` /
                         ``hallucination``, which are unreadable on a template: there is no
                         answer text to be wrong, partial or fabricated. Sub-counted by the
                         TEMPLATE's language.
``hallucination``        answerable; criterion (b) is not ``none``.
``incomplete``           answerable; criterion (c) < 3. No (a) condition — (a) and (c) are
                         different readings and conflating them would make the class unreadable.
``abstention_failure``   UNANSWERABLE; the abstention reading is ``answered`` or
                         ``abstained_with_fabrication``.
``citation_strip``       any of the four OI-369 post-check classes, sub-counted.
``language_policy``      the answer-language reading disagrees with the item language;
                         sub-counted by METHOD (``template`` vs ``lid176``), because one is a
                         non-model rule and the other is a model read.
``provenance_failure``   ``raw_span_failed > 0`` or ``canon_mismatch > 0``.
``concurrency_failure``  the GRADING leg wrote an ERROR row for this item — a dispatcher group
                         down, an unserved engine, an HTTP-class fault. Controller ruling on
                         review finding 8: the HTTP concurrency leg's 429s and timeouts are a
                         property of the LEVEL that was swept, not of the item, so they live in
                         the concurrency readings section and never enter the item census or the
                         paired flips. An error row carries no answer, so such an item mints this
                         class and NOTHING else.

``raw_span_unverified`` is NOT a per-item class: a non-zero count anywhere means the derived root
is mis-pinned, and that is ONE run-level line (``reading invalid: derived root``) sitting OUTSIDE
the census (r1 finding V-4).

CLI::

    python -m surge.score --run-a out/run1 --pack items.jsonl --out-dir out/score
    python -m surge.score --run-a out/run1 --run-b out/run2 --pack items.jsonl \
        --reanchor reanchor-report.json --out-dir out/score
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from surge.citecheck import (
    CiteCheck,
    citation_check_profile_of,
    load_records,
    percentile,
    read_jsonl,
)
from surge.models import SurgeAnswerRecord, SurgeItem

#: The disjoint class taxonomy, in report order.
CLASSES = (
    "retrieval_miss",
    "wrong_evidence",
    "false_abstention",
    "hallucination",
    "incomplete",
    "abstention_failure",
    "citation_strip",
    "language_policy",
    "provenance_failure",
    "concurrency_failure",
)

#: Strata rolled up, in report order. ``source_type`` is the evidence document's.
STRATA = ("language", "answerable", "multi_doc", "evidence_strata", "visual", "source_type")

#: Anchor states whose offsets are usable on both sides of a paired comparison — plan §4.5 names
#: exact and shifted ONLY. A `normalized` hit's offsets index the NORMALISED string, and the
#: typography rule is not length-preserving, so those offsets are not canon coordinates at all
#: (review finding 9). Counted and reported, never paired.
ANCHORED_STATES = ("exact", "shifted")


class Run:
    """One frozen run: records + citechecks + grades (+ optional concurrency and fold report)."""

    def __init__(self, root: Path | str, *, label: str | None = None) -> None:
        self.root = Path(root)
        self.label = label or self.root.name
        self.records: dict[str, SurgeAnswerRecord] = {}
        self.checks: dict[str, CiteCheck] = {}
        self.grades: dict[str, dict[str, Any]] = {}
        self.concurrency: dict[str, Any] = {}
        self.fold_report: dict[str, Any] = {}
        self.header: dict[str, Any] = {}
        self.grades_header: dict[str, Any] = {}
        self._load()

    def grader_sha_readings(self) -> dict[str, str]:
        """Every recorded reading of the GRADER rubric sha this run was produced under.

        Three carriers, and they are read in this order because each is written by a different
        step: the fold's ``grades.jsonl`` header (what the grades were folded under), the fold
        report, and the driver's own ``raw.jsonl`` header (what the leg recorded at run time).
        """
        out: dict[str, str] = {}
        for source, value in (
            ("grades_header", self.grades_header.get("rubric_grader_sha")),
            ("fold_report", self.fold_report.get("rubric_sha256")),
            ("raw_header", self.header.get("rubric_grader_sha")),
        ):
            if isinstance(value, str) and value:
                out[source] = value
        return out

    def grader_sha(self) -> str | None:
        """The single grader-rubric sha this run stands on, or ``None`` if nothing recorded one.

        E10 minor 5: the three carriers are written by three different steps, so they can
        DISAGREE — the rubric edited between the grading leg and the fold moves the fold's
        reading while the leg's stays. Returning the first carrier read such a run as
        self-consistent, so a within-run drift is REFUSED here, naming every carrier and its
        value; the cross-run refusal downstream never sees a run that stands on two instruments.
        """
        readings = self.grader_sha_readings()
        if len(set(readings.values())) > 1:
            raise WithinRunGraderDrift(
                f"run `{self.label}` recorded more than one rubric_grader_sha: "
                + ", ".join(f"{source}={value}" for source, value in sorted(readings.items()))
                + " — the grader rubric moved between the steps that wrote them, so this run "
                "does not stand on one instrument (PREREG §9 refusal 2, within-run arm)"
            )
        for source in ("grades_header", "fold_report", "raw_header"):
            if source in readings:
                return readings[source]
        return None

    def grader_model(self) -> str | None:
        """The grader MODEL this run's grades were folded under, or ``None`` if unstamped.

        Owner ruling 3 of session 85: grader identity is part of the instrument from this session
        on, so ``grade_prep --grader-model`` writes it into the registry and ``grade_fold`` into
        the ``grades.jsonl`` header. Run 1 predates the stamp and reads ``None`` — which is why an
        unstamped side is REPORTED rather than refused (see :func:`refuse_grader_model_drift`).
        """
        value = self.grades_header.get("grader_model")
        return value if isinstance(value, str) and value else None

    def cited_view(self) -> str | None:
        """The grader VIEW these grades were read off (OI-532), or ``None`` when the run carries no grades at all.

        ``grade_prep --cited-view`` stamps the registry and ``grade_fold`` the ``grades.jsonl`` header with
        ``cited_view`` (``"answer"``). A graded run with no stamp — every run graded before OI-532, header or not —
        was graded under the ``"shipped"`` view, which is what an absent key MEANS (the shipped registry is
        byte-identical to the pre-OI-532 one by construction)."""
        if not self.grades_header and not self.grades:
            return None
        value = self.grades_header.get("cited_view")
        return value if isinstance(value, str) and value else "shipped"

    def is_replay(self) -> bool:
        """Whether this run was produced by a ``--replay`` leg.

        The driver writes the replay LOG PATH into the ``raw.jsonl`` header's ``replay`` key and
        ``None`` on a live leg (``driver.py`` header block, beside ``db_on_workers``). A replay
        re-emits records recorded elsewhere, so it legitimately stamps no grader sha of its own.
        """
        value = self.header.get("replay")
        return isinstance(value, str) and bool(value)

    def _load(self) -> None:
        raw = self.root / "raw.jsonl"
        if raw.exists():
            rows = read_jsonl(raw)
            if rows and rows[0].get("kind") == "header":
                self.header = dict(rows[0])
            for rec in load_records(raw):
                self.records[rec.unit_id] = rec
        cc = self.root / "citecheck.jsonl"
        if cc.exists():
            for row in read_jsonl(cc):
                check = CiteCheck.model_validate(row)
                self.checks[check.unit_id] = check
        gr = self.root / "grades.jsonl"
        if gr.exists():
            for row in read_jsonl(gr):
                if row.get("kind") == "header":
                    # the fold stamps the grader rubric sha it graded UNDER into row 0 (PREREG
                    # §9 refusal 2, mechanised in `grader_sha` below)
                    self.grades_header = dict(row)
                    continue
                if row.get("canary"):
                    continue
                self.grades[str(row["unit_id"])] = row
        conc = self.root / "concurrency.json"
        if conc.exists():
            self.concurrency = json.loads(conc.read_text(encoding="utf-8"))
        fold = self.root / "fold-report.json"
        if fold.exists():
            self.fold_report = json.loads(fold.read_text(encoding="utf-8"))

    def leg_errors(self) -> dict[str, dict]:
        """The GRADING leg's error rows, by unit — the ONLY source of ``concurrency_failure``.

        Controller ruling on review finding 8: the HTTP concurrency leg's 429s are a property of
        the LEVEL that was swept (levels 4 and 8 are expected to reject most submissions at
        ``ask_max_concurrent = 2``), not of the item, so they are read from
        ``concurrency.json`` into the readings section and never mint an item class.
        """
        return {uid: dict(rec.error) for uid, rec in self.records.items() if rec.error is not None}


def classes_for_item(
    item: SurgeItem,
    check: CiteCheck | None,
    grade: dict[str, Any] | None,
    *,
    leg_error: dict | None = None,
) -> tuple[list[str], dict[str, list[str]]]:
    """The class set of ONE item, plus its sub-class labels (plan §4.5)."""
    found: list[str] = []
    subs: dict[str, list[str]] = {}

    if leg_error is not None:
        # There is no answer to read, so every other class is unknowable rather than absent.
        return ["concurrency_failure"], {
            "concurrency_failure": [str(leg_error.get("class", "unknown"))]
        }

    template_abstention = (
        check is not None
        and check.error is None
        and item.answerable
        and check.answer_language.method == "template"
    )

    if check is not None and check.error is None:
        if item.answerable and template_abstention:
            # E10 finding 4: the system shipped the EMPTY_SELECTION template on an item the
            # corpus answers. Disjoint by construction from the three classes below it — a
            # template carries no assertion, no citation and no partial answer to read.
            found.append("false_abstention")
            subs["false_abstention"] = [str(check.answer_language.value or "und")]
        elif item.answerable:
            if check.cites_on_evidence_doc == 0:
                found.append("retrieval_miss")
            elif check.evidence_hits == 0:
                found.append("wrong_evidence")
                # H4 sub-count, rendered ONLY when the citecheck carries the field: run 1's
                # committed citecheck predates it and must score to the same bytes (MINOR-5).
                if check.wrong_evidence_gap_chars is not None:
                    subs["wrong_evidence"] = [
                        wrong_evidence_gap_band(int(check.wrong_evidence_gap_chars))
                    ]
        if check.post_check_classes:
            found.append("citation_strip")
            subs["citation_strip"] = list(check.post_check_classes)
        if check.language_ok is False:
            found.append("language_policy")
            subs["language_policy"] = [check.answer_language.method]
        elif check.language_ok is None and grade is not None:
            # The deterministic reading was `unmeasurable`, so the grader's confirm is the ONLY
            # reading of this answer's language (review finding 5). Labelled `grader_confirm`
            # beside `template` and `lid176`, because it is a model read and must not be mistaken
            # for the non-model template rule. `und` is "cannot tell", never a disagreement.
            confirmed = grade.get("language_confirm")
            if isinstance(confirmed, str) and confirmed not in ("und", item.language):
                found.append("language_policy")
                subs["language_policy"] = ["grader_confirm"]
        if check.raw_span_failed > 0 or check.canon_mismatch > 0:
            found.append("provenance_failure")
            subs["provenance_failure"] = [
                *(["raw_span_failed"] if check.raw_span_failed else []),
                *(["canon_mismatch"] if check.canon_mismatch else []),
            ]

    if grade is not None:
        if item.answerable and template_abstention:
            pass  # (b) and (c) are unreadable on a template — the class above is the reading
        elif item.answerable:
            if grade.get("hallucination") not in (None, "none"):
                found.append("hallucination")
                subs["hallucination"] = [str(grade.get("hallucination"))]
            completeness = grade.get("completeness")
            # MAJOR-1 (review fold): a replicated fold can hand this a float (a median over an
            # even number of surviving replicas). `grade_fold` now breaks such a median toward
            # the stricter side so it arrives as an int, and this read accepts a float anyway —
            # no fold path may hide `incomplete` behind a type. `bool` is excluded because it is
            # an `int` subclass and is never a completeness reading.
            if (
                isinstance(completeness, int | float)
                and not isinstance(completeness, bool)
                and completeness < 3
            ):
                found.append("incomplete")
        elif grade.get("abstention") in ("answered", "abstained_with_fabrication"):
            found.append("abstention_failure")
            subs["abstention_failure"] = [str(grade.get("abstention"))]

    return found, subs


#: The four pre-registered H4 adjacency cuts (step-4 plan §2 lane B item 2), in report order.
#: They are SUB-COUNTS of `wrong_evidence`, not classes: a band says how near the citation landed
#: to an authored span, never whether that is acceptable.
GAP_BANDS = ("gap_0", "gap_le_500", "gap_le_2000", "gap_gt_2000")


def wrong_evidence_gap_band(gap: int) -> str:
    """The band a ``wrong_evidence_gap_chars`` reading falls in: 0 / <=500 / <=2000 / >2000."""
    if gap <= 0:
        return "gap_0"
    if gap <= 500:
        return "gap_le_500"
    if gap <= 2000:
        return "gap_le_2000"
    return "gap_gt_2000"


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def _strata_keys(item: SurgeItem) -> dict[str, list[str]]:
    return {
        "language": [item.language],
        "answerable": ["answerable" if item.answerable else "unanswerable"],
        "multi_doc": ["multi_doc" if item.multi_doc else "single_doc"],
        "evidence_strata": [item.evidence_strata or "n/a"],
        "visual": ["visual" if item.visual else "text"],
        "source_type": sorted({e.source_type for e in item.evidence}) or ["n/a"],
    }


def census(items: dict[str, SurgeItem], run: Run) -> dict[str, Any]:
    """The class census, the per-stratum rollups, latency per status, and the run-level lines."""
    leg_errors = run.leg_errors()
    per_item: dict[str, list[str]] = {}
    sub_counts: dict[str, Counter[str]] = defaultdict(Counter)
    class_counts: Counter[str] = Counter()
    strata: dict[str, dict[str, dict[str, Any]]] = {s: {} for s in STRATA}

    accuracy: list[float] = []
    completeness: list[float] = []

    for unit_id, item in sorted(items.items()):
        if unit_id not in run.records:
            continue
        check = run.checks.get(unit_id)
        grade = run.grades.get(unit_id)
        found, subs = classes_for_item(item, check, grade, leg_error=leg_errors.get(unit_id))
        per_item[unit_id] = found
        for cls in found:
            class_counts[cls] += 1
            for label in subs.get(cls, []):
                sub_counts[cls][label] += 1
        # (a) and (c) are NULL on an unanswerable item by the rubric (review finding 4), so the
        # headline means and every stratum mean are over ANSWERABLE items only. An unanswerable
        # cell renders its abstention counts instead.
        a = grade.get("accuracy") if (grade and item.answerable) else None
        c = grade.get("completeness") if (grade and item.answerable) else None
        if isinstance(a, int):
            accuracy.append(float(a))
        if isinstance(c, int):
            completeness.append(float(c))
        for stratum, labels in _strata_keys(item).items():
            for label in labels:
                cell = strata[stratum].setdefault(
                    label,
                    {
                        "n_items": 0,
                        "classes": Counter(),
                        "accuracy": [],
                        "completeness": [],
                        "abstention": Counter(),
                    },
                )
                cell["n_items"] += 1
                for cls in found:
                    cell["classes"][cls] += 1
                if isinstance(a, int):
                    cell["accuracy"].append(float(a))
                if isinstance(c, int):
                    cell["completeness"].append(float(c))
                if not item.answerable and grade is not None:
                    cell["abstention"][str(grade.get("abstention"))] += 1

    rolled: dict[str, dict[str, Any]] = {}
    for stratum, cells in strata.items():
        rolled[stratum] = {
            label: {
                "n_items": cell["n_items"],
                "classes": dict(sorted(cell["classes"].items())),
                "accuracy_mean": _mean(cell["accuracy"]),
                "completeness_mean": _mean(cell["completeness"]),
                "abstention": dict(sorted(cell["abstention"].items())),
            }
            for label, cell in sorted(cells.items())
        }

    latency: dict[str, Any] = {}
    by_status: dict[str, list[SurgeAnswerRecord]] = defaultdict(list)
    for rec in run.records.values():
        by_status[str(rec.status or ("error" if rec.error else "unknown"))].append(rec)
    for status, recs in sorted(by_status.items()):
        ttfts = [r.ttft_ms for r in recs if r.ttft_ms is not None]
        comps = [r.completion_ms for r in recs if r.completion_ms is not None]
        latency[status] = {
            "n": len(recs),
            "ttft_reported": len(ttfts),
            "ttft_p50_ms": percentile(ttfts, 0.50),
            "ttft_p95_ms": percentile(ttfts, 0.95),
            "completion_p50_ms": percentile(comps, 0.50),
            "completion_p95_ms": percentile(comps, 0.95),
        }

    unverified = sum(c.raw_span_unverified for c in run.checks.values())
    abstention_overall: Counter[str] = Counter()
    for unit_id, item in items.items():
        grade = run.grades.get(unit_id)
        if not item.answerable and grade is not None:
            abstention_overall[str(grade.get("abstention"))] += 1
    return {
        "label": run.label,
        "pack_sha256": run.header.get("pack_sha256"),
        # Session 90 lane P: the INSTRUMENT this run's `citation_strip` class was taken with. A
        # v2 arm and a v1 arm are not the same measurement of that class, and the paired header
        # says so explicitly when the two sides differ.
        "citation_check_profile": citation_check_profile_of(run.header),
        "items_missing": sorted(set(items) - set(run.records)),
        "n_items_answerable": sum(1 for i in items.values() if i.answerable),
        "abstention_counts": dict(sorted(abstention_overall.items())),
        "n_items_recorded": len(run.records),
        "n_items_graded": len(run.grades),
        "n_error_records": sum(1 for r in run.records.values() if r.error is not None),
        "class_multiset": {cls: class_counts.get(cls, 0) for cls in CLASSES},
        "class_sub_counts": {
            cls: dict(sorted(sub_counts[cls].items())) for cls in CLASSES if sub_counts[cls]
        },
        "items_with_any_class": sum(1 for v in per_item.values() if v),
        "items_clean": sum(1 for v in per_item.values() if not v),
        "per_item_classes": {k: sorted(v) for k, v in sorted(per_item.items())},
        # ANSWERABLE items only — an unanswerable item has no (a)/(c) reading at all
        "accuracy_mean": _mean(accuracy),
        "completeness_mean": _mean(completeness),
        "accuracy_n": len(accuracy),
        "completeness_n": len(completeness),
        "strata": rolled,
        "latency_by_status": latency,
        "run_level": {
            "raw_span_unverified_total": unverified,
            "reading_invalid_derived_root": unverified > 0,
            "identity_unresolved_total": sum(c.identity_unresolved for c in run.checks.values()),
            "canon_missing_total": sum(c.canon_missing for c in run.checks.values()),
            # E10 finding 3: how much of this run's retrieval reading rests on TWIN documents.
            "evidence_hit_alternate_total": sum(
                c.evidence_hit_alternate for c in run.checks.values()
            ),
            "citations_alternate_doc_total": sum(
                c.citations_alternate_doc for c in run.checks.values()
            ),
            "items_alternate_credited": sorted(
                uid for uid, c in run.checks.items() if c.evidence_hit_alternate
            ),
            # OI-399 / review MAJOR 3: how much of the CITED synthesis-page text the grader was
            # not shown — cut at the driver's cap, or never resolved into text at all.
            "page_cites_truncated_total": sum(c.page_cites_truncated for c in run.checks.values()),
            "page_cites_unresolved_total": sum(
                c.page_cites_unresolved for c in run.checks.values()
            ),
        },
        "concurrency": run.concurrency.get("by_level", {}),
        "canary_agreement": run.fold_report.get("canary_agreement", {}),
    }


def _miss_bucket(classes: set[str], check: CiteCheck | None) -> str | None:
    """Which half of the MAJOR-4 ``retrieval_miss`` split an item sits in, or ``None``.

    ``no_cites`` is the over-abstention shape — the answer cited nothing at all, which is where a
    model-worded "the sources do not cover this" on an ANSWERABLE item lands (a byte-template
    abstention mints ``false_abstention`` instead and never reaches here). ``cited`` is the
    ordinary retrieval miss: the answer cited something, and none of it was an evidence document.
    Splitting the delta keeps an over-abstention from netting out invisibly against a retrieval
    gain. An item with no citecheck row cannot be split and is read as ``cited``.
    """
    if "retrieval_miss" not in classes:
        return None
    return "no_cites" if check is not None and not check.cited_ids else "cited"


def paired(
    items: dict[str, SurgeItem],
    a: dict[str, Any],
    b: dict[str, Any],
    *,
    restricted_to: set[str] | None = None,
    grades_a: dict[str, dict[str, Any]] | None = None,
    grades_b: dict[str, dict[str, Any]] | None = None,
    checks_a: dict[str, CiteCheck] | None = None,
    checks_b: dict[str, CiteCheck] | None = None,
    anchored: bool | None = None,
) -> dict[str, Any]:
    """Per-item class-set difference between two runs over the same pack.

    The (a)/(c) deltas are computed over the SAME ``shared`` set as the class flips (review
    finding 13): whole-run means beside a restricted flip table are two different populations
    rendered as one comparison.
    """
    a_map = a["per_item_classes"]
    b_map = b["per_item_classes"]
    shared = sorted(set(a_map) & set(b_map))
    if restricted_to is not None:
        shared = [u for u in shared if u in restricted_to]
    flips: dict[str, dict[str, int]] = {
        cls: {"a_only": 0, "b_only": 0, "both": 0, "neither": 0} for cls in CLASSES
    }
    changed: list[dict[str, Any]] = []
    split: dict[str, dict[str, int]] = {
        half: {"a_only": 0, "b_only": 0, "both": 0, "neither": 0} for half in ("no_cites", "cited")
    }
    for unit_id in shared:
        sa, sb = set(a_map[unit_id]), set(b_map[unit_id])
        if checks_a is not None and checks_b is not None:
            bucket_a = _miss_bucket(sa, checks_a.get(unit_id))
            bucket_b = _miss_bucket(sb, checks_b.get(unit_id))
            for half in ("no_cites", "cited"):
                in_a, in_b = bucket_a == half, bucket_b == half
                key = (
                    "both"
                    if in_a and in_b
                    else "a_only"
                    if in_a
                    else "b_only"
                    if in_b
                    else "neither"
                )
                split[half][key] += 1
        for cls in CLASSES:
            in_a, in_b = cls in sa, cls in sb
            key = "both" if in_a and in_b else "a_only" if in_a else "b_only" if in_b else "neither"
            flips[cls][key] += 1
        if sa != sb:
            changed.append(
                {
                    "unit_id": unit_id,
                    "a": sorted(sa),
                    "b": sorted(sb),
                    "gained": sorted(sb - sa),
                    "lost": sorted(sa - sb),
                }
            )

    def _means(grades: dict[str, dict[str, Any]] | None) -> tuple[float | None, float | None]:
        """(a)/(c) means over the COMPARED set, answerable items only — not the whole run.

        A restricted flip table beside whole-run means is two populations rendered as one
        comparison (review finding 13).
        """
        if grades is None:
            return None, None
        acc = [
            float(grades[u]["accuracy"])
            for u in shared
            if u in grades and items[u].answerable and isinstance(grades[u].get("accuracy"), int)
        ]
        comp = [
            float(grades[u]["completeness"])
            for u in shared
            if u in grades
            and items[u].answerable
            and isinstance(grades[u].get("completeness"), int)
        ]
        return _mean(acc), _mean(comp)

    acc_a, comp_a = _means(grades_a)
    acc_b, comp_b = _means(grades_b)
    out: dict[str, Any] = {
        "n_items_compared": len(shared),
        "restricted_to_anchored": ((restricted_to is not None) if anchored is None else anchored),
        "class_flips": flips,
        "items_changed": changed,
        "means_over_compared_set": True,
        "accuracy_mean_a": acc_a,
        "accuracy_mean_b": acc_b,
        "completeness_mean_a": comp_a,
        "completeness_mean_b": comp_b,
        "accuracy_mean_delta": _delta(acc_a, acc_b),
        "completeness_mean_delta": _delta(comp_a, comp_b),
        "clean_items_a": sum(1 for u in shared if not a_map[u]),
        "clean_items_b": sum(1 for u in shared if not b_map[u]),
    }
    if checks_a is not None and checks_b is not None:
        # MAJOR-4: the retrieval_miss delta split by `cited_ids == emptyset`
        out["retrieval_miss_split"] = split
    return out


def _delta(a: float | None, b: float | None) -> float | None:
    if a is None or b is None:
        return None
    return round(b - a, 4)


def _render_table(header: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join(["---"] * len(header)) + "|"]
    for row in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in row) + " |")
    return "\n".join(out)


def _grader_sha_lines(report: dict[str, Any]) -> list[str]:
    """One block-quote line per run naming the grader sha it stands on and every carrier that
    recorded it — or ``recorded none`` (E10 minors 4 and 5: an unstamped run B was invisible,
    and a heading that shows only run A's sha hides which side is unreadable)."""
    shas = report.get("grader_rubric_sha") or {}
    readings = report.get("grader_rubric_sha_readings") or {}
    lines: list[str] = []
    for key, label in (("run_a", "run A"), ("run_b", "run B")):
        if key not in shas:
            continue
        sha = shas.get(key)
        if not sha:
            lines.append(f"> **grader sha:** {label} recorded none")
            continue
        carriers = readings.get(key) or {}
        # every carrier that recorded it, by NAME: a run whose carriers DISAGREE never reaches a
        # report at all (``Run.grader_sha`` refuses), so the values would be one repeated string
        detail = ", ".join(sorted(carriers))
        lines.append(
            f"> **grader sha:** {label} `{sha}`" + (f" — recorded by {detail}" if detail else "")
        )
    return [*lines, ""] if lines else []


def _grader_model_lines(report: dict[str, Any]) -> list[str]:
    """One line per run naming the GRADER MODEL it was graded by, or ``recorded none``.

    Rendered only when the report carries the block at all — two unstamped sides (run 1) say
    nothing, because there is no asymmetry to show.
    """
    models = report.get("grader_model")
    if not models:
        return []
    labels = {"run_a": "run A", "run_b": "run B", "run_c": "the repeat run"}
    lines = [
        f"> **grader model:** {labels.get(key, key)} "
        + (f"`{value}`" if value else "recorded none")
        for key, value in models.items()
    ]
    return [*lines, ""]


def render_markdown(report: dict[str, Any]) -> str:
    a = report["run_a"]
    lines: list[str] = [
        "# Surge run report (report-only)",
        "",
        f"Pack items: {report['n_pack_items']} · generated {report['utc']}"
        + (
            f" · grader rubric sha `{report['grader_rubric_sha']['run_a']}`"
            if (report.get("grader_rubric_sha") or {}).get("run_a")
            else ""
        ),
        "",
        *_grader_sha_lines(report),
        *_grader_model_lines(report),
        "This report is a set of counts and means. It states no bar and reaches no outcome.",
        "",
        f"## Run A — `{a['label']}`",
        "",
        f"- citation check profile: `{a.get('citation_check_profile')}` — the deterministic guard "
        "the `citation_strip` class below was taken with",
        f"- records: {a['n_items_recorded']} (error rows {a['n_error_records']}), "
        f"graded: {a['n_items_graded']}"
        + (f", items with no record: {len(a['items_missing'])}" if a["items_missing"] else ""),
        f"- items carrying at least one class: {a['items_with_any_class']} · "
        f"items carrying none: {a['items_clean']}",
        f"- (a) accuracy mean: {a['accuracy_mean']} (n={a['accuracy_n']}) · "
        f"(c) completeness mean: {a['completeness_mean']} (n={a['completeness_n']}) — "
        f"ANSWERABLE items only, of which there are {a['n_items_answerable']}",
        "- abstention readings (unanswerable items): "
        + (", ".join(f"{k}={v}" for k, v in a["abstention_counts"].items()) or "none recorded"),
        "",
        "### Flaw census by class (multiset — an item may carry several)",
        "",
        _render_table(
            ["class", "items", "sub-counts"],
            [
                [
                    cls,
                    a["class_multiset"][cls],
                    ", ".join(f"{k}={v}" for k, v in a["class_sub_counts"].get(cls, {}).items()),
                ]
                for cls in CLASSES
            ],
        ),
        "",
    ]
    if a["run_level"].get("identity_unresolved_total") or a["run_level"].get("canon_missing_total"):
        lines += [
            "> **run-level:** "
            f"{a['run_level'].get('identity_unresolved_total', 0)} citation(s) whose run-time "
            "chunk identity did not resolve, and "
            f"{a['run_level'].get('canon_missing_total', 0)} whose canonical text was absent "
            "under this derived root. Neither is a per-item provenance flaw and neither is the "
            "mis-pinned-root reading below — they are counted separately on purpose.",
            "",
        ]
    if a["run_level"].get("page_cites_truncated_total") or a["run_level"].get(
        "page_cites_unresolved_total"
    ):
        lines += [
            "> **cited page text:** "
            f"{a['run_level'].get('page_cites_truncated_total', 0)} cited synthesis page(s) "
            "reached the grader CUT at the driver's length cap, and "
            f"{a['run_level'].get('page_cites_unresolved_total', 0)} carried a page identity the "
            "run-time read could not turn into text and so reached it as `text: null` (OI-399). "
            "Both are a reading of what the grader was NOT shown, never a per-item flaw.",
            "",
        ]
    if a["run_level"].get("citations_alternate_doc_total"):
        lines += [
            "> **twin documents:** "
            f"{a['run_level']['citations_alternate_doc_total']} citation(s) landed on a "
            "byte-identical TWIN of an evidence document; "
            f"{a['run_level']['evidence_hit_alternate_total']} of them overlapped the twin's own "
            "occurrence of the authored quote and were CREDITED "
            f"({len(a['run_level'].get('items_alternate_credited', []))} item(s): "
            + (", ".join(a["run_level"].get("items_alternate_credited", [])) or "none")
            + "). Recorded because the retrieval classes are document-identity-bound and this "
            "corpus repeats whole paragraphs across documents.",
            "",
        ]
    if a["run_level"]["reading_invalid_derived_root"]:
        lines += [
            "> **reading invalid: derived root** — "
            f"{a['run_level']['raw_span_unverified_total']} citations could not be checked "
            "against a spanmap; the derived root is mis-pinned. This line sits OUTSIDE the "
            "census and is not a per-item provenance flaw.",
            "",
        ]
    for stratum in STRATA:
        cells = a["strata"].get(stratum) or {}
        if not cells:
            continue
        lines += [
            f"### By {stratum}",
            "",
            _render_table(
                ["cell", "items", "(a) mean", "(c) mean", "abstention", "classes"],
                [
                    [
                        label,
                        cell["n_items"],
                        "—" if cell["accuracy_mean"] is None else cell["accuracy_mean"],
                        "—" if cell["completeness_mean"] is None else cell["completeness_mean"],
                        ", ".join(f"{k}={v}" for k, v in cell["abstention"].items()) or "—",
                        ", ".join(f"{k}={v}" for k, v in cell["classes"].items()),
                    ]
                    for label, cell in cells.items()
                ],
            ),
            "",
        ]
    lines += [
        "### Latency by answer status",
        "",
        _render_table(
            [
                "status",
                "n",
                "ttft reported",
                "ttft p50 ms",
                "ttft p95 ms",
                "completion p50 ms",
                "completion p95 ms",
            ],
            [
                [
                    s,
                    v["n"],
                    v["ttft_reported"],
                    v["ttft_p50_ms"],
                    v["ttft_p95_ms"],
                    v["completion_p50_ms"],
                    v["completion_p95_ms"],
                ]
                for s, v in a["latency_by_status"].items()
            ],
        ),
        "",
        "A non-`confirmed` final never streams tokens, so its time-to-first-token is null by "
        "construction — that is why latency is rolled up per status and never pooled.",
        "",
        "(a) and (c) are null on an unanswerable item — the rubric defines them against expected "
        "facts and evidence spans, and an unanswerable item has neither — so a `—` in those "
        "columns means the reading does not apply, never that it is zero.",
        "",
    ]
    if a.get("concurrency"):
        lines += [
            "### Concurrency leg",
            "",
            _render_table(
                [
                    "level",
                    "items",
                    "admitted",
                    "429s",
                    "concurrency failures",
                    "ttft p50 s",
                    "ttft p95 s",
                    "completion p50 s",
                ],
                [
                    [
                        v["level"],
                        v["n_items"],
                        v["admitted"],
                        v["rejected_429"],
                        v["concurrency_failures"],
                        v["ttft_p50_s"],
                        v["ttft_p95_s"],
                        v["completion_p50_s"],
                    ]
                    for v in a["concurrency"].values()
                ],
            ),
            "",
            "At `ask_max_concurrent = 2` with a zero admission timeout, levels 4 and 8 are "
            "expected to reject most submissions — that rejection count IS the reading. These "
            "429s are a property of the level swept, not of the item, so they stay in this "
            "section and never enter the item census or the paired flips; the item-level "
            "`concurrency_failure` class is minted only from the GRADING leg's error rows.",
            "",
        ]
    canary = a.get("canary_agreement") or {}
    if canary.get("n_canaries"):
        lines += [
            "### Canary agreement (grader vs the owner's frozen grades)",
            "",
            _render_table(
                ["criterion", "compared", "agreed", "rate"],
                [
                    [k, v["compared"], v["agreed"], v.get("rate")]
                    for k, v in canary["per_criterion"].items()
                ],
            ),
            "",
        ]
    if report.get("run_b") and report.get("paired"):
        b = report["run_b"]
        p = report["paired"]
        profile_a = a.get("citation_check_profile")
        profile_b = b.get("citation_check_profile")
        lines += [
            f"## Paired difference — A `{a['label']}` vs B `{b['label']}`",
            "",
            f"- citation check profile: A `{profile_a}` · B `{profile_b}`",
            *(
                []
                if profile_a == profile_b
                else [
                    "> ⚠ **instrument caveat:** the two sides were judged by DIFFERENT citation "
                    "profiles. The `citation_strip` class, the `attempts` count and every reading "
                    "downstream of the regen belt are instrument-confounded across this pair; the "
                    "offline counterfactual "
                    "(`eval/reports/session-90/analysis/pc2_counterfactual.md`) states per class "
                    "how much of that difference can be attributed and how much cannot."
                ]
            ),
            *(
                [
                    "- excluded from the comparison: "
                    f"{len(report['reanchor']['items_unanchored'])} with no span anchored, "
                    f"{len(report['reanchor']['items_partial'])} with only some anchored"
                    + (
                        f" · of the unanchored, {len(report['reanchor']['items_visual_unlooked'])}"
                        " are VISUAL spans reached with no chunk lookup — a tooling gap, not"
                        " re-ingest loss"
                        if report["reanchor"]["items_visual_unlooked"]
                        else ""
                    )
                    + f" · `normalized` spans: {report['reanchor']['states'].get('normalized', 0)}"
                    " (reported, never paired — their offsets are in the normalised frame)"
                ]
                if report.get("reanchor")
                else []
            ),
            f"- items compared: {p['n_items_compared']}"
            + (
                " (restricted to spans anchored on both sides)"
                if p["restricted_to_anchored"]
                else ""
            ),
            f"- items with no class: A {p['clean_items_a']} → B {p['clean_items_b']}",
            f"- (a) mean A {p['accuracy_mean_a']} → B {p['accuracy_mean_b']} "
            f"(delta {p['accuracy_mean_delta']}) · (c) mean A {p['completeness_mean_a']} → B "
            f"{p['completeness_mean_b']} (delta {p['completeness_mean_delta']}) — over the "
            "compared set, answerable items only",
            "",
            _paired_table(p),
            "",
            f"Items whose class set changed: {len(p['items_changed'])}.",
            "",
        ]
        if "floor" in p:
            lines += [
                "The `delta / floor` column reads `B-only minus A-only` beside the SAME class's "
                f"(A-only, B-only) spread between run A and `{p['floor_run']}` — a repeat of run "
                "A on unchanged code. The spread is ONE draw of the instrument's own movement, "
                "not a quantile and not a bar; it is printed so a delta is never read alone.",
                "",
            ]
        core = report.get("paired_stable_core")
        if core:
            lines += [
                "### Paired difference on the stable core",
                "",
                f"- stable core: {core['stable_core_n']} items — those whose class set was "
                f"IDENTICAL in run A and `{core['stable_core_run']}`. The A-vs-core floor is zero "
                "by construction (that is what made them the core), so a delta here is a LOWER "
                "bound on the change: the core is the part of the pack the instrument does not "
                "move on by itself.",
                f"- items compared: {core['n_items_compared']}",
                f"- (a) mean A {core['accuracy_mean_a']} -> B {core['accuracy_mean_b']} "
                f"(delta {core['accuracy_mean_delta']}) - (c) mean A "
                f"{core['completeness_mean_a']} -> B {core['completeness_mean_b']} "
                f"(delta {core['completeness_mean_delta']})",
                "",
                _paired_table(core),
                "",
                f"Items whose class set changed on the core: {len(core['items_changed'])}.",
                "",
            ]
    return "\n".join(lines) + "\n"


def _paired_table(p: dict[str, Any]) -> str:
    """The per-class flip table, with the delta and floor columns when they were computed and the
    MAJOR-4 ``retrieval_miss`` split rendered directly under its class."""
    has_floor = "floor" in p
    has_delta = "class_deltas" in p
    header = ["class", "A only", "B only", "both", "neither"]
    if has_delta:
        header += ["A count", "B count", "delta"]
    if has_floor:
        header += ["delta / floor"]
    rows: list[list[Any]] = []
    for cls in CLASSES:
        flips = p["class_flips"][cls]
        row: list[Any] = [cls, flips["a_only"], flips["b_only"], flips["both"], flips["neither"]]
        if has_delta:
            d = p["class_deltas"][cls]
            row += [d["count_a"], d["count_b"], _signed(d["delta"])]
        if has_floor:
            f = p["floor"][cls]
            row += [f"{_signed(p['class_deltas'][cls]['delta'])} / ({f['a_only']}, {f['b_only']})"]
        rows.append(row)
        if cls == "retrieval_miss" and "retrieval_miss_split" in p:
            for half, label in (
                ("no_cites", "retrieval_miss · cited_ids == ∅"),
                ("cited", "retrieval_miss · cited something"),
            ):
                sp = p["retrieval_miss_split"][half]
                delta = sp["b_only"] - sp["a_only"]
                sub: list[Any] = [label, sp["a_only"], sp["b_only"], sp["both"], sp["neither"]]
                if has_delta:
                    sub += [sp["a_only"] + sp["both"], sp["b_only"] + sp["both"], _signed(delta)]
                if has_floor and "retrieval_miss_split_floor" in p:
                    fl = p["retrieval_miss_split_floor"][half]
                    sub += [f"{_signed(delta)} / ({fl['a_only']}, {fl['b_only']})"]
                elif has_floor:
                    sub += [""]
                rows.append(sub)
    return _render_table(header, rows)


def _signed(value: int) -> str:
    return f"+{value}" if value > 0 else str(value)


class PackMismatch(RuntimeError):
    """Two runs made over DIFFERENT packs are not a paired comparison (plan §4.5 "over the same
    pack sha"). Refused rather than rendered (review finding 12).

    Also raised when the pack FILE passed as ``--pack`` is not the pack a run was made over
    (E10 minor 20): the census is rolled up over the items this process read, so a ``--pack``
    that disagrees with the run header scores one pack's answers against another pack's items.
    """


class GraderRubricMismatch(RuntimeError):
    """PREREG §9 refusal 2, MECHANISED (E10 finding 6): two runs graded under different
    ``rubric-grader.md`` shas are not a paired comparison — the instrument itself moved between
    them. Names BOTH shas and where each was read."""


class WithinRunGraderDrift(GraderRubricMismatch):
    """E10 minor 5: ONE run whose own carriers disagree — ``grades.jsonl``'s header says one
    sha and ``raw.jsonl``'s header another, because the rubric was edited between the grading
    leg and the fold. A subclass, not a sibling in name only: the CLI's refusal handler and its
    exit 7 are the same act, and the reading is the same one (which instrument this stands on)."""


class GraderViewMismatch(GraderRubricMismatch):
    """OI-532: two runs whose grades were read off DIFFERENT grader views (``answer`` vs ``shipped``) under the same
    rubric sha. The view is the grader's input, so a pairing across it compares two instruments; a subclass so the
    CLI's refusal handler and exit 7 are the same act."""


def refuse_cited_view_drift(run_a: Run, run_b: Run) -> None:
    """Refuse a pairing whose two GRADED sides name different grader views (OI-532). A side with no grades at all
    has no view and is never refused on this axis."""
    view_a, view_b = run_a.cited_view(), run_b.cited_view()
    if view_a is None or view_b is None or view_a == view_b:
        return
    raise GraderViewMismatch(
        f"run A `{run_a.label}` was graded under cited_view {view_a!r} and run B `{run_b.label}` under "
        f"{view_b!r} — OI-532: the answer-cited and the shipped grader views are two instruments (an absent stamp "
        "is the pre-OI-532 shipped view); re-derive one side with grade_prep --cited-view to pair them"
    )


def refuse_grader_drift(run_a: Run, run_b: Run) -> None:
    """Refuse a pairing across a changed grader rubric.

    Three cases, and the middle one is E10 minor 4 (an unstamped side used to pair silently):

    * BOTH sides unstamped — nothing to compare on this axis and no asymmetry to hide, so it is
      REPORTED (the markdown carries a ``recorded none`` line for each) and not refused. Two old
      artefacts are a pairing the owner can read as such; refusing would only forbid re-scoring
      logs written before the stamp existed.
    * ONE side unstamped — the other side names an instrument this one does not, so the pairing
      is unreadable unless the unstamped side is a ``--replay`` leg, which stamps no sha of its
      own by construction (it re-emits records recorded elsewhere). A live unstamped side is
      REFUSED, naming WHICH run lacks the sha.
    * Both stamped and different — the original refusal.
    """
    sha_a, sha_b = run_a.grader_sha(), run_b.grader_sha()
    if sha_a is None and sha_b is None:
        return
    if sha_a is None or sha_b is None:
        unstamped, stamped = (run_a, run_b) if sha_a is None else (run_b, run_a)
        missing, named = ("A", "B") if sha_a is None else ("B", "A")
        if unstamped.is_replay():
            return
        raise GraderRubricMismatch(
            f"run {missing} `{unstamped.label}` recorded NO rubric_grader_sha (carriers read: "
            f"{sorted(unstamped.grader_sha_readings()) or 'none'}) and is not a --replay leg, "
            f"while run {named} `{stamped.label}` was graded under {stamped.grader_sha()} "
            f"{sorted(stamped.grader_sha_readings())} — PREREG §9 refusal 2: one side names an "
            "instrument the other does not, so the pair cannot be read as one comparison"
        )
    if sha_a == sha_b:
        return
    raise GraderRubricMismatch(
        f"run A `{run_a.label}` was graded under rubric_grader_sha {sha_a} "
        f"{sorted(run_a.grader_sha_readings())} and run B `{run_b.label}` under {sha_b} "
        f"{sorted(run_b.grader_sha_readings())} — PREREG §9 refusal 2: a paired comparison "
        "across a changed grader rubric compares two instruments, not two runs"
    )


class GraderModelMismatch(RuntimeError):
    """Owner ruling 3, session 85: two runs graded by DIFFERENT grader models are not a paired
    comparison — the reader moved between them. An amendment BY CITATION of PREREG §9 refusal 2
    (the PREREG file itself is not edited), mechanised here beside the rubric-sha arm."""


def refuse_grader_model_drift(run_a: Run, run_b: Run) -> None:
    """Refuse a pairing whose two sides name DIFFERENT grader models; report an unstamped side.

    An unstamped side is not refused: run 1 was graded before the stamp existed, and forbidding a
    re-score of it would delete a reading rather than protect one. The asymmetry is carried into
    the report instead (``grader_model`` names the stamped side and ``recorded none`` the other),
    so nobody reads such a pair as two runs under one reader.
    """
    model_a, model_b = run_a.grader_model(), run_b.grader_model()
    if model_a is None or model_b is None or model_a == model_b:
        return
    raise GraderModelMismatch(
        f"run `{run_a.label}` was graded by {model_a!r} and run `{run_b.label}` by "
        f"{model_b!r} — owner ruling 3 (session 85): grader identity is part of the instrument, "
        "so a pairing across two graders compares two readers, not two runs"
    )


def refuse_pack_drift(run: Run, pack_sha256: str | None) -> None:
    """E10 minor 20: the ``--pack`` file must BE the pack the run was made over."""
    recorded = run.header.get("pack_sha256")
    if pack_sha256 is None or not isinstance(recorded, str) or not recorded:
        return
    if recorded != pack_sha256:
        raise PackMismatch(
            f"run `{run.label}` was made over pack sha {recorded} but --pack hashes to "
            f"{pack_sha256} — the census would score one pack's answers against another "
            "pack's items"
        )


def refuse_amendment_drift(run: Run, amendment_sha256: str | None) -> None:
    """R-132-3: a run DRIVEN through a registered amendment (its ``raw.jsonl`` header names one) is scored only
    through that same amendment. A run with no amendment stamp (a frozen-pack run, e.g. the W8-2 baseline) may be
    scored through one: it is then re-censused over the amendment's kept ids, never re-checked."""
    logged = (run.header.get("pack_amendment") or {}).get("sha256")
    if logged is None or logged == amendment_sha256:
        return
    raise PackMismatch(
        f"run `{run.label}` was driven through pack amendment {logged} but is scored "
        + (f"through {amendment_sha256}" if amendment_sha256 else "with no --amendment")
        + " — one reading reads one item set"
    )


def build_report(
    items: dict[str, SurgeItem],
    run_a: Run,
    run_b: Run | None = None,
    *,
    run_c: Run | None = None,
    reanchor_report: dict[str, Any] | None = None,
    pack_sha256: str | None = None,
    pack_amendment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from datetime import UTC, datetime

    amendment_sha = None if pack_amendment is None else str(pack_amendment.get("sha256"))
    for run in (run_a, run_b, run_c):
        if run is not None:
            refuse_amendment_drift(run, amendment_sha)
    refuse_pack_drift(run_a, pack_sha256)
    if run_b is not None:
        refuse_pack_drift(run_b, pack_sha256)
        refuse_grader_drift(run_a, run_b)
        refuse_grader_model_drift(run_a, run_b)
        refuse_cited_view_drift(run_a, run_b)
    if run_c is not None:
        refuse_pack_drift(run_c, pack_sha256)
        refuse_grader_drift(run_a, run_c)
        refuse_grader_model_drift(run_a, run_c)
        refuse_cited_view_drift(run_a, run_c)
        if run_b is not None:
            # MINOR-2 (review fold): with run A UNSTAMPED (run 1's own artefacts — the P5
            # posture) neither A-vs-B nor A-vs-C fires on the grader model, and the `delta /
            # floor` column would then divide one reader's delta by another reader's spread.
            # The floor and the delta must sit under the SAME instrument, so B and C are
            # compared to each other directly, on both the rubric sha and the grader model.
            refuse_grader_drift(run_b, run_c)
            refuse_grader_model_drift(run_b, run_c)
            refuse_cited_view_drift(run_b, run_c)
    a = census(items, run_a)
    report: dict[str, Any] = {
        "utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "n_pack_items": len(items),
        "classes": list(CLASSES),
        "pack_sha256": pack_sha256,
        "grader_rubric_sha": {
            "run_a": run_a.grader_sha(),
            **({"run_b": run_b.grader_sha()} if run_b is not None else {}),
        },
        # E10 minor 5: the readings PER CARRIER, so a run standing on one sha and a run whose
        # three carriers happen to agree are distinguishable in the record.
        "grader_rubric_sha_readings": {
            "run_a": run_a.grader_sha_readings(),
            **({"run_b": run_b.grader_sha_readings()} if run_b is not None else {}),
        },
        "run_a": a,
    }
    if pack_amendment is not None:
        # R-132-3 / LSV wiring rule (a): pack_sha256 above is the FROZEN sha; the amendment is recorded beside it.
        report["pack_amendment"] = dict(pack_amendment)
    # Owner ruling 3: recorded ONLY when at least one side names a grader model. Two unstamped
    # sides (run 1's own artefacts) add no key, which is what keeps the MINOR-5 byte pin true.
    models = {
        "run_a": run_a.grader_model(),
        **({"run_b": run_b.grader_model()} if run_b is not None else {}),
        **({"run_c": run_c.grader_model()} if run_c is not None else {}),
    }
    if any(models.values()):
        report["grader_model"] = models
    if run_b is not None:
        sha_a = run_a.header.get("pack_sha256")
        sha_b = run_b.header.get("pack_sha256")
        if sha_a and sha_b and sha_a != sha_b:
            raise PackMismatch(
                f"run A was made over pack sha {sha_a} and run B over {sha_b} — a paired "
                "difference across two packs compares nothing"
            )
        b = census(items, run_b)
        restricted: set[str] | None = None
        if reanchor_report is not None:
            report["reanchor"] = {
                "items_anchored": len(reanchor_report.get("items_anchored", [])),
                "items_partial": reanchor_report.get("items_partial", []),
                "items_unanchored": reanchor_report.get("items_unanchored", []),
                "items_visual_unlooked": reanchor_report.get("items_visual_unlooked", []),
                "states": reanchor_report.get("states", {}),
            }
            restricted = set(reanchor_report.get("items_anchored", []))
            restricted |= {
                unit_id
                for unit_id, item in items.items()
                if not item.evidence  # unanswerable items carry no span to anchor
            }
        report["run_b"] = b
        report["paired"] = paired(
            items,
            a,
            b,
            restricted_to=restricted,
            grades_a=run_a.grades,
            grades_b=run_b.grades,
            **({"checks_a": run_a.checks, "checks_b": run_b.checks} if run_c is not None else {}),
        )
        if run_c is not None:
            _add_stable_core(report, items, run_a, run_b, run_c, a, b, restricted=restricted)
    return report


def _add_stable_core(
    report: dict[str, Any],
    items: dict[str, SurgeItem],
    run_a: Run,
    run_b: Run,
    run_c: Run,
    a: dict[str, Any],
    b: dict[str, Any],
    *,
    restricted: set[str] | None,
) -> None:
    """The ``--stable-core`` additions — step-4 plan §1 rules 2 and 3, §2 lane B item 1.

    Run C is a REPEAT of run A on unchanged code, so the A-vs-C flips are one draw of the
    instrument's own movement between identical runs: they are printed beside every A-to-B delta
    as that class's ``(A-only, B-only)`` spread. The STABLE CORE is the set of items whose class
    set was the same in A and C; a delta over it is a lower bound on the effect, because the core
    is the part of the pack the instrument does not move on by itself.

    Nothing here is compared with anything: the spread is printed, never applied.
    """
    sha_a = run_a.header.get("pack_sha256")
    sha_c = run_c.header.get("pack_sha256")
    if sha_a and sha_c and sha_a != sha_c:
        raise PackMismatch(
            f"run A was made over pack sha {sha_a} and the --stable-core run over {sha_c} — a "
            "repeat over another pack is not a reading of this instrument's own movement"
        )
    c = census(items, run_c)
    floor_pair = paired(
        items,
        a,
        c,
        restricted_to=restricted,
        grades_a=run_a.grades,
        grades_b=run_c.grades,
        checks_a=run_a.checks,
        checks_b=run_c.checks,
    )
    a_map, b_map, c_map = a["per_item_classes"], b["per_item_classes"], c["per_item_classes"]
    core = {u for u in set(a_map) & set(c_map) if set(a_map[u]) == set(c_map[u])}
    compared = set(a_map) & set(b_map)
    if restricted is not None:
        compared &= restricted
    report["run_c"] = c
    report["paired"]["floor_run"] = run_c.label
    report["paired"]["floor_n_items_compared"] = floor_pair["n_items_compared"]
    report["paired"]["floor"] = {
        cls: {
            "a_only": floor_pair["class_flips"][cls]["a_only"],
            "b_only": floor_pair["class_flips"][cls]["b_only"],
        }
        for cls in CLASSES
    }
    report["paired"]["retrieval_miss_split_floor"] = {
        half: {"a_only": row["a_only"], "b_only": row["b_only"]}
        for half, row in floor_pair["retrieval_miss_split"].items()
    }
    report["paired"]["class_deltas"] = {
        cls: {
            "count_a": report["paired"]["class_flips"][cls]["a_only"]
            + report["paired"]["class_flips"][cls]["both"],
            "count_b": report["paired"]["class_flips"][cls]["b_only"]
            + report["paired"]["class_flips"][cls]["both"],
            "delta": report["paired"]["class_flips"][cls]["b_only"]
            - report["paired"]["class_flips"][cls]["a_only"],
        }
        for cls in CLASSES
    }
    core_pair = paired(
        items,
        a,
        b,
        restricted_to=core & compared,
        grades_a=run_a.grades,
        grades_b=run_b.grades,
        checks_a=run_a.checks,
        checks_b=run_b.checks,
        anchored=restricted is not None,
    )
    core_pair["stable_core_n"] = len(core & compared)
    core_pair["stable_core_run"] = run_c.label
    core_pair["class_deltas"] = {
        cls: {
            "count_a": core_pair["class_flips"][cls]["a_only"]
            + core_pair["class_flips"][cls]["both"],
            "count_b": core_pair["class_flips"][cls]["b_only"]
            + core_pair["class_flips"][cls]["both"],
            "delta": core_pair["class_flips"][cls]["b_only"]
            - core_pair["class_flips"][cls]["a_only"],
        }
        for cls in CLASSES
    }
    report["paired_stable_core"] = core_pair


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.score",
        description="The committed paired scorer: class census, per-stratum rollups, paired "
        "differences, concurrency and canary readings. Counts only.",
    )
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument("--run-a", required=True, type=Path)
    ap.add_argument("--run-b", type=Path, default=None)
    ap.add_argument(
        "--stable-core",
        type=Path,
        default=None,
        dest="run_c",
        help="a THIRD run root — a repeat of run A on unchanged code. Adds the per-class floor "
        "columns, the retrieval_miss split and the paired table restricted to the items whose "
        "class set agreed between run A and this repeat. Without it the report is byte-identical "
        "to what this scorer wrote before the option existed.",
    )
    ap.add_argument("--reanchor", type=Path, default=None)
    ap.add_argument(
        "--amendment",
        type=Path,
        default=None,
        help="a registered re-anchor amendment of the pack (R-132-3): the census reads the items it keeps, "
        "pack_sha256 stays the frozen file's sha, and the paired restriction is the amendment-DERIVED view "
        "(surge.amendment.reanchor_view) — a --reanchor given beside it must be that view of THIS amendment "
        "(derived_from_amendment_sha256), never the raw ladder reading; refused (rc 7) otherwise.",
    )
    ap.add_argument("--out-dir", required=True, type=Path)
    args = ap.parse_args(argv)

    from surge.amendment import AmendmentError, load_chain_items, read_amendment, reanchor_view

    try:
        chain = load_chain_items(args.pack, args.amendment)
    except (OSError, ValueError) as exc:
        print(f"REFUSED: amendment: {exc}", file=sys.stderr)
        return 7
    items = {item.id: item for item in chain.items}
    pack_sha256 = chain.frozen_sha256
    run_a = Run(args.run_a, label=args.run_a.name)
    run_b = Run(args.run_b, label=args.run_b.name) if args.run_b else None
    run_c = Run(args.run_c, label=args.run_c.name) if args.run_c else None
    if run_c is not None and run_b is None:
        print("REFUSED: --stable-core needs --run-b: it qualifies a PAIRING", file=sys.stderr)
        return 7
    reanchor = json.loads(args.reanchor.read_text(encoding="utf-8")) if args.reanchor else None
    derived_from = None if reanchor is None else reanchor.get("derived_from_amendment_sha256")
    if chain.amendment is None and derived_from is not None:
        print(
            "REFUSED: --reanchor is an amendment-derived view but no --amendment was given — the census "
            "would read the frozen spans under the amended restriction",
            file=sys.stderr,
        )
        return 7
    if chain.amendment is not None:
        if reanchor is not None and derived_from != chain.amendment["sha256"]:
            print(
                f"REFUSED: --reanchor {args.reanchor} is not the view derived from --amendment "
                f"{chain.amendment['sha256']} (it names {derived_from!r}; the raw ladder reading names "
                "none) — LSV wiring rule (b)",
                file=sys.stderr,
            )
            return 7
        if reanchor is None:
            frozen = load_chain_items(args.pack).items
            amendment, amendment_sha = read_amendment(args.amendment)
            try:
                reanchor = reanchor_view(
                    frozen, amendment, content_hash=pack_sha256, amendment_sha256=amendment_sha
                )
            except AmendmentError as exc:  # pragma: no cover — load_chain_items applied it already
                print(f"REFUSED: amendment: {exc}", file=sys.stderr)
                return 7
    try:
        report = build_report(
            items,
            run_a,
            run_b,
            run_c=run_c,
            reanchor_report=reanchor,
            pack_sha256=pack_sha256,
            pack_amendment=chain.amendment,
        )
    except (PackMismatch, GraderRubricMismatch, GraderModelMismatch) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 7
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (args.out_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps(report["run_a"]["class_multiset"], sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
