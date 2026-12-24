"""OI-11 / W8-4 step 2b — derive NUMBERS AND PROVENANCE from pilot / replicate run roots.

    python -m ocr_bakeoff.derive --run <run_dir> [--run <run_dir2>] --kind pilot|replicate \
        [--silver-pack <pack dir>] [--floor F] [--language ru] --out <json>
    python -m ocr_bakeoff.derive --run <hybrid run_dir> --kind candidate \
        --bounds <the pinned step-2b derive/E3-*.json> [--set <page set>] --out <json>

There is no verdict in this file, by rule: the bake-off's bars live in
``eval/packs/ocr-bakeoff/PREREG-oi11.md``, this is the instrument that feeds them, and a
diagnostic is not a gate (D-IMPL-278 decision 1). A unit test greps the output for a verdict
token.

``--kind pilot`` reads one or more incumbent/hybrid pilot legs and reports, per run and per
substrate: the closed-vocabulary runaway counts (the spellings ``km.ingest.ocr._runaway_reason``
and ``normalize.detect_degenerate`` actually emit), near-blank and empty outputs
(``ocr.alnum_count`` against ``[ocr].near_blank_min_alnum``), escalations, invalid dots
responses, ``Picture`` incidence, ``Table`` elements and the subset carrying
``colspan=``/``rowspan=``, pages/hour at the recorded width, per-page wall quantiles and
completion tokens. From the incumbent's SET-K leg it derives the REPORT-ONLY ``k_pilot_en``
(plan Rev 2 §2.3) — the gated ``k`` comes from the replicate legs, never from the pilot.

``--kind replicate`` scores TWO incumbent replicates of the same set against a silver pack
(``eval/tools/ocr_silver_score.score_page``, masks via ``load_uncertain_spans``) and derives
the medians ``m1``/``m2``, ``replicate_ratio``, ``ratio_max`` and its absolute equivalent at
the population's frozen floor (plan §2.2), plus the GATED ``k = |c_rep1 - c_rep2| + 1`` and
``c_inc = ceil(mean(c_rep1, c_rep2))`` per substrate from the same pair (plan Rev 2 §2.3).

``--kind candidate`` (W8-4 session-98 step 3, row 2) scores ONE candidate (hybrid) run root
against the silver pack through the SAME call ``--kind replicate`` uses — :func:`_score_run`,
i.e. ``ocr_silver_score.score_page`` with ``load_uncertain_spans`` masks — and compares its
median CER and its per-class runaway counts against a PINNED bounds file passed by path
(``--bounds``), read BY KEY and never retyped: ``m_inc``, ``ratio_max`` / ``abs_max``, and the
``k`` block's ``k`` / ``c_inc`` per class for that file's substrate. There is ONE scoring path
in this module and the candidate kind uses it; the pack and the language are taken FROM the
bounds file, so a candidate cannot be scored against a different mask, language or pack than
the replicates it is compared with. The emitted labels are the NEUTRAL
``inside_bound`` / ``within_tolerance`` / ``beyond_tolerance`` of plan §2.2 and each bar
carries a ``status`` of ``gated`` or ``report_only`` — never a verdict.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ocr_bakeoff import collapse_by_unit, ever_error_units

REPO_ROOT = Path(__file__).resolve().parents[3]
PILOT_MANIFEST = REPO_ROOT / "eval" / "packs" / "ocr-bakeoff" / "pilot" / "manifest.json"

#: The CLOSED runaway vocabulary (D-IMPL-262), in the spellings the emitters write:
#: ``repetition_detected`` (the vLLM scheduler abort, normalised from a native
#: ``finish_reason == "repetition"``), ``incrementing_drift`` (``km.ingest.ocr_drift``),
#: ``length`` (the decode cap), and ``repetition`` / ``low-entropy``
#: (``normalize.detect_degenerate``). Anything else is reported as ``other:<value>`` rather
#: than dropped — an unknown reason is a finding, not a rounding error.
RUNAWAY_VOCABULARY = (
    "repetition_detected",
    "incrementing_drift",
    "length",
    "repetition",
    "low-entropy",
)
#: The convention floor of ``ratio_max`` (plan §2.2). A CONVENTION, not a measured noise
#: floor — D-IMPL-253's warning applies: surviving it is not evidence.
#: The hybrid arm's dots alias when a run's ``request_shape`` does not name one. It is the only
#: alias the dots layout call is ever made under (CLAUDE.md's model-access paragraph).
DOTS_MODEL_FALLBACK = "km-ocr-dots"
RATIO_CONVENTION_FLOOR = 1.4
#: Pre-registered cap on the incumbent's OWN replicate spread: a bound wider than this is not a
#: bound, it is the instrument's noise, and the population reads REPORT-ONLY (plan-review MAJOR 7).
RATIO_SPREAD_CAP = 2.0
#: The ABS-DELTA form (the EN real-scan population): the convention floor is the 1.4x convention
#: at the P3/ru frozen floor, 0.4 * 0.00705 = 0.0028, and the spread cap is 0.01 absolute CER.
ABS_CONVENTION_FLOOR = 0.0028
ABS_SPREAD_CAP = 0.01
#: The form a set takes when ``--form`` is not given. Everything defaults to the ratio form; the
#: EN real-scan replicate population is abs-delta on the median.
FORM_BY_SET = {"rep-p3-en": "absdelta"}
#: The gated substrates and their replicate sets (plan Rev 2 §2.3): 35 RU + 84 EN = the 119
#: gated pages. ``k`` is derived per substrate from the incumbent's replicate pair and the two
#: are NEVER pooled.
GATED_REPLICATE_SETS = {"rep-p3-ru": "synthetic_ru", "rep-p3-en": "real_en"}
#: The PACK language of each replicate set (plan §2.2 scores with the PACK's language; work
#: review round 1, NOTE 1 — a global `ru` default would stamp the EN pack's rows wrongly).
LANGUAGE_BY_SET = {"rep-p3-ru": "ru", "rep-p2-light": "ru", "rep-p3-en": "en"}
#: The FROZEN incumbent floor each replicate population is published against, by CELL KEY in
#: ``eval/packs/ocr-bakeoff/ceilings/cer.json`` (work review round 1, NOTE 2). ``--floor`` stays a
#: CLI argument, but it is CHECKED against the frozen cell and a disagreement REFUSES.
FLOOR_KEY_BY_SET = {"rep-p3-ru": "P3/ru", "rep-p2-light": "P2/ru/light", "rep-p3-en": "P3/en"}
CEILINGS_PATH = REPO_ROOT / "eval" / "packs" / "ocr-bakeoff" / "ceilings" / "cer.json"
#: The plan quotes the frozen floors rounded to five significant figures (0.00705, 0.00618), so a
#: CLI value agreeing to four decimal places is the SAME floor; anything further apart is not.
FLOOR_TOLERANCE = 5e-5
DEFAULT_FORM = "ratio"
NEAR_BLANK_MIN_ALNUM_FALLBACK = 10

# ------------------------------------------------------- step 3: the candidate comparison

#: The THREE neutral labels of plan §2.2. No verdict token is ever emitted beside them.
LABEL_INSIDE = "inside_bound"
LABEL_WITHIN = "within_tolerance"
LABEL_BEYOND = "beyond_tolerance"
#: The populations whose CER bar the pin GATES (W8-4 session-98 step-3 plan §2.2 table).
GATED_CER_SETS = ("rep-p3-ru", "rep-p2-light")
#: The EN real-scan CER bar reads ``"report_only": false`` in its own bounds file and is
#: nevertheless REPORT-ONLY at the pin. That is an OVERRIDE, carried here with its citation so a
#: reader never has to reconcile the two: the file records what the step-2b derivation computed,
#: the owner's decision records what the bar IS.
EN_REPORT_ONLY_CITATION = (
    "owner decision D1 (c), chat 2026-09-19 (step-3 plan §2.2 table, §3): the EN abs-delta bar "
    "has no known-worse case on record, so it is read and never gated. This OVERRIDES the "
    "bounds file's own report_only value."
)
REPORT_ONLY_CER_SETS = {"rep-p3-en": EN_REPORT_ONLY_CITATION}
#: §2.7's denominator: the P2 near-blank pages, derived from the FROZEN leg the pinned
#: ``ceilings/runaway.json`` cell names as its ``flag_source`` and cross-checked against that
#: cell's own count. Never a hand-typed id list.
NEAR_BLANK_FROZEN_LEG = (
    REPO_ROOT / "eval/reports/session-69/e6/w1-ingestion/incumbent/tier2/ocr.json"
)
NEAR_BLANK_CELL = "P2/leg_sample"
NEAR_BLANK_PACK = "ocr-fable-ru"
RUNAWAY_CEILINGS_PATH = REPO_ROOT / "eval" / "packs" / "ocr-bakeoff" / "ceilings" / "runaway.json"


# ------------------------------------------------------------------------ run loading


@dataclass
class Run:
    path: Path
    header: dict = field(default_factory=dict)
    summary: dict = field(default_factory=dict)
    #: The LAST row per ``unit_id`` (see :func:`ocr_bakeoff.collapse_by_unit`).
    rows: list[dict] = field(default_factory=list)
    #: Rows a ``--resume`` superseded, per unit id — never counted as pages, never dropped.
    superseded: dict[str, list[dict]] = field(default_factory=dict)

    @property
    def arm(self) -> str:
        return str(self.header.get("arm") or self.summary.get("arm") or "")

    @property
    def set_name(self) -> str:
        return str(self.header.get("set") or self.summary.get("set") or "")

    @property
    def set_names(self) -> list[str]:
        """Every page set this run covers (a union run carries several)."""
        records = self.header.get("sets") or self.summary.get("sets") or []
        names = [str(r["set"]) for r in records if isinstance(r, dict) and r.get("set")]
        if names:
            return names
        return [n for n in self.set_name.split("+") if n]

    def rows_in_set(self, name: str) -> list[dict]:
        """Rows attributed to ``name`` — a page in several sets counts in each of them."""
        return [r for r in self.rows if name in (r.get("sets") or self.set_names)]

    @property
    def width(self) -> int:
        return int(self.header.get("width") or self.summary.get("width") or 0)

    @property
    def near_blank_min_alnum(self) -> int:
        shape = self.header.get("request_shape") or self.summary.get("request_shape") or {}
        return int(shape.get("near_blank_min_alnum") or NEAR_BLANK_MIN_ALNUM_FALLBACK)

    @property
    def dots_model(self) -> str:
        """The alias the dots layout call was made under, off the run's own request shape."""
        shape = self.header.get("request_shape") or self.summary.get("request_shape") or {}
        return str(shape.get("hybrid_dots_model") or DOTS_MODEL_FALLBACK)

    @property
    def ok_rows(self) -> list[dict]:
        return [r for r in self.rows if not r.get("error")]

    @property
    def error_rows(self) -> list[dict]:
        return [r for r in self.rows if r.get("error")]

    @property
    def resumed(self) -> bool:
        return bool(self.summary.get("resumed") or self.superseded)

    @property
    def transport_error_units_ever(self) -> list[str]:
        """Units that failed transport/unclassified on ANY invocation, resumes included."""
        return ever_error_units(self.rows, self.superseded, ("transport", "unclassified"))

    @property
    def transport_error_rows(self) -> list[dict]:
        """Transport + unclassified: the VOID predicate (plan-review MAJOR 5).

        A CONTENT failure (``dots_layout_failed``) is a reading ABOUT the arm and is counted as
        its own class instead of voiding the leg; an unclassified failure is conservatively
        treated as transport, because a failure nobody classified is not evidence.
        """
        return [r for r in self.error_rows if r.get("error_kind") != "content"]


