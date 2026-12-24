#!/usr/bin/env python3
"""T4 structured-content extraction A/B scorer (Evolution-2 E5, plan §4 — Deliverable C).

Consumes the T4 synthetic gold (`eval/synthetic-t4/gold/facts.jsonl`) and the per-doc·arm
``ab_extract_driver`` JSONL for the two arms ``v1`` (baseline) and ``v1-thi``
(table-header-injection), and renders the plan's head-to-head into a JSON scorecard plus a
Markdown report.

READ-ONLY. No DB, no model calls, no network, no writes outside ``--out-dir``.

Reuse discipline (plan §4)
--------------------------
* The recall predicate is ``score_run_gold.claim_matches_fact`` + ``FactView``, IMPORTED —
  this scorer and the T-G1 scorer must agree by construction on "the arm recovered this
  fact". The gold-row → ``FactView`` adapter is owned HERE (see :func:`fact_view`).
* The driver record contract is ``oi144_ab_score.load_runs`` (its module docstring
  :11-33 is the contract): ``manifest`` rows are skipped, claims come from ``converged``
  (the vote-counted union across passes — the OI-69-honest population), ``chunk_pass`` rows
  carry per-pass claims, and ``gfail`` rows live in ``Run.other['gfail']``.

What it computes
----------------
1. **Per-channel planted-fact recall per arm** over the seven §7 channels. A denominator of
   zero reads ``PENDING``; it may NEVER read PASS (the OI-206 lesson).
2. **Delta 1** — facts with ``expected_recoverable_today: false`` are EXCLUDED from the
   strategy comparison and reported separately as BASELINE-LOSS MEASUREMENTS. A recovered
   expected-lost fact is a FINDING, surfaced loudly.
3. **Headline** — ``table`` + ``scope`` recall, v1 vs v1-thi, overall AND restricted to
   ``row_group >= 2`` (the mechanism's target population).
4. **Delta 4 — the injection-collision measurement**: per arm, (i) claims whose ``quote``
   BYTE-matches an injected group-1 header line, and (ii) the ``sibling_reattributed``
   delta read out of the run manifests. Gfail classes alone CANNOT see this class: the
   injected header exists in canon at group 1, so a collided quote grounds (or is
   sibling-re-attributed) and never becomes a grounding failure (BINDING §7 delta 4).
5. **Gfail taxonomy** per arm on the OI-162-fixed discriminators
   (``in_shown_chunk`` / ``in_canon`` / ``fabricated``) — fabricated / cross-chunk /
   canon-defect — so a recall delta cannot hide a fabrication delta. A gfail record MISSING
   a discriminator is a LOUD ERROR, never a silent skip.
6. **Delta 3** — the arms of one document must have used the SAME pinned endpoint under the
   pre-registered ``dispatch: dark`` posture. Mismatch = error; unverifiable = loud warning.
7. **OI-69 honesty** — recall is over the vote-union; per-pass recovered-fact variance is
   reported per arm. No byte-parity claims are made anywhere.

Recorded interpretations (contract gaps resolved here, on purpose)
------------------------------------------------------------------
1. **``value_type`` is not in the §7 gold schema** but ``values_match`` needs it. An
   explicit ``value_type`` field wins if the generator emits one; otherwise it is INFERRED
   (:func:`infer_value_type`): a ``value_norm`` dict carrying ``mag``/``si`` → ``quantity``,
   an ISO-date-shaped ``value_norm`` → ``date``, a numeric ``value_norm`` (or a scalar with
   a ``unit``) → ``quantity``, else ``text``.
2. **The gold ``unit`` is advisory in the adapter.** ``value_norm`` is the compared payload;
   ``unit`` is NOT folded into a scalar ``value_norm``, because ``_magnitudes`` already
   compares magnitudes permissively when one side carries no unit label, and wrapping would
   turn a unit-label disagreement into a false miss.
3. **The gold ``scope`` dict is NOT part of the recall predicate** — ``claim_matches_fact``
   does not compare scope. Scope-channel facts are matched on entity/attribute/value like
   any other; the gold scope rides into the report for human audit only.
4. **Doc attribution.** Driver records carry ``doc_id`` (a UUID) and ``doc_sha256``; the
   gold carries a FILENAME. Supply ``--doc-map`` (JSON, ``doc_id`` OR ``doc_sha256`` →
   gold filename) to attribute claims per document. WITHOUT it, matching is DOC-BLIND
   (every arm claim is a candidate for every gold fact) and the report says so in a
   top-level warning — a doc-blind number is an UPPER BOUND on recall. WITH a map, a gold
   document that maps to no run is **NOT-RUN**: its facts are held out of every denominator,
   listed in their own rows, warned about, and NEVER matched against another document's
   claims (doc-blind matching happens ONLY in the declared no-map mode).
5. **Injected header lines** are taken from ``--headers`` (JSON: ``{filename: [line, ...]}``
   or ``{"docs": {...}}``); if absent, they are read from a generator manifest
   (``--generator-manifest``) under the first present per-doc key of
   ``injected_header_lines`` / ``group1_header_lines`` / ``header_lines``. The COMMITTED
   manifest keys those rows under ``files`` (a list of ``path``-bearing rows); ``docs``
   mapping/list shapes stay supported. With neither input, the collision measurement reads
   ``PENDING`` — never a silent 0.
6. **The ambiguity-drop confounder is named on the report's face**
   (:data:`AMBIGUITY_DROP_CONFOUNDER`) and instrumented by the per-arm
   ``offsets_recovered`` total, SUMMED over the manifests' ``per_pass_counters`` (the
   driver's own aggregation for that counter family; ``max_per_pass`` rides as a shape
   check). It is REPORTED, not gated: a decrease is a confounder to read the recall delta
   against, not by itself a harm signal, and folding it into the pre-registered verdict
   logic after the fact would be moving the goalposts.

Usage
-----
    python eval/tools/t4_score.py \
        --gold eval/synthetic-t4/gold/facts.jsonl \
        --runs eval/reports/session-59/t4-comparison \
        --headers eval/synthetic-t4/gold/injected-headers.json \
        --out-dir eval/reports/session-59/t4-comparison
"""

# OI-487 EXACT-KEY (session 108): header_collisions requires a byte-exact quote in the injected header lines (eval E14);
# the T4 "DON'T" verdict was read through it; spot-re-read before citing it again.
# Register: eval/OI487-EXACT-KEY-REGISTER.txt row(s) E14b. OI-487 EXACT-KEY end

from __future__ import annotations

import argparse
import glob
import json
import statistics
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

import oi144_ab_score as oi144  # noqa: E402
from score_run_gold import (  # noqa: E402
    FALLBACK_DATE_BAND_DAYS,
    FactView,
    claim_matches_fact,
    norm_text,
)
from score_run_gold import _as_float as _as_float  # noqa: E402
from score_run_gold import _as_iso_date as _as_iso_date  # noqa: E402

__all__ = [
    "T4ScoreError",
    "CHANNELS",
    "TARGET_CHANNELS",
    "DEFAULT_ARMS",
    "GoldFact",
    "ArmData",
    "fact_view",
    "infer_value_type",
    "load_gold_rows",
    "load_gold",
    "load_run_files",
    "build_arms",
    "fact_recovered",
    "recall_cell",
    "split_populations",
    "doc_was_run",
    "docs_covered_by_arm",
    "regression_vs_baseline",
    "per_channel_recall",
    "all_facts_per_channel",
    "baseline_loss_block",
    "header_collisions",
    "sibling_reattributed_block",
    "offsets_recovered_block",
    "AMBIGUITY_DROP_CONFOUNDER",
    "gfail_taxonomy",
    "endpoint_block",
    "per_pass_variance",
    "headline",
    "suggest_verdict",
    "score",
    "write_report",
    "main",
]


class T4ScoreError(RuntimeError):
    """A contract violation in the gold, the runs, or the run posture. Always fatal."""


#: The §7 channel enum. Every one of them appears in the per-channel table, so a channel
#: that produced no scored facts reads PENDING instead of vanishing.
CHANNELS: tuple[str, ...] = ("table", "scope", "image", "vector", "chart", "layout", "text")

#: The channels the v1-thi mechanism targets — the headline comparison's population.
TARGET_CHANNELS: tuple[str, ...] = ("table", "scope")

DEFAULT_ARMS: tuple[str, str] = ("v1", "v1-thi")

#: The row-group floor of the mechanism's target population (headerless groups).
DEFAULT_MIN_ROW_GROUP = 2

#: Required on every gold row. ``load_gold_rows`` refuses anything short of these.
REQUIRED_GOLD_FIELDS: tuple[str, ...] = (
    "fact_id",
    "doc",
    "channel",
    "expected_recoverable_today",
)

#: OI-162's discriminator fields. A gfail record missing ANY of them cannot be classified,
#: and a scorer that silently skipped it would under-report exactly the class the fix exists
#: to measure — so it is a loud error.
GFAIL_DISCRIMINATORS: tuple[str, ...] = ("in_shown_chunk", "in_canon", "fabricated")

#: Per-doc generator-manifest keys searched (in order) for the injected header lines.
HEADER_MANIFEST_KEYS: tuple[str, ...] = (
    "injected_header_lines",
    "group1_header_lines",
    "header_lines",
)

