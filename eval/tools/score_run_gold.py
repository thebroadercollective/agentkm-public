#!/usr/bin/env python
"""T-G1 — the run-gold scorer: score a completed run against the W2 machine gold.

Plan: ``docs/plans/session-16/2026-07-28-run-corpus-machine-gold-plan.md`` §2.1/§2.3, task
**T-G1** (gap G-h) + **Amendment A1** §5 (the ``extractor-inert (OI-20)`` bounds slice and the
pole-tracing rule).

**READ-ONLY by construction, three times over** — the engine is built with
``-c default_transaction_read_only=on``, every connection re-``SET``s it, and the connection
carries SQLAlchemy's ``postgresql_readonly`` execution option. This tool never writes to the
database, never touches the model plane, and never mutates the gold.

What it scores
--------------

============================  ==========================================================
gate                          measurement
============================  ==========================================================
``G1`` extraction recall      planted-fact recall, reported BOTH per-fact (the plan's
                              §2.1 denominator) and per-(fact, document), per
                              ``source_type × language`` stratum, split by language, with
                              a cross-language-fact slice.  Missing documents are split
                              into ``not_in_db`` vs ``ingested_zero_claims`` — different
                              failure classes (a quarantined document lands in the second).
                              A1's ``min``/``max`` envelope scores as its OWN metric, never
                              in headline ``value_norm`` accuracy.
``G2`` extraction precision   over W2 claims only (closed world), with the §2.1.1(b)
                              **sterility carve-out**: planted facts are matched FIRST, and
                              only the residue is carved — a claim on a ``declared``-mode
                              template is carved iff its quote is grounded in that
                              template's facts-removed **scaffold rendering**
                              (``gold/sterility/*.txt``).  The enumerated
                              ``expected_scaffold_claims`` list is kept as a CROSS-CHECK
                              (under-enumeration detector), not as the carve mechanism.
``G3`` contradiction gold     every gold pair classified
                              ``realized`` / ``gate-dark`` / ``engine-miss`` (+ the
                              negatives' ``true-negative`` / ``false-positive`` /
                              ``vacuous``).  Recall is reported **three ways**: overall,
                              over gate-lit pairs only (the engine's true recall), and
                              gate-dark as its own line item — the T-G1 mandate.
``G4`` extractor-inert slice  Amendment A1: ``bounds_anomaly`` pairs are pulled OUT of the
                              G3 headline into their own ``extractor-inert (OI-20)`` slice,
                              **expected-dark** (zero is NOT a defect — OI-44/OI-20), with
                              a ttype histogram of ALL tensions minted on planted bounds
                              pairs.  Any ``hard`` mint is an **ALARM** line.
``G5`` scope discrimination   the ``scope_trap`` anomalies: ``none`` must mint nothing,
                              ``scope_mismatch`` must mint exactly ``scope_mismatch``.
``G6`` split-over-merge       homonym + alias-variant anomalies: declared-distinct
                              entities must not share a live ``entity_id`` (invariant 4).
``G7`` near-dupe              the ``gold/neardupe/pairs.jsonl`` requirements, all three:
                              (i) 2 documents ingested, (ii) the shared facts
                              **corroborate** — no cross-member tension on a shared fact's
                              claims, (iii) the single planted divergence mints exactly one
                              cross-member tension **of the declared ``expected_tension``**,
                              not merely one of any type.
``G8`` cross-lingual          §2.3's three stages, each reported separately with its
                              precondition.  Stage (a) runs the resolver's OWN translit
                              blocking arm (``blocking._cross_script_arm``) — pure trgm SQL,
                              read-only, no model plane; the ANN arm needs the embed
                              endpoint and is opt-in (``--with-ann-arm``).  Stage (b) is
                              scored on **presence**, never on ``review_items.ref.score``
                              (OI-110).
============================  ==========================================================

Report sections (counts + example rows, not gates)

* **OI-156** — the two detection queries for the recurring-event false-merge class the trgm
  scan is structurally blind to: (1) the ``(entity, date-attribute)`` cross-document
  dissonance query **with the event-type gate** (tested live 5/5 TP, 0 FP; **dropping the
  gate collapses precision to 33% — it is not optional**), and (2) the supplementary
  ANN-boilerplate scan (minority-share × max-surface-similarity).
* **OI-158** — the normalized-duplicate designator-split query (near-surface class only;
  the exact-duplicate class is OI-90's and is reported alongside).
* **OI-149** — the entity-surface census, with the **≥5-surface tail** called out: the
  hard-id fix is measured against that tail, never against total surface collapse.
* **OI-26** — every page count comes from ``km.page_revisions``, never ``km.pages``
  (a ``pages`` row with no revision is an unpublished page).

Two rules the report structure itself enforces
----------------------------------------------

* **D-12 — synthetic and real are NEVER pooled.**  Every corpus-level metric is emitted
  under ``arms.synthetic`` / ``arms.real``; there is no combined key and the scorer refuses
  to produce one.  W2 recall is an *upper bound* on real recall, not an estimate of it.
* **Pole tracing uses any claim in the pole's cluster**, not only the stored primaries
  (``tensions.pole_claims`` holds primaries only) — Amendment A1 §5.

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    python eval/tools/score_run_gold.py \
        --worldspec eval/synthetic-run/worldspec-w2.json \
        --gold-dir  eval/synthetic-run/gold \
        --out-dir   eval/reports/session-20/tg1
"""

# OI-487 EXACT-KEY (session 108): values_match / claim_matches_fact require the extractor's entity/attribute surface to be in the
# worldspec name set and text values to be equal after normalisation (eval E14). The run gold G1-G8
# readings rest on it; spot-re-read before citing them again.
# Register: eval/OI487-EXACT-KEY-REGISTER.txt row(s) E14a. OI-487 EXACT-KEY end

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

__all__ = [
    "EVENT_ENTITY_TYPES",
    "FactView",
    "GoldBundle",
    "PairOutcome",
    "classify_ann_boilerplate",
    "classify_date_dissonance",
    "check_gold_suite_hashes",
    "classify_gold_pair",
    "claim_matches_fact",
    "designator_groups",
    "designator_key",
    "gold_integrity_stops",
    "load_gold",
    "norm_text",
    "pool_guard",
    "score_extraction_precision",
    "score_extraction_recall",
    "summarize_pair_outcomes",
    "surface_tail_census",
    "values_match",
]

TOOL_VERSION = "1.1.0"

# The date band the engine would use for date values (``contradiction.date_band_days``).
# Read from the live config at run time; this is the documented fallback only.
FALLBACK_DATE_BAND_DAYS = 30
# ``compare._DEFAULT_QUANTITY_TOLERANCE`` — the band the engine falls back to when the
# extractor emitted none.  §2.1.1(c) asserts the worldspec's per-attribute tolerance equals
# this at generation time, so the gold's tolerance is the engine's tolerance.
FALLBACK_QUANTITY_TOLERANCE: dict[str, float] = {"rel": 0.05}


# ---------------------------------------------------------------------------
# D-A2 (sterilize-wave brief Rev 2) — the sterile-leak budget.
#
#     void iff sterile_leak_claims > max(K, x · synthetic_precision_denominator)
#
# INTERIM defaults, pending the D-E in-context exposure measurement and owner ratification in
# the run sheet.  K protects a tiny denominator from a single leak voiding everything; x is
# the scale-proportional floor.  The budget is the LARGER of the two — "either exceeded"
# would make K the entire mechanism at any realistic denominator.
# ---------------------------------------------------------------------------
STERILE_LEAK_BUDGET_CLAIMS = 12
STERILE_LEAK_BUDGET_FRAC = 0.015

# M-7 carve guard: a quote shorter than this carves only as an exact full-sentence anchor.
# 29 of 484 census quotes are <= 20 chars and the shortest are chat acknowledgements
# ("ack", "понял", "logged") — strings that ground in almost any rendering.
CARVE_MIN_QUOTE_CHARS = 20

# ---------------------------------------------------------------------------
# Known, filed gold defects that depress a gate metric by a KNOWN amount.
#
# A labelled −1 costs a line in the report; an unlabelled −1 costs a session re-discovering a
# filed defect.  Each entry names the fact it makes unrecallable and why, and the scorer
# reports both the raw and the adjusted number — never the adjusted one alone.
# ---------------------------------------------------------------------------
# The registry is EMPTY since the session-58 leg-1 re-validation: the one entry it ever
# held (OI-163/ext-0988, fact f-f3-073, "permanently unrecallable" RU-inflection miss) was
# REFUTED by the run data (the scorer itself reported observed_recovered=true → stale) and
# the underlying gold surfaces were repaired in the same pass, so per the contract above
# ("if 'stale' is non-empty the defect was fixed and the adjustment must be retired") the
# entry is retired. The machinery stays: a future filed gold defect gets a new entry here.
KNOWN_ADJUSTMENTS: tuple[dict, ...] = ()


# ---------------------------------------------------------------------------
# OI-156: the event-class gate.
#
# The gate is the whole measurement.  The (entity, date-attribute) cross-document dissonance
# query scores 5/5 TP, 0 FP *with* this gate; dropping it collapses precision to 33%
# (docs/plans/session-19/2026-08-01-pre-reset-measurements.md §2).  Widen only with a census.
# ---------------------------------------------------------------------------
EVENT_ENTITY_TYPES: tuple[str, ...] = (
    "event",
    "event_type",
    "historical_event",
    "political_event",
    "military_event",
    "adverse_event",
    "championship",
    "competition",
    "conference",
    "race",
    "season",
    "series",
    "tournament",
    "award",
)

# ---------------------------------------------------------------------------
# SQL — every query is a module constant so the row-classification logic above it can be
# unit-tested DB-free.  None of these writes; several are deliberately un-``LIMIT``ed
# because the classification (not the database) decides what is interesting.
# ---------------------------------------------------------------------------

SQL_DOCUMENTS = """
    SELECT d.doc_id::text          AS doc_id,
           d.sha256                AS sha256,
           d.filename              AS filename,
           d.source_type::text     AS source_type,
           d.language              AS language,
           d.status::text          AS status,
           d.quarantine_code       AS quarantine_code,
           d.page_count            AS page_count
    FROM km.documents d
"""

SQL_CLAIMS_FOR_DOCS = """
    SELECT c.claim_id, c.doc_id::text AS doc_id, c.entity_id::text AS entity_id,
           c.entity_surface, c.attribute_surface, c.value_type, c.value_raw, c.value_norm,
           c.modality::text AS modality, c.polarity, c.quote, c.language,
           c.source_type::text AS source_type, c.advisory, c.advisory_reason,
           c.cluster_id::text AS cluster_id, c.superseded_by
    FROM km.claims c
    WHERE c.doc_id = ANY(CAST(:doc_ids AS uuid[]))
"""

SQL_CLAIM_CENSUS = """
    SELECT c.source_type::text AS source_type, c.language, c.advisory,
           count(*) AS claims, count(DISTINCT c.doc_id) AS docs
    FROM km.claims c
    GROUP BY 1, 2, 3
"""

SQL_TENSIONS = """
    SELECT t.tension_id::text AS tension_id, t.ttype::text AS ttype, t.status::text AS status,
           t.dismissed_spurious, t.entity_ids::text[] AS entity_ids, t.pole_claims,
           t.dedupe_key, t.impact
    FROM km.tensions t
"""

SQL_STRATA_GATES = """
    SELECT source_type, language, stage, metric, measured, threshold, passing, eval_run_id
    FROM km.strata_gates
"""

SQL_ENTITY_SURFACES = """
    SELECT e.entity_id::text AS entity_id, e.canonical_name, e.entity_type,
           e.status::text AS status, (e.identifiers ? 'part_no') AS has_part_no,
           c.entity_surface, count(*) AS claims
    FROM km.claims c
    JOIN km.entities e ON e.entity_id = c.entity_id
    GROUP BY 1, 2, 3, 4, 5, 6
"""

SQL_ENTITIES_ACTIVE = """
    SELECT e.entity_id::text AS entity_id, e.canonical_name, e.entity_type,
           e.status::text AS status, e.claim_count
    FROM km.entities e
    WHERE e.status = 'active'
"""

SQL_ENTITY_ALIASES = """
    SELECT entity_id::text AS entity_id, alias, language
    FROM km.entity_aliases
"""

SQL_REVIEW_ENTITY_MERGE = """
    SELECT item_id::text AS item_id, status, ref
    FROM km.review_items
    WHERE kind = 'entity_merge'
"""

# OI-26: pages are counted from page_revisions.  A km.pages row with no revision is an
# UNPUBLISHED page and must never be counted as one.
SQL_PAGE_CENSUS = """
    SELECT p.kind,
           count(DISTINCT p.page_id)  AS pages_rows,
           count(DISTINCT pr.page_id) AS pages_with_revisions,
           count(pr.*)                AS revisions
    FROM km.pages p
    LEFT JOIN km.page_revisions pr ON pr.page_id = p.page_id
    GROUP BY 1
"""

# OI-156 query 1 — (entity, date-attribute) cross-document dissonance, EVENT-TYPE GATED.
# Year extraction happens in Python (``classify_date_dissonance``) because value_norm for
# dates is heterogeneous in the live store ({"year": 1988} / {"si","mag","unit":"year"} /
# a bare ISO string / nothing at all), and because the grouping rule is what must be tested.
SQL_OI156_DATE_CLAIMS = """
    SELECT c.claim_id, c.entity_id::text AS entity_id, e.canonical_name, e.entity_type,
           e.status::text AS entity_status, c.doc_id::text AS doc_id, d.filename,
           c.attribute_surface, c.value_raw, c.value_norm
    FROM km.claims c
    JOIN km.entities e ON e.entity_id = c.entity_id
    JOIN km.documents d ON d.doc_id = c.doc_id
    WHERE c.value_type = 'date'
      AND e.status <> 'merged'
      AND lower(e.entity_type) = ANY(:event_types)
"""

# OI-156 query 2 — the supplementary ANN-boilerplate scan.  Similarity comes from pg_trgm
# (the same operator the resolver's blocking arm uses); the thresholds are applied in Python.
SQL_OI156_ANN_BOILERPLATE = """
    WITH s AS (
        SELECT c.entity_id, c.entity_surface AS surf, count(*) AS n
        FROM km.claims c
        JOIN km.entities e ON e.entity_id = c.entity_id AND e.status <> 'merged'
        GROUP BY 1, 2
    ),
    m AS (
        SELECT entity_id, count(*) AS n_surfaces, sum(n) AS total_claims, min(n) AS minority_claims
        FROM s GROUP BY 1 HAVING count(*) > 1
    ),
    p AS (
        SELECT a.entity_id, max(similarity(a.surf, b.surf)) AS max_similarity
        FROM s a JOIN s b ON a.entity_id = b.entity_id AND a.surf < b.surf
        GROUP BY 1
    )
    SELECT e.entity_id::text AS entity_id, e.canonical_name, e.entity_type,
           e.status::text AS status, m.n_surfaces, m.total_claims, m.minority_claims,
           p.max_similarity
    FROM m
    JOIN p USING (entity_id)
    JOIN km.entities e USING (entity_id)
"""

# OI-158 — normalized-duplicate designator split.  Grouping/classification is in Python
# (``designator_groups``) so the rule is testable; SQL supplies the rows AND the normalized
# key, byte-identical to the session-19 measurement's
# ``lower(regexp_replace(canonical_name,'[^[:alnum:]]+','','g'))`` — verified to reproduce
# 106 groups / 220 entities / 1,913 claims on the smoke DB.  ``designator_key()`` is the
# Python mirror used when a caller supplies no key (and by the unit tests); PostgreSQL's
# ``[[:alnum:]]`` under a UTF-8 locale and Python's ``casefold``/NFKC disagree on a handful
# of exotic characters, so the SQL key is the authority for the reported numbers.
SQL_OI158_ACTIVE_ENTITIES = """
    SELECT e.entity_id::text AS entity_id, e.canonical_name, e.entity_type,
           lower(regexp_replace(e.canonical_name, '[^[:alnum:]]+', '', 'g')) AS normalized_key,
           count(c.claim_id) AS claims
    FROM km.entities e
    LEFT JOIN km.claims c ON c.entity_id = e.entity_id
    WHERE e.status = 'active'
    GROUP BY 1, 2, 3, 4
"""


# ---------------------------------------------------------------------------
# text normalization
# ---------------------------------------------------------------------------
_WS_RE = re.compile(r"\s+")
_NON_ALNUM_RE = re.compile(r"[^0-9a-zA-Zа-яёА-ЯЁ]+")


def norm_text(value: Any) -> str:
    """NFKC + casefold + whitespace-collapse.  The comparison key for surfaces."""
    if value is None:
        return ""
    s = unicodedata.normalize("NFKC", str(value)).replace("­", "")
    return _WS_RE.sub(" ", s).strip().casefold()


def designator_key(value: Any) -> str:
    """OI-158's key: casefold, then strip every non-alphanumeric character.

    Byte-mirror of the SQL the session-19 measurement used
    (``lower(regexp_replace(canonical_name,'[^[:alnum:]]+','','g'))``), verified to
    reproduce 106 groups / 220 entities / 1,913 claims on the smoke DB.
    """
    return _NON_ALNUM_RE.sub("", norm_text(value))


# ---------------------------------------------------------------------------
# value comparison (the gold's tolerance IS the engine's tolerance — §2.1.1(c))
# ---------------------------------------------------------------------------
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_YEAR_RE = re.compile(r"(1[5-9]\d{2}|2[01]\d{2})")