def load_run(run_dir: Path | str) -> Run:
    """Read ``<run>/raw.jsonl`` + ``<run>/summary.json`` (both written by ``pilot.py``)."""
    path = Path(run_dir)
    raw = path / "raw.jsonl"
    header: dict = {}
    rows: list[dict] = []
    for line in raw.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("kind") == "pilot_header":
            header = row
        elif row.get("kind") == "header":
            continue
        elif row.get("unit_id") or row.get("page_id"):
            rows.append(row)
    summary_path = path / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    # MAJOR 1: a resumed leg's log holds the errored row AND its retry for the same page. Every
    # count here reads the LAST row per unit; the superseded rows stay reachable by key.
    latest, superseded = collapse_by_unit(rows)
    return Run(path=path, header=header, summary=summary, rows=latest, superseded=superseded)


# --------------------------------------------------------------------------- helpers


def _pct(values: list[float], q: float) -> float | None:
    """Linear-interpolated percentile (an empty denominator is None, never 0.0)."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    pos = (len(ordered) - 1) * q
    low = math.floor(pos)
    high = math.ceil(pos)
    if low == high:
        return float(ordered[low])
    return float(ordered[low] + (ordered[high] - ordered[low]) * (pos - low))


def _median(values: list[float]) -> float | None:
    return float(statistics.median(values)) if values else None


def runaway_counts(rows: list[dict]) -> dict[str, int]:
    counts = dict.fromkeys(RUNAWAY_VOCABULARY, 0)
    for row in rows:
        reason = row.get("runaway_reason")
        if not reason:
            continue
        key = reason if reason in counts else f"other:{reason}"
        counts[key] = counts.get(key, 0) + 1
    return counts


def _strip_json_fence(raw: str) -> str:
    from km.ingest.ocr import _strip_json_fence as strip

    return strip(raw)


def _table_census(rows: list[dict]) -> tuple[int, int]:
    """``(Table elements, the subset whose HTML carries colspan=/rowspan=)`` over dots JSON."""
    total = 0
    spanning = 0
    for row in rows:
        raw = row.get("dots_layout_json")
        if not raw:
            continue
        try:
            # The SAME reader production uses (MINOR 4): dots often fences its JSON, and
            # ``json.loads`` on a fenced body reads 0 Table elements on every such page.
            elements = json.loads(_strip_json_fence(raw))
        except Exception:  # noqa: BLE001 - counted separately as dots_json_invalid
            continue
        if not isinstance(elements, list):
            continue
        for el in elements:
            if not isinstance(el, dict) or el.get("category") != "Table":
                continue
            total += 1
            text = str(el.get("text") or "").lower()
            if "colspan=" in text or "rowspan=" in text:
                spanning += 1
    return total, spanning


def dots_escalated_of(row: dict, dots_model: str) -> tuple[bool | None, str]:
    """``(was the DOTS layout call retried at 16,384?, how that was read)``.

    A SEPARATE predicate from ``escalated``, which is km-ocr's own escalate-once at
    ``[ocr].max_tokens_escalate`` (8192): ``pilot._escalated`` tests ``max_tokens ==
    escalate_tokens``, and a dots retry at ``[ocr].hybrid_dots_max_tokens_escalate`` (16384) is
    not that value, so ``escalated`` reads 0 by construction for the dots escalation (escalation
    review round 2, N1). Two predicates, two names — never pooled.

    ``pilot.py`` writes ``dots_escalated`` per row since session 98. A row RECORDED BEFORE that
    does not carry the key; its ``calls`` still do, so the reading is recovered from them (more
    than one call on the dots alias is a retry) and the recovery is reported rather than
    silently blended. A row with neither is UNKNOWN — never "not escalated".
    """
    value = row.get("dots_escalated")
    if isinstance(value, bool):
        return value, "key"
    calls = row.get("calls")
    if isinstance(calls, list) and calls:
        return len([c for c in calls if (c or {}).get("alias") == dots_model]) > 1, "calls"
    return None, "unknown"


def dots_escalation_block(rows: list[dict], dots_model: str) -> dict:
    """The §N1 reading: the dots escalate-once count, beside ``escalated`` and never inside it."""
    readings = [dots_escalated_of(row, dots_model) for row in rows]
    escalated = sum(1 for value, _ in readings if value is True)
    not_escalated = sum(1 for value, _ in readings if value is False)
    unknown = sum(1 for value, _ in readings if value is None)
    return {
        "pages": len(rows),
        "escalated": escalated,
        "not_escalated": not_escalated,
        # Rows whose escalation could not be read at all: NOT counted as zero, because "we could
        # not tell" and "it did not happen" are different facts.
        "unknown": unknown,
        "read_from": {
            "key": sum(1 for _, how in readings if how == "key"),
            "calls": sum(1 for _, how in readings if how == "calls"),
            "unknown": unknown,
        },
        "dots_model": dots_model,
        "predicate": (
            "more than one call on the dots alias — the retry at "
            "[ocr].hybrid_dots_max_tokens_escalate (16384). It is NOT `escalated`, which is "
            "km-ocr's own escalate-once at [ocr].max_tokens_escalate (8192) and cannot see a "
            "dots retry (escalation review round 2, N1)"
        ),
    }


def _error_classes(rows: list[dict]) -> dict[str, int]:
    """Error rows by ``error_class`` (``dots_layout_failed`` is the content class)."""
    counts: dict[str, int] = {}
    for row in rows:
        key = str(row.get("error_class") or "unclassified")
        counts[key] = counts.get(key, 0) + 1
    return counts


def _value_counts(rows: list[dict], key: str) -> dict[str, int]:
    """Non-null values of ``key`` by count (an absent signal is simply not counted)."""
    counts: dict[str, int] = {}
    for row in rows:
        value = row.get(key)
        if value is None:
            continue
        counts[str(value)] = counts.get(str(value), 0) + 1
    return counts


def _dots_fallback(ok: list[dict]) -> int | str:
    """Count the hybrid-fallback pages, or say ``unknown`` — never guess (W8-4).

    The count is read off the row's ``hybrid_route`` mark, which ``pilot.transcribe_one``
    takes from the returned ``OCRResult``. Rows written BEFORE that mark existed carry no key,
    and the call list cannot recover it: a dots call with ``error`` None followed by a km-ocr
    call is what BOTH a ``Picture`` re-route and a fallback look like. So an unmarked
    population reads ``"unknown"`` and a partly-marked one says how much of it is unmarked —
    an under-count printed as a number would be read as "no fallbacks happened".
    """
    unmarked = [r for r in ok if "hybrid_route" not in r]
    if len(unmarked) == len(ok) and ok:
        return "unknown (rows predate the hybrid_route mark)"
    if unmarked:
        return (
            f"unknown (partial: {len(ok) - len(unmarked)} of {len(ok)} rows marked, "
            f"{sum(1 for r in ok if r.get('hybrid_route') == 'dots_fallback')} of those fell back)"
        )
    return sum(1 for r in ok if r.get("hybrid_route") == "dots_fallback")


def _fraction_of(n: int | str, denominator: int) -> float | str | None:
    """``n / denominator``, or the SAME ``unknown …`` string ``n`` carries (never a guess)."""
    if not isinstance(n, int):
        return n
    return (n / denominator) if denominator else None


def dots_fallback_reading(scored_rows: list[dict], records: dict[str, dict]) -> dict:
    """The fold-F3 reading over ONE set's SCORED population (round-1 MAJOR 1 (i)).

    WHY IT EXISTS. ``_score_run`` iterates ``run.ok_rows`` with no route filter, so a page the
    hybrid transcribed through its FALLBACK leg — i.e. a page ``km-ocr`` transcribed — is POOLED
    into the candidate median and into every bar computed from it. The consequence is not a bug
    and is not fixed here (the owner's ruling (a) stands): it is that the parity bars move TOWARD
    parity as dots degrades, because each fallen-back page contributes the incumbent's own error.
    A fully broken dots arm would read exactly ``m_inc`` and label ``inside_bound``.

    So the pooling is PUBLISHED, never gated: the count, the fraction over the scored pages, and
    a companion median over the pages that were NOT fallbacks. REPORT-ONLY — no bar, no
    threshold, no verdict (D-IMPL-278 decision 1); whether a fallback fraction voids the dots
    reading is an owner decision taken elsewhere, and this instrument may not pre-empt it.

    An UNMARKED population (rows written before the ``hybrid_route`` mark) reads the same
    ``unknown …`` string :func:`_dots_fallback` produces, and the companion is ``None``: the call
    list cannot recover the route — a dots call followed by a km-ocr call is what a ``Picture``
    re-route looks like too — and a 0 printed there would read as "no fallbacks happened".
    """
    scored_n = len(scored_rows)
    # An EMPTY scored population is not "0 fallbacks": `_dots_fallback([])` returns the int 0,
    # and 0 read without its denominator is exactly the "no fallbacks happened" inference this
    # helper exists to refuse. FOUND BY THE EXECUTED C4 RUN, not by reading — on
    # `full-p3-rest` / `p4b` (0 scored pages, and every row PRE-mark) the block read `0` while
    # the counts block over the same run read `unknown`.
    n: int | str = (
        _dots_fallback(scored_rows) if scored_n else "not applicable (no scored page in this set)"
    )
    companion: float | None = None
    companion_n: int | None = None
    if isinstance(n, int):
        kept = [
            float(records[page_id]["cer"])
            for page_id in (
                str(r.get("page_id") or r.get("unit_id"))
                for r in scored_rows
                if r.get("hybrid_route") != "dots_fallback"
            )
            if page_id in records and records[page_id].get("cer") is not None
        ]
        companion, companion_n = _median(kept), len(kept)
    return {
        "dots_fallback_n": n,
        "dots_fallback_fraction": _fraction_of(n, scored_n),
        "dots_fallback_scored_pages": scored_n,
        "dots_fallback_population": (
            f"the {scored_n} SCORED pages of this set — the population m_cand is the median of"
        ),
        "m_cand_dots_only": companion,
        "m_cand_dots_only_pages": companion_n,
        "status": "report_only",
        "status_reason": (
            "fallen-back pages are POOLED into m_cand (the scorer iterates the run's ok rows "
            "with no route filter), so the parity bars converge on m_inc as dots degrades; this "
            "companion is the same median WITHOUT them. It carries no bound and no verdict "
            "(D-IMPL-278 decision 1)"
        ),
    }


def _counts_block(rows: list[dict], *, near_blank_min_alnum: int, dots_model: str) -> dict:
    from km.ingest.ocr import alnum_count

    ok = [r for r in rows if not r.get("error")]
    errors = [r for r in rows if r.get("error")]
    tables, spanning = _table_census(rows)
    completion = [
        sum(int(c.get("completion_tokens") or 0) for c in (r.get("calls") or [])) for r in ok
    ]
    walls = [float(r.get("page_wall_ms") or 0.0) for r in ok]
    pictures = sum(1 for r in ok if r.get("picture_flagged"))
    return {
        "pages": len(rows),
        "pages_recorded": len(ok),
        "pages_errored": len(errors),
        "errors_transport": len([r for r in errors if r.get("error_kind") == "transport"]),
        "errors_content": len([r for r in errors if r.get("error_kind") == "content"]),
        "errors_unclassified": len(
            [r for r in errors if r.get("error_kind") not in ("transport", "content")]
        ),
        "error_classes": _error_classes(errors),
        # The PRODUCTION reason (``_runaway_reason`` on the rendered markdown) and the dots
        # call's OWN signals are two different readings and are never pooled: on the hybrid
        # path production hands the caller ``finish_reason``/``stop_reason`` None (``transcribe_page``'s dots return),
        # so only the markdown-based classes can fire there (plan-review MAJOR 5).
        "runaway": runaway_counts(ok),
        "production_runaway_reason": runaway_counts(ok),
        "dots_raw_finish": _value_counts(rows, "dots_raw_finish"),
        # The FIRST dots call's finish reason beside the LAST one's: on an escalated page the
        # two differ (`length` then `stop`), and `dots_raw_finish` alone reads as if the page
        # had never been cut (escalation review round 2, N1).
        "dots_raw_finish_first": _value_counts(rows, "dots_raw_finish_first"),
        "dots_raw_stop": _value_counts(rows, "dots_raw_stop"),
        "near_blank": sum(
            1 for r in ok if alnum_count(str(r.get("markdown") or "")) < near_blank_min_alnum
        ),
        "empty_output": sum(1 for r in ok if not (r.get("markdown") or "")),
        "escalated": sum(1 for r in ok if r.get("escalated")),
        "dots_escalated": dots_escalation_block(ok, dots_model),
        # W8-4 (owner decision 2026-09-19): pages the hybrid transcribed through its FALLBACK
        # leg (dots layout unusable → the incumbent km-ocr). Flows to `by_substrate` / `by_set`
        # for free, because those are this same block over a row subset.
        "dots_fallback": _dots_fallback(ok),
        # Fold F3 (round-1 MAJOR 1 (i)): the same reading under the name the scorecard renders,
        # with its FRACTION and — load-bearing — the name of the population it is over. The
        # candidate report publishes a `dots_fallback_n` of its own over the SCORED pages, which
        # is a different denominator; a shared key name with an unstated population is exactly
        # the records-rule failure ("a figure right by key can answer the wrong question").
        "dots_fallback_n": _dots_fallback(ok),
        "dots_fallback_fraction": _fraction_of(_dots_fallback(ok), len(ok)),
        "dots_fallback_population": (
            f"the {len(ok)} rows RECORDED ok in this block (not the scored pages)"
        ),
        "dots_json_invalid": sum(
            1 for r in rows if (r.get("dots_parse") or {}).get("result") == "invalid"
        ),
        "picture_flagged": pictures,
        "picture_flagged_share": (pictures / len(ok)) if ok else None,
        "table_elements": tables,
        "table_elements_spanning": spanning,
        "page_wall_ms": {"p50": _pct(walls, 0.50), "p90": _pct(walls, 0.90)},
        "completion_tokens": {"sum": sum(completion), "median": _median(completion)},
    }


# ---------------------------------------------------------------------------- the k forms


def pilot_constants() -> dict:
    """The ``k`` scaling constants, read from the PINNED pilot manifest (never memory).

    ``set_k_n`` is SET-K's own n; ``gated_en`` is the gated P3 population (119 pages with
    silver) minus the 35 gated RU pages of REP-P3-RU — i.e. the 84 gated EN pages the EN
    half of the runaway bound is scaled to (plan §2.3).
    """
    manifest = json.loads(PILOT_MANIFEST.read_text(encoding="utf-8"))
    gated_total = int(manifest["gated_n_p3"])
    gated_ru = int(manifest["sets"]["rep-p3-ru"]["n"])
    return {
        "set_k_n": int(manifest["sets"]["set-k"]["n"]),
        "gated_en": gated_total - gated_ru,
        "gated_n_p3": gated_total,
        "gated_ru": gated_ru,
        "source": str(PILOT_MANIFEST.relative_to(REPO_ROOT)),
    }


def k_pilot_en(count: int, consts: dict) -> int:
    """``ceil(c_setk × gated_en / set_k_n) + 1``, floor 1 — the PREREG's ORIGINAL pilot form.

    **REPORTED BESIDE, NEVER USED** (plan Rev 2 §2.3). It survives as a report-only side column
    restricted to the EN substrate, because SET-K carries no RU page; the GATED ``k`` is the
    replicate-spread form below. The rename from ``k_en`` is the plan's own (Rev 2 NOTE 3).
    """
    scaled = math.ceil(int(count) * int(consts["gated_en"]) / int(consts["set_k_n"]))
    return max(1, scaled + 1)


def k_spread(count_rep1: int, count_rep2: int) -> int:
    """``|c_rep1 − c_rep2| + 1``, floor 1 — the GATED form (plan Rev 2 §2.3), per substrate.

    The replicate SPREAD plus one page: the count analogue of §2.2's replicate ratio, read from
    the incumbent's own two replicates of the SAME gated substrate (candidate-blind by
    construction). On a stable incumbent (a 0/0 or an n/n pair) it reads 1 — one page of 35
    (2.9 %) or of 84 (1.2 %). Rev 1.1's ``max(c1, c2) + 1`` was the more permissive form and is
    REPLACED: the spread form can never exceed it.
    """
    return max(1, abs(int(count_rep1) - int(count_rep2)) + 1)


def c_inc_of(count_rep1: int, count_rep2: int) -> int:
    """``ceil(mean(c_rep1, c_rep2))`` — the incumbent's scored count for the class (Rev 2 §2.3).

    The comparator the step-3 candidate is read against: ``c_cand − c_inc ≤ k``, per substrate,
    never pooled.
    """
    return math.ceil((int(count_rep1) + int(count_rep2)) / 2)


def ratio_block(m1: float | None, m2: float | None, *, floor: float) -> dict:
    """The ``ratio_max`` derivation of plan §2.2 — numbers only.

    ``replicate_ratio = max/min``; ``ratio_max = max(1.4, replicate_ratio)``; a replicate
    median of 0 (or an absent median) leaves the ratio undefined and the population
    REPORT-ONLY (``report_only_reason: "min_zero"``), with the convention floor still
    published so the reader sees what the bound would have been. A spread WIDER than the
    pre-registered ``R_max`` 2.0 is also report-only (``"spread_cap"``): a bound derived from
    the incumbent's own noise stops being a bound once that noise is that large.
    """
    usable = m1 is not None and m2 is not None
    reason: str | None = None
    ratio = None
    if not usable:
        reason = "median_unread"
    elif min(float(m1), float(m2)) == 0.0:
        reason = "min_zero"
    else:
        ratio = max(float(m1), float(m2)) / min(float(m1), float(m2))
        if ratio > RATIO_SPREAD_CAP:
            reason = "spread_cap"
    ratio_max = RATIO_CONVENTION_FLOOR if ratio is None else max(RATIO_CONVENTION_FLOOR, ratio)
    return {
        "form": "ratio",
        "m1": m1,
        "m2": m2,
        "m_inc": _mean2(m1, m2),
        "replicate_ratio": ratio,
        "convention_floor": RATIO_CONVENTION_FLOOR,
        "spread_cap": RATIO_SPREAD_CAP,
        "ratio_max": ratio_max,
        "floor_cer": floor,
        "absolute_equivalent_at_floor": (ratio_max - 1.0) * float(floor),
        "report_only": reason is not None,
        "report_only_reason": reason,
        "note": (
            "ratio_max's 1.4 is a pre-registered CONVENTION, not a measured noise floor "
            "(D-IMPL-253); the replicate_ratio beside it is the measurement."
        ),
    }


def absdelta_block(m1: float | None, m2: float | None, *, floor: float) -> dict:
    """The ABS-DELTA form (plan-review MAJOR 7): ``abs_max = max(0.0028, |m1 - m2|)``.

    Used where a RATIO is the wrong shape — a population whose medians can sit at or near
    zero, where a ratio is undefined or explodes while the absolute difference stays small.
    ``|m1 - m2| > 0.01`` is the pre-registered spread cap: report-only beyond it.
    """
    usable = m1 is not None and m2 is not None
    delta = abs(float(m1) - float(m2)) if usable else None
    reason: str | None = None
    if not usable:
        reason = "median_unread"
    elif delta is not None and delta > ABS_SPREAD_CAP:
        reason = "spread_cap"
    abs_max = ABS_CONVENTION_FLOOR if delta is None else max(ABS_CONVENTION_FLOOR, delta)
    return {
        "form": "absdelta",
        "m1": m1,
        "m2": m2,
        "m_inc": _mean2(m1, m2),
        "abs_delta": delta,
        "convention_floor": ABS_CONVENTION_FLOOR,
        "spread_cap": ABS_SPREAD_CAP,
        "abs_max": abs_max,
        "floor_cer": floor,
        "report_only": reason is not None,
        "report_only_reason": reason,
        "note": (
            "abs_max's 0.0028 is the 1.4x convention at the P3/ru frozen floor (0.4 x 0.00705) "
            "expressed absolutely — a CONVENTION, not a measured noise floor (D-IMPL-253)."
        ),
    }


def _mean2(m1: float | None, m2: float | None) -> float | None:
    """``m_inc``: the incumbent's own reading, the mean of its two replicates (MAJOR 6)."""
    if m1 is None or m2 is None:
        return None
    return (float(m1) + float(m2)) / 2.0