TRUST_LABEL = "synthetic"

#: Review F4 — the arm-ASYMMETRIC confounder that must be named on the report's face. It is
#: not a bug in either arm; it is a reason a v1-thi recall LOSS can be mechanical rather than
#: semantic, and a reader who does not know it will mis-read the delta.
AMBIGUITY_DROP_CONFOUNDER = (
    "ARM-ASYMMETRIC AMBIGUITY-DROP CONFOUNDER: with header injection on, the model's "
    "chunk-local offsets shift by len(header)+1 relative to the grounding text, so more "
    "claims fall into `_stage_claim`'s offset-recovery ladder — and that ladder accepts a "
    "relocation ONLY when the quote occurs exactly ONCE in the chunk. A quote appearing two "
    "or more times within its chunk (endemic in tables of repeated cell values) can "
    "therefore ground in `v1` and DROP in `v1-thi` for purely mechanical reasons. Read this "
    "block's `offsets_recovered` row beside any recall delta: a v1-thi decrease there, with "
    "grounding failures up, is this confounder rather than a quality difference."
)

NO_REAL_CORPUS_SENTENCE = (
    "Every number in this report is measured on a newly authored SYNTHETIC corpus that has "
    "not been Fable-revalidated; no real-corpus quality claim follows from it."
)


# ---------------------------------------------------------------------------------------
# small utilities
# ---------------------------------------------------------------------------------------
def _deep_merge(base: Mapping, over: Mapping) -> dict:
    """Recursive dict merge (``over`` wins on scalars). Used by fixtures and by nothing
    load-bearing in the scoring path."""
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), Mapping):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _find_all(obj: Any, key: str, path: str = "") -> list[tuple[str, Any]]:
    """Every ``(dotted path, value)`` where ``key`` appears anywhere under ``obj``."""
    found: list[tuple[str, Any]] = []
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            here = f"{path}.{k}" if path else str(k)
            if k == key:
                found.append((here, v))
            found.extend(_find_all(v, key, here))
    elif isinstance(obj, list | tuple):
        for i, v in enumerate(obj):
            found.extend(_find_all(v, key, f"{path}[{i}]"))
    return found


def _load_json(path: Path | str | None) -> Any:
    if not path:
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _iter_jsonl(path: Path | str) -> Iterable[dict]:
    with Path(path).open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:  # pragma: no cover - defensive
                raise T4ScoreError(f"{path}:{lineno} is not valid JSON: {exc}") from exc


# ---------------------------------------------------------------------------------------
# gold model + the FactView adapter (interpretation 1-3)
# ---------------------------------------------------------------------------------------
@dataclass(frozen=True)
class GoldFact:
    """One §7 gold row plus its flattened :class:`FactView`."""

    fact_id: str
    doc: str
    channel: str
    expected_recoverable_today: bool
    reason: str | None
    row_group: int | None
    view: FactView
    row: dict = field(repr=False, default_factory=dict)


def infer_value_type(row: Mapping) -> str:
    """Interpretation 1 — ``value_type`` for ``values_match``, explicit field first."""
    explicit = row.get("value_type")
    if explicit:
        return str(explicit)
    norm = row.get("value_norm")
    if isinstance(norm, Mapping):
        if any(k in norm for k in ("mag", "si")):
            return "quantity"
        if _as_iso_date(norm) is not None:
            return "date"
        return "text"
    if _as_iso_date(norm) is not None:
        return "date"
    if _as_float(norm) is not None and (row.get("unit") or isinstance(norm, int | float)):
        return "quantity"
    return "text"


def _names(value: Any) -> frozenset[str]:
    if value is None:
        return frozenset()
    items = value if isinstance(value, list | tuple | set | frozenset) else [value]
    out = {norm_text(v) for v in items}
    out.discard("")
    return frozenset(out)


def fact_view(row: Mapping) -> FactView:
    """The §7 gold row → ``score_run_gold.FactView`` adapter (this scorer owns it).

    ``entity_aliases`` → ``entity_names``, ``attribute`` (str OR list) →
    ``attribute_names``, ``value_norm``/``value_raw``/``modality``/``polarity``/``tolerance``
    pass through, ``value_type`` per :func:`infer_value_type`. ``unit`` and ``scope`` are
    NOT part of the predicate — see interpretations 2 and 3.
    """
    entity_names = _names(row.get("entity_aliases") or row.get("entity"))
    attribute_names = _names(row.get("attribute"))
    if not entity_names:
        raise T4ScoreError(f"gold row {row.get('fact_id')!r}: no usable entity_aliases")
    if not attribute_names:
        raise T4ScoreError(f"gold row {row.get('fact_id')!r}: no usable attribute")
    return FactView(
        fact_id=str(row["fact_id"]),
        doc=str(row["doc"]),
        entity_names=entity_names,
        attribute_names=attribute_names,
        value_type=infer_value_type(row),
        value_norm=row.get("value_norm"),
        value_raw=str(row.get("value_raw") or ""),
        modality=str(row.get("modality") or "assert"),
        polarity=str(row.get("polarity") or "affirms"),
        tolerance=dict(row.get("tolerance") or {}),
        language=str(row.get("language") or "und"),
        source_type=str(row.get("source_type") or "other"),
    )


def load_gold_rows(rows: Iterable[Mapping]) -> list[GoldFact]:
    """Validate + adapt gold rows. Every violation is fatal — a gold file this scorer had
    to guess about is not gold."""
    out: list[GoldFact] = []
    seen: set[str] = set()
    for row in rows:
        missing = [f for f in REQUIRED_GOLD_FIELDS if f not in row]
        if missing:
            raise T4ScoreError(
                f"gold row {row.get('fact_id', '<no fact_id>')!r} is missing required "
                f"field(s): {', '.join(missing)}"
            )
        fid = str(row["fact_id"])
        if fid in seen:
            raise T4ScoreError(f"duplicate gold fact_id {fid!r}")
        seen.add(fid)
        channel = str(row["channel"])
        if channel not in CHANNELS:
            raise T4ScoreError(
                f"gold row {fid!r}: unknown channel {channel!r} (expected one of "
                f"{', '.join(CHANNELS)})"
            )
        rg = row.get("row_group")
        # ``bool`` is an ``int`` subtype — a stray ``true`` must not become row_group 1.
        row_group = int(rg) if isinstance(rg, int | float) and not isinstance(rg, bool) else None
        out.append(
            GoldFact(
                fact_id=fid,
                doc=str(row["doc"]),
                channel=channel,
                expected_recoverable_today=bool(row["expected_recoverable_today"]),
                reason=(row.get("reason") or row.get("expected_lost_reason")),
                row_group=row_group,
                view=fact_view(row),
                row=dict(row),
            )
        )
    return out


def load_gold(path: Path | str) -> list[GoldFact]:
    facts = load_gold_rows(_iter_jsonl(path))
    if not facts:
        raise T4ScoreError(f"{path} carried no gold facts — nothing to score")
    return facts


def split_populations(facts: Sequence[GoldFact]) -> tuple[list[GoldFact], list[GoldFact]]:
    """BINDING delta 1 — (comparison population, expected-lost population)."""
    comparison = [f for f in facts if f.expected_recoverable_today]
    lost = [f for f in facts if not f.expected_recoverable_today]
    return comparison, lost


# ---------------------------------------------------------------------------------------
# run loading
# ---------------------------------------------------------------------------------------
@dataclass
class ArmData:
    """Every driver record for ONE arm, across all its per-doc run files."""

    arm: str
    runs: list = field(default_factory=list)
    manifests: list[dict] = field(default_factory=list)
    gfails: list[dict] = field(default_factory=list)
    claims: list[dict] = field(default_factory=list)
    claims_by_doc_id: dict[str, list[dict]] = field(default_factory=dict)
    #: pass number → doc_id → that pass's raw claims (``chunk_pass`` grain, valid passes)
    claims_by_pass: dict[int, dict[str, list[dict]]] = field(default_factory=dict)
    sha_by_doc_id: dict[str, str] = field(default_factory=dict)
    invalid_passes: list[int] = field(default_factory=list)
    #: every ``doc_id`` this arm has ANY record for (manifest or claims) — the basis for
    #: "was this document actually run in this arm?".
    doc_ids: set[str] = field(default_factory=set)


def load_run_files(paths: Iterable[Path | str]) -> list:
    """``oi144_ab_score.load_runs`` — the driver record contract, imported not re-derived."""
    return oi144.load_runs([Path(p) for p in paths])