def _as_float(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _magnitudes(norm: Any) -> tuple[float | None, float | None, str]:
    """(mag, si, unit) out of a value_norm payload, tolerating scalars and junk."""
    if isinstance(norm, dict):
        return _as_float(norm.get("mag")), _as_float(norm.get("si")), norm_text(norm.get("unit"))
    return _as_float(norm), None, ""


def _as_iso_date(value: Any) -> date | None:
    if isinstance(value, dict):
        for key in ("iso", "date", "value"):
            got = _as_iso_date(value.get(key))
            if got is not None:
                return got
        year = value.get("year")
        if isinstance(year, int) and 1500 <= year <= 2999:
            return date(year, 1, 1)
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _ISO_DATE_RE.match(value.strip()):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def extract_year(*candidates: Any) -> int | None:
    """First 4-digit year found across value_norm/value_raw candidates (OI-156 query 1).

    ``value_type='date'`` has **seven** live ``value_norm`` shapes, censused read-only on the
    smoke DB (4,818 date claims): bare JSON string 4,187 · ``{mag,si,unit:'year'}`` 220 ·
    ``{year}`` 162 · NULL 119 · ``{iso}`` 113 · **range 14** · ``{date}`` 3.  The 14 "other"
    rows are all **intervals** — ``{start,end}`` ISO pairs (``"vom 12. März 2000 bis zum 22.
    Oktober 2000"``) or ``{start_year,end_year}`` (``"1997–2005"``).  For a *when did this
    happen* probe an interval is represented by its START, which is why ``start``/
    ``start_year`` are walked before ``end``/``end_year`` — falling through to a regex over
    ``value_raw`` would pick whichever year the prose happened to put first.
    NULL rows fall through to ``value_raw``, and a row with no parseable year is dropped
    rather than defaulted.
    """
    for cand in candidates:
        if isinstance(cand, dict):
            for key in (
                "iso",
                "date",
                "year",
                "value",
                "start",
                "start_year",
                "end",
                "end_year",
                "mag",
                "si",
            ):
                if key in cand:
                    got = extract_year(cand[key])
                    if got is not None:
                        return got
            continue
        if isinstance(cand, int | float) and not isinstance(cand, bool):
            ival = int(cand)
            if 1500 <= ival <= 2999:
                return ival
            continue
        if cand is None:
            continue
        m = _YEAR_RE.search(str(cand))
        if m:
            return int(m.group(1))
    return None


def values_match(
    value_type: str,
    gold_norm: Any,
    claim_norm: Any,
    tolerance: dict | None,
    *,
    gold_raw: str | None = None,
    claim_raw: str | None = None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
) -> bool:
    """Does a live claim's value agree with a planted fact's, inside the declared band?

    Mirrors ``worldspec.values_within_tolerance`` (which §2.1.1(c) asserts equals the
    engine's band), with two live-data concessions:

    * quantities compare ``mag`` when the unit labels agree, and fall back to ``si`` when
      they do not — the stored ``si`` is 25.6% wrong in RU (OI-157), so it is the *second*
      choice, never the first;
    * a normalized ``value_raw`` equality is accepted as a last resort **only when no
      structured comparison was possible at all** — a recovered fact whose ``value_norm``
      the extractor dropped is still a recovered fact, but a value that was compared and
      DISAGREED must never be rescued by a matching raw string.
    """
    tol = dict(tolerance or {})
    raw_fallback = norm_text(gold_raw) != "" and norm_text(gold_raw) == norm_text(claim_raw)
    if value_type == "quantity":
        gmag, gsi, gunit = _magnitudes(gold_norm)
        cmag, csi, cunit = _magnitudes(claim_norm)
        pairs: list[tuple[float, float]] = []
        if gmag is not None and cmag is not None and (gunit == cunit or not gunit or not cunit):
            pairs.append((gmag, cmag))
        if gsi is not None and csi is not None:
            pairs.append((gsi, csi))
        for a, b in pairs:
            if "rel" in tol:
                if abs(a - b) <= float(tol["rel"]) * max(abs(a), abs(b)):
                    return True
            elif "abs" in tol:
                if abs(a - b) <= float(tol["abs"]):
                    return True
            elif a == b:
                return True
        return False if pairs else raw_fallback
    if value_type == "date":
        ga, cb = _as_iso_date(gold_norm), _as_iso_date(claim_norm)
        if ga is not None and cb is not None:
            band = int(tol.get("days", date_band_days))
            return abs((ga - cb).days) <= band
        gy, cy = extract_year(gold_norm, gold_raw), extract_year(claim_norm, claim_raw)
        if gy is not None and cy is not None:
            return gy == cy
        return raw_fallback
    if gold_norm is not None and claim_norm is not None:
        return gold_norm == claim_norm or raw_fallback
    return raw_fallback


# ---------------------------------------------------------------------------
# gold model
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FactView:
    """One planted fact, flattened to everything a live claim must match."""

    fact_id: str
    doc: str
    entity_names: frozenset[str]
    attribute_names: frozenset[str]
    value_type: str
    value_norm: Any
    value_raw: str
    modality: str
    polarity: str
    tolerance: dict
    language: str
    source_type: str
    cross_language: bool = False


def claim_matches_fact(claim: dict, fact: FactView, *, date_band_days: int) -> bool:
    """The §2.1 recall predicate.

    ``(entity ↦ the fact's entity or one of its aliases) ∧ (attribute) ∧ (value_norm within
    the declared tolerance) ∧ polarity ∧ modality``.  ``source_confidence`` is deliberately
    NOT compared — hedged renders flip it (§2.1 known limits).
    """
    if norm_text(claim.get("entity_surface")) not in fact.entity_names:
        return False
    if norm_text(claim.get("attribute_surface")) not in fact.attribute_names:
        return False
    if norm_text(claim.get("modality")) != norm_text(fact.modality):
        return False
    if norm_text(claim.get("polarity")) != norm_text(fact.polarity):
        return False
    return values_match(
        fact.value_type,
        fact.value_norm,
        claim.get("value_norm"),
        fact.tolerance,
        gold_raw=fact.value_raw,
        claim_raw=claim.get("value_raw"),
        date_band_days=date_band_days,
    )


@dataclass
class GoldBundle:
    """Everything read off disk: the worldspec, the emitted gold suites, the sha256 map."""

    worldspec: dict = field(default_factory=dict)
    facts: list[FactView] = field(default_factory=list)
    anomalies: list[dict] = field(default_factory=list)
    pairs: list[dict] = field(default_factory=list)
    neardupe: list[dict] = field(default_factory=list)
    sterility: dict[str, dict] = field(default_factory=dict)
    scaffold_text: dict[str, str] = field(default_factory=dict)
    scaffold_units: dict[str, frozenset[str]] = field(default_factory=dict)
    sha256_by_path: dict[str, str] = field(default_factory=dict)
    sha_to_path: dict[str, str] = field(default_factory=dict)
    doc_meta: dict[str, dict] = field(default_factory=dict)
    entities: dict[str, dict] = field(default_factory=dict)
    attributes: dict[str, dict] = field(default_factory=dict)
    trust: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    worldspec_docs_without_sha: list[str] = field(default_factory=list)
    #: OI-177 — one row per consumed gold suite: declared vs recomputed ``content_hash``.
    gold_suite_integrity: list[dict] = field(default_factory=list)

    def facts_by_id(self) -> dict[str, list[FactView]]:
        out: dict[str, list[FactView]] = collections.defaultdict(list)
        for f in self.facts:
            out[f.fact_id].append(f)
        return out


def _entity_names(entity: dict) -> frozenset[str]:
    names = {norm_text(entity.get("canonical_name"))}
    for alias in entity.get("aliases") or []:
        names.add(norm_text(alias.get("alias") if isinstance(alias, dict) else alias))
    for ident in (entity.get("identifiers") or {}).values():
        names.add(norm_text(ident))
    names.discard("")
    return frozenset(names)


def _attribute_names(attr: dict) -> frozenset[str]:
    names = {norm_text(attr.get("name"))}
    for surface in (attr.get("surface") or {}).values():
        names.add(norm_text(surface))
    names.discard("")
    return frozenset(names)


#: The gold suites :func:`load_gold` actually READS off disk. OI-177 pins each of them to
#: its manifest's declared ``content_hash``; anything not consumed is not checked, because a
#: hash on a file this tool never opens would be theatre.
GOLD_SUITES_CONSUMED = ("contradiction", "neardupe", "sterility")

#: The data file(s) ``load_gold`` reads from each consumed suite. Their presence is what
#: makes a missing manifest a STOP rather than a shrug: gold that exists but carries no pin
#: is precisely the "delete the manifest and the gate opens" hole (Fable F1).
#: ``sterility`` maps to ``()`` on purpose — its ``manifest.json`` IS its data file, and
#: ``load_gold`` already degrades explicitly ("no carve-out applied") when it is absent.
GOLD_SUITE_DATA_FILES: dict[str, tuple[str, ...]] = {
    "contradiction": ("pairs.jsonl",),
    "neardupe": ("pairs.jsonl",),
    "sterility": (),
}

#: Statuses that must ABORT the score. Both are "this number cannot be tied to a gold
#: revision"; they differ only in whether the pin moved or was never there.
GOLD_INTEGRITY_STOP_STATUSES = ("mismatch", "unpinned")


def check_gold_suite_hashes(gold_dir: Path) -> list[dict]:
    """OI-177 — recompute every consumed suite's content hash and compare to its manifest.

    ``score_ocr_differential`` has done this since T-G2 (``load_suite:392`` recomputes,
    ``:399`` warns): a score that is not tied to a pinned gold revision is not a
    measurement, because the gold can be edited between the run and the score and nothing
    in the report would show it. This scorer consumed three suites and checked none.

    The rule is ``km.evalx.goldset.compute_content_hash`` — the same normative function the
    generator wrote the manifests with, imported rather than reimplemented so the two can
    never drift.

    Five statuses, TWO of which are failures:

    ``ok``          declared == recomputed.
    ``mismatch``    declared != recomputed — the gold moved. Callers FAIL on this.
    ``unpinned``    the suite's DATA exists but its pin does not: no ``manifest.json``
                    beside a present data file, or a ``manifest.json`` that cannot be read
                    or parsed. Callers FAIL on this too. A gate that only checks hashes it
                    can find fails OPEN — edit ``pairs.jsonl``, delete the manifest, and a
                    warn-and-proceed gate publishes the score as if it were pinned. A
                    corrupt manifest is a stop regardless of data presence: a pin nobody
                    can read is not a pin.
    ``undeclared``  the manifest parses but carries no ``content_hash`` key at all. This is
                    today's ``sterility`` tree (a template registry with no ``*.jsonl`` data
                    files, OI-174): a known, recorded gap, so it WARNS and the score
                    proceeds. Turning it into a failure would make the scorer unrunnable on
                    the gold the run was actually scored against.
    ``missing``     neither pin nor data — the suite is wholly absent, and ``load_gold``
                    already warns explicitly about the file it could not read.
    """
    from km.evalx.goldset import compute_content_hash

    gold_dir = Path(gold_dir)
    rows: list[dict] = []
    for suite in GOLD_SUITES_CONSUMED:
        suite_dir = gold_dir / suite
        manifest_path = suite_dir / "manifest.json"
        data_present = any(
            (suite_dir / name).is_file() for name in GOLD_SUITE_DATA_FILES.get(suite, ())
        )
        row: dict = {
            "suite": suite,
            "suite_dir": str(suite_dir),
            "content_hash_declared": None,
            "content_hash_recomputed": None,
            "content_hash_match": None,
            "data_present": data_present,
            "status": "missing",
            "warning": None,
        }
        if not manifest_path.is_file():
            if data_present:
                row["status"] = "unpinned"
                row["warning"] = (
                    f"UNPINNED GOLD in suite {suite!r}: its data file(s) are present but "
                    f"there is no manifest.json at {manifest_path}, so there is nothing to "
                    "check the content against. Deleting a pin must not be a way to pass a "
                    "hash gate."
                )
            else:
                row["warning"] = (
                    f"gold suite {suite!r} is absent (no manifest.json and no data file at "
                    f"{suite_dir}) — load_gold degrades explicitly for it"
                )
            rows.append(row)
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            row["status"] = "unpinned"
            row["warning"] = (
                f"UNPINNED GOLD in suite {suite!r}: manifest.json at {manifest_path} cannot "
                f"be read or parsed ({exc}). A pin nobody can read is not a pin."
            )
            rows.append(row)
            continue
        declared = manifest.get("content_hash") or None
        recomputed = compute_content_hash(suite_dir)
        row["content_hash_declared"] = declared
        row["content_hash_recomputed"] = recomputed
        if declared is None:
            row["status"] = "undeclared"
            row["warning"] = (
                f"gold suite {suite!r} declares NO content_hash (OI-174): its manifest is a "
                "template registry, not a *.jsonl suite, so there is nothing to pin against. "
                "The recomputed value is published for the record; this is a known gap, not "
                "a drift."
            )
        elif declared == recomputed:
            row["status"] = "ok"
            row["content_hash_match"] = True
        else:
            row["status"] = "mismatch"
            row["content_hash_match"] = False
            row["warning"] = (
                f"GOLD DRIFT in suite {suite!r}: recomputed content hash {recomputed[:16]}… "
                f"!= manifest.content_hash {declared[:16]}… — this score is NOT tied to a "
                "pinned gold revision."
            )
        rows.append(row)
    return rows


def gold_integrity_stops(rows: list[dict]) -> list[dict]:
    """The subset of :func:`check_gold_suite_hashes` rows that must ABORT the score.

    Both stop statuses say the same thing — no number in the report can be tied to a gold
    revision — so both must stop, or the gate fails open the moment a pin goes missing.
    """
    return [r for r in rows if r.get("status") in GOLD_INTEGRITY_STOP_STATUSES]


def gold_hash_mismatches(rows: list[dict]) -> list[dict]:
    """Only the DRIFT rows (declared != recomputed). Narrower than
    :func:`gold_integrity_stops`, which is what callers must gate on."""
    return [r for r in rows if r.get("status") == "mismatch"]


def load_gold(
    worldspec_path: Path,
    gold_dir: Path,
    manifest_path: Path | None = None,
    fragment_paths: list[Path] | None = None,
) -> GoldBundle:
    """Read the worldspec + the emitted gold suites + the generator's sha256 manifest.

    ``fragment_paths`` accepts T-M1's per-bucket manifest fragments (``manifest-fragments/
    *.json``), which carry a ``worldspec_doc_path`` back-reference: today's 52 worldspec
    documents that are absent from ``manifest-generated.json`` are exactly D3's 22 binaries
    and D5's 30 scans, and the fragments close the join.  Until T-M1 merges them into the
    corpus manifest, a document present here but not in the run's intake manifest is a
    *join* gap, not an ingest failure — the loader says which.
    """
    bundle = GoldBundle()
    ws = json.loads(worldspec_path.read_text(encoding="utf-8"))
    bundle.worldspec = ws
    bundle.entities = {e["id"]: e for e in ws.get("entities", [])}
    bundle.attributes = {a["name"]: a for a in ws.get("attributes", [])}
    bundle.doc_meta = {d["path"]: d for d in ws.get("documents", [])}
    bundle.anomalies = list(ws.get("anomalies", []))

    # OI-177 — pin the consumed suites to their manifests BEFORE reading a single item.
    bundle.gold_suite_integrity = check_gold_suite_hashes(gold_dir)
    for row in bundle.gold_suite_integrity:
        if row.get("warning"):
            bundle.warnings.append(row["warning"])

    xlang_facts: set[str] = set()
    for anomaly in bundle.anomalies:
        if anomaly.get("cross_language"):
            xlang_facts.update(anomaly.get("fact_ids") or [])

    for fact in ws.get("facts", []):
        entity = bundle.entities.get(fact.get("entity"), {})
        attr = bundle.attributes.get(fact.get("attribute"), {})
        names = _entity_names(entity)
        attr_names = _attribute_names(attr)
        for doc in fact.get("docs") or []:
            meta = bundle.doc_meta.get(doc, {})
            bundle.facts.append(
                FactView(
                    fact_id=fact["id"],
                    doc=doc,
                    entity_names=names,
                    attribute_names=attr_names,
                    value_type=attr.get("value_type") or "text",
                    value_norm=fact.get("value_norm"),
                    value_raw=fact.get("value_raw") or "",
                    modality=fact.get("modality") or "assert",
                    polarity=fact.get("polarity") or "affirms",
                    tolerance=attr.get("tolerance") or {},
                    language=fact.get("language") or meta.get("language") or "und",
                    source_type=meta.get("source_type") or "other",
                    cross_language=fact["id"] in xlang_facts,
                )
            )

    pairs_path = gold_dir / "contradiction" / "pairs.jsonl"
    if pairs_path.exists():
        bundle.pairs = [
            json.loads(line)
            for line in pairs_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    else:
        bundle.warnings.append(f"contradiction gold missing: {pairs_path}")

    neardupe_path = gold_dir / "neardupe" / "pairs.jsonl"
    if neardupe_path.exists():
        bundle.neardupe = [
            json.loads(line)
            for line in neardupe_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    else:
        bundle.warnings.append(
            f"near-dupe gold missing: {neardupe_path} — G7 falls back to the worldspec anomaly "
            "registry, which cannot check corroboration or the divergence ttype"
        )

    sterility_path = gold_dir / "sterility" / "manifest.json"
    if sterility_path.exists():
        payload = json.loads(sterility_path.read_text(encoding="utf-8"))
        bundle.sterility = {t["doc"]: t for t in payload.get("templates", [])}
        for doc, template in bundle.sterility.items():
            rendering = template.get("rendering")
            if not rendering:
                continue
            path = sterility_path.parent / rendering
            if path.exists():
                raw = path.read_text(encoding="utf-8")
                bundle.scaffold_text[doc] = norm_text(raw)
                # sentence units come from the RAW text: norm_text collapses the newlines
                # that make chat lines and headings their own anchors (M-7).
                bundle.scaffold_units[doc] = scaffold_sentences(raw)
            else:
                bundle.warnings.append(
                    f"sterility rendering missing for {doc}: {path} (that template cannot carve)"
                )
    else:
        bundle.warnings.append(
            f"sterility manifest missing: {sterility_path} (no carve-out applied)"
        )

    trust_path = gold_dir / "trust.json"
    if trust_path.exists():
        bundle.trust = json.loads(trust_path.read_text(encoding="utf-8"))
    else:
        bundle.warnings.append(f"trust ledger missing: {trust_path}")

    manifest_path = manifest_path or worldspec_path.parent / "manifest-generated.json"
    if manifest_path.exists():
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        for d in payload.get("documents", []):
            bundle.sha256_by_path.setdefault(d["path"], d["sha256"])
            bundle.sha_to_path[d["sha256"]] = d["path"]
    else:
        bundle.warnings.append(f"generated manifest missing: {manifest_path} (no W2 sha256 join)")

    for fragment in sorted(fragment_paths or []):
        try:
            payload = json.loads(Path(fragment).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            bundle.warnings.append(f"manifest fragment unreadable: {fragment} ({exc})")
            continue
        rows = payload if isinstance(payload, list) else payload.get("documents", [])
        for row in rows:
            path = row.get("worldspec_doc_path") or row.get("path")
            sha = row.get("sha256")
            if not path or not sha:
                continue
            if bundle.sha_to_path.get(sha, path) != path:
                bundle.warnings.append(
                    f"sha256 {sha[:12]}… maps to both {bundle.sha_to_path[sha]} and {path} "
                    f"(fragment {fragment}); keeping the latter — T-M1's dedupe is the real gate"
                )
            bundle.sha256_by_path.setdefault(path, sha)
            bundle.sha_to_path[sha] = path

    missing_sha = sorted(set(bundle.doc_meta) - set(bundle.sha256_by_path))
    if missing_sha:
        bundle.warnings.append(
            f"{len(missing_sha)} worldspec documents have NO sha256 in the manifest "
            f"(renders/fragments pending — T-M1 merges them). These cannot be joined to the "
            f"database at all, so they show as 'not_in_db' for a JOIN reason, not an ingest "
            f"failure. Examples: {missing_sha[:5]}"
        )
        bundle.worldspec_docs_without_sha = missing_sha
    return bundle


# ---------------------------------------------------------------------------
# G1 — extraction recall
# ---------------------------------------------------------------------------
def score_extraction_recall(
    facts: list[FactView],
    claims_by_doc: dict[str, list[dict]],
    *,
    ingested_paths: set[str] | None = None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
    known_adjustments: tuple[dict, ...] | None = KNOWN_ADJUSTMENTS,
) -> dict:
    """Planted-fact recall, per document, per stratum, per language, xlang slice.

    Reported **two ways, both labelled**:

    * ``per_fact`` — a fact is recovered if ANY of its documents yielded a matching claim.
      This is the plan's §2.1 denominator (≈420 planted facts) and the headline.
    * ``per_fact_doc`` — one row per (fact, document) render site.  A fact planted in an EN
      document and its RU twin counts twice here, so this number is strictly harsher and is
      the one to read when asking "did THIS document give up its facts".

    Within a single document, ``_render_count`` renders a fact 2–6×; either way a fact
    recovered from any one render counts once (§2.1 known limits).

    ``ingested_paths`` (the manifest join: worldspec path → a live ``documents`` row) splits
    the missing documents into two different failure classes — **not_in_db** (never ingested,
    or the sha256 join is missing) versus **ingested_zero_claims** (the document IS in the
    database and produced no claim: quarantine, a parse failure, a dead extract stage).
    Conflating them hides the second class entirely.

    ``known_adjustments`` labels facts that a FILED gold defect makes unrecallable (OI-163's
    ``ext-0988``): the raw recall is always reported, and an adjusted recall is reported
    beside it with the excluded facts named.  A known −1 that is labelled costs a line; an
    unlabelled one costs a session.
    """
    known_ingested = set(ingested_paths) if ingested_paths is not None else set(claims_by_doc)
    adjustments = {a["fact_id"]: a for a in (known_adjustments or ())}
    rows: list[dict] = []
    for fact in facts:
        claims = claims_by_doc.get(fact.doc, [])
        hits = [
            c["claim_id"]
            for c in claims
            if claim_matches_fact(c, fact, date_band_days=date_band_days)
        ]
        rows.append(
            {
                "fact_id": fact.fact_id,
                "doc": fact.doc,
                "stratum": f"{fact.source_type}/{fact.language}",
                "language": fact.language,
                "source_type": fact.source_type,
                "cross_language": fact.cross_language,
                "recovered": bool(hits),
                "matching_claims": hits[:5],
                "n_matching": len(hits),
                "doc_in_db": fact.doc in known_ingested,
                "doc_has_claims": bool(claims),
                "known_adjustment": adjustments.get(fact.fact_id, {}).get("id"),
            }
        )

    def _agg(subset: list[dict]) -> dict:
        planted = len(subset)
        recovered = sum(1 for r in subset if r["recovered"])
        return {
            "planted": planted,
            "recovered": recovered,
            "recall": round(recovered / planted, 4) if planted else None,
        }

    def _agg_by_fact(subset: list[dict]) -> dict:
        by_fact: dict[str, bool] = {}
        for r in subset:
            by_fact[r["fact_id"]] = by_fact.get(r["fact_id"], False) or r["recovered"]
        planted = len(by_fact)
        recovered = sum(1 for v in by_fact.values() if v)
        return {
            "planted": planted,
            "recovered": recovered,
            "recall": round(recovered / planted, 4) if planted else None,
        }

    def by(key: str) -> dict:
        return {k: _agg([r for r in rows if r[key] == k]) for k in sorted({r[key] for r in rows})}

    docs = {r["doc"] for r in rows}
    adjusted_rows = [r for r in rows if not r["known_adjustment"]]
    applied = []
    for fact_id, adj in adjustments.items():
        hit = [r for r in rows if r["fact_id"] == fact_id]
        if not hit:
            continue
        applied.append(
            adj
            | {
                "present_in_gold": True,
                "observed_recovered": any(r["recovered"] for r in hit),
                "stale": any(r["recovered"] for r in hit),
            }
        )
    return {
        "overall": {
            "per_fact": _agg_by_fact(rows),
            "per_fact_doc": _agg(rows),
            "per_fact_adjusted": _agg_by_fact(adjusted_rows),
            "note": (
                "per_fact is the plan's §2.1 denominator and the headline; per_fact_doc counts "
                "each (fact, document) render site separately; per_fact_adjusted excludes the "
                "named known_adjustments below. Never quote one as the other, and never quote "
                "the adjusted number without the raw one."
            ),
        },
        "known_adjustments": {
            "applied": applied,
            "excluded_fact_ids": sorted(a["fact_id"] for a in applied),
            "stale": [a["id"] for a in applied if a["stale"]],
            "note": (
                "a labelled −1 costs a line in this report; an unlabelled one costs a session "
                "re-discovering a filed defect. If 'stale' is non-empty the defect was fixed "
                "and the adjustment must be retired."
            ),
        },
        "by_stratum": by("stratum"),
        "by_language": by("language"),
        "by_source_type": by("source_type"),
        "cross_language_slice": {
            "cross_language_facts": _agg([r for r in rows if r["cross_language"]]),
            "single_language_facts": _agg([r for r in rows if not r["cross_language"]]),
        },
        "by_document": {doc: _agg([r for r in rows if r["doc"] == doc]) for doc in sorted(docs)},
        "documents_not_in_db": sorted(d for d in docs if d not in known_ingested),
        "documents_ingested_zero_claims": sorted(
            d
            for d in docs
            if d in known_ingested and not any(r["doc_has_claims"] for r in rows if r["doc"] == d)
        ),
        "strata_note": "by_* aggregates are per (fact, document); strata are document-scoped",
        "misses": [
            {"fact_id": r["fact_id"], "doc": r["doc"], "stratum": r["stratum"]}
            for r in rows
            if not r["recovered"]
        ],
    }


def score_envelope_metric(
    facts: list[FactView],
    claims_by_doc: dict[str, list[dict]],
    *,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
) -> dict:
    """Amendment A1: the ``min``/``max`` envelope is its OWN metric, never headline accuracy.

    The deployed v1 extractor emits no ``{min,max}`` envelope at all (0 of 130,016 walk
    claims), so a zero here is the EXPECTED reading and is not a recall defect — it is the
    same extractor-inert condition the G4 slice reports, seen from the extraction side.
    Folding it into ``value_norm`` accuracy would silently depress the headline by a
    known-inert class.
    """
    envelope_facts = [
        f
        for f in facts
        if isinstance(f.value_norm, dict) and ("min" in f.value_norm or "max" in f.value_norm)
    ]
    rows = []
    for fact in envelope_facts:
        matched = [
            c
            for c in claims_by_doc.get(fact.doc, [])
            if claim_matches_fact(c, fact, date_band_days=date_band_days)
        ]
        with_envelope = [
            c
            for c in matched
            if isinstance(c.get("value_norm"), dict)
            and "min" in c["value_norm"]
            and "max" in c["value_norm"]
        ]
        exact = [
            c
            for c in with_envelope
            if _as_float(c["value_norm"].get("min")) == _as_float(fact.value_norm.get("min"))
            and _as_float(c["value_norm"].get("max")) == _as_float(fact.value_norm.get("max"))
        ]
        rows.append(
            {
                "fact_id": fact.fact_id,
                "doc": fact.doc,
                "matched_claims": len(matched),
                "claims_carrying_an_envelope": len(with_envelope),
                "claims_with_the_exact_envelope": len(exact),
            }
        )
    planted = len(rows)
    emitted = sum(1 for r in rows if r["claims_carrying_an_envelope"])
    correct = sum(1 for r in rows if r["claims_with_the_exact_envelope"])
    return {
        "planted_envelope_facts": planted,
        "facts_whose_claims_carry_any_envelope": emitted,
        "facts_whose_claims_carry_the_exact_envelope": correct,
        "envelope_emission_rate": round(emitted / planted, 4) if planted else None,
        "envelope_accuracy": round(correct / emitted, 4) if emitted else None,
        "detail": rows,
        "note": (
            "SEPARATE from headline value_norm accuracy (Amendment A1 §5). v1 emits no "
            "envelope, so 0 is expected-dark, not a defect (OI-20/OI-44)."
        ),
    }


# ---------------------------------------------------------------------------
# G2 — extraction precision, with the §2.1.1(b) sterility carve-out
# ---------------------------------------------------------------------------
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+|\n+")


def scaffold_sentences(text: str) -> frozenset[str]:
    """The normalized full-sentence anchors of a scaffold rendering (M-7's second limb).

    "Complete sentence" is defined **mechanically**: split on terminal punctuation
    (``.!?…``) followed by whitespace, and on newlines; each unit is then normalized.  A
    quote is a full-sentence anchor iff its normalized form equals one of those units.  Chat
    lines and headings are their own units, so a short chat *line* still anchors while a
    short chat *fragment* ("понял", "ack" mid-line) does not.

    ⚠ Feed this the **raw** rendering.  ``norm_text`` collapses newlines, so passing an
    already-normalized rendering merges line-delimited units (chat lines, headings) into
    their neighbours and the anchor set is weaker — correct but degraded.
    """
    units = (norm_text(p) for p in _SENTENCE_SPLIT_RE.split(text or ""))
    return frozenset(u for u in units if u)


def carve_grounds(
    quote: str, scaffold: str, sentences: frozenset[str] | None = None
) -> tuple[bool, str]:
    """M-7 carve guard: does ``quote`` ground in ``scaffold`` *strongly enough to carve*?

    Substring containment alone is not enough.  29 of 484 census quotes are ≤20 characters
    and the shortest are chat acknowledgements ("ack", "понял", "logged") — strings that
    occur inside almost any rendering and would carve trivially, turning the carve-out into a
    blanket amnesty.  So the quote must additionally be **≥ 20 normalized characters OR an
    exact full-sentence anchor** of the rendering (definition above).

    Returns ``(grounded, reason)``; the reason is reported so a carve is always explicable.
    """
    if not quote or not scaffold:
        return False, "no_quote_or_no_rendering"
    if quote not in scaffold:
        return False, "not_in_rendering"
    if len(quote) >= CARVE_MIN_QUOTE_CHARS:
        return True, "length"
    if quote in (sentences if sentences is not None else scaffold_sentences(scaffold)):
        return True, "full_sentence_anchor"
    return False, "too_short_and_not_a_sentence"


def enumerated_substring_hit(quote: str, declared_norm: list[str]) -> int | None:
    """Index of the enumerated declaration that contains ``quote`` as a word-bounded substring.

    The **third carve path** (L3 escalation), and the only one that bypasses the M-7 length
    and full-sentence guards.  It is safe where the general guard is not, for one reason:
    the enumeration is a **human-authored, bounded, per-template** list, so matching against
    it is the plan's original "carved out of the precision denominator **by name**" semantics.
    The guard exists because matching against *arbitrary* scaffold text at short lengths
    carves anything; matching against a hand-written declaration cannot.

    The motivating measurement: the declared RU workbook's round-2 draw emitted person-role
    claims as bare 11–12-character name quotes ("Хедда Ларсен", "Торе Брекке").  They ground
    in the rendering, fail BOTH guard limbs, and are explicitly covered by the enumeration —
    so without this path a declared claim the author named would be charged to precision.

    Match is **word-bounded** so a short quote cannot ride inside a longer word: "ack" does
    not carve off an enumerated "acknowledges", while "Хедда Ларсен" carves out of the
    sentence that names her.
    """
    if not quote:
        return None
    pattern = re.compile(rf"(?<!\w){re.escape(quote)}(?!\w)")
    for i, declaration in enumerate(declared_norm):
        if declaration and pattern.search(declaration):
            return i
    return None


def narrative_texts(doc_meta: dict) -> list[str]:
    """Every ``narrative.text`` of a worldspec document, normalized.

    This is the **mechanical** discriminator behind the M-4 cross-check filter: a carved
    claim that grounds in narrative prose is authorable as an ``expected_scaffold_claims``
    entry (the G-E gate requires enumerations to be verbatim substrings of a single
    narrative), so its absence from the enumeration is a real under-enumeration.  A carved
    claim that grounds only in a title, a section heading or a chat prefix is NOT authorable
    under that gate, so warning about it would be noise by construction.
    """
    out: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "narratives" and isinstance(value, list):
                    for n in value:
                        if isinstance(n, dict) and n.get("text"):
                            out.append(norm_text(n["text"]))
                        elif isinstance(n, str):
                            out.append(norm_text(n))
                else:
                    _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk((doc_meta or {}).get("render") or {})
    return [t for t in out if t]


def scaffold_grounding(
    claims_by_doc: dict[str, list[dict]],
    sterility: dict[str, dict],
    scaffold_text: dict[str, str] | None,
    scaffold_units: dict[str, frozenset[str]] | None = None,
) -> dict[str, dict]:
    """``{claim_id: {doc, mode, quote, reason}}`` for every scaffold-grounded claim.

    ONE implementation of the grounding test, shared by G2's carve-out and G3b's
    tension-plane carve (D-A3) — two copies would drift, and the drift would show up as a
    precision number and a tension-precision number that disagree about the same claim.
    """
    scaffold_text = scaffold_text or {}
    scaffold_units = scaffold_units or {}
    out: dict[str, dict] = {}
    for doc, claims in claims_by_doc.items():
        scaffold = scaffold_text.get(doc, "")
        if not scaffold:
            continue
        template = sterility.get(doc) or {}
        mode = template.get("mode", "UNDECLARED")
        declared_norm = [
            norm_text(d) for d in (template.get("expected_scaffold_claims") or []) if str(d).strip()
        ]
        sentences = scaffold_units.get(doc) or scaffold_sentences(scaffold)
        for claim in claims:
            quote = norm_text(claim.get("quote"))
            grounded, reason = carve_grounds(quote, scaffold, sentences)
            if not grounded and mode == "declared":
                # the third carve path, mirrored here so G2 and G3b can never disagree about
                # whether a given claim is scaffold-carved.
                if enumerated_substring_hit(quote, declared_norm) is not None:
                    grounded, reason = True, "enumerated_substring"
            if grounded:
                out[claim.get("claim_id")] = {
                    "doc": doc,
                    "mode": mode,
                    "quote": quote[:180],
                    "reason": reason,
                }
    return out


def score_extraction_precision(
    claims_by_doc: dict[str, list[dict]],
    facts: list[FactView],
    sterility: dict[str, dict],
    scaffold_text: dict[str, str] | None = None,
    *,
    scaffold_units: dict[str, frozenset[str]] | None = None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
    doc_meta: dict[str, dict] | None = None,
    leak_budget_claims: int = STERILE_LEAK_BUDGET_CLAIMS,
    leak_budget_frac: float = STERILE_LEAK_BUDGET_FRAC,
) -> dict:
    """Precision over W2 claims only (closed world), with the §2.1.1(b) sterility carve-out.

    **Order matters, and it is: match first, carve second.**  A claim that matches a planted
    fact is a correct claim, full stop — even if the same sentence also appears in the
    scaffold.  Carving before matching lets a scaffold declaration silently delete real
    recall evidence from the denominator.

    **The carve mechanism is grounding, not string containment.**  Each sterility template
    names a facts-removed ``rendering`` (``gold/sterility/*.txt``); the residue of a
    ``declared``-mode template is carved iff the claim's normalized quote occurs in that
    scaffold text.  Containment against the enumerated declaration strings was tried and is
    not sound: the generator's draws are unstable — **35 of 98 templates changed their
    NORMALIZED-QUOTE SET between census rounds** (comparator: the set of NFKC/casefold/
    whitespace-collapsed quotes per template, i.e. the same normalization this carve uses;
    a raw-count comparator gives different figures and is NOT the one quoted) — and the one
    pre-existing declared template emitted claims quoting sentences that no containment of
    the declaration list can catch.  The scaffold rendering is the ground truth for "this
    sentence exists with the facts removed"; the enumeration is a summary of it, and
    summaries drift.

    **Third carve path (L3): the enumerated substring.**  On a ``declared`` template a claim
    whose normalized quote is a *word-bounded substring of an enumerated declaration* carves
    at ANY length, bypassing the M-7 guard.  Measured need: the declared RU workbook emitted
    person-role claims as bare 11–12-character names ("Хедда Ларсен") that ground in the
    rendering, fail both guard limbs, and are explicitly enumerated — charging them to
    precision would penalise the extractor for a claim the author declared.  This is the
    plan's original *by name* semantics, and it is safe at short lengths precisely because
    the enumeration is human-authored, bounded and per-template.  See
    :func:`enumerated_substring_hit`.

    **The enumeration survives as a CROSS-CHECK** for the grounding path, in both directions:
    ``carved_matching_no_declaration`` (the scaffold leaks something nobody enumerated — an
    under-enumeration detector) and ``declared_but_never_seen`` (an enumerated claim the
    extractor never produced).

    ``sterile``-mode templates carve NOTHING: a residual claim there is a precision failure,
    which is the entire point of declaring sterility, and it stays **charged to precision**.
    Such claims are always itemized per template as ``sterile_template_scaffold_leaks``, but
    the GOLD-DEFECT-DOMINATED void now fires only above a **leak budget** (D-A2):

        void  iff  sterile_leak_claims > max(K, x · synthetic_precision_denominator)

    ``x`` is the scale-proportional floor and ``K`` protects a tiny denominator from a single
    leak voiding everything; the budget is the *larger* of the two, not either-exceeded —
    "either" would make K the whole mechanism at any realistic denominator.  Below budget the
    report carries a WARNING with the itemized count and the precision number stands.
    Rationale (brief Rev 2): at a realistic 1–3% residual per-template leak probability,
    P(zero leaks across 97 templates) is 5–38%, so a binary void would make a voided
    precision number the most likely outcome of a *successful* repair wave.
    """
    scaffold_text = scaffold_text or {}
    scaffold_units = scaffold_units or {}
    doc_meta = doc_meta or {}
    facts_by_doc: dict[str, list[FactView]] = collections.defaultdict(list)
    for fact in facts:
        facts_by_doc[fact.doc].append(fact)

    total = matched = grounded = spurious = carved = 0
    carved_unmatched_declarations: list[dict] = []
    carved_matching_no_declaration: list[dict] = []
    expected_carve_only: list[dict] = []
    sterile_leaks: list[dict] = []
    spurious_examples: list[dict] = []
    per_doc: dict[str, dict] = {}
    carve_reasons: collections.Counter = collections.Counter()

    for doc, claims in sorted(claims_by_doc.items()):
        template = sterility.get(doc) or {}
        mode = template.get("mode", "UNDECLARED")
        declared = [d for d in (template.get("expected_scaffold_claims") or []) if str(d).strip()]
        declared_norm = [norm_text(d) for d in declared]
        scaffold = scaffold_text.get(doc, "")
        sentences = scaffold_units.get(doc) or scaffold_sentences(scaffold)
        narratives = narrative_texts(doc_meta.get(doc, {}))
        used: set[int] = set()
        d_total = d_matched = d_grounded = d_spurious = d_carved = 0
        d_leaks = 0
        doc_facts = facts_by_doc.get(doc, [])
        raws = [(norm_text(f.value_raw), f.fact_id) for f in doc_facts if norm_text(f.value_raw)]
        for claim in claims:
            quote = norm_text(claim.get("quote"))
            # (i) planted facts FIRST — a matched claim is never carved.
            if any(claim_matches_fact(claim, f, date_band_days=date_band_days) for f in doc_facts):
                total += 1
                d_total += 1
                matched += 1
                d_matched += 1
                continue
            # (ii) carve the residue by GROUNDING in the facts-removed scaffold rendering,
            #      subject to the M-7 length / full-sentence guard — OR, on a declared
            #      template only, by being a word-bounded substring of an ENUMERATED
            #      declaration (the "by name" path, safe at any length; L3 escalation).
            in_scaffold, reason = carve_grounds(quote, scaffold, sentences)
            enumerated_hit = (
                enumerated_substring_hit(quote, declared_norm) if mode == "declared" else None
            )
            if not in_scaffold and enumerated_hit is not None:
                in_scaffold, reason = True, "enumerated_substring"
            if in_scaffold and mode == "declared":
                carved += 1
                d_carved += 1
                carve_reasons[reason] += 1
                hit = next(
                    (i for i, d in enumerate(declared_norm) if d and (d in quote or quote in d)),
                    None,
                )
                if hit is not None:
                    used.add(hit)
                else:
                    # M-4 mechanical discriminator: a carve that grounds in NARRATIVE prose is
                    # authorable as an enumeration (the G-E gate requires enumerations to be
                    # verbatim substrings of one narrative), so its absence is a real
                    # under-enumeration. One that grounds only in title/heading/chat-prefix
                    # scaffold cannot be authored under that gate — expected, not a warning.
                    row = {"doc": doc, "claim_id": claim.get("claim_id"), "quote": quote[:180]}
                    if any(quote in n for n in narratives):
                        carved_matching_no_declaration.append(row | {"grounds_in": "narrative"})
                    else:
                        expected_carve_only.append(row | {"grounds_in": "non_narrative_scaffold"})
                continue
            if in_scaffold and mode == "sterile":
                sterile_leaks.append(
                    {
                        "doc": doc,
                        "claim_id": claim.get("claim_id"),
                        "quote": quote[:180],
                        "carve_reason": reason,
                    }
                )
                d_leaks += 1
            total += 1
            d_total += 1
            grounds = [fid for raw, fid in raws if raw and raw in quote]
            if grounds:
                grounded += 1
                d_grounded += 1
                continue
            spurious += 1
            d_spurious += 1
            if len(spurious_examples) < 25:
                spurious_examples.append(
                    {
                        "claim_id": claim.get("claim_id"),
                        "doc": doc,
                        "entity_surface": claim.get("entity_surface"),
                        "attribute_surface": claim.get("attribute_surface"),
                        "value_raw": claim.get("value_raw"),
                        "quote": (claim.get("quote") or "")[:180],
                        "sterility_mode": mode,
                    }
                )
        for i, decl in enumerate(declared):
            if i not in used:
                carved_unmatched_declarations.append({"doc": doc, "declaration": decl})
        per_doc[doc] = {
            "denominator": d_total,
            "matched_planted": d_matched,
            "grounded_not_matched": d_grounded,
            "spurious": d_spurious,
            "carved_out": d_carved,
            "sterile_scaffold_leaks": d_leaks,
            "sterility_mode": mode,
            "scaffold_rendering_available": bool(scaffold),
        }

    undeclared = sorted(set(claims_by_doc) - set(sterility))
    declared_docs_without_rendering = sorted(
        doc
        for doc, t in sterility.items()
        if t.get("mode") == "declared" and not scaffold_text.get(doc)
    )
    leaks_by_template = collections.Counter(r["doc"] for r in sterile_leaks)
    budget = max(float(leak_budget_claims), leak_budget_frac * total)
    precondition_unmet = len(sterile_leaks) > budget
    binding = (
        "K (claim floor)"
        if float(leak_budget_claims) >= leak_budget_frac * total
        else "x·D (scale)"
    )
    return {
        "denominator": total,
        "matched_planted": matched,
        "grounded_not_matched": grounded,
        "spurious": spurious,
        "precision": round((total - spurious) / total, 4) if total else None,
        "carved_out_declared_scaffold": carved,
        "carved_volume_pct_of_denominator": round(100 * carved / total, 2) if total else None,
        "carve_reasons": dict(carve_reasons),
        "carve_semantics": (
            "match-planted-first, then carve a declared-mode template's residue by EITHER "
            "(a) grounding in that template's facts-removed scaffold rendering "
            "(gold/sterility/*.txt) with the M-7 guard — quote >= "
            f"{CARVE_MIN_QUOTE_CHARS} normalized chars OR an exact full-sentence anchor "
            "(sentence = split on terminal .!?… + whitespace, and on newlines) — OR (b) being "
            "a WORD-BOUNDED substring of one of that template's ENUMERATED "
            "expected_scaffold_claims, which carves at any length (the plan's original 'by "
            "name' semantics; safe because the enumeration is human-authored, bounded and "
            "per-template, unlike arbitrary scaffold text). Path (b) is declared-mode only. "
            "The enumeration remains a two-way cross-check for path (a)."
        ),
        "carved_matching_no_declaration": carved_matching_no_declaration,
        "expected_carve_only": expected_carve_only,
        "cross_check_semantics": (
            "M-4 mechanical discriminator: an un-enumerated carve WARNS only when its quote "
            "grounds in one of the template's narrative.text strings (i.e. it was authorable "
            "as an enumeration under the G-E gate). Title/heading/chat-prefix scaffold carves "
            "are expected_carve_only — unauthorable by construction, so warning is noise."
        ),
        "declared_but_never_seen": carved_unmatched_declarations,
        # OI-174 reporting leg: the count travels WITH the carve numbers, in the report and
        # in the markdown. The list alone was published and never read.
        "declared_but_never_seen_count": len(carved_unmatched_declarations),
        "sterile_template_scaffold_leaks": sterile_leaks,
        "sterile_leaks_by_template": dict(leaks_by_template),
        "leak_budget": {
            "formula": "void iff sterile_leak_claims > max(K, x · synthetic_precision_denominator)",
            "K_claims": leak_budget_claims,
            "x_fraction_of_denominator": leak_budget_frac,
            "denominator": total,
            "budget_claims": budget,
            "binding_term": binding,
            "observed_leak_claims": len(sterile_leaks),
            "templates_leaking": len(leaks_by_template),
            "tripped": precondition_unmet,
            "provenance": (
                "D-A2, sterilize-wave brief Rev 2: INTERIM defaults pending the D-E in-context "
                "exposure measurement and owner ratification in the run sheet. K protects a "
                "tiny denominator; x is the scale-proportional floor; the budget is the LARGER "
                "of the two."
            ),
        },
        "precondition_unmet": precondition_unmet,
        "precondition_warning": (
            "PRECONDITION UNMET (§2.1.1(b) / D-A2): "
            f"{len(sterile_leaks)} claim(s) across {len(leaks_by_template)} template(s) "
            f"DECLARED STERILE are grounded in their own facts-removed scaffold rendering, "
            f"exceeding the leak budget max(K={leak_budget_claims}, "
            f"x={leak_budget_frac}·D={total}) = {budget:.2f}. This precision number is "
            "GOLD-DEFECT-DOMINATED and must not be read as a system measurement until the "
            "G-F sterility gate is green."
            if precondition_unmet
            else (
                f"WITHIN BUDGET: {len(sterile_leaks)} sterile-template scaffold leak(s) across "
                f"{len(leaks_by_template)} template(s), charged to precision and itemized "
                f"(budget {budget:.2f}). The precision number stands; the leaks are a repair "
                "backlog, not a void."
                if sterile_leaks
                else None
            )
        ),
        "documents_without_a_sterility_declaration": undeclared,
        "declared_templates_without_a_scaffold_rendering": declared_docs_without_rendering,
        "per_document": per_doc,
        "spurious_examples": spurious_examples,
        "note": (
            "Denominator EXCLUDES carved declared-scaffold claims (§2.1.1(b)); documents with "
            "no sterility declaration are listed — an unexplained denominator is how a "
            "precision number becomes fiction."
        ),
    }


# ---------------------------------------------------------------------------
# G3/G4 — contradiction gold: realized / gate-dark / engine-miss
# ---------------------------------------------------------------------------
@dataclass
class PairOutcome:
    pair_id: str
    expected: str
    cross_language: bool
    anomaly_id: str | None
    outcome: str
    detail: str
    pole_states: dict
    tensions: list[dict]
    extractor_inert: bool = False
    alarm: str | None = None


def _pole_state(pole_claims: list[dict]) -> str:
    if not pole_claims:
        return "absent"
    if all(c.get("advisory") for c in pole_claims):
        return "advisory"
    return "canonical"


def classify_gold_pair(
    pair: dict,
    pole_a: list[dict],
    pole_b: list[dict],
    linking_tensions: list[dict],
    *,
    extractor_inert_types: frozenset[str] = frozenset({"bounds_anomaly"}),
    expected_cells: dict[str, str] | None = None,
) -> PairOutcome:
    """Classify one gold pair.  The gate-dark / engine-miss split is the whole point.

    * **realized** — a tension links claims traced from both poles.  Sub-labelled
      ``realized:expected_type`` vs ``realized:wrong_type``.
    * **gate-dark** — at least one pole's claims are absent, or present but ``advisory``
      (``contradict.py`` filters ``AND NOT c.advisory``, so the engine never saw them).
      Sub-labelled ``gate-dark:absent`` / ``gate-dark:advisory``.
    * **engine-miss** — both poles canonical (non-advisory, present) and no tension minted.
      This, and only this, is a measurement of the engine.

    Order matters: realized is checked FIRST, so a pair that minted despite a dark pole is
    reported as realized rather than being hidden in the gate-dark bucket.

    Negatives (``expected == 'none'``) invert: a linking tension is a **false-positive**, no
    tension with both poles canonical is a **true-negative**, and a missing pole makes the
    pair **vacuous** — it could not have minted, so it is not evidence of discrimination.

    ``expected_cells`` supplies the ``source_type/language`` cell each pole's claims *would*
    have been born into, taken from the gold rather than from the (possibly absent) claims —
    without it, an absent pole carries no cell and the strata annotation the T-G1 mandate
    requires would be empty exactly where it matters most.

    ⚠ ``linking_tensions`` are counted **regardless of ``status`` and
    ``dismissed_spurious``** — a dismissed row still proves the engine minted.  That is the
    right reading for a FRESH run (nothing has been triaged yet) and the wrong one after an
    adjudication pass: re-scoring a triaged database will count dismissed-spurious rows as
    realizations.  Filter upstream if that day comes.
    """
    expected = pair.get("expected") or "none"
    states = {"a": _pole_state(pole_a), "b": _pole_state(pole_b)}
    pole_info = {
        "a": {
            "state": states["a"],
            "n_claims": len(pole_a),
            "doc": (pair.get("a") or {}).get("doc"),
        },
        "b": {
            "state": states["b"],
            "n_claims": len(pole_b),
            "doc": (pair.get("b") or {}).get("doc"),
        },
    }
    for side, claims in (("a", pole_a), ("b", pole_b)):
        reasons = sorted({r for c in claims for r in (c.get("advisory_reason") or [])})
        pole_info[side]["advisory_reasons"] = reasons
        observed = sorted({f"{c.get('source_type')}/{c.get('language')}" for c in claims})
        declared = (expected_cells or {}).get(side)
        pole_info[side]["expected_cell"] = declared
        pole_info[side]["cells"] = observed or ([declared] if declared else [])
        pole_info[side]["cells_are_observed"] = bool(observed)
    tension_rows = [
        {"tension_id": t.get("tension_id"), "ttype": t.get("ttype"), "status": t.get("status")}
        for t in linking_tensions
    ]
    inert = expected in extractor_inert_types
    alarm = None
    if inert and any(t.get("ttype") == "hard" for t in linking_tensions):
        alarm = "HARD tension minted on a planted bounds pair — possible modality-matrix regression"

    common = dict(
        pair_id=pair.get("id"),
        expected=expected,
        cross_language=bool(pair.get("cross_language")),
        anomaly_id=pair.get("anomaly_id"),
        pole_states=pole_info,
        tensions=tension_rows,
        extractor_inert=inert,
        alarm=alarm,
    )

    if expected == "none":
        if linking_tensions:
            return PairOutcome(
                outcome="false-positive", detail="negative pair minted a tension", **common
            )
        if not all(s == "canonical" for s in states.values()):
            # An advisory pole is as dark as an absent one: contradict.py filters
            # `AND NOT c.advisory`, so the negative could not have minted either way and its
            # silence proves nothing about discrimination.
            return PairOutcome(
                outcome="vacuous",
                detail=f"pole(s) {states} — the pair could not have minted; not evidence",
                **common,
            )
        return PairOutcome(
            outcome="true-negative", detail="no tension, both poles canonical", **common
        )

    if linking_tensions:
        got = {t.get("ttype") for t in linking_tensions}
        if expected in got:
            return PairOutcome(outcome="realized", detail=f"ttype={expected}", **common)
        return PairOutcome(
            outcome="realized-wrong-type",
            detail=f"expected {expected}, minted {sorted(got)}",
            **common,
        )
    if "absent" in states.values():
        return PairOutcome(outcome="gate-dark", detail=f"pole claims absent: {states}", **common)
    if "advisory" in states.values():
        return PairOutcome(outcome="gate-dark", detail=f"pole claims advisory: {states}", **common)
    return PairOutcome(
        outcome="engine-miss", detail="both poles canonical, no tension minted", **common
    )


def summarize_pair_outcomes(outcomes: list[PairOutcome]) -> dict:
    """The three-ways recall the T-G1 mandate requires, plus the A1 inert slice.

    ``bounds_anomaly`` pairs are pulled OUT of the headline into their own
    ``extractor-inert (OI-20)`` slice — they are **expected-dark** (D-IMPL-119); zero
    realized is NOT a defect (OI-44/OI-20).  They are dark because the deployed v1 extractor
    never emits a ``{min,max}`` envelope, which is a different failure from strata-darkness.
    """
    headline = [o for o in outcomes if not o.extractor_inert and o.expected != "none"]
    inert = [o for o in outcomes if o.extractor_inert]
    negatives = [o for o in outcomes if o.expected == "none" and not o.extractor_inert]

    def _counts(rows: list[PairOutcome]) -> dict:
        return dict(collections.Counter(o.outcome for o in rows))

    realized = [o for o in headline if o.outcome in ("realized", "realized-wrong-type")]
    realized_exact = [o for o in headline if o.outcome == "realized"]
    gate_dark = [o for o in headline if o.outcome == "gate-dark"]
    engine_miss = [o for o in headline if o.outcome == "engine-miss"]
    gate_lit = len(headline) - len(gate_dark)

    inert_ttypes = collections.Counter(
        t["ttype"] for o in inert for t in o.tensions if t.get("ttype")
    )
    alarms = [
        {"pair_id": o.pair_id, "alarm": o.alarm, "tensions": o.tensions} for o in inert if o.alarm
    ]

    return {
        "headline": {
            "pairs": len(headline),
            "outcomes": _counts(headline),
            "recall_overall": round(len(realized_exact) / len(headline), 4) if headline else None,
            "recall_gate_lit_only": round(len(realized_exact) / gate_lit, 4) if gate_lit else None,
            "gate_dark_count": len(gate_dark),
            "engine_miss_count": len(engine_miss),
            "realized_wrong_type_count": len(realized) - len(realized_exact),
            "note": (
                "recall_gate_lit_only is the engine's true recall; gate_dark_count is its own "
                "line item — a recall number that cannot separate engine-miss from "
                "gate-darkness is not a measurement of the engine (T-G1)."
            ),
        },
        "negatives": {
            "pairs": len(negatives),
            "outcomes": _counts(negatives),
            "false_positives": [o.pair_id for o in negatives if o.outcome == "false-positive"],
            "vacuous": [o.pair_id for o in negatives if o.outcome == "vacuous"],
        },
        "extractor_inert_slice": {
            "class": "extractor-inert (OI-20)",
            "expected_dark": True,
            "pairs": len(inert),
            "outcomes": _counts(inert),
            "ttype_histogram_all_tensions_on_planted_bounds_pairs": dict(inert_ttypes),
            "alarms": alarms,
            "note": (
                "bounds_anomaly is EXPECTED-DARK for this run (D-IMPL-119 / Amendment A1): "
                "zero realized is NOT a defect (OI-44/OI-20). Excluded from the engine-recall "
                "headline and DISTINCT from the gate-dark slice — these poles are not "
                "strata-advisory, they are dark because v1 never emits the envelope. Mis-typed "
                "mints are excluded from headline tension-precision FP ONLY because this "
                "histogram reports them; any `hard` mint is an ALARM."
            ),
        },
        "gate_dark_detail": [
            {"pair_id": o.pair_id, "detail": o.detail, "poles": o.pole_states} for o in gate_dark
        ],
        "engine_miss_detail": [
            {"pair_id": o.pair_id, "detail": o.detail, "poles": o.pole_states} for o in engine_miss
        ],
    }


# ---------------------------------------------------------------------------
# G3b — tension precision on the W2 arm (D-A3)
# ---------------------------------------------------------------------------
def score_tension_precision(
    tensions: list[dict],
    claims_by_id: dict[str, dict],
    w2_doc_ids: set[str],
    outcomes: list[PairOutcome],
    anomalies: list[dict],
    grounding: dict[str, dict],
    doc_path_by_id: dict[str, str] | None = None,
    *,
    matched_fact_claim_ids: set[str] | None = None,
) -> dict:
    """G3b — classify every tension minted **inside the W2 closed world** (D-A3).

    W2 is closed, so a tension whose poles both sit on W2 documents is either something the
    gold predicted or a false positive — with two carve classes in between:

    * ``planted-realized`` — the tension realized a gold pair (it appears in a
      :class:`PairOutcome`'s linking set).
    * ``expected-class`` — no gold pair, but the pole documents sit inside a planted
      anomaly's declared document set AND the ``ttype`` equals that anomaly's
      ``expected_tension``.  The gold under-emitted the pair; the engine did nothing wrong.
    * ``scaffold-carved`` — at least one pole claim is scaffold-grounded on a **declared**
      template (same grounding test and M-7 guard as G2).  The tension was manufactured out
      of boilerplate the gold deliberately does not model.
    * ``unplanted-FP`` — everything else.  This is the headline.

    Two things this gate refuses to do quietly:

    * **Vacuity.** With no W2 claims there are no W2 tensions, and "zero false positives"
      would be the same lie G5's ``clean`` used to tell.  An empty arm reports ``dark``, and
      the rate is ``None``, not ``0.0``.
    * **Swallowing a collision.** A ``scaffold-carved`` tension whose OTHER pole matches a
      planted fact is exactly the scaffold↔fact collision the D-A3 hand audit exists to
      prevent, caught at run time.  It is carved AND raised as an ``audit_cross_check_alarms``
      entry — never allowed to vanish into the carve bucket.
    """
    doc_path_by_id = doc_path_by_id or {}
    matched_fact_claim_ids = matched_fact_claim_ids or set()
    # Negative-pair mints (expected == "none" → outcome "false-positive") must NOT be absorbed
    # as "planted-realized": that tension realized nothing, and letting it escape the
    # unplanted-FP headline here would let a reader summing FP across G3+G3b miscount.
    realized_ids = {
        t["tension_id"]
        for o in outcomes
        if o.expected != "none"
        for t in o.tensions
        if t.get("tension_id")
    }
    anomaly_docs = [
        (set(a.get("docs") or []), a.get("expected_tension"), a.get("id"))
        for a in anomalies
        if a.get("docs") and a.get("expected_tension")
    ]

    rows: list[dict] = []
    alarms: list[dict] = []
    sterile_poles: list[dict] = []
    for t in tensions:
        pole_ids = t.get("pole_claims") or []
        poles = [claims_by_id.get(cid) for cid in pole_ids]
        live = [p for p in poles if p]
        # "W2-internal" must be literally true: an unresolvable pole id (e.g. a real-corpus
        # claim outside the fetched set) must not silently drop and let the remainder pass
        # the all-in-W2 check — require every pole to have resolved.
        if (
            not live
            or len(live) != len(pole_ids)
            or not all(p["doc_id"] in w2_doc_ids for p in live)
        ):
            continue  # not a W2-internal tension; the real arm has no gold (T0)
        pole_paths = {doc_path_by_id.get(p["doc_id"]) for p in live}
        pole_paths.discard(None)

        carved_poles = [
            {"claim_id": p["claim_id"], **grounding[p["claim_id"]]}
            for p in live
            if grounding.get(p["claim_id"], {}).get("mode") == "declared"
        ]
        leaked_poles = [
            {"claim_id": p["claim_id"], **grounding[p["claim_id"]]}
            for p in live
            if grounding.get(p["claim_id"], {}).get("mode") == "sterile"
        ]
        sterile_poles.extend({"tension_id": t.get("tension_id"), **row} for row in leaked_poles)

        matching_anomaly = next(
            (
                aid
                for docs, expected, aid in anomaly_docs
                if pole_paths and pole_paths <= docs and t.get("ttype") == expected
            ),
            None,
        )
        if t.get("tension_id") in realized_ids:
            klass = "planted-realized"
        elif matching_anomaly:
            klass = "expected-class"
        elif carved_poles:
            klass = "scaffold-carved"
        else:
            klass = "unplanted-FP"

        row = {
            "tension_id": t.get("tension_id"),
            "ttype": t.get("ttype"),
            "status": t.get("status"),
            "class": klass,
            "pole_docs": sorted(pole_paths),
            "scaffold_carved_poles": carved_poles,
            "sterile_leak_poles": leaked_poles,
            "matching_anomaly": matching_anomaly,
        }
        if klass == "scaffold-carved":
            other = [
                p["claim_id"]
                for p in live
                if p["claim_id"] not in {c["claim_id"] for c in carved_poles}
            ]
            planted_other = [cid for cid in other if cid in matched_fact_claim_ids]
            if planted_other:
                row["audit_alarm"] = True
                alarms.append(
                    {
                        "tension_id": t.get("tension_id"),
                        "ttype": t.get("ttype"),
                        "scaffold_pole": carved_poles[0],
                        "planted_fact_poles": planted_other,
                        "alarm": (
                            "SCAFFOLD↔FACT COLLISION: a scaffold-carved tension's other pole "
                            "matches a planted fact — run-time evidence of exactly the "
                            "collision the D-A3 hand audit exists to prevent. Carved, but "
                            "NEVER silently: audit the declared template's prose against the "
                            "planted entity/attribute space."
                        ),
                    }
                )
        rows.append(row)

    counts = collections.Counter(r["class"] for r in rows)
    fp = counts.get("unplanted-FP", 0)
    dark = not rows
    return {
        "w2_internal_tensions": len(rows),
        "dark": dark,
        "classes": dict(counts),
        "unplanted_false_positives": fp,
        "unplanted_fp_rate": None if dark else round(fp / len(rows), 4),
        "scaffold_carved": [r for r in rows if r["class"] == "scaffold-carved"],
        "audit_cross_check_alarms": alarms,
        "sterile_template_poles": sterile_poles,
        "detail": rows,
        "note": (
            "W2 is closed-world, so an unplanted W2-internal tension is a false positive. "
            "scaffold-carved poles use the SAME grounding test + M-7 guard as G2. "
            "Scaffold-grounded poles on STERILE templates are itemized here and counted "
            "toward the D-A2 leak budget. An empty W2 arm reports dark=true and a null rate "
            "— zero W2 tensions is not zero false positives."
        ),
    }


# ---------------------------------------------------------------------------
# OI-156 / OI-158 / OI-149 detection + census classifiers (pure)
# ---------------------------------------------------------------------------
def classify_date_dissonance(
    rows: list[dict],
    *,
    min_docs: int = 2,
    min_year_span: int = 2,
    event_types: frozenset[str] | None = None,
) -> dict:
    """OI-156 query 1 — ``(entity, date-attribute)`` cross-document dissonance.

    Flags ``(entity, attribute)`` groups on **event-class** entities that span ≥``min_docs``
    documents with a year span ≥``min_year_span``.  Tested live 5/5 TP / 0 FP with the
    event-type gate; **dropping the gate collapses precision to 33%**, so ``event_types`` is
    applied here as well as in SQL — belt and braces, and it makes the gate testable.

    Tier 2 (the same dissonance *inside* one document) is reported separately and is
    advisory: on the smoke it produced one FP that was itself a real defect (a
    non-deterministic year-inference bug), so it is a lead, not a finding.
    """
    allowed = event_types if event_types is not None else frozenset(EVENT_ENTITY_TYPES)
    groups: dict[tuple[str, str], dict] = {}
    gated_out = 0
    for row in rows:
        etype = norm_text(row.get("entity_type"))
        if allowed and etype not in allowed:
            gated_out += 1
            continue
        year = extract_year(row.get("value_norm"), row.get("value_raw"))
        if year is None:
            continue
        key = (row.get("entity_id") or "", norm_text(row.get("attribute_surface")))
        g = groups.setdefault(
            key,
            {
                "entity_id": row.get("entity_id"),
                "canonical_name": row.get("canonical_name"),
                "entity_type": row.get("entity_type"),
                "entity_status": row.get("entity_status"),
                "attribute": row.get("attribute_surface"),
                "docs": set(),
                "years": [],
                "claims": [],
            },
        )
        g["docs"].add(row.get("doc_id"))
        g["years"].append(year)
        g["claims"].append(row.get("claim_id"))

    tier1: list[dict] = []
    tier2: list[dict] = []
    for g in groups.values():
        years = g["years"]
        span = max(years) - min(years)
        out = {
            "entity_id": g["entity_id"],
            "canonical_name": g["canonical_name"],
            "entity_type": g["entity_type"],
            "entity_status": g["entity_status"],
            "attribute": g["attribute"],
            "n_docs": len(g["docs"]),
            "min_year": min(years),
            "max_year": max(years),
            "year_span": span,
            "n_claims": len(years),
            "example_claims": g["claims"][:5],
        }
        if span < min_year_span:
            continue
        (tier1 if len(g["docs"]) >= min_docs else tier2).append(out)

    key = lambda r: (-r["year_span"], -r["n_claims"])  # noqa: E731
    return {
        "gate": "event-class entity_type ONLY — dropping it collapses precision to 33% (OI-156)",
        "event_types": sorted(allowed),
        "rows_gated_out": gated_out,
        "tier1_cross_document": sorted(tier1, key=key),
        "tier2_intra_document_advisory": sorted(tier2, key=key),
        "tier1_count": len(tier1),
        "tier2_count": len(tier2),
    }


def classify_ann_boilerplate(
    rows: list[dict],
    *,
    max_minority_share: float = 0.25,
    max_similarity: float = 0.25,
) -> dict:
    """OI-156 query 2 — the supplementary ANN-boilerplate scan.

    A minority surface that is textually *dissimilar* to the rest of the entity's surfaces
    can only have been bound by the description-embedding ANN arm.  Measured 4/4 TP + 4
    one-glance-dismissible FPs on the smoke.  Advisory: this is a triage pointer, not a gate.
    """
    flagged = []
    for row in rows:
        total = row.get("total_claims") or 0
        minority = row.get("minority_claims") or 0
        sim = row.get("max_similarity")
        if not total or sim is None:
            continue
        share = minority / total
        if share <= max_minority_share and float(sim) < max_similarity:
            flagged.append(
                {
                    "entity_id": row.get("entity_id"),
                    "canonical_name": row.get("canonical_name"),
                    "entity_type": row.get("entity_type"),
                    "status": row.get("status"),
                    "n_surfaces": row.get("n_surfaces"),
                    "total_claims": total,
                    "minority_claims": minority,
                    "minority_share": round(share, 4),
                    "max_similarity": round(float(sim), 4),
                }
            )
    flagged.sort(key=lambda r: -r["total_claims"])
    return {
        "thresholds": {"max_minority_share": max_minority_share, "max_similarity": max_similarity},
        "flagged_count": len(flagged),
        "flagged": flagged,
        "note": "advisory triage pointer (4/4 TP + 4 dismissible FPs on the smoke) — never a gate",
    }


def designator_groups(rows: list[dict]) -> dict:
    """OI-158 — normalized-duplicate designator splits among active entities.

    Two classes, deliberately separated:

    * **near-surface** (this row's class) — a normalized-key collision where the canonical
      names are NOT byte-identical: ``GOST R 34.12—2015`` vs ``GOST R 34.12 —2015``,
      ``SHA-1``/``sha1``, ``session_id``/``SessionID``.  Invisible to both the exact and the
      casefold audits.
    * **exact** — byte-identical canonical names (OI-90's class; measured immaterial).  These
      are counted INDEPENDENTLY, by grouping on ``canonical_name`` itself: an exact-duplicate
      group that happens to share a normalized key with a third, differently-spelled entity
      still belongs to OI-90's class, and folding it into the near class would silently move
      it between two registry rows.

    Rows may carry a precomputed ``normalized_key`` (the SQL does, for byte-parity with the
    session-19 measurement); ``designator_key()`` is the fallback and the tested mirror.

    Direction is false-SPLIT, so it is invariant-4-safe and corrupts nothing — but it
    scatters claims off exactly the designator entities the run exists to corroborate.
    """

    def _claims(row: dict) -> int:
        value = row.get("claims")
        if value is None:
            value = row.get("claim_count")
        return int(value or 0)

    by_key: dict[str, list[dict]] = collections.defaultdict(list)
    by_name: dict[str, list[dict]] = collections.defaultdict(list)
    for row in rows:
        key = row.get("normalized_key") or designator_key(row.get("canonical_name"))
        if key:
            by_key[key].append(row)
        by_name[row.get("canonical_name") or ""].append(row)

    def _entry(key: str, members: list[dict]) -> dict:
        return {
            "normalized_key": key,
            "n_entities": len(members),
            "claims": sum(_claims(m) for m in members),
            "members": [
                {
                    "entity_id": m.get("entity_id"),
                    "canonical_name": m.get("canonical_name"),
                    "claims": _claims(m),
                }
                for m in members
            ],
        }

    near = [
        _entry(key, members)
        for key, members in by_key.items()
        if len(members) > 1 and len({m.get("canonical_name") for m in members}) > 1
    ]
    exact = [
        _entry(designator_key(name), members)
        for name, members in by_name.items()
        if name and len(members) > 1
    ]
    near.sort(key=lambda g: -g["claims"])
    exact.sort(key=lambda g: -g["claims"])
    return {
        "near_surface_groups": len(near),
        "near_surface_entities": sum(g["n_entities"] for g in near),
        "near_surface_claims": sum(g["claims"] for g in near),
        "exact_duplicate_groups": len(exact),
        "exact_duplicate_entities": sum(g["n_entities"] for g in exact),
        "exact_duplicate_claims": sum(g["claims"] for g in exact),
        "top_near_surface": near[:25],
        "top_exact": exact[:10],
        "note": (
            "OI-158 near-surface class = normalized-key collision with >1 distinct canonical "
            "name; the exact-duplicate class is OI-90's and is reported separately. "
            "False-SPLIT direction: invariant-4-safe, but it suppresses cross-copy "
            "corroborations on the corpus's key designator entities."
        ),
    }


def surface_tail_census(rows: list[dict], *, tail_min: int = 5) -> dict:
    """OI-149 — surfaces-per-entity census, with the ≥5-surface tail called out.

    The scoring rule this exists to protect: **measure the hard-id fix against the
    ≥5-surface tail**, which that mechanism owns entirely — not against total surface
    collapse, which is dominated by an unrelated 2-surface population.
    """
    per_entity: dict[str, dict] = {}
    for row in rows:
        eid = row.get("entity_id")
        e = per_entity.setdefault(
            eid,
            {
                "entity_id": eid,
                "canonical_name": row.get("canonical_name"),
                "status": row.get("status"),
                "has_part_no": bool(row.get("has_part_no")),
                "surfaces": set(),
                "claims": 0,
            },
        )
        e["surfaces"].add(norm_text(row.get("entity_surface")))
        e["claims"] += row.get("claims") or 0

    histogram: dict[int, dict] = {}
    tail: list[dict] = []
    for e in per_entity.values():
        n = len(e["surfaces"])
        bucket = histogram.setdefault(n, {"entities": 0, "claims": 0, "with_part_no": 0})
        bucket["entities"] += 1
        bucket["claims"] += e["claims"]
        bucket["with_part_no"] += int(e["has_part_no"])
        if n >= tail_min:
            tail.append(
                {
                    "entity_id": e["entity_id"],
                    "canonical_name": e["canonical_name"],
                    "status": e["status"],
                    "n_surfaces": n,
                    "claims": e["claims"],
                    "has_part_no": e["has_part_no"],
                }
            )
    tail.sort(key=lambda r: -r["n_surfaces"])
    return {
        "entities_with_claims": len(per_entity),
        "max_surfaces_per_entity": max(
            (len(e["surfaces"]) for e in per_entity.values()), default=0
        ),
        "histogram_by_distinct_surfaces": {str(k): histogram[k] for k in sorted(histogram)},
        "tail_min_surfaces": tail_min,
        "tail_entities": len(tail),
        "tail_claims": sum(t["claims"] for t in tail),
        "tail_with_part_no": sum(1 for t in tail if t["has_part_no"]),
        "tail": tail[:50],
        "note": (
            f"OI-149 scoring rule: measure the hard-id fix against THIS tail "
            f"(≥{tail_min} surfaces), never against total surface collapse — the 2-surface "
            f"population is a separate, unmeasured binding class the mechanism does not "
            f"explain."
        ),
    }


def pool_guard(arms: dict) -> dict:
    """D-12: refuse to emit a pooled synthetic+real number.

    Returns the arms dict unchanged after asserting it carries no combined key.  W2 recall is
    an *upper bound* on real-corpus recall, so a pooled figure is not a conservative
    approximation — it is a wrong number pointing the optimistic way.
    """
    forbidden = {"all", "pooled", "combined", "total"}
    bad = sorted(forbidden & {str(k).casefold() for k in arms})
    if bad:
        raise AssertionError(
            f"D-12 violation: synthetic and real metrics must never be pooled (found key(s): {bad})"
        )
    return arms


# ---------------------------------------------------------------------------
# DB layer (read-only, three times over)
# ---------------------------------------------------------------------------
def _connect(dsn: str):
    """A psycopg3 engine that is read-only before the first statement runs.

    ``km.common.db._to_sqlalchemy_url`` is reused rather than forked: a bare
    ``postgresql://`` URL resolves to psycopg2, which is not installed here.
    """
    from sqlalchemy import create_engine

    from km.common.db import _to_sqlalchemy_url

    return create_engine(
        _to_sqlalchemy_url(dsn),
        connect_args={"options": "-csearch_path=km,public -c default_transaction_read_only=on"},
        pool_pre_ping=True,
    )


def _rows(conn, sql: str, **params) -> list[dict]:
    from sqlalchemy import text

    return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


def _date_band_days(cfg: Any = None) -> int:
    """The date band the ENGINE would use — read through the engine's own reader.

    ``km.claims.compare._date_band_days`` is the function ``values_conflict`` itself calls,
    so a future ``contradiction.date_band_days`` change moves the scorer and the engine
    together.  Forking the lookup here (or swallowing its failure into a constant) is how a
    scorer silently starts measuring a band the engine has not used for months.

    ``cfg`` accepts a ``Config`` or a plain toml-shaped dict; ``None`` loads the live config.
    """
    from km.claims.compare import _date_band_days as engine_band
    from km.common.config import load_config

    return int(engine_band(load_config() if cfg is None else cfg))


# ---------------------------------------------------------------------------
# gates that need both gold and DB (assembled in main)
# ---------------------------------------------------------------------------
def _trace_pole(claims: list[dict], claims_by_cluster: dict[str, list[dict]]) -> set[str]:
    """Amendment A1: pole tracing uses ANY claim in the pole's cluster, not only primaries."""
    traced = {c["claim_id"] for c in claims}
    for c in claims:
        cid = c.get("cluster_id")
        if cid:
            traced.update(x["claim_id"] for x in claims_by_cluster.get(cid, []))
    return traced


def _gold_pole_claims(
    pole: dict, claims_by_doc: dict[str, list[dict]], *, date_band_days: int
) -> list[dict]:
    """Live claims on the pole's document that match the pole's gold claim payload."""
    gold = pole.get("claim") or {}
    doc = pole.get("doc")
    view = FactView(
        fact_id=f"pole:{doc}",
        doc=doc,
        entity_names=frozenset({norm_text(gold.get("entity_surface"))}),
        attribute_names=frozenset({norm_text(gold.get("attribute_surface"))}),
        value_type=gold.get("value_type") or "text",
        value_norm=gold.get("value_norm"),
        value_raw=gold.get("value_raw") or "",
        modality=gold.get("modality") or "assert",
        polarity=gold.get("polarity") or "affirms",
        tolerance={},
        language="und",
        source_type=pole.get("source_type") or "other",
    )
    return [
        c
        for c in claims_by_doc.get(doc, [])
        if claim_matches_fact(c, view, date_band_days=date_band_days)
    ]


def _strata_state(cells: list[str], gates: list[dict]) -> list[dict]:
    """The strata_gates row state for a pole's ``(source_type, language)`` cells.

    T-G1 mandate: every MISSED planted anomaly is annotated with whether a gate row existed
    and passed — otherwise tension recall silently conflates "the engine missed it" with
    "the claims were advisory, so the engine never saw them".
    """
    out = []
    for cell in cells:
        st, _, lang = cell.partition("/")
        matches = [g for g in gates if g.get("source_type") == st and g.get("language") == lang]
        out.append(
            {
                "cell": cell,
                "gate_rows": len(matches),
                "passing": sorted({bool(g.get("passing")) for g in matches}) if matches else None,
                "metrics": sorted({g.get("metric") for g in matches}),
            }
        )
    return out


def score_split_over_merge(bundle: GoldBundle, claims: list[dict]) -> dict:
    """G6 — homonyms and alias variants must resolve to DISTINCT live entity_ids."""
    by_surface: dict[str, set[str]] = collections.defaultdict(set)
    for c in claims:
        by_surface[norm_text(c.get("entity_surface"))].add(c.get("entity_id"))

    rows = []
    false_merges = 0
    for anomaly in bundle.anomalies:
        if anomaly.get("kind") not in ("homonym", "alias_variant"):
            continue
        declared = anomaly.get("entities") or []
        resolved = {}
        for eid in declared:
            names = _entity_names(bundle.entities.get(eid, {}))
            live = set().union(*(by_surface.get(n, set()) for n in names)) if names else set()
            resolved[eid] = sorted(live)
        seen: dict[str, list[str]] = collections.defaultdict(list)
        for eid, live in resolved.items():
            for live_id in live:
                seen[live_id].append(eid)
        collisions = {k: v for k, v in seen.items() if len(v) > 1}
        if collisions:
            false_merges += 1
        rows.append(
            {
                "anomaly_id": anomaly.get("id"),
                "kind": anomaly.get("kind"),
                "declared_entities": declared,
                "resolved_entity_ids": resolved,
                "false_merge": bool(collisions),
                "collisions": collisions,
                "unobserved": [eid for eid, live in resolved.items() if not live],
            }
        )
    observed = [r for r in rows if not r["unobserved"]]
    return {
        "declared_anomalies": len(rows),
        "fully_observed": len(observed),
        "false_merges": false_merges,
        "false_merge_rate_over_observed": (
            round(false_merges / len(observed), 4) if observed else None
        ),
        "detail": rows,
        "note": "invariant 4 — split over merge; false-merge rate must be ≈ 0",
    }


def cross_lingual_probe_inputs(
    bundle: GoldBundle, claims: list[dict]
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """(surfaces per planted twin entity, live entity_ids per surface) — the stage-(a) inputs."""
    by_surface: dict[str, set[str]] = collections.defaultdict(set)
    for c in claims:
        by_surface[norm_text(c.get("entity_surface"))].add(c.get("entity_id"))
    surfaces_by_entity: dict[str, list[str]] = {}
    for anomaly in bundle.anomalies:
        if anomaly.get("kind") != "cross_script_twin":
            continue
        for eid in anomaly.get("entities") or []:
            surfaces_by_entity[eid] = sorted(_entity_names(bundle.entities.get(eid, {})))
    return surfaces_by_entity, {k: sorted(v) for k, v in by_surface.items()}


def measure_stage_a_translit(
    conn,
    surfaces_by_entity: dict[str, list[str]],
    live_by_surface: dict[str, list[str]],
    *,
    top_k: int = 50,
    with_ann_arm: bool = False,
) -> dict:
    """§2.3 stage (a) — blocking-candidate recall, via the resolver's OWN translit arm.

    ``blocking._cross_script_arm`` is **pure trgm SQL** (``entity_aliases`` probed through
    ``alias`` / ``alias_translit`` / ``alias_translit_en`` with ``translit_variants``): it
    needs no embedding, no model call and no write, so stage (a) is measurable read-only.
    That is the whole arm that carries a cross-script twin into a candidate set — the ANN
    arm needs ``km-embed-*`` and is opt-in (``with_ann_arm``), reported separately and
    labelled, because a dead endpoint would otherwise silently zero the number.

    For each planted twin entity we probe every surface and ask whether the OTHER surface's
    live entity appears among the candidates.  Already-merged twins are reported as their own
    class: the question does not arise for them, and counting them as hits would inflate the
    recall of the mechanism under test.
    """
    from km.claims.blocking import _cross_script_arm

    rows = []
    for ws_entity, surfaces in surfaces_by_entity.items():
        live_ids = {s: set(live_by_surface.get(s, [])) for s in surfaces}
        observed = set().union(*live_ids.values()) if live_ids else set()
        if len(observed) < 2:
            rows.append(
                {
                    "worldspec_entity": ws_entity,
                    "status": "already_merged" if observed else "unobserved",
                    "distinct_live_entities": len(observed),
                    "recalled": None,
                }
            )
            continue
        recalled = False
        probes = []
        for surface in surfaces:
            targets = observed - live_ids.get(surface, set())
            if not targets or not live_ids.get(surface):
                continue
            candidates = {
                str(eid) for eid, _score, _dlen in _cross_script_arm(conn, surface, top_k)
            }
            hit = bool(candidates & targets)
            recalled = recalled or hit
            probes.append(
                {"surface": surface, "candidates": len(candidates), "twin_in_candidates": hit}
            )
        rows.append(
            {
                "worldspec_entity": ws_entity,
                "status": "split",
                "distinct_live_entities": len(observed),
                "recalled": recalled,
                "probes": probes,
            }
        )
    split = [r for r in rows if r["status"] == "split"]
    return {
        "arm": "translit (trgm) ONLY — the ANN arm was "
        + (
            "REQUESTED (not implemented in this read-only scorer — result is translit-only)"
            if with_ann_arm
            else "not requested (opt-in, not implemented)"
        ),
        "measured_pairs": len(split),
        "recalled": sum(1 for r in split if r["recalled"]),
        "recall": round(sum(1 for r in split if r["recalled"]) / len(split), 4) if split else None,
        "already_merged": sum(1 for r in rows if r["status"] == "already_merged"),
        "unobserved": sum(1 for r in rows if r["status"] == "unobserved"),
        "top_k": top_k,
        "detail": rows,
        "note": (
            "read-only, no model plane: blocking._cross_script_arm is pure trgm SQL over "
            "entity_aliases. Already-merged twins are excluded from the denominator — the "
            "candidate question does not arise once the merge happened."
        ),
    }


def score_cross_lingual(
    bundle: GoldBundle,
    claims: list[dict],
    review_rows: list[dict],
    stage_a: dict | None = None,
) -> dict:
    """G8 — §2.3's three stages, each with its precondition stated, never collapsed to one number."""
    by_surface: dict[str, set[str]] = collections.defaultdict(set)
    for c in claims:
        by_surface[norm_text(c.get("entity_surface"))].add(c.get("entity_id"))

    merge_refs = []
    for item in review_rows:
        ref = item.get("ref") or {}
        ids = {str(v) for k, v in ref.items() if "entity" in str(k) and isinstance(v, str)}
        for cand in ref.get("candidates") or []:
            if isinstance(cand, dict):
                ids.update(str(v) for k, v in cand.items() if "entity" in str(k))
        merge_refs.append(ids)

    rows = []
    for anomaly in bundle.anomalies:
        if anomaly.get("kind") != "cross_script_twin":
            continue
        for eid in anomaly.get("entities") or []:
            ws_entity = bundle.entities.get(eid, {})
            names = sorted(_entity_names(ws_entity))
            live = {n: sorted(by_surface.get(n, set())) for n in names}
            observed = sorted({x for v in live.values() for x in v})
            merged = len(observed) == 1 and sum(1 for v in live.values() if v) > 1
            reviewed = (
                any(len(set(observed) & ids) >= 2 for ids in merge_refs) if observed else False
            )
            rows.append(
                {
                    "anomaly_id": anomaly.get("id"),
                    "worldspec_entity": eid,
                    "surfaces": names,
                    "live_entity_ids_by_surface": live,
                    "distinct_live_entities": len(observed),
                    "stage_b_review_item_present": reviewed,
                    "stage_c_merged": merged,
                }
            )
    observed_rows = [r for r in rows if r["distinct_live_entities"]]
    return {
        "twin_entities": len(rows),
        "observed": len(observed_rows),
        "stage_a_blocking_candidate_recall": stage_a
        or {
            "status": "NOT_MEASURED",
            "reason": (
                "no database connection was supplied to measure_stage_a_translit(); the arm "
                "itself is pure trgm SQL and IS measurable read-only."
            ),
        },
        "stage_b_review_item_recall": {
            "present": sum(1 for r in observed_rows if r["stage_b_review_item_present"]),
            "of": len(observed_rows),
            "note": "scored on PRESENCE only — review_items.ref.score is not evidence (OI-110)",
            "precondition": "requires km-twin-sweep to have run (installed, historically disabled)",
        },
        "stage_c_post_merge": {
            "merged": sum(1 for r in observed_rows if r["stage_c_merged"]),
            "of": len(observed_rows),
            "precondition": "requires stage (b) AND an adjudication pass",
        },
        "detail": rows,
    }


def _fact_claims(
    fact_id: str,
    doc: str,
    facts_by_id: dict[str, list[FactView]],
    claims_by_doc: dict[str, list[dict]],
    *,
    date_band_days: int,
) -> list[dict]:
    """Live claims on ``doc`` matching planted fact ``fact_id``."""
    views = [f for f in facts_by_id.get(fact_id, []) if f.doc == doc]
    return [
        c
        for c in claims_by_doc.get(doc, [])
        if any(claim_matches_fact(c, v, date_band_days=date_band_days) for v in views)
    ]


def score_near_dupe(
    bundle: GoldBundle,
    doc_id_by_path: dict[str, str],
    tensions: list[dict],
    claim_doc: dict[str, str],
    *,
    claims_by_doc: dict[str, list[dict]] | None = None,
    claims_by_cluster: dict[str, list[dict]] | None = None,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
) -> dict:
    """G7 — the plan's three near-dupe requirements, checked individually.

    Driven by ``gold/neardupe/pairs.jsonl`` (T-W7), which carries the pairing, the
    ``shared_facts`` that must **corroborate**, and the single ``divergent`` fact pair with
    its declared ``expected_tension``:

    1. **ingest** — both members present as 2 distinct documents;
    2. **corroborate, not contradict** — no cross-member tension whose poles trace to a
       SHARED fact's claims on both sides.  Any such tension is a corroboration failure: the
       two documents state the identical value, so a tension between them is manufactured;
    3. **typed divergence** — exactly ONE cross-member tension on the divergent fact pair,
       and its ``ttype`` must equal the declared ``expected_tension``.  "Exactly one tension
       of any type" is not the requirement; a ``scope_mismatch`` where the gold says ``hard``
       is a failure, not a pass.

    Falls back to the worldspec anomaly registry (requirement 1 only, with a warning) when
    the gold tree is absent — the registry has no shared-fact or ttype information.
    """
    claims_by_doc = claims_by_doc or {}
    claims_by_cluster = claims_by_cluster or {}
    facts_by_id = bundle.facts_by_id()

    def _cross_member(base_id: str, variant_id: str) -> list[dict]:
        out = []
        for t in tensions:
            poles = {claim_doc.get(c) for c in (t.get("pole_claims") or [])}
            poles.discard(None)
            if base_id in poles and variant_id in poles:
                out.append(t)
        return out

    rows: list[dict] = []
    degraded = not bundle.neardupe
    gold_rows: list[dict] = bundle.neardupe or [
        {
            "id": a.get("id"),
            "anomaly_id": a.get("id"),
            "base": {"doc": (a.get("docs") or [None, None])[0]},
            "variant": {"doc": (a.get("docs") or [None, None])[1]},
            "shared_facts": [],
            "divergent": {},
            "_registry_fallback": True,
        }
        for a in bundle.anomalies
        if a.get("kind") == "near_dupe"
    ]

    for pair in gold_rows:
        base_doc = (pair.get("base") or {}).get("doc")
        var_doc = (pair.get("variant") or {}).get("doc")
        base_id = doc_id_by_path.get(base_doc)
        var_id = doc_id_by_path.get(var_doc)
        ingested = sum(1 for d in (base_id, var_id) if d)
        two_documents = bool(base_id and var_id and base_id != var_id)
        cross = _cross_member(base_id, var_id) if two_documents else []

        shared_violations = []
        shared_live = 0
        for shared in pair.get("shared_facts") or []:
            fid = shared.get("fact_id")
            base_claims = _fact_claims(
                fid, base_doc, facts_by_id, claims_by_doc, date_band_days=date_band_days
            )
            var_claims = _fact_claims(
                fid, var_doc, facts_by_id, claims_by_doc, date_band_days=date_band_days
            )
            if base_claims and var_claims:
                shared_live += 1
            traced_base = _trace_pole(base_claims, claims_by_cluster)
            traced_var = _trace_pole(var_claims, claims_by_cluster)
            for t in cross:
                poles = set(t.get("pole_claims") or [])
                if traced_base & poles and traced_var & poles:
                    shared_violations.append(
                        {
                            "fact_id": fid,
                            "tension_id": t.get("tension_id"),
                            "ttype": t.get("ttype"),
                        }
                    )
            shared.setdefault("_observed", {})
        divergent = pair.get("divergent") or {}
        base_fact = (divergent.get("base_fact") or {}).get("fact_id")
        var_fact = (divergent.get("variant_fact") or {}).get("fact_id")
        expected_ttype = divergent.get("expected_tension")
        div_base = (
            _fact_claims(
                base_fact, base_doc, facts_by_id, claims_by_doc, date_band_days=date_band_days
            )
            if base_fact
            else []
        )
        div_var = (
            _fact_claims(
                var_fact, var_doc, facts_by_id, claims_by_doc, date_band_days=date_band_days
            )
            if var_fact
            else []
        )
        traced_dbase = _trace_pole(div_base, claims_by_cluster)
        traced_dvar = _trace_pole(div_var, claims_by_cluster)
        divergence_tensions = [
            {"tension_id": t.get("tension_id"), "ttype": t.get("ttype")}
            for t in cross
            if traced_dbase & set(t.get("pole_claims") or [])
            and traced_dvar & set(t.get("pole_claims") or [])
        ]
        poles_live = bool(div_base and div_var)
        typed_ok = (
            len(divergence_tensions) == 1
            and expected_ttype is not None
            and divergence_tensions[0]["ttype"] == expected_ttype
        )
        rows.append(
            {
                "pair_id": pair.get("id"),
                "anomaly_id": pair.get("anomaly_id"),
                "docs": [base_doc, var_doc],
                "documents_ingested": ingested,
                "two_distinct_documents": two_documents,
                "cross_member_tensions": [
                    {"tension_id": t.get("tension_id"), "ttype": t.get("ttype")} for t in cross
                ],
                "n_cross_member_tensions": len(cross),
                "shared_facts_declared": len(pair.get("shared_facts") or []),
                "shared_facts_live_both_sides": shared_live,
                "corroboration_violations": shared_violations,
                "divergence_expected_ttype": expected_ttype,
                "divergence_tensions": divergence_tensions,
                "divergence_poles_live": poles_live,
                "divergence_typed_ok": typed_ok,
                "registry_fallback": bool(pair.get("_registry_fallback")),
            }
        )

    measurable = [r for r in rows if r["divergence_poles_live"]]
    return {
        "pairs": len(rows),
        "source": "worldspec anomaly registry (DEGRADED)"
        if degraded
        else "gold/neardupe/pairs.jsonl",
        "degraded": degraded,
        "requirement_1_both_members_ingested": sum(1 for r in rows if r["two_distinct_documents"]),
        "requirement_2_corroboration": {
            "pairs_declared": sum(1 for r in rows if r["shared_facts_declared"]),
            "pairs_evidential": sum(1 for r in rows if r["shared_facts_live_both_sides"]),
            "violations": sum(len(r["corroboration_violations"]) for r in rows),
            "offending_pairs": [r["pair_id"] for r in rows if r["corroboration_violations"]],
            "note": (
                "only pairs whose shared facts materialized on BOTH sides are evidence — "
                "'no tension between two documents that produced no claims' is not corroboration"
            ),
        },
        "requirement_3_typed_divergence": {
            "measurable_pairs": len(measurable),
            "correct_ttype": sum(1 for r in measurable if r["divergence_typed_ok"]),
            "wrong_ttype": [
                {
                    "pair_id": r["pair_id"],
                    "expected": r["divergence_expected_ttype"],
                    "minted": [t["ttype"] for t in r["divergence_tensions"]],
                }
                for r in measurable
                if r["divergence_tensions"] and not r["divergence_typed_ok"]
            ],
            "silent": [r["pair_id"] for r in measurable if not r["divergence_tensions"]],
            "dark": [r["pair_id"] for r in rows if not r["divergence_poles_live"]],
        },
        "detail": rows,
        "note": (
            "requirement 3 is a TYPED check: exactly one cross-member tension whose ttype "
            "equals the gold's expected_tension. 'dark' pairs (a divergence pole never "
            "materialized) are not evidence either way."
        ),
    }


def score_scope_traps(
    bundle: GoldBundle, outcomes_by_anomaly: dict[str, list[PairOutcome]]
) -> dict:
    """G5 — the scope traps: ``none`` must mint nothing, ``scope_mismatch`` exactly that.

    **A trap is only evidence if its poles were live.**  Deriving "clean" from "no tension
    minted" reports a perfect 20/20 on a database containing zero W2 documents — the failure
    this gate exists to catch, dressed as a pass.  So the verdict comes from the same
    per-pair outcome labels G3 uses, and vacuous / gate-dark traps get their own lines
    instead of being silently counted as successes.

    ``none`` arm:
      * ``clean`` — every gold pair is a ``true-negative`` (poles live, nothing minted).
      * ``vacuous`` — a pole never existed; the trap could not have fired either way.
      * ``gate_dark`` — the poles exist but are advisory, so the engine never saw them.
      * ``minted_anyway`` — a false positive: the discrimination failed.

    ``scope_mismatch`` arm:
      * ``minted_scope_mismatch`` — realized with the right ttype.
      * ``minted_wrong_type`` — realized with the wrong one.
      * ``silent_lit`` — both poles canonical and nothing minted: a REAL engine miss.
      * ``silent_dark`` — gate-dark or vacuous: not a measurement of scope discrimination.
    """
    rows = []
    for anomaly in bundle.anomalies:
        if anomaly.get("kind") != "scope_trap":
            continue
        outs = outcomes_by_anomaly.get(anomaly.get("id"), [])
        outcomes = [o.outcome for o in outs]
        rows.append(
            {
                "anomaly_id": anomaly.get("id"),
                "expected_tension": anomaly.get("expected_tension"),
                "gold_pairs": [o.pair_id for o in outs],
                "outcomes": outcomes,
                "minted_ttypes": sorted({t["ttype"] for o in outs for t in o.tensions}),
                "has_gold_pairs": bool(outs),
                "all_true_negative": bool(outs) and all(o == "true-negative" for o in outcomes),
                "any_vacuous": any(o == "vacuous" for o in outcomes),
                "any_gate_dark": any(o == "gate-dark" for o in outcomes),
                "any_false_positive": any(o == "false-positive" for o in outcomes),
                "any_realized": any(o == "realized" for o in outcomes),
                "any_realized_wrong_type": any(o == "realized-wrong-type" for o in outcomes),
                "all_engine_miss": bool(outs) and all(o == "engine-miss" for o in outcomes),
            }
        )
    none_arm = [r for r in rows if r["expected_tension"] == "none"]
    mismatch_arm = [r for r in rows if r["expected_tension"] == "scope_mismatch"]

    def _ids(subset, pred):
        return [r["anomaly_id"] for r in subset if pred(r)]

    none_clean = _ids(none_arm, lambda r: r["all_true_negative"])
    none_fp = _ids(none_arm, lambda r: r["any_false_positive"])
    none_vacuous = _ids(none_arm, lambda r: r["any_vacuous"] and not r["any_false_positive"])
    none_dark = _ids(
        none_arm,
        lambda r: r["any_gate_dark"] and not r["any_false_positive"] and not r["any_vacuous"],
    )
    mismatch_right = _ids(mismatch_arm, lambda r: r["any_realized"])
    mismatch_wrong = _ids(
        mismatch_arm, lambda r: r["any_realized_wrong_type"] and not r["any_realized"]
    )
    mismatch_silent_lit = _ids(mismatch_arm, lambda r: r["all_engine_miss"])
    mismatch_silent_dark = _ids(
        mismatch_arm,
        lambda r: (r["any_gate_dark"] or r["any_vacuous"] or not r["has_gold_pairs"])
        and not (r["any_realized"] or r["any_realized_wrong_type"]),
    )
    evidential_none = len(none_clean) + len(none_fp)
    evidential_mismatch = len(mismatch_right) + len(mismatch_wrong) + len(mismatch_silent_lit)
    return {
        "traps": len(rows),
        "none_arm": {
            "traps": len(none_arm),
            "evidential": evidential_none,
            "clean": len(none_clean),
            "minted_anyway": none_fp,
            "vacuous": none_vacuous,
            "gate_dark": none_dark,
            "no_gold_pairs": _ids(none_arm, lambda r: not r["has_gold_pairs"]),
        },
        "discrimination_arm": {
            "traps": len(mismatch_arm),
            "evidential": evidential_mismatch,
            "minted_scope_mismatch": len(mismatch_right),
            "minted_wrong_type": [
                {"anomaly_id": r["anomaly_id"], "minted": r["minted_ttypes"]}
                for r in mismatch_arm
                if r["anomaly_id"] in set(mismatch_wrong)
            ],
            "silent_lit": mismatch_silent_lit,
            "silent_dark": mismatch_silent_dark,
        },
        "note": (
            "'clean' means every gold pair was a TRUE-NEGATIVE (poles live, nothing minted). "
            "Traps whose poles were absent or advisory are counted as vacuous/gate-dark, NOT "
            "as passes — 'no tension minted' on an empty database is not discrimination."
        ),
        "detail": rows,
    }


# ---------------------------------------------------------------------------
# markdown rendering
# ---------------------------------------------------------------------------
def _cell(value: Any) -> str:
    """Escape a value for a markdown table cell.

    Entity names in this corpus really do contain ``|``, backticks and newlines (the OI-158
    section prints raw canonical names); an unescaped one silently breaks the table it is
    reporting, which is the one place a scorecard must not lie.
    """
    if value is None:
        return ""
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def _code(value: Any) -> str:
    """Inline-code a value, widening the fence when the value itself contains a backtick."""
    s = str(value)
    fence = "``" if "`" in s else "`"
    pad = " " if "`" in s else ""
    return f"{fence}{pad}{s}{pad}{fence}"


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for r in rows:
        out.append("| " + " | ".join(_cell(v) for v in r) + " |")
    return "\n".join(out)


def render_markdown(report: dict) -> str:
    """The human scorecard section — one table per gate."""
    g = report["gates"]
    d = report["detections"]
    c = report["censuses"]
    lines: list[str] = []
    add = lines.append

    add(f"## T-G1 — run-gold scorecard ({report['generated_at']})")
    add("")
    add(
        f"`score_run_gold.py` v{report['tool_version']} · database `{report['database']}` "
        f"· READ-ONLY · worldspec `{report['inputs']['worldspec']}`"
    )
    add("")
    add(
        "> **Trust levels.** Every number in the gate tables below is **T1 / CONSTRUCTED** "
        "(synthetic-by-construction; failure mode = generator bug). The detection and census "
        "sections are **T0 / NONE** — corpus diagnostics with no gold; count and describe, "
        "never score."
    )
    add("")
    add(
        "> **D-12 — synthetic and real are never pooled.** W2 recall is an *upper bound* on "
        "real-corpus recall, not an estimate of it. The `real` arm below carries counts only; "
        "it has no gold."
    )
    add("")

    integrity = report.get("gold_suite_integrity") or []
    if integrity:
        add("### Gold integrity — is this score tied to a pinned gold revision? (OI-177)")
        add("")
        add(
            _md_table(
                ["suite", "declared", "recomputed", "match", "status"],
                [
                    [
                        row["suite"],
                        _code((row.get("content_hash_declared") or "—")[:16]),
                        _code((row.get("content_hash_recomputed") or "—")[:16]),
                        row.get("content_hash_match"),
                        row.get("status"),
                    ]
                    for row in integrity
                ],
            )
        )
        add("")
        for row in integrity:
            if row.get("warning"):
                add(f"* ⚠ {row['warning']}")
        if any(row.get("warning") for row in integrity):
            add("")

    arms = report["arms"]
    add("### Corpus arms (never pooled)")
    add("")
    add(
        _md_table(
            ["arm", "documents", "claims", "advisory claims", "note"],
            [
                [
                    name,
                    a["documents"],
                    a["claims"],
                    a["advisory_claims"],
                    a["note"],
                ]
                for name, a in arms.items()
            ],
        )
    )
    add("")

    r = g["G1_extraction_recall"]
    add("### G1 — planted-fact recall (synthetic arm only)")
    add("")
    o = r["overall"]
    add(
        _md_table(
            ["denominator", "planted", "recovered", "recall"],
            [
                [
                    "per fact (plan §2.1 headline)",
                    o["per_fact"]["planted"],
                    o["per_fact"]["recovered"],
                    o["per_fact"]["recall"],
                ],
                [
                    "per (fact, document)",
                    o["per_fact_doc"]["planted"],
                    o["per_fact_doc"]["recovered"],
                    o["per_fact_doc"]["recall"],
                ],
                [
                    "per fact, minus known gold defects",
                    o["per_fact_adjusted"]["planted"],
                    o["per_fact_adjusted"]["recovered"],
                    o["per_fact_adjusted"]["recall"],
                ],
            ],
        )
    )
    add("")
    add(
        _md_table(
            ["stratum", "planted (fact×doc)", "recovered", "recall"],
            [[k, v["planted"], v["recovered"], v["recall"]] for k, v in r["by_stratum"].items()],
        )
    )
    add("")
    xl = r["cross_language_slice"]
    add(
        _md_table(
            ["slice", "planted", "recovered", "recall"],
            [
                [
                    "cross-language facts",
                    *[xl["cross_language_facts"][k] for k in ("planted", "recovered", "recall")],
                ],
                [
                    "single-language facts",
                    *[xl["single_language_facts"][k] for k in ("planted", "recovered", "recall")],
                ],
            ],
        )
    )
    add("")
    add(
        _md_table(
            ["document class", "count", "meaning"],
            [
                [
                    "not in DB",
                    len(r["documents_not_in_db"]),
                    "never ingested, or no sha256 join (see warnings)",
                ],
                [
                    "ingested, zero claims",
                    len(r["documents_ingested_zero_claims"]),
                    "IN the database and produced nothing — quarantine / parse / extract failure",
                ],
            ],
        )
    )
    add("")

    ka = r.get("known_adjustments") or {}
    if ka.get("applied"):
        add("")
        add(
            _md_table(
                ["known adjustment", "fact", "stratum", "effect", "stale?"],
                [
                    [a["id"], a["fact_id"], a["stratum"], a["effect"], a["stale"]]
                    for a in ka["applied"]
                ],
            )
        )
        add("")
        add(
            "These facts are excluded from `per_fact_adjusted` ONLY — the raw `per_fact` number "
            "above still counts them. A `stale=True` row means the defect was fixed and the "
            "adjustment must be retired."
        )
    add("")

    env = g["G1b_envelope_metric"]
    add(
        f"Envelope metric (A1, separate from headline `value_norm` accuracy): "
        f"{env['facts_whose_claims_carry_any_envelope']}/{env['planted_envelope_facts']} planted "
        f"envelope facts produced a `{{min,max}}` claim. v1 emits none — **0 is expected-dark, "
        f"not a recall defect**."
    )
    add("")

    p = g["G2_extraction_precision"]
    add("### G2 — extraction precision (closed world, sterility carve-out)")
    add("")
    if p.get("precondition_unmet"):
        add(f"🚨 **{p['precondition_warning']}**")
        add("")
    add(
        _md_table(
            [
                "denominator",
                "matched planted",
                "grounded not matched",
                "spurious",
                "precision",
                "carved out (scaffold-grounded)",
            ],
            [
                [
                    p["denominator"],
                    p["matched_planted"],
                    p["grounded_not_matched"],
                    p["spurious"],
                    p["precision"],
                    p["carved_out_declared_scaffold"],
                ]
            ],
        )
    )
    add("")
    pct = p["carved_volume_pct_of_denominator"]
    add(
        f"**Carved volume: {p['carved_out_declared_scaffold']} claims = "
        f"{'n/a (empty denominator)' if pct is None else f'{pct}%'} of the synthetic precision "
        f"denominator** (reasons: {json.dumps(p['carve_reasons'])}). Published so the "
        "declare-everything incentive stays visible and auditable."
    )
    add("")
    n_unseen = p.get("declared_but_never_seen_count", len(p["declared_but_never_seen"]))
    add(
        f"**Declared but never seen: {n_unseen} "
        "enumerated `expected_scaffold_claims` entries the extractor never produced** "
        "(OI-174). This is the *other* direction of the enumeration cross-check and belongs "
        "beside the carve numbers: a declaration nobody emitted is either a stale enumeration "
        "or a recall gap on scaffold text, and it silently shrinks the carve."
    )
    add("")
    if p["declared_but_never_seen"]:
        add(
            _md_table(
                ["document", "declaration"],
                [
                    [row["doc"], _code(str(row["declaration"])[:120])]
                    for row in p["declared_but_never_seen"][:20]
                ],
            )
        )
        add("")
    add(f"Carve semantics: {p['carve_semantics']}")
    add("")
    lb = p["leak_budget"]
    add("**D-A2 sterile-leak budget** — `" + lb["formula"] + "`")
    add("")
    add(
        _md_table(
            [
                "K (claims)",
                "x (of D)",
                "D",
                "budget",
                "binding",
                "observed leaks",
                "templates",
                "verdict",
            ],
            [
                [
                    lb["K_claims"],
                    lb["x_fraction_of_denominator"],
                    lb["denominator"],
                    round(lb["budget_claims"], 2),
                    lb["binding_term"],
                    lb["observed_leak_claims"],
                    lb["templates_leaking"],
                    "VOID" if lb["tripped"] else "within budget",
                ]
            ],
        )
    )
    add("")
    if not p.get("precondition_unmet") and p.get("precondition_warning"):
        add(f"⚠ {p['precondition_warning']}")
        add("")
    if p["sterile_leaks_by_template"]:
        add("Sterile-template leaks, itemized (charged to precision either way):")
        add("")
        add(
            _md_table(
                ["template", "leaked claims"],
                sorted(p["sterile_leaks_by_template"].items(), key=lambda kv: -kv[1])[:20],
            )
        )
        add("")
    add(f"Cross-check semantics: {p['cross_check_semantics']}")
    add("")
    if p["carved_matching_no_declaration"]:
        add(
            f"⚠ {len(p['carved_matching_no_declaration'])} carved claim(s) ground in NARRATIVE "
            "prose but match no enumerated `expected_scaffold_claims` entry — the enumeration "
            "is under-specified (authorable, therefore a real gap)."
        )
        add("")
    if p["expected_carve_only"]:
        add(
            f"{len(p['expected_carve_only'])} carved claim(s) ground only in title/heading/"
            "chat-prefix scaffold — `expected_carve_only`, unauthorable under the G-E gate, "
            "so not a warning."
        )
        add("")
    if p["documents_without_a_sterility_declaration"]:
        add(
            f"⚠ {len(p['documents_without_a_sterility_declaration'])} documents carry claims but "
            "have **no sterility declaration** — their claims are in the denominator undeclared "
            "(§2.1.1(b): silence is not an option)."
        )
        add("")

    t = g["G3_contradiction_gold"]
    h = t["headline"]
    add("### G3 — contradiction gold: realized / gate-dark / engine-miss")
    add("")
    add(
        _md_table(
            [
                "pairs",
                "recall (overall)",
                "recall (gate-lit only)",
                "gate-dark",
                "engine-miss",
                "realized wrong type",
            ],
            [
                [
                    h["pairs"],
                    h["recall_overall"],
                    h["recall_gate_lit_only"],
                    h["gate_dark_count"],
                    h["engine_miss_count"],
                    h["realized_wrong_type_count"],
                ]
            ],
        )
    )
    add("")
    add("`recall_gate_lit_only` is the engine's true recall. A recall number that cannot separate")
    add("engine-miss from gate-darkness is not a measurement of the engine.")
    add("")
    n = t["negatives"]
    add(
        _md_table(
            ["negative pairs", "true-negative", "false-positive", "vacuous"],
            [
                [
                    n["pairs"],
                    n["outcomes"].get("true-negative", 0),
                    n["outcomes"].get("false-positive", 0),
                    n["outcomes"].get("vacuous", 0),
                ]
            ],
        )
    )
    add("")

    i = t["extractor_inert_slice"]
    add("### G4 — `extractor-inert (OI-20)` slice — **EXPECTED-DARK, zero is not a defect**")
    add("")
    add(
        _md_table(
            ["planted bounds pairs", "realized", "gate-dark", "engine-miss", "ALARMS"],
            [
                [
                    i["pairs"],
                    i["outcomes"].get("realized", 0),
                    i["outcomes"].get("gate-dark", 0),
                    i["outcomes"].get("engine-miss", 0),
                    len(i["alarms"]),
                ]
            ],
        )
    )
    add("")
    hist = i["ttype_histogram_all_tensions_on_planted_bounds_pairs"]
    add(
        "ttype histogram of ALL tensions minted on planted bounds pairs: "
        + (json.dumps(hist) if hist else "`{}` (none)")
    )
    if i["alarms"]:
        add("")
        add(
            "🚨 **ALARM** — a `hard` tension minted on a planted bounds pair (possible modality-matrix regression):"
        )
        for a in i["alarms"]:
            add(f"  - `{a['pair_id']}` → {a['tensions']}")
    add("")
    add(
        "Expected under v1: `semantic_advisory` / `requirement_gap`. Mis-typed mints are excluded "
        "from headline tension-precision FP **only because** this histogram reports them."
    )
    add("")

    tp = g["G3b_tension_precision"]
    add("### G3b — tension precision on the W2 closed world (D-A3)")
    add("")
    if tp["dark"]:
        add(
            "**DARK — no W2-internal tensions exist** (the arm has no claims). Zero W2 "
            "tensions is *not* zero false positives; the rate is `null`, not `0.0`."
        )
        add("")
    add(
        _md_table(
            [
                "W2-internal tensions",
                "planted-realized",
                "expected-class",
                "scaffold-carved",
                "**unplanted-FP**",
                "FP rate",
            ],
            [
                [
                    tp["w2_internal_tensions"],
                    tp["classes"].get("planted-realized", 0),
                    tp["classes"].get("expected-class", 0),
                    tp["classes"].get("scaffold-carved", 0),
                    tp["unplanted_false_positives"],
                    tp["unplanted_fp_rate"],
                ]
            ],
        )
    )
    add("")
    if tp["scaffold_carved"]:
        add("Scaffold-carved tensions, itemized:")
        add("")
        add(
            _md_table(
                ["tension", "ttype", "pole docs", "scaffold pole quote"],
                [
                    [
                        r["tension_id"],
                        r["ttype"],
                        " · ".join(r["pole_docs"]),
                        (
                            r["scaffold_carved_poles"][0]["quote"]
                            if r["scaffold_carved_poles"]
                            else ""
                        ),
                    ]
                    for r in tp["scaffold_carved"][:15]
                ],
            )
        )
        add("")
    if tp["audit_cross_check_alarms"]:
        add(
            "🚨 **AUDIT CROSS-CHECK ALARM — scaffold↔fact collision observed at run time.** "
            "A scaffold-carved tension's OTHER pole matches a planted fact: this is precisely "
            "what the D-A3 hand audit of declared-template prose exists to prevent. Carved, "
            "but never silent."
        )
        add("")
        add(
            _md_table(
                ["tension", "ttype", "scaffold pole", "planted-fact pole(s)"],
                [
                    [
                        a["tension_id"],
                        a["ttype"],
                        a["scaffold_pole"]["quote"],
                        ", ".join(a["planted_fact_poles"]),
                    ]
                    for a in tp["audit_cross_check_alarms"]
                ],
            )
        )
        add("")
    if tp["sterile_template_poles"]:
        add(
            f"{len(tp['sterile_template_poles'])} tension pole(s) are scaffold-grounded on "
            "**sterile** templates — itemized here and counted toward the D-A2 leak budget."
        )
        add("")

    s = g["G5_scope_discrimination"]
    add("### G5 — scope discrimination")
    add("")
    na, da = s["none_arm"], s["discrimination_arm"]
    add(
        _md_table(
            [
                "arm",
                "traps",
                "evidential",
                "clean / correct",
                "wrong",
                "silent-lit",
                "not evidence",
            ],
            [
                [
                    "none (must mint nothing)",
                    na["traps"],
                    na["evidential"],
                    na["clean"],
                    len(na["minted_anyway"]),
                    "—",
                    f"{len(na['vacuous'])} vacuous / {len(na['gate_dark'])} gate-dark",
                ],
                [
                    "scope_mismatch (must mint exactly that)",
                    da["traps"],
                    da["evidential"],
                    da["minted_scope_mismatch"],
                    len(da["minted_wrong_type"]),
                    len(da["silent_lit"]),
                    f"{len(da['silent_dark'])} dark",
                ],
            ],
        )
    )
    add("")
    add(
        "**`evidential` is the real denominator.** A trap whose poles never materialized is "
        "`vacuous`, not clean — 'no tension minted' on a database with no W2 documents is not "
        "scope discrimination."
    )
    add("")

    m = g["G6_split_over_merge"]
    add("### G6 — split-over-merge (invariant 4)")
    add("")
    add(
        _md_table(
            ["declared anomalies", "fully observed", "false merges", "false-merge rate"],
            [
                [
                    m["declared_anomalies"],
                    m["fully_observed"],
                    m["false_merges"],
                    m["false_merge_rate_over_observed"],
                ]
            ],
        )
    )
    add("")

    nd = g["G7_near_dupe"]
    add(f"### G7 — near-dupe behaviour (source: {nd['source']})")
    add("")
    r2, r3 = nd["requirement_2_corroboration"], nd["requirement_3_typed_divergence"]
    add(
        _md_table(
            ["requirement", "measured", "of", "failures"],
            [
                [
                    "1 — both members ingested as 2 documents",
                    nd["requirement_1_both_members_ingested"],
                    nd["pairs"],
                    nd["pairs"] - nd["requirement_1_both_members_ingested"],
                ],
                [
                    "2 — shared facts corroborate (no cross-member tension)",
                    r2["pairs_evidential"] - len(r2["offending_pairs"]),
                    r2["pairs_evidential"],
                    f"{r2['violations']} violation(s); "
                    f"{r2['pairs_declared'] - r2['pairs_evidential']} pair(s) dark",
                ],
                [
                    "3 — divergence mints exactly one tension OF THE EXPECTED TYPE",
                    r3["correct_ttype"],
                    r3["measurable_pairs"],
                    f"{len(r3['wrong_ttype'])} wrong-type / {len(r3['silent'])} silent / "
                    f"{len(r3['dark'])} dark",
                ],
            ],
        )
    )
    add("")

    x = g["G8_cross_lingual"]
    sa = x["stage_a_blocking_candidate_recall"]
    add("### G8 — cross-lingual (three stages, never collapsed)")
    add("")
    add(
        _md_table(
            ["stage", "measured", "of", "precondition"],
            [
                [
                    "(a) blocking-candidate recall",
                    sa.get("recalled", sa.get("status")),
                    sa.get("measured_pairs", "—"),
                    sa.get("arm", sa.get("reason", ""))[:90],
                ],
                [
                    "(b) review-item recall (presence only)",
                    x["stage_b_review_item_recall"]["present"],
                    x["stage_b_review_item_recall"]["of"],
                    x["stage_b_review_item_recall"]["precondition"],
                ],
                [
                    "(c) post-merge",
                    x["stage_c_post_merge"]["merged"],
                    x["stage_c_post_merge"]["of"],
                    x["stage_c_post_merge"]["precondition"],
                ],
            ],
        )
    )
    add("")

    add("### OI-156 — recurring-event false-merge detection (T0, corpus-wide diagnostic)")
    add("")
    dd = d["oi156_date_dissonance"]
    add(
        f"**Query 1 — `(entity, date-attribute)` cross-doc dissonance, EVENT-TYPE GATED** ({dd['tier1_count']} tier-1 flags)"
    )
    add("")
    add(
        _md_table(
            ["entity", "type", "status", "attribute", "docs", "years", "span", "claims"],
            [
                [
                    r["canonical_name"],
                    r["entity_type"],
                    r["entity_status"],
                    r["attribute"],
                    r["n_docs"],
                    f"{r['min_year']}–{r['max_year']}",
                    r["year_span"],
                    r["n_claims"],
                ]
                for r in dd["tier1_cross_document"][:15]
            ],
        )
        if dd["tier1_cross_document"]
        else "_no tier-1 flags_"
    )
    add("")
    add(
        f"Tier-2 (intra-document, advisory): {dd['tier2_count']} flags. The event-type gate is not optional — dropping it collapses precision to 33%."
    )
    add("")
    ab = d["oi156_ann_boilerplate"]
    add(f"**Query 2 — supplementary ANN-boilerplate scan** ({ab['flagged_count']} flags, advisory)")
    add("")
    add(
        _md_table(
            ["entity", "type", "surfaces", "claims", "minority share", "max similarity"],
            [
                [
                    r["canonical_name"],
                    r["entity_type"],
                    r["n_surfaces"],
                    r["total_claims"],
                    r["minority_share"],
                    r["max_similarity"],
                ]
                for r in ab["flagged"][:15]
            ],
        )
        if ab["flagged"]
        else "_no flags_"
    )
    add("")

    ds = d["oi158_designator_splits"]
    add("### OI-158 — normalized-duplicate designator splits (T0, decision pending)")
    add("")
    add(
        _md_table(
            ["class", "groups", "entities", "claims"],
            [
                [
                    "near-surface (OI-158)",
                    ds["near_surface_groups"],
                    ds["near_surface_entities"],
                    ds["near_surface_claims"],
                ],
                [
                    "exact duplicate (OI-90)",
                    ds["exact_duplicate_groups"],
                    ds["exact_duplicate_entities"],
                    "—",
                ],
            ],
        )
    )
    add("")
    if ds["top_near_surface"]:
        add(
            _md_table(
                ["normalized key", "entities", "claims", "canonical names"],
                [
                    [
                        r["normalized_key"],
                        r["n_entities"],
                        r["claims"],
                        " · ".join(_code(m["canonical_name"]) for m in r["members"][:4]),
                    ]
                    for r in ds["top_near_surface"][:12]
                ],
            )
        )
    add("")

    tc = c["oi149_surface_tail"]
    add("### OI-149 — entity-surface census (measure the hard-id fix against the ≥5-surface tail)")
    add("")
    add(f"max surfaces on any entity: **{tc['max_surfaces_per_entity']}**")
    add("")
    add(
        _md_table(
            ["distinct surfaces", "entities", "claims", "with part_no"],
            [
                [k, v["entities"], v["claims"], v["with_part_no"]]
                for k, v in tc["histogram_by_distinct_surfaces"].items()
            ],
        )
    )
    add("")
    add(
        f"**≥{tc['tail_min_surfaces']}-surface tail: {tc['tail_entities']} entities / "
        f"{tc['tail_claims']} claims ({tc['tail_with_part_no']} carry `part_no`).** This tail — not "
        "total surface collapse — is the denominator for the hard-id fix."
    )
    add("")

    pg = c["oi26_pages"]
    add("### OI-26 — page census (counted from `page_revisions`, never `pages`)")
    add("")
    add(
        _md_table(
            ["kind", "pages rows", "pages WITH revisions (published)", "revisions"],
            [
                [r["kind"], r["pages_rows"], r["pages_with_revisions"], r["revisions"]]
                for r in pg["by_kind"]
            ],
        )
        if pg["by_kind"]
        else "_no pages_"
    )
    add("")
    add("A `km.pages` row with zero `page_revisions` is an **unpublished** page (OI-26).")
    add("")

    if report["warnings"]:
        add("### Warnings")
        add("")
        for w in report["warnings"]:
            add(f"- {w}")
        add("")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="T-G1 — score a run against the W2 machine gold (READ-ONLY).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    # NB: the default is resolved in main(), not here — argparse's help would otherwise print
    # the DSN, password and all, into anyone's terminal and any pasted transcript.
    ap.add_argument("--dsn", default=None, help="database URL (default: $KM_DATABASE_URL)")
    ap.add_argument(
        "--worldspec",
        type=Path,
        default=REPO_ROOT / "eval/synthetic-run/worldspec-w2.json",
    )
    ap.add_argument("--gold-dir", type=Path, default=REPO_ROOT / "eval/synthetic-run/gold")
    ap.add_argument("--manifest", type=Path, default=None, help="generator sha256 manifest")
    ap.add_argument(
        "--manifest-fragments",
        default="eval/synthetic-run/manifest-fragments/*.json",
        help="glob of T-M1 manifest fragments (worldspec_doc_path → sha256); '' disables",
    )
    ap.add_argument("--out-dir", type=Path, default=REPO_ROOT / "eval/reports/session-20/tg1")
    ap.add_argument(
        "--format",
        default="json+md",
        choices=["json", "md", "json+md"],
        help="which artifacts to emit",
    )
    ap.add_argument("--tail-min-surfaces", type=int, default=5, help="OI-149 tail threshold")
    ap.add_argument(
        "--sterile-leak-budget-claims",
        type=int,
        default=STERILE_LEAK_BUDGET_CLAIMS,
        metavar="K",
        help="D-A2 leak budget: claim floor K (interim default, pending D-E + owner ratification)",
    )
    ap.add_argument(
        "--sterile-leak-budget-frac",
        type=float,
        default=STERILE_LEAK_BUDGET_FRAC,
        metavar="X",
        help=(
            "D-A2 leak budget: scale-proportional floor x of the synthetic precision "
            "denominator. Void iff leaks > max(K, x·D)"
        ),
    )
    ap.add_argument(
        "--with-ann-arm",
        action="store_true",
        help=(
            "annotate the report that the ANN blocking arm was requested — the probe itself "
            "is NOT implemented in this read-only scorer (it would need a live km-embed-* "
            "endpoint); stage (a) is always translit-arm-only"
        ),
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    args.dsn = args.dsn or os.environ.get("KM_DATABASE_URL")
    if not args.dsn:
        print("no DSN: pass --dsn or set KM_DATABASE_URL", file=sys.stderr)
        return 2

    fragments = sorted(Path().glob(args.manifest_fragments)) if args.manifest_fragments else []
    if args.manifest_fragments and not fragments:
        fragments = sorted(REPO_ROOT.glob(args.manifest_fragments))
    bundle = load_gold(args.worldspec, args.gold_dir, args.manifest, fragments)

    # OI-177 — refuse to score against gold that moved OR that carries no pin at all.
    # Checked BEFORE the database is touched: a report produced from drifted gold is worse
    # than no report, because every number in it looks pinned. `undeclared` (sterility,
    # OI-174) and a wholly absent suite are warnings; `mismatch` and `unpinned` are stops.
    stops = gold_integrity_stops(bundle.gold_suite_integrity)
    if stops:
        print(
            "GOLD INTEGRITY FAILURE — refusing to score (OI-177). No number below could be "
            "tied to a gold revision:",
            file=sys.stderr,
        )
        for row in stops:
            if row["status"] == "mismatch":
                print(
                    f"  suite {row['suite']}: DRIFT — declared {row['content_hash_declared']} "
                    f"!= recomputed {row['content_hash_recomputed']}  ({row['suite_dir']})",
                    file=sys.stderr,
                )
            else:
                print(
                    f"  suite {row['suite']}: UNPINNED — {row['warning']}",
                    file=sys.stderr,
                )
        print(
            "Re-emit the suite (its generator writes content_hash) or restore the gold, "
            "then re-run.",
            file=sys.stderr,
        )
        return 3

    band = _date_band_days()

    from sqlalchemy import text as _sql_text

    engine = _connect(args.dsn)
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        conn.execute(_sql_text("SET default_transaction_read_only = on"))
        documents = _rows(conn, SQL_DOCUMENTS)
        doc_by_sha = {d["sha256"]: d for d in documents}
        w2_docs = [d for d in documents if d["sha256"] in bundle.sha_to_path]
        w2_doc_ids = [d["doc_id"] for d in w2_docs]
        claims = _rows(conn, SQL_CLAIMS_FOR_DOCS, doc_ids=w2_doc_ids) if w2_doc_ids else []
        census = _rows(conn, SQL_CLAIM_CENSUS)
        tensions = _rows(conn, SQL_TENSIONS)
        gates = _rows(conn, SQL_STRATA_GATES)
        surfaces = _rows(conn, SQL_ENTITY_SURFACES)
        active_entities = _rows(conn, SQL_OI158_ACTIVE_ENTITIES)
        review_rows = _rows(conn, SQL_REVIEW_ENTITY_MERGE)
        pages = _rows(conn, SQL_PAGE_CENSUS)
        date_rows = _rows(conn, SQL_OI156_DATE_CLAIMS, event_types=list(EVENT_ENTITY_TYPES))
        ann_rows = _rows(conn, SQL_OI156_ANN_BOILERPLATE)
        surfaces_by_entity, live_by_surface = cross_lingual_probe_inputs(bundle, claims)
        try:
            stage_a = measure_stage_a_translit(
                conn, surfaces_by_entity, live_by_surface, with_ann_arm=args.with_ann_arm
            )
        except Exception as exc:  # the arm is SQL, but a schema drift must not kill the report
            stage_a = {"status": "ERROR", "reason": f"{type(exc).__name__}: {exc}"}
            bundle.warnings.append(f"stage (a) translit probe failed: {exc}")
        if args.with_ann_arm:
            bundle.warnings.append(
                "--with-ann-arm was requested; the ANN arm needs a live km-embed-* endpoint and "
                "is NOT implemented in this read-only scorer — stage (a) remains translit-only."
            )
    engine.dispose()

    # ---- joins -----------------------------------------------------------
    doc_path_by_id = {}
    doc_id_by_path = {}
    for sha, path in bundle.sha_to_path.items():
        d = doc_by_sha.get(sha)
        if d:
            doc_path_by_id[d["doc_id"]] = path
            doc_id_by_path.setdefault(path, d["doc_id"])
    claims_by_doc: dict[str, list[dict]] = collections.defaultdict(list)
    for c in claims:
        path = doc_path_by_id.get(c["doc_id"])
        if path:
            claims_by_doc[path].append(c)
    claims_by_cluster: dict[str, list[dict]] = collections.defaultdict(list)
    for c in claims:
        if c.get("cluster_id"):
            claims_by_cluster[c["cluster_id"]].append(c)
    claim_doc = {c["claim_id"]: c["doc_id"] for c in claims}

    # ---- gates -----------------------------------------------------------
    recall = score_extraction_recall(
        bundle.facts,
        claims_by_doc,
        ingested_paths=set(doc_id_by_path),
        date_band_days=band,
    )
    envelope = score_envelope_metric(bundle.facts, claims_by_doc, date_band_days=band)
    precision = score_extraction_precision(
        claims_by_doc,
        bundle.facts,
        bundle.sterility,
        bundle.scaffold_text,
        scaffold_units=bundle.scaffold_units,
        date_band_days=band,
        doc_meta=bundle.doc_meta,
        leak_budget_claims=args.sterile_leak_budget_claims,
        leak_budget_frac=args.sterile_leak_budget_frac,
    )
    if precision.get("precondition_warning"):
        bundle.warnings.append(precision["precondition_warning"])
    grounding = scaffold_grounding(
        claims_by_doc, bundle.sterility, bundle.scaffold_text, bundle.scaffold_units
    )

    outcomes: list[PairOutcome] = []
    for pair in bundle.pairs:
        pole_a = _gold_pole_claims(pair.get("a") or {}, claims_by_doc, date_band_days=band)
        pole_b = _gold_pole_claims(pair.get("b") or {}, claims_by_doc, date_band_days=band)
        traced_a = _trace_pole(pole_a, claims_by_cluster)
        traced_b = _trace_pole(pole_b, claims_by_cluster)
        linking = [
            t
            for t in tensions
            if traced_a & set(t.get("pole_claims") or [])
            and traced_b & set(t.get("pole_claims") or [])
        ]
        expected_cells = {}
        for side in ("a", "b"):
            pole = pair.get(side) or {}
            meta = bundle.doc_meta.get(pole.get("doc"), {})
            st = pole.get("source_type") or meta.get("source_type")
            lang = meta.get("language")
            if st and lang:
                expected_cells[side] = f"{st}/{lang}"
        outcome = classify_gold_pair(pair, pole_a, pole_b, linking, expected_cells=expected_cells)
        for side in ("a", "b"):
            outcome.pole_states[side]["strata_gates"] = _strata_state(
                outcome.pole_states[side]["cells"], gates
            )
        outcomes.append(outcome)

    outcomes_by_anomaly: dict[str, list[PairOutcome]] = collections.defaultdict(list)
    for o in outcomes:
        if o.anomaly_id:
            outcomes_by_anomaly[o.anomaly_id].append(o)

    contradiction = summarize_pair_outcomes(outcomes)

    matched_fact_claim_ids = {
        cid
        for doc, doc_claims in claims_by_doc.items()
        for c in doc_claims
        for cid in [c["claim_id"]]
        if any(claim_matches_fact(c, f, date_band_days=band) for f in bundle.facts if f.doc == doc)
    }
    tension_precision = score_tension_precision(
        tensions,
        {c["claim_id"]: c for c in claims},
        {d["doc_id"] for d in w2_docs},
        outcomes,
        bundle.anomalies,
        grounding,
        doc_path_by_id,
        matched_fact_claim_ids=matched_fact_claim_ids,
    )
    for alarm in tension_precision["audit_cross_check_alarms"]:
        bundle.warnings.append(f"G3b {alarm['alarm']} (tension {alarm['tension_id']})")

    arms = pool_guard(
        {
            "synthetic": {
                "documents": len(w2_docs),
                "documents_expected": len(bundle.sha256_by_path),
                "claims": len(claims),
                "advisory_claims": sum(1 for c in claims if c.get("advisory")),
                "note": "W2 closed world — T1 gold. Recall here is an UPPER BOUND on real recall.",
            },
            "real": {
                "documents": len(documents) - len(w2_docs),
                "documents_expected": None,
                "claims": sum(r["claims"] for r in census) - len(claims),
                "advisory_claims": sum(r["claims"] for r in census if r["advisory"])
                - sum(1 for c in claims if c.get("advisory")),
                "note": "T0 — no gold exists; count and describe, never score (D-12: never pooled).",
            },
        }
    )

    report = {
        "tool": "score_run_gold",
        "tool_version": TOOL_VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "database": args.dsn.rsplit("/", 1)[-1],
        "read_only": True,
        "date_band_days": band,
        "inputs": {
            "worldspec": str(args.worldspec),
            "gold_dir": str(args.gold_dir),
            # Per-(fact,doc) rows — NOT the per-fact headline denominator (450); see
            # recall.overall.per_fact vs per_fact_doc and never quote one as the other.
            "planted_fact_doc_rows": len(bundle.facts),
            "gold_pairs": len(bundle.pairs),
            "sterility_templates": len(bundle.sterility),
            "sterility_scaffold_renderings": len(bundle.scaffold_text),
            "neardupe_gold_pairs": len(bundle.neardupe),
            "manifest_fragments": [str(f) for f in fragments],
            "w2_documents_in_manifest": len(bundle.sha256_by_path),
            "worldspec_documents": len(bundle.doc_meta),
            "worldspec_documents_without_sha256": len(bundle.worldspec_docs_without_sha),
            "w2_documents_found_in_db": len(w2_docs),
        },
        # OI-177 — declared vs recomputed content hash for every consumed gold suite.
        "gold_suite_integrity": bundle.gold_suite_integrity,
        "semantics": {
            "recall_denominator": (
                "per-fact headline; per-(fact, document) and per-fact-adjusted (known "
                "gold defects, named) reported alongside"
            ),
            "carve_out": precision["carve_semantics"],
            "carve_cross_check": precision["cross_check_semantics"],
            "sterile_leak_budget": precision["leak_budget"]["formula"],
            "sterile_leak_budget_values": {
                "K_claims": args.sterile_leak_budget_claims,
                "x_fraction_of_denominator": args.sterile_leak_budget_frac,
                "provenance": precision["leak_budget"]["provenance"],
            },
            "tension_precision": (
                "G3b (D-A3): W2-internal tensions classified planted-realized / expected-class "
                "/ scaffold-carved / unplanted-FP; headline is the unplanted-FP count + rate; "
                "an empty W2 arm reports dark, never clean"
            ),
            "tension_status_filter": (
                "linking tensions are counted regardless of status/dismissed_spurious — correct "
                "for a fresh run, misleading after a triage pass"
            ),
            "pooling": "D-12 — synthetic and real arms are never pooled",
        },
        "trust": bundle.trust,
        "arms": arms,
        "gates": {
            "G1_extraction_recall": recall,
            "G1b_envelope_metric": envelope,
            "G2_extraction_precision": precision,
            "G3_contradiction_gold": contradiction,
            "G3b_tension_precision": tension_precision,
            "G5_scope_discrimination": score_scope_traps(bundle, outcomes_by_anomaly),
            "G6_split_over_merge": score_split_over_merge(bundle, claims),
            "G7_near_dupe": score_near_dupe(
                bundle,
                doc_id_by_path,
                tensions,
                claim_doc,
                claims_by_doc=claims_by_doc,
                claims_by_cluster=claims_by_cluster,
                date_band_days=band,
            ),
            "G8_cross_lingual": score_cross_lingual(bundle, claims, review_rows, stage_a),
        },
        "detections": {
            "oi156_date_dissonance": classify_date_dissonance(date_rows),
            "oi156_ann_boilerplate": classify_ann_boilerplate(ann_rows),
            "oi158_designator_splits": designator_groups(active_entities),
        },
        "censuses": {
            "oi149_surface_tail": surface_tail_census(surfaces, tail_min=args.tail_min_surfaces),
            "oi26_pages": {
                "by_kind": pages,
                "note": "counted from km.page_revisions (OI-26) — a pages row with no revision is unpublished",
            },
            "strata_gates_rows": len(gates),
            "entities_active": len(active_entities),
        },
        "per_pair": [
            {
                "pair_id": o.pair_id,
                "expected": o.expected,
                "outcome": o.outcome,
                "detail": o.detail,
                "anomaly_id": o.anomaly_id,
                "cross_language": o.cross_language,
                "extractor_inert": o.extractor_inert,
                "alarm": o.alarm,
                "pole_states": o.pole_states,
                "tensions": o.tensions,
            }
            for o in outcomes
        ],
        "warnings": bundle.warnings,
    }
    # G4 is the A1 slice carried inside G3; surface it as its own gate key too.
    report["gates"]["G4_extractor_inert_bounds"] = contradiction["extractor_inert_slice"]

    args.out_dir.mkdir(parents=True, exist_ok=True)
    if "json" in args.format:
        (args.out_dir / "tg1-report.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8"
        )
    if "md" in args.format:
        (args.out_dir / "tg1-report.md").write_text(render_markdown(report), encoding="utf-8")

    h = contradiction["headline"]
    print(
        f"T-G1: W2 docs {len(w2_docs)}/{len(bundle.sha256_by_path)} · claims {len(claims)} · "
        f"recall(per-fact) {recall['overall']['per_fact']['recall']} · "
        f"precision {precision['precision']} · "
        f"pairs {h['pairs']} (gate-dark {h['gate_dark_count']}, engine-miss {h['engine_miss_count']}) · "
        f"bounds slice {contradiction['extractor_inert_slice']['pairs']} (expected-dark) · "
        f"OI-156 tier-1 {report['detections']['oi156_date_dissonance']['tier1_count']} · "
        f"OI-158 near-surface {report['detections']['oi158_designator_splits']['near_surface_groups']} groups"
    )
    print(f"wrote {args.out_dir}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