def form_for_set(set_name: str, explicit: str | None = None) -> str:
    """``--form`` if given, else the set's pre-registered form, else the ratio form."""
    if explicit:
        return explicit
    return FORM_BY_SET.get(set_name, DEFAULT_FORM)


def spread_block(m1: float | None, m2: float | None, *, floor: float, form: str) -> dict:
    if form == "absdelta":
        return absdelta_block(m1, m2, floor=floor)
    return ratio_block(m1, m2, floor=floor)


# ------------------------------------------------------------------------ pilot report


def pilot_report(runs: list[Run]) -> dict:
    consts = pilot_constants()
    out_runs = []
    for run in runs:
        block = _counts_block(
            run.rows, near_blank_min_alnum=run.near_blank_min_alnum, dots_model=run.dots_model
        )
        wall_s = float(run.summary.get("wall_s") or 0.0)
        wall_s_total = float(run.summary.get("wall_s_total") or wall_s)
        n_done = int(run.summary.get("n_done") or block["pages_recorded"])
        substrates: dict[str, dict] = {}
        for name in sorted({str(r.get("substrate") or "unknown") for r in run.rows}):
            rows = [r for r in run.rows if str(r.get("substrate") or "unknown") == name]
            substrates[name] = _counts_block(
                rows, near_blank_min_alnum=run.near_blank_min_alnum, dots_model=run.dots_model
            )
        by_set: dict[str, dict] = {}
        for name in run.set_names:
            by_set[name] = _counts_block(
                run.rows_in_set(name),
                near_blank_min_alnum=run.near_blank_min_alnum,
                dots_model=run.dots_model,
            )
        out_runs.append(
            {
                "run": str(run.path),
                "arm": run.arm,
                "set": run.set_name,
                "sets": run.set_names,
                "set_sha256": run.header.get("set_sha256") or run.summary.get("set_sha256"),
                "width": run.width,
                "n_requested": run.summary.get("n_requested"),
                "n_done": n_done,
                "n_errors": len(run.error_rows),
                "identity_moved": run.summary.get("identity_moved"),
                "wall_s": wall_s,
                "wall_s_total": wall_s_total,
                "invocations": run.summary.get("invocations"),
                "resumed": run.resumed,
                # §5.6's throughput reading is only a reading on ONE uninterrupted invocation at a
                # known width: a resumed leg's slices were taken under different plane states, so
                # the number is WITHHELD rather than computed from a partial wall (MAJOR 1).
                "pages_per_hour": (
                    None if run.resumed or not wall_s_total else n_done / (wall_s_total / 3600.0)
                ),
                "errors_transport_ever": run.transport_error_units_ever,
                "resumed_after_error": sorted(
                    u for u, rows in run.superseded.items() if any(r.get("error") for r in rows)
                ),
                "units_superseded_by_resume": sum(len(v) for v in run.superseded.values()),
                "request_shape": run.header.get("request_shape")
                or run.summary.get("request_shape"),
                **block,
                "by_substrate": substrates,
                "by_set": by_set,
            }
        )
    report = {
        "kind": "pilot",
        "generated_utc": datetime.datetime.now(datetime.UTC).isoformat(),
        "constants": consts,
        "runs": out_runs,
        "k": _k_block_from_pilot(runs, consts),
    }
    return report