def build_arms(runs: Sequence, arms: Sequence[str]) -> dict[str, ArmData]:
    out: dict[str, ArmData] = {a: ArmData(arm=a) for a in arms}
    for run in runs:
        if run.arm not in out:
            continue
        data = out[run.arm]
        data.runs.append(run)
        data.manifests.extend(run.manifests)
        data.gfails.extend(run.other.get("gfail", []))
        for m in run.manifests:
            did, sha = m.get("doc_id"), m.get("doc_sha256")
            if did:
                data.doc_ids.add(str(did))
                if sha:
                    data.sha_by_doc_id[str(did)] = str(sha)
        for doc_id, claims in run.claims_by_doc.items():
            data.doc_ids.add(str(doc_id))
            data.claims.extend(claims)
            data.claims_by_doc_id.setdefault(str(doc_id), []).extend(claims)
        for rec in run.records:
            pass_no = rec.get("pass")
            if pass_no is None:
                continue
            if rec.get("invalid_pass"):
                if int(pass_no) not in data.invalid_passes:
                    data.invalid_passes.append(int(pass_no))
                continue
            by_doc = data.claims_by_pass.setdefault(int(pass_no), {})
            by_doc.setdefault(str(rec.get("doc_id")), []).extend(rec.get("claims") or [])
    empty = [a for a, d in out.items() if not d.runs]
    if empty:
        raise T4ScoreError(
            f"no driver records for requested arm(s): {', '.join(sorted(empty))} — "
            f"arms present in the run files: "
            f"{', '.join(sorted({str(r.arm) for r in runs})) or '<none>'}"
        )
    return out


def _claims_for_doc(arm: ArmData, gold_doc: str, doc_map: Mapping | None) -> list[dict]:
    """Interpretation 4 — doc-attributed candidates, or DOC-BLIND when no map is supplied."""
    if not doc_map:
        return arm.claims
    out: list[dict] = []
    for doc_id, claims in arm.claims_by_doc_id.items():
        if _doc_name(arm, doc_id, doc_map) == gold_doc:
            out.extend(claims)
    return out


def _doc_name(arm: ArmData, doc_id: str, doc_map: Mapping) -> str | None:
    return doc_map.get(doc_id) or doc_map.get(arm.sha_by_doc_id.get(doc_id, ""))


def doc_was_run(arm: ArmData, gold_doc: str, doc_map: Mapping | None) -> bool:
    """Did THIS arm actually run ``gold_doc``?

    Without a doc map there is no way to tell, and matching is doc-blind by declaration
    (interpretation 4, which warns) — so everything counts as run. WITH a map, a gold
    document that maps to no run in this arm was NOT RUN, and its facts must never be
    matched against another document's claims.

    This is the fix for a real-run defect: the extraction-ineligible C1 XLSX was excluded
    from the campaign, but its facts were matched doc-blind against the C1 DOCX/HTML
    siblings — which plant the SAME values by construction — and the scorecard reported
    them as "recovered anyway" findings with no warning at all.
    """
    if not doc_map:
        return True
    return any(_doc_name(arm, did, doc_map) == gold_doc for did in arm.doc_ids)


def docs_covered_by_arm(
    facts: Sequence[GoldFact], arms: Mapping[str, ArmData], doc_map: Mapping | None
) -> dict[str, list[str]]:
    """Per arm, the sorted gold documents that arm actually ran (A8 D2).

    Two arms with different document coverage make every headline cell rest on a different
    denominator. The per-cell ``not_run_fact_ids`` list already carries that, but only fact
    by fact; D2 compares the FROZEN session-59 ``v1`` baseline (21 of the 23 T4 documents)
    against a fresh ``a8`` arm (23), so the asymmetry is a standing property of the report
    and deserves one number per arm.

    Without a doc map every document counts as run — the doc-blind upper bound the existing
    DOC-BLIND warning already declares. Nothing here pretends to know better.
    """
    gold_docs = sorted({f.doc for f in facts})
    return {n: [d for d in gold_docs if doc_was_run(a, d, doc_map)] for n, a in arms.items()}


def regression_vs_baseline(
    facts: Sequence[GoldFact],
    arms: Mapping[str, ArmData],
    baseline_arm: str,
    treatment_arm: str,
    *,
    doc_map: Mapping | None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
    channels: Sequence[str] = TARGET_CHANNELS,
) -> dict:
    """Condition 3's carrier (A8 design §8, round-1 MAJOR-4): facts the BASELINE recovered and
    the TREATMENT did not, over the documents BOTH arms ran.

    The headline delta cannot answer this. ``_cell_for`` scores each arm over the documents
    THAT arm ran, so ``recall(a8) − recall(v1)`` is a difference of two numbers with different
    denominators — and D2's arms genuinely differ (the frozen v1 baseline ran 21 documents,
    `a8` runs 22: `c1-register-en.xlsx` is `spreadsheet` ⇒ extraction-ineligible and the driver
    refuses it in BOTH arms, so 4 of the 64 gold table facts are outside the measurable
    population and the shared table+scope population is 60 + 16 = 76).
    ``baseline_loss_block`` is a different question again — the expected-LOST facts.

    So: one intersected denominator, both arms scored on it, and the per-fact list of what
    moved. Each row carries how many PASSES each arm recovered the fact in — a single miss over
    six passes is noise or signal depending on how often the baseline saw it, and the count is
    what tells them apart.
    """
    covered = docs_covered_by_arm(facts, arms, doc_map)
    shared = sorted(set(covered.get(baseline_arm, [])) & set(covered.get(treatment_arm, [])))
    shared_set = set(shared)
    population = [f for f in facts if f.doc in shared_set and f.channel in tuple(channels)]

    def recovered(name: str, fact: GoldFact) -> bool:
        return fact_recovered(
            fact,
            _claims_for_doc(arms[name], fact.doc, doc_map),
            date_band_days=date_band_days,
        )

    def passes_recovered(name: str, fact: GoldFact) -> tuple[int, int]:
        by_pass = arms[name].claims_by_pass
        hits = sum(
            1
            for pass_no in sorted(by_pass)
            if fact_recovered(
                fact,
                _pass_claims_for_doc(arms[name], pass_no, fact.doc, doc_map),
                date_band_days=date_band_days,
            )
        )
        return hits, len(by_pass)

    rows: list[dict] = []
    hits = {name: 0 for name in (baseline_arm, treatment_arm)}
    for fact in population:
        got = {name: recovered(name, fact) for name in (baseline_arm, treatment_arm)}
        for name, ok in got.items():
            hits[name] += int(ok)
        if got[baseline_arm] and not got[treatment_arm]:
            b_hits, b_seen = passes_recovered(baseline_arm, fact)
            t_hits, t_seen = passes_recovered(treatment_arm, fact)
            rows.append(
                {
                    "fact_id": fact.fact_id,
                    "doc": fact.doc,
                    "channel": fact.channel,
                    "attribute": fact.row.get("attribute"),
                    "value_raw": fact.row.get("value_raw"),
                    "passes_recovered": {baseline_arm: b_hits, treatment_arm: t_hits},
                    "passes_seen": max(b_seen, t_seen),
                }
            )

    denominator = len(population)
    recall_on_shared = {
        name: {
            "recovered": hits[name],
            "denominator": denominator,
            "recall": (hits[name] / denominator) if denominator else None,
        }
        for name in (baseline_arm, treatment_arm)
    }
    delta = (
        None
        if not denominator
        else recall_on_shared[treatment_arm]["recall"] - recall_on_shared[baseline_arm]["recall"]
    )
    return {
        "note": (
            "Condition 3. Facts the baseline recovered and the treatment did not, over the "
            "documents BOTH arms ran — ONE denominator, unlike the headline delta."
        ),
        # Round-2 verify, NEW-3. The two candidate readings are NOT equivalent and the frozen
        # data proves it: v1 vs v1-thi scores recall_delta_on_shared = 0.0 WITH n_regressions
        # = 2 (two facts lost, two gained). "No regression" is the per-fact list being empty;
        # the delta is a net figure that a swap hides. ONE reading, stated in the payload so a
        # reader cannot pick the other by accident.
        "reading": "condition 3 is MET iff n_regressions == 0",
        "condition_met": len(rows) == 0,
        "recall_delta_is_not_the_reading": (
            "recall_delta_on_shared is REPORT-ONLY: it nets losses against gains, so 0.0 is "
            "reachable with regressions present (measured: v1 vs v1-thi, delta 0.0, 2 lost)."
        ),
        "baseline_arm": baseline_arm,
        "treatment_arm": treatment_arm,
        "channels": list(channels),
        "shared_docs": shared,
        "n_shared_docs": len(shared),
        "n_shared_facts": denominator,
        "recall_on_shared": recall_on_shared,
        "recall_delta_on_shared": delta,
        "n_regressions": len(rows),
        "by_channel": dict(sorted(Counter(r["channel"] for r in rows).items())),
        "rows": rows,
        "status": "OK" if denominator else "PENDING",
    }


def _partition_by_run(
    arm: ArmData, facts: Sequence[GoldFact], doc_map: Mapping | None
) -> tuple[list[GoldFact], list[GoldFact]]:
    """(facts whose doc this arm ran, facts whose doc it did not)."""
    ran = [f for f in facts if doc_was_run(arm, f.doc, doc_map)]
    ran_ids = {f.fact_id for f in ran}
    return ran, [f for f in facts if f.fact_id not in ran_ids]


def _pass_claims_for_doc(
    arm: ArmData, pass_no: int, gold_doc: str, doc_map: Mapping | None
) -> list[dict]:
    by_doc = arm.claims_by_pass.get(pass_no, {})
    if not doc_map:
        return [c for claims in by_doc.values() for c in claims]
    out: list[dict] = []
    for doc_id, claims in by_doc.items():
        if _doc_name(arm, doc_id, doc_map) == gold_doc:
            out.extend(claims)
    return out