def _k_block_from_pilot(runs: list[Run], consts: dict) -> dict:
    """``k_pilot_en`` per runaway class from the incumbent's SET-K leg — REPORT-ONLY.

    The GATED ``k`` is derived from the incumbent's REPLICATE pairs over the gated substrates
    (``--kind replicate``), not from this pilot; plan Rev 2 §2.3 keeps this column beside it and
    says it is never used.
    """
    source = next((r for r in runs if "set-k" in r.set_names and r.arm == "incumbent"), None)
    if source is None:
        return {
            "k_pilot_en": None,
            "source_run": None,
            "status": "report-only; never an input to a bound (plan Rev 2 §2.3)",
            "note": "no incumbent SET-K leg among these runs",
        }
    counts = runaway_counts([r for r in source.rows_in_set("set-k") if not r.get("error")])
    return {
        "k_pilot_en": {cls: k_pilot_en(n, consts) for cls, n in counts.items()},
        "class_counts": counts,
        "source_run": str(source.path),
        "source_set": "set-k",
        "status": "report-only; never an input to a bound (plan Rev 2 §2.3)",
        "rule": "k_pilot_en = ceil(c_setk * gated_en / set_k_n) + 1, floor 1 — the PREREG's "
        "original pilot form, EN substrate only (SET-K carries no RU page)",
    }


# -------------------------------------------------------------------- replicate report


def _silver_for(pack: Path, page_id: str) -> tuple[Path | None, Path | None]:
    silver = next(
        (
            p
            for p in ((pack / "silver" / f"{page_id}{ext}") for ext in (".md", ".txt"))
            if p.exists()
        ),
        None,
    )
    mask = pack / "masks" / f"{page_id}.json"
    return silver, (mask if mask.exists() else None)


def _score_run(run: Run, pack: Path, language: str) -> dict:
    from ocr_silver_score import load_uncertain_spans, score_page

    pages: dict[str, dict] = {}
    excluded: list[str] = []
    missing_silver: list[str] = []
    for row in run.ok_rows:
        page_id = str(row.get("page_id") or row.get("unit_id"))
        silver_path, mask_path = _silver_for(pack, page_id)
        if silver_path is None:
            missing_silver.append(page_id)
            continue
        record = score_page(
            page_id,
            silver_path.read_text(encoding="utf-8"),
            load_uncertain_spans(mask_path),
            str(row.get("markdown") or ""),
            ocr_conf=row.get("conf"),
            stratum={
                "substrate": row.get("substrate"),
                "tier": row.get("tier"),
                "layout_class": row.get("layout_class"),
                "quality_tier": row.get("quality_tier"),
            },
            language=language,
        )
        if record.get("verdict") != "scored" or record.get("cer") is None:
            excluded.append(page_id)
            continue
        pages[page_id] = record
    cers = [float(r["cer"]) for r in pages.values()]
    n_requested = int(run.summary.get("n_requested") or len(run.rows))
    ok_rows = run.ok_rows
    error_rows = run.error_rows
    return {
        "run": str(run.path),
        "set": run.set_name,
        "arm": run.arm,
        "n_requested": n_requested,
        "n_done": len(ok_rows),
        # PREREG §2 (Checkpointing / Partial legs VOID) names these two "in every scored file",
        # and makes an ABSENT ``units_failed`` a VOID in itself (work review round 1, MINOR 1).
        "units_recorded": len(run.rows),
        "units_failed": len(error_rows),
        "units_superseded_by_resume": sum(len(v) for v in run.superseded.values()),
        "errors_transport": len([r for r in error_rows if r.get("error_kind") == "transport"]),
        "errors_content": len([r for r in error_rows if r.get("error_kind") == "content"]),
        "errors_unclassified": len(
            [r for r in error_rows if r.get("error_kind") not in ("transport", "content")]
        ),
        "errors_transport_ever": run.transport_error_units_ever,
        "identity_moved": run.summary.get("identity_moved"),
        "resumed": run.resumed,
        "pages_scored": len(pages),
        "excluded_pages": excluded,
        "missing_silver": missing_silver,
        "errors": [{"page_id": r.get("page_id"), "error": r.get("error")} for r in run.error_rows],
        "median_cer": _median(cers),
        "cer_p75": _pct(cers, 0.75),
        "cer_p90": _pct(cers, 0.90),
        "zero_cer_pages": sum(1 for c in cers if c == 0.0),
        "runaway": runaway_counts(run.ok_rows),
        "_page_cer": {k: float(v["cer"]) for k, v in pages.items()},
        # The full per-page scorer records, kept under a private key so the replicate report
        # (which strips every ``_``-prefixed key) is byte-unchanged while the candidate report
        # can read WER, ``silver_chars`` and ``ocr_chars`` off the SAME scoring call.
        "_page_records": pages,
    }


def frozen_floor(set_name: str) -> tuple[float | None, str | None]:
    """``(the frozen incumbent floor for this population, its cell key)`` from ceilings/cer.json."""
    key = FLOOR_KEY_BY_SET.get(set_name)
    if key is None:
        return None, None
    cells = json.loads(CEILINGS_PATH.read_text(encoding="utf-8"))["cells"]
    cell = cells.get(key) or {}
    median = cell.get("median")
    return (float(median) if median is not None else None), key


def language_for_set(set_name: str, explicit: str | None = None) -> str:
    """``--language`` if given, else the PACK language of that set, else ``ru``."""
    return explicit or LANGUAGE_BY_SET.get(set_name, "ru")


def replicate_report(
    runs: list[Run],
    *,
    pack: Path,
    floor: float | None = None,
    language: str | None = None,
    form: str | None = None,
) -> dict:
    if len(runs) != 2:
        raise ValueError("a replicate reading needs exactly two runs of the same set")
    set_name0 = runs[0].set_name
    language_explicit = language
    language = language_for_set(set_name0, language)
    frozen, floor_key = frozen_floor(set_name0)
    floor_cli = None if floor is None else float(floor)
    if floor is None:
        floor = frozen if frozen is not None else 0.0
    elif frozen is not None:
        if abs(float(floor) - frozen) > FLOOR_TOLERANCE:
            raise ValueError(
                f"--floor {floor} disagrees with the FROZEN floor for {set_name0}: "
                f"ceilings/cer.json cells[{floor_key!r}].median = {frozen} "
                f"(tolerance {FLOOR_TOLERANCE}). The floor is a pinned artefact, not an argument."
            )
        # The CLI value only ever AGREES with the frozen cell (it cannot argue one in), so the
        # published figure is the cell's own value — a number must equal the source it is keyed
        # to, and the plan quotes these floors rounded (work review round 2, MINOR 1). The
        # operator's value is kept beside it as provenance.
        floor = frozen
    scored = [_score_run(run, Path(pack), language) for run in runs]
    m1, m2 = scored[0]["median_cer"], scored[1]["median_cer"]
    set_name = set_name0
    block = spread_block(m1, m2, floor=floor, form=form_for_set(set_name, form))

    per_page = []
    shared = sorted(set(scored[0]["_page_cer"]) & set(scored[1]["_page_cer"]))
    for page_id in shared:
        a, b = scored[0]["_page_cer"][page_id], scored[1]["_page_cer"][page_id]
        lo, hi = min(a, b), max(a, b)
        per_page.append(hi / lo if lo > 0 else None)
    defined = [v for v in per_page if v is not None]

    void_reasons = []
    for row, run in zip(scored, runs, strict=True):
        if row["pages_scored"] < row["n_requested"]:
            void_reasons.append(
                f"{row['run']}: {row['pages_scored']} of {row['n_requested']} pages scored"
            )
        transport = len(run.transport_error_rows)
        if transport:
            void_reasons.append(f"{row['run']}: {transport} transport/unclassified error rows")
    for run in runs:
        if run.summary.get("identity_moved"):
            void_reasons.append(f"{run.path}: the serving identity moved during the leg")

    report = {
        "kind": "replicate",
        "generated_utc": datetime.datetime.now(datetime.UTC).isoformat(),
        "set": runs[0].set_name,
        "pack": str(pack),
        "language": language,
        "language_source": (
            "explicit"
            if language_explicit
            else ("set" if set_name in LANGUAGE_BY_SET else "fallback")
        ),
        "floor_cli": floor_cli,
        "floor_source": (
            f"eval/packs/ocr-bakeoff/ceilings/cer.json cells[{floor_key!r}].median"
            if floor_key
            else "caller"
        ),
        **block,
        "per_page_ratio": {
            "pages_compared": len(shared),
            "pages_with_a_zero_denominator": len(per_page) - len(defined),
            "p50": _pct(defined, 0.50),
            "p90": _pct(defined, 0.90),
            "max": max(defined) if defined else None,
        },
        "runs": [{k: v for k, v in row.items() if not k.startswith("_")} for row in scored],
        "void": bool(void_reasons),
        "void_reasons": void_reasons,
    }
    c1, c2 = scored[0]["runaway"], scored[1]["runaway"]
    classes = sorted(set(c1) | set(c2))
    # ``c_inc`` is the incumbent's own per-class reading for the gated comparison at step 3
    # (plan-review MAJOR 6): the replicate legs ARE the incumbent's scored legs, so the
    # comparator is published here beside the bound rather than re-derived later.
    report["incumbent"] = {
        "m_inc": block.get("m_inc"),
        "c_inc": {cls: c_inc_of(c1.get(cls, 0), c2.get(cls, 0)) for cls in classes},
        "c_rep1": c1,
        "c_rep2": c2,
    }
    if set_name in GATED_REPLICATE_SETS and runs[1].set_name == set_name:
        report["k"] = {
            "set": set_name,
            "substrate": GATED_REPLICATE_SETS[set_name],
            "k": {cls: k_spread(c1.get(cls, 0), c2.get(cls, 0)) for cls in classes},
            "c_inc": {cls: c_inc_of(c1.get(cls, 0), c2.get(cls, 0)) for cls in classes},
            "c_rep1": c1,
            "c_rep2": c2,
            "rule": "k = |c_rep1 - c_rep2| + 1, floor 1; c_inc = ceil(mean(c_rep1, c_rep2)) "
            "(plan Rev 2 §2.3, per substrate, never pooled)",
        }
    return report


# ------------------------------------------------------------------ candidate report


def read_bounds(path: Path | str) -> dict:
    """The pinned step-2b bounds file, read BY KEY (the records rule) — never retyped.

    Every comparator this module uses comes from here: ``set``, ``form``, ``m_inc``,
    ``ratio_max`` / ``abs_max``, the ``k`` block's ``substrate`` / ``k`` / ``c_inc``, and the
    ``pack`` and ``language`` the replicates were scored under. A file missing ``m_inc`` or
    ``set`` is REFUSED rather than defaulted: an invented bound is the one thing this
    instrument may never produce.
    """
    bounds_path = Path(path)
    data = json.loads(bounds_path.read_text(encoding="utf-8"))
    for key in ("set", "form", "m_inc"):
        if key not in data:
            raise ValueError(f"{bounds_path}: bounds file carries no {key!r}")
    if data.get("m_inc") is None:
        raise ValueError(f"{bounds_path}: bounds file carries m_inc = null — it bounds nothing")
    k_block = data.get("k") or {}
    return {
        "path": str(bounds_path),
        "set": str(data["set"]),
        "form": str(data["form"]),
        "m_inc": float(data["m_inc"]),
        "ratio_max": data.get("ratio_max"),
        "abs_max": data.get("abs_max"),
        "floor_cer": data.get("floor_cer"),
        "pack": data.get("pack"),
        "language": data.get("language"),
        "report_only_in_file": data.get("report_only"),
        "report_only_reason_in_file": data.get("report_only_reason"),
        "k_substrate": k_block.get("substrate"),
        "k": dict(k_block.get("k") or {}),
        "c_inc": dict(k_block.get("c_inc") or (data.get("incumbent") or {}).get("c_inc") or {}),
        "k_rule": k_block.get("rule"),
    }


#: Float slack for landing a candidate that sits EXACTLY on a bar (review round 1, MINOR 2).
#: The comparison is made the way plan §3 (c) defines the bar — as a CER VALUE,
#: ``m_cand <= ratio_max * m_inc`` rather than ``m_cand / m_inc <= ratio_max`` — because the
#: division form puts the exact bar on the wrong side on some operands: for
#: ``rep-p2-light``'s pinned ``m_inc``, ``1.4 * m_inc / m_inc`` evaluates to
#: 1.4000000000000001 and the bar would read ``beyond_tolerance`` where §2.2 says
#: ``<= ratio_max`` is inside. ``math.isclose`` at this tolerance closes the remaining ULP
#: cases. It is NOT a tolerance band: §2.2 pre-registers none, and 1e-12 relative is ~9 orders
#: of magnitude below the 0.01 convention the plan calls a pre-registered CONVENTION.
BAR_FLOAT_REL_TOL = 1e-12


def _at_or_below(value: float, bar: float) -> bool:
    return value <= bar or math.isclose(value, bar, rel_tol=BAR_FLOAT_REL_TOL, abs_tol=0.0)


def label_ratio(m_cand: float, *, m_inc: float, ratio_max: float) -> str:
    """§2.2: at or below ``ratio_max * m_inc`` is inside; above it is beyond.

    The ratio form pre-registers NO tolerance band, so ``within_tolerance`` cannot be reached
    here — the label vocabulary is shared with the claim bar, which does have one.
    """
    return LABEL_INSIDE if _at_or_below(m_cand, ratio_max * m_inc) else LABEL_BEYOND


def label_absdelta(m_cand: float, *, m_inc: float, abs_max: float) -> str:
    """§2.2: at or below ``m_inc + abs_max`` is inside; above it is beyond. No tolerance band."""
    return LABEL_INSIDE if _at_or_below(m_cand, m_inc + abs_max) else LABEL_BEYOND


def label_count(c_cand: int, *, c_inc: int, k: int) -> str:
    """§2.2: ``c_cand - c_inc <= k`` is inside; above it is beyond. PER CLASS PER SUBSTRATE."""
    return LABEL_INSIDE if int(c_cand) - int(c_inc) <= int(k) else LABEL_BEYOND


def bar_status(bar_kind: str, set_name: str) -> dict:
    """``gated`` or ``report_only`` for one bar, with the reason it is what it is.

    The status comes from the PIN's own §2.2 table, not from a flag this session sets, and the
    EN override is rendered AS an override (its citation beside the bounds file's own value).
    """
    if bar_kind == "cer":
        if set_name in REPORT_ONLY_CER_SETS:
            return {
                "status": "report_only",
                "status_reason": REPORT_ONLY_CER_SETS[set_name],
                "status_is_override": True,
            }
        if set_name in GATED_CER_SETS:
            return {
                "status": "gated",
                "status_reason": "step-3 plan §2.2 table: GATED at the pin",
                "status_is_override": False,
            }
        return {
            "status": "report_only",
            "status_reason": f"no pinned CER bar names the population {set_name!r}",
            "status_is_override": False,
        }
    if bar_kind == "runaway":
        if set_name in GATED_REPLICATE_SETS:
            return {
                "status": "gated",
                "status_reason": (
                    "step-3 plan §2.2 table: GATED per class per substrate, never pooled"
                ),
                "status_is_override": False,
            }
        return {
            "status": "report_only",
            "status_reason": (
                f"the pinned bounds for {set_name!r} carry no k block, so no runaway bar exists"
            ),
            "status_is_override": False,
        }
    raise ValueError(f"unknown bar kind {bar_kind!r}")


def pilot_manifest_set(set_name: str) -> dict | None:
    """``{"n": …, "sha256": …}`` for a REGISTERED page set, read by key, or ``None``.

    The pilot manifest is the pinned artefact the driver itself resolves
    (``pilot.py`` module constant, no override), so it is the only authority on what the full
    population of a named set IS. A run that carries the set's NAME is not thereby a run over
    the set.
    """
    manifest = json.loads(PILOT_MANIFEST.read_text(encoding="utf-8"))
    record = (manifest.get("sets") or {}).get(set_name)
    if not record:
        return None
    return {
        "set": set_name,
        "n": int(record["n"]),
        "sha256": str(record["sha256"]),
        "source": f"{PILOT_MANIFEST.relative_to(REPO_ROOT)} sets[{set_name!r}]",
    }