# ---------------------------------------------------------------------------------------
# recall
# ---------------------------------------------------------------------------------------
def fact_recovered(
    fact: GoldFact, claims: Iterable[Mapping], *, date_band_days: int = FALLBACK_DATE_BAND_DAYS
) -> bool:
    """The imported §2.1 predicate over one arm's claim population."""
    return any(
        claim_matches_fact(dict(c), fact.view, date_band_days=date_band_days) for c in claims
    )


def recall_cell(
    facts: Sequence[GoldFact],
    claims: Sequence[Mapping],
    *,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
    label: str = "",
) -> dict:
    """One recall cell. An EMPTY DENOMINATOR reads ``PENDING`` and can never read PASS."""
    if not facts:
        return {
            "label": label,
            "denominator": 0,
            "recovered": 0,
            "recall": None,
            "status": "PENDING",
            "note": (
                "PENDING — empty denominator: no gold facts in this scoring population, so "
                "no recall number exists here. This is never a pass (OI-206)."
            ),
            "recovered_fact_ids": [],
            "missed_fact_ids": [],
            "not_run_fact_ids": [],
        }
    hits = [f.fact_id for f in facts if fact_recovered(f, claims, date_band_days=date_band_days)]
    hitset = set(hits)
    return {
        "label": label,
        "denominator": len(facts),
        "recovered": len(hits),
        "recall": len(hits) / len(facts),
        "status": "OK",
        "note": "",
        "recovered_fact_ids": hits,
        "missed_fact_ids": [f.fact_id for f in facts if f.fact_id not in hitset],
        "not_run_fact_ids": [],
    }


def _cell_for(
    arm: ArmData,
    facts: Sequence[GoldFact],
    doc_map: Mapping | None,
    date_band_days: int,
    label: str,
) -> dict:
    """Recall over facts that may span documents — candidates resolved per fact's doc.

    Facts whose document this arm never ran are held OUT of the denominator and listed as
    ``not_run_fact_ids``: counting them as misses would depress recall with documents that
    were never in the campaign, and matching them doc-blind would credit them with a
    sibling document's claims (the real-run defect :func:`doc_was_run` documents).
    """
    ran, not_run = _partition_by_run(arm, facts, doc_map)
    not_run_ids = [f.fact_id for f in not_run]
    if not ran:
        cell = recall_cell([], [], date_band_days=date_band_days, label=label)
        cell["not_run_fact_ids"] = not_run_ids
        if not_run_ids:
            cell["note"] = (
                f"PENDING — every gold fact in this population ({len(not_run_ids)}) belongs "
                "to a document this arm never ran (NOT-RUN). Never a pass, and never matched "
                "against another document's claims."
            )
        return cell
    hits: list[str] = []
    for f in ran:
        if fact_recovered(f, _claims_for_doc(arm, f.doc, doc_map), date_band_days=date_band_days):
            hits.append(f.fact_id)
    hitset = set(hits)
    return {
        "label": label,
        "denominator": len(ran),
        "recovered": len(hits),
        "recall": len(hits) / len(ran),
        "status": "OK",
        "note": (
            f"{len(not_run_ids)} fact(s) held out as NOT-RUN (their document was not run in "
            "this arm)."
            if not_run_ids
            else ""
        ),
        "recovered_fact_ids": hits,
        "missed_fact_ids": [f.fact_id for f in ran if f.fact_id not in hitset],
        "not_run_fact_ids": not_run_ids,
    }


def per_channel_recall(
    facts: Sequence[GoldFact],
    arms: Mapping[str, ArmData],
    *,
    doc_map: Mapping | None = None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
) -> dict[str, dict[str, dict]]:
    """{arm: {channel: cell}} over the COMPARISON population only (delta 1)."""
    comparison, _ = split_populations(facts)
    out: dict[str, dict[str, dict]] = {}
    for name, arm in arms.items():
        out[name] = {
            ch: _cell_for(
                arm,
                [f for f in comparison if f.channel == ch],
                doc_map,
                date_band_days,
                f"{name}/{ch}",
            )
            for ch in CHANNELS
        }
    return out


def all_facts_per_channel(
    facts: Sequence[GoldFact],
    arms: Mapping[str, ArmData],
    *,
    doc_map: Mapping | None = None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
) -> dict[str, dict[str, dict]]:
    """{arm: {channel: cell}} over **ALL** gold facts of the channel — the whole population.

    ``per_channel_recall`` scores the COMPARISON population only (BINDING delta 1: a fact
    carrying ``expected_recoverable_today = false`` is excluded there by construction and
    reported in :func:`baseline_loss_block` instead). That is the right instrument for a
    STRATEGY comparison and its readings are frozen (session 59) — this block does not touch
    it.

    But a channel whose gold facts are ALL marked expected-lost then reads ``PENDING,
    denominator 0`` in ``per_channel``, and any consumer that gates on that cell is reading an
    empty population rather than a measurement (A8 D2 DEFECT 2, `eval/reports/session-76/d2/
    report.md` §2; owner ruling session 77, route (C)). This block is the population-complete
    reading for such a consumer: SAME :func:`fact_recovered` predicate, SAME doc-map NOT-RUN
    partition (a fact whose document this arm never ran is held out, never a miss), and the
    same cell shape carrying ``recovered_fact_ids`` / ``missed_fact_ids`` /
    ``not_run_fact_ids``.

    It is a SUPERSET of ``per_channel`` per cell, never a replacement: a comparison between
    arms still belongs to ``per_channel`` + ``baseline_loss``.
    """
    out: dict[str, dict[str, dict]] = {}
    for name, arm in arms.items():
        out[name] = {
            ch: _cell_for(
                arm,
                [f for f in facts if f.channel == ch],
                doc_map,
                date_band_days,
                f"{name}/all/{ch}",
            )
            for ch in CHANNELS
        }
    return out


def headline(
    facts: Sequence[GoldFact],
    arms: Mapping[str, ArmData],
    *,
    doc_map: Mapping | None = None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
    min_row_group: int = DEFAULT_MIN_ROW_GROUP,
    baseline_arm: str = DEFAULT_ARMS[0],
    treatment_arm: str = DEFAULT_ARMS[1],
) -> dict:
    """Plan §4 headline: table+scope recall, overall AND row_group >= ``min_row_group``."""
    comparison, _ = split_populations(facts)
    target_channel_facts = [f for f in comparison if f.channel in TARGET_CHANNELS]
    target_pop = [
        f for f in target_channel_facts if f.row_group is not None and f.row_group >= min_row_group
    ]
    overall = {
        n: _cell_for(a, target_channel_facts, doc_map, date_band_days, f"{n}/overall")
        for n, a in arms.items()
    }
    target = {
        n: _cell_for(a, target_pop, doc_map, date_band_days, f"{n}/rg>={min_row_group}")
        for n, a in arms.items()
    }

    def _delta(cells: Mapping[str, Mapping]) -> float | None:
        b, t = cells.get(baseline_arm), cells.get(treatment_arm)
        if not b or not t or b["recall"] is None or t["recall"] is None:
            return None
        return t["recall"] - b["recall"]

    return {
        "channels": list(TARGET_CHANNELS),
        "min_row_group": min_row_group,
        "baseline_arm": baseline_arm,
        "treatment_arm": treatment_arm,
        "overall": overall,
        "target_population": target,
        "overall_delta": _delta(overall),
        "target_delta": _delta(target),
        "target_fact_ids": [f.fact_id for f in target_pop],
    }


def baseline_loss_block(
    lost_facts: Sequence[GoldFact],
    arms: Mapping[str, ArmData],
    *,
    doc_map: Mapping | None = None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
) -> dict:
    """BINDING delta 1 — the expected-lost population, measured but NEVER compared.

    Expected recall ≈ 0. A fact recovered ANYWAY is a finding: either the pipeline is better
    than the gap analysis assumed, or the fact leaked into a textual channel.

    Each row carries a ``status``: ``MEASURED`` when at least one arm actually ran the
    fact's document, ``NOT-RUN`` when none did. A ``NOT-RUN`` row is never matched and can
    never read "recovered" — the real-run defect this guards is the extraction-ineligible
    C1 XLSX (excluded from the campaign) being credited with its DOCX/HTML siblings' claims,
    which plant the SAME values by construction. Candidates are always doc-scoped through
    :func:`_claims_for_doc`; the arm's whole claim pool is used only in the declared
    doc-blind mode.
    """
    rows: list[dict] = []
    findings: list[str] = []
    not_run_ids: list[str] = []
    for f in lost_facts:
        ran_arms = [n for n, a in arms.items() if doc_was_run(a, f.doc, doc_map)]
        if not ran_arms:
            not_run_ids.append(f.fact_id)
            rows.append(
                {
                    "fact_id": f.fact_id,
                    "doc": f.doc,
                    "channel": f.channel,
                    "reason": f.reason,
                    "status": "NOT-RUN",
                    "recovered_by": [],
                    "recovered_anyway": False,
                    "note": (
                        "NOT-RUN — no arm ran this document, so no recovery statement is "
                        "possible. NOT a measured zero, and never matched against another "
                        "document's claims."
                    ),
                }
            )
            continue
        by = [
            n
            for n in ran_arms
            if fact_recovered(
                f, _claims_for_doc(arms[n], f.doc, doc_map), date_band_days=date_band_days
            )
        ]
        rows.append(
            {
                "fact_id": f.fact_id,
                "doc": f.doc,
                "channel": f.channel,
                "reason": f.reason,
                "status": "MEASURED",
                "arms_run": sorted(ran_arms),
                "recovered_by": sorted(by),
                "recovered_anyway": bool(by),
            }
        )
        if by:
            findings.append(
                f"{f.fact_id} ({f.channel}, reason={f.reason or 'unstated'}) was marked "
                f"expected_recoverable_today=false but WAS recovered by {', '.join(sorted(by))} "
                "— a finding, not a strategy delta."
            )
    per_channel = Counter(f.channel for f in lost_facts)
    return {
        "n_facts": len(lost_facts),
        "n_measured": len(lost_facts) - len(not_run_ids),
        "n_not_run": len(not_run_ids),
        "by_channel": dict(sorted(per_channel.items())),
        "rows": rows,
        "findings": findings,
        "not_run_fact_ids": not_run_ids,
        "note": (
            "BASELINE-LOSS MEASUREMENT (BINDING delta 1). These facts are EXCLUDED from the "
            "v1 vs v1-thi comparison; expected recall is ≈0 and a non-zero row is a finding. "
            "NOT-RUN rows carry no recovery statement at all."
        ),
    }