def pilot_set_page_ids(set_name: str) -> list[str] | None:
    """The PAGE IDS of a registered set, from its committed jsonl, or ``None``.

    The manifest's ``n`` and ``sha256`` say how many pages the set has and what its file
    hashes to; neither says WHICH pages a run transcribed. The driver COPIES the sha from the
    manifest, so a root carrying a foreign page id keeps a matching sha and, if the count still
    comes out right, a matching count (review round 2, finding 2).
    """
    path = PILOT_MANIFEST.parent / f"{set_name}.jsonl"
    if not path.is_file():
        return None
    ids: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("_header") or not row.get("page_id"):
            continue
        ids.append(str(row["page_id"]))
    return ids


def near_blank_page_ids() -> dict:
    """§2.7's denominator: the P2 near-blank page ids, DERIVED and cross-checked.

    The pinned ``ceilings/runaway.json`` cell ``P2/leg_sample`` states its own
    ``flag_source`` — the frozen F2 leg's ``pages[]``, ``pack == ocr-fable-ru`` — and its
    ``near_blank_pages`` count. The ids are read off that leg and the count is asserted against
    the cell, so a moved frozen artefact shows up as a disagreement rather than as a silently
    different denominator.
    """
    leg = json.loads(NEAR_BLANK_FROZEN_LEG.read_text(encoding="utf-8"))
    ids = sorted(
        str(page["page_id"])
        for page in leg.get("pages") or []
        if page.get("near_blank") and page.get("pack") == NEAR_BLANK_PACK
    )
    cell = (json.loads(RUNAWAY_CEILINGS_PATH.read_text(encoding="utf-8"))["cells"] or {}).get(
        NEAR_BLANK_CELL
    ) or {}
    expected = cell.get("near_blank_pages")
    return {
        "page_ids": ids,
        "n": len(ids),
        "expected_n": expected,
        "agrees_with_ceilings_cell": expected is not None and int(expected) == len(ids),
        "source_leg": str(NEAR_BLANK_FROZEN_LEG.relative_to(REPO_ROOT)),
        "source_cell": f"eval/packs/ocr-bakeoff/ceilings/runaway.json cells[{NEAR_BLANK_CELL!r}]",
        "pack": NEAR_BLANK_PACK,
    }


def _first_few(label: str, ids: list[str], keep: int = 5) -> str:
    """``; label N: a, b, c …`` — the full list stays in the report's own keys."""
    if not ids:
        return ""
    shown = ", ".join(sorted(ids)[:keep])
    more = f" (+{len(ids) - keep} more)" if len(ids) > keep else ""
    return f"; {label} {len(ids)}: {shown}{more}"


def candidate_void_reasons(
    run: Run,
    scored: dict,
    *,
    manifest_set: dict | None = None,
    run_set_sha256: str | None = None,
    rows: list[dict] | None = None,
) -> list[str]:
    """§2.8, by the keys the instrument ACTUALLY emits — never invented ones.

    ``n_done`` short of ``n_requested`` AFTER the content class is accounted for; INT
    ``errors_transport > 0``; INT ``errors_unclassified > 0``; ``identity_moved == true``; a
    file-level ``void == true`` with its ``void_reasons``. An ``error_kind: content`` row
    (``dots_layout_failed``) is NOT a void — it is a counted class of the candidate arm and is
    reported as one.

    ⚠ The two rules have to be read TOGETHER on this instrument's own keys. ``pilot.py:550``
    writes ``n_done = len([r for r in page_rows if not r.get("error")])``, so a CONTENT refusal
    already lowers ``n_done`` — a bare ``n_done < n_requested`` would void on exactly the case
    §2.8's next bullet says is not a void. The predicate is therefore "every requested unit
    produced a FINAL recorded result": ``n_done + errors_content < n_requested``. Pages that
    were never recorded at all still void; a counted refusal does not.
    """
    reasons: list[str] = []
    rows = run.rows if rows is None else rows
    n_requested = int(scored["n_requested"])
    n_done = int(scored["n_done"])
    accounted = n_done + int(scored["errors_content"])
    if accounted < n_requested:
        reasons.append(
            f"n_done {n_done} + errors_content {scored['errors_content']} = {accounted} "
            f"< n_requested {n_requested}: {n_requested - accounted} unit(s) produced no "
            "recorded result"
        )
    if int(scored["errors_transport"]) > 0:
        reasons.append(f"errors_transport {scored['errors_transport']} > 0")
    if int(scored["errors_unclassified"]) > 0:
        reasons.append(f"errors_unclassified {scored['errors_unclassified']} > 0")
    if run.summary.get("identity_moved"):
        reasons.append("identity_moved == true: the serving identity moved during the leg")
    if run.summary.get("void"):
        stated = run.summary.get("void_reasons") or []
        reasons.append(f"summary.json void == true: {stated}")

    # PREREG §2 "Partial legs VOID: pages_scored < pages_requested" — the leg that
    # ``replicate_report`` enforces on the incumbent and that the first build of this kind did
    # not enforce on the candidate at all (review round 1, MAJOR 1). A page that produced a
    # result but no SCORE (no silver, an all-uncertain silver, an excluded verdict) is a page
    # the median was not taken over.
    accounted_scored = int(scored["pages_scored"]) + int(scored["errors_content"])
    if accounted_scored < n_requested:
        reasons.append(
            f"pages_scored {scored['pages_scored']} + errors_content "
            f"{scored['errors_content']} = {accounted_scored} < n_requested {n_requested}"
            + _first_few("missing_silver", scored["missing_silver"])
            + _first_few("excluded", scored["excluded_pages"])
        )
    # …and a run that carries a REGISTERED set's name must be a run over that whole set: a
    # `--limit`- or `--page-id`-filtered leg keeps the name, the set sha and the set record's n
    # while `n_requested` shrinks, so comparing against `n_requested` alone can never see it.
    if manifest_set is not None:
        if accounted_scored != manifest_set["n"]:
            reasons.append(
                f"the leg covers {accounted_scored} of the pinned {manifest_set['n']} pages of "
                f"this set ({manifest_set['source']}): a PARTIAL population, never a reading "
                "over the set"
            )
        if run_set_sha256 is None:
            # "Unanswered" is not "equal" (the same principle as the claim arm's identity read):
            # the driver ALWAYS writes this sha, so a root without one is not a root the driver
            # wrote, and this leg exists to refuse exactly that (review round 2, finding 1).
            reasons.append(
                "the run carries no set_sha256 for the registered set "
                f"{manifest_set['source']}: the sha was not answered, which is not the same as "
                "matching"
            )
        elif run_set_sha256 != manifest_set["sha256"]:
            reasons.append(
                f"the run's set_sha256 {run_set_sha256} != the pinned "
                f"{manifest_set['sha256']} ({manifest_set['source']}): the leg ran over a "
                "different page list"
            )
        # The count and the sha are both satisfiable by the WRONG pages: the driver copies the
        # sha from the manifest rather than recomputing it from the rows, so a root carrying a
        # foreign page id keeps the sha and — if a pinned page is missing to balance it — the
        # count too (review round 2, finding 2). MEMBERSHIP is the reading that sees it.
        pinned_ids = pilot_set_page_ids(str(manifest_set["set"]))
        if pinned_ids is not None:
            pinned = set(pinned_ids)
            seen = {str(r.get("page_id") or r.get("unit_id")) for r in rows}
            foreign = sorted(seen - pinned)
            absent = sorted(pinned - seen)
            if foreign:
                reasons.append(
                    f"the leg transcribed {len(foreign)} page(s) that are NOT in the pinned set"
                    + _first_few("foreign", foreign)
                )
            if absent:
                reasons.append(
                    f"{len(absent)} pinned page(s) of the set were not transcribed"
                    + _first_few("absent", absent)
                )
        # Round-1 fold 4 asked for this in its own right: on a PINNED set a page with no silver
        # or an excluded verdict is a page the median was not taken over, whatever the count says.
        if scored["missing_silver"]:
            reasons.append(
                f"{len(scored['missing_silver'])} page(s) of a pinned set carry no silver in "
                f"this pack" + _first_few("missing_silver", scored["missing_silver"])
            )
        if scored["excluded_pages"]:
            reasons.append(
                f"{len(scored['excluded_pages'])} page(s) of a pinned set scored no CER"
                + _first_few("excluded", scored["excluded_pages"])
            )
    return reasons


def near_blank_pages_in_pack(pack: Path) -> list[str]:
    """The §5.9(i) near-blank pages whose silver this pack actually HOLDS.

    The 16 ids are P2 pages (`ocr-fable-ru`). A leg scored against `ocr-1b-lightmedium` holds
    NONE of them, so a "reachable denominator" computed there is a reading over the wrong
    population — it published 16 where the pack-level answer is 13 (review round 2, finding 3).
    """
    return sorted(
        page_id
        for page_id in near_blank_page_ids()["page_ids"]
        if _silver_for(pack, page_id)[0] is not None
    )


def unscorable_near_blank_pages(pack: Path) -> list[str]:
    """The near-blank pages whose SILVER cannot carry a reading, whatever the arm emits.

    Three of the 16 (§5.9(i)) carry a ONE-character silver that is WHOLLY inside an uncertain
    span, so ``score_page`` returns the ``n/a-all-uncertain`` verdict and the page can never be
    scored by this reader (review round 1, MINOR 6). They are a property of the PACK, not of a
    leg, so plan §2.7's "coverage 16/16 by construction" is unattainable through this reader
    and the reachable denominator is 13. They are reported as their own class rather than
    counted as "not covered", which would read as a gap in the page SETS.
    """
    from ocr_silver_score import load_uncertain_spans

    out: list[str] = []
    for page_id in near_blank_pages_in_pack(pack):
        silver_path, mask_path = _silver_for(pack, page_id)
        if silver_path is None:  # pragma: no cover - filtered above
            continue
        silver = silver_path.read_text(encoding="utf-8")
        spans = load_uncertain_spans(mask_path)
        uncertain = sum(int(end) - int(start) for start, end in spans)
        if not silver or len(silver) - uncertain <= 0:
            out.append(page_id)
    return sorted(out)