# ---------------------------------------------------------------------------------------
# BINDING delta 4 — injection collision
# ---------------------------------------------------------------------------------------
def header_collisions(claims: Sequence[Mapping], header_lines: Iterable[str]) -> dict:
    """(i) of delta 4 — claims whose quote BYTE-matches an injected group-1 header line.

    Byte-match means exact string equality: no normalization, no whitespace collapse. A
    ``contains`` count rides as a secondary row (an injected header quoted INSIDE a longer
    quote is suggestive, not the measurement).
    """
    lines = {str(h) for h in header_lines if str(h)}
    if not lines:
        return {
            "status": "PENDING",
            "byte_match": None,
            "contains": None,
            "n_header_lines": 0,
            "matched_quotes": [],
            "note": (
                "PENDING — no injected header lines supplied (--headers / "
                "--generator-manifest). The collision measurement is NOT zero; it is "
                "unmeasured."
            ),
        }
    exact: list[str] = []
    contains = 0
    for c in claims:
        q = c.get("quote")
        if not isinstance(q, str):
            continue
        if q in lines:
            exact.append(q)
            continue
        if any(h in q for h in lines):
            contains += 1
    return {
        "status": "MEASURED",
        "byte_match": len(exact),
        "contains": contains,
        "n_header_lines": len(lines),
        "matched_quotes": sorted(set(exact)),
        "note": (
            "Byte-exact quote == injected header line. Gfail classes CANNOT see this class: "
            "the header exists in canon at group 1, so a collided quote grounds normally."
        ),
    }


def sibling_reattributed_block(
    arms: Mapping[str, ArmData], baseline_arm: str, treatment_arm: str
) -> dict:
    """(ii) of delta 4 — the ``sibling_reattributed`` counter, wherever the driver puts it.

    The counter's home in the manifest is not pinned by the plan, so it is located by a
    recursive key search; the chosen path is reported. Absent counter => PENDING, never 0
    (a silent 0 here would read as "no collisions" when nothing was measured).
    """
    by_arm: dict[str, int | None] = {}
    paths: set[str] = set()
    for name, arm in arms.items():
        total: int | None = None
        for m in arm.manifests:
            found = _find_all(m, "sibling_reattributed")
            if not found:
                continue
            found.sort(key=lambda pv: (0 if "per_arm_counters" in pv[0] else 1, pv[0]))
            path, value = found[0]
            paths.add(path)
            num = _as_float(value)
            if num is None:
                raise T4ScoreError(
                    f"arm {name}: sibling_reattributed at {path} is not numeric ({value!r})"
                )
            total = (total or 0) + int(num)
        by_arm[name] = total
    b, t = by_arm.get(baseline_arm), by_arm.get(treatment_arm)
    measured = b is not None and t is not None
    return {
        "status": "MEASURED" if measured else "PENDING",
        "by_arm": by_arm,
        "delta": (t - b) if measured else None,
        "source_path": sorted(paths)[0] if paths else None,
        "note": (
            "OI-161 sibling-retry re-attribution. A v1-thi excess means injected-header "
            "quotes were silently re-attributed to a sibling chunk with NO gfail."
        )
        if measured
        else (
            "PENDING — no sibling_reattributed counter found in the run manifests. NOT zero; "
            "unmeasured. The driver must emit it for the delta-4 pair to be complete."
        ),
    }


#: The offset-recovery tiers ``_stage_claim`` counts separately (extract.py:1629-1631).
#: ``offsets_recovered_fa_fold`` (FA-11): the fa locate tier of the v1 path; UNSEEDED in ``_stage_claim``, so a run
#: that never reached the tier carries no such key (absent, never 0).
OFFSET_RECOVERY_TIERS: tuple[str, ...] = (
    "offsets_recovered_ws_stripped",
    "offsets_recovered_punct_fold",
    "offsets_recovered_fa_fold",
)


def offsets_recovered_block(
    arms: Mapping[str, ArmData], baseline_arm: str, treatment_arm: str
) -> dict:
    """Review F4's instrument — the per-arm ``offsets_recovered`` total and its delta.

    Source: the driver manifest's ``per_pass_counters`` (one BATCH-level counters dict per
    executed pass), read deliberately rather than off the per-chunk payload, which is
    ×batch-replicated and last-valid-pass-only (the driver's own ``counter_sources`` note).

    **Aggregation = SUM across passes and documents.** The per-pass dicts are per-pass, not
    cumulative — the driver aggregates its sibling counters (``repair_retries``,
    ``truncation_failures``) the same way, so summing keeps this row commensurable with
    them. ``max_per_pass`` rides alongside as a shape check: a total dominated by one pass
    is a different story from one spread evenly, and the max makes that visible without a
    second aggregation convention.

    Absent counter => PENDING, never 0.
    """
    by_arm: dict[str, int | None] = {}
    max_per_pass: dict[str, int | None] = {}
    tiers: dict[str, dict[str, int]] = {}
    for name, arm in arms.items():
        total: int | None = None
        seen_max: int | None = None
        tier_totals: dict[str, int] = {}
        for m in arm.manifests:
            per_pass = m.get("per_pass_counters")
            if not isinstance(per_pass, list):
                continue
            for counters in per_pass:
                if not isinstance(counters, Mapping) or "offsets_recovered" not in counters:
                    continue
                num = _as_float(counters["offsets_recovered"])
                if num is None:
                    raise T4ScoreError(
                        f"arm {name}: offsets_recovered is not numeric "
                        f"({counters['offsets_recovered']!r})"
                    )
                total = (total or 0) + int(num)
                seen_max = int(num) if seen_max is None else max(seen_max, int(num))
                for tier in OFFSET_RECOVERY_TIERS:
                    tv = _as_float(counters.get(tier))
                    if tv is not None:
                        tier_totals[tier] = tier_totals.get(tier, 0) + int(tv)
        by_arm[name] = total
        max_per_pass[name] = seen_max
        tiers[name] = tier_totals
    b, t = by_arm.get(baseline_arm), by_arm.get(treatment_arm)
    measured = b is not None and t is not None
    return {
        "status": "MEASURED" if measured else "PENDING",
        "by_arm": by_arm,
        "delta": (t - b) if measured else None,
        "max_per_pass": max_per_pass,
        "tiers": tiers,
        "source_path": "per_pass_counters[*].offsets_recovered (SUM over passes and docs)",
        "note": (
            "`_stage_claim` relocates a mis-offset quote ONLY on a unique in-chunk match "
            "(extract.py:1377-1419). A v1-thi DECREASE here alongside more grounding "
            "failures is the arm-asymmetric ambiguity-drop confounder, not a quality delta."
        )
        if measured
        else (
            "PENDING — no `offsets_recovered` key in any manifest's per_pass_counters. NOT "
            "zero; unmeasured, so the ambiguity-drop confounder is UNBOUNDED in this report."
        ),
    }


# ---------------------------------------------------------------------------------------
# gfail taxonomy (OI-162 discriminators)
# ---------------------------------------------------------------------------------------
def gfail_taxonomy(gfails: Sequence[Mapping]) -> dict:
    """fabricated / cross-chunk / canon-defect, off the FIXED discriminator fields.

    * ``fabricated``      — the quote is in neither the shown chunk nor canon.
    * ``cross-chunk``     — in canon, but not in the chunk the model was shown.
    * ``canon-defect``    — in the shown chunk, yet grounding failed (typography / spanmap).

    A record missing a discriminator raises: the sibling lane adds these fields, and a
    scorer that shrugged them off would silently under-count fabrication.
    """
    buckets = {"fabricated": 0, "cross-chunk": 0, "canon-defect": 0}
    driver_classes: Counter = Counter()
    examples: dict[str, list[str]] = {k: [] for k in buckets}
    for rec in gfails:
        missing = [k for k in GFAIL_DISCRIMINATORS if k not in rec]
        if missing:
            raise T4ScoreError(
                f"gfail record (cls={rec.get('cls')!r}, chunk={rec.get('chunk_id')!r}) is "
                f"missing discriminator field(s): {', '.join(missing)}. The OI-162 fix must "
                "stamp them on EVERY gfail record; a missing field is not a skippable row."
            )
        driver_classes[str(rec.get("cls"))] += 1
        if rec["in_shown_chunk"]:
            key = "canon-defect"
        elif rec["fabricated"] or not rec["in_canon"]:
            key = "fabricated"
        else:
            key = "cross-chunk"
        buckets[key] += 1
        if len(examples[key]) < 5:
            examples[key].append(str(rec.get("quote", ""))[:120])
    return {
        "total": len(gfails),
        "buckets": buckets,
        "driver_classes": dict(sorted(driver_classes.items())),
        "examples": examples,
    }