def _recovered_chars(records: dict[str, dict], near_blank: dict, *, pack: Path) -> dict:
    """§5.9(i): ``recovered_chars`` per near-blank page, with the SILVER as denominator."""
    wanted = list(near_blank["page_ids"])
    in_pack = near_blank_pages_in_pack(pack)
    if not in_pack:
        # NOT a denominator of 16 with nothing read against it: this leg's pack holds none of
        # the §5.9(i) pages, so the reading does not apply to it at all (review round 2,
        # finding 3). The pages are covered by the leg whose pack DOES hold them.
        return {
            "applicable": False,
            "reading": "not_applicable",
            "not_applicable_reason": (
                f"the leg's pack {pack} holds 0 of the {len(wanted)} §5.9(i) near-blank "
                f"silvers (they are {near_blank['pack']} pages): this population is read on the "
                "leg whose pack holds them, never here"
            ),
            "denominator": near_blank,
            "pack_read": str(pack),
            "near_blank_silvers_in_pack": 0,
            "reachable_denominator": 0,
            "unscorable_silver": [],
            "pages_read": [],
            "pages_not_covered": [],
            "per_page": {},
            "median_recovered_fraction": None,
            "status": "report_only",
            "status_reason": (
                "step-3 plan §2.7: the PREREG states a bar over 12 pages is not a bar; this "
                "reading carries no bound"
            ),
        }
    unscorable = unscorable_near_blank_pages(pack)
    per_page: dict[str, dict] = {}
    for page_id in wanted:
        record = records.get(page_id)
        if record is None:
            continue
        silver_chars = int(record.get("silver_chars") or 0)
        ocr_chars = int(record.get("ocr_chars") or 0)
        raw = (ocr_chars / silver_chars) if silver_chars else None
        per_page[page_id] = {
            "silver_chars": silver_chars,
            "ocr_chars": ocr_chars,
            # BOUNDED for the summary statistic and RAW beside it: on a 77- or 101-character
            # silver the ratio is unbounded above, and an arm that emitted a page of text where
            # the silver holds a line would otherwise carry the median away on its own.
            "recovered_fraction": None if raw is None else min(1.0, raw),
            "recovered_fraction_raw": raw,
            "cer": record.get("cer"),
        }
    fractions = [
        v["recovered_fraction"] for v in per_page.values() if v["recovered_fraction"] is not None
    ]
    not_covered = [p for p in in_pack if p not in per_page and p not in unscorable]
    return {
        "applicable": True,
        "denominator": near_blank,
        "pack_read": str(pack),
        "near_blank_silvers_in_pack": len(in_pack),
        "unscorable_silver": unscorable,
        "unscorable_silver_reason": (
            "the whole silver lies inside an uncertain span, so score_page returns "
            "n/a-all-uncertain and the page carries no reading on ANY arm — a property of the "
            "pack, not of the leg or of the page sets"
        ),
        # Over the pages this PACK holds, less the ones whose silver can never be scored.
        "reachable_denominator": len(in_pack) - len(unscorable),
        "pages_read": sorted(per_page),
        # The guard branch of §2.7, now over the REACHABLE pages only.
        "pages_not_covered": not_covered,
        "per_page": per_page,
        "median_recovered_fraction": _median(fractions),
        "fraction_note": (
            "recovered_fraction is min(1, ocr_chars / silver_chars); the unbounded ratio is "
            "recovered_fraction_raw"
        ),
        "status": "report_only",
        "status_reason": (
            "step-3 plan §2.7: the PREREG states a bar over 12 pages is not a bar; this "
            "reading carries no bound"
        ),
    }


def candidate_report(
    run: Run,
    *,
    bounds: dict,
    pack: Path,
    language: str,
    set_name: str,
) -> dict:
    """ONE candidate leg, scored and compared against ONE pinned bounds file.

    A leg that is VOID by §2.8 yields NO reading: ``m_cand`` is null, ``bars`` is empty and
    ``void_reasons`` says why. A bad score is never rendered in a VOID's place.
    """
    is_slice = set_name in run.set_names and len(run.set_names) > 1
    rows = run.rows_in_set(set_name) if set_name in run.set_names else run.rows
    # A UNION run's ``summary.n_requested`` counts every set it covered, so scoring one set of
    # it against that number would read ``n_done < n_requested`` and VOID a perfectly complete
    # leg (executed: E2-hybrid-union, set-k -> 91 of 118). The slice's own requested count is
    # the set record the driver wrote beside it.
    summary = dict(run.summary)
    set_n = _set_n(run, set_name)
    if is_slice and set_n is not None:
        summary["n_requested"] = set_n
    sub = Run(
        path=run.path,
        header=run.header,
        summary=summary,
        rows=rows,
        superseded=run.superseded,
    )
    scored = _score_run(sub, pack, language)
    records: dict[str, dict] = scored.pop("_page_records", {})
    scored.pop("_page_cer", None)
    manifest_set = pilot_manifest_set(set_name)
    run_set_sha = _set_sha256(run, set_name)
    void_reasons = candidate_void_reasons(
        sub, scored, manifest_set=manifest_set, run_set_sha256=run_set_sha, rows=rows
    )
    counts = _counts_block(
        rows, near_blank_min_alnum=run.near_blank_min_alnum, dots_model=run.dots_model
    )

    # A gated reading needs the candidate to BE the candidate arm and the bounds to be this
    # population's: either mismatch keeps every bar report-only, with the reason recorded. The
    # comparison is still computed and published — it is just never a gated one.
    comparability: list[str] = []
    if bounds["set"] != set_name:
        comparability.append(
            f"bounds file is for set {bounds['set']!r}, the scored rows are {set_name!r}"
        )
    if not run.arm.startswith("hybrid"):
        comparability.append(f"the run's arm is {run.arm!r}, not the hybrid candidate arm")

    ok_rows = [r for r in rows if not r.get("error")]
    substrates = sorted({str(r.get("substrate") or "unknown") for r in ok_rows})
    by_substrate_runaway = {
        name: runaway_counts([r for r in ok_rows if str(r.get("substrate") or "unknown") == name])
        for name in substrates
    }
    by_substrate_dots_escalated = {
        name: dots_escalation_block(
            [r for r in ok_rows if str(r.get("substrate") or "unknown") == name], run.dots_model
        )
        for name in substrates
    }

    # Fold F3: the pooling reading, over the pages m_cand is actually the median of.
    scored_ids = set(records)
    scored_rows = [r for r in ok_rows if str(r.get("page_id") or r.get("unit_id")) in scored_ids]
    fallback_reading = dots_fallback_reading(scored_rows, records)

    m_cand = scored["median_cer"]
    bars: list[dict] = []
    if not void_reasons and m_cand is not None:
        bars.append(_cer_bar(m_cand, bounds=bounds, set_name=set_name, scored=scored))
        bars.extend(_runaway_bars(by_substrate_runaway, bounds=bounds, set_name=set_name, run=run))
        for bar in bars:
            # BESIDE every bar comparison, gated or not: a reader must not have to go and find
            # the fraction that makes the bar's own population what it is.
            bar.update(
                {
                    k: fallback_reading[k]
                    for k in (
                        "dots_fallback_n",
                        "dots_fallback_fraction",
                        "dots_fallback_population",
                        "m_cand_dots_only",
                        "m_cand_dots_only_pages",
                    )
                }
            )
            if comparability and bar["status"] == "gated":
                bar["status"] = "report_only"
                bar["status_reason"] = "GATED at the pin, but read REPORT-ONLY here: " + "; ".join(
                    comparability
                )
                bar["status_downgraded_by_comparability"] = True

    wers = [float(r["wer"]) for r in records.values() if r.get("wer") is not None]
    return {
        "kind": "candidate",
        "generated_utc": datetime.datetime.now(datetime.UTC).isoformat(),
        "run": str(run.path),
        "arm": run.arm,
        "set": set_name,
        "sets_in_run": run.set_names,
        "set_sha256": run_set_sha,
        "manifest_set": manifest_set,
        "width": run.width,
        "pack": str(pack),
        "language": language,
        "bounds": bounds,
        "scorer": (
            "ocr_silver_score.score_page + load_uncertain_spans — the SAME call --kind "
            "replicate makes (one scoring path in this module)"
        ),
        "trust_label": _trust_label(records),
        "comparability": comparability,
        "comparable": not comparability,
        "void": bool(void_reasons),
        "void_reasons": void_reasons,
        "reading_withheld": bool(void_reasons) or m_cand is None,
        "m_cand": None if void_reasons else m_cand,
        "m_inc": bounds["m_inc"],
        # Fold F3, keyed BY SET (a candidate leg scores exactly one), so a VOID leg — which has
        # no bars to hang it off — still shows how much of it the incumbent transcribed.
        "dots_fallback_by_set": {set_name: fallback_reading},
        "runaway_by_substrate": by_substrate_runaway,
        # REPORT-ONLY, per substrate, never pooled with `escalated` (PREREG §5.4(v) keeps both
        # report-only; escalation review round 2, N1).
        "dots_escalated_by_substrate": by_substrate_dots_escalated,
        "bars": bars,
        "near_blank_recovery": _recovered_chars(records, near_blank_page_ids(), pack=pack),
        "wer": {
            "pages_with_wer": len(wers),
            "median": _median(wers),
            "p90": _pct(wers, 0.90),
            "status": "report_only",
        },
        "throughput": {
            "width": run.width,
            # A union run's wall covers every set it transcribed, so a per-set rate computed
            # from it is not a rate for this set. WITHHELD rather than approximated.
            "pages_per_hour": (
                None
                if is_slice or run.resumed or not float(run.summary.get("wall_s_total") or 0.0)
                else scored["n_done"] / (float(run.summary["wall_s_total"]) / 3600.0)
            ),
            "pages_per_hour_withheld_reason": (
                "the scored set is one slice of a union run; the recorded wall covers every "
                "set in it"
                if is_slice
                else ("the leg was resumed" if run.resumed else None)
            ),
            "wall_s_total": run.summary.get("wall_s_total") or run.summary.get("wall_s"),
            "resumed": run.resumed,
            "status": "report_only",
            "status_reason": (
                "throughput is a MIX property and is never in the breach budget (§3)"
            ),
        },
        "counts": counts,
        "scored": scored,
    }