# ---------------------------------------------------------------------------------------
# BINDING delta 3 — dispatch-dark posture + endpoint pinning
# ---------------------------------------------------------------------------------------
def endpoint_block(arms: Mapping[str, ArmData]) -> dict:
    """Both arms of one document must have run on the SAME pinned engine.

    Mismatch is an ERROR (the arms are then not comparable — endpoint identity is an
    uncontrolled variable). An absent pin is a LOUD WARNING: unverifiable, never assumed OK.
    """
    pins: dict[str, dict[str, Any]] = {}
    dispatch: set[str] = set()
    unknown_dispatch = 0
    for name, arm in arms.items():
        for m in arm.manifests:
            key = str(m.get("doc_sha256") or m.get("doc_id") or "<unknown-doc>")
            pin = (m.get("invocation") or {}).get("endpoint_pinned")
            pins.setdefault(key, {})[name] = pin
            found = _find_all(m, "dispatch")
            if found:
                dispatch.add(str(found[0][1]))
            else:
                unknown_dispatch += 1
    warnings: list[str] = []
    mismatched: list[str] = []
    unverifiable: list[str] = []
    for doc_key, by_arm in sorted(pins.items()):
        values = [v for v in by_arm.values() if v]
        if len(by_arm) < 2:
            warnings.append(
                f"doc {doc_key}: only arm(s) {sorted(by_arm)} present — no pin to compare"
            )
        if len(values) < len(by_arm):
            unverifiable.append(doc_key)
        if len(set(values)) > 1:
            mismatched.append(f"{doc_key}: {by_arm}")
    if mismatched:
        raise T4ScoreError(
            "endpoint pin MISMATCH between arms of the same document — the arms are not "
            f"comparable: {'; '.join(mismatched)}"
        )
    if unverifiable:
        warnings.append(
            "endpoint identity UNVERIFIABLE for doc(s) "
            f"{', '.join(unverifiable)} — the manifest carries no invocation.endpoint_pinned, "
            "so BINDING delta 3's same-engine requirement could not be checked."
        )
    if unknown_dispatch:
        warnings.append(
            f"{unknown_dispatch} manifest(s) carry no `dispatch` field — the pre-registered "
            "`dispatch: dark` posture (BINDING delta 3) is unverifiable for them."
        )
    if dispatch - {"dark"}:
        warnings.append(
            f"manifests record dispatch={sorted(dispatch)} — delta 3 pre-registered `dark`."
        )
    status = "VERIFIED"
    if unverifiable or unknown_dispatch:
        status = "UNVERIFIABLE"
    return {
        "status": status,
        "pins_by_doc": pins,
        "dispatch": dispatch,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------------------
# OI-69 honesty — per-pass variance
# ---------------------------------------------------------------------------------------
def per_pass_variance(
    arm: ArmData,
    facts: Sequence[GoldFact],
    *,
    doc_map: Mapping | None = None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
) -> dict:
    """Recovered-fact count per EXECUTED VALID pass, beside the vote-union number.

    The headline recall is over the vote-union (``converged``); this row says how much of it
    any single pass would have produced. Non-batch-invariant models make per-pass counts
    differ — that is expected and reported, never asserted away as byte parity.
    """
    comparison, _ = split_populations(facts)
    per_pass: dict[str, int] = {}
    for pass_no in sorted(arm.claims_by_pass):
        per_pass[str(pass_no)] = sum(
            1
            for f in comparison
            if fact_recovered(
                f,
                _pass_claims_for_doc(arm, pass_no, f.doc, doc_map),
                date_band_days=date_band_days,
            )
        )
    values = list(per_pass.values())
    union = sum(
        1
        for f in comparison
        if fact_recovered(f, _claims_for_doc(arm, f.doc, doc_map), date_band_days=date_band_days)
    )
    return {
        "arm": arm.arm,
        "n_passes_scored": len(values),
        "invalid_passes_excluded": sorted(arm.invalid_passes),
        "per_pass_recovered": per_pass,
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "mean": (sum(values) / len(values)) if values else None,
        "stdev": statistics.pstdev(values) if values else None,
        "union_recovered": union,
        "denominator": len(comparison),
        "note": (
            "Per-pass counts are expected to differ (OI-69: the extract model is not "
            "batch-invariant). No byte-parity claim is made across arms or passes."
        ),
    }


# ---------------------------------------------------------------------------------------
# verdict
# ---------------------------------------------------------------------------------------
def suggest_verdict(
    head: Mapping,
    *,
    gfails: Mapping[str, Mapping],
    collisions: Mapping[str, Mapping],
    sibling: Mapping,
) -> dict:
    """PRE-REGISTERED suggestion logic. The label is always ``SUGGESTED`` — the orchestrator
    fills the recommendation slot from the numbers.

    * any PENDING input                              → ``PENDING``
    * no target-population recall improvement        → ``don't``
    * improvement, but fabrication or an injection-collision indicator worsens
                                                     → ``measure-more``
    * improvement with neither worsening             → ``adopt``
    """
    base, treat = head["baseline_arm"], head["treatment_arm"]
    reasons: list[str] = []
    pending: list[str] = []

    for arm in (base, treat):
        cell = head["target_population"].get(arm) or {}
        if cell.get("status") != "OK":
            pending.append(f"target-population recall for {arm} is {cell.get('status')}")
    coll = collisions.get(treat) or {}
    if coll.get("status") != "MEASURED":
        pending.append(f"injected-header collision count for {treat} is {coll.get('status')}")
    if sibling.get("status") != "MEASURED":
        pending.append(f"sibling_reattributed delta is {sibling.get('status')}")

    if pending:
        return {
            "label": "SUGGESTED",
            "verdict": "PENDING",
            "reasons": pending,
            "recommendation_slot": "",
        }

    delta = head.get("target_delta")
    improved = delta is not None and delta > 0
    fab_b = int(((gfails.get(base) or {}).get("buckets") or {}).get("fabricated", 0))
    fab_t = int(((gfails.get(treat) or {}).get("buckets") or {}).get("fabricated", 0))
    fabrication_worse = fab_t > fab_b
    collision = int(coll.get("byte_match") or 0) > 0
    sibling_worse = int(sibling.get("delta") or 0) > 0

    if not improved:
        verdict = "don't"
        reasons.append(
            f"target-population recall delta = {delta} — no improvement on the population "
            "the mechanism targets (row_group >= "
            f"{head['min_row_group']}, channels {', '.join(head['channels'])})."
        )
    elif fabrication_worse or collision or sibling_worse:
        verdict = "measure-more"
        if fabrication_worse:
            reasons.append(f"fabrication bucket worsens: {base}={fab_b} → {treat}={fab_t}.")
        if collision:
            reasons.append(
                f"{coll['byte_match']} claim quote(s) byte-match an injected header line in "
                f"{treat} — the injection-collision class is live."
            )
        if sibling_worse:
            reasons.append(
                f"sibling_reattributed delta = {sibling['delta']} — silently re-attributed "
                "quotes, invisible to the gfail classes."
            )
        reasons.append(f"target-population recall delta = {delta:+.4f} (an improvement).")
    else:
        verdict = "adopt"
        reasons.append(
            f"target-population recall delta = {delta:+.4f} with no fabrication increase "
            f"({fab_b} → {fab_t}), zero injected-header byte-matches and a "
            f"sibling_reattributed delta of {sibling['delta']}."
        )
    return {
        "label": "SUGGESTED",
        "verdict": verdict,
        "reasons": reasons,
        "recommendation_slot": "",
    }


# ---------------------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------------------
def score(
    *,
    gold_path: Path | str,
    run_paths: Sequence[Path | str],
    arms: Sequence[str] = DEFAULT_ARMS,
    header_lines_by_doc: Mapping[str, Sequence[str]] | None = None,
    doc_map: Mapping | None = None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
    min_row_group: int = DEFAULT_MIN_ROW_GROUP,
) -> dict:
    facts = load_gold(gold_path)
    arm_data = build_arms(load_run_files(run_paths), tuple(arms))
    baseline_arm, treatment_arm = tuple(arms)[0], tuple(arms)[-1]

    warnings: list[str] = []
    if not doc_map:
        warnings.append(
            "DOC-BLIND MATCHING: no --doc-map supplied, so every arm claim is a candidate "
            "for every gold fact. Recall numbers are UPPER BOUNDS (interpretation 4)."
        )

    comparison, lost = split_populations(facts)
    head = headline(
        facts,
        arm_data,
        doc_map=doc_map,
        date_band_days=date_band_days,
        min_row_group=min_row_group,
        baseline_arm=baseline_arm,
        treatment_arm=treatment_arm,
    )
    channels = per_channel_recall(facts, arm_data, doc_map=doc_map, date_band_days=date_band_days)
    all_channels = all_facts_per_channel(
        facts, arm_data, doc_map=doc_map, date_band_days=date_band_days
    )
    lost_block = baseline_loss_block(lost, arm_data, doc_map=doc_map, date_band_days=date_band_days)

    # NOT-RUN accounting across BOTH populations: a gold document that no arm ran is a
    # scope statement, not a measurement, and it must be visible in Warnings — the real-run
    # defect was silent precisely because nothing said "this document was never run".
    unrun_docs = sorted(
        {f.doc for f in facts if not any(doc_was_run(a, f.doc, doc_map) for a in arm_data.values())}
    )
    if unrun_docs:
        unrun_facts = [f.fact_id for f in facts if f.doc in set(unrun_docs)]
        warnings.append(
            f"NOT-RUN: {len(unrun_docs)} gold document(s) were not run by any arm "
            f"({', '.join(unrun_docs)}), covering {len(unrun_facts)} gold fact(s). They are "
            "held out of every denominator and are NEVER matched against another document's "
            "claims — no recovery statement is made about them."
        )

    covered = docs_covered_by_arm(facts, arm_data, doc_map)
    regression = regression_vs_baseline(
        facts,
        arm_data,
        baseline_arm,
        treatment_arm,
        doc_map=doc_map,
        date_band_days=date_band_days,
    )
    if regression["n_regressions"]:
        warnings.append(
            f"REGRESSION vs BASELINE: {regression['n_regressions']} target-channel fact(s) "
            f"recovered by `{baseline_arm}` and NOT by `{treatment_arm}` over the "
            f"{regression['n_shared_docs']} document(s) both arms ran "
            f"({regression['by_channel']}). Design §8 condition 3 is 'no regression on the "
            "table + scope facts' — see regression_vs_baseline.rows."
        )
    if len({tuple(v) for v in covered.values()}) > 1:
        warnings.append(
            "ARM-ASYMMETRIC COVERAGE: the arms did not run the same documents "
            + " · ".join(f"docs_covered[{n}]={len(v)}" for n, v in sorted(covered.items()))
            + ". Facts of a document an arm did not run are NOT-RUN for that arm and are held "
            "out of its denominator, so the two arms' cells are computed over different "
            "populations — see runs.docs_covered_names for exactly which."
        )

    header_lines_by_doc = dict(header_lines_by_doc or {})
    all_headers = {h for lines in header_lines_by_doc.values() for h in lines}
    collisions = {n: header_collisions(a.claims, all_headers) for n, a in arm_data.items()}
    sibling = sibling_reattributed_block(arm_data, baseline_arm, treatment_arm)
    offsets = offsets_recovered_block(arm_data, baseline_arm, treatment_arm)
    if offsets["status"] != "MEASURED":
        warnings.append(
            "offsets_recovered is PENDING — the arm-asymmetric ambiguity-drop confounder "
            "(review F4) is UNBOUNDED in this report: a v1-thi recall loss cannot be "
            "separated from mechanical offset-recovery drops."
        )
    taxonomy = {n: gfail_taxonomy(a.gfails) for n, a in arm_data.items()}
    endpoints = endpoint_block(arm_data)
    warnings.extend(endpoints["warnings"])
    variance = {
        n: per_pass_variance(a, facts, doc_map=doc_map, date_band_days=date_band_days)
        for n, a in arm_data.items()
    }
    verdict = suggest_verdict(head, gfails=taxonomy, collisions=collisions, sibling=sibling)

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "tool": "eval/tools/t4_score.py",
        "trust_label": TRUST_LABEL,
        "trust_statement": NO_REAL_CORPUS_SENTENCE,
        "arms": list(arms),
        "gold": {
            "path": str(gold_path),
            "n_facts": len(facts),
            "n_comparison": len(comparison),
            "n_expected_lost": len(lost),
            "by_channel": dict(sorted(Counter(f.channel for f in facts).items())),
        },
        "runs": {
            "paths": [str(p) for p in run_paths],
            "claims_by_arm": {n: len(a.claims) for n, a in arm_data.items()},
            "claims_source": {
                n: sorted({r.claims_source for r in a.runs}) for n, a in arm_data.items()
            },
            "docs_covered": {n: len(v) for n, v in covered.items()},
            "docs_covered_names": covered,
        },
        "headline": head,
        "regression_vs_baseline": regression,
        "per_channel": channels,
        "all_facts_per_channel": all_channels,
        "baseline_loss": lost_block,
        "injection_collision": {
            "by_arm": collisions,
            "sibling_reattributed": sibling,
            "offsets_recovered": offsets,
            "confounder": AMBIGUITY_DROP_CONFOUNDER,
            "note": (
                "BINDING delta 4. The gfail taxonomy alone CANNOT see this collision class: "
                "an injected header line exists in canon at row group 1, so a claim quoting "
                "it grounds (or is sibling-re-attributed) and never becomes a grounding "
                "failure. The byte-match + sibling_reattributed pair IS the measurement; "
                "offsets_recovered bounds the confounder that rides with it."
            ),
        },
        "gfail_taxonomy": taxonomy,
        "endpoints": {**endpoints, "dispatch": sorted(endpoints["dispatch"])},
        "per_pass_variance": variance,
        "verdict": verdict,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------------------
def _cell_str(cell: Mapping) -> str:
    not_run = len(cell.get("not_run_fact_ids") or [])
    suffix = f" [+{not_run} NOT-RUN]" if not_run else ""
    if cell.get("status") != "OK":
        return f"**{cell.get('status')}** (n=0){suffix}"
    return f"{cell['recall']:.3f} ({cell['recovered']}/{cell['denominator']}){suffix}"


def write_report(card: Mapping, out_dir: Path | str) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "t4-scorecard.json"
    json_path.write_text(
        json.dumps(card, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )

    arms = list(card["arms"])
    head = card["headline"]
    lines = [
        "# T4 structured-content extraction A/B — scorecard",
        "",
        f"**TRUST LABEL: `{card['trust_label']}`** — {card['trust_statement']}",
        "",
        f"Generated: {card['generated_at']} · tool: `{card['tool']}` · arms: "
        f"{', '.join(f'`{a}`' for a in arms)}",
        "",
        "## Verdict (SUGGESTED — the orchestrator fills the recommendation slot)",
        "",
        f"- Suggested: **{card['verdict']['verdict']}** ({card['verdict']['label']})",
    ]
    for reason in card["verdict"]["reasons"]:
        lines.append(f"- {reason}")
    lines += [
        "",
        "> Orchestrator recommendation (adopt / don't / measure-more): "
        f"{card['verdict']['recommendation_slot'] or '_TO BE FILLED FROM THE NUMBERS ABOVE_'}",
        "",
        "## Headline — table + scope recall",
        "",
        "| population | " + " | ".join(arms) + " | delta |",
        "|---|" + "---|" * (len(arms) + 1),
        "| overall (target channels) | "
        + " | ".join(_cell_str(head["overall"][a]) for a in arms)
        + f" | {head['overall_delta'] if head['overall_delta'] is None else format(head['overall_delta'], '+.4f')} |",
        f"| row_group >= {head['min_row_group']} (target population) | "
        + " | ".join(_cell_str(head["target_population"][a]) for a in arms)
        + f" | {head['target_delta'] if head['target_delta'] is None else format(head['target_delta'], '+.4f')} |",
        "",
        "## Per-channel recall (comparison population only)",
        "",
        "| channel | " + " | ".join(arms) + " |",
        "|---|" + "---|" * len(arms),
    ]
    for ch in CHANNELS:
        lines.append(
            f"| {ch} | " + " | ".join(_cell_str(card["per_channel"][a][ch]) for a in arms) + " |"
        )
    if card.get("all_facts_per_channel"):
        lines += [
            "",
            "## Per-channel recall over ALL gold facts (expected-lost INCLUDED)",
            "",
            "Population-complete companion to the table above; the comparison table stays the "
            "delta-1 instrument. A channel whose facts are all expected-lost reads PENDING "
            "there and a measurement here.",
            "",
            "| channel | " + " | ".join(arms) + " |",
            "|---|" + "---|" * len(arms),
        ]
        for ch in CHANNELS:
            lines.append(
                f"| {ch} | "
                + " | ".join(_cell_str(card["all_facts_per_channel"][a][ch]) for a in arms)
                + " |"
            )
    lost = card["baseline_loss"]
    lines += [
        "",
        "## Baseline-loss measurements (expected_recoverable_today = false)",
        "",
        lost["note"],
        "",
        f"- facts: {lost['n_facts']} ({lost['n_measured']} measured, "
        f"{lost['n_not_run']} NOT-RUN) · by channel: {lost['by_channel']}",
    ]
    if lost["not_run_fact_ids"]:
        not_run_docs = sorted({r["doc"] for r in lost["rows"] if r["status"] == "NOT-RUN"})
        lines.append(
            f"- NOT-RUN ({len(lost['not_run_fact_ids'])} fact(s) in {', '.join(not_run_docs)}): "
            "no arm ran these documents, so NO recovery statement is made about them — they "
            "are not a measured zero and were never matched against a sibling document."
        )
    if lost["findings"]:
        lines += [f"- FINDING: {f}" for f in lost["findings"]]
    elif lost["n_measured"]:
        lines.append(
            f"- (none of the {lost['n_measured']} measured expected-lost fact(s) was recovered "
            "by any arm — the loss is confirmed)"
        )
    else:
        lines.append(
            "- (NO expected-lost fact was measurable — every one belongs to an unrun "
            "document; the loss is NOT confirmed, it is unmeasured)"
        )
    lines += [
        "",
        "## Injection collision (BINDING delta 4)",
        "",
        card["injection_collision"]["note"],
        "",
        "| arm | quote byte-matches an injected header | contains a header "
        "| sibling_reattributed | offsets_recovered |",
        "|---|---|---|---|---|",
    ]
    sib = card["injection_collision"]["sibling_reattributed"]
    off = card["injection_collision"]["offsets_recovered"]
    for a in arms:
        c = card["injection_collision"]["by_arm"][a]
        lines.append(
            f"| {a} | {c['byte_match'] if c['status'] == 'MEASURED' else c['status']} "
            f"| {c['contains'] if c['status'] == 'MEASURED' else c['status']} "
            f"| {sib['by_arm'].get(a) if sib['status'] == 'MEASURED' else sib['status']} "
            f"| {off['by_arm'].get(a) if off['status'] == 'MEASURED' else off['status']} |"
        )
    lines += [
        "",
        f"offsets_recovered delta: {off['delta']} ({off['status']}; source "
        f"`{off['source_path']}`; max per pass {off['max_per_pass']})",
        "",
        card["injection_collision"]["confounder"],
        "",
        f"sibling_reattributed delta: {sib['delta']} ({sib['status']}; source "
        f"`{sib['source_path']}`)",
        "",
        "## Grounding-failure taxonomy (OI-162 discriminators)",
        "",
        "| arm | fabricated | cross-chunk | canon-defect | total |",
        "|---|---|---|---|---|",
    ]
    for a in arms:
        t = card["gfail_taxonomy"][a]
        b = t["buckets"]
        lines.append(
            f"| {a} | {b['fabricated']} | {b['cross-chunk']} | {b['canon-defect']} | {t['total']} |"
        )
    lines += [
        "",
        "## Per-pass recovered-fact variance (OI-69 honesty)",
        "",
        "| arm | passes | per-pass recovered | min | max | stdev | vote-union |",
        "|---|---|---|---|---|---|---|",
    ]
    for a in arms:
        v = card["per_pass_variance"][a]
        lines.append(
            f"| {a} | {v['n_passes_scored']} | {v['per_pass_recovered']} | {v['min']} "
            f"| {v['max']} | {v['stdev']} | {v['union_recovered']}/{v['denominator']} |"
        )
    lines += [
        "",
        "## Condition 3 — regression vs the baseline, over the SHARED documents",
        "",
        card["regression_vs_baseline"]["note"],
        "",
        f"- shared documents: {card['regression_vs_baseline']['n_shared_docs']} "
        f"({', '.join(card['regression_vs_baseline']['shared_docs']) or 'none'}) · "
        f"shared target facts: {card['regression_vs_baseline']['n_shared_facts']}",
        "- recall on that ONE denominator: "
        + " · ".join(
            f"`{a}` {c['recovered']}/{c['denominator']}"
            for a, c in card["regression_vs_baseline"]["recall_on_shared"].items()
        )
        + f" · delta {card['regression_vs_baseline']['recall_delta_on_shared']}",
        f"- **regressions: {card['regression_vs_baseline']['n_regressions']}** "
        f"{card['regression_vs_baseline']['by_channel'] or ''} — "
        f"condition 3 {'MET' if card['regression_vs_baseline']['condition_met'] else 'NOT MET'} "
        f"({card['regression_vs_baseline']['reading']})",
        "",
        "## Run posture (BINDING delta 3)",
        "",
        f"- endpoint pin check: **{card['endpoints']['status']}** · dispatch: "
        f"{card['endpoints']['dispatch']}",
        "- documents covered per arm: "
        + " · ".join(f"`{a}` {card['runs']['docs_covered'][a]}" for a in arms),
        "",
        "## Warnings",
        "",
    ]
    lines += [f"- ⚠ {w}" for w in card["warnings"]] or ["- (none)"]
    md_path = out / "t4-scorecard.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"json": json_path, "md": md_path}


# ---------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------
def _expand_runs(spec: Sequence[str]) -> list[Path]:
    """Directory → its ``*.jsonl``; a GLOB PATTERN → its matches; anything else → literal.

    The pattern arm is round-1 MAJOR-2. A per-arm runline has to QUOTE its globs — the two D2
    arms live in different directories and the frozen session-59 directory also holds the third
    arm's 21 ``*.v1-thi.jsonl`` — and a quoted glob reaches here unexpanded, where the old code
    opened it as a literal path and died ``FileNotFoundError: …/*.v1.jsonl``.
    """
    paths: list[Path] = []
    for s in spec:
        p = Path(s)
        if p.is_dir():
            paths.extend(sorted(p.glob("*.jsonl")))
        elif any(ch in s for ch in "*?[") and not p.exists():
            paths.extend(sorted(Path(m) for m in glob.glob(s)))
        else:
            paths.append(p)
    if not paths:
        raise T4ScoreError(f"--runs matched no JSONL files: {list(spec)}")
    return paths


def load_header_lines(
    headers_path: Path | str | None, generator_manifest: Path | str | None
) -> dict[str, list[str]]:
    """Interpretation 5 — ``--headers`` first, generator manifest second, else empty.

    The COMMITTED generator manifest (``eval/synthetic-t4/generator-manifest.json``) keys
    its per-document rows under **``files``** — a list whose rows carry ``path`` and
    ``injected_header_lines`` (review F1: a fallback that only understood a top-level
    ``docs`` mapping returned ``{}`` against the real artifact, which would have parked the
    whole delta-4 collision measurement — and therefore the suggested verdict — on PENDING
    forever). ``files`` is read first; the ``docs`` mapping/list shapes stay supported for
    hand-written manifests. Every key is the BASENAME of the row's ``path``, which is what
    the gold's ``doc`` field carries.
    """
    if headers_path:
        raw = _load_json(headers_path)
        if isinstance(raw, Mapping) and isinstance(raw.get("docs"), Mapping):
            raw = raw["docs"]
        if not isinstance(raw, Mapping):
            raise T4ScoreError(f"{headers_path}: expected an object mapping filename → [lines]")
        return {str(k): [str(x) for x in (v or [])] for k, v in raw.items()}
    if generator_manifest:
        raw = _load_json(generator_manifest) or {}
        rows = raw.get("files") if isinstance(raw, Mapping) else None
        if rows is None and isinstance(raw, Mapping):
            rows = raw.get("docs")
        out: dict[str, list[str]] = {}
        if isinstance(rows, Mapping):
            items: Iterable[tuple[str, Any]] = rows.items()
        elif isinstance(rows, list):
            items = [
                (str(d.get("path") or d.get("doc") or d.get("filename") or ""), d)
                for d in rows
                if isinstance(d, Mapping)
            ]
        else:
            items = []
        for name, meta in items:
            if not isinstance(meta, Mapping) or not name:
                continue
            for key in HEADER_MANIFEST_KEYS:
                if meta.get(key):
                    out[Path(str(name)).name] = [str(x) for x in meta[key]]
                    break
        return out
    return {}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__ and __doc__.splitlines()[0])
    ap.add_argument("--gold", default="eval/synthetic-t4/gold/facts.jsonl")
    ap.add_argument(
        "--runs",
        nargs="+",
        required=True,
        help="driver JSONL files, or a directory of them (per doc·arm)",
    )
    ap.add_argument("--arms", nargs=2, default=list(DEFAULT_ARMS), metavar=("BASELINE", "ARM"))
    ap.add_argument("--headers", help="JSON {filename: [injected group-1 header lines]}")
    ap.add_argument("--generator-manifest", help="fallback source for the injected header lines")
    ap.add_argument("--doc-map", help="JSON {doc_id|doc_sha256: gold filename}")
    ap.add_argument("--date-band-days", type=int, default=FALLBACK_DATE_BAND_DAYS)
    ap.add_argument("--min-row-group", type=int, default=DEFAULT_MIN_ROW_GROUP)
    ap.add_argument("--out-dir", default="eval/reports/session-59/t4-comparison")
    args = ap.parse_args(argv)

    try:
        card = score(
            gold_path=args.gold,
            run_paths=_expand_runs(args.runs),
            arms=tuple(args.arms),
            header_lines_by_doc=load_header_lines(args.headers, args.generator_manifest),
            doc_map=_load_json(args.doc_map),
            date_band_days=args.date_band_days,
            min_row_group=args.min_row_group,
        )
    except T4ScoreError as exc:
        print(f"T4 SCORE ERROR: {exc}", file=sys.stderr)
        return 2

    paths = write_report(card, args.out_dir)
    print(f"scorecard: {paths['json']}")
    print(f"           {paths['md']}")
    print(f"trust    : {card['trust_label']}")
    print(f"verdict  : {card['verdict']['verdict']} (SUGGESTED)")
    for w in card["warnings"]:
        print(f"  ⚠ {w}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