def _trust_label(records: dict[str, dict]) -> str | None:
    labels = sorted({str(r.get("trust_label")) for r in records.values() if r.get("trust_label")})
    if not labels:
        return None
    return labels[0] if len(labels) == 1 else "+".join(labels)


def _cer_bar(m_cand: float, *, bounds: dict, set_name: str, scored: dict) -> dict:
    form = bounds["form"]
    # A bound belongs to ONE population. Labelling this set's median against another set's
    # ``m_inc`` would be a reading over the wrong population (records rule 3, review round 1,
    # MINOR 3), so the NUMBERS are published and the LABEL is withheld with its reason.
    wrong_population = bounds["set"] != set_name
    bar: dict[str, Any] = {
        "bar": f"{set_name} median CER",
        "population": {
            "set": set_name,
            "pages_scored": scored["pages_scored"],
            "n_requested": scored["n_requested"],
        },
        "form": form,
        "reading": m_cand,
        "comparator": {
            "m_inc": bounds["m_inc"],
            "ratio_max": bounds["ratio_max"],
            "abs_max": bounds["abs_max"],
            "source": bounds["path"],
            "report_only_in_bounds_file": bounds["report_only_in_file"],
        },
        **bar_status("cer", set_name),
    }
    if form == "absdelta":
        abs_max = bounds["abs_max"]
        if abs_max is None:
            raise ValueError(f"{bounds['path']}: absdelta bounds carry no abs_max")
        bar["delta"] = m_cand - bounds["m_inc"]
        label = label_absdelta(m_cand, m_inc=bounds["m_inc"], abs_max=float(abs_max))
    else:
        ratio_max = bounds["ratio_max"]
        if ratio_max is None:
            raise ValueError(f"{bounds['path']}: ratio bounds carry no ratio_max")
        bar["ratio"] = m_cand / bounds["m_inc"]
        label = label_ratio(m_cand, m_inc=bounds["m_inc"], ratio_max=float(ratio_max))
    if wrong_population:
        bar["label"] = None
        bar["label_withheld_reason"] = (
            f"the bounds are {bounds['set']!r}'s and the scored population is {set_name!r}: "
            "a label against another population's m_inc is a reading over the wrong population"
        )
    else:
        bar["label"] = label
    return bar


def _runaway_bars(
    by_substrate: dict[str, dict[str, int]], *, bounds: dict, set_name: str, run: Run
) -> list[dict]:
    """One bar PER CLASS PER SUBSTRATE — never pooled (§2.2, the must-NOT of row 2)."""
    substrate = bounds["k_substrate"]
    if not substrate or not bounds["k"]:
        return []
    counts = by_substrate.get(str(substrate), {})
    bars = []
    for cls in sorted(bounds["k"]):
        c_cand = int(counts.get(cls, 0))
        c_inc = int(bounds["c_inc"].get(cls, 0))
        k = int(bounds["k"][cls])
        bars.append(
            {
                "bar": f"runaway {cls} on {substrate}",
                "population": {"set": set_name, "substrate": substrate, "class": cls},
                "form": "count",
                "reading": c_cand,
                "delta": c_cand - c_inc,
                "comparator": {"c_inc": c_inc, "k": k, "source": bounds["path"]},
                "label": label_count(c_cand, c_inc=c_inc, k=k),
                **bar_status("runaway", set_name),
            }
        )
    return bars


def _set_sha256(run: Run, set_name: str) -> str | None:
    """The sha256 the DRIVER recorded for one page set of a run (its own ``sets`` records)."""
    for record in run.header.get("sets") or run.summary.get("sets") or []:
        if isinstance(record, dict) and record.get("set") == set_name:
            return None if record.get("sha256") is None else str(record["sha256"])
    if run.set_names == [set_name] or not run.set_names:
        value = run.header.get("set_sha256") or run.summary.get("set_sha256")
        return None if value is None else str(value)
    return None


def _set_n(run: Run, set_name: str) -> int | None:
    """The declared n of one page set of a run, off the driver's own ``sets`` records."""
    records = run.header.get("sets") or run.summary.get("sets") or []
    for record in records:
        if isinstance(record, dict) and record.get("set") == set_name:
            n = record.get("n")
            return None if n is None else int(n)
    return None


def _resolve_candidate_set(run: Run, bounds: dict, explicit: str | None) -> str:
    """Which page set of the run is scored: ``--set``, else the bounds' set if the run carries
    it, else the run's single set. A union run with neither REFUSES rather than guessing."""
    if explicit:
        if run.set_names and explicit not in run.set_names:
            raise ValueError(f"--set {explicit!r} is not one of the run's sets {run.set_names!r}")
        return explicit
    if bounds["set"] in run.set_names:
        return bounds["set"]
    if len(run.set_names) == 1:
        return run.set_names[0]
    raise ValueError(
        f"the run covers {run.set_names!r} and the bounds are for {bounds['set']!r}: "
        "name the population with --set"
    )


def _resolve_candidate_pack(bounds: dict, explicit: str | None) -> Path:
    """The silver pack: the bounds file's own, so the candidate is scored against the SAME
    pack and masks the replicates were. An explicit ``--silver-pack`` that DISAGREES refuses."""
    pinned = bounds.get("pack")
    if explicit and pinned and str(explicit) != str(pinned):
        raise ValueError(
            f"--silver-pack {explicit!r} disagrees with the pack the replicates were scored "
            f"against ({pinned!r}, by key from {bounds['path']}). Scoring a candidate against "
            "a different pack is not a comparison."
        )
    resolved = explicit or pinned
    if not resolved:
        raise ValueError("no silver pack: the bounds file names none and --silver-pack is unset")
    # The bounds file records the pack RELATIVE to the repo root ("eval/silver/…"). Resolved
    # against the CWD it silently vanishes from any other directory and every page reads
    # `missing_silver` — a withheld reading masking an operator error (review round 1,
    # MINOR 4). An absent pack REFUSES instead.
    path = Path(str(resolved))
    if not path.is_absolute():
        path = REPO_ROOT / path
    if not (path / "silver").is_dir():
        raise ValueError(
            f"silver pack {path} carries no silver/ directory (resolved from {resolved!r} "
            f"against the repo root {REPO_ROOT})"
        )
    return path


def _resolve_candidate_language(bounds: dict, explicit: str | None) -> str:
    """The PACK language, from the bounds file; an explicit disagreement refuses (same rule)."""
    pinned = bounds.get("language")
    if explicit and pinned and str(explicit) != str(pinned):
        raise ValueError(
            f"--language {explicit!r} disagrees with the language the replicates were scored "
            f"under ({pinned!r}, by key from {bounds['path']})"
        )
    resolved = explicit or pinned
    if not resolved:
        raise ValueError("no language: the bounds file names none and --language is unset")
    return str(resolved)


# ------------------------------------------------------------------------------- cli


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ocr_bakeoff.derive", description=__doc__)
    ap.add_argument("--run", action="append", required=True)
    ap.add_argument("--kind", required=True, choices=["pilot", "replicate", "candidate"])
    ap.add_argument("--silver-pack")
    ap.add_argument(
        "--floor",
        type=float,
        default=None,
        help="the population's frozen incumbent floor; omitted, it is read from "
        "eval/packs/ocr-bakeoff/ceilings/cer.json by the set's pinned cell key. A value that "
        "disagrees with the frozen cell REFUSES",
    )
    ap.add_argument(
        "--language",
        default=None,
        help="the PACK language; omitted, the set's own (rep-p3-en -> en, the RU sets -> ru)",
    )
    ap.add_argument(
        "--form",
        choices=["ratio", "absdelta"],
        default=None,
        help="the replicate spread FORM; omitted, the set's pre-registered form is used",
    )
    ap.add_argument(
        "--bounds",
        default=None,
        help="--kind candidate: the PINNED step-2b bounds file (derive/E3-<set>.json). Its "
        "m_inc / ratio_max / abs_max / k / c_inc, and the pack and language the replicates "
        "were scored under, are read from it BY KEY",
    )
    ap.add_argument(
        "--set",
        dest="set_name",
        default=None,
        help="--kind candidate: which page set of a union run to score; omitted, the bounds "
        "file's own set when the run carries it, else the run's single set",
    )
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    runs = [load_run(path) for path in args.run]
    if args.kind == "replicate":
        if len(runs) != 2:
            print(
                f"REFUSE: --kind replicate needs exactly two --run directories, got {len(runs)}",
                file=sys.stderr,
            )
            return 2
        if not args.silver_pack:
            print("REFUSE: --kind replicate needs --silver-pack", file=sys.stderr)
            return 2
        try:
            report: dict[str, Any] = replicate_report(
                runs,
                pack=Path(args.silver_pack),
                floor=args.floor,
                language=args.language,
                form=args.form,
            )
        except ValueError as exc:
            print(f"REFUSE: {exc}", file=sys.stderr)
            return 2
    elif args.kind == "candidate":
        if len(runs) != 1:
            print(
                f"REFUSE: --kind candidate scores exactly ONE run root, got {len(runs)}",
                file=sys.stderr,
            )
            return 2
        if not args.bounds:
            print(
                "REFUSE: --kind candidate needs --bounds (the pinned step-2b derive/E3-*.json); "
                "a bound is never invented and never retyped",
                file=sys.stderr,
            )
            return 2
        try:
            bounds = read_bounds(args.bounds)
            set_name = _resolve_candidate_set(runs[0], bounds, args.set_name)
            pack = _resolve_candidate_pack(bounds, args.silver_pack)
            language = _resolve_candidate_language(bounds, args.language)
            report = candidate_report(
                runs[0], bounds=bounds, pack=pack, language=language, set_name=set_name
            )
        except ValueError as exc:
            print(f"REFUSE: {exc}", file=sys.stderr)
            return 2
    else:
        report = pilot_report(runs)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    if report.get("kind") == "candidate":
        print(
            f"  set={report['set']} arm={report['arm']} void={report['void']} "
            f"m_cand={report['m_cand']} m_inc={report['m_inc']} "
            f"comparable={report['comparable']}"
        )
        for bar in report["bars"]:
            print(f"  {bar['bar']}: {bar['reading']} -> {bar['label']} [{bar['status']}]")
        for reason in report["void_reasons"] or report["comparability"]:
            print(f"  ! {reason}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
